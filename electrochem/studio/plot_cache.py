"""Share the expensive curve extraction between views of a valid run."""
from collections import OrderedDict


def differential_curves(run, cycles):
    """Cache plotted cycles only. A new scientific run owns a new cache."""
    cache = run.__dict__.setdefault("_studio_differential", OrderedDict())
    cycles = tuple(dict.fromkeys(cycles))
    earlier = cache.copy()
    wanted = set(cycles)
    signatures = {
        pair.index: tuple((branch.index, branch.curve_breaks, branch.pauses)
                          for branch in (pair.charge, pair.discharge) if branch is not None)
        for pair in run.seg.pairs if pair.index in wanted
    }
    missing = [cycle for cycle in cycles if cycle not in earlier or earlier[cycle][0] != signatures.get(cycle)]
    resolved = {}
    if missing:
        curves, unavailable = run.dqde_and_withheld(missing)
        for cycle in missing:
            resolved[cycle] = ([], set())
        for cycle, curve in curves:
            resolved[cycle][0].append((cycle, curve))
        for cycle, branch in unavailable:
            resolved[cycle][1].add((cycle, branch))
    curves, withheld = [], set()
    for cycle in cycles:
        found, rejected = resolved[cycle] if cycle in resolved else earlier[cycle][1:]
        curves.extend(found)
        withheld.update(rejected)
        if sum(len(curve.voltage_V) for _, curve in found) <= 8192:
            cache[cycle] = signatures.get(cycle), found, rejected
    while len(cache) > 128:
        cache.popitem(last=False)
    return curves, withheld
