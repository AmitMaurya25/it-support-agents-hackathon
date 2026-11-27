#!/usr/bin/env bash
# One command to run the whole system on macOS/Linux:  ./run.sh
set -e
cd "$(dirname "$0")"
if [ ! -x ".venv/bin/python" ]; then
  echo "Creating Python virtual environment..."
  python3 -m venv .venv || { echo "Python 3.10+ is required (python3 -m venv failed)"; exit 1; }
fi
exec .venv/bin/python launcher.py "$@"
