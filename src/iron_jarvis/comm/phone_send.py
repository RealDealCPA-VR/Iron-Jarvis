"""10-c (R4.35): ``phone_send``, "send the March report to my phone" in chat.

One chat tool, two places it can be asked from, and the one door
(``comm/media.send_to_phone``) behind both:

* ON THE PC (the chat page, Chat beside, a paired phone's app page): every
  call asks first, in every approval level, on a card that names the file,
  its size and the destination ("Send march.xlsx (48 KB) to Telegram",
  "Allow once" and Deny only, ``SpendCheck.once_only``; no grant of any width
  skips it, "Don't ask" included). In a Local only chat the card says so,
  and the card is the yes Local only asks for (``egress.asks_first``: the
  tool reaches past this PC). Only after Allow does the door send it. A
  lane with nobody to answer a card (an app's or another computer's task,
  a schedule, the API) is refused in words (``attended_only``; the POST
  lane refuses every asking verdict).
* IN THE PHONE'S OWN CHAT TURN (Telegram, Slack, email: ``phone_code.
  door_open``): it sends NOTHING. It may only send into the chat that asked
  (another destination is refused in words); it registers ONE ``file_send``
  question for the asking sender, asked once (its answer keeps no choice for
  the destination), which the phone door sends right after the reply with
  Send and Keep it on the PC under it. Only the sender's Send sends it
  (``comm/inbound._resolve_file_prompt``), to the chat that answered.

Permission ``allow`` (``core/config``, ``records.RECORD_TOOL_TIERS``) so the
phone's own turn, which can show no card, can offer it; the card on the PC is
the tool's own check, stronger than the ask tier. Armed by the message's
words through the one record matcher both chat lanes read
(:func:`tools_for`, ``chat_turn.settings_ask_tools``). A file is read only
through the read gate every file tool uses, never from a protected place.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from ..core.logging import get_logger
from ..tools.base import Reversibility, RiskClass, SpendCheck, Tool, ToolContext, ToolResult

log = get_logger("comm.phone_send")

TOOL_NAME = "phone_send"
SCAN_CHARS = 2000

NOT_A_PATH = (
    "Give the file's full path (the one a tool reported or the user named), for example "
    "C:\\Users\\you\\Documents\\march.xlsx."
)
NOT_A_FILE = "There is no file at {path} on this PC."
ONLY_HERE = (
    "From your phone, a file goes only to this chat. To send it somewhere else, ask on your PC."
)
NOT_KEPT = "The question could not be kept, so nothing will be sent. Try again."


def resolve_path(raw: Any, ctx: Any) -> Path | None:
    """The file the call names: an absolute path as given, or a relative one
    inside the chat's own folder (``ctx.workspace``). ``None`` when there is
    no path or nowhere to read a relative one from. Pure."""
    text = str(raw or "").strip().strip('"').strip("'").strip()
    if not text:
        return None
    p = Path(text)
    if p.is_absolute():
        return p
    ws = getattr(ctx, "workspace", None)
    if ws:
        return Path(str(ws)) / p
    return None


def _thread_local_only(platform: Any, thread_id: str) -> bool:
    if not thread_id:
        return False
    from .files_back import work_is_local_only

    return bool(work_is_local_only(getattr(platform, "engine", None), thread_id))


def _path_allowed_to_stat(raw: Any, path: Path | None) -> tuple[bool, str]:
    """C11-B9: refuse UNC/network/device spellings and ``fs_read_ok`` denials
    strictly BEFORE any ``Path.is_file()`` or ``Path.stat()`` call so Windows
    never fires outbound SMB/NTLM traffic before the approval card."""
    from ..core.fs_policy import fs_read_ok
    from ..tools.base import _network_spelling

    raw_text = str(raw or "").strip().strip('"').strip("'").strip()
    if raw_text and _network_spelling(raw_text):
        return False, "network or device paths are not allowed"
    if path is None:
        return False, NOT_A_PATH
    sp = str(path)
    if _network_spelling(sp):
        return False, "network or device paths are not allowed"
    ok, why = fs_read_ok(sp)
    if not ok:
        return False, why or "Iron Jarvis may not read that path"
    return True, ""


def _pick_with_client_wall(
    platform: Any,
    paths: list[str],
    folders: list[Path],
    *,
    wall_turn: Any = None,
    owner_screen: bool | None = None,
) -> Any:
    """C18-B3 (P0): Evaluate ``reply_files.pick`` with the active TurnWall and
    real confirmed-client wall map loaded via ``load_wall_map(engine)``."""
    from ..agents.reply_files import PHONE_CAPS, pick
    from ..workmap.clients import TurnWall
    from ..workmap.clients import store as client_store
    from ..workmap.clients import wall as client_wall

    engine = getattr(platform, "engine", None)
    is_owner_screen = client_wall.on_owner_screen() if owner_screen is None else bool(owner_screen)
    if is_owner_screen:
        return pick(paths, folders, PHONE_CAPS)
    cur_turn = client_wall.current() if wall_turn is None else wall_turn
    strict = bool(
        (not getattr(cur_turn, "ok", True))
        or getattr(cur_turn, "outside", False)
        or getattr(cur_turn, "spans", False)
        or getattr(cur_turn, "owner", None) is not None
    )
    if engine is None:
        if strict:
            # C21-B5: fail closed when a strict TurnWall is active with no DB engine.
            return pick(
                paths,
                folders,
                PHONE_CAPS,
                engine=None,
                wall_turn=TurnWall(ok=False),
                wall_map=client_store.EMPTY_MAP,
            )
        return pick(paths, folders, PHONE_CAPS)
    try:
        cmap = client_store.load_wall_map(engine)
        if not isinstance(cmap, client_store.ClientMap):
            raise client_store.ClientsUnreadable("invalid client wall map")
        wmap = client_wall.map_for(cur_turn, cmap)
    except Exception:  # noqa: BLE001 — fail closed when Client Wall cannot be read
        return pick(
            paths,
            folders,
            PHONE_CAPS,
            engine=engine,
            wall_turn=TurnWall(ok=False),
            wall_map=client_store.EMPTY_MAP,
        )
    return pick(paths, folders, PHONE_CAPS, engine=engine, wall_turn=cur_turn, wall_map=wmap)


def card_words(
    platform: Any,
    args: dict[str, Any],
    ctx: Any,
    *,
    wall_turn: Any = None,
    owner_screen: bool | None = None,
) -> str:
    """What the card on the PC asks: the file, its size and the destination,
    and that the chat is Local only when it is. BLOCKING (a stat, a row)."""
    from ..providers.egress import local_only_now
    from .media import destination_named, file_words

    raw_path = args.get("path")
    p = resolve_path(raw_path, ctx)
    can_stat, _why = _path_allowed_to_stat(raw_path, p)
    wall_refused = False
    if can_stat and p is not None:
        picked = _pick_with_client_wall(
            platform,
            [str(p)],
            [p.parent],
            wall_turn=wall_turn,
            owner_screen=owner_screen,
        )
        if not picked.files:
            can_stat = False
            wall_refused = True
    what = (
        file_words(str(p))
        if can_stat and p is not None and p.is_file()
        else ("a file" if wall_refused else (p.name if p is not None and p.name else "a file"))
    )
    notifier = getattr(platform, "notifier", None)
    where = "your phone"
    if notifier is not None:
        name, _why = destination_named(notifier, str(args.get("destination") or ""))
        if name:
            ch = notifier.get(name)
            where = str(getattr(ch, "display_name", "") or "") or name
    words = f"Send {what} to {where}"
    if _thread_local_only(platform, str(getattr(ctx, "thread_id", "") or "")) or local_only_now():
        words += ". This chat is Local only"
    return words


def _asks_this_chat(platform: Any, who: Any, said: str) -> bool:
    """Does ``said`` name the chat that asked (or no destination at all)?"""
    from .media import _ANY_PHONE

    want = " ".join(str(said or "").split()).strip().lower()
    if want in _ANY_PHONE or want in ("here", "this chat", "me", "to me"):
        return True
    names = {str(who.channel).lower()}
    notifier = getattr(platform, "notifier", None)
    ch = notifier.get(who.channel) if notifier is not None else None
    shown = str(getattr(ch, "display_name", "") or "").lower()
    if shown:
        names.add(shown)
    return want in names


def phone_card(
    platform: Any,
    who: Any,
    path: Path,
    *,
    wall_turn: Any = None,
    owner_screen: bool | None = None,
) -> Any:
    """The phone's own card for one file (BLOCKING): through the read gate
    and the caps, ONE ``file_send`` question for the asking sender, asked
    once; an older unanswered question's files join it (one question to
    answer). In a Local only chat it names no file. Returns a
    ``phone_code.Card`` (``ok`` False with the refusal in ``words``)."""
    from ..agents.reply_files import PHONE_CAPS
    from ..harness.phone_code import Card
    from . import files_back
    from .media import file_words
    from .prompts import FILE_SEND_KIND, FILE_SEND_OPTIONS

    can_stat, why = _path_allowed_to_stat(str(path), path)
    if not can_stat:
        return Card(ok=False, words=f"{path.name} cannot be sent: Iron Jarvis may not read it ({why}).")
    picked = _pick_with_client_wall(
        platform,
        [str(path)],
        [path.parent],
        wall_turn=wall_turn,
        owner_screen=owner_screen,
    )
    if not picked.files:
        name, reason = (picked.left or [(path.name, "it is not on this PC")])[0]
        return Card(ok=False, words=f"{name} cannot be sent: {reason}.")
    store = getattr(who, "store", None)
    if store is None:
        return Card(ok=False, words=NOT_KEPT)
    notifier = getattr(platform, "notifier", None)
    ch = notifier.get(who.channel) if notifier is not None else None
    where = files_back.destination_words(ch, who.channel)

    def words(files: list[str], local_only: bool, _once: bool, stayed: Any, whose: Any) -> str:
        going = files[:PHONE_CAPS.count]
        if local_only:
            # 10-c review 6: an older Local only question's files that stay
            # are counted here too, each once (the reply to Send's count).
            # H-18: what is Local only, off every part's own record (an
            # older Local only schedule's question beside this ordinary chat
            # never says "This chat is Local only").
            return files_back.local_only_question(files_back.what_words(going), where, len(going),
                                                  of=whose, others=stayed.n, over=stayed.over)
        if len(going) == 1:
            return files_back.once_question(file_words(going[0]), where)
        return files_back.once_question(files_back.what_words(going), where)

    # An older unanswered question's files join this one, closed and kept in
    # ONE step (10-c review: one lock, ``files_back.ask_merged``).
    got = files_back.ask_merged(
        store, who.channel, str(who.sender_id), str(getattr(who, "thread_id", "") or ""),
        [str(picked.files[0])], [], local_only=bool(getattr(who, "local_only", False)), once=True,
        of="chat", words=words)
    if got is None:
        return Card(ok=False, words=NOT_KEPT)
    return Card(ok=True, words=got.question, prompt_id=got.rec.id, kind=FILE_SEND_KIND,
                options=list(FILE_SEND_OPTIONS), hint=files_back.answer_hint(len(got.files[:PHONE_CAPS.count])))


class PhoneSendTool(Tool):
    name = TOOL_NAME
    description = (
        "Send one file on this PC to the user's phone through a destination they set up (Telegram, "
        "Slack or email), for example \"send the March report to my phone\". `path` is the file's full "
        "path (the one a tool reported, or one inside this chat's folder); `destination` is the "
        "destination's name when the user named one (Telegram, Slack, email), else leave it out. On the "
        "PC the user is asked first on a card naming the file, its size and the destination. In a chat "
        "on the phone it only offers the file to that same chat: a card with Send and Keep it on the PC "
        "follows your reply, and nothing is sent until they press Send. At most 20 MB."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "The file's full path on this PC."},
            "destination": {
                "type": "string",
                "description": "Telegram, Slack or email, when the user named one; leave it out otherwise.",
            },
        },
        "required": ["path"],
    }
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.EXTERNAL_COMMIT

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> SpendCheck | None:
        """On the PC every call asks ("Allow once" and Deny only), in every
        level, naming the file, its size and the destination; nobody there
        to answer is refused in words. The phone's own chat turn has no card
        to show: there the tool sends nothing and the phone is asked."""
        from ..harness import phone_code as PC
        from ..webhooks.tools import ADDRESS_REASON
        from ..workmap.clients import wall as client_wall

        if PC.door_open():
            return None
        wall_turn = client_wall.current()
        owner_screen = client_wall.on_owner_screen()
        try:
            words = await asyncio.to_thread(
                card_words,
                self.platform,
                dict(args or {}),
                ctx,
                wall_turn=wall_turn,
                owner_screen=owner_screen,
            )
        except Exception:  # noqa: BLE001 — the plain words then
            words = "Send a file to your phone"
        return SpendCheck(
            ask=True, words=words, once_only=True, reason=ADDRESS_REASON,
            dont_ask_skips=False, attended_only=True,
        )

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..harness import phone_code as PC
        from ..workmap.clients import wall as client_wall
        from .media import ORIGIN_CHAT, destination_named, send_to_phone

        raw_path = args.get("path")
        path = resolve_path(raw_path, ctx)
        if path is None:
            return ToolResult(ok=False, error=NOT_A_PATH)
        can_stat, why = await asyncio.to_thread(_path_allowed_to_stat, raw_path, path)
        if not can_stat:
            return ToolResult(ok=False, error=f"read denied: {why}")
        wall_turn = client_wall.current()
        owner_screen = client_wall.on_owner_screen()
        said = str(args.get("destination") or "")
        if PC.door_open():
            who = PC.asking()
            if who is None:
                return ToolResult(ok=False, error=ONLY_HERE)
            if not _asks_this_chat(self.platform, who, said):
                return ToolResult(ok=False, error=ONLY_HERE)
            card = await asyncio.to_thread(
                phone_card,
                self.platform,
                who,
                path,
                wall_turn=wall_turn,
                owner_screen=owner_screen,
            )
            if not card.ok:
                return ToolResult(ok=False, error=card.words)
            who.cards.append(card)
            return ToolResult(
                ok=True,
                output=(
                    "This card goes to the user's phone right after your reply, with Send and Keep it on "
                    f"the PC; nothing is sent until they press Send:\n{card.words}"
                ),
                data={"prompt_id": card.prompt_id, "kind": card.kind, "path": str(path)},
            )
        # On the PC: its card asked first (every call, every level).
        if not await asyncio.to_thread(path.is_file):
            return ToolResult(ok=False, error=NOT_A_FILE.format(path=str(path)))
        notifier = getattr(self.platform, "notifier", None)
        name, why = destination_named(notifier, said) if notifier is not None else ("", "")
        if not name:
            return ToolResult(ok=False, error=why or "No destination that takes files is set up.")
        out = await send_to_phone(
            self.platform, str(path), origin=ORIGIN_CHAT, destination=name,
            thread_id=str(getattr(ctx, "thread_id", "") or ""), said_yes=True,
        )
        data = {"path": str(path), "destination": name, "sent": sorted(out.sent.get(name, []))}
        if out.status == "sent":
            return ToolResult(ok=True, output=out.words, data=data)
        return ToolResult(ok=False, error=out.words or "Nothing was sent.", data=data)


def phone_send_tools(platform: Any) -> list[Tool]:
    return [PhoneSendTool(platform)]


# --------------------------------------------------------------------------- #
# the words that bring it to a chat reply (both lanes)
# --------------------------------------------------------------------------- #
_SEND = re.compile(r"\b(?:send|text|share|forward|push|pass|put|drop|get|email|mail|message)\b", re.IGNORECASE)
_TO_PHONE = re.compile(
    r"\b(?:to|on|onto|into|via|through|over)\s+(?:my\s+|the\s+|your\s+)?"
    r"(?:phone|mobile|cell(?:\s?phone)?|telegram|slack|e-?mail|inbox)\b",
    re.IGNORECASE,
)


def tools_for(text: str) -> list[str]:
    """``phone_send`` when the message asks to send something to the phone
    (or to Telegram, Slack or email). A question about it arms nothing.
    Pure; linear."""
    from ..settings import records as R

    t = str(text or "")[:SCAN_CHARS]
    if _SEND.search(t) is None or _TO_PHONE.search(t) is None:
        return []
    if R.is_question(t):
        return []
    return [TOOL_NAME]


ALL_PATTERNS = (_SEND, _TO_PHONE)

__all__ = [
    "PhoneSendTool", "TOOL_NAME", "card_words", "phone_card", "phone_send_tools", "resolve_path",
    "tools_for",
]
