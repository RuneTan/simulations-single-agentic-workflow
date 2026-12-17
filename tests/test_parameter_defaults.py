import pytest

from nsbi_agent.workflow.parameters import build_review


DILEPTON_FORM = {
    'simulation.process': 'p p > e+ e-',
    'simulation.model.collection': 'official',
    'simulation.model.restriction': 'full',
    'production.qcd_order': 0,
    'production.qed_order': 2,
}
CUTS_FIELD = 'simulation.generation.cuts'


def test_proton_alias_default_includes_inactive_members_and_preserves_an_explicit_restriction():
    process = {'initial_state': ['p', 'p'], 'final_state': ['e+', 'e-']}
    default = build_review(DILEPTON_FORM | {'simulation.process': process}, {}, {}, 7, check_physics=False)
    assert 'g' in default['values']['simulation.process']['multiparticles']['p']
    restricted = {**process, 'multiparticles': {'p': ['u', 'u~']}}
    explicit = build_review(DILEPTON_FORM | {'simulation.process': restricted}, {}, {}, 7, check_physics=False)
    assert explicit['values']['simulation.process']['multiparticles']['p'] == ['u', 'u~']


@pytest.mark.parametrize('text,process,answers,wrong', [
    ('Keep both Z bosons transverse.', 'e+ e- > z{T} z h', [], True),
    ('Keep both Z bosons transverse.', 'e+ e- > z{T} z{T} h', [], False),
    ('Use all vector bosons longitudinal.', 'e+ e- > w+{0} w- z{0}', [], True),
    ('Both Z bosons must be transversely polarized.', 'e+ e- > z{T} z h', [], True),
    ('Keep both Z bosons transverse.', 'e+ e- > z{T} z h', ['Actually polarize just one Z.'], False),
    ('One boson is transverse; leave the other unpolarized.', 'e+ e- > z{T} z', [], False),
    ('Require both bosons transverse momenta to exceed the cut.', 'e+ e- > z{T} z', [], False),
    ('Only consider the case if both Z bosons are transverse.', 'e+ e- > z{T} z h', [], False),
])
def test_quantified_polarization_preserves_the_user_scope(text, process, answers, wrong):
    from nsbi_agent.workflow.parameters import _polarization_coverage, selected_model
    model, _ = selected_model({})
    assert bool(_polarization_coverage([text, *answers], process, model)) == wrong


@pytest.mark.parametrize('text,first,second,expected', [
    ('Use four electroweak coupling powers and up to one in each decay.', '', '', 2),
    ('Use four electroweak coupling powers and up to one in each decay.', 'QED=1', '', 1),
    ('Use four electroweak coupling powers and up to one in each decay.', 'QED=1', 'QED=1', 0),
    ('Use exactly 2 strong coupling powers per decay.', 'QCD==2', 'QCD=2', 1),
    ('Use at most zero QCD vertices in every decay.', 'QCD==0', 'QCD=0', 0),
    ('Allow up to one QED vertex in each decay of the heavier particle.', '', '', 0),
    ('If available, allow up to one QED vertex in each decay.', '', '', 0),
    ('Use four electroweak coupling powers in production and one lepton in each decay.', '', '', 0),
])
def test_explicit_decay_order_scope(text, first, second, expected):
    from nsbi_agent.workflow.parameters import _requested_decay_orders
    process = f'e+ e- > h z, h > b b~ {first}, z > mu+ mu- {second}'
    assert len(_requested_decay_orders([text], process)) == expected
    assert _requested_decay_orders([text, 'Actually leave the decay orders unrestricted.'], process) == []


@pytest.mark.parametrize('process,pair,wrong', [
    ('e+ e- > h z', [5, -5], True),
    ('e+ e- > h z, h > b b~', [5, -5], False),
    ('e+ e- > h z, z > mu+ mu-', [25, 23], True),
    ('e+ e- > h z, z > mu+ mu-', [13, -13], False),
    ('e+ e- > j j', [5, -5], False),
])
def test_mass_pair_uses_resolvable_status_one_legs(process, pair, wrong):
    from nsbi_agent.workflow.parameters import _pair_coverage, selected_model
    model, _ = selected_model({})
    assert bool(_pair_coverage(process, pair, model)) == wrong


def test_whole_decay_chain_cannot_disappear_from_the_confirmed_payload():
    from nsbi_agent.workflow.parameters import _requested_decay_orders
    fields = {'initial_state': ['e+', 'e-'], 'final_state': ['h', 'z'], 'multiparticles': {}}
    for process in (fields, 'e+ e- > h z'):
        assert _requested_decay_orders(['Use up to one QED vertex in each decay.'], process)
        assert not _requested_decay_orders(['Keep both particles stable.'], process)


def test_pair_absent_from_a_confirmed_flat_process_goes_back_to_the_form():
    fields = {**DILEPTON_FORM, 'simulation.process': 'p p > h z', 'analysis.pair_pdg_ids': [13, -13],
              'analysis.range_GeV': [0, 300]}
    review = build_review(fields, {}, {}, 1)
    assert any('status-1' in e for e in review['errors'])


