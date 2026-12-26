"""Assemble an AppDir from the Ubuntu 22.04-native PyInstaller layout."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from qt_packaging import distribution_files

from .package_common import (
    NAME,
    build_program,
    copy_notices,
    copy_tracked_licenses,
    write_file_manifest,
)

ROOT = Path(__file__).resolve().parents[1]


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
    appdir = ROOT / "AppDir"
    shutil.rmtree(appdir, ignore_errors=True)
    program = appdir / "usr" / "bin" / NAME
    shutil.copytree(build_program(ROOT), program)
    remove_optional_gtk3_platformtheme(program)
    subprocess.run([sys.executable, "-m", "qt_delivery.bundle_linux_dependencies"], cwd=ROOT, check=True)
    apprun = appdir / "AppRun"
    apprun.write_text("#!/bin/sh\nexec \"$APPDIR/usr/bin/UtilityTracker/UtilityTracker\" \"$@\"\n")
    apprun.chmod(0o755)
    shutil.copy2(distribution_files(ROOT).icon, appdir / "utilitytracker.svg")
    (appdir / "utilitytracker.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=UtilityTracker\nExec=UtilityTracker\nIcon=utilitytracker\nCategories=Office;\n"
    )
    notices = appdir / "usr" / "share" / "licenses" / NAME
    copy_notices(notices)
    copy_tracked_licenses("appimage-runtime", notices)
    write_file_manifest(program, notices)


if __name__ == "__main__":
    main()
