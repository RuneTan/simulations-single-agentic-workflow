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
    quark_qed_gamma = mk(6, 22, 1, (0, 8, 0, 8.0))

    ev = object.__new__(ParticleEvent)
    ev.particles = [higgs, h_gamma, fsr_gamma, prompt_mu, hadron_pi, quark_qed_gamma]
    ev.stable = [h_gamma, fsr_gamma, prompt_mu, hadron_pi, quark_qed_gamma]
    ev.prompt = lambda p: p.id in {2, 3, 4, 6}
    ev.vector = lambda p: fastjet.PseudoJet(p.momentum.px, p.momentum.py, p.momentum.pz, p.momentum.e)

    dressed = ev.dressed(radius=0.1)
    assert len(dressed) == 1
    # Direct Higgs photon (50 GeV) is excluded from dressing; only the 5 GeV FSR photon dresses the muon.
    assert abs(dressed[0][1].pt() - 55.0) < 0.2
    assert ev.dressed_ew_ids(radius=0.1) == frozenset({3, 4})

    # Genuine AntiKt4TruthDressedWZJets: quark QED bremsstrahlung photon (8 GeV) stays in the hadron jet (48 GeV),
    # while explicit signal-photon overlap exclusion removes h_gamma.
    jets_clean = ev.jets(0.4, min_pt=20.0, exclude={h_gamma.id})
    assert len(jets_clean) == 1
    assert abs(jets_clean[0][0].pt() - 48.0) < 0.1

    # Ghost B-hadron tagging enforces default ghost_min_pt = 5.0 GeV.
    soft_b = mk(7, 511, 2, (0, 3.0, 0, 6.0))
    hard_b = mk(8, 521, 2, (0, 8.0, 0, 9.5))
    assert ev.jets(0.4, ghosts=[soft_b], min_pt=20.0, exclude={h_gamma.id})[0][1] == set()
    assert ev.jets(0.4, ghosts=[hard_b], min_pt=20.0, exclude={h_gamma.id})[0][1] == {8}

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


def test_gate4_tchannel_eft_validity_uses_model_agnostic_sqrt_shat(tmp_path):
    from nsbi_agent.checkers.contracts import SampleRequest
    from nsbi_agent.checkers.gate4_sample import check_sample

    # Model-agnostic Gate 4 reports partonic sqrt(s_hat) > Lambda honestly without hidden A/B/C auto-switching;
    # for VBF/t-channel spectator jets, it surfaces a review diagnostic noting spectator-jet inflation.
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
    assert res.status == 'needs_review'
    ev = res.data['eft_validity']
    assert ev['effective_scale'] == 'sqrt_shat'
    assert ev['above_cutoff_events'] == 1
    assert ev['above_cutoff_abs_weight_fraction'] == 1.0
    assert ev['alert_triggered'] is True
    assert 'max_sqrt_neg_t_GeV' not in ev and 'max_core_mass_GeV' not in ev
    assert 'spectator' in ev['note'].lower()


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


def test_signed_average_weight_normalization_and_exact_cancellation(tmp_path):
    import json
    from nsbi_agent.optional import particle_analysis

    lhe = tmp_path / 'signed.lhe'
    lhe.write_text(
        '<LesHouchesEvents version="3.0">\n'
        '<init>\n'
        '2212 2212 6500 6500 0 0 247000 247000 -4 1\n'
        '-0.000165 0.00001 1.0 1\n'
        '</init>\n'
        '</LesHouchesEvents>\n',
        encoding='utf-8',
    )
    hepmc = tmp_path / 'signed.hepmc'
    run_info = pyhepmc.GenRunInfo()
    run_info.weight_names = ['nominal']
    with pyhepmc.open(str(hepmc), 'w') as stream:
        for i, (val, wgt) in enumerate([(-0.5, +0.002), (+0.5, -0.002)]):
            ev = pyhepmc.GenEvent(run_info)
            ev.event_number = i
            ev.weights = [wgt]
            vtx = pyhepmc.GenVertex()
            vtx.add_particle_in(pyhepmc.GenParticle((0, 0, 10, 10), 22, 4))
            vtx.add_particle_out(pyhepmc.GenParticle((val, 0, 10, 10), 22, 1))
            ev.add_vertex(vtx)
            stream.write(ev)
    selector = tmp_path / 'sel.py'
    selector.write_text(
        'OBSERVABLE = "cos2phi"\n'
        'SELECTION = "all"\n'
        'def select(ev):\n'
        '    return ev.stable[0].momentum.px, {}\n',
        encoding='utf-8',
    )
    cfg = tmp_path / 'analysis_config.json'
    cfg.write_text(json.dumps({
        'case_id': 'interference_test',
        'event_file': str(hepmc),
        'hard_event_file': str(lhe),
        'sample_label': 'signed sample',
        'spectrum': {'edges': [-1.0, 0.0, 1.0], 'units': '', 'counters': []},
    }), encoding='utf-8')
    particle_analysis.render_selector(cfg, selector)
    out = json.loads((tmp_path / 'analysis.json').read_text(encoding='utf-8'))
    # Exact total_sumw == 0 under IDWTUP = -4 normalizes cleanly by 1 / total_events (N=2) without blowing up or flipping sign!
    assert out['total_sumw'] == pytest.approx(0.0)
    assert out['cross_section_per_bin_pb'] == pytest.approx([0.001, -0.001])
    assert out['bin_uncertainty_pb'] == pytest.approx([0.001, 0.001])


