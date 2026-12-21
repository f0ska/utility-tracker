"""Explicit physical continuity, derived baselines and post-cutover authority."""
import json
import sqlite3
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

from adapters.household_metering import HouseholdMetering
from adapters.household_migration import apply, inventory, preview
from adapters.household_periods import HouseholdPeriodReader, HouseholdPeriods
from adapters.sqlite_households.collection import assert_stream_mutable
from adapters.sqlite_metering import SQLiteMetering
from application.household_storage import HouseholdStreamInput
from core.household_migration import MigrationError, historical_import, parse_manifest
from core.households import HouseholdError
from core.metering import ChannelValue, MonthlyReading, calculate_monthly_consumption
from core.metering_records import MeteringStorageError
from core.period_workflow import UtilityPeriodInput
from tests.test_household_migration import MigrationFixture


class MigrationMeteringTests(MigrationFixture):
    def history(self, kind='derived_saved_quantity', service='water'):
        stream = next(s for s in self.raw['streams'] if s['stream_id']=='stream-'+service)
        stream['opening_values'] = {}
        saved = {str(r['channel_id']):r['value'] for r in self.conn.execute("SELECT r.* FROM meter_readings r JOIN meter_channels c ON c.id=r.channel_id WHERE c.service_key=? AND r.period='2026-06'",(service,))}
        openings = {} if kind=='derived_saved_quantity' else {target:str(Decimal(saved[channel])-(Decimal(20) if kind=='manual' else Decimal(0))) for channel,target in stream['channels'].items()}
        stream['historical_episode'] = dict(continuity_confirmed=True,baseline_kind=kind,opening_month='2026-06',opening_values=openings)
        return stream

    def test_three_baselines_preserve_financial_authority_and_endpoint_semantics(self):
        # Each baseline is tested against the same original saved financial oracle.
        for kind in ('earliest_saved','manual','derived_saved_quantity'):
            with self.subTest(kind=kind):
                self.history(kind)
                manifest = self.manifest()
                source = inventory(self.conn)
                resolved = historical_import(manifest,next(s for s in manifest.streams if s.stream_id=='stream-water'),source)
                opening = Decimal('105.5') if kind=='earliest_saved' else Decimal('85.5')
                self.assertEqual((('main',str(opening)),),resolved.openings)
                prepared = preview(self.conn,manifest)
                self.assertEqual((),prepared.diagnostics)
                observed = {}
                def inspect(phase):
                    if phase == 'after_endpoints':
                        snapshot = SQLiteMetering._load(self.conn,'stream-water')
                        consumption = calculate_monthly_consumption(snapshot.stream,snapshot.episodes,'2026-06')
                        observed['quantity'] = consumption.channels[0].quantity
                        raise RuntimeError('inspection rollback')
                with self.assertRaisesRegex(RuntimeError,'inspection rollback'):
                    apply(self.conn,manifest,prepared,failure_injector=inspect)
                self.assertEqual(None if kind=='earliest_saved' else Decimal(20),observed['quantity'])
                self.assertEqual(0,self.conn.execute('SELECT count(*) FROM household_migration_runs').fetchone()[0])
        manifest=self.manifest()
        prepared=preview(self.conn,manifest)
        result=apply(self.conn,manifest,prepared)
        self.assertEqual(result,apply(self.conn,manifest,prepared))
        target=HouseholdPeriodReader(HouseholdPeriods(self.store),self.household)
        water=target.get_utility_details('2026-06','service-water')
        assert water is not None
        self.assertIsNone(water.readings[0].previous)
        self.assertEqual(Decimal('178.75'),water.calculated)
        self.assertEqual(Decimal('105.5'),water.readings[0].value)

    def prepare_imported_reading_correction(self):
        self.history()
        self.conn.execute(
            "UPDATE charges SET billed=NULL WHERE period='2026-06' AND service_key IN ('water','electricity')",
        )
        self.conn.execute(
            "INSERT INTO meter_readings SELECT '2026-05',id,'100' FROM meter_channels "
            "WHERE service_key='electricity' AND key='night'",
        )
        self.conn.execute(
            "INSERT INTO account_payment_reversals SELECT id,'Correction','2026-07-10' FROM account_payments "
            "WHERE source_service_key='electricity' AND period='2026-06'",
        )
        self.conn.commit()
        self.raw['source_digest'] = inventory(self.conn).source_digest
        manifest = self.manifest()
        apply(self.conn, manifest, preview(self.conn, manifest))
    def test_default_reporting_month_prepares_imported_readings_without_live_activity(self):
        from application.desktop.contract import PeriodFormMode
        from composition import build_desktop_workflow

        self.prepare_imported_reading_correction()
        now = [datetime(2026, 7, 10)]
        workflow = build_desktop_workflow(self.factory, clock=lambda: now[0])
        workflow.select_household(self.household)
        self.assertFalse(self.conn.execute(
            "SELECT 1 FROM household_activity WHERE household_id=? AND effective_month<='2026-06'",
            (self.household,),
        ).fetchone())
        readonly = workflow.period_form()
        self.assertEqual(('2026-06', PeriodFormMode.AMEND), (readonly.period, readonly.mode))
        self.assertFalse(any(field.editable for group in readonly.groups for field in group.fields))
        form = workflow.period_form(amend=True)
        water, = next(group.fields for group in form.groups if group.service_key == 'service-water')
        self.assertEqual(Decimal('105.5'), water.initial)
        self.assertTrue(water.editable)
        electricity = next(group.fields for group in form.groups if group.service_key == 'service-electricity')
        self.assertEqual({Decimal('120'), Decimal('250')}, {field.initial for field in electricity})
        self.assertEqual({(Decimal('120'), True), (Decimal('250'), False)},
                         {(field.initial, field.editable) for field in electricity})
        electricity_group = next(group for group in form.groups if group.service_key == 'service-electricity')
        self.assertEqual('Електрика', electricity_group.title)
        def archive():
            return tuple(tuple(row) for row in self.conn.execute(
                'SELECT * FROM household_migration_source_rows ORDER BY 1,2,3',
            ))

        original_archive = archive()
        night = next(field for field in electricity if field.editable)
        workflow.submit_period(form.submission({water.key: '106', night.key: '121'}))
        self.assertEqual(original_archive, archive())
        reader = HouseholdPeriodReader(HouseholdPeriods(self.store), self.household)
        detail = reader.get_utility_details('2026-06', 'service-water')
        assert detail is not None
        self.assertEqual((Decimal(106), Decimal(122)), (detail.readings[0].value, detail.calculated))
        description = next(utility.description for utility in reader.get_utilities('2026-06')
                           if utility.key == 'service-water')
        self.assertIn('106', description)
        earlier = workflow.period_form('2026-05', amend=True)
        self.assertTrue(earlier.unavailable_reason)
        now[0] = datetime(2026, 8, 1)
        older = workflow.period_form('2026-06', amend=True)
        self.assertFalse(any(field.editable for group in older.groups for field in group.fields))
        self.assertEqual(Decimal(106), next(field.initial for group in older.groups for field in group.fields if field.key == water.key))

    def test_independent_electricity_channels_and_water_alias_agreement(self):
        self.history(service='electricity')
        self.history()
        manifest=self.manifest()
        source=inventory(self.conn)
        expected={'stream-electricity':{'day':Decimal(230),'night':Decimal(110)},'stream-water':{'main':Decimal('85.5')}}
        for stream in manifest.streams:
            if stream.historical_episode:
                resolved=historical_import(manifest,stream,source)
                self.assertEqual(expected[stream.stream_id],{k:Decimal(v) for k,v in resolved.openings})
        result=apply(self.conn,manifest,preview(self.conn,manifest))
        self.assertTrue(result.completed)
        self.assertEqual(Decimal(20),SQLiteMetering(self.factory).calculate_monthly_consumption('stream-water','2026-06').channels[0].quantity)

    def test_derived_rejects_missing_conflicting_invalid_and_ordinary_evidence(self):
        self.history()
        manifest=self.manifest()
        source=inventory(self.conn)
        stream=next(s for s in manifest.streams if s.stream_id=='stream-water')
        water=next(line for line in source.saved_lines if line.service_key=='water' and line.component_key=='supply')
        mutations=(
            tuple(line for line in source.saved_lines if line.channel_id!=water.channel_id),
            tuple(replace(line,quantity='21') if line is water else line for line in source.saved_lines),
            tuple(replace(line,quantity=None) if line is water else line for line in source.saved_lines),
            tuple(replace(line,quantity='NaN') if line is water else line for line in source.saved_lines),
            tuple(replace(line,quantity='-1') if line is water else line for line in source.saved_lines),
            tuple(replace(line,quantity='200') if line.channel_id==water.channel_id else line for line in source.saved_lines),
            tuple(replace(line,quantity='0') if line.channel_id==water.channel_id else line for line in source.saved_lines),
            tuple(replace(line,charge_kind='quantity') if line is water else line for line in source.saved_lines),
            tuple(replace(line,component_id=None,channel_id=None) if line is water else line for line in source.saved_lines),
            tuple(replace(line,unit='wrong') if line is water else line for line in source.saved_lines),
        )
        for lines in mutations:
            with self.subTest(lines=lines[:1]):
                with self.assertRaises(MigrationError):
                    historical_import(manifest,stream,replace(source,saved_lines=lines))
        with self.assertRaises(MigrationError):
            historical_import(manifest,stream,replace(source,real_episode_channels=(water.channel_id,)))
        with self.assertRaises(MigrationError):
            historical_import(manifest,stream,replace(source,endpoints=()))

    def test_complete_split_intervals_decimal_sum_and_reject_gaps_overlap_mixed(self):
        self.history()
        manifest=self.manifest()
        source=inventory(self.conn)
        stream=next(s for s in manifest.streams if s.stream_id=='stream-water')
        lines=[]
        for line in source.saved_lines:
            if line.service_key=='water' and line.charge_kind=='metered':
                lines.extend((replace(line,quantity='7.25',interval_start='2026-06-01',interval_end='2026-06-10',source_pk=(*line.source_pk,'first')),replace(line,quantity='12.75',interval_start='2026-06-11',interval_end='2026-06-30',source_pk=(*line.source_pk,'last'))))
            else:
                lines.append(line)
        self.assertEqual(Decimal('85.50'),Decimal(dict(historical_import(manifest,stream,replace(source,saved_lines=tuple(lines))).openings)['main']))
        index=next(i for i,line in enumerate(lines) if line.service_key=='water' and line.interval_start=='2026-06-11')
        for changes in (dict(interval_start='2026-06-12'),dict(interval_start='2026-06-10'),dict(interval_start=None,interval_end=None),dict(interval_end='2026-06-29')):
            modified=list(lines)
            modified[index]=replace(modified[index],**changes)
            with self.assertRaises(MigrationError):
                historical_import(manifest,stream,replace(source,saved_lines=tuple(modified)))

    def test_derived_decimal_precision_is_independent_of_process_context(self):
        from decimal import localcontext
        self.history()
        manifest=self.manifest()
        source=inventory(self.conn)
        stream=next(s for s in manifest.streams if s.stream_id=='stream-water')
        channel=stream.channels[0][0]
        endpoints=tuple(replace(e,value='100000000000000000000000000000.123456789') if e.channel_id==channel else e for e in source.endpoints)
        lines=tuple(replace(line,quantity='0.000000001') if line.channel_id==channel else line for line in source.saved_lines)
        with localcontext() as context:
            context.prec=6
            resolved=historical_import(manifest,stream,replace(source,endpoints=endpoints,saved_lines=lines))
        self.assertEqual('100000000000000000000000000000.123456788',dict(resolved.openings)['main'])

    def test_changed_saved_quantity_invalidates_preview(self):
        self.history()
        manifest=self.manifest()
        prepared=preview(self.conn,manifest)
        self.conn.execute("UPDATE charge_lines SET quantity='19' WHERE service_key='water' AND component_key='supply'")
        self.conn.commit()
        with self.assertRaises(MigrationError):
            apply(self.conn,manifest,prepared)
        self.assertEqual(0,self.conn.execute('SELECT count(*) FROM household_migration_runs').fetchone()[0])

    def test_earliest_partial_decreasing_and_illegal_options_reject(self):
        self.history('earliest_saved',service='electricity')
        manifest=self.manifest()
        source=inventory(self.conn)
        stream=next(s for s in manifest.streams if s.stream_id=='stream-electricity')
        removed=next(e for e in source.endpoints if e.channel_id in dict(stream.channels))
        with self.assertRaises(MigrationError):
            historical_import(manifest,stream,replace(source,endpoints=tuple(e for e in source.endpoints if e is not removed)))
        later=replace(removed,month='2026-08',value='0')
        with self.assertRaises(MigrationError):
            historical_import(manifest,stream,replace(source,endpoints=source.endpoints+(later,)))
        for changed in (replace(stream,baseline_confirmed=True),replace(stream,mode='existing'),replace(stream,meter_present=False),replace(stream,opening_values=(('night','0'),))):
            with self.assertRaises(MigrationError):
                historical_import(manifest,changed,source)
        data=json.loads(json.dumps(self.raw))
        episode=data['streams'][0].get('historical_episode')
        if episode:
            episode['continuity_confirmed']=False
            with self.assertRaises(MigrationError):
                parse_manifest(data)

    def test_historical_tariff_correction_uses_saved_legacy_authority(self):
        from adapters.household_tariffs import HouseholdTariffs
        from application.desktop.household_contract import SharedRateEdit
        from core.households import HouseholdContext
        self.history()
        manifest=self.manifest()
        prepared=preview(self.conn,manifest)
        apply(self.conn,manifest,prepared)
        # The new physical baseline makes consumption 20 readable; the legacy
        # financial correction still has no prior saved cumulative endpoint.
        self.assertEqual(Decimal(20),SQLiteMetering(self.factory).calculate_monthly_consumption('stream-water','2026-06').channels[0].quantity)
        tariffs=HouseholdTariffs(self.store,lambda:date(2026,7,15))
        context=HouseholdContext('household',self.household,1)
        proposed=tariffs.preview(context,'plan-water',0,(SharedRateEdit('supply','2026-06-01',Decimal(20)),))
        tariffs.confirm(context,proposed.token,True)
        charge=HouseholdPeriodReader(HouseholdPeriods(self.store),self.household).get_utility_details('2026-06','service-water')
        assert charge is not None
        # Saved legacy rules produce zero metered quantity plus subscription.
        self.assertEqual(Decimal('28.1'),charge.calculated)
        self.assertIsNone(charge.readings[0].previous)
        self.assertEqual(Decimal(180),charge.billed)
        self.assertEqual(prepared.source_digest,apply(self.conn,manifest,prepared).source_digest)

    def test_continuation_cutover_foreign_and_legacy_writer_rejection(self):
        self.history('manual')
        self.history('manual',service='electricity')
        # Keep original gaps; add only actual saved endpoints at the boundary.
        for channel in self.conn.execute("SELECT id,service_key,key FROM meter_channels WHERE active=1 AND service_key IN ('water','electricity')").fetchall():
            value='125.5' if channel['service_key']=='water' else ('140' if channel['key']=='night' else '290')
            self.conn.execute('INSERT INTO meter_readings VALUES (?,?,?)',('2026-08',channel['id'],value))
        self.conn.commit()
        meter=SQLiteMetering(self.factory)
        # Real persisted state can also continue across its missing source months.
        with self.store.transaction(write=True) as conn:
            conn.execute("INSERT INTO metering_reading_months VALUES ('new','2026-08')")
            conn.execute("INSERT INTO metering_episode_values VALUES ('new','real-gas','monthly','2026-08','main','13.5')")
        self.raw['source_digest']=inventory(self.conn).source_digest
        manifest=self.manifest()
        apply(self.conn,manifest,preview(self.conn,manifest))
        periods=HouseholdPeriods(self.store)
        for household in (self.household,'empty'):
            with self.assertRaisesRegex(HouseholdError,'cutover'):
                periods.editor(household,'2026-08')
        with self.assertRaises(HouseholdError):
            HouseholdMetering(self.store).owned(self.conn,'empty','stream-water')
        for stream_id in ('stream-water','real-gas'):
            snap=meter.load_stream(stream_id)
            with self.assertRaisesRegex(MeteringStorageError,'household'):
                meter.save_monthly_reading(stream_id,snap.episodes[-1].episode_id,MonthlyReading('2026-09',(ChannelValue('main',Decimal(150)),)),expected_revision=snap.revision)
        with self.assertRaisesRegex(HouseholdError,'cutover'):
            assert_stream_mutable(self.conn,self.household,'stream-water','2026-08')
        transitions=HouseholdMetering(self.store,lambda:date(2026,9,15))
        removal=transitions.prepare(self.household,'stream-water','remove')
        transitions.commit(removal,(ChannelValue('main',Decimal(130)),))
        installation=transitions.prepare(self.household,'stream-water','install')
        transitions.commit(installation,(ChannelValue('main',Decimal(0)),))
        self.store._desktop_clock = lambda: date(2026, 10, 15)
        editor=periods.editor(self.household,'2026-09')
        endpoints=[]
        for snap in editor.streams:
            values=tuple(ChannelValue(c.channel_id,Decimal(160 if c.role=='night' else 310 if c.role=='day' else 7 if snap.stream.stream_id=='stream-water' else 20)) for c in snap.stream.channels)
            endpoints.append(HouseholdStreamInput(snap.stream.stream_id,snap.episodes[-1].episode_id,values))
        with self.assertRaisesRegex(HouseholdError, 'quantity plan'):
            periods.save(editor,tuple(UtilityPeriodInput(s.service.service_id,quantities=next(q.values for q in editor.quantity_values if q.service_id==s.service.service_id)) for s in editor.services),tuple(endpoints))
        self.assertIsNone(self.conn.execute("SELECT 1 FROM household_periods WHERE household_id=? AND month='2026-09'", (self.household,)).fetchone())
        with self.store.transaction(write=True) as conn:
            # A future legacy ledger period is outside household save authority.
            self.assertIsNotNone(conn.execute("SELECT 1 FROM periods WHERE period='2026-12'").fetchone())
            SQLiteMetering._mutable_month(conn,'real-gas','2026-12')
        self.assertEqual([],self.conn.execute('SELECT * FROM household_write_scope').fetchall())
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO periods VALUES ('2027-01')")

    def test_legacy_meter_partition_and_exempt_preview_fingerprint(self):
        self.assertEqual((), inventory(self.conn).nonempty_destination_households)
        self.assertEqual(('real-gas', self.household, None, '', 'legacy', 0), tuple(self.conn.execute('SELECT * FROM utility_meter_metadata').fetchone()))
        self.assertEqual(('real-gas', 'main', 'м³'), tuple(self.conn.execute('SELECT * FROM utility_meter_capabilities').fetchone()))
        manifest = self.manifest()
        prepared = preview(self.conn, manifest)
        self.conn.execute("UPDATE utility_meter_metadata SET name='changed' WHERE stream_id='real-gas'")
        self.conn.commit()
        before = tuple(self.conn.iterdump())
        self.assertEqual(manifest.source_digest, inventory(self.conn).source_digest)
        with self.assertRaises(MigrationError):
            apply(self.conn, manifest, prepared)
        self.assertEqual(before, tuple(self.conn.iterdump()))
        self.conn.execute("UPDATE utility_meter_metadata SET name='' WHERE stream_id='real-gas'")
        self.conn.commit()
        physical = tuple(tuple(r) for r in self.conn.execute("SELECT * FROM metering_episode_values WHERE stream_id='real-gas' ORDER BY 1,2,3,4,5"))
        apply(self.conn, manifest, preview(self.conn, manifest))
        self.assertEqual(physical, tuple(tuple(r) for r in self.conn.execute("SELECT * FROM metering_episode_values WHERE stream_id='real-gas' ORDER BY 1,2,3,4,5")))

    def test_explicit_meter_and_standalone_connection_occupy_only_their_household(self):
        manifest = self.manifest()
        for sql in (
            "UPDATE utility_meter_metadata SET origin='explicit' WHERE stream_id='real-gas'",
            "INSERT INTO utility_connections VALUES ('independent',?,'gas')",
        ):
            self.conn.execute('SAVEPOINT scenario')
            self.conn.execute(sql, (self.household,) if '?' in sql else ())
            self.assertEqual((self.household,), inventory(self.conn).nonempty_destination_households)
            self.assertIn('nonempty-destination', {d.code for d in preview(self.conn, manifest).diagnostics})
            self.conn.execute('ROLLBACK TO scenario')
            self.conn.execute('RELEASE scenario')
        self.conn.execute("INSERT INTO metering_households VALUES ('outside','Outside',NULL)")
        self.conn.execute("INSERT INTO utility_connections VALUES ('outside-connection','outside','gas')")
        self.conn.commit()
        manifest = replace(manifest, source_digest=inventory(self.conn).source_digest)
        self.assertEqual(('outside',), inventory(self.conn).nonempty_destination_households)
        self.assertEqual((), preview(self.conn, manifest).diagnostics)

    def test_legacy_stream_before_extension_initialization_and_completed_retry(self):
        import db_households
        from core.household_migration import (
            PROVIDER_AVAILABILITY_FAMILIES,
            UTILITY_CONFIGURATION_FAMILIES,
        )
        # Reconstruct a pre-extension database with its original physical records.
        self.conn.execute('PRAGMA foreign_keys=OFF')
        for name in reversed(UTILITY_CONFIGURATION_FAMILIES + PROVIDER_AVAILABILITY_FAMILIES):
            self.conn.execute('DROP TABLE ' + name)
        self.conn.commit()
        digest = self.raw['source_digest']
        db_households.initialize(self.conn)
        self.assertEqual(digest, inventory(self.conn).source_digest)
        self.assertEqual((), inventory(self.conn).nonempty_destination_households)
        manifest = self.manifest()
        prepared = preview(self.conn, manifest)
        result = apply(self.conn, manifest, prepared)
        # The completed record is authoritative even after extension reconstruction.
        self.conn.execute('PRAGMA foreign_keys=OFF')
        for name in reversed(UTILITY_CONFIGURATION_FAMILIES + PROVIDER_AVAILABILITY_FAMILIES):
            self.conn.execute('DROP TABLE ' + name)
        self.conn.commit()
        retained = {name: tuple(tuple(r) for r in self.conn.execute('SELECT * FROM ' + name)) for name in ('household_migration_runs', 'household_migration_source_rows', 'household_migration_keys', 'household_charges', 'household_payments')}
        db_households.initialize(self.conn)
        self.assertEqual(result, apply(self.conn, manifest, prepared))
        for name, rows in retained.items():
            self.assertEqual(rows, tuple(tuple(r) for r in self.conn.execute('SELECT * FROM ' + name)), name)
        self.assertEqual([], self.conn.execute('PRAGMA foreign_key_check').fetchall())

    def test_extension_write_failure_rolls_back_every_table_and_retries(self):
        manifest = self.manifest()
        prepared = preview(self.conn, manifest)
        before = tuple(self.conn.iterdump())
        def fail(phase):
            if phase == 'after_utility_configuration':
                self.assertGreater(self.conn.execute('SELECT count(*) FROM utility_agreements').fetchone()[0], 0)
                raise RuntimeError('extension rollback')
        with self.assertRaisesRegex(RuntimeError, 'extension rollback'):
            apply(self.conn, manifest, prepared, failure_injector=fail)
        self.assertEqual(before, tuple(self.conn.iterdump()))
        result = apply(self.conn, manifest, prepared)
        saved = tuple(self.conn.iterdump())
        self.assertEqual(result, apply(self.conn, manifest, prepared))
        self.assertEqual(saved, tuple(self.conn.iterdump()))
