"""Wire formats for OpenAI chat completions, Anthropic Messages and headless CLIs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from http.client import HTTPException, InvalidURL
from urllib.parse import urlsplit


class ModelError(RuntimeError):
    """The model call failed after retries, or is misconfigured."""


class ModelConfigurationError(ModelError):
    """A local setting must be corrected before the next model call."""


def post_http(config, payload, urlopen):
    """Send a JSON request with bounded retries and translate transport failures."""
    try:
        endpoint = urlsplit(config.base_url)
        if endpoint.scheme not in ('http', 'https') or not endpoint.hostname:
            raise ValueError
        endpoint.port  # Validate an explicit port before dispatch.
    except ValueError:
        raise ModelConfigurationError('invalid model base_url: expected an HTTP(S) endpoint') from None
    if not config.model.strip():
        raise ModelConfigurationError('missing model name: set NSBI_MODEL_NAME')
    path = endpoint.path.rstrip('/')
    anthropic = config.provider == 'anthropic'
    if anthropic:
        if not path.endswith('/v1/messages'):
            path += '/messages' if path.endswith('/v1') else '/v1/messages'
    else:
        path += '/chat/completions'
    url = endpoint._replace(path=path, fragment='').geturl()
    body = json.dumps(payload).encode('utf-8')
    headers = {'Content-Type': 'application/json'}
    if anthropic:
        headers['anthropic-version'] = config.anthropic_version
    key = config.api_key
    if key and (not key.isascii() or not key.isprintable()):
        raise ModelConfigurationError('invalid model credential in ' + config.api_key_env)
    last_error = 'unknown error'
    for attempt in range(config.max_retries):
        try:
            request = urllib.request.Request(url, data=body, headers=headers)
            if key:
                if anthropic:
                    request.add_unredirected_header('x-api-key', key)
                else:
                    request.add_unredirected_header('Authorization', 'Bearer ' + key)
            with urlopen(request, timeout=config.timeout_seconds) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            last_error = f'HTTP {error.code}'
            error.close()
            if error.code not in (429, 500, 502, 503, 504) and not (anthropic and error.code == 529):
                raise ModelError(last_error) from None
        except (InvalidURL, UnicodeEncodeError):
            raise ModelConfigurationError('invalid model base_url') from None
        except (OSError, HTTPException) as error:
            last_error = 'transport: ' + type(error).__name__
        except ValueError:
            raise ModelError('invalid model URL or non-JSON response') from None
        if attempt < config.max_retries - 1:
            time.sleep(2 ** attempt)
    raise ModelError('model call failed after retries: ' + last_error)


def _tool_call(identifier, name, arguments):
    """Build the normalized tool-call record consumed by the stage driver."""
    return {'id': identifier, 'type': 'function', 'function': {'name': name, 'arguments': arguments}}


def openai_chat(config, post, messages, tools, limit):
    """Send OpenAI-compatible chat messages and normalize the response and usage."""
    payload = {'model': config.model, 'messages': messages, 'stream': False}
    if config.temperature is not None:
        payload['temperature'] = config.temperature
    if config.thinking != 'omit':
        payload['thinking'] = {'type': config.thinking}
    if config.reasoning_effort and config.thinking != 'disabled':
        payload['reasoning_effort'] = config.reasoning_effort
    limit = config.max_tokens if limit is None else limit
    if limit is not None and config.max_tokens_param != 'omit':
        payload[config.max_tokens_param] = limit
    if tools:
        payload.update(tools=tools, tool_choice='auto')
    data = post(payload)
    try:
        choice = data['choices'][0]
        message = choice['message']
        content = message.get('content') or ''
        if not isinstance(content, str):
            raise TypeError
        calls = []
        raw_calls = message.get('tool_calls') or []
        ids = {call.get('id') for call in raw_calls}
        for i, call in enumerate(raw_calls):
            identifier = call.get('id')
            if not identifier:
                identifier = f'call_{i}'
                while identifier in ids:
                    identifier += '_'
                ids.add(identifier)
            function = call['function']
            args = function.get('arguments', '{}')
            if isinstance(args, dict):
                args = json.dumps(args, ensure_ascii=False)
            calls.append({**call, 'id': identifier, 'type': call.get('type', 'function'),
                          'function': {**function, 'name': function['name'], 'arguments': args}})
        result = {'content': content, 'tool_calls': calls, 'finish_reason': choice.get('finish_reason'),
                  'model': data.get('model'), 'usage': data.get('usage') or {}}
        if message.get('reasoning_content') is not None:
            result['reasoning_content'] = message['reasoning_content']
        return result
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        raise ModelError('unexpected chat completion response') from None


def _text_parts(content):
    """Extract text from message content for transports with different message shapes."""
    if isinstance(content, str):
        return [content] if content else []
    return [part['text'] for part in content or [] if part.get('type') == 'text' and part.get('text')]


def _tool_input(raw):
    """Decode tool arguments into the input shape expected by the provider."""
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw)
        if isinstance(value, dict):
            return value
    except (ValueError, TypeError):
        pass
    return {'_raw': raw}


def _anthropic_usage(raw):
    """Convert Anthropic usage to shared token counts, including cache reads."""
    raw = raw or {}
    cached = int(raw.get('cache_read_input_tokens') or 0)
    return {'prompt_tokens': int(raw.get('input_tokens') or 0) + int(raw.get('cache_creation_input_tokens') or 0) + cached,
            'completion_tokens': int(raw.get('output_tokens') or 0), 'prompt_cache_hit_tokens': cached}


def anthropic_chat(config, post, messages, tools, limit):
    """Translate messages and tool results to Anthropic's protocol and normalize its reply."""
    turns, system = [], []
    for message in messages:
        role = message['role']
        parts = _text_parts(message.get('content'))
        if role == 'system':
            system.extend(parts)
            continue
        blocks = [{'type': 'text', 'text': part} for part in parts]
        if role == 'tool':
            role = 'user'
            blocks = [{'type': 'tool_result', 'tool_use_id': message['tool_call_id'], 'content': '\n'.join(parts)}]
        elif role == 'assistant' and 'provider_content_blocks' in message:
            blocks = list(message['provider_content_blocks'])
        elif role == 'assistant':
            for call in message.get('tool_calls') or []:
                function = call['function']
                blocks.append({'type': 'tool_use', 'id': call['id'], 'name': function['name'],
                               'input': _tool_input(function.get('arguments', '{}'))})
        if blocks:
            if turns and turns[-1]['role'] == role:
                turns[-1]['content'].extend(blocks)
            else:
                turns.append({'role': role, 'content': blocks})
    limit = limit or config.max_tokens or 1600
    if type(limit) is not int or limit < 1:
        raise ModelConfigurationError('Anthropic max_tokens must be a positive integer')
    payload = {'model': config.model, 'messages': turns, 'max_tokens': limit}
    if system:
        payload['system'] = '\n\n'.join(system)
    if tools:
        payload['tools'] = [{'name': f['name'], 'description': f.get('description', ''),
                             'input_schema': f['parameters']} for f in (t['function'] for t in tools)]
    if config.temperature is not None:
        payload['temperature'] = config.temperature
    data = post(payload)
    try:
        content, calls = [], []
        for block in data['content']:
            if block['type'] == 'text':
                content.append(block['text'])
            elif block['type'] == 'tool_use':
                calls.append(_tool_call(block['id'], block['name'], json.dumps(block.get('input') or {}, ensure_ascii=False)))
        reason = data.get('stop_reason')
        result = {'content': ''.join(content), 'tool_calls': calls, 'model': data.get('model'),
                  'finish_reason': {'max_tokens': 'length', 'tool_use': 'tool_calls', 'end_turn': 'stop'}.get(reason, reason),
                  'usage': _anthropic_usage(data.get('usage'))}
        if any(b['type'] in ('thinking', 'redacted_thinking') for b in data['content']):
            result['provider_content_blocks'] = data['content']
        return result
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        raise ModelError('unexpected Anthropic Messages response') from None


