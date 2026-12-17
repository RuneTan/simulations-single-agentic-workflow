"""Verify the delivered artifacts and finish the task."""
from __future__ import annotations

import math
from pathlib import Path

from nsbi_agent.checkers.gate3_card_rules import CUT_FIELDS
from nsbi_agent.models.catalog import load_catalog
from nsbi_agent.physics.decay_chain import is_standalone_decay, process_channels, sample_label
from nsbi_agent.physics.readers import banner_sections, parse_lha, read_file, read_init, read_run_card
from nsbi_agent.workflow.agent import StageError
from nsbi_agent.workflow.parameters import mass_settings, standard_plot
from nsbi_agent.workflow.prompts import stage_experience
from nsbi_agent.workflow.state import PROJECT_ROOT, TaskState, read_json, sha256_file


class DeliveryStages:
    """Deliver analysis artifacts, capture experience, and close terminal tasks."""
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
            decay = is_standalone_decay(simulation.get('process'))
            sample_reading = {'events': sample_data.get('events'),
                              'nominal': sample_data.get('nominal'),
                              ('init_partial_width_GeV' if decay
                               else 'init_cross_section_pb'): [
                                  row.get('reported_partial_width_GeV' if decay else 'reported_cross_section_pb',
                                          row.get('reported_cross_section_pb'))
                                  for row in (sample_data.get('init') or {}).get('processes') or []]}
            if sample_data.get('eft_validity'):
                sample_reading['eft_validity'] = sample_data['eft_validity']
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
            **({'flavour_scheme_notice': data['flavour_scheme_notice']}
               if data.get('flavour_scheme_notice') else {}),
            'scope_note': 'Use recorded card values and their units for actual settings; generation.cuts describes the request.',
        }

    def _analysis_artifact(self, name, directory, *, root=None, optional=False):
        """Resolve and validate a proposed analysis artifact."""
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
        """Resolve the particle-level spectrum for delivery."""
        from nsbi_agent.optional.analysis_delivery import particle_spectrum

        return particle_spectrum(self, state, config, config_path)

    def node_analyze_deliver(self, state: TaskState) -> dict:
        """Assemble the verified inputs and produce the requested analysis and readout."""
        from nsbi_agent.workflow.graph import checks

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
        analysis_req = request.get('analysis') or {}
        native = not particle and standard_plot(analysis_req)
        lhe_only = not particle and not analysis_req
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
                'normalization': (
                    'generator LHE partial widths (GeV) and event counts'
                    if config['standalone_decay'] else 'generator LHE cross sections (pb) and event counts'
                ),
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
            from nsbi_agent.physics.widths import analyze_forced_shower_decays
            forced_info = analyze_forced_shower_decays(config.get('shower_decays') or [])
            if forced_info is not None:
                table['forced_decays'] = True
                table['cross_section_kind'] = forced_info['cross_section_kind']
                table['forced_decay_parents'] = forced_info['forced_parent_pdgs']
                table['forced_decay_modes'] = forced_info['forced_decay_modes']
                table['conditional_decay_notice'] = forced_info['conditional_decay_notice']
            if configuration.get('sample_reading', {}).get('eft_validity'):
                table['eft_validity'] = configuration['sample_reading']['eft_validity']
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
        elif lhe_only:
            self.store.event('plot_selected', mode='lhe_only')
            processes = read_init(event_file, decay=config['standalone_decay'])
            sample_reading = configuration.get('sample_reading') or {}
            actual_events = sample_reading.get('events')
            if actual_events is None:
                actual_events = _count_lhe_events(event_file)
            table = {
                'task_id': state['task_id'],
                'sample_label': config['sample_label'],
                'observable': 'lhe_delivery_summary',
                'observable_unit': '',
                'selection': 'unfiltered LHE (no plot or spectrum requested)',
                'normalization': (
                    'generator LHE partial widths (GeV) and event counts'
                    if config['standalone_decay'] else 'generator LHE cross sections (pb) and event counts'
                ),
                'events': actual_events,
                'init_processes': processes,
            }
            if sample_reading.get('eft_validity'):
                table['eft_validity'] = sample_reading['eft_validity']
            check_analysis_table(table)
            table_path = self.store.write_json('analysis/analysis.json', table)
            summary = directory / 'summary.md'
            write_readout(summary, table, config, processes)
            quantity = 'partial widths' if config['standalone_decay'] else 'cross sections'
            delivery = {
                'plot_mode': 'lhe_only',
                'analysis_config': str(config_path),
                'analysis_config_sha256': sha256_file(config_path),
                'table': str(table_path),
                'table_sha256': sha256_file(table_path),
                'summary': str(summary),
                'summary_sha256': sha256_file(summary),
                'init_processes': processes,
                'events': event_file,
                'analysis_summary': f'Verified LHE sample and generator {quantity} are ready (no plot requested).',
            }
        else:
            from nsbi_agent.optional.analysis_delivery import deliver_plots

            delivery, finished = deliver_plots(self, state, configuration, config_path, event_file,
                                               hepmc if particle else None, native)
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
        if not native and not hepmc_only and not lhe_only:
            updates.update(self._record_experience_stage({**state, **updates}, 'analyze_deliver', finished))
        return updates

    def node_experience(self, state: TaskState) -> dict:
        """Collect and validate experience from the finished simulation."""
        from nsbi_agent.workflow.graph import checks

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
        from nsbi_agent.optional import experience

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
        """Build the successful terminal state and task summary."""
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
        """Build the failed terminal state."""
        return {'status': 'failed', 'exit_code': 1, 'stage': 'failed',
                'message': state.get('message') or 'task failed'}


