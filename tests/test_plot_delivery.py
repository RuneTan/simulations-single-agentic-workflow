import json
from pathlib import Path

import pytest

from nsbi_agent.optional import plot_questions
from nsbi_agent.interaction import terminal
from nsbi_agent.optional import analysis_delivery as analysis, particle_analysis
from nsbi_agent.workflow import checks
from nsbi_agent.workflow.agent import StageError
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


@pytest.mark.parametrize(('stage', 'plot_name'), [
    ('parton', 'preview.txt'), ('particle', None), ('particle', 'missing.png'), ('particle', 'preview.txt'),
])
def test_custom_analysis_delivery(tmp_path, monkeypatch, stage, plot_name):
    store = TaskStore(tmp_path).create()
    event = tmp_path / 'events.lhe'
    event.write_text('<LesHouchesEvents><init>1 1 5 5 0 0 0 0 3 2\n2 0.1 1 10\n3 0.2 1 11\n</init></LesHouchesEvents>')
    monkeypatch.setattr(checks, 'find_event_file', lambda _: str(event))
    controller = TaskController(store, None, {'runtime': {'particle_analysis': True}} if stage == 'particle' else {})
    request = {'simulation': {'process': 'g g > t t~', 'stage': stage}, 'analysis': {'plot_request': 'top rapidity'}}
    def custom(state, name, prompt):
        assert name == 'analyze_deliver' and 'top rapidity' in prompt and 'Omit physics interpretation' in prompt
        table = store.write_json('analysis/analysis.json', {
            'observable': 'y_top', 'observable_unit': '', 'bin_edges': [-1, 0, 1],
            'bin_contents': [0, 2], 'normalization': 'counts', 'selection': 'stable top',
        })
        program = table.with_name('analysis.py')
        program.write_text('# custom analysis')
        paths = {'table': str(table), 'program': str(program)}
        if plot_name:
            paths['plot'] = plot_name
            if plot_name == 'preview.txt':
                table.with_name(plot_name).write_text('auxiliary preview')
                table.with_name('preview.svg').write_text('<svg/>')
        return {'artifacts': paths, 'summary': 'Unsolicited explanation.'}

    monkeypatch.setattr(controller, '_run_agent_stage', custom)
    state = {'task_id': 'trial', 'workspace': str(tmp_path), 'request': request}
    if stage == 'particle':
        bundle = tmp_path / 'shower'
        bundle.mkdir()
        hepmc = bundle / 'events.hepmc.gz'
        hepmc.write_bytes(b'shower fixture')
        state['shower'] = {'directory': str(bundle), 'hepmc_sha256': sha256_file(hepmc)}
    result = controller.node_analyze_deliver(state)
    assert result['stage'] == 'done'
    delivery = result['delivery']
    if stage == 'particle':
        assert delivery['hepmc'] == str(hepmc) and delivery['hepmc_sha256'] == sha256_file(hepmc)
        assert delivery['shower'] == str(bundle)
    if plot_name == 'preview.txt':
        for key, filename in [('plot', plot_name), ('plot_vector', 'preview.svg')]:
            path = tmp_path / 'analysis' / filename
            assert delivery[key] == str(path) and delivery[key + '_sha256'] == sha256_file(path)
    else:
        assert not {'plot', 'plot_sha256', 'plot_vector', 'plot_vector_sha256'}.intersection(delivery)
    text = Path(delivery['summary']).read_text()
    assert delivery['plot_mode'] == 'agent' and 'y_top' in text and 'GeV' not in text
    assert 'Unsolicited' not in text and 'Unsolicited' not in delivery['analysis_summary']
    assert '2 ± 0.1 pb' in text and '3 ± 0.2 pb' in text


@pytest.mark.parametrize('missing', ['observable', 'selection', 'normalization', 'observable_unit'])
def test_analysis_table_requires_measurement_metadata(missing):
    table = {'observable': 'rapidity', 'selection': 'inclusive', 'normalization': 'counts', 'observable_unit': '',
             'counts': [0]}
    del table[missing]
    with pytest.raises(ValueError):
        analysis.check_analysis_table(table)


@pytest.mark.parametrize('fields', [{}, {'bins': 8, 'edges': [0, 1], 'task_id': 1, 'case_id': 2},
                                    {'normalization': {'convention': 'counts', 'factor': 1}},
                                    {'rows': [{'value': [None, True, '3', float('nan'), float('inf')]}]},
                                    {'sumw': [], 'rates': {}}])
def test_table_requires_finite_measurement(fields):
    table = dict(observable='y', observable_unit='', selection='inclusive', normalization='counts')
    with pytest.raises(ValueError, match='finite measured value'):
        analysis.check_analysis_table({**table, **fields})


