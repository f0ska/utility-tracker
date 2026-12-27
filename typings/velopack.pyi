"""The part of velopack 1.2.161 that the Windows package uses; other platforms do not install it."""
from collections.abc import Sequence
from os import PathLike

class App:
    def __new__(cls) -> App: ...
    def set_auto_apply_on_startup(self, apply: bool) -> App: ...
    def run(self) -> None: ...

class VelopackAsset:
    PackageId: str
    Version: str
    FileName: str
    SHA256: str
    Size: int

class UpdateInfo:
    TargetFullRelease: VelopackAsset

class UpdateOptions: ...

class VelopackLocatorConfig:
    def __new__(
        cls, RootAppDir: str | PathLike[str], UpdateExePath: str | PathLike[str], PackagesDir: str | PathLike[str],
        ManifestPath: str | PathLike[str], CurrentBinaryDir: str | PathLike[str], IsPortable: bool,
    ) -> VelopackLocatorConfig: ...

class UpdateManager:
    def __new__(
        cls, source: str | None = None, options: UpdateOptions | None = None,
        locator: VelopackLocatorConfig | None = None,
    ) -> UpdateManager: ...
    def get_is_portable(self) -> bool: ...
    def check_for_updates(self) -> UpdateInfo | None: ...
    def wait_exit_then_apply_updates(
        self, update: UpdateInfo | VelopackAsset, silent: bool = False, restart: bool = True,
        restart_args: Sequence[str] | None = None,
    ) -> None: ...
