# Benchmark v3: 3-Replicate Defense-Layer Ablation & MadAgents v3 Baseline

[中文](README.zh-CN.md) · [Experiments](../README.md)

Benchmark v3 (`mg5-pythia8-24-v3`) contains 24 blind LHC particle-level tasks (20 core and 4 extended) adapted from ATLAS PMG topologies under a unified LO MadGraph 2.9.27 + Pythia 8.317 (`MG5aMC_PY8_interface` 1.3, 13 TeV $pp$) protocol. Each case generates 5,000–16,000 candidate events graded independently against frozen $4\times$ reference samples (20,000–64,000 events) across hard-process, shower, and fiducial particle-level distributions (using ATLAS `AntiKt4TruthDressedWZJets` semantics and symmetric Collins–Soper axes).

To quantify each architectural safeguard and benchmark against an external multi-agent system, we ran **5 arms × 3 replicates × 24 cases = 360 blind trials** using the same model (`deepseek-flash`, `thinking=low`) and identical per-case paired hard-process and shower seeds:

- **L1 — Structured `parameter_form`**: UFO catalog-guided parameter extraction, schema normalization, and pre-card validation (`stages_plan._plan_parameters`).
- **L2 — Deterministic native card preparation**: Programmatic card export and SLHA/run-card filling via `prepare_confirmed` and `export_process` (`runtime.native_card_preparation`).
- **L3 — Independent physics checkers (Gates 1–4)**: Environment, specification, native-card/banner (including SLHA/`QNUMBERS` inventory and inactive auxiliary-propagator checks), and LHE sample checkers (including partonic $\sqrt{\hat{s}}$ EFT-validity monitoring) with bounded automatic repair (`runtime.gates_enabled`).
- **External baseline — MadAgents v3** (`arXiv:2601.21015`): Isolated deployment (`opencode` + `deepseek-flash`, `pretrained-local-opencode` memory pack, 0 leakage cases) evaluated under the identical prompts, seeds, and particle-level grader.

## 5-Arm × 3-Replicate Summary (`mean ± 1 SD`, `ddof=1`, 360 trials)

| Arm | L1 / L2 / L3 | Physics pass (/24) | Replicates (R1, R2, R3) | Pass rate (%) | Silent physics failures | Paused | Failed | Calls / steps | Total tokens | Shared-pass ratio vs `full` | Wall time (s) | 3-of-3 / Union |
|---|:---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`full`** | On / On / On | **23.33 ± 1.15** | 22, 24, 24 | **97.2 ± 4.8%** | **0.00 ± 0.00** | 0.33 ± 0.58 | 0.33 ± 0.58 | 141.7 ± 70.6 | **2.15 ± 1.37M** | **1.00×** | **1,132 ± 209** | **22/24** · 24/24 |
| **`no_l3`** | On / On / Off | 22.33 ± 0.58 | 22, 22, 23 | 93.1 ± 2.4% | 0.33 ± 0.58 | 0.00 ± 0.00 | 1.33 ± 0.58 | **108.3 ± 8.5** | **1.46 ± 0.24M** | 1.10 ± 0.46× | 1,642 ± 1,151 | 21/24 · 23/24 |
| **`no_l1`** | Off / On / On | 22.33 ± 0.58 | 22, 22, 23 | 93.1 ± 2.4% | 0.67 ± 0.58 | 0.00 ± 0.00 | 1.00 ± 1.00 | 711.3 ± 109.2 | 9.91 ± 2.21M | **6.12 ± 2.26×** | 1,300 ± 251 | 19/24 · 24/24 |
| **`no_l2`** | On / Off / On | 19.33 ± 2.08 | 21, 17, 20 | 80.6 ± 8.7% | **0.00 ± 0.00** | 0.00 ± 0.00 | 4.67 ± 2.08 | 1,302.3 ± 101.7 | 28.31 ± 2.47M | **18.96 ± 12.20×** | 1,739 ± 78 | 14/24 · 24/24 |
| **`madagents_v3`** | External | 13.33 ± 0.58 | 13, 14, 13 | 55.6 ± 2.4% | **10.33 ± 0.58** | 0.00 ± 0.00 | 0.33 ± 0.58 | 1,832.3 ± 285.6 | **148.72 ± 27.90M** | **200.1 ± 108.2×** (`69×` total) | 12,211 ± 879 | 7/24 · 21/24 |

