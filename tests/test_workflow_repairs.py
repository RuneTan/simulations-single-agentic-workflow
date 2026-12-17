"""Regression tests for the independent audit findings F1-F6 (2026-11-02).

Each test reproduces one control from the external report and asserts the fixed
behaviour: deferred/repaired/stale dispositions, failed run-record routing,
request-driven prompts, configurable analysis bins, experience hand-off to
operational stages and finish-time based job metrics.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from nsbi_agent.workflow import checks, jobs, prompts, runner
from nsbi_agent.workflow.agent import StageError
from nsbi_agent.workflow.graph import TaskController
from nsbi_agent.workflow.parameters import build_review
from nsbi_agent.workflow.state import PROJECT_ROOT, TaskStore, json_fingerprint


class FakeClient:
    def __init__(self, responses):
        self.responses = responses
        self.calls = 0
        self.inputs = []

    def chat(self, messages, tools=None, max_tokens=None):
        self.calls += 1
        self.inputs.append(list(messages))
        return self.responses.pop(0)


def _finish(stage, **declaration):
    arguments = {'stage': stage, 'complete': True, 'summary': 'stage done', **declaration}
    call = {'id': 'call-1', 'type': 'function',
            'function': {'name': 'finish_stage', 'arguments': json.dumps(arguments)}}
    return {'content': '', 'finish_reason': 'tool_calls', 'model': 'fake', 'latency_s': 0.0,
            'usage': {'prompt_tokens': 5, 'completion_tokens': 2}, 'tool_calls': [call]}


def _controller(tmp_path, client=None):
    store = TaskStore(tmp_path / 'workspace').create()
    task = {'task_type': 'generation',
            'runtime': {'max_repairs': 2, 'cores': 1, 'job_timeout_seconds': 60}}
    return TaskController(store, client, task)


def _review(number=3, digest='a' * 64, topics=('param_card',), status='needs_review'):
    return {'number': number, 'version': 1, 'phase': 'configuration', 'status': status,
            'path': '/audit/check-%s.json' % digest[:8], 'sha256': digest,
            'summary': {}, 'review_items': [{'topic': topic} for topic in topics],
            'errors': [], 'failed_checks': [], 'bindings': {'artifact_sha256': {}},
            'elapsed_s': 0.01}


@pytest.mark.parametrize('start_stage,job_outcome', [
    pytest.param('plan_resolve', None, id='before-confirmation'),
    pytest.param('check_cards', None, id='old-confirmation'),
    pytest.param('check_sample', None, id='missing-sample'),
    pytest.param('check_sample', 'malformed', id='malformed-sample'),
    pytest.param('await_job', 'finished', id='nonzero-job-exit'),
    pytest.param('await_job', 'lost', id='lost-job'),
])
@pytest.mark.parametrize('draft,corrected_process,review_process,feedback', [
    pytest.param(
        'p > e+ e-', 'p p > e+ e-', {'initial_state': ['p', 'p'], 'final_state': ['e+', 'e-']},
        ('process.beam_legs', 'two incoming MadGraph legs'), id='hadron-arity'),
    pytest.param(
        'e+ e- > e+ e-', 'p p > e+ e-', {'initial_state': ['p', 'p'], 'final_state': ['e+', 'e-']},
        ('process.beam_partons.1', 'nn23lo1'), id='hadron-species'),
    pytest.param(
        'p p > z h, z > e+ mu- QED=1', 'p p > z h, z > e+ e- QED=1',
        'p p > z h, z > e+ e- QED=1', ('e+ mu-', 'z > e+ e-'), id='decay-vertex'),
])
def test_invalid_plan_requires_repair_and_fresh_confirmation(
        tmp_path, monkeypatch, start_stage, job_outcome, draft, corrected_process, review_process, feedback):
    resume_old_confirmation = start_stage != 'plan_resolve'
    user_text = 'Generate electron pairs in a proton-proton collision.'
    initial = {'simulation.process': draft}
    corrected = {'simulation.process': corrected_process}
    responses = [_finish('plan_resolve', request=corrected)]
    if not resume_old_confirmation:
        responses.insert(0, _finish('plan_resolve', request=initial))
    client = FakeClient(responses)
    controller = _controller(tmp_path, client)
    form = {
        'values': {'simulation.generation.beam_types': [1, 1],
                   'simulation.model.restriction': 'full',
                   'production.qcd_order': 0, 'production.qed_order': 2,
                   'analysis.pair_pdg_ids': [11, -11], 'analysis.range_GeV': [60, 120]},
    }
    controller.task.update(user_request=user_text, parameter_form=form)
    controller.task['runtime']['require_parameter_review'] = True
    state = {'task_id': 'beam-repair', 'stage': 'plan_resolve', 'status': 'running',
             'parameter_seed': 17, 'user_request': user_text}
    if resume_old_confirmation:
        form['confirmation'] = 'old-confirmation'
        legacy_review = build_review(form['values'], initial, {}, 17, check_physics=False)
        request = legacy_review['request']
        state.update(
            stage=start_stage, request=request, request_sha256=json_fingerprint(request),
            parameter_confirmation=form['confirmation'],
            parameter_extraction={'version': json_fingerprint([user_text, 0]), 'schema_version': 2,
                                  'values': initial,
                                  'prefilled_orders': ['production.qcd_order', 'production.qed_order']},
        )
        if start_stage == 'check_cards':
            texts = {'process_card': f'generate {corrected_process}\n', 'run_card': '', 'param_card': ''}
            cards = {}
            for role, content in texts.items():
                path = controller.store.workspace / (role + '.dat')
                path.write_text(content, encoding='utf-8')
                cards[role] = str(path)
            state['cards'] = cards
        else:
            state['job'] = {'job_id': 'old-job', 'cwd': str(controller.store.workspace)}
            if job_outcome == 'malformed':
                events = controller.store.workspace / 'Events'
                events.mkdir()
                (events / 'events.lhe').write_text('<event>\n', encoding='utf-8')
            if start_stage == 'await_job':
                controller.store.write_json('jobs/old-job/job.json', state['job'])
                monkeypatch.setattr(controller.jobs, 'status', lambda job: {
                    **job, 'status': job_outcome, 'exit_code': 1 if job_outcome == 'finished' else None,
                    'elapsed_s': 0.1,
                })

    pending = controller.start(state)
    assert pending['stage'] == 'awaiting_user'
    assert pending['question_return'] == 'parameter_review'
    assert pending['parameter_confirmation'] is None
    assert pending.get('repairs', 0) == int(resume_old_confirmation)
    if start_stage == 'check_cards':
        assert pending['checks']['cards']['spec_status'] == 'failed'
    if start_stage in ('check_sample', 'await_job'):
        assert pending['job'] == {}
        assert pending['checks']['spec']['status'] == 'failed'
    for fragment in feedback:
        assert fragment in client.inputs[-1][1]['content']
    review = pending['parameter_review']
    assert not (review['errors'] or review['missing'] or review['conflicts'])
    def assert_process(process):
        if isinstance(review_process, dict):
            process = {field: process[field] for field in review_process}
        assert process == review_process

    assert_process(review['values']['simulation.process'])
    assert review['values']['simulation.generation.beam_types'] == [1, 1]
    assert review['values']['simulation.generation.seed'] == 17
    assert review['confirmation'] != form.get('confirmation')

    def stop_at_cards(current):
        assert current['parameter_confirmation'] == form['confirmation']
        assert_process(current['request']['simulation']['process'])
        return {'stage': 'done'}

    form['confirmation'] = review['confirmation']
    monkeypatch.setattr(controller, 'node_prepare_cards', stop_at_cards)
    assert controller.start({**pending, 'stage': 'plan_resolve', 'status': 'running'})['stage'] == 'done'
    assert client.calls == (1 if resume_old_confirmation else 2)


def test_card_only_conflict_still_repairs_cards(tmp_path, monkeypatch):
    controller = _controller(tmp_path)
    failed = {**_review(status='failed'), 'spec_status': 'succeeded', 'failed_checks': [
        ('run_card.nevents', '1000', '900')]}
    monkeypatch.setattr(checks, 'run_card_check', lambda *_: failed)

    updates = controller.node_check_cards({'task_id': 'card-repair'})

    assert updates['stage'] == 'prepare_cards'
    assert updates['repairs'] == 1
    assert updates['repair_feedback'] == {'check': 3, 'record': failed}


@pytest.mark.parametrize('process,beam_types,conflicts', [
    ('z > e+ e-', None, False),
    ('z > e+ e-', [0, 0], False),
    ('u u~ > t t~', [1, 1], False),
    ('e- p > e- u', [0, 1], False),
    ('u > t t~', [1, -1], True),
    ('e- > e- u', [0, 1], True),
])
def test_beam_arity_check_preserves_decay_and_explicit_flavour_channels(
        tmp_path, process, beam_types, conflicts):
    controller = _controller(tmp_path)
    request = {'simulation': {'process': process, 'generation': {'beam_types': beam_types}}}
    record = checks.run_spec_check(controller.store, {'request': request}, 1)
    assert any(name == 'process.beam_legs' for name, _, _ in record['failed_checks']) == conflicts


# -- F2: disposition protocol ------------------------------------------------
def test_deferred_disposition_pauses_task(tmp_path, monkeypatch):
    """A deferred topic pauses the task instead of advancing to launch."""
    client = FakeClient([_finish('dispositions', dispositions=[
        {'topic': 'param_card', 'disposition': 'deferred',
         'reason': 'User must choose the width convention.', 'evidence': []}])])
    controller = _controller(tmp_path, client)
    state = {'task_id': 'probe', 'pending_review': _review(),
             'disposition_return': 'launch', 'dispositions': [], 'dispositioned': [],
             'experience': {}}
    updates = controller.node_dispositions(state)
    assert updates['status'] == 'awaiting_user'
    assert updates['stage'] == 'awaiting_user'
    assert updates['pending_review']['number'] == 3
    assert updates['user_questions'][0]['topic'] == 'param_card'
    merged = {**state, **updates}
    assert runner._exit_code(merged) == runner.EXIT_AWAITING_USER


def _two_topic_review():
    return {'task_id': 'probe', 'pending_review': {
                'number': 3, 'version': 2, 'sha256': 'current-record', 'phase': 'run_record',
                'review_items': [{'topic': 'process'}, {'topic': 'cuts', 'examples': [{'item': 'cuts.scope'}]}]},
            'disposition_return': 'analyze_deliver', 'repairs': 0}


@pytest.mark.parametrize('repeat_all', [False, True])
def test_review_only_lists_top_level_topics_and_accepts_a_local_correction(tmp_path, repeat_all):
    first = {'topic': 'process', 'disposition': 'accepted', 'reason': 'matches the native program'}
    child = {'topic': 'cuts.scope', 'disposition': 'accepted', 'reason': 'reviewed the cut objects'}
    corrected = {**child, 'topic': 'cuts'}
    client = FakeClient([_finish('dispositions', dispositions=[first, child]),
                         _finish('dispositions', dispositions=([first] if repeat_all else []) + [corrected])])
    controller = _controller(tmp_path, client)
    updates = controller.node_dispositions(_two_topic_review())
    assert [d['topic'] for d in updates['dispositions']] == ['process','cuts']
    assert updates['dispositions'][0]['reason'] == first['reason']
    assert all(d['check_sha256'] == 'current-record' for d in updates['dispositions'])
    assert updates['stage'] == 'analyze_deliver' and 'repairs' not in updates
    assert client.calls == 2
    feedback = next(json.loads(m['content']) for m in client.inputs[1] if m['role'] == 'tool')
    assert feedback['missing_topics'] == ['cuts'] and feedback['retained_topics'] == ['process']
    assert 'cuts.scope' in feedback['error'] and feedback['retry_available']
    trace = [json.loads(l) for l in controller.store.trajectory_path.read_text().splitlines()]
    requests = [e for e in trace if e['kind'] == 'model_request']
    assert requests[0]['stage_run'] == requests[1]['stage_run']
    finish = next(t['function'] for t in requests[0]['tools'] if t['function']['name'] == 'finish_stage')
    row = finish['parameters']['properties']['dispositions']['items']
    assert row['properties']['topic']['enum'] == ['process','cuts']


def test_second_incomplete_submission_fails_without_another_model_turn(tmp_path):
    first = {'topic':'process','disposition':'accepted'}
    second = {'topic':'cuts.scope','disposition':'accepted'}
    client = FakeClient([_finish('dispositions', dispositions=[first]),
                         _finish('dispositions', dispositions=[second])])
    controller = _controller(tmp_path, client)
    with pytest.raises(StageError, match='Missing top-level topics: cuts'):
        controller.node_dispositions(_two_topic_review())
    assert client.calls == 2


def test_review_does_not_spend_retry_on_another_finish_from_the_same_batch(tmp_path):
    first = {'topic':'process','disposition':'deferred','reason':'Needs a decision.'}
    cut = {'topic':'cuts','disposition':'accepted'}
    batch = _finish('dispositions', dispositions=[first])
    other = _finish('dispositions', dispositions=[cut])['tool_calls'][0]
    batch['tool_calls'].append({**other, 'id':'call-2'})
    client = FakeClient([batch, _finish('dispositions', dispositions=[cut])])
    updates = _controller(tmp_path, client).node_dispositions(_two_topic_review())
    assert client.calls == 2 and updates['stage'] == 'awaiting_user'
    assert [q['topic'] for q in updates['user_questions']] == ['process']


def test_extra_and_duplicate_topics_cannot_advance_a_review(tmp_path):
    first = {'topic':'process','disposition':'accepted'}
    cut = {'topic':'cuts','disposition':'accepted'}
    client = FakeClient([_finish('dispositions', dispositions=[first,cut,{**cut,'topic':'unlisted'}]),
                         _finish('dispositions', dispositions=[cut, {**cut,'disposition':'repaired'}])])
    with pytest.raises(StageError, match='Duplicate topics: cuts'):
        _controller(tmp_path, client).node_dispositions(_two_topic_review())
    assert client.calls == 2


def test_user_decisions_resume_dispositions_without_model(tmp_path):
    """Recorded user decisions resolve a paused task without another model call."""
    controller = _controller(tmp_path, client=None)
    record = _review(digest='b' * 64)
    state = {'task_id': 'probe', 'pending_review': record,
             'disposition_return': 'launch', 'dispositions': [],
             'dispositioned': [], 'user_questions': [{'topic': 'param_card'}],
             'user_decisions': {'param_card': '/accept Keep the native width convention.'}}
    updates = controller.node_dispositions(state)
    assert updates['stage'] == 'launch'
    assert updates['pending_review'] is None
    assert updates['user_questions'] == []
    assert updates['dispositions'][-1]['decided_by'] == 'user'
    assert updates['dispositions'][-1]['check_sha256'] == record['sha256']


def test_repaired_disposition_returns_to_owning_stage(tmp_path, monkeypatch):
    """A repaired disposition triggers a recheck instead of advancing."""
    client = FakeClient([_finish('dispositions', dispositions=[
        {'topic': 'param_card', 'disposition': 'repaired',
         'reason': 'Fixed the card value.', 'evidence': []}])])
    controller = _controller(tmp_path, client)
    state = {'task_id': 'probe', 'pending_review': _review(),
             'disposition_return': 'launch', 'dispositions': [], 'dispositioned': [],
             'repairs': 0, 'experience': {}}
    updates = controller.node_dispositions(state)
    assert updates['stage'] == 'prepare_cards'
    assert updates['repairs'] == 1
    assert updates['repair_feedback']['check'] == 3


def test_stale_disposition_does_not_cover_a_new_check_version(tmp_path, monkeypatch):
    """A disposition bound to an old check hash never authorises a new version."""
    fresh = _review(number=3, digest='c' * 64, topics=('new_scale_choice',))
    monkeypatch.setattr(checks, 'run_card_check', lambda *args, **kwargs: dict(fresh))
    monkeypatch.setattr(TaskController, '_snapshot_cards', lambda *args, **kwargs: {})
    controller = _controller(tmp_path)
    old = {'check_number': 3, 'check_sha256': 'a' * 64, 'topics': ['param_card'],
           'disposition': 'accepted'}
    state = {'task_id': 'probe', 'card_version': 2, 'dispositioned': [3],
             'dispositions': [old], 'checks': {}, 'check_history': []}
    updates = controller.node_check_cards(state)
    assert updates['stage'] == 'dispositions'
    assert updates['pending_review']['sha256'] == fresh['sha256']

    same = _review(number=3, digest='d' * 64, topics=('param_card',))
    monkeypatch.setattr(checks, 'run_card_check', lambda *args, **kwargs: dict(same))
    bound = {'check_number': 3, 'check_sha256': same['sha256'], 'topics': ['param_card'],
             'disposition': 'accepted'}
    resolved = controller.node_check_cards({**state, 'dispositions': [bound]})
    assert resolved['stage'] == 'launch'


# -- F3: failed run-record configuration ------------------------------------
@pytest.mark.parametrize('checker', [3, 4], ids=['run-record', 'sample'])
def test_failed_post_run_check_sends_expected_and_actual_to_repair_model(tmp_path, monkeypatch, checker):
    sample = {'number': 4, 'status': 'succeeded', 'path': None, 'sha256': None,
              'summary': {}, 'review_items': [], 'errors': [], 'failed_checks': []}
    failed = _review(number=checker, digest='e' * 64, topics=(), status='failed')
    finding = ['run_card.nevents' if checker == 3 else 'lhe.event_count', '1000', '900']
    failed['failed_checks'] = [finding]
    if checker == 3:
        failed['phase'] = 'run_record'
        monkeypatch.setattr(checks, 'find_banner', lambda job: '/tmp/banner.txt')
        monkeypatch.setattr(checks, 'run_card_check', lambda *args, **kwargs: dict(failed))
    else:
        failed['phase'] = 'sample'
        sample = failed
        monkeypatch.setattr(checks, 'find_banner', lambda job: None)
    monkeypatch.setattr(checks, 'run_sample_check', lambda *args, **kwargs: dict(sample))
    client = FakeClient([_finish('prepare_cards', complete=False)])
    controller = _controller(tmp_path, client)
    state = {'task_id': 'probe', 'attempts': 1, 'repairs': 0, 'checks': {},
             'check_history': [], 'job': {}, 'dispositions': [],
             'dispositioned': [3], 'experience': {},
             'workspace': str(controller.store.workspace),
             'request': {'simulation': {'process': 'p p > mu+ mu-'}}}
    updates = controller.node_check_sample(state)
    assert updates['stage'] == 'prepare_cards'
    assert updates['repairs'] == 1
    assert updates['repair_feedback']['check'] == checker
    check_name = 'cards_run_record' if checker == 3 else 'sample'
    assert updates['checks'][check_name]['status'] == 'failed'

    with pytest.raises(StageError, match='prepare_cards finished with complete=false'):
        controller.node_prepare_cards({**state, **updates})
    messages, = client.inputs
    prompt = messages[1]['content']
    header = f'## Checker {checker} feedback from the previous attempt'
    start = prompt.index(header) + len(header)
    feedback, _ = json.JSONDecoder().raw_decode(prompt[start:].lstrip())
    assert feedback['failed_checks'] == [finding]
    assert feedback['phase'] == failed['phase']
    assert prompt.index(header) < prompt.index('Procedure:')
    assert 'Each failed_checks entry is [check, expected, actual].' in prompt


# -- F4: request-driven prompts and analysis settings -----------------------
def test_prompts_do_not_bake_the_t0_fixture_into_other_requests():
    """A different request must not inherit T0's beams, cuts or analysis values."""
    text = prompts.stage_plan('Generate p p > mu+ mu- with 200 events at 3000 GeV per beam.',
                              '/tmp/ws', None, None)
    for fixture in ('6500', '1000 events', '66.0', 'QED=2 QCD=0'):
        assert fixture not in text
    request = {'simulation': {'process': 'p p > mu+ mu-', 'model': {'model_id': 'X'},
                              'generation': {'nevents': 200, 'beam_energies_GeV': [3000.0, 3000.0]},
                              'eft': {}},
               'production': {'qcd_order': 0, 'qed_order': 2}}
    prepare = prompts.stage_prepare_cards(request, '/tmp/ws', 1, None, None)
    assert '6500' not in prepare and 'QED=2 QCD=0' not in prepare


