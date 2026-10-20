"""Shared packaging checks and selected installed-wheel licence collection."""
from __future__ import annotations

from importlib.metadata import Distribution, distribution
from pathlib import Path, PurePosixPath, PureWindowsPath
from shutil import copy2

from qt_packaging import distribution_files
from presentation.sidebar_icons import SIDEBAR_ICONS


def require_delivery_material(root: Path) -> None:
    icons = distribution_files(root).sidebar_icons
    for name in [*(Path(value).name for value in SIDEBAR_ICONS.values()), "LICENSE", "PROVENANCE.md"]:
        if not (icons / name).is_file():
            raise RuntimeError(f"Required delivery material is missing: {name}")
    for path in (distribution_files(root).icon, distribution_files(root).license,
                 distribution_files(root).third_party_notices):
        if not path.is_file():
            raise RuntimeError(f"Required delivery material is missing: {path.name}")


def _strict_relative(value: str | Path) -> PurePosixPath:
    text = str(value)
    windows = PureWindowsPath(text)
    relative = PurePosixPath(text)
    if (not text or "\x00" in text or "\\" in text or windows.is_absolute() or windows.drive
            or relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts)):
        raise RuntimeError("Installed wheel contains an unsafe licence-material path")
    return relative


def _metadata_record(files: tuple[object, ...]) -> tuple[PurePosixPath, object]:
    candidates = []
    for item in files:
        text = str(item).replace("\\", "/")
        if text.endswith(".dist-info/METADATA"):
            candidates.append((_strict_relative(text), item))
    if len(candidates) != 1:
        raise RuntimeError("Installed wheel must provide exactly one METADATA file")
    return candidates[0]


def _copy(source: Path, destination: Path, relative: PurePosixPath, root: Path) -> None:
    resolved = source.resolve(strict=True)
    if root not in resolved.parents:
        raise RuntimeError("Installed wheel licence material escapes its distribution root")
    target = destination.joinpath(*relative.parts)
    if destination.resolve() not in target.resolve().parents:
        raise RuntimeError("Installed wheel licence target escapes its destination")
    target.parent.mkdir(parents=True, exist_ok=True)
    copy2(resolved, target)


def _license_files(metadata: Distribution) -> tuple[tuple[PurePosixPath, Path], ...]:
    files = tuple(metadata.files or ())
    meta_path, meta_item = _metadata_record(files)
    meta_source = Path(metadata.locate_file(meta_item)).resolve(strict=True)
    install_root = meta_source.parents[len(meta_path.parts) - 1]
    selected: list[tuple[PurePosixPath, Path]] = [(meta_path, meta_source)]
    file_map: dict[PurePosixPath, Path] = {meta_path: meta_source}
    dist_info = meta_path.parent
    for item in files:
        text = str(item).replace("\\", "/")
        if text == str(meta_path):
            continue
        pep_prefix = f"{dist_info}/licenses/"
        other_dist = ".dist-info/" in text and not text.startswith(f"{dist_info}/")
        relevant = text.startswith(pep_prefix) or (
            ".dist-info/" not in text and any(token in Path(text).name.lower() for token in
            ("license", "copying", "notice", "copyright"))
        )
        if other_dist or not relevant:
            continue
        relative = _strict_relative(text)
        source = Path(metadata.locate_file(item))
        if relative in file_map and file_map[relative] != source:
            raise RuntimeError("Installed wheel licence material target collision")
        file_map[relative] = source
        selected.append((relative, source))
    for value in tuple(metadata.metadata.get_all("License-File") or ()):
        declared = _strict_relative(value)
        relative = dist_info / "licenses" / declared
        source = file_map.get(relative)
        if source is None:
            raise RuntimeError("Installed wheel is missing a declared License-File")
    return tuple(dict.fromkeys(selected)), install_root


def copy_pyside_licenses(destination: Path) -> None:
    """Copy exact selected wheel material; METADATA-only distributions are valid."""
    destination.mkdir(parents=True, exist_ok=True)
    for package in ("PySide6-Essentials", "shiboken6", "tzdata"):
        metadata = distribution(package)
        copied, install_root = _license_files(metadata)
        package_destination = destination / package
        for relative, source in copied:
            _copy(source, package_destination, relative, install_root)
