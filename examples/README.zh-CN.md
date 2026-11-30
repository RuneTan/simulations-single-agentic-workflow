# 示例输入

[English](README.md) · [仓库首页](../README.zh-CN.md)

示例包括批处理请求、可直接使用的检查输入，以及需要本地产物路径的检查模板。

## 文件清单

| 文件 | 用途 |
|---|---|
| [`request.txt`](request.txt) | 供批处理入口使用的部分子级生成与分析纯文本请求。 |
| [`request_sm.json`](request_sm.json) | 用于规范校验的最小 SM 衰变请求。 |
| [`environment.json`](environment.json) | 环境检查使用的 Python 包预期版本。 |
| [`check_existing_cards.json`](check_existing_cards.json) | 使用 SM 衰变卡片夹具的第 3 道检查模板。 |
| [`check_sample.json`](check_sample.json) · [`two_events.lhe`](data/two_events.lhe) | 第 4 道检查模板及含重加权的两事例 LHE 样本。 |
| [`check_experience.json`](check_experience.json) | 以生成的样本报告为证据的第 5 道经验检查模板。 |

## 常用入口

安装后在仓库根目录运行以下命令。

```bash
./.venv/bin/python -I -B scripts/verify/prepare_examples.py
./run.sh validate-spec examples/request_sm.json
./run.sh check-sample .cache/examples/check_sample.json
```

[prepare_examples.py](../scripts/verify/prepare_examples.py) 将 `{PROJECT_ROOT}` 替换为仓库根目录，将 `{EXAMPLE_OUTPUT}` 替换为其中的 `.cache/examples/` 目录。脚本在该目录写入三份检查输入，展开夹具的过程卡，并生成 `sample_report.json`。 [全部检查示例](../docs/ToolList.zh-CN.md) · [测试夹具](../tests/README.zh-CN.md)
