# Benchmark v3 and 3-replicate defense-layer ablation

[中文](README.zh-CN.md) · [Experiments](../README.md)

Benchmark v3 (`mg5-pythia8-24-v3`) contains 24 cases (20 core and 4 extended). Each case uses 5,000–16,000 candidate events and a reference sample of 20,000–64,000 events. The generator stack uses MadGraph 2.9.27, Pythia 8.317 and MG5aMC_PY8_interface 1.3 with two 6.5 TeV proton beams. A physics pass requires passing independent hard-process, shower and fiducial checks.

To isolate the contribution of each architectural safeguard and quantify run-to-run LLM stochasticity, we ran a **5-arm × 3-replicate ablation** (24 cases × 5 arms × 3 replicates = **360 blind trials** per iteration; **720 trials** across Iterations 1–2) using `deepseek-flash`, `thinking=low`, and identical matched per-case hard-process and shower seeds across all 15 runs:

- **L1 — Structured `parameter_form`**: UFO catalog-guided parameter extraction, schema normalization, and pre-card validation (`stages_plan._plan_parameters`).
- **L2 — Deterministic native card preparation**: Programmatic card export and SLHA/run-card filling via `prepare_confirmed` and `export_process` (`runtime.native_card_preparation`).
- **L3 — Deterministic checkers (Gates 1–4)**: Independent environment, specification, native-card/banner (including SLHA/QNUMBERS inventory audit as of `79f75c8`), and LHE sample checkers with bounded repair (`runtime.gates_enabled`).

## Iteration 2: 5-arm × 3-replicate summary (`79f75c8`, `mean ± 1 SD`, `ddof=1`, 360 trials)

| Arm | L1 / L2 / L3 | Physics pass (/24) | Replicates (R1, R2, R3) | Pass rate (%) | Silent physics failures | Paused | Failed | API calls | Total tokens | Shared-pass ratio vs `full` | 3-of-3 / Union |
|---|:---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`full`** | On / On / On | **22.33 ± 0.58** | 23, 22, 22 | **93.1 ± 2.4%** | 1.33 ± 0.58 | **0.00 ± 0.00** | 0.33 ± 0.58 | 128.0 ± 71.0 | **1.93 ± 1.70M** | **1.00×** | **19/24** · 24/24 |
| **`no_l3`** | On / On / Off | **23.00 ± 1.73** | 21, 24, 24 | **95.8 ± 7.2%** | 0.67 ± 1.15 | **0.00 ± 0.00** | 0.33 ± 0.58 | **119.0 ± 19.5** | **1.47 ± 0.34M** | 0.97 ± 0.31× | **21/24** · 24/24 |
| **`no_l1`** | Off / On / On | **21.67 ± 2.31** | 19, 23, 23 | **90.3 ± 9.6%** | **0.33 ± 0.58** | **0.00 ± 0.00** | 2.00 ± 1.73 | 735.7 ± 144.7 | 10.23 ± 2.72M | **6.70 ± 3.54×** | 17/24 · 24/24 |
| **`no_l2`** | On / Off / On | **19.33 ± 1.53** | 18, 21, 19 | **80.6 ± 6.4%** | **0.67 ± 0.58** | 0.33 ± 0.58 | 3.67 ± 1.15 | 1,152.0 ± 26.0 | **23.66 ± 0.70M** | **18.95 ± 9.32×** | **13/24** · 24/24 |
| **`none`** | Off / Off / Off | **14.00 ± 2.00** | 14, 16, 12 | **58.3 ± 8.3%** | **8.00 ± 3.61** | 0.67 ± 1.15 | 1.33 ± 0.58 | **1,181.3 ± 42.0** | **20.59 ± 1.40M** | **15.94 ± 9.75×** | **6/24** · 22/24 |

