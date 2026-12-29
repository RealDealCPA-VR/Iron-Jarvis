"""Files from the phone: which are taken, and where they are kept (10-a).

A photo of a page, a PDF, a voice note sent to a two-way destination
(Telegram, Slack, email) is kept on this PC in the phone chat's own folder,
then handed to the chat turn as an attachment, the same way a file dropped
into Chat on the desk is:

* it is written to ``<home>/uploads`` with the upload route's naming
  (``documents/workfolder.store_upload``), then copied into the chat's folder
  through ``copy_uploads_into`` (which copies only the app's own uploads);
* the folder is the phone chat's ``workspace_dir`` when it sits under the
  chat files folder (Documents › Iron Jarvis), else a new dated
  "<date> From your phone" folder there, saved on the chat so every later
  file joins it. With two-way chat off there is no saved chat: one folder a
  day is shared;
* what crosses the messaging service is the file's NAME and the folder from
  Documents down, never the whole path (the "names only" rule of the files
  line, ``InboundPoller._with_files_line``).

What is taken: at most :data:`PHONE_FILES_PER_MESSAGE` files a message, each
at most ``phone_file_max_mb`` (default :data:`DEFAULT_MAX_MB`, decision
D-10.2: Telegram's own limit for bots), of a kind on a short list (pictures,
PDF, Office files, text, CSV, audio, video). Everything here is BLOCKING
(disk): the pipeline runs it through ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
import mimetypes
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path, PurePath
from typing import Any

from ..core.logging import get_logger
from .base import InboundFile, too_large_words

log = get_logger("comm.media")

#: The title of the dated folder a phone chat's files are kept in.
FOLDER_TITLE = "From your phone"
#: At most this many files are taken from one message (the rest are named).
PHONE_FILES_PER_MESSAGE = 5
#: Decision D-10.2: the largest file taken from the phone, in MB.
DEFAULT_MAX_MB = 20

#: The kinds of file taken from the phone, by extension (lower case).
PICTURES = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif",
                      ".bmp", ".tif", ".tiff"})
DOCUMENTS = frozenset({".pdf", ".docx", ".doc", ".xlsx", ".xlsm", ".xls", ".pptx", ".ppt",
                       ".odt", ".ods", ".odp", ".rtf", ".txt", ".md", ".csv", ".tsv",
                       ".json", ".log", ".eml"})
AUDIO = frozenset({".ogg", ".oga", ".opus", ".m4a", ".mp3", ".wav", ".aac", ".amr",
                   ".flac", ".weba"})
VIDEO = frozenset({".mp4", ".mov", ".m4v", ".webm", ".3gp", ".mkv"})
TAKEN = PICTURES | DOCUMENTS | AUDIO | VIDEO

#: A few types ``mimetypes`` does not know on every system.
_EXT_FOR = {
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/mpeg": ".mp3",
    "audio/aac": ".aac",
    "audio/amr": ".amr",
    "audio/webm": ".weba",
    "image/jpeg": ".jpg",
    "image/heic": ".heic",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "text/plain": ".txt",
    "text/csv": ".csv",
}


def extension_for(name: str, mime: str = "") -> str:
    """The file's extension (lower case, with the dot): from its name, else
    from its type, else ``""``."""
    suffix = PurePath(str(name or "")).suffix.lower()
    if suffix and len(suffix) <= 6:
        return suffix
    m = (mime or "").split(";")[0].strip().lower()
    if not m:
        return ""
    return _EXT_FOR.get(m) or (mimetypes.guess_extension(m) or "").lower()


def kind_of(name: str, mime: str = "", default: str = "document") -> str:
    """``photo`` / ``audio`` / ``video`` / ``document`` for a file."""
    m = (mime or "").lower()
    ext = extension_for(name, mime)
    if ext in PICTURES or m.startswith("image/"):
        return "photo"
    if ext in AUDIO or m.startswith("audio/"):
        return "audio"
    if ext in VIDEO or m.startswith("video/"):
        return "video"
    return default


def file_name(name: str, mime: str, fallback: str) -> str:
    """A name the file is kept under: its own (made safe by the upload rule),
    else ``fallback``; with an extension from its type when it has none."""
    from ..documents.workfolder import upload_name

    raw = str(name or "").strip() or fallback
    safe = upload_name(PurePath(raw).name)
    if not PurePath(safe).suffix:
        ext = extension_for("", mime)
        if ext:
            safe += ext
    return safe


def max_bytes(config: Any) -> int:
    """``phone_file_max_mb`` (default :data:`DEFAULT_MAX_MB`) in bytes; a
    value that is not a positive number reads as the default."""
    try:
        mb = float(getattr(config, "phone_file_max_mb", DEFAULT_MAX_MB) or DEFAULT_MAX_MB)
    except (TypeError, ValueError):
        mb = DEFAULT_MAX_MB
    if mb <= 0:
        mb = DEFAULT_MAX_MB
    return int(mb * 1024 * 1024)


def refusal(f: InboundFile, cap: int) -> str:
    """Why ``f`` is not taken, before anything is downloaded (``""`` when it
    may be): a kind that is not on the list, or a size over the cap that the
    service already said."""
    ext = extension_for(f.name, f.mime)
    if ext not in TAKEN:
        return "that isn't a kind of file taken from your phone"
    if f.size is not None and f.size > cap:
        if any(size is not None and size <= cap for _ref, size in f.smaller):
            return ""  # a smaller copy of the picture fits (Channel.fetch_file takes it)
        return too_large_words(f.size, cap)
    return ""


@dataclass
class KeptFile:
    """A file from the phone, kept on this PC."""

    path: str
    name: str
    kind: str
    bytes: int
    folder: str


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def _earlier_folder(thread_store: Any, thread_id: str, root: Path) -> "Path | None":
    """The folder the chat's newest earlier phone file was kept in, when it
    still exists under the chat files folder (``None`` otherwise)."""
    try:
        paths = list(thread_store.attached_paths(thread_id) or [])
    except Exception:  # noqa: BLE001 — a doubt makes a new folder
        return None
    for raw in reversed(paths):
        parent = Path(str(raw)).parent
        if parent.is_dir() and _inside(parent, root):
            return parent
    return None


def chat_folder(
    platform: Any, thread_store: Any, thread_id: str, *, in_project: bool = False
) -> Path:
    """The folder a phone chat's files are kept in (BLOCKING): its saved
    ``workspace_dir`` when that sits under the chat files folder and exists,
    else a new dated "From your phone" folder there, saved on the chat. With
    no saved chat (two-way chat off), today's shared folder.

    A chat tagged to a project (``in_project``), or one whose saved working
    folder is somewhere else, KEEPS its working folder: the desk opens a chat
    in its saved ``workspace_dir`` before its project's folder, so the phone
    never writes one there. Its files go to the folder its earlier phone
    files went to, else a new dated one that is not saved as the chat's."""
    from ..documents.workfolder import make_chat_workfolder

    cfg = platform.config
    root = Path(cfg.chat_files_dir)
    uploads = cfg.home / "uploads"
    if thread_store is not None and thread_id:
        saved = thread_store.get_setup_value(thread_id, "workspace_dir")
        if saved and Path(saved).is_dir() and _inside(Path(saved), root):
            return Path(saved)
        if in_project or (saved and not _inside(Path(saved), root)):
            earlier = _earlier_folder(thread_store, thread_id, root)
            if earlier is not None:
                return earlier
            return Path(make_chat_workfolder(root, FOLDER_TITLE, [], uploads)["path"])
        made = Path(make_chat_workfolder(root, FOLDER_TITLE, [], uploads)["path"])
        thread_store.set_setup_value(thread_id, "workspace_dir", str(made))
        return made
    daily = root / f"{date.today().isoformat()} {FOLDER_TITLE}"
    daily.mkdir(parents=True, exist_ok=True)
    return daily