_CLI_SCHEMA = {
    'type': 'object',
    'properties': {
        'content': {'type': 'string'},
        'tool_calls': {'type': 'array', 'items': {
            'type': 'object',
            'properties': {'name': {'type': 'string'}, 'arguments_json': {'type': 'string'}},
            'required': ['name', 'arguments_json'], 'additionalProperties': False,
        }},
    },
    'required': ['content', 'tool_calls'], 'additionalProperties': False,
}


def _render_cli_prompt(messages, tools, max_tokens):
    """Encode stage messages and tool definitions into the CLI prompt."""
    history = []
    for message in messages:
        content = message.get('content')
        if isinstance(content, list):
            content = [part if part.get('type') == 'text' else {'type': 'text', 'text': '[media omitted]'}
                       for part in content]
            message = {**message, 'content': content}
        history.append(message)
    # Literal @path tokens can trigger Gemini CLI file expansion before inference.
    context = json.dumps({'messages': history, 'tools': tools, 'response_schema': _CLI_SCHEMA},
                         ensure_ascii=False).replace('@', r'\u0040')
    guidance = f'Aim for at most {max_tokens} output tokens. ' if max_tokens is not None else ''
    return (guidance + 'Follow the system instructions in the message history. Do not use any CLI tools. '
            'Return only one JSON object matching response_schema. Request workflow tools only via tool_calls, '
            'using a listed name and an arguments_json string encoding a valid JSON object. '
            'With no tools, return an empty tool_calls array and put the reply in content.\n' + context)


