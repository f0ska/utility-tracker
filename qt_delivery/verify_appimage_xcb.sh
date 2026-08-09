#!/usr/bin/env bash
set -euo pipefail

artifact=$1
repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
workdir=$(mktemp -d)
trap 'rm -rf "$workdir"' EXIT
cd "$workdir"
"$artifact" --appimage-extract >/dev/null
unset LD_LIBRARY_PATH
test -z "${LD_LIBRARY_PATH+x}"
unset QT_QPA_PLATFORMTHEME
test -z "${QT_QPA_PLATFORMTHEME+x}"
export XDG_DATA_HOME="$workdir/data"
! find squashfs-root -path '*/platformthemes/libqgtk3.so' -print -quit | grep -q .
xvfb-run -a ./squashfs-root/AppRun --gui-probe 15 >ready.log 2>app.err &
wrapper_pid=$!
for i in $(seq 1 100); do
  grep -q '^GUI_READY ' ready.log && break
  kill -0 "$wrapper_pid" 2>/dev/null || { cat app.err; exit 1; }
  sleep 0.1
done
grep -q '^GUI_READY ' ready.log
application_pid=$(awk '/^GUI_READY [0-9]+$/ { print $2; exit }' ready.log)
[ -n "$application_pid" ] || { cat app.err; exit 1; }
resolved_pid=$(python3 "$repo_root/qt_delivery/appimage_process.py" "$wrapper_pid" "$PWD/squashfs-root")
[ "$application_pid" = "$resolved_pid" ] || { cat app.err; exit 1; }
kill -0 "$application_pid" 2>/dev/null || { cat app.err; exit 1; }
maps="/proc/$application_pid/maps"
grep -E '/squashfs-root/.*/libqxcb\.so' "$maps"
python3 "$repo_root/qt_delivery/appimage_maps.py" "$PWD/squashfs-root" "$maps"
grep -E '/squashfs-root/.*/libxcb-image\.so\.0' "$maps"
! grep -q '/libqgtk3\.so' "$maps"
readelf -d "$(find squashfs-root -name libqxcb.so -print -quit)" | grep -E 'NEEDED.*libxcb-cursor\.so\.0'
kill "$wrapper_pid"
wait "$wrapper_pid" || true
