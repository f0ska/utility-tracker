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

resolve_gui_pid() {
  local resolver_status
  if application_pid=$(python3 "$repo_root/qt_delivery/appimage_process.py" "$wrapper_pid" "$PWD/ready.log" 2>pid.err); then
    return 0
  else
    resolver_status=$?
  fi
  show_ready_failure
  case "$resolver_status" in
    126|127) fail gui-pid-resolver-unavailable ;;
  esac
  if grep -Eq 'Expected exactly one GUI_READY marker|GUI_READY marker has an invalid PID|GUI_READY PID is (not alive|not below the Xvfb wrapper)' pid.err; then
    fail gui-reported-pid-invalid
  fi
  fail gui-pid-resolver-failed
}

require_one() {
  local description=$1
  shift
  local -a matches=( "$@" )
  [ "${#matches[@]}" -eq 1 ] || fail "${description}-topology-invalid"
  printf '%s\n' "${matches[0]}"
}

show_closure_host_resolution() {
  local name=$1
  local safe_name
  safe_name=$(LC_ALL=C printf '%s' "$name" | tr -c 'A-Za-z0-9._+-' '?' | cut -c1-120)
  printf 'VERIFY_DIAGNOSTIC:closure-ldd-dependency=%s,expected=matching-qt-lib\n' "$safe_name" >&2
}

require_closure_ldd() {
  local binary=$1
  local required_library=${2:-}
  local qt_lib=$3
  local output
  local line name resolved base
  local required_seen=no
  local saw_content=no
  local saw_statically_linked=no
  local saw_nonstatic=no
  local ldd_not_found='^[[:space:]]*([^[:space:]]+)[[:space:]]+=>[[:space:]]+not[[:space:]]+found[[:space:]]*$'
  local ldd_mapped='^[[:space:]]*([^[:space:]]+)[[:space:]]+=>[[:space:]]+((/|\./|\.\./)[^[:space:]]*)[[:space:]]+\([^)]*\)[[:space:]]*$'
  local ldd_direct='^[[:space:]]*((/|\./|\.\./)[^[:space:]]*)[[:space:]]+\([^)]*\)[[:space:]]*$'
  local ldd_virtual='^[[:space:]]*(linux-vdso|linux-gate)\.so(\.[0-9]+)*[[:space:]]+\([^)]*\)[[:space:]]*$'
  local ldd_statically_linked='^[[:space:]]*statically linked[[:space:]]*$'
  # Keep this in sync with bundle_linux_dependencies.py: only these Ubuntu
  # 22.04 glibc runtime sonames, including the x86-64 loader, may use host.
  local system_soname='^(libc\.so\.6|libm\.so\.6|libdl\.so\.2|libpthread\.so\.0|librt\.so\.1|libresolv\.so\.2|libutil\.so\.1|ld-linux-x86-64\.so\.2)$'
  output=$(LC_ALL=C ldd "$binary") || fail closure-ldd-failed
  while IFS= read -r line || [ -n "$line" ]; do
    [ -n "${line//[[:space:]]/}" ] || continue
    saw_content=yes
    if [[ $line =~ $ldd_statically_linked ]]; then
      [ "$saw_statically_linked" = no ] && [ "$saw_nonstatic" = no ] || fail closure-ldd-unparseable
      saw_statically_linked=yes
      continue
    fi
    [ "$saw_statically_linked" = no ] || fail closure-ldd-unparseable
    saw_nonstatic=yes
    if [[ $line =~ $ldd_virtual ]]; then
      continue
    elif [[ $line =~ $ldd_not_found ]]; then
      fail closure-ldd-unresolved
    elif [[ $line =~ $ldd_mapped ]]; then
      name=${BASH_REMATCH[1]}
      resolved=${BASH_REMATCH[2]}
    elif [[ $line =~ $ldd_direct ]]; then
      name=$(basename "${BASH_REMATCH[1]}")
      resolved=${BASH_REMATCH[1]}
    else
      fail closure-ldd-unparseable
    fi
    if ! resolved=$(realpath -e -- "$resolved" 2>/dev/null); then
      fail closure-ldd-unresolved
    fi
    if [ -n "$required_library" ] && [[ $name =~ ^$required_library$ ]]; then
      required_seen=yes
    fi
    base=$(basename "$resolved")
    if [[ $name =~ $system_soname ]]; then
      [[ $base =~ $system_soname ]] || fail closure-ldd-unparseable
      continue
    fi
    [[ $base =~ $system_soname ]] && fail closure-ldd-unparseable
    case "$resolved" in
      "$qt_lib"/*) ;;
      *) show_closure_host_resolution "$name"; fail closure-ldd-host-resolution ;;
    esac
  done <<<"$output"
  [ "$saw_content" = yes ] || fail closure-ldd-unparseable
  [ -z "$required_library" ] || [ "$required_seen" = yes ] || fail closure-ldd-required-library-missing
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
mapfile -t qxcbs < <(find squashfs-root -name libqxcb.so -type f -print)
qxcb=$(require_one qxcb "${qxcbs[@]}")
case "$qxcb" in
  */Qt/plugins/platforms/libqxcb.so) qt_root=${qxcb%/plugins/platforms/libqxcb.so} ;;
  *) fail qxcb-topology-invalid ;;
esac
[ -d "$qt_root/lib" ] || fail qt-lib-topology-invalid
qt_lib=$(cd "$qt_root/lib" && pwd -P)
mapfile -t qtguis < <(find "$qt_root/lib" -maxdepth 1 \( -type f -o -type l \) -name 'libQt*Gui.so*' -print)
qtgui=$(require_one qtgui "${qtguis[@]}")
if ! qtgui=$(realpath -e -- "$qtgui" 2>/dev/null); then
  fail qtgui-topology-invalid
fi
[ -f "$qtgui" ] || fail qtgui-topology-invalid
case "$qtgui" in
  "$qt_lib"/*) ;;
  *) fail qtgui-topology-invalid ;;
esac
[ -f "$qt_root/lib/libEGL.so.1" ] || fail qt-lib-egl-missing
if find "$qt_root/plugins/platforms" -maxdepth 1 -name 'libxcb-cursor.so*' -print -quit | grep -q .; then
  fail stale-platform-closure-copy
fi
require_closure_ldd "$qxcb" 'libxcb-cursor\.so\.0' "$qt_lib"
require_closure_ldd "$qtgui" '' "$qt_lib"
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
resolve_gui_pid
kill -0 "$application_pid" 2>/dev/null || { show_ready_failure; fail gui-application-exited; }
maps="/proc/$application_pid/maps"
if ! grep -E '/squashfs-root/.*/libqxcb\.so' "$maps" >/dev/null; then
  show_maps_diagnostic
  fail qxcb-map-missing
fi
if ! python3 "$repo_root/qt_delivery/appimage_maps.py" cursor "$PWD/squashfs-root" "$maps" 2>cursor.err; then
  show_maps_diagnostic
  fail xcb-cursor-map-invalid
fi
if ! grep -E '/squashfs-root/.*/libxcb-image\.so\.0' "$maps" >/dev/null; then
  show_maps_diagnostic
  fail xcb-image-map-missing
fi
if ! python3 "$repo_root/qt_delivery/appimage_maps.py" egl "$qt_lib" "$maps" 2>egl.err; then
  show_maps_diagnostic
  fail egl-map-missing-or-invalid
fi
if grep -q '/libqgtk3\.so' "$maps"; then
  show_maps_diagnostic
  fail qgtk3-runtime-map-present
fi
kill "$wrapper_pid" 2>/dev/null || true
wait "$wrapper_pid" || true
wrapper_pid=""
