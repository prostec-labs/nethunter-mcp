#!/bin/bash
# Install the server's Python deps into /opt/nethunter-mcp/.venv, inside the Kali chroot.
# Kali ships python3 without ensurepip, so the venv is created without pip and the system
# pip3 installs into it. Wheels for aarch64 glibc come prebuilt from PyPI: no compiler needed.
set -euo pipefail
APP=/opt/nethunter-mcp
[ -x $APP/.venv/bin/python ] || python3 -m venv --without-pip $APP/.venv
pip3 --python $APP/.venv/bin/python install -q --disable-pip-version-check --root-user-action=ignore -r $APP/server/requirements.txt
PYTHONPATH=$APP/server $APP/.venv/bin/python -c '
from importlib.metadata import version as v
import nethunter_mcp.app
print("mcp", v("mcp"), "pydantic-core", v("pydantic-core"), "uvicorn", v("uvicorn"))'
