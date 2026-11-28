"""Stoomboot deployment contracts, exercised without a model service or batch scheduler."""
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.error

import pytest

from nsbi_agent import __main__ as cli
from nsbi_agent.optional import plot_questions
from nsbi_agent.interaction import tasks
from nsbi_agent.optional import experience
from nsbi_agent.workflow import jobs, model_client, runner, state, tools
from nsbi_agent.workflow.graph import TaskController
from nsbi_agent.workflow.model_client import ModelClient, ModelConfig, ModelError
from nsbi_agent.workflow.state import PROJECT_ROOT, TaskStore


@pytest.fixture
def release(tmp_path, monkeypatch):
    # Isolate dotenv writes as well as inherited site settings.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('NSBI_', 'DEEPSEEK_', 'OPENAI_'))}
    monkeypatch.setattr(os, 'environ', env)
    release = tmp_path / 'release'
    release.mkdir()
    for module in (state, runner, jobs, tools, plot_questions):
        monkeypatch.setattr(module, 'PROJECT_ROOT', release)
    return release


@pytest.fixture
def request_log(monkeypatch):
    calls = []

    def respond(request, timeout):
        calls.append((request, json.loads(request.data), timeout))
        return io.BytesIO(b'{"model":"test","choices":[{"message":{"content":"ok"}}]}')

    monkeypatch.setattr(model_client.urllib.request, 'urlopen', respond)
    return calls


@pytest.mark.parametrize('provider,model,url,variable,required,thinking', [
    (None, 'deepseek-flash', 'https://api.deepseek.com', 'DEEPSEEK_API_KEY', True, 'disabled'),
    (' OpenAI ', '', 'https://api.openai.com/v1', 'OPENAI_API_KEY', True, 'omit'),
    ('OPENAI-compatible', '', 'https://api.openai.com/v1', 'OPENAI_API_KEY', True, 'omit'),
    (' Local ', '', 'http://127.0.0.1:8000/v1', 'NSBI_MODEL_API_KEY', False, 'omit'),
])
def test_provider_defaults_and_wire_request(release, monkeypatch, request_log, provider, model,
                                           url, variable, required, thinking):
    if provider is not None:
        monkeypatch.setenv('NSBI_MODEL_PROVIDER', provider)
    config = ModelConfig.from_environment(release)
    assert config.public() == {
        'provider': provider.strip().lower() if provider else 'deepseek', 'model': model,
        'base_url': url, 'credential_variable': variable, 'credential_present': False,
        'auth_required': required, 'max_tokens': 1600, 'temperature': 0.0,
        'timeout_seconds': 240, 'thinking': thinking, 'credentials_loaded_from': [],
        'transport': 'http', 'max_retries': 3, 'max_tokens_param': 'max_tokens', 'max_tokens_enforced': True,
    }
    if not model:
        with pytest.raises(ModelError, match='model name'):
            ModelClient(config).chat([])
        monkeypatch.setenv('OPENAI_MODEL', 'served-model')
    client = ModelClient(ModelConfig.from_environment(release))
    if required:
        with pytest.raises(ModelError, match=variable):
            client.chat([])
    else:
        client.chat([])
        assert not request_log[-1][0].has_header('Authorization')
    monkeypatch.setenv(variable, 'test-bearer-token')
    client.chat([{'role': 'user', 'content': 'hi'}])
    req, body, timeout = request_log[-1]
    assert req.full_url == url + '/chat/completions'
    assert req.get_header('Authorization') == 'Bearer test-bearer-token'
    assert body['model'] == (model or 'served-model') and timeout == 240
    if thinking == 'omit':
        assert 'thinking' not in body
    else:
        assert body['thinking'] == {'type': 'disabled'}


