# Workflow and experimental review

[中文](REVIEW.zh-CN.md) · [Entry point](../README.md) · [Tools](ToolList.md) · [Parameters](ParaList.md) · [Progress](PROGRESS.md) · [Experiments](../experiments/README.md)

## Workflow

One scoped Agent interprets requests, prepares cards, runs MadGraph, analyzes results, and explains outputs. LangGraph manages task state, background jobs, and handoffs. Five independent checkers verify the environment, request specification, native cards and LHE banners, event samples (including partonic $\sqrt{\hat{s}}$ EFT-validity monitoring), and experience admission. The tool and parameter pages define each contract.

```mermaid
flowchart LR
    A[Request and workspace] --> B[Environment and request checks]
    B --> C[Cards and review]
    C --> D[Launch and wait]
    D --> E[Sample and banner checks]
    E --> F[Analysis and delivery]
    F --> G[Experience admission when needed]
```

Passing checks advance the task. Repairable issues return to planning or card preparation for another check. For `needs_review`, the Agent binds its disposition to the specific checker, version, phase, and fingerprint (`accepted` advances, `repaired` rechecks, `deferred` pauses for user input). Two automated repairs are allowed by default. Particle-level tasks deliver verified LHE and HepMC2 samples with deterministic numerical readouts (including EFT validity and conditional forced-decay notices when applicable); custom analysis programs and figures can be enabled on request using ATLAS `AntiKt4TruthDressedWZJets` semantics by default.

## Execution and review

1. Use `./run.sh chat` for ordinary tasks. Batch runs call `create_task`, `run_task`, and `run_resume`. New tasks receive separate workspaces and record generation and analysis settings separately.
2. Exit 3 waits for an existing job; resuming queries the same `job_id`. Exit 5 waits for `user_decisions`. State, checkpoints, and logs stay in the task workspace.
3. For comparisons, freeze code, prompts, model, and paired seeds. Three orthogonal safeguards can be ablated independently: Layer 1 (structured `parameter_form`), Layer 2 (`runtime.native_card_preparation`, default `true`), and Layer 3 (`runtime.gates_enabled`, default `true`).
4. Start with `outputs.json`, `summary.json`, and `trajectory_summary.json`. Inspect native cards, banners, LHE, histograms, and `trajectory.jsonl` as needed. API input tokens include cache hits.
5. Retrieve shared experience first and persist candidates explicitly after Checker 5. Parallel campaigns allocate independent workspaces by process, parameter point, or seed.

```bash
./run.sh test -q
./.venv/bin/python -I -B scripts/check_deployment.py
```

## Benchmark v3: 3-replicate defense-layer ablation & MadAgents v3 baseline

On the audited Benchmark v3 suite (`mg5-pythia8-24-v3`, 24 blind LHC particle-level tasks adapted from ATLAS PMG topologies), we evaluated **5 arms × 3 replicates = 360 blind trials** using `deepseek-flash` (`thinking=low`) and identical per-case paired hard-process and shower seeds (`mean ± 1 SD`, `ddof=1`):

- **`full` (L1+L2+L3)**: **23.33 ± 1.15/24 (97.2 ± 4.8%)** (reps 22, 24, 24; two perfect 24/24 runs), **0.00 ± 0.00 silent failures (0/72)**, 0.33 paused, 0.33 failed, **141.7 ± 70.6 calls / 2.15 ± 1.37M tokens** (R2 clean 24/24 in **0.82M** tokens; R1/R3 mean reflects 3 free-card fallback trials), `1,132 ± 209 s`, **22/24** 3-of-3 consistency (24/24 union).
- **`no_l3` (L1+L2)**: **22.33 ± 0.58/24 (93.1 ± 2.4%)** (reps 22, 22, 23), 0.33 ± 0.58 silent failures, 1.33 explicit failures (unrepaired short LHE runs such as `wz-mixed-helicity` 3/3 at 5,517/6,000 events), **108.3 ± 8.5 calls / 1.46 ± 0.24M tokens** (`1.10 ± 0.46×` shared-pass), 21/24 3-of-3 consistency.
- **`no_l1` (L2+L3)**: **22.33 ± 0.58/24 (93.1 ± 2.4%)** (reps 22, 22, 23), 0.67 ± 0.58 silent failures, `16.0 ± 3.0` L3 repairs/run, **711.3 ± 109.2 calls / 9.91 ± 2.21M tokens** (**6.12 ± 2.26×** shared-pass), 19/24 3-of-3 consistency.
- **`no_l2` (L1+L3)**: **19.33 ± 2.08/24 (80.6 ± 8.7%)** (reps 21, 17, 20), **0.00 ± 0.00 silent failures (0/72)** via `10.3 ± 0.6` L3 repairs/run, **1,302.3 ± 101.7 calls / 28.31 ± 2.47M tokens** (**18.96 ± 12.20×** shared-pass), 14/24 3-of-3 consistency.
- **`madagents_v3` (External, `arXiv:2601.21015`)**: **13.33 ± 0.58/24 (55.6 ± 2.4%)** (reps 13, 14, 13; 0 leak cases), **10.33 ± 0.58 silent failures/run**, **1,832.3 ± 285.6 LLM steps (`2,241.0` tool calls) / 148.72 ± 27.90M tokens** (**69× total / 200.1 ± 108.2× shared-pass**), `12,211 ± 879 s` (~3.4 h/run), 7/24 3-of-3 consistency.

Together, L1 cuts token usage ~5–6×, L2 cuts tokens >13× total (19× shared) and prevents free-hand card drift, and L3 rescues incomplete LHE runs (`97.2%` vs `93.1%`) while holding silent physics failures at **0/72** in both `full` and `no_l2`. [Benchmark v3 report](../experiments/particle_benchmark/README.md)

## Backend UFO verification

All ten official SMEFTsim 3.0.2 UFO variants pass end-to-end Python 3.10 + MadGraph 2.9.27 runtime generation (100 SM dilepton events each) with all 170 pinned source files unchanged. [UFO runtime verification](../experiments/ufo_compatibility/README.md)
