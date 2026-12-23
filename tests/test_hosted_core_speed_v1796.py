"""v1.796.0 — Focused regression tests for Build meta-harness runtime speed,
correctness, and security fixes (hosted-core).

Covers:
1. O(N) chunked delta accumulation + boundary-window seam redaction
   (``hosted/events.py``, ``hosted/history.py``, ``hosted/service.py``).
2. Non-blocking pre-turn git checkpoint capture + repo path cache
   (``hosted/service.py``, ``hosted/panes.py``).
3. ``RemoteProcess.current`` ContextVar race + burst snapshot starvation fix
   (``hosted/hostlink.py``).
4. Antigravity & OpenCode ``/model`` + ``/effort`` typed dispatch
   (``hosted/typed.py``, ``hosted/service.py``).
5. ``codehost`` overflow reset, Job ``members`` PID query, ``TCP_NODELAY``,
   off-loop snapshot encoding, and MCP raw bearer token stripping
   (``codehost.py``, ``hosted/hostlink.py``, ``hosted/adopt.py``,
   ``hosted/programs.py``, ``hosted/service.py``).
6. Right-pane routes served from ``TailLog`` memory cache when live
   (``daemon/routes/build_app_panes.py``).
7. 60 fps ``LIVE_MERGE_S`` + incremental ``after=`` / ``Last-Event-ID`` SSE
   resume, ``store.ensure_table`` memoization + SQLite indexes, and handoff
   helpers (``pane_exited``, ``open-terminal``, ``from-terminal``).
"""

from __future__ import annotations

import asyncio
import io
import json
import socket
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import create_engine, text as sa_text
from sqlmodel import SQLModel

from iron_jarvis import codehost as CH
from iron_jarvis.daemon.app import create_app
from iron_jarvis.detections import redact as REDACT
from iron_jarvis.hosted import adopt as ADOPT
from iron_jarvis.hosted import events as EV
from iron_jarvis.hosted import history as HIST
from iron_jarvis.hosted import hostlink as HL
from iron_jarvis.hosted import panes as PN
from iron_jarvis.hosted import programs as PG
from iron_jarvis.hosted import service as S
from iron_jarvis.hosted import store
from iron_jarvis.hosted import typed as T
from tests._build_app_helpers_v1409 import client, frames, new_session, stop_all, use_fake


def _sse_frames_with_ids(raw: str) -> list[tuple[str | None, dict[str, Any]]]:
    out: list[tuple[str | None, dict[str, Any]]] = []
    for block in raw.split("\n\n"):
        if not block.strip():
            continue
        fid: str | None = None
        data = ""
        for line in block.split("\n"):
            if line.startswith("id:"):
                fid = line[3:].strip()
            elif line.startswith("data:"):
                data += line[5:].strip()
        if data:
            out.append((fid, json.loads(data)))
    return out


# --------------------------------------------------------------------------- #
# 1. Seam redaction & O(N) chunked delta accumulation
# --------------------------------------------------------------------------- #
def test_event_accumulator_masks_secrets_split_across_chunks_and_compaction_seam() -> None:
    bearer_val = "synthetic_tok_9876543210"
    pwd_val = "synthetic_pass_55443322"
    url_pwd = "hunter_test_99"
    # Concatenated so no literal provider-looking secret sits in source.
    tok_prefix = "sk-" + "testfake"
    tok_tail = "9988776655"
    pem_body = "AAAA1111BBBB2222CCCC3333DDDD4444EEEE5555FFFF6666"
    filler = "word " * 820  # 4100 chars > _DELTA_COMPACT_AT (4096)

    cases: list[list[str]] = [
        # 2-chunk split on Bearer header
        ["Authorization: Bearer ", bearer_val, " ok"],
        # 3-chunk split on token shape
        ["key ", "sk-", "testfake", tok_tail, " end"],
        # Secret straddling the 4096-char compaction seam
        [filler[:-8], "password=", pwd_val, " trailing"],
        # URL credential straddling the compaction seam
        [filler[:-10], "https://alice:", url_pwd, "@example.invalid/api"],
        # PEM private key block straddling the compaction seam (split literals, synthetic body)
        [
            filler[:-20],
            "-----BEGIN " + "TEST PRIVATE KEY-----\n",
            pem_body[:24],
            pem_body[24:],
            "\n-----END " + "TEST PRIVATE KEY-----\n",
            "after",
        ],
    ]

    for chunks in cases:
        acc = EV.EventAccumulator()
        for ch in chunks:
            acc.append({"type": "text", "item": "i1", "turn": "t1", "delta": ch})
        got = acc.materialize()[0]["delta"]
        expected = REDACT.mask("".join(chunks))
        assert got == expected
        for leaked in (bearer_val, pwd_val, url_pwd, tok_prefix + tok_tail, pem_body):
            if leaked in "".join(chunks):
                assert leaked not in got


