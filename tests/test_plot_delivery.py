import json
from pathlib import Path

import pytest

from nsbi_agent.interaction import plot_questions, terminal
from nsbi_agent.workflow import analysis, checks
from nsbi_agent.workflow.graph import TaskController
from nsbi_agent.workflow.parameters import build_review
from nsbi_agent.workflow.state import TaskStore, sha256_file


def test_custom_plot_keeps_full_request_and_has_no_mass_defaults():
    fields = {'simulation.process': 'p p > e+ e-', 'analysis.plot_request': 'electron rapidity, normalized to unit area'}
    form = build_review(fields, {}, {}, 42, check_physics=False)
    settings = form['request']['analysis']
    assert settings == {'plot_request': fields['analysis.plot_request']}
    assert not any(k.startswith('analysis.') for k in form['missing'])
    config = analysis.analysis_config('t', form['request'], 'events.lhe')
    assert config['plot_request'] == settings['plot_request'] and 'pair_pdg_ids' not in config
    assert not analysis.standard_plot({'observable': 'm_ee', 'normalization': 'unit area'})
    assert analysis.standard_plot({'observable': 'm_ee', 'bins': 25})


def test_custom_plot_routes_and_reads_cross_section_from_sample(tmp_path, monkeypatch):
    store = TaskStore(tmp_path).create()
    event = tmp_path / 'events.lhe'
    event.write_text('<LesHouchesEvents><init>1 1 5 5 0 0 0 0 3 2\n2 0.1 1 10\n3 0.2 1 11\n</init></LesHouchesEvents>')
    monkeypatch.setattr(checks, 'find_event_file', lambda _: str(event))
    controller = TaskController(store, None, {})
    request = {'simulation': {'process': 'g g > t t~'}, 'analysis': {'plot_request': 'top rapidity'}}
    def custom(state, name, prompt):
        assert name == 'analyze_deliver' and 'top rapidity' in prompt and 'Omit physics interpretation' in prompt
        paths = {}
        for key, file in [('table','analysis.json'), ('plot','plot.png'), ('program','analysis.py')]:
            path = tmp_path / 'analysis' / file
            path.write_text(json.dumps({'observable':'y_top', 'observable_unit':'', 'bin_edges':[-1,0,1],
                                        'bin_contents':[0,2], 'normalization':'counts', 'selection':'stable top'}))
            if key == 'plot':
                from PIL import Image
                Image.new('RGB', (4, 4)).save(path)
            paths[key] = str(path)
        return {'artifacts': paths, 'summary': 'Unsolicited explanation.'}
    monkeypatch.setattr(controller, '_run_agent_stage', custom)
    delivery = controller.node_analyze_deliver({'task_id':'trial', 'workspace':str(tmp_path),
                                               'request':request})['delivery']
    text = Path(delivery['summary']).read_text()
    assert delivery['plot_mode'] == 'agent' and 'y_top' in text and 'GeV' not in text
    assert 'Unsolicited' not in text and 'Unsolicited' not in delivery['analysis_summary']
    assert '2 ± 0.1 pb' in text and '3 ± 0.2 pb' in text


@pytest.mark.parametrize('exit_text', ['quit', '/quit', '/back'])
def test_delivery_dialog_does_not_call_model_until_a_question(tmp_path, monkeypatch, exit_text):
    called = []
    monkeypatch.setattr(terminal, 'answer_question', lambda *args: called.append(args))
    entries = iter(['', exit_text])
    assert terminal._plot_dialog(tmp_path, lambda _: next(entries), lambda _: None) == (exit_text == '/back')
    assert not called


def test_reopen_questions_with_local_evidence_and_no_rerun(tmp_path, monkeypatch):
    store = TaskStore(tmp_path/'task1').create()
    task_file = store.write_json('task1.json', {})
    table = store.write_json('analysis/analysis.json', {'observable':'mass', 'sumw_per_bin':list(range(160))})
    plot = store.workspace/'analysis/plot.png'
    plot.write_bytes(b'plot')
    delivery = {'plot':str(plot), 'table':str(table), 'table_sha256':sha256_file(table),
                'init_processes':[{'process_id':1,'cross_section_pb':1.5,'error_pb':0.01}]}
    state = {'status':'completed','delivery':delivery, 'request':{'simulation':{'process':'g g > z b b~'}}}
    store.save_state(state)
    kinds = []
    def post(self, payload):
        kinds.append(payload)
        if len(kinds) == 1:
            call = {'id':'t1','type':'function','function':{'name':'read_series',
                    'arguments':json.dumps({'key':'sumw_per_bin','offset':155})}}
            return {'choices':[{'message':{'tool_calls':[call]}}], 'usage':{}}
        return {'choices':[{'message':{'content':'已读取该样本的读数。'}}], 'usage':{}}
    monkeypatch.setattr(plot_questions.ModelClient, '_post', post)
    entries = iter(['/resume task1', '最后一个箱的权重？', '这个误差是什么？', '/quit'])
    shown = []
    terminal.run_chat(tasks_root=tmp_path, input_fn=lambda _: next(entries), output_fn=shown.append,
                      run_fn=lambda _: pytest.fail('should not rerun the task'),
                      resume_fn=lambda _: {'status':'completed','delivery':delivery})
    assert len(kinds) == 3 and shown.count('已读取该样本的读数。') == 2
    assert '1.5' in kinds[0]['messages'][1]['content']
    tool_reply = next(m for m in kinds[1]['messages'] if m['role'] == 'tool')
    assert json.loads(tool_reply['content']) == [155,156,157,158,159]
    assert any(m['role'] == 'assistant' and m['content'] == '已读取该样本的读数。' for m in kinds[2]['messages'])
    assert store.load_state() == state and sha256_file(table) == delivery['table_sha256']
    table.write_text('{}')
    with pytest.raises(ValueError, match='改变'):
        plot_questions.answer_question(task_file, 'how many?', [])
