"""Positive cases, changed intent, tampered evidence, and honest coverage boundaries."""
import copy
import json
from pathlib import Path
import subprocess

import pytest

from nsbi_agent import backend
from nsbi_agent.models.catalog import load_catalog
from nsbi_agent.checkers.contracts import EnvironmentRequest
from nsbi_agent.checkers.graph_entry import run_spec_graph
from nsbi_agent.checkers.gate3_cards import validate_cards
from nsbi_agent.checkers.gate1_environment import PROJECT_ROOT, inspect_environment
from nsbi_agent.checkers.gate2_spec import validate_spec
from nsbi_agent.checkers.contracts import CardValidationRequest, IntentRequest


def check(payload):
    return validate_spec(IntentRequest.model_validate(payload))


def test_inventory_does_not_require_tutorial_version_assertions():
    result = inspect_environment(EnvironmentRequest(package_names=['six'], backend_names=['madgraph']))
    assert result.status == 'succeeded'
    assert result.data['packages']['six']['version'] == '1.17.0'
    assert result.data['backends']['madgraph']['version'] == '2.9.27'
    assert result.data['tool_number'] == 1


@pytest.mark.parametrize('flavour', ['general', 'U35', 'MFV', 'top', 'topU3l'])
@pytest.mark.parametrize('ew', ['MwScheme', 'alphaScheme'])
def test_all_variants_expose_catalog_and_zero_sm_point(flavour, ew):
    model = {'collection': 'official', 'flavour_scheme': flavour, 'ew_input_scheme': ew}
    result = check({'simulation': {'process': 'e- e+ > mu- mu+', 'model': model}})
    assert result.status == 'succeeded', result.model_dump()
    assert result.data['baseline']['contribution'] == 'sm'
    assert not any(result.data['baseline']['coefficients'].values())
    assert result.data['generation'] == {}  # no fabricated seeds/beams/cuts
    assert result.data['missing_execution_settings']
    catalog, _ = load_catalog(f'SMEFTsim_{flavour}_{ew}_UFO', '3.0.2', 'official')
    assert len(result.data['baseline']['coefficients']) == sum(r['block'] in {'SMEFT','SMEFTCPV','SMEFTFV'} for r in catalog['parameters'].values())


@pytest.mark.parametrize('edit', [
    {'process': 'p p > z, z > e- e+'},
    {'generation': {'custom_cut': 'user defined'}}, {'model': {'family': 'other'}},
    {'eft': {'contribution': 'custom_interference'}},
])
def test_unimplemented_intent_is_preserved_and_not_declared_unphysical(edit):
    payload = {'simulation': {'process': 'h > b b~', **edit}}
    result = check(payload)
    assert result.status == ('succeeded' if 'generation' in edit else 'needs_review'), result.model_dump()
    assert result.data['original_request'] == payload
    assert not result.errors


@pytest.mark.parametrize('edit', [
    {'stage': 'nlo'},
    {'sm_inputs': {'MW': 100.0}}, {'sm_inputs': {'Me': -1.0}},
    {'eft': {'contribution': 'sm', 'coefficients': {'cHbox': 1.0}}},
    {'eft': {'coefficients': {'missingCoefficient': 1.0}}},
    {'eft': {'cutoff_GeV': True}}, {'generation': {'nevents': True}},
    {'model': {'model_id': 'SMEFTsim_U35_MwScheme_UFO', 'flavour_scheme': 'general'}},
])
def test_known_contradictions_are_failures(edit):
    assert check({'simulation': {'process': 'h > b b~', **edit}}).status == 'failed'


def test_reweight_points_reset_and_analysis_does_not_change_simulation():
    payload = {'simulation': {'process': 'h > b b~', 'eft': {'contribution': 'interference', 'coefficients': {'cHbox': 2.0}},
                             'reweighting': [{'weight_id': 'sm', 'coefficients': {}},
                                            {'weight_id': 'p2', 'contribution': 'interference', 'coefficients': {'cHW': 3.0}}]},
               'analysis': {'observable': 'm_bb', 'bins': 20}}
    result = check(payload)
    assert result.status == 'succeeded' and not result.errors
    assert result.data['reweighting'][0]['coefficients']['cHbox'] == 0
    assert result.data['reweighting'][1]['coefficients']['cHbox'] == 0
    changed = copy.deepcopy(payload)
    changed['analysis']['bins'] = 30
    assert check(changed).data['intent_sha256'] != result.data['intent_sha256']
    assert run_spec_graph(IntentRequest.model_validate(payload)).model_dump() == result.model_dump()


