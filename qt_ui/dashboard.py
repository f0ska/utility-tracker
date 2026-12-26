from decimal import Decimal
from typing import Protocol

from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QVBoxLayout,
    QWidget,
)

from application.catalogue_storage import ProviderAvailabilityNotice
from application.desktop.contract import (
    ActionKey,
    DashboardAction,
    DashboardAmount,
    DashboardCard,
    DashboardReminder,
    DashboardScreen,
    DesktopActionCommand,
)
from core.households import HouseholdContext
from presentation.dashboard import (
    CARD_MENU_CAPTION,
    CARD_MENU_GLYPH,
    DETAILS_CAPTION,
    QUICK_REPORT_CAPTION,
    SELECT_AMOUNT_HINT,
    AmountSelection,
    account_caption,
    card_commands,
    card_menu,
    provider_notice_commands,
    provider_notice_text,
    validate_dashboard,
)
from qt_ui.controls import CheckBox, CopyAmountButton, OverflowMenu, TextLabel
from qt_ui.form_style import (
    HeadingRow,
    PageTitle,
    action_area,
    action_button,
    card_header,
    content_card,
    page_layout,
)
from qt_ui.layouts import CardLayout
from qt_ui.scrolling import ScrollArea
from qt_ui.views import QtPage


class DashboardReader(Protocol):
    def dashboard(self) -> DashboardScreen: ...


class DashboardCallbacks(Protocol):
    def perform_retained_dashboard_action(self, command: DesktopActionCommand) -> None: ...

    def open_retained_dashboard_details(self, period: str, context: HouseholdContext | None) -> None: ...

    def open_retained_quick_report(self, period: str, context: HouseholdContext | None) -> None: ...

    def copy_retained_amount(self, amount: Decimal, context: HouseholdContext | None) -> bool: ...

    def open_provider_followup(
        self, context: HouseholdContext | None, notice: ProviderAvailabilityNotice, *, switch: bool,
    ) -> None: ...


