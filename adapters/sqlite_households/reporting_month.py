"""Household reporting dates, durable openings, and offset settings."""
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from core.households import (
    HouseholdConflictError,
    HouseholdError,
    next_month,
    resolve_effective,
)

from .accounts import supplier_for_account
from .availability import service_collecting
from .records import read_histories, require_household_status
from .transactions import HouseholdTransactions


def earliest_desktop_month(desktop_clock: Callable[[], date] | None) -> str | None:
    if desktop_clock is None:
        return None
    today = desktop_clock()
    return (today.replace(day=1) - timedelta(days=1)).isoformat()[:7]


@dataclass(frozen=True)
class ReportingOffset:
    days: int | None
    revision: int


@dataclass(frozen=True)
class ReportingMonth:
    month: str
    today: date
    service_dates: dict[str, date]
    stream_dates: dict[str, date]
    opening_date: date

    def service_eligible(self, service_id: str) -> bool:
        opening = self.service_dates.get(service_id)
        return opening is not None and self.today >= opening

    def stream_eligible(self, stream_id: str) -> bool:
        opening = self.stream_dates.get(stream_id)
        return opening is not None and self.today >= opening


def reporting_today(clock: Callable[[], date] | None) -> date:
    kyiv = ZoneInfo('Europe/Kyiv')
    now = clock() if clock is not None else datetime.now(kyiv)
    if isinstance(now, datetime):
        return (now.astimezone(kyiv) if now.tzinfo is not None else now).date()
    return now


def _shift(reference: date, days: int) -> date:
    try:
        return reference + timedelta(days=days)
    except OverflowError as error:
        raise HouseholdError('Зміщення виходить за межі календаря') from error


def _opening_ordinal(month: str, days: int) -> int:
    year, number = map(int, month.split('-'))
    if month == '9999-12':
        return date.max.toordinal() + 1 + days
    following = date(year + (number == 12), number % 12 + 1, 1)
    return following.toordinal() + days


def _opening_date(month: str, days: int) -> date:
    try:
        return date.fromordinal(_opening_ordinal(month, days))
    except (ValueError, OverflowError) as error:
        raise HouseholdError('Зміщення виходить за межі календаря') from error


def _month_offsets(conn, home, month, services, default, overrides):
    result = {}
    for service in services:
        if service_collecting(conn, home, service, month):
            assignments, _ = read_histories(conn, home, service)
            assignment = resolve_effective(assignments, home, service, month)
            supplier_id = assignment.provider_id
            if assignment.submission_supplier_account_id is not None:
                supplier_id = supplier_for_account(conn, home, assignment.submission_supplier_account_id)
            result[service] = overrides.get(supplier_id, default)
    return result


def _offsets(conn):
    default = conn.execute('SELECT days FROM household_reporting_default').fetchone()[0]
    overrides = dict(conn.execute(
        'SELECT provider_id,days FROM household_reporting_overrides WHERE days IS NOT NULL',
    ))
    return default, overrides


def _latest_possible_month(today, days):
    limit = today.toordinal() - days
    if limit < date(1, 2, 1).toordinal():
        return None
    if limit > date.max.toordinal():
        return '9999-12'
    return _previous_month(date.fromordinal(limit).isoformat()[:7])


def _previous_month(month):
    return (date.fromisoformat(month + '-01') - timedelta(days=1)).isoformat()[:7]


def _latest_arrived(conn, home, today, services, inputs, overrides):
    default, assignments, activity, handoffs = inputs
    earliest = min((days for _, days in assignments if days is not None), default=default)
    month = _latest_possible_month(today, min(default, earliest))
    boundaries = {'0001-01'}
    for (_, effective, _, _, _, provider_cutoff, service_cutoff, _), _ in assignments:
        boundaries.update(filter(None, (effective, provider_cutoff, service_cutoff)))
    boundaries.update(effective for _, effective, _ in activity)
    boundaries.update(next_month(month) for _, month in handoffs if month != '9999-12')
    for boundary in sorted(boundaries, reverse=True):
        if month is None or month < boundary:
            continue
        offsets = _month_offsets(conn, home, month, services, default, overrides)
        latest = _latest_possible_month(today, min(offsets.values(), default=default))
        if latest is not None and latest >= boundary:
            return min(month, latest)
        if boundary != '0001-01':
            month = _previous_month(boundary)
    return None


def _services(conn, household):
    return tuple(row[0] for row in conn.execute(
        'SELECT service_id FROM household_services WHERE household_id=? ORDER BY service_id', (household,),
    ))


def _retain_opening(conn, household, month):
    if month is not None:
        conn.execute('''
            INSERT INTO household_reporting_openings VALUES (?,?)
            ON CONFLICT(household_id) DO UPDATE SET month=excluded.month
            WHERE excluded.month>household_reporting_openings.month
        ''', (household, month))


