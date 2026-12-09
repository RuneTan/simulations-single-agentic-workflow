import pyhepmc
import pytest

from nsbi_agent.workflow import shower
from nsbi_agent.optional.particle_analysis import histogram
from nsbi_agent.models.catalog import load_catalog, reference_sm_inputs
from nsbi_agent.models.catalog import electric_charges


def test_ordered_tune_and_general_event_count():
    lines = shower.settings(['15:mayDecay = on'], 111, 7)
    assert lines[:2] == ['Tune:ee = 7','Tune:pp = 14']
    assert lines.index('TimeShower:alphaSvalue = 0.127') < lines.index('15:mayDecay = on')
    assert 'Main:numberOfEvents = 7' in lines
    with pytest.raises(ValueError):
        shower.validate_options(['15:mayDecay = on\nRandom:seed = 2'],111)


def test_weighted_flows_and_upper_edge(tmp_path):
    path = tmp_path/'events.hepmc'
    record = pyhepmc.GenRunInfo()
    record.weight_names = ['nominal']
    with pyhepmc.open(str(path),'w') as stream:
        for i,weight in enumerate([1.,-2.,3.,4.]):
            ev = pyhepmc.GenEvent(record)
            ev.event_number = i
            ev.weights = [weight]
            vertex = pyhepmc.GenVertex()
            vertex.add_particle_in(pyhepmc.GenParticle((0,0,10,10),22,4))
            vertex.add_particle_out(pyhepmc.GenParticle((0,0,10,10),22,1))
            ev.add_vertex(vertex)
            stream.write(ev)
    table = histogram(path,'test',[0.,1.],lambda ev:([-1.,0.,1.,None][ev.event_number],
                                                       {'seen':True}),counters=['seen'])
    assert table['counts']==[1] and table['sumw']==[-2.] and table['sumw2']==[4.]
    assert (table['underflow'],table['overflow'])==(1.,3.)
    assert (table['total_events'],table['selected_events'],table['cutflow'])==(4,3,{'seen':4})


def test_imported_model_defaults_and_exact_charge():
    model,_ = load_catalog('sm','2.9.27','builtin')
    assert reference_sm_inputs(model,'default')['MC']==0
    assert reference_sm_inputs(model,'full')['MC']>0
    charges=electric_charges("u=Particle(name='u',antiname='u~',charge=2/3)")
    assert charges['u']*3==2 and charges['u~']==-charges['u']


def test_heavy_flavour_excludes_spin_digit_and_quarkonia():
    from nsbi_agent.optional.particle_analysis import has_open_heavy_flavour
    assert has_open_heavy_flavour(515, 5)
    assert has_open_heavy_flavour(-541, 4)
    assert not has_open_heavy_flavour(225, 5)
    assert not has_open_heavy_flavour(100553, 5)


def test_hard_copy_chain_must_preserve_particle_identity():
    from types import SimpleNamespace
    from nsbi_agent.optional.particle_analysis import ParticleEvent
    def particle(i, pid, status, parents=()):
        p = SimpleNamespace(id=i, pid=pid, status=status, parents=parents, children=[])
        for parent in parents:
            parent.children.append(p)
        return p
    hard = particle(1, 23, 22)
    last = particle(2, 23, 2, [hard])
    other = particle(3, 25, 22)
    secondary = particle(4, 23, 2, [other])
    event = object.__new__(ParticleEvent)
    event.particles = [hard, last, other, secondary]
    assert event.last_copies(23) == [last, secondary]
    assert event.last_copies(23, hard=True) == [last]
    assert list(event.ancestors(last)) == [hard]


def test_dressed_pair_ranking_uses_shared_ancestor_identity_and_signed_species():
    from types import SimpleNamespace
    from nsbi_agent.optional.particle_analysis import ParticleEvent, pdg_id
    assert tuple(map(pdg_id, ('H', 'Higgs0', 'H0'))) == (25,25,25)
    assert (pdg_id('mu+'), pdg_id('t~')) == (-13, -6)
    def particle(barcode, species, *parents):
        return SimpleNamespace(id=barcode, pid=species, parents=parents, status=2)
    first_parent = particle(1, 23)
    second_parent = particle(2, 23)
    emitted = particle(3, 22, first_parent)
    objects = [(particle(6, -11, emitted), 23), (particle(5, 11, first_parent), 14),
               (particle(4, 11, second_parent), 50)]
    ev = object.__new__(ParticleEvent)
    ev.dressed = lambda: [(p,SimpleNamespace(pt=lambda pt=pt: pt)) for p,pt in objects]
    assert [(a.id,b.id) for (a,_),(b,_) in ev.dressed_pairs(-11,11,common_from=23)] == [(6,5)]
    assert [(a.id,b.id) for (a,_),(b,_) in ev.dressed_pairs(-11,11,first_from=23)] == [(6,4),(6,5)]


