"""Build the native Windows onedir layout, then create the portable ZIP."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from qt_packaging import distribution_files

from .package_common import copy_pyside_licenses, require_delivery_material

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
BUILD = ROOT / "build"
NAME = "UtilityTracker"


def main() -> None:
    require_delivery_material(ROOT)
    files = distribution_files(ROOT)
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
        "--add-data", f"{files.sidebar_icons}{os.pathsep}assets/icons/lucide",
        "--add-data", f"{files.control_icons}{os.pathsep}assets/icons/adwaita",
        *(option for logo in files.logos for option in ("--add-data", f"{logo}{os.pathsep}assets")),
        "--name", NAME, "--add-data", f"{files.icon}{os.pathsep}.",
        "--collect-data", "tzdata",
        "--add-data", f"{files.license}{os.pathsep}.",
        "--add-data", f"{files.third_party_notices}{os.pathsep}.", str(ROOT / "app_qt.py"),
    ], cwd=ROOT, check=True)
    layout = DIST / NAME
    copy_pyside_licenses(layout / "licenses")
    archive = DIST / f"{NAME}-windows-portable"
    shutil.make_archive(str(archive), "zip", root_dir=DIST, base_dir=NAME)


if __name__ == "__main__":
    main()
