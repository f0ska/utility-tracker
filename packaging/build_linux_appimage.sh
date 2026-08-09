#!/usr/bin/env bash
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$repo_root"
python3 -m packaging.build_linux_layout
appimagetool --appimage-extract-and-run AppDir "dist/UtilityTracker-x86_64.AppImage"
