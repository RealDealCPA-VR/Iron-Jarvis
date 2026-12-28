"""The two tools of "Sort this stack" (idea 31, phase 31-a).

* ``stack_plan`` (allow, READONLY; its result carries page text, so it is
  fenced as data): reads every page of a scanned PDF ON THIS PC, plans where
  each document starts and ends with ONE model call, runs the safety step
  (``documents/stack``) and keeps the plan. Its result carries the plan CARD
  (``data["stack_plan"]``), which both chat lanes put under the reply through
  ``chat_turn.config_cards_from_result``. It writes no file of the user's.
* ``stack_apply`` (ask, REVERSIBLE): writes the plan, as the user left it on
  the card, into folders inside the chat's folder. The card's Confirm runs it
  through the registry (``POST /documents/stack/{id}/apply``: the press is the
  answer to its ask). It refuses a plan made in the same chat turn (the user
  has not seen it yet). Its Undo is ONE ``files_delete`` envelope over every
  file it wrote, each checked against the hash it had when written, and it
  removes the folders it made when they are empty again. The scan itself is
  never touched (D-31.1).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from ..core.fs_policy import fs_read_ok
from ..tools.base import (
    Reversibility,
    RiskClass,
    Tool,
    ToolContext,
    ToolResult,
    marks_its_failures,
    own_words,
    safe_path,
    said_apart,
)
from ..tools.undo import read_envelope, revert_workspace_file, sha256_target
from . import stack as S
from .tools import _resolve_read_path, _wall_check_path


def _turn_of(ctx: ToolContext) -> str:
    turn = getattr(ctx, "source_turn", None)
    return str(getattr(turn, "turn_id", "") or getattr(ctx, "turn_id", "") or "")


def learned_of(engine: Any, *, local_only: bool) -> "tuple[dict[str, list[str]], Any]":
    """Idea 31-c: the places earlier sorts put each kind from each sender
    (the journal) and the client map, read once per plan. BLOCKING."""
    from . import sort_memory as M

    return M.learned_places(engine, local_only=local_only), M.Clients(engine)


def learn_documents(docs: "list[dict[str, Any]]", page_text: "dict[int, str]", engine: Any, base: Path, *,
                    local_only: bool) -> "dict[str, int]":
    """A scan's documents put where earlier sorts put their kind and sender,
    or into the folder of the client they name. ``{"place": n, "client": n}``.
    BLOCKING."""
    from . import sort_memory as M

    places, clients = learned_of(engine, local_only=local_only)
    M.apply_to_documents(docs, page_text, places=places, base=base, clients=clients)
    out = {"place": 0, "client": 0}
    for d in docs:
        if d.get("learned") in out:
            out[str(d["learned"])] += 1
    return out


def learned_lines(learned: "dict[str, int]") -> "list[str]":
    """What the model is told about the learned folders (never a sender or a
    client's name: the card shows the folders)."""
    lines = []
    if learned.get("place"):
        lines.append(f"{learned['place']} document(s) are planned into the folder where Iron Jarvis put the last "
                     "one of the same kind from the same sender (from its own record of earlier sorts).")
    if learned.get("client"):
        lines.append(f"{learned['client']} document(s) name one of the user's clients and are planned into "
                     "that client's folder.")
    return lines


def _answers_the_phone() -> bool:
    """The work in flight answers the PHONE (``failure_words.answers_the_phone``:
    a message sent from a phone, a reply typed on this PC into a phone chat,
    or a run either started). Its reply is text only: no card reaches the
    phone, and none is saved with the phone chat."""
    try:
        from ..providers.failure_words import answers_the_phone

        return answers_the_phone() is True
    except Exception:  # noqa: BLE001 — unsure: a card nobody sees is never made
        return True


def phone_words(name: str) -> str:
    """Why a plan is not made for the phone, and what to do instead."""
    return (
        f"Sorting {name} into separate documents is done on a card in Iron Jarvis on this PC, where the "
        "user checks the plan and presses Confirm, and this conversation cannot show that card. Nothing "
        "was planned or written, and the scan is unchanged. Tell the user: in Iron Jarvis on this PC, "
        f"start a new chat, attach {name} from the folder it was saved in, and say \"sort this\". Do not "
        "split or write the documents yourself."
    )


@marks_its_failures
class StackPlanTool(Tool):
    name = "stack_plan"
    reversibility = Reversibility.READONLY  # keeps a plan in Iron Jarvis's home; no file of the user's
    risk_class = RiskClass.READ
    returns_untrusted_content = True  # the names come from the pages' own words
    description = (
        "Plan how to sort ONE scanned PDF that holds several documents (a pile of "
        "statements, bills and letters scanned together) into separate named "
        "documents: where each starts and ends, a name like '2026-03 Bank "
        "statement.pdf', and a folder. Every page is read on this PC first. Give a "
        "FOLDER instead (the chat's folder or one inside it, like a messy Downloads "
        "folder) to plan where each of its files goes: a new name and folder for "
        "each, identical copies set aside, and a total. The plan is shown to the "
        "user on a card where they can change it and confirm; NOTHING is written "
        "or moved by this tool, and the scan is never changed. Use it when the "
        "user asks to sort, split or separate a scan into its documents, or to "
        "sort, organize or tidy a folder. A document of a kind and sender an "
        "earlier sort put somewhere is planned into that same folder. For files "
        "that just ARRIVED in a watched folder, give the folder as path and the "
        "new files as files: only those are planned."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": (
                "The scanned PDF, or the folder to sort (absolute, or in the chat's folder; "
                "\".\" is the chat's folder itself).")},
            "files": {"type": "array", "items": {"type": "string"}, "description": (
                "Optional, with a folder: plan ONLY these files of it (absolute, or in the chat's "
                "folder), such as the files that just arrived; the rest stay as they are.")},
        },
        "required": ["path"],
    }

    def __init__(self, router_resolver: "Any | None" = None) -> None:
        self._router_resolver = router_resolver

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        raw = str(args.get("path") or "").strip()
        if not raw:
            return ToolResult(ok=False, error="Say which PDF to sort.")

        from .files_move import rule_of_run

        # Idea 31-c: a RULE's run (a watched folder sorting what arrives) has
        # nobody to show a card to; read from the run's own row, with the
        # files whose arrival started it (never from the model's words).
        own_rule = await asyncio.to_thread(rule_of_run, ctx)

        def _wall_mode() -> "tuple[bool, bool, bool]":
            """Return ``(owner_screen, strict_turn, scoped_in_ws)`` for Client
            Wall enforcement on ``StackPlanTool``.

            * ``strict_turn`` (``turn.owner is not None`` | ``turn.outside`` |
              ``not turn.ok``): always enforce path + text checks everywhere.
            * Non-strict turn: always enforce path + text checks on targets
              outside ``ctx.workspace``; inside ``ctx.workspace``, enforce path
              checks on owned client subfolders when ``own_rule is None`` and
              ``turn.spans`` or ``turn.folder_key`` is set, while letting
              unowned Intake files (and bare ``NO_CLIENT`` / ``own_rule``
              sorting) reach ``sort_memory.Clients``.
            """
            from ..workmap.clients import wall as _wm_wall

            if _wm_wall.on_owner_screen():
                return True, False, False
            turn = _wm_wall.current()
            strict = bool(
                getattr(turn, "owner", None) is not None
                or getattr(turn, "outside", False)
                or not getattr(turn, "ok", True)
            )
            scoped_in_ws = bool(
                own_rule is None
                and (
                    getattr(turn, "spans", False)
                    or bool(getattr(turn, "folder_key", ""))
                )
            )
            return False, strict, scoped_in_ws

        def _is_in_workspace(candidate: Path) -> bool:
            from ..core import pathcase

            try:
                ws_res = Path(ctx.workspace).resolve()
                cand_res = candidate.resolve()
                return pathcase.same(cand_res, ws_res) or pathcase.within(cand_res, ws_res)
            except OSError:
                return False

        def _gate() -> "tuple[Path, tuple[bool, str], bool, bool]":
            from .tools import _wall_check_path

            p = _resolve_read_path(raw, ctx)
            ok, why = fs_read_ok(p)
            if not ok:
                return p, (False, why), False, False
            owner_screen, strict, scoped_in_ws = _wall_mode()
            is_d = p.is_dir()
            is_f = p.is_file()
            in_ws = _is_in_workspace(p)
            check_path = (not owner_screen) and (strict or not in_ws or scoped_in_ws)
            if check_path:
                # C5-A5: check Client Wall BEFORE inspecting existence so client
                # files/folders never leak via existence oracles.
                w_ok, w_err = _wall_check_path(p, ctx, is_dir=is_d)
                if not w_ok:
                    return p, (False, w_err), False, False
                # Missing-folder existence-oracle guard only for non-existent
                # paths (never run is_dir=True on an existing file, which would
                # break Client Wall Rule 1 under not turn.ok).
                if not is_d and not is_f:
                    wd_ok, wd_err = _wall_check_path(p, ctx, is_dir=True)
                    if not wd_ok:
                        return p, (False, wd_err), False, False
            return p, (True, ""), is_f, is_d

        path, (allowed, reason), exists, is_dir = await asyncio.to_thread(_gate)
        if not allowed:
            return ToolResult(ok=False, error=reason)
        raw_files = args.get("files")
        only: "list[str] | None" = None
        if isinstance(raw_files, list) and raw_files:
            only = [str(_resolve_read_path(str(x), ctx)) for x in raw_files[:500]
                    if isinstance(x, str) and x.strip()]
            from .tools import _wall_check_path

            def _gate_only() -> str:
                owner_screen, strict, scoped_in_ws = _wall_mode()
                for item in only or ():
                    ip = Path(item)
                    ok_i, why_i = fs_read_ok(ip)
                    if not ok_i:
                        return why_i
                    if (not owner_screen) and (strict or not _is_in_workspace(ip) or scoped_in_ws):
                        w_ok_i, w_err_i = _wall_check_path(ip, ctx, is_dir=False)
                        if not w_ok_i:
                            return w_err_i
                return ""

            only_err = await asyncio.to_thread(_gate_only)
            if only_err:
                return ToolResult(ok=False, error=only_err)
        if own_rule is not None:
            # A rule's run plans ONLY the files whose arrival started it: a
            # folder with none named plans those; a file that did not arrive
            # is refused. A file given by its own path (a PDF too) is planned
            # as its place in its folder, moved whole: a rule's run shows no
            # card, so no scan is read or planned into documents for it.
            if not is_dir and not exists:
                return ToolResult(ok=False, error=f"There is no file at {path}.")
            files, refused = await asyncio.to_thread(own_rule.files_to_plan, path, is_dir, only)
            if refused:
                return ToolResult(ok=False, error=refused)
            return await self._plan_folder(path if is_dir else path.parent, ctx, only=files, own_rule=own_rule)
        if is_dir:
            return await self._plan_folder(path, ctx, only=only)
        if not exists:
            return ToolResult(ok=False, error=f"There is no file at {path}.")
        if path.suffix.lower() != ".pdf":
            return ToolResult(ok=False, error=f"{path.name} is not a PDF. Sorting a scan works on a PDF.")
        if _answers_the_phone():
            # Before any reading or paid planning call: the plan's card is the
            # only place it is checked and confirmed, and the phone shows none.
            return ToolResult(ok=False, error=phone_words(path.name))
        router = self._router_resolver() if callable(self._router_resolver) else None
        if router is None:
            return ToolResult(ok=False, error="No model is set up to plan the documents.")
        try:
            sha = await asyncio.to_thread(S.file_sha256, path)
            # An earlier reading of these bytes (this turn's attachment step,
            # or an earlier turn's) gives the pages this PC cannot read, so a
            # page a model already read is never offered or paid for again.
            pages = await asyncio.to_thread(
                lambda: S.read_pages(path, ctx.config, home=getattr(ctx.config, "home", None), digest=sha)
            )
            from .tools import _wall_check_text

            def _check_pdf_pages_wall() -> "tuple[bool, str]":
                owner_screen, strict, _scoped_in_ws = _wall_mode()
                if owner_screen:
                    return True, ""
                if not strict and _is_in_workspace(path):
                    return True, ""
                page_text_str = "\n".join(str(getattr(pg, "text", "") or "") for pg in pages)
                return _wall_check_text(path, page_text_str, ctx)

            wt_ok, wt_err = await asyncio.to_thread(_check_pdf_pages_wall)
            if not wt_ok:
                return ToolResult(ok=False, error=wt_err)
            readable = [pg for pg in pages if pg.how in (S.HOW_TEXT, S.HOW_THIS_PC, S.HOW_VISION)]
            if readable:
                docs = await S.plan_pages_async(pages, source_name=path.name, router=router, config=ctx.config)
            else:
                # Nothing this PC could read: no model is asked about pages it
                # was never shown. Every page waits in "Not sure", and the card
                # offers to read them.
                docs = await asyncio.to_thread(S.safe_plan, [], pages)
        except S.StackError as exc:
            return ToolResult(ok=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001 — a scan that breaks the reader is said, never a crash
            return ToolResult(ok=False, error=f"{path.name} could not be read: {type(exc).__name__}: {exc}")
        from ..providers.egress import current_scope

        # Idea 31-c: each document of a kind and sender an earlier sort put
        # somewhere goes there again (or into the folder of the client it
        # names), by code, off the loop. The chat's folder is where it writes.
        local_only = current_scope().on
        ws_now = Path(ctx.workspace).resolve()
        page_text = {pg.number: pg.text for pg in pages}
        learned = await asyncio.to_thread(
            lambda: learn_documents(docs, page_text, ctx.engine, ws_now, local_only=local_only)
        )

        plan = S.new_plan(
            source=path.resolve(), sha256=sha, pages=pages, documents=docs,
            workspace=Path(ctx.workspace).resolve(), thread_id=getattr(ctx, "thread_id", ""),
            turn_id=_turn_of(ctx),
            # The turn's Local only verdict, kept with the plan: a new chat's
            # first turn has no thread id for the card's presses to read it by.
            local_only=current_scope().on,
        )
        await asyncio.to_thread(S.save_plan, ctx.config.home, plan)
        unread = [pg.number for pg in pages if pg.how == S.HOW_UNREAD]
        # Off the loop (availability probes); the Local only scope crosses with it.
        offer = await asyncio.to_thread(S.vision_choice, router, ctx.config) if unread else None
        # Off the loop too: every page's first words are secret-masked here.
        card = await asyncio.to_thread(lambda: S.card_of(plan, offer=offer))
        here = card["read_here"]
        earlier = sum(1 for pg in pages if pg.earlier and pg.how == S.HOW_VISION)
        lines = [
            f"Plan made for {path.name}: {len(docs)} document(s) from {len(pages)} page(s)"
            + (f"; {here} page(s) read on this PC by Windows' OCR" if here else "")
            + (f"; {earlier} page(s) this PC could not read were taken from an earlier reading of this file "
               "by a model, kept on this PC, so they are not sent again" if earlier else "")
            + (f"; {len(unread)} page(s) could not be read on this PC" if unread else "")
            + ".",
            *learned_lines(learned),
            "The plan is shown to the user on a card under your reply. There they can move a page to "
            "another document, rename a document, pick its folder, and press Confirm. Nothing is written "
            "until they press Confirm, and the scan itself is never changed. Do not write the documents "
            "yourself; tell the user the plan is on the card.",
            S.outline_words(plan),
        ]
        if unread and offer:
            first = min(len(unread), S.READ_MORE_MAX)
            some = f"{first} of the {len(unread)}" if first < len(unread) else f"the {len(unread)}"
            # Only what this tool knows: it sent no page picture. Whether an
            # earlier step of the chat sent one is not known here, so it is
            # not said either way.
            lines.append(f"The card offers to read {some} unread page(s) with {offer['name']}: only the user's "
                         "press on it sends them. Making this plan sent no page picture to any model.")
        elif unread:
            lines.append("No connected model can read pictures, so those pages stay in \"Not sure\" unless the "
                         "user moves them.")
        return ToolResult(ok=True, output="\n".join(lines), data={"stack_plan": card, "plan_id": plan["id"]})


    async def _plan_folder(self, path: Path, ctx: ToolContext, *, only: "list[str] | None" = None,
                           own_rule: "Any | None" = None) -> ToolResult:
        """Idea 31-b: a messy folder sorted the same way. Its files are read
        on this PC, ONE model call proposes a new name and folder for each,
        the safety step runs by code (``documents/folder_sort``), and the plan
        is shown on a card. Nothing is moved here: Confirm on the card moves
        every file through ONE ``files_move`` call.

        Idea 31-c: a file of a kind and sender an earlier sort put somewhere
        is planned there (``documents/sort_memory``); ``only`` plans just the
        files that arrived; and in a RULE's run (``own_rule``, a
        ``files_move.RuleRun``: a watched folder sorting what arrives, kept
        after its rehearsal; ``only`` is then the files whose arrival started
        it) nobody sees a card, so the plan keeps the run's id (that run
        carries out only a plan it made) and the run is told to carry it out
        with ``files_move``, whose moves stay inside the rule's Limits."""
        from ..core import pathcase
        from . import folder_sort as F

        ws = Path(ctx.workspace).resolve()
        root = await asyncio.to_thread(path.resolve)
        # H-19: as the disk reads names (``core/pathcase.within``, as H-15):
        # a look-alike sibling ("wor\u212a" beside "work") is outside, and
        # nothing of it reaches the planning request.
        if not pathcase.within(root, ws):
            return ToolResult(ok=False, error=(
                f"Sorting a folder moves its files, so it works on this chat's folder ({ws}) or a folder "
                f"inside it, and {root} is not. Start a chat in {root.name or root} and ask again. "
                "Nothing was planned or moved."
            ))
        if _answers_the_phone():
            return ToolResult(ok=False, error=folder_phone_words(root.name or str(root)))
        router = self._router_resolver() if callable(self._router_resolver) else None
        if router is None:
            return ToolResult(ok=False, error="No model is set up to plan where the files go.")
        rels: "list[str] | None" = None
        if only is not None:
            rels, outside = await asyncio.to_thread(F.rel_of_only, root, only)
            if outside:
                return ToolResult(ok=False, error=(
                    f"{outside[0]} is not inside {root}, so it is not sorted with it. Nothing was planned or moved."
                ))
            if not rels:
                return ToolResult(ok=False, error="Say which files of the folder to sort.")
        from ..providers.egress import current_scope

        local_only = current_scope().on
        try:
            prep = await asyncio.to_thread(
                lambda: F.prepare(root, ctx.config, home=getattr(ctx.config, "home", None), only=rels)
            )
            from ..workmap.clients import wall as _wm_wall
            from .tools import _wall_check_path, _wall_check_text

            def _wall_check_prep() -> str:
                if _wm_wall.on_owner_screen():
                    return ""
                turn = _wm_wall.current()
                strict = bool(
                    getattr(turn, "owner", None) is not None
                    or getattr(turn, "outside", False)
                    or not getattr(turn, "ok", True)
                )
                scoped_path = bool(
                    own_rule is None
                    and (
                        getattr(turn, "spans", False)
                        or bool(getattr(turn, "folder_key", ""))
                    )
                )
                if not strict and not scoped_path:
                    return ""
                for entry in getattr(prep, "entries", ()) or ():
                    ep = Path(getattr(entry, "path", root / str(getattr(entry, "rel", ""))))
                    wp_ok, wp_err = _wall_check_path(ep, ctx, is_dir=False)
                    if not wp_ok:
                        return wp_err
                    if strict:
                        head = getattr(entry, "head", None)
                        htext = str(getattr(head, "text", "") or "")
                        wt_ok, wt_err = _wall_check_text(ep, htext, ctx)
                        if not wt_ok:
                            return wt_err
                return ""

            prep_wall_err = await asyncio.to_thread(_wall_check_prep)
            if prep_wall_err:
                return ToolResult(ok=False, error=prep_wall_err)
            if not prep.entries:
                left = "; ".join(f"{s['rel']}: {s['reason']}" for s in prep.skipped[:5])
                # Files named (a rule's arrivals): gone, or left alone.
                said = (f"None of those files can be sorted in {root}." if rels is not None
                        else f"There are no files to sort in {root}.")
                return ToolResult(ok=False, error=(
                    said + (f" Left as they are: {left}." if left else "")
                    + (" Nothing was moved." if rels is not None else "")
                ))
            learned = await asyncio.to_thread(lambda: learned_of(ctx.engine, local_only=local_only))
            # H-33 (31-c's validator): a rule's run moves what it plans with
            # nobody there, so every row passes the client wall.
            rows = await F.plan_folder_async(prep, folder_name=root.name or str(root), router=router,
                                             config=ctx.config, learned=learned, walled=own_rule is not None)
        except S.StackError as exc:
            return ToolResult(ok=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001 — a folder that breaks the reader is said, never a crash
            return ToolResult(ok=False, error=f"{root.name or root} could not be read: {type(exc).__name__}: {exc}")

        plan = F.new_plan(
            root=root, rows=rows, skipped=prep.skipped, offers=prep.offers, workspace=ws,
            thread_id=getattr(ctx, "thread_id", ""), turn_id=_turn_of(ctx), local_only=local_only,
            blocked=prep.blocked,
        )
        if own_rule is not None:
            from .files_move import RULE_RUN_KEY

            plan[RULE_RUN_KEY] = own_rule.run_id
        await asyncio.to_thread(S.save_plan, ctx.config.home, plan)
        card = F.card_of(plan)
        t = F.totals(rows)
        read_here = sum(1 for e in prep.entries if e.head.how == F.READ_THIS_PC)
        n_learned = sum(1 for r in rows if r.get("learned") and r.get("to") != r.get("from") and not r.get("trash"))
        what = f"the {t['total']} file(s) that arrived in {root}" if rels is not None else f"the folder {root}"
        lines = [
            f"Plan made for {what}: {t['total']} file(s); {t['moves']} to move or rename, "
            f"{t['duplicates']} identical copies to set aside in Iron Jarvis's trash folder, {t['stays']} "
            "staying where they are"
            + (f"; {read_here} read on this PC by Windows' OCR" if read_here else "")
            + (f"; {card['not_read']} could not be read on this PC, so they keep their names" if card["not_read"] else "")
            + (f"; {card['skipped']} left as they are (hidden, still downloading, too deep or too many)"
               if card["skipped"] else "")
            + ".",
        ]
        if n_learned:
            lines.append(f"{n_learned} file(s) go into the folder an earlier sort put the same kind from the same "
                         "sender in, or into the folder of the client they name (from Iron Jarvis's own record).")
        if own_rule is not None:
            lines += self._rule_run_lines(plan, rows)
        else:
            lines.append(
                "The plan is shown to the user on a card under your reply. There they can change a name or a "
                "folder, keep a copy, leave a file where it is, and press Confirm, which moves every file in one "
                "step that one Undo puts back. Nothing is moved until they press Confirm, and nothing is deleted. "
                "Do not move the files yourself; tell the user the plan is on the card."
            )
        lines.append(F.outline_words(plan))
        if prep.offers:
            names = ", ".join(f"{o['rel']} ({o['pages']} pages)" for o in prep.offers)
            if own_rule is not None:
                lines.append(f"These PDFs may hold several documents each: {names}. They are moved whole; sorting "
                             "one into its own documents is done on a card in a chat.")
            else:
                lines.append(f"These PDFs may hold several documents each: {names}. The card offers to sort each "
                             "into its own documents; that is stack_plan with the file's path, when the user asks.")
        return ToolResult(ok=True, output="\n".join(lines), data={"stack_plan": card, "plan_id": plan["id"]})

    @staticmethod
    def _rule_run_lines(plan: "dict[str, Any]", rows: "list[dict[str, Any]]") -> "list[str]":
        """Idea 31-c: what a rule's run is told to do with its plan: carry it
        out with ONE ``files_move`` call, the moves written out in full
        (absolute paths), or nothing when every file stays."""
        from . import folder_sort as F

        moves = F.moves_of(plan, rows)
        if not moves:
            return ["Nothing needs to move: every file stays where it is. Do not move or rename anything."]
        call = json.dumps({"plan_id": plan["id"], "moves": moves}, ensure_ascii=False)
        return [
            "This run was started by a rule that sorts its folder as files arrive, so nobody sees a card. "
            "Carry the plan out now with ONE files_move call with exactly these arguments, and move nothing "
            "else (each move is checked again, nothing is written over, and one Undo puts every file back):",
            call,
        ]


def folder_phone_words(name: str) -> str:
    """Why a folder's plan is not made for the phone, and what to do instead."""
    return (
        f"Sorting the folder {name} is done on a card in Iron Jarvis on this PC, where the user checks the "
        "plan and presses Confirm, and this conversation cannot show that card. Nothing was planned or "
        f"moved. Tell the user: in Iron Jarvis on this PC, start a chat in {name} and say \"sort this "
        "folder\". Do not move the files yourself."
    )


@marks_its_failures
class StackApplyTool(Tool):
    name = "stack_apply"
    reversibility = Reversibility.REVERSIBLE
    risk_class = RiskClass.PAGE_ACTION
    #: H-31 (B1, review 6): its answer names each file it wrote by the names
    #: the plan took from the scan's own pages (``stack_plan``'s, marked the
    #: same way), so it is fenced and scanned as data too.
    returns_untrusted_content = True
    #: H-31 (review 10): how many documents it wrote, from which scan and in
    #: which folder are its own words (``tools.base.own_words``), said apart
    #: from the names the plan took from the scan's pages: so a page named
    #: like an order never hides that the documents were written, or where.
    #: Declared here, in code, so the registry keeps that mark.
    marks_own_words = True
    description = (
        "Write a sorting plan made by stack_plan: each document becomes its own PDF in "
        "its folder inside the chat's folder. The scan is never changed. Only after the "
        "user confirmed the plan on its card; one Undo removes every file it wrote."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "plan_id": {"type": "string", "description": "The plan's id, from stack_plan."},
            "documents": {
                "type": "array",
                "description": "The documents as the user left them (optional; the plan's own when left out).",
                "items": {
                    "type": "object",
                    "properties": {
                        "pages": {"type": "array", "items": {"type": "integer"}},
                        "name": {"type": "string"},
                        "folder": {"type": "string"},
                    },
                    "required": ["pages"],
                },
            },
        },
        "required": ["plan_id"],
    }

    def __init__(self) -> None:
        # capture_undo → execute hand-off (the registry calls both with the
        # SAME args object, as pdf_split's does): execute records the files it
        # really wrote into the descriptor the registry journals after it.
        self._pending: dict[int, dict[str, Any]] = {}

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> "dict[str, Any] | None":
        desc = {
            "kind": "files_delete",
            "reversible": True,
            "pre_ref": None,
            "pre_inline": json.dumps({
                "paths": [], "mode": "raw", "sha256": {}, "dirs": [],
                "plan_id": str(args.get("plan_id") or ""),
            }),
            "pre_sha256": None,
            "post_sha256": None,
        }
        self._pending[id(args)] = desc
        return desc

    preflight_state_tests = (
        "the plan is there, belongs to this folder and is not written yet",
    )

    def rehearsal_preflight(
        self, args: dict[str, Any], ctx: ToolContext, *, after_held: bool = False
    ) -> str:
        """Leap 06-b review: the refusals ``execute`` and ``S.write_plan``
        would give before writing: a plan that is gone, another folder's,
        already written, or a document whose folder is outside this one.
        "Gone", "another folder's" and "already written" read the plan's
        STATE, so only before a held change; each document's folder inside
        this one is WHERE it writes, so it is tested whenever the plan can be
        read. BLOCKING. Nothing is written."""
        if after_held:
            try:
                plan = S.load_plan(ctx.config.home, str(args.get("plan_id") or "").strip())
                return self._folders_problem(plan, args, Path(ctx.workspace).resolve(), ctx=ctx)
            except Exception:  # noqa: BLE001 — no plan to read: nothing to test
                return ""
        try:
            plan = S.load_plan(ctx.config.home, str(args.get("plan_id") or "").strip())
            ws = Path(ctx.workspace).resolve()
            if Path(str(plan.get("workspace") or "")).resolve() != ws:
                return f"This plan belongs to another folder ({plan.get('workspace')}). Nothing was written."
            if plan.get("applied"):
                return "This plan was already written. Undo on its card takes those documents back first."
            problem = self._folders_problem(plan, args, ws, ctx=ctx)
            if problem:
                return problem
        except S.StackError as exc:
            return str(exc)
        except Exception:  # noqa: BLE001 — a check that cannot run says nothing
            return ""
        return ""

    @staticmethod
    def _folders_problem(
        plan: "dict[str, Any]", args: dict[str, Any], ws: Path, *, ctx: "ToolContext | None" = None
    ) -> str:
        """The refusal of a document whose folder is outside this one (WHERE
        it writes) or blocked by the Client Wall, in the words of
        ``S.edited_documents`` / ``S.write_plan`` / ``_wall_check_path``; ""
        when every one is allowed. BLOCKING."""
        try:
            docs = S.edited_documents(plan, args.get("documents"))
        except S.StackError as exc:
            return str(exc)
        for doc in docs:
            folder_rel = doc.get("folder") or ""
            try:
                dest_dir = safe_path(ws, folder_rel or ".")
            except Exception:  # noqa: BLE001 — write_plan's own words
                return (f"The folder {folder_rel!r} is outside this chat's folder ({ws}). "
                        "Pick a folder inside it.")
            if ctx is not None:
                w_ok, w_err = _wall_check_path(dest_dir, ctx, is_dir=True)
                if not w_ok:
                    return w_err
        return ""

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        desc = self._pending.pop(id(args), None)
        plan_id = str(args.get("plan_id") or "").strip()
        try:
            plan = await asyncio.to_thread(S.load_plan, ctx.config.home, plan_id)
        except S.StackError as exc:
            return ToolResult(ok=False, error=str(exc))
        if plan.get("kind") == "folder":
            # Idea 31-b: a folder's plan moves files (files_move); it writes no document.
            return ToolResult(ok=False, error="That plan sorts a folder: its Confirm moves the files. Nothing was written.")
        made_in = str(plan.get("turn_id") or "")
        if made_in and made_in == _turn_of(ctx):
            return ToolResult(ok=False, error=(
                "The plan was made in this reply, so the user has not seen it yet. It is on a card "
                "under the reply, where they confirm it. Nothing was written."
            ))
        ws = Path(ctx.workspace).resolve()
        if Path(str(plan.get("workspace") or "")).resolve() != ws:
            return ToolResult(ok=False, error=(
                f"This plan belongs to another folder ({plan.get('workspace')}). Nothing was written."
            ))
        if plan.get("applied"):
            return ToolResult(ok=False, error=(
                "This plan was already written. Undo on its card takes those documents back first."
            ))
        try:
            # Off the loop, like the write: the user's edits are cleaned and
            # named here, and nothing that walks them runs on the event loop.
            docs = await asyncio.to_thread(S.edited_documents, plan, args.get("documents"))
        except S.StackError as exc:
            return ToolResult(ok=False, error=str(exc))

        # C8-A4 (P0): Verify every destination folder (and source scan path,
        # when recorded) against the active Client Wall BEFORE writing any PDF.
        def _check_destinations() -> str:
            src_raw = str(plan.get("source_path") or plan.get("source") or "").strip()
            if src_raw:
                s_ok, s_err = _wall_check_path(Path(src_raw), ctx, is_dir=False)
                if not s_ok:
                    return s_err
            for doc in docs:
                folder_rel = doc.get("folder") or ""
                try:
                    dest_dir = safe_path(ws, folder_rel or ".")
                except Exception:  # noqa: BLE001 — write_plan reports outside-workspace path
                    continue
                d_ok, d_err = _wall_check_path(dest_dir, ctx, is_dir=True)
                if not d_ok:
                    return d_err
            return ""

        wall_err = await asyncio.to_thread(_check_destinations)
        if wall_err:
            return ToolResult(ok=False, error=wall_err)

        try:
            written = await asyncio.to_thread(S.write_plan, plan, docs, ws)
        except S.StackError as exc:
            return ToolResult(ok=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001 — every file written was removed by write_plan
            return ToolResult(ok=False, error=f"The documents could not be written ({type(exc).__name__}: {exc}). "
                                              "Nothing was kept.")
        from ..providers.egress import current_scope

        local_now = current_scope().on is True

        def _record() -> None:
            from .sort_memory import placed_entry

            rels = [Path(f["path"]).relative_to(ws).as_posix() for f in written.files]
            meta = read_envelope(desc) if desc else {}
            meta["paths"] = rels
            meta["mode"] = "raw"
            meta["sha256"] = {r: sha256_target(ws / r, "raw") for r in rels}
            meta["dirs"] = [Path(d).resolve().relative_to(ws).as_posix() for d in written.dirs]
            meta["plan_id"] = plan_id
            meta["source_name"] = str(plan.get("source_name") or "")
            # Idea 31-c: where each document of a kind and sender really went
            # (the user's edits included; ``write_plan`` writes one file per
            # document, in order). The next sort reads it; its Undo un-teaches.
            local = local_now or plan.get("local_only") is True
            placed = []
            for doc, f in zip(docs, written.files):
                if doc.get("unsure"):
                    continue
                entry = placed_entry(doc.get("kind"), doc.get("sender"), str(Path(f["path"]).parent),
                                     local_only=local)
                if entry is not None:
                    placed.append(entry)
            meta["placed"] = placed
            if desc is not None:
                desc["pre_inline"] = json.dumps(meta)
            plan["documents"] = docs
            plan["applied"] = {"files": [f["path"] for f in written.files]}
            S.save_plan(ctx.config.home, plan)
            try:
                S.keep_facts(ctx.engine, written, plan,
                             thread_id=getattr(ctx, "thread_id", "") or plan.get("thread_id", ""),
                             turn_id=_turn_of(ctx))
            except Exception:  # noqa: BLE001 — the plan is kept as written; a figure never undoes it
                pass

        try:
            await asyncio.to_thread(_record)
        except Exception as exc:  # noqa: BLE001 — all or nothing, after the write too
            # The files are on disk but the plan could not be marked written
            # (its file in Iron Jarvis's home failed): a failed step is
            # journaled with no Undo, so the files go now, as a failed write's
            # do, and the words say so (review 3).
            await asyncio.to_thread(S.remove_written, written)
            return ToolResult(ok=False, error=(
                f"The documents were written, but the plan could not be kept ({type(exc).__name__}: {exc}), "
                "so they were removed again. Nothing was kept, and the scan is unchanged."
            ))
        total = int(plan.get("page_count") or 0)
        # H-31 (review 10): what was written, from which scan and in which
        # folder are this call's own words; each document's file, named by
        # what the plan read on the scan's pages (or the user's edits of
        # it), follows apart, so only those are fenced and scanned.
        own = (
            f"Wrote {len(written.files)} document(s) from {plan.get('source_name')} ({total} page(s); each "
            "file re-opened and its pages counted, and they add up to the scan's; the scan is unchanged at "
            f"{plan.get('source')}).\nSaved in: {ws}"
        )
        lines = ["Each document's file, named from the scan's pages:"] + [
            f"- {f['path']} ({S.span_words(f['source_pages'])} of the scan, {f['pages']} page(s))"
            for f in written.files]
        return own_words(ToolResult(
            ok=True,
            output=said_apart(own, "\n".join(lines)),
            data={"stack_applied": {"plan_id": plan_id, "source": plan.get("source"),
                                    "files": [{k: f[k] for k in ("path", "pages", "name", "folder")}
                                              for f in written.files]}},
            created_paths=[f["path"] for f in written.files],
        ), own)

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """Remove every file the plan wrote (each only while it still has the
        bytes it was written with: one changed since refuses the whole Undo),
        then the folders it made, when they are empty. The scan stays. Its
        words are the card's (``S.undo_words``), never the journal's."""
        meta = read_envelope(undo)

        def _count() -> "tuple[int, int, int]":
            # Which files are still there to remove, which are already gone,
            # and which (no hash recorded) go to the trash instead.
            made = meta.get("sha256") if isinstance(meta.get("sha256"), dict) else {}
            there = gone = trash = 0
            for rel in meta.get("paths") or []:
                try:
                    target = safe_path(Path(ctx.workspace), str(rel))
                except Exception:  # noqa: BLE001 — the revert refuses it in words
                    continue
                if target.exists():
                    there += 1
                    trash += 0 if made.get(rel) else 1
                else:
                    gone += 1
            return there, gone, trash

        there, gone, trash = await asyncio.to_thread(_count)
        result = await revert_workspace_file(undo, ctx)
        if not result.ok:
            return result
        source_name = str(meta.get("source_name") or "")

        def _tidy() -> int:
            nonlocal source_name
            removed = 0
            dirs = [str(d) for d in meta.get("dirs") or [] if isinstance(d, str)]
            for rel in sorted(dirs, key=len, reverse=True):
                try:
                    target = safe_path(Path(ctx.workspace), rel)
                    if target.is_dir() and not any(target.iterdir()):
                        target.rmdir()
                        removed += 1
                except Exception:  # noqa: BLE001 — a folder that stays is said by the count
                    continue
            try:
                from .source_store import drop_kept_paths

                ws = Path(ctx.workspace).resolve()
                drop_kept_paths(ctx.engine, [str((ws / str(p)).resolve()) for p in meta.get("paths") or []])
            except Exception:  # noqa: BLE001
                pass
            plan_id = str(meta.get("plan_id") or "")
            if S.valid_plan_id(plan_id):
                try:
                    plan = S.load_plan(ctx.config.home, plan_id)
                    source_name = source_name or str(plan.get("source_name") or "")
                    plan["applied"] = None
                    S.save_plan(ctx.config.home, plan)
                except Exception:  # noqa: BLE001 — the plan may be gone; the files are what matter
                    pass
            return removed

        folders = await asyncio.to_thread(_tidy)
        return ToolResult(ok=True, output=S.undo_words(
            removed=there, gone=gone, trashed=trash, folders=folders, source_name=source_name,
            trash_dir=str(Path(ctx.config.home) / "trash") if trash else "",
        ))


def stack_tools(router_resolver: "Any | None" = None) -> "list[Tool]":
    from .files_move import FilesMoveTool

    # Idea 31-b: ``files_move`` carries out a folder's plan (and any list of
    # moves the user approves) in one call with one Undo.
    return [StackPlanTool(router_resolver), StackApplyTool(), FilesMoveTool()]


__all__ = ["StackApplyTool", "StackPlanTool", "stack_tools"]
