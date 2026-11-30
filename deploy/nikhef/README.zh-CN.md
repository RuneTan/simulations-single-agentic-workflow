# Nikhef HTCondor 提交

[English](README.md) · [仓库首页](../../README.zh-CN.md)

两份提交文件均使用 Stoomboot 共享文件系统，并将日志写入运行根目录的 `workspace/batch_logs/`。

## 文件清单

| 文件 | 用途 |
|---|---|
| [`job.sub`](job.sub) · [`run_batch.sh`](../../scripts/run_batch.sh) | 从 `request_file` 启动任务。记录审阅确认后，传入 `batch_mode=--resume` 和已有任务 JSON 即可恢复。 |
| [`compute.sub`](compute.sub) · [`run_compute_batch.sh`](../../scripts/run_compute_batch.sh) | 使用 `bundle_dir`、`output_dir` 和已确认的 `bundle_sha256` 执行离线计算。 |
| `project_root`, `run_root` | 共享仓库与持久运行目录。运行根目录默认为 `project_root`。 |
| `cpus`, `memory`, `disk`, `job_category` | 默认申请 2 个 CPU、4 GB 内存、8 GB 磁盘，作业类别为 `short`。`cpus` 同时设置 `NSBI_CORES`。 |

## 常用入口

安装完成后在仓库根目录提交。

```bash
mkdir -p "${NSBI_RUN_ROOT:-$PWD}/workspace/batch_logs"
condor_submit deploy/nikhef/job.sub project_root="$PWD" \
  run_root="${NSBI_RUN_ROOT:-$PWD}" request_file="$PWD/examples/request.txt"
```

离线执行时，用 [run_reviewed_compute.py](../../scripts/run_reviewed_compute.py) 打包已审阅卡片，再将计算包目录及已确认的摘要传给 [compute.sub](compute.sub)。 [部署指南](../../docs/DEPLOYMENT.zh-CN.md)
