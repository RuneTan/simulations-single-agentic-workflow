"""Tool 2: check SMEFTsim request parameters and resolve coefficient points."""
import math
import re
from pathlib import Path

from nsbi_agent.checkers.contracts import IntentRequest, Report, fingerprint, number
from nsbi_agent.models.catalog import (
    CatalogError, SM_BLOCKS, builtin_restriction_rows, coefficient_names, direct_decay_channels,
    electric_charges, lepton_numbers, load_catalog, particle_parameter_sources,
    reference_sm_inputs as catalog_sm_inputs, tree_vertices,
)
from nsbi_agent.models.selection import select_identity, simulation_model_query
from nsbi_agent.models.store import inspect_local_model
from nsbi_agent.physics.boson_cuts import (
    BOSON_PT, boson_pt_targets, cut_identity, native_aliases, selected_particles,
)
from nsbi_agent.physics.decay_chain import (
    DECAY_ORDER_ERROR, all_decays, external_legs, has_squared_decay_order, parse_decay_chain,
    process_aliases, process_channels,
)
from nsbi_agent.physics.orders import normalize_production_order
from nsbi_agent.physics.polarization import (
    MAX_ME_FRAME_LEG, normalize_particle, split_polarization, tagged_particles, valid_me_frame,
)

CONTRIBUTIONS = {'sm', 'interference', 'dim6_squared', 'propagator_interference'}
PREDICTIONS = {'sm_plus_linear', 'sm_plus_linear_and_dim6_squared'}
GENERATION = {'reverse_beams', 'cut_decays', 'nevents', 'seed', 'beam_energies_GeV', 'beam_types', 'pdf', 'cuts'}
PRODUCTION = {'qcd_order', 'qed_order', 'renormalization_scale_GeV', 'factorization_scale_GeV',
              'dynamical_scale_choice', 'maxjetflavor', 'bwcutoff', 'me_frame'}
NATIVE_JET_QUARKS = ('d', 'u', 's', 'c', 'b')
# The pinned LO pdg2pdf wrappers accept light quarks, top, gluon and photon.
# The bundled NNPDF2.3QED grids omit top, and the CTEQ6 tables omit top and photon.
HADRON_PDF_PDGS = frozenset({1, 2, 3, 4, 5, 6, 21, 22})
CTEQ6_PDGS = HADRON_PDF_PDGS - {6, 22}
NNPDF23_PDGS = HADRON_PDF_PDGS - {6}
BUILTIN_PDF_PDGS = {
    'cteq6_m': CTEQ6_PDGS, 'cteq6_l': CTEQ6_PDGS, 'cteq6l1': CTEQ6_PDGS,
    'nn23lo': NNPDF23_PDGS, 'nn23lo1': NNPDF23_PDGS, 'nn23nlo': NNPDF23_PDGS,
}
# Built-in MG5 2.9.27 PDFSUP IDs from madgraph/various/banner.py:get_pdf_id.
# MG5 ignores run_card.dat lhaid unless pdlabel == 'lhapdf'.
BUILTIN_PDF_SET_IDS = {
    'cteq6_m': 10000, 'cteq6_l': 10041, 'cteq6l1': 10042,
    'nn23lo': 246800, 'nn23lo1': 247000, 'nn23nlo': 244800,
}
PARTON_CUTS = {'dijet_mass': 'GeV', 'hard_parton_pt': 'GeV', 'abs_hard_parton_rapidity': 'dimensionless',
               'hard_parton_pair_delta_r': 'dimensionless',
               'hard_parton_lepton_delta_r': 'dimensionless'}
CUTS = {'dilepton_pt': 'GeV', 'bottom_pt': 'GeV', 'abs_bottom_rapidity': 'dimensionless',
        'photon_pt': 'GeV', 'abs_photon_eta': 'dimensionless', 'charged_lepton_pt': 'GeV', 'abs_charged_lepton_eta': 'dimensionless',
        'abs_charged_lepton_rapidity': 'dimensionless', 'dilepton_mass': 'GeV',
        'charged_lepton_pair_delta_r': 'dimensionless', BOSON_PT: 'GeV', **PARTON_CUTS}


def restriction_rows(catalog, restriction):
    if catalog['provenance'].get('collection') != 'official' or restriction in (None, 'full'):
        return builtin_restriction_rows(catalog, restriction)
    from nsbi_agent.physics.readers import parse_lha
    model = catalog['model']
    local = inspect_local_model(model['model_id'], model['version'], registry_name='official_registry.json')
    filename = f'restrict_{restriction}.dat'
    if filename not in local['files']:
        installed = sorted(
            f.removeprefix('restrict_').removesuffix('.dat')
            for f in local['files'] if f.startswith('restrict_') and f.endswith('.dat')
        )
        installed.append('full')
        raise CatalogError(
            'UNSUPPORTED_RESTRICTION',
            f"Unknown restriction {restriction!r} for {model['model_id']}; "
            f"choose one of: {', '.join(installed)}",
        )
    return parse_lha((Path(local['ufo_path']) / filename).read_text())


def reference_sm_inputs(catalog, restriction=None):
    values = catalog_sm_inputs(catalog, restriction)
    if catalog['provenance'].get('collection') == 'official' and restriction not in (None, 'full'):
        rows = restriction_rows(catalog, restriction)
        for name in values:
            row = catalog['parameters'][name]
            fixed = rows.get((row['block'], tuple(row['code'])))
            if fixed in (0, 1):
                values[name] = fixed
    return values


def flat_process_field_error(value):
    """Describe unsupported structure before a process can silently lose physics."""
    if isinstance(value, dict):
        extra = value.keys() - {'initial_state', 'final_state', 'multiparticles', 'kind'}
        if extra:
            return ('Unsupported flat process fields: ' + ', '.join(sorted(extra))
                    + '. Supply the full native MadGraph string for a decay chain or local orders. '
                      'A flat process object accepts initial_state, final_state, multiparticles and kind.')
    return None