def test_mask_seam_and_accumulators_scale_linearly_not_quadratically(tmp_path: Path, monkeypatch) -> None:
    scanned = 0
    real_mask = EV.mask

    def counting_mask(text: str) -> str:
        nonlocal scanned
        scanned += len(text)
        return real_mask(text)

    monkeypatch.setattr(EV, "mask", counting_mask)

    n_chunks = 2_000
    chunk = "alpha beta gamma 01 "  # 20 chars -> 40,000 chars total
    total_chars = n_chunks * len(chunk)

    # EventAccumulator
    scanned = 0
    acc = EV.EventAccumulator()
    for _ in range(n_chunks):
        acc.append({"type": "text", "item": "m1", "turn": "t1", "delta": chunk})
    out = acc.materialize()
    assert len(out) == 1 and len(out[0]["delta"]) == total_chars
    # O(N^2) would scan ~40,000,000 chars; chunked + seam compaction scans O(N).
    assert scanned < total_chars * 4, f"EventAccumulator scanned {scanned} chars for {total_chars}"

    # TailLog.append + served
    scanned = 0
    tl = HIST.TailLog(tmp_path, "s-linear")
    tl.seeded = True
    try:
        for _ in range(n_chunks):
            tl.append({"type": "text", "item": "m1", "turn": "t1", "delta": chunk})
        view = tl.served(50)
        assert view is not None and len(view["events"][0]["delta"]) == total_chars
        assert scanned < total_chars * 4, f"TailLog scanned {scanned} chars for {total_chars}"
    finally:
        tl.close()

    # HostedTurn.add + materialize
    scanned = 0
    turn = S.HostedTurn("t1", "s-linear")
    for _ in range(n_chunks):
        turn.add({"type": "text", "item": "m1", "turn": "t1", "delta": chunk})
    assert len(turn.events[0]["delta"]) == total_chars
    assert scanned < total_chars * 4, f"HostedTurn scanned {scanned} chars for {total_chars}"

    # Direct mask_seam loop (coalesce_into path)
    scanned = 0
    buf = ""
    for _ in range(400):
        buf = EV.mask_seam(buf, chunk)
    assert len(buf) == 400 * len(chunk)
    assert scanned < 400 * (EV.SEAM_WINDOW + 128 + len(chunk)) * 2


