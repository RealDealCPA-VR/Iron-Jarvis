"""Build's Code view (v1.409.0): the user's REAL Claude Code / Codex, driven
from the dashboard (``iron_jarvis/hosted``; the contract is
``docs/BUILD-APP-VIEW-PLAN.md``). Thin routes: every rule lives in
:mod:`iron_jarvis.hosted.service`. A refusal is one plain sentence
(``detail``) with its status.

The route names keep ``/build/app/…`` (internal); the dashboard calls the view
"Code" and links a session as ``/terminals?view=code&code=<id>``.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool

from ...core.failures import plain_failure
from ...hosted import service as S


class AppSessionCreate(BaseModel):
    harness: str
    #: v1.412.0: "" (or absent) = no folder chosen: the session's first
    #: message makes it a folder of its own under the chat files folder.
    folder: str = ""
    account: str | None = None
    model: str | None = None
    effort: str | None = None
    mode: str | None = None
    #: Full access needs this (two presses on the page).
    confirm: bool = False
    title: str | None = None
    #: Open a conversation the harness already SAVED for this folder
    #: (``GET /build/app/sessions?folder=…&disk=1``).
    harness_session_id: str | None = None
    #: v1.530.0: the owner said the saved conversation is closed in its own
    #: app (a second press); without it one written to in the last ten
    #: minutes is refused (``hosted.service.LIVE_ELSEWHERE_S``). Strict: only
    #: a real true says so.
    elsewhere_closed: StrictBool = False
    #: 22-b (R3.4): start on its OWN branch, in its own copy of the folder
    #: beside the repository (the start box's "Work on a new branch in this
    #: folder?"). Strict: only a real true does; absent = in the folder.
    branch: StrictBool = False


class AppSessionPatch(BaseModel):
    title: str | None = None
    mode: str | None = None
    confirm: bool = False
    model: str | None = None
    effort: str | None = None
    #: v1.414.0: the session's Capabilities, merged (a box not named keeps
    #: its value). Browser and Memory give the coding tool Iron Jarvis's own
    #: tools; all five are off until ticked.
    capabilities: dict[str, Any] | None = None
    #: v1.431.0: a Pi session loads its folder's own Pi extensions, skills and
    #: settings (``pi --approve``, this session only) — set by the user's press.
    load_folder_resources: bool | None = None


class AppTurn(BaseModel):
    text: str = ""
    turn_id: str = ""
    files: list[str] | None = None
    #: v1.544.0: comments on changed code that ride this message
    #: (``harness/code_comments``): ``[{path, side, start, end, quote, words}]``.
    comments: list[dict[str, Any]] | None = None


class AppSteer(BaseModel):
    """v1.412.0: a note for the RUNNING reply (typed while it works)."""

    text: str = ""
    files: list[str] | None = None


class AppQueue(BaseModel):
    """v1.418.0 (C4.8): a message typed while the reply runs — it WAITS and
    goes as the next message when the reply ends cleanly."""

    text: str = ""
    files: list[str] | None = None
    comments: list[dict[str, Any]] | None = None  # v1.544.0: they wait with it


class AppAnswer(BaseModel):
    request_id: str
    decision: str
    message: str | None = None
    answers: Any = None


class AppOpenTerminal(BaseModel):
    """Optional viewport dimensions so the opened terminal starts at the
    frontend's exact cols/rows (avoiding double reflow)."""

    cols: int | None = Field(default=None, ge=2, le=500)
    rows: int | None = Field(default=None, ge=2, le=200)


class AppContinue(BaseModel):
    account: str | None = None
    #: v1.427.3: try ``account`` although Iron-Proxy has it parked for a limit.
    force: bool = False


class AppSwitchTool(BaseModel):
    """v1.545.0: switch the session's coding tool. Without ``confirm`` the
    answer is the plan only (nothing changes): the screen shows it before the
    second press."""

    tool: str = Field(default="", max_length=40)
    model: str | None = Field(default=None, max_length=200)
    effort: str | None = Field(default=None, max_length=40)
    #: What the user would start a NEW session of that tool with in this
    #: folder (its default there, else their last pick). Used only when
    #: nothing was picked and the tool does not open its own conversation.
    prefer_model: str | None = Field(default=None, max_length=200)
    prefer_effort: str | None = Field(default=None, max_length=40)
    confirm: bool = False
    #: The ``token`` of the plan the user was shown: the second press does
    #: exactly that, or is refused (``code: changed``).
    expect: str | None = Field(default=None, max_length=64)


