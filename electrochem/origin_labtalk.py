"""Render the existing Origin worksheet/graph specification as standalone LabTalk."""
import csv
import re

from .studio.line_styles import origin_line


def _text(value):
    # Suppress LabTalk string substitution in user text. Generated legend escapes
    # are inserted separately, after escaping the labels.
    text = str(value).replace('"', "'").replace("\r", " ").replace("\n", " ")
    return re.sub(r"%(?=[A-Za-z0-9(])", "％", text).replace("$(", "＄(")



def _headers(path):
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        return tuple(next(reader, []) for _ in range(3))


def _legacy_charts(folder, spec):
    if "colors_blue_ramp" not in spec:
        return
    voltage = spec["potential_label_title"]
    capacity = f"{spec['capacity_label']} ({spec['capacity_unit_title']})"
    colors = ["#%02x%02x%02x" % tuple(int(255*v) for v in rgb) for rgb in spec["colors_blue_ramp"]]

    def chart(name, path, x, y, rows, right=None):
        return {"name": name, "worksheet": path, "x": {"label": x}, "y": {"label": y},
                "curves": rows, "legend": "best", "make_graph": True, **({"right": right} if right else {})}

    def curve(x, y, label, color, layer=0, marker=""):
        return {"x": x, "y": y, "label": label, "legend_group": label, "layer": layer,
                "style": {"color": color, "line": "-", "marker": marker, "width": 1.5}}

    for name, path, xlabel, ylabel, kind in (
        ("Potential vs capacity", "curves_potential_capacity_wide.csv", capacity, voltage, "profiles"),
        ("Differential capacity", "dqde_wide.csv", "dQ/dE", voltage, "differential"),
    ):
        if not (folder / path).is_file():
            continue
        _, units, comments = _headers(folder / path)
        if xlabel == "dQ/dE" and units:
            xlabel += f" ({units[0]})"
        rows = []
        styles = spec.get("cycle_curve_styles", {}).get(kind, [])
        for i in range(0, len(comments)-1, 2):
            label = comments[i].split(",", 1)[0]
            cycle = " ".join(label.split()[:2])
            color = colors[(i // 4) % len(colors)]
            row = curve(i, i+1, cycle, color)
            if i // 2 < len(styles):
                row["style"].update(styles[i // 2])
            rows.append(row)
        yield chart(name, path, xlabel, ylabel, rows)

    path = "cycles.csv"
    if (folder / path).is_file():
        _, _, keys = _headers(folder / path)
        if "cycle" in keys:
            for name, ylabel, right, definitions in (
                ("Capacity and efficiency", capacity, {"label": "Coulombic efficiency (%)", "limits": spec["ce_ylim"]},
                 [("charge_plotted", "Charge", "#56B4E9", 0, "D"),
                  ("discharge_plotted", "Discharge", "#0072B2", 0, "o"),
                  ("coulombic_efficiency_pct", "Efficiency", "#000000", 1, "^")]),
                ("Polarisation", "Average potential (V)", {"label": "Average voltage hysteresis (V)"},
                 [("average_charge_voltage_V", "Charge", "#D55E00", 0, "^"),
                  ("average_discharge_voltage_V", "Discharge", "#0072B2", 0, "v"),
                  ("average_voltage_hysteresis_V", "Hysteresis", "#000000", 1, "s")]),
            ):
                rows = [curve(keys.index("cycle"), keys.index(key), label, color, layer, marker)
                        for key, label, color, layer, marker in definitions if key in keys]
                for row in rows:
                    row["style"]["line"] = "none"
                    row["style"]["filled"] = row["label"] != "Charge"
                if any(row["layer"] for row in rows) and any(not row["layer"] for row in rows):
                    yield chart(name, path, "Cycle", ylabel, rows, right)

    if (folder / "overview_time.csv").is_file():
        yield chart("Overview", "overview_time.csv", "Time (h)", voltage,
                    [curve(0, 1, "Potential", "#0072B2"), curve(0, 2, "Current", "#D55E00", 1)],
                    {"label": "Current (mA)"})


def _color(hex_color):
    return "color(" + ",".join(str(int(hex_color[i:i + 2], 16)) for i in (1, 3, 5)) + ")"


def _font(name, style, *, ticks=False):
    family = style.get("family")
    aliases = {"sans-serif": "Arial", "serif": "Times New Roman", "monospace": "Courier New"}
    if family:
        yield f'{name}.font=font("{_text(aliases.get(family, family))}");'
    if style.get("size"):
        yield f"{name}.{'pt' if ticks else 'fsize'}={style['size']};"
    if style.get("color"):
        yield f"{name}.color={_color(style['color'])};"
    if style.get("bold") is not None:
        yield f"{name}.bold={int(style['bold'])};"
    if not ticks and style.get("italic") is not None:
        yield f"{name}.italic={int(style['italic'])};"


def _axis(dimension, side, config, *, opposite=False):
    second = side in {"xt", "yr"}
    scale = f"layer.{dimension}"
    axis = scale + ("2" if second else "")
    title = config.get("label", "") if config.get("show_title") is not False else ""
    yield f'label -{side} "{_text(title)}";'
    if title:
        yield from _font(side, config.get("text_style", {}))
    logarithmic = config.get("scale") == "log" or config.get("logarithmic")
    yield f"{scale}.type={2 if logarithmic else 1};"
    limits = config.get("limits")
    if limits is None and config.get("low") is not None and config.get("high") is not None:
        limits = config["low"], config["high"]
        if config.get("reverse"):
            limits = limits[::-1]
    if limits:
        lo, hi = limits
        yield f"{scale}.reverse={int(lo > hi)};"
        yield f"{scale}.from={min(lo, hi):.12g}; {scale}.to={max(lo, hi):.12g}; {scale}.rescale=1;"
    elif config.get("reverse"):
        yield f"{scale}.reverse=1;"
    interval = config.get("interval")
    if interval and not logarithmic:
        yield f"{scale}.inc={interval:.12g};"
    if config.get("show_minor") is False:
        yield f"{scale}.minorTicks=0;"
    elif interval and (minor := config.get("minor_interval")) and not logarithmic:
        yield f"{scale}.minorTicks={max(0, round(interval / minor) - 1)};"
    if "direction" in config or "show_major" in config or "show_minor" in config:
        major = {"in": 1, "out": 2, "inout": 3}.get(config.get("direction"), 1)
        ticks = (major if config.get("show_major") is not False else 0)
        minor = config.get("show_minor")
        if minor or minor is None and config.get("minor"):
            ticks += 4 * major
        yield f"{axis}.ticks={ticks};"
    for key, prop in (("axis_width", "thickness"), ("major_width", "tickthickness"), ("minor_width", "mtickthickness"),
                      ("length", "ticklength"), ("minor_length", "mticklength")):
        value = config.get(key, config.get("width") if key in {"axis_width", "major_width"} else None)
        if value is not None:
            yield f"{axis}.{prop}={value:.12g};"
    if config.get("line_color"):
        yield f"{axis}.color={_color(config['line_color'])};"
    axis_bit, other_bit = (2, 1) if second else (1, 2)
    show = axis_bit if config.get("show_spine") is not False else 0
    outer = other_bit if config.get("show_opposite", opposite) else 0
    yield f"{scale}.showAxes={show | outer}; {scale}.showLabels={axis_bit if config.get('show_labels') is not False else 0};"
    if config.get("scientific"):
        yield f"{axis}.label.numFormat=2;"
    if config.get("precision") is not None:
        yield f"{axis}.label.decPlaces={config['precision']};"
    yield from _font(f"{axis}.label", config.get("tick_style", {}), ticks=True)


_MARKERS = {"o": 2, "s": 1, "^": 3, "v": 4, "D": 5, "d": 5, "*": 18, "x": 7, "+": 6, "h": 17}


def _curve_plot(curve):
    style = curve["style"]
    marker = _MARKERS.get(style.get("marker"), 0)
    line = origin_line(style.get("line", "-"))
    if style.get("draw") == "column":
        return 203, marker, line
    return (201 if marker and line is None else 202 if marker else 200), marker, line


def _style_plot(plot, layer, index, style, code, marker, line, *, error_only=False):
    yield f"range {plot}=[%(cyGraph$)]{layer}!$({index});"
    yield f"set {plot} -c {_color(style['color'])};"
    if code == 203:
        yield f"set {plot} -pfb {_color(style['color'])};"
        yield f"set {plot} -pbc {_color(style.get('edge_color') or style['color'])};"
    elif error_only:
        yield f"set {plot} -k 0;"
    else:
        if line is not None and code != 201:
            yield f"set {plot} -l 1; set {plot} -d {line}; set {plot} -w {round(500 * style.get('width', 1.5))};"
        if marker:
            yield f"set {plot} -k {marker}; set {plot} -kf {0 if style.get('filled', True) else 1};"
            yield f"set {plot} -z {style.get('size', 5):.12g};"
            if style.get("edge_color"):
                yield f"set {plot} -cse {_color(style['edge_color'])};"
            if style.get("edge_width") is not None:
                yield f"set {plot} -kh {style['edge_width']:.12g};"
            if style.get("fill_color"):
                yield f"set {plot} -csf {_color(style['fill_color'])};"
            if code == 202 and style.get("every", 1) > 1:
                yield f"set {plot} -skip {style['every']};"
            yield f"set {plot} -paas 1;"
    yield f"layer.plot$({index}).transparency={round(100 * (1 - style.get('opacity', 1)))};"


def _format_layer(layer, bounds, background=None):
    yield f"layer -s {layer};"
    if bounds:
        x, y, w, h = bounds
        yield f"layer.unit=1; layer {100*w:.8g} {100*h:.8g} {100*x:.8g} {100*(1-y-h):.8g};"
        yield "layer -f1;"
    if background:
        yield f"layer.color={_color(background)};"


def _note(name, text, location, style):
    yield f'label -s {location} -n {name} "{_text(text)}";'
    yield from _font(name, style)


def _annotations(graph, notes):
    for i, note in enumerate(notes):
        name = f"cyNote{i}"
        if note["kind"] == "text":
            yield from _note(name, note["text"], f"-a {note['x']} {note['y']}", note.get("style", {}))
        elif note["kind"] in {"horizontal", "vertical"} and (stroke := origin_line(note.get("line", "--"))) is not None:
            side, coord = ("h", "y") if note["kind"] == "horizontal" else ("v", "x")
            yield f"draw -n {name} -a 2 -d {stroke} -w {note['width']} -l -{side} {note[coord]};"
            if note.get("color"):
                yield f"{name}.color={_color(note['color'])};"
            if note.get("text"):
                x, y = ("layer.x.to", note["y"]) if side == "h" else (note["x"], "layer.y.to")
                yield from _note(name + "Text", note["text"], f"-a $({x}) $({y})", note.get("style", {}))
    for i, stage in enumerate(graph.get("stages", [])):
        name = f"cyStage{i}"
        start, end = stage["start"] - .5, stage["end"] + .5
        pos = start + (end - start) * stage.get("label_fraction", .5)
        y = "to" if stage["position"] == "top" else "from"
        yield from _note(name, stage["display"], f"-a {pos} $(layer.y.{y})", {})
        if stage["boundaries"]:
            yield f"draw -n {name}a -l -v {start}; draw -n {name}b -l -v {end};"
    for i, (offset, label) in enumerate(graph.get("waterfall_ticks") or ()):
        x, y = (offset, "$(layer.y.from)") if graph["waterfall"]["vertical"] else ("$(layer.x.from)", offset)
        yield from _note(f"cyCycle{i}", label, f"-a {x} {y}", {})


def _legend(graph, entries):
    yield "label -r legend;"
    if graph.get("legend") == "hidden" or not entries:
        return
    if graph.get("legend_title"):
        entries = [_text(graph["legend_title"]), *entries]
    text = "%(CRLF)".join(entries)
    if graph.get("legend_anchor") and graph.get("bounds"):
        left, top = graph["legend_anchor"]
        x, y, w, h = graph["bounds"]
        loc = (100 * (left - x) / w, 100 * (y + h - top) / h)
    else:
        loc = {"upper right": (64, 5), "lower left": (5, 75), "lower right": (64, 75)}.get(
            graph.get("legend"), (5, 5))
    yield f'label -s -p {loc[0]:.8g} {loc[1]:.8g} -n legend "{text}";'
    yield from _font("legend", graph.get("legend_style", {}))
    if graph.get("legend_columns", 1) > 1:
        yield f'label -al {graph["legend_columns"]};'


def _plot_page(page, graphs, sheets, number):
    graphs = [g for g in graphs if g["make_graph"] and any(
        c["style"].get("visible", True) or c.get("uncertainty") for c in g["curves"])]
    if not graphs:
        return
    yield f'type "Cyclara: building {_text(page["name"])}";'
    yield "win -t plot line;"
    yield "cyGraph$=page.name$;"
    yield f'page.label$="{_text(page["name"])}"; page.title=1;'
    if page.get("width_mm"):
        yield f"page.width={page['width_mm']/25.4:.12g}*page.resx; page.height={page['height_mm']/25.4:.12g}*page.resy;"
    if "background" in page:
        color = _color(page["background"]) if page["background"] else "0"
        yield f"page.basecolor={color};"
    yield "page.connect=0;"
    frames = []
    next_layer = 1
    for primary, graph in enumerate(graphs):
        if primary:
            yield "layer -n;"
            next_layer += 1
        layer = next_layer
        if "right" in graph:
            yield f"layer -s {layer}; layer -n Y;"
            next_layer += 1
        if "top" in graph:
            yield f"layer -s {layer}; layer -n X;"
            next_layer += 1
        frames.append((graph, layer))
        yield from _format_layer(layer, graph.get("bounds"), graph.get("background"))
        if "right" in graph:
            yield from _format_layer(layer + 1, graph.get("bounds"))
            yield f"layer.link={layer}; layer.color=0;"
        if "top" in graph:
            top = layer + 1 + ("right" in graph)
            yield from _format_layer(top, graph.get("bounds"))
            yield "layer.link=0; layer.color=0;"

    count_plots = 0

    def insert(sheet, layer, columns, code, segment=None):
        nonlocal count_plots
        count_plots += 1
        name = f"cyP{number}_{count_plots}"
        index = name + "Index"
        # An attached Y-error plot can also consume a plot index. Read the
        # layer's count before every insertion instead of assuming +1 per XY.
        yield f"layer -s {layer}; layer -c; int {index}=count+1;"
        colrange = f"[{segment[0]}:{segment[1]}]" if segment else ""
        arg = ",".join(f"{col+1}{colrange}" for col in columns)
        yield f"plotxy iy:=%({sheet})({arg}) plot:={code} rescale:=0 legend:=0 ogl:=[%(cyGraph$)]{layer}!;"
        yield f"win -a %(cyGraph$); layer -s {layer}; layer -c;"
        yield f'if (count < {index}) {{ type "Cyclara: could not create plot {count_plots}."; return 0; }};'
        return name, index

    bands, styles, legends = [], [], []
    for graph, layer in frames:
        entries, groups, first_band = [], set(), {}
        sheet = sheets[graph["worksheet"]]
        for j, curve in enumerate(graph["curves"]):
            band = curve.get("uncertainty") or {}
            if band.get("sd") != "band":
                continue
            level = layer + curve["layer"]
            for segment in curve.get("band_segments", []):
                high = yield from insert(sheet, level, (curve["x"], curve["band_high"]), 200, segment)
                low = yield from insert(sheet, level, (curve["x"], curve["band_low"]), 200, segment)
                bands.append((level, high, low, band))
                first_band.setdefault(j, high)
        for j, curve in enumerate(graph["curves"]):
            stroke, level = curve["style"], layer + curve["layer"]
            uncertainty = curve.get("uncertainty") or {}
            ref = first_band.get(j)
            show = stroke.get("visible", True)
            bars = "error" in curve and uncertainty.get("sd") == "bars"
            code, marker, line = _curve_plot(curve)
            if (show and (marker or line is not None or code == 203)) or bars:
                columns = [curve["x"], curve["y"]]
                if bars:
                    columns.append(curve["error"])
                ref = yield from insert(sheet, level, columns, code if show else 201)
                styles.append((level, ref, stroke, code if show else 201, marker, line, not show))
            key = curve["legend_group"]
            if ref is not None and key is not None and key not in groups:
                groups.add(key)
                _, index = ref
                label = _text(curve["label"])
                entries.append((curve.get("legend_order", 0), (label, stroke["color"], marker, line, stroke.get("filled")),
                                rf"\l({level}.$({index})) " + label))
        legends.append(sorted(entries, key=lambda entry: entry[0]))

    # The template must finish generating plots and rescaling before the style pass.
    for level in range(1, next_layer + 1):
        yield f"layer -s {level}; layer -c; if (count > 1) {{ layer -gu; }}; if (count > 0) {{ layer -a; }};"
    for level, (plot, index), (low, low_index), band in bands:
        yield f"layer -s {level};"
        edge = {"color": band["color"], "width": .6 if band["boundaries"] else 0}
        yield from _style_plot(plot, level, index, edge, 200, 0, 0)
        yield from _style_plot(low, level, low_index, edge, 200, 0, 0)
        if not band["boundaries"]:
            yield f"layer.plot$({low_index}).transparency=100;"
        yield f"set {plot} -pf 1; set {plot} -pfv 8; set {plot} -lfp 0; set {plot} -pfn 1;"
        yield f"set {plot} -pfb {_color(band['color'])}; set {plot} -paaf 1;"
        yield f"layer.plot$({index}).transparency={round(100 * (1 - band['opacity']))};"
    for level, (plot, index), stroke, code, marker, line, error_only in styles:
        yield f"layer -s {level};"
        yield from _style_plot(plot, level, index, stroke, code, marker, line, error_only=error_only)
    for (graph, layer), entries in zip(frames, legends):
        yield f"layer -s {layer};"
        if graph.get("grid") is not None:
            value = int(graph["grid"])
            yield f"layer.x.showGrids={value}; layer.y.showGrids={value};"
        frame = graph.get("frame") == "full"
        yield from _axis("x", "xb", graph["x"], opposite=frame and "top" not in graph)
        yield from _axis("y", "yl", graph["y"], opposite=frame and "right" not in graph)
        if graph.get("title"):
            yield from _note("cyTitle", graph["title"], "-p 45 -6", graph.get("title_style", {}))
        if graph.get("panel_label"):
            yield from _note("cyPanel", graph["panel_label"], "-p 0 -6", graph.get("panel_label_style", {}))
        if page.get("shared_legend"):
            yield "label -r legend;"
        else:
            yield from _legend(graph, [entry for _, _, entry in entries])
        yield from _annotations(graph, graph.get("annotations", []))
        if "right" in graph:
            yield f"layer -s {layer+1}; layer.x.showAxes=0; layer.x.showLabels=0;"
            yield 'label -xb "";'
            yield f"layer.x.from=layer{layer}.x.from; layer.x.to=layer{layer}.x.to;"
            yield from _axis("y", "yr", graph["right"])
            yield "label -r legend;"
            yield from _annotations({}, graph.get("right_annotations", []))
        if "top" in graph:
            top = graph["top"]
            yield f"layer -s {layer+1+('right' in graph)}; layer.y.showAxes=0; layer.y.showLabels=0;"
            yield 'label -yl "";'
            yield from _axis("x", "xt", top)
            if not top.get("limits"):
                slope, intercept = top["slope"], top["intercept"]
                yield f"cyEnd=layer{layer}.x.from*({slope})+({intercept});"
                yield f"layer.x.to=layer{layer}.x.to*({slope})+({intercept}); layer.x.from=cyEnd;"
            yield "label -r legend;"
    if page.get("shared_legend"):
        yield "layer -s 1;"
        entries = {}
        for _, key, text in sorted((entry for group in legends for entry in group), key=lambda entry: entry[0]):
            entries.setdefault(key, text)
        yield from _legend(graphs[0], list(entries.values()))
    if page.get("title"):
        yield "layer -s 1;"
        yield from _note("cyPageTitle", page["title"]["text"], "-p 45 -14", page["title"])
    yield "layer -s 1;"


def write(folder, spec):
    """Use the same CSV indices, units and graph metadata as the Python builder."""
    # A publication page supersedes template graphs from the accompanying
    # analysis export. Its legacy worksheets are still available below.
    legacy = () if spec.get("pages") else _legacy_charts(folder, spec)
    graphs = [*legacy, *spec.get("graphs", [])]
    tables = {g["worksheet"]: g for g in graphs}
    for entry in spec.get("result_tables", []):
        tables[entry["worksheet"]] = entry
    for filename in ("overview_time.csv", "cycles.csv", "branches.csv", "rests.csv",
                     "curves_potential_capacity_wide.csv", "dqde_wide.csv", "dqde_peaks.csv", "dqde_pairs.csv"):
        if (folder / filename).is_file():
            tables.setdefault(filename, {"name": (folder / filename).stem.replace("_", " ")})
    lines = ["[Main]", "// Cyclara Origin export. Run in Origin with the CSV folder as argument 1.",
             'if (macro.narg < 1) { type "Pass the CSV folder as argument 1."; return 0; };',
             'string cyRoot$="%1";', 'string cyFile$, cyGraph$;', 'double cyEnd;',
             'type "Cyclara: importing worksheets.";']
    sheets = {}
    for i, (filename, table) in enumerate(tables.items(), 1):
        names, units, comments = _headers(folder / filename)
        if not names:
            continue
        sheet = sheets[filename] = f"cySheet{i}"
        lines.extend(("", f'// Worksheet: {filename}', f'cyFile$=cyRoot$+"{filename}";',
                      f'if (exist(cyFile$) < 0) {{ type "Cyclara: cannot find {filename}. Check the CSV folder argument."; return 0; }};',
                      f'newbook name:="{_text(table["name"])}" option:=lname sheet:=1 chkname:=0;',
                      'impASC fname:=cyFile$ options.FirstMode:=0 options.sparklines:=0 options.FileStruct.DataStruct:=1 '
                      'options.FileStruct.Delimiter:=1 options.FileStruct.NumSep:=1 options.Hdr.MainHdrLns:=3 '
                      'options.Hdr.AutoSubHdr:=0 options.Hdr.SubHdrLns:=0 options.Names.AutoNames:=0 '
                      'options.Names.FNameToSht:=0 options.Names.FNameToBk:=0;',
                      f"range {sheet}=!;"))
        designation = list(table.get("designations", "n"*len(names)))
        for graph in graphs:
            if graph["worksheet"] == filename and "designations" not in graph:
                for curve in graph["curves"]:
                    designation[curve["x"]] = "x"
                    designation[curve["y"]] = "y"
        # A third range in plotxy needs a Y-error designation only for error bars.
        for curve in table.get("curves", []):
            if "error" in curve and (curve.get("uncertainty") or {}).get("sd") == "bars":
                designation[curve["error"]] = "e"
        for j, (name, unit, comment, axis) in enumerate(zip(names, units, comments, designation), 1):
            prefix = f"wks.col{j}"
            lines.extend((f'{prefix}.lname$="{_text(name)}"; {prefix}.unit$="{_text(unit)}";',
                          f'{prefix}.comment$="{_text(comment)}"; {prefix}.type={dict(x=4, y=1, e=3, n=2)[axis]};'))
    pages = list(spec.get("pages", []))
    arranged = {name for page in pages for name in page["graphs"]}
    by_sheet = {graph["worksheet"]: graph for graph in graphs}
    # Multiple legacy graphs may share one table. Retain their independent views.
    plan = [({"name": graph["name"]}, [graph]) for graph in graphs if graph["worksheet"] not in arranged]
    plan.extend((page, [by_sheet[name] for name in page["graphs"]]) for page in pages)
    for i, (page, charts) in enumerate(plan, 1):
        lines.extend(_plot_page(page, [graph for graph in charts if graph["worksheet"] in sheets], sheets, i))
    lines.append('type "Cyclara import finished. Use File > Save Project As to save the editable project.";')
    (folder / "build_origin_project.ogs").write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    directory = folder.resolve().as_posix().rstrip("/") + "/"
    command = f'run.section("{directory}build_origin_project.ogs", Main, "{directory}");'
    (folder / "RUN_IN_ORIGIN.txt").write_text(
        command + "\n\nPaste the command into Origin’s Script Window and press Enter. "
        "If you move the package, replace both folder paths with its new location. Keep the trailing slash.\n",
        encoding="utf-8-sig")
