"""Regression controls for REPORT F1–F6, including the actual CLI boundary."""
from importlib import metadata
import json
from pathlib import Path
import subprocess
import sys

import pytest

from nsbi_agent.models import store as model_store
from nsbi_agent.checkers.contracts import EnvironmentRequest
from nsbi_agent.checkers.gate3_cards import validate_cards
from nsbi_agent.checkers.gate1_environment import PROJECT_ROOT, inspect_environment
from nsbi_agent.checkers.gate2_spec import validate_spec
from nsbi_agent.checkers.contracts import CardValidationRequest, IntentRequest
from test_catalog import copy_official_default
from test_verification_architecture import card_case


@pytest.mark.parametrize('term,selectors,status', [
    ('sm', 'NP=0 NPprop=0', 'succeeded'),
    ('sm', 'NP=0 NPprop=0 NP^2==1', 'failed'),
    ('sm', 'NP=0 NPprop=0 NPprop^2==2', 'failed'),
    ('interference', 'NP<=1 NP^2==1 NPprop=0 NPprop^2==2', 'failed'),
    ('sm', 'NP==0 NPprop==0 NP^2<=2 NPprop^2==0', 'succeeded'),
    ('interference', 'NP<=1 NP^2==1 NPprop=0', 'succeeded'),
    ('dim6_squared', 'NP==1 NP^2==2 NPprop=0', 'succeeded'),
    ('dim6_squared', 'NP<=1 NP^2==2 NPprop=0', 'succeeded'),
    ('propagator_interference', 'NP=0 NPprop<=2 NPprop^2==2', 'succeeded'),
    ('interference', 'NP<=1 NP^2<=1 NPprop=0', 'needs_review'),
    ('dim6_squared', 'NP^2==2 NPprop=0', 'needs_review'),
    ('dim6_squared', 'NP<=999999 NP^2==999999 NPprop=0', 'needs_review'),
])
def test_all_explicit_eft_constraints_are_interpreted(card_case, term, selectors, status):
    payload = card_case()
    payload['request']['simulation']['eft'] = {'contribution': term}
    if term == 'propagator_interference':
        param = Path(payload['artifacts']['param_card'])
        lines = param.read_text().splitlines()
        for i, line in enumerate(lines):
            if line.endswith('# linearPropCorrections'):
                lines[i] = line.split()[0] + ' 1.0 # linearPropCorrections'
        param.write_text('\n'.join(lines) + '\n')
    proc = Path(payload['artifacts']['process_card'])
    proc.write_text(proc.read_text().replace('NP=0 NPprop=0', selectors))
    intent = validate_spec(IntentRequest.model_validate(payload['request']))
    payload['expected_intent_sha256'] = intent.data['intent_sha256']
    result = validate_cards(CardValidationRequest.model_validate(payload))
    assert result.status == status, result.model_dump()
    assert any(c.name == 'intent.sha256' and c.status == 'pass' for c in result.checks)


@pytest.mark.parametrize('shared,per_beam,status', [
    (True, {}, 'succeeded'),
    (False, {'fixed_fac_scale1': True, 'fixed_fac_scale2': True}, 'succeeded'),
    (True, {'fixed_fac_scale1': False, 'fixed_fac_scale2': False}, 'failed'),
    (True, {'fixed_fac_scale1': True, 'fixed_fac_scale2': False}, 'failed'),
    (True, {'fixed_fac_scale1': True}, 'succeeded'),
    (False, {'fixed_fac_scale2': True}, 'failed'),
    (None, {'fixed_fac_scale1': True, 'fixed_fac_scale2': True}, 'succeeded'),
    (None, {'fixed_fac_scale1': True}, 'needs_review'),
])
def test_effective_factorization_switches_override_shared_flag(card_case, shared, per_beam, status):
    payload = card_case()
    sim = payload['request']['simulation']
    sim.update(process='u u~ > mu- mu+')
    sim['generation'].update(beam_types=[1, 1], pdf={'label': 'lhapdf', 'set_id': 247000})
    payload['request']['production'] = {'factorization_scale_GeV': 91.0}
    proc = Path(payload['artifacts']['process_card']); proc.write_text(proc.read_text().replace('e- e+', 'u u~'))
    run = Path(payload['artifacts']['run_card'])
    text = run.read_text().replace('0 = lpp1', '1 = lpp1').replace('0 = lpp2', '1 = lpp2')
    settings = {'dsqrt_q2fact1': 91.0, 'dsqrt_q2fact2': 91.0, 'pdlabel': 'lhapdf', 'lhaid': 247000, **per_beam}
    if shared is not None: settings['fixed_fac_scale'] = shared
    run.write_text(text + ''.join(repr(value) + ' = ' + name + '\n' for name, value in settings.items()))
    intent = validate_spec(IntentRequest.model_validate(payload['request']))
    payload['expected_intent_sha256'] = intent.data['intent_sha256']
    result = validate_cards(CardValidationRequest.model_validate(payload))
    assert result.status == status, result.model_dump()