def flat_process(value):
    """Return flat external legs, or None for syntax outside this checker's coverage."""
    if isinstance(value, str):
        if value.count('>') != 1 or any(c in value for c in ',/()[]=$@'):
            return None
        try:
            initial, final = ([normalize_particle(p) for p in part.split()] for part in value.split('>'))
        except ValueError:
            return None
        return {'initial_state': initial, 'final_state': final, 'multiparticles': {}}
    if isinstance(value, dict) and {'initial_state', 'final_state'} <= value.keys():
        if all(isinstance(value[k], list) and all(isinstance(n, str) for n in value[k])
               for k in ('initial_state', 'final_state')) and isinstance(value.get('multiparticles', {}), dict):
            aliases = value.get('multiparticles', {})
            if len({n.lower() for n in aliases}) != len(aliases):
                return None
            try:
                normalized = {k: [normalize_particle(n) for n in value[k]] for k in ('initial_state', 'final_state')}
            except ValueError:
                return None
            return {**value, **normalized,
                    'multiparticles': {n.lower(): [p.lower() if isinstance(p, str) else p for p in v]
                                      if isinstance(v, list) else v for n, v in aliases.items()}}
    return None


def check_initial_beams(report, value, process, generation, model):
    """Check ordered incoming particles against the selected LO beam distributions."""
    chain = parse_decay_chain(value, nested=True) if process is None else None
    if process is None and chain is None:
        return
    incoming = process['initial_state'] if process is not None else chain[0].initial_state
    beams = generation['beam_types']
    if len(incoming) == 1 and any(abs(beam) == 1 for beam in beams):
        report.check('process.beam_legs', False,
                     'two incoming MadGraph legs for a collision with a hadron beam; '
                     'use one incoming particle or alias per beam, keeping any explicit flavours',
                     {'initial_state': incoming, 'beam_types': beams}, 'BEAM_PDF_MISMATCH')
        return
    if len(incoming) != 2 or not any(abs(beam) in (1, 2, 3, 4) for beam in beams):
        return

    aliases = process['multiparticles'] if process is not None else {}
    pdf = generation.get('pdf')
    label = pdf.get('label') if isinstance(pdf, dict) else None
    label = label.strip().lower() if isinstance(label, str) else None
    try:
        particles = selected_particles(model)
    except (AttributeError, KeyError, OSError, RuntimeError, StopIteration, SyntaxError, ValueError) as error:
        report.unknown('process.beam_partons', error, 'Cannot resolve incoming particles in the selected UFO')
        return

    channels = [('', incoming)]
    if generation.get('reverse_beams') is True and incoming[0] != incoming[1]:
        channels.append(('reversed.', incoming[::-1]))
    for prefix, channel in channels:
        for index, (beam, token) in enumerate(zip(beams, channel), 1):
            mode = abs(beam)
            if mode not in (1, 2, 3, 4):
                continue  # Fixed-energy and custom beam modes leave this check undecided or inactive.
            leg = split_polarization(token)[0]
            names = aliases.get(leg, [leg])
            if not isinstance(names, list) or not names or any(name not in particles for name in names):
                continue  # Existing particle/alias checks cover unresolved or malformed definitions.
            allowed = BUILTIN_PDF_PDGS.get(label, HADRON_PDF_PDGS) if mode == 1 else {22}
            incompatible = {name: particles[name][0] for name in names if abs(particles[name][0]) not in allowed}
            distribution = f'hadron PDF ({label or "backend default"})' if mode == 1 else 'elastic photon flux'
            detail = f'initial {leg!r} for beam {index} (lpp={beam}, {distribution})'
            name = f'process.beam_partons.{prefix}{index}'
            if incompatible and set(incompatible) != set(names):
                report.unknown(name, f'{detail} includes unsupported members {incompatible}',
                               'Check which alias members contribute to the selected hard process')
            else:
                expected = (f'an incoming parton supported by the {distribution}; '
                            'keep the requested beam and choose a compatible process leg')
                actual = f'{detail} has incompatible particles and PDG IDs {incompatible}' if incompatible else detail
                report.check(name, not incompatible, expected, actual, 'BEAM_PDF_MISMATCH')


def check_direct_decays(report, value, process, model, known):
    """Reject only explicit one-to-two channels proven absent from the UFO."""
    chain = parse_decay_chain(value, nested=True)
    if chain:
        production, decays = chain
        candidates = [(decay.initial_state[0], decay.final_state) for decay in all_decays(decays)]
        if len(production.initial_state) == 1:
            candidates.insert(0, (production.initial_state[0], production.final_state))
    elif process and len(process['initial_state']) == 1:
        candidates = [(process['initial_state'][0], process['final_state'])]
    else:
        return
    explicit = []
    for parent, daughters in candidates:
        parent = split_polarization(parent)[0]
        daughters = tuple(sorted(split_polarization(leg)[0] for leg in daughters))
        if len(daughters) == 2 and {parent, *daughters} <= known:
            explicit.append((parent, daughters))
    if not explicit:
        return

    try:
        registry = 'official_registry.json' if model['collection'] == 'official' else 'registry.json'
        local = inspect_local_model(model['model_id'], model['version'], registry_name=registry)
        root = Path(local['ufo_path'])
        if 'CT_vertices.py' in local['files']:
            report.unknown('process.decay_vertices', model['model_id'], 'Loop vertices need generator validation')
            return
        channels = direct_decay_channels((root / 'particles.py').read_text(), (root / 'vertices.py').read_text())
    except (AttributeError, KeyError, OSError, StopIteration, SyntaxError, ValueError) as error:
        report.unknown('process.decay_vertices', error, 'Cannot establish the direct decay from the UFO')
        return

    for index, (parent, daughters) in enumerate(explicit, 1):
        clause = parent + ' > ' + ' '.join(daughters)
        options = channels.get(parent, ())
        found = daughters in options
        detail = clause
        if not found:
            detail += f' has no matching three-point vertex in {model["model_id"]}'
            nearby = sorted(pair for pair in options if set(pair).intersection(daughters))[:4]
            if nearby:
                detail += '. UFO channels sharing a daughter include ' + ', '.join(
                    parent + ' > ' + ' '.join(pair) for pair in nearby)
        report.check(f'process.decay_vertices.{index}', found,
                     'explicit daughters at a tree-level vertex in the selected UFO', detail, 'DECAY_VERTEX_MISSING')


