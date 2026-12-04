"""Tool 3: compare actual cards and recorded configuration with the request."""
import json
import math
from pathlib import Path

from nsbi_agent.backend import backend_info
from nsbi_agent.checkers.contracts import CardValidationRequest, Report
from nsbi_agent.checkers.gate2_spec import validate_spec
from nsbi_agent.checkers.gate3_card_rules import (
    CUT_FIELDS, OPTIONAL_CUT_FIELDS, check_cuts, check_model_source, check_process, check_run,
    native_cut_matches, process_records,
)
from nsbi_agent.models.catalog import load_catalog, particle_parameter_sources
from nsbi_agent.models.store import inspect_local_model
from nsbi_agent.physics.boson_cuts import match_card_targets, render_boson_pt_hook, selected_particles
from nsbi_agent.physics.orders import normalize_production_order
from nsbi_agent.physics.readers import (
    DATA, UnsupportedSyntax, banner_sections, parse_lha, read_file, read_run_card,
)


def matches_sm_top_pair_scope(spec):
    model, production = spec['model'], spec['production']
    simulation = spec['original_request']['simulation']
    process = spec.get('process') or {}
    proton = process.get('multiparticles', {}).get('p', [])
    qcd = normalize_production_order(production.get('qcd_order'))
    qed = normalize_production_order(production.get('qed_order'))
    return (model['model_id'] == 'SMEFTsim_U35_MwScheme_UFO'
            and model['collection'] == 'official' and model['version'] == '3.0.2'
            and simulation.get('model', {}).get('restriction') == 'full'
            and simulation.get('stage') in ('parton', 'particle')
            and spec['generation'].get('beam_types') == [1, 1]
            and process.get('initial_state') == ['p', 'p']
            and sorted(process.get('final_state') or []) == ['t', 't~']
            and sorted(proton) == sorted('g u c d s b u~ c~ d~ s~ b~'.split())
            and qcd is not None and qcd['value'] == 2 and qed is not None and qed['value'] == 0
            and spec['baseline']['contribution'] == 'sm'
            and not simulation.get('eft', {}).get('varying_coefficients')
            and not spec['reweighting'])


def _parse_qnumbers(text: str) -> dict[int, dict[int, int | float]]:
    """Parse SLHA BLOCK QNUMBERS <pdg> sections into {pdg: {index: value}}."""
    result: dict[int, dict[int, int | float]] = {}
    current: int | None = None
    for raw_line in text.splitlines():
        body = raw_line.split('#', 1)[0].strip()
        if not body:
            continue
        fields = body.split()
        head = fields[0].upper()
        if head == 'BLOCK':
            if len(fields) >= 3 and fields[1].upper() == 'QNUMBERS':
                try:
                    current = int(fields[2])
                    result.setdefault(current, {})
                except ValueError:
                    current = None
            else:
                current = None
        elif head == 'DECAY':
            current = None
        elif current is not None and len(fields) >= 2:
            try:
                key = int(fields[0])
                raw_val = fields[1].lower().replace('d', 'e')
                num = float(raw_val)
                result[current][key] = int(num) if num.is_integer() else num
            except ValueError:
                continue
    return result


def check_native_slha_inventory(report, param_card_path: str, actual_text: str, actual_lha: dict,
                                *, banner_path: str | None = None) -> None:
    """Verify that param_card.dat preserves the exact SLHA coordinate and QNUMBERS inventory of param_card_default.dat."""
    candidates = [Path(param_card_path).with_name('param_card_default.dat')]
    if banner_path:
        events_dir = Path(banner_path).parent.parent
        if events_dir.name == 'Events':
            candidates.append(events_dir.parent / 'Cards' / 'param_card_default.dat')
    default_path = next(
        (cand for cand in candidates
         if cand.is_file() and not cand.is_symlink() and cand.resolve() != Path(param_card_path).resolve()),
        None,
    )
    if default_path is None:
        return
    try:
        default_text, _ = read_file(str(default_path))
        default_lha = parse_lha(default_text)
    except (OSError, ValueError, UnsupportedSyntax):
        return
    added = sorted(actual_lha.keys() - default_lha.keys())
    missing = sorted(default_lha.keys() - actual_lha.keys())
    inventory_ok = not (added or missing)
    inventory_detail = (
        'matches param_card_default.dat'
        if inventory_ok
        else {
            'added': [f'{block} {list(code)}' for block, code in added[:12]],
            'missing': [f'{block} {list(code)}' for block, code in missing[:12]],
        }
    )
    report.check(
        'param_card.native_slha_inventory',
        inventory_ok,
        'exact SLHA block/coordinate inventory of Cards/param_card_default.dat '
        '(copy param_card_default.dat and edit only existing numeric values in place; '
        'do not add, remove, or rewrite SLHA blocks or restricted zero entries)',
        inventory_detail,
        'SLHA_INVENTORY_MISMATCH',
    )
    actual_qn = _parse_qnumbers(actual_text)
    default_qn = _parse_qnumbers(default_text)
    qn_ok = actual_qn == default_qn
    qn_detail = (
        'unchanged'
        if qn_ok
        else {'changed_pdgs': sorted(k for k in (actual_qn.keys() | default_qn.keys()) if actual_qn.get(k) != default_qn.get(k))}
    )
    report.check(
        'param_card.qnumbers',
        qn_ok,
        'unchanged native QNUMBERS blocks from Cards/param_card_default.dat',
        qn_detail,
        'QNUMBERS_MISMATCH',
    )