def _schedule_inputs(conn, home, default, overrides):
    assignment = tuple(tuple(row) for row in conn.execute('''
        SELECT a.service_id,a.effective_month,a.billing_method,s.catalog_service_id,
               coalesce(a.provider_id,p.supplier_id), pc.cutoff_month, sc.cutoff_month,
               coalesce(recipient.supplier_id,a.provider_id,p.supplier_id)
        FROM household_assignments a JOIN household_services s USING(household_id,service_id)
        JOIN household_accounts h ON h.household_id=a.household_id AND h.account_id=a.account_id
        LEFT JOIN metering_supplier_accounts p ON p.supplier_account_id=h.supplier_account_id
        LEFT JOIN metering_supplier_accounts recipient
          ON recipient.supplier_account_id=a.submission_supplier_account_id AND recipient.household_id=a.household_id
        LEFT JOIN utility_provider_services m ON m.provider_id=a.provider_id AND m.catalog_service_id=s.catalog_service_id
        LEFT JOIN utility_provider_cutoffs pc ON pc.provider_id=m.provider_id
        LEFT JOIN utility_provider_service_cutoffs sc ON sc.provider_id=m.provider_id AND sc.catalog_service_id=m.catalog_service_id
        WHERE a.household_id=? ORDER BY a.service_id,a.effective_month
    ''', (home,)))
    activity = tuple(tuple(row) for row in conn.execute('''
        SELECT service_id,effective_month,active FROM household_activity
        WHERE household_id=? ORDER BY service_id,effective_month
    ''', (home,)))
    handoffs = tuple(tuple(row) for row in conn.execute('''
        SELECT retiring_service_id,month FROM household_provider_handoffs
        WHERE household_id=? ORDER BY retiring_service_id
    ''', (home,)))
    return default, tuple((row, overrides.get(row[7])) for row in assignment), activity, handoffs


def reporting_schedules(conn, today):
    default, overrides = _offsets(conn)
    schedules = {}
    for (home,) in conn.execute('SELECT household_id FROM metering_households'):
        inputs = _schedule_inputs(conn, home, default, overrides)
        schedules[home] = inputs, _latest_arrived(conn, home, today, _services(conn, home), inputs, overrides)
    return schedules


def retain_reporting_schedule_changes(conn, today, before):
    default, overrides = _offsets(conn)
    for home, (inputs, month) in reporting_schedules(conn, today).items():
        previous = before.get(home)
        if previous is not None and previous[0] != inputs:
            _retain_opening(conn, home, previous[1])
            _retain_opening(conn, home, month)
            opening = conn.execute(
                'SELECT month FROM household_reporting_openings WHERE household_id=?', (home,),
            ).fetchone()
            if opening is not None:
                retained = opening[0]
                offsets = _month_offsets(conn, home, retained, _services(conn, home), default, overrides)
                for days in set(offsets.values()) or {default}:
                    _opening_date(retained, days)


class ReportingOperations(HouseholdTransactions):
    def reporting_month(self, household_id: str) -> ReportingMonth:
        with self.transaction(write=True) as conn:
            return self.reporting_month_in(conn, household_id)

    def reporting_month_in(self, conn: sqlite3.Connection, household_id: str) -> ReportingMonth:
        from .collection import period_services
        require_household_status(conn, household_id, archived=False)
        today = reporting_today(self._desktop_clock)
        default, overrides = _offsets(conn)
        services = _services(conn, household_id)
        inputs = _schedule_inputs(conn, household_id, default, overrides)
        arrived = _latest_arrived(conn, household_id, today, services, inputs, overrides)
        if arrived is not None:
            _retain_opening(conn, household_id, arrived)
        row = conn.execute(
            'SELECT month FROM household_reporting_openings WHERE household_id=?', (household_id,),
        ).fetchone()
        if row is None:
            raise HouseholdError('Місяць для подання показників ще не відкрився')
        month = row[0]
        offsets = _month_offsets(conn, household_id, month, services, default, overrides)
        service_dates = {service: _opening_date(month, days) for service, days in offsets.items()}
        stream_dates = {}
        for service in period_services(conn, household_id, month):
            opening = service_dates[service.service.service_id]
            for binding in service.bindings:
                stream = binding.stream_id
                stream_dates[stream] = min(stream_dates.get(stream, opening), opening)
        opening = min(service_dates.values()) if service_dates else _opening_date(month, default)
        return ReportingMonth(month, today, service_dates, stream_dates, opening)

    @staticmethod
    def _reporting_offset(conn, provider_id: str | None) -> ReportingOffset:
        if provider_id is None:
            row = conn.execute('SELECT days,revision FROM household_reporting_default').fetchone()
        else:
            row = conn.execute('''
                SELECT o.days,coalesce(o.revision,0) FROM metering_suppliers p
                LEFT JOIN household_reporting_overrides o ON o.provider_id=p.supplier_id
                WHERE p.supplier_id=?
            ''', (provider_id,)).fetchone()
        if row is None:
            raise HouseholdError('Постачальника не знайдено')
        return ReportingOffset(*row)

    def reporting_offset(self, provider_id: str | None = None) -> ReportingOffset:
        with self.transaction() as conn:
            return self._reporting_offset(conn, provider_id)

    def save_reporting_offset(
        self, days: int | None, expected_revision: int, *, provider_id: str | None = None,
    ) -> ReportingOffset:
        if (days is None and provider_id is None) or (days is not None and type(days) is not int):
            raise HouseholdError('Вкажіть цілу кількість днів')
        with self.transaction(write=True) as conn:
            current = self._reporting_offset(conn, provider_id)
            if type(expected_revision) is not int or current.revision != expected_revision:
                raise HouseholdConflictError('Налаштування змінилися. Відкрийте форму знову')
            if days is not None:
                today = reporting_today(self._desktop_clock)
                _shift(today.replace(day=1), days)
                if _latest_possible_month(today, days) is None:
                    raise HouseholdError('Зміщення виходить за межі календаря')
            if days == current.days:
                return current
            updated = ReportingOffset(days, current.revision + 1)
            if provider_id is None:
                conn.execute('UPDATE household_reporting_default SET days=?,revision=?', (days, updated.revision))
            else:
                conn.execute('''
                    INSERT INTO household_reporting_overrides VALUES (?,?,?)
                    ON CONFLICT(provider_id) DO UPDATE SET days=excluded.days,revision=excluded.revision
                ''', (provider_id, days, updated.revision))
            return updated