def _external_charge(legs, aliases, numbers):
    totals = []
    for side in legs:
        total = 0
        for token in side:
            name = split_polarization(token)[0]
            possibilities = {numbers.get(member) for member in aliases.get(name, [name])}
            if len(possibilities) != 1 or None in possibilities:
                return None
            total += possibilities.pop()
        totals.append(total)
    return totals


def check_lepton_number(report, legs, aliases, model):
    """Veto an imbalance only for a quantum number conserved by every selected tree vertex."""
    # Parse UFO particle charges and vertices statically via AST so untrusted or Python-2
    # model files are never imported or executed during validation.
    if not legs:
        return
    try:
        registry = 'official_registry.json' if model['collection'] == 'official' else 'registry.json'
        local = inspect_local_model(model['model_id'], model['version'], registry_name=registry)
        if 'CT_vertices.py' in local['files']:
            return
        root = Path(local['ufo_path'])
        source = (root / 'particles.py').read_text()
        charges_q = electric_charges(source)
        totals_q = _external_charge(legs, aliases, charges_q)
        if totals_q is not None and totals_q[0] != totals_q[1]:
            report.check('process.electric_charge', False, str(totals_q[0]), str(totals_q[1]),
                         'EXTERNAL_CHARGE_MISMATCH')
        numbers = lepton_numbers(source)
        particles = selected_particles(model)
        charges = {'lepton_number': numbers}
        for family, ids in (('electron', (11,12)), ('muon', (13,14)), ('tau', (15,16))):
            charges[family + '_lepton_number'] = {
                name: value if abs(particles[name][0]) in ids else 0 for name, value in numbers.items()}
        vertices = None
        for key, assigned in charges.items():
            totals = _external_charge(legs, aliases, assigned)
            if totals is None or totals[0] == totals[1]:
                continue
            if vertices is None:
                _, vertices = tree_vertices(source, (root / 'vertices.py').read_text())
            if not vertices or any(sum(assigned[leg] for leg in vertex) for vertex in vertices):
                continue
            description = key.replace('_', ' ')
            report.check('process.' + key, False,
                         f'outgoing {description} {totals[0]} conserved by every tree vertex; '
                         'check each named lepton flavour and antiparticle against the requested channel',
                         {'outgoing': totals[1], 'final_state': legs[1]},
                         'LEPTON_NUMBER_MISMATCH' if key == 'lepton_number' else 'LEPTON_FLAVOUR_MISMATCH')
    except (AttributeError, KeyError, OSError, RuntimeError, StopIteration, SyntaxError, TypeError, ValueError):
        return  # An incomplete proof is not a physics veto.


def check_parton_flavour_coverage(report, cuts, process, max_flavour):
    """Keep outgoing quarks outside the native jet category visible in the cut intent."""
    if process is None or type(max_flavour) is not int or not 0 <= max_flavour <= len(NATIVE_JET_QUARKS):
        return
    aliases = process['multiparticles']
    final_names = [split_polarization(leg)[0] for leg in process['final_state']]
    final_flavours = {member.removesuffix('~') for leg in final_names
                     for member in aliases.get(leg, [leg]) if isinstance(member, str)}
    excluded = sorted(final_flavours.intersection((*NATIVE_JET_QUARKS[max_flavour:], 't')))
    if not excluded:
        return
    for i, cut in enumerate(cuts):
        if not isinstance(cut, dict):
            continue
        obs = cut.get('observable')
        if not isinstance(obs, str) or obs not in PARTON_CUTS:
            continue
        scope = cut.get('parton_scope')
        if scope == 'native_jets':
            continue
        expected = ('native jet cuts cannot cover the listed outgoing flavours. Use a cut implementation that covers them'
                    if scope == 'all_hard_partons' else
                    'state parton_scope explicitly; use native_jets only if the cut should exclude the listed flavours')
        report.check(f'cuts.{i}.parton_flavour_coverage', False, expected,
                     {'maxjetflavor': max_flavour, 'outside_native_jets': excluded}, 'CUT_SCOPE_CONFLICT')


def check_single_leg_frame(report, token, aliases, model, sm):
    """Check whether a single selected leg can define a matrix-element rest frame."""
    leg = split_polarization(token)[0]
    members = aliases.get(leg, [leg])
    particles = selected_particles(model)
    registry = 'official_registry.json' if model['collection'] == 'official' else 'registry.json'
    root = Path(inspect_local_model(model['model_id'], model['version'], registry_name=registry)['ufo_path'])
    sources = particle_parameter_sources((root / 'parameters.py').read_text(), (root / 'particles.py').read_text())
    massless = set()
    for member in members:
        if member not in particles:
            massless.add(None)
            continue
        pdg = abs(particles[member][0])
        if pdg == 24 and model['collection'] == 'builtin':
            # In the checked SM electroweak domain MW² >= MZ²/2 > 0.
            massless.add(False)
            continue
        source = sources.get(('MASS', (pdg,)))
        mass = sm.get(source) if isinstance(source, str) else source
        massless.add(None if mass is None else mass == 0)
    # A single leg needs positive mass to define a rest frame.
    name = 'production.me_frame.rest_mass'
    if len(massless) != 1 or None in massless:
        report.unknown(name, leg, 'Verify a positive invariant mass for every selected frame leg')
    else:
        report.check(name, massless == {False}, 'single external leg with a rest frame', leg)


