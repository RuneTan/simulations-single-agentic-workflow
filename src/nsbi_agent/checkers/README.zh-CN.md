# 独立检查器

[English](README.md) · [源代码总览](../../README.zh-CN.md)

第 1–4 道检查在任务的各个交接点核验输入与证据。

## 文件清单

| 文件 | 用途 |
|---|---|
| [`gate1_environment.py`](gate1_environment.py) | 第 1 道检查核验已安装的运行环境。 |
| [`gate2_spec.py`](gate2_spec.py) | 第 2 道检查验证仿真请求规范。 |
| [`gate3_cards.py`](gate3_cards.py) · [`gate3_card_rules.py`](gate3_card_rules.py) | 第 3 道检查使用确定性卡片规则读取原生 MG5 卡片并与请求比对。 |
| [`gate4_sample.py`](gate4_sample.py) | 第 4 道检查按预期输出核验 LHE 样本证据。 |
| [`contracts.py`](contracts.py) | 定义带类型的检查请求、报告与结果。 |
| [`graph_entry.py`](graph_entry.py) | 提供第 1、2 道检查的独立 LangGraph 入口。 |

## 常用入口

在仓库根目录运行 `./run.sh inspect` 或 `./run.sh validate-spec-graph examples/request_sm.json`。 [检查命令与契约](../../../docs/ToolList.zh-CN.md) · [可运行示例](../../../examples/README.zh-CN.md)
