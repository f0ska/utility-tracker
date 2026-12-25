from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from application.desktop.contract import (
    ExportForm,
    QuickReportScreen,
    SubmitExport,
)


class QtQuickReport(QDialog):
    """Qt projection of provider-specific values prepared for copying."""

    def __init__(
        self,
        screen: QuickReportScreen,
        on_copy: Callable[[str], bool | None],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle(screen.window_title)
        self.resize(620, 520)

        layout = QVBoxLayout(self)
        title = QLabel(screen.title)
        title.setProperty("role", "page-title")
        layout.addWidget(title)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        layout.addWidget(scroll, 1)
        content = QWidget()
        cards = QVBoxLayout(content)
        scroll.setWidget(content)

        for report_card in screen.cards:
            card = QFrame()
            card.setProperty("role", "card")
            card_layout = QVBoxLayout(card)
            card_title = QLabel(report_card.title)
            card_title.setProperty("role", "card-title")
            card_layout.addWidget(card_title)
            for item in report_card.items:
                if item.label:
                    label = QLabel(item.label)
                    label.setProperty("role", "value-label")
                    card_layout.addWidget(label)
                row = QHBoxLayout()
                value = QLabel(item.text)
                value.setTextInteractionFlags(
                    value.textInteractionFlags()
                    | Qt.TextInteractionFlag.TextSelectableByMouse
                )
                row.addWidget(value, 1)
                copy = QPushButton(screen.copy_label)
                copy.setProperty("copyPayload", item.text)
                copy.clicked.connect(
                    lambda _checked=False, button=copy, text=item.text:
                        self._copy(
                            button,
                            text,
                            screen.copied_label,
                            on_copy,
                        )
                )
                row.addWidget(copy)
                card_layout.addLayout(row)
            cards.addWidget(card)
        cards.addStretch(1)

        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)

    @staticmethod
    def _copy(
        button: QPushButton,
        text: str,
        copied_label: str,
        on_copy: Callable[[str], bool | None],
    ) -> None:
        if on_copy(text) is False:
            return
        button.setText(copied_label)


class QtExportForm(QDialog):
    """Qt adapter for selecting the inclusive workbook period range."""

    def __init__(
        self,
        form: ExportForm,
        on_submit: Callable[[SubmitExport], None],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._validate(form)
        self._form = form
        self._on_submit = on_submit
        self.setWindowTitle(form.title)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(form.prompt))
        fields = QFormLayout()
        self._start = QComboBox()
        self._start.setObjectName("export-start")
        self._start.addItems(form.periods)
        self._start.setCurrentText(form.default_start)
        fields.addRow("Початковий місяць:", self._start)
        self._end = QComboBox()
        self._end.setObjectName("export-end")
        self._end.addItems(form.periods)
        self._end.setCurrentText(form.default_end)
        fields.addRow("Кінцевий місяць:", self._end)
        layout.addLayout(fields)
        format_label = QLabel(form.format_text)
        format_label.setProperty("role", "value-label")
        layout.addWidget(format_label)

        buttons = QDialogButtonBox()
        export = buttons.addButton(
            form.export_label,
            QDialogButtonBox.ButtonRole.AcceptRole,
        )
        export.setObjectName("export-submit")
        export.setProperty("role", "primary")
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._submit)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _submit(self) -> None:
        self._on_submit(self._form.submission(
            self._start.currentText(),
            self._end.currentText(),
        ))

    @staticmethod
    def _validate(form: ExportForm) -> None:
        periods = form.periods
        if not periods:
            raise ValueError("Export form has no periods")
        if len(periods) != len(set(periods)):
            raise ValueError("Export form has duplicate periods")
        if form.default_start not in periods or form.default_end not in periods:
            raise ValueError("Export form defaults are not available")
        if form.default_start > form.default_end:
            raise ValueError("Export form default range is reversed")
