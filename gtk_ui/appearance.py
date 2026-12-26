"""GTK theme application."""

from pathlib import Path

import gi

from presentation.appearance import ThemeMode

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