def test_general_pythia_physics_commands_and_forbidden_controls():
    from nsbi_agent.checkers.gate2_spec import validate_shower_options

    allowed = [
        'SpaceShower:dipoleRecoil = on',
        'SpaceShower:pTmaxMatch = 2',
        'TimeShower:QEDshowerByL = on',
        'TauDecays:mode = 2',
        '25:onMode = off',
        '25:onIfMatch = 22 22',
        '15:mayDecay = on',
    ]
    validate_shower_options(allowed, 12345)
    for forbidden in (
        'Random:seed = 99',
        'HEPMCoutput:file = hijacked.hepmc',
        'Beams:LHEF = other.lhe',
        'Main:numberOfEvents = 5',
        'LHEFInputs:nSubruns = 2',
        'Check:epTolErr = 1e-2',
        'Check:event = off',
        'JetMatching:qCut = 30.0',
        'JetMatching:merge = on',
        'JetMatching:madgraphFile = /tmp/x',
        'Merging:doKTMerging = on',
        'SpaceShower:dipoleRecoil = 1',
        '0:onMode = off',
        '25:onIfMatch = 0',
        '25:onMode = 99',
    ):
        with pytest.raises(ValueError):
            validate_shower_options([forbidden], 12345)


def test_gate4_mixed_topology_does_not_mask_high_weight_shat_events(tmp_path):
    from nsbi_agent.checkers.contracts import SampleRequest
    from nsbi_agent.checkers.gate4_sample import check_sample

    # Mixed sample: two low-weight VBF-like spectator events + one high-weight hard s-channel event
    # above Lambda=2000 GeV must never be masked by whole-sample topology voting.
    mixed = tmp_path / 'mixed.lhe'
    mixed.write_text(
        '<LesHouchesEvents version="3.0">\n'
        '<init>\n'
        '2212 2212 6500 6500 0 0 247000 247000 -4 1\n'
        '1.0 0.01 1.0 1\n'
        '</init>\n'
        '<event>\n'
        '5 1 1.0 100.0 0.007 0.118\n'
        '2 -1 0 0 501 0 0.0 0.0 400.0 400.0 0.0 0.0 1.0\n'
        '1 -1 0 0 502 0 0.0 0.0 -400.0 400.0 0.0 0.0 -1.0\n'
        '25 1 1 2 0 0 0.0 0.0 0.0 125.0 125.0 0.0 0.0\n'
        '2 1 1 2 501 0 50.0 0.0 333.7 337.5 0.0 0.0 1.0\n'
        '1 1 1 2 502 0 -50.0 0.0 -333.7 337.5 0.0 0.0 -1.0\n'
        '</event>\n'
        '<event>\n'
        '5 1 1.0 100.0 0.007 0.118\n'
        '2 -1 0 0 501 0 0.0 0.0 400.0 400.0 0.0 0.0 1.0\n'
        '1 -1 0 0 502 0 0.0 0.0 -400.0 400.0 0.0 0.0 -1.0\n'
        '25 1 1 2 0 0 0.0 0.0 0.0 125.0 125.0 0.0 0.0\n'
        '2 1 1 2 501 0 50.0 0.0 333.7 337.5 0.0 0.0 1.0\n'
        '1 1 1 2 502 0 -50.0 0.0 -333.7 337.5 0.0 0.0 -1.0\n'
        '</event>\n'
        '<event>\n'
        '5 1 18.0 200.0 0.007 0.118\n'
        '2 -1 0 0 501 0 0.0 0.0 1450.0 1450.0 0.0 0.0 1.0\n'
        '-1 -1 0 0 0 502 0 0 -1450.0 1450.0 0.0 0.0 -1.0\n'
        '24 1 1 2 0 0 400.0 0.0 1340.0 1400.8 80.4 0.0 0.0\n'
        '23 1 1 2 0 0 -440.0 0.0 -1330.0 1403.8 91.2 0.0 0.0\n'
        '21 1 1 2 501 502 40.0 0.0 -10.0 41.23 0.0 0.0 1.0\n'
        '</event>\n'
        '</LesHouchesEvents>\n',
        encoding='utf-8',
    )
    res = check_sample(SampleRequest(event_file=str(mixed), expected_events=3, eft_cutoff_GeV=2000.0))
    assert res.status == 'needs_review'
    ev = res.data['eft_validity']
    assert ev['effective_scale'] == 'sqrt_shat'
    assert ev['above_cutoff_events'] == 1
    assert ev['above_cutoff_abs_weight_fraction'] == pytest.approx(0.9)
    assert ev['alert_triggered'] is True


