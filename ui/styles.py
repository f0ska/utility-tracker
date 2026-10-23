HISTORY_TONE_COLORS = {
    "paid": "#15803d",
    "prepaid": "#3b82f6",
    "unpaid": "#ef4444",
    "warning": "#b45309",
    "neutral": "#64748b",
}


# CSS for modern premium UI styling (inspired by LocalSend's clean layout and Cinnamon GTK theme compatibility)
_BASE_STYLE = """
window {
    font-family: 'Cantarell', 'Ubuntu', sans-serif;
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

.reminder-banner {
    background-color: rgba(239, 68, 68, 0.06); /* Soft, light pastel red */
    border: 1px solid rgba(239, 68, 68, 0.25);  /* Clean crimson border */
    color: @app_error;                             /* High-contrast dark red text */
    padding: 16px;
    border-radius: 16px;

}

.reminder-banner-info {
    background-color: rgba(245, 158, 11, 0.06); /* Soft, light pastel amber */
    border: 1px solid rgba(245, 158, 11, 0.25);  /* Clean orange/amber border */
    color: @app_warning;                             /* High-contrast dark orange text */
    padding: 16px;
    border-radius: 16px;

}

.banner-title {
    font-weight: bold;
    font-size: 16px;
    margin-bottom: 6px;
}

.reminder-banner .banner-title {
    color: @app_error; /* Darker red for bold title */
}

.reminder-banner-info .banner-title {
    color: @app_warning; /* Darker orange for bold title */
}

.log-banner {
    background-color: rgba(245, 158, 11, 0.08);
    border: 1px solid rgba(245, 158, 11, 0.28);
    color: @app_warning;
    padding: 4px 8px;
    border-radius: 8px;
}

.log-banner label {
    color: @app_warning;
    font-size: 12px;
}

.log-banner button.btn-secondary {
    background-color: rgba(146, 64, 14, 0.06);
    color: @app_warning;
    font-size: 12px;
    font-weight: 500;
    min-height: 24px;
    padding: 2px 9px;
    border-radius: 7px;
    border: 1px solid rgba(146, 64, 14, 0.16);
}

.log-banner button.btn-secondary:hover {
    background-color: rgba(146, 64, 14, 0.12);
}


/* One visible page/content heading role across all GTK adapters. */
.page-title {
    font-size: 18px;
    font-weight: bold;
    color: @app_accent;
}

.card, .main-content-card {
    background-color: @theme_base_color;
    border: 1px solid rgba(128, 128, 128, 0.15);
    border-radius: 20px; /* Highly rounded corners like LocalSend */
    padding: 24px;
    box-shadow: 0 4px 12px rgba(0, 0, 0, 0.03);
}


.form-section > box {
    border-spacing: 0;
}

.form-section > box > .header {
    margin-bottom: 16px;
}

.card-title,
.form-section > box > .header > box > label.heading {
    font-size: 16px;
    font-weight: bold;
    color: @app_accent; /* Dynamic system accent color */
}

.card-header {

}


.settings-section-title {
    font-weight: bold;
    color: @app_accent;
}

.modal-card-title {
    font-size: 18px;
    font-weight: 800;
    color: @app_accent;
    margin-bottom: 15px;
    border-bottom: 2px solid alpha(@app_accent, 0.15);
    padding-bottom: 6px;
}


.sub-card-title {
    font-size: 14px;
    font-weight: bold;
    color: @theme_fg_color;
}

.dashboard-section-title {
    font-size: 18px;
    font-weight: bold;
    color: @app_accent;
}

.selection-total {
    background-color: alpha(@app_accent, 0.12);
    border-color: alpha(@app_accent, 0.30);
    color: @app_accent;
}

button.amount-copy-control {
    background: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
    min-height: 0;
    padding: 2px 4px;
    color: @theme_fg_color;
}

button.amount-copy-control .bold-value,
button.amount-copy-control .amount-copy-icon {
    color: alpha(@theme_fg_color, 0.80);
    opacity: 1;
}

.amount-row button.amount-copy-control:hover .bold-value,
.amount-row button.amount-copy-control:focus-visible .bold-value,
.amount-row button.amount-copy-control:hover .amount-copy-icon,
.amount-row button.amount-copy-control:focus-visible .amount-copy-icon {
    color: @theme_fg_color;
    opacity: 1;
}

.amount-row button.amount-copy-control.amount-copied .bold-value,
.amount-row button.amount-copy-control.amount-copied .amount-copy-icon,
.amount-row button.amount-copy-control.amount-copied:hover .bold-value,
.amount-row button.amount-copy-control.amount-copied:hover .amount-copy-icon,
.amount-row button.amount-copy-control.amount-copied:focus-visible .bold-value,
.amount-row button.amount-copy-control.amount-copied:focus-visible .amount-copy-icon {
    color: @app_success;
    opacity: 1;
}

button.amount-copy-control:hover,
button.amount-copy-control:focus-visible {
    background-color: transparent;
    color: @theme_fg_color;
    border-radius: 6px;
}

button.amount-copy-control:focus-visible {
    outline: 1px solid alpha(@theme_fg_color, 0.5);
    outline-offset: 1px;
}

.amount-copy-control.amount-copy-unavailable,
.amount-copy-control.amount-copy-unavailable:hover,
.amount-copy-control.amount-copy-unavailable:focus-visible {
    background-color: transparent;
    color: @theme_fg_color;
    opacity: 1;
}

.amount-row {
    padding: 1px 4px;
    border-radius: 8px;
}

.amount-selection-control:not(:disabled) {
    opacity: 0.82;
}

.amount-selection-control:not(:disabled):hover,
.amount-selection-control:not(:disabled):focus-visible {
    opacity: 1;
}

.amount-copy-unavailable .bold-value {
    opacity: 0.92;
}

.amount-row-unavailable {
    opacity: 0.45;
}

.amount-row-unavailable:hover {
    background-color: transparent;
}

.status-badge-unpaid {
    background-color: rgba(239, 68, 68, 0.12);
    color: @app_error;
    padding: 5px 14px;
    border-radius: 20px;
    font-size: 11px;
    font-weight: bold;
}

.status-badge-paid {
    background-color: rgba(16, 185, 129, 0.12);
    color: @app_success;
    padding: 5px 14px;
    border-radius: 20px;
    font-size: 11px;
    font-weight: bold;
}

.status-badge-prepaid {
    background-color: alpha(@app_accent, 0.12);
    color: @app_accent;
    padding: 5px 14px;
    border-radius: 20px;
    font-size: 11px;
    font-weight: bold;
}

.status-badge-warning {
    background-color: rgba(245, 158, 11, 0.14);
    color: @app_warning;
    padding: 5px 14px;
    border-radius: 20px;
    font-size: 11px;
    font-weight: bold;
}

.status-badge-neutral {
    background-color: rgba(100, 116, 139, 0.12);
    color: @app_neutral;
    padding: 5px 14px;
    border-radius: 20px;
    font-size: 11px;
    font-weight: bold;
}


.sidebar {
    background-color: @theme_bg_color;
    border-right: 1px solid rgba(128, 128, 128, 0.15);
    padding: 12px;
}

.sidebar-button {
    padding: 10px 18px;
    color: @theme_fg_color;
    font-weight: 500;
    background: none;
    border: none;
    border-radius: 24px; /* LocalSend pill style */
    margin: 3px 0;
    opacity: 0.8;
}

.household-shell .workspace-selector > button {
    border-radius: 20px;
    padding-left: 14px;
    padding-right: 14px;
}

.sidebar-button:hover {
    background-color: rgba(128, 128, 128, 0.1);
    opacity: 1.0;
}

.sidebar-button-active {
    background-color: alpha(@app_accent, 0.15); /* Dynamic system accent color with transparency */
    color: @app_accent;
    font-weight: bold;
    opacity: 1.0;
}

.value-label {
    font-size: 15px;
    opacity: 0.8;
}

.compact-dropdown popover listview row:selected {
    background-color: alpha(@app_accent, 0.16);
    color: @app_accent;
}

.compact-dropdown popover listview row:selected label {
    color: @app_accent;
    font-weight: bold;
}

.bold-value {
    font-weight: bold;
}

/* Excel-like details tables styles */
.details-header-box {

}

.details-notebook {
    border: 1px solid alpha(@theme_fg_color, 0.15);
    border-radius: 12px;
    background-color: @theme_base_color;
}

.details-notebook > header {
    border: none;
    border-bottom: 1px solid alpha(@theme_fg_color, 0.15);
    border-radius: 12px 12px 0 0;
    background: transparent;
}

.details-notebook > stack {
    border: none;
    background: transparent;
}

.details-tab-content {
    padding: 16px;
}

.details-tab-title {
    font-size: 15px;
    font-weight: bold;
    color: @theme_fg_color;
    margin: 0;
}

.details-grid {
    background-color: @theme_base_color;
    border: none;
    border-radius: 0;
    padding: 0;
}

.details-grid-header {
    font-weight: bold;
    background-color: alpha(@app_accent, 0.08);
    color: @app_accent;
    padding: 10px 14px;
    border-radius: 0;
}

.details-grid-cell, .details-grid-cell-bold {
    padding: 10px 14px;
    border-bottom: 1px solid rgba(128, 128, 128, 0.08);
}

.details-grid-cell-bold {
    font-weight: bold;
}

.details-formula {
    font-family: 'Courier New', monospace;
    font-weight: bold;
    color: alpha(@theme_fg_color, 0.85);
    background-color: rgba(128, 128, 128, 0.06);
    padding: 4px 8px;
    border-radius: 6px;
}

/* Scoped feedback for new feature forms. */
.form-error {
    color: @app_error;
    background-color: alpha(@app_error, 0.12);
    border: 1px solid alpha(@app_error, 0.35);
    border-radius: 10px;
    padding: 12px 14px;
}

"""


