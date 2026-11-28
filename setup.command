#!/bin/bash
# Double-click this file in Finder (or run ./setup.command in Terminal).
# It finds a new enough Python, then hands over to the guided setup.
cd "$(dirname "$0")" || exit 1

say() { printf '%s\n' "$*"; }
pause() { if [ -t 0 ]; then printf '\nPress Return to close. '; read -r _; fi; }

find_python() {
  for c in python3.13 python3.12 python3.11 python3.10 python3 \
           /opt/homebrew/bin/python3 /usr/local/bin/python3 \
           /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
    p=$(command -v "$c" 2>/dev/null) || continue
    if "$p" -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3,10) else 1)' 2>/dev/null; then
      echo "$p"; return 0
    fi
  done
  return 1
}

PY=$(find_python)
if [ -z "$PY" ]; then
  say ""
  say "This needs Python 3.10 or newer, and this Mac doesn't have one yet."
  say "(The python3 that comes with macOS is too old.)"
  say ""
  if command -v brew >/dev/null 2>&1; then
    printf 'Homebrew is installed. Install Python 3.12 with it now? [Y/n] '
    read -r a
    case "$a" in n*|N*) ;; *)
      for try in 1 2 3; do
        brew install python@3.12 && break
        say "That didn't finish (attempt $try of 3). Trying again in 5 seconds..."
        sleep 5
      done
      PY=$(find_python) ;;
    esac
  fi
  if [ -z "$PY" ]; then
    say "Install Python from https://www.python.org/downloads/ (the big yellow button),"
    say "then double-click setup.command again. Nothing has been changed yet."
    command -v open >/dev/null 2>&1 && open "https://www.python.org/downloads/"
    pause; exit 1
  fi
fi

"$PY" scripts/wizard.py "$@"
code=$?
pause
exit $code
