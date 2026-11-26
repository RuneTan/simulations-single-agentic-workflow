"""Bind generation-stage boson pT to explicit MadGraph external momenta."""
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

from nsbi_agent.artifact_readers import read_file
from nsbi_agent.backend import backend_info
from nsbi_agent.model_store import inspect_local_model
from nsbi_agent.decay_chain import parse_decay_chain
from nsbi_agent.polarization import split_polarization
from nsbi_agent.ufo_catalog import declarations
from nsbi_agent.validation import number

BOSON_PT = 'boson_pt'
LEG = re.compile(r'[a-z][a-z0-9_+~-]*', re.I)


def cut_identity(cut):
    observable, particle = cut['observable'], cut.get('particle')
    if observable == BOSON_PT:
        if not isinstance(particle, str) or not LEG.fullmatch(particle):
            raise ValueError('boson_pt requires a plain MadGraph particle name in particle')
        return observable, particle.lower()
    if 'particle' in cut:
        raise ValueError('particle applies only to boson_pt')
    return observable, None


@lru_cache(maxsize=12)
def _particle_table(source):
    particles = {}
    for row in declarations(source, 'Particle', {'name', 'antiname', 'pdg_code', 'spin'}):
        particles[row['name'].lower()] = row['pdg_code'], row['spin']
        if row['antiname'] != row['name']:
            particles[row['antiname'].lower()] = -row['pdg_code'], row['spin']
    return particles


def selected_particles(model):
    registry = {'registry_name': 'official_registry.json'} if model['collection'] == 'official' else {}
    local = inspect_local_model(model['model_id'], model['version'], **registry)
    return _particle_table((Path(local['ufo_path']) / 'particles.py').read_text())


def _legs(words):
    names = [split_polarization(word)[0] for word in words]
    if not names or not all(LEG.fullmatch(name) for name in names):
        raise ValueError('boson_pt needs explicit supported MadGraph particle tokens')
    return names


def _topology(process):
    """Extract a production clause and direct decays, preserving leg identities."""
    if isinstance(process, dict):
        return _legs(process['final_state']), {}
    chain = parse_decay_chain(process.strip().removeprefix('generate '))
    if chain is None:
        raise ValueError('boson_pt needs a single production channel with explicit decay clauses')
    production = _legs(chain[0].final_state)
    decays = {}
    for decay in chain[1]:
        parent, = _legs(decay.initial_state)
        if parent in decays:
            raise ValueError('boson_pt cannot bind an ambiguous decay clause')
        decays[parent] = _legs(decay.final_state)
    if decays.keys() - set(production):
        raise ValueError('boson_pt currently supports direct production-boson decays')
    if any(production.count(parent) != 1 for parent in decays):
        raise ValueError('boson_pt needs each decay to bind to a unique production particle')
    return production, decays


def boson_pt_targets(cuts, process, particles):
    """Resolve each selected stable or direct two-body boson to unambiguous PDG legs."""
    relevant = [cut for cut in cuts if cut.get('observable') == BOSON_PT]
    if not relevant:
        return {}
    production, decays = _topology(process)
    external = [daughter for leg in production for daughter in decays.get(leg, [leg])]
    if any(name not in particles for name in external):
        raise ValueError('boson_pt needs explicit final-state particles, without multiparticle aliases')
    counts = Counter(particles[name][0] for name in external)
    targets = {}
    for cut in relevant:
        _, name = cut_identity(cut)
        if name not in particles or particles[name][1] <= 0 or particles[name][1] % 2 == 0:
            raise ValueError(f'boson_pt particle {name} must be a boson in the selected model')
        if production.count(name) != 1:
            raise ValueError(f'boson_pt particle {name} must appear exactly once in production')
        daughters = decays.get(name, [name])
        ids = tuple(sorted(particles[daughter][0] for daughter in daughters))
        if len(ids) not in {1, 2} or any(counts[pdg] != 1 for pdg in ids):
            repeated = ', '.join(f'{leg} ({counts[particles[leg][0]]} occurrences)'
                                 for leg in dict.fromkeys(daughters) if counts[particles[leg][0]] != 1)
            raise ValueError(f'boson_pt needs distinct, unique external legs for {name}; '
                             f'its daughters are {", ".join(daughters)}; repeated legs: {repeated or "none"}. '
                             'Keep explicitly requested decay channels. If another branch was assumed, '
                             'clarify its charge or flavour before choosing it.')
        lo, hi = cut.get('minimum'), cut.get('maximum')
        if (cut.get('unit') != 'GeV' or lo is None and hi is None
                or any(bound is not None and (not number(bound) or bound < 0) for bound in (lo, hi))
                or lo is not None and hi is not None and lo >= hi or name in targets):
            raise ValueError(f'boson_pt needs a unique validated range in GeV for {name}')
        targets[name] = ids, lo, hi
    return targets


