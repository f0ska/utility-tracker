import db
from core.accounts import AccountSetting


class SQLiteAccounts:
    """Catalog-driven account projection and atomic update adapter."""

    def __init__(self, connection_factory=db.get_connection):
        self.connection_factory = connection_factory

    def list(self):
        with self.connection_factory() as conn:
            rows = conn.execute("""
                SELECT s.account_key, MIN(s.sort_order) AS first_order,
                       GROUP_CONCAT(s.title, ' / ') AS titles,
                       COALESCE(a.account_number, '') AS account_number
                FROM utility_services s
                LEFT JOIN accounts a ON a.service_name = s.account_key
                WHERE s.active = 1
                GROUP BY s.account_key, a.account_number
                ORDER BY first_order, s.account_key
            """).fetchall()
            return tuple(AccountSetting(
                row["account_key"], row["titles"], row["account_number"]
            ) for row in rows)

    def save(self, updates, expected_values=None):
        updates = tuple(updates)
        expected_values = expected_values or {}
        keys = [update.key for update in updates]
        if len(keys) != len(set(keys)):
            raise ValueError("Account updates must be unique")
        with self.connection_factory() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                active_keys = {
                    row[0] for row in conn.execute(
                        "SELECT DISTINCT account_key FROM utility_services WHERE active = 1"
                    )
                }
                for update in updates:
                    if update.key not in active_keys:
                        raise ValueError(f"Unknown active account: {update.key}")
                    if update.key in expected_values:
                        row = conn.execute(
                            "SELECT account_number FROM accounts "
                            "WHERE service_name = ?",
                            (update.key,),
                        ).fetchone()
                        current = row["account_number"] if row else ""
                        if current != expected_values[update.key]:
                            raise ValueError(
                                "Account changed since the form was opened"
                            )
                    conn.execute("""
                        INSERT INTO accounts(service_name, account_number, updated_at)
                        VALUES (?, ?, CURRENT_TIMESTAMP)
                        ON CONFLICT(service_name) DO UPDATE SET
                            account_number = excluded.account_number,
                            updated_at = CURRENT_TIMESTAMP
                    """, (update.key, update.account_number.strip()))
                conn.commit()
            except Exception:
                conn.rollback()
                raise
