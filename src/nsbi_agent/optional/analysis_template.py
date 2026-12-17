#!/usr/bin/env python3
"""Analysis program template for the NSBI single-Agent workflow.

The workflow copies this file into its task workspace and writes a small
``analysis_config.json`` next to it.  The program is deliberately independent
of the workflow code so that the sample analysis can be checked by a separate
program. It computes the invariant mass of a requested final-state particle pair:

* four-momenta selected by pair_pdg_ids (default [11, -11] for e-/e+),
* configurable histogram: ``bins`` equal-width bins over ``range_GeV``,
  half-open on the right (m < lo underflow, m >= hi overflow),
* per-bin sumw / sumw2 / sqrt(sumw2) of the stored nominal XWGTUP weights,
* the init-reported cross section in pb,
* analysis.json, a labeled vector figure and its PNG preview.

Required config keys: event_file; optional: task_id, sample_label, nevents,
seed, pair_pdg_ids, observable, bins and range_GeV. The legacy dielectron
configuration defaults to 10 bins over [66.0, 116.0] GeV.

Usage:  .venv/bin/python analysis.py        (reads ./analysis_config.json)
"""
import gzip
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path


def mass_observable(name):
    """Accept a mass expression or a descriptive bare invariant-mass label."""
    particle = r'(?:mu|tau|nu|gamma|[eℓlμτjbctudsγawzhg])(?:bar|[+~-])?'
    pair = rf'(?:pair|{particle}\s*{particle})'
    return isinstance(name, str) and bool(re.fullmatch(
        rf'm(?:ass|({particle})\1(?:bar)?|_{pair}|\s*\({pair}\)|_?\{{{pair}\}})?'
        r'|(?:(?:pair|dilepton|dijet)[\s_-]+)?(?:invariant[\s_-]+)?mass',
        name.strip(), re.I))


def mass_settings(analysis):
    observable = analysis.get('observable')
    pair = analysis.get('pair_pdg_ids')
    if pair is None and isinstance(observable, str) and observable.casefold() in ('m_ee', 'mee'):
        pair = [11, -11]
    electrons = pair in ([11, -11], [-11, 11])
    return {'pair_pdg_ids': pair, 'observable': observable or ('m_ee' if electrons else 'm_pair'),
            'bins': analysis.get('bins', 10),
            'range_GeV': analysis.get('range_GeV', [66.0, 116.0] if electrons else None)}


def tag(element):
    return element.tag.rsplit('}', 1)[-1]


def init_processes(init, decay=False):
    """Read subprocess rates and integration errors from an LHE initialization element."""
    rows = [line.split() for line in (init.text or '').splitlines() if line.split() and not line.lstrip().startswith('#')]
    nprocess = int(rows[0][9])
    if nprocess < 1 or len(rows) <= nprocess:
        raise ValueError('Incomplete LHE init process list')
    def number(value):
        return float(value.lower().replace('d', 'e'))
    value, error = ('partial_width_GeV', 'error_GeV') if decay else ('cross_section_pb', 'error_pb')
    return [{'process_id': int(row[3]), value: number(row[0]), error: number(row[1])}
            for row in rows[1:1 + nprocess]]


def read_init(path, decay=False):
    """Locate the LHE initialization block in a plain or gzip-compressed sample."""
    opener = gzip.open if str(path).lower().endswith('.gz') else open
    with opener(path, 'rb') as stream:
        for _, element in ET.iterparse(stream, events=('end',)):
            if tag(element) == 'init':
                return init_processes(element, decay)
    raise ValueError('LHE init block missing')


def read_init_strategy(path):
    """Read the LHE weighting strategy integer IDWTUP from <init>."""
    opener = gzip.open if str(path).lower().endswith('.gz') else open
    with opener(path, 'rb') as stream:
        for _, element in ET.iterparse(stream, events=('end',)):
            if tag(element) == 'init':
                rows = [line.split() for line in (element.text or '').splitlines()
                        if line.split() and not line.lstrip().startswith('#')]
                if not rows or len(rows[0]) < 9:
                    raise ValueError('Incomplete LHE init header')
                return int(rows[0][8])
    raise ValueError('LHE init block missing')


