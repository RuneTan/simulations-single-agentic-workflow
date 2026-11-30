# 可选分析与经验

[English](README.md) · [源代码总览](../../README.zh-CN.md)

这些模块支持部分子级与粒子级分析、图表交付以及经核验经验的复用。

## 文件清单

| 文件 | 用途 |
|---|---|
| [`analysis_template.py`](analysis_template.py) · [`analysis_config.json`](analysis_config.json) | 提供独立的 LHE 分析与示例配置。 |
| [`analysis_delivery.py`](analysis_delivery.py) | 组织标准分析、自定义分析及图表交付。 |
| [`particle_analysis.py`](particle_analysis.py) | 读取 HepMC 事例，应用粒子选择器并生成带权谱及图表。 |
| [`decay_objects.py`](decay_objects.py) | 遍历祖先与衰变产物，构建可见衰变四动量。 |
| [`plot_questions.py`](plot_questions.py) | 根据当前任务的图表和样本证据回答问题。 |
| [`experience.py`](experience.py) | 实现第 5 道经验检查，检索并管理关联证据的经验条目。 |

## 常用入口

在任务中设置 `runtime.particle_analysis=true` 或提供 `particle_spectrum`，即可请求粒子级分析。

在仓库根目录运行 `./run.sh check-experience <input.json>`，可独立执行第 5 道检查。 [检查器示例](../../../docs/ToolList.zh-CN.md)
