# Experiments

[中文](README.zh-CN.md) · [Workflow review](../docs/REVIEW.md)

| Experiment | Question | Published material |
|---|---|---|
| [Benchmark v3 ablation & MadAgents v3 baseline](particle_benchmark/README.md) | How do structured parameter forms (L1), deterministic native card preparation (L2), and independent physics checkers (L3) compare with each other and against an external multi-agent baseline (`MadAgents v3`)? | 5-arm × 3-replicate blind evaluation (**360 trials**, `mean ± 1 SD`), per-case consistency, source SHA-256 provenance, and two summary figures |
| [UFO compatibility](ufo_compatibility/README.md) | Can all ten official SMEFTsim 3.0.2 variants generate a verified sample under Python 3? | Per-model event counts and source-integrity checks |

Benchmark v3 (`mg5-pythia8-24-v3`) is the canonical particle-level evaluation suite. Private definitions, reference samples, raw events, and trajectories stay local, fingerprinted via SHA-256 hashes in `provenance.json`.

For a new campaign, create a distinct directory under `experiments/` for requests, manifests, result tables, and figures. Add only reviewed publication files to Git; `.gitignore` includes the published campaigns explicitly and ignores runtime `runs/` directories by default.
