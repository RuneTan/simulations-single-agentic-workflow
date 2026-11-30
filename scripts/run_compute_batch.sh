#!/usr/bin/env bash
set -euo pipefail
# The offline compute entry point takes the reviewed bundle digest from the submission arguments or environment.
digest="${3:-${NSBI_BUNDLE_SHA256:-}}"
if [[ $# -lt 2 || $# -gt 3 || ! "$digest" =~ ^[[:xdigit:]]{64}$ ]]; then
    echo "Usage: $0 <bundle_dir> <output_dir> <bundle_sha256> (or set NSBI_BUNDLE_SHA256)" >&2
    exit 2
fi
project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
unset PYTHONHOME PYTHONPATH PYTHONSTARTUP VIRTUAL_ENV CONDA_PREFIX
export PATH="$project_root/.venv/bin:$project_root/.tools/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
cache="${XDG_CACHE_HOME:-${NSBI_CACHE_DIR:-}}"
if [[ -z "$cache" && -n "${NSBI_RUN_ROOT:-}" && ! "$NSBI_RUN_ROOT" -ef "$project_root" ]]; then
    cache="$NSBI_RUN_ROOT/.cache"
fi
export XDG_CACHE_HOME="${cache:-${TMPDIR:-/tmp}/.cache}"
export LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
exec "$project_root/.venv/bin/python" -I -B "$project_root/scripts/run_reviewed_compute.py" run \
    --bundle "$1" --output "$2" --cores "${NSBI_CORES:-2}" --expected-bundle-sha256 "$digest"
