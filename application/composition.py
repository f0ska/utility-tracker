from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from adapters.excel_export import build_periods_workbook
from adapters.normalized_periods import NormalizedPeriodReader
from adapters.normalized_tariff_workflow import SQLiteNormalizedTariffWorkflow
from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow
from adapters.period_editor import SQLitePeriodEditor
from adapters.sqlite_account_ledger import SQLiteAccountLedger
from adapters.sqlite_accounts import SQLiteAccounts
from adapters.sqlite_defaults import SQLiteQuantityDefaults
from adapters.sqlite_metering import SQLiteMetering
from adapters.tariff_settings import SQLiteTariffSettingsReader
from application.desktop_interfaces import DesktopWorkflows
from application.desktop_metering_workflow import DesktopMeteringWorkflow
from application.desktop_workflow import DesktopWorkflow


@dataclass(frozen=True)
class DesktopApplication:
    workflows: DesktopWorkflows


def kyiv_clock() -> datetime:
    return datetime.now(ZoneInfo("Europe/Kyiv"))


def build_desktop_workflow(
    connection_factory=None, clock=kyiv_clock,
    export_builder=build_periods_workbook,
    database=None,
) -> DesktopWorkflow:
    if connection_factory is None:
        import db
        initialization_now = clock()
        db.init_db(database, now=initialization_now)
        connection_factory = db.connection_factory(database)
    metering = SQLiteMetering(connection_factory)
    metering.initialize()
    return DesktopWorkflow(
        metering=DesktopMeteringWorkflow(metering, clock),
        period_reader=NormalizedPeriodReader(connection_factory),
        period_editor=SQLitePeriodEditor(connection_factory, clock),
        period_workflow=SQLiteNormalizedPeriodWorkflow(connection_factory, clock),
        tariff_settings=SQLiteTariffSettingsReader(connection_factory),
        tariff_workflow=SQLiteNormalizedTariffWorkflow(connection_factory, clock),
        quantity_defaults=SQLiteQuantityDefaults(connection_factory),
        accounts=SQLiteAccounts(connection_factory),
        account_ledger=SQLiteAccountLedger(connection_factory),
        export_builder=export_builder,
        clock=clock,
    )


def build_desktop_application(
    connection_factory=None,
    clock=kyiv_clock,
    database=None,
) -> DesktopApplication:
    if connection_factory is None:
        import db
        initialization_now = clock()
        db.init_db(database, now=initialization_now)
        connection_factory = db.connection_factory(database)
    metering = SQLiteMetering(connection_factory)
    metering.initialize()
    period_reader = NormalizedPeriodReader(connection_factory)
    period_editor = SQLitePeriodEditor(connection_factory, clock)
    period_workflow = SQLiteNormalizedPeriodWorkflow(connection_factory, clock)
    tariff_settings = SQLiteTariffSettingsReader(connection_factory)
    tariff_workflow = SQLiteNormalizedTariffWorkflow(connection_factory, clock)
    quantity_defaults = SQLiteQuantityDefaults(connection_factory)
    accounts = SQLiteAccounts(connection_factory)
    account_ledger = SQLiteAccountLedger(connection_factory)
    workflows = DesktopWorkflow(
        metering=DesktopMeteringWorkflow(metering, clock),
        period_reader=period_reader,
        period_editor=period_editor,
        period_workflow=period_workflow,
        tariff_settings=tariff_settings,
        tariff_workflow=tariff_workflow,
        quantity_defaults=quantity_defaults,
        accounts=accounts,
        account_ledger=account_ledger,
        export_builder=build_periods_workbook,
        clock=clock,
    )
    return DesktopApplication(workflows)