def _read_events(path, pair_pdg_ids, decay=False):
    """Read nominal LHE weights and optional unique-pair masses, with subprocess rates and the sample digest."""
    raw = Path(path).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    stream = gzip.decompress(raw) if str(path).lower().endswith('.gz') else raw
    root = ET.fromstring(stream)
    init = root.find('.//init')
    if init is None:
        raise ValueError('LHE init block missing')
    processes = init_processes(init, decay)
    events = []
    for element in root.iter('event'):
        lines = [line.split() for line in (element.text or '').splitlines() if line.split()]
        nup = int(lines[0][0])
        weight = float(lines[0][2].replace('D', 'e'))
        particles = {}
        for row in lines[1:1 + nup]:
            pid, status = int(row[0]), int(row[1])
            if status != 1:
                continue
            p = (float(row[9]), float(row[6]), float(row[7]), float(row[8]))  # E, px, py, pz
            particles.setdefault(pid, []).append(p)
        mass = None
        first, second = (particles.get(pid, []) for pid in pair_pdg_ids)
        # Require a unique final-state pair to avoid an arbitrary pairing.
        if len(first) == 1 and len(second) == 1:
            total = [a + b for a, b in zip(first[0], second[0])]
            mass2 = total[0] ** 2 - total[1] ** 2 - total[2] ** 2 - total[3] ** 2
            mass = math.sqrt(max(mass2, 0.0))
        events.append((mass, weight))
    return events, processes, digest


def read_events(path, pair_pdg_ids=(11, -11)):
    """Return nominal event records, subprocess cross sections, and the sample digest."""
    events, processes, digest = _read_events(path, pair_pdg_ids)
    return events, [p['cross_section_pb'] for p in processes], digest


def histogram(events, lo, hi, bins):
    """Accumulate signed and squared weights in uniform bins with separate flow totals."""
    edges = [lo + index * (hi - lo) / bins for index in range(bins + 1)]
    width = (hi - lo) / bins
    sumw = [0.0] * bins
    sumw2 = [0.0] * bins
    underflow = {'sumw': 0.0, 'sumw2': 0.0, 'count': 0}
    overflow = {'sumw': 0.0, 'sumw2': 0.0, 'count': 0}
    for mass, weight in events:
        if mass is None:
            continue
        if mass < lo:
            underflow['sumw'] += weight
            underflow['sumw2'] += weight * weight
            underflow['count'] += 1
        elif mass >= hi:
            overflow['sumw'] += weight
            overflow['sumw2'] += weight * weight
            overflow['count'] += 1
        else:
            index = min(int((mass - lo) / width), bins - 1)
            sumw[index] += weight
            sumw2[index] += weight * weight
    return edges, sumw, sumw2, underflow, overflow


