"""Published releases of the program on GitHub, read without an account."""

import json
import re
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from application.updates import (
    Release,
    ReleaseAsset,
    UpdateError,
    UpdateFailure,
    Version,
    parse_release_tag,
)

_DIGEST = re.compile("sha256:([0-9a-f]{64})")

# The only place that names the source of updates; nothing outside the code changes it.
RELEASES_API = "https://api.github.com/repos/f0ska/utility-tracker/releases"
# GitHub refuses requests without a program name; the version of the user's build is not sent.
USER_AGENT = "UtilityTracker"
_HEADERS = {
    "Accept": "application/vnd.github+json",
    "User-Agent": USER_AGENT,
    "X-GitHub-Api-Version": "2022-11-28",
}


def request_failure(error: Exception) -> UpdateFailure:
    """Name the reason why a request to GitHub failed."""
    if isinstance(error, HTTPError):
        error.close()
        busy = error.code in (403, 429) or error.code >= 500
        return UpdateFailure.SERVICE_BUSY if busy else UpdateFailure.UNEXPECTED
    if isinstance(error, (OSError, HTTPException)):
        return UpdateFailure.NETWORK
    return UpdateFailure.UNEXPECTED


def _asset(item: dict) -> ReleaseAsset | None:
    """Describe a file of a release, or return None for one that cannot be verified."""
    name, size, address = item["name"], item["size"], item["browser_download_url"]
    digest = _DIGEST.fullmatch(item.get("digest") or "")
    if digest is None or type(size) is not int or size <= 0 or not isinstance(address, str):
        return None
    return ReleaseAsset(name, size, digest[1], address)


class GitHubReleases:
    def __init__(self, address: str = RELEASES_API, *, timeout: float = 30):
        self._address = address
        self._timeout = timeout

    def latest(self) -> Version | None:
        """Return the version of the release marked as latest, which is never a draft or prerelease.

        None means that nothing is published, or that its tag is not a version.
        """
        try:
            content = self._read("latest")
            return None if content is None else parse_release_tag(content["tag_name"])
        except (LookupError, TypeError, AttributeError):
            raise UpdateError(UpdateFailure.UNEXPECTED) from None

    def release(self, version: Version) -> Release:
        try:
            content = self._read(f"tags/v{version}")
            if content is None or content["draft"] is not False or content["prerelease"] is not False:
                raise UpdateError(UpdateFailure.WITHDRAWN)
            if parse_release_tag(content["tag_name"]) != version:
                raise UpdateError(UpdateFailure.UNEXPECTED)
            return Release(version, tuple(filter(None, map(_asset, content["assets"]))))
        except (LookupError, TypeError, AttributeError):
            raise UpdateError(UpdateFailure.UNEXPECTED) from None

    def _read(self, path: str) -> Any:
        """Return the content of a release, or None when there is none."""
        try:
            with urlopen(Request(f"{self._address}/{path}", headers=_HEADERS), timeout=self._timeout) as reply:
                return json.loads(reply.read())
        except (OSError, HTTPException, ValueError) as error:
            reason = request_failure(error)
            if isinstance(error, HTTPError) and error.code == 404:
                return None
        raise UpdateError(reason)
