#!/usr/bin/env bash
# One-command start: installs deps (first run) and launches web panel + bots.
set -e
cd "$(dirname "$0")"
python3 -m pip install -q -r requirements.txt
exec python3 main.py
