"""The file with the time and the result of the last check for a newer version."""

import json
import os
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from application.updates import UpdateRecord, parse_version


def _encode(record: UpdateRecord) -> bytes:
    return json.dumps({
        "last_check": record.last_check.isoformat() if record.last_check is not None else None,
        "found": str(record.found) if record.found is not None else None,
    }).encode()


def _decode(content: bytes) -> UpdateRecord:
    data = json.loads(content)
    time, found = data["last_check"], data["found"]
    last_check = datetime.fromisoformat(time) if time is not None else None
    if last_check is not None and last_check.tzinfo is None:
        raise ValueError("The time of the check has no time zone")
    version = parse_version(found) if found is not None else None
    if found is not None and version is None:
        raise ValueError("The found version is malformed")
    return UpdateRecord(last_check, version)


class UpdateRecordFile:
    def __init__(self, path: Path):
        self._path = path

    def read(self) -> UpdateRecord:
        try:
            return _decode(self._path.read_bytes())
        except (OSError, ValueError, LookupError, TypeError, AttributeError):
            return UpdateRecord()

    def write(self, record: UpdateRecord) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self._path.parent, prefix=".updates-", delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(_encode(record))
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                os.replace(temporary, self._path)
            finally:
                # Windows cannot remove an open file.
                stream.close()
                temporary.unlink(missing_ok=True)
