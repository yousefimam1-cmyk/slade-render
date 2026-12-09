#!/usr/bin/env bash
# G30 avatar runtime on a GitHub runner:  avatar_setup.sh <python3.13 path>   -> prints SLADE_PY=<venv python> (append to $GITHUB_ENV)
# bpy 5.3 (Blender as a Python module, EEVEE on Mesa llvmpipe, no GPU) in a venv under ~/.cache/slade-bpy (actions/cache keeps it).
set -euo pipefail
PY="$1"; V="$HOME/.cache/slade-bpy/venv"
sudo apt-get -qq update >/dev/null 2>&1 || true
sudo apt-get -qq install -y --no-install-recommends libegl1 libgl1 libgl1-mesa-dri libglx-mesa0 libxi6 libxxf86vm1 libxfixes3 \
  libxrender1 libxkbcommon0 libsm6 libice6 libx11-6 libxext6 >/dev/null 2>&1 || echo "apt: some GL libs missing"
if [ ! -x "$V/bin/python" ] || ! "$V/bin/python" -c "import bpy" >/dev/null 2>&1; then
  rm -rf "$V"; "$PY" -m venv "$V"
  "$V/bin/pip" install -q --upgrade pip
  "$V/bin/pip" install -q "bpy==5.3.1" "numpy<3" scipy
fi
"$V/bin/python" -c "import bpy, sys; print('bpy', bpy.app.version_string, 'py', sys.version.split()[0])" >&2
echo "SLADE_PY=$V/bin/python"
