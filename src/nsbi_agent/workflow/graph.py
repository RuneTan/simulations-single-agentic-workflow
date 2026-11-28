"""LangGraph stage graph for one single-Agent task.

The graph owns the *control* flow only: allocate workspace, run checker 1,
Agent resolves the request, run checker 2, Agent prepares cards, run checker 3,
launch a background job, await it, run checker 4 (+ recorded-banner check),
Agent analyses and delivers, optional experience admission via checker 5.
Every node persists the whole task state; ``resume`` re-enters the graph at the
saved stage, so a foreground exit after ``launch`` does not re-run anything.
"""
from __future__ import annotations

import hashlib
import json
import re
from secrets import randbelow
from subprocess import TimeoutExpired
import sys
import time
from pathlib import Path

from langgraph.graph import END, START, StateGraph

from nsbi_agent.artifact_readers import banner_sections, parse_lha, read_file, read_run_card
from nsbi_agent.boson_cuts import BOSON_PT, install_boson_pt_hook
from nsbi_agent.card_checks import CUT_FIELDS
from nsbi_agent.catalog import load_catalog
from nsbi_agent.decay_chain import process_channels
from nsbi_agent.tools.spec import reference_sm_inputs
from nsbi_agent.model_selection import select_identity, simulation_model_query
from nsbi_agent.workflow import checks, experience
from nsbi_agent.workflow.analysis import (analysis_config, check_analysis_table, is_standalone_decay, per_bin_spectrum, plot_standard,
                                          sample_label, standard_plot, write_readout)
from nsbi_agent.workflow.templates.analysis import read_init
from nsbi_agent.workflow.card_review import checklist
from nsbi_agent.workflow.card_preparation import NoDiagrams, prepare_confirmed
from nsbi_agent.workflow.dispositions import top_level_topics
from nsbi_agent.workflow.agent import StageError, UserInputRequested, run_stage
from nsbi_agent.workflow.jobs import JobManager, cold_launch_signature, load_job
from nsbi_agent.workflow.model_client import ModelClient, ModelConfigurationError
from nsbi_agent.workflow.parameters import (FIELDS, MODEL_DEFAULT, ORDER_FIELDS, build_review, check_values,
                                            inherited_production_orders)
from nsbi_agent.workflow.prompts import (stage_analysis, stage_dispositions, stage_experience,
                                         stage_parameter_text, stage_plan, stage_prepare_cards)
from nsbi_agent.workflow import shower
from nsbi_agent.workflow.state import (PROJECT_ROOT, TaskState, TaskStore, json_fingerprint,
                                       read_json, sha256_file, utc_now)
from nsbi_agent.workflow.tools import FORM_TOOLS, ToolBox

NODE_NAMES = ('allocate', 'check_environment', 'plan_resolve', 'check_spec',
              'prepare_cards', 'inject_fixture', 'check_cards', 'dispositions',
              'launch', 'await_job', 'check_sample', 'shower', 'analyze_deliver',
              'experience', 'done', 'failed', 'awaiting_user')
PARAMETER_EXTRACTION_SCHEMA_VERSION = 2