A silent physics failure is a delivery reported as complete by the workflow that fails independent physics grading. Across all 15 runs—and within each of `full`, `no_l3`, `no_l1`, and `no_l2` individually—union coverage reaches **24/24** distinct topologies (20/20 core, 4/4 extended; `full` scores **4/4 extended** in all 3 replicates). Note that `full` Replicates 1 and 2 were exceptionally lean (`0.93M` / `0.97M` tokens, `843 s` / `782 s`), while Replicate 3 had a single `ew-os-wwjj` job-timeout repair outlier (`3.89M` tokens, `4,098 s`, hitting the runner's `job_polls < 720` cap). Mean wall times per 24-case run are `1,908 ± 1,897 s` (`full`), `851 ± 81 s` (`no_l3`), `902 ± 21 s` (`no_l1`), `1,285 ± 425 s` (`no_l2`), and `1,191 ± 259 s` (`none`).

## Iteration 1 (`ad2dbbd`) → Iteration 2 (`79f75c8`) remediation impact

Diagnostics from Iteration 1 (`ad2dbbd`, 360 trials) revealed four general engineering flaws—actionable restriction error hints (`gate2_spec.py` / `catalog.py`), a Gate 3 native SLHA & `QNUMBERS` inventory blind spot (`gate3_cards.py`), transient UFO `__pycache__` false positives (`models/store.py`), and symbolic `me_frame="all_final_state"` parsing with `define` prefixes (`parameters.py`). All four were fixed in `79f75c8` and verified in a paired 360-trial Iteration 2 rerun:

| Arm | Iter. 1 → Iter. 2 Pass (/24) | Δ Pass | Iter. 1 → Iter. 2 Silent Fail | SLHA Silent (3-rep total) | Iter. 1 → Iter. 2 Paused | Iter. 1 → Iter. 2 3-of-3 |
|---|---:|---:|---:|---:|---:|---:|
| **`full`** | 21.67 ± 1.15 → **22.33 ± 0.58** | **+0.66** | 1.00 → 1.33 | 0 → 0 | 1.33 → **0.00** | 17 → **19/24** |
| **`no_l3`** | 23.33 ± 0.58 → **23.00 ± 1.73** | -0.33 | 0.00 → 0.67 | 0 → 0 | 0.33 → **0.00** | 22 → **21/24** |
| **`no_l1`** | 19.67 ± 1.53 → **21.67 ± 2.31** | **+2.00** | 0.67 → **0.33** | 0 → 0 | 0.33 → **0.00** | 13 → **17/24** |
| **`no_l2`** | 11.67 ± 3.06 → **19.33 ± 1.53** | **+7.66** | 8.67 → **0.67** | **24 → 0** | 0.67 → **0.33** | 2 → **13/24** |
| **`none`** | 11.67 ± 2.52 → **14.00 ± 2.00** | +2.33 | 10.33 → **8.00** | 28 → 21 | 0.33 → 0.67 | 3 → **6/24** |

## Key statistical findings across 720 blind trials

1. **L2 (deterministic native card preparation) remains the primary cost & fidelity pillar—and hardening Gate 3 proves L3's independent defensive power.** Without both L2 and L3 (`none`), accuracy collapses to **14.00 ± 2.00/24 (58.3%)** with **8.00 ± 3.61** silent physics failures (21/72 from `Native SLHA inventory differs`), only **6/24** 3-of-3 consistency, and **20.59 ± 1.40M** tokens. Adding Gate 3's SLHA/QNUMBERS inventory audit in `79f75c8` transformed `no_l2` (`L1+L3`): pass rate jumped **+31.9 pp** (`11.67 → 19.33/24`), silent failures dropped **92%** (`8.67 → 0.67`), SLHA silent drift dropped from **24/72 to 0/72**, and 3-of-3 consistency rose **2/24 → 13/24** via **7.3 ± 0.6** active L3 stage repairs/run—cleanly separating `no_l2` (`19.33`) from `none` (`14.00`). Even with Gate 3 rescuing fidelity, omitting L2 still inflates API tokens **>12×** (**23.66M vs 1.93M**; **18.95×** shared-pass).
2. **L1 (structured `parameter_form`) delivers a ~5–7× token reduction and suppresses step-cap failures.** Removing L1 (`no_l1`) inflates tokens from **1.93M → 10.23 ± 2.72M** (**6.70 ± 3.54×** shared-pass) and forces L3 into **17.0 ± 3.0** stage repairs/run while still incurring `2.00 ± 1.73` step-limit/JSON failures/run.
3. **L3 (Gates 1–4) eliminates false pauses after remediation, stabilizes variance, and protects against upstream degradation.** Fixing the restriction/frame hints dropped false pauses to **0/72** across `full`, `no_l3`, and `no_l1`. With all three layers active, `full` achieves **22.33 ± 0.58/24 (93.1 ± 2.4%)**—noticeably tighter run-to-run variance than `no_l3` (`23.00 ± 1.73/24`, `[21, 24, 24]`)—while recording **123.0 ± 2.6** auditable check artifacts/run and catching 100% of SLHA card corruptions if L2 is bypassed. Remaining low-reasoning semantic mis-mappings (`1.33/24` in `full`) motivate keeping the default single pre-run native card review (`/run`).

## Historical paired L3 ablation and pre-refactor baseline (2026-11-28)

The CSV and JSON archives also retain the earlier single-replicate L3-only paired ablation on commit `044288c/b1308c3` (`v3_ablation_low_on` 23/24, 0 silent vs `v3_ablation_low_off` 22/24, 1 silent) and the pre-refactor baseline `v3_r3_low` (`ef8719a`: 23/24, 5.06M tokens), labeled with `replicate=0`. Iteration 1's 360-trial aggregates (`ad2dbbd`) are archived inside `v3_ablation_summary.json` alongside `comparison_vs_iteration1`.

## Public data

All 15 Iteration 2 runs (360 trials on `79f75c8`) and 3 historical runs (72 trials) are exported below (`432` total trial rows). Prompt tokens include cache hits. Sample standard deviations use `ddof=1` across `n=3` replicates. Source hashes identify local summary files and the consolidated Iteration 2 report (plus archived Iteration 1 hashes). Private answer cards, definitions, reference samples and raw trajectories stay local.

[Round CSV](results/v3_ablation_rounds.csv) · [Case CSV](results/v3_ablation_cases.csv) · [Trial CSV](results/v3_ablation_trials.csv) · [Summary JSON](results/v3_ablation_summary.json) · [Provenance](provenance.json)

![Iteration 2 3-replicate physics pass counts and API token usage with error bars](figures/v3_ablation_overview.png)

![Iteration 2 3-replicate per-case pass consistency matrix across all five arms](figures/v3_ablation_matrix.png)
