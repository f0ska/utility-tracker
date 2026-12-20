"""Independent manifest and finite-population policy checks."""
import json
import sqlite3
import tempfile
import unittest
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import db
import db_households
import db_metering
import db_utility_configuration
from core.household_migration import (
    HOUSEHOLD_ARCHIVE_TABLE,
    MIGRATION_FAMILIES,
    PROVIDER_AVAILABILITY_FAMILIES,
    SOURCE_FAMILIES,
    TARGET_FAMILIES,
    UTILITY_CONFIGURATION_FAMILIES,
    MigrationError,
    MigrationStreamSnapshot,
    SchemaSignature,
    SourceChannel,
    SourceComponent,
    SourceInventory,
    SourceService,
    TableInventory,
    TargetIdentity,
    canonical_digest,
    family_disposition,
    mapping_digest,
    parse_manifest,
    serialize_manifest,
    validate_manifest,
)
from core.household_migration.families import OPTIONAL_TARGET_FAMILIES


def raw_manifest() -> dict[str, Any]:
    return dict(version=1, migration_id='run', source_digest='a' * 64,
                cutover_month='2026-02', households=[dict(household_id='h', name='Home', address=None)],
                accounts=[dict(source_account_key='gas', household_id='h', account_id='a', title='Gas', supplier_account_id=None)],
                services=[dict(source_service_key='gas', household_id='h', service_id='s', preset_key='gas',
                               plan_id='p', title='Gas', cutover_active=True, submission_supplier_account_id=None,
                               component_map={'1': 'usage'})],
                streams=[dict(stream_id='stream', household_id='h', mode='new', channels={'10': 'main'},
                              meter_present=True, opening_values={'main': '0.00'}, baseline_confirmed=False)],
                empty_period_household_id='h', selected_household_id='h')


def inventory():
    signature = SchemaSignature((('id', 'TEXT', 1, None, 1),))
    names = SOURCE_FAMILIES + TARGET_FAMILIES + UTILITY_CONFIGURATION_FAMILIES
    return SourceInventory('a' * 64,
                           tuple(TableInventory(n, ('id',), 1 if n == 'utility_configuration_schema_versions' else 0, canonical_digest(((2,),)) if n == 'utility_configuration_schema_versions' else 'b' * 64, signature) for n in names),
                           tuple((n, signature) for n in names), 21, True, 2, 2,
                           services=(SourceService('gas', 'gas', 'calculated', 'metered',
                                                   (SourceComponent('1', 'metered', '', '10'),), ('10',), ('2026-01',)),),
                           channels=(SourceChannel('10', 'main', 'м³'),), financial_account_keys=('gas',))


