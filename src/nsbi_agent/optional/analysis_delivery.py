"""Run optional plot analyses and verify their delivered files."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from nsbi_agent.optional import analysis_template as template
from nsbi_agent.physics.decay_chain import is_standalone_decay, sample_label
from nsbi_agent.physics.readers import read_init
from nsbi_agent.workflow.agent import StageError
from nsbi_agent.workflow.parameters import standard_plot
from nsbi_agent.workflow.prompts import stage_analysis
from nsbi_agent.workflow.stages_deliver import analysis_config, check_analysis_table, write_readout
from nsbi_agent.workflow.state import read_json, sha256_file


def per_bin_spectrum(analysis, spectrum):
    """The per-bin renderer implements just the nominal event weight."""
    if analysis.get('reweighting'):
        return False
    plot = str(analysis.get('plot_request', ''))
    # Only an explicitly nominal/central weight is supported by this renderer.
    plot = re.sub(r'(?<!non[- ])\b(?:nominal|central)\s+(?:event\s+)?weights?\b', '', plot, flags=re.I)
    if re.search(r'\bweights?\b|\bre[- ]?weight|\brwgt|\bnon[- ]?nominal|\bmulti[- ]?weight'
                 r'|\b(?:scale|PDF)\s+(?:variation|envelope)|\bSM\s+(?:vs\.?|versus)\s+EFT',
                 plot, re.I):
        return False
    for options in (analysis, spectrum):
        convention = options.get('normalization')
        if convention and not re.fullmatch(r'pb\s*(?:/|per)\s*bin', str(convention).replace('_', ' ').strip(), re.I):
            return False
    text = ' '.join(str(value) for value in (analysis.get('plot_request', ''),
                    spectrum.get('plot_request', ''), spectrum.get('instructions', '')))
    # A choice of either convention explicitly permits the per-bin renderer.
    text = re.sub(r'pb\s*/\s*bin\s+or\s+pb\s*/\s*GeV|pb\s*/\s*GeV\s+or\s+pb\s*/\s*bin', '', text, flags=re.I)
    return not re.search(
        r'unit[-\s]+(?:area|normali[sz]ed)|probability[-\s]+density|normali[sz](?:ed?|ation)\s+to\s+(?:1\b|one\b|unity)'
        r'|d\s*(?:σ|\\?sigma)\s*/\s*d|differential\s+cross[-\s]section'
        r'|(?:pb\s*/|\bper\s+)\s*(?:GeV|TeV|MeV)\b',
        text, re.I)


def plot_standard(directory):
    """Generate the standard analysis plot from the delivered numerical table."""
    program = directory / 'analysis.py'
    shutil.copyfile(template.__file__, program)
    result = subprocess.run([sys.executable, '-I', '-B', str(program)], cwd=directory,
                            capture_output=True, text=True)
    if result.returncode:
        raise ValueError('Plotting failed: ' + (result.stderr or result.stdout)[-1500:].strip())
    return {'plot': str(directory / 'plot.png'), 'table': str(directory / 'analysis.json'),
            'program': str(program)}


def particle_spectrum(controller, state, config, config_path):
    """Run and verify the configured HepMC particle analysis for the current task."""
    directory = config_path.parent
    prompt = (
        "Implement this particle-level measurement as a Python selector. The controller will "
        "run it and tabulate the spectrum with nominal weights and statistical errors. Write selector.py in "
        f"{directory}. Provide module constants OBSERVABLE and SELECTION (readable strings), and "
        "def select(ev) returning (one scalar or None, dict of boolean flags for every named marginal "
        "cut). Apply hard-generation cuts only at the hard stage. At particle level impose only the published fiducial cuts. At-least and exactly are distinct. All physics objects, origin requirements, cutflows and pair choices follow the public task. "
        "ev is nsbi_agent.optional.particle_analysis.ParticleEvent: ev.record, ev.particles, ev.stable, "
        "ev.vector(p) -> FastJet PseudoJet (GeV), ev.prompt(p), ev.last_copies(signed_pid), "
        "Use ev.dressed_pairs(first_pid, second_pid, first_from=None, second_from=None, common_from=None) ONLY for ranked stable prompt e/mu pairs (|pid| in {11, 13}); NEVER call dressed_pairs for unstable particles such as taus (use decay_objects.last_copy_pairs instead). Each entry is ((particle, vector), (particle, vector)); the optional signed PDG origin arguments trace ancestry over all copies. ev.dressed() -> list of (original lepton, dressed PseudoJet) pairs for stable prompt e/mu. For open charm/bottom ghost tags use ev.last_open_hadrons(4 or 5) from the PDG quark content. ev.jets(radius, ghosts=particles, min_pt=0., max_abs_y=None) "
        "-> (PseudoJet, set of tagged barcodes) pairs sorted by pT after fiducial cuts. Apply object eligibility before ranking eligible jets. ev.ancestor_ids(p, signed_pid) returns a set of all ancestral barcodes of that signed species. For an origin requirement use ancestry (e.g. has_ancestor(p, signed_pid) or bool(ev.ancestor_ids(p, signed_pid))); avoid intersecting ancestor_ids with last_copies(pid, hard=True) barcodes unless you explicitly need the final hard copy only, because earlier copies have different barcodes. Require immediate daughters only when direct decay is specified. ev.ancestors(p) yields particles and stops at beam particles. For primary hard resonances ev.last_copies(signed_pid, hard=True) traces same-PDG parents to hard status 22 or 23. Test the requested decay using the immediate daughters of each returned copy. "
        "Always resolve named particles and antiparticles with nsbi_agent.optional.particle_analysis.pdg_id(name) (using EvtGen names, e.g. pdg_id('tau+') == -15, pdg_id('mu+') == -13, pdg_id('D-') == -411) rather than hardcoding signed integers. pyhepmc particles have .pid, .id, .status, .parents and .children. Call these documented methods directly. Never catch API errors and silently replace missing objects with empty lists or zero. Return all counters on "
        "every event, including rejected events, and return None as the observable whenever any required selection/preselection flag is False. Do not perform file I/O from select. "
        "Use nsbi_agent.optional.decay_objects for HepMC decay trees (exact return types): "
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
        finished = controller._run_agent_stage(state, 'analyze_deliver', prompt,
            allowed_tools=frozenset({'write_file','finish_stage'}))
        program = controller._analysis_artifact((finished.get('artifacts') or {}).get('program'), directory)
        result = subprocess.run([sys.executable, '-I','-m','nsbi_agent.optional.particle_analysis',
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
                controller.store.event('particle_analysis_zero_selection', attempt=attempt + 1,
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
        controller.store.event('particle_analysis_error', attempt=attempt+1, diagnostic=diagnostic)
        prompt += '\nRepair your existing selector using this runtime error:\n' + diagnostic
    raise StageError('Particle analysis failed: ' + diagnostic)


def deliver_plots(controller, state, configuration, config_path, event_file, hepmc, native):
    """Dispatch the applicable optional analysis and validate its output artifacts."""
    directory = config_path.parent
    config = read_json(config_path)
    spectrum = controller.task.get('particle_spectrum') if hepmc is not None else None
    controller.store.event('plot_selected', mode='template' if native else 'agent')
    finished = None
    if native:
        artifacts = plot_standard(directory)
    elif spectrum and not config['standalone_decay'] and per_bin_spectrum(config, spectrum):
        artifacts, finished = controller._particle_spectrum(state, config, config_path)
    else:
        prompt = stage_analysis(config, configuration, directory)
        finished = controller._run_agent_stage(state, 'analyze_deliver', prompt)
        artifacts = finished.get('artifacts') or {}
    delivery = {'plot_mode': 'template' if native else 'agent', 'analysis_config': str(config_path),
                'analysis_config_sha256': sha256_file(config_path)}
    for name in ('table', 'program'):
        artifact = artifacts.get(name)
        root = controller.store.workspace if Path(artifact or '').is_absolute() else directory
        path = controller._analysis_artifact(artifact, directory, root=root)
        delivery[name] = str(path)
        delivery[name + '_sha256'] = sha256_file(path)
    table = read_json(Path(delivery['table']))
    check_analysis_table(table)
    processes = table['init_processes'] if native else read_init(event_file, decay=config['standalone_decay'])
    readout_table = dict(table)
    if hepmc is not None and not readout_table.get('conditional_decay_notice'):
        from nsbi_agent.physics.widths import analyze_forced_shower_decays
        forced_info = analyze_forced_shower_decays(config.get('shower_decays') or [])
        if forced_info is not None:
            readout_table['conditional_decay_notice'] = forced_info['conditional_decay_notice']
    if not readout_table.get('eft_validity') and configuration.get('sample_reading', {}).get('eft_validity'):
        readout_table['eft_validity'] = configuration['sample_reading']['eft_validity']
    summary = directory / 'summary.md'
    write_readout(summary, readout_table, config, processes)
    delivery.update(summary=str(summary), summary_sha256=sha256_file(summary), init_processes=processes)
    plot = controller._analysis_artifact(artifacts.get('plot'), directory, root=controller.store.workspace, optional=True)
    if plot:
        delivery.update(plot=str(plot), plot_sha256=sha256_file(plot))
        vector = controller._analysis_artifact(plot.with_suffix('.svg'), directory, root=controller.store.workspace, optional=True)
        if vector:
            delivery.update(plot_vector=str(vector), plot_vector_sha256=sha256_file(vector))
    delivery['events'] = event_file
    if hepmc is not None:
        digest = sha256_file(hepmc)
        if digest != state['shower'].get('hepmc_sha256'):
            raise StageError('HepMC SHA-256 does not match the shower record')
        delivery.update(hepmc=str(hepmc), hepmc_sha256=digest, shower=state['shower']['directory'])
    quantity = 'partial widths' if config['standalone_decay'] else 'cross sections'
    delivery['analysis_summary'] = f'Numerical table and generator {quantity} are ready.'
    return delivery, finished
