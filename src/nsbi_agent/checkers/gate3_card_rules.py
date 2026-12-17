"""Independent meaning checks for actual MG5 2.9.27 cards, not a card recipe."""
from collections import defaultdict
from pathlib import Path
import re
import shlex

from nsbi_agent.physics.boson_cuts import BOSON_PT, leg_pdgs, selected_particles
from nsbi_agent.backend import backend_info
from nsbi_agent.physics.readers import read_file, significant_lines, source_digest
from nsbi_agent.physics.decay_chain import ORDER_SELECTOR, all_decays, channel_key, external_legs, has_squared_decay_order, parse_decay_chain, process_channels
from nsbi_agent.checkers.gate2_spec import CUTS, NATIVE_JET_QUARKS, check_parton_flavour_coverage, dilepton_pt_slot_check, flat_process
from nsbi_agent.physics.orders import (REFERENCE_SELECTORS, check_combined_np_orders, check_eft_orders,
                                     allowed_pairs, check_excluded_propagator_orders, normalize_production_order)
from nsbi_agent.physics.polarization import production_head, split_polarization, tagged_particles
from nsbi_agent.physics.scales import effective_factorization_flags
from nsbi_agent.checkers.contracts import number
PARTON_CUT_FIELDS = {'dijet_mass': ('mmjj', 'mmjjmax'),
                     'hard_parton_pt': ('ptj', 'ptjmax'),
                     'abs_hard_parton_rapidity': ('etajmin', 'etaj'),
                     'hard_parton_pair_delta_r': ('drjj', 'drjjmax')}
LEPTON_PAIR_CUT_FIELDS = {'charged_lepton_pair_delta_r': ('drll', 'drllmax'),
                          'hard_parton_lepton_delta_r': ('drjl', 'drjlmax')}
PHOTON_CUT_FIELDS = {'photon_pt': ('pta', 'ptamax'), 'abs_photon_eta': ('etaamin', 'etaa')}
BOTTOM_CUT_FIELDS = {'bottom_pt': ('ptb', 'ptbmax'), 'abs_bottom_rapidity': ('etabmin', 'etab')}
OPTIONAL_CUT_FIELDS = {'dilepton_pt': ('ptllmin', 'ptllmax'), **BOTTOM_CUT_FIELDS,
                       **PARTON_CUT_FIELDS, **LEPTON_PAIR_CUT_FIELDS, **PHOTON_CUT_FIELDS}
CUT_FIELDS = {'charged_lepton_pt': ('ptl', 'ptlmax'),
              'abs_charged_lepton_eta': ('etalmin', 'etal'),
              'abs_charged_lepton_rapidity': ('etalmin', 'etal'),
              'dilepton_mass': ('mmll', 'mmllmax'), **OPTIONAL_CUT_FIELDS}

# MG5 2.9.27 writes this complete preamble into its exported proc_card_mg5.dat
# even when the only input commands are import/define/generate/output.
NATIVE_LO_PREAMBLE = (
    'set group_subprocesses Auto', 'set ignore_six_quark_processes False',
    'set low_mem_multicore_nlo_generation False', 'set complex_mass_scheme False',
    'set gauge unitary', 'set loop_optimized_output True', 'set loop_color_flows False',
    'set max_npoint_for_channel 0', 'set default_unset_couplings 99',
    'set max_t_for_channel 99', 'set zerowidth_tchannel True',
)


_PDG_NAMES = {
    '1': 'd', '-1': 'd~', '2': 'u', '-2': 'u~', '3': 's', '-3': 's~',
    '4': 'c', '-4': 'c~', '5': 'b', '-5': 'b~', '6': 't', '-6': 't~',
    '21': 'g', '22': 'a', '23': 'z', '24': 'w+', '-24': 'w-', '25': 'h',
    '11': 'e-', '-11': 'e+', '12': 've', '-12': 've~',
    '13': 'mu-', '-13': 'mu+', '14': 'vm', '-14': 'vm~',
    '15': 'ta-', '-15': 'ta+', '16': 'vt', '-16': 'vt~',
}


_NATIVE_4F_MULTIPARTICLES = {
    'p': ['g', 'u', 'c', 'd', 's', 'u~', 'c~', 'd~', 's~'],
    'j': ['g', 'u', 'c', 'd', 's', 'u~', 'c~', 'd~', 's~'],
    'l+': ['e+', 'mu+'],
    'l-': ['e-', 'mu-'],
    'vl': ['ve', 'vm', 'vt'],
    'vl~': ['ve~', 'vm~', 'vt~'],
}


