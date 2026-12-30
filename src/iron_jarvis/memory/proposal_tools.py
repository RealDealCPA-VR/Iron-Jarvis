"""``memory_propose`` — the agent-facing way to FILE a housekeeping suggestion.

Without this tool the whole v1.143.0 steward is INERT. The steward composes a
prompt that asks a real agent session to notice duplicates, stale notes,
contradictions and merges; :mod:`iron_jarvis.memory.proposals` can store,
review, approve and undo them; the Memory page can show them. But nothing in
production ever called :meth:`MemoryProposalStore.create`, so the queue could
only ever be filled by a test. This is the missing seam.

Why a TOOL and not a parsed report
----------------------------------
The alternative was to parse the session's final prose for housekeeping
candidates. That was rejected: a parser over model prose is a second, silently
diverging notion of what a proposal IS, and the thing it feeds is the only
DESTRUCTIVE path in this release (an approved proposal deletes files). A tool
call carries a typed payload the store validates, and an ordinary
``ToolInvocation`` row so every suggestion is auditable back to the session that
filed it.

What it can and cannot do
-------------------------
* It WRITES NOTHING to memory. It appends one ``pending`` row to a review queue.
  Nothing on disk changes until a human clicks Approve — the invariant this
  whole feature exists to protect.
* Its ``run_id`` is the calling session's id (``ctx.session_id``), which is what
  makes ``proposals_raised`` in the steward's run accounting a READ number
  rather than an estimate (``routes/memory_review.py::_count_proposals``
  counts rows whose ``run_id`` equals the session id).
* Suppression is REPORTED, never hidden: a signature the user already dismissed
  (or one already waiting) comes back as an honest "not filed, and why" instead
  of a silent success — otherwise a model would re-file the same rejected
  suggestion every week and read its own success message as proof it worked.

Permission tier
---------------
``allow``. Queuing a suggestion is strictly less powerful than ``ltm_append``
(which this same session already holds and which really does write a file), and
the v1.142 lesson is explicit: a tool with NO entry in
``core/config.py::default_permissions`` resolves to ``ask``, and an ``ask`` with
no interactive resolver is a DENY in the headless daemon — so a scheduled
steward could never file anything and the queue would stay empty forever with
no error anyone would see. The entry is declared next to ``history_search`` for
exactly that reason.

Undo tier
---------
The framework default (``IRREVERSIBLE``) stands, deliberately: there is nothing
to time-travel. A suggestion's inverse is *Dismiss*, which is one click in the
review card and which additionally suppresses the signature — a better outcome
than a silent undo, because dismissing also teaches the steward not to ask
again.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from ..core.logging import get_logger
from ..tools.base import Tool, ToolContext, ToolResult
from .proposals import KINDS, MemoryProposalStore, _norm_ref, signature_for

log = get_logger("memory.propose")

#: Kind -> the sentence the tool echoes back, so a model reading its own tool
#: output re-learns what it just committed to.
_KIND_ECHO = {
    "duplicate": "duplicate notes",
    "stale": "an out-of-date note",
    "contradiction": "two notes that disagree",
    "merge": "notes that should become one",
}


def _clean_refs(value: Any) -> list[str]:
    """A ``refs``/``remove_refs`` argument as a list of non-empty strings.

    Models send a list, a comma-joined string, or (rarely) one bare string. All
    three mean the same thing, and rejecting the last two would turn a valid
    suggestion into a retry loop, so all three are accepted.
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        parts = [str(v) for v in value]
    else:
        parts = str(value).split(",")
    return [p.strip() for p in parts if str(p).strip()]