@pytest.mark.parametrize('provider,legacy_prefix', [('deepseek', 'DEEPSEEK'), ('openai', 'OPENAI'), ('local', 'OPENAI')])
def test_model_overrides_and_credentials_precedence(release, monkeypatch, request_log, provider, legacy_prefix):
    monkeypatch.setenv('NSBI_MODEL_PROVIDER', provider)
    monkeypatch.setenv(legacy_prefix + '_BASE_URL', 'http://backend/v1')
    monkeypatch.setenv(legacy_prefix + '_MODEL', 'legacy-name')
    config = ModelConfig.from_environment(release)
    assert (config.model, config.base_url) == ('legacy-name', 'http://backend/v1')
    monkeypatch.setenv('NSBI_MODEL_API_KEY', 'generic-key-value')
    assert ModelConfig.from_environment(release).api_key_env == 'NSBI_MODEL_API_KEY'
    for name, value in {'BASE_URL': 'https://cluster/v1/', 'NAME': 'physics', 'THINKING': 'enabled',
                        'MAX_TOKENS': '512', 'TEMPERATURE': '0.4', 'TIMEOUT_SECONDS': '37',
                        'API_KEY_ENV': 'SITE_TOKEN', 'API_KEY_REQUIRED': '0'}.items():
        monkeypatch.setenv('NSBI_MODEL_' + name, value)
    monkeypatch.delenv('SITE_TOKEN', raising=False)
    config = ModelConfig.from_environment(release)
    assert not config.auth_required and config.api_key_env == 'SITE_TOKEN'
    ModelClient(config).chat([])
    req, body, timeout = request_log[-1]
    assert timeout == 37 and req.full_url == 'https://cluster/v1/chat/completions'
    assert not req.has_header('Authorization')
    assert (body['model'], body['temperature'], body['max_tokens']) == ('physics', 0.4, 512)
    assert body['thinking'] == {'type': 'enabled'}


def test_dotenv_priority(release, tmp_path, monkeypatch):
    run = tmp_path / 'run'
    run.mkdir()
    (run / '.env.local').write_text('OPENAI_MODEL=run-model\nOPENAI_API_KEY=run-secret\nNSBI_MODEL_PROVIDER=local\n')
    (release / '.env.local').write_text('OPENAI_MODEL=release-model\nOPENAI_API_KEY=release-secret\n'
                                       'OPENAI_BASE_URL=http://release/v1\n')
    monkeypatch.setenv('NSBI_MODEL_PROVIDER', 'openai')
    config = ModelConfig.from_environment(release, run)
    assert (config.model, config.base_url, config.api_key) == ('run-model', 'http://release/v1', 'run-secret')
    assert config.loaded_from == ['OPENAI_MODEL', 'OPENAI_API_KEY', 'OPENAI_BASE_URL']
    assert config.public()['credential_present'] and 'secret' not in json.dumps(config.public())


@pytest.mark.parametrize('name,value', [('PROVIDER', 'unsupported'), ('THINKING', 'automatic'),
    ('MAX_TOKENS', '1.5'), ('MAX_TOKENS', '0'), ('TIMEOUT_SECONDS', 'oops'), ('TIMEOUT_SECONDS', '-1'),
    ('TEMPERATURE', 'hot'), ('TEMPERATURE', 'nan'), ('API_KEY_REQUIRED', 'maybe')])
def test_invalid_model_config(release, monkeypatch, name, value):
    monkeypatch.setenv('NSBI_MODEL_' + name, value)
    with pytest.raises(ModelError, match='NSBI_MODEL_' + name):
        ModelConfig.from_environment(release)


@pytest.mark.parametrize('value,required', [('0', False), ('false', False), ('1', True), ('true', True)])
def test_authentication_override(release, monkeypatch, value, required):
    monkeypatch.setenv('NSBI_MODEL_PROVIDER', 'local')
    monkeypatch.setenv('NSBI_MODEL_API_KEY_REQUIRED', value)
    assert ModelConfig.from_environment(release).auth_required is required


def test_invalid_url_never_dispatched(release, monkeypatch, request_log):
    monkeypatch.setenv('NSBI_MODEL_BASE_URL', 'file:///tmp/model')
    with pytest.raises(ModelError, match='base_url'):
        ModelClient(ModelConfig.from_environment(release)).chat([])
    assert not request_log


