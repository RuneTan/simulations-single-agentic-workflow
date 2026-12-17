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
from nsbi_agent.physics.widths import check_decay_chain_widths, decayed_resonance_parameters


# Official SMEFTsim 3.0.2 auxiliary particles (z1, w1+, t1, h1) that couple only via NPprop vertices.
AUXILIARY_PROPAGATOR_PDGS = frozenset({9000005, 9000006, 9000007, 9000008})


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
                               *, inactive_auxiliary=False, builtin_sm=False):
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
        # When NPprop is excluded (uses_prop is False), SMEFTsim auxiliary propagator particles
        # (z1/w1+/t1/h1) have no active vertices; accept either the active source value or its UFO default.
        if (inactive_auxiliary and coord[0] in ('MASS', 'DECAY') and len(coord[1]) == 1
                and coord[1][0] in AUXILIARY_PROPAGATOR_PDGS
                and isinstance(source, str) and source in actual and source in parameters):
            candidates = tuple(c for c in (actual[source], parameters[source]['ufo_default'])
                               if isinstance(c, (int, float)) and not isinstance(c, bool))
            if any(value in (c, float(f'{c:e}')) or math.isclose(value, c, rel_tol=2e-6, abs_tol=1e-15) for c in candidates):
                report.check('param_card.inactive_auxiliary_parameter', True, candidates, value)
                continue
        # The native writer formats dependent mass and width rows with %e.
        if default is not None and restriction_rows.get(coord, default) == default and value in (default, float(f'{default:e}')):
            report.check('param_card.default_coordinate', True, default, value)
        else:
            report.unknown('param_card.coordinate', coord)


_QUARK_PDG_MASS_PARAM = {1: 'MD', 2: 'MU', 3: 'MS', 4: 'MC', 5: 'MB'}
_BUILTIN_5FS_PDFS = frozenset({'nn23lo', 'nn23lo1', 'nn23nlo', 'cteq6_m', 'cteq6_l', 'cteq6l1'})


