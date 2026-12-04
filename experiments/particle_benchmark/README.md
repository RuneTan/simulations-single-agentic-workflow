# Benchmark v3 and 3-replicate orthogonal defense-layer ablation

[中文](README.zh-CN.md) · [Experiments](../README.md)

Benchmark v3 (`mg5-pythia8-24-v3`) contains 24 cases (20 core and 4 extended). Each case uses 5,000–16,000 candidate events and a reference sample of 20,000–64,000 events. The generator stack uses MadGraph 2.9.27, Pythia 8.317 and MG5aMC_PY8_interface 1.3 with two 6.5 TeV proton beams. A physics pass requires passing independent hard-process, shower and fiducial checks.

To isolate the contribution of each architectural safeguard and quantify run-to-run LLM stochasticity, we ran a **5-arm × 3-replicate orthogonal ablation** (24 cases × 5 arms × 3 replicates = **360 blind trials**) on a single frozen pure-English source commit (`ad2dbbd`), using `deepseek-flash`, `thinking=low`, and identical matched per-case hard-process and shower seeds across all 15 runs:

- **L1 — Structured `parameter_form`**: UFO catalog-guided parameter extraction, schema normalization, and pre-card validation (`stages_plan._plan_parameters`).
- **L2 — Deterministic native card preparation**: Programmatic card export and SLHA/run-card filling via `prepare_confirmed` and `export_process` (`runtime.native_card_preparation`).
- **L3 — Deterministic checkers (Gates 1–4)**: Independent environment, specification, native-card/banner, and LHE sample checkers with bounded repair (`runtime.gates_enabled`).

## 5-arm × 3-replicate summary (`ad2dbbd`, `mean ± 1 SD`, `ddof=1`, 360 trials)

| Arm | L1 / L2 / L3 | Physics pass (/24) | Replicates (R1, R2, R3) | Pass rate (%) | Silent physics failures | Paused | Failed | API calls | Total tokens | Shared-pass ratio vs `full` | 3-of-3 / Union |
|---|:---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`full`** | On / On / On | **21.67 ± 1.15** | 21, 21, 23 | **90.3 ± 4.8%** | 1.00 ± 1.00 | 1.33 ± 1.53 | **0.00 ± 0.00** | 141.0 ± 18.2 | **1.77 ± 0.41M** | **1.00×** | 17/24 · 24/24 |
| **`no_l3`** | On / On / Off | **23.33 ± 0.58** | 23, 23, 24 | **97.2 ± 2.4%** | **0.00 ± 0.00** | 0.33 ± 0.58 | 0.33 ± 0.58 | **117.0 ± 22.6** | **1.35 ± 0.34M** | 0.84 ± 0.38× | **22/24** · 24/24 |
| **`no_l1`** | Off / On / On | **19.67 ± 1.53** | 18, 21, 20 | 81.9 ± 6.4% | 0.67 ± 0.58 | 0.33 ± 0.58 | 3.33 ± 0.58 | 681.7 ± 59.8 | 9.83 ± 1.76M | **4.86 ± 0.32×** | 13/24 · 24/24 |
| **`no_l2`** | On / Off / On | **11.67 ± 3.06** | 11, 15, 9 | 48.6 ± 12.7% | **8.67 ± 3.21** | 0.67 ± 0.58 | 3.00 ± 1.00 | 1,087.0 ± 58.2 | **22.28 ± 0.75M** | **12.77 ± 3.75×** | **2/24** · 21/24 |
| **`none`** | Off / Off / Off | **11.67 ± 2.52** | 14, 9, 12 | 48.6 ± 10.5% | **10.33 ± 2.52** | 0.33 ± 0.58 | 1.67 ± 0.58 | **1,221.7 ± 57.0** | **22.25 ± 0.87M** | **17.35 ± 1.84×** | **3/24** · 20/24 |

A silent physics failure is a delivery reported as complete by the workflow that fails independent physics grading. Across all 15 runs (and within each of `full`, `no_l3`, and `no_l1` individually over 3 replicates), union coverage reaches **24/24** distinct topologies (20/20 core, 4/4 extended). Mean wall times per 24-case run are `897 ± 116 s` (`full`), `965 ± 78 s` (`no_l3`), `1,944 ± 1,664 s` (`no_l1`, with Rep 3 `ew-os-wwjj` hitting the 3,600 s job timeout), `1,276 ± 221 s` (`no_l2`), and `1,158 ± 61 s` (`none`).

## Key statistical findings across 3 replicates

