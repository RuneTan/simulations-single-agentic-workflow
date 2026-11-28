"""Regressions at the confirmed request, native export, and independent checker boundaries."""
from pathlib import Path

import pytest

from nsbi_agent.physics.readers import parse_lha, read_run_card
from nsbi_agent.backend import backend_info
from nsbi_agent.physics.boson_cuts import render_boson_pt_hook
from nsbi_agent.checkers.gate3_card_rules import check_cuts, check_run
from nsbi_agent.models.catalog import load_catalog, reference_sm_inputs
from nsbi_agent.physics.decay_chain import external_legs, parse_decay_chain
from nsbi_agent.checkers.gate3_cards import validate_cards
from nsbi_agent.checkers.gate2_spec import flat_process, validate_spec
from nsbi_agent.checkers.contracts import Report
from nsbi_agent.checkers.contracts import CardValidationRequest, IntentRequest
from nsbi_agent.workflow import card_preparation as native
from nsbi_agent.workflow.parameters import _request, build_review
from test_verification_architecture import card_case, decay_card_case


def check(payload):
    return validate_cards(CardValidationRequest.model_validate(payload))


def spec(process, production=None, **simulation):
    return validate_spec(IntentRequest(simulation={'model': {'model_id': 'sm'}, 'process': process, **simulation},
                                       production=production or {}))


def generation(cuts=()):
    return {'beam_types': [1, 1], 'beam_energies_GeV': [6500, 6500], 'nevents': 20, 'seed': 71,
            'pdf': {'label': 'nn23lo1', 'set_id': 247000}, 'cuts': list(cuts)}


@pytest.mark.parametrize('prediction', ['sm_plus_linear', 'sm_plus_linear_and_dim6_squared'])
def test_native_combined_prediction_defers_linear_propagator_insertions(prediction):
    eft = {'prediction': prediction, 'propagator_corrections': 'linearized'}
    sim = {'model': {'collection': 'official'}, 'process': 'u u~ > z h', 'eft': eft}
    with pytest.raises(native.UnsupportedCards, match='NPprop'):
        native.process_commands(sim, {})
    eft['propagator_corrections'] = 'excluded'
    assert 'NPprop=0' in native.process_commands(sim, {})[0][0]


def test_me_frame_numbers_refer_to_in_place_decay_products():
    process = 'u u~ > z h, z > e- e+'
    for index, status in [(3, 'fail'), (5, 'pass')]:
        result = spec(process, {'me_frame': [index]})
        assert result.data['external_process']['final_state'] == ['e-', 'e+', 'h']
        assert next(c for c in result.checks if c.name == 'production.me_frame.rest_mass').status == status


@pytest.mark.parametrize(('process', 'outgoing'), [
    ('u u~ > z h z, h > b b~, z > e- e+, z > mu+ mu-', ('e-', 'e+', 'b', 'b~', 'mu+', 'mu-')),
    ('u u~ > z h z, z > e- e+', ('e-', 'e+', 'h', 'e-', 'e+')),
    ('u u~ > t t~, (t > w+ b, w+ > e+ ve), t~ > w- b~', ('e+', 've', 'b', 'w-', 'b~')),
])
def test_external_legs_preserve_parent_slots_across_branches(process, outgoing):
    assert external_legs(process) == (('u', 'u~'), outgoing)


@pytest.mark.parametrize('axis', ['QCD', 'QED'])
def test_official_unrestricted_orders_match_between_writer_and_checker(card_case, axis):
    payload = card_case()
    sim = payload['request']['simulation']
    sim.update(process='u u~ > t t~', eft={'contribution': 'sm', 'sm_higgs_loop_vertices': 'excluded'})
    sim['generation'].update(beam_types=[1, 1], beam_energies_GeV=[6500, 6500])
    run = Path(payload['artifacts']['run_card'])
    run.write_text(run.read_text().replace('0 = lpp', '1 = lpp').replace('125 = ebeam', '6500 = ebeam'))
    production = payload['request']['production'] = dict(qcd_order=None, qed_order=None)
    command, = native.process_commands(sim, production)[0]
    assert 'QCD' not in command and 'QED' not in command and 'NP=0' in command
    card = Path(payload['artifacts']['process_card'])
    model = card.read_text().splitlines()[0]
    for selector, status in [('', 'pass'), (' ' + axis + '=99', 'pass'), (' ' + axis + '=0', 'fail'),
                             (' ' + axis + '==2', 'fail')]:
        card.write_text(model + '\n' + command + selector + '\n')
        result = check(payload)
        assert next(c for c in result.checks if c.name == 'process_card.order.' + axis).status == status
    with pytest.raises(native.UnsupportedCards, match=axis):
        native.process_commands({**sim, 'process': f'u u~ > t t~ {axis}=1'}, production)


