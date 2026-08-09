"""Assemble an AppDir from the Ubuntu 22.04-native PyInstaller layout."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from .package_common import copy_pyside_licenses, require_delivery_material
from qt_packaging import distribution_files


ROOT = Path(__file__).resolve().parents[1]
APPDIR = ROOT / "AppDir"
DIST = ROOT / "dist"
NAME = "UtilityTracker"


def remove_optional_gtk3_platformtheme(layout: Path) -> None:
    """Exclude the unsupported GTK3 platform theme without touching XCB/XDG."""
    for plugin in layout.rglob("libqgtk3.so"):
        if plugin.parent.name == "platformthemes":
            plugin.unlink()
    if any(layout.rglob("libqgtk3.so")):
        raise RuntimeError("GTK3 platformtheme remained in the AppImage layout")
    if next(layout.rglob("libqxcb.so"), None) is None:
        raise RuntimeError("PyInstaller layout lacks the Qt xcb platform plugin")
    if next(layout.rglob("libqxdgdesktopportal.so"), None) is None:
        raise RuntimeError("PyInstaller layout lacks the Qt XDG platformtheme plugin")


def main() -> None:
    require_delivery_material(ROOT)
    shutil.rmtree(APPDIR, ignore_errors=True)
    files = distribution_files(ROOT)
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
        "--name", NAME, "--add-data", f"{files.icon}{os.pathsep}.",
        "--add-data", f"{files.license}{os.pathsep}.",
        "--add-data", f"{files.third_party_notices}{os.pathsep}.", str(ROOT / "qt_app.py"),
    ], cwd=ROOT, check=True)
    shutil.copytree(DIST / NAME, APPDIR / "usr" / "bin" / NAME)
    remove_optional_gtk3_platformtheme(APPDIR / "usr" / "bin" / NAME)
    copy_pyside_licenses(APPDIR / "usr" / "share" / "licenses" / NAME)
    plugin = next((APPDIR / "usr" / "bin" / NAME).rglob("libqxcb.so"), None)
    if plugin is None:
        raise RuntimeError("PyInstaller layout lacks the Qt xcb platform plugin")
    cursor = Path("/usr/lib/x86_64-linux-gnu/libxcb-cursor.so.0")
    if not cursor.is_file():
        raise RuntimeError("Ubuntu build image lacks libxcb-cursor.so.0")
    shutil.copy2(cursor, plugin.parent / cursor.name)
    subprocess.run([sys.executable, "-m", "qt_delivery.bundle_linux_dependencies"], cwd=ROOT, check=True)
    apprun = APPDIR / "AppRun"
    apprun.write_text("#!/bin/sh\nexec \"$APPDIR/usr/bin/UtilityTracker/UtilityTracker\" \"$@\"\n")
    apprun.chmod(0o755)
    shutil.copy2(files.icon, APPDIR / "utilitytracker.svg")
    (APPDIR / "utilitytracker.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=UtilityTracker\nExec=UtilityTracker\nIcon=utilitytracker\nCategories=Office;\n"
    )


if __name__ == "__main__":
    main()