# --------------------------------------------------------------------------- #
# 2. Non-blocking pre-turn git checkpoint & repo path cache
# --------------------------------------------------------------------------- #
async def test_send_user_starts_before_git_checkpoint_completes_and_awaits_before_done(
    tmp_path: Path, monkeypatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    app = create_app(str(tmp_path / "home"))
    use_fake(monkeypatch, "claude_resume", tmp_path / "fake.log")

    ckpt_started = asyncio.Event()
    ckpt_release = asyncio.Event()
    ckpt_finished = False
    order: list[str] = []
    gate_next = False
    real_record = PN.record_turn_start_async

    async def gated_record_turn_start(home, sid, folder, turn_id, *, bound=120.0, uid=""):
        nonlocal ckpt_finished
        if not gate_next:
            return await real_record(home, sid, folder, turn_id, bound=bound, uid=uid)
        order.append("ckpt_start")
        ckpt_started.set()
        await ckpt_release.wait()
        ckpt_finished = True
        order.append("ckpt_end")
        return True

    monkeypatch.setattr(PN, "record_turn_start_async", gated_record_turn_start)

    from iron_jarvis.hosted import claude as CL

    real_send_user = CL.ClaudeDriver.send_user

    async def spy_send_user(self, text, files):
        if gate_next:
            # Prove warm turn send_user fires BEFORE the git checkpoint finishes (0ms wall).
            assert not ckpt_finished, "warm-turn driver.send_user blocked waiting on pre-turn git checkpoint"
            order.append("send_user")
            ckpt_release.set()
        return await real_send_user(self, text, files)

    monkeypatch.setattr(CL.ClaudeDriver, "send_user", spy_send_user)

    try:
        async with client(app) as c:
            sid = (await new_session(c, work))["id"]
            # Turn 1 warms the process.
            r1 = await c.post(f"/build/app/sessions/{sid}/turn", json={"text": "warm", "turn_id": "t-warm-1"})
            assert r1.status_code == 200, r1.text
            assert frames(r1.text)[-1]["type"] == "done"

            # Turn 2 is warm: send_user must not wait on git checkpoint.
            gate_next = True
            r2 = await c.post(f"/build/app/sessions/{sid}/turn", json={"text": "hi", "turn_id": "t-ckpt"})
            assert r2.status_code == 200, r2.text
            assert frames(r2.text)[-1]["type"] == "done"
        assert "send_user" in order and "ckpt_end" in order
        assert order.index("send_user") < order.index("ckpt_end"), f"unexpected order: {order}"
        assert ckpt_finished is True
    finally:
        await stop_all(app)


async def test_mutating_tool_event_cancels_late_background_checkpoint(tmp_path: Path, monkeypatch) -> None:
    app = create_app(str(tmp_path / "home"))
    svc = S.service_for(app.state.platform)
    work = tmp_path / "work"
    work.mkdir()
    try:
        row = store.create(app.state.platform.engine, harness="claude-code", folder=str(work))
        live = svc._live(row)
        live.turn = S.HostedTurn("t-cancel", row.id)

        started = asyncio.Event()
        cancelled = False
        undo_release = asyncio.Event()
        undo_done = False

        async def slow_undo() -> None:
            nonlocal undo_done
            await undo_release.wait()
            undo_done = True

        async def slow_ckpt() -> None:
            nonlocal cancelled
            started.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                cancelled = True
                raise

        live.undo_close = asyncio.create_task(slow_undo())
        live.ckpt_abandon = threading.Event()
        live.ckpt_save = asyncio.create_task(slow_ckpt())
        await started.wait()

        # Read-only tools must NOT set abandon or cancel the snapshot.
        for ro_kind in ("read", "search", "web", "todo"):
            svc._emit(live, EV.make("tool", item=f"r-{ro_kind}", kind=ro_kind, status="running", title="Inspect"))
        await asyncio.sleep(0)
        assert not live.ckpt_abandon.is_set()
        assert not live.ckpt_save.done()
        assert not live.undo_close.done()

        # Non-read-only tool (e.g. subagent "task" or "edit"/"mcp"/"other") MUST set
        # ckpt_abandon synchronously and cancel ONLY ckpt_save — never undo_close.
        svc._emit(live, EV.make("tool", item="sub1", kind="task", status="running", title="Subagent edit"))
        assert live.ckpt_abandon.is_set(), "abandon must flip synchronously before next loop tick"
        with pytest.raises(asyncio.CancelledError):
            await live.ckpt_save
        assert cancelled is True
        assert not live.undo_close.cancelled(), "undo_close must never be cancelled by a mutating tool"

        # _end_turn still awaits undo_close to completion before emitting done.
        undo_release.set()
        await svc._end_turn(live, "completed")
        assert undo_done is True
        assert live.undo_close is None and live.ckpt_save is None and live.ckpt_abandon is None

        # Direct PN.record_turn_start_async(abandon=...) skips snapshot_tree when pre-set,
        # and drops _record when set mid-snapshot_tree.
        repo = tmp_path / "repo_abandon"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
        snap_calls = 0
        rec_calls = 0
        real_snap = PN.snapshot_tree
        real_rec = PN._record

        pre_abandoned = threading.Event()
        pre_abandoned.set()

        def spy_snap(folder, *, keep=None):
            nonlocal snap_calls
            snap_calls += 1
            return real_snap(folder, keep=keep)

        def spy_rec(*a, **kw):
            nonlocal rec_calls
            rec_calls += 1
            return real_rec(*a, **kw)

        monkeypatch.setattr(PN, "snapshot_tree", spy_snap)
        monkeypatch.setattr(PN, "_record", spy_rec)
        got_pre = await PN.record_turn_start_async(tmp_path / "home", row.id, str(repo), "t-pre", abandon=pre_abandoned)
        assert got_pre is None and snap_calls == 0 and rec_calls == 0

        mid_abandoned = threading.Event()

        def mid_snap(folder, *, keep=None):
            nonlocal snap_calls
            snap_calls += 1
            mid_abandoned.set()
            return "0" * 40

        monkeypatch.setattr(PN, "snapshot_tree", mid_snap)
        got_mid = await PN.record_turn_start_async(tmp_path / "home", row.id, str(repo), "t-mid", abandon=mid_abandoned)
        assert got_mid is None and snap_calls == 1 and rec_calls == 0
    finally:
        await stop_all(app)


def test_kept_repo_paths_caches_git_rev_parse(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)

    calls = 0
    real_git = PN._git

    def counting_git(args, folder, **kw):
        nonlocal calls
        if args and args[0] == "rev-parse":
            calls += 1
        return real_git(args, folder, **kw)

    monkeypatch.setattr(PN, "_git", counting_git)
    PN._REPO_PATHS_CACHE.clear()

    first = PN._kept_repo_paths(str(repo))
    second = PN._kept_repo_paths(str(repo))
    assert first is not None and first == second
    assert calls == 1, f"expected cached rev-parse (1 call), saw {calls}"


# --------------------------------------------------------------------------- #
# 3. RemoteProcess.current ContextVar race & burst snapshot starvation
# --------------------------------------------------------------------------- #
async def test_remote_process_current_contextvar_isolates_concurrent_writes(tmp_path: Path) -> None:
    sent_requests: list[tuple[dict[str, Any], bytes]] = []

    class DummyLink:
        alive = True

        def send(self, header: dict[str, Any], payload: Any = b"") -> None:
            pass

        def request(self, header: dict[str, Any], payload: bytes = b"", timeout: float = 5.0):
            sent_requests.append((dict(header), payload))
            return {"ok": True}, b""

        def register(self, tool_id: str, proc: HL.RemoteProcess) -> None:
            pass

        def unregister(self, tool_id: str) -> None:
            pass

    loop = asyncio.get_running_loop()
    proc = HL.RemoteProcess(["echo"], env={}, cwd=str(tmp_path), name="claude", home=tmp_path, sid="s-race")
    proc.link = DummyLink()  # type: ignore[assignment]
    proc._loop = loop
    proc._pid = 1234
    proc.snapshot_source = lambda: ({"seq": proc.last_seq, "ok": True}, True)

    inside_current: list[int | None] = []
    inside_drops: list[bool] = []
    child_current: list[int | None] = []
    concurrent_current: list[int | None] = []
    concurrent_drops: list[bool] = []

    async def child_from_message() -> None:
        child_current.append(proc.current)

    child_tasks: list[asyncio.Task] = []

    def on_message(obj: dict[str, Any]) -> None:
        inside_current.append(proc.current)
        inside_drops.append(proc.drops_write())
        child_tasks.append(asyncio.create_task(child_from_message()))

    proc._on_message = on_message
    proc._on_exit = lambda rc: None

    # --- Case A: Replay mode — concurrent HTTP write MUST NOT be dropped ---
    proc.replay = (10, 10)
    proc._inbox.append(("line", 1, {"a": 1}))
    proc._inbox.append(("line", 2, {"a": 2}))
    drain_task = asyncio.create_task(proc._drain())

    async def concurrent_http_call() -> None:
        # Runs during _drain()'s `await asyncio.sleep(0)` between line 1 and line 2.
        concurrent_current.append(proc.current)
        concurrent_drops.append(proc.drops_write())
        await proc.awrite({"concurrent": True})

    http_task = asyncio.create_task(concurrent_http_call())
    await asyncio.gather(drain_task, http_task)
    await asyncio.gather(*child_tasks)

    assert inside_current == [1, 2]
    assert inside_drops == [True, True]
    assert child_current == [1, 2], "child task spawned inside on_message must inherit ContextVar"
    assert concurrent_current == [None], "sibling HTTP task must not see _drain's line seq"
    assert concurrent_drops == [False], "sibling HTTP write during replay must NOT be dropped"
    assert any(h.get("t") == "write" for h, _ in sent_requests), "concurrent write must reach codehost"

    # --- Case B: Streaming mode — concurrent write MUST include atomic state snapshot ---
    sent_requests.clear()
    proc.replay = None
    proc._inbox.append(("line", 3, {"b": 3}))
    proc._inbox.append(("line", 4, {"b": 4}))
    drain_task2 = asyncio.create_task(proc._drain())

    async def concurrent_stream_write() -> None:
        await proc.awrite({"steer": True})

    http_task2 = asyncio.create_task(concurrent_stream_write())
    await asyncio.gather(drain_task2, http_task2)

    writes = [(h, p) for h, p in sent_requests if h.get("t") == "write"]
    assert len(writes) == 1
    assert isinstance(writes[0][0].get("snap"), int) and writes[0][0]["snap"] > 0, (
        "concurrent streaming write must carry atomic state snapshot"
    )
    if proc._snap_timer is not None:
        proc._snap_timer.cancel()


async def test_remote_process_burst_snapshot_never_starves(tmp_path: Path) -> None:
    snaps: list[tuple[dict[str, Any], bytes]] = []

    class DummyLink:
        alive = True

        def send(self, header: dict[str, Any], payload: bytes = b"") -> None:
            if header.get("t") == "snapshot":
                assert isinstance(payload, bytes), f"HostLink.send must receive bytes, got {type(payload)}"
                snaps.append((dict(header), payload))

    loop = asyncio.get_running_loop()
    proc = HL.RemoteProcess(["echo"], env={}, cwd=str(tmp_path), name="claude", home=tmp_path, sid="s-burst")
    proc.link = DummyLink()  # type: ignore[assignment]
    proc._loop = loop
    proc._pid = 1234
    proc.snapshot_source = lambda: ({"seq": proc.last_seq}, True)
    proc._on_exit = lambda rc: None

    def on_message(obj: dict[str, Any]) -> None:
        # Simulate the snapshot timer firing mid-line while _drain() is busy.
        if proc.current == 2:
            proc._take_snapshot()

    proc._on_message = on_message
    for i in range(1, 6):
        proc._inbox.append(("line", i, {"n": i}))
    await proc._drain()
    if isinstance(proc._snap_timer, asyncio.Task):
        await proc._snap_timer
    if proc._snap_timer is not None:
        proc._snap_timer.cancel()

    # Without _snap_pending, the mid-burst timer firing while _drain_seq != None
    # was dropped and deferred until the burst ended. With _snap_pending, it
    # fires immediately at the end of line 2 (and queues strict UTF-8 bytes).
    assert any(h.get("seq") == 2 and json.loads(p.decode("utf-8")) == {"seq": 2} for h, p in snaps), (
        f"expected bytes snapshot at seq 2 during burst, got {snaps}"
    )


async def test_remote_process_stale_async_snapshot_dropped_when_awrite_supersedes_same_seq(
    tmp_path: Path, monkeypatch
) -> None:
    sent_snaps: list[tuple[dict[str, Any], bytes]] = []
    sent_writes: list[tuple[dict[str, Any], bytes]] = []

    class DummyLink:
        alive = True

        def send(self, header: dict[str, Any], payload: bytes = b"") -> None:
            if header.get("t") == "snapshot":
                sent_snaps.append((dict(header), payload))

        def request(self, header: dict[str, Any], payload: bytes = b"", timeout: float = 5.0):
            sent_writes.append((dict(header), payload))
            return {"ok": True}, b""

    loop = asyncio.get_running_loop()
    proc = HL.RemoteProcess(["echo"], env={}, cwd=str(tmp_path), name="claude", home=tmp_path, sid="s-gen")
    proc.link = DummyLink()  # type: ignore[assignment]
    proc._loop = loop
    proc._pid = 1234
    proc.last_seq = 50

    cur_state: list[tuple[dict[str, Any], bool]] = [({"ver": "old"}, False)]
    proc.snapshot_source = lambda: cur_state[0]

    old_entered = threading.Event()
    old_release = threading.Event()
    real_encode = HL._encode_payload

    def gated_encode(payload: Any) -> bytes:
        if isinstance(payload, dict) and payload.get("ver") == "old":
            old_entered.set()
            old_release.wait(timeout=5.0)
        return real_encode(payload)

    monkeypatch.setattr(HL, "_encode_payload", gated_encode)

    # 1. Start async snapshot for seq=50 ("old", busy=False); pause mid-encode.
    proc._take_snapshot()
    stale_task = proc._snap_timer
    assert isinstance(stale_task, asyncio.Task)
    await asyncio.to_thread(old_entered.wait, 5.0)
    assert old_entered.is_set()

    # 2. While "old" is encoding off-loop, awrite() sends a newer atomic state
    # at the exact same seq=50 ("new", busy=True).
    cur_state[0] = ({"ver": "new"}, True)
    await proc.awrite({"user": "go"})

    # 3. Release the paused worker encoding "old" and let the task settle.
    old_release.set()
    try:
        await stale_task
    except asyncio.CancelledError:
        pass
    if proc._snap_timer is not None:
        proc._snap_timer.cancel()

    # The newer atomic write snapshot was sent; the stale async snapshot was dropped.
    assert len(sent_writes) == 1
    hdr, raw = sent_writes[0]
    assert hdr.get("snap_seq") == 50 and hdr.get("busy") is True
    assert json.loads(raw[: hdr["snap"]].decode("utf-8")) == {"ver": "new"}
    assert sent_snaps == [], f"stale async snapshot at same seq must be dropped, got {sent_snaps}"


# --------------------------------------------------------------------------- #
# 4. Antigravity & OpenCode /model and /effort dispatch
# --------------------------------------------------------------------------- #
def test_typed_builtin_covers_antigravity_and_opencode_without_changing_codex() -> None:
    models = [{"id": "agy-pro", "label": "AGY Pro", "efforts": ["low", "high"]}]
    assert T.typed_builtin("antigravity", "/model agy-pro", models) == ("model", "agy-pro")
    assert T.typed_builtin("antigravity", "/effort high", models) == ("effort", "high")
    assert T.typed_builtin("opencode", "/model agy-pro", models) == ("model", "agy-pro")
    assert T.typed_builtin("opencode", "/effort low", models) == ("effort", "low")
    # Preserved Codex pin: Codex does not use typed_builtin.
    assert T.typed_builtin("codex", "/model gpt-5", []) is None


async def test_antigravity_and_opencode_slash_model_and_effort_do_not_start_process(
    tmp_path: Path, monkeypatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    app = create_app(str(tmp_path / "home"))
    svc = S.service_for(app.state.platform)

    started: list[str] = []
    monkeypatch.setattr(S, "binary_for", lambda h: (started.append(h), None)[1])
    monkeypatch.setattr(
        svc,
        "_models",
        lambda h: [{"id": f"{h}-pro", "label": f"{h.title()} Pro", "efforts": ["low", "high"]}],
    )

    try:
        async with client(app) as c:
            for harness in ("antigravity", "opencode"):
                sid = (await new_session(c, work, harness=harness))["id"]
                r1 = await c.post(
                    f"/build/app/sessions/{sid}/turn",
                    json={"text": f"/model {harness}-pro", "turn_id": f"t-m-{harness}"},
                )
                assert r1.status_code == 200, r1.text
                ev1 = frames(r1.text)
                assert ev1[-1]["type"] == "done" and ev1[-1]["stop"] == "completed"
                assert any(e["type"] == "notice" and f"{harness.title()} Pro" in e.get("text", "") for e in ev1)

                r2 = await c.post(
                    f"/build/app/sessions/{sid}/turn",
                    json={"text": "/effort high", "turn_id": f"t-e-{harness}"},
                )
                assert r2.status_code == 200, r2.text
                ev2 = frames(r2.text)
                assert ev2[-1]["type"] == "done" and ev2[-1]["stop"] == "completed"
                assert any(e["type"] == "notice" and "high" in e.get("text", "") for e in ev2)

                view = (await c.get(f"/build/app/sessions/{sid}")).json()["session"]
                assert view["model"] == f"{harness}-pro"
                assert view["effort"] == "high"
        assert started == [], f"typed /model & /effort must not spawn any process, saw {started}"
    finally:
        await stop_all(app)


# --------------------------------------------------------------------------- #
# 5. codehost overflow reset, Job members, TCP_NODELAY, off-loop JSON, MCP leak
# --------------------------------------------------------------------------- #
def test_codehost_tool_take_snapshot_resets_overflowed_once_drained(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(CH, "MAX_TOOL_BUFFER", 64)
    host = CH.Host(tmp_path)
    tool = CH.Tool(host, "t1", "s1", [sys.executable], {}, str(tmp_path), False)

    # Drive Tool._read_out directly so reverting either _read_out's _dropped_upto
    # tracking or take_snapshot's overflowed reset breaks this test.
    raw_stream = b"".join(f"line-{i:02d}-payload-bytes\n".encode("utf-8") for i in range(1, 7))
    tool.proc = SimpleNamespace(
        stdout=io.BytesIO(raw_stream),
        wait=lambda timeout=10: 0,
        poll=lambda: 0,
    )  # type: ignore[assignment]
    tool._read_out()

    assert tool.seq == 6
    assert tool.overflowed is True
    assert tool._dropped_upto >= 1

    # Snapshot BEFORE the dropped boundary keeps overflowed=True.
    tool.take_snapshot(tool._dropped_upto - 1, b'{"ok":true}', False)
    assert tool.overflowed is True

    # Snapshot AT/PAST the dropped boundary clears overflowed=False and drains lines.
    tool.take_snapshot(tool.seq, b'{"ok":true}', False)
    assert tool.overflowed is False
    assert tool.buffered == 0
    assert len(tool.lines) == 0


def test_codehost_members_command_and_programs_spec_of_remote_process(tmp_path: Path) -> None:
    host = CH.Host(tmp_path)
    tool = CH.Tool(host, "t1", "s1", [sys.executable], {}, str(tmp_path), False)
    tool.pid = 4242
    tool.member_pids = lambda: [4242, 4243]  # type: ignore[method-assign]
    host.tools["t1"] = tool

    sent_conn: list[dict[str, Any]] = []

    class StubConn:
        def send(self, h: dict[str, Any], payload: bytes = b"") -> None:
            sent_conn.append(dict(h))

    host.handle(StubConn(), {"t": "members", "tool": "t1", "re": 7}, b"")  # type: ignore[arg-type]
    assert sent_conn == [{"t": "re", "re": 7, "ok": True, "pids": [4242, 4243]}]

    class StubLink:
        alive = True

        def request(self, header: dict[str, Any], payload: bytes = b"", timeout: float = 5.0):
            replies: list[dict[str, Any]] = []

            class OneConn:
                def send(self, h: dict[str, Any], p: bytes = b"") -> None:
                    replies.append(dict(h))

            host.handle(OneConn(), {**header, "re": 1}, payload)  # type: ignore[arg-type]
            return replies[0], b""

    proc = HL.RemoteProcess([sys.executable], env={}, cwd=str(tmp_path), name="claude",
                            home=tmp_path, sid="s1", tool_id="t1")
    proc._pid = 4242
    proc.link = StubLink()  # type: ignore[assignment]
    assert proc.member_pids() == [4242, 4243]

    live = SimpleNamespace(sid="s1", running=True, proc=proc, first_step_proc=proc, first_step_at=100.0)
    spec = PG.spec_of(live)
    assert spec[0] == "s1" and spec[1] == 4242 and spec[2] is proc
    assert 4243 in PG._members(4242, spec[2])
    assert 4242 not in PG._members(4242, spec[2])

    # Local fallback inspects proc.local.proc's Job (and falls back to proc if none).
    fake_job = SimpleNamespace(closed=False, member_pids=lambda: [5050, 5051])
    local_child = SimpleNamespace(pid=5050)
    proc.local = SimpleNamespace(pid=5050, proc=local_child)  # type: ignore[assignment]
    from iron_jarvis.core import procs as _procs
    orig_job_of = _procs._job_of
    try:
        _procs._job_of = lambda p: fake_job if p is local_child else None  # type: ignore[assignment]
        spec_local = PG.spec_of(live)
        assert spec_local[1] == 5050 and spec_local[2] is fake_job
    finally:
        _procs._job_of = orig_job_of  # type: ignore[assignment]


def test_tcp_nodelay_enabled_on_codehost_and_hostlink(tmp_path: Path, monkeypatch) -> None:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    c_sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    s_sock, _ = listener.accept()
    listener.close()
    try:
        s_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 0)
        c_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 0)
        host = CH.Host(tmp_path)
        host.token = "tok-nodelay-test"

        srv_thread = threading.Thread(target=host.serve_conn, args=(s_sock,), daemon=True)
        srv_thread.start()

        monkeypatch.setattr(HL.socket, "create_connection", lambda addr, timeout=None: c_sock)
        got = HL._hello(tmp_path, {"port": port, "token": host.token})
        assert got is not None
        out_sock, rfile, welcome = got
        assert out_sock is c_sock
        assert welcome.get("t") == "welcome"
        assert c_sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY) != 0
        assert s_sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY) != 0

        rfile.close()
        c_sock.close()
        srv_thread.join(timeout=5)
    finally:
        for sk in (c_sock, s_sock):
            try:
                sk.close()
            except OSError:
                pass


