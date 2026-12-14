"""Next leaps 12-c (build-out plan R5.7): coding work on another of your computers.

Both sides of one feature.

THE COMPUTER THAT ASKS (the laptop: the phone's ``/code shop on desk: …`` or
the phone chat's ``code_start`` with ``computer``). It asks the paired
computer for the folders that computer switched on for this one
(``GET /peer/v1/code/folders``, ``peers/code_door``) and then for one card's
facts (``POST /peer/v1/code`` with ``check``): every check runs THERE, under
its own rules. The card is 12-a's card, said "On desk: …", naming the folder
and the last two parts of its path, with the exact words that will be queued;
two folders of that name are always a numbered pick. Only the sender's own
Start sends the work (:func:`start`), and a :class:`PeerCodeRecord` is kept
BEFORE anything is sent. The ending comes home through the room the work was
sent with (``routes/agents.remote_inbound`` → :func:`ending_came_home`) and
reaches the phone chat that pressed Start ONCE (12-a's
``phone_code.tell_report``).

THE COMPUTER THAT RUNS IT (the desk). ``peers/code_door`` adds ONE night task
(started now, inside the night shift's limits, or queued for tonight:
D-12.1) under the desk's own night rules: a branch of its own, committed,
screened, never pushed, never merged, no pull request (D-12.2). Its start is
checked again by the night loop (:func:`start_problem`). Its ending, read
from its record (``phone_code.ending_words``, never the model's words), goes
home on the kept answer's ladder (:func:`send_ending`: the pairing's stored
address only, the key the asking computer gave, tries again, kept 7 days).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import threading
from datetime import timedelta
from typing import Any

from ..core.logging import get_logger

log = get_logger(__name__)

#: How much of the other computer's card is shown, at most (its words are
#: capped at ``phone_code.MAX_PHONE_WORDS`` too).
CARD_CHARS = 6000
#: How much of an ending that came home reaches the phone, at most.
ENDING_CHARS = 2000
#: The folders read from the other computer, at most (``allows.FOLDERS_MAX``).
FOLDERS_READ = 20

#: ``PeerCodeRecord.state``.
SENDING = "sending"
SENT = "sent"
REFUSED = "refused"
ENDED = "ended"

#: A night task's state, as the answer's ``outcome`` says it.
_OUTCOME = {"done": "done", "needs_you": "needs_you", "failed": "failed", "stopped": "stopped"}

#: One character of a path: anything but a space. Review 4 of H-30: every
#: character a folder's name may hold is one, quote marks included (an
#: apostrophe that opens a word, "Class of '98", "'90s Archive"; a
#: backtick, "Bob`s Files"; on a Mac or Linux computer a double quote, "<",
#: ">", "|" or "*"). Before, each ended the path wherever it was not inside
#: a word or at a word's end (reviews 2 and 3 took those forms one at a
#: time), and the folders after it and the file's name reached the phone. A
#: mark that closes a quote is kept INSIDE the path's last part ("'VR/shop'
#: moved" reads as before); where a path ends is decided by the space and
#: the words after it (:data:`_MORE`) and by its sentence's end, which is
#: read before such a mark (:data:`_CLOSERS`).
_PATH_CH = r"\S"
#: Marks that may close a quote or an emphasis right after a path ("'…'.",
#: "**…**"): its sentence's end, and a file's name before a comma, are read
#: before them (:func:`_cut_paths`, :data:`_FILE_PART`).
_CLOSERS = "'`\"*>’”"
#: An absolute path inside words that leave one computer for the other: a
#: drive path, a share, or a POSIX path of two parts or more (never a web
#: address, a branch name or "2/3"). :func:`off_the_wire`.
_ABS_PATH = re.compile(
    r"(?<![\w.~/\\-])(?:[A-Za-z]:[\\/]|\\\\[^\s\\/]+[\\/]|/(?=[^\s/]+/))" + _PATH_CH + "*"
)
#: Review 2 of H-30: the rest of a path after a known folder's own path
#: (:func:`off_the_wire`'s ``paths``): its separator, then more of it.
_PATH_TAIL = re.compile(r"[\\/]" + _PATH_CH + "*")
#: What may follow a path's last part when it is matched exactly.
_PATH_END = r"(?![^\\/\s\"'`<>|*?.,;:)\]])"
#: H-30: a path goes on across spaces: more words, then the path's own
#: separator, then the rest of a part (``C:\\Users\\Some One\\shop``). A
#: word with a colon is the start of another path (``and C:/…``), never a
#: part. Review 1 of H-30: a part of up to this many words is carried whole
#: ("My Client Files For 2026"; before, three, and a longer folder name was
#: cut at its first word, so the user's folder reached the phone). Linear:
#: each try reads at most this many words past the end. Review 4 of H-30: a
#: word may hold any quote mark anywhere ("Jones' Files", "Rock 'n' Roll",
#: "Bob`s Files"); the words are carried on only when they reach the path's
#: own separator, so a closing quote and the sentence after it stay as they
#: are ("'C:\\a\\shop' moved").
PART_WORDS = 8
_MORE = {
    sep: re.compile(r"(?: [^\s\\/:]+){1,%d}" % (PART_WORDS - 1) + re.escape(sep) + _PATH_CH + "*")
    for sep in ("\\", "/")
}
#: A path that ends on one of these ends its sentence there ...
_SENTENCE_END = ".,;:!?)]"
#: ... except these (review 2 of H-30): a comma or a semicolon in a
#: folder's name ("Smith, John", "Q1; Q2 reports") is carried on when the
#: next words reach the path's own separator (before, the rest of the path
#: reached the phone), unless the part before it is a file's name, which
#: ends its path (:data:`_FILE_PART`: a list of files after one is kept).
_GOES_ON_PAST = ",;"
#: A part that is a file's name: a dot, then up to eight letters or digits,
#: at least one of them a letter ("a.py", "x.7z"; never "v1.2"), then any
#: closing marks ("'a.py',": review 4 of H-30).
_FILE_PART = re.compile(r"\.(?=[0-9A-Za-z]*[A-Za-z])[0-9A-Za-z]{1,8}[" + re.escape(_CLOSERS) + r"]*$")
#: What comes before the user's exact words on a card (``phone_code.card_words``).
CARD_WORDS_LEAD = "\nWhat it will do: "

_THIS_PC = frozenset({"this pc", "this computer", "here", "this one", "this machine"})
_LEAD = re.compile(r"^(?:on\s+|at\s+)?(?:the|my|our)\s+", re.IGNORECASE)
_TAIL = re.compile(r"\s+(?:pc|computer|machine)$", re.IGNORECASE)
_ON = re.compile(r"\s+(?:on|at)\s+", re.IGNORECASE)


# --------------------------------------------------------------------------- #
# words
# --------------------------------------------------------------------------- #


def no_computer_words(name: str, names: list[str]) -> str:
    if not names:
        return (f"No other computer is paired with this one, so coding work cannot start on {name}. "
                "Pair them in Settings › Connections › Your other computers.")
    return f"No paired computer is called {name}. Your paired computers: {', '.join(names)}."


def lost_token_words(name: str) -> str:
    return f"This computer lost its token for {name}. Remove {name} and pair the two computers again."


def older_words(name: str) -> str:
    return (f"{name} runs an older Iron Jarvis that cannot start coding work for another computer. "
            f"Update Iron Jarvis on {name}, then try again.")


def gone_words(name: str) -> str:
    return (f"{name} no longer knows this computer: the pairing was removed there. Remove it here and pair "
            "the two computers again.")


def local_only_words(name: str) -> str:
    return (f"This chat is Local only, and {name} is not on your own network, so nothing was asked of it. "
            "Start it from a chat that is not Local only, or on this PC.")


def no_folders_words(name: str) -> str:
    return (f"{name} has not switched on any folder for this computer. On {name}, open Settings › Connections "
            "› Your other computers, turn on “Start coding work here” for this computer and add the folders.")


def none_there_words(name: str, wanted: str, folders: list[dict[str, str]]) -> str:
    listed = ", ".join(f"{f['name']} ({f['where']})" for f in folders[:8])
    return f"{name} has not switched on a folder called {wanted} for this computer. The ones it has: {listed}."


def unpaired_words(name: str) -> str:
    return f"{name} is no longer paired with this computer, so nothing was started."


# The desk's own refusals at a task's start (``start_problem``).
def start_unpaired_words() -> str:
    return "The computer that asked for this work is no longer paired with this one, so it did not start."


def start_switch_off_words(caller: str) -> str:
    return f"“Start coding work here” is off for {caller}, so it did not start."


def start_folder_off_words(caller: str) -> str:
    return f"This folder is no longer one {caller} may start coding work in, so it did not start."


#: H-30: this computer's Emergency stop could not be read. Never read as off:
#: work sent from the phone to another computer would start unasked.
EMERGENCY_UNREADABLE = (
    "Iron Jarvis could not read whether Emergency stop is on, so nothing was asked of your other computer "
    "and nothing started. Try again."
)


def stop_problem(platform: Any) -> str:
    """THIS computer's Emergency stop (H-30), read live: 12-a's own refusal
    (``orchestrator.EMERGENCY_STOP_REFUSAL``: phone tasks cannot start) when
    it is on, :data:`EMERGENCY_UNREADABLE` when it cannot be read (no
    settings, or reading them fails: never taken as off), else "". Read
    right before the card and right before Start is sent. Never raises."""
    from ..agents.orchestrator import EMERGENCY_STOP_REFUSAL

    try:
        config = platform.config
        if config is None:
            return EMERGENCY_UNREADABLE
        on = config.autonomy_kill_switch
    except Exception:  # noqa: BLE001 — unreadable: refused, never off
        return EMERGENCY_UNREADABLE
    return EMERGENCY_STOP_REFUSAL if on is True else ""


def off_the_wire(text: Any, *paths: Any) -> str:
    """``text`` with every absolute path in it cut to its last two parts
    (``phone_code.where_words``): each of ``paths`` exactly (a folder whose
    path has spaces, either slash, any case), and any other absolute path.
    Every sentence the code door or an ending sends to the other computer,
    and every refusal or ending this computer tells its phone, goes through
    it; never a card (it quotes the user's exact words). Pure; linear.

    Review 2 of H-30: a known path followed by its separator goes on (a
    file or a folder inside it) and is cut whole with the rest of its path,
    which reached the phone before ("VR/Documents\\Clients\\Smith, John\\…");
    one that ends where it is named keeps the sentence after it as it is."""
    from .phone_code import where_words

    out = str(text or "")
    if not out:
        return out
    known: list[tuple[re.Pattern[str], str]] = []
    for raw in paths:
        path = str(raw or "").strip().rstrip("\\/")
        parts = [p for p in re.split(r"[\\/]+", path) if p]
        if len(parts) < 2:
            continue
        lead = r"[\\/]+" if path[:1] in "\\/" else ""
        exact = re.compile(lead + r"[\\/]+".join(re.escape(p) for p in parts) + _PATH_END, re.IGNORECASE)
        known.append((exact, where_words(path)))
    return _cut_paths(out, known)


def _cut_paths(text: str, known: "list[tuple[re.Pattern[str], str]] | None" = None) -> str:
    """Every absolute path in ``text`` cut to its last two parts, a path
    with spaces in it whole (H-30): after a path's first stretch, the words
    up to its own separator are its next part. A path that ends a sentence
    (".", ":", …) is not carried on into the next words; a comma or a
    semicolon is, when those words reach its separator and the part before
    is no file's name (review 2 of H-30, :data:`_GOES_ON_PAST`); each read
    before a closing mark (review 4, :data:`_CLOSERS`). ``known``:
    ``(exact pattern, its cut)`` of each known path, read first where one
    starts. Pure; linear (each pattern's next match is searched for again
    only once the cut has passed it)."""
    from .phone_code import where_words

    pats = [p for p, _short in (known or [])] + [_ABS_PATH]
    found = [p.search(text) for p in pats]
    out: list[str] = []
    at = 0
    while True:
        for i, p in enumerate(pats):
            m = found[i]
            if m is not None and m.start() < at:
                found[i] = p.search(text, at)
        hits = [(m.start(), i < len(pats) - 1, -(m.end() - m.start()), i) for i, m in enumerate(found)
                if m is not None]
        if not hits:
            break
        # The earliest; where a known path starts, it (the longest of them).
        start, is_known, _len, i = min(hits, key=lambda h: (h[0], not h[1], h[2]))
        end = found[i].end()  # type: ignore[union-attr]
        if is_known:
            tail = _PATH_TAIL.match(text, end)
            if tail is None:
                out.append(text[at:start])
                out.append(known[i][1])  # type: ignore[index]
                at = end
                continue
            end = tail.end()
        sep = "\\" if "\\" in text[start:end] else "/"
        while True:
            # Review 4 of H-30: read before a closing mark ("…\\shop'.").
            j = end
            while j > start + 1 and text[j - 1] in _CLOSERS:
                j -= 1
            last = text[j - 1:j]
            if last in _SENTENCE_END and (last not in _GOES_ON_PAST or _is_file(text, start, j - 1)):
                break
            more = _MORE[sep].match(text, end)
            if more is None or more.end() == end:
                break
            end = more.end()
        out.append(text[at:start])
        out.append(where_words(text[start:end]))
        at = end
    out.append(text[at:])
    return "".join(out)


def _is_file(text: str, start: int, end: int) -> bool:
    """Review 2 of H-30: is the last part of the path ``text[start:end]`` a
    file's name (:data:`_FILE_PART`)? Reads that part only. Pure."""
    sep = max(text.rfind("\\", start, end), text.rfind("/", start, end))
    return _FILE_PART.search(text, max(sep + 1, start), end) is not None


# --------------------------------------------------------------------------- #
# the paired computer, by the name the user said
# --------------------------------------------------------------------------- #


def clean_computer_name(raw: Any) -> str:
    """"the desk PC" → "desk"; quotes and a trailing dot off. A name that is
    only "PC" stays as it is. Pure."""
    text = " ".join(str(raw or "").split()).strip().strip("\"'“”‘’`").rstrip(".,").strip()
    text = _LEAD.sub("", text, count=1)
    trimmed = _TAIL.sub("", text, count=1).strip()
    return trimmed or text


def _store(platform: Any) -> Any:
    from ..peers.store import store_for

    return store_for(platform)


def find_peer(platform: Any, raw: Any) -> Any:
    """The pairing ``raw`` names (what this computer calls it, or what it
    calls itself), ignoring case; None when none does. BLOCKING."""
    want = clean_computer_name(raw).casefold()
    if not want:
        return None
    peers = _store(platform).list()
    for p in peers:
        if str(p.name or "").casefold() == want:
            return p
    for p in peers:
        if str(getattr(p, "their_name", "") or "").casefold() == want:
            return p
    return None


def peer_names(platform: Any) -> list[str]:
    """What this computer calls each paired computer. BLOCKING; never raises."""
    try:
        return [str(p.name) for p in _store(platform).list()]
    except Exception:  # noqa: BLE001
        return []


def peer_names_of(engine: Any) -> list[str]:
    """The paired computers' names, read from their table (the phone turn's
    arming has the engine only). BLOCKING; never raises ([])."""
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..peers.models import PeerRecord

        with session_scope(engine) as db:
            return [str(n) for n in db.exec(select(PeerRecord.name)).all() if str(n or "").strip()]
    except Exception:  # noqa: BLE001
        return []


def is_this_pc(platform: Any, raw: Any) -> bool:
    """Does ``raw`` name THIS computer ("this PC", "here", its own name)?
    BLOCKING; never raises."""
    said = " ".join(str(raw or "").split()).strip().strip("\"'“”‘’`").rstrip(".,").strip().casefold()
    want = clean_computer_name(raw).casefold()
    if not want or said in _THIS_PC or want in _THIS_PC:
        return True
    try:
        return want == str(_store(platform).this_name() or "").casefold()
    except Exception:  # noqa: BLE001
        return False


def split_on_computer(platform: Any, raw: Any) -> "tuple[str, Any] | None":
    """"shop on desk" → ("shop", the pairing called desk), trying each "on"
    from the right; None when no part after an "on" names a paired computer.
    BLOCKING; never raises."""
    text = " ".join(str(raw or "").split())
    try:
        for m in reversed(list(_ON.finditer(text))):
            folder, computer = text[:m.start()].strip(), text[m.end():].strip()
            if not folder or not computer:
                continue
            peer = find_peer(platform, computer)
            if peer is not None:
                return folder, peer
    except Exception:  # noqa: BLE001 — unreadable pairings: not another computer
        log.warning("the paired computers could not be read", exc_info=True)
    return None


def stays_on_network(peer: Any) -> bool:
    """Is the paired computer on the user's own network (``egress.private_host``
    of its stored address)? Pure; never raises (False)."""
    try:
        from ..providers.egress import private_host

        return bool(private_host(str(getattr(peer, "address", "") or "")))
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------- #
# asking the other computer
# --------------------------------------------------------------------------- #


def _detail(answer: dict[str, Any]) -> str:
    # An older or another build on that computer may still name a whole
    # path: it never reaches this computer's phone. H-33: masked first, as
    # every other line from that computer (``_theirs``), whatever its shape
    # (the link masks a string ``detail`` only).
    from ..detections.redact import mask

    return off_the_wire(" ".join(str(mask(str(answer.get("detail") or ""))).split()))[:400]


def _refusal(name: str, status: int, answer: dict[str, Any]) -> str:
    """The other computer's refusal, in words."""
    from ..peers.door import UNKNOWN_TOKEN

    said = _detail(answer)
    if status == 401 and said == UNKNOWN_TOKEN:
        return gone_words(name)
    if status in (401, 404, 405):
        # An Iron Jarvis before 12-c has no such door: its install guard
        # answers 401, or the path is not there.
        return older_words(name)
    if said:
        return f"{name} said: {said}"
    return f"{name} turned it away (it answered {status})."


def _clean_folders(answer: dict[str, Any]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    raw = answer.get("folders") if isinstance(answer, dict) else None
    for f in raw if isinstance(raw, list) else []:
        if not isinstance(f, dict):
            continue
        fid = str(f.get("id") or "")[:40]
        name = " ".join(str(f.get("name") or "").split())[:120]
        where = " ".join(str(f.get("where") or "").split())[:200]
        if fid and name and re.fullmatch(r"[0-9a-f]{8,40}", fid):
            out.append({"id": fid, "name": name, "where": where or name})
        if len(out) >= FOLDERS_READ:
            break
    return out


async def _token(platform: Any, peer: Any) -> str:
    try:
        return str(await asyncio.to_thread(_store(platform).out_token, peer) or "")
    except Exception:  # noqa: BLE001
        return ""


async def read_folders(platform: Any, peer: Any) -> tuple[list[dict[str, str]], str]:
    """``(folders, "")`` — the folders the other computer switched on for
    this one — or ``([], why)`` in words."""
    from ..peers import link as L

    token = await _token(platform, peer)
    if not token:
        return [], lost_token_words(peer.name)
    try:
        status, answer = await L.code_folders(peer.address, token)
    except L.LinkFailed as exc:
        return [], exc.words
    if status != 200:
        return [], _refusal(peer.name, status, answer)
    folders = _clean_folders(answer)
    if not folders:
        return [], no_folders_words(peer.name)
    return folders, ""


def match_folders(folders: list[dict[str, str]], raw: Any) -> list[dict[str, str]]:
    """The folders ``raw`` names: by name, by the last part of its path, or
    by its last two parts, ignoring case. Pure."""
    from .phone_code import clean_folder_name

    want = clean_folder_name(raw).replace("\\", "/").casefold()
    if not want:
        return []
    out = []
    for f in folders:
        where = f["where"].casefold()
        if f["name"].casefold() == want or where == want or where.rsplit("/", 1)[-1] == want:
            out.append(f)
    return out


# --------------------------------------------------------------------------- #
# the card, the pick, Start (the asking computer)
# --------------------------------------------------------------------------- #


def _norm_when(when: Any) -> str:
    from .phone_code import WHEN_NOW, WHEN_TONIGHT

    return WHEN_TONIGHT if str(when or "").strip().lower() == WHEN_TONIGHT else WHEN_NOW


def question_words(name: str, computer: str, when: str) -> str:
    from .phone_code import WHEN_TONIGHT

    return (f"Queue coding work in {name} on {computer} for tonight?" if when == WHEN_TONIGHT
            else f"Start coding work in {name} on {computer} now?")


async def propose(platform: Any, who: Any, computer: Any, folder: Any, words: str, when: str = "now") -> Any:
    """The card for coding work on the paired computer ``computer``, a
    numbered pick of its folders, or the refusal in words. Nothing is kept
    on the other computer: it only answers what it would do."""
    from . import phone_code as PC

    when = _norm_when(when)
    text = " ".join(str(words or "").split())
    if not text:
        return PC.Card(ok=False, words=PC.NO_WORDS)
    if len(text) > PC.MAX_PHONE_WORDS:
        return PC.Card(ok=False, words=PC.TOO_LONG)
    # H-30: Emergency stop here holds it before the other computer is asked
    # anything (and again right before the card, :func:`_card`).
    stopped = stop_problem(platform)
    if stopped:
        return PC.Card(ok=False, words=stopped)
    if who.store is None:
        return PC.Card(ok=False, words=PC.NOT_ON_PHONE)
    peer = await asyncio.to_thread(find_peer, platform, computer)
    if peer is None:
        names = await asyncio.to_thread(peer_names, platform)
        return PC.Card(ok=False, words=no_computer_words(clean_computer_name(computer) or "that computer", names))
    if who.local_only and not stays_on_network(peer):
        return PC.Card(ok=False, words=local_only_words(peer.name))
    folders, why = await read_folders(platform, peer)
    if why:
        return PC.Card(ok=False, words=why, computer=said_by(peer.name, why))
    matches = match_folders(folders, folder)
    if not matches:
        wanted = PC.clean_folder_name(folder) or "that"
        return PC.Card(ok=False, words=none_there_words(peer.name, wanted, folders))
    if len(matches) > 1:
        return await _ask_which(who, peer, matches, text, when)
    return await _card(platform, who, peer, matches[0], text, when)


async def _ask_which(who: Any, peer: Any, matches: list[dict[str, str]], text: str, when: str) -> Any:
    """Two folders of one name there: always a numbered pick."""
    from . import phone_code as PC

    options = [f"{m['name']} ({m['where']})" for m in matches]
    await asyncio.to_thread(who.store.expire_kind, PC.CODE_FOLDER_KIND, who.channel, who.sender_id)
    rec = await asyncio.to_thread(
        who.store.register, PC.CODE_FOLDER_KIND,
        PC._ref(peer=str(peer.id), computer=str(peer.name), folders=matches, words=text, when=when),  # noqa: SLF001
        f"Which {matches[0]['name']} folder on {peer.name}?", options, who.channel, who.sender_id, who.thread_id,
    )
    if rec is None:
        return PC.Card(ok=False, words="The question could not be kept. Try again.")
    listing = "\n".join(f"{i}. {o}" for i, o in enumerate(options, 1))
    return PC.Card(ok=True, words=f"More than one folder on {peer.name} is called {matches[0]['name']}. "
                   f"Which one?\n{listing}", prompt_id=rec.id, kind=PC.CODE_FOLDER_KIND, options=options,
                   hint=PC.answer_hint(PC.CODE_FOLDER_KIND))


async def _card(platform: Any, who: Any, peer: Any, folder: dict[str, str], text: str, when: str) -> Any:
    """The other computer's own card for ONE of its folders (every check runs
    there), said "On desk: …"; then the ``code_start`` prompt."""
    from ..peers import link as L
    from . import phone_code as PC

    token = await _token(platform, peer)
    if not token:
        return PC.Card(ok=False, words=lost_token_words(peer.name))
    try:
        status, answer = await L.code(peer.address, token, {
            "protocol": L.PROTOCOL, "check": True, "folder": folder["id"], "words": text, "when": when,
            "local_only": who.local_only is True,
        })
    except L.LinkFailed as exc:
        return PC.Card(ok=False, words=exc.words)
    if status != 200:
        why = _refusal(peer.name, status, answer)
        return PC.Card(ok=False, words=why, computer=said_by(peer.name, why))
    from ..detections.redact import mask

    card = str(mask(str(answer.get("card") or "")))[:CARD_CHARS].strip()
    if not card:
        return PC.Card(ok=False, words=older_words(peer.name))
    # H-30: the card's own sentences are cut like every other word from that
    # computer; the user's exact words after "What it will do:" are kept.
    head, sep, quoted = card.rpartition(CARD_WORDS_LEAD)
    # H-33: the white space folded first, as every other caller does, so a
    # path whose name holds two spaces, a tab or a line break is cut whole.
    card = (f"{off_the_wire(' '.join(head.split()))}{sep}{quoted}" if sep
            else off_the_wire(" ".join(card.split())))
    # H-30: read again RIGHT BEFORE the card (the other computer's answer
    # took time): turned on meanwhile, no card is kept or shown.
    stopped = stop_problem(platform)
    if stopped:
        return PC.Card(ok=False, words=stopped)
    await asyncio.to_thread(PC._close_open_cards, who)  # noqa: SLF001 — one card to answer
    rec = await asyncio.to_thread(
        who.store.register, PC.CODE_START_KIND,
        PC._ref(peer=str(peer.id), computer=str(peer.name), folder=folder["id"], name=folder["name"],  # noqa: SLF001
                where=folder["where"], words=text, when=when),
        question_words(folder["name"], peer.name, when), PC.START_OPTIONS, who.channel, who.sender_id,
        who.thread_id,
    )
    if rec is None:
        return PC.Card(ok=False, words="The question could not be kept, so nothing will start. Try again.")
    return PC.Card(ok=True, words=f"On {peer.name}: {card}", prompt_id=rec.id, kind=PC.CODE_START_KIND,
                   options=list(PC.START_OPTIONS), hint=PC.answer_hint(PC.CODE_START_KIND),
                   computer=str(peer.name))


def is_remote_ref(ref: dict[str, Any]) -> bool:
    return bool(str(ref.get("peer") or "").strip())


async def after_pick(platform: Any, who: Any, prompt: Any, answer: str) -> Any:
    """The folder picked on the other computer: its card, read again there."""
    from . import phone_code as PC

    # Review 1 of H-30: Emergency stop here holds the pick before the other
    # computer is asked anything (its folders, the card's check).
    stopped = stop_problem(platform)
    if stopped:
        return PC.Card(ok=False, words=stopped)
    ref = PC.read_ref(prompt)
    picks = [f for f in (ref.get("folders") or []) if isinstance(f, dict)]
    try:
        from ..comm.prompts import prompt_options

        idx = prompt_options(prompt).index(answer)
    except ValueError:
        return PC.Card(ok=False, words="Reply with the number of the folder.")
    if not 0 <= idx < len(picks):
        return PC.Card(ok=False, words="Reply with the number of the folder.")
    peer = await asyncio.to_thread(lambda: _store(platform).get_by_id(str(ref.get("peer") or "")))
    if peer is None:
        return PC.Card(ok=False, words=unpaired_words(str(ref.get("computer") or "That computer")))
    folders, why = await read_folders(platform, peer)
    if why:
        return PC.Card(ok=False, words=why, computer=said_by(peer.name, why))
    picked = next((f for f in folders if f["id"] == str(picks[idx].get("id") or "")), None)
    if picked is None:
        return PC.Card(ok=False, words=none_there_words(peer.name, str(picks[idx].get("name") or "that"), folders))
    return await _card(platform, who, peer, picked, " ".join(str(ref.get("words") or "").split()),
                       _norm_when(ref.get("when")))


#: How long the asking side keeps a row that ended or was refused (the other
#: computer keeps an ending for as long: ``task_door.REPLY_OWED_FOR_S``).
ROWS_KEPT_S = 7 * 24 * 3600


def _keep(engine: Any, **fields: Any) -> str:
    """Keep the asking side's row BEFORE anything is sent; in the same
    write, the rows that ended or were refused more than seven days ago go.
    A row still sending or sent stays (its ending may still come). BLOCKING."""
    from sqlalchemy import delete

    from ..core.db import session_scope
    from ..core.ids import utcnow
    from ..peers.models import PeerCodeRecord

    with session_scope(engine) as db:
        db.exec(
            delete(PeerCodeRecord)  # type: ignore[call-overload]
            .where(PeerCodeRecord.state.in_((ENDED, REFUSED)),  # type: ignore[attr-defined]
                   PeerCodeRecord.updated_at < utcnow() - timedelta(seconds=ROWS_KEPT_S))
        )
        row = PeerCodeRecord(**fields)
        db.add(row)
        db.commit()
        return str(row.id)


def _set_state(engine: Any, row_id: str, state: str, their_id: str = "", taken: str = "") -> None:
    """``sending`` → ``sent`` / ``refused``, never over an ending that came
    home already. ``taken`` (H-30): how the other computer said it took the
    work ("started" or "queued"), kept in the row's ``report_json`` for the
    phone's list, merged into it as it is NOW (review 2 of H-33: never over
    an Emergency stop mark written in the same instant). BLOCKING."""
    from sqlalchemy import update

    from ..core.db import session_scope
    from ..core.ids import utcnow
    from ..peers.models import PeerCodeRecord

    def values() -> dict[str, Any]:
        out: dict[str, Any] = {"state": state, "updated_at": utcnow()}
        if their_id:
            out["their_id"] = their_id[:80]
        return out

    if taken:
        # Review 2 of H-33: merged into the report as it is NOW (a guarded
        # write, tried again when another write landed between), so an
        # Emergency stop mark written in the same instant is never lost.
        for _try in range(8):
            with session_scope(engine) as db:
                row = db.get(PeerCodeRecord, row_id)
                if row is None or row.state != SENDING:
                    return
                old = row.report_json
                report = _report(row)
                report["taken"] = taken
                done = db.exec(
                    update(PeerCodeRecord)  # type: ignore[call-overload]
                    .where(PeerCodeRecord.id == row_id, PeerCodeRecord.state == SENDING,
                           PeerCodeRecord.report_json == old)
                    .values(**values(), report_json=json.dumps(report))
                )
                db.commit()
                if getattr(done, "rowcount", 1):
                    return
        log.warning("how the other computer took the work could not be kept on %s", row_id)
    with session_scope(engine) as db:
        db.exec(
            update(PeerCodeRecord)  # type: ignore[call-overload]
            .where(PeerCodeRecord.id == row_id, PeerCodeRecord.state == SENDING)
            .values(**values())
        )
        db.commit()


def _theirs(raw: Any, cap: int) -> str:
    """Words the other computer sent, masked and cut (H-30). Pure."""
    from ..detections.redact import mask

    return off_the_wire(" ".join(str(mask(str(raw or ""))).split()))[:cap].strip()


def _mark_said(who: Any, name: str) -> None:
    """Note on the asking sender that the reply carries ``name``'s words, so
    the door keeps that line as ``name``'s (``peer_said_extra``)."""
    if name and who is not None:
        try:
            who.said_by = str(name)
        except Exception:  # noqa: BLE001 — a label only
            pass


async def start(platform: Any, who: Any, prompt: Any) -> tuple[str, str]:
    """Start: the pairing and Local only again, then the room the ending
    comes home through, the row, and ONE request to the other computer, which
    runs every check again and keeps ONE task with exactly the card's words.
    ``(the reply, "started" | "queued" | "refused" | "unknown")``. Never raises."""
    from ..peers import link as L
    from . import phone_code as PC

    try:
        ref = PC.read_ref(prompt)
        computer = str(ref.get("computer") or "that computer")
        name = str(ref.get("name") or "the folder")
        words = " ".join(str(ref.get("words") or "").split())
        when = _norm_when(ref.get("when"))
        # H-30: Emergency stop here (12-a's rule: phone tasks cannot start),
        # read before anything is opened, kept or sent, and again right
        # before the request goes.
        stopped = stop_problem(platform)
        if stopped:
            return f"Nothing was started: {stopped}", "refused"
        peer = await asyncio.to_thread(lambda: _store(platform).get_by_id(str(ref.get("peer") or "")))
        if peer is None:
            return unpaired_words(computer), "refused"
        computer = str(peer.name)
        if who.local_only and not stays_on_network(peer):
            return f"Nothing was started: {local_only_words(computer)}", "refused"
        token = await _token(platform, peer)
        if not token:
            return f"Nothing was started: {lost_token_words(computer)}", "refused"
        from ..agents.hand_over import no_answer_way_words
        from ..agents.remote import RemoteAgentRegistry, open_handoff_room

        record = await asyncio.to_thread(RemoteAgentRegistry(platform.engine).get, computer)
        room = await open_handoff_room(platform, record, f"Coding work in {name}: {words}") \
            if record is not None else {}
        kwargs = dict(room.get("kwargs") or {})
        if not room or not kwargs.get("reply_token"):
            return f"Nothing was started: {no_answer_way_words(computer)}", "refused"
        report = {"channel": who.channel, "sender_id": str(who.sender_id), "thread_id": who.thread_id,
                  "reply_to": str(who.reply_to or who.sender_id), "name": name}
        # The row is kept BEFORE anything goes: an ending that comes home
        # fast finds it by its room.
        row_id = await asyncio.to_thread(
            _keep, platform.engine, peer_id=str(peer.id), peer_name=computer, room_id=str(room["room_id"]),
            folder_name=name, folder_where=str(ref.get("where") or ""), words=words, when=when,
            report_json=json.dumps(report), local_only=who.local_only is True,
        )
        body = {
            "protocol": L.PROTOCOL, "folder": str(ref.get("folder") or ""), "words": words, "when": when,
            "local_only": who.local_only is True,
            "conversation_id": kwargs.get("conversation_id", ""), "reply_to": kwargs.get("reply_to", ""),
            "reply_token": kwargs.get("reply_token", ""),
        }
        stopped = stop_problem(platform)
        if stopped:
            await asyncio.to_thread(_set_state, platform.engine, row_id, REFUSED)
            return f"Nothing was started: {stopped}", "refused"
        try:
            status, answer = await L.code(peer.address, token, body)
        except L.LinkFailed as exc:
            # It may have taken it before the answer was lost: the row stays
            # "sending", so an ending that does come home is still told.
            return (f"{computer} did not answer, so I cannot tell whether it started: {exc.words} "
                    "If it did, I'll tell you how it ends."), "unknown"
        if status // 100 != 2:
            await asyncio.to_thread(_set_state, platform.engine, row_id, REFUSED)
            why = _refusal(computer, status, answer)
            _mark_said(who, said_by(computer, why))
            return f"Nothing was started: {why}", "refused"
        said = str(answer.get("started") or "")
        await asyncio.to_thread(_set_state, platform.engine, row_id, SENT, str(answer.get("id") or ""),
                                "queued" if said == "queued" else "started" if said == "started" else "")
        # H-30: that computer's wait and window words are masked and cut here
        # like its card and its ending, and kept as its words.
        wait = _theirs(answer.get("wait"), 300)
        where = f"{name} on {computer}"
        if when == PC.WHEN_TONIGHT:
            window = _theirs(answer.get("window"), 120)
            if window:
                _mark_said(who, computer)
            return (f"→ Queued for tonight in {where}" + (f": it starts {window}." if window else ".")
                    + " I'll tell you how it ends."), "queued"
        if said == "queued" and wait:
            _mark_said(who, computer)
            return f"→ Queued in {where}. {wait} I'll tell you how it ends.", "queued"
        return f"→ Starting coding work in {where}. I'll tell you how it ends.", "started"
    except Exception:  # noqa: BLE001 — the phone hears it, the log keeps why
        log.warning("coding work on another computer could not be started", exc_info=True)
        return "Nothing was started: Iron Jarvis could not keep the task. Try again.", "refused"


# --------------------------------------------------------------------------- #
# the ending comes home (the asking computer)
# --------------------------------------------------------------------------- #


def _claim_ended(engine: Any, room_id: str, name: str, outcome: str) -> "dict[str, Any] | None":
    """THE ONE NOTICE: the row of ``room_id`` from the computer ``name``
    moves to "ended" in ONE guarded update (only from sending / sent); the
    caller that moved it tells the phone. BLOCKING."""
    from sqlalchemy import update
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.ids import utcnow
    from ..peers.models import PeerCodeRecord

    if not room_id or not name:
        return None
    now = utcnow()
    with session_scope(engine) as db:
        res = db.exec(
            update(PeerCodeRecord)  # type: ignore[call-overload]
            .where(PeerCodeRecord.room_id == room_id, PeerCodeRecord.peer_name == name,
                   PeerCodeRecord.state.in_((SENDING, SENT)))  # type: ignore[attr-defined]
            .values(state=ENDED, outcome=str(outcome or "")[:40], ended_at=now, updated_at=now)
        )
        db.commit()
        if not getattr(res, "rowcount", 0):
            return None
        row = db.exec(select(PeerCodeRecord).where(PeerCodeRecord.room_id == room_id)).first()
        if row is None:
            return None
        try:
            report = json.loads(row.report_json or "{}")
        except (TypeError, ValueError):
            report = {}
        return {"id": row.id, "report": report if isinstance(report, dict) else {}}


def peer_line_extra(name: str) -> dict[str, str]:
    """The phone chat line's attribution for words the paired computer
    ``name`` sent (``remote_inbound``'s own ``panelWho``/``panelKind``). Pure."""
    return {"panelWho": f"remote:{name}", "panelKind": "done"}


def peer_said_extra(name: str) -> "dict[str, str] | None":
    """H-30: the phone chat line's attribution for a line that carries words
    the paired computer ``name`` sent before the ending (its card, its
    refusal, its wait or window): ``panelWho`` ``remote:<name>`` as the
    ending's (:func:`peer_line_extra`), with no kind label. None for this
    computer's own words. Pure."""
    return {"panelWho": f"remote:{name}", "panelKind": "message"} if name else None


def said_by(name: str, words: str) -> str:
    """``name`` when ``words`` quote that computer's refusal ("desk said:
    …", :func:`_refusal`), else "". Pure."""
    return str(name) if name and str(words or "").startswith(f"{name} said: ") else ""


async def ending_came_home(d: Any, room_id: str, name: str, message: str, ending: Any) -> bool:
    """The answer to coding work this computer sent ``name`` came home
    (``remote_inbound``, after the room's own checks and its repeat guard):
    told to the phone chat that pressed Start, once. True when the room was
    one of this feature's. Never raises."""
    try:
        outcome = str((ending or {}).get("outcome") or "") if isinstance(ending, dict) else ""
        claimed = await asyncio.to_thread(_claim_ended, d.platform.engine, room_id, name, outcome)
        if claimed is None:
            return False
        from ..detections.redact import mask
        from . import phone_code as PC

        said = off_the_wire(" ".join(str(mask(str(message or ""))).split()))[:ENDING_CHARS]
        report = {str(k): str(v) for k, v in claimed["report"].items()}
        # The words are THAT computer's (its notes and its model's reasons
        # among them): the phone chat keeps them as its line, the way the
        # room's own phone line is kept (``remote_inbound``), so the next
        # turn reads them labelled and fenced, never as Iron Jarvis's own.
        await asyncio.to_thread(
            PC.tell_report, report, f"On {name}: {said}", notifier=getattr(d.platform, "notifier", None),
            thread_store=getattr(d, "comm_thread_store", None), extra=peer_line_extra(name),
        )
        return True
    except Exception:  # noqa: BLE001 — the room keeps the line
        log.warning("the ending of coding work on %s could not be told", name, exc_info=True)
        return False


# --------------------------------------------------------------------------- #
# H-30: the phone's list, stop and carry-on (the asking computer)
# --------------------------------------------------------------------------- #

#: A row of the phone's list that is work sent to another computer is kept
#: (``phone_code.remember``) as this prefix and the row's id.
LIST_ID_PREFIX = "peer:"
#: The clock a row's age is read by (a seam: tests move it).
CLOCK = None  # set below: ``core.ids.utcnow``
#: At most this much of the words on one row of the list.
ROW_WORDS_CHARS = 120
#: Said under a list that holds work on another computer.
REMOTE_HOW = (
    "Work on another of your computers can be stopped from here, not carried on: send it more with "
    "/code <folder> on <computer>: <what to do>."
)
_ENDED_HEAD = {"done": "Done", "needs_you": "Needs you", "failed": "Failed", "stopped": "Stopped"}


def _clock() -> Any:
    from ..core.ids import utcnow

    return (CLOCK or utcnow)()


def _aware(when: Any) -> Any:
    from datetime import timezone

    if when is None:
        return None
    return when if when.tzinfo is not None else when.replace(tzinfo=timezone.utc)


def _mine(report: dict[str, Any], who: Any) -> bool:
    return (str(report.get("channel") or "") == str(who.channel) and bool(who.sender_id)
            and str(report.get("sender_id") or "") == str(who.sender_id))


def rows_of(engine: Any, who: Any) -> list[dict[str, Any]]:
    """The work THIS sender sent to another computer from the phone (this
    destination, this sender: as the row's ``report_json`` names them),
    oldest first: every row not ended, and the ones that ended or were never
    confirmed today (the night shift's clock, as 12-b's list). A refused
    Start started nothing and is not listed. BLOCKING; never raises ([])."""
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..peers.models import PeerCodeRecord
        from . import night as N
        from .phone_code import _today

        now = N.now_local()
        with session_scope(engine) as db:
            rows = db.exec(
                select(PeerCodeRecord)
                .where(PeerCodeRecord.state.in_((SENDING, SENT, ENDED)))  # type: ignore[attr-defined]
                .order_by(PeerCodeRecord.created_at)  # type: ignore[arg-type]
            ).all()
            out = []
            for r in rows:
                report = _report(r)
                if not _mine(report, who):
                    continue
                row = {
                    "id": str(r.id), "peer_id": str(r.peer_id), "computer": str(r.peer_name),
                    "room_id": str(r.room_id), "folder": str(r.folder_name), "words": str(r.words),
                    "when": str(r.when), "local_only": bool(r.local_only), "state": str(r.state),
                    "their_id": str(r.their_id), "outcome": str(r.outcome), "taken": str(report.get("taken") or ""),
                    "created_at": _aware(r.created_at).isoformat() if r.created_at else "",
                    "updated_at": _aware(r.updated_at),
                }
                if r.state == ENDED and not _today(row, now):
                    continue
                out.append(row)
            return out
    except Exception:  # noqa: BLE001 — the list stands without them
        log.warning("the coding work sent to other computers could not be read", exc_info=True)
        return []


def row_of(engine: Any, who: Any, row_id: str) -> "dict[str, Any] | None":
    """The sender's own row ``row_id``, read again (None when it is not
    theirs, was refused or is gone). BLOCKING."""
    return next((r for r in rows_of(engine, who) if r["id"] == str(row_id or "")), None)


def _outcome_words(outcome: str) -> str:
    return _ENDED_HEAD.get(str(outcome or ""), "Ended")


def row_line(row: dict[str, Any]) -> str:
    """One row of the phone's list for work on another computer: how it
    stands as that computer last said, by that computer's name and the
    folder's, the words (masked and short; a Local only one's left out), and
    how old that reading is. Reads :data:`CLOCK`."""
    from ..detections.redact import mask
    from ..providers.forecast import age_words
    from .night_morning import LOCAL_ONLY_LINE

    computer, folder = row["computer"] or "that computer", row["folder"] or "the folder"
    age = age_words(row.get("updated_at"), _clock()) or "a while ago"
    if row.get("local_only"):
        words = LOCAL_ONLY_LINE
    else:
        words = " ".join(str(mask(row.get("words") or "")).split())
        if len(words) > ROW_WORDS_CHARS:
            words = words[: ROW_WORDS_CHARS - 1].rstrip() + "…"
    state = row["state"]
    if state == ENDED:
        head, heard = _outcome_words(row.get("outcome")), f"Last heard from {computer} {age}, when it ended"
    elif state == SENDING:
        head, heard = "Not confirmed", f"Sent {age}; {computer} did not answer, so whether it started is not known"
    elif row.get("when") == "tonight":
        head, heard = "Queued for tonight", f"Last heard from {computer} {age}, when it queued it"
    elif row.get("taken") == "queued":
        head, heard = "Waiting to start", f"Last heard from {computer} {age}, when it queued it"
    elif row.get("taken") == "started":
        head, heard = "Started", f"Last heard from {computer} {age}, when it started it"
    else:
        head, heard = "Sent", f"Last heard from {computer} {age}, when it took it"
    return f"{head} on {computer}, in {folder}: {words.rstrip('.')}. {heard}."


def carry_words(computer: str, folder: str) -> str:
    """Steering work on another computer from the phone is not built: said
    exactly, with the one way that works (H-30)."""
    return (f"Carrying on coding work that runs on {computer} is not built from the phone yet, so nothing was "
            f"started. To give it more to do, send new work there: /code {folder} on {computer}: <what to do>.")


def stop_older_words(name: str) -> str:
    return (f"{name} runs an older Iron Jarvis that cannot stop coding work from your phone. Stop it on {name}, "
            "in Coding sessions › Tonight.")


#: H-33: what one stop sent to another computer came to (:func:`_stop_answer`).
#: Only the first four are an answer that work there is not going on.
STOP_KINDS_CONFIRMED = ("stopped", "stopping", "ended", "none")


async def _stop_answer(platform: Any, row: dict[str, Any]) -> tuple[str, str, str]:
    """ONE stop for a row of work this computer sent to another computer:
    through that computer's own code door (``POST /peer/v1/code`` with
    ``stop``), which stops ONLY work this computer started there (the
    Tonight list's own Cancel). ``(kind, words, said)``: ``kind`` one of
    :data:`STOP_KINDS_CONFIRMED` (that computer answered), or ``ended_here``
    (it ended before; nobody was asked), ``unpaired``, ``no_token``,
    ``no_answer`` (asked, no answer in time: cannot tell), ``unreached``,
    ``older``, ``refused`` (it answered no) or ``error``; ``words`` the
    phone's reply; ``said`` the line that quotes that computer, else "".
    The phone's ``stop N`` (:func:`stop_row`) and Emergency stop
    (:func:`ask_to_stop`) both send it. Never raises."""
    from ..peers import link as L

    computer, folder = row["computer"] or "That computer", row["folder"] or "the folder"
    try:
        if row["state"] == ENDED:
            return "ended_here", (f"The coding work in {folder} on {computer} has already ended "
                                  f"({_outcome_words(row.get('outcome')).lower()}), so there is nothing to stop."), ""
        peer = await asyncio.to_thread(lambda: _store(platform).get_by_id(str(row.get("peer_id") or "")))
        if peer is None:
            return "unpaired", (f"{computer} is no longer paired with this computer, so nothing could be stopped "
                                "there."), ""
        computer = str(peer.name)
        token = await _token(platform, peer)
        if not token:
            return "no_token", f"Nothing was stopped: {lost_token_words(computer)}", ""
        body = {"protocol": L.PROTOCOL, "stop": str(row.get("their_id") or ""),
                "conversation_id": str(row.get("room_id") or "")}
        try:
            status, answer = await L.code(peer.address, token, body)
        except L.LinkFailed as exc:
            if getattr(exc, "timed_out", False):
                return "no_answer", f"{computer} did not answer, so I cannot tell whether it stopped: {exc.words}", ""
            return "unreached", f"{computer} could not be reached, so nothing was stopped: {exc.words}", ""
        if status == 400:
            return "older", stop_older_words(computer), ""
        if status // 100 != 2:
            why = _refusal(computer, status, answer)
            return "refused", f"Nothing was stopped: {why}", said_by(computer, why)
        how = str(answer.get("stopped") or "")
        if how == "queued":
            return "stopped", f"→ Stopped: {computer} says the coding work in {folder} will not start.", ""
        if how == "running":
            return "stopping", (f"→ {computer} is stopping the coding work in {folder}. Its branch there keeps what "
                                "it did so far; nothing is merged."), ""
        if how == "ended":
            state = _outcome_words(_OUTCOME.get(str(answer.get("state") or ""), "")).lower()
            return "ended", (f"The coding work in {folder} on {computer} had already ended there ({state}), so "
                             "nothing was stopped."), ""
        return "none", f"{computer} has no such coding work from this computer, so nothing was stopped there.", ""
    except Exception:  # noqa: BLE001 — the phone hears it, the log keeps why
        log.warning("coding work on another computer could not be stopped", exc_info=True)
        return "error", "Nothing was stopped: Iron Jarvis could not reach that work. Try again.", ""


async def stop_row(platform: Any, who: Any, row: dict[str, Any]) -> tuple[str, str]:
    """"stop 1" for work on another computer (:func:`_stop_answer`). The
    words say truly whether it stopped, whether that computer answered, or
    that it could not be reached. ``(reply, "stopped" | "refused")``.
    Never raises."""
    kind, words, said = await _stop_answer(platform, row)
    if said:
        _mark_said(who, said)
    return words, ("stopped" if kind in ("stopped", "stopping") else "refused")


# --------------------------------------------------------------------------- #
# H-33: Emergency stop here reaches the work this computer sent
# --------------------------------------------------------------------------- #

#: At most this many rows are asked to stop when Emergency stop is turned on
#: (the NEWEST first, review 2 of H-33: rows whose ending never came home
#: pile up, and the newest work is the likeliest to be going on; each
#: computer is asked about its own one at a time). Every open row not asked
#: is counted in its computer's line as not asked (:data:`ESTOP_NOT_ASKED`).
STOP_ROWS_MAX = 50
#: At most this many computers are asked at once.
STOP_AT_ONCE = 4
#: A stop still "asking" this long after Emergency stop was turned on (this
#: computer restarted while it asked) reads as no answer.
STOP_ASKING_S = 120
#: At most this many marked rows are read for the lines (a turn-on marks at
#: most :data:`STOP_ROWS_MAX` and forgets every earlier mark first).
STOP_MARKS_READ = 2000
#: After one of these, that computer is not asked about its other rows: it
#: could not be asked (each row gets the same answer).
_STOP_SAME_FOR_ALL = ("unpaired", "no_token", "no_answer", "unreached", "older")

#: The words Emergency stop's surfaces say for each computer that holds work
#: this computer sent (:func:`stop_answers`; ``{computer}``, ``{what}``).
ESTOP_ASKING = "Asking {computer} to stop the coding work this computer sent it…"
ESTOP_STOPPED = "{computer} stopped {what}, so it will not start there."
ESTOP_STOPPING = (
    "{computer} is stopping {what}; what already ran keeps its own branch there, and nothing is merged."
)
ESTOP_NOTHING_LEFT = "{computer} answered that {what} had already ended there."
#: The answer "none": that computer has no such coding work from this one.
ESTOP_NOT_THERE = "{computer} answered that it does not have {what}."
#: The answer "none" for a row whose Start was still on its way when it was
#: asked (still "sending" here, review 1 of H-33): that computer may not have
#: it YET, so it is never counted as not going on there.
NOT_YET = "not_yet"
ESTOP_NOT_YET = (
    "{computer} answered that it does not have {what} yet. If it was still on its way, it may start there."
)
_ESTOP_STOP_THERE = (
    " To stop it, open Iron Jarvis on {computer}: Coding sessions › Tonight, or turn on Emergency stop there."
)
_ESTOP_HOW = " It may still be running there." + _ESTOP_STOP_THERE
ESTOP_NO_ANSWER = "{computer} did not answer, so Iron Jarvis cannot tell whether {what} stopped." + _ESTOP_HOW
ESTOP_UNREACHED = (
    "{computer} could not be reached, so {what} was not stopped. It may still be running there, or start when "
    "{computer} is back. To stop it, open Iron Jarvis on {computer}: Coding sessions › Tonight, or turn on "
    "Emergency stop there."
)
ESTOP_REFUSED = "{computer} did not stop {what}: {why}" + _ESTOP_HOW
#: Review 2 of H-33: open rows Emergency stop did not ask about (beyond the
#: newest :data:`STOP_ROWS_MAX`, ``{most}``), counted in that computer's line,
#: never as stopped. A computer none of whose rows were asked about still
#: gets its line (state "not_asked").
NOT_ASKED = "not_asked"
ESTOP_NOT_ASKED = (
    "Iron Jarvis did not ask {computer} to stop {what} (it asks about the newest {most} only), so it may still "
    "be running there."
)
#: The asking line when some of that computer's rows were not asked about.
ESTOP_ASKING_SOME = "Asking {computer} to stop {what}…"


def _what(count: int, of: int) -> str:
    if count >= of:
        return "the coding work this computer sent it"
    return f"{count} of the {of} coding tasks this computer sent it"


def _open_rows(engine: Any, limit: "int | None" = None) -> list[dict[str, Any]]:
    """Every row of work this computer sent to another computer that has not
    ended here (sending or sent), whoever sent it, the NEWEST first, at most
    ``limit`` (:data:`STOP_ROWS_MAX`, read now). BLOCKING."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..peers.models import PeerCodeRecord

    with session_scope(engine) as db:
        rows = db.exec(
            select(PeerCodeRecord)
            .where(PeerCodeRecord.state.in_((SENDING, SENT)))  # type: ignore[attr-defined]
            .order_by(PeerCodeRecord.created_at.desc())  # type: ignore[attr-defined]
            .limit(STOP_ROWS_MAX if limit is None else limit)
        ).all()
        return [{
            "id": str(r.id), "peer_id": str(r.peer_id), "computer": str(r.peer_name), "room_id": str(r.room_id),
            "folder": str(r.folder_name), "state": str(r.state), "their_id": str(r.their_id),
            "outcome": str(r.outcome),
        } for r in rows]


#: Emergency stop's marks belong to ONE turn-on: a turn-on's marking and a
#: turn-off's forgetting (each on a worker thread) never interleave.
_STOP_LOCK = threading.Lock()


def _mark_stop(engine: Any, row_id: str, mark: "dict[str, Any] | None", *, only_sweep: str = "") -> None:
    """Keep what Emergency stop's stop came to on the row (``report_json``'s
    ``estop``; ``None`` takes it away), merged into the row's report as it is
    NOW (a guarded write, tried again when another write landed between:
    ``taken`` and the like are never lost). With ``only_sweep``, written only
    while the row still carries that turn-on's mark: an answer that lands
    after the switch went off (or after a newer turn-on) is not kept.
    BLOCKING."""
    from sqlalchemy import update

    from ..core.db import session_scope
    from ..peers.models import PeerCodeRecord

    for _try in range(8):
        with session_scope(engine) as db:
            row = db.get(PeerCodeRecord, str(row_id))
            if row is None:
                return
            old = row.report_json
            report = _report(row)
            if only_sweep:
                now = report.get("estop")
                if not (isinstance(now, dict) and str(now.get("sweep") or "") == only_sweep):
                    return
            if mark is None:
                if "estop" not in report:
                    return
                report.pop("estop", None)
            else:
                report["estop"] = mark
            done = db.exec(
                update(PeerCodeRecord)  # type: ignore[call-overload]
                .where(PeerCodeRecord.id == str(row_id), PeerCodeRecord.report_json == old)
                .values(report_json=json.dumps(report))
            )
            db.commit()
            if getattr(done, "rowcount", 1):
                return
    log.warning("what Emergency stop's stop came to could not be kept on %s", row_id)


def _forget_marks(engine: Any) -> int:
    """Take every row's Emergency stop mark away. How many. BLOCKING; the
    caller holds :data:`_STOP_LOCK`."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..peers.models import PeerCodeRecord

    with session_scope(engine) as db:
        ids = [str(i) for i in db.exec(
            select(PeerCodeRecord.id).where(PeerCodeRecord.report_json.like('%"estop"%'))  # type: ignore[attr-defined]
        ).all()]
    for row_id in ids:
        _mark_stop(engine, row_id, None)
    return len(ids)


def forget_stop_answers(engine: Any, still_off: Any = None) -> int:
    """Emergency stop was turned off (through any door): what the last
    turn-on's stops came to is forgotten, so a later turn-on never shows
    it as its own. ``still_off()`` is asked under the lock (a turn-on that
    came between keeps its marks). How many rows were cleared. BLOCKING;
    never raises (0)."""
    try:
        with _STOP_LOCK:
            if still_off is not None and not still_off():
                return 0
            return _forget_marks(engine)
    except Exception:  # noqa: BLE001
        log.warning("what Emergency stop's stops came to could not be forgotten", exc_info=True)
        return 0


def begin_stop(engine: Any) -> tuple[str, list[dict[str, Any]]]:
    """Emergency stop was turned on: every mark an earlier turn-on left is
    forgotten, then the rows of work this computer sent to other computers
    that may still go on there are each marked "asking" (one stamp for this
    turn-on). ``("", [])`` when there are none: nothing is asked, and nothing
    of an earlier turn-on is said. BLOCKING."""
    from ..core.ids import utcnow

    with _STOP_LOCK:
        _forget_marks(engine)
        rows = _open_rows(engine)
        if not rows:
            return "", []
        sweep = utcnow().isoformat()
        for row in rows:
            _mark_stop(engine, row["id"], {"sweep": sweep, "kind": "asking"})
        return sweep, rows


async def ask_to_stop(platform: Any, sweep: str, rows: list[dict[str, Any]]) -> None:
    """Send each computer the SAME stop the phone's ``stop N`` sends
    (:func:`_stop_answer`) for every row :func:`begin_stop` marked, and keep
    each answer on its row. Each computer is asked about its rows one at a
    time (one that could not be asked is not asked again: its other rows get
    the same answer), at most :data:`STOP_AT_ONCE` computers at once, each
    request bounded by the link's own deadline. Then the surfaces hear it
    (``peer.stop_answered``). On the loop, never blocking it. Never raises."""
    from ..core.ids import utcnow

    engine = platform.engine
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(str(row.get("peer_id") or ""), []).append(row)
    gate = asyncio.Semaphore(STOP_AT_ONCE)

    async def one_computer(group: list[dict[str, Any]]) -> None:
        async with gate:
            same: "tuple[str, str] | None" = None
            for row in group:
                try:
                    if same is not None:
                        kind, why = same
                    else:
                        kind, words, _said = await _stop_answer(platform, row)
                        if kind == "none" and str(row.get("state") or "") == SENDING:
                            # Its Start may still be on its way there.
                            kind = NOT_YET
                        why = _stop_why(kind, words)
                        if kind in _STOP_SAME_FOR_ALL:
                            same = (kind, why)
                    # Kept only on this turn-on's own mark: an answer that
                    # lands after the switch went off is not kept.
                    await asyncio.to_thread(_mark_stop, engine, row["id"], {
                        "sweep": sweep, "kind": kind, "why": why[:300], "at": utcnow().isoformat(),
                    }, only_sweep=sweep)
                except Exception:  # noqa: BLE001 — one row never stops the rest
                    log.warning("Emergency stop could not ask about %s", row.get("id"), exc_info=True)

    try:
        await asyncio.gather(*(one_computer(g) for g in groups.values()))
    except Exception:  # noqa: BLE001
        log.warning("Emergency stop could not ask the other computers", exc_info=True)
    try:
        from ..core.events import EventType

        bus = getattr(platform, "event_bus", None)
        if bus is not None:
            await bus.publish(EventType.PEER_STOP_ANSWERED, {"computers": len(groups)})
    except Exception:  # noqa: BLE001 — the page reads it again on its own
        log.debug("peer.stop_answered was not published", exc_info=True)


def _stop_why(kind: str, words: str) -> str:
    """The reason a stop did not stop it, for Emergency stop's line: the
    phone's own sentence for it (a refusal quotes that computer, masked and
    cut). "" for an answer that stopped it, and for :data:`NOT_YET` (its
    own words say it)."""
    if kind in STOP_KINDS_CONFIRMED or kind == NOT_YET:
        return ""
    return str(words or "").removeprefix("Nothing was stopped: ")


def _spawn_stop(platform: Any, sweep: str, rows: list[dict[str, Any]]) -> None:
    """:func:`ask_to_stop` as one tracked task on the running loop
    (``task_door._PENDING_TASKS``: a clean shutdown and the tests drain it)."""
    from ..agents import task_door as td

    task = asyncio.get_running_loop().create_task(ask_to_stop(platform, sweep, rows))
    td._PENDING_TASKS.add(task)  # noqa: SLF001 — drained with the other answers
    task.add_done_callback(td._PENDING_TASKS.discard)  # noqa: SLF001


async def stop_sent_work(platform: Any) -> list[dict[str, Any]]:
    """Emergency stop turned on by a press that waits for its answer (``POST
    /autonomy/kill``): the rows are marked, the asking runs on its own
    tracked task, and the lines as they stand now come back (each computer
    "asking"). [] when no row was marked (nothing was asked). Never raises."""
    try:
        sweep, rows = await asyncio.to_thread(begin_stop, platform.engine)
        if not rows:
            return []
        _spawn_stop(platform, sweep, rows)
        return await asyncio.to_thread(stop_answers, platform.engine)
    except Exception:  # noqa: BLE001
        log.warning("Emergency stop could not ask the other computers to stop", exc_info=True)
        return []


def stop_sent_work_from(platform: Any, loop: Any) -> bool:
    """The same, from a settings change's bus handler (a worker thread; the
    Settings row, Ctrl K, chat): marked here, asked on the daemon's
    ``loop``. False (nothing marked) when there is no running loop.
    BLOCKING; never raises."""
    try:
        if loop is None or not loop.is_running():
            return False
        sweep, rows = begin_stop(platform.engine)
        if rows:
            loop.call_soon_threadsafe(_spawn_stop, platform, sweep, rows)
        return True
    except Exception:  # noqa: BLE001
        log.warning("Emergency stop could not ask the other computers to stop", exc_info=True)
        return False


def stop_answers(engine: Any) -> list[dict[str, Any]]:
    """What the last Emergency stop's stops came to, one line per computer,
    read from the rows' own records: ``{computer, state, words}`` (and
    ``unasked``, the count of its rows not asked about, when there are any:
    review 4 of H-33), ``state``
    "asking", "stopped" (every row an answer that it stopped, is stopping,
    had ended or was not there), "no_answer", "unreached" or "refused" (the
    worst of the rest), "not_asked" (the rest were open rows this turn-on
    did not ask about: beyond :data:`STOP_ROWS_MAX`, review 2 of H-33), or
    "not_yet" (the rest answered "none" while its Start was still on its
    way: it may start there). Never "stopped" for a row no answer
    confirmed. [] when no stop was sent. BLOCKING; never raises ([])."""
    from datetime import datetime

    try:
        from sqlalchemy import func
        from sqlmodel import select

        from ..core.db import session_scope
        from ..peers.models import PeerCodeRecord

        with session_scope(engine) as db:
            # Only the marked rows, however many older ones are kept (review
            # 1 of H-33: the newest open rows are the ones just marked).
            rows = db.exec(
                select(PeerCodeRecord.peer_name, PeerCodeRecord.report_json)
                .where(PeerCodeRecord.report_json.like('%"estop"%'))  # type: ignore[attr-defined]
                .order_by(PeerCodeRecord.created_at)  # type: ignore[arg-type]
                .limit(STOP_MARKS_READ)
            ).all()
            # Review 2 of H-33: the open rows this turn-on did not ask about
            # (it marks every row it asks about, and forgot every earlier
            # mark first), counted per computer in ONE query.
            unasked_rows = db.exec(
                select(PeerCodeRecord.peer_name, func.count())
                .where(PeerCodeRecord.state.in_((SENDING, SENT)),  # type: ignore[attr-defined]
                       PeerCodeRecord.report_json.not_like('%"estop"%'))  # type: ignore[attr-defined]
                .group_by(PeerCodeRecord.peer_name)
            ).all() if rows else []
        marks: list[tuple[str, dict[str, Any]]] = []
        for name, raw in rows:
            mark = _report({"report_json": raw}).get("estop")
            if isinstance(mark, dict) and str(mark.get("sweep") or ""):
                marks.append((str(name or "") or "That computer", mark))
        if not marks:
            return []
        latest = max(str(m.get("sweep")) for _n, m in marks)
        try:
            started = _aware(datetime.fromisoformat(latest))
        except ValueError:
            started = None
        stale = started is not None and (_clock() - started).total_seconds() > STOP_ASKING_S
        by: dict[str, list[dict[str, Any]]] = {}
        for name, mark in marks:
            if str(mark.get("sweep")) == latest:
                by.setdefault(name, []).append(mark)
        unasked: dict[str, int] = {}
        for name, count in unasked_rows:
            key = str(name or "") or "That computer"
            unasked[key] = unasked.get(key, 0) + int(count or 0)
        for name in unasked:
            by.setdefault(name, [])
        return [_stop_line(name, group, stale, unasked.get(name, 0)) for name, group in by.items()]
    except Exception:  # noqa: BLE001
        log.warning("what Emergency stop's stops came to could not be read", exc_info=True)
        return []


def _stop_line(computer: str, marks: list[dict[str, Any]], stale: bool, unasked: int = 0) -> dict[str, Any]:
    """One computer's line: its marked rows' answers, and ``unasked`` open
    rows this turn-on did not ask about (review 2 of H-33: counted, never
    as stopped). Review 4 of H-33: a line with rows not asked about also
    carries their count (``unasked``), so a surface that counts the
    computers asked never counts work that was not."""
    unasked = max(0, int(unasked or 0))
    line: dict[str, Any] = _stop_words(computer, marks, stale, unasked)
    if unasked:
        line["unasked"] = unasked
    return line


def _stop_words(computer: str, marks: list[dict[str, Any]], stale: bool, unasked: int) -> dict[str, Any]:
    """:func:`_stop_line`'s ``{computer, state, words}``."""
    kinds = [str(m.get("kind") or "") for m in marks]
    if stale:
        kinds = ["no_answer" if k == "asking" else k for k in kinds]
    total = len(kinds) + unasked
    not_asked = ""
    if unasked:
        not_asked = ESTOP_NOT_ASKED.format(computer=computer, what=_what(unasked, total), most=STOP_ROWS_MAX) + " "
    if "asking" in kinds:
        if not unasked:
            return {"computer": computer, "state": "asking", "words": ESTOP_ASKING.format(computer=computer)}
        return {"computer": computer, "state": "asking", "words": (
            ESTOP_ASKING_SOME.format(computer=computer, what=_what(len(kinds), total)) + " " + not_asked.rstrip()
            + _ESTOP_STOP_THERE.format(computer=computer))}
    ok = [k for k in kinds if k in STOP_KINDS_CONFIRMED]
    if len(ok) == total:
        return {"computer": computer, "state": "stopped", "words": _answered(computer, ok, total)}
    lead = ""
    if ok:
        lead = _answered(computer, ok, total) + " "
    later = kinds.count(NOT_YET)
    if later:
        lead += ESTOP_NOT_YET.format(computer=computer, what=_what(later, total)) + " "
    lead += not_asked
    rest = [(k, m) for k, m in zip(kinds, marks) if k not in STOP_KINDS_CONFIRMED and k != NOT_YET]
    if not rest:
        return {"computer": computer, "state": NOT_ASKED if unasked else NOT_YET,
                "words": lead.rstrip() + _ESTOP_STOP_THERE.format(computer=computer)}
    what = _what(len(rest), total)
    rest_kinds = [k for k, _m in rest]
    if "no_answer" in rest_kinds:
        state, words = "no_answer", ESTOP_NO_ANSWER.format(computer=computer, what=what)
    elif "unreached" in rest_kinds:
        state, words = "unreached", ESTOP_UNREACHED.format(computer=computer, what=what)
    else:
        why = next((str(m.get("why") or "") for _k, m in rest if str(m.get("why") or "")), "")
        why = " ".join(why.split()).rstrip(".") or "it did not say why"
        state, words = "refused", ESTOP_REFUSED.format(computer=computer, what=what, why=why + ".")
    return {"computer": computer, "state": state, "words": lead + words}


def _answered(computer: str, ok: list[str], total: int) -> str:
    """What that computer answered for its rows that are not going on there,
    one sentence per answer, each counted (never one answer's words for
    another's: "none" is never "ended")."""
    out: list[str] = []
    for kind, words in (("stopped", ESTOP_STOPPED), ("stopping", ESTOP_STOPPING),
                        ("ended", ESTOP_NOTHING_LEFT), ("none", ESTOP_NOT_THERE)):
        count = ok.count(kind)
        if count:
            out.append(words.format(computer=computer, what=_what(count, total)))
    return " ".join(out)


# --------------------------------------------------------------------------- #
# the computer that runs it
# --------------------------------------------------------------------------- #


def is_peer_task(task: Any) -> bool:
    from .night import ASKED_FROM_PEER

    return str((task or {}).get("asked_from") or "").startswith(ASKED_FROM_PEER)


def peer_id_of(task: Any) -> str:
    from .night import ASKED_FROM_PEER

    return str((task or {}).get("asked_from") or "")[len(ASKED_FROM_PEER):]


def folder_id(path: str) -> str:
    """A folder's id on the wire: never its path. Pure."""
    from . import sessions as S

    return hashlib.sha256(S.folder_key(path).encode("utf-8")).hexdigest()[:16]


def listed_folders(platform: Any, peer: Any) -> list[dict[str, str]]:
    """The folders this computer switched on for ``peer`` (its "Start coding
    work here" list), each ``{id, name, where, path}``. BLOCKING."""
    from ..peers import allows as A
    from . import sessions as S
    from .phone_code import _base, where_words

    paths = A.folders_of(getattr(peer, "code_folders_json", None))
    names = S.folder_names(platform.engine, paths) if paths else {}
    out = []
    for p in paths:
        info = names.get(S.folder_key(p)) or {}
        out.append({"id": folder_id(p), "name": str(info.get("name") or _base(p)), "where": where_words(p),
                    "path": p})
    return out


def start_problem(platform: Any, task: dict[str, Any]) -> str:
    """The night loop's check at the START of a task a paired computer
    asked for: that pairing, its switch and this folder on its list, read
    now. "" when it may start. BLOCKING; never raises (unreadable: refused)."""
    from ..peers import allows as A
    from . import sessions as S

    try:
        peer = _store(platform).get_by_id(peer_id_of(task))
    except Exception:  # noqa: BLE001
        return start_unpaired_words()
    if peer is None:
        return start_unpaired_words()
    if not A.may(peer, A.CODE):
        return start_switch_off_words(str(peer.name))
    key = S.folder_key(str(task.get("folder") or ""))
    if key not in {S.folder_key(p) for p in A.folders_of(getattr(peer, "code_folders_json", None))}:
        return start_folder_off_words(str(peer.name))
    return ""


def _report(row_or_task: Any) -> dict[str, Any]:
    raw = row_or_task.get("report_json") if isinstance(row_or_task, dict) else getattr(row_or_task, "report_json", "")
    try:
        got = json.loads(str(raw or "") or "{}")
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _read_report(engine: Any, task_id: str) -> dict[str, Any]:
    from ..core.db import session_scope
    from .night import NightTaskRecord

    with session_scope(engine) as db:
        row = db.get(NightTaskRecord, str(task_id))
        return _report(row) if row is not None else {}


def _write_answer(engine: Any, task_id: str, **fields: Any) -> None:
    """Where the ending's answer stands, inside the task's ``report_json``
    (``{"answer": {state, tries, next_at}}``), under the night record's one
    lock. BLOCKING."""
    from ..core.db import session_scope
    from ..core.ids import utcnow
    from . import night as N

    with N._RECORD_LOCK, session_scope(engine) as db:  # noqa: SLF001 — the record's one writer lock
        row = db.get(N.NightTaskRecord, str(task_id))
        if row is None:
            return
        report = _report(row)
        answer = report.get("answer") if isinstance(report.get("answer"), dict) else {}
        answer.update(fields)
        report["answer"] = answer
        row.report_json = json.dumps(report)
        row.updated_at = utcnow()
        db.add(row)
        db.commit()


def _ended_at(task: dict[str, Any]) -> Any:
    from ..agents.task_door import parse_at

    for key in ("ended_at", "updated_at"):
        got = parse_at(task.get(key))
        if got is not None:
            return got
    return None


def _ended_row(engine: Any, task_id: str) -> "dict[str, Any] | None":
    from ..core.db import session_scope
    from . import night as N

    with session_scope(engine) as db:
        row = db.get(N.NightTaskRecord, str(task_id))
        if row is None:
            return None
        task = N.view(row)
        task["ended_at"] = row.ended_at.isoformat() if getattr(row, "ended_at", None) else ""
        task["updated_at"] = row.updated_at.isoformat() if getattr(row, "updated_at", None) else ""
        return task


async def send_ending(platform: Any, task_id: str, *, force: bool = False) -> dict[str, Any]:
    """Tell the computer that asked how ITS task ended: read from the task's
    record (``phone_code.ending_words``), at the pairing's stored address only
    (``task_door._paired_reply_to``, by the pairing's id), with the key it
    gave; tried again on the kept answer's ladder (now, +1, +5, +30 minutes,
    then when that computer is heard from), kept 7 days. Where it stands is
    written BEFORE each try. Never raises."""
    from ..agents import task_door as td
    from . import night as N
    from .phone_code import ending_words

    engine = platform.engine
    try:
        task = await asyncio.to_thread(_ended_row, engine, task_id)
        if task is None or not is_peer_task(task) or task.get("state") not in N.ENDED:
            return {"ok": False, "sent": False, "detail": "not an ended task from another computer"}
        report = _report({"report_json": await asyncio.to_thread(lambda: _report_json(engine, task_id))})
        answer = report.get("answer") if isinstance(report.get("answer"), dict) else {}
        state = str(answer.get("state") or "")
        if state in (td.REPLY_SENT, td.REPLY_FINAL):
            return {"ok": state == td.REPLY_SENT, "sent": False, "detail": "already attempted"}
        now = td.now_for(platform)
        try:
            tries = max(int(answer.get("tries") or 0), 0)
        except (TypeError, ValueError):
            tries = 0
        spec = report.get("reply") if isinstance(report.get("reply"), dict) else {}
        spec = {str(k): str(v) for k, v in spec.items()}
        caller = str(report.get("caller") or spec.get("caller") or "the other computer")

        async def final(detail: str) -> dict[str, Any]:
            await asyncio.to_thread(td._forget_reply_token, platform.secrets, task_id)  # noqa: SLF001
            await asyncio.to_thread(_write_answer, engine, task_id, state=td.REPLY_FINAL, next_at=None)
            await asyncio.to_thread(N.add_note, engine, task_id, "info",
                                    f"{caller} was not told how this ended: {detail}.")
            return {"ok": False, "sent": False, "detail": detail}

        # Let go after seven days FIRST, waiting or not due: the key leaves
        # the vault and the task can be removed (``night.peer_ending_owed``).
        ended = _ended_at(task)
        if ended is not None and (now - td._aware(ended)).total_seconds() > td.REPLY_OWED_FOR_S:  # noqa: SLF001
            return await final(td._let_go_words(caller))  # noqa: SLF001
        if tries and not force:
            if state == td.REPLY_WAITING:
                return {"ok": False, "sent": False, "detail": "waiting for that computer"}
            due = td.parse_at(answer.get("next_at"))
            if due is not None and now < due:
                return {"ok": False, "sent": False, "detail": "not due yet"}
        if not spec.get("to") or not spec.get("conversation_id"):
            return await final("it gave no way to answer")
        token = await asyncio.to_thread(td._read_reply_token, platform.secrets, task_id)  # noqa: SLF001
        if not token:
            return await final("no answer key for this task is held here")
        _paired, target, why = await asyncio.to_thread(td._paired_reply_to, platform, spec)  # noqa: SLF001
        if not target and why != td.PAIRINGS_UNREADABLE:
            return await final(why or "this computer does not know that computer's address any more")
        tries += 1
        wait = td.REPLY_RETRY_AFTER_S[tries - 1] if tries <= len(td.REPLY_RETRY_AFTER_S) else None
        next_at = (now + timedelta(seconds=wait)).isoformat() if wait is not None else now.isoformat()
        await asyncio.to_thread(_write_answer, engine, task_id, state=td.REPLY_OWED, tries=tries, next_at=next_at)
        detail = why
        if target:
            # Read from the record; a note in it may name the folder's or
            # this computer's own path (a folder found missing at the start):
            # only the last two parts leave this computer.
            words = off_the_wire(
                ending_words(task, {str(k): str(v) for k, v in report.items() if isinstance(v, str)}),
                str(task.get("folder") or ""), str(getattr(platform.config, "home", "") or ""))
            body = {
                "conversation_id": spec["conversation_id"], "message": words, "kind": "done",
                # Which task this answers: the other computer takes a repeat
                # (a try whose 2xx was lost) once.
                "answer_id": str(task_id),
                "outcome": _OUTCOME.get(str(task.get("state") or ""), "failed"),
            }
            status, text, exc, timed_out = await td._bounded_post(target, body, token)  # noqa: SLF001
            if exc is None and status // 100 == 2:
                await asyncio.to_thread(td._forget_reply_token, platform.secrets, task_id)  # noqa: SLF001
                await asyncio.to_thread(_write_answer, engine, task_id, state=td.REPLY_SENT, next_at=None)
                return {"ok": True, "sent": True, "detail": "sent"}
            detail = td._plain_reply_failure(exc, status, text, timed_out=timed_out)  # noqa: SLF001
            if exc is None and 400 <= status < 500 and status not in td._RETRY_LATER_4XX:  # noqa: SLF001
                return await final(detail)
        if tries >= td.REPLY_TRIES:
            await asyncio.to_thread(_write_answer, engine, task_id, state=td.REPLY_WAITING, next_at=None)
        return {"ok": False, "sent": False, "detail": detail}
    except Exception:  # noqa: BLE001 — a try never raises; the pass tries again
        log.warning("night task %s: its ending could not be sent home", task_id, exc_info=True)
        return {"ok": False, "sent": False, "detail": "failed"}


def _report_json(engine: Any, task_id: str) -> str:
    from ..core.db import session_scope
    from . import night as N

    with session_scope(engine) as db:
        row = db.get(N.NightTaskRecord, str(task_id))
        return str(getattr(row, "report_json", "") or "") if row is not None else ""


_IN_FLIGHT: set[str] = set()
_IN_FLIGHT_LOCK = threading.Lock()


def start_send(platform: Any, task_id: str, *, force: bool = False) -> bool:
    """ONE try of :func:`send_ending` at a time per task, on its own tracked
    task (``task_door._PENDING_TASKS``: nothing waits on another machine; a
    clean shutdown and the tests drain it). Needs the running loop (the night
    pass, the periodic pass). False when one is already going or there is no
    loop. Never raises."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    with _IN_FLIGHT_LOCK:
        if task_id in _IN_FLIGHT:
            return False
        _IN_FLIGHT.add(task_id)

    async def _run() -> None:
        try:
            await send_ending(platform, task_id, force=force)
        finally:
            with _IN_FLIGHT_LOCK:
                _IN_FLIGHT.discard(task_id)

    from ..agents import task_door as td

    task = loop.create_task(_run())
    td._PENDING_TASKS.add(task)  # noqa: SLF001 — drained with the other answers
    task.add_done_callback(td._PENDING_TASKS.discard)  # noqa: SLF001
    return True


def _owed(engine: Any, now: Any, peer_id: str, force: bool) -> list[str]:
    """The tasks other computers started here whose ending is still owed,
    newest first, never sent or let go: due on the ladder, or past the seven
    days (then the try lets it go: its key leaves the vault, the row may be
    removed). BLOCKING."""
    from sqlmodel import select

    from ..agents import task_door as td
    from ..core.db import session_scope
    from . import night as N

    T = N.NightTaskRecord
    let_go = now - timedelta(seconds=td.REPLY_OWED_FOR_S)
    prefix = f"{N.ASKED_FROM_PEER}{peer_id}" if peer_id else N.ASKED_FROM_PEER
    with session_scope(engine) as db:
        query = select(T.id, T.report_json, T.ended_at).where(
            T.state.in_(tuple(N.ENDED)),  # type: ignore[attr-defined]
            (T.asked_from == prefix) if peer_id else T.asked_from.startswith(prefix),  # type: ignore[union-attr]
        ).order_by(T.updated_at.desc()).limit(td.REPLY_OWED_SCAN)  # type: ignore[union-attr]
        rows = db.exec(query).all()
    out = []
    for tid, raw, ended_at in rows:
        answer = _report({"report_json": raw}).get("answer")
        answer = answer if isinstance(answer, dict) else {}
        state = str(answer.get("state") or "")
        if state in (td.REPLY_SENT, td.REPLY_FINAL):
            continue
        if ended_at is not None and td._aware(ended_at) < let_go:  # noqa: SLF001
            out.append(str(tid))  # its seven days are over: let go now
            continue
        if not force and state == td.REPLY_WAITING:
            continue
        due = td.parse_at(answer.get("next_at"))
        if not force and due is not None and now < due:
            continue
        out.append(str(tid))
    return out


async def owed_pass(platform: Any, *, peer_id: str = "", force: bool = False) -> int:
    """Start a try for every ending still owed (:func:`_owed`): after each
    night pass, every 30 s from the daemon's periodic pass, and at once when
    that computer is heard from (``force``). Returns how many started. Never
    raises."""
    try:
        from ..agents import task_door as td

        ids = await asyncio.to_thread(_owed, platform.engine, td.now_for(platform), peer_id, force)
    except Exception:  # noqa: BLE001
        log.warning("the endings owed to other computers could not be read", exc_info=True)
        return 0
    return sum(1 for tid in ids if start_send(platform, tid, force=force))


def ending_rung(event: Any, platform: Any) -> bool:
    """The ``build.phone_code`` bus handler's part for a task a paired
    computer started: True (so the phone's own delivery skips it) and the
    night loop is woken, whose pass sends the ending on the loop
    (:func:`owed_pass`). Any other task: False. Never raises."""
    try:
        payload = (event.get("payload") if isinstance(event, dict) else getattr(event, "payload", None)) or {}
        task_id = str(payload.get("task_id") or "")
        if not task_id:
            return False
        from . import night as N

        task = N.get_task(platform.engine, task_id)
        if task is None or not is_peer_task(task):
            return False
        from ..daemon.routes.night import wake_night_loop

        wake_night_loop()
        return True
    except Exception:  # noqa: BLE001 — the bus must survive any handler
        log.warning("a coding task's ending could not be rung", exc_info=True)
        return False


def stop_work_of(d: Any, peer: Any, *, limit: int = 200) -> list[str]:
    """The coding work ``peer`` started here that has not ended is stopped
    (its switch went off, or the pairing was removed): a queued task never
    starts, a running one's turn stops (the Tonight list's own Cancel). Its
    ending still goes home while the pairing stands. BLOCKING; never raises."""
    from ..daemon.routes.night import cancel_night_task
    from . import night as N

    stopped: list[str] = []
    try:
        prefix = f"{N.ASKED_FROM_PEER}{peer.id}"
        for t in N.list_tasks(d.platform.engine)[: max(limit * 4, limit)]:
            if t.get("asked_from") != prefix or t.get("state") not in (N.QUEUED, N.RUNNING):
                continue
            try:
                cancel_night_task(d, t["id"])
                stopped.append(t["id"])
            except N.NightRefused:
                continue
            if len(stopped) >= limit:
                break
    except Exception:  # noqa: BLE001
        log.warning("coding work from %s could not be stopped", getattr(peer, "name", "?"), exc_info=True)
    return stopped


__all__ = [
    "CARD_CHARS", "CARD_WORDS_LEAD", "CLOCK", "EMERGENCY_UNREADABLE", "ENDED", "LIST_ID_PREFIX", "REMOTE_HOW", "REFUSED", "SENDING", "SENT", "after_pick", "clean_computer_name",
    "ending_came_home", "ending_rung", "find_peer", "folder_id", "is_peer_task", "is_remote_ref",
    "is_this_pc", "listed_folders", "match_folders", "owed_pass", "propose", "read_folders", "send_ending",
    "split_on_computer", "start", "start_problem", "start_send", "stop_problem", "stop_work_of",
    # H-30
    "carry_words", "peer_said_extra", "row_line", "row_of", "rows_of", "said_by", "stop_row",
    # H-33
    "ESTOP_ASKING", "ESTOP_NO_ANSWER", "ESTOP_NOTHING_LEFT", "ESTOP_NOT_THERE", "ESTOP_REFUSED", "ESTOP_STOPPED",
    "ESTOP_STOPPING", "ESTOP_UNREACHED", "STOP_KINDS_CONFIRMED", "ask_to_stop", "begin_stop", "forget_stop_answers",
    "stop_answers", "stop_sent_work", "stop_sent_work_from",
    # Review 1 of H-33
    "ESTOP_NOT_YET", "NOT_YET", "STOP_MARKS_READ",
    # Review 2 of H-33
    "ESTOP_ASKING_SOME", "ESTOP_NOT_ASKED", "NOT_ASKED",
]
