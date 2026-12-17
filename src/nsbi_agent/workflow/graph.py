"""LangGraph stage graph for one single-Agent task.

The graph owns the *control* flow only: allocate workspace, run checker 1,
Agent resolves the request, run checker 2, Agent prepares cards, run checker 3,
launch a background job, await it, run checker 4 (+ recorded-banner check),
Agent analyses and delivers, optional experience admission via checker 5.
Every node persists the whole task state; ``resume`` re-enters the graph at the
saved stage, so a foreground exit after ``launch`` does not re-run anything.
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

from langgraph.graph import END, START, StateGraph

# Stage nodes look up these checker, preparation and job hooks at call time.
from nsbi_agent.workflow import checks, shower
from nsbi_agent.workflow.agent import StageError, run_stage
from nsbi_agent.workflow.card_preparation import prepare_confirmed
from nsbi_agent.workflow.jobs import JobManager, load_job
from nsbi_agent.workflow.model_client import ModelClient, ModelConfigurationError
from nsbi_agent.workflow.stages_cards import CardStages
from nsbi_agent.workflow.stages_deliver import DeliveryStages
from nsbi_agent.workflow.stages_plan import PlanStages
from nsbi_agent.workflow.stages_run import RunStages
from nsbi_agent.workflow.state import TaskState, TaskStore, utc_now
from nsbi_agent.workflow.tools import ToolBox

NODE_NAMES = ('allocate', 'check_environment', 'plan_resolve', 'check_spec',
              'prepare_cards', 'inject_fixture', 'check_cards', 'dispositions',
              'launch', 'await_job', 'check_sample', 'shower', 'analyze_deliver',
              'experience', 'done', 'failed', 'awaiting_user')


class TaskController(PlanStages, CardStages, RunStages, DeliveryStages):
    """Compose the stage nodes and persist their state transitions."""

    def __init__(self, store: TaskStore, client: ModelClient, task: dict):
        """Connect the task configuration, artifact store, and stage dependencies."""
        self.store = store
        self.client = client
        self.task = task
        self.jobs = JobManager(store, (task.get('runtime') or {}).get('cores'))

    @property
    def gates_enabled(self) -> bool:
        """Return whether the graph runs the independent validation gates."""
        return (self.task.get('runtime') or {}).get('gates_enabled', True)

    @property
    def max_repairs(self) -> int | None:
        """Return the configured repair budget."""
        value = (self.task.get('runtime') or {}).get('max_repairs', 2)
        return int(value) if value is not None else None

    def _can_repair(self, state: TaskState) -> bool:
        """Report whether the task has remaining repair attempts."""
        return self.max_repairs is None or int(state.get('repairs') or 0) < self.max_repairs

    @property
    def job_timeout(self) -> int:
        """Return the configured background generation timeout."""
        return int((self.task.get('runtime') or {}).get('job_timeout_seconds', 3600))

    def _record_check(self, state: TaskState, key: str, record: dict) -> dict:
        """Merge a checker result into the graph's check records."""
        checks_map = dict(state.get('checks') or {})
        checks_map[key] = record
        history = list(state.get('check_history') or [])
        history.append(record)
        return {'checks': checks_map, 'check_history': history}

    def _fail(self, message: str) -> dict:
        """Build the terminal failure update for a stage error."""
        return {'stage': 'failed', 'status': 'failed', 'exit_code': 1, 'message': message}

    @staticmethod
    def _inside(path: str | None, root: Path) -> Path:
        """Resolve an artifact path and require it to stay within the given directory."""
        if not path:
            raise StageError('missing artifact path')
        candidate = Path(path)
        if not candidate.is_absolute():
            raise StageError('artifact path must be absolute: ' + path)
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root.resolve()):
            raise StageError('artifact outside the task workspace: ' + str(resolved))
        if not resolved.is_file():
            raise StageError('artifact does not exist: ' + str(resolved))
        return resolved

    def _run_agent_stage(self, state: TaskState, stage: str, prompt: str, *,
                         allowed_tools: frozenset[str] | None = None, review_topics: tuple | None = None) -> dict:
        """Invoke the model-driven stage with task context and its permitted tools."""
        toolbox = ToolBox(self.store, self.jobs)
        budgets = {'prepare_cards': (16, 2200), 'analyze_deliver': (14, 3000),
                   'plan_resolve': (10, 1800), 'dispositions': (6, 1400),
                   'experience': (6, 1600)}
        max_steps, max_tokens = budgets.get(stage, (10, 1600))
        runtime = self.task.get('runtime') or {}
        # Layer 2 (native_card_preparation) also gates the semi-deterministic export_process helper:
        # when disabled, Card Agent must author cards via general tools (write_file + run_command).
        use_export_tool = runtime.get('require_card_review', True) and runtime.get('native_card_preparation', True)
        if runtime.get('require_card_review', True):
            if stage == 'prepare_cards' and use_export_tool:
                allowed_tools = frozenset({'search_manual', 'export_process', 'write_file', 'read_file',
                                           'list_dir', 'finish_stage'})
                attempt = int(state.get('attempts') or 0) + 1
                toolbox.export_context = (state['request'],
                                          self.store.attempt_dir(attempt))
            elif stage == 'dispositions':
                allowed_tools = frozenset({'read_file', 'list_dir', 'finish_stage'})
            elif stage == 'plan_resolve' and allowed_tools is None:
                allowed_tools = frozenset({'search_manual', 'read_file', 'list_dir', 'write_file',
                                           'ask_user', 'finish_stage'})
        # Preserve explicit replay settings when a task supplies a multiplier.
        multiplier = runtime.get('agent_budget_multiplier', 3)
        if multiplier is None:
            max_steps = max_tokens = None
            limit = 'This stage has no local model-turn cap.'
        else:
            max_steps *= multiplier
            max_tokens *= multiplier
            limit = f'This stage allows up to {max_steps} model turns.'
        prompt = f'{limit} Use the turns needed to complete the stage.\n\n{prompt}'
        self.store.trace('stage_budget', stage=stage, multiplier=multiplier,
                         token_multiplier=multiplier, max_steps=max_steps, max_tokens=max_tokens)
        options = {'max_steps': max_steps, 'max_tokens': max_tokens}
        if not self.gates_enabled:
            options['gates_enabled'] = False
        if allowed_tools is not None:
            options['allowed_tools'] = allowed_tools
        if review_topics is not None:
            options['review_topics'] = review_topics
        finished = run_stage(self.store, self.client, stage, prompt, toolbox, **options)
        if toolbox.export_context is not None:
            if toolbox.exported is None:
                raise StageError('Card preparation must export a native process before submission')
            finished.update(artifacts=toolbox.exported['artifacts'], proposed_job=toolbox.exported['proposed_job'])
        self.store.event('stage_finished', stage=stage, summary=finished.get('summary', '')[:800])
        return finished

    def _review_resolved(self, state: TaskState, record: dict) -> bool:
        """True only if an earlier disposition covers this exact check record.

        Audit F2: dispositions are bound to the check number, version and record
        hash; a new check version with new topics is never covered by an older
        disposition for the same tool number.
        """
        digest = record.get('sha256')
        if not digest:
            return False
        topics = {group.get('topic') for group in record.get('review_items') or []}
        if not topics:
            return False
        for item in state.get('dispositions') or []:
            if item.get('check_number') != record.get('number'):
                continue
            # The same checker can emit new evidence after a repair, invalidating its disposition.
            if item.get('check_sha256') != digest:
                continue
            covered = set(item.get('topics') or [item.get('topic')])
            if topics <= covered:
                return True
        return False

    @staticmethod
    def _experience_retrieval(state: TaskState) -> dict | None:
        """Return the experience retrieval recorded for the task."""
        retrieval = (state.get('experience') or {}).get('retrieval') or {}
        return retrieval if retrieval.get('content') else None

    def _record_experience_stage(self, state: TaskState, stage: str, finished: dict) -> dict:
        """Record whether the supplied experience was actually applied in a stage (F5)."""
        retrieval = self._experience_retrieval(state)
        if not retrieval:
            return {}
        entry = dict(state.get('experience') or {})
        usage = list(entry.get('stage_usage') or [])
        summary = str(finished.get('summary') or '')
        matched = retrieval.get('matched') or []
        applied = None
        for item in matched:
            if item['entry_sha256'][:12] in summary:
                applied = item['entry_sha256']
                break
        usage.append({'stage': stage, 'entry_sha256': applied or matched[0]['entry_sha256'],
                      'applied': bool(applied), 'summary': summary[:300]})
        entry['stage_usage'] = usage
        return {'experience': entry}

    @staticmethod
    def _retained_check(record):
        """Load retained checker evidence after verifying its recorded SHA-256 digest."""
        if not record.get('path'):
            return {}
        raw = Path(record['path']).read_bytes()
        if hashlib.sha256(raw).hexdigest() != record.get('sha256'):
            raise ValueError('Retained checker result changed: ' + record['path'])
        return json.loads(raw)

    def _stage_seconds(self, state: TaskState, stage: str, started: float) -> dict:
        """Accumulate elapsed time for a graph stage."""
        timing = dict(state.get('timing') or {})
        stages = dict(timing.get('stages') or {})
        stages[stage] = round(stages.get(stage, 0.0) + time.time() - started, 2)
        timing['stages'] = stages
        return timing

    def node_awaiting_user(self, state: TaskState) -> dict:
        """End the current invocation with the pending review or question preserved."""
        return {'status': 'awaiting_user', 'stage': 'awaiting_user',
                'message': state.get('message') or 'awaiting a user decision'}

    def build_graph(self):
        """Compile the stage transitions, including repair loops and resumable pauses."""
        controller = self
        graph = StateGraph(TaskState)

        def wrapped(name):
            """Bind a stage name to its checkpointing node."""
            def node(state):
                """Execute the stage, persist its merged state, and return the graph update."""
                started = time.time()
                try:
                    updates = getattr(controller, 'node_' + name)(state)
                except ModelConfigurationError:
                    raise
                except StageError as error:
                    updates = controller._fail(str(error))
                except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
                    updates = controller._fail('%s: %s' % (type(error).__name__, error))
                # Intercept every particle-level handoff into analyze_deliver (including
                # ungated runs and post-disposition resumes) so Pythia showering always runs.
                if (updates.get('stage') == 'analyze_deliver' and name != 'shower'
                        and (state.get('request') or {}).get('simulation', {}).get('stage') == 'particle'):
                    updates['stage'] = 'shower'
                merged = {**state, **updates}
                stage_timing = controller._stage_seconds(state, name, started)
                base_timing = dict(updates.get('timing') or state.get('timing') or {})
                base_timing['stages'] = stage_timing['stages']
                merged['timing'] = base_timing
                merged['updated_at'] = utc_now()
                # Persist the selected destination before the foreground invocation can pause.
                controller.store.save_state(merged)
                controller.store.event('node', name=name, status=merged.get('status'),
                                       next_stage=merged.get('stage'),
                                       elapsed_s=round(time.time() - started, 3))
                return {**updates, 'timing': merged['timing'],
                        'updated_at': merged['updated_at']}
            return node

        for name in NODE_NAMES:
            graph.add_node(name, wrapped(name))

        def entry(state):
            """Resolve the saved stage to a valid graph entry point."""
            stage = state.get('stage') or 'allocate'
            if (stage == 'analyze_deliver' and not state.get('shower') and
                    (state.get('request') or {}).get('simulation', {}).get('stage') == 'particle'):
                return 'shower'
            return 'await_job' if stage == 'wait' else stage

        entry_map = {name: name for name in NODE_NAMES}
        entry_map['wait'] = 'await_job'
        graph.add_conditional_edges(START, entry, entry_map)

        graph.add_conditional_edges('allocate', _route,
                                    _routes('check_environment', 'plan_resolve', 'failed'))
        graph.add_conditional_edges('check_environment', _route,
                                    {'plan_resolve': 'plan_resolve', 'failed': 'failed'})
        graph.add_conditional_edges('plan_resolve', _route,
                                    {'check_spec': 'check_spec', 'prepare_cards': 'prepare_cards', 'failed': 'failed',
                                     'awaiting_user': 'awaiting_user'})
        graph.add_conditional_edges('check_spec', _route,
                                    {**_routes('prepare_cards', 'plan_resolve', 'dispositions', 'failed'),
                                     'awaiting_user': 'awaiting_user'})
        graph.add_conditional_edges('prepare_cards', _route,
                                    _routes('inject_fixture', 'launch', 'plan_resolve', 'failed'))
        graph.add_conditional_edges('inject_fixture', _route,
                                    {'check_cards': 'check_cards', 'failed': 'failed'})
        graph.add_conditional_edges('check_cards', _route,
                                    {**_routes('launch', 'check_spec', 'prepare_cards', 'dispositions', 'failed'),
                                     'awaiting_user': 'awaiting_user'})
        graph.add_conditional_edges('dispositions', _route,
                                    {**_routes('launch', 'prepare_cards', 'plan_resolve',
                                               'dispositions', 'analyze_deliver', 'shower', 'done', 'failed'),
                                     'awaiting_user': 'awaiting_user'})
        graph.add_conditional_edges('launch', _route,
                                    _routes('await_job', 'prepare_cards', 'check_cards', 'awaiting_user', 'failed'))
        graph.add_conditional_edges('await_job', _route,
                                    {**_routes('check_sample', 'check_spec', 'shower', 'analyze_deliver', 'prepare_cards', 'failed'),
                                     'awaiting_user': 'awaiting_user', 'wait': END})
        graph.add_conditional_edges('check_sample', _route,
                                    {**_routes('analyze_deliver', 'shower', 'check_spec', 'plan_resolve', 'prepare_cards', 'dispositions', 'failed'),
                                     'awaiting_user': 'awaiting_user'})
        graph.add_conditional_edges('shower', _route, _routes('analyze_deliver', 'failed'))
        graph.add_conditional_edges('analyze_deliver', _route,
                                    _routes('experience', 'done', 'failed'))
        graph.add_conditional_edges('experience', _route,
                                    {'done': 'done', 'failed': 'failed'})
        graph.add_edge('awaiting_user', END)
        graph.add_edge('done', END)
        graph.add_edge('failed', END)
        return graph.compile()

    def start(self, state: TaskState) -> TaskState:
        """Invoke the graph from the supplied state with the configured repair policy."""
        graph = self.build_graph()
        unlimited = (self.task.get('runtime') or {}).get('max_repairs', 2) is None
        return graph.invoke(state, {'recursion_limit': sys.maxsize if unlimited else 200})


def _route(state: TaskState) -> str:
    """Return the next stage selected by a node."""
    return state.get('stage') or 'done'


def _routes(*names: str) -> dict:
    """Build an identity mapping for allowed destinations, including completion."""
    mapping = {name: name for name in names}
    mapping['done'] = 'done'
    return mapping
