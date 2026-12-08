"""Run a subscription CLI AS the account Iron-Proxy picks (v1.301.0).

Iron-Proxy is the ACCOUNT MANAGER: which accounts exist, their order, who is
parked until when, sign-in and usage. Iron Jarvis keeps its OWN adapters
(claude-cli native stream-json, codex-cli, grok-cli) and only borrows an
account for one call: :func:`lease` asks Iron-Proxy which account to use and
returns the vendor-CLI home to run it from; the adapter reports the outcome
back — :func:`report_limit` (Iron-Proxy's own classifier decides whether that
account is parked) or :func:`report_success` (usage recorded).

THE RULES (the shared contract, section 2):

* SAME PROVIDER ONLY. A lease is always for the adapter's own provider; this
  module never names another provider and never falls back to one (Iron
  Jarvis rule: never auto-switch providers).
* OFF IS OFF, ON IS ON. Iron-Proxy disabled, or with no CLI account for that
  provider (``NO_PROFILE``) -> :func:`lease` returns None and the adapter
  runs EXACTLY as before (the default login). While Iron-Proxy is ON, any
  other outcome is a plain sentence (:class:`~iron_jarvis.providers.adapters.
  base.ProviderError`, not transient, ``no_failover`` — the router never moves
  it to another provider; ``retry_after`` = seconds to the first reset): all
  accounts parked (said BY KIND), an account needing sign-in, a refused
  control token, an Iron-Proxy too old for the executor API, one that is
  starting or down — never a silent run on the default login.
* OVERLOAD IS NOT AN ACCOUNT. A 5xx/529 (or CLI words that only say
  "overloaded") is the provider's, not one account's: it is never reported
  and never rotates — it is raised exactly as before (transient).
* REPORTING NEVER FAILS A TURN. Every Iron-Proxy error is swallowed and
  logged ONCE (per call site and error code), at INFO, with no token.
* RETRY ONLY BEFORE ANYTHING REACHED THE CALLER. :func:`retry_lease` reports a
  limit and, when Iron-Proxy parked the account and no text has streamed yet,
  leases the next account (each account at most once, hard cap
  :data:`MAX_ATTEMPTS`). After text streamed the limit is still reported, then
  the error is raised as before (no mid-answer account switch).
* BLOCKING HTTP STAYS OFF THE LOOP: :func:`lease`, :func:`report_limit` and
  :func:`report_success` are synchronous; adapters call them through
  ``asyncio.to_thread`` (:func:`retry_lease` / :func:`report_success_async`
  do the hop themselves).

The client comes from the daemon's Iron-Proxy service
(``service.current().client()``), imported lazily; :func:`set_client_source`
is the test seam.

A BUILD SESSION'S ACCOUNT (v1.368.0, IJ harness Phase 5): while an
:class:`~iron_jarvis.iron_proxy.pin.AccountPin` is armed (the build route arms
one per turn), :func:`lease` is a PINNED pick of that ONE account
(``/iron/pick?profileId=&pinned=1``, only when Iron-Proxy advertises
``pick-pinned``) — that account or a plain refusal, never the next one, and a
lease for any other subscription provider is refused; :func:`retry_lease`
reports a limit and NEVER leases another account. When the account is parked
or needs sign-in the facts land on the pin (``pin.limit``) for the turn's
``account_limit`` frame, and the words are Iron Jarvis's own: Iron-Proxy's
hint for a pinned refusal ("pick without a profile id") is the wrong advice
inside a session the user pinned. Chat keeps first-free + rotation.

USAGE (v1.368.0, ``plan-usage``): a success reports the vendor's own words
about the account — Claude's ``anthropic-ratelimit-*`` response headers, Codex's
rate-limit snapshot (:func:`rate_limits_body`) — on ``/finished``, a limit on
``/signal``, so Iron-Proxy learns each account's plan and usage windows.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..providers import subscription_clis as _SUBS
from . import pin as _pin
from .service import PICK_PROFILE_FEATURE, PINNED_PICK_FEATURE, PLAN_USAGE_FEATURE

log = logging.getLogger("ironjarvis.iron_proxy")

#: Hard cap on attempts (accounts tried) for ONE call.
MAX_ATTEMPTS = 5


@dataclass(frozen=True)
class ProviderAccounts:
    """How an Iron Jarvis provider maps onto Iron-Proxy."""

    ij_provider: str
    proxy_provider: str
    home_var: str
    label: str


#: Iron Jarvis provider id -> Iron-Proxy provider + the vendor CLI's home var.
#: v1.426.0 (E5): read from THE table (``providers/subscription_clis``).
PROVIDERS: dict[str, ProviderAccounts] = {
    c.provider: ProviderAccounts(c.provider, c.proxy, c.home_var, c.account_label)
    for c in _SUBS.SUBSCRIPTION_CLIS
}

#: Variables an account's ``unset`` list may never remove (the child could not
#: even start, or would lose its user profile).
_PROTECTED = frozenset({
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP",
    "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
})


#: The vendor CLI's OWN default home under the user's profile (Iron-Proxy's
#: specs: ``claude`` -> ``~/.claude``, ``codex`` -> ``~/.codex``, ``grok`` ->
#: ``~/.grok``). v1.302.0 (review F1).
_DEFAULT_HOME_DIRS = dict(_SUBS.HOME_DIRS)  # v1.426.0 (E5): THE table


def _dir_key(path: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.expanduser(str(path))))


def is_default_home(home_var: str, home: str) -> bool:
    """Is ``home`` the CLI's own default home (an ADOPTED "this PC's login")?

    Such an account must NOT be run with its home variable SET: with
    ``CLAUDE_CONFIG_DIR`` set, Claude Code reads ``$CLAUDE_CONFIG_DIR/.claude.json``
    instead of the user's own ``~/.claude.json`` (MCP servers, projects, trust)
    — a different config even though the folder is the same. The default is
    what the CLI already uses with the variable UNSET. Compared resolved and,
    on Windows, case-insensitively. Never raises."""
    name = _DEFAULT_HOME_DIRS.get(str(home_var or "").upper())
    if not name or not str(home or "").strip():
        return False
    try:
        return _dir_key(home) == _dir_key(os.path.join(os.path.expanduser("~"), name))
    except (OSError, ValueError):
        return False


@dataclass(frozen=True)
class Lease:
    """One account, borrowed for one call.

    An account whose home IS the CLI's own default home (:func:`is_default_home`)
    carries NO ``env_set`` and its home variable in ``env_unset``: the child
    runs as this PC's own login (that account), with an inherited variable
    removed. ``home`` still names the folder."""

    profile_id: str
    title: str
    #: The Iron-Proxy provider id (``anthropic`` / ``openai`` / ``xai``).
    provider: str
    #: Variables to SET in the child env — only the provider's home var.
    env_set: dict[str, str] = field(default_factory=dict)
    #: Variables to REMOVE from the child env (Iron-Proxy's list, minus PATH & co).
    env_unset: tuple[str, ...] = ()
    #: The Iron Jarvis provider id this lease is for (``claude-cli`` ...).
    ij_provider: str = ""
    #: v1.302.0: the account's home folder, set or not (a default home is not).
    home_dir: str = ""

    @property
    def home(self) -> str:
        if self.home_dir:
            return self.home_dir
        spec = PROVIDERS.get(self.ij_provider)
        return self.env_set.get(spec.home_var, "") if spec else ""

    def apply(self, env: dict[str, str]) -> dict[str, str]:
        """``env`` with this account applied: unset first, then set. Mutates
        and returns ``env`` (callers pass their own copy)."""
        # Case-insensitive (v1.302.0): Windows keeps one variable per name
        # whatever its case, so an inherited "Claude_Config_Dir" is the same one.
        drop = {k.upper() for k in self.env_unset}
        for key in [k for k in env if k.upper() in drop]:
            env.pop(key, None)
        env.update(self.env_set)
        return env


# --------------------------------------------------------------------------- #
# The client (lazy; a seam for tests)
# --------------------------------------------------------------------------- #
_client_source: Callable[[], Any] | None = None


def set_client_source(fn: Callable[[], Any] | None) -> Callable[[], Any] | None:
    """TESTS: make ``fn()`` the client source (``None`` restores the live
    service). Returns the previous source."""
    global _client_source
    previous, _client_source = _client_source, fn
    return previous


def _service_module() -> Any:
    from . import service  # lazy: the daemon's service owns the client

    return service


def _client(*, for_lease: bool = False) -> Any:
    """The live Iron-Proxy client, or None.

    Reporting (``for_lease=False``): None when disabled / not running; never
    raises. Leasing (``for_lease=True``): the service's ``lease_client`` —
    None ONLY when Iron-Proxy is disabled; an Iron-Proxy that is ON but not
    usable raises (``IronProxyUnavailable``) so the caller can say so instead
    of running on the default login. An older service without
    ``lease_client`` falls back to ``client()``."""
    if not for_lease:
        try:
            if _client_source is not None:
                return _client_source()
            svc = _service_module().current()
            return svc.client() if svc is not None else None
        except Exception as exc:  # noqa: BLE001 — Iron-Proxy must never break a call
            _note("client", exc)
            return None
    if _client_source is not None:
        return _client_source()
    svc = _service_module().current()
    if svc is None:
        return None
    lease_client = getattr(svc, "lease_client", None)
    if callable(lease_client):
        return lease_client(timeout_s=LEASE_CLIENT_TIMEOUT_S)
    return svc.client()


#: How long a lease waits for an Iron-Proxy that is still starting.
LEASE_CLIENT_TIMEOUT_S = 15.0


_NOTED: set[tuple[str, str]] = set()
_NOTED_LOCK = threading.Lock()


def _note(where: str, exc: BaseException) -> None:
    """Log an Iron-Proxy failure ONCE per (call site, error code): the code and
    type only — never a token, a body or a path."""
    code = str(getattr(exc, "code", "") or type(exc).__name__)
    with _NOTED_LOCK:
        if (where, code) in _NOTED:
            return
        _NOTED.add((where, code))
    log.info("iron-proxy: %s failed (%s) — carrying on without it", where, code)


# --------------------------------------------------------------------------- #
# Plain words
# --------------------------------------------------------------------------- #
_CONNECTIONS = "the Connections page (Iron-Proxy card)"

#: Iron-Proxy's own hints name its CLI and its tray switcher; inside Iron Jarvis
#: the place to act is the Connections page. Every rule rewrites a WHOLE
#: sentence (Iron-Proxy's hints are one imperative sentence each), so the result
#: always reads as a sentence. Iron-Proxy's DEFAULT_HINTS (packages/core/src/
#: errors.ts) and the per-error hints built there are pinned verbatim against
#: the vendored bundle in tests/test_iron_proxy_accounts_v1301.py.
_HINT_REWRITES: tuple[tuple[re.Pattern[str], str], ...] = (
    # AUTH_REQUIRED (default and per account), cli lane
    (re.compile(r"Log (?P<who>.+?) in again: `?iron-proxy login [^\s,`]+`?, or 'Log in' on it in the switcher\.?"),
     r"Sign \g<who> in again on " + _CONNECTIONS + "."),
    # AUTH_REQUIRED, api-key lane: keys are entered in Iron-Proxy's own app
    (re.compile(r"Enter the API key for (?P<who>.+?) again: 'Set API key' on it in the switcher\.?"),
     r"Enter the API key for \g<who> again in the Iron-Proxy app."),
    # NO_PROFILE (default and per provider)
    (re.compile(r"Add an account(?: for [\w-]+)?: `?iron-proxy profiles add [^,]*?"
                r"(?: \(then iron-proxy login [^\s)]+\))?, or 'Add account' in the switcher\.?"),
     "Add an account on " + _CONNECTIONS + ", then sign it in there."),
    # PROFILE_NOT_FOUND
    (re.compile(r"Run iron-proxy profiles list \(or open the switcher\) and use one of the ids shown there\.?"),
     "Check the account list on " + _CONNECTIONS + "."),
    # ALL_PROFILES_EXHAUSTED (default: "...of this provider: iron-proxy profiles add.";
    # per provider: "...another anthropic account: iron-proxy profiles add --provider ... --title \"...\".")
    (re.compile(r"add another (?P<what>(?:[\w-]+ account)|(?:account of this provider)): "
                r"`?iron-proxy profiles add(?: [^`]*?\"\.\.\.\")?`?\.?(?=\s|$)"),
     r"add another \g<what> on " + _CONNECTIONS + "."),
    # PROVIDER_ERROR
    (re.compile(r"check the provider's status page and iron-proxy status\.?"),
     "check the provider's status page and the Iron-Proxy card on the Connections page."),
    # CLI_NOT_FOUND (default and installHint for an unknown binary)
    (re.compile(r"Install (?P<what>.+?) and put it on PATH, then run iron-proxy doctor to confirm\.?"),
     r"Install \g<what> and put it on PATH, then check the Iron-Proxy card on the Connections page."),
    # CLI_FAILED
    (re.compile(r"Run iron-proxy doctor, then try the same step yourself with iron-proxy login [^\s]+ --terminal\.?"),
     "Sign the account in again on " + _CONNECTIONS + "."),
    # INVALID_REQUEST
    (re.compile(r"Check the command or request against iron-proxy --help and docs/ADOPTING\.md, then try again\.?"),
     "Update Iron-Proxy, or turn it off and on again on " + _CONNECTIONS + "."),
)

#: Any CLI command or switcher mention a rule above did not cover.
_LEFTOVER = re.compile(r"`?\biron-proxy [a-z-]|\bswitcher\b")
_GENERIC_HINT = "See the Iron-Proxy card on the Connections page."


def plain_hint(text: str) -> str:
    """Iron-Proxy's words with every CLI command / tray-switcher instruction
    turned into a whole sentence about the Connections page — what a user of
    Iron Jarvis can do. A sentence no rule covers is replaced whole by
    :data:`_GENERIC_HINT` (never a half-rewritten fragment)."""
    out = str(text or "").strip()
    for pattern, repl in _HINT_REWRITES:
        out = pattern.sub(repl, out)
    if _LEFTOVER.search(out):
        parts = re.split(r"(?<=[.!?])\s+", out)
        kept: list[str] = []
        for part in parts:
            piece = _GENERIC_HINT if _LEFTOVER.search(part) else part
            if not (kept and piece == _GENERIC_HINT and kept[-1] == _GENERIC_HINT):
                kept.append(piece)
        out = " ".join(kept)
    return out


def _refusal(spec: ProviderAccounts, words: str, retry_after: float | None = None) -> Exception:
    """A plain-words, non-transient refusal that must never move the call to
    another provider (``no_failover`` — the router honours it in both lanes)."""
    from ..providers.adapters.base import ProviderError

    err = ProviderError(f"{spec.ij_provider}: {words}", retry_after=retry_after, transient=False)
    err.no_failover = True  # type: ignore[attr-defined]
    return err


# --------------------------------------------------------------------------- #
# Lease
# --------------------------------------------------------------------------- #
def _details(exc: BaseException) -> dict[str, Any]:
    details = getattr(exc, "details", None)
    return details if isinstance(details, dict) else {}


def _local_time(iso: str) -> tuple[str, float | None]:
    """``("3:05 PM", seconds from now)`` for an ISO instant, ``("", None)``
    when it does not parse. Another day gets its weekday ("Tue 9:00 AM")."""
    try:
        when = datetime.fromisoformat(str(iso).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return "", None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    local = when.astimezone()
    words = local.strftime("%I:%M %p").lstrip("0")
    if local.date() != now.astimezone().date():
        words = local.strftime("%a ") + words
    return words, max(0.0, (when - now).total_seconds())


#: Iron-Proxy's park kinds -> how a parked account is described.
_USAGE_KINDS = ("quota-exhausted", "billing")


def needs_sign_in(state: Any) -> bool:
    """Whether an account must sign in again — Iron-Proxy's own rule.

    An ``auth-expired`` signal sets ``status: "unauthenticated"``; Iron-Proxy's
    refresh sets ``"ready"`` again once the CLI is signed in and LEAVES the old
    ``parkedReason`` behind (only a sign-in it runs itself, or an unpark,
    deletes it), and its own ``availability`` hands a ``ready`` account out.
    So the status decides: ``unauthenticated`` needs a sign-in; ``ready`` /
    ``active`` / ``disabled`` never do, whatever note is left over (v1.382.0:
    two signed-in accounts read "needs to sign in again" for days because of
    that note). Only a state with no settled status — a bare signal — or a
    parked one falls back to the note's kind."""
    if not isinstance(state, Mapping):
        return False
    status = state.get("status")
    if status == "unauthenticated":
        return True
    if status in ("ready", "active", "disabled"):
        return False
    reason = state.get("parkedReason")
    return isinstance(reason, Mapping) and reason.get("kind") == "auth-expired"


