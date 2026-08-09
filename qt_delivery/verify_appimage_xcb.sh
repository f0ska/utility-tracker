#!/usr/bin/env bash
set -euo pipefail

artifact=$1
repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
workdir=$(mktemp -d)
trap 'rm -rf "$workdir"' EXIT
cd "$workdir"
"$artifact" --appimage-extract >/dev/null
unset LD_LIBRARY_PATH
export XDG_DATA_HOME="$workdir/data"
xvfb-run -a ./squashfs-root/AppRun --lock-probe 15 >ready.log 2>app.err &
wrapper_pid=$!
for i in $(seq 1 100); do
  grep -q '^LOCK_READY ' ready.log && break
  kill -0 "$wrapper_pid" 2>/dev/null || { cat app.err; exit 1; }
  sleep 0.1
done
grep -q '^LOCK_READY ' ready.log
application_pid=$(python3 "$repo_root/qt_delivery/appimage_process.py" "$wrapper_pid" "$PWD/squashfs-root")
kill -0 "$application_pid" 2>/dev/null || { cat app.err; exit 1; }
maps="/proc/$application_pid/maps"
grep -E '/squashfs-root/.*/libxcb-cursor\.so\.0' "$maps"
readelf -d "$(find squashfs-root -name libqxcb.so -print -quit)" | grep -E 'NEEDED.*libxcb-cursor\.so\.0'
kill "$wrapper_pid"
wait "$wrapper_pid" || true
