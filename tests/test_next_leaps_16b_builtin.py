"""Next leaps 16-b (build-out plan R3.21, idea 16): the search model that comes
with Iron Jarvis.

What must hold (docs/next-leaps/04-a-memory-that-compounds.md, phase 16-b,
and the master plan's row R3.21 with D-16.1 and D-16.2):

* the model is taken only from its publisher's release, pinned to one
  revision, every file with its SHA-256 recorded here and checked wherever it
  is fetched or loaded; its licence ships beside it;
* the tokenizer (plain Python, no native library) gives the publisher's own
  ids on fixed examples; a text gives 384 numbers;
* two sentences that share no word but mean the same score above an
  unrelated one, on a held-out list that is never tuned to;
* the cost is measured by a probe CHILD started through ``core/procs``
  (bounded, the background lane), kept per model file and app version; the
  figure is the child's OWN peak, whoever started it (H-2: on Linux it read
  the starter's size), and a peak not read is "not measured";
* ``negligible`` (D-16.1) at its edges on 4, 8, 16 and 64 GB;
* it unloads after ten idle minutes (an injected clock);
* never on without a Yes, except by the negligible rule: then once, through
  the settings writer (a ledger row with Undo), with ONE quiet bell line
  that opens Turn off; never again after an Undo, Not now or Off;
* its name on screen is "the search model that comes with Iron Jarvis";
* done: a clean packaged copy with no Ollama finds a document by meaning
  after the notice (the real model, the frozen exe's own probe entry).

The tests that read the REAL model find it where the desktop app puts it
(``IRONJARVIS_MEANING_MODEL``) or where ``scripts/fetch_meaning_model.py``
writes it (``desktop/resources/meaning-model``; CI fetches it, from its
cache, before the suite). On GitHub (``CI``) a missing model is a FAILURE,
never a skip.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis import meaning_model as mm
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation
from iron_jarvis.daemon.app import create_app
from iron_jarvis.memory import builtin_embedder as BE
from iron_jarvis.memory import meaning as M
from iron_jarvis.memory.embeddings import EmbedderError, MockEmbedder

pytestmark = [pytest.mark.timeout(240)]

ROOT = Path(__file__).resolve().parents[1]
MB = 1024 * 1024
GB = 1024 * MB


def _real_model_dir() -> "Path | None":
    for raw in (os.environ.get(mm.ENV), str(ROOT / "desktop" / "resources" / "meaning-model")):
        if raw and mm.present(raw):
            return Path(raw)
    return None


@pytest.fixture(scope="module")
def model_dir() -> Path:
    found = _real_model_dir()
    if found is None:
        if os.environ.get("CI"):
            pytest.fail("the search model that comes with Iron Jarvis was not fetched before the suite "
                        "(the workflow's 'Fetch or check the search model' step)")
        pytest.skip("not fetched on this PC: uv run python scripts/fetch_meaning_model.py")
    assert mm.verify(found), "the fetched files are not the published ones"
    return found


@pytest.fixture(scope="module")
def model(model_dir: Path) -> mm.Model:
    return mm.Model(model_dir)


def _cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b)) / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


# ---- the source: pinned, hashed, licensed ------------------------------------
def test_the_model_comes_only_from_its_publisher_pinned_and_hashed():
    base = f"{mm.REPOSITORY}/resolve/{mm.REVISION}/"
    assert mm.REPOSITORY == "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2"
    assert re.fullmatch(r"[0-9a-f]{40}", mm.REVISION)
    assert set(mm.SOURCE) == {mm.MODEL_FILE, mm.VOCAB_FILE, mm.CARD_FILE}
    for name, want in mm.SOURCE.items():
        assert want["url"].startswith(base), name
        assert re.fullmatch(r"[0-9a-f]{64}", want["sha256"]), name
        assert isinstance(want["size"], int) and want["size"] > 0
    # 8-bit, about 23 MB, as the plan says (D-16.2's "about 23 MB bigger").
    assert mm.SOURCE[mm.MODEL_FILE]["url"].endswith("onnx/model_quint8_avx2.onnx")
    assert 20 * MB < mm.SOURCE[mm.MODEL_FILE]["size"] < 26 * MB
    # Its licence, kept here byte for byte (no checkout rewrites its ends).
    lic = ROOT / "packaging" / "meaning-model" / "LICENSE"
    assert mm.sha256_of(lic) == mm.LICENSE_SHA256
    assert "Apache License" in lic.read_text(encoding="utf-8")[:200]
    assert "packaging/meaning-model/** -text" in (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "desktop/resources/meaning-model/" in (ROOT / ".gitignore").read_text(encoding="utf-8")


def test_the_installers_bundle_it_the_vosk_way_and_the_app_points_at_it():
    pkg = json.loads((ROOT / "desktop" / "package.json").read_text(encoding="utf-8"))
    assert {"from": "resources/meaning-model", "to": "meaning-model"} in pkg["build"]["extraResources"]
    after = (ROOT / "desktop" / "afterPack.js").read_text(encoding="utf-8")
    assert '"meaning-model"' in after  # inventoried, so a half-installed copy is caught
    main = (ROOT / "desktop" / "main.js").read_text(encoding="utf-8")
    assert 'path.join(RES_DIR, "meaning-model")' in main and "IRONJARVIS_MEANING_MODEL" in main
    ps1 = (ROOT / "desktop" / "build-installer.ps1").read_text(encoding="utf-8")
    assert "scripts\\fetch_meaning_model.py" in ps1
    for wf in ("tests.yml", "release.yml", "linux-release.yml"):
        text = (ROOT / ".github" / "workflows" / wf).read_text(encoding="utf-8").replace("\r\n", "\n")
        assert "scripts/fetch_meaning_model.py desktop/resources/meaning-model" in text, wf
    # The frozen exe's own probe runs on it before a release is published.
    assert "meaning-probe" in (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "meaning-probe" in (ROOT / ".github" / "workflows" / "linux-release.yml").read_text(encoding="utf-8")


def test_the_fetch_script_keeps_only_files_whose_hash_matches(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("fetch_mm_16b", ROOT / "scripts" / "fetch_meaning_model.py")
    fetch = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(fetch)
    served: list[str] = []

    class Wrong:
        def __init__(self, url):
            served.append(url)

        def read(self, n=-1):
            out, self.done = (b"" if getattr(self, "done", False) else b"not the model"), True
            return out

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(fetch.urllib.request, "urlopen", lambda req, timeout=0: Wrong(req.full_url))
    monkeypatch.setattr(fetch.time, "sleep", lambda s: None)
    with pytest.raises(SystemExit) as stop:
        fetch.fetch(tmp_path / "mm")
    assert "not the published file" in str(stop.value)
    assert served and all(u.startswith(mm.REPOSITORY + "/resolve/" + mm.REVISION) for u in served)
    assert not (tmp_path / "mm" / mm.MODEL_FILE).exists()  # a wrong download is never kept
    assert fetch.main([str(tmp_path / "mm"), "--check"]) == 1


def test_a_changed_file_is_never_run(tmp_path, model_dir):
    bad = tmp_path / "mm"
    bad.mkdir()
    (bad / mm.MODEL_FILE).write_bytes(b"\0" * mm.SOURCE[mm.MODEL_FILE]["size"])
    (bad / mm.VOCAB_FILE).write_bytes((model_dir / mm.VOCAB_FILE).read_bytes())
    assert mm.present(bad) is True and mm.verify(bad) is False
    with pytest.raises(mm.ModelError, match="not the ones Iron Jarvis shipped"):
        mm.Model(bad)
    got = mm.probe(bad)
    assert got == {"ok": False, "why": "its files are not the ones Iron Jarvis shipped"}


# ---- the tokenizer and the vector ---------------------------------------------
#: The publisher's own tokenizer (the reference ``tokenizers`` library on its
#: ``tokenizer.json``) gave these ids; the Python one must give the same.
TOKENIZER_CASES = [
    ("Hello, world!", [101, 7592, 1010, 2088, 999, 102]),
    ("The angry email about shipping", [101, 1996, 4854, 10373, 2055, 7829, 102]),
    ("unaffable naïve café résumé", [101, 14477, 20961, 3468, 15743, 7668, 13746, 102]),
    ("Don't stop-believing: $100.50 (approx.)",
     [101, 2123, 1005, 1056, 2644, 1011, 8929, 1024, 1002, 2531, 1012, 2753, 1006, 22480, 1012, 1007, 102]),
    ("ÉCOLE Straße Ångström", [101, 12431, 2358, 27807, 17076, 15687, 102]),
    ("中文字符 and 日本語 mixed", [101, 1746, 1861, 100, 100, 1998, 1864, 1876, 1950, 3816, 102]),
    ("emoji 😀 tab\there\nnew line", [101, 7861, 29147, 2072, 100, 21628, 2182, 2047, 2240, 102]),
    ("supercalifragilisticexpialidocious",
     [101, 3565, 9289, 10128, 29181, 24411, 4588, 10288, 19312, 21273, 10085, 6313, 102]),
    ("e-mail@example.com https://x.y/z?q=1",
     [101, 1041, 1011, 5653, 1030, 2742, 1012, 4012, 16770, 1024, 1013, 1013, 1060, 1012, 1061, 1013, 1062,
      1029, 1053, 1027, 1015, 102]),
    ("   leading and trailing   ", [101, 2877, 1998, 12542, 102]),
    ("", [101, 102]),
    ("x", [101, 1060, 102]),
]


@pytest.mark.parametrize("text,ids", TOKENIZER_CASES)
def test_the_python_tokenizer_matches_the_publishers(model_dir, text, ids):
    tok = mm.WordPiece.from_file(model_dir / mm.VOCAB_FILE)
    assert tok.encode(text) == ids


def test_a_long_text_is_cut_to_the_models_window(model_dir):
    tok = mm.WordPiece.from_file(model_dir / mm.VOCAB_FILE)
    ids = tok.encode("word " * 1000)
    assert len(ids) == mm.MAX_TOKENS and ids[0] == tok.cls_id and ids[-1] == tok.sep_id


def test_a_text_is_384_numbers_of_length_one_and_the_same_every_time(model):
    a = model.embed("Backups run every night.")
    assert len(a) == mm.DIM == 384
    assert abs(math.sqrt(sum(x * x for x in a)) - 1.0) < 1e-4
    assert model.embed("Backups run every night.") == a


def test_a_text_is_the_mean_of_its_word_pieces_made_length_one(model):
    """The publisher's pooling (1_Pooling: mean tokens; then Normalize), read
    from the model's own output for the same text."""
    import numpy as np

    text = "Search by meaning finds the angry email about shipping."
    ids = np.asarray([model.tokenizer.encode(text)], dtype=np.int64)
    feed = {"input_ids": ids, "attention_mask": np.ones_like(ids), "token_type_ids": np.zeros_like(ids)}
    hidden = model.session.run(None, feed)[0][0]
    want = hidden.mean(axis=0)
    want = want / np.linalg.norm(want)
    got = np.asarray(model.embed(text))
    assert np.allclose(got, want, atol=1e-6)
    assert not np.allclose(got, hidden[0] / np.linalg.norm(hidden[0]), atol=1e-3)  # never the first piece alone


