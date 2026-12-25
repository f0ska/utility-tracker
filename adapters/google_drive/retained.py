"""Direct reads of retained monthly files, outside the backup registry lock."""

import os
from hashlib import sha256

from application.backups import BackupContent, BackupEntry


def read_retained(entry: BackupEntry) -> BackupContent | None:
    """Read the file recorded by entry; retention may have removed or replaced it."""
    try:
        with entry.path.open("rb") as stream:
            info = os.fstat(stream.fileno())
            if (info.st_dev, info.st_ino) != entry.identity:
                return None
            return BackupContent(stream.read(), entry.date)
    except OSError:
        return None


def digest_retained(entry: BackupEntry) -> str | None:
    """Return the SHA-256 of a retained file in the form of Drive's sha256Checksum."""
    content = read_retained(entry)
    return None if content is None else sha256(content.content).hexdigest()
