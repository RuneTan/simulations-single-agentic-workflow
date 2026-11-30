#!/usr/bin/env bash
set -euo pipefail
project_root="$(CDPATH='' cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
if [[ "$project_root" == *[[:space:]]* ]]; then
    echo "The project path must not contain whitespace: $project_root" >&2
    exit 2
fi
cd "$project_root"
usage() {
    echo "Usage: scripts/setup.sh [--all [--no-pythia8] | --no-pythia8 | --python-only | --pythia8-only]" >&2
    exit 2
}
mode="${1:---all}"
install_pythia8=true
case "$mode" in
    --all)
        if [[ "${2:-}" == --no-pythia8 && $# == 2 ]]; then
            install_pythia8=false
        elif (( $# > 1 )); then
            usage
        fi
        ;;
    --no-pythia8)
        (( $# == 1 )) || usage
        mode=--all
        install_pythia8=false
        ;;
    --python-only|--pythia8-only) (( $# == 1 )) || usage ;;
    *) usage ;;
esac
if [[ "$(uname -sm)" != "Linux x86_64" ]]; then
    echo "This installer targets Linux x86_64." >&2
    exit 2
fi

unset PYTHONHOME PYTHONPATH VIRTUAL_ENV CONDA_PREFIX
export UV_NO_CONFIG=1
export XDG_CACHE_HOME="$project_root/.cache"
export UV_PROJECT_ENVIRONMENT="$project_root/.venv"
export UV_CACHE_DIR="$project_root/.cache/uv"
export UV_PYTHON_INSTALL_DIR="$project_root/.tools/python"
export UV_PYTHON_BIN_DIR="$project_root/.tools/bin"
export UV_LINK_MODE=copy

pythia8_ready() {
    local version
    [[ -x "$hep_tools/bin/pythia8-config" &&
       -f "$hep_tools/MG5aMC_PY8_interface/MG5aMC_PY8_interface" &&
       -x "$hep_tools/MG5aMC_PY8_interface/MG5aMC_PY8_interface" &&
       -f "$hep_tools/MG5aMC_PY8_interface/VERSION" ]] &&
        version="$("$hep_tools/bin/pythia8-config" --version)" &&
        [[ "$version" == 8.317 && "$(<"$hep_tools/MG5aMC_PY8_interface/VERSION")" == 1.3 ]]
}

setup_pythia8() (
    mg5_root="$project_root/backends/madgraph/2.9.27/source"
    hep_tools="$mg5_root/HEPTools"
    if [[ ! -x "$mg5_root/bin/mg5_aMC" ]]; then
        echo "MadGraph 2.9.27 is missing. Run scripts/setup.sh --all first." >&2
        exit 2
    fi
    source "$project_root/scripts/backend_env.sh"
    if pythia8_ready; then
        return
    fi

    # Call the upstream installer with the same Python as mg5.sh. This keeps
    # MadGraph's generated configuration and its pinned source out of the install.
    installer_dir="$(mktemp -d "$project_root/.cache/pythia8-installer.XXXXXXXX")"
    trap 'rm -rf -- "$installer_dir"' EXIT
    downloads=https://madgraph.mi.infn.it/Downloads
    cache="$project_root/.cache/backend_downloads"
    mkdir -p "$cache"
    # Apply the same SHA-256 pin to cached archives and downloads before the installer consumes them.
    verify_archive() {
        local url="$1" digest="$2" name="${1##*/}" file="$cache/${1##*/}"
        if [[ ! -f "$file" ]]; then
            file="$installer_dir/$name"
            if ! curl --fail --location --retry 2 "$url" --output "$file"; then
                [[ -n "${3:-}" ]] || return 1
                curl --fail --location --retry 2 "$3" --output "$file"
            fi
        fi
        printf '%s  %s\n' "$digest" "$file" | sha256sum --check --strict -
        if [[ "$file" != "$cache/$name" ]]; then
            mv -- "$file" "$cache/$name"
        fi
    }
    verify_archive "$downloads/HEPToolsInstaller/HEPToolsInstaller_V168.tar.gz" f4759cf3deeeb8eb5a95ac6150eb4dd2b8510c106e7ad548844fa0210025365f
    verify_archive https://pythia.org/releases/pythia83/pythia8317.tgz 1ae551d14dac495ddfe6b344792035ebe410fe6c6004d44a335e0ece0e745adf
    verify_archive "$downloads/hepmc2.06.09.tgz" e0f8fddd38472c5615210894444686ac5d72df3be682f7d151b562b236d9b422
    verify_archive "$downloads/zlib-1.3.2.tar.gz" bb329a0a2cd0274d05519d61c667c062e06990d72e125ee2dfa8de64f0119d16 https://www.zlib.net/zlib-1.3.2.tar.gz
    verify_archive "$downloads/MG5aMC_PY8_interface/MG5aMC_PY8_interface_V1.3.tar.gz" 1a7a62e96207701f9a8a44fec01426b7f474b580ba2c4fbb82ecd0d83fcea332
    tar -xzf "$cache/HEPToolsInstaller_V168.tar.gz" -C "$installer_dir" --strip-components=1
    installer="$installer_dir/HEPToolInstaller.py"
    options=("--prefix=$hep_tools" "--mg5_path=$mg5_root" --force
             "--pythia8_tarball=$cache/pythia8317.tgz" "--hepmc_tarball=$cache/hepmc2.06.09.tgz"
             "--zlib_tarball=$cache/zlib-1.3.2.tar.gz"
             "--mg5amc_py8_interface_tarball=$cache/MG5aMC_PY8_interface_V1.3.tar.gz")
    "$mg5_python" -I -B "$installer" pythia8 "${options[@]}" --with_lhapdf6=OFF
    "$mg5_python" -I -B "$installer" mg5amc_py8_interface "${options[@]}" \
        "--with_pythia8=$hep_tools/pythia8"
    if ! pythia8_ready; then
        echo "Expected Pythia 8.317 and an executable MG5aMC_PY8_interface 1.3 under $hep_tools." >&2
        exit 1
    fi
)

if [[ "$mode" == --pythia8-only ]]; then
    mkdir -p .cache
    setup_pythia8
    exit
fi

uv_version=0.9.28
archive="$project_root/.cache/downloads/uv.tar.gz"
archive_sha256=66ad1822dd9cf96694b95c24f25bc05cff417a65351464da01682a91796d1f2b
mkdir -p .tools/bin .cache/downloads

if [[ ! -x .tools/bin/uv ]]; then
    if [[ ! -f "$archive" ]]; then
        curl --fail --location --retry 2 \
            "https://github.com/astral-sh/uv/releases/download/$uv_version/uv-x86_64-unknown-linux-gnu.tar.gz" \
            --output "$archive"
    fi
    printf '%s  %s\n' "$archive_sha256" "$archive" | sha256sum --check -
    tar -xzf "$archive" --strip-components=1 -C .tools/bin uv-x86_64-unknown-linux-gnu/uv
fi
export PATH="$project_root/.tools/bin:$PATH"
.tools/bin/uv --version
.tools/bin/uv python install "$(cat .python-version)"
.tools/bin/uv sync --frozen --managed-python --python "$(cat .python-version)"
# After syncing the agent environment, provision the separate MG5 interpreter and pinned sources.
# Build the optional shower tools before probing the completed deployment.
if [[ "$mode" == --all ]]; then
    .tools/bin/uv python install 3.10.12
    mg5_python="$(.tools/bin/uv python find --no-project --managed-python 3.10.12)"
    if [[ ! -x .tools/mg5-venv/bin/python ]]; then
        .tools/bin/uv venv --no-project .tools/mg5-venv --python "$mg5_python"
    fi
    .tools/bin/uv pip sync --python .tools/mg5-venv/bin/python --require-hashes scripts/backend-requirements.txt
    .venv/bin/python -I -B scripts/setup/install_official_models.py
    .venv/bin/python -I -B scripts/setup/install_reference_model.py
    .venv/bin/python -I -B scripts/setup/install_backend.py
    check_args=()
    if "$install_pythia8"; then
        setup_pythia8
        check_args+=(--require-pythia8)
    fi
    .venv/bin/python -I -B scripts/check_deployment.py "${check_args[@]}"
fi
