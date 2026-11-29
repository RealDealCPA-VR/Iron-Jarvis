"""Problem reports, Phase 2b: stable problem ids and the report builder.

* a problem id is a name written in Iron Jarvis's source (``failure_kind``'s
  shape tables, or an error class + module for a fault), never the error's
  own text, a path or a user's folder;
* a report is fixed fields only; a field that does not fit is refused;
* the preview is exactly what the new-issue link carries;
* a shipped id is never renamed without an alias.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from iron_jarvis.harness import failure_kind as FK
from iron_jarvis.improve import problem_report as PR

FIX = Path(__file__).parent / "fixtures"
ROWS = json.loads((FIX / "failure_shapes.json").read_text(encoding="utf-8"))["rows"]
SHIPPED = json.loads((FIX / "shape_ids.json").read_text(encoding="utf-8"))["ids"]
CODE_IDS = {f"model.{i}" for i, _p in FK.MODEL_SHAPES} | {f"missing.{i}" for i, _p in FK.MISSING_SHAPES}

SECRET_TRACE = (
    "Traceback (most recent call last):\n"
    '  File "C:/Users/pat.smith/Clients/Acme/iron_jarvis/tools/web.py", line 12, in run\n'
    '  File "C:/Users/pat.smith/Clients/Acme/iron_jarvis/documents/readers.py", line 88, in _read\n'
    "ValueError: could not read Acme-2025-statement.pdf for pat.smith"
)


# ---- problem ids ------------------------------------------------------------
@pytest.mark.parametrize("row", ROWS, ids=[f"{r['tool']}-{r['kind']}-{i}" for i, r in enumerate(ROWS)])
def test_every_known_shape_has_an_id_only_when_it_is_reportable(row):
    got = FK.shape_id(row["tool"], row["args"], row["error"])
    if row["kind"] in ("model", "missing"):
        assert got in CODE_IDS, got
        assert got.startswith(row["kind"] + ".")
    elif row["kind"] == "harness":
        assert got.startswith("harness.")
    else:
        assert got == ""


def test_a_fault_is_named_by_its_error_class_and_module_never_its_message_or_folder():
    got = FK.shape_id("web_fetch", {}, SECRET_TRACE)
    assert got == "harness.ValueError@documents.readers"
    for word in ("pat", "smith", "acme", "clients", "statement", "users", "88", "_read"):
        assert word not in got.lower(), word


def test_a_named_internal_error_without_a_trace_is_one_id():
    assert FK.shape_id("read_file", {}, "internal error: the reader returned nothing") == "harness.internal"


def test_no_id_ever_carries_text_from_the_error():
    error = "`old` text was not found in C:/Users/pat.smith/secret-plan.md near 'launch codes'"
    assert FK.shape_id("edit_file", {}, error) == "model.old_not_found"


# ---- aliases ---------------------------------------------------------------
def test_every_shipped_id_still_exists_or_has_an_alias():
    gone = [i for i in SHIPPED if i not in CODE_IDS and i not in PR.PROBLEM_ALIASES]
    assert not gone, f"renamed or removed without an alias in PROBLEM_ALIASES: {gone}"
    assert all(PR.current_problem(i) in CODE_IDS for i in PR.PROBLEM_ALIASES)


def test_every_id_in_the_code_is_in_the_shipped_list():
    new = sorted(CODE_IDS - set(SHIPPED))
    assert not new, f"add these to tests/fixtures/shape_ids.json: {new}"


def test_an_old_id_reports_as_the_new_one_and_is_still_found(monkeypatch):
    monkeypatch.setattr(PR, "PROBLEM_ALIASES", {"model.text_missing": "model.old_not_found"})
    r = PR.make_report("edit_file", "model", "model.text_missing", 3, 7, version="1.614.0", os="Windows 11")
    assert r.problem == "model.old_not_found"
    fps = PR.known_fingerprints("edit_file", "model", "model.old_not_found")
    assert fps == [PR.fingerprint("edit_file", "model", "model.old_not_found"),
                   PR.fingerprint("edit_file", "model", "model.text_missing")]
    assert all(fp in PR.github_search_query(r) for fp in fps)


def test_a_loop_in_the_alias_table_never_hangs(monkeypatch):
    monkeypatch.setattr(PR, "PROBLEM_ALIASES", {"model.a": "model.b", "model.b": "model.a"})
    assert PR.current_problem("model.a") in ("model.a", "model.b")


# ---- the report ------------------------------------------------------------
def _report(**kw):
    base = dict(tool="web_fetch", kind="harness", problem="harness.ValueError@documents.readers",
                count=4, days=7, version="1.614.0", os="Windows 11", build="installed app")
    base.update(kw)
    return PR.make_report(**base)


@pytest.mark.parametrize(("field", "value"), [
    ("tool", "mcp__gmail__search"),
    ("tool", "Read File; DROP"),
    ("kind", "anything"),
    ("problem", "could not read Acme.pdf"),
    ("problem", "model.old_not_found"),  # not this kind
    ("count", 0),
    ("days", 9999),
    ("version", "1.614.0; rm -rf"),
    ("build", "my laptop"),
])
def test_a_field_that_does_not_fit_is_refused(field, value):
    with pytest.raises(ValueError):
        _report(**{field: value})


def test_the_os_keeps_safe_characters_only():
    assert _report(os="Windows 11 <script>").os == "Windows 11 script"


def test_the_preview_is_fixed_fields_only():
    r = _report()
    text = r.text()
    assert text.splitlines()[0] == "A fault in Iron Jarvis: web_fetch [" + r.fingerprint + "]"
    for k, v in r.fields().items():
        assert f"- {k}: {v}" in text
    assert len(r.fingerprint) == 12 and r.fingerprint == PR.fingerprint("web_fetch", "harness", r.problem)


def test_the_new_issue_link_carries_exactly_the_preview_fields():
    r = _report()
    url = PR.github_new_issue_url(r)
    parts = urlsplit(url)
    assert (parts.scheme, parts.netloc, parts.path) == ("https", "github.com", f"/{PR.REPO}/issues/new")
    q = {k: v[0] for k, v in parse_qs(parts.query).items()}
    assert set(q) == {"template", "labels", "title", *PR.FIELDS}
    assert q["template"] == PR.ISSUE_TEMPLATE and q["labels"] == PR.LABEL and q["title"] == r.title()
    assert {k: q[k] for k in PR.FIELDS} == r.fields()


def test_copy_text_is_the_preview_plus_the_link():
    r = _report()
    assert PR.copy_text(r) == f"{r.text()}\n\nFile it here: {PR.github_new_issue_url(r)}"


def test_the_same_problem_has_the_same_fingerprint_on_every_pc():
    a = _report(os="Windows 11", count=3, version="1.614.0")
    b = _report(os="Linux 6.8", count=40, version="1.620.2", build="from source")
    assert a.fingerprint == b.fingerprint


def test_the_issue_form_has_exactly_the_report_fields_and_no_free_text():
    """The new-issue link fills the form by field id: the form must have one
    input per report field, in order, and nothing a person types freely."""
    import yaml

    form = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github" / "ISSUE_TEMPLATE"
                           / PR.ISSUE_TEMPLATE).read_text(encoding="utf-8"))
    assert form["labels"] == [PR.LABEL]
    inputs = [b for b in form["body"] if b["type"] != "markdown"]
    assert [b["id"] for b in inputs] == list(PR.FIELDS)
    assert all(b["type"] == "input" and b["validations"]["required"] is True for b in inputs)
    assert not [b for b in form["body"] if b["type"] == "textarea"]
