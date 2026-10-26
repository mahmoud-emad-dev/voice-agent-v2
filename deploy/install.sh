#!/usr/bin/env bash
# Install one release: an export of one commit (git archive), unpacked in its own folder.
#   deploy/install.sh <release-dir>
# Builds <release-dir>/.venv from uv.lock exactly (no dev tools), with uv-managed Python.
# Python and uv's cache live under VAGENT_HOME, never in a user's home: the service user
# cannot read home folders, and the release must run as that user.
set -euo pipefail
release="$(cd "${1:?usage: install.sh <release-dir>}" && pwd)"
home="${VAGENT_HOME:-/opt/vagent}"

export UV_PYTHON_INSTALL_DIR="$home/python"
export UV_CACHE_DIR="$home/uv-cache"
export UV_PYTHON_PREFERENCE=only-managed
export UV_PROJECT_ENVIRONMENT="$release/.venv"

cd "$release"
[[ -f uv.lock && -f .python-version ]] || { echo "install.sh: $release is not a release" >&2; exit 1; }
# --frozen: the lock as committed, never re-resolved. --no-editable: the release is a
# plain install, so it does not depend on its own source tree staying unchanged.
uv sync --frozen --no-dev --no-editable --compile-bytecode
"$release/.venv/bin/python" -c 'import vagent; print("installed vagent", vagent.__version__)'