def test_decay_tree_radiation_copies_and_secondary_branches():
    from types import SimpleNamespace
    from nsbi_agent.optional.decay_objects import (
        decay_products, direct_parents, stable_descendants, visible_decay_vector, weak_decay_products,
    )
    def particle(n, pid, status, *parents):
        p = SimpleNamespace(id=n, pid=pid, status=status, parents=parents, children=[])
        for parent in parents:
            parent.children.append(p)
        return p
    parent = particle(1, 15, 2)
    intermediate = particle(2, -24, 2, parent)
    lepton = particle(3, 11, 2, intermediate)
    observed = particle(4, 11, 1, lepton)
    photon = particle(5, 22, 1, lepton)
    neutrino = particle(6, -12, 1, intermediate)
    parents = direct_parents(observed)
    products = decay_products(parent, intermediate_abs_ids=[24])
    weak = weak_decay_products(parent)
    stable = stable_descendants(parent)
    assert isinstance(parents, list) and parents == [intermediate]
    assert isinstance(products, list) and {p.id for p in products} == {lepton.id, neutrino.id}
    assert isinstance(weak, list) and {p.id for p in weak} == {lepton.id, neutrino.id}
    assert isinstance(stable, list) and {p.id for p in stable} == {observed.id, photon.id, neutrino.id}
    assert visible_decay_vector(SimpleNamespace(vector=lambda p: p.id),parent) == observed.id + photon.id


def test_particle_spectrum_sanity_rechecks_zero_selection_once(tmp_path, monkeypatch):
    import json
    import subprocess
    from types import SimpleNamespace
    from nsbi_agent.workflow.graph import TaskController
    from nsbi_agent.workflow.state import TaskStore

    store = TaskStore(tmp_path / 'ws').create()
    controller = TaskController(store, None, {'runtime': {'gates_enabled': True}})
    directory = store.workspace / 'analysis'
    directory.mkdir(parents=True)
    config_path = directory / 'analysis_config.json'
    config = {'event_file': 'events.hepmc.gz', 'hard_event_file': 'events.lhe.gz',
              'spectrum': {'edges': [0, 100], 'units': 'GeV', 'counters': ['sig']}}
    config_path.write_text(json.dumps(config))
    selector = directory / 'selector.py'
    selector.write_text('OBSERVABLE = "x"\nSELECTION = "y"\n')

    prompts = []
    def fake_stage(_state, _name, prompt, **_kwargs):
        prompts.append(prompt)
        return {'artifacts': {'program': str(selector)}}

    calls = {'n': 0}
    def fake_run(*_args, **_kwargs):
        calls['n'] += 1
        selected = 0 if calls['n'] == 1 else 42
        (directory / 'analysis.json').write_text(json.dumps({
            'total_events': 200, 'selected_events': selected, 'cutflow': {'sig': selected},
        }))
        return SimpleNamespace(returncode=0, stderr='')

    monkeypatch.setattr(controller, '_run_agent_stage', fake_stage)
    monkeypatch.setattr(subprocess, 'run', fake_run)
    artifacts, _ = controller._particle_spectrum({}, config, config_path)
    assert calls['n'] == 2
    assert 'Sanity check warning' in prompts[1]
    assert 'direct_parents(p) -> list[Particle]' in prompts[0]
    assert 'weak_decay_products(p) -> list[Particle]' in prompts[0]
    assert artifacts['table'] == str(directory / 'analysis.json')

    # A genuinely zero selection is accepted after the single sanity recheck (no infinite loop).
    calls['n'] = 0
    prompts.clear()
    def always_zero(*_args, **_kwargs):
        calls['n'] += 1
        (directory / 'analysis.json').write_text(json.dumps({
            'total_events': 200, 'selected_events': 0, 'cutflow': {'sig': 0},
        }))
        return SimpleNamespace(returncode=0, stderr='')
    monkeypatch.setattr(subprocess, 'run', always_zero)
    controller._particle_spectrum({}, config, config_path)
    assert calls['n'] == 2