@pytest.mark.parametrize('parameter_form', [False, True])
def test_planner_reports_excluded_hard_parton_scope(tmp_path, parameter_form):
    request = 'Apply the hard parton–lepton angular cut to b quarks as well as the light jets.'
    summary = 'At maxjetflavor=4, drjl cannot apply the requested b–lepton cuts.'
    client = FakeClient([_finish('plan_resolve', complete=False, summary=summary)])
    controller = _controller(tmp_path, client)
    controller.task['user_request'] = request
    state = {'task_id': 'probe', 'user_request': request, 'workspace': str(controller.store.workspace)}

    if parameter_form:
        controller.task['parameter_form'] = {}
        updates = controller.node_plan_resolve(state)
        assert updates['stage'] == 'awaiting_user'
        assert any(summary in error for error in updates['parameter_review']['errors'])
    else:
        with pytest.raises(StageError, match=summary):
            controller.node_plan_resolve(state)


def test_planner_field_scopes_are_explicit_in_initial_and_repair_prompts():
    initial = 'Run this task.'
    feedback = {'errors': ['Invalid request fields.']}
    for prompt in (
        prompts.stage_plan(initial, '/tmp/ws', None, None),
        prompts.stage_plan(initial, '/tmp/ws', None, feedback),
        prompts.stage_parameter_text(initial, {}, []),
        prompts.stage_parameter_text(initial, {}, [], review=feedback, draft={'production.qed_order': 7}),
    ):
        assert 'production.qed_order constrain only the hard-scattering production clause' in prompt
        assert 'Never add decay orders to the production values' in prompt
        assert 'polarization tags on the corresponding particle in simulation.process' in prompt
        assert 'Use production.me_frame for an explicitly requested rest frame' in prompt
        assert 'observable="boson_pt", particle=' in prompt
        assert 'Write each explicitly requested decay order in its own decay clause' in prompt
        assert '<production clause>, <first decay clause>, <second decay clause>' in prompt
        assert 'Put parton_scope inside the applicable cut object in simulation.generation.cuts' in prompt
        assert 'parton_scope="all_hard_partons"' in prompt
        assert 'parton_scope="native_jets"' in prompt
        assert 'drjl/drjlmax cannot cover b–lepton' in prompt
        assert 'selects exactly those particles in this process' in prompt
        assert 'Resolve what the request, supplied settings, prior answers and physics already determine' in prompt
        assert 'ask a follow-up if a consequential choice remains' in prompt
        assert 'Declare complete=false only when' in prompt and 'specific limitation' in prompt
        example = prompt.split('Example cut object (format only):\n', 1)[1].splitlines()[0]
        cut = json.loads(example)
        values = {'simulation.generation.cuts': [cut]}
        review = build_review(values, values, {}, 1, check_physics=False)
        assert not review['errors']
        assert cut['parton_scope'] == 'all_hard_partons'
        assert review['request']['simulation']['generation']['cuts'] == [cut]


