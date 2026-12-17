"""Prepare native LO cards from an already confirmed configuration."""
import re
import shlex
import shutil
import subprocess
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from nsbi_agent.physics.readers import parse_lha, read_run_card
from nsbi_agent.physics.boson_cuts import BOSON_PT, install_boson_pt_hook
from nsbi_agent.checkers.gate3_card_rules import CUT_FIELDS, decay_cut_required
from nsbi_agent.models.catalog import coefficient_names, load_catalog
from nsbi_agent.checkers.gate2_spec import BUILTIN_PDF_SET_IDS, dilepton_pt_slot_check, reference_sm_inputs, restriction_rows
from nsbi_agent.physics.decay_chain import DECAY_ORDER_ERROR, ORDER_SELECTOR, all_decays, channel_key, clause_key, external_legs, has_squared_decay_order, parse_decay_chain, process_aliases, process_channels
from nsbi_agent.physics.polarization import split_polarization
from nsbi_agent.models.selection import select_identity, simulation_model_query
from nsbi_agent.models.store import inspect_local_model
from nsbi_agent.physics.orders import COMBINED_NP_CAPS, REFERENCE_SELECTORS, normalize_production_order
from nsbi_agent.workflow.state import PROJECT_ROOT


class UnsupportedCards(ValueError):
    """The Card Agent should handle this configuration or native export."""


class NoDiagrams(ValueError):
    """MadGraph rejected the process built from the confirmed request."""


def process_commands(sim, production):
    """Build the native MadGraph process commands for the requested model and channels."""
    commands, decays = [], []
    if not isinstance(sim['process'], dict):
        for name, members in process_aliases(sim['process']).items():
            if not members or not all(re.fullmatch(r'[A-Za-z0-9_~+\-]+', v) for v in [name, *members]):
                raise UnsupportedCards('Multiparticle definition needs review')
            commands.append(f"define {name} = {' '.join(members)}")
    raw_channels = process_channels(sim['process'])
    existing = {k for ch in raw_channels if (k := channel_key(ch)) is not None}
    for index, process in enumerate(raw_channels):
        channel, branches = _channel_commands(sim, production, process, 'add process' if index else 'generate', existing)
        commands.extend(channel)
        decays.extend(all_decays(branches))
    return commands, tuple(decays)


