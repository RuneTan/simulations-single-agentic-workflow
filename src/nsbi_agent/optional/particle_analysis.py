"""Nominal-weight event accounting for user-defined HepMC observables."""
from bisect import bisect_right
from math import isfinite, sqrt
from pathlib import Path
from functools import lru_cache
import re
import sys
from particle import PDGID
import pyhepmc


@lru_cache(maxsize=1024)
def pdg_id(name):
    """Signed PDG identifier from the particle database's EvtGen name."""
    from particle import Particle, ParticleNotFound
    try:
        return int(Particle.from_evtgen_name(name).pdgid)
    except ValueError:
        try:
            return int(Particle.from_name(name).pdgid)
        except (ValueError, ParticleNotFound):
            from nsbi_agent.physics.boson_cuts import selected_particles
            native = selected_particles({'collection':'builtin','model_id':'sm','version':'2.9.27'})
            if name.lower() in native:
                return native[name.lower()][0]
            raise ValueError(f'Unknown EvtGen, PDG or native SM particle name: {name}') from None


def ancestors(particle):
    """Yield each ancestor once, stopping at HepMC status-4 incoming beams."""
    stack = list(particle.parents)
    seen = {particle.id}
    while stack:
        node = stack.pop()
        if node.id in seen or node.status == 4:
            continue
        seen.add(node.id)
        yield node
        stack.extend(node.parents)


@lru_cache(maxsize=4096)
def is_hadron(pid):
    return bool(PDGID(pid).is_hadron)


