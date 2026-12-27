"""Updates of packaged builds: the published releases, the record of the last check and the installation."""

import sys
from datetime import UTC, datetime
from pathlib import Path

from application.updates import (
    Build,
    ReleaseReader,
    UpdateInstaller,
    UpdateServices,
    parse_version,
)
from paths import is_packaged, package_version, user_state_dir

from .records import UpdateRecordFile
from .releases import GitHubReleases


def _installer(releases: ReleaseReader) -> UpdateInstaller | None:
    """Return the installer of a build that can replace itself."""
    if sys.platform == "linux":
        from .appimage import AppImageInstaller, is_replaceable, running_appimage

        image = running_appimage()
        if image is not None and is_replaceable(image.path):
            return AppImageInstaller(image, releases)
    elif sys.platform == "win32" and is_packaged():
        from .windows import WindowsInstaller, running_installation

        root = running_installation()
        if root is not None:
            return WindowsInstaller(root, releases)
    return None


def build_update_services() -> UpdateServices:
    """Describe the running build without touching the network or the record."""
    releases = GitHubReleases()
    version = package_version()
    installer = _installer(releases)
    return UpdateServices(
        build=Build(
            is_packaged(), None if version is None else parse_version(version),
            installed=sys.platform == "win32" and installer is not None,
        ),
        releases=releases,
        records=UpdateRecordFile(Path(user_state_dir()) / "updates.json"),
        clock=lambda: datetime.now(UTC),
        installer=installer,
    )


def describe_updates() -> str:
    """Say for the delivery checks which version this is and how it gets a newer one."""
    services = build_update_services()
    parts = [
        f"version={services.build.version or 'none'}",
        f"update={'download' if services.installer is None else 'install'}",
    ]
    if sys.platform == "linux":
        from .appimage import running_appimage

        image = running_appimage()
        if image is not None:
            parts.append(f"start={'extracted' if image.extracted else 'mounted'}")
    return " ".join(parts)
