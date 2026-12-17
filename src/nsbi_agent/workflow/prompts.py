"""Prompts for the single task Agent.

One static system prompt (kept byte-identical across calls so the provider can
cache the prefix) and one short user prompt per stage.  The stage prompts carry
the task request, the actual paths, prior check feedback, applicable experience
and the exact ``finish_stage`` contract the runner validates.  Task-specific
values (process, beams, event count, cuts, analysis settings) are never baked
into the prompts: they are read from the current task request (audit F4).
"""
from __future__ import annotations

import json
import shlex

from nsbi_agent.physics.orders import normalize_production_order
from nsbi_agent.checkers.gate2_spec import CUTS
from nsbi_agent.workflow.dispositions import top_level_topics
from nsbi_agent.workflow.state import PROJECT_ROOT

_ENVIRONMENT = f"""## Project environment (paths below are relative to the project root)
- Project root: {PROJECT_ROOT}
- Pinned MadGraph5_aMC@NLO 2.9.27: backends/madgraph/2.9.27/source
- Built-in Standard Model UFO: backends/madgraph/2.9.27/source/models/sm
- Pinned SMEFTsim 3.0.2 UFOs: models/smeftsim/official/3.0.2/<model ID>
- Python: .venv/bin/python (3.12.12, matplotlib installed)
- Launch MadGraph only through the project wrappers:
  * scripts/mg5.sh -f <script.mg5>        # import model / generate / output
  * scripts/mg5_run.sh <process_dir> -f   # event generation
  Never edit files under models/ or backends/.
- Baseline cards (adapt to the current request):
  src/nsbi_agent/workflow/templates/proc_card.mg5, run_card.dat, param_card.dat
- Analysis program template: src/nsbi_agent/optional/analysis_template.py
  with analysis_config.json. It plots the invariant mass of the selected pair
  of final-state particles. The confirmed process and its decay chains name the sample.

## MadGraph card facts
- Model import line: import model <UFO path from the request>[-<restriction>]
  A trailing -full means restriction=full (no restriction card is applied). For built-in sm with restriction=default, omit the suffix.
- run_card.dat format is `value = key ! comment`; booleans are `.true.`/`.false.`.
  The baseline lists every neutral cut explicitly. Change only the fields the
  request needs and keep every other cut neutral (0.0 lower / -1.0 upper).
- param_card.dat: each line ends with `# <parameter name>`. Change only the
  values the request names (SM inputs, Wilson coefficients, cutoff).
- proc_card.mg5 contains the import line, the multiparticle aliases required by
  the request process, and one `generate` line followed by any requested `add process` channels. Do not add `set ...` lines;
  extra commands change the native process history.
- Coupling-order selectors follow the request's production orders and EFT
  contribution/prediction definition; inspect them on the actual card."""

_CHECK_HANDOFF = """## How the workflow checks you
1 environment versions; 2 structured request contracts; 3 actual cards vs
request under MG5 2.9.27 native rules; 4 LHE events/weights vs job exit code and
log; 5 experience admission. `succeeded` advances. `failed` returns the exact
differences to fix. `needs_review` asks you to record one disposition per review
topic: accepted advances, repaired sends the workflow back to the owning stage
for a recheck, deferred pauses the task and asks the user to decide."""

_OPERATING_RULES = """## Operating rules
- Keep all your files inside your task workspace (writes outside it are rejected).
- Follow the stage instructions directly and keep file reads relevant to the task.
- If applicable experience is supplied in a stage prompt, use it and end that
  stage's summary with: "Applied experience <first 12 characters of its hash>: <what you did>".
- Read log tails and grep specific fields; never paste whole logs into context.
- At analysis delivery, verify the measurement against the LHE or showered HepMC2 events and write the numerical results
  to analysis.json. Plots are optional illustrations.
- Every number you report must come from a file you read or from a source
  record supplied in the stage prompt; quote the source path.
- Do not describe settings other than those in the request/verified configuration
  entries given to you. If a requested setting is outside the local driver's
  supported scope, say so explicitly in the stage summary instead of reusing an
  unrelated baseline.
- End every stage with the finish_stage tool. Supply the requested artifacts and evidence.
- Keep messages focused on what the stage needs."""


def _system_prompt(gates_enabled: bool) -> str:
    """Build the common stage instructions for the selected validation mode."""
    mode = (
        "The workflow runs the five automatic checkers at stage handoffs. Act on their reported findings."
        if gates_enabled else
        "This ablation disables the five automatic checkers and their repair/review handoffs. "
        "Inspect your own files, commands and physics setup with the general tools. "
        "Do not invoke checker APIs or checker CLI commands.")
    sections = ["You are the task Agent of Simulations Single Agentic Workflow. " + mode, _ENVIRONMENT]
    if gates_enabled:
        sections.append(_CHECK_HANDOFF)
    return "\n\n".join([*sections, _OPERATING_RULES])


