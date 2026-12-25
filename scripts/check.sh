#!/usr/bin/env bash
# All checks of this repository, offline once the tools are installed. Exit 0 only when all pass.
# Uses the Python environment that is active; without ruff and pytest there, it makes local-memory/.venv.
set -euo pipefail
cd "$(dirname "$0")/../local-memory"

if ! python3 -c 'import mcp, pytest, ruff' 2>/dev/null; then
  if [ ! -x .venv/bin/python ]; then python3 -m venv .venv; fi
  . .venv/bin/activate
  python -c 'import mcp, pytest, ruff' 2>/dev/null || python -m pip install -q -e ".[dev]"
fi

echo "== lint";              python3 -m ruff check . && python3 -m ruff format --check .
echo "== local-memory";      python3 -m pytest -q
echo "== examples"
cd ..
bash -n examples/curl.sh
python3 -m json.tool examples/mcp-config.json >/dev/null
python3 -m pytest -q -p no:cacheprovider tests
echo "checks: PASS"
