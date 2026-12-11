import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import db
from adapters.sqlite_catalog_reader import load_utility_definition
from core.catalog import MeterChannelDefinition, TariffRateDefinition


class SQLiteCatalogReaderTests(unittest.TestCase):
    def test_reader_missing_key_and_exact_ordered_gap_rates(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'catalog.sqlite3'
            db.init_db(path)
            with db.get_connection(path) as conn:
                conn.execute("INSERT INTO accounts(service_name, account_number) VALUES ('ordered','exact-account')")
                conn.execute("""
                    INSERT INTO utility_services(key,title,billing_mode,catalog_mode,account_key,reading_account_key,sort_order)
                    VALUES ('ordered','Ordered','calculated','metered','ordered','ordered',20)
                """)
                conn.execute("""
                    INSERT INTO meter_channels(id,service_key,key,title,unit,sort_order)
                    VALUES (501,'ordered','a','A','m3',1), (502,'ordered','z','Z','m3',0)
                """)
                conn.execute("""
                    INSERT INTO tariff_components(id,service_key,key,title,charge_kind,channel_id,sort_order)
                    VALUES (501,'ordered','usage','Usage','metered',502,0)
                """)
                conn.execute("""
                    INSERT INTO tariff_rates VALUES (501,'2026-02-01',NULL), (501,'2026-01-01','0.123456789')
                """)
                loaded = load_utility_definition(conn, 'ordered')
                self.assertIsNone(load_utility_definition(conn, 'missing'))

        assert loaded is not None
        self.assertEqual('exact-account', loaded.account_number)
        self.assertEqual((MeterChannelDefinition('z', 'Z', 'm3'), MeterChannelDefinition('a', 'A', 'm3')), loaded.channels)
        self.assertEqual('z', loaded.components[0].channel_key)
        self.assertEqual((
            TariffRateDefinition('2026-01-01', Decimal('0.123456789')),
            TariffRateDefinition('2026-02-01', None),
        ), loaded.components[0].rates)