def test_gate3_collinear_beam_mass_review_and_sequential_forced_decay_metadata(tmp_path):
    from nsbi_agent.checkers.contracts import CardValidationRequest, IntentRequest
    from nsbi_agent.checkers.gate2_spec import validate_spec
    from nsbi_agent.checkers.gate3_cards import validate_cards
    from nsbi_agent.physics.widths import analyze_forced_shower_decays
    from nsbi_agent.workflow.card_preparation import prepare_confirmed

    # 1. Sequential Pythia forced-decay analysis (no hand-coded EFT decay scaling ratios)
    assert analyze_forced_shower_decays(['23:onMode = on']) is None
    assert analyze_forced_shower_decays(['23:onMode = 1']) is None
    assert analyze_forced_shower_decays(['25:onMode = off', '25:onMode = on']) is None
    assert analyze_forced_shower_decays(['15:mayDecay = on', 'SpaceShower:dipoleRecoil = on']) is None

    hyy = analyze_forced_shower_decays(['25:onMode = off', '25:onIfMatch = 22 22'])
    assert hyy['cross_section_kind'] == 'conditional_on_forced_shower_decay'
    assert hyy['forced_parent_pdgs'] == [25]
    assert hyy['forced_decay_modes']['25']['selectors'] == ['onIfMatch 22 22']
    assert hyy['ambiguous_parents'] == []
    assert 'warsaw_partial_width_scalings' not in hyy
    assert 'parent-multiplicity' in hyy['conditional_decay_notice']

    # Subsequent onMode=off clears earlier onIfMatch entries
    overridden = analyze_forced_shower_decays(
        ['25:onMode = off', '25:onIfMatch = 22 22', '25:onMode = off', '25:onIfMatch = 5 -5']
    )
    assert overridden['forced_decay_modes']['25']['selectors'] == ['onIfMatch 5 -5']

    # Trailing onMode=off with no re-enabled channel is flagged ambiguous / all_channels_off
    all_off = analyze_forced_shower_decays(['25:onMode = off', '25:onIfMatch = 22 22', '25:onMode = off'])
    assert all_off['forced_decay_modes']['25']['status'] == 'all_channels_off'
    assert all_off['forced_decay_modes']['25']['selectors'] == []
    assert all_off['ambiguous_parents'] == [25]

    # Direct table mutation via oneChannel is flagged modified_table / ambiguous
    mod = analyze_forced_shower_decays(['25:oneChannel = 1 1 0 22 22'])
    assert mod['forced_decay_modes']['25']['status'] == 'modified_table'
    assert mod['ambiguous_parents'] == [25]

    # 2. Gate 3 flags massive incoming u/s quarks under restriction="full" + particle stage, and clears when zeroed
    base_req = {
        'simulation': {
            'model': {'collection': 'official', 'model_id': 'SMEFTsim_U35_MwScheme_UFO',
                      'version': '3.0.2', 'restriction': 'full'},
            'process': ['u s > d c h QCD=0 NP<=1 NP^2<=2 NPprop=0 SMHLOOP=0',
                        's u > d c h QCD=0 NP<=1 NP^2<=2 NPprop=0 SMHLOOP=0'],
            'eft': {'prediction': 'sm_plus_linear_and_dim6_squared', 'coefficients': {'cHWtil': 1.0},
                    'cutoff_GeV': 2000.0, 'coefficient_policy': 'zero_then_set',
                    'width_policy': 'fixed_ufo_defaults', 'propagator_corrections': 'excluded',
                    'sm_higgs_loop_vertices': 'excluded'},
            'stage': 'particle',
            'generation': {'beam_types': [1, 1], 'beam_energies_GeV': [6500, 6500], 'nevents': 10, 'seed': 11,
                           'pdf': {'label': 'nn23lo1', 'set_id': 247000}, 'cuts': []},
        },
        'production': {'qcd_order': 0, 'qed_order': None, 'dynamical_scale_choice': 3,
                       'renormalization_scale_GeV': None, 'factorization_scale_GeV': None, 'maxjetflavor': 5},
    }
    sha_bad = validate_spec(IntentRequest.model_validate(base_req)).data['intent_sha256']
    art_bad = prepare_confirmed(base_req, tmp_path / 'cpv_massive')['artifacts']
    res_bad = validate_cards(CardValidationRequest(request=base_req, artifacts=art_bad, expected_intent_sha256=sha_bad))
    assert res_bad.status == 'needs_review'
    assert any(ex['item'] == 'param_card.collinear_beam_parton_mass'
               for g in res_bad.data['review_items'] for ex in g['examples'])

    fixed_req = {
        **base_req,
        'simulation': {
            **base_req['simulation'],
            'sm_inputs': {'MU': 0.0, 'MS': 0.0, 'ymup': 0.0, 'yms': 0.0},
        },
    }
    sha_ok = validate_spec(IntentRequest.model_validate(fixed_req)).data['intent_sha256']
    art_ok = prepare_confirmed(fixed_req, tmp_path / 'cpv_massless_beams')['artifacts']
    res_ok = validate_cards(CardValidationRequest(request=fixed_req, artifacts=art_ok, expected_intent_sha256=sha_ok))
    assert res_ok.status == 'succeeded', (res_ok.errors, res_ok.data['review_items'])