#: HELD OUT: written before the model was first run on it, and never tuned
#: to (CLAUDE.md). Each: two texts that share NO word but mean the same, and
#: one unrelated text.
HELD_OUT = [
    ("the angry email about shipping", "furious message regarding delivery", "a recipe for banana bread"),
    ("How do I reset my password?", "Forgot login code for an account", "The weather will be sunny tomorrow"),
    ("The car would not start this morning", "My vehicle broke down before work", "She plays violin in an orchestra"),
    ("invoice overdue", "unpaid bill past its deadline", "holiday photos at the beach"),
    ("doctor's appointment next week", "seeing a physician in seven days", "the stock market fell sharply"),
    ("Cheap flights to Paris", "inexpensive airfare for France's capital", "how to repair a leaking tap"),
    ("The meeting was cancelled", "our conference call got called off", "mix flour with two eggs"),
    ("kids love playing football", "children enjoy soccer games", "file the tax return before april"),
    ("my laptop is very slow", "the computer takes ages to respond", "fresh vegetables from the farm market"),
    ("buy a house", "purchasing property and real estate", "the movie had a sad ending"),
    ("I am feeling sick", "unwell with fever today", "the train leaves platform four"),
    ("Where can I park my bike?", "bicycle parking spots nearby", "the novel won a literary prize"),
]


