"""The model library: browse models, see what fits this PC, download one
(next leaps 43-a, R1.7; idea 43, "A model library inside the app").

A tab on Model servers (``/fleet?view=models``), in LM Studio's style: a list
with each model's name, what it is good at, its download size, the memory it
needs and a mark against this PC ("Fits this PC (64 GB)", "Tight", "Too
big"). Settled choices:

* **D-43.1** — the list ships with the app (``library_catalog.json``, built
  from ``docs/LOCAL-MODELS.md``'s ladder by memory size), plus a Hugging Face
  search ONLY when the user types in the search box (:func:`hf_search`). The
  search sends only the typed words and the fixed filter for files a local
  model server can run; no key, no name, no address.
* **D-43.2** — a download that would leave less than :data:`FREE_FLOOR` of the
  drive free is refused in words before it starts (:func:`floor_problem`).

What each kind of server can do over the network is the table
:data:`ABILITIES` (from the servers' own documentation); the library shows only
the presses a kind supports. This version downloads into Ollama
(:data:`DOWNLOADS_FOR`). No model server tells another computer how much disk
or memory it has, so a server at a plain address on another computer reads
"not known" and its fit is never guessed (``fleet/hardware``). Next leaps
43-c: a PAIRED computer whose "See and manage my models" is on answers for
its own servers (``peers/library_door``): its own daemon reads its memory and
drive, and its library is shown here as it is there (:data:`ASKING`).

The exact download size is read just before a download from the registry the
server pulls from (Ollama's model manifest, :func:`measured_size`) and marked
``measured``; the list's own size is ``about``. Names and descriptions a server
or Hugging Face sends back are DATA: kept to a model name's own characters
before they are shown or told to a model.

Everything here that touches the network or the disk is BLOCKING: the routes
and tools run it off the event loop.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import re
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import hardware as HW

CATALOG_FILE = Path(__file__).with_name("library_catalog.json")

#: D-43.2: a download may not leave less than this share of the drive free.
FREE_FLOOR = 0.10

#: Where a model name's manifest is read (tests point these at a stand-in).
REGISTRY_BASES: dict[str, str] = {
    "registry.ollama.ai": "https://registry.ollama.ai",
    "hf.co": "https://hf.co",
}
#: Hugging Face's model search (D-43.1; tests point it at a stand-in).
HF_API = "https://huggingface.co"
#: The fixed part of the Hugging Face search: files a local server can run,
#: the most downloaded first. Only the user's words are added to it.
HF_FIXED_PARAMS: dict[str, str] = {"filter": "gguf", "sort": "downloads", "direction": "-1", "limit": "20"}
HF_TIMEOUT_S = 8.0
MANIFEST_TIMEOUT_S = 6.0
TAGS_TIMEOUT_S = 3.0
#: The longest search the box sends.
MAX_SEARCH_CHARS = 80
#: A measured size is kept this long (the card, then the press).
MEASURED_KEEP_S = 600.0

MANIFEST_ACCEPT = (
    "application/vnd.docker.distribution.manifest.v2+json, "
    "application/vnd.oci.image.manifest.v1+json"
)

# --- the marks ------------------------------------------------------------- #
FITS = "fits"
TIGHT = "tight"
TOO_BIG = "too_big"
UNKNOWN = "unknown"
FIT_MARKS = (FITS, TIGHT, TOO_BIG, UNKNOWN)

#: A model whose memory is at most this share of the budget fits; up to
#: :data:`TIGHT_SHARE` it is tight (the PC has little left for anything else).
FITS_SHARE = 0.70
TIGHT_SHARE = 0.90
#: The memory rule of ``docs/LOCAL-MODELS.md`` (line 13): a low-bit model
#: needs about 0.5 to 0.6 GB per billion parameters; the upper end is used.
GB_PER_BILLION = 0.6e9
#: Room for the context on top of the weights.
HEADROOM_SHARE = 0.15
HEADROOM_MIN = 1_000_000_000

# --- what each kind of server can do (the servers' own documentation) ------ #
#: ``True`` = yes over the network; ``False`` = no; a word = only in that case
#: ("router": llama.cpp's router mode; "served": the one model it serves;
#: "listed": only what ``/v1/models`` lists, no sizes).
ABILITIES: dict[str, dict[str, Any]] = {
    "ollama": {"installed": True, "loaded": True, "free_disk": False, "free_memory": False,
               "download": True, "load": True, "unload": True, "remove": True},
    "lmstudio": {"installed": True, "loaded": True, "free_disk": False, "free_memory": False,
                 "download": True, "load": True, "unload": True, "remove": False},
    "llamacpp": {"installed": "router", "loaded": "router", "free_disk": False, "free_memory": False,
                 "download": False, "load": "router", "unload": "router", "remove": False},
    "vllm": {"installed": "served", "loaded": "served", "free_disk": False, "free_memory": False,
             "download": False, "load": False, "unload": False, "remove": False},
    "omlx": {"installed": True, "loaded": True, "free_disk": False, "free_memory": False,
             "download": False, "load": False, "unload": False, "remove": False},
    "tensorfold": {"installed": "served", "loaded": "served", "free_disk": False, "free_memory": False,
                   "download": False, "load": False, "unload": False, "remove": False},
    "strata": {"installed": "listed", "loaded": True, "free_disk": False, "free_memory": False,
               "download": False, "load": False, "unload": False, "remove": False},
    "litellm": {"installed": "listed", "loaded": False, "free_disk": False, "free_memory": False,
                "download": False, "load": False, "unload": False, "remove": False},
    "openai-compat": {"installed": "listed", "loaded": False, "free_disk": False, "free_memory": False,
                      "download": False, "load": False, "unload": False, "remove": False},
    "unknown": {"installed": False, "loaded": False, "free_disk": False, "free_memory": False,
                "download": False, "load": False, "unload": False, "remove": False},
}
#: The kinds this version downloads for. 43-c tells LM Studio (0.4 and newer)
#: apart as its own kind; its download, which takes LM Studio's catalog names
#: and reports its size only once it has started, is not offered yet (its
#: words say so: :data:`NO_DOWNLOAD_WORDS`).
DOWNLOADS_FOR: frozenset[str] = frozenset({"ollama"})

#: Why a server gets no Download press, by kind.
NO_DOWNLOAD_WORDS: dict[str, str] = {
    "vllm": "vLLM serves the one model it was started with, so Iron Jarvis cannot download another for it.",
    "litellm": (
        "A LiteLLM gateway passes requests on to other servers, so there is nothing to download into it. "
        "Download on the server behind it."
    ),
    "openai-compat": (
        "Iron Jarvis downloads models into Ollama. This server reads as a plain OpenAI-compatible server "
        "(LM Studio, llama.cpp and others read this way), so download its models in its own app."
    ),
    "lmstudio": (
        "Iron Jarvis does not download into LM Studio yet: download its models in LM Studio's own app "
        "(Discover), and they show here."
    ),
    "llamacpp": "llama.cpp gets its models itself when it starts with one, so Iron Jarvis cannot download into it.",
    "omlx": "Iron Jarvis does not download into oMLX: download its models in oMLX, and they show here.",
    "tensorfold": "TensorFold serves the models it was started with, so Iron Jarvis cannot download another for it.",
    "strata": "Strata serves the models it was started with, so Iron Jarvis cannot download another for it.",
    "unknown": "Iron Jarvis has not told yet what kind of server this is, so it offers no download here.",
}
#: Said beside a server at a plain address on another computer (no model
#: server reports its computer's room). Its card has "Pair it" (:data:`PAIR_HREF`).
NOT_KNOWN_WORDS = (
    "Free space: not known. This server is on another computer, and a model server does not say how much "
    "memory or free space its computer has, so whether a model fits there is not known. Pair the Iron Jarvis "
    "on that computer to see it."
)
#: 43-c: where a computer is paired ("Pair it").
PAIR_HREF = "/settings?section=connections-computers"
PAIR_IT = "Pair it"
MANAGE_LABEL = "See and manage my models"


def paired_off_words(computer: str, this_name: str) -> str:
    """43-c: a paired computer whose "See and manage my models" is off for
    this one: not known, why, and where to switch it on."""
    there = computer or "that computer"
    under = this_name or "this computer"
    return (
        f"Free space: not known. “{MANAGE_LABEL}” is off for this computer on {there}, so {there} does not say "
        f"how much memory or free space it has, and offers no download, load or removal here. To see it, "
        f"switch it on there: on {there}, open Settings › Connections › Your other computers and turn on "
        f"“{MANAGE_LABEL}” under {under}."
    )


def manage_off_words(computer: str) -> str:
    """43-c: why a paired computer's server has no press here."""
    there = computer or "that computer"
    return f"“{MANAGE_LABEL}” is off for this computer on {there}, so it offers no download, load or removal here."


def chat_only_words(computer: str) -> str:
    """43-c (review): why a server a paired computer shares through "Use my
    models" has no press here while that computer's "See and manage my
    models" IS on for this one: it is not among the servers it lets this one
    manage (only those on that computer itself are)."""
    there = computer or "that computer"
    return (
        f"{there} shares this model server with this computer for chat only (“Use my models”). It is not "
        f"among the model servers {there} lets this computer see and manage (only those on {there} itself), "
        "so it offers no download, load or removal here."
    )


#: 43-c (fifth review): what this computer knows of a paired computer's
#: "See and manage my models" for it, by what its last ask came to
#: (``peers/library_door.manage_state``): on (it holds that computer's
#: library), off (that computer answered 403), forgot (401: that computer no
#: longer knows this pairing), older (404: it has no such door), no_token
#: (this computer lost its token for it), not_known (no answer since this
#: computer started, or none just now). Only ``off`` says the switch is off.
MANAGE_ON, MANAGE_OFF, MANAGE_FORGOT, MANAGE_OLDER, MANAGE_NO_TOKEN, MANAGE_NOT_KNOWN = (
    "on", "off", "forgot", "older", "no_token", "not_known")
MANAGE_STATES = frozenset({MANAGE_ON, MANAGE_OFF, MANAGE_FORGOT, MANAGE_OLDER, MANAGE_NO_TOKEN, MANAGE_NOT_KNOWN})


def forgot_words(computer: str) -> str:
    """43-c (fifth review): that computer answered 401 (it no longer knows
    this computer's pairing)."""
    there = computer or "that computer"
    return (
        f"{there} no longer knows this computer's pairing, so it offers no download, load or removal here. "
        f"Remove {there} on Your other computers and pair it again."
    )


def older_words(computer: str) -> str:
    """43-c (fifth review): that computer answered 404 (no such door: an
    Iron Jarvis older than this one)."""
    there = computer or "that computer"
    return (
        f"{there} has no “{MANAGE_LABEL}” to ask (it answered as an older Iron Jarvis does), so it offers no "
        "download, load or removal here."
    )


def lost_token_words(computer: str) -> str:
    """43-c (fifth review): this computer lost its token for that one."""
    there = computer or "that computer"
    return (
        f"This computer lost its token for {there}, so it cannot ask {there} about its models, and no download, "
        f"load or removal is offered here. Remove {there} on Your other computers and pair it again."
    )


def not_known_words(computer: str) -> str:
    """43-c (fifth review): nothing told this computer whether that one lets
    it see and manage its models (no answer since this computer started, or
    none just now): never said to be off."""
    there = computer or "that computer"
    return (
        f"Whether {there} lets this computer see and manage its models is not known: {there} has not told "
        "this computer since it started, or did not just now, so no download, load or removal is offered here. "
        "Check on Your other computers asks it again."
    )


def manage_state_of(target: "Target") -> str:
    """43-c (fifth review): the state *target* carries (``_paired_targets``);
    one that carries none is not known, never off."""
    remote = target.remote if isinstance(target.remote, dict) else {}
    state = remote.get("manage_state")
    if state in MANAGE_STATES:
        return str(state)
    return MANAGE_ON if remote.get("manage_on") is True else MANAGE_NOT_KNOWN


def not_managed_words(target: "Target") -> str:
    """43-c (review): why a paired computer's server that this computer may
    not manage has no press: (switch on) the server is shared for chat only,
    or what the last ask of that computer came to (fifth review: "is off"
    only when it answered 403)."""
    state = manage_state_of(target)
    if state == MANAGE_ON:
        return chat_only_words(target.computer)
    if state == MANAGE_OFF:
        return manage_off_words(target.computer)
    return {MANAGE_FORGOT: forgot_words, MANAGE_OLDER: older_words,
            MANAGE_NO_TOKEN: lost_token_words}.get(state, not_known_words)(target.computer)


def unreached_words(computer: str, why: str) -> str:
    """43-c: a paired computer that did not answer just now."""
    there = computer or "That computer"
    return (
        f"Free space: not known. {there} did not answer just now ({why.rstrip('.')}), so what it has and how "
        "much room it has could not be read. Try again in a moment."
    )
