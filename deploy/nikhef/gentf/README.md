# 将已审卡的 LHE 交给 Stoomboot 上的 ATLAS Gen_tf.py

这一步接收 NSBI 一次已完成任务的 `summary.json`。它从已验收的分析表核对原始 LHE 的 SHA-256，从实际运行卡读取束流能量，从样本检查读取事例数。提交方提供已核准的 **外部 LHE 输入型** shower job options 和相应 ATLAS release。需要在 JO 中核对矩阵元来源、tune、衰变、过滤和 EFT 权重处理。会自行生成硬过程的完整 MadGraph JO 会改变该实验的输入语义。

## 在提交节点准备

在以下 Bash 示例中，`TASK` 为工作流任务目录，`RELEASE` 是与 JO 相容的固定 release 字符串（如 `AthGeneration,X.Y.Z`，把版本替换成实值）。`JO` 可以是 CVMFS 已发布的数字 DSID，也可以是包含一个 `mc.*.py` 及配套文件的本地数字 DSID 目录。设为本地目录可将 JO 内容和指纹随作业冻结。设为数字时，worker 会通过 ATLAS 的作业选项目录解析它。本适配面向 EL9、Python 3 和对称 pp 束流。

```bash
python3 deploy/nikhef/gentf/prepare.py \
  --summary "$TASK/summary.json" --release "$RELEASE" --job-config "$JO" \
  --seed 7319 --max-events 10 --output "$PWD/gentf-pilot"
cd gentf-pilot
condor_submit -dry-run resolved.ad job.sub
condor_submit job.sub
```

若任务已搬家，另传 `--lhe /path/to/events.lhe.gz --table /path/to/analysis.json`。两个文件均按原交付记录校验。缺省请求与输入相同的事例数，带过滤的 shower 应根据输入余量指定合理的 `--max-events`。硬过程种子从卡片记录，`--seed` 是下游独立种子。

HTCondor 传送作业包到 EL9 CPU worker。worker 通过 CVMFS 加载 ATLAS，解开已核验的 LHE，将其作为 `--inputGeneratorFile` 交给 `Gen_tf.py`。输出目录为提交端的 `result-<ClusterId>-<ProcId>/`，包含输入清单、退出码以及 transform 产生的报告和日志。仅当 transform 成功，报告中 EVNT 的事例数与请求一致且文件具有 ROOT 文件头，才发布 `EVNT.pool.root`。接口保留生成器的物理配置决定权；后续物理验收应在 EVNT 单独检查权重、粒子组成和观测量。

已归档的基线另有 `deploy/nikhef/job.sub`，用于整条现有 MadGraph 链。此处的 `job.sub` 仅运行已审卡样本的下游 transform。真机验收需要可访问 ATLAS CVMFS 的 Stoomboot CPU 作业、已选 release 及与该样本相容的 JO。

参考文档见 [Nikhef CPU batch jobs](https://kb.nikhef.nl/ct/Batch_jobs.html) 和 [ATLAS Gen_tf](https://atlas-sw-doxygen.web.cern.ch/atlas-sw-doxygen/atlas_main--Doxygen/docs/html/d7/dff/namespaceGen__tf.html)。
