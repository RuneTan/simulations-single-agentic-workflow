# Benchmark v3: 3-Replicate Defense-Layer Ablation & MadAgents v3 Baseline

[中文](README.zh-CN.md) · [Experiments](../README.md)

Benchmark v3 (`mg5-pythia8-24-v3`) contains 24 blind LHC particle-level tasks (20 core and 4 extended) adapted from ATLAS PMG topologies under a unified LO MadGraph 2.9.27 + Pythia 8.317 (`MG5aMC_PY8_interface` 1.3, 13 TeV $pp$) protocol. Each case generates 5,000–20,000 candidate events graded independently against frozen $4\times$ reference samples (20,000–80,000 events) across hard-process, shower, and fiducial particle-level distributions (with clean truth jets excluding neutrinos and all prompt $e/\mu/\gamma$ by default, explicit $\Delta R(j,\ell)$ / $\Delta R(\ell,\ell')$ overlap removal where specified, and symmetric Collins–Soper axes).

To quantify each architectural safeguard and benchmark fairly against an external multi-agent system, we ran **5 arms × 3 replicates × 24 cases = 360 blind trials** on the post-audit workflow (`35fea7c`) using the identical model **`DeepSeek-V4.1-Flash (1214)` (`deepseek-flash`) with low thinking effort (`thinking: {"type": "enabled"}, reasoning_effort: "low"`, verified `0` API errors, `0` benchmark errors, and `0` leakage cases across all 360 trials)** and identical per-case paired hard-process and shower seeds:

- **L1 — Structured `parameter_form`**: UFO catalog-guided parameter extraction, schema normalization, and pre-card validation (`stages_plan._plan_parameters`).
- **L2 — Deterministic native card preparation**: Programmatic card export and SLHA/run-card filling via `prepare_confirmed` and `export_process` (`runtime.native_card_preparation`).
- **L3 — Independent physics checkers (Gates 1–4)**: Environment, specification, native-card/banner (including multiparticle PDG-set consistency, SLHA/`QNUMBERS` inventory, SM LO decay-chain width consistency with `DECAY ... Auto` support, and inactive auxiliary-propagator checks), and LHE sample checkers (including partonic $\sqrt{\hat{s}}$ and $t$-channel $\sqrt{-t}$ EFT-validity monitoring with a 1% $|w|$ review alert) with bounded automatic repair (`runtime.gates_enabled`).
- **External baseline — MadAgents v3** (`arXiv:2601.21015, arXiv:2607.22813`, `MadGraphTeam/MadAgents@df24121`): Isolated deployment (`opencode v2.4.6` + `deepseek-flash` via `opencode_deepseek_low.json`, upstream `pretrained-local-opencode` memory pack, isolated MG5 2.9.27 + SMEFTsim 3.0.2 copy, 0 leakage cases) evaluated under the identical prompts, paired seeds, standardized external Pythia 8.317 shower (`delivery/pythia_commands.cmnd`), and particle-level grader.

## 5-Arm × 3-Replicate Summary (`mean ± 1 SD`, `ddof=1`, 360 trials, `DeepSeek-V4.1-Flash 1214`, `thinking=low`)

| Arm | L1 / L2 / L3 | Physics pass (/24) | Replicates (R1, R2, R3) | Pass rate (%) | Silent physics failures | Paused | Failed | Calls / steps | Total tokens (non-cached) | Ratio vs `full` (total / shared) | Wall time (s) | 3-of-3 / Union |
|---|:---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`full`** | On / On / On | **22.67 ± 1.15** | 22, 24, 22 | **94.4 ± 4.8%** | **0.33 ± 0.58 (1/72)** | 0.67 ± 0.58 | 0.33 ± 0.58 | 104.0 ± 34.2 | **1.49 ± 0.69M** (`0.40M`) | **1.00×** / **1.00×** | 1,246 ± 60 | **21/24** · **24/24** |
| **`no_l3`** | On / On / Off | 22.33 ± 0.58 | 22, 23, 22 | 93.1 ± 2.4% | 0.00 ± 0.00 (0/72) | 0.67 ± 0.58 | 1.00 ± 0.00 | **87.7 ± 31.6** | **1.41 ± 0.87M** (`0.31M`) | 0.94× / 0.84× | **1,108 ± 71** | 21/24 · 23/24 |
| **`no_l1`** | Off / On / On | 19.67 ± 0.58 | 20, 19, 20 | 81.9 ± 2.4% | 1.00 ± 1.00 (3/72) | 0.33 ± 0.58 | 3.00 ± 1.00 | 425.3 ± 26.1 | 7.12 ± 0.57M (`1.02M`) | **4.77×** / **2.85×** | 1,856 ± 1,236 | 14/24 · 23/24 |
| **`no_l2`** | On / Off / On | 17.67 ± 1.53 | 16, 19, 18 | 73.6 ± 6.4% | 1.33 ± 1.15 (4/72) | 1.00 ± 1.73 | 4.00 ± 1.73 | 1,049.7 ± 190.8 | 24.41 ± 4.59M (`3.59M`) | **16.4×** / **19.9×** | 1,326 ± 39 | 12/24 · 23/24 |
| **`madagents_v3`** | External | **15.33 ± 2.52** | 13, 15, 18 | **63.9 ± 10.5%** | **8.33 ± 2.08 (25/72)** | 0.00 ± 0.00 | 0.33 ± 0.58 | 524.7 ± 50.5 | **28.85 ± 4.72M** (`1.56M`) | **19.3×** / **21.4×** | 1,870 ± 86 | **7/24** · 22/24 |

A silent physics failure is a delivery reported as complete by the system that fails independent physics grading. Prompt tokens include API cache hits; non-cached totals are shown alongside for billing transparency. MadAgents v3 averaged `643.7 ± 66.0` tool calls and `131,683 ± 13,372` reasoning tokens per 24-case run (`0` leakage cases across 72 trials) executed at 4-case concurrency (`--jobs 4 --cores 2`; workflow arms used `--jobs 6 --cores 2`). Note that the upstream `pretrained-local-opencode` memories were authored for MG5 3.7.x while execution is pinned to MG5 2.9.27 for identical generator/seed pairing; failure attribution confirms unzeroed MG5 default cuts and free-hand card drift dominate over version skew.

## Key Findings

1. **Full architecture (`L1+L2+L3`) achieves 94.4% pass rate, 24/24 union coverage, and only 1/72 silent physics failure at 1.49M tokens.** Across 72 blind trials, `full` delivered `22.67 ± 1.15/24` (including a `24/24` run in R2, `21/24` 3-of-3 consistency, and `24/24` union—the only arm to solve every benchmark case) at just `1.49M` total / `0.40M` non-cached tokens (`104` calls). Of its 4 non-passes across 72 trials, 2 were explicit `ask_user` scale-convention clarifications on `sm-dilepton-cut` (task text `choice 4` vs. `protocol.json` base `3`), 1 was an explicit step-cap stop (`charged-wh-eft` R3), and only 1 (`top-chromodipole` R1) was a silent failure.
2. **L3 (Gates 1–4) rescues incomplete LHE runs (`wz-mixed-helicity` 3/3 vs 0/3).** Without L3 (`no_l3`), `wz-mixed-helicity` failed `3/3` times (`5,517/6,000` short LHE records, `23/24` union), whereas `full` automatically detected and repaired the short sample `3/3` times.
3. **L1 and L2 provide large, orthogonal reliability and efficiency gains.** Disabling L1 (`no_l1`) drops pass rate by **12.5 percentage points** (`94.4%` → `81.9%`, 3-of-3 consistency `21/24` → `14/24`), increases total tokens **4.8×** (`7.12M`, `425` calls), and triples silent failures (`3/72`). Disabling L2 (`no_l2`) drops pass rate by **20.8 percentage points** (`73.6%`, 3-of-3 consistency `12/24`), inflates tokens **16.4× total / 19.9× shared** (`24.41M`, `1,050` calls), and quadruples silent failures (`4/72`).
4. **Structured single-agent guardrails substantially outperform unconstrained multi-agent execution (`MadAgents v3`).** Under identical model (`DeepSeek-V4.1-Flash 1214`, `reasoning_effort=low`), seeds, and grading, MadAgents v3 passed **63.9%** (`15.33/24`, **7/24** 3-of-3) while producing **8.33 silent failures/run (`25/72` = 34.7% of all trials)** and consuming **28.85M total tokens** (**19.3× total / 21.4× shared-pass**, `1.56M` non-cached = `3.9×` non-cached vs `full`). Failure attribution across its 26 non-passes is dominated by leftover MG5 default cuts and free-hand card errors (`16×` `pta=10.0`, `5×` `ptj=20.0`, `4×` `ptllmin=150.0`, `1×` `etaa=2.5`).

## Thinking-Mode Sensitivity (`thinking=off`, 3 Replicates = 360 Trials, `2026-12-18`)

We also evaluated the identical 360-trial design with thinking explicitly disabled (`thinking: {"type": "disabled"}`, verified `0` reasoning tokens across all 360 trials; full summary in [v41_nothink_sensitivity_summary.json](results/v41_nothink_sensitivity_summary.json)):

| Arm | `thinking=low` (Primary, 360 trials) | `thinking=off` (Sensitivity, 360 trials) | Key behavioral shift when thinking is disabled |
|---|---|---|---|
| **`full`** | **94.4 ± 4.8%** · `1/72` silent · **1.49M** | **84.7 ± 4.8%** · **0/72** silent · 12.96M | Graceful `-9.7 pp`, zero silent corruption; `1,001` calls due to `search_manual` loops |
| **`no_l3`** | 93.1 ± 2.4% · `0/72` silent · 1.41M | 87.5 ± 7.2% · `0/72` silent · 10.64M | Still fails `wz-mixed-helicity` `0/3` (`5,517/6,000` short LHE) |
| **`no_l1`** | 81.9 ± 2.4% · `3/72` silent · 7.12M | 58.3 ± 8.3% · **9/72** silent · 12.35M | `-23.6 pp`, 9 silent Pythia-card errors without `parameter_form` |
| **`no_l2`** | 73.6 ± 6.4% · `4/72` silent · 24.41M | **0.0 ± 0.0%** · **0/72** silent · 34.12M | Complete collapse without L2; Gate 3 still holds silent failures at `0/72` |
| **`madagents_v3`** | **63.9 ± 10.5%** · `25/72` silent · 28.85M | **13.9 ± 4.8%** · **56/72** silent · **489.61M** | Catastrophic `-50.0 pp` collapse, `77.8%` silent corruption, `17×` token explosion |

**Mechanistic note (full transparency)**: Under `thinking=off`, both independent harnesses exhibited severe tool-calling repetition loops: MadAgents v3 (`opencode`, completely independent codebase) spun into 300–905 step loops (`489.61M` tokens, `13.9%` pass), while in `workflow`, emitting 4 parallel `search_manual` calls on turn 1 interacted with `agent.py`'s 3-entry manual-excerpt eviction notice (`"search again if needed"`), triggering a 28-turn loop on 20/24 cases before the turn-28 budget reminder broke it. Enabling minimal reasoning (`thinking=low`) eliminates these loops entirely—cutting total tokens **8.7×** for `full` (`12.96M → 1.49M`) and **17.0×** for `madagents_v3` (`489.61M → 28.85M`) while lifting pass rates across every arm.

## Public Data & Figures

All 15 primary runs (**360 blind trials**, `DeepSeek-V4.1-Flash 1214`, `thinking=low`) plus the `thinking=off` 360-trial sensitivity summary are published below. Prompt tokens include cache hits (non-cached totals are in the summary JSONs); sample standard deviations use `ddof=1` across `n=3` replicates. Private answer cards, definitions, frozen reference samples, and per-run summaries stay local, fingerprinted in `provenance.json`.

[Round CSV](results/v3_ablation_rounds.csv) · [Case CSV](results/v3_ablation_cases.csv) · [Trial CSV](results/v3_ablation_trials.csv) · [Summary JSON (`thinking=low`)](results/v3_ablation_summary.json) · [Sensitivity Summary JSON (`thinking=off`)](results/v41_nothink_sensitivity_summary.json) · [Provenance](provenance.json)

![3-replicate physics pass rate and log-scale API token usage across ablation arms and MadAgents v3](figures/v3_ablation_overview.png)

![Per-case 3-replicate pass consistency matrix across all five arms](figures/v3_ablation_matrix.png)
