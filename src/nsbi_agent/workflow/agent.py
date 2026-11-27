"""Bounded tool-use loop for one workflow stage.

Each stage starts a fresh conversation (system prompt + stage goal + prior
check feedback).  The Agent may call the general tools, must end with
``finish_stage``, and the loop caps both the number of model calls and the
size of the context it keeps, so token cost stays predictable.
"""
from __future__ import annotations

import json
import uuid

from nsbi_agent.workflow.dispositions import ReviewFormatError, ReviewSubmission
from nsbi_agent.workflow.model_client import ModelClient, ModelConfigurationError, ModelError
from nsbi_agent.workflow.manual import MANUAL_STAGES
from nsbi_agent.workflow.parameters import FIELDS
from nsbi_agent.workflow.prompts import FORM_PLANNER_PROMPT, SYSTEM_PROMPT, ungated_system_prompt
from nsbi_agent.workflow.state import TaskStore
from nsbi_agent.workflow.tools import (FORM_TOOLS, TOOL_SCHEMAS, ToolBox, ToolError, clarification_tool,
                                       summarize_tool_result)

MAX_STEPS = 12
OLD_TOOL_TRIM = 1200
# Accept the descriptive stage names used in some prompts.
STAGE_ALIASES = {'record_dispositions': 'dispositions', 'analyze': 'analyze_deliver',
                 'cards': 'prepare_cards', 'plan': 'plan_resolve'}


class StageError(RuntimeError):
    """The stage could not be completed (model error, budget, invalid finish)."""


class UserInputRequested(StageError):
    """A planning tool call paused the stage for a concrete user answer."""

    def __init__(self, question: dict):
        super().__init__(question['question'])
        self.question = question