async def test_mcp_raw_tokens_stripped_from_kept_snapshot_and_adopt_offloads_json(
    tmp_path: Path, monkeypatch
) -> None:
    secret_bearer = "Bearer synthetic_mcp_bearer_0011223344"
    svc = SimpleNamespace(tokens=SimpleNamespace(digests={"s-mcp": "digest-hex"}))
    live = SimpleNamespace(
        sid="s-mcp",
        harness="opencode",
        folder=str(tmp_path),
        caps={"memory": True},
        restart=False,
        kept={
            "rules_note": "ok",
            "acp_servers": [
                {"name": "iron-jarvis", "url": "http://127.0.0.1:9999/mcp",
                 "headers": [{"name": "Authorization", "value": secret_bearer}]},
            ],
        },
        driver=SimpleNamespace(state=lambda: {"kind": "acp"}),
        turn=None,
        asks={},
        title="t",
        started_notified=True,
        background_tasks={},
        subagents={},
    )

    data, _busy = ADOPT.state_data(svc, live)
    assert "acp_servers" not in ((data.get("service") or {}).get("kept") or {})
    blob, _ = ADOPT.state_blob(svc, live)
    assert secret_bearer.encode() not in blob
    assert b"acp_servers" not in blob

    # watch() passes dict snapshot_source so json.dumps runs off the event loop in _encode_payload.
    proc = SimpleNamespace(snapshot_source=None)
    ADOPT.watch(svc, live, proc)
    assert callable(proc.snapshot_source)
    snap_out, snap_busy = proc.snapshot_source()
    assert isinstance(snap_out, dict) and isinstance(snap_busy, bool)
    assert HL._encode_payload(snap_out) == blob

    # Legacy snapshot containing raw-token acp_servers is stripped on adopt.
    captured_acp: list[Any] = []

    class FakeDriver:
        notes_started_on_stop = False

        def __init__(self, acp_servers):
            captured_acp.append(acp_servers)

        def restore(self, kept):
            pass

        def on_message(self, obj):
            pass

        def after_restore(self):
            pass

    app = create_app(str(tmp_path / "home"))
    real_svc = S.service_for(app.state.platform)
    try:
        row = store.create(app.state.platform.engine, harness="opencode", folder=str(tmp_path))
        monkeypatch.setattr(
            real_svc,
            "_new_driver",
            lambda live_, row_, write_, *, emit=None, ask=None, rules_note="", acp_servers=(): FakeDriver(acp_servers),
        )
        legacy_state = {
            "v": ADOPT.STATE_VERSION,
            "harness": "opencode",
            "driver": {"kind": "acp"},
            "service": {
                "turn": None,
                "asks": [],
                "title": "",
                "caps": {"memory": True},
                "folder": str(tmp_path),
                "restart": False,
                "token": "deadbeef",
                "kept": {
                    "rules_note": "",
                    "acp_servers": [
                        {
                            "name": "iron-jarvis",
                            "url": "http://127.0.0.1:9999/mcp",
                            "headers": [{"name": "Authorization", "value": secret_bearer}],
                        },
                        {"name": "plain-docs", "url": "http://127.0.0.1:8080/docs"},
                    ],
                },
            },
        }

        class FakeLink:
            alive = True

            def register(self, tid, p):
                pass

            def unregister(self, tid):
                pass

            def send(self, h, p=b""):
                pass

        info = {"tool": "tool-1", "sid": row.id, "pid": 9999}

        def fake_attach(self, link, loop, on_m, on_c):
            self._loop, self._on_message, self._on_exit = loop, on_m, on_c
            self.link = link
            self._pid = 9999
            return (
                {"ok": True, "pid": 9999, "snap_seq": 0, "overflowed": False},
                json.dumps(legacy_state).encode("utf-8"),
            )

        monkeypatch.setattr(HL.RemoteProcess, "attach", fake_attach)
        monkeypatch.setattr(HL.RemoteProcess, "release", lambda self, replay: None)
        ok = await ADOPT._adopt_one(real_svc, FakeLink(), info)
        assert ok is True
        assert "acp_servers" not in real_svc.live[row.id].kept
        assert len(captured_acp) == 1
        names = [s.get("name") for s in captured_acp[0]]
        assert "iron-jarvis" not in names
        assert "plain-docs" in names
    finally:
        await stop_all(app)


