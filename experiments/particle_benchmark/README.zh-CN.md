# 粒子级基准测试（v2 与 v3）

[English](README.md) · [实验](../README.zh-CN.md) · [工作流评述](../../docs/REVIEW.zh-CN.md)

本目录汇总 **Simulations Single Agentic Workflow** 在粒子级物理基准上的端到端实测结果，覆盖 MadGraph5_aMC@NLO 2.9.27、Pythia 8.317 与 MG5aMC_PY8_interface 1.3 在对称 6.5 TeV pp 碰撞（`nn23lo1`）下的完整生成与 shower 交付。

本地隔离运行器（`deepseek-flash`，`gates=on`）先后执行了两代基准测试：
1. **Benchmark v2（`mg5-pythia8-20-v2`）**：20 道源自 ATLAS JO 的粒子级任务，每题 2,000 个硬事件，同时评分 HepMC2 样本与模型编写的粒子级谱选择器（包含 `r1`–`r14` 开发迭代轮次，以及 `r15_high`–`r19_low` 推理强度对照）。
2. **Benchmark v3（`mg5-pythia8-24-v3`）**：扩展至 24 题（20 道核心题 + 4 道扩展物理探针），候选事例数提升至 5,000–16,000，冻结参考样本为候选的 4 倍（20,000–64,000 事例，全部 24 题零空箱），逐题分配独立硬过程与 shower 种子，并采用 HepMC2 物理评分（`physics_pass = hard_pass ∧ shower_pass ∧ fiducial_pass`）。

私有基准答案卡、冻结参考样本、原始 LHE/HepMC2 事例文件和任务轨迹均保留在 Git 之外；本目录仅公开脱敏后的汇总表、本地 manifest/摘要哈希指纹与总览图。

## Benchmark v3（`mg5-pythia8-24-v3`）

| 轮次 | 日期（CET） | 模型 / 推理强度 | 工作流版本 | 完成数 | 物理通过 | 核心题 | 扩展题 | API 调用 | 总 token（缓存命中） | 墙钟耗时 |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| `v3_r1_medium` | 2026-11-28 | `deepseek-flash` / `medium` | `579a43a` 之后 | 18/24 | **17/24** | 14/20 | 3/4 | 391 | 7,010,728 (5,912,320) | 872 s |
| `v3_r2_medium` | 2026-11-28 | `deepseek-flash` / `medium` | `ef8719a` 之前 | 22/24 | **22/24** | 19/20 | 3/4 | 156 | 2,386,885 (1,803,520) | 1,092 s |
| `v3_r3_low` | 2026-11-28 | `deepseek-flash` / `low` | `ef8719a` | 24/24 | **23/24** | 19/20 | 4/4 | 291 | 5,064,264 (4,201,846) | 1,398 s |

- **跨轮覆盖率**：在 `v3_r2_medium` ∪ `v3_r3_low` 中，全部 **24/24** 道不同题目均取得完整 `physics_pass`（硬过程、shower 与 fiducial 统计检验全部通过）；其中 21/24 题在 `r2` 和 `r3` 均通过，15/24 题在全部三轮均通过。
- **4 道扩展物理探针（`v3_r3_low` 中 4/4 通过）**：`top-chromodipole`（胶子融合 $t\bar{t}$ 色偶极 SMEFT）、`wz-ow-interference`（带符号 $O_W$ 干涉项，含带符号分箱 $\chi^2$、正负产额与 $\cos 2\phi_Z$ 角矩）、`vbf-h-cpodd`（CP-odd VBF 希格斯有符号 $\Delta\phi_{jj}$ 不对称度）和 `sm-zjj-qcd`（QCD $Zjj$ 喷注横动量标量和）。
- **逐轮失败诊断**：
  - `v3_r1_medium`（7 题未通过）：3 道较慢任务触及初版运行器作业轮询上限（`ew-ss-emu-vvjj`、`wwz-born`、`wz-ow-interference`）；2 道强子衰变 VBS 任务因 `cut_decays` 处理陷入 `prepare_cards` 48 步上限（`ew-os-wwjj`、`ew-wzjj`）；`ew-4ljj` 因 `analysis.pair_pdg_ids=null` 暂停在参数表；`qg-dijet` 未通过硬过程通道/阶数核验。
  - `v3_r2_medium`（2 题未通过，22/22 已完成交付全部通过物理评分）：`sm-wz-trilepton` 因 Planner 写出组合模型后缀 `sm-zeromass_ckm` 在参数审核处暂停；`vbf-h-cpodd` 触及 `prepare_cards` 48 步上限。两项问题随后在提交 `ef8719a` 中修复（组合 `<model>-<restriction>` 自动规范化与零截面自动回退至 `plan_resolve`）。
  - `v3_r3_low`（1 题未通过，24/24 全部完成）：仅 `wwz-born` 被硬过程评分器拒绝（`Run card cut_decays: expected False, got True`），原因是低推理强度下 Planner 将粒子级 fiducial 喷注切选误写入生成阶段切选；该题在 `v3_r2_medium` 中已通过。

