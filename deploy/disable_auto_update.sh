#!/bin/bash
# Stop ALL automatic package upgrades, security updates included (unattended-upgrades at 03:00).
#   sudo ./deploy/disable_auto_update.sh             disable automatic upgrades
#   sudo ./deploy/disable_auto_update.sh --enable    undo: back to the nightly unattended upgrade
#        ./deploy/disable_auto_update.sh --status    show the current state (no root needed)
#
# Why: a nightly upgrade can change libraries under a running CasparCG / svcr2 / mediarouter
# (2026-12-03: needrestart bounced casparcg.service 3 times; 2026-12-05: NVIDIA userspace updated
# under a loaded 580.178 module -> NVENC dead until reboot). On this playout host updates are
# installed by hand, outside air time:  sudo apt update && sudo apt upgrade
# For a narrower block (kernel and drivers only, security updates still automatic) use
# deploy/hold_driver_kernel.sh instead; the two can be combined.
#
# What it changes:
# - /etc/apt/apt.conf.d/52sendust-no-auto-upgrade: APT::Periodic::Unattended-Upgrade "0" and
#   Download-Upgradeable-Packages "0". It sorts after 20auto-upgrades, so it overrides it.
#   Package lists are still refreshed (apt list --upgradable shows what is pending).
# - apt-daily-upgrade.timer disabled and stopped (the 03:00 run), so nothing upgrades even if
#   another file turns Unattended-Upgrade back on. apt-daily.timer (list refresh) stays.
# Nothing is uninstalled; --enable restores both.
set -euo pipefail

CONF=/etc/apt/apt.conf.d/52sendust-no-auto-upgrade
TIMER=apt-daily-upgrade.timer

status() {
  echo "== $CONF: $([ -f "$CONF" ] && echo present || echo missing)"
  echo "== APT::Periodic::Unattended-Upgrade = $(apt-config shell V APT::Periodic::Unattended-Upgrade | sed -E "s/^V='?([^']*)'?$/\1/")"
  echo "== $TIMER: $(systemctl is-enabled $TIMER 2>/dev/null || true) / $(systemctl is-active $TIMER 2>/dev/null || true)"
  echo "== pending upgrades: $(apt list --upgradable 2>/dev/null | grep -c / || true)"
}

case "${1:-}" in
  --status) status; exit 0 ;;
  --enable)
    [ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
    rm -f "$CONF"
    systemctl enable --now $TIMER
    echo "automatic upgrades enabled again"
    status; exit 0 ;;
  ""|--disable) ;;
  *) sed -n '2,5p' "$0"; exit 1 ;;
esac

[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
{
  echo "// written by $(realpath "$0") — no automatic upgrades on this playout host."
  echo "// undo with: sudo $(realpath "$0") --enable"
  echo "APT::Periodic::Unattended-Upgrade \"0\";"
  echo "APT::Periodic::Download-Upgradeable-Packages \"0\";"
} > "$CONF"
systemctl disable --now $TIMER
echo "automatic upgrades disabled. Update by hand outside air time: sudo apt update && sudo apt upgrade"
status
