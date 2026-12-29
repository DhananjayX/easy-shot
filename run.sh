#!/usr/bin/env bash
# Creates the virtualenv on first run, then starts easy-shot.
set -e
cd "$(dirname "$(readlink -f "$0")")"
if [ ! -f .venv/.ready ]; then
    # Uses the system pip, so the python3-venv package is not needed.
    python3 -m venv --clear --without-pip .venv
    python3 -m pip install --no-user --target "$(.venv/bin/python -c 'import sysconfig; print(sysconfig.get_path("purelib"))')" -r requirements.txt
    touch .venv/.ready
fi
exec .venv/bin/python easyshot.py "$@"