def test_meaning_beats_an_unrelated_text_on_the_held_out_list(model):
    for same, other, unrelated in HELD_OUT:
        shared = set(re.findall(r"[a-z]+", same.lower())) & set(re.findall(r"[a-z]+", other.lower()))
        assert not shared, (same, other, shared)
        a, b, u = model.embed(same), model.embed(other), model.embed(unrelated)
        together = _cos(a, b)
        assert together > _cos(a, u) and together > _cos(b, u), (same, other, unrelated)


# ---- the cost: a bounded child through core/procs ------------------------------
def test_the_probe_child_goes_through_procs_bounded_in_the_background_lane(model_dir, monkeypatch):
    from iron_jarvis.core import procs

    spawned: list[dict] = []
    real_spawn = procs.spawn

    def spy(argv, **kw):
        spawned.append({"argv": list(argv), "background": kw.get("background"), "lane": procs.in_background_lane()})
        return real_spawn(argv, **kw)

    runs: list[float] = []
    real_run = procs.run

    def run_spy(argv, *, timeout, **kw):
        runs.append(timeout)
        return real_run(argv, timeout=timeout, **kw)

    monkeypatch.setattr(procs, "spawn", spy)
    monkeypatch.setattr(procs, "run", run_spy)
    monkeypatch.setattr(BE, "_KEPT", {})
    monkeypatch.setattr(BE, "_MISSED", {})
    got = BE.run_probe(model_dir)
    assert got["ok"] is True and got["dim"] == 384 and got["passages"] == 16, got
    assert isinstance(got["memory_bytes"], int) and got["memory_bytes"] > 0
    assert runs == [BE.PROBE_S] and BE.PROBE_S == 60.0
    (one,) = spawned
    assert one["argv"][-2:] == [mm.PROBE_SUBCOMMAND, str(model_dir)]
    assert one["background"] is True and one["lane"] is True
    # Kept per model file and app version: no second child.
    assert BE.run_probe(model_dir) == got and len(spawned) == 1


def test_a_probe_that_does_not_finish_is_not_kept_and_waits_before_the_next(monkeypatch, tmp_path):
    calls: list[list[str]] = []
    monkeypatch.setattr(BE, "_KEPT", {})
    monkeypatch.setattr(BE, "_MISSED", {})
    monkeypatch.setattr(BE, "RUN", lambda argv, timeout: calls.append(argv) or SimpleNamespace(
        timed_out=True, stdout=b"", returncode=-1))
    now = [1000.0]
    clock = lambda: now[0]  # noqa: E731
    assert BE.run_probe(tmp_path, clock=clock) == {"ok": False, "why": BE.WHY_SLOW}
    assert BE.run_probe(tmp_path, clock=clock)["kept_miss"] is True and len(calls) == 1
    now[0] += BE.PROBE_RETRY_S
    BE.run_probe(tmp_path, clock=clock)
    assert len(calls) == 2


def test_a_failed_load_is_asked_again_but_changed_files_are_kept(monkeypatch, tmp_path):
    calls: list[list[str]] = []
    said = {"why": "it could not be loaded"}
    monkeypatch.setattr(BE, "_KEPT", {})
    monkeypatch.setattr(BE, "_MISSED", {})
    monkeypatch.setattr(BE, "_MISSED_WHY", {})
    monkeypatch.setattr(BE, "RUN", lambda argv, timeout: calls.append(argv) or SimpleNamespace(
        timed_out=False, returncode=1, stdout=json.dumps({"ok": False, "why": said["why"]}).encode()))
    now = [1000.0]
    clock = lambda: now[0]  # noqa: E731
    assert BE.run_probe(tmp_path, clock=clock) == {"ok": False, "why": "it could not be loaded"}
    # Within the wait: the same words, no second child.
    again = BE.run_probe(tmp_path, clock=clock)
    assert again["why"] == "it could not be loaded" and again["kept_miss"] is True and len(calls) == 1
    now[0] += BE.PROBE_RETRY_S
    BE.run_probe(tmp_path, clock=clock)
    assert len(calls) == 2  # memory may be free now: asked again, no restart needed
    # Files that are not the ones shipped stay so until a reinstall: kept.
    said["why"] = BE.WHY_DAMAGED
    now[0] += BE.PROBE_RETRY_S
    assert BE.run_probe(tmp_path, clock=clock)["why"] == BE.WHY_DAMAGED
    now[0] += BE.PROBE_RETRY_S
    BE.run_probe(tmp_path, clock=clock)
    assert len(calls) == 3


def test_the_measured_cost_is_the_childs_figure_and_the_folders_size(monkeypatch, model_dir):
    monkeypatch.setattr(BE, "find", lambda: model_dir)
    monkeypatch.setattr(BE, "run_probe", lambda folder, timeout=BE.PROBE_S: {"ok": True, "memory_bytes": 58 * MB})
    cost = BE.measure()
    assert cost["works"] is True and cost["memory_measured"] is True and cost["memory_bytes"] == 58 * MB
    assert cost["disk_bytes"] == cost["disk_added_bytes"] == mm.folder_bytes(model_dir)
    assert cost["unloads"] is True and cost["key"] == BE.cost_key() and cost["builtin"] is True
    # A child that said no figure: never negligible.
    monkeypatch.setattr(BE, "run_probe", lambda folder, timeout=BE.PROBE_S: {"ok": True, "memory_bytes": None})
    assert M.negligible(BE.measure(), 64 * GB) is False
    # A new app version measures again.
    monkeypatch.setattr(BE, "app_version", lambda: "99.0.0")
    assert M._needs_measure(cost) is True


