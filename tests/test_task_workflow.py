"""Tests for the single-Agent workflow: state, tools, jobs, routing, memory and CLI."""
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from nsbi_agent.models.catalog import CatalogError
from nsbi_agent.workflow import checks, jobs, runner, tools
from nsbi_agent.optional import experience
from nsbi_agent.workflow.graph import TaskController
from nsbi_agent.workflow.model_client import ModelConfig, Usage, load_project_credentials
from nsbi_agent.workflow.state import PROJECT_ROOT, TaskStore, json_fingerprint

def _minimal_task(workspace):
    return {'task_id': 'pytest-task', 'user_request': 'generate 1000 events',
            'workspace': str(workspace)}

def _write_task(tmp_path, payload):
    path = tmp_path / 'task.json'
    path.write_text(json.dumps(payload), encoding='utf-8')
    return path

# -- 1. task file validation -------------------------------------------------
def test_load_task_file_accepts_minimal_task(tmp_path):
    """A minimal task gets defaults and its resolved file path recorded."""
    workspace = PROJECT_ROOT / 'workspace' / 'pytest-workflow-load'
    path = _write_task(tmp_path, _minimal_task(workspace))
    task = runner.load_task_file(path)
    assert task['task_id'] == 'pytest-task' and task['runtime'] == runner.DEFAULT_RUNTIME
    assert task['fixtures'] == [] and task['experience'] == {} and task['analysis'] == {}
    assert task['task_type'] == 'generation' and task['task_file'] == str(path.resolve())

@pytest.mark.parametrize('mutate', [
    lambda t: t.pop('task_id'), lambda t: t.pop('user_request'),
    lambda t: t.update(workspace='workspace/relative'),
    lambda t: t.update(workspace='/tmp/outside-project'),
    lambda t: t.update(runtime={'max_repairs': 0}), lambda t: t.update(runtime={'cores': -1}),
    lambda t: t.update(runtime={'job_timeout_seconds': 0}),
    lambda t: t.update(runtime={'max_repairs': 'two'}),
])
def test_load_task_file_rejects_invalid_tasks(tmp_path, mutate):
    """Missing fields, a bad workspace or a non-positive runtime exit invalid."""
    payload = _minimal_task(PROJECT_ROOT / 'workspace' / 'pytest-workflow-load')
    mutate(payload)
    with pytest.raises(runner.TaskFileError) as info:
        runner.load_task_file(_write_task(tmp_path, payload))
    assert info.value.exit_code == runner.EXIT_INVALID

# -- 2. durable state --------------------------------------------------------
def test_task_store_state_checkpoints_events_and_atomic_json(tmp_path):
    """State round-trips, each save appends a checkpoint, events append, no .tmp stays."""
    store = TaskStore(tmp_path / 'workspace').create()
    assert store.events_path.is_file() and store.checks_dir.is_dir()
    store.save_state({'task_id': 't1', 'stage': 'allocate', 'status': 'running'})
    store.save_state({'task_id': 't1', 'stage': 'check_spec', 'status': 'running'})
    assert store.load_state()['stage'] == 'check_spec' and store.checkpoint_stages() == [
        'allocate', 'check_spec']
    store.event('tool_call', tool='read_file')
    store.event('node', name='allocate')
    records = store.events()
    assert [(record['kind'], record.get('tool')) for record in records] == [
        ('tool_call', 'read_file'), ('node', None)]
    store.write_json('nested/data.json', {'ok': True})
    assert store.read_json('nested/data.json') == {'ok': True}
    assert not list(store.workspace.rglob('*.tmp'))

# -- 3. tool confinement -----------------------------------------------------
@pytest.fixture
def toolbox(tmp_path, monkeypatch):
    """A ToolBox whose fake project root is tmp_path, so both boundaries are testable."""
    monkeypatch.setattr(tools, 'PROJECT_ROOT', tmp_path)
    store = TaskStore(tmp_path / 'workspace').create()
    return tools.ToolBox(store, jobs.JobManager(store))