def test_structured_process_cannot_silently_drop_extra_physics():
    from nsbi_agent.checkers.gate2_spec import flat_process_field_error
    from nsbi_agent.workflow.parameters import _input_errors
    flat = {'initial_state': ['e+', 'e-'], 'final_state': ['z'], 'kind': 'scattering'}
    assert flat_process_field_error(flat) is None
    value = {**flat, 'decays': ['z > mu+ mu-']}
    assert 'decays' in flat_process_field_error(value)
    values = {'simulation.stage': 'particle', 'simulation.process': value,
              'production.maxjetflavor': 4, 'production.bwcutoff': 15}
    assert any('full native MadGraph string' in e for e in _input_errors(values))

def test_particle_renderer_preserves_long_labels_and_writes_json(tmp_path, monkeypatch):
    import json
    from matplotlib.figure import Figure
    from nsbi_agent.optional import particle_analysis
    from nsbi_agent.optional import analysis_template as analysis

    observable = 'Dressed invariant mass [GeV] ' + 'with the specified final-state particle selection ' * 5
    selector = tmp_path / 'selector.py'
    selector.write_text(f'OBSERVABLE = {observable!r}\nSELECTION = "visible products"\n')
    config = tmp_path / 'config.json'
    config.write_text(json.dumps(dict(case_id='sample', event_file='event', hard_event_file='hard',
                                      spectrum=dict(edges=[0,1], units='GeV', counters=[]), sample_label='A sample')))
    table = dict(edges=[0,1], sumw=[2.], sumw2=[4.], total_sumw=2., total_events=1, selected_events=1)
    monkeypatch.setattr(particle_analysis, 'histogram', lambda *args, **kwargs: table.copy())
    monkeypatch.setattr(analysis, 'read_init', lambda path: [{'cross_section_pb': 1.}])
    save = Figure.savefig

    def inspect(figure, *args, **kwargs):
        figure.canvas.draw()
        label = figure.axes[0].xaxis.label
        assert label.get_text().count('[GeV]') == 1
        assert ' '.join(label.get_text().split()) == ' '.join(observable.split())
        bounds = label.get_window_extent(figure.canvas.get_renderer())
        assert bounds.x0 >= 0 and bounds.x1 <= figure.bbox.x1
        assert bounds.y0 >= 0
        return save(figure, *args, **kwargs)

    monkeypatch.setattr(Figure, 'savefig', inspect)
    particle_analysis.render_selector(config, selector)
    assert json.loads((tmp_path/'analysis.json').read_text())['observable'] == observable
    assert (tmp_path/'plot.png').stat().st_size > 0


def test_particle_jets_exclude_prompt_ew_and_dressed_skips_higgs_photons():
    from types import SimpleNamespace
    import fastjet
    from nsbi_agent.optional.particle_analysis import ParticleEvent

    def mk(i, pid, status, p4, parents=()):
        p = SimpleNamespace(id=i, pid=pid, status=status, momentum=SimpleNamespace(px=p4[0], py=p4[1], pz=p4[2], e=p4[3]), parents=list(parents), children=[])
        for par in parents:
            par.children.append(p)
        return p

    higgs = mk(1, 25, 22, (0, 0, 0, 125))
    h_gamma = mk(2, 22, 1, (50, 0, 0, 50), [higgs])
    fsr_gamma = mk(3, 22, 1, (5, 0.1, 0, 5.001))
    prompt_mu = mk(4, 13, 1, (50, 0, 0, 50))
    hadron_pi = mk(5, 211, 1, (0, 40, 0, 40.0002))

    ev = object.__new__(ParticleEvent)
    ev.particles = [higgs, h_gamma, fsr_gamma, prompt_mu, hadron_pi]
    ev.stable = [h_gamma, fsr_gamma, prompt_mu, hadron_pi]
    ev.prompt = lambda p: p.id in {2, 3, 4}
    ev.vector = lambda p: fastjet.PseudoJet(p.momentum.px, p.momentum.py, p.momentum.pz, p.momentum.e)

    dressed = ev.dressed(radius=0.1)
    assert len(dressed) == 1
    # Direct Higgs photon (50 GeV) is excluded from dressing; only the 5 GeV FSR photon dresses the muon.
    assert abs(dressed[0][1].pt() - 55.0) < 0.2

    jets_clean = ev.jets(0.4, min_pt=20.0)
    assert len(jets_clean) == 1
    assert abs(jets_clean[0][0].pt() - 40.0) < 0.1

    jets_raw = ev.jets(0.4, min_pt=20.0, exclude_prompt_ew=False)
    assert len(jets_raw) == 2


