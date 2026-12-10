"""Branch guide coordinates shared by the interactive and publication plots."""
import numpy as np
from matplotlib.patches import FancyArrowPatch

from ..scientific_text import decorate
from .plot_edit import Annotation


GUIDE_NAMES = {
    "charge_label": "Charge label", "charge_arrow": "Charge arrow",
    "discharge_label": "Discharge label", "discharge_arrow": "Discharge arrow",
}
ARROW_STYLES = {"filled": "Filled arrowhead", "open": "Open arrowhead", "line": "Line only"}


def branch_labels(curves):
    if not any(curve.reconstructed is not None for curve in curves):
        return "Discharge", "Charge"
    signs = {side: sorted({curve.direction.capitalize() for curve in curves
                           if side * np.nanmedian(curve.dqdv) > 0}) for side in (-1, 1)}
    return " / ".join(signs[-1]) or "Falling potential", " / ".join(signs[1]) or "Rising potential"


def defaults(labels):
    notes = {}
    for key, text, start, end in zip(("discharge", "charge"), labels, (.45, .55), (.06, .94)):
        notes[f"{key}_label"] = Annotation(kind="text", x=(start + end) / 2, y=.949, text=text)
        notes[f"{key}_arrow"] = Annotation(kind="arrow", x=start, y=.937, end=end, end_y=.937, width=.6)
    return notes


def transpose(note):
    return note.model_copy(update={"x": note.y, "y": note.x, "end": note.end_y, "end_y": note.end})


def guide_coordinates(labels, orientation, overrides):
    notes = defaults(labels) | overrides
    return {key: transpose(note) for key, note in notes.items()} if orientation == "horizontal" else notes


def translate(note, dx, dy):
    updates = {"x": note.x + dx, "y": note.y + dy}
    if note.kind == "arrow":
        updates.update(end=note.end + dx, end_y=note.end_y + dy)
    return note.model_copy(update=updates)


def draw_guides(ax, labels, font_size, orientation, overrides):
    for artist in (*ax.texts, *ax.patches):
        if (artist.get_gid() or "").startswith("differential-guide:"):
            artist.remove()
    horizontal = orientation == "horizontal"
    ax._cyclara_differential_labels = labels
    ax._cyclara_differential_guides = guide_coordinates(labels, orientation, overrides)
    for key, note in ax._cyclara_differential_guides.items():
        if not note.visible:
            continue
        gid = f"differential-guide:{key}"
        if note.kind == "arrow":
            head = {"filled": "-|>,head_length=0.35,head_width=0.18",
                    "open": "->,head_length=0.35,head_width=0.18", "line": "-"}[note.arrow_style]
            ax.add_patch(FancyArrowPatch((note.x, note.y), (note.end, note.end_y), transform=ax.transAxes,
                                        arrowstyle=head,
                                        mutation_scale=font_size, shrinkA=0, shrinkB=0, linewidth=note.width,
                                        color=note.color or "#000000", gid=gid, zorder=4, clip_on=False))
        else:
            label = ax.text(note.x, note.y, "", transform=ax.transAxes, ha="right" if horizontal else "center",
                            va="center" if horizontal else "bottom", gid=gid, zorder=4, fontsize=font_size)
            decorate(label, note.text, **note.style.model_dump())
