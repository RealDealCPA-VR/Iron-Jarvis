"""H-37 part E (34-c validator): "placed N chart(s)" on a web page is said only
of a picture a browser DRAWS.

The read-back after a web page is written (``documents/tools.
_html_pictures_drawn``) set aside only comments, scripts and a few other
parts, by a pattern, so it counted an ``<img>`` a browser does not show:
inside a multi-line attribute value (either quote), under ``hidden`` or
``display:none``, after ``<plaintext>``, as a ``<video>`` or ``<canvas>``
fallback. Now the page is parsed (``html.parser``) and only a picture a
browser draws is counted; anything else refuses the write in words and puts
the file back. And a whole page that starts with a byte-order mark, an
``<?xml …?>`` line or a comment is a whole page (``writers.is_whole_page``):
written as it is, its own HTML never shown as text.
"""

from __future__ import annotations

import pytest

from tests import test_leap34c_chart_file as _base
from tests.test_leap34c_chart_file import _IMG, SALES, write

app = _base.app  # the 34-c fixture, used by name

REFUSED = "the chart sales.chart.json could not be put in the page as a picture"


def _page(inner: str, head: str = "") -> str:
    return f"<!DOCTYPE html><html><head>{head}</head><body>\n<p>Before.</p>\n{inner}\n<p>After.</p></body></html>"


def _refused(app, name: str, content: str) -> None:
    _a, platform, ctx, ws = app
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    res = write(platform, ctx, {"path": name, "content": content})
    assert not res.ok, f"{name}: said placed of a picture a browser does not draw"
    assert REFUSED in res.error and "nothing was written" in res.error
    assert not (ws / name).exists(), "the file was put back (none)"


CHART = "\n![Sales](sales.chart.json)\n"


def test_the_control_a_chart_in_the_page_itself_is_placed(app):
    _a, platform, ctx, ws = app
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    for name, inner in (("plain.html", CHART), ("div.html", f"<div>{CHART}</div>"),
                        ("open.html", f"<details open><summary>Chart</summary>{CHART}</details>"),
                        ("picture.html", f"<picture>{CHART}</picture>")):
        res = write(platform, ctx, {"path": name, "content": _page(inner)})
        assert res.ok and "placed 1 chart(s) from sales.chart.json" in res.output, (name, res.error)
        assert (ws / name).read_text(encoding="utf-8").count(_IMG) == 1


def test_a_chart_inside_a_double_quoted_attribute_value_is_refused(app):
    _refused(app, "attr2.html", _page(f'<div title="{CHART}">x</div>'))


def test_a_chart_inside_a_single_quoted_attribute_value_is_refused(app):
    _refused(app, "attr1.html", _page(f"<div title='{CHART}'>x</div>"))


def test_a_chart_under_hidden_is_refused(app):
    _refused(app, "hidden.html", _page(f"<section><div hidden>{CHART}</div></section>"))


def test_a_chart_under_display_none_is_refused(app):
    _refused(app, "none.html", _page(f'<div style="color: red; DISPLAY : none">{CHART}</div>'))


def test_a_chart_under_visibility_hidden_is_refused(app):
    _refused(app, "invisible.html", _page(f'<div style="visibility:hidden">{CHART}</div>'))


def test_a_chart_on_a_page_whose_style_sheet_hides_things_is_refused(app):
    """A style sheet that hides anything: which elements it hides is not
    worked out, so nothing on the page is counted as drawn."""
    _refused(app, "sheet.html", _page(CHART, head="<style>.later { display: none }</style>"))


def test_a_chart_after_plaintext_is_refused(app):
    _refused(app, "plaintext.html", _page(f"<plaintext>{CHART}"))


def test_a_chart_as_a_videos_fallback_is_refused(app):
    _refused(app, "video.html", _page(f"<video>{CHART}</video>"))


def test_a_chart_as_a_canvases_fallback_is_refused(app):
    _refused(app, "canvas.html", _page(f"<canvas>{CHART}</canvas>"))


def test_a_chart_in_a_closed_details_is_refused(app):
    _refused(app, "details.html", _page(f"<details><summary>More</summary>{CHART}</details>"))


def test_a_chart_inside_a_svg_is_refused(app):
    _refused(app, "svg.html", _page(f"<svg>{CHART}</svg>"))


def test_a_chart_a_script_still_holds_by_its_escape_is_refused(app):
    """``<!--<script>`` inside a script keeps the next ``</script>`` in the
    script for a browser: what follows is still script text."""
    _refused(app, "escaped.html", _page(f"<script><!--<script></script>{CHART}</script>"))


# --------------------------------------------------------------------------- #
# a whole page is a whole page, whatever comes before its first tag
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("lead", ["﻿", '<?xml version="1.0" encoding="utf-8"?>\n',
                                  "<!-- made by hand -->\n", "﻿  <!-- a -->\n<!-- b -->\n"])
