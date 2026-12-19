# 工作流与实验评述

[English](REVIEW.md) · [总入口](../README.zh-CN.md) · [检查器](ToolList.zh-CN.md) · [参数表](ParaList.zh-CN.md) · [进度](PROGRESS.zh-CN.md) · [实验](../experiments/README.zh-CN.md)

## 工作流

单个受控 Agent 负责理解请求、制卡、调用 MadGraph、分析与解释结果；LangGraph 管理任务状态、后台作业与交接。五道独立检查器覆盖环境、请求规范、原生卡片与 LHE banner（含衰变链 SM LO 宽度一致性与 `DECAY ... Auto`）、事件样本（含部分子 $\sqrt{\hat{s}}$ 与 $t$ 道 $\sqrt{-t}$ EFT 有效性监测及 1% $|w|$ 提醒）和经验准入。具体契约见检查器与参数文档。

```mermaid
flowchart LR
    A[请求与工作区] --> B[环境与请求检查]
    B --> C[制卡与人工复核]
    C --> D[启动与等待作业]
    D --> E[样本与 banner 检查]
    E --> F[分析与交付]
    F --> G[按需经验准入]
```

检查通过后推进任务；可修复问题退回规划或制卡阶段重检。遇到 `needs_review`，Agent 将处置结论绑定至具体的检查编号、版本、阶段与指纹（`accepted` 推进、`repaired` 重检、`deferred` 暂停等待用户输入），默认允许两次自动修复。粒子级任务默认交付经核验的 LHE、HepMC2 及确定性数值读数（适当时自动附带 EFT 有效性监测与条件衰变物理提示）；自定义分析按需启用，默认采用排除中微子及全部 prompt $e/\mu/\gamma$ 的洁净真值喷注口径。

## 执行与复核约定

1. 日常使用 `./run.sh chat`；批量运行调用 `create_task`、`run_task` 和 `run_resume`。每个新任务分配独立工作区，生成与分析设置分开记录。
2. 退出码 3 表示等待已有后台作业，恢复时继续查询同一 `job_id`；退出码 5 表示等待 `user_decisions`。状态、检查点与日志均保存在任务目录内。
3. 开展对照实验时需冻结代码、题面、模型与配对种子。三层防护支持独立开关：第一层（结构化 `parameter_form`）、第二层（`runtime.native_card_preparation`，默认 `true`）与第三层（`runtime.gates_enabled`，默认 `true`）。
4. 复核优先查看 `outputs.json`、`summary.json` 和 `trajectory_summary.json`，按需核对原生卡片、banner、LHE、直方图与 `trajectory.jsonl`。API 输入 token 统计包含缓存命中。
5. 先检索共享经验库，经第 5 道检查器核对后再显式写入。并行任务按过程、参数点或种子隔离工作区。

```bash
./run.sh test -q
./.venv/bin/python -I -B scripts/check_deployment.py
```

## Benchmark v3：三重复防护层消融与 MadAgents v3 外部基线

在审计后的 Benchmark v3（`mg5-pythia8-24-v3`，基于 ATLAS PMG 拓扑的 24 道粒子级盲测题）上，我们在审计清零并补齐 HTTP `reasoning_effort` 透传的版本（`35fea7c`）上使用统一模型 **`DeepSeek-V4.1-Flash (1214)`（`deepseek-flash`）低思考强度（`thinking=enabled, reasoning_effort=low`，全量核验 0 API 异常、0 基准错误、0 路径泄露）** 与完全一致的逐题配对种子完成了 **5 组 × 3 重复 = 360 次盲测**（报告均值 ± 样本标准差 `ddof=1`）：