class TaskController:
    """Node implementations plus the state bookkeeping they share."""

    def __init__(self, store: TaskStore, client: ModelClient, task: dict):
        self.store = store
        self.client = client
        self.task = task
        self.jobs = JobManager(store, (task.get('runtime') or {}).get('cores'))

    # -- helpers ---------------------------------------------------------
    @property
    def gates_enabled(self) -> bool:
        return (self.task.get('runtime') or {}).get('gates_enabled', True)

    @property
    def max_repairs(self) -> int | None:
        value = (self.task.get('runtime') or {}).get('max_repairs', 2)
        return int(value) if value is not None else None

    def _can_repair(self, state: TaskState) -> bool:
        return self.max_repairs is None or int(state.get('repairs') or 0) < self.max_repairs

    @property
    def job_timeout(self) -> int:
        return int((self.task.get('runtime') or {}).get('job_timeout_seconds', 3600))

    def _record_check(self, state: TaskState, key: str, record: dict) -> dict:
        checks_map = dict(state.get('checks') or {})
        checks_map[key] = record
        history = list(state.get('check_history') or [])
        history.append(record)
        return {'checks': checks_map, 'check_history': history}

    def _fail(self, message: str) -> dict:
        return {'stage': 'failed', 'status': 'failed', 'exit_code': 1, 'message': message}

    @staticmethod
    def _inside(path: str | None, root: Path) -> Path:
        if not path:
            raise StageError('missing artifact path')
        candidate = Path(path)
        if not candidate.is_absolute():
            raise StageError('artifact path must be absolute: ' + path)
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root.resolve()):
            raise StageError('artifact outside the task workspace: ' + str(resolved))
        if not resolved.is_file():
            raise StageError('artifact does not exist: ' + str(resolved))
        return resolved

    def _run_agent_stage(self, state: TaskState, stage: str, prompt: str, *,
                         allowed_tools: frozenset[str] | None = None, review_topics: tuple | None = None) -> dict:
        toolbox = ToolBox(self.store, self.jobs)
        budgets = {'prepare_cards': (16, 2200), 'analyze_deliver': (14, 3000),
                   'plan_resolve': (10, 1800), 'dispositions': (6, 1400),
                   'experience': (6, 1600)}
        max_steps, max_tokens = budgets.get(stage, (10, 1600))
        runtime = self.task.get('runtime') or {}
        if runtime.get('require_card_review', True):
            if stage == 'prepare_cards':
                allowed_tools = frozenset({'search_manual', 'export_process', 'write_file', 'read_file',
                                           'list_dir', 'finish_stage'})
                attempt = int(state.get('attempts') or 0) + 1
                toolbox.export_context = (state['request'],
                                          self.store.attempt_dir(attempt))
            elif stage == 'dispositions':
                allowed_tools = frozenset({'read_file', 'list_dir', 'finish_stage'})
            elif stage == 'plan_resolve' and allowed_tools is None:
                allowed_tools = frozenset({'search_manual', 'read_file', 'list_dir', 'write_file',
                                           'ask_user', 'finish_stage'})
        # Preserve explicit replay settings when a task supplies a multiplier.
        multiplier = runtime.get('agent_budget_multiplier', 3)
        if multiplier is None:
            max_steps = max_tokens = None
            limit = 'This stage has no local model-turn cap.'
        else:
            max_steps *= multiplier
            max_tokens *= multiplier
            limit = f'This stage allows up to {max_steps} model turns.'
        prompt = f'{limit} Use the turns needed to complete the stage.\n\n{prompt}'
        self.store.trace('stage_budget', stage=stage, multiplier=multiplier,
                         token_multiplier=multiplier, max_steps=max_steps, max_tokens=max_tokens)
        options = {'max_steps': max_steps, 'max_tokens': max_tokens}
        if not self.gates_enabled:
            options['gates_enabled'] = False
        if allowed_tools is not None:
            options['allowed_tools'] = allowed_tools
        if review_topics is not None:
            options['review_topics'] = review_topics
        finished = run_stage(self.store, self.client, stage, prompt, toolbox, **options)
        if toolbox.export_context is not None:
            if toolbox.exported is None:
                raise StageError('Card preparation must export a native process before submission')
            finished.update(artifacts=toolbox.exported['artifacts'], proposed_job=toolbox.exported['proposed_job'])
        self.store.event('stage_finished', stage=stage, summary=finished.get('summary', '')[:800])
        return finished

    # -- post-audit helpers ---------------------------------------------
    def _review_resolved(self, state: TaskState, record: dict) -> bool:
        """True only if an earlier disposition covers this exact check record.

        Audit F2: dispositions are bound to the check number, version and record
        hash; a new check version with new topics is never covered by an older
        disposition for the same tool number.
        """
        digest = record.get('sha256')
        if not digest:
            return False
        topics = {group.get('topic') for group in record.get('review_items') or []}
        if not topics:
            return False
        for item in state.get('dispositions') or []:
            if item.get('check_number') != record.get('number'):
                continue
            if item.get('check_sha256') != digest:
                continue
            covered = set(item.get('topics') or [item.get('topic')])
            if topics <= covered:
                return True
        return False

    @staticmethod
    def _owner_stage(number) -> str:
        return {2: 'plan_resolve', 3: 'prepare_cards', 4: 'prepare_cards'}.get(number, 'prepare_cards')

    @staticmethod
    def _experience_retrieval(state: TaskState) -> dict | None:
        retrieval = (state.get('experience') or {}).get('retrieval') or {}
        return retrieval if retrieval.get('content') else None

    def _record_experience_stage(self, state: TaskState, stage: str, finished: dict) -> dict:
        """Record whether the supplied experience was actually applied in a stage (F5)."""
        retrieval = self._experience_retrieval(state)
        if not retrieval:
            return {}
        entry = dict(state.get('experience') or {})
        usage = list(entry.get('stage_usage') or [])
        summary = str(finished.get('summary') or '')
        matched = retrieval.get('matched') or []
        applied = None
        for item in matched:
            if item['entry_sha256'][:12] in summary:
                applied = item['entry_sha256']
                break
        usage.append({'stage': stage, 'entry_sha256': applied or matched[0]['entry_sha256'],
                      'applied': bool(applied), 'summary': summary[:300]})
        entry['stage_usage'] = usage
        return {'experience': entry}

    @staticmethod
    def _retained_check(record):
        if not record.get('path'):
            return {}
        raw = Path(record['path']).read_bytes()
        if hashlib.sha256(raw).hexdigest() != record.get('sha256'):
            raise ValueError('Retained checker result changed: ' + record['path'])
        return json.loads(raw)

    def _verified_configuration(self, state: TaskState, event_file: str | None = None) -> dict:
        """Authoritative configuration for the analysis summary (audit F1/F4)."""
        request = state.get('request') or {}
        simulation = request.get('simulation') or {}
        generation = simulation.get('generation') or {}
        eft = simulation.get('eft') or {}
        checks = state.get('checks') or {}
        recorded_run = {}
        recorded_params = {}
        run_record = checks.get('cards_run_record') or {}
        stored = self._retained_check(run_record)
        data = stored.get('data') or {}
        run = data.get('actual_run_settings') or {}
        params = data.get('actual_parameters') or {}
        source = run_record.get('path') if run else None
        banners = list(Path(event_file).parent.glob('*_banner.txt')) if event_file else []
        if len(banners) == 1:
            try:
                banner = self._inside(str(banners[0]), self.store.workspace)
                checked = next((a for a in stored.get('artifacts', [])
                                if a['role'] == 'banner' and a['path'] == str(banner)), {})
                sections = {}
                if checked or (not self.gates_enabled and not run_record):
                    content, digest = read_file(str(banner))
                    if digest == checked.get('sha256') or not checked:
                        sections = banner_sections(content)
                if 'mgruncard' in sections:
                    run = read_run_card(sections['mgruncard'])
                    source = str(banner)
                model = simulation.get('model') or {}
                if 'slha' in sections and model.get('model_id'):
                    catalog, _ = load_catalog(model['model_id'], model.get('version'), model.get('collection', 'tutorial'))
                    slha = parse_lha(sections['slha'])
                    params = {name: slha[coord] for name, row in catalog['parameters'].items()
                              if (coord := (row['block'], tuple(row['code']))) in slha}
            except (OSError, ValueError):
                pass  # Retain available readings; a missing setting stays unreported.
        cut_keys = [key for cut in generation.get('cuts') or []
                    for key in CUT_FIELDS.get(cut.get('observable'), ())]
        for key in ('nevents', 'iseed', 'lpp1', 'lpp2', 'ebeam1', 'ebeam2', 'pdlabel',
                    'lhaid', 'fixed_ren_scale', 'fixed_fac_scale', 'scale',
                    'dynamical_scale_choice', 'dsqrt_q2fact1', 'dsqrt_q2fact2', 'bwcutoff', 'maxjetflavor',
                    'me_frame', 'cut_decays', *cut_keys):
            if key in run:
                recorded_run[key] = run[key]
        if 'LambdaSMEFT' in params:
            recorded_params['LambdaSMEFT'] = params['LambdaSMEFT']
        coefficients = {}
        for name in (eft.get('coefficients') or {}):
            if name in params:
                coefficients[name] = params[name]
        if coefficients:
            recorded_params['coefficients'] = coefficients
        for name in simulation.get('sm_inputs') or {}:
            if name in params:
                recorded_params[name] = params[name]
        sample_reading = {}
        sample_check = checks.get('sample') or {}
        try:
            sample_stored = read_json(sample_check['path']) if sample_check.get('path') else {}
        except (OSError, ValueError):
            sample_stored = {}
        sample_data = sample_stored.get('data') or {}
        if sample_data:
            sample_reading = {'events': sample_data.get('events'),
                              'nominal': sample_data.get('nominal'),
                              ('init_partial_width_GeV' if is_standalone_decay(simulation.get('process'))
                               else 'init_cross_section_pb'): [
                                  row.get('reported_cross_section_pb')
                                  for row in (sample_data.get('init') or {}).get('processes') or []]}
        process = simulation.get('process')
        return {
            'sample_label': ' / '.join(sample_label(channel) for channel in process_channels(process)),
            'process': process,
            'model': simulation.get('model'),
            'production': request.get('production'),
            'generation': {key: generation.get(key) for key in
                           ('nevents', 'seed', 'beam_energies_GeV', 'beam_types',
                            'pdf', 'cuts')},
            'eft': eft,
            'recorded_run_card': recorded_run,
            'recorded_run_source': source,
            'run_field_meanings': {'bwcutoff': 'mass window in units of the resonance width (dimensionless)',
                                   'me_frame': 'external leg indices defining the polarization frame'},
            'recorded_param_card': recorded_params,
            'sample_reading': sample_reading,
            'scope_note': 'Use recorded card values and their units for actual settings; generation.cuts describes the request.',
        }

    def _stage_seconds(self, state: TaskState, stage: str, started: float) -> dict:
        timing = dict(state.get('timing') or {})
        stages = dict(timing.get('stages') or {})
        stages[stage] = round(stages.get(stage, 0.0) + time.time() - started, 2)
        timing['stages'] = stages
        return timing

    # -- nodes -----------------------------------------------------------
    def node_allocate(self, state: TaskState) -> dict:
        self.store.create()
        (self.store.workspace / 'request.txt').write_text(state['user_request'], encoding='utf-8')
        self.store.write_json('task.snapshot.json', self.task)
        query = {
            'task': self.task.get('task_type', 'generation'),
            'backend': 'madgraph 2.9.27',
            'model': (self.task.get('parameter_form') or {}).get('values', {}).get('simulation.model.model_id', ''),
            'beams': 'proton proton 6500 GeV',
            'request': state['user_request'][:400],
        }
        retrieval = experience.retrieve(self.store, query)
        return {
            'stage': 'check_environment' if self.gates_enabled else 'plan_resolve',
            'status': 'running',
            'original_request_sha256': sha256_file(self.store.workspace / 'request.txt'),
            'experience': {'retrieval': retrieval, 'used_by_model': None},
            'started_at': state.get('started_at') or utc_now(),
            'message': 'workspace allocated; experience retrieved',
        }

    def node_check_environment(self, state: TaskState) -> dict:
        record = checks.run_environment_check(self.store)
        updates = self._record_check(state, 'environment', record)
        if record['status'] == 'succeeded':
            updates['stage'] = 'plan_resolve'
        else:
            updates.update(self._fail('checker 1 failed: ' + '; '.join(record['errors'])))
        return updates

    def node_plan_resolve(self, state: TaskState) -> dict:
        if 'parameter_form' in self.task:
            return self._plan_parameters(state)
        feedback = state.get('repair_feedback')
        feedback = feedback['record'] if feedback and feedback.get('check') == 2 else None
        retrieval = (state.get('experience') or {}).get('retrieval')
        prompt = stage_plan(state['user_request'], state['workspace'], retrieval, feedback,
                            state.get('clarifications'))
        try:
            finished = self._run_agent_stage(state, 'plan_resolve', prompt)
        except UserInputRequested as pause:
            return self._pause_planning(state.get('clarifications') or [], pause)
        artifacts = finished.get('artifacts') or {}
        request_path = self._inside(artifacts.get('request'), self.store.workspace)
        defaults_path = self._inside(artifacts.get('defaults'), self.store.workspace)
        request = read_json(request_path)
        if not isinstance(request.get('simulation'), dict):
            raise StageError('request.json must contain a simulation object')
        options = request['simulation'].get('shower')
        if isinstance(options, dict) and options.get('dipole_recoil') is True:
            commands = shower.shower_commands(options)
            if commands != options.get('decays', []):
                options['decays'] = commands
                self.store.write_json(str(request_path.relative_to(self.store.workspace)), request)
        summary = str(finished.get('summary') or '')
        retrieval = state.get('experience') or {}
        matched = (retrieval.get('retrieval') or {}).get('matched') or []
        used = any(item['entry_sha256'][:12] in summary for item in matched)
        updates = {
            'request': request,
            'request_file': str(request_path),
            'defaults': read_json(defaults_path),
            'plan_summary': summary,
            'request_sha256': json_fingerprint(request),
            'experience': {**retrieval, 'used_by_model': used, 'plan_summary': summary},
            'stage': 'check_spec' if self.gates_enabled else 'prepare_cards',
            'repair_feedback': None,
        }
        updates.update(self._record_experience_stage({**state, **updates}, 'plan_resolve', finished))
        return updates

    def _pause_planning(self, clarifications: list, pause: UserInputRequested) -> dict:
        question = {'topic': 'clarification_%03d' % (len(clarifications) + 1), **pause.question}
        self.store.event('user_question', stage='plan_resolve', **question)
        return {'stage': 'awaiting_user', 'status': 'awaiting_user', 'exit_code': 5,
                'question_return': 'plan_resolve', 'user_questions': [question],
                'message': question['question']}

    def _plan_parameters(self, state: TaskState) -> dict:
        form = self.task['parameter_form']
        user_text = self.task['user_request'].strip()
        text_version = json_fingerprint([user_text, form.get('text_revision', 0)])
        extraction = dict(state.get('parameter_extraction') or {})
        checker_repair_version = extraction.get('checker_repair_version')
        clarifications = state.get('clarifications') or []
        text_changed = extraction.get('version') != text_version
        if str(extraction.get('error', '')).startswith('model call failed in stage '):
            extraction.pop('error', None)
            extraction.pop('values', None)
        if text_changed:
            clarifications = []
        prefilled = form.get('values', {})
        prefilled_orders = {field for field in ORDER_FIELDS if field in prefilled}
        previous_orders = set(extraction.get('prefilled_orders') or ())
        inherited = inherited_production_orders(prefilled_orders | previous_orders, user_text, clarifications)
        inherited_orders = inherited & prefilled_orders

        def sourced_values(values, inherited_fields):
            if inherited_fields and isinstance(values, dict):
                return {key: value for key, value in values.items() if key not in inherited_fields}
            return values

        if 'values' in extraction:
            # Older drafts may include an inferred order from a then-prefilled field.
            extraction['values'] = sourced_values(extraction['values'], inherited & previous_orders)
        extracted_fields = (extraction.get('values') or {}).keys()
        # Drop stale inference on a new prefill and infer on reset only if no explicit value was extracted.
        order_context_changed = bool((prefilled_orders - previous_orders) & extracted_fields or
                                     previous_orders - prefilled_orders - extracted_fields)
        if (text_changed or extraction.get('schema_version') != PARAMETER_EXTRACTION_SCHEMA_VERSION
                or order_context_changed):
            extraction = {'version': text_version, 'schema_version': PARAMETER_EXTRACTION_SCHEMA_VERSION}
            if checker_repair_version is not None:
                extraction['checker_repair_version'] = checker_repair_version
        extraction['prefilled_orders'] = sorted(prefilled_orders)
        kept = form.get('kept', {})
        seed = state.get('parameter_seed') or (randbelow(900_000) + 1)
        updates = {'parameter_extraction': extraction, 'clarifications': clarifications,
                   'user_request': user_text, 'parameter_seed': seed, 'parameter_review': None,
                   'parameter_confirmation': None}

        def review_defaults(review):
            return {key: {'value': review['values'][key], 'source': source}
                    for key, source in review['sources'].items()
                    if not source.startswith(('手填', '文字'))}

        def extract(**feedback):
            preview = build_review(prefilled, {}, kept, seed, check_physics=False,
                                   include_reference_inputs=True)
            defaults = review_defaults(preview)
            if preview.get('reference_p_members'):
                process_default = defaults.setdefault('simulation.process', {'source': 'MadGraph proc_card.mg5 模板'})
                process_default['implicit_p_members'] = preview['reference_p_members']
                if preview['values'].get('simulation.generation.beam_types') == [1, 1]:
                    process_default['default_initial_state'] = {
                        'value': ['p', 'p'], 'when': 'two proton beams with no requested incoming flavour restriction'}
            sm_key = 'simulation.sm_inputs'
            overrides = preview['values'].get(sm_key)
            if isinstance(overrides, dict):
                reference = {name: value for name, value in preview.get('reference_sm_inputs', {}).items()
                             if name not in overrides}
                if reference:
                    defaults.setdefault(sm_key, {'source': MODEL_DEFAULT})['reference_values'] = reference
            prompt = stage_parameter_text(user_text, FIELDS, clarifications, prefilled=prefilled,
                                          defaults=defaults, initial_missing=preview['missing'],
                                          inherited_orders=inherited_orders, **feedback)
            result = self._run_agent_stage(state, 'plan_resolve', prompt,
                                           allowed_tools=FORM_TOOLS)
            return sourced_values(result.get('request'), inherited_orders)

        def merged_review():
            return build_review(prefilled, extraction.get('values', {}), kept, seed,
                                check_physics=self.gates_enabled, inherited_orders=inherited_orders,
                                user_statements=[user_text, *(item['answer'] for item in clarifications)])

        def schedule_repair(review, errors, checker_record=None):
            repair_review = {name: review[name] for name in ('values', 'sources', 'missing', 'conflicts')}
            repair_review['errors'] = errors
            if checker_record is not None:
                repair_review['checker_feedback'] = checker_record
            extraction['repair_review'] = repair_review
            self.store.event('parameter_repair_started', stage='plan_resolve',
                             missing=list(review['missing']), conflicts=list(review['conflicts']),
                             error_count=len(errors))

        review = None
        feedback = state.get('repair_feedback') or {}
        checker_record = feedback.get('record') if feedback.get('check') == 2 else None
        try:
            if (user_text or clarifications) and 'values' not in extraction:
                # A malformed result still provides precise feedback for one repair.
                candidate = extract()
                try:
                    extraction['values'] = check_values(candidate)
                except ValueError as error:
                    extraction.update(values={}, error=str(error))
                review = merged_review()
                errors = review['errors'] + ([extraction['error']] if 'error' in extraction else [])
                if review['missing'] or review['conflicts'] or errors:
                    schedule_repair(review, errors)

            if user_text and checker_record and checker_record.get('status') == 'failed':
                if review is None:
                    review = merged_review()
                checked_sha = (checker_record.get('bindings') or {}).get('request_sha256') or state.get('request_sha256')
                version = checker_record.get('version') or state.get('spec_version') or 0
                if json_fingerprint(review['request']) != checked_sha:
                    if (extraction.get('repair_review') or {}).get('checker_feedback'):
                        extraction.pop('repair_review')
                elif checker_repair_version != version:
                    schedule_repair(review, review['errors'] + (checker_record.get('errors') or []),
                                    checker_record)
                    extraction['checker_repair_version'] = version

            if (user_text or clarifications) and 'repair_review' in extraction:
                review = None
                # Keep the original draft and feedback across an ask_user pause.
                extraction['values'] = check_values(extract(review=extraction['repair_review'],
                                                           draft=extraction['values']))
                extraction.pop('repair_review')
                extraction.pop('error', None)
        except UserInputRequested as pause:
            return {**updates, **self._pause_planning(clarifications, pause)}
        except (StageError, ValueError) as error:
            extraction.setdefault('values', {})
            extraction.pop('repair_review', None)
            extraction['error'] = str(error)

        if review is None:
            review = merged_review()
        request = review.pop('request')
        request_sha = json_fingerprint(request)
        if extraction.get('error'):
            review['errors'].append('文字解析：' + extraction['error'] + '。可用 /text 修改、重试或清空。')
        if checker_record and request_sha == state.get('request_sha256'):
            review['errors'].extend(checker_record.get('errors') or [])
        review['text'] = user_text
        corrections = [item['answer'] for item in clarifications if item.get('topic', '').startswith('card_review_')]
        if corrections:
            review['card_review_feedback'] = corrections
        review['confirmation'] = json_fingerprint({
            'form': review, 'request_sha256': request_sha,
            'text_version': text_version, 'spec_version': state.get('spec_version', 0),
        })
        ready = not (review['missing'] or review['conflicts'] or review['errors'])
        if not ready or form.get('confirmation') != review['confirmation']:
            return {**updates, 'stage': 'awaiting_user', 'status': 'awaiting_user', 'exit_code': 5,
                    'question_return': 'parameter_review', 'user_questions': [],
                    'parameter_review': review, 'message': '等待编辑或确认仿真参数。'}

        defaults = review_defaults(review)
        request_path = self.store.write_json('request.json', request)
        self.store.write_json('defaults.json', defaults)
        self.store.write_json('parameter_confirmation.json', {
            **review, 'request_sha256': request_sha, 'confirmed_at': utc_now(),
            'clarifications': clarifications, 'kept': form.get('kept', {}),
        })
        text_path = self.store.workspace / 'request.txt'
        text_path.write_text(user_text, encoding='utf-8')
        self.store.event('parameter_confirmed', request_sha256=request_sha,
                         confirmation=review['confirmation'])
        return {**updates, 'request': request, 'request_file': str(request_path),
                'request_sha256': request_sha, 'original_request_sha256': sha256_file(text_path),
                'defaults': defaults, 'parameter_confirmation': review['confirmation'],
                'human_interventions': int(state.get('human_interventions') or 0) + 1,
                'question_return': None, 'user_questions': [], 'repair_feedback': None,
                'stage': 'check_spec' if self.gates_enabled else 'prepare_cards',
                'message': '已确认仿真参数。'}

    def node_check_spec(self, state: TaskState) -> dict:
        version = int(state.get('spec_version') or 0) + 1
        record = checks.run_spec_check(self.store, state, version)
        updates = self._record_check(state, 'spec', record)
        updates['spec_version'] = version
        if record.get('intent_sha256'):
            updates['intent_sha256'] = record['intent_sha256']
        status = record['status']
        if status == 'succeeded':
            updates.update(stage='prepare_cards', repair_feedback=None)
        elif status == 'failed':
            if self._can_repair(state):
                updates.update(repairs=int(state.get('repairs') or 0) + 1,
                               stage='plan_resolve',
                               repair_feedback={'check': 2, 'record': record})
            else:
                updates.update(self._fail('checker 2 failed and the repair budget is exhausted'))
        elif self._review_resolved(state, record):
            updates['stage'] = 'prepare_cards'
        else:
            updates.update(stage='dispositions', pending_review=record,
                           disposition_return='prepare_cards')
        return updates

    def node_prepare_cards(self, state: TaskState) -> dict:
        confirmed = bool(state.get('parameter_confirmation'))
        if 'parameter_form' in self.task and (
            not confirmed or state.get('request_sha256') != json_fingerprint(state.get('request'))
        ):
            raise StageError('The parameter form must be confirmed before writing cards.')
        attempt = int(state.get('attempts') or 0) + 1
        feedback = state.get('repair_feedback')
        feedback = feedback['record'] if feedback and feedback.get('check') in (3, 4) else None
        prompt = stage_prepare_cards(state['request'], state['workspace'], attempt, feedback,
                                     self._experience_retrieval(state), parameters_confirmed=confirmed,
                                     request_text=state.get('user_request'),
                                     human_review=(self.task.get('runtime') or {}).get('require_card_review', True))
        finished = None
        failed = (feedback or {}).get('failed_checks') or []
        short_run = bool(failed) and all(
            len(row) == 3 and row[0] == 'sample.event_count'
            and str(row[1]).isdigit() and str(row[2]).isdigit() and 0 < int(row[2]) < int(row[1])
            for row in failed)
        if confirmed and ((not feedback and attempt == 1) or short_run):
            try:
                target = self.store.workspace / 'attempts' / f'{attempt:03d}'
                if short_run:
                    finished = prepare_confirmed(state['request'], target, hard_survey=min(2, attempt - 1))
                    self.store.event('short_sample_integration_retry', failures=failed, attempt=attempt)
                else:
                    effort = (self.task.get('runtime') or {}).get('integration_effort', 0)
                    finished = (prepare_confirmed(state['request'], target, hard_survey=effort)
                                if effort else prepare_confirmed(state['request'], target))
            except NoDiagrams as error:
                if self.gates_enabled and self._can_repair(state):
                    record = {'number': 2, 'version': state.get('spec_version', 0) + 1, 'status': 'failed',
                              'bindings': {'request_sha256': state['request_sha256']},
                              'failed_checks': [['native_process', 'at least one amplitude for the confirmed channel', str(error)]]}
                    self.store.event('confirmed_process_rejected', diagnostic=str(error))
                    return {'stage': 'plan_resolve', 'attempts': attempt, 'parameter_confirmation': None,
                            'repair_feedback': {'check': 2, 'record': record}, 'repairs': int(state.get('repairs') or 0) + 1}
                prompt += '\nMadGraph rejected the confirmed process:\n' + str(error)
            except (KeyError, TypeError, ValueError, OSError, TimeoutExpired) as error:
                self.store.event('native_card_fallback', reason=str(error))
                prompt += '\nThe native LO preparation deferred this task: ' + str(error)
            else:
                self.store.event('native_cards_prepared', attempt=attempt)
        if finished is None:
            simulation = state['request']['simulation']
            try:
                query = simulation_model_query(simulation.get('model') or {})
                model = select_identity(query)
                catalog, _ = load_catalog(model['model_id'], model['version'], query.collection)
                sm = {**reference_sm_inputs(catalog, simulation.get('model', {}).get('restriction')), **(simulation.get('sm_inputs') or {})}
                prompt += '\nSM inputs at full precision from the selected UFO and request overrides: ' + json.dumps(sm)
            except (KeyError, ValueError, OSError):
                pass  # Other model formats remain on the general card-authoring path.
            finished = self._run_agent_stage(state, 'prepare_cards', prompt)
        artifacts = finished.get('artifacts') or {}
        cards = {name: str(self._inside(artifacts.get(name), self.store.workspace))
                 for name in ('param_card', 'run_card', 'process_card')}
        proposed = finished.get('proposed_job') or {}
        script = self._inside(proposed.get('script'), self.store.workspace)
        cwd = Path(proposed.get('cwd') or '').resolve()
        if not cwd.is_dir() or not cwd.is_relative_to(self.store.workspace):
            raise StageError('proposed job working directory must be a task workspace directory')
        if state['request']['simulation'].get('reweighting'):
            cards['reweight_card'] = str(self._inside(str(cwd / 'Cards/reweight_card.dat'), self.store.workspace))
        expected = [str(Path(item).resolve()) for item in (proposed.get('expected_outputs') or [])]
        if any(not Path(path).is_relative_to(self.store.workspace) for path in expected):
            raise StageError('job outputs must stay inside the task workspace')
        updates = {
            'attempts': attempt,
            'card_version': attempt,
            'cards': cards,
            'proposed_job': {'script': str(script), 'cwd': str(cwd), 'expected_outputs': expected,
                             'process_card_sha256': sha256_file(Path(cards['process_card'])),
                             'command': 'bash ' + str(script)},
            'job': {},
            'stage': 'inject_fixture' if self.gates_enabled else 'launch',
            'repair_feedback': None,
            'message': str(finished.get('summary') or ''),
        }
        updates.update(self._record_experience_stage({**state, **updates}, 'prepare_cards', finished))
        return updates

    def _disposition_context(self, state: TaskState) -> dict:
        """Compact factual context so dispositions describe this task, not another one."""
        request = state.get('request') or {}
        simulation = request.get('simulation') or {}
        cards = state.get('cards') or {}
        observed = {}
        context = {'requested': {'process': simulation.get('process'), 'eft': simulation.get('eft'),
                                 'generation': simulation.get('generation'), 'production': request.get('production')},
                   'observed_artifacts': observed}
        process_card = Path(cards.get('process_card') or '')
        if process_card.is_file():
            observed['process_card_lines'] = [line for line in
                                             process_card.read_text(encoding='utf-8').splitlines()
                                             if line.strip() and not line.startswith('output')]
        param_card = Path(cards.get('param_card') or '')
        if param_card.is_file():
            nonzero = []
            for line in param_card.read_text(encoding='utf-8').splitlines():
                fields = line.split('#', 1)[0].split()
                if len(fields) >= 2 and not line.lstrip().upper().startswith(('BLOCK', 'DECAY')):
                    try:
                        value = float(fields[-1])
                    except ValueError:
                        continue
                    if value != 0.0:
                        nonzero.append(line.strip())
            observed['nonzero_parameters'] = nonzero[:40]
        return context

    def node_inject_fixture(self, state: TaskState) -> dict:
        fixtures = state.get('fixtures') or []
        if not fixtures or state.get('fixture'):
            return {'stage': 'check_cards'}
        fixture = dict(fixtures[0])
        if fixture.get('type') != 'run_card_beam_mismatch':
            return {'stage': 'check_cards', 'fixture': {'type': fixture.get('type'), 'applied': False,
                                                        'reason': 'unknown fixture type'}}
        run_card = Path(state['cards']['run_card'])
        before = run_card.read_text(encoding='utf-8')
        field = fixture.get('field', 'ebeam1')
        old_value, new_value = float(fixture.get('from', 6500.0)), float(fixture.get('to', 7000.0))
        changed, found = before, False
        lines = []
        for line in before.splitlines():
            if not found and line.split('=', 1)[0].strip():
                value = line.split('=', 1)[0].strip()
                try:
                    numeric = float(value)
                except ValueError:
                    numeric = None
                if numeric == old_value and field in line.split('=', 1)[1]:
                    line = line.replace(value, repr(new_value), 1)
                    found = True
            lines.append(line)
        if not found:
            raise StageError('fixture could not find %s=%s in the run card' % (field, old_value))
        changed = '\n'.join(lines) + '\n'
        fixture_dir = self.store.workspace / 'fixtures' / '001'
        fixture_dir.mkdir(parents=True, exist_ok=True)
        (fixture_dir / 'run_card_before.dat').write_text(before, encoding='utf-8')
        (fixture_dir / 'run_card_after.dat').write_text(changed, encoding='utf-8')
        (fixture_dir / 'diff.txt').write_text(_line_diff(before, changed), encoding='utf-8')
        run_card.write_text(changed, encoding='utf-8')
        record = {'type': fixture.get('type'), 'field': field, 'from': old_value, 'to': new_value,
                  'applied_at': utc_now(), 'run_card': str(run_card),
                  'before_sha256': sha256_file(fixture_dir / 'run_card_before.dat'),
                  'after_sha256': sha256_file(fixture_dir / 'run_card_after.dat'),
                  'diff': str(fixture_dir / 'diff.txt')}
        (fixture_dir / 'fixture.json').write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')
        self.store.event('fault_injected', **record)
        return {'fixture': record, 'stage': 'check_cards',
                'cards': {**state['cards'],
                          'run_card': str(run_card),
                          'run_card_sha256': sha256_file(run_card)}}

    def node_check_cards(self, state: TaskState) -> dict:
        version = int(state.get('card_version') or state.get('attempts') or 1)
        record = checks.run_card_check(self.store, state, version, 'configuration')
        updates = self._record_check(state, 'cards', record)
        updates['check3_count'] = int(state.get('check3_count') or 0) + 1
        updates['cards_checked_sha256'] = (record.get('bindings') or {}).get('artifact_sha256')
        snapshot = self._snapshot_cards(state, version)
        if snapshot:
            updates['cards_snapshot'] = snapshot
            self.store.event('cards_frozen', version=version,
                             sha256={name: item['sha256'] for name, item in snapshot.items()})
        if updates['check3_count'] == 1:
            exp = dict(state.get('experience') or {})
            exp['first_check3'] = {key: record.get(key) for key in
                                   ('status', 'path', 'sha256', 'summary', 'review_items', 'failed_checks')}
            updates['experience'] = exp
        status = record['status']
        # A resumed task can carry a confirmation from before the current Spec checks.
        if record.get('spec_status') == 'failed':
            updates.update(stage='check_spec', message='the card check found an invalid request; '
                           'rechecking the plan before launch')
        elif status == 'succeeded':
            updates['stage'] = 'launch'
        elif status == 'failed':
            if self._can_repair(state):
                updates.update(repairs=int(state.get('repairs') or 0) + 1, stage='prepare_cards',
                               repair_feedback={'check': 3, 'record': record})
            else:
                updates.update(self._fail('checker 3 failed and the repair budget is exhausted'))
        elif self._review_resolved(state, record):
            updates['stage'] = 'launch'
        else:
            updates.update(stage='dispositions', pending_review=record, disposition_return='launch')
        return updates

    def node_dispositions(self, state: TaskState) -> dict:
        """Record review dispositions; accepted advances, repaired rechecks, deferred pauses."""
        record = state.get('pending_review') or {}
        wanted = top_level_topics(record)
        if not wanted:
            raise StageError('needs_review returned no named review topics')
        user_decisions = {topic: text for topic, text in (state.get('user_decisions') or {}).items()
                          if isinstance(text, str) and text.strip()}
        if set(wanted) <= user_decisions.keys():
            finished = {
                'dispositions': [
                    {'topic': topic, 'disposition': 'accepted', 'reason': user_decisions[topic],
                     'evidence': [], 'decided_by': 'user'}
                    for topic in wanted],
                'summary': 'Recorded the user decision for: ' + ', '.join(sorted(wanted)),
            }
        else:
            prompt = stage_dispositions(record, self._disposition_context(state),
                                       self._experience_retrieval(state), user_decisions or None)
            finished = self._run_agent_stage(state, 'dispositions', prompt, review_topics=wanted)
        dispositions = finished['dispositions']
        history = list(state.get('dispositions') or [])
        for item in dispositions:
            history.append({**item,
                            'check_number': record.get('number'),
                            'check_version': record.get('version'),
                            'check_phase': record.get('phase'),
                            'check_path': record.get('path'),
                            'check_sha256': record.get('sha256'),
                            'topics': list(wanted),
                            'recorded_at': utc_now()})
        deferred = [item for item in dispositions if item.get('disposition') == 'deferred']
        repaired = [item for item in dispositions if item.get('disposition') == 'repaired']
        base = {'dispositions': history,
                'message': str(finished.get('summary') or '')}
        base.update(self._record_experience_stage({**state, **base}, 'dispositions', finished))
        if deferred:
            questions = [{'topic': item.get('topic'), 'reason': item.get('reason'),
                          'evidence': item.get('evidence') or [],
                          'check_path': record.get('path'),
                          'check_sha256': record.get('sha256')} for item in deferred]
            return {**base,
                    'pending_review': record,
                    'user_questions': questions,
                    'status': 'awaiting_user',
                    'stage': 'awaiting_user',
                    'message': 'awaiting user decision for: '
                               + ', '.join(question['topic'] for question in questions)}
        dispositioned = list(state.get('dispositioned') or [])
        if record.get('number') not in dispositioned:
            dispositioned.append(record.get('number'))
        base['dispositioned'] = dispositioned
        base['pending_review'] = None
        base['user_questions'] = []
        if repaired:
            repairs = int(state.get('repairs') or 0) + 1
            if self.max_repairs is not None and repairs > self.max_repairs:
                return {**base, **self._fail('disposition repaired an artifact but the repair budget '
                                             'is exhausted')}
            return {**base,
                    'repairs': repairs,
                    'repair_feedback': {'check': record.get('number'), 'record': record},
                    'stage': self._owner_stage(record.get('number')),
                    'message': 'artifact repaired in disposition; re-running the owning stage and check'}
        base['stage'] = state.get('disposition_return') or 'done'
        return base

    def node_awaiting_user(self, state: TaskState) -> dict:
        return {'status': 'awaiting_user', 'stage': 'awaiting_user',
                'message': state.get('message') or 'awaiting a user decision'}

    def _snapshot_cards(self, state: TaskState, version: int) -> dict:
        """Freeze the checked cards; MadGraph rewrites live Cards/run_card.dat."""
        cards = state.get('cards') or {}
        if not cards:
            return {}
        directory = self.store.workspace / 'checks' / f'cards_v{version:02d}'
        directory.mkdir(parents=True, exist_ok=True)
        snapshot = {}
        names = ['param_card', 'run_card', 'process_card']
        if 'reweight_card' in cards:
            names.append('reweight_card')
        for name in names:
            source = Path(cards.get(name) or '')
            if not source.is_file():
                return {}
            target = directory / source.name
            if not target.exists() or sha256_file(target) != sha256_file(source):
                target.write_bytes(source.read_bytes())
            snapshot[name] = {'path': str(target), 'sha256': sha256_file(target)}
        return snapshot

    def node_launch(self, state: TaskState) -> dict:
        proposed = state.get('proposed_job') or {}
        manual = (self.task.get('runtime') or {}).get('require_card_review', True)
        script = Path(proposed['script'])
        cwd = Path(proposed['cwd'])
        snapshot = state.get('cards_snapshot') or {}
        live = state.get('cards') or {}
        exported = proposed.get('process_card_sha256') or snapshot.get('process_card', {}).get('sha256')
        if exported and sha256_file(Path(live['process_card'])) != exported:
            message = 'proc_card_mg5.dat changed. Re-export the matrix elements for the confirmed process.'
            return {'stage': 'prepare_cards', 'card_approval': None, 'card_review': None,
                    'message': message, 'repair_feedback': {'check': 3, 'record': {
                        'failed_checks': [['process_card', message, live['process_card']]]}}}
        for name, item in snapshot.items():
            path = Path(live.get(name) or '')
            if not path.is_file() or sha256_file(path) != item['sha256']:
                if manual and self.gates_enabled and path.is_file():
                    return {'stage': 'check_cards', 'card_approval': None,
                            'message': 'The launch cards changed and require a new check.'}
                raise StageError('checked card changed before launch: ' + name)
        request = state.get('request') or {}
        simulation = request.get('simulation') or {}
        cuts = (simulation.get('generation') or {}).get('cuts') or []
        if any(isinstance(cut, dict) and cut.get('observable') == BOSON_PT for cut in cuts):
            query = simulation_model_query(simulation.get('model', {}))
            try:
                hook, digest = install_boson_pt_hook(request, cwd,
                                                   {**select_identity(query), 'collection': query.collection})
            except (OSError, ValueError) as error:
                raise StageError(f'Cannot install the confirmed boson pT cut: {error}') from error
            self.store.event('generation_cut_hook_installed', path=str(hook), sha256=digest)
        signature = cold_launch_signature(cwd, script, live, self.job_timeout) if self.gates_enabled else None
        previous = state.get('timed_out_launch') or {}
        if signature and previous.get('signature') == signature and previous.get('cwd') != str(cwd):
            reason = {'number': 4, 'status': 'failed', 'previous_timeout': previous,
                      'failed_checks': [['cold_launch', 'a changed generation plan or verified saved integration work',
                                         'same native program, parameters, cuts, seed and time limit in a fresh directory']]}
            self.store.event('duplicate_timeout_launch_prevented', previous_job=previous.get('job_id'), signature=signature)
            if self._can_repair(state):
                return {'stage': 'prepare_cards', 'repairs': int(state.get('repairs') or 0) + 1,
                        'repair_feedback': {'check': 4, 'record': reason}}
            return self._fail('A fresh identical configuration already timed out; no repair budget remains.')
        if manual:
            review = checklist(self.store, state, cwd / 'SubProcesses' / 'dummy_fct.f')
            if state.get('card_approval') != review['token']:
                self.store.event('card_review_requested', path=review['path'], token=review['token'])
                return {'stage': 'awaiting_user', 'status': 'awaiting_user', 'exit_code': 5,
                        'proposed_job': {**proposed, 'process_card_sha256': exported or sha256_file(Path(live['process_card']))},
                        'question_return': 'card_review', 'card_review': review, 'card_approval': None,
                        'user_questions': [], 'message': '请复核实际卡片，确认后才启动事例生成。'}
        job = self.jobs.start(name='generate_' + state['task_id'], command='bash ' + _quote(str(script)),
                              cwd=str(cwd), expected_outputs=proposed.get('expected_outputs') or [],
                              timeout_seconds=self.job_timeout, cores=(state.get('runtime') or {}).get('cores'))
        self.store.event('job_launched', job_id=job['job_id'], launch_number=int(state.get('job_launches') or 0) + 1,
                         checked_cards_frozen=bool(snapshot))
        return {'job': job, 'card_approval': None, 'card_review': None, 'cold_launch_signature': signature, 'job_launches': int(state.get('job_launches') or 0) + 1,
                'status': 'waiting_job', 'stage': 'await_job',
                'message': 'background job started; exit the foreground and resume when it finishes'}

    def node_await_job(self, state: TaskState) -> dict:
        record = self.jobs.status(load_job(self.store, state['job']['job_id']))
        timing = dict(state.get('timing') or {})
        if record['status'] in ('running', 'remote_running'):
            return {'job': record, 'stage': 'wait', 'status': 'waiting_job'}
        timing['generator_wall_s'] = round(float(timing.get('generator_wall_s') or 0)
                                          + float(record.get('elapsed_s') or 0), 1)
        if record.get('exit_code') is not None:
            updates = {'job': record,
                    'stage': 'check_sample' if self.gates_enabled else 'analyze_deliver', 'status': 'running',
                    'timing': timing,
                    'message': 'job finished with exit code %s' % record.get('exit_code')}
            if not self.gates_enabled:
                updates['banner'] = checks.find_banner(record)
            return updates
        reason = 'job %s (exit code %s)' % (record['status'], record.get('exit_code'))
        timeout_info = {}
        if record['status'] == 'timeout':
            record = self.jobs.cancel(record)
            if not record.get('cancel_confirmed') and record.get('remote_host'):
                job_id = record.get('job_id') or 'remote'
                topic = f'remote_timeout_{job_id}'
                return {
                    'job': record, 'stage': 'awaiting_user', 'status': 'awaiting_user',
                    'question_return': 'await_job',
                    'user_questions': [{
                        'topic': topic,
                        'question': (f"Remote job {job_id} on {record['remote_host']} timed out and could not be "
                                     f"cancelled from this host. Confirm it stopped or wait for its exit record, "
                                     f"then resume."),
                    }],
                    'message': 'Remote job timed out on another host; paused for operator confirmation.',
                }
            if not record.get('cancel_confirmed'):
                return {'job': record, 'timing': timing,
                        **self._fail(reason + '; cancellation unconfirmed, inspect the original job before retrying')}
            timeout_info = {'timed_out_launch': {'signature': state.get('cold_launch_signature'),
                            'job_id': record.get('job_id'), 'cwd': record.get('cwd'),
                            'elapsed_s': record.get('elapsed_s'), 'limit_s': self.job_timeout}}
        if self.gates_enabled and checks.request_spec_failed(state):
            return {'job': {}, 'banner': None, 'timing': timing, 'status': 'running',
                    'stage': 'check_spec', 'message': reason + '; rechecking the invalid plan'}
        if self._can_repair(state):
            return {**timeout_info, 'job': record, 'repairs': int(state.get('repairs') or 0) + 1,
                    'stage': 'prepare_cards', 'timing': timing,
                    'repair_feedback': {'check': 4, 'record': {
                        'number': 4, **timeout_info,
                        'next_action': ('Inspect the exported process and per-decay EFT restrictions, native logs '
                                        'and reusable integration grids. Keep the confirmed physics and seed. '
                                        'State what will change before starting another fresh job.'
                                        if timeout_info else 'Inspect the failed job and its native log.'),
                        'status': 'failed', 'job': {k: record.get(k) for k in
                                                    ('job_id', 'status', 'exit_code', 'log_tail')}}},
                    'message': reason}
        return {'job': record, 'timing': timing, **self._fail(reason)}

    def node_check_sample(self, state: TaskState) -> dict:
        version = int(state.get('attempts') or 1)
        try:
            spec = self._retained_check((state.get('checks') or {}).get('spec') or {})
            points = spec.get('data', {}).get('reweighting') or []
            if state['request']['simulation'].get('reweighting') and not points:
                raise ValueError('Missing validated reweight points for the sample check')
            required_ids = [point['weight_id'] for point in points]
            record = checks.run_sample_check(self.store, state, version, required_weight_ids=required_ids)
        except ValueError as error:
            record = {'number': 4, 'status': 'failed', 'path': None, 'sha256': None,
                      'summary': {}, 'review_items': [],
                      'errors': [str(error)], 'failed_checks': []}
        updates = self._record_check(state, 'sample', record)
        banner = checks.find_banner(state.get('job') or {})
        banner_record = None
        if banner:
            banner_state = {**state, 'banner': banner}
            try:
                banner_record = checks.run_card_check(self.store, banner_state, version, 'run_record')
            except (OSError, ValueError) as error:
                banner_record = {'number': 3, 'status': 'failed', 'phase': 'run_record',
                                 'errors': [str(error)], 'path': None}
            updates = {**updates, **self._record_check({**state, **updates}, 'cards_run_record',
                                                      banner_record)}
            updates['banner'] = banner
        status = record['status']
        banner_status = (banner_record or {}).get('status')
        # Audit F3: a failed run-record check is a configuration failure after the
        # run; it must never be skipped by an earlier disposition for tool 3.
        invalid_request = (banner_record or {}).get('spec_status') == 'failed'
        if invalid_request or (status == 'failed' and self.gates_enabled and checks.request_spec_failed(state)):
            updates.update(stage='check_spec', job={}, banner=None,
                           message='generation or run-record checks found an invalid request; '
                                   'rechecking the plan before another run')
            return updates
        zero_diag = _zero_cross_section_diagnostic(state.get('job')) if status == 'failed' else None
        if zero_diag is not None:
            self.store.event('zero_cross_section_detected', job_id=(state.get('job') or {}).get('job_id'),
                             diagnostic=zero_diag)
            if self.gates_enabled and self._can_repair(state):
                feedback = {
                    'number': 2,
                    'version': state.get('spec_version', 0) + 1,
                    'status': 'failed',
                    'bindings': {'request_sha256': state.get('request_sha256')},
                    'failed_checks': [[
                        'phase_space.zero_cross_section',
                        'positive LO cross section under the confirmed process, cuts and parameters',
                        'MadGraph reported zero cross section (check generation cut minimum/maximum bounds, '
                        'cut_decays, and model/PDF settings).\n' + zero_diag,
                    ]],
                }
                updates.update(stage='plan_resolve', parameter_confirmation=None, job={}, banner=None,
                               repairs=int(state.get('repairs') or 0) + 1,
                               repair_feedback={'check': 2, 'record': feedback},
                               message='MadGraph reported zero cross section; returning to plan_resolve '
                                       'to review cuts and parameters.')
            else:
                updates.update(self._fail('MadGraph reported zero cross section (cuts or phase space empty): '
                                          + zero_diag.splitlines()[0]))
            return updates
        if banner_status == 'failed':
            if self._can_repair(state):
                updates.update(repairs=int(state.get('repairs') or 0) + 1,
                               stage='prepare_cards', job={},
                               repair_feedback={'check': 3, 'record': banner_record},
                               message='recorded configuration differs from the checked cards; '
                                       'repairing the generated configuration')
            else:
                updates.update(self._fail('run-record configuration check failed and the repair '
                                          'budget is exhausted'))
            return updates
        if status == 'failed':
            if self._can_repair(state):
                updates.update(repairs=int(state.get('repairs') or 0) + 1, stage='prepare_cards',
                               job={}, repair_feedback={'check': 4, 'record': record})
            else:
                updates.update(self._fail('checker 4 failed and the repair budget is exhausted'))
            return updates
        if status == 'needs_review' and not self._review_resolved(state, record):
            updates.update(stage='dispositions', pending_review=record,
                           disposition_return='analyze_deliver')
            return updates
        if banner_status == 'needs_review' and not self._review_resolved(state, banner_record):
            updates.update(stage='dispositions', pending_review=banner_record,
                           disposition_return='analyze_deliver')
            return updates
        updates['stage'] = 'analyze_deliver'
        return updates

    def node_shower(self, state: TaskState) -> dict:
        lhe = self._inside(checks.find_event_file(state.get('job') or {}), self.store.workspace)
        sim = state['request']['simulation']
        options = sim.get('shower') or {}
        seed = options.get('seed', shower.DEFAULT_SEED)
        commands = shower.shower_commands(options)
        events = sim['generation']['nevents']
        digest = sha256_file(lhe)
        if self.gates_enabled:
            sample = (state.get('checks') or {}).get('sample') or {}
            record = self._retained_check(sample)
            accepted = record.get('status') == 'succeeded' or (
                record.get('status') == 'needs_review' and self._review_resolved(state, sample))
            if (record.get('check_number') != 4 or not accepted
                    or (record.get('bindings') or {}).get('event_file_sha256') != digest):
                return self._fail('Shower input does not match the LHE accepted by checker 4.')
        signature = json_fingerprint([digest, events, seed, commands, list(shower.TUNE)])
        destination = self.store.workspace / 'shower' / signature
        record = shower.run(self.task.get('case_id') or state['task_id'], commands, lhe, destination, events, seed)
        return {'shower': {'directory': str(destination), **record}, 'stage': 'analyze_deliver'}

    def _analysis_artifact(self, name, directory, *, root=None, optional=False):
        root = root or directory
        if not name:
            if optional:
                return None
            raise StageError('missing artifact path')
        candidates = {(base / name).resolve() for base in (directory, self.store.workspace, PROJECT_ROOT)}
        matches = [path for path in candidates if path.is_relative_to(root.resolve()) and path.is_file()]
        if len(matches) != 1:
            if optional:
                return None
            raise StageError('Ambiguous or missing analysis artifact: ' + str(name))
        return matches[0]

    def _particle_spectrum(self, state, config, config_path):
        import subprocess
        import sys
        directory = config_path.parent
        prompt = (
            "Implement this particle-level measurement as a Python selector. The controller will "
            "run it and tabulate the spectrum with nominal weights and statistical errors. Write selector.py in "
            f"{directory}. Provide module constants OBSERVABLE and SELECTION (readable strings), and "
            "def select(ev) returning (one scalar or None, dict of boolean flags for every named marginal "
            "cut). Apply hard-generation cuts only at the hard stage. At particle level impose only the published fiducial cuts. At-least and exactly are distinct. All physics objects, origin requirements, cutflows and pair choices follow the public task. "
            "ev is nsbi_agent.workflow.particle_analysis.ParticleEvent: ev.record, ev.particles, ev.stable, "
            "ev.vector(p) -> FastJet PseudoJet (GeV), ev.prompt(p), ev.last_copies(signed_pid), "
            "Use ev.dressed_pairs(first_pid, second_pid, first_from=None, second_from=None, common_from=None) ONLY for ranked stable prompt e/mu pairs (|pid| in {11, 13}); NEVER call dressed_pairs for unstable particles such as taus (use decay_objects.last_copy_pairs instead). Each entry is ((particle, vector), (particle, vector)); the optional signed PDG origin arguments trace ancestry over all copies. ev.dressed() -> list of (original lepton, dressed PseudoJet) pairs for stable prompt e/mu. For open charm/bottom ghost tags use ev.last_open_hadrons(4 or 5) from the PDG quark content. ev.jets(radius, ghosts=particles, min_pt=0., max_abs_y=None) "
            "-> (PseudoJet, set of tagged barcodes) pairs sorted by pT after fiducial cuts. Apply object eligibility before ranking eligible jets. ev.ancestor_ids(p, signed_pid) returns a set of all ancestral barcodes of that signed species. For an origin requirement use ancestry (e.g. has_ancestor(p, signed_pid) or bool(ev.ancestor_ids(p, signed_pid))); avoid intersecting ancestor_ids with last_copies(pid, hard=True) barcodes unless you explicitly need the final hard copy only, because earlier copies have different barcodes. Require immediate daughters only when direct decay is specified. ev.ancestors(p) yields particles and stops at beam particles. For primary hard resonances ev.last_copies(signed_pid, hard=True) traces same-PDG parents to hard status 22 or 23. Test the requested decay using the immediate daughters of each returned copy. "
            "Always resolve named particles and antiparticles with nsbi_agent.workflow.particle_analysis.pdg_id(name) (using EvtGen names, e.g. pdg_id('tau+') == -15, pdg_id('mu+') == -13, pdg_id('D-') == -411) rather than hardcoding signed integers. pyhepmc particles have .pid, .id, .status, .parents and .children. Call these documented methods directly. Never catch API errors and silently replace missing objects with empty lists or zero. Return all counters on "
            "every event, including rejected events, and return None as the observable whenever any required selection/preselection flag is False. Do not perform file I/O from select. "
            "Use nsbi_agent.workflow.decay_objects for HepMC decay trees (exact return types): "
            "has_ancestor(p, signed_pid) -> bool tests origin; "
            "direct_parents(p) -> list[Particle] follows copies to physical production parents (iterate the list, never read .pid on the list itself); "
            "decay_products(p, intermediate_abs_ids=()) -> list[Particle]; "
            "last_copy_pairs(ev, pid1, pid2, common_from) -> list[tuple[Particle, Particle]] finds terminal copies of unstable particles (such as tau+/tau-) sharing one signed ancestor; "
            "weak_decay_products(p) -> list[Particle] returns the primary daughter Particle objects of a charged-current decay (NOT a string/bool/dict label — classify by inspecting abs(d.pid) on the returned Particle list); "
            "stable_descendants(p) -> list[Particle]; "
            "visible_decay_vector(ev, p) -> PseudoJet | None sums the stable visible descendants of that branch. "
            "Use write_file then finish_stage(stage='analyze_deliver',complete=true,artifacts={'program':"
            "'ABSOLUTE_PATH_TO_selector.py'}). Input configuration and full task:\n" + json.dumps(config,ensure_ascii=False)
        )
        zero_rechecked = False
        for attempt in range(3):
            finished = self._run_agent_stage(state, 'analyze_deliver', prompt,
                allowed_tools=frozenset({'write_file','finish_stage'}))
            program = self._analysis_artifact((finished.get('artifacts') or {}).get('program'), directory)
            result = subprocess.run([sys.executable, '-I','-m','nsbi_agent.workflow.particle_analysis',
                                     str(config_path),str(program)],cwd=directory,capture_output=True,
                                    text=True,timeout=900)
            if result.returncode == 0:
                table = read_json(directory / 'analysis.json')
                total_events = int(table.get('total_events') or 0)
                selected_events = int(table.get('selected_events') or 0)
                cutflow = table.get('cutflow') or {}
                zero_counters = sorted(name for name, count in cutflow.items() if count == 0)
                if not zero_rechecked and attempt < 2 and total_events >= 20 and (selected_events == 0 or zero_counters):
                    zero_rechecked = True
                    self.store.event('particle_analysis_zero_selection', attempt=attempt + 1,
                                     total_events=total_events, selected_events=selected_events,
                                     zero_counters=zero_counters)
                    prompt += (
                        f'\nSanity check warning: selector.py ran over {total_events} events with '
                        f'selected_events={selected_events} and cutflow={json.dumps(cutflow, ensure_ascii=False)}. '
                        'Zero hits on a generated signal sample usually indicates a selector bug '
                        '(e.g. hardcoded wrong-sign PDG ID instead of pdg_id(...), calling ev.dressed_pairs() '
                        'for unstable taus instead of decay_objects.last_copy_pairs(), treating '
                        'direct_parents()/weak_decay_products() as a single object or label instead of '
                        'a list of Particle objects, or re-applying hard-generation cuts). '
                        'Inspect and fix selector.py if there is a bug, then call write_file and finish_stage; '
                        'only keep it unchanged if zero hits is genuinely expected for this physics selection.'
                    )
                    continue
                return {'program':str(program),'plot':str(directory/'plot.png'),
                        'table':str(directory/'analysis.json')},finished
            diagnostic = result.stderr[-2400:]
            self.store.event('particle_analysis_error', attempt=attempt+1, diagnostic=diagnostic)
            prompt += '\nRepair your existing selector using this runtime error:\n' + diagnostic
        raise StageError('Particle analysis failed: ' + diagnostic)

    def node_analyze_deliver(self, state: TaskState) -> dict:
        event_file = checks.find_event_file(state.get('job') or {})
        if event_file is None:
            raise StageError('no event file available for analysis')
        self._inside(event_file, self.store.workspace)
        configuration = self._verified_configuration(state, event_file)
        request = state['request']
        sim = request['simulation']
        if isinstance(sim.get('process'), list):
            request = {**request, 'simulation': {**sim, 'process': '\n'.join(sim['process'])}}
        config = analysis_config(state['task_id'], request, event_file)
        config['sample_label'] = configuration['sample_label']
        particle = request['simulation'].get('stage') == 'particle'
        if particle:
            record = state.get('shower') or {}
            if not record.get('directory'):
                raise StageError('Missing HepMC shower record')
            bundle = Path(record['directory'])
            hepmc = self._inside(str(bundle / 'events.hepmc.gz'), self.store.workspace)
            config.update(event_file=str(hepmc), event_format='HepMC2', hard_event_file=event_file,
                          shower_decays=(request['simulation'].get('shower') or {}).get('decays', []),
                          instructions=state.get('user_request'), case_id=self.task.get('case_id') or state['task_id'])
            if request['simulation'].get('reweighting'):
                config['reweighting'] = request['simulation']['reweighting']
        spectrum = self.task.get('particle_spectrum') if particle else None
        if spectrum:
            config['spectrum'] = spectrum
        config_path = self.store.write_json('analysis/analysis_config.json', config)
        directory = config_path.parent
        native = not particle and standard_plot(request.get('analysis') or {})
        particle_analysis_enabled = bool(spectrum or (self.task.get('runtime') or {}).get('particle_analysis'))
        hepmc_only = particle and not particle_analysis_enabled
        if hepmc_only:
            self.store.event('plot_selected', mode='hepmc_only')
            digest = sha256_file(hepmc)
            if digest != record.get('hepmc_sha256'):
                raise StageError('HepMC SHA-256 does not match the shower record')
            processes = read_init(event_file, decay=config['standalone_decay'])
            table = {
                'task_id': state['task_id'],
                'case_id': config.get('case_id') or state['task_id'],
                'sample_label': config['sample_label'],
                'observable': 'hepmc_delivery_summary',
                'observable_unit': '',
                'selection': 'unfiltered LHE + Pythia 8 HepMC2 (custom particle analysis skipped by default)',
                'normalization': 'generator LHE cross sections (pb) and event counts',
                'hard_events': record.get('hard_events'),
                'tried_events': record.get('tried'),
                'selected_events': record.get('selected'),
                'accepted_events': record.get('accepted'),
                'hepmc_events': record.get('hepmc_events'),
                'shower_seed': record.get('shower_seed'),
                'pythia': record.get('pythia'),
                'interface': record.get('interface'),
                'shower_decays': config.get('shower_decays', []),
                'hepmc': str(hepmc),
                'hepmc_sha256': digest,
                'init_processes': processes,
            }
            check_analysis_table(table)
            table_path = self.store.write_json('analysis/analysis.json', table)
            summary = directory / 'summary.md'
            write_readout(summary, table, config, processes)
            quantity = 'partial widths' if config['standalone_decay'] else 'cross sections'
            delivery = {
                'plot_mode': 'hepmc_only',
                'analysis_config': str(config_path),
                'analysis_config_sha256': sha256_file(config_path),
                'table': str(table_path),
                'table_sha256': sha256_file(table_path),
                'summary': str(summary),
                'summary_sha256': sha256_file(summary),
                'init_processes': processes,
                'events': event_file,
                'hepmc': str(hepmc),
                'hepmc_sha256': digest,
                'shower': record['directory'],
                'analysis_summary': (
                    f'Verified HepMC2 sample and generator {quantity} are ready '
                    '(custom particle analysis skipped; set runtime.particle_analysis=true '
                    'or NSBI_PARTICLE_ANALYSIS=1 to enable).'
                ),
            }
        else:
            self.store.event('plot_selected', mode='template' if native else 'agent')
            if native:
                artifacts = plot_standard(directory)
            elif spectrum and not config['standalone_decay'] and per_bin_spectrum(config, spectrum):
                artifacts, finished = self._particle_spectrum(state, config, config_path)
            else:
                prompt = stage_analysis(config, configuration, directory)
                finished = self._run_agent_stage(state, 'analyze_deliver', prompt)
                artifacts = finished.get('artifacts') or {}
            delivery = {'plot_mode': 'template' if native else 'agent', 'analysis_config': str(config_path),
                        'analysis_config_sha256': sha256_file(config_path)}
            for name in ('table', 'program'):
                artifact = artifacts.get(name)
                root = self.store.workspace if Path(artifact or '').is_absolute() else directory
                path = self._analysis_artifact(artifact, directory, root=root)
                delivery[name] = str(path)
                delivery[name + '_sha256'] = sha256_file(path)
            table = read_json(Path(delivery['table']))
            check_analysis_table(table)
            processes = table['init_processes'] if native else read_init(event_file, decay=config['standalone_decay'])
            summary = directory / 'summary.md'
            write_readout(summary, table, config, processes)
            delivery.update(summary=str(summary), summary_sha256=sha256_file(summary), init_processes=processes)
            plot = self._analysis_artifact(artifacts.get('plot'), directory, root=self.store.workspace, optional=True)
            if plot:
                delivery.update(plot=str(plot), plot_sha256=sha256_file(plot))
                vector = self._analysis_artifact(plot.with_suffix('.svg'), directory, root=self.store.workspace, optional=True)
                if vector:
                    delivery.update(plot_vector=str(vector), plot_vector_sha256=sha256_file(vector))
            delivery['events'] = event_file
            if particle:
                digest = sha256_file(hepmc)
                if digest != record.get('hepmc_sha256'):
                    raise StageError('HepMC SHA-256 does not match the shower record')
                delivery.update(hepmc=str(hepmc), hepmc_sha256=digest, shower=record['directory'])
            quantity = 'partial widths' if config['standalone_decay'] else 'cross sections'
            delivery['analysis_summary'] = f'Numerical table and generator {quantity} are ready.'
        delivery['verified_configuration' if self.gates_enabled else 'requested_configuration'] = {
            'process': configuration.get('process'),
            'model': configuration.get('model'),
            'recorded_run_card': configuration.get('recorded_run_card'),
            'recorded_param_card': configuration.get('recorded_param_card'),
            'sample_reading': configuration.get('sample_reading'),
        }
        policy = state.get('experience_policy') or {}
        updates = {'delivery': delivery,
                   'stage': 'experience' if policy.get('draft') and self.gates_enabled else 'done',
                   'message': delivery['analysis_summary']}
        if not native and not hepmc_only:
            updates.update(self._record_experience_stage({**state, **updates}, 'analyze_deliver', finished))
        return updates

    def node_experience(self, state: TaskState) -> dict:
        policy = state.get('experience_policy') or {}
        if not policy.get('draft'):
            return {'stage': 'done'}
        history = state.get('check_history') or []
        failed_cards = next((item for item in history
                             if item.get('number') == 3 and item.get('status') == 'failed'), None)
        repaired_cards = next((item for item in reversed(history)
                               if item.get('number') == 3 and item.get('status') != 'failed'), None)
        sample = (state.get('checks') or {}).get('sample') or {}
        spec = (state.get('checks') or {}).get('spec') or {}
        evidence = []
        if failed_cards and failed_cards.get('path'):
            evidence.append({'path': failed_cards['path'], 'role': 'observation'})
        if repaired_cards and repaired_cards.get('path'):
            evidence.append({'path': repaired_cards['path'], 'role': 'observation'})
        for record in (sample, spec):
            if record.get('path') and record.get('status') == 'succeeded':
                evidence.append({'path': record['path'], 'role': 'validation'})
        if not evidence:
            return {'stage': 'done', 'message': 'no experience evidence available'}
        scope = policy.get('applies_to') or {'backend': 'madgraph 2.9.27', 'task': 'beam configuration'}
        prompt = stage_experience(state['request'], state['workspace'], evidence, scope)
        finished = self._run_agent_stage(state, 'experience', prompt)
        candidate_path = self._inside((finished.get('artifacts') or {}).get('candidate'),
                                      self.store.workspace)
        payload = read_json(candidate_path)
        saved = experience.save_candidate(self.store, payload)
        record = checks.run_experience_check(self.store, payload, 1)
        exp = dict(state.get('experience') or {})
        exp.update({'candidate': saved, 'admission': record['status'],
                    'check5': record, 'persisted': None})
        stored = read_json(record['path'])
        if record['status'] == 'succeeded' and (stored.get('data') or {}).get('admission') == 'ready':
            entry = stored['data']['entry']
            entry_sha = stored['data']['entry_sha256']
            persisted = experience.persist_entry(self.store, entry, entry_sha)
            exp['persisted'] = persisted
        return {'experience': exp, 'stage': 'done',
                'message': 'experience admission=%s' % record['status']}

    def node_done(self, state: TaskState) -> dict:
        summary = {
            'task_id': state.get('task_id'),
            'status': 'completed',
            'stage': 'done',
            'checks': {key: value.get('status') for key, value in (state.get('checks') or {}).items()},
            'repairs': state.get('repairs', 0),
            'job': (state.get('job') or {}).get('job_id'),
            'delivery': state.get('delivery'),
            'experience': (state.get('experience') or {}).get('persisted'),
        }
        return {'status': 'completed', 'exit_code': 0, 'stage': 'done', 'summary': summary,
                'message': 'task completed'}

    def node_failed(self, state: TaskState) -> dict:
        return {'status': 'failed', 'exit_code': 1, 'stage': 'failed',
                'message': state.get('message') or 'task failed'}

    # -- graph -----------------------------------------------------------
    def build_graph(self):
        controller = self
        graph = StateGraph(TaskState)

        def wrapped(name):
            def node(state):
                started = time.time()
                try:
                    updates = getattr(controller, 'node_' + name)(state)
                except ModelConfigurationError:
                    raise
                except StageError as error:
                    updates = controller._fail(str(error))
                except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
                    updates = controller._fail('%s: %s' % (type(error).__name__, error))
                if (updates.get('stage') == 'analyze_deliver' and name != 'shower'
                        and (state.get('request') or {}).get('simulation', {}).get('stage') == 'particle'):
                    updates['stage'] = 'shower'
                merged = {**state, **updates}
                stage_timing = controller._stage_seconds(state, name, started)
                base_timing = dict(updates.get('timing') or state.get('timing') or {})
                base_timing['stages'] = stage_timing['stages']
                merged['timing'] = base_timing
                merged['updated_at'] = utc_now()
                controller.store.save_state(merged)
                controller.store.event('node', name=name, status=merged.get('status'),
                                       next_stage=merged.get('stage'),
                                       elapsed_s=round(time.time() - started, 3))
                return {**updates, 'timing': merged['timing'],
                        'updated_at': merged['updated_at']}
            return node

        for name in NODE_NAMES:
            graph.add_node(name, wrapped(name))

        def entry(state):
            stage = state.get('stage') or 'allocate'
            if (stage == 'analyze_deliver' and not state.get('shower') and
                    (state.get('request') or {}).get('simulation', {}).get('stage') == 'particle'):
                return 'shower'
            return 'await_job' if stage == 'wait' else stage

        entry_map = {name: name for name in NODE_NAMES}
        entry_map['wait'] = 'await_job'
        graph.add_conditional_edges(START, entry, entry_map)

        graph.add_conditional_edges('allocate', _route,
                                    _routes('check_environment', 'plan_resolve', 'failed'))
        graph.add_conditional_edges('check_environment', _route,
                                    {'plan_resolve': 'plan_resolve', 'failed': 'failed'})
        graph.add_conditional_edges('plan_resolve', _route,
                                    {'check_spec': 'check_spec', 'prepare_cards': 'prepare_cards', 'failed': 'failed',
                                     'awaiting_user': 'awaiting_user'})
        graph.add_conditional_edges('check_spec', _route,
                                    {**_routes('prepare_cards', 'plan_resolve', 'dispositions', 'failed'),
                                     'awaiting_user': 'awaiting_user'})
        graph.add_conditional_edges('prepare_cards', _route,
                                    _routes('inject_fixture', 'launch', 'plan_resolve', 'failed'))
        graph.add_conditional_edges('inject_fixture', _route,
                                    {'check_cards': 'check_cards', 'failed': 'failed'})
        graph.add_conditional_edges('check_cards', _route,
                                    {**_routes('launch', 'check_spec', 'prepare_cards', 'dispositions', 'failed'),
                                     'awaiting_user': 'awaiting_user'})
        graph.add_conditional_edges('dispositions', _route,
                                    {**_routes('launch', 'prepare_cards', 'plan_resolve',
                                               'analyze_deliver', 'shower', 'done', 'failed'),
                                     'awaiting_user': 'awaiting_user'})
        graph.add_conditional_edges('launch', _route,
                                    _routes('await_job', 'prepare_cards', 'check_cards', 'awaiting_user', 'failed'))
        graph.add_conditional_edges('await_job', _route,
                                    {**_routes('check_sample', 'check_spec', 'shower', 'analyze_deliver', 'prepare_cards', 'failed'),
                                     'awaiting_user': 'awaiting_user', 'wait': END})
        graph.add_conditional_edges('check_sample', _route,
                                    {**_routes('analyze_deliver', 'shower', 'check_spec', 'prepare_cards', 'dispositions', 'failed'),
                                     'awaiting_user': 'awaiting_user'})
        graph.add_conditional_edges('shower', _route, _routes('analyze_deliver', 'failed'))
        graph.add_conditional_edges('analyze_deliver', _route,
                                    _routes('experience', 'done', 'failed'))
        graph.add_conditional_edges('experience', _route,
                                    {'done': 'done', 'failed': 'failed'})
        graph.add_edge('awaiting_user', END)
        graph.add_edge('done', END)
        graph.add_edge('failed', END)
        return graph.compile()

    def start(self, state: TaskState) -> TaskState:
        graph = self.build_graph()
        unlimited = (self.task.get('runtime') or {}).get('max_repairs', 2) is None
        return graph.invoke(state, {'recursion_limit': sys.maxsize if unlimited else 200})