def _channel_commands(sim, production, process, command, existing=frozenset()):
    """Translate one requested channel into native process syntax."""
    eft = sim.get('eft') or {}
    aliases = {}
    if isinstance(process, dict):
        if process.keys() - {'initial_state', 'final_state', 'multiparticles', 'kind'}:
            raise UnsupportedCards('Additional structured process settings')
        aliases = process.get('multiparticles', {})
        process = ' '.join(process['initial_state']) + ' > ' + ' '.join(process['final_state'])
    chain = parse_decay_chain(process, nested=True)
    if chain is None or '@' in process or '\n' in process:
        raise UnsupportedCards('Process uses extended MadGraph syntax')
    for name, members in aliases.items():
        if not members or not all(re.fullmatch(r'[A-Za-z0-9_~+\-]+', v) for v in [name, *members]):
            raise UnsupportedCards('Multiparticle definition needs review')
    head, decays = chain
    term, prediction = eft.get('contribution'), eft.get('prediction')
    # Treat an omitted EFT selector with all-zero Wilson coefficients as pure SM.
    if term is None and prediction is None and not any((eft.get('coefficients') or {}).values()):
        term = 'sm'
    if term in REFERENCE_SELECTORS and not prediction:
        if term in ('sm', 'interference', 'dim6_squared') and eft.get('propagator_corrections') == 'linearized':
            raise UnsupportedCards(
                f'contribution="{term}" forces NPprop=0 and cannot be combined with '
                'propagator_corrections="linearized"; run propagator_interference separately'
            )
        if term == 'propagator_interference' and eft.get('propagator_corrections') == 'excluded':
            raise UnsupportedCards(
                'contribution="propagator_interference" requires linearized propagator corrections and '
                'cannot be combined with propagator_corrections="excluded"'
            )
        orders = REFERENCE_SELECTORS[term].copy()
    elif prediction in COMBINED_NP_CAPS and not term:
        if eft.get('propagator_corrections') == 'linearized':
            raise UnsupportedCards('Combined NP limits cannot truncate independent NPprop insertions')
        orders = {'NP': (1, 'cap'), 'NP^2': (COMBINED_NP_CAPS[prediction], 'cap')}
    else:
        raise UnsupportedCards('EFT contribution uses extended order semantics')
    collection = simulation_model_query(sim.get('model', {})).collection
    shared = {k: v for k, v in orders.items() if k in ('NP', 'NPprop') and v[0] == 0}
    if eft.get('propagator_corrections') == 'excluded':
        shared['NPprop'] = (0, 'cap')
    if eft.get('sm_higgs_loop_vertices') == 'excluded' or decays and term == 'sm':
        shared['SMHLOOP'] = (0, 'cap')
    if collection == 'builtin':
        orders, shared = {}, {}
    elif decays and prediction == 'sm_plus_linear_and_dim6_squared':
        if not all(d.selectors.get('NP') in {(0, 'cap'), (0, 'exact')} for d in all_decays(decays)):
            raise UnsupportedCards(
                'EFT insertion placement in an explicit decay chain is unspecified; '
                'write NP=0 explicitly on each SM-only decay clause or defer to the general Card Agent'
            )
        del orders['NP^2']
        if eft.get('propagator_corrections') in (None, 'excluded'):
            shared['NPprop'] = (0, 'cap')
        if eft.get('sm_higgs_loop_vertices', 'excluded') == 'excluded':
            shared['SMHLOOP'] = (0, 'cap')
    elif decays and term != 'sm':
        raise UnsupportedCards('EFT insertion placement in an explicit decay chain')
    for name in ('qcd', 'qed'):
        order = normalize_production_order(production.get(name + '_order'))
        if order is not None:
            orders[name.upper()] = order['value'], ('exact' if order['mode'] == 'exact' else 'cap')
    has_explicit_order = bool(orders or head.selectors)
    for name in ('qcd', 'qed'):
        order = normalize_production_order(production.get(name + '_order'))
        if order is None and collection in ('builtin', 'official') and name + '_order' in production:
            max_order = len(head.initial_state) + len(head.final_state) - 2 if collection == 'builtin' else 99
            explicit = head.selectors.get(name.upper())
            if explicit and (explicit[1] != 'cap' or explicit[0] < max_order):
                raise UnsupportedCards(f'Explicit {name.upper()} selector on an unrestricted order')
            if collection == 'builtin' and explicit is None and not has_explicit_order:
                # In built-in SM, every tree vertex has order <= valence - 2, so no tree
                # amplitude exceeds N_external - 2. Writing this bounded cap when no other
                # coupling order is specified disables MG5's lowest-weighted-order default.
                # When another explicit order is already present, MG5 leaves the absent axis
                # at the model limit without needing a synthetic cap.
                if max_order < 1:
                    raise UnsupportedCards(f'Unrestricted SM tree cap out of bounded range ({max_order})')
                orders[name.upper()] = (max_order, 'cap')

    def render(clause, required):
        """Render the native process card from the confirmed simulation configuration."""
        if decays and (has_squared_decay_order(clause.selectors) or has_squared_decay_order(required)):
            raise UnsupportedCards(DECAY_ORDER_ERROR)
        chosen = dict(clause.selectors)
        for name, rule in required.items():
            if name in chosen:
                previous = chosen[name]
                if previous != rule and not (previous[0] == rule[0] == 0):
                    raise UnsupportedCards(f'Conflicting order for {name} in {clause}')
            else:
                chosen[name] = rule
        tokens = [' '.join(clause.initial_state), '>', ' '.join(clause.final_state)]
        if clause.qualifiers:
            tokens.append(clause.qualifiers)
        for name, (value, mode) in chosen.items():
            operator = '==' if mode == 'exact' else '='
            if decays and name == 'NP' and value == 1:
                operator = '<='
            if decays and value == 0:
                # Nonnegative amplitude orders have the same zero cap and exact zero.
                operator = '='
            tokens.append(f'{name}{operator}{value}')
        text = ' '.join(tokens)
        if clause.children:
            text = '(' + ', '.join([text, *(render(child, required) for child in clause.children)]) + ')'
        return text

    decay_orders = dict(shared) if collection != 'builtin' else {}
    expression = ', '.join([render(head, {**orders, **shared}), *(render(d, decay_orders) for d in decays)])
    commands = [f"define {name} = {' '.join(members)}" for name, members in aliases.items()]
    commands.append(command + ' ' + expression)
    if sim.get('generation', {}).get('reverse_beams'):
        if len(head.initial_state) != 2:
            raise UnsupportedCards('Beam reversal requires a two-beam collision')
        mirror_key = (head.initial_state[::-1], tuple(sorted(head.final_state)), head.qualifiers,
                      tuple(sorted(head.selectors.items())), tuple(clause_key(d) for d in decays))
        if head.initial_state[0] != head.initial_state[1] and mirror_key not in existing:
            commands.append('add process ' + ' '.join(reversed(head.initial_state)) + ' >' + expression.split('>',1)[1])
    return commands, decays


