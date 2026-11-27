# Linux 与 Nikhef 部署

[English](DEPLOYMENT.md) · [README](../README.zh-CN.md)

工作流根据用户请求和 SMEFTsim UFO 生成并核验 MadGraph LHE。粒子级任务继续用 Pythia 8 生成 HepMC2，默认在核验 LHE/HepMC2 后直接交付事例样本、确定性截面与计数汇总（跳过自定义粒子级分析脚本，零额外模型调用）；如需按需启用自定义粒子级分析与辅助绘图，设置 `NSBI_PARTICLE_ANALYSIS=1` 或任务 `runtime.particle_analysis=true`（基准测试自动启用）。如需探测器模拟，由用户在工作流之外手动完成。

## 在最终目录安装

选择有足够空间存放生成过程和事件的 Linux x86_64 文件系统目录。项目的完整路径不能包含空格、制表符等空白字符。安装后保持目录位置，因为虚拟环境、原生编译产物和已保存任务包含绝对路径。更换机器时重新克隆并安装，任务历史归原安装使用。

```bash
git clone https://github.com/RuneTan/simulations-single-agentic-workflow.git
cd simulations-single-agentic-workflow
./scripts/setup.sh
./.venv/bin/python -I -B scripts/check_deployment.py --require-pythia8
./run.sh test -q
```

`setup.sh` 默认执行 `--all`，安装项目独立的 Python 3.12.12 和 3.10.12、锁定的 Python 依赖、SMEFTsim 模型、MadGraph 2.9.27，以及用于生成粒子级 HepMC2 的 Pythia 8.317 和 `MG5aMC_PY8_interface` 1.3。只做部分子级仿真时用 `--no-pythia8`，检查时省略 `--require-pythia8`。已有 MadGraph 部署可用 `--pythia8-only` 补装，`--python-only` 仅安装 Agent 环境。簇射依赖安装在后端的 `HEPTools/` 中。下载需要 HTTPS 访问，模型和后端安装器也支持缓存来源。

安装与运行前加载站点的 GCC/gfortran/make 工具链。簇射安装也需要 `wget`。启动入口保留站点模块的 `PATH` 与 `LD_LIBRARY_PATH`，同时隔离 Python 导入。`check_deployment.py` 检查依赖、模型和已安装的簇射组件版本，并编译、执行小型 Fortran 与 C++ 程序。可用 `MG5_PYTHON` 指定另一份 Python 3.10，默认使用项目独立安装的解释器。

复制 `.env.example` 为 `.env.local`，放在 `NSBI_RUN_ROOT` 或发布根目录，权限设为 `600`。通过 `NSBI_MODEL_PROVIDER` 选择模型后端。本地模型使用 `local` 连接 vLLM 或 Ollama 等 OpenAI 兼容服务。Codex、Claude 和 Gemini 订阅分别使用 `codex-cli`、`claude-cli` 和 `gemini-cli`，复用已登录的 CLI。API 支持 `deepseek`（默认）、`openai` 和 `anthropic`。环境变量优先于 `.env.local`。运行 `./run.sh probe-model` 可查看脱敏配置并验证连通性。

## Nikhef 执行

在 Stoomboot 交互节点安装和进行小型检查，持续仿真放到分配的计算作业中。Nikhef 官方说明包含 HTCondor、共享存储、`UseOS`、`JobCategory` 和 `$TMPDIR` 临时目录规则。[集群](https://kb.nikhef.nl/ct/Stoomboot_cluster.html) · [批处理](https://kb.nikhef.nl/ct/Batch_jobs.html)

推荐用 `scripts/export_release.py --output <目录> --version <版本> [--with-cache-bundle]` 导出不含 `.git` 与凭据的干净发布包及 `SHA256SUMS`，再传至 `/data/atlas/users/$USER/agentic-workflow/releases/<版本>/workflow` 原地重建。运行时将 `NSBI_RUN_ROOT` 指向发布目录外的独立持久目录（如 `/data/atlas/users/$USER/agentic-workflow/runs/<运行号>`），发布目录验收后可设为只读；高频中间文件自动走 `$TMPDIR`，关键小产物回存 `/project`。详见仓库外层 `docs/nikhef/MANUAL_MIGRATION.zh-CN.md`。[Nikhef 存储指南](https://kb.nikhef.nl/ct/Storage_overview.html)

```bash
mkdir -p "${NSBI_RUN_ROOT:-$PWD}/workspace/batch_logs"
condor_submit deploy/nikhef/job.sub \
  project_root="$PWD" run_root="${NSBI_RUN_ROOT:-$PWD}" \
  request_file="$PWD/examples/request.txt" cpus=2
condor_q
```

如果计算节点无外网或暂不启用模型 API，可先对已通过 `/run` 审卡的任务执行 `scripts/run_reviewed_compute.py pack --task-dir <任务目录> --output <计算包目录>`（输出 `bundle_sha256`），再用 `deploy/nikhef/compute.sub`（传入 `bundle_dir`、`output_dir` 与 `bundle_sha256`）在节点 `$TMPDIR` 离线完成 MG5 与可选 Pythia 8 计算并原子回写校验收据。

示例默认申请 2 个 CPU、4 GB 内存、EL9 容器和 `short` 队列；`cpus` 参数会自动同步给 HTCondor `request_cpus`、批脚本与 MadGraph 的 `nb_core`。生成作业时限为 3 小时，整个分配为 4 小时，规划与分析也会占用时间。课题组有要求时再添加组账户字段。

首次可使用同一提交描述通过 `condor_submit -interactive` 获取工作节点环境，并在那里运行 `scripts/check_deployment.py`。编译器、存储权限和模型服务访问取决于实际分配的环境。仓库可迁移性在本地测试，Nikhef 上的实机运行属于部署后的单独检查。

## 提问与继续执行

`./run.sh chat` 在窗口中处理提问。批任务需要回答时以退出码 5 保存问题并暂停。在适当的执行节点用 `/resume taskN` 回答，或在已保存任务 JSON 的 `user_decisions` 中填写主题与答案，然后运行：

```bash
./.venv/bin/python -I -B scripts/run_task.py --resume workspace/tasks/taskN/taskN.json
```

批入口会在同一分配内等待已有作业。分配终止后，继续执行会检查保存的作业状态并采用正常修复策略。退出码为：0 完成、1 失败、2 输入错误、3 等待作业（底层 task API）、5 等待回答。
