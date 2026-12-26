"""Updates of packaged builds: the published releases and the record of the last check."""

from datetime import UTC, datetime
from pathlib import Path

from application.updates import Build, UpdateServices, parse_version
from paths import is_packaged, package_version, user_state_dir

from .records import UpdateRecordFile
from .releases import GitHubReleases


def build_update_services() -> UpdateServices:
    """Describe the running build without touching the network or the record."""
    version = package_version()
    return UpdateServices(
        build=Build(is_packaged(), None if version is None else parse_version(version)),
        releases=GitHubReleases(),
        records=UpdateRecordFile(Path(user_state_dir()) / "updates.json"),
        clock=lambda: datetime.now(UTC),
    )