# ---- H-2: the probe child's figure is its OWN, whoever started it ---------------
#: The starter's memory in the H-2 test: three times the line, far more than
#: the model's figure may be, and light on a runner and on this PC (held only
#: for the few seconds the probe takes).
BIG_STARTER = 3 * M.NEGLIGIBLE_MEMORY


def _python_json(code: str, timeout: float = 180) -> dict:
    """Run *code* in a fresh Python; its last stdout line is JSON."""
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=timeout, cwd=str(ROOT))
    lines = proc.stdout.decode("utf-8", "replace").strip().splitlines()
    assert proc.returncode == 0 and lines, proc.stderr.decode("utf-8", "replace")[-1500:]
    return json.loads(lines[-1])


def test_a_probe_child_started_by_a_big_process_reports_what_the_model_adds_not_its_starter(model_dir):
    """H-2. On Linux ``ru_maxrss`` carried the starter's peak into the probe
    child, so a probe started by the daemon or a test worker read its
    STARTER's size (1,709,428,736 bytes on GitHub's Linux runner) and search
    by meaning never turned itself on there. A starter that holds three times
    the line starts the probe the product's way (``run_probe``: ``core/procs``,
    the background lane): the figure stays under the line, and the child's
    peak under what its starter holds."""
    code = (
        "import json\n"
        "from iron_jarvis import meaning_model as mm\n"
        "from iron_jarvis.memory import builtin_embedder as BE\n"
        f"held = b'\\x01' * {BIG_STARTER}\n"  # every byte written: really held
        "held_now = mm._rss()\n"
        f"got = BE.run_probe({str(model_dir)!r}, fresh=True)\n"
        "print(json.dumps({'starter_rss': held_now, 'held': len(held), 'got': got}))\n"
    )
    out = _python_json(code)
    starter, got = out["starter_rss"], out["got"]
    assert starter >= BIG_STARTER, out  # the starter really holds far more than the line
    assert got["ok"] is True and got["dim"] == 384, got
    assert isinstance(got["memory_bytes"], int) and 0 < got["memory_bytes"] <= M.NEGLIGIBLE_MEMORY, got
    assert got["base_bytes"] < got["peak_bytes"] < starter, got  # its own peak, never its starter's


def test_the_peak_is_this_process_own_high_water_mark_never_what_it_holds_at_the_end():
    """H-2, the other side: the figure must never read SMALLER than the
    truth. A fresh process that held 200 MB and gave it back reads a peak
    about 200 MB over its start, though what it holds at the end is far
    less; and its start reads nothing of the test worker that started it."""
    size = 200 * MB
    code = (
        "import json\n"
        "from iron_jarvis import meaning_model as mm\n"
        "start = mm._peak()\n"
        f"held = b'\\x01' * {size}\n"
        "del held\n"
        "print(json.dumps({'start': start, 'peak': mm._peak(), 'now': mm._rss()}))\n"
    )
    out = _python_json(code)
    assert out["start"] > 0 and out["now"] > 0, out
    assert out["peak"] - out["start"] >= size * 0.9, out
    assert out["now"] < out["peak"] - size // 2, out  # given back: the memory now is not the peak


def test_a_peak_that_cannot_be_read_is_not_measured_never_the_memory_held_at_the_end(model_dir, monkeypatch):
    monkeypatch.setattr(mm, "_peak", lambda: 0)
    got = mm.probe(model_dir)
    assert got["ok"] is True and got["dim"] == 384, got
    assert got["memory_bytes"] is None and got["peak_bytes"] is None, got
    monkeypatch.setattr(BE, "find", lambda: model_dir)
    monkeypatch.setattr(BE, "run_probe", lambda folder, timeout=BE.PROBE_S: dict(got))
    cost = BE.measure()
    assert cost["works"] is True and cost["memory_measured"] is False and cost["memory_bytes"] is None
    assert M.negligible(cost, 64 * GB) is False  # never turned on by itself on a figure not read


def test_the_linux_reading_is_vmhwm_in_kb_and_anything_else_reads_nothing(tmp_path):
    status = tmp_path / "status"
    status.write_bytes(b"Name:\tpython\nVmPeak:\t  999999 kB\nVmHWM:\t   123456 kB\nVmRSS:\t  100000 kB\n")
    assert mm._own_peak_linux(str(status)) == 123456 * 1024
    for other in (b"VmRSS:\t 100 kB\n", b"VmHWM:\t 12 MB\n", b"VmHWM:\t x kB\n", b"VmHWM:\n", b""):
        status.write_bytes(other)
        assert mm._own_peak_linux(str(status)) == 0, other
    assert mm._own_peak_linux(str(tmp_path / "missing")) == 0
    assert mm.PROC_STATUS == "/proc/self/status"


@pytest.mark.parametrize("ram_gb", [4, 8, 16, 64])
def test_negligible_at_its_edges_on_4_8_16_and_64_gb(ram_gb):
    ram = ram_gb * GB
    limit = min(150 * MB, int(0.02 * ram))

    def cost(mem, disk=23 * MB, unloads=True, measured=True, works=True):
        return {"works": works, "memory_bytes": mem, "memory_measured": measured, "disk_added_bytes": disk,
                "unloads": unloads}

    assert M.negligible(cost(limit), ram) is True
    assert M.negligible(cost(limit + 1), ram) is False
    assert M.negligible(cost(58 * MB, disk=100 * MB), ram) is True
    assert M.negligible(cost(58 * MB, disk=100 * MB + 1), ram) is False
    assert M.negligible(cost(58 * MB, unloads=False), ram) is False
    assert M.negligible(cost(58 * MB, measured=False), ram) is False
    assert M.negligible(cost(58 * MB, works=False), ram) is False
    assert M.negligible(cost(58 * MB), None) is False
    if ram_gb == 4:
        assert limit < 150 * MB  # 2% of 4 GB is about 82 MB: the share rules there
    else:
        assert limit == 150 * MB


