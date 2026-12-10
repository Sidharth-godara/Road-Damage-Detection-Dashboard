#!/usr/bin/env bash
# One-command start on Linux / macOS. Installs requirements with the venv's own python.
set -e
cd "$(dirname "$0")"
[ -x venv/bin/python ] || python3 -m venv venv
./venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt
./venv/bin/python app.py