def test_card_prompt_preserves_local_orders_and_enables_cuts_on_decay_products():
    process = 'e+ e- > w+{0} w-{T}, w+ > e+ ve QED=1, w- > mu- vm~ QED==1'
    cuts = [{'observable': 'charged_lepton_pair_delta_r', 'minimum': 0.3}]
    request = {
        'simulation': {'process': process, 'generation': {'cuts': cuts}},
        'production': {'qed_order': {'mode': 'exact', 'value': 2}, 'me_frame': [3, 4, 5, 6]},
    }
    wording = 'Apply the exclusion of QCD vertices throughout the process and its decays.'
    prompt = prompts.stage_prepare_cards(
        request, '/tmp/ws', 1, None, parameters_confirmed=True, request_text=wording)

    assert process in prompt
    assert wording in prompt
    assert 'Use the structured request for confirmed values' in prompt
    assert 'Preserve every explicit selector, operator and value in its own clause.' in prompt
    assert 'Preserve all polarization tags on their original legs' in prompt
    assert 'copy its external leg indices to the run-card me_frame list' in prompt
    assert 'workflow installs the generation hook for boson_pt' in prompt
    assert 'same order name once in each of several different clauses.' in prompt
    assert 'before its first top-level decay comma if present' in prompt
    assert 'Specified production selectors: QED==2.' in prompt
    assert 'process-wide exclusions to each decay clause too' in prompt
    assert 'Never drop a selector to make the command run.' in prompt
    assert 'For native generation cuts that apply to decay products, set .true. = cut_decays' in prompt
    assert 'pair cuts with one or more decay products, including lepton-parton cuts.' in prompt
    assert 'Otherwise keep the template value.' in prompt