def _parse_process_card(text):
    """Extract native model imports, channels, explicit aliases, effective aliases, and other commands."""
    imports, processes, aliases, others = [], [], {}, []
    effective_aliases: dict[str, list[str]] = {k: list(v) for k, v in _NATIVE_4F_MULTIPARTICLES.items()}
    # MadGraph can wrap recorded commands in the middle of a particle token.
    for line in significant_lines(re.sub(r'\\\r?\n', '', text)):
        if line.startswith('import model '):
            tokens = shlex.split(line)[2:]
            imports.append(tokens)
            target = next((tok for tok in tokens if not tok.startswith('-')), '').lower()
            massless_b = any(tag in target for tag in ('no_b_mass', 'no_masses', 'zeromass_ckm'))
            for k, v in _NATIVE_4F_MULTIPARTICLES.items():
                if k not in aliases:
                    effective_aliases[k] = list(v) + (['b', 'b~'] if massless_b and k in ('p', 'j') else [])
        elif line.startswith('define '):
            key, sep, rhs = line.removeprefix('define ').partition('=')
            key = key.strip().lower()
            tokens = rhs.replace('/', ' / ').lower().split()
            if not sep or not key or not tokens or (key in effective_aliases and processes) or tokens.count('/') > 1:
                raise ValueError('Ambiguous multiparticle definition: ' + line)
            if '/' in tokens:
                slash = tokens.index('/')
                inc_tokens, exc_tokens = tokens[:slash], tokens[slash + 1:]
                if not inc_tokens or not exc_tokens:
                    raise ValueError('Ambiguous multiparticle definition: ' + line)
            else:
                inc_tokens, exc_tokens = tokens, []
            if key in inc_tokens + exc_tokens and key not in effective_aliases:
                raise ValueError('Ambiguous multiparticle definition: ' + line)
            expand = lambda ts: list(dict.fromkeys(
                item for t in ts for item in effective_aliases.get(t, [t])
            ))
            excluded = {_PDG_NAMES.get(item, item) for item in expand(exc_tokens)}
            expanded = [item for item in expand(inc_tokens) if _PDG_NAMES.get(item, item) not in excluded]
            if not expanded:
                raise ValueError('Ambiguous multiparticle definition: ' + line)
            aliases[key] = expanded
            effective_aliases[key] = list(expanded)
        elif line.startswith(('generate ', 'add process ')):
            processes.append(line.removeprefix('generate ').removeprefix('add process '))
        elif not line.startswith('output '):
            others.append(line)
    return imports, processes, aliases, effective_aliases, others


def process_records(text):
    """Extract native model imports, executed channels, and alias definitions from the process card."""
    imports, processes, aliases, _, others = _parse_process_card(text)
    return imports, processes, aliases, others


def check_polarizations(report, requested, expression):
    """Compare helicity tags even when the full decay syntax needs review."""
    requested_tags = tagged_particles(requested)
    actual_tags = tagged_particles(expression)
    if not (requested_tags or actual_tags):
        return
    expected = production_head(requested)
    actual = production_head(expression)
    if expected is None or actual is None:
        if parse_decay_chain(requested, nested=True) and parse_decay_chain(expression, nested=True):
            return  # check_decay_process compares the full tagged legs, including qualified clauses.
        if requested_tags and not actual_tags:
            report.check('process_card.polarization', False, 'confirmed helicity tags preserved', expression)
        else:
            report.unknown('process_card.polarization', expression, 'Compare helicity tags on the production legs')
        return
    for field in ('initial_state', 'final_state'):
        want = sorted(leg for leg in map(split_polarization, expected[field]) if leg[1] is not None)
        found = sorted(leg for leg in map(split_polarization, actual[field]) if leg[1] is not None)
        if want or found:
            report.check('process_card.polarization.' + field, found == want, want, found)


def check_clause_orders(report, scope, expected, actual):
    """Compare requested and native order selectors within the supplied clause scope."""
    for axis in sorted({name.removesuffix('^2') for name in expected}):
        names = (axis, axis + '^2')
        wanted = {name: expected[name] for name in names if name in expected}
        found = {name: actual[name] for name in names if name in actual}
        pairs = allowed_pairs(wanted, axis)
        equivalent = bool(pairs) and pairs == allowed_pairs(found, axis)
        report.check(f'{scope}.order.{axis}', wanted == found or equivalent, wanted, found, 'DECAY_CARD_MISMATCH')


def decay_groups(decays):
    """Group decay clauses by ancestry path for independent tree comparisons."""
    groups = defaultdict(list)
    def collect(decay, path):
        key = (*path, (decay.initial_state, tuple(sorted(decay.final_state)), decay.qualifiers))
        groups[key].append(decay.selectors)
        for child in decay.children:
            collect(child, key)
    for decay in decays:
        collect(decay, ())
    return groups


