#!/usr/bin/env bash
set -euo pipefail

artifact=$1
repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
workdir=$(mktemp -d)
wrapper_pid=""

cleanup() {
  status=$?
  if [ -n "$wrapper_pid" ] && kill -0 "$wrapper_pid" 2>/dev/null; then
    kill "$wrapper_pid" 2>/dev/null || true
  fi
  if [ -n "$wrapper_pid" ]; then
    wait "$wrapper_pid" 2>/dev/null || true
  fi
  rm -rf "$workdir"
  exit "$status"
}
trap cleanup EXIT

fail() {
  printf 'VERIFY_FAIL:%s\n' "$1" >&2
  exit 1
}

show_extract_failure() {
  printf 'VERIFY_DIAGNOSTIC:extraction-exit-status=%s\n' "$1" >&2
}

show_ready_failure() {
  if grep -q '^GUI_READY ' ready.log 2>/dev/null; then
    marker=yes
  else
    marker=no
  fi
  printf 'VERIFY_DIAGNOSTIC:gui-ready-marker=%s\n' "$marker" >&2
}

show_sanitized_excerpt() {
  local label=$1
  local log=$2
  printf 'VERIFY_DIAGNOSTIC:%s-excerpt-begin\n' "$label" >&2
  if [ -s "$log" ]; then
    local LC_ALL=C.UTF-8
    local line
    local line_count=0
    while IFS= read -r line || [ -n "$line" ]; do
      # Qt plugin diagnostics can include host paths. Keep a bounded, path-free
      # excerpt suitable for CI logs while retaining the plugin error text.
      line=$(printf '%s' "$line" | sed -E 's#/[[:graph:]]*#<path>#g')
      printf '%s\n' "${line:0:240}" >&2
      line_count=$((line_count + 1))
      [ "$line_count" -lt 20 ] || break
    done < "$log"
  else
    printf 'VERIFY_DIAGNOSTIC:%s-excerpt-empty\n' "$label" >&2
  fi
  printf 'VERIFY_DIAGNOSTIC:%s-excerpt-end\n' "$label" >&2
}

show_gui_launch_failure() {
  if [ -s xvfb.err ]; then
    printf 'VERIFY_DIAGNOSTIC:gui-launch-failure=xvfb-startup-error\n' >&2
    show_sanitized_excerpt xvfb-stderr xvfb.err
  else
    printf 'VERIFY_DIAGNOSTIC:gui-launch-failure=child-or-qt-error\n' >&2
  fi
  show_sanitized_excerpt app-stderr app.err
}

show_gui_preflight() {
  if [ ! -e squashfs-root/AppRun ]; then
    apprun=missing
  elif [ ! -x squashfs-root/AppRun ]; then
    apprun=not-executable
  else
    apprun=executable
  fi
  if find squashfs-root -name libqxcb.so -print -quit | grep -q .; then
    qxcb=present
  else
    qxcb=missing
  fi
  printf 'VERIFY_DIAGNOSTIC:gui-preflight=apprun-%s,qxcb-%s\n' "$apprun" "$qxcb" >&2
}

show_maps_diagnostic() {
  count=$(grep "$workdir/squashfs-root" "$maps" 2>/dev/null | grep -E 'libqxcb\.so|libxcb-cursor\.so\.0|libxcb-image\.so\.0|libqgtk3\.so' | wc -l || true)
  printf 'VERIFY_DIAGNOSTIC:artifact-relevant-map-count=%s\n' "$count" >&2
}

cd "$workdir"
if "$artifact" --appimage-extract >extract.out 2>extract.err; then
  :
else
  extraction_status=$?
  show_extract_failure "$extraction_status"
  fail extraction
fi
unset LD_LIBRARY_PATH
test -z "${LD_LIBRARY_PATH+x}" || fail ld-library-path-present
unset QT_QPA_PLATFORMTHEME
test -z "${QT_QPA_PLATFORMTHEME+x}" || fail qt-platformtheme-present
export XDG_DATA_HOME="$workdir/data"
if find squashfs-root -path '*/platformthemes/libqgtk3.so' -print -quit | grep -q .; then
  fail qgtk3-artifact-present
fi
show_gui_preflight
APPDIR="$PWD/squashfs-root" QT_DEBUG_PLUGINS=1 xvfb-run -a -e "$PWD/xvfb.err" ./squashfs-root/AppRun --gui-probe 15 >ready.log 2>app.err &
wrapper_pid=$!
ready_attempts=${UTILITYTRACKER_SMOKE_READY_ATTEMPTS:-100}
for _ in $(seq 1 "$ready_attempts"); do
  grep -q '^GUI_READY ' ready.log && break
  if ! kill -0 "$wrapper_pid" 2>/dev/null; then
    show_ready_failure
    show_gui_launch_failure
    if wait "$wrapper_pid" 2>/dev/null; then
      wrapper_status=0
    else
      wrapper_status=$?
    fi
    printf 'VERIFY_DIAGNOSTIC:gui-wrapper-exit-status=%s\n' "$wrapper_status" >&2
    wrapper_pid=""
    fail gui-wrapper-exited-before-ready
  fi
  sleep 0.1
done
if ! grep -q '^GUI_READY ' ready.log; then
  show_ready_failure
  fail gui-ready-timeout
fi
application_pid=$(awk '/^GUI_READY [0-9]+$/ { print $2; exit }' ready.log)
[ -n "$application_pid" ] || { show_ready_failure; fail gui-ready-pid-missing; }
if ! resolved_pid=$(python3 "$repo_root/qt_delivery/appimage_process.py" "$wrapper_pid" "$PWD/squashfs-root" 2>pid.err); then
  show_ready_failure
  fail gui-pid-resolution
fi
[ "$application_pid" = "$resolved_pid" ] || { show_ready_failure; fail gui-pid-mismatch; }
kill -0 "$application_pid" 2>/dev/null || { show_ready_failure; fail gui-application-exited; }
maps="/proc/$application_pid/maps"
if ! grep -E '/squashfs-root/.*/libqxcb\.so' "$maps" >/dev/null; then
  show_maps_diagnostic
  fail qxcb-map-missing
fi
if ! python3 "$repo_root/qt_delivery/appimage_maps.py" "$PWD/squashfs-root" "$maps" 2>cursor.err; then
  show_maps_diagnostic
  fail xcb-cursor-map-invalid
fi
if ! grep -E '/squashfs-root/.*/libxcb-image\.so\.0' "$maps" >/dev/null; then
  show_maps_diagnostic
  fail xcb-image-map-missing
fi
if grep -q '/libqgtk3\.so' "$maps"; then
  show_maps_diagnostic
  fail qgtk3-runtime-map-present
fi
qxcb=$(find squashfs-root -name libqxcb.so -print -quit)
[ -n "$qxcb" ] || fail qxcb-artifact-missing
if ! readelf -d "$qxcb" 2>/dev/null | grep -E 'NEEDED.*libxcb-cursor\.so\.0' >/dev/null; then
  fail qxcb-cursor-needed-missing
fi
kill "$wrapper_pid" 2>/dev/null || true
wait "$wrapper_pid" || true
wrapper_pid=""
