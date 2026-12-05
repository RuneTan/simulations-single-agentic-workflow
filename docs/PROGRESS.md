# Progress

[中文](PROGRESS.zh-CN.md) · [README](../README.md) · [Review](REVIEW.md)

2026-12-05 — Completed **Iteration 2** of the 5-arm × 3-replicate Benchmark v3 ablation (**360 blind trials** on remediated commit `79f75c8`, `1,133` passing unit tests, plus interactive UFO model pre-selection wizard `0472fdb`). Four general engineering fixes (Gate 3 native SLHA/`QNUMBERS` inventory audit, actionable restriction hints, UFO `__pycache__` hygiene, and `me_frame="all_final_state"` with `define` prefixes) transformed `no_l2` (`11.67 → 19.33 ± 1.53/24`, **+31.9 pp**, silent failures **8.67 → 0.67**, SLHA silent drift **24 → 0**), dropped false pauses to **0/72** across `full`/`no_l3`/`no_l1`, raised `full` to **22.33 ± 0.58/24** (`93.1 ± 2.4%`, 19/24 3-of-3, 1.93 ± 1.70M tokens), `no_l1` to **21.67 ± 2.31/24** (10.23M tokens), vs `no_l3` **23.00 ± 1.73/24** (1.47M tokens) and `none` **14.00 ± 2.00/24** (8.00 silent, 20.59M tokens). [Benchmark v3 report](../experiments/particle_benchmark/README.md)

2026-12-04 — Extended the Benchmark v3 5-arm orthogonal defense-layer ablation on frozen commit `ad2dbbd` to **3 full replicates** (15 runs, **360 blind trials**, `deepseek-flash`, `thinking=low`, identical paired seeds, reporting sample `mean ± 1 SD`): `full` **21.67 ± 1.15/24** (1.77 ± 0.41M tokens, 0.00 runtime failures), `no_l3` **23.33 ± 0.58/24** (1.35 ± 0.34M tokens, 0.00 silent failures), `no_l1` **19.67 ± 1.53/24** (9.83 ± 1.76M tokens, 4.86 ± 0.32× `full`), `no_l2` **11.67 ± 3.06/24** (22.28 ± 0.75M tokens, 8.67 ± 3.21 silent failures, 2/24 3-of-3 consistency), and `none` **11.67 ± 2.52/24** (22.25 ± 0.87M tokens, 10.33 ± 2.52 silent failures, 3/24 3-of-3 consistency). Union coverage is 24/24 across all runs. [Benchmark v3 report](../experiments/particle_benchmark/README.md)

2026-12-03 — Standardized all deliverable source modules and scripts (`src/`, `scripts/`) to pure English with zero Chinese characters and added maintenance comments, introduced the `runtime.native_card_preparation` switch for orthogonal L1/L2/L3 ablation (`ad2dbbd`, 1,125 passing unit tests), and completed the initial 5-arm Benchmark v3 orthogonal ablation (120 trials). [Benchmark v3 report](../experiments/particle_benchmark/README.md)

2026-11-28 — Fixed model-restriction suffix handling and zero-cross-section rerouting (`ef8719a`), refactored the workflow into modular packages (`b422711`), and adopted a single default native card review with parameter-form fallback (`044288c`). In the Benchmark v3 (`mg5-pythia8-24-v3`) low-effort paired ablation, gates on passed 23/24 with 0 silent physics failures and gates off passed 22/24 with 1. The union covers 24/24 distinct cases. The export includes both arms and the pre-refactor comparison. [Benchmark v3 report](../experiments/particle_benchmark/README.md)

2026-11-27 — Unified LLM backends (local OpenAI-compatible services, commercial APIs and subscription CLIs), removed the detector adapter and image/plot gates (`2a48ec8`), and made verified LHE and HepMC2 samples with deterministic numerical readouts the default particle-level delivery (`579a43a`). Added Nikhef portability, an offline reviewed-cards compute bundle and a release exporter (`6f581a8`).

2026-11-26 — Added the particle-level shower pipeline and native card review gate (`4476639`).

2026-11-08 — Prepared **Simulations Single Agentic Workflow** for public distribution: portable paths and interpreters, independent model installation, self-contained examples/tests, concise bilingual docs, curated experiments, and a Nikhef batch entry.

The implementation retains one task Agent, five automatic checkers, repair/review handoffs, terminal questions, saved state, task-local outputs, routine trajectories and explicit experience admission. Benchmark v3 gate ablation and HEPToolBench observations remain under [REVIEW](REVIEW.md) and [experiments](../experiments/README.md).

Release installation and regression evidence is recorded under [portability](../experiments/portability/README.md). Next architectural extension: route card-only requests to their requested deliverable.