def _route(state: TaskState) -> str:
    return state.get('stage') or 'done'


def _routes(*names: str) -> dict:
    mapping = {name: name for name in names}
    mapping['done'] = 'done'
    return mapping


def _quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def _zero_cross_section_diagnostic(job: dict | None) -> str | None:
    if not isinstance(job, dict):
        return None
    text = ''
    log_path = job.get('log')
    if isinstance(log_path, str) and log_path:
        path = Path(log_path)
        if path.is_file():
            try:
                text = path.read_text(encoding='utf-8', errors='replace')[-4000:]
            except OSError:
                text = ''
    if not text:
        text = str(job.get('log_tail') or '')
    match = re.search(r'(?:Survey return zero cross section|Zero result detected)[^\n]*', text, re.I)
    if not match:
        return None
    start = max(0, match.start() - 200)
    return text[start:match.start() + 600].strip()


def _line_diff(before: str, after: str) -> str:
    before_lines = before.splitlines()
    after_lines = after.splitlines()
    output = []
    for index, (old, new) in enumerate(zip(before_lines, after_lines), 1):
        if old != new:
            output.append('line %d:\n- %s\n+ %s' % (index, old, new))
    if len(before_lines) != len(after_lines):
        output.append('line count changed: %d -> %d' % (len(before_lines), len(after_lines)))
    return '\n'.join(output) + ('\n' if output else '')
