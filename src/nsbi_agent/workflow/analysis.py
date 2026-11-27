"""Derive analysis input and sample identity from the confirmed configuration."""
import math
import re
import shutil
import subprocess
import sys

from nsbi_agent.decay_chain import parse_decay_chain
from nsbi_agent.workflow.templates import analysis as template


def sample_label(process):
    if isinstance(process, dict):
        process = ' '.join(process['initial_state']) + ' > ' + ' '.join(process['final_state'])
    if not process:
        return 'Unspecified hard process'
    text = ' '.join(process.strip().removeprefix('generate ').split())
    chain = parse_decay_chain(text)
    if chain is None:
        return text  # Keep extended MadGraph syntax intact, including nested decays.
    production, decays = chain
    return ', '.join(' '.join(c.initial_state) + ' → ' + ' '.join(c.final_state)
                     for c in (production, *decays))


def is_standalone_decay(process):
    if isinstance(process, dict):
        incoming = process.get('initial_state') or []
    elif isinstance(process, str) and '>' in process:
        incoming = process.strip().removeprefix('generate ').split('>', 1)[0].split()
    else:
        return False
    return len(incoming) == 1


def analysis_config(task_id, request, event_file):
    simulation = request.get('simulation') or {}
    generation = simulation.get('generation') or {}
    analysis = request.get('analysis') or {}
    identity = {'task_id': task_id, 'sample_label': sample_label(simulation.get('process')),
                'standalone_decay': is_standalone_decay(simulation.get('process')),
                'event_file': str(event_file), 'nevents': generation.get('nevents'), 'seed': generation.get('seed')}
    settings = template.mass_settings(analysis) if standard_plot(analysis) else dict(analysis)
    return {**settings, **identity}


def standard_plot(analysis):
    """Only dispatch to the template when it represents the entire requested analysis."""
    if analysis.keys() - {'pair_pdg_ids', 'bins', 'range_GeV', 'observable'}:
        return False
    settings = template.mass_settings(analysis)
    pair, bins, bounds = (settings[key] for key in ('pair_pdg_ids', 'bins', 'range_GeV'))
    return (template.mass_observable(settings['observable'])
            and isinstance(pair, list) and len(pair) == 2
            and all(type(pid) is int for pid in pair) and pair[0] != pair[1]
            and type(bins) is int and bins > 0
            and isinstance(bounds, list) and len(bounds) == 2
            and all(type(x) in (int, float) and math.isfinite(x) for x in bounds)
            and bounds[0] < bounds[1])


def per_bin_spectrum(analysis, spectrum):
    """The per-bin renderer implements just the nominal event weight."""
    if analysis.get('reweighting'):
        return False
    plot = str(analysis.get('plot_request', ''))
    # Only an explicitly nominal/central weight is supported by this renderer.
    plot = re.sub(r'(?<!non[- ])\b(?:nominal|central)\s+(?:event\s+)?weights?\b', '', plot, flags=re.I)
    plot = re.sub(r'(?<!非)(?:名义|中心)(?:事例)?权重', '', plot)
    if re.search(r'\bweights?\b|\bre[- ]?weight|\brwgt|\bnon[- ]?nominal|\bmulti[- ]?weight'
                 r'|\b(?:scale|PDF)\s+(?:variation|envelope)|\bSM\s+(?:vs\.?|versus)\s+EFT|重加权|权重|非名义',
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
        r'|(?:pb\s*/|\bper\s+)\s*(?:GeV|TeV|MeV)\b|单位面积|概率密度|归一化(?:到|为)\s*1|微分截面',
        text, re.I)


def plot_standard(directory):
    program = directory / 'analysis.py'
    shutil.copyfile(template.__file__, program)
    result = subprocess.run([sys.executable, '-I', '-B', str(program)], cwd=directory,
                            capture_output=True, text=True)
    if result.returncode:
        raise ValueError('Plotting failed: ' + (result.stderr or result.stdout)[-1500:].strip())
    return {'plot': str(directory / 'plot.png'), 'table': str(directory / 'analysis.json'),
            'program': str(program)}


def check_analysis_table(table):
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
        if isinstance(value, dict):
            return any(has_measurement(v) for k, v in value.items() if k not in metadata
                       and not (k == 'bins' and isinstance(v, (int, float))))
        if isinstance(value, list):
            return any(has_measurement(v) for v in value)
        return type(value) is int or (type(value) is float and math.isfinite(value))

    if not has_measurement(table):
        raise ValueError('The numerical table must contain a finite measured value')


def write_readout(path, table, config, processes):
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
    path.write_text('\n\n'.join(lines) + '\n', encoding='utf-8')
