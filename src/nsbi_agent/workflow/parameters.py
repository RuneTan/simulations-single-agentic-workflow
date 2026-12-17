"""Resolve an editable simulation request before any cards are prepared."""
import math
import re
import unicodedata
from pathlib import Path

from nsbi_agent.checkers.contracts import IntentRequest, number
from nsbi_agent.checkers.gate2_spec import (
    BUILTIN_PDF_SET_IDS, CONTRIBUTIONS, CUTS, PARTON_CUTS, PREDICTIONS, flat_process,
    flat_process_field_error, reference_sm_inputs, validate_shower_options, validate_spec,
)
from nsbi_agent.models.catalog import coefficient_names, load_catalog, parameter_unit
from nsbi_agent.models.selection import select_identity, simulation_model_query
from nsbi_agent.models.store import inspect_local_model
from nsbi_agent.physics.boson_cuts import cut_identity, selected_particles
from nsbi_agent.physics.decay_chain import (
    ORDER_SELECTOR, all_decays, external_legs, parse_decay_chain, process_channels,
)
from nsbi_agent.physics.orders import normalize_production_order
from nsbi_agent.physics.polarization import production_head, split_polarization, valid_me_frame
from nsbi_agent.physics.readers import load_json, read_run_card
from nsbi_agent.workflow.shower import shower_commands
from nsbi_agent.workflow.state import json_fingerprint

# Editable simulation, production, and analysis fields surfaced to both the CLI form
# and the LLM parameter-extraction prompt. Keep descriptions concise and unambiguous.
FIELDS = {
    'simulation.process': 'MadGraph process expression (multi-channel via newline-separated lines or string list) or a JSON object with initial_state, final_state, and multiparticles. '
    'Use native helicity tags for polarization, e.g. z{0} for longitudinal and w+{T} for transverse sum.',
    'simulation.model.restriction': 'Installed restriction card name, e.g. full or default',
    'simulation.eft.terms': 'EFT contribution or prediction: ' + ', '.join(sorted(CONTRIBUTIONS | PREDICTIONS)),
    'simulation.eft.coefficients': 'Wilson coefficient overrides, e.g. {"cHW": 1}',
    'simulation.eft.cutoff_GeV': 'EFT cutoff scale Lambda (GeV)',
    'simulation.eft.propagator_corrections': 'Propagator corrections: excluded or linearized',
    'production.qcd_order': 'QCD amplitude order: nonnegative integer upper bound (MadGraph QCD=n or QCD<=n), {"mode":"exact","value":n} only for explicit QCD==n or exact-order requests, or null for unrestricted',
    'production.qed_order': 'QED amplitude order: nonnegative integer upper bound (MadGraph QED=n or QED<=n), {"mode":"exact","value":n} only for explicit QED==n or exact-order requests, or null for unrestricted',
    'simulation.generation.beam_energies_GeV': 'Per-beam energies (GeV), e.g. [6500, 6500]',
    'simulation.generation.beam_types': 'Two MadGraph lpp integers, e.g. [1, 1] for pp',
    'simulation.generation.pdf': 'PDF choice, e.g. {"label":"nn23lo1","set_id":247000} (or {"label":"lhapdf","set_id":<LHAPDF ID>}), or null without PDF',
    'simulation.generation.cuts': 'Generation cuts [{observable, minimum, maximum, unit}], or [] for neutral cuts. '
    'Use photon_pt and abs_photon_eta for photons; boson_pt uses particle to name a unique production boson. '
    'Supported observables and units: ' + ', '.join(f'{name} ({unit})' for name, unit in CUTS.items()),
    'simulation.generation.nevents': 'Number of events to generate (positive integer)',
    'simulation.generation.seed': 'Random seed (positive integer)',
    'analysis.pair_pdg_ids': 'Two distinct PDG IDs for the invariant-mass pair, e.g. [23, 25]',
    'analysis.range_GeV': 'Histogram mass range (GeV), e.g. [200, 2000]',
    'analysis.bins': 'Number of histogram bins (positive integer)',
    'analysis.observable': 'Name for the standard pair invariant-mass spectrum, e.g. m_Zh. Describe any other observable in analysis.plot_request.',
    'simulation.model.collection': 'UFO source collection: official, tutorial, or builtin',
    'simulation.model.model_id': 'UFO model identifier, e.g. sm or SMEFTsim_U35_MwScheme_UFO',
    'simulation.model.version': 'UFO version, e.g. 3.0.2',
    'simulation.model.basis': 'Operator basis, e.g. Warsaw',
    'simulation.model.flavour_scheme': 'Flavour scheme: general, U35, MFV, top, or topU3l',
    'simulation.model.ew_input_scheme': 'Electroweak input scheme: MwScheme or alphaScheme',
    'simulation.sm_inputs': 'SM input overrides, e.g. {"MT": 172.5}',
    'simulation.eft.coefficient_policy': 'Wilson coefficient policy: zero_then_set',
    'simulation.eft.varying_coefficients': 'Independently varied Wilson coefficients, e.g. ["cHW"]',
    'simulation.eft.width_policy': 'Width policy: fixed_ufo_defaults, explicit_overrides (override DECAY widths via simulation.sm_inputs), or auto (DECAY <pdg> Auto computed by MG5)',
    'simulation.eft.sm_higgs_loop_vertices': 'SM Higgs loop vertices: excluded',
    'simulation.reweighting': 'Reweighting point list [{weight_id, contribution, coefficients}]',
    'simulation.stage': 'Delivery stage: parton or particle (Pythia 8 shower and hadronization)',
    'simulation.generation.reverse_beams': 'Also generate the beam-swapped hard channel (boolean)',
    'simulation.generation.cut_decays': 'Apply generation cuts to decay products (boolean; auto by default; set false when cuts such as mmjj apply only to production jets and not hadronic decays)',
    'simulation.shower.dipole_recoil': 'Enable SpaceShower:dipoleRecoil (boolean, default false; planner/user guidance only, not auto-inferred or blocked by Gate 2/3): use for color-singlet t-channel exchange between light-quark initial-final dipoles (VBF/VBS) or when explicitly requested; keep false for 0-jet color-singlet dibosons, s-channel production, or massive-top t-channel production unless explicitly requested',
    'production.dynamical_scale_choice': 'Dynamical scale choice (integer -1, 1, 2, 3, or 4)',
    'simulation.shower.seed': 'Independent Pythia random seed in [1, 900000000]',
    'simulation.shower.decays': 'Ordered single-line per-case Pythia physics or decay overrides appended after driver defaults (e.g. resonance onMode/onIfMatch, SpaceShower:dipoleRecoil, pTmaxMatch, TauDecays); default empty list. The Pythia driver already applies the built-in standalone ATLAS A14 NNPDF23LO tune (all 19 Tune/SpaceShower/TimeShower/SigmaProcess/BeamRemnants/MultipartonInteractions/PDF/ColourReconnection/ParticleDecays/StringFragmentation lines), ISR/FSR/MPI/Hadronize, JetMatching off, and Check:epTolErr = 1e-4; omit matching built-in lines when the request uses that A14 tune (query "pythia tune" in search_manual for the exact driver list).',
    'production.renormalization_scale_GeV': 'Fixed renormalization scale mu_R (GeV), or null for dynamical scale',
    'production.factorization_scale_GeV': 'Fixed factorization scale mu_F (GeV), or null for dynamical scale',
    'production.maxjetflavor': 'Maximum quark flavour included in native jets (nonnegative integer)',
    'production.bwcutoff': 'Breit-Wigner resonance cutoff in multiples of the width',
    'production.me_frame': 'Polarization rest frame: 1-based external matrix-element leg indices (positive integer list). '
    '[1, 2] is the incoming parton-parton center-of-mass frame; all_final_state selects all final-state external legs.',
    'analysis.plot_request': 'Custom analysis/plotting specification when the observable, pairing, selection, or normalization goes beyond a standard pair invariant-mass spectrum.',
}
GENERATION = 'simulation.generation.'
MODEL = 'simulation.model.'
EFT = 'simulation.eft.'
TEMPLATES = Path(__file__).with_name('templates')
FORM_SOURCE = 'manual'
TEXT_SOURCE = 'request / clarification'
RUN_DEFAULT = 'MadGraph run_card.dat template'
MODEL_DEFAULT = 'SMEFTsim model catalog'
_ORDER_FAMILIES = {
    'production.qcd_order': r'(?:(?<![a-z])(?:qcd|strong|alpha[_ ]?s|g_s)(?![a-z])|α_?s)',
    'production.qed_order': r'(?:(?<![a-z])(?:qed|ew|electroweak|electromagnetic|alpha[_ ]?ew)(?![a-z]))',
}
ORDER_FIELDS = tuple(_ORDER_FAMILIES)
_LEVEL = r'(?:(?<![a-z])(?:lo|leading[- ]order|tree[- ]level|born[- ]level)(?![a-z]))'
_ORDER_WORD = (r'\b(?:orders?|powers?|vert(?:ex|ices)|caps?|unrestricted|uncapped)\b'
               r'|\b(?:\d+|(?:exactly|at most|up to) [\w-]+)\s+couplings?\b')
