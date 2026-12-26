"""Qt stylesheet and palette built from the shared application palette."""
from colorsys import hls_to_rgb, rgb_to_hls

from PySide6.QtGui import QColor, QPalette

from presentation.palette import palette_for

_BUTTON_ROLES = ("primary", "primary-soft", "secondary", "success", "warning", "danger")

# GTK fades a disabled control itself, and the application style fades buttons once more.
DISABLED_OPACITY = 0.5
DISABLED_STEP_OPACITY = 0.3
DISABLED_BUTTON_OPACITY = 0.45 * DISABLED_OPACITY
DISABLED_SIDEBAR_OPACITY = 0.3
UNAVAILABLE_AMOUNT_OPACITY = 0.45

# Surface and text of the libadwaita popover, by dark theme.
MENU_COLORS = {False: ("#FFFFFF", "#333338"), True: ("#36363A", "#FFFFFF")}

# Set on the control that shows its keyboard focus; qt_ui.focus_ring draws the ring.
FOCUS_VISIBLE = "focus-visible"

# Space after each tab, a part of its rectangle.
TAB_GAP = 8

_BUTTON_CORNER = 8
_ROLE_CORNERS = {"copy-amount": 6, "menu-item": 9, "fold": 6, "log": 7, "update": 7}

# The colour libadwaita gives to a link, by dark theme.
LINK_COLORS = {False: "#646464", True: "#CCCCCC"}


def button_corner(role: str | None) -> int:
    """Corner radius of a button by its role."""
    return _ROLE_CORNERS.get(role or "", _BUTTON_CORNER)


def _channels(color: str) -> list[float]:
    return [int(color[index:index + 2], 16) / 255 for index in (1, 3, 5)]


def _hex(channels) -> str:
    return "#" + "".join(f"{round(min(1, max(0, value)) * 255):02X}" for value in channels)


def blend(color: str, background: str, opacity: float) -> str:
    """Opaque result of a colour drawn at an opacity over a background."""
    return _hex(
        top * opacity + bottom * (1 - opacity)
        for top, bottom in zip(_channels(color), _channels(background))
    )


def _shade(color: str, factor: float) -> str:
    """GTK's shade(): scale lightness and saturation."""
    hue, lightness, saturation = rgb_to_hls(*_channels(color))
    return _hex(hls_to_rgb(hue, min(1, lightness * factor), min(1, saturation * factor)))


def native_palette(dark: bool) -> QPalette:
    colors = palette_for(dark)
    palette = QPalette()
    role = QPalette.ColorRole
    for target, name in {
        role.Window: "canvas", role.WindowText: "ink", role.Base: "input",
        role.AlternateBase: "surface", role.Text: "ink", role.Button: "surface",
        role.ButtonText: "ink", role.ToolTipBase: "surface", role.ToolTipText: "ink",
        role.PlaceholderText: "muted", role.Highlight: "primary_soft",
        role.HighlightedText: "primary_ink", role.Accent: "accent",
        role.Mid: "line", role.Light: "surface", role.Midlight: "line",
        role.Dark: "input_line", role.Shadow: "line",
    }.items():
        palette.setColor(target, QColor(colors[name]))
    palette.setColor(role.Link, QColor(LINK_COLORS[dark]))
    for target in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, target, QColor(colors["muted"]))
    return palette


