"""Prepare, check, freeze and launch the reviewed native cards."""
from __future__ import annotations

import json
from pathlib import Path
from subprocess import TimeoutExpired

from nsbi_agent.checkers.gate2_spec import reference_sm_inputs
from nsbi_agent.models.catalog import load_catalog
from nsbi_agent.models.selection import select_identity, simulation_model_query
from nsbi_agent.physics.boson_cuts import BOSON_PT, install_boson_pt_hook
from nsbi_agent.workflow.agent import StageError
from nsbi_agent.workflow.card_preparation import NoDiagrams
from nsbi_agent.workflow.card_review import checklist
from nsbi_agent.workflow.jobs import cold_launch_signature
from nsbi_agent.workflow.prompts import stage_prepare_cards
from nsbi_agent.workflow.state import TaskState, json_fingerprint, sha256_file, utc_now


class CardStages:
    """Move from a confirmed request through native card checks and approval to a detached job."""
    def node_prepare_cards(self, state: TaskState) -> dict:
        """Prefer native export for supported confirmed requests and route other cases to review or model authoring."""
        from nsbi_agent.workflow.graph import prepare_confirmed

        confirmed = bool(state.get('parameter_confirmation'))
        if 'parameter_form' in self.task and (
            not confirmed or state.get('request_sha256') != json_fingerprint(state.get('request'))
        ):
            raise StageError('The parameter form must be confirmed before writing cards.')
        attempt = int(state.get('attempts') or 0) + 1
        feedback = state.get('repair_feedback')
        feedback = feedback['record'] if feedback and feedback.get('check') in (3, 4) else None
        runtime = self.task.get('runtime') or {}
        native_enabled = runtime.get('native_card_preparation', True)
        use_export_tool = runtime.get('require_card_review', True) and native_enabled
        prompt = stage_prepare_cards(state['request'], state['workspace'], attempt, feedback,
                                     self._experience_retrieval(state), parameters_confirmed=confirmed,
                                     request_text=state.get('user_request'),
                                     human_review=use_export_tool)
        finished = None
        failed = (feedback or {}).get('failed_checks') or []
        short_run = bool(failed) and all(
            len(row) == 3 and row[0] == 'sample.event_count'
            and str(row[1]).isdigit() and str(row[2]).isdigit() and 0 < int(row[2]) < int(row[1])
            for row in failed)
        request_changed = state.get('prepared_request_sha256') != state.get('request_sha256')
        # Layer 2 (native_card_preparation): attempt deterministic LO export whenever enabled,
        # for both parameter-form tasks and free-form plans (supporting orthogonal L1 ablation).
        can_try_native = native_enabled and (confirmed or 'parameter_form' not in self.task)
        if can_try_native and ((not feedback and (attempt == 1 or request_changed)) or short_run):
            try:
                target = self.store.workspace / 'attempts' / f'{attempt:03d}'
                # An isolated event shortfall calls for more survey effort with the same request.
                if short_run:
                    finished = prepare_confirmed(state['request'], target, hard_survey=min(2, attempt - 1))
                    self.store.event('short_sample_integration_retry', failures=failed, attempt=attempt)
                else:
                    effort = runtime.get('integration_effort', 0)
                    finished = (prepare_confirmed(state['request'], target, hard_survey=effort)
                                if effort else prepare_confirmed(state['request'], target))
            except NoDiagrams as error:
                if self.gates_enabled and self._can_repair(state):
                    record = {'number': 2, 'version': state.get('spec_version', 0) + 1, 'status': 'failed',
                              'bindings': {'request_sha256': state['request_sha256']},
                              'errors': [f'native_process: {error}'],
                              'failed_checks': [['native_process', 'at least one amplitude for the confirmed channel', str(error)]]}
                    self.store.event('confirmed_process_rejected', diagnostic=str(error))
                    return {'stage': 'plan_resolve', 'attempts': attempt, 'parameter_confirmation': None,
                            'repair_feedback': {'check': 2, 'record': record}, 'repairs': int(state.get('repairs') or 0) + 1}
                prompt += '\nMadGraph rejected the confirmed process:\n' + str(error)
            except (KeyError, TypeError, ValueError, OSError, TimeoutExpired) as error:
                self.store.event('native_card_fallback', reason=str(error))
                # A reviewed run must revisit auto-confirmed parameters before model-authored fallback.
                if (state.get('parameter_confirmation_mode') == 'auto'
                        and (self.task.get('runtime') or {}).get('require_card_review', True)
                        and 'parameter_form' in self.task):
                    return {'stage': 'plan_resolve', 'parameter_confirmation': None, 'parameter_confirmation_mode': None,
                            'parameter_review_requested': True, 'native_fallback_notice': str(error)}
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
        # Ensure the deterministic boson_pt Fortran hook is installed before Gate 3 inspects
        # SubProcesses/dummy_fct.f, even when cards were authored via the general Card Agent.
        # Defer binding errors to Gate 3 so the repair loop can fix malformed process cards.
        self._install_boson_pt_if_requested(state['request'], cwd, strict=False)
        expected = [str(Path(item).resolve()) for item in (proposed.get('expected_outputs') or [])]
        if any(not Path(path).is_relative_to(self.store.workspace) for path in expected):
            raise StageError('job outputs must stay inside the task workspace')
        updates = {
            'attempts': attempt,
            'card_version': attempt,
            'prepared_request_sha256': state.get('request_sha256'),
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

    def node_inject_fixture(self, state: TaskState) -> dict:
        """Apply the configured test fixture before the card check."""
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
        """Check native cards, freeze their configuration, and route any failures or review topics."""
        from nsbi_agent.workflow.graph import checks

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

    def _install_boson_pt_if_requested(self, request: dict, cwd: Path, *, strict: bool = True) -> None:
        """Install the deterministic boson_pt Fortran hook when requested and not yet installed."""
        simulation = request.get('simulation') or {}
        cuts = (simulation.get('generation') or {}).get('cuts') or []
        if not any(isinstance(cut, dict) and cut.get('observable') == BOSON_PT for cut in cuts):
            return
        query = simulation_model_query(simulation.get('model') or {})
        try:
            hook, digest = install_boson_pt_hook(request, cwd,
                                                 {**select_identity(query), 'collection': query.collection})
        except (OSError, ValueError) as error:
            if strict:
                raise StageError(f'Cannot install the confirmed boson pT cut: {error}') from error
            return
        self.store.event('generation_cut_hook_installed', path=str(hook), sha256=digest)

    def node_launch(self, state: TaskState) -> dict:
        """Recheck the launch inputs and approval before starting background generation."""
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
        # Live cards can change while paused. Revalidate them against the frozen evidence.
        for name, item in snapshot.items():
            path = Path(live.get(name) or '')
            if not path.is_file() or sha256_file(path) != item['sha256']:
                if manual and self.gates_enabled and path.is_file():
                    return {'stage': 'check_cards', 'card_approval': None,
                            'message': 'The launch cards changed and require a new check.'}
                raise StageError('checked card changed before launch: ' + name)
        self._install_boson_pt_if_requested(state.get('request') or {}, cwd)
        signature = cold_launch_signature(cwd, script, live, self.job_timeout) if self.gates_enabled else None
        previous = state.get('timed_out_launch') or {}
        # A fresh directory alone cannot make an identical timed-out launch productive.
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
                        'user_questions': [], 'message': 'Review the native cards and approve with /run before starting event generation.'}
        expected_outputs = proposed.get('expected_outputs') or []
        preexisting_lhes = {
            str(p.resolve()): [p.stat().st_mtime_ns, p.stat().st_size]
            for root in [cwd, *(Path(item) for item in expected_outputs)]
            for p in ([root] if root.is_file() else (root.rglob('*') if root.is_dir() else ()))
            if p.is_file() and (p.suffix.lower() == '.lhe' or p.name.lower().endswith('.lhe.gz'))
        }
        job = self.jobs.start(name='generate_' + state['task_id'], command='bash ' + _quote(str(script)),
                              cwd=str(cwd), expected_outputs=expected_outputs,
                              timeout_seconds=self.job_timeout, cores=(state.get('runtime') or {}).get('cores'),
                              preexisting_lhes=preexisting_lhes)
        self.store.event('job_launched', job_id=job['job_id'], launch_number=int(state.get('job_launches') or 0) + 1,
                         checked_cards_frozen=bool(snapshot))
        return {'job': job, 'card_approval': None, 'card_review': None, 'cold_launch_signature': signature, 'job_launches': int(state.get('job_launches') or 0) + 1,
                'status': 'waiting_job', 'stage': 'await_job',
                'message': 'background job started; exit the foreground and resume when it finishes'}


def _quote(text: str) -> str:
    """Shell-quote a path for the launch command."""
    return "'" + text.replace("'", "'\\''") + "'"


def _line_diff(before: str, after: str) -> str:
    """Summarize changes to the native card text."""
    before_lines = before.splitlines()
    after_lines = after.splitlines()
    output = []
    for index, (old, new) in enumerate(zip(before_lines, after_lines), 1):
        if old != new:
            output.append('line %d:\n- %s\n+ %s' % (index, old, new))
    if len(before_lines) != len(after_lines):
        output.append('line count changed: %d -> %d' % (len(before_lines), len(after_lines)))
    return '\n'.join(output) + ('\n' if output else '')
