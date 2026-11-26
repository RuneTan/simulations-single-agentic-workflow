"""Regression coverage for reviewed launches, event provenance and particle spectra."""
import importlib.util
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace

import pyhepmc
import pytest

from nsbi_agent.interaction.tasks import save_answer
from nsbi_agent.workflow import analysis, checks, graph, jobs, particle_analysis, runner, tools
from nsbi_agent.workflow.state import PROJECT_ROOT, TaskStore, sha256_file
from test_card_review import pending
from test_sample_experience import sample_text


@pytest.mark.parametrize('requested', [False, True])
def test_reviewed_export_uses_default_and_scopes_reweight_writes(tmp_path, monkeypatch, requested):
    store, task_path, run = pending(tmp_path, monkeypatch, True)
    state = store.load_state()
    sim = state['request']['simulation']
    if requested:
        sim['reweighting'] = [{'weight_id': 'c1', 'coefficients': {}}]
    controller = graph.TaskController(store, None, runner.load_task_file(task_path))
    spec = checks.run_spec_check(store, state, 1)
    selected = json.loads(Path(spec['path']).read_text())['data']['model']
    native = {'artifacts': state['cards'].copy(), 'proposed_job': state['proposed_job']}
    rw = run.with_name('reweight_card.dat')

    def export(model, *args):
        assert model == selected
        return native

    def fill(param, resolved):
        assert resolved['model'] == selected and 'model' not in sim

    def author(store, client, stage, prompt, toolbox, **options):
        toolbox.tool_export_process({'commands': ['generate p p > z b b~']})
        for path in [run.with_name('pythia_card.dat'), store.workspace / rw.name]:
            with pytest.raises(tools.ToolError):
                toolbox.tool_write_file({'path': str(path), 'content': 'invalid'})
        write = {'path': str(rw), 'content': 'launch --rwgt_name=c1\n'}
        if requested:
            toolbox.tool_write_file(write)
        else:
            with pytest.raises(tools.ToolError):
                toolbox.tool_write_file(write)
        return {'summary': 'prepared'}

    monkeypatch.setattr(tools, 'export_process', export)
    monkeypatch.setattr(tools, 'fill_parameter_card', fill)
    monkeypatch.setattr(graph, 'run_stage', author)
    state.update(controller.node_prepare_cards(state))
    if requested:
        assert state['cards']['reweight_card'] == str(rw)
        checked = checks.run_card_check(store, state, 1)
        assert checked['bindings']['artifact_sha256']['reweight_card'] == sha256_file(rw)
        snapshot = controller._snapshot_cards(state, 1)
        assert snapshot['reweight_card']['sha256'] == sha256_file(rw)
        review = controller.node_launch(state)['card_review']
        assert write_in_review(rw, review)
    else:
        assert 'reweight_card' not in state['cards'] and not rw.exists()


def write_in_review(path, review):
    text = Path(review['path']).read_text()
    return path.read_text() in text and sha256_file(path) in text


@pytest.mark.parametrize('weights_present', [False, True])
def test_checker_four_enforces_validated_weights(tmp_path, weights_present):
    store = TaskStore(tmp_path).create()
    controller = graph.TaskController(store, None, {})
    event = tmp_path / 'events.lhe'
    lhe = sample_text()
    if not weights_present:
        lhe = re.sub(r'<rwgt>.*?</rwgt>|<initrwgt>.*?</initrwgt>', '', lhe)
    event.write_text(lhe)
    state = {'job': {'expected_outputs': [str(event)], 'cwd': str(tmp_path), 'exit_code': 0},
             'request': {'simulation': {'process': 'h > b b~', 'generation': {'nevents': 2},
                                        'reweighting': [{'weight_id': 'c1', 'coefficients': {}}]}}}
    state.update(controller.node_check_spec(state))
    assert state['checks']['spec']['status'] == 'succeeded'
    result = controller.node_check_sample(state)
    sample = result['checks']['sample']
    assert sample['bindings']['event_file_sha256'] == sha256_file(event)
    if weights_present:
        assert sample['status'] == 'succeeded'
    else:
        assert sample['status'] == 'failed'
        assert ('sample.weight.c1', '2', '0') in sample['failed_checks']


@pytest.mark.parametrize('name', ['pythia_card.dat', 'delphes_card.dat', 'pgs_card.dat', 'delphes_trigger.dat',
                                  'plot_card.dat', 'madanalysis5_parton_card.dat', 'madanalysis5_hadron_card.dat'])
