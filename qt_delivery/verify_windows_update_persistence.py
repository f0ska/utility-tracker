"""Verify a portable update reuses only the external packaged data root."""
from __future__ import annotations

import ntpath
import os
import sqlite3
import subprocess
import tempfile
import uuid
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath


EXPECTED_EXECUTABLE = "UtilityTracker/UtilityTracker.exe"
DATABASE_NAME = "utility_tracker.db"


class ZipLayoutError(RuntimeError):
    pass


class ReportedDatabasePathError(RuntimeError):
    pass


class ArtifactDatabasePathError(RuntimeError):
    pass


def _zip_member_name(member: str) -> str:
    windows = PureWindowsPath(member)
    if windows.is_absolute() or windows.drive or PurePosixPath(member).is_absolute():
        raise ZipLayoutError("portable ZIP contains an absolute member path")
    parts = PurePosixPath(member.replace("\\", "/")).parts
    if ".." in parts:
        raise ZipLayoutError("portable ZIP contains parent traversal")
    if not parts or parts[0] in {"", "."}:
        raise ZipLayoutError("portable ZIP contains an invalid member path")
    return "/".join(parts)


def extract_portable_zip(archive: Path, destination: Path) -> Path:
    with zipfile.ZipFile(archive) as bundle:
        members = [
            _zip_member_name(member.filename)
            for member in bundle.infolist()
            if not member.is_dir()
        ]
        if members.count(EXPECTED_EXECUTABLE) != 1:
            raise ZipLayoutError("portable ZIP must contain exactly one expected executable")
        bundle.extractall(destination)
    executable = destination / EXPECTED_EXECUTABLE
    if not executable.is_file():
        raise ZipLayoutError("portable ZIP expected executable was not extracted")
    return executable


def _canonical_windows_path(path: str | Path) -> str:
    return ntpath.normcase(ntpath.normpath(ntpath.abspath(str(path))))


def _run(executable: Path, environment: dict[str, str]) -> str:
    completed = subprocess.run(
        [str(executable), "--lock-probe", "0"], cwd=Path(tempfile.gettempdir()), env=environment,
        text=True, capture_output=True, timeout=20, check=True,
    )
    ready = next((line for line in completed.stdout.splitlines() if line.startswith("LOCK_READY ")), None)
    if ready is None:
        raise ReportedDatabasePathError("packaged executable did not report a storage path")
    return ready.removeprefix("LOCK_READY ")


def _require_expected_database(reported: str, expected: Path) -> Path:
    if _canonical_windows_path(reported) != _canonical_windows_path(expected):
        raise ReportedDatabasePathError("packaged executable reported an unexpected database path")
    canonical = Path(reported)
    if not canonical.is_file():
        raise ReportedDatabasePathError("packaged executable reported a missing database")
    return canonical


def _write_marker(database: Path, marker: str) -> None:
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE IF NOT EXISTS qt_delivery_update_probe (marker TEXT NOT NULL)")
        connection.execute("INSERT INTO qt_delivery_update_probe(marker) VALUES (?)", (marker,))
        connection.commit()


def _require_marker(database: Path, marker: str) -> None:
    with sqlite3.connect(database) as connection:
        found = connection.execute(
            "SELECT 1 FROM qt_delivery_update_probe WHERE marker = ?", (marker,)
        ).fetchone()
    if found is None:
        raise ReportedDatabasePathError("replacement executable did not preserve the external database")


def _reject_artifact_database_paths(*roots: Path) -> None:
    names = {
        DATABASE_NAME, f"{DATABASE_NAME}-journal", f"{DATABASE_NAME}-wal", f"{DATABASE_NAME}-shm",
        f".{DATABASE_NAME}.lock",
    }
    for root in roots:
        leaked = [path for path in root.rglob("*") if path.is_file() and path.name in names]
        if leaked:
            raise ArtifactDatabasePathError("portable artifact tree contains database-derived files")


def main() -> None:
    archive = Path(os.environ["UTILITYTRACKER_PORTABLE_ZIP"]).resolve()
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        first, replacement = root / "first", root / "replacement"
        exe_a = extract_portable_zip(archive, first)
        exe_b = extract_portable_zip(archive, replacement)
        environment = os.environ | {"LOCALAPPDATA": str(root / "external-data")}
        expected = root / "external-data" / "utilitytracker-qt" / DATABASE_NAME
        database_a = _require_expected_database(_run(exe_a, environment), expected)
        marker = f"qt-delivery-{uuid.uuid4()}"
        _write_marker(database_a, marker)
        _reject_artifact_database_paths(first, replacement)
        database_b = _require_expected_database(_run(exe_b, environment), expected)
        _require_marker(database_b, marker)
        _reject_artifact_database_paths(first, replacement)


if __name__ == "__main__":
    main()