SYSTEM_PROMPT = _system_prompt(True)
FORM_PLANNER_PROMPT = (
    "Resolve this simulation request from the supplied form, defaults and conversation. "
    "Submit the extracted fields with finish_stage. When using ask_user, identify the field it affects. "
    "Ask in the language of the supplemental request, "
    "even when the form labels use another language. The workflow handles file inspection and validation."
)

MANUAL_HINT = (
    'When unsure of command syntax, run-card semantics or supported workflow fields, use search_manual '
    'with a topic or field name. The command and run_card sections describe MG5; workflow describes this driver.'
)

PLANNER_DECISIONS = (
    'Resolve what the request, supplied settings, prior answers and physics already determine. '
    'If a material interpretation is still unclear, state your understanding in physical terms and call ask_user '
    'with a focused question. Keep previous answers and ask a follow-up if a consequential choice remains. '
    'If a feasible alternative changes the requested physics, obtain the user\'s choice before adopting it. '
    'Declare complete=false only when you determine that an essential requirement is beyond the workflow\'s '
    'capabilities. Start the summary with the specific field or requirement and explain the specific limitation.'
)

NATIVE_PARTON_CUT_SCOPE = (
    'Put parton_scope inside the applicable cut object in simulation.generation.cuts. '
    'Use parton_scope="all_hard_partons" for all outgoing partons; parton_scope="native_jets" '
    'selects the native maxjetflavor category (default production.maxjetflavor=4 covers u, d, s, c, g '
    'and excludes b/b~ and t/t~, so native_jets cuts light partons while leaving outgoing b quarks uncut '
    'unless maxjetflavor=5). Below 5, drjl/drjlmax cannot cover b–lepton pairs. '
    'Expand final-state aliases and compare the particles selected by each scope with the requested set. '
    'Use a scope that selects exactly those particles in this process. '
    'Example cut object (format only):\n'
    '{"observable":"hard_parton_pt","minimum":25,"maximum":null,"unit":"GeV","parton_scope":"all_hard_partons"}'
)

COUPLING_ORDER_CLAUSE_SCOPE = (
    'production.qcd_order and production.qed_order constrain only the hard-scattering production '
    'clause. Never add decay orders to the production values. Use a full MadGraph decay-chain '
    'string in simulation.process to carry clause-specific selectors. A flat object with initial_state, '
    'final_state and multiparticles describes production only. Put the whole chain in the native string. Write each explicitly '
    'requested decay order in its own decay clause, such as QED=n for an upper bound or QED==n for '
    'an exact order. For independent decays at the same level, use one comma-separated clause per '
    'decay: <production clause>, <first decay clause>, <second decay clause>. '
    'Use parentheses only to group a genuinely nested decay chain. '
    'Preserve decay clauses as requested; do not insert extra coupling-order selectors '
    '(such as QED=1) into a decay clause unless the request explicitly specifies them.'
)


NATIVE_SETTINGS = (
    'Preserve $$, $ and / diagram exclusions. List charge-conjugate or '
    'other distinct channels separately for generate then add process. reverse_beams adds each beam mirror. '
    'When a string or list simulation.process needs custom multiparticles (e.g. q4 or 5-flavour p/j), '
    'put each "define <alias> = <members>" line before the channels and verify every requested flavour '
    '(5-flavour p and j include g u d s c b u~ d~ s~ c~ b~). '
    'Preserve any explicitly requested model restriction card. '
    'In SMEFTsim 3.0, official restrict_massless cards fix SMEFTcpv coefficients to zero; '
    'activating CP-odd operators requires restriction="full". Zero active incoming light-quark kinetic masses '
    'in simulation.sm_inputs for massless collinear PDFs and Pythia beam kinematics; separately, confirm any '
    'unspecified physics-model baseline choices (such as zeroing light-fermion Yukawas, remaining light-fermion '
    'masses, or CKM parameters) with the user. '
    'Use production.dynamical_scale_choice for a requested dynamic scale and simulation.shower.dipole_recoil '
    'when dipole recoil is requested. The Pythia shower driver already applies the built-in standalone ATLAS A14 '
    'NNPDF23LO tune, ISR/FSR/MPI/Hadronize, and Check:epTolErr = 1e-4; omit matching built-in tune/control lines '
    'from simulation.shower.decays (leave [] when there are no extra per-case decay or physics overrides; '
    'use search_manual("pythia tune", "workflow") for the exact driver list). Never pass Tune:* or '
    'Check:epTolErr in simulation.shower.decays; if a request requires a conflicting non-default driver-managed '
    'setting, report the limitation instead of silently dropping it. Set simulation.generation.cut_decays=false '
    'when cuts such as mmjj apply only '
    'to production jets and not to resonance decay products (or true when explicitly requested). '
    'Native cuts include dijet_mass, dilepton_pt, bottom_pt and abs_bottom_rapidity.'
)


