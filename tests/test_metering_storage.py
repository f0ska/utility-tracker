"""Synthetic SQLite tests for the explicitly activated metering backend."""
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import db
from adapters.sqlite_metering import SQLiteMetering
from core.metering_records import Household


class MeteringStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'metering.sqlite'
        db.init_db(database=self.path, now=datetime(2026, 8, 1))
        self.factory = db.connection_factory(self.path)
        with self.factory() as conn:
            names = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
            self.normalized_before = {name: conn.execute(f'SELECT * FROM "{name}"').fetchall() for name in names}
        self.store = SQLiteMetering(self.factory)
        self.store.initialize()

    def test_identity_survives_restart_and_reinitialization(self):
        home = Household('home', 'Home', 'Address')
        self.store.create_household(home)
        reopened = SQLiteMetering(self.factory)
        reopened.initialize()
        reopened.initialize()
        self.assertEqual(reopened.get_household('home'), home)
        with self.assertRaises(ValueError):
            reopened.create_household(home)

    def test_management_lists_are_isolated_stable_and_read_only(self):
        from contextlib import contextmanager

        from core.metering_records import Supplier, SupplierAccount
        self.assertEqual(self.store.list_households(), ())
        self.assertEqual(self.store.list_suppliers(), ())
        for identity in ('z', 'a'):
            self.store.create_household(Household(identity, 'Same name'))
            self.store.create_supplier(Supplier(identity, 'Same supplier name'))
            self.store.create_supplier_account(SupplierAccount(identity, identity, identity, '123'))
        self.assertEqual(self.store.list_streams('z'), ())
        self.home_stream(stream_id='z-first', household='z')
        self.home_stream(stream_id='foreign', household='a')
        self.store.install('z-first', 'old', '2026-06', self.values('10'), expected_revision=0)
        self.store.remove('z-first', 'old', '2026-06', self.values('12'), expected_revision=1)
        self.store.install('z-first', 'new', '2026-06', self.values('0'), expected_revision=2)
        first = self.store.list_streams('z')
        self.home_stream(stream_id='a-second', household='z')
        with self.factory() as conn:
            before = tuple(conn.iterdump())
            @contextmanager
            def read_only():
                conn.execute('PRAGMA query_only = ON')
                yield conn
            reopened = SQLiteMetering(read_only)
            self.assertEqual([home.household_id for home in reopened.list_households()], ['z', 'a'])
            self.assertEqual([supplier.supplier_id for supplier in reopened.list_suppliers()], ['z', 'a'])
            self.assertEqual(reopened.list_supplier_accounts('z'), (SupplierAccount('z', 'z', 'z', '123'),))
            streams = reopened.list_streams('z')
            self.assertEqual(streams[:1], first)
            self.assertEqual([item.stream.stream_id for item in streams], ['z-first', 'a-second'])
            self.assertEqual([item.episode_id for item in streams[0].episodes], ['old', 'new'])
            self.assertIsNotNone(streams[0].episodes[0].closing)
            self.assertEqual(tuple(conn.iterdump()), before)
        for listing in (self.store.list_streams, self.store.list_supplier_accounts):
            with self.assertRaises(ValueError):
                listing('missing')

    def home_stream(self, *, stream_id='water', household='home', channels=None):
        from core.metering import MeasurementChannel, MeasurementStream
        try:
            self.store.create_household(Household(household, household))
        except ValueError:
            pass
        return self.store.create_stream(MeasurementStream(stream_id, household, channels or (MeasurementChannel('water', 'water', 'м³'),)))

    @staticmethod
    def values(number, channel='water'):
        from decimal import Decimal

        from core.metering import ChannelValue
        return (ChannelValue(channel, Decimal(number)),)

    def test_27_unit_replacement_and_fresh_return_survive_restart(self):
        from decimal import Decimal

        from core.metering import MonthlyReading
        self.home_stream()
        first = self.store.install('water', 'old', '2026-06', self.values('1000'), expected_revision=0)
        self.store.remove('water', 'old', '2026-06', self.values('1012'), expected_revision=1)
        self.store.install('water', 'temporary', '2026-06', self.values('50'), expected_revision=2)
        self.store.remove('water', 'temporary', '2026-06', self.values('57'), expected_revision=3)
        self.store.install('water', 'returned', '2026-06', self.values('1015'), expected_revision=4)
        self.store.save_monthly_reading('water', 'returned', MonthlyReading('2026-06', self.values('1023')), expected_revision=5)
        reopened = SQLiteMetering(self.factory)
        result = reopened.calculate_monthly_consumption('water', '2026-06')
        self.assertEqual(result.channels[0].quantity, Decimal('27'))
        snapshot = reopened.load_stream('water')
        self.assertEqual(snapshot.episodes[0].opening_values, first.episodes[0].opening_values)
        self.assertEqual([episode.opening.sequence for episode in snapshot.episodes], [0, 2, 4])
        self.assertEqual(snapshot.revision, 6)
        with self.assertRaises(ValueError):
            reopened.install('water', 'old', '2026-07', self.values('0'), expected_revision=6)

    def test_stale_commands_and_replays_leave_snapshot_unchanged(self):
        from core.metering import MonthlyReading
        from core.metering_records import MeteringConflictError
        self.home_stream()
        other = SQLiteMetering(self.factory)
        before = other.load_stream('water')
        self.store.install('water', 'old', '2026-06', self.values('0'), expected_revision=0)
        with self.assertRaises(MeteringConflictError):
            other.install('water', 'second', '2026-06', self.values('0'), expected_revision=before.revision)
        self.store.save_monthly_reading('water', 'old', MonthlyReading('2026-06', self.values('1')), expected_revision=1)
        with self.assertRaises(MeteringConflictError):
            other.save_monthly_reading('water', 'old', MonthlyReading('2026-06', self.values('1')), expected_revision=1)
        self.store.remove('water', 'old', '2026-06', self.values('2'), expected_revision=2)
        self.store.install('water', 'new', '2026-06', self.values('8'), expected_revision=3)
        current = other.load_stream('water')
        with self.assertRaises(MeteringConflictError):
            other.remove('water', 'old', '2026-06', self.values('2'), expected_revision=2)
        self.assertEqual(other.load_stream('water'), current)

    def test_removal_supersedes_saved_reading_without_losing_contribution(self):
        from decimal import Decimal

        from core.metering import MonthlyReading
        self.home_stream()
        self.store.install('water', 'old', '2026-06', self.values('10'), expected_revision=0)
        self.store.save_monthly_reading('water', 'old', MonthlyReading('2026-06', self.values('15')), expected_revision=1)
        before = self.store.load_stream('water')
        with self.assertRaises(ValueError):
            self.store.remove('water', 'old', '2026-06', self.values('14'), expected_revision=2)
        self.assertEqual(self.store.load_stream('water'), before)
        closed = self.store.remove('water', 'old', '2026-06', self.values('17'), expected_revision=2)
        self.assertEqual(closed.episodes[0].readings, ())
        june = self.store.calculate_monthly_consumption('water', '2026-06')
        self.assertEqual(june.channels[0].quantity, Decimal('7'))
        self.assertIsNone(june.active_episode_id)
        self.assertEqual(june.missing_endpoints, ())
        july = self.store.calculate_monthly_consumption('water', '2026-07')
        self.assertEqual(july.channels[0].quantity, Decimal('0'))
        self.assertEqual(july.missing_endpoints, ())

    def test_continuous_months_missing_baseline_and_partial_empty_readings(self):
        from decimal import Decimal

        from core.metering import MeasurementChannel, MonthlyReading
        channels = (MeasurementChannel('day', 'day', 'kWh'), MeasurementChannel('night', 'night', 'kWh'))
        self.home_stream(channels=channels)
        opening = self.values('10', 'day') + self.values('20', 'night')
        self.store.install('water', 'meter', '2026-06', opening, expected_revision=0)
        self.store.save_monthly_reading('water', 'meter', MonthlyReading('2026-06', self.values('15', 'day')), expected_revision=1)
        june = self.store.calculate_monthly_consumption('water', '2026-06')
        self.assertEqual(june.channels[0].quantity, Decimal('5'))
        self.assertIsNone(june.channels[1].quantity)
        self.store.save_monthly_reading('water', 'meter', MonthlyReading('2026-07', ()), expected_revision=2)
        self.assertEqual(self.store.load_stream('water').episodes[0].readings[1], MonthlyReading('2026-07', ()))
        self.store.save_monthly_reading('water', 'meter', MonthlyReading('2026-08', self.values('19', 'day')), expected_revision=3)
        august = self.store.calculate_monthly_consumption('water', '2026-08')
        self.assertIsNone(august.channels[0].quantity)
        self.assertIn(('day', 'previous_month'), [(item.channel_id, item.kind) for item in august.missing_endpoints])
        before = self.store.load_stream('water')
        with self.assertRaises(ValueError):
            self.store.save_monthly_reading('water', 'meter', MonthlyReading('2026-07', self.values('21', 'day')), expected_revision=4)
        self.assertEqual(self.store.load_stream('water'), before)
        self.store.save_monthly_reading('water', 'meter', MonthlyReading('2026-07', self.values('15', 'day')), expected_revision=4)
        self.assertEqual(self.store.calculate_monthly_consumption('water', '2026-07').channels[0].quantity, Decimal('0'))
        self.assertEqual(self.store.calculate_monthly_consumption('water', '2026-08').channels[0].quantity, Decimal('4'))

    def test_late_sql_failure_rolls_back_every_command_write(self):
        import sqlite3
        self.home_stream()
        before = self.store.load_stream('water')
        with self.factory() as conn:
            conn.execute("CREATE TRIGGER fail_revision BEFORE UPDATE ON metering_streams BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END")
            conn.commit()
        with self.assertRaises((ValueError, sqlite3.DatabaseError)):
            self.store.install('water', 'failed', '2026-06', self.values('10'), expected_revision=0)
        self.assertEqual(SQLiteMetering(self.factory).load_stream('water'), before)
        with self.factory() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM metering_episode_values').fetchone()[0], 0)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM metering_episodes').fetchone()[0], 0)

    def test_late_sql_failure_rolls_back_remove_and_monthly_replacement(self):
        from core.metering import MonthlyReading
        self.home_stream()
        self.store.install('water', 'meter', '2026-06', self.values('10'), expected_revision=0)
        self.store.save_monthly_reading('water', 'meter', MonthlyReading('2026-06', self.values('12')), expected_revision=1)
        before = self.store.load_stream('water')
        with self.factory() as conn:
            conn.execute("CREATE TRIGGER fail_revision BEFORE UPDATE ON metering_streams BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END")
            conn.commit()
        commands = (
            lambda: self.store.remove('water', 'meter', '2026-06', self.values('14'), expected_revision=2),
            lambda: self.store.save_monthly_reading('water', 'meter', MonthlyReading('2026-06', self.values('13')), expected_revision=2),
        )
        for command in commands:
            with self.assertRaises(ValueError):
                command()
            self.assertEqual(SQLiteMetering(self.factory).load_stream('water'), before)

    def test_invalid_endpoints_months_and_lifecycle_preserve_state(self):
        from decimal import Decimal

        from core.metering import ChannelValue, MonthlyReading
        self.home_stream()
        invalid_values = [(), self.values('-1'), self.values('NaN'), self.values('Infinity'), self.values('0', 'wrong'), self.values('1') * 2, (ChannelValue('water', 1),)  # type: ignore[arg-type]
        ]
        for values in invalid_values:
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.store.install('water', 'bad', '2026-06', values, expected_revision=0)
        for month in ('2026-13', '0000-01', '2026-6'):
            with self.subTest(month=month), self.assertRaises(ValueError):
                self.store.install('water', 'bad', month, self.values('0'), expected_revision=0)
        for revision in (True, -1, Decimal(0)):
            with self.subTest(revision=revision), self.assertRaises(ValueError):
                self.store.install('water', 'bad', '2026-06', self.values('0'), expected_revision=revision)  # type: ignore[arg-type]
        self.store.install('water', 'meter', '2026-06', self.values('10'), expected_revision=0)
        before = self.store.load_stream('water')
        actions = [
            lambda: self.store.install('water', 'other', '2026-06', self.values('0'), expected_revision=1),
            lambda: self.store.remove('water', 'wrong', '2026-06', self.values('11'), expected_revision=1),
            lambda: self.store.remove('water', 'meter', '2026-05', self.values('11'), expected_revision=1),
            lambda: self.store.save_monthly_reading('water', 'meter', MonthlyReading('2026-05', self.values('11')), expected_revision=1),
        ]
        for action in actions:
            with self.assertRaises(ValueError):
                action()
            self.assertEqual(self.store.load_stream('water'), before)
        self.store.save_monthly_reading('water', 'meter', MonthlyReading('2026-08', self.values('15')), expected_revision=1)
        with self.assertRaises(ValueError):
            self.store.remove('water', 'meter', '2026-07', self.values('16'), expected_revision=2)
        self.store.remove('water', 'meter', '2026-08', self.values('16'), expected_revision=2)
        with self.assertRaises(ValueError):
            self.store.save_monthly_reading('water', 'meter', MonthlyReading('2026-08', self.values('16')), expected_revision=3)

    def test_decimal_precision_and_persisted_corruption_rejection(self):
        from decimal import Decimal

        from core.metering import MonthlyReading
        self.home_stream()
        exact = '123456789012345678901234567890.12345678901234567890'
        self.store.install('water', 'meter', '2026-06', self.values(exact), expected_revision=0)
        self.assertEqual(SQLiteMetering(self.factory).load_stream('water').episodes[0].opening_values[0].value.as_tuple(), Decimal(exact).as_tuple())
        self.store.save_monthly_reading('water', 'meter', MonthlyReading('2026-06', self.values(exact)), expected_revision=1)
        with self.factory() as conn:
            conn.execute("UPDATE metering_episode_values SET value = 'invalid' WHERE kind = 'monthly'")
            conn.commit()
        with self.assertRaises(ValueError):
            self.store.load_stream('water')

    def test_normalized_rows_are_unchanged_by_metering(self):
        from core.metering import MonthlyReading
        with self.factory() as conn:
            names = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'metering_%'")]
            before = self.normalized_before
        self.home_stream()
        self.store.install('water', 'meter', '2026-06', self.values('0.1'), expected_revision=0)
        self.store.save_monthly_reading('water', 'meter', MonthlyReading('2026-06', self.values('0.3')), expected_revision=1)
        self.store.remove('water', 'meter', '2026-06', self.values('0.4'), expected_revision=2)
        self.store.initialize()
        with self.factory() as conn:
            after = {name: conn.execute(f'SELECT * FROM "{name}"').fetchall() for name in names}
        self.assertEqual(before, after)

    def test_v1_upgrade_preserves_history_and_repeated_initialize(self):
        from db_metering import _TABLES
        path = self.path.with_name('version-one.sqlite')
        db.init_db(database=path, now=datetime(2026, 8, 1))
        factory = db.connection_factory(path)
        with factory() as conn:
            for name, definition in _TABLES.items():
                conn.execute(f'CREATE TABLE metering_{name} ({definition})')
            conn.execute('CREATE UNIQUE INDEX metering_one_open_episode ON metering_episodes(stream_id) WHERE closing_month IS NULL')
            conn.execute('INSERT INTO metering_schema_versions VALUES (1)')
            conn.execute("INSERT INTO metering_households VALUES ('v1','Existing',NULL)")
            conn.execute("INSERT INTO metering_streams VALUES ('v1','v1',1)")
            conn.execute("INSERT INTO metering_channels VALUES ('v1','main','main','m3',0)")
            conn.execute("INSERT INTO metering_episodes VALUES ('e','v1','2026-07',0,NULL,NULL)")
            conn.execute("INSERT INTO metering_episode_values VALUES ('e','v1','opening','2026-07','main','10')")
            conn.commit()
        old = SQLiteMetering(factory).load_stream('v1')
        SQLiteMetering(factory).initialize()
        self.assertEqual(SQLiteMetering(factory).load_stream('v1'), old)
        with factory() as conn:
            first = tuple(conn.iterdump())
        SQLiteMetering(factory).initialize()
        with factory() as conn:
            self.assertEqual(tuple(conn.iterdump()), first)
            self.assertEqual(conn.execute('SELECT version FROM metering_schema_versions').fetchone()[0], 2)

    def test_prerequisite_future_and_incomplete_schema_rejection(self):
        from core.metering_records import MeteringStorageError
        blank_path = Path(self.temp.name) / 'blank.sqlite'
        with self.assertRaises(MeteringStorageError):
            SQLiteMetering(db.connection_factory(blank_path)).initialize()
        with self.factory() as conn:
            conn.execute('UPDATE metering_schema_versions SET version = 3')
            conn.commit()
        with self.assertRaises(MeteringStorageError):
            self.store.initialize()
        with self.factory() as conn:
            conn.execute('UPDATE metering_schema_versions SET version = 1')
            conn.execute('DROP TABLE metering_reading_months')
            conn.commit()
        with self.assertRaises(MeteringStorageError):
            self.store.initialize()

    def test_initializer_failure_rolls_back_ddl(self):
        import sqlite3
        from contextlib import contextmanager
        path = Path(self.temp.name) / 'initializer.sqlite'
        db.init_db(database=path, now=datetime(2026, 8, 1))

        @contextmanager
        def failing_factory():
            with db.get_connection(path) as conn:
                def authorize(action, first, second, database, source):
                    if action == sqlite3.SQLITE_CREATE_TABLE and first == 'metering_episodes':
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK
                conn.set_authorizer(authorize)
                yield conn
        with self.assertRaises(sqlite3.DatabaseError):
            SQLiteMetering(failing_factory).initialize()
        with db.get_connection(path) as conn:
            self.assertEqual(conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'metering_%'").fetchall(), [])
        SQLiteMetering(db.connection_factory(path)).initialize()

    def test_supplier_accounts_and_identity_conflicts(self):
        from core.metering_records import (
            Supplier,
            SupplierAccount,
        )
        self.store.create_household(Household('home', 'Home'))
        self.store.create_household(Household('other', 'Other'))
        self.store.create_supplier(Supplier('company', 'Company'))
        self.store.create_supplier(Supplier('submission', 'Submission company'))
        account = SupplierAccount('payment', 'home', 'company', '')
        self.store.create_supplier_account(account)
        self.store.create_supplier_account(SupplierAccount('submission', 'home', 'submission', '123'))
        self.assertEqual(self.store.get_supplier_account('payment'), account)
        self.assertEqual(self.store.get_supplier('company'), Supplier('company', 'Company'))
        self.assertEqual(self.store.get_household('other'), Household('other', 'Other'))
        with self.assertRaises(ValueError):
            self.store.create_supplier(Supplier('company', 'Again'))
        with self.assertRaises(ValueError):
            self.store.create_supplier_account(account)
    def test_invalid_identity_stream_and_unknown_identity(self):
        from core.metering import MeasurementChannel, MeasurementStream
        from core.metering_records import (
            MeteringUnknownIdentityError,
            Supplier,
            SupplierAccount,
        )
        for home in (Household('', 'Home'), Household('home', ' ')):
            with self.assertRaises(ValueError):
                self.store.create_household(home)
        with self.assertRaises(ValueError):
            self.store.create_supplier(Supplier('', 'Supplier'))
        with self.assertRaises(ValueError):
            self.store.create_supplier_account(SupplierAccount('account', 'unknown', 'unknown', ''))
        self.store.create_household(Household('home', 'Home'))
        for stream in (MeasurementStream('empty', 'home', ()), MeasurementStream('bad', 'missing', (MeasurementChannel('value', 'quantity', 'unit'),))):
            with self.assertRaises(ValueError):
                self.store.create_stream(stream)
        for getter in (self.store.get_household, self.store.get_supplier, self.store.get_supplier_account, self.store.load_stream):
            with self.assertRaises(MeteringUnknownIdentityError):
                getter('missing')

    def test_corrupt_value_relationships_and_endpoints_are_not_discarded(self):
        from core.metering import MonthlyReading
        self.home_stream()
        self.store.install('water', 'meter', '2026-06', self.values('10'), expected_revision=0)
        self.store.save_monthly_reading('water', 'meter', MonthlyReading('2026-06', self.values('11')), expected_revision=1)
        corruptions = [
            "UPDATE metering_episode_values SET month = '2026-05' WHERE kind = 'opening'",
            "DELETE FROM metering_reading_months",
            "DELETE FROM metering_episode_values WHERE kind = 'opening'",
            "UPDATE metering_episode_values SET channel_id = 'unknown' WHERE kind = 'monthly'",
            "UPDATE metering_episode_values SET value = 'NaN' WHERE kind = 'monthly'",
        ]
        for statement in corruptions:
            with self.subTest(statement=statement), self.factory() as conn:
                conn.execute('PRAGMA foreign_keys = OFF')
                conn.execute('BEGIN')
                conn.execute(statement)
                # The injected factory reads the still-open synthetic transaction.
                from contextlib import contextmanager
                @contextmanager
                def same_connection():
                    yield conn
                # Loading starts its own transaction, so commit then restore from backup values.
                conn.rollback()
                backup = Path(self.temp.name) / 'corrupt.sqlite'
                import sqlite3
                with sqlite3.connect(backup) as copy:
                    conn.backup(copy)
                    copy.execute('PRAGMA foreign_keys = OFF')
                    copy.execute(statement)
                    copy.commit()
                with self.assertRaises(ValueError):
                    SQLiteMetering(db.connection_factory(backup)).load_stream('water')
