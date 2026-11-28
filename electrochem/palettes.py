"""Reusable colour palettes with portable custom colour lists."""
import re

PRESETS = {
    "blues": "Violet to teal", "viridis": "Viridis", "cividis": "Cividis",
    "blue": "Blue gradient", "warm": "Warm gradient", "okabe": "Okabe–Ito", "gray": "Grayscale",
}


def custom_colors(key):
    if not isinstance(key, str) or not key.startswith("custom:"):
        return ()
    colors = key.removeprefix("custom:").split(",")
    if 1 <= len(colors) <= 64 and all(re.fullmatch(r"#[0-9a-fA-F]{6}", color) for color in colors):
        return tuple(colors)
    return ()
