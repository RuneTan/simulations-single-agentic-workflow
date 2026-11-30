# UFO 模型与参数目录

[English](README.md) · [源代码总览](../../README.zh-CN.md)

本包解析所请求的 UFO 模型标识，并向工作流与检查器提供模型和限制卡元数据。

## 文件清单

| 文件 | 用途 |
|---|---|
| [`selection.py`](selection.py) | 将模型查询映射到模型标识及所属集合。 |
| [`store.py`](store.py) | 检查已安装的官方或参考 UFO 源并核验其来源。 |
| [`catalog.py`](catalog.py) | 加载和提取静态模型元数据，并读取内置模型的限制卡。 |
| [`restrictions.py`](restrictions.py) | 将限制卡数值解释为固定参数、保留的默认值与等值分组。 |
| [`model_catalog.json`](../data/model_catalog.json) · [`model_catalog.sha256`](../data/model_catalog.sha256) · [`mg5-sm-2.9.27.json`](../data/mg5-sm-2.9.27.json) | 保存静态模型目录、校验摘要及 MG5 内置 SM 目录。 |

## 常用入口

安装程序填充仓库根目录下的 `models/` 模型存储，详见 [安装脚本](../../../scripts/README.zh-CN.md)。

在仓库根目录运行 `./run.sh test -q tests/test_catalog.py` 检查参数目录。
