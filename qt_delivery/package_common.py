"""Shared packaging checks and exact installed-wheel licence collection."""
from __future__ import annotations

from importlib.metadata import Distribution, distribution
from pathlib import Path, PurePosixPath
from shutil import copy2

from qt_packaging import distribution_files


def require_delivery_material(root: Path) -> None:
    for path in (distribution_files(root).icon, distribution_files(root).license,
                 distribution_files(root).third_party_notices):
        if not path.is_file():
            raise RuntimeError(f"Required delivery material is missing: {path.name}")


def _safe_relative(path: str | Path) -> PurePosixPath:
    relative = PurePosixPath(str(path).replace("\\", "/"))
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise RuntimeError("Installed wheel contains an unsafe licence-material path")
    return relative


def _copy(source: Path, destination: Path, relative: PurePosixPath) -> None:
    if not source.is_file():
        raise RuntimeError(f"Installed wheel is missing declared licence material: {relative}")
    target = destination.joinpath(*relative.parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    copy2(source, target)


def _license_files(metadata: Distribution) -> tuple[tuple[PurePosixPath, Path], ...]:
    files = tuple(metadata.files or ())
    records: list[tuple[PurePosixPath, Path]] = []
    metadata_paths = [_safe_relative(item) for item in files if Path(item).name == "METADATA"]
    if len(metadata_paths) != 1:
        raise RuntimeError("Installed wheel must provide exactly one METADATA file")
    file_map = {_safe_relative(item): Path(metadata.locate_file(item)) for item in files}
    meta_path = metadata_paths[0]
    records.append((meta_path, file_map[meta_path]))
    declared = tuple(metadata.metadata.get_all("License-File") or ())
    declared_paths: set[PurePosixPath] = set()
    for value in declared:
        declared_relative = _safe_relative(value)
        candidates = (
            meta_path.parent / "licenses" / declared_relative,
            meta_path.parent / declared_relative,
        )
        matching = next((candidate for candidate in candidates if candidate in file_map), None)
        if matching is None:
            raise RuntimeError("Installed wheel is missing a declared License-File")
        declared_paths.add(matching)
    for relative, source in file_map.items():
        lower = str(relative).lower()
        conventional = any(token in relative.name.lower() for token in (
            "license", "copying", "notice", "copyright",
        ))
        pep639 = ".dist-info/licenses/" in lower
        if relative in declared_paths or conventional or pep639:
            records.append((relative, source))
    return tuple(dict.fromkeys(records))


def copy_pyside_licenses(destination: Path) -> None:
    """Copy exact wheel metadata and licence material without downloading texts."""
    destination.mkdir(parents=True, exist_ok=True)
    for package in ("PySide6-Essentials", "shiboken6"):
        metadata = distribution(package)
        package_destination = destination / package
        copied = _license_files(metadata)
        for relative, source in copied:
            _copy(source, package_destination, relative)