def test_gate4_reports_partonic_shat_and_eft_validity(tmp_path):
    from nsbi_agent.checkers.contracts import SampleRequest
    from nsbi_agent.checkers.gate4_sample import check_sample

    lhe = tmp_path / 'sample.lhe'
    lhe.write_text(
        '<LesHouchesEvents version="3.0">\n'
        '<init>\n'
        '2212 2212 6500 6500 0 0 247000 247000 -4 1\n'
        '1.0 0.01 1.0 1\n'
        '</init>\n'
        '<event>\n'
        '4 1 1.0 100.0 0.007 0.118\n'
        '2 -1 0 0 501 0 0.0 0.0 500.0 500.0 0.0 0.0 1.0\n'
        '-2 -1 0 0 0 501 0.0 0.0 -500.0 500.0 0.0 0.0 -1.0\n'
        '11 1 1 2 0 0 300.0 0.0 400.0 500.0 0.0 0.0 1.0\n'
        '-11 1 1 2 0 0 -300.0 0.0 -400.0 500.0 0.0 0.0 -1.0\n'
        '</event>\n'
        '<event>\n'
        '4 1 3.0 100.0 0.007 0.118\n'
        '2 -1 0 0 501 0 0.0 0.0 1500.0 1500.0 0.0 0.0 1.0\n'
        '-2 -1 0 0 0 501 0.0 0.0 -1500.0 1500.0 0.0 0.0 -1.0\n'
        '11 1 1 2 0 0 900.0 0.0 1200.0 1500.0 0.0 0.0 1.0\n'
        '-11 1 1 2 0 0 -900.0 0.0 -1200.0 1500.0 0.0 0.0 -1.0\n'
        '</event>\n'
        '</LesHouchesEvents>\n',
        encoding='utf-8',
    )
    # Default 1% threshold alerts on 75% |weight| above Lambda in s-channel topology.
    res = check_sample(SampleRequest(event_file=str(lhe), expected_events=2, eft_cutoff_GeV=2000.0))
    assert res.status == 'needs_review'
    assert res.data['partonic_shat_GeV']['min'] == 1000.0
    assert res.data['partonic_shat_GeV']['max'] == 3000.0
    ev = res.data['eft_validity']
    assert ev['effective_scale'] == 'sqrt_shat'
    assert ev['above_cutoff_events'] == 1
    assert ev['above_cutoff_fraction'] == 0.5
    assert ev['above_cutoff_abs_weight_fraction'] == 0.75
    assert ev['alert_triggered'] is True
    # Disabling the threshold keeps monitor-only succeeded status.
    res_mon = check_sample(SampleRequest(
        event_file=str(lhe), expected_events=2, eft_cutoff_GeV=2000.0,
        eft_validity_max_abs_weight_fraction=None,
    ))
    assert res_mon.status == 'succeeded'