def test_prescaled_merging_weight_never_double_divides_and_idwtup4_positive_uses_average(tmp_path):
    import json
    from nsbi_agent.optional import particle_analysis

    lhe = tmp_path / 'pos.lhe'
    lhe.write_text(
        '<LesHouchesEvents version="3.0">\n'
        '<init>\n'
        '2212 2212 6500 6500 0 0 247000 247000 -4 1\n'
        '10.0 0.01 1.0 1\n'
        '</init>\n'
        '</LesHouchesEvents>\n',
        encoding='utf-8',
    )
    selector = tmp_path / 'sel.py'
    selector.write_text(
        'OBSERVABLE = "x"\nSELECTION = "all"\n'
        'def select(ev):\n    return ev.stable[0].momentum.px, {}\n',
        encoding='utf-8',
    )

    def make_hepmc(path, weight_names, rows):
        run_info = pyhepmc.GenRunInfo()
        run_info.weight_names = weight_names
        with pyhepmc.open(str(path), 'w') as stream:
            for i, (x, ws) in enumerate(rows):
                ev = pyhepmc.GenEvent(run_info)
                ev.event_number = i
                ev.weights = ws
                vtx = pyhepmc.GenVertex()
                vtx.add_particle_in(pyhepmc.GenParticle((0, 0, 10, 10), 22, 4))
                vtx.add_particle_out(pyhepmc.GenParticle((x, 0, 10, 10), 22, 1))
                ev.add_vertex(vtx)
                stream.write(ev)

    # 1. Raw Weight with IDWTUP=-4 uses 1/N even on positive weights (exact match to sumw/N, not sigma/sumw).
    raw_hepmc = tmp_path / 'raw.hepmc'
    make_hepmc(raw_hepmc, ['Weight', 'Weight_MERGING=0.000'], [(-0.5, [12.0, 6.0]), (0.5, [12.0, 6.0])])
    cfg = tmp_path / 'cfg_raw.json'
    cfg.write_text(json.dumps({
        'case_id': 'raw_pos', 'event_file': str(raw_hepmc), 'hard_event_file': str(lhe),
        'sample_label': 'raw', 'spectrum': {'edges': [-1.0, 0.0, 1.0], 'units': '', 'counters': []},
    }))
    particle_analysis.render_selector(cfg, selector)
    out_raw = json.loads((tmp_path / 'analysis.json').read_text())
    assert out_raw['weight_kind'] == 'nominal'
    # 12.0 / 2 = 6.0 pb per bin (from 1/N), NOT 10.0 * 12 / 24 = 5.0 pb!
    assert out_raw['cross_section_per_bin_pb'] == pytest.approx([6.0, 6.0])

    # 2. Pre-scaled Weight_MERGING=0.000 ONLY (positive): must NOT divide by N=2 a second time!
    prescaled_pos = tmp_path / 'prescaled_pos.hepmc'
    make_hepmc(prescaled_pos, ['Scale', 'Weight_MERGING=0.000'], [(-0.5, [99.0, 5.0]), (0.5, [99.0, 5.0])])
    cfg2 = tmp_path / 'cfg_ppos.json'
    cfg2.write_text(json.dumps({
        'case_id': 'ppos', 'event_file': str(prescaled_pos), 'hard_event_file': str(lhe),
        'sample_label': 'ppos', 'spectrum': {'edges': [-1.0, 0.0, 1.0], 'units': '', 'counters': []},
    }))
    particle_analysis.render_selector(cfg2, selector)
    out_ppos = json.loads((tmp_path / 'analysis.json').read_text())
    assert out_ppos['weight_kind'] == 'merging_prescaled'
    assert out_ppos['cross_section_per_bin_pb'] == pytest.approx([5.0, 5.0])

    # 3. Pre-scaled Weight_MERGING=0.000 ONLY (signed cancelling): factor=1.0, NOT 1/N!
    prescaled_signed = tmp_path / 'prescaled_signed.hepmc'
    make_hepmc(prescaled_signed, ['Scale', 'Weight_MERGING=0.000'], [(-0.5, [99.0, 2.5]), (0.5, [99.0, -2.5])])
    cfg3 = tmp_path / 'cfg_psig.json'
    cfg3.write_text(json.dumps({
        'case_id': 'psig', 'event_file': str(prescaled_signed), 'hard_event_file': str(lhe),
        'sample_label': 'psig', 'spectrum': {'edges': [-1.0, 0.0, 1.0], 'units': '', 'counters': []},
    }))
    particle_analysis.render_selector(cfg3, selector)
    out_psig = json.loads((tmp_path / 'analysis.json').read_text())
    assert out_psig['weight_kind'] == 'merging_prescaled'
    assert out_psig['cross_section_per_bin_pb'] == pytest.approx([2.5, -2.5])


