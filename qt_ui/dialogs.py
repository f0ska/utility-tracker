"""Application dialogs shown by the Qt shell."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

_MARGIN = 20


def show_acknowledgement(title: str, message: str, role: str, parent: QWidget) -> QDialog:
    """Report an outcome in a modal window with one dismissal command."""
    dialog = QDialog(parent)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    dialog.setWindowTitle(title)
    dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(_MARGIN, _MARGIN, _MARGIN, _MARGIN)
    layout.setSpacing(16)

    label = QLabel(message)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setProperty("role", "alert")
    label.setProperty("tone", role)
    label.ensurePolished()
    # A window is as wide as its text needs and stays inside the outermost parent.
    limit = max(1, parent.window().width() - 48 - 2 * _MARGIN)
    if label.sizeHint().width() > limit:
        label.setWordWrap(True)
        label.setFixedWidth(limit)
        label.setMinimumHeight(label.heightForWidth(limit))
    layout.addWidget(label)

    footer = QHBoxLayout()
    footer.addStretch(1)
    dismiss = QPushButton("OK")
    dismiss.setObjectName("acknowledge")
    dismiss.clicked.connect(dialog.accept)
    footer.addWidget(dismiss)
    layout.addLayout(footer)
    dialog.show()
    return dialog
