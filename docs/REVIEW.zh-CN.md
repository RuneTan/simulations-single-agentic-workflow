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
3. 比较实验时固定代码、原始请求和配对预算。`runtime.gates_enabled` 默认 `true`，`false` 用于移除自动检查及其反馈、审阅和修复的消融。任务由项目内 Agent 运行和修复，外部评分器读取产物。
4. 先读 `outputs.json`、`summary.json` 和 `trajectory_summary.json`。按需复读原生卡片、banner、LHE、直方图及 `trajectory.jsonl`。分别报告运行状态、请求符合度、数值和解释。API 的输入 token 已包含缓存命中。复算费用与原任务费用分别统计。
5. 共享经验先检索，写入前由⑤检查并显式保存。并行运行时按过程、参数点或随机种子划分工作区，最终分析等相应样本就绪。

```bash
./run.sh test -q
./.venv/bin/python -I -B scripts/check_deployment.py
```

## Benchmark v3 与门控消融

Benchmark v3（`mg5-pythia8-24-v3`）在 `deepseek-flash`、`thinking=low`、相同代码和逐题匹配种子下运行配对消融。开启门控通过 23/24，记录 119 条自动检查、0 例静默物理失败。关闭门控通过 22/24，记录 0 条自动检查，`ew-4ljj` 静默交付错误样本，`wwz-born` 因缺少表单参数暂停。开启门控的 `ew-os-wwjj` 超时并达到轮询上限。两组通过题目覆盖 24/24。

在双方共同通过的 21 题中，开启门控使用 103 次调用和 1,172,427 token，关闭门控使用 116 次调用和 1,344,044 token。开启门控在此子集节省 12.8% token，全量用量受 `ew-os-wwjj` 超时重试影响。重构前同基准对照 `v3_r3_low`（`ef8719a`）通过 23/24。[Benchmark v3 报告](../experiments/particle_benchmark/README.zh-CN.md)

## 外部 benchmark 和后端验证

HEPToolBench 三道 MadGraph 卡片题各跑一次有门控和无门控。六轮均未交付独立卡片。后端完成数分别为 2/3 和 3/3。task17 的实际 banner 符合六项设置，官方评分为 1.00。现有生成流程把卡片请求继续推进到仿真和分析。task16 在 `U35_alphaScheme` 的模型导入处失败。随后单独扩展 Python 3 兼容层，十个官方 UFO 变体各完成 100 个 SM 双轻子事件的运行检查。[HEPToolBench 报告](../experiments/heptoolbench/README.zh-CN.md) · [UFO 运行验证](../experiments/ufo_compatibility/summary.json)
