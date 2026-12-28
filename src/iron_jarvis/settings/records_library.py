"""The model library from chat (next leaps 43-a): ``model_library`` and
``model_download``; 43-b adds ``model_load`` and ``model_unload`` (allow) and
``model_remove`` (asks on a card every time, kept from a low-trust run).

* ``model_library`` (allow, reads): what fits this PC and what a server has
  installed, from the same view the Model servers › Models tab shows. Never a
  Hugging Face search (D-43.1: that runs only from the page's search box).
* ``model_download`` (ask, EVERY time): THE download call (ideas 16 and 37
  name it too). Its card shows the model's name, where it comes from, its
  exact size (read from the registry before the card) and the free space
  after; a once-only card, whatever the approval setting, and only where a
  person can answer it (``attended_only``). A download that would leave less
  than a tenth of the drive free is refused in words before any request
  reaches the model server (D-43.2). Kept from a low-trust run
  (``core/trust.LOW_TRUST_DENY``). It returns at once with the download's
  card; progress and Cancel ride that card and the Models tab.
* ``model_try`` (allow, 43-d): this chat's last five questions asked of an
  installed model of the user's own, in the background
  (``fleet/try_model``); its card shows each answer beside the one the chat
  got. Changes nothing.

Armed by the message's own words (:func:`library_tools_for`, read by
``daemon.chat_turn.settings_ask_tools`` for both lanes; the POST lane keeps
only the reader) and found by the capability lookup.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from ..fleet import library as L
from ..peers import library_door as LD
from ..tools.base import Reversibility, RiskClass, SpendCheck, Tool, ToolContext, ToolResult

from .record_helpers import NEEDS_THE_APP, deps_of as _d

READER = "model_library"
WRITER = "model_download"
#: The Models tab on Model servers.
HREF = "/fleet?view=models"
PLACE = "Model servers › Models"

#: How many shipped models the reader tells the model about.
MAX_ROWS = 20
SCAN_CHARS = 2000


#: 43-c (second review): no server named, and none on this PC or its network.
NONE_HERE_WORDS = (
    "There is no model server on this PC, and one on another computer is used only when it is named. "
    "Say which one: {names}."
)


def _none_here(all_targets: list[L.Target]) -> L.LibraryProblem:
    """No server was named and this computer has none of its own (nor one on
    its network): never one on a paired computer by itself (43-c second
    review); the words name the ones to choose from."""
    if not all_targets:
        return L.LibraryProblem(
            "There is no model server to download into yet. Install Ollama on this PC "
            "(ollama.com/download), then ask again.",
            status=404,
        )
    names = ", ".join(f"“{t.label}”" for t in all_targets)
    return L.LibraryProblem(NONE_HERE_WORDS.format(names=names), status=404)


def _pick_server(d: Any, ref: Any) -> L.Target:
    """The server *ref* names (its id, its name on Model servers, "ollama",
    43-c: a paired computer's name), else this computer's (or its network's)
    first that can download. A paired computer's server only when *ref* names
    it: never picked by itself (43-c second review: the tools' default is
    Ollama on this PC). Raises ``LibraryProblem`` in words."""
    want = " ".join(str(ref or "").split()).lower()
    if not want:
        own = L.targets(d)
        if not own:
            raise _none_here(L.targets(d, paired=True))
        return next((t for t in own if t.downloads), own[0])
    all_targets = L.targets(d, paired=True)
    if not all_targets:
        raise _none_here(all_targets)
    for t in all_targets:
        if want in (t.id.lower(), t.label.lower()):
            return t
    # 43-c: a paired computer by its name ("desk"): its first server
    # that can do the most (one that downloads first).
    on_it = [t for t in all_targets if t.computer and t.computer.lower() == want]
    if on_it:
        return next((t for t in on_it if t.downloads), next((t for t in on_it if t.manage), on_it[0]))
    if want in ("ollama", "this pc", "here", "local"):
        for t in all_targets:
            if t.kind == "ollama" and t.this_pc:
                return t
    names = ", ".join(f"“{t.label}”" for t in all_targets)
    raise L.LibraryProblem(f"“{ref}” is not one of your model servers. They are: {names}.", status=404)


def _rows_text(view: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for row in (view.get("models") or [])[:MAX_ROWS]:
        bits = [f"{row['name']} ({row['model']})", row.get("good_at") or ""]
        bits.append(f"download {row.get('size_words')}")
        bits.append(f"memory {row.get('memory_words')}")
        bits.append(str(row.get("fit_words") or ""))
        if row.get("installed"):
            bits.append("installed")
        lines.append("- " + "; ".join(b for b in bits if b))
    return lines


async def _running_lines(d: Any) -> list[str]:
    """The downloads running now, with how far each has got (the same rows
    the card and Models tab show: 43-c, those on a paired computer this one
    asked or may manage too, ``library_door.downloads``). ``[]`` when none,
    or when they could not be read."""
    from ..fleet import pulls as P

    try:
        rows = await LD.downloads(d)
    except Exception:  # noqa: BLE001 — the rest of the answer still stands
        return []
    said: list[str] = []
    for r in rows:
        if r.get("state") != P.DOWNLOADING:
            continue
        how_far = f"{r['percent']}%" if isinstance(r.get("percent"), int) else str(r.get("done_words") or "")
        where = f" into {r['server']}" if r.get("server") else ""
        said.append(f"{r.get('name') or r.get('model')} ({r.get('model')}){where}, {how_far} so far")
    if not said:
        return []
    return [
        "Downloading now (not finished; Cancel is on its card and on "
        f"{PLACE}): " + "; ".join(said[:5]) + "."
    ]


# --------------------------------------------------------------------------- #
# 33-c (D-33.2): the large speech model for recordings, the library's own kind
# --------------------------------------------------------------------------- #
def _home(platform: Any) -> Any:
    return getattr(getattr(platform, "config", None), "home", None)


def speech_line(platform: Any) -> str:
    """The library's line for the large speech model (BLOCKING: reads the
    disk and this PC's memory)."""
    from ..fleet import speech_model as SM

    home = _home(platform)
    if not home:
        return ""
    v = SM.view(home)
    if v["state"] == SM.READY:
        return (f"Also on {PLACE}: {SM.LABEL} is on this PC and hears recordings turned into text here "
                "(Remove is on that tab).")
    if v["state"] in (SM.DOWNLOADING, SM.UNPACKING):
        return f"Also on {PLACE}: {SM.LABEL} is downloading now ({v['percent']}%), not finished."
    return (f"Also on {PLACE}: {SM.LABEL}, which hears recordings better than the small one that comes with the "
            f"app: {v['cost']}. To download it, call model_download with model \"large speech model\".")


async def _speech_download_card(platform: Any) -> SpendCheck:
    from ..fleet import speech_model as SM

    home = _home(platform)
    if home and await asyncio.to_thread(SM.installed, home):
        return SpendCheck(ask=False, cost_note="already on this PC")
    ram = await asyncio.to_thread(SM.total_ram)
    return SpendCheck(
        ask=True,
        words=f"Downloads {SM.LABEL} for recordings: {SM.cost_words(ram)}.",
        cost_note=f"{SM.gb(SM.SOURCE['size'])} download",
        once_only=True,
        dont_ask_skips=False,
        attended_only=True,
        irreversible=True,
    )


async def _speech_download(platform: Any) -> ToolResult:
    from ..fleet import speech_model as SM

    home = _home(platform)
    if not home:
        return ToolResult(ok=False, error=NEEDS_THE_APP)
    try:
        v = await asyncio.to_thread(SM.download_for(home).start)
    except SM.DownloadRefused as exc:
        return ToolResult(ok=False, error=str(exc), data={"door": HREF})
    if v["state"] == SM.READY:
        return ToolResult(ok=True, output=f"{SM.LABEL[:1].upper() + SM.LABEL[1:]} is already on this PC; "
                                          "recordings turned into text here are heard with it.",
                          data={"speech_model": v, "door": HREF})
    return ToolResult(
        ok=True,
        output=(f"Started downloading {SM.LABEL} ({v['size']}) from its publisher. It is downloading now, not "
                f"finished: its progress and Cancel are on {PLACE}. Once it is there and checked, recordings "
                "turned into text on this PC are heard with it."),
        data={"speech_model": v, "door": HREF},
    )


class ModelLibraryTool(Tool):
    name = READER
    description = (
        "The model library on Model servers › Models: the models Iron Jarvis lists for running on the "
        "user's own computer, each with what it is good at, its download size, the memory it needs and "
        "whether it fits this PC (Fits this PC / Tight / Too big / Fit not known), and which ones a model "
        "server already has installed. `model_server` picks a model server by its NAME on Model servers "
        "(default: Ollama on this PC). It also says which downloads are running now and how far each has got. "
        "Reads only; to download one, call model_download with its name."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "model_server": {"type": "string", "description": "A model server's name; empty = Ollama on this PC."},
        },
    }
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        d = _d(self.platform)
        if d is None:
            return ToolResult(ok=False, error=NEEDS_THE_APP)
        try:
            target = await asyncio.to_thread(_pick_server, d, (args or {}).get("model_server"))
            # 43-c: a paired computer's server reads as that computer says.
            view = await LD.view(d, target.id, "")
        except L.LibraryProblem as exc:
            speech = await asyncio.to_thread(speech_line, self.platform)
            return ToolResult(ok=False, error=f"{exc.words} {speech}".strip(), data={"door": HREF})
        except Exception:  # noqa: BLE001 — said in words, never a traceback
            return ToolResult(ok=False, error="The model library could not be read just now.", data={"door": HREF})
        running = await _running_lines(d)
        server = view.get("server") or {}
        lines = [f"Model library for {server.get('label') or target.label} ({PLACE}):", str(view.get("summary") or "")]
        lines += running
        if server.get("download_why"):
            lines.append(str(server["download_why"]))
        lines += _rows_text(view)
        installed = [str(r.get("id")) for r in view.get("installed") or []]
        if installed:
            lines.append("Installed there now: " + ", ".join(installed[:40]) + ".")
        elif view.get("installed_why"):
            lines.append(f"What it has installed could not be read ({view['installed_why']}).")
        lines.append(f"The list was checked on {view.get('checked') or 'its release date'}; the size read just before a download is the one that counts.")
        lines.append(await asyncio.to_thread(speech_line, self.platform))
        data = {
            "door": HREF,
            "server": server,
            "models": [
                {k: r.get(k) for k in ("name", "model", "fit", "size_bytes", "memory_bytes", "installed", "tools", "vision")}
                for r in (view.get("models") or [])[:MAX_ROWS]
            ],
            "installed": installed,
        }
        return ToolResult(ok=True, output="\n".join(line for line in lines if line), data=data)


class ModelDownloadTool(Tool):
    name = WRITER
    description = (
        "Download a model into a model server the user runs (Ollama on this PC by default): `model` is a "
        "name from model_library's list (\"Qwen3 8B\" or its Ollama name \"qwen3:8b\") or an Ollama name; "
        "`model_server` is a model server's NAME (default: Ollama on this PC), never an address. "
        "The user approves on a card that shows the name, where it comes from, its size and the free space "
        "after, every time. A download that would leave less than a tenth of the drive free is refused. It "
        "starts at once and the card under the reply shows its progress with Cancel; it is never finished "
        "when this returns, so do not say it is. `model` \"large speech model\" downloads the large speech "
        "model for recordings instead (no model server; its progress is on Model servers › Models)."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "model": {"type": "string", "description": "A name from model_library, or an Ollama name like qwen3:8b."},
            "model_server": {"type": "string", "description": "A model server's name; empty = Ollama on this PC."},
        },
        "required": ["model"],
    }
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.EXTERNAL_COMMIT
    spend_check_reaches_outside = True

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def _preview(self, args: dict[str, Any]) -> dict[str, Any]:
        d = _d(self.platform)
        if d is None:
            raise L.LibraryProblem(NEEDS_THE_APP)
        target = await asyncio.to_thread(_pick_server, d, (args or {}).get("model_server"))
        # 43-c: on a paired computer, that computer reads the size and its room.
        return await LD.preview(d, target.id, str((args or {}).get("model") or ""))

    def _local_only_spend_check(self, args: dict[str, Any]) -> SpendCheck:
        """Offline card returned when Local only or rehearsal is active (C9-B5):
        never queries external registries before user approval."""
        raw = str((args or {}).get("model") or "")
        from ..fleet import speech_model as SM

        if SM.is_name(raw):
            return SpendCheck(
                ask=True,
                words="Downloads the large speech model. Size is checked only after you approve.",
                cost_note="",
                once_only=True,
                dont_ask_skips=False,
                attended_only=True,
                irreversible=True,
            )
        entry = L.entry_for(raw)
        name = entry.ollama if entry is not None else L.clean_model_name(raw)
        if not name or L.is_cloud_name(name):
            return SpendCheck(ask=False, cost_note="refused before it starts")
        return SpendCheck(
            ask=True,
            words=f"Downloads {name}. Size and free space are checked only after you approve.",
            cost_note="",
            once_only=True,
            dont_ask_skips=False,
            attended_only=True,
            irreversible=True,
        )

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> SpendCheck | None:
        """The card's words: name, source, the exact size and the free space
        after. A once-only card every time, never skipped by "Don't ask", and
        only where a person is there to answer. Only a call whose NAME is
        refused (not a model name, or one of Ollama's cloud models: pure
        checks that ``execute`` repeats and that cannot change in between)
        gets no card; anything else that could not be read still asks, so a
        download never starts without a card."""
        from ..providers import egress as _egress
        from ..tools import rehearsal as _rehearsal

        if _egress.local_only_now() or _rehearsal.current() or getattr(ctx, "rehearsal_id", ""):
            return self._local_only_spend_check(args)
        raw = str((args or {}).get("model") or "")
        from ..fleet import speech_model as SM

        if SM.is_name(raw):
            # 33-c (D-33.2): the large speech model's own card, its cost in words.
            return await _speech_download_card(self.platform)
        entry = L.entry_for(raw)
        name = entry.ollama if entry is not None else L.clean_model_name(raw)
        if not name or L.is_cloud_name(name):
            return SpendCheck(ask=False, cost_note="refused before it starts")
        try:
            pv = await self._preview(args)
        except L.LibraryProblem as exc:
            pv = {"card_words": f"Downloads {name}. {exc.words}", "size_words": ""}
        except Exception:  # noqa: BLE001 — still a card
            pv = {
                "card_words": f"Downloads {name}; its size and the free space are checked again before it starts.",
                "size_words": "",
            }
        words = str(pv.get("card_words") or "")
        if pv.get("refusal"):
            words = f"{words} {pv['refusal']}"
        return SpendCheck(
            ask=True,
            words=words,
            cost_note=str(pv.get("size_words") or ""),
            once_only=True,
            dont_ask_skips=False,
            attended_only=True,
            irreversible=True,
        )

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..fleet import pulls as P
        from ..fleet import speech_model as SM

        if SM.is_name((args or {}).get("model")):
            return await _speech_download(self.platform)
        d = _d(self.platform)
        if d is None:
            return ToolResult(ok=False, error=NEEDS_THE_APP)
        loop = asyncio.get_running_loop()
        try:
            target = await asyncio.to_thread(_pick_server, d, (args or {}).get("model_server"))
            out = await LD.download(d, target.id, str((args or {}).get("model") or ""), loop=loop, started_by="chat")
        except (L.LibraryProblem, P.PullRefused) as exc:
            return ToolResult(ok=False, error=exc.words, data={"door": HREF})
        row, pv = out["download"], out["preview"]
        # "In the model menu" only where it will be (a server the model menu
        # lists, or Ollama on this PC once its address is saved); else only
        # where the model will be, and the step that puts it in the menu.
        landing = "in the model menu" if target.in_menu else f"on {target.label}"
        step = "" if target.in_menu else str(getattr(target, "menu_step", "") or "")
        lines = [
            f"Started downloading {pv.get('name')} ({pv.get('model')}) from {pv.get('source')} into "
            f"{target.label}: {pv.get('size_words')}, {pv.get('free_after_words')}.",
            "It is downloading now, not finished: the card below shows its progress and has Cancel, and so "
            f"does {PLACE}. Once it is done it is {landing}." + (f" {step}" if step else ""),
        ]
        card = {
            "id": row["id"],
            "node_id": row["node_id"],
            # 43-c: another computer's row is its data; a key it left out is
            # filled from what the card showed, never a crash.
            "model": row.get("model") or pv.get("model"),
            "name": row.get("name") or pv.get("name") or row.get("model"),
            "server": target.label,
            "source": pv.get("source"),
            "size_words": pv.get("size_words"),
            "free_after_words": pv.get("free_after_words"),
            "bytes_total": row.get("bytes_total"),
        }
        if target.computer:
            # 43-c (fourth review): the pairing it runs through, so the card
            # can say what this computer knows of that computer whatever has
            # happened since (it said no, the pairing went, a restart).
            card["pairing"] = target.peer_id
        return ToolResult(ok=True, output=" ".join(lines), data={"model_download": card, "door": HREF})


