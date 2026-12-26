"""The keyboard focus of buttons, choices, tabs and drop-downs."""
from functools import partial
from itertools import count

from PySide6.QtCore import QEvent, QObject, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFocusEvent,
    QKeyEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QWindow,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QComboBox,
    QFocusFrame,
    QTabBar,
    QWidget,
)
from shiboken6 import isValid

from presentation.palette import palette_for
from qt_ui.appearance import is_dark
from qt_ui.styles import FOCUS_VISIBLE, TAB_GAP, button_corner

_WIDTH = 2
# A fold heading is as low as its text, so its ring takes this much of the space above and below it.
_FOLD_MARGINS = (3, 1)
# Equal numbers on a window and a control name the control that last had the focus of the window.
_FOCUS_NUMBER = "focus-number"
_AREA = "focus-area"
_RINGED = (QAbstractButton, QTabBar)
# The style sheet gives a marked drop-down its border.
_MARKED = (*_RINGED, QComboBox)
_MODIFIERS = (
    Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier
    | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier
)
_MODIFIER_KEYS = (
    Qt.Key.Key_Shift, Qt.Key.Key_Control, Qt.Key.Key_Alt, Qt.Key.Key_AltGr, Qt.Key.Key_Meta,
    Qt.Key.Key_Super_L, Qt.Key.Key_Super_R,
)


def set_focus_area(area: QWidget) -> None:
    """Draw the ring of a control placed in this area around the whole area, such as a row with its caption."""
    area.setProperty(_AREA, True)


def _focus_area(control: QWidget) -> QWidget:
    parent = control.parentWidget()
    return parent if parent is not None and parent.property(_AREA) else control


class _Ring(QFocusFrame):
    """Paints over its area. As a QFocusFrame it takes no input and stays out of the accessibility tree."""

    def __init__(self, control: QWidget):
        self._area = _focus_area(control)
        self._outside = control.property("role") == "fold" and control.parentWidget() is not None
        super().__init__(self._area.parentWidget() if self._outside else self._area)
        self._control = control
        self._place()
        self._area.installEventFilter(self)
        if isinstance(control, QTabBar):
            control.currentChanged.connect(self.update)
        self.show()
        self.raise_()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Move):
            self._place()
        return False

    def _place(self) -> None:
        above, below = _FOLD_MARGINS
        self.setGeometry(
            self._area.geometry().adjusted(0, -above, 0, below) if self._outside else self._area.rect()
        )

    def _shape(self) -> tuple[QRect, int, int]:
        """The surrounded rectangle, the distance of the ring from its edge and its corner radius."""
        control = self._control
        if isinstance(control, QTabBar):
            return control.tabRect(control.currentIndex()).adjusted(0, 0, -TAB_GAP, 0), 0, 0
        role = control.property("role")
        # The ring of a filled button leaves a line of its fill outside.
        inset = 0 if role in ("sidebar", "copy-amount", "fold") or not control.inherits("QPushButton") else 1
        return self.rect(), inset, button_corner(role)

    def paintEvent(self, event: QPaintEvent) -> None:
        rectangle, inset, corner = self._shape()
        middle = inset + _WIDTH / 2
        radius = max(0, corner - middle)
        color = "#FFFFFF" if self._control.property("role") == "primary" else palette_for(is_dark())["accent"]
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            pen = QPen(QColor(color), _WIDTH)
            pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            painter.setPen(pen)
            painter.drawRoundedRect(QRectF(rectangle).adjusted(middle, middle, -middle, -middle), radius, radius)


class FocusRing(QObject):
    """Mark the control that shows its keyboard focus, by the rules of GTK.

    - The last key or mouse press decides for a control that takes the focus, and for one that gets it
      back from a popup. So a window or a page opened by a click shows nothing until a key moves the focus.
    - A key alone changes nothing on the control that has the focus; one with a modifier marks it.
    - A focus that returns with its window keeps the earlier state.
    """

    def __init__(self, application: QApplication):
        super().__init__(application)
        self._numbers = count(1)
        self._ring: _Ring | None = None
        self._keyboard = False
        application.focusWindowChanged.connect(self._watch)
        application.focusChanged.connect(self._follow)

    def _watch(self, window: QWindow | None) -> None:
        """Read the presses of a window at its native side, which sees each of them once."""
        if window is not None:
            window.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if isinstance(event, QFocusEvent):
            if isinstance(watched, _MARKED) and event.reason() == Qt.FocusReason.PopupFocusReason:
                self._pass_popup(watched, event)
        elif isinstance(watched, QWindow):
            if isinstance(event, QKeyEvent) and event.type() == QEvent.Type.KeyPress:
                self._keyboard = True
                if event.modifiers() & _MODIFIERS and event.key() not in _MODIFIER_KEYS:
                    control = QApplication.focusWidget()
                    if control is not None and QApplication.activePopupWidget() is None:
                        self._show(control, True)
            elif event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
                self._keyboard = False
        return False

    def _pass_popup(self, control: QWidget, event: QFocusEvent) -> None:
        """Follow a popup that opens over the focused control or returns the focus to it."""
        if event.gotFocus():
            # A new ring filters the events of its control, which Qt forbids while it delivers one of them.
            QTimer.singleShot(0, self, partial(self._show, control, self._keyboard))
            return
        # The press that closes the popup reaches only the popup, which need not take the focus.
        popup = QApplication.activePopupWidget()
        if popup is not None:
            self._watch(popup.windowHandle())

    def _show(self, control: QWidget, visible: bool) -> None:
        if isValid(control):
            self._mark(control, visible)
            if control is QApplication.focusWidget():
                self._draw(control)

    def _follow(self, previous: QWidget | None, current: QWidget | None) -> None:
        if previous is not None and isValid(previous) and previous.window().focusWidget() is None:
            previous.window().setProperty(_FOCUS_NUMBER, None)
        if current is not None:
            window = current.window()
            # A popup takes the focus of its first item without becoming the focus window.
            self._watch(window.windowHandle())
            number = window.property(_FOCUS_NUMBER)
            if number is None or current.property(_FOCUS_NUMBER) != number:
                number = next(self._numbers)
                window.setProperty(_FOCUS_NUMBER, number)
                current.setProperty(_FOCUS_NUMBER, number)
                self._mark(current, self._keyboard)
            if isinstance(current, _MARKED):
                current.installEventFilter(self)
        self._draw(current)

    def _draw(self, control: QWidget | None) -> None:
        """Move the ring to the focused control, or remove it."""
        if self._ring is not None and isValid(self._ring):
            self._ring.hide()
            self._ring.deleteLater()
        self._ring = None
        if isinstance(control, _RINGED) and control.property(FOCUS_VISIBLE):
            self._ring = _Ring(control)

    @staticmethod
    def _mark(control: QWidget, visible: bool) -> None:
        if not isinstance(control, _MARKED) or control.property(FOCUS_VISIBLE) == visible:
            return
        control.setProperty(FOCUS_VISIBLE, visible)
        control.style().unpolish(control)
        control.style().polish(control)
        control.update()