CLOUD_WORDS = (
    "{name} is one of Ollama's cloud models: it runs on Ollama's servers, not on your computer, so the "
    "library does not download it."
)
NO_SERVER_WORDS = (
    "No model server yet. Install Ollama on this PC (ollama.com/download) or add a model server on "
    "Connections to download one of these."
)
BAD_NAME_WORDS = "That is not a model name Iron Jarvis can download. Use a name from the list, like qwen3:8b."
PARTIAL_KEPT_WORDS = "Ollama keeps the part already downloaded; Download again carries on from there."
#: Said after a download into Ollama on this PC while no Ollama address is
#: saved: the model menu lists no Ollama model until one is (the first-run
#: door's "Use Ollama for answers" and Connections' "Use Ollama on this PC"
#: both save it).
CONNECT_OLLAMA_STEP = "Connect Ollama on Connections to have it in the model menu."


# --------------------------------------------------------------------------- #
# 43-c: answering a paired computer
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Asking:
    """Who this daemon is answering, while it answers a paired computer
    (``peers/library_door``): its own name for itself (``here``), the
    computer asking (``caller``) and that pairing's id."""

    here: str
    caller: str
    peer_id: str
    #: 43-c (review): asks again, at the moment an action starts, whether the
    #: computer asking still may (``peers/library_door._still``): a context
    #: manager that holds the lock its switch-off and its unpairing take while
    #: they list what to stop, and yields the refusal in words ("" = it may).
    #: None: nothing to ask (a test's double).
    still: Any = None


#: Set (and copied into the worker thread by ``asyncio.to_thread``) while this
#: computer answers a paired computer's library request. Under it, the
#: library is this computer's OWN servers only (never one it reaches on the
#: network, never one another computer shares), each named "<here> · <name>",
#: and every sentence says "<here>" where it would say "this PC".
ASKING: "contextvars.ContextVar[Asking | None]" = contextvars.ContextVar("ij_library_asking", default=None)


def asking() -> "Asking | None":
    return ASKING.get()


@contextlib.contextmanager
def still_asked() -> Iterator[None]:
    """43-c (review): while this computer answers a paired computer, an
    action starts only inside this, and only if that computer may still see
    and manage its models (its switch on, its pairing there), read again NOW
    under the lock that turning the switch off and removing the pairing hold
    while they list the downloads to stop. A download's row is written inside
    it, so a switch-off landing while the desk reads a model's size either
    finds that row and stops it, or comes first and the download never
    starts. Refused in words (403). For this computer's own presses there is
    nothing to ask."""
    a = ASKING.get()
    still = getattr(a, "still", None) if a is not None else None
    if still is None:
        yield
        return
    with still() as refusal:
        if refusal:
            raise LibraryProblem(str(refusal), status=403)
        yield


def _still_may() -> None:
    """:func:`still_asked` just before a load, an unload or a removal is sent:
    the request itself is not held under the lock (a load can take minutes,
    and a switch-off never waits for one); one sent before the switch went
    off is done or doing, the way a download already running is stopped."""
    with still_asked():
        pass


def _here() -> tuple[str, str]:
    """``("This PC", "this PC")``, or the computer's own name twice while it
    answers a paired computer."""
    a = ASKING.get()
    if a is not None and a.here:
        return a.here, a.here
    return "This PC", "this PC"


class LibraryProblem(Exception):
    """A request the library refuses, in words for the person."""

    def __init__(self, words: str, status: int = 409) -> None:
        super().__init__(words)
        self.words = words
        self.status = status


# --------------------------------------------------------------------------- #
# the shipped list
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Entry:
    id: str
    name: str
    good_at: str
    ollama: str
    lmstudio: str = ""
    params_b: float | None = None
    active_b: float | None = None
    context: int | None = None
    tools: bool | None = None
    vision: bool | None = None
    about_bytes: int | None = None
    kind: str = "chat"
    checked: str = ""
    source: str = "list"


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


@lru_cache(maxsize=1)
def catalog() -> tuple[Entry, ...]:
    """The shipped list, in the ladder's order (smallest first). A broken
    file reads as an empty list (the page says so), never a crash."""
    try:
        raw = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return ()
    out: list[Entry] = []
    for row in raw.get("models") or []:
        if not isinstance(row, dict):
            continue
        name = clean_model_name(row.get("ollama"))
        if not name or not str(row.get("id") or ""):
            continue
        out.append(
            Entry(
                id=str(row["id"]),
                name=str(row.get("name") or name),
                good_at=str(row.get("good_at") or ""),
                ollama=name,
                lmstudio=str(row.get("lmstudio") or ""),
                params_b=_num(row.get("params_b")),
                active_b=_num(row.get("active_b")),
                context=int(row["context"]) if isinstance(row.get("context"), int) else None,
                tools=row.get("tools") if isinstance(row.get("tools"), bool) else None,
                vision=row.get("vision") if isinstance(row.get("vision"), bool) else None,
                about_bytes=int(row["about_bytes"]) if isinstance(row.get("about_bytes"), int) else None,
                kind=str(row.get("kind") or "chat"),
                checked=str(row.get("checked") or raw.get("checked") or ""),
            )
        )
    return tuple(out)


def catalog_checked() -> str:
    try:
        return str(json.loads(CATALOG_FILE.read_text(encoding="utf-8")).get("checked") or "")
    except Exception:  # noqa: BLE001
        return ""


def entry_for(model: str) -> Entry | None:
    """The shipped entry for an Ollama name ("qwen3:8b"), its id, or its
    shown name ("Qwen3 8B"); ``None`` when it is not on the list."""
    want = str(model or "").strip()
    if not want:
        return None
    low = want.lower()
    for e in catalog():
        if low in (e.ollama.lower(), e.id.lower(), e.name.lower()) or same_model(e.ollama, want):
            return e
    return None


# --------------------------------------------------------------------------- #
# names
# --------------------------------------------------------------------------- #
_NAME_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,100}(?:/[A-Za-z0-9][A-Za-z0-9._-]{0,100}){0,2}(?::[A-Za-z0-9][A-Za-z0-9._-]{0,80})?$")


def clean_model_name(raw: Any) -> str:
    """A model name Ollama can pull (``qwen3:8b``, ``user/model:tag``,
    ``hf.co/user/repo:Q4_K_M``), or ``""``. Nothing else ever reaches a
    request: no spaces, no ``..``, no address."""
    name = str(raw or "").strip()
    if not name or len(name) > 200 or ".." in name or "//" in name:
        return ""
    if name.lower().startswith("huggingface.co/"):
        name = "hf.co/" + name[len("huggingface.co/"):]
    if not _NAME_RX.match(name):
        return ""
    parts = name.split(":", 1)[0].split("/")
    if len(parts) == 3 and parts[0].lower() != "hf.co":
        return ""  # another registry's host: not read here
    if parts[0].lower() == "hf.co" and len(parts) != 3:
        return ""
    return name


def is_cloud_name(name: str) -> bool:
    """An Ollama CLOUD model (``gpt-oss:120b-cloud``, ``x:cloud``): it runs on
    Ollama's servers, so the library never downloads one. Strips surrounding
    whitespace and any ``@<digest>`` pin and reads only the tag on the final
    path segment so registry ports like ``localhost:5000/my-cloud`` are not
    misread as a tag (C19-B3)."""
    head = str(name or "").strip().split("@", 1)[0].strip()
    last_seg = head.rsplit("/", 1)[-1]
    if ":" not in last_seg:
        return False
    tag = last_seg.rsplit(":", 1)[-1].strip().lower()
    return tag == "cloud" or tag.endswith("-cloud")


def _split(name: str) -> tuple[str, str]:
    base, _, tag = name.partition(":")
    return base, (tag or "latest")


def same_model(a: str, b: str) -> bool:
    """``llama3.2`` and ``llama3.2:latest`` are one model. Never raises."""
    try:
        return _split(str(a).strip().lower()) == _split(str(b).strip().lower())
    except Exception:  # noqa: BLE001
        return False


def manifest_url(name: str) -> str:
    """Where *name*'s manifest is read (Ollama's registry, or Hugging Face for
    ``hf.co/...``), or ``""`` for a name that is not one of those."""
    clean = clean_model_name(name)
    if not clean:
        return ""
    base, tag = _split(clean)
    parts = base.split("/")
    if parts[0].lower() == "hf.co":
        host, ns, repo = "hf.co", parts[1], parts[2]
    elif len(parts) == 1:
        host, ns, repo = "registry.ollama.ai", "library", parts[0]
    elif len(parts) == 2:
        host, ns, repo = "registry.ollama.ai", parts[0], parts[1]
    else:
        return ""
    root = REGISTRY_BASES.get(host, "")
    return f"{root.rstrip('/')}/v2/{ns}/{repo}/manifests/{tag}" if root else ""


def source_words(name: str) -> str:
    return "Hugging Face" if str(name or "").lower().startswith("hf.co/") else "Ollama's library"


# --------------------------------------------------------------------------- #
# sizes and fit
# --------------------------------------------------------------------------- #
def fmt_bytes(n: Any) -> str:
    """A DOWNLOAD size as the registries and ``ollama list`` print it
    (decimal): ``5.2 GB`` / ``274 MB``; ``""`` for nothing known. The PC's
    memory and the drive's room are :func:`fmt_room` (binary, as Windows
    shows them)."""
    if not isinstance(n, (int, float)) or isinstance(n, bool) or n < 0:
        return ""
    if n >= 1e9:
        gb = n / 1e9
        return f"{gb:.1f} GB" if gb < 10 else f"{gb:.0f} GB"
    if n >= 1e6:
        return f"{n / 1e6:.0f} MB"
    return f"{max(1, round(n / 1e3))} KB"


#: Memory and drive room in words (binary GB, as Windows shows them).
fmt_room = HW.fmt_room


def memory_needed(params_b: float | None = None, size_bytes: int | None = None) -> int | None:
    """About how much memory a model takes to run: its weights (the larger of
    the memory rule and its download size) plus room for the context.
    ``None`` when neither is known."""
    weights = max(
        float(params_b) * GB_PER_BILLION if params_b else 0.0,
        float(size_bytes) if isinstance(size_bytes, (int, float)) and size_bytes > 0 else 0.0,
    )
    if weights <= 0:
        return None
    return int(weights + max(HEADROOM_MIN, weights * HEADROOM_SHARE))


def fit(need: int | None, hw: HW.Hardware) -> tuple[str, str]:
    """``(mark, basis)``: whether a model needing *need* bytes fits on *hw*.
    Graphics memory decides when it is known and the model fits in it; else
    system memory. Anything not known is ``unknown`` (never a guess)."""
    if not need or not hw.this_pc or not hw.total_ram:
        return UNKNOWN, ""
    gpu = hw.gpu_total
    if gpu and need <= gpu * TIGHT_SHARE:
        return FITS, "graphics"
    if need <= hw.total_ram * FITS_SHARE:
        return FITS, "memory"
    if need <= hw.total_ram * TIGHT_SHARE:
        return TIGHT, "memory"
    return TOO_BIG, "memory"


def fit_words(mark: str, hw: HW.Hardware) -> str:
    if mark == FITS:
        here = _here()[1]
        return f"Fits {here} ({fmt_room(hw.total_ram)})" if hw.total_ram else f"Fits {here}"
    if mark == TIGHT:
        return "Tight"
    if mark == TOO_BIG:
        return "Too big"
    return "Fit not known"


def free_after(size: int | None, hw: HW.Hardware) -> int | None:
    if size is None or hw.model_disk_free is None:
        return None
    return int(hw.model_disk_free) - int(size)


def floor_problem(name: str, size: int | None, hw: HW.Hardware, where: str = "the drive Ollama uses") -> str:
    """D-43.2: the sentence that refuses a download leaving less than a tenth
    of the drive free (``""`` = it may start). A drive whose room is not known
    (a server on another computer) is not refused here; its card says "not
    known"."""
    if hw.model_disk_free is None or not hw.model_disk_total:
        return ""
    if size is None:
        return (
            f"Not downloaded: the size of {name} could not be read, so Iron Jarvis could not check that it "
            f"leaves room on {where}."
        )
    after = int(hw.model_disk_free) - int(size)
    floor = int(hw.model_disk_total * FREE_FLOOR)
    if after >= floor:
        return ""
    if after < 0:
        return (
            f"Not downloaded: {name} needs {fmt_bytes(size)} and {where} has {fmt_room(hw.model_disk_free)} "
            "free. Make room on that drive first."
        )
    # The size as the registry prints it (decimal, the card's own size) and the
    # drive as Windows shows it (binary): no figure on screen is the one
    # subtracted from the other, so nothing reads as wrong arithmetic.
    return (
        f"Not downloaded: {name} needs {fmt_bytes(size)} and {where} has {fmt_room(hw.model_disk_free)} "
        f"free; a tenth of that drive ({fmt_room(floor)}) has to stay free. Make room on that drive first."
    )


# --------------------------------------------------------------------------- #
# the network: measured size, the server's own list, Hugging Face
# --------------------------------------------------------------------------- #
_measured_lock = threading.Lock()
_measured: dict[str, tuple[float, int]] = {}
_MANIFEST_MAX_BYTES = 2 * 1024 * 1024
_HF_MAX_BYTES = 4 * 1024 * 1024
_MANIFEST_MAX_REDIRECTS = 3
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def _open_http_client(timeout: float) -> Any:
    """Open a bounded HTTP client with ``trust_env=False`` and
    ``follow_redirects=False`` (C9-B5). Only relaxes kwargs on TypeError when
    ``httpx.Client`` has been replaced by a test double."""
    import httpx

    from ..core import http as _http

    try:
        return _http.client(timeout=timeout, follow_redirects=False, trust_env=False)
    except TypeError:
        if getattr(httpx.Client, "__module__", "").startswith("httpx"):
            raise
        return _http.client(timeout=timeout)