# --------------------------------------------------------------------------- #
# 43-b: Load, Unload, Remove
# --------------------------------------------------------------------------- #
LOADER = "model_load"
UNLOADER = "model_unload"
REMOVER = "model_remove"

_ACT_PROPS = {
    "model": {"type": "string", "description": "An installed model's name (model_library lists them), like qwen3:8b."},
    "model_server": {"type": "string", "description": "A model server's name; empty = Ollama on this PC."},
}


def _acting_server(d: Any, ref: Any) -> L.Target:
    """The server *ref* names, else this computer's (or its network's) first
    that can act (Ollama on this PC first): a paired computer's server only
    when named (43-c second review, :func:`_pick_server`). Raises
    ``LibraryProblem`` in words."""
    if " ".join(str(ref or "").split()):
        return _pick_server(d, ref)
    for t in L.targets(d):
        if L.actions_of(t)[L.LOAD]:
            return t
    return _pick_server(d, ref)


class _ActTool(Tool):
    action = ""
    input_schema = {"type": "object", "properties": _ACT_PROPS, "required": ["model"]}
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.PAGE_ACTION

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def _run(self, d: Any, args: dict[str, Any]) -> dict[str, Any]:
        target = await asyncio.to_thread(_acting_server, d, (args or {}).get("model_server"))
        # 43-c: on a paired computer's server, that computer does it.
        return await LD.act(d, self.action, target.id, str((args or {}).get("model") or ""))

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        d = _d(self.platform)
        if d is None:
            return ToolResult(ok=False, error=NEEDS_THE_APP)
        try:
            out = await self._run(d, args or {})
        except L.LibraryProblem as exc:
            return ToolResult(ok=False, error=exc.words, data={"door": HREF})
        except Exception:  # noqa: BLE001 — said in words, never a traceback
            return ToolResult(ok=False, error="The model server could not be asked just now.", data={"door": HREF})
        await L.announce(d, self.action, out, by="chat")
        words = str(out.get("words") or "")
        data = {"door": HREF, "model": out.get("model")}
        # ok only for what the server's own list confirms: the step line and
        # the run's record say "loaded a model" / "unloaded a model" from this
        # flag, so a load it does not list, an unload it still lists, and an
        # unload of a model that was not loaded are not a success (43-b).
        done = out.get("loaded") is True if self.action == L.LOAD else out.get("unloaded") is True
        if not done:
            return ToolResult(ok=False, error=words, data=data)
        return ToolResult(ok=True, output=words, data=data)


