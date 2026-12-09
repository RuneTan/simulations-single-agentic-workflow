# Progress

[中文](PROGRESS.zh-CN.md) · [README](../README.md) · [Review](REVIEW.md)

2026-12-09 — Hardened physics checkers, particle analysis, and delivery readouts, and completed the **audited 5-arm × 3-replicate Benchmark v3 + external MadAgents v3 evaluation (360 blind trials)**:
- **Physics & checker upgrades**: added Gate 3 SM LO decay-chain resonance width consistency auditing (`physics/widths.py`, flagging unoverridden mismatches such as SMEFTsim `WT` or MG5 `sm` `WH`) and `eft.width_policy="auto"` (`DECAY ... Auto` support in `parse_lha`, `gate2_spec`, `gate3_cards`, and `card_preparation`); upgraded Gate 4 `eft_validity` monitoring (`SampleRequest.eft_cutoff_GeV`, `eft_validity_max_abs_weight_fraction=0.01`) to track both partonic $\sqrt{\hat{s}}$ and $t$-channel $\sqrt{-t}$ and actively raise `needs_review` when above-cutoff $|w|$ exceeds 1%; added automatic `conditional_decay_notice` for EFT runs with forced Pythia shower decays, generalized Gate 3 inactive SMEFTsim 3.0.2 auxiliary propagator handling (`z1`/`w1+`/`t1`/`h1` when `NPprop` is excluded), `eft.width_policy="explicit_overrides"` support, prompt-$e/\mu/\gamma$-cleaned jets and Higgs-photon dressing exclusion in `particle_analysis.py`, generalized $t$-channel `dipole_recoil` guidance, and Built-in SM `default` (4FS massive $b$) first in the CLI model wizard.
- **Benchmark v3 + MadAgents v3 results (`deepseek-flash`, `thinking=low`, 360 trials, post-third-audit targeted refresh)**: `full` (`L1+L2+L3`) reached **23.00 ± 1.00/24 (95.8 ± 4.2%)** with **1/72 silent failure** (`0.33/run`; R3 `24/24`, mean **2.76M** tokens), outperforming `no_l3` (**93.1%**, `0.67` silent/run, 1.47M), `no_l1` (**91.7%**, `1.00` silent/run, 9.55M, `6.1×` shared), `no_l2` (**77.8%**, `0.67` silent/run, 28.93M, `20×` shared), and external multi-agent baseline **MadAgents v3** (`arXiv:2601.21015`: **58.3%**, **9.7 silent/run**, **157.12M tokens** = `57×` total / `210×` shared).
- **Repository cleanup**: removed superseded pre-audit benchmark archives and obsolete 2026-11-08 pilot snapshots (`experiments/heptoolbench/`, `experiments/portability/`). [Benchmark v3 report](../experiments/particle_benchmark/README.md)

2026-12-04 — Added Gate 3 native SLHA & `QNUMBERS` inventory auditing, actionable restriction error hints, UFO `__pycache__` hygiene, symbolic `me_frame="all_final_state"` with `define` prefixes (`79f75c8`), and the interactive CLI UFO model pre-selection wizard + `/model` command (`0472fdb`).

2026-12-03 — Standardized all deliverable source modules and scripts (`src/`, `scripts/`) to pure English and introduced the orthogonal `runtime.native_card_preparation` switch for L1/L2/L3 ablation (`ad2dbbd`).

2026-11-28 — Refactored the workflow into modular packages (`physics/`, `models/`, `checkers/`, `interaction/`, `workflow/`, `optional/`) and adopted a single default native card review (`/run`) with parameter-form fallback (`044288c`).

2026-11-27 — Unified LLM backends (OpenAI-compatible local/vLLM, commercial APIs, and subscription CLIs), made verified LHE + HepMC2 with deterministic readouts the default particle-level delivery, and added offline reviewed-cards compute bundles plus Nikhef release export (`6f581a8`).

2026-11-26 — Added the Pythia 8.317 particle-level shower pipeline and native card review gate (`4476639`).

Next planned extensions: Mistral endpoint & tool-calling integration benchmarked on the frozen 24-case suite, trace-driven offline rule proposals with physicist regression gating, and NLO / reweighting / HTCondor NSBI production scaling.
