"""Run the emitted script with the old and new embedded originpro API signatures."""
import runpy
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from electrochem.origin_export import write_plot_package
from electrochem.studio.comparison import ComparisonData, Series
from electrochem.studio.origin_options import OriginOptions
from electrochem.studio.plot_edit import PlotAppearance, StatisticsStyle


class OldLayer:
    def __init__(self, origin, page):
        self.origin, self.page = origin, page
        self.plots, self.commands = [], []
        self.x, self.y = SimpleNamespace(title=""), SimpleNamespace(title="")

    def add_plot(self, obj, colx=-1, coly=-1, type="?"):
        if isinstance(obj, str):
            self.origin.error_ranges.append(obj)
            if not self.origin.ranges_supported:
                raise ValueError("Unsupported error range")
            plot = self.add(type)
            self.add("error")
            return plot
        if self.page.name in self.origin.empty:
            return None
        assert 0 <= colx < obj.cols and 0 <= coly < obj.cols
        return self.add(type)

    def add(self, kind):
        plot = SimpleNamespace(kind=kind, set_int=lambda *_: None)
        self.plots.append(plot)
        return plot

    def plot_list(self):
        return list(self.plots)

    def axis(self, name):
        return getattr(self, name)

    def rescale(self):
        pass

    def lt_exec(self, command):
        self.commands.append(command)


class NewLayer(OldLayer):
    def add_plot(self, obj, colx=-1, coly=-1, type="?", colyerr=None):
        plot = super().add_plot(obj, colx, coly, type)
        if colyerr is not None:
            self.origin.error_keywords.append(colyerr)
            assert obj.designations[colyerr] == "e"
            self.add("error")
        return plot


class Worksheet:
    def __init__(self, index):
        self.index = index
        self.columns = {}

    def from_list(self, column, values, **metadata):
        self.columns[column] = values, metadata

    def cols_axis(self, designations):
        self.designations = designations

    def lt_range(self, use_name=True):
        return f"[Book{self.index}]1"


class Graph(list):
    def __init__(self, origin, name, template):
        super().__init__(origin.layer(origin, self) for _ in range(2 if template == "DoubleY" else 1))
        self.name = name
        self.destroyed = False

    def destroy(self):
        self.destroyed = True


class EmbeddedOrigin:
    oext = False

    def __init__(self, *, layer=OldLayer, ranges_supported=True, empty=()):
        self.layer, self.ranges_supported, self.empty = layer, ranges_supported, empty
        self.sheets, self.pages, self.saved = [], [], []
        self.error_ranges, self.error_keywords = [], []

    def set_show(self, _):
        pass

    def new_book(self, kind, name):
        sheet = Worksheet(len(self.sheets) + 1)
        self.sheets.append(sheet)
        return [sheet]

    def new_graph(self, *, template, lname):
        graph = Graph(self, lname, template)
        self.pages.append(graph)
        return graph

    def lt_exec(self, _):
        pass

    def save(self, path):
        self.saved.append(path)


def trace(plot, cycle, branch, **stats):
    return Series("synthetic", "Cell", "#0072B2", "", "", cycle, branch, np.array([1., 2., 3.]),
                  np.array([3., 4., 5.]), plot=plot, excluded=np.zeros(3, dtype=bool),
                  point_numbers=np.arange(1, 4), **stats)


def panel(plot, series, appearance=None):
    return ComparisonData(plot, "X", "", "Y", "V", tuple(series), appearance=appearance or PlotAppearance())


@pytest.fixture
def three_graph_package(tmp_path):
    counts = {"Profiles · profiles": 4, "dQ/dV · differential": 4, "Capacity and efficiency · capacity": 3}
    for name, plot in (("Profiles", "profiles"), ("dQ/dV", "differential")):
        profiles = [trace(plot, cycle, branch) for cycle in (1, 2) for branch in ("charge", "discharge")]
        write_plot_package(tmp_path, (panel(plot, profiles),), OriginOptions(), title=name)
    capacity = panel("capacity", [trace("capacity", None, branch) for branch in ("charge", "discharge")])
    efficiency = panel("efficiency", [trace("efficiency", None, "")])
    folder = write_plot_package(tmp_path, (capacity, efficiency), OriginOptions(), dual_ce=True,
                                title="Capacity and efficiency")
    return folder, counts


def run_script(monkeypatch, folder, origin):
    monkeypatch.setitem(sys.modules, "originpro", origin)
    runpy.run_path(str(folder / "build_origin_project.py"), run_name="__main__")
    return (folder / "origin_build.log").read_text()


def test_embedded_old_origin_builds_three_graphs(monkeypatch, three_graph_package):
    folder, expected = three_graph_package
    original_csv = {path: path.read_bytes() for path in folder.glob("*.csv")}
    origin = EmbeddedOrigin()
    log = run_script(monkeypatch, folder, origin)
    assert {page.name: sum(len(layer.plots) for layer in page) for page in origin.pages} == expected
    assert all(f"{name}: {count}/{count} curves created (built)." in log for name, count in expected.items())
    assert len(origin.saved) == 1
    assert not origin.error_ranges
    assert all(path.read_bytes() == content for path, content in original_csv.items())
    commands = (folder / "RUN_IN_ORIGIN.txt").read_text(encoding="utf-8-sig").splitlines()
    assert commands[0].startswith("run.section(")
    assert commands[1] == f'run -pyf "{folder.as_posix()}/build_origin_project.py";'


@pytest.mark.parametrize("layer,ranges_supported,expected", [(NewLayer, False, 1), (OldLayer, True, 1), (OldLayer, False, 0)])
def test_embedded_origin_keeps_replicates_when_error_bars_unavailable(monkeypatch, tmp_path, layer, ranges_supported, expected):
    mean = trace("capacity", None, "discharge", sd=np.array([.3, np.nan, .5]), contributors=(3, 1, 3))
    data = panel("capacity", [mean, trace("capacity", None, "charge")],
                 PlotAppearance(statistics=StatisticsStyle(sd="bars")))
    folder = write_plot_package(tmp_path, (data,), OriginOptions())
    origin = EmbeddedOrigin(layer=layer, ranges_supported=ranges_supported)
    log = run_script(monkeypatch, folder, origin)
    graph, = origin.pages
    gl, = graph
    assert [plot.kind for plot in gl.plots].count("error") == expected
    assert sum(plot.kind != "error" for plot in gl.plots) == 2
    assert "2/2 curves created (built)" in log
    assert ("mean curve and SD worksheet column retained" in log) == (expected == 0)
    sheet, = origin.sheets
    sd_column = sheet.designations.index("e")
    np.testing.assert_array_equal(sheet.columns[sd_column][0], mean.sd)
    assert len(origin.error_keywords) == int(layer is NewLayer)
    assert len(origin.error_ranges) == int(layer is OldLayer)


@pytest.mark.parametrize("all_empty", [False, True])
def test_embedded_origin_reports_and_removes_empty_graphs(monkeypatch, three_graph_package, all_empty):
    folder, expected = three_graph_package
    empty = set(expected) if all_empty else {"Profiles · profiles"}
    origin = EmbeddedOrigin(empty=empty)
    if all_empty:
        with pytest.raises(RuntimeError, match="Project was not saved"):
            run_script(monkeypatch, folder, origin)
        log = (folder / "origin_build.log").read_text()
    else:
        log = run_script(monkeypatch, folder, origin)
    assert {page.name for page in origin.pages if page.destroyed} == empty
    assert "Profiles · profiles: 0/4 curves created (failed)." in log
    assert len(origin.saved) == (0 if all_empty else 1)