# --------------------------------------------------------------------------- #
# 6. Right-pane routes served from TailLog memory cache when live
# --------------------------------------------------------------------------- #
async def test_right_pane_routes_use_tail_log_cache_for_live_sessions(
    tmp_path: Path, monkeypatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    app = create_app(str(tmp_path / "home"))
    svc = S.service_for(app.state.platform)
    try:
        async with client(app) as c:
            sid = (await new_session(c, work))["id"]
            row = await svc._row(sid)
            live = svc._live(row)
            live.log.seed()
            live.log.append(EV.make("user", text="hello", turn="t1"))
            live.log.append(EV.make("text", delta="hi", item="m1", turn="t1"))
            live.log.append(EV.make("done", stop="completed", turn="t1", input_tokens=10, output_tokens=5))

            disk_reads = 0
            real_read = EV.EventLog.read

            def spy_read(self, limit=EV.MAX_LINES):
                nonlocal disk_reads
                disk_reads += 1
                return real_read(self, limit)

            monkeypatch.setattr(EV.EventLog, "read", spy_read)

            for path in (
                f"/build/app/sessions/{sid}/changes",
                f"/build/app/sessions/{sid}/changes?scope=turn",
                f"/build/app/sessions/{sid}/usage",
                f"/build/app/sessions/{sid}/context",
                f"/build/app/sessions/{sid}/overview",
            ):
                r = await c.get(path)
                assert r.status_code == 200, f"{path}: {r.status_code} {r.text}"
            assert disk_reads == 0, f"live right-pane routes hit disk {disk_reads} times"

            # When > TAIL_EVENTS exist (older is not None), /overview & /context still use memory
            # while /usage falls back to disk for exact lifetime totals.
            live.log.prior_total = HIST.TAIL_EVENTS + 50
            live.log.prior = [(i, EV.make("notice", text=f"old-{i}")) for i in range(HIST.TAIL_EVENTS)]
            assert (await c.get(f"/build/app/sessions/{sid}/overview")).status_code == 200
            assert (await c.get(f"/build/app/sessions/{sid}/context")).status_code == 200
            assert disk_reads == 0
            assert (await c.get(f"/build/app/sessions/{sid}/usage")).status_code == 200
            assert disk_reads == 1
    finally:
        await stop_all(app)


# --------------------------------------------------------------------------- #
# 7a. 60 fps LIVE_MERGE_S & incremental after= / Last-Event-ID SSE resume
# --------------------------------------------------------------------------- #
async def test_live_merge_s_and_incremental_after_resume_live_and_disk(tmp_path: Path) -> None:
    assert S.LIVE_MERGE_S == pytest.approx(0.016)

    # Running turn: resume mid-delta and across subsequent events with zero duplicates.
    turn = S.HostedTurn("t-resume", "s1")
    turn.add({"type": "text", "item": "m1", "turn": "t-resume", "delta": "Hello "})
    turn.add({"type": "text", "item": "m1", "turn": "t-resume", "delta": "world"})
    turn.add({"type": "tool", "item": "x1", "turn": "t-resume", "kind": "read", "status": "running", "title": "Read"})

    first_chunks: list[str] = []

    async def collect_partial() -> None:
        async for ch in turn.follow():
            first_chunks.append(ch)
            break

    await collect_partial()
    initial = _sse_frames_with_ids("".join(first_chunks))
    assert [f["type"] for _, f in initial] == ["text", "tool"]
    assert initial[0][0] == "0:11"
    assert initial[1][0] == "1:0"

    # Resume mid-delta of event 0 (`after="0:6"`) before turn ends, then stream more events.
    resumed_chunks: list[str] = []

    async def collect_resumed() -> None:
        async for ch in turn.follow(after="0:6"):
            resumed_chunks.append(ch)

    task = asyncio.create_task(collect_resumed())
    await asyncio.sleep(0)
    turn.add({"type": "tool", "item": "x1", "turn": "t-resume", "kind": "read", "status": "ok", "title": "Read"})
    turn.add({"type": "done", "turn": "t-resume", "stop": "completed"})
    turn.end("completed")
    await asyncio.wait_for(task, 5)

    resumed = _sse_frames_with_ids("".join(resumed_chunks))
    assert resumed[0][1]["type"] == "text" and resumed[0][1]["delta"] == "world"
    assert any(f["type"] == "tool" and f.get("status") == "ok" for _, f in resumed)
    assert resumed[-1][1]["type"] == "done"

    # Invalid / out-of-range cursor safely falls back to full replay.
    fallback_chunks = [ch async for ch in turn.follow(after="99:99")]
    fallback = _sse_frames_with_ids("".join(fallback_chunks))
    assert fallback[0][1]["delta"] == "Hello world"

    # HTTP route supports both ?after= and Last-Event-ID header on completed (disk) turns.
    work = tmp_path / "work"
    work.mkdir()
    app = create_app(str(tmp_path / "home"))
    svc = S.service_for(app.state.platform)
    try:
        async with client(app) as c:
            sid = (await new_session(c, work))["id"]
            row = await svc._row(sid)
            live = svc._live(row)
            live.log.append(EV.make("text", delta="abcdef", item="m1", turn="tdisk"))
            live.log.append(EV.make("done", stop="completed", turn="tdisk"))
            live.log.flush()

            r_q = await c.get(f"/build/app/sessions/{sid}/turns/tdisk/stream", params={"after": "0:3"})
            assert r_q.status_code == 200
            ev_q = _sse_frames_with_ids(r_q.text)
            assert ev_q[0][1]["delta"] == "def"
            assert ev_q[-1][1]["type"] == "done"

            r_hdr = await c.get(
                f"/build/app/sessions/{sid}/turns/tdisk/stream",
                headers={"Last-Event-ID": "0:6"},
            )
            assert r_hdr.status_code == 200
            ev_hdr = _sse_frames_with_ids(r_hdr.text)
            assert [f["type"] for _, f in ev_hdr] == ["done"]
    finally:
        await stop_all(app)


# --------------------------------------------------------------------------- #
# 7b. store.ensure_table memoization & SQLite indexes
# --------------------------------------------------------------------------- #
def test_store_ensure_table_memoizes_and_adds_sqlite_indexes(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "fresh.db"
    engine = create_engine(f"sqlite:///{db_path}")
    create_calls = 0
    tbl = store.HostedSessionRecord.__table__  # type: ignore[attr-defined]
    real_create = tbl.create

    def spy_create(*args, **kwargs):
        nonlocal create_calls
        create_calls += 1
        return real_create(*args, **kwargs)

    monkeypatch.setattr(tbl, "create", spy_create)
    try:
        store.ensure_table(engine)
        store.ensure_table(engine)
        store.ensure_table(engine)
        assert create_calls == 1, f"ensure_table should memoize per engine, ran DDL {create_calls} times"

        with engine.connect() as conn:
            idxs = {row[1] for row in conn.execute(sa_text("PRAGMA index_list('hostedsessionrecord')")).fetchall()}
        assert "ix_hostedsessionrecord_handed_from" in idxs
        assert "ix_hostedsessionrecord_archived_at" in idxs
    finally:
        engine.dispose()

    # Upgraded legacy DB without those two indexes gets them created idempotently.
    legacy_db = tmp_path / "legacy.db"
    legacy_engine = create_engine(f"sqlite:///{legacy_db}")
    try:
        with legacy_engine.begin() as conn:
            conn.execute(sa_text(
                "CREATE TABLE hostedsessionrecord ("
                "id TEXT PRIMARY KEY, harness TEXT, folder TEXT, handed_from TEXT, archived_at TEXT)"
            ))
        store.ensure_table(legacy_engine)
        with legacy_engine.connect() as conn:
            idxs2 = {row[1] for row in conn.execute(sa_text("PRAGMA index_list('hostedsessionrecord')")).fetchall()}
        assert "ix_hostedsessionrecord_handed_from" in idxs2
        assert "ix_hostedsessionrecord_archived_at" in idxs2
    finally:
        legacy_engine.dispose()


# --------------------------------------------------------------------------- #
# 7c. Handoff helpers: pane_exited, open-terminal, from-terminal
# --------------------------------------------------------------------------- #
def test_pane_exited_handles_starship_and_oh_my_posh_without_breaking_fake_backend() -> None:
    starship_tail = "user@box ~/work main\n❯ "

    # Real shell (shell_pid > 0) with custom prompt and no child program -> exited (True).
    pane_idle = SimpleNamespace(
        shell="powershell", shell_pid=4321,
        output_tail=lambda: starship_tail, running_program=lambda: None,
    )
    assert S.pane_exited(pane_idle) is True

    # Real shell still running claude -> NOT exited (False).
    pane_busy = SimpleNamespace(
        shell="powershell", shell_pid=4321,
        output_tail=lambda: starship_tail, running_program=lambda: "claude",
    )
    assert S.pane_exited(pane_busy) is False

    # FakeBackend (shell_pid=None) with unrecognized prompt -> stays False.
    pane_fake = SimpleNamespace(
        shell="powershell", shell_pid=None,
        output_tail=lambda: starship_tail, running_program=lambda: None,
    )
    assert S.pane_exited(pane_fake) is False

    # Claude TUI chrome still visible -> False even if running_program returns None.
    claude_tail = "❯ \n? for shortcuts   bypass permissions on"
    pane_claude_ui = SimpleNamespace(
        shell="powershell", shell_pid=4321,
        output_tail=lambda: claude_tail, running_program=lambda: None,
    )
    assert S.pane_exited(pane_claude_ui) is False


async def test_open_terminal_accepts_cols_rows_and_returns_pane_row(
    tmp_path: Path, monkeypatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    app = create_app(str(tmp_path / "home"))
    captured_body: dict[str, Any] = {}

    class FakeSession:
        id = "term-xyz"

        def info(self):
            return {
                "id": self.id,
                "title": "Claude Code",
                "cwd": str(work),
                "shell": "powershell",
                "alive": True,
                "cols": captured_body.get("cols", 120),
                "rows": captured_body.get("rows", 36),
            }

    from iron_jarvis.daemon.routes import terminals as TR

    def fake_launch(platform, body, **kw):
        captured_body["cols"] = body.cols
        captured_body["rows"] = body.rows
        return FakeSession()

    monkeypatch.setattr(TR, "launch_pane", fake_launch)
    monkeypatch.setattr(TR, "pane_row", lambda platform, info: {**info, "can_open_in_code": False})
    try:
        row = store.create(
            app.state.platform.engine,
            harness="claude-code",
            folder=str(work),
            harness_session_id="11111111-1111-1111-1111-111111111111",
        )
        async with client(app) as c:
            r = await c.post(f"/build/app/sessions/{row.id}/open-terminal", json={"cols": 140, "rows": 42})
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["terminal_id"] == "term-xyz"
            assert isinstance(body.get("pane"), dict) and body["pane"]["id"] == "term-xyz"
            assert body["pane"]["cols"] == 140 and body["pane"]["rows"] == 42
            assert captured_body == {"cols": 140, "rows": 42}
    finally:
        await stop_all(app)


async def test_from_terminal_falls_back_to_disk_sessions_for_hand_typed_claude(
    tmp_path: Path, monkeypatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    app = create_app(str(tmp_path / "home"))

    old_uuid = "11111111-1111-1111-1111-111111111111"
    new_uuid = "22222222-2222-2222-2222-222222222222"
    # Pre-existing Code-view session already owns old_uuid.
    store.create(app.state.platform.engine, harness="claude-code", folder=str(work), harness_session_id=old_uuid)

    pane = SimpleNamespace(
        id="term-claude-hand",
        cwd=str(work),
        shell="powershell",
        alive=True,
        claude_session_id=None,
        accounts={},
        shell_pid=1234,
        created_at=None,
        activity=lambda: SimpleNamespace(cli="claude"),
        running_program=lambda: None,
        output_tail=lambda: "user@box ~/work main\n❯ ",
    )
    app.state.platform.terminals = SimpleNamespace(
        get=lambda tid: pane if tid == pane.id else None,
        list=lambda: [pane],
    )

    monkeypatch.setattr(
        S,
        "disk_sessions",
        lambda harness, home, folder, since=None: (
            [
                {"id": new_uuid, "title": "Hand typed"},
                {"id": old_uuid, "title": "Older"},
            ]
            if harness == "claude-code"
            else []
        ),
    )

    try:
        async with client(app) as c:
            r = await c.post(f"/build/app/from-terminal/{pane.id}")
            assert r.status_code == 201, r.text
            row = r.json()
            assert row["harness"] == "claude-code"
            assert row["harness_session_id"] == new_uuid
            assert pane.claude_session_id == new_uuid
    finally:
        await stop_all(app)
