# Progress

[中文](PROGRESS.zh-CN.md) · [README](../README.md) · [Review](REVIEW.md)

2026-11-28 — Synced the particle-level benchmark campaigns (`mg5-pythia8-20-v2` and `mg5-pythia8-24-v3`) into [experiments/particle_benchmark](../experiments/particle_benchmark/README.md) after refactoring the workflow into modular packages (`b422711`), streamlining reviewed execution to a single default native card review with parameter-form fallback (`044288c`), and fixing Benchmark v3 model-suffix/zero-cross-section edge cases (`ef8719a`). On Benchmark v3 (24 cases, 5,000–16,000 candidate events, HepMC2-only grading), `deepseek-flash` (`gates=on`) progressed from 17/24 (`v3_r1_medium`) to 22/24 (`v3_r2_medium`) and 23/24 (`v3_r3_low`, 24/24 completed, 4/4 extended probes), covering 24/24 distinct cases across `r2`–`r3`. Local regression suite passes 1,119 tests (`./run.sh test -q`).

2026-11-27 — Unified LLM backends (local OpenAI-compatible, commercial APIs, subscription CLIs), dropped the detector adapter and image/plot validation gates (`2a48ec8`), completed the Benchmark v2 reasoning-effort runs (`r15_high`–`r19_low`, where `r19_low` reached 19/20 physics-compatible HepMC2 deliveries with 7 custom-selector-only mismatches), and defaulted particle-level runs to HepMC2-only delivery (`579a43a`). Added Nikhef portability, offline reviewed-cards compute bundle, and release exporter (`6f581a8`).

2026-11-26 — Added particle-level Pythia 8.317 + MG5aMC_PY8_interface 1.3 shower pipeline, native card review gate, and Benchmark v2 (`mg5-pythia8-20-v2`) development validation reaching 17/20 single-round (`r10`) and 20/20 cumulative verified coverage (`4476639`).

2026-11-08 — Prepared **Simulations Single Agentic Workflow** for public distribution: portable paths and interpreters, independent model installation, self-contained examples/tests, concise bilingual docs, curated experiments, and a Nikhef batch entry.

The implementation retains one task Agent, five automatic checkers, repair/review handoffs, terminal questions, saved state, task-local outputs, routine trajectories and explicit experience admission. Historical gate-ablation and HEPToolBench observations remain under [REVIEW](REVIEW.md) and [experiments](../experiments/README.md).

Release installation and regression evidence is recorded under [portability](../experiments/portability/README.md). Next architectural extension: route card-only requests to their requested deliverable.
