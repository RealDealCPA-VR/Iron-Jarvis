"""Tools listing, skills CRUD, and chat @-panel routes (split flat from :mod:`daemon.routes.agents`)."""

from __future__ import annotations

import asyncio
import json
import re
from collections import deque
from typing import Any, Callable

from fastapi import FastAPI, HTTPException

from ...core.db import session_scope
from ...core.failures import plain_failure
from ...core.logging import get_logger
from ..schemas import SkillApplyBody, SkillCreate

log = get_logger("daemon.routes.agents")


def _agents_mod():
    from . import agents

    return agents

#: v1.420.0 (C6.4): the @-agent rounds running now, by the ``round_id`` the
#: page names each round with — so Stop can end one. A round runs as its own
#: task (``chat_panel``); ``POST /chat/panel/{round_id}/stop`` cancels that
#: task, and the route answers ``stopped: true`` instead of a round. Entries
#: leave the map when their round ends, however it ends.
_PANEL_ROUNDS: dict[str, "asyncio.Task[Any]"] = {}
#: Rounds Stop ended, so the route can tell a Stop from its own request being
#: cancelled (a client that went away). Cleared with the round.
_PANEL_STOPPED: set[str] = set()
_ROUND_ID_RX = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")


def panel_round_id(raw: Any) -> str:
    """The page's round name, or "" when absent or not a plain token."""
    rid = str(raw or "").strip()
    return rid if _ROUND_ID_RX.match(rid) else ""


def stop_panel_round(round_id: str) -> bool:
    """End the named round now (v1.420.0, C6.4). True when a running round
    was told to stop; False when no round by that name is running (it ended,
    or never existed). Never raises."""
    task = _PANEL_ROUNDS.get(round_id)
    if task is None or task.done():
        return False
    _PANEL_STOPPED.add(round_id)
    task.cancel()
    return True


def _strip_panel_mentions(text: Any) -> str:
    """*text* without ``@mentions`` (or leading separator punctuation after one),
    for the Connect-door and page-door matchers on ``@guide`` panel replies."""
    from ...agents.threads import _MENTION_RE

    cleaned = _MENTION_RE.sub("", str(text or ""))
    cleaned = re.sub(r"^\s*[,:;—–-]+\s*", "", cleaned)
    return " ".join(cleaned.split())


async def _guide_panel_doors(message: str, d: Any) -> list[dict[str, str]]:
    """Compute main-chat-parity ``doors`` (``with_connect_door`` + ``with_page_door``)
    for a ``builtin:guide`` panel reply. ``live_tools`` runs on the event loop;
    blocking ``app_states`` status reads run off the loop via ``asyncio.to_thread``.
    Never raises."""
    try:
        from ...connectors.app_names import (
            app_states,
            apps_named,
            connect_offers,
            kind_candidates,
            live_tools,
            resolve_kinds,
        )
        from ..chat_turn import _page_door_checks
        from ..doors import collect_doors, with_connect_door
        from ..page_doors import with_page_door

        clean_msg = _strip_panel_mentions(message)
        if not clean_msg:
            return []
        platform = getattr(d, "platform", None)
        offers: list[dict[str, Any]] = []
        if platform is not None:
            named = apps_named(clean_msg)
            if named:
                live = live_tools(platform, kind_candidates(clean_msg, named))
                named, choices = resolve_kinds(clean_msg, named, live)
                apps_live = {c: v for c, v in live.items() if c in named}
                rows = await asyncio.to_thread(
                    app_states, platform, named, apps_live, None, choices
                )
                offers = connect_offers(clean_msg, rows)
        raw_doors: list[Any] = with_connect_door([], offers)
        ready, installed = _page_door_checks(platform)
        raw_doors = with_page_door(
            raw_doors, clean_msg, ready=ready, installed=installed
        )
        return collect_doors(raw_doors)
    except Exception:  # noqa: BLE001 — no door beats failing a panel round
        log.debug("computing @guide panel doors failed", exc_info=True)
        return []


