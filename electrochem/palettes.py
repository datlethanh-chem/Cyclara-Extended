"""Portable appearance-only palettes. Legacy keys retain their original rendering."""
from dataclasses import dataclass
from functools import lru_cache
import re

BASE_CELL_COLORS = ("#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#F0E442", "#000000")


@dataclass(frozen=True)
class Palette:
    name: str
    category: str
    colors: tuple[str, ...] = ()
    cmap: str = ""
    note: str = ""


CATEGORICAL, SEQUENTIAL, DIVERGING, CUSTOM = "Categorical", "Sequential", "Diverging", "Custom"
COLOR_VISION = "Designed for common color-vision deficiencies. Use symbols or line styles as well."

# Tol's published definitions: https://sronpersonalpages.nl/~pault/#fig:bright
PRESETS = {
    "blues": Palette("Violet to teal", SEQUENTIAL),
    "viridis": Palette("Viridis (legacy)", SEQUENTIAL, note="Legacy cropped Viridis for existing figures."),
    "cividis": Palette("Cividis (legacy)", SEQUENTIAL),
    "blue": Palette("Blue gradient (legacy)", SEQUENTIAL),
    "warm": Palette("Warm gradient (legacy)", SEQUENTIAL),
    "okabe": Palette("Okabe–Ito (legacy)", CATEGORICAL),
    "gray": Palette("Grayscale (legacy)", SEQUENTIAL),
    "okabe-ito": Palette("Okabe–Ito", CATEGORICAL, BASE_CELL_COLORS, note=COLOR_VISION),
    "tableau10": Palette("Tableau 10", CATEGORICAL, cmap="tab10"),
    "tableau20": Palette("Tableau 20", CATEGORICAL, cmap="tab20"),
    "tol-bright": Palette("Paul Tol Bright", CATEGORICAL,
                          ("#4477AA", "#EE6677", "#228833", "#CCBB44", "#66CCEE", "#AA3377", "#BBBBBB"), note=COLOR_VISION),
    "tol-muted": Palette("Paul Tol Muted", CATEGORICAL,
                         ("#CC6677", "#332288", "#DDCC77", "#117733", "#88CCEE", "#882255", "#44AA99", "#999933", "#AA4499"),
                         note=COLOR_VISION),
    "tol-vibrant": Palette("Paul Tol Vibrant", CATEGORICAL,
                           ("#EE7733", "#0077BB", "#33BBEE", "#EE3377", "#CC3311", "#009988", "#BBBBBB"), note=COLOR_VISION),
    "tol-high-contrast": Palette("Paul Tol High Contrast", CATEGORICAL, ("#004488", "#DDAA33", "#BB5566"),
                                 note=COLOR_VISION + " Also designed to distinguish these three colors in grayscale."),
    **{f"brewer:{name}": Palette(f"ColorBrewer {name}", CATEGORICAL, cmap=name)
       for name in ("Dark2", "Set1", "Set2", "Set3", "Paired")},
    "classic": Palette("Classic scientific", CATEGORICAL,
                       ("#000000", "#C00000", "#0057AE", "#087830", "#7D3292", "#A05200", "#137D89")),
    "high-contrast": Palette("High contrast", CATEGORICAL,
                              ("#152844", "#A22B27", "#065C4F", "#692F79", "#865400", "#005A9C", "#99145E", "#3E6631")),
    "grayscale": Palette("Grayscale", CATEGORICAL, ("#101010", "#555555", "#909090"),
                         note="Use symbols or line styles to distinguish similar shades."),
    **{f"mpl:{name}": Palette(name.capitalize(), SEQUENTIAL, cmap=name,
                              note="Designed for color-vision accessibility." if name == "cividis" else "")
       for name in ("viridis", "plasma", "inferno", "magma", "cividis", "turbo")},
    **{f"mpl:{name}": Palette(name, SEQUENTIAL, cmap=name + "_r")
       for name in ("Blues", "Greens", "Reds", "Purples", "Oranges", "YlGnBu", "PuBuGn", "BuPu", "YlOrRd")},
    "custom-blue": Palette("Blue gradient", SEQUENTIAL, ("#142650", "#235995", "#4D9ED0", "#BCDFF5")),
    "custom-teal": Palette("Teal gradient", SEQUENTIAL, ("#063331", "#0A706C", "#35A492", "#BBE9D4")),
    "custom-purple": Palette("Purple gradient", SEQUENTIAL, ("#2C174D", "#67498E", "#A47DC2", "#E1C7F2")),
    "custom-warm": Palette("Warm gradient", SEQUENTIAL, ("#5E1729", "#A53627", "#D87531", "#F6CB83")),
    **{f"mpl:{name}": Palette(name, DIVERGING, cmap=name)
       for name in ("RdBu", "coolwarm", "Spectral", "PRGn", "BrBG", "RdYlBu", "PiYG")},
}