@pytest.fixture
def card_case(tmp_path):
    """Agent-like file production in arbitrary paths. No archived writer is imported."""
    def make(flavour='U35', ew='MwScheme', mass=0.0, cut=None):
        model = {'collection': 'official', 'flavour_scheme': flavour, 'ew_input_scheme': ew, 'restriction': 'full'}
        model_id = f'SMEFTsim_{flavour}_{ew}_UFO'
        catalog, _ = load_catalog(model_id, '3.0.2', 'official')
        root = tmp_path / (flavour + ew + str(mass)); root.mkdir(exist_ok=True)
        params, blocks = [], {}
        for name, row in catalog['parameters'].items():
            block, code = row['block'], row['code']
            value = 0.0 if block in {'SMEFT', 'SMEFTCPV', 'SMEFTFV'} else row['ufo_default']
            if name == 'MMU': value = mass
            if block == 'DECAY': params.append(f'DECAY {code[0]} {value}')
            else: blocks.setdefault(block, []).append(' '.join(map(str, [*code, value])) + ' # ' + name)
        for block, rows in blocks.items(): params.extend(['BLOCK ' + block, *rows])
        param = root / 'parameters.txt'; param.write_text('\n'.join(params) + '\n')
        run = root / 'settings.any'; run.write_text('''1000 = nevents
7 = iseed
0 = lpp1
0 = lpp2
125 = ebeam1
125 = ebeam2
0 = ptl
-1 = ptlmax
0 = etalmin
-1 = etal
0 = mmll
-1 = mmllmax
''')
        reference = json.loads((PROJECT_ROOT/'src/nsbi_agent/data/run_card_lo.json').read_text())
        already = {'ptl', 'ptlmax', 'etalmin', 'etal', 'mmll', 'mmllmax'}
        with run.open('a') as stream:
            for key in reference['cut_parameters']:
                if key not in already and key in reference['defaults']: stream.write(repr(reference['defaults'][key]) + ' = ' + key + '\n')
        process = root / 'arbitrary_process.txt'
        ufo = PROJECT_ROOT / 'models/smeftsim/official/3.0.2' / model_id
        process.write_text(f'import model {ufo}-full\ngenerate e- e+ > mu- mu+ SMHLOOP=0 NP=0 NPprop=0\noutput elsewhere\n')
        simulation = {'model': model, 'process': 'e- e+ > mu- mu+', 'sm_inputs': {'MMU': mass},
                      'generation': {'nevents': 1000, 'seed': 7, 'beam_energies_GeV': [125.0, 125.0], 'beam_types': [0, 0], 'cuts': []}}
        if cut:
            simulation['generation']['cuts'] = [cut]
            run.write_text(run.read_text().replace('-1 = etal', '2.5 = etal'))
        payload = {'request': {'simulation': simulation}, 'artifacts': {'param_card': str(param), 'run_card': str(run), 'process_card': str(process)}}
        return payload
    return make


def validate(payload):
    return validate_cards(CardValidationRequest.model_validate(payload))


@pytest.mark.parametrize('flavour', ['general', 'U35', 'MFV', 'top', 'topU3l'])
@pytest.mark.parametrize('ew', ['MwScheme', 'alphaScheme'])
def test_cards_need_no_writer_manifest_and_allow_lepton_beams(card_case, flavour, ew):
    result = validate(card_case(flavour, ew))
    assert result.status == 'succeeded', result.model_dump()
    assert result.data['tool_number'] == 3
    assert all('card_bundles' not in a['path'] for a in result.artifacts)


