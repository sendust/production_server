#!/bin/bash
# Install the sendust playlist backend as a systemd system service (starts at boot).
#   sudo ./deploy/install_backend_service.sh [user]          install, enable and start
#   sudo ./deploy/install_backend_service.sh --uninstall     stop, disable and remove (back to ./run.sh)
# default user: the one who ran sudo. The project folder is the parent of this script.
#
# - /etc/systemd/system/sendust-player.service
#     runs <project>/.venv/bin/python -m backend.main as <user>, extra group dialout (serial remote),
#     output appended to <project>/logs/backend.log (log viewer, ./run.sh log)
#     Restart=always: a crash, or the settings page [백엔드 재시작] (the backend exits and systemd
#     starts it again), brings it back after 2 s. `systemctl stop` stops it for good.
# - /etc/sudoers.d/sendust-player
#     <user> may run exactly: systemctl start|stop|restart sendust-player.service (no password),
#     so ./run.sh start|stop|restart keeps working and goes through the service.
# A backend started by hand (./run.sh, logs/backend.pid) is stopped first: it holds the HTTP port.
# Playout is not touched: CasparCG keeps running while the backend restarts.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
UNIT=sendust-player.service
RULE=/etc/sudoers.d/sendust-player
SYSTEMCTL="$(command -v systemctl)"

if [ "${1:-}" = "--uninstall" ]; then
  systemctl disable --now $UNIT 2>/dev/null || true
  rm -f /etc/systemd/system/$UNIT "$RULE"
  systemctl daemon-reload
  echo "removed $UNIT and $RULE. Start the backend by hand again: ./run.sh start"
  exit 0
fi

USER_NAME="${1:-${SUDO_USER:-}}"
[ -n "$USER_NAME" ] && [ "$USER_NAME" != root ] || { echo "usage: sudo $0 <user>"; exit 1; }
id "$USER_NAME" >/dev/null 2>&1 || { echo "no such user: $USER_NAME"; exit 1; }
[ -x "$ROOT/.venv/bin/python" ] || { echo "$ROOT/.venv/bin/python not found (create the venv first)"; exit 1; }
[ -f "$ROOT/backend/main.py" ] || { echo "$ROOT/backend/main.py not found"; exit 1; }
getent group dialout >/dev/null && GROUPS_LINE="SupplementaryGroups=dialout" || GROUPS_LINE=""

cat > /etc/systemd/system/$UNIT <<UNITEOF
[Unit]
Description=sendust playlist backend (CasparCG playout web UI)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$USER_NAME
$GROUPS_LINE
WorkingDirectory=$ROOT
ExecStart=$ROOT/.venv/bin/python -m backend.main
# tells the backend it runs under systemd: [백엔드 재시작] then just exits and systemd restarts it
Environment=SENDUST_SYSTEMD=1
Environment=PYTHONUNBUFFERED=1
StandardOutput=append:$ROOT/logs/backend.log
StandardError=inherit
Restart=always
RestartSec=2
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
UNITEOF

TMP="$(mktemp)"
{
  echo "# sendust playlist: ./run.sh and the settings page control the backend service"
  for a in start stop restart; do
    echo "$USER_NAME ALL=(root) NOPASSWD: $SYSTEMCTL $a $UNIT"
  done
} > "$TMP"
visudo -cf "$TMP" >/dev/null || { echo "sudoers check failed"; rm -f "$TMP"; exit 1; }
install -m 0440 -o root -g root "$TMP" "$RULE"
rm -f "$TMP"

install -d -o "$USER_NAME" -g "$USER_NAME" "$ROOT/logs"
touch "$ROOT/logs/backend.log" && chown "$USER_NAME": "$ROOT/logs/backend.log"

# stop a backend started by ./run.sh (not under the service)
PIDF="$ROOT/logs/backend.pid"
if [ -f "$PIDF" ]; then
  PID="$(cat "$PIDF")"
  if kill -0 "$PID" 2>/dev/null && grep -q "backend.main" "/proc/$PID/cmdline" 2>/dev/null; then
    echo "stopping the backend started by hand (pid $PID)"
    kill "$PID"
    for _ in $(seq 50); do kill -0 "$PID" 2>/dev/null || break; sleep 0.1; done
    kill -9 "$PID" 2>/dev/null || true
  fi
  rm -f "$PIDF"
fi

systemctl daemon-reload
systemctl enable $UNIT >/dev/null
systemctl restart $UNIT
sleep 2
echo "installed /etc/systemd/system/$UNIT and $RULE (enabled: starts at boot)"
systemctl --no-pager --lines=0 status $UNIT || true
echo
echo "  ./run.sh start|stop|restart   now control the service    ./run.sh log   follow the log"
echo "  sudo $0 --uninstall           back to starting it by hand"
