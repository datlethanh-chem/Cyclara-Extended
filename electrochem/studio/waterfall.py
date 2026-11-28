"""Display offsets for the existing differential-capacity series."""
from dataclasses import replace
from typing import Literal

import numpy as np
from pydantic import Field

from .plot_edit import Options


class Waterfall(Options):
    branch: Literal["charge", "discharge"] = "charge"
    spacing: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    reverse: bool = False
    vertical: bool = False
    labels: bool = True
    cycle_labels: dict[str, str] = Field(default_factory=dict)


def collect_waterfall(records, settings):
    from .comparison import collect

    config = settings.waterfall
    members = {key: replace(member, branch=config.branch) for key, member in settings.members.items()}
    data = collect(records, replace(settings, plot="differential", members=members,
                                    appearance={}, replicate_statistics=False))
    curves = sorted(data.series, key=lambda item: item.cycle, reverse=config.reverse)
    peak = max((float(np.max(np.abs(item.y[np.isfinite(item.y)]))) for item in curves), default=0.)
    spacing = config.spacing if config.spacing is not None else .7 * peak
    appearance = settings.appearance.get("waterfall")
    if appearance is None:
        appearance = data.appearance
    traces = []
    for rank, trace in enumerate(curves):
        offset = rank * spacing
        shown = np.abs(trace.y) + offset
        x, y = (shown, trace.x) if config.vertical else (trace.x, shown)
        traces.append(replace(trace, x=x, y=y, plot="waterfall",
                              raw_differential=trace.y, offset=offset))
    label = f"|{data.y_quantity}| (stacked)"
    values = {"x_quantity": label, "x_unit": data.y_unit, "y_quantity": data.x_quantity, "y_unit": data.x_unit
              } if config.vertical else {"y_quantity": label}
    return replace(data, **values, plot="waterfall", series=tuple(traces), appearance=appearance,
                   waterfall=config)


def tick_labels(data):
    if data.waterfall is None or not data.waterfall.labels:
        return []
    ticks = {}
    for trace in data.series:
        key = trace.offset
        ticks.setdefault(key, []).append(data.waterfall.cycle_labels.get(str(trace.cycle), str(trace.cycle)))
    return [(key, ", ".join(dict.fromkeys(numbers))) for key, numbers in ticks.items()]