@pytest.mark.parametrize('change', ['parameter', 'events', 'process', 'fingerprint', 'extra_process', 'duplicate_run'])
def test_actual_evidence_changes_are_caught(card_case, change):
    payload = card_case()
    if change == 'fingerprint': payload['expected_intent_sha256'] = '0' * 64
    elif change == 'parameter':
        f = Path(payload['artifacts']['param_card']); f.write_text(f.read_text().replace('13 0.0 # MMU', '13 1.0 # MMU'))
    elif change in {'events', 'duplicate_run'}:
        f = Path(payload['artifacts']['run_card']); f.write_text(f.read_text().replace('1000 = nevents', '2000 = nevents') if change == 'events' else f.read_text() + '2000 = nevents\n')
    else:
        f = Path(payload['artifacts']['process_card'])
        f.write_text(f.read_text().replace('> mu- mu+', '> e- e+') if change == 'process' else f.read_text() + 'add process h > b b~\n')
    assert validate(payload).status == 'failed'


@pytest.fixture
def decay_card_case(card_case):
    payload = card_case()
    process_card = Path(payload['artifacts']['process_card'])
    run_card = Path(payload['artifacts']['run_card'])
    process = 'e- e+ > w+{T} w-{T}, w+ > e+ ve QED=1 QCD=0, w- > mu- vm~ QED=1'
    native = (
        'e- e+ > w+{T} w-{T} QCD=0 QED=2 SMHLOOP=0 NP=0 NPprop=0, '
        '(w- > vm~ mu- QED<=1 NP=0 NPprop=0 SMHLOOP=0), (w+ > ve e+ QED=1 QCD==0 NP=0 NPprop=0 SMHLOOP=0)'
    )
    payload['request']['simulation']['process'] = process
    payload['request']['production'] = {'qcd_order': 0, 'qed_order': 2, 'me_frame': [3, 4, 5, 6]}
    process_card.write_text(process_card.read_text().replace(
        'e- e+ > mu- mu+ SMHLOOP=0 NP=0 NPprop=0', native))
    run_card.write_text(run_card.read_text() + '3, 4, 5, 6 = me_frame\n')
    return payload


@pytest.mark.parametrize(('change', 'item'), [
    (None, None),
    (('ve e+', 'vm e+'), 'process_card.decay_legs'),
    (('vm~ mu-', 'vm mu-'), 'process_card.decay_legs'),
    ((', (w+ > ve e+ QED=1 QCD==0 NP=0 NPprop=0 SMHLOOP=0)', ''), 'process_card.decay_legs'),
    (('QED=1 QCD==0', 'QED==1 QCD==0'), 'process_card.decay.1.order.QED'),
    (('QED=1 QCD==0', 'QED=1 QED^2==0 QCD==0'), 'process_card.decay.1.order.QED'),
    (('QED=1 QCD==0', 'QCD==0'), 'process_card.decay.1.order.QED'),
    (('w+{T} w-{T}', 'w+{0} w-{T}'), 'process_card.production.final_state'),
])
def test_confirmed_decay_card_matches_each_explicit_clause(decay_card_case, change, item):
    process_card = Path(decay_card_case['artifacts']['process_card'])
    if change:
        process_card.write_text(process_card.read_text().replace(*change))
    result = validate(decay_card_case)
    if item is None:
        assert not result.errors, result.model_dump()
        assert any(check.name == 'process_card.decay_legs' and check.status == 'pass'
                   for check in result.checks)
    else:
        assert result.status == 'failed' and result.data['spec_status'] != 'failed', result.model_dump()
        assert any(error.code == 'DECAY_CARD_MISMATCH' and error.message.startswith(item + ':')
                   for error in result.errors), result.model_dump()


def test_reordered_decay_legs_defer_binding_of_partial_me_frame(decay_card_case):
    run_card = Path(decay_card_case['artifacts']['run_card'])
    run_card.write_text(run_card.read_text().replace('3, 4, 5, 6 = me_frame', '3 = me_frame'))
    decay_card_case['request']['production']['me_frame'] = [3]
    result = validate(decay_card_case)
    assert result.status == 'needs_review' and not result.errors
    assert any(example['item'] == 'process_card.decay_frame_binding'
               for topic in result.data['review_items'] for example in topic['examples'])


