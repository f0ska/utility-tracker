import os
import tempfile
from pathlib import Path

from application.desktop_contract import ExportArtifact


def normalize_xlsx_path(destination: str) -> str:
    if destination.lower().endswith(".xlsx"):
        return destination
    return f"{destination}.xlsx"


def save_export_atomically(
    artifact: ExportArtifact,
    destination: str,
) -> None:
    target = Path(destination)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.stem}-",
        suffix=".xlsx",
        dir=target.parent,
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        artifact.workbook.save(temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
