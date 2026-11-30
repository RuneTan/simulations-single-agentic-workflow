# 源代码目录

[English](README.md) · [仓库首页](../README.zh-CN.md)

`nsbi_agent` 包含任务命令行、LangGraph 编排、独立检查和仿真支持。

## 文件清单

| 文件 | 用途 |
|---|---|
| [`__main__.py`](nsbi_agent/__main__.py) · [`backend.py`](nsbi_agent/backend.py) | 分发命令行指令并读取已安装的后端元数据。 |
| [`workflow`](nsbi_agent/workflow/README.zh-CN.md) | 推进任务阶段，管理持久状态、执行与交付。 |
| [`checkers`](nsbi_agent/checkers/README.zh-CN.md) | 定义契约并实现第 1–4 道检查。 |
| [`physics`](nsbi_agent/physics/README.zh-CN.md) | 提供确定性物理规则和产物读取器。 |
| [`models`](nsbi_agent/models/README.zh-CN.md) | 选择和核验 UFO 模型并读取参数目录。 |
| [`interaction`](nsbi_agent/interaction/README.zh-CN.md) | 处理终端输入、参数表单与任务分配。 |
| [`optional`](nsbi_agent/optional/README.zh-CN.md) | 提供分析、绘图、图表问答和第 5 道检查。 |

## 常用入口

在仓库根目录运行 `./run.sh chat` 进入交互终端，或运行 `./run.sh inspect` 检查环境。

命令行分发到终端、任务运行器或检查器。终端调用运行器，工作流调用检查器、物理规则和模型接口，检查器也使用物理及模型工具。模型选择与玻色子切选共用检查器契约，可选功能复用工作流服务。 [架构](../docs/ARCHITECTURE.zh-CN.md)