class ModelLoadTool(_ActTool):
    name = LOADER
    action = L.LOAD
    description = (
        "Load an installed model on a model server the user runs (Ollama on this PC by default) so its first "
        "answer does not wait, kept loaded until model_unload. Iron Jarvis reads back how much the server gave "
        "it room for and plans chats for exactly that (written to the user's settings, with Undo). It says when "
        "the loaded model uses more memory than was free. `model` is an installed model's name; "
        "`model_server` a model server's NAME, never an address."
    )


class ModelUnloadTool(_ActTool):
    name = UNLOADER
    action = L.UNLOAD
    description = (
        "Unload a loaded model from a model server the user runs (Ollama on this PC by default), so its memory "
        "is free again. It says unloaded only once the server no longer lists it. `model` is the model's name; "
        "`model_server` a model server's NAME."
    )


class ModelRemoveTool(Tool):
    name = REMOVER
    description = (
        "Remove ONE installed model from a model server the user runs (Ollama on this PC by default): its files "
        "are deleted from that server's drive. It cannot be undone (the model can be downloaded again). The user "
        "approves on a card that names the model, its size and what Iron Jarvis uses it for, every time. Never "
        "more than one model per call. `model` is the model's name; `model_server` a model server's NAME."
    )
    input_schema = {"type": "object", "properties": _ACT_PROPS, "required": ["model"]}
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.EXTERNAL_COMMIT

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def _card(self, args: dict[str, Any]) -> dict[str, Any]:
        d = _d(self.platform)
        if d is None:
            raise L.LibraryProblem(NEEDS_THE_APP)
        target = await asyncio.to_thread(_acting_server, d, (args or {}).get("model_server"))
        return await LD.remove_card(d, target.id, str((args or {}).get("model") or ""))

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> SpendCheck | None:
        """A card every time, whatever the approval setting ("Don't ask"
        included), and only where a person can answer it: the model, its size,
        "This cannot be undone" and what Iron Jarvis uses it for. When the card
        cannot be read it still asks (``execute`` then refuses in words)."""
        raw = " ".join(str((args or {}).get("model") or "").split())[:120]
        try:
            card = await self._card(args)
            words = str(card.get("words") or "")
            note = str(card.get("size_words") or "")
        except L.LibraryProblem as exc:
            words, note = f"Removes {raw or 'a model'}. {exc.words}", ""
        except Exception:  # noqa: BLE001 — still a card
            words, note = f"Removes {raw or 'a model'}. This cannot be undone.", ""
        return SpendCheck(
            ask=True,
            words=words,
            cost_note=note,
            once_only=True,
            dont_ask_skips=False,
            attended_only=True,
            irreversible=True,
        )

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        d = _d(self.platform)
        if d is None:
            return ToolResult(ok=False, error=NEEDS_THE_APP)

        async def _run() -> dict[str, Any]:
            target = await asyncio.to_thread(_acting_server, d, (args or {}).get("model_server"))
            # The card above is this call's confirmation: the registry runs
            # execute only after the user approved it.
            return await LD.act(d, L.REMOVE, target.id, str((args or {}).get("model") or ""), confirmed=True)

        try:
            out = await _run()
        except L.LibraryProblem as exc:
            return ToolResult(ok=False, error=exc.words, data={"door": HREF})
        except Exception:  # noqa: BLE001
            return ToolResult(ok=False, error="The model server could not be asked just now.", data={"door": HREF})
        await L.announce(d, L.REMOVE, out, by="chat")
        if not out.get("removed"):
            return ToolResult(ok=False, error=str(out.get("words") or ""), data={"door": HREF})
        return ToolResult(ok=True, output=str(out.get("words") or ""), data={"door": HREF, "model": out.get("model")})