def test_probe_cli(release, tmp_path, monkeypatch, request_log, capsys):
    run = tmp_path / 'run'
    run.mkdir()
    (run / '.env.local').write_text('NSBI_MODEL_PROVIDER=local\nNSBI_MODEL_NAME=llm\nNSBI_MODEL_API_KEY=fixture-secret\n')
    monkeypatch.setenv('NSBI_RUN_ROOT', str(run))
    monkeypatch.setattr(sys, 'argv', ['nsbi_agent', 'probe-model'])
    assert cli.main() == 0
    output = capsys.readouterr().out
    assert 'fixture-secret' not in output
    assert json.loads(output)['probe']['ok'] and json.loads(output)['config']['provider'] == 'local'
    assert request_log[-1][1]['max_tokens'] == 8

    def deny(request, timeout):
        key = request.get_header('Authorization')
        raise urllib.error.HTTPError(request.full_url, 401, key, {}, io.BytesIO(key.encode()))

    monkeypatch.setattr(model_client.urllib.request, 'urlopen', deny)
    assert cli.main() == 1
    output = capsys.readouterr().out
    assert 'fixture-secret' not in output and '401' in json.loads(output)['probe']['error']
    monkeypatch.setenv('NSBI_MODEL_PROVIDER', 'unknown')
    assert cli.main() == 1 and 'NSBI_MODEL_PROVIDER' in json.loads(capsys.readouterr().out)['probe']['error']


def test_probe_scrubs_echoed_credentials(release, monkeypatch, capsys):
    secret = 'echoed-token'
    monkeypatch.setenv('DEEPSEEK_API_KEY', secret)
    monkeypatch.setenv('DEEPSEEK_BASE_URL', 'https://user:password@host/v1?token=' + secret)
    monkeypatch.setattr(sys, 'argv', ['nsbi_agent', 'probe-model'])
    response = {'choices': [{'message': {'content': 'ok ' + secret}}], 'model': secret,
                'usage': {'provider_metadata': [secret]}}
    monkeypatch.setattr(ModelClient, '_post', lambda self, payload: response)
    assert cli.main() == 0
    output = capsys.readouterr().out
    assert secret not in output and 'password' not in output
    assert json.loads(output)['config']['base_url'] == 'https://host/v1'


@pytest.mark.parametrize('consumer', ['task', 'plot'])
def test_workflow_consumers_load_run_credentials(release, tmp_path, monkeypatch, request_log, consumer):
    run = tmp_path / 'run'
    run.mkdir()
    monkeypatch.setenv('NSBI_RUN_ROOT', str(run))
    (run / '.env.local').write_text('NSBI_MODEL_PROVIDER=local\nNSBI_MODEL_NAME=site-model\n')
    (release / '.env.local').write_text('NSBI_MODEL_PROVIDER=deepseek\n')
    task = tasks.create_task('simulate')
    if consumer == 'task':
        def complete(controller, snapshot):
            controller.client.chat([])
            return {**snapshot, 'status': 'completed', 'stage': 'done'}

        monkeypatch.setattr(TaskController, 'start', complete)
        summary = runner.run_task(task)
        assert summary['exit_code'] == 0 and summary['model']['provider'] == 'local'
    else:
        store = TaskStore(task.parent).create()
        table = store.write_json('analysis.json', {'bins': [1]})
        store.save_state({'status': 'completed', 'delivery': {'plot': 'plot.png', 'table': str(table)}})
        assert plot_questions.answer_question(task, 'What is the bin count?', []) == 'ok'
    assert request_log[-1][1]['model'] == 'site-model'
    assert not request_log[-1][0].has_header('Authorization')


def test_dynamic_roots(release, tmp_path, monkeypatch):
    monkeypatch.delenv('TMPDIR', raising=False)
    assert state.scratch_root() is None and state.run_root() == release
    monkeypatch.setenv('NSBI_RUN_ROOT', '')
    assert state.workspace_root() == release / 'workspace'
    run = tmp_path / 'run'
    monkeypatch.setenv('NSBI_RUN_ROOT', str(run / '..' / 'run'))
    monkeypatch.setenv('TMPDIR', str(tmp_path / 'node-tmp'))
    assert state.scratch_root() == tmp_path / 'node-tmp'
    monkeypatch.setenv('NSBI_SCRATCH_ROOT', str(tmp_path / 'scratch'))
    assert state.scratch_root() == tmp_path / 'scratch'
    assert state.run_root() == run and state.memory_root() == run / 'memory'
    assert state.tasks_root() == run / 'workspace/tasks'


