# 项目进度

[English](PROGRESS.md) · [README](../README.zh-CN.md) · [评述](REVIEW.zh-CN.md)

2026-12-05 — 完成修复版提交 `79f75c8`（1,133 项单元测试通过，另于 `0472fdb` 新增交互终端 UFO 模型预选向导）上的 **第 2 轮** 5 组 × 3 轮 Benchmark v3 消融复测（**360 次盲测**）。四项通用修复（Gate 3 原生 SLHA/`QNUMBERS` 清单检查、限制卡可用列表提示、UFO `__pycache__` 豁免与 `define` 前缀参考系解析）使 `no_l2` 飙升 **+31.9 pp**（`11.67 → 19.33 ± 1.53/24`，静默失败 **8.67 → 0.67**，SLHA 静默失真 **24 → 0**），`full`/`no_l3`/`no_l1` 误暂停全部归零（**0/72**），`full` 升至 **22.33 ± 0.58/24**（`93.1 ± 2.4%`，3/3 全通 19/24，1.93 ± 1.70M token），`no_l1` 升至 **21.67 ± 2.31/24**（10.23M token），对照 `no_l3` **23.00 ± 1.73/24**（1.47M token）与 `none` **14.00 ± 2.00/24**（8.00 静默，20.59M token）。[Benchmark v3 报告](../experiments/particle_benchmark/README.zh-CN.md)

2026-12-04 — 将冻结提交 `ad2dbbd` 上的 Benchmark v3 五组正交防护层消融扩展至 **3 轮完整重复**（15 轮、**360 次盲测**，`deepseek-flash`、`thinking=low`、相同配对种子，报告均值 ± 样本标准差）：`full` **21.67 ± 1.15/24**（1.77 ± 0.41M token，0.00 运行崩溃）、`no_l3` **23.33 ± 0.58/24**（1.35 ± 0.34M token，0.00 静默失败）、`no_l1` **19.67 ± 1.53/24**（9.83 ± 1.76M token，相对 `full` 4.86 ± 0.32×）、`no_l2` **11.67 ± 3.06/24**（22.28 ± 0.75M token，8.67 ± 3.21 例静默失败，3/3 全通仅 2/24）、`none` **11.67 ± 2.52/24**（22.25 ± 0.87M token，10.33 ± 2.52 例静默失败，3/3 全通仅 3/24）。全部轮次并集覆盖 24/24 拓扑。[Benchmark v3 报告](../experiments/particle_benchmark/README.zh-CN.md)

2026-12-03 — 将全部可交付源码与脚本（`src/`、`scripts/`）统一为纯英文运行并补充英文维护注释，新增 `runtime.native_card_preparation` 开关以支持 L1/L2/L3 三层正交消融（`ad2dbbd`，1,125 项单元测试通过），并完成首轮五组正交消融（120 次盲测）。[Benchmark v3 报告](../experiments/particle_benchmark/README.zh-CN.md)

2026-11-28 — 修复组合模型后缀与零截面回退（`ef8719a`），完成模块化重构（`b422711`），并精简为默认单次原生卡片复核，保留参数表回退保护（`044288c`）。Benchmark v3（`mg5-pythia8-24-v3`）低思考强度配对消融中，开启门控通过 23/24、0 例静默物理失败，关闭门控通过 22/24、1 例静默物理失败，通过题目并集覆盖 24/24。已导出配对数据和重构前对照。[Benchmark v3 报告](../experiments/particle_benchmark/README.zh-CN.md)

2026-11-27 — 统一 LLM 后端（本地 OpenAI 兼容服务、商业 API 与订阅 CLI），移除探测器适配层与图像门控（`2a48ec8`），将粒子级默认交付改为经核验的 LHE、HepMC2 和确定性数值汇总（`579a43a`）。补充 Nikhef 可迁移部署、离线审卡计算包与发布导出脚本（`6f581a8`）。

2026-11-26 — 加入粒子级 shower 流水线和原生卡片复核门控（`4476639`）。

2026-11-08 — 整理为公开发布的 **Simulations Single Agentic Workflow**：改造路径和解释器选择，补齐独立模型安装、自包含示例与测试，精简中英文文档，整理公开实验，并提供 Nikhef 批处理入口。

保留单任务 Agent、五个自动检查器、修复与复核分支、交互提问、状态保存、任务内产物、例行轨迹和显式经验准入。Benchmark v3 门控消融与 HEPToolBench 观察汇总于 [REVIEW](REVIEW.zh-CN.md) 和 [experiments](../experiments/README.zh-CN.md)。

发布安装与回归证据见[可迁移性](../experiments/portability/README.zh-CN.md)。后续架构方向：将仅配卡请求分流到对应交付形式。
