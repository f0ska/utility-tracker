"""Reusable Qt controls with the look of the GTK ones."""
import re
from collections.abc import Callable, Hashable, Iterable
from html import escape
from math import ceil
from typing import Any

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFocusEvent,
    QFontMetricsF,
    QHideEvent,
    QIcon,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QResizeEvent,
    QTextDocument,
    QValidator,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QFrame,
    QLabel,
    QPushButton,
    QSpinBox,
    QStyle,
    QStyleOptionButton,
    QTabBar,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from presentation.dashboard import (
    AMOUNT_COPIED_HINT,
    COPY_AMOUNT_HINT,
    COPY_FEEDBACK_MS,
    amount_copied_label,
    copy_amount_label,
)
from presentation.palette import palette_for
from presentation.sidebar_icons import (
    ARROW_ICON,
    CHECK_ICON,
    COPY_ICON,
    DECREASE_ICON,
    INCREASE_ICON,
)
from qt_ui.appearance import is_dark
from qt_ui.icons import logo_pixmap, tinted_pixmap
from qt_ui.scrolling import ScrollArea
from qt_ui.sidebar_icons import REPAINT_EVENTS
from qt_ui.styles import (
    DISABLED_BUTTON_OPACITY,
    DISABLED_OPACITY,
    DISABLED_STEP_OPACITY,
    FOCUS_VISIBLE,
    MENU_COLORS,
    blend,
)

_BREAK = "\u200b"  # Takes no width and lets a line end.
_LONG_WORD = re.compile(r"[^\s<>&;]{30,}")


def _with_breaks(word: str) -> str:
    """Let a line end after each separator of a path and inside its longer parts."""
    return _BREAK.join(
        part if len(part) < 30 else _BREAK.join(part) for part in re.split(r"(?<=[/\\-])", word)
    )


def _break_long_words(text: str) -> str:
    return _LONG_WORD.sub(lambda word: _with_breaks(word.group()), text)


def breaking_markup(text: str) -> str:
    """Markup of a text whose long words can end a line.

    The interface font has no glyph for a break. The small size keeps the font that lends one from
    making the line taller.
    """
    small = f'<span style="font-size: 1px">{_BREAK}</span>'
    markup = escape(_break_long_words(text)).replace(_BREAK, small)
    return f'<span style="white-space: pre-wrap">{markup}</span>'


class TextLabel(QLabel):
    """Wrapping text that asks for the width of its longest line, as a GTK label does.

    With natural_chars it asks for at most the width of that many average characters.
    A very long word, such as a file path, breaks after its separators or anywhere.
    """

    def __init__(
        self, text: str = "", *, role: str | None = None, tone: str | None = None, natural_chars: int | None = None,
    ):
        super().__init__()
        self._natural_chars = natural_chars
        self.setText(text)
        self.setWordWrap(True)
        if role is not None:
            self.setProperty("role", role)
        if tone is not None:
            self.setProperty("tone", tone)

    def setText(self, text: str) -> None:
        if _LONG_WORD.search(text):
            self.show_markup(breaking_markup(text), text)
            return
        self._text: str | None = text
        self.setTextFormat(Qt.TextFormat.PlainText)
        super().setText(text)

    def show_markup(self, markup: str, text: str | None = None) -> None:
        """Show markup; a text it spells out in the font of the label sets the width."""
        self._text = text
        self.setTextFormat(Qt.TextFormat.RichText)
        super().setText(markup)

    def text(self) -> str:
        return super().text() if self._text is None else self._text

    def _padding(self) -> tuple[int, int]:
        margins = self.contentsMargins()
        return margins.left() + margins.right(), margins.top() + margins.bottom()

    def _content_width(self, pieces: Iterable[str]) -> int:
        # Whole pixels can be narrower than the text, which then wraps.
        metrics = QFontMetricsF(self.font())
        return ceil(max((metrics.horizontalAdvance(piece) for piece in pieces), default=0))

    def _natural_width(self) -> int:
        if self._text is None:
            document = QTextDocument()
            document.setDefaultFont(self.font())
            document.setDocumentMargin(0)
            document.setHtml(self.text())
            return ceil(document.idealWidth())
        width = self._content_width(self.text().splitlines())
        if self._natural_chars is None:
            return width
        return min(width, self._natural_chars * self.fontMetrics().averageCharWidth())

    def sizeHint(self) -> QSize:
        self.ensurePolished()
        width = self._natural_width() + 1 + self._padding()[0]
        return QSize(width, self.heightForWidth(width))

    def minimumSizeHint(self) -> QSize:
        self.ensurePolished()
        if self._text is None:
            text = re.sub(r"<[^>]*>", " ", super().text())
        else:
            text = _break_long_words(self._text)
        width = self._content_width(text.replace(_BREAK, " ").split()) + 1 + self._padding()[0]
        return QSize(width, self.fontMetrics().height() + self._padding()[1])