@pytest.mark.parametrize('name,value', [('NSBI_RUN_ROOT', 'relative'), ('NSBI_RUN_ROOT', '/a b'),
    ('NSBI_RUN_ROOT', '/a\nb'), ('NSBI_RUN_ROOT', '/a\x7fb'), ('TMPDIR', '/a\tb'), ('NSBI_SCRATCH_ROOT', '/a b')])
def test_invalid_roots(release, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        (state.run_root if name == 'NSBI_RUN_ROOT' else state.scratch_root)()


def test_relocated_tasks_and_memory(release, tmp_path, monkeypatch):
    run = tmp_path / 'run'
    monkeypatch.setenv('NSBI_RUN_ROOT', str(run))
    task = tasks.create_task('simulate')
    assert task == run / 'workspace/tasks/task1/task1.json' == tasks.task_path('1')
    assert tasks.list_tasks() == [('task1', 'created')]
    assert runner.load_task_file(task)['workspace'] == str(task.parent)
    store = TaskStore(task.parent).create()
    entry = {'applies_to': {'backend': 'madgraph'}, 'lesson': 'test lesson'}
    candidate = experience.save_candidate(store, entry)
    assert Path(candidate['path']).parent == run / 'memory/candidates'
    assert not experience.retrieve(store, {'backend': 'madgraph'})['matched']
    admitted = experience.persist_entry(store, entry, 'digest')
    assert Path(admitted['path']) == run / 'memory/entries/digest.json'
    assert experience.retrieve(store, {'backend': 'madgraph'})['matched'][0]['path'] == admitted['path']
    assert list(release.iterdir()) == []

    monkeypatch.setattr(tasks, 'TASKS_ROOT', str(tmp_path / 'legacy'))
    assert tasks.list_tasks() == []
    assert tasks.create_task('second') == tasks.task_path('1') == tmp_path / 'legacy/task1/task1.json'
    assert tasks.list_tasks() == [('task1', 'created')]


def test_runner_confines_workspace(release, tmp_path, monkeypatch):
    run = tmp_path / 'run'
    monkeypatch.setenv('NSBI_RUN_ROOT', str(run))
    task = tasks.create_task('simulate')
    link = run / 'workspace/link'
    link.symlink_to(release, target_is_directory=True)
    payload = json.loads(task.read_text())
    for invalid in (run, run / 'workspace', release / 'workspace/task1', link / 'task1'):
        task.write_text(json.dumps({**payload, 'workspace': str(invalid)}))
        assert runner.run_task(task)['exit_code'] == runner.EXIT_INVALID
    assert list(release.iterdir()) == []


@pytest.mark.parametrize('layout', ['external', 'default'])
def test_tools_and_job_paths(release, tmp_path, monkeypatch, layout):
    if layout != 'default':
        run = tmp_path / 'persistent'
        monkeypatch.setenv('NSBI_RUN_ROOT', str(run))
    store = TaskStore(tasks.create_task('first').parent).create()
    other = tasks.create_task('second').parent
    docs = release / 'docs'
    docs.mkdir()
    manager = jobs.JobManager(store)
    toolbox = tools.ToolBox(store, manager)
    assert toolbox.resolve_read('own') == store.workspace / 'own'
    assert toolbox.resolve_write('own') == store.workspace / 'own'
    assert toolbox.resolve_cwd(None) == store.workspace and toolbox.resolve_cwd(str(docs)) == docs
    assert toolbox.resolve_read(str(docs)) == docs
    link = store.workspace / 'link'
    link.symlink_to(other, target_is_directory=True)
    for invalid in (other, link, tmp_path):
        with pytest.raises(tools.ToolError):
            toolbox.resolve_read(str(invalid))
        with pytest.raises(tools.ToolError):
            toolbox.resolve_cwd(str(invalid))
        with pytest.raises(ValueError):
            manager.start('invalid', 'true', str(invalid))
    for invalid in (link, docs):
        with pytest.raises(tools.ToolError):
            toolbox.resolve_write(str(invalid / 'x'))
    for cwd in (store.workspace, docs):
        record = manager.start(cwd.name, 'pwd', str(cwd))
        assert record['host'] == jobs.socket.gethostname()
        os.waitpid(record['pid'], 0)
        assert manager.status(record)['exit_code'] == 0 and Path(record['log']).read_text().strip() == str(cwd)


@pytest.mark.parametrize('exit_code,expected', [(None, 'remote_running'), (0, 'completed'), (17, 'failed')])
def test_remote_job_never_touches_local_pid(tmp_path, monkeypatch, exit_code, expected):
    store = TaskStore(tmp_path / 'task').create()
    directory = store.jobs_dir / 'remote'
    directory.mkdir()
    exit_file = directory / 'exit_code'
    record = {'job_id': 'remote', 'host': 'node-a', 'pid': os.getpid(), 'exit_code_file': str(exit_file)}
    if exit_code is not None:
        exit_file.write_text(str(exit_code))
    monkeypatch.setattr(jobs.socket, 'gethostname', lambda: 'node-b')
    for obj, name in [(jobs.os, 'kill'), (jobs.os, 'killpg'), (jobs, '_process_identity')]:
        monkeypatch.setattr(obj, name, lambda *args: pytest.fail('unexpected local PID access'))
    manager = jobs.JobManager(store)
    status = manager.status(record)
    assert (status['status'], status['exit_code']) == (expected, exit_code)
    store.write_json('jobs/remote/job.json', record)
    updates = TaskController(store, None, {}).node_await_job({'job': record})
    if exit_code is None:
        assert updates['stage'] == 'wait' and updates['status'] == 'waiting_job'
        assert 'node-a' in status['log_tail']
    else:
        assert updates['stage'] == 'check_sample' and updates['job']['exit_code'] == exit_code
    assert manager.cancel(record)['cancel_confirmed'] is False
    assert store.events()[-1]['kind'] == 'job_cancel_host_mismatch'


@pytest.mark.parametrize('script', ['run.sh', 'scripts/run_batch.sh'])
def test_wrapper_cache_and_batch_resources(tmp_path, script):
    release = tmp_path / 'release'
    wrapper = release / script
    wrapper.parent.mkdir(parents=True)
    shutil.copy(PROJECT_ROOT / script, wrapper)
    python = release / '.venv/bin/python'
    python.parent.mkdir(parents=True)
    python.write_text('#!/bin/sh\nprintf "%s\\n" "$XDG_CACHE_HOME" "$TMPDIR" "$@"\n')
    python.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k not in ('XDG_CACHE_HOME', 'NSBI_CACHE_DIR', 'NSBI_RUN_ROOT')}
    env.update(NSBI_CORES='6', NSBI_JOB_TIMEOUT='123', TMPDIR=str(tmp_path / 'node'))
    for key, value, expected in [(None, None, release / '.cache'),
                                 ('NSBI_RUN_ROOT', tmp_path / 'run', tmp_path / 'run/.cache'),
                                 ('NSBI_CACHE_DIR', tmp_path / 'cache', tmp_path / 'cache'),
                                 ('XDG_CACHE_HOME', tmp_path / 'xdg', tmp_path / 'xdg')]:
        if key:
            env[key] = str(value)
        output = subprocess.check_output([wrapper, 'input file'], env=env, text=True).splitlines()
        assert output[:2] == [str(expected), env['TMPDIR']]
        if script == 'scripts/run_batch.sh':
            assert output[2:] == ['-I', '-B', 'scripts/run_task.py', '--request-file', 'input file',
                                  '--cores', '6', '--job-timeout', '123']


