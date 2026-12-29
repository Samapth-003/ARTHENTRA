"""Turn PDF characters into upright words and table rows."""

from __future__ import annotations

import pdfplumber


def lines_of(words: list[dict], tolerance: float = 2.5) -> list[list[dict]]:
    lines: list[list[dict]] = []
    for word in sorted(words, key=lambda w: (w["bottom"], w["x0"])):
        if lines and abs(lines[-1][0]["bottom"] - word["bottom"]) <= tolerance:
            lines[-1].append(word)
        else:
            lines.append([word])
    return [sorted(line, key=lambda w: w["x0"]) for line in lines]


def page_words(page) -> list[dict]:
    """Words in reading order, whatever way the table was turned on the page.

    Some tables run sideways or upside down, and many are set with a hair of rotation
    (about 1e-8) that makes PDF tools read every letter as its own word. Coordinates
    are turned upright before words are formed.
    """
    chars = page.chars
    turned = [c for c in chars if abs(c["matrix"][1]) > abs(c["matrix"][0])]
    if len(turned) > len(chars) / 2:
        chars, upwards = turned, turned[0]["matrix"][1] > 0

        def place(c):
            if upwards:
                return page.height - c["bottom"], page.height - c["top"], c["x0"], c["x1"]
            return c["top"], c["bottom"], page.width - c["x1"], page.width - c["x0"]
    elif chars and sum(c["matrix"][0] < 0 for c in chars) > len(chars) / 2:

        def place(c):
            return (page.width - c["x1"], page.width - c["x0"], page.height - c["bottom"], page.height - c["top"])
    else:

        def place(c):
            return c["x0"], c["x1"], c["top"], c["bottom"]

    upright = []
    for c in chars:
        x0, x1, top, bottom = place(c)
        upright.append({**c, "x0": x0, "x1": x1, "top": top, "bottom": bottom, "doctop": top, "upright": True})
    return pdfplumber.utils.extract_words(upright, x_tolerance=1.5)