def check_decay_process(report, requested, processes, prepared, production):
    """Compare requested production and decay clauses against the native channels."""
    expected = parse_decay_chain(requested, nested=True)
    if expected is None:
        report.unknown('process_card.syntax', processes)
        return
    if not report.check('process_card.decay_channel_count', len(processes) == 1, 1, len(processes),
                        'DECAY_CARD_MISMATCH'):
        return
    actual = parse_decay_chain(processes[0], nested=True)
    if actual is None:
        report.unknown('process_card.syntax', processes)
        return
    if actual[1] and any(has_squared_decay_order(c.selectors) for c in (actual[0], *all_decays(actual[1]))):
        report.check('process_card.decay_orders', False, 'MG5-compatible local amplitude orders', processes[0])
    wanted_production, wanted_decays = expected
    actual_production, actual_decays = actual
    for field in ('initial_state', 'final_state', 'qualifiers'):
        wanted, found = getattr(wanted_production, field), getattr(actual_production, field)
        report.check('process_card.production.' + field, wanted == found, wanted, found, 'DECAY_CARD_MISMATCH')
    check_clause_orders(report, 'process_card.production', wanted_production.selectors, actual_production.selectors)
    check_production_orders(report, actual_production.selectors, prepared, production)

    wanted, found = decay_groups(wanted_decays), decay_groups(actual_decays)
    wanted_topology = {legs: len(clauses) for legs, clauses in wanted.items()}
    found_topology = {legs: len(clauses) for legs, clauses in found.items()}
    if not report.check('process_card.decay_legs', wanted_topology == found_topology,
                        wanted_topology, found_topology, 'DECAY_CARD_MISMATCH'):
        return
    excluded = {}
    eft_decay_review = False
    if prepared.get('model', {}).get('collection') != 'builtin':
        term = prepared['baseline']['contribution']
        if isinstance(term, str):
            excluded = {k: v for k, v in REFERENCE_SELECTORS.get(term, {}).items() if v[0] == 0}
        eft = prepared['original_request']['simulation'].get('eft', {})
        if eft.get('prediction') is not None:
            if all(d.selectors.get('NP') in {(0, 'cap'), (0, 'exact')} for d in all_decays(wanted_decays)):
                excluded['NP'] = (0, 'cap')
            else:
                eft_decay_review = True
        if eft.get('propagator_corrections') == 'excluded':
            excluded['NPprop'] = (0, 'cap')
        if eft.get('sm_higgs_loop_vertices', 'excluded') == 'excluded':
            excluded['SMHLOOP'] = (0, 'cap')
    for index, (legs, clauses) in enumerate(wanted.items(), 1):
        scope = f'process_card.decay.{index}'
        for orders in found[legs]:
            for axis, rule in excluded.items():
                if axis not in orders and axis + '^2' not in orders:
                    report.unknown(f'{scope}.order.{axis}', 'implicit order', 'Verify the global EFT exclusion')
                else:
                    check_clause_orders(report, scope, {axis: rule}, orders)
        if any(orders != clauses[0] for orders in clauses[1:]):
            report.unknown(scope, legs, 'Identify the selectors on repeated identical decay clauses')
            continue
        for orders in found[legs]:
            if eft_decay_review and 'NP' not in clauses[0] and 'NP^2' not in clauses[0]:
                report.unknown(
                    f'{scope}.order.NP',
                    orders.get('NP', 'implicit order'),
                    'Confirm EFT insertion placement in this decay clause',
                )
            check_clause_orders(report, scope, clauses[0], orders)

    external = external_legs(requested)
    frame = set(production.get('me_frame') or ())
    incoming_count = len(wanted_production.initial_state)
    outgoing_frame = {i for i in frame if i > incoming_count}
    if outgoing_frame and (external is None or
            len(outgoing_frame) < len(external[1]) and external != external_legs(processes[0])):
        report.unknown('process_card.decay_frame_binding', sorted(frame),
                       'Check reordered external legs still define the confirmed frame')


def check_process(report, text, prepared, production):
    """Verify the executed process against the prepared request."""
    imports, processes, aliases, effective_aliases, others = _parse_process_card(text)
    if tuple(others) != NATIVE_LO_PREAMBLE:
        for line in others:
            report.unknown('process_card.command', line, 'Review this additional command')
    simulation = prepared['original_request']['simulation']
    channels = process_channels(simulation['process'])
    if len(processes) > 1:
        commands = [line.split()[0] for line in significant_lines(re.sub(r'\\\r?\n', '', text))
                    if line.startswith(('generate ', 'add process '))]
        report.check('process_card.channel_commands', commands == ['generate'] + ['add'] * (len(processes) - 1),
                     'generate followed by add process', commands)
    bindings = prepared.get('channels', [prepared])
    parsed_keys = {k for ch in channels if (k := channel_key(ch)) is not None}
    offset = 0
    for channel, binding in zip(channels, bindings):
        legs = external_legs(channel)
        mirror = channel_key(channel, reverse_initial=True)
        mirrored = (simulation.get('generation', {}).get('reverse_beams') and legs
                    and len(set(legs[0])) == 2 and (mirror is None or mirror not in parsed_keys))
        count = 2 if mirrored else 1
        subset = processes[offset:offset + count] if len(channels) > 1 else processes
        if mirrored:
            primary = parse_decay_chain(subset[0], nested=True) if subset else None
            mirror = parse_decay_chain(subset[1], nested=True) if len(subset) == 2 else None
            same = (primary and mirror and primary[0]._replace(initial_state=primary[0].initial_state[::-1])
                    == mirror[0] and primary[1] == mirror[1])
            if not report.check('process_card.reversed_channel', bool(same), 'exact beam-reversed channel', subset):
                return imports
            subset = subset[:1]
        check_channel(report, channel, subset, aliases, {**prepared, **binding, 'channel': channel}, production,
                      effective_aliases=effective_aliases)
        offset += count
    if len(channels) > 1:
        report.check('process_card.count', len(processes) == offset, offset, len(processes))
    return imports