1. **L2 (deterministic card preparation) is overwhelmingly the primary pillar for both physical fidelity and token efficiency.** Disabling L2 collapses mean physics pass counts by **10–12 cases** (`11.67 ± 3.06` in `no_l2`, `11.67 ± 2.52` in `none`, both **48.6%**), destroys 3-of-3 consistency (**2/24** in `no_l2` and **3/24** in `none` vs **17–22/24** with L1+L2), explodes silent physics failures to **8.67 ± 3.21** (`no_l2`) and **10.33 ± 2.52** (`none`), and inflates total token cost to **22.28 ± 0.75M** and **22.25 ± 0.87M** (**12.8× to 17.4×** shared-pass ratio vs `full`). Across 3 replicates, the dominant failure mode without L2 is `Native SLHA inventory differs` (**24 of 37** non-passes in `no_l2`, **28 of 37** in `none`), caused by free-hand Card Agent edits to `param_card.dat` (injecting restricted zero blocks such as `Block Wolfenstein` and light-fermion Yukawa entries) that Gate 3's value checks do not reject. Unconstrained Card Agents in `no_l2` (Rep 1) and `none` (Rep 2) also left stray `__pycache__/*.pyc` files inside the shared `SMEFTsim_U35_MwScheme_UFO` directory (cleaned between arms), highlighting L2's environment-hygiene role.
2. **L1 (structured `parameter_form`) delivers a rock-solid ~5× token reduction and prevents planning step exhaustion.** Disabling L1 alone (`no_l1`) lowers passes to **19.67 ± 1.53/24 (81.9%)**, lowers 3-of-3 consistency to **13/24**, raises explicit runtime failures to **3.33 ± 0.58/run** (8 of 13 non-passes are `plan_resolve`/`prepare_cards` step-limit exhaustions, heavily concentrated on SMEFTsim tasks), and inflates tokens to **9.83 ± 1.76M** (**4.86 ± 0.32×** `full` on shared-pass cases, a **79.4 ± 1.4%** reduction by L1). Without L1, downstream L3 stage repairs rise from **0.0** (`full`) to **13.3 ± 3.1/run** (`no_l1`).
3. **L3 (Gates 1–4) provides active repair, zero runtime crashes, and strict auditability — while 3 replicates expose an honest blind-mode trade-off at `thinking=low`.**
   - When upstream planning is unconstrained (`no_l1`), L3 actively rescues runs with **13.3 ± 3.1** stage repairs per run, keeping silent physics failures down to **0.67 ± 0.58/run**.
   - When **both L1 and L2 are active**, L1+L2 already shoulder the bulk of structural reliability: `no_l3` achieved **23.33 ± 0.58/24** (including a **24/24** sweep in Rep 3) with **0.00 ± 0.00** silent failures across 72 trials, whereas `full` achieved **21.67 ± 1.15/24** with **0.00 ± 0.00** runtime crashes and **115.0 ± 6.6** auditable check records per run.
   - Across 72 `full` trials, **4 of the 7 non-passes** were conservative safe stops (`paused_parameter_review`: 3 from `model selection: default` on SMEFTsim UFOs, 1 from polarization rest-frame validation on `sm-ww-decays`), triggered because `gates_enabled=true` enforces strict `check_physics` validation inside `parameters.build_review()` rather than guessing in zero-human automation. The remaining **3 non-passes** were syntactically valid semantic mis-mappings (`ew-ss-emu-vvjj` `ptl=0.0`, `sm-wz-trilepton` channels, Rep 3 `wwz-born` `cut_decays=True`), underscoring why the default interactive workflow retains a single pre-run native card review (`/run`).
   - Across 3 replicates, the shared-pass token ratio `no_l3 / full` averaged **0.84 ± 0.38×** (per replicate: `1.23×`, `0.83×`, `0.46×`), showing that with L1+L2 already on, L3 adds no systematic token overhead beyond normal LLM retry variance.

## Historical paired L3 ablation and pre-refactor baseline (2026-11-28)

The CSV and JSON archives also retain the earlier single-replicate L3-only paired ablation on commit `044288c/b1308c3` (`v3_ablation_low_on` 23/24, 0 silent vs `v3_ablation_low_off` 22/24, 1 silent) and the pre-refactor baseline `v3_r3_low` (`ef8719a`: 23/24, 5.06M tokens), labeled with `replicate=0`.

## Public data

All 15 orthogonal runs (360 trials) and 3 historical runs (72 trials) are exported below (`432` total trial rows). Prompt tokens include cache hits. Sample standard deviations use `ddof=1` across `n=3` replicates. Source hashes identify local summary files and the consolidated 3-replicate report. Private answer cards, definitions, reference samples and raw trajectories stay local.

[Round CSV](results/v3_ablation_rounds.csv) · [Case CSV](results/v3_ablation_cases.csv) · [Trial CSV](results/v3_ablation_trials.csv) · [Summary JSON](results/v3_ablation_summary.json) · [Provenance](provenance.json)

![3-replicate physics pass counts and API token usage with error bars](figures/v3_ablation_overview.png)

![3-replicate per-case pass consistency matrix across all five orthogonal arms](figures/v3_ablation_matrix.png)
