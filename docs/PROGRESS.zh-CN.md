# 项目进度

[English](PROGRESS.md) · [README](../README.zh-CN.md) · [评述](REVIEW.zh-CN.md)

2026-11-28 — 在完成模块化包重构（`b422711`）、精简为默认单次原生卡片复核并保留参数表回退保护（`044288c`）以及修复 Benchmark v3 组合模型后缀与零截面回退问题（`ef8719a`）后，将粒子级基准测试结果（`mg5-pythia8-20-v2` 与 `mg5-pythia8-24-v3`）整理同步至 [experiments/particle_benchmark](../experiments/particle_benchmark/README.zh-CN.md)。在 24 题 Benchmark v3（5,000–16,000 候选事例，HepMC2 物理评分）上，`deepseek-flash`（`gates=on`）由 `v3_r1_medium` 的 17/24 提升至 `v3_r2_medium` 的 22/24 与 `v3_r3_low` 的 23/24（24/24 全部完成，4/4 扩展题全过），`r2`–`r3` 合计覆盖 24/24 道不同题目。本地单元测试通过 1,119 项（`./run.sh test -q`）。

2026-11-27 — 统一 LLM 后端（本地 OpenAI 兼容服务、商业 API 与订阅 CLI），移除探测器适配层与图像门控（`2a48ec8`）；完成 Benchmark v2 推理强度对照（`r15_high`–`r19_low`，其中 `r19_low` 在物理样本上达到 19/20 一致、7 题仅失配于手写谱选择器），据此将粒子级任务默认改为 HepMC2 交付（`579a43a`）。补充 Nikhef 可迁移部署、离线审卡计算包与发布导出脚本（`6f581a8`）。

2026-11-26 — 加入 Pythia 8.317 与 MG5aMC_PY8_interface 1.3 粒子级 shower 流水线与原生卡片复核门控，完成 Benchmark v2（`mg5-pythia8-20-v2`）迭代验证，单轮达 17/20（`r10`）、累计独立验证达 20/20（`4476639`）。

2026-11-08 — 整理为公开发布的 **Simulations Single Agentic Workflow**：改造路径和解释器选择，补齐独立模型安装、自包含示例与测试，精简中英文文档，整理公开实验，并提供 Nikhef 批处理入口。

保留单任务 Agent、五个自动检查器、修复与复核分支、交互提问、状态保存、任务内产物、例行轨迹和显式经验准入。历史门控消融与 HEPToolBench 观察汇总于 [REVIEW](REVIEW.zh-CN.md) 和 [experiments](../experiments/README.zh-CN.md)。

发布安装与回归证据见[可迁移性](../experiments/portability/README.zh-CN.md)。后续架构方向：将仅配卡请求分流到对应交付形式。
