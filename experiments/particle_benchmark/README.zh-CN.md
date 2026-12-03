# Benchmark v3 与正交防护层消融

[English](README.md) · [实验索引](../README.zh-CN.md)

Benchmark v3（`mg5-pythia8-24-v3`）包含 24 道题（20 道 Core、4 道 Extended）。每题生成 5,000–16,000 个候选事例，参考样本为 20,000–64,000 个事例。运行环境为 MadGraph 2.9.27、Pythia 8.317 和 MG5aMC_PY8_interface 1.3，采用两束 6.5 TeV 质子束。独立评分要求硬过程、shower 和 fiducial 检验全部通过。

为将三层架构防护的各自贡献彻底解耦（而非仅消融最后一层检查器），我们在同一冻结的纯英文代码提交（`ad2dbbd`）上完成了 **5 组正交消融实验**（24 题 × 5 组 = **120 次盲测**），统一使用 `deepseek-flash`、`thinking=low` 及逐题配对的硬过程和 shower 随机种子：

- **L1 — 结构化参数表（`parameter_form`）**：基于 UFO 目录的引导式参数提取、模式归一化与制卡前校验（`stages_plan._plan_parameters`）。
- **L2 — 确定性原生制卡（`prepare_confirmed` + `export_process`）**：由确定性脚本导出过程并填充 SLHA 与运行卡（`runtime.native_card_preparation`）。
- **L3 — 独立确定性检查器（Gate 1–4）**：覆盖环境、物理规格、原生卡片/banner 与 LHE 样本的自动门控及有限自动修复（`runtime.gates_enabled`）。

## 五组正交消融结果（`ad2dbbd`，120 次试验）

| 实验组 | L1 | L2 | L3 | 完成 | 物理通过 | Core | Extended | 静默物理失败 | 检查记录 | 参数 / 阶段修复 | API 调用 | 总 Token | 共同通过题相对 `full` 倍数 | 墙钟耗时 |
|---|:---:|:---:|:---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`full`** (`v3_ortho_full`) | 开 | 开 | 开 | 23/24 | **21/24 (87.5%)** | 18/20 | 3/4 | 2 *（1 暂停）* | 116 | 17 / 0 | **129** | **1,447,491** | **1.00×** | **779 s** |
| **`no_l3`** (`v3_ortho_no_l3`) | 开 | 开 | 关 | 23/24 | **23/24 (95.8%)** | 20/20 | 3/4 | 0 *（1 失败）* | 0 | 13 / 0 | 138 | 1,698,538 | **1.23×** *（20 题）* | 948 s |
| **`no_l1`** (`v3_ortho_no_l1`) | 关 | 开 | 开 | 19/24 | **18/24 (75.0%)** | 16/20 | 2/4 | 1 *（1 暂停，4 失败）* | 113 | 0 / 10 | 613 | 7,840,952 | **4.91×** *（16 题）* | 958 s* |
| **`no_l2`** (`v3_ortho_no_l2`) | 开 | 关 | 开 | 21/24 | **11/24 (45.8%)** | 8/20 | 3/4 | **10** *（1 暂停，2 失败）* | 114 | 13 / 2 | 1,021 | **21,451,209** | **14.62×** *（11 题）* | 1,531 s |
| **`none`** (`v3_ortho_none`) | 关 | 关 | 关 | 22/24 | **14/24 (58.3%)** | 12/20 | 2/4 | **8** *（2 失败）* | 0 | 0 / 0 | **1,156** | **21,273,449** | **15.29×** *（13 题）* | 1,130 s |

*`no_l1` 的墙钟耗时为实际运行跨度之和（第 7 题后因外部 API 账户余额耗尽触发 HTTP 402 暂停，充值后在冻结提交 `ad2dbbd` 上补跑其余 17 题，并在清理 `no_l2` 遗留的共享 UFO `__pycache__` 后于洁净环境下重跑了 `eft-zh-combined`）。静默物理失败指工作流报告完成、但未通过独立物理评分的交付。五组通过题目的并集覆盖全部 **24/24** 拓扑。

## 各防护层的核心结论

