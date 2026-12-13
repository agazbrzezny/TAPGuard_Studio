#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
TAPGUARD_UI_INTERPRETER="TAPGuard_Demo/.venv-ui/bin/python"

if [[ ! -x "$TAPGUARD_UI_INTERPRETER" ]]; then
  printf '%s\n' 'The Studio environment is not installed.' \
    'From the release directory, run: bash START_TAPGUARD_MAC.command' >&2
  exit 1
fi
if ! "$TAPGUARD_UI_INTERPRETER" -c 'import sys; raise SystemExit(sys.version_info[:2] != (3, 12))'; then
  printf '%s\n' 'The local Studio environment must use Python 3.12.x. See README.md.' >&2
  exit 1
fi
if ! "$TAPGUARD_UI_INTERPRETER" - <<'PY'
from importlib.metadata import PackageNotFoundError, version
try:
    correct = version("streamlit") == "1.67.0" and version("graphviz") == "0.21"
except PackageNotFoundError:
    correct = False
raise SystemExit(not correct)
PY
then
  printf '%s\n' 'Studio dependencies are missing or have different versions.' \
    'Run: bash START_TAPGUARD_MAC.command' >&2
  exit 1
fi

printf '%s\n' "Opening TAPGuard Studio 4.3 at http://127.0.0.1:${TAPGUARD_PORT:-8501}" \
  'The verifier runs locally; no LLM service or API key is required.' \
  'To stop the server, return to this terminal and press Ctrl+C.'
exec "$TAPGUARD_UI_INTERPRETER" -m streamlit run TAPGuard_Demo/app.py \
  --server.address 127.0.0.1 --server.port "${TAPGUARD_PORT:-8501}" \
  --server.headless false --browser.gatherUsageStats false