def test_a_whole_page_that_starts_with_a_mark_a_declaration_or_a_comment_is_written_as_it_is(app, lead):
    _a, platform, ctx, ws = app
    page = lead + "<!DOCTYPE html><html><body><p>Hello.</p></body></html>"
    res = write(platform, ctx, {"path": "whole.html", "content": page})
    assert res.ok, res.error
    text = (ws / "whole.html").read_text(encoding="utf-8")
    assert "&lt;p&gt;" not in text and "<p>Hello.</p>" in text, "the page's own HTML is not shown as text"
    assert text.count("<html") == 1, "not wrapped in a second page"
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    res = write(platform, ctx, {"path": "chart.html", "content": lead + _page(CHART)})
    assert res.ok and "placed 1 chart(s)" in res.output, res.error
    assert (ws / "chart.html").read_text(encoding="utf-8").count(_IMG) == 1


# --------------------------------------------------------------------------- #
# what the read-back cannot read refuses too, and says why
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name,content,why", [
    ("script.html", _page(CHART + "<script>document.body.innerHTML = ''</script>"), "a script on the page"),
    ("onload.html", _page(f'<div onclick="x()">{CHART}</div>'), "a script on the page"),
    ("linked.html", _page(CHART, head='<link rel="stylesheet" href="hide.css">'), "a style sheet the page links"),
    ("escaped-css.html", _page(f'<div style="\\64isplay: none">{CHART}</div>'), "cannot be read"),
    ("order.html", _page(f"<div hidden><span></div>{CHART}"), "out of order"),
])
def test_a_page_whose_pictures_cannot_be_read_back_refuses_and_says_why(app, name, content, why):
    _refused(app, name, content)
    _a, platform, ctx, _ws = app
    res = write(platform, ctx, {"path": name, "content": content})
    assert why in res.error, res.error


def test_a_css_comment_does_not_hide_display_none(app):
    _refused(app, "comment-css.html", _page(f'<div style="display:/* x */none">{CHART}</div>'))


# --------------------------------------------------------------------------- #
# H-37 review: more parts a browser never draws, and parts it closes itself
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name,content", [
    ("datalist.html", _page(f'<datalist id="d">{CHART}</datalist>')),
    ("rp.html", _page(f"<ruby>Sales<rp>{CHART}</rp><rt>s</rt></ruby>")),
    ("frameset.html", f"<!DOCTYPE html><html><head></head><frameset>{CHART}</frameset></html>"),
    # Left open, but inside a part a browser reads as text: still not drawn.
    ("head-noscript.html", f"<!DOCTYPE html><html><head><noscript><div>{CHART}</div></noscript></head></html>"),
    ("p-noscript.html", _page(f"<p><noscript><div>{CHART}</div></noscript></p>")),
])
def test_a_chart_in_a_part_the_browser_never_draws_is_refused(app, name, content):
    _refused(app, name, content)


@pytest.mark.parametrize("name,content", [
    ("open-head.html", f"<!DOCTYPE html><html><head><title>t</title><body>{CHART}</body></html>"),
    ("open-head-div.html", f"<!DOCTYPE html><html><head><meta charset=utf-8><div>{CHART}</div></html>"),
    ("open-p.html", _page(f"<p hidden>A note.<div>{CHART}</div>")),
])
def test_a_chart_after_a_part_the_browser_closes_itself_is_placed(app, name, content):
    """``</head>`` and ``</p>`` may be left out: the browser closes the head
    at the first part of the body and a paragraph at the next block, so the
    chart after them is drawn and is said placed (not a wrong refusal)."""
    _a, platform, ctx, ws = app
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    res = write(platform, ctx, {"path": name, "content": content})
    assert res.ok and "placed 1 chart(s) from sales.chart.json" in res.output, (name, res.error)


# --------------------------------------------------------------------------- #
# H-37 review round 2: opacity written as a percentage or a filter, and a
# <picture> whose <source> the browser may show instead of its <img>
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name,content", [
    ("opacity-percent.html", _page(f'<div style="opacity:0%">{CHART}</div>')),
    ("filter-opacity.html", _page(f'<div style="filter: opacity(0)">{CHART}</div>')),
    ("filter-opacity-percent.html", _page(f'<div style="filter:blur(1px) opacity(0%)">{CHART}</div>')),
])
def test_a_chart_made_invisible_by_opacity_however_written_is_refused(app, name, content):
    _refused(app, name, content)


def test_a_chart_a_picture_may_swap_for_its_sources_image_is_refused_and_says_why(app):
    content = _page(f'<picture><source srcset="other.png">{CHART}</picture>')
    _refused(app, "picture-source.html", content)
    _a, platform, ctx, _ws = app
    res = write(platform, ctx, {"path": "picture-source.html", "content": content})
    assert "the page lets the browser choose another image" in res.error, res.error


def test_a_chart_half_faded_is_still_placed(app):
    """The control: ``opacity:0.5`` and ``filter: opacity(50%)`` show it."""
    _a, platform, ctx, _ws = app
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    for name, style in (("half.html", "opacity:0.5"), ("half-filter.html", "filter: opacity(50%)")):
        res = write(platform, ctx, {"path": name, "content": _page(f'<div style="{style}">{CHART}</div>')})
        assert res.ok and "placed 1 chart(s) from sales.chart.json" in res.output, (name, res.error)
