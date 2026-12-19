# Simulations Single Agentic Workflow

[English](README.md) · [架构](docs/ARCHITECTURE.zh-CN.md) · [结果](docs/REVIEW.zh-CN.md) · [参数](docs/ParaList.zh-CN.md) · [检查器](docs/ToolList.zh-CN.md) · [Linux / Nikhef 部署](docs/DEPLOYMENT.zh-CN.md) · [实验](experiments/README.zh-CN.md)

一个 Agent 将自然语言物理请求转化为 MadGraph 仿真和分析。LangGraph 管理执行阶段与持久状态，五个独立脚本在对应交接处检查环境、请求、原生卡片、事件样本和经验条目。

工作流根据用户请求和 SMEFTsim UFO 生成并核验 MadGraph LHE。粒子级任务继续用 Pythia 8 生成 HepMC2，默认交付经核验的 LHE、HepMC2 与确定性数值汇总（适当时自动包含部分子 $\sqrt{\hat{s}}$ 与 $t$ 道 $\sqrt{-t}$ EFT 有效性监测及 1% $|w|$ 提醒，以及条件衰变物理提示）。自定义分析程序与图件按需启用，默认采用排除中微子及全部 prompt $e/\mu/\gamma$ 的洁净真值喷注口径。如需探测器模拟，由用户在工作流之外手动完成。每个任务保存输入、检查反馈、执行轨迹和 token 用量。

## 快速开始

需要 Linux x86_64、Bash、curl、tar、make、g++ 和 gfortran。安装程序创建独立 Python 环境，并下载带校验和的固定版本模型与后端；这些项目依赖的安装无需管理员权限。

```bash
git clone https://github.com/RuneTan/simulations-single-agentic-workflow.git
cd simulations-single-agentic-workflow
./scripts/setup.sh
cp .env.example .env.local
chmod 600 .env.local
# 编辑 .env.local，选择后端并配置连接。
./run.sh chat
```

通过 `NSBI_MODEL_PROVIDER` 选择模型后端。本地模型使用 `local` 连接 vLLM 或 Ollama 等 OpenAI 兼容服务。Codex、Claude 和 Gemini 订阅分别使用 `codex-cli`、`claude-cli` 和 `gemini-cli`，复用已登录的 CLI。API 支持 `deepseek`（默认）、`openai` 和 `anthropic`。具体设置见 `.env.example`，可写入环境变量或 `.env.local`。

启动 `./run.sh chat` 后，交互界面会先引导预选本次会话使用的 UFO 模型（内置 SM 或官方 SMEFTsim 3.0.2 的 5×2 味对称/电弱方案与限制卡，也可选择由文本自动识别，随时可用 `/model` 切换），随后以英文输入物理请求（所有可交付模块、交互提示、参数表标签、校验报错与审卡清单均采用纯英文运行，便于跨团队维护）。Planner 会提取设置，遇到歧义时可以提问。参数齐全无误时，默认只需在真实卡片复核时确认一次。存在缺项、冲突、校验错误或原生制卡回退时，会打开参数表。`/tasks` 查看任务，`/resume task1` 继续任务，`/quit` 退出。完整请求示例见 [examples/request.txt](examples/request.txt)。

用 `/params [补充说明]` 可先打开参数表。带参数表的 JSON 任务可设置 `runtime.require_parameter_review=true`。`/list` 查看常用参数及来源，`/all` 查看完整表单，`/ufo cHW` 在当前模型中查询系数和默认值。用 `/set process p p > z h` 或 `/set nevents 2000` 修改字段，数组和对象用 JSON，例如 `/set coefficients {"cHW":1}`。`/text <补充说明>` 交给 Planner 提取文字中的设置。遇到冲突可用 `/keep <字段>` 保留手填值，或用 `/use <字段>` 采用文字。表单提示需要确认时，用 `/confirm` 查看完整配置并输入 `yes` 开始制卡。`/back` 保存草稿，之后可用 `/resume taskN` 继续。

标准双粒子不变质量谱由固定程序直接从 LHE 生成。逐箱权重和统计误差保存在数值表，读数页单独列出 LHE 中各子过程的截面与积分误差。其他观测量、配对规则、分析切选或归一化要求可填写在 `analysis.plot_request`，由分析 Agent 完成。交付后直接输入问题即可讨论这份样本，输入 `/back` 返回任务窗口，`/quit` 退出。也可以用 `/resume taskN` 重新打开已完成任务并提问。

生成事例前会暂停，显示原始要求和实际卡片中的硬散射初态、别名、过程与衰变、束流、PDF、尺度、切选和模型参数。打开 Markdown 清单可以看全部原卡和切选钩子。用 `/run` 放行当前版本，`/params` 打开参数表修改，`/revise <物理设定>` 退回规划，`/recard <卡片问题>` 退回制卡，或用 `/back` 保存并稍后审阅。使用 JSON 任务时可将对应命令写入 `user_decisions[card_review.topic]` 后恢复。无人值守实验可以显式设置 `runtime.require_card_review=false`。

```bash
./run.sh inspect
./run.sh test -q
./.venv/bin/python -I -B scripts/run_task.py --request-file examples/request.txt
```

## 输入与输出

生成设置描述过程、SMEFTsim 模型、参数点、耦合阶、束流、PDF、切选、事件数和种子；分析设置描述可观测量、粒子配对、筛选、分箱和归一化。仅指定过程时从 SM 点出发，其余仿真设置由 Agent 记录默认选择或向用户询问。

任务自动编号并保存在 `workspace/tasks/taskN/`。`outputs.json` 索引 LHE、粒子级任务的 HepMC2、数值表和总结，以及交付模式生成的程序和图件。`trajectory.jsonl` 与 `trajectory_summary.json` 记录可见决策、工具调用、检查、修复、耗时和 API token 用量。继续执行会向同一任务追加记录。

