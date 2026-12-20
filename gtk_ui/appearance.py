"""GTK appearance preference and its settings page."""

import os
from contextlib import suppress
from enum import StrEnum
from pathlib import Path
from tempfile import NamedTemporaryFile

import gi

from gtk_ui.controls import KeyDropDown
from gtk_ui.form_style import FormPage, choice_row, feedback, present_feedback
from paths import user_config_dir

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


class ThemeMode(StrEnum):
    AUTO = "auto"
    LIGHT = "light"
    DARK = "dark"


_SCHEMES = {
    ThemeMode.AUTO: Adw.ColorScheme.DEFAULT,
    ThemeMode.LIGHT: Adw.ColorScheme.FORCE_LIGHT,
    ThemeMode.DARK: Adw.ColorScheme.FORCE_DARK,
}

_CHOICES = (
    (ThemeMode.AUTO, "Авто (як у системі)"),
    (ThemeMode.LIGHT, "Світла"),
    (ThemeMode.DARK, "Темна"),
)


class AppearancePreference:
    def __init__(self):
        self._path = user_config_dir() / "gtk-theme"
        try:
            self.mode = ThemeMode(self._path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            self.mode = ThemeMode.AUTO

    def apply(self, display: Gdk.Display) -> None:
        Adw.StyleManager.get_for_display(display).set_color_scheme(_SCHEMES[self.mode])

    def save(self, mode: ThemeMode) -> None:
        """Publish the requested mode atomically before changing this instance."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        pending = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self._path.parent,
                prefix=f".{self._path.name}-", delete=False,
            ) as stream:
                pending = Path(stream.name)
                stream.write(f"{mode.value}\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(pending, self._path)
        except OSError:
            if pending is not None:
                with suppress(OSError):
                    pending.unlink()
            raise
        self.mode = mode


class GtkAppearanceSettings:
    def __init__(self, preference: AppearancePreference, display: Gdk.Display):
        self._preference = preference
        self._display = display
        page = FormPage("Налаштування")
        section = page.add_section("Оформлення")
        self._selector = KeyDropDown()
        self._selector.replace_choices(_CHOICES, preference.mode)
        choice_row(section, "Тема", self._selector)
        self._error = feedback()
        self._error.set_margin_top(24)
        page.body.append(self._error)
        self._selector.connect("notify::selected", self._theme_changed)
        self.widget = page.widget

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
        self._preference.apply(self._display)
        self._error.set_text("")