POLARIZATION_AND_FRAME = (
    'Use native MadGraph polarization tags on the corresponding particle in simulation.process, '
    'for example {0} for longitudinal and {T} for transverse. In a decay chain, tag the '
    'outgoing boson in the production clause and use its plain name as the decay parent. '
    'Use production.me_frame for an explicitly requested rest frame: a list of the 1-based '
    'external matrix-element leg indices whose total four-momentum defines the frame. '
    'Incoming legs come first. For a frame defined by a decaying boson, use its external '
    'daughters rather than the intermediate boson. The full frame includes every external '
    'daughter of every named parent, plus any named stable recoil. Polarization is a process '
    'selection and me_frame is a run-card field, independent of final-state cuts.'
)


BOSON_PT_CUT = (
    'For hard photon cuts use photon_pt or abs_photon_eta. Derive each named particle category separately. For a specific massive boson transverse-momentum cut use observable="boson_pt", particle=<plain name>, '
    'minimum/maximum in GeV. It acts during generation on a unique stable boson or the vector '
    'sum of its distinct direct daughters in one channel.'
)


PLAN_SKELETON = """{
  "simulation": {
    "process": <MadGraph process string/list (including define lines and decay chains) or {"initial_state": [<legs>], "final_state": [<legs>], "multiparticles": {<alias>: [<members>]}, "kind": <decay|collision|hadron_collision|lepton_collision>}>,
    "model": {"collection": <"official"|"builtin"|"tutorial">, "model_id": <model id from request>,
              "version": <version; "2.9.27" for builtin sm, "3.0.2" for official SMEFTsim>,
              "basis": <"Warsaw"; omit for builtin sm>, "flavour_scheme": <scheme; omit for builtin sm>,
              "ew_input_scheme": <scheme; omit for builtin sm>, "restriction": <restriction, "default", or "full">},
    "sm_inputs": {<SM input overrides; omit or {} if native defaults>},
    "eft": {"cutoff_GeV": <Lambda; omit for builtin sm>, "coefficients": {<name>: <value>},
            "coefficient_policy": "zero_then_set", "width_policy": <"fixed_ufo_defaults"|"explicit_overrides"|"auto">,
            "contribution": <sm|interference|dim6_squared|propagator_interference; omit if using prediction>,
            "prediction": <sm_plus_linear|sm_plus_linear_and_dim6_squared; omit if using contribution>,
            "propagator_corrections": <excluded|linearized; omit if absent>,
            "sm_higgs_loop_vertices": "excluded"},
    "generation": {"nevents": <count>, "seed": <seed>, "beam_energies_GeV": [<e1>, <e2>],
                    "beam_types": [<lpp1>, <lpp2>], "pdf": {"label": <label>, "set_id": <id>},
                    "reverse_beams": <boolean; omit if false>, "cut_decays": <boolean; omit if automatic>,
                    "cuts": [{"observable": <name>, "minimum": <value>, "maximum": <value>, "unit": <unit>}]},
    "stage": <"parton" or "particle">,
    "shower": {"seed": <Pythia seed>, "dipole_recoil": <boolean>, "decays": [<Pythia decay commands>]}
  },
  "production": {"qcd_order": <cap, {"mode": "exact", "value": <n>}, or null>,
                  "qed_order": <cap, {"mode": "exact", "value": <n>}, or null>,
                  "renormalization_scale_GeV": <value|null>, "factorization_scale_GeV": <value|null>,
                  "dynamical_scale_choice": <-1|1|2|3|4; omit if fixed scales>,
                  "maxjetflavor": <nonnegative integer>, "bwcutoff": <positive number>,
                  "me_frame": <external leg indices; omit if unspecified>},
  "analysis": {"observable": <name>, "bins": <n>, "range_GeV": [<lo>, <hi>],
               "normalization": "per-bin sum of stored nominal XWGTUP weights"}
}"""


def ungated_system_prompt() -> str:
    """Return the common instructions for a run with checker gates disabled."""
    return _system_prompt(False)


def _json(value, indent=2) -> str:
    """Serialize prompt context as JSON."""
    return json.dumps(value, indent=indent, ensure_ascii=False)


def _experience_block(experience: dict | None, stage: str) -> list:
    """Format retrieved experience for use as stage context."""
    if not experience or not experience.get('content'):
        return []
    return [
        '',
        '## Applicable experience (retrieved before this task)',
        experience['content'].strip(),
        'If it applies to THIS stage, follow it and end the summary with '
        '"Applied experience <first 12 characters of the entry hash>: <what you did>". '
        'If it does not apply, say so in one short clause.',
    ]


