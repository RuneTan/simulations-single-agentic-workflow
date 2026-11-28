# Benchmark v3 与门控消融

[English](README.md) · [实验索引](../README.zh-CN.md)

Benchmark v3（`mg5-pythia8-24-v3`）包含 24 道题（20 道 Core、4 道 Extended）。每题生成 5,000–16,000 个候选事例，参考样本为 20,000–64,000 个事例。运行环境为 MadGraph 2.9.27、Pythia 8.317 和 MG5aMC_PY8_interface 1.3，采用两束 6.5 TeV 质子束。独立评分要求硬过程、shower 和 fiducial 检验全部通过。

`v3_ablation_low_on` 与 `v3_ablation_low_off` 使用同一冻结代码（`044288c/b1308c3`）、`deepseek-flash`、`thinking=low`，逐题匹配硬过程和 shower 种子。两组均保留结构化 `parameter_form` 作为第一层防护，以及确定性的原生制卡 `prepare_confirmed` 和固定 Pythia 8 接口作为第二层防护。这些共有机制有助于解释无门控组仍通过 22/24。消融测量第三层五道自动检查器及其反馈和修复的边际贡献。`v3_r3_low`（`ef8719a`，`gates=on`）是重构前的同基准对照。

## 通过率与用量

| 轮次 | 完成 | 物理通过 | Core | Extended | 静默物理失败 | 检查记录 | API 调用 | 总 token |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `gates=on` | 23/24 | **23/24** | 19/20 | 4/4 | 0 | 119 | 169 | 2,782,027 |
| `gates=off` | 23/24 | **22/24** | 18/20 | 4/4 | 1 | 0 | 145 | 1,810,493 |
| `v3_r3_low` | 24/24 | **23/24** | 19/20 | 4/4 | 1 | 123 | 291 | 5,064,264 |

开启门控组与关闭门控组的通过题目并集覆盖 **24/24**。静默物理失败指工作流报告完成、但未通过独立物理评分的交付。

全量 24 题中，开启门控使用 2,782,027 token，关闭门控使用 1,810,493 token。开启门控的 `ew-os-wwjj` 单题超时与重试共消耗 1,479,785 token（1.48M）。在**双方共同通过的 21 题**中，开启门控为 **103 次调用、1,172,427 token**，关闭门控为 **116 次调用、1,344,044 token**，开启门控节省 **12.8%** token。逐题耗时之和分别为 4,181.22 s 与 4,358.48 s。`invisible-z-recoil` 从关闭门控的 332,186 token 降至开启门控的 54,325 token。共同通过子集的用量结论受该子集限制。

重构前基线通过 23/24，消耗 5.06M token。与重构后开启门控组共同通过的 22 题中，总用量从 4,265,956 降至 1,229,757 token。该对照反映了模块重构与默认单次原生卡片复核后的变化，两项改动的各自贡献未单独测量。

## 三道差异题

- `ew-4ljj`（仅开启门控通过）。关闭门控时，`qed_order=2` 绕过 Gate 2，流程回退到模型手写卡并完成交付，独立评分发现硬过程通道或耦合阶错误。
- `wwz-born`（仅开启门控通过）。关闭门控时，参数表缺少 `production.qed_order`，任务暂停。重构前基线则把粒子级 fiducial 喷注切选写入生成阶段，因 `cut_decays` 设置被硬过程评分拒绝。
- `ew-os-wwjj`（仅关闭门控通过）。开启门控时，低思考强度 Planner 把 `drjj > 0.3` 反转为 `drjjmax = 0.3`。该设置语法合法，积分在 3,600 s 超时，触发 `prepare_cards` 重试，运行最终停在轮询上限，未交付错误样本。要纠正这类语义切选反转，仍需人工审卡或跨阶段回退到 `plan_resolve`。

## 公开数据

轮次起止时间取最早任务状态开始和最晚状态或轨迹时间戳，`wall_seconds` 为两者的观测跨度。逐题耗时之和包含并行任务时间。输入 token 已包含缓存命中。检查记录取最终状态的 `check_history` 条数，参数修复统计 `parameter_repair_started`，阶段修复取最终状态的 `repairs`。来源指纹对应本地原始文件。私有答案卡、定义、参考样本和原始轨迹留在本地。

[轮次 CSV](results/v3_ablation_rounds.csv) · [题目 CSV](results/v3_ablation_cases.csv) · [逐题运行 CSV](results/v3_ablation_trials.csv) · [汇总 JSON](results/v3_ablation_summary.json) · [来源指纹](provenance.json)

![物理通过率与 API token 用量](figures/v3_ablation_overview.png)

![逐题结果矩阵，按 Core 与 Extended 分组](figures/v3_ablation_matrix.png)