CUTS_FIELD = GENERATION + 'cuts'
CUT_BOUNDS = ('minimum', 'maximum')


def check_values(values):
    """Validate editable field names and finite JSON shared by the UI and extractor."""
    if not isinstance(values, dict):
        raise ValueError('Parameters must be a JSON object mapping field names to values.')
    unknown = values.keys() - FIELDS.keys()
    if unknown:
        raise ValueError('Unsupported parameters: ' + ', '.join(sorted(unknown)))
    json_fingerprint(values)
    return values


def selected_model(values):
    """Resolve the model identity from the current parameter values."""
    selection = {key.removeprefix(MODEL): value for key, value in values.items()
                 if key.startswith(MODEL)}
    query = simulation_model_query(selection)
    identity = select_identity(query)
    catalog, _ = load_catalog(identity['model_id'], identity['version'], query.collection)
    return {**identity, 'collection': query.collection}, catalog


def model_inputs(values):
    """List the reference inputs and effective overrides for the selected UFO."""
    _, catalog = selected_model(values)
    for path, defaults, source in (
        ('simulation.sm_inputs', reference_sm_inputs(catalog, values.get(MODEL + 'restriction')), MODEL_DEFAULT),
        (EFT + 'coefficients', dict.fromkeys(coefficient_names(catalog), 0.0), 'zero_then_set'),
    ):
        overrides = values.get(path) or {}
        for name, default in sorted(defaults.items()):
            unit = parameter_unit(name, catalog['parameters'][name])
            yield path, name, overrides.get(name, default), unit, 'override' if name in overrides else source


def _with_dimensionless_cut_units(values):
    """Normalize cut units before comparing form and extracted values."""
    cuts = values.get(CUTS_FIELD)
    if not isinstance(cuts, list):
        return values
    normalized = []
    for cut in cuts:
        observable = cut.get('observable') if isinstance(cut, dict) else None
        if (isinstance(observable, str) and CUTS.get(observable) == 'dimensionless'
                and (cut.get('unit') is None or (isinstance(cut.get('unit'), str) and not cut['unit'].strip()))):
            cut = {**cut, 'unit': CUTS[observable]}
        normalized.append(cut)
    return {**values, CUTS_FIELD: normalized}