def custom_colors(key):
    if not isinstance(key, str) or not key.startswith("custom:"):
        return ()
    colors = key.split("|", 1)[0].removeprefix("custom:").split(",")
    if 1 <= len(colors) <= 64 and all(re.fullmatch(r"#[0-9a-fA-F]{6}", color) for color in colors):
        return tuple(colors)
    return ()


def valid_palette(key):
    if not isinstance(key, str):
        return False
    base, *flags = key.split("|")
    return (base in PRESETS or bool(custom_colors(base))) and len(set(flags)) == len(flags) and set(flags) <= {"reverse", "contrast"}


def category(key):
    base = key.split("|", 1)[0]
    return PRESETS[base].category if base in PRESETS else CUSTOM


@lru_cache(maxsize=128)
def categorical_size(key):
    from matplotlib import colormaps

    base = key.split("|", 1)[0]
    if colors := custom_colors(base):
        return len(colors)
    preset = PRESETS.get(base)
    if preset and preset.category == CATEGORICAL:
        return len(preset.colors) or (colormaps[preset.cmap].N if preset.cmap else None)
    return None


def _on_white(color):
    """Darken colors that fall below 3:1 contrast against white, keeping their hue."""
    from matplotlib.colors import to_hex, to_rgb

    rgb = to_rgb(color)
    while True:
        rounded = to_hex(rgb)
        linear = [(c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4) for c in to_rgb(rounded)]
        if sum(c * weight for c, weight in zip(linear, (.2126, .7152, .0722))) <= .30:
            return rounded
        rgb = tuple(c * .96 for c in rgb)


@lru_cache(maxsize=32)
def palette_map(key):
    """Continuous colormap for the Evolution views, or None for the legacy default."""
    from matplotlib import colormaps
    from matplotlib.colors import LinearSegmentedColormap, ListedColormap

    base, *flags = key.split("|")
    preset = PRESETS.get(base)
    custom = custom_colors(base)
    if custom:
        cmap = LinearSegmentedColormap.from_list("cyclara-custom", custom if len(custom) > 1 else custom * 2)
    elif preset and preset.category != CATEGORICAL:
        legacy = {"blues": "PuBuGn_r", "viridis": "viridis", "cividis": "cividis",
                  "blue": "Blues_r", "warm": "afmhot", "gray": "Greys_r"}
        cmap = (LinearSegmentedColormap.from_list(base, preset.colors) if preset.colors
                else colormaps[preset.cmap or legacy[base]])
    else:
        return None
    if "contrast" in flags:
        cmap = ListedColormap([_on_white(cmap(i)) for i in range(cmap.N)])
    return cmap.reversed() if "reverse" in flags else cmap


def colors_for(n, key, legacy):
    """Sample ordered maps, and cycle through qualitatively distinct swatches."""
    from matplotlib import colormaps
    from matplotlib.colors import to_hex
    import numpy as np

    if n <= 0:
        return []
    base, *flags = key.split("|")
    if colors := custom_colors(base):
        pass
    elif (preset := PRESETS.get(base)) is None or not (preset.cmap or preset.colors):
        if not flags:
            return legacy(n, base)
        # Reverse the assigned sequence, keeping the historical preset's sampling.
        colors = legacy(n, base)
    elif preset.category == CATEGORICAL:
        colors = preset.colors or colormaps[preset.cmap].colors
    else:
        cmap = palette_map(base + ("|contrast" if "contrast" in flags else ""))
        samples = [to_hex(cmap(x)) for x in (np.linspace(0., 1., n) if n > 1 else [.5])]
        return samples[::-1] if "reverse" in flags else samples
    if "reverse" in flags:
        colors = colors[::-1]
    if "contrast" in flags:
        colors = [_on_white(color) for color in colors]
    return [colors[i % len(colors)] for i in range(n)]


def repeat_style(key, index):
    """A color wrap adds a second visual cue for categorical palettes."""
    size = categorical_size(key)
    wrap = index // size if size else 0
    if wrap:
        symbols = ("square", "triangle", "diamond", "cross", "plus", "inverted triangle", "star")
        return symbols[(wrap - 1) % len(symbols)], ("--", ":", "-.")[(wrap - 1) % 3]
    return None, None