PLOT_REQUEST = ('Use the standard pair-mass fields for a nominal-weight spectrum of a unique final-state '
                'pair, including its statistical errors. Only for a different observable, pairing rule, '
                'analysis selection or normalization, put the measurement requirements in analysis.plot_request. '
                'A request to report the generator cross section uses the standard readout.')


def stage_plan(request_text: str, workspace: str, experience: dict | None,
               check_feedback: dict | None, clarifications: list | None = None) -> str:
    """Prompt the model to resolve a simulation request and surface ambiguities."""
    lines = [
        '## Stage: plan_resolve (no MadGraph)',
        'Resolve the user request into one explicit structured request. Use the request '
        'values; do not copy settings from examples or from this prompt. Use search_manual or read '
        'docs/ParaList.md only if a field meaning is genuinely unclear; do not explore repository '
        'source code or test files.',
        '',
        'User request:',
        request_text.strip(),
        '',
        'STEP 1 - write ' + workspace + '/request.json using this skeleton '
        '(replace every <...> from the user request; omit optional eft fields the request '
        'does not name):',
        PLAN_SKELETON,
        '',
        'Rules:',
        '- ' + PLANNER_DECISIONS,
        MANUAL_HINT,
        '- Honor explicit requests to clarify first. Ask in the user\'s language. Use documented '
        'defaults for routine omitted settings and record their sources in defaults.json.',
        '- ' + NATIVE_PARTON_CUT_SCOPE,
        '- ' + NATIVE_SETTINGS,
        '- ' + POLARIZATION_AND_FRAME,
        '- ' + BOSON_PT_CUT,
        PLOT_REQUEST,
        '- For the built-in MadGraph Standard Model use model_id="sm", collection="builtin", and the requested restriction '
        '(or "default" for plain import model sm); omit SMEFTsim basis, flavour_scheme, ew_input_scheme, and eft.cutoff_GeV. '
        'Write channels in simulation.process directly without MadGraph command prefixes ("generate" / "add process"). '
        'For particle-level runs, set simulation.stage="particle" and put shower settings under simulation.shower; '
        'if no custom spectrum analysis is requested, analysis may be {}.',
        '- Do not run MadGraph in this stage.',
        '- For a pair invariant-mass histogram, put the two final-state PDG IDs into '
        'analysis.pair_pdg_ids (e.g. [11,-11], [23,25], or [6,-6]). Preserve requested '
        'event counts, Wilson points and the full prediction definition.',
        '- When the request says SM + interference + dimension-six squared, explicitly set '
        'simulation.eft.prediction="sm_plus_linear_and_dim6_squared". Preserve an explicit '
        'propagator exclusion as simulation.eft.propagator_corrections="excluded".',
        '- In MadGraph syntax, single "=" (QCD=n, QED=n) and "<=" both denote upper-bound caps '
        'and must be represented as plain integers (e.g. QCD=0 -> 0, QED=2 -> 2). Use '
        '{"mode":"exact","value":<n>} ONLY when the request explicitly writes "==" '
        '(e.g. QCD==0, QED==2) or explicitly states an exact order.',
        '- ' + COUPLING_ORDER_CLAUSE_SCOPE,
        '- Generation cuts use physics names in request.json: '
        + ', '.join(f'{name} ({unit})' for name, unit in CUTS.items())
        + '. Native names such as ptj only go in the run card. '
        'Omit an absent upper bound instead of writing the MadGraph sentinel -1.',
        '',
        'STEP 2 - write ' + workspace + '/defaults.json mapping each choice you supplied '
        'beyond the request to {"value": ..., "source": ...}.',
        '',
        'STEP 3 - call finish_stage(stage="plan_resolve", complete=true, '
        'artifacts={"request": <abs request.json path>, "defaults": <abs defaults.json path>}, '
        'summary=<one or two sentences: process, model, parameter point, analysis goal>).',
    ]
    lines += _experience_block(experience, 'plan_resolve')
    if clarifications:
        lines += ['', '## User clarifications (retain these answers in this plan)', _json(clarifications)]
    if check_feedback:
        lines += ['', '## Checker 2 feedback from the previous attempt (fix these)', _json(check_feedback)]
    return '\n'.join(lines)