def _account_kind(state: dict[str, Any]) -> str:
    """``signin`` / ``usage`` / ``rate`` / ``busy`` / ``other`` for one state."""
    reason = state.get("parkedReason") if isinstance(state.get("parkedReason"), dict) else {}
    kind = str(reason.get("kind") or "")
    if needs_sign_in(state):
        return "signin"
    if kind in _USAGE_KINDS:
        return "usage"
    if kind == "rate-limit":
        return "rate"
    if kind == "overloaded":
        return "busy"
    return "other"


def _parked_accounts(client: Any, spec: ProviderAccounts, tried: list[str]) -> list[dict[str, Any]]:
    """``[{title, kind, until}]`` for this provider's CLI accounts, read from
    Iron-Proxy (best effort: ``[]`` when it cannot say). BLOCKING."""
    try:
        profiles = client.profiles()
        states = client.states()
    except Exception as exc:  # noqa: BLE001 — the generic sentence still works
        _note("states", exc)
        return []
    if not isinstance(profiles, list) or not isinstance(states, dict):
        return []
    out = []
    for p in profiles:
        if not isinstance(p, dict) or p.get("provider") != spec.proxy_provider:
            continue
        if (p.get("lane") or "cli") != "cli" or p.get("enabled") is False:
            continue
        if tried and p.get("id") not in tried:
            continue
        st = states.get(p.get("id")) if isinstance(states.get(p.get("id")), dict) else {}
        out.append({"title": str(p.get("title") or p.get("id")), "kind": _account_kind(st),
                    "until": str(st.get("parkedUntil") or "")})
    return out