def test_toolbox_confines_writes_reads_lists_and_finishes(toolbox):
    """Writes stay in the workspace, reads inside the project, finish_stage is recorded."""
    result = toolbox.execute('write_file', {'path': 'notes/a.txt', 'content': 'hello'})
    assert Path(result['path']).read_text(encoding='utf-8') == 'hello'
    outside = toolbox.store.workspace.parent / 'outside.txt'
    with pytest.raises(tools.ToolError):
        toolbox.execute('write_file', {'path': str(outside), 'content': 'nope'})
    assert not outside.exists()
    with pytest.raises(tools.ToolError):
        toolbox.execute('read_file', {'path': '/etc/hostname'})
    toolbox.execute('write_file', {'path': 'cards/run_card.dat', 'content': '6500.0 = ebeam1\n'})
    listing = toolbox.execute('list_dir', {'path': 'cards'})
    assert [entry['name'] for entry in listing['entries']] == ['run_card.dat']
    read = toolbox.execute('read_file', {'path': 'cards/run_card.dat'})
    assert read['content'] == '6500.0 = ebeam1\n' and read['truncated'] is False
    declaration = {'stage': 'plan_resolve', 'complete': True, 'summary': 'request resolved',
                   'artifacts': {'request': 'request.json'}}
    assert toolbox.execute('finish_stage', declaration)['accepted'] is True
    assert toolbox.finished == declaration

def test_visual_inspection_tool_is_absent():
    assert 'view_image' not in {schema['function']['name'] for schema in tools.TOOL_SCHEMAS}


# -- 4. background jobs ------------------------------------------------------
def test_job_manager_sleep_job_runs_to_completion(tmp_path, monkeypatch):
    """A 1-second job is running at start, then finishes with exit code 0 recorded."""
    monkeypatch.setattr(jobs, 'PROJECT_ROOT', tmp_path)
    store = TaskStore(tmp_path / 'workspace').create()
    manager = jobs.JobManager(store)
    cwd = store.workspace / 'run'
    cwd.mkdir()
    record = manager.start(name='sleeper', command='sleep 1', cwd=str(cwd), timeout_seconds=30)
    assert record['status'] == 'running' and manager.status(record)['status'] == 'running'
    assert Path(record['exit_code_file']).name == 'exit_code'
    deadline = time.time() + 15
    while manager.status(record)['status'] == 'running' and time.time() < deadline:
        time.sleep(0.2)
    finished = manager.status(record)
    assert finished['status'] == 'finished' and finished['exit_code'] == 0
    assert Path(record['exit_code_file']).is_file()

# -- 5. graph routing --------------------------------------------------------
class FakeClient:
    """Minimal chat transport: replays canned responses, never uses the network."""
    def __init__(self, responses=None):
        self.responses, self.calls = list(responses or []), 0

    def chat(self, messages, tools=None, max_tokens=None):
        self.calls += 1
        return self.responses.pop(0)

def _finish_response(stage, **declaration):
    arguments = {'stage': stage, 'complete': True, 'summary': 'stage done', **declaration}
    call = {'id': 'call-1', 'type': 'function',
            'function': {'name': 'finish_stage', 'arguments': json.dumps(arguments)}}
    return {'content': '', 'finish_reason': 'tool_calls', 'model': 'fake', 'latency_s': 0.0,
            'usage': {'prompt_tokens': 5, 'completion_tokens': 2}, 'tool_calls': [call]}

def _controller(tmp_path, client=None):
    store = TaskStore(tmp_path / 'workspace').create()
    task = {'task_type': 'generation',
            'runtime': {'max_repairs': 2, 'cores': 1, 'job_timeout_seconds': 60}}
    return TaskController(store, client or FakeClient(), task)

def test_check_spec_repairs_then_fails_at_budget(tmp_path, monkeypatch):
    """A failed spec triggers one repair; failure at the repair budget stops the task."""
    failed = {'number': 2, 'status': 'failed', 'errors': ['beam energy mismatch'], 'path': None,
              'review_items': [], 'failed_checks': [], 'summary': {}}
    monkeypatch.setattr(checks, 'run_spec_check', lambda store, state, version: dict(failed))
    controller = _controller(tmp_path)
    repaired = controller.node_check_spec({'task_id': 't', 'repairs': 0})
    assert repaired['stage'] == 'plan_resolve' and repaired['repairs'] == 1
    assert repaired['repair_feedback']['check'] == 2
    exhausted = controller.node_check_spec({'task_id': 't', 'repairs': 2})
    assert exhausted['status'] == 'failed' and exhausted['stage'] == 'failed'