def _stylesheet(dark=False):
    colors = {
        'primary': '#2563eb', 'on_primary': '#ffffff',
        'accent': '#60a5fa' if dark else '#2563eb',
        'error': '#fca5a5' if dark else '#b91c1c',
        'warning': '#fde047' if dark else '#854d0e',
        'warning_surface': '#facc15',
        'success': '#86efac' if dark else '#15803d',
        'neutral': '#e2e8f0' if dark else '#334155',
    }
    css = ''.join(f'@define-color app_{key} {value};\n' for key, value in colors.items()) + _BASE_STYLE
    roles = {'primary': 'primary', 'success': 'success',
             'warning': 'warning', 'danger': 'error'}
    selectors = ', '.join(f'button.btn-{role}' for role in (*roles, 'secondary'))
    css += selectors + """ {
        background-image: none; box-shadow: none; border-radius: 20px;
        min-height: 20px; padding: 8px 16px; border: 1px solid transparent;
        font-weight: 600; opacity: 1;
    }
    """
    for role, token in roles.items():
        selector = f'button.btn-{role}'
        surface_token = 'warning_surface' if role == 'warning' else token
        alpha = 0.10
        background = '@app_primary' if role == 'primary' else f'alpha(@app_{surface_token}, {alpha:.2f})'
        foreground = '@app_on_primary' if role == 'primary' else f'@app_{token}'
        border = ('transparent' if role == 'primary' else
                  'alpha(@app_warning, 0.55)' if role == 'warning' else
                  f'alpha(@app_{surface_token}, 0.28)')
        css += f'{selector}, {selector}:backdrop {{background-color: {background}; color: {foreground}; border-color: {border};}}\n'
        if role == 'warning':
            css += f'{selector}:hover, {selector}:focus-visible {{background-color: alpha(@app_{surface_token}, 0.24);}}\n'
            css += f'{selector}:active {{background-color: alpha(@app_{surface_token}, 0.34);}}\n'
            css += f'{selector}:disabled {{opacity: 0.45;}}\n'
            continue
        css += f'{selector}:hover {{background-color: shade({background}, 0.94);}}\n'
        css += f'{selector}:active {{background-color: shade({background}, 0.85);}}\n'
        css += f'{selector}:focus-visible {{background-color: shade({background}, 0.94);}}\n'
        css += f'{selector}:disabled {{opacity: 0.45;}}\n'
    neutral = {
        'surface': '#454545' if dark else '#e5e5e5',
        'text': '#f5f5f5' if dark else '#2e2e2e',
        'border': '#666666' if dark else '#b8b8b8',
        'hover': '#4c4c4c' if dark else '#dcdcdc',
        'active': '#525252' if dark else '#cacaca',
        'disabled': '#b3b3b3' if dark else '#626262',
    }
    neutral_selectors = ('button.btn-secondary', 'dropdown:not(.compact-dropdown)>button',
                         '.household-shell .workspace-selector>button', 'entry.form-entry')
    for selector in neutral_selectors:
        css += f"""{selector}, {selector}:backdrop {{
            background-color: {neutral['surface']}; color: {neutral['text']};
            border: 1px solid {neutral['border']}; background-image: none;
            box-shadow: none; filter: none; opacity: 1; min-height: 20px;
            padding-top: 8px; padding-bottom: 8px;
        }}
        {selector}:hover {{background-color: {neutral['hover']};}}
        {selector}:active {{background-color: {neutral['active']};}}
        {selector}:disabled {{background-color: {neutral['surface']};
            color: {neutral['disabled']}; border-color: {neutral['border']}; opacity: 1;}}

        """
    for selector, token in (('.reminder-banner', 'error'), ('.reminder-banner-info', 'warning'),
                            ('.log-banner', 'warning'), ('.status-badge-unpaid', 'error'),
                            ('.status-badge-paid', 'success'), ('.status-badge-warning', 'warning')):
        css += f'{selector} {{color: @app_{token}; background-color: alpha(@app_{token}, 0.10); border-color: alpha(@app_{token}, 0.28);}}\n'
        css += f'{selector} label {{color: @app_{token};}}\n'
    css += '.log-banner button.btn-secondary {min-height:24px; padding:2px 9px; border-radius:7px; font-size:12px;}\n'
    css += f"""
    entry.form-entry:focus-visible, entry.form-entry:focus-within {{
        outline: 2px solid @app_accent; outline-offset: 2px;
    }}
    button.btn-secondary:focus-visible,
    dropdown:not(.compact-dropdown)>button:focus-visible,
    .household-shell .workspace-selector>button:focus-visible {{
        background-color: {neutral['hover']};
    }}
    button.amount-copy-control:focus-visible, button.sidebar-button:focus-visible {{
        background-color: alpha(@theme_fg_color, 0.10);
    }}
    .log-banner button.btn-secondary:focus-visible {{
        background-color: alpha(@app_warning, 0.18);
    }}
    button, button:focus, button:focus-visible, button:backdrop:focus-visible,
    button.amount-copy-control:focus-visible, button.btn-primary:focus-visible,
    button.btn-secondary:focus-visible, button.btn-danger:focus-visible,
    button.btn-success:focus-visible, button.btn-warning:focus-visible,
    .household-shell .workspace-selector>button:focus-visible,
    dropdown:not(.compact-dropdown)>button:focus-visible {{
        outline-style: none; outline-width: 0; outline-offset: 0;
        box-shadow: none;
    }}
    """
    return css


CSS_STYLE = _stylesheet()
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
