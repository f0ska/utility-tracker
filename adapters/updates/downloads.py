"""Download of one file of a release, accepted only with its published size and SHA-256.

An update waits in a private file, which belongs to the window that made it.
"""

import logging
import os
from collections.abc import Callable
from hashlib import file_digest, sha256
from http.client import HTTPException
from pathlib import Path
from tempfile import mkstemp
from typing import BinaryIO
from urllib.request import Request, urlopen

from application.updates import (
    ReleaseAsset,
    UpdateCancelled,
    UpdateError,
    UpdateFailure,
)

from .releases import USER_AGENT, request_failure

LOGGER = logging.getLogger("utilitytracker.updates")

_CHUNK = 256 * 1024
_PRIVATE_PREFIX, _PRIVATE_SUFFIX = ".UtilityTracker-", ".part"


def download(
    asset: ReleaseAsset, target: BinaryIO, *, progress: Callable[[int], None], cancelled: Callable[[], bool],
    timeout: float = 30,
) -> None:
    """Write the verified file to target; the timeout applies to every read.

    Raise UpdateError on failure and UpdateCancelled when cancelled. Then the written part is worthless.
    """
    digest = sha256()
    received = shown = 0
    try:
        with urlopen(Request(asset.address, headers={"User-Agent": USER_AGENT}), timeout=timeout) as reply:
            while content := reply.read1(_CHUNK):
                if cancelled():
                    raise UpdateCancelled
                received += len(content)
                if received > asset.size:
                    raise UpdateError(UpdateFailure.DAMAGED)
                digest.update(content)
                _write(target, content)
                percent = received * 100 // asset.size
                if percent != shown:
                    shown = percent
                    progress(percent)
    except (OSError, HTTPException, ValueError) as error:
        raise UpdateError(request_failure(error)) from error
    if received < asset.size:
        raise UpdateError(UpdateFailure.NETWORK)
    if digest.hexdigest() != asset.sha256:
        raise UpdateError(UpdateFailure.DAMAGED)


def _write(target: BinaryIO, content: bytes) -> None:
    try:
        target.write(content)
    except OSError as error:
        raise UpdateError(UpdateFailure.STORAGE) from error


def is_published(path: Path, asset: ReleaseAsset) -> bool:
    """Whether the file still has the published size and SHA-256."""
    try:
        with path.open("rb") as stream:
            return (
                os.fstat(stream.fileno()).st_size == asset.size
                and file_digest(stream, "sha256").hexdigest() == asset.sha256
            )
    except OSError:
        return False


def create_private_file(directory: Path) -> tuple[int, Path]:
    """Open a new file, which only this user can read, in the directory of its later place."""
    descriptor, name = mkstemp(prefix=_PRIVATE_PREFIX, suffix=_PRIVATE_SUFFIX, dir=directory)
    return descriptor, Path(name)


def remove_file(path: Path) -> None:
    """Remove a file of an update; one that stays is only recorded."""
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        LOGGER.info("A file of an update was not removed: %s", error)


def remove_private_files(directory: Path) -> None:
    """Remove what ended processes left; the caller knows that no other window has an update."""
    try:
        paths = list(directory.glob(f"{_PRIVATE_PREFIX}*{_PRIVATE_SUFFIX}"))
    except OSError as error:
        LOGGER.info("The files of earlier updates were not found: %s", error)
        return
    for path in paths:
        remove_file(path)