def test_gate3_tracks_auto_widths_per_coordinate_and_enforces_explicit_overrides(tmp_path):
    from pathlib import Path
    import re
    from nsbi_agent.checkers.contracts import CardValidationRequest, IntentRequest
    from nsbi_agent.checkers.gate2_spec import validate_spec
    from nsbi_agent.checkers.gate3_cards import validate_cards
    from nsbi_agent.workflow.card_preparation import prepare_confirmed

    req = {
        'simulation': {
            'model': {'collection': 'builtin', 'model_id': 'sm', 'restriction': 'no_b_mass'},
            'process': 'g g > t t~, (t > b w+, w+ > e+ ve), (t~ > b~ w-, w- > mu- vm~)',
            'sm_inputs': {'WT': 1.485},
            'eft': {'contribution': 'sm', 'coefficients': {}, 'coefficient_policy': 'zero_then_set',
                    'width_policy': 'auto'},
            'stage': 'parton',
            'generation': {'beam_types': [1, 1], 'beam_energies_GeV': [6500, 6500], 'nevents': 10, 'seed': 19,
                           'pdf': {'label': 'nn23lo1', 'set_id': 247000}, 'cuts': []},
        },
        'production': {'qcd_order': 2, 'qed_order': 0, 'maxjetflavor': 5},
    }
    sha = validate_spec(IntentRequest.model_validate(req)).data['intent_sha256']
    artifacts = prepare_confirmed(req, tmp_path / 'auto_mixed')['artifacts']
    param_path = Path(artifacts['param_card'])
    orig = param_path.read_text()
    # WT stays 1.485, WW becomes Auto, WZ stays UFO numeric default -> succeeds in configuration phase.
    assert validate_cards(CardValidationRequest(request=req, artifacts=artifacts, expected_intent_sha256=sha)).status == 'succeeded'

    # Corrupting explicit numeric WT under width_policy='auto' must FAIL (not pass as >= 0!).
    param_path.write_text(re.sub(r'(?m)^(\s*DECAY\s+6\s+)\S+', r'\g<1>999.0', orig))
    res_bad_wt = validate_cards(CardValidationRequest(request=req, artifacts=artifacts, expected_intent_sha256=sha))
    assert res_bad_wt.status == 'failed' and any(c.name == 'param_card.WT' and c.status == 'fail' for c in res_bad_wt.checks)

    # Corrupting undecayed WZ to a bogus numeric value under width_policy='auto' must also FAIL.
    param_path.write_text(re.sub(r'(?m)^(\s*DECAY\s+23\s+)\S+', r'\g<1>999.0', orig))
    res_bad_wz = validate_cards(CardValidationRequest(request=req, artifacts=artifacts, expected_intent_sha256=sha))
    assert res_bad_wz.status == 'failed' and any(c.name == 'param_card.WZ' and c.status == 'fail' for c in res_bad_wz.checks)

    # Restore valid frozen card (with WW=Auto), then check run_record phase against banner with evaluated WW.
    param_path.write_text(orig)
    banner = tmp_path / 'banner.txt'
    evaluated_param = re.sub(r'(?m)^(\s*DECAY\s+24\s+)Auto\b', r'\g<1>2.047600e+00', orig)
    assert evaluated_param != orig
    banner.write_text(
        f'<slha>\n{evaluated_param}\n</slha>\n'
        f'<mgruncard>\n{Path(artifacts["run_card"]).read_text()}\n</mgruncard>\n'
        f'<mg5proccard>\n{Path(artifacts["process_card"]).read_text()}\n</mg5proccard>\n'
    )
    res_run = validate_cards(CardValidationRequest(
        request=req, artifacts={**artifacts, 'banner': str(banner)},
        phase='run_record', expected_intent_sha256=sha,
    ))
    assert res_run.status == 'succeeded', (res_run.errors, res_run.data['review_items'])

    # If banner failed to evaluate WW (still 'Auto'), run_record must reject it.
    banner.write_text(re.sub(r'(?m)^(\s*DECAY\s+24\s+)2\.047600e\+00', r'\g<1>Auto', banner.read_text()))
    res_uneval = validate_cards(CardValidationRequest(
        request=req, artifacts={**artifacts, 'banner': str(banner)},
        phase='run_record', expected_intent_sha256=sha,
    ))
    assert res_uneval.status != 'succeeded'