def run_card_text(generation, production, decays):
    """Apply confirmed generation settings to the exported MadGraph run card."""
    pdf = generation['pdf']
    if generation.keys() - {'nevents', 'seed', 'beam_types', 'beam_energies_GeV', 'pdf', 'cuts', 'reverse_beams', 'cut_decays'}:
        raise UnsupportedCards('Additional generation settings')
    if production.keys() - {'qcd_order', 'qed_order', 'maxjetflavor', 'bwcutoff', 'me_frame',
                            'renormalization_scale_GeV', 'factorization_scale_GeV', 'dynamical_scale_choice'}:
        raise UnsupportedCards('Additional production settings')
    lhaid = pdf.get('set_id') if pdf['label'] == 'lhapdf' else BUILTIN_PDF_SET_IDS.get(pdf['label'], pdf.get('set_id'))
    values = {'nevents': generation['nevents'], 'iseed': generation['seed'],
              'lpp1': generation['beam_types'][0], 'lpp2': generation['beam_types'][1],
              'ebeam1': generation['beam_energies_GeV'][0], 'ebeam2': generation['beam_energies_GeV'][1],
              'pdlabel': pdf['label'], **({'lhaid': lhaid} if lhaid is not None else {})}
    values.update({k: production[k] for k in ('bwcutoff', 'maxjetflavor', 'me_frame') if k in production})
    if 'renormalization_scale_GeV' in production:
        mu = production['renormalization_scale_GeV']
        values['fixed_ren_scale'] = mu is not None
        if mu is not None:
            values['scale'] = mu
    if 'factorization_scale_GeV' in production:
        mu = production['factorization_scale_GeV']
        values['fixed_fac_scale'] = mu is not None
        if mu is not None:
            values.update(dsqrt_q2fact1=mu, dsqrt_q2fact2=mu)
    if 'dynamical_scale_choice' in production and (production.get('renormalization_scale_GeV') is None
                                                  or production.get('factorization_scale_GeV') is None):
        values['dynamical_scale_choice'] = production['dynamical_scale_choice']
    assigned = set()
    for cut in generation.get('cuts') or []:
        observable = cut['observable']
        if observable == BOSON_PT:
            continue  # The workflow installs the confirmed hook before launch.
        if observable not in CUT_FIELDS:
            raise UnsupportedCards('Unmapped native observable ' + observable)
        fields = CUT_FIELDS[observable]
        if assigned.intersection(fields):
            raise UnsupportedCards('Several cuts share native fields')
        assigned.update(fields)
        for field, bound in zip(fields, ('minimum', 'maximum')):
            if cut.get(bound) is not None:
                values[field] = cut[bound]
    if type(generation.get('cut_decays')) is bool:
        values['cut_decays'] = generation['cut_decays']
    else:
        required = decay_cut_required(decays, generation.get('cuts') or [], production.get('maxjetflavor', 4))
        if required is None:
            raise UnsupportedCards('A decay alias needs native-cut coverage review')
        if required:
            values['cut_decays'] = True
    template = Path(__file__).with_name('templates').joinpath('run_card.dat').read_text()
    def assignment(key, value):
        """Render a value for a native card assignment."""
        if type(value) is bool:
            value = '.true.' if value else '.false.'
        if isinstance(value, list):
            value = ', '.join(map(str, value))
        return f'{value} = {key}'
    lines = []
    for line in template.splitlines():
        key = line.split('!', 1)[0].rpartition('=')[-1].strip()
        lines.append(assignment(key, values.pop(key)) if key in values else line)
    lines.extend(assignment(k, v) for k, v in values.items())
    text = '\n'.join(lines) + '\n'
    read_run_card(text)
    return text


