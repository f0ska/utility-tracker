import os
import unittest
from decimal import Decimal
from typing import cast

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QLineEdit,
    QPushButton,
    QWidget,
)

from application.desktop_contract import (
    ActionKey,
    ConflictError,
    FieldProblem,
    MutationResult,
    PeriodFormMode,
    RecalculationRequest,
    RefreshTarget,
    TariffRefreshContext,
    ValidationError,
)
from qt_ui.bootstrap import create_qt_application
from qt_ui.shell import QtShell, ShellWorkflows
from tests.parity.billing_form_cases import billed_form, payment_form
from tests.parity.dashboard_cases import (
    StubDashboardWorkflow,
    maximal_dashboard_screen,
)
from tests.parity.details_cases import maximal_details_screen
from tests.parity.history_cases import maximal_history_screen
from tests.parity.ledger_form_cases import (
    balance_adjustment_form,
    payment_cancellation_form,
)
from tests.parity.period_form_cases import period_form
from tests.parity.reporting_cases import export_form, quick_report_screen
from tests.parity.settings_form_cases import account_form, tariff_form


class StubReadWorkflow(StubDashboardWorkflow):
    def validate_context(self, context):
        if context is not None:
            raise ConflictError('Stale test context')

    def __init__(self):
        super().__init__(maximal_dashboard_screen())
        self.details_periods: list[str] = []
        self.period_form_periods: list[str | None] = []
        self.period_submissions = []
        self.dashboard_calls = 0
        self.period_error: ValidationError | None = None
        self.billing_calls = []
        self.settings_calls = []
        self.tariff_response: MutationResult | RecalculationRequest = (
            self._settings_result(
            "Тарифи збережено",
            RefreshTarget.TARIFFS,
            )
        )

    def dashboard(self):
        self.dashboard_calls += 1
        return super().dashboard()

    def details(self, period: str):
        self.details_periods.append(period)
        return maximal_details_screen()

    def history(self):
        return maximal_history_screen()

    def quick_report(self, period: str):
        self.quick_report_period = period
        return quick_report_screen()

    def export_form(self):
        return export_form()

    def period_form(self, period: str | None = None):
        self.period_form_periods.append(period)
        return period_form(
            PeriodFormMode.AMEND if period else PeriodFormMode.CREATE,
            period or "2026-07",
        )

    def submit_period(self, command):
        if self.period_error is not None:
            raise self.period_error
        self.period_submissions.append(command)
        return MutationResult(
            "Показники збережено",
            frozenset({RefreshTarget.DASHBOARD, RefreshTarget.HISTORY}),
        )

    def billed_form(self, period, service_key):
        self.billing_calls.append(("billed_form", period, service_key))
        return billed_form()

    def submit_billed(self, command):
        self.billing_calls.append(("submit_billed", command))
        return self._billing_result("Нарахування збережено")

    def payment_form(self, period, service_key):
        self.billing_calls.append(("payment_form", period, service_key))
        return payment_form()

    def submit_payment(self, command):
        self.billing_calls.append(("submit_payment", command))
        return self._billing_result("Оплату збережено")

    def skip_payment(self, period, service_key):
        self.billing_calls.append(("skip", period, service_key))
        return self._billing_result("Пропущено")

    def cancel_skip(self, period, service_key):
        self.billing_calls.append(("cancel_skip", period, service_key))
        return self._billing_result("Пропуск скасовано")

    def payment_cancellation_form(self, period, service_key):
        self.billing_calls.append(
            ("payment_cancellation_form", period, service_key)
        )
        return payment_cancellation_form()

    def cancel_payment(self, command):
        self.billing_calls.append(("cancel_payment", command))
        return self._billing_result("Оплату скасовано")

    def balance_adjustment_form(self, account_key):
        self.billing_calls.append(("adjustment_form", account_key))
        return balance_adjustment_form()

    def submit_balance_adjustment(self, command):
        self.billing_calls.append(("submit_adjustment", command))
        return MutationResult(
            "Баланс скориговано",
            frozenset({
                RefreshTarget.ACCOUNTS,
                RefreshTarget.DASHBOARD,
                RefreshTarget.HISTORY,
            }),
        )

    def cancel_balance_adjustment(self, command):
        self.billing_calls.append(("cancel_adjustment", command))
        return MutationResult(
            "Коригування скасовано",
            frozenset({
                RefreshTarget.ACCOUNTS,
                RefreshTarget.DASHBOARD,
                RefreshTarget.HISTORY,
            }),
        )

    def tariff_form(self, effective_date=None, account_key=None):
        del effective_date, account_key
        return tariff_form()

    def submit_tariffs(self, command):
        self.settings_calls.append(("submit_tariffs", command))
        return self.tariff_response

    def resolve_tariff_recalculation(self, token, recalculate):
        self.settings_calls.append(("resolve", token, recalculate))
        return self._settings_result(
            "Тарифи перераховано",
            RefreshTarget.TARIFFS,
        )

    def cancel_confirmation(self, token):
        self.settings_calls.append(("cancel_confirmation", token))

    def account_form(self):
        return account_form()

    def submit_accounts(self, command):
        self.settings_calls.append(("submit_accounts", command))
        return self._settings_result(
            "Рахунки збережено",
            RefreshTarget.ACCOUNTS,
        )

    @staticmethod
    def _billing_result(notice):
        return MutationResult(
            notice,
            frozenset({RefreshTarget.DASHBOARD, RefreshTarget.HISTORY}),
        )

    @staticmethod
    def _settings_result(notice, target):
        return MutationResult(notice, frozenset({target}))