def _cli_result(value, names):
    """Decode the CLI's structured reply into stage content and tool calls."""
    if isinstance(value, str):
        value = value.strip()
        fence = re.fullmatch(r'```(?:json)?\s*\n(.*?)\n?\s*```', value, re.IGNORECASE | re.DOTALL)
        value = json.loads(fence.group(1) if fence else value, parse_constant=_invalid_json_number)
    if not isinstance(value, dict) or value.keys() != {'content', 'tool_calls'}:
        raise ValueError
    if not isinstance(value['content'], str) or not isinstance(value['tool_calls'], list):
        raise ValueError
    calls = []
    for i, call in enumerate(value['tool_calls']):
        if call.keys() == {'name', 'arguments'} and isinstance(call['arguments'], dict):
            args = json.dumps(call['arguments'], ensure_ascii=False, allow_nan=False)
        elif call.keys() == {'name', 'arguments_json'}:
            args = call['arguments_json']
        else:
            raise ValueError
        if call['name'] not in names or not isinstance(args, str):
            raise ValueError
        if not isinstance(json.loads(args, parse_constant=_invalid_json_number), dict):
            raise ValueError
        calls.append(_tool_call(f'cli_call_{i}', call['name'], args))
    return {'content': value['content'], 'tool_calls': calls, 'finish_reason': 'tool_calls' if calls else 'stop'}


def _invalid_json_number(_):
    # Python's decoder otherwise accepts NaN and infinities as JSON literals.
    """Reject non-finite number literals in CLI JSON."""
    raise ValueError('invalid JSON number')


def _codex_usage(stdout):
    """Read Codex token usage from its structured output."""
    for line in reversed(stdout.splitlines()):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get('type') == 'turn.completed':
            usage = event.get('usage')
            if isinstance(usage, dict):
                return {target: usage[source] for source, target in (
                    ('input_tokens', 'prompt_tokens'), ('cached_input_tokens', 'prompt_cache_hit_tokens'),
                    ('output_tokens', 'completion_tokens')) if source in usage}
    return {}


