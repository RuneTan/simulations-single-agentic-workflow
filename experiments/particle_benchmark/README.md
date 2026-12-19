# Benchmark v3: 3-Replicate Defense-Layer Ablation & MadAgents v3 Baseline

[中文](README.zh-CN.md) · [Experiments](../README.md)

Benchmark v3 (`mg5-pythia8-24-v3`) contains 24 blind LHC particle-level tasks (20 core and 4 extended) adapted from ATLAS PMG topologies under a unified LO MadGraph 2.9.27 + Pythia 8.317 (`MG5aMC_PY8_interface` 1.3, 13 TeV $pp$) protocol. Each case generates 5,000–20,000 candidate events graded independently against frozen $4\times$ reference samples (20,000–80,000 events) across hard-process, shower, and fiducial particle-level distributions (with clean truth jets excluding neutrinos and all prompt $e/\mu/\gamma$ by default, explicit $\Delta R(j,\ell)$ / $\Delta R(\ell,\ell')$ overlap removal where specified, and symmetric Collins–Soper axes).

To quantify each architectural safeguard and benchmark against an external multi-agent system without chain-of-thought reasoning budgets, we ran **5 arms × 3 replicates × 24 cases = 360 blind trials** on the post-audit workflow (`8f52d99`) using the identical model **`DeepSeek-V4.1-Flash (1214)` (`deepseek-flash`) with thinking explicitly disabled (`thinking: {"type": "disabled"}`, verified 0 reasoning tokens, 0 API errors, and 0 leakage cases across all 360 trials)** and identical per-case paired hard-process and shower seeds:

- **L1 — Structured `parameter_form`**: UFO catalog-guided parameter extraction, schema normalization, and pre-card validation (`stages_plan._plan_parameters`).
- **L2 — Deterministic native card preparation**: Programmatic card export and SLHA/run-card filling via `prepare_confirmed` and `export_process` (`runtime.native_card_preparation`).
- **L3 — Independent physics checkers (Gates 1–4)**: Environment, specification, native-card/banner (including multiparticle PDG-set consistency, SLHA/`QNUMBERS` inventory, SM LO decay-chain width consistency with `DECAY ... Auto` support, and inactive auxiliary-propagator checks), and LHE sample checkers (including partonic $\sqrt{\hat{s}}$ and $t$-channel $\sqrt{-t}$ EFT-validity monitoring with a 1% $|w|$ review alert) with bounded automatic repair (`runtime.gates_enabled`).
- **External baseline — MadAgents v3** (`arXiv:2601.21015, arXiv:2607.22813`, `MadGraphTeam/MadAgents@df24121`): Isolated deployment (`opencode v2.4.6` + `deepseek-flash` with `options.thinking={"type":"disabled"}`, upstream `pretrained-local-opencode` memory pack, isolated MG5 2.9.27 + SMEFTsim 3.0.2 copy, 0 leakage cases) evaluated under the identical prompts, paired seeds, standardized external Pythia 8.317 shower (`delivery/pythia_commands.cmnd`), and particle-level grader.

## 5-Arm × 3-Replicate Summary (`mean ± 1 SD`, `ddof=1`, 360 trials, `DeepSeek-V4.1-Flash 1214`, `thinking=off`)

| Arm | L1 / L2 / L3 | Physics pass (/24) | Replicates (R1, R2, R3) | Pass rate (%) | Silent physics failures | Paused | Failed | Calls / steps | Total tokens (non-cached) | Ratio vs `full` (total / shared) | Wall time (s) | 3-of-3 / Union |
|---|:---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`full`** | On / On / On | **20.33 ± 1.15** | 19, 21, 21 | **84.7 ± 4.8%** | **0.00 ± 0.00 (0/72)** | 1.00 ± 1.00 | 2.67 ± 0.58 | 1,001.3 ± 97.1 | **12.96 ± 1.62M** (`1.52M`) | **1.00×** / **1.00×** | 2,136 ± 1,726 | **18/24** · 22/24 |
| **`no_l3`** | On / On / Off | 21.00 ± 1.73 | 23, 20, 20 | 87.5 ± 7.2% | **0.00 ± 0.00 (0/72)** | 0.33 ± 0.58 | 2.67 ± 1.53 | **852.0 ± 83.6** | **10.64 ± 1.55M** (`1.29M`) | 0.82× / 0.96× | **1,131 ± 98** | 18/24 · 23/24 |
| **`no_l1`** | Off / On / On | 14.00 ± 2.00 | 14, 12, 16 | 58.3 ± 8.3% | **3.00 ± 2.00 (9/72)** | 0.00 ± 0.00 | 7.00 ± 0.00 | 1,016.7 ± 165.7 | 12.35 ± 2.43M (`1.42M`) | 0.95× / 0.89× | 2,106 ± 2,013 | 7/24 · 22/24 |
| **`no_l2`** | On / Off / On | **0.00 ± 0.00** | 0, 0, 0 | **0.0 ± 0.0%** | **0.00 ± 0.00 (0/72)** | 1.00 ± 0.00 | 23.00 ± 0.00 | 1,891.0 ± 31.0 | 34.12 ± 1.03M (`3.77M`) | **2.63×** / N/A | 383 ± 37 | 0/24 · 0/24 |
| **`madagents_v3`** | External | **3.33 ± 1.15** | 4, 2, 4 | **13.9 ± 4.8%** | **18.67 ± 1.53 (56/72)** | 0.00 ± 0.00 | 2.00 ± 1.00 | 4,778.0 ± 549.9 | **489.61 ± 66.82M** (`6.93M`) | **37.8×** / **45.2×** | 3,895 ± 1,126 | **0/24** · 7/24 |

A silent physics failure is a delivery reported as complete by the system that fails independent physics grading. Prompt tokens include API cache hits; non-cached totals are shown alongside for billing transparency. MadAgents v3 averaged `5,432.3 ± 561.6` tool calls per 24-case run (`0` leakage cases, `0` reasoning tokens across 72 trials) executed at 4-case concurrency (`--jobs 4 --cores 2`; workflow arms used `--jobs 6 --cores 2`). Note that the upstream `pretrained-local-opencode` memories were authored for MG5 3.7.x while execution is pinned to MG5 2.9.27 for identical generator/seed pairing; failure attribution confirms unzeroed MG5 default cuts and free-hand card drift dominate over version skew.

## Key Findings

1. **Deterministic guardrails maintain 84.7% pass rate and strictly 0/72 silent physics failures even with thinking disabled.** Across 72 blind trials, `full` (`L1+L2+L3`) delivered `20.33 ± 1.15/24` (`18/24` 3-of-3 consistency, `22/24` union) with **zero silent physics failures**: every single non-pass (`11/72`) was an explicit, transparent stop (`7` `prepare_cards` 48-step caps, `3` `awaiting_user` parameter-validation pauses on invalid non-thinking EFT specs such as squared orders inside decay chains or misapplied `parton_scope`, and `1` background job timeout on `ew-wzjj` R2).
2. **L3 rescues short LHE runs (`wz-mixed-helicity` 3/3 vs 0/3) and guarantees 0/72 silent failures even under complete L2 collapse.** While `no_l3` (`87.5 ± 7.2%`) overlapped with `full` within 1 SD on total pass count because it avoided Gate 2 validation pauses/repairs that can exhaust step budgets without chain-of-thought, `no_l3` failed `wz-mixed-helicity` `3/3` times (`5,517/6,000` short LHE records) whereas `full` rescued it `3/3` times. More strikingly, when L2 is removed (`no_l2`), Gate 3 blocked every malformed hand-edited card (`0/72` silent failures).
3. **Without chain-of-thought, L1 and L2 become strictly load-bearing for physics correctness.** Disabling L1 (`no_l1`) drops pass rate by **26.4 percentage points** (`84.7%` → `58.3%`, 3-of-3 consistency `18/24` → `7/24`) and introduces **9/72 silent physics failures** (all `Wrong executed Pythia card` from dropped/corrupted shower overrides). Disabling L2 (`no_l2`) collapses pass rate completely to **0.0% (`0/72`)** because a non-thinking model cannot hand-author valid MG5 cards within 48 steps (`69/72` step-cap failures, `34.12M` tokens).
4. **Unconstrained multi-agent execution (`MadAgents v3`) suffers catastrophic silent corruption without thinking.** Under identical model (`DeepSeek-V4.1-Flash 1214`, `thinking=off`), seeds, and grading, MadAgents v3 passed only **13.9%** (`3.33/24`, **0/24** 3-of-3 consistency) while producing **18.67 silent failures/run (`56/72` = 77.8% of all trials)** and burning **489.61M total tokens** (**37.8× total / 45.2× shared-pass**, `6.93M` non-cached = `4.6×` non-cached vs `full`). Failure attribution across its 62 non-passes is dominated by unzeroed MG5 default cuts (`37×` `pta=10`, `11×` `ptj=20`, `2×` `ptl=10`) plus active physics/card defects (`ptllmin=150`, `cut_decays=True`, duplicate `run_card` keys, wrong UFO restriction). Compared with the earlier `thinking=low` benchmark (`full` `95.8%` vs `madagents_v3` `58.3%`), disabling thinking degrades `full` gracefully (`-11.1 pp`, `0/72` silent) while collapsing `madagents_v3` (`-44.4 pp`, `77.8%` silent, `3.1×` higher token burn).

## Thinking-Effort Control (`thinking=low`, 1 Replicate = 120 Trials, `2026-12-19`)

To isolate the impact of minimal test-time reasoning on the exact same model (`DeepSeek-V4.1-Flash 1214`, wire payload `thinking={"type":"enabled"}, reasoning_effort="low"`) and post-audit codebase, we ran a paired **5-arm × 1-replicate (120 blind trials)** control (`0` API errors, `0` leaks, `116,442` MadAgents reasoning tokens verified):

| Arm | Physics pass (/24) | Pass rate (%) | Silent failures | Paused / Failed | Calls / steps | Total tokens (non-cached) | Ratio vs `full` (total / shared) | Wall time (s) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`full`** | **22/24** | **91.7%** | **1** | 1 / 0 | **79** | **1.03M** (`0.43M`) | **1.00×** / **1.00×** | 1,219 |
| **`no_l3`** | 22/24 | 91.7% | 0 | 1 / 1 | 123 | 2.40M (`0.42M`) | 2.33× / 1.07× | **1,141** |
| **`no_l1`** | 20/24 | 83.3% | 1 | 0 / 3 | 450 | 7.51M (`1.13M`) | 7.29× / 2.76× | 3,282 |
| **`no_l2`** | 16/24 | 66.7% | 2 | 3 / 3 | 940 | 22.18M (`3.12M`) | **21.5×** / **24.5×** | 1,305 |
| **`madagents_v3`** | **13/24** | **54.2%** | **10** | 0 / 1 | 468 (`570` tools) | **23.47M** (`1.45M`) | **22.8×** / **22.7×** | 1,944 |

Key takeaways comparing `thinking=off` vs. `thinking=low` on the identical `DeepSeek-V4.1-Flash (1214)` model:
- **Minimal reasoning is paradoxically 12.6× cheaper AND +7.0 pp more accurate for `full`**: enabling `reasoning_effort=low` eliminates zero-CoT `search_manual` repetition loops (`1,001` calls / `12.96M` tokens → **`79` calls / `1.03M` tokens**, `0.43M` non-cached), lifting `full` to **22/24 (91.7%)** (the single pause was a legitimate `ask_user` scale-convention check on `sm-dilepton-cut`, and L3 again rescued `wz-mixed-helicity` where `no_l3` failed with `5,517/6,000` short LHE records).
- **L1/L2/L3 cost-and-safety hierarchy holds across both reasoning regimes**: under `thinking=low`, removing L1 inflates tokens `7.3×` (`83.3%`), removing L2 inflates tokens `21.5×` (`24.5×` shared, `66.7%`), and external **MadAgents v3**—despite jumping from `13.9%` to `54.2%` and shrinking tokens `20.9×` vs `thinking=off`—still trails `full` by **37.5 pp** with **10/24 silent physics failures** (9× unzeroed `pta=10.0`, 1× `ptllmin=150.0`) and **22.8× total token cost** (`23.47M` vs `1.03M`).

## Public Data & Figures

All 15 runs (**360 blind trials**) from the 2026-12-18 `DeepSeek-V4.1-Flash (1214), thinking=off` campaign plus the 2026-12-19 1-replicate (**120-trial**) `thinking=low` control are published below. Prompt tokens include cache hits (non-cached totals are in the summary JSONs); sample standard deviations use `ddof=1` across `n=3` replicates. Private answer cards, definitions, frozen reference samples, and per-run summaries stay local, fingerprinted in `provenance.json`.

[Round CSV](results/v3_ablation_rounds.csv) · [Case CSV](results/v3_ablation_cases.csv) · [Trial CSV](results/v3_ablation_trials.csv) · [Summary JSON (`thinking=off`)](results/v3_ablation_summary.json) · [Control Summary JSON (`thinking=low`)](results/v41_low_control_summary.json) · [Provenance](provenance.json)

![3-replicate physics pass rate and log-scale API token usage across ablation arms and MadAgents v3](figures/v3_ablation_overview.png)

![Per-case 3-replicate pass consistency matrix across all five arms](figures/v3_ablation_matrix.png)
