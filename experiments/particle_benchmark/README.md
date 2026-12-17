# Benchmark v3: 3-Replicate Defense-Layer Ablation & MadAgents v3 Baseline

[中文](README.zh-CN.md) · [Experiments](../README.md)

Benchmark v3 (`mg5-pythia8-24-v3`) contains 24 blind LHC particle-level tasks (20 core and 4 extended) adapted from ATLAS PMG topologies under a unified LO MadGraph 2.9.27 + Pythia 8.317 (`MG5aMC_PY8_interface` 1.3, 13 TeV $pp$) protocol. Each case generates 5,000–20,000 candidate events graded independently against frozen $4\times$ reference samples (20,000–80,000 events) across hard-process, shower, and fiducial particle-level distributions (with clean truth jets excluding neutrinos and all prompt $e/\mu/\gamma$ by default, explicit $\Delta R(j,\ell)$ / $\Delta R(\ell,\ell')$ overlap removal where specified, and symmetric Collins–Soper axes).

To quantify each architectural safeguard and benchmark against an external multi-agent system, we ran **5 arms × 3 replicates × 24 cases = 360 blind trials** using the same model (`deepseek-flash`, `thinking=low`) and identical per-case paired hard-process and shower seeds (incorporating the post-third-audit targeted refresh: 30 local re-runs for `ew-os-wwjj` and `wwz-born` plus 105 re-gradings on existing HepMC2 outputs for 7 truth-only updates with 0 status flips):

- **L1 — Structured `parameter_form`**: UFO catalog-guided parameter extraction, schema normalization, and pre-card validation (`stages_plan._plan_parameters`).
- **L2 — Deterministic native card preparation**: Programmatic card export and SLHA/run-card filling via `prepare_confirmed` and `export_process` (`runtime.native_card_preparation`).
- **L3 — Independent physics checkers (Gates 1–4)**: Environment, specification, native-card/banner (including SLHA/`QNUMBERS` inventory, SM LO decay-chain width consistency with `DECAY ... Auto` support, and inactive auxiliary-propagator checks), and LHE sample checkers (including partonic $\sqrt{\hat{s}}$ and $t$-channel $\sqrt{-t}$ EFT-validity monitoring with a 1% $|w|$ review alert) with bounded automatic repair (`runtime.gates_enabled`).
- **External baseline — MadAgents v3** (`arXiv:2601.21015, arXiv:2607.22813`, `MadGraphTeam/MadAgents@df24121`): Isolated deployment (`opencode v2.4.6` + `deepseek-flash` with `reasoningEffort="low"`, upstream `pretrained-local-opencode` memory pack, isolated MG5 2.9.27 + SMEFTsim 3.0.2 copy, 0 leakage cases) evaluated under the identical prompts, paired seeds, standardized external Pythia 8.317 shower (`delivery/pythia_commands.cmnd`), and particle-level grader.

## 5-Arm × 3-Replicate Summary (`mean ± 1 SD`, `ddof=1`, 360 trials)

| Arm | L1 / L2 / L3 | Physics pass (/24) | Replicates (R1, R2, R3) | Pass rate (%) | Silent physics failures | Paused | Failed | Calls / steps | Total tokens | Shared-pass ratio vs `full` | Wall time (s) | 3-of-3 / Union |
|---|:---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`full`** | On / On / On | **23.00 ± 1.00** | 22, 23, 24 | **95.8 ± 4.2%** | **0.33 ± 0.58** | 0.33 ± 0.58 | 0.33 ± 0.58 | 167.3 ± 40.7 | **2.76 ± 0.74M** | **1.00×** | **1,132 ± 209** | **21/24** · 24/24 |
| **`no_l3`** | On / On / Off | 22.33 ± 1.15 | 23, 21, 23 | 93.1 ± 4.8% | 0.67 ± 1.15 | 0.00 ± 0.00 | 1.00 ± 0.00 | **109.3 ± 9.1** | **1.47 ± 0.25M** | 1.11 ± 0.47× | 1,642 ± 1,151 | 21/24 · 23/24 |
| **`no_l1`** | Off / On / On | 22.00 ± 1.00 | 21, 22, 23 | 91.7 ± 4.2% | 1.00 ± 1.00 | 0.00 ± 0.00 | 1.00 ± 1.00 | 695.0 ± 96.3 | 9.55 ± 2.15M | **6.13 ± 3.26×** | 1,300 ± 251 | 18/24 · 24/24 |
| **`no_l2`** | On / Off / On | 18.67 ± 2.52 | 21, 16, 19 | 77.8 ± 10.5% | 0.67 ± 0.58 | 0.00 ± 0.00 | 4.67 ± 2.08 | 1,320.0 ± 84.8 | 28.93 ± 2.29M | **19.56 ± 12.87×** | 1,739 ± 78 | 12/24 · 24/24 |
| **`madagents_v3`** | External | 14.00 ± 1.00 | 15, 14, 13 | 58.3 ± 4.2% | **9.67 ± 0.58** | 0.00 ± 0.00 | 0.33 ± 0.58 | 1,923.0 ± 234.0 | **157.12 ± 22.77M** | **210.0 ± 100.1×** (`57×` total) | 12,534 ± 1,174 | 7/24 · 22/24 |

A silent physics failure is a delivery reported as complete by the system that fails independent physics grading. MadAgents v3 also averaged `2,332.3 ± 391.3` tool calls and `4.54 ± 1.00M` non-cached tokens per 24-case run (`0` leakage cases across 72 trials); total tokens include API prompt-cache hits, and both figures are reported for fair comparison. Note that the upstream `pretrained-local-opencode` memories were authored for MG5 3.7.x while execution is pinned to MG5 2.9.27 for identical generator/seed pairing; per-trial failure attribution confirms substantive free-hand card defects dominate over version skew.

## Key Findings

1. **Full architecture (`L1+L2+L3`) achieves 95.8% pass rate with the lowest silent-failure rate (1/72).** Across 72 blind trials, `full` delivered `23.00 ± 1.00/24` (including a `24/24` run in R3, `21/24` 3-of-3 consistency, `24/24` union) and only `1/72` silent failure (`wwz-born` R2, where the planner placed fiducial jet selections into generator cuts, triggering a free-card `cut_decays=True` mismatch; the other two non-passes in R1 were explicit: 1 step-cap failure on `wz-mixed-helicity` and 1 user-review pause on `vbf-h-cpodd`).
2. **L3 (Gates 1–4) rescues incomplete LHE runs and cuts silent failures in half.** Without L3 (`no_l3`), pass rate drops from **95.8% to 93.1%** (`wz-mixed-helicity` failed 3/3 times with `5,517/6,000` short LHE records) while silent failures double (`0.67/run`). Even when deterministic card compilation is disabled (`no_l2`), Gate 3 repairs `11.0 ± 0.0` free-hand card defects per run, holding silent failures to `0.67/run` (`2/72`).
3. **L1 and L2 provide orthogonal order-of-magnitude cost reductions.** Disabling L1 (`no_l1`) increases token usage **6.1×** on shared passes (`9.55M`, `695` calls, `15.3 ± 1.5` L3 repairs/run) and raises silent failures to `1.00/run`. Disabling L2 (`no_l2`) inflates tokens **>10× total / ~20× shared** (`28.93M`, `1,320` calls) and drops pass rate to `77.8%` due to 48-step preparation caps.
4. **Structured single-agent guardrails vastly outperform unconstrained multi-agent execution (`MadAgents v3`).** Under identical model, seeds, and grading, MadAgents v3 passed **58.3%** (`14.00/24`, `7/24` 3-of-3) with **9.67 silent failures/run** (`29/72`) while consuming **157.12M tokens** (**57× total / 210× shared-pass**) and **~3.5 hours/run** (`12,534 s` vs `1,132 s`). Failure attribution across its 30 non-passes shows both substantive physics/card errors (misapplied `ptllmin=150`, active `ptj=20`, duplicate run-card fields such as `deltaeta`/`lpp1`) and leftover inactive default cuts (`pta=10`, `etaa=2.5`) arising from free-hand card editing.

## Public Data & Figures

All 15 post-audit runs (**360 blind trials**) are published below. Prompt tokens include cache hits; sample standard deviations use `ddof=1` across `n=3` replicates. Private answer cards, definitions, reference samples, and raw trajectories stay local, fingerprinted in `provenance.json`.

[Round CSV](results/v3_ablation_rounds.csv) · [Case CSV](results/v3_ablation_cases.csv) · [Trial CSV](results/v3_ablation_trials.csv) · [Summary JSON](results/v3_ablation_summary.json) · [Provenance](provenance.json)

![3-replicate physics pass rate and log-scale API token usage across ablation arms and MadAgents v3](figures/v3_ablation_overview.png)

![Per-case 3-replicate pass consistency matrix across all five arms](figures/v3_ablation_matrix.png)