def test_confirmed_process_and_measured_pair_are_independent(tmp_path):
    from nsbi_agent.optional.analysis_delivery import analysis_config, write_readout, sample_label
    request = {'simulation': {'process': 'u d > z{0} z u d QED=4, z > e+ e- QED=1, z > mu+ mu- QED=1'},
               'analysis': {'observable': 'm_mumu', 'pair_pdg_ids': [13, -13]}}
    config = analysis_config('run', request, 'events.lhe')
    assert config['sample_label'] == 'u d → z{0} z u d, z → e+ e-, z → mu+ mu-'
    assert config['observable'] == 'm_mumu'
    assert sample_label({'initial_state':['p','p'], 'final_state':['t','t~']}) == 'p p → t t~'
    nested = 'p p > t t~, (t > w+ b, w+ > mu+ vm)'
    assert sample_label(nested) == nested
    out = tmp_path / 'summary.md'
    write_readout(out, {'observable': 'm_mumu', 'observable_unit': 'GeV'}, config, [])
    assert out.read_text().count('Sample:') == 1 and 'm_mumu [GeV]' in out.read_text()


def test_legacy_analysis_defaults_do_not_assign_electrons_to_other_pairs():
    from nsbi_agent.optional.analysis_template import mass_settings
    assert mass_settings({})['pair_pdg_ids'] is None
    assert mass_settings({'observable': 'm_ee'})['pair_pdg_ids'] == [11, -11]
    assert mass_settings({'observable': 'm_bb'})['pair_pdg_ids'] is None
    assert mass_settings({'pair_pdg_ids': [13, -15]})['range_GeV'] is None


