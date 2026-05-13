#!/bin/bash
# Launches the HUD with the first interpreter that exists, in order:
#   $CLAUDE_COUNTER_PYTHON, the pinned pyenv 3.12.10, then `python3` on PATH.
cd "$(dirname "$0")"
for py in \
    "${CLAUDE_COUNTER_PYTHON:-}" \
    "$HOME/.pyenv/versions/3.12.10/bin/python3" \
    "$(command -v python3 || true)"; do
  if [ -n "$py" ] && [ -x "$py" ]; then
    exec "$py" counter.py
  fi
done
echo "run.sh: no python3 found (set CLAUDE_COUNTER_PYTHON or install python3)" >&2
exit 1
