# Benchmark v3 and orthogonal defense-layer ablation

[中文](README.zh-CN.md) · [Experiments](../README.md)

Benchmark v3 (`mg5-pythia8-24-v3`) contains 24 cases (20 core and 4 extended). Each case uses 5,000–16,000 candidate events and a reference sample of 20,000–64,000 events. The generator stack uses MadGraph 2.9.27, Pythia 8.317 and MG5aMC_PY8_interface 1.3 with two 6.5 TeV proton beams. A physics pass requires passing independent hard-process, shower and fiducial checks.

To isolate the contribution of each architectural safeguard rather than only the final checkers, we ran a **5-arm orthogonal ablation** (24 cases × 5 arms = **120 trials**) on a single frozen pure-English commit (`ad2dbbd`), using `deepseek-flash`, `thinking=low`, and matched per-case hard-process and shower seeds:

- **L1 — Structured `parameter_form`**: UFO catalog-guided parameter extraction, schema normalization, and pre-card validation (`stages_plan._plan_parameters`).
- **L2 — Deterministic native card preparation**: Programmatic card export and SLHA/run-card filling via `prepare_confirmed` and `export_process` (`runtime.native_card_preparation`).
- **L3 — Deterministic checkers (Gates 1–4)**: Independent environment, specification, native-card/banner, and LHE sample checkers with bounded repair (`runtime.gates_enabled`).

## 5-arm orthogonal ablation (`ad2dbbd`, 120 trials)

| Arm | L1 | L2 | L3 | Completed | Physics pass | Core | Extended | Silent physics failures | Check records | Param / stage repairs | API calls | Total tokens | Shared-pass token ratio vs `full` | Wall time |
|---|:---:|:---:|:---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`full`** (`v3_ortho_full`) | On | On | On | 23/24 | **21/24 (87.5%)** | 18/20 | 3/4 | 2 *(1 paused)* | 116 | 17 / 0 | **129** | **1,447,491** | **1.00×** | **779 s** |
| **`no_l3`** (`v3_ortho_no_l3`) | On | On | Off | 23/24 | **23/24 (95.8%)** | 20/20 | 3/4 | 0 *(1 failed)* | 0 | 13 / 0 | 138 | 1,698,538 | **1.23×** *(20 shared)* | 948 s |
| **`no_l1`** (`v3_ortho_no_l1`) | Off | On | On | 19/24 | **18/24 (75.0%)** | 16/20 | 2/4 | 1 *(1 paused, 4 failed)* | 113 | 0 / 10 | 613 | 7,840,952 | **4.91×** *(16 shared)* | 958 s* |
| **`no_l2`** (`v3_ortho_no_l2`) | On | Off | On | 21/24 | **11/24 (45.8%)** | 8/20 | 3/4 | **10** *(1 paused, 2 failed)* | 114 | 13 / 2 | 1,021 | **21,451,209** | **14.62×** *(11 shared)* | 1,531 s |
| **`none`** (`v3_ortho_none`) | Off | Off | Off | 22/24 | **14/24 (58.3%)** | 12/20 | 2/4 | **8** *(2 failed)* | 0 | 0 / 0 | **1,156** | **21,273,449** | **15.29×** *(13 shared)* | 1,130 s |

*`no_l1` wall time sums active run spans across an external API billing pause (HTTP 402 after case 7) and a clean-environment rerun of `eft-zh-combined` after removing a stray `__pycache__` created during `no_l2`. A silent physics failure is a delivery that the workflow reported as complete but that failed independent physics grading. The union of the five arms covers **24/24** distinct physics passes.

## Key findings by defense layer

