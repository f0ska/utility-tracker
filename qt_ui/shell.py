from collections.abc import Callable
from decimal import Decimal
from typing import Protocol

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from application.desktop_contract import (
    ActionKey,
    ConflictError,
    DesktopWorkflowError,
    ExportArtifact,
    LegacySubmitTariffs,
    MutationResult,
    RecalculationRequest,
    RefreshTarget,
    SubmitAccounts,
    SubmitBalanceAdjustment,
    SubmitBalanceAdjustmentCancellation,
    SubmitBilled,
    SubmitExport,
    SubmitPayment,
    SubmitPaymentCancellation,
    SubmitPeriod,
    SubmitQuantityDefaults,
    SubmitTariffs,
    ValidationError,
)
from application.desktop_interfaces import DesktopWorkflows
from qt_ui.sidebar_icons import SidebarButton
from qt_ui.accounts import QtAccounts
from qt_ui.billing_forms import QtBilledForm, QtPaymentForm
from qt_ui.dashboard import QtDashboard
from qt_ui.details import QtDetails
from qt_ui.effects import QtShellEffects
from qt_ui.history import QtHistory
from qt_ui.households import QtHouseholdServices, QtHouseholdShell
from qt_ui.ledger_forms import (
    QtBalanceAdjustmentCancellationForm,
    QtBalanceAdjustmentForm,
    QtPaymentCancellationForm,
)
from qt_ui.metering import QtMetering
from qt_ui.period_form import QtPeriodForm
from qt_ui.reporting_forms import QtExportForm, QtQuickReport
from qt_ui.styles import QT_STYLE
from qt_ui.tariffs import QtRecalculationPrompt, QtTariffs


class ShellDialogs(Protocol):
    def show_info(self, parent: QWidget, title: str, message: str) -> None: ...

    def show_error(self, parent: QWidget, title: str, message: str) -> None: ...


class ShellEffects(Protocol):
    def copy(self, text: str) -> None: ...

    def save_export(
        self,
        parent: QWidget,
        artifact: ExportArtifact,
    ) -> None: ...


class ShellWorkflows(DesktopWorkflows, Protocol):
    pass

class QtMessageDialogs:
    def show_info(
        self,
        parent: QWidget,
        title: str,
        message: str,
    ) -> None:
        QMessageBox.information(parent, title, message)

    def show_error(
        self,
        parent: QWidget,
        title: str,
        message: str,
    ) -> None:
        QMessageBox.critical(parent, title, message)


