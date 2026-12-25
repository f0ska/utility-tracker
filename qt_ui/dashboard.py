from decimal import Decimal
from typing import Protocol

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from application.desktop.contract import (
    ActionKey,
    DashboardAmount,
    DashboardCard,
    DashboardScreen,
)
from core.households import HouseholdContext
from qt_ui.controls import CheckBox
from qt_ui.form_style import (
    SECTION_SPACING,
    PageTitle,
    card_header,
    content_card,
    heading_row,
    page_layout,
)


class DashboardReader(Protocol):
    def dashboard(self) -> DashboardScreen: ...


class DashboardCallbacks(Protocol):
    def perform_dashboard_action(
        self,
        key: ActionKey,
        period: str,
        service_key: str,
    ) -> None: ...

    def open_retained_dashboard_details(self, period: str, context: HouseholdContext | None) -> None: ...

    def open_retained_quick_report(self, period: str, context: HouseholdContext | None) -> None: ...

    def copy_retained_amount(self, amount: Decimal, context: HouseholdContext | None) -> bool: ...


class QtDashboard:
    """Qt adapter for the complete dashboard presentation model."""

    _SUPPORTED_ACTIONS = frozenset({
        ActionKey.BILLED,
        ActionKey.PAY,
        ActionKey.SKIP,
        ActionKey.CANCEL_SKIP,
        ActionKey.CANCEL_PAYMENT,
    })

    def __init__(
        self,
        workflows: DashboardReader,
        callbacks: DashboardCallbacks,
    ):
        self._workflows = workflows
        self._callbacks = callbacks
        self._selected_amounts: dict[str, Decimal] = {}
        self._selected_checks: dict[str, QCheckBox] = {}
        self._selection_summary_label = ""

        self._root = QScrollArea()
        self._root.setWidgetResizable(True)
        self._root.setFrameShape(QFrame.Shape.NoFrame)

    @property
    def widget(self) -> QScrollArea:
        return self._root

    def refresh(self, screen: DashboardScreen | None = None) -> None:
        if screen is None:
            screen = self._workflows.dashboard()
        if screen.selection_policy != "one_per_service":
            raise ValueError(
                "Unsupported dashboard selection policy: "
                f"{screen.selection_policy!r}"
            )
        for card in screen.cards:
            for action in card.actions:
                if action.key not in self._SUPPORTED_ACTIONS:
                    raise ValueError(
                        f"Unsupported dashboard action: {action.key!r}"
                    )

        self._selected_amounts = {}
        self._selected_checks = {}
        self._selection_summary_label = screen.selection_summary_label
        content = self._build_content(screen)
        previous = self._root.takeWidget()
        self._root.setWidget(content)
        if previous is not None:
            previous.deleteLater()

    def _build_content(self, screen: DashboardScreen) -> QWidget:
        content = QWidget()
        content.setObjectName("dashboard")
        layout = page_layout(content)

        commands = []
        if screen.show_quick_report:
            report = QPushButton("Швидкий звіт")
            report.setObjectName("quick-report")
            report.clicked.connect(
                lambda _checked=False, period=screen.period, context=screen.context:
                    self._callbacks.open_retained_quick_report(period, context)
            )
            commands.append(report)
        if screen.show_details:
            details = QPushButton("Детально")
            details.setObjectName("details")
            details.clicked.connect(
                lambda _checked=False, period=screen.period, context=screen.context:
                    self._callbacks.open_retained_dashboard_details(period, context)
            )
            commands.append(details)
        layout.addLayout(heading_row(PageTitle(screen.title), commands))

        for reminder in screen.reminders:
            banner = QFrame()
            banner.setProperty("role", "reminder")
            banner.setProperty("tone", reminder.tone.value)
            banner_layout = QVBoxLayout(banner)
            banner_layout.setContentsMargins(16, 16, 16, 16)
            banner_layout.setSpacing(11)
            title = QLabel(reminder.title)
            title.setProperty("role", "reminder-title")
            banner_layout.addWidget(title)
            message = QLabel(reminder.message)
            message.setWordWrap(True)
            banner_layout.addWidget(message)
            layout.addWidget(banner)

        self._total = QFrame()
        self._total.setProperty("role", "selection-total")
        total_layout = QVBoxLayout(self._total)
        total_layout.setContentsMargins(20, 20, 20, 20)
        self._total_label = QLabel()
        total_layout.addWidget(self._total_label)
        self._total.setVisible(False)
        layout.addWidget(self._total)

        if screen.empty_message:
            empty = QLabel(screen.empty_message)
            empty.setProperty("role", "empty-message")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(empty, 1)
            return content

        cards = QGridLayout()
        cards.setSpacing(SECTION_SPACING)
        for index, card_model in enumerate(screen.cards):
            cards.addWidget(
                self._build_card(screen.period, card_model, screen.context),
                index // 2,
                index % 2,
            )
        cards.setColumnStretch(0, 1)
        cards.setColumnStretch(1, 1)
        layout.addLayout(cards)
        layout.addStretch(1)
        return content

    def _build_card(self, period: str, model: DashboardCard, context: HouseholdContext | None) -> QFrame:
        card, card_layout = content_card()
        badge = QLabel(model.status_label)
        badge.setProperty("tone", model.status_tone.value)
        badge.setProperty("role", "status-badge")
        card_layout.addLayout(card_header(model.title, badge))
        card_layout.addWidget(QLabel(model.description))
        if model.account_number:
            account = QLabel(f"Особовий рахунок: {model.account_number}")
            account.setProperty("role", "value-label")
            card_layout.addWidget(account)
        if model.account_balance_display:
            balance = QLabel(model.account_balance_display)
            balance.setProperty("role", "value-label")
            card_layout.addWidget(balance)

        for amount in model.amounts:
            card_layout.addWidget(self._build_amount(amount, context))

        actions = QHBoxLayout()
        actions.setSpacing(6)
        actions.addStretch(1)
        for action in model.actions:
            button = QPushButton(action.label)
            if action.key is ActionKey.PAY:
                button.setProperty("role", "primary")
            button.setProperty("actionKey", action.key.value)
            button.clicked.connect(
                lambda _checked=False, retained=action,
                service_key=model.service_key:
                    self._perform_action(retained, period, service_key)
            )
            actions.addWidget(button)
        card_layout.addLayout(actions)
        return card

    def _perform_action(self, action, period, service):
        retained = getattr(self._callbacks, 'perform_retained_dashboard_action', None)
        if retained is not None and action.command is not None:
            retained(action.command)
        else:
            self._callbacks.perform_dashboard_action(action.key, period, service)

    def _build_amount(self, model: DashboardAmount, context: HouseholdContext | None) -> QWidget:
        amount = model.value
        row = QWidget()
        row.setProperty(
            "role",
            "amount-unavailable" if amount is None else "amount",
        )
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)

        check = CheckBox()
        check.setToolTip("Додати суму до підсумку")
        check.setEnabled(model.selectable and amount is not None)
        layout.addWidget(check)
        caption = QLabel(f"{model.label}:")
        caption.setProperty("role", "value-label")
        layout.addWidget(caption)
        value = QLabel(f" {model.display}")
        value.setProperty("role", "amount-value")
        layout.addWidget(value, 1)
        copy = QToolButton()
        copy.setText("⧉")
        copy.setToolTip("Копіювати суму")
        copy.setEnabled(model.copyable and amount is not None)
        layout.addWidget(copy)

        if model.copyable and amount is not None:
            copy.clicked.connect(
                lambda _checked=False, selected=amount, retained_context=context:
                    self._callbacks.copy_retained_amount(selected, retained_context)
            )
        if model.selectable and amount is not None:
            check.toggled.connect(
                lambda active, selected_check=check,
                group=model.selection_group, selected=amount, retained_context=context:
                    self._amount_toggled(
                        selected_check,
                        group,
                        selected,
                        active,
                    )
            )
        return row

    def _amount_toggled(
        self,
        check: QCheckBox,
        group: str,
        amount: Decimal,
        active: bool,
    ) -> None:
        if active:
            previous = self._selected_checks.get(group)
            if previous is not None and previous is not check:
                previous.setChecked(False)
            self._selected_checks[group] = check
            self._selected_amounts[group] = amount
        elif self._selected_checks.get(group) is check:
            self._selected_checks.pop(group, None)
            self._selected_amounts.pop(group, None)

        total = sum(self._selected_amounts.values(), Decimal("0"))
        count = len(self._selected_amounts)
        self._total_label.setText(
            f"{self._selection_summary_label}: {total:.2f} грн  ({count})"
        )
        self._total.setVisible(count > 0)
