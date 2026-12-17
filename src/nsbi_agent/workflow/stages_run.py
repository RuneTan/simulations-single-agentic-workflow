"""Await generation, verify the sample and shower particle-level events."""
from __future__ import annotations

import re
from pathlib import Path

from nsbi_agent.workflow.state import TaskState, json_fingerprint, sha256_file


class RunStages:
    """Poll generation, verify output and run-record evidence, and hand off particle-level events."""
    def node_await_job(self, state: TaskState) -> dict:
        """Poll the saved job and route completion, timeout, or loss without launching another job."""
        from nsbi_agent.workflow.graph import checks, load_job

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
                try:
                    updates['banner'] = checks.find_banner(record)
                except ValueError:
                    updates['banner'] = None
            return updates
        reason = 'job %s (exit code %s)' % (record['status'], record.get('exit_code'))
        timeout_info = {}
        if record['status'] == 'timeout':
            record = self.jobs.cancel(record)
            # The original job may still write outputs until its exit is observed.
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
        """Verify events and the native run record before analysis or targeted repair."""
        from nsbi_agent.workflow.graph import checks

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
        banner_error = None
        try:
            banner = checks.find_banner(state.get('job') or {})
        except ValueError as error:
            banner = None
            banner_error = str(error)
        banner_record = None
        if banner_error is not None:
            banner_record = {'number': 3, 'status': 'failed', 'phase': 'run_record',
                             'errors': [banner_error], 'path': None}
            updates = {**updates, **self._record_check({**state, **updates}, 'cards_run_record',
                                                      banner_record)}
        elif self.gates_enabled or banner:
            banner_state = {**state, 'banner': banner}
            try:
                banner_record = checks.run_card_check(self.store, banner_state, version, 'run_record')
            except (OSError, ValueError) as error:
                banner_record = {'number': 3, 'status': 'failed', 'phase': 'run_record',
                                 'errors': [str(error)], 'path': None}
            updates = {**updates, **self._record_check({**state, **updates}, 'cards_run_record',
                                                      banner_record)}
            if banner:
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
        # An empty phase space sends the task back to planning to review cuts and inputs.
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
                    'errors': [
                        'phase_space.zero_cross_section: MadGraph reported zero cross section '
                        '(check generation cut minimum/maximum bounds, cut_decays, and model/PDF settings). '
                        + zero_diag.splitlines()[0]
                    ],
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
        if status == 'failed' and banner is None:
            if self._can_repair(state):
                updates.update(repairs=int(state.get('repairs') or 0) + 1, stage='prepare_cards',
                               job={}, repair_feedback={'check': 4, 'record': record})
            else:
                updates.update(self._fail('checker 4 failed and the repair budget is exhausted'))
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
        unresolved = []
        if status == 'needs_review' and not self._review_resolved(state, record):
            unresolved.append(record)
        if banner_status == 'needs_review' and not self._review_resolved(state, banner_record):
            unresolved.append(banner_record)
        if unresolved:
            updates.update(stage='dispositions', pending_review=unresolved[0],
                           pending_reviews=unresolved[1:],
                           disposition_return='analyze_deliver')
            return updates
        updates['stage'] = 'analyze_deliver'
        return updates

    def node_shower(self, state: TaskState) -> dict:
        """Bind the Pythia input to the accepted LHE and retain the shower output for analysis."""
        from nsbi_agent.workflow.graph import checks, shower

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
        signature = json_fingerprint([digest, shower.settings(commands, seed, events)])
        destination = self.store.workspace / 'shower' / signature
        record = shower.run(self.task.get('case_id') or state['task_id'], commands, lhe, destination, events, seed)
        return {'shower': {'directory': str(destination), **record}, 'stage': 'analyze_deliver'}


def _zero_cross_section_diagnostic(job: dict | None) -> str | None:
    """Find the native zero-cross-section diagnostic in the available job log."""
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
