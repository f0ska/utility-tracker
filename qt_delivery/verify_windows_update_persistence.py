"""Verify a portable update reuses only the external packaged data root."""
from __future__ import annotations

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


def _parse_lock_ready(output: str) -> str:
    reported = [line.removeprefix("LOCK_READY ") for line in output.splitlines() if line.startswith("LOCK_READY ")]
    if not reported:
        raise ReportedDatabasePathError("packaged executable did not report a storage path")
    if len(reported) != 1:
        raise ReportedDatabasePathError("packaged executable reported multiple storage paths")
    if not reported[0]:
        raise ReportedDatabasePathError("packaged executable reported an empty storage path")
    return reported[0]


def _windows_suffix_matches(path: PureWindowsPath, root: PureWindowsPath) -> tuple[bool, bool]:
    path_parts = tuple(part.casefold() for part in path.parts)
    root_parts = tuple(part.casefold() for part in root.parts)
    inside = path.drive.casefold() == root.drive.casefold() and path_parts[:len(root_parts)] == root_parts
    suffix = path_parts[len(root_parts):] == ("utilitytracker", "utility_tracker.db") if inside else False
    return inside, suffix


def _run(executable: Path, environment: dict[str, str]) -> str:
    completed = subprocess.run(
        [str(executable), "--lock-probe", "0"], cwd=Path(tempfile.gettempdir()), env=environment,
        text=True, capture_output=True, timeout=20, check=True,
    )
    return _parse_lock_ready(completed.stdout)


def _require_expected_database(reported: str, controlled_root: Path) -> Path:
    try:
        database = Path(reported).resolve(strict=True)
        root = controlled_root.resolve(strict=True)
    except OSError as error:
        raise ReportedDatabasePathError("packaged executable reported a missing database") from error
    if not database.is_file():
        raise ReportedDatabasePathError("packaged executable reported a missing database")
    inside, suffix = _windows_suffix_matches(PureWindowsPath(database), PureWindowsPath(root))
    if not inside or not suffix:
        raise ReportedDatabasePathError(
            "packaged database invariant failed "
            f"(inside controlled root: {'yes' if inside else 'no'}; expected suffix: {'yes' if suffix else 'no'})"
        )
    return database


def _write_marker(database: Path, marker: str) -> None:
    connection = sqlite3.connect(database)
    try:
        connection.execute("CREATE TABLE IF NOT EXISTS qt_delivery_update_probe (marker TEXT NOT NULL)")
        connection.execute("INSERT INTO qt_delivery_update_probe(marker) VALUES (?)", (marker,))
        connection.commit()
    finally:
        connection.close()


def _require_marker(database: Path, marker: str) -> None:
    connection = sqlite3.connect(database)
    try:
        found = connection.execute(
            "SELECT 1 FROM qt_delivery_update_probe WHERE marker = ?", (marker,)
        ).fetchone()
    finally:
        connection.close()
    if found is None:
        raise ReportedDatabasePathError("replacement executable did not preserve the external database")


def _reject_artifact_database_paths(*roots: Path) -> None:
    names = {
        DATABASE_NAME, f"{DATABASE_NAME}-journal", f"{DATABASE_NAME}-wal", f"{DATABASE_NAME}-shm",
    }
    for root in roots:
        leaked = [path for path in root.rglob("*")
                  if path.is_file() and (path.name in names or path.match("database-*.lock"))]
        if leaked:
            raise ArtifactDatabasePathError("portable artifact tree contains database-derived files")


def main() -> None:
    archive = Path(os.environ["UTILITYTRACKER_PORTABLE_ZIP"]).resolve()
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        first, replacement = root / "first", root / "replacement"
        exe_a = extract_portable_zip(archive, first)
        exe_b = extract_portable_zip(archive, replacement)
        controlled_root = root / "external-data"
        environment = os.environ | {
            "APPDATA": str(controlled_root), "LOCALAPPDATA": str(root / "external-local"),
        }
        database_a = _require_expected_database(_run(exe_a, environment), controlled_root)
        marker = f"qt-delivery-{uuid.uuid4()}"
        _write_marker(database_a, marker)
        _reject_artifact_database_paths(first, replacement)
        database_b = _require_expected_database(_run(exe_b, environment), controlled_root)
        _require_marker(database_b, marker)
        _reject_artifact_database_paths(first, replacement)


if __name__ == "__main__":
    main()
