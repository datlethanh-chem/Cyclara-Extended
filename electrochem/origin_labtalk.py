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
                if any(row["layer"] for row in rows) and any(not row["layer"] for row in rows):
                    yield chart(name, path, "Cycle", ylabel, rows, right)

    if (folder / "overview_time.csv").is_file():
        yield chart("Overview", "overview_time.csv", "Time (h)", voltage,
                    [curve(0, 1, "Potential", "#0072B2"), curve(0, 2, "Current", "#D55E00", 1)],
                    {"label": "Current (mA)"})


def _axis(dimension, side, config):
    prefix = f"layer.{dimension}"
    title = config.get("label", "") if config.get("show_title") is not False else ""
    yield f'label -{side} "{_text(title)}";'
    if config.get("logarithmic"):
        yield f"{prefix}.type=2;"
    limits = config.get("limits")
    if limits is None and config.get("low") is not None and config.get("high") is not None:
        limits = config["low"], config["high"]
    if limits:
        lo, hi = limits
        if config.get("reverse"):
            lo, hi = max(lo, hi), min(lo, hi)
        yield f"{prefix}.from={lo}; {prefix}.to={hi};"
    elif config.get("reverse") and side != "xt":
        yield f"cyEnd={prefix}.to; {prefix}.to={prefix}.from; {prefix}.from=cyEnd;"
    interval = config.get("interval")
    if interval:
        yield f"{prefix}.inc={interval};"
    if config.get("show_minor") is False:
        yield f"{prefix}.minorticks=0;"
    elif interval and (minor := config.get("minor_interval")):
        yield f"{prefix}.minorticks={max(0, round(interval / minor) - 1)};"


def _color(hex_color):
    return "color(" + ",".join(str(int(hex_color[i:i+2], 16)) for i in (1, 3, 5)) + ")"


def _plot(graph, sheet):
    # The worksheet retains every requested column. Only visible curves enter the graph.
    markers = {"o": 2, "s": 1, "^": 3, "v": 4, "D": 5, "*": 18, "x": 7, "+": 6, "h": 17}
    curves = sorted((c for c in graph["curves"] if c["style"].get("visible", True)
                     and (c["style"].get("line") != "none" or c["style"].get("marker") in markers
                          or c["style"].get("draw") == "column")), key=lambda c: c["layer"])
    if not graph["make_graph"] or not curves:
        return
    axes = [graph["y"], graph["right"]] if "right" in graph else [graph["y"]]
    template = "DoubleY" if "right" in graph else "DoubleX" if "top" in graph else "line"
    entries, groups, counts = [], set(), [0, 0]
    yield f'// {_text(graph["name"])}'
    for i, curve in enumerate(curves):
        style, layer = curve["style"], curve["layer"] + 1
        marker = markers.get(style.get("marker"), 0)
        line = origin_line(style.get("line", "-"))
        code = 201 if marker and line is None else 202 if marker else 200
        if style.get("draw") == "column":
            code = 203
        cols = [curve["x"]+1, curve["y"]+1]
        if "error" in curve and graph.get("statistics", {}).get("sd") != "none":
            # Origin renders SD as error bars. The original band bounds remain in the worksheet.
            cols.append(curve["error"]+1)
        target = f"[<new template:={template}>]{layer}!" if i == 0 and layer > 1 else (
            f"[<new template:={template}>]" if i == 0 else f"[%(cyGraph$)]{layer}!")
        yield f'plotxy iy:=%({sheet})({",".join(map(str, cols))}) plot:={code} ogl:={target};'
        if i == 0:
            yield 'cyGraph$=%H;'
            yield f'page.label$="{_text(graph["name"])}"; page.title=1;'
        yield f'layer -s {layer};'
        yield f'set %C -c {_color(style.get("color", "#0072B2"))};'
        if line is not None:
            yield f'set %C -d {line}; set %C -w {round(500 * style.get("width", 1.5))};'
        if marker and code in (201, 202):
            yield f'set %C -k {marker}; set %C -kf {0 if style.get("filled", True) else 1};'
            yield f'set %C -z {style.get("size", 5)};'
        counts[layer-1] += 1
        if style.get("opacity", 1) < 1:
            yield f'layer.plot{counts[layer-1]}.transparency={round(100 * (1 - style["opacity"]))};'
        group = curve["legend_group"]
        if group not in groups:
            groups.add(group)
            index = f"{layer}.{counts[layer-1]}" if layer > 1 else str(counts[0])
            entries.append(rf'\l({index}) ' + _text(curve["label"]))
    for layer, axis in enumerate(axes, 1):
        yield f'layer -s {layer}; layer -a;'
        yield from _axis("y", "yl" if layer == 1 else "yr", axis)
        if layer == 1:
            yield from _axis("x", "xb", graph["x"])
        elif counts[0]:
            yield "layer.x.from=layer1.x.from; layer.x.to=layer1.x.to;"
    if "top" in graph:
        top = graph["top"]
        yield "layer -s 2;"
        yield from _axis("x", "xt", top)
        if not top.get("limits"):
            slope, intercept = top["slope"], top["intercept"]
            yield f"layer.x.from=layer1.x.from*({slope})+({intercept});"
            yield f"layer.x.to=layer1.x.to*({slope})+({intercept});"
    yield 'layer -s 1;'
    if graph.get("grid") is not None:
        value = int(graph["grid"])
        yield f"layer.x.showGrids={value}; layer.y.showGrids={value};"
    if graph.get("legend") == "hidden":
        yield "label -r legend;"
    else:
        if graph.get("legend_title"):
            entries.insert(0, _text(graph["legend_title"]))
        if entries:
            yield 'legend.text$="' + '%(CRLF)'.join(entries) + '";'
    if graph.get("title"):
        yield f'label -s -n cyTitle "{_text(graph["title"])}";'
    for i, note in enumerate(graph.get("annotations", [])):
        name = f"cyNote{i}"
        if note["kind"] == "text":
            yield f'label -s -n {name} "{_text(note["text"])}"; {name}.x={note["x"]}; {name}.y={note["y"]};'
        elif note["kind"] in {"horizontal", "vertical"} and (stroke := origin_line(note.get("line", "--"))) is not None:
            side, coord = ("h", "y") if note["kind"] == "horizontal" else ("v", "x")
            yield f'draw -n {name} -l -{side} {note[coord]}; {name}.style={stroke}; {name}.width={note["width"]};'
            if note.get("color"):
                yield f'{name}.color={_color(note["color"])};'
    for i, stage in enumerate(graph.get("stages", [])):
        name = f"cyStage{i}"
        start, end = stage["start"] - .5, stage["end"] + .5
        pos = start + (end-start) * stage.get("label_fraction", .5)
        y = "to" if stage["position"] == "top" else "from"
        yield f'label -s -n {name} "{_text(stage["display"])}"; {name}.x={pos}; {name}.y=layer.y.{y};'
        if stage["boundaries"]:
            yield f"draw -n {name}a -l -v {start}; draw -n {name}b -l -v {end};"
    for i, (offset, label) in enumerate(graph.get("waterfall_ticks") or ()):
        x, y = (offset, "layer.y.from") if graph["waterfall"]["vertical"] else ("layer.x.from", offset)
        yield f'label -s -n cyCycle{i} "{_text(label)}"; cyCycle{i}.x={x}; cyCycle{i}.y={y};'