def _order_for_comparison(value):
    """Normalize a coupling-order entry for comparison."""
    order = normalize_production_order(value)
    # On nonnegative coupling orders, the two selectors for zero select the same set.
    if order is not None and order['value'] == 0:
        return {'mode': 'max', 'value': 0}
    return order


def inherited_production_orders(prefilled, request_text, clarifications):
    """Recognize qualitative perturbative accuracy. Leave possible explicit amendments to the normal form merge."""
    def normalized(text):
        """Normalize text for the explicit coupling-order mention checks."""
        return unicodedata.normalize('NFKC', text).casefold()

    statements = [normalized(text) for text in (request_text, *(c['answer'] for c in clarifications))]
    if not any(re.search(_LEVEL, text) for text in statements):
        return set()

    def may_specify(clause, family, other):
        # A choice about a decay does not set a production order.
        """Detect whether a user statement may explicitly set this coupling order."""
        decay = r'\b(?:each|every|per|in the|for the) decay\b|\bdecay (?:order|vertex|coupling)'
        if re.search(decay, clause) and not re.search(r'\b(?:production|hard process|hard scattering)\b', clause):
            return False
        for axis, _, _ in ORDER_SELECTOR.findall(clause):
            if re.fullmatch(family, axis):
                return True
        clause = ORDER_SELECTOR.sub(' ', clause)  # Squared and other-axis selectors have their own scope.
        if re.search(rf'{family}\s*(?:[=<>≤≥^]|(?:is\s+)?(?:exactly|at most|up to|limited to)\b)', clause):
            return True
        no_level = re.sub(_LEVEL, ' ', clause)
        # Selecting a pure interaction can explicitly exclude the other one.
        if re.search(rf'(?:\bpure(?:ly)?\s+){other}|{other}[- ]only\b', no_level):
            return True
        # Remove only familiar qualitative mentions. A remaining mention can carry a user choice.
        link = r'[\s-]*(?:(?:at|in|the|pure|purely|only)\s+)*'
        qualitative = rf'{_LEVEL}{link}{family}|{family}{link}{_LEVEL}|(?:\bpure(?:ly)?\s*){family}|{family}[- ]only\b'
        residue = re.sub(qualitative, ' ', clause)
        residue = re.sub(_LEVEL, ' ', residue)
        return (re.search(family, residue) or
                (not re.search(other, residue) and re.search(_ORDER_WORD, residue)))

    clauses = []
    for text in statements:
        for sentence in re.split(r'[;!?\n]|\.(?=\s|$)', text):
            native = parse_decay_chain(sentence.strip(' `')) if '>' in sentence and ',' in sentence else None
            if native and native[1]:
                sentence = sentence.partition(',')[0]
            clauses.extend(re.split(r',|\band\s+(?=use\b|set\b|apply\b|require\b)', sentence))
    inherited = set()
    for field, family in _ORDER_FAMILIES.items():
        if field not in prefilled:
            continue
        other = next(pattern for key, pattern in _ORDER_FAMILIES.items() if key != field)
        # A short answer can refer back to the order named in the clarification question.
        answered = any(may_specify(normalized(c.get('question', '')), family, other) and
                       not re.search(_LEVEL, normalized(c['answer'])) for c in clarifications)
        if not answered and not any(may_specify(clause, family, other) for clause in clauses):
            inherited.add(field)
    return inherited


def _inverted_cut(cut):
    """Identify a cut with inconsistent lower and upper bounds."""
    lower, upper = (cut.get(bound) for bound in CUT_BOUNDS)
    return lower is not None and upper is not None and lower >= upper


def _index_cuts(cuts):
    """Index cut rows for comparison and merging."""
    if not isinstance(cuts, list):
        raise ValueError('Generation cuts must be a JSON list.')
    indexed = {}
    for index, cut in enumerate(cuts):
        observable = cut.get('observable') if isinstance(cut, dict) else None
        if not isinstance(observable, str) or not observable.strip():
            raise ValueError(f'cuts.{index}.observable must be a nonempty observable name.')
        key = cut_identity(cut)
        if key in indexed:
            raise ValueError(f'cuts.{index}.observable duplicates an existing target: {key}.')
        bounds = [cut.get(bound) for bound in CUT_BOUNDS]
        unit = CUTS.get(observable)
        if ((bounds == [None, None])
                or any(value is not None and (not number(value) or value < 0) for value in bounds)
                or _inverted_cut(cut)):
            raise ValueError(f'cuts.{index}.range has invalid bounds for {observable}.')
        if unit is not None and cut.get('unit') != unit:
            raise ValueError(f'cuts.{index}.range has an invalid unit for {observable}: expected {unit}.')
        if 'parton_scope' in cut and (observable not in PARTON_CUTS or
                                     cut['parton_scope'] not in ('native_jets', 'all_hard_partons')):
            raise ValueError(f'cuts.{index}.parton_scope is invalid for {observable}.')
        indexed[key] = cut
    return indexed


def _merge_cuts(form_cuts, text_cuts):
    """Combine form and extracted cut rows while retaining conflicts."""
    form_choice, text_choice, form_disputed, text_disputed = [], [], [], []
    for key in dict.fromkeys((*form_cuts, *text_cuts)):
        form, text = form_cuts.get(key, {}), text_cuts.get(key, {})
        left, right = {**text, **form}, {**form, **text}
        if key[1] is not None:
            left['particle'] = right['particle'] = key[1]
        for bound in CUT_BOUNDS:
            if form.get(bound) is None and bound in text:
                left[bound] = text[bound]
            if text.get(bound) is None and bound in form:
                right[bound] = form[bound]
        if _inverted_cut(left) or _inverted_cut(right):
            # If combined bounds cannot describe a valid interval, keep each source's interval selectable.
            for merged, source in ((left, form), (right, text)):
                for bound in CUT_BOUNDS:
                    merged.pop(bound, None)
                    if bound in source:
                        merged[bound] = source[bound]
        if left != right:
            form_disputed.append(left)
            text_disputed.append(right)
        form_choice.append(left)
        text_choice.append(right)
    return form_choice, text_choice, form_disputed, text_disputed


