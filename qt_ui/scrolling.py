"""Scrollable surfaces and the page stack of the Qt desktop."""
from PySide6.QtCore import QEasingCurve, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QFrame, QScrollArea, QScrollBar, QStyle, QWidget

PAGE_TRANSITION_MS = 250


class ScrollArea(QScrollArea):
    """Vertical scrolling whose bar lies over the content and takes no width from it."""

    def __init__(self, content: QWidget | None = None):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._measuring = False
        self._bar = QScrollBar(Qt.Orientation.Vertical, self)
        source = self.verticalScrollBar()
        source.rangeChanged.connect(self._sync_bar)
        source.valueChanged.connect(self._bar.setValue)
        self._bar.valueChanged.connect(source.setValue)
        self._sync_bar()
        if content is not None:
            self.setWidget(content)

    def setWidget(self, widget: QWidget) -> None:
        super().setWidget(widget)
        # The window or card below supplies the background.
        widget.setAutoFillBackground(False)

    def replace_content(self, content: QWidget) -> None:
        """Show new content at the scroll position of the previous one."""
        position = self.verticalScrollBar().value()
        previous = self.takeWidget()
        self.setWidget(content)
        if previous is not None:
            previous.hide()
            previous.deleteLater()
        content.show()
        self.verticalScrollBar().setValue(position)

    def request_content_size(self, enabled: bool) -> None:
        """Ask for the complete content while a window measures itself to open."""
        self._measuring = enabled
        self.updateGeometry()

    def sizeHint(self) -> QSize:
        content = self.widget()
        return content.sizeHint() if content is not None else super().sizeHint()

    def hasHeightForWidth(self) -> bool:
        return self._measuring

    def heightForWidth(self, width: int) -> int:
        content = self.widget()
        return content.heightForWidth(width) if content is not None else super().heightForWidth(width)

    def _sync_bar(self) -> None:
        source = self.verticalScrollBar()
        self._bar.setPageStep(source.pageStep())
        self._bar.setSingleStep(source.singleStep())
        self._bar.setRange(source.minimum(), source.maximum())
        self._bar.setVisible(source.maximum() > source.minimum())
        self._bar.raise_()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        width = self._bar.sizeHint().width()
        self._bar.setGeometry(self.width() - width, 0, width, self.height())
        self._sync_bar()


class PageStack(QWidget):
    """Pages that replace each other with the sliding transition of the GTK stack."""

    def __init__(self) -> None:
        super().__init__()
        self._pages: list[QWidget] = []
        self._current: QWidget | None = None
        self._leaving: QWidget | None = None
        self._direction = 1
        self._transition = QVariantAnimation(self)
        self._transition.setStartValue(0.0)
        self._transition.setEndValue(1.0)
        self._transition.setDuration(PAGE_TRANSITION_MS)
        self._transition.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._transition.valueChanged.connect(lambda _value: self._place())
        self._transition.finished.connect(self._finish)

    def addWidget(self, page: QWidget) -> None:
        page.setParent(self)
        self._pages.append(page)
        if self._current is None:
            self._current = page
        page.setVisible(page is self._current)
        self._place()

    def setCurrentWidget(self, page: QWidget) -> None:
        if page is self._current:
            return
        self._transition.stop()
        self._finish()
        previous, self._current = self._current, page
        animated = self.isVisible() and self.style().styleHint(
            QStyle.StyleHint.SH_Widget_Animation_Duration, None, self,
        ) > 0
        if previous is not None and animated:
            self._leaving = previous
            self._direction = 1 if self._pages.index(page) > self._pages.index(previous) else -1
        elif previous is not None:
            previous.hide()
        page.setGeometry(self.rect())
        page.show()
        page.raise_()
        if self._leaving is not None:
            self._transition.start()
        self._place()

    def _finish(self) -> None:
        if self._leaving is not None:
            self._leaving.hide()
            self._leaving = None
        self._place()

    def _place(self) -> None:
        if self._current is None:
            return
        rest = 0
        if self._leaving is not None:
            travelled = round(self.width() * self._transition.currentValue())
            rest = self._direction * (self.width() - travelled)
            self._leaving.setGeometry(rest - self._direction * self.width(), 0, self.width(), self.height())
        self._current.setGeometry(rest, 0, self.width(), self.height())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._place()
