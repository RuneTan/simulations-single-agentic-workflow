# Experiments

[中文](README.zh-CN.md) · [Workflow review](../docs/REVIEW.md)

| Experiment | Question | Published material |
|---|---|---|
| [Benchmark v3 & defense-layer ablation](particle_benchmark/README.md) | How do structured parameter forms (L1), deterministic native card preparation (L2), and automatic checkers (L3) affect particle-level physics passes and API usage? | Iteration 2 (`79f75c8`) 5-arm × 3-replicate ablation (360 trials, mean ± SD) + Iteration 1 (`ad2dbbd`) remediation comparison, historical runs, per-case consistency, source fingerprints and two figures |
| [HEPToolBench](heptoolbench/README.md) | Does the generation workflow deliver the cards requested by three external benchmark cases? | Verbatim cases/scorers, API runner, score adapter and six-trial results |
| [UFO compatibility](ufo_compatibility/README.md) | Can all ten official variants generate a small sample under Python 3? | Per-model event counts and source-integrity checks |
| [Portability](portability/README.md) | Can a fresh checkout install and run independently? | Release validation summary |

Benchmark v3 (`mg5-pythia8-24-v3`) is the basis for the particle-level paired ablation. HEPToolBench and UFO compatibility record historical pilot runs. Private definitions, reference samples, raw events and trajectories stay local. The hashes identify the original source records.

For a new campaign, create a distinct directory under `experiments/` for requests, manifests, result tables and figures. The workflow keeps live task state under `workspace/tasks/`; campaign manifests reference it. Add only reviewed publication files to Git. `.gitignore` includes the published campaigns explicitly and ignores new runtime directories by default.
