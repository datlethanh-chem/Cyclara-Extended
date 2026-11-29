"""Verify LabTalk output from the same figures used for the reference PNGs."""
import csv
import json
import re
from dataclasses import replace

import numpy as np
from matplotlib.colors import to_hex

from electrochem import plotting
from electrochem.studio.comparison import ComparisonData, Series
from electrochem.studio.line_styles import origin_line
from electrochem.studio.origin_options import OriginOptions
from electrochem.studio.plot_edit import Annotation, AxisOptions, CurveOptions, PlotAppearance, StatisticsStyle, Typography
from electrochem.studio.publication import GridOptions, Page, PageOptions, export_page


def reference_packages(root):
    q = np.linspace(0., 140., 31)
    cy = np.arange(1, 8)
    colors = tuple(map(to_hex, plotting.cycle_colors(4, "mpl:viridis")))
    profiles = tuple(Series("synthetic", "Reference", color, "", "", i + 1,
                      "charge" if i % 2 == 0 else "discharge", q, 2.8 + .12*i + (q/140)**1.2,
                      plot="profiles", excluded=np.zeros(len(q), dtype=bool), point_numbers=np.arange(len(q)))
                     for i, color in enumerate(colors))
    profile_style = PlotAppearance(
        curves={trace.key: CurveOptions(draw=draw, line=line, width=1.5 + .25*i,
                    symbol=symbol, size=5 + i, filled=bool(i % 2), every=3,
                    edge_color="#8B4726", opacity=.8 if i == 2 else 1.)
                for i, (trace, draw, line, symbol) in enumerate(zip(profiles,
                    ("line", "both", "symbol", "line"), ("short-dash", "-.", "none", "custom:1,4"),
                    ("circle", "diamond", "triangle", "none")))},
        title="Sequential palette", legend="upper left", legend_title="Cell series",
        legend_style=Typography(family="DejaVu Sans", size=9),
        background="#F0F4FA",
        x=AxisOptions(label="Specific capacity (mAh g$^{-1}$)", low=0., high=150., interval=30.,
                      minor=True, minor_interval=10., length=6, width=1.2, direction="out",
                      line_color="#464B59", text_style=Typography(family="DejaVu Sans", size=12),
                      tick_style=Typography(family="DejaVu Sans", size=9)),
        y=AxisOptions(label="Potential (V)", low=2.7, high=4.15),
        annotations=[Annotation(kind="horizontal", y=3.4, color="#8B4726", line="short-dash-dot", text="V<sub>ref</sub>")])
    profile = ComparisonData("profiles", "Specific capacity", "mAh/g", "Potential", "V",
                             profiles, appearance=profile_style)
    mean = Series("group:A", "Group A mean", "#0072B2", "", "", None, "discharge", cy,
                  np.array([132., 130., 128., 127., 125., 124., 122.]), plot="capacity",
                  excluded=np.zeros(len(cy), dtype=bool), point_numbers=cy, sd=np.array([3., 4., 4., np.nan, 3., 4., 5.]),
                  contributors=(3, 3, 3, 1, 3, 3, 3))
    capacity = ComparisonData("capacity", "Cycle", "", "Specific capacity", "mAh/g", (mean,), appearance=PlotAppearance(
        title="Replicate mean and SD", statistics=StatisticsStyle(sd="band", color="#118866", opacity=.35),
        y=AxisOptions(low=110., high=145.)))
    ce = replace(mean, dataset_id="synthetic", label="Coulombic efficiency", branch="", plot="efficiency",
                 y=np.array([96., 98., 99., 99.1, 99.5, 99.2, 99.4]), sd=None, contributors=())
    efficiency = ComparisonData("efficiency", "Cycle", "", "Coulombic efficiency", "%", (ce,),
                                appearance=PlotAppearance(y=AxisOptions(low=95., high=100.)))
    for name, page, size in (
        ("01 Styled E versus Q", Page((profile,)), (120., 87.)),
        ("02 Shaded SD and dual axes", Page((capacity, efficiency), dual_ce=True), (120., 87.)),
        ("03 Multi-panel publication", Page((profile, capacity), ("(a)", "(b)"),
                                            GridOptions(rows=1, columns=2, shared_legend=True)), (180., 100.)),
    ):
        out = root / name
        out.mkdir(parents=True, exist_ok=True)
        export_page(page, out, "nature", ("png",), "", size, PageOptions(dpi=140),
                    OriginOptions(), title=name[3:])
        (out / "figure.png").rename(out / "Cyclara reference.png")
    return colors


def _read(folder):
    folder = folder / "origin"
    return (folder, json.loads((folder / "origin_spec.json").read_text()),
            (folder / "build_origin_project.ogs").read_text(encoding="utf-8-sig"))


