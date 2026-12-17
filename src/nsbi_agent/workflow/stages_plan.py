"""Allocate a task, resolve the request and record review dispositions."""
from __future__ import annotations

from pathlib import Path
from secrets import randbelow

from nsbi_agent.workflow.agent import StageError, UserInputRequested
from nsbi_agent.workflow.dispositions import top_level_topics
from nsbi_agent.workflow.parameters import (
    FIELDS, FORM_SOURCE, MODEL_DEFAULT, ORDER_FIELDS, TEXT_SOURCE, build_review, check_values,
    inherited_production_orders,
)
from nsbi_agent.workflow.prompts import stage_dispositions, stage_parameter_text, stage_plan
from nsbi_agent.workflow.state import TaskState, json_fingerprint, memory_root, read_json, sha256_file, utc_now
from nsbi_agent.workflow.tools import FORM_TOOLS

PARAMETER_EXTRACTION_SCHEMA_VERSION = 2


def resolve_review_decisions(raw: dict, wanted, sha: str, consumed: dict) -> tuple[dict[str, str], set[str], set[str]]:
    """Match digest-scoped (topic@sha) or unconsumed bare decisions for the current review."""
    matched: dict[str, str] = {}
    used_keys: set[str] = set()
    bare_topics: set[str] = set()
    for topic in wanted:
        for scoped in ((f'{topic}@{sha}', f'{topic}@{sha[:12]}') if sha else ()):
            if scoped in raw:
                matched[topic] = raw[scoped]
                used_keys.add(scoped)
                break
        else:
            if topic in raw:
                prev = consumed.get(topic)
                if not (isinstance(prev, dict) and prev.get('decision') == raw[topic]
                        and prev.get('check_sha256') != sha):
                    matched[topic] = raw[topic]
                    used_keys.add(topic)
                    bare_topics.add(topic)
    return matched, used_keys, bare_topics


def _checker_feedback_errors(record: dict | None) -> list[str]:
    """Extract human-readable repair messages from a failed or review-repaired check-2 record."""
    if not isinstance(record, dict):
        return []
    errors = [str(err) for err in (record.get('errors') or []) if str(err).strip()]
    if errors:
        return errors
    derived = []
    for row in record.get('failed_checks') or []:
        if isinstance(row, (list, tuple)) and len(row) >= 3:
            derived.append(f'{row[0]}: {row[2]}')
        elif row:
            derived.append(str(row))
    if derived:
        return derived
    for reason in record.get('repair_reasons') or []:
        if str(reason).strip():
            derived.append(str(reason))
    for item in record.get('review_items') or []:
        if isinstance(item, dict):
            topic = item.get('topic') or 'review'
            detail = item.get('reason') or item.get('items') or item.get('summary') or 'needs revision'
            derived.append(f'{topic}: {detail}')
    if derived:
        return derived
    return [f"Checker {record.get('number', 2)} requested parameter revision ({record.get('status') or 'failed'})."]