def write(folder, spec):
    """Use the same CSV indices, units and graph metadata as the Python builder."""
    graphs = [*_legacy_charts(folder, spec), *spec.get("graphs", [])]
    tables = {g["worksheet"]: g for g in graphs}
    for entry in spec.get("result_tables", []):
        tables[entry["worksheet"]] = entry
    for filename in ("overview_time.csv", "cycles.csv", "branches.csv", "rests.csv",
                     "curves_potential_capacity_wide.csv", "dqde_wide.csv", "dqde_peaks.csv", "dqde_pairs.csv"):
        if (folder / filename).is_file():
            tables.setdefault(filename, {"name": (folder / filename).stem.replace("_", " ")})
    lines = ["[Main]", "// Cyclara Origin export. Run in Origin with the CSV folder as argument 1.",
             'if (macro.narg < 1) { type "Pass the CSV folder as argument 1."; return 0; };',
             'string cyRoot$="%1";', 'string cyFile$, cyGraph$;', 'double cyEnd;']
    sheets = {}
    for i, (filename, table) in enumerate(tables.items(), 1):
        names, units, comments = _headers(folder / filename)
        if not names:
            continue
        sheet = sheets[filename] = f"cySheet{i}"
        lines.extend(("", f'// Worksheet: {filename}', f'cyFile$=cyRoot$+"{filename}";',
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
        # A third range in plotxy needs a Y-error designation even for a band export.
        for curve in table.get("curves", []):
            if "error" in curve:
                designation[curve["error"]] = "e"
        for j, (name, unit, comment, axis) in enumerate(zip(names, units, comments, designation), 1):
            prefix = f"wks.col{j}"
            lines.extend((f'{prefix}.lname$="{_text(name)}"; {prefix}.unit$="{_text(unit)}";',
                          f'{prefix}.comment$="{_text(comment)}"; {prefix}.type={dict(x=4, y=1, e=3, n=2)[axis]};'))
    for graph in graphs:
        if graph["worksheet"] in sheets:
            lines.extend(_plot(graph, sheets[graph["worksheet"]]))
    lines.append('type "Cyclara import finished. Use File > Save Project As to save the editable project.";')
    (folder / "build_origin_project.ogs").write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