def parameter_text(native, catalog, sim):
    """Apply confirmed model inputs to the native parameter card."""
    eft = sim.get('eft') or {}
    cutoff = eft.get('cutoff_GeV')
    if cutoff is None and 'LambdaSMEFT' in catalog['parameters']:
        cutoff = catalog['parameters']['LambdaSMEFT']['ufo_default']
    names = {**reference_sm_inputs(catalog, (sim.get('model') or {}).get('restriction')), **(sim.get('sm_inputs') or {}),
             **dict.fromkeys(coefficient_names(catalog), 0), **(eft.get('coefficients') or {}),
             **({'LambdaSMEFT': cutoff} if 'LambdaSMEFT' in catalog['parameters'] else {})}
    if (eft.get('contribution') == 'propagator_interference' or eft.get('propagator_corrections') == 'linearized'
            or any(point.get('contribution') == 'propagator_interference' for point in sim.get('reweighting', []))):
        if 'linearPropCorrections' not in catalog['parameters']:
            raise UnsupportedCards('The selected model has no linearPropCorrections switch')
        names['linearPropCorrections'] = 1.0
    if eft.get('width_policy') == 'auto':
        from nsbi_agent.physics.widths import decayed_resonance_parameters
        for wname, _ in decayed_resonance_parameters(sim.get('process')):
            if wname in catalog['parameters'] and wname not in (sim.get('sm_inputs') or {}):
                names[wname] = 'Auto'
    for wname, wval in list(names.items()):
        if isinstance(wval, str) and wval.strip().lower() == 'auto':
            names[wname] = 'Auto'
    expected = {}
    for name, value in names.items():
        row = catalog['parameters'][name]
        expected[row['block'], tuple(row['code'])] = value
    allow_auto = any(v == 'Auto' for v in expected.values())
    original = parse_lha(native, allow_auto=allow_auto)
    restriction = restriction_rows(catalog, sim.get('model', {}).get('restriction'))
    for coord, value in expected.items():
        if restriction.get(coord) in (0, 1) and restriction[coord] != value:
            raise UnsupportedCards(f'Requested value conflicts with fixed restriction coordinate {coord}')
    for coord in expected.keys() - original:
        if expected[coord] in (0, 1) and restriction.get(coord) == expected[coord]:
            del expected[coord]
    if expected.keys() - original.keys():
        raise UnsupportedCards('The export omits a requested SLHA coordinate')
    required = {coord: value for coord, value in expected.items() if original[coord] != value}
    block = None
    lines = []
    for line in native.splitlines():
        content, marker, comment = line.partition('#')
        fields = content.split()
        key = None
        if fields:
            head = fields[0].upper()
            if head == 'BLOCK':
                block = fields[1].upper()
            elif head == 'DECAY':
                key, block = ('DECAY', (int(fields[1]),)), None
            elif block and block != 'QNUMBERS':
                key = block, tuple(map(int, fields[:-1]))
        if key in required:
            fields[-1] = str(required[key])
            line = '  ' + ' '.join(fields) + ' ' + marker + comment
        lines.append(line)
    text = '\n'.join(lines) + '\n'
    if parse_lha(text, allow_auto=allow_auto) != {**original, **expected}:
        raise UnsupportedCards('Cannot round-trip all native parameter coordinates')
    return text