def match_card_targets(targets, channels, cuts, particles):
    if not channels or len(set(map(str.strip, channels))) != len(channels):
        raise ValueError('boson_pt requires a single executed copy of each distinct production channel')
    for channel in channels:
        actual = boson_pt_targets(cuts, channel, particles)
        if actual != targets:
            raise ValueError('boson_pt legs in the native card differ from the confirmed process')


_DECLARATIONS = """      include 'maxamps.inc'
      integer idup(nexternal,maxproc,maxsproc)
      integer mothup(2,nexternal)
      integer icolup(2,nexternal,maxflow,maxsproc)
      integer i, first_leg, second_leg
      double precision px, py, threshold"""


def _pair_momenta(ids):
    left, right = ids
    return f"""      first_leg = 0
      second_leg = 0
      do i = nincoming+1, nexternal
         if (idup(i,1,1).eq.{left}) then
            if (first_leg.ne.0) stop 'Ambiguous first particle in pt cut'
            first_leg = i
         endif
         if (idup(i,1,1).eq.{right}) then
            if (second_leg.ne.0) stop 'Ambiguous second particle in pt cut'
            second_leg = i
         endif
      enddo
      if (first_leg.eq.0.or.second_leg.eq.0) then
         stop 'Missing external particle in pair pt cut'
      endif
      px = p(1,first_leg) + p(1,second_leg)
      py = p(2,first_leg) + p(2,second_leg)"""


def _single_momentum(pdg):
    return f"""      first_leg = 0
      do i = nincoming+1, nexternal
         if (idup(i,1,1).eq.{pdg}) then
            if (first_leg.ne.0) stop 'Ambiguous particle in pt cut'
            first_leg = i
         endif
      enddo
      if (first_leg.eq.0) stop 'Missing external particle in pt cut'
      px = p(1,first_leg)
      py = p(2,first_leg)"""


def _fortran(bound):
    return f'{bound:.16e}'.replace('e', 'd')


def render_boson_pt_hook(stock, targets):
    marker = '      dummy_cuts=.true.'
    if stock.count(marker) != 1:
        raise ValueError('MadGraph does not have the expected LO dummy_cuts hook')
    chosen = list(targets.values())
    if len(chosen) == 1 and len(chosen[0][0]) == 2 and chosen[0][2] is None:
        ids, lo, _ = chosen[0]
        # Keep the simple one-bound form verifiable independently of this code.
        code = (f'{_DECLARATIONS}\n      parameter (threshold = {_fortran(lo)})\n'
                "      include 'leshouche.inc'\n" + _pair_momenta(ids)
                + '\n      dummy_cuts = px**2 + py**2 .ge. threshold**2')
    else:
        lines = [_DECLARATIONS, "      include 'leshouche.inc'", marker]
        for ids, lo, hi in chosen:
            lines.append(_pair_momenta(ids) if len(ids) == 2 else _single_momentum(ids[0]))
            for bound, operator in ((lo, '.ge.'), (hi, '.le.')):
                if bound is not None:
                    lines.extend((f'      threshold = {_fortran(bound)}',
                                  '      dummy_cuts = dummy_cuts .and.',
                                  f'     . (px**2 + py**2 {operator} threshold**2)'))
        code = '\n'.join(lines)
    return stock.replace(marker, code)


def install_boson_pt_hook(request, cwd, model):
    simulation = request['simulation']
    cuts = simulation.get('generation', {}).get('cuts', [])
    particles = selected_particles(model)
    targets = boson_pt_targets(cuts, simulation['process'], particles)
    from nsbi_agent.card_checks import process_records
    proc = cwd / 'Cards' / 'proc_card_mg5.dat'
    _, channels, _, _ = process_records(read_file(str(proc))[0])
    match_card_targets(targets, channels, cuts, particles)
    backend = Path(backend_info()['path']) / 'Template/LO/SubProcesses/dummy_fct.f'
    stock = backend.read_text()
    hook = cwd / 'SubProcesses' / 'dummy_fct.f'
    current, digest = read_file(str(hook))
    rendered = render_boson_pt_hook(stock, targets)
    if current == stock:
        hook.write_text(rendered, encoding='utf-8')
        digest = read_file(str(hook))[1]
    elif current != rendered:
        raise ValueError('boson_pt requires the unmodified native dummy_cuts hook before installation')
    return hook, digest