class QtShell(QMainWindow):
    """Qt shell orchestrating read, reporting, period, and billing workflows."""

    def __init__(
        self,
        workflows: ShellWorkflows,
        dialogs: ShellDialogs | None = None,
        effects: ShellEffects | None = None,
    ):
        super().__init__()
        self._workflows = workflows
        self._dialogs = dialogs or QtMessageDialogs()
        self._effects = effects or QtShellEffects(self._dialogs)
        self._route = "dashboard"
        self._details_origin = "dashboard"
        self._details_period: str | None = None
        self._dialogs_in_use: list[QWidget] = []
        self.setWindowTitle("UtilityTracker")
        self.setMinimumSize(900, 640)
        self.resize(1200, 800)
        self.setStyleSheet(QT_STYLE)

        root = QWidget()
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        root_layout.addWidget(self._build_sidebar())

        self._stack = QStackedWidget()
        self.dashboard = QtDashboard(workflows, self)
        self.history = QtHistory(workflows, self)
        self.details = QtDetails(self)
        self.tariffs = QtTariffs(workflows, self)
        self.accounts = QtAccounts(workflows, self)
        self.meters = QtMetering(workflows, lambda result: self._apply_refreshes(result.refresh))
        self._meters_index = self._stack.addWidget(self.meters.widget)
        self._dashboard_index = self._stack.addWidget(self.dashboard.widget)
        self._history_index = self._stack.addWidget(self.history.widget)
        self._details_index = self._stack.addWidget(self.details.widget)
        self._tariffs_index = self._stack.addWidget(self.tariffs.widget)
        self._accounts_index = self._stack.addWidget(self.accounts.widget)
        root_layout.addWidget(self._stack, 1)
        self.setCentralWidget(root)
        self.services = QtHouseholdServices(workflows, self._household_changed)
        self._services_index = self._stack.addWidget(self.services.widget)
        self._sync_route_icons()
        self.refresh_dashboard()

    def _sync_route_icons(self):
        for route, button in self._route_buttons.items():
            button.set_route_selected(route == self._route)

    def _household_changed(self):
        self.household_shell.refresh()
        self.services.refresh()
        self.accounts.refresh()
        self.tariffs.refresh()
        if self.meters._creation_context != getattr(self._workflows, 'context', None):
            old = self.meters
            index = self._stack.indexOf(old.widget)
            self._stack.removeWidget(old.widget)
            self.meters = QtMetering(self._workflows, lambda result: self._apply_refreshes(result.refresh))
            self._meters_index = self._stack.insertWidget(index, self.meters.widget)
        self.meters.refresh()
        self.history.refresh()
        self.show_dashboard()

    def show_services(self):
        self.services.refresh()
        self._route = 'services'
        self._sync_route_icons()
        self._stack.setCurrentIndex(self._services_index)

    @property
    def current_route(self) -> str:
        return self._route

    def _build_sidebar(self) -> QWidget:
        self._route_buttons = {}
        sidebar = QWidget()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(200)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(16, 20, 16, 20)
        title = QLabel("UtilityTracker")
        title.setProperty("role", "sidebar-title")
        layout.addWidget(title)
        if hasattr(self._workflows, 'list_households'):
            self.household_shell = QtHouseholdShell(self._workflows, self._household_changed)
            self.household_shell.refresh()
            layout.addWidget(self.household_shell.widget)
            services = SidebarButton("services", "Послуги")
            self._route_buttons["services"] = services
            services.setObjectName('route-services')
            services.clicked.connect(self.show_services)
            layout.addWidget(services)

        dashboard = SidebarButton("dashboard", "Панель")
        self._route_buttons["dashboard"] = dashboard
        dashboard.setObjectName("route-dashboard")
        dashboard.clicked.connect(
            lambda _checked=False: self.show_dashboard()
        )
        layout.addWidget(dashboard)
        history = SidebarButton("history", "Історія")
        self._route_buttons["history"] = history
        history.setObjectName("route-history")
        history.clicked.connect(
            lambda _checked=False: self.show_history()
        )
        layout.addWidget(history)
        tariffs = SidebarButton("tariffs", "Тарифи")
        self._route_buttons["tariffs"] = tariffs
        tariffs.setObjectName("route-tariffs")
        tariffs.clicked.connect(
            lambda _checked=False: self.show_tariffs()
        )
        layout.addWidget(tariffs)
        accounts = SidebarButton("accounts", "Рахунки")
        self._route_buttons["accounts"] = accounts
        accounts.setObjectName("route-accounts")
        accounts.clicked.connect(
            lambda _checked=False: self.show_accounts()
        )
        layout.addWidget(accounts)
        meters = SidebarButton("meters", "Лічильники")
        self._route_buttons["meters"] = meters
        meters.setObjectName("route-meters")
        meters.clicked.connect(self.show_meters)
        layout.addWidget(meters)
        layout.addStretch(1)
        readings = QPushButton("Показники")
        readings.setObjectName("open-period-form")
        readings.clicked.connect(
            lambda _checked=False: self.open_period_form()
        )
        layout.addWidget(readings)
        preview = QLabel("Qt preview")
        preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        preview.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Fixed,
        )
        layout.addWidget(preview)
        return sidebar

    def refresh_dashboard(self) -> None:
        try:
            self.dashboard.refresh()
        except DesktopWorkflowError as error:
            self._dialogs.show_error(self, "Помилка", str(error))

    def show_dashboard(self) -> None:
        self._route = "dashboard"
        self._sync_route_icons()
        self._stack.setCurrentIndex(self._dashboard_index)
        self.refresh_dashboard()

    def show_history(self) -> None:
        try:
            self.history.refresh()
        except DesktopWorkflowError as error:
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._route = "history"
        self._sync_route_icons()
        self._stack.setCurrentIndex(self._history_index)

    def show_tariffs(self) -> None:
        try:
            self.tariffs.refresh()
        except (DesktopWorkflowError, ValueError) as error:
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._route = "tariffs"
        self._sync_route_icons()
        self._stack.setCurrentIndex(self._tariffs_index)

    def show_meters(self) -> None:
        try:
            self.meters.refresh()
        except DesktopWorkflowError as error:
            self._dialogs.show_error(self, 'Помилка', str(error))
            return
        self._route = 'meters'
        self._sync_route_icons()
        self._stack.setCurrentIndex(self._meters_index)

    def show_accounts(self) -> None:
        try:
            self.accounts.refresh()
        except (DesktopWorkflowError, ValueError) as error:
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._route = "accounts"
        self._sync_route_icons()
        self._stack.setCurrentIndex(self._accounts_index)

    def _validate_retained_context(self, context):
        try:
            self._workflows.validate_context(context)
        except DesktopWorkflowError as error:
            self._dialogs.show_error(self, "Помилка", str(error))
            return False
        return True

    def open_retained_dashboard_details(self, period, context):
        if self._validate_retained_context(context):
            self.open_dashboard_details(period)

    def open_retained_history_details(self, period, context):
        if self._validate_retained_context(context):
            self.open_history_details(period)

    def open_retained_quick_report(self, period, context):
        if self._validate_retained_context(context):
            self.open_quick_report(period)

    def open_retained_history_export(self, context):
        if self._validate_retained_context(context):
            self.open_history_export()

    def copy_retained_amount(self, amount, context):
        if self._validate_retained_context(context):
            self.copy_amount(amount)

    def open_dashboard_details(self, period: str) -> None:
        self._open_details(period, "dashboard")

    def open_history_details(self, period: str) -> None:
        self._open_details(period, "history")

    def _open_details(self, period: str, origin: str) -> None:
        try:
            screen = self._workflows.details(period)
            self.details.show(screen)
        except DesktopWorkflowError as error:
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._details_origin = origin
        self._details_period = period
        self._route = "details"
        self._sync_route_icons()
        self._stack.setCurrentIndex(self._details_index)

    def close_details(self) -> None:
        if self._details_origin == "history":
            self.show_history()
        else:
            self.show_dashboard()

    def open_quick_report(self, period: str) -> None:
        try:
            screen = self._workflows.quick_report(period)
            context = screen.context
            def copy(text):
                if not self._validate_retained_context(context):
                    return False
                self._effects.copy(text)
                return True
            dialog = QtQuickReport(screen, copy, self)
        except DesktopWorkflowError as error:
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._show_dialog(dialog)

    def open_history_export(self) -> None:
        try:
            form = self._workflows.export_form()
            dialog = QtExportForm(form, self._submit_export, self)
        except (DesktopWorkflowError, ValueError) as error:
            self._dialogs.show_error(self, "Помилка експорту", str(error))
            return
        self._show_dialog(dialog)

    def open_period_form(self, period: str | None = None) -> None:
        try:
            form = self._workflows.period_form(period)
            dialog: QtPeriodForm
            dialog = QtPeriodForm(
                form,
                lambda command: self._submit_period(dialog, command),
                self,
            )
        except (DesktopWorkflowError, ValueError) as error:
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._show_dialog(dialog)

    def _submit_period(
        self,
        dialog: QtPeriodForm,
        command: SubmitPeriod,
    ) -> None:
        try:
            result = self._workflows.submit_period(command)
        except DesktopWorkflowError as error:
            if isinstance(error, ConflictError):
                dialog.mark_stale()
            if isinstance(error, ValidationError):
                for problem in error.fields:
                    if dialog.focus_field(problem.field):
                        break
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._apply_refreshes(result.refresh)
        dialog.accept()

    def _apply_refreshes(
        self,
        targets: frozenset[RefreshTarget],
        tariff_refresh=None,
    ) -> None:
        requested = set(targets)
        if RefreshTarget.METERS in requested:
            self.meters.refresh()
        if RefreshTarget.ACCOUNTS in requested:
            try:
                self.accounts.refresh()
            except (DesktopWorkflowError, ValueError) as error:
                self._dialogs.show_error(self, "Помилка", str(error))
        if RefreshTarget.DASHBOARD in requested:
            self.refresh_dashboard()
        if RefreshTarget.HISTORY in requested:
            try:
                self.history.refresh()
            except DesktopWorkflowError as error:
                self._dialogs.show_error(self, "Помилка", str(error))
        if RefreshTarget.TARIFFS in requested:
            try:
                self.tariffs.refresh()
            except (DesktopWorkflowError, ValueError) as error:
                self._dialogs.show_error(self, "Помилка", str(error))
        if tariff_refresh is not None:
            try:
                self.tariffs.refresh_editor(
                    tariff_refresh.account_key, tariff_refresh.effective_date,
                )
            except (DesktopWorkflowError, ValueError) as error:
                self._dialogs.show_error(self, "Помилка", str(error))
        if (
            RefreshTarget.DETAILS in requested
            and self._route == "details"
            and self._details_period is not None
        ):
            self._open_details(self._details_period, self._details_origin)

    def _submit_export(self, command: SubmitExport) -> None:
        try:
            artifact = self._workflows.build_export(command)
        except DesktopWorkflowError as error:
            self._dialogs.show_error(self, "Помилка експорту", str(error))
            return
        self._effects.save_export(self, artifact)

    def _show_dialog(self, dialog: QWidget) -> None:
        self._dialogs_in_use.append(dialog)
        dialog.destroyed.connect(
            lambda _object=None, selected=dialog:
                self._forget_dialog(selected)
        )
        dialog.show()

    def _forget_dialog(self, dialog: QWidget) -> None:
        if dialog in self._dialogs_in_use:
            self._dialogs_in_use.remove(dialog)

    def perform_retained_dashboard_action(self, command):
        try:
            if command.context != self._workflows.context:
                raise ConflictError('Робочий простір змінився; відкрийте форму знову')
            if command.action in (ActionKey.SKIP, ActionKey.CANCEL_SKIP):
                result = self._workflows.execute_action(command)
                self._apply_refreshes(result.refresh)
                return
        except DesktopWorkflowError as error:
            self._dialogs.show_error(self, 'Помилка', str(error))
            return
        self.perform_dashboard_action(command.action, command.period, command.service_key)

    def perform_dashboard_action(
        self,
        key: ActionKey,
        period: str,
        service_key: str,
    ) -> None:
        handlers = {
            ActionKey.BILLED: self.open_billed_form,
            ActionKey.PAY: self.open_payment_form,
            ActionKey.SKIP: self.skip_payment,
            ActionKey.CANCEL_SKIP: self.cancel_skip,
            ActionKey.CANCEL_PAYMENT: self.open_payment_cancellation,
        }
        try:
            handler = handlers[key]
        except KeyError as error:
            raise ValueError(
                f"Unsupported dashboard action: {key!r}"
            ) from error
        handler(period, service_key)

    def open_billed_form(self, period: str, service_key: str) -> None:
        try:
            form = self._workflows.billed_form(period, service_key)
            dialog: QtBilledForm
            dialog = QtBilledForm(
                form,
                lambda command: self._submit_billed(dialog, command),
                self,
            )
        except (DesktopWorkflowError, ValueError) as error:
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._show_dialog(dialog)

    def _submit_billed(
        self,
        dialog: QtBilledForm,
        command: SubmitBilled,
    ) -> None:
        try:
            result = self._workflows.submit_billed(command)
        except DesktopWorkflowError as error:
            if isinstance(error, ValidationError):
                dialog.focus_amount()
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._apply_refreshes(result.refresh)
        dialog.accept()

    def open_payment_form(self, period: str, service_key: str) -> None:
        try:
            form = self._workflows.payment_form(period, service_key)
            dialog: QtPaymentForm
            dialog = QtPaymentForm(
                form,
                lambda command: self._submit_payment(dialog, command),
                self,
            )
        except (DesktopWorkflowError, ValueError) as error:
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._show_dialog(dialog)

    def _submit_payment(
        self,
        dialog: QtPaymentForm,
        command: SubmitPayment,
    ) -> None:
        try:
            result = self._workflows.submit_payment(command)
        except DesktopWorkflowError as error:
            if isinstance(error, ValidationError) and any(
                problem.field == "payment.custom_amount"
                for problem in error.fields
            ):
                dialog.focus_custom_amount()
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._apply_refreshes(result.refresh, result.tariff_refresh)
        dialog.accept()

    def skip_payment(self, period: str, service_key: str) -> None:
        self._run_immediate_billing_action(
            lambda: self._workflows.skip_payment(period, service_key)
        )

    def cancel_skip(self, period: str, service_key: str) -> None:
        self._run_immediate_billing_action(
            lambda: self._workflows.cancel_skip(period, service_key)
        )

    def _run_immediate_billing_action(
        self,
        action: Callable[[], MutationResult],
    ) -> None:
        try:
            result = action()
        except DesktopWorkflowError as error:
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._dialogs.show_info(self, "Успішно", result.notice)
        self._apply_refreshes(result.refresh)

    def open_payment_cancellation(
        self,
        period: str,
        service_key: str,
    ) -> None:
        try:
            form = self._workflows.payment_cancellation_form(
                period,
                service_key,
            )
            dialog: QtPaymentCancellationForm
            dialog = QtPaymentCancellationForm(
                form,
                lambda command: self._submit_payment_cancellation(
                    dialog,
                    command,
                ),
                self,
            )
        except (DesktopWorkflowError, ValueError) as error:
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._show_dialog(dialog)

    def _submit_payment_cancellation(
        self,
        dialog: QtPaymentCancellationForm,
        command: SubmitPaymentCancellation,
    ) -> None:
        try:
            result = self._workflows.cancel_payment(command)
        except DesktopWorkflowError as error:
            if isinstance(error, ValidationError):
                dialog.focus_reason()
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._dialogs.show_info(self, "Успішно", result.notice)
        self._apply_refreshes(result.refresh)
        dialog.accept()

    def copy_amount(self, amount: Decimal) -> None:
        self._effects.copy(f"{amount:.2f}")

    def submit_tariff_form(self, command: SubmitTariffs | LegacySubmitTariffs) -> None:
        try:
            result = self._workflows.submit_tariffs(command)
        except DesktopWorkflowError as error:
            if isinstance(error, ValidationError):
                for problem in error.fields:
                    if self.tariffs.focus_field(problem.field):
                        break
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        if isinstance(result, RecalculationRequest):
            self._open_recalculation_prompt(result)
            return
        self._dialogs.show_info(self, "Інформація", result.notice)
        self._apply_refreshes(result.refresh, result.tariff_refresh)

    def submit_quantity_defaults_form(self, command: SubmitQuantityDefaults) -> None:
        try:
            result = self._workflows.submit_quantity_defaults(command)
        except DesktopWorkflowError as error:
            if isinstance(error, ValidationError):
                for problem in error.fields:
                    if self.tariffs.focus_field(problem.field):
                        break
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._dialogs.show_info(self, "Інформація", result.notice)
        self._apply_refreshes(result.refresh, result.tariff_refresh)

    def report_tariff_error(self, error: DesktopWorkflowError) -> None:
        self._dialogs.show_error(self, "Помилка", str(error))

    def _open_recalculation_prompt(
        self,
        request: RecalculationRequest,
    ) -> None:
        dialog = QtRecalculationPrompt(
            request,
            lambda recalculate: self._resolve_recalculation(
                request.token,
                recalculate,
            ),
            lambda: self._workflows.cancel_confirmation(request.token),
            self,
        )
        self._show_dialog(dialog)

    def _resolve_recalculation(
        self,
        token: str,
        recalculate: bool,
    ) -> bool:
        try:
            result = self._workflows.resolve_tariff_recalculation(
                token,
                recalculate,
            )
        except DesktopWorkflowError as error:
            self._dialogs.show_error(self, "Помилка", str(error))
            return False
        self._dialogs.show_info(self, "Успішно", result.notice)
        self._apply_refreshes(result.refresh, result.tariff_refresh)
        return True

    def submit_account_form(self, command: SubmitAccounts) -> None:
        try:
            result = self._workflows.submit_accounts(command)
        except DesktopWorkflowError as error:
            if isinstance(error, ValidationError):
                for problem in error.fields:
                    if self.accounts.focus_field(problem.field):
                        break
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._dialogs.show_info(self, "Інформація", result.notice)
        self._apply_refreshes(result.refresh)

    def open_balance_adjustment(self, account_key: str) -> None:
        try:
            form = self._workflows.balance_adjustment_form(account_key)
            dialog: QtBalanceAdjustmentForm
            dialog = QtBalanceAdjustmentForm(
                form,
                lambda command: self._submit_balance_adjustment(
                    dialog,
                    command,
                ),
                lambda adjustment_id:
                    self._open_balance_adjustment_cancellation(
                        dialog,
                        account_key,
                        adjustment_id,
                    ),
                self,
            )
        except (DesktopWorkflowError, ValueError) as error:
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._show_dialog(dialog)

    def _submit_balance_adjustment(
        self,
        dialog: QtBalanceAdjustmentForm,
        command: SubmitBalanceAdjustment,
    ) -> None:
        try:
            result = self._workflows.submit_balance_adjustment(command)
        except DesktopWorkflowError as error:
            if isinstance(error, ValidationError):
                for problem in error.fields:
                    if dialog.focus_field(problem.field):
                        break
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._dialogs.show_info(self, "Успішно", result.notice)
        self._apply_refreshes(result.refresh)
        dialog.accept()

    def _open_balance_adjustment_cancellation(
        self,
        parent_dialog: QtBalanceAdjustmentForm,
        account_key: str,
        adjustment_id: int | str,
    ) -> None:
        try:
            form = self._workflows.balance_adjustment_form(account_key)
            dialog: QtBalanceAdjustmentCancellationForm
            dialog = QtBalanceAdjustmentCancellationForm(
                form,
                adjustment_id,
                lambda command:
                    self._submit_balance_adjustment_cancellation(
                        dialog,
                        parent_dialog,
                        command,
                    ),
                parent_dialog,
            )
        except (DesktopWorkflowError, ValueError) as error:
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._show_dialog(dialog)

    def _submit_balance_adjustment_cancellation(
        self,
        dialog: QtBalanceAdjustmentCancellationForm,
        parent_dialog: QtBalanceAdjustmentForm,
        command: SubmitBalanceAdjustmentCancellation,
    ) -> None:
        try:
            result = self._workflows.cancel_balance_adjustment(command)
        except DesktopWorkflowError as error:
            if isinstance(error, ValidationError):
                dialog.focus_reason()
            self._dialogs.show_error(self, "Помилка", str(error))
            return
        self._dialogs.show_info(self, "Успішно", result.notice)
        self._apply_refreshes(result.refresh)
        dialog.accept()
        parent_dialog.accept()
