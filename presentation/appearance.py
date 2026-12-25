"""Theme choice shared by both desktops; each applies it with its own toolkit."""
from collections.abc import Callable
from enum import StrEnum


class ThemeMode(StrEnum):
    AUTO = "auto"
    LIGHT = "light"
    DARK = "dark"


THEME_CHOICES = (
    (ThemeMode.AUTO, "Авто (як у системі)"),
    (ThemeMode.LIGHT, "Світла"),
    (ThemeMode.DARK, "Темна"),
)


class AppearancePreference:
    def __init__(self, theme: str, save_theme: Callable[[str], None]):
        self.mode = ThemeMode(theme)
        self._save_theme = save_theme

    def save(self, mode: ThemeMode) -> None:
        """Publish the requested mode atomically before changing this instance."""
        self._save_theme(mode.value)
        self.mode = mode