def _confirmed_form_with_failed_spec(tmp_path, monkeypatch, client, *, user_text='Generate electron pairs.',
                                     require_review=False):
    controller = _controller(tmp_path, client)
    form = {'values': {'simulation.process': 'p p > e+ e-', 'simulation.model.restriction': 'full',
                       'production.qcd_order': 0, 'production.qed_order': 2}}
    controller.task.update(user_request=user_text, parameter_form=form)
    controller.task['runtime']['require_parameter_review'] = require_review
    state = {'task_id': 't', 'parameter_seed': 7, 'repairs': 0}
    state.update(controller.node_plan_resolve(state))
    if require_review:
        review = state['parameter_review']
        assert not (review['errors'] or review['conflicts'] or review['missing'])
        form['confirmation'] = review['confirmation']
        state.update(controller.node_plan_resolve(state))
    assert state['stage'] == 'check_spec'

    actual = state['request']['simulation']['generation']['nevents']
    failed = {'number': 2, 'version': 1, 'status': 'failed', 'path': None, 'summary': {},
              'review_items': [], 'bindings': {'request_sha256': state['request_sha256']},
              'failed_checks': [('generation.nevents', 1200, actual)],
              'errors': ['generation.nevents: expected 1200 events']}
    monkeypatch.setattr(checks, 'run_spec_check', lambda *_: failed)
    state.update(controller.node_check_spec(state))
    assert state['stage'] == 'plan_resolve'
    return controller, state


def _spec_repair_prompts(controller):
    prompts = []
    for line in controller.store.trajectory_path.read_text(encoding='utf-8').splitlines():
        row = json.loads(line)
        if row['kind'] == 'model_request' and row['stage'] == 'plan_resolve':
            prompt = row['messages'][1]['content']
            if '"checker_feedback": {' in prompt:
                prompts.append(prompt)
    return prompts


def test_form_spec_feedback_reaches_model_and_survives_clarification(tmp_path, monkeypatch):
    original = _finish_response('plan_resolve', request={'simulation.generation.nevents': 1000})
    question = _finish_response('plan_resolve')
    question['tool_calls'][0]['function'] = {
        'name': 'ask_user', 'arguments': json.dumps({'field': 'simulation.generation.nevents',
                                                    'question': 'How many events should be generated?'})}
    revised = _finish_response('plan_resolve', request={'simulation.generation.nevents': 1200})
    client = FakeClient([original, question, revised])
    controller, state = _confirmed_form_with_failed_spec(tmp_path, monkeypatch, client, require_review=True)
    state.update(controller.node_plan_resolve(state))
    assert state['question_return'] == 'plan_resolve'
    assert state['user_questions'][0]['question'] == 'How many events should be generated?'

    state['clarifications'] = [{'question': 'How many events should be generated?', 'answer': 'Use 1200 events.'}]
    updates = controller.node_plan_resolve(state)
    first, resumed = _spec_repair_prompts(controller)
    for prompt in (first, resumed):
        assert '"failed_checks": [' in prompt and '"generation.nevents"' in prompt
        assert 'generation.nevents: expected 1200 events' in prompt
    assert 'Use 1200 events.' in resumed
    assert updates['question_return'] == 'parameter_review'
    assert updates['parameter_review']['values']['simulation.generation.nevents'] == 1200
    assert updates['parameter_review']['errors'] == []
    assert not updates['parameter_confirmation']
    assert client.calls == 3


@pytest.mark.parametrize('case', ['unchanged', 'edited', 'manual-only'])
def test_form_spec_repair_is_one_time_and_bound_to_checked_request(tmp_path, monkeypatch, case):
    original = _finish_response('plan_resolve', request={'simulation.generation.nevents': 1000})
    client = FakeClient([] if case == 'manual-only' else [original, original])
    user_text = '' if case == 'manual-only' else 'Generate electron pairs.'
    controller, state = _confirmed_form_with_failed_spec(tmp_path, monkeypatch, client, user_text=user_text,
                                                         require_review=case == 'edited')

    if case == 'edited':
        controller.task['parameter_form']['values']['analysis.bins'] = 14
    for _ in range(2):
        state.update(controller.node_plan_resolve(state))
        errors = state['parameter_review']['errors']
        assert errors == ([] if case == 'edited' else ['generation.nevents: expected 1200 events'])
        assert state['question_return'] == 'parameter_review'

    assert len(_spec_repair_prompts(controller)) == (1 if case == 'unchanged' else 0)
    assert client.calls == {'unchanged': 2, 'edited': 1, 'manual-only': 0}[case]


