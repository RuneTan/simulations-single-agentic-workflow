# 实验

[English](README.md) · [工作流评述](../docs/REVIEW.zh-CN.md)

| 实验 | 问题 | 公开材料 |
|---|---|---|
| [粒子级基准测试（v2 与 v3）](particle_benchmark/README.zh-CN.md) | 工作流能否在 24 道 LO/SMEFT 拓扑上交付通过独立物理评分的粒子级 HepMC2 样本？ | Benchmark v3（3 轮 × 24 题）与 v2（19 轮）汇总表、脱敏 JSON 摘要、manifest 哈希指纹与两张总览图 |
| [门控消融](gate_ablation/README.zh-CN.md) | 自动检查如何影响四组配对的生成任务？ | 成本、输入输出表、直方图数据和五张图 |
| [HEPToolBench](heptoolbench/README.zh-CN.md) | 生成工作流能否交付三个外部 benchmark 用例要求的卡片？ | 原始用例与评分器、API 执行和评分程序、六轮结果 |
| [UFO 兼容性](ufo_compatibility/README.zh-CN.md) | 十个官方变体能否在 Python 3 下生成小样本？ | 各模型事件数与源文件完整性检查 |
| [可迁移性](portability/README.zh-CN.md) | 全新下载能否独立安装和运行？ | 发布验证摘要 |

粒子级基准测试汇总最新的 v2（`mg5-pythia8-20-v2`）与 v3（`mg5-pythia8-24-v3`）实测结果；门控消融、HEPToolBench 与 UFO 兼容性总结历史试验。表格保留测得数值；公开 JSON 中的路径为相对路径或脱敏标签。私有基准定义、参考样本、原始事件与任务轨迹不进入 Git。记录的哈希用于标识本地原始记录，不作为改写后公开摘要的校验和。

后续实验在 `experiments/` 下单独建立目录，存放请求、清单、结果表与图。工作流的活动状态仍由 `workspace/tasks/` 管理，实验清单引用它。仅将检查过的公开文件加入 Git；`.gitignore` 明确列出已发布实验，默认忽略新运行目录。
