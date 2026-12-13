"""Read stable SQLite row populations and encode migration identities."""
from adapters.household_migration.encoding import encode_json
from core.household_migration.encoding import canonical_value


def quote_identifier(name):
    return '"' + name.replace('"', '""') + '"'


def read_rows(conn, name):
    pk = tuple(r[1] for r in sorted(conn.execute(f'PRAGMA table_info({quote_identifier(name)})'), key=lambda r: r[5]) if r[5])
    # Rowid distinguishes supported compatibility tables without declared PKs.
    order = ','.join(map(quote_identifier, pk)) if pk else 'rowid'
    return pk, tuple(dict(r) for r in conn.execute(f'SELECT * FROM {quote_identifier(name)} ORDER BY {order}'))


def encode_primary_key(row, columns):
    return encode_json(canonical_value(tuple(row[c] for c in columns)))


def table_payload(rows):
    return tuple(tuple(row.values()) for row in rows)


def schema_version(conn, table):
    rows = tuple(r[0] for r in conn.execute(f'SELECT version FROM {table}'))
    return rows[0] if len(rows) == 1 else -1
