"""Build the native Windows onedir layout, then create the portable ZIP."""
from __future__ import annotations

import shutil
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
# Runs before the program, so before Qt is imported.
START_STEP = Path(__file__).resolve().with_name("windows_start.py")


def main() -> None:
    # A windowed program gets no console, also when it is opened from the file manager.
    program = build_program(
        ROOT, "--windowed", "--icon", str(distribution_files(ROOT).windows_icon), "--runtime-hook", str(START_STEP),
    )
    notices = program / "licenses"
    copy_notices(notices)
    copy_tracked_licenses("velopack", notices)
    write_file_manifest(program, notices)
    shutil.make_archive(
        str(program.parent / f"{NAME}-windows-portable"), "zip", root_dir=program.parent, base_dir=NAME,
    )


if __name__ == "__main__":
    main()
