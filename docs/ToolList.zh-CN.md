# 独立检查器

[English](ToolList.md) · [README](../README.zh-CN.md) · [架构](ARCHITECTURE.zh-CN.md) · [参数](ParaList.zh-CN.md)

工作流自动调用以下五个模块，也可通过 CLI 独立检查已有文件。

| 编号／命令 | 功能 | 输入 | 输出 |
|---|---|---|---|
| 1 inspect | 查询环境并比较期望版本 | 可省略；包／后端名称与期望版本 | 实际版本、路径、通过项和差异 |
| 2 validate-spec | 整理 SM／EFT 点并检查参数一致性 | simulation，可附 production／analysis／自由扩展 | 原请求、指纹、默认值来源、逐点系数与输入差异 |
| 3 validate-cards | 对照请求检查实际卡片 | request、卡片绝对路径，可附 banner 与请求指纹 | 参数、贡献阶数、尺度、cut 和记录配置的对照 |
| 4 check-sample | 按初始化与事件层级逐记录读取 LHE／LHE.gz | event_file，可给预期事件数、权重 ID、退出码、日志、`eft_cutoff_GeV` 与 `eft_validity_max_abs_weight_fraction` | 实际事件数、nominal／各权重的 sumw、sumw2、负权重数、部分子 `partonic_shat_GeV`、`eft_validity`（$\sqrt{\hat{s}}$ 与 $t$ 道 $\sqrt{-t}$）与日志末尾 |
| 5 check-experience | 整理可复用经验并核对证据与审阅 | lesson、applies_to、evidence、review | ready／review／revise、带证据指纹的 entry 与条目指纹 |

工具 2 校验物理请求规范，存在外腿中微子或异味轻子对时拦截不安全的 MG5 原生 `dilepton_pt`（`ptllmin`），拒绝 `contribution="interference"` 与 `propagator_corrections="linearized"` 混用，并检查嵌套衰变与限定符中的多粒子别名。工具 3 在生成前比较卡片（`configuration`），生成后比较记录的 banner（`run_record`），包含多粒子 `define` 的 PDG 集合一致性校验、原生 SLHA/`QNUMBERS` 清单审计、衰变链共振宽度 LO 一致性校验（对 SMEFTsim 默认 `WT` 或 MG5 `sm` 默认 `WH` 等偏差发出审阅提醒，并支持 `eft.width_policy="auto"` / `DECAY ... Auto`）以及排除 `NPprop` 时官方 SMEFTsim 3.0.2 非活跃辅助传播子（`z1`/`w1+`/`t1`/`h1`）的通用校验；后者读取 MG5 2.9.27 的 CDATA 包裹和列表型设置。工具 4 区分存储的事件权重与 init 中报告的截面（独立 $1\to n$ 衰变以 `reported_partial_width_GeV` 报告 GeV 分宽度），在提供 `eft_cutoff_GeV` 时同时监测部分子 $\sqrt{\hat{s}}$ 与 $t$ 道动量转移 $\sqrt{-t}$ 超过 $\Lambda$ 的占比，且当有效越界 $|w|$ 占比超过 `eft_validity_max_abs_weight_fraction`（默认 `0.01`）时主动触发 `needs_review`（`sample.eft_validity`）；工具 5 将经验绑定到实际提供的证据版本和复核记录。

覆盖范围是环境身份、SMEFTsim 独立输入、MG5 2.9.27 配置、LHE 结构与统计、经验的证据。Agent 和用户评估物理解释及需求匹配。

## 运行小型示例

文件检查器使用绝对路径。下面的命令用当前仓库路径填充模板，并生成两个事件的样本检查报告：

```bash
./.venv/bin/python -I -B scripts/verify/prepare_examples.py
./run.sh validate-spec examples/request_sm.json
./run.sh validate-cards .cache/examples/check_existing_cards.json
./run.sh check-sample .cache/examples/check_sample.json
./run.sh check-experience .cache/examples/check_experience.json
```

`examples/` 中的 JSON 使用 `{PROJECT_ROOT}` 和 `{EXAMPLE_OUTPUT}` 作为模板标记。`prepare_examples.py` 将可直接运行的输入写入 `.cache/examples/`，检查器 API 接收明确的文件路径。完整格式、单位和默认值见参数表。

## 本地手册查询

规划和制卡阶段可调用 `search_manual(query, section)`，限定 `commands`、`run_card`、`workflow` 或查询全部。关键词索引收录本机 MG5 2.9.27 的命令帮助、原生 LO 运行卡注册表，以及当前可编辑字段、切选映射和请求参数说明。每条结果标注出处。每次最多返回三段，共 2,400 字符；每个阶段保留最近三次的完整查询结果。题目、试跑记录和参考答案独立保存。用 `.tools/mg5-venv/bin/python scripts/setup/build_mg5_manual.py` 可从固定版本重新导出 MG5 资料；授权文件位于 `docs/third_party/MadGraph-NCSA.txt`。
