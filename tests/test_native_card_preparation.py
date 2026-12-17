import pytest

from nsbi_agent.physics.readers import read_run_card
from nsbi_agent.checkers.gate3_card_rules import check_cuts, process_records
from nsbi_agent.checkers.contracts import Report
from nsbi_agent.physics.decay_chain import parse_decay_chain
from nsbi_agent.workflow.card_preparation import UnsupportedCards, process_commands, run_card_text
from nsbi_agent.workflow.jobs import cold_launch_signature, PROJECT_ROOT


def test_sm_eft_exclusions_follow_each_vertex_but_production_orders_keep_their_scope():
    sim = {'process': 'u d > z w+ u d, (z > e+ e- QED=1), (w+ > mu+ vm QED<=1)',
           'eft': {'contribution': 'sm', 'sm_higgs_loop_vertices': 'excluded'}}
    commands, _ = process_commands(sim, {'qcd_order': 0, 'qed_order': 4})
    head, decays = parse_decay_chain(commands[-1].removeprefix('generate '))
    assert head.selectors['QED'] == (4, 'cap')
    for decay in decays:
        assert decay.selectors == {'QED': (1, 'cap'), 'NP': (0,'cap'), 'NPprop': (0,'cap'), 'SMHLOOP': (0,'cap')}
    # Combined EFT on an explicit decay chain must NOT silently force NP=0 on decays unless explicitly requested.
    sim['eft'] = {'prediction': 'sm_plus_linear_and_dim6_squared'}
    with pytest.raises(UnsupportedCards, match='EFT insertion placement'):
        process_commands(sim, {})
    sim['process'] = 'u d > z w+ u d, (z > e+ e- QED=1 NP=0), (w+ > mu+ vm QED<=1 NP=0)'
    out, _ = process_commands(sim, {})
    head, decays = parse_decay_chain(out[0][9:])
    assert head.selectors['NP'] == (1, 'cap') and 'NP^2' not in head.selectors
    assert all(d.selectors['NP'] == (0, 'cap') for d in decays)
    sim['process'] = 'u u~ > z h'
    out, _ = process_commands(sim, {})
    assert parse_decay_chain(out[0][9:])[0].selectors['NP^2'] == (2, 'cap')


@pytest.mark.parametrize('axis', ['QCD', 'QED'])
def test_native_decay_chain_emits_the_equivalent_zero_amplitude_cap(axis):
    sim = {'process': f'p p > h z {axis}==0, z > mu+ mu- {axis}==0', 'eft': {'contribution': 'sm'}}
    command = process_commands(sim, {})[0][-1]
    production, (decay,) = parse_decay_chain(command.removeprefix('generate '))
    assert production.selectors[axis] == decay.selectors[axis] == (0, 'cap')
    sim['process'] = sim['process'].replace('==0', '==2')
    with pytest.raises(UnsupportedCards, match='nonzero exact'):
        process_commands(sim, {})
    sim['process'] = f'p p > h z {axis}==0'
    assert f'{axis}==0' in process_commands(sim, {})[0][-1]


def test_decay_cut_switch_is_set_from_the_objects_of_the_native_cut():
    generation = {'beam_types':[1,1], 'beam_energies_GeV':[6500,6500], 'nevents':15, 'seed':91,
                  'pdf': {'label':'nn23lo1', 'set_id':247000}, 'cuts':[]}
    _, decays = parse_decay_chain('u d > z u d, z > e+ e-')
    generation['cuts'] = [{'observable':'hard_parton_pt', 'minimum':15}]
    assert not read_run_card(run_card_text(generation, {}, decays))['cut_decays']
    generation['cuts'] = [{'observable':'hard_parton_lepton_delta_r', 'minimum':0.2}]
    assert read_run_card(run_card_text(generation, {}, decays))['cut_decays']
    assert not read_run_card(run_card_text(generation, {}, []))['cut_decays']
    spec = {'generation': generation, 'original_request': {'simulation': {'process': 'u d > z u d, z > e+ e-'}}}
    run = read_run_card(run_card_text(generation, {}, decays))
    for switch in (False, True):
        report = Report('cuts')
        check_cuts(report, {**run, 'cut_decays': switch}, spec, {})
        assert any(c.name == 'cuts.decay_enabled' and c.status == 'fail' for c in report.checks) == (not switch)
    generation['cuts'] = [{'observable': 'charged_lepton_pt', 'minimum': 0}]
    assert not read_run_card(run_card_text(generation, {}, decays))['cut_decays']


