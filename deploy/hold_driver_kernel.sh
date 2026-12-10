#!/bin/bash
# Keep the kernel and the GPU / DeckLink drivers at their current version (no automatic updates).
#   sudo ./deploy/hold_driver_kernel.sh             hold everything listed below + unattended-upgrades blacklist
#   sudo ./deploy/hold_driver_kernel.sh --unhold    release the holds and remove the blacklist (to update on purpose)
#        ./deploy/hold_driver_kernel.sh --status    show what is held / what would be held (no root needed)
#
# Why: the 03:00 unattended upgrade moved the NVIDIA userspace 580.178 -> 580.196 while the loaded
# kernel module stayed 580.178 -> "Driver/library version mismatch", every new NVENC session failed
# (SDI preview gone) until a reboot. A new kernel or DeckLink driver also rebuilds DKMS modules
# and only takes effect after a reboot, which must happen outside air time.
#
# Two layers:
# 1. apt-mark hold on the installed packages: apt upgrade / full-upgrade and unattended-upgrades
#    skip them. Holding the metapackages (linux-generic, linux-image-generic, ...) also stops new
#    kernel versions (linux-image-7.0.0-NN-generic) from being pulled in.
# 2. /etc/apt/apt.conf.d/51sendust-hold: Unattended-Upgrade::Package-Blacklist with the same
#    patterns, so a package installed later (not held yet) is still not upgraded at night.
# Other security updates keep running (see needrestart config for casparcg / svcr2 / mediarouter).
#
# Updating on purpose (outside air time):
#   sudo ./deploy/hold_driver_kernel.sh --unhold && sudo apt update && sudo apt full-upgrade
#   sudo reboot      # kernel module and userspace driver must match
#   sudo ./deploy/hold_driver_kernel.sh            # hold the new versions
set -euo pipefail

CONF=/etc/apt/apt.conf.d/51sendust-hold

# extended regexes on the package name (without :arch)
PATTERNS=(
  # kernel
  '^linux-(image|headers|modules|modules-extra|main-modules-[a-z0-9]+|signed-image|tools)-[0-9]'
  '^linux-(image|headers|modules|signed-image|tools)-(generic|lowlatency|virtual)(-hwe-.*)?$'
  '^linux-(generic|lowlatency|virtual|headers)(-hwe-.*)?$'
  '^linux-(headers|tools)-[0-9.]+-[0-9]+$'
  '^linux-firmware'
  # NVIDIA driver (kernel module, userspace, firmware, DKMS)
  '^nvidia-(dkms|headless|kernel-common|kernel-source|compute-utils|utils|firmware|driver|fabricmanager|modprobe|settings|prime)'
  '^libnvidia-'
  '^xserver-xorg-video-nvidia'
  '^cuda-drivers'
  '^dkms$'
  # Blackmagic DeckLink driver
  '^desktopvideo'
)
REGEX="$(IFS='|'; echo "${PATTERNS[*]}")"

installed() {
  dpkg-query -W -f='${db:Status-Abbrev} ${binary:Package}\n' 2>/dev/null \
    | awk '$1 ~ /^[hi]i/ {print $2}' \
    | while read -r p; do if [[ "${p%%:*}" =~ $REGEX ]]; then echo "$p"; fi; done
}

case "${1:-}" in
  --status)
    held="$(apt-mark showhold)"
    echo "== packages covered by this script (H = held now, . = not held)"
    installed | while read -r p; do
      if grep -qx -e "$p" -e "${p%%:*}" <<<"$held"; then echo "H $p"; else echo ". $p"; fi
    done
    echo "== $CONF: $([ -f "$CONF" ] && echo present || echo missing)"
    echo "== running kernel $(uname -r); NVIDIA module $(cat /sys/module/nvidia/version 2>/dev/null || echo -)"
    exit 0 ;;
  --unhold)
    [ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
    mapfile -t pk < <(installed)
    [ ${#pk[@]} -gt 0 ] && apt-mark unhold "${pk[@]}"
    rm -f "$CONF"
    echo "released ${#pk[@]} packages, removed $CONF. Run --hold again (no option) after updating."
    exit 0 ;;
  ""|--hold) ;;
  *) sed -n '2,5p' "$0"; exit 1 ;;
esac

[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
mapfile -t pk < <(installed)
[ ${#pk[@]} -gt 0 ] || { echo "no matching packages installed"; exit 1; }
apt-mark hold "${pk[@]}" >/dev/null
echo "held ${#pk[@]} packages"

{
  echo "// written by $(realpath "$0") — do not let unattended-upgrades touch kernel / drivers."
  echo "// remove with: sudo $(realpath "$0") --unhold"
  echo "Unattended-Upgrade::Package-Blacklist {"
  for p in "${PATTERNS[@]}"; do echo "    \"$p\";"; done
  echo "};"
  echo "Unattended-Upgrade::Automatic-Reboot \"false\";"
} > "$CONF"
echo "wrote $CONF"

# check the config parses and shows up
apt-config dump | grep -q 'Package-Blacklist:: "\^desktopvideo"' \
  && echo "unattended-upgrades blacklist active" \
  || echo "WARNING: blacklist not visible in apt-config dump"
echo "running kernel $(uname -r); NVIDIA module $(cat /sys/module/nvidia/version 2>/dev/null || echo -)"