def test_parameter_prompt_distinguishes_free_decay_choices_from_inclusive_parton_aliases():
    prompt = prompts.stage_parameter_text('Produce a particle pair in proton collisions.', {}, [])
    assert 'call ask_user for the unresolved choices' in prompt
    assert 'language of the user request' in prompt
    assert 'the charge or decay flavour of a different parent' in prompt
    assert 'If several exclusive channels' in prompt and 'choice was not delegated' in prompt
    assert 'A subset of daughters defines only that subsystem' in prompt
    assert 'use both inclusive proton aliases' in prompt
    assert 'Keep inactive alias members' in prompt


@pytest.mark.parametrize('pair,observable', [([11, -11], 'm_ee'), ([13, -15], 'm_mutau')])
def test_analysis_template_honours_supplied_bins_and_range(tmp_path, pair, observable):
    """The analysis program uses request.analysis bins/range instead of T0 defaults."""
    lhe = tmp_path / 'events.lhe'
    lhe.write_text('''<LesHouchesEvents version="3.0">
<header><initrwgt><weight id="c1">p</weight></initrwgt></header>
<init>
11 -11 3000 3000 0 0 0 0 -1 1
1.0 0.1 1.0 1
</init>
<event>
2 1 1.0 80.0 0.007 0.118
11 1 0 0 0 0 0 0 40.0 0.0 0.0 40.0 0.0 0.0
-11 1 0 0 0 0 0 0 40.0 0.0 0.0 -40.0 0.0 0.0
<rwgt><wgt id="c1">2.0</wgt></rwgt>
</event>
</LesHouchesEvents>
''', encoding='utf-8')
    lhe.write_text(lhe.read_text().replace('\n11 1 ', f'\n{pair[0]} 1 ')
                                  .replace('\n-11 1 ', f'\n{pair[1]} 1 '))
    (tmp_path / 'analysis_config.json').write_text(json.dumps({
        'task_id': 'probe', 'sample_label': 'probe', 'event_file': str(lhe),
        'nevents': 1, 'seed': 7, 'observable': observable, 'pair_pdg_ids': pair, 'bins': 20,
        'range_GeV': [70.0, 110.0],
    }), encoding='utf-8')
    environment = dict(os.environ, MPLCONFIGDIR=str(tmp_path / 'mpl'))
    completed = subprocess.run([sys.executable, '-I', '-B',
                                str(PROJECT_ROOT / 'src/nsbi_agent/optional/analysis_template.py')],
                               cwd=tmp_path, env=environment, text=True,
                               capture_output=True, timeout=90)
    assert completed.returncode == 0, completed.stderr
    table = json.loads((tmp_path / 'analysis.json').read_text())
    assert table['bins'] == 20
    assert table['bin_edges'][0] == 70.0 and table['bin_edges'][-1] == 110.0
    assert table['range_GeV'] == [70.0, 110.0]
    assert table['dilepton_pairs'] == table['selected_pairs'] == 1
    assert all(f'PDG {pid}' in table['selection'] for pid in pair)
    import xml.etree.ElementTree as ET
    svg = ET.parse(tmp_path / 'plot.svg')
    assert 'probe' in ''.join(svg.find(".//*[@id='sample-title']").itertext())
    assert observable + ' [GeV]' in ''.join(svg.find(".//*[@id='observable-axis']").itertext())


