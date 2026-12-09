# 确定性物理规则

[English](README.md) · [源代码总览](../../README.zh-CN.md)

工作流与检查器共用这些规则，解释 MadGraph 请求、原生卡片和生成证据。

## 文件清单

| 文件 | 用途 |
|---|---|
| [`orders.py`](orders.py) | 解释产生过程与 EFT 耦合阶选择条件。 |
| [`decay_chain.py`](decay_chain.py) | 解析嵌套衰变，识别外腿与过程通道。 |
| [`polarization.py`](polarization.py) | 解释极化标记并验证矩阵元参考系。 |
| [`scales.py`](scales.py) | 解释实际生效的因子化能标开关。 |
| [`boson_cuts.py`](boson_cuts.py) | 解析玻色子横动量切选对象并安装原生切选钩子。 |
| [`widths.py`](widths.py) | 对照 SM 树图 LO 共振宽度校验衰变链卡片宽度（`WT`、`WZ`、`WW`、`WH`）。 |
| [`readers.py`](readers.py) | 读取 LHE 初始化记录、banner 分段、SLHA（含 `DECAY ... Auto`）与运行卡设置。 |

## 常用入口

支持的输入见 [参数参考](../../../docs/ParaList.zh-CN.md)。在仓库根目录运行 `./run.sh test -q tests/test_boson_cuts.py tests/test_polarization.py` 执行专项测试。