@pytest.mark.parametrize('axis', ['NP', 'NPprop', 'SMHLOOP'])
def test_decay_cannot_reopen_global_eft_axis(decay_card_case, axis):
    card = Path(decay_card_case['artifacts']['process_card'])
    production, decays = card.read_text().split(', (w-')
    card.write_text(production + ', (w-' + decays.replace(axis + '=0', axis + '=1', 1))
    result = check(decay_card_case)
    assert any(c.name.endswith('.order.' + axis) and c.status == 'fail' and '.decay.' in c.name
               for c in result.checks)


@pytest.mark.parametrize('observable,bound', [('photon_pt', 15), ('abs_photon_eta', 2.5)])
@pytest.mark.parametrize('outgoing,aliases,status', [
    (['a', 'a'], {}, 'succeeded'), (['gamma'], {'gamma': ['a']}, 'succeeded'),
    (['neutral'], {'neutral': ['a', 'z']}, 'needs_review'), (['e+', 'e-'], {}, 'failed'),
])
def test_photon_cuts_check_only_photon_slots(observable, bound, outgoing, aliases, status):
    bound_name = 'minimum' if observable == 'photon_pt' else 'maximum'
    gen = generation([{'observable': observable, bound_name: bound}])
    run = read_run_card(native.run_card_text(gen, {}, ()))
    process = flat_process({'initial_state': ['u', 'u~'], 'final_state': outgoing, 'multiparticles': aliases})
    report = Report('cuts')
    check_cuts(report, run, {'generation': gen, 'process': process}, {})
    assert report.result().status == status
    assert not any('lepton' in item['action'] for group in report.reviews.values() for item in group['examples'])


@pytest.mark.parametrize('last', ['z > mu+ mu- @1 QED=2', '(z > mu+ mu- QED=1) @1 QED<=2',
                                  'z > mu+ mu- QED=1 @ 1 QCD=2'])
def test_overall_decay_chain_orders_require_review(last):
    process = 'u u~ > z a, ' + last
    assert parse_decay_chain(process) is None
    assert spec(process).status == 'needs_review'
    assert parse_decay_chain('u u~ > z a, z > mu+ mu- QED=1 @1')[1][0].selectors == {'QED': (1, 'cap')}


def test_native_sm_distinguishes_absent_and_explicitly_unrestricted_orders(tmp_path):
    sim = {'model': {'model_id': 'sm'}, 'process': 'u u~ > t t~',
           'eft': {'contribution': 'sm', 'width_policy': 'fixed_ufo_defaults',
                   'coefficient_policy': 'zero_then_set', 'coefficients': {}},
           'stage': 'parton', 'generation': generation()}
    prod = _request({'production.qcd_order': None, 'production.qed_order': None})['production']
    assert native.process_commands(sim, {})[0] == ['generate u u~ > t t~']
    attempt = tmp_path / 'workspace with spaces\nand newline'
    request = {'simulation': sim, 'production': prod}
    files = native.prepare_confirmed(request, attempt)['artifacts']
    commands = (attempt / 'confirmed.mg5').read_text().splitlines()
    assert commands[1:] == ['generate u u~ > t t~ QCD=2 QED=2', 'output native_lo']
    assert '1 processes with 3 diagrams' in (attempt / 'confirmed-export.log').read_text()
    payload = {'request': request, 'artifacts': files}
    assert not check(payload).errors
    card = Path(files['process_card'])
    card.write_text(card.read_text().replace(' QCD=2 QED=2', ''))
    assert {c.name for c in check(payload).checks if c.status == 'fail'} == {
        'process_card.order.QCD', 'process_card.order.QED'}
    card.write_text(card.read_text().replace('> t t~', '> t t~ QCD=2 QED=2'))
    assert not check(payload).errors  # No SM four-leg tree has more than two powers.


