#!/bin/bash
# Copy this project to another host, or update a host it was already copied to.
#   ./deploy/deploy_to_host.sh [options] user@host [dest_dir]
#     dest_dir           folder on the target (default: sendust_player_allnew in the remote home)
#     --restart          restart the backend on the target after the update (service or ./run.sh)
#     --config FILE      on a NEW target, use FILE as sendust_player.json
#                        (default: this host's sendust_player.json; e.g. config_samples/...)
#     --worktree         copy the working tree as it is, uncommitted edits included (default: HEAD)
#     -n, --dry-run      show what would change, change nothing
# Run it on the source host, from any folder. Needs ssh + rsync on both ends, python3-venv on the target.
#
# What is copied: exactly the files git tracks (HEAD, or the working tree with --worktree).
# What is never touched on the target (host-local state):
#   sendust_player.json (channels, paths, ports of THAT host; only written when missing),
#   data/ (playlists, sessions, auth secret, caches), logs/, .venv/, ump_screenshot/
# Files removed from the project since the last deploy are removed on the target too
# (list of deployed files kept in <dest>/.deploy_manifest; other files there are left alone).
# The target's .venv is created on the first deploy and re-installed when requirements.txt changes.
# <dest>/.deploy_version records which commit was deployed, when and from where.
#
# Not done here (once per new host, with sudo, on the target):
#   ffmpeg/ffprobe, CasparCG 2.5, mediamtx, NVIDIA driver   (see README)
#   sudo ./deploy/install_backend_service.sh                 backend at boot
#   sudo ./deploy/install_casparcg_service.sh                CasparCG service
#   sudo ./deploy/hold_driver_kernel.sh / disable_auto_update.sh
set -euo pipefail
export LC_ALL=C   # same sort order for sort / comm

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RESTART=0 CONFIG="" WORKTREE=0 DRY=0 TARGET="" DEST=""
usage() { sed -n '2,10p' "$0"; exit 1; }
while [ $# -gt 0 ]; do
  case "$1" in
    --restart) RESTART=1 ;;
    --config) CONFIG="$(realpath "${2:?--config needs a file}")"; shift ;;
    --worktree) WORKTREE=1 ;;
    -n|--dry-run) DRY=1 ;;
    -h|--help) usage ;;
    -*) echo "unknown option $1"; usage ;;
    *) if [ -z "$TARGET" ]; then TARGET="$1"; elif [ -z "$DEST" ]; then DEST="$1"; else usage; fi ;;
  esac
  shift
done
[ -n "$TARGET" ] || usage
DEST="${DEST:-sendust_player_allnew}"; DEST="${DEST#\~/}"   # ~/x -> x (relative to the remote home)
[ -z "$CONFIG" ] || [ -f "$CONFIG" ] || { echo "no such file: $CONFIG"; exit 1; }

cd "$ROOT"
TMP="$(mktemp -d)"
trap 'ssh -O exit -o ControlPath="$TMP/cm" "$TARGET" 2>/dev/null || true; rm -rf "$TMP"' EXIT
# one ssh connection for every step (one password / key prompt)
SSH=(ssh -o ControlMaster=auto -o ControlPath="$TMP/cm" -o ControlPersist=120)
rsh() { "${SSH[@]}" "$TARGET" "$@"; }
Q() { printf '%q' "$1"; }

# ---- 1. build the file set
COMMIT="$(git rev-parse --short HEAD)"
STAGE="$TMP/stage"; mkdir -p "$STAGE"
if [ $WORKTREE = 1 ]; then
  git ls-files -z | grep -zv '^sendust_player\.json$' | rsync -a --from0 --files-from=- ./ "$STAGE/"
  git diff --quiet HEAD -- . ':!sendust_player.json' || COMMIT="$COMMIT+worktree"
else
  dirty="$(git status --porcelain --untracked-files=no -- . ':!sendust_player.json')"
  [ -z "$dirty" ] || { echo "note: uncommitted changes are NOT deployed (use --worktree to include):"; echo "$dirty"; }
  git archive HEAD | tar -x -C "$STAGE"
  rm -f "$STAGE/sendust_player.json"
fi
(cd "$STAGE" && find . -type f -printf '%P\n' | sort) > "$STAGE/.deploy_manifest"
printf 'commit %s\ndate %s\nfrom %s:%s\n' "$COMMIT" "$(date '+%F %T %Z')" "$(hostname)" "$ROOT" > "$STAGE/.deploy_version"
echo "deploying $COMMIT ($(wc -l < "$STAGE/.deploy_manifest") files) -> $TARGET:$DEST"