def _read_json_capped(resp: Any, max_bytes: int) -> Any:
    """Read and parse a JSON HTTP response up to *max_bytes* (C9-B5)."""
    import json as _json

    headers = getattr(resp, "headers", None)
    if headers:
        try:
            cl = int(headers.get("content-length") or 0)
        except (TypeError, ValueError):
            cl = 0
        if cl > max_bytes:
            raise ValueError(f"response exceeded {max_bytes} byte cap")
    if hasattr(resp, "iter_bytes"):
        buf = bytearray()
        for chunk in resp.iter_bytes():
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise ValueError(f"response exceeded {max_bytes} byte cap")
        return _json.loads(bytes(buf) or b"{}")
    raw = getattr(resp, "content", None)
    if isinstance(raw, (bytes, bytearray)) and len(raw) > max_bytes:
        raise ValueError(f"response exceeded {max_bytes} byte cap")
    return resp.json()


def measured_size(name: str, *, clock=time.monotonic) -> tuple[int | None, str]:
    """``(bytes, "")`` read from the registry the server pulls *name* from
    (the manifest's config and layers), or ``(None, why)``. One bounded GET
    that carries only the name; kept :data:`MEASURED_KEEP_S`. BLOCKING."""
    from urllib.parse import urljoin

    from ..providers import egress as _egress

    if _egress.local_only_now():
        return None, "not checked while Local only is on"
    url = manifest_url(name)
    if not url:
        return None, "its registry is not one Iron Jarvis reads"
    now = float(clock())
    with _measured_lock:
        hit = _measured.get(url)
        if hit is not None and now - hit[0] < MEASURED_KEEP_S:
            return hit[1], ""
    try:
        from ..webhooks.validate import assert_safe_webhook_url

        body: Any = None
        current = url
        with _open_http_client(MANIFEST_TIMEOUT_S) as c:
            for hop in range(_MANIFEST_MAX_REDIRECTS + 1):
                req_headers = {"Accept": MANIFEST_ACCEPT}
                if hasattr(c, "stream"):
                    with c.stream("GET", current, headers=req_headers) as r:
                        status = int(r.status_code)
                        if status in _REDIRECT_STATUSES:
                            loc = str((getattr(r, "headers", None) or {}).get("location") or "").strip()
                            if not loc or hop >= _MANIFEST_MAX_REDIRECTS:
                                return None, "the registry could not be reached"
                            next_url = urljoin(current, loc)
                            if not next_url.lower().startswith("https://"):
                                return None, "the registry redirected to an unsafe address"
                            assert_safe_webhook_url(next_url, allow_internal=False)
                            current = next_url
                            continue
                        if status == 404:
                            return None, "the registry does not have that name"
                        if status != 200:
                            return None, f"the registry answered {status}"
                        body = _read_json_capped(r, _MANIFEST_MAX_BYTES)
                        break
                else:
                    r = c.get(current, headers=req_headers)
                    status = int(r.status_code)
                    if status in _REDIRECT_STATUSES:
                        loc = str((getattr(r, "headers", None) or {}).get("location") or "").strip()
                        if not loc or hop >= _MANIFEST_MAX_REDIRECTS:
                            return None, "the registry could not be reached"
                        next_url = urljoin(current, loc)
                        if not next_url.lower().startswith("https://"):
                            return None, "the registry redirected to an unsafe address"
                        assert_safe_webhook_url(next_url, allow_internal=False)
                        current = next_url
                        continue
                    if status == 404:
                        return None, "the registry does not have that name"
                    if status != 200:
                        return None, f"the registry answered {status}"
                    body = _read_json_capped(r, _MANIFEST_MAX_BYTES)
                    break
            else:
                return None, "the registry could not be reached"
    except Exception:  # noqa: BLE001 — not known
        return None, "the registry could not be reached"
    if not isinstance(body, dict):
        return None, "the registry's answer had no size"
    total = 0
    seen = False
    for part in [body.get("config")] + list(body.get("layers") or []):
        size = part.get("size") if isinstance(part, dict) else None
        if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
            total += size
            seen = True
    if not seen or total <= 0:
        return None, "the registry's answer had no size"
    with _measured_lock:
        if len(_measured) > 128:
            _measured.clear()
        _measured[url] = (now, total)
    return total, ""


def forget_measured() -> None:
    with _measured_lock:
        _measured.clear()


def server_root(base_url: str) -> str:
    from .probes import normalize_root

    return normalize_root(base_url)


#: Hard cap on bytes buffered from a single fleet library HTTP response (C21-B11).
_MAX_LIBRARY_RESPONSE_BYTES = 4 * 1024 * 1024
_LIBRARY_RESERVED_LOOPBACK_PORTS = frozenset({8787, 8788, 8765})


def _library_reserved_loopback_ports() -> frozenset[int]:
    ports = set(_LIBRARY_RESERVED_LOOPBACK_PORTS)
    for var in ("IRONJARVIS_PORT", "IRONJARVIS_DASHBOARD_PORT", "IRON_PROXY_PORT"):
        raw = str(os.environ.get(var, "") or "").strip()
        if raw.isdigit():
            val = int(raw)
            if 1 <= val <= 65535:
                ports.add(val)
    return frozenset(ports)


def _library_is_loopback_literal(url: str) -> bool:
    import ipaddress
    from urllib.parse import urlsplit

    try:
        host = (urlsplit(str(url or "").strip()).hostname or "").strip().lower().rstrip(".")
    except ValueError:
        return False
    if not host:
        return False
    if host in ("localhost", "ip6-localhost", "ip6-loopback") or host.endswith(".localhost"):
        return True
    bare = host.split("%", 1)[0] if ":" in host else host
    try:
        ip = ipaddress.ip_address(bare)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool(ip.is_loopback or (mapped is not None and mapped.is_loopback))


def _library_address_problem(
    root: str, *, keyed: bool = False, resolve_dns: bool | None = None
) -> str:
    """Validate a fleet library / pull target root against IMDS, link-local,
    DNS rebinding, reserved control-plane loopback ports, and plaintext keys
    over non-local HTTP before opening any socket (C21-B11)."""
    import ipaddress
    import socket
    from urllib.parse import urlsplit

    from ..core import http as _http
    from .anthropic_compat import address_problem
    from .probes import _probe_dns_guard_active, _probe_dns_is_custom_stub

    if resolve_dns is None:
        if _library_is_loopback_literal(root):
            eff_dns = False
        elif _probe_dns_is_custom_stub():
            eff_dns = True
        elif _probe_dns_guard_active():
            eff_dns = False
        else:
            import httpx as _httpx

            client_mod = str(getattr(_http.client, "__module__", "") or "")
            httpx_ok = str(getattr(_httpx.Client, "__module__", "") or "").startswith("httpx")
            eff_dns = httpx_ok and (client_mod.endswith(".http") or client_mod == "http")
    else:
        eff_dns = bool(resolve_dns)

    problem = address_problem(root, keyed=keyed, resolve_dns=eff_dns)
    if problem:
        return problem
    try:
        parts = urlsplit(str(root or "").strip())
        host = (parts.hostname or "").strip().lower().rstrip(".")
        port = parts.port
    except ValueError:
        return "That is not a web address this app can open."
    if port is not None and port in _library_reserved_loopback_ports():
        if _library_is_loopback_literal(root):
            return "That local port is reserved by Iron Jarvis and cannot be used here."
        if eff_dns and not _probe_dns_guard_active():
            bare = host.split("%", 1)[0] if ":" in host else host
            is_lit = False
            try:
                ipaddress.ip_address(bare)
                is_lit = True
            except ValueError:
                pass
            if not is_lit and host:
                try:
                    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
                except OSError:
                    infos = []
                for info in infos:
                    raw_ip = str(info[4][0]).split("%", 1)[0]
                    try:
                        ip = ipaddress.ip_address(raw_ip)
                    except ValueError:
                        continue
                    mapped = getattr(ip, "ipv4_mapped", None)
                    if ip.is_loopback or (mapped is not None and mapped.is_loopback):
                        return "That local port is reserved by Iron Jarvis and cannot be used here."
    return ""


def _hdr_value(headers_raw: Any, name: str) -> str:
    low = name.lower()
    if hasattr(headers_raw, "get"):
        val = headers_raw.get(name)
        if val is None:
            val = headers_raw.get(low)
        if val is not None:
            return str(val)
    try:
        for k, v in dict(headers_raw or {}).items():
            if str(k).lower() == low:
                return str(v)
    except Exception:  # noqa: BLE001
        pass
    return ""


def _read_bounded_sync_response(resp: Any, max_bytes: int) -> Any:
    """Read a streaming sync HTTP response capping BOTH compressed wire bytes
    and incrementally decompressed gzip/deflate bytes at *max_bytes* so a tiny
    gzip bomb cannot spike RAM before hitting the limit (C21-B11)."""
    import httpx
    import zlib

    hdrs = getattr(resp, "headers", None) or {}
    req = getattr(resp, "request", None)
    status = int(getattr(resp, "status_code", 200))

    def _too_large() -> Any:
        return httpx.ReadError(f"response exceeded {max_bytes} bytes", request=req)

    declared = _hdr_value(hdrs, "content-length").strip()
    if declared.isdigit() and int(declared) > max_bytes:
        raise _too_large()

    ce_raw = _hdr_value(hdrs, "content-encoding").strip().lower()
    encodings = [p.strip() for p in ce_raw.split(",") if p.strip() and p.strip() != "identity"]

    iter_raw_fn = getattr(resp, "iter_raw", None)
    iter_bytes_fn = getattr(resp, "iter_bytes", None)
    body = bytearray()
    decoded_here = False
    already_buffered = (
        bool(getattr(resp, "is_stream_consumed", False))
        and isinstance(getattr(resp, "_content", None), (bytes, bytearray))
    )

    if encodings and not (len(encodings) == 1 and encodings[0] in ("gzip", "x-gzip", "deflate")):
        raise httpx.ReadError(
            f"unsupported or stacked Content-Encoding: {ce_raw}", request=req
        )
    if already_buffered:
        cached = getattr(resp, "_content")
        if len(cached) > max_bytes:
            raise _too_large()
        body.extend(cached)
        decoded_here = bool(encodings)
    elif not encodings:
        src_iter = iter_raw_fn if callable(iter_raw_fn) else iter_bytes_fn
        if not callable(src_iter):
            raise AttributeError("response lacks streaming iterator")
        for chunk in src_iter():
            if len(body) + len(chunk) > max_bytes:
                raise _too_large()
            body.extend(chunk)
    else:
        if not callable(iter_raw_fn):
            raise httpx.ReadError("cannot safely bound compressed response without iter_raw", request=req)
        is_gzip = encodings[0] in ("gzip", "x-gzip")
        wbits = (16 + zlib.MAX_WBITS) if is_gzip else zlib.MAX_WBITS
        decomp = zlib.decompressobj(wbits)
        raw_fallback_tried = False
        raw_total = 0

        def _feed_zlib(data_chunk: bytes) -> None:
            nonlocal decomp, raw_fallback_tried
            pending = data_chunk
            while pending:
                remaining = max_bytes - len(body)
                try:
                    out = decomp.decompress(pending, remaining + 1)
                except zlib.error as exc:
                    if not is_gzip and not raw_fallback_tried and not body:
                        raw_fallback_tried = True
                        decomp = zlib.decompressobj(-zlib.MAX_WBITS)
                        try:
                            out = decomp.decompress(pending, remaining + 1)
                        except zlib.error as exc2:
                            raise httpx.DecodingError(str(exc2), request=req) from exc2
                    else:
                        raise httpx.DecodingError(str(exc), request=req) from exc
                if len(body) + len(out) > max_bytes or decomp.unconsumed_tail:
                    raise _too_large()
                body.extend(out)
                if is_gzip and decomp.eof and decomp.unused_data:
                    pending = decomp.unused_data
                    decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
                else:
                    pending = b""

        for chunk in iter_raw_fn():
            raw_total += len(chunk)
            if raw_total > max_bytes:
                raise _too_large()
            if chunk:
                _feed_zlib(chunk)
        try:
            tail = decomp.flush(max(1, max_bytes - len(body) + 1))
        except zlib.error as exc:
            raise httpx.DecodingError(str(exc), request=req) from exc
        if len(body) + len(tail) > max_bytes:
            raise _too_large()
        body.extend(tail)
        decoded_here = True

    if decoded_here:
        raw_items = hdrs.multi_items() if hasattr(hdrs, "multi_items") else dict(hdrs).items()
        out_headers: Any = [
            (k, v)
            for k, v in raw_items
            if str(k).lower() not in ("content-encoding", "content-length")
        ]
    else:
        out_headers = hdrs
    return httpx.Response(status, headers=out_headers, content=bytes(body), request=req)