_NARROW_CHOICE = 640  # A longer caption, such as a file path, can be cut.


class DropDown(QComboBox):
    """A combo box with the arrow GTK draws, as wide as its selected caption."""

    def __init__(self) -> None:
        super().__init__()
        self.currentIndexChanged.connect(self.updateGeometry)

    def setCurrentIndex(self, index: int) -> None:
        super().setCurrentIndex(index)
        self.updateGeometry()

    def sizeHint(self) -> QSize:
        self.ensurePolished()
        return QSize(self.fontMetrics().horizontalAdvance(self.currentText()) + 48, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        size = self.sizeHint()
        return QSize(min(size.width(), _NARROW_CHOICE), size.height())

    def showPopup(self) -> None:
        """Open a list as wide as its longest caption, inside the screen."""
        view, screen = self.view(), self.screen().availableGeometry()
        needed = view.sizeHintForColumn(0) + 2
        if self.count() > self.maxVisibleItems():
            needed += view.verticalScrollBar().sizeHint().width()
        view.setMinimumWidth(min(needed, screen.width()) if needed > self.width() else 0)
        super().showPopup()
        popup = view.window()
        beyond = popup.geometry().right() - screen.right()
        if beyond > 0:
            popup.move(popup.x() - beyond, popup.y())

    def wheelEvent(self, event: QWheelEvent) -> None:
        # The page below the pointer scrolls; the choice stays.
        event.ignore()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        colors = palette_for(is_dark())
        arrow = tinted_pixmap(
            ARROW_ICON, colors["ink"] if self.isEnabled() else blend(colors["ink"], colors["input"], DISABLED_OPACITY), 16, self.devicePixelRatioF(),
        )
        with QPainter(self) as painter:
            painter.drawPixmap(self.width() - 31, (self.height() - 16) // 2, arrow)


class KeyDropDown(DropDown):
    """Caption selection with stable, opaque application keys."""

    def __init__(self) -> None:
        super().__init__()
        # Item data would turn an enumeration member into its plain value.
        self._keys: list[Hashable] = []

    def replace_choices(self, items: Iterable[tuple[Hashable, str]], selected: Hashable = None) -> None:
        self.blockSignals(True)
        self.clear()
        self._keys = []
        for key, title in items:
            self.add_choice(key, title)
        self.setCurrentIndex(max(0, self.index_of(selected)))
        self.blockSignals(False)

    def add_choice(self, key: Hashable, title: str) -> None:
        self._keys.append(key)
        self.addItem(title)

    def add_separator(self) -> None:
        self._keys.append(None)
        self.insertSeparator(self.count())

    def index_of(self, key: Hashable) -> int:
        """Position of an equal key, or -1."""
        return self._keys.index(key) if key in self._keys else -1

    def get_selected_key(self) -> Any:
        index = self.currentIndex()
        return self._keys[index] if index >= 0 else None


class NumberField(QSpinBox):
    """A whole number with the step commands GTK shows at its end."""

    def __init__(self, lower: int, upper: int):
        super().__init__()
        self.setRange(lower, upper)
        self.setKeyboardTracking(False)
        self.setCorrectionMode(QAbstractSpinBox.CorrectionMode.CorrectToNearestValue)
        self.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self._steps = (
            _StepButton(DECREASE_ICON, self, self.stepDown), _StepButton(INCREASE_ICON, self, self.stepUp),
        )
        self._steps[1].setProperty("last", True)
        self.valueChanged.connect(lambda _value: self._apply_limits())
        self._apply_limits()

    def set_upper(self, upper: int) -> None:
        self.setMaximum(upper)
        self._apply_limits()

    def _apply_limits(self) -> None:
        self._steps[0].setEnabled(self.value() > self.minimum())
        self._steps[1].setEnabled(self.value() < self.maximum())

    def validate(self, text: str, position: int) -> object:
        # A value outside the limits can be typed and is corrected afterwards.
        if text.isdecimal():
            within = self.minimum() <= int(text) <= self.maximum()
            return (QValidator.State.Acceptable if within else QValidator.State.Intermediate), text, position
        return super().validate(text, position)

    def fixup(self, text: str) -> str:
        return str(max(self.minimum(), min(self.maximum(), int(text)))) if text.isdecimal() else super().fixup(text)

    def _place_steps(self) -> None:
        # The border of a focused field is wider.
        border = 2 if self.hasFocus() else 1
        for index, step in enumerate(self._steps):
            left = self.width() - 1 - _StepButton.WIDTH * (2 - index)
            right = self.width() - border if index == 1 else left + _StepButton.WIDTH
            step.setGeometry(left, border, right - left, self.height() - 2 * border)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._place_steps()

    def focusInEvent(self, event: QFocusEvent) -> None:
        super().focusInEvent(event)
        self._place_steps()

    def focusOutEvent(self, event: QFocusEvent) -> None:
        super().focusOutEvent(event)
        self._place_steps()

    def wheelEvent(self, event: QWheelEvent) -> None:
        # Neither the number nor the page moves, as in GTK.
        event.accept()


class _StepButton(QPushButton):
    WIDTH = 33

    def __init__(self, glyph: str, owner: QWidget, step: Callable[[], None]):
        super().__init__(owner)
        self._glyph = glyph
        self.setProperty("role", "step")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoRepeat(True)
        self.clicked.connect(lambda _checked=False: step())

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        colors = palette_for(is_dark())
        color = colors["ink"] if self.isEnabled() else blend(colors["ink"], colors["input"], DISABLED_STEP_OPACITY)
        glyph = tinted_pixmap(self._glyph, color, 16, self.devicePixelRatioF())
        with QPainter(self) as painter:
            painter.drawPixmap((self.WIDTH - 15) // 2, (self.height() - 16) // 2, glyph)


class _TabBar(QTabBar):
    """Captions that leave the wheel to the page around them."""

    def wheelEvent(self, event: QWheelEvent) -> None:
        event.ignore()


class PageTabWidget(QTabWidget):
    """Tabs across a whole page, each with its own scrolling content."""

    def __init__(self) -> None:
        super().__init__()
        self.setTabBar(_TabBar())
        self.setProperty("role", "page-tabs")
        self.setDocumentMode(False)
        self.tabBar().setExpanding(False)


class Tabs(QTabWidget):
    """Tabs as tall as their tallest page."""

    def __init__(self) -> None:
        super().__init__()
        self.setTabBar(_TabBar())

    def heightForWidth(self, width: int) -> int:
        pages = [page for index in range(self.count()) if (page := self.widget(index)) is not None]
        return self.tabBar().sizeHint().height() + max((page.heightForWidth(width) for page in pages), default=0)


class CheckBox(QCheckBox):
    """A check box with the mark GTK draws."""

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if not self.isChecked():
            return
        option = QStyleOptionButton()
        self.initStyleOption(option)
        box = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, self)
        mark = tinted_pixmap(CHECK_ICON, palette_for(is_dark())["canvas"], 14, self.devicePixelRatioF())
        with QPainter(self) as painter:
            painter.drawPixmap(box.x() + (box.width() - 14) // 2, box.y() + (box.height() - 14) // 2, mark)


class CheckCaption(TextLabel):
    """The wrapping caption of a check box, which also switches it."""

    def __init__(self, text: str, box: QCheckBox):
        super().__init__(text)
        self._box = box
        self.setBuddy(box)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self._box.click()


def _fold_color() -> str:
    colors = palette_for(is_dark())
    return blend(colors["ink"], colors["canvas"], 0.7)


class FoldButton(QPushButton):
    """A caption with an arrow that folds the content below it away."""

    def __init__(self, *, expanded: bool):
        super().__init__()
        self.setProperty("role", "fold")
        self.setCheckable(True)
        self.setChecked(expanded)
        self.setAutoDefault(True)

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        arrow = tinted_pixmap(ARROW_ICON, _fold_color(), 16, self.devicePixelRatioF())
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.translate(8, self.height() / 2)
            if not self.isChecked():
                painter.rotate(-90)
            painter.drawPixmap(-8, -8, arrow)


class DisclosureButton(QPushButton):
    """A soft command that shows and hides the content below it, with an arrow after its caption."""

    def __init__(self, show_caption: str, hide_caption: str):
        super().__init__()
        self._captions = (show_caption, hide_caption)
        self.setProperty("role", "primary-soft")
        self.setProperty("disclosure", True)
        self.setCheckable(True)
        self.setAutoDefault(True)
        self.toggled.connect(self._update_caption)
        self._update_caption(False)

    def _update_caption(self, expanded: bool) -> None:
        self.setText(self._captions[expanded])

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        arrow = tinted_pixmap(ARROW_ICON, palette_for(is_dark())["primary_ink"], 16, self.devicePixelRatioF())
        with QPainter(self) as painter:
            painter.translate(self.width() - 22, self.height() / 2)
            if self.isChecked():
                painter.rotate(180)
            painter.drawPixmap(-8, -8, arrow)


class GlyphLabel(QLabel):
    """A bundled glyph in a named palette colour."""

    def __init__(self, glyph: str, color: str, size: int):
        super().__init__()
        self._glyph, self._color, self._size = glyph, color, size
        self.setFixedSize(size, size)
        self._refresh()

    def _refresh(self) -> None:
        color = palette_for(is_dark())[self._color]
        self.setPixmap(tinted_pixmap(self._glyph, color, self._size, self.devicePixelRatioF()))

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if hasattr(self, "_glyph") and event.type() in REPAINT_EVENTS:
            self._refresh()


class LogoLabel(QLabel):
    """The application wordmark of the current theme."""

    def __init__(self, width: int):
        super().__init__()
        self._width = width
        self.setAccessibleName("UtilityTracker")
        self._refresh()

    def _refresh(self) -> None:
        self.setPixmap(logo_pixmap(is_dark(), self._width, self.devicePixelRatioF()))

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if hasattr(self, "_width") and event.type() in REPAINT_EVENTS:
            self._refresh()


class ElidedLabel(QLabel):
    """One line that shortens at the end; the complete text stays available."""

    def __init__(self):
        super().__init__()
        self._message = ""

    def set_message(self, message: str) -> None:
        self._message = message
        self.setAccessibleName(message)
        self.setToolTip(message)
        self._elide()

    def message(self) -> str:
        return self._message

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        self.setText(self.fontMetrics().elidedText(
            self._message, Qt.TextElideMode.ElideRight, self.contentsRect().width(),
        ))


class IconButton(QPushButton):
    """A filled sidebar command whose leading glyph takes its caption colour."""

    def __init__(self, glyph: str, caption: str, color: str, *, size: int = 16, gap: int = 8):
        super().__init__(caption)
        self._glyph, self._color, self._size, self._gap = glyph, color, size, gap - 4
        self.setIconSize(QSize(size + self._gap, size))
        self._refresh()

    def _refresh(self) -> None:
        pixmap = tinted_pixmap(
            self._glyph, self._color, self._size, self.devicePixelRatioF(), trailing=self._gap,
        )
        icon = QIcon(pixmap)
        icon.addPixmap(tinted_pixmap(
            self._glyph, blend(self._color, palette_for(is_dark())["sidebar"], DISABLED_BUTTON_OPACITY),
            self._size, self.devicePixelRatioF(), trailing=self._gap,
        ), QIcon.Mode.Disabled)
        self.setIcon(icon)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if hasattr(self, "_glyph") and event.type() in REPAINT_EVENTS:
            self._refresh()


class CopyAmountButton(QPushButton):
    """An amount followed by its copy glyph; it briefly reports a successful copy."""

    def __init__(self, display: str, copy: Callable[[], bool]):
        super().__init__(display)
        self._display, self._copy = display, copy
        self._copied = False
        self.setProperty("role", "copy-amount")
        self._feedback = QTimer(self)
        self._feedback.setSingleShot(True)
        self._feedback.setInterval(COPY_FEEDBACK_MS)
        self._feedback.timeout.connect(self._restore)
        self.clicked.connect(self._activate)
        self._restore()

    def _activate(self) -> None:
        self._restore()
        if self._copy():
            self._feedback.start()
            self._show(copied=True)

    def _restore(self) -> None:
        self._feedback.stop()
        self._show(copied=False)

    def _show(self, *, copied: bool) -> None:
        self._copied = copied
        self.setToolTip(AMOUNT_COPIED_HINT if copied else COPY_AMOUNT_HINT)
        self.setAccessibleName((amount_copied_label if copied else copy_amount_label)(self._display))
        self.setProperty("copied", copied)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        name = "success_ink" if self._copied else "ink" if self.underMouse() or (self.hasFocus() and self.property(FOCUS_VISIBLE)) else "muted"
        glyph = tinted_pixmap(
            CHECK_ICON if self._copied else COPY_ICON, palette_for(is_dark())[name], 16, self.devicePixelRatioF(),
        )
        with QPainter(self) as painter:
            painter.drawPixmap(self.width() - 20, (self.height() - 16) // 2, glyph)

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        self._restore()


class _MenuPopup(QWidget):
    """The rounded surface of an overflow menu with an arrow to its button."""

    closed = Signal()
    ARROW, RADIUS, PADDING, SHADOW = 12, 15, 8, 14

    LIST_WIDTH, LIST_HEIGHT = 240, 240

    def __init__(self, parent: QWidget, *, scrollable: bool):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.items = QVBoxLayout()
        self.items.setSpacing(4)
        self._scroll = ScrollArea() if scrollable else None
        layout = QVBoxLayout(self)
        side = self.SHADOW + self.PADDING
        layout.setContentsMargins(side, side + self.ARROW, side, side)
        if self._scroll is None:
            layout.addLayout(self.items)
        else:
            content = QWidget()
            self.items.setContentsMargins(0, 0, 0, 0)
            content.setLayout(self.items)
            self._scroll.setWidget(content)
            self._scroll.setFixedWidth(self.LIST_WIDTH)
            self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            layout.addWidget(self._scroll)
        self._arrow_center = 0

    def show_below(self, button: QWidget) -> None:
        if self._scroll is not None:
            self._scroll.setFixedHeight(min(self.LIST_HEIGHT, self.items.sizeHint().height()))
        self.adjustSize()
        anchor = button.mapToGlobal(QPoint(button.width(), button.height()))
        screen = button.screen().availableGeometry()
        x = max(screen.left(), min(anchor.x(), screen.right() + 1) - self.width() + self.SHADOW)
        self._arrow_center = min(
            anchor.x() - button.width() // 2 - x, self.width() - self.SHADOW - self.RADIUS - self.ARROW // 2,
        )
        self.move(x, min(anchor.y(), screen.bottom() + 1 - self.height() + self.SHADOW) - self.SHADOW)
        self.show()

    def paintEvent(self, event: QPaintEvent) -> None:
        body = QRectF(self.rect()).adjusted(self.SHADOW, self.SHADOW + self.ARROW, -self.SHADOW, -self.SHADOW)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            for spread in range(self.SHADOW, 0, -1):
                painter.setBrush(QColor(0, 0, 6, 13 if spread == 1 else 2 + (self.SHADOW - spread) // 5))
                painter.drawRoundedRect(
                    body.adjusted(-spread, -spread + 1, spread, spread), self.RADIUS + spread, self.RADIUS + spread,
                )
            surface = QPainterPath()
            surface.addRoundedRect(body, self.RADIUS, self.RADIUS)
            arrow = QPainterPath(QPointF(self._arrow_center - self.ARROW, body.top() + 1))
            arrow.lineTo(self._arrow_center, self.SHADOW)
            arrow.lineTo(self._arrow_center + self.ARROW, body.top() + 1)
            arrow.closeSubpath()
            painter.setBrush(QColor(MENU_COLORS[is_dark()][0]))
            painter.drawPath(surface.united(arrow))

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        self.closed.emit()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            self.focusNextPrevChild(event.key() == Qt.Key.Key_Down)
            focused = self.focusWidget()
            if self._scroll is not None and focused is not None:
                self._scroll.ensureWidgetVisible(focused, 0, 0)
            return
        super().keyPressEvent(event)


class _MenuItem(QPushButton):
    """A command whose caption wraps at the width of the menu."""

    TEXT_WIDTH = _MenuPopup.LIST_WIDTH - 28

    def __init__(self, caption: str, parent: QWidget):
        super().__init__(caption, parent)
        self._caption = caption
        self.setAccessibleName(caption)

    def wrap(self) -> None:
        self.ensurePolished()
        lines: list[str] = []
        for word in self._caption.split(" "):
            if lines and self.fontMetrics().horizontalAdvance(f"{lines[-1]} {word}") <= self.TEXT_WIDTH:
                lines[-1] += f" {word}"
            else:
                lines.append(word)
        self.setText("\n".join(lines))


class OverflowMenu(QPushButton):
    """Commands anchored to their record or page heading; a scrollable one has a fixed width and a limited height."""

    def __init__(self, glyph: str, caption: str, *, scrollable: bool = False):
        super().__init__(glyph)
        self.setProperty("role", "overflow")
        self.setToolTip(caption)
        self.setAccessibleName(caption)
        self.popup = _MenuPopup(self, scrollable=scrollable)
        self._scrollable = scrollable
        self.popup.closed.connect(lambda: self._mark(is_open=False))
        self.setAutoDefault(True)
        self.clicked.connect(self._open)

    def _open(self) -> None:
        self._mark(is_open=True)
        self.popup.show_below(self)

    def _mark(self, *, is_open: bool) -> None:
        self.setProperty("open", is_open)
        self.style().unpolish(self)
        self.style().polish(self)

    def add_action(
        self, caption: str, callback: Callable[[], None], *, destructive: bool = False, enabled: bool = True,
    ) -> QPushButton:
        button = _MenuItem(caption, self.popup)
        button.setProperty("role", "menu-item")
        button.setEnabled(enabled)
        if destructive:
            button.setProperty("tone", "danger")
        button.setAutoDefault(True)

        def activate() -> None:
            self.popup.close()
            callback()

        button.clicked.connect(activate)
        self.popup.items.addWidget(button)
        if self._scrollable:
            button.wrap()
        return button

    def add_separator(self) -> None:
        line = QFrame()
        line.setProperty("role", "menu-separator")
        line.setFixedHeight(1)
        self.popup.items.addWidget(line)
