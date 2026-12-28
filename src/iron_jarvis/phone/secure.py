"""A secure address for your phone (next leaps 11-c): Tailscale's own https name.

The door for your phone (``phone/door.py``) answers plain http on this PC's
Tailscale address. Tailscale can give it an https name on your Tailscale
network (``https://<pc>.<network>.ts.net``; on screen it is always "your
Tailscale network", never Tailscale's own word for it) with ``tailscale
serve``: Tailscale holds
the certificate and hands each request to the door at this PC's own Tailscale
address, so the door's rule stands unchanged (both ends of every request it
serves are on Tailscale, read off the socket, never a header).

* The card (Settings › Connections › Your phone) reads :func:`offer`: whether
  the ``tailscale`` program is on this PC, this PC's name in the tailnet,
  whether the tailnet has HTTPS certificates on, and whether the door already
  has its secure address. Only while the door is open and Tailscale runs.
* "Use a secure address" ASKS FIRST (:func:`ask_words`): the card shows the
  address and says that the PC's name then appears in public certificate
  records. Only a press that says yes (``confirm``) runs :func:`turn_on`.
* :func:`turn_off` ("Stop using the secure address") removes exactly the
  door's own entry (port 443), nothing else of Tailscale's; the record says
  which entry is Iron Jarvis's own, so a door whose port moved since keeps
  its record (``stale``) and Stop still removes that entry.
* Each press returns ``changed``, decided under the press lock, and the
  route writes the activity record only on it.

Every ``tailscale`` call goes through ``core/procs`` (bounded, killed as a
tree), off the event loop. Nothing here runs on its own: a call happens only
when the card is open or a person presses. What Tailscale says it serves is
the truth; the record kept here (:data:`RECORD_FILE`, under one lock with the
press that writes it) only lets an alert's link and the door name the address
without asking Tailscale on every request, and the card's read puts it right
when Tailscale no longer serves it.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
from pathlib import Path
from typing import Any, Callable

from . import network as N

#: How long a reading of Tailscale may take (``status``, ``serve status``).
READ_TIMEOUT_S = 8.0
#: How long ``tailscale serve`` may take to give the door its address.
SERVE_TIMEOUT_S = 30.0
#: The port of the secure address (https's own).
HTTPS_PORT = 443
#: The record of the address the door was given, in the state home.
RECORD_FILE = "phone_secure_address.json"

# ----------------------------------------------------------------- the words
LABEL = "Use a secure address"
STOP_LABEL = "Stop using the secure address"
NO_PROGRAM = (
    "Tailscale is not installed on this PC: Iron Jarvis could not find its tailscale program. Install "
    "Tailscale on this PC and sign in, then press Use a secure address again. Nothing was changed."
)
NOT_RUNNING = (
    "Tailscale is not running or not signed in on this PC. Open Tailscale and sign in, then press Use a "
    "secure address again. Nothing was changed."
)
NO_NAME = (
    "Tailscale did not give this PC a name on your Tailscale network. Turn on MagicDNS in Tailscale's admin "
    "console, then press Use a secure address again. Nothing was changed."
)
NO_HTTPS = (
    "HTTPS certificates are off for your Tailscale network. Turn on HTTPS Certificates on the DNS page of "
    "Tailscale's admin console, then press Use a secure address again. Nothing was changed."
)
PORT_TAKEN = (
    "Tailscale already gives something else on this PC that https address, and Iron Jarvis leaves it as it "
    "is. Nothing was changed."
)
#: The door's port changed after the secure address was given: Tailscale's
#: entry (Iron Jarvis's own, by its record) still leads to the old port.
STALE = (
    "The secure address still leads to the door for your phone at its old port, so phones cannot use it. "
    "Press Stop using the secure address, then Use a secure address again."
)
#: This PC's Tailscale IP changed after the secure address was given: Tailscale's
#: entry still points at the old IP address.
STALE_IP = (
    "The secure address still leads to an old Tailscale address for this PC, so phones cannot reach it. "
    "Press Stop using the secure address, then Use a secure address again."
)
NO_DOOR = (
    "Turn on “Let a paired phone reach this PC” first: the secure address leads to the door for your phone. "
    "Nothing was changed."
)
NO_TAILSCALE_ADDRESS = (
    "This PC has no Tailscale address right now, so there is nothing to give a secure address to. Nothing "
    "was changed."
)
TIMED_OUT = (
    "Tailscale did not answer within {s} seconds, so Iron Jarvis stopped waiting. Nothing was changed."
)
FAILED = "Tailscale could not give the door for your phone a secure address: {why} Nothing was changed."
NOT_SERVED = (
    "Tailscale finished but does not show the secure address for the door, so Iron Jarvis does not use it. "
    "Nothing was changed."
)
OFF_FAILED = "Tailscale could not stop the secure address: {why}"
MORE_ON_443 = (
    "Tailscale serves more than the door for your phone on that https address, so Iron Jarvis leaves it as it "
    "is: change it in Tailscale on this PC. Nothing was changed."
)
UNREAD = "Iron Jarvis could not read what Tailscale serves. Open Tailscale on this PC, then press Stop again."
GONE = (
    "Tailscale no longer gives the door for your phone its secure address, so phones open it at its "
    "Tailscale address again."
)
ON_WORDS = "Phones open Iron Jarvis at https://{name}. Add a phone on that address: press Add your phone."
OFF_WORDS = "The secure address is no longer used. Phones open Iron Jarvis at its Tailscale address."
WHY_MAX = 200


def ask_words(name: str) -> str:
    """What the card says before anything is run (the ask)."""
    where = f"https://{name}" if name else "an https address"
    who = name or "your PC's name"
    return (
        f"Use a secure address? Tailscale gives the door for your phone the address {where}, which works on "
        f"your Tailscale network only. Your PC's name ({who}) then appears in public certificate records, where anyone "
        "can read it. Alerts then link to the new address, so add each phone again there."
    )


# ----------------------------------------------------------------- the program
#: Where Tailscale puts its program when it is not on PATH.
KNOWN_PLACES: tuple[str, ...] = (
    os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Tailscale", "tailscale.exe"),
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    "/usr/bin/tailscale",
    "/usr/local/bin/tailscale",
)


def find_program() -> str:
    """The ``tailscale`` program's path, or "" when this PC has none.
    BLOCKING (a look at PATH and a few known places). Never raises."""
    try:
        found = shutil.which("tailscale")
        if found:
            return found
        for place in KNOWN_PLACES:
            if place and os.path.isfile(place):
                return place
    except Exception:  # noqa: BLE001 — cannot tell: not found
        return ""
    return ""


def _run(argv: list[str], timeout: float) -> tuple[int, str, str, bool]:
    """``(exit code, stdout, stderr, timed out)`` of one ``tailscale`` call,
    through ``core/procs`` (bounded; the tree is killed past ``timeout``).
    BLOCKING. Tests replace this one function: no test starts Tailscale."""
    from ..core import procs

    r = procs.run(argv, timeout=timeout, input=b"")
    return r.returncode, procs.text(r.stdout), procs.text(r.stderr), bool(r.timed_out)


def _one_line(text: str) -> str:
    line = " ".join(str(text or "").split())
    if len(line) > WHY_MAX:
        line = line[: WHY_MAX - 1].rstrip() + "…"
    if line and line[-1] not in ".!?…":
        line += "."
    return line or "it gave no reason."


def _json(text: str) -> dict[str, Any]:
    try:
        got = json.loads(text or "{}")
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def read_status(program: str) -> dict[str, Any]:
    """This PC as Tailscale sees it: ``{running, name, https, error}``.
    ``name`` without its final dot; ``https`` when the tailnet gives this PC
    certificates for that name. BLOCKING. Never raises."""
    try:
        code, out, err, late = _run([program, "status", "--json"], READ_TIMEOUT_S)
    except Exception:  # noqa: BLE001
        return {"running": False, "name": "", "https": False, "error": NOT_RUNNING}
    if late:
        return {"running": False, "name": "", "https": False, "error": TIMED_OUT.format(s=int(READ_TIMEOUT_S))}
    data = _json(out)
    if code != 0 and not data:
        return {"running": False, "name": "", "https": False, "error": NOT_RUNNING}
    me = data.get("Self") if isinstance(data.get("Self"), dict) else {}
    name = str(me.get("DNSName") or "").strip().rstrip(".").lower()
    certs = [str(c).strip().rstrip(".").lower() for c in (data.get("CertDomains") or []) if isinstance(c, str)]
    running = str(data.get("BackendState") or "") == "Running"
    return {"running": running, "name": name, "https": bool(name) and name in certs,
            "error": "" if running else NOT_RUNNING}


def read_serving(program: str) -> dict[str, Any]:
    """What Tailscale serves on this PC: ``{port443, proxies}`` (``proxies``:
    the web address -> where port 443's ``/`` goes). BLOCKING. Never raises
    (an unreadable answer reads as nothing served)."""
    try:
        code, out, _err, late = _run([program, "serve", "status", "--json"], READ_TIMEOUT_S)
    except Exception:  # noqa: BLE001
        return {"port443": False, "proxies": {}, "read": False}
    if late or code != 0:
        return {"port443": False, "proxies": {}, "read": False}
    data = _json(out)
    tcp = data.get("TCP") if isinstance(data.get("TCP"), dict) else {}
    web = data.get("Web") if isinstance(data.get("Web"), dict) else {}
    proxies: dict[str, str] = {}
    paths: dict[str, list[str]] = {}
    for host, conf in web.items():
        handlers = conf.get("Handlers") if isinstance(conf, dict) and isinstance(conf.get("Handlers"), dict) else {}
        root = handlers.get("/") if isinstance(handlers.get("/"), dict) else {}
        proxies[str(host).lower()] = str(root.get("Proxy") or "")
        paths[str(host).lower()] = sorted(str(p) for p in handlers)
    return {"port443": str(HTTPS_PORT) in {str(k) for k in tcp}, "proxies": proxies, "paths": paths, "read": True}


def pair_url(name: str) -> str:
    """The pairing page at the secure address."""
    return f"https://{name}/pair"


def door_target(ip: str, port: int) -> str:
    """Where the secure address hands each request: the door at this PC's own
    Tailscale address (so the door still sees Tailscale at both ends). Brackets
    IPv6 literals cleanly."""
    parsed = N.plain_ip(ip)
    host = f"[{parsed}]" if parsed is not None and parsed.version == 6 else str(parsed or ip).strip().strip("[]")
    return f"http://{host}:{int(port)}"


def _target_host_port(proxy: str) -> tuple[str, str]:
    """Extract ``(plain_host, port_str)`` from an ``http://ip:port`` or
    ``http://[ipv6]:port`` proxy target, else ``("", "")``."""
    raw = str(proxy or "").strip().rstrip("/")
    if not raw.startswith("http://"):
        return "", ""
    hostport = raw[len("http://"):]
    if hostport.startswith("["):
        end = hostport.find("]")
        if end < 0:
            return "", ""
        host = hostport[1:end]
        rest = hostport[end + 1:]
        if not rest.startswith(":"):
            return "", ""
        return host, rest[1:]
    host, sep, port = hostport.rpartition(":")
    if not sep or not host:
        return "", ""
    return host, port


def _target_ip_matches_live(target: str, live_ips: list[str]) -> bool:
    """True when ``live_ips`` is empty (Tailscale offline/unprobed) OR the
    target URL's host IP matches one of ``live_ips``."""
    if not live_ips:
        return True
    host, _p = _target_host_port(target)
    tip = N.plain_ip(host)
    if tip is None:
        return False
    live_set = {p for ip in live_ips if (p := N.plain_ip(ip)) is not None}
    return tip in live_set


def _serves_door(serving: dict[str, Any], name: str, port: int) -> bool:
    """Does Tailscale send ``https://name`` to the door (this PC's Tailscale
    address, the door's port)?"""
    proxy = str((serving.get("proxies") or {}).get(f"{name}:{HTTPS_PORT}") or "").rstrip("/")
    host, p = _target_host_port(proxy)
    return bool(host) and p == str(int(port)) and N.allowed(host)


def _own_old_entry(serving: dict[str, Any], name: str, rec: dict[str, Any] | None, port: int | None) -> bool:
    """Is Tailscale's entry for ``https://name`` Iron Jarvis's own (it leads
    exactly where the record says the press sent it) for a door that has
    since moved to another port? Then the record is kept (Stop removes that
    entry), never forgotten."""
    if not rec or not name or str(rec.get("name") or "") != name:
        return False
    rec_port = int(rec.get("port") or 0)
    if not rec_port or (port is not None and rec_port == int(port)):
        return False
    target = str(rec.get("target") or "").rstrip("/")
    proxy = str((serving.get("proxies") or {}).get(f"{name}:{HTTPS_PORT}") or "").rstrip("/")
    return bool(target) and proxy == target and _serves_door(serving, name, rec_port)


# ----------------------------------------------------------------- the record
#: THE PRESS LOCK: one change to the secure address at a time. A press (and
#: the card's read that puts the record right) holds it from its first look
#: at Tailscale to its last write, so its check and its write are one step.
_PRESS = threading.Lock()
#: The record's own lock: held only to read the record into the cache or to
#: swap the cache (never around a Tailscale call, never around a write to
#: disk: the file is written under :data:`_PRESS` alone), so the door, which
#: reads it on the event loop, never waits for a press.
_LOCK = threading.Lock()
#: home -> the record read from disk (None = no address), read once.
_CACHE: dict[str, dict[str, Any] | None] = {}
#: home -> True when the recorded target IP did not match live Tailscale IPs.
_STALE_IP: dict[str, bool] = {}


def _home(platform: Any) -> str:
    cfg = getattr(platform, "config", None)
    return str(getattr(cfg, "home", "") or "")


def _path(home: str) -> Path:
    return Path(home) / RECORD_FILE


def _load_locked(home: str) -> dict[str, Any] | None:
    """The record (called with :data:`_LOCK` held)."""
    if home in _CACHE:
        return _CACHE[home]
    rec: dict[str, Any] | None = None
    if home:
        try:
            raw = json.loads(_path(home).read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("name"), str) and raw["name"]:
                rec = {"name": str(raw["name"]).lower(), "port": int(raw.get("port") or 0),
                       "target": str(raw.get("target") or "")}
        except (OSError, ValueError, TypeError):
            rec = None
    _CACHE[home] = rec
    return rec


def _load(home: str) -> dict[str, Any] | None:
    with _LOCK:
        return _load_locked(home)


def _save(home: str, rec: dict[str, Any] | None) -> None:
    """Write (or remove) the record, then swap the cache. Called with
    :data:`_PRESS` held (the check that decided it came under the same hold,
    and every writer holds it, so two writes never cross). The file is
    written (atomically) OUTSIDE :data:`_LOCK`, which is taken only to swap
    the cache: a reader on the event loop never waits for the disk."""
    _write_file(home, rec)
    with _LOCK:
        _CACHE[home] = rec
        _STALE_IP.pop(home, None)


def _write_file(home: str, rec: dict[str, Any] | None) -> None:
    """The record's file (``rec`` None removes it). Called with :data:`_PRESS`
    held, never :data:`_LOCK`."""
    if home:
        p = _path(home)
        if rec is None:
            try:
                p.unlink()
            except FileNotFoundError:
                pass
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(p.name + ".tmp")
            tmp.write_text(json.dumps(rec), encoding="utf-8")
            os.replace(tmp, p)


def recorded(platform: Any) -> dict[str, Any] | None:
    """The secure address the door was given (``{name, port, target}``), or
    None. Reads the record only (never Tailscale). BLOCKING the first time
    (one small file). Never raises."""
    try:
        with _LOCK:
            rec = _load_locked(_home(platform))
            return dict(rec) if rec else None
    except Exception:  # noqa: BLE001
        return None


def recorded_name(platform: Any, port: int | None = None) -> str:
    """The secure address's name, when one is recorded (for the door's port
    when ``port`` is given) and its target IP has not gone stale, else ""."""
    home = _home(platform)
    with _LOCK:
        if _STALE_IP.get(home):
            return ""
    rec = recorded(platform)
    if not rec:
        return ""
    if port is not None and int(rec.get("port") or 0) != int(port):
        return ""
    return str(rec.get("name") or "")


def revalidate_target(platform: Any, live_ips: list[str] | None = None) -> dict[str, Any]:
    """Re-validate ``phone_secure_address.json`` target IP against this PC's
    live Tailscale addresses on door start/wake. BLOCKING (``psutil`` when
    ``live_ips`` is omitted). Never raises.

    When ``live_ips`` is non-empty and the recorded ``target`` IP is no longer
    present on this PC, marks the home stale so ``recorded_name()`` stops
    advertising the dead HTTPS address while preserving the record for
    ``turn_off()`` cleanup."""
    try:
        home = _home(platform)
        rec = recorded(platform)
        if not rec or not rec.get("target"):
            with _LOCK:
                _STALE_IP.pop(home, None)
            return {"valid": True, "stale_ip": False, "record": rec}
        ips = list(live_ips) if live_ips is not None else N.tailscale_addresses()
        if not ips:
            return {"valid": True, "stale_ip": False, "reason": "no_tailscale_address", "record": rec}
        ok = _target_ip_matches_live(str(rec.get("target") or ""), ips)
        with _LOCK:
            _STALE_IP[home] = not ok
        return {"valid": ok, "stale_ip": not ok, "record": rec, "live_ips": ips}
    except Exception:  # noqa: BLE001 — never breaks door start/wake
        return {"valid": True, "stale_ip": False, "record": None}


def forget_cache() -> None:
    """Tests: read the record from disk again."""
    with _LOCK:
        _CACHE.clear()
        _STALE_IP.clear()


# ----------------------------------------------------------------- the card
def _door_port(platform: Any) -> int | None:
    door = getattr(platform, "phone_door", None)
    if door is None or not getattr(door, "running", False):
        return None
    try:
        return int(door.port) if door.port else None
    except (TypeError, ValueError):
        return None


def offer(platform: Any) -> dict[str, Any]:
    """The card's view of the secure address. BLOCKING (Tailscale's own
    answers, bounded). Puts the record right, under its lock, when Tailscale
    no longer serves the address (``gone``) or serves it with no record.
    Never raises."""
    with _PRESS:
        return _offer_pressed(platform)


def _offer_pressed(platform: Any) -> dict[str, Any]:
    view: dict[str, Any] = {"program": False, "running": False, "name": "", "https": False, "serving": False,
                            "taken": False, "address": "", "words": "", "ask": "", "stale": False}
    port = _door_port(platform)
    live_name = recorded_name(platform, port) if port is not None else ""
    if live_name:
        view["address"] = f"https://{live_name}"
    program = find_program()
    if not program:
        return view
    view["program"] = True
    if port is None:
        return view
    st = read_status(program)
    view.update(running=bool(st["running"]), name=st["name"], https=bool(st["https"]))
    if not st["running"] or not st["name"]:
        return view
    view["ask"] = ask_words(st["name"])
    serving = read_serving(program)
    if not serving.get("read"):
        return view
    serves = _serves_door(serving, st["name"], port)
    proxy_target = str(serving["proxies"].get(f"{st['name']}:{HTTPS_PORT}") or "")
    live_ips = N.tailscale_addresses()
    ip_stale = serves and bool(live_ips) and not _target_ip_matches_live(proxy_target, live_ips)
    view["serving"] = serves and not ip_stale
    view["taken"] = bool(serving.get("port443")) and not serves
    home = _home(platform)
    now = _load(home)
    if serves and not ip_stale:
        want = {"name": st["name"], "port": port, "target": proxy_target}
        if now != want:
            _save(home, want)
        else:
            with _LOCK:
                _STALE_IP[home] = False
        view["address"] = f"https://{st['name']}"
    elif ip_stale:
        with _LOCK:
            _STALE_IP[home] = True
        view.update(address="", taken=False, stale=True, words=STALE_IP)
    elif _own_old_entry(serving, st["name"], now, port):
        # The door moved to another port after the press: Tailscale's entry
        # is still Iron Jarvis's own (by the record), so the record is kept
        # and the card offers Stop, which removes that entry.
        view.update(address="", taken=False, stale=True, words=STALE)
    elif now is not None:
        _save(home, None)
        view["address"] = ""
        view["words"] = GONE
    return view


class SecureError(Exception):
    """The secure address could not be changed, in words."""


class AskFirst(SecureError):
    """Nothing was run: the press did not say yes yet (its words are the ask)."""


def turn_on(platform: Any, *, confirmed: bool, run_check: Callable[[], str] | None = None) -> dict[str, Any]:
    """Give the door its secure address. Only with ``confirmed`` (the card's
    ask was answered yes): without it nothing is run and :class:`SecureError`
    carries the ask. The whole press (the checks, ``tailscale serve``, the
    proof read back, the record) runs under one lock, so two presses cannot
    both run it. ``run_check`` (the route's): words when the door may not be
    given an address now ("" = go on), asked under the lock too. BLOCKING.
    Raises :class:`SecureError` in words; returns the card's view."""
    program = find_program()
    if not program:
        raise SecureError(NO_PROGRAM)
    with _PRESS:
        problem = run_check() if run_check is not None else ""
        if problem:
            raise SecureError(problem)
        port = _door_port(platform)
        if port is None:
            raise SecureError(NO_DOOR)
        st = read_status(program)
        if not st["running"]:
            raise SecureError(st.get("error") or NOT_RUNNING)
        if not st["name"]:
            raise SecureError(NO_NAME)
        if not st["https"]:
            raise SecureError(NO_HTTPS)
        if not confirmed:
            raise AskFirst(ask_words(st["name"]))
        ips = N.tailscale_addresses()
        if not ips:
            raise SecureError(NO_TAILSCALE_ADDRESS)
        target = door_target(ips[0], port)
        home = _home(platform)
        had = _load(home)
        before = read_serving(program)
        if not before.get("read"):
            raise SecureError(FAILED.format(why=UNREAD))
        if _serves_door(before, st["name"], port):
            existing_target = str(before["proxies"].get(f"{st['name']}:{HTTPS_PORT}") or "")
            if not _target_ip_matches_live(existing_target, ips):
                with _LOCK:
                    _STALE_IP[home] = True
                raise SecureError(STALE_IP)
            # Tailscale already leads it to the door: adopted. ``changed``
            # (decided here, under the press lock) says whether the record
            # moved, so the activity record is written once, never twice.
            want = {"name": st["name"], "port": port, "target": existing_target}
            if had != want:
                _save(home, want)
            else:
                with _LOCK:
                    _STALE_IP[home] = False
            return {"name": st["name"], "address": f"https://{st['name']}", "said": ON_WORDS.format(name=st["name"]),
                    "changed": had != want}
        if _own_old_entry(before, st["name"], had, port):
            raise SecureError(STALE)
        if before.get("port443"):
            raise SecureError(PORT_TAKEN)
        code, out, err, late = _run([program, "serve", "--bg", f"--https={HTTPS_PORT}", target], SERVE_TIMEOUT_S)
        if late:
            raise SecureError(TIMED_OUT.format(s=int(SERVE_TIMEOUT_S)))
        if code != 0:
            raise SecureError(FAILED.format(why=_one_line(err or out)))
        after = read_serving(program)
        if not _serves_door(after, st["name"], port):
            raise SecureError(NOT_SERVED)
        want = {"name": st["name"], "port": port, "target": target}
        _save(home, want)
        return {"name": st["name"], "address": f"https://{st['name']}", "said": ON_WORDS.format(name=st["name"]),
                "changed": had != want}


def turn_off(platform: Any) -> dict[str, Any]:
    """Stop using the secure address: remove the door's own entry on port 443
    (only when Tailscale says it leads to the door; anything else on that
    port is left alone) and forget the record. Under the same lock as
    :func:`turn_on`. BLOCKING. Raises :class:`SecureError` in words."""
    program = find_program()
    home = _home(platform)
    with _PRESS:
        rec = _load(home)
        # ``changed`` (decided here, under the press lock): THIS press forgot
        # a record or removed Tailscale's entry, so the activity record is
        # written once, never for a press that found nothing to stop.
        if not program:
            if rec is not None:
                _save(home, None)
            return {"said": OFF_WORDS, "changed": rec is not None}
        st = read_status(program)
        name = st["name"] or (rec or {}).get("name") or ""
        port = int((rec or {}).get("port") or 0) or _door_port(platform) or 0
        serving = read_serving(program)
        if not serving.get("read"):
            # Tailscale could not say what it serves (stopped, or no
            # answer): its entry may still be there, so the record stays
            # and the press says so (it is pressed again once Tailscale runs).
            raise SecureError(OFF_FAILED.format(why=UNREAD))
        removed = False
        if name and port and _serves_door(serving, name, port):
            # ``serve --https=443 off`` ends everything on that address: only
            # when the door is all it serves there.
            if (serving.get("paths") or {}).get(f"{name}:{HTTPS_PORT}", ["/"]) != ["/"]:
                raise SecureError(MORE_ON_443)
            code, out, err, late = _run([program, "serve", f"--https={HTTPS_PORT}", "off"], SERVE_TIMEOUT_S)
            if late:
                raise SecureError(TIMED_OUT.format(s=int(SERVE_TIMEOUT_S)))
            if code != 0:
                raise SecureError(OFF_FAILED.format(why=_one_line(err or out)))
            again = read_serving(program)
            if _serves_door(again, name, port):
                raise SecureError(OFF_FAILED.format(why="it still shows the address."))
            removed = True
        if rec is not None:
            _save(home, None)
        return {"said": OFF_WORDS, "changed": rec is not None or removed}