def _bounded_library_http(
    client: Any,
    method: str,
    url: str,
    *,
    headers: "dict[str, str] | None" = None,
    json_body: Any = None,
    max_bytes: int = _MAX_LIBRARY_RESPONSE_BYTES,
) -> Any:
    """Execute one HTTP request with a hard wire + decompressed response-body
    ceiling so an untrusted/corrupt server or gzip bomb cannot exhaust daemon
    RAM (C21-B11)."""
    import httpx

    req_headers = dict(headers or {})
    if not any(str(k).lower() == "accept-encoding" for k in req_headers):
        req_headers["Accept-Encoding"] = "gzip, deflate"
    kw: dict[str, Any] = {"headers": req_headers}
    if json_body is not None:
        kw["json"] = json_body
    stream_fn = getattr(client, "stream", None)
    if callable(stream_fn):
        try:
            with stream_fn(method, url, **kw) as resp:
                return _read_bounded_sync_response(resp, max_bytes)
        except (AttributeError, NotImplementedError):
            pass
    if method.upper() == "GET" and json_body is None and callable(getattr(client, "get", None)):
        r = client.get(url, headers=headers or {})
    else:
        r = client.request(method, url, **kw)
    raw = getattr(r, "content", None)
    if isinstance(raw, (bytes, bytearray)) and len(raw) > max_bytes:
        raise httpx.ReadError(f"response exceeded {max_bytes} bytes")
    return r


def installed_on(target: "Target", headers: "dict[str, str] | None" = None) -> tuple[list[dict[str, Any]], str]:
    """``(models, why)``: what an Ollama server has installed (``/api/tags``,
    one bounded GET), each ``{id, size_bytes}``; ``([], why)`` when it did not
    answer. LM Studio and llama.cpp's router: their own lists (43-c). Another
    kind, or a paired computer's server (its own Iron Jarvis reads it): what
    the last check of it listed. BLOCKING."""
    if target.computer:
        return list(target.listed), ""
    if target.kind in NATIVE_KINDS:
        installed, _loaded, why = native_lists(target, headers)
        return installed, why
    if target.kind != "ollama":
        return list(target.listed), ""
    root = server_root(target.base_url)
    if not root:
        return [], "it has no address"
    if _library_address_problem(root, keyed=bool(headers)):
        return [], "its address is not allowed"
    try:
        from ..core import http as _http

        with _http.client(timeout=TAGS_TIMEOUT_S, follow_redirects=False, trust_env=False) as c:
            r = _bounded_library_http(c, "GET", f"{root}/api/tags", headers=headers or {})
        if r.status_code != 200:
            return [], f"it answered {r.status_code}"
        rows = (r.json() or {}).get("models") or []
    except Exception:  # noqa: BLE001
        return [], "it did not answer"
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = clean_model_name(row.get("name") or row.get("model"))
        if not name or any(o["id"] == name for o in out):
            continue
        size = row.get("size")
        out.append({"id": name, "size_bytes": size if isinstance(size, int) and size > 0 else None})
    return out[:200], ""


def clean_search_words(raw: Any) -> str:
    """The typed words as they are sent: printable, one space apart, at most
    :data:`MAX_SEARCH_CHARS`."""
    text = "".join(ch if ch.isprintable() else " " for ch in str(raw or ""))
    return " ".join(text.split())[:MAX_SEARCH_CHARS].strip()


_PARAMS_RX = re.compile(r"(?<![A-Za-z0-9.])(\d{1,4}(?:\.\d{1,2})?)[bB](?![A-Za-z0-9])")


def params_from_name(name: str) -> float | None:
    """The parameter count a repository's NAME states ("Qwen3-8B-GGUF" -> 8),
    or ``None``. A mixture's total ("30B-A3B") is the first number."""
    m = _PARAMS_RX.search(str(name or ""))
    if not m:
        return None
    try:
        v = float(m.group(1))
    except ValueError:
        return None
    return v if 0 < v <= 2000 else None


def hf_search(words: str) -> tuple[list[Entry], str]:
    """Hugging Face's model search for *words* (D-43.1): ``(entries, why)``.
    Called ONLY when the user typed in the search box; it sends only the
    words and :data:`HF_FIXED_PARAMS` (no key, no name, no address). What
    comes back is data: a repository id outside a model name's characters is
    dropped. BLOCKING."""
    from ..providers import egress as _egress

    if _egress.local_only_now():
        return [], "not searched while Local only is on"
    text = clean_search_words(words)
    if len(text) < 2:
        return [], ""
    try:
        target_url = f"{HF_API.rstrip('/')}/api/models"
        params = {"search": text, **HF_FIXED_PARAMS}
        with _open_http_client(HF_TIMEOUT_S) as c:
            if hasattr(c, "stream"):
                with c.stream("GET", target_url, params=params) as r:
                    if r.status_code != 200:
                        return [], f"Hugging Face answered {r.status_code}"
                    rows = _read_json_capped(r, _HF_MAX_BYTES)
            else:
                r = c.get(target_url, params=params)
                if r.status_code != 200:
                    return [], f"Hugging Face answered {r.status_code}"
                rows = _read_json_capped(r, _HF_MAX_BYTES)
    except Exception:  # noqa: BLE001
        return [], "Hugging Face could not be reached"
    out: list[Entry] = []
    for row in rows if isinstance(rows, list) else []:
        repo = str((row or {}).get("id") or (row or {}).get("modelId") or "") if isinstance(row, dict) else ""
        name = clean_model_name(f"hf.co/{repo}") if repo.count("/") == 1 else ""
        if not name or is_cloud_name(name):
            continue
        downloads = row.get("downloads")
        said = f"{int(downloads):,} downloads" if isinstance(downloads, int) and downloads >= 0 else ""
        out.append(
            Entry(
                id=name,
                name=repo,
                good_at=f"From Hugging Face{', ' + said if said else ''}. Its size is read when you press Download.",
                ollama=name,
                params_b=params_from_name(repo),
                kind="chat",
                source="huggingface",
            )
        )
        if len(out) >= 20:
            break
    return out, ""


# --------------------------------------------------------------------------- #
# the servers a model can be downloaded into
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Target:
    id: str
    label: str
    kind: str
    base_url: str
    this_pc: bool
    node: Any = None
    #: True for Ollama on this PC that is not a saved model server yet.
    seen_only: bool = False
    listed: tuple = ()
    #: Does what this server has reach the model menu? A saved model server
    #: only when it is routable (the menu lists ``fleet.routable_nodes()``
    #: alone); Ollama on this PC that is not saved only when an Ollama
    #: address on this PC is saved (:func:`_menu_lists_this_pc_ollama`; with
    #: none, the menu lists no Ollama model). A finished download says "in
    #: the model menu" only when this is True.
    in_menu: bool = False
    #: When it is not in the menu and one step puts it there, that step in
    #: words (:data:`CONNECT_OLLAMA_STEP`); else "".
    menu_step: str = ""
    #: 43-c: a server on a PAIRED computer: that computer's name here
    #: ("desk"), the pairing's id, the server's id there, whether that
    #: computer lets this one see and manage its models (``True``: it said so
    #: and listed this server; ``False``: off, or not said), and its last
    #: answer for this server (``peers/library_door``: cleaned, its presses
    #: already held to its kind's). "" / ``None`` for every other server.
    computer: str = ""
    peer_id: str = ""
    remote_id: str = ""
    manage: "bool | None" = None
    remote: Any = None

    @property
    def downloads(self) -> bool:
        if self.computer:
            # The other computer's word, never more than its kind can do.
            return (
                self.manage is True
                and isinstance(self.remote, dict)
                and self.remote.get("downloads") is True
                and ABILITIES.get(self.kind, {}).get("download") is True
            )
        return self.kind in DOWNLOADS_FOR

    def where_words(self) -> str:
        if self.kind == "ollama":
            return "the drive Ollama uses" if self.this_pc else f"the drive {self.label} uses"
        if self.kind == "lmstudio":
            return "the drive LM Studio uses" if self.this_pc else f"the drive {self.label} uses"
        return "its drive"


#: The id of Ollama on this PC when it is not a saved server.
THIS_PC_OLLAMA = "ollama"


def _listed_of(sampler: Any, node_id: str) -> tuple:
    try:
        listing = getattr(sampler, "listing", None)
        pairs = list(listing()) if callable(listing) else [(s, True) for s in sampler.snapshots()]
    except Exception:  # noqa: BLE001
        return ()
    for snap, _checked in pairs:
        node = getattr(snap, "node", None)
        if getattr(node, "id", None) != node_id:
            continue
        rows = []
        for m in getattr(snap, "models", []) or []:
            name = clean_model_name(getattr(m, "id", ""))
            if name:
                rows.append({"id": name, "size_bytes": getattr(m, "size_bytes", None)})
        return tuple(rows)
    return ()


def _ollama_seen_here() -> bool:
    """Is Ollama installed or answering on this PC (the cached answer, never
    a wait)? False while the suite keeps the real Ollama out of reach
    (``cli_detect._OLLAMA_PROBE_FORCED_OFF``)."""
    try:
        from ..providers import cli_detect, ollama_seen

        if getattr(cli_detect, "_OLLAMA_PROBE_FORCED_OFF", False):
            return False

        state = ollama_seen.state()
        return bool(state.installed or state.running)
    except Exception:  # noqa: BLE001
        return False


def _this_pc_ollama_address() -> str:
    try:
        from ..providers.cli_detect import OLLAMA_API

        return str(OLLAMA_API)
    except Exception:  # noqa: BLE001
        return "http://127.0.0.1:11434"


def _menu_lists_this_pc_ollama(d: Any) -> bool:
    """Does the model menu list Ollama on this PC's models? Only when the
    saved Ollama address is on this PC: the menu adds its Ollama row and asks
    Ollama for its models only ``if cfg.ollama_base_url``
    (``connections.build_selectable_models``), and the router refuses Ollama
    while it is unset (``ProviderManager.available``). Never raises."""
    try:
        url = getattr(getattr(getattr(d, "platform", None), "config", None), "ollama_base_url", None)
        return bool(str(url or "").strip()) and HW.on_this_pc(str(url))
    except Exception:  # noqa: BLE001 — not known = not claimed
        return False


def targets(d: Any, *, paired: bool = False) -> list[Target]:
    """Every server the library can show: the saved model servers (top
    level, switched on), and Ollama on this PC when it is not saved yet but
    is installed or answering (the starter model downloads there). Ollama
    first, this PC first. Never raises.

    *paired* (43-c): add the servers of each paired computer
    (:func:`_paired_targets`). Only the library's own views ask for them
    (``library_view``, ``peers/library_door``, chat's library tools), and
    every press on one goes through that computer's own door. Every other
    caller (search by meaning, the downloads' places, a press made here)
    gets this computer's and the network's servers only: a paired computer's
    server is never asked directly, and never used for anything its pairing
    did not grant."""
    out: list[Target] = []
    fleet = getattr(d, "fleet", None)
    sampler = getattr(d, "fleet_sampler", None)
    ask = ASKING.get()
    try:
        nodes = list(fleet.nodes()) if fleet is not None else []
    except Exception:  # noqa: BLE001
        nodes = []
    for node in nodes:
        if getattr(node, "parent_id", "") or not getattr(node, "enabled", True):
            continue
        if getattr(node, "source", "") == "peer":
            continue  # next leaps 42-a: another computer's (43-c: :func:`_paired_targets`)
        base = str(getattr(node, "base_url", "") or "")
        if ask is not None and not HW.on_this_pc(base):
            continue  # 43-c: a paired computer manages this computer's OWN servers only
        out.append(
            Target(
                id=str(node.id),
                label=str(getattr(node, "label", "") or node.id),
                kind=str(getattr(node, "kind", "unknown") or "unknown"),
                base_url=base,
                this_pc=HW.on_this_pc(base),
                node=node,
                listed=_listed_of(sampler, str(node.id)),
                in_menu=getattr(node, "routable", False) is True,
            )
        )
    has_here = any(t.kind == "ollama" and t.this_pc for t in out) or any(t.id == THIS_PC_OLLAMA for t in out)
    if not has_here and _ollama_seen_here():
        address = _this_pc_ollama_address()
        if HW.on_this_pc(address):
            listed = _menu_lists_this_pc_ollama(d)
            out.append(
                Target(
                    THIS_PC_OLLAMA, "Ollama on this PC", "ollama", address, True, seen_only=True,
                    in_menu=listed, menu_step="" if listed else CONNECT_OLLAMA_STEP,
                )
            )
    out.sort(key=lambda t: (t.kind != "ollama", not t.this_pc))
    if ask is not None:
        here = ask.here or "This computer"
        return [
            Target(
                t.id, f"{here} · {'Ollama' if t.id == THIS_PC_OLLAMA else t.label}", t.kind, t.base_url, True,
                node=t.node, seen_only=t.seen_only, listed=t.listed, in_menu=t.in_menu, menu_step=t.menu_step,
            )
            for t in out
        ]
    if paired:
        seen = {t.id for t in out}
        out += [t for t in _paired_targets(d) if t.id not in seen]
    return out


#: 43-c: no more than this many servers of one paired computer are listed.
MAX_PAIRED_SERVERS = 16