1. **L2（确定性原生制卡）是物理保真度与推理成本的最大承重柱。** 仅关闭 L2（`no_l2`）即导致物理通过率暴跌至 **11/24（45.8%）**、静默物理失败飙升至 **10 例**，且总 Token 消耗暴涨 **14.8 倍**（2,145 万 token / 1,021 次调用，对比 `full` 的 145 万 token / 129 次调用；在 11 道共同通过题上为 **14.62×**）。`no_l2` 中 10 例静默失败有 **9 例**（`none` 中 8 例有 **7 例**）在独立评分中报 `Native SLHA inventory differs`：失去 L2 后，Card Agent 自行读取 `restrict_no_b_mass.dat` / `parameters.py` 并手改或重写 `param_card.dat`（额外注入 `Block Wolfenstein` 与轻费米子 Yukawa 等受限零参数），破坏了 MadGraph 原生导出的 SLHA 块清单，而当前 Gate 3 仅核对参数值未能捕获此类块清单漂移。另有 2 题（`vbf-h-tautau`、`sm-ww-decays`）耗尽 48 步制卡上限。此外，`no_l2` 中自由运行的 Card Agent 在不带 `-B` 参数的情况下用 `python3` 导入了共享的 `SMEFTsim_U35_MwScheme_UFO`，在模型目录内生成 `__pycache__/*.pyc`，直接导致并发运行的同组任务 `wz-ow-interference` 因模型文件指纹异常而暂停——印证了确定性隔离工具对共享环境安全的必要性。
2. **L1（结构化参数表）对 SMEFTsim 复杂任务至关重要，并将规划成本压缩约 5 倍。** 仅关闭 L1（`no_l1`）使物理通过率降至 **18/24（75.0%）**，总 Token 消耗上升 **5.4 倍**（784 万 token / 613 次调用；在 16 道共同通过题上为 **4.91×**），修复负担由轻量级参数修复（17 → 0）转移为昂贵的跨阶段重试（0 → 10）。失去 L1 的 UFO 目录引导与结构化约束后，**5 道 SMEFTsim 题目中有 4 道失败**（`charged-wh-eft`、`wz-ow-interference`、`vbf-h-cpodd` 因反复翻阅 UFO 源码耗尽 30 步 `plan_resolve` 上限；`eft-zh-combined` 因在 `simulation.process` 中保留 `generate ` 前缀在审阅处暂停），`w-charm-charge` 耗尽 Gate 3 修复配额，`single-top-tchan-5f` 在 Pythia 卡片中静默重复写入了 `SpaceShower:dipoleRecoil = on`。由于 L2+L3 仍在运行，静默物理失败被控制在 1 例。
3. **L3（Gate 1–4 独立检查器）在共同通过题上进一步降低成本、兜底运行异常，并明确了人工审卡的职责边界。** 在同时开启 L1+L2 的前提下，`full` 取得了全部 5 组中最低的 API 调用次数（**129 次**）、最低总 Token（**1.45M**）和最短墙钟耗时（**779 s**），在双方共同通过的 20 题上比 `no_l3` 节省 **18.6% Token**（1.20M / 107 次 vs 1.47M / 119 次，`no_l3` 为 `full` 的 1.23×）。在 `no_l3` 中，`sm-zjj-qcd` 将 `drjj > 0.4` 与 `drjl > 0.2` 误填为上限，导致 MadGraph 产出 0 个 LHE 事例，关闭 Gate 4 后无法触发零截面回退而在 shower 阶段崩溃。另一方面，`full` 在 `thinking=low` 下的 3 例未通过清晰刻画了确定性检查器的边界：`wz-ow-interference` 因非法 `restriction="default"` 被 L1/L3 安全暂停（避免错误运行），而 `ew-ss-emu-vvjj`（将单轻子 $p_T$ 误映射为 `dilepton_pt`）与 `sm-wz-trilepton`（过程串遗漏 `QED=2`）属于语法合法但语义偏差的配置，这也正是默认流程保留运行前单次原生卡片人工复核（`/run`）的直接动因。
4. **全关对照组（`none`）呈现高成本与大面积静默失真。** 同时关闭 L1/L2/L3 后，`none` 仅通过 **14/24（58.3%）**，消耗 **1,156 次调用与 2,127 万 token**（在 13 道共同通过题上为 `full` 的 **15.29×**），产生 **8 例静默物理失败**（7 例 `Native SLHA inventory differs` 与 1 例 `charged-wh-eft` 篡改 `qnumbers 9000005 2`）及 2 例运行失败（`direct-photon-jet` 超 30 步、`qg-dijet` 产物路径缺失）。在 5 组全部通过的 4 道公共题（`ew-4ljj`、`boosted-zbb`、`wwz-born`、`top-chromodipole`）上，随着防护层剥离，Token 消耗呈数量级攀升：**15.5 万**（`full`）→ **29.8 万**（`no_l3`）→ **102.9 万**（`no_l1`）→ **262.4 万**（`none`）→ **336.8 万**（`no_l2`）。

## 历史配对 L3 消融与重构前基线（2026-11-28）

为保持纵向可比性，公开 CSV 与 JSON 仍完整保留早期在 `044288c/b1308c3` 上进行的仅 L3 配对消融（`v3_ablation_low_on` vs `v3_ablation_low_off`，L1+L2 均开启）及重构前基线 `v3_r3_low`（`ef8719a`）：

| 历史轮次 | 代码版本 | L1 / L2 / L3 | 完成 | 物理通过 | 静默物理失败 | API 调用 | 总 Token |
|---|---|---|---:|---:|---:|---:|---:|
| `v3_ablation_low_on` | `044288c/b1308c3` | 开 / 开 / 开 | 23/24 | **23/24** | 0 | 169 | 2,782,027 |
| `v3_ablation_low_off` | `044288c/b1308c3` | 开 / 开 / 关 | 23/24 | **22/24** | 1 | 145 | 1,810,493 |
| `v3_r3_low` | `ef8719a` | 开 / 开 / 开 | 24/24 | **23/24** | 1 | 291 | 5,064,264 |

在早期这组仅 L3 配对实验中，21 道共同通过题上开启门控消耗 1.17M token（103 次调用），关闭门控为 1.34M（116 次调用，节省 12.8%）；开启门控的 `ew-os-wwjj` 因 3,600 s 积分超时重试消耗 1.48M token，关闭门控的 `ew-4ljj` 发生静默物理失败。

## 公开数据

轮次起止时间对应开始到结束的观测跨度，`sum_case_elapsed_seconds` 为逐题耗时之和（含并发）。输入 token 已包含缓存命中。`check_records` 为最终状态 `check_history` 条数，`param_repairs` 统计 `parameter_repair_started` 事件，`stage_repairs` 取最终状态 `repairs`。来源指纹对应本地原始汇总文件；私有答案卡、定义、参考样本与原始轨迹保留在本地。

[轮次 CSV](results/v3_ablation_rounds.csv) · [题目 CSV](results/v3_ablation_cases.csv) · [逐题运行 CSV](results/v3_ablation_trials.csv) · [汇总 JSON](results/v3_ablation_summary.json) · [来源指纹](provenance.json)

![五组正交消融的物理通过率与 API Token 用量](figures/v3_ablation_overview.png)

![五组正交消融的逐题结果矩阵](figures/v3_ablation_matrix.png)
