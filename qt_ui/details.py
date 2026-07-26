from typing import Protocol

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from application.desktop_contract import (
    DataTable,
    DetailsScreen,
    RowRole,
    UtilityDetailsTab,
)


class DetailsCallbacks(Protocol):
    def close_details(self) -> None: ...


class QtDetails:
    """Qt adapter for normalized period details."""

    def __init__(self, callbacks: DetailsCallbacks):
        self._callbacks = callbacks
        self._root = QScrollArea()
        self._root.setWidgetResizable(True)
        self._root.setFrameShape(QScrollArea.Shape.NoFrame)

    @property
    def widget(self) -> QScrollArea:
        return self._root

    def show(self, screen: DetailsScreen) -> None:
        content = self._build_content(screen)
        previous = self._root.takeWidget()
        self._root.setWidget(content)
        if previous is not None:
            previous.deleteLater()

    def _build_content(self, screen: DetailsScreen) -> QWidget:
        content = QWidget()
        content.setObjectName("details")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(14)

        header = QHBoxLayout()
        back = QPushButton(screen.back_label)
        back.setObjectName("details-back")
        back.clicked.connect(
            lambda _checked=False: self._callbacks.close_details()
        )
        header.addWidget(back)
        title = QLabel(screen.title)
        title.setProperty("role", "screen-title")
        header.addWidget(title, 1)
        layout.addLayout(header)

        tabs = QTabWidget()
        tabs.addTab(self._summary_tab(screen), "Зведена")
        for utility in screen.utilities:
            tabs.addTab(self._utility_tab(utility), utility.title)
        layout.addWidget(tabs, 1)
        return content

    def _summary_tab(self, screen: DetailsScreen) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.addWidget(self._section_title("Зведена таблиця рахунків"))
        layout.addWidget(self._table(screen.summary))
        layout.addWidget(self._section_title("Оплати та баланс"))
        layout.addWidget(self._table(screen.settlements))
        layout.addStretch(1)
        return tab

    def _utility_tab(self, utility: UtilityDetailsTab) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.addWidget(self._section_title(utility.title))
        if utility.account_text:
            layout.addWidget(QLabel(utility.account_text))
        if utility.readings:
            layout.addWidget(self._table(utility.readings))
        if utility.calculation:
            layout.addWidget(self._table(utility.calculation))
        elif utility.calculation_message:
            message = QLabel(utility.calculation_message)
            message.setWordWrap(True)
            layout.addWidget(message)

        totals = QWidget()
        totals_layout = QGridLayout(totals)
        totals_layout.setContentsMargins(0, 0, 0, 0)
        for row, (label_text, value_text) in enumerate(utility.totals):
            label = QLabel(label_text)
            value = QLabel(value_text)
            label.setProperty("rowRole", RowRole.TOTAL.value)
            value.setProperty("rowRole", RowRole.TOTAL.value)
            label.setFont(self._bold_font(label.font()))
            value.setFont(self._bold_font(value.font()))
            totals_layout.addWidget(label, row, 0)
            totals_layout.addWidget(value, row, 1)
        totals_layout.setColumnStretch(1, 1)
        layout.addWidget(totals)
        layout.addStretch(1)
        return tab

    @staticmethod
    def _section_title(text: str) -> QLabel:
        title = QLabel(text)
        title.setProperty("role", "section-title")
        title.setFont(QtDetails._bold_font(title.font()))
        return title

    @staticmethod
    def _bold_font(font: QFont) -> QFont:
        bold = QFont(font)
        bold.setBold(True)
        return bold

    def _table(self, model: DataTable) -> QTableWidget:
        table = QTableWidget(len(model.rows), len(model.headers))
        table.setHorizontalHeaderLabels(model.headers)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        table.setSizeAdjustPolicy(
            QAbstractItemView.SizeAdjustPolicy.AdjustToContents
        )
        for row_index, row in enumerate(model.rows):
            for column_index, value in enumerate(row.values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, row.role.value)
                if row.role is RowRole.TOTAL:
                    item.setFont(self._bold_font(item.font()))
                table.setItem(row_index, column_index, item)
        table.resizeRowsToContents()
        return table