#: Words that never read as "transient" to the router's phrase check (no
#: "rate limit", "overload", "unavailable right now"…).
_WHAT = {"usage": "at its usage limit", "rate": "at its request limit", "busy": "busy"}


def _exhausted_error(spec: ProviderAccounts, exc: BaseException, client: Any) -> Exception:
    """Every account of this provider is parked — said BY KIND: rate-limited,
    at the usage limit, or needing to sign in (a mix names each account)."""
    details = _details(exc)
    tried = [t for t in (details.get("tried") or []) if isinstance(t, str)]
    reset = details.get("resetAt") or details.get("earliestResetAt") or ""
    words, seconds = _local_time(reset) if reset else ("", None)
    accts = _parked_accounts(client, spec, tried)
    kinds = {a["kind"] for a in accts}
    n = len(accts)
    label = spec.label
    if accts and kinds == {"signin"}:
        if n == 1:
            return _refusal(spec, f'The {label} account "{accts[0]["title"]}" in Iron-Proxy needs to sign in '
                                  f"again — sign it in on {_CONNECTIONS}, then try again.")
        both = "Both" if n == 2 else f"All {n}"
        return _refusal(spec, f"{both} {label} accounts in Iron-Proxy need to sign in again — sign them "
                              f"in on {_CONNECTIONS}, then try again.")
    if accts and len(kinds) == 1 and kinds <= {"usage", "rate"}:
        what = _WHAT[next(iter(kinds))]
        if n == 1:
            tail = f"; it is free again at {words}." if words else "."
            return _refusal(spec, f"The only {label} account in Iron-Proxy is {what}{tail}", seconds)
        plural = "at their usage limit" if what == _WHAT["usage"] else "at their request limit"
        tail = f"; the first is free again at {words}." if words else "."
        return _refusal(spec, f"All {n} {label} accounts in Iron-Proxy are {plural}{tail}", seconds)
    if accts:
        parts = []
        for a in accts:
            until, _s = _local_time(a["until"]) if a["until"] else ("", None)
            if a["kind"] == "signin":
                parts.append(f'"{a["title"]}" needs to sign in again on {_CONNECTIONS}')
            elif a["kind"] in _WHAT:
                parts.append(f'"{a["title"]}" is {_WHAT[a["kind"]]}' + (f" until {until}" if until else ""))
            else:
                parts.append(f'"{a["title"]}" is parked' + (f" until {until}" if until else ""))
        limited = any(a["kind"] != "signin" for a in accts)
        return _refusal(spec, f"No {label} account in Iron-Proxy can take this right now: "
                              + "; ".join(parts) + ".", seconds if limited else None)
    # Iron-Proxy could not say which kind: one honest generic sentence.
    tail = f"; the first is free again at {words}." if words else "."
    return _refusal(spec, f"Every {label} account in Iron-Proxy is parked right now (a limit or a "
                          f"sign-in){tail}", seconds)


def _auth_required_error(spec: ProviderAccounts, exc: BaseException) -> Exception:
    details = _details(exc)
    title = str(details.get("title") or details.get("profileId") or "").strip()
    who = f'"{title}"' if title else "an account"
    return _refusal(spec, f"The {spec.label} account {who} in Iron-Proxy needs to sign in again "
                          f"— sign it in on {_CONNECTIONS}, then try again.")


def _refused_error(spec: ProviderAccounts) -> Exception:
    return _refusal(spec, f"Iron-Proxy refused Iron Jarvis's access, so it cannot say which "
                          f"{spec.label} account to use — turn Iron-Proxy off and on again on the "
                          "Connections page.")


def _too_old_error(spec: ProviderAccounts) -> Exception:
    return _refusal(spec, f"The Iron-Proxy running on this PC is too old to lend its {spec.label} "
                          "accounts to Iron Jarvis — update Iron-Proxy, or turn it off on the "
                          "Connections page.")


def _unanswered_error(spec: ProviderAccounts, exc: BaseException) -> Exception:
    said = plain_hint(str(getattr(exc, "sentence", "") or getattr(exc, "message", "") or "")).strip()
    return _refusal(spec, f"Iron-Proxy is on but could not say which {spec.label} account to use"
                          + (f" ({said.rstrip('.')})" if said else "")
                          + " — try again, or turn Iron-Proxy off on the Connections page.")


def _is_unavailable(exc: BaseException) -> bool:
    """The service's ``IronProxyUnavailable`` (by class when it exists, by
    name until it lands)."""
    try:
        cls = getattr(_service_module(), "IronProxyUnavailable", None)
    except Exception:  # noqa: BLE001
        cls = None
    if isinstance(cls, type) and isinstance(exc, cls):
        return True
    return type(exc).__name__ == "IronProxyUnavailable"


def _unavailable_error(spec: ProviderAccounts, exc: BaseException) -> Exception:
    said = plain_hint(str(getattr(exc, "sentence", "") or exc or "")).strip()
    if not said:
        said = "Iron-Proxy is on but not answering."
    return _refusal(spec, said if said.endswith((".", "!", "?")) else said + ".")


# --------------------------------------------------------------------------- #
# A Build session's ONE account (v1.368.0)
# --------------------------------------------------------------------------- #
#: Iron Jarvis provider -> the vendor word a Build session's account list
#: groups by (``claude`` / ``codex``).
VENDOR_OF = dict(_SUBS.VENDOR_OF)  # v1.426.0 (E5): THE table (providers/subscription_clis)

#: The pinned pick needs ``pick-pinned``; an older Iron-Proxy IGNORES
#: ``pinned`` (it would answer the next ready account), so it is never asked.
PINNED_TOO_OLD = (
    "The account manager on this PC is too old to keep this work on one account "
    "— update it, then try again."
)

#: A park kind a later reset (or a sign-in) can end — "Resume when ready" waits
#: for these; an account that no longer exists never comes back.
_RESUMABLE_KINDS = frozenset({"usage", "rate", "busy", "other", "signin", "disabled"})


