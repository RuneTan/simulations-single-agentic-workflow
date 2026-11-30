# 脚本

[English](README.md) · [仓库首页](../README.zh-CN.md)

在仓库根目录运行命令。公开运行入口位于本目录顶层。

## 文件清单

| 位置 | 用途 |
|---|---|
| 顶层 | `setup.sh` 安装环境，`run_task.py` 与 `run_batch.sh` 运行任务，`run_reviewed_compute.py` 与 `run_compute_batch.sh` 处理已审阅计算包。MG5 包装脚本选择固定版本的后端环境。`check_deployment.py` 检查主机安装，`export_release.py` 构建发布归档。 |
| [setup/](setup) | 安装固定版本后端与 UFO 源，重建模型目录或 MG5 手册，并导出模型清单。JSON 清单锁定安装和打包所用的来源。 |
| [verify/](verify) | 独立核查 LHE 分析与 MG5 banner，验证 UFO 的运行能力，并准备可直接运行的示例。 |

## 常用入口

在仓库根目录运行以下命令，展开当前检出目录下的示例产物路径。

```bash
.venv/bin/python -I -B scripts/verify/prepare_examples.py
```

[检查器示例](../docs/ToolList.zh-CN.md) · [Nikhef 部署](../docs/DEPLOYMENT.zh-CN.md)
