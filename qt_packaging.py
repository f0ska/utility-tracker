"""Single source/frozen resource inventory for the Qt distribution."""
from dataclasses import dataclass
from pathlib import Path

from paths import bundle_root


@dataclass(frozen=True)
class QtDistributionFiles:
    sidebar_icons: Path
    control_icons: Path
    logos: tuple[Path, ...]
    icon: Path
    license: Path
    third_party_notices: Path
    runtime_sources: tuple[Path, ...]


def source_root() -> Path:
    return Path(__file__).resolve().parent


def resource_path(name: str) -> Path:
    relative = Path(name)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Qt packaged resources must stay inside the bundle")
    return bundle_root() / relative


def distribution_files(root: Path | None = None) -> QtDistributionFiles:
    root = source_root() if root is None else Path(root)
    return QtDistributionFiles(
        sidebar_icons=root / "assets/icons/lucide",
        control_icons=root / "assets/icons/adwaita",
        logos=(root / "assets/logo-light.svg", root / "assets/logo-dark.svg"),
        icon=root / "icon.svg",
        license=root / "LICENSE",
        third_party_notices=root / "THIRD_PARTY_NOTICES.md",
        runtime_sources=(root / "app_qt.py", root / "db_migrations.py"),
    )