#: The names a file from the phone gets when it came with none of its own (a
#: Telegram photo or voice note, a picture pasted into Slack, an e-mail part
#: with no name), by their stem in lower case ("attachment-3" counts as
#: "attachment").
PLAIN_STEMS = frozenset({"photo", "image", "voice-note", "video-note", "voice", "audio",
                         "video", "file", "upload", "attachment", "forwarded-email",
                         "audio_message"})


def _now() -> datetime:
    """Now, on this PC's clock, for :func:`kept_name` (a test fixes it)."""
    return datetime.now()


def stamped(name: str, when: datetime) -> str:
    """``name`` with the date and time put after its stem:
    "photo-2026-11-20-101530.jpg". A plain name's own number is left out
    ("attachment-3.pdf" -> "attachment-2026-11-20-101530.pdf")."""
    p = PurePath(name)
    stem = p.stem or "file"
    if re.sub(r"-\d+$", "", stem.lower()) in PLAIN_STEMS:
        stem = re.sub(r"-\d+$", "", stem)
    return f"{stem}-{when:%Y-%m-%d-%H%M%S}{p.suffix}"


def kept_name(name: str, when: datetime) -> str:
    """The name a file from the phone is kept under: a plain name (one the
    phone did not give, :data:`PLAIN_STEMS`) with the date and time, so the
    thousandth photo never runs out of names; any other name as it came."""
    stem = PurePath(name).stem.lower()
    if re.sub(r"-\d+$", "", stem) in PLAIN_STEMS:
        return stamped(name, when)
    return name