class RecordingDialogs:
    def __init__(self):
        self.calls: list[tuple[str, str, str]] = []

    def show_info(
        self,
        parent: QWidget,
        title: str,
        message: str,
    ) -> None:
        del parent
        self.calls.append(("info", title, message))

    def show_error(
        self,
        parent: QWidget,
        title: str,
        message: str,
    ) -> None:
        del parent
        self.calls.append(("error", title, message))


class QtShellConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(["qt-shell-test"])

    def setUp(self):
        self.workflow = StubReadWorkflow()
        self.dialogs = RecordingDialogs()
        self.shell = QtShell(
            cast(ShellWorkflows, self.workflow),
            self.dialogs,
        )
        self.shell.show()
        self.application.processEvents()

    def test_sidebar_route_pixels_palette_and_failure_order(self):
        from unittest.mock import patch

        from PySide6.QtGui import QColor, QIcon, QPalette

        from application.desktop_contract import DesktopWorkflowError
        from tests.qt_household_conformance import QtHouseholdConformanceTests
        fixture = QtHouseholdConformanceTests('runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.shell.close()
        self.shell = QtShell(fixture.workflow, self.dialogs)
        self.shell.show()
        self.application.processEvents()

        def colors(button, mode=QIcon.Mode.Normal):
            image = button.icon().pixmap(button.iconSize(), mode).toImage()
            return {(image.pixelColor(x,y).red(), image.pixelColor(x,y).green(), image.pixelColor(x,y).blue())
                    for y in range(image.height()) for x in range(image.width()) if image.pixelColor(x,y).alpha() > 128}

        def check(route):
            self.assertEqual(route, self.shell.current_route)
            for key, button in self.shell._route_buttons.items():
                pixels = colors(button)
                self.assertTrue(pixels)
                expected = QColor('#3b82f6') if key == route else button.palette().color(QPalette.ColorRole.ButtonText)
                self.assertTrue(all(abs(actual-wanted) <= 2 for pixel in pixels for actual,wanted in zip(pixel, (expected.red(),expected.green(),expected.blue()))))
                self.assertEqual(pixels, colors(button, QIcon.Mode.Active))
                self.assertEqual(pixels, colors(button, QIcon.Mode.Selected))
                self.assertEqual(18, button.iconSize().width())
                # Independently render original document on a fixed 18px image to detect cropped/scaled glyphs.
                from PySide6.QtGui import QImage, QPainter
                from PySide6.QtSvg import QSvgRenderer

                from presentation.sidebar_icons import SIDEBAR_ICONS
                from qt_packaging import resource_path
                reference = QImage(18, 18, QImage.Format.Format_ARGB32_Premultiplied)
                reference.fill(0)
                painter = QPainter(reference)
                QSvgRenderer(resource_path(SIDEBAR_ICONS[key]).read_bytes()).render(painter)
                painter.end()
                actual = button.icon().pixmap(button.iconSize(), 1.0).toImage()
                expected_mask = {(x,y) for x in range(18) for y in range(18) if reference.pixelColor(x,y).alpha() > 128}
                actual_mask = {(x,y) for x in range(18) for y in range(18) if actual.pixelColor(x,y).alpha() > 128}
                self.assertLessEqual(len(expected_mask ^ actual_mask), 12)


        check('dashboard')
        for route in ('history','tariffs','accounts','meters','services','dashboard'):
            self.shell._route_buttons[route].click()
            self.application.processEvents()
            check(route)
        for key in ('', fixture.a):
            selector = self.shell.household_shell.selector
            selector.setCurrentIndex(selector.findData(key))
            self.application.processEvents()
            check('dashboard')
        self.shell._open_details('2026-01', 'dashboard')
        check('details')
        self.shell.close_details()
        check('dashboard')
        self.shell.show_history()
        self.shell._open_details('2026-01', 'history')
        check('details')
        self.shell.close_details()
        check('history')
        with patch.object(self.shell.dashboard, 'refresh', side_effect=DesktopWorkflowError('fixture dashboard failure')):
            self.shell.show_dashboard()
        check('dashboard')
        self.assertIn('fixture dashboard failure', self.dialogs.calls[-1][2])
        self.assertEqual(self.shell._dashboard_index, self.shell._stack.currentIndex())
        with patch.object(self.shell.history, 'refresh', side_effect=DesktopWorkflowError('fixture history failure')):
            self.shell.show_history()
        check('dashboard')
        self.assertIn('fixture history failure', self.dialogs.calls[-1][2])
        self.assertEqual(self.shell._dashboard_index, self.shell._stack.currentIndex())
        self.shell.setStyleSheet('')
        for button in self.shell._route_buttons.values():
            palette = button.palette()
            palette.setColor(QPalette.ColorRole.ButtonText, QColor('#8a6531'))
            button.setPalette(palette)
        self.application.processEvents()
        check('dashboard')
        self.assertIn((138,101,49), colors(self.shell._route_buttons['history']))
        for button in self.shell._route_buttons.values():
            button.setEnabled(False)
            expected = button.palette().color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText)
            self.assertTrue(all(abs(actual-wanted) <= 2 for pixel in colors(button, QIcon.Mode.Disabled) for actual,wanted in zip(pixel, (expected.red(),expected.green(),expected.blue()))))
            button.setEnabled(True)
        check('dashboard')

    def tearDown(self):
        for widget in self.application.topLevelWidgets():
            if isinstance(widget, QDialog):
                widget.close()
                widget.deleteLater()
        self.shell.close()
        self.shell.deleteLater()
        self.application.processEvents()

    def test_dashboard_details_and_back_navigation(self):
        details = self.shell.findChild(QPushButton, "details")
        assert details is not None
        details.click()
        self.application.processEvents()
        self.assertEqual(["2026-06"], self.workflow.details_periods)
        self.assertEqual("details", self.shell.current_route)

        back = self.shell.findChild(QPushButton, "details-back")
        assert back is not None
        back.click()
        self.application.processEvents()
        self.assertEqual("dashboard", self.shell.current_route)

    def test_quick_report_is_real_and_copy_amount_is_exact(self):
        report = self.shell.findChild(QPushButton, "quick-report")
        assert report is not None
        report.click()
        self.application.processEvents()
        self.assertEqual("2026-06", self.workflow.quick_report_period)
        dialogs = [
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible()
        ]
        self.assertEqual(1, len(dialogs))

        self.shell.copy_amount(Decimal("12.50"))
        self.assertEqual("12.50", QApplication.clipboard().text())

    def test_history_details_back_navigation_and_export_form(self):
        history = self.shell.findChild(QPushButton, "route-history")
        assert history is not None
        history.click()
        self.application.processEvents()
        self.assertEqual("history", self.shell.current_route)

        details = [
            button for button in self.shell.history.widget.findChildren(
                QPushButton
            )
            if button.text() == "Детально"
        ][0]
        details.click()
        self.application.processEvents()
        self.assertEqual("details", self.shell.current_route)
        back = self.shell.findChild(QPushButton, "details-back")
        assert back is not None
        back.click()
        self.application.processEvents()
        self.assertEqual("history", self.shell.current_route)

        export = self.shell.findChild(QPushButton, "history-export")
        assert export is not None
        export.click()
        self.application.processEvents()
        dialogs = [
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible()
        ]
        self.assertEqual(1, len(dialogs))

    def test_period_form_submits_and_applies_refreshes(self):
        readings = self.shell.findChild(QPushButton, "open-period-form")
        assert readings is not None
        readings.click()
        self.application.processEvents()
        self.assertEqual([None], self.workflow.period_form_periods)
        dialog = [
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible()
        ][0]
        submit = dialog.findChild(QPushButton, "period-submit")
        assert submit is not None
        submit.click()
        self.application.processEvents()

        self.assertEqual(1, len(self.workflow.period_submissions))
        self.assertEqual(2, self.workflow.dashboard_calls)
        self.assertFalse(dialog.isVisible())

    def test_period_validation_keeps_dialog_open_and_focuses_field(self):
        self.workflow.period_error = ValidationError(
            "Некоректне значення",
            (FieldProblem(
                "gas_dist.quantity.distribution",
                "Обов’язкове поле",
            ),),
        )
        self.shell.open_period_form("2026-06")
        self.application.processEvents()
        dialog = [
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible()
        ][0]
        submit = dialog.findChild(QPushButton, "period-submit")
        assert submit is not None
        submit.click()
        self.application.processEvents()

        self.assertTrue(dialog.isVisible())
        self.assertEqual(
            ("error", "Помилка", "Некоректне значення"),
            self.dialogs.calls[-1],
        )
        self.assertEqual(
            "gas_dist.quantity.distribution",
            dialog.focusWidget().objectName(),
        )

    def test_billed_and_payment_dashboard_actions_open_real_forms(self):
        self.shell.perform_dashboard_action(
            ActionKey.BILLED, "2026-06", "water"
        )
        self.application.processEvents()
        billed = [
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible()
        ][0]
        submit = billed.findChild(QPushButton, "billed-submit")
        assert submit is not None
        submit.click()

        self.shell.perform_dashboard_action(
            ActionKey.PAY, "2026-06", "gas"
        )
        self.application.processEvents()
        payment = [
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible()
        ][0]
        submit = payment.findChild(QPushButton, "payment-submit")
        assert submit is not None
        submit.click()

        self.assertEqual(
            ["billed_form", "submit_billed", "payment_form", "submit_payment"],
            [call[0] for call in self.workflow.billing_calls],
        )

    def test_skip_cancel_skip_and_payment_cancellation_are_real(self):
        self.shell.perform_dashboard_action(
            ActionKey.SKIP, "2026-06", "gas"
        )
        self.shell.perform_dashboard_action(
            ActionKey.CANCEL_SKIP, "2026-06", "gas"
        )
        self.shell.perform_dashboard_action(
            ActionKey.CANCEL_PAYMENT, "2026-06", "gas"
        )
        self.application.processEvents()
        cancellation = [
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible()
        ][0]
        reason = cancellation.findChild(
            QLineEdit, "payment_cancellation.reason"
        )
        assert reason is not None
        reason.setText("Помилка")
        submit = cancellation.findChild(
            QPushButton, "payment-cancellation-submit"
        )
        assert submit is not None
        submit.click()

        self.assertEqual(
            [
                "skip",
                "cancel_skip",
                "payment_cancellation_form",
                "cancel_payment",
            ],
            [call[0] for call in self.workflow.billing_calls],
        )
        self.assertEqual(
            ["Пропущено", "Пропуск скасовано", "Оплату скасовано"],
            [
                message
                for kind, title, message in self.dialogs.calls
                if kind == "info" and title == "Успішно"
            ],
        )

    def test_tariffs_accounts_routes_and_submissions_are_real(self):
        tariffs = self.shell.findChild(QPushButton, "route-tariffs")
        assert tariffs is not None
        tariffs.click()
        self.assertEqual("tariffs", self.shell.current_route)
        submit = self.shell.findChild(QPushButton, "tariffs-submit")
        assert submit is not None
        submit.click()

        accounts = self.shell.findChild(QPushButton, "route-accounts")
        assert accounts is not None
        accounts.click()
        self.assertEqual("accounts", self.shell.current_route)
        submit = self.shell.findChild(QPushButton, "accounts-submit")
        assert submit is not None
        submit.click()
        adjustment = next(
            button for button in self.shell.findChildren(QPushButton)
            if button.text() == "Скоригувати баланс"
        )
        adjustment.click()

        self.assertEqual(
            ["submit_tariffs", "submit_accounts"],
            [call[0] for call in self.workflow.settings_calls],
        )
        self.assertIn(
            ("adjustment_form", "gas_supply"),
            self.workflow.billing_calls,
        )

    def test_tariff_success_refreshes_the_persisted_editor_for_direct_and_recalculated_save(self):
        refreshed = []
        self.shell.tariffs.refresh_editor = lambda account_key, effective_date: refreshed.append((account_key, effective_date))
        context = TariffRefreshContext("water", "2026-06-15")
        self.workflow.tariff_response = MutationResult(
            "Тарифи збережено", frozenset({RefreshTarget.TARIFFS}), context,
        )

        self.shell.submit_tariff_form(tariff_form().submission({}))
        self.assertEqual([("water", "2026-06-15")], refreshed)

        self.workflow.tariff_response = RecalculationRequest(
            "token", "Тарифи", "Перерахувати?", "Так", "Ні",
        )
        self.workflow.resolve_tariff_recalculation = lambda token, recalculate: MutationResult(
            "Перераховано", frozenset({RefreshTarget.TARIFFS}), context,
        )
        self.shell.submit_tariff_form(tariff_form().submission({}))
        self.shell._resolve_recalculation("token", True)
        self.assertEqual(
            [("water", "2026-06-15"), ("water", "2026-06-15")], refreshed,
        )

    def test_tariff_success_without_context_refreshes_only_overview_without_error(self):
        refreshed = []
        self.shell.tariffs.refresh = lambda: refreshed.append("overview")
        self.shell.tariffs.refresh_editor = lambda account_key, effective_date: refreshed.append(
            ("editor", account_key, effective_date),
        )
        self.workflow.tariff_response = MutationResult(
            "Тарифи збережено", frozenset({RefreshTarget.TARIFFS}),
        )

        self.shell.submit_tariff_form(tariff_form().submission({}))

        self.assertEqual(["overview"], refreshed)
        self.assertEqual(
            [("info", "Інформація", "Тарифи збережено")], self.dialogs.calls,
        )

    def test_balance_adjustment_and_reversal_are_real(self):
        self.shell.open_balance_adjustment("waste")
        self.application.processEvents()
        adjustment = [
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible()
        ][0]
        amount = adjustment.findChild(
            QLineEdit, "balance_adjustment.amount"
        )
        reason = adjustment.findChild(
            QLineEdit, "balance_adjustment.reason"
        )
        assert amount is not None and reason is not None
        amount.setText("10")
        reason.setText("Корекція")
        submit = adjustment.findChild(QPushButton, "adjustment-submit")
        assert submit is not None
        submit.click()
        self.assertIn(
            "submit_adjustment",
            [call[0] for call in self.workflow.billing_calls],
        )

        self.shell.open_balance_adjustment("waste")
        self.application.processEvents()
        parent = [
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible()
        ][0]
        reverse = next(
            button for button in parent.findChildren(QPushButton)
            if button.property("adjustmentId") == 21
        )
        reverse.click()
        self.application.processEvents()
        cancellation = [
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog)
            and widget.isVisible()
            and widget is not parent
        ][0]
        reason = cancellation.findChild(
            QLineEdit, "balance_adjustment.cancellation_reason"
        )
        assert reason is not None
        reason.setText("Дублікат")
        submit = cancellation.findChild(
            QPushButton, "adjustment-cancellation-submit"
        )
        assert submit is not None
        submit.click()
        self.assertIn(
            "cancel_adjustment",
            [call[0] for call in self.workflow.billing_calls],
        )
        self.assertFalse(parent.isVisible())

    def test_tariff_recalculation_resolves_exact_token(self):
        self.workflow.tariff_response = RecalculationRequest(
            "token-123",
            "Зміна тарифів",
            "Перерахувати?",
            "Так, перерахувати",
            "Ні, тільки зберегти",
        )
        self.shell.show_tariffs()
        submit = self.shell.findChild(QPushButton, "tariffs-submit")
        assert submit is not None
        submit.click()
        self.application.processEvents()
        prompt = [
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible()
        ][0]
        recalculate = prompt.findChild(QPushButton, "recalculate")
        assert recalculate is not None
        recalculate.click()

        self.assertIn(
            ("resolve", "token-123", True),
            self.workflow.settings_calls,
        )
        self.assertFalse(prompt.isVisible())


if __name__ == "__main__":
    unittest.main()