def check_channel(report, supplied, processes, aliases, prepared, production, effective_aliases=None):
    requested = prepared.get('process')
    if len(processes) == 1:
        check_polarizations(report, requested if requested is not None else supplied, processes[0])
    active_aliases = effective_aliases if effective_aliases is not None else {**_NATIVE_4F_MULTIPARTICLES, **aliases}
    if requested is not None:
        used_legs = {split_polarization(leg)[0] for leg in requested['initial_state'] + requested['final_state']}
        expected_aliases = {name: members for name, members in requested['multiparticles'].items() if name in used_legs}
    else:
        expected_aliases = (prepared.get('external_process') or {}).get('multiparticles', {})
    if expected_aliases:
        particles = selected_particles(prepared['model'])
        for name, members in expected_aliases.items():
            wanted = {pdg for p in members for pdg in leg_pdgs(p, {}, particles)}
            if name in active_aliases:
                try:
                    found = leg_pdgs(name, active_aliases, particles)
                except ValueError:
                    found = None
            else:
                found = None
            report.check(
                'process_card.alias.' + name,
                found is not None and wanted == found,
                sorted(wanted),
                sorted(found) if found is not None else None,
            )
    if requested is None:
        check_decay_process(report, supplied, processes, prepared, production)
        return
    baseline = prepared['baseline']
    term = baseline['contribution']
    simple_term = isinstance(term, str) and term in REFERENCE_SELECTORS
    if len(processes) != 1 and (baseline['prediction'] is not None or not simple_term):
        report.unknown('process_card.channels', processes, 'Compare the channels for this prediction')
        return
    if not report.check('process_card.count', len(processes) == 1, 'one flat process; multi-channel requests need a richer checker', len(processes)):
        return
    expression = processes[0]
    actual_chain = parse_decay_chain(expression, nested=True)
    if actual_chain and actual_chain[0].qualifiers:
        report.check('process_card.production.qualifiers', False, 'no diagram exclusions', actual_chain[0].qualifiers)
    if actual_chain is not None and actual_chain[1]:
        report.check('process_card.decay_legs', False, 'no explicit decay clauses',
                     [clause.initial_state for clause in actual_chain[1]], 'DECAY_CARD_MISMATCH')
        return
    # Strip only recognized order syntax. Remaining complex syntax is never approximated.
    selectors = {}
    for name, op, value in ORDER_SELECTOR.findall(expression):
        if name in selectors:
            raise ValueError('Duplicate coupling-order selector: ' + name)
        selectors[name] = (int(value), 'exact' if op == '==' else 'cap')
    legs = flat_process(ORDER_SELECTOR.sub(' ', expression))
    if legs is None:
        report.unknown('process_card.syntax', expression)
        return
    for field in ('initial_state', 'final_state'):
        report.check('process_card.' + field, legs[field] == requested[field], requested[field], legs[field])
    particle_names = {split_polarization(leg)[0] for leg in legs['initial_state'] + legs['final_state']}
    for name in particle_names:
        if name not in requested['multiparticles'] and name in aliases:
            report.check('process_card.shadow.' + name, False, 'selected particle cannot be shadowed by a card alias', aliases[name])
    check_production_orders(report, selectors, prepared, production)