# ---- loaded on first use, unloaded when idle -----------------------------------
class FakeModel:
    def __init__(self) -> None:
        self.calls = 0

    def embed(self, text: str) -> list[float]:
        self.calls += 1
        return MockEmbedder(dim=384).embed(text)


def test_it_loads_on_first_use_and_unloads_after_ten_idle_minutes(tmp_path):
    now = [0.0]
    loaded: list[Path] = []
    emb = BE.BuiltinEmbedder(tmp_path, clock=lambda: now[0], loader=lambda p: loaded.append(p) or FakeModel(),
                             watch=False)
    assert emb.loaded is False and loaded == []  # nothing at start
    assert BE.IDLE_UNLOAD_S == 600.0
    assert len(emb.embed("hello")) == 384 and emb.loaded is True and len(loaded) == 1
    now[0] += 599.0
    assert emb.unload_if_idle() is False and emb.loaded is True
    emb.embed("again")  # used: the ten minutes start over
    now[0] += 599.0
    assert emb.unload_if_idle() is False
    now[0] += 1.0
    assert emb.unload_if_idle() is True and emb.loaded is False and emb.unloads == 1
    emb.embed("later")
    assert emb.loaded is True and len(loaded) == 2


def test_it_runs_under_local_only_because_nothing_leaves_this_pc(tmp_path):
    from iron_jarvis.providers import egress

    emb = BE.BuiltinEmbedder(tmp_path, loader=lambda p: FakeModel(), watch=False)
    with egress.local_only_scope(True):
        assert egress.current_scope().on is True
        assert len(emb.embed("a local only question")) == 384
    assert M._private(emb.base_url) is True


def test_a_model_that_cannot_load_is_a_clean_embedder_error(tmp_path):
    def boom(p):
        raise mm.ModelError("its files are not the ones Iron Jarvis shipped")

    emb = BE.BuiltinEmbedder(tmp_path, loader=boom, watch=False)
    with pytest.raises(EmbedderError) as err:
        emb.embed("x")
    assert "not the ones Iron Jarvis shipped" in str(err.value)