def test_publication_styles_band_and_layout_follow_effective_artists(tmp_path):
    colors = reference_packages(tmp_path)
    folder, spec, script = _read(tmp_path / "01 Styled E versus Q")
    page, = spec["pages"]
    graph, = spec["graphs"]
    assert (page["width_mm"], page["height_mm"]) == (120., 87.)
    assert graph["x"]["limits"] == [0., 150.]
    assert graph["x"]["text_style"]["size"] == 12 and graph["x"]["tick_style"]["size"] == 9
    assert graph["x"]["label"] == r"Specific capacity (mAh g\+(-1))"
    assert graph["title"] == "Sequential palette" and graph["legend_title"] == "Cell series"
    assert graph["legend_anchor"] and graph["bounds"]
    assert [curve["style"]["color"] for curve in graph["curves"]] == list(colors)
    books = re.findall(r"options.Names.FNameToBk:=0;\nstring (cyBook\d+)\$=page.name\$;", script)
    plot_commands = [line for line in script.splitlines() if "plotxy iy:=" in line]
    assert len(books) == 1 and len(plot_commands) == 4
    assert "win -t plot" not in script and "rescale:=0" not in script
    assert "ogl:=" not in plot_commands[0]
    assert all(" ogl:=1!;" in command for command in plot_commands[1:])
    assert 'if ("%(cyGraph$)" != "%(cyBefore$)" && exist(cyGraph$) == 3)' in script
    assert "layer -a; layer -c;" in script
    for i, (curve, marker) in enumerate(zip(graph["curves"], (None, 5, 3, None)), 1):
        alias = f"cyP1_{i}"
        block = script[script.index(f"range {alias}="):].split("layer -s", 1)[0]
        color = "color(" + ",".join(str(x) for x in bytes.fromhex(curve["style"]["color"][1:])) + ")"
        xy = f'{curve["x"]+1},{curve["y"]+1}'
        code = (200, 202, 201, 200)[i-1]
        assert f"[{books[0]}$]1!({xy}) plot:={code} color:={color}" in plot_commands[i-1]
        target = "1" if i == 1 else f"$({alias}Index)"
        assert f"if (count >= {alias}Index) {{\nrange {alias}=!{target};" in script
        assert f"set {alias} -c {color};" in block
        if marker:
            assert f"-k {marker};" in block and f"-kf {0 if i == 2 else 1};" in block
            assert "-cse color(139,71,38);" in block
        if i != 3:
            assert f"-w {500 * curve['style']['width']:.0f};" in block
            assert f"-d {origin_line(curve['style']['line'])};" in block
    assert "set %C" not in script
    assert script.rindex("plotxy") < script.index("range cyP1_") < script.index("layer.x.from=0;")
    assert "layer.x.ticklength=3.6;" in script and "layer.x.ticks=10;" in script
    assert 'xb.font=font("DejaVu Sans");' in script and "layer.x.label.pt=9;" in script
    assert "layer.x.color=color(70,75,89);" in script
    assert "draw -n cyNote0 -a 2 -d 7" in script and r"V\-(ref)" in script
    assert "layer.color=color(240,244,250);" in script and "page.width=" in script
    command = (folder / "RUN_IN_ORIGIN.txt").read_text(encoding="utf-8-sig").splitlines()[0]
    assert command == f'run.section("{folder.as_posix()}/build_origin_project.ogs", Main, "{folder.as_posix()}/");'
    assert "options.FileStruct.NumSep:=1" in script and "page.connect=0;" in script

    folder, spec, script = _read(tmp_path / "02 Shaded SD and dual axes")
    graph, = spec["graphs"]
    mean, ce = graph["curves"]
    assert mean["band_segments"] == [[1, 3], [5, 7]]
    assert ce["layer"] == 1 and "layer -n Y;" in script
    assert 'Coulombic efficiency";' in script and "legend" in script
    assert script.count("-pfv 8;") == 2 and script.count("transparency=65;") == 2
    assert f'1!({ce["x"]+1},{ce["y"]+1})' in next(
        line for line in script.splitlines() if "plotxy" in line and "ogl:=2!" in line)
    assert "range cyP1_2=!$(cyP1_2Index);" in script
    assert 'label -yr "Coulombic efficiency (%)";' in script
    with (folder / graph["worksheet"]).open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.reader(file))[3:]
    assert rows[0][mean["band_low"]] == "129.0" and rows[0][mean["band_high"]] == "135.0"
    assert rows[3][mean["error"]] == "" and rows[3][mean["n"]] == "1"
    compile((folder / "build_origin_project.py").read_text(), "build_origin_project.py", "exec")

    folder, spec, script = _read(tmp_path / "03 Multi-panel publication")
    page, = spec["pages"]
    left, right = spec["graphs"]
    assert page["shared_legend"] and page["graphs"] == [left["worksheet"], right["worksheet"]]
    assert left["bounds"][0] < right["bounds"][0]
    assert sum("ogl:=" not in line for line in script.splitlines() if "plotxy iy:=" in line) == 1
    assert "layer -n;" in script and "[cyBook2$]1!(" in script and "ogl:=2!" in script
    assert script.count(' -n legend "') == 1
    assert (folder.parent / "Cyclara reference.png").stat().st_size > 1000
