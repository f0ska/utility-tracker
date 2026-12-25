"""Database copies and their folder on Google Drive."""

import json
from datetime import datetime
from hashlib import sha256
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

from application.backups import BackupContent
from application.drive_copies import (
    Cancelled,
    DriveCopy,
    DriveError,
    DriveFailure,
    backup_month,
)

from .authorization import GoogleAuthorization
from .transport import Endpoints, Response, Transport

_FOLDER_NAME = "Комуналка"
_FOLDER_TYPE = "application/vnd.google-apps.folder"
_COPY_TYPE = "application/vnd.sqlite3"

# Files are found by these private properties, never by name or folder.
_KIND = "utilitytrackerKind"
_WORKSPACE = "utilitytrackerWorkspace"
_DATE = "utilitytrackerDate"
_COPY = "copy"
_FOLDER = "folder"


def _copy_properties(workspace: str, content: BackupContent) -> dict[str, str]:
    return {_KIND: _COPY, _WORKSPACE: workspace, _DATE: content.date.isoformat()}


def _parse_copy(file: dict) -> DriveCopy | None:
    try:
        properties = file["appProperties"]
        date = datetime.fromisoformat(properties[_DATE])
        if date.tzinfo is None:
            return None
        return DriveCopy(
            file["id"], properties[_WORKSPACE], date, int(file["size"]), file.get("sha256Checksum"),
            datetime.fromisoformat(file["modifiedTime"]).astimezone(ZoneInfo("Europe/Kyiv")),
        )
    except (LookupError, TypeError, ValueError):
        return None


class DriveFiles:
    def __init__(
        self, authorization: GoogleAuthorization, endpoints: Endpoints, transport: Transport,
    ):
        self._authorization = authorization
        self._endpoints = endpoints
        self._transport = transport

    def list_copies(self, workspace: str, cancelled: Cancelled) -> list[DriveCopy]:
        files = self._list(
            workspace, _COPY, "id,appProperties,size,sha256Checksum,modifiedTime", cancelled,
        )
        return [copy for file in files if (copy := _parse_copy(file)) is not None]

    def create_copy(self, workspace: str, content: BackupContent, cancelled: Cancelled) -> None:
        self._upload(workspace, "POST", self._endpoints.uploads, {
            "name": f"{_FOLDER_NAME} {backup_month(content.date)}.sqlite3",
            "mimeType": _COPY_TYPE,
            "parents": [self._folder(workspace, cancelled)],
            "appProperties": _copy_properties(workspace, content),
        }, content.content, cancelled)

    def replace_copy(
        self, workspace: str, copy: DriveCopy, content: BackupContent, cancelled: Cancelled,
    ) -> None:
        self._upload(workspace, "PATCH", f"{self._endpoints.uploads}/{copy.id}", {
            "appProperties": _copy_properties(workspace, content),
        }, content.content, cancelled)

    def trash_copy(self, workspace: str, copy: DriveCopy, cancelled: Cancelled) -> None:
        self._request(
            workspace, "PATCH", f"{self._endpoints.files}/{copy.id}?fields=id", cancelled,
            metadata={"trashed": True},
        )

    def download_copy(self, workspace: str, copy: DriveCopy, cancelled: Cancelled) -> bytes:
        content = self._request(
            workspace, "GET", f"{self._endpoints.files}/{copy.id}?alt=media", cancelled,
            missing=DriveFailure.COPY_CHANGED,
        ).body
        if sha256(content).hexdigest() != copy.digest:
            raise DriveError(DriveFailure.COPY_CHANGED)
        return content

    def _folder(self, workspace: str, cancelled: Cancelled) -> str:
        """Return the oldest marked folder, or create one."""
        for file in self._list(workspace, _FOLDER, "id", cancelled):
            return file["id"]
        response = self._request(
            workspace, "POST", f"{self._endpoints.files}?fields=id", cancelled,
            metadata={
                "name": _FOLDER_NAME, "mimeType": _FOLDER_TYPE, "appProperties": {_KIND: _FOLDER},
            },
            repeatable=False,
        )
        return response.json()["id"]

    def _list(
        self, workspace: str, kind: str, fields: str, cancelled: Cancelled,
    ) -> list[dict]:
        """List untrashed files of one kind from every result page, oldest first."""
        files: list[dict] = []
        parameters = {
            "q": f"appProperties has {{ key='{_KIND}' and value='{kind}' }} and trashed=false",
            "orderBy": "createdTime",
            "fields": f"nextPageToken,files({fields})",
            "pageSize": "1000",
        }
        while True:
            page = self._request(
                workspace, "GET", f"{self._endpoints.files}?{urlencode(parameters)}", cancelled,
            ).json()
            files.extend(page.get("files", ()))
            following = page.get("nextPageToken")
            if following is None:
                return files
            parameters["pageToken"] = following

    def _request(
        self, workspace: str, method: str, url: str, cancelled: Cancelled, *,
        metadata: dict | None = None, repeatable: bool = True,
        missing: DriveFailure = DriveFailure.REJECTED,
    ) -> Response:
        return self._transport.retrying(lambda: self._attempt(
            workspace, method, url, cancelled, repeatable=repeatable, missing=missing,
            body=json.dumps(metadata).encode() if metadata is not None else None,
        ), cancelled)

    def _upload(
        self, workspace: str, method: str, url: str, metadata: dict, content: bytes,
        cancelled: Cancelled,
    ) -> None:
        """Send metadata and content in one resumable session with a single PUT.

        A new file whose outcome is unknown is left for a later pass to find.
        """
        def upload() -> None:
            started = self._attempt(
                workspace, method, f"{url}?uploadType=resumable&fields=id", cancelled,
                body=json.dumps(metadata).encode(),
                headers={
                    "X-Upload-Content-Type": _COPY_TYPE,
                    "X-Upload-Content-Length": str(len(content)),
                },
            )
            session = started.headers.get("Location") or ""
            if urlsplit(session)[:2] != urlsplit(url)[:2]:
                raise DriveError(DriveFailure.UNEXPECTED)
            self._attempt(
                workspace, "PUT", session, cancelled, body=content,
                headers={"Content-Type": _COPY_TYPE}, repeatable=method != "POST",
            )

        self._transport.retrying(upload, cancelled)

    def _attempt(
        self, workspace: str, method: str, url: str, cancelled: Cancelled, *,
        body: bytes | None = None, headers: dict[str, str] | None = None, repeatable: bool = True,
        missing: DriveFailure = DriveFailure.REJECTED,
    ) -> Response:
        """Send one authorized request, renewing a refused access token once.

        missing is the reason reported when Drive does not find the file.
        """
        for renew in (False, True):
            token = self._authorization.access_token(workspace, cancelled, renew=renew)
            response = self._transport.attempt(
                method, url, cancelled, body=body, repeatable=repeatable,
                headers={
                    "Content-Type": "application/json; charset=UTF-8", **(headers or {}),
                    "Authorization": f"Bearer {token}",
                },
            )
            if response.status != 401:
                break
        else:
            raise DriveError(DriveFailure.ACCESS_LOST)
        if response.status == 404:
            raise DriveError(missing)
        if not response.ok:
            full = response.error_code() == "storageQuotaExceeded"
            raise DriveError(DriveFailure.DRIVE_FULL if full else DriveFailure.REJECTED)
        return response