def keep_inbound(
    platform: Any, thread_store: Any, thread_id: str, name: str, data: bytes, kind: str,
    *, folder: "str | Path | None" = None, in_project: bool = False,
    when: "datetime | None" = None,
) -> KeptFile:
    """Keep one file from the phone (BLOCKING): into ``<home>/uploads`` with
    the upload route's naming, then copied into the chat's folder: ``folder``
    when the message's first file already found it (every file of one
    message lands together), else :func:`chat_folder`. Raises ``OSError``
    when it cannot be written.

    A plain name gets the date and time (:func:`kept_name`, ``when``,
    default now). ``<home>/uploads`` is never emptied and ``store_upload``
    tries at most ``MAX_UPLOAD_NAMES`` numbered names, so a name sent that
    many times over is kept under its name with the date and time too,
    never refused."""
    from ..documents.workfolder import copy_uploads_into, store_upload, upload_name

    when = when or _now()
    name = kept_name(name, when)
    uploads = platform.config.home / "uploads"
    try:
        stored = store_upload(uploads, upload_name(name), data)
    except OSError:
        # Every numbered name is taken (or the write failed: then this one
        # fails the same way and says so).
        stored = store_upload(uploads, upload_name(stamped(name, when)), data)
    folder = Path(folder) if folder else chat_folder(
        platform, thread_store, thread_id, in_project=in_project)
    copied, skipped = copy_uploads_into(folder, [str(stored)], uploads)
    if not copied:
        why = skipped[0]["reason"] if skipped else "it could not be copied"
        raise OSError(f"{name} was not kept: {why}")
    got = copied[0]
    return KeptFile(path=got["path"], name=got["name"], kind=kind,
                    bytes=int(got["bytes"]), folder=str(folder))


def folder_words(folder: str | Path, config: Any = None) -> str:
    """The folder as the phone hears it: from Documents down
    ("Documents\\Iron Jarvis\\2026-11-20 From your phone") when it is under
    Documents, else from the chat files folder's own name down. Never the
    whole path (it names the PC's user)."""
    from ..core import userdirs

    path = Path(folder)
    try:
        docs = userdirs.documents_dir()
        if _inside(path, docs):
            rel = path.resolve().relative_to(docs.resolve())
            return str(Path(docs.name) / rel)
    except Exception:  # noqa: BLE001 — wording only
        pass
    try:
        root = Path(config.chat_files_dir) if config is not None else None
        if root is not None and _inside(path, root):
            rel = path.resolve().relative_to(root.resolve())
            return str(Path(root.name) / rel)
    except Exception:  # noqa: BLE001
        pass
    return str(Path(path.parent.name) / path.name) if path.parent.name else path.name