A silent physics failure is a delivery reported as complete by the system that fails independent physics grading. MadAgents v3 also averaged `2,241.0 ± 480.7` tool calls and `4.40M` non-cached tokens per 24-case run (`0` leakage cases across 72 trials).

## Key Findings

1. **Full architecture (`L1+L2+L3`) achieves 97.2% pass rate with zero silent failures.** Across 72 blind trials, `full` delivered `23.33 ± 1.15/24` (`24/24` in both R2 and R3, `22/24` 3-of-3 consistency, `24/24` union) and **0/72 silent physics failures** (the only 2 non-passes in R1 were explicit: 1 step-cap failure on `wz-mixed-helicity` and 1 user-review pause on `vbf-h-cpodd`). In a clean run without free-card fallback (R2), `full` passed `24/24` in only **0.82M tokens** (`73` calls); the `2.15M` mean is driven by 3 fallback trials across R1/R3.
2. **L3 (Gates 1–4) rescues incomplete LHE runs and completely eliminates silent failures.** Without L3 (`no_l3`), pass rate drops from **97.2% to 93.1%** (`wz-mixed-helicity` failed 3/3 times with `5,517/6,000` short LHE records and `ew-os-wwjj` failed R1 with `3,307/5,000`, while `ew-wzjj` R2 produced 1 silent channel/order mismatch). Even when deterministic card compilation is disabled (`no_l2`), Gate 3 catches 100% of free-hand card corruptions, holding silent failures at **0/72** across all 72 `no_l2` trials (`10.3 ± 0.6` L3 repairs/run).
3. **L1 and L2 provide orthogonal order-of-magnitude cost reductions.** Disabling L1 (`no_l1`) increases token usage **6.1×** on shared passes (`9.91M`, `711` calls, `16.0 ± 3.0` L3 repairs/run) and introduces `0.67` silent failures/run. Disabling L2 (`no_l2`) inflates tokens **>13× total / 19× shared** (`28.31M`, `1,302` calls) and drops pass rate to `80.6%` due to 48-step preparation caps.
4. **Structured single-agent guardrails vastly outperform unconstrained multi-agent execution (`MadAgents v3`).** Under identical model, seeds, and grading, MadAgents v3 passed **55.6%** (`13.33/24`, `7/24` 3-of-3) with **10.33 silent failures/run** while consuming **148.72M tokens** (**69× total / 200× shared-pass**) and **~3.4 hours/run** (`12,211 s` vs `1,132 s`). Failure attribution across its 32 non-passes shows both substantive physics/card errors (misapplied `ptllmin=150`, active `ptj=20`, 3 duplicate run-card fields) and leftover inactive default cuts (`pta=10`, `etaa=2.5`) arising from free-hand card editing.

## Public Data & Figures

All 15 post-audit runs (**360 blind trials**) are published below. Prompt tokens include cache hits; sample standard deviations use `ddof=1` across `n=3` replicates. Private answer cards, definitions, reference samples, and raw trajectories stay local, fingerprinted in `provenance.json`.

[Round CSV](results/v3_ablation_rounds.csv) · [Case CSV](results/v3_ablation_cases.csv) · [Trial CSV](results/v3_ablation_trials.csv) · [Summary JSON](results/v3_ablation_summary.json) · [Provenance](provenance.json)

![3-replicate physics pass rate and log-scale API token usage across ablation arms and MadAgents v3](figures/v3_ablation_overview.png)

![Per-case 3-replicate pass consistency matrix across all five arms](figures/v3_ablation_matrix.png)
