"""GTK theme application and its settings section."""

from pathlib import Path

import gi

from gtk_ui.controls import KeyDropDown
from gtk_ui.form_style import FormPage, choice_row, feedback, present_feedback
from presentation.appearance import (
    THEME_CHOICES,
    AppearancePreference,
    ThemeMode,
)

gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GdkPixbuf  # noqa: E402


def load_scaled_texture(path: str | Path, width: int, height: int) -> Gdk.Texture:
    pixels = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), width, height, True)
    if not pixels.get_has_alpha():
        pixels = pixels.add_alpha(False, 0, 0, 0)
    return Gdk.MemoryTexture.new(
        pixels.get_width(), pixels.get_height(), Gdk.MemoryFormat.R8G8B8A8,
        pixels.read_pixel_bytes(), pixels.get_rowstride(),
    )


_SCHEMES = {
    ThemeMode.AUTO: Adw.ColorScheme.DEFAULT,
    ThemeMode.LIGHT: Adw.ColorScheme.FORCE_LIGHT,
    ThemeMode.DARK: Adw.ColorScheme.FORCE_DARK,
}

def apply_theme(display: Gdk.Display, mode: ThemeMode) -> None:
    Adw.StyleManager.get_for_display(display).set_color_scheme(_SCHEMES[mode])


class GtkAppearanceSettings:
    def __init__(self, preference: AppearancePreference, display: Gdk.Display, page: FormPage):
        self._preference = preference
        self._display = display
        section = page.add_section("Оформлення")
        self._selector = KeyDropDown()
        self._selector.replace_choices(THEME_CHOICES, preference.mode)
        choice_row(section, "Тема", self._selector)
        self._error = feedback()
        self._error.set_margin_top(24)
        page.body.append(self._error)
        self._selector.connect("notify::selected", self._theme_changed)

    def _theme_changed(self, selector, _property):
        mode = selector.get_selected_key()
        if mode is None or mode == self._preference.mode:
            return
        try:
            self._preference.save(mode)
        except OSError:
            selector.set_selected_key(self._preference.mode)
            self._error.set_text("Не вдалося зберегти тему. Спробуйте ще раз.")
            present_feedback(self._error)
            return
        apply_theme(self._display, self._preference.mode)
        self._error.set_text("")
