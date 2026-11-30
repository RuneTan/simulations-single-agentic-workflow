#!/usr/bin/env bash
set -euo pipefail
project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
# Normalize Nikhef batch inputs to a fresh request or a resume of an existing review checkpoint.
case "$#:${1:-}:${2:-}" in
    2:--resume:*) args=(--resume "$2") ;;
    2:--no-card-review:*) args=(--request-file "$2" --no-card-review) ;;
    2:*:--no-card-review) args=(--request-file "$1" --no-card-review) ;;
    1:--*:*) echo "Missing input file" >&2; exit 2 ;;
    1:*:*) args=(--request-file "$1") ;;
    *) echo "Usage: scripts/run_batch.sh [--no-card-review] <request.txt> | --resume <task.json>" >&2; exit 2 ;;
esac
unset PYTHONHOME PYTHONPATH PYTHONSTARTUP VIRTUAL_ENV CONDA_PREFIX
export PATH="$project_root/.venv/bin:$project_root/.tools/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1
export XDG_CACHE_HOME="${XDG_CACHE_HOME:-${NSBI_CACHE_DIR:-${NSBI_RUN_ROOT:-$project_root}/.cache}}"
export LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
export NSBI_CORES="${NSBI_CORES:-2}"
cd "$project_root"
exec .venv/bin/python -I -B scripts/run_task.py "${args[@]}" --cores "$NSBI_CORES" --job-timeout "${NSBI_JOB_TIMEOUT:-10800}"