def check_extra_parameter_rows(report, actual_lha, actual, parameters, restriction_rows, verified_ufo,
                               *, sm_top_pair=False, builtin_sm=False):
    known = {(row['block'], tuple(row['code'])) for row in parameters.values()}
    extras = actual_lha.keys() - known
    if not extras:
        return
    sources = (particle_parameter_sources((verified_ufo / 'parameters.py').read_text(),
                                          (verified_ufo / 'particles.py').read_text())
               if verified_ufo is not None else {})
    for coord in sorted(extras):
        source = sources.get(coord)
        default = source
        if isinstance(source, str):
            row = parameters.get(source)
            if row is not None:
                reference = row['ufo_default']
                parent = row['block'], tuple(row['code'])
                default = reference if (actual.get(source) == reference
                                        and restriction_rows.get(parent, reference) == reference) else None
            else:
                default = None
        value = actual_lha[coord]
        if builtin_sm and coord == ('MASS', (24,)) and all(k in actual for k in ('MZ', 'aEWM1', 'Gf')):
            mz, inverse_alpha, gf = (actual[k] for k in ('MZ', 'aEWM1', 'Gf'))
            mw = math.sqrt(mz**2 / 2 + math.sqrt(mz**4 / 4 - math.pi * mz**2 / (inverse_alpha * gf * math.sqrt(2))))
            report.check('param_card.derived_MW', value in (mw, float(f'{mw:e}')), mw, value)
            continue
        # This verified LO process excludes the NPprop vertices of the auxiliary t1.
        if sm_top_pair and coord == ('MASS', (9000007,)) and source == 'MT':
            allowed = (actual['MT'], parameters['MT']['ufo_default'])
            if value in allowed:
                report.check('param_card.inactive_top_auxiliary_mass', True, allowed, value)
                continue
        # The native writer formats dependent mass and width rows with %e.
        if default is not None and restriction_rows.get(coord, default) == default and value in (default, float(f'{default:e}')):
            report.check('param_card.default_coordinate', True, default, value)
        else:
            report.unknown('param_card.coordinate', coord)


