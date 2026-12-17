from pathlib import Path

import pytest

from nsbi_agent.physics.readers import parse_lha, read_run_card
from nsbi_agent.physics.boson_cuts import boson_pt_targets
from nsbi_agent.checkers.gate3_card_rules import check_run, process_records
from nsbi_agent.models.catalog import coefficient_names, load_catalog
from nsbi_agent.physics.decay_chain import external_legs, parse_decay_chain
from nsbi_agent.checkers.gate3_cards import validate_cards
from nsbi_agent.checkers.gate2_spec import validate_shower_options, validate_spec
from nsbi_agent.checkers.contracts import Report
from nsbi_agent.checkers.contracts import CardValidationRequest, IntentRequest
from nsbi_agent.workflow import shower
from nsbi_agent.workflow.card_preparation import prepare_confirmed, process_commands


def generation(cuts):
    return {'beam_types': [1, 1], 'beam_energies_GeV': [6500, 6500], 'nevents': 10, 'seed': 23,
            'pdf': {'label': 'nn23lo1', 'set_id': 247000}, 'cuts': cuts}


def cut(obs, bound, **fields):
    return {'observable': obs, 'minimum': bound, 'unit': 'GeV', **fields}


@pytest.mark.parametrize(('case', 'process', 'model', 'restriction', 'wc', 'cuts'), [
    ('single-top-tchan-5f', 'p p > t j $$ w+ QCD=0, (t > b w+, w+ > e+ ve)',
     'sm', 'no_b_mass', None, []),
    ('vbf-h-tautau', 'p p > h j j $$ w+ w- z / a QCD=0, h > ta+ ta-',
     'sm', 'default', None, [cut('dijet_mass', 300)]),
    ('sm-wz-trilepton', 'p p > w+{0} z{0} j QCD=1, w+ > mu+ vm, z > e+ e-',
     'sm', 'zeromass_ckm', None, [cut('boson_pt', 60, particle='z')]),
    ('eft-zh-combined', 'u u~ > z h, z > e+ e- NP=0', 'U35', 'massless', 'cHW', [cut('dilepton_pt', 20)]),
    ('eft-zh-combined', 'u u~ > z h', 'U35', 'massless', 'cHq3', []),
    ('top-chromodipole', 'g g > t t~, (t > b w+ NP=0, w+ > mu+ vm NP=0), t~ > b~ w- NP=0',
     'top', 'massless', 'ctGRe', [cut('bottom_pt', 20), cut('abs_bottom_rapidity', 0, maximum=3, unit='dimensionless')]),
    ('wz-ow-interference', 'u d~ > w+ z', 'U35', 'massless', 'cW', []),
    ('w-charm-charge', ['s~ g > w+ c~, w+ > mu+ vm', 's g > w- c, w- > mu- vm~'],
     'sm', 'zeromass_ckm', None, [cut('hard_parton_pt', 20)]),
])
def test_confirmed_native_cards(tmp_path, case, process, model, restriction, wc, cuts):
    eft = {'width_policy': 'fixed_ufo_defaults', 'coefficient_policy': 'zero_then_set',
           'coefficients': {wc: 1} if wc else {}}
    if wc:
        eft.update(cutoff_GeV=1000, propagator_corrections='excluded', sm_higgs_loop_vertices='excluded')
        if case == 'wz-ow-interference':
            eft['contribution'] = 'interference'
        else:
            eft['prediction'] = 'sm_plus_linear_and_dim6_squared'
    else:
        eft['contribution'] = 'sm'
    model_id = f'SMEFTsim_{model}_MwScheme_UFO' if wc else 'sm'
    sim = {'model': {'model_id': model_id, 'collection': 'official' if wc else 'builtin', 'restriction': restriction},
           'eft': eft, 'stage': 'particle', 'process': process, 'generation': generation(cuts)}
    if case == 'vbf-h-tautau':
        sim['sm_inputs'] = {'WH': 0.00407}
        eft['width_policy'] = 'explicit_overrides'
    elif case == 'top-chromodipole':
        sim['sm_inputs'] = {'WT': 1.485}
        eft['width_policy'] = 'explicit_overrides'
    if case == 'w-charm-charge':
        sim['generation']['reverse_beams'] = True
    prod = {'dynamical_scale_choice': 3, 'renormalization_scale_GeV': None, 'factorization_scale_GeV': None,
            'maxjetflavor': 5 if case == 'single-top-tchan-5f' else 4}
    request = {'simulation': sim, 'production': prod}
    from nsbi_agent.checkers.contracts import IntentRequest
    from nsbi_agent.checkers.gate2_spec import validate_spec
    intent_sha = validate_spec(IntentRequest.model_validate(request)).data['intent_sha256']
    artifacts = prepare_confirmed(request, tmp_path)['artifacts']
    evidence = CardValidationRequest(request=request, artifacts=artifacts, expected_intent_sha256=intent_sha)
    result = validate_cards(evidence)
    assert result.status == 'succeeded', (result.errors, result.data['review_items'])
    assert read_run_card(Path(artifacts['run_card']).read_text())['dynamical_scale_choice'] == 3
    card = Path(artifacts['process_card'])
    text = card.read_text()
    if wc:
        catalog, _ = load_catalog(model_id, '3.0.2', 'official')
        rows = parse_lha(Path(artifacts['param_card']).read_text())
        restriction_card = next(Path(a['path']) for a in result.artifacts if a['role'] == 'import_restriction')
        fixed = parse_lha(restriction_card.read_text())
        for name in coefficient_names(catalog):
            row = catalog['parameters'][name]
            key = (row['block'], tuple(row['code']))
            if key in rows:
                assert rows[key] == int(name == wc)
            else:
                assert fixed[key] == 0 and name != wc
    if case == 'sm-wz-trilepton':
        assert any(a['role'] == 'dummy_cuts' for a in result.artifacts)
        card.write_text(text.replace('define j = p', 'define j = p e+') if 'define j = p' in text
                        else text.replace('define j = g', 'define j = e+ g'))
        assert validate_cards(evidence).errors
    if case == 'single-top-tchan-5f':
        card.write_text(text.replace('$$ w+', '$ w+'))
        assert any('qualifiers' in e.message for e in validate_cards(evidence).errors)
    if case == 'w-charm-charge':
        _, channels, _, _ = process_records(text)
        assert [ch.split(' >')[0] for ch in channels] == ['s~ g', 'g s~', 's g', 'g s']
        assert process_commands(sim, prod) == process_commands({**sim, 'process': '\n'.join(process)}, prod)
        card.write_text(text.replace('add process g s >', 'add process g s~ >'))
        assert validate_cards(evidence).errors


