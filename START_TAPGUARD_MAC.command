#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

printf '\nTAPGuard Studio 4.3 - local macOS/Linux launcher\n\n'

TAPGUARD_UI_VENV="TAPGuard_Demo/.venv-ui"
TAPGUARD_UI_INTERPRETER="$TAPGUARD_UI_VENV/bin/python"

if [[ ! -x "$TAPGUARD_UI_INTERPRETER" ]]; then
  TAPGUARD_BOOTSTRAP_PYTHON="${TAPGUARD_UI_PYTHON:-}"
  if [[ -n "$TAPGUARD_BOOTSTRAP_PYTHON" ]]; then
    TAPGUARD_BOOTSTRAP_PYTHON="$(command -v "$TAPGUARD_BOOTSTRAP_PYTHON" || true)"
  elif command -v python3.12 >/dev/null 2>&1; then
    TAPGUARD_BOOTSTRAP_PYTHON="$(command -v python3.12)"
  elif [[ -x /opt/homebrew/bin/python3.12 ]]; then
    TAPGUARD_BOOTSTRAP_PYTHON=/opt/homebrew/bin/python3.12
  elif [[ -x /usr/local/bin/python3.12 ]]; then
    TAPGUARD_BOOTSTRAP_PYTHON=/usr/local/bin/python3.12
  elif command -v uv >/dev/null 2>&1; then
    TAPGUARD_BOOTSTRAP_PYTHON="$(uv python find 3.12 2>/dev/null || true)"
  elif [[ -x /opt/homebrew/bin/uv ]]; then
    TAPGUARD_BOOTSTRAP_PYTHON="$(/opt/homebrew/bin/uv python find 3.12 2>/dev/null || true)"
  fi
  if [[ -z "$TAPGUARD_BOOTSTRAP_PYTHON" || ! -x "$TAPGUARD_BOOTSTRAP_PYTHON" ]]; then
    printf '%s\n' 'Python 3.12 was not found.' \
      'Install Python 3.12, then run this launcher again.' \
      'If uv is installed, use: uv python install 3.12' \
      'To select an existing interpreter: TAPGUARD_UI_PYTHON=/path/to/python3.12 bash START_TAPGUARD_MAC.command' >&2
    exit 1
  fi
  if ! "$TAPGUARD_BOOTSTRAP_PYTHON" -c 'import sys; raise SystemExit(sys.version_info[:2] != (3, 12))'; then
    printf '%s\n' 'This release requires Python 3.12.x; the selected interpreter has a different version.' >&2
    exit 1
  fi
  printf '%s\n' 'Creating the separate Studio environment...'
  "$TAPGUARD_BOOTSTRAP_PYTHON" -m venv "$TAPGUARD_UI_VENV"
fi

if ! "$TAPGUARD_UI_INTERPRETER" -c 'import sys; raise SystemExit(sys.version_info[:2] != (3, 12))'; then
  printf '%s\n' 'The existing TAPGuard_Demo/.venv-ui environment is not Python 3.12.x.' \
    'Move that environment aside and create a new Python 3.12 environment using README.md.' >&2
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
  printf '%s\n' 'Installing the pinned Studio dependencies. Internet access is needed for installation only.'
  "$TAPGUARD_UI_INTERPRETER" -m pip install -r TAPGuard_Demo/requirements-ui.txt
fi

exec bash TAPGuard_Demo/run_mac.sh
