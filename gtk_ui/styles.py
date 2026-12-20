# The GTK 4.14 baseline supports named colors and shade(), but not CSS custom properties.
_LIGHT = {
    "canvas": "#F8F9FB",
    "surface": "#FFFFFF",
    "sidebar": "#F0F2F5",
    "line": "#DDE2E8",
    "ink": "#293543",
    "muted": "#697583",
    "accent": "#52769B",
    "input": "#FFFFFF",
    "input_line": "#C9D1DA",
    "primary": "#52769B",
    "primary_soft": "#E7EDF4",
    "primary_ink": "#345675",
    "primary_hover": "#DCE5EF",
    "secondary_soft": "#EDF0F3",
    "secondary_ink": "#4B5563",
    "success_soft": "#E7F1EB",
    "success_ink": "#38634D",
    "danger_soft": "#F7E9EA",
    "danger_ink": "#943F46",
    "warning_soft": "#F8F0E2",
    "warning_ink": "#89652F",
    "info_soft": "#E7F0F5",
    "info_ink": "#41677D",
}

_DARK = {
    "canvas": "#1C222B",
    "surface": "#252D38",
    "sidebar": "#202731",
    "line": "#3B4653",
    "ink": "#E1E6ED",
    "muted": "#AAB6C4",
    "accent": "#8BAED0",
    "input": "#202731",
    "input_line": "#465363",
    "primary": "#466789",
    "primary_soft": "#283B50",
    "primary_ink": "#B9D2EB",
    "primary_hover": "#344A61",
    "secondary_soft": "#303944",
    "secondary_ink": "#CFD6DF",
    "success_soft": "#253D32",
    "success_ink": "#A7D7BB",
    "danger_soft": "#482D34",
    "danger_ink": "#F0B4B8",
    "warning_soft": "#453A29",
    "warning_ink": "#E9CC96",
    "info_soft": "#283D49",
    "info_ink": "#AFD4E5",
}


def palette_for(dark):
    return _DARK if dark else _LIGHT