# Fonts belong here: the platform theme can restore its own fonts at run time.
# Bold text uses 600: Qt draws 700 of the Ubuntu font heavier than GTK does.
_BASE_STYLE = """
QWidget { font-family: "Cantarell", "Ubuntu", "sans-serif"; font-size: 14px; }
QMainWindow { background: @canvas; }
QDialog { background: @surface; }
QDialog[role="confirmation"] { background: @canvas; }
QScrollArea { border: none; background: transparent; }
QScrollArea > QWidget#qt_scrollarea_viewport { background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 0; }
QScrollBar::handle { background: @input_line; border-radius: 3px; margin: 2px; }
QScrollBar::handle:vertical { min-height: 32px; }
QScrollBar::handle:horizontal { min-width: 32px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QToolTip { background: @surface; color: @ink; border: 1px solid @line; padding: 6px; }

QLabel { qproperty-indent: 0; }
QDialogButtonBox { dialogbuttonbox-buttons-have-icons: 0; }
QLabel[role="page-title"] { color: @ink; font-size: 19px; font-weight: 600; }
QLabel[role="card-title"], QLabel[role="section-title"] {
    color: @ink; font-size: 18px; font-weight: 600;
}
QLabel[role="value-label"] { color: @muted; font-size: 12px; }
QLabel[role="amount-value"] { color: @muted; font-weight: 600; padding: 2px 4px; }
QLabel[role="section-description"] { color: @section_description; }

QFrame[role="card"] {
    background: @surface; border: 1px solid @line; border-radius: 12px;
}
QFrame[role="tabs"] { background: @surface; border: 1px solid @line; border-radius: 12px; }
QFrame[role="selection-total"] {
    background: @primary_soft; border: 1px solid @line; border-radius: 12px;
}
QFrame[role="selection-total"] QLabel { color: @primary_ink; }
QLabel[role="selection-sum"] { font-weight: 600; }
QLabel[role="history-summary"] { font-size: 12px; }

QLabel[role="status-badge"] {
    padding: 4px 9px; border-radius: 6px; font-size: 12px; font-weight: 600;
}
QLabel[role="filter-count"] {
    background: @primary_soft; color: @primary_ink;
    padding: 4px 9px; border-radius: 6px; font-size: 12px; font-weight: 600;
}
QLabel[role="progress"] { color: @progress_text; font-size: 11.7px; }
QProgressBar { background: @trough; border: none; border-radius: 4px; min-height: 8px; max-height: 8px; }
QProgressBar::chunk { background: #9D9D9D; border-radius: 4px; }
QLabel[role="status-badge"][tone="unpaid"] { background: @danger_soft; color: @danger_ink; }
QLabel[role="status-badge"][tone="paid"] { background: @success_soft; color: @success_ink; }
QLabel[role="status-badge"][tone="prepaid"],
QLabel[role="status-badge"][tone="warning"] { background: @warning_soft; color: @warning_ink; }
QLabel[role="status-badge"][tone="neutral"] { background: @secondary_soft; color: @secondary_ink; }
QFrame[role="reminder"], QLabel[role="prompt"], QLabel[role="form-status"] {
    border: 1px solid transparent; border-radius: 8px;
}
QLabel[role="prompt"], QLabel[role="form-status"] { padding: 16px; }
QLabel[role="form-status"] { background: @info_soft; color: @info_ink; }
QFrame[role="reminder"][tone="warning"], QLabel[role="prompt"] { background: @warning_soft; }
QFrame[role="reminder"][tone="warning"] QLabel, QLabel[role="prompt"] { color: @warning_ink; }
QFrame[role="reminder"][tone="info"] { background: @info_soft; }
QFrame[role="reminder"][tone="info"] QLabel { color: @info_ink; }
QLabel[role="reminder-title"] { font-size: 16px; font-weight: 600; }
QLabel[role="alert"] { padding: 14px 16px; border-radius: 8px; }
QLabel[role="alert"][tone="info"] { background: @info_soft; color: @info_ink; }
QLabel[role="alert"][tone="success"] { background: @success_soft; color: @success_ink; }
QLabel[role="alert"][tone="danger"], QLabel[role="form-error"] {
    background: @danger_soft; color: @danger_ink;
}
QLabel[role="form-error"] { padding: 13px 15px; border-radius: 8px; }

QWidget#sidebar { background: @sidebar; border-right: 1px solid @line; }
QFrame#sidebar-separator { background: @separator; border: none; }
QPushButton[role="sidebar"] {
    background: transparent; color: @ink; border: none; border-radius: @button_cornerpx;
    padding: 0 18px; min-height: 46px; text-align: left; font-weight: 500;
}
QPushButton[role="sidebar"]:hover, QPushButton[role="sidebar"]:pressed { background: transparent; }
QPushButton[role="sidebar"][active="true"] { color: @primary_ink; font-weight: 600; }
QPushButton[role="sidebar"]:disabled { background: transparent; color: @sidebar_disabled; }

QLineEdit, QComboBox, QSpinBox {
    background: @input; color: @ink; border: 1px solid @input_line; border-radius: 6px;
    min-height: 18px; padding: 9px 12px;
    selection-background-color: @primary_soft; selection-color: @primary_ink;
}
QLineEdit { padding: 9px 10px; }
QSpinBox { max-height: 18px; padding: 8px 78px 8px 10px; }
/* Without it Fusion opens the list as a menu over the field, with rows of its own height. */
QComboBox { font-weight: 600; combobox-popup: 0; }
QComboBox[role="compact-choice"] { padding-left: 16px; }
QComboBox[role="workspace-selector"] { padding-left: 14px; padding-right: 14px; }
QComboBox:hover { border-color: @accent; }
QLineEdit:disabled, QComboBox:disabled {
    color: @field_disabled; border-color: @field_line_disabled;
}
QLineEdit:focus { border: 2px solid @accent; padding: 8px 9px; }
QComboBox[@focus_visible="true"]:focus { border: 2px solid @accent; padding: 8px 11px; }
QSpinBox:focus { border: 2px solid @accent; padding: 7px 77px 7px 9px; }
QComboBox[role="compact-choice"][@focus_visible="true"]:focus { padding-left: 15px; }
QComboBox[role="workspace-selector"][@focus_visible="true"]:focus { padding-left: 13px; padding-right: 13px; }
QComboBox::drop-down { border: none; width: 21px; }
QComboBox::down-arrow { image: none; }
QComboBox QAbstractItemView {
    background: @surface; color: @ink; border: 1px solid @line;
    selection-background-color: @primary_soft; selection-color: @primary_ink; outline: none;
}
QComboBox QAbstractItemView::item { min-height: 32px; padding: 0 8px; }

QCheckBox, QRadioButton { spacing: 4px; }
QRadioButton[role="choice"] { padding: 4px; }
QCheckBox[role="field"] { padding: 3px; }
QCheckBox[role="amount"] { color: @muted; font-size: 12px; padding: 3px; }
QCheckBox[role="amount"]:disabled { color: @amount_disabled; }
QCheckBox[role="amount"][unavailable="true"]:disabled { color: @amount_unavailable; }
QCheckBox::indicator, QRadioButton::indicator {
    width: 16px; height: 16px; border: 2px solid @indicator; background: transparent;
}
QCheckBox::indicator { border-radius: 6px; }
QRadioButton::indicator { border-radius: 10px; }
QCheckBox::indicator:checked { background: @accent; border-color: @accent; }
QCheckBox:disabled, QRadioButton:disabled { color: @choice_disabled; }
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled { border-color: @indicator_disabled; }
QCheckBox[unavailable="true"]::indicator:disabled { border-color: @indicator_unavailable; }
QCheckBox::indicator:checked:disabled {
    background: @accent_disabled; border-color: @accent_disabled;
}
QRadioButton::indicator:checked {
    width: 8px; height: 8px; border: 6px solid @accent; background: @canvas;
}

QTabWidget::pane { border: none; border-top: 1px solid @line; background: transparent; top: -1px; }
QTabWidget::tab-bar { left: 8px; }
QTabBar { background: transparent; }
QTabBar::tab {
    background: transparent; color: @muted; border: none; border-bottom: 2px solid transparent;
    padding: 10px 4px; margin-right: @tab_gappx; min-width: 30px;
}
QTabBar::tab:hover { background: @primary_soft; }
QTabBar::tab:selected { color: @primary_ink; border-bottom-color: @accent; }

QLabel[role="table-header"], QLabel[role="table-cell"] {
    padding: 11px 10px; border-bottom: 1px solid @line;
}
QLabel[role="table-header"] { background: @secondary_soft; font-weight: 600; }
QLabel[role="table-cell"] { background: @surface; }
QFrame[role="table-commands"] { background: @surface; }
QFrame[role="table-cell"] { background: @surface; border: none; border-bottom: 1px solid @line; }
QLabel[role="table-cell"][total="true"] { font-weight: 600; }

QLabel:disabled { color: @text_disabled; }
QLabel[role="section-title"]:disabled { color: @text_disabled; }
QLabel[role="section-description"]:disabled { color: @description_disabled; }
QLabel[role="table-header"]:disabled {
    background: @header_disabled; color: @text_disabled; border-color: @cell_line_disabled;
}
QLabel[role="table-cell"]:disabled { border-color: @cell_line_disabled; }
QLabel[role="status-badge"][tone="neutral"]:disabled { background: @badge_disabled; color: @badge_text_disabled; }

QFrame#log-banner {
    background: @warning_soft; border: 1px solid transparent; border-radius: 8px;
}
QFrame#log-banner QLabel { color: @warning_ink; font-size: 12px; }
QFrame#update-strip {
    background: @info_soft; border: 1px solid transparent; border-radius: 8px;
}
QFrame#update-strip QLabel { color: @info_ink; font-size: 12px; }

QPushButton {
    border: none; border-radius: @button_cornerpx; min-height: 20px; padding: 9px 14px; font-weight: 600;
}
QPushButton, QCheckBox, QRadioButton, QTabBar { outline: none; }
"""


