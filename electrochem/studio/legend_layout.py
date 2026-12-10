"""Apply the shared appearance to the existing Matplotlib legend and its entries."""

from matplotlib.colors import to_rgba
from matplotlib.offsetbox import HPacker, VPacker
from matplotlib.transforms import Bbox

from ..scientific_text import decorate


class _LegendBox(VPacker):
    """Keep requested box dimensions relative to the axes at any export DPI."""
    def __init__(self, legend, axis, options):
        old = legend._legend_box
        super().__init__(children=old.get_children(), align=old.align, pad=options.padding, sep=options.vertical)
        self.axis, self.options = axis, options
        self.set_figure(axis.figure)
        self.set_offset(legend._findoffset)

    def _get_bbox_and_child_offsets(self, renderer):
        bbox, offsets = super()._get_bbox_and_child_offsets(renderer)
        width = max(bbox.width, self.axis.bbox.width * (self.options.width or 0) / 100)
        height = max(bbox.height, self.axis.bbox.height * (self.options.height or 0) / 100)
        return Bbox.from_bounds(bbox.x0, bbox.y1 - height, width, height), offsets


def mpl_legend(axis, entries, appearance, default, *, figure=False, title=None):
    options = appearance.legend_layout
    if not entries or appearance.legend == "hidden":
        return None
    handles, labels = zip(*entries)
    default = dict(default)
    default_columns = default.pop("ncols", 1)
    columns = options.columns or default_columns
    if appearance.paper_defaults and not figure and options == type(options)() and not appearance.legend_labels:
        size = appearance.legend_style.size or appearance.legend_font_size or appearance.font_size
        extra = {"fontsize": size} if size is not None else {}
        legend = axis.legend(handles, labels, ncols=columns, **default, **extra)
        legend.set_title(appearance.legend_title if title is None else title)
        for label in (*legend.get_texts(), legend.get_title()):
            decorate(label, **appearance.legend_style.model_dump())
        return legend
    size = appearance.legend_style.size or appearance.legend_font_size or appearance.font_size
    kwargs = default | {"frameon": options.border or bool(options.background)}
    if size is not None:
        kwargs["fontsize"] = size
    if options.left is not None or options.top is not None:
        left = options.left if options.left is not None else 3
        top = options.top if options.top is not None else 3
        kwargs.update(loc="upper left", bbox_to_anchor=(left / 100, 1 - top / 100),
                      bbox_transform=axis.transAxes, borderaxespad=0)
    legend_factory = axis.figure.legend if figure else axis.legend
    # Use measured legend entries for wrapping and keep their native symbol handles.
    rows = options.rows(labels, min(20, len(labels)))
    indices = [index for row in rows for index in row]
    if not indices:
        return None
    legend = legend_factory([handles[i] for i in indices], [labels[i] for i in indices],
                            ncols=1, borderpad=0, handletextpad=0, **kwargs)
    legend.set_title(appearance.legend_title if title is None else title)
    style = appearance.legend_style.model_dump()
    for text, index in zip(legend.get_texts(), indices):
        key = labels[index]
        text._cyclara_legend_key = key
        decorate(text, appearance.legend_labels.get(key, key), **style)
    decorate(legend.get_title(), **style)
    box = legend._legend_handle_box
    items = box.get_children()[0].get_children()
    for item in items:
        item.sep = options.symbol_gap
    renderer = axis.figure.canvas.get_renderer()
    available = axis.bbox.width * (options.width or 0) / 100
    if available and options.columns is None:
        widest = max(item.get_bbox(renderer).width for item in items)
        gap = renderer.points_to_pixels(options.horizontal)
        columns = max(1, min(20, int((available + gap) / max(1, widest + gap))))
    rows = options.rows(labels, columns)
    offset = 0
    row_boxes = []
    for row in rows:
        row_boxes.append(HPacker(children=items[offset:offset + len(row)], pad=0,
                                 sep=options.horizontal, align="baseline"))
        offset += len(row)
    box._children = [VPacker(children=row_boxes, pad=0, sep=options.vertical, align="left")]
    box.sep = 0
    legend._legend_box = _LegendBox(legend, axis, options)
    legend._ncols = columns
    frame = legend.get_frame()
    frame.set_alpha(None)
    frame.set_facecolor(to_rgba(options.background, options.opacity) if options.background else "none")
    frame.set_edgecolor("#777777" if options.border else "none")
    return legend


def legend_entries(legend):
    return [(handle, getattr(text, "_cyclara_legend_key", text.get_text()))
            for handle, text in zip(legend.legend_handles, legend.get_texts())]