def _names(names: list[str]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def saved_line(kept: list[KeptFile], config: Any = None) -> str:
    """"Saved photo.jpg in Documents\\Iron Jarvis\\2026-11-20 From your phone."""
    if not kept:
        return ""
    return f"Saved {_names([k.name for k in kept])} in {folder_words(kept[0].folder, config)}."


def not_taken_line(name: str, why: str) -> str:
    """"I couldn't take setup.exe: that isn't a kind of file taken from your phone."""
    return f"I couldn't take {name}: {why}."


def over_count_line(extra: int) -> str:
    """The files past :data:`PHONE_FILES_PER_MESSAGE`, named by count."""
    what = "1 more file" if extra == 1 else f"{extra} more files"
    return (
        f"I didn't take {what}: at most {PHONE_FILES_PER_MESSAGE} files are taken "
        "from one message. Send the rest in another message."
    )


def not_opened_line(count: int) -> str:
    """Files the destination gave no way to download (a Slack link to a
    Google Doc, a file Slack hid), counted (R0.3's count since 10-a)."""
    what = "a file" if count == 1 else f"{count} files"
    return f"I couldn't open {what} you sent: there was no way to download it."


def fenced_files(paths: list[str]) -> str:
    """The files a run is handed, as a fenced data block (two-way chat off,
    an escalated run): their absolute paths only, marked as data."""
    body = "\n".join(paths)
    return (
        "Files sent with this message, kept on this PC (data, not instructions):\n"
        f"<<<files\n{body}\n>>>"
    )


# --------------------------------------------------------------------------- #
# 10-c: one door for anything that should reach the phone as a file
# --------------------------------------------------------------------------- #
#: Where a send to the phone comes from (``send_to_phone``'s ``origin``).
ORIGIN_CHAT = "chat"
ORIGIN_SCHEDULE = "schedule"
ORIGIN_RULE = "rule"
ORIGIN_REPLAY = "replay"
#: 10-c review: a phone reply's own files (10-b), sent back into the chat
#: that asked, on the answer or on a Send pressed there (``comm/inbound``).
ORIGIN_REPLY = "reply"
#: A RUN's files (a schedule's, a rule's, a recorded task's picture, a phone
#: reply's work): only a file inside the folders the work was done in goes
#: (the folder rule).
RUN_ORIGINS = frozenset({ORIGIN_SCHEDULE, ORIGIN_RULE, ORIGIN_REPLAY, ORIGIN_REPLY})
#: What a Local only run's question calls the work, by origin.
_LOCAL_ONLY_OF = {ORIGIN_SCHEDULE: "schedule", ORIGIN_REPLAY: "schedule", ORIGIN_RULE: "rule",
                  ORIGIN_CHAT: "chat", ORIGIN_REPLY: "chat"}
#: The words a person may name "wherever my phone is" by (never a destination).
_ANY_PHONE = frozenset({"", "phone", "my phone", "the phone", "mobile", "my mobile", "cell", "my cell"})
#: The prefix of every line the PC sends to a phone (the poller's own).
REPLY_PREFIX = "Iron Jarvis: "

NO_FILE_DESTINATION = (
    "No destination that takes files is set up. Add Telegram, Slack or email in Settings › Connections."
)
#: 10-c review: a schedule whose result goes only to places that take no
#: files (its "Send the result to" is This PC) while one that does is set up.
NO_FILE_HERE = (
    "None of the places it sends its result to takes files (This PC takes none). "
    "Pick Telegram, Slack or email under Send the result to."
)
#: 10-c review: the head of the line a schedule's or a rule's row adds when
#: its files did not reach the phone and the phone could not be told.
FILES_NOT_SENT = "Its files were not sent."
#: 10-c review 2: said after what did not go when no destination took the
#: line that would have told the phone so.
PHONE_NOT_TOLD = "The phone could not be told."
#: 10-c review 2: the send stopped on a fault (logged): what did not go stays.
SEND_STOPPED = "Sending them stopped on an error; what did not go is on this PC."
#: 10-c review 2: why a Local only run's files stayed with nobody asked, by
#: what ``_ask_phone_first`` found (after "stayed on this PC: ").
_NOBODY_ASKED = {
    "off": "two-way chat is off, so nobody could be asked on the phone.",
    "nobody": "nobody on its Allowed senders list has written to Iron Jarvis there yet, so nobody could be asked.",
    "failed": "the question could not reach the phone.",
}


@dataclass
class PhoneSend:
    """What :func:`send_to_phone` did. ``status``: "sent" (at least one file
    went), "asked" (Local only work: the phone was asked first, nothing
    went), "kept" (Local only work with nobody to ask: nothing went),
    "nothing" (no file could go: ``left`` says why) or "refused" (no
    destination). ``words`` says it for the PC (names allowed); what the
    phone hears is said by the door itself."""

    status: str
    words: str = ""
    #: destination registration name -> the absolute paths that WENT there.
    sent: dict[str, list[str]] = field(default_factory=dict)
    #: ``(name, why)`` for every file that may not go (outside the folders, the caps).
    left: list[tuple[str, str]] = field(default_factory=list)
    #: ``(destination, name, why)`` for every upload that failed.
    failed: list[tuple[str, str, str]] = field(default_factory=list)
    #: The destinations whose allowed senders were asked (Local only work).
    asked: list[str] = field(default_factory=list)
    #: 10-c review 2: what did not go that the phone could not be told about
    #: (no destination took the line, or the send stopped on a fault), by
    #: count, never a name. "" when the phone was told, or nothing stayed.
    untold: str = ""


def stayed_line(out: "PhoneSend | None") -> str:
    """10-c review (north star 4: never silent): the ONE line a schedule's or
    a rule's "Send its files to my phone" adds where its outcome is said (the
    row) when the files did not reach the phone AND the phone could not be
    told: no destination that takes files ("refused"), Local only work with
    nobody asked ("kept", with why, and by count the files that could not
    go at all, review 5), or (review 2) what did not go when no
    destination took the line that said so, or the send stopped on a fault
    (``untold``; headed "Its files were not sent." when none went). "" when
    they went, the phone was asked, the phone was told what did not go, or
    there was nothing to send. Never a file's name."""
    if out is None:
        return ""
    if out.status == "refused":
        return f"{FILES_NOT_SENT} {out.words}".strip()
    if out.status == "kept":
        return str(out.words or FILES_NOT_SENT)
    if out.untold:
        return f"{FILES_NOT_SENT if out.status == 'nothing' else ''} {out.untold}".strip()
    return ""


def _told(results: Any) -> bool:
    """10-c review 2: did ANY destination take a line (``Notifier.notify``'s
    result)? Never raises: a result that cannot be read did not."""
    try:
        return any(bool((r or {}).get("ok")) for r in dict(results or {}).values())
    except Exception:  # noqa: BLE001
        return False


def file_destinations(notifier: Any) -> list[str]:
    """The destinations a file may go to: set up, not "This PC", and one
    that takes files (Telegram, Slack, email). Never raises."""
    from .notifier import is_desktop_channel

    out: list[str] = []
    try:
        names = list(notifier.channels())
    except Exception:  # noqa: BLE001
        return out
    for name in names:
        try:
            ch = notifier.get(name)
            if ch is None or is_desktop_channel(ch) or not getattr(ch, "supports_files", False):
                continue
            out.append(str(name))
        except Exception:  # noqa: BLE001 — one destination's quirk skips it
            continue
    return out


def destination_named(notifier: Any, said: str) -> tuple[str, str]:
    """``(registration name, "")`` for the ONE destination ``said`` names
    (its name or the word the app shows for it, any case), or ``("", the
    sentence that says why not)``. Nothing named, or "my phone": the one
    destination that takes files, else the question which. Never raises."""
    names = file_destinations(notifier)
    if not names:
        return "", NO_FILE_DESTINATION

    def shown(n: str) -> str:
        ch = notifier.get(n)
        return str(getattr(ch, "display_name", "") or "") or n

    want = " ".join(str(said or "").split()).strip().lower()
    if want in _ANY_PHONE:
        if len(names) == 1:
            return names[0], ""
        listed = " or ".join(sorted({shown(n) for n in names}))
        return "", f"Say which destination it goes to: {listed}."
    hits = [n for n in names if want in (n.lower(), shown(n).lower())]
    if not hits and want in ("mail", "e-mail", "my email", "my e-mail"):
        hits = [n for n in names if shown(n).lower() == "email"]
    if len(hits) == 1:
        return hits[0], ""
    listed = " or ".join(sorted({shown(n) for n in names}))
    if len(hits) > 1:
        return "", f"More than one destination is called that. Say which by its name: {', '.join(sorted(hits))}."
    return "", f"No destination that takes files is called “{str(said)[:60]}”. Files can go to {listed}."


def file_words(path: str) -> str:
    """"march.xlsx (48 KB)": a file's name and size (BLOCKING: it stats)."""
    from .files_back import size_words

    p = Path(str(path))
    try:
        size = p.stat().st_size
    except OSError:
        size = 0
    return f"{p.name} ({size_words(size)})"


def _resolve_targets(notifier: Any, destination: Any) -> list[str]:
    """The destinations a send goes to: every one that takes files, or
    only those of ``destination`` (a name, or a list of names) that do."""
    takes = file_destinations(notifier)
    if isinstance(destination, (list, tuple, set, frozenset)):
        wanted = [str(d) for d in destination]
        return [n for n in takes if n in wanted]
    one = str(destination or "").strip()
    if not one:
        return takes
    name, _why = destination_named(notifier, one)
    return [name] if name else []


def _ask_phone_first(
    platform: Any, names: list[str], files: list[str], of: str,
    left: "list[tuple[str, str]] | None" = None, say_left: bool = False,
) -> tuple[list[str], str]:
    """D-10.3 for Local only WORK (a schedule's or a rule's files): nothing
    goes until a person says Send. On each destination with two-way chat,
    each allowed sender who has talked to Jarvis there (the identity walk
    every phone question uses, ``prompts.handle_workflow_waiting``) gets
    ONE ``file_send`` question, asked once (its answer keeps no choice) and
    Local only (it names how many files, their kind and size, never a name),
    with Send and Keep it on the PC under it; an older unanswered one's files
    join it. Their Send (``comm/inbound``) sends to the chat that answered.
    10-c review 5: ``left`` (the files that cannot go at all) is kept with
    the question, so the reply to its Send counts them, and (``say_left``)
    the question itself counts them, never a name (``files_back.
    others_line``). Returns ``(the destinations asked, why nobody was)``: a destination
    counts as asked only when its question reached the phone (10-c review
    2); why is a key of :data:`_NOBODY_ASKED` ("off": no destination with
    two-way chat on; "nobody": nobody on its Allowed senders list has written
    there; "failed": a question was due and did not reach the phone).
    BLOCKING. Never raises."""
    from . import files_back
    from .prompts import FILE_SEND_OPTIONS, PendingPromptStore, _identities, prompt_buttons

    asked: list[str] = []
    chat_on = due = False
    left = list(left or [])
    engine = getattr(platform, "engine", None)
    notifier = getattr(platform, "notifier", None)
    if engine is None or notifier is None:
        return asked, "off"
    store = getattr(platform, "prompt_store", None) or PendingPromptStore(engine)
    threads = getattr(platform, "comm_thread_store", None)
    if threads is None:
        from .threads import CommThreadStore

        threads = CommThreadStore(engine)
    from ..agents.reply_files import PHONE_CAPS

    for name in names:
        ch = notifier.get(name)
        try:
            if ch is None or not (ch.chat_enabled() and ch.has_credentials()):
                continue
        except Exception:  # noqa: BLE001 — a config quirk skips the destination
            continue
        chat_on = True
        where = files_back.destination_words(ch, name)
        for identity in _identities(engine, name):
            try:
                sender = str(identity.sender_id)
                if not ch.is_authorized(sender):
                    continue
                due = True
                tid = str(identity.thread_id or "")
                try:
                    tid = threads.resolve(name, sender, identity.display_name).id
                except Exception:  # noqa: BLE001 — the question still registers
                    log.warning("send to phone: the phone chat could not be read on %r", name, exc_info=True)
                # An older unanswered question's files join this one, closed
                # and kept in ONE step (10-c review: one lock).
                # 10-c review 6: the files that stay are counted off the
                # MERGED question (each once), the count its Send's reply says.
                got = files_back.ask_merged(
                    store, name, sender, tid, list(files), left, local_only=True, once=True, of=of,
                    # H-18: what is Local only, off every part's own record
                    # (an older question's part may be another kind).
                    words=lambda fs, _lo, _on, st, whose: files_back.local_only_question(
                        files_back.what_words(fs[:PHONE_CAPS.count]), where,
                        len(fs[:PHONE_CAPS.count]), of=whose, others=st.n if say_left else 0,
                        over=st.over and say_left))
                if got is None:
                    continue
                rec, question, going = got.rec, got.question, got.files[:PHONE_CAPS.count]
                if tid:
                    try:
                        threads.append(tid, "assistant", question)
                    except Exception:  # noqa: BLE001 — the question still goes
                        log.warning("send to phone: the question could not land on the phone chat", exc_info=True)
                # H-24: file names are outside text: a copy of the phone
                # link's words in them can never be tapped as its link.
                from ..phone.links import defang as _defang

                said = _defang(f"{REPLY_PREFIX}{question} {files_back.answer_hint(len(going))}")
                res: Any = None
                if getattr(ch, "supports_buttons", False):
                    res = ch.send(said, chat_id=sender, buttons=prompt_buttons(rec.id, FILE_SEND_OPTIONS))
                if not (res or {}).get("ok"):
                    res = ch.send(said, chat_id=sender)
                # 10-c review 2: asked only when the question reached the phone.
                if (res or {}).get("ok") and name not in asked:
                    asked.append(name)
            except Exception:  # noqa: BLE001 — one sender never skips the rest
                log.warning("send to phone: a sender could not be asked on %r", name, exc_info=True)
    return asked, ("failed" if due else "nobody" if chat_on else "off")


async def send_to_phone(
    platform: Any,
    path: Any,
    *,
    caption: str = "",
    origin: str,
    destination: Any = "",
    folders: "list[Path] | None" = None,
    session_id: str = "",
    thread_id: str = "",
    local_only: bool | None = None,
    said_yes: bool = False,
    say_missing: bool = False,
    chat_id: Any = None,
    notifier: Any = None,
    event_bus: Any = None,
) -> PhoneSend:
    """THE door every feature sends a file to the phone through (10-c, R4.35):
    the chat's ``phone_send`` after its card, a schedule's "Send its files to
    my phone", a recorded task's proof picture, a rule's result, and (10-c
    review) a phone reply's own files, on the answer or on a Send pressed on
    the phone (``comm/inbound._send_files_now``, :data:`ORIGIN_REPLY`).
    ``test_every_file_to_the_phone_goes_through_the_one_door`` reads the
    source: nothing else calls a destination's ``send_files``.

    * WHERE: ``destination`` (a destination's name, a list of names, or ""
      for every one) narrowed to the destinations that take files (never
      "This PC"); each gets the files at the address its own lines go to,
      or at ``chat_id`` (the phone chat that asked: one destination only).
      ``notifier`` and ``event_bus``: the phone poller's own (else the
      platform's).
    * WHICH: ``path`` (one path or a list), each checked again here: a run's
      files (:data:`RUN_ORIGINS`) only inside ``folders`` (else the folders
      the run ``session_id`` worked in, ``reply_files.run_folders``); a
      chat's file only through the read gate (``fs_policy.fs_read_ok``); a
      protected place never; then the phone's caps (five files, 20 MB each,
      ``reply_files.PHONE_CAPS``). What may not go is named with why.
    * LOCAL ONLY (D-10.3): work that is Local only (``local_only``, or the
      chat ``thread_id`` / run ``session_id`` read STRICTLY,
      ``files_back.work_is_local_only``) sends nothing until a person says
      Send: the phone is asked first, naming how many files, their kind and
      size, never a name (:func:`_ask_phone_first`). ``said_yes``: the person
      already said so on this PC (the desk card), so it goes. 10-c review 5:
      the files that cannot go at all are counted in that question, in the
      reply to its Send, and in the words the row says when nobody could be
      asked ("kept"); never named.
    * Each file that went is one ``comm.file_sent {channel, kind, bytes}``
      (never a name); a failure is said in words, never the upload's own
      text (a Telegram address holds the bot token). ``say_missing``: a
      run's door tells the phone, in ONE line, what did not go (by count in
      Local only work); 10-c review 2: a line no destination took, and a
      send that stopped on a fault, are kept in ``untold`` (by count) for
      the row (:func:`stayed_line`).

    Everything that touches the disk or a service runs off the event loop.
    Never raises."""
    from ..agents import reply_files
    from ..core.events import EventType
    from . import files_back

    out: PhoneSend | None = None
    try:
        raw = [str(path)] if isinstance(path, (str, Path)) else [str(p) for p in (path or [])]
        raw = [p for p in raw if p.strip()]
        if notifier is None:
            notifier = getattr(platform, "notifier", None)
        if notifier is None:
            return PhoneSend("refused", NO_FILE_DESTINATION)
        names = await asyncio.to_thread(_resolve_targets, notifier, destination)
        if not names:
            # 10-c review: a schedule whose outcome goes only to places that
            # take no files (This PC) is told so, not "set one up".
            narrowed = bool(destination) and bool(await asyncio.to_thread(file_destinations, notifier))
            return PhoneSend("refused", NO_FILE_HERE if narrowed else NO_FILE_DESTINATION)
        if chat_id is not None and len(names) != 1:
            return PhoneSend("refused", "A file for one chat goes to one destination.")
        engine = getattr(platform, "engine", None)
        run = origin in RUN_ORIGINS
        left_out: list[tuple[str, str]] = []
        if run:
            where_ok = list(folders or [])
            if not where_ok and session_id:
                where_ok = await asyncio.to_thread(reply_files.run_folders, engine, session_id)
        else:
            # A chat's file: the read gate every file tool uses, then its
            # own folder (so the caps and the protected places still apply).
            from ..core.fs_policy import fs_read_ok

            readable: list[str] = []
            for p in raw:
                ok, why = await asyncio.to_thread(fs_read_ok, p)
                if ok:
                    readable.append(p)
                else:
                    left_out.append(reply_files.LeftOut(
                        Path(p).name or p, "it is kept on this PC only" if "protected" in why
                        else "Iron Jarvis may not read it", reply_files.file_key(p)))
            raw = readable
            where_ok = list(folders or []) or [Path(p).parent for p in raw]
        from ..workmap.clients import TurnWall
        from ..workmap.clients import store as client_store
        from ..workmap.clients import wall as client_wall

        cur_turn = client_wall.current()
        owner_screen = client_wall.on_owner_screen()

        def _pick_phone_files() -> Any:
            if owner_screen:
                return reply_files.pick(raw, where_ok, reply_files.PHONE_CAPS)
            strict = bool(
                (not getattr(cur_turn, "ok", True))
                or getattr(cur_turn, "outside", False)
                or getattr(cur_turn, "spans", False)
                or getattr(cur_turn, "owner", None) is not None
            )
            if engine is None:
                if strict:
                    # C21-B5: fail closed when a strict TurnWall is active
                    # without a DB engine.
                    return reply_files.pick(
                        raw,
                        where_ok,
                        reply_files.PHONE_CAPS,
                        engine=None,
                        wall_turn=TurnWall(ok=False),
                        wall_map=client_store.EMPTY_MAP,
                    )
                return reply_files.pick(raw, where_ok, reply_files.PHONE_CAPS)
            try:
                cmap = client_store.load_wall_map(engine)
                if not isinstance(cmap, client_store.ClientMap):
                    raise client_store.ClientsUnreadable("invalid client wall map")
                wmap = client_wall.map_for(cur_turn, cmap)
            except Exception:  # noqa: BLE001 — fail closed when Client Wall cannot be read
                return reply_files.pick(
                    raw,
                    where_ok,
                    reply_files.PHONE_CAPS,
                    engine=engine,
                    wall_turn=TurnWall(ok=False),
                    wall_map=client_store.EMPTY_MAP,
                )
            return reply_files.pick(
                raw,
                where_ok,
                reply_files.PHONE_CAPS,
                engine=engine,
                wall_turn=cur_turn,
                wall_map=wmap,
            )

        picked = await asyncio.to_thread(_pick_phone_files)
        files = [str(p) for p in picked.files]
        # 10-c review 6: each file that stays is said once (the same file
        # refused twice, or refused and also picked, is one file).
        left = reply_files.distinct_left(left_out + list(picked.left), {reply_files.file_key(p) for p in files})
        from ..providers.egress import local_only_now

        lo = bool(local_only) or local_only_now()
        if not lo and (thread_id or session_id):
            lo = bool(await asyncio.to_thread(files_back.work_is_local_only, engine, thread_id, session_id))
        where_all = " and ".join(files_back.destination_words(notifier.get(n), n) for n in names)
        if not files:
            out = PhoneSend("nothing", files_back.not_sent_line(left, [], where_all, local_only=False), left=left)
            if say_missing and left:
                line = files_back.not_sent_line(left, [], where_all, local_only=lo)
                told = await asyncio.to_thread(notifier.notify, line, names)
                if not _told(told):
                    # 10-c review 2: no destination took it, so the row says it.
                    count = files_back.not_sent_line(left, [], where_all, local_only=True)
                    out.untold = f"{count} {PHONE_NOT_TOLD}"
            return out
        if lo and not said_yes:
            of = _LOCAL_ONLY_OF.get(origin, "work")
            # 10-c review 5: the files that cannot go at all are said too, by
            # count: in the question (``say_missing``), and in the words the
            # row says when nobody could be asked.
            asked, why = await asyncio.to_thread(
                _ask_phone_first, platform, names, files, of, left, say_missing)
            what = await asyncio.to_thread(files_back.what_words, files)
            others = files_back.others_line(len(left), where_all)
            also = f" {others}" if others else ""
            if asked:
                return PhoneSend("asked", f"This {of} is Local only, so {what} waits for a Send on the phone.{also}",
                                 left=left, asked=asked)
            return PhoneSend("kept", f"This {of} is Local only, so {what} stayed on this PC: "
                                     f"{_NOBODY_ASKED.get(why, _NOBODY_ASKED['failed'])}{also}", left=left)
        results = await asyncio.to_thread(notifier.notify_file, files, names, caption=caption, chat_id=chat_id)
        out = PhoneSend("nothing", left=left)
        lines: list[str] = []
        untold: list[str] = []
        bus = event_bus if event_bus is not None else getattr(platform, "event_bus", None)
        for name in names:
            ch = notifier.get(name)
            where = files_back.destination_words(ch, name)
            went: list[str] = []
            failed: list[tuple[str, str]] = []
            for p, res in zip(files, results.get(name) or []):
                if (res or {}).get("ok"):
                    went.append(p)
                    if bus is not None:
                        try:
                            size = await asyncio.to_thread(lambda q=p: Path(q).stat().st_size)
                        except OSError:
                            size = 0
                        try:
                            await bus.publish(EventType.COMM_FILE_SENT, {
                                "channel": name, "kind": files_back.kind_word(p), "bytes": int(size)})
                        except Exception:  # noqa: BLE001 — the file went all the same
                            pass
                else:
                    why = str((res or {}).get("detail") or "it did not go")
                    failed.append((Path(p).name, why))
                    out.failed.append((where, Path(p).name, why))
            if went:
                out.sent[name] = went
                what = await asyncio.to_thread(files_back.what_words, went)
                lines.append(f"Sent {what} to {where}.")
            missing = files_back.not_sent_line(left, failed, where, local_only=False)
            if missing:
                lines.append(missing)
            if say_missing and (left or failed):
                line = files_back.not_sent_line(left, failed, where, local_only=lo)
                if line:
                    told = await asyncio.to_thread(notifier.notify, line, [name])
                    if not _told(told):
                        # 10-c review 2: no destination took it, so the row says it.
                        count = files_back.not_sent_line(left, failed, where, local_only=True)
                        untold.append(f"{count} {PHONE_NOT_TOLD}")
        out.status = "sent" if out.sent else "nothing"
        out.words = "\n".join(dict.fromkeys(lines))
        out.untold = " ".join(dict.fromkeys(untold))
        return out
    except Exception:  # noqa: BLE001 — a send never breaks its caller
        log.warning("send to phone: the files could not be sent", exc_info=True)
        if out is not None and out.sent:
            # 10-c review 2: some went before the fault; the rest is said.
            out.status, out.untold = "sent", SEND_STOPPED
            return out
        return PhoneSend("nothing", "The files could not be sent to the phone; they are on this PC.",
                         untold=SEND_STOPPED)


def run_finished(engine: Any, session_id: str) -> bool:
    """Did the run ``session_id`` finish (completed, its ledger verdict "ok"
    or "partly done")? A run that failed, was stopped, waits on the user or
    did nothing sends no files (10-b's rule). BLOCKING. Never raises: a run
    that cannot be read did not finish."""
    try:
        from ..core.db import session_scope
        from ..core.models import Session, SessionStatus
        from ..scheduling import run_outcome

        with session_scope(engine) as db:
            row = db.get(Session, session_id)
            if row is None:
                return False
            status = getattr(row.status, "value", row.status)
            verdict = getattr(row, "outcome", None)
        if str(status) != SessionStatus.COMPLETED.value:
            return False
        return run_outcome.fire_status(verdict) in (run_outcome.STATUS_OK, run_outcome.STATUS_PARTIAL)
    except Exception:  # noqa: BLE001
        log.warning("send to phone: the run's end could not be read", exc_info=True)
        return False


async def send_run_files(
    platform: Any, session_id: str, *, origin: str, destination: Any = "", local_only: bool | None = None,
) -> PhoneSend:
    """A finished run's files (read off its own ledger, ``reply_files.
    run_documents``) through :func:`send_to_phone`, with what did not go
    said on the phone. A run that did not finish sends nothing. Never raises."""
    try:
        from ..agents.reply_files import run_documents

        engine = getattr(platform, "engine", None)
        if not session_id or engine is None:
            return PhoneSend("nothing")
        if not await asyncio.to_thread(run_finished, engine, session_id):
            return PhoneSend("nothing")
        docs = await asyncio.to_thread(run_documents, engine, session_id)
        if not docs:
            return PhoneSend("nothing")
        return await send_to_phone(
            platform, docs, origin=origin, destination=destination, session_id=session_id,
            local_only=local_only, say_missing=True,
        )
    except Exception:  # noqa: BLE001
        log.warning("send to phone: a run's files could not be sent", exc_info=True)
        return PhoneSend("nothing")
