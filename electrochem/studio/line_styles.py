"""Portable dash definitions in units of the line width."""

# name, alternating dash/gap lengths, closest Origin standard style
LINES = {
    "-": ("Solid", (), 0),
    "short-dash": ("Short dash", (2.5, 1.7), 5),
    "--": ("Dash", (4, 2), 1),
    "long-dash": ("Long dash", (9, 3), 1),
    "short-dot": ("Short dot", (.55, 1.35), 6),
    ":": ("Dot", (1, 2), 2),
    "sparse-dot": ("Sparse dot", (1, 5), 2),
    "short-dash-dot": ("Short dash-dot", (2.5, 1.5, .8, 1.5), 7),
    "-.": ("Dash-dot", (4, 2, 1, 2), 3),
    "long-dash-dot": ("Long dash-dot", (8, 2.5, 1, 2.5), 3),
    "short-dash-dot-dot": ("Short dash-dot-dot", (2.5, 1.6, .75, 1.6, .75, 1.6), 4),
    "dash-dot-dot": ("Dash-dot-dot", (5, 2, 1, 2, 1, 2), 4),
    "long-dash-dot-dot": ("Long dash-dot-dot", (9, 2.6, 1, 2.6, 1, 2.6), 4),
    "double-dash": ("Double dash", (4, 1.4, 4, 4), 1),
    "long-short": ("Long–short dash", (8, 2, 2.5, 3.5), 3),
    "long-short-short": ("Long–short–short dash", (8, 2, 2.5, 2, 2.5, 3.5), 4),
    "none": ("No line", (), None),
}
LINE_LABELS = {key: entry[0] for key, entry in LINES.items()}


def custom_dash(text):
    """Encode an even sequence of positive dash and gap lengths in a project key."""
    import re
    from math import isfinite

    parts = re.split(r"[,\s]+", text.strip())
    try:
        values = tuple(round(float(v), 4) for v in parts)
    except ValueError:
        values = ()
    if not 2 <= len(values) <= 16 or len(values) % 2 or not all(isfinite(v) and .1 <= v <= 100 for v in values):
        raise ValueError("Enter 2 to 16 alternating dash and gap lengths between 0.1 and 100.")
    return "custom:" + ",".join(format(v, "g") for v in values)


def checked_line(key):
    if key in LINES:
        return key
    if key.startswith("custom:"):
        return custom_dash(key.removeprefix("custom:"))
    raise ValueError("Unknown line style.")


def dash_pattern(key):
    if key.startswith("custom:"):
        return tuple(map(float, key.removeprefix("custom:").split(",")))
    return LINES.get(key, LINES["-"])[1]


def style_name(key):
    return LINE_LABELS.get(key, "Custom · " + key.removeprefix("custom:"))


def mpl_line(key):
    return (0, pattern) if (pattern := dash_pattern(key)) else "none" if key == "none" else "-"


def _from_pattern(pattern):
    values = tuple(round(v, 4) for v in pattern)
    for key, (_, lengths, _) in LINES.items():
        if values == lengths:
            return key
    try:
        return custom_dash(",".join(map(str, values)))
    except ValueError:
        return "--"


def mpl_key(artist):
    key = artist.get_linestyle().lower()
    if key in ("", "none", "-", " "):
        return "-" if key == "-" else "none"
    offset, pattern = getattr(artist, "_unscaled_dash_pattern", (0, None))
    return _from_pattern(pattern) if pattern and not offset else key


def qt_pen(color, width, key):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPen

    pen = QPen(QColor(color))
    pen.setWidthF(width)
    if key == "none":
        pen.setStyle(Qt.NoPen)
    elif pattern := dash_pattern(key):
        pen.setDashPattern(list(pattern))
        pen.setCapStyle(Qt.FlatCap)
    pen.setCosmetic(True)
    return pen


def qt_key(pen):
    from PySide6.QtCore import Qt

    if pen is None:
        return "none"
    styles = {Qt.NoPen: "none", Qt.SolidLine: "-", Qt.DashLine: "--",
              Qt.DotLine: ":", Qt.DashDotLine: "-.", Qt.DashDotDotLine: "dash-dot-dot"}
    return _from_pattern(pen.dashPattern()) if pen.style() == Qt.CustomDashLine else styles.get(pen.style(), "-")


def origin_line(key):
    if key in LINES:
        return LINES[key][2]
    pattern = dash_pattern(key)
    if len(pattern) == 2:
        return 2 if pattern[0] <= 1.5 else 1
    return 4 if len(pattern) >= 6 and all(v <= 1.5 for v in pattern[2::2]) else 3 if len(pattern) == 4 and pattern[2] <= 1.5 else 1