def remote_target(node_id: str, computer: str, manage: bool, server: dict[str, Any], *, node: Any = None,
                  peer_id: str = "", listed: tuple = ()) -> Target:
    """A server on a paired computer, from that computer's last answer for it
    (*server*, cleaned by ``peers/library_door``). Its kind is the one that
    computer read; anything else is "unknown" (no press)."""
    kind = str(server.get("kind") or "unknown")
    if kind not in ABILITIES:
        kind = "unknown"
    label = str(server.get("label") or "") or (f"{computer} · {server.get('id')}" if computer else str(node_id))
    return Target(
        id=str(node_id),
        label=label[:120],
        kind=kind,
        base_url=str(getattr(node, "base_url", "") or ""),
        this_pc=False,
        node=node,
        listed=tuple(listed),
        in_menu=bool(node is not None and getattr(node, "routable", False) is True),
        computer=computer,
        peer_id=peer_id,
        remote_id=str(server.get("id") or ""),
        manage=manage is True,
        remote=server,
    )


def _paired_targets(d: Any) -> list[Target]:
    """43-c: the servers of each paired computer: those it lets this one see
    and manage (its last answer, ``d.peer_libraries``, kept by
    ``peers/library_door``), and those it shares through "Use my models"
    (42-a's nodes) that are not among them. Never a request; never raises."""
    out: list[Target] = []
    fleet = getattr(d, "fleet", None)
    try:
        peer_nodes = {str(n.id): n for n in fleet.peer_nodes()} if fleet is not None else {}
    except Exception:  # noqa: BLE001 — a double without paired computers
        peer_nodes = {}
    from ..peers import library_door as LD

    # Fifth review: the libraries and what each last ask came to, read under
    # one lock, so a server's words say what was known at one moment.
    libs, marks = LD.held(d)

    def _listed(nid: str) -> tuple:
        try:
            return tuple({"id": m, "size_bytes": None} for m in fleet.peer_models(nid))
        except Exception:  # noqa: BLE001
            return ()

    from ..peers.model_relay import peer_node_id

    for peer_id, lib in libs.items():
        if not isinstance(lib, dict) or not lib.get("manage"):
            continue
        for server in list(lib.get("servers") or [])[:MAX_PAIRED_SERVERS]:
            nid = peer_node_id(str(peer_id), str(server.get("id") or ""))
            out.append(remote_target(nid, str(lib.get("name") or ""), True, server, node=peer_nodes.get(nid),
                                     peer_id=str(peer_id), listed=_listed(nid)))
    seen = {t.id for t in out}
    for nid, node in peer_nodes.items():
        if nid in seen or not getattr(node, "enabled", True):
            continue
        peer_id = str(getattr(node, "peer_id", "") or "")
        lib = libs.get(peer_id) if isinstance(libs.get(peer_id), dict) else {}
        computer = str(lib.get("name") or "")
        if not computer:
            try:
                computer = str(fleet.peer_name(nid) or "")
            except Exception:  # noqa: BLE001
                computer = ""
        base = str(getattr(node, "base_url", "") or "")
        sid = base.rstrip("/").rsplit("/", 1)[-1] if "/peer/v1/models/" in base else ""
        # Shared for chat only: what can be done through "Use my models" is
        # chat, so its kind there is a plain OpenAI-compatible server.
        # ``manage_state`` (fifth review): what this computer knows of that
        # computer's "See and manage my models" for it (``MANAGE_*``): on
        # (this server is not among those it lets it manage), or what its
        # last ask came to; its words say only that (``not_managed_words``).
        state = LD.manage_state_in(libs, marks, peer_id)
        server = {"id": sid, "label": str(getattr(node, "label", "") or nid), "kind": "openai-compat",
                  "manage_on": state == MANAGE_ON, "manage_state": state}
        out.append(remote_target(nid, computer, False, server, node=node, peer_id=peer_id, listed=_listed(nid)))
    return out


def target_for(d: Any, node_id: str) -> Target:
    want = str(node_id or "").strip()
    for t in targets(d):
        if t.id == want:
            return t
    raise LibraryProblem("That model server is not one of yours.", status=404)


def hardware_for(target: Target, *, force: bool = False) -> HW.Hardware:
    """This PC's numbers for a server on this PC (Ollama's drive for Ollama),
    "not known" for a server on another computer. BLOCKING."""
    if not target.this_pc:
        return HW.NOT_KNOWN
    folder: Any = HW.ollama_models_dir() if target.kind == "ollama" else ""
    return HW.this_pc(folder, force=force)


def auth_headers(d: Any, target: Target) -> dict[str, str]:
    if target.node is None:
        return {}
    try:
        from ..daemon.routes.fleet import fleet_auth_kw

        return dict(fleet_auth_kw(getattr(d, "fleet", None), target.node).get("headers") or {})
    except Exception:  # noqa: BLE001
        return {}


# --------------------------------------------------------------------------- #
# the views
# --------------------------------------------------------------------------- #
def entry_view(e: Entry, hw: HW.Hardware, installed: list[dict[str, Any]], *, downloads: bool) -> dict[str, Any]:
    need = memory_needed(e.params_b, e.about_bytes)
    mark, basis = fit(need, hw)
    have = any(same_model(row["id"], e.ollama) for row in installed)
    return {
        "id": e.id,
        "name": e.name,
        "good_at": e.good_at,
        "model": e.ollama,
        "source": e.source,
        "params_b": e.params_b,
        "active_b": e.active_b,
        "context": e.context,
        "tools": e.tools,
        "vision": e.vision,
        "size_bytes": e.about_bytes,
        "size_from": "about" if e.about_bytes else "",
        "size_words": (f"about {fmt_bytes(e.about_bytes)}" if e.about_bytes else "size shown before it starts"),
        "memory_bytes": need,
        # Memory, in the units the PC's own memory is shown in (fit_words).
        "memory_words": (f"about {fmt_room(need)}" if need else "not known"),
        "fit": mark,
        "fit_basis": basis,
        "fit_words": fit_words(mark, hw),
        "installed": have,
        "can_download": downloads and not have,
        "kind": e.kind,
        "checked": e.checked,
    }


def summary_words(target: Target, hw: HW.Hardware, rows: list[dict[str, Any]], this_name: str = "") -> str:
    """The line on top: "This PC has 64 GB of memory and 412 GB free on the
    drive Ollama uses. 7 of the 13 models below fit." Only what was read.
    A server at a plain address on another computer: "not known", why, and
    "Pair it"; a paired computer's that it does not let this one see: why,
    and "switch it on there" (43-c), only when it answered 403 (fifth
    review: ``manage_state_of``); any other state, what is known of it."""
    if target.computer:
        if target.manage is True:
            return "Free space: not known."  # replaced by that computer's own line (library_door.view)
        if manage_state_of(target) == MANAGE_OFF:
            return paired_off_words(target.computer, this_name)
        return "Free space: not known. " + not_managed_words(target)
    if not target.this_pc:
        return NOT_KNOWN_WORDS
    parts: list[str] = []
    if hw.total_ram:
        mem = f"{fmt_room(hw.total_ram)} of memory"
        if hw.gpu_total:
            mem += f", a graphics card with {fmt_room(hw.gpu_total)}"
        parts.append(mem)
    if hw.model_disk_free is not None and target.kind == "ollama":
        parts.append(f"{fmt_room(hw.model_disk_free)} free on {target.where_words()}")
    here = _here()[0]
    lead = f"{here} has {' and '.join(parts)}." if parts else f"{here}'s memory could not be read."
    fits = sum(1 for r in rows if r.get("fit") == FITS)
    known = [r for r in rows if r.get("fit") != UNKNOWN]
    if known:
        lead += f" {fits} of the {len(rows)} models below fit." if fits != 1 else f" 1 of the {len(rows)} models below fits."
    if hw.total_ram and hw.gpus is None:
        lead += " Graphics memory is not known here, so fit is judged by the PC's memory."
    return lead


def _this_name_of(d: Any) -> str:
    """This computer's own name, as its pairings know it ("" when not read).
    BLOCKING (one read of the pairing store); never raises."""
    try:
        from ..peers.store import store_for

        platform = getattr(d, "platform", None)
        return str(store_for(platform).this_name() or "") if platform is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def download_why(target: Target) -> str:
    if target.downloads:
        return ""
    if target.computer and target.manage is not True:
        # 43-c (review): a paired computer's server this one may not manage
        # (its kind here is only how chat reaches it, never what it is).
        return not_managed_words(target)
    return NO_DOWNLOAD_WORDS.get(target.kind, NO_DOWNLOAD_WORDS["unknown"])


def target_view(t: Target) -> dict[str, Any]:
    return {
        "id": t.id,
        "label": t.label,
        "kind": t.kind,
        "this_pc": t.this_pc,
        "seen_only": t.seen_only,
        "in_menu": t.in_menu,
        "menu_step": t.menu_step,
        "downloads": t.downloads,
        "abilities": dict(ABILITIES.get(t.kind, ABILITIES["unknown"])),
        "download_why": download_why(t),
        # 43-b: Load, Unload and Remove for its installed models, or why not.
        "actions": actions_of(t),
        # 43-c: the paired computer it is on ("" for any other), whether it
        # lets this one see and manage its models, and "Pair it" for a server
        # at a plain address on another computer.
        "computer": t.computer,
        "manage": t.manage if t.computer else None,
        "pair_it": PAIR_HREF if not t.this_pc and not t.computer else "",
    }


def library_view(d: Any, node_id: str = "", q: str = "") -> dict[str, Any]:
    """``GET /fleet/library``: the servers, the chosen one's hardware, the
    shipped list marked against it, what it has installed, and (only when
    *q* has words) Hugging Face's answer. BLOCKING.

    A paired computer's server (43-c) reads here as "not known" with no
    press: ``peers/library_door.view`` asks that computer and shows ITS
    answer when it lets this one see and manage its models."""
    all_targets = targets(d, paired=True)
    view: dict[str, Any] = {
        "servers": [target_view(t) for t in all_targets],
        "server": None,
        "hardware": None,
        "summary": "",
        "models": [],
        "installed": [],
        "installed_why": "",
        # 43-b: each installed model, loaded or not, with its presses.
        "installed_models": [],
        "search": {"words": clean_search_words(q), "models": [], "why": ""},
        "checked": catalog_checked(),
        "free_floor": FREE_FLOOR,
    }
    if not all_targets:
        # Browse before installing anything: the list marked against this
        # PC's memory, with no Download (there is nowhere to download to).
        here = Target("", "this PC", "unknown", "", True)
        hw = hardware_for(here)
        rows = [entry_view(e, hw, [], downloads=False) for e in catalog()]
        view.update(
            hardware=hw.view(),
            models=rows,
            summary=f"{NO_SERVER_WORDS} {summary_words(here, hw, rows)}",
        )
        return view
    want = str(node_id or "").strip()
    target = next((t for t in all_targets if t.id == want), None) if want else None
    if target is None:
        target = all_targets[0]
    hw = hardware_for(target)
    headers = auth_headers(d, target)
    installed, why = installed_on(target, headers)
    loaded, loaded_why = loaded_on(target, headers) if not why else ([], why)
    rows = [entry_view(e, hw, installed, downloads=target.downloads) for e in catalog()]
    view.update(
        server=target_view(target),
        hardware=hw.view(),
        summary=summary_words(target, hw, rows, _this_name_of(d) if target.computer else ""),
        models=rows,
        installed=installed,
        installed_why=why,
        installed_models=installed_rows(target, installed, loaded, loaded_why),
    )
    words = view["search"]["words"]
    if len(words) >= 2:
        found, swhy = hf_search(words)
        view["search"] = {
            "words": words,
            "models": [entry_view(e, hw, installed, downloads=target.downloads) for e in found],
            "why": swhy,
        }
    return view


def preview(d: Any, node_id: str, model: str) -> dict[str, Any]:
    """What a download of *model* into *node_id* would be, BEFORE it starts:
    its name, source, exact size (``measured``) or the list's (``about``),
    the free space after, and the refusal sentence when it may not start.
    BLOCKING (one manifest read)."""
    target = target_for(d, node_id)
    name = clean_model_name(model)
    entry = entry_for(model)
    if entry is not None:
        name = entry.ollama
    if not name:
        raise LibraryProblem(BAD_NAME_WORDS, status=400)
    if is_cloud_name(name):
        raise LibraryProblem(CLOUD_WORDS.format(name=name))
    if not target.downloads:
        raise LibraryProblem(download_why(target))
    size, why = measured_size(name)
    size_from = "measured" if size is not None else ""
    if size is None and entry is not None and entry.about_bytes:
        size, size_from = entry.about_bytes, "about"
    hw = hardware_for(target, force=True)
    after = free_after(size, hw)
    refusal = floor_problem(name, size, hw, target.where_words())
    shown = entry.name if entry is not None else name
    if size is None:
        size_words = "size not known"
    else:
        size_words = fmt_bytes(size) if size_from == "measured" else f"about {fmt_bytes(size)}"
    if after is not None:
        after_words = f"{fmt_room(max(after, 0))} free after"
    elif not target.this_pc:
        after_words = "free space after: not known (this server does not report it)"
    else:
        after_words = "free space after: not known"
    return {
        "server": target_view(target),
        "model": name,
        "name": shown,
        "source": source_words(name),
        "size_bytes": size,
        "size_from": size_from,
        "size_why": why if size_from != "measured" else "",
        "size_words": size_words,
        "free_bytes": hw.model_disk_free,
        "free_after": after,
        "free_after_words": after_words,
        "model_dir": hw.model_dir,
        "refusal": refusal,
        "can_start": not refusal,
        "partial_words": PARTIAL_KEPT_WORDS,
        "card_words": (
            f"Downloads {shown} ({name}) from {source_words(name)} into {target.label}: {size_words}, "
            f"{after_words}."
        ),
    }


