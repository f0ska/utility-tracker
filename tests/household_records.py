"""Household records written or read directly in storage, because no screen offers them in this form."""
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import uuid4

from adapters.household_ledger import HouseholdLedger
from adapters.household_metering import HouseholdMetering
from adapters.sqlite_households import SQLiteHouseholds
from adapters.sqlite_metering import SQLiteMetering
from core.households import HouseholdService, next_month
from core.metering import MeasurementChannel, MeasurementStream
from core.metering_records import StreamSnapshot
from tests.metering_store import MeterStore


@dataclass(frozen=True)
class LedgerFact:
    fact_id: str
    month: str
    amount: Decimal
    paid_date: str | None = None
    source_month: str | None = None
    service_id: str | None = None
    reason: str | None = None


def list_streams(meters: HouseholdMetering, household_id: str) -> tuple[StreamSnapshot, ...]:
    with meters.households.transaction() as conn:
        return meters._streams(conn, household_id)


def create_stream(meters: HouseholdMetering, stream: MeasurementStream) -> StreamSnapshot:
    return MeterStore(meters.households.connection_factory).create_stream(stream)


def add_named_meter(
    meters: HouseholdMetering, stream: MeasurementStream, name: str, catalog_service_id: str | None = None,
) -> StreamSnapshot:
    """Add a named meter without a preset, under a chosen identity."""
    identity = stream.stream_id
    with meters.households.transaction(write=True) as conn:
        snapshot = SQLiteMetering._create_stream(conn, stream)
        if catalog_service_id is not None:
            conn.execute('INSERT INTO utility_catalogue_meters VALUES (?,?)', (identity, catalog_service_id))
        conn.execute("INSERT INTO utility_meter_metadata VALUES (?,?,NULL,?,'explicit',0)",
                     (identity, stream.household_id, name))
        conn.executemany('INSERT INTO utility_meter_capabilities VALUES (?,?,?)',
                         [(identity, channel.channel_id, channel.unit) for channel in stream.channels])
        return snapshot


def list_payments(ledger: HouseholdLedger, account_id: str) -> tuple[LedgerFact, ...]:
    with ledger.households.transaction() as conn:
        return tuple(LedgerFact(row['fact_id'], row['effective_month'], Decimal(row['amount']), row['paid_date'],
                                row['source_month'], row['source_service_id'])
                     for row in ledger._facts(conn, 'payment', account_id))


def disconnect_service(
    store: SQLiteHouseholds, household_id: str, service_id: str, final_month: str, *, expected_revision: int,
) -> HouseholdService:
    return store.set_activity(household_id, service_id, next_month(final_month), False,
                              expected_revision=expected_revision)


def streams(workflow: Any):
    return list_streams(HouseholdMetering(workflow.household.storage), workflow.context.household_id)


def add_stream(workflow: Any, channels: tuple[MeasurementChannel, ...]):
    return MeterStore(workflow.household.storage.connection_factory).create_stream(
        MeasurementStream(uuid4().hex, workflow.context.household_id, channels))


def payments(workflow: Any, account_id: str):
    return list_payments(HouseholdLedger(workflow.household.storage, workflow.context.household_id), account_id)


def adjustments(workflow: Any, account_id: str) -> tuple[LedgerFact, ...]:
    ledger = HouseholdLedger(workflow.household.storage, workflow.context.household_id)
    with ledger.households.transaction() as conn:
        return tuple(LedgerFact(row['fact_id'], row['effective_month'], Decimal(row['amount']), reason=row['reason'])
                     for row in ledger._facts(conn, 'adjustment', account_id))