@pytest.mark.parametrize('process,field', [
    (None, 'shape'),
    (' ', 'shape'),
    ({'initial_state': [2212, 2212], 'final_state': ['z', 'h']}, 'initial_state'),
    ({'initial_state': ['p', 'p'], 'final_state': [23, 25]}, 'final_state'),
    ({'initial_state': ['p', 'p'], 'final_state': ['z', ' ']}, 'final_state'),
    ({'initial_state': 'p p', 'final_state': ['z', 'h']}, 'initial_state'),
    ({'initial_state': ['p', 'p'], 'final_state': []}, 'final_state'),
    ({'initial_state': ['p', 'p'], 'final_state': ['z', 'h'], 'multiparticles': []}, 'multiparticles'),
    ({'initial_state': ['p', 'p'], 'final_state': ['z', 'h'], 'multiparticles': {'p': 'u d'}}, 'multiparticles.p'),
    ({'initial_state': ['p', 'p'], 'final_state': ['z', 'h'], 'multiparticles': {'p': ['g', 2]}}, 'multiparticles.p'),
    ({'initial_state': ['p', 'p'], 'final_state': ['z', 'h'], 'multiparticles': {'': ['g']}}, 'alias_name'),
])
def test_bad_process_shape_routes_to_planner_repair(tmp_path, process, field):
    controller = _controller(tmp_path)
    request = {'simulation': {'process': process}, 'analysis': {'pair_pdg_ids': [23, 25]}}
    updates = controller.node_check_spec({'task_id': 't', 'repairs': 0, 'request': request})
    assert updates['stage'] == 'plan_resolve'
    assert updates['repairs'] == 1 and updates['repair_feedback']['check'] == 2
    failed_checks = updates['repair_feedback']['record']['failed_checks']
    assert any(name == f'process.{field}' and 'MadGraph' in expected
               for name, expected, _ in failed_checks)


@pytest.mark.parametrize('final_state,stage', [
    ([23, 25], 'plan_resolve'), (['z', 'h'], 'dispositions'),
])
def test_process_shape_is_checked_before_unsupported_model(tmp_path, final_state, stage):
    controller = _controller(tmp_path)
    request = {'simulation': {
        'process': {'initial_state': ['p', 'p'], 'final_state': final_state},
        'model': {'family': 'other'},
    }}
    updates = controller.node_check_spec({'task_id': 't', 'repairs': 0, 'request': request})
    assert updates['stage'] == stage


def test_process_particle_names_keep_integer_analysis_ids(tmp_path):
    controller = _controller(tmp_path)
    process = {'initial_state': ['p', 'p'], 'final_state': ['Z', 'h'],
               'multiparticles': {'p': ['g', 'u', 'u~']}}
    request = {'simulation': {'process': process}, 'analysis': {'pair_pdg_ids': [23, 25]}}
    updates = controller.node_check_spec({'task_id': 't', 'repairs': 0, 'request': request})
    assert updates['stage'] == 'prepare_cards'
    assert request['analysis']['pair_pdg_ids'] == [23, 25]

def test_prepare_cards_passes_effective_task_wording_alongside_confirmed_settings(tmp_path):
    workspace = tmp_path / 'workspace'
    artifacts = {role: str(workspace / f'{role}.dat')
                 for role in ('param_card', 'run_card', 'process_card')}
    script = workspace / 'run_events.sh'
    client = FakeClient([_finish_response(
        'prepare_cards', artifacts=artifacts,
        proposed_job={'script': str(script), 'cwd': str(workspace)},
    )])
    controller = _controller(tmp_path, client)
    controller.task.update(user_request='Previous wording', parameter_form={})
    controller.task['runtime']['require_card_review'] = False  # Scripted card-agent artifact reply.
    for path in [*(Path(name) for name in artifacts.values()), script]:
        path.write_text('', encoding='utf-8')
    process = 'p p > z, z > e+ e- QED=1'
    request = {'simulation': {'process': process}, 'production': {'qed_order': 2}}
    effective_text = 'Do not allow QCD vertices anywhere in the process.'
    state = {'task_id': 't', 'workspace': str(workspace), 'user_request': effective_text,
             'request': request, 'request_sha256': json_fingerprint(request),
             'parameter_confirmation': 'confirmed'}
    assert controller.node_prepare_cards(state)['stage'] == 'inject_fixture'
    rows = [json.loads(line) for line in controller.store.trajectory_path.read_text(encoding='utf-8').splitlines()]
    first_prompt = next(row['messages'][1]['content'] for row in rows if row['kind'] == 'model_request')
    assert effective_text in first_prompt and process in first_prompt
    assert 'Previous wording' not in first_prompt