def _has_feature(client: Any, name: str) -> bool:
    """Does the running Iron-Proxy advertise ``name`` (health ``features``)?
    The service's cached answer when the live service is in use; a test
    client's own ``health()`` otherwise. BLOCKING at worst (one health read);
    never raises — unknown is "no"."""
    try:
        if _client_source is None:
            svc = _service_module().current()
            if svc is not None and hasattr(svc, "has_feature"):
                return bool(svc.has_feature(name))
        feats = getattr(client, "features", None)
        if isinstance(feats, (list, tuple, set, frozenset)):
            return name in feats
        health = getattr(client, "health", None)
        if not callable(health):
            return False
        doc = health()
        found = doc.get("features") if isinstance(doc, dict) else None
        return isinstance(found, list) and name in found
    except Exception:  # noqa: BLE001 — unknown is "no", never a crash
        return False


def iso_utc(value: Any) -> str | None:
    """An ISO instant (or unix seconds) as ISO-8601 UTC with a ``Z``, or None."""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            when = datetime.fromtimestamp(float(value), tz=timezone.utc)
        else:
            when = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _note_limit(pin: "_pin.AccountPin", spec: ProviderAccounts, kind: str,
                resets_at: Any, title: str) -> dict[str, Any]:
    """Put the pinned account's park on the pin — the turn's ``account_limit``
    frame. Names, never an e-mail; the id only as ``account``."""
    limit = {
        "account": pin.profile_id,
        "account_name": title or pin.title or "",
        "provider": spec.ij_provider,
        "vendor": VENDOR_OF.get(spec.ij_provider, ""),
        "kind": kind,
        "resets_at": iso_utc(resets_at),
        "resumable": kind in _RESUMABLE_KINDS,
    }
    pin.limit = limit
    return limit


def pinned_words(spec: ProviderAccounts, title: str, kind: str, resets_at: Any) -> str:
    """Iron Jarvis's OWN sentence for a pinned account that cannot serve. Never
    Iron-Proxy's hint: it says "pick without a profile id", which would move a
    session the user pinned onto another account."""
    who = f'The {spec.label} account "{title}"'
    choose = "or choose another account for this session."
    if kind == "signin":
        return f"{who} needs to sign in again — sign it in on {_CONNECTIONS}, {choose}"
    if kind == "missing":
        return f"{who} no longer exists in Iron-Proxy — choose another account for this session."
    if kind == "disabled":
        return f"{who} is turned off on the Iron-Proxy card — turn it on in Connections, {choose}"
    words, _secs = _local_time(resets_at) if resets_at else ("", None)
    what = _WHAT.get(kind, "parked")
    until = f" until {words}" if words else ""
    return f"{who} is {what}{until}. Wait for it to reset, {choose}"


def _pinned_refusal(spec: ProviderAccounts, pin: "_pin.AccountPin", kind: str,
                    resets_at: Any, title: str) -> Exception:
    _note_limit(pin, spec, kind, resets_at, title)
    _words, seconds = _local_time(resets_at) if resets_at else ("", None)
    return _refusal(spec, pinned_words(spec, title, kind, resets_at), seconds)


def _other_provider_refused(spec: ProviderAccounts | None, ij_provider: str,
                            pin: "_pin.AccountPin") -> Exception:
    from ..providers.adapters.base import ProviderError

    held = PROVIDERS.get(pin.ij_provider)
    label = held.label if held is not None else pin.ij_provider
    title = pin.title or "the session's account"
    # v1.455.0 review: a chat can be pinned to an account too (v1.424.0,
    # D6), so the words name neither a "Build session" nor the program.
    words = (f'This work runs on the {label} account "{title}", so nothing was sent '
             f"to another account.")
    err = ProviderError(f"{ij_provider}: {words}", transient=False)
    err.no_failover = True  # type: ignore[attr-defined]
    return err


def _pinned_error(spec: ProviderAccounts, pin: "_pin.AccountPin", exc: BaseException) -> Exception:
    """Any Iron-Proxy error for the pinned pick, as Iron Jarvis's sentence —
    by kind where its code/details say so (docs/ADOPTING.md, "A given
    account")."""
    code = str(getattr(exc, "code", "") or "")
    details = _details(exc)
    title = str(details.get("title") or pin.title or "").strip() or "the session's account"
    if code == "QUOTA_EXCEEDED" or (code == "ALL_PROFILES_EXHAUSTED" and details.get("resetAt")):
        raw_kind = str(details.get("kind") or "")
        kind = _account_kind({"parkedReason": {"kind": raw_kind}}) if raw_kind else "other"
        return _pinned_refusal(spec, pin, kind, details.get("resetAt") or details.get("earliestResetAt"),
                               title)
    if code == "AUTH_REQUIRED":
        if details.get("profileId"):
            return _pinned_refusal(spec, pin, "signin", None, title)
        _note("pick", exc)
        return _refused_error(spec)  # our token, not the account
    if code == "PROFILE_NOT_FOUND":
        return _pinned_refusal(spec, pin, "missing", None, title)
    message = str(getattr(exc, "message", "") or exc or "")
    if code == "INVALID_REQUEST" and "disabled" in message.lower():
        return _pinned_refusal(spec, pin, "disabled", None, title)
    _note("pick", exc)
    if code == "INVALID_REQUEST" and details.get("provider"):
        return _refusal(spec, f'"{title}" is not a {spec.label} subscription account — choose '
                              "another account for this session.")
    if getattr(exc, "status", None) == 404:
        return _too_old_error(spec)
    if _is_unavailable(exc):
        return _unavailable_error(spec, exc)
    return _unanswered_error(spec, exc)


def _pinned_lease(spec: ProviderAccounts, pin: "_pin.AccountPin") -> Lease:
    """THE pinned account's lease, or a ``no_failover`` refusal in Iron Jarvis's
    words. Never None (the session asked for this account: running it on this
    PC's own login instead would land it on an account nobody picked), never
    another account. BLOCKING — call through ``asyncio.to_thread``."""
    title = pin.title or "the session's account"
    try:
        client = _client(for_lease=True)
    except Exception as exc:  # noqa: BLE001 — sorted as an unpinned lease is
        if _is_unavailable(exc):
            raise _unavailable_error(spec, exc) from None
        _note("client", exc)
        raise _unanswered_error(spec, exc) from None
    if client is None:
        raise _refusal(spec, f'Several accounts is off, so this cannot run on the {spec.label} '
                             f'account "{title}" — turn it on in Settings › Connections to continue.')
    if not _has_feature(client, PINNED_PICK_FEATURE):
        raise _refusal(spec, PINNED_TOO_OLD)
    try:
        answer = client.pick(spec.proxy_provider, lane="cli", profile_id=pin.profile_id, pinned=True)
    except Exception as exc:  # noqa: BLE001 — sorted by Iron-Proxy's code
        # v1.703.0: a sign-in made somewhere else (the user's own terminal)
        # is looked for ONCE before the session is told to sign in.
        if _sign_in_refusal(exc) is None or not signed_in_elsewhere(spec, client, pin.profile_id):
            raise _pinned_error(spec, pin, exc) from None
        try:
            answer = client.pick(spec.proxy_provider, lane="cli", profile_id=pin.profile_id,
                                 pinned=True)
        except Exception as again:  # noqa: BLE001 — sorted by Iron-Proxy's code
            raise _pinned_error(spec, pin, again) from None
    got = _lease_of(spec, answer)
    if got is None or got.profile_id != pin.profile_id:
        raise _refusal(spec, f'The account manager answered with a different {spec.label} account than '
                             f'"{title}", so nothing was sent — update it.')
    if not pin.title:
        pin.title = got.title
    pin.leased.append(got.profile_id)
    return got


def _parked_after_call(spec: ProviderAccounts, pin: "_pin.AccountPin", current: Lease,
                       answer: dict[str, Any]) -> Exception:
    """Iron-Proxy parked the pinned account after a call it served: its
    ``signal`` (kind, reset) — or the parked ``state`` — on the pin, and the
    session's own sentence."""
    sig = answer.get("signal") if isinstance(answer.get("signal"), dict) else {}
    state = answer.get("state") if isinstance(answer.get("state"), dict) else {}
    raw = str(sig.get("kind") or "")
    if raw:
        kind = _account_kind({"parkedReason": {"kind": raw}})
    else:
        kind = _account_kind(state) if state else "other"
    reset = sig.get("resetAt") or state.get("parkedUntil")
    return _pinned_refusal(spec, pin, kind, reset, pin.title or current.title)