def check_production_orders(report, selectors, prepared, production):
    """Check EFT amplitude pairs and the requested QCD and QED production selectors."""
    baseline = prepared['baseline']
    term = baseline['contribution']
    simple_term = isinstance(term, str) and term in REFERENCE_SELECTORS
    collection = prepared.get('model', {}).get('collection')
    supplied = prepared.get('channel', prepared['original_request']['simulation']['process'])
    requested_sq = (
        {
            name: (int(val), 'exact' if op == '==' else 'cap')
            for name, op, val in ORDER_SELECTOR.findall(supplied)
            if name in {'QCD^2', 'QED^2'}
        }
        if isinstance(supplied, str) else {}
    )
    if collection == 'builtin':
        report.check('process_card.native_orders', set(selectors) <= {'QCD', 'QED', 'QCD^2', 'QED^2'},
                     'SM coupling orders (QCD/QED amplitude or squared orders)', selectors)
    elif baseline['prediction'] is not None or not simple_term:
        known_prediction = check_combined_np_orders(report, selectors, baseline['prediction'])
        eft = prepared['original_request']['simulation'].get('eft', {})
        if known_prediction and eft.get('propagator_corrections') == 'excluded':
            check_excluded_propagator_orders(report, selectors)
        else:
            report.unknown('process_card.contribution', baseline, 'Check the combined/custom contribution definition')
    else:
        eft = prepared['original_request']['simulation'].get('eft', {})
        if term in ('sm', 'interference', 'dim6_squared') and eft.get('propagator_corrections') == 'linearized':
            report.check(
                'process_card.propagator_corrections',
                False,
                'excluded (linearized propagator corrections conflict with NPprop=0; run propagator_interference separately)',
                eft.get('propagator_corrections'),
                'CONTRIBUTION_ORDER_CONFLICT',
            )
        if term == 'propagator_interference' and eft.get('propagator_corrections') == 'excluded':
            report.check(
                'process_card.propagator_corrections',
                False,
                'linearized (or omitted; contribution="propagator_interference" requires linearized propagator corrections)',
                eft.get('propagator_corrections'),
                'CONTRIBUTION_ORDER_CONFLICT',
            )
        check_eft_orders(report, selectors, term)
    for sq_name in {'QCD^2', 'QED^2'} & (requested_sq.keys() | selectors.keys()):
        report.check('process_card.order.' + sq_name, selectors.get(sq_name) == requested_sq.get(sq_name),
                     requested_sq.get(sq_name), selectors.get(sq_name))
    for name in ('qcd', 'qed'):
        order = normalize_production_order(production.get(name + '_order'))
        if (order is None and name + '_order' in production
                and collection in ('builtin', 'official')):
            axis = selectors.get(name.upper())
            head = production_head(supplied)
            chain = parse_decay_chain(supplied, nested=True)
            if chain:
                head = chain[0]._asdict()
            # Every pinned SM tree vertex has coupling power at most its valence minus two.
            max_order = 99
            if collection == 'builtin' and head:
                max_order = min(99, len(head['initial_state']) + len(head['final_state']) - 2)
            # With another explicit order, MG5 leaves the absent axis at the model limit.
            sq_key = name.upper() + '^2'
            sq_ok = (sq_key not in selectors) or (selectors.get(sq_key) == requested_sq.get(sq_key))
            unrestricted = (bool(selectors) or head is not None and len(head['initial_state']) == 1) and (
                axis is None or axis[1] == 'cap' and axis[0] >= max_order) and sq_ok
            report.check('process_card.order.' + name.upper(), unrestricted, 'unrestricted SM amplitude order', selectors)
        if order is not None:
            expected = (order['value'], 'exact' if order['mode'] == 'exact' else 'cap')
            actual = selectors.get(name.upper())
            equivalent_zero = expected[0] == 0 and actual in {(0, 'cap'), (0, 'exact')}
            report.check('process_card.order.' + name.upper(), actual == expected or equivalent_zero, expected, actual)
    for name in set(selectors) - {'NP', 'NP^2', 'NPprop', 'NPprop^2', 'QCD', 'QED', 'QCD^2', 'QED^2', 'SMHLOOP'}:
        report.unknown('process_card.order.' + name, selectors[name])
    # The effective SM Higgs loop-vertex order is independent of the NP pair checks.
    if prepared.get('model', {}).get('collection') != 'builtin' and selectors.get('SMHLOOP') not in {(0, 'cap'), (0, 'exact')}:
        report.unknown('process_card.SMHLOOP', selectors.get('SMHLOOP'), 'Check the Higgs loop-vertex choice')


def check_model_source(report, imports, local, evidence, requested_restriction=None):
    """Verify the imported UFO files and return restriction text with a source verification flag."""
    if len(imports) != 1 or len(imports[0]) != 1:
        report.unknown('model.import_count_or_options', imports, 'Resolve the model path and import options')
        return None, False
    before = len(report.errors)
    imported = imports[0][0]
    source = Path(imported)
    restriction = None
    # A real directory takes precedence over MadGraph's restriction suffix syntax.
    if not source.is_dir():
        parent, sep, restriction = imported.rpartition('-')
        source = Path(parent) if sep else source
    if not source.is_absolute() or not source.is_dir():
        report.unknown('model.import_source', imported, 'absolute accessible UFO path required for source verification')
        return None, False
    if local['provenance'].get('collection') == 'builtin' and restriction is None and (source/'restrict_default.dat').is_file():
        restriction = 'default'
    # Compare actual source files, allowing an Agent-owned copy outside the old bundle layout.
    if requested_restriction is not None:
        report.check('model.restriction_choice', requested_restriction == (restriction or 'full'),
                     requested_restriction, restriction or 'full')
    for name in local['files']:
        if name.startswith('restrict_') or not name.endswith('.py'):
            continue
        try:
            owned = Path(local['ufo_path']) / name
            size = owned.stat().st_size
            expected = source_digest(str(owned), size)
            digest = source_digest(str(source / name), size)
            report.check('model.source.' + name, digest == expected, expected, digest, 'MODEL_SOURCE_MISMATCH')
        except (OSError, ValueError, UnicodeError) as error:
            report.check('model.source.' + name, False, 'readable verified source', error)
    if restriction and restriction != 'full':
        path = source / ('restrict_' + restriction + '.dat')
        try:
            text, digest = read_file(str(path))
            installed = Path(local['ufo_path']) / path.name
            if not installed.is_file() and local['provenance'].get('collection') in ('builtin', 'official'):
                report.check('model.restriction_source', False, 'installed restriction', path.name)
            if installed.is_file():
                report.check('model.restriction_source', digest == read_file(str(installed))[1], 'installed restriction', digest)
            evidence.append({'role': 'import_restriction', 'path': str(path), 'sha256': digest})
            return text, len(report.errors) == before
        except (OSError, ValueError, UnicodeError) as error:
            report.check('model.restriction', False, 'readable imported restriction', error)
    elif restriction is None and (source / 'restrict_default.dat').exists():
        report.unknown('model.default_restriction', 'implicit restrict_default.dat; import must be made explicit')
        return None, False
    return None, len(report.errors) == before