@pytest.mark.parametrize('fields', [{'counts': [0]}, {'sumw': [-1.5]}, {'bin_contents': {'first': 0}},
                                    {'cross_section_pb': 3}, {'rows': [{'value': 1.25}]}])
def test_table_accepts_measured_zero_signed_and_nested_values(fields):
    analysis.check_analysis_table(dict(observable='y', observable_unit='', selection='inclusive',
                                       normalization='counts', **fields))


@pytest.mark.parametrize('digest', ['missing', 'changed'])
def test_particle_delivery_requires_recorded_hepmc(tmp_path, monkeypatch, digest):
    store = TaskStore(tmp_path).create()
    event = tmp_path / 'events.lhe'
    event.write_text('<LesHouchesEvents><init>1 1 5 5 0 0 0 0 3 1\n2 0.1 1 10\n</init></LesHouchesEvents>')
    hepmc = tmp_path / 'events.hepmc.gz'
    hepmc.write_bytes(b'original')
    record = {'directory': str(tmp_path)}
    if digest == 'changed':
        record['hepmc_sha256'] = sha256_file(hepmc)

    def analyze(*args):
        hepmc.write_bytes(b'replaced during analysis')
        table = store.write_json('analysis/table.json', dict(observable='y', observable_unit='', value=0,
                                                             selection='all', normalization='counts'))
        program = table.with_name('selector.py')
        program.touch()
        return {'artifacts': {'table': str(table), 'program': str(program)}}

    controller = TaskController(store, None, {'runtime': {'particle_analysis': True}})
    monkeypatch.setattr(controller, '_run_agent_stage', analyze)
    with pytest.raises(StageError, match='HepMC'):
        controller.node_analyze_deliver({'task_id': 't', 'request': {'simulation': {'stage': 'particle'}},
                                        'shower': record, 'job': {'expected_outputs': [str(event)]}})


def test_particle_delivery_defaults_to_hepmc_only_without_llm_analysis(tmp_path, monkeypatch):
    from nsbi_agent.workflow import runner

    store = TaskStore(tmp_path).create()
    event = tmp_path / 'events.lhe'
    event.write_text('<LesHouchesEvents><init>1 1 5 5 0 0 0 0 3 1\n2.5 0.1 1 10\n</init></LesHouchesEvents>')
    bundle = tmp_path / 'shower'
    bundle.mkdir()
    hepmc = bundle / 'events.hepmc.gz'
    hepmc.write_bytes(b'verified hepmc bytes')
    digest = sha256_file(hepmc)
    monkeypatch.setattr(checks, 'find_event_file', lambda _: str(event))
    controller = TaskController(store, None, {})
    monkeypatch.setattr(controller, '_run_agent_stage', lambda *args, **kwargs: pytest.fail('unexpected LLM analysis'))
    monkeypatch.setattr(controller, '_particle_spectrum', lambda *args, **kwargs: pytest.fail('unexpected spectrum selector'))
    state = {
        'task_id': 'nikhef-hepmc',
        'workspace': str(tmp_path),
        'request': {'simulation': {'process': 'p p > t t~', 'stage': 'particle'}},
        'shower': {'directory': str(bundle), 'hepmc_sha256': digest, 'hard_events': 100, 'hepmc_events': 100},
    }
    result = controller.node_analyze_deliver(state)
    assert result['stage'] == 'done'
    delivery = result['delivery']
    assert delivery['plot_mode'] == 'hepmc_only'
    assert delivery['hepmc'] == str(hepmc) and delivery['hepmc_sha256'] == digest
    assert 'program' not in delivery and 'plot' not in delivery
    table = json.loads(Path(delivery['table']).read_text())
    assert table['hepmc_events'] == 100 and table['hepmc_sha256'] == digest
    summary = Path(delivery['summary']).read_text()
    assert '2.5 ± 0.1 pb' in summary and 'HepMC2 events: 100' in summary

    # Tampered or missing digest still fails HepMC integrity check in hepmc_only mode.
    state['shower']['hepmc_sha256'] = '0' * 64
    with pytest.raises(StageError, match='HepMC SHA-256'):
        controller.node_analyze_deliver(state)

    # Env switch enables/disables runtime.particle_analysis cleanly.
    task_file = tmp_path / 'task.json'
    task_file.write_text(json.dumps({
        'task_id': 't1', 'user_request': 'pp > tt~', 'workspace': str(runner.workspace_root(runner.PROJECT_ROOT) / 't1'),
    }))
    monkeypatch.delenv('NSBI_PARTICLE_ANALYSIS', raising=False)
    assert runner.load_task_file(task_file)['runtime']['particle_analysis'] is False
    monkeypatch.setenv('NSBI_PARTICLE_ANALYSIS', '1')
    assert runner.load_task_file(task_file)['runtime']['particle_analysis'] is True
    monkeypatch.setenv('NSBI_PARTICLE_ANALYSIS', 'invalid')
    with pytest.raises(runner.TaskFileError, match='NSBI_PARTICLE_ANALYSIS'):
        runner.load_task_file(task_file)


