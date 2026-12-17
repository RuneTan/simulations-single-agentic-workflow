import pytest

from nsbi_agent.checkers.gate2_spec import BUILTIN_PDF_SET_IDS, validate_spec
from nsbi_agent.checkers.contracts import IntentRequest
from nsbi_agent.workflow.parameters import build_review


def check(process, beams, pdf='nn23lo1'):
    return validate_spec(IntentRequest(simulation={
        'process': process,
        'model': {'collection': 'official', 'flavour_scheme': 'U35'},
        'generation': {
            'beam_types': beams,
            'pdf': {'label': pdf, 'set_id': BUILTIN_PDF_SET_IDS.get(pdf, 247000)} if pdf else None,
        },
    }))


@pytest.mark.parametrize('process,beams,pdf,wrong_legs', [
    ('e+ e- > e+ e-', [1, 1], 'nn23lo1', ('1', '2')),
    ('mu+ mu- > e+ e-', [1, -1], 'lhapdf', ('1', '2')),
    ('u e- > u e-', [0, 1], 'nn23lo1', ('2',)),
    ('e+ e- > z h QED=2, z > mu- mu+ QED=1', [1, 1], 'nn23lo1', ('1', '2')),
    ('u a > u a', [1, 1], 'cteq6l1', ('2',)),
    ('t g > t g', [1, 1], 'nn23lo1', ('1',)),
    ('u u~ > b b~', [3, 1], 'nn23lo1', ('1',)),
    ({
        'initial_state': ['charged', 'u'],
        'final_state': ['e-', 'u'],
        'multiparticles': {'charged': ['e-', 'mu-']},
    }, [1, 1], 'nn23lo1', ('1',)),
])
def test_incoming_particles_unsupported_by_selected_beam_are_rejected(process, beams, pdf, wrong_legs):
    result = check(process, beams, pdf)
    errors = [error for error in result.errors if error.code == 'BEAM_PDF_MISMATCH']
    assert result.status == 'failed', result.model_dump()
    assert [error.message.split(':', 1)[0] for error in errors] == [
        f'process.beam_partons.{leg}' for leg in wrong_legs]
    assert all(pdf in error.message or 'photon flux' in error.message for error in errors)


@pytest.mark.parametrize('process,beams,pdf', [
    ('e+ e- > e+ e-', [0, 0], None),
    ('e+ e- > e+ e-', [0, 0], 'nn23lo1'),
    ('e- u > u e-', [0, 1], 'nn23lo1'),
    ('u e- > u e-', [-1, 0], 'cteq6l1'),
    ('u u~ > e+ e-', [1, -1], 'nn23lo1'),
    ('u a > u a', [1, 1], 'nn23lo1'),
    ('a a > e+ e-', [3, 4], None),
    ('a a > e+ e-', [2, 1], 'lhapdf'),
    ('u u~ > e+ e-', [0, 0], None),
    ('e+ e- > e+ e-', [9, 9], None),
    ('z > e+ e-', [0, 0], None),
    ('u d~ > w+ z, (w+ > e+ ve QED=1), (z > mu+ mu- QED=1)', [1, 1], 'nn23lo1'),
])
def test_compatible_fixed_energy_hadron_photon_and_decay_inputs(process, beams, pdf):
    result = check(process, beams, pdf)
    assert not result.errors, result.model_dump()


def test_explicit_mixed_alias_needs_review_rather_than_assuming_all_subprocesses_contribute():
    result = check({
        'initial_state': ['mixed', 'u~'],
        'final_state': ['e+', 'e-'],
        'multiparticles': {'mixed': ['u', 'e-']},
    }, [1, 1])
    assert result.status == 'needs_review', result.model_dump()
    review = next(group for group in result.data['review_items'] if group['topic'] == 'process')
    support = next(item for item in review['examples'] if item['item'] == 'process.beam_partons.1')
    assert 'unsupported members' in support['value']


def test_form_cannot_confirm_incompatible_hard_legs_under_prefilled_proton_beams():
    fixed = {
        'simulation.model.restriction': 'full',
        'simulation.generation.beam_types': [1, 1],
        'simulation.generation.pdf': {'label': 'nn23lo1', 'set_id': 247000},
        'production.qcd_order': 0,
        'production.qed_order': 2,
    }

    invalid = build_review(fixed, {'simulation.process': 'e+ e- > e+ e-'}, {}, 701)
    assert not invalid['missing'] and not invalid['conflicts']
    assert len(invalid['errors']) == 2 and all(
        'process.beam_partons.' in row and 'nn23lo1' in row for row in invalid['errors'])

    repaired = build_review(fixed, {'simulation.process': 'p p > e+ e-'}, {}, 701)
    assert not repaired['missing'] and not repaired['errors'] and not repaired['conflicts']
    assert repaired['request']['simulation']['generation']['beam_types'] == [1, 1]
    assert repaired['request']['simulation']['generation']['pdf'] == fixed['simulation.generation.pdf']
