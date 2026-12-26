"""Download of one file of a release, accepted only with its published size and SHA-256."""

from collections.abc import Callable
from hashlib import sha256
from http.client import HTTPException
from typing import BinaryIO
from urllib.request import Request, urlopen

from application.updates import (
    ReleaseAsset,
    UpdateCancelled,
    UpdateError,
    UpdateFailure,
)

from .releases import USER_AGENT, request_failure

_CHUNK = 256 * 1024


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