def test_retry_identity_tracks_physics_and_saved_progress(tmp_path):
    (tmp_path/'Cards').mkdir()
    (tmp_path/'Cards/me5_configuration.txt').write_text('nb_core = 2\n')
    script = tmp_path/'launch.sh'
    script.write_text(f'exec bash {PROJECT_ROOT}/scripts/mg5_run.sh {tmp_path} -f\n')
    for name, content in [('process_card', 'import model X\ngenerate u u~ > z h\n'), ('run_card', '19 = iseed\n'),
                          ('param_card', 'Block MASS\n 6 172.5\n')]:
        (tmp_path/name).write_text(content)
    cards = {name: str(tmp_path/name) for name in ('process_card','run_card','param_card')}
    first = cold_launch_signature(tmp_path, script, cards, 300)
    assert first and cold_launch_signature(tmp_path, script, cards, 300) == first
    (tmp_path/'run_card').write_text('25 = iseed\n')
    assert cold_launch_signature(tmp_path, script, cards, 300) != first
    assert cold_launch_signature(tmp_path, script, cards, 600) != first
    (tmp_path/'Events/run_01').mkdir(parents=True)
    assert cold_launch_signature(tmp_path, script, cards, 300) is None


def test_disposition_shows_requested_and_observed_values_separately(tmp_path):
    from nsbi_agent.workflow.graph import TaskController
    card = tmp_path/'proc_card_mg5.dat'
    card.write_text('generate u u~ > z a\n')
    context = TaskController._disposition_context(None, {'request': {'simulation': {'process': 'u u~ > z h'}},
                                                        'cards': {'process_card': str(card)}})
    assert context['requested']['process'] == 'u u~ > z h'
    assert context['observed_artifacts']['process_card_lines'] == ['generate u u~ > z a']


def test_verified_native_nodiagram_routes_to_reconfirmation(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from nsbi_agent.workflow import graph
    from nsbi_agent.workflow.card_preparation import NoDiagrams
    from nsbi_agent.workflow.state import json_fingerprint
    sim = {'simulation':{},'production':{}}
    controller = graph.TaskController(SimpleNamespace(workspace=tmp_path, event=lambda *a, **k: None), None,
                                      {'parameter_form':{},'runtime':{'gates_enabled':True}})
    def reject(*args):
        raise NoDiagrams('No amplitudes for the confirmed process')
    monkeypatch.setattr(graph, 'prepare_confirmed', reject)
    state = {'request':sim,'request_sha256':json_fingerprint(sim),'parameter_confirmation':'confirmed',
             'workspace':str(tmp_path),'spec_version':1}
    result = controller.node_prepare_cards(state)
    assert result['stage'] == 'plan_resolve' and result['parameter_confirmation'] is None
    assert result['repair_feedback']['record']['bindings']['request_sha256'] == state['request_sha256']


def test_model_default_alias_can_be_replaced_before_its_first_use():
    default = 'define p = g u u~\n'
    final = 'define p = g u u~ b b~\n'
    gen = 'generate p p > t t~\n'
    assert process_records(default + final + gen)[2]['p'] == ['g','u','u~','b','b~']
    # MG5 do_define expands aliases eagerly at definition time: initial keeps the earlier p.
    expanded = process_records(default + 'define initial = p\n' + final + gen)[2]
    assert expanded['initial'] == ['g', 'u', 'u~'] and expanded['p'] == ['g', 'u', 'u~', 'b', 'b~']
    with pytest.raises(ValueError):
        process_records(default + gen + final)


def test_single_decay_parentheses_keep_the_local_order_and_do_not_flatten_nested_trees():
    from nsbi_agent.physics.decay_chain import sample_label
    flat = 'e+ e- > h z QED=2, h > b b~ QED=1, z > mu+ mu- QED==1'
    wrapped = 'e+ e- > h z QED=2, (h > b b~) QED=1, (z > mu+ mu- QED==1)'
    assert parse_decay_chain(wrapped) == parse_decay_chain(flat)
    assert parse_decay_chain(wrapped)[1][1].selectors == {'QED': (1, 'exact')}
    assert sample_label(wrapped) == sample_label(flat)
    for other in ('e+ e- > h z, (h > z z, z > mu+ mu-)', 'e+ e- > h z, (h > b b~) extra',
                  'e+ e- > h z, (h > b b~ QED=1) QED=2'):
        assert parse_decay_chain(other) is None

