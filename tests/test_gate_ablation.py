"""The no-gate route executes a complete task without any checker invocation."""
import json
from pathlib import Path

import pytest

from nsbi_agent.workflow import checks, graph, runner
from nsbi_agent.workflow.prompts import ungated_system_prompt
from nsbi_agent.workflow.state import PROJECT_ROOT, TaskStore


def test_no_gate_graph_runs_without_checker_feedback(tmp_path, monkeypatch):
    store = TaskStore(tmp_path / 'workspace').create()
    def forbidden(*args, **kwargs):
        raise AssertionError('automatic checker called in no-gate workflow')
    for name in ['run_environment_check', 'run_spec_check', 'run_card_check', 'run_sample_check', 'run_experience_check']:
        monkeypatch.setattr(checks, name, forbidden)
    request = store.write_json('request.json', {'simulation': {'process': {'initial_state': ['p','p'],
        'final_state': ['e+','e-']}, 'generation': {'nevents': 2}}, 'analysis': {}})
    defaults = store.write_json('defaults.json', {})
    cards = {}
    for name in ['param_card', 'run_card', 'process_card']:
        cards[name] = str(store.write_json('cards/' + name + '.json', {}))
    script = store.workspace / 'run.sh';script.write_text('true\n')
    event = store.workspace / 'Events/events.lhe';event.parent.mkdir();event.write_text(
        '<LesHouchesEvents><init>2212 2212 6500 6500 0 0 0 0 3 1\n2.5 0.1 1.0 1\n</init>'
        '<event>2 1 1.0 80 0 0\n11 1 0 0 0 0 40 0 0 40 0 0 9\n-11 1 0 0 0 0 -40 0 0 40 0 0 9\n'
        '</event></LesHouchesEvents>')
    banner = event.parent / 'run_01_banner.txt'
    banner.write_text('<MGRunCard>15.0 = bwcutoff\n3, 4 = me_frame\n</MGRunCard>')
    seen = []
    class Client:
        def chat(self, messages, **kwargs):
            assert messages[0]['content'] == ungated_system_prompt()
            user = messages[1]['content']
            if '## Stage: plan_resolve' in user:
                stage='plan_resolve';extra={'artifacts': {'request': str(request), 'defaults': str(defaults)}}
            elif '## Stage: prepare_cards' in user:
                assert 'checker 3' not in user.lower()
                assert 'full precision from the selected UFO' in user and '"Gf":' in user
                stage='prepare_cards';extra={'artifacts':cards, 'proposed_job': {'script': str(script),
                    'cwd':str(store.workspace), 'expected_outputs':[str(event.parent)]}}
            else:
                pytest.fail('Standard plots must not request a model turn')
            seen.append(stage)
            call={'id':str(len(seen)), 'type':'function', 'function':{'name':'finish_stage',
                'arguments':json.dumps({'stage':stage,'complete':True,'summary':'done',**extra})}}
            return {'content':'','tool_calls':[call], 'usage':{},'model':'fake','latency_s':0}
    task={'task_id':'test','task_file':'test.json','workspace':str(store.workspace),'user_request':'test',
          'runtime':{**runner.DEFAULT_RUNTIME,'gates_enabled':False,'require_card_review':False}, 'experience':{},'fixtures':[],
          'analysis':{},'task_type':'generation'}
    controller=graph.TaskController(store,Client(),task)
    record={'job_id':'fake','cwd':str(store.workspace),'expected_outputs':[str(event.parent)],
            'status':'finished','exit_code':0,'elapsed_s':1}
    monkeypatch.setattr(controller.jobs,'start',lambda **kwargs:record)
    monkeypatch.setattr(controller.jobs,'status',lambda job:record)
    monkeypatch.setattr(graph,'load_job',lambda *args:record)
    result=controller.start(runner.initial_state(task))
    assert result['status']=='completed' and result['checks']=={} and result['check_history']==[]
    assert seen==['plan_resolve','prepare_cards']
    assert result['delivery']['plot_mode'] == 'template'
    assert '2.5 ± 0.1 pb' in Path(result['delivery']['summary']).read_text()
    assert result['delivery']['requested_configuration']['recorded_run_card']['me_frame'] == [3, 4]
    assert 'requested_configuration' in result['delivery'] and 'verified_configuration' not in result['delivery']
    rows=[json.loads(line) for line in store.trajectory_path.open()]
    assert not any(row['kind']=='check_result' for row in rows)
    assert not any(row.get('name') in ['check_environment','check_spec','check_cards','check_sample','dispositions','experience'] for row in rows if row['kind']=='node')


@pytest.mark.parametrize('value',[0,1,'false',None])
def test_gate_setting_must_be_boolean(tmp_path,value):
    path=tmp_path/'task.json';path.write_text(json.dumps({'task_id':'t','workspace':str(PROJECT_ROOT/'workspace/t'),
        'user_request':'test','runtime':{'gates_enabled':value}}))
    with pytest.raises(runner.TaskFileError,match='gates_enabled'):runner.load_task_file(path)