def test_builtin_pdf_identity_vs_external_lhaid_and_offline_dipole_recoil():
    from nsbi_agent.checkers.contracts import IntentRequest, Report
    from nsbi_agent.checkers.gate2_spec import validate_spec
    from nsbi_agent.checkers.gate3_card_rules import check_run
    from nsbi_agent.workflow import compute_bundle
    from nsbi_agent.workflow.parameters import build_review

    # 1. Default built-in PDF carries true MG5 nn23lo1 ID 247000, not CT10nlo 230000.
    rev = build_review(
        {'simulation.process': 'p p > e+ e-', 'simulation.model.collection': 'builtin',
         'simulation.model.model_id': 'sm', 'simulation.model.restriction': 'no_b_mass',
         'production.qcd_order': 0, 'production.qed_order': 2, 'simulation.stage': 'particle'},
        {}, {}, 11,
    )
    assert not rev['errors']
    assert rev['values']['simulation.generation.pdf'] == {'label': 'nn23lo1', 'set_id': 247000}

    # 2. Gate 2 rejects mismatched built-in ID (nn23lo1 + 230000), accepts 247000 or omitted set_id.
    base_sim = {'process': 'p p > e+ e-', 'model': {'collection': 'builtin', 'model_id': 'sm'},
                'generation': {'beam_types': [1, 1], 'beam_energies_GeV': [6500, 6500]}}
    bad = validate_spec(IntentRequest(simulation={**base_sim, 'generation': {**base_sim['generation'],
                        'pdf': {'label': 'nn23lo1', 'set_id': 230000}}}))
    assert bad.status == 'failed' and any(c.name == 'generation.pdf.set_id' and c.status == 'fail' for c in bad.checks)
    for ok_pdf in ({'label': 'nn23lo1', 'set_id': 247000}, {'label': 'nn23lo1'}):
        ok = validate_spec(IntentRequest(simulation={**base_sim, 'generation': {**base_sim['generation'], 'pdf': ok_pdf}}))
        assert ok.status == 'succeeded'

    # 3. Gate 3 ignores unused lhaid for built-in nn23lo1, but enforces lhaid for external lhapdf.
    rep_builtin = Report('run')
    check_run(rep_builtin, {'pdlabel': 'nn23lo1', 'lhaid': 230000},
              {'generation': {'pdf': {'label': 'nn23lo1', 'set_id': 247000}}, 'production': {}})
    assert not rep_builtin.errors
    rep_lhapdf = Report('run')
    check_run(rep_lhapdf, {'pdlabel': 'lhapdf', 'lhaid': 230000},
              {'generation': {'pdf': {'label': 'lhapdf', 'set_id': 303400}}, 'production': {}})
    assert any(c.name == 'run_card.lhaid' and c.status == 'fail' for c in rep_lhapdf.checks)

    # 4. Offline compute bundle metadata preserves SpaceShower:dipoleRecoil = on via shower_commands.
    meta = compute_bundle._metadata({
        'simulation': {
            'stage': 'particle',
            'model': {'collection': 'builtin', 'model_id': 'sm', 'version': '2.9.27'},
            'generation': {'seed': 17, 'nevents': 100},
            'shower': {'dipole_recoil': True, 'decays': ['25:onMode = off', '25:onIfMatch = 22 22'], 'seed': 99},
        }
    })
    assert meta['shower']['decays'] == ['SpaceShower:dipoleRecoil = on', '25:onMode = off', '25:onIfMatch = 22 22']