def stage_parameter_text(request_text: str, fields: dict, clarifications: list, *,
                         prefilled: dict | None = None, defaults: dict | None = None,
                         initial_missing: dict | None = None, review: dict | None = None,
                         draft: dict | None = None, inherited_orders=()) -> str:
    """Prompt the model to extract or repair parameter-form values from user text."""
    stage = ('repair form values from validation feedback' if review is not None
             else 'extract explicit form values only')
    lines = [
        f'## Stage: plan_resolve ({stage})',
        'Extract each explicit setting from the request and answers, even if it matches a default or prefilled value. '
        'Omit settings supplied only by the form or defaults. Keep true conflicts for review. '
        'The editable form needs flat field names; the analysis template supports pair invariant mass.',
        'Before selecting an exclusive channel, identify how its parent charge and each '
        'decay flavour are fixed by the request, prefill, answers, or conservation laws. '
        'An invariant-mass pair identifies only the pair being measured. It does not choose '
        'the charge or decay flavour of a different parent. If several exclusive channels '
        'are possible and the choice was not delegated, call ask_user for the unresolved '
        'choices together before submitting a process. Use the language of the user request. Ask for the physical charge and flavour in '
        'words; particle codes belong in the plan after the user answers. Keep an explicitly inclusive request inclusive.',
        'For production with two proton beams and no requested incoming flavour restriction, '
        'use both inclusive proton aliases with their documented members. Apply this default directly. '
        'In a structured process omit multiparticles.p for the default; the form fills its members. '
        'Keep inactive alias members: MadGraph determines which subprocesses contribute. An amplitude '
        'or coupling-order selection does not redefine the beam. Preserve explicit incoming restrictions and flavour schemes.',
        'For symmetric beams use half the collision energy per beam. LO or tree-level alone does not specify a numeric '
        'value or an exact order. Keep each prefilled order and mode. An unrestricted order (null) is a supplied value. '
        'Infer a leading amplitude order only if its form field is absent and physics fixes it. '
        'In MadGraph syntax, single "=" (QCD=n, QED=n) means an upper bound (<=) and must be written as a plain integer cap, not exact mode. '
        'Write an inferred order as an integer cap. Counting vertices in a diagram does not make an exact selector '
        'a user instruction. Use {"mode":"exact","value":<n>} ONLY for an explicit "==" selector or an explicitly stated exact order.',
        'For the requested production subprocess preserve all outgoing particles, including scattered partons. For the built-in MadGraph Standard Model use model_id sm, collection builtin and restriction default '
        'for plain import model sm. Omit EFT basis, scheme fields and cutoff. Represent both explicitly '
        'requested beam orders with simulation.generation.reverse_beams=true.',
        COUPLING_ORDER_CLAUSE_SCOPE, NATIVE_SETTINGS,
        'Use simulation.eft.terms for the requested contribution or prediction. Structured initial_state, final_state '
        'and each multiparticles member list use MadGraph particle-name strings. Use signed integer PDG IDs only in '
        'analysis.pair_pdg_ids. Check neutrino flavour and conjugation (ve/vm/vt, antiparticles end in ~). '
        'Keep full native decay chains in simulation.process. Put run options and cuts in their own fields.',
        'Extract requested cuts by observable, using null or omission for an unbounded maximum.',
        PLANNER_DECISIONS, MANUAL_HINT, PLOT_REQUEST,
        NATIVE_PARTON_CUT_SCOPE, POLARIZATION_AND_FRAME,
        'For a rest frame defined by the entire production final state, use "all_final_state". '
        'The form resolves its indices after every decay. A subset of daughters defines only that subsystem.',
        BOSON_PT_CUT,
        'Editable fields and expected values:', _json(fields, None),
        'Prefilled form values:', _json(prefilled or {}, None),
        'Application defaults with sources:', _json(defaults or {}, None),
        'Supplemental request:', _json(request_text, None),
        'User answers:', _json(clarifications, None),
    ]
    if inherited_orders:
        lines += ['Inherit these production selectors from the form. Omit them from the text draft and keep '
                  'the production clause consistent; the user supplied only perturbative accuracy for them:',
                  _json({key: prefilled[key] for key in sorted(inherited_orders)}, None)]
    if initial_missing:
        lines += ['Precheck fields to resolve from the input:', _json(initial_missing, None)]
    if review is not None:
        lines += [
            'Current merged form and validation feedback:', _json(review, None),
            'Previous extracted draft:', _json(draft or {}, None),
            'Revise the extraction once using these diagnostics. Fix representation errors '
            'using the information already provided. Keep every valid explicit value from '
            'the original request or answers unless a later explicit answer changes it. A native '
            'no-amplitude result is a diagnostic, not evidence for a different coupling order. '
            'Check every external particle against the named flavour and charge before changing a field. Return '
            'the full revised extraction, including the valid entries you kept.',
        ]
        disputed_orders = [field for field in ('production.qcd_order', 'production.qed_order')
                           if field in (review.get('conflicts') or ())]
        if disputed_orders:
            lines.append("For a disputed production order selector (" + ', '.join(disputed_orders)
                         + "), quote the user's words that set its value or mode. If only the "
                         "diagram fixes the vertex count, omit that inferred field and keep the form selector.")
    lines += [
        'Call finish_stage(stage="plan_resolve", complete=true, request={<field name>: <value>}, '
        'summary=<brief account of the extracted choices>) when done. Use an empty request '
        'object if the original request and clarification answers provide no settings.',
        'Example finish_stage arguments:',
        _json({
            'stage': 'plan_resolve', 'complete': True, 'summary': 'Extracted the process and mass pair.',
            'request': {'simulation.process': {'initial_state': ['e-', 'e+'], 'final_state': ['mu-', 'mu+']},
                        'analysis.pair_pdg_ids': [13, -13]},
        }),
        'Use the example as a format guide and take all values from the current task.',
        'Before submitting an exclusive decay chain, name the input that fixes each charge and flavour. '
        'Use ask_user for an unfixed choice. Check the requested order on every decay clause. '
        'For polarization, name all physical particles defining the frame and account for each of their external legs.',
    ]
    return '\n'.join(lines)