def validate_cards(request: CardValidationRequest):
    """Compare supplied native cards and evidence with the prepared request and report unresolved settings."""
    # Re-run Gate 2 on the supplied request first so card checks always compare against
    # an authoritative, fingerprint-bound physics specification.
    report = Report('validate_cards')
    prepared = validate_spec(request.request)
    report.checks.extend(prepared.checks)
    report.errors.extend(prepared.errors)
    report.reviews.update({item['topic']: item for item in prepared.data.get('review_items', [])})
    report.agent_fields.extend(prepared.data.get('agent_fields', []))
    data = {'tool_number': 3, 'intent_sha256': prepared.data['intent_sha256'], 'phase': request.phase,
            'spec_status': prepared.status,
            'backend_rules_version': request.backend_version,
            'backend_version_source': 'request.backend_version',
            'scope': 'Model source, card parameters, process orders and recorded configuration.'}
    if request.expected_intent_sha256:
        report.check('intent.sha256', request.expected_intent_sha256 == data['intent_sha256'],
                     request.expected_intent_sha256, data['intent_sha256'], 'INTENT_CHANGED')
    evidence, texts = [], {}
    for role, name in request.artifacts.model_dump(exclude_none=True).items():
        try:
            texts[role], digest = read_file(name)
            evidence.append({'role': role, 'path': name, 'sha256': digest})
        except (OSError, ValueError, UnicodeError, RuntimeError) as error:
            report.check('file.' + role, False, 'readable regular absolute file without symlinks', error, 'INVALID_EVIDENCE')
    if report.errors or 'model' not in prepared.data:
        return report.result(data, evidence)
    if request.request.simulation.get('eft', {}).get('coefficient_policy', 'zero_then_set') != 'zero_then_set':
        report.unknown('param_card.coefficient_policy', request.request.simulation['eft']['coefficient_policy'], 'Resolve the coefficient policy before comparing values')
        return report.result(data, evidence)
    if request.backend_version != '2.9.27':
        report.unknown('backend.semantic_rules', request.backend_version, 'Compare native card semantics for this backend version')
        return report.result(data, evidence)
    try:
        model = prepared.data['model']
        catalog, _ = load_catalog(model['model_id'], model['version'], model['collection'])
        local = (inspect_local_model(model['model_id'], model['version'], registry_name='official_registry.json')
                 if model['collection'] == 'official' else inspect_local_model(model['model_id'], model['version'], catalog['provenance'].get('files')))
        imports = check_process(report, texts['process_card'], prepared.data, request.request.production)
        selected = request.request.simulation.get('model', {})
        requested_restriction = selected.get('restriction')
        if model['collection'] == 'builtin' and requested_restriction is None:
            requested_restriction = 'default'
        restriction, source_verified = check_model_source(report, imports, local, evidence, requested_restriction)
        restriction_rows = parse_lha(restriction) if restriction else {}
        actual_lha = parse_lha(texts['param_card'])
        check_native_slha_inventory(
            report, request.artifacts.param_card, texts['param_card'], actual_lha,
            banner_path=request.artifacts.banner if request.phase == 'run_record' else None,
        )
        actual = {name: actual_lha[(row['block'], tuple(row['code']))] for name, row in catalog['parameters'].items()
                  if (row['block'], tuple(row['code'])) in actual_lha}
        expected = {**prepared.data['sm_inputs'], **prepared.data['baseline']['coefficients'],
                    **({'LambdaSMEFT': prepared.data['cutoff_GeV']} if 'LambdaSMEFT' in catalog['parameters'] else {})}
        eft = request.request.simulation.get('eft', {})
        uses_prop = (prepared.data['baseline']['contribution'] == 'propagator_interference'
                     or eft.get('propagator_corrections') == 'linearized'
                     or any(p['contribution'] == 'propagator_interference' for p in prepared.data['reweighting']))
        if uses_prop:
            expected['linearPropCorrections'] = 1.0
        fixed_inputs = {}
        for name, value in expected.items():
            if name not in actual and model['collection'] in ('builtin', 'official') and source_verified and value in (0, 1):
                row = catalog['parameters'][name]
                if restriction_rows.get((row['block'], tuple(row['code']))) == value:
                    fixed_inputs[name] = value
                    continue
            if name not in actual:
                report.unknown('param_card.' + name, 'parameter absent', 'Read the evaluated restricted card')
            else:
                report.check('param_card.' + name, math.isclose(actual[name], value, rel_tol=2e-12, abs_tol=0), value, actual[name])
        sm_top_pair = (source_verified and not report.errors and 'process_card' not in report.reviews
                       and prepared.status == 'succeeded'
                       and request.expected_intent_sha256 == data['intent_sha256']
                       and not uses_prop and 'reweight_card' not in texts
                       and matches_sm_top_pair_scope(prepared.data)
                       and expected.get('MT') == actual.get('MT') == 172.5
                       and expected.get('ymt') == actual.get('ymt') == 172.5)
        check_extra_parameter_rows(report, actual_lha, actual, catalog['parameters'], restriction_rows,
                                   Path(local['ufo_path']) if source_verified else None,
                                   sm_top_pair=sm_top_pair, builtin_sm=source_verified and model['collection'] == 'builtin')
        # Check the restriction actually imported, never search for or choose a candidate.
        if restriction:
            from nsbi_agent.models.restrictions import parameter_constraints
            values = {n: restriction_rows[(r['block'], tuple(r['code']))] for n, r in catalog['parameters'].items()
                      if (r['block'], tuple(r['code'])) in restriction_rows}
            if len(values) != len(catalog['parameters']):
                report.unknown('restriction.missing_inputs', sorted(catalog['parameters'].keys() - values.keys()))
            constraints = parameter_constraints(values, catalog['parameters'])
            points = [expected, *[{**expected, **p['coefficients']} for p in prepared.data['reweighting']]]
            for name, fixed in constraints['fixed_values'].items():
                if name in eft.get('varying_coefficients', []):
                    report.check('restriction.varying.' + name, False, 'independently varied input cannot be fixed at import', fixed)
                for i, point in enumerate(points):
                    if name in point:
                        report.check(f'restriction.point.{i}.' + name, point[name] == fixed, fixed, point[name])
            groups = [{n: 1 for n in group} for group in constraints['equality_groups']] + constraints['signed_groups']
            for i, point in enumerate(points):
                for group in groups:
                    if set(group).intersection(eft.get('varying_coefficients', [])):
                        report.check('restriction.independent_variation', False, 'independently varied inputs cannot be tied', group)
                    if all(n in point for n in group):
                        report.check(f'restriction.ties.{i}.' + ','.join(group), len({point[n] * s for n, s in group.items()}) == 1, 'signed/equal imported parameters stay tied', group)
                    else:
                        report.unknown('restriction.ties', group)
        run = read_run_card(texts['run_card'])
        check_run(report, run, prepared.data)
        cut_inputs = {**fixed_inputs, **actual}
        for pdg, name in ((1, 'MD'), (2, 'MU'), (3, 'MS'), (13, 'MMU')):
            coord = 'MASS', (pdg,)
            if coord in actual_lha:
                cut_inputs[name] = actual_lha[coord]
        for binding in prepared.data.get('channels', [{}]):
            check_cuts(report, run, {**prepared.data, **binding}, cut_inputs)
        targets = prepared.data.get('boson_pt_targets')
        if targets:
            _, channels, aliases, _ = process_records(texts['process_card'])
            try:
                match_card_targets(targets, channels, prepared.data['generation']['cuts'], selected_particles(model), aliases)
            except ValueError as error:
                report.check('cuts.boson_pt_binding', False, 'actual native legs match confirmed cut targets', error)
            else:
                report.check('cuts.boson_pt_binding', True, 'actual native legs match confirmed cut targets', targets)
                # Run-record checks receive frozen cards and the live Events/<run>/ banner.
                cards = Path(request.artifacts.process_card).parent
                root = cards.parent if cards.name == 'Cards' else None
                if request.phase == 'run_record' and request.artifacts.banner:
                    events = Path(request.artifacts.banner).parent.parent
                    root = events.parent if events.name == 'Events' else None
                hook = root / 'SubProcesses/dummy_fct.f' if root else None
                if hook is None or not hook.exists():
                    report.unknown('cuts.boson_pt_hook', 'dummy_fct.f missing',
                                   'Supply the native process directory or its run banner for hook readback')
                else:
                    current, digest = read_file(str(hook))
                    evidence.append({'role': 'dummy_cuts', 'path': str(hook), 'sha256': digest})
                    stock = Path(backend_info()['path']) / 'Template/LO/SubProcesses/dummy_fct.f'
                    report.check('cuts.boson_pt_hook', current == render_boson_pt_hook(stock.read_text(), targets),
                                 'native hook with confirmed PDG legs and thresholds', digest)
        reference = json.loads((DATA / 'run_card_lo.json').read_text())
        defaults = reference['defaults']
        report.fields(run, defaults.keys(), 'run_card')
        # Additional active cuts are not made harmless by matching the requested cut subset.
        generation = prepared.data['generation']
        requested = {cut['observable'] for cut in generation.get('cuts', [])
                     if isinstance(cut.get('observable'), str)}
        covered = {name for observable, pair in CUT_FIELDS.items()
                   if observable not in OPTIONAL_CUT_FIELDS or observable in requested for name in pair}
        if 'cuts' in generation:
            missing = (set(reference['cut_parameters']) & defaults.keys()) - run.keys()
            if missing:
                report.unknown('run_card.implicit_cut_defaults', sorted(missing), 'omitted native cut defaults require generator readback')
        for name in run:
            if (name in reference['neutral_cuts'] and name not in covered | {'cut_decays'}
                    and not native_cut_matches(name, reference['neutral_cuts'][name], run[name])):
                report.unknown('run_card.additional_cut.' + name, run[name])
        if prepared.data['reweighting'] or 'reweight_card' in texts:
            report.unknown('reweighting.execution', [p['weight_id'] for p in prepared.data['reweighting']], 'Check reweight launch order and inherited state')
        if 'banner' in texts:
            sections = banner_sections(texts['banner'])
            for name, parser, expected_content in (
                ('slha', parse_lha, actual_lha), ('mgruncard', read_run_card, run),
                ('mg5proccard', process_records, process_records(texts['process_card']))):
                if name not in sections:
                    report.unknown('banner.' + name, 'section missing')
                else:
                    report.check('banner.' + name, parser(sections[name]) == expected_content,
                                 'same parsed configuration as supplied cards', 'parsed section compared')
            data['recorded_configuration_present'] = True
        elif request.phase == 'run_record':
            report.unknown('banner', 'run_record phase requires a recorded banner')
        else:
            data['recorded_configuration_present'] = False
        data['actual_parameters'] = actual
        data['actual_run_settings'] = run
    except UnsupportedSyntax as error:
        report.unknown('evidence.syntax', error)
    except (OSError, ValueError, IndexError, KeyError, TypeError, OverflowError, RuntimeError) as error:
        report.check('evidence.parse', False, 'unambiguous supported card syntax', str(error), 'EVIDENCE_PARSE_FAILED')
    return report.result(data, evidence)