@pytest.mark.parametrize('process,order', [
    ('u u~ > z a QED==2, z > mu+ mu-', 2),
    ('u u~ > z a, z > mu+ mu- QED==1', 2),
    ('u u~ > z a, z > mu+ mu-', {'mode': 'exact', 'value': 2}),
])
def test_exact_chain_order_blocked_at_confirmation_and_native_export(process, order):
    sim = {'model': {'model_id': 'sm'}, 'process': process, 'eft': {'contribution': 'sm'}}
    with pytest.raises(native.UnsupportedCards, match='2.9.27.*nonzero exact'):
        native.process_commands(sim, {'qed_order': order})
    review = build_review({'simulation.process': process, 'simulation.model.restriction': 'full',
                           'simulation.generation.beam_types': [1, 1], 'production.qcd_order': 0,
                           'production.qed_order': order, 'analysis.plot_request': 'Muon pT'}, {}, {}, 71)
    assert any('2.9.27' in msg and 'nonzero exact' in msg for msg in review['errors'])


def test_direct_native_export_rejects_squared_order_before_starting_mg5(tmp_path):
    with pytest.raises(native.UnsupportedCards, match='2.9.27'):
        native.export_process({'model_id': 'sm'}, ['generate u u~ > z a, z > mu+ mu- QED==1'],
                              tmp_path, 'native_lo')
    assert not (tmp_path / 'confirmed.mg5').exists()


@pytest.mark.parametrize('eft', [{'contribution': 'propagator_interference'},
                                 {'prediction': 'sm_plus_linear', 'propagator_corrections': 'linearized'}])
def test_linear_propagator_switch_comes_from_confirmed_eft(card_case, eft):
    payload = card_case()
    catalog, _ = load_catalog('SMEFTsim_U35_MwScheme_UFO', '3.0.2', 'official')
    sim = {**payload['request']['simulation'], 'eft': {**eft, 'coefficients': {}, 'cutoff_GeV': 1000}}
    text = Path(payload['artifacts']['param_card']).read_text()
    row = catalog['parameters']['linearPropCorrections']
    coord = row['block'], tuple(row['code'])
    assert parse_lha(native.parameter_text(text, catalog, sim))[coord] == 1
    del catalog['parameters']['linearPropCorrections']
    with pytest.raises(native.UnsupportedCards, match='linearPropCorrections'):
        native.parameter_text(text, catalog, sim)


@pytest.mark.parametrize('directory', ['../escape', 'sub/process', '-f', 'two words', 'safe\nquit',
                                       '/absolute', 'auto', 'standalone'])
def test_output_requires_a_safe_single_component(tmp_path, directory):
    with pytest.raises(native.UnsupportedCards, match='directory'):
        native.export_process({'model_id': 'sm'}, ['generate u u~ > t t~'], tmp_path, directory)
    assert not (tmp_path / 'confirmed.mg5').exists()


@pytest.mark.parametrize('path', ['UFO path', 'UFO\nquit'])
def test_ufo_path_whitespace_cannot_enter_import_command(tmp_path, monkeypatch, path):
    monkeypatch.setattr(native, 'inspect_local_model', lambda *a, **kw: {'ufo_path': path})
    with pytest.raises(native.UnsupportedCards, match='UFO'):
        native.export_process({'model_id': 'sm'}, ['generate u u~ > t t~'], tmp_path, 'native_lo')
    assert not (tmp_path / 'confirmed.mg5').exists()