# --------------------------------------------------------------------------- #
# 43-d: try a model on your last questions
# --------------------------------------------------------------------------- #
TRIER = "model_try"
#: The words when the tool is not called from a chat.
TRY_NEEDS_A_CHAT = "A model can only be tried on a chat's questions, from that chat."


class ModelTryTool(Tool):
    name = TRIER
    description = (
        "Try an installed model of the user's own on THIS chat's last five questions (\"try qwen on my last "
        "five questions\"): each is asked of that model with the conversation up to it, without tools, and a card "
        "under the reply shows each question with the answer this chat got then beside the new answer, each with "
        "its time and tokens. Nothing is changed: not this chat, not its model, not the settings; the card has "
        "\"Use this model\" for the user. It runs in the background and is never finished when this returns, so "
        "never say what the new answers are or which is better. Only a model on a model server the user runs, on "
        "this PC or their network, can be tried (never a cloud model). `model` is an installed model's name; "
        "`model_server` a model server's NAME (default: Ollama on this PC)."
    )
    input_schema = {"type": "object", "properties": _ACT_PROPS, "required": ["model"]}
    # Nothing to undo (it changes nothing); a rehearsal holds it, as it asks
    # a model for real.
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.PAGE_ACTION

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..fleet import try_model as T

        d = _d(self.platform)
        if d is None:
            return ToolResult(ok=False, error=NEEDS_THE_APP)
        thread_id = str(getattr(ctx, "thread_id", "") or "").strip()
        if not thread_id:
            return ToolResult(ok=False, error=TRY_NEEDS_A_CHAT, data={"door": HREF})

        def _pick() -> tuple[str, str]:
            target = _acting_server(d, (args or {}).get("model_server"))
            if not target.in_menu:
                raise T.TryRefused(
                    T.NOT_IN_MENU_WORDS.format(server=target.label, step=target.menu_step or "").strip()
                )
            return T.provider_for_node(target.id), T.installed_pick(d, target, str((args or {}).get("model") or ""))

        try:
            provider, model = await asyncio.to_thread(_pick)
            run = await T.manager_for(d).start(d, thread_id, provider, model, by="chat")
        except L.LibraryProblem as exc:
            return ToolResult(ok=False, error=exc.words, data={"door": HREF})
        except T.TryRefused as exc:
            return ToolResult(ok=False, error=exc.words, data={"door": HREF})
        except Exception:  # noqa: BLE001 — said in words, never a traceback
            return ToolResult(ok=False, error="The try could not start just now.", data={"door": HREF})
        view = run.view()
        words = (
            f"Started asking {view['name']} on {view['server']} this chat's last {view['total']} question"
            f"{'s' if view['total'] != 1 else ''}, one at a time, without tools. It is asking now, not finished: "
            "the card below fills in each new answer beside the one this chat got, with time and tokens, and has "
            f"\"Use this model\". {T.NOTHING_CHANGED_WORDS}"
        )
        # The card's keys only: the questions and answers are read by the card
        # from the try itself, never copied into the reply's record.
        card = {k: view[k] for k in ("id", "thread_id", "model", "name", "server", "choice", "total")}
        return ToolResult(ok=True, output=words, data={"model_try": card, "door": HREF})