@pytest.mark.parametrize('value', [0, 1, 'false', None])
def test_native_card_preparation_setting_must_be_boolean(tmp_path, value):
    path = tmp_path / 'task.json'
    path.write_text(json.dumps({
        'task_id': 't', 'workspace': str(PROJECT_ROOT / 'workspace/t'),
        'user_request': 'test', 'runtime': {'native_card_preparation': value},
    }))
    with pytest.raises(runner.TaskFileError, match='native_card_preparation'):
        runner.load_task_file(path)


def test_disabling_native_card_preparation_uses_general_card_agent(tmp_path, monkeypatch):
    store = TaskStore(tmp_path / 'workspace').create()
    monkeypatch.setattr(graph, 'prepare_confirmed',
                        lambda *a, **k: pytest.fail('prepare_confirmed must not run when native_card_preparation=False'))
    cards = {}
    for name in ('param_card', 'run_card', 'process_card'):
        cards[name] = str(store.write_json('cards/' + name + '.dat', {}))
    script = store.workspace / 'run_events.sh'
    script.write_text('true\n')
    seen_tools = []

    class Client:
        def chat(self, messages, tools=None, **kwargs):
            seen_tools.append({t['function']['name'] for t in (tools or [])})
            call = {'id': '1', 'type': 'function', 'function': {
                'name': 'finish_stage', 'arguments': json.dumps({
                    'stage': 'prepare_cards', 'complete': True, 'summary': 'authored via general tools',
                    'artifacts': cards,
                    'proposed_job': {'script': str(script), 'cwd': str(store.workspace),
                                     'expected_outputs': [str(store.workspace / 'Events')]},
                })}}
            return {'content': '', 'tool_calls': [call], 'usage': {}, 'model': 'fake', 'latency_s': 0}

    request = {'simulation': {'process': 'p p > e+ e-', 'stage': 'parton',
                              'model': {'collection': 'builtin', 'model_id': 'sm', 'restriction': 'default'},
                              'generation': {'nevents': 10, 'seed': 1, 'beam_types': [1, 1],
                                             'beam_energies_GeV': [6500, 6500], 'cuts': [],
                                             'pdf': {'label': 'nn23lo1', 'set_id': 230000}}},
               'production': {'qcd_order': 0, 'qed_order': 2}}
    task = {'task_id': 't', 'task_file': 't.json', 'workspace': str(store.workspace), 'user_request': 'test',
            'fixtures': [], 'experience': {}, 'analysis': {},
            'parameter_form': {'values': {}, 'kept': {}},
            'runtime': {**runner.DEFAULT_RUNTIME, 'native_card_preparation': False, 'require_card_review': True}}
    controller = graph.TaskController(store, Client(), task)
    from nsbi_agent.workflow.state import json_fingerprint
    state = {**runner.initial_state(task), 'stage': 'prepare_cards', 'request': request,
             'request_sha256': json_fingerprint(request),
             'parameter_confirmation': 'confirmed-token'}
    updates = controller.node_prepare_cards(state)
    assert updates['stage'] == 'inject_fixture'
    assert len(seen_tools) == 1
    assert 'run_command' in seen_tools[0] and 'export_process' not in seen_tools[0]


def test_free_form_plan_can_still_use_layer2_native_card_preparation(tmp_path, monkeypatch):
    store = TaskStore(tmp_path / 'workspace').create()
    cards = {}
    for name in ('param_card', 'run_card', 'process_card'):
        cards[name] = str(store.write_json('cards/' + name + '.dat', {}))
    script = store.workspace / 'launch_confirmed.sh'
    script.write_text('true\n')
    called = []

    def fake_prepare(request, target, **kwargs):
        called.append((request, target))
        return {'artifacts': cards,
                'proposed_job': {'script': str(script), 'cwd': str(store.workspace),
                                 'expected_outputs': [str(store.workspace / 'Events')]},
                'summary': 'Prepared natively.'}

    monkeypatch.setattr(graph, 'prepare_confirmed', fake_prepare)
    task = {'task_id': 't', 'task_file': 't.json', 'workspace': str(store.workspace), 'user_request': 'test',
            'fixtures': [], 'experience': {}, 'analysis': {},
            'runtime': {**runner.DEFAULT_RUNTIME, 'native_card_preparation': True, 'gates_enabled': True}}
    controller = graph.TaskController(store, None, task)
    request = {'simulation': {'process': 'p p > e+ e-', 'stage': 'particle', 'generation': {'cuts': []}}}
    state = {**runner.initial_state(task), 'stage': 'prepare_cards', 'request': request, 'request_sha256': 'abc'}
    updates = controller.node_prepare_cards(state)
    assert len(called) == 1
    assert updates['stage'] == 'inject_fixture'