def check_run(report, actual, prepared):
    """Compare native run-card values and effective beam scale switches with the requested settings."""
    generation, production = prepared['generation'], prepared['production']
    wanted = {}
    if 'me_frame' in production:
        expected = production['me_frame']
        frame = actual.get('me_frame')
        # The backend combines the indexed momenta and uses an order-independent bit mask.
        valid = isinstance(frame, list) and all(type(leg) is int for leg in frame)
        report.check('run_card.me_frame', valid and sorted(frame) == sorted(expected), expected, frame)
    for source, target in (('nevents', 'nevents'), ('seed', 'iseed')):
        if source in generation:
            wanted[target] = generation[source]
    for source, targets in (('beam_energies_GeV', ('ebeam1', 'ebeam2')), ('beam_types', ('lpp1', 'lpp2'))):
        if generation.get(source) is not None:
            wanted.update(zip(targets, generation[source]))
    pdf = generation.get('pdf')
    if pdf is not None:
        wanted['pdlabel'] = pdf.get('label')
        if pdf.get('label') == 'lhapdf':
            wanted['lhaid'] = pdf.get('set_id')
    for source, target in (('bwcutoff', 'bwcutoff'), ('maxjetflavor', 'maxjetflavor')):
        if source in production:
            wanted[target] = production[source]
    if 'renormalization_scale_GeV' in production:
        mu = production['renormalization_scale_GeV']
        wanted['fixed_ren_scale'] = mu is not None
        if mu is not None:
            wanted.update(scale=mu, scalefact=1.0)
    if 'factorization_scale_GeV' in production:
        mu = production['factorization_scale_GeV']
        if mu is None:
            wanted['fixed_fac_scale'] = False
        else:
            wanted.update(dsqrt_q2fact1=mu, dsqrt_q2fact2=mu)
        flags = effective_factorization_flags(actual)
        for i, flag in enumerate(flags, 1):
            name = f'run_card.effective_fixed_fac_scale{i}'
            if flag is None:
                report.unknown(name, 'insufficient explicit switch/beam settings')
            else:
                report.check(name, flag is (mu is not None), f'effective fixed scale = {mu is not None}', flag,
                             'FACTORIZATION_SCALE_CONFLICT')
    if 'dynamical_scale_choice' in production and (production.get('renormalization_scale_GeV') is None
                                                  or production.get('factorization_scale_GeV') is None):
        wanted['dynamical_scale_choice'] = production['dynamical_scale_choice']
    for name, expected in wanted.items():
        report.check('run_card.' + name, actual.get(name) == expected and (type(actual.get(name)) is bool) == (type(expected) is bool), expected, actual.get(name))
    if 'beam_types' not in generation and len(prepared.get('process', {}).get('initial_state', [])) == 2:
        report.unknown('run_card.beam_interpretation', {'lpp1': actual.get('lpp1'), 'lpp2': actual.get('lpp2')}, 'beam species/types are not inferred from hard-process partons')


def native_cut_matches(name, expected, actual):
    return actual == expected or (
        # MG5 2.9.27 cuts.f rejects abs(rap) < etamin for jets and leptons.
        name in {'etajmin', 'etalmin', 'etabmin'} and number(expected) and number(actual)
        and expected <= 0 and actual <= 0
    )


