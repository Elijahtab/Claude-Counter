#!/bin/bash
# Install/uninstall the auto-start LaunchAgent for Claude Counter.
# Usage:
#   ./install-launchagent.sh install [/path/to/python3]
#   ./install-launchagent.sh uninstall
#
# `install` rewrites the bundled plist with the absolute path of this
# checkout and the chosen Python interpreter, then loads it via launchctl.
set -euo pipefail

LABEL="com.user.claudecounter"
HERE="$(cd "$(dirname "$0")" && pwd)"
TEMPLATE="${HERE}/${LABEL}.plist"
DST="$HOME/Library/LaunchAgents/${LABEL}.plist"
DOMAIN="gui/$(id -u)"

cmd="${1:-install}"

case "$cmd" in
  install)
    PY="${2:-$(command -v python3 || true)}"
    if [ -z "$PY" ] || [ ! -x "$PY" ]; then
      echo "error: python3 not found; pass an explicit path as the 2nd arg" >&2
      exit 1
    fi
    mkdir -p "$HOME/Library/LaunchAgents"
    sed -e "s|__INSTALL_DIR__|${HERE}|g" \
        -e "s|__PYTHON_BIN__|${PY}|g" \
        "$TEMPLATE" > "$DST"
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    launchctl bootstrap "$DOMAIN" "$DST"
    launchctl enable   "$DOMAIN/$LABEL"
    echo "Installed and started: $DST"
    echo "  python: $PY"
    echo "  dir:    $HERE"
    ;;
  uninstall)
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$DST"
    echo "Removed: $DST"
    ;;
  *)
    echo "usage: $0 {install [python-path] | uninstall}" >&2
    exit 2
    ;;
esac