# --------------------------------------------------------------------------- #
# One Claude login behind two accounts (v1.427.4, a USER BUG)
# --------------------------------------------------------------------------- #
#: The park kinds that mean the LOGIN is at a limit (its usage, its request
#: rate) — an account signed in to the same Claude account meets it too.
_LOGIN_LIMIT_KINDS = frozenset({"usage", "rate"})


def _cached_snapshot() -> tuple[list[Any], dict[str, Any]] | None:
    """The daemon's cached ``(profiles, states)`` (no call), or None. A seam."""
    try:
        svc = _service_module().current()
        cache = svc.cached_accounts() if svc is not None and hasattr(svc, "cached_accounts") else None
    except Exception:  # noqa: BLE001 — unknown keeps today's pick
        return None
    if not cache:
        return None
    profiles, states = cache
    return (profiles if isinstance(profiles, list) else [],
            states if isinstance(states, dict) else {})


def _parked_now(state: Mapping[str, Any]) -> bool:
    if state.get("status") != "parked":
        return False
    until = str(state.get("parkedUntil") or "")
    if not until:
        return True
    try:
        when = datetime.fromisoformat(until.replace("Z", "+00:00"))
    except ValueError:
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when > datetime.now(timezone.utc)


def _cli_profiles(spec: ProviderAccounts, profiles: list[Any]) -> list[dict[str, Any]]:
    """This provider's CLI accounts that are turned on, in Iron-Proxy's order."""
    return sorted(
        (p for p in profiles
         if isinstance(p, dict) and p.get("provider") == spec.proxy_provider
         and (p.get("lane") or "cli") == "cli" and p.get("enabled") is not False and p.get("id")),
        key=lambda p: p.get("order") or 0,
    )


def _profile_home(prof: Mapping[str, Any]) -> str:
    cli = prof.get("cli") if isinstance(prof.get("cli"), Mapping) else {}
    return str(cli.get("home") or "").strip()


def _shares_claude_login(spec: ProviderAccounts, home_a: str, home_b: str) -> bool:
    """Are two Claude accounts (by home) signed in to ONE Claude account?
    False for any other provider, or when either is not known. BLOCKING."""
    from . import claude_identity as _ci

    return spec.home_var == _ci.HOME_VAR and _ci.same_login(home_a, home_b)


def _limited_twin(spec: ProviderAccounts, got: Lease,
                  snap: tuple[list[Any], dict[str, Any]]) -> dict[str, Any] | None:
    """An OTHER account parked for its usage or request limit that ``got`` is
    signed in to the same Claude account as — ``{title, kind, until}`` — or
    None. BLOCKING (small file reads, cached)."""
    profiles, states = snap
    for prof in _cli_profiles(spec, profiles):
        pid = str(prof.get("id"))
        if pid == got.profile_id:
            continue
        st = states.get(pid) if isinstance(states.get(pid), dict) else {}
        if not _parked_now(st) or _account_kind(st) not in _LOGIN_LIMIT_KINDS:
            continue
        home = _profile_home(prof)
        if home and _shares_claude_login(spec, home, got.home):
            return {"title": str(prof.get("title") or pid), "kind": _account_kind(st),
                    "until": str(st.get("parkedUntil") or "")}
    return None


def _past_shared_login(spec: ProviderAccounts, client: Any, got: Lease, limited: dict[str, Any],
                       skip: set[str], retry_after: float | None = None) -> Lease:
    """Iron-Proxy picked ``got``, which shares ONE Claude login with the
    account at its limit (``limited``): the next account in Iron-Proxy's order
    that can serve now and is not signed in to that login, picked BY ID — or
    a plain refusal that names the shared login and how to fix it. Nothing is
    reported for ``got`` (it never made a call: it is never parked by a
    guess). An Iron-Proxy that cannot pick by id keeps ``got`` (today's
    behaviour). BLOCKING."""
    from . import claude_identity as _ci

    if not _has_feature(client, PICK_PROFILE_FEATURE):
        return got
    try:
        profiles, states = client.profiles(), client.states()
    except Exception as exc:  # noqa: BLE001 — keep today's pick
        _note("states", exc)
        return got
    profiles = profiles if isinstance(profiles, list) else []
    states = states if isinstance(states, dict) else {}
    skip = set(skip) | {got.profile_id}
    for prof in _cli_profiles(spec, profiles):
        pid = str(prof.get("id"))
        if pid in skip:
            continue
        st = states.get(pid) if isinstance(states.get(pid), dict) else {}
        home = _profile_home(prof)
        if not home or st.get("status") in ("unauthenticated", "disabled") or _parked_now(st):
            continue
        if _shares_claude_login(spec, home, got.home):
            continue  # the same login again
        try:
            answer = client.pick(spec.proxy_provider, lane="cli", profile_id=pid)
        except Exception as exc:  # noqa: BLE001 — it could not serve after all
            _note("pick", exc)
            continue
        other = _lease_of(spec, answer)
        if other is not None and other.profile_id == pid:
            return other
    what = _WHAT.get(str(limited.get("kind") or ""), "at its limit")
    until_iso = str(limited.get("until") or "")
    until, seconds = _local_time(until_iso) if until_iso else ("", None)
    when = f" until {until}" if until else ""
    words = (f'"{limited["title"]}" is {what}{when}, and '
             + _ci.SAME_LOGIN.format(title=got.title, current=limited["title"])
             + f"; no other {spec.label} account can take this right now. " + _ci.SAME_LOGIN_FIX)
    raise _refusal(spec, words, retry_after if retry_after is not None else seconds)


def _unshared(spec: ProviderAccounts, client: Any, got: Lease | None) -> Lease | None:
    """A fresh pick: ``got``, unless it shares one Claude login with an
    account the cached snapshot shows parked for a limit — then
    :func:`_past_shared_login`. BLOCKING (small file reads, only while an
    account is parked)."""
    if got is None:
        return got
    from . import claude_identity as _ci

    if spec.home_var != _ci.HOME_VAR:
        return got
    snap = _cached_snapshot()
    if snap is None:
        return got
    twin = _limited_twin(spec, got, snap)
    if twin is None:
        return got
    return _past_shared_login(spec, client, got, twin, set())


#: v1.515.0 (second review A8): every account of the provider is turned off.
ALL_OFF_WORDS = (
    "Every {label} account is turned off on the Several accounts card in Settings › Connections. "
    "Turn one on, or remove them to use this PC's own sign-in."
)


def _all_turned_off(spec: ProviderAccounts) -> bool:
    """Does the CACHED snapshot (no call) show CLI accounts for this provider,
    every one turned off? False when it shows none, or is not known yet (then
    a ``NO_PROFILE`` runs as before, on this PC's own login). Never raises."""
    try:
        snap = _cached_snapshot()
        if snap is None:
            return False
        mine = [p for p in snap[0]
                if isinstance(p, dict) and p.get("provider") == spec.proxy_provider
                and (p.get("lane") or "cli") == "cli"]
        return bool(mine) and all(p.get("enabled") is False for p in mine)
    except Exception:  # noqa: BLE001 — unknown keeps today's behaviour
        return False


# --------------------------------------------------------------------------- #
# A sign-in made somewhere else (v1.703.0, a USER BUG)
# --------------------------------------------------------------------------- #
#: The file each vendor's program keeps its sign-in in, inside the account's
#: home. A sign-in made ANYWHERE (the user's own terminal included) rewrites it.
_SIGN_IN_FILES = {"anthropic": ".credentials.json", "openai": "auth.json", "xai": "auth.json"}
#: How long Iron-Proxy gets to run the vendor program's own status command.
RECHECK_TIMEOUT_S = 30.0
#: At most this many re-checks of one account per :data:`RECHECK_WINDOW_S`,
#: whatever its sign-in file does (a program that rewrites the file on every
#: failed call must not turn the re-check into a loop of failing calls).
#: Twelve, not fewer: one sign-in is already two changes of the file (the
#: program empties it, then writes the new sign-in), and a person who starts
#: over a few times must still be noticed when they finish.
RECHECK_MAX = 12
RECHECK_WINDOW_S = 3600.0
#: account id -> the sign-in file's (mtime, size) at its last re-check.
_SIGN_IN_SEEN: dict[str, tuple[int, int] | None] = {}
#: account id -> monotonic times of its re-checks inside the window.
_RECHECKS: dict[str, list[float]] = {}
_SIGN_IN_LOCK = threading.Lock()