def test_automatic_cards_invalidate_pending_launch(tmp_path, monkeypatch, name):
    store, task, run = pending(tmp_path, monkeypatch, True)
    state = store.load_state()
    controller = graph.TaskController(store, None, runner.load_task_file(task))
    first = controller.node_launch(state)['card_review']
    path = run.with_name(name)
    for content in ('setting A', 'setting B'):
        path.write_text(content)
        result = controller.node_launch({**state, 'card_approval': first['token']})
        second = result['card_review']
        assert result['exit_code'] == 5 and second['token'] != first['token']
        assert write_in_review(path, second)
        first = second


def test_non_form_revise_then_resume(tmp_path, monkeypatch):
    store, task, _ = pending(tmp_path, monkeypatch, False)
    review = runner.run_resume(task)['card_review']
    save_answer(task, review['topic'], '/revise change beams')

    def checkpoint(task, store, state):
        store.save_state(state)
        return state
    monkeypatch.setattr(runner, '_execute', checkpoint)
    revised = runner.run_resume(task)
    assert revised['stage'] == 'plan_resolve' and revised.get('parameter_extraction') is None
    assert runner.run_resume(task)['clarifications'][-1]['answer'] == 'change beams'


@pytest.mark.parametrize('settings', [
    {'pair_pdg_ids': [13, -13]}, {'bins': 0}, {'bins': 1.5}, {'bins': True},
    {'range_GeV': [10, 10]}, {'range_GeV': [0, float('inf')]}, {'range_GeV': [0]},
    {'pair_pdg_ids': [13, 13], 'range_GeV': [1, 10]}, {'pair_pdg_ids': ['11', -11]},
])
def test_incomplete_mass_templates_route_to_custom(settings):
    assert not analysis.standard_plot(settings)
    assert analysis.standard_plot({'pair_pdg_ids': [13, -13], 'bins': 3, 'range_GeV': [1, 10]})


@pytest.mark.parametrize(('names', 'weights', 'expected'), [
    (None, [-2.], -2.), (['0'], [-2.], -2.), (['central', 'var'], [-2., 9.], -2.),
    (['scale', 'Nominal'], [9., -2.], -2.),
    (['Weight_MERGING=0.000', 'Weight'], [0.01, 20.], 20.),
    (['Scale', 'Weight_MERGING=0.000'], [3., -2.], -2.),
    (None, [], None), ([], [1., 2.], None), (['scale'], [1.], None),
    (['central', 'nominal'], [1., 2.], None), (['nominal'], [1., 2.], None),
])
def test_nominal_weight_names(names, weights, expected):
    run = SimpleNamespace(weight_names=names) if names is not None else None
    event = SimpleNamespace(run_info=run, weights=weights)
    if expected is None:
        with pytest.raises(ValueError, match='weight'):
            particle_analysis.nominal_weight(event)
    else:
        assert particle_analysis.nominal_weight(event) == expected


def test_pinned_hepmc_scale_variations():
    path = PROJECT_ROOT / 'backends/madgraph/2.9.27/source/tests/input_files/test.hepmc.gz'
    with pyhepmc.open(str(path)) as events:
        event = next(iter(events))
        index = event.run_info.weight_names.index('Weight_MERGING=0.000')
        assert index > 0 and event.weights[0] != event.weights[index]
        assert particle_analysis.nominal_weight(event) == event.weights[index]


@pytest.mark.parametrize(('decay', 'conditional'), [
    ('25:onMode = off', True), ('24:onIfAny = 11 13', True), ('25:onIfAll = 22', True),
    ('25:onIfMatch = 22 22', True), ('25:oneChannel = 1 1 0 22 22', True),
    ('23:onMode = on', False), ('15:mayDecay = on', False),
])
def test_particle_rate_label_preserves_bin_values(tmp_path, monkeypatch, decay, conditional):
    from matplotlib.figure import Figure
    selector = tmp_path / 'selector.py'
    selector.write_text("OBSERVABLE='pT'\nSELECTION='inclusive'\n")
    config = tmp_path / 'analysis_config.json'
    config.write_text(json.dumps({'spectrum': {'edges': [0, 1], 'units': 'GeV', 'counters': []},
                                  'shower_decays': [decay], 'event_file': '', 'case_id': 'test',
                                  'sample_label': 'Higgs', 'hard_event_file': ''}))
    sums = dict(edges=[0, 1], sumw=[-1.], sumw2=[5.], total_sumw=4., total_events=3, selected_events=2)
    monkeypatch.setattr(particle_analysis, 'histogram', lambda *args, **kwargs: sums.copy())
    monkeypatch.setattr(analysis.template, 'read_init', lambda _: [{'cross_section_pb': 8.}])

    def inspect_plot(fig, *args, **kwargs):
        ax = fig.axes[0]
        assert ('forced decays' in ax.get_ylabel()) == conditional
        assert ax.patches[0].get_data().values.tolist() == [-2.]
    monkeypatch.setattr(Figure, 'savefig', inspect_plot)
    particle_analysis.render_selector(config, selector)
    table = json.loads((tmp_path / 'analysis.json').read_text())
    assert ('branching ratio not applied' in table['normalization']) == conditional
    assert table['hard_cross_section_pb'] == 8. and all(table[k] == v for k, v in sums.items())


