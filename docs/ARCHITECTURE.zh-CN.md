# 从物理请求到事件样本

[English](ARCHITECTURE.md) · [参数表](ParaList.zh-CN.md) · [检查器契约](ToolList.zh-CN.md)

交互任务从 `./run.sh chat` 开始。已有任务文件可以直接交给 `./run.sh task <task.json>`。两个入口都进入 `workflow/runner.py`，由 `run_task` 和 `run_resume` 驱动同一个 LangGraph 控制器。每个任务的工作区保存已确认的请求、实际卡片、检查记录、事件文件和交付摘要。

## 跟随一次默认运行

| 阶段模块 | 启用人工审卡时的主链路 |
|---|---|
| [stages_plan.py](../src/nsbi_agent/workflow/stages_plan.py) | `allocate → check_environment → plan_resolve → check_spec`。分配工作区、检查环境、解析请求。参数齐全无误时自动进入请求校验。缺项、冲突、校验错误、显式 `/params` 或审卡任务的原生制卡回退会触发参数表复核。 |
| [stages_cards.py](../src/nsbi_agent/workflow/stages_cards.py) | `prepare_cards → inject_fixture → check_cards → launch`。生成原生卡片，逐项与请求对照（含衰变链 LO 宽度一致性审计与 `DECAY ... Auto` 支持）。仅配置测试夹具时才会注入改动。默认只需在启动前人工确认一次，确认记录绑定本次实际卡片。 |
| [stages_run.py](../src/nsbi_agent/workflow/stages_run.py) | `await_job → check_sample`。MadGraph 2.9.27 写出 LHE，随后检查样本（启用非零 EFT 系数时同步监测部分子 $\sqrt{\hat{s}}$ 与 $t$ 道 $\sqrt{-t}$ 相对 $\Lambda$ 的截断有效性，越界 $|w|$ 占比超 1% 时触发 `needs_review`），并用 banner 复核实际运行配置。粒子级请求还会进入 `shower`，由 Pythia 8.317 生成 HepMC2。 |
| [stages_deliver.py](../src/nsbi_agent/workflow/stages_deliver.py) | `analyze_deliver → done`。默认粒子级交付会核对 HepMC2 哈希，报告事件计数、LHE 积分截面（独立 $1\to n$ 衰变报告 GeV 分宽度）、EFT 有效性监测，以及 EFT 结合强制 Pythia 衰变时的条件截面物理提示。要求起草经验条目的任务可在结束前进入 `experience`。 |

`workflow/graph.py` 注册节点并决定下一步。三层架构防护支持独立正交开关以便开展消融实验：第一层（结构化 `parameter_form`）、第二层（`runtime.native_card_preparation`，确定性 `prepare_confirmed` 与 `export_process`）以及第三层（`runtime.gates_enabled`，Gate 1–4）。`src/` 与 `scripts/` 下的全部可交付模块均以纯英文运行。发现不一致时可以返回负责该项修复的阶段（需人工介入时保留 `parameter_form` 修复暂停态）。需要判断的检查结果进入 `dispositions` 与 `pending_reviews` 队列，需要用户输入时停在 `awaiting_user` 并要求显式动作指令。每个节点都会保存任务状态。MadGraph 后台运行期间退出前台后，使用 `./run.sh resume <task.json>` 在工作区 `.resume.lock` 保护下继续轮询原作业。查证据看工作区的 `checks/`，查下一步看 `state.json`。[状态机](../src/nsbi_agent/workflow/graph.py) · [TaskStore](../src/nsbi_agent/workflow/state.py)

## 按问题找源码

| `src/nsbi_agent/` 下的包 | 职责 |
|---|---|
| [physics/](../src/nsbi_agent/physics) | 衰变链、耦合阶、极化、能标、玻色子切选与 SM LO 共振宽度一致性规则，以及物理产物读取器。 |
| [models/](../src/nsbi_agent/models) | 选择 UFO 模型与来源，核验安装文件，读取参数目录和限制卡。安装的模型文件位于仓库顶层的 `models/`。 |
| [checkers/](../src/nsbi_agent/checkers) | 第 1–4 道检查器、输入输出契约、原生卡片规则，以及独立运行检查器的图入口。 |
| [interaction/](../src/nsbi_agent/interaction) | 终端命令、参数表编辑、创建任务和收集交付文件。 |
| [workflow/](../src/nsbi_agent/workflow) | 阶段编排、模型调用、状态持久化、制卡、后台作业、淋浴和已审卡的离线计算包。`templates/` 保存三张 MG5 基线卡。 |
| [optional/](../src/nsbi_agent/optional) | 独立 LHE 绘图、粒子级选择器（默认排除全部 prompt $e/\mu/\gamma$ 的洁净喷注与排除直接希格斯光子的轻子 dressing）、图表问答和经验库。 |

粒子级任务默认交付 `hepmc_only`。需要额外分析时，设置 `runtime.particle_analysis` 或提供 `particle_spectrum`。部分子级任务仍执行 LHE 分析。绘图读取任务自己的 `analysis_config.json`。已有经验条目仍可在规划阶段检索，新起草的条目须经第 5 道检查器核对证据后才能入库。

## 运行、安装与独立验证

`scripts/` 顶层提供稳定的安装、任务、批处理、MG5、部署检查和发布入口。`scripts/setup/` 保存安装实现、固定来源清单，以及目录和手册构建脚本。`scripts/verify/` 提供 LHE 分析、MG5 banner、UFO 运行的独立核验工具和示例准备脚本。[脚本索引](../scripts/README.md) · [Nikhef 部署](DEPLOYMENT.zh-CN.md)