def test_exact_zero_and_zero_caps_have_identical_coupling_meaning(card_case):
    payload = card_case()
    payload['request']['production'] = {'qcd_order': 0, 'qed_order': 2}
    proc = Path(payload['artifacts']['process_card'])
    proc.write_text(proc.read_text().replace('SMHLOOP=0', 'QCD==0 QED<=2 SMHLOOP==0'))
    assert validate_cards(CardValidationRequest.model_validate(payload)).status == 'succeeded'


@pytest.mark.parametrize('requested,selector,status', [
    ({'mode': 'exact', 'value': 6}, 'QED==6', 'succeeded'),
    ({'mode': 'exact', 'value': 6}, 'QED=6', 'failed'),
    ({'mode': 'exact', 'value': 0}, 'QED=0', 'succeeded'),
    ({'mode': 'max', 'value': 6}, 'QED==6', 'failed'),
    (6, 'QED<=6', 'succeeded'),
])
def test_exact_production_order_is_distinct_from_cap(card_case, requested, selector, status):
    payload = card_case()
    payload['request']['production'] = {'qed_order': requested}
    proc = Path(payload['artifacts']['process_card'])
    proc.write_text(proc.read_text().replace('SMHLOOP=0', selector + ' SMHLOOP=0'))
    result = validate_cards(CardValidationRequest.model_validate(payload))
    assert result.status == status, result.model_dump()
    assert any(check.name == 'process_card.order.QED'
               and check.status == ('pass' if status == 'succeeded' else 'fail') for check in result.checks)



@pytest.mark.parametrize('row,overridden,status', [
    ('12 0.0 # neutrino', False, 'succeeded'),
    ('24 80.387 # W', False, 'succeeded'),
    ('9000006 80.387 # W1', False, 'succeeded'),
    ('12 1.0 # neutrino', False, 'needs_review'),
    ('987654 0.0 # unknown', False, 'needs_review'),
    ('9000007 172.76 # t1', True, 'needs_review'),
])
def test_parameter_card_reviews_only_unproven_extra_rows(card_case, row, overridden, status):
    payload = card_case()
    paths = payload['artifacts']
    param = Path(paths['param_card'])
    text = param.read_text().replace('BLOCK MASS\n', 'BLOCK MASS\n' + row + '\n')
    if overridden:
        payload['request']['simulation']['sm_inputs']['MT'] = 172.5
        text = text.replace('6 172.76 # MT\n', '6 172.5 # MT\n')
    param.write_text(text)
    banner = param.parent / 'banner.txt'
    banner.write_text(''.join(f'<{tag}>\n{Path(paths[key]).read_text()}\n</{tag}>'
                              for key, tag in [('param_card', 'slha'), ('run_card', 'mgruncard'),
                                               ('process_card', 'mg5proccard')]))
    for phase in ('configuration', 'run_record'):
        if phase == 'run_record':
            paths['banner'] = str(banner)
        result = validate_cards(CardValidationRequest.model_validate({**payload, 'phase': phase}))
        assert result.status == status, result.model_dump()
        expected = [] if status == 'succeeded' else ['param_card']
        assert [item['topic'] for item in result.data['review_items']] == expected