def _normalize_model_restriction(fields):
    """Normalize the model restriction in the merged parameter values."""
    raw_id = fields.get(MODEL + 'model_id')
    if not isinstance(raw_id, str) or '-' not in raw_id:
        return fields
    base, _, suffix = raw_id.rpartition('-')
    if not base or not suffix or not re.fullmatch(r'[A-Za-z0-9_]+', suffix):
        return fields
    current_restriction = fields.get(MODEL + 'restriction')
    if current_restriction not in (None, 'default', suffix):
        return fields
    probe = {k.removeprefix(MODEL): v for k, v in fields.items() if k.startswith(MODEL)}
    probe['model_id'] = base
    try:
        query = simulation_model_query(probe)
        identity = select_identity(query)
        registry = 'official_registry.json' if query.collection == 'official' else 'registry.json'
        local = inspect_local_model(identity['model_id'], identity['version'], registry_name=registry)
    except Exception:
        return fields
    allowed = (suffix == 'full' and query.collection != 'builtin') or f'restrict_{suffix}.dat' in local['files']
    if not allowed:
        return fields
    normalized = dict(fields)
    normalized[MODEL + 'model_id'] = base
    normalized[MODEL + 'restriction'] = suffix
    if base == 'sm':
        normalized.setdefault(MODEL + 'collection', 'builtin')
    return normalized


def _all_final_state_frame(raw_process):
    """Resolve symbolic 'all_final_state' me_frame even when the process includes define lines or multiple channels."""
    legs = external_legs(raw_process)
    if legs is not None:
        start = len(legs[0]) + 1
        return list(range(start, start + len(legs[1])))
    channels = process_channels(raw_process)
    if not channels:
        return None
    shapes = set()
    for channel in channels:
        ch_legs = external_legs(channel)
        if ch_legs is None:
            return None
        shapes.add((len(ch_legs[0]), len(ch_legs[1])))
    if len(shapes) != 1:
        return None
    n_in, n_out = shapes.pop()
    return list(range(n_in + 1, n_in + 1 + n_out))


