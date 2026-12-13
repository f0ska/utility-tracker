"""Equivalence of immutable SQLite schema signatures."""
import re

from core.household_migration.records import SchemaSignature


def schema_equal(left: SchemaSignature, right: SchemaSignature) -> bool:
    def normalize(sql: str) -> str:
        return re.sub(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|`(?:``|[^`])*`|\[[^\]]*\]|\s+", lambda match: ' ' if match.group().isspace() else match.group(), sql).strip()
    return (normalize(left.table_definition) == normalize(right.table_definition)
            and left.columns == right.columns and set(left.foreign_keys) == set(right.foreign_keys)
            and {normalize(s) for s in left.indexes} == {normalize(s) for s in right.indexes}
            and {normalize(s) for s in left.guards} == {normalize(s) for s in right.guards})
