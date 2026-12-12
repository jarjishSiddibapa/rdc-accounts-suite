"""The animated loading mark: the company logo, plus the lines of its drawing, traced while something loads.

The logo is read from backend/data (never in Git) and the lines are worked out from it here, so no picture of the
logo is part of the code or the built pages. Without a logo file the pages fall back to the suite's own mark.
"""

from __future__ import annotations

import base64
import io
from collections import deque
from functools import lru_cache
from pathlib import Path

from app.config import DATA_DIR

PLACES = (DATA_DIR / "branding" / "logo.png", DATA_DIR / "rdc_balance_reminder" / "logo.png",
          DATA_DIR / "sales_invoice_assets" / "logo.png")
WIDTH = 360                      # the picture's width; the lines are given in the same units
_FINE = 2                        # the lines are traced on a picture this much bigger, to be smooth
_SHORTEST = 36                   # edge pixels (on the bigger picture) below which a line is a speck
_BANDS = 4                       # drawn left to right in this many waves
_AROUND = ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))      # clockwise from east


def logo_file() -> Path | None:
    return next((p for p in PLACES if p.is_file()), None)


def _blobs(flags: list[bool], w: int, h: int, around):
    """Every connected patch of True pixels, as lists of pixel numbers."""
    seen = bytearray(w * h)
    for start in range(w * h):
        if not flags[start] or seen[start]:
            continue
        seen[start] = 1
        blob, queue = [start], deque([start])
        while queue:
            y, x = divmod(queue.popleft(), w)
            for dx, dy in around:
                nx, ny = x + dx, y + dy
                k = ny * w + nx
                if 0 <= nx < w and 0 <= ny < h and flags[k] and not seen[k]:
                    seen[k] = 1
                    blob.append(k)
                    queue.append(k)
        yield blob


def _clear_paper(logo):
    """Make the white paper around the logo see-through, keeping the white inside the truck."""
    from PIL import Image, ImageDraw

    w, h = logo.size
    paper = Image.new("RGB", (w + 2, h + 2), (255, 255, 255))
    paper.paste(logo, (1, 1), logo)
    light = paper.convert("L").point(lambda v: 255 if v > 232 else 0)
    ImageDraw.floodfill(light, (0, 0), 128)                      # only the white that reaches the edge
    alpha = light.point(lambda v: 0 if v == 128 else 255).crop((1, 1, w + 1, h + 1))
    out = logo.copy()
    out.putalpha(Image.composite(logo.getchannel("A"), alpha, alpha))
    return out


def _outline(blob: list[int], w: int) -> list[tuple[int, int]]:
    """The blob's outer edge, walked clockwise (Moore neighbour tracing) from its topmost-leftmost pixel."""
    cells = {(k % w, k // w) for k in blob}
    start = min(cells, key=lambda p: (p[1], p[0]))
    path, here, came, first = [start], start, 4, None      # nothing lies west of the start
    for _ in range(len(cells) * 4):
        for turn in range(1, 9):
            d = (came + turn) % 8
            step = (here[0] + _AROUND[d][0], here[1] + _AROUND[d][1])
            if step in cells:
                break
        else:
            break                                          # a single pixel
        if here == start and step == first:
            break                                          # back at the start, going the same way again
        first = first or step
        came, here = (d + 4) % 8, step
        path.append(here)
    return path


def _simplify(points: list[tuple[int, int]], tolerance: float) -> list[tuple[int, int]]:
    """Ramer-Douglas-Peucker: drop the points that add nothing visible to the line."""
    if len(points) < 3:
        return points
    keep, stack = {0, len(points) - 1}, [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        (ax, ay), (bx, by) = points[a], points[b]
        length = ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5
        worst, at = 0.0, None
        for i in range(a + 1, b):
            px, py = points[i]
            away = abs((bx - ax) * (ay - py) - (ax - px) * (by - ay)) / length if length else \
                ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5
            if away > worst:
                worst, at = away, i
        if at is not None and worst > tolerance:
            keep.add(at)
            stack += [(a, at), (at, b)]
    return [points[i] for i in sorted(keep)]


def _strokes(logo, pad: int) -> list[dict]:
    """The lines of the drawing: round every patch of ink, and round every patch of paper shut inside it."""
    from PIL import Image

    big = logo.resize((logo.width * _FINE, logo.height * _FINE), Image.LANCZOS)
    edge = pad * _FINE
    w, h = big.width + 2 * edge, big.height + 2 * edge
    paper = Image.new("RGBA", (w, h), (255, 255, 255, 255))
    paper.alpha_composite(big, (edge, edge))
    ink = [v < 170 for v in paper.convert("L").tobytes()]
    edges = [_outline(blob, w) for blob in _blobs(ink, w, h, _AROUND)]
    for hole in _blobs([not v for v in ink], w, h, _AROUND[::2]):
        if hole[0]:                                          # the patch at pixel 0 is the paper around the logo
            edges.append(_outline(hole, w))
    strokes = []
    for points in edges:
        if len(points) < _SHORTEST:
            continue                                         # specks
        line = _simplify(points, 1.4)
        middle = sum(x for x, _ in points) / len(points)
        d = "M" + " L".join(f"{x / _FINE:g} {y / _FINE:g}" for x, y in line) + " Z"
        strokes.append({"d": d, "band": min(_BANDS - 1, int(middle / w * _BANDS))})
    return strokes


@lru_cache(maxsize=4)
def _build(path: str, changed: float) -> dict:
    from PIL import Image

    with Image.open(path) as source:
        logo = source.convert("RGBA")
    logo.thumbnail((WIDTH, WIDTH * 4))
    logo = _clear_paper(logo)
    pad = 8                                                  # room for the stroke around the edge
    strokes = _strokes(logo, pad)
    if not strokes:
        return {}
    picture = io.BytesIO()
    # a flat drawing in three colours: a palette is a third of the size and looks the same
    logo.quantize(colors=128, method=Image.Quantize.FASTOCTREE).save(picture, "PNG", optimize=True)
    return {"width": logo.width + 2 * pad, "height": logo.height + 2 * pad, "pad": pad,
            "logoWidth": logo.width, "logoHeight": logo.height, "strokes": strokes,
            "image": "data:image/png;base64," + base64.b64encode(picture.getvalue()).decode("ascii")}


def loader_mark() -> dict:
    """{} when there is no usable logo."""
    path = logo_file()
    if path is None:
        return {}
    try:
        return _build(str(path), path.stat().st_mtime)
    except (OSError, ValueError):
        return {}