def _button_rules(dark: bool) -> str:
    colors = palette_for(dark)
    rules = ""
    for role in (*_BUTTON_ROLES, "log", "update"):
        tone = {"primary-soft": "primary", "log": "warning", "update": "info"}.get(role, role)
        background = colors["primary"] if role == "primary" else colors[f"{tone}_soft"]
        foreground = "#FFFFFF" if role == "primary" else colors[f"{tone}_ink"]
        if role in ("log", "update"):
            background = blend(background, colors["surface"], 0.5)
        # A button without a role is secondary.
        selector = "QPushButton" if role == "secondary" else f'QPushButton[role="{role}"]'
        rules += f"{selector} {{ background: {background}; color: {foreground}; }}\n"
        rules += f"{selector}:hover {{ background: {_shade(background, 0.95)}; }}\n"
        rules += f"{selector}:pressed {{ background: {_shade(background, 0.88)}; }}\n"
        rules += (
            f"{selector}:disabled {{ background: {blend(background, colors['surface'], DISABLED_BUTTON_OPACITY)};"
            f" color: {blend(foreground, colors['surface'], DISABLED_BUTTON_OPACITY)}; }}\n"
        )
    primary, sidebar = colors["primary"], colors["sidebar"]
    card_menu = colors["primary_soft" if dark else "secondary_soft"]
    menu_surface, menu_ink = MENU_COLORS[dark]
    return rules + f"""
QWidget#sidebar QPushButton[role="primary"]:disabled {{
    background: {blend(primary, sidebar, DISABLED_BUTTON_OPACITY)};
    color: {blend("#FFFFFF", sidebar, DISABLED_BUTTON_OPACITY)};
}}
QPushButton[role="overflow"] {{
    background: {card_menu}; color: {colors["primary_ink"]}; font-size: 20px;
    min-width: 40px; max-width: 40px; padding: 9px 0;
}}
QPushButton[role="overflow"]:hover, QPushButton[role="overflow"][open="true"] {{
    background: {colors["primary_soft"]};
}}
QPushButton[role="menu-item"] {{
    background: transparent; color: {menu_ink}; border-radius: {button_corner("menu-item")}px;
    min-height: 24px; padding: 5px 17px; text-align: left;
}}
QPushButton[role="menu-item"]:disabled {{
    background: transparent; color: {blend(menu_ink, menu_surface, DISABLED_BUTTON_OPACITY)};
}}
QFrame[role="menu-separator"] {{ background: {blend(menu_ink, menu_surface, 0.15)}; border: none; }}
QPushButton[disclosure="true"] {{ padding-right: 38px; }}
QPushButton[role="menu-item"]:hover {{ background: {blend(menu_ink, menu_surface, 0.07)}; }}
QPushButton[role="menu-item"]:pressed {{ background: {blend(menu_ink, menu_surface, 0.16)}; }}
QPushButton[role="copy-amount"] {{
    background: transparent; color: {colors["muted"]}; min-height: 16px; padding: 2px 24px 2px 4px; text-align: left;
}}
QPushButton[role="copy-amount"]:hover, QPushButton[role="copy-amount"][{FOCUS_VISIBLE}="true"]:focus {{
    background: transparent; color: {colors["ink"]}; border-radius: {button_corner("copy-amount")}px;
}}
QPushButton[role="copy-amount"][copied="true"] {{ color: {colors["success_ink"]}; }}
QPushButton[role="menu-item"][tone="danger"] {{
    background: {colors["danger_soft"]}; color: {colors["danger_ink"]}; border-radius: 8px;
    min-height: 20px; padding: 9px 14px;
}}
QPushButton[role="menu-item"][tone="danger"]:hover {{ background: {_shade(colors["danger_soft"], 0.95)}; }}
QPushButton[role="menu-item"][tone="danger"]:pressed {{ background: {_shade(colors["danger_soft"], 0.88)}; }}
QPushButton[role="fold"] {{
    background: transparent; color: {colors["ink"]}; font-weight: normal;
    min-height: 0; padding: 0 6px 0 16px; text-align: left; border-radius: {button_corner("fold")}px;
}}
QPushButton[role="step"] {{
    background: transparent; border: none; border-left: 1px solid {colors["line"]}; border-radius: 0; padding: 0;
}}
QPushButton[role="step"][last="true"] {{ border-top-right-radius: 4px; border-bottom-right-radius: 4px; }}
QPushButton[role="step"]:disabled {{
    background: transparent; border-left-color: {blend(colors["line"], colors["input"], DISABLED_STEP_OPACITY)};
}}
QPushButton[role="step"]:hover:enabled, QPushButton[role="step"]:pressed {{ background: {colors["primary_soft"]}; }}
QPushButton[role="log"], QPushButton[role="update"] {{
    min-height: 24px; padding: 2px 9px; border-radius: {button_corner("log")}px; font-size: 12px;
}}
"""