def check_collinear_beam_and_flavour_scheme(report, data: dict, process_text: str, run: dict,
                                            mass_inputs: dict, model: dict, *, stage: str | None) -> None:
    """Check collinear hadron-beam parton masslessness for particle showering and record flavour-scheme notices."""
    lpp1, lpp2 = run.get('lpp1', 0), run.get('lpp2', 0)
    if abs(lpp1) != 1 and abs(lpp2) != 1:
        return
    try:
        _, channels, proc_aliases, _ = process_records(process_text)
        particles = selected_particles(model)
    except Exception as exc:
        unresolved = {'error': str(exc), 'stage': stage or 'parton'}
        data['collinear_beam_check_unresolved'] = unresolved
        report.unknown(
            'param_card.collinear_beam_parton_mass',
            unresolved,
            f'Could not resolve proc_card channels or model particles to check collinear beam-parton kinetic '
            f'masses and candidate incoming flavours: {exc}',
        )
        return
    from nsbi_agent.physics.boson_cuts import leg_pdgs, native_aliases
    from nsbi_agent.physics.polarization import split_polarization
    mb_val = mass_inputs.get('MB', 0)
    aliases = {**native_aliases(isinstance(mb_val, (int, float)) and not isinstance(mb_val, bool) and mb_val == 0),
               **proc_aliases}
    incoming_pdgs: set[int] = set()
    unresolved_legs: list[dict] = []
    had_beam_channel = False
    for ch in channels:
        lhs = ch.split('>', 1)[0].split()
        if len(lhs) != 2:
            continue
        had_beam_channel = True
        for beam_flag, tok in zip((lpp1, lpp2), lhs):
            if abs(beam_flag) != 1:
                continue
            leg = split_polarization(tok)[0].lower()
            try:
                incoming_pdgs.update(abs(code) for code in leg_pdgs(leg, aliases, particles))
            except Exception as exc:
                unresolved_legs.append({'leg': leg, 'channel': ch, 'error': str(exc)})
    if unresolved_legs:
        data['collinear_beam_unresolved_legs'] = unresolved_legs
        report.unknown(
            'param_card.collinear_beam_parton_mass',
            {'unresolved_incoming_legs': unresolved_legs, 'stage': stage or 'parton'},
            'Could not resolve one or more incoming hadron-beam leg tokens from proc_card to verify '
            'collinear beam-parton kinetic masslessness and candidate incoming flavours.',
        )
    elif not had_beam_channel and not report.errors:
        unresolved = {'error': 'no 2-to-N hadron-beam channels found in proc_card', 'stage': stage or 'parton'}
        data['collinear_beam_check_unresolved'] = unresolved
        report.unknown(
            'param_card.collinear_beam_parton_mass',
            unresolved,
            'No 2-to-N hadron-beam channels were parsed from proc_card to verify collinear beam-parton '
            'kinetic masslessness and candidate incoming flavours.',
        )
    incoming_quarks = sorted(p for p in incoming_pdgs if 1 <= p <= 5)
    massive_incoming = {}
    for pdg in sorted(incoming_pdgs):
        mname = _QUARK_PDG_MASS_PARAM.get(pdg)
        mval = mass_inputs.get(mname) if mname else None
        if isinstance(mval, (int, float)) and not isinstance(mval, bool) and float(mval) > 0.0:
            massive_incoming[mname] = float(mval)
    pdlabel = str(run.get('pdlabel', '')).strip().lower()
    if massive_incoming:
        notice = {
            'massive_incoming_partons_GeV': massive_incoming,
            'candidate_incoming_quark_pdgs': incoming_quarks,
            'basis': 'proc_card_aliases',
            'pdlabel': pdlabel,
            'stage': stage or 'parton',
        }
        data['collinear_beam_mass_notice'] = notice
        if stage == 'particle' and not report.errors:
            report.unknown(
                'param_card.collinear_beam_parton_mass',
                notice,
                f'Candidate incoming hadron-beam quarks from proc_card carry nonzero kinetic masses '
                f'{massive_incoming} GeV in param_card with collinear PDF {pdlabel!r} and Pythia 8 showering '
                f'(violating massless beam kinematics E = |pz|). Zero active incoming light-quark kinetic masses '
                f'via simulation.sm_inputs for collinear beam kinematics; separately, confirm any unspecified '
                f'physics-model baseline choices (such as zeroing light-fermion Yukawas or CKM parameters under '
                f'SMEFTsim restriction="full") with the user.',
            )
    if (isinstance(mb_val, (int, float)) and not isinstance(mb_val, bool) and float(mb_val) > 0.0
            and pdlabel in _BUILTIN_5FS_PDFS and had_beam_channel):
        excludes_incoming_b = (not unresolved_legs) and (5 not in incoming_pdgs)
        if excludes_incoming_b or run.get('maxjetflavor') == 4:
            data['flavour_scheme_notice'] = {
                'basis': 'proc_card_aliases',
                'candidate_incoming_quark_pdgs': incoming_quarks,
                'incoming_b_excluded_by_proc_card': excludes_incoming_b,
                'mb_GeV': float(mb_val),
                'maxjetflavor': run.get('maxjetflavor'),
                'pdf_label': pdlabel,
                'pdf_and_alphas_flavour_scheme': '5FS_builtin',
                'summary': (
                    f'Massive-bottom LO hard process (MB={float(mb_val):g} GeV, '
                    f'candidate_incoming_quark_pdgs={incoming_quarks}, maxjetflavor={run.get("maxjetflavor")}) '
                    f'paired with built-in 5FS PDF/alpha_s evolution ({pdlabel!r}). '
                    + (
                        'Incoming b is excluded by proc_card aliases, while PDF and alpha_s still evolve in 5FS; '
                        'do not describe this standalone setup as a full 4FS calculation (strict 4FS production '
                        'requires an nf4 LHAPDF set and matching shower setup).'
                        if excludes_incoming_b else
                        'Candidate incoming flavours from proc_card still include b (or could not be fully '
                        'resolved) while MB > 0 and maxjetflavor = 4; this is NOT a b-excluded massive-b setup.'
                    )
                ),
            }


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
        eft = request.request.simulation.get('eft', {})
        expected = {**prepared.data['sm_inputs'], **prepared.data['baseline']['coefficients'],
                    **({'LambdaSMEFT': prepared.data['cutoff_GeV']} if 'LambdaSMEFT' in catalog['parameters'] else {})}
        user_sm_inputs = request.request.simulation.get('sm_inputs') or {}
        decayed_names = {
            wname for wname, _ in decayed_resonance_parameters(request.request.simulation.get('process'))
        }
        allow_auto_card = (
            eft.get('width_policy') == 'auto' or any(v == 'Auto' for v in expected.values())
        )
        actual_lha = parse_lha(texts['param_card'], allow_auto=allow_auto_card)
        check_native_slha_inventory(
            report, request.artifacts.param_card, texts['param_card'], actual_lha,
            banner_path=request.artifacts.banner if request.phase == 'run_record' else None,
        )
        actual = {name: actual_lha[(row['block'], tuple(row['code']))] for name, row in catalog['parameters'].items()
                  if (row['block'], tuple(row['code'])) in actual_lha}
        uses_prop = (prepared.data['baseline']['contribution'] == 'propagator_interference'
                     or eft.get('propagator_corrections') == 'linearized'
                     or any(p['contribution'] == 'propagator_interference' for p in prepared.data['reweighting']))
        if uses_prop:
            expected['linearPropCorrections'] = 1.0
        fixed_inputs = {}
        auto_decay_coords = set()
        for name, value in expected.items():
            row = catalog['parameters'][name]
            coord = (row['block'], tuple(row['code']))
            is_auto_required = (
                row['block'] == 'DECAY'
                and (
                    value == 'Auto'
                    or (eft.get('width_policy') == 'auto' and name not in user_sm_inputs and name in decayed_names)
                )
            )
            is_auto_optional = (
                row['block'] == 'DECAY'
                and eft.get('width_policy') == 'auto'
                and name not in user_sm_inputs
                and not is_auto_required
            )
            if name not in actual and model['collection'] in ('builtin', 'official') and source_verified and value in (0, 1):
                if restriction_rows.get(coord) == value:
                    fixed_inputs[name] = value
                    continue
            if name not in actual:
                report.unknown('param_card.' + name, 'parameter absent', 'Read the evaluated restricted card')
            elif is_auto_required:
                auto_decay_coords.add(coord)
                if request.phase == 'configuration':
                    report.check('param_card.' + name, actual[name] == 'Auto', 'Auto', actual[name])
                else:
                    ok_run = (
                        actual[name] == 'Auto'
                        or (isinstance(actual[name], (int, float)) and not isinstance(actual[name], bool) and actual[name] >= 0)
                    )
                    report.check('param_card.' + name, ok_run,
                                 'Auto (evaluated in banner) or finite nonnegative decay width [GeV]', actual[name])
            elif is_auto_optional and actual[name] == 'Auto':
                auto_decay_coords.add(coord)
                report.check('param_card.' + name, True, 'Auto (or exact UFO default width)', actual[name])
            else:
                if not isinstance(actual[name], (int, float)) or isinstance(actual[name], bool):
                    report.check('param_card.' + name, False, value, actual[name])
                else:
                    report.check('param_card.' + name, math.isclose(actual[name], value, rel_tol=2e-12, abs_tol=0), value, actual[name])
        if not report.errors:
            check_decay_chain_widths(
                report,
                request.request.simulation.get('process'),
                actual,
                user_sm_inputs=request.request.simulation.get('sm_inputs') or {},
                width_policy=eft.get('width_policy'),
            )
        inactive_auxiliary = (source_verified and not report.errors and 'process_card' not in report.reviews
                              and prepared.status == 'succeeded'
                              and model['collection'] == 'official'
                              and request.expected_intent_sha256 == data['intent_sha256']
                              and not uses_prop and 'reweight_card' not in texts)
        check_extra_parameter_rows(report, actual_lha, actual, catalog['parameters'], restriction_rows,
                                   Path(local['ufo_path']) if source_verified else None,
                                   inactive_auxiliary=inactive_auxiliary,
                                   builtin_sm=source_verified and model['collection'] == 'builtin')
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
        for pdg, name in ((1, 'MD'), (2, 'MU'), (3, 'MS'), (4, 'MC'), (5, 'MB'), (13, 'MMU')):
            coord = 'MASS', (pdg,)
            if coord in actual_lha:
                cut_inputs[name] = actual_lha[coord]
        for binding in prepared.data.get('channels', [{}]):
            check_cuts(report, run, {**prepared.data, **binding}, cut_inputs)
        check_collinear_beam_and_flavour_scheme(
            report, data, texts['process_card'], run, cut_inputs, model,
            stage=request.request.simulation.get('stage'),
        )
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
                    parsed_section = parser(sections[name])
                    if name == 'slha' and auto_decay_coords:
                        # Banner contains MG5-evaluated finite widths for any Auto DECAY entries.
                        banner_ok = (
                            parsed_section.keys() == expected_content.keys()
                            and all(
                                (isinstance(parsed_section[k], (int, float)) and parsed_section[k] >= 0)
                                if k in auto_decay_coords and expected_content[k] == 'Auto'
                                else parsed_section[k] == expected_content[k]
                                for k in expected_content
                            )
                        )
                    else:
                        banner_ok = parsed_section == expected_content
                    report.check('banner.' + name, banner_ok,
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