def test_dynamic_scale_and_dipole_options():
    sim = {'process': 'g g > t t~', 'model': {'model_id': 'sm'}, 'stage': 'particle'}
    for choice in (-1, 1, 2, 3, 4, 0, True, 2.5):
        result = validate_spec(IntentRequest(simulation=sim, production={'dynamical_scale_choice': choice}))
        assert bool(result.errors) == (type(choice) is not int or choice == 0)
    report = Report('run')
    check_run(report, {'dynamical_scale_choice': -1}, {'generation': {}, 'production': {'dynamical_scale_choice': 2}})
    assert report.errors
    assert validate_spec(IntentRequest(simulation={**sim, 'shower': {'dipole_recoil': 1}})).errors
    decay = '15:mayDecay = on'
    off = 'spaceshower:DipoleRecoil=OFF'
    for options, expected in [({}, []), ({'decays': [decay]}, [decay]),
                              ({'dipole_recoil': True, 'decays': [decay]}, ['SpaceShower:dipoleRecoil = on', decay]),
                              ({'dipole_recoil': True, 'decays': [off]}, [off])]:
        assert shower.shower_commands(options) == expected
        validate_shower_options(expected, 17)
    with pytest.raises(ValueError):
        validate_shower_options(['SpaceShower:dipoleRecoil = 1'], 17)
    lines = shower.settings([], 17, 1)
    assert lines[12:19] == ['PDF:pSet = 13', 'ColourReconnection:range = 1.71', 'SpaceShower:rapidityOrderMPI = on',
                            'ParticleDecays:limitTau0 = on', 'ParticleDecays:tau0Max = 10.0',
                            'TimeShower:recoilStrategyRF = 1', 'StringFragmentation:stopMass = 1.0']
    assert 'Check:epTolErr = 1e-4' in lines
    assert 'Check:epTolErr = 1e-2' in shower.settings([], 17, 1, ep_tol_err='1e-2')


