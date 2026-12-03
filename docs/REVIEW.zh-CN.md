# 工作流与实验复核

[English](REVIEW.md) · [使用入口](../README.zh-CN.md) · [工具](ToolList.zh-CN.md) · [参数](ParaList.zh-CN.md) · [进度](PROGRESS.zh-CN.md) · [实验](../experiments/README.zh-CN.md)

## 工作流

单 Agent 负责理解请求、配卡、调用 MadGraph、分析和解释。LangGraph 管理任务状态、后台作业和阶段交接。五个检查器分别检查环境、请求、实际卡片与 banner、样本和经验准入。卡片与事件的判定依据见工具清单和参数表。

```mermaid
flowchart LR
    A[请求与工作区] --> B[环境与请求检查]
    B --> C[配卡和复核]
    C --> D[启动作业与等待]
    D --> E[核对样本与 banner]
    E --> F[分析与交付]
    F --> G[按需检查经验候选]
```

检查成功后推进。可修复的问题回到规划或配卡并复检。`needs_review` 由 Agent 针对对应检查编号、版本、阶段和指纹逐项处理。`accepted` 推进，`repaired` 复检，`deferred` 保存问题并等待用户。默认允许两次自动修复，完整预算见参数表。粒子级默认交付经核验的 LHE、HepMC2 与确定性读数和数值表。自定义分析程序与图件按需启用。

## 执行与复核

1. 日常用 `./run.sh chat`。批跑用 `create_task`、`run_task` 和 `run_resume`。新任务自动分配独立工作区，生成设置和分析设置分别记录。
2. 退出码 3 表示等待已有作业，恢复时查询同一 `job_id`。退出码 5 表示等待回答，补齐 `user_decisions` 后继续。任务状态、检查点和日志均留在对应任务目录。
3. 比较实验时固定代码、原始请求和配对预算。三层架构防护支持独立正交消融：第一层（结构化 `parameter_form`，自由规划时省略）、第二层（`runtime.native_card_preparation` 默认 `true`，设为 `false` 关闭确定性 `prepare_confirmed` 与 `export_process`）和第三层（`runtime.gates_enabled` 默认 `true`，设为 `false` 跳过自动检查及其反馈、审阅和修复）。任务由项目内 Agent 运行和修复，外部评分器读取产物。
4. 先读 `outputs.json`、`summary.json` 和 `trajectory_summary.json`。按需复读原生卡片、banner、LHE、直方图及 `trajectory.jsonl`。分别报告运行状态、请求符合度、数值和解释。API 的输入 token 已包含缓存命中。复算费用与原任务费用分别统计。
5. 共享经验先检索，写入前由⑤检查并显式保存。并行运行时按过程、参数点或随机种子划分工作区，最终分析等相应样本就绪。

```bash
./run.sh test -q
./.venv/bin/python -I -B scripts/check_deployment.py
```

## Benchmark v3 与正交防护层消融

在冻结的纯英文代码提交 `ad2dbbd` 上，我们在 Benchmark v3（`mg5-pythia8-24-v3`，24 题 × 5 组 = 120 次试验）上完成了覆盖第一层（结构化 `parameter_form`）、第二层（确定性原生制卡）与第三层（Gate 1–4 检查器）的 **5 组正交消融**（`deepseek-flash`、`thinking=low`、逐题配对种子）：

- **`full`（L1+L2+L3）**：**21/24** 物理通过（18/20 Core、3/4 Extended），2 例语义映射静默失败（`ew-ss-emu-vvjj`、`sm-wz-trilepton`），1 例安全暂停（`wz-ow-interference`），**129 次调用 / 1.45M token**（五组最低消耗与最快 779 s 墙钟耗时）。
- **`no_l3`（L1+L2）**：**23/24** 物理通过（20/20 Core、3/4 Extended），0 例静默失败，1 例零事例崩溃（`sm-zjj-qcd`），**138 次调用 / 1.70M token**（20 道共同通过题上为 `full` 的 1.23×）。
- **`no_l1`（L2+L3）**：**18/24** 物理通过（16/20 Core、2/4 Extended），1 例 shower 重复命令静默失败（`single-top-tchan-5f`），**5 道 SMEFTsim 题中 4 道在自由规划阶段失败**，**613 次调用 / 7.84M token**（16 道共同通过题上为 `full` 的 4.91×）。
- **`no_l2`（L1+L3）**：**11/24** 物理通过（8/20 Core、3/4 Extended），**10 例静默物理失败**（9 例因手改 `param_card.dat` 触发 `Native SLHA inventory differs`），2 例耗尽 48 步上限，**1,021 次调用 / 21.45M token**（11 道共同通过题上为 `full` 的 14.62×）。
- **`none`（全关）**：**14/24** 物理通过（12/20 Core、2/4 Extended），**8 例静默物理失败**（7 例 SLHA 漂移、1 例篡改 `qnumbers`），2 例运行失败，**1,156 次调用 / 21.27M token**（13 道共同通过题上为 `full` 的 15.29×）。

五组并集覆盖全部 **24/24** 物理拓扑。结果表明：L2 是可靠性与成本的最大承重柱（节省约 15× token），L1 对 SMEFTsim 规划不可或缺（节省约 5× token），L3 在共同通过题上进一步降低 18.6% 消耗并兜底运行异常，而语义级偏差仍需默认保留的运行前原生审卡（`/run`）。早期仅 L3 配对消融（`044288c/b1308c3`：开 23/24 vs 关 22/24）与重构前基线 `v3_r3_low`（`ef8719a`：23/24）均完整保留在数据档案中。[Benchmark v3 报告](../experiments/particle_benchmark/README.zh-CN.md)

## 外部 benchmark 和后端验证

HEPToolBench 三道 MadGraph 卡片题各跑一次有门控和无门控。六轮均未交付独立卡片。后端完成数分别为 2/3 和 3/3。task17 的实际 banner 符合六项设置，官方评分为 1.00。现有生成流程把卡片请求继续推进到仿真和分析。task16 在 `U35_alphaScheme` 的模型导入处失败。随后单独扩展 Python 3 兼容层，十个官方 UFO 变体各完成 100 个 SM 双轻子事件的运行检查。[HEPToolBench 报告](../experiments/heptoolbench/README.zh-CN.md) · [UFO 运行验证](../experiments/ufo_compatibility/summary.json)
