"""Explicit selection never adopts legacy facts; selection survives restart."""
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import db
from application.composition import build_desktop_workflow
from application.desktop_contract import ConflictError
from core.households import HouseholdConflictError


class HouseholdTransitionTests(unittest.TestCase):
    def test_explicit_empty_workspace_and_legacy_snapshot_survive_restart(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / 'legacy.sqlite'
            db.init_db(target, now=datetime(2026, 2, 21))
            def build():
                return build_desktop_workflow(db.connection_factory(target), clock=lambda: datetime(2026, 2, 21))
            workflow = build()
            assert workflow.context is not None
            with db.get_connection(target) as conn:
                tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'household_%' AND name NOT LIKE 'metering_%' AND name NOT LIKE 'sqlite_%'")]
                def snapshot():
                    return {table: tuple(tuple(r) for r in conn.execute(f'SELECT * FROM {table} ORDER BY rowid')) for table in tables}
                before = snapshot()
                self.assertEqual('legacy', workflow.context.workspace_kind)
                legacy_form = workflow.period_form('2026-01')
                created = workflow.create_household(workflow.context, 'Explicit', 'Synthetic')
                self.assertEqual('legacy', workflow.context.workspace_kind)
                workflow.select_household(created.household_id)
                self.assertEqual((), workflow.list_services())
                self.assertEqual((), workflow.history().periods)
                self.assertEqual((), workflow.list_accounts())
                with self.assertRaises(ConflictError):
                    workflow.submit_period(legacy_form.submission({}))
                restarted = build()
                assert restarted.context is not None
                self.assertEqual(created.household_id, restarted.context.household_id)
                retained = restarted.context
                restarted.select_legacy()
                with self.assertRaises(HouseholdConflictError):
                    restarted.create_household(retained, 'Stale')
                legacy_restart = build()
                assert legacy_restart.context is not None
                self.assertEqual('legacy', legacy_restart.context.workspace_kind)
                self.assertEqual(before, snapshot())
