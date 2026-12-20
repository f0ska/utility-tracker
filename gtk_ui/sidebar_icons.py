"""File-backed symbolic GTK navigation images."""
from pathlib import Path

from gi.repository import Gio, Gtk

from paths import project_path
from presentation.sidebar_icons import SIDEBAR_ICON_SIZE, SIDEBAR_ICONS


def sidebar_image(route):
    native_icons = {"settings": "preferences-system-symbolic", "getting-started": "dialog-question-symbolic"}
    icon = native_icons.get(route)
    image = Gtk.Image.new_from_icon_name(icon) if icon else Gtk.Image()
    image.set_pixel_size(SIDEBAR_ICON_SIZE)
    image.set_valign(Gtk.Align.CENTER)

    if icon:
        return image

    filename = Path(SIDEBAR_ICONS[route]).name
    icon_file = Gio.File.new_for_path(project_path("assets", "icons", "gtk", filename))

    def rebuild(*_args):
        paintable = Gtk.IconPaintable.new_for_file(
            icon_file, SIDEBAR_ICON_SIZE, image.get_scale_factor(),
        )
        image.set_from_paintable(paintable)

    rebuild()
    image.connect("notify::scale-factor", rebuild)
    return image