def library_tools(platform: Any) -> list[Tool]:
    return [
        ModelLibraryTool(platform),
        ModelDownloadTool(platform),
        ModelLoadTool(platform),
        ModelUnloadTool(platform),
        ModelRemoveTool(platform),
        ModelTryTool(platform),
    ]


# --------------------------------------------------------------------------- #
# the words that bring them to a reply (pure, linear)
# --------------------------------------------------------------------------- #
_MODEL_NOUN = re.compile(
    r"\b(?:models?|llms?|ollama|qwen[\w.-]*|llama[\w.-]*|gemma[\w.-]*|gpt-oss|ornith|muse[\s-]glimmer"
    r"|mistral[\w.-]*|deepseek[\w.-]*|phi-?\d[\w.-]*|nomic[\w.-]*|hugging\s?face|hf\.co)\b",
    re.IGNORECASE,
)
_GET_VERB = re.compile(r"\b(?:download(?:s|ing)?|pull(?:ing)?|install(?:ing)?|fetch)\b", re.IGNORECASE)
_FIT_WORDS = re.compile(
    r"\b(?:fits?|fitting|run\s+on\s+(?:this|my)\s+(?:pc|computer|machine|laptop|desktop)"
    r"|enough\s+(?:memory|ram|room|space)|model\s+library"
    r"|(?:local|offline)\s+models?\s+(?:can|could|would|will|to)\b)",
    re.IGNORECASE,
)


