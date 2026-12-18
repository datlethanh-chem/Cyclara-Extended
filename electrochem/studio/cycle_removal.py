"""Compact project measurements while retaining the original cycle identities."""
import json
from dataclasses import asdict, replace

import numpy as np

from ..segment import Branch, Edge, Pair, Segmentation, REMOVED_CYCLES
from ..table import Table
from ..workflow import Loaded


COLUMNS = ("t", "i", "e", "ns", "mode", "oxred", "error", "half_cycle", "cycle", "q_instrument",
           "dq", "temperature", "paused", "source_rows")
HEADER_LIMIT = 16 * 1024**2


def remove_cycles(run, cycles, first_reference):
    source, seg = run.loaded.tab, run.seg
    kept = [pair for pair in seg.pairs if pair.index not in cycles]
    if not kept or len(kept) == len(seg.pairs):
        raise ValueError("Select cycles to delete and leave at least one cycle in this dataset.")

    starts = [min(branch.start for branch in (pair.charge, pair.discharge) if branch is not None)
              for pair in seg.pairs]
    keep = np.ones(source.n, dtype=bool)
    for pair, start, end in zip(seg.pairs, [0, *starts[1:]], [*starts[1:], source.n]):
        if pair.index in cycles:
            keep[start:end] = False
    rows = np.flatnonzero(keep)
    position = np.cumsum(keep) - 1
    adjacent = keep[:-1] & keep[1:]
    seams = np.flatnonzero(np.diff(rows) != 1)
    supported = np.zeros(len(rows) - 1, dtype=bool)
    edges = np.flatnonzero(adjacent)
    supported[position[edges]] = seg.edges.supported[edges]
    reasons = {int(position[row]): reason for row, reason in seg.edges.reason.items() if adjacent[row]}
    reasons.update(dict.fromkeys(map(int, seams), REMOVED_CYCLES))
    included = [int(position[row]) for row in seg.edges.boundary_included if adjacent[row]]
    branches = {branch.index: replace(branch, start=int(position[branch.start]), end=int(position[branch.end]))
                for branch in seg.branches if keep[branch.start]}
    pairs = [replace(pair, charge=branches[pair.charge.index] if pair.charge else None,
                     discharge=branches[pair.discharge.index] if pair.discharge else None) for pair in kept]
    previous = run.loaded.meta.get("cycle_removal", {})
    removed = sorted(set(previous.get("cycles", ())) | set(cycles))
    convention = dict(seg.convention, supported_edges=int(supported.sum()), unsupported_edges=int((~supported).sum()),
                      programmed_boundaries_included=len(included), removed_cycles=removed)
    if source.mode is not None:
        convention["rest_rows_excluded"] = int(np.count_nonzero(source.mode[keep] == 3))
    trimmed = Segmentation(Edge(supported, reasons, included), list(branches.values()), pairs, convention)
    columns = {name: getattr(source, name)[keep] for name in COLUMNS
               if name != "paused" and getattr(source, name) is not None}
    if source.paused is not None:
        paused = np.asarray(source.paused, dtype=int)
        columns["paused"] = position[paused[keep[paused]]]
    columns.setdefault("source_rows", rows)
    potentials = {name: columns["e"] if values is source.e else values[keep]
                  for name, values in source.potentials.items()}
    table = replace(source, **columns, potentials=potentials,
                    invalid_rows={})
    meta = {key: value for key, value in run.loaded.meta.items() if key not in {"instrument_steps", "import_report"}}
    meta.update(header_source=None, cycle_removal={"cycles": removed, "first_retention": first_reference})
    return replace(run.loaded, tab=table, meta=meta, header_source=None, header_sha256=None, compact_seg=trimmed), keep, position


def write_measurements(path, loaded):
    """Write a bounded JSON header followed by contiguous little-endian numeric columns."""
    tab, seg = loaded.tab, loaded.compact_seg
    columns = [name for name in COLUMNS if name != "paused" and getattr(tab, name) is not None]
    separate = {name: values for name, values in tab.potentials.items() if values is not tab.e}
    aliases = [name for name in tab.potentials if name not in separate]
    header = dict(version=1 if seg is not None else 2, rows=tab.n, fields=columns, potentials=list(separate), aliases=aliases,
                  paused=tab.paused.tolist() if tab.paused is not None else None,
                  table={key: getattr(tab, key) for key in ("source_name", "source_sha256", "format", "columns", "labels", "header")},
                  meta=loaded.meta, mps_mass=loaded.mps_mass)
    if seg is None:
        header.update(header_sha256=loaded.header_sha256, invalid_rows=tab.invalid_rows)
    else:
        header.update(convention=seg.convention, reasons=seg.edges.reason, included=seg.edges.boundary_included,
                      branches=[asdict(branch) for branch in seg.branches],
                      pairs=[(pair.index, pair.charge.index if pair.charge else None,
                          pair.discharge.index if pair.discharge else None, pair.complete, pair.native_cycle, pair.note)
                         for pair in seg.pairs])
    raw = json.dumps(header, ensure_ascii=False, default=str).encode("utf-8") + b"\n"
    if len(raw) > HEADER_LIMIT:
        raise ValueError("The reduced measurement metadata exceeds its size limit.")
    with path.open("wb") as file:
        file.write(raw)
        for column in (*(getattr(tab, key) for key in columns), *separate.values()):
            np.asarray(column, dtype="<f8").tofile(file)
        if seg is not None:
            np.asarray(seg.edges.supported, dtype=np.uint8).tofile(file)


