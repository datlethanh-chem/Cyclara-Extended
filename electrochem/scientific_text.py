"""Small, backend-neutral vocabulary for scientific label text."""
from html import escape
import re

_SCRIPT = re.compile(r"<(sub|sup)>([^<>]*)</\1>")
_SUP = "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾"
_SUB = "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎"
_PLAIN = "0123456789+-=()"


def qt_text(text):
    return re.sub(
        r"&lt;(sub|sup)&gt;([^<>]*?)&lt;/\1&gt;", r"<\1>\2</\1>", escape(text))


def mpl_text(text):
    # Keep inherited Matplotlib math labels, while supporting Unicode units and
    # the two literal formatting tags written by the Qt editors.
    for kind, alphabet in (("sup", _SUP), ("sub", _SUB)):
        text = re.sub(f"[{alphabet}]+",
                      lambda m: f"<{kind}>{m[0].translate(str.maketrans(alphabet, _PLAIN))}</{kind}>", text)
    if not _SCRIPT.search(text):
        return text
    def script(match):
        body = re.sub(r"[^\w+\-=(). /%µμ°]", "", match[2]).strip().replace("_", " ").replace(" ", r"\;").replace("%", r"\%")
        marker = "_" if match[1] == "sub" else "^"
        return rf"${{}}{marker}{{\mathdefault{{{body}}}}}$" if body else ""
    return _SCRIPT.sub(script, text)


def decorate(artist, text=None, *, family="", size=None, color="", bold=None, italic=None):
    if text is not None:
        artist._cyclara_text = text
        formatted = mpl_text(text)
        artist.set_text(formatted)
        math = formatted != text
        if math and "$" in text:
            formatted = mpl_text(text.replace("$", r"\$"))
        artist.set_parse_math(math)
    artist.update({k: v for k, v in {
        "fontfamily": family, "fontsize": size, "color": color,
        "fontweight": None if bold is None else "bold" if bold else "normal",
        "fontstyle": None if italic is None else "italic" if italic else "normal",
    }.items() if v not in ("", None)})