# -- F5: experience hand-off -------------------------------------------------
def test_experience_is_supplied_to_operational_stages_and_recorded(tmp_path):
    controller = _controller(tmp_path)
    entry_sha = '1eeacf28ad4028167bb2d5300b124042759dc484056c41e2986d3bdbc962f7cd'
    state = {'experience': {'retrieval': {
        'content': 'Entry %s: diff the run card before submitting.' % entry_sha,
        'matched': [{'entry_sha256': entry_sha, 'score': 6, 'path': '/memory/x.json'}]}}}
    brief = controller._experience_retrieval(state)
    assert brief and entry_sha[:12] in brief['content']
    prompt = prompts.stage_prepare_cards({'simulation': {'process': 'p p > e+ e-',
                                                         'model': {},
                                                         'generation': {},
                                                         'eft': {}},
                                          'production': {}}, '/tmp/ws', 1, None, brief)
    assert entry_sha[:12] in prompt
    finished = {'summary': 'Applied experience %s: diffed the run card.' % entry_sha[:12]}
    updates = controller._record_experience_stage({**state, 'task_id': 'p'}, 'prepare_cards',
                                                  finished)
    usage = updates['experience']['stage_usage'][-1]
    assert usage['stage'] == 'prepare_cards' and usage['applied'] is True
    assert usage['entry_sha256'] == entry_sha


