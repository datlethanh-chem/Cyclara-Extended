"""Editable branch labels and arrows in publication plots."""
from matplotlib.patches import FancyArrowPatch

from ..scientific_text import decorate
from .plot_edit import Annotation


GUIDE_NAMES = {
    "discharge_label": "Discharge label", "discharge_arrow": "Discharge arrow",
    "charge_label": "Charge label", "charge_arrow": "Charge arrow",
}


def defaults(labels):
    notes = {}
    for key, text, start, end in zip(("discharge", "charge"), labels, (.45, .55), (.06, .94)):
        notes[f"{key}_label"] = Annotation(kind="text", x=(start + end) / 2, y=.949, text=text)
        notes[f"{key}_arrow"] = Annotation(kind="arrow", x=start, y=.937, end=end, end_y=.937,
                                            color="#000000", width=.6)
    return notes


def transpose(note):
    return note.model_copy(update={"x": note.y, "y": note.x, "end": note.end_y, "end_y": note.end})


def draw_guides(ax, labels, font_size, orientation, overrides):
    for artist in (*ax.texts, *ax.patches):
        if (artist.get_gid() or "").startswith("differential-guide:"):
            artist.remove()
    notes = defaults(labels) | overrides
    horizontal = orientation == "horizontal"
    ax._cyclara_differential_guides = {key: transpose(note) if horizontal else note for key, note in notes.items()}
    for key, note in ax._cyclara_differential_guides.items():
        if not note.visible:
            continue
        gid = f"differential-guide:{key}"
        if note.kind == "arrow":
            ax.add_patch(FancyArrowPatch((note.x, note.y), (note.end, note.end_y), transform=ax.transAxes,
                                        arrowstyle="-|>,head_length=0.35,head_width=0.18",
                                        mutation_scale=font_size, shrinkA=0, shrinkB=0, linewidth=note.width,
                                        color=note.color or "#000000", gid=gid, zorder=4, clip_on=False))
        else:
            label = ax.text(note.x, note.y, "", transform=ax.transAxes, ha="right" if horizontal else "center",
                            va="center" if horizontal else "bottom", gid=gid, zorder=4, fontsize=font_size)
            decorate(label, note.text, **note.style.model_dump())
