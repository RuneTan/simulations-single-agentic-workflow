"""Prepare native LO cards from an already confirmed configuration."""
import re
import shlex
import shutil
import subprocess
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from nsbi_agent.artifact_readers import parse_lha, read_run_card
from nsbi_agent.boson_cuts import BOSON_PT, install_boson_pt_hook
from nsbi_agent.card_checks import CUT_FIELDS, decay_cut_required
from nsbi_agent.catalog import builtin_restriction_rows, coefficient_names, load_catalog, reference_sm_inputs
from nsbi_agent.decay_chain import DECAY_ORDER_ERROR, ORDER_SELECTOR, has_squared_decay_order, parse_decay_chain
from nsbi_agent.model_selection import select_identity, simulation_model_query
from nsbi_agent.model_store import inspect_local_model
from nsbi_agent.order_checks import COMBINED_NP_CAPS, REFERENCE_SELECTORS, normalize_production_order
from nsbi_agent.workflow.state import PROJECT_ROOT


class UnsupportedCards(ValueError):
    """The Card Agent should handle this configuration or native export."""


class NoDiagrams(ValueError):
    """MadGraph rejected the process built from the confirmed request."""


def process_commands(sim, production):
    process, eft = sim['process'], sim['eft']
    aliases = {}
    if isinstance(process, dict):
        if process.keys() - {'initial_state', 'final_state', 'multiparticles'}:
            raise UnsupportedCards('Additional structured process settings')
        aliases = process.get('multiparticles', {})
        process = ' '.join(process['initial_state']) + ' > ' + ' '.join(process['final_state'])
    # Escaped/nested grammar and process labels retain the agent path.
    chain = parse_decay_chain(process)
    if chain is None or '@' in process or '\n' in process:
        raise UnsupportedCards('Process uses extended MadGraph syntax')
    for name, members in aliases.items():
        if not members or not all(re.fullmatch(r'[A-Za-z0-9_~+\-]+', v) for v in [name, *members]):
            raise UnsupportedCards('Multiparticle definition needs review')
    head, decays = chain
    term, prediction = eft.get('contribution'), eft.get('prediction')
    if term in REFERENCE_SELECTORS and not prediction:
        orders = REFERENCE_SELECTORS[term].copy()
    elif prediction in COMBINED_NP_CAPS and not term:
        if eft.get('propagator_corrections') == 'linearized':
            raise UnsupportedCards('Combined NP limits cannot truncate independent NPprop insertions')
        orders = {'NP': (1, 'cap'), 'NP^2': (COMBINED_NP_CAPS[prediction], 'cap')}
    else:
        raise UnsupportedCards('EFT contribution uses extended order semantics')
    shared = {k: v for k, v in orders.items() if k in ('NP', 'NPprop') and v[0] == 0}
    if eft.get('propagator_corrections') == 'excluded':
        shared['NPprop'] = (0, 'cap')
    if eft.get('sm_higgs_loop_vertices') == 'excluded':
        shared['SMHLOOP'] = (0, 'cap')
    if decays and term != 'sm':
        raise UnsupportedCards('EFT insertion placement in an explicit decay chain')
    collection = simulation_model_query(sim.get('model', {})).collection
    if collection == 'builtin':
        orders, shared = {}, {}
    for name in ('qcd', 'qed'):
        order = normalize_production_order(production.get(name + '_order'))
        if order is not None:
            orders[name.upper()] = order['value'], ('exact' if order['mode'] == 'exact' else 'cap')
        elif collection in ('builtin', 'official') and name + '_order' in production:
            if name.upper() in head.selectors or name.upper() + '^2' in head.selectors:
                raise UnsupportedCards(f'Explicit {name.upper()} selector on an unrestricted order')
            if collection == 'builtin':
                # In built-in SM, every tree vertex has order <= valence - 2, so no tree
                # amplitude exceeds N_external - 2. Writing this bounded cap disables MG5's
                # lowest-weighted-order default while staying within bounded order limits (<= 16).
                # In official SMEFTsim, explicit EFT selectors already disable that default.
                max_order = len(head.initial_state) + len(head.final_state) - 2
                if max_order < 1 or max_order > 16:
                    raise UnsupportedCards(f'Unrestricted SM tree cap out of bounded range ({max_order})')
                orders[name.upper()] = (max_order, 'cap')

    def render(clause, required):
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
        for name, (value, mode) in chosen.items():
            operator = '==' if mode == 'exact' else '='
            if decays and value == 0:
                # Nonnegative amplitude orders have the same zero cap and exact zero.
                operator = '='
            tokens.append(f'{name}{operator}{value}')
        return ' '.join(tokens)

    expression = ', '.join([render(head, {**orders, **shared}), *(render(d, shared) for d in decays)])
    commands = [f"define {name} = {' '.join(members)}" for name, members in aliases.items()]
    commands.append('generate ' + expression)
    if sim.get('generation', {}).get('reverse_beams'):
        if len(head.initial_state) != 2:
            raise UnsupportedCards('Beam reversal requires a two-beam collision')
        if head.initial_state[0] != head.initial_state[1]:
            commands.append('add process ' + ' '.join(reversed(head.initial_state)) + ' >' + expression.split('>',1)[1])
    return commands, decays