def test_gate3_reviews_unspecified_decay_eft_instead_of_forcing_np0():
    from nsbi_agent.checkers.contracts import Report
    from nsbi_agent.checkers.gate3_card_rules import check_decay_process

    req_proc = 'u u~ > z h, z > e+ e-'
    card_proc = ['u u~ > z h NP<=1 NPprop=0 SMHLOOP=0, z > e+ e- NP=0 NPprop=0 SMHLOOP=0']
    prepared = {
        'model': {'collection': 'official'},
        'baseline': {'contribution': None, 'prediction': 'sm_plus_linear_and_dim6_squared'},
        'original_request': {'simulation': {
            'process': req_proc,
            'eft': {'prediction': 'sm_plus_linear_and_dim6_squared',
                    'propagator_corrections': 'excluded', 'sm_higgs_loop_vertices': 'excluded'},
        }},
    }
    rep = Report('decay')
    check_decay_process(rep, req_proc, card_proc, prepared, {})
    assert not rep.errors
    assert any(ex['item'] == 'process_card.decay.1.order.NP'
               for g in rep.reviews.values() for ex in g['examples'])


def test_pythia_driver_defaults_documented_in_fields_manual_prompts_and_errors():
    from nsbi_agent.workflow import manual, parameters, prompts, shower

    assert 'ATLAS A14' in parameters.FIELDS['simulation.shower.decays']
    assert 'Check:epTolErr = 1e-4' in parameters.FIELDS['simulation.shower.decays']

    manual.index.cache_clear()
    hits = manual.search_manual('pythia tune', 'workflow')['matches']
    assert hits, 'Expected workflow manual hit for pythia tune'
    combined = '\n'.join(h['text'] for h in hits)
    for cmd in shower.TUNE:
        assert cmd in combined
    assert 'Check:epTolErr = 1e-4' in combined

    for text in (
        prompts.stage_plan('Run a particle-level sample.', '/tmp/ws', None, None),
        prompts.stage_parameter_text('Run a particle-level sample.', parameters.FIELDS, []),
    ):
        assert 'ATLAS A14' in text
        assert 'Check:epTolErr = 1e-4' in text

    with pytest.raises(ValueError) as exc_info:
        shower.validate_options(['Tune:pp = 14'], 7)
    msg = str(exc_info.value)
    assert 'not overridable' in msg and 'ATLAS A14' in msg and 'Check:epTolErr = 1e-4' in msg