def test_condor_submission_defaults_and_overrides():
    fields = dict(line.split(' = ', 1) for line in (PROJECT_ROOT / 'deploy/nikhef/job.sub').read_text().splitlines()
                  if ' = ' in line and not line.startswith('#'))
    assert fields['request_cpus'] == '$(cpus:2)'
    assert fields['request_memory'] == '$(memory:4GB)' and fields['request_disk'] == '$(disk:8GB)'
    assert fields['+JobCategory'] == '"$(job_category:short)"'
    assert 'NSBI_CORES=' + fields['request_cpus'] in fields['environment']
    run = '$(run_root:$(project_root))'
    assert 'NSBI_RUN_ROOT=' + run in fields['environment']
    for key, suffix in [('log', 'log'), ('output', 'out'), ('error', 'err')]:
        assert fields[key] == f'{run}/workspace/batch_logs/job.$(Cluster).{suffix}'


@pytest.mark.parametrize('layout', ['nested', 'ancestor', 'symlink'])
def test_run_root_requires_disjoint_directories(release, tmp_path, monkeypatch, layout):
    path = {'nested': release / 'persistent', 'ancestor': tmp_path, 'symlink': tmp_path / 'alias'}[layout]
    if layout == 'symlink':
        path.symlink_to(release / 'persistent')
    monkeypatch.setenv('NSBI_RUN_ROOT', str(path))
    with pytest.raises(ValueError, match='NSBI_RUN_ROOT'):
        tasks.create_task('simulate')
    assert not (path / 'workspace').exists()