@pytest.mark.parametrize('middle,invalid', [(') QED=1 (', True), (') (', True),
                                           (') QCD==0 ', True), (') QED=1, (', False)])
def test_adjacent_decay_clauses_need_a_separator(middle, invalid):
    close = ')' if middle.endswith('(') else ''
    process = 'p p > h z, (h > b b~' + middle + 'z > mu+ mu-' + close
    review = build_review({**DILEPTON_FORM, 'simulation.process': process}, {}, {}, 1, check_physics=False)
    assert any('separating comma' in e for e in review['errors']) == invalid


def test_repeated_helicity_on_a_decay_parent_is_returned_before_confirmation():
    for parent, expected in [('z{T}', True), ('z', False)]:
        process = f'e+ e- > h z{{T}}, {parent} > mu+ mu- QED=1'
        review = build_review({**DILEPTON_FORM, 'simulation.process': process}, {}, {}, 1, check_physics=False)
        assert any('keep z{T} on the production leg; use z' in str(x) for x in review['errors']) is expected


@pytest.mark.parametrize('name,supported', [('pT(Z)', False), ('MET', False), ('m(pair)', True),
                                           ('mll', True), ('mtautau', True), ('Dressed pair invariant mass', False)])
def test_pair_mass_template_checks_the_observable_before_confirmation(name, supported):
    entered = {**DILEPTON_FORM, 'analysis.observable': name}
    review = build_review(entered, {}, {}, 1, check_physics=False)
    assert any('invariant-mass' in str(error) for error in review['errors']) is not supported


@pytest.mark.parametrize('extracted_unit', [None, '', '  '])
def test_dimensionless_cuts_are_normalized_before_conflict_detection(extracted_unit):
    cut = {'observable': 'abs_charged_lepton_rapidity', 'maximum': 2.5}
    entered = {**DILEPTON_FORM, CUTS_FIELD: [cut]}
    extracted = {CUTS_FIELD: [{**cut, 'unit': extracted_unit}]}

    review = build_review(entered, extracted, {}, 51)

    assert not review['conflicts']
    assert not any(error.startswith('cuts.0.') for error in review['errors'])
    assert review['values'][CUTS_FIELD] == [{**cut, 'unit': 'dimensionless'}]
    assert review['request']['simulation']['generation']['cuts'] == review['values'][CUTS_FIELD]
    assert 'unit' not in entered[CUTS_FIELD][0]
    assert extracted[CUTS_FIELD][0]['unit'] == extracted_unit


def test_repair_prompt_only_mentions_disputed_order_selectors_when_orders_conflict():
    from nsbi_agent.workflow.prompts import NATIVE_PARTON_CUT_SCOPE, stage_parameter_text
    assert 'maxjetflavor=4' in NATIVE_PARTON_CUT_SCOPE and 'b/b~' in NATIVE_PARTON_CUT_SCOPE
    plot_only = stage_parameter_text(
        'Generate tree-level W+ c~', {}, [],
        review={'values': {}, 'sources': {}, 'missing': {}, 'errors': [],
                'conflicts': {'analysis.plot_request': {'form': 'a', 'text': 'b'}}},
    )
    assert 'disputed production order selector' not in plot_only
    order_conflict = stage_parameter_text(
        'Generate tree-level W+ c~', {}, [],
        review={'values': {}, 'sources': {}, 'missing': {}, 'errors': [],
                'conflicts': {'production.qcd_order': {'form': None, 'text': 1}}},
    )
    assert 'disputed production order selector (production.qcd_order)' in order_conflict


@pytest.mark.parametrize('proc', [
    'generate g g > z b b~, z > mu+ mu- QED=1',
    'generate u g > a u',
    'add process u g > a u',
])
def test_process_command_prefix_is_rejected_at_parameter_review(proc):
    review = build_review({**DILEPTON_FORM, 'simulation.process': proc}, {}, {}, 51, check_physics=False)
    assert any('generate / add process' in err for err in review['errors'])


def test_particle_stage_does_not_require_analysis_fields_when_omitted():
    form = {k: v for k, v in DILEPTON_FORM.items() if not k.startswith('analysis.')}
    form['simulation.stage'] = 'particle'
    review = build_review(form, {}, {}, 51, check_physics=False)
    assert not any(k.startswith('analysis.') for k in review['missing'])
    assert not review['errors']


@pytest.mark.parametrize('cut', [
    {'observable': 'abs_charged_lepton_rapidity', 'maximum': 2.5, 'unit': 'GeV'},
    {'observable': 'dilepton_mass', 'minimum': 40},
])
def test_cut_normalization_reports_incompatible_or_missing_dimensional_units(cut):
    review = build_review({**DILEPTON_FORM, CUTS_FIELD: [cut]}, {}, {}, 51)

    assert review['values'][CUTS_FIELD] == [cut]
    assert any(error.startswith('cuts.0.range') for error in review['errors'])