def test_gate4_tchannel_eft_validity_uses_sqrt_neg_t(tmp_path):
    from nsbi_agent.checkers.contracts import SampleRequest
    from nsbi_agent.checkers.gate4_sample import check_sample

    # VBF-like event: sqrt(s_hat)=3000 GeV > Lambda=2000 GeV, but forward spectator quarks
    # carry small momentum transfer sqrt(-t) ~ 200 GeV << Lambda -> no false EFT validity alarm.
    lhe = tmp_path / 'vbf.lhe'
    lhe.write_text(
        '<LesHouchesEvents version="3.0">\n'
        '<init>\n'
        '2212 2212 6500 6500 0 0 247000 247000 -4 1\n'
        '1.0 0.01 1.0 1\n'
        '</init>\n'
        '<event>\n'
        '5 1 1.0 100.0 0.007 0.118\n'
        '2 -1 0 0 501 0 0.0 0.0 1500.0 1500.0 0.0 0.0 1.0\n'
        '1 -1 0 0 502 0 0.0 0.0 -1500.0 1500.0 0.0 0.0 -1.0\n'
        '25 1 1 2 0 0 0.0 0.0 0.0 125.0 125.0 0.0 0.0\n'
        '2 1 1 2 501 0 180.0 0.0 1426.15 1437.5 0.0 0.0 1.0\n'
        '1 1 1 2 502 0 -180.0 0.0 -1426.15 1437.5 0.0 0.0 -1.0\n'
        '</event>\n'
        '</LesHouchesEvents>\n',
        encoding='utf-8',
    )
    res = check_sample(SampleRequest(event_file=str(lhe), expected_events=1, eft_cutoff_GeV=2000.0))
    assert res.status == 'succeeded'
    ev = res.data['eft_validity']
    assert ev['effective_scale'] == 'sqrt_neg_t'
    assert ev['above_cutoff_events'] == 1
    assert ev['max_sqrt_neg_t_GeV'] < 300.0
    assert ev['above_cutoff_t_events'] == 0
    assert ev['alert_triggered'] is False


def test_decay_chain_width_guard_and_auto_width_support():
    import pytest
    from nsbi_agent.checkers.contracts import Report
    from nsbi_agent.physics.readers import UnsupportedSyntax, parse_lha
    from nsbi_agent.physics.widths import check_decay_chain_widths, lo_reference_width_GeV

    auto_card = 'Block MASS\n 6 172.5 # MT\nDECAY 6 Auto # WT\n'
    with pytest.raises(UnsupportedSyntax):
        parse_lha(auto_card)
    parsed = parse_lha(auto_card, allow_auto=True)
    assert parsed[('DECAY', (6,))] == 'Auto'

    # Tree-level LO top width matches MG5 sm & SMEFTsim values closely.
    ref_top = lo_reference_width_GeV(6, {'MT': 172.76, 'MW': 80.387, 'Gf': 1.1663787e-5})
    assert abs(ref_top - 1.487) < 0.01

    # Unoverridden WT=1.33 on a top decay chain triggers needs_review.
    rep_bad = Report('test')
    check_decay_chain_widths(
        rep_bad,
        'g g > t t~, (t > b w+, w+ > e+ ve), (t~ > b~ w-, w- > mu- vm~)',
        {'MT': 172.76, 'MW': 80.387, 'Gf': 1.1663787e-5, 'WT': 1.33, 'WW': 2.085},
        user_sm_inputs={},
        width_policy='fixed_ufo_defaults',
    )
    assert any(ex['item'] == 'param_card.decay_chain_width.WT' for ex in rep_bad.reviews['param_card']['examples'])

    # Consistent LO width WT=1.485 or Auto passes without review.
    for wt_val in (1.485, 'Auto'):
        rep_ok = Report('test')
        check_decay_chain_widths(
            rep_ok,
            'g g > t t~, (t > b w+, w+ > e+ ve), (t~ > b~ w-, w- > mu- vm~)',
            {'MT': 172.76, 'MW': 80.387, 'Gf': 1.1663787e-5, 'WT': wt_val, 'WW': 2.085},
            user_sm_inputs={'WT': wt_val},
            width_policy='explicit_overrides' if wt_val != 'Auto' else 'auto',
        )
        assert not rep_ok.reviews

    # Outdated MG5 sm WH=6.382e-3 on h > ta+ ta- triggers review, while WH=0.00407 passes.
    rep_h_bad = Report('test')
    check_decay_chain_widths(
        rep_h_bad,
        'p p > h j j, h > ta+ ta-',
        {'MH': 125.0, 'Gf': 1.16639e-5, 'WH': 6.382339e-3},
        user_sm_inputs={},
        width_policy=None,
    )
    assert any(ex['item'] == 'param_card.decay_chain_width.WH' for ex in rep_h_bad.reviews['param_card']['examples'])
    rep_h_ok = Report('test')
    check_decay_chain_widths(
        rep_h_ok,
        'p p > h j j, h > ta+ ta-',
        {'MH': 125.0, 'Gf': 1.16639e-5, 'WH': 0.00407},
        user_sm_inputs={'WH': 0.00407},
        width_policy=None,
    )
    assert not rep_h_ok.reviews


