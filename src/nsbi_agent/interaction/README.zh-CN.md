# 交互任务界面

[English](README.md) · [源代码总览](../../README.zh-CN.md)

终端将自然语言请求分配为任务，并在审阅及交付阶段收集用户输入。

## 文件清单

| 文件 | 用途 |
|---|---|
| [`terminal.py`](terminal.py) | 运行对话循环、打开已有任务、调用任务运行器并处理审阅及图表对话。 |
| [`form_ui.py`](form_ui.py) | 显示可编辑参数表，收集字段修改与答复。 |
| [`tasks.py`](tasks.py) | 分配和列出任务，保存答复与表单，并收集交付产物。 |

## 常用入口

在仓库根目录运行 `./run.sh chat`。交互终端启动时会引导预选 UFO 模型（内置 `sm` 或官方 SMEFTsim 3.0.2 的 5×2 味对称/电弱方案与限制卡），随时可用 `/model` 切换；输入 `/help` 查看终端命令，输入 `/params` 请求参数审阅。

任务运行器管理持久化的执行状态。

[任务工作流](../workflow/README.zh-CN.md) · [参数参考](../../../docs/ParaList.zh-CN.md)