def test_exported_provider_endpoint_and_key_win_across_aliases(release, tmp_path, monkeypatch, request_log):
    run = tmp_path / 'run'
    run.mkdir()
    (run / '.env.local').write_text('NSBI_MODEL_BASE_URL=http://old-local/v1\nNSBI_MODEL_API_KEY=old-key\n'
                                    'NSBI_MODEL_NAME=ignored-name\nDEEPSEEK_API_KEY=unused\n')
    (release / '.env.local').write_text('NSBI_MODEL_API_KEY_ENV=OLD_TOKEN\n')
    for name, value in {'NSBI_MODEL_PROVIDER': 'openai', 'OPENAI_MODEL': 'approved-model',
                        'OPENAI_BASE_URL': 'https://approved/v1', 'OPENAI_API_KEY': 'exported-key'}.items():
        monkeypatch.setenv(name, value)
    config = ModelConfig.from_environment(release, run)
    ModelClient(config).chat([])
    req, body, _ = request_log[-1]
    assert (req.full_url, req.get_header('Authorization'), body['model']) == (
        'https://approved/v1/chat/completions', 'Bearer exported-key', 'approved-model')
    assert config.loaded_from == []
    assert not {'NSBI_MODEL_BASE_URL', 'NSBI_MODEL_API_KEY', 'DEEPSEEK_API_KEY', 'NSBI_MODEL_API_KEY_ENV'} & os.environ.keys()


@pytest.mark.parametrize('reasoning', ['original reasoning\n', '', None])
def test_tool_call_round_trip_preserves_provider_context(tmp_path, monkeypatch, reasoning):
    from nsbi_agent.workflow.agent import run_stage
    store = TaskStore(tmp_path / 'task').create()
    client = ModelClient(ModelConfig(thinking='enabled'))
    def post(payload):
        messages = payload['messages']
        if len(messages) == 2:
            function = {'name': 'read_file', 'arguments': '{"path":"missing"}'}
            message = {'reasoning_content': reasoning}
        else:
            assistant = next(msg for msg in messages if msg['role'] == 'assistant')
            assert ('reasoning_content' in assistant) == (reasoning is not None)
            assert assistant.get('reasoning_content') == reasoning
            function = {'name': 'finish_stage', 'arguments': '{"stage":"prepare_cards","complete":true,"summary":"done"}'}
            message = {}
        message['tool_calls'] = [{'id': 'call', 'type': 'function', 'function': function}]
        return {'choices': [{'message': message}]}
    monkeypatch.setattr(client, '_post', post)
    run_stage(store, client, 'prepare_cards', 'test', tools.ToolBox(store, jobs.JobManager(store)), max_steps=2)


def test_invalid_model_config_preserves_resumable_checkpoint(release, monkeypatch):
    task = tasks.create_task('review')
    store = TaskStore(task.parent).create()
    saved = runner.initial_state(runner.load_task_file(task))
    saved.update(stage='wait', status='waiting_job')
    store.save_state(saved)
    before = store.state_path.read_bytes()
    (release / '.env.local').write_text('NSBI_MODEL_THINKING=invalid\n')
    assert runner.run_resume(task)['exit_code'] == runner.EXIT_INVALID
    assert store.state_path.read_bytes() == before
    (release / '.env.local').write_text('NSBI_MODEL_THINKING=enabled\n')
    monkeypatch.setattr(TaskController, 'start', lambda _, state: {**state, 'status': 'completed'})
    assert runner.run_resume(task)['exit_code'] == 0


