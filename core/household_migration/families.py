"""Storage families and their migration dispositions."""
from core.household_migration.records import MigrationError

HOUSEHOLD_ARCHIVE_TABLE = 'household_archive_status'
DISPLACED_ACCOUNT_TABLE = 'household_displaced_accounts'

METER_INSTALLATION_FAMILIES = ('household_meter_installations', 'household_manual_meter_bindings')
TERMINAL_SETTLEMENT_TABLE = 'household_terminal_settlements'
CLOSED_ACCOUNT_MONTH_TABLE = 'household_closed_account_months'
PARTIAL_PERIOD_TABLE = 'household_partial_periods'
RESOURCE_STOP_TABLE = 'household_resource_stops'
PROVIDER_HANDOFF_TABLE = 'household_provider_handoffs'
REPORTING_CALENDAR_FAMILIES = (
    'household_reporting_default', 'household_reporting_overrides', 'household_reporting_openings',
)
OPTIONAL_TARGET_FAMILIES = (
    *REPORTING_CALENDAR_FAMILIES,
    DISPLACED_ACCOUNT_TABLE, 'utility_catalogue_meters', *METER_INSTALLATION_FAMILIES, TERMINAL_SETTLEMENT_TABLE, PARTIAL_PERIOD_TABLE,
    RESOURCE_STOP_TABLE, PROVIDER_HANDOFF_TABLE, CLOSED_ACCOUNT_MONTH_TABLE,
)

SOURCE_FAMILIES = (
    'readings', 'tariffs', 'accounts', 'schema_migrations', 'normalized_state',
    'utility_services', 'meter_channels', 'tariff_components', 'tariff_rates',
    'quantity_defaults', 'periods', 'meter_readings', 'charge_quantities',
    'charges', 'charge_lines', 'account_payments', 'account_balance_adjustments',
    'account_payment_reversals', 'account_balance_adjustment_reversals',
    'charge_skips', 'charge_skip_reversals',
    'metering_households', 'metering_suppliers', 'metering_supplier_accounts',
    'metering_streams', 'metering_channels', 'metering_episodes',
    'metering_episode_values', 'metering_reading_months', 'metering_service_bindings',
    'metering_component_bindings', 'metering_activations', 'metering_legacy_channels',
    'metering_active_services', 'metering_charge_provenance', 'metering_schema_versions',
    'household_schema_versions', 'metering_write_scope', 'household_write_scope',
)


TARGET_FAMILIES = tuple('household_' + name for name in (
    'services', 'accounts', 'plans', 'plan_components', 'plan_rates', 'assignments',
    'activity', 'component_bindings', 'quantity_defaults', 'periods', 'charges',
    'charge_lines', 'charge_inputs', 'charge_provenance', 'payments', 'adjustments',
    'skips', 'payment_reversals', 'adjustment_reversals', 'skip_reversals', 'workspace_state', 'stream_collection',
))


MIGRATION_FAMILIES = tuple('household_migration_' + name for name in (
    'runs', 'source_rows', 'keys', 'households', 'streams', 'charge_facts'))


UTILITY_CONFIGURATION_FAMILIES = (
    'utility_configuration_schema_versions', 'utility_catalog_services', 'utility_provider_services', 'utility_service_types',
    'utility_provider_offerings', 'utility_plan_metadata', 'utility_plan_roles',
    'utility_connections', 'utility_agreements', 'utility_assignment_metadata',
    'utility_activity_metadata', 'utility_account_metadata', 'utility_meter_metadata',
    'utility_meter_capabilities', 'utility_measurement_bindings', 'utility_source_terms',
    'utility_compatibility_issues',
)


PROVIDER_AVAILABILITY_FAMILIES = ('utility_provider_cutoffs', 'utility_provider_service_cutoffs')


METADATA_FAMILIES = ('schema_migrations', 'normalized_state', 'metering_schema_versions',
                     'household_schema_versions', 'metering_write_scope', 'household_write_scope')


COPIED_FAMILIES = ('utility_services', 'tariff_components', 'tariff_rates', 'quantity_defaults',
                  'periods', 'charges', 'charge_lines', 'charge_quantities', 'account_payments',
                  'account_balance_adjustments', 'account_payment_reversals',
                  'account_balance_adjustment_reversals', 'charge_skips', 'charge_skip_reversals')


def family_disposition(name: str) -> str:
    if name in UTILITY_CONFIGURATION_FAMILIES or name in PROVIDER_AVAILABILITY_FAMILIES:
        return 'validate-existing-configuration'
    if name in METADATA_FAMILIES or name in MIGRATION_FAMILIES:
        return 'metadata'
    if name in COPIED_FAMILIES:
        return 'copy-compatible-and-retain-source'
    if name in SOURCE_FAMILIES:
        return 'retain-source'
    if name in TARGET_FAMILIES or name in OPTIONAL_TARGET_FAMILIES:
        return 'validate-existing-target'
    raise MigrationError(f'Unknown source family: {name}')