- **`full`（L1+L2+L3）**：**22.67 ± 1.15/24（94.4 ± 4.8%）**（三轮 22、24、22；R2 满分），**0.33 ± 0.58 静默失败（1/72）**，0.67 暂停（`sm-dilepton-cut` 合理 `ask_user`），0.33 显式失败，**104.0 ± 34.2 次调用 / 1.49 ± 0.69M 总 token（非缓存 `0.40M`）**，耗时 `1,246 ± 60 s`，3/3 全通 **21/24**（**24/24** 并集全覆盖；`wz-mixed-helicity` 3/3 全部挽救）。
- **`no_l3`（L1+L2）**：**22.33 ± 0.58/24（93.1 ± 2.4%）**（三轮 22、23、22），0.00 静默失败，0.67 暂停，1.00 显式失败（`wz-mixed-helicity` 三轮均因产出 5,517/6,000 短缺事例失败），**87.7 ± 31.6 次调用 / 1.41 ± 0.87M 总 token（非缓存 `0.31M`，共同通过 `0.84×`）**，耗时 `1,108 ± 71 s`，3/3 全通 21/24（并集 23/24）。
- **`no_l1`（L2+L3）**：**19.67 ± 0.58/24（81.9 ± 2.4%）**（三轮 20、19、20），1.00 ± 1.00 静默失败（3/72），3.00 显式失败，**425.3 ± 26.1 次调用 / 7.12 ± 0.57M 总 token（非缓存 `1.02M`，总量 `4.77×` / 共同通过 `2.85×`）**，耗时 `1,856 ± 1,236 s`，3/3 全通 14/24。
- **`no_l2`（L1+L3）**：**17.67 ± 1.53/24（73.6 ± 6.4%）**（三轮 16、19、18），1.33 ± 1.15 静默失败（4/72），4.00 显式失败，**1,049.7 ± 190.8 次调用 / 24.41 ± 4.59M 总 token（非缓存 `3.59M`，总量 `16.4×` / 共同通过 `19.9×`）**，耗时 `1,326 ± 39 s`，3/3 全通 12/24。
- **`madagents_v3`（外部基线，`arXiv:2601.21015, arXiv:2607.22813`，`MadGraphTeam/MadAgents@df24121`）**：**15.33 ± 2.52/24（63.9 ± 10.5%）**（三轮 13、15、18；0 泄露；外置统一 Pythia 8 簇射），**8.33 ± 2.08 例/轮静默失败（25/72 = 34.7%）**，**524.7 ± 50.5 LLM 步（`643.7` 次工具调用）/ 28.85 ± 4.72M 总 token（非缓存 `1.56M`）**（**总量 19.3× / 共同通过 21.4×**），耗时 `1,870 ± 86 s`（4 路并发），3/3 全通仅 **7/24**。

总体来看，L1 带来 +12.5 pp 收益并省 4.8× 总 token，L2 带来 +20.8 pp 收益并省 16.4× 总 token（共同通过 19.9×），L3 挽救短缺 LHE（`wz-mixed-helicity` 3/3 vs 0/3），`full` 将静默物理失败压至 `madagents_v3` 的 1/25（`1/72` vs `25/72`）。在配套的 **360 次 `thinking=off` 敏感性对照**（`results/v41_nothink_sensitivity_summary.json`）中，关闭思考使 `full` 温和回落至 **84.7%**（`0/72` 静默、`12.96M`），而 `no_l2` 归零至 **0.0%**、`madagents_v3` 崩塌至 **13.9%**（`56/72` 静默、`489.61M`，两端均受无思考工具循环影响，且 `workflow` 侧叠加了 `agent.py` 3 条 `search_manual` 驱逐机制）。[Benchmark v3 报告](../experiments/particle_benchmark/README.zh-CN.md)

## 后端 UFO 运行验证

官方 SMEFTsim 3.0.2 全部十个 UFO 变体均在 Python 3.10 + MadGraph 2.9.27 下通过端到端生成验证（各 100 个 SM 双轻子事例），170 个固定源文件哈希零改动。[UFO 运行验证](../experiments/ufo_compatibility/README.zh-CN.md)
