import db
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo
from adapters.normalized_periods import NormalizedPeriodReader
from adapters.account_settlement import SQLiteAccountSettlementReader
from adapters.normalized_tariff_workflow import SQLiteNormalizedTariffWorkflow
from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow
from adapters.period_editor import SQLitePeriodEditor
from adapters.sqlite_defaults import SQLiteQuantityDefaults
from adapters.sqlite_accounts import SQLiteAccounts
from adapters.sqlite_account_ledger import SQLiteAccountLedger
from adapters.tariff_settings import SQLiteTariffSettingsReader
from adapters.excel_export import build_periods_workbook
from application.desktop_workflow import DesktopWorkflow


@dataclass(frozen=True)
class DesktopApplication:
    workflows: DesktopWorkflow


def kyiv_clock():
    return datetime.now(ZoneInfo("Europe/Kyiv"))


def build_desktop_workflow(
    connection_factory=None, clock=kyiv_clock,
    export_builder=build_periods_workbook,
):
    if connection_factory is None:
        db.init_db()
        connection_factory = db.get_connection
    return DesktopWorkflow(
        period_reader=NormalizedPeriodReader(connection_factory),
        period_editor=SQLitePeriodEditor(connection_factory),
        period_workflow=SQLiteNormalizedPeriodWorkflow(connection_factory),
        tariff_settings=SQLiteTariffSettingsReader(connection_factory),
        tariff_workflow=SQLiteNormalizedTariffWorkflow(connection_factory),
        quantity_defaults=SQLiteQuantityDefaults(connection_factory),
        accounts=SQLiteAccounts(connection_factory),
        settlement_reader=SQLiteAccountSettlementReader(connection_factory),
        account_ledger=SQLiteAccountLedger(connection_factory),
        export_builder=export_builder,
        clock=clock,
    )


def build_desktop_application(connection_factory=None, clock=kyiv_clock):
    if connection_factory is None:
        db.init_db()
        connection_factory = db.get_connection
    period_reader = NormalizedPeriodReader(connection_factory)
    period_editor = SQLitePeriodEditor(connection_factory)
    period_workflow = SQLiteNormalizedPeriodWorkflow(connection_factory)
    tariff_settings = SQLiteTariffSettingsReader(connection_factory)
    tariff_workflow = SQLiteNormalizedTariffWorkflow(connection_factory)
    quantity_defaults = SQLiteQuantityDefaults(connection_factory)
    accounts = SQLiteAccounts(connection_factory)
    settlement_reader = SQLiteAccountSettlementReader(connection_factory)
    account_ledger = SQLiteAccountLedger(connection_factory)
    workflows = DesktopWorkflow(
        period_reader=period_reader,
        period_editor=period_editor,
        period_workflow=period_workflow,
        tariff_settings=tariff_settings,
        tariff_workflow=tariff_workflow,
        quantity_defaults=quantity_defaults,
        accounts=accounts,
        settlement_reader=settlement_reader,
        account_ledger=account_ledger,
        export_builder=build_periods_workbook,
        clock=clock,
    )
    return DesktopApplication(workflows)