class MemoryProposeTool(Tool):
    """File ONE suggest-only memory housekeeping proposal for the user to review."""

    name = "memory_propose"
    permission_key = "memory_propose"
    description = (
        "Propose a memory HOUSEKEEPING change for the user to approve — this is "
        "the ONLY way to suggest deleting, replacing or merging an existing "
        "note, and it changes nothing by itself: the suggestion appears on the "
        "Memory page and waits for the user's click. Use it when you notice "
        "that two notes say the same thing (kind=duplicate), a note the facts "
        "have moved past (kind=stale), two notes that disagree (kind=merge is "
        "wrong here — use kind=contradiction), or several notes that should "
        "become one (kind=merge). Name the memory base the notes live in and "
        "the notes themselves, say WHY in one or two plain sentences, and give "
        "the exact effect: `remove_refs` for notes to delete, and "
        "`survivor_ref` + `text` for the note to keep and the full text it "
        "should hold afterwards. To ADD a new fact, do not use this tool — "
        "`ltm_append` writes a note directly and is always undoable."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "kind": {
                "type": "string",
                "enum": list(KINDS),
                "description": "duplicate (two notes say the same thing) | "
                "stale (the facts moved past this note) | contradiction (two "
                "notes disagree) | merge (several notes should be one).",
            },
            "base": {
                "type": "string",
                "description": "The memory base the affected notes live in — "
                "the name shown on the Memory page (e.g. \"brain\").",
            },
            "refs": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Every note this suggestion touches, by title or "
                "file name. At least one.",
            },
            "rationale": {
                "type": "string",
                "description": "WHY, in one or two plain sentences the user "
                "will read verbatim. Quote the facts that clash.",
            },
            "suggested_action": {
                "type": "string",
                "description": "One line saying what approving would DO, e.g. "
                "\"Keep “2026 filing dates” and remove the older copy.\"",
            },
            "survivor_ref": {
                "type": "string",
                "description": "Optional: the note that SURVIVES and gets "
                "rewritten. Required whenever you supply `text`.",
            },
            "text": {
                "type": "string",
                "description": "Optional: the COMPLETE new content of the "
                "surviving note — it replaces that note's whole body, so "
                "include everything worth keeping from all of them.",
            },
            "remove_refs": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional: the notes approving would DELETE. "
                "Never list the survivor here.",
            },
        },
        "required": ["kind", "base", "refs", "rationale", "suggested_action"],
    }

    def __init__(self, store: MemoryProposalStore) -> None:
        self.store = store

    # -- helpers --------------------------------------------------------------

    def _known_bases(self) -> list[str]:
        """Names of the memory bases this daemon actually has (best-effort)."""
        ltm = getattr(self.store, "ltm", None)
        if ltm is None:
            return []
        try:
            # ``sources()`` is the manager's own name list (the wire still says
            # "sources"; the USER-facing word is "memory base" — v1.113 canon).
            names = [str(n or "") for n in (ltm.sources() or [])]
        except Exception:  # noqa: BLE001 — a listing failure must not block filing
            return []
        return [n for n in names if n]

    @staticmethod
    def _unslug_text(label: str) -> str:
        return " ".join(re.sub(r"[-_./\\]+", " ", str(label or "")).split())

    @classmethod
    def _slug_allowed(cls, _wall: Any, turn: Any, cmap: Any, label: str) -> bool:
        spaced = cls._unslug_text(label)
        if not spaced:
            return True
        try:
            found = _wall.names_in(cmap, spaced)
        except Exception:  # noqa: BLE001 — fail closed
            return False
        if found is None:
            return False
        if not found:
            return True
        if getattr(turn, "outside", False):
            return False
        owner = getattr(turn, "owner", None)
        if owner is not None:
            return found <= {owner}
        confirmed = {
            o[len("client:") :]
            for o in found
            if str(o).startswith("client:")
        }
        if confirmed and not confirmed <= set(getattr(turn, "named", ()) or ()):
            return False
        return True

    @classmethod
    def _chunked_wall_ok(
        cls,
        _wall: Any,
        turn: Any,
        cmap: Any,
        text: str,
        *,
        folder: str = "",
        title: str = "",
        files: tuple[str, ...] | list[str] = (),
    ) -> bool:
        full = str(text or "")
        if not _wall.may_tell(
            turn, cmap, folder=folder, title=title, files=files, snippet=full[:3500]
        ):
            return False
        if not cls._slug_allowed(_wall, turn, cmap, full[:3500]):
            return False
        if len(full) <= 3500:
            return True
        pos = 3000
        while pos < len(full):
            chunk = full[pos : pos + 3500]
            if not _wall.may_tell(
                turn, cmap, folder=folder, title="", files=files, snippet=chunk
            ):
                return False
            if not cls._slug_allowed(_wall, turn, cmap, chunk):
                return False
            pos += 3000
        return True

    def _allowed_bases_check(self, requested_base: str) -> tuple[bool, list[str], bool]:
        """C10-A6 / C22-B4: Gate memory bases through ``workmap.clients.wall``.

        Returns ``(wall_ok, allowed_bases, requested_allowed)``. Fails closed
        when ``not turn.ok`` or the client map cannot be read. BLOCKING.
        """
        known = self._known_bases()
        ltm = getattr(self.store, "ltm", None)
        engine = getattr(self.store, "engine", None)
        try:
            from ..workmap.clients import store as _cstore
            from ..workmap.clients import wall as _wall

            if _wall.on_owner_screen():
                return True, known, (not known or requested_base in known)
            turn = _wall.current()
            if not getattr(turn, "ok", True):
                return False, [], False
            if getattr(turn, "outside", False):
                turn, cmap = _wall.outside_and_map(engine)
            else:
                cmap = _wall.map_for(turn, _cstore.load_wall_map(engine))
            if not getattr(turn, "ok", True) or not isinstance(cmap, _cstore.ClientMap):
                return False, [], False

            def _base_ok(bname: str) -> bool:
                conn = None
                if ltm is not None and bname:
                    try:
                        conn = ltm.get(bname)
                    except Exception:  # noqa: BLE001
                        conn = None
                folder = str(getattr(conn, "dir", "") or "").strip() if conn is not None else ""
                if folder:
                    if not _wall.may_tell(turn, cmap, folder=folder):
                        return False
                    if not self._slug_allowed(_wall, turn, cmap, folder):
                        return False
                if bname:
                    if not _wall.may_tell(turn, cmap, folder="", title=bname):
                        return False
                    if not self._slug_allowed(_wall, turn, cmap, bname):
                        return False
                return True

            allowed = [b for b in known if _base_ok(b)]
            if known:
                req_ok = requested_base in allowed
            else:
                req_ok = _base_ok(requested_base)
            return True, allowed, req_ok
        except Exception:  # noqa: BLE001 — fail closed on unreadable wall
            log.debug("memory_propose: client wall check failed", exc_info=True)
            return False, [], False

    def _proposal_content_wall_check(
        self,
        *,
        base: str,
        refs: list[str],
        survivor_ref: str,
        remove_refs: list[str],
        rationale: str,
        suggested_action: str,
        text: str,
    ) -> tuple[bool, bool]:
        """C22-B4 (P0): Gate proposal refs, referenced note bodies, rationale,
        suggested_action, and replacement text through the active Client Wall
        BEFORE filing or checking suppression (preventing cross-client
        proposals and existence/dismissal oracles). Returns ``(wall_ok, allowed)``."""
        ltm = getattr(self.store, "ltm", None)
        engine = getattr(self.store, "engine", None)
        try:
            from ..ltm.base import (
                LTMWriteRefused,
                NoteOpUnsupported,
                _is_unsafe_local_path,
                _lexically_inside,
            )
            from ..workmap.clients import store as _cstore
            from ..workmap.clients import wall as _wall

            if _wall.on_owner_screen():
                return True, True
            turn = _wall.current()
            if not getattr(turn, "ok", True):
                return False, False
            if getattr(turn, "outside", False):
                turn, cmap = _wall.outside_and_map(engine)
            else:
                cmap = _wall.map_for(turn, _cstore.load_wall_map(engine))
            if not getattr(turn, "ok", True) or not isinstance(cmap, _cstore.ClientMap):
                return False, False

            conn = None
            if ltm is not None and base and callable(getattr(ltm, "get", None)):
                try:
                    conn = ltm.get(base)
                except Exception:  # noqa: BLE001
                    conn = None
            conn_dir = str(getattr(conn, "dir", "") or "").strip() if conn is not None else ""

            all_refs: list[str] = []
            seen_refs: set[str] = set()
            for r in [*refs, *remove_refs, *([survivor_ref] if survivor_ref else [])]:
                rs = str(r or "").strip()
                if rs and rs not in seen_refs:
                    seen_refs.add(rs)
                    all_refs.append(rs)

            for r in all_refs:
                if not self._slug_allowed(_wall, turn, cmap, r):
                    return True, False
                is_url = r.lower().startswith(("http://", "https://"))
                if not is_url and _is_unsafe_local_path(r):
                    return True, False
                resolved_ref = r
                if not is_url and conn_dir:
                    if _is_unsafe_local_path(conn_dir):
                        return True, False
                    try:
                        p_ref = Path(r)
                        if not p_ref.is_absolute():
                            resolved_ref = str(Path(conn_dir) / p_ref)
                    except (OSError, ValueError):
                        resolved_ref = r
                    if _is_unsafe_local_path(resolved_ref):
                        return True, False
                folder = "" if is_url else (_wall.parent_folder(resolved_ref) or conn_dir)
                files = [resolved_ref] if (not is_url and resolved_ref) else []
                try:
                    ref_stem = Path(resolved_ref).stem if not is_url else ""
                except (OSError, ValueError):
                    ref_stem = ""
                if ref_stem and not self._slug_allowed(_wall, turn, cmap, ref_stem):
                    return True, False
                if not _wall.may_tell(
                    turn, cmap, folder=folder, title=ref_stem or r, files=files, snippet=r
                ):
                    return True, False
                if not is_url and resolved_ref:
                    if not _wall.may_tell(
                        turn, cmap, folder=resolved_ref, title=ref_stem, files=files
                    ):
                        return True, False
                    try:
                        for part in Path(resolved_ref).parts:
                            if part and not self._slug_allowed(_wall, turn, cmap, part):
                                return True, False
                    except (OSError, ValueError):
                        return True, False

                # Inspect referenced note body when available so a generically
                # named note in a shared base cannot bypass the wall.
                body_text: str | None = None
                if conn is not None and callable(getattr(conn, "read", None)):
                    try:
                        body_text = str(conn.read(r))
                    except NoteOpUnsupported:
                        body_text = None
                    except LTMWriteRefused as exc:
                        # A ref naming a note that does not exist on disk has no
                        # stored body to inspect; unreadable/escaping notes fail closed.
                        if "no note at" not in str(exc).lower():
                            return True, False
                        body_text = None
                    except Exception:  # noqa: BLE001 — fail closed on unreadable note
                        return True, False
                if body_text is None and not is_url and resolved_ref and conn_dir:
                    if _is_unsafe_local_path(conn_dir) or _is_unsafe_local_path(resolved_ref):
                        return True, False
                    try:
                        base_dir_p = Path(conn_dir)
                        p_full = Path(resolved_ref)
                        if not _lexically_inside(p_full, base_dir_p):
                            return True, False
                        resolved_base = base_dir_p.resolve()
                        resolved_full = p_full.resolve()
                        resolved_full.relative_to(resolved_base)
                        if resolved_full.is_file():
                            with resolved_full.open("r", encoding="utf-8", errors="replace") as fh:
                                body_text = fh.read(200_000)
                    except Exception:  # noqa: BLE001 — fail closed on escaping or unreadable file
                        return True, False
                if body_text is not None and not self._chunked_wall_ok(
                    _wall, turn, cmap, body_text, folder=folder, title=ref_stem, files=files
                ):
                    return True, False

            for field_text in (rationale, suggested_action, text):
                if field_text:
                    if not self._chunked_wall_ok(
                        _wall, turn, cmap, field_text, folder=conn_dir
                    ):
                        return True, False
                    if ("/" in field_text or "\\" in field_text) and not _wall.may_tell(
                        turn, cmap, folder=field_text.strip()
                    ):
                        return True, False
            return True, True
        except Exception:  # noqa: BLE001 — fail closed on unreadable wall
            log.debug("memory_propose: client wall content check failed", exc_info=True)
            return False, False

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        kind = str(args.get("kind") or "").strip().lower()
        base = str(args.get("base") or "").strip()
        refs = _clean_refs(args.get("refs"))
        rationale = str(args.get("rationale") or "").strip()
        suggested_action = str(args.get("suggested_action") or "").strip()
        survivor_ref = str(args.get("survivor_ref") or "").strip()
        text = str(args.get("text") or "")
        remove_refs = _clean_refs(args.get("remove_refs"))

        # -- argument honesty (a refusal the model can FIX, never a crash) ----
        if kind not in KINDS:
            return ToolResult(
                ok=False,
                error=f"memory_propose: 'kind' must be one of {', '.join(KINDS)}",
            )
        if not base:
            return ToolResult(
                ok=False,
                error="memory_propose: 'base' is required — name the memory base "
                "the notes live in",
            )
        if not refs:
            return ToolResult(
                ok=False,
                error="memory_propose: 'refs' must name at least one note",
            )
        if not rationale:
            return ToolResult(
                ok=False,
                error="memory_propose: 'rationale' is required — the user reads "
                "it verbatim before deciding",
            )
        if not suggested_action:
            return ToolResult(
                ok=False,
                error="memory_propose: 'suggested_action' is required — one line "
                "saying what approving would do",
            )
        if text.strip() and not survivor_ref:
            # The store would refuse this at APPLY time, hours later, with the
            # user watching. Refuse it now, while the model can still fix it.
            return ToolResult(
                ok=False,
                error="memory_propose: 'text' needs 'survivor_ref' — say which "
                "note the new text should be written to",
            )
        if not text.strip() and not remove_refs:
            return ToolResult(
                ok=False,
                error="memory_propose: a suggestion must say what to change — "
                "give 'remove_refs' (notes to delete) and/or 'survivor_ref' + "
                "'text' (the note to rewrite)",
            )

        # C10-A6 (P1): Gate target base and unknown-base hints through the
        # active Client Wall so cross-client vault names never leak and a
        # Client B turn cannot file proposals against Client A's vault.
        wall_ok, allowed_bases, base_allowed = await asyncio.to_thread(
            self._allowed_bases_check, base
        )
        if not wall_ok:
            return ToolResult(
                ok=False,
                error=(
                    "memory_propose: could not check memory base access for this turn, "
                    "so the suggestion could not be saved."
                ),
            )
        if not base_allowed:
            if allowed_bases:
                return ToolResult(
                    ok=False,
                    error=(
                        f"memory_propose: there is no memory base called “{base}”. "
                        f"The bases on this computer are: {', '.join(allowed_bases)}."
                    ),
                )
            return ToolResult(
                ok=False,
                error=(
                    f"memory_propose: there is no memory base called “{base}” "
                    "available in this turn."
                ),
            )

        # C22-B4 (P0): Wall-check refs, referenced note contents, rationale,
        # suggested_action, and replacement text BEFORE touching the proposal
        # queue or suppression table (closing cross-client proposals and the
        # existence/dismissal oracle).
        c_wall_ok, c_allowed = await asyncio.to_thread(
            self._proposal_content_wall_check,
            base=base,
            refs=refs,
            survivor_ref=survivor_ref,
            remove_refs=remove_refs,
            rationale=rationale,
            suggested_action=suggested_action,
            text=text,
        )
        if not c_wall_ok:
            return ToolResult(
                ok=False,
                error=(
                    "memory_propose: could not check memory base access for this turn, "
                    "so the suggestion could not be saved."
                ),
            )
        if not c_allowed:
            return ToolResult(
                ok=False,
                error=(
                    "memory_propose: that suggestion references client work that "
                    "cannot be accessed in this turn."
                ),
            )

        # A survivor listed for removal is a model slip, not a request. The
        # apply path already refuses to delete the note it just wrote, but
        # saying so HERE keeps the user's review card from showing a removal
        # that will not happen.
        dropped = ""
        if survivor_ref and text.strip():
            # Compared the way the SIGNATURE compares refs, so "alpha.md" listed
            # against a survivor written "alpha" is still caught.
            survivor_key = _norm_ref(survivor_ref)
            keep = [r for r in remove_refs if _norm_ref(r) != survivor_key]
            if len(keep) != len(remove_refs):
                dropped = survivor_ref
            remove_refs = keep

        # "These two notes are duplicates — delete both" destroys the fact the
        # duplicate was evidence of. The apply path would carry it out exactly
        # as written (the survivor guard only fires when there is replacement
        # text), so the slip is caught HERE, where the model can still fix it.
        if kind in ("duplicate", "merge") and not text.strip():
            named = {_norm_ref(r) for r in refs}
            doomed = {_norm_ref(r) for r in remove_refs}
            if named and named <= doomed:
                return ToolResult(
                    ok=False,
                    error=(
                        f"memory_propose: a {kind} suggestion that removes EVERY "
                        "note it names would delete the fact itself. Keep one — "
                        "leave the survivor out of 'remove_refs' — or supply "
                        "'survivor_ref' + 'text' with the content to keep."
                    ),
                )

        payload: dict[str, Any] = {}
        if survivor_ref:
            payload["survivor_ref"] = survivor_ref
        if text.strip():
            payload["text"] = text
        if remove_refs:
            payload["remove_refs"] = remove_refs

        try:
            record = await asyncio.to_thread(
                self.store.create,
                kind=kind,
                base=base,
                refs=refs,
                rationale=rationale,
                suggested_action=suggested_action,
                payload=payload,
                # THE accounting seam: the steward's ``proposals_raised`` counts
                # rows whose run_id is the session id, so this must be the live
                # session — never blank, never a fresh id.
                run_id=str(getattr(ctx, "session_id", "") or ""),
            )
        except ValueError as exc:  # unknown kind / no refs — already screened
            return ToolResult(ok=False, error=f"memory_propose: {exc}")

        if record is None:
            # ``create`` returns None for BOTH "suppressed" and "the DB refused
            # it", which are opposite outcomes for the caller: one means stop
            # asking, the other means something is broken. Disambiguate on the
            # read side rather than reporting a guess.
            signature = signature_for(kind, base, refs)
            if await asyncio.to_thread(self.store.suppressed, signature):
                return ToolResult(
                    ok=True,
                    output=(
                        "Not filed — this exact suggestion is already waiting for "
                        "the user, or they dismissed it before. Do not raise it "
                        "again; move on to the next thing you noticed."
                    ),
                    data={"filed": False, "reason": "suppressed", "signature": signature},
                )
            return ToolResult(
                ok=False,
                error=(
                    "memory_propose: the suggestion could not be saved (the "
                    "review queue is unavailable). Report it in your summary "
                    "instead."
                ),
            )

        capability: dict[str, Any] = {}
        try:
            capability = await asyncio.to_thread(self.store.describe_base, base) or {}
        except Exception:  # noqa: BLE001 — a capability read must not fail a filing
            capability = {}

        bits = [
            f"Filed a housekeeping suggestion ({_KIND_ECHO.get(kind, kind)}) in "
            f"memory base “{base}” for the user to approve. Nothing has changed yet."
        ]
        if remove_refs:
            bits.append(
                f"It would remove {len(remove_refs)} note"
                + ("s" if len(remove_refs) != 1 else "")
                + f": {', '.join(remove_refs)}."
            )
        if payload.get("text"):
            bits.append(f"It would rewrite “{survivor_ref}”.")
        if dropped:
            bits.append(
                f"“{dropped}” was dropped from remove_refs — the note you are "
                "rewriting is never deleted."
            )
        if capability and not capability.get("can_apply"):
            bits.append(str(capability.get("note") or ""))
        return ToolResult(
            ok=True,
            output=" ".join(b for b in bits if b),
            data={
                "filed": True,
                "id": record.id,
                "kind": record.kind,
                "base": record.base,
                "status": record.status,
                "run_id": record.run_id,
                "signature": record.signature,
                "removes": len(remove_refs),
                "rewrites": bool(payload.get("text")),
                "can_apply": bool(capability.get("can_apply", True)),
            },
        )


def memory_proposal_tools(store: MemoryProposalStore) -> list[Tool]:
    """Build the housekeeping-proposal tool bound to the shared store."""
    return [MemoryProposeTool(store)]