def test_nested_decays_check_the_confirmed_production_orders(decay_card_case):
    process = 'e- e+ > t t~, (t > w+ b, w+ > e+ ve), t~ > w- b~'
    decay_card_case['request']['simulation']['process'] = process
    path = Path(decay_card_case['artifacts']['process_card'])
    lines = path.read_text().splitlines()
    path.write_text(lines[0] + '\ngenerate ' + process + '\n')
    result = validate(decay_card_case)
    assert result.status == 'failed'
    assert {item.name for item in result.checks if item.status == 'fail'} >= {
        'process_card.order.QCD', 'process_card.order.QED'}


@pytest.mark.parametrize('mass,observable,expected', [
    (0.0, 'abs_charged_lepton_eta', 'succeeded'),
    (0.105, 'abs_charged_lepton_eta', 'failed'),
    (0.105, 'abs_charged_lepton_rapidity', 'succeeded'),
    (20.0, 'abs_charged_lepton_rapidity', 'succeeded'),
    (20.001, 'abs_charged_lepton_rapidity', 'failed'),
])
def test_native_eta_y_and_heavy_cut_boundary(card_case, mass, observable, expected):
    payload = card_case(mass=mass, cut={'observable': observable, 'minimum': None, 'maximum': 2.5, 'unit': 'dimensionless'})
    result = validate(payload)
    assert result.status == expected, result.model_dump()


def test_heavy_muon_without_a_requested_cut_remains_allowed(card_case):
    assert validate(card_case(mass=21.0)).status == 'succeeded'


@pytest.mark.parametrize(('change', 'status', 'check'), [
    (None, 'succeeded', None),
    ('ptj', 'failed', 'cuts.native.ptj'),
    ('etaj', 'failed', 'cuts.native.etaj'),
    ('drjj', 'failed', 'cuts.native.drjj'),
    ('flavour', 'failed', 'cuts.parton_legs'),
    ('merging', 'needs_review', 'cuts.parton_merging'),
])
def test_native_parton_cuts_match_requested_ranges_and_eligible_legs(card_case, change, status, check):
    payload = card_case()
    request = payload['request']
    process = 'e- e+ > z d d~'
    request['simulation']['process'] = process
    request['simulation']['generation']['cuts'] = [
        {'observable': 'hard_parton_pt', 'minimum': 15.0, 'unit': 'GeV'},
        {'observable': 'abs_hard_parton_rapidity', 'maximum': 5.5, 'unit': 'dimensionless'},
        {'observable': 'hard_parton_pair_delta_r', 'minimum': 0.2, 'unit': 'dimensionless'},
    ]
    process_path = Path(payload['artifacts']['process_card'])
    process_path.write_text(process_path.read_text().replace('e- e+ > mu- mu+', process))
    run_path = Path(payload['artifacts']['run_card'])
    settings = run_path.read_text()
    for old, new, field in [('0.0', '15.0', 'ptj'), ('-1.0', '5.5', 'etaj'), ('0.0', '0.2', 'drjj')]:
        if change != field:
            settings = settings.replace(f'{old} = {field}\n', f'{new} = {field}\n')
    if change == 'merging':
        settings = settings.replace('0.0 = xqcut\n', '20.0 = xqcut\n')
    max_flavour = 0 if change == 'flavour' else 4
    run_path.write_text(settings + f'{max_flavour} = maxjetflavor\n')
    result = validate(payload)
    assert result.status == status, result.model_dump()
    if check and status == 'failed':
        assert any(entry.name == check and entry.status == 'fail' for entry in result.checks)
    elif check:
        assert any(example['item'] == check for item in result.data['review_items'] for example in item['examples'])


@pytest.mark.parametrize('change', ['version', 'missing_param', 'reweight', 'missing_banner', 'additional_cut'])
def test_incomplete_evidence_is_unverified(card_case, change):
    payload = card_case()
    if change == 'version': payload['backend_version'] = 'other'
    elif change == 'missing_param':
        f = Path(payload['artifacts']['param_card']); f.write_text(f.read_text().replace('13 0.0 # MMU', ''))
    elif change == 'reweight': payload['request']['simulation']['reweighting'] = [{'weight_id': 'sm'}]
    elif change == 'additional_cut':
        f = Path(payload['artifacts']['run_card']); f.write_text(f.read_text().replace('0.0 = ptj\n', '10.0 = ptj\n'))
    else: payload['phase'] = 'run_record'
    assert validate(payload).status == 'needs_review'