def _persist_room_entry_doors(
    engine: Any,
    room_id: str,
    stamped_ats: set[str],
    doors_list: list[dict[str, str]],
) -> None:
    """Attach *doors_list* onto the persisted ``builtin:guide`` room entries
    whose ``at`` is in *stamped_ats* (off the event loop, under
    ``CONVERSATION_WRITE_LOCK``). Best-effort; never raises."""
    if not room_id or not stamped_ats or not doors_list:
        return
    try:
        from ...agents.threads import AgentThreadRecord
        from ...core.db import CONVERSATION_WRITE_LOCK

        with CONVERSATION_WRITE_LOCK, session_scope(engine) as db:
            rec = db.get(AgentThreadRecord, room_id)
            if rec is None:
                return
            msgs = json.loads(rec.messages_json or "[]")
            if not isinstance(msgs, list):
                return
            changed = False
            for m in reversed(msgs):
                if (
                    isinstance(m, dict)
                    and str(m.get("who") or "").strip().lower() == "builtin:guide"
                    and str(m.get("at") or "") in stamped_ats
                    and not m.get("error")
                    and not m.get("sat_out")
                ):
                    m["doors"] = [dict(d) for d in doors_list]
                    changed = True
            if changed:
                rec.messages_json = json.dumps(msgs)
                db.add(rec)
                db.commit()
    except Exception:  # noqa: BLE001 — decoration never fails a panel round
        log.debug("could not persist doors on panel thread entry", exc_info=True)


def panel_reply_lines(round_out: dict[str, Any], room_id: str) -> list[dict[str, Any]]:
    """The round's replies as the EXACT chat lines the page's ``sendPanel``
    composes (v1.345.0; read ``dashboard/app/chat/page.tsx`` sendPanel):
    the user's own turn left out, ``content`` ``"(no reply)"`` when empty,
    ``panelWho`` the participant key, ``panelThreadId`` the room, a failed
    seat ``panelError: true``, the context-window drop as ``panelNote``
    on the FIRST reply, a remote that took the task and will report back
    (``pending``) as a quiet ``panelKind: "progress"`` line, and any
    ``documents`` the entry carried (absolute paths)."""
    replies = [
        e
        for e in (round_out.get("entries") or [])
        if isinstance(e, dict) and e.get("who") and e.get("who") != "user"
    ]
    dropped = int((round_out.get("context") or {}).get("chat_dropped") or 0)
    # v1.357.0 integrate (G75 words): the chat receipt's refit line says "Left
    # out 12 older messages to fit this model" (lib/turnRecovery.refitTitle);
    # the panel note says the same thing the same way, naming whose model —
    # never "context window". The page's roundMessages fallback is pinned equal.
    note = (
        f"Left out {dropped} older message{'' if dropped == 1 else 's'} to fit "
        "the agent's model"
        if dropped > 0
        else ""
    )
    lines: list[dict[str, Any]] = []
    for idx, e in enumerate(replies):
        line: dict[str, Any] = {
            "role": "assistant",
            # v1.420.0 (C6.4): a seat that could not answer says WHY in
            # plain words (``threads.seat_error_words``), never "(no reply)"
            # beside a red name — the page's roundMessages is pinned equal.
            "content": str(e.get("content") or "")
            or str(e.get("error_words") or "")
            or "(no reply)",
            "panelWho": str(e.get("who")),
            "panelThreadId": room_id,
        }
        if e.get("error"):
            line["panelError"] = True
        if idx == 0 and note:
            line["panelNote"] = note
        if e.get("pending"):
            line["panelKind"] = "progress"
        docs = e.get("documents")
        if isinstance(docs, list) and docs:
            line["documents"] = [str(p) for p in docs]
        raw_doors = e.get("doors")
        if isinstance(raw_doors, list) and raw_doors:
            from ..chat_append import _clean_line_doors

            cleaned_doors = _clean_line_doors(raw_doors)
            if cleaned_doors:
                line["doors"] = cleaned_doors
        lines.append(line)
    return lines



