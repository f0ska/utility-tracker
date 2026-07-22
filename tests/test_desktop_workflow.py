import sqlite3
import tempfile
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import db
from application.composition import build_desktop_workflow
from application.desktop_workflow import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from adapters.normalized_periods import NormalizedPeriodReader
from core.services import PaymentStatus
from core.payments import PaymentAmountChoice


class DesktopWorkflowPeriodTests(unittest.TestCase):
    def setUp(self):
        self.original_path = db.DB_PATH
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name) / "desktop.sqlite3"
        db.DB_PATH = self.path
        db.init_db()

        def connections():
            connection = sqlite3.connect(self.path)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            return connection

        self.connections = connections
        self.workflow = build_desktop_workflow(
            self.connections,
            clock=lambda: datetime(
                2026, 7, 22, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv")
            ),
        )
        self.periods = NormalizedPeriodReader(connections)

    def tearDown(self):
        db.DB_PATH = self.original_path
        self.temp_dir.cleanup()

    def test_new_period_form_is_complete_and_excludes_billed_only_utilities(self):
        form = self.workflow.period_form()

        self.assertEqual("2026-06", form.period)
        self.assertEqual("create", form.mode.value)
        self.assertFalse(form.period_editable)
        self.assertNotIn("garbage", [group.service_key for group in form.groups])
        self.assertEqual(
            [
                "electricity.reading.night",
                "electricity.reading.day",
                "gas.reading.main",
                "gas_dist.quantity.distribution",
                "water.reading.main",
            ],
            [field.key for group in form.groups for field in group.fields],
        )

    def test_submit_period_parses_raw_decimal_text_and_returns_refresh_effects(self):
        form = self.workflow.period_form()
        values = {
            field.key: "" for group in form.groups for field in group.fields
        }
        values.update({
            "electricity.reading.night": "100,25",
            "electricity.reading.day": "200.75",
            "gas.reading.main": "50",
            "gas_dist.quantity.distribution": "70,66",
            "water.reading.main": "20",
        })

        result = self.workflow.submit_period(form.submission(values))

        self.assertEqual("Показники збережено", result.notice)
        self.assertEqual(
            frozenset({"dashboard", "history"}), result.refresh
        )
        details = self.periods.get_period_details("2026-06")
        electricity = next(
            item for item in details.utilities if item.service_key == "electricity"
        )
        self.assertEqual(
            [Decimal("100.25"), Decimal("200.75")],
            [reading.value for reading in electricity.readings],
        )

    def test_unknown_form_field_is_rejected_before_mutation(self):
        form = self.workflow.period_form()
        command = form.submission({"unknown.reading.key": "1"})

        with self.assertRaisesRegex(ValueError, "Невідомі поля форми"):
            self.workflow.submit_period(command)

    def test_invalid_decimal_reports_stable_field_path(self):
        form = self.workflow.period_form()

        with self.assertRaises(ValidationError) as raised:
            self.workflow.submit_period(form.submission({
                "electricity.reading.night": "not-a-number",
                "electricity.reading.day": "1",
                "gas_dist.quantity.distribution": "1",
            }))

        self.assertEqual(
            "electricity.reading.night", raised.exception.fields[0].field
        )

    def test_missing_required_value_reports_stable_field_path(self):
        form = self.workflow.period_form()
        values = {
            field.key: "1" for group in form.groups for field in group.fields
        }
        values["electricity.reading.day"] = ""

        with self.assertRaises(ValidationError) as raised:
            self.workflow.submit_period(form.submission(values))

        self.assertEqual(
            "electricity.reading.day", raised.exception.fields[0].field
        )

    def test_amend_preserves_billing_and_payment_state(self):
        form = self.workflow.period_form()
        values = {
            field.key: "10" for group in form.groups for field in group.fields
        }
        self.workflow.submit_period(form.submission(values))
        with self.connections() as connection:
            connection.execute("""
                UPDATE charges
                SET billed = '321.45', paid = '321.45', status = ?,
                    paid_date = '2026-07-10'
                WHERE period = '2026-06' AND service_key = 'electricity'
            """, (int(PaymentStatus.PAID),))
            connection.commit()

        amend = self.workflow.period_form("2026-06")
        amended_values = {
            field.key: str(field.initial)
            for group in amend.groups for field in group.fields
        }
        amended_values["electricity.reading.night"] = "11"
        self.workflow.submit_period(amend.submission(amended_values))

        details = self.periods.get_utility_details("2026-06", "electricity")
        self.assertEqual(Decimal("11"), details.readings[0].value)
        self.assertEqual(Decimal("321.45"), details.billed)
        self.assertEqual(Decimal("321.45"), details.paid)
        self.assertEqual(PaymentStatus.PAID, details.payment_status)
        self.assertEqual("2026-07-10", details.paid_date)

    def test_amend_unknown_period_has_presentation_error(self):
        form = self.workflow.period_form("2024-01")

        with self.assertRaisesRegex(NotFoundError, "Період 2024-01 не знайдено"):
            self.workflow.submit_period(form.submission({}))

    def test_default_period_crosses_year_boundary(self):
        workflow = build_desktop_workflow(
            self.connections,
            clock=lambda: datetime(
                2026, 1, 10, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv")
            ),
        )

        self.assertEqual("2025-12", workflow.period_form().period)

    def test_delete_period_requires_bound_single_use_confirmation(self):
        form = self.workflow.period_form()
        values = {
            field.key: "10" for group in form.groups for field in group.fields
        }
        self.workflow.submit_period(form.submission(values))

        confirmation = self.workflow.delete_period_confirmation("2026-06")

        self.assertEqual("Видалення періоду", confirmation.title)
        self.assertIn("2026-06", confirmation.message)
        self.assertIn("Електрика", confirmation.message)
        result = self.workflow.confirm_delete_period(confirmation.token)
        self.assertEqual(frozenset({"dashboard", "history"}), result.refresh)
        self.assertNotIn("2026-06", self.periods.list_periods())
        with self.assertRaisesRegex(ConflictError, "недійсне"):
            self.workflow.confirm_delete_period(confirmation.token)

    def test_delete_confirmation_rejects_unknown_period(self):
        with self.assertRaisesRegex(NotFoundError, "Період 2024-01 не знайдено"):
            self.workflow.delete_period_confirmation("2024-01")

    def test_billed_form_parses_raw_amount_and_refreshes_dashboard(self):
        period = self._save_complete_period()
        form = self.workflow.billed_form(period, "electricity")

        self.assertEqual("Електрика", form.utility_title)
        self.assertIsNone(form.amount.initial)
        result = self.workflow.submit_billed(form.submission("321,45"))

        self.assertEqual("Нарахування збережено", result.notice)
        self.assertEqual(frozenset({"dashboard", "history"}), result.refresh)
        details = self.periods.get_utility_details(period, "electricity")
        self.assertEqual(Decimal("321.45"), details.billed)

    def test_billed_form_reports_invalid_amount_field(self):
        period = self._save_complete_period()
        form = self.workflow.billed_form(period, "electricity")

        with self.assertRaises(ValidationError) as raised:
            self.workflow.submit_billed(form.submission("oops"))

        self.assertEqual("billed.amount", raised.exception.fields[0].field)

    def test_billed_form_rejects_unknown_charge(self):
        with self.assertRaisesRegex(NotFoundError, "Нарахування не знайдено"):
            self.workflow.billed_form("2026-06", "missing")

    def test_payment_form_selects_available_amount_and_uses_kyiv_date(self):
        period = self._save_complete_period()
        billed = self.workflow.billed_form(period, "electricity")
        self.workflow.submit_billed(billed.submission("321,45"))
        form = self.workflow.payment_form(period, "electricity")

        billed_option = next(
            option for option in form.options
            if option.choice is PaymentAmountChoice.BILLED
        )
        self.assertTrue(billed_option.available)
        result = self.workflow.submit_payment(
            form.submission(PaymentAmountChoice.BILLED)
        )

        self.assertEqual("Оплату збережено", result.notice)
        details = self.periods.get_utility_details(period, "electricity")
        self.assertEqual(Decimal("321.45"), details.paid)
        self.assertEqual(PaymentStatus.PAID, details.payment_status)
        self.assertEqual("2026-07-22", details.paid_date)

    def test_custom_payment_reports_invalid_amount_field(self):
        period = self._save_complete_period()
        form = self.workflow.payment_form(period, "electricity")

        with self.assertRaises(ValidationError) as raised:
            self.workflow.submit_payment(form.submission(
                PaymentAmountChoice.CUSTOM, "oops",
            ))

        self.assertEqual("payment.custom_amount", raised.exception.fields[0].field)

    def test_custom_payment_requires_amount(self):
        period = self._save_complete_period()
        form = self.workflow.payment_form(period, "electricity")

        with self.assertRaises(ValidationError) as raised:
            self.workflow.submit_payment(form.submission(
                PaymentAmountChoice.CUSTOM, "",
            ))

        self.assertEqual("payment.custom_amount", raised.exception.fields[0].field)

    def test_unavailable_payment_choice_does_not_mutate_charge(self):
        period = self._save_complete_period()
        form = self.workflow.payment_form(period, "electricity")

        with self.assertRaisesRegex(ConflictError, "недоступна"):
            self.workflow.submit_payment(form.submission(
                PaymentAmountChoice.BILLED,
            ))

        details = self.periods.get_utility_details(period, "electricity")
        self.assertEqual(PaymentStatus.UNPAID, details.payment_status)
        self.assertEqual(Decimal("0"), details.paid)

    def test_skip_and_reset_payment_return_refresh_effects(self):
        period = self._save_complete_period()

        skipped = self.workflow.skip_payment(period, "electricity")
        details = self.periods.get_utility_details(period, "electricity")
        self.assertEqual(PaymentStatus.PREPAID, details.payment_status)
        self.assertIn("dashboard", skipped.refresh)

        reset = self.workflow.reset_payment(period, "electricity")
        details = self.periods.get_utility_details(period, "electricity")
        self.assertEqual(PaymentStatus.UNPAID, details.payment_status)
        self.assertEqual(Decimal("0"), details.paid)
        self.assertIsNone(details.paid_date)
        self.assertIn("dashboard", reset.refresh)

    def _save_complete_period(self):
        form = self.workflow.period_form()
        values = {
            field.key: "10" for group in form.groups for field in group.fields
        }
        self.workflow.submit_period(form.submission(values))
        return form.period


if __name__ == "__main__":
    unittest.main()