def test_local_qualifiers_large_orders_and_alias_overlap():
    process = 'p p > h j j $$ w+ w- z / a QCD=99, h > ta+ ta-'
    assert external_legs(process) == (('p', 'p'), ('ta+', 'ta-', 'j', 'j'))
    sim = {'model': {'model_id': 'sm'}, 'process': process, 'eft': {'contribution': 'sm'}}
    commands, _ = process_commands(sim, {'qcd_order': None})
    assert parse_decay_chain(commands[0][9:])[0].qualifiers == '$$ w+ w- z / a'
    assert 'QCD=99' in commands[0]
    particles = {'z': (23, 3), 'e+': (-11, 2), 'e-': (11, 2), 'g': (21, 3)}
    with pytest.raises(ValueError, match='unique'):
        boson_pt_targets([cut('boson_pt', 20, particle='z')], 'p p > z j, z > e+ e-', particles, {'j': ['g', 'e-']})


def test_shower_timeout_and_log_summary(tmp_path, monkeypatch):
    events = 2002
    lhe = tmp_path / 'hard.lhe'
    lhe.write_text('<event>\n' * events)
    real_run = shower.subprocess.run

    def interface(args, **kwargs):
        if Path(args[0]).name != 'MG5aMC_PY8_interface':
            return real_run(args, **kwargs)
        assert kwargs['timeout'] == events // 2
        output = kwargs['cwd'] / 'events.hepmc'
        output.write_text(''.join(f'E {i} 0\n' for i in range(events)) + 'HepMC::IO_GenEvent-END_EVENT_LISTING\n')
        kwargs['stdout'].write(f'| sum | {events} {events} {events} |\n'.encode())
        kwargs['stdout'].write(b'|   12   Warning in shower: example |\n|    2   Error in shower: example |\n')

    monkeypatch.setattr(shower.subprocess, 'run', interface)
    destination = tmp_path / 'showered'
    record = shower.run('test', [], lhe, destination, events)
    assert record['warnings_errors'] == {'Warning in shower: example': 12, 'Error in shower: example': 2}
    assert shower.run('test', [], lhe, destination, events) == record


def test_five_flavour_native_preamble_and_partial_sm_orders():
    preamble = (
        'import model /tmp/sm-no_b_mass\n'
        'define p = g u c d s u~ c~ d~ s~\n'
        'define j = g u c d s u~ c~ d~ s~\n'
        'define p = 21 2 4 1 3 -2 -4 -1 -3 5 -5 # pass to 5 flavors\n'
        'define j = p\n'
        'define p = g u c d s b u~ c~ d~ s~ b~\n'
        'define j = g u c d s b u~ c~ d~ s~ b~\n'
        'generate p p > e+ e- QCD=0 QED=2\n'
    )
    _, channels, aliases, _ = process_records(preamble)
    assert channels == ['p p > e+ e- QCD=0 QED=2']
    assert aliases['p'] == aliases['j'] == ['g', 'u', 'c', 'd', 's', 'b', 'u~', 'c~', 'd~', 's~', 'b~']
    sim = {'model': {'model_id': 'sm', 'collection': 'builtin', 'restriction': 'no_b_mass'},
           'process': 'p p > t j $$ w+ QCD=0, (t > b w+, w+ > e+ ve)',
           'eft': {'contribution': 'sm'}}
    commands, _ = process_commands(sim, {'qcd_order': 0, 'qed_order': None})
    assert commands == ['generate p p > t j $$ w+ QCD=0, (t > b w+, w+ > e+ ve)']
    multi_sim = {
        'model': {'model_id': 'sm', 'collection': 'builtin', 'restriction': 'no_b_mass'},
        'process': [
            'define p = g u d s c b u~ d~ s~ c~ b~',
            'define j = g u d s c b u~ d~ s~ c~ b~',
            'define q4 = u d s c u~ d~ s~ c~',
            'p p > t t~ QCD=2 QED=0, (t > b w+, w+ > mu+ vm), (t~ > b~ w-, w- > q4 q4)',
        ],
        'eft': {'contribution': 'sm'},
        'stage': 'particle',
        'generation': {'beam_types': [1, 1], 'beam_energies_GeV': [6500, 6500], 'nevents': 5000, 'seed': 1,
                       'pdf': {'label': 'nn23lo1', 'set_id': 247000}, 'cuts': []},
    }
    res = validate_spec(IntentRequest(simulation=multi_sim, production={'qcd_order': 2, 'qed_order': 0}))
    assert res.status == 'succeeded' and not res.errors
    cmds, _ = process_commands(multi_sim, {'qcd_order': 2, 'qed_order': 0})
    assert cmds[:3] == [
        'define p = g u d s c b u~ d~ s~ c~ b~',
        'define j = g u d s c b u~ d~ s~ c~ b~',
        'define q4 = u d s c u~ d~ s~ c~',
    ]
    assert cmds[3] == 'generate p p > t t~ QCD=2 QED=0, (t > b w+, w+ > mu+ vm), (t~ > b~ w-, w- > q4 q4)'


