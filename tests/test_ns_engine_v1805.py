"""Stage 1 Native Swarm Engine tests (v1.805.0).

Covers all five Stage 1 components with falsifiable tests:
1. ``harness/team.py``: ``mode="standard"`` (omitted on disk & views for 100%
   legacy compat) vs ``mode="swarm"`` + invalid mode refusal.
2. ``harness/branches.py``: per-worker isolated sub-worktrees, parallel edits,
   secret file refusal/exclusion (``.env``, ``*.pem``, ``*.key``, ``secrets.*``),
   clean ``--no-ff`` merge, conflict detection + clean ``git merge --abort``,
   and strict cleanup isolation.
3. ``harness/swarm_board.py``: atomic disk writes, secret masking BEFORE
   clipping, incremental ``after=<seq>``, mention parsing (``@name``,
   ``@prefix``, ``@all``, ``[done]``), corrupt-line resilience, ``hosted/
   swarm_view.read_swarm_dir`` compatibility, and ``read_persisted_swarm``.
4. ``harness/swarm.py``: end-to-end ``swarm_plan`` -> sharded ``swarm_spawn``
   -> direct ``doer-1 <-> rev-1`` peer bounce WITHOUT waking Lead ->
   ``rev-1`` approves ``@coordinator [done]`` -> ``swarm_merge`` ->
   ``swarm_retire``; ``1``-, ``4``-, and ``32``-stream mock schedulers with
   real barrier synchronization and ``queued`` transitions; strict model seat
   & ``local_only=True`` enforcement; deterministic zero-LLM stall watcher;
   and clean cancellation / ``close()``.
5. ``harness/swarm_tools.py`` + registry gate: clean refusals outside an active
   Swarm session, Lead-only vs Worker enforcement, and zero leakage into
   ``CODING_TOOLS`` / ``LOCAL_CODING_TOOLS``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis.git.integration import default_identity, git_env, run_git
from iron_jarvis.harness import branches as B
from iron_jarvis.harness import mode as M
from iron_jarvis.harness import swarm as S
from iron_jarvis.harness import swarm_board as SB
from iron_jarvis.harness import swarm_tools as ST
from iron_jarvis.harness import team as T
from iron_jarvis.hosted import swarm_view as HSV
from iron_jarvis.platform import build_platform
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.tools.permissions import PermissionEngine


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _git(cwd: Path, *args: str) -> str:
    res = run_git(list(args), cwd, timeout=30.0, env=git_env(), identity=False, encoding="utf-8")
    assert res.ok, f"git {' '.join(args)} failed: {res.err or res.out}"
    return res.out.strip()


def _init_git_repo(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "shared.py").write_text("VALUE = 1\n", encoding="utf-8", newline="\n")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "-A")
    _git(repo, *default_identity(), "commit", "-q", "-m", "initial")
    return repo


class _MockStreamScheduler:
    """Protocol-compatible mock scheduler supporting 1 / 4 / 32 stream pools."""

    def __init__(self, max_streams: int) -> None:
        self.max_streams = max_streams
        self._sem = asyncio.Semaphore(max_streams)
        self.active = 0
        self.peak_active = 0
        self.queued = 0
        self.queued_owners: list[str] = []

    def is_saturated(self, provider: str, model: str) -> bool:
        return self.active >= self.max_streams

    def snapshot(self) -> list[dict[str, Any]]:
        return [
            {
                "pool": "default",
                "max_streams": self.max_streams,
                "active": self.active,
                "queued": self.queued,
            }
        ]

    @contextlib.asynccontextmanager
    async def acquire(
        self,
        provider: str,
        model: str,
        *,
        owner: str = "",
        on_queued: Any = None,
    ):
        if self._sem.locked():
            self.queued += 1
            if owner:
                self.queued_owners.append(owner)
            if callable(on_queued):
                on_queued(f"Waiting for slot ({self.active}/{self.max_streams})")
            try:
                await self._sem.acquire()
            finally:
                self.queued = max(0, self.queued - 1)
        else:
            await self._sem.acquire()
        self.active += 1
        if self.active > self.peak_active:
            self.peak_active = self.active
        try:
            yield {"provider": provider, "model": model, "owner": owner}
        finally:
            self.active = max(0, self.active - 1)
            self._sem.release()


def _make_seats() -> list[S.ModelSeat]:
    return [
        S.ModelSeat(
            seat_id="lead",
            role_kind="lead",
            member_name="coordinator",
            provider="anthropic",
            model="claude-sonnet-4-6",
            label="Claude Sonnet",
            on_this_network=False,
        ),
        S.ModelSeat(
            seat_id="worker:qwen",
            role_kind="worker",
            member_name="qwen",
            provider="ollama",
            model="qwen3:32b",
            label="Qwen3 32B",
            on_this_network=True,
        ),
        S.ModelSeat(
            seat_id="reviewer:rev",
            role_kind="reviewer",
            member_name="rev",
            provider="ollama",
            model="qwen3:14b",
            label="Qwen3 14B",
            on_this_network=True,
        ),
    ]


# --------------------------------------------------------------------------- #
# 1. harness/team.py: mode="standard" backward compat vs mode="swarm"
# --------------------------------------------------------------------------- #


def test_team_mode_backward_compat_and_swarm_validation(tmp_path: Path):
    platform = build_platform(str(tmp_path / "home"))
    platform.agents_registry.register(
        "qwen", "Code worker.", [], provider="ollama", model="qwen3:32b", roles=["code", "test", "read"]
    )
    platform.agents_registry.register(
        "rev", "Code reviewer.", [], provider="ollama", model="qwen3:14b", roles=["review"]
    )

    # Absent or explicit "standard" MUST NOT emit a "mode" key anywhere (byte-identical legacy compat).
    for raw in (
        {"workers": ["qwen"], "reviewer": "rev"},
        {"workers": ["qwen"], "reviewer": "rev", "mode": "standard"},
        {"workers": ["qwen"], "reviewer": "rev", "mode": ""},
        {"workers": ["qwen"], "reviewer": "rev", "mode": None},
    ):
        cleaned = T.clean_record(raw)
        assert cleaned == {"workers": ["qwen"], "reviewer": "rev"}
        assert "mode" not in cleaned
        validated = T.validate(platform, raw)
        assert validated == {"workers": ["qwen"], "reviewer": "rev"}
        assert "mode" not in validated

    std_team = T.SessionTeam.of({"workers": ["qwen"], "reviewer": "rev"})
    assert std_team is not None
    assert std_team.mode == "standard"
    assert std_team.is_swarm is False
    std_resolved = T.resolve(platform, std_team)
    assert std_resolved is not None and std_resolved.mode == "standard" and not std_resolved.is_swarm
    std_turn = T.TeamTurn(team=std_team, lead_label="Lead", worker_labels=("Qwen",), reviewer_label="Rev")
    assert "mode" not in std_turn.record()
    assert list(std_turn.record()) == list(T.RECORD_KEYS)
    assert "mode" not in (T.saved_record(std_turn.record()) or {})
    std_view = T.session_view(platform, {"team": {"workers": ["qwen"], "reviewer": "rev"}})
    assert std_view is not None and set(std_view) == {"lead", "workers", "reviewer"}

    # Explicit "swarm" persists and propagates cleanly across every helper.
    swarm_raw = {"workers": ["qwen"], "reviewer": "rev", "mode": "swarm"}
    assert T.clean_record(swarm_raw) == {"workers": ["qwen"], "reviewer": "rev", "mode": "swarm"}
    assert T.validate(platform, swarm_raw) == {"workers": ["qwen"], "reviewer": "rev", "mode": "swarm"}
    swarm_team = T.SessionTeam.of(swarm_raw)
    assert swarm_team is not None
    assert swarm_team.mode == "swarm"
    assert swarm_team.is_swarm is True
    swarm_resolved = T.resolve(platform, swarm_team)
    assert swarm_resolved is not None and swarm_resolved.is_swarm is True
    swarm_turn = T.TeamTurn(team=swarm_team, lead_label="Lead", worker_labels=("Qwen",), reviewer_label="Rev")
    assert swarm_turn.record()["mode"] == "swarm"
    assert (T.saved_record(swarm_turn.record()) or {}).get("mode") == "swarm"
    swarm_view = T.session_view(platform, {"team": swarm_raw})
    assert swarm_view is not None and swarm_view.get("mode") == "swarm"

    # Invalid modes MUST be rejected with TeamRefused.
    for bad_mode in ("hive", "parallel", 42, True, ["swarm"]):
        with pytest.raises(T.TeamRefused):
            T.validate(platform, {"workers": ["qwen"], "mode": bad_mode})
        with pytest.raises(T.TeamRefused):
            T.validate(platform, {"workers": [], "mode": bad_mode})


# --------------------------------------------------------------------------- #
# 2. harness/branches.py: per-worker sub-worktrees, secret refusal, conflicts
# --------------------------------------------------------------------------- #


def test_worker_worktree_parallel_edits_secret_exclusion_and_cleanup(tmp_path: Path):
    repo = _init_git_repo(tmp_path, "proj")

    # Unsafe slugs and path traversal are strictly refused before git runs.
    for bad_name in ("../escape", "a/b", "bad name", "", ".hidden"):
        with pytest.raises(B.GitRefused):
            B.create_worker_worktree(repo, bad_name, session_id="turn-1")
    with pytest.raises(B.GitRefused):
        B.create_worker_worktree(repo, "doer-1", session_id="../escape")

    wt1 = B.create_worker_worktree(repo, "doer-1", session_id="turn-1")
    wt2 = B.create_worker_worktree(repo, "doer-2", session_id="turn-1")
    wt_secret_only = B.create_worker_worktree(repo, "doer-secret", session_id="turn-1")

    assert wt1.branch == "ij/swarm/turn-1/doer-1"
    assert wt2.branch == "ij/swarm/turn-1/doer-2"
    assert wt1.path.parent.parent.name == f"proj{B.WORKTREES_SUFFIX}"
    assert wt1.path.is_dir() and wt2.path.is_dir()

    # Parallel isolated edits in two worker worktrees + secret files in wt1.
    (wt1.path / "alpha.py").write_text("ALPHA = 10\n", encoding="utf-8", newline="\n")
    (wt1.path / ".env").write_text("DATABASE_URL=postgres://user:pass@example.com/db\n", encoding="utf-8", newline="\n")
    (wt1.path / "server.pem").write_text("-----BEGIN PRIVATE KEY-----\nabc\n", encoding="utf-8", newline="\n")
    (wt1.path / "deploy.key").write_text("secret-key-bytes\n", encoding="utf-8", newline="\n")
    (wt1.path / "secrets.json").write_text('{"api": "value"}\n', encoding="utf-8", newline="\n")

    (wt2.path / "beta.py").write_text("BETA = 20\n", encoding="utf-8", newline="\n")
    (wt_secret_only.path / ".env").write_text("SECRET_TOKEN=topsecret1234567890\n", encoding="utf-8", newline="\n")

    # Session folder is untouched before merge.
    assert not (repo / "alpha.py").exists()
    assert not (repo / "beta.py").exists()

    # Secret-only worker is refused and commits/merges nothing.
    sec_res = B.merge_worker_worktree(repo, wt_secret_only)
    assert sec_res["ok"] is False
    assert sec_res["merged"] is False
    assert any(x["path"] == ".env" for x in sec_res["excluded"])
    assert not (repo / ".env").exists()

    # Worker 1 merges clean alpha.py while excluding ALL secret files!
    m1 = B.merge_worker_worktree(repo, wt1, message="Add alpha module")
    assert m1["ok"] is True and m1["merged"] is True and m1["commit"]
    assert "alpha.py" in m1["files"]
    excluded_paths = {x["path"] for x in m1["excluded"]}
    assert {".env", "server.pem", "deploy.key", "secrets.json"} <= excluded_paths
    assert (repo / "alpha.py").read_text(encoding="utf-8") == "ALPHA = 10\n"
    tracked = set(_git(repo, "ls-tree", "-r", "--name-only", "HEAD").splitlines())
    assert "alpha.py" in tracked
    assert not (tracked & {".env", "server.pem", "deploy.key", "secrets.json"})
    assert not (repo / ".env").exists()
    assert not (repo / "server.pem").exists()

    # Worker 2 merges cleanly right after worker 1 (--no-ff).
    m2 = B.merge_worker_worktree(repo, wt2, message="Add beta module")
    assert m2["ok"] is True and m2["merged"] is True
    assert (repo / "beta.py").read_text(encoding="utf-8") == "BETA = 20\n"

    # Cleanup removes temporary worktrees and ONLY ij/swarm/... branches.
    for wt in (wt1, wt2, wt_secret_only):
        B.cleanup_worker_worktree(repo, wt, delete_branch=True)
        assert not wt.path.exists()
    branches = _git(repo, "branch", "--list")
    assert "ij/swarm/" not in branches
    assert (repo / "alpha.py").exists() and (repo / "beta.py").exists()

    # Cleanup refuses a non-swarm branch and leaves the user's checkout alone.
    fake_user_wt = B.WorkerWorktree(
        worker="main", path=repo, branch="main", base_branch="main", base_commit=wt1.base_commit
    )
    with pytest.raises(B.GitRefused):
        B.cleanup_worker_worktree(repo, fake_user_wt, delete_branch=True)
    assert repo.is_dir()


def test_worker_worktree_conflict_aborts_cleanly_leaving_session_untouched(tmp_path: Path):
    repo = _init_git_repo(tmp_path, "clashrepo")
    wt1 = B.create_worker_worktree(repo, "doer-1", session_id="turn-c")
    wt2 = B.create_worker_worktree(repo, "doer-2", session_id="turn-c")

    # Both workers edit the exact same line of shared.py differently.
    (wt1.path / "shared.py").write_text("VALUE = 100\n", encoding="utf-8", newline="\n")
    (wt2.path / "shared.py").write_text("VALUE = 200\n", encoding="utf-8", newline="\n")

    m1 = B.merge_worker_worktree(repo, wt1)
    assert m1["ok"] is True and m1["merged"] is True
    head_after_m1 = _git(repo, "rev-parse", "HEAD")

    m2 = B.merge_worker_worktree(repo, wt2)
    assert m2["ok"] is False
    assert m2["merged"] is False
    assert "shared.py" in m2["conflicts"]
    assert m2["summary"]

    # Session folder MUST be completely clean (merge aborted, no MERGE_HEAD, HEAD unchanged).
    assert _git(repo, "rev-parse", "HEAD") == head_after_m1
    assert _git(repo, "status", "--porcelain") == ""
    merge_head = run_git(["rev-parse", "--verify", "-q", "MERGE_HEAD"], repo, env=git_env(), encoding="utf-8")
    assert not merge_head.ok
    assert (repo / "shared.py").read_text(encoding="utf-8") == "VALUE = 100\n"

    B.cleanup_worker_worktree(repo, wt1)
    B.cleanup_worker_worktree(repo, wt2)


# --------------------------------------------------------------------------- #
# 3. harness/swarm_board.py: atomic store, masking, mentions, crash recovery
# --------------------------------------------------------------------------- #


def test_swarm_board_schema_masking_mentions_corrupt_tolerance_and_persisted_read(tmp_path: Path):
    home = tmp_path / "home"

    # Unsafe IDs refused.
    for bad in ("../etc", "a/b", "has space", "", ".dot"):
        assert not SB.is_safe_id(bad)
        with pytest.raises(ValueError):
            SB.swarm_dir_for(home, bad, "turn-1")

    now_val = [1_700_000_000.0]
    board = SB.SwarmBoard(home, "thread-1", "turn-1", title="Build Native Swarm", clock=lambda: now_val[0])
    board.set_plan(
        goal={"title": "Ship engine", "line": "Implement Stage 1 engine cleanly."},
        threads=[{"id": "t1", "title": "Core", "goal": "Board + runtime", "tasks": ["doer-1", "rev-1"]}],
        tasks={"doer-1": "Build board", "rev-1": "Review board"},
    )
    board.set_streams([{"pool": "ollama", "max_streams": 4, "active": 2, "queued": 0}])
    board.upsert_member(
        "coordinator",
        role="coordinator",
        swarm_role="lead",
        provider="anthropic",
        model="claude-sonnet-4-6",
        state="working",
        stream_state="active",
    )
    board.upsert_member(
        "doer-1",
        role="worker",
        swarm_role="doer",
        provider="ollama",
        model="qwen3:32b",
        state="working",
        tokens_in=1200,
        tokens_out=450,
        cache_pct=62.5,
        steps=3,
        worktree_branch="ij/swarm/turn-1/doer-1",
        stream_state="queued",
        stream_note="Waiting for slot",
        child_session_id="swarm-turn-1-doer-1",
    )

    # Secret masking BEFORE clipping: construct a synthetic sk-ant- token from
    # pieces (never committing a literal secret shape) near the clip boundary.
    fake_secret = "sk-" + "ant-" + "A1B2C3D4E5F6G7H8I9J0K1L2M3N4O5"
    padded = ("x" * (SB.MAX_MESSAGE_CHARS - 12)) + " " + fake_secret
    m1 = board.post("doer-1", f"@rev-1 ready; email a@b.com https://example.com/@nope {padded}")
    assert fake_secret not in m1["text"]
    assert fake_secret[:14] not in m1["text"]
    assert m1["mentions"] == ["rev-1"]
    assert m1["done"] is False

    # Raw file on disk MUST NOT contain the unmasked secret either.
    disk_jsonl = (board.dir / "board.jsonl").read_text(encoding="utf-8")
    assert fake_secret not in disk_jsonl

    # Prefix & @all & [done] mention matching.
    m2 = board.post("rev-1", "@doer please check, cc @all [done]")
    assert m2["mentions"] == ["doer", "all"]
    assert m2["done"] is True
    assert SB.matches_mention(m2, "doer-1", mentions_only=True) is True
    assert SB.matches_mention(m2, "doer-2", mentions_only=True) is True
    assert SB.matches_mention(m2, "rev-1", mentions_only=True) is False  # never wakes self
    m3 = board.post("coordinator", "@doer-1 only you")
    assert SB.matches_mention(m3, "doer-1", mentions_only=True) is True
    assert SB.matches_mention(m3, "doer-2", mentions_only=True) is False
    assert SB.matches_mention(m3, "doer-2", mentions_only=False) is True

    # Incremental snapshot after=m1["seq"].
    inc = board.read_snapshot(after=m1["seq"])
    assert [m["seq"] for m in inc["messages"]] == [m2["seq"], m3["seq"]]
    assert inc["head"] == m3["seq"]
    assert inc["source"] == "team" and inc["active"] is True and inc["live"] is True
    assert inc["streams"] == [{"pool": "ollama", "max_streams": 4, "active": 2, "queued": 0}]
    doer_row = next(m for m in inc["members"] if m["name"] == "doer-1")
    for required_key in (
        "name", "role", "harness", "model", "state", "killed", "task", "last_read_seq",
        "last_post_seq", "last_post_time",
        "swarm_role", "provider", "tokens_in", "tokens_out", "cache_pct", "steps",
        "worktree_branch", "stream_state", "stream_note", "child_session_id",
    ):
        assert required_key in doer_row, required_key
    assert doer_row["swarm_role"] == "doer"
    assert doer_row["tokens_in"] == 1200 and doer_row["tokens_out"] == 450
    assert doer_row["cache_pct"] == 62.5 and doer_row["steps"] == 3
    assert doer_row["stream_state"] == "queued"

    # Cross-check: hosted/swarm_view.read_swarm_dir reads our board cleanly!
    hosted_snap = HSV.read_swarm_dir(board.dir, source="team", clock=lambda: now_val[0])
    assert hosted_snap["active"] is True and hosted_snap["head"] == 3 and len(hosted_snap["messages"]) == 3

    # Inject corrupt/partial lines into board.jsonl and close the board.
    with open(board.dir / "board.jsonl", "ab") as fh:
        fh.write(b'{"seq": 99, "agent": "broken\nnot json at all\n{"seq": true, "text": "bad"}\n')
    board.close()

    # Persisted read survives corrupt lines AND preserves live=False after close.
    persisted = SB.read_persisted_swarm(home, "thread-1", after=0, clock=lambda: now_val[0])
    assert persisted["active"] is True
    assert persisted["live"] is False
    assert [m["seq"] for m in persisted["messages"]] == [1, 2, 3]
    assert persisted["head"] == 3
    assert persisted["streams"] == [{"pool": "ollama", "max_streams": 4, "active": 2, "queued": 0}]

    # Invalid thread_id returns empty_snapshot safely.
    assert SB.read_persisted_swarm(home, "../bad")["active"] is False


# --------------------------------------------------------------------------- #
# 4. harness/swarm.py: end-to-end peer bounce, schedulers, stall watcher, close
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_swarm_session_end_to_end_peer_bounce_without_waking_lead(tmp_path: Path):
    home = tmp_path / "home"
    repo = _init_git_repo(tmp_path, "apprepo")
    platform = build_platform(str(home))
    perms = PermissionEngine(platform.config.permissions)
    ctx = ToolContext(
        workspace=repo,
        session_id="build:thread-e2e",
        agent_run_id="run-e2e",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
    )

    events: list[tuple[str, dict[str, Any]]] = []
    doer1_histories: list[list[dict[str, Any]]] = []
    rev_seen_steps: list[int] = []
    lead_woke_seqs: list[int] = []

    async def worker_runner(req: S.WorkerStepRequest) -> S.WorkerStepResult:
        if req.worker_name == "doer-1":
            doer1_histories.append(list(req.history))
            if req.step_index == 1:
                (req.workspace / "feature_a.py").write_text("A = 1\n", encoding="utf-8", newline="\n")
                return S.WorkerStepResult(
                    ok=True,
                    post_text="@rev-1 implemented feature_a (v1), please review.",
                    tokens_in=500,
                    tokens_out=120,
                    cache_pct=40.0,
                    steps=2,
                    history_delta=[{"role": "assistant", "content": "wrote feature_a v1"}],
                )
            # Second wakeup directly from rev-1 (MUST have persistent history from step 1!)
            (req.workspace / "feature_a.py").write_text("A = 2  # fixed edge case\n", encoding="utf-8", newline="\n")
            return S.WorkerStepResult(
                ok=True,
                post_text="@rev-1 fixed edge case in feature_a (v2), ready for re-review.",
                tokens_in=300,
                tokens_out=90,
                cache_pct=75.0,
                steps=2,
                history_delta=[{"role": "assistant", "content": "fixed feature_a v2"}],
            )
        if req.worker_name == "doer-2":
            (req.workspace / "feature_b.py").write_text("B = 42\n", encoding="utf-8", newline="\n")
            return S.WorkerStepResult(
                ok=True,
                post_text="@coordinator [done] implemented feature_b cleanly.",
                done=True,
                tokens_in=400,
                tokens_out=100,
                steps=1,
            )
        if req.worker_name == "rev-1":
            rev_seen_steps.append(req.step_index)
            joined = "\n".join(m["text"] for m in req.inbox)
            if "feature_a (v1)" in joined:
                # Direct bounce back to @doer-1 WITHOUT mentioning @coordinator!
                return S.WorkerStepResult(
                    ok=True,
                    post_text="@doer-1 please fix edge case so A = 2.",
                    tokens_in=250,
                    tokens_out=60,
                    steps=1,
                )
            if "feature_a (v2)" in joined:
                return S.WorkerStepResult(
                    ok=True,
                    post_text="@coordinator [done] Approved doer-1 feature_a v2.",
                    done=True,
                    tokens_in=260,
                    tokens_out=55,
                    steps=1,
                )
            # Initial brief before doer-1 posts: park quietly at 0 tokens waiting for @rev-1.
            return S.WorkerStepResult(ok=True, post_text="", tokens_in=50, tokens_out=10, steps=1)
        return S.WorkerStepResult(ok=True, post_text="@coordinator [done] ok", done=True)

    team = T.SessionTeam(workers=("qwen",), reviewer="rev", mode="swarm")
    sched = _MockStreamScheduler(max_streams=4)
    session = S.SwarmSession(
        home=home,
        thread_id="thread-e2e",
        turn_id="turn-e2e",
        workspace=repo,
        team=team,
        seats=_make_seats(),
        run_worker_step=worker_runner,
        stream_scheduler=sched,
        on_event=lambda kind, payload: events.append((kind, payload)),
        stall_timeout_s=None,
    )

    lead_allowed = frozenset(ST.SWARM_LEAD_TOOLS)
    tok_s = S.set_swarm(session)
    tok_a = S.set_actor("coordinator")
    try:
        # 1. Lead publishes plan through the real ToolRegistry gate.
        r_plan = await platform.registry.invoke(
            ST.SWARM_PLAN,
            {
                "title": "Parallel Features",
                "goal_title": "Ship A and B",
                "goal_line": "Both features merged cleanly.",
                "threads": [{"id": "t1", "title": "Features", "goal": "A & B", "tasks": ["doer-1", "doer-2", "rev-1"]}],
            },
            ctx,
            perms,
            allowed_names=lead_allowed,
        )
        assert r_plan.ok, r_plan.error

        # 2. Lead spawns reviewer first (inherit) and sharded doers (worktree).
        r_rev = await platform.registry.invoke(
            ST.SWARM_SPAWN,
            {"name": "rev-1", "role": "reviewer", "brief": "Review doer-1 changes.", "workspace": "inherit"},
            ctx,
            perms,
            allowed_names=lead_allowed,
        )
        assert r_rev.ok, r_rev.error
        r_doers = await platform.registry.invoke(
            ST.SWARM_SPAWN,
            {
                "name": "doer",
                "role": "doer",
                "brief": "Build your slice in isolation.",
                "workspace": "worktree",
                "tasks": ["Implement feature A", "Implement feature B"],
            },
            ctx,
            perms,
            allowed_names=lead_allowed,
        )
        assert r_doers.ok, r_doers.error
        assert [w["name"] for w in r_doers.data["workers"]] == ["doer-1", "doer-2"]

        # 3. Lead parks on swarm_wait(mentions_only=True) until both @coordinator [done] posts arrive.
        since = r_doers.data["head"]
        seen_coord_posts: list[str] = []
        while len(seen_coord_posts) < 2:
            r_wait = await platform.registry.invoke(
                ST.SWARM_WAIT,
                {"since": since, "mentions_only": True, "timeout_s": 5.0},
                ctx,
                perms,
                allowed_names=lead_allowed,
            )
            assert r_wait.ok and r_wait.data["messages"], r_wait
            msgs = r_wait.data["messages"]
            # Every time Lead wakes, at least one newly arrived message MUST mention @coordinator!
            assert any("coordinator" in m["mentions"] for m in msgs), msgs
            lead_woke_seqs.append(msgs[-1]["seq"])
            for m in msgs:
                if "coordinator" in m["mentions"] and m["done"]:
                    seen_coord_posts.append(m["agent"])
            since = msgs[-1]["seq"]

        assert set(seen_coord_posts) == {"doer-2", "rev-1"}

        # Verify direct doer-1 <-> rev-1 peer bounce happened WITH persistent history on doer-1!
        assert len(doer1_histories) == 2
        assert doer1_histories[0] == []
        assert doer1_histories[1] == [{"role": "assistant", "content": "wrote feature_a v1"}]

        # Wait until workers settle to waiting/done before merge (barrier via board snapshot).
        # Both doer-1 (posted to rev-1, then rev-1 finished) and doer-2 are already parked; merge both!
        r_m1 = await platform.registry.invoke(
            ST.SWARM_MERGE, {"worker": "doer-1"}, ctx, perms, allowed_names=lead_allowed
        )
        assert r_m1.ok, r_m1.error
        r_m2 = await platform.registry.invoke(
            ST.SWARM_MERGE, {"worker": "doer-2"}, ctx, perms, allowed_names=lead_allowed
        )
        assert r_m2.ok, r_m2.error

        assert (repo / "feature_a.py").read_text(encoding="utf-8") == "A = 2  # fixed edge case\n"
        assert (repo / "feature_b.py").read_text(encoding="utf-8") == "B = 42\n"

        # Retire doer-1 and confirm worktree + branch removed and member killed.
        doer1_wt_path = Path(r_doers.data["workers"][0]["workspace"])
        r_ret = await platform.registry.invoke(
            ST.SWARM_RETIRE, {"worker": "doer-1"}, ctx, perms, allowed_names=lead_allowed
        )
        assert r_ret.ok, r_ret.error
        assert not doer1_wt_path.exists()

        snap = session.board.read_snapshot()
        by_name = {m["name"]: m for m in snap["members"]}
        assert by_name["doer-1"]["killed"] is True and by_name["doer-1"]["state"] == "killed"
        assert by_name["doer-1"]["tokens_in"] == 800 and by_name["doer-1"]["tokens_out"] == 210
        assert by_name["doer-1"]["steps"] == 4
    finally:
        await session.close()
        S.reset_actor(tok_a)
        S.reset_swarm(tok_s)

    # All remaining temporary worktrees cleaned up on close, live=False persisted.
    assert "ij/swarm/" not in _git(repo, "branch", "--list")
    persisted = SB.read_persisted_swarm(home, "thread-e2e", turn_id="turn-e2e")
    assert persisted["active"] is True and persisted["live"] is False
    event_kinds = {k for k, _p in events}
    assert {"swarm_plan", "swarm_member", "swarm_message", "swarm_merge", "swarm_closed"} <= event_kinds


@pytest.mark.asyncio
async def test_stream_scheduler_1_4_and_32_slots_and_queued_state(tmp_path: Path):
    home = tmp_path / "home"
    ws = tmp_path / "ws"
    ws.mkdir()
    team = T.SessionTeam(workers=("qwen",), reviewer="", mode="swarm")
    seats = _make_seats()

    # Case A: max_streams=1 -> proves strict serialization + "queued" stream_state transition!
    sched1 = _MockStreamScheduler(max_streams=1)
    first_entered = asyncio.Event()
    second_queued = asyncio.Event()
    release_first = asyncio.Event()
    observed_stream_states: dict[str, list[str]] = {}

    def on_ev_1(kind: str, payload: dict[str, Any]) -> None:
        if kind == "swarm_member":
            name = str(payload.get("name") or "")
            st = str(payload.get("stream_state") or "")
            observed_stream_states.setdefault(name, []).append(st)
            if st == "queued":
                second_queued.set()

    async def runner_1(req: S.WorkerStepRequest) -> S.WorkerStepResult:
        if not first_entered.is_set():
            first_entered.set()
            await asyncio.wait_for(release_first.wait(), timeout=5.0)
        return S.WorkerStepResult(ok=True, post_text=f"@coordinator [done] {req.worker_name}", done=True)

    s1 = S.SwarmSession(
        home=home, thread_id="th-sched", turn_id="turn-s1", workspace=ws, team=team, seats=seats,
        run_worker_step=runner_1, stream_scheduler=sched1, on_event=on_ev_1, stall_timeout_s=None,
    )
    try:
        await s1.spawn_worker(name="w", role="doer", brief="work", tasks=["a", "b"])
        await asyncio.wait_for(first_entered.wait(), timeout=5.0)
        await asyncio.wait_for(second_queued.wait(), timeout=5.0)
        assert sched1.peak_active == 1
        assert len(sched1.queued_owners) == 1
        release_first.set()
        done_seen: set[str] = set()
        since = 0
        while len(done_seen) < 2:
            msgs = await s1.board.wait_for_mention("coordinator", since, timeout_s=5.0)
            assert msgs
            for m in msgs:
                if m["done"]:
                    done_seen.add(m["agent"])
            since = msgs[-1]["seq"]
        assert sched1.peak_active == 1
        assert any("queued" in states and "active" in states for states in observed_stream_states.values())
    finally:
        await s1.close()

    # Case B & C: max_streams=4 (4 parallel workers) and max_streams=32 (8 parallel workers)
    # Using an explicit barrier that ONLY opens once all N workers are concurrently inside!
    for max_s, count in ((4, 4), (32, 8)):
        sched = _MockStreamScheduler(max_streams=max_s)
        entered = 0
        all_in = asyncio.Event()

        async def barrier_runner(req: S.WorkerStepRequest) -> S.WorkerStepResult:
            nonlocal entered
            entered += 1
            if entered >= count:
                all_in.set()
            await asyncio.wait_for(all_in.wait(), timeout=5.0)
            return S.WorkerStepResult(ok=True, post_text=f"@coordinator [done] {req.worker_name}", done=True)

        sess = S.SwarmSession(
            home=home, thread_id="th-sched", turn_id=f"turn-s{max_s}", workspace=ws, team=team, seats=seats,
            run_worker_step=barrier_runner, stream_scheduler=sched, stall_timeout_s=None,
        )
        try:
            await sess.spawn_worker(name="w", role="doer", brief="parallel", tasks=[f"t{i}" for i in range(count)])
            await asyncio.wait_for(all_in.wait(), timeout=5.0)
            assert sched.peak_active == count
            assert sched.queued_owners == []
        finally:
            await sess.close()


@pytest.mark.asyncio
async def test_swarm_session_enforces_user_chosen_seats_and_local_only(tmp_path: Path):
    home = tmp_path / "home"
    ws = tmp_path / "ws"
    ws.mkdir()
    team = T.SessionTeam(workers=("qwen",), reviewer="rev", mode="swarm")

    async def noop_runner(req: S.WorkerStepRequest) -> S.WorkerStepResult:
        return S.WorkerStepResult(ok=True, post_text="@coordinator [done]", done=True)

    sess = S.SwarmSession(
        home=home, thread_id="th-seats", turn_id="turn-seats", workspace=ws, team=team,
        seats=_make_seats(), run_worker_step=noop_runner, local_only=True, stall_timeout_s=None,
    )
    try:
        # Unknown / unchosen provider seat MUST be refused.
        with pytest.raises(S.SwarmRefused, match="not on this session's team"):
            await sess.spawn_worker(name="doer-1", role="doer", brief="x", model_seat="openai:gpt-5")

        # Cloud lead seat MUST be refused under local_only=True.
        with pytest.raises(S.SwarmRefused, match="Local only"):
            await sess.spawn_worker(name="doer-1", role="doer", brief="x", model_seat="lead")

        # On-network worker seat succeeds under local_only=True.
        spawned = await sess.spawn_worker(name="doer-1", role="doer", brief="x", model_seat="worker:qwen")
        assert spawned[0]["provider"] == "ollama"
    finally:
        await sess.close()


@pytest.mark.asyncio
async def test_deterministic_zero_llm_stall_watcher_and_clean_close(tmp_path: Path):
    home = tmp_path / "home"
    repo = _init_git_repo(tmp_path, "stallrepo")
    team = T.SessionTeam(workers=("qwen",), reviewer="", mode="swarm")

    worker_calls = 0

    async def quiet_runner(req: S.WorkerStepRequest) -> S.WorkerStepResult:
        nonlocal worker_calls
        worker_calls += 1
        # Posts mentioning @coordinator and parks (coordinator never answers!).
        return S.WorkerStepResult(ok=True, post_text="@coordinator waiting on your decision.", done=False)

    sess = S.SwarmSession(
        home=home, thread_id="th-stall", turn_id="turn-stall", workspace=repo, team=team,
        seats=_make_seats(), run_worker_step=quiet_runner, stall_timeout_s=0.05,
    )
    try:
        await sess.spawn_worker(name="doer-1", role="doer", brief="Start and ask lead.")
        # Wait on the board for the worker's post first, then wait for the [stall] wakeup!
        since = 0
        stall_msg: dict[str, Any] | None = None
        for _ in range(5):
            msgs = await sess.board.wait_for_mention("coordinator", since, timeout_s=3.0)
            assert msgs
            for m in msgs:
                if "[stall]" in m["text"]:
                    stall_msg = m
                    break
            since = msgs[-1]["seq"]
            if stall_msg is not None:
                break
        assert stall_msg is not None
        assert stall_msg["agent"] == "monitor"
        assert "coordinator" in stall_msg["mentions"]
        # Zero additional worker LLM calls were made by the stall watcher!
        assert worker_calls == 1
        # Calling _check_and_nudge_stall again for the same unanswered mention is a no-op (no spam).
        assert sess._check_and_nudge_stall() is None
    finally:
        await sess.close()

    # Now test mid-work cancellation + unmerged worktree teardown on close().
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def hanging_runner(req: S.WorkerStepRequest) -> S.WorkerStepResult:
        started.set()
        try:
            await asyncio.Future()  # blocks until cancelled
        except asyncio.CancelledError:
            cancelled.set()
            raise

    sess2 = S.SwarmSession(
        home=home, thread_id="th-cancel", turn_id="turn-cancel", workspace=repo, team=team,
        seats=_make_seats(), run_worker_step=hanging_runner, stall_timeout_s=60.0,
    )
    spawned = await sess2.spawn_worker(name="doer-1", role="doer", brief="long task", workspace="worktree")
    wt_path = Path(spawned[0]["workspace"])
    assert wt_path.is_dir()
    await asyncio.wait_for(started.wait(), timeout=5.0)
    final_snap = await sess2.close()
    assert cancelled.is_set()
    assert final_snap["live"] is False
    assert not wt_path.exists()
    assert "ij/swarm/" not in _git(repo, "branch", "--list")


# --------------------------------------------------------------------------- #
# 5. harness/swarm_tools.py: refusals outside swarm & lead vs worker gating
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_swarm_tools_refuse_outside_swarm_and_enforce_lead_vs_worker(tmp_path: Path):
    platform = build_platform(str(tmp_path / "home"))
    perms = PermissionEngine(platform.config.permissions)
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = ToolContext(
        workspace=ws,
        session_id="build:t-gate",
        agent_run_id="run-gate",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
    )

    # All 7 tools registered in platform.registry, NONE in CODING_TOOLS or LOCAL_CODING_TOOLS.
    for name in ST.SWARM_LEAD_TOOLS:
        assert platform.registry.get(name) is not None, name
        assert name not in M.CODING_TOOLS
        assert name not in M.LOCAL_CODING_TOOLS
        assert name not in M.PLAN_MODE_TOOLS
        assert name not in M.LOCAL_PLAN_MODE_TOOLS
    assert M.SWARM_LEAD_TOOLS == ST.SWARM_LEAD_TOOLS
    assert M.SWARM_WORKER_TOOLS == ST.SWARM_WORKER_TOOLS

    # Outside an active Swarm (ACTIVE_SWARM is None): every Swarm tool refuses cleanly.
    assert S.current_swarm() is None
    sample_args = {
        ST.SWARM_PLAN: {"goal_title": "g"},
        ST.SWARM_SPAWN: {"name": "w1", "role": "doer", "brief": "b"},
        ST.SWARM_POST: {"text": "hi"},
        ST.SWARM_READ: {},
        ST.SWARM_WAIT: {"since": 0, "timeout_s": 0.01},
        ST.SWARM_MERGE: {"worker": "w1"},
        ST.SWARM_RETIRE: {"worker": "w1"},
    }
    for name, args in sample_args.items():
        res = await platform.registry.invoke(name, args, ctx, perms, allowed_names=frozenset(ST.SWARM_LEAD_TOOLS))
        assert res.ok is False and ST.NO_ACTIVE_SWARM in (res.error or ""), (name, res)

    # Inside an active Swarm as a WORKER ("doer-1"):
    # - Lead-only tools refuse BOTH at the tool's own actor guard AND at the registry allowed_names gate!
    # - Worker tools (swarm_post, swarm_read, swarm_wait) succeed!
    team = T.SessionTeam(workers=("qwen",), reviewer="", mode="swarm")
    sess = S.SwarmSession(
        home=tmp_path / "home", thread_id="t-gate", turn_id="turn-gate", workspace=ws,
        team=team, seats=_make_seats(),
        run_worker_step=lambda req: asyncio.sleep(0, result=S.WorkerStepResult(ok=True)),  # unused
        stall_timeout_s=None,
    )
    tok_s = S.set_swarm(sess)
    tok_a = S.set_actor("doer-1")
    try:
        for lead_tool in (ST.SWARM_PLAN, ST.SWARM_SPAWN, ST.SWARM_MERGE, ST.SWARM_RETIRE):
            # Even if allowed_names were wide, actor guard refuses a worker calling a Lead-only tool.
            res = await platform.registry.invoke(
                lead_tool, sample_args[lead_tool], ctx, perms, allowed_names=frozenset(ST.SWARM_LEAD_TOOLS)
            )
            assert res.ok is False and "Only the team lead" in (res.error or ""), (lead_tool, res)
            # And under worker allowed_names, the registry gate itself refuses "not armed".
            res_gated = await platform.registry.invoke(
                lead_tool, sample_args[lead_tool], ctx, perms, allowed_names=frozenset(ST.SWARM_WORKER_TOOLS)
            )
            assert res_gated.ok is False and "not one of this agent's tools" in (res_gated.error or "")

        r_post = await platform.registry.invoke(
            ST.SWARM_POST, {"text": "hello from worker"}, ctx, perms, allowed_names=frozenset(ST.SWARM_WORKER_TOOLS)
        )
        assert r_post.ok and r_post.data["agent"] == "doer-1"
        r_read = await platform.registry.invoke(
            ST.SWARM_READ, {"since": 0}, ctx, perms, allowed_names=frozenset(ST.SWARM_WORKER_TOOLS)
        )
        assert r_read.ok and len(r_read.data["messages"]) == 1
        r_wait = await platform.registry.invoke(
            ST.SWARM_WAIT, {"since": 1, "timeout_s": 0.01}, ctx, perms, allowed_names=frozenset(ST.SWARM_WORKER_TOOLS)
        )
        assert r_wait.ok and r_wait.data["timed_out"] is True
    finally:
        await sess.close()
        S.reset_actor(tok_a)
        S.reset_swarm(tok_s)


@pytest.mark.asyncio
async def test_track1_endpoint_key_scheduler_contract_and_invalid_workspace_refusal(tmp_path: Path):
    """Proves SwarmSession plugs directly into Track 1's ``StreamScheduler.acquire(endpoint_key, ...)``
    contract (passing priority, worker_name, provider, model, label, on_queued, on_acquired) and
    delivers the acquired lease onto ``WorkerStepRequest.stream_lease``."""
    home = tmp_path / "home"
    ws = tmp_path / "ws"
    ws.mkdir()

    seen_acquires: list[dict[str, Any]] = []
    seen_leases: list[Any] = []

    class _Track1LikeScheduler:
        def snapshot(self) -> list[dict[str, Any]]:
            return [
                {
                    "endpoint_key": "http://127.0.0.1:11434",
                    "provider": "ollama",
                    "label": "Qwen3 32B",
                    "model": "qwen3:32b",
                    "active": 1,
                    "max_streams": 4,
                    "queued": 0,
                }
            ]

        @contextlib.asynccontextmanager
        async def acquire(
            self,
            endpoint_key: str,
            *,
            max_streams: int = 1,
            priority: int = 2,
            worker_name: str = "",
            label: str = "",
            model: str = "",
            provider: str = "",
            on_queued: Any = None,
            on_acquired: Any = None,
        ):
            seen_acquires.append(
                {
                    "endpoint_key": endpoint_key,
                    "max_streams": max_streams,
                    "priority": priority,
                    "worker_name": worker_name,
                    "label": label,
                    "model": model,
                    "provider": provider,
                }
            )
            lease = {"endpoint_key": endpoint_key, "slot_id": 0, "active": 1, "max_streams": max_streams}
            if callable(on_acquired):
                on_acquired(lease)
            yield lease

    seats = [
        S.ModelSeat(
            seat_id="lead", role_kind="lead", member_name="coordinator",
            provider="anthropic", model="claude-sonnet-4-6", label="Claude Sonnet", on_this_network=False,
        ),
        S.ModelSeat(
            seat_id="worker:qwen", role_kind="worker", member_name="qwen",
            provider="ollama", model="qwen3:32b", label="Qwen3 32B", on_this_network=True,
            endpoint_key="http://127.0.0.1:11434", max_streams=4,
        ),
        S.ModelSeat(
            seat_id="reviewer:rev", role_kind="reviewer", member_name="rev",
            provider="ollama", model="qwen3:14b", label="Qwen3 14B", on_this_network=True,
            endpoint_key="http://127.0.0.1:11434", max_streams=4,
        ),
    ]

    async def runner(req: S.WorkerStepRequest) -> S.WorkerStepResult:
        seen_leases.append((req.worker_name, req.stream_lease))
        return S.WorkerStepResult(ok=True, post_text=f"@coordinator [done] {req.worker_name}", done=True)

    team = T.SessionTeam(workers=("qwen",), reviewer="rev", mode="swarm")
    sess = S.SwarmSession(
        home=home, thread_id="t-t1", turn_id="turn-t1", workspace=ws, team=team,
        seats=seats, run_worker_step=runner, stream_scheduler=_Track1LikeScheduler(), stall_timeout_s=None,
    )
    tok_s = S.set_swarm(sess)
    tok_a = S.set_actor("coordinator")
    try:
        # Invalid workspace is refused honestly through SwarmSpawnTool.
        tool = ST.SwarmSpawnTool()
        platform = build_platform(str(tmp_path / "home2"))
        ctx = ToolContext(
            workspace=ws, session_id="build:t-t1", agent_run_id="r-t1",
            config=platform.config, event_bus=platform.event_bus, engine=platform.engine,
        )
        bad = await tool.execute({"name": "d1", "role": "doer", "brief": "x", "workspace": "bogus"}, ctx)
        assert bad.ok is False and "inherit" in (bad.error or "")

        await sess.spawn_worker(name="rev-1", role="reviewer", brief="review")
        await sess.spawn_worker(name="doer-1", role="doer", brief="code")
        done_by: set[str] = set()
        since = 0
        while len(done_by) < 2:
            msgs = await sess.board.wait_for_mention("coordinator", since, timeout_s=5.0)
            assert msgs
            for m in msgs:
                if m["done"]:
                    done_by.add(m["agent"])
            since = msgs[-1]["seq"]

        by_worker = {a["worker_name"]: a for a in seen_acquires}
        assert by_worker["rev-1"]["endpoint_key"] == "http://127.0.0.1:11434"
        assert by_worker["rev-1"]["priority"] == 1  # reviewer priority
        assert by_worker["doer-1"]["priority"] == 3  # new doer priority
        assert by_worker["doer-1"]["max_streams"] == 4
        assert dict(seen_leases)["doer-1"]["slot_id"] == 0
        snap = sess.board.read_snapshot()
        assert snap["streams"] and snap["streams"][0]["endpoint_key"] == "http://127.0.0.1:11434"
    finally:
        await sess.close()
        S.reset_actor(tok_a)
        S.reset_swarm(tok_s)