def validate_shower_options(decays, seed):
    """Validate supported shower physics, decay, and seed settings before native preparation."""
    from nsbi_agent.workflow.shower import validate_options
    validate_options(decays, seed)


def _check_channel(report, supplied_process, sim, known, model, aliases, explicit_aliases=frozenset()):
    data = {'channel': supplied_process}
    process = flat_process(supplied_process)
    if isinstance(supplied_process, str) and process:
        used = set(process['initial_state'] + process['final_state'])
        process['multiparticles'] = {name: aliases[name] for name in used & aliases.keys()}
    tagged_aliases = ({name.lower() for name in supplied_process.get('multiparticles', {})}
                      if isinstance(supplied_process, dict) else set(explicit_aliases))
    for token in dict.fromkeys(tagged_particles(supplied_process)):
        try:
            base, _ = split_polarization(token)
        except ValueError as error:
            report.check('process.polarization', False, 'native helicity notation, such as z{0} or w+{T}', error)
            continue
        if process is None:
            report.check('process.particle.' + base, base in known or base in tagged_aliases,
                         'tagged particle in selected UFO or explicit alias', token, 'UNKNOWN_PARTICLE')
    legs = external_legs(process if process is not None else supplied_process)
    chain = parse_decay_chain(supplied_process, nested=True) if process is None else None
    if process is None:
        if chain and chain[1] and any(has_squared_decay_order(clause.selectors) for clause in (chain[0], *all_decays(chain[1]))):
            report.check('process.decay_orders', False, DECAY_ORDER_ERROR, supplied_process)
        beams = sim.get('generation', {}).get('beam_types') or []
        if chain and legs and len(legs[0]) == 2 and sim.get('stage', 'parton') in ('parton', 'particle'):
            head, decays = chain
            decays = all_decays(decays)
            clauses = (head, *decays)
            incoming = set(legs[0])
            particles = {split_polarization(p)[0] for p in (*head.final_state, *legs[1])}
            used_tokens = (
                particles
                | incoming
                | {split_polarization(p)[0] for clause in clauses for p in (*clause.initial_state, *clause.final_state)}
                | {tok for clause in clauses for tok in clause.qualifiers.split() if tok not in {'/', '$', '$$'}}
            )
            proton_beams = len(beams) == 2 and all(b in (-1, 1) for b in beams)
            allowed_in = known | ({'p'} if proton_beams else set()) | set(explicit_aliases)
            allowed_out = known | {'j', 'vl', 'vl~'} | set(explicit_aliases)
            if (incoming <= allowed_in and particles <= allowed_out
                    and all(len(d.final_state) == 2 for d in decays)
                    and all(k.removesuffix('^2') in {'QED', 'QCD', 'NP', 'NPprop', 'SMHLOOP'}
                            for clause in clauses for k in clause.selectors)):
                data['external_process'] = {'initial_state': list(legs[0]), 'final_state': list(legs[1]),
                                            'multiparticles': {n: aliases[n] for n in used_tokens & aliases.keys()}}
        if 'external_process' not in data:
            report.unknown('process.syntax', supplied_process, 'Review unresolved process syntax or particle bindings')
    else:
        report.fields(process, {'initial_state', 'final_state', 'multiparticles', 'kind'}, 'process')
        initial, final = process['initial_state'], process['final_state']
        report.check('process.legs', 1 <= len(initial) <= 2 and bool(final), '1–2 incoming and nonempty outgoing', process)
        aliases = process['multiparticles']
        for alias, members in aliases.items():
            report.check('process.alias.' + alias, alias not in known and isinstance(members, list)
                         and bool(members) and all(isinstance(n, str) and n in known for n in members),
                         'nonempty known UFO particles; no shadowing', members)
        for leg in initial + final:
            token, _ = split_polarization(leg)
            if token in {'p', 'j', 'l+', 'l-', 'vl', 'vl~'} and token not in aliases:
                report.unknown('process.alias.' + token, 'definition missing; not inferred from tutorial')
            else:
                report.check('process.particle.' + token, token in known or token in aliases,
                             'particle in selected UFO or explicit alias', token, 'UNKNOWN_PARTICLE')
        kind = process.get('kind')
        if isinstance(kind, str) and kind in {'decay', 'collision', 'hadron_collision', 'lepton_collision'}:
            report.check('process.kind', len(initial) == (1 if kind == 'decay' else 2), 'kind consistent with incoming legs', kind)
        elif kind is not None:
            report.unknown('process.kind', kind)
        data['process'] = process
    if sim.get('stage') != 'nlo' and not report.errors:
        check_direct_decays(report, supplied_process, process, model, known)
        check_lepton_number(report, legs, (process or {}).get('multiparticles', {}), model)
    return data


_MG5_DEFAULT_MULTIPARTICLES = {
    'p': ['g', 'u', 'c', 'd', 's', 'u~', 'c~', 'd~', 's~'],
    'j': ['g', 'u', 'c', 'd', 's', 'u~', 'c~', 'd~', 's~'],
    'l+': ['e+', 'mu+'],
    'l-': ['e-', 'mu-'],
    'vl': ['ve', 'vm', 'vt'],
    'vl~': ['ve~', 'vm~', 'vt~'],
}