def decay_cut_required(decays, cuts, max_flavour):
    """Classify native cuts on explicit daughters; None means unresolved aliases."""
    native = {c['observable'] for c in cuts if c.get('observable') in CUT_FIELDS
              and (c.get('minimum') not in (0, None) or c.get('maximum') is not None)}
    if not native or not decays:
        return False
    leptons = {'e+', 'e-', 'mu+', 'mu-', 'ta+', 'ta-'}
    quarks = NATIVE_JET_QUARKS[:max_flavour]
    jets = {'g', *quarks, *(q + '~' for q in quarks)}
    daughters = {split_polarization(leg)[0] for decay in decays for leg in decay.final_state}
    mixed = 'hard_parton_lepton_delta_r'
    if (native & PHOTON_CUT_FIELDS.keys() and 'a' in daughters
            or native & BOTTOM_CUT_FIELDS.keys() and daughters & {'b', 'b~'}
            or native - PARTON_CUT_FIELDS.keys() - PHOTON_CUT_FIELDS.keys() - BOTTOM_CUT_FIELDS.keys() and daughters & leptons
            or native & (PARTON_CUT_FIELDS.keys() | {mixed}) and daughters & jets):
        return True
    known = {'g', 'a', 'h', 'z', 'w+', 'w-', 't', 't~', 've', 've~', 'vm', 'vm~', 'vt', 'vt~',
             *leptons, *NATIVE_JET_QUARKS, *(q + '~' for q in NATIVE_JET_QUARKS)}
    return None if daughters - known else False


def check_cuts(report, actual, prepared, actual_parameters):
    """Check native generation cuts against prepared observables and actual model parameters."""
    generation = prepared['generation']
    if 'cuts' not in generation:
        report.unknown('run_card.cuts', 'not specified in intent; actual cuts require user review')
        return
    cuts = generation['cuts']
    process = prepared.get('process') or prepared.get('external_process') or {}
    aliases = process.get('multiparticles', {})
    final_names = [split_polarization(leg)[0] for leg in process.get('final_state', [])]
    final_slots = [aliases.get(name, [name]) for name in final_names]
    final = [p for slot in final_slots for p in slot]
    masses = {'e-': 'Me', 'e+': 'Me', 'mu-': 'MMU', 'mu+': 'MMU'}
    angular_masses = {**masses, 'ta-': 'MTA', 'ta+': 'MTA'}
    observables = [c.get('observable') for c in cuts]
    if 'dilepton_mass' in observables:
        pairs = final.count('e-') * final.count('e+') + final.count('mu-') * final.count('mu+')
        if pairs != 1:
            report.unknown('cuts.dilepton_pairing', pairs, 'one explicit same-flavour opposite-sign pair is currently interpreted')
    if 'dilepton_pt' in observables:
        ok, detail = dilepton_pt_slot_check(final_names, aliases)
        report.check(
            'cuts.dilepton_pt_pairing',
            ok,
            'single explicit SFOS e/mu pair with no external neutrinos or mixed lepton/parton aliases (MG5 ptllmin/ptllmax also cuts l-nu and nu-nu pairs and skips opposite-flavor or pure-jet subprocesses)',
            detail,
        )
    requested = {obs for obs in observables if isinstance(obs, str)}
    if requested & BOTTOM_CUT_FIELDS.keys():
        # In setcuts.f flavours above maxjetflavor through five receive the b cuts.
        flavours = {p.removesuffix('~') for p in final}
        max_flavour = actual.get('maxjetflavor')
        if type(max_flavour) is int and process:
            selected = flavours.intersection(NATIVE_JET_QUARKS[max_flavour:])
            report.check('cuts.bottom_flavour', selected == ({'b'} & flavours), 'native b cuts select bottom only', sorted(selected))
        else:
            report.unknown('cuts.bottom_flavour', max_flavour, 'Verify the native b-jet classification')
    parton_cuts = requested & PARTON_CUT_FIELDS.keys()
    if parton_cuts or 'hard_parton_lepton_delta_r' in requested:
        check_parton_flavour_coverage(report, cuts, process or None, actual.get('maxjetflavor'))
        check_parton_cut_scope(report, actual, process or None, actual_parameters, parton_cuts)
    angular_cuts = requested & LEPTON_PAIR_CUT_FIELDS.keys()
    if requested & PHOTON_CUT_FIELDS.keys():
        if not process or any('a' in slot and set(slot) != {'a'} for slot in final_slots):
            report.unknown('cuts.photon_legs', final_slots, 'Verify photon coverage in each external channel')
        else:
            report.check('cuts.photon_legs', 'a' in final, 'at least one external photon', final)
    if requested - parton_cuts - angular_cuts - PHOTON_CUT_FIELDS.keys() - BOTTOM_CUT_FIELDS.keys() - {BOSON_PT} and (not masses.keys() & set(final) or {'ta-', 'ta+'} & set(final)):
        report.unknown('cuts.particle_coverage', final, 'lepton cuts currently checked for explicit electrons/muons only')
    if angular_cuts:
        minimum = 2 if 'charged_lepton_pair_delta_r' in angular_cuts else 1
        lepton_choices = [set(slot) for slot in final_slots]
        lepton_slots = sum(bool(slot) and slot <= angular_masses.keys() for slot in lepton_choices)
        if not process or any(slot & angular_masses.keys() and slot - angular_masses.keys() for slot in lepton_choices):
            report.unknown('cuts.lepton_legs', final, 'Verify charged-lepton coverage in each external channel')
        else:
            report.check('cuts.lepton_legs', lepton_slots >= minimum, f'at least {minimum} charged-lepton legs', lepton_slots)
    if 'abs_charged_lepton_eta' in observables and 'abs_charged_lepton_rapidity' in observables:
        report.unknown('cuts.eta_and_y', 'same native fields; combined intent needs a custom cut implementation')
        return
    pairs = {pair for obs, pair in CUT_FIELDS.items() if obs not in OPTIONAL_CUT_FIELDS or obs in requested}
    desired = {key: 0.0 if i == 0 else -1.0 for pair in pairs for i, key in enumerate(pair)}
    for cut in cuts:
        obs = cut.get('observable')
        if obs == BOSON_PT:
            continue  # Enforced by the deterministic generation hook.
        if not isinstance(obs, str) or obs not in CUT_FIELDS:
            report.unknown('cuts.mapping', obs)
            continue
        cut_masses = angular_masses if obs in angular_cuts else masses
        for p in final if obs not in PARTON_CUT_FIELDS and obs not in PHOTON_CUT_FIELDS and obs not in BOTTOM_CUT_FIELDS else ():
            if p not in cut_masses:
                continue
            mass = actual_parameters.get(cut_masses[p])
            if mass is None:
                report.unknown('cuts.mass.' + p, 'mass absent in actual card; not replaced by requested value')
            else:
                report.check('cuts.native_mass_limit.' + p, mass <= 20, '<=20 GeV: heavier states are excluded by native do_cuts', mass)
                if obs == 'abs_charged_lepton_eta':
                    report.check('cuts.eta_semantics.' + p, mass == 0, 'massless: MG5 2.9.27 etal uses rapidity y, equal to eta only at m=0', mass)
        lower, upper = CUT_FIELDS[obs]
        desired[lower] = cut.get('minimum') if cut.get('minimum') is not None else 0.0
        desired[upper] = cut.get('maximum') if cut.get('maximum') is not None else -1.0
    for name, expected in desired.items():
        value = actual.get(name)
        report.check('cuts.native.' + name, native_cut_matches(name, expected, value), expected, value)
    if type(generation.get('cut_decays')) is bool:
        expected_cut_decays = generation['cut_decays']
        report.check('cuts.decay_enabled', actual.get('cut_decays') is expected_cut_decays,
                     expected_cut_decays, actual.get('cut_decays'))
    else:
        supplied = prepared.get('original_request', {}).get('simulation', {}).get('process')
        chain = parse_decay_chain(prepared.get('channel', supplied), nested=True)
        required = decay_cut_required(all_decays(chain[1]) if chain else (), cuts, actual.get('maxjetflavor', 4))
        if required or (len(process.get('initial_state', [])) == 1 and cuts):
            report.check('cuts.decay_enabled', actual.get('cut_decays') is True, True, actual.get('cut_decays'))
        elif required is None:
            report.unknown('cuts.decay_coverage', supplied, 'Resolve native cut coverage for decay aliases')



