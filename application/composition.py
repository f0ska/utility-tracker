import db
from datetime import datetime
from zoneinfo import ZoneInfo
from adapters.normalized_periods import NormalizedPeriodReader
from adapters.normalized_tariff_workflow import SQLiteNormalizedTariffWorkflow
from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow
from adapters.period_editor import SQLitePeriodEditor
from adapters.sqlite_defaults import SQLiteQuantityDefaults
from adapters.sqlite_accounts import SQLiteAccounts
from adapters.tariff_settings import SQLiteTariffSettingsReader
from application.services import ApplicationServices


def kyiv_clock():
    return datetime.now(ZoneInfo("Europe/Kyiv"))


def build_application_services(connection_factory=None, clock=kyiv_clock):
    """The shared composition root for desktop UI adapters."""
    if connection_factory is None:
        db.init_db()
        connection_factory = db.get_connection
    return ApplicationServices(
        period_reader=NormalizedPeriodReader(connection_factory),
        period_editor=SQLitePeriodEditor(connection_factory),
        period_workflow=SQLiteNormalizedPeriodWorkflow(connection_factory),
        tariff_settings=SQLiteTariffSettingsReader(connection_factory),
        tariff_workflow=SQLiteNormalizedTariffWorkflow(connection_factory),
        quantity_defaults=SQLiteQuantityDefaults(connection_factory),
        accounts=SQLiteAccounts(connection_factory),
        clock=clock,
    )