def prepare_confirmed(request, attempt, *, hard_survey=0):
    """Export a supported confirmed LO request with native cards and a launch proposal.

    Unsupported settings defer to the general card-authoring path. A native
    no-diagram diagnostic can return the request to planning for correction.
    """
    sim, production = request['simulation'], request.get('production') or {}
    eft, model = sim.get('eft') or {}, sim.get('model') or {}
    if (sim.keys() - {'process', 'generation', 'stage', 'shower', 'model', 'eft', 'sm_inputs', 'reweighting'}
            or sim.get('stage', 'parton') not in ('parton', 'particle') or sim.get('reweighting')
            or (simulation_model_query(model).collection == 'tutorial' and model.get('restriction') not in ('full', 'default'))
            or eft.get('coefficient_policy', 'zero_then_set') != 'zero_then_set'
            or eft.get('width_policy', 'fixed_ufo_defaults') not in ('fixed_ufo_defaults', 'explicit_overrides', 'auto')
            or eft.get('varying_coefficients') or eft.keys() - {
                'contribution', 'prediction', 'cutoff_GeV', 'width_policy', 'coefficients', 'coefficient_policy',
                'varying_coefficients', 'sm_higgs_loop_vertices', 'propagator_corrections'}):
        raise UnsupportedCards('Configuration needs the general Card Agent')
    commands, decays = process_commands(sim, production)
    first = next(line for line in commands if line.startswith('generate '))[9:].split('>',1)[0].split()
    if len(first) != 2:
        raise UnsupportedCards('Standalone decay generation')
    if any(cut.get('observable') == 'dilepton_pt' for cut in (sim.get('generation') or {}).get('cuts') or []):
        aliases = process_aliases(sim['process'])
        for ch in process_channels(sim['process']):
            legs = external_legs(ch)
            if legs is None:
                raise UnsupportedCards('dilepton_pt requires unambiguous external legs for native ptll')
            ok, _ = dilepton_pt_slot_check(legs[1], aliases)
            if not ok:
                raise UnsupportedCards(
                    'Native ptllmin/ptllmax applies to l-nu and nu-nu pairs and skips opposite-flavor or '
                    'pure-jet subprocesses; use a custom cut hook instead of native dilepton_pt for this process'
                )
    run = run_card_text(sim['generation'], production, decays)
    if hard_survey:
        if hard_survey not in (1, 2):
            raise UnsupportedCards('Unsupported MadGraph integration effort')
        # MG5 expands its complete PSOPTIM block when any one field is explicit.
        # Pin the other numerical defaults before the operator reviews the card.
        run += (f'{hard_survey} = hard_survey\n0 = job_strategy\n-1.0 = tmin_for_channel\n'
                '-1 = survey_splitting\n2 = survey_nchannel_per_job\n-1 = refine_evt_by_job\n'
                '-O = global_flag\n = aloha_flag\n = matrix_flag\n')
    result = export_process(model, commands, attempt, 'native_lo')
    fill_parameter_card(Path(result['artifacts']['param_card']), sim)
    Path(result['artifacts']['run_card']).write_text(run)
    return result


def fill_parameter_card(param, sim):
    """Apply the selected model inputs and model-bound cuts to either native export path."""
    query = simulation_model_query(sim['model'])
    identity = select_identity(query)
    catalog, _ = load_catalog(identity['model_id'], identity['version'], query.collection)
    default = param.with_name('param_card_default.dat')
    param.write_text(parameter_text((default if default.is_file() else param).read_text(), catalog, sim))
    if any(cut.get('observable') == BOSON_PT for cut in sim.get('generation', {}).get('cuts', [])):
        install_boson_pt_hook({'simulation': sim}, param.parent.parent, {**identity, 'collection': query.collection})


