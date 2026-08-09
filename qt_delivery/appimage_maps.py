"""Fail-closed validation of cursor-library mappings from an AppImage process."""
from __future__ import annotations

import re
from pathlib import Path


CURSOR_LIBRARY = re.compile(r"^libxcb-cursor\.so\.0(?:\.[0-9]+)*$")
CURSOR_STEM = "libxcb-cursor.so.0"


class CursorLibraryMapError(RuntimeError):
    pass


def require_bundled_cursor_maps(maps: str, appimage_root: Path) -> None:
    root = appimage_root.resolve(strict=True)
    matches: list[Path] = []
    for line in maps.splitlines():
        if "libxcb-cursor.so.0" not in line:
            continue
        fields = line.split(maxsplit=5)
        if len(fields) != 6:
            raise CursorLibraryMapError("cursor library mapping is unparseable")
        mapped = fields[5]
        if mapped.endswith(" (deleted)"):
            raise CursorLibraryMapError("cursor library mapping is deleted")
        candidate = Path(mapped)
        cursor_looking = candidate.name == CURSOR_STEM or candidate.name.startswith(f"{CURSOR_STEM}.")
        if not cursor_looking:
            continue
        if not CURSOR_LIBRARY.fullmatch(candidate.name):
            raise CursorLibraryMapError("cursor library mapping has an unsupported version suffix")
        if not candidate.is_absolute():
            raise CursorLibraryMapError("cursor library mapping is not absolute")
        try:
            resolved = candidate.resolve(strict=True)
        except OSError as error:
            raise CursorLibraryMapError("cursor library mapping cannot be resolved") from error
        if root not in resolved.parents:
            raise CursorLibraryMapError("cursor library mapping is outside extracted AppImage")
        matches.append(resolved)
    if not matches:
        raise CursorLibraryMapError("application has no cursor library mapping")


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 3:
        raise SystemExit("usage: appimage_maps.py APPIMAGE_ROOT MAPS_FILE")
    require_bundled_cursor_maps(Path(sys.argv[2]).read_text(), Path(sys.argv[1]))
