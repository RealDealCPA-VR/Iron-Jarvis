"""The intelligence plan, release 12: the measurement that runs on the
owner's own model server (``scripts/measure_short_prompt.py``). Nothing here
talks to a daemon or a model server: the task set, its checkers, the
refusals and the comparison are checked offline.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

from iron_jarvis.daemon import chat_prompt as CP

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "measure_short_prompt.py"


def _script():
    spec = importlib.util.spec_from_file_location("measure_short_prompt_r12", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # a dataclass needs its module registered
    spec.loader.exec_module(mod)
    return mod


M = _script()


def test_a_fresh_set_of_made_up_tasks_from_a_seed():
    a = M.make_tasks(2026)
    assert len(a) == M.TASK_COUNT
    assert [t.prompt for t in a] == [t.prompt for t in M.make_tasks(2026)]
    assert [t.prompt for t in a] != [t.prompt for t in M.make_tasks(2027)]
    assert {t.kind for t in a} == {"email", "chart", "count", "first_line"}


def _answer(task) -> str:
    e = task.expect
    if task.kind == "email":
        return f"Here you go:\n\n```email\nSubject: About it\n\nHi {e['name']},\nSee you there.\n```\n"
    if task.kind == "chart":
        data = {"type": "bar", "title": "Visitors", "labels": e["labels"],
                "series": [{"name": "Visitors", "values": e["values"]}]}
        return "```chart\n" + json.dumps(data) + "\n```"
    return "Done."


def test_every_checker_fails_on_words_alone_and_passes_on_the_real_thing(tmp_path):
    for task in M.make_tasks(7):
        folder = tmp_path / task.id
        M.prepare(task, folder)
        # A reply that only SAYS it did it finishes nothing.
        assert M.check(task, "I have done that for you.", folder) is False, task.id
        if task.kind in ("email", "chart"):
            assert M.check(task, _answer(task), folder) is True, task.id
        else:
            (folder / task.expect["file"]).write_text(task.expect["equals"] + "\n", encoding="utf-8")
            assert M.check(task, "Done.", folder) is True, task.id


def test_a_chart_with_other_numbers_or_an_email_without_a_subject_is_not_finished(tmp_path):
    chart = next(t for t in M.make_tasks(3) if t.kind == "chart")
    wrong = dict(chart.expect, values=[v + 1 for v in chart.expect["values"]])
    assert M.check(chart, _answer(M.Task(chart.id, "chart", "", wrong, {})), tmp_path) is False
    mail = next(t for t in M.make_tasks(3) if t.kind == "email")
    assert M.check(mail, f"```email\nHi {mail.expect['name']}\n```", tmp_path) is False


def test_it_refuses_the_owners_live_app_and_any_other_computer():
    assert M.refuse_live("http://127.0.0.1:8787")
    assert M.refuse_live("http://localhost:8765")
    assert M.refuse_live("http://192.168.1.5:8899")
    assert M.refuse_live("http://127.0.0.1:8899") == ""


def _args(tmp_path, **kw):
    token = tmp_path / "token.txt"
    token.write_text("scratch-placeholder", encoding="utf-8")
    tasks = tmp_path / "set.json"
    tasks.write_text("[]", encoding="utf-8")
    base = dict(daemon="http://127.0.0.1:8899", token_file=str(token), provider="ollama", model="qwen3:4b",
                tasks=str(tasks), work=str(tmp_path / "work"), out=str(tmp_path / "out.json"),
                variant="short", owner_said_yes=True)
    base.update(kw)
    return argparse.Namespace(**base)


def test_run_refuses_without_the_owners_yes_and_reaches_nothing(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(M, "_http", lambda *a, **k: called.append(a))
    assert M.run(_args(tmp_path, owner_said_yes=False)) == 2
    assert M.run(_args(tmp_path, daemon="http://127.0.0.1:8787")) == 2
    assert called == []


def _envelope(holds: int, more: int = 0) -> dict:
    from iron_jarvis.envelope.profile import CapabilityProfile

    p = CapabilityProfile(model_id="qwen3:4b", provider="ollama", source="probed", probed_at="2026-11-20T00:00:00",
                          holds_chars=holds, holds_more=more, measured_fields=["holds_chars", "holds_more"])
    return {"trusted": False, "profile": p.to_dict()}


def test_run_refuses_a_daemon_that_would_not_send_the_variant_asked_for(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "_http", lambda method, url, token, body=None, timeout=0: _envelope(64_000))
    assert M.run(_args(tmp_path, variant="short")) == 2
    monkeypatch.setattr(M, "_http", lambda method, url, token, body=None, timeout=0: _envelope(12_000))
    assert M.run(_args(tmp_path, variant="full")) == 2
    assert M.run(_args(tmp_path, variant="short")) == 0  # the empty set runs
    # The script reads the variant with the app's own rule.
    assert M.variant_of(_envelope(CP.SHORT_BELOW_CHARS - 1)) == "short"
    assert M.variant_of(_envelope(12_000, more=1)) == "full"
    assert M.variant_of({"trusted": True, "profile": {}}) == "full"


def test_compare_says_whether_the_short_variant_finished_at_least_as_many():
    rows = lambda done: [{"id": f"t{i}", "kind": "email", "finished": i < done} for i in range(4)]  # noqa: E731
    out = M.compare({"variant": "full", "rows": rows(2)}, {"variant": "short", "rows": rows(3)})
    assert "2/4" in out and "3/4" in out and out.endswith("at least as many: yes")
    assert M.compare({"variant": "full", "rows": rows(3)}, {"variant": "short", "rows": rows(2)}).endswith(": NO")
    assert "first" in M.compare({"variant": "short", "rows": []}, {"variant": "full", "rows": []})