def stage_prepare_cards(request: dict, workspace: str, attempt: int,
                        check_feedback: dict | None, experience: dict | None = None,
                        *, parameters_confirmed: bool = False,
                        request_text: str | None = None, human_review: bool = False) -> str:
    """Prompt the model to prepare native cards and propose a generation job."""
    attempt_dir = f'{workspace}/attempts/{attempt:03d}'
    simulation = request.get('simulation') or {}
    process = simulation.get('process')
    aliases = process.get('multiparticles') or {} if isinstance(process, dict) else {}
    production = request.get('production') or {}
    production_selectors = []
    for name in ('qcd', 'qed'):
        try:
            order = normalize_production_order(production.get(name + '_order'))
        except ValueError:
            continue
        if order is not None:
            operator = '==' if order['mode'] == 'exact' else '='
            production_selectors.append(f"{name.upper()}{operator}{order['value']}")
    alias_lines = ('; '.join('define %s = %s' % (name, ' '.join(members))
                             for name, members in aliases.items())
                   if aliases else 'define the aliases given in simulation.process.multiparticles')
    lines = [
        '## Stage: prepare_cards (attempt %03d)' % attempt,
        'Produce one complete MadGraph process directory whose cards match the request.',
        MANUAL_HINT,
        'Confirmed settings for these cards:',
        _json(request),
    ]
    if request_text:
        lines += [
            'Original task wording (for the scope of the confirmed settings):',
            request_text.strip(),
            'Use the structured request for confirmed values and keep those choices.',
        ]
    if check_feedback:
        number = check_feedback.get('number') or (4 if 'job' in check_feedback else 3)
        lines += [
            '', f'## Checker {number} feedback from the previous attempt',
            _json(check_feedback),
            'Each failed_checks entry is [check, expected, actual]. Compare that finding with '
            'the card or run record before editing. Use the report path for details beyond this excerpt. '
            'Verify the change against expected and actual before resubmitting. If the finding cannot '
            'be resolved within the confirmed request, state the specific blocker in your summary.',
        ]
    lines += ['', 'Procedure:']
    if human_review:
        lines.append('Use export_process with define, generate and add process commands. It imports the '
                     'selected model, exports the process and returns its editable card paths.')
    else:
        lines += [
            '1. Create %s and write %s/cards.mg5 with: the model import line, the multiparticle '
            'aliases required by the request process, one generate line followed by any add process channels, and the output directory.'
            % (attempt_dir, attempt_dir),
            '   - import model: take the UFO path and restriction from simulation.model; append '
            '"-<restriction>" (use "-full" for restriction=full).',
        ]
    lines += [
        '   - aliases: ' + alias_lines + '.',
        NATIVE_SETTINGS,
        '   - generate: use the supplied MadGraph process string, including its decay '
        'clauses and parentheses, or build the production clause from the structured legs. '
        'Preserve all polarization tags on their original legs; use plain decay parent names. '
        'Preserve every explicit selector, operator and value in its own clause. MadGraph '
        'allows the same order name once in each of several different clauses.',
        '     Insert missing production.qcd_order/qed_order selectors in the production '
        'clause before its first top-level decay comma if present. Keep production-only '
        'caps and exact orders out of the decay clauses.',
        '     Specified production selectors: ' + (' '.join(production_selectors) or '(none)') + '.',
        '     Write the applicable EFT selectors where defined by the model: pure SM uses '
        'NP=0 NPprop=0; sm_plus_linear uses NP<=1 NP^2<=1; '
        'sm_plus_linear_and_dim6_squared uses NP<=1 NP^2<=2. With decays use NP<=1 on production and '
        'NP=0 NPprop=0 SMHLOOP=0 on SM decays. For excluded propagator '
        'corrections / SM Higgs loops use NPprop=0 / SMHLOOP=0. Apply confirmed '
        'process-wide exclusions to each decay clause too (e.g. QCD=0 when the task '
        'excludes QCD vertices throughout), preserving its explicit decay selectors.',
        '     Check the complete generate line clause by clause before running MadGraph. '
        'If a confirmed selector cannot be applied, report the clause and error with '
        'complete=false. Never drop a selector to make the command run.',
    ]
    if human_review:
        lines.append('Edit the exported run and parameter cards using read_file and write_file. Use '
                     'contains to read matching lines and old_text to replace a unique fragment.')
    else:
        export_command = shlex.join([
            'bash', str(PROJECT_ROOT / 'scripts/mg5.sh'), '-f', f'{attempt_dir}/cards.mg5',
        ])
        lines += [
            '   - output %s/process' % attempt_dir,
            f'2. Run it: run_command({_json(export_command)}, cwd={_json(attempt_dir)}, '
            'timeout_seconds=1800). Check the log tail for "Output to directory ... done".',
            '3. Configure the cards in %s/process/Cards/:' % attempt_dir,
        ]
    lines += [
        '   run_card.dat: copy the baseline template src/nsbi_agent/workflow/templates/run_card.dat '
        'and set the request-driven fields (run_tag, nevents, iseed, beam energies/types, PDF label '
        'and set id, fixed scales or dynamical_scale_choice, and the requested generation cuts. '
        'When production.me_frame is supplied, copy its external leg indices to the '
        'run-card me_frame list, for example 3, 4, 5, 6 = me_frame. Append the row if '
        'the template lacks it. MadGraph computes '
        'frame_id itself. The workflow installs the generation hook for boson_pt from '
        'the confirmed cut and actual process. Leave the native run-card cuts neutral '
        'for boson_pt and leave dummy_fct.f to the workflow. Map native cut '
        'observables to the native fields, e.g. charged_lepton_pt -> ptl/ptlmax, '
        'dilepton_mass -> mmll/mmllmax, hard_parton_pt -> ptj/ptjmax, '
        'abs_hard_parton_rapidity -> etajmin/etaj, '
        'hard_parton_pair_delta_r -> drjj/drjjmax, '
        'charged_lepton_pair_delta_r -> drll/drllmax for all charged-lepton pairs, '
        'hard_parton_lepton_delta_r -> drjl/drjlmax for native light-jet and charged-lepton pairs). '
        'For native generation cuts that apply to decay products, set .true. = cut_decays '
        'in the actual run card. This includes pair cuts with one or more decay products, '
        'including lepton-parton cuts. Otherwise keep the template value. '
        'Keep every other cut neutral.',
        '   param_card.dat: use the exported process Cards/param_card_default.dat as the base. Restore SM defaults '
        'at full precision from the selected UFO catalog and apply the requested SM inputs, Wilson '
        'coefficients and cutoff. Each line ends with "# <name>".',
        '     Match comments after stripping whitespace, preserve the requested scalar precision '
        'when writing scales, and check the resulting LambdaSMEFT and nonzero coefficients.',
    ]
    if human_review:
        lines.append('Call finish_stage with stage="prepare_cards", complete=true and a summary. The controller '
                     'uses the latest exported paths. Event generation awaits human approval.')
    else:
        lines += [
            '   proc_card_mg5.dat: write exactly the same content lines as cards.mg5 (no `set` lines).',
            f'4. Write {attempt_dir}/run_events.sh containing: cd {shlex.quote(attempt_dir + "/process")} '
            f'&& bash {shlex.quote(str(PROJECT_ROOT / "scripts/mg5_run.sh"))} "$(pwd)" -f',
            '   (no output redirection: the workflow job runner captures stdout/stderr in the job log).',
            '5. Before finishing, grep the three cards to confirm the values you set (quote the paths and lines).',
            '',
            'Do the card edits with one run_command that '
            'runs a short python here-document. Report unresolved native card parse/type errors with their file and line.',
            'Finish with finish_stage(stage="prepare_cards", complete=true, '
            'artifacts={"param_card": <abs>, "run_card": <abs>, "process_card": <abs>}, '
            'proposed_job={"script": <abs run_events.sh>, "cwd": <abs process directory>, '
            '"expected_outputs": [<abs process directory/Events>]}, summary=<short summary>).',
        ]
    if parameters_confirmed:
        lines += [
            'The configuration above was confirmed by the user. Preserve its choices in the cards, '
            'including choice of UFO collection, restriction, maxjetflavor and bwcutoff. Use the '
            'registry matching the collection to find the UFO. Missing QCD or QED caps mean '
            'unrestricted (in built-in SM without other production selectors, write explicit '
            'tree-level caps equal to N_external - 2, e.g. QCD=2 QED=2 for 2->2, rather than 99). '
            'Missing fixed scales mean retain the template dynamical switches.',
        ]
    lines += _experience_block(experience, 'prepare_cards')
    return '\n'.join(lines)


