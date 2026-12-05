# 实验

[English](README.md) · [工作流评述](../docs/REVIEW.zh-CN.md)

| 实验 | 问题 | 公开材料 |
|---|---|---|
| [Benchmark v3 与防护层消融](particle_benchmark/README.zh-CN.md) | 结构化参数表（L1）、确定性原生制卡（L2）和自动检查器（L3）如何分别影响粒子级物理通过率与 API 用量？ | 第 2 轮（`79f75c8`）5 组 × 3 轮消融（360 次试验，均值 ± 标准差）及第 1 轮（`ad2dbbd`）修复对比、历史轮次、逐题一致性、来源指纹和两张总览图 |
| [HEPToolBench](heptoolbench/README.zh-CN.md) | 生成工作流能否交付三个外部 benchmark 用例要求的卡片？ | 原始用例与评分器、API 执行和评分程序、六轮结果 |
| [UFO 兼容性](ufo_compatibility/README.zh-CN.md) | 十个官方变体能否在 Python 3 下生成小样本？ | 各模型事件数与源文件完整性检查 |
| [可迁移性](portability/README.zh-CN.md) | 全新下载能否独立安装和运行？ | 发布验证摘要 |

Benchmark v3（`mg5-pythia8-24-v3`）是粒子级配对消融的基准。HEPToolBench 与 UFO 兼容性记录历史试点。私有定义、参考样本、原始事例与任务轨迹留在本地，哈希标识对应的原始记录。

后续实验在 `experiments/` 下单独建立目录，存放请求、清单、结果表与图。工作流的活动状态仍由 `workspace/tasks/` 管理，实验清单引用它。仅将检查过的公开文件加入 Git；`.gitignore` 明确列出已发布实验，默认忽略新运行目录。
