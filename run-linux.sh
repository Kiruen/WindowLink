#!/bin/sh
set -eu
cd "$(dirname "$0")"
entry=linux_panel.py
if [ "${1:-}" != --check ] && { [ -x target/console/release/windowlink ] || [ -x target/console/debug/windowlink ]; }; then
    entry=console_bridge.py
fi
if [ -d deps ]; then
    export PYTHONPATH="$PWD/deps"
    exec /usr/bin/python3 "$entry" "$@"
fi
if [ ! -x .venv/bin/python ]; then
    python3 -m venv --system-site-packages .venv
fi
if [ ! -f .venv/installed ] || [ requirements-linux.txt -nt .venv/installed ]; then
    .venv/bin/python -m pip install -r requirements-linux.txt
    touch .venv/installed
fi
exec .venv/bin/python "$entry" "$@"
