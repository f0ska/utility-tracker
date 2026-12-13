"""Desktop selection is explicit and source compatibility rows stay unchanged."""
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import db
from application.composition import build_desktop_workflow
from application.desktop.contract import ConflictError, SubmitExport, ValidationError


class HouseholdTransitionTests(unittest.TestCase):
    def test_missing_old_and_unavailable_selection_require_an_explicit_choice(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / 'source.sqlite'
            def clock():
                return datetime(2026, 2, 21)

            db.init_db(target, now=clock())

            def build():
                return build_desktop_workflow(database=target, clock=clock)

            workflow = build()
            self.assertIsNone(workflow.context.household_id)
            self.assertEqual('Створіть оселю', workflow.dashboard().title)
            first = workflow.create_household(workflow.context, 'First')
            self.assertIsNone(build().context.household_id)
            self.assertEqual('Оберіть оселю', workflow.dashboard().title)
            second = workflow.create_household(workflow.context, 'Second')

            with db.get_connection(target) as conn:
                cases = (
                    ("INSERT INTO household_workspace_state VALUES (1,'legacy',NULL)",),
                    ("INSERT INTO household_workspace_state VALUES (1,'household',?)", 'missing'),
                )
                for statement, *values in cases:
                    with self.subTest(selection=values):
                        conn.execute('PRAGMA foreign_keys=OFF')
                        conn.execute(statement, values)
                        conn.commit()
                        before = tuple(conn.iterdump())
                        workflow = build()
                        self.assertIsNone(workflow.context.household_id)
                        self.assertEqual(first.household_id, workflow.list_households()[0].household_id)
                        for operation in (
                            workflow.period_form, workflow.history, workflow.export_form,
                            workflow.metering_screen, lambda: workflow.quick_report('2026-01'),
                            lambda: workflow.details('2026-01'),
                            lambda: workflow.build_export(SubmitExport('2026-01', '2026-01', workflow.context)),
                        ):
                            with self.assertRaises(ValidationError):
                                operation()
                        self.assertEqual(before, tuple(conn.iterdump()))
                        conn.execute('DELETE FROM household_workspace_state')
                        conn.commit()

                workflow.select_household(first.household_id)
                retained = workflow.period_form('2026-01')
                workflow.select_household(second.household_id)
                workflow.select_household(first.household_id)
                with self.assertRaises(ConflictError):
                    workflow.submit_period(retained.submission({}))
                self.assertEqual(first.household_id, build().context.household_id)

                workflow.delete_household(workflow.context, first.household_id, confirmed=True)
                self.assertIsNone(build().context.household_id)
                self.assertIsNone(conn.execute('SELECT * FROM household_workspace_state').fetchone())
                workflow.select_household(second.household_id)
                workflow.delete_household(workflow.context, second.household_id, confirmed=True)
                self.assertIsNone(workflow.context.household_id)
                self.assertEqual('Створіть оселю', build().dashboard().title)