@lru_cache(maxsize=4096)
def has_open_heavy_flavour(pid, flavour):
    """Open charm/bottom via the PDG quark-content and spin-digit conventions."""
    if flavour not in (4, 5):
        raise ValueError("Open heavy flavour must be charm (4) or bottom (5)")
    code = PDGID(abs(pid))
    contains = code.has_charm if flavour == 4 else code.has_bottom
    return bool(code.is_hadron and contains and not
                (code.is_meson and abs(pid)//100 % 10 == abs(pid)//10 % 10 == flavour))


def is_prompt(particle):
    """Classify a particle as prompt when its ancestry contains no hadron."""
    return not any(is_hadron(parent.pid) for parent in ancestors(particle))


def _select_nominal_weight(event):
    """Select the unique nominal HepMC weight and report its scaling kind ('nominal', 'unnamed', or 'merging_prescaled')."""
    weights = event.weights
    if not len(weights):
        raise ValueError('Missing nominal HepMC weight')
    names = [name.strip().casefold() for name in event.run_info.weight_names] if event.run_info else []
    if len(weights) == 1 and names in ([], ['']):
        return float(weights[0]), 'unnamed'
    if len(names) != len(weights):
        raise ValueError('HepMC weight names and values differ in length')
    matches = [i for i, name in enumerate(names) if name in ('nominal', 'central', '0', 'weight')]
    if matches:
        if len(matches) != 1:
            raise ValueError('Cannot identify a unique nominal HepMC weight')
        return float(weights[matches[0]]), 'nominal'
    # MG5aMC_PY8_interface can also store a pre-scaled no-merging weight when raw Weight is absent.
    matches = [i for i, name in enumerate(names) if re.fullmatch(r'weight_merging=0(?:\.0+)?', name)]
    if len(matches) != 1:
        raise ValueError('Cannot identify a unique nominal HepMC weight')
    return float(weights[matches[0]]), 'merging_prescaled'


def nominal_weight(event):
    """Select the unique nominal HepMC weight using run metadata when multiple weights are present."""
    return _select_nominal_weight(event)[0]


def histogram(path: Path, case_id, edges, select, *, units="GeV", counters=()):
    """select(event) returns (value or None, mapping of cut-name to boolean)."""
    edges = list(map(float, edges))
    if len(edges) < 2 or not all(map(isfinite, edges)) or any(a >= b for a,b in zip(edges,edges[1:])):
        raise ValueError("Expected increasing finite bin edges")
    counts = [0] * (len(edges) + 1)
    weights = [0.] * len(counts)
    squares = [0.] * len(counts)
    cutflow = dict.fromkeys(counters, 0)
    total = 0
    total_w = total_w2 = 0.
    positive_w = negative_w = 0.
    weight_kind = None
    with pyhepmc.open(str(path)) as events:
        for event in events:
            w, kind = _select_nominal_weight(event)
            if weight_kind is None:
                weight_kind = kind
            elif weight_kind != kind:
                raise ValueError('Inconsistent HepMC nominal weight kind across events')
            if not isfinite(w):
                raise ValueError("Nonfinite nominal event weight")
            total += 1
            total_w += w
            total_w2 += w*w
            if w >= 0.:
                positive_w += w
            else:
                negative_w += w
            value, flags = select(event)
            if missing := cutflow.keys() - flags.keys():
                raise ValueError(f"Missing requested counters: {sorted(missing)}")
            for name in cutflow:
                cutflow[name] += int(bool(flags[name]))
            if value is None:
                continue
            if not isfinite(value):
                raise ValueError("Nonfinite observable")
            # Internal edges start new bins, and the final edge belongs to overflow.
            i = bisect_right(edges,value)
            counts[i] += 1
            weights[i] += w
            squares[i] += w*w
    return dict(case_id=case_id,edges=edges,units=units,total_events=total,selected_events=sum(counts),
                total_sumw=total_w,total_sumw2=total_w2,positive_sumw=positive_w,negative_sumw=negative_w,
                selected_sumw=sum(weights),selected_sumw2=sum(squares),
                counts=counts[1:-1],sumw=weights[1:-1],sumw2=squares[1:-1],cutflow=cutflow,
                underflow_count=counts[0],overflow_count=counts[-1],underflow=weights[0],overflow=weights[-1],
                underflow_sumw2=squares[0],overflow_sumw2=squares[-1],weight_kind=weight_kind)


class ParticleEvent:
    """GeV four-vectors and common truth objects in a single HepMC event."""

    def __init__(self, record):
        import pyhepmc
        self.record = record
        self.particles = list(record.particles)
        self.stable = [p for p in self.particles if p.status == 1]
        self.scale = {pyhepmc.Units.GEV: 1., pyhepmc.Units.MEV: .001}[record.momentum_unit]
        self._vectors = {}
        self._prompt = {}

    def vector(self, p):
        """Return a particle four-vector in GeV using the event momentum scale."""
        import fastjet
        if p.id not in self._vectors:
            v = p.momentum
            self._vectors[p.id] = fastjet.PseudoJet(*(q*self.scale for q in (v.px,v.py,v.pz,v.e)))
        return self._vectors[p.id]

    def ancestor_ids(self, p, signed_pid):
        return {a.id for a in self.ancestors(p) if a.pid == signed_pid}

    def prompt(self, p):
        if p.id not in self._prompt:
            self._prompt[p.id] = is_prompt(p)
        return self._prompt[p.id]

    ancestors = staticmethod(ancestors)

    def last_copies(self, pid, *, hard=False):
        """Find terminal copies of a signed PDG species, optionally requiring hard-process origin."""
        copies = [p for p in self.particles if p.pid == pid and all(c.pid != pid for c in p.children)]
        if not hard:
            return copies

        def from_hard_process(p):
            stack, seen = [p], set()
            while stack:
                node = stack.pop()
                if node.id in seen:
                    continue
                if node.status in (22, 23):
                    return True
                seen.add(node.id)
                stack.extend(parent for parent in node.parents if parent.pid == pid)
            return False

        return [p for p in copies if from_hard_process(p)]

    def last_open_hadrons(self, flavour, *, min_pt=0.0):
        return [p for p in self.particles if has_open_heavy_flavour(p.pid, flavour)
                and not any(has_open_heavy_flavour(c.pid, flavour) for c in p.children)
                and (min_pt <= 0.0 or self.vector(p).pt() > min_pt)]

    @staticmethod
    def _direct_higgs_photon(particle):
        """Return True when a photon originates directly from a neutral scalar Higgs decay (following photon copies)."""
        seen = {particle.id}
        stack = list(particle.parents)
        while stack:
            parent = stack.pop()
            if parent.id in seen:
                continue
            seen.add(parent.id)
            if parent.pid in (25, 35, 36):
                return True
            if parent.pid == 22:
                stack.extend(parent.parents)
        return False

    def _dressed_with_ids(self, radius=0.1):
        """Build dressed lepton four-vectors and track excluded bare lepton + dressing photon IDs."""
        leptons = [p for p in self.stable if abs(p.pid) in (11,13) and self.prompt(p)]
        momenta = [self.vector(p) for p in leptons]
        excluded_ids = {p.id for p in leptons}
        if leptons:
            for photon in self.stable:
                if photon.pid != 22 or not self.prompt(photon) or self._direct_higgs_photon(photon):
                    continue
                v = self.vector(photon)
                distances = [self.delta_r(v,self.vector(p)) for p in leptons]
                i = min(range(len(distances)),key=distances.__getitem__)
                if distances[i] < radius:
                    momenta[i] = momenta[i] + v
                    excluded_ids.add(photon.id)
        return list(zip(leptons,momenta)), frozenset(excluded_ids)

    def dressed(self, radius=0.1):
        """Build dressed lepton four-vectors using nearby prompt non-Higgs photons."""
        return self._dressed_with_ids(radius)[0]

    def dressed_ew_ids(self, radius=0.1):
        """Return IDs of prompt bare electrons/muons and their DeltaR < radius dressing photons."""
        return self._dressed_with_ids(radius)[1]

    def dressed_pairs(self, first_pid, second_pid, *, first_from=None, second_from=None,
                      common_from=None):
        """Rank pairs by scalar sum of dressed pT. Origin means any ancestor of that signed ID."""
        leptons = self.dressed()
        def eligible(pid, origin):
            return [(p,v) for p,v in leptons if p.pid == pid and
                    (origin is None or self.ancestor_ids(p,origin))]
        pairs = [(a,b) for a in eligible(first_pid,first_from)
                 for b in eligible(second_pid,second_from) if a[0].id != b[0].id
                 and (first_pid != second_pid or first_from != second_from or a[0].id < b[0].id)
                 and (common_from is None or self.ancestor_ids(a[0],common_from) &
                      self.ancestor_ids(b[0],common_from))]
        return sorted(pairs, key=lambda pair: (-(pair[0][1].pt()+pair[1][1].pt()),
                                                pair[0][0].id, pair[1][0].id))

    @staticmethod
    def delta_r(a,b):
        import math
        return math.hypot(a.eta()-b.eta(),math.remainder(a.phi()-b.phi(),2*math.pi))

    def jets(self, radius, *, ghosts=(), ghost_min_pt=5.0, min_pt=0., max_abs_y=None, exclude=(), exclude_prompt_ew=True):
        """Return eligible (four-vector, tagged barcodes) pairs in descending transverse momentum.

        By default (exclude_prompt_ew=True), follows ATLAS AntiKt4TruthDressedWZJets: excludes
        neutrinos, prompt bare electrons and muons, and their DeltaR < 0.1 dressing photons while
        retaining quark QED bremsstrahlung photons inside jets. Ghost-associated heavy-flavour
        hadrons require pT > ghost_min_pt (default 5.0 GeV).
        """
        import fastjet
        prompt_ew = self.dressed_ew_ids() if exclude_prompt_ew else frozenset()
        excluded = set(exclude) | prompt_ew
        inputs = []
        for p in self.stable:
            if p.id in excluded or abs(p.pid) in (12, 14, 16):
                continue
            if self.vector(p).pt() > 0:
                v = fastjet.PseudoJet(self.vector(p))
                v.set_user_index(0)
                inputs.append(v)
        min_ghost_pt = max(0.0, float(ghost_min_pt))
        for p in ghosts:
            source = self.vector(p)
            if source.pt() <= min_ghost_pt:
                continue
            v = source * (1.e-20 / source.pt())
            v.set_user_index(p.id)
            inputs.append(v)
        if not inputs:
            return []
        sequence = fastjet.ClusterSequence(inputs,fastjet.JetDefinition(fastjet.antikt_algorithm,radius))
        return [(fastjet.PseudoJet(j.px(),j.py(),j.pz(),j.e()),{v.user_index() for v in j.constituents() if v.user_index()})
                for j in fastjet.sorted_by_pt(sequence.inclusive_jets(min_pt))
                if max_abs_y is None or abs(j.rapidity()) < max_abs_y]


def render_selector(config_path, program):
    """Execute a plotting agent's selection and render a weighted differential spectrum."""
    import json
    import runpy
    from nsbi_agent.optional.analysis_template import read_init, read_init_strategy
    cfg = json.loads(Path(config_path).read_text())
    spec = cfg['spectrum']
    edges = spec['edges']
    code = runpy.run_path(str(program))
    label = code['OBSERVABLE']
    selection = code['SELECTION']
    if not all(isinstance(s,str) and s.strip() for s in (label,selection)):
        raise ValueError('Supply readable OBSERVABLE and SELECTION strings')
    table = histogram(cfg['event_file'],cfg['case_id'],edges,
                      lambda event:code['select'](ParticleEvent(event)),counters=spec['counters'],units=spec['units'])
    sigma = sum(x['cross_section_pb'] for x in read_init(cfg['hard_event_file']))
    try:
        strategy = read_init_strategy(cfg['hard_event_file'])
    except Exception:
        strategy = None
    has_negative = table.get('negative_sumw', 0.0) < 0.0
    weight_kind = table.get('weight_kind')
    if weight_kind == 'merging_prescaled':
        if table['total_events'] <= 0:
            raise ValueError('Undefined normalization for empty event sample')
        if not has_negative and table['total_sumw'] != 0:
            # Rescale positive pre-scaled merging weights to the LHE cross section in pb
            # (handles any HEPMCoutput:scaling without double-dividing by total_events).
            factor = sigma / table['total_sumw']
            norm_desc = 'hard cross section times bin sumw divided by all-event sumw (pre-scaled merging weight), in pb per bin'
        else:
            # Under IDWTUP = +-4 with HEPMCoutput:scaling = 1e9, Weight_MERGING=0 is already XWGTUP / total_events in pb.
            factor = 1.0
            norm_desc = 'pre-scaled merging weight sum per bin (already normalized by total_events), in pb per bin'
    elif (strategy is not None and abs(strategy) == 4) or (strategy is None and (has_negative or table['total_sumw'] == 0)):
        if table['total_events'] <= 0:
            raise ValueError('Undefined normalization for empty event sample')
        factor = 1.0 / table['total_events']
        norm_desc = 'per-event average nominal weight (bin sumw divided by total_events), in pb per bin'
    else:
        if table['total_sumw'] == 0:
            raise ValueError('Undefined normalization for zero total nominal weight')
        # Normalize with all events to retain the selection efficiency. Bin errors scale with the factor's magnitude.
        factor = sigma / table['total_sumw']
        norm_desc = 'hard cross section times bin sumw divided by all-event sumw, in pb per bin'
    table.update(observable=label,observable_unit=spec['units'],selection=selection,
                 cross_section_per_bin_pb=[factor * weight for weight in table['sumw']],
                 bin_uncertainty_pb=[abs(factor) * sqrt(square) for square in table['sumw2']],
                 normalization=norm_desc,
                 hard_cross_section_pb=sigma,bin_uncertainty='absolute normalization times sqrt(bin sumw2)')
    from nsbi_agent.physics.widths import analyze_forced_shower_decays
    forced_info = analyze_forced_shower_decays(cfg.get('shower_decays') or [])
    if forced_info is not None:
        table['forced_decays'] = True
        table['cross_section_kind'] = forced_info['cross_section_kind']
        table['forced_decay_parents'] = forced_info['forced_parent_pdgs']
        table['forced_decay_modes'] = forced_info['forced_decay_modes']
        table['conditional_decay_notice'] = forced_info['conditional_decay_notice']
        table['normalization'] += ' (conditional on forced Pythia decays, branching ratio not applied)'
    dest=Path(config_path).parent
    (dest/'analysis.json').write_text(json.dumps(table,indent=2,allow_nan=False)+'\n')

    plot = dest / 'plot.png'
    try:
        plot_particle_spectrum(table, cfg['sample_label'], plot)
    except (ImportError, OSError, ValueError, RuntimeError) as error:
        if plot.is_file():
            plot.unlink()
        print(f'Optional particle spectrum plot unavailable: {error}', file=sys.stderr)


def plot_particle_spectrum(table, sample_label, destination):
    """Render the nominal bin weights, uncertainties and the full observable label."""
    import textwrap
    import matplotlib
    matplotlib.use('Agg')
    from matplotlib import pyplot as plt

    edges = table['edges']
    values = table['cross_section_per_bin_pb']
    errors = table['bin_uncertainty_pb']
    unit = table['observable_unit']
    label = table['observable'].strip()
    if unit:
        marker = re.escape(unit)
        if not re.search(rf'\[{marker}\]|\({marker}\)|\bin\s+{marker}\b', label, re.IGNORECASE):
            label += f' [{unit}]'
    xlabel = textwrap.fill(label, width=78, break_on_hyphens=False)
    title = textwrap.fill(sample_label, width=80)
    height = 5 + 0.19 * (xlabel.count('\n') + title.count('\n'))
    fig, ax = plt.subplots(figsize=(8, height), layout='constrained')
    try:
        ax.stairs(values, edges, color='tab:blue')
        centers = [(left + right) * .5 for left, right in zip(edges, edges[1:])]
        ax.errorbar(centers, values, yerr=errors, fmt='none', color='tab:blue')
        ax.set_xlabel(xlabel, parse_math=False)
        ax.set_ylabel('Conditional cross section per bin (forced decays) [pb]' if table.get('forced_decays')
                      else 'Cross section per bin [pb]')
        ax.set_title(title, parse_math=False)
        ax.text(.98, .97, f"{table['selected_events']:,} / {table['total_events']:,} events",
                ha='right', va='top', transform=ax.transAxes)
        fig.savefig(destination, dpi=150, bbox_inches='tight', pad_inches=.12)
    finally:
        plt.close(fig)


if __name__ == '__main__':
    render_selector(*sys.argv[1:])
