"""Fail-closed validation of cursor-library mappings from an AppImage process."""
from __future__ import annotations

import re
from pathlib import Path


CURSOR_LIBRARY = re.compile(r"^libxcb-cursor\.so\.0(?:\.[0-9]+)*$")
CURSOR_STEM = "libxcb-cursor.so.0"
EGL_LIBRARY = "libEGL.so.1"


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


def require_qt_egl_maps(maps: str, qt_lib: Path) -> None:
    """Require an exact, live libEGL.so.1 mapping from the matching Qt/lib."""
    canonical_qt_lib = qt_lib.resolve(strict=True)
    matches: list[Path] = []
    for line in maps.splitlines():
        if EGL_LIBRARY not in line:
            continue
        fields = line.split(maxsplit=5)
        if len(fields) != 6:
            raise CursorLibraryMapError("EGL library mapping is unparseable")
        mapped = fields[5]
        if mapped.endswith(" (deleted)"):
            raise CursorLibraryMapError("EGL library mapping is deleted")
        candidate = Path(mapped)
        if candidate.name != EGL_LIBRARY:
            raise CursorLibraryMapError("EGL library mapping has an invalid pathname")
        if not candidate.is_absolute():
            raise CursorLibraryMapError("EGL library mapping is not absolute")
        try:
            resolved = candidate.resolve(strict=True)
        except OSError as error:
            raise CursorLibraryMapError("EGL library mapping cannot be resolved") from error
        if resolved.name != EGL_LIBRARY or not resolved.is_file() or not resolved.is_relative_to(canonical_qt_lib):
            raise CursorLibraryMapError("EGL library mapping is outside matching Qt/lib")
        matches.append(resolved)
    if not matches:
        raise CursorLibraryMapError("application has no EGL library mapping")


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 4 or sys.argv[1] not in {"cursor", "egl"}:
        raise SystemExit("usage: appimage_maps.py {cursor|egl} ROOT_OR_QT_LIB MAPS_FILE")
    maps = Path(sys.argv[3]).read_text()
    if sys.argv[1] == "cursor":
        require_bundled_cursor_maps(maps, Path(sys.argv[2]))
    else:
        require_qt_egl_maps(maps, Path(sys.argv[2]))
