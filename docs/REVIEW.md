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

On the audited Benchmark v3 suite (`mg5-pythia8-24-v3`, 24 blind LHC particle-level tasks adapted from ATLAS PMG topologies), we evaluated **5 arms × 3 replicates = 360 blind trials** on the post-audit workflow (`8f52d99`) using **`DeepSeek-V4.1-Flash (1214)` (`deepseek-flash`) with thinking disabled (`thinking=off`, 0 reasoning tokens, 0 API errors, 0 leaks)** and identical per-case paired hard-process and shower seeds (`mean ± 1 SD`, `ddof=1`):

- **`full` (L1+L2+L3)**: **20.33 ± 1.15/24 (84.7 ± 4.8%)** (reps 19, 21, 21), **0.00 ± 0.00 silent failures (0/72)**, 1.00 paused, 2.67 failed, **1,001.3 ± 97.1 calls / 12.96 ± 1.62M total tokens (`1.52M` non-cached)**, `2,136 ± 1,726 s`, **18/24** 3-of-3 consistency (22/24 union; rescues `wz-mixed-helicity` 3/3).
- **`no_l3` (L1+L2)**: **21.00 ± 1.73/24 (87.5 ± 7.2%)** (reps 23, 20, 20), **0.00 ± 0.00 silent failures (0/72)**, 0.33 paused, 2.67 failed (including `wz-mixed-helicity` 0/3 at 5,517/6,000 events), **852.0 ± 83.6 calls / 10.64 ± 1.55M total tokens (`1.29M` non-cached; `0.96×` shared-pass)**, `1,131 ± 98 s`, 18/24 3-of-3 consistency.
- **`no_l1` (L2+L3)**: **14.00 ± 2.00/24 (58.3 ± 8.3%)** (reps 14, 12, 16), **3.00 ± 2.00 silent failures/run (9/72, all Pythia-card errors)**, 7.00 failed, **1,016.7 ± 165.7 calls / 12.35 ± 2.43M total tokens (`1.42M` non-cached)**, `2,106 ± 2,013 s`, 7/24 3-of-3 consistency.
- **`no_l2` (L1+L3)**: **0.00 ± 0.00/24 (0.0 ± 0.0%)** (reps 0, 0, 0), **0.00 ± 0.00 silent failures (0/72)** (Gate 3 blocks every invalid free-hand card), 1.00 paused, 23.00 failed (step caps), **1,891.0 ± 31.0 calls / 34.12 ± 1.03M total tokens (`3.77M` non-cached; `2.63×` total)**, `383 ± 37 s`, 0/24 3-of-3 consistency.
- **`madagents_v3` (External, `arXiv:2601.21015, arXiv:2607.22813`, `MadGraphTeam/MadAgents@df24121`)**: **3.33 ± 1.15/24 (13.9 ± 4.8%)** (reps 4, 2, 4; 0 leak cases; standardized external Pythia 8 shower), **18.67 ± 1.53 silent failures/run (56/72 = 77.8%)**, **4,778.0 ± 549.9 LLM steps (`5,432.3` tool calls) / 489.61 ± 66.82M total tokens (`6.93 ± 0.56M` non-cached)** (**37.8× total / 45.2× shared-pass**), `3,895 ± 1,126 s` (4-case concurrency), **0/24** 3-of-3 consistency.

Without chain-of-thought reasoning (`thinking=off`), L1 prevents a 26.4 pp drop and 9/72 silent shower errors, L2 is completely indispensable (`0.0%` without L2), and L3 rescues short LHE runs (`wz-mixed-helicity` 3/3 vs 0/3) while keeping silent physics failures at **0/72** across both `full` and `no_l2` (vs **56/72** in `madagents_v3`).

In a paired **1-replicate (120-trial) low-thinking control** on the identical `DeepSeek-V4.1-Flash (1214)` model (`thinking=enabled`, `reasoning_effort=low`, 0 API errors, 0 leaks), enabling minimal reasoning paradoxically reduced `full` tokens **12.6×** (`12.96M → 1.03M` total, `0.43M` non-cached, `79` calls) by eliminating zero-CoT manual-lookup loops while lifting pass rate to **22/24 (91.7%, 1 silent, 1 `ask_user` pause)** vs `no_l3` (**22/24**, `2.40M`, failing `wz-mixed-helicity`), `no_l1` (**20/24**, `7.51M`), `no_l2` (**16/24**, `22.18M`, `24.5×` shared), and **MadAgents v3** (**13/24 [54.2%]**, **10 silent failures**, **23.47M** total / `1.45M` non-cached = `22.8×` vs `full`). [Benchmark v3 report](../experiments/particle_benchmark/README.md)

## Backend UFO verification

All ten official SMEFTsim 3.0.2 UFO variants pass end-to-end Python 3.10 + MadGraph 2.9.27 runtime generation (100 SM dilepton events each) with all 170 pinned source files unchanged. [UFO runtime verification](../experiments/ufo_compatibility/README.md)
