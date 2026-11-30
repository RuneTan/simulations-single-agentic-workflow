# Scripts

[中文](README.zh-CN.md) · [Repository README](../README.md)

Run commands from the repository root. The public launchers live at the top level of this directory.

## File guide

| Location | Use |
|---|---|
| Top level | `setup.sh` installs the environment. `run_task.py` and `run_batch.sh` run tasks. `run_reviewed_compute.py` and `run_compute_batch.sh` handle reviewed compute bundles. The MG5 wrappers select the pinned backend environment. `check_deployment.py` checks a host installation and `export_release.py` builds a release archive. |
| [setup/](setup) | Install the pinned backend and UFO sources, rebuild the model catalog or MG5 manual, and export model inventories. The JSON manifests here carry the source pins used by installation and release packaging. |
| [verify/](verify) | Check LHE analyses and MG5 banners independently, exercise the UFO runtime, and prepare runnable checkout examples. |

## Entry points

Expand the example artifact paths for this checkout.

```bash
.venv/bin/python -I -B scripts/verify/prepare_examples.py
```

[Checker examples](../docs/ToolList.md) · [Nikhef deployment](../docs/DEPLOYMENT.md)