def test_confirmed_dynamic_scales_round_trip_and_check_per_beam_overrides():
    production = _request(dict.fromkeys(('production.renormalization_scale_GeV',
                                         'production.factorization_scale_GeV')))['production']
    assert production == {'renormalization_scale_GeV': None, 'factorization_scale_GeV': None}
    assert spec('u u~ > t t~', production).status == 'succeeded'
    gen = generation()
    run = read_run_card(native.run_card_text(gen, production, ()))
    assert run['fixed_ren_scale'] is run['fixed_fac_scale'] is False
    for override in ({}, {'fixed_ren_scale': True}, {'fixed_fac_scale': True}, {'fixed_fac_scale2': True}):
        report = Report('scales')
        check_run(report, {**run, **override}, {'generation': gen, 'production': production})
        assert bool(report.errors) == bool(override)
    report = Report('scales')
    check_run(report, {**run, 'fixed_fac_scale1': True}, {'generation': gen, 'production': {}})
    assert report.result().status == 'succeeded'


def test_boson_cut_requires_the_installed_hook_in_both_phases(card_case, tmp_path):
    payload = card_case()
    cut = {'observable': 'boson_pt', 'particle': 'z', 'minimum': 125, 'maximum': 200, 'unit': 'GeV'}
    sim = payload['request']['simulation']
    sim['process'] = 'e- e+ > z a'
    sim['generation']['cuts'] = [cut]
    root = tmp_path / 'process'
    cards = root / 'Cards'
    cards.mkdir(parents=True)
    source = Path(payload['artifacts']['process_card'])
    card = cards / 'proc_card_mg5.dat'
    card.write_text(source.read_text().replace('> mu- mu+', '> z a'))
    payload['artifacts']['process_card'] = str(card)
    assert check(payload).status == 'needs_review'
    stock = (Path(backend_info()['path']) / 'Template/LO/SubProcesses/dummy_fct.f').read_text()
    hook = root / 'SubProcesses/dummy_fct.f'
    hook.parent.mkdir()
    installed = render_boson_pt_hook(stock, {'z': ((23,), 125, 200)})
    for wrong in (stock, installed.replace('.eq.23', '.eq.22'), installed.replace('1.2500', '1.3500')):
        hook.write_text(wrong)
        assert check(payload).status == 'failed'
    hook.write_text(installed)
    assert check(payload).status == 'succeeded'

    # The running workflow checks frozen cards against a banner in Events/<run>/.
    source.write_text(card.read_text())
    payload['artifacts']['process_card'] = str(source)
    banner = root / 'Events/run_01/run_01_tag_1_banner.txt'
    banner.parent.mkdir(parents=True)
    tags = {'process_card': 'mg5proccard', 'param_card': 'slha', 'run_card': 'mgruncard'}
    banner.write_text(''.join(f'<{tag}>\n{Path(payload["artifacts"][role]).read_text()}\n</{tag}>\n'
                              for role, tag in tags.items()))
    payload.update(phase='run_record')
    payload['artifacts']['banner'] = str(banner)
    result = check(payload)
    assert result.status == 'succeeded' and any(a['role'] == 'dummy_cuts' for a in result.artifacts)
    hook.unlink()
    assert check(payload).status == 'needs_review'


def test_implicit_builtin_restriction_and_free_input_readback(tmp_path):
    catalog, _ = load_catalog('sm', '2.9.27', 'builtin')
    implicit = reference_sm_inputs(catalog)
    assert implicit == reference_sm_inputs(catalog, 'default') and implicit['Me'] == implicit['MC'] == 0
    assert reference_sm_inputs(catalog, 'full')['Me'] > 0
    cut = {'observable': 'boson_pt', 'particle': 'z', 'minimum': 60, 'unit': 'GeV'}
    sim = {'model': {'model_id': 'sm'}, 'process': 'u u~ > z a', 'eft': {'contribution': 'sm', 'coefficients': {},
           'coefficient_policy': 'zero_then_set', 'width_policy': 'fixed_ufo_defaults'},
           'stage': 'parton', 'generation': generation([cut])}
    request = {'simulation': sim}
    assert spec(sim['process']).data['sm_inputs'] == implicit
    files = native.prepare_confirmed(request, tmp_path)['artifacts']
    result = check({'request': request, 'artifacts': files})
    assert any(c.name == 'cuts.boson_pt_hook' and c.status == 'pass' for c in result.checks)
    param = Path(files['param_card'])
    lines = param.read_text().splitlines()
    for name in ('Gf', 'aS'):
        text = '\n'.join(line for line in lines if '# ' + name not in line) + '\n'
        param.write_text(text)
        result = check({'request': request, 'artifacts': files})
        items = {e['item'] for topic in result.data['review_items'] for e in topic['examples']}
        assert 'param_card.' + name in items and 'param_card.Me' not in items
        with pytest.raises(native.UnsupportedCards, match='SLHA coordinate'):
            native.parameter_text(text, catalog, sim)