# =========================================================================== #
# 43-b: Load, Unload and Remove, and the room a loaded model has (next leaps
# 43-b, R3.29)
# =========================================================================== #
# Each installed model on a server whose kind can do it (:data:`ACTS_FOR`,
# from :data:`ABILITIES`) has Load, Unload and Remove; any other kind gets no
# press and says why (:data:`NO_ACTION_WORDS`).
#
# THE ROOM A LOADED MODEL HAS. Iron Jarvis asks Ollama through its
# OpenAI-compatible address (``/v1/chat/completions``), and that address has
# no way to send a context size: Ollama's own code fills only stop,
# num_predict, temperature, seed, the two penalties and top_p from it
# (``openai/openai.go`` ``FromChatRequest``). Ollama reloads a model whose
# loaded context differs from the one a request asks for
# (``server/sched.go`` ``reloadReason``: "runner options changed"; two
# automatic sizes count as equal). So a model loaded with a size Iron Jarvis
# chose would be loaded AGAIN, at Ollama's own size, by the first chat that
# reaches it, and a window written for the chosen size would then be wrong:
# chat would send more than the model holds and Ollama would cut the start
# without a word. Load therefore loads the model exactly as Iron Jarvis's
# chats will use it (no size of its own, so the first answer does not wait
# for a second load), READS BACK the room Ollama gave it (``/api/ps``
# ``context_length``), and writes THAT into ``model_context_windows`` through
# the settings writer (with Undo): the window chat plans against is the one
# the model really has. Free memory then decides what is SAID: when the
# loaded model uses more memory than this PC had free, Load says so and names
# the largest room, in steps of 8k, that would fit (:func:`choose_context`,
# at most the model's own), as the one setting that changes it for every app
# (Ollama's own "Context length"). Nothing is guessed: a size Ollama does not
# report is "not known" and nothing is written.
#
# Remove deletes ONE model, never a list (``docs/rules/tools.md``: a bulk
# action moves; nothing here is bulk). It cannot be undone and says so; the
# route refuses it without the card's own press (``confirm``) and chat's
# ``model_remove`` asks on a card every time.
#
# Every action on one server holds that server's lock
# (:func:`server_action`, keyed by the server's address, so two saved names
# for one Ollama share it); a download into it (``pulls.start_download``)
# takes the same lock to start, so a model is never removed while a download
# of it starts. Everything here is BLOCKING (network, the settings file):
# the routes and tools run it off the event loop.

LOAD = "load"
UNLOAD = "unload"
REMOVE = "remove"
ACTIONS = (LOAD, UNLOAD, REMOVE)

#: The kinds this version loads, unloads and removes for, each through its own
#: API (43-c: LM Studio 0.4's ``/api/v1/models/load|unload`` and llama.cpp's
#: router ``/models/load|unload``; neither can remove: :data:`NO_REMOVE_WORDS`).
ACTS_FOR: frozenset[str] = frozenset({"ollama", "lmstudio", "llamacpp"})
#: 43-c: why a kind that loads and unloads offers no Remove.
NO_REMOVE_WORDS: dict[str, str] = {
    "lmstudio": "LM Studio lets no other app delete a model: remove it in LM Studio's own app (My Models).",
    "llamacpp": "llama.cpp cannot delete a model through its address: delete the model's file in its models folder.",
}
#: Loading a large model from a slow drive can take minutes.
LOAD_TIMEOUT_S = 300.0
UNLOAD_TIMEOUT_S = 60.0
REMOVE_TIMEOUT_S = 60.0
PS_TIMEOUT_S = 3.0
#: Ollama unloads in its scheduler AFTER it answers the request (``ollama ps``
#: shows such a model as "Stopping..."), so one read straight after can still
#: list it. Unload reads again, up to this many times, this far apart, before
#: it says the server still lists it.
UNLOAD_READS = 6
UNLOAD_READ_GAP_S = 0.5
#: The pause between those reads (a test hands in its own, never a sleep).
_pause = time.sleep
#: Ollama's ``keep_alive`` for Load: kept until Unload or Ollama restarts (a
#: chat that reaches it later sends none, so Ollama keeps this one).
KEEP_LOADED = -1
#: The steps the room is said in (8k = 8,192).
CONTEXT_STEP = 8192
#: Characters per token and per page, as the rest of the app says "pages".
_CHARS_PER_TOKEN = 3.6
_PAGE_CHARS = 3000

#: Why a server gets no Load, Unload or Remove, by kind.
NO_ACTION_WORDS: dict[str, str] = {
    "vllm": (
        "vLLM serves the one model it was started with: which model, and how much it holds, are set when vLLM "
        "starts, so Iron Jarvis cannot load, unload or remove its models."
    ),
    "omlx": (
        "oMLX loads and unloads its own models, so Iron Jarvis cannot load, unload or remove them here."
    ),
    "tensorfold": (
        "TensorFold serves the models it was started with, so Iron Jarvis cannot load, unload or remove its models."
    ),
    "strata": (
        "Strata serves the models it was started with, so Iron Jarvis cannot load, unload or remove its models."
    ),
    "litellm": (
        "A LiteLLM gateway passes requests on to other servers, so there is nothing to load or remove in it. "
        "Do it on the server behind it."
    ),
    "openai-compat": (
        "This server reads as a plain OpenAI-compatible server (LM Studio, llama.cpp and others read this way), "
        "so Iron Jarvis cannot load, unload or remove its models. Do it in its own app."
    ),
    "unknown": "Iron Jarvis has not told yet what kind of server this is, so it offers no Load, Unload or Remove here.",
}
REMOVE_WORDS = "This cannot be undone. You can download it again{size}."
#: An unload journals nothing (no Undo loads a model back): its way back.
UNLOAD_BACK_WORDS = "Press Load to load it again."
REMOVE_ASKS = "Remove asks first: press Remove on its card on Model servers › Models, or ask in chat."
NOT_INSTALLED_WORDS = "{name} is not on {server}. Download it first on Model servers › Models."
BUSY_ACTION_WORDS = "{server} is busy loading, unloading or removing a model. Wait for it to finish, then try again."
DOWNLOADING_WORDS = "{name} is downloading into {server} now. Cancel it first, or wait for it to finish."
NOT_ANSWERING_WORDS = "{server} did not answer ({why}), so nothing was changed."
TOO_BIG_ADVICE = (
    "Loaded, it uses {used} and this PC had {free} free, so it may answer slowly. "
    "{fit} Ollama's own setting Context length changes it for every program; "
    "then press Load again so chat plans for the new room at once."
)


def actions_of(target: "Target") -> dict[str, Any]:
    """What the library offers for *target*'s installed models: ``{"load",
    "unload", "remove": bool, "why": words}`` (``why`` is "" when all three
    are offered). From :data:`ABILITIES`, for the kinds this version acts
    for ("router": llama.cpp's router mode, the only mode its kind is given
    for). A paired computer's server (43-c): what that computer said it
    offers, never more than its kind can do; none while it does not let
    this one manage its models. Never raises."""
    ab = ABILITIES.get(target.kind, {})
    if target.computer:
        said = target.remote.get("actions") if isinstance(target.remote, dict) else None
        if target.manage is not True:
            return {a: False for a in ACTIONS} | {"why": not_managed_words(target)}
        if not isinstance(said, dict):  # it did not say (never "off": it lets this one manage)
            return {a: False for a in ACTIONS} | {"why": ""}
        acts = {a: said.get(a) is True and ab.get(a) in (True, "router") for a in ACTIONS}
        why = str(said.get("why") or "")[:400] if not all(acts.values()) else ""
        return acts | {"why": why}
    if target.kind in ACTS_FOR:
        acts = {a: ab.get(a) in (True, "router") for a in ACTIONS}
        return acts | {"why": "" if acts[REMOVE] else NO_REMOVE_WORDS.get(target.kind, "")}
    return {a: False for a in ACTIONS} | {"why": NO_ACTION_WORDS.get(target.kind, NO_ACTION_WORDS["unknown"])}


def pages_words(tokens: Any) -> str:
    """The room a model holds, as the app says it: "Holds about 39 pages at
    once" (a page is 3,000 characters; ``""`` when not known)."""
    if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens <= 0:
        return ""
    pages = int(tokens * _CHARS_PER_TOKEN / _PAGE_CHARS + 0.5)
    if pages < 1:
        return "Holds less than a page at once"
    return f"Holds about {pages} page{'s' if pages != 1 else ''} at once"


def step_words(tokens: int) -> str:
    """``32768`` -> ``32k`` (how Ollama's Context length setting writes it)."""
    return f"{tokens // 1024}k" if tokens >= 1024 and tokens % 1024 == 0 else f"{tokens:,}"