# ---- the offer, the switch and the negligible rule -----------------------------
@pytest.fixture()
def scene(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    d = app.state.d
    cand = {"choice": M.builtin_choice(), "kind": M.KIND_BUILTIN, "model": mm.MODEL_NAME, "where": BE.WHERE,
            "server": BE.WORDS, "this_pc": True, "size_bytes": 23 * MB, "builtin": True}
    present = {"yes": True}
    monkeypatch.setattr(M, "BUILTIN", lambda: dict(cand) if present["yes"] else None)
    monkeypatch.setattr(M, "TARGETS", lambda _d: [])  # no Ollama, no model server: a clean install
    cost = {"mem": 58 * MB}
    measured: list[int] = []

    def measure_builtin():
        measured.append(1)
        mem = cost["mem"]
        return {"works": True, "why": "", "measured_s": time.time(), "memory_bytes": mem,
                "memory_measured": mem is not None, "disk_bytes": 23 * MB, "disk_added_bytes": 23 * MB,
                "unloads": True, "measured_at": "now", "key": BE.cost_key(), "builtin": True}

    monkeypatch.setattr(M, "MEASURE_BUILTIN", measure_builtin)
    built: list[BE.BuiltinEmbedder] = []

    def build(folder=None):
        e = BE.BuiltinEmbedder(tmp_path, loader=lambda p: FakeModel(), watch=False)
        built.append(e)
        return e

    monkeypatch.setattr(BE, "build", build)
    monkeypatch.setattr(M, "_total_ram", lambda: 16 * GB)
    monkeypatch.setattr(M, "look_soon", lambda _d, **kw: False)
    from iron_jarvis.daemon.routes.settings import config_writer

    config_writer(d)
    return SimpleNamespace(app=app, d=d, p=app.state.platform, client=TestClient(app), cost=cost,
                           measured=measured, built=built, present=present, cand=cand)


def _ledger_rows(s) -> list[dict]:
    with session_scope(s.p.engine) as db:
        rows = db.exec(select(ToolInvocation).where(ToolInvocation.tool == "update_settings")).all()
        return [json.loads(r.args_json) for r in rows]


def test_it_is_offered_first_by_its_name_with_its_cost(scene):
    s = scene
    s.cost["mem"] = 200 * MB  # over D-16.1: asked, never turned on unasked
    out = M.one_pass(s.d)
    assert "noticed" not in out and M.state(s.p) == M.OFF and s.p.embedder.model == "mock"
    view = s.client.get("/memory/meaning").json()
    best = view["best"]
    assert view["offer"] is True and best["choice"] == M.builtin_choice() and best["builtin"] is True
    assert best["model"] == "The search model that comes with Iron Jarvis"
    assert best["where_words"] == "on this PC"
    assert best["cost_words"] == ("Uses about 200 MB of memory while it works. It came with Iron Jarvis "
                                  "(23 MB on your disk), so nothing is downloaded.")
    assert best["negligible"] is False
    assert "built-in" not in json.dumps(view).lower()  # never "the built-in model"
    # One press: on at once, no restart, with its name in the status line.
    res = s.client.post("/memory/meaning/choose", json={"choice": best["choice"]})
    assert res.status_code == 200, res.text
    assert res.json()["note"] == "Search by meaning: on, with the search model that comes with Iron Jarvis."
    assert s.p.embedder.model == mm.MODEL_NAME and s.built and s.built[-1].loaded is True


def test_it_is_listed_before_a_search_model_you_already_have(scene, monkeypatch):
    ollama = "http://127.0.0.1:11434"
    monkeypatch.setattr(M, "TARGETS", lambda _d: [SimpleNamespace(
        id="ollama", label="Ollama on this PC", kind="ollama", base_url=ollama, this_pc=True, listed=())])
    monkeypatch.setattr(M, "MODELS_ON", lambda _d, t: ([{"id": "nomic-embed-text:latest", "size_bytes": 1}], ""))
    monkeypatch.setattr(M, "PROBE", lambda cand, headers, budget: {"works": True, "why": "", "memory_bytes": 9 * MB})
    found, _problems = M.discover(scene.d)
    assert [c["kind"] for c in found] == [M.KIND_BUILTIN, M.KIND_OLLAMA]


def test_negligible_turns_it_on_once_with_one_bell_line_and_an_undo(scene):
    s = scene
    out = M.one_pass(s.d)
    notice = out["noticed"]
    assert notice["title"] == "Search by meaning is on. About 58 MB while it works."
    assert notice["body"] == "Turn off" and notice["href"] == "/settings?focus=meaning_search"
    assert M.state(s.p) == M.ON and s.p.embedder.model == mm.MODEL_NAME
    view = M.view(s.d)
    assert view["how"] == "negligible"
    assert view["words"] == "Search by meaning: on, with the search model that comes with Iron Jarvis."
    # Through THE settings writer: one ledger row, with its Undo.
    assert {"changed": ["meaning_search"], "actor": M.NEGLIGIBLE_ACTOR} in _ledger_rows(s)
    # The bell line: published once by the loop, a quiet row.
    published: list[tuple] = []

    class Bus:
        async def publish(self, etype, payload=None, session_id=None):
            published.append((etype, payload))

    s.p.event_bus = Bus()
    asyncio.run(M._publish_on(s.d, notice))
    assert published == [("memory.meaning_on", {"title": notice["title"], "body": "Turn off",
                                                "href": "/settings?focus=meaning_search"})]
    # Undo: off again, and NEVER turned on by itself again.
    s.p.config_writer.restore({"meaning_search": None})
    assert M.state(s.p) in (M.OFF, M.OFFERED) and s.p.embedder.model == "mock"
    assert s.built[-1].loaded is False  # switched away: unloaded at once
    for _ in range(3):
        assert "noticed" not in M.one_pass(s.d)
    assert M.state(s.p) in (M.OFF, M.OFFERED)
    assert M.view(s.d)["offer"] is True  # it is still offered, with its cost


def _never_on_by_itself(s) -> None:
    out = M.one_pass(s.d)
    assert "noticed" not in out and M.negligible_on(s.d) is None
    assert M.state(s.p) in (M.OFF, M.OFFERED) and s.p.embedder.model == "mock"
    assert not [r for r in _ledger_rows(s) if r.get("actor") == M.NEGLIGIBLE_ACTOR]
    assert M.view(s.d)["offer"] is True  # the offer asks instead


@pytest.mark.parametrize("how", ["ollama in config", "auto finds it", "rows it read", "seen live before"])
def test_a_search_model_set_up_before_that_is_late_at_this_start_is_never_replaced(scene, monkeypatch, how):
    """The start's 2-second Ollama probe missed, so the stand-in serves: the
    negligible rule must not take that start for "no search model" (it would
    replace the owner's earlier set-up for good)."""
    from iron_jarvis.memory.models import MemoryRecord
    from iron_jarvis.memory.retrieval import encode_embedding

    s = scene
    ollama = "http://127.0.0.1:11434"
    assert M.setting_value(s.p) is None  # the probe missed: nothing live
    if how == "ollama in config":
        monkeypatch.setattr(s.p.config, "embedder_provider", "ollama")
        monkeypatch.setattr(s.p.config, "ollama_base_url", ollama)
    elif how == "auto finds it":
        monkeypatch.setattr(s.p.config, "ollama_base_url", ollama)
        monkeypatch.setattr(M, "TARGETS", lambda _d: [SimpleNamespace(
            id="ollama", label="Ollama on this PC", kind="ollama", base_url=ollama, this_pc=True, listed=())])
        monkeypatch.setattr(M, "MODELS_ON", lambda _d, t: ([{"id": "nomic-embed-text:latest", "size_bytes": 1}], ""))
    elif how == "rows it read":
        with session_scope(s.p.engine) as db:
            db.add(MemoryRecord(layer="semantic", key="k", text="the lease",
                                embedding_json=encode_embedding([0.1, 0.2], "nomic-embed-text")))
            db.commit()
    else:
        M.update(s.p.config.home, earlier_setup=M.choice_id(M.KIND_OLLAMA, "nomic-embed-text", ollama))
    _never_on_by_itself(s)


def _live_ollama(s, monkeypatch_ctx, choice: str) -> None:
    """Ollama's search model answers at this start: the live base says so."""
    from iron_jarvis.memory.embeddings import OllamaEmbedder

    _kind, model, where = M.parse_choice(choice)
    base = OllamaEmbedder(base_url=where, model=model)
    monkeypatch_ctx.setattr(M.switch_of(s.p), "current", lambda: base)
    monkeypatch_ctx.setattr(M, "reread_pass", lambda _p: {})  # no text reaches any Ollama here


def test_a_live_search_model_set_up_before_is_remembered_for_a_late_start(scene, monkeypatch):
    """Review 2: noted by the REAL path. A pass while Ollama's model is live
    (state ON, so the negligible rule is never called) notes it; a later pass
    where Ollama is late (no tagged rows, nothing found) never replaces it."""
    s = scene
    live = M.choice_id(M.KIND_OLLAMA, "nomic-embed-text", "http://127.0.0.1:11434")
    with monkeypatch.context() as m:
        _live_ollama(s, m, live)
        assert M.setting_value(s.p) == live and M.state(s.p) == M.ON
        assert "noticed" not in M.one_pass(s.d)
    assert M.read(s.p.config.home).get("earlier_setup") == live
    assert M.setting_value(s.p) is None and M._earlier_setup(s.p, M.read(s.p.config.home)) == "seen"
    _never_on_by_itself(s)  # a later pass where Ollama is late: still never replaced


def test_a_start_where_it_answers_notes_the_set_up_before(scene):
    """Start-up sees it first (the loop's first pass is minutes later)."""
    s = scene
    cfg = SimpleNamespace(home=s.p.config.home, embedder_provider="auto", embedder_model="nomic-embed-text",
                          ollama_base_url="http://127.0.0.1:11434")
    live = M.choice_id(M.KIND_OLLAMA, "nomic-embed-text", "http://127.0.0.1:11434")
    assert M.boot_embedder(cfg, reachable=lambda _u: True).model == "nomic-embed-text"
    assert M.read(s.p.config.home).get("earlier_setup") == live
    _never_on_by_itself(s)  # this daemon's own start found Ollama late


def test_its_own_search_model_and_an_answer_are_never_noted_as_a_set_up_before(scene, monkeypatch):
    s = scene
    assert M.remember_live(s.p) == ""  # the stand-in
    with monkeypatch.context() as m:  # the search model that comes with Iron Jarvis: the rule's own switch
        m.setattr(M.switch_of(s.p), "current", lambda: s.built[-1] if s.built else BE.build())
        assert M.remember_live(s.p) == ""
    M.update(s.p.config.home, value="")  # Not now is an answer: nothing is noted after it
    with monkeypatch.context() as m:
        _live_ollama(s, m, M.choice_id(M.KIND_OLLAMA, "nomic-embed-text", "http://127.0.0.1:11434"))
        assert M.remember_live(s.p) == ""
    assert "earlier_setup" not in M.read(s.p.config.home)


def test_with_no_earlier_set_up_the_stand_ins_own_rows_do_not_count(scene):
    from iron_jarvis.memory.models import MemoryRecord
    from iron_jarvis.memory.retrieval import encode_embedding

    s = scene
    with session_scope(s.p.engine) as db:
        db.add(MemoryRecord(layer="semantic", key="k", text="the lease",
                            embedding_json=encode_embedding([0.1, 0.2], "mock")))
        db.add(MemoryRecord(layer="semantic", key="j", text="old", embedding_json="[0.1, 0.2]"))
        db.add(MemoryRecord(layer="semantic", key="b", text="read by it",
                            embedding_json=encode_embedding([0.1, 0.2], mm.MODEL_NAME)))
        db.commit()
    assert M._earlier_setup(s.p, M.read(s.p.config.home)) == ""
    assert M.one_pass(s.d)["noticed"]["title"].startswith("Search by meaning is on.")


def test_never_on_by_itself_after_not_now_off_or_an_unmeasured_cost(scene):
    s = scene
    s.cost["mem"] = None  # the child gave no figure: never negligible
    assert "noticed" not in M.one_pass(s.d) and M.state(s.p) == M.OFF
    # Not now is final, even once the cost is measured and small.
    assert s.client.post("/memory/meaning/decline").status_code == 200
    s.cost["mem"] = 58 * MB
    M.update(s.p.config.home, costs={})
    M.look(s.d)
    assert "noticed" not in M.one_pass(s.d) and M.state(s.p) == M.DECLINED
    assert M.negligible_on(s.d) is None and M.state(s.p) == M.DECLINED  # the rule's own check
    assert not [r for r in _ledger_rows(s) if r.get("actor") == M.NEGLIGIBLE_ACTOR]


def test_a_cost_measured_by_an_older_version_is_never_acted_on(scene):
    s = scene
    choice = M.builtin_choice()
    old = {"works": True, "why": "", "measured_s": time.time(), "memory_bytes": 58 * MB, "memory_measured": True,
           "disk_bytes": 23 * MB, "disk_added_bytes": 23 * MB, "unloads": True, "key": "0123456789abcdef@1.0.0",
           "builtin": True}
    M.update(s.p.config.home, costs={choice: old}, looked_at_s=time.time())
    assert M.negligible(old, 16 * GB) is True  # small, but measured for another version
    assert M.negligible_on(s.d) is None and M.state(s.p) == M.OFF


def test_a_copy_without_it_offers_nothing_new_and_says_so_in_chat(scene):
    s = scene
    s.present["yes"] = False
    M.look(s.d)
    assert M.view(s.d)["candidates"] == []
    assert "noticed" not in M.one_pass(s.d)
    with pytest.raises(ValueError) as err:
        M._resolve(s.d, "the search model that comes with Iron Jarvis")
    assert str(err.value) == M.BUILTIN_MISSING


def test_chat_names_it_and_its_card_shows_the_measured_cost(scene):
    s = scene
    s.cost["mem"] = 200 * MB
    M.look(s.d)
    for said in ("the search model that comes with Iron Jarvis", "builtin", M.builtin_choice(), "on"):
        assert M._resolve(s.d, said) == M.builtin_choice(), said
    card = M.card_check(s.p, "the search model that comes with Iron Jarvis")
    assert card.ask is True
    assert card.words == ("Turn on search by meaning with the search model that comes with Iron Jarvis. "
                          "Uses about 200 MB of memory while it works. It came with Iron Jarvis (23 MB on your "
                          "disk), so nothing is downloaded.")
    line = M.chat_line(s.p)
    assert "The search model that comes with Iron Jarvis on this PC: Uses about 200 MB" in line
    assert M.builtin_choice() in line


def test_a_start_loads_nothing_and_keeps_the_choice(tmp_path, monkeypatch):
    built: list[BE.BuiltinEmbedder] = []
    monkeypatch.setattr(BE, "build", lambda folder=None: built.append(
        BE.BuiltinEmbedder(tmp_path, loader=lambda p: FakeModel(), watch=False)) or built[-1])
    home = tmp_path / "home"
    M.update(home, value=M.builtin_choice())
    emb = M.boot_embedder(SimpleNamespace(home=home, embedder_provider="auto", ollama_base_url=None,
                                          embedder_model="nomic-embed-text"))
    assert emb.model == mm.MODEL_NAME and not emb.held and built[0].loaded is False
    # Not in this copy: held, and the words say it could not be used.
    monkeypatch.setattr(BE, "build", lambda folder=None: None)
    held = M.boot_embedder(SimpleNamespace(home=home, embedder_provider="auto", ollama_base_url=None,
                                           embedder_model="nomic-embed-text"))
    assert held.model == "mock" and held.held == M.builtin_choice() and M.held_why(held) == M.HELD_UNUSABLE
    # Said by its name, never its file's name.
    platform = SimpleNamespace(config=SimpleNamespace(home=home, embedder_provider="auto"), embedder=held)
    assert M.status_words(platform) == (
        "Search by meaning is on, but the search model that comes with Iron Jarvis could not be used, so it "
        "matches words for now. Reinstalling Iron Jarvis brings it back.")


# ---- the doctor and the frozen entry --------------------------------------------
def test_the_doctor_loads_it_in_the_probe_child(model_dir, monkeypatch):
    from iron_jarvis.onboarding.doctor import CHECKS, check_search_model

    assert check_search_model in CHECKS
    monkeypatch.setattr(BE, "_KEPT", {})
    monkeypatch.setattr(BE, "_MISSED", {})
    monkeypatch.setenv(mm.ENV, str(model_dir))
    row = check_search_model()
    assert row["name"] == "search_model" and row["ok"] is True, row
    assert row["detail"].startswith("The search model that comes with Iron Jarvis works on this PC.")
    # A source run without it is not a fault; a frozen copy without it is.
    monkeypatch.delenv(mm.ENV)
    assert check_search_model()["ok"] is True
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    row = check_search_model()
    assert row["ok"] is False and "Reinstall" in row["fix"]


def test_the_frozen_entry_serves_the_probe_without_the_cli(model_dir, tmp_path):
    entry = ROOT / "packaging" / "ironjarvis_entry.py"
    report = tmp_path / "report.json"
    probe = (
        "import importlib.util, json, sys\n"
        f"spec = importlib.util.spec_from_file_location('e', {str(entry)!r})\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        f"sys.argv = ['ironjarvis.exe', 'meaning-probe', {str(model_dir)!r}]\n"
        "code = None\n"
        "try:\n"
        "    m.main()\n"
        "except SystemExit as exc:\n"
        "    code = exc.code\n"
        "heavy = sorted(n for n in sys.modules if n.startswith(('iron_jarvis.daemon', 'fastapi', 'sqlalchemy')))\n"
        f"open({str(report)!r}, 'w', encoding='utf-8').write(json.dumps({{'code': code, 'heavy': heavy}}))\n"
    )
    proc = subprocess.run([sys.executable, "-c", probe], capture_output=True, timeout=120, cwd=str(ROOT))
    got = json.loads(report.read_text(encoding="utf-8"))
    assert got == {"code": 0, "heavy": []}, proc.stderr.decode("utf-8", "replace")[-800:]
    answer = json.loads(proc.stdout.decode("utf-8").strip().splitlines()[-1])
    assert answer["ok"] is True and answer["dim"] == 384 and answer["memory_bytes"] > 0


# ---- done: a clean copy with no Ollama finds a document by meaning -------------
def test_done_a_clean_copy_finds_a_document_by_meaning_after_the_notice(model_dir, tmp_path, monkeypatch):
    """The phase's done line, on the REAL model and the REAL probe child: no
    Ollama, no model server, nothing set up; the meaning loop's pass measures
    the search model that comes with Iron Jarvis, finds it negligible here,
    turns it on with one bell line, and the idea's example finds the file
    that shares no word with it."""
    monkeypatch.setenv(mm.ENV, str(model_dir))
    monkeypatch.setattr(M, "TARGETS", lambda _d: [])
    monkeypatch.setattr(M, "look_soon", lambda _d, **kw: False)
    monkeypatch.setattr(M, "_total_ram", lambda: 16 * GB)  # a usual PC; the figure itself is measured
    monkeypatch.setattr(BE, "_KEPT", {})
    monkeypatch.setattr(BE, "_MISSED", {})
    app = create_app(str(tmp_path / "home"))
    d, p = app.state.d, app.state.platform
    from iron_jarvis.daemon.routes.settings import config_writer
    from iron_jarvis.filesearch.service import SearchNotes

    config_writer(d)
    folder = tmp_path / "mail"
    folder.mkdir()
    (folder / "complaint.txt").write_text("Customer furious: parcel delivery late again.\n", encoding="utf-8")
    (folder / "recipe.txt").write_text("Bake bread with flour and water.\n", encoding="utf-8")
    p.config.search_roots = [str(folder)]
    assert M.state(p) == M.OFF and p.embedder.model == "mock"

    out = M.one_pass(d)
    cost = M.read(p.config.home)["costs"][M.builtin_choice()]
    assert cost["memory_measured"] is True and cost["memory_bytes"] <= 150 * MB, cost
    assert out["noticed"]["title"].startswith("Search by meaning is on. About ")
    assert M.state(p) == M.ON and p.embedder.model == mm.MODEL_NAME

    query = "the angry email about shipping"
    notes = SearchNotes()
    hits = p.filesearch.search(query, mode="semantic", notes=notes)
    assert notes.words_only is False
    assert hits and hits[0]["path"].endswith("complaint.txt"), hits
    assert not set(re.findall(r"[a-z]+", query)) & set(
        re.findall(r"[a-z]+", "customer furious: parcel delivery late again."))