def stage_dispositions(check_record: dict, context: dict | None = None,
                       experience: dict | None = None,
                       user_decisions: dict | None = None) -> str:
    """Prompt the model to address the current checker review topics."""
    lines = [
        '## Stage: dispositions',
        'Checker %s returned needs_review. Choose each topic once from this list:'
        % check_record.get('number'),
        _json(list(top_level_topics(check_record))),
        'Each group below supplies evidence for its top-level topic. Summarize every child finding '
        'in the reason for that parent. Only the listed parent names belong in the topic field.',
        _json(check_record.get('review_items', [])),
    ]
    if context:
        lines += ['', '## Requested physics and observed artifacts, with separate sources',
                  'Use the requested process and settings as the specification. Observed card lines '
                  'describe what was written. They cannot establish that the user asked for that choice. '
                  'When they disagree, cite both values and return the artifact for repair.',
                  _json(context)]
    if user_decisions:
        lines += ['', '## User decisions already supplied (use these as authoritative)', _json(user_decisions)]
    lines += [
        '',
        'For each topic choose exactly one disposition:',
        '- accepted: the native value is the intended configuration; explain why with the actual '
        'request point and card lines.',
        '- repaired: you changed an artifact; say which file and what changed. The workflow will '
        'return to the owning stage and re-run the corresponding check.',
        '- deferred: a user decision is required; state the concrete question. The task pauses and '
        'asks the user before continuing.',
        'Do not invent evidence: cite the actual card or check file paths you read (at most one '
        'quick grep needed).',
        'Finish with finish_stage(stage="dispositions", complete=true, '
        'dispositions=[{"topic": ..., "disposition": "accepted|repaired|deferred", '
        '"reason": ..., "evidence": [<abs paths>]}], summary=<one line>).',
    ]
    lines += _experience_block(experience, 'dispositions')
    return '\n'.join(lines)