# -- F6: timing metrics ------------------------------------------------------
def test_job_elapsed_uses_finish_timestamp_not_query_time(tmp_path, monkeypatch):
    """A finished job's duration stays at finish-start even when queried later."""
    controller = _controller(tmp_path)
    job_id = 'finished-test-job'
    directory = controller.store.jobs_dir / job_id
    directory.mkdir(parents=True, exist_ok=True)
    exit_file = directory / 'exit_code'
    exit_file.write_text('0\n')
    finished_file = directory / 'finished_epoch'
    finished_file.write_text('103\n')
    (directory / 'job.log').write_text('finished\n')
    record = {'job_id': job_id, 'exit_code_file': str(exit_file),
              'finished_epoch_file': str(finished_file),
              'started_epoch': 100, 'pid': None, 'timeout_seconds': 60}
    with monkeypatch.context() as patch:
        patch.setattr(jobs.time, 'time', lambda: 110.0)
        first = controller.jobs.status(record)
        patch.setattr(jobs.time, 'time', lambda: 120.0)
        second = controller.jobs.status(record)
    assert first['status'] == second['status'] == 'finished'
    assert first['elapsed_s'] == second['elapsed_s'] == 3.0


def test_checker_seconds_include_all_history_versions(tmp_path):
    """checker_s sums every retained check (including failed versions), not just the latest."""
    store = TaskStore(tmp_path / 'workspace').create()
    state = {'task_id': 'probe', 'workspace': str(store.workspace), 'status': 'running',
             'stage': 'done', 'check_history': [
                 {'number': 1, 'status': 'succeeded', 'elapsed_s': 0.01},
                 {'number': 3, 'status': 'failed', 'elapsed_s': 0.02},
                 {'number': 3, 'status': 'needs_review', 'elapsed_s': 0.04}],
             'checks': {'environment': {'status': 'succeeded', 'elapsed_s': 0.01},
                        'cards': {'status': 'needs_review', 'elapsed_s': 0.04}},
             'timing': {}, 'started_at': '2026-11-02T00:00:00Z',
             'updated_at': '2026-11-02T00:00:10Z'}
    summary = runner._finalise(store, state, None, 0.5)
    assert summary['timing']['checker_s'] == 0.07
    assert summary['timing']['elapsed_wall_s'] == 10.0