def _gemini_usage(stats):
    """Aggregate Gemini token metrics into the shared usage format."""
    if not isinstance(stats, dict):
        return {}
    models = stats.get('models')
    records = models.values() if isinstance(models, dict) else [stats]
    usage = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        tokens = record.get('tokens', record)
        if not isinstance(tokens, dict):
            continue
        counts = {}
        for key, aliases in [('prompt_tokens', ('prompt', 'input', 'prompt_tokens', 'input_tokens')),
                             ('completion_tokens', ('candidates', 'output', 'completion_tokens', 'output_tokens')),
                             ('prompt_cache_hit_tokens', ('cached', 'cache_read_input_tokens'))]:
            for alias in aliases:
                count = tokens.get(alias)
                if type(count) is int and count >= 0:
                    counts[key] = count
                    break
        thoughts = tokens.get('thoughts')
        if type(thoughts) is int and thoughts >= 0:
            counts['completion_tokens'] = counts.get('completion_tokens', 0) + thoughts
        total = tokens.get('total')
        if type(total) is int and total >= 0:
            # Gemini's total also includes tool-use prompt tokens, when present.
            if 'completion_tokens' in counts and total >= counts['completion_tokens']:
                counts['prompt_tokens'] = total - counts['completion_tokens']
            elif 'completion_tokens' not in counts and 'prompt_tokens' in counts and total >= counts['prompt_tokens']:
                counts['completion_tokens'] = total - counts['prompt_tokens']
        for key, count in counts.items():
            usage[key] = usage.get(key, 0) + count
    return usage


def _cli_command(config, exe, directory):
    """Build the provider-specific headless invocation and its tool restrictions."""
    model = ['--model', config.model] if config.model else []
    if config.provider == 'codex-cli':
        schema = directory / 'schema.json'
        schema.write_text(json.dumps(_CLI_SCHEMA), encoding='utf-8')
        cmd = [exe, 'exec', '--json', '--ephemeral', '--sandbox', 'read-only', '--skip-git-repo-check',
               '--output-schema', str(schema), '-o', str(directory / 'answer.json'), '--ignore-user-config']
        # read-only still permits shell reads. Disable execution and alternate tool providers.
        for feature in ('shell_tool', 'unified_exec', 'shell_snapshot', 'view_image', 'apps', 'plugins',
                        'multi_agent', 'multi_agent_v2', 'code_mode', 'hooks', 'image_generation'):
            cmd.extend(['--disable', feature])
        cmd.extend(['-c', 'web_search="disabled"', '-c', 'approval_policy="never"'])
        if config.model:
            cmd.extend(['-m', config.model])
        if config.reasoning_effort:
            cmd.extend(['-c', 'model_reasoning_effort=' + json.dumps(config.reasoning_effort)])
        return [*cmd, '-']
    if config.provider == 'claude-cli':
        return [exe, '-p', '--output-format', 'json', '--json-schema', json.dumps(_CLI_SCHEMA),
                '--tools', '', '--no-session-persistence', '--strict-mcp-config',
                '--settings', '{"disableAllHooks":true}', '--disable-slash-commands', *model]
    # Headless Gemini still has built-in tools. An admin-tier catch-all denies every call.
    policy = directory / 'deny-tools.toml'
    policy.write_text('[[rule]]\ntoolName = "*"\ndecision = "deny"\npriority = 999\n', encoding='utf-8')
    return [exe, '--output-format', 'json', '--admin-policy', str(policy), '--extensions', 'none',
            '--allowed-mcp-server-names', 'nsbi-no-servers', *model,
            '-p', 'Read the prompt from stdin. Do not use any CLI tools. Reply with ONLY the required JSON object.']