def build_review(entered, extracted, kept, seed, *, check_physics=True, include_reference_inputs=False,
                 user_statements=(), inherited_orders=()):
    """Merge explicit values before resolving defaults and missing choices."""
    entered = _normalize_model_restriction(_with_dimensionless_cut_units(entered))
    extracted = _normalize_model_restriction(_with_dimensionless_cut_units(extracted))
    if 'all_final_state' in (entered.get('production.me_frame'), extracted.get('production.me_frame')):
        frame = _all_final_state_frame(entered.get('simulation.process', extracted.get('simulation.process')))
        # Resolve symbolic frames before comparing a manual list with text extraction.
        if frame is not None:
            entered, extracted = entered.copy(), extracted.copy()
            for fields in (entered, extracted):
                if fields.get('production.me_frame') == 'all_final_state':
                    fields['production.me_frame'] = frame
    values = {**extracted, **entered}
    sources = {key: TEXT_SOURCE for key in extracted}
    sources.update(dict.fromkeys(entered, FORM_SOURCE))
    conflicts, missing, errors = {}, {}, []
    if inherited_orders and 'simulation.process' not in entered and isinstance(extracted.get('simulation.process'), str):
        chain = parse_decay_chain(extracted['simulation.process'])
        if chain:
            for field in sorted(inherited_orders):
                axis = field.split('.')[1].removesuffix('_order').upper()
                selector = chain[0].selectors.get(axis)
                if selector is None:
                    continue
                value, mode = selector
                try:
                    proposed = _order_for_comparison({'mode': 'exact' if mode == 'exact' else 'max', 'value': value})
                    if proposed != _order_for_comparison(entered[field]):
                        errors.append(f'simulation.process: omit the inferred {axis} selector from the production '
                                      f'clause. Use the supplied form field {field} = {entered[field]!r}.')
                except ValueError:
                    pass  # Normal form validation reports an invalid entered value.
    for key in entered.keys() & extracted.keys():
        form_value, text_value = entered[key], extracted[key]
        if key == CUTS_FIELD:
            try:
                form_cuts, text_cuts = _index_cuts(form_value), _index_cuts(text_value)
            except ValueError as error:
                errors.append(str(error))
                continue
            if form_cuts and text_cuts:
                form_choice, text_choice, form_disputed, text_disputed = _merge_cuts(form_cuts, text_cuts)
                values[key] = form_choice
                if form_choice != form_value:
                    sources[key] = f'{FORM_SOURCE} + {TEXT_SOURCE}'
                if form_disputed:
                    token = json_fingerprint([form_disputed, text_disputed])
                    use_token = json_fingerprint(['use', form_disputed, text_disputed])
                    if kept.get(key) == use_token:
                        values[key] = text_choice
                        sources[key] = f'{FORM_SOURCE} + {TEXT_SOURCE} (text conflict adopted)'
                    elif kept.get(key) != token:
                        conflicts[key] = {'form': form_disputed, 'text': text_disputed,
                                          'token': token, 'use_token': use_token}
                continue
        if key in ORDER_FIELDS:
            try:
                if _order_for_comparison(form_value) == _order_for_comparison(text_value):
                    continue
            except ValueError:
                pass  # The form's regular validation reports malformed entries below.
        if form_value != text_value or isinstance(form_value, bool) != isinstance(text_value, bool):
            token = json_fingerprint([entered[key], extracted[key]])
            if kept.get(key) == token:
                sources[key] = f'{FORM_SOURCE} (text conflict resolved)'
            else:
                conflicts[key] = {'form': entered[key], 'text': extracted[key], 'token': token}

    def default(key, value, source):
        """Fill a missing field and record where the default came from."""
        if key not in values:
            values[key], sources[key] = value, source

    references = {}
    massless_b = False
    try:
        identity, catalog = selected_model(values)
        ref_sm = reference_sm_inputs(catalog, values.get(MODEL + 'restriction'))
        if include_reference_inputs:
            references = ref_sm
        sm_inputs_map = values.get('simulation.sm_inputs') if isinstance(values.get('simulation.sm_inputs'), dict) else {}
        massless_b = (identity.get('model_id') == 'sm'
                      and sm_inputs_map.get('MB', ref_sm.get('MB')) == 0)
        for key, value in identity.items():
            default(MODEL + key, value, MODEL_DEFAULT)
        if 'LambdaSMEFT' in catalog['parameters']:
            default(EFT + 'cutoff_GeV', catalog['parameters']['LambdaSMEFT']['ufo_default'], MODEL_DEFAULT)
        sm_inputs = values.get('simulation.sm_inputs', {})
        if isinstance(sm_inputs, dict) and not any(
            catalog['parameters'].get(name, {}).get('block') == 'DECAY' for name in sm_inputs
        ):
            default(EFT + 'width_policy', 'fixed_ufo_defaults', MODEL_DEFAULT)
    except ValueError as error:
        errors.append('model selection: ' + str(error))

    raw_process = values.get('simulation.process')
    has_command_prefix = isinstance(raw_process, str) and bool(
        re.match(r'^\s*(?:generate|add\s+process)\b', raw_process, re.IGNORECASE)
    )
    process = None if has_command_prefix else flat_process(raw_process)
    legs_flat = process['initial_state'] + process['final_state'] if process else []
    implicit_p = bool(process and 'p' in legs_flat and 'p' not in process['multiparticles'])
    implicit_j = bool(process and 'j' in legs_flat and 'j' not in process['multiparticles'])
    if include_reference_inputs or implicit_p or implicit_j:
        defining_line = next(line for line in (TEMPLATES / 'proc_card.mg5').read_text().splitlines()
                             if line.startswith('define p ='))
        p_members = defining_line.split('=', 1)[1].split()
        if massless_b:
            p_members = [*p_members, *(m for m in ('b', 'b~') if m not in p_members)]
        if implicit_p:
            process['multiparticles']['p'] = list(p_members)
            sources['simulation.process'] += ' + proc_card.mg5 p definition'
        if implicit_j:
            process['multiparticles']['j'] = list(p_members)
            if not implicit_p:
                sources['simulation.process'] += ' + proc_card.mg5 j definition'
    if process:
        values['simulation.process'] = process

    run = read_run_card((TEMPLATES / 'run_card.dat').read_text())
    incoming = process['initial_state'] if process else []
    if incoming == ['p', 'p'] or 'simulation.process' not in values:
        default(GENERATION + 'beam_types', [run['lpp1'], run['lpp2']], RUN_DEFAULT)
    if values.get(GENERATION + 'beam_types') == [1, 1]:
        default(GENERATION + 'beam_energies_GeV', [run['ebeam1'], run['ebeam2']], RUN_DEFAULT)
        default_set_id = BUILTIN_PDF_SET_IDS.get(run['pdlabel'], run['lhaid'])
        default(GENERATION + 'pdf', {'label': run['pdlabel'], 'set_id': default_set_id}, RUN_DEFAULT)
    elif values.get(GENERATION + 'beam_types') == [0, 0] or len(incoming) == 1:
        default(GENERATION + 'pdf', None, 'single-particle beam or decay, no PDF')
    default(GENERATION + 'nevents', run['nevents'], RUN_DEFAULT)
    default(GENERATION + 'seed', seed, 'generated at task creation')
    default(GENERATION + 'cuts', [], RUN_DEFAULT + ' neutral cuts')
    for name in ('maxjetflavor', 'bwcutoff'):
        default('production.' + name, run[name], RUN_DEFAULT)
    for name, switch, setting in (
        ('renormalization_scale_GeV', 'fixed_ren_scale', 'scale'),
        ('factorization_scale_GeV', 'fixed_fac_scale', 'dsqrt_q2fact1'),
    ):
        default('production.' + name, run[setting] if run[switch] else None, RUN_DEFAULT)
    default('simulation.stage', 'parton', 'default generation workflow')
    default('simulation.sm_inputs', {}, MODEL_DEFAULT + ' SM reference values')
    default('simulation.reweighting', [], 'empty reweighting list')
    default(EFT + 'coefficients', {}, 'zero_then_set (unlisted coefficients set to zero)')
    default(EFT + 'coefficient_policy', 'zero_then_set', 'default EFT parameter policy')
    default(EFT + 'varying_coefficients', [], 'empty varying-coefficient list')
    default(EFT + 'sm_higgs_loop_vertices', 'excluded', 'default card preparation policy')
    coefficients = values[EFT + 'coefficients']
    if isinstance(coefficients, dict) and not any(coefficients.values()):
        default(EFT + 'terms', 'sm', 'Wilson coefficient zero point')

    required = ['simulation.process', MODEL + 'restriction', EFT + 'terms',
                'production.qcd_order', 'production.qed_order']
    has_analysis = any(key.startswith('analysis.') for key in values)
    is_dielectron = bool(process and sorted(process['final_state']) == ['e+', 'e-'])
    if 'analysis.plot_request' not in values and has_analysis:
        required.extend(['analysis.pair_pdg_ids', 'analysis.range_GeV'])
        if is_dielectron:
            default('analysis.pair_pdg_ids', [11, -11], 'dielectron analysis template')
            pair = values['analysis.pair_pdg_ids']
            if pair in ([11, -11], [-11, 11]):
                default('analysis.range_GeV', [66.0, 116.0], 'dielectron analysis template')
                default('analysis.observable', 'm_ee', 'dielectron analysis template')
        default('analysis.observable', 'm_pair', 'pair invariant-mass analysis')
        default('analysis.bins', 10, 'standard analysis template')
    if len(incoming) != 1:
        required.extend(GENERATION + name for name in ('beam_types', 'beam_energies_GeV', 'pdf'))
    terms = values.get(EFT + 'terms')
    if isinstance(terms, str) and terms in PREDICTIONS:
        required.append(EFT + 'propagator_corrections')
    missing.update({key: FIELDS[key] for key in required if key not in values})
    eft_requested = ((isinstance(terms, str) and terms != 'sm')
                     or (isinstance(coefficients, dict) and any(coefficients.values())))
    if eft_requested and EFT + 'cutoff_GeV' not in entered and EFT + 'cutoff_GeV' not in extracted:
        missing[EFT + 'cutoff_GeV'] = 'Specify the EFT cutoff scale (GeV). Use /set to adopt the model default shown above.'

    errors.extend(_input_errors(values))
    request = _request(values)
    if check_physics and not (missing or errors or conflicts):
        result = validate_spec(IntentRequest.model_validate(request))
        errors.extend(f'{item.name}: expected {item.expected}, got {item.actual}'
                      for item in result.checks if item.status == 'fail')
        for group in result.data.get('review_items', []):
            for example in group['examples']:
                if example['item'].startswith('process.alias.') and 'definition missing' in example['value']:
                    missing['simulation.process'] = (
                        'Define all used aliases in the process multiparticles mapping.')
        if not (errors or missing):
            for process in process_channels(values['simulation.process']):
                errors.extend(_polarization_coverage(user_statements, process, identity))
                errors.extend(_requested_decay_orders(user_statements, process))
                if 'analysis.plot_request' not in values and values.get('simulation.stage') == 'parton' and (
                        'analysis.pair_pdg_ids' in entered or 'analysis.pair_pdg_ids' in extracted):
                    errors.extend(_pair_coverage(process, values['analysis.pair_pdg_ids'], identity))
    review = {'values': values, 'sources': sources, 'missing': missing, 'conflicts': conflicts,
              'errors': errors, 'request': request}
    if include_reference_inputs:
        review['reference_sm_inputs'] = references
        review['reference_p_members'] = p_members
    return review


