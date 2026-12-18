"""Export for OriginLab Origin (2021 or later).

Origin's project format (.opj/.opju) is proprietary and can only be written
by Origin. This module therefore writes two things into an `origin/` folder:

1. Data files in Origin's three-line header layout (Long Name, Units,
   Comments) so that File > Import > Single ASCII, or drag-and-drop, gives
   correctly labelled columns. Curve data are in wide XY-pair layout, one
   X/Y pair per branch, which is what Origin plots directly.
2. `build_origin_project.py`, a script for Origin's `originpro` Python
   package. Run it on the PC where Origin 2021+ is installed
   (`pip install originpro`, then `python build_origin_project.py`); it
   imports every table, builds the graphs with the same styling as the
   matplotlib figures, and saves `<cell>.opju`. Every graph and worksheet in
   that project is a normal, editable Origin object.

The script cannot be executed here (Origin is Windows-only), so it is
written conservatively against the documented originpro 1.1 API.
"""
from __future__ import annotations

import csv
import json
import re
from dataclasses import asdict
from pathlib import Path

import numpy as np
from matplotlib.colors import to_hex

from .reference import metal_reference
from .cleaning import retained_voltage_points
from .cycling import capacity_basis, cumulative_charge, cycle_capacity
from . import origin_labtalk, plotting
from .studio.line_styles import origin_line


def _write_origin_csv(path, columns, long_names, units, comments):
    """columns: list of equal-length sequences (padded with '' when shorter)."""
    n = max((len(c) for c in columns), default=0)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:   # BOM so Origin and Excel read the units correctly
        w = csv.writer(fh)
        w.writerow(long_names); w.writerow(units); w.writerow(comments)
        for k in range(n):
            w.writerow([("" if k >= len(c) or c[k] is None or (isinstance(c[k], (float, np.floating)) and not np.isfinite(c[k])) else c[k]) for c in columns])


def _units_from_name(name: str) -> str:
    table = {"_mAh_g": "mAh/g", "_mAh_cm2": "mAh/cm²", "_mAh": "mAh", "_pct": "%", "_V": "V", "_s": "s", "_h": "h",
             "_mA_g": "mA/g", "_mA_cm2": "mA/cm²", "_mA": "mA", "_mWh": "mWh", "_Wh_kg": "Wh/kg", "_C": "°C"}
    for suffix, unit in table.items():
        if name.endswith(suffix):
            return unit
    return ""


