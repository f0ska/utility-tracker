from typing import Protocol

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from application.desktop_contract import ActionKey, HistoryScreen
from core.households import HouseholdContext


class HistoryReader(Protocol):
    def history(self) -> HistoryScreen: ...


class HistoryCallbacks(Protocol):
    def open_retained_history_details(self, period: str, context: HouseholdContext | None) -> None: ...

    def open_retained_history_export(self, context: HouseholdContext | None) -> None: ...


class QtHistory:
    """Qt adapter for the complete history presentation model."""

    def __init__(
        self,
        workflows: HistoryReader,
        callbacks: HistoryCallbacks,
    ):
        self._workflows = workflows
        self._callbacks = callbacks
        self._root = QScrollArea()
        self._root.setWidgetResizable(True)
        self._root.setFrameShape(QFrame.Shape.NoFrame)

    @property
    def widget(self) -> QScrollArea:
        return self._root

    def refresh(self) -> None:
        screen = self._workflows.history()
        self._validate_screen(screen)
        content = self._build_content(screen)
        previous = self._root.takeWidget()
        self._root.setWidget(content)
        if previous is not None:
            previous.deleteLater()

    def _build_content(self, screen: HistoryScreen) -> QWidget:
        content = QWidget()
        content.setObjectName("history")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(12)

        header = QHBoxLayout()
        title = QLabel(screen.title)
        title.setProperty("role", "screen-title")
        header.addWidget(title, 1)
        export = QPushButton(screen.export_label)
        export.setObjectName("history-export")
        export.clicked.connect(
            lambda _checked=False, context=screen.context: self._callbacks.open_retained_history_export(context)
        )
        header.addWidget(export)
        layout.addLayout(header)

        if screen.empty_message:
            empty = QLabel(screen.empty_message)
            empty.setProperty("role", "empty-message")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(empty, 1)
            return content

        for period in screen.periods:
            card = QFrame()
            card.setProperty("role", "card")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(16, 14, 16, 14)
            card_layout.setSpacing(8)

            top = QHBoxLayout()
            period_title = QLabel(period.title)
            period_title.setProperty("role", "card-title")
            top.addWidget(period_title, 1)
            paid = QLabel(f"Сплачено: {period.paid_total_display}")
            paid.setProperty("tone", "paid")
            top.addWidget(paid)
            for action in period.actions:
                button = QPushButton(action.label)
                button.setProperty("tone", action.tone.value)
                button.setProperty("actionKey", action.key.value)
                button.setEnabled(action.enabled)
                if action.disabled_reason:
                    button.setToolTip(action.disabled_reason)
                if action.enabled:
                    button.clicked.connect(
                        lambda _checked=False, retained_period=action.command.period if action.command else period.period,
                        context=action.command.context if action.command else screen.context:
                            self._callbacks.open_retained_history_details(retained_period, context)
                    )
                top.addWidget(button)
            card_layout.addLayout(top)

            summaries = QHBoxLayout()
            for service in period.services:
                summary = QLabel(f"{service.title}: {service.status_text}")
                summary.setProperty("tone", service.tone.value)
                summary.setProperty("role", "history-summary")
                summaries.addWidget(summary)
            summaries.addStretch(1)
            card_layout.addLayout(summaries)
            layout.addWidget(card)

        layout.addStretch(1)
        return content

    @staticmethod
    def _validate_screen(screen: HistoryScreen) -> None:
        for period in screen.periods:
            for action in period.actions:
                if action.key is not ActionKey.DETAILS:
                    raise ValueError(
                        f"Unsupported history action: {action.key!r}"
                    )