def run_stage(store: TaskStore, client: ModelClient, stage: str, prompt: str,
              toolbox: ToolBox, max_steps: int | None = MAX_STEPS,
              max_tokens: int | None = None, gates_enabled: bool = True,
              *, allowed_tools: frozenset[str] | None = None, review_topics: tuple | None = None) -> dict:
    form = stage == 'plan_resolve' and allowed_tools == FORM_TOOLS
    system = FORM_PLANNER_PROMPT if form else (SYSTEM_PROMPT if gates_enabled else ungated_system_prompt())
    conversation = [{'role': 'system', 'content': system},
                    {'role': 'user', 'content': prompt}]
    recent_manual_messages = []
    toolbox.stage = stage
    active_tools = [tool for tool in TOOL_SCHEMAS
                    if (tool['function']['name'] != 'export_process' or allowed_tools and 'export_process' in allowed_tools)
                    and (stage == 'plan_resolve' or tool['function']['name'] != 'ask_user')
                    and (stage in MANUAL_STAGES or tool['function']['name'] != 'search_manual')]
    if allowed_tools is not None:
        active_tools = [tool for tool in active_tools if tool['function']['name'] in allowed_tools]
    if form:
        active_tools = [clarification_tool(form=True) if t['function']['name'] == 'ask_user' else t for t in active_tools]
    review = ReviewSubmission(review_topics) if review_topics is not None else None
    if review is not None:
        active_tools = [review.finish_tool() if tool['function']['name'] == 'finish_stage' else tool
                        for tool in active_tools]
    stage_run = uuid.uuid4().hex[:12]
    step = 0
    incomplete_delivery_retried = False
    deferred_at = None
    while max_steps is None or step < max_steps:
        step += 1
        store.trace('model_request', stage=stage, stage_run=stage_run, step=step,
                    messages=conversation, tools=active_tools, max_tokens=max_tokens)
        try:
            response = client.chat(conversation, tools=active_tools, max_tokens=max_tokens)
        except ModelConfigurationError:
            raise
        except ModelError as error:
            store.trace('model_error', stage=stage, stage_run=stage_run, step=step, error=str(error))
            store.trace_messages(stage, conversation)
            raise StageError('model call failed in stage %s: %s' % (stage, error)) from error
        store.trace_model_call(stage, step, {
            'model': response.get('model'),
            'prompt_tokens': response['usage'].get('prompt_tokens'),
            'completion_tokens': response['usage'].get('completion_tokens'),
            'finish_reason': response.get('finish_reason'),
            'latency_s': response.get('latency_s'),
            'tools': [call['function']['name'] for call in response['tool_calls']],
        })
        assistant = {'role': 'assistant', 'content': response['content'] or None}
        if response.get('reasoning_content') is not None:
            assistant['reasoning_content'] = response['reasoning_content']
        if response['tool_calls']:
            assistant['tool_calls'] = response['tool_calls']
        store.trace('model_response', stage=stage, stage_run=stage_run, step=step,
                    assistant=assistant, usage=response['usage'], latency_s=response.get('latency_s'),
                    model=response.get('model'), finish_reason=response.get('finish_reason'))
        # A reasoning-only response can consume the whole output budget. It has
        # no visible message the API can accept in the next tool-use request.
        if response['tool_calls'] or (assistant['content'] and assistant['content'].strip()):
            conversation.append(assistant)

        if not response['tool_calls']:
            guidance = 'Call tools directly. When the stage goal is met, call finish_stage now.'
            if response.get('finish_reason') == 'length':
                guidance = ('Your previous response reached the output limit before making a tool call. '
                            'Use less reasoning and make one short tool call now. ' + guidance)
            conversation.append({'role': 'user', 'content': guidance})
            if step == max_steps:
                store.trace_messages(stage, conversation)
                raise StageError('stage %s made no tool call in time' % stage)
            continue

        images = []
        rejected_clarification = False
        rejected_review = None
        for call in response['tool_calls']:
            name = call['function']['name']
            arguments = call['function'].get('arguments') or '{}'
            try:
                if allowed_tools is not None and name not in allowed_tools:
                    raise ToolError(('tool unavailable before parameter confirmation: ' if form else 'tool unavailable in this stage: ') + name)
                if name == 'ask_user' and rejected_clarification:
                    raise ToolError('Read the rejected clarification feedback before asking again. '
                                    'Submit the plan if the supplied inputs already fix the physics.')
                parsed = json.loads(arguments)
                if not isinstance(parsed, dict):
                    raise ToolError('tool arguments must be a JSON object')
                if form and name == 'ask_user':
                    field = parsed.get('field')
                    if not isinstance(field, str) or (field not in FIELDS and field != 'task_scope'):
                        raise ToolError('Name the editable field affected by the answer, or task_scope for a '
                                        'decision outside the form. Internal checks do not require a user choice. '
                                        'When the supplied inputs settle the plan, call finish_stage with the plan.')
                if review is not None and name == 'finish_stage':
                    if rejected_review is not None or toolbox.finished is not None:
                        raise ToolError('Only the first review submission in a tool-call batch is processed. '
                                        'Read its result before resubmitting.')
                    reported = parsed.get('stage')
                    if not isinstance(reported, str) or type(parsed.get('complete')) is not bool:
                        raise ToolError('Review completion requires a stage name and a boolean complete flag.')
                    if parsed['complete'] and STAGE_ALIASES.get(reported, reported) == stage:
                        parsed['dispositions'] = review.collect(parsed.get('dispositions'))
                result = toolbox.execute(name, parsed)
                ok = True
            except ReviewFormatError as error:
                rejected_review = error
                result, ok = error.feedback, False
            except json.JSONDecodeError as error:
                result = {'error': 'tool call arguments are not complete JSON (%s). A long file '
                                   'content was probably truncated by the output limit; write a '
                                   'shorter file or split it into several write/append calls.'
                                   % error}
                ok = False
            except (ToolError, KeyError, ValueError, OSError) as error:
                result = {'error': type(error).__name__ + ': ' + str(error)}
                ok = False
            conversation.append({'role': 'tool', 'tool_call_id': call['id'],
                                 'content': summarize_tool_result(result)})
            if name == 'search_manual' and ok:
                recent_manual_messages.append(conversation[-1])
                if len(recent_manual_messages) > 3:
                    oldest = recent_manual_messages.pop(0)
                    oldest['content'] = '{"notice": "Earlier manual excerpts omitted; search again if needed."}'
            store.event('tool_call', stage=stage, step=step, tool=name, ok=ok,
                        arguments=str(arguments)[:300])
            store.trace('tool_result', stage=stage, stage_run=stage_run, step=step,
                        call_id=call['id'], tool=name, arguments=arguments, result=result, ok=ok)
            if stage == 'plan_resolve' and name == 'ask_user' and not ok:
                rejected_clarification = True
            if toolbox.pending_question:
                store.trace_messages(stage, conversation)
                raise UserInputRequested(toolbox.pending_question)
            if toolbox.pending_image:
                image, toolbox.pending_image = toolbox.pending_image, None
                images.append(image)
        # A tool-call batch must receive all of its tool replies before another
        # user message (including a plot attachment) enters the conversation.
        for image in images:
            conversation.append({'role': 'user', 'content': [
                    {'type': 'text', 'text':
                     'Image %s (%dx%d px) is attached. Review axis labels, units, error bars, '
                     'bin widths, empty bins and readability; mention concrete observations.'
                     % (image['path'], image['width'], image['height'])},
                    {'type': 'image_url', 'image_url': {'url': image['data_url']}},
            ]})
        _trim_old_tool_outputs(conversation)
        if rejected_review is not None and not rejected_review.feedback['retry_available']:
            store.trace_messages(stage, conversation)
            raise StageError(str(rejected_review))
        if toolbox.finished is not None:
            finished = toolbox.finished
            toolbox.finished = None
            reported = finished.get('stage')
            if isinstance(reported, str):
                reported = STAGE_ALIASES.get(reported, reported)
            after_rejected_finish = deferred_at == step - 1
            error = None
            if reported != stage:
                error = 'finish_stage reported stage %r while running %r' % (finished.get('stage'), stage)
            elif not finished.get('complete'):
                error = 'stage %s finished with complete=false' % stage
                if stage == 'plan_resolve' and finished.get('summary'):
                    error += ': ' + str(finished['summary'])[:800]
            elif (rejected_clarification or after_rejected_finish) and (
                    finished['complete'] is not True or not isinstance(finished.get('request'), dict)):
                error = 'finish_stage requires complete=true and a request object to submit the plan'

            if (reported == stage == 'analyze_deliver' and not finished.get('complete')
                    and not incomplete_delivery_retried and (max_steps is None or step < max_steps)):
                incomplete_delivery_retried = True
                conversation.append({'role': 'user', 'content':
                    'No analysis delivery was submitted. Use the listed analysis tools and submit the requested artifacts. '
                    'If a concrete obstacle prevents delivery, return complete=false and explain the obstacle.'})
                continue
            if reported == stage == 'analyze_deliver' and error and finished.get('summary'):
                error += ': ' + str(finished['summary'])[:800]
            if reported != stage and stage == 'analyze_deliver' and (max_steps is None or step < max_steps):
                conversation.append({'role': 'user', 'content': f'{error}. Use finish_stage with stage={stage!r} and the actual artifact paths.'})
                continue

            if error is None or not (rejected_clarification or after_rejected_finish):
                store.trace_messages(stage, conversation)
                if error is not None:
                    raise StageError(error)
                return finished

            # A second invalid finish immediately after the rejected batch gets one final correction.
            deferred_at = step if rejected_clarification else None
            tool_hint = ('Card inspection is unavailable before confirmation. '
                         if allowed_tools is not None and 'run_command' not in allowed_tools else '')
            conversation.append({'role': 'user', 'content':
                                 f"The clarification was rejected. {error.rstrip('. ')}. Use the tool feedback and continue "
                                 f'planning from the supplied form and defaults. {tool_hint}'
                                 'Submit a complete plan or ask a concrete missing question. '
                                 'An incomplete finish ends the task. Reserve it for a specific unsupported '
                                 'requirement.'})
            store.trace('planner_finish_deferred', stage=stage, stage_run=stage_run, step=step, reason=error)
        if max_steps is not None and step == max_steps - 2:
            conversation.append({'role': 'user', 'content':
                                 'Budget reminder: you have %d model turns left in this stage. '
                                 'Stop exploring and call finish_stage now '
                                 '(write missing files first if needed).' % (max_steps - step)})
    store.trace_messages(stage, conversation)
    raise StageError('stage %s exceeded %d model steps' % (stage, max_steps))


def _trim_old_tool_outputs(conversation: list) -> None:
    """Keep the recent tool results verbatim, shorten older ones in place."""
    tool_indices = [i for i, message in enumerate(conversation) if message.get('role') == 'tool']
    for index in tool_indices[:-3]:
        content = conversation[index].get('content') or ''
        if len(content) > OLD_TOOL_TRIM:
            conversation[index]['content'] = content[:OLD_TOOL_TRIM] + '\n[older result shortened]'