def read_measurements(path, source_name):
    """Restore the normalized table without parsing a raw instrument file or loading objects."""
    try:
        with path.open("rb") as file:
            raw = file.readline(HEADER_LIMIT + 1)
            if len(raw) > HEADER_LIMIT or not raw.endswith(b"\n"):
                raise ValueError("Invalid reduced measurement header")
            header = json.loads(raw)
            n, fields, potentials = header["rows"], header["fields"], header["potentials"]
            names = [*potentials, *header["aliases"]]
            reduced = header["version"] == 1
            required = {"t", "i", "source_rows"} if reduced else {"t"}
            if (header["version"] not in (1, 2) or type(n) is not int or n < 1 or not required <= set(fields) or
                    set(fields) - set(COLUMNS) or len(set(fields)) != len(fields) or
                    len(set(names)) != len(names) or len(names) > 1024 or ("e" not in fields and header["aliases"]) or
                    len(raw) + n * 8 * (len(fields) + len(potentials)) + (n - 1 if reduced else 0) != path.stat().st_size):
                raise ValueError("Invalid reduced measurement columns")
            columns = {key: np.fromfile(file, dtype="<f8", count=n) for key in fields}
            values = {key: np.fromfile(file, dtype="<f8", count=n) for key in potentials}
            values.update({key: columns["e"] for key in header["aliases"]})
            supported = np.fromfile(file, dtype=np.uint8, count=n - 1).astype(bool) if reduced else None
        paused = header.get("paused")
        if paused is not None:
            if any(type(row) is not int or not 0 <= row < n for row in paused):
                raise ValueError("An acquisition pause is outside the measurement table")
            columns["paused"] = np.asarray(paused, dtype=int)
        elif "paused" in columns:
            columns["paused"] = np.flatnonzero(columns["paused"])
        if (original_rows := columns.get("source_rows")) is not None:
            row_numbers = original_rows.astype(np.int64)
            if not np.array_equal(row_numbers, original_rows) or row_numbers[0] < 0 or np.any(np.diff(row_numbers) <= 0):
                raise ValueError("Invalid original measurement row numbers")
            columns["source_rows"] = row_numbers
        if header["table"]["source_name"] != source_name:
            raise ValueError("Invalid measurement source name")
        table = Table(**header["table"], **{key: columns.get(key) for key in COLUMNS},
                      potentials=values, invalid_rows=header.get("invalid_rows", {}))
        mass = header["mps_mass"]
        if not reduced:
            return Loaded(path, table, header["meta"], None, header_sha256=header.get("header_sha256"),
                          mps_mass=tuple(mass) if mass else None)
        branches = [Branch(**branch) for branch in header["branches"]]
        by_id = {branch.index: branch for branch in branches}
        pairs = [Pair(index, by_id[charge] if charge is not None else None,
                      by_id[discharge] if discharge is not None else None, complete, native, note)
                 for index, charge, discharge, complete, native, note in header["pairs"]]
        reasons = {int(row): reason for row, reason in header["reasons"].items()}
        included = header["included"]
        if (not pairs or not branches or len(by_id) != len(branches) or
                any(not 0 <= branch.start <= branch.end < n for branch in branches) or
                any(before.end >= after.start for before, after in zip(branches, branches[1:])) or
                any(not 0 <= row < n - 1 for row in (*reasons, *included)) or
                any(pair.index <= 0 or (pair.charge is None and pair.discharge is None) for pair in pairs) or
                any(before.index >= after.index for before, after in zip(pairs, pairs[1:]))):
            raise ValueError("Invalid reduced measurement cycle or row references")
        seg = Segmentation(Edge(supported, reasons, included), branches, pairs, header["convention"])
        return Loaded(path, table, header["meta"], None, mps_mass=tuple(mass) if mass else None, compact_seg=seg)
    except (AttributeError, IndexError, KeyError, TypeError, OverflowError) as exc:
        raise ValueError("Invalid reduced measurement payload") from exc
