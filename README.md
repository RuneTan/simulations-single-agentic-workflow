# Simulations Single Agentic Workflow

[中文](README.zh-CN.md) · [Architecture](docs/ARCHITECTURE.md) · [Results](docs/REVIEW.md) · [Parameters](docs/ParaList.md) · [Checkers](docs/ToolList.md) · [Linux / Nikhef setup](docs/DEPLOYMENT.md) · [Experiments](experiments/README.md)

A single Agent turns a natural-language particle-physics request into a MadGraph simulation and an analysis. LangGraph manages the stages and saved state. Five independent scripts check the environment, request, native cards, event sample and experience entry at the corresponding handoffs.

MadGraph generates LHE events from the user request and SMEFTsim UFO. Particle-level tasks pass the checked LHE to Pythia 8 and deliver verified LHE and HepMC2 samples with a deterministic numerical summary (including partonic $\sqrt{\hat{s}}$ and $t$-channel $\sqrt{-t}$ EFT-validity monitoring with a 1% $|w|$ alert threshold, plus conditional forced-decay physics notices when applicable) by default. Custom analysis programs and figures can be enabled when needed, using clean truth jets that exclude neutrinos and all prompt $e/\mu/\gamma$ by default. Users run any detector simulation manually outside the workflow. Each task retains the inputs, checker feedback, execution trajectory and token usage.

## Quick start

Linux x86_64, Bash, curl, tar, make, g++ and gfortran are required. The installer creates local Python environments and downloads checksum-pinned model/backend sources; no administrator access is needed for these project dependencies.

```bash
git clone https://github.com/RuneTan/simulations-single-agentic-workflow.git
cd simulations-single-agentic-workflow
./scripts/setup.sh
cp .env.example .env.local
chmod 600 .env.local
# Edit .env.local to select your provider and configure its connection.
./run.sh chat
```

Set `NSBI_MODEL_PROVIDER` to select a backend. Use `local` for a local model served by vLLM, Ollama or another OpenAI-compatible endpoint. Use `codex-cli`, `claude-cli` or `gemini-cli` with the corresponding signed-in subscription CLI. API providers are `deepseek` (default), `openai` and `anthropic`. The environment and `.env.local` supply the settings shown in `.env.example`.

At `./run.sh chat` startup, an interactive prompt lets you pre-select the UFO model (Built-in SM or Official SMEFTsim 3.0.2 flavour × EW scheme × restriction, or auto-detect from text; switch anytime with `/model`) before entering a physics request in English (all deliverable CLI prompts, parameter-form labels, validation messages, and card review checklists run in pure English). The Planner extracts the settings and can ask for clarification. A complete, valid request normally needs one confirmation at native card review. Missing values, conflicts, validation errors or a native card fallback open the parameter form. `/tasks` lists saved tasks, `/resume task1` resumes one, and `/quit` exits. For a fully specified starting request, see [examples/request.txt](examples/request.txt).

Use `/params [request]` to open the form first, or set `runtime.require_parameter_review=true` in a task with a parameter form. Use `/list` or `/all` to view settings and their sources, and `/ufo cHW` to look up a selected UFO input. Edit with commands such as `/set process p p > z h`, `/set nevents 2000`, or `/set coefficients {"cHW":1}`. Use `/text <supplement>` to extract settings from prose. Resolve conflicts with `/keep <field>` or `/use <field>`. When the form requests confirmation, use `/confirm` and enter `yes` to start card preparation. Use `/back` to leave a draft and `/resume taskN` to reopen it.

The standard two-particle invariant-mass plot runs directly on the LHE with no model call. The numerical table records the nominal bin weights and their statistical errors. The readout quotes each generator cross section and its integration error from the LHE init block. A plot with a different observable, pairing, analysis selection or normalization can use the confirmed `analysis.plot_request` field and the plotting agent. After delivery, type a question to discuss this sample, `/back` to return to the task list, or `/quit` to exit. Reopen a completed task with `/resume taskN` to ask later.

Before generating events the workflow pauses with the original request, actual incoming partons and aliases, channels and decay chains, beam/PDF/scale settings, cuts and model parameters. The linked Markdown checklist includes the complete native cards and cut hook. Use `/run` to release this version, `/params` to edit the parameter form, `/revise <physics correction>` to reopen planning, `/recard <card correction>` to return to card preparation, or `/back` to leave the job paused. A JSON task can resume with the same command under `user_decisions[card_review.topic]`. For unattended experiments set `runtime.require_card_review` to `false` explicitly.

```bash
./run.sh inspect
./run.sh test -q
./.venv/bin/python -I -B scripts/run_task.py --request-file examples/request.txt
```

## Inputs and outputs

