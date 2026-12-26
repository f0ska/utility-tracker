"""Closed inventory of bundled glyphs (toolkit independent)."""
SIDEBAR_ICON_SIZE = 18
SIDEBAR_ICONS = {
    "dashboard": "assets/icons/lucide/layout-dashboard-symbolic.svg",
    "history": "assets/icons/lucide/history-symbolic.svg",
    "tariffs": "assets/icons/lucide/badge-percent-symbolic.svg",
    "meters": "assets/icons/lucide/gauge-symbolic.svg",
    "services": "assets/icons/lucide/layers-3-symbolic.svg",
}

# Glyphs GTK takes from its own icon theme and Qt loads from these files.
GUIDE_ICON = "assets/icons/adwaita/dialog-question-symbolic.svg"
SETTINGS_ICON = "assets/icons/adwaita/preferences-system-symbolic.svg"
ADD_ICON = "assets/icons/adwaita/list-add-symbolic.svg"
WARNING_ICON = "assets/icons/adwaita/dialog-warning-symbolic.svg"
ARROW_ICON = "assets/icons/adwaita/pan-down-symbolic.svg"
CHECK_ICON = "assets/icons/adwaita/object-select-symbolic.svg"
COPY_ICON = "assets/icons/adwaita/edit-copy-symbolic.svg"
DECREASE_ICON = "assets/icons/adwaita/value-decrease-symbolic.svg"
INCREASE_ICON = "assets/icons/adwaita/value-increase-symbolic.svg"
CONTROL_ICONS = (
    GUIDE_ICON, SETTINGS_ICON, ADD_ICON, WARNING_ICON, ARROW_ICON, CHECK_ICON, COPY_ICON, DECREASE_ICON,
    INCREASE_ICON,
)