def test_explicit_cut_decays_idempotent_reverse_beams_and_null_pair_pdg():
    from nsbi_agent.physics.readers import read_run_card
    from nsbi_agent.checkers.gate3_card_rules import check_cuts
    from nsbi_agent.workflow.card_preparation import run_card_text
    from nsbi_agent.workflow.parameters import build_review
    # 1. Explicit cut_decays=False overrides decay_cut_required for hadronic VBS (mmjj=250 vs mW=80 GeV)
    vbs_sim = {
        'model': {'model_id': 'sm', 'collection': 'builtin', 'restriction': 'no_b_mass'},
        'process': ['u d > w+ w- u d QCD=0, w+ > c s~, w- > s c~', 'd u > w+ w- u d QCD=0, w+ > c s~, w- > s c~'],
        'eft': {'contribution': 'sm'},
        'stage': 'particle',
        'generation': {
            'beam_types': [1, 1], 'beam_energies_GeV': [6500, 6500], 'nevents': 5000, 'seed': 7,
            'pdf': {'label': 'nn23lo1', 'set_id': 247000}, 'cut_decays': False,
            'cuts': [{'observable': 'dijet_mass', 'minimum': 250, 'maximum': None, 'unit': 'GeV', 'parton_scope': 'native_jets'}],
        },
    }
    spec_res = validate_spec(IntentRequest(simulation=vbs_sim, production={'qcd_order': 0, 'qed_order': None, 'maxjetflavor': 5}))
    assert spec_res.status == 'succeeded' and not spec_res.errors
    _, decays = process_commands(vbs_sim, {'qcd_order': 0, 'qed_order': None})
    run = read_run_card(run_card_text(vbs_sim['generation'], {'maxjetflavor': 5, 'bwcutoff': 15}, decays))
    assert run['cut_decays'] is False
    report = Report('cuts')
    check_cuts(report, run, {**spec_res.data, **spec_res.data['channels'][0]}, {})
    assert not report.errors
    # 2. reverse_beams=True does not duplicate channels already explicitly listed
    dijet_sim = {
        'model': {'model_id': 'sm', 'collection': 'builtin', 'restriction': 'no_b_mass'},
        'process': ['u g > u g QCD=2 QED=0', 'g u > u g QCD=2 QED=0'],
        'eft': {'contribution': 'sm'},
        'generation': {'reverse_beams': True},
    }
    dijet_cmds, _ = process_commands(dijet_sim, {'qcd_order': 2, 'qed_order': 0})
    assert dijet_cmds == ['generate u g > u g QCD=2 QED=0', 'add process g u > u g QCD=2 QED=0']
    # 3. analysis.pair_pdg_ids=None is ignored when analysis.plot_request is provided
    review = build_review(
        {'simulation.generation.seed': 1, 'simulation.shower.seed': 2},
        {
            'simulation.process': 'u d > z z u d QCD=0, z > e+ e-, z > mu+ mu-',
            'simulation.model.model_id': 'sm', 'simulation.model.collection': 'builtin', 'simulation.model.restriction': 'no_b_mass',
            'production.qcd_order': 0, 'production.qed_order': None,
            'simulation.stage': 'particle', 'simulation.generation.nevents': 5000,
            'analysis.pair_pdg_ids': None, 'analysis.plot_request': 'four-lepton invariant mass m_4l',
        },
        {}, 1,
    )
    assert not review['errors'] and 'pair_pdg_ids' not in review['request']['analysis']


