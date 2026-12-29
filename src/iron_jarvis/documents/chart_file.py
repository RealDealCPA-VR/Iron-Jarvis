"""A chart kept as a file (next leaps 34-c): ``<name>.chart.json``.

A chart in a reply (the ```chart fence, ``dashboard/lib/chartSpec.ts``) can be
saved as a file, opened on the canvas beside the chat, selected and changed
there, and put into a document. The file holds exactly the fence's JSON:

    {"type": "bar" | "line" | "pie" | "area" | "scatter" | "stacked" | "bar_line",
     "title": "...", "unit": "...", "labels": [...],
     "series": [{"name": "...", "values": [...]}], "x": [...]}

* ONE strict reader each side: :func:`clean_chart` here refuses in words
  whatever ``parseChartSpec`` refuses (an unknown key, a number written as a
  string, a value count that does not match the labels, NaN, a pie with two
  series or a negative slice) plus the 34-c rules: a scatter needs ``x`` (a
  number per label: where each point sits across), no other shape takes it,
  and a bar with line needs two series at least (its LAST series is the
  line). ``tests/test_leap34c_chart_file.py`` reads chartSpec.ts to check
  both sides name the same shapes and bounds.
* Saving one (``write_document`` with a ``.chart.json`` path) keeps versions
  like any canvas file; putting one in a document (``write_document`` with a
  line ``![title](sales.chart.json)``) draws it as a picture in a Word
  document or a web page (:func:`render_png`, Pillow, on this PC) and as a
  table of its numbers in any other kind of file, so nothing is lost.

BLOCKING (file reads, drawing): callers hop off the loop.
"""

from __future__ import annotations

import io
import json
import math
import re
from pathlib import Path
from typing import Any

CHART_SUFFIX = ".chart.json"
CHART_TYPES = ("bar", "line", "pie", "area", "scatter", "stacked", "bar_line")
MAX_LABELS = 50
MAX_SERIES = 6
MAX_TITLE = 120
MAX_UNIT = 24
MAX_NAME = 120
#: A chart file is small; anything larger is not a chart.
MAX_FILE_BYTES = 256 * 1024

_TOP_KEYS = {"type", "title", "unit", "labels", "series", "x"}
_SERIES_KEYS = {"name", "values"}

#: The shape of each chart in words (a version's line, the table's heading).
TYPE_WORDS = {
    "bar": "bar chart", "line": "line chart", "pie": "pie chart", "area": "area chart",
    "scatter": "scatter chart", "stacked": "stacked bar chart", "bar_line": "bar and line chart",
}

#: ``![title](<path>.chart.json)`` alone on a line (a Windows line end too):
#: where a document places a chart.
PLACE_RX = re.compile(r"^[ \t]*!\[([^\]\n]{0,200})\]\(\s*<?([^()<>\n]{1,1000}?\.chart\.json)>?\s*\)[ \t\r]*$", re.I | re.M)
#: The same picture of a chart anywhere else (in a list, inside a sentence):
#: no writer can draw it there, so it is refused, never dropped.
STRAY_RX = re.compile(r"!\[[^\]\n]{0,200}\]\(\s*<?([^()<>\n]{1,1000}?\.chart\.json)>?\s*\)", re.I)


class ChartRefused(ValueError):
    """Not a chart this app draws; the message says why, in words."""


def is_chart_file(path: "str | Path") -> bool:
    return Path(str(path)).name.lower().endswith(CHART_SUFFIX)


#: C15-B14: safe plotting magnitude bound so ``hi - lo`` and stacked sums never overflow.
MAX_ABS_VALUE = 1e150


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _in_plot_range(v: Any) -> bool:
    return _number(v) and abs(float(v)) <= MAX_ABS_VALUE


def _text(data: dict, key: str, cap: int) -> str:
    v = data.get(key)
    if v is None:
        return ""
    if not isinstance(v, str):
        raise ChartRefused(f"the chart's {key} must be words")
    v = v.strip()
    if len(v) > cap:
        raise ChartRefused(f"the chart's {key} is longer than {cap} characters")
    return v


