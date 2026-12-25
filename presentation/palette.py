"""The light and dark application palettes both desktops derive their styles from."""

LIGHT = {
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

DARK = {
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


def palette_for(dark: bool) -> dict[str, str]:
    return DARK if dark else LIGHT