@pytest.mark.parametrize('mass,mt,ymt,scope,status', [
    (172.76, 172.5, 172.5, 'sm', 'succeeded'),
    (172.5, 172.5, 172.5, 'sm', 'succeeded'),
    (172.76, 172.5, 172.5, 'reversed', 'succeeded'),
    (172.7, 172.5, 172.5, 'sm', 'needs_review'),
    (172.5, 172.76, 172.5, 'sm', 'failed'),
    (172.76, 172.5, 172.76, 'sm', 'failed'),
    (172.5, 172.5, 172.5, 'wrong_channel', 'failed'),
    (172.5, 172.5, 172.5, 'other_process', 'needs_review'),
    (172.5, 172.5, 172.5, 'active_propagator', 'needs_review'),
    (172.5, 172.5, 172.5, 'unconfirmed', 'needs_review'),
])
@pytest.mark.parametrize('phase', ['configuration', 'run_record'])
def test_ttbar_accepts_only_proven_inactive_auxiliary_mass(card_case, mass, mt, ymt, scope, status, phase):
    payload = card_case()
    paths = payload['artifacts']
    simulation = payload['request']['simulation']
    final_state = ['b', 'b~'] if scope == 'other_process' else ['t', 't~']
    if scope == 'reversed':
        final_state.reverse()
    proton = 'g u c d s b u~ c~ d~ s~ b~'.split()
    simulation.update(stage='parton', process={
        'initial_state': ['p', 'p'], 'final_state': final_state, 'multiparticles': {'p': proton},
    })
    simulation['sm_inputs'].update(MT=172.5, ymt=172.5)
    simulation['generation'].update(beam_types=[1, 1], pdf={'label': 'nn23lo1', 'set_id': 230000})
    payload['request']['production'] = {'qcd_order': 2, 'qed_order': 0}
    proc = Path(paths['process_card'])
    process = 'p p > ' + ('b b~' if scope == 'wrong_channel' else ' '.join(final_state))
    selectors = 'QCD=2 QED=0 SMHLOOP=0 NP=0 NPprop=' + ('2' if scope == 'active_propagator' else '0')
    proc.write_text(proc.read_text().replace('generate e- e+ > mu- mu+ SMHLOOP=0 NP=0 NPprop=0',
                                             'define p = ' + ' '.join(proton) + '\ngenerate ' + process + ' ' + selectors))
    run = Path(paths['run_card'])
    run.write_text(run.read_text().replace('0 = lpp', '1 = lpp') + 'nn23lo1 = pdlabel\n230000 = lhaid\n')
    param = Path(paths['param_card'])
    contents = param.read_text()
    for field, value in {'MT': mt, 'ymt': ymt}.items():
        before = f'6 172.76 # {field}\n'
        assert contents.count(before) == 1
        contents = contents.replace(before, f'6 {value} # {field}\n')
    param.write_text(contents.replace('BLOCK MASS\n', f'BLOCK MASS\n9000007 {mass} # t1\n'))
    if scope != 'unconfirmed':
        payload['expected_intent_sha256'] = validate_spec(
            IntentRequest.model_validate(payload['request'])).data['intent_sha256']
    if phase == 'run_record':
        banner = param.parent / 'banner.txt'
        banner.write_text(''.join(f'<{tag}>\n{Path(paths[key]).read_text()}\n</{tag}>'
                                  for key, tag in [('param_card', 'slha'), ('run_card', 'mgruncard'),
                                                   ('process_card', 'mg5proccard')]))
        paths['banner'] = str(banner)
    result = validate_cards(CardValidationRequest.model_validate({**payload, 'phase': phase}))
    assert result.status == status, result.model_dump()
    if status == 'needs_review':
        assert any(item['topic'] == 'param_card' and '9000007' in str(item['examples'])
                   for item in result.data['review_items'])
    if mt != 172.5 or ymt != 172.5:
        field = 'MT' if mt != 172.5 else 'ymt'
        assert any(check.name == 'param_card.' + field and check.status == 'fail' for check in result.checks)


@pytest.mark.parametrize('bound,declared,status', [
    (-5.5, True, 'succeeded'),
    (-5.5, False, 'succeeded'),
    (0.5, True, 'failed'),
    (0.5, False, 'needs_review'),
])
def test_neutral_absolute_rapidity_lower_bound(card_case, bound, declared, status):
    payload = card_case()
    process = 'e- e+ > z d d~'
    simulation = payload['request']['simulation']
    simulation['process'] = process
    if declared:
        simulation['generation']['cuts'] = [
            {'observable': 'abs_hard_parton_rapidity', 'maximum': 5.5, 'unit': 'dimensionless'},
        ]
    proc = Path(payload['artifacts']['process_card'])
    proc.write_text(proc.read_text().replace('e- e+ > mu- mu+', process))
    run = Path(payload['artifacts']['run_card'])
    settings = run.read_text().replace('0.0 = etajmin\n', f'{bound} = etajmin\n')
    if declared:
        settings = settings.replace('-1.0 = etaj\n', '5.5 = etaj\n')
    run.write_text(settings + '4 = maxjetflavor\n')
    result = validate_cards(CardValidationRequest.model_validate(payload))
    assert result.status == status, result.model_dump()
    assert result.data['actual_run_settings']['etajmin'] == bound


