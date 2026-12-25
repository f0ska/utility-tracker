"""Copy the working database to the user data directory and select the copy."""
import argparse
import sys

from adapters.sqlite_backups import SQLiteBackups
from application.backups import BackupError
from db_location import existing_old_database
from paths import default_database_path


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    target = default_database_path()
    try:
        relocated = SQLiteBackups().relocate_default(existing_old_database(), target)
    except (BackupError, OSError, ValueError) as error:
        print(f"Перенесення не виконано. {error}", file=sys.stderr)
        return 1
    if relocated is None:
        print(f"Переносити нічого. Робоче розташування бази: {target}")
    else:
        print(f"Робоча база тепер тут: {target}\nПопередній файл залишився без змін.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