def clean_chart(data: Any) -> "dict[str, Any]":
    """*data* as a chart, the keys in one order; :class:`ChartRefused` when
    anything would need guessing (the same rules as ``parseChartSpec``)."""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            raise ChartRefused("the chart is not JSON") from None
    if not isinstance(data, dict):
        raise ChartRefused("a chart is one JSON object: {type, title, unit, labels, series}")
    extra = sorted(set(data) - _TOP_KEYS)
    if extra:
        raise ChartRefused(f"a chart has no {extra[0]!r}")
    kind = data.get("type")
    if kind not in CHART_TYPES:
        raise ChartRefused(f"a chart's type is one of {', '.join(CHART_TYPES)}")
    title = _text(data, "title", MAX_TITLE)
    unit = _text(data, "unit", MAX_UNIT)
    labels = data.get("labels")
    if not isinstance(labels, list) or not 1 <= len(labels) <= MAX_LABELS or not all(isinstance(x, str) for x in labels):
        raise ChartRefused(f"a chart's labels are 1 to {MAX_LABELS} words")
    series = data.get("series")
    if not isinstance(series, list) or not 1 <= len(series) <= MAX_SERIES:
        raise ChartRefused(f"a chart has 1 to {MAX_SERIES} series")
    out_series = []
    for s in series:
        if not isinstance(s, dict) or set(s) - _SERIES_KEYS:
            raise ChartRefused("each series is {name, values}")
        name = s.get("name")
        if not isinstance(name, str) or len(name) > MAX_NAME:
            raise ChartRefused(f"a series' name is words, at most {MAX_NAME} characters")
        values = s.get("values")
        if not isinstance(values, list) or len(values) != len(labels) or not all(_number(v) for v in values):
            raise ChartRefused("each series has one plain number per label")
        if not all(_in_plot_range(v) for v in values):
            raise ChartRefused("chart numbers must be between -1e150 and 1e150")
        out_series.append({"name": name.strip(), "values": list(values)})
    x = data.get("x")
    if kind == "scatter":
        if not isinstance(x, list) or len(x) != len(labels) or not all(_number(v) for v in x):
            raise ChartRefused("a scatter chart needs x: one plain number per label")
        if not all(_in_plot_range(v) for v in x):
            raise ChartRefused("chart numbers must be between -1e150 and 1e150")
    elif x is not None:
        raise ChartRefused("only a scatter chart takes x")
    if kind == "pie":
        vals = out_series[0]["values"]
        if len(out_series) != 1 or any(v < 0 for v in vals) or not any(v > 0 for v in vals):
            raise ChartRefused("a pie chart has one series of numbers that are not below zero, one above it")
    if kind == "bar_line" and len(out_series) < 2:
        raise ChartRefused("a bar and line chart has two series at least (the last is the line)")
    out: dict[str, Any] = {"type": kind}
    if title:
        out["title"] = title
    if unit:
        out["unit"] = unit
    out["labels"] = list(labels)
    out["series"] = out_series
    if kind == "scatter":
        out["x"] = list(x)
    return out