def test_check_cards_needs_review_then_dispositions(tmp_path, monkeypatch):
    """needs_review routes to dispositions; a complete topic set returns to launch."""
    topics = ['beam_energy', 'pdf_set', 'jet_cut']
    review = {'number': 3, 'status': 'needs_review', 'path': '/tmp/check3.json', 'summary': {},
              'failed_checks': [], 'errors': [], 'review_items': [{'topic': t} for t in topics],
              'bindings': {'artifact_sha256': {'run_card': 'abc'}}}
    monkeypatch.setattr(checks, 'run_card_check', lambda *args, **kwargs: dict(review))
    dispositions = [{'topic': t, 'disposition': 'accepted', 'reason': 'native value'}
                    for t in topics]
    client = FakeClient([_finish_response('dispositions', dispositions=dispositions)])
    controller = _controller(tmp_path, client)
    pending = controller.node_check_cards({'task_id': 't', 'check3_count': 0})
    assert pending['stage'] == 'dispositions' and pending['disposition_return'] == 'launch'
    assert pending['check3_count'] == 1
    resolved = controller.node_dispositions({**pending, 'task_id': 't'})
    assert resolved['stage'] == 'launch' and resolved['dispositioned'] == [3]
    assert len(resolved['dispositions']) == 3 and client.calls == 1

@pytest.mark.parametrize('state,failed', [
    ({}, False),
    ({'request': {'simulation': 'unreadable snapshot'}}, False),
    ({'request': {'simulation': {'model': {'family': 'outside checker'},
                                 'process': 'e+ e- > mu+ mu-'}}}, False),
    ({'request': {'simulation': {'process': 'e+ e- > mu+ mu-'}}}, False),
    ({'request': {'simulation': {}}}, True),
    ({'request': {'simulation': {'process': 'e+ e- > mu+ mu-',
                                 'model': {'model_id': 'SMEFTsim_U35_MwScheme_UFO',
                                           'flavour_scheme': 'MFV'}}}}, True),
], ids=['missing', 'invalid-envelope', 'needs-review', 'valid', 'failed-spec', 'model-selection-conflict'])
def test_job_failure_is_attributed_only_to_a_failed_spec(state, failed):
    assert checks.request_spec_failed(state) is failed


def test_unavailable_catalog_is_not_attributed_to_planning(monkeypatch):
    def unavailable_catalog(*args):
        raise CatalogError('CATALOG_UNAVAILABLE', 'catalog unreadable')

    monkeypatch.setattr('nsbi_agent.checkers.gate2_spec.load_catalog', unavailable_catalog)
    state = {'request': {'simulation': {'process': 'e+ e- > mu+ mu-'}}}
    assert not checks.request_spec_failed(state)


def test_await_job_routes_finished_and_lost(tmp_path, monkeypatch):
    """A finished job continues to check_sample; a lost job returns to prepare_cards."""
    controller = _controller(tmp_path)
    job_id = 'job-1'
    controller.store.write_json(f'jobs/{job_id}/job.json', {'job_id': job_id})
    base = {'task_id': 't', 'job': {'job_id': job_id}, 'repairs': 0}
    finished = {'job_id': job_id, 'status': 'finished', 'exit_code': 0, 'elapsed_s': 1.5}
    monkeypatch.setattr(jobs.JobManager, 'status', lambda self, record: dict(finished))
    updates = controller.node_await_job(dict(base))
    assert updates['stage'] == 'check_sample' and updates['status'] == 'running'
    assert updates['timing']['generator_wall_s'] == 1.5
    lost = {'job_id': job_id, 'status': 'lost', 'exit_code': None, 'elapsed_s': 2.0}
    monkeypatch.setattr(jobs.JobManager, 'status', lambda self, record: dict(lost))
    repaired = controller.node_await_job(dict(base))
    assert repaired['stage'] == 'prepare_cards' and repaired['repairs'] == 1
    assert repaired['repair_feedback']['check'] == 4

