import sqlite3
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import openpyxl

import db
from adapters.normalized_periods import NormalizedPeriodReader
from adapters.normalized_tariff_workflow import SQLiteNormalizedTariffWorkflow
from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow
from adapters.sqlite_accounts import SQLiteAccounts
from adapters.sqlite_catalog import SQLiteUtilityCatalog
from application import (
    ActionKey as ExportedActionKey,
)
from application import (
    DesktopBillingWorkflows,
    DesktopPeriodWorkflows,
    DesktopReadWorkflows,
    DesktopSettingsWorkflows,
    DesktopWorkflows,
)
from application import (
    DesktopWorkflow as ExportedDesktopWorkflow,
)
from application.composition import (
    DesktopApplication,
    build_desktop_application,
    build_desktop_workflow,
)
from application.desktop_contract import (
    ActionKey as ContractActionKey,
)
from application.desktop_contract import (
    ConflictError as ContractConflictError,
)
from application.desktop_workflow import (
    ActionKey,
    ActionTone,
    ConflictError,
    DataRow,
    DataTable,
    MutationResult,
    NotFoundError,
    RecalculationRequest,
    RefreshTarget,
    ReminderTone,
    RowRole,
    StatusTone,
    ValidationError,
)
from core.accounts import AccountUpdate
from core.catalog import (
    ChargeKind,
    TariffComponentDefinition,
    TariffRateDefinition,
    UtilityDefinition,
)
from core.payments import PaymentAmountChoice
from core.period_workflow import (
    AmountUpdate,
    NamedValue,
    PeriodCalculationError,
    UtilityPeriodInput,
)
from core.services import BillingMode, PaymentStatus
from core.settlement import SettlementStatus
from core.tariff_workflow import RateUpdate