def main():
    """Read the analysis configuration and write the mass spectrum and its supporting totals."""
    config = json.loads(Path('analysis_config.json').read_text())
    event_file = config['event_file']
    settings = mass_settings(config)
    pair_pdg_ids = settings['pair_pdg_ids']
    if (not isinstance(pair_pdg_ids, list) or len(pair_pdg_ids) != 2 or any(type(pid) is not int for pid in pair_pdg_ids)
            or pair_pdg_ids[0] == pair_pdg_ids[1]):
        raise SystemExit('analysis_config: pair_pdg_ids requires two distinct integer PDG IDs')
    observable = settings['observable']
    if not mass_observable(observable):
        raise SystemExit('analysis_config: expected a pair invariant-mass observable, e.g. m(pair)')
    sample = config.get('sample_label') or config.get('task_id') or 'Unspecified hard process'
    bins = int(settings['bins'])
    if settings['range_GeV'] is None:
        raise SystemExit('analysis_config: specify range_GeV for the selected pair')
    lo, hi = settings['range_GeV']
    lo, hi = float(lo), float(hi)
    if bins < 1 or lo >= hi:
        raise SystemExit('analysis_config: bins must be positive and range_GeV ordered')
    decay = config.get('standalone_decay', False)
    events, processes, digest = _read_events(event_file, pair_pdg_ids, decay)
    quantity = 'partial_width_GeV' if decay else 'cross_section_pb'
    rates = [row[quantity] for row in processes]
    edges, sumw, sumw2, underflow, overflow = histogram(events, lo, hi, bins)
    # Signed weights can cancel in a bin. Their squares contribute independently to its variance.
    sqrt_sumw2 = [math.sqrt(value) for value in sumw2]
    total_sumw = sum(weight for _, weight in events)
    total_sumw2 = sum(weight * weight for _, weight in events)
    paired = sum(1 for mass, _ in events if mass is not None)
    selection = ('final-state PDG %d + PDG %d, status 1; exactly one particle of each ID; invariant mass of the pair'
                 % tuple(pair_pdg_ids))
    table = {
        'task_id': config.get('task_id'),
        'sample_label': sample,
        'event_file': str(Path(event_file).resolve()),
        'file_sha256': digest,
        'events': len(events),
        'dilepton_pairs': paired if all(abs(pid) in (11, 13, 15) for pid in pair_pdg_ids) else 0,
        'selected_pairs': paired,
        'pair_pdg_ids': pair_pdg_ids,
        'observable': observable,
        'bins': bins,
        'range_GeV': [lo, hi],
        'bin_edges': edges,
        'sumw_per_bin': sumw,
        'sumw2_per_bin': sumw2,
        'sqrt_sumw2_per_bin': sqrt_sumw2,
        'underflow': underflow,
        'overflow': overflow,
        'sumw': total_sumw,
        'sumw2': total_sumw2,
        'sqrt_sumw2': math.sqrt(total_sumw2),
        'init_reported_' + quantity: rates,
        'normalization': 'per-bin sum of stored nominal XWGTUP weights',
        'selection': selection, 'observable_unit': 'GeV',
        'bin_uncertainty': 'sqrt(sum of squared stored nominal weights in each bin)',
        'init_processes': processes,
    }
    Path('analysis.json').write_text(json.dumps(table, indent=2) + '\n', encoding='utf-8')

    try:
        plot_mass_spectrum(table, config.get('seed', 'n/a'))
    except (ImportError, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        for name in ('plot.svg', 'plot.png'):
            if Path(name).is_file():
                Path(name).unlink()
        print(f'Optional mass plot unavailable: {error}', file=sys.stderr)

    print(json.dumps({key: table[key] for key in
                      ('events', 'selected_pairs', 'sumw', 'sumw2', 'bins',
                       'range_GeV')}, indent=2))
    print(quantity, rates)


def plot_mass_spectrum(table, seed):
    """Render the mass spectrum from the numerical analysis table."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    lo, hi = table['range_GeV']
    bins = table['bins']
    edges = table['bin_edges']
    width = (hi - lo) / bins
    centers = [(edges[i] + edges[i + 1]) / 2 for i in range(bins)]
    errors = [value if value > 0 else float('nan') for value in table['sqrt_sumw2_per_bin']]
    fig, ax = plt.subplots(figsize=(7, 5))
    ax.errorbar(centers, table['sumw_per_bin'], yerr=errors, fmt='o', capsize=3, color='tab:blue',
                ecolor='tab:blue', label='%s events, seed %s' % (table['events'], seed))
    ax.set_xlabel('%s [GeV]' % table['observable'], parse_math=False).set_gid('observable-axis')
    ax.set_ylabel('Sum of nominal weights / bin (width %g GeV)' % width)
    title = textwrap.fill(table['sample_label'], width=75, break_long_words=False, break_on_hyphens=False)
    ax.set_title(title, fontsize=10, parse_math=False).set_gid('sample-title')
    ax.grid(alpha=0.3)
    ax.legend(loc='upper right', fontsize=8)
    fig.tight_layout()
    with matplotlib.rc_context({'svg.fonttype': 'none'}):
        fig.savefig('plot.svg')
    renderer = shutil.which('gdk-pixbuf-thumbnailer')
    if renderer:
        subprocess.run([renderer, '-s', '910', 'plot.svg', 'plot.png'], check=True)
    else:
        fig.savefig('plot.png', dpi=130)
    plt.close(fig)


if __name__ == '__main__':
    main()