def dilepton_pt_slot_check(final_names, aliases):
    """Verify native MG5 ptllmin/ptllmax binds cleanly to one SFOS e/mu pair across every subprocess."""
    neutrinos = {'ve', 've~', 'vm', 'vm~', 'vt', 'vt~'}
    charged = {'e-', 'e+', 'mu-', 'mu+', 'ta-', 'ta+'}
    merged_aliases = {k: list(v) for k, v in _MG5_DEFAULT_MULTIPARTICLES.items()}
    try:
        from nsbi_agent.physics.boson_cuts import native_aliases
        merged_aliases.update(native_aliases())
    except OSError:
        pass
    for key, members in (aliases or {}).items():
        merged_aliases[str(key).lower()] = [str(m).lower() for m in members]

    def expand(name, seen=()):
        key = str(name).lower()
        if key in merged_aliases and key not in seen:
            out = set()
            for member in merged_aliases[key]:
                out.update(expand(member, (*seen, key)))
            return out
        return {key}

    slots = [expand(split_polarization(leg)[0]) for leg in final_names]
    if not slots:
        return False, {'slots': []}
    has_nu = any(bool(slot & neutrinos) for slot in slots)
    mixed = any(bool(slot & charged) and bool(slot - charged) for slot in slots)
    charged_slots = [slot for slot in slots if slot <= charged]
    exact_single = all(len(slot) == 1 for slot in charged_slots)
    singles = [next(iter(slot)) for slot in charged_slots if len(slot) == 1]
    sfos_pairs = singles.count('e-') * singles.count('e+') + singles.count('mu-') * singles.count('mu+')
    ok = (not has_nu and not mixed and exact_single
          and len(charged_slots) == 2 and sfos_pairs == 1)
    return ok, {
        'slots': [sorted(slot) for slot in slots],
        'sfos_pairs': sfos_pairs,
        'has_neutrinos': has_nu,
        'mixed_lepton_slots': mixed,
    }


