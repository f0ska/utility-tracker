"""Workspace selection and household archive, restoration and deletion."""
import sqlite3
from datetime import date
from uuid import uuid4

from adapters.sqlite_metering import SQLiteMetering
from core.households import (
    HouseholdArchiveError,
    HouseholdConflictError,
    HouseholdContext,
    HouseholdError,
    PendingFinalReading,
)
from core.metering_records import (
    Household,
    HouseholdManagementRow,
    StreamSnapshot,
)

from .collection import (
    pending_final_reading,
    pending_final_readings,
    subscription_streams,
)
from .records import require_household_status, required_name, retired_provider_interval
from .transactions import HouseholdTransactions


class WorkspaceOperations(HouseholdTransactions):
    def workspace_context(self) -> HouseholdContext:
        with self.transaction() as conn:
            row = conn.execute(
                'SELECT s.household_id FROM household_workspace_state s '
                "JOIN metering_households h USING(household_id) "
                "LEFT JOIN household_archive_status a USING(household_id) "
                "WHERE s.singleton=1 AND s.workspace_kind='household' AND a.household_id IS NULL"
            ).fetchone()
            return HouseholdContext('neutral', None, 0) if row is None else HouseholdContext('household', row[0], 0)

    def save_workspace(self, context: HouseholdContext) -> None:
        if context.household_id is None:
            raise HouseholdError('Invalid workspace')
        with self.transaction(write=True) as conn:
            require_household_status(conn, context.household_id, archived=False)
            conn.execute('INSERT INTO household_workspace_state(singleton,workspace_kind,household_id) VALUES (1,\'household\',?) ON CONFLICT(singleton) DO UPDATE SET workspace_kind=excluded.workspace_kind,household_id=excluded.household_id', (context.household_id,))

    def list_households(self) -> tuple[Household, ...]:
        with self.transaction() as conn:
            return tuple(Household(*r) for r in conn.execute('SELECT household_id,name,address FROM metering_households ORDER BY name,household_id'))

    def list_household_management(self) -> tuple[HouseholdManagementRow, ...]:
        with self.transaction() as conn:
            rows = conn.execute(
                'SELECT h.household_id,h.name,h.address,a.household_id IS NOT NULL '
                'FROM metering_households h LEFT JOIN household_archive_status a USING(household_id) '
                'ORDER BY h.name,h.household_id'
            )
            return tuple(HouseholdManagementRow(row[0], row[1], row[2], bool(row[3])) for row in rows)

    @staticmethod
    def _clear_household_workspace(conn: sqlite3.Connection, household_id: str) -> None:
        conn.execute(
            "DELETE FROM household_workspace_state WHERE household_id=?",
            (household_id,),
        )

    def _assert_archivable(self, conn, household_id):
        month = (self._desktop_clock or date.today)().isoformat()[:7]
        services = tuple(conn.execute(
            'SELECT service_id,title FROM household_services WHERE household_id=? ORDER BY sort_order,service_id',
            (household_id,),
        ))
        for service, title in services:
            if retired_provider_interval(conn, household_id, service, month):
                continue
            current = conn.execute(
                'SELECT active FROM household_activity WHERE household_id=? AND service_id=? '
                'AND effective_month<=? ORDER BY effective_month DESC LIMIT 1',
                (household_id, service, month),
            ).fetchone()
            future = conn.execute(
                'SELECT 1 FROM household_activity WHERE household_id=? AND service_id=? AND effective_month>? AND active=1',
                (household_id, service, month),
            ).fetchone()
            if (current is not None and current[0]) or future is not None:
                raise HouseholdArchiveError(f'Спочатку припиніть активну або заплановану послугу «{title}»', household_id)
        streams = {stream for service, _ in services for stream in subscription_streams(conn, household_id, service)}
        for stream in sorted(streams):
            pending = next(iter(pending_final_readings(
                self._desktop_clock, conn, SQLiteMetering._load(conn, stream), include_closed=True,
            )), None)
            if pending is None:
                continue
            label = conn.execute('SELECT name FROM utility_meter_metadata WHERE stream_id=?', (stream,)).fetchone()
            raise HouseholdArchiveError(
                f'Завершіть облік за {pending.month} для лічильника «{label[0] if label and label[0] else stream}»',
                household_id, final_month=pending.month, actionable_month=pending.month if pending.actionable else None,
                pending=pending,
            )

    def validate_archive_final_reading(self, pending: PendingFinalReading) -> None:
        with self.transaction() as conn:
            require_household_status(conn, pending.household_id, archived=False)
            try:
                self._assert_archivable(conn, pending.household_id)
            except HouseholdArchiveError as error:
                if pending.actionable and error.pending == pending:
                    return
            raise HouseholdConflictError('Стан обліку змінився. Відкрийте підтвердження знову')

    def archive_household(self, household_id: str) -> None:
        with self.transaction(write=True) as conn:
            require_household_status(conn, household_id, archived=False)
            self._assert_archivable(conn, household_id)
            conn.execute('INSERT INTO household_archive_status VALUES (?)', (household_id,))
            self._clear_household_workspace(conn, household_id)

    def restore_household(self, household_id: str) -> None:
        with self.transaction(write=True) as conn:
            require_household_status(conn, household_id, archived=True)
            conn.execute('DELETE FROM household_archive_status WHERE household_id=?', (household_id,))

    def delete_household(self, household_id: str) -> None:
        with self.transaction(write=True) as conn:
            require_household_status(conn, household_id)
            self._clear_household_workspace(conn, household_id)
            conn.execute('DELETE FROM household_archive_status WHERE household_id=?', (household_id,))
            try:
                conn.execute('DELETE FROM metering_households WHERE household_id=?', (household_id,))
            except sqlite3.IntegrityError as error:
                if error.sqlite_errorcode != sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY:
                    raise
                raise HouseholdError('Оселю з пов’язаними даними можна архівувати') from error

    def create_household(self, name: str, address: str | None = None) -> Household:
        record = Household(uuid4().hex, required_name(name), address)
        with self.transaction(write=True) as conn:
            conn.execute('INSERT INTO metering_households VALUES (?,?,?)', (record.household_id, record.name, record.address))
        return record

    def pending_final_reading(
        self, conn: sqlite3.Connection, snapshot: StreamSnapshot, *, include_closed: bool = False,
        episode_id: str | None = None,
    ) -> PendingFinalReading | None:
        return pending_final_reading(self._desktop_clock, conn, snapshot, include_closed=include_closed, episode_id=episode_id)