def _pair_coverage(process, pair, model):
    """The parton-level mass template fills only pairs of status-1 particles."""
    legs = external_legs(process)
    if not legs:
        return []
    names = [split_polarization(leg)[0] for leg in legs[1]]
    try:
        particles = selected_particles(model)
    except (KeyError, OSError, RuntimeError, ValueError):
        return []
    aliases = process.get('multiparticles', {}) if isinstance(process, dict) else {}
    if not all(name in particles and name not in aliases for name in names):
        return []  # An unresolved outgoing alias may supply the selected pair.
    absent = set(pair) - {particles[name][0] for name in names}
    if absent:
        return [f'analysis.pair_pdg_ids: {sorted(absent)} absent from the explicit status-1 final state '
                f'{names}. Check the requested decay clauses in simulation.process and the analysis pair.']
    return []


def _requested_decay_orders(statements, process):
    """Check explicit common per-decay limits, including an order inherited from the preceding phrase."""
    chain = parse_decay_chain(process, nested=True)
    if not chain and not isinstance(process, dict):
        return []
    words = 'zero one two three four five six seven eight nine ten'.split()
    family = r'(QCD|QED|electroweak|strong)'
    order = r'(?:coupling\s+)?(?:powers?|orders?|vertices|vertex|couplings?)'
    pattern = (rf'(?:\b{family}\s+{order}\s*(?:,?\s*and|,)\s*)?'
               rf'\b(up to|at most|exactly)\s+(\d+|{"|".join(words)})\s+'
               rf'(?:{family}\s+(?:{order}\s+)?)?(?:in each|in every|for each|for every|per)\s+decay\b'
               rf'(?!\s+(?:of|from|to)\b)')
    for statement in reversed(statements):
        if not isinstance(statement, str):
            continue
        for sentence in reversed(re.split(r'[.;!?]', statement)):
            if re.search(r'\bdecay (?:coupling )?orders?\b.{0,32}\bunrestricted\b', sentence, re.I):
                return []
            if not re.search(r'\bdecay\b', sentence, re.I) or not re.search(r'\b(?:each|every|per)\b', sentence, re.I):
                continue
            if re.search(r'\b(?:if|unless|not|no longer|unrestricted|either|except|instead|or)\b', sentence, re.I):
                return []
            errors = []
            for earlier, bound, value, adjacent in re.findall(pattern, sentence, re.I):
                name = (adjacent or earlier).lower()
                if not name:
                    continue
                name = 'QED' if name in ('qed', 'electroweak') else 'QCD'
                n = int(value) if value.isdigit() else words.index(value.lower())
                mode = 'exact' if bound.lower() == 'exactly' else 'cap'
                if not chain or not chain[1]:
                    return [f'simulation.process: the user specified a {name} order in every decay, '
                            'but the process has no decay clauses. Put the requested decays in the process string.']
                for clause in all_decays(chain[1]):
                    got = clause.selectors.get(name)
                    if got != (n, mode) and not (n == 0 and got and got[0] == 0):
                        legs = ' '.join((*clause.initial_state, '>', *clause.final_state))
                        errors.append(f'simulation.process: the requested per-decay bound is '
                                      f'{name}{"==" if mode == "exact" else "="}{n} in {legs}; found {got}.')
            if errors or re.search(pattern, sentence, re.I):
                return errors
    return []