def validate_spec(request: IntentRequest):
    """Validate the physics request and resolve its model and parameter points for card preparation."""
    report = Report('validate_spec')
    original = request.original()
    data = {'tool_number': 2, 'original_request': original, 'intent_sha256': fingerprint(original),
            'scope': 'SMEFTsim parameter domains, coefficient points and request consistency.'}
    report.fields(original, {'simulation', 'production', 'analysis'}, 'request')
    sim = request.simulation
    report.fields(sim, {'model', 'process', 'eft', 'sm_inputs', 'generation', 'reweighting', 'stage', 'shower'}, 'simulation')
    stage = sim.get('stage', 'parton')
    report.check('simulation.stage', stage in ('parton', 'particle'), 'parton or particle', stage)
    if 'shower' in sim:
        from nsbi_agent.workflow.shower import DEFAULT_SEED
        shower = sim['shower']
        if report.check('shower.object', isinstance(shower, dict), 'shower settings object', shower):
            report.check('shower.stage', not shower or stage == 'particle', 'particle stage for shower settings', stage)
            report.check('shower.fields', not shower.keys() - {'decays', 'seed', 'dipole_recoil'}, 'decays, seed and dipole_recoil', list(shower))
            if 'dipole_recoil' in shower:
                report.check('shower.dipole_recoil', type(shower['dipole_recoil']) is bool, 'boolean', shower['dipole_recoil'])
            try:
                validate_shower_options(shower.get('decays', []), shower.get('seed', DEFAULT_SEED))
            except ValueError as error:
                report.check('shower.options', False, 'valid Pythia seed and single-line decay commands', error)
    for name in ('model', 'eft', 'sm_inputs', 'generation'):
        if not report.check(name + '.object', isinstance(sim.get(name, {}), dict), 'JSON object', sim.get(name, {}), 'INVALID_INPUT'):
            return report.result(data)
    if not report.check('process.present', 'process' in sim, 'process supplied', sim.get('process'), 'INVALID_INPUT'):
        return report.result(data)
    supplied_process = sim['process']
    try:
        defined_aliases = process_aliases(supplied_process)
    except ValueError as error:
        report.check('process.define', False, 'valid define <alias> = <members> lines', error, 'INVALID_INPUT')
        return report.result(data)
    channels = process_channels(supplied_process)
    if not report.check('process.shape', isinstance(supplied_process, dict) or bool(channels) and all(
            isinstance(ch, str) and ch.strip() and len(ch.strip().splitlines()) == 1 for ch in channels),
                        'nonempty MadGraph channels or structured process object',
                        supplied_process, 'INVALID_INPUT'):
        return report.result(data)
    if error := flat_process_field_error(supplied_process):
        report.check('process.fields', False, 'supported structured fields or native process string', error, 'INVALID_INPUT')
        return report.result(data)
    if isinstance(supplied_process, dict):
        particle_lists = {field: supplied_process.get(field) for field in ('initial_state', 'final_state')}
        aliases = supplied_process.get('multiparticles', {})
        if report.check('process.multiparticles', isinstance(aliases, dict),
                        'JSON object mapping MadGraph aliases to particle lists', aliases, 'INVALID_INPUT'):
            for alias, members in aliases.items():
                report.check('process.alias_name', isinstance(alias, str) and bool(alias.strip()),
                             'nonempty string MadGraph alias', alias, 'INVALID_INPUT')
                particle_lists[f'multiparticles.{alias}'] = members
        for field, particles in particle_lists.items():
            valid = isinstance(particles, list) and bool(particles) and all(
                isinstance(particle, str) and particle.strip() for particle in particles)
            report.check(f'process.{field}', valid,
                         'nonempty list of string MadGraph particle names or aliases, such as "p", "z", or "h"; '
                         'integer PDG IDs belong in analysis.pair_pdg_ids',
                         particles, 'INVALID_INPUT')
        if report.errors:
            return report.result(data)
    model = sim.get('model', {})
    report.fields(model, {'family', 'collection', 'model_id', 'version', 'basis', 'flavour_scheme',
                          'ew_input_scheme', 'restriction'}, 'model')
    if model.get('family', 'SMEFTsim') != 'SMEFTsim' and model.get('model_id') != 'sm':
        report.unknown('model.family', model.get('family'), 'installed SMEFTsim catalog required')
        return report.result(data)
    try:
        query = simulation_model_query(model)
        identity = select_identity(query)
        catalog, digest = load_catalog(identity['model_id'], identity['version'], query.collection)
    except (CatalogError, ValueError) as error:
        code = getattr(error, 'code', 'INVALID_MODEL_INPUT')
        if code in {'UNSUPPORTED_MODEL', 'UNSUPPORTED_MODEL_VERSION', 'UNSUPPORTED_COLLECTION'}:
            report.unknown('model.catalog', str(error))
        else:
            report.check('model.catalog', False, 'consistent installed identity', str(error), code)
        return report.result(data)
    report.check('model.catalog', True, 'verified source catalog', digest)
    data.update(model={**identity, 'collection': query.collection}, catalog_sha256=digest,
                model_default_policy='request-defaults@2: omitted identity/source uses the isolated tutorial U35/Mw snapshot')
    known = {n.lower() for n in catalog['particle_names']}
    try:
        sm_defaults = reference_sm_inputs(catalog, model.get('restriction'))
        sm = sm_defaults.copy()
    except CatalogError as error:
        report.check('model.restriction', False, 'installed restriction', error)
        return report.result(data)
    if not isinstance(supplied_process, dict):
        for alias, members in defined_aliases.items():
            report.check('process.alias.' + alias, alias not in known and bool(members)
                         and all(m in known for m in members),
                         'nonempty known UFO particles; no shadowing', members)
    aliases = ({**native_aliases(sm.get('MB') == 0), **defined_aliases}
               if any(isinstance(ch, str) for ch in channels) else {})
    bindings = [_check_channel(report, ch, sim, known, data['model'], aliases, defined_aliases.keys())
                for ch in channels]
    if len(bindings) == 1:
        data.update({k: v for k, v in bindings[0].items() if k != 'channel'})
    else:
        data['channels'] = bindings
    for name, value in sim.get('sm_inputs', {}).items():
        row = catalog['parameters'].get(name, {})
        is_auto_decay = (row.get('block') == 'DECAY' and isinstance(value, str) and value.strip().lower() == 'auto')
        valid = row.get('block') in SM_BLOCKS and (is_auto_decay or number(value))
        if valid and not is_auto_decay:
            valid = value >= 0 if row['block'] in {'MASS', 'YUKAWA', 'DECAY'} or name == 'aS' else value > 0 if name in {'MW', 'Gf', 'aEW', 'MZ'} else True
        if report.check('sm_inputs.' + name, valid, 'independent SM input with finite physical domain (or "Auto" for DECAY widths)', value):
            sm[name] = 'Auto' if is_auto_decay else value
    if query.collection == 'builtin':
        valid = sm['aEWM1'] > 0 and sm['MZ'] > 0 and sm['Gf'] > 0 and 4 * math.pi <= math.sqrt(2) * sm['Gf'] * sm['MZ']**2 * sm['aEWM1']
    elif catalog['model'].get('ew_input_scheme') == 'MwScheme':
        valid = 0 < sm['MW'] < sm['MZ'] and sm['Gf'] > 0
    else:
        valid = (sm['aEW'] > 0 and sm['MZ'] > 0 and sm['Gf'] > 0 and
                 math.sqrt(sm['aEW']) / sm['MZ'] <= math.sqrt((math.sqrt(2) / (4 * math.pi)) * sm['Gf']))
    report.check('sm_inputs.ew_real_domain', valid, 'real tree-level EW input domain',
                 {n: sm[n] for n in ('MZ', 'Gf', 'MW','aEW','aEWM1') if n in sm})
    eft = sim.get('eft', {})
    report.fields(eft, {'cutoff_GeV', 'coefficients', 'contribution', 'prediction', 'propagator_corrections',
                       'coefficient_policy', 'width_policy', 'sm_higgs_loop_vertices', 'varying_coefficients'}, 'eft')
    for name in {'contribution', 'prediction', 'propagator_corrections', 'width_policy', 'coefficient_policy', 'sm_higgs_loop_vertices'} & eft.keys():
        report.check('eft.' + name + '.nonnull', eft[name] is not None, 'omit an optional field instead of null', eft[name])
    cutoff = eft.get('cutoff_GeV', catalog['parameters'].get('LambdaSMEFT', {}).get('ufo_default'))
    if query.collection == 'builtin':
        report.check('eft.native_sm', cutoff is None and eft.get('contribution', 'sm') == 'sm'
                     and not eft.get('prediction') and not sim.get('reweighting'), 'pure SM', eft)
    else:
        report.check('eft.cutoff_GeV', number(cutoff) and cutoff > 0, 'positive finite EFT scale [GeV]', cutoff)
    if 'coefficient_policy' in eft and eft['coefficient_policy'] != 'zero_then_set':
        report.unknown('eft.coefficient_policy', eft['coefficient_policy'])
    if 'width_policy' in eft and eft['width_policy'] not in ('fixed_ufo_defaults', 'explicit_overrides', 'auto'):
        report.unknown('eft.width_policy', eft['width_policy'])
    if 'sm_higgs_loop_vertices' in eft and eft['sm_higgs_loop_vertices'] != 'excluded':
        report.unknown('eft.sm_higgs_loop_vertices', eft['sm_higgs_loop_vertices'])
    if eft.get('width_policy') == 'fixed_ufo_defaults':
        for name, value in sm.items():
            row = catalog['parameters'][name]
            if row['block'] == 'DECAY':
                default_width = sm_defaults[name]
                report.check('width_policy.' + name, value == default_width, 'fixed width of the imported model', value)
    names = coefficient_names(catalog)

    def point(label, obj):
        coefficients = obj.get('coefficients', {})
        values = dict.fromkeys(names, 0.0)
        if not report.check(label + '.coefficients', isinstance(coefficients, dict), 'object of exact UFO names', coefficients):
            return {'coefficients': values, 'contribution': None, 'prediction': None}
        for name, value in coefficients.items():
            if report.check(label + '.' + name, name in values and number(value), 'known Wilson coefficient; finite dimensionless value', value):
                values[name] = value
        contribution, prediction = obj.get('contribution'), obj.get('prediction')
        if contribution is not None and prediction is not None:
            report.check(label + '.selection', False, 'choose contribution or prediction', obj)
        if contribution is None and prediction is None:
            if any(values.values()):
                report.unknown(label + '.contribution', 'nonzero point needs a contribution/prediction definition')
            else:
                contribution = 'sm'
        if contribution is not None:
            if isinstance(contribution, str) and contribution in CONTRIBUTIONS:
                report.check(label + '.contribution', contribution != 'sm' or not any(values.values()),
                             'SM means zero Wilson coefficients', contribution)
                if contribution in ('sm', 'interference', 'dim6_squared') and obj.get('propagator_corrections') == 'linearized':
                    report.check(
                        label + '.propagator_corrections',
                        False,
                        'excluded (linearized propagator corrections conflict with NPprop=0; run contribution="propagator_interference" separately)',
                        obj.get('propagator_corrections'),
                    )
                if contribution == 'propagator_interference' and obj.get('propagator_corrections') == 'excluded':
                    report.check(
                        label + '.propagator_corrections',
                        False,
                        'linearized (or omitted; contribution="propagator_interference" requires linearized propagator corrections)',
                        obj.get('propagator_corrections'),
                    )
            else:
                report.unknown(label + '.contribution', contribution)
        if prediction is not None and (not isinstance(prediction, str) or prediction not in PREDICTIONS):
            report.unknown(label + '.prediction', prediction)
        if isinstance(prediction, str) and prediction in PREDICTIONS and obj.get('propagator_corrections') not in ('excluded', 'linearized'):
            report.unknown(label + '.propagator_corrections', obj.get('propagator_corrections'))
        return {'coefficients': values, 'contribution': contribution, 'prediction': prediction}

    baseline = point('eft', eft)
    varying = eft.get('varying_coefficients', [])
    report.check('eft.varying_coefficients', isinstance(varying, list) and all(isinstance(n, str) and n in names for n in varying), 'exact Wilson names', varying)
    weights = sim.get('reweighting', [])
    resolved_weights, ids = [], []
    if report.check('reweighting.list', isinstance(weights, list), 'list', weights):
        for i, item in enumerate(weights):
            if not report.check(f'reweighting.{i}', isinstance(item, dict), 'point object', item):
                continue
            report.fields(item, {'weight_id', 'coefficients', 'contribution'}, f'reweighting.{i}')
            weight_id = item.get('weight_id')
            if report.check(f'reweighting.{i}.id', isinstance(weight_id, str) and bool(weight_id) and weight_id not in ids, 'unique nonempty ID', weight_id):
                ids.append(weight_id)
            resolved_weights.append({'weight_id': weight_id, **point(f'reweighting.{i}', item)})
    generation = sim.get('generation', {})
    report.fields(generation, GENERATION, 'generation')
    if 'reverse_beams' in generation:
        report.check('generation.reverse_beams', type(generation['reverse_beams']) is bool,
                     'boolean', generation['reverse_beams'])
    if 'cut_decays' in generation:
        report.check('generation.cut_decays', type(generation['cut_decays']) is bool,
                     'boolean', generation['cut_decays'])
    for name in ('nevents', 'seed'):
        if name in generation:
            report.check('generation.' + name, type(generation[name]) is int and generation[name] > 0, 'positive integer', generation[name])
    for name in ('beam_energies_GeV', 'beam_types'):
        value = generation.get(name)
        if value is not None:
            valid = isinstance(value, list) and len(value) == 2
            if valid:
                valid = all(number(v) and v > 0 for v in value) if name == 'beam_energies_GeV' else all(type(v) is int for v in value)
            report.check('generation.' + name, valid, 'two positive energies [GeV] or two integer lpp types', value)
            if name == 'beam_types' and valid:
                for binding in bindings:
                    check_initial_beams(report, binding['channel'], binding.get('process'), generation, data['model'])
    if 'pdf' in generation and generation['pdf'] is not None:
        pdf = generation['pdf']
        if report.check('generation.pdf', isinstance(pdf, dict), 'PDF object', pdf):
            report.fields(pdf, {'label', 'set_id'}, 'generation.pdf')
            label = pdf.get('label')
            label_ok = report.check('generation.pdf.label', isinstance(label, str) and bool(label.strip()), 'nonempty PDF label string', label)
            set_id = pdf.get('set_id')
            if label_ok and label != 'lhapdf' and label not in BUILTIN_PDF_PDGS:
                report.unknown('generation.pdf.label_coverage', label, 'PDF label not verified against the current LO backend')
            if label_ok and label in BUILTIN_PDF_SET_IDS:
                expected_id = BUILTIN_PDF_SET_IDS[label]
                valid_id = set_id is None or (type(set_id) is int and set_id == expected_id)
                report.check(
                    'generation.pdf.set_id',
                    valid_id,
                    f"{expected_id} (or omitted/null for built-in {label}; use label='lhapdf' for an external LHAPDF set)",
                    set_id,
                )
            elif label_ok and label == 'lhapdf':
                report.check('generation.pdf.set_id', type(set_id) is int and set_id > 0, 'positive integer LHAPDF set ID', set_id)
            else:
                report.check('generation.pdf.set_id', type(set_id) is int and set_id >= 0, 'nonnegative integer', set_id)
    if 'cuts' in generation:
        cuts, seen = generation['cuts'], set()
        if report.check('generation.cuts', isinstance(cuts, list), 'list', cuts):
            for i, cut in enumerate(cuts):
                if not report.check(f'cuts.{i}', isinstance(cut, dict), 'cut object', cut):
                    continue
                report.fields(cut, {'observable', 'minimum', 'maximum', 'unit', 'parton_scope', 'particle'}, f'cuts.{i}')
                obs = cut.get('observable')
                if not isinstance(obs, str) or obs not in CUTS:
                    report.unknown(f'cuts.{i}.observable', obs)
                    continue
                try:
                    cut_key = cut_identity(cut)
                except ValueError as error:
                    report.check(f'cuts.{i}.particle', False, 'valid selector for the observable', error)
                    continue
                if 'parton_scope' in cut:
                    scope = cut['parton_scope']
                    report.check(f'cuts.{i}.parton_scope',
                                 obs in PARTON_CUTS and scope in ('native_jets', 'all_hard_partons'),
                                 'native_jets or all_hard_partons, for hard-parton cuts only', scope)
                lo, hi = cut.get('minimum'), cut.get('maximum')
                valid = (lo is not None or hi is not None) and all(v is None or number(v) and v >= 0 for v in (lo, hi))
                valid = valid and (lo is None or hi is None or lo < hi) and cut_key not in seen and cut.get('unit') == CUTS[obs]
                report.check(f'cuts.{i}.range', valid, f'nonnegative unique range [{CUTS[obs]}]', cut)
                seen.add(cut_key)
            if any(obs == BOSON_PT for obs, _ in seen):
                try:
                    boson_cuts = [cut for cut in cuts if isinstance(cut, dict) and cut.get('observable') == BOSON_PT]
                    target_aliases = supplied_process.get('multiparticles', {}) if isinstance(supplied_process, dict) else aliases
                    targets = boson_pt_targets(boson_cuts, supplied_process, selected_particles(data['model']), target_aliases)
                except (OSError, ValueError, KeyError, TypeError) as error:
                    report.check('cuts.boson_pt_target', False, 'unambiguous explicit production boson', error)
                else:
                    data['boson_pt_targets'] = targets
                    report.check('cuts.boson_pt_target', True, 'resolved native external momenta', targets)
            if any(obs == 'dilepton_pt' for obs, _ in seen):
                for binding in bindings:
                    proc = binding.get('process') or binding.get('external_process') or {}
                    proc_aliases = proc.get('multiparticles') or {}
                    final_names = list(proc.get('final_state', []))
                    if not final_names:
                        continue
                    ok, detail = dilepton_pt_slot_check(final_names, proc_aliases)
                    report.check(
                        'cuts.dilepton_pt_pairing',
                        ok,
                        'single explicit SFOS e/mu pair with no external neutrinos or mixed lepton/parton aliases (native MG5 ptllmin/ptllmax also cuts l-nu and nu-nu pairs and skips opposite-flavor or pure-jet subprocesses)',
                        detail,
                    )
            for binding in bindings:
                check_parton_flavour_coverage(report, cuts, binding.get('process') or binding.get('external_process'),
                                              request.production.get('maxjetflavor'))
    report.fields(request.production, PRODUCTION, 'production')
    for name, value in request.production.items():
        if name in {'qcd_order', 'qed_order'}:
            try:
                order = normalize_production_order(value)
                if order and order['mode'] == 'exact' and order['value'] != 0 and any(
                        chain and chain[1] for chain in (parse_decay_chain(ch, nested=True) for ch in channels)):
                    report.check('production.' + name + '.decay_orders', False, DECAY_ORDER_ERROR, value)
                valid = True
            except ValueError:
                valid = False
            report.check('production.' + name, valid,
                         'null, a nonnegative integer cap, or {mode: exact|max, value: nonnegative integer}', value)
        elif name == 'dynamical_scale_choice':
            report.check('production.' + name, type(value) is int and value in (-1, 1, 2, 3, 4),
                         'integer -1, 1, 2, 3 or 4', value)
        elif name == 'me_frame':
            if report.check('production.me_frame', valid_me_frame(value),
                            f'nonempty list of distinct external leg indices in 1 through {MAX_ME_FRAME_LEG}', value):
                for binding in bindings:
                    process = binding.get('process') or binding.get('external_process')
                    legs = external_legs(process or binding['channel'])
                    if not legs:
                        continue
                    nlegs = len(legs[0]) + len(legs[1])
                    report.check('production.me_frame.legs', max(value) <= nlegs,
                                 f'external leg indices 1 through {nlegs}; final-state system uses '
                                 f'{list(range(len(legs[0]) + 1, nlegs + 1))}, with decayed mothers excluded', value)
                    if len(value) == 1 and value[0] <= nlegs:
                        token = (*legs[0], *legs[1])[value[0] - 1]
                        check_single_leg_frame(report, token, (process or {}).get('multiparticles', {}), data['model'], sm)
        elif name in PRODUCTION:
            valid = type(value) is int and value >= 0 if name == 'maxjetflavor' else (
                value is None and name in ('factorization_scale_GeV', 'renormalization_scale_GeV') or number(value) and value > 0)
            report.check('production.' + name, valid, 'positive scale/bwcutoff or nonnegative integer flavour', value)
    data.update(sm_inputs=sm, baseline=baseline, reweighting=resolved_weights, cutoff_GeV=cutoff,
                generation=generation, production=request.production,
                parameter_sources={'sm_inputs': {n: 'user' if n in sim.get('sm_inputs', {}) else 'model_reference' for n in sm},
                                   'eft_policy': 'each baseline/reweight point independently zero_then_set',
                                   'contribution': 'user' if 'contribution' in eft or 'prediction' in eft else 'SM default only for a zero point'},
                missing_execution_settings=sorted(GENERATION - generation.keys()))
    return report.result(data)
