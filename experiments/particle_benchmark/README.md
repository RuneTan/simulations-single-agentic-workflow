# Particle-level benchmark campaigns (v2 and v3)

[中文](README.zh-CN.md) · [Experiments](../README.md) · [Workflow review](../../docs/REVIEW.md)

This directory summarizes the particle-level benchmark campaigns evaluating **Simulations Single Agentic Workflow** end to end across MadGraph5_aMC@NLO 2.9.27, Pythia 8.317, and MG5aMC_PY8_interface 1.3 under symmetric 6.5 TeV pp collisions (`nn23lo1`).

Two benchmark revisions were run locally with an isolated blind runner (`deepseek-flash`, `gates=on`):
1. **Benchmark v2 (`mg5-pythia8-20-v2`)**: 20 ATLAS-JO-derived particle-level tasks at 2,000 hard events each, grading both the HepMC2 event sample and an LLM-written particle spectrum selector (`r1`–`r14` development runs plus `r15_high`–`r19_low` reasoning-effort trials).
2. **Benchmark v3 (`mg5-pythia8-24-v3`)**: expanded 24-case suite (20 core + 4 extended physics probes) with 5,000–16,000 candidate events per case, 4× larger frozen reference samples (20,000–64,000 events, zero empty bins across all 24 cases), independent per-case seeds, and HepMC2-only physics grading (`physics_pass = hard_pass ∧ shower_pass ∧ fiducial_pass`).

Private benchmark answer cards, frozen reference samples, raw LHE/HepMC2 outputs, and task trajectories stay outside Git. Only sanitized summary tables, provenance hashes of local manifests/summaries, and overview figures are published here.

## Benchmark v3 (`mg5-pythia8-24-v3`)

| Round | Date (CET) | Model / effort | Workflow ref | Completed | Physics pass | Core | Extended | API calls | Total tokens (cached) | Wall time |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| `v3_r1_medium` | 2026-11-28 | `deepseek-flash` / `medium` | post-`579a43a` | 18/24 | **17/24** | 14/20 | 3/4 | 391 | 7,010,728 (5,912,320) | 872 s |
| `v3_r2_medium` | 2026-11-28 | `deepseek-flash` / `medium` | pre-`ef8719a` | 22/24 | **22/24** | 19/20 | 3/4 | 156 | 2,386,885 (1,803,520) | 1,092 s |
| `v3_r3_low` | 2026-11-28 | `deepseek-flash` / `low` | `ef8719a` | 24/24 | **23/24** | 19/20 | 4/4 | 291 | 5,064,264 (4,201,846) | 1,398 s |

- **Cross-round coverage**: **24/24** distinct cases passed full physics grading (`hard_pass`, `shower_pass`, and `fiducial_pass`) across `v3_r2_medium` ∪ `v3_r3_low` (21/24 passed in both `r2` and `r3`; 15/24 passed in all three rounds).
- **Extended probes (4/4 in `v3_r3_low`)**: `top-chromodipole` (gluon-fusion $t\bar{t}$ chromodipole SMEFT), `wz-ow-interference` (signed $O_W$ interference with signed bin $\chi^2$, positive/negative yields, and $\cos 2\phi_Z$ angular moment), `vbf-h-cpodd` (CP-odd VBF Higgs signed $\Delta\phi_{jj}$ asymmetry), and `sm-zjj-qcd` (QCD $Zjj$ scalar jet $p_T$ sum).
- **Failure diagnosis across rounds**:
  - `v3_r1_medium` (7 failures): three slower jobs hit the initial runner poll cap (`ew-ss-emu-vvjj`, `wwz-born`, `wz-ow-interference`), two hadronic VBS tasks hit the 48-step `prepare_cards` limit on `cut_decays` (`ew-os-wwjj`, `ew-wzjj`), `ew-4ljj` paused on `analysis.pair_pdg_ids=null`, and `qg-dijet` failed hard channel/order checking.
  - `v3_r2_medium` (2 failures, 22/22 completed deliveries passed physics): `sm-wz-trilepton` paused at parameter review on the combined model suffix `sm-zeromass_ckm`; `vbf-h-cpodd` hit the 48-step `prepare_cards` limit. Both were addressed in commit `ef8719a` (combined `<model>-<restriction>` normalization and zero-cross-section rerouting back to `plan_resolve`).
  - `v3_r3_low` (1 failure, 24/24 completed): `wwz-born` failed hard grading (`Run card cut_decays: expected False, got True`) because the low-effort planner placed particle-level fiducial jet cuts into generation cuts. The same case passed in `v3_r2_medium`.