1. **L2 (deterministic card preparation) is the primary load-bearing pillar for both physical fidelity and cost.** Removing L2 alone (`no_l2`) drops physics passes to **11/24 (45.8%)**, creates **10 silent physics failures**, and increases total token usage **14.8×** (21.45M tokens, 1,021 calls vs 1.45M tokens, 129 calls in `full`; **14.62×** on the 11 shared-pass cases). Nine of the ten silent failures in `no_l2` (and seven of the eight in `none`) fail independent grading with `Native SLHA inventory differs`: without L2, the Card Agent inspects `restrict_no_b_mass.dat` / `parameters.py` and hand-edits or rewrites `param_card.dat` (injecting restricted zero entries such as `Block Wolfenstein` and light-fermion Yukawa blocks), which alters MadGraph's native SLHA inventory without triggering Gate 3's parameter-value checks. Two more `no_l2` cases (`vbf-h-tautau`, `sm-ww-decays`) exhaust the 48-step card budget. In addition, an unconstrained `no_l2` Card Agent invoked `python3` without `-B` on the shared `SMEFTsim_U35_MwScheme_UFO` directory, writing `__pycache__/*.pyc` and poisoning a concurrent sibling task (`wz-ow-interference`, paused at model verification).
2. **L1 (structured `parameter_form`) is critical for SMEFTsim tasks and cuts planning cost ~5×.** Removing L1 alone (`no_l1`) lowers physics passes to **18/24 (75.0%)** and raises total token use **5.4×** (7.84M tokens, 613 calls; **4.91×** on the 16 shared-pass cases), shifting repair effort from lightweight parameter repairs (17 → 0) to expensive stage repairs (0 → 10). Without L1's catalog-backed schema, **four of the five SMEFTsim cases failed** (`charged-wh-eft`, `wz-ow-interference` and `vbf-h-cpodd` exhausted the 30-step `plan_resolve` cap exploring UFO source files; `eft-zh-combined` paused for review after keeping a `generate ` prefix in `simulation.process`), `w-charm-charge` exhausted Gate 3 repairs, and `single-top-tchan-5f` silently duplicated `SpaceShower:dipoleRecoil = on` in the Pythia card. Retaining L2+L3 kept silent failures to 1.
3. **L3 (Gates 1–4) lowers shared-pass cost, catches runtime/zero-yield breakdowns, and clarifies the remaining human-review boundary.** When both L1 and L2 remain enabled, `full` achieves the lowest total calls (**129**), lowest total tokens (**1.45M**), and fastest wall time (**779 s**) across all five arms, using **18.6% fewer tokens** than `no_l3` on their 20 shared-pass cases (1.20M / 107 calls vs 1.47M / 119 calls; `no_l3` is 1.23× `full`). In `no_l3`, `sm-zjj-qcd` inverted `drjj > 0.4` and `drjl > 0.2` into upper bounds, produced 0 LHE records, and crashed in showering without Gate 4's zero-cross-section repair path. Conversely, `full`'s three misses at `thinking=low` illustrate the exact boundary between deterministic checkers and human card review: `wz-ow-interference` was safely paused (`restriction="default"` caught by L1/L3), while `ew-ss-emu-vvjj` (`dilepton_pt` chosen instead of `charged_lepton_pt`) and `sm-wz-trilepton` (`QED=2` omitted in the process string) were syntactically valid semantic mis-mappings that require the default pre-run native card review (`/run`) or higher reasoning effort.
4. **Full removal (`none`) suffers massive cost inflation and silent corruption.** With all three layers disabled, `none` passes **14/24 (58.3%)** using **1,156 calls and 21.27M tokens** (**15.29×** `full` on the 13 shared-pass cases), producing **8 silent physics failures** (7 `Native SLHA inventory differs` plus `charged-wh-eft` corrupting `qnumbers 9000005 2`) and 2 runtime failures (`direct-photon-jet` 30-step cap, `qg-dijet` missing artifact path). Across the 4 cases that passed all five arms (`ew-4ljj`, `boosted-zbb`, `wwz-born`, `top-chromodipole`), token usage scales monotonically with lost safeguards: **155k** (`full`) → **298k** (`no_l3`) → **1.03M** (`no_l1`) → **2.62M** (`none`) → **3.37M** (`no_l2`).

## Historical paired L3 ablation and pre-refactor baseline (2026-11-28)

For longitudinal continuity, the CSV and JSON archives retain the earlier paired L3-only ablation on commit `044288c/b1308c3` (`v3_ablation_low_on` vs `v3_ablation_low_off`, both with L1+L2 on) and the pre-refactor baseline `v3_r3_low` (`ef8719a`):

| Historical run | Code ref | L1 / L2 / L3 | Completed | Physics pass | Silent physics failures | API calls | Total tokens |
|---|---|---|---:|---:|---:|---:|---:|
| `v3_ablation_low_on` | `044288c/b1308c3` | On / On / On | 23/24 | **23/24** | 0 | 169 | 2,782,027 |
| `v3_ablation_low_off` | `044288c/b1308c3` | On / On / Off | 23/24 | **22/24** | 1 | 145 | 1,810,493 |
| `v3_r3_low` | `ef8719a` | On / On / On | 24/24 | **23/24** | 1 | 291 | 5,064,264 |

In that earlier paired L3 run, the 21 shared-pass cases used 1.17M tokens (103 calls) with gates on vs 1.34M (116 calls) with gates off (−12.8%), while `ew-os-wwjj` hit a 3,600 s integration timeout + retry (1.48M tokens) with gates on, and `ew-4ljj` silently failed with gates off.

## Public data

Round timestamps span run start through finish; `sum_case_elapsed_seconds` sums per-case durations including concurrency. Prompt tokens include cache hits. `check_records` counts final `check_history` entries, `param_repairs` counts `parameter_repair_started` events, and `stage_repairs` comes from final state `repairs`. Source hashes identify the local summary files. Private answer cards, definitions, reference samples and raw trajectories stay local.

[Round CSV](results/v3_ablation_rounds.csv) · [Case CSV](results/v3_ablation_cases.csv) · [Trial CSV](results/v3_ablation_trials.csv) · [Summary JSON](results/v3_ablation_summary.json) · [Provenance](provenance.json)

![Physics pass rates and API token usage across all five orthogonal arms](figures/v3_ablation_overview.png)

![Per-case outcome matrix across all five orthogonal arms](figures/v3_ablation_matrix.png)
