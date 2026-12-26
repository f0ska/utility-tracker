"""Published releases of the program on GitHub, read without an account."""

import json
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from application.updates import (
    UpdateError,
    UpdateFailure,
    Version,
    parse_release_tag,
)

# The only place that names the source of updates; nothing outside the code changes it.
RELEASES_API = "https://api.github.com/repos/f0ska/utility-tracker/releases"
# GitHub refuses requests without a program name; the version of the user's build is not sent.
_HEADERS = {
    "Accept": "application/vnd.github+json",
    "User-Agent": "UtilityTracker",
    "X-GitHub-Api-Version": "2022-11-28",
}


class GitHubReleases:
    def __init__(self, address: str = RELEASES_API, *, timeout: float = 30):
        self._address = address
        self._timeout = timeout

    def latest(self) -> Version | None:
        """Return the version of the release marked as latest, which is never a draft or prerelease.

        None means that nothing is published, or that its tag is not a version.
        """
        reason = UpdateFailure.UNEXPECTED
        try:
            with urlopen(Request(f"{self._address}/latest", headers=_HEADERS), timeout=self._timeout) as reply:
                return parse_release_tag(json.loads(reply.read())["tag_name"])
        except HTTPError as error:
            error.close()
            if error.code == 404:
                return None
            if error.code in (403, 429) or error.code >= 500:
                reason = UpdateFailure.SERVICE_BUSY
        except (OSError, HTTPException):
            reason = UpdateFailure.NETWORK
        except (ValueError, LookupError, TypeError, AttributeError):
            pass
        raise UpdateError(reason)
