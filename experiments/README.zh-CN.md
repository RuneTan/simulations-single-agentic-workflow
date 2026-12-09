# 实验

[English](README.md) · [工作流评述](../docs/REVIEW.zh-CN.md)

| 实验 | 问题 | 公开材料 |
|---|---|---|
| [Benchmark v3 防护层消融与 MadAgents v3 基线对比](particle_benchmark/README.zh-CN.md) | 结构化参数表（L1）、确定性原生制卡（L2）和独立物理检查器（L3）如何影响通过率与 API 用量，并与外部多智能体基线（`MadAgents v3`）相比表现如何？ | 5 组 × 3 重复盲测数据（**360 次试验**，均值 ± 标准差）、逐题一致性、SHA-256 来源指纹和两张总览图 |
| [UFO 兼容性](ufo_compatibility/README.zh-CN.md) | 十个官方 SMEFTsim 3.0.2 变体能否在 Python 3 下稳定生成并通过校验？ | 各模型事件数与源文件完整性检查 |

Benchmark v3（`mg5-pythia8-24-v3`）是当前标准的粒子级评测基准。私有题面定义、参考样本、原始事例与任务轨迹留在本地，并通过 `provenance.json` 中的 SHA-256 哈希建立溯源。

后续新实验可在 `experiments/` 下单独建立目录，存放请求、清单、结果表与图件，仅将核查后的公开文件纳入 Git；`.gitignore` 默认忽略临时 `runs/` 目录。
