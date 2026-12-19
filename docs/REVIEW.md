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

On the audited Benchmark v3 suite (`mg5-pythia8-24-v3`, 24 blind LHC particle-level tasks adapted from ATLAS PMG topologies), we evaluated **5 arms × 3 replicates = 360 blind trials** on the post-audit workflow (`35fea7c`) using **`DeepSeek-V4.1-Flash (1214)` (`deepseek-flash`) with low thinking effort (`thinking=enabled`, `reasoning_effort=low`, 0 API errors, 0 benchmark errors, 0 leaks)** and identical per-case paired hard-process and shower seeds (`mean ± 1 SD`, `ddof=1`):

- **`full` (L1+L2+L3)**: **22.67 ± 1.15/24 (94.4 ± 4.8%)** (reps 22, 24, 22; R2 `24/24`), **0.33 ± 0.58 silent failures (1/72)**, 0.67 paused (`ask_user` scale check on `sm-dilepton-cut`), 0.33 failed, **104.0 ± 34.2 calls / 1.49 ± 0.69M total tokens (`0.40M` non-cached)**, `1,246 ± 60 s`, **21/24** 3-of-3 consistency (**24/24** union; rescues `wz-mixed-helicity` 3/3).
- **`no_l3` (L1+L2)**: **22.33 ± 0.58/24 (93.1 ± 2.4%)** (reps 22, 23, 22), 0.00 silent failures, 0.67 paused, 1.00 failed (`wz-mixed-helicity` 0/3 at 5,517/6,000 events), **87.7 ± 31.6 calls / 1.41 ± 0.87M total tokens (`0.31M` non-cached; `0.84×` shared-pass)**, `1,108 ± 71 s`, 21/24 3-of-3 consistency (23/24 union).
- **`no_l1` (L2+L3)**: **19.67 ± 0.58/24 (81.9 ± 2.4%)** (reps 20, 19, 20), 1.00 ± 1.00 silent failures (3/72), 3.00 failed, **425.3 ± 26.1 calls / 7.12 ± 0.57M total tokens (`1.02M` non-cached; `4.77×` total / `2.85×` shared)**, `1,856 ± 1,236 s`, 14/24 3-of-3 consistency.
- **`no_l2` (L1+L3)**: **17.67 ± 1.53/24 (73.6 ± 6.4%)** (reps 16, 19, 18), 1.33 ± 1.15 silent failures (4/72), 4.00 failed, **1,049.7 ± 190.8 calls / 24.41 ± 4.59M total tokens (`3.59M` non-cached; `16.4×` total / `19.9×` shared)**, `1,326 ± 39 s`, 12/24 3-of-3 consistency.
- **`madagents_v3` (External, `arXiv:2601.21015, arXiv:2607.22813`, `MadGraphTeam/MadAgents@df24121`)**: **15.33 ± 2.52/24 (63.9 ± 10.5%)** (reps 13, 15, 18; 0 leak cases; standardized external Pythia 8 shower), **8.33 ± 2.08 silent failures/run (25/72 = 34.7%)**, **524.7 ± 50.5 LLM steps (`643.7` tool calls) / 28.85 ± 4.72M total tokens (`1.56M` non-cached)** (**19.3× total / 21.4× shared-pass**), `1,870 ± 86 s` (4-case concurrency), **7/24** 3-of-3 consistency.

Together, L1 adds +12.5 pp and cuts total tokens 4.8×, L2 adds +20.8 pp and cuts tokens 16.4× total (19.9× shared), and L3 rescues short LHE runs (`wz-mixed-helicity` 3/3 vs 0/3) while `full` reduces silent physics failures 25× compared to `madagents_v3` (`1/72` vs `25/72`). In a companion **360-trial `thinking=off` sensitivity run** (`results/v41_nothink_sensitivity_summary.json`), disabling thinking degraded `full` gracefully to **84.7%** (`0/72` silent, `12.96M` tokens) while collapsing `no_l2` to **0.0%** and `madagents_v3` to **13.9%** (`56/72` silent, `489.61M` tokens) due to zero-CoT tool-calling loops (amplified in `workflow` by `agent.py`'s 3-entry `search_manual` eviction). [Benchmark v3 report](../experiments/particle_benchmark/README.md)

## Backend UFO verification

All ten official SMEFTsim 3.0.2 UFO variants pass end-to-end Python 3.10 + MadGraph 2.9.27 runtime generation (100 SM dilepton events each) with all 170 pinned source files unchanged. [UFO runtime verification](../experiments/ufo_compatibility/README.md)