def test_inject_fixture_rewrites_one_beam_energy(tmp_path):
    """The beam fixture changes ebeam1 only and records before/after hashes."""
    controller = _controller(tmp_path)
    run_card = controller.store.workspace / 'cards' / 'run_card.dat'
    run_card.parent.mkdir(parents=True)
    run_card.write_text('# run card\n6500.0 = ebeam1  ! beam 1 energy\n'
                        '6500.0 = ebeam2  ! beam 2 energy\n', encoding='utf-8')
    state = {'task_id': 't', 'cards': {'run_card': str(run_card)}, 'fixtures': [
        {'type': 'run_card_beam_mismatch', 'field': 'ebeam1', 'from': 6500.0, 'to': 7000.0}]}
    fixture = controller.node_inject_fixture(state)['fixture']
    text = run_card.read_text(encoding='utf-8')
    assert '7000.0 = ebeam1' in text and '6500.0 = ebeam2' in text
    assert fixture['from'] == 6500.0 and fixture['to'] == 7000.0
    assert fixture['before_sha256'] != fixture['after_sha256']
    assert '7000.0' in Path(fixture['diff']).read_text(encoding='utf-8')

# -- 6. experience memory ----------------------------------------------------
def test_experience_persist_and_retrieve(tmp_path, monkeypatch):
    """An admitted entry is retrievable by an overlapping query and ignored otherwise."""
    entry_dir, candidate_dir = tmp_path / 'entries', tmp_path / 'candidates'
    monkeypatch.setattr(experience, 'ENTRY_DIR', entry_dir)
    monkeypatch.setattr(experience, 'CANDIDATE_DIR', candidate_dir)
    store = TaskStore(tmp_path / 'workspace').create()
    entry = {'lesson': 'always re-check ebeam1 after fixture injection',
             'applies_to': {'backend': 'madgraph 2.9.27', 'task': 'beam configuration'}}
    assert Path(experience.persist_entry(store, entry, 'deadbeef')['path']).is_file()
    candidate = experience.save_candidate(store, {'lesson': 'draft'})
    assert (candidate_dir / (candidate['candidate_sha256'] + '.json')).is_file()
    match = experience.retrieve(store, {'backend': 'madgraph 2.9.27',
                                        'task': 'beam configuration'})
    assert match['matched'] and match['matched'][0]['score'] > 0
    assert 'always re-check ebeam1' in match['content']
    miss = experience.retrieve(store, {'backend': 'pythia 8.3', 'task': 'histogram'})
    assert miss['matched'] == [] and miss['content'] == ''

# -- 7. model client ---------------------------------------------------------
def test_usage_and_public_config_are_safe(monkeypatch):
    """Usage.add sums tokens; public() shows credential presence but never the secret."""
    secret = 'sk-pytest-secret-value-123456'
    usage = Usage()
    usage.add({'prompt_tokens': 10, 'completion_tokens': 5,
               'prompt_tokens_details': {'cached_tokens': 4}})
    usage.add({'prompt_tokens': 3, 'completion_tokens': 2, 'prompt_cache_hit_tokens': 1})
    assert usage.calls == 2 and usage.prompt_tokens == 13 and usage.completion_tokens == 7
    assert usage.prompt_cache_hit_tokens == 5 and usage.summary()['total_tokens'] == 20
    monkeypatch.setenv('DEEPSEEK_API_KEY', secret)
    config = ModelConfig()
    public = config.public()
    assert config.api_key == secret and secret not in json.dumps(public)
    assert public['credential_present'] is True
    assert public['credential_variable'] == 'DEEPSEEK_API_KEY'

def test_load_project_credentials_does_not_override_environment(tmp_path, monkeypatch):
    """A .env.local value is loaded only when the variable is not already set."""
    monkeypatch.delenv('NSBI_TEST_TOKEN', raising=False)
    monkeypatch.setenv('NSBI_TEST_KEEP', 'keep')
    (tmp_path / '.env.local').write_text('NSBI_TEST_TOKEN=file\nNSBI_TEST_KEEP=file\n')
    assert load_project_credentials(tmp_path) == ['NSBI_TEST_TOKEN']
    assert os.environ['NSBI_TEST_TOKEN'] == 'file'
    assert os.environ['NSBI_TEST_KEEP'] == 'keep'

# -- 8. CLI ------------------------------------------------------------------
def test_cli_task_missing_file_prints_invalid_json(tmp_path):
    """`run.sh task <missing>` exits 2 and prints a JSON status invalid summary."""
    completed = subprocess.run(['/bin/bash', str(PROJECT_ROOT / 'run.sh'), 'task',
                                str(tmp_path / 'missing-task.json')],
                               text=True, capture_output=True, timeout=60)
    assert completed.returncode == 2, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload['status'] == 'invalid' and payload['exit_code'] == 2
    assert 'not found' in payload['message']
