"""Numbered task entry, user questions, and real graph pause/resume controls."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from nsbi_agent.interaction import tasks, terminal
from nsbi_agent.workflow import checks, graph, runner
from nsbi_agent.optional import experience
from nsbi_agent.workflow.agent import StageError, UserInputRequested, run_stage
from nsbi_agent.workflow.graph import TaskController
from nsbi_agent.workflow.jobs import JobManager
from nsbi_agent.workflow.model_client import Usage
from nsbi_agent.workflow.parameters import inherited_production_orders
from nsbi_agent.workflow.prompts import stage_prepare_cards
from nsbi_agent.workflow.state import PROJECT_ROOT, TaskStore
from nsbi_agent.workflow.tools import FORM_TOOLS, ToolBox, ToolError


def payload(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def reader(values):
    values = iter(values)

    def read(prompt):
        try:
            return next(values)
        except StopIteration:
            raise EOFError from None
    return read


def test_numbering_preserves_existing_tasks_and_uses_runner_contract(tmp_path, monkeypatch):
    project = tmp_path / 'project'
    root = project / 'workspace/tasks'
    root.mkdir(parents=True)
    (root / 'task1').mkdir()
    (root / 'task3').mkdir()
    (root / 'T0-sm-baseline').mkdir()
    (root / 'task3/keep.txt').write_text('existing')
    path = tasks.create_task('Generate an SM sample', root)
    assert path == root / 'task4/task4.json'
    assert payload(path) == {'task_id': 'task4', 'user_request': 'Generate an SM sample',
                              'workspace': str(path.parent)}
    assert (root / 'task3/keep.txt').read_text() == 'existing'
    monkeypatch.setattr(runner, 'PROJECT_ROOT', project)
    assert runner.load_task_file(path)['runtime'] == runner.DEFAULT_RUNTIME


def test_concurrent_allocations_have_unique_names_and_requests(tmp_path):
    root = tmp_path / 'tasks'
    with ThreadPoolExecutor(max_workers=4) as executor:
        paths = list(executor.map(lambda i: tasks.create_task(f'request {i}', root), range(12)))
    assert len(set(paths)) == 12
    assert {path.parent.name for path in paths} == {f'task{i}' for i in range(1, 13)}
    assert {payload(path)['user_request'] for path in paths} == {f'request {i}' for i in range(12)}


def test_empty_input_and_answers_do_not_change_files(tmp_path):
    with pytest.raises(ValueError):
        tasks.create_task('  ', tmp_path / 'tasks')
    assert not (tmp_path / 'tasks').exists()
    path = tasks.create_task('original request', tmp_path / 'tasks')
    before = path.read_bytes()
    with pytest.raises(ValueError):
        tasks.save_answer(path, 'clarification_001', ' ')
    assert path.read_bytes() == before
    tasks.save_answer(path, 'clarification_001', '13 TeV')
    assert payload(path)['user_request'] == 'original request'
    assert payload(path)['user_decisions'] == {'clarification_001': '13 TeV'}
    assert tasks.task_path('1', tmp_path / 'tasks') == path
    with pytest.raises(ValueError):
        tasks.task_path('../task1', tmp_path / 'tasks')


def test_terminal_creates_asks_answers_polls_and_finishes_same_task(tmp_path):
    calls, messages, sleeps = [], [], []

    def run(path):
        calls.append(('run', path))
        assert payload(path)['user_request'] == 'Generate SM events'
        return {'exit_code': 5, 'user_questions': [
            {'topic': 'clarification_001', 'question': 'Which collision energy should be used?',
             'choices': ['13 TeV', '14 TeV']}]}

    def resume(path):
        calls.append(('resume', path))
        assert payload(path)['user_decisions']['clarification_001'] == '14 TeV'
        if sum(name == 'resume' for name, _ in calls) == 1:
            return {'exit_code': 3, 'status': 'waiting_job'}
        return {'exit_code': 0, 'status': 'completed', 'task_id': 'task1',
                'workspace': str(Path(path).parent)}

    assert terminal.run_chat(tasks_root=tmp_path, input_fn=reader(['Generate SM events', '2', '/quit']),
                             output_fn=messages.append, run_fn=run, resume_fn=resume,
                             sleep_fn=sleeps.append) == 0
    assert [name for name, _ in calls] == ['run', 'resume', 'resume']
    assert len({path for _, path in calls}) == 1
    assert list(tmp_path.iterdir()) == [tmp_path / 'task1']
    assert sleeps == [2]
    assert any('Which collision energy' in value for value in messages)


def test_exit_during_question_keeps_pending_task_without_default_answer(tmp_path):
    messages = []
    terminal.run_chat(tasks_root=tmp_path, input_fn=reader(['a request', '/quit']),
                      output_fn=messages.append,
                      run_fn=lambda _: {'exit_code': 5, 'user_questions': [
                          {'topic': 'clarification_001', 'question': 'Which process?'}]},
                      resume_fn=lambda _: pytest.fail('Must wait for an answer'))
    path = tmp_path / 'task1/task1.json'
    assert path.is_file() and 'user_decisions' not in payload(path)
    assert any('/resume task1' in value for value in messages)


def test_terminal_resume_does_not_allocate_another_task(tmp_path):
    path = tasks.create_task('original', tmp_path)
    calls = []
    terminal.run_chat(tasks_root=tmp_path, input_fn=reader(['/tasks', '/resume task1', '/quit']),
                      output_fn=lambda _: None, run_fn=lambda _: pytest.fail('No new task'),
                      resume_fn=lambda name: calls.append(name) or {
                          'exit_code': 0, 'status': 'completed', 'task_id': 'task1'})
    assert calls == [str(path)] and not (tmp_path / 'task2').exists()


def test_output_index_keeps_plots_tables_and_event_data_in_the_task(tmp_path):
    path = tasks.create_task('generate', tmp_path)
    files = {}
    for name, relative in [('plot', 'analysis/plot.png'), ('table', 'analysis/analysis.json'),
                            ('hepmc', 'shower/events.hepmc.gz'), ('events', 'attempts/001/Events/events.lhe')]:
        target = path.parent / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('local artifact')
        files[name] = str(target)
    index = tasks.save_outputs(path, {'status': 'completed', 'delivery': files})
    assert index == path.parent / 'outputs.json' and payload(index)['files'] == files
    with pytest.raises(ValueError, match='current workspace'):
        tasks.save_outputs(path, {'status': 'completed', 'delivery': {'plot': str(tmp_path / 'other.png')}})
    assert payload(index)['files'] == files
    Path(files['plot']).unlink()
    index = tasks.save_outputs(path, {'status': 'completed', 'delivery': files})
    assert payload(index)['files'] == {k: v for k, v in files.items() if k != 'plot'}


def response(*calls):
    return {'content': '', 'model': 'offline-control', 'latency_s': 0.0,
            'finish_reason': 'tool_calls', 'usage': {'prompt_tokens': 1, 'completion_tokens': 1},
            'tool_calls': [{'id': f'call-{i}', 'type': 'function',
                            'function': {'name': name, 'arguments': json.dumps(arguments)}}
                           for i, (name, arguments) in enumerate(calls)]}


class Client:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.usage = Usage()
        self.inputs = []

    def chat(self, messages, tools=None, max_tokens=None):
        self.inputs.append({'messages': list(messages), 'tools': tools})
        answer = next(self.responses)
        self.usage.add(answer['usage'])
        return answer


def test_ask_user_pauses_before_other_tools_in_the_same_batch(tmp_path):
    store = TaskStore(tmp_path).create()
    toolbox = ToolBox(store, JobManager(store))
    client = Client([response(('ask_user', {'question': 'Which process should be generated?'}),
                              ('write_file', {'path': 'must-not-exist', 'content': 'x'}))])
    with pytest.raises(UserInputRequested) as paused:
        run_stage(store, client, 'plan_resolve', 'Clarify the process.', toolbox)
    assert paused.value.question['question'] == 'Which process should be generated?'
    assert not (tmp_path / 'must-not-exist').exists()
    assert any(t['function']['name'] == 'ask_user' for t in client.inputs[0]['tools'])
    assert (store.model_trace_dir / 'plan_resolve.messages.json').exists()


@pytest.mark.parametrize('invalid', [{}, {'field': 'internal_checks'}, {'field': []}])
@pytest.mark.parametrize('field', ['simulation.generation.beam_energies_GeV', 'task_scope'])
def test_form_question_identifies_the_choice_before_pausing(tmp_path, invalid, field):
    store = TaskStore(tmp_path).create()
    toolbox = ToolBox(store, JobManager(store))
    question = 'Which beam energy should be used?' if field != 'task_scope' else 'Which deliverable do you want?'
    client = Client([response(('ask_user', {'question': 'Please confirm my internal checks.', **invalid})),
                     response(('ask_user', {'field': field, 'question': question}))])
    with pytest.raises(UserInputRequested) as paused:
        run_stage(store, client, 'plan_resolve', 'Extract the form.', toolbox, allowed_tools=FORM_TOOLS)
    assert paused.value.question == {'question': question, 'choices': []}
    assert 'editable field' in client.inputs[1]['messages'][-1]['content']
    assert 'mg5.sh' not in client.inputs[0]['messages'][0]['content']
    assert 'language of the supplemental request' in client.inputs[0]['messages'][0]['content']
    ask, = [t['function'] for t in client.inputs[0]['tools'] if t['function']['name'] == 'ask_user']
    assert 'field' in ask['parameters']['required']


@pytest.mark.parametrize('invalid', ['<PLACEHOLDER>', 'TBD', 'placeholder question', '?...',
                                     'placeholder (to remove)', 'Placeholder v2 [replace before sending]'])
def test_placeholder_clarification_is_a_recoverable_tool_error(tmp_path, invalid):
    store = TaskStore(tmp_path).create()
    toolbox = ToolBox(store, JobManager(store))
    client = Client([response(('ask_user', {'question': invalid})),
                     response(('ask_user', {'question': 'Which PDF?'}))])
    with pytest.raises(UserInputRequested) as paused:
        run_stage(store, client, 'plan_resolve', 'Clarify the PDF.', toolbox)
    assert paused.value.question['question'] == 'Which PDF?'
    assert len(client.inputs) == 2
    tool_error = client.inputs[1]['messages'][-1]
    assert tool_error['role'] == 'tool'
    assert 'Ask one concrete question' in tool_error['content']


@pytest.mark.parametrize('numbered', ['placeholder2', 'placeholder v02', 'question_2', 'todo-3', '2. placeholder'])
def test_indexed_clarifications_remain_recoverable_and_cannot_skip_tool_feedback(tmp_path, numbered):
    store = TaskStore(tmp_path).create()
    tools = ToolBox(store, JobManager(store))
    plan = {'simulation.process': 'p p > z h'}
    calls = Client([response(('ask_user', {'question': numbered}), ('ask_user', {'question':'PDF?'})),
                    parameter_response(plan)])
    result = run_stage(store, calls, 'plan_resolve', 'Extract a process.', tools, max_steps=2)
    assert result['request'] == plan and len(calls.inputs) == 2
    errors = [json.loads(msg['content'])['error'] for msg in calls.inputs[1]['messages'] if msg['role']=='tool']
    assert 'concrete question' in errors[0] and 'before asking again' in errors[1]


@pytest.mark.parametrize('question,choices', [
    ('Is there anything not covered? (No — proceed)', ['Proceed with extraction']),
    ('May I continue with the plan?', []),
    ('Should I record the spectrum settings as prefilled?', ['yes']),
    ('Should we keep the setup as provided?', []),
    ('Choose an option.', ['yes', 'OK']),
])
def test_consent_without_a_physics_choice_returns_feedback(tmp_path, question, choices):
    store = TaskStore(tmp_path).create()
    toolbox = ToolBox(store, JobManager(store))
    plan = {'simulation.process': 'p p > z h'}
    client = Client([response(('ask_user', {'question': question, 'choices': choices})),
                     parameter_response(plan)])
    result = run_stage(store, client, 'plan_resolve', 'Extract a process.', toolbox, max_steps=2)
    assert result['request'] == plan
    assert 'Ask one concrete question' in client.inputs[1]['messages'][-1]['content']


@pytest.mark.parametrize('question, choices', [
    ('No clarification needed for the cuts. Which PDF set should I use?', ['nn23lo1', 'n/a']),
    ('Should the jet definition include bottom quarks?', ['yes', 'no']),
    ('Which decay channel should replace the placeholder?', ['electrons', 'muons']),
    ('Placeholder (which renormalization scale should I use?)', ['fixed', 'dynamical']),
    ('Which mass window should I use?', ['60–120 GeV']),
])
def test_a_real_physics_choice_is_preserved(tmp_path, question, choices):
    store = TaskStore(tmp_path).create()
    toolbox = ToolBox(store, JobManager(store))
    client = Client([response(('ask_user', {'question': question, 'choices': choices}))])
    with pytest.raises(UserInputRequested) as paused:
        run_stage(store, client, 'plan_resolve', 'Clarify the PDF.', toolbox)
    assert paused.value.question == {'question': question, 'choices': choices}


@pytest.mark.parametrize('stage,form', [('plan_resolve', True), ('plan_resolve', False), ('prepare_cards', False)])
def test_manual_is_available_on_demand_and_context_is_bounded(tmp_path, stage, form):
    store = TaskStore(tmp_path).create()
    toolbox = ToolBox(store, JobManager(store))
    queries = ['define', 'me_frame', 'cut.parton_scope', 'drjj']
    replies = [response(('search_manual', {'query': q})) for q in queries]
    finish = {'stage': stage, 'complete': True, 'request': {}, 'summary': 'Done.'}
    client = Client([*replies, response(('finish_stage', finish))])
    run_stage(store, client, stage, 'Test manual lookup.', toolbox, allowed_tools=FORM_TOOLS if form else None)
    assert 'search_manual' in {t['function']['name'] for t in client.inputs[0]['tools']}
    assert not any(m['role'] == 'tool' for m in client.inputs[0]['messages'])
    messages = [json.loads(m['content']) for m in client.inputs[-1]['messages'] if m['role'] == 'tool']
    assert len(messages) == 4 and 'notice' in messages[0]
    for result in messages[1:]:
        assert 1 <= len(result['matches']) <= 3
        assert len(json.dumps(result, ensure_ascii=False)) <= 2400
        assert all(hit['source'] for hit in result['matches'])


def test_manual_data_and_read_only_boundary(tmp_path):
    from nsbi_agent.workflow.manual import DATA, search_manual
    from nsbi_agent.workflow.parameters import FIELDS

    data = payload(DATA)
    assert data['version'] == '2.9.27' and {'generate', 'define', 'launch'} <= data['commands'].keys()
    assert {'ptj', 'ptb', 'me_frame', 'iseed'} <= data['run_card'].keys()
    for field in FIELDS:
        assert search_manual(field, 'workflow')['matches'][0]['topic'] == field
    source = search_manual('decay chain', 'commands')['matches']
    assert any('decay' in hit['text'].lower() for hit in source)
    hits = search_manual('native_jets', 'workflow')['matches']
    assert any('maxjetflavor' in hit['text'] and 'parton_scope' in hit['topic'] for hit in hits)
    assert search_manual('nonexistentmanualentry')['matches'] == []
    with pytest.raises(ValueError):
        search_manual('x' * 241)
    with pytest.raises(ValueError):
        search_manual('cuts', '../../')
    secret = tmp_path / 'heldout_record_abcdef'
    secret.write_text('canary_token_private_only')
    assert 'canary_token_private_only' not in str(search_manual(str(secret)))
    store = TaskStore(tmp_path / 'task').create()
    toolbox = ToolBox(store, JobManager(store))
    client = Client([response(('finish_stage', {'stage': 'analyze_deliver', 'complete': True, 'summary': 'Done.'}))])
    run_stage(store, client, 'analyze_deliver', 'Analyze.', toolbox)
    assert 'search_manual' not in {t['function']['name'] for t in client.inputs[0]['tools']}
    with pytest.raises(ToolError):
        toolbox.execute('search_manual', {'query': 'ptj'})


def test_question_tool_is_not_available_during_other_stages(tmp_path):
    store = TaskStore(tmp_path).create()
    toolbox = ToolBox(store, JobManager(store))
    toolbox.stage = 'prepare_cards'
    with pytest.raises(ToolError):
        toolbox.execute('ask_user', {'question': 'Question?'})
    client = Client([response(('finish_stage', {'stage': 'prepare_cards', 'complete': True,
                                               'summary': 'offline stage'}))])
    run_stage(store, client, 'prepare_cards', 'offline', toolbox)
    assert all(t['function']['name'] != 'ask_user' for t in client.inputs[0]['tools'])


def test_real_graph_pauses_resumes_planning_and_runs_request_checker(tmp_path, monkeypatch):
    project = tmp_path / 'project'
    monkeypatch.setattr(runner, 'PROJECT_ROOT', project)
    monkeypatch.setattr(experience, 'ENTRY_DIR', tmp_path / 'empty-memory')
    path = tasks.create_task('Generate e+ e- > mu+ mu-, and ask me the collision energy first.', project / 'workspace/tasks')
    workspace = path.parent
    first = Client([response(('ask_user', {'question': 'What is the center-of-mass energy?'}))])
    request = {'simulation': {'process': 'e+ e- > mu+ mu-',
                              'generation': {'beam_energies_GeV': [125.0, 125.0], 'beam_types': [0, 0]}}}
    second = Client([
        response(('write_file', {'path': 'request.json', 'content': json.dumps(request)}),
                 ('write_file', {'path': 'defaults.json', 'content': '{}'})),
        response(('finish_stage', {'stage': 'plan_resolve', 'complete': True,
                                  'artifacts': {'request': str(workspace / 'request.json'),
                                                'defaults': str(workspace / 'defaults.json')},
                                  'summary': 'Use 250 GeV from the user answer.'}))])
    clients = iter([first, second])
    monkeypatch.setattr(runner.ModelConfig, 'from_environment', lambda project_root, run_root: SimpleNamespace(public=lambda: {}))
    monkeypatch.setattr(runner, 'ModelClient', lambda _: next(clients))
    monkeypatch.setattr(checks, 'run_environment_check', lambda _: {
        'number': 1, 'status': 'succeeded', 'errors': [], 'summary': {}})
    original_check_spec = TaskController.node_check_spec

    def stop_after_real_check_spec(self, state):
        updates = original_check_spec(self, state)
        assert updates['checks']['spec']['status'] == 'succeeded'
        return {**updates, 'stage': 'done'}

    monkeypatch.setattr(TaskController, 'node_check_spec', stop_after_real_check_spec)
    paused = runner.run_task(str(path))
    assert paused['exit_code'] == 5 and paused['status'] == 'awaiting_user'
    assert paused['attempts'] == 0 and paused['repairs'] == 0
    topic = paused['user_questions'][0]['topic']
    # Resuming without an answer must not invoke the second client.
    assert runner.run_resume(str(path))['exit_code'] == 5
    tasks.save_answer(path, topic, '250 GeV')
    finished = runner.run_resume(str(path))
    assert finished['status'] == 'completed' and finished['human_interventions'] == 1
    assert finished['clarifications'][0]['answer'] == '250 GeV'
    assert finished['checks']['spec']['status'] == 'succeeded'
    prompt = second.inputs[0]['messages'][1]['content']
    assert 'What is the center-of-mass energy?' in prompt and '250 GeV' in prompt
    assert payload(path)['user_request'].endswith('ask me the collision energy first.')


def test_chat_cli_opens_and_exits_without_creating_a_task():
    result = subprocess.run([str(PROJECT_ROOT / 'run.sh'), 'chat'], input='/quit\n',
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert 'Interactive Task Console' in result.stdout and 'Exited interactive task console.' in result.stdout
    startup, prompt, _ = result.stdout.partition('You: ')
    assert prompt
    assert 'Enter a natural-language physics request directly' in startup and 'card review before launch' in startup
    assert '/params [notes]' in startup
    assert 'Available inside /params' in startup
    for command in ('/list', '/all', '/set', '/reset', '/ufo', '/text',
                    '/keep', '/use', '/confirm', '/back'):
        assert command in startup


@pytest.fixture
def task_root(tmp_path, monkeypatch):
    project = tmp_path / 'project'
    monkeypatch.setattr(runner, 'PROJECT_ROOT', project)
    monkeypatch.setattr(experience, 'ENTRY_DIR', tmp_path / 'empty-memory')
    monkeypatch.setattr(runner.ModelConfig, 'from_environment', lambda project_root, run_root: SimpleNamespace(public=lambda: {}))
    monkeypatch.setattr(checks, 'run_environment_check', lambda _: {
        'number': 1, 'status': 'succeeded', 'errors': [], 'summary': {}})
    return project / 'workspace/tasks'


@pytest.fixture
def parameter_tasks(task_root, monkeypatch):
    cards = []

    def record_card_stage(self, state):
        confirmed = payload(self.store.workspace / 'parameter_confirmation.json')
        assert confirmed['request_sha256'] == state['request_sha256']
        assert state['parameter_confirmation'] == confirmed['confirmation']
        cards.append(state['request'])
        return {'stage': 'done'}

    monkeypatch.setattr(TaskController, 'node_prepare_cards', record_card_stage)
    return task_root, cards


def test_parameter_form_waits_for_missing_eft_choices_and_confirmation(parameter_tasks, monkeypatch):
    root, cards = parameter_tasks
    client = Client([])
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    messages = []
    terminal.run_chat(tasks_root=root, output_fn=messages.append, input_fn=reader([
        '/params', '/set process p p > z h', '/set restriction full',
        '/set qcd_order 0', '/set qed_order {"mode":"exact","value":2}',
        '/set pair_pdg_ids [23,25]',
        '/set range_GeV [200,2000]', '/set coefficients {"cHW":1}',
        '/confirm', '/back', '/resume task1', '/set cutoff_GeV 5000',
        '/set terms sm_plus_linear_and_dim6_squared', '/set propagator_corrections excluded',
        '/confirm', 'no', '/confirm', 'yes', '/quit',
    ]))
    assert not client.inputs
    assert len(cards) == 1
    request, = cards
    assert request['simulation']['eft']['prediction'] == 'sm_plus_linear_and_dim6_squared'
    assert request['production']['qed_order'] == {'mode': 'exact', 'value': 2}
    assert 'Specified production selectors: QCD=0 QED==2.' in stage_prepare_cards(
        request, str(root / 'task1'), 1, None)
    assert request['simulation']['eft']['cutoff_GeV'] == 5000
    assert request['simulation']['eft']['coefficients'] == {'cHW': 1}
    assert request['simulation']['generation']['beam_energies_GeV'] == [6500, 6500]
    assert request['analysis']['pair_pdg_ids'] == [23, 25]
    assert len(list(root.iterdir())) == 1
    defaults = payload(root / 'task1/defaults.json')
    assert defaults['simulation.generation.nevents']['source'] == 'MadGraph run_card.dat template'
    assert 'simulation.eft.cutoff_GeV' not in defaults
    assert any('Specify the EFT cutoff scale' in item for item in messages)
    assert any('Fill all missing parameters' in item for item in messages)




def parameter_response(values):
    return response(('finish_stage', {
        'stage': 'plan_resolve', 'complete': True, 'summary': 'Extracted form settings.',
        'request': values,
    }))


def write_test_cards(request, target):
    cards = target / 'Cards'
    cards.mkdir(parents=True)
    artifacts = {'param_card': cards / 'param_card.dat', 'run_card': cards / 'run_card.dat',
                 'process_card': cards / 'proc_card_mg5.dat'}
    artifacts['param_card'].write_text('Block mass\n 23 91.1876 # MZ\n')
    artifacts['run_card'].write_text(f"{request['simulation']['generation']['nevents']} = nevents\n")
    artifacts['process_card'].write_text('generate p p > e+ e-\n')
    script = target / 'launch.sh'
    script.write_text('exit 0\n')
    return {'artifacts': artifacts, 'proposed_job': {'script': str(script), 'cwd': str(target)}}


@pytest.mark.parametrize('require_review', [False, True])
def test_chat_reviews_native_cards_and_rebuilds_after_edits(task_root, monkeypatch, require_review):
    request = 'Generate electron pairs at tree level.'
    fields = {'simulation.process': 'p p > e+ e-', 'simulation.model.restriction': 'full',
              'production.qcd_order': 0, 'production.qed_order': 2}
    client = Client([parameter_response(fields), parameter_response({**fields, 'analysis.bins': 12})])
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    monkeypatch.setattr(graph, 'prepare_confirmed', write_test_cards)
    monkeypatch.setattr(checks, 'run_card_check', lambda *_: {'number': 3, 'status': 'succeeded'})
    store = TaskStore(task_root / 'task1')

    def chat(*commands):
        terminal.run_chat(tasks_root=task_root, output_fn=lambda _: None, input_fn=reader([*commands, '/back', '/quit']))
        return store.load_state()

    state = chat('/params ' + request if require_review else request)
    if require_review:
        assert state['question_return'] == 'parameter_review' and state['attempts'] == 0
        assert not any(state['parameter_review'][key] for key in ('missing', 'conflicts', 'errors'))
        state = chat('/resume task1', '/confirm', 'yes')
    assert state['question_return'] == 'card_review' and state['attempts'] == 1
    assert state['human_interventions'] == int(require_review)
    assert state['parameter_confirmation_mode'] == ('user' if require_review else 'auto')
    assert store.read_json('parameter_confirmation.json')['confirmation_mode'] == state['parameter_confirmation_mode']
    assert state['prepared_request_sha256'] == state['request_sha256']
    first_topic = state['card_review']['topic']

    # Changing the JSON on resume cannot change the original parameter-review policy.
    path = tasks.task_path('task1', task_root)
    task = payload(path)
    task.setdefault('runtime', {})['require_parameter_review'] = not require_review
    path.write_text(json.dumps(task))
    state = chat('/resume task1', '/params')
    assert state['question_return'] == 'parameter_review' and state['parameter_review_requested']
    assert state['card_approval'] is None and state['parameter_confirmation_mode'] is None
    assert state['human_interventions'] == 1 + int(require_review)
    state = chat('/resume task1', '/set nevents 42', '/confirm', 'yes')
    assert state['question_return'] == 'card_review' and state['card_review']['topic'] != first_topic
    assert state['parameter_confirmation_mode'] == 'user' and not state['parameter_review_requested']
    assert 'nevents=42' in state['card_review']['preview']
    second_sha = state['prepared_request_sha256']

    state = chat('/resume task1', '/revise use 12 analysis bins')
    assert 'use 12 analysis bins' in client.inputs[-1]['messages'][1]['content']
    if require_review:
        assert state['question_return'] == 'parameter_review'
        state = chat('/resume task1', '/confirm', 'yes')
    assert state['question_return'] == 'card_review' and state['attempts'] == 3
    assert state['request']['analysis']['bins'] == 12
    assert state['prepared_request_sha256'] == state['request_sha256'] != second_sha
    assert state['parameter_confirmation_mode'] == ('user' if require_review else 'auto')
    assert state['human_interventions'] == 3 + 2 * int(require_review) and state['job_launches'] == 0
    kinds = [event['kind'] for event in store.events()]
    assert kinds.count('native_cards_prepared') == 3
    assert kinds.count('parameter_auto_confirmed') == (0 if require_review else 2)
    assert len(client.inputs) == 2


def test_native_fallback_requires_parameter_confirmation_before_card_agent(task_root, monkeypatch):
    client = Client([parameter_response({'simulation.process': 'p p > e+ e-', 'simulation.model.restriction': 'full',
                                         'production.qcd_order': 0, 'production.qed_order': 2})])
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    reason = 'Unsupported generation cuts'

    def reject(request, target):
        raise ValueError(reason)

    def agent_stage(controller, state, stage, prompt, **options):
        if stage == 'prepare_cards':
            assert state['parameter_confirmation_mode'] == 'user' and reason in prompt
            return write_test_cards(state['request'], controller.store.workspace / 'agent_export')
        return run_stage(controller, state, stage, prompt, **options)

    run_stage = TaskController._run_agent_stage
    monkeypatch.setattr(TaskController, '_run_agent_stage', agent_stage)
    monkeypatch.setattr(graph, 'prepare_confirmed', reject)
    monkeypatch.setattr(checks, 'run_card_check', lambda *_: {'number': 3, 'status': 'succeeded'})
    path = tasks.create_task('Generate electron pairs.', task_root, parameter_form=True)
    store = TaskStore(path.parent)
    paused = runner.run_task(str(path))
    review = paused['parameter_review']
    assert paused['exit_code'] == 5 and paused['attempts'] == paused['human_interventions'] == 0
    assert review['fallback_notice'] == reason and not any(review[key] for key in ('missing', 'conflicts', 'errors'))
    messages = []
    assert terminal.edit_review(path, review, reader(['/confirm', 'yes']), messages.append)
    assert any(reason in message and '/confirm' in message for message in messages)
    resumed = runner.run_resume(str(path))
    assert resumed['card_review'] and resumed['job_launches'] == 0
    assert resumed['attempts'] == resumed['human_interventions'] == 1
    state = store.load_state()
    assert state['parameter_confirmation_mode'] == 'user'
    assert state['native_fallback_notice'] is None and not state['parameter_review_requested']
    assert [event['kind'] for event in store.events() if event['kind'] in
            ('native_card_fallback', 'parameter_confirmed', 'parameter_auto_confirmed')] == [
                'parameter_auto_confirmed', 'native_card_fallback', 'parameter_confirmed', 'native_card_fallback']


def test_reopening_confirmed_form_without_spec_versions_requires_fresh_confirmation(task_root, monkeypatch):
    monkeypatch.setattr(runner, 'ModelClient', lambda _: Client([]))
    monkeypatch.setattr(graph, 'prepare_confirmed', write_test_cards)
    path = tasks.create_task('', task_root, parameter_form=True,
                             runtime={'gates_enabled': False, 'require_parameter_review': True})
    form = {'values': {'simulation.process': 'p p > e+ e-', 'simulation.model.restriction': 'full',
                       'production.qcd_order': 0, 'production.qed_order': 2}}
    tasks.save_parameter_form(path, form)
    token = runner.run_task(str(path))['parameter_review']['confirmation']
    tasks.save_parameter_form(path, {**form, 'confirmation': token})
    cards = runner.run_resume(str(path))['card_review']
    tasks.save_answer(path, cards['topic'], '/params')
    reopened = runner.run_resume(str(path))
    assert reopened['parameter_review']['confirmation'] != token
    assert runner.run_resume(str(path))['parameter_review'] == reopened['parameter_review']


@pytest.mark.parametrize('gates_enabled', [True, False])
@pytest.mark.parametrize('finish_first', [False, True])
def test_status_only_clarification_returns_feedback_and_planner_finishes(
        parameter_tasks, monkeypatch, gates_enabled, finish_first):
    root, cards = parameter_tasks
    invalid_ask = ('ask_user', {
        'field': 'simulation.process',
        'question': 'No clarification needed \u2014 checking baseline cards first.',
        'choices': ['n/a'],
    })
    empty_finish = ('finish_stage', {
        'stage': 'plan_resolve', 'complete': True, 'summary': 'placeholder', 'request': {},
    })
    batch = (empty_finish, invalid_ask) if finish_first else (invalid_ask, empty_finish)
    client = Client([
        response(*batch),
        response(('ask_user', {
            'field': 'simulation.process',
            'question': 'No additional information is required. Proceeding.',
        })),
        response(('ask_user', {'field': 'simulation.process',
                               'question': 'No further clarification needed, continue planning.'})),
        parameter_response({
            'simulation.process': 'p p > e+ e-',
            'simulation.model.restriction': 'full',
        }),
    ])
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    path = tasks.create_task('Generate a tree-level electron pair.', root, parameter_form=True,
                             runtime={'gates_enabled': gates_enabled, 'require_parameter_review': True})
    form = {'values': {'production.qcd_order': 0, 'production.qed_order': 2}}
    tasks.save_parameter_form(path, form)

    paused = runner.run_task(str(path))
    review = paused['parameter_review']
    assert paused['exit_code'] == 5 and not paused['user_questions'] and not cards
    assert not review['missing'] and not review['errors'] and not review['conflicts']
    assert not (path.parent / 'parameter_confirmation.json').exists()
    assert len(client.inputs) == 4
    first_feedback = client.inputs[1]['messages'][-2:]
    assert all(message['role'] == 'tool' for message in first_feedback)
    first_errors = {json.loads(message['content'])['error'] for message in first_feedback}
    assert any('call finish_stage with the plan' in error for error in first_errors)
    assert any('Submit extracted plan fields' in error for error in first_errors)
    for turn in client.inputs[2:]:
        feedback = turn['messages'][-1]
        assert feedback['role'] == 'tool'
        assert 'call finish_stage with the plan' in json.loads(feedback['content'])['error']

    tasks.save_parameter_form(path, {**form, 'confirmation': review['confirmation']})
    assert runner.run_resume(str(path))['status'] == 'completed'
    assert len(cards) == 1 and len(client.inputs) == 4


@pytest.mark.parametrize('gates_enabled', [True, False])
@pytest.mark.parametrize('finish_first', [False, True])
@pytest.mark.parametrize(('invalid_finish', 'expected_error'), [
    ({'stage': 'x', 'complete': False, 'summary': 'x'}, "reported stage 'x'"),
    ({'stage': 'plan_resolve', 'complete': False, 'summary': 'inspect first'}, 'inspect first'),
    ({'stage': [], 'complete': True, 'summary': 'Extracted values.', 'request': {}}, 'reported stage []'),
    ({'stage': 'plan_resolve', 'complete': True, 'summary': 'Extracted values.', 'request': []},
     'requires complete=true and a request object'),
    ({'stage': 'plan_resolve', 'complete': 'true', 'summary': 'Extracted values.', 'request': {}},
     'requires complete=true and a request object'),
], ids=['unknown-stage', 'incomplete-plan', 'non-string-stage', 'non-object-request', 'non-boolean-complete'])
def test_planner_retries_invalid_finish_batched_with_rejected_clarification(
        tmp_path, gates_enabled, finish_first, invalid_finish, expected_error):
    store = TaskStore(tmp_path).create()
    toolbox = ToolBox(store, JobManager(store))
    ask = ('ask_user', {'question': 'placeholder'})
    finish = ('finish_stage', invalid_finish)
    batch = (finish, ask) if finish_first else (ask, finish)
    plan = {'simulation.process': 'p p > z h'}
    client = Client([response(*batch), parameter_response(plan)])

    result = run_stage(store, client, 'plan_resolve', 'Extract the plan.', toolbox,
                       max_steps=2, gates_enabled=gates_enabled)

    assert result['request'] == plan
    assert len(client.inputs) == 2
    first_reply, second_reply, guidance = client.inputs[1]['messages'][-3:]
    assert first_reply['role'] == second_reply['role'] == 'tool'
    assert json.loads((second_reply if finish_first else first_reply)['content'])['error'].startswith('ToolError:')
    assert guidance['role'] == 'user'
    assert expected_error in guidance['content']
    assert 'continue planning' in guidance['content']


@pytest.mark.parametrize('finish_first', [False, True])
def test_same_batch_valid_finish_can_use_the_prefilled_plan_after_rejected_clarification(tmp_path, finish_first):
    store = TaskStore(tmp_path).create()
    toolbox = ToolBox(store, JobManager(store))
    ask = ('ask_user', {'question': 'placeholder'})
    finish = ('finish_stage', {'stage': 'plan', 'complete': True,
                               'summary': 'The prefilled form already has the requested values.', 'request': {}})
    batch = (finish, ask) if finish_first else (ask, finish)
    client = Client([response(*batch)])

    result = run_stage(store, client, 'plan_resolve', 'Use the prefilled plan.', toolbox, max_steps=1)

    assert result['request'] == {}
    assert len(client.inputs) == 1
    replies = payload(store.model_trace_dir / 'plan_resolve.messages.json')[-2:]
    assert [item['role'] for item in replies] == ['tool', 'tool']


def test_rejected_clarification_and_incomplete_finish_keep_the_planner_step_budget(tmp_path):
    store = TaskStore(tmp_path).create()
    toolbox = ToolBox(store, JobManager(store))
    retry = response(('ask_user', {'question': 'placeholder'}),
                     ('finish_stage', {'stage': 'plan_resolve', 'complete': False, 'summary': 'inspect first'}))
    client = Client([retry, retry])

    with pytest.raises(StageError, match='plan_resolve exceeded 2 model steps'):
        run_stage(store, client, 'plan_resolve', 'Extract the plan.', toolbox, max_steps=2)

    assert len(client.inputs) == 2


def test_planner_accepts_empty_extraction_when_form_needs_no_changes(tmp_path):
    store = TaskStore(tmp_path).create()
    toolbox = ToolBox(store, JobManager(store))
    client = Client([parameter_response({})])
    finished = run_stage(store, client, 'plan_resolve', 'Use the existing form.', toolbox)
    assert finished['request'] == {} and len(client.inputs) == 1


@pytest.mark.parametrize('gates_enabled', [True, False])
def test_progress_finish_after_a_rejected_batch_gets_one_followup(tmp_path, gates_enabled):
    store = TaskStore(tmp_path).create()
    toolbox = ToolBox(store, JobManager(store))
    invalid = ('finish_stage', {'stage': 'dummy', 'complete': False, 'summary': 'placeholder'})
    progress = ('finish_stage', {'stage': 'plan_resolve', 'complete': False, 'summary': 'Reading the baseline cards.'})
    client = Client([response(invalid, ('ask_user', {'question': 'placeholder'})), response(progress),
                     parameter_response({'simulation.process': 'p p > z h'})])
    result = run_stage(store, client, 'plan_resolve', 'Plan the sample.', toolbox,
                       max_steps=3, gates_enabled=gates_enabled, allowed_tools=FORM_TOOLS)
    assert result['request'] == {'simulation.process': 'p p > z h'}
    assert 'Card inspection is unavailable' in client.inputs[-1]['messages'][-1]['content']


@pytest.mark.parametrize('rejected_first,expected_calls', [(False, 1), (True, 3)])
def test_planner_can_end_for_a_genuine_unsupported_requirement(tmp_path, rejected_first, expected_calls):
    store = TaskStore(tmp_path).create()
    toolbox = ToolBox(store, JobManager(store))
    stop = ('finish_stage', {'stage': 'plan_resolve', 'complete': False, 'summary': 'NLO is unsupported.'})
    calls = ([response(('ask_user', {'question': 'placeholder'}), stop), response(stop)] if rejected_first else [])
    client = Client([*calls, response(stop)])
    with pytest.raises(StageError, match='NLO is unsupported'):
        run_stage(store, client, 'plan_resolve', 'Request NLO.', toolbox, max_steps=6)
    assert len(client.inputs) == expected_calls


def parameter_prompt_section(client, turn, section):
    content = client.inputs[turn]['messages'][1]['content']
    _, header, body = content.partition(section + ':')
    assert header, content
    return json.JSONDecoder().raw_decode(body.lstrip())[0]


@pytest.mark.parametrize('qed_order', [2, {'mode': 'exact', 'value': 2}, None],
                         ids=['cap', 'exact', 'unrestricted'])
def test_tree_level_prose_uses_prefilled_production_orders(parameter_tasks, monkeypatch, qed_order):
    root, cards = parameter_tasks
    orders = {'production.qcd_order': 0, 'production.qed_order': qed_order}
    client = Client([parameter_response({
        'simulation.process': 'p p > e+ e-',
        'simulation.model.restriction': 'full',
        'production.qcd_order': 3,
        'production.qed_order': 2 if isinstance(qed_order, dict) else {'mode': 'exact', 'value': 2},
    })])
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    path = tasks.create_task('Generate a tree-level Drell–Yan electron pair.', root,
                             parameter_form=True, runtime={'require_parameter_review': True})
    form = {'values': orders}
    tasks.save_parameter_form(path, form)

    review = runner.run_task(str(path))['parameter_review']
    assert parameter_prompt_section(client, 0, 'Prefilled form values') == orders
    beam_default = parameter_prompt_section(client, 0, 'Application defaults with sources')['simulation.process']
    assert beam_default['default_initial_state']['value'] == ['p', 'p']
    assert 'no requested incoming flavour restriction' in beam_default['default_initial_state']['when']
    assert 'g' in beam_default['implicit_p_members']
    assert not review['conflicts'] and not review['missing'] and not review['errors']
    for field, order in orders.items():
        assert review['values'][field] == order and review['sources'][field] == 'manual'
    tasks.save_parameter_form(path, {**form, 'confirmation': review['confirmation']})
    assert runner.run_resume(str(path))['status'] == 'completed'
    assert len(client.inputs) == 1
    production = cards[0]['production']
    assert production['qcd_order'] == 0
    assert production['qed_order'] == qed_order


@pytest.mark.parametrize('text, protected', [
    ('Pure leading-order QCD with exactly two hard partons and a 200 GeV cut.', {'qcd'}),
    ('Use tree-level electroweak production with exactly two additional jets.', {'qcd', 'qed'}),
    ('At tree level, restrict QED to exactly four electroweak vertices.', {'qcd'}),
    ('Use tree-level QCD at most 4 and QED==2.', set()),
    ('At tree level, keep QCD unrestricted and use at most two QED vertices.', set()),
    ('Tree-level electroweak production requiring QED order exactly four.', {'qcd'}),
    ('At LO use QCD^2==4. Apply QED=1 in each decay.', {'qcd', 'qed'}),
    ('Use tree-level production with QCD=0 and apply QED=1 in each decay.', {'qed'}),
    ('Use tree-level QCD with exactly twelve couplings.', {'qed'}),
    ('Tree-level production. p p > z h QCD=0, z > e+ e- QED=1.', {'qed'}),
    ('Generate a sample with QCD==4.', set()),
])
def test_qualitative_production_sources_are_specific_to_axis_and_scope(text, protected):
    fields = {'production.qcd_order': 2, 'production.qed_order': None}
    assert inherited_production_orders(fields, text, []) == {f'production.{axis}_order' for axis in protected}


def test_short_answer_can_explicitly_change_a_prefilled_order():
    fields = {'production.qcd_order': 2, 'production.qed_order': 0}
    clarification = {'question': 'Which QCD production order?', 'answer': 'Exactly four.'}
    assert inherited_production_orders(fields, 'Use tree level.', [clarification]) == {'production.qed_order'}


def test_inferred_order_in_native_production_clause_receives_repair_feedback(parameter_tasks, monkeypatch):
    root, cards = parameter_tasks
    field = 'production.qed_order'
    draft = {'simulation.process': 'p p > z QED==2, z > e+ e- QED=1',
             'simulation.model.restriction': 'full', field: {'mode': 'exact', 'value': 2}}
    repaired = 'p p > z, z > e+ e- QED=1'
    client = Client([parameter_response(draft), parameter_response({**draft, 'simulation.process': repaired})])
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    path = tasks.create_task('Generate a tree-level Z sample decaying to an electron pair.', root, parameter_form=True, runtime={'require_parameter_review': True})
    tasks.save_parameter_form(path, {'values': {field: 2, 'production.qcd_order': 0}})
    review = runner.run_task(str(path))['parameter_review']
    feedback = parameter_prompt_section(client, 1, 'Current merged form and validation feedback')
    assert any('omit the inferred QED selector from the production clause' in msg for msg in feedback['errors'])
    assert review['values']['simulation.process'] == repaired and review['values'][field] == 2
    assert not review['conflicts'] and not review['errors'] and len(client.inputs) == 2 and not cards


def test_missing_production_orders_can_be_inferred_on_repair(parameter_tasks, monkeypatch):
    root, cards = parameter_tasks
    draft = {'simulation.process': 'p p > e+ e-', 'simulation.model.restriction': 'full'}
    orders = {'production.qcd_order': 0, 'production.qed_order': 2}
    client = Client([parameter_response(draft), parameter_response({**draft, **orders})])
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    path = tasks.create_task('Generate a tree-level Drell–Yan electron pair.', root,
                             parameter_form=True, runtime={'require_parameter_review': True})

    review = runner.run_task(str(path))['parameter_review']
    feedback = parameter_prompt_section(client, 1, 'Current merged form and validation feedback')
    assert orders.keys() <= feedback['missing'].keys()
    for turn in (0, 1):
        assert not orders.keys() & parameter_prompt_section(client, turn, 'Prefilled form values').keys()
        prompt = client.inputs[turn]['messages'][1]['content']
        assert 'Infer a leading amplitude order only if its form field is absent' in prompt
        assert 'An unrestricted order (null) is a supplied value' in prompt
        assert 'LO or tree-level alone does not specify a numeric value or an exact order' in prompt
    assert not review['missing'] and not review['conflicts'] and not review['errors']
    assert all(review['values'][field] == value for field, value in orders.items())
    tasks.save_parameter_form(path, {'values': {}, 'confirmation': review['confirmation']})
    assert runner.run_resume(str(path))['status'] == 'completed'
    assert len(client.inputs) == 2
    assert cards[0]['production']['qcd_order'] == 0
    assert cards[0]['production']['qed_order'] == 2


@pytest.mark.parametrize('clarified', [False, True], ids=['request', 'clarification'])
def test_explicit_production_order_difference_requires_confirmation(parameter_tasks, monkeypatch, clarified):
    root, cards = parameter_tasks
    field = 'production.qed_order'
    text_order = {'mode': 'exact', 'value': 2}
    form = {'values': {'production.qcd_order': 0, field: 2}}
    declaration = 'Use exactly QED order 2 and the full restriction.'
    draft = {
        'simulation.process': 'p p > e+ e-',
        'simulation.model.restriction': 'full',
        field: text_order,
    }
    responses = []
    if clarified:
        responses.append(response(('ask_user', {'field': 'simulation.model.restriction',
                                                'question': 'Which restriction should I use?'})))
    responses.extend([parameter_response(draft), parameter_response(draft)])
    client = Client(responses)
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    user_text = 'Generate a tree-level Drell–Yan electron pair.'
    if not clarified:
        user_text += ' ' + declaration
    path = tasks.create_task(user_text, root, parameter_form=True)
    tasks.save_parameter_form(path, form)

    paused = runner.run_task(str(path))
    if clarified:
        tasks.save_answer(path, paused['user_questions'][0]['topic'], declaration)
        paused = runner.run_resume(str(path))
    assert paused['exit_code'] == 5 and not cards
    review = paused['parameter_review']
    conflict = review['conflicts'][field]
    assert conflict['form'] == 2 and conflict['text'] == text_order
    assert "quote the user's words" in client.inputs[-1]['messages'][1]['content']
    assert not review['errors'] and not review['missing']
    assert declaration in client.inputs[-1]['messages'][1]['content']
    assert terminal.edit_review(path, review, reader(['/use qed_order']), lambda _: None)
    assert runner.run_resume(str(path))['status'] == 'completed'
    assert len(client.inputs) == len(responses)
    assert cards[0]['production']['qed_order'] == text_order


@pytest.mark.parametrize('legacy_cached', [False, True])
def test_editing_order_presence_refreshes_cached_inference(parameter_tasks, monkeypatch, legacy_cached):
    root, cards = parameter_tasks
    field = 'production.qed_order'
    draft = {'simulation.process': 'p p > e+ e-', 'simulation.model.restriction': 'full'}
    inferred = {**draft, field: 2}
    client = Client([parameter_response(inferred), parameter_response(draft), parameter_response(inferred)])
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    path = tasks.create_task('Generate a tree-level Drell–Yan electron pair.', root,
                             parameter_form=True, runtime={'require_parameter_review': True})
    tasks.save_parameter_form(path, {'values': {'production.qcd_order': 0}})

    review = runner.run_task(str(path))['parameter_review']
    assert not review['conflicts'] and review['values'][field] == 2
    assert terminal.edit_review(path, review, reader(['/set qed_order {"mode":"exact","value":2}']),
                                lambda _: None)
    review = runner.run_resume(str(path))['parameter_review']
    assert not review['conflicts'] and review['values'][field] == {'mode': 'exact', 'value': 2}
    assert review['sources'][field] == 'manual'

    if legacy_cached:
        store = TaskStore(path.parent)
        state = store.load_state()
        state['parameter_extraction']['values'][field] = {'mode': 'exact', 'value': 2}
        store.save_state(state)
    assert terminal.edit_review(path, review, reader(['/reset qed_order']), lambda _: None)
    review = runner.run_resume(str(path))['parameter_review']
    assert not review['conflicts'] and review['values'][field] == 2
    assert review['sources'][field] == 'request / clarification'
    assert len(client.inputs) == 3 and not cards


def test_parameter_text_repairs_invalid_cut_before_confirmation(parameter_tasks, monkeypatch):
    root, cards = parameter_tasks
    form = {'values': {'simulation.generation.nevents': 137}}
    cut = {'observable': 'dilepton_mass', 'minimum': 42, 'unit': 'GeV'}
    draft = {
        'simulation.process': 'p p > e+ e-',
        'simulation.model.restriction': 'full',
        'production.qcd_order': 0,
        'production.qed_order': 2,
        'simulation.generation.cuts': [{**cut, 'maximum': -1}],
    }
    repaired = {**draft, 'simulation.generation.cuts': [cut]}
    client = Client([parameter_response(draft), parameter_response(repaired)])
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    path = tasks.create_task('Generate a Drell–Yan electron pair above 42 GeV.', root,
                             parameter_form=True, runtime={'require_parameter_review': True})
    tasks.save_parameter_form(path, form)

    paused = runner.run_task(str(path))
    review = paused['parameter_review']
    assert paused['exit_code'] == 5 and len(client.inputs) == 2 and not cards
    assert parameter_prompt_section(client, 0, 'Prefilled form values') == form['values']
    assert parameter_prompt_section(client, 1, 'Previous extracted draft') == draft
    feedback = parameter_prompt_section(client, 1, 'Current merged form and validation feedback')
    assert feedback['values']['simulation.generation.nevents'] == 137
    assert any('cuts.0.range' in item for item in feedback['errors'])
    assert not review['errors'] and not review['missing']
    assert review['values']['simulation.generation.cuts'] == [cut]
    assert review['values']['simulation.generation.nevents'] == 137
    assert payload(path)['parameter_form']['values'] == form['values']

    tasks.save_parameter_form(path, {**form, 'confirmation': review['confirmation']})
    assert runner.run_resume(str(path))['status'] == 'completed'
    assert len(client.inputs) == 2
    assert cards[0]['simulation']['generation']['cuts'] == [cut]
    assert cards[0]['simulation']['generation']['nevents'] == 137


def test_parameter_repair_sends_invalid_process_legs_and_expected_type_to_model(parameter_tasks, monkeypatch):
    root, cards = parameter_tasks
    process = {'initial_state': ['p', 'p'], 'final_state': ['e+', 'e-']}
    valid = {
        'simulation.process': process,
        'simulation.model.restriction': 'full',
        'production.qcd_order': 0,
        'production.qed_order': 2,
        'analysis.pair_pdg_ids': [-11, 11],
        'analysis.range_GeV': [66, 116],
    }
    invalid = {**valid, 'simulation.process': {**process, 'final_state': [-11, 11]}}
    client = Client([parameter_response(invalid), parameter_response(valid)])
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    path = tasks.create_task('Generate a Drell–Yan electron pair.', root, parameter_form=True, runtime={'require_parameter_review': True})
    tasks.save_parameter_form(path, {'values': {
        'simulation.generation.beam_types': [1, 1],
        'simulation.generation.nevents': 137,
    }})

    paused = runner.run_task(str(path))
    assert paused['exit_code'] == 5 and len(client.inputs) == 2 and not cards

    prompt = client.inputs[0]['messages'][1]['content']
    assert 'member list use MadGraph particle-name strings' in prompt
    assert 'Use signed integer PDG IDs only in analysis.pair_pdg_ids.' in prompt
    assert 'Start the summary with the specific field or requirement' in prompt
    example = parameter_prompt_section(client, 0, 'Example finish_stage arguments')
    assert example['stage'] == 'plan_resolve' and example['complete'] is True
    example_request = example['request']
    example_process = example_request['simulation.process']
    for name in ('initial_state', 'final_state'):
        assert example_process[name] and all(type(leg) is str for leg in example_process[name])
    pair = example_request['analysis.pair_pdg_ids']
    assert len(pair) == 2 and all(type(pid) is int and pid for pid in pair)

    assert parameter_prompt_section(client, 1, 'Previous extracted draft') == invalid
    feedback = parameter_prompt_section(client, 1, 'Current merged form and validation feedback')
    assert feedback['values']['simulation.generation.nevents'] == 137
    assert feedback['values']['simulation.process']['final_state'] == [-11, 11]
    error, = feedback['errors']
    assert 'process.final_state' in error and 'string MadGraph particle names' in error
    assert 'analysis.pair_pdg_ids' in error and '[-11, 11]' in error
    review = paused['parameter_review']
    assert not review['errors'] and not review['missing']
    assert review['values']['simulation.process']['final_state'] == ['e+', 'e-']


def test_parameter_text_failed_repair_waits_for_user_edits_without_retrying(parameter_tasks, monkeypatch):
    root, cards = parameter_tasks
    draft = {
        'simulation.process': 'p p > e+ e-',
        'simulation.model.restriction': 'full',
        'production.qcd_order': 0,
    }
    client = Client([parameter_response(draft), parameter_response(draft)])
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    path = tasks.create_task('Generate an electron pair.', root, parameter_form=True)

    paused = runner.run_task(str(path))
    assert paused['exit_code'] == 5 and not cards
    assert 'production.qed_order' in paused['parameter_review']['missing']
    assert len(client.inputs) == 2
    assert runner.run_resume(str(path))['parameter_review']['missing'] == paused['parameter_review']['missing']
    assert len(client.inputs) == 2

    form = {'values': {'production.qed_order': 2}}
    tasks.save_parameter_form(path, form)
    assert runner.run_resume(str(path))['status'] == 'completed'
    assert len(client.inputs) == 2 and cards[0]['production']['qed_order'] == 2


def test_follow_up_clarification_resumes_same_parameter_repair(parameter_tasks, monkeypatch):
    root, cards = parameter_tasks
    draft = {
        'simulation.process': 'p p > e+ e-',
        'simulation.model.restriction': 'full',
        'production.qcd_order': 0,
    }
    question = 'How should the electromagnetic order be restricted?'
    follow_up = 'What maximum electromagnetic order should be included?'
    client = Client([
        parameter_response(draft),
        response(('ask_user', {'field': 'production.qed_order', 'question': question})),
        response(('ask_user', {'field': 'production.qed_order', 'question': follow_up})),
        parameter_response({**draft, 'production.qed_order': 2}),
    ])
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    path = tasks.create_task('Generate an electron pair.', root, parameter_form=True, runtime={'require_parameter_review': True})
    form = {'values': {'simulation.generation.nevents': 137}}
    tasks.save_parameter_form(path, form)

    paused = runner.run_task(str(path))
    assert paused['exit_code'] == 5 and len(client.inputs) == 2
    assert paused['user_questions'][0]['question'] == question
    assert runner.run_resume(str(path))['exit_code'] == 5 and len(client.inputs) == 2
    first_topic = paused['user_questions'][0]['topic']
    tasks.save_answer(path, first_topic, 'Use an upper bound.')
    next_pause = runner.run_resume(str(path))
    second_question, = next_pause['user_questions']
    assert next_pause['exit_code'] == 5 and second_question['question'] == follow_up
    assert second_question['topic'] != first_topic and not cards
    assert 'Use an upper bound.' in client.inputs[2]['messages'][1]['content']
    tasks.save_answer(path, second_question['topic'], 'Include up to order two.')
    review = runner.run_resume(str(path))['parameter_review']

    assert parameter_prompt_section(client, 3, 'Previous extracted draft') == draft
    assert parameter_prompt_section(client, 1, 'Current merged form and validation feedback') == (
        parameter_prompt_section(client, 3, 'Current merged form and validation feedback'))
    assert [entry['answer'] for entry in parameter_prompt_section(client, 3, 'User answers')] == [
        'Use an upper bound.', 'Include up to order two.']
    assert not review['missing'] and not review['errors'] and not cards
    tasks.save_parameter_form(path, {**form, 'confirmation': review['confirmation']})
    assert runner.run_resume(str(path))['status'] == 'completed'
    assert len(client.inputs) == 4 and cards[0]['production']['qed_order'] == 2


@pytest.mark.parametrize('legacy_draft', [False, True])
def test_reset_restores_explicit_text_and_clarification_values(parameter_tasks, monkeypatch, legacy_draft):
    root, cards = parameter_tasks
    event_count = 'simulation.generation.nevents'
    qed_order = 'production.qed_order'
    requested = {event_count: 5000, qed_order: 2}
    extracted = {
        'simulation.process': 'p p > e+ e-',
        'simulation.model.restriction': 'full',
        'production.qcd_order': 0,
        **requested,
    }
    question = 'Which QED order should I use?'
    answer = 'Use a QED order cap of 2.'
    responses = [
        response(('ask_user', {'field': qed_order, 'question': question})),
        parameter_response(extracted),
    ]
    if legacy_draft:
        responses.append(parameter_response(extracted))
    client = Client(responses)
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    path = tasks.create_task('Generate exactly 5000 Drell–Yan electron pair events.', root,
                             parameter_form=True, runtime={'require_parameter_review': True})
    tasks.save_parameter_form(path, {'values': {event_count: requested[event_count]}})
    paused = runner.run_task(str(path))
    assert paused['user_questions'][0]['question'] == question

    tasks.save_parameter_form(path, {'values': requested})
    tasks.save_answer(path, paused['user_questions'][0]['topic'], answer)
    review = runner.run_resume(str(path))['parameter_review']
    assert not review['errors'] and not review['conflicts'] and not review['missing']
    assert parameter_prompt_section(client, 1, 'Prefilled form values') == requested
    assert len(client.inputs) == 2
    if legacy_draft:
        store = TaskStore(path.parent)
        state = store.load_state()
        state['parameter_extraction'].pop('schema_version')
        for field in requested:
            state['parameter_extraction']['values'].pop(field)
        store.save_state(state)

    for field, value in requested.items():
        assert terminal.edit_review(path, review, reader([f'/reset {field}']), lambda _: None)
        resumed = runner.run_resume(str(path))
        review = resumed['parameter_review']
        assert not review['errors'] and not review['conflicts']
        assert review['values'][field] == value
        assert review['sources'][field] == 'request / clarification'
        assert resumed['clarifications'][0]['answer'] == answer

    assert len(client.inputs) == len(responses)
    prompt = client.inputs[-1]['messages'][1]['content']
    assert '5000 Drell–Yan' in prompt and answer in prompt
    assert 'even if it matches a default or prefilled value' in prompt
    assert 'settings supplied only by the form or defaults' in prompt
    assert terminal.edit_review(path, review, reader(['/confirm', 'yes']), lambda _: None)
    assert runner.run_resume(str(path))['status'] == 'completed'
    request, = cards
    assert request['simulation']['generation']['nevents'] == 5000
    assert request['production']['qed_order'] == 2


def test_parameter_text_reports_unsupported_request_without_repair_or_confirmation(parameter_tasks, monkeypatch):
    root, cards = parameter_tasks
    reason = 'The form cannot represent the explicitly requested transverse W polarizations.'
    client = Client([response(('finish_stage', {
        'stage': 'plan_resolve', 'complete': False, 'summary': reason,
    }))])
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    path = tasks.create_task('Generate two transversely polarized W bosons.', root, parameter_form=True)

    paused = runner.run_task(str(path))
    assert paused['exit_code'] == 5 and not paused['user_questions'] and not cards
    assert any(reason in error for error in paused['parameter_review']['errors'])
    assert len(client.inputs) == 1


@pytest.mark.parametrize(('choice', 'expected'), [('/keep nevents', 25), ('/use nevents', 50)])
@pytest.mark.parametrize('entry', ['chat', 'form'])
def test_parameter_text_conflict_requires_a_choice(parameter_tasks, monkeypatch, choice, expected, entry):
    root, cards = parameter_tasks
    extracted = {
        'simulation.process': 'p p > z h',
        'simulation.model.restriction': 'full',
        'simulation.generation.nevents': 50,
        'production.qcd_order': 0,
        'production.qed_order': 2,
        'analysis.pair_pdg_ids': [23, 25],
        'analysis.range_GeV': [200, 2000],
    }
    answers = [
        response(('write_file', {'path': 'must-not-exist', 'content': 'a card'}),
                 ('ask_user', {'field': 'simulation.model.restriction', 'question': 'Which restriction card should be used?'})),
        parameter_response(extracted),
    ]
    if entry == 'form':
        answers.append(parameter_response(extracted))
    client = Client(answers)
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    messages = []
    request_text = 'Generate 50 Zh events and plot invariant mass.'
    if entry == 'chat':
        commands = [f'/params {request_text}', 'full', '/set nevents 25']
    else:
        commands = ['/params', '/set nevents 25', f'/text {request_text}', 'full']
    terminal.run_chat(tasks_root=root, output_fn=messages.append, input_fn=reader([
        *commands, '/confirm', choice, '/confirm', 'yes', '/quit',
    ]))
    assert {tool['function']['name'] for tool in client.inputs[0]['tools']} == {'ask_user', 'finish_stage', 'search_manual'}
    assert not (root / 'task1/must-not-exist').exists()
    assert len(client.inputs) == len(answers)
    assert any('Which restriction card should be used?' in item for item in messages)
    assert any('MadGraph run_card.dat template' in item for item in messages)
    if entry == 'chat':
        assert any('simulation.generation.nevents  50  [request / clarification]' in item for item in messages)
    assert any('Conflict on simulation.generation.nevents: manual 25, text 50' in item for item in messages)
    assert any('Fill all missing parameters' in item for item in messages)
    request, = cards
    assert request['simulation']['generation']['nevents'] == expected
    confirmed = payload(root / 'task1/parameter_confirmation.json')
    assert confirmed['clarifications'][0]['answer'] == 'full'
    assert confirmed['sources']['simulation.generation.nevents'].startswith(
        'manual' if expected == 25 else 'request / clarification')


@pytest.mark.parametrize(('choice', 'mass_minimum'), [('/keep cuts', 45), ('/use cuts', 40)])
def test_cut_conflict_resolution_preserves_independent_cuts(parameter_tasks, monkeypatch, choice, mass_minimum):
    root, cards = parameter_tasks
    field = 'simulation.generation.cuts'
    mass_cut = {'observable': 'dilepton_mass', 'unit': 'GeV'}
    lepton_pt = {'observable': 'charged_lepton_pt', 'minimum': 25, 'unit': 'GeV'}
    lepton_eta = {'observable': 'abs_charged_lepton_eta', 'maximum': 2.5, 'unit': 'dimensionless'}
    entered_cut = {**mass_cut, 'minimum': 45}
    extracted_cut = {**mass_cut, 'minimum': 40, 'maximum': 125}
    extracted = {
        'production.qcd_order': {'mode': 'exact', 'value': 0},
        field: [extracted_cut, lepton_eta],
    }
    client = Client([parameter_response(extracted), parameter_response(extracted)])
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    path = tasks.create_task('Exclude QCD. Use pair mass 40–125 GeV and lepton |eta| up to 2.5.',
                             root, parameter_form=True)
    tasks.save_parameter_form(path, {'values': {
        'simulation.process': 'p p > e+ e-',
        'simulation.model.restriction': 'full',
        'production.qcd_order': 0,
        'production.qed_order': 2,
        field: [entered_cut, lepton_pt],
    }})

    review = runner.run_task(str(path))['parameter_review']
    assert not cards
    assert list(review['conflicts']) == [field]
    form_cut, = review['conflicts'][field]['form']
    text_cut, = review['conflicts'][field]['text']
    assert form_cut['observable'] == text_cut['observable'] == mass_cut['observable']
    assert (form_cut['minimum'], text_cut['minimum']) == (45, 40)
    assert terminal.edit_review(path, review, reader([choice]), lambda _: None)
    assert runner.run_resume(str(path))['status'] == 'completed'
    request, = cards
    assert request['production']['qcd_order'] == 0
    assert {cut['observable']: cut for cut in request['simulation']['generation']['cuts']} == {
        'dilepton_mass': {**mass_cut, 'minimum': mass_minimum, 'maximum': 125},
        'charged_lepton_pt': lepton_pt,
        'abs_charged_lepton_eta': lepton_eta,
    }


def test_revised_parameter_form_invalidates_old_confirmation_even_without_gates(parameter_tasks, monkeypatch):
    root, cards = parameter_tasks
    client = Client([])
    monkeypatch.setattr(runner, 'ModelClient', lambda _: client)
    path = tasks.create_task('', root, parameter_form=True, runtime={'gates_enabled': False, 'require_parameter_review': True})
    form = {'values': {
        'simulation.process': 'p p > e+ e-',
        'simulation.model.restriction': 'full',
        'production.qcd_order': 0, 'production.qed_order': 2,
    }}
    tasks.save_parameter_form(path, form)
    review = runner.run_task(str(path))['parameter_review']
    assert not review['missing'] and not review['errors']
    assert not (path.parent / 'request.json').exists()
    form['values']['simulation.generation.nevents'] = 100
    form['confirmation'] = review['confirmation']
    tasks.save_parameter_form(path, form)
    paused = runner.run_resume(str(path))
    assert paused['exit_code'] == 5 and not cards
    new_review = paused['parameter_review']
    assert new_review['confirmation'] != review['confirmation']
    assert new_review['values']['simulation.generation.seed'] == review['values']['simulation.generation.seed']
    form['confirmation'] = new_review['confirmation']
    tasks.save_parameter_form(path, form)
    assert runner.run_resume(str(path))['exit_code'] == 0
    assert cards[0]['simulation']['generation']['nevents'] == 100


@pytest.mark.parametrize('field', [
    'simulation.generation.beam_types', 'simulation.generation.beam_energies_GeV',
    'simulation.generation.pdf', 'production.maxjetflavor',
])
def test_empty_explicit_setting_cannot_fall_back_to_the_card_template(parameter_tasks, monkeypatch, field):
    root, cards = parameter_tasks
    monkeypatch.setattr(runner, 'ModelClient', lambda _: Client([]))
    path = tasks.create_task('', root, parameter_form=True, runtime={'gates_enabled': False})
    tasks.save_parameter_form(path, {'values': {
        'simulation.process': 'p p > e+ e-', 'simulation.model.restriction': 'full',
        'production.qcd_order': 0, 'production.qed_order': 2, field: None,
    }})
    review = runner.run_task(str(path))['parameter_review']
    assert review['errors']
    assert review['values'][field] is None
    assert not cards


def test_terminal_model_wizard_preselects_official_smeftsim(tmp_path):
    captured = []
    messages = []

    def run(path):
        captured.append(payload(path))
        return {'exit_code': 0, 'status': 'completed', 'task_id': 'task1', 'workspace': str(Path(path).parent)}

    # 2=Official SMEFTsim, 3=top flavour, 2=alphaScheme, 1=massless restriction
    entries = ['2', '3', '2', '1', 'Generate top pair with cHG=1', '/quit']
    assert terminal.run_chat(
        tasks_root=tmp_path, input_fn=reader(entries), output_fn=messages.append,
        run_fn=run, resume_fn=lambda _: pytest.fail('Unexpected resume'), select_model=True,
    ) == 0
    assert len(captured) == 1
    values = captured[0]['parameter_form']['values']
    assert values == {
        'simulation.model.collection': 'official',
        'simulation.model.model_id': 'SMEFTsim_top_alphaScheme_UFO',
        'simulation.model.version': '3.0.2',
        'simulation.model.basis': 'Warsaw',
        'simulation.model.flavour_scheme': 'top',
        'simulation.model.ew_input_scheme': 'alphaScheme',
        'simulation.model.restriction': 'massless',
    }
    assert any('SMEFTsim_top_alphaScheme_UFO' in m for m in messages)


def test_terminal_model_wizard_builtin_sm_and_mid_session_switch(tmp_path):
    captured = []

    def run(path):
        captured.append(payload(path))
        return {'exit_code': 0, 'status': 'completed', 'task_id': Path(path).parent.name,
                'workspace': str(Path(path).parent)}

    # Startup: 1=Built-in SM, 1=default (massive b) -> task1 -> /model -> 3=Auto-detect -> task2 -> /quit
    entries = ['1', '1', 'Generate Drell-Yan dielectrons', '/model', '3', 'Generate another run', '/quit']
    assert terminal.run_chat(
        tasks_root=tmp_path, input_fn=reader(entries), output_fn=lambda _: None,
        run_fn=run, resume_fn=lambda _: pytest.fail('Unexpected resume'), select_model=True,
    ) == 0
    assert len(captured) == 2
    assert captured[0]['parameter_form']['values'] == {
        'simulation.model.collection': 'builtin',
        'simulation.model.model_id': 'sm',
        'simulation.model.version': '2.9.27',
        'simulation.model.restriction': 'default',
    }
    assert captured[1]['parameter_form']['values'] == {}


def test_terminal_model_wizard_quit_exits_cleanly(tmp_path):
    messages = []
    assert terminal.run_chat(
        tasks_root=tmp_path, input_fn=reader(['/quit']), output_fn=messages.append,
        run_fn=lambda _: pytest.fail('No task should start'), select_model=True,
    ) == 0
    assert list(tmp_path.iterdir()) == []
    assert any('Exited interactive task console.' in m for m in messages)