def check_parton_cut_scope(report, actual, process, actual_parameters, observables):
    max_flavour = actual.get('maxjetflavor')
    if process is None or type(max_flavour) is not int or not 0 <= max_flavour <= 5:
        report.unknown('cuts.parton_scope', max_flavour, 'Expected flat external legs and explicit maxjetflavor 0–5')
        return
    if actual.get('xqcut') != 0:
        report.unknown('cuts.parton_merging', actual.get('xqcut'), 'xqcut must be zero; merging can override native cuts')

    masses = {'d': 'MD', 'u': 'MU', 's': 'MS', 'c': 'MC', 'b': 'MB'}
    quarks = set(NATIVE_JET_QUARKS[:max_flavour])
    jet_slots = mixed_slots = 0
    jet_quarks = set()
    for leg in process['final_state']:
        name, _ = split_polarization(leg)
        members = {p.removesuffix('~') for p in process['multiparticles'].get(name, [name])}
        selected = members & (quarks | {'g'})
        if selected and selected != members:
            mixed_slots += 1
            report.unknown('cuts.parton_alias.' + leg, sorted(members), 'Mixed native jet and non-jet choices')
            continue
        if selected:
            jet_slots += 1
            jet_quarks.update(selected & quarks)

    minimum = 2 if {'dijet_mass', 'hard_parton_pair_delta_r'}.intersection(observables) else 1
    if jet_slots < minimum <= jet_slots + mixed_slots:
        report.unknown('cuts.parton_legs', jet_slots, 'Verify the number of native jet legs in each channel')
    else:
        report.check('cuts.parton_legs', jet_slots >= minimum, f'at least {minimum} native jet legs', jet_slots)
    for quark in sorted(jet_quarks):
        mass = actual_parameters.get(masses[quark])
        if mass is None:
            report.unknown('cuts.native_mass_limit.' + quark, 'mass absent in actual card')
        else:
            report.check('cuts.native_mass_limit.' + quark, mass <= 20,
                         '<=20 GeV: heavier states are excluded by native do_cuts', mass)
