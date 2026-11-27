"""Origin-ready tab-separated pairs from the current plotted arrays."""
import csv
from io import StringIO
from itertools import zip_longest

import numpy as np


def xy_columns(curves, xlabel, ylabel):
    """Each curve has its own X/Y column pair with its identity and units."""
    output = StringIO()
    writer = csv.writer(output, delimiter="\t", lineterminator="\n")
    header, columns = [], []
    for label, x, y in curves:
        header.extend((f"{label} · {xlabel}", f"{label} · {ylabel}"))
        columns.extend((x, y))
    if columns:
        writer.writerow(header)
        for row in zip_longest(*columns, fillvalue=np.nan):
            writer.writerow([format(value, ".17g") if np.isfinite(value) else "" for value in row])
    return output.getvalue()