def _long_name(name: str) -> str:
    for suffix in ("_mAh_g", "_mAh_cm2", "_mAh", "_pct", "_V", "_s", "_h", "_mA_g", "_mA_cm2", "_mA", "_mWh", "_Wh_kg", "_C"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    return name.replace("_", " ").capitalize().replace("Ocv", "OCV").replace("Cv ", "CV ").replace("Cc ", "CC ").replace("Dqdv", "dQ/dE")


def _origin_reference(ref: str) -> str:
    """'Li/Li+' -> 'Li\\+(+)/Li' (Origin superscript escape, oxidised form first)."""
    if metal := metal_reference(ref):
        symbol, charge = metal
        return rf"{symbol}\+({charge})/{symbol}"
    return ref


def _table(path, records, units=None):
    if not records:
        return
    keys = list(records[0].keys())
    cols = [[r[k] for r in records] for k in keys]
    units = units or {}
    _write_origin_csv(path, cols, [_long_name(k) for k in keys], [units.get(k, _units_from_name(k)) for k in keys], keys)


def write(out: Path, tab, seg, an, s, selected, dqde_curves, dqde_units="au", bin_mV=10.0, ce_range="auto",
          *, palette="blues", record=None, unavailable_figures=None) -> Path:
    odir = out / "origin"
    odir.mkdir(exist_ok=True)
    basis = capacity_basis(s)
    qunit = {"specific": "mAh/g", "areal": "mAh/cm²", "absolute": "mAh"}[basis]
    # complete cycles only, so no stray points; the two *_plotted columns are the capacities on the basis the
    # axis title names (per gram, per cm2 or absolute), so a label can never sit over the wrong numbers (r01)
    rows_ = [{**asdict(c), "charge_plotted": cycle_capacity(c, "charge", s),
              "discharge_plotted": cycle_capacity(c, "discharge", s)} for c in an.cycles if c.complete]
    _table(odir / "cycles.csv", rows_, {"charge_plotted": qunit, "discharge_plotted": qunit})
    _table(odir / "branches.csv", [asdict(b) for b in an.branches])
    _table(odir / "rests.csv", [asdict(r) for r in an.rests])

    # wide potential-capacity curves: X/Y pair per branch
    qlabel = plotting.capacity_label(s).replace("$^{-1}$", "^-1").replace("$", "")
    qunit_title = {"specific": "mAh g\\+(-1)", "areal": "mAh cm\\+(-2)", "absolute": "mAh"}[basis]
    elabel = "Cell voltage" if s.terminal_voltage else ("Potential vs. " + s.reference if s.reference else "Potential")
    elabel_title = "Cell voltage (V)" if s.terminal_voltage else ("Potential (V) vs. " + _origin_reference(s.reference) if s.reference else "Potential (V)")
    pairs = {p.index: p for p in seg.pairs}
    valid_cycles = [c for c in selected if c in pairs]
    assigned = dict(zip(valid_cycles, zip(plotting.cycle_colors(len(valid_cycles), palette),
                                          plotting.cycle_markers(len(valid_cycles), palette))))
    curve_styles = {"profiles": [], "differential": []}

    def style(kind, cycle, branch):
        color, marker = assigned.get(cycle, (plotting.BLUE, None))
        appearance = record.plot_appearance.get(kind) if record is not None else None
        override = appearance.curves.get(f"{record.dataset_id}/{kind}/{cycle}/{branch}") if appearance else None
        from .studio.plot_edit import SYMBOLS, drawing

        stroke = override.line if override and override.line != "default" else "-"
        if override:
            inherited = next((key for key, value in SYMBOLS.items() if value[1] == marker), "none")
            stroke, shape = drawing(override, stroke, inherited if override.symbol == "default" else override.symbol)
            marker = SYMBOLS[shape][1]
        return {"color": override.color if override and override.color else to_hex(color),
                "marker": marker or "", "line": stroke, "origin_line": origin_line(stroke),
                "width": override.width if override and (override.width != 1.4 or "width" in override.explicit_sizes) else 1.,
                "size": override.size if override and (override.size != 6 or "size" in override.explicit_sizes) else 3.,
                "filled": override.filled if override and override.filled is not None else True,
                "opacity": override.opacity if override else 1.,
                "edge_color": override.edge_color if override and override.edge_color else to_hex(color),
                "edge_width": override.edge_width if override else .8, "every": override.every if override else 1,
                "visible": override.visible if override else True}

    cols, ln, un, cm = [], [], [], []
    for c in selected:
        p = pairs.get(c)
        if not p:
            continue
        for br in (p.charge, p.discharge):
            if br is None:
                continue
            q = plotting.capacity_basis(cumulative_charge(tab, seg, br, s.use_instrument_dq), s)
            q, voltage, _ = retained_voltage_points(tab, seg, q, br)
            cols += [list(map(float, q)), list(map(float, voltage))]
            ln += [qlabel.split(" (")[0], elabel]
            un += [qunit, "V"]
            cm += [f"cycle {c} {br.direction}", f"cycle {c} {br.direction}"]
            curve_styles["profiles"].append(style("profiles", c, br.direction))
    _write_origin_csv(odir / "curves_potential_capacity_wide.csv", cols, ln, un, cm)

    # wide dQ/dE: X = dQ/dE, Y = potential (vertical orientation), pair per branch
    scale = max((float(np.nanmax(np.abs(cv.dqdv))) for _, cv in dqde_curves), default=1.0) or 1.0
    cols, ln, un, cm = [], [], [], []
    for c, cv in dqde_curves:
        d = cv.dqdv / (scale if dqde_units == "au" else 1.0)
        cols += [list(map(float, d)), list(map(float, cv.voltage_V))]
        ln += ["dQ/dE", elabel]
        un += ["a.u." if dqde_units == "au" else cv.basis, "V"]
        spacing = cv.bin_mV if cv.origin_style else bin_mV
        comment = f"cycle {c} {cv.direction}, {spacing:g} mV bins"
        if cv.smoothing is not None:
            comment += " | " + json.dumps(cv.smoothing.metadata(), ensure_ascii=False)
        cm += [comment] * 2
        curve_styles["differential"].append(style("differential", c, cv.direction))
    _write_origin_csv(odir / "dqde_wide.csv", cols, ln, un, cm)

    # overview
    _write_origin_csv(odir / "overview_time.csv",
                      [list(map(float, tab.t / 3600)), list(map(float, tab.e)) if tab.e is not None else [], list(map(float, tab.i * 1e3))],
                      ["Time", elabel, "Current"], ["h", "V", "mA"], ["", "", ""])

    e_all = np.concatenate([tab.e[b.rows] for b in seg.branches]) if seg.branches and tab.e is not None else np.array([0, 1])
    q_max = 0.0
    for c in selected:
        p = pairs.get(c)
        for br in ((p.charge, p.discharge) if p else ()):
            if br is not None:
                q_max = max(q_max, float(plotting.capacity_basis(cumulative_charge(tab, seg, br, s.use_instrument_dq), s)[-1]))
    from . import CREDIT
    spec = {
        "software": CREDIT,
        "cycle_curve_styles": curve_styles,
        "cell": tab.source_name, "capacity_unit_title": qunit_title, "potential_label_title": elabel_title,
        "potential_min": float(np.nanmin(e_all)), "potential_max": float(np.nanmax(e_all)), "capacity_max": q_max,
        "n_cycles": int(an.summary.complete_cycles), "capacity_label": qlabel.split(" (")[0], "capacity_unit": qunit,
        "potential_label": elabel, "selected_cycles": selected, "dqde_units": "a.u." if dqde_units == "au" else "real",
        "n_curve_pairs": len(cm) // 2, "specific": basis == "specific", "capacity_basis": basis,
        "ce_ylim": list(plotting.ce_limits([c.coulombic_efficiency_pct if c.coulombic_efficiency_pct is not None
                                            else np.nan for c in an.cycles if c.complete], ce_range)), "colors_blue_ramp": [plotting.plt.get_cmap("Blues")(x)[:3] for x in np.linspace(1.0, 0.45, max(len(selected), 1))],
    }
    if unavailable_figures is not None:
        spec["unavailable_figures"] = unavailable_figures
    (odir / "origin_spec.json").write_text(json.dumps(spec, indent=2) + "\n")
    (odir / "build_origin_project.py").write_text(_SCRIPT)
    (odir / "README.txt").write_text(_README, encoding="utf-8")
    origin_labtalk.write(odir, spec)
    return odir



def _origin_text(text):
    """Translate Cyclara scripts and simple Matplotlib math text to Origin escapes."""
    def math_text(match):
        value = match[1]
        value = re.sub(r"\\(?:mathit|mathbf|mathrm|mathdefault)\{([^{}]*)\}", r"\1", value)
        value = re.sub(r"([_^])\{([^{}]*)\}", lambda m: rf"\{'+' if m[1] == '^' else '-'}({m[2]})", value)
        symbols = {"mu": "µ", "Delta": "Δ", "alpha": "α", "beta": "β", "times": "×", "cdot": "·",
                   "pm": "±", "circ": "°", "leq": "≤", "geq": "≥"}
        value = re.sub(r"\\([A-Za-z]+)", lambda m: symbols.get(m[1], m[1]), value)
        return value.replace(r"\,", " ").replace(r"\;", " ").replace(r"\%", "%").replace("{}", "")

    text = re.sub(r"\$([^$]+)\$", math_text, text)
    return re.sub(r"<(sub|sup)>([^<>]*)</\1>", lambda m: rf"\{'-' if m[1] == 'sub' else '+'}({m[2]})", text)


def write_plot_package(out, panels, options, *, axes=None, figure=None, title="Cyclara plots", dual_ce=False):
    """Add editable scientific XY graphs to the same Origin package used by single-cell export."""
    from shutil import copyfile
    from . import CREDIT
    from .composition import secondary_mapping
    from .studio.plot_edit import curve_presentation, legend_groups, sd_bounds, visible_curve, visible_uncertainty
    from .studio.rate_plot import band_sections
    from .studio.waterfall import tick_labels
    from .voltage_smoothing import VoltageSmoothing

    if not panels:
        return None
    odir = Path(out) / "origin"
    odir.mkdir(parents=True, exist_ok=True)
    filename = odir / "origin_spec.json"
    spec = json.loads(filename.read_text(encoding="utf-8")) if filename.exists() else {"software": CREDIT, "cell": title}
    spec["version"] = 2
    charts = spec.setdefault("graphs", [])
    first_chart = len(charts)
    size_mm = None
    if figure is not None:
        from .studio.publication import origin_appearance

        axes, size_mm = origin_appearance(figure)
    elif axes is not None:
        axes = dict(enumerate(axes))
    axes = axes or {}
    if options.graphs and options.template:
        template_file = Path(options.template)
        if template_file.suffix.lower() not in {".otpu", ".otp"}:
            raise ValueError("Select an Origin graph template (.otpu or .otp).")
        template = "graph_template" + template_file.suffix
        copyfile(template_file, odir / template)
    else:
        template = ""

    def exported_notes(panel, index):
        arrows = axes.get(index, {}).get("annotation_arrows", {})
        notes = []
        for i, note in enumerate(panel.appearance.annotations):
            if not note.visible:
                continue
            values = note.model_dump() | {"text": _origin_text(note.text), "origin_line": origin_line(note.line)}
            if note.kind == "arrow":
                if note.line != "none":
                    values.update(arrows.get(i, {"segments": [[note.x, note.y, note.end, note.end_y]]}))
                elif note.text:
                    values["kind"] = "text"
                else:
                    continue
            notes.append(values)
        return notes

    def add(a, b=None):
        data = panels[a]
        entries = (data,) if b is None else (data, panels[b])
        columns, names, units, comments, designations = [], [], [], [], []
        curves = []
        graph = {"name": f"{title} · {data.plot}", "plot": data.plot, "curves": curves,
                 "legend_title": _origin_text(data.appearance.legend_title), "legend": data.appearance.legend,
                 "legend_style": data.appearance.legend_style.model_dump(),
                 "legend_layout": data.appearance.legend_layout.model_dump(), "title": _origin_text(data.appearance.title),
                 "title_style": data.appearance.title_style.model_dump(),
                 "notes": list(dict.fromkeys(note for entry in entries for note in entry.warnings)),
                 "annotations": exported_notes(data, a) + [
                     note | {"text": _origin_text(note.get("text", ""))}
                     for note in axes.get(a, {}).get("differential_guides", ())
                 ],
                 "stages": [stage.model_dump() | {"display": label} for stage, label in data.stages],
                 "waterfall": data.waterfall.model_dump() if data.waterfall else None,
                 "rate": data.rate.model_dump() if data.rate else None,
                 "statistics": data.appearance.statistics.model_dump(),
                 "waterfall_ticks": tick_labels(data), "make_graph": options.graphs and not data.stack_regions,
                 "template": template, "background": data.appearance.background, "grid": data.appearance.grid}

        effective = axes.get(a, {})
        if effective:
            for key in ("background", "legend_style", "legend_anchor", "legend_columns", "bounds"):
                if key in effective:
                    graph[key] = effective[key]
            if "legend_title" in effective:
                graph["legend_title"] = _origin_text(effective["legend_title"])
            for key in ("title", "panel_label"):
                if key in effective:
                    text = effective[key]
                    graph[key], graph[f"{key}_style"] = _origin_text(text["text"]), text
            if effective.get("legend_hidden"):
                graph["legend"] = "hidden"
        graph["frame"] = data.appearance.frame

        def axis_config(panel, side, index):
            axis = getattr(panel.appearance, side)
            values = axes.get(index, {}).get(side, {})
            fallback = panel.xlabel if side == "x" else panel.ylabel
            rendered_limits = values.get("limits")
            return axis.model_dump() | values | {
                "label": _origin_text(values.get("label", axis.label or fallback)),
                "reverse": (bool(rendered_limits[0] > rendered_limits[1]) if rendered_limits else
                            axis.reversed or (panel.profile_axes.reverse if side == "x" else False))}
        graph["x"] = axis_config(data, "x", a)
        graph["y"] = axis_config(data, "y", a)
        if b is not None:
            graph["right"] = axis_config(panels[b], "y", b)
            graph["right_annotations"] = exported_notes(panels[b], b)
        if data.secondary is not None:
            top_name, forward, _ = secondary_mapping(data.secondary, data.profile_axes.mode)
            top = axis_config(data, "top", a)
            top["label"] = _origin_text(data.appearance.top.label or data.profile_axes.top_label or top_name)
            if data.appearance.top.low is not None:
                top["tick_limits"] = [data.appearance.top.low, data.appearance.top.high]
            limits = graph["x"].get("limits")
            top.update(slope=float(forward(1) - forward(0)), intercept=float(forward(0)),
                       limits=top.get("limits") or (list(map(float, forward(limits))) if limits else None))
            graph["top"] = top

        def column(values, name, unit, comment, axis="n"):
            columns.append(values)
            names.append(name)
            units.append(unit)
            comments.append(comment)
            designations.append(axis)
            return len(columns) - 1

        for layer, panel in enumerate(entries):
            groups = {trace.key: label for label, group in legend_groups(panel) for trace in group}
            for trace in panel.series:
                if (not options.includes(trace, panel.appearance)
                        or options.scope == "visible" and not (visible_curve(panel, trace) or visible_uncertainty(panel, trace))):
                    continue
                style, color, line, (_, marker), filled, _ = curve_presentation(panel, trace)
                index = b if layer else a
                layer_appearance = axes.get(index, {})
                artists = layer_appearance.get("curves", {})
                stroke = style.model_dump() | {"color": color, "line": line, "marker": marker, "filled": filled,
                                               "fill_color": color if filled else ""}
                artist = artists.get(trace.key, artists.get(trace.key.split("/", 1)[-1], {}))
                if style.draw == "column":
                    # The Matplotlib line with the curve ID is a non-drawing data holder.
                    artist = {}
                stroke.update(artist)
                stroke["visible"] = visible_curve(panel, trace) and artist.get("visible", True)
                stats = panel.appearance.statistics
                stroke["origin_line"] = origin_line(stroke["line"])
                label = groups.get(trace.key, trace.legend)
                legend_key = label
                legend_order = style.legend_order
                legend_group = f"{layer}:{label}"
                labels = layer_appearance.get("curve_labels", {})
                artist_label = labels.get(trace.key, labels.get(trace.key.split("/", 1)[-1]))
                entries = layer_appearance.get("legend_entries", {})
                if artist_label in entries:
                    legend_order, label = entries[artist_label]
                    legend_group = f"{layer}:{artist_label}"
                elif entries and artist_label and artist_label.startswith("_") and style.draw != "column":
                    legend_group = None
                else:
                    label = panel.appearance.legend_labels.get(label, label)
                if (not style.legend_visible or legend_key in panel.appearance.legend_layout.hidden
                        or artist_label in panel.appearance.legend_layout.hidden):
                    legend_group = None
                if not entries and legend_key in panel.appearance.legend_layout.order:
                    legend_order = panel.appearance.legend_layout.order.index(legend_key) - len(panel.appearance.legend_layout.order)
                comment = f"{trace.legend} | {trace.source} | {trace.dataset_id}"
                if smoothing := (trace.interpolation or {}).get("smoothing"):
                    comment += " | " + json.dumps(VoltageSmoothing(**smoothing).metadata(), ensure_ascii=False)
                x = np.where(trace.excluded, np.nan, trace.x) if trace.excluded.any() else trace.x
                log_sd = trace.statistics_domain == "log10"
                # Origin's symmetric error column uses physical units. Export log SD with its physical band.
                sd_mode = "band" if log_sd and stats.sd == "bars" else stats.sd
                mean_name = ("Geometric mean " if log_sd else
                             "Arithmetic mean " if trace.statistics_domain == "arithmetic" else "")
                record = {
                    "x": column(x, panel.x_quantity, panel.x_unit, comment, "x"),
                    "y": column(trace.plotted_y, mean_name + panel.y_quantity, panel.y_unit, comment, "y"),
                    "style": stroke, "layer": layer, "legend_group": legend_group, "legend_order": legend_order,
                    "legend_key": legend_key,
                    "label": _origin_text(label),
                    "id": trace.key, "dataset_id": trace.dataset_id, "cycle": trace.cycle, "branch": trace.branch,
                    "processing": trace.interpolation, "bin_mV": trace.bin_mV, "offset": trace.offset,
                    "uncertainty": (stats.model_dump() | {"color": stats.color or stroke["color"], "sd": sd_mode}
                                    if visible_uncertainty(panel, trace) else None),
                }
                if trace.statistics_domain:
                    record["statistics_domain"] = trace.statistics_domain
                if trace.gitt_pulse is not None:
                    record["gitt_pulse"] = trace.gitt_pulse
                elif panel.plot == "gitt_comparison" and trace.sd is None:
                    record["gitt_pulse_column"] = column(trace.point_numbers, "GITT pulse number", "", comment)
                for values, field, long_name, unit, designation in (
                    (trace.raw_differential, "raw", "Unshifted signed derivative",
                     panel.x_unit if panel.waterfall and panel.waterfall.vertical else panel.y_unit, "n"),
                    (trace.sd, "error", "Sample standard deviation", trace.sd_unit(panel.y_unit),
                     "e" if sd_mode == "bars" else "n"),
                    (trace.contributors, "n", "Contributing cells", "", "n"),
                    (trace.reconstructed, "reconstructed", "Reconstructed point", "", "n"),
                    (trace.original_profile_capacity, "capacity", "Specific capacity", "mAh/g", "n"),
                    (trace.apparent_content, "composition", "Apparent composition", "", "n"),
                ):
                    if values is not None and len(values):
                        record[field] = column(values, long_name, unit, comment, designation)
                if trace.rate_points:
                    for attr, key, heading in (("cycle", "original_cycle", "Original cycle"),
                                               ("aligned_x", "aligned_position", "Stage-aligned position"),
                                               ("stage", "stage", "Protocol stage"),
                                               ("stage_id", "stage_id", "Matching stage ID"),
                                               ("label", "rate_label", "C-rate")):
                        record[key] = column([getattr(point, attr) for point in trace.rate_points], heading, "", comment)
                if trace.sd is not None and sd_mode == "band":
                    lo, hi = sd_bounds(trace)
                    record["band_low"] = column(lo, "Geometric mean ÷ 10^SD" if log_sd else "Mean − sample SD", panel.y_unit, comment)
                    record["band_high"] = column(hi, "Geometric mean × 10^SD" if log_sd else "Mean + sample SD", panel.y_unit, comment)
                    record["band_segments"] = [(int(idx[0]) + 1, int(idx[-1]) + 1)
                                               for idx in band_sections(trace, x, lo, hi)]
                curves.append(record)
        if not curves:
            return
        graph["worksheet"] = f"plot_{len(charts) + 1:02d}.csv"
        graph["designations"] = "".join(designations)
        _write_origin_csv(odir / graph["worksheet"], columns, names, units, comments)
        charts.append(graph)

    used = set()
    for i in range(len(panels)):
        if i in used:
            continue
        bounds = axes.get(i, {}).get("bounds")
        twin = next((j for j in range(i + 1, len(panels))
                     if bounds and axes.get(j, {}).get("bounds") and
                     np.allclose(bounds, axes[j]["bounds"], rtol=0, atol=1e-6)), None)
        if dual_ce and len(panels) == 2:
            twin = 1
        if twin is not None:
            used.add(twin)
        add(i, twin)
    if size_mm and len(charts) > first_chart:
        from matplotlib.colors import to_hex
        from .studio.publication import _text_values

        title_artist = figure._suptitle
        face = figure.get_facecolor()
        page = {"name": title, "width_mm": float(size_mm[0]), "height_mm": float(size_mm[1]),
                "background": to_hex(face) if face[3] else "",
                "shared_legend": any(legend.get_visible() for legend in figure.legends),
                "graphs": [graph["worksheet"] for graph in charts[first_chart:]]}
        if title_artist is not None and title_artist.get_visible() and title_artist.get_text():
            page["title"] = _text_values(title_artist)
            page["title"]["text"] = _origin_text(page["title"]["text"])
        spec.setdefault("pages", []).append(page)
    for kind, field in (("peak_tracking", "peak_results"), ("capacity_regions", "region_results"),
                        ("polarisation", "polarisation_results")):
        rows = list(dict.fromkeys(row for panel in panels for row in getattr(panel, field)))
        if rows:
            tables = spec.setdefault("result_tables", [])
            count = sum(table["worksheet"].startswith(kind) for table in tables)
            suffix = f"_{count + 1:02d}" if count else ""
            path = f"{kind}{suffix}.csv"
            units = {"fwhm_mV": "mV"}
            if kind == "capacity_regions":
                capacity_units = {row.capacity_unit for row in rows}
                if len(capacity_units) == 1:
                    units["capacity"] = next(iter(capacity_units))
            elif kind == "polarisation":
                units = {"charge_V": "V", "discharge_V": "V", "difference_V": "V", "difference_mV": "mV",
                         "energy_efficiency_pct": "%"}
                coordinate_units = {row.coordinate_unit for row in rows if row.coordinate_unit}
                if len(coordinate_units) == 1:
                    units.update(dict.fromkeys(("coordinate", "lower", "upper"), next(iter(coordinate_units))))
            _table(odir / path, [asdict(row) for row in rows], units)
            tables.append({"worksheet": path, "name": kind.replace("_", " ").capitalize()})
    filename.write_text(json.dumps(spec, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    origin_labtalk.write(odir, spec)
    (odir / "build_origin_project.py").write_text(_SCRIPT, encoding="utf-8")
    (odir / "README.txt").write_text(_README + "\nAdditional plot sheets use the X/Y designations in origin_spec.json. "
                                    "The script creates new editable workbooks and graphs.\n", encoding="utf-8")
    return odir

def write_plateau_tables(odir: Path, report) -> list[Path]:
    """dqde_peaks.csv and dqde_pairs.csv (differential.PlateauReport) in Origin's three-header layout."""
    odir = Path(odir)
    odir.mkdir(parents=True, exist_ok=True)
    unit = next((p.charge_unit for p in report.peaks), "")
    basis = next((p.basis for p in report.peaks), "")
    units = {"voltage_V": "V", "dqdv": basis, "prominence": basis, "width_V": "V", "bin_mV": "mV", "charge": unit,
             "share_of_branch_pct": "%", "curve_capacity": unit, "window_low_V": "V", "window_high_V": "V",
             "partner_voltage_V": "V", "separation_mV": "mV", "midpoint_V": "V", "pair_window_mV": "mV",
             "charge_voltage_V": "V", "discharge_voltage_V": "V", "charge_capacity": unit, "discharge_capacity": unit}
    names = {"dqdv": "dQ/dE at the peak", "charge": "Capacity under the peak", "share_of_branch_pct": "Share of the branch",
             "curve_capacity": "Branch capacity outside CV stages", "partner_voltage_V": "Partner peak potential",
             "separation_mV": "Separation (charge minus discharge)", "midpoint_V": "Apparent mid-point",
             "charge_capacity": "Capacity under the charge peak", "discharge_capacity": "Capacity under the discharge peak",
             "pair_window_mV": "Pairing window", "bin_mV": "Bin width", "width_V": "Peak width",
             "no_curve_cycles": "Cycles without a dQ/dE curve"}
    out = []
    for name, records in (("dqde_peaks.csv", report.peak_rows()), ("dqde_pairs.csv", report.pair_rows())):
        path = odir / name
        if records:
            keys = list(records[0].keys())
            _write_origin_csv(path, [[r[k] for r in records] for k in keys],
                              [names.get(k, _long_name(k)) for k in keys], [units.get(k, "") for k in keys], keys)
        else:
            _write_origin_csv(path, [], [], [], [])
        out.append(path)
    spec = odir / "origin_spec.json"
    if spec.exists():
        origin_labtalk.write(odir, json.loads(spec.read_text(encoding="utf-8")))
    return out


def _python_with_originpro():
    """The interpreter that can import originpro: this one, or the launcher's Python 3.12 on Windows."""
    import subprocess, sys
    candidates = [[sys.executable], ["py", "-3.12"], ["py", "-3"], ["python"]]
    for cmd in candidates:
        try:
            r = subprocess.run(cmd + ["-c", "import originpro"], capture_output=True, text=True, timeout=60)
            if r.returncode == 0:
                return cmd
        except Exception:
            continue
    return None


def build(odir: Path, timeout: int = 900) -> str:
    """Run build_origin_project.py with a Python that has originpro. Returns a message for the user."""
    import subprocess
    script = Path(odir) / "build_origin_project.py"
    if not script.exists():
        return "Origin export folder not found; nothing to build."
    py = _python_with_originpro()
    if py is None:
        return ("originpro is not installed, so the Origin project was not built. The tables and the build script are in "
                f"{odir}. Install Origin, then Help > Set up the Origin link (or: py -3.12 -m pip install originpro)")
    try:
        r = subprocess.run(py + [str(script)], cwd=str(odir), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "Origin did not finish within the time limit; check whether an Origin dialog is waiting."
    tail = (r.stdout + r.stderr).strip().splitlines()[-8:]
    if r.returncode == 0:
        return "\n".join(tail) if tail else "Origin project built."
    return "Origin build failed:\n" + "\n".join(tail)


_README = """Origin export
=============

Origin project files can only be written by Origin, so this folder holds:

  cycles.csv, branches.csv, rests.csv        one row per cycle / branch / rest,
                                             three header lines (Long Name, Units, Comments)
  curves_potential_capacity_wide.csv         X/Y column pair per plotted branch
  dqde_wide.csv                              X = dQ/dE, Y = potential, pair per branch
  dqde_peaks.csv, dqde_pairs.csv             dQ/dE peaks of every cycle (capacity under each peak,
                                             pairing, cycles seen) and the charge/discharge pairs
  overview_time.csv                          time, potential, current
  peak_tracking.csv                         tracked peak metrics, units and status
  capacity_regions.csv                      capacity, branch percent, retention and status
  Stacked region figures export editable numerical sheets to Origin.
  build_origin_project.py                    builds the graphs and saves <cell>.opju
  build_origin_project.ogs                   builds editable sheets and graphs in Origin

To get the editable Origin project from Cyclara: Export, then click "Build Origin
project" in the message that follows. The first time, Help > Set up the Origin link
installs OriginLab's originpro package into Cyclara's own Python (Origin 2021 or
later must be installed; Windows only). By hand instead:
  1. On the PC with Origin 2021 or later:  pip install originpro
  2. Copy this folder there, open a command prompt in it and run:
         python build_origin_project.py
  3. Origin opens, imports the tables, draws the available graphs and saves
     <cell>.opju next to the script. Every graph is a normal Origin graph:
     double-click any axis, curve or legend to edit it.

Embedded Python in Origin:
  1. Open a fresh Origin project and choose Window > Script Window.
  2. Paste the run -pyf command from RUN_IN_ORIGIN.txt. Update the script path
     if you moved the export folder.
  3. Check origin_build.log for each graph's curve count and any limitations.

Standalone LabTalk (no Python):
  1. Start a fresh Origin project and open Window > Script Window.
  2. Paste the command from RUN_IN_ORIGIN.txt. If you moved the export folder,
     update both paths and keep the trailing slash on the CSV directory.
  3. Review the editable sheets and graphs, then use File > Save Project As.

The standalone script uses built-in graph layers and keeps XY curves, SD bands
and multi-panel layouts editable. When a publication page is present, LabTalk
builds that figure and retains the analysis worksheets. Origin substitutes
fonts it cannot find.
Approximate elements include custom dash lengths, annotation and legend spacing,
and marker edges for some symbol shapes. Stacked regions are data-only. Use the
optional Python builder for custom Origin templates.
"""

_SCRIPT = r'''"""Build an editable Origin project from the exported tables.

Paste the run -pyf command from RUN_IN_ORIGIN.txt into Origin's Script Window.
The script can also be run with external Python and OriginLab's originpro.
"""
import csv
import json
import math
import os
import sys

import originpro as op

op.set_show(True)

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = open(os.path.join(HERE, "origin_build.log"), "w", encoding="utf-8")


def log(*parts):
    msg = " ".join(str(x) for x in parts)
    print(msg)
    LOG.write(msg + "\n"); LOG.flush()


with open(os.path.join(HERE, "origin_spec.json"), encoding="utf-8") as manifest:
    spec = json.load(manifest)

if op.oext:
    sys.excepthook = lambda *a: (op.exit(), sys.__excepthook__(*a))


def _num(v):
    if v is None or v == "":
        return None
    if v == "True":
        return 1
    if v == "False":
        return 0
    try:
        return float(v)
    except ValueError:
        return v


def load_table(name, path):
    """Read our three-header-line CSV ourselves and fill a worksheet column by column."""
    rows = None
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            with open(path, newline="", encoding=enc) as fh:
                rows = list(csv.reader(fh))
            break
        except UnicodeDecodeError:
            continue
    long_names, units, comments, data = rows[0], rows[1], rows[2], rows[3:]
    wb = op.new_book("w", name)
    wks = wb[0]
    ncol = len(long_names)
    wks.cols = ncol
    for k in range(ncol):
        values = [_num(r[k]) if k < len(r) else None for r in data]
        if all(isinstance(v, (int, float)) or v is None for v in values):
            values = [float("nan") if v is None else v for v in values]
        wks.from_list(k, values, lname=long_names[k], units=units[k], comments=comments[k])
    return wks, comments


def lt(gl, *cmds):
    """Run LabTalk commands one by one so a rejected command cannot cancel the others."""
    for cmd in cmds:
        try:
            gl.lt_exec(cmd)
        except Exception as exc:      # styling must never abort the build
            log("  (style skipped:", cmd, ")", exc)


def nice_step(lo, hi, max_ticks=7):
    """Smallest 1, 2, 2.5, 5 x 10^k step that gives at most max_ticks major intervals."""
    span = abs(hi - lo)
    if span <= 0:
        return 1
    k = math.floor(math.log10(span / max_ticks))
    for mag in (10 ** k, 10 ** (k + 1), 10 ** (k + 2)):
        for m in (1, 2, 2.5, 5):
            if span / (m * mag) <= max_ticks:
                return m * mag
    return span / max_ticks


def style_layer(gl, xtitle, ytitle, xlim=None, ylim=None, black=True):
    gl.axis("x").title = xtitle
    gl.axis("y").title = ytitle
    if xlim:
        try:
            gl.set_xlim(xlim[0], xlim[1], nice_step(xlim[0], xlim[1]))
        except Exception as exc:
            log("  (xlim skipped)", exc)
    if ylim:
        try:
            gl.set_ylim(ylim[0], ylim[1], nice_step(ylim[0], ylim[1]))
        except Exception as exc:
            log("  (ylim skipped)", exc)
    lt(gl, "layer.x.opposite=1;", "layer.y.opposite=1;",              # boxed axes
           "layer.x.ticks=1;", "layer.y.ticks=1;",                     # ticks inward
           "layer.x.showGrids=0;", "layer.y.showGrids=0;",
           "layer.x.minorTicks=1;", "layer.y.minorTicks=1;",
           "layer.x.label.pt=16;", "layer.y.label.pt=16;",             # tick label size
           "xb.fsize=18;", "yl.fsize=18;")                             # axis title size
    if black:
        lt(gl, "layer.x.color=1;", "layer.y.color=1;", "layer.x.label.color=1;", "layer.y.label.color=1;",
               "xb.color=1;", "yl.color=1;")


def legend_text(gl, txt, corner="top-left"):
    lt(gl, "legend;", f'legend.text$="{txt}";', "legend.fsize=16;", "legend.border.type=0;", "legend.background=0;")
    dx, dy = "(layer.x.to-layer.x.from)", "(layer.y.to-layer.y.from)"
    x = f"layer.x.from+0.04*{dx}+0.5*legend.dx" if "left" in corner else f"layer.x.to-0.04*{dx}-0.5*legend.dx"
    y = f"layer.y.to-0.03*{dy}-0.5*legend.dy" if "top" in corner else f"layer.y.from+0.03*{dy}+0.5*legend.dy"
    lt(gl, f"legend.x={x};", f"legend.y={y};")


def legend_per_cycle(gl, cycles, corner="top-left", title=None):
    """One legend entry per cycle in two columns (plots are charge, discharge pairs, so every other plot)."""
    entries = [f"\\l({2 * i + 1}) Cycle {c}" for i, c in enumerate(cycles)]
    if len(entries) > 4:
        half = (len(entries) + 1) // 2
        left, right = entries[:half], entries[half:]
        lines = [l + ("%(TAB)" + r if r else "") for l, r in zip(left, right + [""] * (len(left) - len(right)))]
    else:
        lines = entries
    if title:
        lines = [title] + lines
    legend_text(gl, "%(CRLF)".join(lines), corner)


def plot_props(p, color=None, **props):
    """Plot properties by their documented LabTalk names: symbol.kind, symbol.interior, symbol.size, line.width."""
    if color:
        try:
            p.color = color
        except Exception:
            pass
    for k, v in props.items():
        try:
            p.set_int(k, v)
        except Exception as exc:
            log("  (plot property skipped:", k, ")", exc)


graph_counts = []


def report_graph(page, name, created, expected):
    status = "built" if created and created == expected else "partial" if created else "failed"
    graph_counts.append((created, expected))
    log(f"{name}: {created}/{expected} curves created ({status}).")
    if not created and page is not None:
        try:
            if hasattr(page, "destroy"):
                page.destroy()
            else:
                op.lt_exec(f"win -cd {page.name};")
        except Exception as exc:
            log("Could not close empty graph:", name, exc)


def legacy_graphs():
    cycles, ckeys = load_table("cycles", os.path.join(HERE, "cycles.csv"))
    branches, _ = load_table("branches", os.path.join(HERE, "branches.csv"))
    rests, _ = load_table("rests", os.path.join(HERE, "rests.csv"))
    curves, _ = load_table("curves", os.path.join(HERE, "curves_potential_capacity_wide.csv"))
    dqde, _ = load_table("dqde", os.path.join(HERE, "dqde_wide.csv"))
    overview, _ = load_table("overview", os.path.join(HERE, "overview_time.csv"))


    def col(name):
        return ckeys.index(name)


    colors = ["#%02x%02x%02x" % tuple(int(255 * v) for v in rgb) for rgb in spec["colors_blue_ramp"]]

    sel = spec["selected_cycles"]
    emin, emax = spec["potential_min"], spec["potential_max"]
    epad = 0.05 * (emax - emin)

    def draw_cycle_curves(gl, sheet, plot):
        styles = spec.get("cycle_curve_styles", {}).get(plot, [])
        markers = {"o": 2, "s": 1, "^": 3, "v": 4, "D": 5, "*": 18, "x": 7, "+": 6}
        expected = created = 0
        for k in range(0, sheet.cols, 2):
            style = styles[k // 2] if k // 2 < len(styles) else {}
            marker = markers.get(style.get("marker"), 0)
            line = style.get("origin_line", 0)
            if line is None and not marker:
                continue
            color = style.get("color") or colors[(k // 4) % len(colors)]
            kind = "s" if line is None else "y" if marker else "l"
            expected += 1
            curve = gl.add_plot(sheet, coly=k + 1, colx=k, type=kind)
            if curve is None:
                continue
            created += 1
            props = {"line.width": round(style.get("width", 1) * 2), "line.style": line or 0}
            if marker:
                props.update({"symbol.kind": marker, "symbol.size": round(style.get("size", 3)),
                              "symbol.interior": 0 if style.get("filled", True) else 1})
            plot_props(curve, color=color, **props)
            if style.get("opacity", 1) < 1:
                curve.transparency = round(100 * (1 - style["opacity"]))
            if style.get("visible") is False:
                lt(gl, f"set %({created}) -s 0;")
        return created, expected

    # Graph 1: potential vs capacity, one XY pair per branch, cycles in blue shades
    g1 = op.new_graph(template="line", lname="Potential_capacity")
    gl = g1[0]
    profiles_count = draw_cycle_curves(gl, curves, "profiles")
    gl.rescale()
    style_layer(gl, spec["capacity_label"] + " (" + spec["capacity_unit_title"] + ")", spec["potential_label_title"],
                xlim=(-0.03 * spec["capacity_max"], 1.05 * spec["capacity_max"]), ylim=(emin - epad, emax + 0.35 * (emax - emin)))
    legend_per_cycle(gl, sel, "top-left")

    # Graph 2: capacity and coulombic efficiency vs cycle number (double Y)
    key_d, key_c = "discharge_plotted", "charge_plotted"      # on the basis the axis title names
    g2 = op.new_graph(template="DoubleY", lname="Capacity_efficiency")
    l1, l2 = g2[0], g2[1]
    pc_ = l1.add_plot(cycles, coly=col(key_c), colx=col("cycle"), type="s"); plot_props(pc_, "#56B4E9", **{"symbol.kind": 5, "symbol.interior": 1, "symbol.size": 5})   # charge: light-blue diamond
    pd_ = l1.add_plot(cycles, coly=col(key_d), colx=col("cycle"), type="s"); plot_props(pd_, "#0072B2", **{"symbol.kind": 2, "symbol.interior": 1, "symbol.size": 5})   # discharge: blue circle
    pe_ = l2.add_plot(cycles, coly=col("coulombic_efficiency_pct"), colx=col("cycle"), type="s"); plot_props(pe_, "#000000", **{"symbol.kind": 3, "symbol.interior": 1, "symbol.size": 5})
    l1.rescale(); l2.rescale()
    qmax = max((v for v in cycles.to_list(col(key_c)) + cycles.to_list(col(key_d)) if isinstance(v, (int, float)) and not math.isnan(v)), default=1.0)
    style_layer(l1, "Cycle number", spec["capacity_label"] + " (" + spec["capacity_unit_title"] + ")", xlim=(0, spec["n_cycles"] + 1), ylim=(0, qmax * 1.4))
    style_layer(l2, "Cycle number", "Coulombic efficiency (%)", xlim=(0, spec["n_cycles"] + 1),
                ylim=tuple(spec["ce_ylim"]))      # contains every value, as in the exported figure
    legend_text(l1, "\\l(1) Charge%(CRLF)\\l(2) Discharge%(CRLF)\\l(2.1) Coulombic efficiency", "bottom-right")

    # Graph 3: dQ/dE with potential on the vertical axis
    g3 = op.new_graph(template="line", lname="dQdE")
    gl = g3[0]
    differential_count = draw_cycle_curves(gl, dqde, "differential")
    gl.rescale()
    xl = 1.1 if spec["dqde_units"] == "a.u." else None
    rows = ((len(sel) + 1) // 2 if len(sel) > 4 else len(sel)) + 1
    frac_bottom = rows * 0.068 + 0.03
    frac_top = 0.16
    total = (emax - emin) / (1 - frac_bottom - frac_top)
    style_layer(gl, "d\\i(Q)/d\\i(E) (" + spec["dqde_units"] + ")", spec["potential_label_title"],
                xlim=(-xl, xl) if xl else None, ylim=(emin - frac_bottom * total, emax + frac_top * total))
    legend_per_cycle(gl, sel, "bottom-left")
    lt(gl, "draw -n zline -l -v 0;", "zline.color=color(190,190,190);")      # grey line at dQ/dE = 0
    ya = emax + 0.05 * total                                                  # arrows just above the data
    yl_ = emax + 0.10 * total                                                 # labels above the arrows, inside the frame
    xa = xl if xl else 1.0
    lt(gl, 'label -s -n lblD Discharge;', f"lblD.x={-0.5 * xa};", f"lblD.y={yl_};", "lblD.fsize=16;",
           'label -s -n lblC Charge;', f"lblC.x={0.5 * xa};", f"lblC.y={yl_};", "lblC.fsize=16;",
           f"draw -n arrD -la {{{-0.05 * xa}, {ya}, {-0.95 * xa}, {ya}}};",
           f"draw -n arrC -la {{{0.05 * xa}, {ya}, {0.95 * xa}, {ya}}};")

    # Graph 4: average potentials and hysteresis (double Y)
    g4 = op.new_graph(template="DoubleY", lname="Average_voltage")
    l1, l2 = g4[0], g4[1]
    p1 = l1.add_plot(cycles, coly=col("average_charge_voltage_V"), colx=col("cycle"), type="s"); plot_props(p1, "#D55E00", **{"symbol.kind": 3, "symbol.interior": 1, "symbol.size": 5})
    p2 = l1.add_plot(cycles, coly=col("average_discharge_voltage_V"), colx=col("cycle"), type="s"); plot_props(p2, "#0072B2", **{"symbol.kind": 4, "symbol.interior": 1, "symbol.size": 5})
    p3 = l2.add_plot(cycles, coly=col("average_voltage_hysteresis_V"), colx=col("cycle"), type="s"); plot_props(p3, "#000000", **{"symbol.kind": 1, "symbol.interior": 1, "symbol.size": 4})
    l1.rescale(); l2.rescale()
    vc = [v for v in cycles.to_list(col("average_charge_voltage_V")) if isinstance(v, (int, float)) and not math.isnan(v)]
    vd = [v for v in cycles.to_list(col("average_discharge_voltage_V")) if isinstance(v, (int, float)) and not math.isnan(v)]
    span = max(vc) - min(vd)
    style_layer(l1, "Cycle number", "Average potential (V)", xlim=(0, spec["n_cycles"] + 1), ylim=(min(vd) - 0.08 * span, max(vc) + 0.40 * span))
    style_layer(l2, "Cycle number", "Average voltage hysteresis, \\g(D)\\i(E) (V)", xlim=(0, spec["n_cycles"] + 1), ylim=(0, (max(vc) - min(vd)) * 2.2))
    legend_text(l1, "\\l(1) Average charge voltage%(CRLF)\\l(2) Average discharge voltage%(CRLF)\\l(2.1) Hysteresis, \\g(D)\\i(E)", "top-right")

    # Graph 5: overview, potential on the left axis and current on the right
    g5 = op.new_graph(template="DoubleY", lname="Overview_time")
    l1, l2 = g5[0], g5[1]
    plot_props(l1.add_plot(overview, coly=1, colx=0, type="l"), "#0072B2", **{"line.width": 1})
    plot_props(l2.add_plot(overview, coly=2, colx=0, type="l"), "#D55E00", **{"line.width": 1})
    l1.rescale(); l2.rescale()
    style_layer(l1, "Time (h)", spec["potential_label_title"])
    style_layer(l2, "Time (h)", "Current (mA)")
    lt(l1, "label -r legend;")
    lt(l2, "label -r legend;")

    for page, name, count in (
        (g1, "Potential capacity", profiles_count),
        (g2, "Capacity and efficiency", (sum(p is not None for p in (pc_, pd_, pe_)), 3)),
        (g3, "Differential capacity", differential_count),
        (g4, "Average voltage", (sum(p is not None for p in (p1, p2, p3)), 3)),
        (g5, "Overview time", (len(l1.plot_list()) + len(l2.plot_list()), 2)),
    ):
        report_graph(page, name, *count)


def safe_text(value):
    # Keep text inside one LabTalk string literal and disable substitution.
    return str(value).replace('"', "'").replace("%", "％").replace("\r", " ").replace("\n", " ")


def rgb(value):
    if isinstance(value, str) and len(value) == 7 and value[0] == "#":
        return "color(" + ",".join(str(int(value[i:i+2], 16)) for i in (1, 3, 5)) + ")"
    return None


def font(gl, name, style):
    size = style.get("size")
    color = rgb(style.get("color"))
    family = style.get("family")
    if size:
        lt(gl, f"{name}.fsize={size};")
    if color:
        lt(gl, f"{name}.color={color};")
    if family:
        lt(gl, f'{name}.font$="{safe_text(family)}";')
    if style.get("bold") is not None:
        lt(gl, f"{name}.bold={int(style['bold'])};")
    if style.get("italic") is not None:
        lt(gl, f"{name}.italic={int(style['italic'])};")


def configure_axis(gl, dimension, axis, label_object):
    target = gl.axis(dimension)
    target.title = axis["label"] if axis.get("show_title") is not False else ""
    if axis.get("logarithmic") or axis.get("scale") == "log":
        target.scale = "log10"
    limits = axis.get("limits") or (axis.get("low"), axis.get("high"))
    if None not in limits:
        setter = gl.set_xlim if dimension == "x" else gl.set_ylim
        if axis.get("reverse") and limits[0] < limits[1]:
            limits = tuple(reversed(limits))
        step = axis.get("interval")
        setter(*limits, step) if step else setter(*limits)
    if axis.get("direction") == "out":
        lt(gl, f"layer.{dimension}.ticks=2;")
    if axis.get("width"):
        lt(gl, f"layer.{dimension}.width={axis['width']};")
    if axis.get("minor_interval") and axis.get("interval") and axis.get("show_minor") is not False:
        minor = max(0, round(axis["interval"] / axis["minor_interval"]) - 1)
        lt(gl, f"layer.{dimension}.minorTicks={minor};")
    if axis.get("show_labels") is not None:
        lt(gl, f"layer.{dimension}.showLabels={int(axis['show_labels'])};")
    if axis.get("show_major") is False:
        lt(gl, f"layer.{dimension}.ticks=0;")
    if axis.get("show_minor") is False:
        lt(gl, f"layer.{dimension}.minorTicks=0;")
    if axis.get("show_spine") is False:
        lt(gl, f"layer.{dimension}.show=0;")
    if axis.get("tick_style", {}).get("size"):
        lt(gl, f"layer.{dimension}.label.pt={axis['tick_style']['size']};")
    font(gl, label_object, axis.get("text_style", {}))


def add_xy(gl, wks, x, y, kind, error):
    before = len(gl.plot_list())
    if error is not None:
        try:
            gl.add_plot(wks, colx=x, coly=y, type=kind, colyerr=error)
        except TypeError:
            pass  # The older originpro signature does not accept colyerr.
        except Exception as exc:
            log("Y-error insertion failed:", exc)
        plots = gl.plot_list()
        if len(plots) == before:
            # An explicit error range is supported by older originpro versions.
            try:
                gl.add_plot(f"{wks.lt_range(False)}!({x+1},{y+1},{error+1})", type=kind)
            except Exception as exc:
                log("Y-error range insertion failed:", exc)
            plots = gl.plot_list()
        if len(plots) > before:
            return plots[before], before + 1, len(plots) > before + 1

    gl.add_plot(wks, colx=x, coly=y, type=kind)
    plots = gl.plot_list()
    return (plots[before] if len(plots) > before else None), before + 1, False


def custom_graph(graph):
    name = graph["name"]
    markers = {"o": 2, "s": 1, "^": 3, "v": 4, "D": 5, "*": 18, "x": 7, "+": 6}
    lines = {"-": 0, "--": 1, ":": 2, "-.": 3}
    planned = []
    for curve in graph["curves"]:
        style = curve["style"]
        marker = markers.get(style["marker"], 0)
        line = style.get("origin_line", lines.get(style["line"]))
        if line is None and not marker and style.get("draw") != "column":
            continue
        kind = "c" if style.get("draw") == "column" else "y" if marker and line is not None else "s" if marker else "l"
        planned.append((curve, marker, line, kind))

    graph_page = None
    try:
        wks, _ = load_table(name, os.path.join(HERE, graph["worksheet"]))
        wks.cols_axis(graph["designations"])
        if not graph["make_graph"]:
            log(name + ": worksheet exported (data only).")
            return
        if not planned:
            report_graph(None, name, 0, 0)
            return
        template = graph["template"]
        default = "DoubleY" if "right" in graph else "DoubleX" if "top" in graph else "line"
        graph_page = op.new_graph(template=os.path.join(HERE, template) if template else default, lname=name)
        if graph_page is None:
            log("Template unavailable; using a plain graph:", template or default)
            graph_page = op.new_graph(template="line", lname=name)
        if "right" in graph or "top" in graph:
            try:
                second = graph_page[1]
            except (IndexError, TypeError):
                second = graph_page.add_layer(2 if "right" in graph else 3)
        primary = graph_page[0]
    except Exception as exc:
        log("Graph setup failed:", name, exc)
        if graph["make_graph"]:
            report_graph(graph_page, name, 0, len(planned))
        return

    entries, used = [], set()
    created = 0
    for curve, marker, line, kind in planned:
        layer = curve["layer"]
        style = curve["style"]
        uncertainty = curve.get("uncertainty", graph.get("statistics", {}))
        mode = (uncertainty or {}).get("sd", "bars" if uncertainty is not None else "none")
        error = curve.get("error") if mode == "bars" else None
        try:
            gl = graph_page[layer]
            plot, plot_index, error_drawn = add_xy(gl, wks, curve["x"], curve["y"], kind, error)
        except Exception as exc:
            log("Curve failed:", curve["id"], exc)
            continue
        if plot is None:
            log("Curve skipped by Origin:", curve["id"])
            continue
        created += 1
        if error is not None and not error_drawn:
            log("Y error bars could not be confirmed; mean curve and SD worksheet column retained:", curve["id"])
        elif mode == "band" and curve.get("band_segments"):
            log("SD band retained as worksheet data; use the LabTalk export to render it:", curve["id"])
        props = {"symbol.kind": marker, "symbol.size": round(style["size"]),
                 "symbol.interior": 0 if style["filled"] else 1, "symbol.edgewidth": round(style["edge_width"]),
                 "line.width": round(style["width"] * 2), "line.style": line or 0}
        plot_props(plot, style["color"], **props)
        try:
            plot.transparency = round(100 * (1 - style["opacity"]))
        except Exception as exc:
            log("  (plot transparency skipped)", exc)
        if edge := rgb(style.get("edge_color")):
            lt(gl, f"range cyEdge=!{plot_index};", f"set cyEdge -cse {edge};")
        if style.get("visible") is False:
            lt(gl, f"set %({plot_index}) -s 0;")
        if curve["legend_group"] is not None and curve["legend_group"] not in used and style.get("visible", True):
            used.add(curve["legend_group"])
            location = f"{layer + 1}.{plot_index}" if layer else str(plot_index)
            entries.append(rf"\l({location}) " + safe_text(curve["label"]))

    report_graph(graph_page, name, created, len(planned))
    if not created:
        return
    primary.rescale()
    if background := rgb(graph.get("background")):
        lt(primary, f"layer.background={background};")
    if graph.get("grid") is not None:
        lt(primary, f"layer.x.showGrids={int(graph['grid'])};", f"layer.y.showGrids={int(graph['grid'])};")
    configure_axis(primary, "x", graph["x"], "xb")
    configure_axis(primary, "y", graph["y"], "yl")
    if "right" in graph:
        second.rescale()
        configure_axis(second, "x", graph["x"], "xb")
        configure_axis(second, "y", graph["right"], "yr")
    if "top" in graph:
        try:
            configure_axis(second, "x", graph["top"], "xt")
        except Exception as exc:
            log("Origin template does not expose a top layer; conversion retained in the manifest:", exc)
    if graph.get("legend") == "hidden" or not entries:
        lt(primary, "label -r legend;")
    elif entries:
        if graph.get("legend_title"):
            entries.insert(0, safe_text(graph["legend_title"]))
        legend_text(primary, "%(CRLF)".join(entries), graph["legend"].replace("upper", "top"))
        font(primary, "legend", graph["legend_style"])
    if graph["title"]:
        lt(primary, f'label -s -n cyclara_title "{safe_text(graph["title"])}";')
        font(primary, "cyclara_title", graph["title_style"])
    for index, note in enumerate(graph["annotations"]):
        name = f"cyclara_note{index}"
        if note["kind"] == "text":
            lt(primary, f'label -s -n {name} "{safe_text(note["text"])}";',
               f"{name}.x={note['x']};", f"{name}.y={note['y']};")
            font(primary, name, note.get("style", {}))
        elif note["kind"] == "arrow":
            for j, points in enumerate(note["segments"]):
                line = f"{name}_{j}"
                coords = " ".join(f"{value:.12g}" for value in points)
                lt(primary, f"draw -n {line} -w {note['width']} -l {coords};")
                if color := rgb(note.get("color")):
                    lt(primary, f"{line}.color={color};")
                if note.get("origin_line") is not None:
                    lt(primary, f"{line}.style={note['origin_line']};")
            if note.get("text"):
                lt(primary, f'label -s -n {name} "{safe_text(note["text"])}";',
                   f"{name}.x={note['x']};", f"{name}.y={note['y']};")
                font(primary, name, note.get("style", {}))
        elif note["kind"] in {"horizontal", "vertical"} and note.get("line") != "none":
            direction, key = ("h", "y") if note["kind"] == "horizontal" else ("v", "x")
            lt(primary, f"draw -n {name} -l -{direction} {note[key]};")
            lt(primary, f"{name}.width={note.get('width', 1)};",
               f"{name}.style={note.get('origin_line', lines.get(note.get('line'), 1))};")
            if color := rgb(note.get("color")):
                lt(primary, f"{name}.color={color};")
            if note.get("text"):
                x, y = ("layer.x.to", note["y"]) if direction == "h" else (note["x"], "layer.y.to")
                lt(primary, f'label -s -n {name}_label "{safe_text(note["text"])}";',
                   f"{name}_label.x={x};", f"{name}_label.y={y};")
    for index, stage in enumerate(graph["stages"]):
        name = f"cyclara_rate{index}"
        height = "to" if stage["position"] == "top" else "from"
        number = stage["start"] - .5 + (stage["end"] - stage["start"] + 1) * stage.get("label_fraction", .5)
        lt(primary, f'label -s -n {name} "{safe_text(stage["display"])}";',
           f"{name}.x={number};", f"{name}.y=layer.y.{height};")
        if stage["boundaries"]:
            lt(primary, f"draw -n {name}a -l -v {stage['start'] - .5};",
               f"draw -n {name}b -l -v {stage['end'] + .5};")
    for index, (offset, label) in enumerate(graph["waterfall_ticks"]):
        name = f"cyclara_cycle{index}"
        reverse = graph["waterfall"]["vertical"]
        x, y = (offset, "layer.y.from") if reverse else ("layer.x.from", offset)
        lt(primary, f'label -s -n {name} "{safe_text(label)}";', f"{name}.x={x};", f"{name}.y={y};")


if "colors_blue_ramp" in spec and "unavailable_figures" not in spec:
    legacy_graphs()
for table in spec.get("result_tables", []):
    load_table(table["name"], os.path.join(HERE, table["worksheet"]))
for graph in spec.get("graphs", []):
    try:
        custom_graph(graph)
    except Exception as exc:
        log("Graph formatting incomplete:", graph["name"], exc)

if graph_counts:
    built = sum(created > 0 and created == expected for created, expected in graph_counts)
    partial = sum(0 < created < expected for created, expected in graph_counts)
    failed = sum(created == 0 for created, _ in graph_counts)
    log(f"Graphs: {built} built, {partial} partial, {failed} failed.")
    if failed == len(graph_counts):
        message = "No graph curves were created. Project was not saved. See origin_build.log."
        log(message)
        LOG.close()
        raise RuntimeError(message)

try:
    op.lt_exec(f'type "Built by {spec.get("software", "electrochem-toolkit")}";')
except Exception:
    pass
stem = os.path.splitext(os.path.basename(spec["cell"]))[0]
out = os.path.join(HERE, stem + ".opju")
number = 2
while os.path.exists(out):
    out = os.path.join(HERE, f"{stem}_{number}.opju")
    number += 1
if op.save(out) is False:
    log("Origin could not save the project:", out)
    LOG.close()
    raise RuntimeError("Origin could not save the project. See origin_build.log.")
log("saved", out)
LOG.close()
if op.oext:
    op.exit()
'''