class DesktopWorkflowPeriodTests(unittest.TestCase):
    def setUp(self):
        self.original_path = db.DB_PATH
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name) / "desktop.sqlite3"
        db.DB_PATH = self.path
        db.init_db(now=datetime(2026, 7, 22, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv")))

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

    def test_desktop_facade_preserves_contract_reexports(self):
        self.assertIs(ActionKey, ContractActionKey)
        self.assertIs(ConflictError, ContractConflictError)
        self.assertIs(ActionKey, ExportedActionKey)
        self.assertIs(type(self.workflow), ExportedDesktopWorkflow)

    def test_concrete_workflow_satisfies_all_public_capabilities(self):
        read: DesktopReadWorkflows = self.workflow
        period: DesktopPeriodWorkflows = self.workflow
        billing: DesktopBillingWorkflows = self.workflow
        settings: DesktopSettingsWorkflows = self.workflow
        composite: DesktopWorkflows = self.workflow

        self.assertTrue(all(
            workflow is self.workflow
            for workflow in (read, period, billing, settings, composite)
        ))

    def test_new_period_form_is_complete_and_excludes_billed_only_utilities(self):
        form = self.workflow.period_form()

        self.assertEqual("2026-06", form.period)
        self.assertEqual("create", form.mode.value)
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

    def test_composition_builders_expose_one_workflow_seam(self):
        default_workflow = build_desktop_workflow(clock=lambda: datetime(
            2026, 7, 22, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv")
        ))
        desktop = build_desktop_application(
            self.connections,
            clock=lambda: datetime(
                2026, 7, 22, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv")
            ),
        )

        self.assertEqual("2026-06", default_workflow.period_form().period)
        self.assertIsInstance(desktop, DesktopApplication)
        self.assertEqual("2026-07", desktop.workflows.dashboard().period)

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
            frozenset({
                RefreshTarget.DASHBOARD, RefreshTarget.HISTORY, RefreshTarget.METERS,
            }),
            result.refresh,
        )
        self.assertTrue(all(
            isinstance(target, RefreshTarget) for target in result.refresh
        ))
        details = self.periods.get_period_details("2026-06")
        assert details is not None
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

    def test_catalogue_provider_cutoff_keeps_live_predecessor_billing(self):
        from core.utility_configuration import ProviderCutoff

        provider = self.workflow.create_provider("Canonical supplier")
        cutoff = ProviderCutoff(provider.supplier_id, None, "2026-06")
        context = self.workflow.select_legacy()
        self.assertEqual("legacy", context.workspace_kind)
        self.workflow.commit_provider_cutoff(self.workflow.prepare_provider_cutoff(cutoff))

        form = self.workflow.period_form()
        self.assertEqual("2026-06", form.period)
        values = {field.key: "20" for group in form.groups for field in group.fields}
        self.workflow.submit_period(form.submission(values))

        self.assertEqual((cutoff,), self.workflow.list_provider_cutoffs())
        details = self.periods.get_period_details("2026-06")
        assert details is not None
        electricity = next(item for item in details.utilities if item.service_key == "electricity")
        self.assertEqual([Decimal("20"), Decimal("20")], [reading.value for reading in electricity.readings])
        self.assertEqual(Decimal("0.00"), electricity.calculated)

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

    def test_archive_amend_is_rejected_and_preserves_state(self):
        form = self.workflow.period_form()
        values = {
            field.key: "10" for group in form.groups for field in group.fields
        }
        self.workflow.submit_period(form.submission(values))
        with self.connections() as connection:
            connection.execute("""
                UPDATE charges SET billed = '321.45', paid = '0', status = ?,
                    paid_date = NULL
                WHERE period = '2026-06' AND service_key = 'electricity'
            """, (int(PaymentStatus.PREPAID),))
            connection.commit()

        amend = self.workflow.period_form("2026-06")
        amended_values = {
            field.key: str(field.initial)
            for group in amend.groups for field in group.fields
        }
        amended_values["electricity.reading.night"] = "11"
        with self.assertRaisesRegex(ValidationError, "недоступне"):
            self.workflow.submit_period(amend.submission(amended_values))

        details = self.periods.get_utility_details("2026-06", "electricity")
        assert details is not None
        self.assertEqual(Decimal("10"), details.readings[0].value)
        self.assertEqual(Decimal("321.45"), details.billed)

    def test_paid_utility_fields_are_readonly_and_backend_locked(self):
        period = self._save_complete_period()
        payment = self.workflow.payment_form(period, "electricity")
        self.workflow.submit_payment(payment.submission(
            PaymentAmountChoice.CUSTOM, "12.34",
        ))

        form = self.workflow.period_form(period)
        electricity = next(
            group for group in form.groups
            if group.service_key == "electricity"
        )
        self.assertFalse(electricity.can_edit)
        self.assertTrue(all(not field.editable for field in electricity.fields))
        self.assertTrue(all(
            field.lock_reason == "Архівні показники незмінні"
            for field in electricity.fields
        ))
        with self.assertRaises(ValidationError) as raised:
            self.workflow.submit_period(form.submission({
                "electricity.reading.night": "99",
            }))
        self.assertIn("Архівні", raised.exception.fields[0].message)

        with self.assertRaisesRegex(
            PeriodCalculationError, "immutable",
        ):
            SQLiteNormalizedPeriodWorkflow(self.connections).amend_period_inputs(
                period, (UtilityPeriodInput("electricity", readings=(
                    NamedValue("night", Decimal("99")),
                    NamedValue("day", Decimal("99")),
                )),),
            )
        unchanged = self.periods.get_utility_details(period, "electricity")
        assert unchanged is not None
        self.assertEqual(Decimal("10"), unchanged.readings[0].value)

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

    def test_amend_rejects_changed_reading_locked_by_later_history(self):
        period = self._save_complete_period()
        SQLiteNormalizedPeriodWorkflow(self.connections).save("2026-07", (
            UtilityPeriodInput("electricity", readings=(
                NamedValue("night", Decimal("11")),
                NamedValue("day", Decimal("11")),
            )),
        ))
        form = self.workflow.period_form(period)
        electricity_group = next(
            group for group in form.groups
            if group.service_key == "electricity"
        )
        self.assertFalse(electricity_group.can_edit)

        with self.assertRaises(ValidationError) as raised:
            self.workflow.submit_period(form.submission({
                "electricity.reading.night": "99",
            }))

        self.assertEqual(
            "electricity.reading.night", raised.exception.fields[0].field
        )
        unchanged = self.periods.get_utility_details(period, "electricity")
        assert unchanged is not None
        self.assertEqual(Decimal("10"), unchanged.readings[0].value)
        self.assertEqual(
            (ActionKey.DETAILS,),
            tuple(action.key for action in self.workflow.history().periods[-1].actions),
        )

    def test_billed_form_parses_raw_amount_and_refreshes_dashboard(self):
        period = self._save_complete_period()
        form = self.workflow.billed_form(period, "electricity")

        self.assertEqual("Електрика", form.utility_title)
        self.assertIsNone(form.amount.initial)
        result = self.workflow.submit_billed(form.submission("321,45"))

        self.assertEqual("Нарахування збережено", result.notice)
        self.assertEqual(
            frozenset({
                RefreshTarget.DASHBOARD, RefreshTarget.HISTORY,
            }),
            result.refresh,
        )
        details = self.periods.get_utility_details(period, "electricity")
        assert details is not None
        self.assertEqual(Decimal("321.45"), details.billed)

    def test_billed_form_reports_invalid_amount_field(self):
        period = self._save_complete_period()
        form = self.workflow.billed_form(period, "electricity")

        with self.assertRaises(ValidationError) as raised:
            self.workflow.submit_billed(form.submission("oops"))

        self.assertEqual("billed.amount", raised.exception.fields[0].field)

    def test_billed_form_requires_amount(self):
        period = self._save_complete_period()
        form = self.workflow.billed_form(period, "electricity")

        with self.assertRaises(ValidationError) as raised:
            self.workflow.submit_billed(form.submission(""))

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
        with self.connections() as conn:
            payment = conn.execute("""
                SELECT account_key, period, amount, paid_date
                FROM account_payments
            """).fetchone()
        self.assertEqual("electricity", payment["account_key"])
        self.assertEqual(period, payment["period"])
        self.assertEqual(Decimal("321.45"), Decimal(payment["amount"]))
        self.assertEqual("2026-07-22", payment["paid_date"])
        settlement = self.workflow.account_settlement("electricity")
        self.assertEqual(Decimal("0"), settlement.balance)
        self.assertEqual(
            SettlementStatus.SETTLED, settlement.periods[0].status
        )

    def test_outstanding_payment_option_is_only_available_after_due_date(self):
        period = self._create_outstanding_garbage()
        before_due = self._workflow_at(2026, 7, 19)
        on_due = self._workflow_at(2026, 7, 20)
        after_due = self._workflow_at(2026, 7, 21)

        for workflow in (before_due, on_due):
            self.assertNotIn(
                PaymentAmountChoice.OUTSTANDING,
                [option.choice for option in workflow.payment_form(period, "garbage").options],
            )

        form = after_due.payment_form(period, "garbage")
        outstanding = next(
            option for option in form.options
            if option.choice is PaymentAmountChoice.OUTSTANDING
        )
        self.assertEqual(Decimal("100"), outstanding.amount)
        self.assertTrue(outstanding.selected)
        selected = tuple(option for option in form.options if option.selected)
        self.assertEqual(
            (PaymentAmountChoice.OUTSTANDING,),
            tuple(option.choice for option in selected),
        )
        self.assertTrue(all(option.available for option in selected))

    def test_pre_due_outstanding_submission_is_rejected_without_payment(self):
        period = self._create_outstanding_garbage()
        stale_form = self._workflow_at(2026, 7, 21).payment_form(period, "garbage")
        before_due = self._workflow_at(2026, 7, 19)

        for command in (
            stale_form.submission(PaymentAmountChoice.OUTSTANDING),
            before_due.payment_form(period, "garbage").submission(
                PaymentAmountChoice.OUTSTANDING,
            ),
        ):
            with self.assertRaisesRegex(ConflictError, "недоступна"):
                before_due.submit_payment(command)

        with self.connections() as conn:
            self.assertEqual(
                0, conn.execute("SELECT COUNT(*) FROM account_payments").fetchone()[0]
            )

    def test_later_overdue_debt_is_not_available_for_an_earlier_period(self):
        with self.connections() as conn:
            conn.executemany(
                "INSERT INTO periods(period) VALUES (?)",
                (("2026-06",), ("2026-07",)),
            )
            conn.executemany("""
                INSERT INTO charges
                    (period, service_key, calculated, billed, paid, status)
                VALUES (?, 'garbage', NULL, ?, '0', 0)
            """, (("2026-06", "100"), ("2026-07", "200")))
            conn.execute("""
                INSERT INTO account_payments(
                    account_key, period, amount, paid_date, source_service_key
                ) VALUES ('garbage', '2026-06', '100', '2026-07-10', 'garbage')
            """)
            conn.commit()

        workflow = self._workflow_at(2026, 8, 21)
        form = workflow.payment_form("2026-06", "garbage")

        self.assertNotIn(
            PaymentAmountChoice.OUTSTANDING,
            [option.choice for option in form.options],
        )
        selected = tuple(option for option in form.options if option.selected)
        self.assertEqual(
            (PaymentAmountChoice.BILLED,),
            tuple(option.choice for option in selected),
        )
        self.assertTrue(all(option.available for option in selected))
        with self.assertRaisesRegex(ConflictError, "недоступна"):
            workflow.submit_payment(form.submission(
                PaymentAmountChoice.OUTSTANDING,
            ))
        with self.connections() as conn:
            self.assertEqual(
                1, conn.execute("SELECT COUNT(*) FROM account_payments").fetchone()[0]
            )

    def test_outstanding_payment_uses_debt_through_selected_period(self):
        with self.connections() as conn:
            conn.executemany(
                "INSERT INTO periods(period) VALUES (?)",
                (("2026-06",), ("2026-07",)),
            )
            conn.executemany("""
                INSERT INTO charges
                    (period, service_key, calculated, billed, paid, status)
                VALUES (?, 'garbage', NULL, ?, '0', 0)
            """, (("2026-06", "100"), ("2026-07", "200")))
            conn.commit()

        workflow = self._workflow_at(2026, 8, 21)
        form = workflow.payment_form("2026-06", "garbage")
        outstanding = next(
            option for option in form.options
            if option.choice is PaymentAmountChoice.OUTSTANDING
        )

        self.assertEqual(Decimal("100"), outstanding.amount)
        workflow.submit_payment(form.submission(PaymentAmountChoice.OUTSTANDING))
        with self.connections() as conn:
            payments = conn.execute("""
                SELECT period, amount FROM account_payments
                ORDER BY id
            """).fetchall()
        self.assertEqual(
            [("2026-06", Decimal("100"))],
            [(item["period"], Decimal(item["amount"])) for item in payments],
        )

    def test_selected_period_deadline_gates_cumulative_outstanding_debt(self):
        with self.connections() as conn:
            conn.executemany(
                "INSERT INTO periods(period) VALUES (?)",
                (("2026-06",), ("2026-07",)),
            )
            conn.executemany("""
                INSERT INTO charges
                    (period, service_key, calculated, billed, paid, status)
                VALUES (?, 'garbage', NULL, ?, '0', 0)
            """, (("2026-06", "100"), ("2026-07", "200")))
            conn.commit()

        for day in (19, 20):
            workflow = self._workflow_at(2026, 8, day)
            form = workflow.payment_form("2026-07", "garbage")
            self.assertNotIn(
                PaymentAmountChoice.OUTSTANDING,
                [option.choice for option in form.options],
            )
            with self.assertRaisesRegex(ConflictError, "недоступна"):
                workflow.submit_payment(form.submission(
                    PaymentAmountChoice.OUTSTANDING,
                ))

        form = self._workflow_at(2026, 8, 21).payment_form("2026-07", "garbage")
        outstanding = next(
            option for option in form.options
            if option.choice is PaymentAmountChoice.OUTSTANDING
        )
        self.assertEqual(Decimal("300"), outstanding.amount)
        with self.connections() as conn:
            self.assertEqual(
                0, conn.execute("SELECT COUNT(*) FROM account_payments").fetchone()[0]
            )

    def test_custom_payment_reports_invalid_amount_field(self):
        period = self._save_complete_period()
        form = self.workflow.payment_form(period, "electricity")

        with self.assertRaises(ValidationError) as raised:
            self.workflow.submit_payment(form.submission(
                PaymentAmountChoice.CUSTOM, "oops",
            ))

        self.assertEqual("payment.custom_amount", raised.exception.fields[0].field)

    def test_partial_payment_can_be_followed_by_another_immutable_payment(self):
        period = self._save_complete_period()
        billed = self.workflow.billed_form(period, "electricity")
        self.workflow.submit_billed(billed.submission("200"))
        form = self.workflow.payment_form(period, "electricity")
        self.workflow.submit_payment(form.submission(
            PaymentAmountChoice.CUSTOM, "100",
        ))
        self.workflow.submit_payment(form.submission(
            PaymentAmountChoice.CUSTOM, "50",
        ))

        with self.connections() as conn:
            amounts = conn.execute("""
                SELECT amount FROM account_payments
                WHERE account_key = 'electricity'
                ORDER BY id
            """).fetchall()
        self.assertEqual(
            [Decimal("100"), Decimal("50")],
            [Decimal(row["amount"]) for row in amounts],
        )
        self.assertEqual(Decimal("150"), self.workflow.account_settlement(
            "electricity"
        ).periods[0].payments)

    def test_payment_can_be_cancelled_and_entered_again(self):
        period = self._save_complete_period()
        billed = self.workflow.billed_form(period, "electricity")
        self.workflow.submit_billed(billed.submission("100"))
        payment = self.workflow.payment_form(period, "electricity")
        self.workflow.submit_payment(payment.submission(
            PaymentAmountChoice.CUSTOM, "100",
        ))

        card = next(
            item for item in self.workflow.dashboard().cards
            if item.service_key == "electricity"
        )
        self.assertEqual((ActionKey.CANCEL_PAYMENT,), tuple(
            action.key for action in card.actions
        ))
        self.assertTrue(all(
            isinstance(action.tone, ActionTone) for action in card.actions
        ))
        cancellation = self.workflow.payment_cancellation_form(
            period, "electricity",
        )
        self.assertEqual(Decimal("100"), cancellation.payments[0].amount)

        self.workflow.cancel_payment(cancellation.submission(
            cancellation.payments[0].id, "Помилкова сума",
        ))
        replacement = self.workflow.payment_form(period, "electricity")
        self.workflow.submit_payment(replacement.submission(
            PaymentAmountChoice.CUSTOM, "80",
        ))

        settlement = self.workflow.account_settlement("electricity")
        self.assertEqual(Decimal("-20"), settlement.balance)
        self.assertEqual(Decimal("80"), settlement.periods[0].recorded_payments)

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

        with self.connections() as conn:
            self.assertEqual(
                0, conn.execute("SELECT COUNT(*) FROM account_payments").fetchone()[0]
            )

    def test_skip_appends_an_immutable_fact_without_payment(self):
        period = self._save_complete_period()

        skipped = self.workflow.skip_payment(period, "electricity")
        self.assertIn(RefreshTarget.DASHBOARD, skipped.refresh)
        with self.connections() as conn:
            self.assertEqual(
                1, conn.execute("SELECT COUNT(*) FROM charge_skips").fetchone()[0]
            )
            self.assertEqual(
                0, conn.execute("SELECT COUNT(*) FROM account_payments").fetchone()[0]
            )

    def test_skip_can_be_cancelled_and_charge_is_covered_by_credit(self):
        with self.connections() as conn:
            conn.executemany(
                "INSERT INTO periods(period) VALUES (?)",
                (("2026-05",), ("2026-06",)),
            )
            conn.executemany("""
                INSERT INTO charges
                    (period, service_key, calculated, billed, paid, status)
                VALUES (?, 'garbage', NULL, ?, '0', 0)
            """, (("2026-05", "0"), ("2026-06", "40")))
            conn.execute("""
                INSERT INTO account_payments(
                    account_key, period, amount, source_service_key
                ) VALUES ('garbage', '2026-05', '100', 'garbage')
            """)
            conn.execute("""
                INSERT INTO charge_skips(period, service_key)
                VALUES ('2026-06', 'garbage')
            """)
            conn.commit()

        card = next(
            item for item in self.workflow.dashboard().cards
            if item.service_key == "garbage"
        )
        self.assertEqual((ActionKey.CANCEL_SKIP,), tuple(
            action.key for action in card.actions
        ))

        result = self.workflow.cancel_skip("2026-06", "garbage")

        self.assertEqual("Пропуск скасовано", result.notice)
        restored = next(
            item for item in self.workflow.dashboard().cards
            if item.service_key == "garbage"
        )
        self.assertEqual("Покрито переплатою", restored.status_label)
        self.assertEqual(Decimal("60"), self.workflow.account_settlement(
            "garbage"
        ).balance)

    def test_account_balance_can_be_corrected_with_opening_credit(self):
        with self.connections() as conn:
            conn.executemany(
                "INSERT INTO periods(period) VALUES (?)",
                (("2025-12",), ("2026-01",)),
            )
            conn.executemany("""
                INSERT INTO charges
                    (period, service_key, calculated, billed, paid, status)
                VALUES (?, 'water', ?, NULL, '0', 0)
            """, (("2025-12", "290.40"), ("2026-01", "261.30")))
            conn.executemany("""
                INSERT INTO account_payments(
                    account_key, period, amount, source_service_key
                ) VALUES ('water', ?, ?, 'water')
            """, (("2025-12", "290.40"), ("2026-01", "205.10")))
            conn.commit()

        form = self.workflow.balance_adjustment_form("water")
        self.assertEqual(Decimal("-56.20"), form.current_balance)
        self.assertEqual("2025-12", form.effective_period)

        result = self.workflow.submit_balance_adjustment(
            form.submission(
                "credit", "56.20", "Початкова переплата за квитанцією",
            )
        )

        self.assertEqual("Баланс скориговано", result.notice)
        self.assertEqual(
            Decimal("0.00"), self.workflow.account_settlement("water").balance
        )

        refreshed = self.workflow.balance_adjustment_form("water")
        adjustment = refreshed.adjustments[0]
        self.workflow.cancel_balance_adjustment(
            refreshed.cancellation(adjustment.id, "Уточнення балансу")
        )

        self.assertEqual(
            Decimal("-56.20"), self.workflow.account_settlement("water").balance
        )

    def test_balance_adjustment_does_not_replace_an_explicitly_blank_period(self):
        form = self.workflow.balance_adjustment_form("water")

        with self.assertRaises(ValidationError) as raised:
            self.workflow.submit_balance_adjustment(
                form.submission("credit", "10", "Корекція", ""),
            )

        self.assertEqual(
            "balance_adjustment.period",
            raised.exception.fields[0].field,
        )

    def test_tariff_form_saves_raw_rate_change(self):
        form = self.workflow.tariff_form()
        field = next(
            item for item in form.fields
            if item.key == "tariff.rate.electricity.day"
        )
        values = {
            item.key: "" if item.initial is None else str(item.initial)
            for item in form.fields
        }
        values[field.key] = "9,25"

        result = self.workflow.submit_tariffs(form.submission(values))

        assert isinstance(result, MutationResult)
        self.assertEqual("Тарифи збережено", result.notice)
        refreshed = self.workflow.tariff_form()
        changed = next(item for item in refreshed.fields if item.key == field.key)
        self.assertEqual(Decimal("9.25"), changed.initial)
        with self.connections() as connection:
            legacy = connection.execute(
                "SELECT value FROM tariffs WHERE service_name='electricity_day'"
            ).fetchone()[0]
        self.assertEqual(4.32, legacy)

    def test_legacy_partial_tariff_submission_keeps_omitted_siblings_exact(self):
        form = self.workflow.tariff_form()
        changed = next(field for field in form.fields if field.key == "tariff.rate.electricity.day")
        sibling = next(field for field in form.fields if field.key == "tariff.rate.electricity.night")
        assert changed.initial is not None
        before = sibling.initial

        self.workflow.submit_tariffs(form.submission({changed.key: str(changed.initial + 1)}))

        refreshed = self.workflow.tariff_form()
        self.assertEqual(
            before,
            next(field.initial for field in refreshed.fields if field.key == sibling.key),
        )

    def test_tariff_group_editor_is_date_scoped_and_excludes_quantity_defaults(self):
        overview = self.workflow.tariff_form()
        water_group = next(
            group for group in overview.groups if group.account_key == "water"
        )
        self.assertEqual(("water",), water_group.service_keys)
        self.assertEqual(
            {"tariff.rate.water.supply", "tariff.rate.water.drainage", "tariff.rate.water.subscription"},
            {field.key for field in water_group.fields},
        )

        editor = self.workflow.tariff_form(
            effective_date="2026-06-15", account_key="water",
        )

        self.assertEqual("2026-06-15", editor.effective_date)
        self.assertEqual({field.key for field in water_group.fields}, {
            field.key for field in editor.fields
        })
        self.assertNotIn(
            "tariff.quantity_default.gas_dist.distribution",
            {field.key for field in editor.fields},
        )
        self.assertEqual(
            {"tariff.quantity_default.gas_dist.distribution"},
            {field.key for field in overview.quantity_defaults},
        )

    def test_tariff_date_validation_rejects_out_of_month_date(self):
        with self.assertRaisesRegex(ValidationError, "попередньому місяцю"):
            self.workflow.tariff_form("2026-07-01", "water")

    def test_tariff_groups_keep_catalog_order(self):
        catalog = SQLiteUtilityCatalog(self.connections)
        for key, sort_order in (("zeta", 50), ("alpha", 51)):
            catalog.save(UtilityDefinition(
                key=key, title=key, billing_mode=BillingMode.FIXED,
                sort_order=sort_order,
                components=(TariffComponentDefinition(
                    "monthly", "Monthly", ChargeKind.FIXED,
                    rates=(TariffRateDefinition("2026-01-01", Decimal("1")),),
                ),),
            ))

        groups = self.workflow.tariff_form().groups

        self.assertLess(
            [group.account_key for group in groups].index("zeta"),
            [group.account_key for group in groups].index("alpha"),
        )

    def test_mid_month_water_tariffs_split_calculation_and_preserve_provider_amounts(self):
        june_form = self.workflow.period_form()
        june_values = {
            field.key: "0" for group in june_form.groups for field in group.fields
        }
        self.workflow.submit_period(june_form.submission(june_values))
        workflow = self._workflow_at(2026, 8, 22)
        july_form = workflow.period_form()
        july_values = {
            field.key: "0" for group in july_form.groups for field in group.fields
        }
        july_values["water.reading.main"] = "9"
        workflow.submit_period(july_form.submission(july_values))
        workflow.submit_billed(
            workflow.billed_form("2026-07", "water").submission("424.99")
        )
        workflow.submit_payment(
            workflow.payment_form("2026-07", "water").submission(
                PaymentAmountChoice.CUSTOM, "424.99",
            )
        )
        form = workflow.tariff_form(effective_date="2026-07-15")
        request = workflow.submit_tariffs(form.submission({
            "tariff.rate.water.supply": "28.872",
            "tariff.rate.water.drainage": "28.992",
        }))
        assert isinstance(request, RecalculationRequest)
        workflow.resolve_tariff_recalculation(request.token, recalculate=True)

        details = workflow.details("2026-07")
        water = next(tab for tab in details.utilities if tab.title == "Водоканал")
        assert water.calculation is not None
        self.assertEqual(
            ["57.59 грн", "142.49 грн", "53.73 грн", "143.08 грн", "28.10 грн"],
            [row.values[3] for row in water.calculation.rows],
        )
        self.assertEqual(
            [
                "Водопостачання (2026-07-01 — 2026-07-14)",
                "Водопостачання (2026-07-15 — 2026-07-31)",
                "Водовідведення (2026-07-01 — 2026-07-14)",
                "Водовідведення (2026-07-15 — 2026-07-31)",
                "Абонплата",
            ],
            [row.values[0] for row in water.calculation.rows],
        )
        self.assertEqual(
            ("Розраховано", "424.99 грн"), water.totals[0],
        )
        water_summary = next(
            row for row in details.summary.rows if row.values[0] == "Водоканал"
        )
        self.assertEqual("424.99 грн", water_summary.values[3])
        self.assertEqual("424.99 грн", water_summary.values[4])
        settlement = next(
            item for item in workflow.account_settlement("water").periods
            if item.period == "2026-07"
        )
        self.assertEqual(Decimal("424.99"), settlement.recorded_payments)
        export = workflow.build_export(
            workflow.export_form().submission("2026-07", "2026-07"),
        ).workbook
        assert isinstance(export, openpyxl.Workbook)
        lines = export["Рядки нарахувань"]
        self.assertEqual(
            ["Початок інтервалу", "Кінець інтервалу"],
            [lines.cell(4, column).value for column in (7, 8)],
        )
        self.assertEqual(
            [
                ("2026-07-01", "2026-07-14"),
                ("2026-07-15", "2026-07-31"),
            ],
            [
                (row[6].value, row[7].value)
                for row in lines.iter_rows(min_row=5)
                if row[1].value == "water" and row[3].value == "supply"
            ],
        )

    def test_details_formats_interval_quantities_to_two_decimal_places(self):
        june_form = self.workflow.period_form()
        june_values = {
            field.key: "0" for group in june_form.groups for field in group.fields
        }
        self.workflow.submit_period(june_form.submission(june_values))
        workflow = self._workflow_at(2026, 8, 22)
        july_form = workflow.period_form()
        july_values = {
            field.key: "0" for group in july_form.groups for field in group.fields
        }
        july_values["water.reading.main"] = "7"
        workflow.submit_period(july_form.submission(july_values))
        form = workflow.tariff_form(effective_date="2026-07-15")
        request = workflow.submit_tariffs(form.submission({
            "tariff.rate.water.supply": "28.872",
            "tariff.rate.water.drainage": "28.992",
        }))
        assert isinstance(request, RecalculationRequest)
        workflow.resolve_tariff_recalculation(request.token, recalculate=True)

        screen = workflow.details("2026-07")
        water = next(tab for tab in screen.utilities if tab.title == "Водоканал")
        assert water.calculation is not None

        self.assertEqual(
            ["3.16", "3.84"],
            [row.values[1] for row in water.calculation.rows[:2]],
        )

    def test_same_value_tariff_date_move_replaces_in_month_water_rates(self):
        june_form = self.workflow.period_form()
        june_values = {
            field.key: "0" for group in june_form.groups for field in group.fields
        }
        self.workflow.submit_period(june_form.submission(june_values))
        workflow = self._workflow_at(2026, 8, 22)
        july_form = workflow.period_form()
        july_values = {
            field.key: "0" for group in july_form.groups for field in group.fields
        }
        july_values["water.reading.main"] = "7"
        workflow.submit_period(july_form.submission(july_values))
        workflow.submit_billed(
            workflow.billed_form("2026-07", "water").submission("424.99")
        )
        workflow.submit_payment(
            workflow.payment_form("2026-07", "water").submission(
                PaymentAmountChoice.CUSTOM, "424.99",
            )
        )
        payment_cancellation = workflow.payment_cancellation_form("2026-07", "water")
        workflow.cancel_payment(payment_cancellation.submission(
            payment_cancellation.payments[0].id, "Виправлення платежу",
        ))
        workflow.submit_payment(
            workflow.payment_form("2026-07", "water").submission(
                PaymentAmountChoice.CUSTOM, "424.99",
            )
        )
        adjustment_form = workflow.balance_adjustment_form("water")
        workflow.submit_balance_adjustment(
            adjustment_form.submission("credit", "1", "Тимчасове коригування"),
        )
        adjustment = workflow.balance_adjustment_form("water").adjustments[0]
        workflow.cancel_balance_adjustment(
            workflow.balance_adjustment_form("water").cancellation(
                adjustment.id, "Скасування коригування",
            )
        )
        with self.connections() as connection:
            financial_facts_before = {
                table: tuple(connection.execute(f"SELECT * FROM {table} ORDER BY 1"))
                for table in (
                    "account_payments", "account_payment_reversals",
                    "account_balance_adjustments", "account_balance_adjustment_reversals",
                )
            }

        july_fifteenth = workflow.tariff_form("2026-07-15", "water")
        request = workflow.submit_tariffs(july_fifteenth.submission({
            "tariff.rate.water.supply": "28.872",
            "tariff.rate.water.drainage": "28.992",
        }))
        assert isinstance(request, RecalculationRequest)
        workflow.resolve_tariff_recalculation(request.token, recalculate=True)

        july_twentieth = workflow.tariff_form("2026-07-20", "water")
        submitted_values = {
            "tariff.rate.water.supply": "28.872",
            "tariff.rate.water.drainage": "28.992",
        }
        command = july_twentieth.submission(submitted_values)
        self.assertEqual("2026-07-20", command.effective_date)
        self.assertEqual(
            {
                **submitted_values,
                "tariff.rate.water.subscription": "28.1",
            },
            dict(command.values),
        )
        self.assertEqual(
            {
                "tariff.rate.water.supply": Decimal("28.872"),
                "tariff.rate.water.drainage": Decimal("28.992"),
                "tariff.rate.water.subscription": Decimal("28.10"),
            },
            dict(command.baseline),
        )

        replacement = workflow.submit_tariffs(command)

        assert isinstance(replacement, RecalculationRequest)
        workflow.resolve_tariff_recalculation(replacement.token, recalculate=True)

        with self.connections() as connection:
            financial_facts_after = {
                table: tuple(connection.execute(f"SELECT * FROM {table} ORDER BY 1"))
                for table in financial_facts_before
            }
        self.assertEqual(financial_facts_before, financial_facts_after)

        details = workflow.details("2026-07")
        water = next(tab for tab in details.utilities if tab.title == "Водоканал")
        assert water.calculation is not None
        self.assertEqual(
            ["60.79 грн", "78.23 грн", "56.71 грн", "78.55 грн", "28.10 грн"],
            [row.values[3] for row in water.calculation.rows],
        )
        self.assertEqual(
            [
                "Водопостачання (2026-07-01 — 2026-07-19)",
                "Водопостачання (2026-07-20 — 2026-07-31)",
                "Водовідведення (2026-07-01 — 2026-07-19)",
                "Водовідведення (2026-07-20 — 2026-07-31)",
                "Абонплата",
            ],
            [row.values[0] for row in water.calculation.rows],
        )
        self.assertEqual(("Розраховано", "302.38 грн"), water.totals[0])
        summary = next(row for row in details.summary.rows if row.values[0] == "Водоканал")
        self.assertEqual("302.38 грн", summary.values[3])
        self.assertEqual("424.99 грн", summary.values[4])
        settlement = next(
            item for item in workflow.account_settlement("water").periods
            if item.period == "2026-07"
        )
        self.assertEqual(Decimal("424.99"), settlement.recorded_payments)
        refreshed = workflow.tariff_form("2026-07-20", "water")
        self.assertEqual(
            {
                "tariff.rate.water.supply": Decimal("28.872"),
                "tariff.rate.water.drainage": Decimal("28.992"),
                "tariff.rate.water.subscription": Decimal("28.10"),
            },
            {field.key: field.initial for field in refreshed.fields},
        )
        with self.connections() as connection:
            history = connection.execute("""
                SELECT component.key, rate.effective_from, rate.value
                FROM tariff_rates rate
                JOIN tariff_components component ON component.id = rate.component_id
                WHERE component.service_key = 'water'
                  AND component.key IN ('supply', 'drainage')
                ORDER BY component.key, rate.effective_from
            """).fetchall()
        self.assertEqual(
            [
                ("drainage", "2026-06-01", "13.22"),
                ("drainage", "2026-07-20", "28.992"),
                ("supply", "2026-06-01", "14.17"),
                ("supply", "2026-07-20", "28.872"),
            ],
            [tuple(row) for row in history],
        )

    def test_tariff_group_command_rejects_partial_extra_cross_group_and_missing_snapshot(self):
        form = self.workflow.tariff_form("2026-06-15", "water")
        command = form.submission({})
        with self.connections() as connection:
            before = tuple(connection.execute("""
                SELECT component_id, effective_from, value
                FROM tariff_rates ORDER BY component_id, effective_from
            """))
        partial = dict(command.values)
        partial.pop(next(iter(partial)))
        cases = (
            replace(command, values=partial),
            replace(command, values={**command.values, "tariff.rate.extra": "1"}),
            replace(command, account_key="gas"),
            replace(command, account_key=""),
            replace(command, account_key="", field_keys=(), snapshots={}),
            replace(command, snapshots={}),
            replace(command, effective_date="2026-05-15"),
        )

        for malformed in cases:
            with self.subTest(malformed=malformed):
                with self.assertRaises(ConflictError):
                    self.workflow.submit_tariffs(malformed)
        with self.connections() as connection:
            after = tuple(connection.execute("""
                SELECT component_id, effective_from, value
                FROM tariff_rates ORDER BY component_id, effective_from
            """))
        self.assertEqual(before, after)

    def test_stale_focused_no_op_submission_conflicts_before_any_tariff_write(self):
        SQLiteNormalizedTariffWorkflow(self.connections, clock=lambda: datetime(
            2026, 7, 22, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv"),
        )).apply((RateUpdate("water", "supply", "2026-06-15", Decimal("99")),))
        form = self.workflow.tariff_form("2026-06-15", "water")
        command = form.submission({})
        SQLiteNormalizedTariffWorkflow(self.connections, clock=lambda: datetime(
            2026, 7, 22, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv"),
        )).apply((RateUpdate("water", "supply", "2026-06-15", Decimal("98")),))

        with self.assertRaisesRegex(ConflictError, "Не вдалося зберегти"):
            self.workflow.submit_tariffs(command)
        with self.connections() as connection:
            stored = connection.execute("""
                SELECT rate.value FROM tariff_rates rate JOIN tariff_components component
                  ON component.id = rate.component_id
                WHERE component.service_key = 'water' AND component.key = 'supply'
                  AND rate.effective_from = '2026-06-15'
            """).fetchone()
        self.assertEqual("98", stored["value"])

    def test_reverting_in_month_water_rates_cleans_history_then_a_fresh_date_creates_one_override(self):
        fifteenth = self.workflow.tariff_form("2026-06-15", "water")
        self.workflow.submit_tariffs(fifteenth.submission({
            "tariff.rate.water.supply": "30",
            "tariff.rate.water.drainage": "31",
        }))
        twentieth = self.workflow.tariff_form("2026-06-20", "water")
        self.workflow.submit_tariffs(twentieth.submission({
            "tariff.rate.water.supply": "30",
            "tariff.rate.water.drainage": "31",
        }))
        cleanup = self.workflow.tariff_form("2026-06-20", "water")
        result = self.workflow.submit_tariffs(cleanup.submission({
            "tariff.rate.water.supply": "14.17",
            "tariff.rate.water.drainage": "13.22",
        }))
        assert isinstance(result, MutationResult)
        self.assertEqual("Тарифи збережено", result.notice)
        with self.connections() as connection:
            after_cleanup = tuple(connection.execute("""
                SELECT component.key, rate.effective_from, rate.value
                FROM tariff_rates rate JOIN tariff_components component
                  ON component.id = rate.component_id
                WHERE component.service_key = 'water'
                  AND component.key IN ('supply', 'drainage')
                ORDER BY component.key, rate.effective_from
            """))
        self.assertEqual(
            (("drainage", "2026-06-01", "13.22"),
             ("supply", "2026-06-01", "14.17")),
            tuple(tuple(row) for row in after_cleanup),
        )
        fresh = self.workflow.tariff_form("2026-06-15", "water")
        self.workflow.submit_tariffs(fresh.submission({
            "tariff.rate.water.supply": "30",
            "tariff.rate.water.drainage": "31",
        }))
        refreshed = self.workflow.tariff_form("2026-06-15", "water")
        self.assertEqual(
            {"tariff.rate.water.supply": Decimal("30"),
             "tariff.rate.water.drainage": Decimal("31"),
             "tariff.rate.water.subscription": Decimal("28.10")},
            {field.key: field.initial for field in refreshed.fields},
        )
        with self.connections() as connection:
            fresh_history = tuple(connection.execute("""
                SELECT component.key, rate.effective_from, rate.value
                FROM tariff_rates rate JOIN tariff_components component
                  ON component.id = rate.component_id
                WHERE component.service_key = 'water'
                  AND component.key IN ('supply', 'drainage')
                ORDER BY component.key, rate.effective_from
            """))
        self.assertEqual(
            (("drainage", "2026-06-01", "13.22"),
             ("drainage", "2026-06-15", "31"),
             ("supply", "2026-06-01", "14.17"),
             ("supply", "2026-06-15", "30")),
            tuple(tuple(row) for row in fresh_history),
        )

    def test_shared_account_tariff_group_recalculates_only_service_with_changed_history(self):
        SQLiteUtilityCatalog(self.connections).save(UtilityDefinition(
            key="water_delivery", title="Доставка води", billing_mode=BillingMode.FIXED,
            account_key="water", sort_order=4,
            components=(TariffComponentDefinition(
                "monthly", "Щомісячно", ChargeKind.FIXED,
                rates=(TariffRateDefinition("2026-01", Decimal("10")),),
            ),),
        ))
        june_form = self.workflow.period_form()
        self.workflow.submit_period(june_form.submission({
            field.key: "0" for group in june_form.groups for field in group.fields
        }))
        workflow = self._workflow_at(2026, 8, 22)
        july_form = workflow.period_form()
        july_values = {field.key: "0" for group in july_form.groups for field in group.fields}
        july_values["water.reading.main"] = "7"
        workflow.submit_period(july_form.submission(july_values))
        before_delivery = self.periods.get_utility_details("2026-07", "water_delivery")
        before_water = self.periods.get_utility_details("2026-07", "water")
        assert before_delivery is not None and before_water is not None

        form = workflow.tariff_form("2026-07-15", "water")
        request = workflow.submit_tariffs(form.submission({
            "tariff.rate.water.supply": "30",
            "tariff.rate.water.drainage": "31",
        }))
        assert isinstance(request, RecalculationRequest)
        workflow.resolve_tariff_recalculation(request.token, recalculate=True)

        after_delivery = self.periods.get_utility_details("2026-07", "water_delivery")
        after_water = self.periods.get_utility_details("2026-07", "water")
        assert after_delivery is not None and after_water is not None
        self.assertEqual(before_delivery.calculated, after_delivery.calculated)
        self.assertEqual(before_delivery.lines, after_delivery.lines)
        self.assertNotEqual(before_water.calculated, after_water.calculated)
        with self.connections() as connection:
            delivery_rows = tuple(connection.execute("""
                SELECT rate.effective_from FROM tariff_rates rate
                JOIN tariff_components component ON component.id = rate.component_id
                WHERE component.service_key = 'water_delivery'
            """))
        self.assertEqual((("2026-01-01",),), tuple(tuple(row) for row in delivery_rows))

    def test_tariff_form_reports_stable_invalid_field(self):
        form = self.workflow.tariff_form()
        field = next(item for item in form.fields if item.initial is not None)

        with self.assertRaises(ValidationError) as raised:
            self.workflow.submit_tariffs(form.submission({field.key: "oops"}))

        self.assertEqual(field.key, raised.exception.fields[0].field)

    def test_rate_change_with_unpaid_period_requires_single_use_decision(self):
        self._save_complete_period()
        form = self.workflow.tariff_form()
        values = {
            item.key: "" if item.initial is None else str(item.initial)
            for item in form.fields
        }
        rate = next(
            item for item in form.fields
            if item.key == "tariff.rate.electricity.day"
        )
        assert rate.initial is not None
        values[rate.key] = str(rate.initial + Decimal("1"))

        request = self.workflow.submit_tariffs(form.submission(values))

        assert isinstance(request, RecalculationRequest)
        result = self.workflow.resolve_tariff_recalculation(
            request.token, recalculate=True,
        )
        self.assertIn("перераховано", result.notice)
        self.assertIn(RefreshTarget.HISTORY, result.refresh)
        with self.assertRaisesRegex(ConflictError, "недійсне"):
            self.workflow.resolve_tariff_recalculation(
                request.token, recalculate=False,
            )

    def test_cancelled_tariff_recalculation_does_not_mutate_rates(self):
        self._save_complete_period()
        form = self.workflow.tariff_form()
        rate = next(item for item in form.fields if item.key == "tariff.rate.electricity.day")
        assert rate.initial is not None
        request = self.workflow.submit_tariffs(form.submission({
            rate.key: str(rate.initial + Decimal("1")),
        }))
        assert isinstance(request, RecalculationRequest)

        self.workflow.cancel_confirmation(request.token)

        refreshed = self.workflow.tariff_form()
        self.assertEqual(
            rate.initial,
            next(item.initial for item in refreshed.fields if item.key == rate.key),
        )
        with self.assertRaisesRegex(ConflictError, "недійсне"):
            self.workflow.resolve_tariff_recalculation(request.token, False)

    def test_stale_tariff_form_is_rejected_at_public_submission(self):
        now = [datetime(2026, 7, 22, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv"))]
        workflow = build_desktop_workflow(self.connections, clock=lambda: now[0])
        form = workflow.tariff_form("2026-06-15", "electricity")
        now[0] = datetime(2026, 8, 1, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv"))

        with self.assertRaisesRegex(ConflictError, "застаріла"):
            workflow.submit_tariffs(form.submission({}))

    def test_public_confirmation_rollover_saves_bound_rate_without_rewriting_snapshot(self):
        now = [datetime(2026, 7, 22, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv"))]
        workflow = build_desktop_workflow(self.connections, clock=lambda: now[0])
        self._save_complete_period()
        form = workflow.tariff_form("2026-06-15", "electricity")
        rate = next(item for item in form.fields if item.key == "tariff.rate.electricity.day")
        assert rate.initial is not None
        before = self.periods.get_utility_details("2026-06", "electricity")
        assert before is not None
        request = workflow.submit_tariffs(form.submission({rate.key: str(rate.initial + 1)}))
        assert isinstance(request, RecalculationRequest)
        now[0] = datetime(2026, 8, 1, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv"))

        result = workflow.resolve_tariff_recalculation(request.token, True)

        after = self.periods.get_utility_details("2026-06", "electricity")
        assert after is not None
        self.assertIn("не перераховано", result.notice)
        self.assertIsNone(result.tariff_refresh)
        self.assertIn(RefreshTarget.TARIFFS, result.refresh)
        self.assertEqual(before.calculated, after.calculated)
        self.assertEqual(before.lines, after.lines)
        with self.connections() as conn:
            stored = conn.execute("""
                SELECT value FROM tariff_rates rate
                JOIN tariff_components component ON component.id = rate.component_id
                WHERE component.service_key = 'electricity' AND component.key = 'day'
                  AND rate.effective_from = '2026-06-15'
            """).fetchone()
        self.assertEqual(str(rate.initial + 1), stored["value"])

    def test_payment_recorded_after_tariff_prompt_still_recalculates_and_saves_rate(self):
        period = self._save_complete_period()
        form = self.workflow.tariff_form()
        rate = next(
            item for item in form.fields
            if item.key == "tariff.rate.electricity.day"
        )
        assert rate.initial is not None
        request = self.workflow.submit_tariffs(form.submission({
            rate.key: str(rate.initial + Decimal("1")),
        }))
        assert isinstance(request, RecalculationRequest)
        self.assertEqual(
            "Перерахувати нарахування за попередній місяць за новими тарифами?",
            request.message,
        )
        self.assertEqual("Так, перерахувати", request.recalculate_label)
        self.assertEqual("Ні, тільки зберегти", request.save_only_label)
        self.workflow.submit_payment(
            self.workflow.payment_form(period, "electricity").submission(
                PaymentAmountChoice.CUSTOM, "1",
            )
        )

        result = self.workflow.resolve_tariff_recalculation(request.token, True)

        self.assertIn("перераховано", result.notice)
        refreshed = self.workflow.tariff_form()
        changed = next(item for item in refreshed.fields if item.key == rate.key)
        self.assertEqual(rate.initial + Decimal("1"), changed.initial)

    def test_public_tariff_confirmation_recalculates_target_services_despite_payment(self):
        period = self._save_complete_period()
        form = self.workflow.tariff_form()
        water_rate = next(
            item for item in form.fields
            if item.key == "tariff.rate.water.subscription"
        )
        electricity_rate = next(
            item for item in form.fields
            if item.key == "tariff.rate.electricity.day"
        )
        assert water_rate.initial is not None and electricity_rate.initial is not None
        water_before = self.periods.get_utility_details(period, "water")
        electricity_before = self.periods.get_utility_details(period, "electricity")
        assert water_before is not None and electricity_before is not None
        request = self.workflow.submit_tariffs(form.submission({
            water_rate.key: str(water_rate.initial + Decimal("1")),
            electricity_rate.key: str(electricity_rate.initial + Decimal("1")),
        }))
        assert isinstance(request, RecalculationRequest)
        self.workflow.submit_payment(
            self.workflow.payment_form(period, "electricity").submission(
                PaymentAmountChoice.CUSTOM, "1",
            )
        )

        result = self.workflow.resolve_tariff_recalculation(request.token, True)

        water_after = self.periods.get_utility_details(period, "water")
        electricity_after = self.periods.get_utility_details(period, "electricity")
        assert water_after is not None and electricity_after is not None
        self.assertEqual("Тарифи збережено та нарахування за попередній місяць перераховано", result.notice)
        self.assertNotEqual(water_before.calculated, water_after.calculated)
        self.assertNotEqual(electricity_before.lines, electricity_after.lines)
        refreshed = self.workflow.tariff_form()
        self.assertEqual(
            water_rate.initial + Decimal("1"),
            next(item.initial for item in refreshed.fields if item.key == water_rate.key),
        )
        self.assertEqual(
            electricity_rate.initial + Decimal("1"),
            next(item.initial for item in refreshed.fields if item.key == electricity_rate.key),
        )

    def test_tariff_decision_rejects_concurrent_rate_change(self):
        self._save_complete_period()
        form = self.workflow.tariff_form()
        values = {
            item.key: "" if item.initial is None else str(item.initial)
            for item in form.fields
        }
        rate = next(
            item for item in form.fields
            if item.key == "tariff.rate.electricity.day"
        )
        assert rate.initial is not None
        values[rate.key] = str(rate.initial + Decimal("1"))
        request = self.workflow.submit_tariffs(form.submission(values))
        assert isinstance(request, RecalculationRequest)
        SQLiteNormalizedTariffWorkflow(self.connections, clock=lambda: datetime(
            2026, 7, 22, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv")
        )).apply((RateUpdate(
            "electricity", "day", form.effective_period, Decimal("8.88"),
        ),))

        with self.assertRaisesRegex(ConflictError, "Не вдалося зберегти"):
            self.workflow.resolve_tariff_recalculation(
                request.token, recalculate=True,
            )

        refreshed = self.workflow.tariff_form()
        current = next(item for item in refreshed.fields if item.key == rate.key)
        self.assertEqual(Decimal("8.88"), current.initial)

    def test_quantity_default_is_saved_without_recalculation_prompt(self):
        form = self.workflow.quantity_defaults_form()
        field = next(
            item for item in form.fields
            if item.key == "tariff.quantity_default.gas_dist.distribution"
        )

        result = self.workflow.submit_quantity_defaults(
            form.submission({field.key: "71,25"})
        )

        self.assertNotIsInstance(result, RecalculationRequest)
        refreshed = self.workflow.quantity_defaults_form()
        current = next(item for item in refreshed.fields if item.key == field.key)
        self.assertEqual(Decimal("71.25"), current.initial)

    def test_quantity_default_cannot_be_mixed_into_rate_submission(self):
        form = self.workflow.tariff_form()
        rate = next(
            item for item in form.fields
            if item.key == "tariff.rate.electricity.day"
        )
        quantity = next(
            item for item in self.workflow.quantity_defaults_form().fields
            if item.key == "tariff.quantity_default.gas_dist.distribution"
        )
        assert rate.initial is not None
        assert quantity.initial is not None

        with self.assertRaisesRegex(ValidationError, "Невідомі поля тарифів"):
            self.workflow.submit_tariffs(form.submission({
                rate.key: str(rate.initial + Decimal("1")),
                quantity.key: str(quantity.initial + Decimal("1")),
            }))

        refreshed = self.workflow.tariff_form()
        current_rate = next(
            item for item in refreshed.fields if item.key == rate.key
        )
        current_quantity = next(item for item in self.workflow.quantity_defaults_form().fields if item.key == quantity.key)
        self.assertEqual(rate.initial, current_rate.initial)
        self.assertEqual(quantity.initial, current_quantity.initial)

    def test_unchanged_tariff_and_account_forms_report_no_change(self):
        tariff_form = self.workflow.tariff_form()
        account_form = self.workflow.account_form()

        tariff_result = self.workflow.submit_tariffs(
            tariff_form.submission({})
        )
        account_result = self.workflow.submit_accounts(
            account_form.submission({})
        )

        assert isinstance(tariff_result, MutationResult)
        self.assertIn("не змінилися", tariff_result.notice)
        self.assertIn("не змінилися", account_result.notice)

    def test_account_form_includes_custom_service_and_trims_values(self):
        SQLiteUtilityCatalog(self.connections).save(UtilityDefinition(
            key="heating", title="Опалення",
            billing_mode=BillingMode.BILLED_ONLY,
            account_key="heating_account", sort_order=20,
        ))
        SQLiteUtilityCatalog(self.connections).save(UtilityDefinition(
            key="heating_delivery", title="Доставка тепла",
            billing_mode=BillingMode.BILLED_ONLY,
            account_key="heating_account", sort_order=21,
        ))
        form = self.workflow.account_form()
        shared = tuple(
            item for item in form.fields
            if item.key == "account.heating_account"
        )
        self.assertEqual(1, len(shared))
        field = shared[0]
        self.assertIn("Опалення", field.label)
        self.assertIn("Доставка тепла", field.label)

        result = self.workflow.submit_accounts(
            form.submission({field.key: " H-42 "})
        )

        self.assertEqual("Особові рахунки збережено", result.notice)
        refreshed = self.workflow.account_form()
        current = next(item for item in refreshed.fields if item.key == field.key)
        self.assertEqual("H-42", current.initial)

    def test_account_form_rejects_stale_concurrent_update(self):
        form = self.workflow.account_form()
        field = form.fields[0]
        SQLiteAccounts(self.connections).save((
            AccountUpdate(field.account_key, "NEWER"),
        ))

        with self.assertRaisesRegex(ConflictError, "Не вдалося зберегти"):
            self.workflow.submit_accounts(
                form.submission({field.key: "OLDER"})
            )

        refreshed = self.workflow.account_form()
        current = next(item for item in refreshed.fields if item.key == field.key)
        self.assertEqual("NEWER", current.initial)

    def test_dashboard_falls_back_to_latest_period_and_projects_actions(self):
        period = self._save_complete_period()

        screen = self.workflow.dashboard()

        self.assertEqual(period, screen.period)
        self.assertEqual("Поточний стан на Червень 2026", screen.title)
        self.assertTrue(screen.show_details)
        self.assertTrue(screen.show_quick_report)
        electricity = next(
            card for card in screen.cards if card.service_key == "electricity"
        )
        self.assertEqual("Немає нарахування", electricity.status_label)
        self.assertEqual(
            (ActionKey.BILLED,),
            tuple(action.key for action in electricity.actions),
        )
        self.assertEqual(
            ("calculated", "billed"),
            tuple(amount.key for amount in electricity.amounts),
        )
        self.assertEqual("one_per_service", screen.selection_policy)
        self.assertTrue(electricity.amounts[0].selectable)
        self.assertFalse(electricity.amounts[1].selectable)

    def test_dashboard_includes_automatically_calculated_garbage_service(self):
        workflow = build_desktop_workflow(
            self.connections,
            clock=lambda: datetime(
                2026, 8, 22, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv")
            ),
        )
        form = workflow.period_form()
        values = {
            field.key: "10" for group in form.groups for field in group.fields
        }
        workflow.submit_period(form.submission(values))

        garbage = next(
            card for card in workflow.dashboard().cards
            if card.service_key == "garbage"
        )

        self.assertEqual("Вивіз сміття", garbage.title)
        self.assertEqual("Не сплачено", garbage.status_label)
        self.assertEqual(Decimal("47.06"), garbage.amounts[0].value)
        self.assertEqual("Борг рахунку: 47.06 грн", garbage.account_balance_display)
        self.assertEqual((ActionKey.BILLED, ActionKey.PAY, ActionKey.SKIP), tuple(
            action.key for action in garbage.actions
        ))

    def test_dashboard_calls_an_unexpired_payment_amount_due(self):
        workflow = build_desktop_workflow(
            self.connections,
            clock=lambda: datetime(
                2026, 8, 15, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv")
            ),
        )
        form = workflow.period_form()
        values = {
            field.key: "10" for group in form.groups for field in group.fields
        }
        workflow.submit_period(form.submission(values))

        garbage = next(
            card for card in workflow.dashboard().cards
            if card.service_key == "garbage"
        )

        self.assertEqual("До оплати: 47.06 грн", garbage.account_balance_display)

    def test_new_fixed_service_is_calculated_when_period_is_created(self):
        SQLiteUtilityCatalog(self.connections).save(UtilityDefinition(
            key="internet", title="Інтернет", billing_mode=BillingMode.FIXED,
            components=(TariffComponentDefinition(
                "monthly", "Місячна плата", ChargeKind.FIXED,
                rates=(TariffRateDefinition("2026-07", Decimal("250")),),
            ),),
        ))
        workflow = build_desktop_workflow(
            self.connections,
            clock=lambda: datetime(
                2026, 8, 22, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv")
            ),
        )
        form = workflow.period_form()
        values = {
            field.key: "10" for group in form.groups for field in group.fields
        }

        workflow.submit_period(form.submission(values))

        internet = next(
            card for card in workflow.dashboard().cards
            if card.service_key == "internet"
        )
        self.assertEqual(Decimal("250.00"), internet.amounts[0].value)

    def test_empty_dashboard_has_presentation_ready_message(self):
        screen = self.workflow.dashboard()

        self.assertEqual("2026-07", screen.period)
        self.assertFalse(screen.show_details)
        self.assertEqual((), screen.cards)
        assert screen.empty_message is not None
        self.assertIn("Немає даних", screen.empty_message)

    def test_dashboard_payment_reminder_uses_ledger_debt(self):
        with self.connections() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2026-06')")
            conn.execute("""
                INSERT INTO charges
                    (period, service_key, calculated, billed, paid, status)
                VALUES ('2026-06', 'garbage', NULL, '100', '100', 1)
            """)
            conn.commit()

        before_payment = self.workflow.dashboard()
        self.assertTrue(any(
            "термін оплати" in reminder.title
            for reminder in before_payment.reminders
        ))

        form = self.workflow.payment_form("2026-06", "garbage")
        self.workflow.submit_payment(form.submission(
            PaymentAmountChoice.CUSTOM, "100",
        ))
        after_payment = self.workflow.dashboard()
        self.assertFalse(any(
            "термін оплати" in reminder.title
            for reminder in after_payment.reminders
        ))

    def test_partially_paid_dashboard_allows_top_up_without_reset_or_skip(self):
        period = self._save_complete_period()
        billed = self.workflow.billed_form(period, "electricity")
        self.workflow.submit_billed(billed.submission("20"))
        form = self.workflow.payment_form(period, "electricity")
        self.workflow.submit_payment(form.submission(
            PaymentAmountChoice.CUSTOM, "12.34",
        ))

        card = next(
            item for item in self.workflow.dashboard().cards
            if item.service_key == "electricity"
        )

        self.assertEqual("Частково сплачено", card.status_label)
        self.assertEqual(
            (
                ActionKey.BILLED, ActionKey.PAY,
                ActionKey.CANCEL_PAYMENT,
            ),
            tuple(action.key for action in card.actions),
        )

    def test_current_gas_period_can_be_paid_while_account_has_older_debt(self):
        with self.connections() as conn:
            conn.executemany(
                "INSERT INTO periods(period) VALUES (?)",
                (("2026-05",), ("2026-06",)),
            )
            conn.executemany("""
                INSERT INTO charges
                    (period, service_key, calculated, paid, status)
                VALUES (?, ?, ?, '0', 0)
            """, (
                ("2026-05", "gas", "100"),
                ("2026-06", "gas", "40"),
                ("2026-06", "gas_dist", "20"),
            ))
            conn.executemany("""
                INSERT INTO account_payments(
                    account_key, period, amount, paid_date, source_service_key
                ) VALUES (?, ?, ?, '2026-07-10', ?)
            """, (
                ("gas", "2026-05", "50", "gas"),
                ("gas", "2026-06", "40", "gas"),
                ("gas_dist", "2026-06", "20", "gas_dist"),
            ))
            conn.commit()

        gas_cards = [
            card for card in self.workflow.dashboard().cards
            if card.service_key in {"gas", "gas_dist"}
        ]
        self.assertEqual(
            ["За період сплачено", "За період сплачено"],
            [card.status_label for card in gas_cards],
        )
        self.assertEqual(
            ["Борг рахунку: 50.00 грн", None],
            [card.account_balance_display for card in gas_cards],
        )

        form = self.workflow.payment_form("2026-06", "gas")
        outstanding = next(
            option for option in form.options
            if option.choice is PaymentAmountChoice.OUTSTANDING
        )
        self.assertEqual(Decimal("50"), outstanding.amount)
        self.assertTrue(outstanding.selected)

    def test_history_projects_period_totals_statuses_and_actions(self):
        period = self._save_complete_period()
        billed = self.workflow.billed_form(period, "electricity")
        self.workflow.submit_billed(billed.submission("123.45"))
        form = self.workflow.payment_form(period, "electricity")
        self.workflow.submit_payment(form.submission(
            PaymentAmountChoice.CUSTOM, "123.45",
        ))

        screen = self.workflow.history()

        self.assertEqual("Історія платежів та показників", screen.title)
        self.assertIsNone(screen.empty_message)
        row = screen.periods[0]
        self.assertEqual("Червень 2026", row.title)
        self.assertEqual("123.45 грн", row.paid_total_display)
        self.assertEqual(
            (ActionKey.DETAILS,),
            tuple(action.key for action in row.actions),
        )
        electricity = next(
            item for item in row.services if item.title == "Електрика"
        )
        self.assertEqual("123.45 грн", electricity.status_text)
        self.assertIs(StatusTone.PAID, electricity.tone)

    def test_empty_history_has_presentation_ready_message(self):
        screen = self.workflow.history()

        self.assertEqual((), screen.periods)
        self.assertEqual("Історія порожня.", screen.empty_message)

    def test_history_keeps_gas_companies_as_separate_accounts(self):
        with self.connections() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2026-06')")
            conn.executemany("""
                INSERT INTO charges
                    (period, service_key, calculated, paid, status)
                VALUES ('2026-06', ?, ?, '0', 0)
            """, (("gas", "100"), ("gas_dist", "20")))
            conn.executemany("""
                INSERT INTO account_payments(account_key, period, amount, paid_date)
                VALUES (?, '2026-06', ?, '2026-07-10')
            """, (("gas", "100"), ("gas_dist", "20")))
            conn.commit()

        row = self.workflow.history().periods[0]

        self.assertEqual("120.00 грн", row.paid_total_display)
        self.assertEqual(2, len(row.services))
        self.assertEqual(
            ("Газ (Споживання)", "Газ (Розподіл)"),
            tuple(service.title for service in row.services),
        )
        self.assertEqual(
            ("100.00 грн", "20.00 грн"),
            tuple(service.status_text for service in row.services),
        )

    def test_details_projects_summary_readings_lines_and_totals(self):
        period = self._save_complete_period()
        billed = self.workflow.billed_form(period, "electricity")
        self.workflow.submit_billed(billed.submission("100"))
        payment = self.workflow.payment_form(period, "electricity")
        self.workflow.submit_payment(payment.submission(
            PaymentAmountChoice.CUSTOM, "40",
        ))

        screen = self.workflow.details(period)

        self.assertEqual("Деталі рахунків: Червень 2026", screen.title)
        self.assertEqual("РАЗОМ", screen.summary.rows[-1].values[0])
        self.assertIs(RowRole.TOTAL, screen.summary.rows[-1].role)
        self.assertEqual(
            (
                "Рахунок", "Зобов’язання", "Сплачено за період",
                "Зараховано з переплати", "Баланс після періоду", "Статус",
            ),
            screen.settlements.headers,
        )
        electricity_settlement = next(
            row for row in screen.settlements.rows
            if row.values[0] == "Електрика"
        )
        self.assertEqual("40.00 грн", electricity_settlement.values[2])
        self.assertEqual("Борг: 60.00 грн", electricity_settlement.values[4])
        self.assertEqual("Частково сплачено", electricity_settlement.values[5])
        electricity = next(
            tab for tab in screen.utilities if tab.title == "Електрика"
        )
        assert electricity.readings is not None
        self.assertEqual(
            ("Показник", "Поточний", "Попередній", "Різниця"),
            electricity.readings.headers,
        )
        self.assertEqual("10 кВт·год", electricity.readings.rows[0].values[1])
        self.assertIsNotNone(electricity.calculation)
        self.assertNotIn("Статус", dict(electricity.totals))
        self.assertNotIn("Сплачено", dict(electricity.totals))

    def test_screen_models_use_closed_presentation_protocol_types(self):
        period = self._save_complete_period()

        dashboard = self.workflow.dashboard()
        history = self.workflow.history()
        details = self.workflow.details(period)

        self.assertTrue(all(
            isinstance(reminder.tone, ReminderTone)
            for reminder in dashboard.reminders
        ))
        self.assertTrue(all(
            isinstance(card.status_tone, StatusTone)
            and all(
                isinstance(action.key, ActionKey)
                and isinstance(action.tone, ActionTone)
                for action in card.actions
            )
            for card in dashboard.cards
        ))
        self.assertTrue(all(
            all(isinstance(service.tone, StatusTone) for service in item.services)
            and all(
                isinstance(action.key, ActionKey)
                and isinstance(action.tone, ActionTone)
                for action in item.actions
            )
            for item in history.periods
        ))
        tables = (details.summary, details.settlements) + tuple(
            table
            for utility in details.utilities
            for table in (utility.readings, utility.calculation)
            if table is not None
        )
        self.assertTrue(all(
            isinstance(row.role, RowRole)
            for table in tables
            for row in table.rows
        ))

    def test_details_rejects_unknown_period(self):
        with self.assertRaisesRegex(NotFoundError, "Період 2024-01 не знайдено"):
            self.workflow.details("2024-01")

    def test_details_projects_previous_difference_and_billed_only_message(self):
        self._save_complete_period()
        period = "2026-07"
        SQLiteUtilityCatalog(self.connections).save(UtilityDefinition(
            key="heating", title="Опалення",
            billing_mode=BillingMode.BILLED_ONLY, sort_order=20,
        ))
        SQLiteNormalizedPeriodWorkflow(self.connections).save(period, (
            UtilityPeriodInput("electricity", readings=(
                NamedValue("night", Decimal("15")),
                NamedValue("day", Decimal("16")),
            )),
            UtilityPeriodInput(
                "heating", billed=AmountUpdate(Decimal("900")),
            ),
        ))

        screen = self.workflow.details(period)
        electricity = next(
            item for item in screen.utilities if item.title == "Електрика"
        )
        assert electricity.readings is not None
        self.assertEqual("10 кВт·год", electricity.readings.rows[0].values[2])
        self.assertEqual("5 кВт·год", electricity.readings.rows[0].values[3])
        heating = next(item for item in screen.utilities if item.title == "Опалення")
        assert heating.calculation_message is not None
        self.assertIn("рахунку", heating.calculation_message)
        summary = next(
            row.values for row in screen.summary.rows
            if row.values[0] == "Опалення"
        )
        self.assertEqual("За рахунком", summary[2])

    def test_quick_report_projects_copy_actions(self):
        period = self._save_complete_period()

        screen = self.workflow.quick_report(period)

        self.assertEqual("Звіт для месенджерів", screen.window_title)
        self.assertEqual("Передача показників в один клік", screen.title)
        electricity = next(
            card for card in screen.cards if card.title == "Електрика"
        )
        self.assertEqual("10 10", electricity.items[0].text)
        self.assertEqual("Копіювати", screen.copy_label)

    def test_quick_report_rejects_unknown_period(self):
        with self.assertRaisesRegex(NotFoundError, "Період 2024-01 не знайдено"):
            self.workflow.quick_report("2024-01")

    def test_export_form_builds_workbook_artifact(self):
        period = self._save_complete_period()
        form = self.workflow.export_form()

        self.assertEqual((period,), form.periods)
        self.assertEqual(period, form.default_start)
        self.assertEqual(period, form.default_end)
        artifact = self.workflow.build_export(
            form.submission(period, period)
        )

        self.assertEqual(
            f"Комуналка_експорт_{period}_to_{period}.xlsx",
            artifact.suggested_filename,
        )
        assert isinstance(artifact.workbook, openpyxl.Workbook)
        self.assertIn("Періоди", artifact.workbook.sheetnames)
        self.assertIn("Розрахунки", artifact.workbook.sheetnames)

    def test_export_rejects_empty_history_and_reversed_range(self):
        with self.assertRaisesRegex(NotFoundError, "Немає записів"):
            self.workflow.export_form()

        period = self._save_complete_period()
        form = self.workflow.export_form()
        with self.assertRaises(ValidationError) as raised:
            self.workflow.build_export(form.submission("2026-07", period))
        self.assertEqual("export.start_period", raised.exception.fields[0].field)

        with self.assertRaises(ValidationError) as missing:
            self.workflow.build_export(form.submission("", period))
        self.assertEqual("export.start_period", missing.exception.fields[0].field)

    def test_export_builder_failure_is_mapped_to_typed_conflict(self):
        period = self._save_complete_period()
        workflow = build_desktop_workflow(
            self.connections,
            clock=lambda: datetime(
                2026, 7, 22, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv")
            ),
            export_builder=lambda *_args: (_ for _ in ()).throw(
                RuntimeError("boom")
            ),
        )
        form = workflow.export_form()

        with self.assertRaisesRegex(ConflictError, "Excel"):
            workflow.build_export(form.submission(period, period))

    def test_data_table_rejects_mismatched_row_width(self):
        with self.assertRaisesRegex(ValueError, "row width"):
            DataTable(("one", "two"), (DataRow(("only one",)),))

    def _save_complete_period(self):
        form = self.workflow.period_form()
        values = {
            field.key: "10" for group in form.groups for field in group.fields
        }
        self.workflow.submit_period(form.submission(values))
        return form.period

    def _workflow_at(self, year, month, day):
        return build_desktop_workflow(
            self.connections,
            clock=lambda: datetime(
                year, month, day, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv"),
            ),
        )

    def _create_outstanding_garbage(self):
        period = "2026-06"
        with self.connections() as conn:
            conn.execute("INSERT INTO periods(period) VALUES (?)", (period,))
            conn.execute("""
                INSERT INTO charges
                    (period, service_key, calculated, billed, paid, status)
                VALUES (?, 'garbage', NULL, '100', '0', 0)
            """, (period,))
            conn.commit()
        return period


if __name__ == "__main__":
    unittest.main()