![Benchmark v3 逐轮通过率与 token 用量](figures/v3_round_progression.png)

![Benchmark v3 24 题逐轮结果矩阵](figures/v3_case_matrix.png)

## 前序 Benchmark v2（`mg5-pythia8-20-v2`）

前序 20 题 v2 基准（每题 2,000 硬事件，要求同时交付 HepMC2 与模型编写的粒子级谱程序）包含 14 轮开发迭代（`r1`–`r14`，2026-11-23–24）及 5 轮推理强度对照（`r15_high`–`r19_low`，2026-11-27）：

| 轮次 | 日期（CET） | 模型 / 推理强度 | 启动题数 | 评分题数 | 物理样本一致 | 完整通过 | 仅谱程序失配 | API 调用 | 总 token |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| `r10` | 2026-11-24 | `deepseek-flash` / `high` | 20 | 19 | 19/20 | 17/20 | 2 | 290 | 2,794,845 |
| `r15_high` | 2026-11-27 | `deepseek-flash` / `high` | 20 | 17 | 16/20 | 14/20 | 2 | 330 | 3,785,037 |
| `r16_medium` | 2026-11-27 | `deepseek-flash` / `medium` | 20 | 17 | 14/20 | 14/20 | 0 | 244 | 2,321,279 |
| `r17_high_retest` | 2026-11-27 | `deepseek-flash` / `high` | 3 | 3 | 3/3 | 3/3 | 0 | 126 | 1,139,740 |
| `r18_medium_retest` | 2026-11-27 | `deepseek-flash` / `medium` | 3 | 3 | 3/3 | 3/3 | 0 | 103 | 866,348 |
| `r19_low` | 2026-11-27 | `deepseek-flash` / `low` | 20 | 19 | 19/20 | 12/20 | 7 | 358 | 4,076,801 |

- **v2 开发收敛与对照验证**：单轮完整通过率由 `r1` 的 1/20 逐步提升至 `r6` 9/20、`r8` 14/20、`r9` 15/20、`r10` 17/20；叠加 `r11`/`r12`/`r14` 复跑后，自 `r10` 起累计独立复评通过 **20/20**。独立评分器正对照通过 20/20、负对照拒绝 20/20，题外迁移测试（$e^+e^- \to \mu^+\mu^-$，37 事例）端到端通过（对照与迁移测试不计入 Agent 成绩）。
- **推动 HepMC2 默认交付（`579a43a`）与 v3 升级的关键观察**：在 `r19_low` 中，19/20 题生成的硬过程与 HepMC2 样本全部通过物理与统计一致性检验（零硬过程物理失败），但其中 7 题仅因模型手写粒子级谱选择器存在偏差而被拒绝。由此在提交 `579a43a` 中将粒子级任务默认改为核验后的 LHE + HepMC2 交付（自定义谱分析改为显式开启），并将基准升级至 24 题更高统计量的 v3。

## 解释边界

上述轮次均伴随工作流迭代与缺陷修复（提交 `4476639` 至 `ef8719a`），因此单轮通过率与跨轮并集反映的是在这 24 种拓扑上的已验证覆盖度，而不等同于对未见 ATLAS JO 的外推泛化率。评估未见任务的泛化表现需在冻结代码版本下使用全新题目与独立随机种子进行盲测。

## 公开数据文件

- [Benchmark v3 逐轮汇总（CSV）](results/v3_rounds.csv) · [24 题结果矩阵（CSV）](results/v3_cases.csv) · [72 次逐题明细（CSV）](results/v3_trials.csv) · [v3 完整 JSON 摘要](results/v3_summary.json)
- [Benchmark v2 逐轮汇总（CSV）](results/v2_rounds.csv) · [v2 JSON 摘要](results/v2_summary.json)
- [来源与本地 manifest 哈希指纹](provenance.json)