_BASE_STYLE = """
window {
    background-color: @app_canvas;
    color: @app_ink;
    font-family: 'Cantarell', 'Ubuntu', sans-serif;
    font-size: 14px;
}

window.app-modal {
    background-color: @app_surface;
}

headerbar {
    padding: 8px;
}

.title {
    font-weight: bold;
    font-size: 16px;
}

.dashboard-container {
    padding: 24px;
}

.dim-label, label.value-label {
    color: @app_muted;
    font-size: 12px;
    opacity: 1;
}

.page-title {
    font-size: 19px;
    font-weight: bold;
    color: @app_ink;
}

.card, .main-content-card {
    background-color: @app_surface;
    border: 1px solid @app_line;
    border-radius: 12px;
    padding: 20px;
}

.form-section > box {
    border-spacing: 0;
}

.form-section > box > .header {
    margin-bottom: 16px;
}

.card-title,
.form-section > box > .header > box > label.heading,
.settings-section-title,
.dashboard-section-title {
    font-size: 18px;
    font-weight: bold;
    color: @app_ink;
}

.selection-total {
    background-color: @app_primary_soft;
    border-color: @app_line;
    color: @app_primary_ink;
}

button.amount-copy-control {
    background: transparent;
    border: none;
    box-shadow: none;
    min-height: 0;
    padding: 2px 4px;
    color: @app_muted;
}

.amount-row button.amount-copy-control:hover,
.amount-row button.amount-copy-control:focus-visible {
    background-color: transparent;
    color: @app_ink;
}

.amount-row button.amount-copy-control.amount-copied {
    color: @app_success_ink;
}

button.amount-copy-control:focus-visible {
    border-radius: 6px;
}

.amount-copy-control.amount-copy-unavailable {
    background-color: transparent;
    color: @app_muted;
    opacity: 1;
}

.amount-row {
    padding: 1px 4px;
    border-radius: 8px;
}

.amount-row-unavailable {
    opacity: 0.45;
}

.status-badge-unpaid, .status-badge-paid, .status-badge-prepaid,
.status-badge-warning, .status-badge-neutral, .filter-count {
    padding: 4px 9px;
    border-radius: 6px;
    font-size: 12px;
    font-weight: 600;
}

.status-badge-unpaid {
    background-color: @app_danger_soft;
    color: @app_danger_ink;
}

.status-badge-paid {
    background-color: @app_success_soft;
    color: @app_success_ink;
}

.status-badge-prepaid, .status-badge-warning {
    background-color: @app_warning_soft;
    color: @app_warning_ink;
}

.status-badge-neutral {
    background-color: @app_secondary_soft;
    color: @app_secondary_ink;
}

.filter-count {
    background-color: @app_primary_soft;
    color: @app_primary_ink;
}

.sidebar {
    background-color: @app_sidebar;
    border-right: 1px solid @app_line;
    padding: 12px;
}

button.sidebar-button {
    padding: 10px 18px;
    color: @app_ink;
    font-weight: 500;
    background: none;
    border: none;
    border-radius: 8px;
    margin: 3px 0;
    box-shadow: none;
}

button.sidebar-button:hover {
    background-color: @app_primary_soft;
}

button.sidebar-button.sidebar-button-active {
    background-color: @app_primary_soft;
    color: @app_primary_ink;
    font-weight: 600;
}

button.sidebar-button.sidebar-button-active:hover {
    background-color: @app_primary_hover;
}

.sidebar-button image {
    color: @app_muted;
}

.sidebar-button-active image {
    color: @app_primary_ink;
}

entry.form-entry, dropdown > button, spinbutton {
    background: @app_input;
    color: @app_ink;
    border: 1px solid @app_input_line;
    border-radius: 6px;
    min-height: 18px;
    padding: 9px 12px;
    box-shadow: none;
    opacity: 1;
}

dropdown > button:hover {
    border-color: @app_accent;
}

entry.form-entry:disabled, dropdown > button:disabled, spinbutton:disabled {
    color: @app_muted;
}

entry.form-entry:focus-within, entry.form-entry:focus-visible,
dropdown > button:focus-visible, spinbutton:focus-within, spinbutton:focus-visible {
    outline: 2px solid @app_accent;
    outline-offset: -2px;
}

entry.form-entry selection, spinbutton text selection {
    background-color: @app_primary_soft;
    color: @app_primary_ink;
}

dropdown.compact-dropdown > button {
    min-height: 24px;
    padding: 4px 8px;
}

.household-shell .workspace-selector > button {
    padding-left: 14px;
    padding-right: 14px;
}

spinbutton {
    padding: 0 0 0 12px;
}

spinbutton > text {
    padding: 9px 0;
    background: transparent;
    color: inherit;
}

spinbutton > button {
    background: transparent;
    border-color: @app_line;
    color: inherit;
}

spinbutton > button:hover {
    background-color: @app_primary_soft;
}

checkbutton check:checked, checkbutton radio:checked {
    background: @app_accent;
    border-color: @app_accent;
    color: @app_canvas;
}

dropdown popover > contents {
    background: @app_surface;
    color: @app_ink;
    border: 1px solid @app_line;
    border-radius: 6px;
}

dropdown popover listview {
    background: @app_surface;
    color: @app_ink;
}

dropdown popover listview row:hover,
dropdown popover listview row:selected {
    background: @app_primary_soft;
    color: @app_primary_ink;
}

dropdown:not(.workspace-selector) popover listview row:selected label {
    font-weight: 600;
}

.workspace-selector popover listview row:not(.activatable):hover {
    background: transparent;
    color: @app_ink;
}

.dashboard-overflow > button,
.catalogue-overflow > button {
    background: @app_card_menu;
    color: @app_primary_ink;
    border: 0;
    border-radius: 8px;
    box-shadow: none;
    min-width: 40px;
    min-height: 20px;
    padding: 9px 0;
    font-size: 20px;
    font-weight: bold;
}

.dashboard-overflow > button:hover,
.dashboard-overflow > button:checked,
.catalogue-overflow > button:hover,
.catalogue-overflow > button:checked {
    background: @app_primary_soft;
}

.dashboard-overflow > button:focus-visible,
.catalogue-overflow > button:focus-visible {
    outline: 2px solid @app_accent;
    outline-offset: -3px;
}

.bold-value {
    font-weight: bold;
}

.details-notebook {
    border: 1px solid @app_line;
    border-radius: 12px;
    background-color: @app_surface;
}

.catalogue-notebook,
.meter-notebook {
    border: none;
    background: @app_canvas;
}

notebook > header {
    border: none;
    border-bottom: 1px solid @app_line;
    background: transparent;
    box-shadow: none;
}

notebook > header > tabs > tab {
    min-height: 0;
    padding: 10px 4px;
    border: 0;
    border-bottom: 2px solid transparent;
    border-radius: 0;
    color: @app_muted;
    background: transparent;
    box-shadow: none;
}

notebook > header > tabs > tab:hover {
    background-color: @app_primary_soft;
}

notebook > header > tabs > tab:checked {
    color: @app_primary_ink;
    border-bottom-color: @app_accent;
}

notebook:focus-visible > header > tabs > tab:checked,
button.sidebar-button:focus-visible,
button.amount-copy-control:focus-visible {
    outline: 2px solid @app_accent;
    outline-offset: -2px;
}

.details-notebook > stack,
.catalogue-notebook > stack,
.meter-notebook > stack {
    border: none;
    background: transparent;
}

.details-tab-content {
    padding: 16px;
}

.details-tab-title {
    font-size: 18px;
    font-weight: bold;
    color: @app_ink;
}

.details-grid {
    background-color: @app_surface;
    border-spacing: 0;
    font-feature-settings: "tnum";
}

.details-grid-header, .details-grid-cell, .details-grid-cell-bold {
    padding: 11px 10px;
    border-bottom: 1px solid @app_line;
}

.details-grid-header {
    font-weight: 600;
    background-color: @app_secondary_soft;
    color: @app_ink;
}

.details-grid-cell-bold {
    font-weight: bold;
}

.reminder-banner, .reminder-banner-info {
    padding: 16px;
    border: 1px solid transparent;
    border-radius: 8px;
}

.banner-title {
    font-weight: bold;
    font-size: 16px;
    margin-bottom: 6px;
}

.log-banner {
    padding: 4px 8px;
    border: 1px solid transparent;
    border-radius: 8px;
    font-size: 12px;
}

.form-error {
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 12px 14px;
}

.alert-warning, .alert-info, .alert-success, .alert-danger {
    border-radius: 8px;
    padding: 14px 16px;
}
"""