def export_process(model, commands, attempt, directory):
    """Export the native process directory and classify errors before event generation."""
    if (not isinstance(directory, str) or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_-]*', directory)
            or directory in {'auto', 'madevent', 'standalone', 'standalone_msP', 'standalone_msF', 'matrix',
                             'standalone_rw', 'madweight', 'standalone_cpp', 'pythia8', 'aloha', 'matchbox_cpp', 'matchbox'}):
        raise UnsupportedCards('Expected a single safe output directory name')
    if (not isinstance(commands, list) or not commands
            or not any(isinstance(line, str) and line.startswith('generate ') for line in commands)
            or any(not isinstance(line, str) or not re.fullmatch(
                r'(?:define|generate|add process) [A-Za-z0-9_~+.,(){}=^<>@/|$:\[\] *-]+', line)
                   for line in commands)):
        raise UnsupportedCards('Supply single-line define, generate and add process commands only')
    for line in commands:
        if line.startswith(('generate ', 'add process ')) and ',' in re.sub(r'\{[^{}]*\}', '', line):
            if any(axis.endswith('^2') or op == '==' for axis, op, _ in ORDER_SELECTOR.findall(line)):
                raise UnsupportedCards(DECAY_ORDER_ERROR + '; write an exact zero amplitude order as =0')
    restriction = model.get('restriction') or ''
    if not re.fullmatch(r'[A-Za-z0-9_]*', restriction):
        raise UnsupportedCards('Invalid UFO restriction label')
    suffix = '-' + restriction if restriction else ''
    query = simulation_model_query(model)
    identity = select_identity(query)
    mid, version = identity['model_id'], identity['version']
    registry = 'official_registry.json' if query.collection == 'official' else 'registry.json'
    local = inspect_local_model(mid, version, registry_name=registry)
    if restriction and restriction != 'full' and f'restrict_{restriction}.dat' not in local['files']:
        raise UnsupportedCards(f'Unknown installed restriction: {restriction}')
    if shlex.quote(local['ufo_path']) != local['ufo_path']:
        raise UnsupportedCards('The UFO import path contains whitespace or shell metacharacters')
    if query.collection == 'builtin' and restriction == 'default':
        suffix = ''
    process_dir = attempt / directory
    if process_dir.exists():
        raise UnsupportedCards('An earlier export already exists in this attempt')
    attempt.mkdir(parents=True, exist_ok=True)
    source = attempt / 'confirmed.mg5'
    source.write_text('\n'.join(['import model ' + local['ufo_path'] + suffix, *commands,
                                 'output ' + directory]) + '\n')
    log = attempt / 'confirmed-export.log'
    # MG5 also interpolates its absolute -f argument and export root internally.
    # Stage the relocatable LO tree when the physical cwd needs shell quoting.
    cwd = str(attempt.resolve())
    staging = TemporaryDirectory(prefix='mg5_') if shlex.quote(cwd) != cwd else nullcontext(cwd)
    with staging as work, log.open('w') as stream:
        if shlex.quote(work) != work:
            raise UnsupportedCards('MG5 needs a temporary directory with a shell-safe path')
        if work != cwd:
            shutil.copyfile(source, Path(work) / source.name)
        result = subprocess.run(['bash', str(PROJECT_ROOT / 'scripts/mg5.sh'), '-f', source.name],
                                cwd=work, stdout=stream, stderr=subprocess.STDOUT, timeout=1800)
        if work != cwd and (Path(work) / directory).is_dir():
            shutil.move(Path(work) / directory, process_dir)
    cards = process_dir / 'Cards'
    native = cards / 'proc_card_mg5.dat'
    param = cards / 'param_card.dat'
    default = cards / 'param_card_default.dat'
    if result.returncode or not (native.is_file() and (default.is_file() or param.is_file())):
        diagnostic = log.read_text(errors='replace')
        if re.search(r'NoDiagramException|No amplitudes generated', diagnostic, re.I):
            raise NoDiagrams(commands[-1] + '\n' + diagnostic[-1800:])
        raise UnsupportedCards('Native LO export failed; inspect ' + str(log))
    if not param.exists():
        param.write_bytes(default.read_bytes())
    script = attempt / 'launch_confirmed.sh'
    script.write_text('#!/usr/bin/env bash\nexec bash ' + shlex.quote(str(PROJECT_ROOT / 'scripts/mg5_run.sh'))
                      + ' ' + shlex.quote(str(process_dir)) + ' -f\n')
    return {'artifacts': {'process_card': str(native), 'param_card': str(param), 'run_card': str(cards/'run_card.dat')},
            'proposed_job': {'cwd': str(process_dir), 'script': str(script), 'expected_outputs': [str(process_dir/'Events')]},
            'summary': 'Prepared the confirmed LO process, parameters and run settings using the native export.'}
