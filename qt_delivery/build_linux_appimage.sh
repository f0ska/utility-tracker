#!/usr/bin/env bash
set -euo pipefail

# Without this file appimagetool would embed the latest runtime it can download.
: "${APPIMAGE_RUNTIME_FILE:?must name the downloaded and checked AppImage runtime}"
repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$repo_root"
python3 -m qt_delivery.build_linux_layout
appimagetool --appimage-extract-and-run --runtime-file "$APPIMAGE_RUNTIME_FILE" \
  AppDir "dist/UtilityTracker-x86_64.AppImage"
