import pytest

from nsbi_agent.physics.polarization import production_head
from nsbi_agent.workflow.parameters import build_review


BASE_FORM = {
    'simulation.model.collection': 'official',
    'simulation.model.restriction': 'full',
    'simulation.generation.beam_types': [1, 1],
    'production.qcd_order': 0,
    'production.qed_order': 2,
    'analysis.pair_pdg_ids': [-11, 13],
    'analysis.range_GeV': [0, 200],
}
POLARIZED_DECAY = (
    'p p > w+{T} w-{T}, (w+ > e+ ve QED=1), (w- > mu- vm~ QED=1)'
)


def test_confirmed_request_keeps_polarized_decays_and_explicit_frame():
    entered = BASE_FORM
    extracted = {'simulation.process': POLARIZED_DECAY, 'production.me_frame': [3, 4, 5, 6]}

    review = build_review(entered, extracted, {}, 701)

    assert not review['missing'] and not review['errors'] and not review['conflicts']
    assert review['values']['production.me_frame'] == [3, 4, 5, 6]
    assert review['request']['production']['me_frame'] == [3, 4, 5, 6]
    assert review['request']['simulation']['process'] == POLARIZED_DECAY


def test_flat_polarization_keeps_the_helicity_markers_and_checks_particle_names():
    entered = {**BASE_FORM, 'simulation.process': 'p p > z{t} a{+}', 'analysis.pair_pdg_ids': [23, 22]}
    review = build_review(entered, {}, {}, 701)
    assert not review['errors']
    assert review['request']['simulation']['process']['final_state'] == ['z{T}', 'a{+}']

    entered['simulation.process'] = 'p p > not_a_ufo_particle{0} a'
    review = build_review(entered, {}, {}, 701)
    assert any(error.startswith('process.particle.not_a_ufo_particle') for error in review['errors'])


def test_malformed_tag_is_an_error_even_in_a_complex_process():
    entered = {**BASE_FORM, 'simulation.process': POLARIZED_DECAY.replace('w+{T}', 'w+{transverse}')}
    review = build_review(entered, {}, {}, 701)
    assert any(error.startswith('process.polarization') for error in review['errors'])


@pytest.mark.parametrize('bad_frame', [[], [1, 1], [0, 2], [1, True], [1, -2], [1, '2'], [1, 31], '1,2'])
def test_matrix_element_frame_requires_distinct_positive_native_indices(bad_frame):
    entered = {**BASE_FORM, 'simulation.process': POLARIZED_DECAY, 'production.me_frame': bad_frame}
    review = build_review(entered, {}, {}, 701, check_physics=False)
    assert any(error.startswith('Polarization rest frame') for error in review['errors'])


def test_matrix_element_frame_indices_cannot_exceed_known_flat_process_legs():
    entered = {**BASE_FORM, 'simulation.process': 'p p > z{T} a', 'production.me_frame': [5]}
    review = build_review(entered, {}, {}, 701)
    assert any(error.startswith('production.me_frame.legs') for error in review['errors'])


def test_omitting_frame_preserves_unpolarized_request_shape():
    review = build_review({**BASE_FORM, 'simulation.process': 'p p > e+ e-', 'analysis.pair_pdg_ids': [11, -11]}, {}, {}, 701)
    assert not review['errors']
    assert 'production.me_frame' not in review['values']
    assert 'me_frame' not in review['request']['production']


def test_resolve_full_external_system_after_decays_and_reject_intermediate_slots():
    form = {**BASE_FORM, 'simulation.process': POLARIZED_DECAY, 'production.me_frame': [3, 4, 5, 6]}
    review = build_review(form, {'production.me_frame': 'all_final_state'}, {}, 701)
    assert not review['conflicts'] and not review['errors']
    for frame in ([5, 6, 7, 8], [3, 5]):
        result = build_review({**form, 'production.me_frame': frame}, {}, {}, 701)
        assert bool(result['errors']) == (frame == [5, 6, 7, 8])


def test_production_head_leaves_decay_chains_outside_polarization_comparison():
    assert production_head('p p > z{T} a{+,-} QCD <= 0 QED==2, (z > e+ e-)') == {
        'initial_state': ['p', 'p'],
        'final_state': ['z{T}', 'a{+,-}'],
    }
