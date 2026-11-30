"""Resolve an editable simulation request before any cards are prepared."""
import math
import re
import unicodedata
from pathlib import Path

from nsbi_agent.checkers.contracts import IntentRequest, number
from nsbi_agent.checkers.gate2_spec import (
    CONTRIBUTIONS, CUTS, PARTON_CUTS, PREDICTIONS, flat_process, flat_process_field_error,
    reference_sm_inputs, validate_shower_options, validate_spec,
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

FIELDS = {
    'simulation.process': 'MadGraph 过程表达式（多通道可逐行或用字符串数组）或含 initial_state、final_state、multiparticles 的 JSON 对象。'
    '极化用原生标记，例如 z{0} 指纵向，w+{T} 指横向求和。',
    'simulation.model.restriction': '实际限制卡名称，例如 full',
    'simulation.eft.terms': 'EFT 贡献：' + ', '.join(sorted(CONTRIBUTIONS | PREDICTIONS)),
    'simulation.eft.coefficients': 'Wilson 系数覆盖值，例如 {"cHW": 1}',
    'simulation.eft.cutoff_GeV': 'EFT 截断尺度 Λ（GeV）',
    'simulation.eft.propagator_corrections': '传播子修正：excluded 或 linearized',
    'production.qcd_order': 'QCD 振幅阶：非负整数表示上限（对应 MadGraph 语法 QCD=n 或 QCD<=n），仅当显式写 QCD==n 或要求“恰为”时用 {"mode":"exact","value":n}，null 表示不限阶',
    'production.qed_order': 'QED 振幅阶：非负整数表示上限（对应 MadGraph 语法 QED=n 或 QED<=n），仅当显式写 QED==n 或要求“恰为”时用 {"mode":"exact","value":n}，null 表示不限阶',
    'simulation.generation.beam_energies_GeV': '两束各自的能量（GeV），例如 [6500, 6500]',
    'simulation.generation.beam_types': '两个 MadGraph lpp 整数，例如 [1, 1] 表示 pp',
    'simulation.generation.pdf': 'PDF，例如 {"label":"nn23lo1","set_id":230000}，无 PDF 用 null',
    'simulation.generation.cuts': '生成切选 [{observable, minimum, maximum, unit}]，[] 表示无切选。'
    '光子切选使用 photon_pt、abs_photon_eta。boson_pt 用 particle 指定唯一的产生级玻色子名称。'
    '可用量及单位：' + ', '.join(f'{name} ({unit})' for name, unit in CUTS.items()),
    'simulation.generation.nevents': '生成事件数（正整数）',
    'simulation.generation.seed': '随机种子（正整数）',
    'analysis.pair_pdg_ids': '不变质量谱的两个不同 PDG ID，例如 [23, 25]',
    'analysis.range_GeV': '谱的质量范围（GeV），例如 [200, 2000]',
    'analysis.bins': '谱的分箱数（正整数）',
    'analysis.observable': '标准不变质量谱的名称，例如 m_Zh。其他观测量请用 analysis.plot_request 描述。',
    'simulation.model.collection': 'UFO 来源：official、tutorial 或 builtin',
    'simulation.model.model_id': 'UFO 名称，如 sm 或 SMEFTsim_U35_MwScheme_UFO',
    'simulation.model.version': 'UFO 版本，例如 3.0.2',
    'simulation.model.basis': '算符基底，例如 Warsaw',
    'simulation.model.flavour_scheme': '味方案：general、U35、MFV、top 或 topU3l',
    'simulation.model.ew_input_scheme': '电弱输入方案：MwScheme 或 alphaScheme',
    'simulation.sm_inputs': 'SM 输入覆盖值，例如 {"MT": 172.5}',
    'simulation.eft.coefficient_policy': 'Wilson 系数策略：zero_then_set',
    'simulation.eft.varying_coefficients': '独立变化的 Wilson 系数，例如 ["cHW"]',
    'simulation.eft.width_policy': '宽度策略：fixed_ufo_defaults（或通过 SM 输入覆盖）',
    'simulation.eft.sm_higgs_loop_vertices': 'SM Higgs 圈顶点：excluded',
    'simulation.reweighting': '重加权点数组 [{weight_id, contribution, coefficients}]',
    'simulation.stage': '交付层级：parton 或 particle（Pythia shower 和强子化）',
    'simulation.generation.reverse_beams': '额外生成交换两个入射粒子后的硬通道（布尔值）',
    'simulation.generation.cut_decays': '是否将生成级切选作用于衰变产物（布尔值，默认自动；若仅切选产生级喷注如 mmjj 而强子衰变不应被切选则设为 false）',
    'simulation.shower.dipole_recoil': 'VBS/VBF/WW shower 的 dipole recoil 开关（布尔值，默认 false）',
    'production.dynamical_scale_choice': '动态尺度选择（整数 -1、1、2、3 或 4）',
    'simulation.shower.seed': 'Pythia 独立随机种子，1 至 900000000',
    'simulation.shower.decays': 'Pythia 衰变命令，可显式指定 SpaceShower:dipoleRecoil，默认空列表',
    'production.renormalization_scale_GeV': '固定 μR（GeV），null 表示使用动态尺度',
    'production.factorization_scale_GeV': '固定 μF（GeV），null 表示使用动态尺度',
    'production.maxjetflavor': '最高 jet flavour（非负整数）',
    'production.bwcutoff': '共振窗口（宽度的倍数）',
    'production.me_frame': '极化参考系：参与构造静止系的矩阵元外腿编号，正整数数组，从 1 开始。'
    '[1, 2] 表示双入射 parton 的质心系。all_final_state 表示全部末态外腿。',
    'analysis.plot_request': '自定义制图要求，仅在观测量、配对、分析切选或归一化超出标准双粒子不变质量谱时填写。',
}
GENERATION = 'simulation.generation.'
MODEL = 'simulation.model.'
EFT = 'simulation.eft.'
TEMPLATES = Path(__file__).with_name('templates')
RUN_DEFAULT = 'MadGraph run_card.dat 模板'
MODEL_DEFAULT = 'SMEFTsim 模型目录'
_ORDER_FAMILIES = {
    'production.qcd_order': r'(?:(?<![a-z])(?:qcd|strong|alpha[_ ]?s|g_s)(?![a-z])|α_?s|强(?:相互作用|耦合))',
    'production.qed_order': r'(?:(?<![a-z])(?:qed|ew|electroweak|electromagnetic|alpha[_ ]?ew)(?![a-z])|电弱|电磁)',
}
ORDER_FIELDS = tuple(_ORDER_FAMILIES)
_LEVEL = r'(?:(?<![a-z])(?:lo|leading[- ]order|tree[- ]level|born[- ]level)(?![a-z])|树(?:图)?级|树水平|领头阶|最低阶)'
_ORDER_WORD = (r'\b(?:orders?|powers?|vert(?:ex|ices)|caps?|unrestricted|uncapped)\b|阶数|耦合阶|顶点|幂次|不限阶'
               r'|[零一二两三四五六七八九十\d]+\s*阶|\b(?:\d+|(?:exactly|at most|up to) [\w-]+)\s+couplings?\b')
CUTS_FIELD = GENERATION + 'cuts'
CUT_BOUNDS = ('minimum', 'maximum')


def check_values(values):
    """Validate editable field names and finite JSON shared by the UI and extractor."""
    if not isinstance(values, dict):
        raise ValueError('参数必须是字段名到值的 JSON 对象。')
    unknown = values.keys() - FIELDS.keys()
    if unknown:
        raise ValueError('不支持的参数：' + ', '.join(sorted(unknown)))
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
            yield path, name, overrides.get(name, default), unit, '覆盖值' if name in overrides else source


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
        decay = r'\b(?:each|every|per|in the|for the) decay\b|\bdecay (?:order|vertex|coupling)|逐条衰变|每(?:个|条)?衰变|衰变(?:阶|顶点)'
        if re.search(decay, clause) and not re.search(r'\b(?:production|hard process|hard scattering)\b|产生|生产', clause):
            return False
        for axis, _, _ in ORDER_SELECTOR.findall(clause):
            if re.fullmatch(family, axis):
                return True
        clause = ORDER_SELECTOR.sub(' ', clause)  # Squared and other-axis selectors have their own scope.
        if re.search(rf'{family}\s*(?:[=<>≤≥^]|(?:is\s+)?(?:exactly|at most|up to|limited to)\b|恰为|最多|至多)', clause):
            return True
        no_level = re.sub(_LEVEL, ' ', clause)
        # Selecting a pure interaction can explicitly exclude the other one.
        if re.search(rf'(?:\bpure(?:ly)?\s+|纯\s*){other}|{other}[- ]only\b', no_level):
            return True
        # Remove only familiar qualitative mentions. A remaining mention can carry a user choice.
        link = r'[\s-]*(?:(?:at|in|the|pure|purely|only)\s+|的\s*)*'
        qualitative = rf'{_LEVEL}{link}{family}|{family}{link}{_LEVEL}|(?:\bpure(?:ly)?\s*|纯\s*){family}|{family}[- ]only\b'
        residue = re.sub(qualitative, ' ', clause)
        residue = re.sub(_LEVEL, ' ', residue)
        return (re.search(family, residue) or
                (not re.search(other, residue) and re.search(_ORDER_WORD, residue)))

    clauses = []
    for text in statements:
        for sentence in re.split(r'[;!?\n；。！？]|\.(?=\s|$)', text):
            native = parse_decay_chain(sentence.strip(' `')) if '>' in sentence and ',' in sentence else None
            if native and native[1]:
                sentence = sentence.partition(',')[0]
            clauses.extend(re.split(r'[,，]|\band\s+(?=use\b|set\b|apply\b|require\b)', sentence))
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
        raise ValueError('需要切选列表。')
    indexed = {}
    for index, cut in enumerate(cuts):
        observable = cut.get('observable') if isinstance(cut, dict) else None
        if not isinstance(observable, str) or not observable.strip():
            raise ValueError(f'cuts.{index}.observable 需要量名。')
        key = cut_identity(cut)
        if key in indexed:
            raise ValueError(f'cuts.{index}.observable 和目标重复：{key}。')
        bounds = [cut.get(bound) for bound in CUT_BOUNDS]
        unit = CUTS.get(observable)
        if ((bounds == [None, None])
                or any(value is not None and (not number(value) or value < 0) for value in bounds)
                or _inverted_cut(cut)):
            raise ValueError(f'cuts.{index}.range 的界限不合法：{observable}。')
        if unit is not None and cut.get('unit') != unit:
            raise ValueError(f'cuts.{index}.range 的单位不合法：{observable} 期望单位 {unit}。')
        if 'parton_scope' in cut and (observable not in PARTON_CUTS or
                                     cut['parton_scope'] not in ('native_jets', 'all_hard_partons')):
            raise ValueError(f'cuts.{index}.parton_scope 不合法：{observable}。')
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


def build_review(entered, extracted, kept, seed, *, check_physics=True, include_reference_inputs=False,
                 user_statements=(), inherited_orders=()):
    """Merge explicit values before resolving defaults and missing choices."""
    entered = _normalize_model_restriction(_with_dimensionless_cut_units(entered))
    extracted = _normalize_model_restriction(_with_dimensionless_cut_units(extracted))
    if 'all_final_state' in (entered.get('production.me_frame'), extracted.get('production.me_frame')):
        legs = external_legs(entered.get('simulation.process', extracted.get('simulation.process')))
        # Resolve symbolic frames before comparing a manual list with text extraction.
        if legs is not None:
            start = len(legs[0]) + 1
            frame = list(range(start, start + len(legs[1])))
            entered, extracted = entered.copy(), extracted.copy()
            for fields in (entered, extracted):
                if fields.get('production.me_frame') == 'all_final_state':
                    fields['production.me_frame'] = frame
    values = {**extracted, **entered}
    sources = {key: '文字 / 澄清' for key in extracted}
    sources.update(dict.fromkeys(entered, '手填'))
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
                    sources[key] = '手填 + 文字 / 澄清'
                if form_disputed:
                    token = json_fingerprint([form_disputed, text_disputed])
                    use_token = json_fingerprint(['use', form_disputed, text_disputed])
                    if kept.get(key) == use_token:
                        values[key] = text_choice
                        sources[key] = '手填 + 文字 / 澄清（已采用文字冲突项）'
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
                sources[key] = '手填（已处理文字冲突）'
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
        errors.append('模型选择：' + str(error))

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
            sources['simulation.process'] += ' + proc_card.mg5 的 p 定义'
        if implicit_j:
            process['multiparticles']['j'] = list(p_members)
            if not implicit_p:
                sources['simulation.process'] += ' + proc_card.mg5 的 j 定义'
    if process:
        values['simulation.process'] = process

    run = read_run_card((TEMPLATES / 'run_card.dat').read_text())
    incoming = process['initial_state'] if process else []
    if incoming == ['p', 'p'] or 'simulation.process' not in values:
        default(GENERATION + 'beam_types', [run['lpp1'], run['lpp2']], RUN_DEFAULT)
    if values.get(GENERATION + 'beam_types') == [1, 1]:
        default(GENERATION + 'beam_energies_GeV', [run['ebeam1'], run['ebeam2']], RUN_DEFAULT)
        default(GENERATION + 'pdf', {'label': run['pdlabel'], 'set_id': run['lhaid']}, RUN_DEFAULT)
    elif values.get(GENERATION + 'beam_types') == [0, 0] or len(incoming) == 1:
        default(GENERATION + 'pdf', None, '单粒子束或衰变，无 PDF')
    default(GENERATION + 'nevents', run['nevents'], RUN_DEFAULT)
    default(GENERATION + 'seed', seed, '任务创建时生成')
    default(GENERATION + 'cuts', [], RUN_DEFAULT + '的中性切选')
    for name in ('maxjetflavor', 'bwcutoff'):
        default('production.' + name, run[name], RUN_DEFAULT)
    for name, switch, setting in (
        ('renormalization_scale_GeV', 'fixed_ren_scale', 'scale'),
        ('factorization_scale_GeV', 'fixed_fac_scale', 'dsqrt_q2fact1'),
    ):
        default('production.' + name, run[setting] if run[switch] else None, RUN_DEFAULT)
    default('simulation.stage', 'parton', '当前生成流程')
    default('simulation.sm_inputs', {}, MODEL_DEFAULT + '的 SM 参考值')
    default('simulation.reweighting', [], '空重加权列表')
    default(EFT + 'coefficients', {}, 'zero_then_set（未列出的系数为零）')
    default(EFT + 'coefficient_policy', 'zero_then_set', '现有 EFT 参数策略')
    default(EFT + 'varying_coefficients', [], '空变化系数列表')
    default(EFT + 'sm_higgs_loop_vertices', 'excluded', '现有制卡流程')
    coefficients = values[EFT + 'coefficients']
    if isinstance(coefficients, dict) and not any(coefficients.values()):
        default(EFT + 'terms', 'sm', 'Wilson 系数零点')

    required = ['simulation.process', MODEL + 'restriction', EFT + 'terms',
                'production.qcd_order', 'production.qed_order']
    has_analysis = any(key.startswith('analysis.') for key in values)
    if 'analysis.plot_request' not in values and (values.get('simulation.stage') != 'particle' or has_analysis):
        required.extend(['analysis.pair_pdg_ids', 'analysis.range_GeV'])
        if process and sorted(process['final_state']) == ['e+', 'e-']:
            default('analysis.pair_pdg_ids', [11, -11], '双电子分析模板')
            pair = values['analysis.pair_pdg_ids']
            if pair in ([11, -11], [-11, 11]):
                default('analysis.range_GeV', [66.0, 116.0], '双电子分析模板')
                default('analysis.observable', 'm_ee', '双电子分析模板')
        default('analysis.observable', 'm_pair', '双粒子不变质量分析')
        default('analysis.bins', 10, '现有分析模板')
    if len(incoming) != 1:
        required.extend(GENERATION + name for name in ('beam_types', 'beam_energies_GeV', 'pdf'))
    terms = values.get(EFT + 'terms')
    if isinstance(terms, str) and terms in PREDICTIONS:
        required.append(EFT + 'propagator_corrections')
    missing.update({key: FIELDS[key] for key in required if key not in values})
    eft_requested = ((isinstance(terms, str) and terms != 'sm')
                     or (isinstance(coefficients, dict) and any(coefficients.values())))
    if eft_requested and EFT + 'cutoff_GeV' not in entered and EFT + 'cutoff_GeV' not in extracted:
        missing[EFT + 'cutoff_GeV'] = '请指定 EFT 截断尺度（GeV）。可用 /set 采用上面的模型默认值。'

    errors.extend(_input_errors(values))
    request = _request(values)
    if check_physics and not (missing or errors or conflicts):
        result = validate_spec(IntentRequest.model_validate(request))
        errors.extend(f'{item.name}：期望 {item.expected}，当前 {item.actual}'
                      for item in result.checks if item.status == 'fail')
        for group in result.data.get('review_items', []):
            for example in group['examples']:
                if example['item'].startswith('process.alias.') and 'definition missing' in example['value']:
                    missing['simulation.process'] = (
                        '请在过程对象的 multiparticles 中定义所用别名。')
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
                r'polariz|polaris|helicit|longitudinal|transverse(?! moment)|极化|螺旋度', statement, re.I):
            continue
        match = re.search(
            r'\b(both|all)\s+(?:(\w+)\s+)?bosons?\s+(?:(?:are|must be|to be)\s+)?'
            r'(longitudinal|transverse)(?:ly)?\b(?!\s+(?:moment|energy))', statement, re.I)
        if not match:
            match = re.search(r'(两个|所有)\s*([a-zA-Z0-9]*)\s*玻色子(?:都|均)?(?:为|取|是)?'
                              r'(纵向|横向)极化', statement)
        if not match or re.search(r'\b(?:not|except|either|unless|if|whether|left-handed|right-handed)\b'
                                  r'|\bor (?:transverse|longitudinal)|并非|除外|不要求', statement, re.I):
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
        required = '0' if direction in ('longitudinal', '纵向') else 'T'
        if targets and (count not in ('both', '两个') or len(targets) == 2):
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
        errors.append('simulation.process 需要过程字符串或 JSON 对象。')
    if any(isinstance(ch, str) and re.match(r'^\s*(?:generate|add\s+process)\b', ch, re.I) for ch in channels):
        errors.append(
            'simulation.process 不应包含 MadGraph 命令前缀（generate / add process）；'
            '请直接写过程表达式本身，例如 "g g > z b b~, z > mu+ mu- QED=1"。'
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
        errors.append('simulation.model.restriction 需要一个限制卡名称或 full。')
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
        errors.append('有质子或反质子束时，请指定 PDF。')
    if pdf is not None and not (
        isinstance(pdf, dict) and set(pdf) == {'label', 'set_id'}
        and isinstance(pdf['label'], str) and pdf['label'].strip()
        and type(pdf['set_id']) is int and pdf['set_id'] >= 0
    ):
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
    elif values.get('simulation.stage') != 'particle' or 'analysis.observable' in values:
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
    """Accept a mass expression or a descriptive invariant-mass label."""
    particle = r'(?:mu|tau|nu|gamma|[eℓlμτjbctudsγawzhg])(?:bar|[+~-])?'
    pair = rf'(?:pair|{particle}\s*{particle})'
    return isinstance(name, str) and bool(re.fullmatch(
        rf'm(?:ass|({particle})\1(?:bar)?|_{pair}|\s*\({pair}\)|_?\{{{pair}\}})?'
        r'|(?:dressed[\s_-]+)?(?:(?:pair|dilepton|dijet)[\s_-]+)?(?:invariant[\s_-]+)?mass'
        r'|不变质量', name.strip(), re.I))


def mass_settings(analysis):
    """Derive mass-observable settings from the request."""
    observable = analysis.get('observable')
    pair = analysis.get('pair_pdg_ids')
    if pair is None and (observable is None or isinstance(observable, str) and observable.casefold() in ('m_ee', 'mee')):
        pair = [11, -11]
    electrons = pair in ([11, -11], [-11, 11])
    return {'pair_pdg_ids': pair, 'observable': observable or ('m_ee' if electrons else 'm_pair'),
            'bins': analysis.get('bins', 10),
            'range_GeV': analysis.get('range_GeV', [66.0, 116.0] if electrons else None)}


def standard_plot(analysis):
    """Only dispatch to the template when it represents the entire requested analysis."""
    if analysis.keys() - {'pair_pdg_ids', 'bins', 'range_GeV', 'observable'}:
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