def test_banner_readback_checks_configuration_without_claiming_events(card_case):
    payload = card_case()
    paths = payload['artifacts']
    banner = Path(paths['run_card']).parent / 'record.txt'
    banner.write_text(''.join(f'<{tag}>\n{Path(paths[key]).read_text()}\n</{tag}>' for key, tag in [('param_card', 'slha'), ('run_card', 'mgruncard'), ('process_card', 'mg5proccard')]))
    paths['banner'] = str(banner); payload['phase'] = 'run_record'
    result = validate(payload)
    assert result.status == 'succeeded' and result.data['recorded_configuration_present']
    banner.write_text(banner.read_text().replace('1000 = nevents', '2000 = nevents'))
    assert validate(payload).status == 'failed'


def test_symlink_evidence_is_not_followed(card_case):
    payload = card_case()
    source = Path(payload['artifacts']['run_card']); alias = source.with_name('alias'); alias.symlink_to(source)
    payload['artifacts']['run_card'] = str(alias)
    assert validate(payload).status == 'failed'


@pytest.mark.parametrize('change', ['auto_width', 'repeated_block', 'implicit_cut'])
def test_native_syntax_or_defaults_outside_coverage_remain_unverified(card_case, change):
    payload = card_case()
    if change == 'implicit_cut':
        f = Path(payload['artifacts']['run_card']); f.write_text(f.read_text().replace('0.0 = drll\n', ''))
    else:
        f = Path(payload['artifacts']['param_card'])
        if change == 'auto_width':
            lines = f.read_text().splitlines(); lines[0] = 'DECAY ' + lines[0].split()[1] + ' Auto'; f.write_text('\n'.join(lines)+'\n')
        else:
            f.write_text(f.read_text() + 'BLOCK MASS Q=100\n')
    assert validate(payload).status == 'needs_review'


def test_actual_fixed_restriction_cannot_satisfy_independent_variation(tmp_path):
    baseline = PROJECT_ROOT/'tests/fixtures/sm_decay_cards'
    process = tmp_path/'proc_card.mg5'
    process.write_text((baseline/'proc_card.mg5').read_text().replace('{PROJECT_ROOT}', str(PROJECT_ROOT)))
    payload = {'request': {'simulation': {'process': 'h > e- ve~ mu+ vm', 'eft': {'varying_coefficients': ['cHbox']}}},
               'artifacts': {'param_card': str(baseline/'param_card.dat'), 'run_card': str(baseline/'run_card.dat'), 'process_card': str(process)}}
    result = validate(payload)
    assert result.status == 'failed'
    assert any(c.name == 'restriction.varying.cHbox' and c.status == 'fail' for c in result.checks)


def test_scale_factor_changes_the_requested_fixed_scale(card_case):
    payload = card_case(); payload['request']['production'] = {'renormalization_scale_GeV': 125.0}
    file = Path(payload['artifacts']['run_card'])
    file.write_text(file.read_text() + 'True = fixed_ren_scale\n125.0 = scale\n1.0 = scalefact\n')
    assert validate(payload).status == 'succeeded'
    file.write_text(file.read_text().replace('1.0 = scalefact', '2.0 = scalefact'))
    assert validate(payload).status == 'failed'


@pytest.mark.parametrize('content', ['{"simulation":{"process":"h > b b~","eft":{"cutoff_GeV":1e999}}}',
                                   '{"simulation":{"process":"h > b b~"},"simulation":{}}'])
