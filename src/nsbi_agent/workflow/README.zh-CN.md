# 任务工作流

[English](README.md) · [源代码总览](../../README.zh-CN.md)

LangGraph 驱动任务状态机。各阶段保存状态，以便暂停等待审阅或恢复后台作业。

## 文件清单

| 文件 | 用途 |
|---|---|
| [`runner.py`](runner.py) · [`graph.py`](graph.py) · [`state.py`](state.py) | 启动或恢复任务、路由阶段并持久化任务状态。 |
| [`stages_plan.py`](stages_plan.py) | 分配任务、检查环境、解析参数并核验请求。 |
| [`stages_cards.py`](stages_cards.py) | 准备并核验原生卡片，按配置请求确认后启动。 |
| [`stages_run.py`](stages_run.py) | 等待 MadGraph、检查 LHE 证据并将粒子级请求转入 shower。 |
| [`stages_deliver.py`](stages_deliver.py) | 交付已核验样本与数值汇总，按需分析或起草经验。 |
| [`card_preparation.py`](card_preparation.py) · [`card_review.py`](card_review.py) · [`templates/`](templates/) | 准备 MG5 原生卡片并生成审阅记录。 |
| [`jobs.py`](jobs.py) · [`shower.py`](shower.py) · [`compute_bundle.py`](compute_bundle.py) | 管理后台作业、运行 Pythia 8，并打包或执行已审阅的离线计算包。 |
| [`model_client.py`](model_client.py) · [`model_backends.py`](model_backends.py) · [`agent.py`](agent.py) | 通过统一的 LLM 客户端运行 Agent 阶段，支持 API 与 CLI 适配器。 |

## 常用入口

在仓库根目录运行 `./run.sh task <task.json>` 或 `./run.sh resume <task.json>`。使用 `./run.sh probe-model` 检查已配置的 LLM 连接。 [阶段路由](../../../docs/ARCHITECTURE.zh-CN.md) · [离线计算](../../../deploy/nikhef/README.zh-CN.md)
