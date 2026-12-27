#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ -d deps ]; then
    export PYTHONPATH="$PWD/deps"
    exec /usr/bin/python3 linux_panel.py "$@"
fi
if [ ! -x .venv/bin/python ]; then
    python3 -m venv --system-site-packages .venv
fi
if [ ! -f .venv/installed ]; then
    .venv/bin/python -m pip install -r requirements-linux.txt
    touch .venv/installed
fi
exec .venv/bin/python linux_panel.py "$@"
