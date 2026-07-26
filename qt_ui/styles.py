QT_STYLE = """
QMainWindow, QWidget {
    background: #f7f7f8;
    color: #303238;
}
QScrollArea {
    border: none;
}
QFrame[role="card"] {
    background: white;
    border: 1px solid #e3e5e8;
    border-radius: 14px;
}
QFrame[tone="warning"] {
    background: #fff7ed;
    border: 1px solid #fed7aa;
    border-radius: 8px;
}
QFrame[tone="info"] {
    background: #eff6ff;
    border: 1px solid #bfdbfe;
    border-radius: 8px;
}
QLabel[role="screen-title"], QLabel[role="card-title"] {
    color: #3b82f6;
    font-weight: 700;
}
QLabel[role="screen-title"] {
    font-size: 18px;
}
QLabel[role="status-badge"] {
    padding: 4px 10px;
    border-radius: 10px;
}
QLabel[tone="paid"], QLabel[tone="prepaid"] {
    background: #dff7eb;
    color: #15803d;
}
QLabel[tone="unpaid"] {
    background: #fee2e2;
    color: #b91c1c;
}
QLabel[tone="warning"] {
    background: #fef3c7;
    color: #b45309;
}
QLabel[tone="neutral"] {
    color: #64748b;
}
QLabel[role="history-summary"][tone="paid"] {
    background: transparent;
    color: #15803d;
}
QLabel[role="history-summary"][tone="prepaid"] {
    background: transparent;
    color: #3b82f6;
}
QLabel[role="history-summary"][tone="unpaid"] {
    background: transparent;
    color: #ef4444;
}
QLabel[role="history-summary"][tone="warning"] {
    background: transparent;
    color: #b45309;
}
QPushButton, QToolButton {
    background: #f4f4f5;
    border: 1px solid #d4d4d8;
    border-radius: 8px;
    padding: 6px 10px;
}
QPushButton:hover, QToolButton:hover {
    background: #e4e4e7;
}
QPushButton[tone="success"] {
    background: #dcfce7;
    color: #15803d;
}
QPushButton[tone="warning"] {
    background: #fef3c7;
    color: #92400e;
}
QPushButton:disabled {
    color: #a1a1aa;
    background: #fafafa;
}
"""