def test_reversal_checks_the_pdf_on_the_actual_beam():
    gen = {**generation(), 'beam_types': [0, 1]}
    assert spec('e- u > e- u', generation=gen).status == 'succeeded'
    result = spec('e- u > e- u', generation={**gen, 'reverse_beams': True})
    assert [error.code for error in result.errors] == ['BEAM_PDF_MISMATCH']
    assert 'reversed.2' in result.errors[0].message


@pytest.mark.parametrize('leg,restriction,sm_inputs,status', [
    ('g', 'full', {}, 'failed'), ('a', 'full', {}, 'failed'), ('ve~', 'full', {}, 'failed'),
    ('u', 'full', {}, 'failed'), ('c~', 'default', {}, 'failed'), ('e-', None, {}, 'failed'),
    ('e-', 'full', {}, 'succeeded'), ('mu+', 'full', {'MM': 0}, 'failed'), ('t~', 'default', {}, 'succeeded'),
    ('w+', 'default', {}, 'succeeded'),
])
def test_single_leg_frame_uses_effective_ufo_mass(leg, restriction, sm_inputs, status):
    model = {'model_id': 'sm', 'restriction': restriction}
    result = spec(f'{leg} z > {leg} z', {'me_frame': [1]}, model=model, sm_inputs=sm_inputs)
    assert result.status == status
    assert any(c.name == 'production.me_frame.rest_mass' for c in result.checks)


def test_single_leg_frame_with_mixed_mass_alias_needs_review():
    process = {'initial_state': ['u', 'u~'], 'final_state': ['neutral', 'a'],
               'multiparticles': {'neutral': ['a', 'z']}}
    assert spec(process, {'me_frame': [3]}).status == 'needs_review'


@pytest.mark.parametrize('scope,status', [('all_hard_partons', 'failed'), (None, 'failed'),
                                          ('native_jets', 'succeeded')])
def test_top_is_outside_native_jet_cuts_even_at_maxjetflavor_five(scope, status):
    cut = {'observable': 'hard_parton_pt', 'minimum': 25, 'unit': 'GeV'}
    if scope:
        cut['parton_scope'] = scope
    result = spec('g g > t t~ g', {'maxjetflavor': 5}, generation=generation([cut]))
    assert result.status == status
    if status == 'failed':
        assert any(e.code == 'CUT_SCOPE_CONFLICT' and "'t'" in e.message for e in result.errors)


@pytest.mark.parametrize('stage,shower,status', [
    ('parton', {}, 'succeeded'), ('parton', {'decays': ['15:onMode = off']}, 'failed'),
    ('nlo', {}, 'failed'), ('particle', {'decays': ['15:mayDecay = on'], 'seed': 7}, 'succeeded'),
    ('particle', {'decays': ['15:mayDecay = on\nRandom:seed = 1']}, 'failed'),
    ('particle', {'decays': ['Tune:pp = 14']}, 'failed'), ('particle', {'seed': 0}, 'failed'),
    ('particle', {'decays': ['23:onIfMatch = off']}, 'failed'),
    ('particle', {'decays': ['23:onIfAny = 11-13']}, 'failed'),
    ('particle', {'decays': ['23:onMode = 3', '23:onIfMatch = 11 -11']}, 'succeeded'),
    ('particle', {'tune': 14}, 'failed'), ('particle', [], 'failed'),
])
def test_nonform_stage_and_shower_settings(stage, shower, status):
    assert spec('u u~ > t t~', stage=stage, shower=shower).status == status