@pytest.mark.parametrize(('plot', 'options', 'custom'), [
    ('leading jet pT', {}, False), ('cross section in pb per bin', {}, False),
    ('', {'instructions': 'A plot may use pb/bin or pb/GeV when the label states the convention.'}, False),
    ('unit-area plot', {}, True), ('probability density', {}, True), ('normalized to 1', {}, True),
    ('plot dσ/dpT', {}, True), ('plot dσ/dm', {}, True), ('plot in pb/GeV', {}, True),
    ('jet pT', {'normalization': 'unit area'}, True),
    ('SM vs EFT weights in pb/bin', {}, True), ('non-nominal weights', {}, True),
    ('重加权对比谱', {}, True), ('nominal event weights in pb/bin', {}, False),
])
def test_particle_dispatch_and_shower_config(tmp_path, monkeypatch, plot, options, custom):
    store = TaskStore(tmp_path).create()
    event = tmp_path / 'events.lhe'
    event.touch()
    (tmp_path / 'events.hepmc.gz').touch()
    controller = graph.TaskController(store, None, {'particle_spectrum': {'edges': [0, 1], **options}})
    state = {'task_id': 't', 'request': {'simulation': {'stage': 'particle', 'shower': {'decays': ['25:onMode = off']}},
                                         'analysis': {'plot_request': plot}}, 'shower': {'directory': str(tmp_path)},
             'job': {'expected_outputs': [str(event)]}}
    class Dispatched(Exception):
        pass

    def custom_plot(state, stage, prompt):
        assert stage == 'analyze_deliver' and custom and 'HepMC2' in prompt
        raise Dispatched

    def builtin_plot(state, config, path):
        assert not custom
        raise Dispatched
    monkeypatch.setattr(controller, '_run_agent_stage', custom_plot)
    monkeypatch.setattr(controller, '_particle_spectrum', builtin_plot)
    with pytest.raises(Dispatched):
        controller.node_analyze_deliver(state)
    config = store.read_json('analysis/analysis_config.json')
    assert config['shower_decays'] == ['25:onMode = off'] and config['spectrum']['edges'] == [0, 1]


def test_only_checked_banner_bytes_and_path_can_supply_settings(tmp_path):
    store = TaskStore(tmp_path).create()
    controller = graph.TaskController(store, None, {})
    banner = tmp_path / 'run_banner.txt'
    banner.write_text('<MGRunCard>99 = iseed\n</MGRunCard>')
    retained = store.write_json('checks/record.json', {'data': {'actual_run_settings': {'iseed': 7}},
                                'artifacts': [{'role': 'banner', 'path': str(banner), 'sha256': sha256_file(banner)}]})
    state = {'checks': {'cards_run_record': {'path': str(retained), 'sha256': sha256_file(retained)}}}

    def seed():
        return controller._verified_configuration(state, str(tmp_path / 'events.lhe'))['recorded_run_card']['iseed']
    assert seed() == 99
    other = banner.rename(tmp_path / 'other_banner.txt')
    assert seed() == 7
    other.rename(banner)
    banner.write_text('<MGRunCard>10 = iseed\n</MGRunCard>')
    assert seed() == 7


