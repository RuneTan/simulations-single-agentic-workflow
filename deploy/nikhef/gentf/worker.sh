#!/usr/bin/env bash
set -eo pipefail
payload="$(cd -- "$(dirname -- "$0")" && pwd)"
result="$PWD/result-${1:?missing cluster id}-${2:?missing process id}"
mkdir -- "$result"
cp -- "$payload/manifest.json" "$result/"
work="$(mktemp -d "${TMPDIR:-${_CONDOR_SCRATCH_DIR:-$PWD}}/nsbi-gentf.XXXXXXXX")"
cd "$work"
finish() {
    code=$?
    for file in jobReport.json log.generate; do
        if [[ -f "$file" ]]; then cp -- "$file" "$result/" || code=1; fi
    done
    printf '%s\n' "$code" > "$result/exit-code.txt"
    exit "$code"
}
trap finish EXIT
release="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["release"])' "$payload/manifest.json")"
export ATLAS_LOCAL_ROOT_BASE=/cvmfs/atlas.cern.ch/repo/ATLASLocalRootBase
source "$ATLAS_LOCAL_ROOT_BASE/user/atlasLocalSetup.sh" --quiet || exit 1
source "${AtlasSetup:?ATLAS setup missing}/scripts/asetup.sh" "$release" || exit 1
command -v Gen_tf.py >/dev/null
python3 "$payload/run_transform.py" "$payload" "$result"
