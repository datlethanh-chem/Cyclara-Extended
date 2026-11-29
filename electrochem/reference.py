"""Common reference labels with rendering suitable for each export backend."""
import re

PRESETS = ("Li+/Li", "Na+/Na", "K+/K", "Mg2+/Mg", "Ca2+/Ca", "Zn2+/Zn",
           "Ag/AgCl", "Ag+/Ag", "SHE", "RHE", "Hg/HgO", "SCE")
SUPERSCRIPT = str.maketrans("0123456789+", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺")
PLAIN = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺", "0123456789+")


def metal_reference(label):
    plain = label.strip().replace(" ", "").translate(PLAIN)
    match = re.fullmatch(r"([A-Z][a-z]?)([0-9]*\+)?/\1([0-9]*\+)?", plain)
    return (match[1], match[2] or match[3] or "+") if match else None


def reference_text(label):
    """Use Unicode valences for a conventional metal reference and keep custom text."""
    if metal := metal_reference(label):
        symbol, charge = metal
        return f"{symbol}{charge.translate(SUPERSCRIPT)}/{symbol}"
    return label
