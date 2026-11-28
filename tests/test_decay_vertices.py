import pytest

from nsbi_agent.checkers.gate2_spec import validate_spec
from nsbi_agent.checkers.contracts import IntentRequest


def check(process, flavour='U35'):
    request = IntentRequest(simulation={
        'process': process,
        'model': {'collection': 'official', 'flavour_scheme': flavour},
    })
    return validate_spec(request)


@pytest.mark.parametrize('wrong, corrected', [
    ('w+ > e+ vm', 'w+ > e+ ve'),
    ('w- > mu- vm', 'w- > mu- vm~'),
    ('z > e- mu+', 'z > e+ e-'),
])
def test_explicit_wrong_decay_is_rejected_from_selected_ufo(wrong, corrected):
    parent = wrong.split()[0]
    result = check(f'p p > {parent}{{T}} h, ({wrong} QED=1)')
    assert result.status == 'failed', result.model_dump()
    assert len(result.errors) == 1
    issue = result.errors[0]
    assert issue.code == 'DECAY_VERTEX_MISSING'
    assert wrong in issue.message and corrected in issue.message


def test_invalid_vertex_and_ambiguous_cut_are_reported_in_the_same_draft():
    req = IntentRequest(simulation={
        'process': 'p p > w+ z, w+ > e+ vm, z > e+ e-', 'model': {'collection':'official', 'flavour_scheme':'U35'},
        'generation': {'cuts':[{'observable':'boson_pt','particle':'z','minimum':40,'unit':'GeV'}]}})
    result = validate_spec(req)
    errors = {item.name: item.actual for item in result.checks if item.status == 'fail'}
    assert any(key.startswith('process.decay_vertices') for key in errors)
    assert 'e+ (2 occurrences)' in errors['cuts.boson_pt_target']
    assert 'clarify' in errors['cuts.boson_pt_target']


@pytest.mark.parametrize('process', [
    'p p > w+{T} w-{T}, w+ > e+ ve QED=1, w- > mu- vm~ QED=1',
    'w- > vm~ mu- QED=1',
    {'initial_state': ['w+'], 'final_state': ['ve', 'e+'], 'kind': 'decay'},
    'h > b b~',
])
def test_direct_decay_follows_crossing_and_ignores_daughter_order(process):
    result = check(process)
    assert not result.errors, result.model_dump()
    assert any(item.name.startswith('process.decay_vertices') and item.status == 'pass'
               for item in result.checks)


def test_flavour_general_ufo_keeps_its_off_diagonal_vertex():
    process = 'p p > w+ z, w+ > e+ vm QED=1'
    assert check(process, 'U35').status == 'failed'
    general = check(process, 'general')
    assert not general.errors
    assert any(item.name == 'process.decay_vertices.1' and item.status == 'pass'
               for item in general.checks)


def test_direct_resolved_decays_expose_external_legs_without_excusing_unknown_syntax():
    def review(process):
        return validate_spec(IntentRequest(simulation={'process': process, 'model': {'collection': 'official'},
                                                       'generation': {'beam_types': [1, 1]}}))
    result = review('u u~ > h z, (z > mu+ mu-) QED=1')
    assert result.data['external_process']['final_state'] == ['h', 'mu+', 'mu-']
    assert all(g['topic'] != 'process' for g in result.data['review_items'])
    for process in ('u u~ > h z, z > l+ l-', 'u u~ > h z, z > mu+ mu- SPECIAL=1'):
        assert 'external_process' not in review(process).data


def test_conserved_families_reject_a_wrong_neutrino_even_when_total_lepton_number_balances():
    wrong = 'u u > e+ vm mu+ vm d d'
    failed = check(wrong).checks
    assert {c.name for c in failed if c.status == 'fail'} == {
        'process.electron_lepton_number', 'process.muon_lepton_number'}
    assert not check('u u > e+ ve mu+ vm d d').errors
    assert not any(e.code == 'LEPTON_FLAVOUR_MISMATCH' for e in check(wrong, 'general').errors)


def test_lepton_number_in_direct_scattering_is_checked_against_the_ufo(monkeypatch):
    import nsbi_agent.checkers.gate2_spec as spec
    process = {'initial_state': ['u', 'u'], 'final_state': ['e+', 've', 'mu+', 'vm~', 'd', 'd']}
    assert any(e.code == 'LEPTON_NUMBER_MISMATCH' for e in check(process).errors)
    process['final_state'][3] = 'vm'
    assert not any(e.code == 'LEPTON_NUMBER_MISMATCH' for e in check(process).errors)
    # The same mismatch cannot prove an error when the selected theory violates L.
    process['final_state'][3] = 'vm~'
    monkeypatch.setattr(spec, 'tree_vertices', lambda *_: ({}, [('ve', 've', 'h')]))
    assert not any(e.code == 'LEPTON_NUMBER_MISMATCH' for e in check(process).errors)


@pytest.mark.parametrize('process', [
    'p p > w+ z, w+ > l+ vl',
    'p p > t t~, (t > w+ b, w+ > e+ ve)',
    'p p > z h, h > e+ ve vm',
    'p p > w+ z [QCD], w+ > e+ vm',
])
def test_vertex_coverage_with_nested_or_unresolved_syntax(process):
    result = check(process)
    assert result.status == 'needs_review', result.model_dump()
    vertices = [item for item in result.checks if item.name.startswith('process.decay_vertices')]
    assert len(vertices) == (2 if '(t >' in process else 0)