def application_stylesheet(dark: bool) -> str:
    colors = palette_for(dark)
    named = {
        **colors,
        "focus_visible": FOCUS_VISIBLE,
        "tab_gap": str(TAB_GAP),
        "button_corner": str(_BUTTON_CORNER),
        "sidebar_disabled": blend(colors["ink"], colors["sidebar"], DISABLED_SIDEBAR_OPACITY),
        "separator": blend(colors["ink"], colors["sidebar"], 0.15),
        "progress_text": blend(colors["ink"], colors["canvas"], 0.55),
        "trough": blend(colors["ink"], colors["canvas"], 0.15),
        "field_disabled": blend(colors["muted"], colors["input"], DISABLED_OPACITY),
        "field_line_disabled": blend(colors["input_line"], colors["surface"], DISABLED_OPACITY),
        "choice_disabled": blend(colors["ink"], colors["surface"], DISABLED_OPACITY),
        "text_disabled": blend(colors["ink"], colors["surface"], DISABLED_OPACITY),
        "description_disabled": blend(colors["ink"], colors["surface"], 0.55 * DISABLED_OPACITY),
        "cell_line_disabled": blend(colors["line"], colors["surface"], DISABLED_OPACITY),
        "header_disabled": blend(colors["secondary_soft"], colors["surface"], DISABLED_OPACITY),
        "badge_disabled": blend(colors["secondary_soft"], colors["surface"], DISABLED_OPACITY),
        "badge_text_disabled": blend(colors["secondary_ink"], colors["surface"], DISABLED_OPACITY),
        "indicator_disabled": blend(colors["ink"], colors["surface"], 0.15 * DISABLED_OPACITY),
        "accent_disabled": blend(colors["accent"], colors["surface"], DISABLED_OPACITY),
        "section_description": blend(colors["ink"], colors["surface"], 0.55),
        "amount_disabled": blend(colors["muted"], colors["surface"], DISABLED_OPACITY),
        "amount_unavailable": blend(colors["muted"], colors["surface"], UNAVAILABLE_AMOUNT_OPACITY * DISABLED_OPACITY),
        "indicator_unavailable": blend(
            colors["ink"], colors["surface"], 0.15 * UNAVAILABLE_AMOUNT_OPACITY * DISABLED_OPACITY,
        ),
        "indicator": blend(colors["ink"], colors["surface"], 0.15),
    }
    css = _button_rules(dark)
    # Longer names first: one name can start with another.
    base = _BASE_STYLE
    for name in sorted(named, key=len, reverse=True):
        base = base.replace(f"@{name}", named[name])
    return base + css
