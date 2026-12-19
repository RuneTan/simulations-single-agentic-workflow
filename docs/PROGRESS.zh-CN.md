# 项目进展

[English](PROGRESS.md) · [README](../README.zh-CN.md) · [实验评述](REVIEW.zh-CN.md)

2026-12-19 — 修复 `model_backends.py` / `model_client.py` HTTP 通道对 `reasoning_effort` 的透传（补充单测 `tests/test_llm_backends.py`，工作流单测 **1,164/1,164** 全过），并发布 **`DeepSeek-V4.1-Flash (1214)` 低思考强度（`thinking=low`）完整 3 重复（360 次盲测）主结果**：
- **`full`（`L1+L2+L3`）** 达到 **22.67 ± 1.15/24（94.4 ± 4.8%）**（三轮 22、24、22；`24/24` 并集全覆盖，`1/72` 静默失败，`1.49M` 总 token / `0.40M` 非缓存），全面领先 `no_l3`（**93.1%**，`wz-mixed-helicity` 0/3、`1.41M`）、`no_l1`（**81.9%**、`3/72` 静默、`7.12M` = `4.8×`）、`no_l2`（**73.6%**、`4/72` 静默、`24.41M` = `16.4×` 总量 / `19.9×` 共同通过）与外部基线 **MadAgents v3**（`arXiv:2601.21015, arXiv:2607.22813`，`df24121`：**63.9%**、**25/72 静默失败**、**28.85M** 总 token / `1.56M` 非缓存 = `19.3×` 总量 / `21.4×` 共同通过）。已升格为 `experiments/particle_benchmark/` 正式主表与主图，并将 2026-12-18 `thinking=off` 360 次试验收纳为 `results/v41_nothink_sensitivity_summary.json` 敏感性对照（附无思考工具循环机制说明）。[Benchmark v3 报告](../experiments/particle_benchmark/README.zh-CN.md)

2026-12-18 — 完成 **Batches 1–7 物理与工程审计清零**（工作流单测 **1,163/1,163** 全过，零遗留硬缺陷）并发布基于 **`DeepSeek-V4.1-Flash (1214)` 关闭思考模式（`thinking=off`）的全新 360 次 Benchmark v3 消融与 MadAgents v3 对照结果**：
- **物理与检查器加固**：Gate 2 新增 MG5 原生 `dilepton_pt`（`ptllmin`）外腿槽位校验（存在外腿中微子或异味轻子对时明确拦截）并拒绝 `contribution="interference"` 与 `propagator_corrections="linearized"` 混用；Gate 3 将多粒子 `define` 核验升级为 PDG 集合一致性比对并覆盖嵌套衰变与限定符别名（`gate2_spec.py`、`gate3_card_rules.py`、`decay_chain.py`）；Gate 4 与交付读数新增独立 $1\to n$ 衰变分宽度显式报告（`reported_partial_width_GeV`，单位 GeV）。
- **状态机稳健性与透明化瘦身**：修复 `parameter_form` 自动修复循环中的暂停态保持问题，新增多待审复核队列（`pending_reviews`）与严格显式复核指令确认（`/accept`、`/repair`、`/reject`、`/abort`、`/defer`），以 `.resume.lock` 防止并发续跑踩踏，将过度复杂的 Pythia 衰变覆写逻辑精简为清晰中性的审阅提示，并新增专项回归模块 `tests/test_audit_batch1_fixes.py`。
- **全新 360 次盲测结果（`DeepSeek-V4.1-Flash 1214`，`thinking=off`，工作流 `8f52d99`，全量 0 思考 token、0 API 异常、0 泄露）**：`full`（`L1+L2+L3`）达 **20.33 ± 1.15/24（84.7 ± 4.8%）** 且**零静默失败（0/72）**（`12.96M` 总 token / `1.52M` 非缓存，`wz-mixed-helicity` 3/3 全部挽救）；对比 `no_l3`（**87.5%**、`0/72` 静默、`wz-mixed-helicity` 0/3、`10.64M`）、`no_l1`（**58.3%**、`9/72` 静默 Pythia 卡错误、`12.35M`）、`no_l2`（**0.0%**，Gate 3 保持 `0/72` 静默、`34.12M`）与外部基线 **MadAgents v3**（`arXiv:2601.21015, arXiv:2607.22813`，`df24121`：**13.9%**、**56/72 静默失败 [77.8%]**、**489.61M** 总 token / **6.93M** 非缓存 = 总量 `37.8×` / 共同通过 `45.2×`）。[Benchmark v3 报告](../experiments/particle_benchmark/README.zh-CN.md)

