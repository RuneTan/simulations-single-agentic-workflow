# Nikhef HTCondor submission

[中文](README.zh-CN.md) · [Repository README](../../README.md)

Both submit files use the shared filesystem on Stoomboot and write logs under `workspace/batch_logs/` in the run root.

## File guide

| File | Purpose |
|---|---|
| [`job.sub`](job.sub) · [`run_batch.sh`](../../scripts/run_batch.sh) | Start a task from `request_file`. Pass `batch_mode=--resume` with an existing task JSON to resume after recording approval. |
| [`compute.sub`](compute.sub) · [`run_compute_batch.sh`](../../scripts/run_compute_batch.sh) | Run approved offline compute with `bundle_dir`, `output_dir` and the approved `bundle_sha256`. |
| `project_root`, `run_root` | Shared checkout and persistent run directories. The run root defaults to `project_root`. |
| `cpus`, `memory`, `disk`, `job_category` | Defaults are 2 CPUs, 4 GB memory, 8 GB disk and category `short`. `cpus` also sets `NSBI_CORES`. |

## Entry points

After setup, submit from the repository root.

```bash
mkdir -p "${NSBI_RUN_ROOT:-$PWD}/workspace/batch_logs"
condor_submit deploy/nikhef/job.sub project_root="$PWD" \
  run_root="${NSBI_RUN_ROOT:-$PWD}" request_file="$PWD/examples/request.txt"
```

For offline execution, pack reviewed cards with [run_reviewed_compute.py](../../scripts/run_reviewed_compute.py) and pass the resulting bundle directory and approved digest to [compute.sub](compute.sub). [Deployment guide](../../docs/DEPLOYMENT.md)