def _http(r: S.Refused) -> HTTPException:
    return HTTPException(status_code=r.status, detail=r.sentence)


def _refused(r: S.Refused) -> JSONResponse:
    """v1.412.0 review: a refusal that is about one choice of the start
    composer says WHICH (``field``) beside the plain sentence (``detail``), so
    the page puts it on that chip — a refused effort used to land on the
    folder chip."""
    content: dict[str, Any] = {"detail": r.sentence}
    if getattr(r, "field", ""):
        content["field"] = r.field
    if getattr(r, "code", ""):
        content["code"] = r.code
    if getattr(r, "choices", None):
        content["choices"] = list(r.choices)
    return JSONResponse(status_code=r.status, content=content)


def register(app: FastAPI, d: Any) -> None:
    from .chat import _follow_response

    def svc() -> S.HostedService:
        return S.service_for(d.platform)

    @app.get("/build/app/harnesses")
    def app_harnesses(recheck: str = "") -> dict[str, Any]:
        """What the Code view can start: installed, signed in (CACHED verdicts
        only — never a probe), modes, models, efforts, accounts (the cached
        Iron-Proxy snapshot). Sync: a few cached reads, on the threadpool."""
        # v1.443.0: ``?recheck=antigravity`` (Connections' "Check again")
        # starts a fresh background read of Antigravity's models and sign-in.
        return {"harnesses": svc().harnesses(recheck=recheck if recheck == "antigravity" else "")}

    @app.post("/build/app/sessions", status_code=201)
    async def app_create(body: AppSessionCreate) -> Any:
        try:
            return await svc().create(body.model_dump())
        except S.Refused as r:
            return _refused(r)

    @app.get("/build/app/sessions")
    async def app_list(archived: str = "", folder: str = "", disk: str = "", account: str = "") -> dict[str, Any]:
        """``disk=1`` + ``folder``: the tools' own saved conversations for that
        folder, read from ``account``'s home ("" = this PC's login)."""
        try:
            return await svc().list_sessions(
                archived=archived in ("1", "true", "yes"), folder=folder,
                disk=disk in ("1", "true", "yes"), account=account,
            )
        except S.Refused as r:
            raise _http(r) from None

    @app.get("/build/app/sessions/{sid}")
    async def app_get(sid: str, limit: int = S.DEFAULT_EVENTS) -> dict[str, Any]:
        try:
            return await svc().view(sid, limit=limit)
        except S.Refused as r:
            raise _http(r) from None

    @app.get("/build/app/sessions/{sid}/events")
    async def app_events_page(sid: str, before: str = "", limit: int = 500) -> dict[str, Any]:
        """v1.418.0 (C4.6): "Load earlier" — the events older than ``before``
        (the ``older`` cursor a view or a page answered with), oldest first,
        with the cursor of the page before this one (``older``)."""
        if not before.strip():
            raise HTTPException(status_code=400, detail="Say which place to load from (before=…).")
        try:
            return await svc().events_page(sid, before, limit)
        except S.Refused as r:
            raise _http(r) from None

    @app.get("/build/app/sessions/{sid}/events/{item}")
    async def app_event_item(sid: str, item: str) -> dict[str, Any]:
        """v1.418.0: the whole text the record keeps for one step (its
        output, its answer) — a row's "Show all"."""
        try:
            return await svc().item_text(sid, item)
        except S.Refused as r:
            raise _http(r) from None

    @app.post("/build/app/sessions/{sid}/queue")
    async def app_queue(sid: str, body: AppQueue) -> Any:
        """v1.418.0 (C4.8): queue a message behind the running reply;
        ``{ok, id, queued, queue_held}``. 409 ``code: not_working`` = no reply
        runs (send it as a message instead)."""
        try:
            return await svc().queue_add(sid, body.text, body.files, body.comments)
        except S.Refused as r:
            return _refused(r)

    @app.post("/build/app/sessions/{sid}/queue/{qid}/remove")
    async def app_queue_remove(sid: str, qid: str) -> dict[str, Any]:
        """One waiting message taken off the queue (its ×)."""
        try:
            return await svc().queue_remove(sid, qid)
        except S.Refused as r:
            raise _http(r) from None

    @app.post("/build/app/sessions/{sid}/queue/take")
    async def app_queue_take(sid: str) -> dict[str, Any]:
        """Every waiting message, taken out (the page puts the words back in
        the box): after a Stop, a failure or an account's limit card."""
        try:
            return await svc().queue_take(sid)
        except S.Refused as r:
            raise _http(r) from None

    @app.patch("/build/app/sessions/{sid}")
    async def app_patch(sid: str, body: AppSessionPatch) -> dict[str, Any]:
        try:
            return await svc().patch(sid, body.model_dump(exclude_unset=True))
        except S.Refused as r:
            raise _http(r) from None

    @app.post("/build/app/sessions/{sid}/archive")
    async def app_archive(sid: str) -> dict[str, Any]:
        try:
            return await svc().archive(sid, True)
        except S.Refused as r:
            raise _http(r) from None

    @app.post("/build/app/sessions/{sid}/unarchive")
    async def app_unarchive(sid: str) -> dict[str, Any]:
        try:
            return await svc().archive(sid, False)
        except S.Refused as r:
            raise _http(r) from None

    @app.get("/build/app/sessions/{sid}/summary")
    async def app_archive_summary(sid: str) -> dict[str, Any]:
        """v1.453.0: the Markdown summary written when the session was
        archived (``hosted/archive_summary``) — ``{text, path, at}``; 404 when
        none is kept."""
        try:
            return await svc().archive_summary(sid)
        except S.Refused as r:
            raise _http(r) from None

    @app.post("/build/app/sessions/{sid}/summary/open")
    async def app_archive_summary_open(sid: str) -> dict[str, Any]:
        """v1.453.0: open the summary file in the PC's own app for .md files.
        The path is Iron Jarvis's own (the session's folder in its home),
        never one the caller sends."""
        try:
            got = await svc().archive_summary(sid)
        except S.Refused as r:
            raise _http(r) from None
        from .documents import _open_native

        try:
            await asyncio.to_thread(_open_native, got["path"])
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=422, detail=plain_failure("The summary file could not be opened.", exc)) from None
        return {"ok": True, "path": got["path"]}

    @app.delete("/build/app/sessions/{sid}")
    async def app_delete(sid: str) -> dict[str, Any]:
        try:
            return await svc().delete(sid)
        except S.Refused as r:
            raise _http(r) from None

    @app.post("/build/app/sessions/{sid}/turn")
    async def app_turn(sid: str, body: AppTurn):
        """The turn as SSE events (the contract). The turn is the DAEMON's:
        closing this response never stops it; ``GET …/turns/{id}/stream``
        rejoins it."""
        try:
            turn = await svc().start_turn(sid, body.text, body.turn_id, body.files, comments=body.comments)
        except S.Refused as r:
            raise _http(r) from None
        return _follow_response(turn.follow())

    @app.post("/build/app/sessions/{sid}/steer")
    async def app_steer(sid: str, body: AppSteer) -> Any:
        """v1.412.0: a note for the reply that is RUNNING, through the tool's
        own way of taking one; ``{ok, id, state, how}``. 409 ``code:
        not_working`` = no reply runs (send it as a message instead)."""
        try:
            return await svc().steer(sid, body.text, body.files)
        except S.Refused as r:
            return _refused(r)

    @app.get("/build/app/sessions/{sid}/turns/{turn_id}/stream")
    async def app_rejoin(sid: str, turn_id: str, request: Request, after: str = ""):
        cursor = (after or "").strip() or (request.headers.get("last-event-id") or "").strip() or None
        service = svc()
        turn = service.turn(turn_id)
        if turn is not None and turn.sid == sid:
            return _follow_response(turn.follow(after=cursor))
        try:
            replay = await service.replay(sid, turn_id, after=cursor)
        except S.Refused as r:
            raise _http(r) from None
        if replay is None:
            raise HTTPException(status_code=404, detail="No such turn in this session.")

        async def once():
            yield replay

        return _follow_response(once())

    @app.get("/build/app/sessions/{sid}/commands")
    async def app_commands(sid: str) -> dict[str, Any]:
        """The harness's own `/` commands (what its process said; never a
        start just to ask). v1.557.0: with ``reading`` while Claude Code's
        list for the folder is still being read (the page looks again)."""
        try:
            return await svc().session_commands(sid)
        except S.Refused as r:
            raise _http(r) from None

    @app.get("/build/app/commands")
    def app_start_commands(harness: str = "", folder: str = "") -> dict[str, Any]:
        """v1.557.0: the `/` list for the START box, before a session exists:
        the chosen tool's commands and skills for the chosen folder (or none).
        Sync: a folder check and a few cached reads, on the threadpool."""
        try:
            return svc().start_commands(harness, folder)
        except S.Refused as r:
            raise _http(r) from None

    @app.get("/build/app/skills")
    async def app_skills(harness: str = "", folder: str = "") -> dict[str, Any]:
        """v1.801.0: all available skills for Build › Code's `/` menu across
        coding tools (user, builtin, external tool roots, and folder project
        skills). Runs off the event loop via ``asyncio.to_thread``."""
        try:
            return await asyncio.to_thread(svc().skills_for, harness, folder)
        except S.Refused as r:
            raise _http(r) from None

    @app.post("/build/app/sessions/{sid}/answer")
    async def app_answer(sid: str, body: AppAnswer) -> dict[str, Any]:
        try:
            return await svc().answer(sid, body.request_id, body.decision, body.message or "", body.answers)
        except S.Refused as r:
            raise _http(r) from None

    @app.post("/build/app/sessions/{sid}/interrupt")
    async def app_interrupt(sid: str) -> dict[str, Any]:
        try:
            return await svc().interrupt(sid)
        except S.Refused as r:
            raise _http(r) from None

    @app.post("/build/app/sessions/{sid}/open-terminal")
    async def app_open_terminal(sid: str, body: AppOpenTerminal | None = None) -> dict[str, Any]:
        try:
            return await svc().open_terminal(
                sid,
                cols=body.cols if body is not None else None,
                rows=body.rows if body is not None else None,
            )
        except S.Refused as r:
            raise _http(r) from None

    @app.post("/build/app/from-terminal/{pane_id}", status_code=201)
    async def app_from_terminal(pane_id: str) -> dict[str, Any]:
        try:
            return await svc().from_terminal(pane_id)
        except S.Refused as r:
            raise _http(r) from None

    @app.post("/build/app/terminals/{tid}/adopt")
    async def app_adopt_terminal(tid: str) -> dict[str, Any]:
        """One-click adopt of a live supported coding CLI terminal into Build › Code."""
        try:
            return await svc().adopt_live_terminal(tid)
        except S.Refused as r:
            raise _http(r) from None

    @app.post("/build/app/sessions/{sid}/prewarm")
    async def app_prewarm(sid: str) -> dict[str, Any]:
        """Opt-in background pre-warm for an existing Build › Code session."""
        try:
            return await svc().prewarm(sid)
        except S.Refused as r:
            raise _http(r) from None

    @app.post("/build/app/sessions/{sid}/continue-on")
    async def app_continue_on(sid: str, body: AppContinue | None = None) -> Any:
        """Move the session to another account. A refusal is ``{detail}``;
        v1.427.3: with none free it adds ``code: none_free`` and ``choices``
        (the accounts the page offers to try anyway, ``force: true``), and an
        account signed in to this one's own Claude account is ``same_login``."""
        account = (body.account if body else "") or ""
        force = bool(body.force) if body else False
        if force and not account.strip():
            raise HTTPException(status_code=400, detail="Name the account to try.")
        try:
            return await svc().continue_on(sid, account, force=force)
        except S.Refused as r:
            return _refused(r)

    @app.post("/build/app/sessions/{sid}/switch-tool")
    async def app_switch_tool(sid: str, body: AppSwitchTool) -> Any:
        """v1.545.0: the session goes on with another coding tool. ``confirm``
        false: ``{switched: false, plan}`` and nothing changes. True:
        ``{switched: true, session, plan, note}``. A refusal is ``{detail}``
        (with ``field`` when it is about the tool, the account or the model)."""
        try:
            return await svc().switch_tool(sid, body.tool, model=body.model, effort=body.effort,
                                           confirm=bool(body.confirm), prefer_model=body.prefer_model,
                                           prefer_effort=body.prefer_effort, expect=body.expect)
        except S.Refused as r:
            return _refused(r)

    # v1.422.0 (B4, C4.7): the Code view's beat while it shows a session (the
    # reaper gives the session in front 60 minutes, not 15), and the user's own
    # "Close it now" for a session kept open because its tool runs a program.
    @app.post("/build/app/sessions/{sid}/seen")
    async def app_seen(sid: str) -> dict[str, Any]:
        try:
            return await svc().seen(sid)
        except S.Refused as r:
            raise _http(r) from None

    @app.post("/build/app/sessions/{sid}/close")
    async def app_close(sid: str) -> dict[str, Any]:
        try:
            return await svc().close_tool(sid)
        except S.Refused as r:
            raise _http(r) from None

    @app.post("/build/app/sessions/{sid}/restart-cli")
    async def app_restart_cli(sid: str) -> dict[str, Any]:
        """v1.801.0: cleanly stop an idle session's warm process so the next
        message launches the newly updated coding tool binary (409 while a
        reply is running)."""
        try:
            return await svc().restart_for_cli_update(sid)
        except S.Refused as r:
            raise _http(r) from None