![Benchmark v3 round progression and token usage](figures/v3_round_progression.png)

![Benchmark v3 24-case outcome matrix](figures/v3_case_matrix.png)

## Preceding Benchmark v2 (`mg5-pythia8-20-v2`)

The 20-case v2 campaign (2,000 hard events per case, requiring both HepMC2 delivery and an LLM-written particle spectrum selector) ran across 14 iterative development rounds (`r1`–`r14`, 2026-11-23–24) and 5 reasoning-effort trials (`r15_high`–`r19_low`, 2026-11-27):

| Round | Date (CET) | Model / effort | Started | Graded | Physics compatible | Full pass | Spectrum-only fail | Calls | Total tokens |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| `r10` | 2026-11-24 | `deepseek-flash` / `high` | 20 | 19 | 19/20 | 17/20 | 2 | 290 | 2,794,845 |
| `r15_high` | 2026-11-27 | `deepseek-flash` / `high` | 20 | 17 | 16/20 | 14/20 | 2 | 330 | 3,785,037 |
| `r16_medium` | 2026-11-27 | `deepseek-flash` / `medium` | 20 | 17 | 14/20 | 14/20 | 0 | 244 | 2,321,279 |
| `r17_high_retest` | 2026-11-27 | `deepseek-flash` / `high` | 3 | 3 | 3/3 | 3/3 | 0 | 126 | 1,139,740 |
| `r18_medium_retest` | 2026-11-27 | `deepseek-flash` / `medium` | 3 | 3 | 3/3 | 3/3 | 0 | 103 | 866,348 |
| `r19_low` | 2026-11-27 | `deepseek-flash` / `low` | 20 | 19 | 19/20 | 12/20 | 7 | 358 | 4,076,801 |

- **v2 development convergence**: single-round full pass rose from 1/20 (`r1`) to 9/20 (`r6`), 14/20 (`r8`), 15/20 (`r9`), and 17/20 (`r10`); targeted reruns (`r11`, `r12`, `r14`) achieved **20/20** cumulative independent verification from `r10` onward. Separate grader controls accepted 20/20 positive controls and rejected 20/20 negative controls, and an out-of-suite transfer smoke test ($e^+e^- \to \mu^+\mu^-$, 37 events) passed end to end (controls and transfer smoke tests are not counted as agent benchmark passes).
- **Motivation for HepMC2-only default (`579a43a`) and v3**: in `r19_low`, 19/20 cases produced hard- and fiducial-compatible HepMC2 samples with zero hard-physics failures, yet 7 of those 19 failed exclusively due to bugs in LLM-written custom particle selectors. Defaulting particle-level workflow delivery to verified LHE + HepMC2 (with custom analysis opt-in) separates sample generation fidelity from ad-hoc downstream plotting code.

## Scope and caveats

These campaigns participated in iterative workflow engineering (commits `4476639` through `ef8719a`), so single-round scores and cross-round unions measure verified coverage on the 24 benchmark topologies rather than out-of-sample generalization on unseen JobOptions. Unseen-process generalization requires evaluating a frozen workflow revision on newly authored tasks with independent random seeds.

## Published data files

- [Benchmark v3 round summary (CSV)](results/v3_rounds.csv) · [24-case matrix (CSV)](results/v3_cases.csv) · [72-trial table (CSV)](results/v3_trials.csv) · [Full v3 JSON summary](results/v3_summary.json)
- [Benchmark v2 round table (CSV)](results/v2_rounds.csv) · [v2 JSON summary](results/v2_summary.json)
- [Provenance and local manifest hashes](provenance.json)
