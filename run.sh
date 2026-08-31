#!/usr/bin/env bash
# Launch the autopush2whatsapp panel. Detects the real display for the
# headed WhatsApp Web Chrome window (QR scan needs it).
set -euo pipefail
cd "$(dirname "$0")"

# Wayland X11/Xwayland auth file rotates on every session restart — detect it
if [ -z "${DISPLAY:-}" ]; then
  export DISPLAY=:0
fi
if [ -z "${XAUTHORITY:-}" ]; then
  XAUTH="$(ls /run/user/$(id -u)/.mutter-Xwaylandauth.* 2>/dev/null | head -1 || true)"
  [ -n "$XAUTH" ] && export XAUTHORITY="$XAUTH"
fi

if [ ! -x venv/bin/python ]; then
  echo "No venv yet — run:  python3 -m venv venv && venv/bin/pip install -r requirements.txt"
  exit 1
fi

exec venv/bin/python app.py
