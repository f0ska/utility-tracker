"""File-backed symbolic GTK navigation images."""
from gi.repository import Gio, Gtk

from paths import project_path
from presentation.sidebar_icons import SIDEBAR_ICON_SIZE, SIDEBAR_ICONS


def sidebar_image(route):
    image = Gtk.Image()
    image.set_pixel_size(SIDEBAR_ICON_SIZE)
    image.set_valign(Gtk.Align.CENTER)

    def rebuild(*_args):
        paintable = Gtk.IconPaintable.new_for_file(
            Gio.File.new_for_path(project_path(SIDEBAR_ICONS[route])),
            SIDEBAR_ICON_SIZE, image.get_scale_factor(),
        )
        image.set_from_paintable(paintable)

    rebuild()
    image.connect("notify::scale-factor", rebuild)
    return image