def _polarization_coverage(statements, process, model):
    """Check an explicit common helicity against the selected UFO's outgoing vectors."""
    for statement in reversed(statements):
        if not isinstance(statement, str) or not re.search(
                r'polariz|polaris|helicit|longitudinal|transverse(?! moment)', statement, re.I):
            continue
        match = re.search(
            r'\b(both|all)\s+(?:(\w+)\s+)?bosons?\s+(?:(?:are|must be|to be)\s+)?'
            r'(longitudinal|transverse)(?:ly)?\b(?!\s+(?:moment|energy))', statement, re.I)
        if not match or re.search(r'\b(?:not|except|either|unless|if|whether|left-handed|right-handed)\b'
                                  r'|\bor (?:transverse|longitudinal)', statement, re.I):
            break
        count, family, direction = (word.casefold() if word else '' for word in match.groups())
        head = production_head(process)
        if not head:
            break
        table = selected_particles(model)
        targets = []
        for leg in head['final_state']:
            name, tag = split_polarization(leg)
            if name not in table:
                return []
            if family in ('', 'vector') or name.rstrip('+-~') == family:
                spin = table[name][1]
                if not family and spin in (1, 5):
                    return []  # The unqualified noun also admits a non-vector boson.
                if spin == 3:
                    targets.append((leg, tag))
        required = '0' if direction == 'longitudinal' else 'T'
        if targets and (count != 'both' or len(targets) == 2):
            if any(tag != required for _, tag in targets):
                return [f'simulation.process: the user specified "{match.group(0)}". '
                        f'Preserve {{{required}}} on every corresponding production leg: '
                        + ', '.join(leg for leg, _ in targets)]
        break
    return []


def _input_errors(values):
    """Check the choices required by the editor and the mass analysis template."""
    errors = []
    process = values.get('simulation.process')
    if error := flat_process_field_error(process):
        errors.append('simulation.process: ' + error)
    channels = process_channels(process)
    if 'simulation.process' in values and not (
        isinstance(process, dict) or channels and all(isinstance(ch, str) and ch.strip() for ch in channels)
    ):
        errors.append('simulation.process must be a process string, list of channels, or JSON object.')
    if any(isinstance(ch, str) and re.match(r'^\s*(?:generate|add\s+process)\b', ch, re.I) for ch in channels):
        errors.append(
            'simulation.process must not include MadGraph command prefixes (generate / add process); '
            'write the process expression directly, e.g. "g g > z b b~, z > mu+ mu- QED=1".'
        )
    elif chain := parse_decay_chain(process):
        production, decays = chain
        for decay in decays:
            parent = decay.initial_state[0]
            if '{' in parent and parent in production.final_state:
                plain = parent.partition('{')[0]
                errors.append(f'simulation.process: keep {parent} on the production leg; use {plain} '
                              'as the decay parent so the card writer can bind the same resonance.')
    elif isinstance(process, str) and ')' in process:
        boundary = rf'\)(?:\s*{ORDER_SELECTOR.pattern})*\s*(?=\(|[\w+~-]+\s*>)'
        separated, count = re.subn(boundary, lambda m: m[0].rstrip() + ', ', process)
        if count and parse_decay_chain(separated):
            errors.append('simulation.process: adjacent decay clauses need a separating comma. '
                          f'Keep the local coupling orders with their decay: {separated}')
    restriction = values.get(MODEL + 'restriction')
    if MODEL + 'restriction' in values and not (
        isinstance(restriction, str) and re.fullmatch(r'[A-Za-z0-9_+\-]+', restriction)
    ):
        errors.append('simulation.model.restriction must be a restriction card name or "full".')
    terms = values.get(EFT + 'terms')
    if EFT + 'terms' in values and not (isinstance(terms, str) and terms in CONTRIBUTIONS | PREDICTIONS):
        errors.append(FIELDS[EFT + 'terms'])
    correction = values.get(EFT + 'propagator_corrections')
    if EFT + 'propagator_corrections' in values and correction not in ('excluded', 'linearized'):
        errors.append(FIELDS[EFT + 'propagator_corrections'])
    for flag in ('simulation.shower.dipole_recoil', 'simulation.generation.reverse_beams', 'simulation.generation.cut_decays'):
        if flag in values and type(values[flag]) is not bool:
            errors.append(FIELDS[flag])
    if 'production.dynamical_scale_choice' in values:
        choice = values['production.dynamical_scale_choice']
        if type(choice) is not int or choice not in (-1, 1, 2, 3, 4):
            errors.append(FIELDS['production.dynamical_scale_choice'])
    options = [values.get('simulation.shower.decays', []), values.get('simulation.shower.seed', 281209)]
    if any(k.startswith('simulation.shower.') for k in values):
        try:
            validate_shower_options(*options)
            if values['simulation.stage'] != 'particle':
                errors.append('Shower settings require particle-level delivery.')
        except ValueError as error:
            errors.append(str(error))
    if values['simulation.stage'] not in ('parton', 'particle'):
        errors.append(FIELDS['simulation.stage'])
    beam_types = values.get(GENERATION + 'beam_types')
    valid_types = isinstance(beam_types, list) and len(beam_types) == 2 and all(
        type(beam) is int for beam in beam_types)
    if GENERATION + 'beam_types' in values and not valid_types:
        errors.append(FIELDS[GENERATION + 'beam_types'])
    beam_energies = values.get(GENERATION + 'beam_energies_GeV')
    if GENERATION + 'beam_energies_GeV' in values and not (
        isinstance(beam_energies, list) and len(beam_energies) == 2
        and all(number(energy) and energy > 0 for energy in beam_energies)
    ):
        errors.append(FIELDS[GENERATION + 'beam_energies_GeV'])
    pdf = values.get(GENERATION + 'pdf')
    if valid_types and any(abs(beam) == 1 for beam in beam_types) and pdf is None:
        errors.append('Specify a PDF when proton or antiproton beams are used.')
    if pdf is not None:
        pdf_ok = (
            isinstance(pdf, dict)
            and set(pdf) <= {'label', 'set_id'}
            and isinstance(pdf.get('label'), str)
            and bool(pdf['label'].strip())
        )
        if pdf_ok:
            label = pdf['label']
            set_id = pdf.get('set_id')
            if label in BUILTIN_PDF_SET_IDS:
                pdf_ok = set_id is None or (type(set_id) is int and set_id == BUILTIN_PDF_SET_IDS[label])
            elif label == 'lhapdf':
                pdf_ok = type(set_id) is int and set_id > 0
            else:
                pdf_ok = 'set_id' in pdf and type(set_id) is int and set_id >= 0
        if not pdf_ok:
            errors.append(FIELDS[GENERATION + 'pdf'])
    for key in ORDER_FIELDS:
        try:
            normalize_production_order(values.get(key))
        except ValueError:
            errors.append(FIELDS[key])
    if 'production.me_frame' in values and not valid_me_frame(values['production.me_frame']):
        errors.append(FIELDS['production.me_frame'])
    for key in ('production.maxjetflavor', 'production.bwcutoff'):
        if values[key] is None:
            errors.append(FIELDS[key])
    for key in ('analysis.pair_pdg_ids', 'analysis.range_GeV'):
        if key not in values:
            continue
        pair = values[key]
        custom = 'analysis.plot_request' in values
        if custom and pair is None:
            continue
        valid = isinstance(pair, list) and len(pair) == 2
        if key == 'analysis.pair_pdg_ids':
            valid = valid and all(type(pid) is int and pid != 0 for pid in pair) and (custom or pair[0] != pair[1])
        else:
            valid = valid and all(number(edge) for edge in pair) and pair[0] < pair[1] and (custom or pair[0] >= 0)
        if not valid:
            errors.append(FIELDS[key])
    if 'analysis.bins' in values and (type(values['analysis.bins']) is not int or values['analysis.bins'] <= 0):
        errors.append(FIELDS['analysis.bins'])
    if 'analysis.plot_request' in values:
        if not isinstance(values['analysis.plot_request'], str) or not values['analysis.plot_request'].strip():
            errors.append(FIELDS['analysis.plot_request'])
    elif 'analysis.observable' in values:
        if not mass_observable(values.get('analysis.observable')):
            errors.append(FIELDS['analysis.observable'])
    return errors