def test_combined_prediction_routes_channel_review_to_agent(card_case):
    payload = card_case()
    payload['request']['simulation']['eft'] = {'prediction':'sm_plus_linear', 'propagator_corrections':'excluded'}
    proc = Path(payload['artifacts']['process_card'])
    proc.write_text(proc.read_text()+'add process e- e+ > mu- mu+ SMHLOOP=0 NP<=1 NP^2==1 NPprop=0\n')
    result = validate_cards(CardValidationRequest.model_validate(payload))
    assert result.status == 'needs_review' and not result.errors
    assert any(item['topic']=='process_card' for item in result.data['review_items'])


@pytest.mark.parametrize('prediction,selectors,status', [
    ('sm_plus_linear_and_dim6_squared', 'NP=1 NP^2==2', 'failed'),
    ('sm_plus_linear_and_dim6_squared', 'NP^2==2', 'failed'),
    ('sm_plus_linear_and_dim6_squared', 'NP<=1 NP^2<=1', 'failed'),
    ('sm_plus_linear_and_dim6_squared', 'NP=1 NP^2=2', 'succeeded'),
    ('sm_plus_linear_and_dim6_squared', 'NP<=1 NP^2<=2', 'succeeded'),
    ('sm_plus_linear_and_dim6_squared', 'NP<=1', 'succeeded'),
    ('sm_plus_linear', 'NP<=1 NP^2==1', 'failed'),
    ('sm_plus_linear', 'NP<=1 NP^2<=1', 'succeeded'),
    ('sm_plus_linear', 'NP<=1 NP^2<=2', 'failed'),
    ('sm_plus_linear', '', 'needs_review'),
])
def test_single_process_combined_prediction_preserves_required_order_pairs(card_case, prediction, selectors, status):
    payload = card_case()
    payload['request']['simulation']['eft'] = {
        'prediction': prediction, 'propagator_corrections': 'excluded',
    }
    paths = payload['artifacts']
    proc = Path(paths['process_card'])
    proc.write_text(proc.read_text().replace('NP=0', selectors))
    result = validate_cards(CardValidationRequest.model_validate(payload))
    assert result.status == status, result.model_dump()
    if status == 'failed':
        assert any(error.code == 'CONTRIBUTION_ORDER_CONFLICT' for error in result.errors)
        check = next(check for check in result.checks if check.name == 'process_card.order_pairs.NP')
        assert 'NP amplitude pairs' in check.actual
        squared_cap = 1 if prediction == 'sm_plus_linear' else 2
        assert f'NP^2<={squared_cap}' in check.expected


@pytest.mark.parametrize('extra_selectors,status', [
    ('SMHLOOP=0 NPprop<=0', 'succeeded'),
    ('SMHLOOP=0 NPprop<=1', 'failed'),
    ('SMHLOOP=0', 'needs_review'),
    ('NPprop=0', 'needs_review'),
])
def test_combined_prediction_requires_verified_loop_and_propagator_exclusions(card_case, extra_selectors, status):
    payload = card_case()
    payload['request']['simulation']['eft'] = {
        'prediction': 'sm_plus_linear_and_dim6_squared', 'propagator_corrections': 'excluded',
    }
    proc = Path(payload['artifacts']['process_card'])
    proc.write_text(proc.read_text().replace('SMHLOOP=0 NP=0 NPprop=0', 'NP<=1 NP^2<=2 ' + extra_selectors))
    result = validate_cards(CardValidationRequest.model_validate(payload))
    assert result.status == status, result.model_dump()


@pytest.mark.parametrize('selectors,status', [
    ('NP<=1 NP^2<=2', 'succeeded'),
    ('NP<=1 NP^2==2', 'failed'),
])
def test_recorded_combined_prediction_checks_order_pairs(card_case, selectors, status):
    payload = card_case()
    payload['request']['simulation']['eft'] = {
        'prediction': 'sm_plus_linear_and_dim6_squared', 'propagator_corrections': 'excluded',
    }
    paths = payload['artifacts']
    proc = Path(paths['process_card'])
    proc.write_text(proc.read_text().replace('NP=0', selectors))
    banner = proc.parent / 'banner.txt'
    banner.write_text(''.join(
        f'<{tag}>\n{Path(paths[key]).read_text()}\n</{tag}>'
        for key, tag in [('param_card', 'slha'), ('run_card', 'mgruncard'), ('process_card', 'mg5proccard')]
    ))
    paths['banner'] = str(banner)
    payload['phase'] = 'run_record'
    result = validate_cards(CardValidationRequest.model_validate(payload))
    assert result.status == status and result.data['recorded_configuration_present'], result.model_dump()
    if status == 'failed':
        assert any(error.code == 'CONTRIBUTION_ORDER_CONFLICT' for error in result.errors)


