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

## Benchmark v3 and 3-replicate defense-layer ablation

On frozen remediated commit `79f75c8`, we ran Iteration 2 of the **5-arm × 3-replicate ablation** on Benchmark v3 (`mg5-pythia8-24-v3`, 24 cases × 5 arms × 3 replicates = **360 blind trials**, paired with Iteration 1 on `ad2dbbd` = **720 trials total**) using `deepseek-flash`, `thinking=low`, and identical matched per-case seeds across Layer 1 (structured `parameter_form`), Layer 2 (deterministic native card preparation), and Layer 3 (Gates 1–4, now including Gate 3 native SLHA/`QNUMBERS` inventory checks), reporting sample `mean ± 1 SD` (`ddof=1`):

- **`full` (L1+L2+L3)**: **22.33 ± 0.58/24** (93.1 ± 2.4%; reps 23, 22, 22; 4/4 extended in all 3 reps), **0.00 ± 0.00** false pauses (down from 1.33), 1.33 ± 0.58 silent failures, **128.0 ± 71.0 calls / 1.93 ± 1.70M tokens** (Rep 1–2 lean at 0.93–0.97M; Rep 3 single `ew-os-wwjj` timeout repair outlier), **19/24** 3-of-3 consistency (24/24 union).
- **`no_l3` (L1+L2)**: **23.00 ± 1.73/24** (95.8 ± 7.2%; reps 21, 24, 24), 0.67 ± 1.15 silent failures, **0.00 ± 0.00** pauses, **119.0 ± 19.5 calls / 1.47 ± 0.34M tokens** (shared-pass ratio `0.97 ± 0.31×` vs `full`), 21/24 3-of-3 consistency (24/24 union).
- **`no_l1` (L2+L3)**: **21.67 ± 2.31/24** (90.3 ± 9.6%; reps 19, 23, 23; up +2.00 from Iteration 1), **0.33 ± 0.58** silent failures, 2.00 ± 1.73 explicit runtime failures, `17.0 ± 3.0` L3 stage repairs/run, **735.7 ± 144.7 calls / 10.23 ± 2.72M tokens** (**6.70 ± 3.54×** shared-pass vs `full`), 17/24 3-of-3 consistency.
- **`no_l2` (L1+L3)**: **19.33 ± 1.53/24** (80.6 ± 6.4%; reps 18, 21, 19; **+7.66 cases / +31.9 pp** over Iteration 1), **0.67 ± 0.58 silent failures** (down **-92%** from 8.67; SLHA silent drift **24 → 0** across 72 trials via `7.3 ± 0.6` L3 repairs/run), **1,152.0 ± 26.0 calls / 23.66 ± 0.70M tokens** (**18.95 ± 9.32×** shared-pass), **13/24** 3-of-3 consistency (24/24 union).
- **`none` (-L1-L2-L3)**: **14.00 ± 2.00/24** (58.3 ± 8.3%; reps 14, 16, 12), **8.00 ± 3.61 silent failures** (21/72 from SLHA drift), **1,181.3 ± 42.0 calls / 20.59 ± 1.40M tokens** (**15.94 ± 9.75×** shared-pass), only **6/24** 3-of-3 consistency.

Across 720 blind trials, L2 remains the primary cost & fidelity pillar (>12× token savings vs `no_l2`), L1 delivers ~5–7× token savings, and Gate 3 SLHA hardening in `79f75c8` proves L3's independent defensive power—eliminating 100% of SLHA silent drift in `no_l2` (`24 → 0`), dropping false pauses to `0/72`, and tightening `full` variance to `22.33 ± 0.58/24` with `123.0 ± 2.6` audit checks/run. Iteration 1 (`ad2dbbd`), historical single-replicate L3 runs (`044288c/b1308c3`), and pre-refactor `v3_r3_low` (`ef8719a`) remain archived. [Benchmark v3 report](../experiments/particle_benchmark/README.md)

## External benchmark and backend verification

Three HEPToolBench MadGraph card requests were each run with and without gates. All six lacked the requested standalone card. Backend completion was 2/3 gated and 3/3 ungated. task17's banner matched all six requested settings and scored 1.00. The current generation path routed card requests through simulation and analysis. task16 failed to import `U35_alphaScheme`. A separate Python 3 compatibility extension subsequently ran 100 SM dilepton events for each of the ten official UFO variants. [HEPToolBench report](../experiments/heptoolbench/README.md) · [UFO runtime verification](../experiments/ufo_compatibility/summary.json)