def choose_context(free: Any, weights: Any, per_token: Any, limit: Any, step: int = CONTEXT_STEP) -> int | None:
    """The largest room, in steps of *step* tokens, whose memory fits in
    *free* bytes next to the model's *weights*, at most *limit* (the model's
    own). ``None`` when not even one step fits, or anything is not known."""
    nums = (free, weights, per_token, limit)
    if any(not isinstance(n, (int, float)) or isinstance(n, bool) or n <= 0 for n in nums):
        return None
    room = float(free) - float(weights)
    if room <= 0:
        return None
    steps = min(int(room / float(per_token)) // step, int(limit) // step)
    return steps * step if steps >= 1 else None


# --- one action per server at a time ------------------------------------- #
_server_locks_guard = threading.Lock()
_server_locks: dict[str, threading.Lock] = {}


def server_key(base_url: str) -> str:
    """One key per model server, whatever it was saved as: loopback spellings
    (``localhost``, ``127.0.0.1``, ``::1``) are this PC. Never raises."""
    from urllib.parse import urlsplit

    root = server_root(str(base_url or "")).lower()
    try:
        parts = urlsplit(root if "://" in root else "http://" + root)
        host = (parts.hostname or "").rstrip(".")
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except Exception:  # noqa: BLE001
        return root
    if HW.on_this_pc(root):
        host = "this-pc"
    return f"{host}:{port}"


class server_action:  # noqa: N801 — used as ``with server_action(target):``
    """Holds *target*'s server lock for one action; a second action on the
    same server meanwhile is refused in words (never a wait of minutes)."""

    def __init__(self, target: "Target") -> None:
        key = server_key(target.base_url) or target.id
        with _server_locks_guard:
            self._lock = _server_locks.setdefault(key, threading.Lock())
        self._label = target.label

    def __enter__(self) -> "server_action":
        if not self._lock.acquire(blocking=False):
            raise LibraryProblem(BUSY_ACTION_WORDS.format(server=self._label))
        return self

    def __exit__(self, *exc: Any) -> None:
        self._lock.release()


# --- what the server says ------------------------------------------------- #
def loaded_on(target: "Target", headers: "dict[str, str] | None" = None) -> tuple[list[dict[str, Any]], str]:
    """``(models, why)``: what an Ollama server has loaded now (``/api/ps``,
    one bounded GET), each ``{id, size_bytes, vram_bytes, context}`` (a
    number it did not report is ``None``); ``([], why)`` when it did not
    answer or is another kind. LM Studio and llama.cpp's router: their own
    lists (43-c; neither reports memory use: ``None``). BLOCKING."""
    if target.computer:
        return [], ""
    if target.kind in NATIVE_KINDS:
        _installed, loaded, why = native_lists(target, headers)
        return loaded, why
    if target.kind != "ollama":
        return [], ""
    root = server_root(target.base_url)
    if not root:
        return [], "it has no address"
    if _library_address_problem(root, keyed=bool(headers)):
        return [], "its address is not allowed"
    try:
        from ..core import http as _http

        with _http.client(timeout=PS_TIMEOUT_S, follow_redirects=False, trust_env=False) as c:
            r = _bounded_library_http(c, "GET", f"{root}/api/ps", headers=headers or {})
        if r.status_code != 200:
            return [], f"it answered {r.status_code}"
        rows = (r.json() or {}).get("models") or []
    except Exception:  # noqa: BLE001
        return [], "it did not answer"

    def _n(v: Any) -> int | None:
        return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None

    out: list[dict[str, Any]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        name = clean_model_name(row.get("name") or row.get("model"))
        if not name or any(o["id"] == name for o in out):
            continue
        out.append({
            "id": name,
            "size_bytes": _n(row.get("size")),
            "vram_bytes": _n(row.get("size_vram")),
            "context": _n(row.get("context_length")),
        })
    return out[:100], ""


#: 43-c: the kinds read through their own lists (installed and loaded).
NATIVE_KINDS: frozenset[str] = frozenset({"lmstudio", "llamacpp"})
#: The kinds whose list says which models are loaded now.
LOADED_KNOWN: frozenset[str] = frozenset({"ollama"}) | NATIVE_KINDS


def native_lists(
    target: "Target", headers: "dict[str, str] | None" = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    """``(installed, loaded, why)`` from LM Studio's ``/api/v1/models`` or
    llama.cpp's router ``/models`` (one bounded GET). Each loaded row is
    ``{id, size_bytes, vram_bytes, context, instances}``; a number the
    server does not report is ``None`` (neither reports memory use; llama.cpp
    reports no room either). BLOCKING; never raises."""
    from .probes import llamacpp_models, lmstudio_models

    root = server_root(target.base_url)
    if not root:
        return [], [], "it has no address"
    if _library_address_problem(root, keyed=bool(headers)):
        return [], [], "its address is not allowed"
    path = "/api/v1/models" if target.kind == "lmstudio" else "/models"
    try:
        from ..core import http as _http

        with _http.client(timeout=TAGS_TIMEOUT_S, follow_redirects=False, trust_env=False) as c:
            r = _bounded_library_http(c, "GET", f"{root}{path}", headers=headers or {})
        if r.status_code != 200:
            return [], [], f"it answered {r.status_code}"
        payload = r.json()
    except Exception:  # noqa: BLE001
        return [], [], "it did not answer"
    if not isinstance(payload, dict):
        return [], [], "its answer could not be read"
    entries = lmstudio_models(payload) if target.kind == "lmstudio" else llamacpp_models(payload)
    instances: dict[str, list[str]] = {}
    if target.kind == "lmstudio":
        for m in payload.get("models") or []:
            if isinstance(m, dict) and m.get("key"):
                instances[str(m["key"])] = [
                    str(i.get("id")) for i in (m.get("loaded_instances") or []) if isinstance(i, dict) and i.get("id")
                ][:8]
    installed: list[dict[str, Any]] = []
    loaded: list[dict[str, Any]] = []
    for e in entries:
        name = clean_model_name(e.id)
        if not name or any(o["id"] == name for o in installed):
            continue
        installed.append({"id": name, "size_bytes": e.size_bytes if e.size_bytes and e.size_bytes > 0 else None})
        if e.loaded:
            loaded.append({"id": name, "size_bytes": None, "vram_bytes": None,
                           "context": e.context_length if e.context_length and e.context_length > 0 else None,
                           "instances": instances.get(e.id, [])})
    return installed[:200], loaded[:100], ""


def installed_rows(
    target: "Target", installed: list[dict[str, Any]], loaded: list[dict[str, Any]], loaded_why: str = ""
) -> list[dict[str, Any]]:
    """The Installed list: each model the server has, whether it is loaded
    now (``None`` = not known), the room it was given and the memory it
    uses, and the presses its kind allows."""
    acts = actions_of(target)
    out: list[dict[str, Any]] = []
    for row in installed:
        name = str(row.get("id") or "")
        live = next((x for x in loaded if same_model(x["id"], name)), None)
        known = target.kind in LOADED_KNOWN and not target.computer and not loaded_why
        is_loaded: bool | None = (live is not None) if known else None
        entry = entry_for(name)
        out.append({
            "id": name,
            "name": entry.name if entry is not None else name,
            "size_bytes": row.get("size_bytes"),
            "size_words": fmt_bytes(row.get("size_bytes")),
            "loaded": is_loaded,
            "context": live.get("context") if live else None,
            "room_words": pages_words(live.get("context")) if live else "",
            "memory_words": fmt_room(live.get("size_bytes")) if live and live.get("size_bytes") else "",
            "can_load": acts[LOAD] and is_loaded is not True,
            "can_unload": acts[UNLOAD] and is_loaded is True,
            "can_remove": acts[REMOVE],
        })
    return out


def _installed_name(d: Any, target: "Target", model: str) -> tuple[str, int | None]:
    """The name *model* has on *target* (``llama3.2`` -> ``llama3.2:latest``)
    and its size, or :class:`LibraryProblem` when it is not installed there
    or the server did not answer. BLOCKING."""
    raw = str(model or "").strip()
    entry = entry_for(raw)
    name = entry.ollama if entry is not None else clean_model_name(raw)
    if not name:
        raise LibraryProblem(BAD_NAME_WORDS.replace("download", "use"), status=400)
    installed, why = installed_on(target, auth_headers(d, target))
    if why:
        raise LibraryProblem(NOT_ANSWERING_WORDS.format(server=target.label, why=why), status=502)
    for row in installed:
        if same_model(row["id"], name):
            return str(row["id"]), row.get("size_bytes")
    shown = entry.name if entry is not None else name
    raise LibraryProblem(NOT_INSTALLED_WORDS.format(name=shown, server=target.label), status=404)


def _acting_target(d: Any, node_id: str, action: str) -> "Target":
    target = target_for(d, node_id)
    acts = actions_of(target)
    if not acts.get(action):
        raise LibraryProblem(acts["why"] or NO_ACTION_WORDS["unknown"])
    return target


def _ollama_call(d: Any, target: "Target", method: str, path: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
    """One bounded request to an Ollama server; its JSON answer, or
    :class:`LibraryProblem` in words (what it said is data: masked,
    bounded). BLOCKING."""
    root = server_root(target.base_url)
    if not root:
        raise LibraryProblem(NOT_ANSWERING_WORDS.format(server=target.label, why="it has no address"), status=502)
    hdrs = auth_headers(d, target)
    problem = _library_address_problem(root, keyed=bool(hdrs))
    if problem:
        raise LibraryProblem(NOT_ANSWERING_WORDS.format(server=target.label, why=problem), status=502)
    try:
        from ..core import http as _http

        with _http.client(timeout=timeout, follow_redirects=False, trust_env=False) as c:
            r = _bounded_library_http(
                c, method, f"{root}{path}", headers=hdrs, json_body=body
            )
    except Exception:  # noqa: BLE001
        raise LibraryProblem(
            NOT_ANSWERING_WORDS.format(server=target.label, why="it could not be reached"), status=502
        ) from None
    try:
        data = r.json() if r.content else {}
    except Exception:  # noqa: BLE001
        data = {}
    data = data if isinstance(data, dict) else {}
    if r.status_code != 200 or data.get("error"):
        from .pulls import server_words

        err = data.get("error")
        if isinstance(err, dict):  # LM Studio: {"error": {"message": ...}}
            err = err.get("message") or err.get("type")
        said = server_words(err or f"it answered {r.status_code}", resp=r)
        # Defense-in-depth if a minimal response double lacked .request: scrub
        # any credential header values that were sent on this call.
        for hk, hv in (hdrs or {}).items():
            if hk.lower() in ("authorization", "x-api-key", "api-key") and hv:
                raw_v = str(hv).strip()
                if len(raw_v) >= 6:
                    said = said.replace(raw_v, "[redacted]")
                if " " in raw_v:
                    tok = raw_v.split(" ", 1)[1].strip()
                    if len(tok) >= 6:
                        said = said.replace(tok, "[redacted]")
        raise LibraryProblem(f"{target.label} did not do it. It said: {said}", status=502)
    return data


# --- the window, written for you ----------------------------------------- #
def pin_providers(node_id: str) -> list[str]:
    """Every provider name the router sends to the server *node_id* (the
    reverse of ``fleet.registry.FleetRegistry._node_id_for``): ``fleet-<id>``,
    and the settings slot itself for ``ollama`` / ``custom``."""
    from .registry import provider_name

    nid = str(node_id or "").strip()
    if not nid:
        return []
    out = [provider_name(nid)]
    if nid in ("ollama", "custom"):
        out.insert(0, nid)
    return out


def pin_keys(node_id: str, model: str) -> list[str]:
    """The ``model_context_windows`` keys a window for *model* on *node_id*
    goes under: ``provider::model`` for each provider that reaches it (the
    ladder in ``daemon/chat_turn._ladder_window_source`` reads these), with
    Ollama's ``:latest`` spelled both ways."""
    names = [model]
    if model.endswith(":latest"):
        names.append(model[: -len(":latest")])
    elif ":" not in model:
        names.append(f"{model}:latest")
    return [f"{p}::{n}" for p in pin_providers(node_id) for n in names]


#: Which ``model_context_windows`` entries Load wrote (``{key: tokens}``),
#: kept beside the settings file. A window Load wrote is the room the server
#: HAD; the moment the server reports another one (its own Context length
#: changed, an update changed its default), the live reading wins over it
#: (``daemon/chat_turn._ladder_window_source``), while a window the user
#: typed still wins over everything. An entry counts as Load's only while the
#: setting still holds the very number Load wrote: Undo, or the user's own
#: edit, makes it theirs again.
SET_BY_LOAD_FILE = "model_windows_set_by_load.json"
_set_by_load_guard = threading.Lock()
_set_by_load: dict[str, dict[str, int]] = {}


def _set_by_load_path(home: Any) -> Path | None:
    try:
        return Path(home) / SET_BY_LOAD_FILE if home else None
    except TypeError:
        return None


def set_by_load(home: Any) -> dict[str, int]:
    """The windows Load wrote under *home* (read once, then kept). Never
    raises: a missing or unreadable file is "none"."""
    path = _set_by_load_path(home)
    if path is None:
        return {}
    key = str(path)
    with _set_by_load_guard:
        got = _set_by_load.get(key)
        if got is None:
            got = {}
            try:
                raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                if isinstance(raw, dict):
                    got = {str(k): v for k, v in raw.items()
                           if isinstance(v, int) and not isinstance(v, bool) and v > 0}
            except Exception:  # noqa: BLE001
                got = {}
            _set_by_load[key] = got
        return dict(got)


def _record_set_by_load(home: Any, keys: list[str], tokens: int) -> None:
    """Remember that Load wrote *tokens* under *keys* (atomic write). Never
    raises: not remembered = treated as the user's own window, as before."""
    now = set_by_load(home)
    for k in keys:
        now[k] = tokens
    _write_set_by_load(home, now)


#: The settings writer's actor for the windows Load writes (:func:`pin_context`).
LOAD_ACTOR = "model_library"


def forget_load_windows(home: Any, before: Any, after: Any) -> None:
    """43-d's release (the 43-b Undo gap): a window someone other than Load
    wrote or took away (an Undo, the user's own edit) is no longer Load's.
    Forgets Load's record of every key whose value *before* and *after* that
    write differ, so typing back the very number Load wrote is still the
    user's own (it then wins over the server's reading). Called by the
    settings writer under its own lock, for every write but Load's. Never
    raises."""
    try:
        b = before if isinstance(before, dict) else {}
        a = after if isinstance(after, dict) else {}
        changed = {str(k) for k in set(b) | set(a) if b.get(k) != a.get(k)}
        recorded = set_by_load(home)
        drop = changed & set(recorded)
        if not drop:
            return
        _write_set_by_load(home, {k: v for k, v in recorded.items() if k not in drop})
    except Exception:  # noqa: BLE001 — a record not forgotten reads as before
        return


def _write_set_by_load(home: Any, now: dict[str, int]) -> None:
    """Write the record of Load's windows (atomic) and keep it. Never raises."""
    path = _set_by_load_path(home)
    if path is None:
        return
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(now, sort_keys=True), encoding="utf-8")
        tmp.replace(path)
    except Exception:  # noqa: BLE001
        return
    with _set_by_load_guard:
        _set_by_load[str(path)] = now


def written_by_load(config: Any, key: str, tokens: Any) -> bool:
    """Is *config*'s window *tokens* under *key* the one Load wrote (and not
    one the user typed or put back)? Never raises."""
    try:
        return set_by_load(getattr(config, "home", None)).get(str(key)) == tokens
    except Exception:  # noqa: BLE001
        return False


def pin_context(d: Any, node_id: str, model: str, tokens: int, *, actor: str = LOAD_ACTOR) -> bool:
    """Write *tokens* as *model*'s window on *node_id* through the settings
    writer (journaled, so Undo puts it back). Read, compared and written
    under the writer's own lock; a window that is already there is not
    written again. Returns whether it wrote. BLOCKING."""
    if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens <= 0:
        return False
    keys = pin_keys(node_id, model)
    if not keys:
        return False
    from ..daemon.routes.settings import config_writer

    writer = config_writer(d)
    with writer._lock:  # noqa: SLF001 — one check-and-write under the writer's lock
        now = dict(getattr(writer.platform.config, "model_context_windows", None) or {})
        if all(now.get(k) == tokens for k in keys):
            return False
        for k in keys:
            now[k] = tokens
        writer.apply({"model_context_windows": now}, actor=actor)
        _record_set_by_load(getattr(writer.platform.config, "home", None), keys, tokens)
    return True


# --- the three actions ----------------------------------------------------- #
def _check_again(d: Any) -> None:
    """The Model servers page's next look sees the change (its own bounded
    check, on its own thread; returns at once)."""
    sampler = getattr(d, "fleet_sampler", None)
    if sampler is None:
        return

    def _run() -> None:
        try:
            sampler.sample_once(force=True)
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=_run, name="ij-model-library-check", daemon=True).start()


def _free_now(target: "Target") -> int | None:
    """Memory free on this PC now (system memory plus every graphics card's
    free memory), or ``None`` (another computer, or not read)."""
    if not target.this_pc:
        return None
    hw = hardware_for(target, force=True)
    if not hw.free_ram:
        return None
    gpu = sum(g.free for g in (hw.gpus or ()) if isinstance(g.free, int) and g.free > 0)
    return int(hw.free_ram) + gpu


def _model_limit(model: str, given: int | None) -> int | None:
    entry = entry_for(model)
    limit = entry.context if entry is not None and entry.context else None
    if limit and given:
        return max(limit, given)
    return limit or given


def load(d: Any, node_id: str, model: str) -> dict[str, Any]:
    """Load *model* on *node_id* (Ollama: a request with no prompt, kept
    loaded until Unload), read back the room Ollama gave it, and write that
    window for you (:func:`pin_context`). Returns what happened in words.
    Raises :class:`LibraryProblem`. BLOCKING."""
    target = _acting_target(d, node_id, LOAD)
    with server_action(target):
        name, weights = _installed_name(d, target, model)
        before, _ = loaded_on(target, auth_headers(d, target))
        already = next((x for x in before if same_model(x["id"], name)), None)
        free = _free_now(target) if already is None else None
        echoed: int | None = None
        _still_may()  # 43-c (review): asked by a paired computer that still may
        if target.kind == "lmstudio":
            # 43-c: LM Studio keeps the size a load names, but reports no
            # memory per token, so no size can be chosen from free memory
            # (:func:`choose_context` needs it): none is sent, LM Studio
            # loads with its own, and the room it gave is read back.
            if already is None:
                said = _ollama_call(d, target, "POST", "/api/v1/models/load",
                                    {"model": name, "echo_load_config": True}, LOAD_TIMEOUT_S)
                cfg = said.get("load_config") if isinstance(said.get("load_config"), dict) else {}
                n = cfg.get("context_length")
                echoed = n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else None
        elif target.kind == "llamacpp":
            if already is None:
                _ollama_call(d, target, "POST", "/models/load", {"model": name}, LOAD_TIMEOUT_S)
        else:
            # Sent for a model already loaded too: it keeps it loaded until
            # Unload (Ollama reuses the loaded one; nothing loads twice).
            _ollama_call(d, target, "POST", "/api/generate", {"model": name, "keep_alive": KEEP_LOADED}, LOAD_TIMEOUT_S)
        after, why = loaded_on(target, auth_headers(d, target))
        live = next((x for x in after if same_model(x["id"], name)), None)
        reads = 1
        # llama.cpp's router says "loading" until the model is in memory:
        # read again (bounded) before saying it is not listed.
        while target.kind == "llamacpp" and live is None and reads < UNLOAD_READS:
            _pause(UNLOAD_READ_GAP_S)
            after, why = loaded_on(target, auth_headers(d, target))
            live = next((x for x in after if same_model(x["id"], name)), None)
            reads += 1
        if live is not None and not live.get("context") and echoed:
            live = {**live, "context": echoed}
    _check_again(d)
    shown = entry_for(name).name if entry_for(name) is not None else name
    if live is None:
        words = (
            f"{target.label} said it loaded {shown}, but does not list it as loaded"
            + (f" ({why})." if why else ".")
            + " Press Load again, or look at the Servers tab."
        )
        return {"model": name, "name": shown, "server": target.label, "loaded": False, "context": None,
                "pinned": False, "words": words, "advice": ""}
    ctx = live.get("context")
    pinned = pin_context(d, target.id, name, ctx) if ctx else False
    room = pages_words(ctx)
    lead = f"{shown} was already loaded on {target.label}." if already is not None else f"Loaded {shown} on {target.label}."
    # 43-c (review): the room is written for THIS computer's chats; asked by a
    # paired computer, the answer says whose chats plan for it.
    asker = ASKING.get()
    chats = f"chats on {asker.here}" if asker is not None and asker.here else ""
    if ctx:
        plans = f"{chats} now plan for that" if chats else "chat now plans for that"
        tail = f" {room} ({step_words(ctx)}), the room {target.label} gave it; {plans}."
    else:
        plans = f"{chats} plan as before" if chats else "chat plans as before"
        tail = f" {target.label} did not say how much it holds, so {plans}."
    used = live.get("size_bytes")
    advice = ""
    if free is not None and used and ctx and used > free:
        per_token = (used - weights) / ctx if weights and used > weights else None
        fit = choose_context(free, weights, per_token, _model_limit(name, ctx))
        if fit and fit < ctx:
            fit_words = f"{pages_words(fit)} ({step_words(fit)}) would fit."
        else:
            fit_words = "Not even 8k would fit in the memory free then."
        advice = TOO_BIG_ADVICE.format(used=fmt_room(used), free=fmt_room(free), fit=fit_words).replace(
            "this PC had", f"{_here()[1]} had"
        )
    return {
        "model": name,
        "name": shown,
        "server": target.label,
        "node_id": target.id,
        "loaded": True,
        "already": already is not None,
        "context": ctx,
        "room_words": room,
        "memory_bytes": used,
        "pinned": pinned,
        "words": lead + tail + (f" {advice}" if advice else ""),
        "advice": advice,
    }


def unload(d: Any, node_id: str, model: str) -> dict[str, Any]:
    """Unload *model* (Ollama: ``keep_alive`` 0), then read what it still has
    loaded: it says "unloaded" only when the server no longer lists it.
    BLOCKING."""
    target = _acting_target(d, node_id, UNLOAD)
    with server_action(target):
        name, _ = _installed_name(d, target, model)
        before, _ = loaded_on(target, auth_headers(d, target))
        was = next((x for x in before if same_model(x["id"], name)), None)
        if was is not None:
            _still_may()  # 43-c (review): asked by a paired computer that still may
            if target.kind == "lmstudio":
                # 43-c: by each loaded copy's own id (its key when none is listed).
                for instance in (was.get("instances") or [name])[:8]:
                    _ollama_call(d, target, "POST", "/api/v1/models/unload", {"instance_id": instance},
                                 UNLOAD_TIMEOUT_S)
            elif target.kind == "llamacpp":
                _ollama_call(d, target, "POST", "/models/unload", {"model": name}, UNLOAD_TIMEOUT_S)
            else:
                _ollama_call(d, target, "POST", "/api/generate", {"model": name, "keep_alive": 0}, UNLOAD_TIMEOUT_S)
        after, why = loaded_on(target, auth_headers(d, target))
        still = next((x for x in after if same_model(x["id"], name)), None)
        # Taken but not done yet: Ollama stops the model after it answers.
        # Read again (bounded) before saying it is still there.
        reads = 1
        while was is not None and (still is not None or why) and reads < UNLOAD_READS:
            _pause(UNLOAD_READ_GAP_S)
            after, why = loaded_on(target, auth_headers(d, target))
            still = next((x for x in after if same_model(x["id"], name)), None)
            reads += 1
    _check_again(d)
    shown = entry_for(name).name if entry_for(name) is not None else name
    if was is None:
        words = f"{shown} was not loaded on {target.label}; nothing to unload."
    elif still is None and not why:
        freed = fmt_room(was.get("size_bytes")) if was.get("size_bytes") else ""
        # 43-d's release (the 43-b Undo gap): an unload journals nothing, so
        # no Undo loads it back; the way back is said with it.
        words = (
            f"Unloaded {shown} from {target.label}"
            + (f"; {freed} of memory is free again." if freed else ".")
            + " " + UNLOAD_BACK_WORDS
        )
    else:
        words = (
            f"{target.label} took the request to unload {shown}, but still lists it as loaded"
            + (f" ({why})" if why else "")
            + ". Look again in a moment."
        )
    return {"model": name, "name": shown, "server": target.label, "node_id": target.id,
            "unloaded": was is not None and still is None and not why, "was_loaded": was is not None, "words": words}


def _uses_of(d: Any, target: "Target", name: str) -> list[str]:
    """What Iron Jarvis itself uses *name* on *target* for (said on the Remove
    card before it is pressed). Never raises; best effort."""
    out: list[str] = []
    cfg = getattr(getattr(d, "platform", None), "config", None)
    providers = set(pin_providers(target.id))
    try:
        if same_model(str(getattr(cfg, "default_model", "") or ""), name) and str(
            getattr(cfg, "default_provider", "") or ""
        ) in providers:
            out.append("it is the default model for chat")
        if "ollama" in providers and same_model(str(getattr(cfg, "ollama_model", "") or ""), name):
            out.append("it is the model Ollama answers with")
    except Exception:  # noqa: BLE001
        pass
    try:
        from ..memory import meaning

        choice = meaning.parse_choice(meaning.setting_value(getattr(d, "platform", None)))
        if choice and same_model(str(choice[1]), name) and target.this_pc:
            out.append("search by meaning uses it")
    except Exception:  # noqa: BLE001
        pass
    return out


def remove_preview(d: Any, node_id: str, model: str) -> dict[str, Any]:
    """The Remove card, BEFORE anything is removed: the model, its size, that
    it cannot be undone, and what Iron Jarvis uses it for. BLOCKING."""
    target = _acting_target(d, node_id, REMOVE)
    name, size = _installed_name(d, target, model)
    shown = entry_for(name).name if entry_for(name) is not None else name
    size_words = fmt_bytes(size)
    words = f"Removes {shown} ({name}) from {target.label}. " + REMOVE_WORDS.format(
        size=f" ({size_words})" if size_words else ""
    )
    uses = _uses_of(d, target, name)
    if uses:
        words += " Iron Jarvis uses it now: " + "; ".join(uses) + "."
    return {"model": name, "name": shown, "server": target.label, "node_id": target.id,
            "size_bytes": size, "size_words": size_words, "uses": uses, "words": words}


def _downloading_here(d: Any, target: "Target", name: str) -> bool:
    """Is *name* downloading into *target*'s server now (any saved name for
    that server)? Never raises (not read = not claimed busy)."""
    try:
        from . import pulls as P

        rows = P.manager_for(d).list()
        keys = {t.id: server_key(t.base_url) for t in targets(d)}
        mine = server_key(target.base_url)
    except Exception:  # noqa: BLE001
        return False
    for r in rows:
        if r.get("state") == "downloading" and same_model(str(r.get("model") or ""), name):
            if r.get("node_id") == target.id or keys.get(str(r.get("node_id"))) == mine:
                return True
    return False


def remove(d: Any, node_id: str, model: str, *, confirmed: bool = False) -> dict[str, Any]:
    """Remove ONE model from *node_id* (Ollama: unload it if loaded, then
    ``DELETE /api/delete``). Refused without its card (*confirmed*), while
    that model downloads into the server, and for a kind that cannot.
    Cannot be undone, and says so. BLOCKING."""
    target = _acting_target(d, node_id, REMOVE)
    if confirmed is not True:
        raise LibraryProblem(REMOVE_ASKS, status=409)
    with server_action(target):
        name, size = _installed_name(d, target, model)
        shown = entry_for(name).name if entry_for(name) is not None else name
        if _downloading_here(d, target, name):
            raise LibraryProblem(DOWNLOADING_WORDS.format(name=shown, server=target.label))
        before, _ = loaded_on(target, auth_headers(d, target))
        _still_may()  # 43-c (review): asked by a paired computer that still may
        if any(same_model(x["id"], name) for x in before):
            _ollama_call(d, target, "POST", "/api/generate", {"model": name, "keep_alive": 0}, UNLOAD_TIMEOUT_S)
        _ollama_call(d, target, "DELETE", "/api/delete", {"model": name, "name": name}, REMOVE_TIMEOUT_S)
        left, why = installed_on(target, auth_headers(d, target))
        gone = not why and not any(same_model(r["id"], name) for r in left)
    try:
        from .pulls import _after_download

        _after_download(d)(target.id, name)  # the model menu, the drive, the next check
    except Exception:  # noqa: BLE001
        pass
    size_words = fmt_bytes(size)
    if gone:
        words = f"Removed {shown} from {target.label}" + (f"; {size_words} of the drive is free again." if size_words else ".")
    else:
        words = f"{target.label} took the request to remove {shown}, but " + (
            f"its list could not be read ({why})." if why else "still lists it."
        )
    return {"model": name, "name": shown, "server": target.label, "node_id": target.id,
            "removed": gone, "size_words": size_words, "words": words}


async def announce(d: Any, action: str, result: dict[str, Any], *, by: str, asked_by: str = "") -> None:
    """One event for an action the server confirmed (a model it lists as
    loaded, one it no longer lists as loaded, one removed); nothing for one it
    did not confirm or an unload of a model that was not loaded. A Load of a
    model that was already loaded IS recorded: it changes how long the server
    keeps it (``keep_alive`` -1, until Unload). Never raises."""
    from ..core.events import EventType

    changed = {
        LOAD: result.get("loaded") is True,
        # Only an unload the server's own list confirms (never one it took
        # but still lists: Activity says what really happened).
        UNLOAD: result.get("unloaded") is True,
        REMOVE: result.get("removed") is True,
    }.get(action, False)
    bus = getattr(getattr(d, "platform", None), "event_bus", None)
    if not changed or bus is None:
        return
    etype = {LOAD: EventType.MODEL_LOADED, UNLOAD: EventType.MODEL_UNLOADED, REMOVE: EventType.MODEL_REMOVED}[action]
    payload = {k: result.get(k) for k in ("node_id", "server", "model", "name")}
    if action == LOAD:
        payload["context"] = result.get("context")
    payload["by"] = by
    if asked_by:
        # 43-c: a paired computer asked for it (``by`` is "computer").
        payload["asked_by"] = asked_by[:80]
    try:
        await bus.publish(etype, payload)
    except Exception:  # noqa: BLE001 — the action itself is done
        pass