@pytest.mark.parametrize('label', [None, [], {}, 17, '', ' \t'])
def test_known_pdf_label_requires_a_nonempty_string(label):
    request = IntentRequest(simulation={'process': 'u u~ > mu- mu+', 'generation': {'pdf': {'label': label, 'set_id': 247000}}})
    result = validate_spec(request)
    assert result.status == 'failed'
    assert any(c.name == 'generation.pdf.label' and c.status == 'fail' for c in result.checks)


def test_well_typed_unknown_pdf_label_is_preserved_and_unverified():
    payload = {'simulation': {'process': 'u u~ > mu- mu+', 'generation': {'pdf': {'label': 'future_pdf_label', 'set_id': 1}}}}
    result = validate_spec(IntentRequest.model_validate(payload))
    assert result.status == 'needs_review' and not result.errors
    assert result.data['original_request'] == payload


@pytest.mark.parametrize('version_line', ['', 'Version: \n', 'Version:    \n'])
@pytest.mark.parametrize('assert_expected', [False, True])
def test_damaged_package_metadata_is_structured_and_other_packages_continue(tmp_path, monkeypatch, version_line, assert_expected):
    directory = tmp_path / 'bad_metadata-1.dist-info'; directory.mkdir()
    (directory/'METADATA').write_text('Name: bad-metadata\n' + version_line)
    damaged = metadata.PathDistribution(directory)
    original = metadata.distribution
    monkeypatch.setattr(metadata, 'distribution', lambda name: damaged if name == 'bad-metadata' else original(name))
    request = EnvironmentRequest(package_names=['bad-metadata', 'six'], packages={'bad-metadata': '1'} if assert_expected else {})
    result = inspect_environment(request)
    assert result.status == 'failed'
    assert result.data['packages']['bad-metadata']['error_code'] == 'PACKAGE_VERSION_UNREADABLE'
    assert result.data['packages']['six']['version'] == '1.17.0'
    result.model_dump_json()  # None must never enter Check.actual.


def test_cli_returns_json_for_real_missing_version_metadata(tmp_path):
    directory = tmp_path/'bad-1.dist-info'; directory.mkdir(); (directory/'METADATA').write_text('Name: bad\n')
    request = tmp_path/'request.json'; request.write_text('{"package_names":["bad"]}')
    runner = '''import runpy,sys
from pathlib import Path
from importlib import metadata
distribution=metadata.PathDistribution(Path(sys.argv.pop(1)))
metadata.distribution=lambda name:distribution
sys.argv[0]='nsbi_agent'
runpy.run_module('nsbi_agent',run_name='__main__')
'''
    done = subprocess.run([sys.executable, '-I', '-B', '-c', runner, str(directory), 'inspect', str(request)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 1 and not done.stderr
    assert json.loads(done.stdout)['data']['packages']['bad']['error_code'] == 'PACKAGE_VERSION_UNREADABLE'


@pytest.mark.parametrize('loop_kind', ['self', 'mutual'])
def test_model_loops_are_structured_through_all_tools_and_cli(tmp_path, monkeypatch, card_case, loop_kind):
    payload = card_case()  # Create evidence before redirecting the model store.
    store, record = copy_official_default(tmp_path, monkeypatch)
    path = store/record['ufo_directory']/'parameters.py'
    path.unlink()
    if loop_kind == 'self': path.symlink_to('parameters.py')
    else:
        path.symlink_to('loop.py'); path.with_name('loop.py').symlink_to('parameters.py')
    model = {'collection': 'official'}
    intent = {'simulation': {'process': 'e- e+ > mu- mu+', 'model': model}}
    for result in (validate_spec(IntentRequest.model_validate(intent)),
                   validate_cards(CardValidationRequest.model_validate(payload))):
        assert result.status == 'failed'
        assert any(e.code == 'UNSAFE_MODEL_PATH' for e in result.errors)
    runner = '''import runpy,sys
from pathlib import Path
from nsbi_agent.models import store as model_store
model_store.STORE_ROOT=Path(sys.argv.pop(1))
sys.argv[0]='nsbi_agent'
runpy.run_module('nsbi_agent',run_name='__main__')
'''
    for command, data in [('validate-spec', intent), ('workflow', intent), ('validate-cards', payload)]:
        source = tmp_path/(command+'.json'); source.write_text(json.dumps(data))
        done = subprocess.run([sys.executable, '-I', '-B', '-c', runner, str(store), command, str(source)], capture_output=True, text=True, timeout=30)
        assert done.returncode == 1 and not done.stderr
        result = json.loads(done.stdout)
        assert result['status'] == 'failed' and any(e['code'] == 'UNSAFE_MODEL_PATH' for e in result['errors'])