def test_we3_and_wp6_collinear_beam_unresolved_and_flavour_scheme_notice():
    from nsbi_agent.checkers.contracts import Report
    from nsbi_agent.checkers.gate3_cards import check_collinear_beam_and_flavour_scheme
    from nsbi_agent.workflow import parameters, prompts

    builtin_sm = {'collection': 'builtin', 'model_id': 'sm', 'version': '2.9.27'}
    run_4 = {'lpp1': 1, 'lpp2': 1, 'pdlabel': 'nn23lo1', 'maxjetflavor': 4}

    # 1. Model/parse failure must not silently pass; it must emit an unresolved review item.
    rep_err, data_err = Report('beam'), {}
    check_collinear_beam_and_flavour_scheme(
        rep_err, data_err, 'generate p p > z', run_4, {'MB': 4.7},
        {'collection': 'official', 'model_id': 'nonexistent_ufo', 'version': '0.0.0'}, stage='particle',
    )
    assert any(ex['item'] == 'param_card.collinear_beam_parton_mass'
               for g in rep_err.reviews.values() for ex in g['examples'])
    assert 'collinear_beam_check_unresolved' in data_err

    # 2. Unresolved incoming leg alias must not silently continue; it must emit a review item.
    rep_leg, data_leg = Report('beam'), {}
    check_collinear_beam_and_flavour_scheme(
        rep_leg, data_leg, 'import model sm\ngenerate mystery_parton g > z j\n',
        run_4, {'MB': 4.7}, builtin_sm, stage='particle',
    )
    assert any(ex['item'] == 'param_card.collinear_beam_parton_mass'
               for g in rep_leg.reviews.values() for ex in g['examples'])
    assert data_leg['collinear_beam_unresolved_legs'][0]['leg'] == 'mystery_parton'

    # 3. WP-6: massive-b with proc_card excluding incoming b (p4) records separated fields and avoids full-4FS mislabeling.
    rep_p4, data_p4 = Report('beam'), {}
    check_collinear_beam_and_flavour_scheme(
        rep_p4, data_p4,
        'import model sm\ndefine p4 = g u d s c u~ d~ s~ c~\ngenerate p4 p4 > z b b~\n',
        run_4, {'MB': 4.7}, builtin_sm, stage='particle',
    )
    assert not rep_p4.reviews
    notice_p4 = data_p4['flavour_scheme_notice']
    assert notice_p4['incoming_b_excluded_by_proc_card'] is True
    assert notice_p4['candidate_incoming_quark_pdgs'] == [1, 2, 3, 4]
    assert notice_p4['mb_GeV'] == 4.7
    assert notice_p4['pdf_and_alphas_flavour_scheme'] == '5FS_builtin'
    assert 'not describe this standalone setup as a full 4FS' in notice_p4['summary']

    # 4. WP-6: massive-b with maxjetflavor=4 when incoming b is STILL in proc_card must not claim b-excluded / 4FS.
    rep_5f, data_5f = Report('beam'), {}
    check_collinear_beam_and_flavour_scheme(
        rep_5f, data_5f,
        'import model sm\ndefine p = g u d s c b u~ d~ s~ c~ b~\ngenerate p p > z j\n',
        run_4, {'MB': 4.7}, builtin_sm, stage='particle',
    )
    notice_5f = data_5f['flavour_scheme_notice']
    assert notice_5f['incoming_b_excluded_by_proc_card'] is False
    assert 5 in notice_5f['candidate_incoming_quark_pdgs']
    assert 'NOT a b-excluded massive-b setup' in notice_5f['summary']

    # 5. WE-3 documentation separation: kinetic mass vs Yukawa baseline, and dipole_recoil guidance-only boundary.
    assert 'kinetic masses' in prompts.NATIVE_SETTINGS
    assert 'separately, confirm any unspecified physics-model baseline choices' in prompts.NATIVE_SETTINGS
    assert 'planner/user guidance only, not auto-inferred or blocked by Gate 2/3' in parameters.FIELDS['simulation.shower.dipole_recoil']