Generation settings describe the process, SMEFTsim model, parameter point, coupling orders, beams, PDFs, cuts, event count and seed. Analysis settings describe observables, particle pairing, selections, binning and normalization. A process-only request starts at the SM point; the Agent records or asks about additional simulation settings.

Tasks are automatically numbered under `workspace/tasks/taskN/`. `outputs.json` indexes the LHE, particle-level HepMC2, numerical table and summary, along with any analysis program and figure produced by the delivery mode. `trajectory.jsonl` and `trajectory_summary.json` record the visible decisions, tool calls, checks, repairs, timing and API token usage. Resuming appends to the same task.

The current generation route delivers event samples and numerical readouts, with custom analysis on request. Dedicated card-only delivery is a future extension. Checkers cover explicit configuration and numerical consistency. The Agent and user review the physics interpretation. General shell commands execute with the operating-system permissions of the account running the workflow.

## Repository map

| Location | Purpose |
|---|---|
| [`src/`](src/README.md) | `nsbi_agent` package overview, CLI entry points and subpackage dependency map |
| [`src/nsbi_agent/workflow/`](src/nsbi_agent/workflow/README.md) | LangGraph stages, model client, tools, jobs, shower, compute bundles, state and trajectories |
| [`src/nsbi_agent/checkers/`](src/nsbi_agent/checkers/README.md) | Environment, spec, native-card and sample checks (Gates 1–4) |
| [`src/nsbi_agent/physics/`](src/nsbi_agent/physics/README.md) | Deterministic physics rules (orders, decays, polarizations, scales, boson cuts) and LHE/SLHA readers |
| [`src/nsbi_agent/models/`](src/nsbi_agent/models/README.md) | UFO selection, official/reference model store, static catalogs and restriction parsing |
| [`src/nsbi_agent/interaction/`](src/nsbi_agent/interaction/README.md) | Interactive terminal, parameter form UI and task allocation |
| [`src/nsbi_agent/optional/`](src/nsbi_agent/optional/README.md) | Parton/particle analysis, plotting, plot questions and experience admission (Gate 5) |
| [`scripts/`](scripts/README.md) | Installation, backend launchers and reusable verification |
| [`tests/`](tests/README.md) | Modular regressions and small independent fixtures |
| [`examples/`](examples/README.md) | Natural-language request and checker input templates |
| [`docs/`](docs/README.md) | Bilingual architecture, parameter, checker and deployment guides |
| [`experiments/`](experiments/README.md) | Public result data, plots and benchmark adapters |
| [`deploy/nikhef/`](deploy/nikhef/README.md) | HTCondor submission templates for Nikhef Stoomboot |

Installation creates `.venv/`, `.tools/`, `models/` and `backends/`. Execution creates `workspace/` and `memory/`. These directories, local credentials and raw task traces are excluded from Git.

## Reproducibility

Python dependencies are locked in `uv.lock`. Agent Python is 3.12.12; MadGraph 2.9.27 uses a separate Python 3.10.12. Ten official SMEFTsim 3.0.2 variants are installed, plus the pinned reference collection that preserves existing process-only defaults. A scoped import hook converts legacy UFO support syntax in memory while preserving model source hashes.

The [experiment index](experiments/README.md) publishes the 360-trial Benchmark v3 (`mg5-pythia8-24-v3`) 3-replicate defense-layer ablation (L1/L2/L3) vs. the external **MadAgents v3** multi-agent baseline under `DeepSeek-V4.1-Flash (1214)` with low thinking effort (`reasoning_effort="low"`: **94.4%** pass rate, **1/72** silent failure, **1.49M** total / **0.40M** non-cached tokens vs. **63.9%**, **8.3** silent/run [`25/72`], **28.85M** total / **1.56M** non-cached tokens), plus a `thinking=off` sensitivity record and official 10-variant UFO runtime checks. [Progress](docs/PROGRESS.md) records the latest changes.

No project license is specified. Third-party notices apply to the named upstream material and dependencies; see [attribution](docs/THIRD_PARTY_NOTICES.md).

## Particle-level delivery

Set `simulation.stage` to `particle` to shower checked hard events with Pythia 8.317 and MG5aMC_PY8_interface 1.3 using the pinned 19-command ATLAS A14 NNPDF23LO tune. The task may set `simulation.shower.seed` and ordered `simulation.shower.decays`. The workflow records the actual card, log, event counts and file hashes beside the compressed HepMC. The default delivery includes verified LHE, unfiltered HepMC2, and deterministic readouts of event counts and generator cross sections (or partial widths in GeV for standalone $1\to n$ decays).

Set `runtime.particle_analysis=true` to enable custom analysis. For a one-dimensional measurement, supplying a `particle_spectrum` object with finite ordered `edges`, `units` and optional cutflow `counters` also enables analysis. The plotting agent writes the physics selection and the workflow renders the spectrum with statistical errors.