def stage_analysis(config: dict, configuration: dict, directory) -> str:
    """Prompt the model to analyze generated artifacts and deliver the requested output."""
    return '\n'.join([
        '## Stage: analyze_deliver (custom analysis)',
        'The standard program cannot express this measurement. Implement the confirmed observable, selections, '
        f'units, binning, weights and uncertainties for the supplied {config.get("event_format", "LHE")}. '
        'Use the hard LHE only for generator metadata when analyzing HepMC. Check the numerical results against the supplied event sample.',
        *(['For HepMC use pyhepmc, FastJet and particle from the project environment. '
           'nsbi_agent.optional.particle_analysis.histogram(event_file, case_id, edges, select, counters=names) '
           'does weighted bin and flow accounting. Implement select(event) returning (value or None, '
           'all cut flags as a dict). The module also supplies ancestors(particle), is_hadron(pid), '
           'is_prompt(particle). pyhepmc uses HepMC status codes; Pythia internal status codes '
           'may differ in the exported file. Use the public task selection and add the requested analysis metadata.']
          if config.get('event_format') == 'HepMC2' else []),
        'Confirmed analysis parameters:', _json(config),
        'Generation settings from this task:', _json(configuration),
        f'The input configuration is in {directory}/analysis_config.json. Work in {directory}.',
        f'You may adapt {shlex.quote(str(PROJECT_ROOT / "src/nsbi_agent/optional/analysis_template.py"))}. '
        f'Run the finished program with {shlex.quote(str(PROJECT_ROOT / ".venv/bin/python"))} and verify the outputs.',
        'Deliver a reproducible program and analysis.json with the measured numerical data, '
        'observable, observable_unit (empty if dimensionless), selection, normalization and the uncertainty '
        'convention where applicable. Label the sample with sample_label. Omit physics interpretation. '
        'The workflow writes the factual readout and reads the generator cross section from the LHE.',
        'Use finish_stage(stage="analyze_deliver", complete=true, artifacts={'
        '"table":<analysis.json>, "program":<program>}, summary="Numerical table ready"). Add a plot path only if you produced an auxiliary figure.',
    ])


def stage_experience(request: dict, workspace: str, evidence: list, scope: dict) -> str:
    """Prompt the model to capture reusable lessons from the task."""
    return '\n'.join([
        '## Stage: experience',
        'Draft one reusable lesson from this task\'s failure/repair evidence and self-review it.',
        'Evidence records (absolute paths; role observation cites the failed check, role validation '
        'cites a successful check):', _json(evidence),
        'Applies-to scope requested:', _json(scope),
        'Lesson must describe a procedure another task can reuse, not the specific numbers. Mention '
        'that the repaired card check showed zero differences after repair and which review items '
        'were dispositioned, if relevant.',
        'Review record: {"by": "agent", "verdict": "accept", "reason": <specific reason citing what '
        'you compared>}.',
        f'Write {workspace}/experience/candidate.json with keys: lesson, applies_to (nonempty '
        'name->text map), evidence (list of {"path","role"}), review.',
        'Finish with finish_stage(stage="experience", complete=true, '
        'artifacts={"candidate": <abs path>}, summary=<one line>). The workflow runs checker 5 and '
        'persists the entry only when admission=ready.',
    ])