#: 43-b: the verbs that load, unload or remove a model ("free up the memory
#: qwen uses" unloads; "delete" and "uninstall" remove).
_LOAD_VERB = re.compile(r"\b(?:load(?:s|ed|ing)?|warm\s+up|preload)\b", re.IGNORECASE)
_UNLOAD_VERB = re.compile(r"\b(?:unload(?:s|ed|ing)?|free\s+(?:up\s+)?(?:the\s+)?(?:memory|ram))\b", re.IGNORECASE)
_REMOVE_VERB = re.compile(
    r"\b(?:remov(?:e|es|ed|ing)|delet(?:e|es|ed|ing)|uninstall(?:s|ed|ing)?)\b", re.IGNORECASE
)
#: "a model server" is the server, not a model (``model_server_remove``).
_MODEL_SERVER = re.compile(r"\bmodel\s+servers?\b", re.IGNORECASE)
#: 43-d: "try qwen on my last five questions", "compare llama3.2 on these
#: prompts", "test a different model on my questions".
_TRY_VERB = re.compile(r"\b(?:try|tries|trying|test(?:s|ing)?|compar(?:e|es|ing)|side\s+by\s+side)\b", re.IGNORECASE)
_ASKED = re.compile(r"\b(?:questions?|prompts?|messages?|answers?)\b", re.IGNORECASE)