class QtDashboard:
    """Qt adapter for the complete dashboard presentation model."""

    def __init__(
        self,
        workflows: DashboardReader,
        callbacks: DashboardCallbacks,
    ):
        self._workflows = workflows
        self._callbacks = callbacks
        self._selection = AmountSelection[QCheckBox]("")
        self._root = ScrollArea()

    @property
    def widget(self) -> ScrollArea:
        return self._root

    def refresh(self, screen: DashboardScreen | None = None) -> None:
        if screen is None:
            screen = self._workflows.dashboard()
        validate_dashboard(screen)
        self._selection = AmountSelection[QCheckBox](screen.selection_summary_label)
        self._root.replace_content(self._build_content(screen))

    def show_guide(self, screen: DashboardScreen | None) -> QtPage:
        """Leave only the reminders of the screen and return the page below them."""
        content = QWidget()
        layout = page_layout(content)
        if screen is not None:
            self._add_reminders(layout, screen)
        page = QtPage(embedded=True)
        layout.addWidget(page.widget, 1)
        self._root.replace_content(content)
        return page

    def _add_reminders(self, layout: QVBoxLayout, screen: DashboardScreen) -> None:
        for reminder in screen.reminders:
            layout.addWidget(self._build_reminder(reminder))
        for notice in screen.provider_notices:
            layout.addWidget(self._build_provider_notice(notice, screen.context))

    def _build_content(self, screen: DashboardScreen) -> QWidget:
        content = QWidget()
        content.setObjectName("dashboard")
        layout = page_layout(content)

        commands = []
        if screen.show_quick_report:
            report = action_button(
                QUICK_REPORT_CAPTION,
                lambda: self._callbacks.open_retained_quick_report(screen.period, screen.context),
            )
            report.setObjectName("quick-report")
            commands.append(report)
        if screen.show_details:
            details = action_button(
                DETAILS_CAPTION,
                lambda: self._callbacks.open_retained_dashboard_details(screen.period, screen.context),
            )
            details.setObjectName("details")
            commands.append(details)
        layout.addLayout(HeadingRow(PageTitle(screen.title), commands))

        self._add_reminders(layout, screen)

        self._total = QFrame()
        self._total.setProperty("role", "selection-total")
        total_layout = QHBoxLayout(self._total)
        total_layout.setContentsMargins(20, 20, 20, 20)
        total_layout.setSpacing(0)
        self._total_label = TextLabel()
        self._total_label.setProperty("role", "selection-sum")
        self._total_count = TextLabel()
        total_layout.addWidget(self._total_label)
        total_layout.addWidget(self._total_count, 1)
        self._total.setVisible(False)
        layout.addWidget(self._total)

        if screen.empty_message:
            layout.addWidget(TextLabel(screen.empty_message, role="empty-message"))
        else:
            cards = QWidget()
            card_layout = CardLayout(cards)
            for card in screen.cards:
                card_layout.addWidget(self._build_card(card, screen.context))
            layout.addWidget(cards)
        layout.addStretch(1)
        return content

    @staticmethod
    def _build_reminder(reminder: DashboardReminder) -> QFrame:
        banner = QFrame()
        banner.setProperty("role", "reminder")
        banner.setProperty("tone", reminder.tone.value)
        layout = QVBoxLayout(banner)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(11)
        layout.addWidget(TextLabel(reminder.title, role="reminder-title"))
        layout.addWidget(TextLabel(reminder.message))
        return banner

    def _build_provider_notice(
        self, notice: ProviderAvailabilityNotice, context: HouseholdContext | None,
    ) -> QFrame:
        banner = QFrame()
        banner.setProperty("role", "reminder")
        banner.setProperty("tone", "warning")
        layout = QVBoxLayout(banner)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(16)
        layout.addWidget(TextLabel(provider_notice_text(notice)))
        commands = [
            action_button(
                command.caption,
                lambda switch=command.switch: self._callbacks.open_provider_followup(context, notice, switch=switch),
                None if command.switch else "danger",
            ) for command in provider_notice_commands(notice)
        ]
        if commands:
            layout.addWidget(action_area(commands))
        return banner

    def _build_card(self, model: DashboardCard, context: HouseholdContext | None) -> QFrame:
        card, layout = content_card()
        layout.addWidget(card_header(
            model.title, TextLabel(model.status_label, role="status-badge", tone=model.status_tone.value),
        ))

        reference = QVBoxLayout()
        reference.setSpacing(6)
        reference.addWidget(TextLabel(model.description))
        if model.account_number:
            reference.addWidget(TextLabel(account_caption(model.account_number), role="value-label"))
        if model.account_balance_display:
            reference.addWidget(TextLabel(model.account_balance_display, role="value-label"))
        layout.addLayout(reference)

        amounts = QVBoxLayout()
        amounts.setContentsMargins(0, 4, 0, 0)
        amounts.setSpacing(4)
        for amount in model.amounts:
            amounts.addWidget(self._build_amount(amount, context))
        layout.addLayout(amounts)

        commands: list[QWidget] = [self._command_button(action) for action in card_commands(model)]
        retained = card_menu(model)
        if retained:
            menu = OverflowMenu(CARD_MENU_GLYPH, CARD_MENU_CAPTION)
            for action in retained:
                menu.add_action(action.label, lambda command=action.command: self._perform(command))
            commands.append(menu)
        if commands:
            layout.addWidget(action_area(commands))
        layout.addStretch(1)
        return card

    def _command_button(self, action: DashboardAction):
        return action_button(
            action.label, lambda: self._perform(action.command),
            "primary" if action.key is ActionKey.PAY else None,
        )

    def _perform(self, command: DesktopActionCommand) -> None:
        self._callbacks.perform_retained_dashboard_action(command)

    def _build_amount(self, model: DashboardAmount, context: HouseholdContext | None) -> QWidget:
        amount = model.value
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(4, 1, 4, 1)
        layout.setSpacing(8)

        check = CheckBox(f"{model.label}:")
        check.setProperty("role", "amount")
        check.setProperty("unavailable", amount is None)
        check.setToolTip(SELECT_AMOUNT_HINT)
        check.setEnabled(model.selectable and amount is not None)
        layout.addWidget(check, 1)
        if amount is None:
            return row
        if model.selectable:
            check.toggled.connect(
                lambda active: self._amount_toggled(check, model.selection_group, amount, active)
            )
        if model.copyable:
            layout.addWidget(CopyAmountButton(
                model.display, lambda: self._callbacks.copy_retained_amount(amount, context),
            ))
        else:
            layout.addWidget(TextLabel(model.display, role="amount-value"))
        return row

    def _amount_toggled(self, check: QCheckBox, group: str, amount: Decimal, active: bool) -> None:
        replaced = self._selection.toggle(group, check, amount, active)
        if replaced is not None:
            replaced.setChecked(False)
        self._total_label.setText(self._selection.total_text)
        self._total_count.setText(f"  ({self._selection.count})")
        self._total.setVisible(self._selection.count > 0)