def test_plotless_particle_table_includes_signed_rates_and_errors(tmp_path, monkeypatch):
    raw = dict(counts=[1, 2, 0], sumw=[2, -3, 0], sumw2=[4, 5, 0], total_sumw=-4,
               underflow=-3, overflow=0, cutflow={'selected': 3})
    monkeypatch.setattr(particle_analysis, 'histogram', lambda *args, **kwargs: raw.copy())
    monkeypatch.setattr(analysis.template, 'read_init', lambda _: [{'cross_section_pb': 8}])
    config = tmp_path / 'config.json'
    config.write_text(json.dumps(dict(case_id='test', event_file='event', hard_event_file='hard', sample_label='sample',
                                      spectrum=dict(edges=[0, 1, 2, 3], units='GeV', counters=['selected']))))
    selector = tmp_path / 'selector.py'
    selector.write_text("OBSERVABLE='energy'\nSELECTION='inclusive'\n")

    def unavailable(table, sample, plot):
        assert table == json.loads((tmp_path / 'analysis.json').read_text())
        raise ImportError('no renderer')

    monkeypatch.setattr(particle_analysis, 'plot_particle_spectrum', unavailable)
    particle_analysis.render_selector(config, selector)
    table = json.loads((tmp_path / 'analysis.json').read_text())
    assert table['cross_section_per_bin_pb'] == [-4, 6, 0]
    assert table['bin_uncertainty_pb'] == pytest.approx([4, 2 * 5**0.5, 0])
    assert {k: table[k] for k in raw} == raw
    assert not (tmp_path / 'plot.png').exists()


def test_mass_spectrum_survives_unavailable_plot_renderer(tmp_path, monkeypatch):
    from test_sample_experience import sample_text

    monkeypatch.chdir(tmp_path)
    event = tmp_path / 'events.lhe'
    event.write_text(sample_text())
    (tmp_path / 'analysis_config.json').write_text(json.dumps({
        'event_file': str(event), 'pair_pdg_ids': [13, -13], 'bins': 1, 'range_GeV': [0, 30],
    }))

    def unavailable(*args):
        raise ImportError('renderer unavailable')

    monkeypatch.setattr(analysis.template, 'plot_mass_spectrum', unavailable)
    analysis.template.main()
    table = json.loads((tmp_path / 'analysis.json').read_text())
    assert table['sumw_per_bin'] == [1.0] and table['sumw2_per_bin'] == [2.5]
    assert not (tmp_path / 'plot.png').exists()


@pytest.mark.parametrize('exit_text', ['quit', '/quit', '/back'])
def test_delivery_dialog_does_not_call_model_until_a_question(tmp_path, monkeypatch, exit_text):
    called = []
    monkeypatch.setattr(plot_questions, 'answer_question', lambda *args: called.append(args))
    entries = iter(['', exit_text])
    assert terminal._plot_dialog(tmp_path, lambda _: next(entries), lambda _: None) == (exit_text == '/back')
    assert not called


def test_reopen_questions_without_plot_uses_table_and_does_not_rerun(tmp_path, monkeypatch):
    store = TaskStore(tmp_path/'task1').create()
    task_file = store.write_json('task1.json', {})
    table = store.write_json('analysis/analysis.json', {'observable':'mass', 'sumw_per_bin':list(range(160))})
    delivery = {'table':str(table), 'table_sha256':sha256_file(table),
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
        return {'choices':[{'message':{'content':'Read the delivered sample table.'}}], 'usage':{}}
    monkeypatch.setattr(plot_questions.ModelClient, '_post', post)
    entries = iter(['/resume task1', 'What is the last bin weight?', 'What is this uncertainty?', '/quit'])
    shown = []
    terminal.run_chat(tasks_root=tmp_path, input_fn=lambda _: next(entries), output_fn=shown.append,
                      run_fn=lambda _: pytest.fail('should not rerun the task'),
                      resume_fn=lambda _: {'status':'completed','delivery':delivery})
    assert len(kinds) == 3 and shown.count('Read the delivered sample table.') == 2
    assert '1.5' in kinds[0]['messages'][1]['content']
    tool_reply = next(m for m in kinds[1]['messages'] if m['role'] == 'tool')
    assert json.loads(tool_reply['content']) == [155,156,157,158,159]
    assert any(m['role'] == 'assistant' and m['content'] == 'Read the delivered sample table.' for m in kinds[2]['messages'])
    assert store.load_state() == state and sha256_file(table) == delivery['table_sha256']
    table.write_text('{}')
    with pytest.raises(ValueError, match='changed after delivery'):
        plot_questions.answer_question(task_file, 'how many?', [])