def _asks(t: str) -> bool:
    """An instruction, or "can you …": a plain question keeps the reader only."""
    from . import records as R

    return not R.is_question(t) or re.search(r"\b(?:can|could|would|will)\s+you\b", t, re.IGNORECASE) is not None


def library_tools_for(text: str) -> list[str]:
    """The library tools a message asks for: the reader when it is about
    local models fitting, downloading, loading, unloading or removing; the
    download, load, unload or remove tool too when it asks for that (a
    question about it keeps the reader only). "A model server" is never a
    model here (removing one is ``model_server_remove``)."""
    t = str(text or "")[:SCAN_CHARS]
    bare = _MODEL_SERVER.sub(" ", t)
    if not t.strip() or not _MODEL_NOUN.search(bare):
        return []
    getting = _GET_VERB.search(t) is not None
    unloading = _UNLOAD_VERB.search(t) is not None
    loading = _LOAD_VERB.search(_UNLOAD_VERB.sub(" ", t)) is not None
    removing = _REMOVE_VERB.search(t) is not None
    trying = _TRY_VERB.search(t) is not None and _ASKED.search(t) is not None
    if not (getting or loading or unloading or removing or trying or _FIT_WORDS.search(t)):
        return []
    out = [READER]
    if (getting or loading or unloading or removing or trying) and _asks(t):
        if getting:
            out.append(WRITER)
        if loading:
            out.append(LOADER)
        if unloading:
            out.append(UNLOADER)
        if removing:
            out.append(REMOVER)
        if trying:
            out.append(TRIER)
    return out