def _stylesheet(dark=False):
    css = ''.join(f'@define-color app_{key} {value};\n' for key, value in palette_for(dark).items())
    card_menu = 'primary_soft' if dark else 'secondary_soft'
    css += f'@define-color app_card_menu @app_{card_menu};\n'
    css += _BASE_STYLE
    alerts = {
        'warning': '.alert-warning, .reminder-banner, .log-banner',
        'info': '.alert-info, .reminder-banner-info',
        'success': '.alert-success',
        'danger': '.alert-danger, .form-error',
    }
    for role, selectors in alerts.items():
        css += f"""
        {selectors} {{
            color: @app_{role}_ink;
            background-color: @app_{role}_soft;
        }}
        """

    roles = ('primary', 'primary-soft', 'secondary', 'success', 'warning', 'danger')
    buttons = ', '.join(f'button.btn-{role}' for role in roles)
    css += f"""{buttons} {{
        background-image: none;
        box-shadow: none;
        border: 0;
        border-radius: 8px;
        min-height: 20px;
        padding: 9px 14px;
        font-weight: 600;
        opacity: 1;
    }}
    """
    for role in (*roles, 'log'):
        selector = f'button.btn-{role}'
        color_role = 'primary' if role == 'primary-soft' else role
        if role == 'log':
            selector = '.log-banner button.btn-secondary'
            color_role = 'warning'
        background = '@app_primary' if role == 'primary' else f'@app_{color_role}_soft'
        foreground = '#FFFFFF' if role == 'primary' else f'@app_{color_role}_ink'
        if role == 'log':
            background = f'mix({background}, @app_surface, 0.5)'
        focus = '#FFFFFF' if role == 'primary' else '@app_accent'
        css += f"""
        {selector}, {selector}:backdrop {{
            background-color: {background};
            color: {foreground};
        }}
        {selector}:hover {{ background-color: shade({background}, 0.95); }}
        {selector}:active {{ background-color: shade({background}, 0.88); }}
        {selector}:focus-visible {{ outline: 2px solid {focus}; outline-offset: -3px; }}
        {selector}:disabled {{ opacity: 0.45; }}
        """
    css += """
    .log-banner button.btn-secondary {
        min-height: 24px;
        padding: 2px 9px;
        border-radius: 7px;
        font-size: 12px;
    }
    """
    return css


_INSTALLED = {}


def install_application_styles(display):
    """Install one application-owned palette provider per display."""
    import gi
    gi.require_version('Adw', '1')
    from gi.repository import Adw, Gtk

    if display in _INSTALLED:
        return _INSTALLED[display]
    manager = Adw.StyleManager.get_for_display(display)
    provider = Gtk.CssProvider()

    def reload(*_args):
        provider.load_from_string(_stylesheet(manager.get_dark()))

    reload()
    manager.connect('notify::dark', reload)
    Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    _INSTALLED[display] = provider
    return provider