def chart_bytes(chart: "dict[str, Any]") -> bytes:
    """A clean chart as the file holds it (two-space JSON, one line end)."""
    return (json.dumps(clean_chart(chart), ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def read_chart(path: "str | Path") -> "dict[str, Any]":
    """The chart in *path*; :class:`ChartRefused` (or ``OSError``) when it is
    not one."""
    p = Path(str(path))
    if p.stat().st_size > MAX_FILE_BYTES:
        raise ChartRefused("this file is too large to be a chart")
    raw = p.read_bytes().decode("utf-8-sig", "replace")
    return clean_chart(raw)


def title_of(chart: "dict[str, Any]") -> str:
    return str(chart.get("title") or "").strip() or TYPE_WORDS[chart["type"]].capitalize()


def _fmt(v: float) -> str:
    fv = float(v)
    if not math.isfinite(fv):
        return "0"
    av = abs(fv)
    if av >= 1e12 or (0 < av < 1e-4):
        return f"{fv:.4g}"
    if fv.is_integer():
        return f"{int(fv):,}"
    return f"{fv:,.4f}".rstrip("0").rstrip(".")


def chart_compare(path: "str | Path") -> "tuple[list[str], str]":
    """The chart line by line for Compare (``blocks.compare_read``): its
    shape, title, unit, series, and each label's numbers. A file that is not
    a chart reads as its own lines. ``unread`` is one word: these lines say
    everything a chart holds."""
    p = Path(str(path))
    try:
        c = read_chart(p)
    except (ChartRefused, OSError):
        try:
            text = p.read_bytes()[:MAX_FILE_BYTES].decode("utf-8", "replace")
        except OSError:
            text = ""
        return [f"Not a chart: {line}" for line in text.splitlines()], "chart"
    lines = [f"Shape: {TYPE_WORDS[c['type']]}", f"Title: {c.get('title', '')}"]
    if c.get("unit"):
        lines.append(f"Unit: {c['unit']}")
    lines.append("Series: " + ", ".join(s["name"] or f"Series {i + 1}" for i, s in enumerate(c["series"])))
    for i, label in enumerate(c["labels"]):
        nums = ", ".join(
            f"{s['name'] or f'Series {j + 1}'} {_fmt(s['values'][i])}" for j, s in enumerate(c["series"])
        )
        at = f" (at {_fmt(c['x'][i])})" if c["type"] == "scatter" else ""
        lines.append(f"{label}{at}: {nums}")
    return lines, "chart"


def chart_table(chart: "dict[str, Any]") -> str:
    """The chart's numbers as a markdown table under its title in bold: what a
    file that cannot hold a picture gets, so nothing is lost."""

    def cell(v: Any) -> str:
        return str(v).replace("|", "\\|").replace("\n", " ")

    head = ["Label"] + (["Position"] if chart["type"] == "scatter" else []) + [
        s["name"] or f"Series {i + 1}" for i, s in enumerate(chart["series"])
    ]
    rows = []
    for i, label in enumerate(chart["labels"]):
        row = [cell(label)]
        if chart["type"] == "scatter":
            row.append(_fmt(chart["x"][i]))
        row += [_fmt(s["values"][i]) for s in chart["series"]]
        rows.append(row)
    unit = f" ({chart['unit']})" if chart.get("unit") else ""
    lines = [f"**{cell(title_of(chart))}{cell(unit)}**", "", "| " + " | ".join(cell(h) for h in head) + " |",
             "|" + "---|" * len(head)]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(lines)


# ------------------------------------------------------------------ drawing ---

_COLOURS = [(37, 99, 235), (147, 51, 234), (217, 119, 6), (22, 163, 74), (220, 38, 38), (8, 145, 178)]
_INK = (31, 41, 55)
_SOFT = (107, 114, 128)
_GRID = (229, 231, 235)


def nice_ticks(lo: float, hi: float, target: int = 5) -> "list[float]":
    """Axis ticks on round numbers (the same rule as ``chartSpec.niceTicks``)."""
    if not (math.isfinite(lo) and math.isfinite(hi)):
        return [0.0, 1.0]
    if lo > hi:
        lo, hi = hi, lo
    if lo == hi:
        if lo == 0:
            return [0.0, 1.0]
        pad = abs(lo) * 0.5
        if not math.isfinite(pad) or pad <= 0:
            return [0.0, 1.0]
        new_lo, new_hi = lo - pad, hi + pad
        if not (math.isfinite(new_lo) and math.isfinite(new_hi)) or new_lo == new_hi:
            return [lo, hi]
        lo, hi = new_lo, new_hi
    span = hi - lo
    if not math.isfinite(span) or span <= 0:
        return [lo, hi]
    rough = span / max(1, target)
    if not math.isfinite(rough) or rough <= 0:
        return [lo, hi]
    try:
        mag = 10.0 ** math.floor(math.log10(rough))
    except (ValueError, OverflowError):
        return [lo, hi]
    if not math.isfinite(mag) or mag <= 0:
        return [lo, hi]
    norm = rough / mag
    if not math.isfinite(norm) or norm <= 0:
        return [lo, hi]
    step = (1 if norm <= 1 else 2 if norm <= 2 else 2.5 if norm <= 2.5 else 5 if norm <= 5 else 10) * mag
    if not math.isfinite(step) or step <= 0:
        return [lo, hi]
    try:
        start = math.floor(lo / step + 1e-9) * step
        end = math.ceil(hi / step - 1e-9) * step
    except (ValueError, OverflowError):
        return [lo, hi]
    if not (math.isfinite(start) and math.isfinite(end)):
        return [lo, hi]
    use_round = abs(step) >= 1e-9
    ticks: list[float] = []
    v = start
    while v <= end + step / 2 and len(ticks) < 100:
        ticks.append(round(v, 10) if use_round else v)
        nxt = v + step
        if not math.isfinite(nxt) or nxt <= v:
            break
        v = nxt
    if len(ticks) < 2:
        extra = start + step
        if math.isfinite(extra) and (not ticks or extra > ticks[-1]):
            ticks.append(round(extra, 10) if use_round else extra)
        else:
            return [lo, hi]
    return ticks


def _font(size: int) -> Any:
    from PIL import ImageFont

    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # an older Pillow draws its one small font
        return ImageFont.load_default()


def _range(chart: "dict[str, Any]") -> "tuple[float, float]":
    kind = chart["type"]
    if kind == "stacked":
        n = len(chart["labels"])
        ups = [sum(max(0, s["values"][i]) for s in chart["series"]) for i in range(n)]
        downs = [sum(min(0, s["values"][i]) for s in chart["series"]) for i in range(n)]
        return min(0.0, min(downs)), max(0.0, max(ups))
    vals = [v for s in chart["series"] for v in s["values"]]
    lo, hi = float(min(vals)), float(max(vals))
    if kind in ("bar", "area", "bar_line"):
        lo, hi = min(0.0, lo), max(0.0, hi)
    return lo, hi


def render_png(chart: "dict[str, Any]", width: int = 1200, height: int = 720) -> bytes:
    """The chart drawn as a PNG on this PC (Pillow): every shape the canvas
    draws, its title, its axis and its legend. Nothing leaves the PC."""
    from PIL import Image, ImageDraw

    c = clean_chart(chart)
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img, "RGBA")
    title_font, font, small = _font(30), _font(20), _font(18)
    title = title_of(c) + (f" ({c['unit']})" if c.get("unit") else "")
    draw.text((32, 22), title, fill=_INK, font=title_font)
    kind = c["type"]
    series = c["series"]
    labels = c["labels"]
    legend = len(series) > 1 or kind == "bar_line"
    top, bottom = 82, height - (110 if legend else 64)
    if kind == "pie":
        _pie(draw, c, top, bottom, width, font)
        return _png(img)
    if kind == "scatter":
        xlo, xhi = float(min(c["x"])), float(max(c["x"]))
        xticks = nice_ticks(xlo, xhi, 6)
    lo, hi = _range(c)
    ticks = nice_ticks(lo, hi, 5)
    t0, t1 = ticks[0], ticks[-1]
    tick_words = [_fmt(t) for t in ticks]
    right = width - 32
    max_left = max(48.0, right - 120.0)
    left = min(24 + max(draw.textlength(w, font=small) for w in tick_words), max_left)
    plot_w = max(1.0, right - left)

    def y(v: float) -> float:
        return bottom - (v - t0) / ((t1 - t0) or 1) * (bottom - top)

    for t, w in zip(ticks, tick_words):
        yy = y(t)
        draw.line([(left, yy), (right, yy)], fill=(156, 163, 175) if t == 0 else _GRID, width=2 if t == 0 else 1)
        draw.text((left - 10, yy), w, fill=_SOFT, font=small, anchor="rm")
    n = len(labels)
    slot = plot_w / n
    base = y(min(max(0.0, t0), t1))

    def cx(i: int) -> float:
        return left + (i + 0.5) * slot

    if kind == "scatter":
        x0, x1 = xticks[0], xticks[-1]

        def sx(v: float) -> float:
            return left + (v - x0) / ((x1 - x0) or 1) * plot_w

        for t in xticks:
            draw.text((sx(t), bottom + 12), _fmt(t), fill=_SOFT, font=small, anchor="mt")
        for j, s in enumerate(series):
            col = _COLOURS[j % len(_COLOURS)]
            for i, v in enumerate(s["values"]):
                px, py = sx(c["x"][i]), y(v)
                draw.ellipse([px - 7, py - 7, px + 7, py + 7], fill=col + (220,), outline=(255, 255, 255))
    else:
        every = max(1, math.ceil(n / max(1, int(plot_w // 90))))
        for i, label in enumerate(labels):
            if i % every == 0:
                words = label if draw.textlength(label, font=small) <= slot * every - 6 else label[: max(3, int(slot * every / 11))] + "…"
                draw.text((cx(i), bottom + 12), words, fill=_SOFT, font=small, anchor="mt")
        bars = series[:-1] if kind == "bar_line" else series if kind in ("bar",) else []
        if bars:
            inner = slot * 0.74
            bw = inner / len(bars)
            for j, s in enumerate(bars):
                col = _COLOURS[j % len(_COLOURS)]
                for i, v in enumerate(s["values"]):
                    x0 = left + i * slot + (slot - inner) / 2 + j * bw
                    yv = y(v)
                    bx0 = x0 + 1
                    bx1 = max(bx0, x0 + bw - 1)
                    draw.rectangle([bx0, min(base, yv), bx1, max(base, yv)], fill=col)
        if kind == "stacked":
            inner = slot * 0.6
            for i in range(n):
                up = down = 0.0
                x0 = left + i * slot + (slot - inner) / 2
                for j, s in enumerate(series):
                    v = s["values"][i]
                    col = _COLOURS[j % len(_COLOURS)]
                    if v >= 0:
                        a, b = y(up), y(up + v)
                        up += v
                    else:
                        a, b = y(down), y(down + v)
                        down += v
                    draw.rectangle([x0, min(a, b), x0 + inner, max(a, b)], fill=col)
        lines = [(len(series) - 1, series[-1])] if kind == "bar_line" else list(enumerate(series)) if kind in ("line", "area") else []
        for j, s in lines:
            col = _COLOURS[j % len(_COLOURS)]
            pts = [(cx(i), y(v)) for i, v in enumerate(s["values"])]
            if kind == "area":
                draw.polygon([(pts[0][0], base), *pts, (pts[-1][0], base)], fill=col + (70,))
            if len(pts) > 1:
                draw.line(pts, fill=col, width=4, joint="curve")
            for px, py in pts:
                draw.ellipse([px - 5, py - 5, px + 5, py + 5], fill=col, outline=(255, 255, 255))
    if legend:
        x = left
        yy = height - 52
        for j, s in enumerate(series):
            col = _COLOURS[j % len(_COLOURS)]
            name = s["name"] or f"Series {j + 1}"
            if kind == "bar_line" and j == len(series) - 1:
                draw.line([(x, yy + 10), (x + 22, yy + 10)], fill=col, width=4)
            else:
                draw.rectangle([x, yy, x + 22, yy + 20], fill=col)
            draw.text((x + 30, yy + 10), name, fill=_INK, font=small, anchor="lm")
            x += 30 + draw.textlength(name, font=small) + 34
            if x > width - 120:
                break
    return _png(img)


def _pie(draw: Any, c: "dict[str, Any]", top: int, bottom: int, width: int, font: Any) -> None:
    vals = c["series"][0]["values"]
    total = float(sum(vals))
    if not math.isfinite(total) or total <= 0:
        return
    r = min((bottom - top) / 2, width * 0.22)
    cx, cy = 40 + r, top + (bottom - top) / 2
    angle = -90.0
    for i, v in enumerate(vals):
        if v <= 0:
            continue
        sweep = v / total * 360.0
        col = _COLOURS[i % len(_COLOURS)]
        if sweep >= 359.999:
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=col)
        else:
            draw.pieslice([cx - r, cy - r, cx + r, cy + r], angle, angle + sweep, fill=col, outline=(255, 255, 255))
        angle += sweep
    x = cx + r + 48
    yy = top + 8
    for i, label in enumerate(c["labels"]):
        col = _COLOURS[i % len(_COLOURS)]
        draw.rectangle([x, yy, x + 20, yy + 20], fill=col)
        share = round(vals[i] / total * 100)
        draw.text((x + 30, yy + 10), f"{label}: {_fmt(vals[i])} ({share}%)", fill=_INK, font=font, anchor="lm")
        yy += 32
        if yy > bottom:
            break


def _png(img: Any) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


__all__ = [
    "CHART_SUFFIX",
    "CHART_TYPES",
    "ChartRefused",
    "PLACE_RX",
    "STRAY_RX",
    "chart_bytes",
    "chart_compare",
    "chart_table",
    "clean_chart",
    "is_chart_file",
    "read_chart",
    "render_png",
    "title_of",
]