def register_tools_and_skills(app: FastAPI, d) -> None:
    """Attach ``/tools`` and ``/skills*`` routes in original ``routes/agents.py`` order."""
    @app.get("/tools")
    def tools() -> dict[str, Any]:
        from ...kits.script_tools import _is_script_tool

        reg = d.platform.registry
        out: list[dict[str, Any]] = []
        for spec in reg.specs():
            entry = dict(spec)
            tool_obj = reg.get(str(entry.get("name") or ""))
            if tool_obj is not None and _is_script_tool(tool_obj):
                entry["source"] = "custom_script"
                entry["permission_key"] = tool_obj.perm_key()
            out.append(entry)
        return {"tools": out}

    @app.post("/skills/{name}/apply")
    async def apply_skill(name: str, body: SkillApplyBody) -> dict[str, Any]:
        """USE a skill right here: the skill's full instructions + the user's
        request go to the model in one shot (retry/failover included) and the
        result comes straight back — no session plumbing."""
        import contextlib

        from ...personas.voice import voice_section
        from ...profile import profile_block
        from ...providers import egress
        from ...providers.adapters.base import LLMMessage
        from ...providers.failure_words import peer_gone_words
        from ...skills.framework import guarded_instructions

        sk = await asyncio.to_thread(d.platform.skills.get, name)
        if sk is None:
            raise HTTPException(status_code=404, detail="no such skill")
        if not (body.request or "").strip():
            raise HTTPException(status_code=400, detail="request is required")
        provider = body.provider or d.platform.config.default_provider
        model = body.model or d.platform.config.default_model
        is_local_only = bool(getattr(sk, "local_only", False))
        # C12-A3 (P0): Local-only skills may never be sent to a cloud model.
        # Check peer_gone_name first (42-a invariant) before judging network place.
        if is_local_only:
            gone = egress.peer_gone_name(provider, d.platform.providers)
            if gone:
                raise HTTPException(
                    status_code=409,
                    detail=f"{peer_gone_words(gone)} Pick another model and try again.",
                )
            if not egress.stays_on_this_network(
                provider, d.platform.providers, d.platform.config, model=model
            ):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "This skill is Local only, so it cannot be sent to a cloud "
                        "model. Pick a local model and try again."
                    ),
                )
        try:
            adapter = await asyncio.to_thread(d.platform.providers.get, provider, model)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=400,
                detail=plain_failure(
                    "That model could not be used. Choose another model in Settings.", exc
                ),
            )
        if is_local_only:
            eff_provider = str(getattr(adapter, "provider", "") or provider)
            eff_model = str(getattr(adapter, "model", "") or model)
            if not egress.stays_on_this_network(
                eff_provider, d.platform.providers, d.platform.config, model=eff_model
            ):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "This skill is Local only, so it cannot be sent to a cloud "
                        "model. Pick a local model and try again."
                    ),
                )

        instructions = guarded_instructions(
            sk,
            event_bus=getattr(d.platform, "event_bus", None),
            session_id="chat",
            cap=8000,
        )
        system = (
            "Fulfil the user's request by FOLLOWING this skill playbook exactly.\n\n"
            f"# Skill: {sk.name}\n{instructions}"
        )
        # THE IDENTITY SPINE (v1.506.0, north-star 6.9): the reply comes
        # straight back to the user, so it carries the voice and the profile
        # like every other seam (agents/runtime.py, same order and text). The
        # playbook leads; both are bounded and never raise.
        voice = await asyncio.to_thread(voice_section, d.platform)
        _profile = await asyncio.to_thread(profile_block, d.platform)
        system += voice
        if _profile:
            system += "\n\n" + _profile
        scope_cm = egress.local_only_scope(True) if is_local_only else contextlib.nullcontext()
        with scope_cm:
            resp, used_provider, used_model = await d._one_shot_complete(
                provider,
                adapter,
                system=system,
                messages=[LLMMessage(role="user", content=body.request.strip()[:6000])],
            )
        return {
            "reply": resp.text or "(no reply)",
            "skill": sk.name,
            "provider": used_provider,
            "model": used_model,
        }

    @app.get("/skills")
    def skills() -> dict[str, Any]:
        # v1.297.0 (the curator): `created_by` ("user" | "agent" | "proposal")
        # and `pinned` ride every row, additive — a Skill from before the
        # provenance fields reads as a user-authored, unpinned skill.
        items = [
            {
                "name": s.name,
                "description": s.description,
                "source": s.source,
                "created_by": str(getattr(s, "created_by", "") or "user"),
                "pinned": bool(getattr(s, "pinned", False)),
                # v1.417.0 (skill parity): the harnesses' own switches —
                # ``user-invocable: false`` keeps a skill out of every "/"
                # menu; ``disable-model-invocation`` (Codex's
                # ``allow_implicit_invocation: false``) out of a model's reach.
                "user_invocable": bool(getattr(s, "user_invocable", True)),
                "model_invocable": bool(getattr(s, "model_invocable", True)),
                "argument_hint": str(getattr(s, "argument_hint", "") or ""),
            }
            for s in d.platform.skills.list()
        ]
        # A per-source tally so the dashboard can show "12 Claude · 8 Codex · …".
        counts: dict[str, int] = {}
        for it in items:
            counts[it["source"]] = counts.get(it["source"], 0) + 1
        return {"skills": items, "counts": counts}

    @app.get("/skills/{name}")
    def skill(name: str) -> dict[str, Any]:
        sk = d.platform.skills.get(name)
        if sk is None:
            raise HTTPException(status_code=404, detail="no such skill")
        return {
            "name": sk.name,
            "description": sk.description,
            "instructions": sk.instructions,
            "source": sk.source,
            "created_by": str(getattr(sk, "created_by", "") or "user"),
            "pinned": bool(getattr(sk, "pinned", False)),
        }

    @app.post("/skills/rescan")
    def rescan_skills() -> dict[str, Any]:
        """Re-scan every source (builtin + user + Claude + Codex + extra paths)
        so newly-added external skills show up without restarting the daemon."""
        counts = d._rescan_skills()
        return {"total": sum(counts.values()), "counts": counts}

    @app.post("/skills")
    def create_skill(body: SkillCreate) -> dict[str, Any]:
        """Author a new skill (name + description + instructions).

        Persists ``<home>/skills/<slug>/SKILL.md`` and re-scans so it shows up
        immediately — user skills sit alongside the built-ins and the pulled-in
        Claude/Codex skills, searchable/injectable by agents the same way.
        """
        from ...skills import save_skill as _save_skill

        try:
            _save_skill(
                d.platform.config.home / "skills",
                body.name,
                body.description,
                body.instructions,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That skill could not be saved.", exc))
        # Re-scan so the new skill (and any external ones) are live without a restart.
        d._rescan_skills()
        sk = d.platform.skills.get(body.name.strip())
        return {"name": sk.name if sk else body.name, "created": True}



def register_panel(
    app: FastAPI,
    d,
    *,
    roster_to_participant: Callable[[Any], dict[str, str]],
) -> None:
    """Attach ``/chat/panel*`` routes in original ``routes/agents.py`` order."""
    #: Chat-history rows the panel route accepts per call (v1.284.0). The
    #: speaker's transcript is BUDGETED downstream; this is only a transport
    #: bound so a runaway client cannot post megabytes of rows per round.
    _PANEL_HISTORY_ROWS = 600
    #: A participant key — "<source>:<name>" as the room stores it. Anything
    #: that is not this, "user" or "jarvis" is attributed to the USER: a row
    #: must not be able to spell "Iron Jarvis" (or any free label) and put
    #: words in the assistant's mouth inside the speaker's prompt.
    _PANEL_HISTORY_KEY = re.compile(r"^(builtin|dynamic|remote):[A-Za-z0-9._\- ]{1,120}$")

    def _clean_panel_history(raw: Any) -> list[dict[str, str]] | None:
        """``history`` off the wire → ``[{who, content}]``, or None when the
        client sent none (an older page / the Agents page): None keeps the
        room's own transcript, ``[]`` means "a chat with nothing before this"."""
        if raw is None:
            return None
        if not isinstance(raw, list):
            return []
        out: list[dict[str, str]] = []
        for item in raw[-_PANEL_HISTORY_ROWS:]:
            row = _clean_panel_row(item)
            if row is not None:
                out.append(row)
        return out

    def _clean_panel_row(item: Any) -> dict[str, str] | None:
        """One ``history`` row off the wire → ``{who, content}``, or None for
        a row with no words (or not a row)."""
        if not isinstance(item, dict):
            return None
        content = str(item.get("content") or "").strip()
        if not content:
            return None
        who = str(item.get("who") or "user").strip()
        if who not in ("user", "jarvis") and not _PANEL_HISTORY_KEY.match(who):
            who = "user"
        return {"who": who, "content": content}

    def _panel_history_earlier(raw: Any) -> dict[str, int]:
        """The rows with words OLDER than the ``_PANEL_HISTORY_ROWS`` the route
        passes on, counted by who said them (build-out R0.1 review): a remote
        seat's transport is told how many it did not get, so another Iron
        Jarvis never states fewer left out than were. ``{}`` when none."""
        if not isinstance(raw, list) or len(raw) <= _PANEL_HISTORY_ROWS:
            return {}
        counts: dict[str, int] = {}
        for item in raw[:-_PANEL_HISTORY_ROWS]:
            row = _clean_panel_row(item)
            if row is not None:
                counts[row["who"]] = counts.get(row["who"], 0) + 1
        return counts

    #: How many of the first rows the page sent are looked for in the saved
    #: chat, to find where what it sent begins (build-out R0.1, second review).
    _PANEL_PLACE_ROWS = 8
    #: The saved chat's older messages are read this many at a time.
    _PANEL_OLDER_PAGE = 200

    def _saved_chat_earlier(engine: Any, thread_id: str, raw: Any) -> dict[str, int]:
        """The SAVED chat's messages older than the first row the page sent,
        counted by who said them, the way the page names them (build-out R0.1,
        second review).

        A chat keeps its newest ``chat_append.MAX_MESSAGES`` live and moves the
        rest to its older messages (v1.499.3); a reopened page holds, and so
        sends, only the live ones. The page's first rows are found in the
        whole saved chat (its older messages, then its live ones); every
        message with words before them was never sent, so it counts as left
        out. A page that holds the whole chat matches at the start and counts
        nothing twice. The FIRST match is taken, so the count is never more
        than were. ``{}`` when the page sent nothing, the chat is not saved
        here, or its rows are not found in it (then only what the route itself
        cut is counted). BLOCKING (the route calls it through
        ``asyncio.to_thread``); the older messages are read a page at a time
        and the read stops at the match. Never raises."""
        if not thread_id or not isinstance(raw, list):
            return {}
        probe: list[tuple[str, str]] = []
        for item in raw:
            row = _clean_panel_row(item)
            if row is not None:
                probe.append((row["who"], row["content"]))
                if len(probe) >= _PANEL_PLACE_ROWS:
                    break
        if not probe:
            return {}
        try:
            from sqlmodel import select

            from ...core.db import session_scope
            from ...core.models import ChatThreadRecord
            from ..chat_append import ChatOlderMessage, ensure_older_table

            seen: deque[tuple[str, str]] = deque(maxlen=len(probe))
            counts: dict[str, int] = {}

            def _found(message: Any) -> bool:
                """Take one saved message (as the page's ``panelHistoryOf``
                names it); True when the page's first rows end here."""
                if not isinstance(message, dict):
                    return False
                who = (
                    "user"
                    if message.get("role") == "user"
                    else str(message.get("panelWho") or "") or "jarvis"
                )
                row = _clean_panel_row({"who": who, "content": message.get("content")})
                if row is None:
                    return False
                seen.append((row["who"], row["content"]))
                counts[row["who"]] = counts.get(row["who"], 0) + 1
                return list(seen) == probe

            def _earlier() -> dict[str, int]:
                # Everything read so far, less the page's own first rows.
                out = dict(counts)
                for who, _ in probe:
                    out[who] -= 1
                return {who: n for who, n in out.items() if n > 0}

            def _loads(text: Any) -> Any:
                try:
                    return json.loads(text or "null")
                except (TypeError, ValueError):
                    return None

            # The older messages FIRST, then the live window: a save in between
            # moves messages from the live window to the older ones, so this
            # order can miss one (count fewer), never read one twice.
            if ensure_older_table(engine):
                offset = 0
                while True:
                    with session_scope(engine) as db:
                        page = list(
                            db.exec(
                                select(ChatOlderMessage.message_json)
                                .where(ChatOlderMessage.thread_id == thread_id)
                                .order_by(ChatOlderMessage.seq)
                                .offset(offset)
                                .limit(_PANEL_OLDER_PAGE)
                            ).all()
                        )
                    for text in page:
                        if _found(_loads(text)):
                            return _earlier()
                    if len(page) < _PANEL_OLDER_PAGE:
                        break
                    offset += len(page)
            with session_scope(engine) as db:
                record = db.get(ChatThreadRecord, thread_id)
                live = _loads(record.messages_json) if record is not None else None
            for message in live if isinstance(live, list) else []:
                if _found(message):
                    return _earlier()
            return {}
        except Exception:  # noqa: BLE001 — a count, never a reason to fail a round
            log.warning("could not count the saved chat's older messages", exc_info=True)
            return {}

    @app.post("/chat/panel")
    async def chat_panel(body: dict) -> dict[str, Any]:
        """Run one panel round for an @-mentioned chat message (v1.150.0).

        The whole feature is a CONNECTION, not new machinery: chat resolves the
        mentions against the roster, the mentioned agents join the panel bound to
        this chat thread, and ``run_round`` — which has directed rounds,
        sequential turn-taking, honest per-agent errors and live persistence
        already — does the work. Because the panel IS an ordinary agent thread,
        the conversation appears on the Agents page with no extra plumbing, which
        is the point: the inter-agent transcript lives where agents live.

        v1.284.0 — THE AGENT REMEMBERS, STAYS ADDRESSED, AND CAN ACT. The body
        also takes ``history`` (the chat so far — the speaker's transcript,
        budgeted; see ``AgentThreads.run_round``), ``panel_thread_id`` (the room
        an earlier round answered with — adopted when this chat has no room
        yet, so a new chat's first two rounds share one room), ``mentions``
        (addressees for a follow-up whose text carries no "@" — chat's sticky
        "still talking to builder"), and ``hands`` (``true`` = do it in a real
        session; ``false`` = always a round; absent = decide from the ask).
        When ONE local agent is addressed and the ask would arm a file-changing
        tool (``threads.needs_hands``), the answer is ``mode: "session"`` with
        the roster ``target`` — the page then opens the SAME tooled session a
        chat escalation does, and the result (files included) lands in chat.
        A panelist cannot make a PDF, and a round that says so is not the
        answer the user asked for. Rounds answer ``mode: "panel"``.
        """
        from ...agents.roster import resolve_target
        from ...agents.threads import (
            AgentThreads,
            clean_participants,
            needs_hands,
            parse_mentions,
        )

        message = str(body.get("message") or "").strip()
        if not message:
            raise HTTPException(status_code=400, detail="message is required")
        chat_thread_id = str(body.get("chat_thread_id") or "").strip()
        panel_thread_id = str(body.get("panel_thread_id") or "").strip()
        history = _clean_panel_history(body.get("history"))
        history_earlier = _panel_history_earlier(body.get("history"))
        hands = body.get("hands")
        hands = hands if isinstance(hands, bool) else None

        mentions = parse_mentions(message)
        if not mentions:
            # A follow-up addressed outside the text (v1.284.0). Same token
            # rule as the text form: lower-cased, "@" and quotes shed.
            raw = body.get("mentions")
            if isinstance(raw, list):
                seen: set[str] = set()
                for item in raw:
                    tok = str(item or "").strip().lstrip("@").strip().strip('"').lower()
                    if tok and tok not in seen:
                        seen.add(tok)
                        mentions.append(tok)
        if not mentions:
            raise HTTPException(
                status_code=400, detail="no @mentions in this message"
            )
        resolved: list[dict[str, str]] = []
        entries_found: list[Any] = []
        unknown: list[str] = []
        for token in mentions:
            # Conversation, not delegation: a mention of a coordinator
            # (planner/supervisor) joins the panel even though delegated WORK
            # to it is refused (v1.166.0 — planner carries `delegate` now).
            entry = await asyncio.to_thread(
                resolve_target, d.platform, token, require_delegable=False
            )
            if entry is None:
                # Named somebody who isn't reachable. Reported, never silently
                # dropped — a mention that quietly does nothing is how a user
                # concludes the feature is broken.
                unknown.append(token)
                continue
            resolved.append(roster_to_participant(entry))
            entries_found.append(entry)
        if not resolved:
            raise HTTPException(
                status_code=404,
                detail=f"no agent matched {', '.join('@' + u for u in unknown)}",
            )

        # WORK GOES TO A SESSION (v1.284.0). One LOCAL addressee only: a remote
        # has no session-shaped run here, and a multi-agent mention is a
        # conversation by construction. `hands` is the page's override (the
        # "Have builder do this" chip sends true; the Agents page never sends).
        if len(resolved) == 1 and resolved[0]["source"] in ("builtin", "dynamic"):
            if hands is None:
                tools = await asyncio.to_thread(needs_hands, message)
            else:
                tools = ["requested"] if hands else []
            if tools:
                entry = entries_found[0]
                bare = resolved[0]["name"]
                who = f"{resolved[0]['source']}:{bare}"
                return {
                    "mode": "session",
                    "target": entry.name,
                    "who": who,
                    "tools": tools,
                    "reason": (
                        f"this is work, not a question — {bare} is doing it in a "
                        "real session, with tools"
                    ),
                    "unknown_mentions": unknown,
                }

        threads = AgentThreads(d.platform.engine)
        # THE REPLY COMES HOME (v1.345.0): ``thread_id`` is the SAVED chat the
        # page asked from (the page saves a new chat first, so it is always
        # sent). The room is bound to THAT chat — ``for_chat`` is the one
        # binding door — and the round's replies are appended to it below
        # BEFORE the answer, so a reply that lands while the user is in
        # another chat is still in the chat it was asked in. No ``thread_id``
        # = byte-identical to v1.344.0 (pinned).
        saved_thread_id = str(body.get("thread_id") or "").strip()
        rec = await asyncio.to_thread(
            threads.for_chat,
            saved_thread_id or chat_thread_id,
            title=message[:60],
            adopt=panel_thread_id,
        )
        try:
            await asyncio.to_thread(
                threads.add_participants, rec.id, clean_participants(resolved)
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That round-table could not start.", exc))
        # LOCAL ONLY (v1.332.0): the round runs under the chat's scope — the
        # body's ``local_only``, or the saved chat (``thread_id``, else
        # ``chat_thread_id``) says so. A seat whose model is off this network
        # sits the round out with one plain line (``AgentThreads.run_round``).
        from ...providers import egress as _egress

        local_only = await _egress.effective_local_only(
            d.platform.engine,
            body.get("local_only") is True,
            str(body.get("thread_id") or "").strip() or chat_thread_id,
        )
        # v1.420.0 (C6.4): the round runs as its OWN task, named by the
        # page's ``round_id``, so ``POST /chat/panel/{round_id}/stop`` can end
        # it. A Stop answers ``stopped: true`` with no entries and appends
        # nothing to the chat (the page writes its own "Stopped." line);
        # this request being cancelled (the page went away) still cancels
        # the round, as before.
        round_id = panel_round_id(body.get("round_id"))
        # Build-out R0.1, second review: a remote seat is told how many of the
        # chat's messages it never got. A reopened long chat sends only its live
        # window; its older messages are counted from the saved chat, by who
        # said them (off the loop: it reads them). Local seats never use it.
        if history is not None and any(p["source"] == "remote" for p in resolved):
            saved_earlier = await asyncio.to_thread(
                _saved_chat_earlier,
                d.platform.engine,
                saved_thread_id or chat_thread_id,
                body.get("history"),
            )
            for who, n in saved_earlier.items():
                history_earlier[who] = history_earlier.get(who, 0) + n

        # C11-A12 (P1): Compute Client Wall turn_scope for chat panels tied to
        # a folder or client project (off the event loop).
        import contextlib

        def _panel_wall() -> Any:
            from ...workmap.clients import store as _cstore
            from ...workmap.clients import wall as _wall

            folder = str(body.get("folder") or "").strip()
            if not folder:
                tid = saved_thread_id or chat_thread_id
                if tid:
                    owners = _wall.thread_owners(
                        d.platform.engine, _cstore.EMPTY_MAP, [tid]
                    )
                    if owners and owners.get(tid):
                        folder = str(owners[tid])
            if not folder:
                pid = str(body.get("project_id") or "").strip()
                if pid:
                    from ...core.models import Project

                    with session_scope(d.platform.engine) as db:
                        proj = db.get(Project, pid)
                        if proj is not None and str(getattr(proj, "root", "") or "").strip():
                            folder = str(proj.root).strip()
            return _wall.turn_wall(d.platform.engine, folder, message)

        panel_wall = await asyncio.to_thread(_panel_wall)

        async def _round() -> dict[str, Any]:
            from ...workmap.clients import wall as _wall

            wall_cm: Any = (
                _wall.turn_scope(panel_wall)
                if panel_wall is not None
                else contextlib.nullcontext()
            )
            with _egress.local_only_scope(local_only), wall_cm:
                return await threads.run_round(
                    rec.id,
                    message,
                    d,
                    directed=[p["name"] for p in resolved],
                    chat_history=history,
                    **({"chat_earlier": history_earlier} if history_earlier else {}),
                )

        round_task = asyncio.create_task(_round())
        if round_id:
            _PANEL_ROUNDS[round_id] = round_task
        try:
            round_out = await round_task
        except asyncio.CancelledError:
            me = asyncio.current_task()
            outer = bool(me is not None and me.cancelling())
            if round_id and round_id in _PANEL_STOPPED and not outer:
                return {
                    "mode": "panel",
                    "thread_id": rec.id,
                    "unknown_mentions": unknown,
                    "stopped": True,
                    "entries": [],
                    "spoke": [],
                    "skipped": [],
                }
            raise
        except KeyError:
            raise HTTPException(status_code=404, detail="panel thread vanished")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That round-table could not start.", exc))
        finally:
            if round_id and _PANEL_ROUNDS.get(round_id) is round_task:
                _PANEL_ROUNDS.pop(round_id, None)
            if round_id:
                _PANEL_STOPPED.discard(round_id)
            if not round_task.done():
                round_task.cancel()
        guide_entries = [
            e
            for e in (round_out.get("entries") or [])
            if isinstance(e, dict)
            and str(e.get("who") or "").strip().lower() == "builtin:guide"
            and not e.get("error")
            and not e.get("sat_out")
        ]
        if guide_entries:
            guide_doors = await _guide_panel_doors(message, d)
            if guide_doors:
                stamped_ats: set[str] = set()
                for ge in guide_entries:
                    ge["doors"] = [dict(item) for item in guide_doors]
                    at_val = str(ge.get("at") or "")
                    if at_val:
                        stamped_ats.add(at_val)
                await asyncio.to_thread(
                    _persist_room_entry_doors,
                    d.platform.engine,
                    rec.id,
                    stamped_ats,
                    guide_doors,
                )
        answer: dict[str, Any] = {
            "mode": "panel",
            "thread_id": rec.id,
            "unknown_mentions": unknown,
            **round_out,
        }
        if saved_thread_id:
            lines = panel_reply_lines(round_out, rec.id)
            appended = await asyncio.to_thread(
                _agents_mod().append_to_chat_thread,
                d.platform.engine,
                saved_thread_id,
                lines,
                event_bus=d.platform.event_bus,
            )
            answer["appended"] = bool(appended.get("ok")) and int(appended.get("appended") or 0) > 0
            answer["updated_at"] = appended.get("updated_at")
        return answer

    @app.post("/chat/panel/{round_id}/stop")
    async def stop_chat_panel(round_id: str) -> dict[str, Any]:
        """Stop an @-agent round (v1.420.0, C6.4) by the name the page gave
        it. 404 when no round by that name is running — it already ended, or
        never existed — never a silent success."""
        rid = panel_round_id(round_id)
        if not rid or not stop_panel_round(rid):
            raise HTTPException(status_code=404, detail="That round isn't running.")
        return {"ok": True, "stopped": rid}



def register(app: FastAPI, d) -> None:
    """Standalone registration helper."""
    register_tools_and_skills(app, d)
    register_panel(app, d, roster_to_participant=lambda e: {"source": "builtin", "name": str(getattr(e, "name", "")), "role": "participant"})