当前生成流程交付事例样本与数值读数，并支持按需分析。独立配卡交付是后续扩展方向。检查器负责明确配置与数值一致性，物理解释由 Agent 和用户复核。通用命令以运行工作流的操作系统账号权限执行。

## 仓库结构

| 位置 | 用途 |
|---|---|
| [`src/`](src/README.zh-CN.md) | `nsbi_agent` 总览、CLI 入口与子包依赖关系 |
| [`src/nsbi_agent/workflow/`](src/nsbi_agent/workflow/README.zh-CN.md) | LangGraph 阶段、模型客户端、工具、作业、shower、离线计算包、状态与轨迹 |
| [`src/nsbi_agent/checkers/`](src/nsbi_agent/checkers/README.zh-CN.md) | 环境、请求、原生卡片和样本检查（Gate 1–4） |
| [`src/nsbi_agent/physics/`](src/nsbi_agent/physics/README.zh-CN.md) | 确定性物理规则（耦合阶、衰变链、极化、能标、boson 切选）与 LHE/SLHA 读取器 |
| [`src/nsbi_agent/models/`](src/nsbi_agent/models/README.zh-CN.md) | UFO 选择、官方/参考模型存储、静态目录与限制卡解析 |
| [`src/nsbi_agent/interaction/`](src/nsbi_agent/interaction/README.zh-CN.md) | 交互终端、参数表单 UI 与任务分配 |
| [`src/nsbi_agent/optional/`](src/nsbi_agent/optional/README.zh-CN.md) | 部分子/粒子级分析、绘图、图表问答与经验入库（Gate 5） |
| [`scripts/`](scripts/README.zh-CN.md) | 安装、后端启动与可复用验证 |
| [`tests/`](tests/README.zh-CN.md) | 模块化回归与小型独立测试样例 |
| [`examples/`](examples/README.zh-CN.md) | 自然语言请求与检查器输入模板 |
| [`docs/`](docs/README.zh-CN.md) | 中英文架构、参数、检查器与部署说明 |
| [`experiments/`](experiments/README.zh-CN.md) | 公开结果数据、图和 benchmark 适配程序 |
| [`deploy/nikhef/`](deploy/nikhef/README.zh-CN.md) | Nikhef Stoomboot HTCondor 提交模板 |

安装生成 `.venv/`、`.tools/`、`models/` 和 `backends/`，运行生成 `workspace/` 与 `memory/`。这些目录、本地凭据和原始任务轨迹均不进入 Git。

## 可复现设置

Python 依赖由 `uv.lock` 锁定。Agent 使用 Python 3.12.12，MadGraph 2.9.27 使用单独的 Python 3.10.12。安装涵盖 SMEFTsim 3.0.2 的十个官方变体，以及维持现有过程默认值的固定参考模型。限定范围的导入兼容层在内存中转换旧 UFO 支持代码，保留模型源文件哈希。

[实验索引](experiments/README.zh-CN.md)发布基于 `DeepSeek-V4.1-Flash (1214)` 低思考强度（`reasoning_effort="low"`）的 360 次盲测 Benchmark v3（`mg5-pythia8-24-v3`）三重复防护层消融（L1/L2/L3）与外部多智能体基线 **MadAgents v3** 主结果（**94.4%** 通过率、**1/72** 静默失败、**1.49M** 总 token / **0.40M** 非缓存 vs. **63.9%**、**8.3** 静默/轮 [`25/72`]、**28.85M** 总 token / **1.56M** 非缓存），同时附带 `thinking=off` 敏感性对照及全部十个官方 UFO 变体的运行验证。[进度](docs/PROGRESS.zh-CN.md)记录最新改动。

本项目未指定许可证。第三方声明只适用于列明的上游材料与依赖，见[来源说明](docs/THIRD_PARTY_NOTICES.zh-CN.md)。

## 粒子级交付

新装环境可从项目根目录启动 `./scripts/mg5.sh`，在 MadGraph 提示符执行 `install pythia8`。若需单独安装接口，执行 `install mg5amc_py8_interface`。本项目验证的组合是 Pythia 8.317 与 MG5aMC_PY8_interface 1.3。

在参数表中将 `simulation.stage` 设为 `particle`。完成 MadGraph 硬事件检查后，工作流调用 Pythia 8.317 和 MG5aMC_PY8_interface 1.3。公共 shower 使用项目锁定的 19 条 ATLAS A14 NNPDF23LO 调谐命令。可用 `simulation.shower.seed` 指定独立的随机种子，用 `simulation.shower.decays` 按执行顺序列出逐粒子衰变设置。

任务工作区的 `shower/` 保存实际运行卡、日志、压缩 HepMC 和关联到原始 LHE 的 SHA-256 指纹。交付中的 `events` 为 LHE 路径，`hepmc` 为未过滤的 HepMC2 路径，并随样本提供确定性的事件计数、生成器截面（独立 $1\to n$ 衰变报告 GeV 分宽度）等数值读数。

可通过 `runtime.particle_analysis=true` 启用自定义分析。对于带权单变量谱，也可在任务 JSON 中直接附上 `{"particle_spectrum":{"edges":[0,20,40,60],"units":"GeV","counters":[]}}`。分析 Agent 编写物理选择函数，工作流逐事件运行它、记录上下溢，并用硬截面和名义权重绘制带统计误差的每箱截面。可用项目 Python 重放：

```bash
python -m nsbi_agent.optional.particle_analysis /path/to/analysis_config.json /path/to/selector.py
```