class MigrationContractTests(unittest.TestCase):
    def codes(self, data=None, source=None):
        return {d.code for d in validate_manifest(parse_manifest(data or raw_manifest()), source or inventory())}

    def test_complete_mapping_and_immutable_roundtrip(self):
        manifest = parse_manifest(raw_manifest())
        self.assertEqual((), validate_manifest(manifest, inventory()))
        self.assertEqual(manifest, parse_manifest(serialize_manifest(manifest)))
        with self.assertRaises(FrozenInstanceError):
            setattr(manifest, 'version', 2)
        self.assertEqual('0.00', manifest.streams[0].opening_values[0][1])
        self.assertEqual(mapping_digest(manifest), mapping_digest(parse_manifest(serialize_manifest(manifest))))

    def test_incomplete_v3_never_previews_as_executable(self):
        data = raw_manifest()
        data.update(version=3, providers=[dict(provider_id='provider', name='Provider')],
                    supplier_accounts=[], catalog_services=[dict(catalog_service_id='catalog', title='Gas')],
                    provider_services=[dict(provider_id='provider', catalog_service_id='catalog')],
                    tariffs=[dict(plan_id='p', provider_id='provider', catalog_service_id='catalog',
                                  name='Gas', source_service_keys=['gas'], fixed_rates={})])
        data['services'][0].update(catalog_service_id='catalog', provider_id='provider',
                                   cutover_method='metered', cutover_plan_id='p')
        data['streams'][0]['display_name'] = 'Meter'
        manifest = parse_manifest(data)
        self.assertEqual(manifest, parse_manifest(serialize_manifest(manifest)))
        self.assertIn('supplier-account-reference', {item.code for item in validate_manifest(manifest, inventory())})

    def test_v3_shared_tariff_rejects_different_rate_schedules(self):
        data = raw_manifest()
        second = dict(data['services'][0], source_service_key='gas2', service_id='s2',
                      component_map={'2': 'usage'})
        data['services'].append(second)
        for service in data['services']:
            service.update(catalog_service_id='catalog', provider_id='provider',
                           cutover_method='metered', cutover_plan_id='p')
        data['streams'][0]['display_name'] = 'Meter'
        data.update(version=3, providers=[dict(provider_id='provider', name='Provider')],
                    supplier_accounts=[], catalog_services=[dict(catalog_service_id='catalog', title='Gas')],
                    provider_services=[dict(provider_id='provider', catalog_service_id='catalog')],
                    tariffs=[dict(plan_id='p', provider_id='provider', catalog_service_id='catalog',
                                  name='Gas', source_service_keys=['gas', 'gas2'], fixed_rates={})])
        source = inventory()
        first = replace(source.services[0], components=(SourceComponent('1', 'metered', '', '10', (('2025-01-01', '1'),)),))
        second_source = replace(first, service_key='gas2', components=(SourceComponent('2', 'metered', '', '10', (('2025-01-01', '2'),)),))
        source = replace(source, services=(first, second_source))
        self.assertIn('shared-tariff-mismatch', self.codes(data, source))

    def test_exact_manifest_json_and_types(self):
        for mutate in (lambda d: d.update(extra=1), lambda d: d.pop('accounts'),
                       lambda d: d.update(version=True), lambda d: d.update(cutover_month='2026-13'),
                       lambda d: d['streams'][0].update(meter_present=1),
                       lambda d: d['services'][0].update(component_map={'1': 1})):
            data = raw_manifest()
            mutate(data)
            with self.assertRaises(ValueError):
                parse_manifest(data)
        with self.assertRaises(MigrationError):
            parse_manifest('{"version":1,"version":1}')

    def test_opening_decimal_rules(self):
        for text in ('NaN', 'Infinity', '-0.1', 'broken'):
            data = raw_manifest()
            data['streams'][0]['opening_values']['main'] = text
            with self.assertRaises(MigrationError):
                parse_manifest(data)
        data = raw_manifest()
        data['streams'][0]['opening_values'] = {}
        self.assertIn('opening-coverage', self.codes(data))
        data['streams'][0]['meter_present'] = False
        self.assertEqual(set(), self.codes(data))
        data['streams'][0]['opening_values'] = {'main': '0'}
        self.assertIn('opening-coverage', self.codes(data))

    def test_baseline_confirmation_and_manual_value(self):
        source = replace(inventory(), prior_month_candidates=(('stream', (('main', '0.00'),)),))
        self.assertIn('baseline-unconfirmed', self.codes(source=source))
        data = raw_manifest()
        data['streams'][0]['baseline_confirmed'] = True
        self.assertEqual(set(), self.codes(data, source))
        data['streams'][0].update(baseline_confirmed=False, opening_values={'main': '2.00'})
        self.assertEqual(set(), self.codes(data, source))

    def test_typed_digest_preserves_null_scale_blob_and_text(self):
        values = (None, '', '0', 0, Decimal('0'), Decimal('0.00'), b'0', False, 0.0)
        self.assertEqual(len(values), len({canonical_digest(v) for v in values}))
        self.assertEqual(canonical_digest(('1.00', None)), canonical_digest(['1.00', None]))
        with self.assertRaises(MigrationError):
            canonical_digest(Decimal('NaN'))

    def test_versions_authority_staleness_and_unknown_family(self):
        for kwargs, code in ((dict(normalized_version=20), 'unsupported-version'),
                             (dict(metering_version=1), 'unsupported-version'),
                             (dict(household_version=1), 'unsupported-version'),
                             (dict(normalized_authoritative=False), 'non-authoritative'),
                             (dict(source_digest='c' * 64), 'stale-source')):
            self.assertIn(code, self.codes(source=replace(inventory(), **kwargs)))
        source = inventory()
        extra = replace(source.tables[0], name='forgotten')
        self.assertIn('unknown-family', self.codes(source=replace(source, tables=source.tables + (extra,))))
        self.assertIn('missing-family', self.codes(source=replace(source, tables=source.tables[1:])))
        self.assertIn('missing-supported-schema', self.codes(source=replace(source, supported_schema=())))

    def test_schema_signatures_fks_guards_and_scopes(self):
        source = inventory()
        for signature in (SchemaSignature((('id', 'INTEGER', 1, None, 1),)),
                          replace(source.tables[0].schema, foreign_keys=(('foreign',),)),
                          replace(source.tables[0].schema, guards=('CREATE TRIGGER x',)),
                          replace(source.tables[0].schema, indexes=('CREATE INDEX x',))):
            tables = (replace(source.tables[0], schema=signature),) + source.tables[1:]
            self.assertIn('schema-mismatch', self.codes(source=replace(source, tables=tables)))
        tables = tuple(replace(t, count=1) if t.name == 'household_write_scope' else t for t in source.tables)
        self.assertIn('active-write-scope', self.codes(source=replace(source, tables=tables)))

    def test_account_and_service_coverage_duplicates_and_split(self):
        for key, code in (('accounts', 'account-coverage'), ('services', 'service-coverage')):
            data = raw_manifest()
            data[key] = []
            self.assertIn(code, self.codes(data))
            data = raw_manifest()
            data[key].append(dict(data[key][0]))
            self.assertIn('duplicate-mapping', self.codes(data))
        data = raw_manifest()
        data['accounts'].append(dict(source_account_key='other', household_id='h', account_id='a', title='', supplier_account_id=None))
        self.assertIn('duplicate-mapping', self.codes(data, replace(inventory(), financial_account_keys=('gas', 'other'))))
        data = raw_manifest()
        data['households'].append(dict(household_id='other', name='Other', address=''))
        data['accounts'][0]['household_id'] = 'other'
        self.assertIn('account-split', self.codes(data))

    def test_preset_component_channel_and_cutover(self):
        data = raw_manifest()
        data['services'][0]['preset_key'] = 'custom'
        self.assertIn('unsupported-preset', self.codes(data))
        data['services'][0]['preset_key'] = 'water'
        self.assertIn('component-coverage', self.codes(data))
        self.assertIn('incompatible-channel', self.codes(source=replace(inventory(), channels=(SourceChannel('10', 'main', 'wrong'),))))
        service = replace(inventory().services[0], saved_months=('2026-02',))
        self.assertIn('cutover-boundary', self.codes(source=replace(inventory(), services=(service,))))
        data = raw_manifest()
        data['streams'] = []
        self.assertIn('channel-coverage', self.codes(data))

    def test_existing_stream_and_target_identity(self):
        source = replace(inventory(), streams=(MigrationStreamSnapshot('stream', 'h', (SourceChannel('main', 'main', 'м³'),), (), True),))
        data = raw_manifest()
        data['streams'][0].update(mode='existing', opening_values={})
        self.assertEqual(set(), self.codes(data, source))
        data['streams'][0]['opening_values'] = {'main': '0'}
        self.assertIn('existing-openings', self.codes(data, source))
        self.assertIn('stream-collision', self.codes(source=source))
        source = replace(inventory(), target_identities=(TargetIdentity('household', 'h', 'h', ('Home', None)),))
        self.assertEqual(set(), self.codes(source=source))
        self.assertIn('identity-mismatch', self.codes(source=replace(source, target_identities=(TargetIdentity('household', 'h', 'h', ('Other', None)),))))
        self.assertIn('target-collision', self.codes(source=replace(source, target_identities=(TargetIdentity('account', 'a', 'h'),))))
        self.assertIn('nonempty-destination', self.codes(source=replace(source, nonempty_destination_households=('h',))))

    def test_schema_family_population_independently_matches_persisted_owners(self):
        # Independent schema owners expose additions omitted from the core manifest.
        actual_households = {'household_' + key for key in db_households._TABLES}
        self.assertEqual(actual_households, set(TARGET_FAMILIES) | {'household_schema_versions', 'household_write_scope'})
        actual_metering = {'metering_' + key for key in {**db_metering._TABLES, **db_metering._V2_TABLES}}
        self.assertEqual(actual_metering, {n for n in SOURCE_FAMILIES if n.startswith('metering_')})
        self.assertEqual(set(db_utility_configuration.TABLES), set(UTILITY_CONFIGURATION_FAMILIES))
        for name in SOURCE_FAMILIES + TARGET_FAMILIES + UTILITY_CONFIGURATION_FAMILIES + PROVIDER_AVAILABILITY_FAMILIES + OPTIONAL_TARGET_FAMILIES:
            self.assertTrue(family_disposition(name))
        with self.assertRaises(MigrationError):
            family_disposition('future_table')

    def test_full_supported_fixture_has_no_unclassified_table(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'synthetic.sqlite3'
            db.init_db(path)
            with sqlite3.connect(path) as connection:
                db_metering.initialize(connection)
                db_households.initialize(connection)
                tables = {row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            expected = (set(SOURCE_FAMILIES) | set(TARGET_FAMILIES) | set(MIGRATION_FAMILIES)
                        | set(UTILITY_CONFIGURATION_FAMILIES) | set(PROVIDER_AVAILABILITY_FAMILIES) | {HOUSEHOLD_ARCHIVE_TABLE, *OPTIONAL_TARGET_FAMILIES})
            self.assertEqual(expected, tables)

    def test_extension_evidence_is_required_typed_and_unique(self):
        source = inventory()
        for name in UTILITY_CONFIGURATION_FAMILIES:
            with self.subTest(name=name):
                self.assertIn('missing-family', self.codes(source=replace(source, tables=tuple(t for t in source.tables if t.name != name))))
                self.assertIn('missing-supported-schema', self.codes(source=replace(source, supported_schema=tuple(t for t in source.supported_schema if t[0] != name))))
                table = next(t for t in source.tables if t.name == name)
                self.assertIn('duplicate-evidence', self.codes(source=replace(source, tables=source.tables + (table,))))
                self.assertEqual('validate-existing-configuration', family_disposition(name))
        for count, digest in ((0, canonical_digest(())), (1, canonical_digest((('1',),))), (2, canonical_digest(((1,), (1,))))):
            tables = tuple(replace(t, count=count, digest=digest) if t.name == 'utility_configuration_schema_versions' else t for t in source.tables)
            self.assertIn('unsupported-version', self.codes(source=replace(source, tables=tables)))

    def test_v1_and_v2_historical_roundtrip_exact_fields(self):
        data = raw_manifest()
        for version in (1, 2):
            with self.subTest(version=version):
                data['version'] = version
                manifest = parse_manifest(data)
                self.assertNotIn('fixed_from_first_saved_month', json.loads(serialize_manifest(manifest))['services'][0])
                data['services'][0]['fixed_from_first_saved_month'] = True
                with self.assertRaises(MigrationError):
                    parse_manifest(data)
                del data['services'][0]['fixed_from_first_saved_month']
        data['version'] = 1
        self.assertNotIn('historical_episode', json.loads(serialize_manifest(parse_manifest(data)))['streams'][0])
        data['version'] = 2
        for kind in ('earliest_saved', 'manual', 'derived_saved_quantity'):
            data['streams'][0].update(opening_values={}, historical_episode=dict(continuity_confirmed=True, baseline_kind=kind, opening_month='2026-01', opening_values={} if kind == 'derived_saved_quantity' else {'main': '100.00'}))
            manifest = parse_manifest(data)
            self.assertEqual(manifest, parse_manifest(serialize_manifest(manifest)))
        data['streams'][0]['historical_episode']['opening_values'] = {'main': '0'}
        with self.assertRaises(MigrationError):
            parse_manifest(data)
        for version in (0, 3, True):
            data['version'] = version
            with self.assertRaises(MigrationError):
                parse_manifest(data)

    def test_schema_constraint_sql_is_not_ignored(self):
        source = inventory()
        for definition in ('CREATE TABLE t(id TEXT CHECK(length(id)>1))', 'CREATE TABLE t(id TEXT UNIQUE)'):
            changed = replace(source.tables[0], schema=replace(source.tables[0].schema, table_definition=definition))
            self.assertIn('schema-mismatch', self.codes(source=replace(source, tables=(changed,) + source.tables[1:])))

    def test_null_address_and_provenance_fail_closed(self):
        self.assertIsNone(json.loads(serialize_manifest(parse_manifest(raw_manifest())))['households'][0]['address'])
        self.assertIn('invalid-provenance', self.codes(source=replace(inventory(), provenance_errors=('unknown version',))))


if __name__ == '__main__':
    unittest.main()