@pytest.mark.parametrize('field', ['production.qcd_order', 'production.qed_order'])
@pytest.mark.parametrize('value', [0, 2])
def test_exact_and_maximum_orders_only_agree_at_zero(field, value):
    entered = {**DILEPTON_FORM, field: value}
    exact = {'mode': 'exact', 'value': value}
    review = build_review(entered, {field: exact}, {}, 51)

    if value == 0:
        assert not review['conflicts']
        assert review['request']['production'][field.removeprefix('production.')] == 0
    else:
        assert review['conflicts'][field]['form'] == value
        assert review['conflicts'][field]['text'] == exact


def test_cut_list_combines_distinct_observables_and_complementary_bounds():
    mass_floor = {'observable': 'dilepton_mass', 'minimum': 40, 'maximum': None, 'unit': 'GeV'}
    mass_ceiling = {'observable': 'dilepton_mass', 'minimum': None, 'maximum': 160, 'unit': 'GeV'}
    lepton_pt = {'observable': 'charged_lepton_pt', 'minimum': 25, 'unit': 'GeV'}
    lepton_eta = {'observable': 'abs_charged_lepton_eta', 'maximum': 2.5}
    entered = {**DILEPTON_FORM, CUTS_FIELD: [mass_floor, lepton_pt]}
    extracted = {CUTS_FIELD: [lepton_eta, mass_ceiling, lepton_pt]}

    review = build_review(entered, extracted, {}, 51)

    assert not review['errors'] and not review['conflicts']
    merged = review['values'][CUTS_FIELD]
    assert len(merged) == 3
    assert {cut['observable']: cut for cut in merged} == {
        'dilepton_mass': {**mass_floor, 'maximum': 160},
        'charged_lepton_pt': lepton_pt,
        'abs_charged_lepton_eta': {**lepton_eta, 'unit': 'dimensionless'},
    }
    assert review['request']['simulation']['generation']['cuts'] == merged
    assert entered[CUTS_FIELD][0]['maximum'] is None
    assert 'unit' not in extracted[CUTS_FIELD][0]


def test_cut_merge_preserves_explicit_parton_scope():
    cut = {'observable': 'hard_parton_lepton_delta_r', 'minimum': 0.2, 'unit': 'dimensionless'}
    scoped_cut = {**cut, 'parton_scope': 'all_hard_partons'}
    review = build_review({**DILEPTON_FORM, CUTS_FIELD: [cut]}, {CUTS_FIELD: [scoped_cut]}, {}, 51)

    assert not review['conflicts']
    assert review['values'][CUTS_FIELD] == [scoped_cut]


@pytest.mark.parametrize('check_physics', [False, True])
def test_cut_merge_does_not_hide_duplicates_in_a_source(check_physics):
    mass = {'observable': 'dilepton_mass', 'minimum': 40, 'unit': 'GeV'}
    lepton_pt = {'observable': 'charged_lepton_pt', 'minimum': 25, 'unit': 'GeV'}
    review = build_review({**DILEPTON_FORM, CUTS_FIELD: [lepton_pt]},
                          {CUTS_FIELD: [mass, mass]}, {}, 51, check_physics=check_physics)

    assert review['errors']


@pytest.mark.parametrize('empty_form', [False, True])
def test_explicit_no_cuts_conflicts_with_a_requested_cut(empty_form):
    cut = {'observable': 'dilepton_mass', 'minimum': 40, 'unit': 'GeV'}
    form, text = ([], [cut]) if empty_form else ([cut], [])
    review = build_review({**DILEPTON_FORM, CUTS_FIELD: form}, {CUTS_FIELD: text}, {}, 51)

    assert review['conflicts'][CUTS_FIELD]['form'] == form
    assert review['conflicts'][CUTS_FIELD]['text'] == text


def test_conflicting_cut_bounds_need_a_choice():
    minimum = {'observable': 'dilepton_mass', 'minimum': 120, 'unit': 'GeV'}
    maximum = {'observable': 'dilepton_mass', 'maximum': 100, 'unit': 'GeV'}
    review = build_review({**DILEPTON_FORM, CUTS_FIELD: [minimum]}, {CUTS_FIELD: [maximum]}, {}, 51)

    assert review['conflicts'][CUTS_FIELD]['form'] == [minimum]
    assert review['conflicts'][CUTS_FIELD]['text'] == [maximum]


def test_default_preview_shows_ufo_references_without_changing_the_review():
    entered = {**DILEPTON_FORM, 'simulation.sm_inputs': {'MT': 172.5}}
    effective = build_review(entered, {}, {}, 51, check_physics=False)
    preview = build_review(entered, {}, {}, 51, check_physics=False, include_reference_inputs=True)

    references = preview.pop('reference_sm_inputs')
    p_members = preview.pop('reference_p_members')
    assert references['MT'] == 172.76
    assert p_members == preview['values']['simulation.process']['multiparticles']['p']
    assert preview == effective
    assert preview['values']['simulation.sm_inputs'] == {'MT': 172.5}
    assert preview['sources']['simulation.sm_inputs'] == 'manual'

