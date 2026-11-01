"""Create an isolated legacy database from a completed household migration."""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

from adapters.legacy_recovery import recover_legacy_database


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--destination', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = recover_legacy_database(args.source, args.destination)
    except (ValueError, OSError, sqlite3.Error) as error:
        print(f'Recovery failed: {error}', file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