def _cli_attempt(config, exe, prompt, names, directory):
    """Run one isolated CLI invocation and collect the reply within its timeout."""
    cwd = directory / 'work'
    cwd.mkdir()
    cmd = _cli_command(config, exe, directory)
    # Let each CLI load its subscription login. Inherited API keys can select paid API mode.
    api_vars = {'OPENAI_API_KEY', 'CODEX_API_KEY', 'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN',
                'GEMINI_API_KEY', 'GOOGLE_API_KEY', 'GOOGLE_GENAI_USE_VERTEXAI',
                'CLAUDE_CODE_USE_BEDROCK', 'CLAUDE_CODE_USE_VERTEX', 'CLAUDE_CODE_USE_FOUNDRY'}
    env = {k: v for k, v in os.environ.items() if k not in api_vars and not k.startswith('CODEX_EXEC_SERVER_')}
    if config.provider == 'codex-cli':
        # "none" removes both local and remote execution environments, including filesystem tools.
        env['CODEX_EXEC_SERVER_URL'] = 'none'
    elif config.provider == 'gemini-cli':
        settings = directory / 'settings.json'
        settings.write_text(json.dumps({'hooksConfig': {'enabled': False}}), encoding='utf-8')
        env['GEMINI_CLI_SYSTEM_SETTINGS_PATH'] = str(settings)
    try:
        proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, encoding='utf-8', start_new_session=True)
    except OSError as error:
        raise ModelConfigurationError(f'{config.provider} executable unavailable ({type(error).__name__})') from None
    with proc:
        try:
            stdout, stderr = proc.communicate(input=prompt, timeout=config.timeout_seconds)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                # Give descendants a grace period even if the leader exits immediately.
                time.sleep(0.25)
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
            raise
    # stderr and stdout may echo the prompt or account details.
    if ((config.provider == 'gemini-cli' and proc.returncode in (41, 52))
            or re.search(r'not (?:logged|signed) in|log[ -]?in required|please (?:log|sign) in|'
                         r'authentication (?:failed|required|error|expired)|unauthori[sz]ed|'
                         r'invalid[ _-]api[ _-]?key|invalid (?:config|credentials)|'
                         r'(?:token|credentials?) (?:has |have )?expired', stderr, re.IGNORECASE)
            or (proc.returncode and 'authentication' in stderr.lower())):
        raise ModelConfigurationError(f'{config.provider} requires valid login or configuration')
    if proc.returncode:
        if re.search(r'unknown (?:option|argument|feature)|unexpected argument|unrecognized (?:option|argument)',
                     stderr, re.IGNORECASE):
            raise ModelConfigurationError(f'{config.provider} does not support the required headless options')
        raise ModelError(f'{config.provider} exited with status {proc.returncode}')
    usage = {}
    model = config.model
    if config.provider == 'codex-cli':
        output = directory / 'answer.json'
        if not output.is_file():
            raise ModelError('codex-cli did not write its output file')
        value = output.read_text(encoding='utf-8')
        usage = _codex_usage(stdout)
    else:
        envelope = json.loads(stdout)
        if envelope.get('error') or envelope.get('is_error'):
            raise ModelError(f'{config.provider} returned an error envelope')
        model = envelope.get('model') or model
        if config.provider == 'claude-cli':
            value = envelope.get('structured_output')
            if value is None:
                value = envelope['result']
            usage = _anthropic_usage(envelope.get('usage'))
        else:
            value = envelope['response']
            usage = _gemini_usage(envelope.get('stats'))
    return {**_cli_result(value, names), 'usage': usage, 'model': model}


def cli_chat(config, messages, tools, max_tokens=None):
    """Drive CLI chat with bounded retries and return normalized content, calls, and usage."""
    exe = shutil.which(config.cli_bin)
    if not exe and config.provider == 'codex-cli' and config.cli_bin == 'codex':
        exe = shutil.which(str(Path.home() / '.local/bin/codex'))
    if not exe:
        raise ModelConfigurationError(f'{config.provider} executable not found: set NSBI_MODEL_CLI_BIN')
    exe = os.path.abspath(exe)
    prompt = _render_cli_prompt(messages, tools, config.max_tokens if max_tokens is None else max_tokens)
    names = {tool['function']['name'] for tool in tools}
    last_error = 'no attempts'
    for _ in range(config.max_retries):
        try:
            with tempfile.TemporaryDirectory() as directory:
                return _cli_attempt(config, exe, prompt, names, Path(directory))
        except ModelConfigurationError:
            raise
        except subprocess.TimeoutExpired:
            last_error = 'timed out'
        except ModelError as error:
            last_error = str(error)
        except (TypeError, ValueError, AttributeError, KeyError, OverflowError):
            last_error = 'invalid JSON response or tool call (expected content and permitted tool_calls)'
        except OSError as error:
            last_error = 'transport: ' + type(error).__name__
    raise ModelError(f'{config.provider} failed after retries: {last_error}')
