"""Stored household facts that no screen shows in this form."""
from typing import Any
from uuid import uuid4

from adapters.household_ledger import HouseholdLedger
from adapters.household_metering import HouseholdMetering
from core.metering import MeasurementChannel, MeasurementStream


def streams(workflow: Any):
    return HouseholdMetering(workflow.household.storage).list_streams(workflow.context.household_id)


def add_stream(workflow: Any, channels: tuple[MeasurementChannel, ...]):
    return HouseholdMetering(workflow.household.storage).create_stream(
        MeasurementStream(uuid4().hex, workflow.context.household_id, channels))


def payments(workflow: Any, account_id: str):
    return HouseholdLedger(workflow.household.storage, workflow.context.household_id).list_payments(account_id)


def adjustments(workflow: Any, account_id: str):
    return HouseholdLedger(workflow.household.storage, workflow.context.household_id).list_adjustments(account_id)
