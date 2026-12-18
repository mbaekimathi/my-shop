#!/usr/bin/env bash
# Comms queue worker for MY-SHOP (Linux/cPanel counterpart of run_comms_queue.bat).
# Drains queued communication campaigns (SMS/WhatsApp) in small batches.
# Schedule via cron every minute; each pass is cheap when idle:
#   * * * * * bash /home/<user>/<app folder>/run_comms_queue.sh
set -u
cd "$(dirname "$0")"

find_python() {
  if [ -n "${VIRTUAL_ENV:-}" ] && [ -x "$VIRTUAL_ENV/bin/python" ]; then
    echo "$VIRTUAL_ENV/bin/python"
    return
  fi
  local d
  for d in .venv venv env; do
    if [ -x "$d/bin/python" ]; then
      echo "$PWD/$d/bin/python"
      return
    fi
  done
  # cPanel "Setup Python App": ~/virtualenv/<app folder relative to home>/<version>/
  local project home rel cand
  project="$(pwd -P)"
  home="$(cd "$HOME" 2>/dev/null && pwd -P || echo "$HOME")"
  rel="${project#"$home"/}"
  if [ "$rel" != "$project" ]; then
    cand="$(ls -d "$home/virtualenv/$rel"/*/bin/python 2>/dev/null | sort -V | tail -n 1 || true)"
    if [ -n "$cand" ]; then
      echo "$cand"
      return
    fi
  fi
  command -v python3 || command -v python
}

PY="$(find_python)"
mkdir -p logs
"$PY" manage.py process_comms_queue >> logs/comms-queue.log 2>&1