class PlanStages:
    """Allocate the workspace, resolve simulation inputs, and route checker dispositions."""

    @staticmethod
    def _owner_stage(number) -> str:
        """Return the stage that owns the current review."""
        return {2: 'plan_resolve', 3: 'prepare_cards', 4: 'prepare_cards'}.get(number, 'prepare_cards')

    def node_allocate(self, state: TaskState) -> dict:
        """Initialize task artifacts and route to environment validation or planning."""
        from nsbi_agent.workflow.graph import checks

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
        if any((memory_root() / 'entries').glob('*.json')):
            from nsbi_agent.optional import experience
            retrieval = experience.retrieve(self.store, query)
        else:
            retrieval = checks.record_retrieval(self.store, query, [])
        return {
            'stage': 'check_environment' if self.gates_enabled else 'plan_resolve',
            'status': 'running',
            'original_request_sha256': sha256_file(self.store.workspace / 'request.txt'),
            'experience': {'retrieval': retrieval, 'used_by_model': None},
            'started_at': state.get('started_at') or utc_now(),
            'message': 'workspace allocated; experience retrieved',
        }

    def node_check_environment(self, state: TaskState) -> dict:
        """Run the environment gate before planning."""
        from nsbi_agent.workflow.graph import checks

        record = checks.run_environment_check(self.store)
        updates = self._record_check(state, 'environment', record)
        if record['status'] == 'succeeded':
            updates['stage'] = 'plan_resolve'
        else:
            updates.update(self._fail('checker 1 failed: ' + '; '.join(record['errors'])))
        return updates

    def node_plan_resolve(self, state: TaskState) -> dict:
        """Resolve the request through the parameter form or the model-driven planner."""
        from nsbi_agent.workflow.graph import shower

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
        """Preserve planning clarifications and pause for the pending user answer."""
        question = {'topic': 'clarification_%03d' % (len(clarifications) + 1), **pause.question}
        self.store.event('user_question', stage='plan_resolve', **question)
        return {'stage': 'awaiting_user', 'status': 'awaiting_user', 'exit_code': 5,
                'question_return': 'plan_resolve', 'user_questions': [question],
                'message': question['question']}

    def _plan_parameters(self, state: TaskState) -> dict:
        """Extract and merge form values, repair unresolved drafts, and confirm only ready requests."""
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
            """Remove inferred values for orders inherited from the prefilled form."""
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
                   'parameter_confirmation': None, 'parameter_confirmation_mode': None}

        def review_defaults(review):
            """Expose default values with their provenance to extraction and review."""
            return {key: {'value': review['values'][key], 'source': source}
                    for key, source in review['sources'].items()
                    if not source.startswith((FORM_SOURCE, TEXT_SOURCE))}

        def extract(**feedback):
            """Ask the model for structured form values with current defaults and optional repair evidence."""
            preview = build_review(prefilled, {}, kept, seed, check_physics=False,
                                   include_reference_inputs=True)
            defaults = review_defaults(preview)
            if preview.get('reference_p_members'):
                process_default = defaults.setdefault('simulation.process', {'source': 'MadGraph proc_card.mg5 template'})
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
            """Merge current extraction and form input under the active validation policy."""
            return build_review(prefilled, extraction.get('values', {}), kept, seed,
                                check_physics=self.gates_enabled, inherited_orders=inherited_orders,
                                user_statements=[user_text, *(item['answer'] for item in clarifications)])

        def schedule_repair(review, errors, checker_record=None):
            """Persist draft feedback so a repair can continue after a user pause."""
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
        checker_errors = _checker_feedback_errors(checker_record) if checker_record else []
        checked_sha = (((checker_record.get('bindings') or {}).get('request_sha256')
                        or state.get('request_sha256')) if checker_record else None)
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

            if user_text and checker_record and checker_record.get('status') in ('failed', 'needs_review'):
                if review is None:
                    review = merged_review()
                version = checker_record.get('version') or state.get('spec_version') or 0
                repair_key = [version, checked_sha]
                # Checker feedback applies only to the request it evaluated.
                if json_fingerprint(review['request']) != checked_sha:
                    if (extraction.get('repair_review') or {}).get('checker_feedback'):
                        extraction.pop('repair_review')
                elif checker_repair_version != repair_key:
                    schedule_repair(review, review['errors'] + checker_errors,
                                    checker_record)
                    extraction['checker_repair_version'] = repair_key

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
            review['errors'].append('Text extraction: ' + extraction['error'] + '. Use /text to revise, retry, or clear.')
        if checker_record and request_sha == checked_sha:
            review['errors'].extend(checker_errors)
        review['text'] = user_text
        corrections = [item['answer'] for item in clarifications if item.get('topic', '').startswith('card_review_')]
        if corrections:
            review['card_review_feedback'] = corrections
        if state.get('native_fallback_notice'):
            review['fallback_notice'] = state['native_fallback_notice']
        binding = {
            'form': review, 'request_sha256': request_sha,
            'text_version': text_version, 'spec_version': state.get('spec_version', 0),
        }
        if state.get('parameter_review_requested'):
            # Reopening the form needs fresh consent even when spec checks are disabled.
            binding['card_version'] = state.get('card_version', 0)
        review['confirmation'] = json_fingerprint(binding)
        # A complete draft can advance automatically when no explicit review is required.
        ready = not (review['missing'] or review['conflicts'] or review['errors'])
        explicit = form.get('confirmation') == review['confirmation']
        require_review = ((self.task.get('runtime') or {}).get('require_parameter_review', False)
                          or state.get('parameter_review_requested'))
        if not ready or (require_review and not explicit):
            return {**updates, 'stage': 'awaiting_user', 'status': 'awaiting_user', 'exit_code': 5,
                    'question_return': 'parameter_review', 'user_questions': [],
                    'parameter_review': review, 'message': 'Awaiting simulation parameter edits or confirmation.'}

        confirmation_mode = 'user' if explicit else 'auto'
        defaults = review_defaults(review)
        request_path = self.store.write_json('request.json', request)
        self.store.write_json('defaults.json', defaults)
        self.store.write_json('parameter_confirmation.json', {
            **review, 'request_sha256': request_sha, 'confirmed_at': utc_now(), 'confirmation_mode': confirmation_mode,
            'clarifications': clarifications, 'kept': form.get('kept', {}),
        })
        text_path = self.store.workspace / 'request.txt'
        text_path.write_text(user_text, encoding='utf-8')
        self.store.event('parameter_confirmed' if explicit else 'parameter_auto_confirmed', request_sha256=request_sha,
                         confirmation=review['confirmation'])
        return {**updates, 'request': request, 'request_file': str(request_path),
                'request_sha256': request_sha, 'original_request_sha256': sha256_file(text_path),
                'defaults': defaults, 'parameter_confirmation': review['confirmation'],
                'parameter_confirmation_mode': confirmation_mode,
                'parameter_review_requested': False, 'native_fallback_notice': None,
                'human_interventions': int(state.get('human_interventions') or 0) + int(explicit),
                'question_return': None, 'user_questions': [], 'repair_feedback': None,
                'stage': 'check_spec' if self.gates_enabled else 'prepare_cards',
                'message': 'Simulation parameters confirmed.'}

    def node_check_spec(self, state: TaskState) -> dict:
        """Validate the resolved request and route to cards, repair, or review."""
        from nsbi_agent.workflow.graph import checks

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

    @staticmethod
    def _parse_user_disposition(topic: str, raw: str) -> dict | None:
        """Parse an explicit operator disposition command; never silently accept free text."""
        text = raw.strip()
        action, _, body = text.partition(' ')
        cmd = action.lower()
        reason = body.strip()
        if cmd in ('/accept', 'accept'):
            return {'topic': topic, 'disposition': 'accepted',
                    'reason': reason or 'accepted by user', 'evidence': [], 'decided_by': 'user'}
        if cmd in ('/repair', '/reject', '/recard', '/revise', 'repair', 'reject'):
            return {'topic': topic, 'disposition': 'repaired',
                    'reason': reason or text, 'evidence': [], 'decided_by': 'user'}
        if cmd in ('/abort', '/fail', 'abort', 'fail'):
            return {'topic': topic, 'disposition': 'aborted',
                    'reason': reason or text, 'evidence': [], 'decided_by': 'user'}
        if cmd in ('/defer', '/back', 'defer'):
            return {'topic': topic, 'disposition': 'deferred',
                    'reason': reason or 'deferred by user', 'evidence': [], 'decided_by': 'user'}
        return None

    def node_dispositions(self, state: TaskState) -> dict:
        """Record review dispositions; accepted advances, repaired rechecks, deferred pauses."""
        record = state.get('pending_review') or {}
        wanted = top_level_topics(record)
        if not wanted:
            raise StageError('needs_review returned no named review topics')
        raw_decisions = {topic: text for topic, text in (state.get('user_decisions') or {}).items()
                         if isinstance(text, str) and text.strip()}
        record_sha = record.get('sha256') or ''
        consumed = dict(state.get('consumed_user_decisions') or {})
        user_decisions, used_keys, bare_topics = resolve_review_decisions(raw_decisions, wanted, record_sha, consumed)
        remaining_decisions = {k: v for k, v in raw_decisions.items() if k not in used_keys}
        if set(wanted) <= user_decisions.keys():
            parsed = [self._parse_user_disposition(topic, user_decisions[topic]) for topic in wanted]
            if any(item is None for item in parsed):
                questions = [
                    {
                        'topic': topic,
                        'reason': (
                            f'Ambiguous operator response {user_decisions[topic]!r} was not auto-accepted. '
                            'Reply with an explicit action: /accept <reason>, /repair <instruction>, '
                            '/reject <reason>, or /abort <reason>.'
                        ),
                        'evidence': [],
                        'check_path': record.get('path'),
                        'check_sha256': record.get('sha256'),
                    }
                    for topic, item in zip(wanted, parsed) if item is None
                ]
                return {
                    'pending_review': record,
                    'user_decisions': remaining_decisions,
                    'user_questions': questions,
                    'status': 'awaiting_user',
                    'stage': 'awaiting_user',
                    'message': 'awaiting explicit operator action (/accept, /repair, /reject, or /abort) for: '
                               + ', '.join(question['topic'] for question in questions),
                }
            for topic in bare_topics:
                consumed[topic] = {'decision': user_decisions[topic], 'check_sha256': record_sha}
            finished = {
                'dispositions': parsed,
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
        aborted = [item for item in dispositions if item.get('disposition') == 'aborted']
        base = {'dispositions': history,
                'user_decisions': remaining_decisions,
                'consumed_user_decisions': consumed,
                'message': str(finished.get('summary') or '')}
        base.update(self._record_experience_stage({**state, **base}, 'dispositions', finished))
        if aborted:
            reasons = '; '.join(f"{item.get('topic')}: {item.get('reason')}" for item in aborted)
            return {**base, 'pending_review': None, 'pending_reviews': [], 'user_questions': [],
                    **self._fail('operator aborted review: ' + reasons)}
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
                return {**base, 'pending_reviews': [], **self._fail('disposition repaired an artifact but the repair budget '
                                             'is exhausted')}
            owner = self._owner_stage(record.get('number'))
            repair_record = dict(record)
            reasons = [f"{item.get('topic')}: {item.get('reason')}" for item in repaired if item.get('reason')]
            if reasons:
                repair_record['repair_reasons'] = reasons
            extra = {'parameter_confirmation': None} if owner == 'plan_resolve' else {}
            return {**base, **extra,
                    'pending_reviews': [],
                    'repairs': repairs,
                    'repair_feedback': {'check': record.get('number'), 'record': repair_record},
                    'stage': owner,
                    'message': 'artifact repaired in disposition; re-running the owning stage and check'}
        remaining = list(state.get('pending_reviews') or [])
        if remaining:
            return {**base,
                    'pending_review': remaining[0],
                    'pending_reviews': remaining[1:],
                    'stage': 'dispositions',
                    'message': 'continuing to the next pending review record'}
        base['pending_reviews'] = []
        base['stage'] = state.get('disposition_return') or 'done'
        return base
