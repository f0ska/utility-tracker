"""Shared packaging checks and licence-material collection."""
from __future__ import annotations

from importlib.metadata import distribution
from pathlib import Path
from shutil import copy2, copytree

from qt_packaging import distribution_files


def require_delivery_material(root: Path) -> None:
    for path in (distribution_files(root).icon, distribution_files(root).license,
                 distribution_files(root).third_party_notices):
        if not path.is_file():
            raise RuntimeError(f"Required delivery material is missing: {path.name}")


def copy_pyside_licenses(destination: Path) -> None:
    """Copy notice files from the installed wheels, never from a web download."""
    destination.mkdir(parents=True, exist_ok=True)
    copied = 0
    for package in ("PySide6-Essentials", "shiboken6"):
        metadata = distribution(package)
        package_destination = destination / package
        package_destination.mkdir(exist_ok=True)
        for item in metadata.files or ():
            name = str(item).lower()
            if not any(token in name for token in ("license", "copying", "notice", "copyright")):
                continue
            source = Path(metadata.locate_file(item))
            if source.is_file():
                copy2(source, package_destination / source.name)
                copied += 1
            elif source.is_dir():
                copytree(source, package_destination / source.name, dirs_exist_ok=True)
                copied += 1
    if not copied:
        raise RuntimeError("Installed PySide6 licensing material was not found")
