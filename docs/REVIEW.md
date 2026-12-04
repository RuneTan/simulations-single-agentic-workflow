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

## Benchmark v3 and 3-replicate orthogonal defense-layer ablation

On frozen pure-English source commit `ad2dbbd`, we ran a **5-arm × 3-replicate orthogonal ablation** on Benchmark v3 (`mg5-pythia8-24-v3`, 24 cases × 5 arms × 3 replicates = **360 blind trials**) using `deepseek-flash`, `thinking=low`, and identical matched per-case seeds across Layer 1 (structured `parameter_form`), Layer 2 (deterministic native card preparation), and Layer 3 (Gates 1–4), reporting sample `mean ± 1 SD` (`ddof=1`):

- **`full` (L1+L2+L3)**: **21.67 ± 1.15/24** (90.3 ± 4.8%; reps 21, 21, 23), **0.00 ± 0.00** runtime failures, 1.33 ± 1.53 conservative pauses, 1.00 ± 1.00 silent failures, **141.0 ± 18.2 calls / 1.77 ± 0.41M tokens**, 17/24 3-of-3 consistency (24/24 union).
- **`no_l3` (L1+L2)**: **23.33 ± 0.58/24** (97.2 ± 2.4%; reps 23, 23, 24), **0.00 ± 0.00** silent failures, **117.0 ± 22.6 calls / 1.35 ± 0.34M tokens** (shared-pass ratio `0.84 ± 0.38×` vs `full`), 22/24 3-of-3 consistency (24/24 union).
- **`no_l1` (L2+L3)**: **19.67 ± 1.53/24** (81.9 ± 6.4%; reps 18, 21, 20), 0.67 ± 0.58 silent failures, 3.33 ± 0.58 explicit runtime failures (mostly step-cap exhaustions on SMEFTsim tasks), `13.3 ± 3.1` L3 stage repairs/run, **681.7 ± 59.8 calls / 9.83 ± 1.76M tokens** (**4.86 ± 0.32×** `full`), 13/24 3-of-3 consistency.
- **`no_l2` (L1+L3)**: **11.67 ± 3.06/24** (48.6 ± 12.7%; reps 11, 15, 9), **8.67 ± 3.21 silent failures** (24/37 non-passes from SLHA inventory drift on hand-edited `param_card.dat`), **1,087.0 ± 58.2 calls / 22.28 ± 0.75M tokens** (**12.77 ± 3.75×** `full`), only **2/24** 3-of-3 consistency.
- **`none` (-L1-L2-L3)**: **11.67 ± 2.52/24** (48.6 ± 10.5%; reps 14, 9, 12), **10.33 ± 2.52 silent failures** (28/37 non-passes from SLHA drift), **1,221.7 ± 57.0 calls / 22.25 ± 0.87M tokens** (**17.35 ± 1.84×** `full`), only **3/24** 3-of-3 consistency.

Across 360 trials, L2 is overwhelmingly the primary fidelity and efficiency pillar (~13–17× token savings, +42 percentage points pass rate), L1 delivers a rock-solid ~5× token reduction and prevents SMEFTsim step exhaustion, and L3 provides active rescue when L1 is absent (`13.3 ± 3.1` repairs/run) plus zero runtime crashes and full auditability (`115.0 ± 6.6` checks/run) in `full`, while the remaining semantic mis-mappings at `thinking=low` motivate retaining the default pre-run native card review (`/run`). Historical single-replicate L3 runs (`044288c/b1308c3`) and pre-refactor `v3_r3_low` (`ef8719a`) remain archived. [Benchmark v3 report](../experiments/particle_benchmark/README.md)

## External benchmark and backend verification

Three HEPToolBench MadGraph card requests were each run with and without gates. All six lacked the requested standalone card. Backend completion was 2/3 gated and 3/3 ungated. task17's banner matched all six requested settings and scored 1.00. The current generation path routed card requests through simulation and analysis. task16 failed to import `U35_alphaScheme`. A separate Python 3 compatibility extension subsequently ran 100 SM dilepton events for each of the ten official UFO variants. [HEPToolBench report](../experiments/heptoolbench/README.md) · [UFO runtime verification](../experiments/ufo_compatibility/summary.json)
