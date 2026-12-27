from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from application.desktop.contract import (
    ExportForm,
    QuickReportItem,
    QuickReportScreen,
    SubmitExport,
)
from presentation.entry_forms import (
    CANCEL_CAPTION,
    EXPORT_END_CAPTION,
    EXPORT_START_CAPTION,
    EXPORT_TITLE,
    REPORT_COPY_FEEDBACK_MS,
    validate_export_form,
)
from qt_ui.controls import DropDown, TextLabel
from qt_ui.form_style import (
    MODAL_MARGIN,
    FormPage,
    PageTitle,
    action_button,
    card_header,
    choice_row,
    content_card,
)
from qt_ui.scrolling import ScrollArea


class QtQuickReport(QWidget):
    """Qt projection of provider-specific values prepared for copying."""

    def __init__(self, screen: QuickReportScreen, on_copy: Callable[[str], bool]):
        super().__init__()
        self._screen = screen
        self._on_copy = on_copy
        layout = QVBoxLayout(self)
        layout.setContentsMargins(MODAL_MARGIN, MODAL_MARGIN, MODAL_MARGIN, MODAL_MARGIN)
        layout.setSpacing(15)
        layout.addWidget(PageTitle(screen.title))
        content = QWidget()
        cards = QVBoxLayout(content)
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(15)
        for report_card in screen.cards:
            card, card_layout = content_card(spacing=10)
            card_layout.addWidget(card_header(report_card.title))
            for item in report_card.items:
                card_layout.addWidget(self._item(item))
            cards.addWidget(card)
        cards.addStretch(1)
        layout.addWidget(ScrollArea(content), 1)
        self._first_copy = content.findChild(QPushButton)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        # Otherwise the window gives the focus to the first value.
        if not event.spontaneous() and self._first_copy is not None:
            self._first_copy.setFocus()

    def _item(self, item: QuickReportItem) -> QWidget:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 6)
        layout.setSpacing(4)
        if item.label:
            layout.addWidget(TextLabel(item.label, role="value-label"))
        row = QHBoxLayout()
        row.setSpacing(10)
        value = TextLabel(item.text)
        value.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard,
        )
        value.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        row.addWidget(value, 1)
        copy = action_button(self._screen.copy_label, lambda: self._copy(copy, item.text))
        copy.setProperty("copyPayload", item.text)
        row.addWidget(copy)
        layout.addLayout(row)
        return holder

    def _copy(self, button: QPushButton, text: str) -> None:
        if not self._on_copy(text):
            return
        button.setText(self._screen.copied_label)
        QTimer.singleShot(REPORT_COPY_FEEDBACK_MS, button, lambda: button.setText(self._screen.copy_label))


class QtExportForm(FormPage):
    """Qt adapter for selecting the inclusive workbook period range."""

    def __init__(
        self,
        form: ExportForm,
        on_submit: Callable[[SubmitExport], None],
        on_cancel: Callable[[], None],
    ):
        validate_export_form(form)
        super().__init__(EXPORT_TITLE, form.prompt)
        self._form = form
        self._on_submit = on_submit
        section = self.add_section()
        self._start = self._month_choice(form, form.default_start, "export-start")
        choice_row(section, EXPORT_START_CAPTION, self._start)
        self._end = self._month_choice(form, form.default_end, "export-end")
        choice_row(section, EXPORT_END_CAPTION, self._end)
        self.add_widget(TextLabel(form.format_text, role="value-label"))
        export = action_button(form.export_label, self._submit, "primary")
        export.setObjectName("export-submit")
        self.add_actions([action_button(CANCEL_CAPTION, on_cancel), export])

    @staticmethod
    def _month_choice(form: ExportForm, selected: str, name: str) -> DropDown:
        control = DropDown()
        control.setObjectName(name)
        control.setProperty("role", "compact-choice")
        control.addItems(form.periods)
        control.setCurrentText(selected)
        return control

    def _submit(self) -> None:
        self._on_submit(self._form.submission(self._start.currentText(), self._end.currentText()))
