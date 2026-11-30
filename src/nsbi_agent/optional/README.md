# Analysis and experience

[中文](README.zh-CN.md) · [Source overview](../../README.md)

These modules support parton- and particle-level analysis, plot delivery and reuse of checked experience.

## File guide

| File | Purpose |
|---|---|
| [`analysis_template.py`](analysis_template.py) · [`analysis_config.json`](analysis_config.json) | Provide standalone LHE analysis and its example configuration. |
| [`analysis_delivery.py`](analysis_delivery.py) | Coordinate standard and custom analysis and plot delivery. |
| [`particle_analysis.py`](particle_analysis.py) | Read HepMC events, apply particle selectors and produce weighted spectra and plots. |
| [`decay_objects.py`](decay_objects.py) | Traverse ancestry and decay products and build visible decay vectors. |
| [`plot_questions.py`](plot_questions.py) | Answer questions using task-local plot and sample evidence. |
| [`experience.py`](experience.py) | Implement Gate 5 and manage retrieval and admission of evidence-linked lessons. |

## Entry points

Set `runtime.particle_analysis=true` in a task or supply a `particle_spectrum` to request particle-level analysis.

From the repository root, use `./run.sh check-experience <input.json>` to run Gate 5 independently. [Checker examples](../../../docs/ToolList.md)
