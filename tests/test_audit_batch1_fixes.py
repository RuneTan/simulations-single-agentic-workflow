"""Regression tests for Batch 1 audit hard-defect fixes (WP-1..WP-7, WE-1..WE-7)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import time
import pytest

from nsbi_agent.checkers.contracts import IntentRequest, SampleRequest
from nsbi_agent.checkers.gate2_spec import validate_spec
from nsbi_agent.checkers.gate3_card_rules import check_cuts, check_production_orders, process_records
from nsbi_agent.checkers.gate4_sample import check_sample
from nsbi_agent.physics.boson_cuts import boson_pt_targets, install_boson_pt_hook
from nsbi_agent.physics.decay_chain import is_standalone_decay
from nsbi_agent.physics.widths import analyze_forced_shower_decays
from nsbi_agent.workflow import card_preparation, checks, graph, parameters, runner
from nsbi_agent.workflow.state import TaskStore


def _base_sm_request(process, cuts=None):
    return {
        'simulation': {
            'model': {'collection': 'builtin', 'model_id': 'sm', 'restriction': 'default'},
            'process': process,
            'generation': {
                'nevents': 100,
                'seed': 123,
                'beam_types': [1, 1],
                'beam_energies_GeV': [6500.0, 6500.0],
                'pdf': {'label': 'nn23lo1', 'set_id': 247000},
                **({'cuts': cuts} if cuts is not None else {}),
            },
        },
        'production': {},
        'analysis': {},
    }


def test_we1_madspin_decayed_lhe_and_paired_banner_selected(tmp_path):
    """WE-1: MadSpin decayed run supersedes pre-decay run_01 for both LHE and banner."""
    events = tmp_path / 'Events'
    r1 = events / 'run_01'
    r1_dec = events / 'run_01_decayed_1'
    r1.mkdir(parents=True)
    r1_dec.mkdir(parents=True)
    (r1 / 'unweighted_events.lhe.gz').write_bytes(b'pre')
    (r1 / 'run_01_tag_1_banner.txt').write_text('pre_banner')
    (r1_dec / 'unweighted_events.lhe.gz').write_bytes(b'dec')
    (r1_dec / 'run_01_decayed_1_tag_1_banner.txt').write_text('dec_banner')
    job = {'cwd': str(tmp_path), 'expected_outputs': [str(events)]}
    assert Path(checks.find_event_file(job)) == r1_dec / 'unweighted_events.lhe.gz'
    assert Path(checks.find_banner(job)) == r1_dec / 'run_01_decayed_1_tag_1_banner.txt'

    # Explicit decayed LHE must never silently borrow run_01's banner when its own is missing.
    (r1_dec / 'run_01_decayed_1_tag_1_banner.txt').unlink()
    explicit_job = {'cwd': str(tmp_path), 'expected_outputs': [str(r1_dec / 'unweighted_events.lhe.gz')]}
    assert checks.find_banner(explicit_job) is None

    # Preexisting run_01 excluded -> newly generated run_02 selected cleanly.
    r2 = events / 'run_02'
    r2.mkdir()
    (r2 / 'unweighted_events.lhe.gz').write_bytes(b'r2')
    (r2 / 'run_02_tag_1_banner.txt').write_text('r2_banner')
    multi_job = {'cwd': str(tmp_path), 'expected_outputs': [str(events)],
                 'preexisting_runs': ['run_01', 'run_01_decayed_1']}
    assert Path(checks.find_event_file(multi_job)) == r2 / 'unweighted_events.lhe.gz'
    assert Path(checks.find_banner(multi_job)) == r2 / 'run_02_tag_1_banner.txt'

    # Unrelated ambiguous runs raise rather than silently picking alphabetically first.
    ambig_job = {'cwd': str(tmp_path), 'expected_outputs': [str(events)]}
    with pytest.raises(ValueError, match='Ambiguous LHE'):
        checks.find_event_file(ambig_job)


def test_we2_user_rejection_text_never_auto_accepted(tmp_path):
    """WE-2: Free-text rejection pauses for explicit action; /reject routes to repair; /abort fails."""
    store = TaskStore(tmp_path / 'ws').create()
    controller = graph.TaskController(store, client=None, task={'task_id': 't', 'runtime': {'gates_enabled': True}})
    record = {'number': 4, 'version': 1, 'status': 'needs_review', 'sha256': 'a' * 64,
              'review_items': [{'topic': 'sample', 'items': ['check']}]}
    base = {'task_id': 't', 'pending_review': record, 'disposition_return': 'analyze_deliver',
            'dispositions': [], 'dispositioned': [], 'repairs': 0, 'experience': {}}

    # Natural-language rejection must NOT become accepted.
    res = controller.node_dispositions({**base, 'user_decisions': {'sample': 'I reject this sample, please regenerate'}})
    assert res['stage'] == 'awaiting_user'
    assert res['status'] == 'awaiting_user'
    assert not any(d.get('disposition') == 'accepted' for d in res.get('dispositions', []))

    # Explicit /reject routes back to repair.
    rep = controller.node_dispositions({**base, 'user_decisions': {'sample': '/reject regenerate with tighter cut'}})
    assert rep['stage'] == 'prepare_cards'
    assert rep['dispositions'][-1]['disposition'] == 'repaired'

    # Explicit /abort fails cleanly.
    aborted = controller.node_dispositions({**base, 'user_decisions': {'sample': '/abort stop run'}})
    assert aborted['stage'] == 'failed'
    assert aborted['status'] == 'failed'


def test_we3_post_run_gate3_not_skipped_on_missing_banner_or_dual_review(tmp_path, monkeypatch):
    """WE-3: Missing banner still calls Gate 3 run_record; dual needs_review queues banner review."""
    store = TaskStore(tmp_path / 'ws').create()
    controller = graph.TaskController(store, client=None, task={'task_id': 't', 'runtime': {'gates_enabled': True}})
    called_phases = []
    sample_ok = {'number': 4, 'version': 1, 'status': 'succeeded', 'sha256': 's' * 64, 'review_items': []}
    sample_rev = {'number': 4, 'version': 1, 'status': 'needs_review', 'sha256': 's' * 64,
                  'review_items': [{'topic': 'sample', 'items': ['tail']}]}
    banner_rev = {'number': 3, 'version': 1, 'phase': 'run_record', 'status': 'needs_review', 'sha256': 'b' * 64,
                  'review_items': [{'topic': 'banner', 'items': ['missing']}]}

    monkeypatch.setattr(checks, 'find_banner', lambda job: None)
    monkeypatch.setattr(checks, 'run_sample_check', lambda *a, **k: sample_ok)
    def fake_card_check(s, st, ver, phase):
        called_phases.append((phase, st.get('banner')))
        return banner_rev
    monkeypatch.setattr(checks, 'run_card_check', fake_card_check)

    state = {'task_id': 't', 'attempts': 1, 'job': {'cwd': str(tmp_path)}, 'checks': {},
             'check_history': [], 'request': {'simulation': {'reweighting': []}}, 'dispositions': []}
    out = controller.node_check_sample(state)
    assert called_phases == [('run_record', None)]
    assert out['stage'] == 'dispositions'
    assert out['pending_review']['phase'] == 'run_record'

    # Dual needs_review queues banner after sample and drains both before analyze_deliver.
    monkeypatch.setattr(checks, 'run_sample_check', lambda *a, **k: sample_rev)
    dual = controller.node_check_sample(state)
    assert dual['stage'] == 'dispositions'
    assert dual['pending_review']['number'] == 4
    assert len(dual['pending_reviews']) == 1 and dual['pending_reviews'][0]['phase'] == 'run_record'

    after_sample = controller.node_dispositions({
        **state, **dual, 'user_decisions': {'sample': '/accept reviewed'},
    })
    assert after_sample['stage'] == 'dispositions'
    assert after_sample['pending_review']['phase'] == 'run_record'
    assert after_sample['pending_reviews'] == []

    after_banner = controller.node_dispositions({
        **state, **dual, **after_sample, 'user_decisions': {'banner': '/accept verified'},
    })
    assert after_banner['stage'] == 'analyze_deliver'


def test_wp1_interference_conflicts_with_linearized_propagator():
    """WP-1: contribution=interference cannot be combined with propagator_corrections=linearized."""
    req = {
        'simulation': {
            'model': {'collection': 'official', 'model_id': 'SMEFTsim_U35_MwScheme_UFO', 'restriction': 'full'},
            'process': 'u u~ > e+ e-',
            'eft': {
                'cutoff_GeV': 1000.0,
                'coefficients': {'cHl3': 1.0},
                'contribution': 'interference',
                'propagator_corrections': 'linearized',
            },
            'generation': {
                'nevents': 100, 'seed': 1, 'beam_types': [1, 1],
                'beam_energies_GeV': [6500.0, 6500.0], 'pdf': {'label': 'nn23lo1', 'set_id': 247000},
            },
        },
        'production': {},
        'analysis': {},
    }
    res = validate_spec(IntentRequest.model_validate(req))
    assert res.status == 'failed'
    assert any(c.name == 'eft.propagator_corrections' and c.status == 'fail' for c in res.checks)
    with pytest.raises(card_preparation.UnsupportedCards, match='propagator_corrections="linearized"'):
        card_preparation.process_commands(req['simulation'], {})


def test_wp2_dilepton_pt_rejects_neutrinos_and_of_pairs_but_allows_sfos_zbb():
    """WP-2: Native dilepton_pt allowed for clean SFOS e/mu pair without neutrinos, rejected with nu/OF."""
    cut = [{'observable': 'dilepton_pt', 'minimum': 40.0, 'unit': 'GeV'}]
    bad = _base_sm_request('u u~ > e+ ve mu- vm~ g', cuts=cut)
    bad_res = validate_spec(IntentRequest.model_validate(bad))
    assert bad_res.status == 'failed'
    assert any(c.name == 'cuts.dilepton_pt_pairing' and c.status == 'fail' for c in bad_res.checks)

    good = _base_sm_request('define p4 = g u d s c u~ d~ s~ c~\np4 p4 > mu+ mu- b b~', cuts=cut)
    good_res = validate_spec(IntentRequest.model_validate(good))
    assert any(c.name == 'cuts.dilepton_pt_pairing' and c.status == 'pass' for c in good_res.checks)


def test_wp3_and_we7_dressed_and_empty_analysis_not_routed_to_bare_ee_template():
    """WP-3 & WE-7: Dressed mass rejected from bare template; empty analysis yields lhe_only."""
    assert not parameters.standard_plot({'observable': 'dressed dilepton mass', 'pair_pdg_ids': [11, -11]})
    assert not parameters.standard_plot({})
    review = parameters.build_review({'simulation.process': 'g g > t t~'}, {}, {}, 1, check_physics=False)
    assert 'analysis.pair_pdg_ids' not in review['missing']
    assert 'analysis.range_GeV' not in review['missing']
    assert not review['errors']


def test_wp4_forced_shower_decays_distinguishes_inclusive_onif_and_pos_neg():
    """WP-4: Bare onIfMatch without onMode=off stays inclusive; onPosIfMatch is flagged conditional."""
    assert analyze_forced_shower_decays(['23:onIfMatch = 11 -11']) is None
    forced = analyze_forced_shower_decays(['23:onMode = off', '23:onIfMatch = 11 -11'])
    assert forced is not None and forced['forced_parent_pdgs'] == [23]
    asym = analyze_forced_shower_decays(['24:onPosIfMatch = -11 12'])
    assert asym is not None and asym['forced_parent_pdgs'] == [24]


def test_wp5_builtin_sm_allows_squared_orders():
    """WP-5: Built-in SM Gate 3 accepts native QCD^2/QED^2 selectors."""
    from nsbi_agent.checkers.contracts import Report
    report = Report('test')
    prepared = {
        'model': {'collection': 'builtin'},
        'baseline': {'contribution': 'sm', 'prediction': None},
        'channel': 'u u > u u QCD^2==2',
        'original_request': {'simulation': {'process': 'u u > u u QCD^2==2', 'eft': {}}},
    }
    check_production_orders(report, {'QCD^2': (2, 'exact')}, prepared, {})
    assert not report.errors


def test_wp6_eft_validity_tracks_reweight_points(tmp_path):
    """WP-6: Reweight EFT points trigger high-energy tail alert even when nominal SM tail is tiny."""
    lhe = tmp_path / 'rwgt.lhe'
    lhe.write_text(
        '<LesHouchesEvents version="3.0">\n'
        '<header><initrwgt><weight id="eft1">cHW=1</weight></initrwgt></header>\n'
        '<init>\n2212 2212 6500 6500 0 0 247000 247000 -4 1\n1.0 0.1 1.0 1\n</init>\n'
        '<event>\n4 1 1000.0 250.0 0.007 0.118\n'
        '2 -1 0 0 501 0 0 0 250 250 0 0 1\n'
        '-2 -1 0 0 0 501 0 0 -250 250 0 0 -1\n'
        '11 1 1 2 0 0 0 250 0 250 0 0 1\n'
        '-11 1 1 2 0 0 0 -250 0 250 0 0 -1\n'
        '<rwgt><wgt id="eft1">1.0</wgt></rwgt>\n</event>\n'
        '<event>\n4 1 1.0 1000.0 0.007 0.118\n'
        '2 -1 0 0 501 0 0 0 1000 1000 0 0 1\n'
        '-2 -1 0 0 0 501 0 0 -1000 1000 0 0 -1\n'
        '11 1 1 2 0 0 0 1000 0 1000 0 0 1\n'
        '-11 1 1 2 0 0 0 -1000 0 1000 0 0 -1\n'
        '<rwgt><wgt id="eft1">1000.0</wgt></rwgt>\n</event>\n'
        '</LesHouchesEvents>\n'
    )
    res = check_sample(SampleRequest(event_file=str(lhe), expected_events=2, required_weight_ids=['eft1'],
                                     eft_cutoff_GeV=1000.0))
    ev = res.data['eft_validity']
    assert ev['above_cutoff_abs_weight_fraction'] < 0.01
    assert ev['reweight_points']['eft1']['above_cutoff_abs_weight_fraction'] > 0.99
    assert ev['alert_triggered'] is True
    assert res.status == 'needs_review'


def test_wp7_standalone_decay_list_and_define():
    """WP-7: List and define-prefixed standalone decays are recognized as decays (GeV)."""
    assert is_standalone_decay(['w+ > e+ ve']) is True
    assert is_standalone_decay('define lp = e+ mu+\nw+ > lp vl') is True
    assert is_standalone_decay(['p p > e+ e-']) is False


def test_we5_boson_pt_custom_alias_resolves():
    """WE-5: Custom alias like qlight resolves cleanly in boson_pt_targets with request aliases."""
    particles = {'u': (2, 2), 'd': (1, 2), 's': (3, 2), 'c': (4, 2), 'z': (23, 3)}
    process = 'define qlight = u d s c\np p > z qlight'
    cuts = [{'observable': 'boson_pt', 'particle': 'z', 'minimum': 50.0, 'unit': 'GeV'}]
    from nsbi_agent.physics.decay_chain import process_aliases
    targets = boson_pt_targets(cuts, process, particles, process_aliases(process))
    assert targets == {'z': ((23,), 50.0, None)}


def test_we6_redefining_p_does_not_fail_unused_j():
    """WE-6: Redefining p after define j = p succeeds for p p > e+ e- with eager MG5 expansion."""
    card = 'define p = g u d s c b u~ d~ s~ c~ b~\ndefine j = p\ndefine p = g u d s c u~ d~ s~ c~\ngenerate p p > e+ e-\n'
    _, procs, aliases, _ = process_records(card)
    assert procs == ['p p > e+ e-']
    assert 'b' not in aliases['p'] and 'b' in aliases['j']
    # MG5 subtraction syntax define p = p / b b~ must also work cleanly.
    sub_card = 'define p = g u d s c b u~ d~ s~ c~ b~\ndefine j = p\ndefine p = p / b b~\ngenerate p p > e+ e-\n'
    _, procs2, aliases2, _ = process_records(sub_card)
    assert procs2 == ['p p > e+ e-']
    assert 'b' not in aliases2['p'] and 'b~' not in aliases2['p'] and 'b' in aliases2['j']


def test_closure_round2_workflow_counterexamples(tmp_path, monkeypatch):
    """Verify every counterexample raised by GPT-6.2 Astra Xhigh independent review."""
    # WE-1: Explicit LHE file and explicit run_01 dir both reject preexisting unchanged LHE.
    events = tmp_path / 'ev_test' / 'Events'
    r1 = events / 'run_01'
    r1.mkdir(parents=True)
    old_lhe = r1 / 'unweighted_events.lhe.gz'
    old_lhe.write_bytes(b'old')
    for expected in ([str(events)], [str(r1)], [str(old_lhe)]):
        with pytest.raises(ValueError, match='preexisting|not updated'):
            checks.find_event_file({'cwd': str(tmp_path / 'ev_test'), 'expected_outputs': expected,
                                    'preexisting_runs': ['run_01']})
    # Ambiguous banners in same run dir raise ValueError instead of silently taking last.
    (r1 / 'run_01_tag_1_banner.txt').write_text('b1')
    (r1 / 'run_01_tag_2_banner.txt').write_text('b2')
    with pytest.raises(ValueError, match='Ambiguous run banners'):
        checks.find_banner({'cwd': str(tmp_path / 'ev_test'), 'expected_outputs': [str(old_lhe)]})

    # WE-3: Compiled LangGraph drains dual needs_review (sample + banner) via dispositions -> dispositions without KeyError.
    store = TaskStore(tmp_path / 'ws_dual').create()
    controller = graph.TaskController(store, client=None, task={'task_id': 't', 'runtime': {'gates_enabled': True}})
    sample_rev = {'number': 4, 'version': 1, 'status': 'needs_review', 'sha256': 's' * 64,
                  'review_items': [{'topic': 'sample', 'items': ['tail']}]}
    banner_rev = {'number': 3, 'version': 1, 'phase': 'run_record', 'status': 'needs_review', 'sha256': 'b' * 64,
                  'review_items': [{'topic': 'banner', 'items': ['missing']}]}
    delivered = []
    monkeypatch.setattr(checks, 'find_banner', lambda job: None)
    monkeypatch.setattr(checks, 'run_sample_check', lambda *a, **k: sample_rev)
    monkeypatch.setattr(checks, 'run_card_check', lambda *a, **k: banner_rev)
    monkeypatch.setattr(controller, 'node_analyze_deliver', lambda st: (delivered.append(True) or {'stage': 'done', 'status': 'completed'}))
    st0 = {
        'task_id': 't', 'stage': 'check_sample', 'attempts': 1, 'job': {'cwd': str(tmp_path)},
        'checks': {}, 'check_history': [], 'dispositions': [], 'dispositioned': [],
        'request': {'simulation': {'reweighting': []}},
        'user_decisions': {f'sample@{"s"*12}': '/accept ok', f'banner@{"b"*12}': '/accept ok'},
        'timing': {'stages': {}},
    }
    res = controller.start(st0)
    assert res['stage'] == 'done' and delivered == [True]
    assert len(res['dispositions']) == 2

    # WE-2: Stale /accept for old digest must NOT auto-accept a new checker sha256 on resume.
    monkeypatch.setenv('NSBI_RUN_ROOT', str(tmp_path))
    ws_we2 = tmp_path / 'workspace' / 'ws_we2'
    tstore = TaskStore(ws_we2).create()
    task_file = ws_we2 / 'task.json'
    task_file.write_text(json.dumps({
        'task_id': 't2', 'workspace': str(ws_we2), 'user_request': 'test',
        'user_decisions': {'sample': '/accept old evidence'},
    }))
    tstore.save_state({
        'task_id': 't2', 'status': 'awaiting_user', 'stage': 'awaiting_user',
        'pending_review': {'number': 4, 'version': 2, 'status': 'needs_review', 'sha256': 'n' * 64,
                           'review_items': [{'topic': 'sample', 'items': ['new']}]},
        'user_questions': [{'topic': 'sample', 'check_sha256': 'n' * 64}],
        'consumed_user_decisions': {'sample': {'decision': '/accept old evidence', 'check_sha256': 'o' * 64}},
        'runtime': dict(runner.DEFAULT_RUNTIME), 'timing': {'stages': {}},
    })
    resumed = runner.run_resume(str(task_file))
    assert resumed['status'] == 'awaiting_user' and resumed['stage'] == 'awaiting_user'

    # WP-1: Reverse contradiction propagator_interference + excluded rejected at Gate 2 and card prep.
    rev_req = {
        'simulation': {
            'model': {'collection': 'official', 'model_id': 'SMEFTsim_U35_MwScheme_UFO', 'restriction': 'full'},
            'process': 'u u~ > e+ e-',
            'eft': {'cutoff_GeV': 1000.0, 'coefficients': {'cHl3': 1.0},
                    'contribution': 'propagator_interference', 'propagator_corrections': 'excluded'},
            'generation': {'nevents': 100, 'seed': 1, 'beam_types': [1, 1],
                           'beam_energies_GeV': [6500.0, 6500.0], 'pdf': {'label': 'nn23lo1', 'set_id': 247000}},
        },
        'production': {}, 'analysis': {},
    }
    assert validate_spec(IntentRequest.model_validate(rev_req)).status == 'failed'
    with pytest.raises(card_preparation.UnsupportedCards, match='propagator_corrections="excluded"'):
        card_preparation.process_commands(rev_req['simulation'], {})

    # WP-2: Mixed lepton/quark alias slots rejected cleanly (never flattened).
    mixed = _base_sm_request('define x = e- d\ndefine y = e+ d~\nu u~ > x y g',
                             cuts=[{'observable': 'dilepton_pt', 'minimum': 30.0, 'unit': 'GeV'}])
    mixed_res = validate_spec(IntentRequest.model_validate(mixed))
    assert mixed_res.status == 'failed'
    assert any(c.name == 'cuts.dilepton_pt_pairing' and c.status == 'fail' for c in mixed_res.checks)

    # WP-4: Toggling off then on with offIfMatch/onIfMatch returns neutral ambiguous verify notice (no bogus BR prompt).
    toggled = analyze_forced_shower_decays(['23:offIfMatch = 11 -11', '23:onIfMatch = 11 -11'])
    assert toggled is not None and toggled['forced_decay_modes']['23']['status'] == 'ambiguous'
    assert toggled['ambiguous_parents'] == [23]

    # WP-5: Structured SM rejects extra QCD^2==2; explicit QCD^2==2 with qcd_order=None succeeds.
    from nsbi_agent.checkers.contracts import Report
    rep_struct = Report('struct')
    prep_struct = {
        'model': {'collection': 'builtin'},
        'baseline': {'contribution': 'sm', 'prediction': None},
        'channel': {'initial_state': ['u', 'u'], 'final_state': ['u', 'u'], 'multiparticles': {}},
        'original_request': {'simulation': {'process': {'initial_state': ['u', 'u'], 'final_state': ['u', 'u']}, 'eft': {}}},
    }
    check_production_orders(rep_struct, {'QCD^2': (2, 'exact')}, prep_struct, {})
    assert rep_struct.errors  # unexpected QCD^2 rejected on structured SM request

    rep_unres = Report('unres')
    prep_unres = {
        'model': {'collection': 'builtin'},
        'baseline': {'contribution': 'sm', 'prediction': None},
        'channel': 'u u > u u QCD^2==2',
        'original_request': {'simulation': {'process': 'u u > u u QCD^2==2', 'eft': {}}},
    }
    check_production_orders(rep_unres, {'QCD^2': (2, 'exact')}, prep_unres, {'qcd_order': None})
    assert not rep_unres.errors

    # WP-6: Scale variation weight (1001) must NOT trigger sample.eft_validity when nominal + eft1 are < 1%.
    lhe_scale = tmp_path / 'scale.lhe'
    lhe_scale.write_text(
        '<LesHouchesEvents version="3.0">\n'
        '<header><initrwgt><weight id="eft1">cHW=1</weight><weight id="1001">scale</weight></initrwgt></header>\n'
        '<init>\n2212 2212 6500 6500 0 0 247000 247000 -4 1\n1.0 0.1 1.0 1\n</init>\n'
        '<event>\n4 1 1000.0 250.0 0.007 0.118\n'
        '2 -1 0 0 501 0 0 0 250 250 0 0 1\n-2 -1 0 0 0 501 0 0 -250 250 0 0 -1\n'
        '11 1 1 2 0 0 0 250 0 250 0 0 1\n-11 1 1 2 0 0 0 -250 0 250 0 0 -1\n'
        '<rwgt><wgt id="eft1">1000.0</wgt><wgt id="1001">100.0</wgt></rwgt>\n</event>\n'
        '<event>\n4 1 5.0 1000.0 0.007 0.118\n'
        '2 -1 0 0 501 0 0 0 1000 1000 0 0 1\n-2 -1 0 0 0 501 0 0 -1000 1000 0 0 -1\n'
        '11 1 1 2 0 0 0 1000 0 1000 0 0 1\n-11 1 1 2 0 0 0 -1000 0 1000 0 0 -1\n'
        '<rwgt><wgt id="eft1">5.0</wgt><wgt id="1001">50.0</wgt></rwgt>\n</event>\n'
        '</LesHouchesEvents>\n'
    )
    res_scale = check_sample(SampleRequest(event_file=str(lhe_scale), expected_events=2,
                                           required_weight_ids=['eft1'], eft_weight_ids=['eft1'],
                                           eft_cutoff_GeV=1000.0))
    assert res_scale.status == 'succeeded' and res_scale.data['eft_validity']['alert_triggered'] is False

    # WP-7: Gate 4 reports reported_partial_width_GeV for standalone_decay=True.
    lhe_dec = tmp_path / 'dec.lhe'
    lhe_dec.write_text(
        '<LesHouchesEvents version="3.0"><init>\n24 0 80.4 0 0 0 0 0 3 1\n0.225 0.001 1 1\n</init>\n'
        '<event>\n3 1 0.225 80.4 0.007 0.118\n'
        '24 -1 0 0 0 0 0 0 0 80.4 80.4 0 1\n-11 1 1 1 0 0 0 40.2 0 40.2 0 0 1\n12 1 1 1 0 0 0 -40.2 0 40.2 0 0 -1\n'
        '</event></LesHouchesEvents>\n'
    )
    res_dec = check_sample(SampleRequest(event_file=str(lhe_dec), expected_events=1, standalone_decay=True))
    assert res_dec.data['init']['processes'][0]['reported_partial_width_GeV'] == pytest.approx(0.225)
    assert 'reported_cross_section_pb' not in res_dec.data['init']['processes'][0]

    # WE-7: Pure dielectron form without any analysis.* fields does NOT inject m_ee/[66,116].
    rev_ee = parameters.build_review({'simulation.process': 'u u~ > e+ e-'}, {}, {}, 1, check_physics=False)
    assert 'analysis.range_GeV' not in rev_ee['values'] and 'analysis.observable' not in rev_ee['values']

    # WE-4: Same-second identical commands still get distinct job_ids via random nonce.
    ws_j = tmp_path / 'ws_j'
    jstore = TaskStore(ws_j).create()
    jm = runner.TaskController(jstore, None, {'task_id': 'j'}).jobs
    cwd_j = ws_j / 'proc'
    cwd_j.mkdir()
    j1 = jm.start('test', 'true', str(cwd_j))
    j2 = jm.start('test', 'true', str(cwd_j))
    assert j1['job_id'] != j2['job_id']


def test_closure_round3_workflow_counterexamples(tmp_path, monkeypatch):
    # WE-3: Resuming from awaiting_user preserves queued digest-scoped /abort for second pending_review.
    monkeypatch.setenv('NSBI_RUN_ROOT', str(tmp_path))
    ws_r = tmp_path / 'workspace' / 'ws_resume_abort'
    store_r = TaskStore(ws_r).create()
    sha1 = '1' * 64
    sha2 = '2' * 64
    rev1 = {'number': 4, 'status': 'needs_review', 'sha256': sha1, 'path': '/tmp/s.json',
            'review_items': [{'topic': 'sample', 'reason': 'check sample'}]}
    rev2 = {'number': 3, 'status': 'needs_review', 'sha256': sha2, 'path': '/tmp/b.json',
            'review_items': [{'topic': 'banner', 'reason': 'check banner'}]}
    store_r.write_json('state.json', {
        'task_id': 'r3-we3',
        'workspace': str(ws_r),
        'user_request': 'test resume dual review',
        'stage': 'awaiting_user',
        'status': 'awaiting_user',
        'exit_code': 5,
        'pending_review': rev1,
        'pending_reviews': [rev2],
        'disposition_return': 'done',
        'user_questions': [{'topic': 'sample', 'reason': 'check sample', 'check_sha256': sha1}],
        'user_decisions': {},
        'consumed_user_decisions': {},
        'dispositions': [],
        'dispositioned': [],
        'request': {'simulation': {'process': 'p p > e+ e-'}},
        'runtime': {'gates_enabled': True},
    })
    task_file = tmp_path / 'task_we3.json'
    task_file.write_text(json.dumps({
        'task_id': 'r3-we3',
        'workspace': str(ws_r),
        'user_request': 'test resume dual review',
        'user_decisions': {
            f'sample@{sha1[:12]}': '/accept sample verified',
            f'banner@{sha2[:12]}': '/abort bad banner',
        },
        'runtime': {'gates_enabled': True},
    }))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'test-key')
    monkeypatch.setenv('NSBI_MODEL_PROVIDER', 'deepseek')
    monkeypatch.setenv('NSBI_MODEL_NAME', 'm')
    res_we3 = runner.run_resume(str(task_file))
    assert res_we3['status'] == 'failed'
    assert 'operator aborted review' in res_we3['message'] and 'banner' in res_we3['message']

    # WE-2: Three-version review A(bare) -> B(scoped) -> C(no new key) must NOT resurrect stale bare approval;
    # and repeating the same wording via a new digest-scoped key MUST be accepted.
    ws_w2 = tmp_path / 'ws_we2'
    ctrl_w2 = runner.TaskController(TaskStore(ws_w2).create(), None, {'task_id': 'r3-we2'})
    sha_a, sha_b, sha_c = 'a' * 64, 'b' * 64, 'c' * 64
    mk_rev = lambda sha: {'number': 4, 'status': 'needs_review', 'sha256': sha, 'path': '/tmp/x.json',
                          'review_items': [{'topic': 'sample', 'reason': 'r'}]}
    out_a = ctrl_w2.node_dispositions({
        'pending_review': mk_rev(sha_a),
        'user_decisions': {'sample': '/accept initial'},
        'consumed_user_decisions': {},
        'disposition_return': 'done',
    })
    assert out_a['stage'] == 'done'
    out_b = ctrl_w2.node_dispositions({
        'pending_review': mk_rev(sha_b),
        'user_decisions': {'sample': '/accept initial', f'sample@{sha_b[:12]}': '/accept initial'},
        'consumed_user_decisions': out_a['consumed_user_decisions'],
        'disposition_return': 'done',
    })
    assert out_b['stage'] == 'done'  # explicit digest-scoped repeat of same wording accepted
    called_agent = []
    monkeypatch.setattr(ctrl_w2, '_run_agent_stage',
                        lambda *a, **kw: (called_agent.append(True), {
                            'dispositions': [{'topic': 'sample', 'disposition': 'deferred', 'reason': 'need user'}],
                            'summary': 'deferred',
                        })[1])
    out_c = ctrl_w2.node_dispositions({
        'pending_review': mk_rev(sha_c),
        'user_decisions': {'sample': '/accept initial', f'sample@{sha_b[:12]}': '/accept initial'},
        'consumed_user_decisions': out_b['consumed_user_decisions'],
        'disposition_return': 'done',
    })
    assert called_agent == [True] and out_c['status'] == 'awaiting_user'

    # WE-1: Explicit tag_2 LHE must reject sole mismatched tag_1 banner; empty preexisting_lhes={} allows new LHE in preexisting run_01.
    ev_dir = tmp_path / 'Events' / 'run_01'
    ev_dir.mkdir(parents=True)
    lhe_tag2 = ev_dir / 'tag_2_events.lhe.gz'
    lhe_tag2.write_bytes(b'new')
    (ev_dir / 'run_01_tag_1_banner.txt').write_text('tag1')
    with pytest.raises(ValueError, match='No unique banner matching tag_2'):
        checks.find_banner({'expected_outputs': [str(lhe_tag2)], 'cwd': str(tmp_path)})
    found_fresh = checks.find_event_file({
        'expected_outputs': [str(tmp_path / 'Events')],
        'cwd': str(tmp_path),
        'preexisting_runs': ['run_01'],
        'preexisting_lhes': {},
    })
    assert found_fresh == str(lhe_tag2)

    # WP-2: Native vl/vl~ neutrino aliases are expanded in dilepton_pt_slot_check and rejected in prepare_confirmed.
    from nsbi_agent.checkers.gate2_spec import dilepton_pt_slot_check
    ok_vl, detail_vl = dilepton_pt_slot_check(['e+', 'e-', 'vl', 'vl~'], {})
    assert ok_vl is False and detail_vl['has_neutrinos'] is True
    with pytest.raises(card_preparation.UnsupportedCards, match='ptllmin/ptllmax'):
        card_preparation.prepare_confirmed({
            'simulation': {
                'model': {'name': 'sm', 'collection': 'builtin', 'restriction': 'no_b_mass'},
                'process': 'u u~ > e+ e- vl vl~',
                'generation': {'nevents': 100, 'seed': 1, 'cuts': [{'observable': 'dilepton_pt', 'minimum': 30.0, 'unit': 'GeV'}]},
            },
            'production': {},
        }, tmp_path / 'prep_vl')

    # WP-4: offIfMatch / onMode=2 conservatively report neutral ambiguous notice instead of simulating Pythia XML.
    amb_off = analyze_forced_shower_decays(['23:offIfMatch = 22 22'])
    assert amb_off is not None and amb_off['forced_decay_modes']['23']['status'] == 'ambiguous'
    amb_w = analyze_forced_shower_decays(['24:onMode = 2', '24:onIfAny = 1 3 5 11 13 15'])
    assert amb_w is not None and amb_w['forced_decay_modes']['24']['status'] == 'ambiguous'

    # WP-6: Explicit empty eft_weight_ids=[] monitors ONLY nominal weight (never falls back to required_weight_ids=['1001']).
    lhe_empty = tmp_path / 'empty_eft.lhe'
    lhe_empty.write_text(
        '<LesHouchesEvents version="3.0">\n'
        '<header><initrwgt><weight id="1001">sm_ctrl</weight></initrwgt></header>\n'
        '<init>\n2212 2212 6500 6500 0 0 247000 247000 -4 1\n1.0 0.1 1.0 1\n</init>\n'
        '<event>\n4 1 1000.0 250.0 0.007 0.118\n'
        '2 -1 0 0 501 0 0 0 250 250 0 0 1\n-2 -1 0 0 0 501 0 0 -250 250 0 0 -1\n'
        '11 1 1 2 0 0 0 250 0 250 0 0 1\n-11 1 1 2 0 0 0 -250 0 250 0 0 -1\n'
        '<rwgt><wgt id="1001">10.0</wgt></rwgt>\n</event>\n'
        '<event>\n4 1 5.0 1000.0 0.007 0.118\n'
        '2 -1 0 0 501 0 0 0 1000 1000 0 0 1\n-2 -1 0 0 0 501 0 0 -1000 1000 0 0 -1\n'
        '11 1 1 2 0 0 0 1000 0 1000 0 0 1\n-11 1 1 2 0 0 0 -1000 0 1000 0 0 -1\n'
        '<rwgt><wgt id="1001">500.0</wgt></rwgt>\n</event>\n'
        '</LesHouchesEvents>\n'
    )
    res_empty_eft = check_sample(SampleRequest(
        event_file=str(lhe_empty), expected_events=2,
        required_weight_ids=['1001'], eft_weight_ids=[], eft_cutoff_GeV=1000.0,
    ))
    assert res_empty_eft.status == 'succeeded'
    assert res_empty_eft.data['eft_validity']['monitored_reweight_ids'] == []
    assert res_empty_eft.data['eft_validity']['alert_triggered'] is False

    # WE-6: Native p subtraction immediately after import model sm-no_b_mass works without prior explicit define p.
    _, procs_n, aliases_n, _ = process_records(
        'import model sm-no_b_mass\ndefine p = p / b b~\ngenerate p p > e+ e-\n'
    )
    assert procs_n == ['p p > e+ e-']
    assert 'b' not in aliases_n['p'] and 'b~' not in aliases_n['p'] and 'g' in aliases_n['p']


def test_wp1_gate3_multiparticle_alias_bypass_and_native_pdg_equivalence():
    """WP-1: Gate 3 catches omitted defines on string requests and accepts PDG/reordered aliases on dict requests."""
    from nsbi_agent.checkers.contracts import Report
    from nsbi_agent.checkers.gate3_card_rules import check_process

    def _run_check(process, proc_card, restriction='default'):
        req = _base_sm_request(process)
        req['simulation']['model']['restriction'] = restriction
        spec = validate_spec(IntentRequest.model_validate(req))
        assert spec.status == 'succeeded', spec.errors
        rep = Report('wp1')
        check_process(rep, proc_card, spec.data, req['production'])
        return rep

    # 1. String request narrowing built-in p: omitting define p in card MUST fail (no silent 4F fallback).
    rep_p_miss = _run_check(
        'define p = u u~\np p > e+ e-',
        'import model sm\ngenerate p p > e+ e-\n',
    )
    assert any(c.name == 'process_card.alias.p' and c.status == 'fail' for c in rep_p_miss.checks)

    rep_p_ok = _run_check(
        'define p = u u~\np p > e+ e-',
        'import model sm\ndefine p = 2 -2\ngenerate p p > e+ e-\n',
    )
    assert not rep_p_ok.errors

    # 2. String request narrowing built-in vl (flat and decay chain): omitting define vl MUST fail.
    rep_vl_flat = _run_check(
        'define vl = ve\nu d~ > e+ vl',
        'import model sm\ngenerate u d~ > e+ vl\n',
    )
    assert any(c.name == 'process_card.alias.vl' and c.status == 'fail' for c in rep_vl_flat.checks)

    rep_vl_decay = _run_check(
        'define vl = ve\np p > w+, w+ > e+ vl',
        'import model sm\ngenerate p p > w+, w+ > e+ vl\n',
    )
    assert any(c.name == 'process_card.alias.vl' and c.status == 'fail' for c in rep_vl_decay.checks)

    # 3. String request with custom alias omitted in card MUST fail.
    rep_custom_miss = _run_check(
        'define q2 = u d\nq2 q2 > u d',
        'import model sm\ngenerate q2 q2 > u d\n',
    )
    assert any(c.name == 'process_card.alias.q2' and c.status == 'fail' for c in rep_custom_miss.checks)

    # 3b. Alias in diagram exclusion qualifier (/ v) or nested decay intermediate MUST be checked.
    rep_qual_wrong = _run_check(
        'define v = z\nu u~ > e+ e- / v',
        'import model sm\ndefine v = a\ngenerate u u~ > e+ e- / v\n',
    )
    assert any(c.name == 'process_card.alias.v' and c.status == 'fail' for c in rep_qual_wrong.checks)

    rep_qual_ok = _run_check(
        'define v = z\nu u~ > e+ e- / v',
        'import model sm\ndefine v = 23\ngenerate u u~ > e+ e- / v\n',
    )
    assert not rep_qual_ok.errors

    rep_nested_wrong = _run_check(
        'define v = z\np p > h, (h > v v, v > e+ e-)',
        'import model sm\ndefine v = a\ngenerate p p > h, (h > v v, v > e+ e-)\n',
    )
    assert any(c.name == 'process_card.alias.v' and c.status == 'fail' for c in rep_nested_wrong.checks)

    # 4. Structured dict request for sm-no_b_mass accepts MG5 auto-emitted numeric PDGs and default order.
    dict_5f = {
        'initial_state': ['p', 'p'],
        'final_state': ['e+', 'e-'],
        'multiparticles': {'p': ['g', 'u', 'd', 's', 'c', 'b', 'u~', 'd~', 's~', 'c~', 'b~']},
    }
    rep_pdg = _run_check(
        dict_5f,
        'import model sm-no_b_mass\ndefine p = 21 2 4 1 3 5 -2 -4 -1 -3 -5\ndefine j = p\ngenerate p p > e+ e-\n',
        restriction='no_b_mass',
    )
    assert not rep_pdg.errors

    rep_order = _run_check(
        dict_5f,
        'import model sm-no_b_mass\ndefine p = g u c d s u~ c~ d~ s~ b b~\ngenerate p p > e+ e-\n',
        restriction='no_b_mass',
    )
    assert not rep_order.errors

    # 5. Structured dict 4F request accepts native implicit 4F p, while 5F request on 4F card fails.
    dict_4f = {
        'initial_state': ['p', 'p'],
        'final_state': ['e+', 'e-'],
        'multiparticles': {'p': ['g', 'u', 'd', 's', 'c', 'u~', 'd~', 's~', 'c~']},
    }
    rep_4f_ok = _run_check(dict_4f, 'import model sm\ngenerate p p > e+ e-\n', restriction='default')
    assert not rep_4f_ok.errors

    rep_5f_on_4f = _run_check(dict_5f, 'import model sm\ngenerate p p > e+ e-\n', restriction='default')
    assert any(c.name == 'process_card.alias.p' and c.status == 'fail' for c in rep_5f_on_4f.checks)

    # 6. Subtraction after numeric PDG define strips b/b~ cleanly.
    _, _, aliases_sub, _ = process_records(
        'import model sm-no_b_mass\ndefine p = 21 2 4 1 3 5 -2 -4 -1 -3 -5\ndefine p = p / b b~\ngenerate p p > e+ e-\n'
    )
    assert '5' not in aliases_sub['p'] and '-5' not in aliases_sub['p'] and '21' in aliases_sub['p']


def test_we1_parameter_form_repair_returns_pause_instead_of_reconfirm_loop(tmp_path, monkeypatch):
    """WE-1: NoDiagrams, zero_cross_section, and Gate-2 /repair pause cleanly instead of re-confirming broken drafts."""
    from nsbi_agent.workflow.card_preparation import NoDiagrams
    from nsbi_agent.workflow.state import json_fingerprint

    base_values = {
        'simulation.model.model_id': 'sm',
        'simulation.model.restriction': 'default',
        'simulation.process': 'u u~ > e+ e-',
        'simulation.generation.beam_types': [1, 1],
        'simulation.generation.beam_energies_GeV': [6500.0, 6500.0],
        'simulation.generation.pdf': {'label': 'nn23lo1', 'set_id': 247000},
        'production.qcd_order': 0,
        'production.qed_order': 2,
    }

    def _new_controller(name, user_request=''):
        store = TaskStore(tmp_path / name).create()
        task = {
            'task_id': name,
            'user_request': user_request,
            'parameter_form': {'values': dict(base_values), 'kept': {}},
            'runtime': {'gates_enabled': True, 'require_parameter_review': False, 'max_repairs': 2},
        }
        return graph.TaskController(store, client=None, task=task)

    # 1. NoDiagrams under pure parameter_form pauses at parameter_review with native_process error.
    ctrl1 = _new_controller('we1_nodiag')
    st1 = {'task_id': 'we1_nodiag', 'workspace': str(ctrl1.store.workspace), 'parameter_seed': 7, 'repairs': 0}
    st1.update(ctrl1.node_plan_resolve(st1))
    assert st1['stage'] == 'check_spec'
    monkeypatch.setattr(graph, 'prepare_confirmed', lambda *a, **k: (_ for _ in ()).throw(NoDiagrams('No amplitudes')))
    st1.update(ctrl1.node_prepare_cards({**st1, 'spec_version': 1}))
    assert st1['stage'] == 'plan_resolve'
    assert st1['repair_feedback']['record']['errors']
    paused1 = ctrl1.node_plan_resolve(st1)
    assert paused1['stage'] == 'awaiting_user'
    assert paused1['question_return'] == 'parameter_review'
    assert any('native_process' in err for err in paused1['parameter_review']['errors'])

    # 2. zero_cross_section_detected under pure parameter_form pauses at parameter_review with diagnostic error.
    ctrl2 = _new_controller('we1_zeroxsec')
    st2 = {'task_id': 'we1_zeroxsec', 'parameter_seed': 7, 'repairs': 0}
    st2.update(ctrl2.node_plan_resolve(st2))
    log = tmp_path / 'zero.log'
    log.write_text('Survey return zero cross section.\nZero result detected: cuts too strong\n')
    monkeypatch.setattr(checks, 'run_sample_check', lambda *a, **k: {
        'number': 4, 'status': 'failed', 'path': None, 'sha256': None, 'summary': {},
        'review_items': [], 'errors': ['empty'], 'failed_checks': [['sample.read', 'LHE', 'empty']],
    })
    monkeypatch.setattr(checks, 'find_banner', lambda job: None)
    monkeypatch.setattr(checks, 'run_card_check', lambda *a, **k: {
        'number': 3, 'status': 'failed', 'phase': 'run_record', 'spec_status': 'succeeded', 'errors': ['banner'], 'path': None,
    })
    monkeypatch.setattr(checks, 'request_spec_failed', lambda st: False)
    st2.update(ctrl2.node_check_sample({
        **st2, 'attempts': 1, 'spec_version': 1, 'checks': {'spec': {'path': None}},
        'job': {'job_id': 'j1', 'log': str(log)},
    }))
    assert st2['stage'] == 'plan_resolve'
    assert st2['repair_feedback']['record']['errors']
    paused2 = ctrl2.node_plan_resolve(st2)
    assert paused2['stage'] == 'awaiting_user'
    assert paused2['question_return'] == 'parameter_review'
    assert any('zero_cross_section' in err for err in paused2['parameter_review']['errors'])

    # 3a. Gate 2 needs_review + /repair with unchanged request pauses at parameter_review instead of looping.
    ctrl3 = _new_controller('we1_rev_pause', user_request='Generate electron pairs.')
    st3 = {'task_id': 'we1_rev_pause', 'parameter_seed': 7, 'repairs': 0, 'spec_version': 1}
    monkeypatch.setattr(ctrl3, '_run_agent_stage', lambda *a, **k: {'request': {}})
    st3.update(ctrl3.node_plan_resolve(st3))
    assert st3['stage'] == 'check_spec'
    rev2 = {
        'number': 2, 'version': 1, 'status': 'needs_review', 'sha256': 'r' * 64,
        'bindings': {'request_sha256': st3['request_sha256']},
        'review_items': [{'topic': 'process.syntax', 'reason': 'ambiguous process'}],
        'errors': [], 'failed_checks': [],
    }
    disp = ctrl3.node_dispositions({
        **st3, 'pending_review': rev2, 'disposition_return': 'prepare_cards',
        'dispositions': [], 'dispositioned': [],
        'user_decisions': {'process.syntax': '/repair switch to explicit u u~ > mu+ mu-'},
    })
    assert disp['stage'] == 'plan_resolve'
    assert disp['parameter_confirmation'] is None
    st3.update(disp)
    # Model repair returns identical unchanged values -> must pause in awaiting_user, NOT auto-confirm.
    paused3 = ctrl3.node_plan_resolve(st3)
    assert paused3['stage'] == 'awaiting_user'
    assert paused3['question_return'] == 'parameter_review'
    assert any('mu+ mu-' in err or 'process.syntax' in err for err in paused3['parameter_review']['errors'])

    # 3b. Gate 2 needs_review + /repair when model actually revises the request advances with the new hash.
    ctrl4 = _new_controller('we1_rev_fix', user_request='Generate lepton pairs.')
    ctrl4.task['parameter_form']['values'].pop('simulation.process')
    calls = []
    def _repair_agent(state, stage, prompt, **kw):
        calls.append(prompt)
        return {'request': {'simulation.process': 'u u~ > e+ e-' if len(calls) == 1 else 'u u~ > mu+ mu-'}}
    monkeypatch.setattr(ctrl4, '_run_agent_stage', _repair_agent)
    st4 = {'task_id': 'we1_rev_fix', 'parameter_seed': 7, 'repairs': 0, 'spec_version': 1}
    st4.update(ctrl4.node_plan_resolve(st4))
    old_sha = st4['request_sha256']
    rev4 = {
        'number': 2, 'version': 1, 'status': 'needs_review', 'sha256': 'q' * 64,
        'bindings': {'request_sha256': old_sha},
        'review_items': [{'topic': 'process.syntax', 'reason': 'confirm lepton flavour'}],
        'errors': [], 'failed_checks': [],
    }
    st4.update(ctrl4.node_dispositions({
        **st4, 'pending_review': rev4, 'disposition_return': 'prepare_cards',
        'dispositions': [], 'dispositioned': [],
        'user_decisions': {'process.syntax': '/repair use mu+ mu-'},
    }))
    fixed4 = ctrl4.node_plan_resolve(st4)
    assert len(calls) == 2 and 'use mu+ mu-' in calls[1]
    assert fixed4['stage'] == 'check_spec'
    assert fixed4['request_sha256'] != old_sha
    assert fixed4['request']['simulation']['process']['final_state'] == ['mu+', 'mu-']

    # 4. Synthetic NoDiagrams version (spec_version+1) does not block a subsequent real check_spec repair at same version.
    ctrl5 = _new_controller('we1_ver_key', user_request='Generate electron pairs.')
    ctrl5.task['parameter_form']['values'].pop('simulation.process')
    seq = iter(['u u~ > e+ e-', 'd d~ > e+ e-', 'u u~ > mu+ mu-'])
    monkeypatch.setattr(ctrl5, '_run_agent_stage', lambda *a, **k: {'request': {'simulation.process': next(seq)}})
    st5 = {'task_id': 'we1_ver_key', 'workspace': str(ctrl5.store.workspace), 'parameter_seed': 7, 'repairs': 0, 'spec_version': 1}
    st5.update(ctrl5.node_plan_resolve(st5))
    # Synthetic NoDiagrams record has version = spec_version + 1 = 2.
    st5.update(ctrl5.node_prepare_cards(st5))
    assert st5['repair_feedback']['record']['version'] == 2
    st5.update(ctrl5.node_plan_resolve(st5))
    assert st5['request']['simulation']['process']['initial_state'] == ['d', 'd~']
    # Real check_spec #2 also produces version = 2, but with a new request_sha256 -> must still trigger repair!
    st5['repair_feedback'] = {'check': 2, 'record': {
        'number': 2, 'version': 2, 'status': 'failed',
        'bindings': {'request_sha256': st5['request_sha256']},
        'errors': ['switch to muons'], 'failed_checks': [],
    }}
    st5.update(ctrl5.node_plan_resolve(st5))
    assert st5['stage'] == 'check_spec'
    assert st5['request']['simulation']['process']['final_state'] == ['mu+', 'mu-']



