"""Identify live GTK windows for X11 conformance observations."""

import re
import subprocess
from uuid import uuid4


def window_xid(window) -> int:
    """Resolve the exact client window using a temporary unique X11 title."""
    surface = window.get_surface()
    if surface is None:
        raise RuntimeError("X11 observation requires a realized GTK window")
    display = surface.get_display()
    title = window.get_title()
    marker = f"gtk-conformance-{uuid4().hex}"
    try:
        window.set_title(marker)
        display.sync()
        tree = subprocess.check_output(["xwininfo", "-root", "-tree"], text=True)
        matches = re.findall(rf'^\s*(0x[0-9a-fA-F]+) "{marker}":', tree, re.MULTILINE)
        if len(matches) != 1:
            raise RuntimeError(f"Expected one X11 client window, found {len(matches)}")
        return int(matches[0], 16)
    finally:
        window.set_title(title)
        display.sync()
