# Workflow and experimental review

[中文](REVIEW.zh-CN.md) · [Entry point](../README.md) · [Tools](ToolList.md) · [Parameters](ParaList.md) · [Progress](PROGRESS.md) · [Experiments](../experiments/README.md)

## Workflow

One scoped Agent interprets requests, prepares cards, runs MadGraph, analyzes results, and explains outputs. LangGraph manages task state, background jobs, and handoffs. Five independent checkers verify the environment, request specification, native cards and LHE banners (including decay-chain SM LO width consistency and `DECAY ... Auto`), event samples (including partonic $\sqrt{\hat{s}}$ and $t$-channel $\sqrt{-t}$ EFT-validity monitoring with a 1% $|w|$ review alert), and experience admission. The tool and parameter pages define each contract.

```mermaid
flowchart LR
    A[Request and workspace] --> B[Environment and request checks]
    B --> C[Cards and review]
    C --> D[Launch and wait]
    D --> E[Sample and banner checks]
    E --> F[Analysis and delivery]
    F --> G[Experience admission when needed]
```

Passing checks advance the task. Repairable issues return to planning or card preparation for another check. For `needs_review`, the Agent binds its disposition to the specific checker, version, phase, and fingerprint (`accepted` advances, `repaired` rechecks, `deferred` pauses for user input). Two automated repairs are allowed by default. Particle-level tasks deliver verified LHE and HepMC2 samples with deterministic numerical readouts (including EFT validity and conditional forced-decay notices when applicable); custom analysis programs and figures can be enabled on request using clean truth jets excluding neutrinos and all prompt $e/\mu/\gamma$ by default.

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

- **`full` (L1+L2+L3)**: **23.00 ± 1.00/24 (95.8 ± 4.2%)** (reps 22, 23, 24; R3 `24/24`), **0.33 ± 0.58 silent failures (1/72)**, 0.33 paused, 0.33 failed, **167.3 ± 40.7 calls / 2.76 ± 0.74M tokens**, `1,132 ± 209 s`, **21/24** 3-of-3 consistency (24/24 union).
- **`no_l3` (L1+L2)**: **22.33 ± 1.15/24 (93.1 ± 4.8%)** (reps 23, 21, 23), 0.67 ± 1.15 silent failures, 1.00 explicit failure (unrepaired short LHE runs on `wz-mixed-helicity` 3/3 at 5,517/6,000 events), **109.3 ± 9.1 calls / 1.47 ± 0.25M tokens** (`1.11 ± 0.47×` shared-pass), 21/24 3-of-3 consistency.
- **`no_l1` (L2+L3)**: **22.00 ± 1.00/24 (91.7 ± 4.2%)** (reps 21, 22, 23), 1.00 ± 1.00 silent failures, `15.3 ± 1.5` L3 repairs/run, **695.0 ± 96.3 calls / 9.55 ± 2.15M tokens** (**6.13 ± 3.26×** shared-pass), 18/24 3-of-3 consistency.
- **`no_l2` (L1+L3)**: **18.67 ± 2.52/24 (77.8 ± 10.5%)** (reps 21, 16, 19), 0.67 ± 0.58 silent failures (2/72) via `11.0 ± 0.0` L3 repairs/run, **1,320.0 ± 84.8 calls / 28.93 ± 2.29M tokens** (**19.56 ± 12.87×** shared-pass), 12/24 3-of-3 consistency.
- **`madagents_v3` (External, `arXiv:2601.21015, arXiv:2607.22813`, `MadGraphTeam/MadAgents@df24121`)**: **14.00 ± 1.00/24 (58.3 ± 4.2%)** (reps 15, 14, 13; 0 leak cases; standardized external Pythia 8 shower), **9.67 ± 0.58 silent failures/run (29/72)**, **1,923.0 ± 234.0 LLM steps (`2,332.3` tool calls) / 157.12 ± 22.77M total tokens (`4.54 ± 1.00M` non-cached)** (**57× total / 210.0 ± 100.1× shared-pass**), `12,534 ± 1,174 s` (~3.5 h/run), 7/24 3-of-3 consistency.

Together, L1 cuts shared-pass token usage ~6×, L2 cuts tokens >10× total (~20× shared) and prevents free-hand card drift, and L3 rescues incomplete LHE runs (`95.8%` vs `93.1%`) while cutting silent physics failures in half (`1/72` in `full` vs `29/72` in `madagents_v3`). [Benchmark v3 report](../experiments/particle_benchmark/README.md)

## Backend UFO verification

All ten official SMEFTsim 3.0.2 UFO variants pass end-to-end Python 3.10 + MadGraph 2.9.27 runtime generation (100 SM dilepton events each) with all 170 pinned source files unchanged. [UFO runtime verification](../experiments/ufo_compatibility/README.md)