def _sign_in_mark(spec: ProviderAccounts, home: str) -> tuple[int, int] | None:
    name = _SIGN_IN_FILES.get(spec.proxy_provider)
    if not name or not home:
        return None
    try:
        st = (Path(home) / name).stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def forget_sign_in_rechecks() -> None:
    """Drop what the re-check remembers (tests)."""
    with _SIGN_IN_LOCK:
        _SIGN_IN_SEEN.clear()
        _RECHECKS.clear()


def signed_in_elsewhere(spec: ProviderAccounts, client: Any, profile_id: str | None = None) -> bool:
    """True when an account Iron-Proxy holds as "needs to sign in" turns out
    to be signed in after all, so the pick is worth ONE more try. BLOCKING
    (two small reads, and up to :data:`RECHECK_TIMEOUT_S` per account that
    is re-checked). Never raises.

    THE BUG: Iron-Proxy never notices a sign-in by itself (v1.303.3), and it
    was only told to look while the Connections page showed a sign-in in
    progress. The owner signed Grok in at their own terminal, the account's
    sign-in file was rewritten 9 seconds later, and the next two tries were
    still refused as "needs to sign in again".

    THE RULE: an account that needs to sign in is re-checked (``POST
    /iron/refresh`` for that ONE account — Iron-Proxy runs the vendor
    program's own status command, which for Grok also renews an expired key)
    when its sign-in FILE CHANGED since it was set aside (``_report_answer``
    notes the file at that moment) or since the last re-check, and once per
    account after a start. A file that did not change is never re-checked:
    re-checking every signed-out account flipped a revoked Claude login back
    to "ready" and into a loop of refused calls (v1.303.3's review), and
    :data:`RECHECK_MAX` bounds even a file that keeps changing. ``profile_id``
    limits it to one account (a session's own)."""
    try:
        profiles = client.profiles()
        states = client.states()
    except Exception as exc:  # noqa: BLE001 — nothing to go on: the refusal stands
        _note("states", exc)
        return False
    if not isinstance(profiles, list) or not isinstance(states, dict):
        return False
    fixed = False
    for prof in _cli_profiles(spec, profiles):
        pid = str(prof.get("id") or "")
        if profile_id and pid != profile_id:
            continue
        if not needs_sign_in(states.get(pid)):
            continue
        home = _profile_home(prof)
        mark = _sign_in_mark(spec, home)
        if mark is None:
            continue  # no sign-in file in its home: nothing happened to look at
        now = time.monotonic()
        with _SIGN_IN_LOCK:
            if pid in _SIGN_IN_SEEN and _SIGN_IN_SEEN[pid] == mark:
                continue
            recent = [t for t in _RECHECKS.get(pid, []) if now - t < RECHECK_WINDOW_S]
            if len(recent) >= RECHECK_MAX:
                _RECHECKS[pid] = recent
                continue
            _RECHECKS[pid] = recent + [now]
        try:
            answer = client.refresh(pid, timeout=RECHECK_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 — it could not look: the refusal stands
            _note("refresh", exc)
            answer = None
        with _SIGN_IN_LOCK:
            # The mark AFTER the re-check: the status command itself may have
            # rewritten the file (Grok renews its key), and that is not news.
            _SIGN_IN_SEEN[pid] = _sign_in_mark(spec, home)
        for st in answer if isinstance(answer, list) else []:
            if (isinstance(st, dict) and str(st.get("profileId") or "") == pid
                    and st.get("status") in ("ready", "active")):
                fixed = True
    return fixed


def _sign_in_refusal(exc: BaseException) -> str | None:
    """The account id of a pick refused because THAT account must sign in,
    ``""`` for "every account is parked" (some may need a sign-in), or None
    for any other refusal."""
    code = str(getattr(exc, "code", "") or "")
    if code == "AUTH_REQUIRED":
        return str(_details(exc).get("profileId") or "") or None
    if code == "ALL_PROFILES_EXHAUSTED":
        return ""
    return None


def lease(ij_provider: str) -> Lease | None:
    """The account to run ``ij_provider``'s CLI as right now, or None (run as
    today: the default login). BLOCKING — call through ``asyncio.to_thread``.

    None ONLY when Iron-Proxy is OFF (disabled / no service), when it has no
    account for this provider (``NO_PROFILE``), or when the picked account is
    not a CLI account. A ``NO_PROFILE`` while the cached snapshot shows this
    provider's accounts all turned off is refused in words (v1.515.0). While Iron-Proxy is ON, every other outcome is a
    non-transient ``ProviderError`` in plain words that never fails over to
    another provider (``no_failover``) — all parked (said by kind), an account
    needing sign-in, a refused control token, an Iron-Proxy too old for the
    executor API, one that is starting/down (``IronProxyUnavailable``) — so a
    call never silently runs on the default login."""
    spec = PROVIDERS.get(ij_provider)
    pinned = _pin.current()
    if pinned is not None:
        # v1.368.0: a Build session's ONE account — never the next one, and
        # never another subscription provider's (no spec: grok included).
        if spec is None or spec.ij_provider != pinned.ij_provider:
            raise _other_provider_refused(spec, ij_provider, pinned)
        return _pinned_lease(spec, pinned)
    if spec is None:
        return None
    try:
        client = _client(for_lease=True)
    except Exception as exc:  # noqa: BLE001 — sorted below
        if _is_unavailable(exc):
            raise _unavailable_error(spec, exc) from None
        _note("client", exc)
        raise _unanswered_error(spec, exc) from None
    if client is None:
        return None
    try:
        try:
            answer = client.pick(spec.proxy_provider, lane="cli")
        except Exception as first:  # noqa: BLE001 — sorted by Iron-Proxy's code below
            # v1.703.0: a sign-in made somewhere else is looked for ONCE.
            only = _sign_in_refusal(first)
            if only is None or not signed_in_elsewhere(spec, client, only or None):
                raise
            answer = client.pick(spec.proxy_provider, lane="cli")
    except Exception as exc:  # noqa: BLE001 — sorted by Iron-Proxy's code below
        code = getattr(exc, "code", "")
        if code == "NO_PROFILE":
            if _all_turned_off(spec):
                # v1.515.0 (second review A8): the user turned every account
                # off; this PC's own login may be one of them. Said, not run.
                raise _refusal(spec, ALL_OFF_WORDS.format(label=spec.label)) from None
            return None  # no account for this provider: exactly today's behaviour
        if code == "ALL_PROFILES_EXHAUSTED":
            raise _exhausted_error(spec, exc, client) from None
        if code == "AUTH_REQUIRED":
            if _details(exc).get("profileId"):
                raise _auth_required_error(spec, exc) from None
            # No account named: Iron-Proxy refused OUR token (not an account
            # problem). It is running and may hold accounts — never guess.
            _note("pick", exc)
            raise _refused_error(spec) from None
        _note("pick", exc)
        if code == "INVALID_REQUEST" or getattr(exc, "status", None) == 404:
            # An Iron-Proxy older than the external-executor API (no /iron/pick).
            raise _too_old_error(spec) from None
        if _is_unavailable(exc):
            raise _unavailable_error(spec, exc) from None
        raise _unanswered_error(spec, exc) from None
    return _unshared(spec, client, _lease_of(spec, answer))


def _lease_of(spec: ProviderAccounts, answer: Any) -> Lease | None:
    profile = answer.get("profile") if isinstance(answer, dict) else None
    env = answer.get("env") if isinstance(answer, dict) else None
    if env is None:
        return None  # not a CLI account (an API-key one): Iron Jarvis keeps its own route
    pid = str((profile or {}).get("id") or "").strip() if isinstance(profile, dict) else ""
    env_set = (env or {}).get("set") if isinstance(env, dict) else None
    home = env_set.get(spec.home_var) if isinstance(env_set, dict) else None
    if not pid or not isinstance(home, str) or not home.strip():
        _note("pick", ValueError("an answer with no account home"))
        return None
    ignored = sorted(k for k in env_set if k != spec.home_var)
    if ignored:
        # ONLY the home is applied: anything else (an API key, a base URL) would
        # move a subscription CLI off the account it is meant to run as.
        _note("pick", ValueError("ignored env " + ",".join(ignored)))
    unset_raw = (env or {}).get("unset") if isinstance(env, dict) else None
    return make_lease(
        spec,
        pid,
        str(profile.get("title") or pid),
        home,
        unset_raw if isinstance(unset_raw, list) else [],
    )


def make_lease(
    spec: ProviderAccounts, profile_id: str, title: str, home: str, unset: Any
) -> Lease:
    """The ONE place a lease's environment is decided: only the home is set
    (none for the CLI's own default home — :func:`is_default_home` — whose
    variable is unset instead), and the unset names minus PATH & co."""
    names = tuple(
        k for k in (unset if isinstance(unset, (list, tuple)) else [])
        if isinstance(k, str) and k and k.upper() not in _PROTECTED and k != spec.home_var
    )
    default = is_default_home(spec.home_var, home)
    return Lease(
        profile_id=profile_id,
        title=title,
        provider=spec.proxy_provider,
        env_set={} if default else {spec.home_var: home},
        env_unset=names + ((spec.home_var,) if default else ()),
        ij_provider=spec.ij_provider,
        home_dir=home,
    )


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def rate_limits_body(snapshot: Any) -> dict[str, Any] | None:
    """A vendor's account rate-limit snapshot (Codex's ``RateLimitSnapshot`` as
    ``codex_native.protocol.rate_limit_snapshot`` keeps it) in the shape
    Iron-Proxy reads as ``rateLimits``: ``planType``, ``primary`` /
    ``secondary`` ``{usedPercent, windowDurationMins?, resetsAt?}``,
    ``observedAt``. Unreadable fields are LEFT OUT (never null, never a
    guess); None when nothing is left."""
    if not isinstance(snapshot, dict):
        return None
    out: dict[str, Any] = {}
    plan = snapshot.get("planType")
    if isinstance(plan, str) and plan.strip():
        out["planType"] = plan.strip()
    for key in ("primary", "secondary"):
        win = snapshot.get(key)
        if not isinstance(win, dict):
            continue
        used = win.get("usedPercent")
        if isinstance(used, bool) or not isinstance(used, (int, float)):
            continue
        clean: dict[str, Any] = {"usedPercent": used}
        for field_name in ("windowDurationMins", "resetsAt"):
            value = win.get(field_name)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                clean[field_name] = int(value)
        out[key] = clean
    seen = snapshot.get("observedAt")
    if out and isinstance(seen, (int, float)) and not isinstance(seen, bool):
        out["observedAt"] = int(seen)
    return out or None


def _report_answer(
    lease: Lease | None,
    status: int | None = None,
    headers: dict[str, str] | None = None,
    text: str | None = None,
    rate_limits: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Iron-Proxy's answer to a limit report (``{"parked": bool, "signal"?,
    "state"?}``), or None when it could not be told (off, unreachable, an
    error). ``rate_limits`` rides only when Iron-Proxy advertises
    ``plan-usage``. Never raises. BLOCKING."""
    if lease is None:
        return None
    client = _client()
    if client is None:
        return None
    extra: dict[str, Any] = {}
    body = rate_limits_body(rate_limits)
    if body and _has_feature(client, PLAN_USAGE_FEATURE):
        extra["rate_limits"] = body
    try:
        answer = client.signal(
            lease.profile_id,
            status=status,
            headers=dict(headers) if headers else None,
            text=(text or "")[:4000] or None,
            **extra,
        )
    except Exception as exc:  # noqa: BLE001 — reporting never fails a turn
        _note("signal", exc)
        return None
    if isinstance(answer, dict) and answer.get("parked") is True:
        # v1.703.0: the sign-in file as it is NOW, at the moment this account
        # was set aside — so only a file that changes AFTER this (a sign-in
        # made anywhere) is worth asking the account manager about again
        # (:func:`signed_in_elsewhere`), never the refusal just reported.
        spec = PROVIDERS.get(lease.ij_provider)
        if spec is not None:
            mark = _sign_in_mark(spec, lease.home)
            with _SIGN_IN_LOCK:
                _SIGN_IN_SEEN[lease.profile_id] = mark
    return answer if isinstance(answer, dict) else {"parked": False}


def _report(
    lease: Lease | None,
    status: int | None = None,
    headers: dict[str, str] | None = None,
    text: str | None = None,
    rate_limits: dict[str, Any] | None = None,
) -> bool | None:
    """True = Iron-Proxy PARKED the account, False = it was told and declined,
    None = it could not be told (off, unreachable, an error). Never raises.
    BLOCKING."""
    answer = _report_answer(lease, status, headers, text, rate_limits)
    if answer is None:
        return None
    return answer.get("parked") is True


def report_limit(
    lease: Lease | None,
    status: int | None = None,
    headers: dict[str, str] | None = None,
    text: str | None = None,
    rate_limits: dict[str, Any] | None = None,
) -> bool:
    """Hand Iron-Proxy what a failed attempt saw; True when it PARKED the
    account (its classifier decided). Never raises. BLOCKING."""
    return _report(lease, status, headers, text, rate_limits) is True


def _usage_body(usage: dict[str, Any] | None) -> dict[str, int] | None:
    """Our usage (``input_tokens`` = the TOTAL prompt incl. cache) in Iron-Proxy's
    shape: ``inputTokens`` = the prompt NOT read from cache, ``cacheReadTokens``
    separately."""
    if not isinstance(usage, dict):
        return None

    def num(key: str) -> int:
        value = usage.get(key)
        return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0

    if "input_tokens" not in usage and "output_tokens" not in usage:
        return None
    read = num("cache_read_input_tokens")
    body = {"inputTokens": max(0, num("input_tokens") - read), "outputTokens": num("output_tokens")}
    if read:
        body["cacheReadTokens"] = read
    return body


def report_success(
    lease: Lease | None,
    usage: dict[str, Any] | None = None,
    duration_ms: int | None = None,
    model: str | None = None,
    headers: dict[str, str] | None = None,
    rate_limits: dict[str, Any] | None = None,
) -> None:
    """Tell Iron-Proxy the account served a request. ``headers`` (Claude's
    allow-listed ``anthropic-ratelimit-*`` response headers) and
    ``rate_limits`` (Codex's snapshot) ride only when Iron-Proxy advertises
    ``plan-usage`` — what the vendor said about the account's plan and usage.
    Never raises. BLOCKING.

    Next leaps 46-b: the windows that rode this answer are also handed to
    ``providers.forecast.observe_call`` (in memory, plus one small row when a
    sample is taken): how much of a window this account's tokens take is
    learned from reads that already happened, never from a new one."""
    if lease is None:
        return
    try:
        from ..providers.forecast import observe_call

        observe_call(getattr(lease, "profile_id", ""), usage, headers, rate_limits)
    except Exception as exc:  # noqa: BLE001 — learning never fails a turn
        _note("forecast", exc)
    client = _client()
    if client is None:
        return
    extra: dict[str, Any] = {}
    body = rate_limits_body(rate_limits)
    if (headers or body) and _has_feature(client, PLAN_USAGE_FEATURE):
        if headers:
            extra["headers"] = {str(k).lower(): str(v) for k, v in headers.items()}
        if body:
            extra["rate_limits"] = body
    try:
        client.finished(
            lease.profile_id,
            usage=_usage_body(usage),
            duration_ms=int(duration_ms) if duration_ms is not None else None,
            model=model or None,
            **extra,
        )
    except Exception as exc:  # noqa: BLE001 — reporting never fails a turn
        _note("finished", exc)


async def report_success_async(
    lease: Lease | None,
    usage: dict[str, Any] | None = None,
    duration_ms: int | None = None,
    model: str | None = None,
    headers: dict[str, str] | None = None,
    rate_limits: dict[str, Any] | None = None,
) -> None:
    """:func:`report_success` off the loop."""
    if lease is None:
        return
    try:
        await asyncio.to_thread(report_success, lease, usage, duration_ms, model, headers, rate_limits)
    except Exception as exc:  # noqa: BLE001
        _note("finished", exc)


#: Statuses that mean the PROVIDER is busy, not that one account is limited.
_OVERLOAD_STATUSES = frozenset({500, 502, 503, 504, 529})

# Iron-Proxy's ``detectFromCliOutput`` billing, sign-in and limit words (its
# own regexes): CLI text with none of them is not one account's problem — a
# dropped connection, or words that only say "overloaded" (the provider's).
_ACCOUNT_WORDS = re.compile(
    r"credit balance|insufficient[_ ]quota|billing|payment required|upgrade your plan"
    r"|not (?:logged in|authenticated)|please (?:log ?in|sign in|run .*login)|invalid (?:api key|token)"
    r"|token (?:has )?expired|authentication (?:failed|required)|unauthorized|re-?authenticat"
    r"|(?:usage|rate|weekly|daily|monthly|session|5-hour|five-hour) limit|limit (?:reached|exceeded|hit)"
    r"|you(?:'ve| have) hit your|out of (?:credits|quota)|quota (?:exceeded|exhausted)|too many requests"
    r"|resource_exhausted|429",
    re.IGNORECASE,
)
_SIGNIN_WORDS = re.compile(
    r"not (?:logged in|authenticated)|please (?:log ?in|sign in|run .*login)|invalid (?:api key|token)"
    r"|token (?:has )?expired|authentication (?:failed|required)|unauthorized|re-?authenticat",
    re.IGNORECASE,
)


#: The statuses that are ONE ACCOUNT's problem (a limit, a refused sign-in).
_ACCOUNT_STATUSES = frozenset({401, 403, 429})


def _not_an_account_signal(signal: dict[str, Any]) -> bool:
    """True for a report that must never reach Iron-Proxy — anything that is
    not ONE ACCOUNT's limit or sign-in: an overload status (5xx/529), any
    other status, CLI words with no limit/sign-in/billing word in them (a
    dropped connection, overload-only words) or no words at all."""
    status = signal.get("status")
    if status is not None:
        return status in _OVERLOAD_STATUSES or status not in _ACCOUNT_STATUSES
    text = str(signal.get("text") or "")
    if not text.strip():
        return True
    return not _ACCOUNT_WORDS.search(text)


def _marked(cause: BaseException) -> BaseException:
    """The attempt's own error, marked so the router never moves it to another
    provider (it is an ACCOUNT's limit, and a lease existed)."""
    try:
        cause.no_failover = True  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 — an exception that refuses attributes
        pass
    return cause


def _untold_error(current: Lease, cause: BaseException, signal: dict[str, Any]) -> Exception:
    """The account hit a limit (or a sign-in refusal) and Iron-Proxy could not
    be told: one plain sentence, never another provider."""
    spec = PROVIDERS.get(current.ij_provider)
    label = spec.label if spec else current.ij_provider
    status = signal.get("status")
    signin = status in (401, 403) or bool(_SIGNIN_WORDS.search(str(signal.get("text") or "")))
    what = "was refused (it may need to sign in again)" if signin else "hit a limit"
    retry_after = getattr(cause, "retry_after", None)
    words = (f'The {label} account "{current.title}" in Iron-Proxy {what} and Iron-Proxy could '
             "not be told — try again shortly.")
    if spec is None:
        from ..providers.adapters.base import ProviderError

        err = ProviderError(f"{current.ij_provider}: {words}", retry_after=retry_after, transient=False)
        err.no_failover = True  # type: ignore[attr-defined]
        return err
    return _refusal(spec, words, retry_after if isinstance(retry_after, (int, float)) else None)


async def _final_error(current: Lease, cause: BaseException) -> BaseException:
    """No retry will happen for an account signal: ask Iron-Proxy once more so
    the user gets the BY-KIND sentence (every account parked / needs sign-in);
    when it still offers an account (it declined to park, the cap was hit, it
    picked the same one again), the attempt's own error, marked no_failover."""
    try:
        await asyncio.to_thread(lease, current.ij_provider)
    except Exception as exc:  # noqa: BLE001 — the plain-words sentence
        if getattr(exc, "no_failover", False):
            exc.__cause__ = cause
            return exc
    return _marked(cause)


async def retry_lease(
    current: Lease,
    cause: BaseException,
    signal: dict[str, Any] | None,
    tried: list[str],
    *,
    retry_ok: bool = True,
) -> Lease:
    """After a failed attempt as ``current``: report the limit, and return the
    NEXT account to retry with — or re-raise ``cause``. ``tried`` is the
    call's own list of attempted account ids (the caller starts it empty);
    it counts ATTEMPTS, so the cap holds even if Iron-Proxy misbehaves.

    * not ONE ACCOUNT's limit/sign-in (``signal`` None, an overload, a
      dropped connection, no limit words) -> ``cause`` exactly as before,
      nothing reported;
    * otherwise the error that leaves ALWAYS carries ``no_failover``:
      Iron-Proxy could not be told -> "…hit a limit and Iron-Proxy could not
      be told — try again shortly."; text already streamed -> ``cause``
      marked; Iron-Proxy declined to park, the cap was hit, or it offers an
      account already tried -> one more pick for the BY-KIND sentence, else
      ``cause`` marked; parked -> the next account (returned). Never another
      provider, never the default login."""
    if signal is None or _not_an_account_signal(signal):
        raise cause
    # From here the failure IS an account's limit/sign-in while a lease existed:
    # whatever leaves carries no_failover (a raw 429 would otherwise read
    # transient — retried on the same account, then failed over elsewhere).
    answer = await asyncio.to_thread(_report_answer, current, **signal)
    told = None if answer is None else answer.get("parked") is True
    tried.append(current.profile_id)
    if told is None:
        raise _untold_error(current, cause, signal) from cause
    pinned = _pin.current()
    if pinned is not None:
        # v1.368.0: a Build session's ONE account. Reported, NEVER rotated:
        # no next account, no other provider. Parked -> the facts land on the
        # pin (the turn's account_limit frame) and the words are ours.
        if told:
            spec = PROVIDERS.get(current.ij_provider)
            if spec is not None:
                refusal = _parked_after_call(spec, pinned, current, answer)
                if retry_ok:
                    raise refusal from cause
        raise _marked(cause)
    if not retry_ok:
        raise _marked(cause)  # text already streamed: its own words, no switch
    if not told or len(tried) >= MAX_ATTEMPTS:
        raise await _final_error(current, cause)
    try:
        nxt = await asyncio.to_thread(lease, current.ij_provider)
    except Exception as exc:  # the plain-words sentence, with the attempt behind it
        if getattr(exc, "no_failover", False):
            raise exc from cause
        raise _marked(cause) from exc
    if nxt is None or nxt.profile_id in tried:
        raise await _final_error(current, cause)
    spec = PROVIDERS.get(current.ij_provider)
    if spec is not None and await asyncio.to_thread(_shares_claude_login, spec, nxt.home, current.home):
        # v1.427.4 (a USER BUG): the next account is signed in to the SAME
        # Claude account — it would only meet this limit again, and be parked
        # for it. The next account that is not, or the words that say why.
        nxt = await _past_current_login(spec, current, nxt, cause, answer, tried)
        if nxt.profile_id in tried:
            raise await _final_error(current, cause)
    log.info("iron-proxy: %s account parked; retrying with the next account", current.ij_provider)
    return nxt


async def _past_current_login(spec: ProviderAccounts, current: Lease, nxt: Lease,
                              cause: BaseException, answer: dict[str, Any] | None,
                              tried: list[str]) -> Lease:
    """:func:`_past_shared_login` for a retry: ``current`` just met its limit
    (Iron-Proxy's ``answer`` to the report: its ``signal`` kind and reset) and
    Iron-Proxy offers ``nxt``, signed in to the same Claude account."""
    try:
        client = _client(for_lease=True)
    except Exception as exc:  # noqa: BLE001
        if getattr(exc, "no_failover", False):
            raise exc from cause
        raise _marked(cause) from exc
    if client is None:
        return nxt
    sig = (answer or {}).get("signal") if isinstance((answer or {}).get("signal"), dict) else {}
    kind = _account_kind({"parkedReason": {"kind": str(sig.get("kind") or "")}})
    retry_after = getattr(cause, "retry_after", None)
    try:
        return await asyncio.to_thread(
            _past_shared_login, spec, client, nxt,
            {"title": current.title, "kind": kind if kind in _LOGIN_LIMIT_KINDS else "",
             "until": str(sig.get("resetAt") or "")},
            set(tried), retry_after if isinstance(retry_after, (int, float)) else None,
        )
    except Exception as exc:  # the plain-words sentence, with the attempt behind it
        raise exc from cause