def test_nonfinite_or_ambiguous_json_never_crashes_the_cli(tmp_path, content):
    file = tmp_path/'bad.json'; file.write_text(content)
    done = subprocess.run([str(PROJECT_ROOT/'run.sh'), 'validate-spec', str(file)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 2 and not done.stderr
    assert json.loads(done.stdout)['errors'][0]['code'] == 'INVALID_INPUT'


@pytest.mark.parametrize('command,expected', [('write-cards', 2), ('match-model', 2), ('cards-workflow', 2)])
def test_archived_operations_cannot_run(command, expected):
    done = subprocess.run([str(PROJECT_ROOT/'run.sh'), command], capture_output=True, text=True, timeout=30)
    result = json.loads(done.stdout)
    assert done.returncode == expected and result['errors'][0]['code'] == 'ARCHIVED_COMMAND'



@pytest.fixture
def angular_card_case(card_case):
    def make(process, bounds, *, card_changes=None):
        payload = card_case()
        simulation = payload['request']['simulation']
        simulation['process'] = process
        cuts = simulation['generation']['cuts']
        settings = {'maxjetflavor': 4}
        fields = {
            'charged_lepton_pair_delta_r': ('drll', 'drllmax'),
            'hard_parton_lepton_delta_r': ('drjl', 'drjlmax'),
        }
        for observable, (lo, hi) in bounds.items():
            cuts.append({'observable': observable, 'minimum': lo, 'maximum': hi, 'unit': 'dimensionless'})
            lower, upper = fields[observable]
            settings[lower] = 0.0 if lo is None else lo
            settings[upper] = -1.0 if hi is None else hi
        settings.update(card_changes or {})
        process_path = Path(payload['artifacts']['process_card'])
        process_path.write_text(process_path.read_text().replace('e- e+ > mu- mu+', process))
        run_path = Path(payload['artifacts']['run_card'])
        run_lines = [line for line in run_path.read_text().splitlines() if line.partition('=')[2].strip() not in settings]
        run_lines.extend(f'{value} = {field}' for field, value in settings.items())
        run_path.write_text('\n'.join(run_lines) + '\n')
        return payload
    return make


@pytest.mark.parametrize('field', [None, 'drll', 'drllmax', 'drjl', 'drjlmax'])
def test_native_angular_bounds_match_at_card_and_run_record(angular_card_case, field):
    payload = angular_card_case(
        'e- e+ > mu- mu+ d d~',
        {'charged_lepton_pair_delta_r': (0.2, 3.0), 'hard_parton_lepton_delta_r': (0.4, 3.5)},
        card_changes={field: 0.9} if field else None,
    )
    assert check(payload['request']).status == 'succeeded'
    result = validate(payload)
    if field:
        assert result.status == 'failed', result.model_dump()
        assert any(entry.name == f'cuts.native.{field}' and entry.status == 'fail' for entry in result.checks)
        return
    assert result.status == 'succeeded', result.model_dump()
    paths = payload['artifacts']
    banner = Path(paths['run_card']).with_name('banner.txt')
    files = [('slha', 'param_card'), ('mgruncard', 'run_card'), ('mg5proccard', 'process_card')]
    record = ''.join(f'<{tag}>\n{Path(paths[key]).read_text()}\n</{tag}>' for tag, key in files)
    banner.write_text(record)
    paths['banner'] = str(banner)
    payload['phase'] = 'run_record'
    result = validate(payload)
    assert result.status == 'succeeded', result.model_dump()
    banner.write_text(record.replace('0.4 = drjl\n', '0.0 = drjl\n'))
    result = validate(payload)
    assert result.status == 'failed', result.model_dump()
    assert any(entry.name == 'banner.mgruncard' and entry.status == 'fail' for entry in result.checks)


@pytest.mark.parametrize(('process', 'observable', 'check_name'), [
    ('e- e+ > mu- vm~ u d~', 'charged_lepton_pair_delta_r', 'cuts.lepton_legs'),
    ('e- e+ > d d~ ve ve~', 'hard_parton_lepton_delta_r', 'cuts.lepton_legs'),
    ('e- e+ > mu- mu+', 'hard_parton_lepton_delta_r', 'cuts.parton_legs'),
    ('e- e+ > mu- vm~ u d~', 'hard_parton_lepton_delta_r', None),
    ('e- e+ > ta- ta+', 'charged_lepton_pair_delta_r', None),
])
def test_native_angular_cut_requires_eligible_final_state_legs(angular_card_case, process, observable, check_name):
    result = validate(angular_card_case(process, {observable: (0.2, None)}))
    assert result.status == ('failed' if check_name else 'succeeded'), result.model_dump()
    if check_name:
        assert any(entry.name == check_name and entry.status == 'fail' for entry in result.checks)


@pytest.mark.parametrize(('scope', 'specified_flavour', 'card_flavour', 'expected'), [
    (None, 4, 4, 'failed'),
    ('native_jets', 4, 4, 'succeeded'),
    ('all_hard_partons', 4, 4, 'failed'),
    (None, None, 4, 'failed'),
    ('all_hard_partons', None, 4, 'failed'),
    ('all_hard_partons', 5, 5, 'succeeded'),
])
def test_parton_lepton_angle_preserves_requested_flavour_coverage(
    angular_card_case, scope, specified_flavour, card_flavour, expected,
):
    payload = angular_card_case(
        'e- e+ > mu- mu+ b b~ g',
        {'hard_parton_lepton_delta_r': (0.2, None)},
        card_changes={'maxjetflavor': card_flavour},
    )
    request = payload['request']
    cut = request['simulation']['generation']['cuts'][0]
    if scope is not None:
        cut['parton_scope'] = scope
    if specified_flavour is not None:
        request['production'] = {'maxjetflavor': specified_flavour}

    spec = check(request)
    assert spec.status == (expected if specified_flavour is not None else 'succeeded')
    result = validate(payload)
    assert result.status == expected, result.model_dump()
    if expected == 'failed':
        coverage = next(entry for entry in result.checks
                        if entry.name == 'cuts.0.parton_flavour_coverage')
        assert coverage.status == 'fail'
        assert coverage.actual == repr({'maxjetflavor': 4, 'outside_native_jets': ['b']})
        message = 'cannot cover' if scope else 'state parton_scope explicitly'
        assert message in coverage.expected


def test_native_parton_lepton_angle_requires_unmerged_run(angular_card_case):
    payload = angular_card_case(
        'e- e+ > mu- mu+ d d~',
        {'hard_parton_lepton_delta_r': (0.2, None)},
        card_changes={'xqcut': 20.0},
    )
    result = validate(payload)
    assert result.status == 'needs_review', result.model_dump()
    assert any(example['item'] == 'cuts.parton_merging' for item in result.data['review_items'] for example in item['examples'])



@pytest.mark.parametrize('field', ['drll', 'drjl'])
def test_unrequested_native_angular_cut_requires_review(angular_card_case, field):
    payload = angular_card_case('e- e+ > mu- mu+ d d~', {}, card_changes={field: 0.4})
    result = validate(payload)
    assert result.status == 'needs_review', result.model_dump()
    assert any(example['item'] == f'run_card.additional_cut.{field}'
               for item in result.data['review_items'] for example in item['examples'])


@pytest.mark.parametrize('change', [None, 'drop_tag', 'swap_tags', 'wrong_frame'])
def test_polarized_decay_chain_tags_and_frame_checked(card_case, change):
    payload = card_case()
    expected = 'e- e+ > z{0} z{T}, (z > e- e+), (z > mu- mu+)'
    payload['request']['simulation']['process'] = expected
    payload['request']['production'] = {'me_frame': [3, 4, 5, 6]}
    process = Path(payload['artifacts']['process_card'])
    new_process = expected
    if change == 'drop_tag':
        new_process = expected.replace('z{T}', 'z', 1)
    elif change == 'swap_tags':
        new_process = expected.replace('z{T}', 'z{0}', 1)
    wrapped = new_process.replace('z{0}', 'z{\\\n0}', 1)
    process.write_text(process.read_text().replace('e- e+ > mu- mu+ SMHLOOP=0 NP=0 NPprop=0', wrapped))
    run = Path(payload['artifacts']['run_card'])
    frame = '1, 2' if change == 'wrong_frame' else '6, 4, 3, 5'
    with run.open('a') as stream:
        stream.write(f'{frame} = me_frame\n')
    result = validate(payload)
    checks = {entry.name: entry.status for entry in result.checks}
    assert checks['process_card.polarization.final_state'] == ('fail' if change in {'drop_tag', 'swap_tags'} else 'pass')
    assert checks['run_card.me_frame'] == ('fail' if change == 'wrong_frame' else 'pass')
    assert result.status == ('needs_review' if change is None else 'failed'), result.model_dump()
