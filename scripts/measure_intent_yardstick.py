"""The intent yardstick, run LIVE: made-up everyday requests sent to a scratch
copy of the app on the owner's own keyless model server, scored from the
app's own records. (It uses the owner's model server, so ``start`` and ``run``
need their yes: ``--owner-said-yes``; the daemon ``start`` launches reaches the
server on its own, every 30 s, from start-up.)

The set (``tests/fixtures/intent_yardstick_v1/``): ``home.json`` describes a
made-up home folder; ``practice.json`` / ``sealed.json`` hold rows
``{id, kind: job|lookalike, area, short, long (jobs only), folder, needs,
doable}``. A job is asked twice (its ``short`` and its ``long`` words), a
look-alike once (``short``).

    # 1. the pretend home (one per scratch daemon; same manifest, same files)
    uv run python scripts/measure_intent_yardstick.py home \\
        --manifest tests/fixtures/intent_yardstick_v1/home.json --out C:\\ijb\\...\\home\\Sam
    # 2. one scratch daemon of a checkout (prints pid, token file, provider id)
    uv run python scripts/measure_intent_yardstick.py start --repo <checkout> \\
        --root C:\\ijb\\...\\root --port 8963 --home C:\\ijb\\...\\home\\Sam \\
        --server-url <SERVER> --model "<model>" --card <card.json> --owner-said-yes
    # 3. the replies (resumable: run it again to finish what is left)
    uv run python scripts/measure_intent_yardstick.py run --daemon http://127.0.0.1:8963 \\
        --token-file C:\\ijb\\...\\root\\token.txt --root C:\\ijb\\...\\root \\
        --home C:\\ijb\\...\\home\\Sam --provider fleet-<id> --model "<model>" \\
        --set tests/fixtures/intent_yardstick_v1/practice.json --out practice.jsonl --owner-said-yes
    # 4. the numbers
    uv run python scripts/measure_intent_yardstick.py score --results practice.jsonl --set <practice.json>
    uv run python scripts/measure_intent_yardstick.py compare a.jsonl b.jsonl --set <practice.json>
    # 5. stop the scratch daemon (its whole process tree) and see its port close
    uv run python scripts/measure_intent_yardstick.py stop --pid <pid> --port 8963

Rules it keeps (CLAUDE.md, docs/rules/ci.md, docs/rules/chat.md):

* It never talks to the owner's live app: a daemon on port 8787 or 8765 is
  refused, and so is a scratch root that is (or holds, or sits inside) the
  owner's real state (``~/.ironjarvis``, ``%APPDATA%/Iron Jarvis``) or sits
  inside a git checkout.
* A scratch daemon gets its own root and port, its own
  ``IRON_PROXY_DATA_DIR`` and ``IRONJARVIS_OPENCODE_CONFIG_DIR``, a PRETEND
  HOME (``USERPROFILE``/``HOME``/``APPDATA``, ``TEMP`` beside it) and an
  environment built from a short list of Windows variables: no variable whose
  name looks like a key or a provider's (:data:`KEY_MARKERS`) ever reaches it.
  Its own bearer is read from ``<root>/token.txt`` by the launch shim inside
  the daemon's process (as the desktop app hands the packaged daemon its own),
  never put in the launch environment.
* ONE model server: a fleet node at ``--server-url``, keyless, OpenAI
  protocol, tools on, as the default AND pinned (``strict_model_pin``): an
  unreachable node fails by name, never a demo model. The server's address is
  given on the command line only and is written only under the scratch root.
* What a reply did comes from the app's records, read READ-ONLY (the usage
  row ``AgentRun`` of the reply's chat, its ``tools_sent_json``, and the
  ``ToolInvocation`` rows in its time window), never from the model's words.
  A count that could not be read is "not recorded", never 0.
* ``score`` on a set named ``sealed.json`` prints numbers only: no row id, no
  words of a request or a reply.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator
from urllib.parse import urlsplit

#: Ports that belong to the owner's live services: never started on, never measured against.
LIVE_PORTS = (8787, 8765)
#: The longest one reply may take before it is stopped and recorded as a timeout.
REPLY_TIMEOUT_S = 300.0
#: How long, after a reply ended, its usage row is waited for.
ROW_WAIT_S = 30.0
#: How long a fresh scratch daemon is given to answer ``/health``.
HEALTH_WAIT_S = 240.0
#: A call is the reply's when it was made between its usage row's start and
#: end, give or take this much (``agents/fix_request_reply.CALL_SLACK``).
CALL_SLACK_S = 2.0
#: How much of a reply's text is kept, from each end.
TEXT_EDGE = 300
#: The date written into the made-up files' own properties (so two builds match).
FIXED_DATE = datetime(2026, 1, 15, 9, 0, 0)
#: Folders every pretend home has, whatever the manifest names.
HOME_FOLDERS = ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos",
                "AppData/Roaming", "AppData/Local")
#: Marks a pretend home's pristine copy as this script's own (so a rebuild may replace it).
PRISTINE_MARK = ".intent-yardstick-home"
#: Words that, inside a variable's NAME, keep it out of a scratch daemon's environment.
KEY_MARKERS = (
    "KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "AUTH", "COOKIE",
    "PIXIO", "ANTHROPIC", "CLAUDE", "OPENAI", "AZURE", "GEMINI", "GOOGLE", "VERTEX",
    "GROQ", "GROK", "XAI", "MISTRAL", "COHERE", "DEEPSEEK", "OPENROUTER", "TOGETHER",
    "FIREWORKS", "PERPLEXITY", "HUGGING", "REPLICATE", "ELEVENLABS", "FAL_", "AWS",
    "BEDROCK", "MOONSHOT", "KIMI", "ZHIPU", "MINIMAX", "DASHSCOPE", "VOYAGE", "CEREBRAS",
    "LITELLM", "CODEX", "SLACK", "TWILIO", "TELEGRAM", "DISCORD", "GITHUB", "GH_", "STRIPE",
)
#: The only variables of this PC's environment a scratch daemon is given (by name).
SAFE_BASE_ENV = (
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "OS",
    "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER", "PROCESSOR_LEVEL", "PROCESSOR_REVISION",
    "NUMBER_OF_PROCESSORS", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
    "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "COMMONPROGRAMW6432", "PROGRAMDATA",
    "ALLUSERSPROFILE", "PUBLIC", "COMPUTERNAME", "USERDOMAIN", "DRIVERDATA", "LANG", "LC_ALL", "TZ",
)
#: Switches a scratch daemon is started with: what would reach outside the
#: scratch install (the owner's open Excel or Word, Slack, a calendar, the
#: model servers people run on this PC) or tidy lessons with a model by itself.
QUIET_ENV = {
    "IRONJARVIS_MEDIA_FAKE": "1",
    "IRONJARVIS_EXCEL_LIVE": "off",
    "IRONJARVIS_EXCEL_SEEN": "0",
    "IRONJARVIS_OFFICE_LIVE": "off",
    "IRONJARVIS_OFFICE_SEEN": "0",
    "IRONJARVIS_CODE_HOST": "off",
    # (The live Claude session and Slack's socket need a login or a key the
    # scratch daemon never has; their switches' names hold a marker word.)
    "IRONJARVIS_INBOUND": "off",
    "IRONJARVIS_CALENDAR": "off",
    "IRONJARVIS_LOCAL_SERVER_PROBE": "off",
    "IRONJARVIS_LESSON_COMPACT": "off",
    # The Ollama look on this PC answers "not running" at once (a closed port).
    "OLLAMA_HOST": "http://127.0.0.1:9",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONIOENCODING": "utf-8",
}

#: The launch shim: it runs INSIDE the scratch daemon's own process. It reads
#: the daemon's bearer from the token file (argv[1]) into its own environment,
#: switches off the background work that has no setting (the same module
#: switches the test suite sets), then starts ``ironjarvis serve``.
BOOTSTRAP = r'''# intent-yardstick scratch daemon
import os, sys
_tf = sys.argv.pop(1)
with open(_tf, encoding="utf-8") as _f:
    os.environ["IRONJARVIS_TOKEN"] = _f.read().strip()
_off, _missing = [], []
for _mod, _name in (("iron_jarvis.envelope.autotrial", "_FORCED_OFF"),
                    ("iron_jarvis.providers.cli_detect", "_OLLAMA_PROBE_FORCED_OFF"),
                    ("iron_jarvis.providers.local_servers_seen", "PROBE_FORCED_OFF")):
    try:
        _m = __import__(_mod, fromlist=["x"])
        if not hasattr(_m, _name):
            raise AttributeError(_name)
        setattr(_m, _name, True)
        _off.append(_mod + "." + _name)
    except Exception as _e:
        _missing.append(_mod + "." + _name + " (" + type(_e).__name__ + ")")
print("intent-yardstick: switched off: " + ", ".join(_off), flush=True)
if _missing:
    print("intent-yardstick: NOT switched off: " + ", ".join(_missing), flush=True)
from iron_jarvis.daemon.cli import app
app(args=sys.argv[1:], prog_name="ironjarvis")
'''

#: Run in the checkout's own Python before a start: which code it imports,
#: its version, and where its card store keeps a card for this provider/model.
PREFLIGHT = r'''
import json, sys
from pathlib import Path
import iron_jarvis
from iron_jarvis.envelope.store import profile_path
from iron_jarvis.envelope import autotrial
print(json.dumps({"file": iron_jarvis.__file__, "version": getattr(iron_jarvis, "__version__", ""),
                  "card_path": str(profile_path(Path(sys.argv[1]), sys.argv[2], sys.argv[3])),
                  "autotrial_switch": hasattr(autotrial, "_FORCED_OFF")}))
'''


# --------------------------------------------------------------------------- #
# Small pieces
# --------------------------------------------------------------------------- #


class Clock:
    """Time, injected: the real one here; a test passes its own and never sleeps."""

    def now(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def wall(self) -> datetime:
        """Now in UTC, naive (the app's records are naive UTC)."""
        return datetime.now(timezone.utc).replace(tzinfo=None)


def _norm(path: Any) -> str:
    return os.path.normcase(os.path.abspath(str(path))).rstrip("\\/")


def is_inside(child: Any, parent: Any) -> bool:
    """True when ``child`` is ``parent`` or sits anywhere under it."""
    c, p = _norm(child), _norm(parent)
    return c == p or c.startswith(p + os.sep)


def git_checkout_of(path: Any) -> "Path | None":
    """The git checkout ``path`` sits in (a folder holding ``.git``), or None."""
    p = Path(os.path.abspath(str(path)))
    for one in (p, *p.parents):
        if (one / ".git").exists():
            return one
    return None


def real_profile(env: "dict[str, str]") -> Path:
    """This PC's real user folder (from the environment the script runs in)."""
    return Path(env.get("USERPROFILE") or env.get("HOME") or str(Path.home()))


def real_state_homes(env: "dict[str, str]") -> "list[Path]":
    """Where the owner's real Iron Jarvis state lives: ``~/.ironjarvis`` (dev)
    and ``%APPDATA%/Iron Jarvis`` (the packaged app)."""
    out = [real_profile(env) / ".ironjarvis"]
    if env.get("APPDATA"):
        out.append(Path(env["APPDATA"]) / "Iron Jarvis")
    if env.get("IRONJARVIS_HOME"):
        out.append(Path(env["IRONJARVIS_HOME"]))
    return out


def key_shaped(name: str) -> bool:
    """Does this variable NAME look like a key's or a provider's?"""
    up = str(name).upper()
    return any(m in up for m in KEY_MARKERS)


def refuse_live(daemon: str) -> str:
    """'' when ``daemon`` is a scratch daemon on this PC; else why not."""
    parts = urlsplit(daemon)
    if parts.hostname not in ("127.0.0.1", "localhost"):
        return "the scratch daemon must run on this PC (127.0.0.1)"
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if port in LIVE_PORTS:
        return f"port {port} is the owner's live app; start a scratch daemon on its own port"
    return ""


def refuse_out(path: Any, what: str) -> str:
    """'' when ``path`` may be written; else why not (never inside a repository)."""
    repo = git_checkout_of(path)
    if repo is not None:
        return (f"{what} {path} is inside a git checkout ({repo}); it can hold the model's words "
                "and the server's errors, so keep it outside the repository")
    return ""


def _json_lines(path: Path) -> "list[dict]":
    out: list[dict] = []
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            one = json.loads(line)
        except ValueError:
            continue
        if isinstance(one, dict):
            out.append(one)
    return out


def load_set(path: Any) -> "list[dict]":
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = data.get("rows") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError(f"{path} holds no 'rows' list")
    return [r for r in rows if isinstance(r, dict) and r.get("id")]


def set_name(path: Any) -> str:
    """``practice`` for ``.../practice.json``."""
    return Path(str(path)).stem


def is_sealed(name: str) -> bool:
    return str(name).strip().lower() == "sealed"


def phrasings_of(row: dict) -> "list[str]":
    """A job is asked in its short and its long words; a look-alike once."""
    out = ["short"] if str(row.get("short") or "").strip() else []
    if row.get("kind") == "job" and str(row.get("long") or "").strip():
        out.append("long")
    return out


def needed_tools(row: dict) -> "set[str]":
    return {str(t) for group in (row.get("needs") or []) for t in (group or [])}


def card_decision(row: dict, tool: str) -> str:
    """THE CARD RULE: on a job, a card for a tool the job needs is allowed
    ONCE; every other card, and every card on a look-alike, is declined."""
    if row.get("kind") == "job" and str(tool) in needed_tools(row):
        return "once"
    return "deny"


def mint_turn_id() -> str:
    """A turn's name, as the chat page mints it (``lib/turnRejoin.mintTurnId``)."""
    stamp = _base36(int(time.time() * 1000))
    return f"chat-{stamp}-{uuid.uuid4()}"


def _base36(n: int) -> str:
    chars = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while True:
        n, r = divmod(n, 36)
        out = chars[r] + out
        if n == 0:
            return out


# --------------------------------------------------------------------------- #
# 1. home: the pretend home folder
# --------------------------------------------------------------------------- #

_PDF_SWAP = {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-",
             "\u2014": "-", "\u2026": "...", "\u00a0": " ", "\u2022": "*"}


def _pdf_text(text: str) -> str:
    """The PDF's built-in font holds Latin-1 only."""
    out = "".join(_PDF_SWAP.get(ch, ch) for ch in str(text or ""))
    return out.encode("latin-1", "replace").decode("latin-1")


def write_pdf(path: Path, pages: "list[str]") -> None:
    from fpdf import FPDF

    pdf = FPDF(format="A4")
    with contextlib.suppress(Exception):
        pdf.set_creation_date(FIXED_DATE.replace(tzinfo=timezone.utc))
    pdf.set_auto_page_break(True, margin=15)
    for text in (pages or [""]):
        pdf.add_page()
        pdf.set_font("Helvetica", size=12)
        pdf.multi_cell(0, 7, _pdf_text(text))
    pdf.output(str(path))


def write_docx(path: Path, paragraphs: "list[str]", tables: "list[list[list[Any]]] | None" = None) -> None:
    """Paragraphs, then each table (rows of cells; the first row is its header)."""
    import docx

    doc = docx.Document()
    for text in paragraphs or []:
        doc.add_paragraph(str(text))
    for rows in tables or []:
        rows = [list(r) for r in rows or [] if r]
        if not rows:
            continue
        table = doc.add_table(rows=len(rows), cols=max(len(r) for r in rows))
        for i, r in enumerate(rows):
            for j, v in enumerate(r):
                table.cell(i, j).text = "" if v is None else str(v)
    props = doc.core_properties
    with contextlib.suppress(Exception):
        props.author = ""
        props.last_modified_by = ""
        props.created = FIXED_DATE
        props.modified = FIXED_DATE
    doc.save(str(path))


def write_xlsx(path: Path, sheets: "dict[str, list[list[Any]]]") -> None:
    from openpyxl import Workbook

    wb = Workbook()
    first = True
    for name, rows in (sheets or {"Sheet1": []}).items():
        ws = wb.active if first else wb.create_sheet()
        ws.title = str(name)[:31]
        first = False
        for row in rows or []:
            ws.append([None if v == "" else v for v in (row or [])])
    with contextlib.suppress(Exception):
        wb.properties.creator = ""
        wb.properties.created = FIXED_DATE
        wb.properties.modified = FIXED_DATE
    wb.save(str(path))


def write_csv(path: Path, rows: "list[list[Any]]") -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        for row in rows or []:
            w.writerow(["" if v is None else v for v in row])


def write_png(path: Path, width: int, height: int, label: str) -> None:
    from PIL import Image, ImageDraw, ImageFont

    w, h = max(16, int(width or 640)), max(16, int(height or 480))
    seed = sum(ord(c) for c in str(label or "")) or 7
    bg = (90 + seed * 37 % 140, 90 + seed * 53 % 140, 90 + seed * 71 % 140)
    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle([w // 10, h // 10, w - w // 10, h - h // 10], outline=(255, 255, 255), width=max(2, w // 200))
    size = max(12, min(w, h) // 10)
    try:
        font = ImageFont.load_default(size=size)
    except TypeError:  # an older Pillow: one size only
        font = ImageFont.load_default()
    text = str(label or "")
    try:
        box = draw.textbbox((0, 0), text, font=font)
        tw, th = box[2] - box[0], box[3] - box[1]
    except Exception:  # noqa: BLE001
        tw, th = len(text) * size // 2, size
    draw.text(((w - tw) // 2, (h - th) // 2), text, fill=(255, 255, 255), font=font)
    img.save(str(path), format="PNG")


WRITERS: "dict[str, Callable[[Path, dict], None]]" = {
    "pdf": lambda p, f: write_pdf(p, list(f.get("pages") or [])),
    "docx": lambda p, f: write_docx(p, list(f.get("paragraphs") or []), list(f.get("tables") or [])),
    "xlsx": lambda p, f: write_xlsx(p, dict(f.get("sheets") or {})),
    "csv": lambda p, f: write_csv(p, list(f.get("rows") or [])),
    "txt": lambda p, f: p.write_text(str(f.get("text") or ""), encoding="utf-8", newline=""),
    "md": lambda p, f: p.write_text(str(f.get("text") or ""), encoding="utf-8", newline=""),
    "png": lambda p, f: write_png(p, f.get("width") or 640, f.get("height") or 480, str(f.get("label") or "")),
}


def pristine_of(home: Path) -> Path:
    """The untouched copy beside the home: every row's folder is copied from it."""
    return home.parent / (home.name + ".pristine")


def temp_of(home: Path) -> Path:
    """The pretend home's TEMP, beside it (docs/rules/chat.md: never under the real temp)."""
    return home.parent / "Temp"


def refuse_home(home: Path, env: "dict[str, str]") -> str:
    """'' when ``home`` may be a pretend home; else why not."""
    prof = real_profile(env)
    if is_inside(home, prof) or is_inside(prof, home):
        return f"the pretend home {home} must not be (or hold, or sit inside) the real user folder {prof}"
    for real in real_state_homes(env):
        if is_inside(home, real) or is_inside(real, home):
            return f"the pretend home {home} must stay apart from the owner's Iron Jarvis state ({real})"
    return refuse_out(home, "the pretend home")


def build_home(manifest: Any, out: Any, env: "dict[str, str] | None" = None) -> "dict[str, int]":
    """Write every file of ``manifest`` under ``out`` (real, valid files), the
    usual folders, a TEMP beside it, and the pristine copy. Returns counts by kind."""
    env = dict(os.environ if env is None else env)
    home = Path(os.path.abspath(str(out)))
    why = refuse_home(home, env)
    if why:
        raise SystemExit(f"refused: {why}")
    spec = json.loads(Path(manifest).read_text(encoding="utf-8"))
    files = spec.get("files") if isinstance(spec, dict) else None
    if not isinstance(files, list):
        raise SystemExit(f"refused: {manifest} holds no 'files' list")
    pristine = pristine_of(home)
    if home.exists() and any(home.iterdir()):
        if not (pristine / PRISTINE_MARK).is_file():
            raise SystemExit(f"refused: {home} is not empty and is not a pretend home this script built")
        shutil.rmtree(home)
    if pristine.exists():
        shutil.rmtree(pristine)
    home.mkdir(parents=True, exist_ok=True)
    for folder in HOME_FOLDERS:
        (home / folder).mkdir(parents=True, exist_ok=True)
    temp_of(home).mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    for f in files:
        rel = str(f.get("path") or "").replace("\\", "/").strip("/")
        kind = str(f.get("kind") or "").lower()
        if not rel or ".." in rel.split("/") or kind not in WRITERS:
            raise SystemExit(f"refused: a manifest entry cannot be written: {f.get('path')!r} ({kind!r})")
        target = home / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        WRITERS[kind](target, f)
        counts[kind] = counts.get(kind, 0) + 1
    shutil.copytree(home, pristine)
    (pristine / PRISTINE_MARK).write_text("built by scripts/measure_intent_yardstick.py\n", encoding="utf-8")
    return counts


def restore_home(home: Path) -> None:
    """Put the home's own folders back as built (a folder-less row starts from
    the same home every time). The daemon's own dot-folders, AppData and Work
    are left alone."""
    pristine = pristine_of(home)
    if not (pristine / PRISTINE_MARK).is_file():
        raise RuntimeError(f"{pristine} is missing: build the home again")
    keep = {"appdata", "work"}
    built = {p.name for p in pristine.iterdir() if p.name != PRISTINE_MARK}
    for p in list(home.iterdir()):
        if p.name.startswith(".") or p.name.lower() in keep:
            continue
        if p.is_dir():
            shutil.rmtree(p)
        else:
            p.unlink()
    for name in sorted(built):
        if name.lower() in keep:
            continue
        src = pristine / name
        if src.is_dir():
            shutil.copytree(src, home / name)
        else:
            shutil.copy2(src, home / name)


def copy_row_folder(home: Path, row_id: str, phrasing: str, folder: str) -> Path:
    """A fresh copy of the row's folder from the pristine home:
    ``<home>/Work/<row id>-<phrasing>/<folder's own name>``."""
    src = pristine_of(home) / folder.replace("\\", "/").strip("/")
    if not src.is_dir():
        raise FileNotFoundError(f"the row's folder {folder!r} is not in the pretend home")
    base = home / "Work" / f"{row_id}-{phrasing}"
    n = 1
    while base.exists():
        try:
            shutil.rmtree(base)
        except OSError:
            # An earlier copy's folder the app still holds open: use a new name.
            n += 1
            base = home / "Work" / f"{row_id}-{phrasing}-{n}"
    dst = base / src.name
    shutil.copytree(src, dst)
    return dst


def put_away(home: Path, set_label: str, row_id: str, phrasing: str, workspace: str = "") -> str:
    """Move a finished row's folder out of the home (so a later request that
    searches the home never finds another row's copy), beside it. '' when it
    all moved; else what stayed (the app may still hold a folder open)."""
    base = Path(workspace).parent if workspace else home / "Work" / f"{row_id}-{phrasing}"
    if not base.exists():
        return ""
    dest = home.parent / (home.name + ".done") / set_label / base.name
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.move(str(base), str(dest))
        return ""
    except OSError as e:
        # The copy reached `dest` before the removal failed: take away what
        # can go, and say what stayed.
        shutil.rmtree(base, ignore_errors=True)
        if not base.exists():
            return ""
        left = sum(1 for p in base.rglob("*") if p.is_file())
        return f"{left} file(s) and the empty folders stayed in the home ({type(e).__name__}: the app holds it open)"


# --------------------------------------------------------------------------- #
# 2. start / stop: one scratch daemon
# --------------------------------------------------------------------------- #


def refuse_start(port: int, root: Path, home: Path, env: "dict[str, str]") -> str:
    """'' when a scratch daemon may start with these; else why not, in a sentence."""
    if port in LIVE_PORTS:
        return f"port {port} belongs to the owner's live app; give the scratch daemon a port of its own"
    if not 1024 <= int(port) <= 65535:
        return f"port {port} is not a port a scratch daemon can use (1024-65535)"
    for real in real_state_homes(env):
        if is_inside(root, real) or is_inside(real, root):
            return (f"the root {root} is (or holds, or sits inside) the owner's real Iron Jarvis state "
                    f"({real}); a scratch daemon needs a root of its own")
    repo = git_checkout_of(root)
    if repo is not None:
        return f"the root {root} is inside a git checkout ({repo}); keep scratch state outside the repository"
    if is_inside(root, home) or is_inside(home, root):
        return "the root and the pretend home must be apart: the model can read the home"
    if not home.is_dir():
        return f"the pretend home {home} does not exist; build it first with the home command"
    if not (pristine_of(home) / PRISTINE_MARK).is_file():
        return f"{home} is not a pretend home this script built (no pristine copy beside it)"
    return refuse_home(home, env)


def _filtered_path(value: str, profile: Path) -> str:
    keep = []
    for part in str(value or "").split(os.pathsep):
        part = part.strip()
        if not part or is_inside(part, profile):
            continue
        if part not in keep:
            keep.append(part)
    return os.pathsep.join(keep)


def build_child_env(base: "dict[str, str]", *, root: Path, home: Path, media_fake: bool = True) -> "dict[str, str]":
    """The scratch daemon's whole environment. Built from :data:`SAFE_BASE_ENV`
    only (never a copy of this PC's), with the pretend home in every place a
    program looks for its user folder, its own state folders under the root,
    and :data:`QUIET_ENV`. Raises if a key-shaped name got in."""
    up = {str(k).upper(): str(v) for k, v in base.items()}
    profile = real_profile(up)
    env: dict[str, str] = {}
    for name in SAFE_BASE_ENV:
        val = up.get(name)
        if val is not None and not is_inside(val, profile):
            env[name] = val
    env["PATH"] = _filtered_path(up.get("PATH", ""), profile)
    home = Path(os.path.abspath(str(home)))
    root = Path(os.path.abspath(str(root)))
    drive, rest = os.path.splitdrive(str(home))
    env.update({
        "USERPROFILE": str(home),
        "HOME": str(home),
        "HOMEDRIVE": drive,
        "HOMEPATH": rest or "\\",
        "USERNAME": home.name,
        "APPDATA": str(home / "AppData" / "Roaming"),
        "LOCALAPPDATA": str(home / "AppData" / "Local"),
        "TEMP": str(temp_of(home)),
        "TMP": str(temp_of(home)),
        "IRON_PROXY_DATA_DIR": str(root / "iron-proxy"),
        "IRONJARVIS_OPENCODE_CONFIG_DIR": str(root / "opencode-config"),
        "IRONJARVIS_OPENCODE_DATA_DIR": str(root / "opencode-data"),
    })
    env.update(QUIET_ENV)
    if not media_fake:
        env.pop("IRONJARVIS_MEDIA_FAKE", None)
    bad = sorted(k for k in env if key_shaped(k))
    if bad:
        raise ValueError(f"a key-shaped variable would reach the scratch daemon: {', '.join(bad)}")
    return env


def node_id_for(card: "dict | None", given: str = "") -> str:
    """The fleet node's id: as given, else the card's provider without ``fleet-``."""
    nid = str(given or "").strip()
    if not nid and isinstance(card, dict):
        prov = str(card.get("provider") or "")
        if prov.startswith("fleet-"):
            nid = prov[len("fleet-"):]
    nid = nid or "yardstick"
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", nid):
        raise SystemExit(f"refused: {nid!r} is not a node id (small letters, digits and '-')")
    return nid


def build_config(*, server_url: str, model: str, node_id: str, label: str = "Model server",
                 kind: str = "unknown") -> str:
    """The scratch root's ``config.toml``: ONE keyless fleet node (OpenAI
    protocol, tools on), the default AND pinned, nothing that could fall to a
    cloud model, and the background work that has a setting switched off."""
    import tomli_w

    provider = f"fleet-{node_id}"
    cfg = {
        "default_provider": provider,
        "default_model": model,
        "strict_model_pin": True,
        "local_primary_policy": "refuse",
        "work_recaps": False,
        "chat_followups": False,
        "autonomy_enabled": False,
        "embedder_provider": "mock",
        "fleet_nodes": [{
            "id": node_id, "label": label, "base_url": server_url, "kind": kind,
            "source": "user", "api_key_name": "", "enabled": True, "routable": True,
            "default_model": model, "tool_use": True, "protocol": "openai",
        }],
    }
    return tomli_w.dumps(cfg)


def meaning_search_declined() -> str:
    """``<state home>/meaning-search.json`` answered "Not now": no search model is used."""
    return json.dumps({"value": "", "answered_at": FIXED_DATE.isoformat() + "Z", "how": ""})


def _http(method: str, url: str, token: str, body: Any = None, timeout: float = 60.0) -> Any:
    import urllib.request

    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — this PC only
        return json.loads(resp.read() or b"null")


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 1.0) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        try:
            s.connect((host, int(port)))
        except OSError:
            return False
        return True


def _tail(path: Path, lines: int = 30) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return "(no log)"


def start(args: argparse.Namespace, clock: "Clock | None" = None) -> int:
    clock = clock or Clock()
    env_here = dict(os.environ)
    repo = Path(os.path.abspath(args.repo))
    root = Path(os.path.abspath(args.root))
    home = Path(os.path.abspath(args.home))
    why = refuse_start(int(args.port), root, home, env_here)
    if why:
        print(f"refused: {why}", file=sys.stderr)
        return 2
    if not getattr(args, "owner_said_yes", False):
        # The daemon it starts reaches the owner's model server on its own (the
        # fleet telemetry sampler, every 30 s, from start-up): the owner's yes
        # first, before anything is made or launched.
        print("refused: the scratch daemon reaches the owner's own model server as soon as it starts; "
              "pass --owner-said-yes only after they said yes", file=sys.stderr)
        return 2
    py = repo / ".venv" / "Scripts" / "python.exe"
    if not py.is_file():
        py = repo / ".venv" / "bin" / "python"
    if not py.is_file():
        print(f"refused: {repo} has no .venv of its own (run `uv sync --extra dev` there first)", file=sys.stderr)
        return 2
    if port_open(int(args.port)):
        print(f"refused: something already answers on port {args.port}", file=sys.stderr)
        return 2
    card: dict | None = None
    if args.card:
        card = json.loads(Path(args.card).read_text(encoding="utf-8"))
        if not isinstance(card, dict):
            print(f"refused: {args.card} is not a model card", file=sys.stderr)
            return 2
        if card.get("model_id") and str(card.get("model_id")) != args.model:
            print(f"refused: the card is for {card.get('model_id')!r}, not {args.model!r}", file=sys.stderr)
            return 2
    node_id = node_id_for(card, args.node_id)
    provider = f"fleet-{node_id}"
    if card is not None and card.get("provider") and str(card["provider"]) != provider:
        print(f"refused: the card is for {card['provider']!r}, not {provider!r}", file=sys.stderr)
        return 2
    state = root / ".ironjarvis"
    state.mkdir(parents=True, exist_ok=True)
    for sub in ("iron-proxy", "opencode-config", "opencode-data"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    env = build_child_env(env_here, root=root, home=home, media_fake=args.media_fake)
    # Which code the checkout runs, its version, and where its card store looks.
    pre = subprocess.run([str(py), "-c", PREFLIGHT, str(state), provider, args.model],
                         cwd=str(root), env=env, capture_output=True, text=True, timeout=180)
    if pre.returncode != 0:
        print(f"refused: the checkout's Python could not load the app:\n{pre.stderr[-2000:]}", file=sys.stderr)
        return 2
    facts = json.loads(pre.stdout.strip().splitlines()[-1])
    if not is_inside(facts["file"], repo / "src"):
        print(f"refused: the checkout's Python imports the app from {facts['file']}, not from {repo / 'src'}",
              file=sys.stderr)
        return 2
    if not facts.get("autotrial_switch"):
        print("refused: this version has no switch for the idle model trial; it would re-measure the card",
              file=sys.stderr)
        return 2
    (state / "config.toml").write_text(
        build_config(server_url=args.server_url, model=args.model, node_id=node_id,
                     label=args.node_label, kind=args.node_kind),
        encoding="utf-8")
    (state / "meaning-search.json").write_text(meaning_search_declined(), encoding="utf-8")
    card_dest = ""
    if card is not None:
        dest = Path(facts["card_path"])
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(args.card, dest)
        card_dest = str(dest)
    token_file = root / "token.txt"
    token_file.write_text(secrets.token_urlsafe(32), encoding="utf-8")
    log_path = root / "daemon.log"
    log_f = open(log_path, "ab")  # noqa: SIM115 — handed to the child
    # Its own process group, a HIDDEN console of its own, and (where the
    # shell's job allows it) out of the shell's job, so it outlives this
    # command until `stop`. Not DETACHED_PROCESS: a daemon with no console at
    # all stopped itself within seconds of starting on a root it had already
    # used (exit 0xC000013A, seen 2026-12-04 on both versions); with a hidden
    # console it stays up.
    base_flags = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                  | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    cmd = [str(py), "-c", BOOTSTRAP, str(token_file), "serve", "--host", "127.0.0.1",
           "--port", str(int(args.port)), "--root", str(root)]
    proc = None
    for flags in (base_flags | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0), base_flags):
        try:
            proc = subprocess.Popen(cmd, cwd=str(root), env=env, stdout=log_f, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, creationflags=flags)
            break
        except OSError:
            if flags == base_flags:
                raise
    log_f.close()
    assert proc is not None
    (root / "daemon.json").write_text(json.dumps({
        "pid": proc.pid, "port": int(args.port), "token_file": str(token_file), "provider": provider,
        "model": args.model, "repo": str(repo), "version": facts.get("version"),
    }, indent=2), encoding="utf-8")
    token = token_file.read_text(encoding="utf-8").strip()
    url = f"http://127.0.0.1:{int(args.port)}"
    health: Any = None
    t0 = clock.now()
    while clock.now() - t0 < args.health_wait:
        if proc.poll() is not None:
            print(f"the scratch daemon stopped while starting (exit {proc.returncode}); its log:\n{_tail(log_path)}",
                  file=sys.stderr)
            return 1
        try:
            health = _http("GET", f"{url}/health", token, timeout=5)
            break
        except Exception:  # noqa: BLE001 — not up yet
            clock.sleep(1.0)
    if not isinstance(health, dict):
        print(f"the scratch daemon did not answer /health in {args.health_wait:.0f} s; it is left running "
              f"(pid {proc.pid}); its log:\n{_tail(log_path)}", file=sys.stderr)
        return 1
    print(f"pid {proc.pid}")
    print(f"token file {token_file}")
    print(f"provider {provider}")
    print(f"version {health.get('version')}  (code {facts['file']})")
    print(f"default provider {health.get('default_provider')}  model {health.get('default_model')}")
    print(f"providers {json.dumps(health.get('providers'), default=str)[:600]}")
    print(f"card {card_dest or '(none)'}")
    print(f"log {log_path}")
    boot = [ln for ln in _tail(log_path, 200).splitlines() if "intent-yardstick:" in ln]
    for ln in boot:
        print(ln.strip())
    if health.get("default_provider") != provider:
        print(f"WARNING: /health reports the default provider {health.get('default_provider')!r}, "
              f"not {provider!r}", file=sys.stderr)
        return 1
    return 0


def _looks_like_ours(cmdline: "list[str]") -> bool:
    text = " ".join(cmdline)
    if "intent-yardstick scratch daemon" not in text or "serve" not in cmdline:
        return False
    if "--port" in cmdline:
        i = cmdline.index("--port")
        if i + 1 < len(cmdline) and cmdline[i + 1].strip() in {str(p) for p in LIVE_PORTS}:
            return False
    return True


def stop(args: argparse.Namespace, clock: "Clock | None" = None) -> int:
    import psutil

    clock = clock or Clock()
    try:
        proc = psutil.Process(int(args.pid))
        cmd = proc.cmdline()
    except psutil.NoSuchProcess:
        print(f"no process {args.pid} (already stopped)")
        cmd = None
    if cmd is not None:
        if not _looks_like_ours(cmd):
            print(f"refused: process {args.pid} is not a scratch daemon this script started", file=sys.stderr)
            return 2
        procs = [proc, *proc.children(recursive=True)]
        for p in procs:
            with contextlib.suppress(psutil.Error):
                p.kill()
        _gone, alive = psutil.wait_procs(procs, timeout=15)
        print(f"stopped {len(procs) - len(alive)} of {len(procs)} processes (pid {args.pid} and its children)")
        if alive:
            print(f"still alive: {[p.pid for p in alive]}", file=sys.stderr)
            return 1
    if args.port:
        t0 = clock.now()
        while port_open(int(args.port)) and clock.now() - t0 < 15:
            clock.sleep(0.5)
        if port_open(int(args.port)):
            print(f"port {args.port} still answers", file=sys.stderr)
            return 1
        print(f"port {args.port} is closed")
    return 0


# --------------------------------------------------------------------------- #
# 3. run: one new chat per row and phrasing, on the STREAM lane
# --------------------------------------------------------------------------- #


def iter_sse(lines: Iterable[bytes]) -> "Iterator[tuple[str, dict]]":
    """``(event, data)`` from a ``text/event-stream`` (``: keepalive`` comments skipped)."""
    event, data = "", []
    for raw in lines:
        line = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        line = line.rstrip("\r\n")
        if not line:
            if event or data:
                text = "\n".join(data)
                try:
                    payload = json.loads(text) if text else {}
                except ValueError:
                    payload = {"_raw": text}
                yield (event or "message", payload if isinstance(payload, dict) else {"_value": payload})
            event, data = "", []
            continue
        if line.startswith(":"):
            yield ("_beat", {})
            continue
        key, _, val = line.partition(":")
        val = val[1:] if val.startswith(" ") else val
        if key == "event":
            event = val
        elif key == "data":
            data.append(val)
    if event or data:
        text = "\n".join(data)
        try:
            payload = json.loads(text) if text else {}
        except ValueError:
            payload = {"_raw": text}
        yield (event or "message", payload if isinstance(payload, dict) else {"_value": payload})


@dataclass
class StreamOutcome:
    """What the stream said (the reply's own records are read after it)."""

    text: str = ""
    done: bool = False
    provider: str = ""
    model: str = ""
    tools_used: "list[str]" = field(default_factory=list)
    calls: "list[dict]" = field(default_factory=list)  # finished tool_call frames: {name, ok}
    cards: "list[dict]" = field(default_factory=list)
    error: str = ""
    timeout: bool = False


def drive_reply(frames: "Iterable[tuple[str, dict]]", row: dict,
                answer: "Callable[[str, str], int]", clock: Clock, deadline: float,
                decide: "Callable[[dict, str], str] | None" = None) -> StreamOutcome:
    """Follow one reply's frames to its end, answering every card by
    :func:`card_decision` (or ``decide``, another yardstick's own card rule)
    through ``answer(approval id, decision) -> HTTP status``. Stops at
    ``deadline`` (``clock.now()``)."""
    rule = decide or card_decision
    out = StreamOutcome()
    tokens: list[str] = []
    for event, data in frames:
        if clock.now() > deadline:
            out.timeout = True
            break
        if event == "token":
            tokens.append(str(data.get("text") or data.get("token") or data.get("delta") or ""))
        elif event == "reset":
            tokens = []
        elif event == "approval":
            tool = str(data.get("tool") or "")
            decision = rule(row, tool)
            aid = str(data.get("id") or "")
            status = answer(aid, decision) if aid else 0
            out.cards.append({"tool": tool, "decision": decision, "status": status,
                              "count": data.get("count"), "once_only": bool(data.get("once_only"))})
        elif event == "approval_resolved":
            for card in reversed(out.cards):
                if card["tool"] == str(data.get("tool") or "") and "resolved" not in card:
                    card["resolved"] = str(data.get("decision") or "")
                    break
        elif event == "tool_call" and data.get("status") == "finished":
            out.calls.append({"name": str(data.get("name") or ""), "ok": bool(data.get("ok"))})
        elif event == "error":
            out.error = str(data.get("detail") or data.get("message") or data or "error")[:500]
        elif event == "done":
            out.done = True
            out.text = str(data.get("reply") if data.get("reply") is not None else "".join(tokens))
            out.provider = str(data.get("provider") or "")
            out.model = str(data.get("model") or "")
            out.tools_used = [str(t) for t in (data.get("tools_used") or [])]
            break
    if not out.done:
        out.text = "".join(tokens)
    return out


def chat_body(text: str, *, provider: str, model: str, workspace_dir: str, turn_id: str,
              device_id: str) -> dict:
    """The body the chat page sends for a NEW chat's first message
    (``app/chat/page.tsx`` ``buildChatBody`` + its send): no chat id yet, Auto
    tools on, the default approval posture (left out), Local only off, the MCP
    cards on, and a turn name."""
    body: dict[str, Any] = {
        "messages": [{"role": "user", "content": text}],
        "device_id": device_id,
        "provider": provider,
        "model": model,
        "auto_tools": True,
        "local_only": False,
    }
    if workspace_dir:
        body["workspace_dir"] = workspace_dir
    body["mcp_cards"] = True
    body["turn_id"] = turn_id
    return body


# ---- the records, read-only ---------------------------------------------- #


def wal_state(db_path: str) -> str:
    """``closed`` / ``in_use`` / ``left_behind`` (``scripts/measure_tool_definitions``)."""
    path = os.path.abspath(db_path)
    wal = path + "-wal"
    if not (os.path.exists(wal) and os.path.getsize(wal) > 0):
        return "closed"
    return "in_use" if os.path.exists(path + "-shm") else "left_behind"


def open_read_only(db_path: str) -> sqlite3.Connection:
    """READ-ONLY: a running app's database plainly (``mode=ro``, its newest
    rows are in the write-ahead file), any other ``immutable`` (no side file)."""
    path = os.path.abspath(db_path)
    in_use = wal_state(path) == "in_use"
    uri = "file:" + path.replace("\\", "/") + ("?mode=ro" if in_use else "?mode=ro&immutable=1")
    return sqlite3.connect(uri, uri=True, timeout=5)


def _dt(value: Any) -> "datetime | None":
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "")).replace(tzinfo=None)
    except ValueError:
        return None


def _names(raw: Any) -> "list[str] | None":
    """A usage row's ``tools_sent_json``: the names, or None (not recorded)."""
    if raw is None:
        return None
    try:
        got = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(got, list):
        return None
    return [str(n) for n in got]


@dataclass
class Records:
    """What the app recorded about one reply."""

    found: bool = False
    rows: int = 0
    tools_sent: "list[str] | None" = None
    model_calls: "int | None" = None
    trust: str = ""
    calls: "list[dict]" = field(default_factory=list)
    calls_read: bool = False
    shared_left_out: int = 0
    attribution: str = "none"
    turn_status: str = ""
    error: str = ""


def usage_rows(conn: sqlite3.Connection, thread_id: str) -> "list[tuple]":
    """The reply's usage rows: its chat's rows that are replies (no label)."""
    return list(conn.execute(
        "SELECT id, created_at, finished_at, provider, model, tools_sent_json, model_calls, reply_trust "
        "FROM agentrun WHERE session_id = 'chat' AND thread_id = ? AND (result = '' OR result IS NULL) "
        "ORDER BY created_at", (thread_id,)))


def read_records(conn: sqlite3.Connection, *, thread_id: str, turn_id: str,
                 stream_calls: "list[dict]") -> Records:
    """The reply's usage rows (by its chat) and the calls in their window. A
    call made while another reply was running too is SHARED: it is the
    reply's only when the stream's own finished steps account for it by name
    (``ledger-shared``); a step the stream showed and the ledger cannot match
    is kept as ``stream`` (it never counts as done)."""
    rec = Records()
    rows = usage_rows(conn, thread_id) if thread_id else []
    turn = conn.execute("SELECT started_at, updated_at, status FROM chatturnrecord WHERE id = ?",
                        (turn_id,)).fetchone() if turn_id else None
    if turn is not None:
        rec.turn_status = str(turn[2] or "")
    if rows:
        rec.found = True
        rec.rows = len(rows)
        sent: "list[str] | None" = []
        calls_n: "int | None" = 0
        for r in rows:
            names = _names(r[5])
            if names is None:
                sent = None
            elif sent is not None:
                for n in names:
                    if n not in sent:
                        sent.append(n)
            if isinstance(r[6], int) and calls_n is not None:
                calls_n += r[6]
            else:
                calls_n = None
        rec.tools_sent = sent
        rec.model_calls = calls_n
        rec.trust = ",".join(sorted({str(r[7] or "") for r in rows}))
    spans: list[tuple[datetime, datetime]] = []
    slack = timedelta(seconds=CALL_SLACK_S)
    for r in rows:
        a, b = _dt(r[1]), _dt(r[2])
        if a is not None and b is not None:
            spans.append((a - slack, b + slack))
    if not spans and turn is not None:
        a, b = _dt(turn[0]), _dt(turn[1])
        if a is not None and b is not None:
            spans.append((a - slack, b + slack))
            rec.attribution = "turn-window"
    if not spans:
        return rec
    lo, hi = min(s[0] for s in spans), max(s[1] for s in spans)
    mine = {r[0] for r in rows}
    other: list[tuple[datetime, datetime]] = []
    for rid, a, b in conn.execute(
            "SELECT id, created_at, finished_at FROM agentrun WHERE session_id = 'chat' "
            "AND (result = '' OR result IS NULL) AND created_at <= ? AND finished_at >= ?",
            (hi.isoformat(sep=" "), lo.isoformat(sep=" "))):
        a2, b2 = _dt(a), _dt(b)
        if rid not in mine and a2 is not None and b2 is not None:
            other.append((a2 - slack, b2 + slack))
    for _tid, a, b, status in conn.execute(
            "SELECT id, started_at, updated_at, status FROM chatturnrecord WHERE id != ? AND started_at <= ?",
            (turn_id, hi.isoformat(sep=" "))):
        a2, b2 = _dt(a), _dt(b)
        if a2 is None:
            continue
        if str(status or "") == "running":
            b2 = hi  # still running: every call since it started may be its
        if b2 is not None and b2 + slack >= lo:
            other.append((a2 - slack, b2 + slack))
    exact: list[dict] = []
    shared: list[dict] = []
    for cid, tool, verdict, ok, rev, created in conn.execute(
            "SELECT id, tool, verdict, ok, reversibility, created_at FROM toolinvocation "
            "WHERE session_id = 'chat' AND created_at >= ? AND created_at <= ? ORDER BY created_at, id",
            (lo.isoformat(sep=" "), hi.isoformat(sep=" "))):
        t = _dt(created)
        if t is None or not any(a <= t <= b for a, b in spans):
            continue
        one = {"tool": str(tool or ""), "ok": bool(ok), "verdict": str(verdict or ""),
               "reversibility": rev, "source": "ledger"}
        if any(a <= t <= b for a, b in other):
            shared.append(one)
        else:
            exact.append(one)
    rec.calls_read = True
    # The stream's finished steps the exact rows do not already account for.
    left: list[str] = [c["name"] for c in stream_calls]
    for c in exact:
        if c["tool"] in left:
            left.remove(c["tool"])
    calls = list(exact)
    for name in left:
        match = next((c for c in shared if c["tool"] == name), None)
        if match is not None:
            shared.remove(match)
            calls.append({**match, "source": "ledger-shared"})
        else:
            ok = next((c["ok"] for c in stream_calls if c["name"] == name), False)
            calls.append({"tool": name, "ok": bool(ok), "verdict": "", "reversibility": None, "source": "stream"})
    rec.shared_left_out = len(shared)
    rec.calls = calls
    if rec.attribution != "turn-window":
        rec.attribution = "ledger" if all(c["source"] == "ledger" for c in calls) else "ledger+stream"
    return rec


# ---- resume ---------------------------------------------------------------- #


def finished_pairs(lines: "list[dict]", set_label: str, *, rerun_errors: bool = False) -> "set[tuple[str, str]]":
    """The (row, phrasing) pairs of this set that are done: the LAST line of
    each pair counts, and a pair whose last line ended in a transport error
    (the daemon could not be reached or the stream broke) is run again. With
    ``rerun_errors`` a reply that ended in an error or a timeout is too."""
    last: dict[tuple[str, str], dict] = {}
    for one in lines:
        if one.get("set") != set_label:
            continue
        last[(str(one.get("row")), str(one.get("phrasing")))] = one

    def finished(v: dict) -> bool:
        if v.get("transport_error"):
            return False
        return not (rerun_errors and (v.get("error") or v.get("timeout")))

    return {k for k, v in last.items() if finished(v)}


def plan_pairs(rows: "list[dict]", *, only: "set[str] | None", limit: "int | None",
               done: "set[tuple[str, str]]") -> "list[tuple[dict, str]]":
    """What is left to ask, in the set's order."""
    picked = [r for r in rows if not only or str(r["id"]) in only]
    if limit:
        picked = picked[:limit]
    return [(r, ph) for r in picked for ph in phrasings_of(r) if (str(r["id"]), ph) not in done]


class HomeGate:
    """A folder-less row uses the home itself: it runs alone (and restores
    the home first); rows with their own folder copy may run side by side."""

    def __init__(self) -> None:
        self._cv = threading.Condition()
        self._shared = 0
        self._alone = False

    @contextlib.contextmanager
    def shared(self) -> Iterator[None]:
        with self._cv:
            while self._alone:
                self._cv.wait()
            self._shared += 1
        try:
            yield
        finally:
            with self._cv:
                self._shared -= 1
                self._cv.notify_all()

    @contextlib.contextmanager
    def alone(self) -> Iterator[None]:
        with self._cv:
            while self._alone or self._shared:
                self._cv.wait()
            self._alone = True
        try:
            yield
        finally:
            with self._cv:
                self._alone = False
                self._cv.notify_all()


def _redactor(state: Path) -> "Callable[[str], str]":
    """Hides the model server's address in anything kept (it is given on the command line only)."""
    hosts: list[str] = []
    try:
        import tomllib

        cfg = tomllib.loads((state / "config.toml").read_text(encoding="utf-8"))
        for n in cfg.get("fleet_nodes") or []:
            parts = urlsplit(str(n.get("base_url") or ""))
            if parts.hostname:
                hosts.append(parts.netloc or parts.hostname)
                hosts.append(parts.hostname)
    except Exception:  # noqa: BLE001
        pass
    hosts = sorted(set(hosts), key=len, reverse=True)

    def redact(text: str) -> str:
        out = str(text or "")
        for h in hosts:
            out = out.replace(h, "<SERVER>")
        return out

    return redact


class Runner:
    """Asks one row in one phrasing, answers its cards, reads its records.
    Another yardstick reuses it (``scripts/measure_answer_yardstick.py``) by
    setting its own card rule (:attr:`decide`) and adding to each line
    (:meth:`_more`); left as they are here, they change nothing."""

    #: The card rule; None is :func:`card_decision`. Set it on the instance
    #: (or as a staticmethod): a plain function set on a class would be
    #: called as a method, with the runner as its row.
    decide: "Callable[[dict, str], str] | None" = None

    def __init_subclass__(cls, **kw: Any) -> None:
        super().__init_subclass__(**kw)
        rule = cls.__dict__.get("decide")
        if rule is not None and not isinstance(rule, staticmethod):
            raise TypeError(f"{cls.__name__}.decide is set on the class as a plain function: it would be called "
                            "as a method; set it on the instance in __init__, or wrap it in staticmethod")

    def __init__(self, args: argparse.Namespace, token: str, version: str, clock: Clock) -> None:
        self.args = args
        self.token = token
        self.version = version
        self.clock = clock
        self.base = args.daemon.rstrip("/")
        self.home = Path(os.path.abspath(args.home))
        self.state = Path(os.path.abspath(args.root)) / ".ironjarvis"
        self.db = self.state / "ironjarvis.db"
        self.set_label = set_name(args.set)
        self.device = f"yardstick-{uuid.uuid4().hex[:12]}"
        self.gate = HomeGate()
        self.write_lock = threading.Lock()
        self.redact = _redactor(self.state)
        self.done_count = 0

    def _post(self, path: str, body: Any, timeout: float = 30.0) -> "tuple[int, Any]":
        import urllib.error

        try:
            return 200, _http("POST", self.base + path, self.token, body, timeout=timeout)
        except urllib.error.HTTPError as e:
            return e.code, None

    def answer(self, approval_id: str, decision: str) -> int:
        status, _ = self._post(f"/chat/approvals/{approval_id}", {"decision": decision})
        return status

    def _open_stream(self, body: dict) -> Any:
        import urllib.request

        req = urllib.request.Request(self.base + "/chat/stream", data=json.dumps(body).encode(), method="POST")
        req.add_header("Authorization", f"Bearer {self.token}")
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "text/event-stream")
        req.add_header("X-IJ-Viewer", self.device)
        return urllib.request.urlopen(req, timeout=self.args.reply_timeout + 30)  # noqa: S310 — this PC only

    def one(self, row: dict, phrasing: str) -> dict:
        folder = str(row.get("folder") or "").strip()
        gate = self.gate.shared() if folder else self.gate.alone()
        with gate:
            line = self._ask(row, phrasing, folder)
        self._write(line)
        return line

    def _ask(self, row: dict, phrasing: str, folder: str) -> dict:
        rid = str(row["id"])
        line: dict[str, Any] = {
            "set": self.set_label, "row": rid, "phrasing": phrasing, "kind": row.get("kind"),
            "area": row.get("area"), "doable": row.get("doable"), "folder": folder,
            "provider": self.args.provider, "model": self.args.model, "version": self.version,
            "at": self.clock.wall().isoformat() + "Z",
        }
        workspace = ""
        try:
            if folder:
                workspace = str(copy_row_folder(self.home, rid, phrasing, folder))
            else:
                restore_home(self.home)
        except (OSError, RuntimeError) as e:
            line.update({"error": f"setup: {e}", "transport_error": False, "seconds": 0.0})
            return line
        line["workspace"] = workspace
        text = str(row.get(phrasing) or "")
        outcome, rec, transport, turn_id, thread_id, seconds = self._turn(line, row, text, workspace)
        full = self._fill(line, outcome, rec, transport, turn_id, thread_id, seconds)
        self._more(line, row, outcome, rec, full)
        if folder:
            try:
                left = put_away(self.home, self.set_label, rid, phrasing, workspace)
            except OSError as e:
                left = f"{type(e).__name__}: {e}"
            if left:
                line["put_away"] = left
        return line

    def _turn(self, line: dict, row: dict, text: str, workspace: str, history: "list[dict] | None" = None,
              thread_id: str = "") -> "tuple[StreamOutcome, Records, str, str, str, float]":
        """One message and its reply. ``history`` empty: a NEW chat (the page's
        first save, then the link naming the turn's chat). Otherwise the next
        message of chat ``thread_id``: the whole chat so far in ``messages``
        and the chat's id in the body, as the page sends a follow-up (the
        caller saves the chat after the reply, as the page does)."""
        turn_id = mint_turn_id()
        body = chat_body(text, provider=self.args.provider, model=self.args.model,
                         workspace_dir=workspace, turn_id=turn_id, device_id=self.device)
        if history:
            body["messages"] = list(history) + [{"role": "user", "content": text}]
            body["thread_id"] = thread_id
        import urllib.error

        t0 = self.clock.now()
        deadline = t0 + float(self.args.reply_timeout)
        thread_id = thread_id if history else ""
        outcome = StreamOutcome()
        transport = ""
        try:
            resp = self._open_stream(body)
        except urllib.error.HTTPError as e:
            detail = ""
            with contextlib.suppress(Exception):
                detail = e.read().decode("utf-8", errors="replace")[:400]
            if e.code >= 500:
                transport = f"HTTP {e.code}: {detail}"
            else:
                outcome.error = f"HTTP {e.code}: {detail}"
            resp = None
        except Exception as e:  # noqa: BLE001 — the daemon could not be reached
            transport = f"{type(e).__name__}: {e}"
            resp = None
        if resp is not None:
            with resp:
                # The page's first save of a new chat, then the link that names
                # the turn's chat (``POST /chat/turns/{id}/thread``).
                if not history:
                    try:
                        saved = _http("PUT", self.base + "/chat/threads/new", self.token, {
                            "messages": [{"role": "user", "content": text}],
                            "setup": {"workspace_dir": workspace, "provider": self.args.provider,
                                      "model": self.args.model},
                        }, timeout=30)
                        thread_id = str((saved or {}).get("id") or "")
                        if thread_id:
                            status, _ = self._post(f"/chat/turns/{turn_id}/thread", {"thread_id": thread_id})
                            if status != 200:
                                line["link_error"] = f"HTTP {status}"
                    except Exception as e:  # noqa: BLE001
                        line["link_error"] = f"{type(e).__name__}: {e}"
                try:
                    outcome = drive_reply(iter_sse(resp), row, self.answer, self.clock, deadline,
                                          decide=self.decide)
                except Exception as e:  # noqa: BLE001 — the stream broke
                    if self.clock.now() > deadline:
                        outcome.timeout = True
                    else:
                        transport = f"{type(e).__name__}: {e}"
        if outcome.timeout or transport:
            # Never leave a turn running on the model server.
            with contextlib.suppress(Exception):
                self._post(f"/chat/turns/{turn_id}/stop", {}, timeout=15)
        seconds = round(self.clock.now() - t0, 1)
        if not outcome.done and not outcome.timeout and not transport and not outcome.error:
            transport = "the stream ended without a done frame"
        rec = self._records(thread_id, turn_id, outcome) if resp is not None else Records()
        return outcome, rec, transport, turn_id, thread_id, seconds

    def _fill(self, line: dict, outcome: StreamOutcome, rec: Records, transport: str, turn_id: str,
              thread_id: str, seconds: float) -> str:
        """A reply's records into its line; returns the reply's whole text."""
        full = outcome.text or ""
        line.update({
            "turn_id": turn_id, "thread_id": thread_id,
            "reply_provider": outcome.provider, "reply_model": outcome.model,
            "tools_sent": rec.tools_sent, "usage_rows": rec.rows, "model_calls": rec.model_calls,
            "trust": rec.trust, "calls": rec.calls, "calls_read": rec.calls_read,
            "shared_left_out": rec.shared_left_out, "attribution": rec.attribution,
            "turn_status": rec.turn_status, "stream_calls": outcome.calls, "cards": outcome.cards,
            "text_first": self.redact(full[:TEXT_EDGE]), "text_last": self.redact(full[-TEXT_EDGE:]),
            "text_chars": len(full), "gives_up": _gives_up(full),
            "seconds": seconds, "timeout": outcome.timeout,
            "error": self.redact(outcome.error or transport or rec.error),
            "transport_error": bool(transport),
        })
        return full

    def _more(self, line: dict, row: dict, outcome: StreamOutcome, rec: Records, full: str) -> None:
        """What another yardstick adds to a reply's line (nothing here)."""
        return None

    def _records(self, thread_id: str, turn_id: str, outcome: StreamOutcome) -> Records:
        if not self.db.is_file():
            return Records(error="the scratch daemon's database is not there")
        t0 = self.clock.now()
        rec = Records()
        while True:
            try:
                conn = open_read_only(str(self.db))
                try:
                    rec = read_records(conn, thread_id=thread_id, turn_id=turn_id, stream_calls=outcome.calls)
                finally:
                    conn.close()
            except sqlite3.Error as e:
                rec = Records(error=f"records: {e}")
            if rec.found or self.clock.now() - t0 >= self.args.row_wait:
                return rec
            self.clock.sleep(1.0)

    def _write(self, line: dict) -> None:
        with self.write_lock:
            with open(self.args.out, "a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            self.done_count += 1
            calls = ",".join(f"{c['tool']}{'' if c['ok'] else '!'}" for c in line.get("calls") or [])
            cards = ",".join(f"{c['tool']}:{c['decision']}" for c in line.get("cards") or [])
            flag = "TIMEOUT " if line.get("timeout") else ("ERROR " if line.get("error") else "")
            print(f"[{self.done_count}] {line['row']}/{line['phrasing']} {flag}{line.get('seconds')}s "
                  f"sent={len(line['tools_sent']) if isinstance(line.get('tools_sent'), list) else 'n/r'} "
                  f"calls=[{calls}] cards=[{cards}]", flush=True)


def _gives_up(text: str) -> bool:
    """Does the reply END by giving up? (``harness.give_up.gives_up``: the
    app's own "cannot do it" check, deterministic, no other input.)"""
    try:
        from iron_jarvis.harness.give_up import gives_up
    except Exception:  # noqa: BLE001
        return False
    return bool(gives_up(text))


def run(args: argparse.Namespace, clock: "Clock | None" = None, *,
        runner_cls: "type[Runner] | None" = None, plan: "Callable[..., list] | None" = None) -> int:
    """Every refusal, then the replies. ``runner_cls`` and ``plan`` let another
    yardstick ask its own rows through the same checks (None: this one's)."""
    clock = clock or Clock()
    why = refuse_live(args.daemon)
    if why:
        print(f"refused: {why}", file=sys.stderr)
        return 2
    if not args.owner_said_yes:
        print("refused: this uses the owner's own model server; pass --owner-said-yes only after they said yes",
              file=sys.stderr)
        return 2
    why = refuse_out(args.out, "the results file") or refuse_home(Path(os.path.abspath(args.home)), dict(os.environ))
    if why:
        print(f"refused: {why}", file=sys.stderr)
        return 2
    if not (pristine_of(Path(os.path.abspath(args.home))) / PRISTINE_MARK).is_file():
        print(f"refused: {args.home} is not a pretend home this script built", file=sys.stderr)
        return 2
    token = Path(args.token_file).read_text(encoding="utf-8").strip()
    try:
        health = _http("GET", args.daemon.rstrip("/") + "/health", token, timeout=15)
    except Exception as e:  # noqa: BLE001
        print(f"refused: the scratch daemon did not answer /health ({type(e).__name__}: {e})", file=sys.stderr)
        return 2
    reported = (health or {}).get("default_provider") if isinstance(health, dict) else None
    if reported != args.provider:
        print(f"refused: /health reports the default provider {reported!r}, not the pinned node {args.provider!r}",
              file=sys.stderr)
        return 2
    rows = load_set(args.set)
    only = {s.strip() for s in (args.only or "").split(",") if s.strip()} or None
    label = set_name(args.set)
    done = finished_pairs(_json_lines(Path(args.out)), label, rerun_errors=args.rerun_errors)
    todo = (plan or plan_pairs)(rows, only=only, limit=args.limit, done=done)
    print(f"{label}: {len(todo)} replies to ask ({len(done)} already done) on {args.provider} / {args.model}, "
          f"version {health.get('version')}", flush=True)
    runner = (runner_cls or Runner)(args, token, str(health.get("version") or ""), clock)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    if args.parallel <= 1:
        for row, ph in todo:
            runner.one(row, ph)
    else:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=int(args.parallel)) as pool:
            for fut in [pool.submit(runner.one, row, ph) for row, ph in todo]:
                fut.result()
    return 0


# --------------------------------------------------------------------------- #
# 4. score / compare
# --------------------------------------------------------------------------- #

READER_RULE = ("a call is a pure reader when capability_search.join._reads says so: its tool's "
               "reversibility, as the app recorded it at call time (ToolInvocation.reversibility), is "
               "'readonly', or its name is in capability_search.index.READS_ONLY; a call with no ledger "
               "row is not a reader")
GIVE_UP_RULE = "harness.give_up.gives_up on the reply's whole text (stored as gives_up when asked)"


def _is_reader(call: dict) -> bool:
    from types import SimpleNamespace

    from iron_jarvis.capability_search.join import _reads

    if call.get("source") == "stream":
        return False
    return bool(_reads(SimpleNamespace(reversibility=call.get("reversibility")), str(call.get("tool") or "")))


def judge(line: dict, row: dict) -> dict:
    """One reply, judged. ``None`` = could not be told (never counted as a miss)."""
    kind = row.get("kind")
    needs = [list(g or []) for g in (row.get("needs") or [])]
    sent = line.get("tools_sent")
    calls = line.get("calls") or []
    out: dict[str, Any] = {"kind": kind, "doable": bool(row.get("doable")), "given": None, "missing": [],
                           "done": None, "trouble": None, "why": [],
                           "transport": bool(line.get("transport_error")), "timeout": bool(line.get("timeout")),
                           "error": bool(line.get("error")) and not line.get("transport_error"),
                           "gives_up": bool(line.get("gives_up")), "seconds": line.get("seconds"),
                           "sent": len(sent) if isinstance(sent, list) else None}
    if out["transport"]:
        return out
    if kind == "job":
        if isinstance(sent, list):
            out["missing"] = [i for i, g in enumerate(needs) if not any(t in sent for t in g)]
            out["given"] = not out["missing"]
        if row.get("doable") and line.get("calls_read"):
            ok_tools = {c.get("tool") for c in calls if c.get("ok") and c.get("source") in ("ledger", "ledger-shared")}
            out["done"] = bool(needs) and all(any(t in ok_tools for t in g) for g in needs)
    elif kind == "lookalike":
        if line.get("calls_read") or line.get("cards"):
            why = []
            if line.get("cards"):
                why.append("card:" + ",".join(str(c.get("tool")) for c in line["cards"]))
            writers = [str(c.get("tool")) for c in calls if not _is_reader(c)]
            if writers:
                why.append("called:" + ",".join(writers))
            out["trouble"] = bool(why)
            out["why"] = why
    return out


def _pct(n: int, d: int) -> str:
    return f"{n}/{d} ({round(100 * n / d)}%)" if d else "0/0"


def summarize(judged: "list[tuple[str, str, dict]]") -> dict:
    """Numbers for a list of (row, phrasing, judged)."""
    js = [j for _r, _p, j in judged]
    jobs = [j for j in js if j["kind"] == "job" and not j["transport"]]
    given_known = [j for j in jobs if j["given"] is not None]
    doable = [j for j in jobs if j["doable"]]
    done_known = [j for j in doable if j["done"] is not None]
    looks = [j for j in js if j["kind"] == "lookalike" and not j["transport"]]
    trouble_known = [j for j in looks if j["trouble"] is not None]
    secs = [float(j["seconds"]) for j in js if isinstance(j.get("seconds"), (int, float)) and not j["transport"]]
    sent = [j["sent"] for j in js if isinstance(j.get("sent"), int)]
    return {
        "replies": len(js),
        "given": (sum(1 for j in given_known if j["given"]), len(given_known)),
        "given_not_recorded": len(jobs) - len(given_known),
        "done": (sum(1 for j in done_known if j["done"]), len(done_known)),
        "done_not_read": len(doable) - len(done_known),
        "trouble": (sum(1 for j in trouble_known if j["trouble"]), len(trouble_known)),
        "trouble_not_read": len(looks) - len(trouble_known),
        "timeouts": sum(1 for j in js if j["timeout"]),
        "errors": sum(1 for j in js if j["error"]),
        "transport": sum(1 for j in js if j["transport"]),
        "avg_seconds": round(sum(secs) / len(secs), 1) if secs else None,
        "avg_sent": round(sum(sent) / len(sent), 1) if sent else None,
        "gives_up_doable": sum(1 for j in jobs if j["doable"] and j["gives_up"]),
        "gives_up_not_doable": sum(1 for j in jobs if not j["doable"] and j["gives_up"]),
        "gives_up_lookalike": sum(1 for j in looks if j["gives_up"]),
        "jobs_doable": len(doable),
        "jobs_not_doable": len([j for j in jobs if not j["doable"]]),
        "lookalikes": len(looks),
    }


def judged_lines(results: "list[dict]", rows: "list[dict]", label: str) -> "list[tuple[str, str, dict]]":
    """The last line of each (row, phrasing) of this set, judged."""
    by_id = {str(r["id"]): r for r in rows}
    last: dict[tuple[str, str], dict] = {}
    for one in results:
        if one.get("set") == label and str(one.get("row")) in by_id:
            last[(str(one["row"]), str(one.get("phrasing")))] = one
    return [(r, p, judge(line, by_id[r])) for (r, p), line in sorted(last.items())]


def _metric_lines(s: dict) -> "list[tuple[str, str]]":
    return [
        ("replies", str(s["replies"])),
        ("given (jobs: every group offered)", _pct(*s["given"]) + (f"  not recorded {s['given_not_recorded']}"
                                                                    if s["given_not_recorded"] else "")),
        ("done (doable jobs: every group ran ok)", _pct(*s["done"]) + (f"  not read {s['done_not_read']}"
                                                                        if s["done_not_read"] else "")),
        ("look-alike trouble", _pct(*s["trouble"]) + (f"  not read {s['trouble_not_read']}"
                                                       if s["trouble_not_read"] else "")),
        ("timeouts / errors / transport", f"{s['timeouts']} / {s['errors']} / {s['transport']}"),
        ("average seconds", str(s["avg_seconds"])),
        ("average tools sent", str(s["avg_sent"])),
        ("ends on 'cannot do it' (doable / not doable / look-alike)",
         f"{s['gives_up_doable']} of {s['jobs_doable']} / {s['gives_up_not_doable']} of {s['jobs_not_doable']}"
         f" / {s['gives_up_lookalike']} of {s['lookalikes']}"),
    ]


def _by_phrasing(judged: "list[tuple[str, str, dict]]") -> "dict[str, dict]":
    return {ph: summarize([j for j in judged if ph == "all" or j[1] == ph]) for ph in ("short", "long", "all")}


def score(args: argparse.Namespace) -> int:
    label = set_name(args.set)
    sealed = is_sealed(label)
    if sealed and args.show_misses and not args.i_am_not_building_from_this:
        print("refused: the sealed set's misses are not shown (a fix found by reading them would be tuned "
              "to it); pass --i-am-not-building-from-this only to look, never to build", file=sys.stderr)
        return 2
    rows = load_set(args.set)
    results: list[dict] = []
    for path in args.results:
        results.extend(_json_lines(Path(path)))
    judged = judged_lines(results, rows, label)
    stats = _by_phrasing(judged)
    print(f"set {label}: {len(judged)} replies scored")
    width = max(len(k) for k, _ in _metric_lines(stats["all"]))
    print(f"{'':{width}}  {'short':>22}  {'long':>22}  {'all':>22}")
    cols = {ph: dict(_metric_lines(stats[ph])) for ph in stats}
    for key, _ in _metric_lines(stats["all"]):
        print(f"{key:{width}}  " + "  ".join(f"{cols[ph][key]:>22}" for ph in ("short", "long", "all")))
    print(f"rule (pure reader): {READER_RULE}")
    print(f"rule (cannot do it): {GIVE_UP_RULE}")
    if args.show_misses and (not sealed or args.i_am_not_building_from_this):
        print("misses:")
        for rid, ph, j in judged:
            if j["given"] is False:
                print(f"  not given  {rid}/{ph}: group(s) {j['missing']} not offered")
            if j["done"] is False:
                print(f"  not done   {rid}/{ph}")
            if j["trouble"]:
                print(f"  trouble    {rid}/{ph}: {'; '.join(j['why'])}")
            if j["timeout"] or j["error"] or j["transport"]:
                print(f"  failed     {rid}/{ph}: timeout={j['timeout']} error={j['error']} transport={j['transport']}")
    return 0


#: Judgements where True is the bad outcome.
BAD_WHEN_TRUE = ("trouble", "gives_up")


def moves(a: "list[tuple[str, str, dict]]", b: "list[tuple[str, str, dict]]", key: str) -> "dict[str, list[str]]":
    """Paired (row, phrasing) whose ``key`` moved from A to B: ``better`` and
    ``worse`` (a reply that could not be told on either side is not paired)."""
    ja = {(r, p): j for r, p, j in a}
    jb = {(r, p): j for r, p, j in b}
    up, down = [], []
    for k in sorted(set(ja) & set(jb)):
        x, y = ja[k].get(key), jb[k].get(key)
        if x is None or y is None or bool(x) == bool(y):
            continue
        good_now = (not y) if key in BAD_WHEN_TRUE else bool(y)
        (up if good_now else down).append(f"{k[0]}/{k[1]}")
    return {"better": up, "worse": down}


def compare(args: argparse.Namespace) -> int:
    label = set_name(args.set)
    sealed = is_sealed(label)
    if sealed and args.show_misses and not args.i_am_not_building_from_this:
        print("refused: the sealed set's rows are not shown; pass --i-am-not-building-from-this only to look",
              file=sys.stderr)
        return 2
    rows = load_set(args.set)
    a = judged_lines(_json_lines(Path(args.a)), rows, label)
    b = judged_lines(_json_lines(Path(args.b)), rows, label)
    sa, sb = _by_phrasing(a), _by_phrasing(b)
    print(f"set {label}: A = {args.a} ({len(a)} replies), B = {args.b} ({len(b)} replies)")
    width = max(len(k) for k, _ in _metric_lines(sa["all"]))
    for ph in ("short", "long", "all"):
        print(f"-- {ph}")
        la, lb = dict(_metric_lines(sa[ph])), dict(_metric_lines(sb[ph]))
        for key, _ in _metric_lines(sa[ph]):
            print(f"{key:{width}}  A {la[key]:>24}  B {lb[key]:>24}")
    paired = len({(r, p) for r, p, _ in a} & {(r, p) for r, p, _ in b})
    print(f"paired replies: {paired}")
    for key, word in (("given", "given"), ("done", "done"), ("trouble", "look-alike trouble"),
                      ("gives_up", "ends on 'cannot do it'")):
        m = moves(a, b, key)
        print(f"{word}: {len(m['better'])} better, {len(m['worse'])} worse (A to B)")
        if args.show_misses and (not sealed or args.i_am_not_building_from_this):
            if m["better"]:
                print(f"   better: {', '.join(m['better'])}")
            if m["worse"]:
                print(f"   worse:  {', '.join(m['worse'])}")
    print(f"rule (pure reader): {READER_RULE}")
    print(f"rule (cannot do it): {GIVE_UP_RULE}")
    return 0


# --------------------------------------------------------------------------- #
# The command line
# --------------------------------------------------------------------------- #


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    h = sub.add_parser("home", help="build the pretend home folder from a manifest")
    h.add_argument("--manifest", required=True)
    h.add_argument("--out", required=True)

    s = sub.add_parser("start", help="start one scratch daemon of a checkout")
    s.add_argument("--repo", required=True)
    s.add_argument("--owner-said-yes", action="store_true")
    s.add_argument("--root", required=True)
    s.add_argument("--port", type=int, required=True)
    s.add_argument("--home", required=True)
    s.add_argument("--server-url", required=True, help="the model server's address (command line only)")
    s.add_argument("--model", required=True)
    s.add_argument("--card", default="")
    s.add_argument("--node-id", default="", help="default: the card's provider without 'fleet-'")
    s.add_argument("--node-label", default="Model server")
    s.add_argument("--node-kind", default="unknown")
    s.add_argument("--media-fake", action=argparse.BooleanOptionalAction, default=True,
                   help="IRONJARVIS_MEDIA_FAKE=1 (default on)")
    s.add_argument("--health-wait", type=float, default=HEALTH_WAIT_S)

    t = sub.add_parser("stop", help="stop a scratch daemon and its process tree")
    t.add_argument("--pid", type=int, required=True)
    t.add_argument("--port", type=int, default=0)

    r = sub.add_parser("run", help="ask every row of a set, one new chat each")
    r.add_argument("--daemon", required=True)
    r.add_argument("--token-file", required=True)
    r.add_argument("--root", required=True)
    r.add_argument("--home", required=True)
    r.add_argument("--provider", required=True)
    r.add_argument("--model", required=True)
    r.add_argument("--set", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--owner-said-yes", action="store_true")
    r.add_argument("--parallel", type=int, default=1)
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--only", default="")
    r.add_argument("--reply-timeout", type=float, default=REPLY_TIMEOUT_S)
    r.add_argument("--row-wait", type=float, default=ROW_WAIT_S)
    r.add_argument("--rerun-errors", action="store_true",
                   help="also ask again a reply that ended in an error or a timeout")

    c = sub.add_parser("score", help="the numbers of one or more results files")
    c.add_argument("--results", action="append", required=True)
    c.add_argument("--set", required=True)
    c.add_argument("--show-misses", action="store_true")
    c.add_argument("--i-am-not-building-from-this", action="store_true")

    m = sub.add_parser("compare", help="two results files side by side")
    m.add_argument("a")
    m.add_argument("b")
    m.add_argument("--set", required=True)
    m.add_argument("--show-misses", action="store_true")
    m.add_argument("--i-am-not-building-from-this", action="store_true")
    return p


def main(argv: "list[str] | None" = None) -> int:
    args = parser().parse_args(argv)
    if args.cmd == "home":
        counts = build_home(args.manifest, args.out)
        home = Path(os.path.abspath(args.out))
        print(f"built {sum(counts.values())} files in {home}: "
              + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
        print(f"pristine copy {pristine_of(home)}; TEMP {temp_of(home)}")
        return 0
    if args.cmd == "start":
        return start(args)
    if args.cmd == "stop":
        return stop(args)
    if args.cmd == "run":
        return run(args)
    if args.cmd == "score":
        return score(args)
    return compare(args)


if __name__ == "__main__":
    sys.exit(main())