def test_resume_launch_applies_allocation_to_generator(release, monkeypatch):
    task = tasks.create_task('generate', runtime={'cores': 9, 'require_card_review': False})
    store = TaskStore(task.parent).create()
    script = store.workspace / 'generate.sh'
    script.write_text('echo "$NSBI_CORES" > cores.used\n')
    saved = runner.initial_state(runner.load_task_file(task))
    saved.update(stage='launch', proposed_job={'cwd': str(store.workspace), 'script': str(script)})
    store.save_state(saved)
    monkeypatch.setenv('NSBI_CORES', '3')
    def launch(controller, state):
        assert state['runtime']['cores'] == 3
        monkeypatch.delenv('NSBI_CORES')  # The generator must receive the runtime value explicitly.
        updates = controller.node_launch(state)
        os.waitpid(updates['job']['pid'], 0)
        return {**state, **updates}
    monkeypatch.setattr(TaskController, 'start', launch)
    assert runner.run_resume(task)['exit_code'] == runner.EXIT_WAITING
    assert (store.workspace / 'cores.used').read_text().strip() == '3'


def test_unconfirmed_remote_timeout_stays_resumable(release, monkeypatch):
    task = tasks.create_task('remote-timeout')
    store = TaskStore(task.parent).create()
    exit_file = store.jobs_dir / 'remote/exit'
    record = {'job_id': 'remote', 'host': jobs.socket.gethostname() + '-other', 'started_epoch': 1,
              'timeout_seconds': 1, 'exit_code_file': str(exit_file)}
    store.write_json('jobs/remote/job.json', record)
    controller = TaskController(store, None, {})
    updates = controller.node_await_job({'job': record})
    assert updates['stage'] == 'awaiting_user' and updates['status'] == 'awaiting_user'
    assert updates['question_return'] == 'await_job' and updates['job']['cancel_confirmed'] is False

    saved = {**runner.initial_state(runner.load_task_file(task)), **updates}
    store.save_state(saved)
    still_paused = runner.run_resume(task)
    assert still_paused['exit_code'] == runner.EXIT_AWAITING_USER

    exit_file.write_text('0')
    monkeypatch.setattr(TaskController, 'start', lambda self, s: {**s, **self.node_await_job(s)})
    resumed = runner.run_resume(task)
    assert resumed['stage'] == 'check_sample'


@pytest.mark.parametrize('setting', ['NSBI_MODEL_BASE_URL=file:///tmp/model', 'NSBI_MODEL_API_KEY=', 'OPENAI_MODEL='])
def test_model_settings_discovered_at_dispatch_preserve_checkpoint(release, monkeypatch, setting):
    task = tasks.create_task('simulate')
    store = TaskStore(task.parent).create()
    saved = runner.initial_state(runner.load_task_file(task))
    saved.update(stage='plan_resolve', status='running')
    store.save_state(saved)
    before = store.state_path.read_bytes()
    for name, value in [('NSBI_MODEL_PROVIDER', 'openai'), ('OPENAI_MODEL', 'test'), ('OPENAI_API_KEY', 'test')]:
        monkeypatch.setenv(name, value)
    key, _, value = setting.partition('=')
    monkeypatch.setenv(key, value)
    monkeypatch.setattr(TaskController, 'node_plan_resolve',
                        lambda self, s: self._run_agent_stage(s, 'plan_resolve', 'test'))
    assert runner.run_resume(task)['exit_code'] == runner.EXIT_INVALID
    assert store.state_path.read_bytes() == before


def test_tool_started_job_inherits_interactive_task_cores(release):
    store = TaskStore(tasks.create_task('interactive').parent).create()
    controller = TaskController(store, None, {'runtime': {'cores': 4}})
    toolbox = tools.ToolBox(store, controller.jobs)
    record = toolbox.tool_start_job({'name': 'allocation', 'command': 'echo "$NSBI_CORES"'})
    os.waitpid(record['pid'], 0)
    assert Path(record['log']).read_text().strip() == '4'
