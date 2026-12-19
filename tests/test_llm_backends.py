"""Exercise the model transports at their HTTP and subprocess boundaries, offline."""
import io
import json
import os
from pathlib import Path
import sys
import urllib.error
import urllib.request

import pytest

from nsbi_agent.interaction import tasks
from nsbi_agent.workflow import agent, jobs, model_client, runner, state, tools
from nsbi_agent.workflow.graph import TaskController
from nsbi_agent.workflow.model_client import ModelClient, ModelConfig, ModelConfigurationError, ModelError

TOOLS = [{'type': 'function', 'function': {'name': 'lookup', 'description': 'Read one value',
                                           'parameters': {'type': 'object', 'properties': {'x': {'type': 'integer'}}}}}]
HISTORY = [
    {'role': 'system', 'content': 'first rule'},
    {'role': 'user', 'content': [{'type': 'text', 'text': 'measure'},
                                 {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,OMITME'}}]},
    {'role': 'system', 'content': [{'type': 'text', 'text': 'second rule'}]},
    {'role': 'assistant', 'content': 'looking', 'tool_calls': [
        {'id': 'a', 'function': {'name': 'lookup', 'arguments': '{"x":1}'}},
        {'id': 'b', 'function': {'name': 'lookup', 'arguments': 'truncated'}}]},
    {'role': 'tool', 'tool_call_id': 'a', 'content': 'one'},
    {'role': 'tool', 'tool_call_id': 'b', 'content': 'two'},
]
ANSWER = {'tool_calls': [{'name': 'lookup', 'arguments_json': '{"x": 1}'}], 'content': 'σ_fid'}
CACHED_USAGE = {'input_tokens': 3, 'output_tokens': 5, 'cache_read_input_tokens': 11,
                'cache_creation_input_tokens': 7}


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in list(os.environ):
        if name.startswith(('NSBI_', 'DEEPSEEK_', 'OPENAI_', 'ANTHROPIC_')):
            monkeypatch.delenv(name)


def mock_http(monkeypatch, *responses):
    requests = []
    replies = iter(responses)

    def urlopen(req, timeout):
        requests.append((req, json.loads(req.data), timeout))
        reply = next(replies)
        if isinstance(reply, int):
            raise urllib.error.HTTPError(req.full_url, reply, 'private diagnostic', {}, io.BytesIO(b'secret body'))
        return io.BytesIO(json.dumps(reply).encode())

    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)
    monkeypatch.setattr(model_client.time, 'sleep', lambda _: None)
    return requests


@pytest.mark.parametrize('param', ['omit', 'max_tokens', 'max_completion_tokens'])
@pytest.mark.parametrize('usage', [{}, {'usage': None}])
def test_local_tolerant_response(monkeypatch, tmp_path, param, usage):
    calls = [{'function': {'name': 'lookup', 'arguments': {'x': 3}}},
             {'id': '', 'function': {'name': 'lookup'}}]
    requests = mock_http(monkeypatch, {'choices': [{'message': {'reasoning_content': 'context',
                                                                 'tool_calls': calls}}], **usage})
    for name, value in [('PROVIDER', ' Local '), ('NAME', 'served'), ('TEMPERATURE', 'omit'),
                        ('MAX_TOKENS_PARAM', param)]:
        monkeypatch.setenv('NSBI_MODEL_' + name, value)
    client = ModelClient(ModelConfig.from_environment(tmp_path))
    reply = client.chat(HISTORY, TOOLS, 17)
    req, payload, _ = requests[0]
    assert 'temperature' not in payload and not req.has_header('Authorization')
    assert {k: v for k, v in payload.items() if 'tokens' in k} == ({} if param == 'omit' else {param: 17})
    assert reply['usage'] == {} and reply['reasoning_content'] == 'context'
    assert [c['id'] for c in reply['tool_calls']] == ['call_0', 'call_1']
    assert [json.loads(c['function']['arguments']) for c in reply['tool_calls']] == [{'x': 3}, {}]


@pytest.mark.parametrize('base', ['https://host', 'https://host/v1/', 'https://host/v1/messages/'])
def test_anthropic_wire(monkeypatch, tmp_path, base):
    response = {'model': 'reply-model', 'stop_reason': 'tool_use', 'usage': CACHED_USAGE, 'content': [
        {'type': 'text', 'text': 'a'}, {'type': 'tool_use', 'id': 'id1', 'name': 'lookup', 'input': {'x': 'μm'}},
        {'type': 'text', 'text': 'b'}]}
    requests = mock_http(monkeypatch, response)
    (tmp_path / '.env.local').write_text('NSBI_MODEL_PROVIDER= Anthropic \nANTHROPIC_MODEL=chosen\n'
                                         'ANTHROPIC_API_KEY=test-token\nNSBI_ANTHROPIC_VERSION=custom-version\n')
    monkeypatch.setenv('NSBI_MODEL_BASE_URL', base)
    client = ModelClient(ModelConfig.from_environment(tmp_path))
    reply = client.chat(HISTORY, TOOLS, 42)
    req, payload, timeout = requests[0]
    headers = {k.lower(): v for k, v in req.header_items()}
    assert req.full_url == 'https://host/v1/messages' and timeout == 240
    assert headers == {'content-type': 'application/json', 'anthropic-version': 'custom-version', 'x-api-key': 'test-token'}
    assert payload == {'model': 'chosen', 'system': 'first rule\n\nsecond rule', 'max_tokens': 42,
                       'tools': [{'name': 'lookup', 'description': 'Read one value',
                                  'input_schema': TOOLS[0]['function']['parameters']}],
                       'messages': [
                           {'role': 'user', 'content': [{'type': 'text', 'text': 'measure'}]},
                           {'role': 'assistant', 'content': [
                               {'type': 'text', 'text': 'looking'},
                               {'type': 'tool_use', 'id': 'a', 'name': 'lookup', 'input': {'x': 1}},
                               {'type': 'tool_use', 'id': 'b', 'name': 'lookup', 'input': {'_raw': 'truncated'}}]},
                           {'role': 'user', 'content': [
                               {'type': 'tool_result', 'tool_use_id': 'a', 'content': 'one'},
                               {'type': 'tool_result', 'tool_use_id': 'b', 'content': 'two'}]}]}
    assert reply['content'] == 'ab' and reply['model'] == 'reply-model' and reply['finish_reason'] == 'tool_calls'
    assert reply['tool_calls'] == [{'id': 'id1', 'type': 'function',
                                    'function': {'name': 'lookup', 'arguments': '{"x": "μm"}'}}]
    assert client.usage.summary() == {'calls': 1, 'prompt_tokens': 21, 'completion_tokens': 5,
                                      'total_tokens': 26, 'prompt_cache_hit_tokens': 11}
    assert 'test-token' not in json.dumps(client.config.public())
    assert 'provider_content_blocks' not in reply


def test_anthropic_signed_blocks_round_trip_through_stage(tmp_path, monkeypatch):
    blocks = [{'type': 'thinking', 'thinking': 'plan', 'signature': 'opaque'},
              {'type': 'text', 'text': 'first'},
              {'type': 'redacted_thinking', 'data': 'opaque data'},
              {'type': 'tool_use', 'name': 'write_file', 'id': 'a', 'input': {'path': 'note', 'content': 'ok'}},
              {'type': 'text', 'text': 'last'}]
    finish = {'type': 'tool_use', 'name': 'finish_stage', 'id': 'b',
              'input': {'stage': 'prepare_cards', 'complete': True}}
    requests = mock_http(monkeypatch, {'content': blocks}, {'content': [finish]})
    monkeypatch.setenv('NSBI_MODEL_PROVIDER', 'anthropic')
    monkeypatch.setenv('NSBI_MODEL_TEMPERATURE', '0.2')
    monkeypatch.setenv('ANTHROPIC_MODEL', 'test')
    monkeypatch.setenv('NSBI_MODEL_API_KEY_REQUIRED', 'false')
    client = ModelClient(ModelConfig.from_environment(tmp_path))
    store = state.TaskStore(tmp_path).create()
    agent.run_stage(store, client, 'prepare_cards', 'test', tools.ToolBox(store, jobs.JobManager(store)))
    payload = requests[1][1]
    assert payload['temperature'] == 0.2
    assert payload['messages'][-2] == {'role': 'assistant', 'content': blocks}
    assert payload['messages'][-1]['content'][0]['tool_use_id'] == 'a'


@pytest.mark.parametrize('reason,expected', [('end_turn', 'stop'), ('max_tokens', 'length'), ('custom', 'custom')])
def test_anthropic_token_defaults(monkeypatch, reason, expected):
    requests = mock_http(monkeypatch, {'content': [], 'stop_reason': reason})
    config = ModelConfig(provider='anthropic', model='test', max_tokens=None, max_tokens_param='omit',
                         auth_required=False)
    assert ModelClient(config).chat(HISTORY)['finish_reason'] == expected
    req, payload, _ = requests[0]
    assert req.get_header('Anthropic-version') == '2023-06-01' and not req.has_header('X-api-key')
    assert payload['max_tokens'] == 1600 and 'temperature' not in payload and 'tools' not in payload


def test_anthropic_credentials_priority(monkeypatch, tmp_path):
    run = tmp_path / 'run'
    run.mkdir()
    (tmp_path / '.env.local').write_text('NSBI_MODEL_PROVIDER=anthropic\nNSBI_MODEL_API_KEY_ENV=SITE_KEY\n')
    (run / '.env.local').write_text('NSBI_MODEL_API_KEY=run-token\n')
    monkeypatch.setenv('ANTHROPIC_MODEL', 'test')
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'environment-token')
    assert ModelConfig.from_environment(tmp_path, run).api_key == 'environment-token'
    monkeypatch.setenv('NSBI_MODEL_API_KEY', 'generic-token')
    assert ModelConfig.from_environment(tmp_path, run).api_key == 'generic-token'
    monkeypatch.setenv('NSBI_MODEL_API_KEY_ENV', 'SITE_KEY')
    monkeypatch.setenv('SITE_KEY', 'private')
    assert ModelConfig.from_environment(tmp_path, run).api_key == 'private'
    monkeypatch.delenv('SITE_KEY')
    with pytest.raises(ModelConfigurationError, match='SITE_KEY'):
        ModelClient(ModelConfig.from_environment(tmp_path, run)).chat(HISTORY)


@pytest.mark.parametrize('provider,code,retried', [
    ('local', 429, True), ('openai', 403, False), ('local', 529, False),
    *(('anthropic', code, True) for code in (429, 500, 502, 503, 504, 529)), ('anthropic', 401, False)])
def test_bounded_http_errors(monkeypatch, provider, code, retried):
    requests = mock_http(monkeypatch, code, code)
    client = ModelClient(ModelConfig(provider=provider, model='test', _file_key='private', max_retries=2))
    with pytest.raises(ModelError, match=f'HTTP {code}') as error:
        client.chat(HISTORY)
    assert len(requests) == (2 if retried else 1)
    assert 'private' not in str(error.value) and 'secret body' not in str(error.value)
    assert client.usage.calls == 0


@pytest.mark.parametrize('name,value', [('PROVIDER', 'bad'), ('THINKING', 'maybe'), ('TEMPERATURE', 'inf'),
                                        ('TEMPERATURE', 'bad'), ('MAX_TOKENS_PARAM', 'max_output'),
                                        ('REASONING_EFFORT', 'high;id'), ('CLI_BIN', 'bin\narg'),
                                        ('API_KEY_REQUIRED', 'maybe'), ('MAX_TOKENS', '-1')])
def test_config_error_type(tmp_path, monkeypatch, name, value):
    monkeypatch.setenv('NSBI_MODEL_' + name, value)
    with pytest.raises(ModelConfigurationError, match='NSBI_MODEL_' + name):
        ModelConfig.from_environment(tmp_path)


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    # The fake records the child view before consuming a scripted reply for each invocation.
    log = tmp_path / 'log'
    plan = tmp_path / 'plan'
    exe = tmp_path / 'fake cli'
    exe.write_text('#!' + sys.executable + '\n' + """
import json
from pathlib import Path
import os
import sys
import time

root = Path(__file__).parent
argv = sys.argv[1:]
prompt = sys.stdin.read()
log = root / 'log'
records = json.loads(log.read_text()) if log.exists() else []
record = {'argv': argv, 'cwd': str(Path.cwd()), 'files': list(map(str, Path.cwd().iterdir())), 'prompt': prompt}
record['exec_server'] = os.getenv('CODEX_EXEC_SERVER_URL')
record['api_keys_present'] = any(k in os.environ for k in ('OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'GEMINI_API_KEY'))
if '--output-schema' in argv:
    record['schema'] = json.loads(Path(argv[argv.index('--output-schema') + 1]).read_text())
if '--admin-policy' in argv:
    record['policy'] = Path(argv[argv.index('--admin-policy') + 1]).read_text()
    record['settings'] = json.loads(Path(os.environ['GEMINI_CLI_SYSTEM_SETTINGS_PATH']).read_text())
records.append(record)
log.write_text(json.dumps(records))
reply = json.loads((root / 'plan').read_text())[len(records) - 1]
if reply == 'timeout':
    time.sleep(10)
elif reply == 'timeout-tree':
    import fcntl
    import signal
    if os.fork() == 0:
        signal.signal(signal.SIGTERM, lambda *_: (root / 'terminated').touch())
        with (root / 'child.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            time.sleep(5)
        sys.exit(0)
    time.sleep(5)
elif reply == 'check-tree':
    import fcntl
    with (root / 'child.lock').open('r') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    print(json.dumps({'result': {'content': 'ok', 'tool_calls': []}}))
elif isinstance(reply, dict) and 'exit' in reply:
    print(reply.get('stderr', ''), file=sys.stderr)
    sys.exit(reply['exit'])
elif reply == 'unsupported':
    sys.exit('unknown option')
elif '-o' in argv:
    for event in reply.get('events', []):
        print(json.dumps(event))
    Path(argv[argv.index('-o') + 1]).write_text(json.dumps(reply.get('answer', reply)))
else:
    print(json.dumps(reply))
""")
    exe.chmod(0o700)
    monkeypatch.setenv('NSBI_MODEL_CLI_BIN', str(exe))

    def client_for(provider, replies, **config):
        monkeypatch.setenv('NSBI_MODEL_PROVIDER', provider)
        plan.write_text(json.dumps(replies))
        cfg = ModelConfig.from_environment(tmp_path)
        for key, value in config.items():
            setattr(cfg, key, value)
        return ModelClient(cfg)

    return client_for, log


@pytest.mark.parametrize('provider', ['codex-cli', 'claude-cli', 'gemini-cli'])
def test_headless_tool_round_and_probe(fake_cli, monkeypatch, provider):
    make, log = fake_cli
    probe = {'content': 'ok', 'tool_calls': []}
    monkeypatch.setenv('NSBI_MODEL_NAME', 'test-model')
    monkeypatch.setenv('NSBI_MODEL_REASONING_EFFORT', 'high')
    for key in ('OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'GEMINI_API_KEY'):
        monkeypatch.setenv(key, 'unused-api-key')
    if provider == 'claude-cli':
        replies = [{'structured_output': ANSWER, 'result': 'unused', 'usage': CACHED_USAGE},
                   {'result': json.dumps(probe)}]
    elif provider == 'gemini-cli':
        replies = [{'response': '```json\n' + json.dumps(ANSWER) + '\n```', 'stats': {'models': {
            'flash': {'tokens': {'prompt': 18, 'tool': 2, 'candidates': 1, 'thoughts': 3, 'cached': 11, 'total': 24}},
            'pro': {'tokens': {'prompt': 1, 'candidates': 0, 'thoughts': 1}}, 'unknown': None}}},
            {'response': json.dumps(probe), 'stats': {'tokens': None}}]
    else:
        replies = [{'answer': {**ANSWER, 'tool_calls': [{'name': 'lookup', 'arguments': {'x': 1}}]},
                    'events': [{'type': 'turn.started'}, {'type': 'turn.completed', 'usage': {
                        'input_tokens': 21, 'output_tokens': 5, 'cached_input_tokens': 11}}]}, probe]
    client = make(provider, replies)
    public = client.config.public()
    assert public['transport'] == 'cli' and public['cli_bin'] and 'base_url' not in public
    assert public['reasoning_effort'] == 'high' and public['auth_required'] is False
    assert public['max_tokens_enforced'] is False
    reply = client.chat(HISTORY, TOOLS)
    assert reply['content'] == 'σ_fid' and reply['finish_reason'] == 'tool_calls'
    assert reply['tool_calls'] == [{'id': 'cli_call_0', 'type': 'function',
                                    'function': {'name': 'lookup', 'arguments': '{"x": 1}'}}]
    probe_result = client.probe()
    assert probe_result['ok'] and client.usage.calls == 2
    assert (client.usage.prompt_tokens, client.usage.completion_tokens, client.usage.prompt_cache_hit_tokens) == (21, 5, 11)
    if provider == 'codex-cli':
        assert probe_result['usage'] == {}
    first, second = json.loads(log.read_text())
    for record in [first, second]:
        assert record['files'] == [] and not Path(record['cwd']).exists()
        assert not record['api_keys_present']
        assert all('first rule' not in arg for arg in record['argv'])
    assert first['cwd'] != second['cwd']
    assert '1600 output tokens' in first['prompt'] and '8 output tokens' in second['prompt']
    assert 'OMITME' not in first['prompt']
    history = json.loads(first['prompt'].split('\n', 1)[1])
    assert history['messages'][2:] == HISTORY[2:] and history['messages'][0] == HISTORY[0]
    assert history['messages'][1]['content'][0]['text'] == 'measure' and history['tools'] == TOOLS
    schema = history['response_schema']
    assert schema['required'] == ['content', 'tool_calls'] and schema['additionalProperties'] is False
    item = schema['properties']['tool_calls']['items']
    assert item['required'] == ['name', 'arguments_json'] and item['additionalProperties'] is False
    assert 'Reply with exactly: ok' in second['prompt'] and 'first rule' not in second['prompt']
    argv = first['argv']
    def option(flag):
        return argv[argv.index(flag) + 1]
    if provider == 'codex-cli':
        assert first['exec_server'] == 'none' and '--json' in argv
        assert argv[0] == 'exec' and argv[-1] == '-' and option('--sandbox') == 'read-only'
        assert '--ephemeral' in argv and '--skip-git-repo-check' in argv and option('-m') == 'test-model'
        assert 'model_reasoning_effort="high"' in argv and 'shell_tool' in argv
        assert first['schema'] == history['response_schema'] and not Path(option('-o')).exists()
    else:
        assert option('--output-format') == 'json' and option('--model') == 'test-model'
        if provider == 'claude-cli':
            assert '-p' in argv and option('--tools') == '' and '--no-session-persistence' in argv
            assert json.loads(option('--json-schema')) == history['response_schema']
        else:
            assert first['settings']['hooksConfig']['enabled'] is False
            assert 'stdin' in option('-p')
            assert 'toolName = "*"' in first['policy'] and 'decision = "deny"' in first['policy']


@pytest.mark.parametrize('invalid', [
    {'error': 'private error'}, {'response': 'invalid'}, {'response': {'content': '', 'tool_calls': [1]}},
    {'response': {'content': '', 'tool_calls': [], 'extra': 0}},
    {'response': {'content': '', 'tool_calls': [{'name': 'shell', 'arguments_json': '{}'}]}},
    {'response': {'content': '', 'tool_calls': [{'name': 'lookup', 'arguments_json': '[]'}]}},
    {'response': {'content': '', 'tool_calls': [{'name': 'lookup', 'arguments_json': '{"x":NaN}'}]}}])
def test_cli_invalid_reply_retries(fake_cli, invalid):
    make, log = fake_cli
    client = make('gemini-cli', [invalid, {'response': ANSWER}], max_retries=2)
    assert client.chat(HISTORY, TOOLS)['content'] == 'σ_fid'
    assert len(json.loads(log.read_text())) == 2 and client.usage.calls == 1


def test_cli_timeout_and_exhaustion(fake_cli):
    make, log = fake_cli
    client = make('claude-cli', ['timeout', 'timeout'], timeout_seconds=0.4, max_retries=2)
    with pytest.raises(ModelError, match='timed out'):
        client.probe()
    records = json.loads(log.read_text())
    assert len(records) == 2 and all(not Path(r['cwd']).exists() for r in records)
    assert client.usage.calls == 0


def test_cli_timeout_reaps_stubborn_descendant_before_retry(fake_cli):
    make, log = fake_cli
    client = make('claude-cli', ['timeout-tree', 'check-tree'], timeout_seconds=0.7, max_retries=2)
    assert client.probe()['ok']
    assert log.with_name('terminated').is_file() and len(json.loads(log.read_text())) == 2


@pytest.mark.parametrize('provider,code,diagnostic', [
    ('gemini-cli', 41, ''), ('gemini-cli', 52, ''), ('gemini-cli', 1, 'authentication failed'),
    ('codex-cli', 1, 'not logged in'), ('codex-cli', 1, 'Unauthorized'),
    ('claude-cli', 1, 'login required'), ('claude-cli', 1, 'invalid api key'),
    ('claude-cli', 1, 'invalid configuration'), ('claude-cli', 0, 'authentication required')])
def test_cli_login_error_does_not_retry(fake_cli, provider, code, diagnostic):
    make, log = fake_cli
    client = make(provider, [{'exit': code, 'stderr': diagnostic + ' (private)'}])
    with pytest.raises(ModelConfigurationError, match='login or configuration') as error:
        client.probe()
    assert 'private' not in str(error.value) and len(json.loads(log.read_text())) == 1


def test_cli_malformed_json_exhaustion(fake_cli):
    make, log = fake_cli
    client = make('claude-cli', [{'result': 'private raw stderr'}] * 2, max_retries=2)
    with pytest.raises(ModelError, match='invalid JSON') as error:
        client.chat(HISTORY, TOOLS)
    assert 'private' not in str(error.value) and len(json.loads(log.read_text())) == 2


def test_unsupported_cli_options_are_configuration_errors(fake_cli):
    make, log = fake_cli
    client = make('gemini-cli', ['unsupported'])
    with pytest.raises(ModelConfigurationError, match='headless options'):
        client.probe()
    assert len(json.loads(log.read_text())) == 1


def test_codex_fallback_and_default_model(fake_cli, tmp_path, monkeypatch):
    make, log = fake_cli
    path = tmp_path / '.local/bin/codex'
    path.parent.mkdir(parents=True)
    path.symlink_to(tmp_path / 'fake cli')
    # Keep the fake fixture next to the executable when invoked via the fallback path.
    for name in ('plan', 'log'):
        (path.parent / name).symlink_to(tmp_path / name)
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('PATH', '')
    monkeypatch.delenv('NSBI_MODEL_CLI_BIN')
    client = make('codex-cli', [{'content': 'ok', 'tool_calls': []}])
    assert client.config.cli_bin == str(path)
    client.config.cli_bin = 'codex'
    assert client.probe()['ok'] and '-m' not in json.loads(log.read_text())[0]['argv']


def test_missing_cli_preserves_resume_checkpoint(tmp_path, monkeypatch):
    monkeypatch.setenv('NSBI_RUN_ROOT', str(tmp_path))
    monkeypatch.setattr(runner, 'PROJECT_ROOT', tmp_path)
    monkeypatch.setenv('NSBI_MODEL_PROVIDER', 'claude-cli')
    monkeypatch.setenv('NSBI_MODEL_CLI_BIN', str(tmp_path / 'missing'))
    with pytest.raises(ModelConfigurationError, match='executable'):
        ModelClient(ModelConfig.from_environment(tmp_path)).probe()
    task = tasks.create_task('simulate')
    store = state.TaskStore(task.parent).create()
    saved = runner.initial_state(runner.load_task_file(task))
    saved.update(stage='plan_resolve', status='running')
    store.save_state(saved)
    before = store.state_path.read_bytes()
    monkeypatch.setattr(TaskController, 'node_plan_resolve',
                        lambda self, s: self._run_agent_stage(s, 'plan_resolve', 'test'))
    assert runner.run_resume(task)['exit_code'] == runner.EXIT_INVALID
    assert store.state_path.read_bytes() == before


def test_resume_analysis_after_gemini_login_failure(fake_cli, tmp_path, monkeypatch):
    monkeypatch.setenv('NSBI_RUN_ROOT', str(tmp_path))
    monkeypatch.setattr(runner, 'PROJECT_ROOT', tmp_path)
    task = tasks.create_task('measure rapidity')
    store = state.TaskStore(task.parent).create()
    event = task.parent / 'events.lhe'
    event.write_text('<LesHouchesEvents><init>1 1 5 5 0 0 0 0 3 1\n2 0.1 1 10\n</init></LesHouchesEvents>')
    original = event.read_bytes()
    saved = runner.initial_state(runner.load_task_file(task))
    saved.update(stage='analyze_deliver', status='running', job={'expected_outputs': [str(event)]},
                 request={'simulation': {}, 'analysis': {'plot_request': 'rapidity'}})
    store.save_state(saved)
    before = store.state_path.read_bytes()
    table = store.write_json('analysis/table.json', dict(observable='y', observable_unit='', value=0,
                                                         selection='all', normalization='counts'))
    program = table.with_name('analysis.py')
    program.touch()
    finish = {'stage': 'analyze_deliver', 'complete': True, 'artifacts': {'table': str(table), 'program': str(program)}}
    make, log = fake_cli
    make('gemini-cli', [{'exit': 41}, {'response': {'content': '', 'tool_calls': [
        {'name': 'finish_stage', 'arguments_json': json.dumps(finish)}]}}])
    assert runner.run_resume(task)['exit_code'] == runner.EXIT_INVALID
    assert store.state_path.read_bytes() == before
    resumed = runner.run_resume(task)
    assert resumed['status'] == 'completed' and resumed['delivery']['events'] == str(event)
    assert event.read_bytes() == original and len(json.loads(log.read_text())) == 2


def test_http_reasoning_effort_forwarding(monkeypatch, tmp_path):
    requests = mock_http(
        monkeypatch,
        {'choices': [{'message': {'content': 'ok', 'reasoning_content': 'step'}}]},
        {'choices': [{'message': {'content': 'ok'}}]},
    )
    monkeypatch.setenv('NSBI_MODEL_PROVIDER', 'deepseek')
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'test-key')
    monkeypatch.setenv('NSBI_MODEL_THINKING', 'enabled')
    monkeypatch.setenv('NSBI_MODEL_REASONING_EFFORT', 'low')
    cfg_on = ModelConfig.from_environment(tmp_path)
    assert cfg_on.public()['reasoning_effort'] == 'low'
    ModelClient(cfg_on).chat([{'role': 'user', 'content': 'hi'}])
    assert requests[0][1]['thinking'] == {'type': 'enabled'}
    assert requests[0][1]['reasoning_effort'] == 'low'

    monkeypatch.setenv('NSBI_MODEL_THINKING', 'disabled')
    cfg_off = ModelConfig.from_environment(tmp_path)
    ModelClient(cfg_off).chat([{'role': 'user', 'content': 'hi'}])
    assert requests[1][1]['thinking'] == {'type': 'disabled'}
    assert 'reasoning_effort' not in requests[1][1]
