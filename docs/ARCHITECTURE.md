# From a physics request to an event sample

[中文](ARCHITECTURE.zh-CN.md) · [Parameter reference](ParaList.md) · [Checker contracts](ToolList.md)

Start with `./run.sh chat` for an interactive request, or `./run.sh task <task.json>` for a prepared task. Both reach `workflow/runner.py`. Its `run_task` and `run_resume` functions drive the same LangGraph controller. The task workspace holds the confirmed request, actual cards, checker records, events and delivery summary.

## Follow one task

| Stage module | Path through the default reviewed run |
|---|---|
| [stages_plan.py](../src/nsbi_agent/workflow/stages_plan.py) | `allocate → check_environment → plan_resolve → check_spec`. A complete, valid form advances automatically. Missing values, conflicts, validation errors, an explicit `/params` request or a native card fallback during a reviewed run trigger parameter review. The spec checker checks the resulting physics request. |
| [stages_cards.py](../src/nsbi_agent/workflow/stages_cards.py) | `prepare_cards → inject_fixture → check_cards → launch`. The fixture node applies a test case only when configured. The card checker compares the native cards to the request (including decay-chain LO width consistency and optional `DECAY ... Auto` widths). By default, approval of these files is the only human confirmation before launch. |
| [stages_run.py](../src/nsbi_agent/workflow/stages_run.py) | `await_job → check_sample`. MadGraph 2.9.27 writes the LHE. The workflow checks the sample (monitoring both partonic $\sqrt{\hat{s}}$ and $t$-channel $\sqrt{-t}$ vs. $\Lambda$, raising `needs_review` if above-cutoff $|w|$ fraction exceeds 1%) and rechecks the configuration recorded in its banner. Particle-level requests then enter `shower`, which runs Pythia 8.317 and produces HepMC2. |
| [stages_deliver.py](../src/nsbi_agent/workflow/stages_deliver.py) | `analyze_deliver → done`. The default particle delivery verifies the HepMC2 hash and reports event counts, LHE integration cross sections (or partial widths in GeV for standalone $1\to n$ decays), EFT validity statistics, and conditional-decay notices for EFT runs with forced shower decays. Requests to draft a lesson can enter `experience` before completion. |

`workflow/graph.py` registers these nodes and routes their results. Three defense layers can be toggled orthogonally for ablation studies: Layer 1 (structured `parameter_form`), Layer 2 (`runtime.native_card_preparation`, deterministic `prepare_confirmed` and `export_process`), and Layer 3 (`runtime.gates_enabled`, Gates 1–4). All deliverable source modules under `src/` and `scripts/` operate in pure English. A mismatch can return to the stage that owns the repair (preserving `parameter_form` repair pauses when user input is needed). Review items pass through `dispositions` and a `pending_reviews` queue, and `awaiting_user` pauses for explicit action input. Each node saves the task state. If the foreground exits while MadGraph runs, `./run.sh resume <task.json>` polls the saved job under a workspace `.resume.lock`. The workspace's `checks/` directory holds the versioned evidence and `state.json` records the next stage. [Graph](../src/nsbi_agent/workflow/graph.py) · [TaskStore](../src/nsbi_agent/workflow/state.py)

## Where to look in the code

| Package under `src/nsbi_agent/` | Responsibility |
|---|---|
| [physics/](../src/nsbi_agent/physics) | Deterministic decay-chain, order, polarization, scale, boson-cut and SM LO width consistency rules, plus artifact readers. |
| [models/](../src/nsbi_agent/models) | Select a UFO identity and collection, verify installed sources, read parameter catalogs and resolve restrictions. The installed model files live in the repository-root `models/`. |
| [checkers/](../src/nsbi_agent/checkers) | Gates 1–4, typed request and result contracts, native-card rules and standalone checker graph entry points. |
| [interaction/](../src/nsbi_agent/interaction) | Terminal commands, editable parameter forms, task creation and output collection. |
| [workflow/](../src/nsbi_agent/workflow) | Orchestration, agent calls, persistence, native cards, background jobs, showering and reviewed offline compute bundles. Its `templates/` directory contains the three baseline MG5 cards. |
| [optional/](../src/nsbi_agent/optional) | Standalone LHE plotting, custom particle selectors (prompt-$e/\mu/\gamma$-cleaned jets and non-Higgs lepton dressing by default), plot questions and experience memory. |

Particle-level tasks default to `hepmc_only`. Set `runtime.particle_analysis` or supply a `particle_spectrum` to request analysis. Parton-level tasks retain their LHE analysis. Each plotting run uses its task's `analysis_config.json`. Existing admitted memory entries remain available during planning. Checker 5 binds a drafted lesson to its evidence before admission.

## Running, installing and verifying

The top level of `scripts/` contains the stable setup, task, batch, MG5, deployment and release commands. `scripts/setup/` holds installer implementations, source pins and catalog/manual builders. `scripts/verify/` holds independent checks for LHE analyses, MG5 banners and UFO execution, plus the example preparer. [Script index](../scripts/README.md) · [Nikhef deployment](DEPLOYMENT.md)
