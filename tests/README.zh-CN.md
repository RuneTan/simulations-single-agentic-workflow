# 测试套件

[English](README.md) · [仓库首页](../README.zh-CN.md)

当前版本包含 31 个工作流测试模块和 1 个 Benchmark v3 集成测试模块。

## 文件清单

| 文件 | 用途 |
|---|---|
| [`test_backend_environment.py`](test_backend_environment.py) · [`test_foundation.py`](test_foundation.py) · [`test_nikhef_portability.py`](test_nikhef_portability.py) · [`test_portability.py`](test_portability.py) | 环境与可移植性 |
| [`test_astra_review_physics.py`](test_astra_review_physics.py) · [`test_beam_pdf.py`](test_beam_pdf.py) · [`test_boson_cuts.py`](test_boson_cuts.py) · [`test_catalog.py`](test_catalog.py) · [`test_decay_vertices.py`](test_decay_vertices.py) · [`test_parameter_defaults.py`](test_parameter_defaults.py) · [`test_polarization.py`](test_polarization.py) | 物理与模型输入 |
| [`test_banner_run_card.py`](test_banner_run_card.py) · [`test_card_review.py`](test_card_review.py) · [`test_native_card_preparation.py`](test_native_card_preparation.py) | 原生卡片与 banner |
| [`test_astra_review_workflow.py`](test_astra_review_workflow.py) · [`test_budget.py`](test_budget.py) · [`test_interaction.py`](test_interaction.py) · [`test_llm_backends.py`](test_llm_backends.py) · [`test_task_workflow.py`](test_task_workflow.py) · [`test_trajectory.py`](test_trajectory.py) · [`test_workflow_repairs.py`](test_workflow_repairs.py) | 工作流、交互与模型后端 |
| [`test_audit_batch1_fixes.py`](test_audit_batch1_fixes.py) · [`test_gate_ablation.py`](test_gate_ablation.py) · [`test_report_checker_fixes.py`](test_report_checker_fixes.py) · [`test_sample_evidence_fixes.py`](test_sample_evidence_fixes.py) · [`test_sample_experience.py`](test_sample_experience.py) · [`test_verification_architecture.py`](test_verification_architecture.py) | 检查架构、审计回归与证据 |
| [`test_independent_analysis.py`](test_independent_analysis.py) · [`test_particle_handoff.py`](test_particle_handoff.py) · [`test_plot_delivery.py`](test_plot_delivery.py) | 粒子级交接、分析与绘图 |
| [`test_compute_and_release.py`](test_compute_and_release.py) | 计算包与发布 |
| [`test_benchmark_v3.py`](test_benchmark_v3.py) | Benchmark v3 集成 |
| [`fixtures/sm_decay_cards/`](fixtures/sm_decay_cards/) | 供检查测试与示例使用的 SM 衰变过程卡、参数卡和运行卡。 |

## 常用入口

安装完成后，在仓库根目录运行以下命令。

```bash
./run.sh test -q
```

在 `-q` 后传入测试文件路径可单独运行对应模块。 [安装脚本](../scripts/README.zh-CN.md) · [检查示例](../examples/README.zh-CN.md)
