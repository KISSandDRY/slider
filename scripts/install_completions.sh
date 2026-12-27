#!/usr/bin/env bash
# Install Slider shell completions for bash, zsh, fish, or powershell.
# Usage: ./scripts/install_completions.sh [bash|zsh|fish|powershell]
set -euo pipefail

SHELL_ARG="${1:-}"

if command -v slider >/dev/null 2>&1; then
  if [[ -n "$SHELL_ARG" ]]; then
    exec slider completions install "$SHELL_ARG"
  else
    exec slider completions install
  fi
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="$(command -v python3 || command -v python)"
fi

if [[ -n "$SHELL_ARG" ]]; then
  exec "$PYTHON_BIN" "${REPO_ROOT}/main.py" completions install "$SHELL_ARG"
else
  exec "$PYTHON_BIN" "${REPO_ROOT}/main.py" completions install
fi
