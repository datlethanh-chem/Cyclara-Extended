"""Snapshot saved publications without switching any active views."""
from dataclasses import dataclass, field, replace
from pathlib import Path
import re

from .. import workflow
from .comparison import collect
from .native_publication import GROUPS, native_differential, single_panels
from .publication import Page, PageOptions, export_page


@dataclass(frozen=True)
class Entry:
    name: str
    page: Page | None
    journal: str
    annotation: str = ""
    size: tuple | None = None
    options: PageOptions = field(default_factory=PageOptions)
    native: tuple | None = None


def from_study(name, study, records):
    data = collect(records, study.settings())
    from .publication import comparison_page
    return Entry(name, comparison_page(data), study.journal) if data.series or data.auxiliary is not None else None


def from_figure(name, figure, records):
    app = figure.appearance
    native = None
    if figure.comparison is not None:
        from .publication import comparison_page
        page = comparison_page(collect(records, figure.comparison.settings()))
        page = page.styled(app.publication_styles, app.publication_axes, "comparison")
    elif figure.layout is not None:
        data = []
        for panel in figure.layout.panels:
            values = collect(records, panel.study.settings())
            data.append(native_differential(values, panel.native_dq_units) if panel.native_dq_units else values)
        page = Page(tuple(data), tuple(p.label for p in figure.layout.panels), figure.layout.options,
                    panel_ids=tuple(p.panel_id for p in figure.layout.panels))
        page = page.styled(app.publication_styles, app.publication_axes, "layout")
    else:
        rec = next((item for item in records if item.dataset_id == str(figure.dataset_id)), None)
        if rec is None or rec.valid_run() is None:
            return None
        borrowed = replace(rec, plot_appearance=app.plot_appearance if app.plot_appearance is not None else rec.plot_appearance)
        opts = workflow.ExportOptions(journal=app.journal, palette=app.palette, ce_range=app.ce_range, show_ce=app.show_ce,
                                      dqde_units=app.dqde_units, profile_axes=app.profile_axes or rec.profile_axes,
                                      evolution_cycles=app.evolution_cycles, composition=app.composition or rec.composition,
                                      studio_plot_record=borrowed)
        run = replace(rec.run, selected=[cycle for cycle in figure.cycles if cycle in rec.available_cycles()])
        kind = app.picked or "potential_capacity"
        if kind not in workflow.figure_builders(run, opts):
            return None
        source = single_panels(run, opts, kind) if kind in GROUPS else None
        page = source.styled(app.publication_styles, app.publication_axes, kind) if source else None
        native = run, opts, kind, source
    if native is None and not any(panel.series for panel in page.panels):
        return None
    return Entry(name, page, app.journal, figure.annotation, figure.size_mm, app.page, native)


def export_batch(entries, target, formats, origin):
    target = Path(target)
    completed, failed = [], []
    for entry in entries:
        stem = re.sub(r"[^\w.-]+", "-", entry.name).strip(".-")[:80] or "figure"
        for suffix in range(1, 1000):
            path = target / (stem if suffix == 1 else f"{stem}-{suffix}")
            try:
                path.mkdir()
                break
            except FileExistsError:
                continue
        else:
            failed.append(f"{entry.name}: no unused output name")
            continue
        try:
            export_page(entry.page, path, entry.journal, formats, entry.annotation, entry.size,
                        entry.options, origin, native=entry.native, title=entry.name)
            completed.append(path)
        except Exception as exc:
            failed.append(f"{entry.name}: {exc}")
    if failed:
        (target / "batch_errors.txt").write_text("\n".join(failed), encoding="utf-8")
    return completed, failed
