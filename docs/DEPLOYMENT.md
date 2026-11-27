# Linux and Nikhef deployment

[中文](DEPLOYMENT.zh-CN.md) · [README](../README.md)

MadGraph generates LHE events from the user request and SMEFTsim UFO. Particle-level tasks pass the checked LHE to Pythia 8 and deliver verified LHE and HepMC2 samples with a deterministic cross-section and event-count readout by default (skipping LLM-written custom particle analysis). Set `NSBI_PARTICLE_ANALYSIS=1` or `runtime.particle_analysis=true` to opt into custom particle-level analysis and auxiliary plotting (enabled automatically for benchmark spectra). Users run any detector simulation manually outside the workflow.

## Install in the final location

Choose a Linux x86_64 filesystem location with sufficient space for generated processes and events. The full project path must contain no whitespace. Keep the checkout in that location after installation because virtual environments, native builds and saved tasks contain absolute paths. Clone again and reinstall when changing machines. Task histories belong to the installation that created them.

```bash
git clone https://github.com/RuneTan/simulations-single-agentic-workflow.git
cd simulations-single-agentic-workflow
./scripts/setup.sh
./.venv/bin/python -I -B scripts/check_deployment.py --require-pythia8
./run.sh test -q
```

`setup.sh` defaults to `--all`. It installs project-owned Python 3.12.12 and 3.10.12, locked Python dependencies, SMEFTsim models, MadGraph 2.9.27, and Pythia 8.317 with `MG5aMC_PY8_interface` 1.3 for particle-level HepMC2 output. Use `--no-pythia8` for parton-level deployments and omit `--require-pythia8` from the check. Use `--pythia8-only` to add the shower to an existing MadGraph deployment or `--python-only` to install just the Agent environment. The shower installer writes to the backend's `HEPTools/`. Downloads need outbound HTTPS. The model and backend installers also accept cached sources.

Load the site's GCC/gfortran/make toolchain before installation and execution. The shower installer also uses `wget`. Launchers preserve `PATH` and `LD_LIBRARY_PATH` for site modules while isolating Python imports. `check_deployment.py` checks dependencies, models and installed shower versions, then compiles and executes tiny Fortran and C++ programs. `MG5_PYTHON` optionally selects another Python 3.10 executable. The default is the project-managed interpreter.

Copy `.env.example` to `.env.local` in `NSBI_RUN_ROOT` or the release root and set mode `600`. Set `NSBI_MODEL_PROVIDER` to select a backend. Use `local` for a local model served by vLLM, Ollama or another OpenAI-compatible endpoint. Use `codex-cli`, `claude-cli` or `gemini-cli` with the corresponding signed-in subscription CLI. API providers are `deepseek` (default), `openai` and `anthropic`. Exported environment variables take priority over `.env.local`. Run `./run.sh probe-model` to verify connectivity.

## Nikhef execution

Use an interactive Stoomboot node for installation and small checks, and an allocated compute job for sustained generation. Nikhef documents HTCondor, shared storage, the `UseOS` and `JobCategory` settings, and temporary storage via `$TMPDIR`. [Cluster](https://kb.nikhef.nl/ct/Stoomboot_cluster.html) · [Batch jobs](https://kb.nikhef.nl/ct/Batch_jobs.html)

Use `scripts/export_release.py --output <dir> --version <ver> [--with-cache-bundle]` to build a clean source archive and `SHA256SUMS` (no `.git`, caches or secrets) for manual upload to `/data/atlas/users/$USER/agentic-workflow/releases/<ver>/workflow`. Point `NSBI_RUN_ROOT` to a separate persistent directory outside the release (for example `/data/atlas/users/$USER/agentic-workflow/runs/<run_id>`) so the release can remain read-only; keep high-I/O scratch in `$TMPDIR` and copy key small results back to `/project`. [Nikhef storage overview](https://kb.nikhef.nl/ct/Storage_overview.html)

```bash
mkdir -p "${NSBI_RUN_ROOT:-$PWD}/workspace/batch_logs"
condor_submit deploy/nikhef/job.sub \
  project_root="$PWD" run_root="${NSBI_RUN_ROOT:-$PWD}" \
  request_file="$PWD/examples/request.txt" cpus=2
condor_q
```

For offline compute nodes without model API access, pack a `/run`-approved task with `scripts/run_reviewed_compute.py pack --task-dir <task_dir> --output <bundle_dir>` (which prints `bundle_sha256`), then submit `deploy/nikhef/compute.sub` with `bundle_dir`, `output_dir`, and `bundle_sha256` to run MG5 and optional Pythia 8 inside `$TMPDIR` and atomically publish verified outputs and a receipt.

The examples default to 2 CPUs, 4 GB RAM, an EL9 container and the `short` queue; `cpus` is propagated automatically to HTCondor `request_cpus`, the batch wrapper, and MadGraph `nb_core`. The script allows a 3-hour generation job inside the 4-hour allocation; planning and analysis also consume time. Add group accounting only if required by your group.

For an initial worker-side check, use `condor_submit -interactive` with the same submit description and run `scripts/check_deployment.py` there. Compiler availability, storage permissions and model-provider access depend on the allocated site environment. Repository portability is tested locally; a Nikhef server run is a separate deployment check.

## Questions and resume

`./run.sh chat` handles questions interactively. A batch task that needs an answer exits with code 5 and stores the question. Answer through `/resume taskN` on an appropriate execution host, or add the topic/answer to `user_decisions` in the saved task JSON and resume with:

```bash
./.venv/bin/python -I -B scripts/run_task.py --resume workspace/tasks/taskN/taskN.json
```

The wrapper waits on existing jobs while it remains in the same allocation. If an allocation is terminated, resume lets the workflow inspect the saved job state and apply its normal repair policy. Exit codes are 0 completed, 1 failed, 2 invalid input, 3 waiting for a job (low-level task API), and 5 awaiting an answer.
