# Progress

[中文](PROGRESS.zh-CN.md) · [README](../README.md) · [Review](REVIEW.md)

2026-12-03 — Standardized all deliverable source modules and scripts (`src/`, `scripts/`) to pure English with zero Chinese characters and added maintenance comments, introduced the `runtime.native_card_preparation` switch for orthogonal L1/L2/L3 ablation (`ad2dbbd`, 1,125 passing unit tests), and completed the 5-arm Benchmark v3 orthogonal ablation (120 trials, `deepseek-flash`, `thinking=low`, matched seeds): `full` 21/24 (1.45M tokens, 129 calls), `no_l3` 23/24 (1.70M tokens, 138 calls), `no_l1` 18/24 (7.84M tokens, 613 calls; 4/5 SMEFTsim failures), `no_l2` 11/24 (21.45M tokens, 1,021 calls, 10 silent failures), and `none` 14/24 (21.27M tokens, 1,156 calls, 8 silent failures), covering 24/24 distinct cases across arms. [Benchmark v3 report](../experiments/particle_benchmark/README.md)

2026-11-28 — Fixed model-restriction suffix handling and zero-cross-section rerouting (`ef8719a`), refactored the workflow into modular packages (`b422711`), and adopted a single default native card review with parameter-form fallback (`044288c`). In the Benchmark v3 (`mg5-pythia8-24-v3`) low-effort paired ablation, gates on passed 23/24 with 0 silent physics failures and gates off passed 22/24 with 1. The union covers 24/24 distinct cases. The export includes both arms and the pre-refactor comparison. [Benchmark v3 report](../experiments/particle_benchmark/README.md)

2026-11-27 — Unified LLM backends (local OpenAI-compatible services, commercial APIs and subscription CLIs), removed the detector adapter and image/plot gates (`2a48ec8`), and made verified LHE and HepMC2 samples with deterministic numerical readouts the default particle-level delivery (`579a43a`). Added Nikhef portability, an offline reviewed-cards compute bundle and a release exporter (`6f581a8`).

2026-11-26 — Added the particle-level shower pipeline and native card review gate (`4476639`).

2026-11-08 — Prepared **Simulations Single Agentic Workflow** for public distribution: portable paths and interpreters, independent model installation, self-contained examples/tests, concise bilingual docs, curated experiments, and a Nikhef batch entry.

The implementation retains one task Agent, five automatic checkers, repair/review handoffs, terminal questions, saved state, task-local outputs, routine trajectories and explicit experience admission. Benchmark v3 gate ablation and HEPToolBench observations remain under [REVIEW](REVIEW.md) and [experiments](../experiments/README.md).

Release installation and regression evidence is recorded under [portability](../experiments/portability/README.md). Next architectural extension: route card-only requests to their requested deliverable.
