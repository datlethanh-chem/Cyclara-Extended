"""Local, acquisition-order voltage-noise review for differential capacity."""
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class NoisePoint:
    row: int                  # zero-based original measurement row
    reason: str
    excluded: bool


def proposed_excursions(voltage, charge, signed_direction, tolerance):
    """Find locally bracketed excursions of at most three rows.

    A candidate must fit between two progressing shoulders and every rejected
    point must lie outside their voltage bracket. Where a spike and a dip are
    both plausible, compare deviations from the local Q-based trend.
    """
    v = signed_direction * voltage
    proposals = {}
    protected = set()
    for edge in np.flatnonzero(np.diff(v) < -tolerance):
        if edge in proposals or edge + 1 in proposals:
            continue
        for size in range(1, 4):
            choices = []
            for first in range(max(1, edge - size + 1), min(edge + 1, len(v) - size - 1) + 1):
                left, right = first - 1, first + size
                span = range(first, right)
                if (left in proposals or right in proposals or any(j in protected or j in proposals for j in span)
                        or v[left] > v[right]
                        or left > 0 and v[left] < v[left - 1] - tolerance
                        or right + 1 < len(v) and v[right + 1] < v[right] - tolerance):
                    continue
                sample = v[first:right]
                if not (np.all(sample < v[left]) or np.all(sample > v[right])):
                    continue
                local_q = charge[left:right + 1]
                if local_q[-1] > local_q[0]:
                    fraction = (local_q[1:-1] - local_q[0]) / (local_q[-1] - local_q[0])
                else:
                    fraction = np.arange(1, size + 1) / (size + 1)
                residual = sample - (v[left] + fraction * (v[right] - v[left]))
                score = float(np.mean(np.abs(residual)))
                if score > tolerance:
                    choices.append((score, first, right, float(residual[0])))
            if not choices:
                continue
            choices.sort(reverse=True)
            score, first, right, residual = choices[0]
            if len(choices) > 1 and score - choices[1][0] < tolerance:
                break  # no well-supported choice of which point is wrong
            if size == 1:
                reason = "Isolated voltage spike" if signed_direction * residual > 0 else "Isolated voltage dip"
            else:
                reason = "Short voltage excursion"
            proposals.update((j, reason) for j in range(first, right))
            protected.update((first - 1, right))
            break
    # Reject a proposal that would trim a substantial part of a stretch.
    return proposals if len(proposals) <= max(3, len(v) // 10) else {}


def near_repeats(voltage, compatible, signed_direction, resolution):
    """Mark bounded flat or nearly flat runs that include a repeated or retreating point."""
    v = signed_direction * voltage
    result = np.zeros(len(v) - 1, dtype=bool)
    last = 0
    for edge in np.flatnonzero((np.diff(v) <= 0) & (np.diff(v) >= -resolution) & compatible):
        if edge < last:
            continue
        end = edge + 1
        while end < len(v) - 1 and compatible[end] and v[edge] - resolution <= v[end + 1] <= v[edge]:
            end += 1
        last = end
        if end == len(v) - 1 or not compatible[end] or v[end + 1] > v[edge]:
            result[edge:end] = True
    return result