def test_model_restriction_suffix_normalization_and_zero_xsec_routing(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from nsbi_agent.workflow import graph
    from nsbi_agent.workflow.parameters import build_review
    # 1. Combined MG5-style "<model>-<restriction>" splits cleanly when restriction is installed
    ok = build_review(
        {'simulation.generation.seed': 1, 'simulation.shower.seed': 2},
        {
            'simulation.process': 'p p > e+ e- QCD=0 QED=2',
            'simulation.model.model_id': 'sm-no_b_mass',
            'simulation.model.collection': 'builtin',
            'simulation.model.restriction': 'default',
            'production.qcd_order': 0, 'production.qed_order': 2,
            'simulation.stage': 'particle', 'simulation.generation.nevents': 5000,
        },
        {}, 1,
    )
    assert not ok['errors']
    assert ok['values']['simulation.model.model_id'] == 'sm'
    assert ok['values']['simulation.model.restriction'] == 'no_b_mass'
    # Official SMEFTsim combined suffix also normalizes cleanly
    eft_ok = build_review(
        {'simulation.generation.seed': 1, 'simulation.shower.seed': 2},
        {
            'simulation.process': 'u u~ > z h, z > e+ e-',
            'simulation.model.model_id': 'SMEFTsim_U35_MwScheme_UFO-massless',
            'simulation.eft.terms': 'sm',
            'production.qcd_order': 0, 'production.qed_order': None,
            'simulation.stage': 'particle', 'simulation.generation.nevents': 5000,
        },
        {}, 1,
    )
    assert not eft_ok['errors']
    assert eft_ok['values']['simulation.model.model_id'] == 'SMEFTsim_U35_MwScheme_UFO'
    assert eft_ok['values']['simulation.model.restriction'] == 'massless'
    # Bogus suffix or conflicting explicit restriction is still rejected
    bad_suffix = build_review(
        {}, {'simulation.model.model_id': 'sm-does_not_exist', 'simulation.model.collection': 'builtin'}, {}, 1,
        check_physics=False,
    )
    assert any('model selection' in err for err in bad_suffix['errors'])
    conflict = build_review(
        {}, {'simulation.model.model_id': 'sm-no_b_mass', 'simulation.model.collection': 'builtin',
             'simulation.model.restriction': 'zeromass_ckm'}, {}, 1,
        check_physics=False,
    )
    assert any('model selection' in err for err in conflict['errors'])
    # 2. Zero cross section in MG5 job log routes directly back to plan_resolve instead of looping in prepare_cards
    log = tmp_path / 'job.log'
    log.write_text('INFO: End survey\nSurvey return zero cross section.\nZero result detected: cuts too strong\n')
    events = []
    store = SimpleNamespace(workspace=tmp_path, event=lambda *a, **k: events.append((a, k)))
    controller = graph.TaskController(store, None, {'parameter_form': {}, 'runtime': {'gates_enabled': True}})
    monkeypatch.setattr(graph.checks, 'run_sample_check', lambda *a, **k: {
        'number': 4, 'status': 'failed', 'path': None, 'sha256': None,
        'summary': {}, 'review_items': [], 'errors': ['no element found'], 'failed_checks': [['sample.read', 'LHE', 'empty']],
    })
    monkeypatch.setattr(graph.checks, 'find_banner', lambda job: str(tmp_path / 'banner.txt'))
    monkeypatch.setattr(graph.checks, 'run_card_check', lambda *a, **k: {
        'number': 3, 'status': 'failed', 'phase': 'run_record', 'spec_status': 'succeeded',
        'errors': ['banner.mgruncard'], 'path': None,
    })
    monkeypatch.setattr(graph.checks, 'request_spec_failed', lambda st: False)
    state = {
        'attempts': 1, 'repairs': 0, 'spec_version': 1, 'request_sha256': 'abc123',
        'parameter_confirmation': 'confirmed',
        'request': {'simulation': {'reweighting': []}},
        'checks': {'spec': {'path': None}},
        'job': {'job_id': 'j1', 'log': str(log)},
    }
    monkeypatch.setattr(controller, '_retained_check', lambda rec: {'data': {'reweighting': []}})
    monkeypatch.setattr(controller, '_record_check', lambda st, name, rec: {'checks': {name: rec}})
    res = controller.node_check_sample(state)
    assert res['stage'] == 'plan_resolve'
    assert res['parameter_confirmation'] is None
    assert res['repair_feedback']['check'] == 2
    assert res['repair_feedback']['record']['failed_checks'][0][0] == 'phase_space.zero_cross_section'
    assert any(a and a[0] == 'zero_cross_section_detected' for a, _ in events)
    compiled = controller.build_graph()
    assert any(edge.source == 'check_sample' and edge.target == 'plan_resolve' for edge in compiled.get_graph().edges)