def test_task_file_accepts_user_decisions(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, 'PROJECT_ROOT', tmp_path)
    task = {'task_id': 'paused-task', 'user_request': 'request',
            'workspace': str(tmp_path / 'workspace'),
            'user_decisions': {'param_card': 'keep native width'}}
    path = tmp_path / 'task.json'
    path.write_text(json.dumps(task))
    loaded = runner.load_task_file(path)
    assert loaded['user_decisions'] == {'param_card': 'keep native width'}
    task['user_decisions'] = {'param_card': 3}
    path.write_text(json.dumps(task))
    with pytest.raises(runner.TaskFileError):
        runner.load_task_file(path)


def test_resume_without_decision_keeps_task_paused(tmp_path, monkeypatch):
    """Resuming a paused task without a user decision stays at exit code 5."""
    monkeypatch.setattr(runner, 'PROJECT_ROOT', tmp_path)
    store = TaskStore(tmp_path / 'workspace').create()
    store.save_state({'task_id': 'paused', 'workspace': str(store.workspace),
                      'status': 'awaiting_user', 'stage': 'awaiting_user',
                      'user_questions': [{'topic': 'param_card', 'reason': 'choose width'}],
                      'user_decisions': {}, 'started_at': '2026-11-02T00:00:00Z',
                      'updated_at': '2026-11-02T00:00:00Z'})
    task = {'task_id': 'paused', 'user_request': 'request',
            'workspace': str(tmp_path / 'workspace')}
    path = tmp_path / 'task.json'
    path.write_text(json.dumps(task))
    summary = runner.run_resume(path)
    assert summary['status'] == 'awaiting_user'
    assert summary['exit_code'] == runner.EXIT_AWAITING_USER


def test_resume_with_decision_reenters_dispositions(tmp_path, monkeypatch):
    """A resume carrying the requested decisions re-enters the dispositions stage."""
    monkeypatch.setattr(runner, 'PROJECT_ROOT', tmp_path)
    store = TaskStore(tmp_path / 'workspace').create()
    store.save_state({'task_id': 'paused', 'workspace': str(store.workspace),
                      'status': 'awaiting_user', 'stage': 'awaiting_user',
                      'user_questions': [{'topic': 'param_card', 'reason': 'choose width'}],
                      'user_decisions': {}, 'started_at': '2026-11-02T00:00:00Z',
                      'updated_at': '2026-11-02T00:00:00Z'})
    task = {'task_id': 'paused', 'user_request': 'request',
            'workspace': str(tmp_path / 'workspace'),
            'user_decisions': {'param_card': 'keep native width'}}
    path = tmp_path / 'task.json'
    path.write_text(json.dumps(task))
    captured = {}

    def fake_execute(task_payload, task_store, state):
        captured.update(state)
        return {'status': 'completed', 'exit_code': 0, 'task_id': state.get('task_id')}

    monkeypatch.setattr(runner, '_execute', fake_execute)
    runner.run_resume(path)
    assert captured['stage'] == 'dispositions'
    assert captured['status'] == 'running'
    assert captured['user_decisions'] == {'param_card': 'keep native width'}
