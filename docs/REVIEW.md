# Workflow and experimental review

[中文](REVIEW.zh-CN.md) · [Entry point](../README.md) · [Tools](ToolList.md) · [Parameters](ParaList.md) · [Progress](PROGRESS.md) · [Experiments](../experiments/README.md)

## Workflow

One Agent interprets requests, prepares cards, runs MadGraph, analyzes results and explains the outputs. LangGraph manages task state, background jobs and handoffs. Five checkers cover the environment, request, native cards and banner, samples, and experience admission. The tool and parameter pages define the individual checks.

```mermaid
flowchart LR
    A[Request and workspace] --> B[Environment and request checks]
    B --> C[Cards and review]
    C --> D[Launch and wait]
    D --> E[Sample and banner checks]
    E --> F[Analysis and delivery]
    F --> G[Experience admission when needed]
```

Passing checks advance the task. Repairable issues return to planning or preparation for another check. For `needs_review`, the Agent binds its disposition to the specific checker, version, phase and fingerprint. `accepted` advances, `repaired` rechecks, and `deferred` records a question and waits for the user. Two automated repairs are allowed by default. Particle-level tasks deliver verified LHE and HepMC2 samples with deterministic readouts and numerical tables by default. Custom analysis programs and figures can be enabled when needed.

## Execution and review

1. Use `./run.sh chat` for ordinary tasks. Batch runs call `create_task`, `run_task` and `run_resume`. New tasks receive separate workspaces and record generation and analysis settings separately.
2. Exit 3 waits for an existing job. Resuming queries the same `job_id`. Exit 5 waits for `user_decisions`. State, checkpoints and logs stay in the task workspace.
3. For new comparisons, freeze the code, requests, model and paired budgets. Three orthogonal runtime safeguards can be ablated independently: Layer 1 (structured `parameter_form`, omitted in free-form planning), Layer 2 (`runtime.native_card_preparation`, default `true`; setting `false` disables deterministic `prepare_confirmed` and `export_process`), and Layer 3 (`runtime.gates_enabled`, default `true`; setting `false` skips automated checks and their feedback, review and repair path). The project Agent runs and repairs tasks. The external evaluator reads the artifacts.
4. Start with `outputs.json`, `summary.json` and `trajectory_summary.json`. Inspect native cards, banners, LHE, histograms and `trajectory.jsonl` as needed. Report execution, request fidelity, numerical agreement and explanation separately. API input tokens include cache hits. Record reference-computation costs separately from original task costs.
5. Retrieve shared experience first and persist candidates explicitly after checker 5. Parallel campaigns allocate independent workspaces by process, parameter point or seed. Final analysis waits for its sample.

```bash
./run.sh test -q
./.venv/bin/python -I -B scripts/check_deployment.py
```

## Benchmark v3 and orthogonal defense-layer ablation

On frozen pure-English commit `ad2dbbd`, we ran a **5-arm orthogonal ablation** on Benchmark v3 (`mg5-pythia8-24-v3`, 24 cases × 5 arms = 120 trials) using `deepseek-flash`, `thinking=low`, and matched per-case seeds across Layer 1 (structured `parameter_form`), Layer 2 (deterministic native card preparation), and Layer 3 (Gates 1–4):

- **`full` (L1+L2+L3)**: **21/24** physics pass (18/20 core, 3/4 extended), 2 silent semantic mis-mappings (`ew-ss-emu-vvjj`, `sm-wz-trilepton`), 1 safe pause (`wz-ow-interference`), **129 calls / 1.45M tokens** (lowest cost and fastest 779 s wall time).
- **`no_l3` (L1+L2)**: **23/24** physics pass (20/20 core, 3/4 extended), 0 silent failures, 1 zero-event crash (`sm-zjj-qcd`), **138 calls / 1.70M tokens** (1.23× `full` on their 20 shared-pass cases).
- **`no_l1` (L2+L3)**: **18/24** physics pass (16/20 core, 2/4 extended), 1 silent shower duplication (`single-top-tchan-5f`), **4/5 SMEFTsim cases failed** during free-form planning, **613 calls / 7.84M tokens** (4.91× `full` on 16 shared-pass cases).
- **`no_l2` (L1+L3)**: **11/24** physics pass (8/20 core, 3/4 extended), **10 silent physics failures** (9 `Native SLHA inventory differs` from hand-edited `param_card.dat`), 2 card step-cap failures, **1,021 calls / 21.45M tokens** (14.62× `full` on 11 shared-pass cases).
- **`none` (-L1-L2-L3)**: **14/24** physics pass (12/20 core, 2/4 extended), **8 silent physics failures** (7 SLHA drift, 1 `qnumbers` corruption), 2 runtime failures, **1,156 calls / 21.27M tokens** (15.29× `full` on 13 shared-pass cases).

The five arms collectively cover **24/24** distinct topologies, showing that L2 carries the largest reliability and cost burden (~15× token savings), L1 is essential for SMEFTsim planning (~5× savings), and L3 further cuts shared-pass cost (−18.6% vs `no_l3`) while leaving semantic request-to-card errors to the default pre-run native card review (`/run`). Historical paired L3 runs (`044288c/b1308c3`: 23/24 on vs 22/24 off) and pre-refactor `v3_r3_low` (`ef8719a`: 23/24) are retained in the archive. [Benchmark v3 report](../experiments/particle_benchmark/README.md)

## External benchmark and backend verification

Three HEPToolBench MadGraph card requests were each run with and without gates. All six lacked the requested standalone card. Backend completion was 2/3 gated and 3/3 ungated. task17's banner matched all six requested settings and scored 1.00. The current generation path routed card requests through simulation and analysis. task16 failed to import `U35_alphaScheme`. A separate Python 3 compatibility extension subsequently ran 100 SM dilepton events for each of the ten official UFO variants. [HEPToolBench report](../experiments/heptoolbench/README.md) · [UFO runtime verification](../experiments/ufo_compatibility/summary.json)