2026-12-09 — 完成物理检查器、粒子级分析与交付读数加固，并完成 **审计后 Benchmark v3 五组 × 三重复消融及外部基线 MadAgents v3 对比（360 次盲测）**：
- **架构与物理升级**：Gate 3 新增衰变链 SM LO 共振宽度一致性审计（`physics/widths.py`，对 SMEFTsim 默认 `WT` 或 MG5 `sm` 默认 `WH` 等偏差主动触发审阅）与 `eft.width_policy="auto"`（`parse_lha`、`gate2_spec`、`gate3_cards`、`card_preparation` 全链路支持 `DECAY ... Auto`）；Gate 4 `eft_validity` 监测（`SampleRequest.eft_cutoff_GeV`、`eft_validity_max_abs_weight_fraction=0.01`）扩展至同时跟踪部分子 $\sqrt{\hat{s}}$ 与 $t$ 道 $\sqrt{-t}$，并在有效越界 $|w|$ 超过 1% 时主动触发 `needs_review`；EFT 结合强制 Pythia 衰变时自动输出 `conditional_decay_notice` 物理提示；Gate 3 泛化官方 SMEFTsim 3.0.2 非活跃辅助传播子规则（排除 `NPprop` 时的 `z1`/`w1+`/`t1`/`h1`）；新增 `eft.width_policy="explicit_overrides"` 支持；`particle_analysis.py` 默认排除全部 prompt $e/\mu/\gamma$ 并在轻子 dressing 时跳过直接希格斯衰变光子；泛化 $t$-channel `dipole_recoil` 引导并将交互向导中内置 SM 默认顺序调整为 `default`（4FS 有质量 $b$）优先。
- **Benchmark v3 与 MadAgents v3 结果（`deepseek-flash`，`thinking=low`，360 次盲测，含第三轮审计局部刷新）**：`full`（`L1+L2+L3`）达到 **23.00 ± 1.00/24（95.8 ± 4.2%）** 且静默失败最低（**1/72**，`0.33/轮`，R3 获 24/24 满分，均值 **2.76M** tokens），全面领先 `no_l3`（**93.1%**，`0.67/轮`，1.47M）、`no_l1`（**91.7%**，`1.00/轮`，9.55M，`6.1×` 共同通过）、`no_l2`（**77.8%**，`0.67/轮`，28.93M，`20×` 共同通过）以及外部多智能体基线 **MadAgents v3**（`arXiv:2601.21015, arXiv:2607.22813`，`MadGraphTeam/MadAgents@df24121`：**58.3%**、**9.7 例/轮静默失败**、**157.12M** 总 token / **4.54M** 非缓存 token = 总量 `57×` / 共同通过 `210×`）。
- **仓库清理**：删除已被替代的旧版审计前基准数据与 2026-11-08 历史试点快照（`experiments/heptoolbench/`、`experiments/portability/`）。[Benchmark v3 报告](../experiments/particle_benchmark/README.zh-CN.md)

2026-12-04 — 补强 Gate 3 原生 SLHA 与 `QNUMBERS` 清单检查、细化 restriction 报错引导、修复 UFO `__pycache__` 哈希干扰与 `me_frame="all_final_state"` 带 `define` 前缀解析（`79f75c8`），并在交互终端新增 UFO 模型预选向导与 `/model` 命令（`0472fdb`）。

2026-12-03 — 将 `src/` 与 `scripts/` 全部可交付代码标准化为纯英文，引入正交 `runtime.native_card_preparation` 开关以支持 L1/L2/L3 独立消融（`ad2dbbd`）。

2026-11-28 — 重构工作流为模块化子包（`physics/`、`models/`、`checkers/`、`interaction/`、`workflow/`、`optional/`），并默认采用单次原生审卡（`/run`）+ 参数表单回退模式（`044288c`）。

2026-11-27 — 统一模型后端（OpenAI 兼容本地/vLLM、商业 API 与订阅 CLI），将经核验的 LHE + HepMC2 与确定性读数设为粒子级默认交付，并新增离线审卡计算包与 Nikhef 发布导出（`6f581a8`）。

2026-11-26 — 引入 Pythia 8.317 粒子级簇射流水线与原生审卡门禁（`4476639`）。

后续规划：接入 Mistral 并在冻结的 24 题基准上开展横评、基于运行轨迹的离线确定性规则自进化（经人工审核与回归测试门控），以及扩展至 NLO、重加权与 Nikhef HTCondor 大规模 NSBI 样本生产。
