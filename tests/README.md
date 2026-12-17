# Test suite

[中文](README.zh-CN.md) · [Repository README](../README.md)

This checkout has 31 workflow test modules and one Benchmark v3 integration test module.

## File guide

| File | Purpose |
|---|---|
| [`test_backend_environment.py`](test_backend_environment.py) · [`test_foundation.py`](test_foundation.py) · [`test_nikhef_portability.py`](test_nikhef_portability.py) · [`test_portability.py`](test_portability.py) | Environment and portability |
| [`test_astra_review_physics.py`](test_astra_review_physics.py) · [`test_beam_pdf.py`](test_beam_pdf.py) · [`test_boson_cuts.py`](test_boson_cuts.py) · [`test_catalog.py`](test_catalog.py) · [`test_decay_vertices.py`](test_decay_vertices.py) · [`test_parameter_defaults.py`](test_parameter_defaults.py) · [`test_polarization.py`](test_polarization.py) | Physics and model inputs |
| [`test_banner_run_card.py`](test_banner_run_card.py) · [`test_card_review.py`](test_card_review.py) · [`test_native_card_preparation.py`](test_native_card_preparation.py) | Native cards and banner |
| [`test_astra_review_workflow.py`](test_astra_review_workflow.py) · [`test_budget.py`](test_budget.py) · [`test_interaction.py`](test_interaction.py) · [`test_llm_backends.py`](test_llm_backends.py) · [`test_task_workflow.py`](test_task_workflow.py) · [`test_trajectory.py`](test_trajectory.py) · [`test_workflow_repairs.py`](test_workflow_repairs.py) | Workflow, interaction and model backend |
| [`test_audit_batch1_fixes.py`](test_audit_batch1_fixes.py) · [`test_gate_ablation.py`](test_gate_ablation.py) · [`test_report_checker_fixes.py`](test_report_checker_fixes.py) · [`test_sample_evidence_fixes.py`](test_sample_evidence_fixes.py) · [`test_sample_experience.py`](test_sample_experience.py) · [`test_verification_architecture.py`](test_verification_architecture.py) | Checker architecture, audit regressions and evidence |
| [`test_independent_analysis.py`](test_independent_analysis.py) · [`test_particle_handoff.py`](test_particle_handoff.py) · [`test_plot_delivery.py`](test_plot_delivery.py) | Particle handoff, analysis and plotting |
| [`test_compute_and_release.py`](test_compute_and_release.py) | Compute bundles and releases |
| [`test_benchmark_v3.py`](test_benchmark_v3.py) | Benchmark v3 integration |
| [`fixtures/sm_decay_cards/`](fixtures/sm_decay_cards/) | SM decay process, parameter and run cards for checker tests and examples. |

## Entry points

Run from the repository root after setup.

```bash
./run.sh test -q
```

Pass a test path after `-q` to focus on one module. [Setup scripts](../scripts/README.md) · [Checker examples](../examples/README.md)
