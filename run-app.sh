#!/usr/bin/env bash
# Start the Maplecrest review app on Linux or macOS and open it in the browser. The first time, it installs
# the app (install.py). Opening it runs nothing else. Stop it with Ctrl+C, or by closing its window.
# Windows: run-app.bat. macOS double-click: run-app.command. Any system: .venv's python -m maplecrest app
DIR="$(cd "$(dirname "$0")" && pwd)"
# Double-clicked on a Linux desktop: open in a terminal window of its own, if one is available.
if [ ! -t 1 ] && [ "$(uname)" = "Linux" ]; then
  for t in ptyxis gnome-terminal konsole x-terminal-emulator; do
    if command -v "$t" >/dev/null; then
      case "$t" in
        ptyxis) exec ptyxis --new-window -d "$DIR" -- bash -c "'$DIR/run-app.sh'; echo; read -p 'Stopped. Press Enter to close.'" ;;
        *)      exec "$t" -e bash -c "'$DIR/run-app.sh'; echo; read -p 'Stopped. Press Enter to close.'" ;;
      esac
    fi
  done
fi
cd "$DIR" || exit 1
[ -x .venv/bin/python ] || python3 install.py || exit 1
exec .venv/bin/python -m maplecrest app
