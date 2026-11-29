"""Molar mass of battery-material formulas using standard atomic weights."""

from math import isfinite
import re

# CIAAW, Abridged Standard Atomic Weights 2024, nominal values in g/mol.
# https://ciaaw.org/abridged-atomic-weights.htm
# Elements without a standard atomic weight are deliberately omitted.
WEIGHTS = {
    "H": 1.0080, "He": 4.0026, "Li": 6.94, "Be": 9.0122, "B": 10.81,
    "C": 12.011, "N": 14.007, "O": 15.999, "F": 18.998, "Ne": 20.180,
    "Na": 22.990, "Mg": 24.305, "Al": 26.982, "Si": 28.085, "P": 30.974,
    "S": 32.06, "Cl": 35.45, "Ar": 39.95, "K": 39.098, "Ca": 40.078,
    "Sc": 44.956, "Ti": 47.867, "V": 50.942, "Cr": 51.996, "Mn": 54.938,
    "Fe": 55.845, "Co": 58.933, "Ni": 58.693, "Cu": 63.546, "Zn": 65.38,
    "Ga": 69.723, "Ge": 72.630, "As": 74.922, "Se": 78.971, "Br": 79.904,
    "Kr": 83.798, "Rb": 85.468, "Sr": 87.62, "Y": 88.906, "Zr": 91.222,
    "Nb": 92.906, "Mo": 95.95, "Ru": 101.07, "Rh": 102.91, "Pd": 106.42,
    "Ag": 107.87, "Cd": 112.41, "In": 114.82, "Sn": 118.71, "Sb": 121.76,
    "Te": 127.60, "I": 126.90, "Xe": 131.29, "Cs": 132.91, "Ba": 137.33,
    "La": 138.91, "Ce": 140.12, "Pr": 140.91, "Nd": 144.24, "Sm": 150.36,
    "Eu": 151.96, "Gd": 157.25, "Tb": 158.93, "Dy": 162.50, "Ho": 164.93,
    "Er": 167.26, "Tm": 168.93, "Yb": 173.05, "Lu": 174.97, "Hf": 178.49,
    "Ta": 180.95, "W": 183.84, "Re": 186.21, "Os": 190.23, "Ir": 192.22,
    "Pt": 195.08, "Au": 196.97, "Hg": 200.59, "Tl": 204.38, "Pb": 207.2,
    "Bi": 208.98, "Th": 232.04, "Pa": 231.04, "U": 238.03,
}

SUBSCRIPTS = str.maketrans("₀₁₂₃₄₅₆₇₈₉⁄", "0123456789/")
DECIMAL = r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
TOKEN = re.compile(rf"[A-Z][a-z]?|[()]|{DECIMAL}(?:/{DECIMAL})?")


def molar_mass(formula: str) -> float:
    """Sum an elemental formula with parentheses and positive decimal/fractional counts."""
    text = formula.strip().translate(SUBSCRIPTS)
    if not text or len(text) > 120:
        raise ValueError("Enter a chemical formula of up to 120 characters.")
    tokens = TOKEN.findall(text)
    if "".join(tokens) != text:
        raise ValueError("Use element symbols, numbers, fractions and parentheses in the formula.")
    groups = [0.]
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token == "(":
            groups.append(0.)
            continue
        if token == ")":
            if len(groups) == 1 or groups[-1] == 0:
                raise ValueError("Use balanced, non-empty parentheses in the formula.")
            mass = groups.pop()
        elif token[0].isalpha():
            if token not in WEIGHTS:
                raise ValueError(f"Unknown element or no standard atomic weight for {token}.")
            mass = WEIGHTS[token]
        else:
            raise ValueError("A stoichiometric count must follow an element or a group.")

        if index < len(tokens) and tokens[index][0] in "0123456789.":
            numerator, _, denominator = tokens[index].partition("/")
            count, divisor = float(numerator), float(denominator or 1)
            if count <= 0 or divisor <= 0:
                raise ValueError("Stoichiometric counts and fraction denominators must be positive.")
            mass *= count / divisor
            index += 1
        groups[-1] += mass
    if len(groups) != 1:
        raise ValueError("Close every opening parenthesis in the formula.")
    if not isfinite(groups[0]) or groups[0] <= 0:
        raise ValueError("The formula must have a finite, positive molar mass.")
    return groups[0]