def run_card_text(generation, production, decays):
    pdf = generation['pdf']
    if generation.keys() - {'nevents', 'seed', 'beam_types', 'beam_energies_GeV', 'pdf', 'cuts', 'reverse_beams'}:
        raise UnsupportedCards('Additional generation settings')
    if production.keys() - {'qcd_order', 'qed_order', 'maxjetflavor', 'bwcutoff', 'me_frame',
                            'renormalization_scale_GeV', 'factorization_scale_GeV'}:
        raise UnsupportedCards('Additional production settings')
    values = {'nevents': generation['nevents'], 'iseed': generation['seed'],
              'lpp1': generation['beam_types'][0], 'lpp2': generation['beam_types'][1],
              'ebeam1': generation['beam_energies_GeV'][0], 'ebeam2': generation['beam_energies_GeV'][1],
              'pdlabel': pdf['label'], 'lhaid': pdf['set_id']}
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
    assigned = set()
    for cut in generation['cuts']:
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
    required = decay_cut_required(decays, generation['cuts'], production.get('maxjetflavor', 4))
    if required is None:
        raise UnsupportedCards('A decay alias needs native-cut coverage review')
    if required:
        values['cut_decays'] = True
    template = Path(__file__).with_name('templates').joinpath('run_card.dat').read_text()
    def assignment(key, value):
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
    eft = sim['eft']
    names = {**reference_sm_inputs(catalog, sim.get('model', {}).get('restriction')), **sim.get('sm_inputs', {}),
             **dict.fromkeys(coefficient_names(catalog), 0), **eft['coefficients'],
             **({'LambdaSMEFT': eft['cutoff_GeV']} if 'LambdaSMEFT' in catalog['parameters'] else {})}
    if (eft.get('contribution') == 'propagator_interference' or eft.get('propagator_corrections') == 'linearized'
            or any(point.get('contribution') == 'propagator_interference' for point in sim.get('reweighting', []))):
        if 'linearPropCorrections' not in catalog['parameters']:
            raise UnsupportedCards('The selected model has no linearPropCorrections switch')
        names['linearPropCorrections'] = 1.0
    expected = {}
    for name, value in names.items():
        row = catalog['parameters'][name]
        expected[row['block'], tuple(row['code'])] = value
    original = parse_lha(native)
    restriction = builtin_restriction_rows(catalog, sim.get('model', {}).get('restriction'))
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
    if parse_lha(text) != {**original, **expected}:
        raise UnsupportedCards('Cannot round-trip all native parameter coordinates')
    return text


def prepare_confirmed(request, attempt, *, hard_survey=0):
    sim, production = request['simulation'], request.get('production') or {}
    eft, model = sim['eft'], sim['model']
    if (sim.keys() - {'process','generation','stage','shower','model','eft','sm_inputs','reweighting'}
            or sim['stage'] not in ('parton', 'particle') or sim.get('reweighting')
            or (model.get('restriction') not in ('full', 'default')
                and not (model.get('model_id') == 'sm' and model.get('restriction') is None))
            or eft.get('coefficient_policy') != 'zero_then_set' or eft.get('width_policy') != 'fixed_ufo_defaults'
            or eft.get('varying_coefficients') or eft.keys() - {
                'contribution', 'prediction', 'cutoff_GeV', 'width_policy', 'coefficients', 'coefficient_policy',
                'varying_coefficients', 'sm_higgs_loop_vertices', 'propagator_corrections'}):
        raise UnsupportedCards('Configuration needs the general Card Agent')
    commands, decays = process_commands(sim, production)
    first = next(line for line in commands if line.startswith('generate '))[9:].split('>',1)[0].split()
    if len(first) != 2:
        raise UnsupportedCards('Standalone decay generation')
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
    # This entry point builds a native process directory without running its event generator.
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
