"""Height-for-width layouts that arrange Qt widgets the way the GTK screens do."""
from collections.abc import Sequence
from math import ceil

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtWidgets import QLabel, QLayout, QLayoutItem, QWidget

Placement = tuple[QLayoutItem, QRect]


class MeasuredLayout(QLayout):
    """Lay out visible items by one placement rule for measuring and for allocation."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # type: ignore[override]
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:  # type: ignore[override]
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def shown(self) -> list[QLayoutItem]:
        return [item for item in self._items if not item.isEmpty()]

    def place(self, width: int) -> tuple[list[Placement], int]:
        """Return item rectangles inside a content width, and the content height."""
        raise NotImplementedError

    def widths(self) -> tuple[int, int]:
        """Return the minimum and the natural content width."""
        raise NotImplementedError

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation.Horizontal

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        frame = self.contentsMargins()
        return self.place(max(0, width - frame.left() - frame.right()))[1] + frame.top() + frame.bottom()

    def _size(self, width: int) -> QSize:
        frame = self.contentsMargins()
        total = width + frame.left() + frame.right()
        return QSize(total, self.heightForWidth(total))

    def sizeHint(self) -> QSize:
        return self._size(self.widths()[1])

    def minimumSize(self) -> QSize:
        minimum, natural = self.widths()
        return QSize(self._size(minimum).width(), self._size(natural).height())

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        area = rect.marginsRemoved(self.contentsMargins())
        for item, box in self.place(area.width())[0]:
            item.setGeometry(box.translated(area.topLeft()))


def item_height(item: QLayoutItem, width: int) -> int:
    if item.hasHeightForWidth():
        return item.heightForWidth(width)
    return item.sizeHint().height()


class ClampLayout(MeasuredLayout):
    """One centred item that grows slower above a threshold and stops at a maximum, as in `Adw.Clamp`."""

    _EASING = 3

    def __init__(self, parent: QWidget, *, maximum: int, threshold: int):
        super().__init__(parent)
        self._maximum, self._threshold = maximum, threshold

    def widths(self) -> tuple[int, int]:
        items = self.shown()
        minimum = max((item.minimumSize().width() for item in items), default=0)
        natural = max((item.sizeHint().width() for item in items), default=0)
        lower = max(self._threshold, minimum)
        if lower < natural < self._maximum:
            # The width at which the item gets its natural width.
            reserve = self._maximum - lower
            natural = lower + ceil(self._EASING * reserve * (1 - (1 - (natural - lower) / reserve) ** (1 / 3)))
        return minimum, max(minimum, min(self._maximum, natural))

    def _clamped(self, width: int) -> int:
        lower = max(self._threshold, self.widths()[0])
        reserve = max(0, self._maximum - lower)
        if width <= lower or reserve == 0:
            return min(width, lower)
        progress = min(1.0, (width - lower) / (self._EASING * reserve))
        return lower + int(reserve * (1 - (1 - progress) ** 3))

    def place(self, width: int) -> tuple[list[Placement], int]:
        inner = self._clamped(width)
        placements = [(item, QRect((width - inner) // 2, 0, inner, item_height(item, inner))) for item in self.shown()]
        return placements, max((box.height() for _, box in placements), default=0)


class ActionLayout(MeasuredLayout):
    """Commands at the end of one row, or below each other when the row is too narrow."""

    GAP = 6

    def widths(self) -> tuple[int, int]:
        sizes = [item.sizeHint().width() for item in self.shown()]
        return max(sizes, default=0), sum(sizes) + self.GAP * max(0, len(sizes) - 1)

    def place(self, width: int) -> tuple[list[Placement], int]:
        items = self.shown()
        natural = self.widths()[1]
        row = natural <= width
        sizes = [item.sizeHint() for item in items]
        height = max((size.height() for size in sizes), default=0)
        placements: list[Placement] = []
        x, y = width - natural, 0
        for item, size in zip(items, sizes):
            if row:
                placements.append((item, QRect(x, 0, size.width(), height)))
                x += size.width() + self.GAP
            else:
                item_width = min(size.width(), width)
                placements.append((item, QRect(width - item_width, y, item_width, size.height())))
                y += size.height() + self.GAP
        return placements, height if row else max(0, y - self.GAP)


class CardLayout(MeasuredLayout):
    """Cards of one height in two equal columns, or in one where two do not fit."""

    GAP = 24

    def widths(self) -> tuple[int, int]:
        items = self.shown()
        minimum = max((item.minimumSize().width() for item in items), default=0)
        natural = max((item.sizeHint().width() for item in items), default=0)
        return minimum, natural * 2 + (self.GAP if items else 0)

    def place(self, width: int) -> tuple[list[Placement], int]:
        items = self.shown()
        columns = 2 if width >= self.widths()[0] * 2 + self.GAP else 1
        card_width = (width - self.GAP) // 2 if columns == 2 else width
        height = max((item_height(item, card_width) for item in items), default=0)
        placements: list[Placement] = []
        for index, item in enumerate(items):
            x = (index % columns) * (card_width + self.GAP)
            if columns == 2 and index == len(items) - 1 and len(items) % 2:
                x = (width - card_width) // 2
            placements.append((item, QRect(x, index // columns * (height + self.GAP), card_width, height)))
        rows = -(-len(items) // columns)
        return placements, rows * height + self.GAP * max(0, rows - 1)


class CardHeaderLayout(MeasuredLayout):
    """A title with its badge at the right; the badge wraps before the title does."""

    GAP = 16

    def widths(self) -> tuple[int, int]:
        items = self.shown()
        gaps = self.GAP * max(0, len(items) - 1)
        return (
            sum(item.minimumSize().width() for item in items) + gaps,
            sum(item.sizeHint().width() for item in items) + gaps,
        )

    def place(self, width: int) -> tuple[list[Placement], int]:
        title, *badges = self.shown()
        if not badges:
            height = item_height(title, width)
            return [(title, QRect(0, 0, width, height))], height
        badge = badges[0]
        available = width - self.GAP - min(title.sizeHint().width(), width - self.GAP - badge.minimumSize().width())
        badge_width = min(badge.sizeHint().width(), available)
        label = badge.widget()
        if badge_width < badge.sizeHint().width() and isinstance(label, QLabel):
            badge_width = wrapped_width(label, badge_width)
        title_width = width - self.GAP - badge_width
        sizes = [(title_width, item_height(title, title_width)), (badge_width, item_height(badge, badge_width))]
        # A wrapped badge keeps the row as tall as the title beside an unwrapped badge.
        beside_natural = max(title.minimumSize().width(), width - self.GAP - badge.sizeHint().width())
        height = max(item_height(title, beside_natural), *(size[1] for size in sizes))
        return [
            (item, QRect(x, (height - size[1]) // 2, *size))
            for item, x, size in zip((title, badge), (0, title_width + self.GAP), sizes)
        ], height


def wrapped_width(label: QLabel, width: int) -> int:
    """Width that the wrapped lines of a label really use."""
    margins = label.contentsMargins()
    padding = margins.left() + margins.right()
    lines = label.fontMetrics().boundingRect(
        QRect(0, 0, width - padding, 0), int(Qt.TextFlag.TextWordWrap), label.text(),
    )
    return min(width, lines.width() + 1 + padding)


class SummaryLayout(MeasuredLayout):
    """Period summaries in one, two or three columns that keep their reading order."""

    COLUMN_GAP, ROW_GAP = 18, 8
    _THREE_COLUMNS = ((0, 0), (1, 0), (0, 1), (1, 1), (2, 0), (2, 1))

    def widths(self) -> tuple[int, int]:
        items = self.shown()
        minimum = max((item.minimumSize().width() for item in items), default=0)
        natural = self._natural(items)
        columns = 3 if len(items) >= 5 else min(2, len(items))
        return minimum, columns * natural + self.COLUMN_GAP * max(0, columns - 1)

    @staticmethod
    def _natural(items: Sequence[QLayoutItem]) -> int:
        return max((item.sizeHint().width() for item in items), default=0)

    def place(self, width: int) -> tuple[list[Placement], int]:
        items = self.shown()
        natural = self._natural(items)
        columns = next((
            count for count, needed in ((3, 5), (2, 2))
            if len(items) >= needed and width >= count * natural + self.COLUMN_GAP * (count - 1)
        ), 1)
        column_width = max(0, (width - self.COLUMN_GAP * (columns - 1)) // columns)
        cells, heights = [], [0] * (len(items) + 1)
        for index, item in enumerate(items):
            if columns == 3:
                column, row = self._THREE_COLUMNS[index % 6]
                row += index // 6 * 2
            else:
                column, row = index % columns, index // columns
            heights[row] = max(heights[row], item_height(item, column_width))
            cells.append((item, column, row))
        rows = max((row for _item, _column, row in cells), default=-1) + 1
        tops = [sum(heights[:row]) + self.ROW_GAP * row for row in range(rows)]
        placements = [
            (item, QRect(column * (column_width + self.COLUMN_GAP), tops[row], column_width, heights[row]))
            for item, column, row in cells
        ]
        return placements, sum(heights[:rows]) + self.ROW_GAP * max(0, rows - 1)


class SideCommandsLayout(MeasuredLayout):
    """Content with its commands at the right, or below it when both do not fit."""

    GAP = 16

    def widths(self) -> tuple[int, int]:
        items = self.shown()
        return (
            max((item.minimumSize().width() for item in items), default=0),
            sum(item.sizeHint().width() for item in items) + self.GAP * max(0, len(items) - 1),
        )

    def place(self, width: int) -> tuple[list[Placement], int]:
        items = self.shown()
        if len(items) == 2 and width >= self.widths()[1]:
            content, commands = items
            side = commands.sizeHint().width()
            main = width - side - self.GAP
            sizes = [(main, item_height(content, main)), (side, item_height(commands, side))]
            height = max(size[1] for size in sizes)
            return [
                (item, QRect(x, (height - box[1]) // 2, *box))
                for item, x, box in zip(items, (0, main + self.GAP), sizes)
            ], height
        placements, y = [], 0
        for item in items:
            height = item_height(item, width)
            placements.append((item, QRect(0, y, width, height)))
            y += height + self.GAP
        return placements, max(0, y - self.GAP)


class TableLayout(MeasuredLayout):
    """Adjacent cells whose columns share the width by their content, as in a GTK grid."""

    def __init__(self, columns: int, parent: QWidget | None = None, *, expanding: Sequence[int] = ()):
        super().__init__(parent)
        self._columns = columns
        self._expanding = tuple(expanding) or tuple(range(columns))

    def _column_widths(self) -> tuple[list[int], list[int]]:
        minimum, natural = [0] * self._columns, [0] * self._columns
        for index, item in enumerate(self._items):
            column = index % self._columns
            minimum[column] = max(minimum[column], item.minimumSize().width())
            natural[column] = max(natural[column], item.sizeHint().width())
        return minimum, natural

    def widths(self) -> tuple[int, int]:
        minimum, natural = self._column_widths()
        return sum(minimum), sum(natural)

    def _shares(self, width: int) -> list[int]:
        minimum, natural = self._column_widths()
        shares: dict[int, int] = {}
        # Narrow columns keep their natural width and the others share what is left,
        # but no column becomes narrower than its longest word.
        while True:
            left = width - sum(shares.values())
            open_columns = sorted((c for c in range(self._columns) if c not in shares), key=natural.__getitem__)
            filled = {}
            for index, column in enumerate(open_columns):
                filled[column] = min(natural[column], left // (len(open_columns) - index))
                left -= filled[column]
            short = {column: minimum[column] for column, share in filled.items() if share < minimum[column]}
            if not short:
                shares.update(filled)
                break
            shares.update(short)
        extra = max(0, width - sum(shares.values()))
        for index, column in enumerate(self._expanding):
            count = len(self._expanding)
            shares[column] += extra * (index + 1) // count - extra * index // count
        return [shares[column] for column in range(self._columns)]

    def place(self, width: int) -> tuple[list[Placement], int]:
        shares = self._shares(width)
        lefts = [sum(shares[:column]) for column in range(self._columns)]
        placements: list[Placement] = []
        y = 0
        for start in range(0, len(self._items), self._columns):
            row = self._items[start:start + self._columns]
            height = max(item_height(item, share) for item, share in zip(row, shares))
            placements.extend(
                (item, QRect(left, y, share, height)) for item, left, share in zip(row, lefts, shares)
            )
            y += height
        return placements, y