# ---- 2. check the target
info="$(rsh "cd $(Q "$DEST") 2>/dev/null && echo exists; command -v rsync >/dev/null || echo no-rsync;
  command -v python3 >/dev/null || echo no-python3; python3 -c 'import ensurepip' 2>/dev/null || echo no-venv;
  for c in ffmpeg ffprobe; do command -v \$c >/dev/null || echo no-\$c; done;
  [ -f /etc/systemd/system/sendust-player.service ] && echo service;
  systemctl is-active -q sendust-player.service 2>/dev/null && echo running")"
has() { grep -qx "$1" <<<"$info"; }
has no-rsync && { echo "target has no rsync: sudo apt install rsync"; exit 1; }
has no-python3 && { echo "target has no python3"; exit 1; }
has no-venv && { echo "target cannot create a venv: sudo apt install python3-venv"; exit 1; }
for c in ffmpeg ffprobe; do has no-$c && echo "warning: target has no $c (media probe / preview need it)"; done
NEW=1; has exists && NEW=0
[ $NEW = 1 ] && echo "new install on the target" || echo "update of an existing install"

# ---- 3. copy (no --delete: removed files are handled with the manifest below)
RS=(rsync -a --itemize-changes -e "${SSH[*]}")
[ $DRY = 1 ] && RS+=(-n)
[ $DRY = 1 ] || rsh "mkdir -p $(Q "$DEST")"
"${RS[@]}" --exclude=/.deploy_manifest --checksum "$STAGE/" "$TARGET:$DEST/" | grep -v '^\.[fd] ' || true

# files deployed last time that are no longer in the project
old="$(rsh "cat $(Q "$DEST")/.deploy_manifest 2>/dev/null" || true)"
gone="$(comm -23 <(sort <<<"$old" | sed '/^$/d') "$STAGE/.deploy_manifest" | grep -v -e '^sendust_player\.json$' -e '^data/' -e '^logs/' -e '^\.venv/' || true)"
if [ -n "$gone" ]; then
  echo "removed from the project, deleting on the target:"; sed 's/^/  /' <<<"$gone"
  [ $DRY = 1 ] || { cd "$TMP"; printf '%s\n' "$gone" > gone; "${SSH[@]}" "$TARGET" "cd $(Q "$DEST") && xargs -d '\n' rm -f --" < gone; cd "$ROOT"; }
fi

# config only when the target has none
if ! rsh "test -f $(Q "$DEST")/sendust_player.json" 2>/dev/null; then
  SRC_CFG="${CONFIG:-$ROOT/sendust_player.json}"
  echo "target has no sendust_player.json: copying $SRC_CFG — EDIT IT for that host (channels, paths, port)"
  [ $DRY = 1 ] || "${RS[@]}" "$SRC_CFG" "$TARGET:$DEST/sendust_player.json" >/dev/null
elif [ -n "$CONFIG" ]; then
  echo "note: target already has sendust_player.json, --config ignored"
fi

if [ $DRY = 1 ]; then echo "dry run: nothing changed"; exit 0; fi
"${RS[@]}" "$STAGE/.deploy_manifest" "$TARGET:$DEST/.deploy_manifest" >/dev/null

# ---- 4. venv, folders, restart (on the target)
rsh "set -e; cd $(Q "$DEST"); mkdir -p logs data
  want=\$(sha256sum requirements.txt | cut -d' ' -f1)
  if [ ! -x .venv/bin/python ] || [ \"\$(cat .venv/.requirements.sha256 2>/dev/null)\" != \"\$want\" ]; then
    echo 'installing python packages (.venv)'
    [ -x .venv/bin/python ] || python3 -m venv .venv
    .venv/bin/pip install -q --upgrade pip
    .venv/bin/pip install -q -r requirements.txt
    echo \$want > .venv/.requirements.sha256
  fi
  find backend -name __pycache__ -type d -prune -exec rm -rf {} +"

if [ $RESTART = 1 ]; then
  if has service; then
    echo "restarting sendust-player.service on the target"
    rsh "sudo -n systemctl restart sendust-player.service && systemctl is-active sendust-player.service" \
      || echo "restart failed (sudoers rule missing? run on the target: sudo ./deploy/install_backend_service.sh)"
  else
    echo "restarting the backend with ./run.sh on the target"
    rsh "cd $(Q "$DEST") && ./run.sh restart"
  fi
elif has running; then
  echo "backend is running on the target with the OLD code: restart it (./run.sh restart) or deploy with --restart"
fi
[ $NEW = 1 ] && ! has service && cat <<EOF
next steps on the target ($TARGET:$DEST):
  edit sendust_player.json, then  sudo ./deploy/install_backend_service.sh   (or ./run.sh start)
  CasparCG / mediamtx / ffmpeg / NVIDIA: see README
EOF
echo "done: $TARGET:$DEST at $COMMIT"