def _count_lhe_events(event_file: str) -> int | None:
    """Count actual <event> records in a plain or gzip-compressed LHE file."""
    import gzip
    import re
    path = Path(event_file)
    if not path.is_file():
        return None
    pattern = re.compile(rb'<event(?:\s|>)')
    try:
        opener = gzip.open if path.suffix.lower() == '.gz' else open
        with opener(path, 'rb') as stream:
            return sum(len(pattern.findall(line)) for line in stream)
    except OSError:
        return None


def analysis_config(task_id, request, event_file):
    """Return the analysis configuration for the request."""
    simulation = request.get('simulation') or {}
    generation = simulation.get('generation') or {}
    analysis = request.get('analysis') or {}
    identity = {'task_id': task_id, 'sample_label': sample_label(simulation.get('process')),
                'standalone_decay': is_standalone_decay(simulation.get('process')),
                'event_file': str(event_file), 'nevents': generation.get('nevents'), 'seed': generation.get('seed')}
    settings = mass_settings(analysis) if standard_plot(analysis) else dict(analysis)
    return {**settings, **identity}


def check_analysis_table(table):
    """Validate a delivered analysis table."""
    if not isinstance(table, dict) or not all(isinstance(table.get(key), str) and table[key].strip()
                                              for key in ('observable', 'selection')):
        raise ValueError('The custom numerical table must identify the observable, selection and normalization')
    normalization = table.get('normalization')
    if isinstance(normalization, dict):
        normalization = normalization.get('convention') or normalization.get('description')
    if not isinstance(normalization, str) or not normalization.strip():
        raise ValueError('Identify the normalization convention in text or a normalization.convention field')
    if not isinstance(table.get('observable_unit'), str):
        raise ValueError('The custom numerical table must specify the axis unit (empty for dimensionless)')
    metadata = {'observable', 'observable_unit', 'selection', 'normalization', 'units', 'case_id', 'task_id',
                'metadata', 'seed', 'nevents', 'sample_label', 'event_file', 'file_sha256', 'pair_pdg_ids',
                'edges', 'bin_edges', 'bin_width', 'range_GeV'}

    def has_measurement(value):
        """Find a finite numeric measurement outside recognized metadata fields."""
        if isinstance(value, dict):
            return any(has_measurement(v) for k, v in value.items() if k not in metadata
                       and not (k == 'bins' and isinstance(v, (int, float))))
        if isinstance(value, list):
            return any(has_measurement(v) for v in value)
        return type(value) is int or (type(value) is float and math.isfinite(value))

    if not has_measurement(table):
        raise ValueError('The numerical table must contain a finite measured value')


def write_readout(path, table, config, processes):
    """Write the task readout from the available analysis evidence."""
    observable = table['observable']
    unit = table.get('observable_unit')
    axis = f'{observable} [{unit}]' if unit else str(observable)
    lines = [f"Sample: `{config['sample_label']}`", f"Observable: `{axis}`"]
    for label, key in [('Selection', 'selection'), ('Normalization', 'normalization'),
                       ('Bin uncertainty', 'bin_uncertainty'), ('Events in the LHE', 'events'),
                       ('Hard events', 'hard_events'), ('HepMC2 events', 'hepmc_events'),
                       ('HepMC2 file', 'hepmc'), ('Selected pairs', 'selected_pairs'),
                       ('Bins', 'bins'), ('Histogram range (GeV)', 'range_GeV')]:
        if key in table:
            lines.append(f'{label}: {table[key]}')
    if table.get('selected_pairs') == 0:
        lines.append('No pair passed the stated selection in this sample.')
    if config.get('standalone_decay'):
        quantity, value, error, unit = 'Integrated partial width', 'partial_width_GeV', 'error_GeV', 'GeV'
    else:
        quantity, value, error, unit = 'Cross section', 'cross_section_pb', 'error_pb', 'pb'
    for row in processes:
        lines.append(f"{quantity} (LHE init, process {row['process_id']}): "
                     f"{row[value]:.9g} ± {row[error]:.9g} {unit} (generator integration error)")
    if table.get('eft_validity'):
        ev = table['eft_validity']
        lines.append(
            f"EFT validity monitor (Lambda = {ev['cutoff_GeV']:.6g} GeV): "
            f"{ev['above_cutoff_events']} events ({ev['above_cutoff_fraction']:.2%}; "
            f"{ev['above_cutoff_abs_weight_fraction']:.2%} |weight|) have partonic sqrt(s_hat) > Lambda "
            f"(max {ev['max_sqrt_shat_GeV']:.6g} GeV; {ev['note']})"
        )
    if table.get('conditional_decay_notice'):
        lines.append(f"Physics notice: {table['conditional_decay_notice']}")
    path.write_text('\n\n'.join(lines) + '\n', encoding='utf-8')
