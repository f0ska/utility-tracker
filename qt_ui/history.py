from html import escape
from typing import Protocol

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QPushButton,
    QWidget,
)

from application.desktop.contract import (
    DesktopActionCommand,
    HistoryAction,
    HistoryPeriod,
    HistoryScreen,
    HistoryServiceSummary,
)
from core.households import HouseholdContext
from presentation.history import (
    NEXT_PAGE_CAPTION,
    PREVIOUS_PAGE_CAPTION,
    HistoryPager,
    paid_total_caption,
    summary_ink,
    validate_history,
)
from presentation.palette import palette_for
from qt_ui.appearance import is_dark
from qt_ui.controls import TextLabel
from qt_ui.form_style import (
    PageTitle,
    action_area,
    action_button,
    card_header,
    content_card,
    heading_row,
    page_layout,
)
from qt_ui.layouts import SideCommandsLayout, SummaryLayout
from qt_ui.scrolling import ScrollArea


class HistoryReader(Protocol):
    def history(self) -> HistoryScreen: ...


class HistoryCallbacks(Protocol):
    def open_retained_history_details(self, period: str, context: HouseholdContext | None) -> None: ...

    def perform_retained_dashboard_action(self, command: DesktopActionCommand) -> None: ...

    def open_retained_history_export(self, context: HouseholdContext | None) -> None: ...


class _Summary(TextLabel):
    """A bold service name with its status in the colour of the status."""

    def __init__(self, summary: HistoryServiceSummary):
        super().__init__(role="history-summary")
        self._summary = summary
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setAccessibleName(f"{summary.title}: {summary.status_text}")
        self._render()

    def _render(self) -> None:
        ink = palette_for(is_dark())[summary_ink(self._summary)]
        self.setText(
            f'<span style="font-weight:600">{escape(self._summary.title)}:</span> '
            f'<span style="color:{ink}">{escape(self._summary.status_text)}</span>'
        )

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if hasattr(self, "_summary") and event.type() == QEvent.Type.PaletteChange:
            self._render()


class QtHistory:
    """Qt adapter for the complete history presentation model."""

    def __init__(
        self,
        workflows: HistoryReader,
        callbacks: HistoryCallbacks,
    ):
        self._workflows = workflows
        self._callbacks = callbacks
        self._pager = HistoryPager()
        self._root = ScrollArea()

    @property
    def widget(self) -> ScrollArea:
        return self._root

    def refresh(self, *, restart: bool = False) -> None:
        screen = self._workflows.history()
        validate_history(screen)
        periods = self._pager.show(screen, getattr(self._workflows, "context", None), restart=restart)
        self._root.replace_content(self._build_content(screen, periods))

    def _build_content(self, screen: HistoryScreen, periods: tuple[HistoryPeriod, ...]) -> QWidget:
        content = QWidget()
        content.setObjectName("history")
        layout = page_layout(content)

        export = action_button(
            screen.export_label, lambda: self._callbacks.open_retained_history_export(screen.context),
        )
        export.setObjectName("history-export")
        layout.addLayout(heading_row(PageTitle(screen.title), [export]))

        if screen.empty_message:
            layout.addWidget(TextLabel(screen.empty_message, role="empty-message"))
        for period in periods:
            layout.addWidget(self._build_period(period))
        if self._pager.needed:
            layout.addLayout(self._build_pager())
        layout.addStretch(1)
        return content

    def _build_pager(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(12)
        previous = action_button(PREVIOUS_PAGE_CAPTION, lambda: self._turn_page(-1))
        previous.setEnabled(self._pager.has_previous)
        following = action_button(NEXT_PAGE_CAPTION, lambda: self._turn_page(1))
        following.setEnabled(self._pager.has_next)
        row.addStretch(1)
        row.addWidget(previous)
        row.addWidget(TextLabel(self._pager.caption))
        row.addWidget(following)
        row.addStretch(1)
        return row

    def _turn_page(self, offset: int) -> None:
        self._pager.turn(offset)
        self.refresh()
        self._root.verticalScrollBar().setValue(0)

    def _build_period(self, model: HistoryPeriod) -> QFrame:
        card, layout = content_card()
        layout.addWidget(card_header(
            model.title, TextLabel(paid_total_caption(model), role="status-badge", tone="paid"),
        ))

        body = QWidget()
        body_layout = SideCommandsLayout(body)
        if model.services:
            summaries = QWidget()
            summary_layout = SummaryLayout(summaries)
            summary_layout.setContentsMargins(0, 4, 0, 0)
            for summary in model.services:
                summary_layout.addWidget(_Summary(summary))
            body_layout.addWidget(summaries)
        if model.actions:
            body_layout.addWidget(action_area(
                self._details_button(action) for action in model.actions
            ))
        layout.addWidget(body)

        if model.payment_targets:
            # The action area adds its own space above footer commands.
            layout.addSpacing(16)
            layout.addWidget(action_area(
                self._payment_button(target) for target in model.payment_targets
            ))
        return card

    def _details_button(self, action: HistoryAction) -> QPushButton:
        command = action.command
        return action_button(
            action.label, lambda: self._callbacks.open_retained_history_details(command.period, command.context),
            action.tone.value,
        )

    def _payment_button(self, target: HistoryAction) -> QPushButton:
        return action_button(
            target.label, lambda: self._callbacks.perform_retained_dashboard_action(target.command),
            target.tone.value,
        )