def _request(values):
    """Assemble the workflow request from the merged form values."""
    request = {'simulation': {}, 'production': {}, 'analysis': {}}
    custom = 'analysis.plot_request' in values
    for key, value in values.items():
        if custom and key in ('analysis.pair_pdg_ids', 'analysis.range_GeV') and value is None:
            continue
        section, *parents, leaf = key.split('.')
        if key == EFT + 'terms':
            leaf = 'prediction' if isinstance(value, str) and value in PREDICTIONS else 'contribution'
        target = request[section]
        for parent in parents:
            target = target.setdefault(parent, {})
        target[leaf] = value
    shower = request['simulation'].get('shower', {})
    if shower.get('dipole_recoil') is True:
        shower['decays'] = shower_commands(shower)
    return request


# The exported plot program also implements this convention so it can run standalone.
def mass_observable(name):
    """Accept a mass expression or a descriptive bare invariant-mass label."""
    particle = r'(?:mu|tau|nu|gamma|[eℓlμτjbctudsγawzhg])(?:bar|[+~-])?'
    pair = rf'(?:pair|{particle}\s*{particle})'
    return isinstance(name, str) and bool(re.fullmatch(
        rf'm(?:ass|({particle})\1(?:bar)?|_{pair}|\s*\({pair}\)|_?\{{{pair}\}})?'
        r'|(?:(?:pair|dilepton|dijet)[\s_-]+)?(?:invariant[\s_-]+)?mass',
        name.strip(), re.I))


def mass_settings(analysis):
    """Derive mass-observable settings from the request."""
    observable = analysis.get('observable')
    pair = analysis.get('pair_pdg_ids')
    if pair is None and isinstance(observable, str) and observable.casefold() in ('m_ee', 'mee'):
        pair = [11, -11]
    electrons = pair in ([11, -11], [-11, 11])
    return {'pair_pdg_ids': pair, 'observable': observable or ('m_ee' if electrons else 'm_pair'),
            'bins': analysis.get('bins', 10),
            'range_GeV': analysis.get('range_GeV', [66.0, 116.0] if electrons else None)}


def standard_plot(analysis):
    """Only dispatch to the template when it represents the entire requested analysis."""
    if not analysis or analysis.keys() - {'pair_pdg_ids', 'bins', 'range_GeV', 'observable'}:
        return False
    settings = mass_settings(analysis)
    pair, bins, bounds = (settings[key] for key in ('pair_pdg_ids', 'bins', 'range_GeV'))
    return (mass_observable(settings['observable'])
            and isinstance(pair, list) and len(pair) == 2
            and all(type(pid) is int for pid in pair) and pair[0] != pair[1]
            and type(bins) is int and bins > 0
            and isinstance(bounds, list) and len(bounds) == 2
            and all(type(x) in (int, float) and math.isfinite(x) for x in bounds)
            and bounds[0] < bounds[1])