def load_script(name, path):
    spec = importlib.util.spec_from_file_location(name, PROJECT_ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_gentf_bundle_binds_sample_and_analysis_hashes(tmp_path):
    prepare = load_script('prepare', 'deploy/nikhef/gentf/prepare.py')
    store = TaskStore(tmp_path).create()
    event = tmp_path / 'events.lhe'
    event.write_text(sample_text())
    state = {'job': {'expected_outputs': [str(event)], 'cwd': str(tmp_path)},
             'request': {'simulation': {'generation': {'nevents': 2}}}}
    sample = checks.run_sample_check(store, state, 1, required_weight_ids=[])
    digest = sha256_file(event)
    table = store.write_json('analysis.json', dict(task_id='t', events=2, file_sha256=digest))
    delivery = dict(verified_configuration={'process': 'example', 'sample_reading': {'events': 2},
                    'recorded_run_card': dict(ebeam1=6500, ebeam2=6500, lpp1=1, lpp2=1, nevents=2, iseed=7)},
                    table_sha256=sha256_file(table), table=str(table), events=str(event))
    report = dict(status='completed', exit_code=0, task_id='t', runtime={'require_card_review': True},
                  checks={'sample': sample}, delivery=delivery)
    args = SimpleNamespace(summary=store.write_json('summary.json', report), table=None, lhe=None,
                           job_config='123456', release='AthGeneration,1.2.3', seed=42, max_events=None,
                           output=tmp_path / 'good')
    bundle = prepare.prepare(args)
    manifest = json.loads((bundle / 'payload/manifest.json').read_text())
    assert manifest['event_file_sha256'] == manifest['lhe_sha256'] == digest
    custom = dict(observable='jet pT', observable_unit='GeV', selection='inclusive', normalization='pb/bin')
    args.output = tmp_path / 'custom'
    table.write_text(json.dumps(custom))
    delivery['table_sha256'] = sha256_file(table)
    store.write_json('summary.json', report)
    bundle = prepare.prepare(args)
    manifest = json.loads((bundle / 'payload/manifest.json').read_text())
    assert (manifest['task'], manifest['input_events'], manifest['lhe_sha256']) == ('t', 2, digest)
    args.output = tmp_path / 'bad'
    for inconsistent in [dict(task_id='other'), dict(events=1)]:
        table.write_text(json.dumps({**custom, **inconsistent}))
        delivery['table_sha256'] = sha256_file(table)
        store.write_json('summary.json', report)
        with pytest.raises(ValueError):
            prepare.prepare(args)
    table.write_text(json.dumps(dict(task_id='t', events=2, file_sha256='0' * 64)))
    delivery['table_sha256'] = sha256_file(table)
    store.write_json('summary.json', report)
    with pytest.raises(ValueError, match='checked analysis'):
        prepare.prepare(args)
    event.write_text(sample_text().replace('1.5 20', '2.5 20'))
    table.write_text(json.dumps(dict(task_id='t', events=2, file_sha256=sha256_file(event))))
    delivery['table_sha256'] = sha256_file(table)
    store.write_json('summary.json', report)
    with pytest.raises(ValueError, match='sample checker digest'):
        prepare.prepare(args)
    assert not args.output.exists()


def test_unattended_trial_wait_and_unexpected_pause(tmp_path, monkeypatch):
    trials = load_script('trials', 'experiments/heptoolbench/run_trials.py')
    task = tmp_path / 'trial/task.json'
    settings = []
    def create(request, runtime):
        settings.append(runtime)
        return task
    monkeypatch.setattr(trials, 'create_task', create)
    monkeypatch.setattr(trials, 'run_task', lambda _: {'exit_code': 3})
    monkeypatch.setattr(trials, 'run_resume', lambda _: {'exit_code': 5, 'status': 'awaiting_user'})
    monkeypatch.setattr(trials, 'save_outputs', lambda *args: None)
    monkeypatch.setattr(trials.time, 'sleep', lambda _: None)
    output = tmp_path / 'campaign'
    monkeypatch.setattr(sys, 'argv', ['trials', str(output)])
    with pytest.raises(RuntimeError, match='paused'):
        trials.main()
    assert settings == [{'gates_enabled': True, 'require_card_review': False}]
    assert json.loads((output / 'campaign.json').read_text())[0]['result']['exit_code'] == 5


@pytest.mark.parametrize('checkpoint,current', [
    (None, {'session': 9, 'group': 9, 'start': 3}),
    ({'session': 9, 'group': 9, 'start': 3}, None),
    ({'session': 9, 'group': 9, 'start': 3}, {'session': 9, 'group': 9, 'start': 4}),
])
def test_unverified_timeout_fails_without_signalling_or_retry(tmp_path, monkeypatch, checkpoint, current):
    store = TaskStore(tmp_path).create()
    controller = graph.TaskController(store, None, {})
    job = dict(job_id='old', pid=9, status='timeout', pid_start=checkpoint)
    monkeypatch.setattr(graph, 'load_job', lambda *args: job)
    monkeypatch.setattr(controller.jobs, 'status', lambda _: job)
    monkeypatch.setattr(jobs, '_process_identity', lambda _: current)
    monkeypatch.setattr(jobs.os, 'killpg', lambda *args: pytest.fail('unverified signal'))
    result = controller.node_await_job({'job': job})
    assert result['stage'] == 'failed' and result['job']['cancel_confirmed'] is False
    events = store.events_path.read_text()
    assert 'job_cancel_identity_unverified' in events and 'job_cancelled' not in events


def test_confirmed_timeout_allows_repair(tmp_path, monkeypatch):
    store = TaskStore(tmp_path).create()
    controller = graph.TaskController(store, None, {})
    identity = dict(session=9, group=9, start=3)
    job = dict(job_id='old', pid=9, pid_start=identity, status='timeout')
    monkeypatch.setattr(graph, 'load_job', lambda *args: job)
    monkeypatch.setattr(controller.jobs, 'status', lambda _: job)
    monkeypatch.setattr(jobs, '_process_identity', lambda _: identity)
    monkeypatch.setattr(jobs.os, 'waitpid', lambda *args: (0, 0))
    def signal_group(pid, sig):
        if sig == 0:
            raise ProcessLookupError
        assert sig == jobs.signal.SIGTERM
    monkeypatch.setattr(jobs.os, 'killpg', signal_group)
    result = controller.node_await_job({'job': job})
    assert result['job']['cancel_confirmed'] and result['stage'] == 'prepare_cards'
    assert 'job_cancelled' in store.events_path.read_text()


@pytest.mark.parametrize(('gates', 'snapshot'), [(True, True), (False, False)])
def test_editing_process_and_run_cards_requires_new_export(tmp_path, monkeypatch, gates, snapshot):
    store, task, run = pending(tmp_path, monkeypatch, gates)
    state = store.load_state()
    controller = graph.TaskController(store, None, runner.load_task_file(task))
    if snapshot:
        state['cards_snapshot'] = controller._snapshot_cards(state, 1)
    state.update(controller.node_launch(state))
    state['card_approval'] = state['card_review']['token']
    run.write_text(run.read_text().replace('30 = ptj', '40 = ptj'))
    process = Path(state['cards']['process_card'])
    process.write_text(process.read_text().replace('p p > z', 'g g > z'))
    monkeypatch.setattr(controller.jobs, 'start', lambda **kw: pytest.fail('launched stale matrix elements'))
    result = controller.node_launch(state)
    assert result['stage'] == 'prepare_cards' and result['card_approval'] is None
    assert 'Re-export' in result['message']


@pytest.mark.parametrize('change', ['none', 'replace', 'missing digest', 'missing record'])
def test_shower_only_receives_checker_four_input(tmp_path, monkeypatch, change):
    store = TaskStore(tmp_path).create()
    event = tmp_path / 'events.lhe'
    event.write_text(sample_text())
    state = {'task_id': 't', 'job': {'expected_outputs': [str(event)], 'cwd': str(tmp_path)},
             'request': {'simulation': {'stage': 'particle', 'generation': {'nevents': 2}}}}
    sample = checks.run_sample_check(store, state, 1)
    assert sample['status'] == 'succeeded'
    state['checks'] = {'sample': sample}
    if change == 'replace':
        event.write_text(sample_text().replace('1.5 20', '2.5 20'))
    elif change == 'missing digest':
        path = Path(sample['path'])
        record = json.loads(path.read_text())
        del record['bindings']['event_file_sha256']
        path.write_text(json.dumps(record))
        sample['sha256'] = sha256_file(path)
    elif change == 'missing record':
        state['checks'].clear()
    calls = []
    def run(case_id, commands, lhe, destination, events, seed):
        calls.append(sha256_file(lhe))
        return {}
    monkeypatch.setattr(graph.shower, 'run', run)
    result = graph.TaskController(store, None, {}).node_shower(state)
    if change == 'none':
        assert result['stage'] == 'analyze_deliver' and calls == [sample['bindings']['event_file_sha256']]
    else:
        assert result['stage'] == 'failed' and not calls


def test_particle_reweight_points_reach_custom_analysis(tmp_path, monkeypatch):
    store = TaskStore(tmp_path).create()
    event = tmp_path / 'events.lhe'
    event.touch()
    (tmp_path / 'events.hepmc.gz').touch()
    points = [dict(weight_id='cHW1', coefficients={'cHW': 1})]
    state = {'task_id': 't', 'request': {'simulation': {'stage': 'particle', 'reweighting': points}},
             'shower': {'directory': str(tmp_path)}, 'job': {'expected_outputs': [str(event)]}}
    controller = graph.TaskController(store, None, {'particle_spectrum': {'edges': [0, 1]}})
    class Dispatched(Exception):
        pass
    def custom(state, stage, prompt):
        assert 'cHW1' in prompt
        raise Dispatched
    monkeypatch.setattr(controller, '_run_agent_stage', custom)
    monkeypatch.setattr(controller, '_particle_spectrum', lambda *args: pytest.fail('nominal-only renderer'))
    with pytest.raises(Dispatched):
        controller.node_analyze_deliver(state)


@pytest.mark.parametrize('name', ['m_T', 'mT', 'transverse mass', 'log10(invariant mass)', 'ln(m_ll)',
                                  'sqrt(mass)', 'ratio of dilepton masses', 'delta invariant mass',
                                  'invariant mass / GeV', 'm(ln)', 'MET'])
def test_transverse_or_transformed_mass_uses_custom_analysis(name):
    assert not analysis.standard_plot({'observable': name, 'pair_pdg_ids': [11, -11]})


@pytest.mark.parametrize('name', ['m_ll', 'm_ee', 'm_mumu', 'm(e+e-)', 'm(pair)', 'invariant mass',
                                  'mtautau', 'Dressed pair invariant mass'])
def test_plain_pair_masses_keep_the_template(name):
    assert analysis.standard_plot({'observable': name, 'pair_pdg_ids': [11, -11]})


@pytest.mark.parametrize('process', ['h > b b~', {'initial_state': ['h'], 'final_state': ['b', 'b~']}])
def test_standalone_decay_delivery_reports_widths(tmp_path, process):
    store = TaskStore(tmp_path).create()
    event = tmp_path / 'events.lhe'
    event.write_text('''<LesHouchesEvents version="3.0"><init>
25 0 125 0 0 0 0 0 3 1
0.0024 0.00001 1 1
</init><event>
3 1 1 125 0.007 0.118
25 -1 0 0 0 0 0 0 0 125 125 0 9
5 1 1 1 501 0 0 0 62.5 62.5 0 0 9
-5 1 1 1 0 501 0 0 -62.5 62.5 0 0 9
</event></LesHouchesEvents>''')
    state = {'task_id': 't', 'job': {'expected_outputs': [str(event)]},
             'request': {'simulation': {'process': process}, 'analysis': {
                 'pair_pdg_ids': [5, -5], 'observable': 'm_bb', 'range_GeV': [0, 200]}}}
    delivery = graph.TaskController(store, None, {}).node_analyze_deliver(state)['delivery']
    table = json.loads(Path(delivery['table']).read_text())
    rate, = table['init_reported_partial_width_GeV']
    row, = delivery['init_processes']
    assert row['partial_width_GeV'] == rate == 0.0024 and row['error_GeV'] == 0.00001
    summary = Path(delivery['summary']).read_text()
    assert 'Integrated partial width' in summary and 'GeV (generator integration error)' in summary
    assert 'pb' not in summary and 'cross_section_pb' not in json.dumps(table)


@pytest.mark.parametrize('unattended', [False, True])
def test_batch_review_policy_and_pause(tmp_path, monkeypatch, capsys, unattended):
    script = load_script('run_task_script', 'scripts/run_task.py')
    request = tmp_path / 'request.txt'
    request.write_text('produce events')
    task = tmp_path / 'task.json'
    def create(text, runtime):
        assert text == 'produce events' and runtime['require_card_review'] is (not unattended)
        return task
    monkeypatch.setattr(script, 'create_task', create)
    monkeypatch.setattr(script, 'save_outputs', lambda *args: None)
    monkeypatch.setattr(script, 'run_task', lambda _: dict(exit_code=0 if unattended else 5,
                        card_review={'path': 'cards.md', 'topic': 'cards_v1'}))
    monkeypatch.setattr(sys, 'argv', ['run_task', '--request-file', str(request)] + (['--no-card-review'] if unattended else []))
    assert script.main() == (0 if unattended else 5)
    if not unattended:
        output = capsys.readouterr().out
        assert 'cards.md' in output and '/run' in output and '--resume ' + str(task) in output
