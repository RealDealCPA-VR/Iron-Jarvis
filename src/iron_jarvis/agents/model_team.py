"""YOUR MODEL TEAM (v1.394.0, the long-jobs plan's Phase 5, decisions 5 and 6).

A TEAM MEMBER is a custom agent (``DynamicAgentRecord``) with one or more
ROLES. Nothing else about it is new: it is pinned to a model like any custom
agent (``provider`` / ``model``), its monthly allowance, its notes, its pause
and its Agents-page card all apply. What being a member adds:

* the planner's list of who can take the work (``roster.roster_block``) gives
  a member's line its MODEL, WHERE it runs (this PC / your network / cloud),
  its COST TYPE (free / your plan / pay per use), its roles and its usage
  (from the CACHED Iron-Proxy snapshot — never a vendor call);
* under Local only a member whose model leaves the network is NOT listed, and
  a request for one is refused in words (:func:`local_only_refusal`);
* in a coding session a member may be a helper on ITS OWN model
  (``harness/helpers.for_member``) — held to it (``providers.hold``), on its
  own account when it names one (:func:`member_pin`), else its provider's
  normal pick. Every other custom agent pinned elsewhere is still refused
  there (the v1.372.0 rule is unchanged for non-members).

The ROLE vocabulary is small and lives HERE (:data:`ROLES`); the dashboard's
twin is ``dashboard/lib/teamRoles.ts``, pinned equal by
``tests/test_model_team_v1394.py``.

**Make a starter team** (:func:`starter_preview` / :func:`create_starter`)
builds the preview from the model catalog the pickers read
(``routes/connections.selectable_models``): every CONNECTED local model as a
ticked row, Claude Code and Codex as UNTICKED rows ("add to the team"), and
pay-per-use APIs only when the user turns that switch on. Nothing is created
before the Create press, and nothing at all when no model is connected.

Every reader here is cheap and never raises (a fact it cannot read is absent,
never a guess): the roster calls it ON the loop inside prompt composition.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import OrderedDict
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Iterable

from ..providers import subscription_clis as _SUBS

log = logging.getLogger(__name__)

#: A keyword default that is not None (None is a real value: "no account",
#: "no group").
_UNSET: Any = object()

# --------------------------------------------------------------------------- #
# the role vocabulary (ONE place; dashboard twin: lib/teamRoles.ts)
# --------------------------------------------------------------------------- #

#: ``(id, label)`` in the order a card lists them. Plain words; the id is what
#: is stored (``DynamicAgentRecord.roles_json``) and what the planner reads.
ROLES: tuple[tuple[str, str], ...] = (
    ("read", "Reading and summarizing"),
    ("code", "Writing code"),
    ("review", "Reviewing a change"),
    ("test", "Running and fixing tests"),
)
ROLE_IDS: tuple[str, ...] = tuple(r[0] for r in ROLES)
ROLE_LABELS: dict[str, str] = dict(ROLES)


def _role_list(raw: Any) -> list[str]:
    """Every entry of a list-ish value, lower-cased and trimmed. Never raises."""
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    out: list[str] = []
    try:
        for item in list(raw):
            text = " ".join(str(item or "").split()).lower()
            if text:
                out.append(text)
    except Exception:  # noqa: BLE001 — a bad list is an empty list
        return []
    return out


def clean_roles(raw: Any) -> list[str]:
    """The known roles in ``raw``, once each, in :data:`ROLES` order."""
    have = set(_role_list(raw))
    return [rid for rid in ROLE_IDS if rid in have]


def unknown_roles(raw: Any) -> list[str]:
    """Entries of ``raw`` that are not roles (for a route's refusal)."""
    out: list[str] = []
    for text in _role_list(raw):
        if text not in ROLE_IDS and text not in out:
            out.append(text)
    return out


def roles_of(record: Any) -> list[str]:
    """A record's stored roles (``roles_json``); garbage reads as none."""
    try:
        data = json.loads(getattr(record, "roles_json", None) or "[]")
    except (TypeError, ValueError):
        return []
    return clean_roles(data) if isinstance(data, list) else []


def is_member(record: Any) -> bool:
    """Is this custom agent on the model team (one or more roles)?"""
    return record is not None and bool(roles_of(record))


def role_words(roles: Iterable[str]) -> str:
    """``read, code`` — the ids, for the planner's one line."""
    return ", ".join(r for r in roles if r in ROLE_IDS)


# --------------------------------------------------------------------------- #
# the facts: place, cost type, usage
# --------------------------------------------------------------------------- #

#: egress.model_place's answers, in the words every surface uses (dashboard
#: twin: ``lib/modelTeam.ts`` PLACE_WORDS).
PLACE_WORDS: dict[str, str] = {"this_pc": "this PC", "network": "your network", "cloud": "cloud"}
#: The three cost types (dashboard twin: ``lib/modelTeam.ts`` COST_WORDS).
#: v1.424.0 (decision D1): defined ONCE in ``providers/billing.py`` — the
#: router's failover filter reads the same answer, so the team's "pay per
#: use" and the failover's are one rule.
from ..providers.billing import (  # noqa: E402 — the one definition
    COST_FREE,
    COST_PAY,
    COST_PLAN,
    COST_WORDS,
)
#: A model id that means "the provider's own default".
_PLACEHOLDER_MODELS = frozenset({"", "subscription", "default", "auto"})
#: The vendor CLI each Iron-Proxy-backed provider is (for its account).
_CLI_LABELS = dict(_SUBS.TEAM_LABELS)


def _manager(platform: Any) -> Any:
    return getattr(platform, "providers", None)


def _config(platform: Any) -> Any:
    return getattr(platform, "config", None)


def _served_cli(provider: str, manager: Any) -> str:
    """The CLI a provider is served by: itself, or (a keyless ``anthropic`` /
    ``openai``) the CLI the manager says serves it; "" otherwise.
    v1.424.0: ``providers/billing.served_cli`` (the one definition)."""
    from ..providers.billing import served_cli

    return served_cli(provider, manager)


def place_of(platform: Any, provider: str, model: str = "") -> str:
    """``this_pc`` / ``network`` / ``cloud`` — :func:`egress.model_place`, the
    local-only lock's own predicate. Never raises (cloud when unsure)."""
    from ..providers.egress import PLACE_CLOUD, model_place

    try:
        return model_place(provider, _manager(platform), _config(platform), model)
    except Exception:  # noqa: BLE001
        return PLACE_CLOUD


def cost_type(platform: Any, provider: str, model: str = "") -> str:
    """``free`` (it stays on this network), ``plan`` (a subscription CLI —
    covered by the user's plan) or ``pay`` (billed per use: an API key, a
    proxy name that goes to a cloud service, a Claude model that draws
    pay-as-you-go usage credits). Never raises (``pay`` when unsure: the
    honest side for money)."""
    # v1.424.0 (decision D1): the ONE definition — the router's failover
    # filter reads the same answer (``providers/billing.billing_kind``).
    from ..providers.billing import billing_kind

    try:
        return billing_kind(provider, _manager(platform), _config(platform), model)
    except Exception:  # noqa: BLE001
        return COST_PAY


def _svc(platform: Any) -> Any:
    return getattr(platform, "iron_proxy", None)


def _window_adjective(mins: Any, kind: Any = "") -> str:
    """``300`` -> "5-hour", ``10080`` -> "7-day" ("" when unknown)."""
    try:
        m = int(mins) if mins is not None and not isinstance(mins, bool) else None
    except (TypeError, ValueError):
        m = None
    if m is None:
        m = {"5h": 300, "7d": 10080, "1d": 1440, "24h": 1440}.get(str(kind or "").lower())
    if not m or m <= 0:
        return ""
    if m % 1440 == 0:
        return f"{m // 1440}-day"
    if m % 60 == 0:
        return f"{m // 60}-hour"
    return f"{m}-minute"


def usage_for(platform: Any, provider: str, account: str = "") -> "dict[str, Any] | None":
    """A plan member's usage, from Iron-Proxy's CACHED snapshot only:
    ``{account, account_name, status, percent?, window?, window_mins?,
    resets_at?}`` — the named ``account`` when one is set, else the account
    Iron-Proxy's normal pick would take now (the first one in its order that
    can serve). None when it is not known (Iron-Proxy off, not read yet, no
    account for the vendor, not a subscription provider). Never a vendor
    call; never raises."""
    try:
        from ..harness import build_accounts as BA

        svc = _svc(platform)
        vendor = BA.vendor_of(platform, provider)
        if not vendor:
            return None
        snap = BA.snapshot(svc)
        if snap is None:
            return None
        rows = BA.vendor_rows(snap, vendor)
        row = None
        if account:
            row = next((r for r in rows if r.get("id") == account), None)
            if row is None:
                return None
        else:
            row = next((r for r in rows if r.get("status") in (BA.READY, BA.USAGE)), None)
            if row is None:
                return None
        out: dict[str, Any] = {
            "account": str(row.get("id") or ""),
            "account_name": str(row.get("name") or ""),
            "status": str(row.get("status") or ""),
        }
        usage = row.get("usage") if isinstance(row.get("usage"), dict) else None
        if usage and isinstance(usage.get("percent"), int):
            out["percent"] = usage["percent"]
            out["window"] = str(usage.get("window") or "")
            out["window_mins"] = usage.get("window_mins")
            out["resets_at"] = usage.get("resets_at")
        elif row.get("status") == BA.LIMIT:
            out["resets_at"] = row.get("resets_at")
        return out
    except Exception:  # noqa: BLE001 — usage is a bonus, never a liability
        log.debug("model team usage read failed", exc_info=True)
        return None


def usage_words(cost: str, usage: "dict[str, Any] | None") -> str:
    """The planner's (and the API's) one phrase for a member's usage: only a
    plan member has a window; never "0%" for an unknown."""
    if cost != COST_PLAN:
        return ""
    if not usage:
        return "usage not known yet"
    status = usage.get("status")
    if status == "limit":
        return "at its usage limit"
    if status == "needs_sign_in":
        return "needs sign-in"
    pct = usage.get("percent")
    if isinstance(pct, int):
        adj = _window_adjective(usage.get("window_mins"))
        return f"{pct}% of its {adj} window used" if adj else f"{pct}% used"
    return "usage not known yet"


def model_words(platform: Any, provider: str, model: str) -> str:
    """The model's name for the planner: its id, or — for a provider's own
    default — the provider's name ("Claude Code", "Codex", a node's label)."""
    from ..providers.egress import friendly_name

    p = (provider or "").strip()
    m = (model or "").strip()
    if m and m.lower() not in _PLACEHOLDER_MODELS:
        return m[:48]
    if p in _CLI_LABELS:
        return _CLI_LABELS[p]
    try:
        return friendly_name(p, _manager(platform)) or p
    except Exception:  # noqa: BLE001
        return p


def member_facts(platform: Any, record: Any) -> "dict[str, Any] | None":
    """What a member IS, for the planner and the Settings list: ``{roles,
    provider, model, place, cost, account, usage}`` (``provider`` "" = it runs
    on whoever hands it work's model). None for a non-member. Never raises."""
    roles = roles_of(record)
    if not roles:
        return None
    provider = str(getattr(record, "provider", "") or "").strip()
    model = str(getattr(record, "model", "") or "").strip()
    account = str(getattr(record, "account", "") or "").strip()
    facts: dict[str, Any] = {
        "roles": roles,
        "provider": provider,
        "model": model,
        "account": account,
        "place": "",
        "cost": "",
        "usage": None,
    }
    if not provider:
        return facts
    from ..providers.egress import peer_gone_name

    if peer_gone_name(provider, _manager(platform)):
        # Next leaps 42-a review round 7: its model is one a paired computer
        # no longer shares. The readers below would say "cloud" and "billed
        # per use", which is untrue: neither is known now, so neither is said
        # (its state reads "unavailable", ``harness/team.member_state``).
        return facts
    facts["place"] = place_of(platform, provider, model)
    facts["cost"] = cost_type(platform, provider, model)
    if facts["cost"] == COST_PLAN:
        # v1.394.0 review: the usage of the account it WOULD run on from here
        # (``member_account`` with this context's pin: in a coding session the
        # session's own account for the same vendor, or one of its group) —
        # not the first free account's, which it may never touch.
        on = account
        if not on:
            try:
                from ..iron_proxy.pin import current

                pin, _why = member_account(platform, record, current(), coding=False)
                on = str(getattr(pin, "profile_id", "") or "") if pin is not None else ""
            except Exception:  # noqa: BLE001
                on = ""
        facts["usage"] = usage_for(platform, provider, on)
    return facts


def facts_words(platform: Any, facts: dict[str, Any]) -> str:
    """``glm-5.3-flash, this PC, free; roles: read, code`` — the planner's
    bracket for one member. Never clamped by the roster (these are what the
    planner chooses by)."""
    parts: list[str] = []
    provider = str(facts.get("provider") or "")
    if provider:
        parts.append(model_words(platform, provider, str(facts.get("model") or "")))
        place = PLACE_WORDS.get(str(facts.get("place") or ""), "")
        if place:
            parts.append(place)
        cost = str(facts.get("cost") or "")
        if cost in COST_WORDS:
            parts.append(COST_WORDS[cost])
        used = usage_words(cost, facts.get("usage"))
        if used:
            parts.append(used)
    else:
        parts.append("the model of whoever hands it work")
    roles = role_words(facts.get("roles") or [])
    return ", ".join(parts) + (f"; roles: {roles}" if roles else "")


def leaves_network(platform: Any, record: Any) -> bool:
    """Does this custom agent's OWN model leave the user's network? False for
    an agent with no pinned provider (it runs on its caller's model, which a
    Local only turn already keeps local). Never raises (True when unsure)."""
    provider = str(getattr(record, "provider", "") or "").strip()
    if not provider:
        return False
    from ..providers.egress import stays_on_this_network

    try:
        return not stays_on_this_network(
            provider, _manager(platform), _config(platform),
            str(getattr(record, "model", "") or ""),
        )
    except Exception:  # noqa: BLE001 — fail closed
        return True


def peer_gone_refusal(platform: Any, record: Any, name: str, *,
                      tail: str = " Hand it to another team member, or do it yourself.") -> str:
    """The sentence a member is refused with when its OWN model is one a
    paired computer no longer shares (``egress.peer_gone_name``): "'Coder'
    runs on qwen3-coder on desk, and desk no longer shares its models with
    this computer. Hand it to another team member, or do it yourself."; ""
    otherwise. Asked FIRST wherever a member's cost or place would be put
    into words (42-a review rounds 6 and 7): those readers say "cloud" and
    "billed per use" for such a model, which is untrue. Never raises."""
    try:
        from ..providers import egress
        from ..providers.failure_words import PEER_GONE_REASON

        provider = str(getattr(record, "provider", "") or "").strip()
        computer = egress.peer_gone_name(provider, _manager(platform)) if provider else ""
        if not computer:
            return ""
        who = str(name or getattr(record, "name", "") or "that agent")
        words = model_words(platform, provider, str(getattr(record, "model", "") or ""))
        on = computer if words == computer else f"{words} on {computer}"
        return f"'{who}' runs on {on}, and {computer} {PEER_GONE_REASON}." + tail
    except Exception:  # noqa: BLE001 — judged by the rules after it
        return ""


def local_only_refusal(platform: Any, record: Any, name: str) -> str:
    """The sentence a Local only turn or run refuses a helper with when its
    own model leaves the network; "" when it does not. Before any session
    exists — the router would refuse its first call anyway, but a run that
    starts and dies is worse than one plain sentence."""
    if record is None or not leaves_network(platform, record):
        return ""
    who = str(name or getattr(record, "name", "") or "that agent")
    provider = str(getattr(record, "provider", "") or "")
    model = str(getattr(record, "model", "") or "")
    # Next leaps 42-a review round 6: its model is a paired computer's that
    # no longer shares it. That, not Local only, is why: said so, by the
    # computer's name. Still a refusal: nothing is started.
    gone = peer_gone_refusal(platform, record, who)
    if gone:
        return gone
    return (
        f"'{who}' runs on {model_words(platform, provider, model)}, which is not on this PC "
        "or your network, and this work is Local only — nothing leaves your network. "
        "Hand it to a team member that runs locally, or do it yourself."
    )


def member_pin(platform: Any, record: Any) -> Any:
    """The Iron-Proxy :class:`~iron_jarvis.iron_proxy.pin.AccountPin` of a
    member's OWN ``account`` when it names one (that account or a plain
    refusal at lease — never another), else None. Never raises. Which account
    a member with none runs on is :func:`member_account`'s rule."""
    account = str(getattr(record, "account", "") or "").strip()
    if not account:
        return None
    try:
        from ..harness import build_accounts as BA
        from ..iron_proxy.pin import AccountPin

        row = BA.find(_svc(platform), account)
        if row is not None:
            return AccountPin(profile_id=account, ij_provider=row["provider"], title=row["name"])
        vendor = BA.vendor_of(platform, str(getattr(record, "provider", "") or ""))
        if vendor:
            return AccountPin(profile_id=account, ij_provider=BA.VENDORS[vendor]["provider"])
    except Exception:  # noqa: BLE001 — no pin is the caller's to refuse at lease
        log.debug("model team member pin failed", exc_info=True)
    return None


def _group_words(name: str) -> str:
    return f"'{name}'"


def _caller_group(platform: Any, caller: Any, group: Any) -> "tuple[str, list[str]] | None":
    """The account GROUP the calling work is in: ``group`` when the caller
    passed one (v1.395.0 review: :func:`work_group` — the caller's account's
    group, else the group the work's earlier pieces ran in), else the group of
    the caller's pin. Never raises."""
    if group is not _UNSET:
        return group
    if caller is None:
        return None
    try:
        from ..harness import build_accounts as BA

        groups = getattr(_config(platform), "account_groups", None) or {}
        return BA.group_of(groups, str(getattr(caller, "profile_id", "") or ""))
    except Exception:  # noqa: BLE001
        return None


def _other_group(platform: Any, record: Any, own: Any, caller: Any, group: Any = _UNSET) -> str:
    """v1.394.0 review (decision 4: work and personal accounts never mix):
    the sentence when a member's OWN account sits in ANOTHER account group
    than the account the calling work runs on; "" otherwise — including when
    either account is in no group (the user made no statement about it).
    ``group`` (v1.395.0 review): the work's group when the caller worked it
    out (:func:`work_group`); else the caller's pin's. Never raises."""
    if own is None:
        return ""
    try:
        from ..harness import build_accounts as BA

        groups = getattr(_config(platform), "account_groups", None) or {}
        mine = BA.group_of(groups, str(getattr(own, "profile_id", "") or ""))
        theirs = _caller_group(platform, caller, group)
        if mine is None or theirs is None or mine[0] == theirs[0]:
            return ""
        who = str(getattr(record, "name", "") or "This member")
        title = str(getattr(own, "title", "") or "")
        acct = f"“{title}”" if title else "an account of its own"
        return (
            f"'{who}' runs on {acct}, which is in your {_group_words(mine[0])} account group, "
            f"and this work runs on an account of your {_group_words(theirs[0])} group — work never "
            "moves between groups. Set its account to “No account of its own” in Settings › "
            f"Model team (it then takes an account of the {_group_words(theirs[0])} group), or "
            "change your groups in Settings › Connections."
        )
    except Exception:  # noqa: BLE001 — unsure: no refusal (its own account, as set)
        return ""


def member_account(platform: Any, record: Any, caller: Any = None, *,
                   coding: bool = False, group: Any = _UNSET,
                   recent: Any = None) -> "tuple[Any, str]":
    """``(AccountPin | None, refusal)`` — the account a member's run leases
    (v1.394.0 review; decision 4 + decision 5 + v1.393.0's groups):

    1. its OWN ``account`` when it names one (:func:`member_pin`) — refused
       in words when that account sits in ANOTHER account group than
       ``caller``'s (both grouped: work and personal never mix);
    2. not a subscription model (a local model, an API key): no account;
    3. ``caller`` (the session's / the calling run's pin) is of the SAME
       vendor: THAT pin object — the session's own account (a helper's limit
       is the session's limit; v1.372.0's rule for every helper);
    4. ``caller`` sits in one of the user's ACCOUNT GROUPS: an account of the
       member's vendor IN THAT GROUP (usable now first, else the first one on,
       Iron-Proxy's order) — none in the group = ``refusal`` in words: work
       never moves to an account outside a group the user made;
    5. otherwise: the vendor's first usable account (below
       ``build_accounts.TAKEOVER_MAX_PERCENT`` of every window), else its
       Default — PINNED (a coding session never runs "first free, rotating":
       ``routes/build.turn_account``).

    v1.395.0 review: step 5 holds for an UNPINNED caller too (an objective,
    an agent run, a queued task, a schedule fire). Before, such a run took
    Iron-Proxy's normal pick — the FIRST ready account in its order, whatever
    its usage (Iron-Proxy parks an account only at its limit) — so a member
    could start new work on an account at 99%, against decision 8's floor,
    and an unpinned run rotated between accounts. The account the doors check
    the floor against (:func:`named_account`) is now the account it runs on.

    ``coding`` no longer changes the answer (kept for its callers).
    ``recent`` (v1.395.0 review: ``_Placements.recent``) counts the pieces
    just placed on an account toward its usage when step 5 asks which account
    is usable now — a burst never piles onto the first one.

    ``group`` (v1.395.0 review): the account group the WORK is in
    (:func:`work_group` — the caller's account's, else the group the work's
    earlier pieces ran in); not given = the caller's pin's group. Steps 1 and
    4 read it: work never moves between groups.

    Cached reads only; never a call; never raises (no pin on an error)."""
    own = member_pin(platform, record)
    if own is not None:
        why = _other_group(platform, record, own, caller, group)
        return (None, why) if why else (own, "")
    try:
        from ..harness import build_accounts as BA
        from ..iron_proxy.pin import AccountPin

        vendor = BA.vendor_of(platform, str(getattr(record, "provider", "") or ""))
        if not vendor:
            return None, ""
        provider = BA.VENDORS[vendor]["provider"]
        if caller is not None and str(getattr(caller, "ij_provider", "") or "") == provider:
            return caller, ""
        svc = _svc(platform)
        snap = BA.snapshot(svc)
        if snap is None:
            return None, ""
        every = BA.vendor_rows(snap, vendor, include_off=True)
        states = snap[1]
        found = _caller_group(platform, caller, group)
        if found is not None:
            gname, ids = found
            every = [r for r in every if r["id"] in ids]
            if not every:
                who = str(getattr(record, "name", "") or "This member")
                label = BA.VENDORS[vendor]["label"]
                return None, (
                    f"'{who}' runs on {label}, and this work is in your "
                    f"{_group_words(gname)} account group, which has no {label} account — add one "
                    "to the group in Settings › Connections, or set the member's own account in "
                    "Settings › Model team."
                )
        if not every:
            return None, ""
        on = [r for r in every if r.get("status") != BA.OFF]

        def usable(r: dict) -> bool:
            st = states.get(r["id"])
            if not BA.usable_now(r, st):
                return False
            peak = BA.peak_percent(st)
            if recent is None or peak is None:
                return True
            return float(peak) + PIECE_PERCENT * int(recent(r["id"]) or 0) < BA.TAKEOVER_MAX_PERCENT

        row = next((r for r in on if usable(r)), None)
        if row is None:
            # Nothing usable now: the Default (or the first one on) — its
            # lease then says why in words (a limit, a sign-in), never moves.
            row = next((r for r in on if r.get("default")), on[0] if on else every[0])
        return AccountPin(profile_id=row["id"], ij_provider=row["provider"], title=row["name"]), ""
    except Exception:  # noqa: BLE001 — no pin (a lease refuses honestly, never moves)
        log.debug("model team member account failed", exc_info=True)
        return None, ""


def has_own_account(record: Any) -> bool:
    """v1.424.0 (D6): does this custom agent name an Iron-Proxy account of
    its own (``DynamicAgentRecord.account``) — a team member or not?"""
    return record is not None and bool(str(getattr(record, "account", "") or "").strip())


def account_refusal(platform: Any, record: Any) -> str:
    """The sentence a door refuses a member with, BEFORE any session exists,
    when the account it would run on (:func:`member_account`, from the pin of
    the context it is called in) cannot be one the user's groups allow; ""
    otherwise. Never raises.

    v1.424.0 (D6): a custom agent that is NOT a team member but names an
    account of its own is checked too — its runs use that account now."""
    if not (runs_elsewhere(record) or has_own_account(record)):
        return ""
    try:
        from ..iron_proxy.pin import current

        return member_account(platform, record, current(), coding=False)[1]
    except Exception:  # noqa: BLE001
        return ""


def runs_elsewhere(record: Any) -> bool:
    """A member with a model of its own (a pinned provider) — the members a
    coding session may run on THEIR model instead of the session's."""
    return is_member(record) and bool(str(getattr(record, "provider", "") or "").strip())


def team_members(platform: Any) -> list[Any]:
    """Every custom agent with one or more roles, by name. Never raises."""
    registry = getattr(platform, "agents_registry", None)
    if registry is None:
        return []
    try:
        return [r for r in registry.list() if is_member(r)]
    except Exception:  # noqa: BLE001
        return []


# --------------------------------------------------------------------------- #
# the hold a member's run is created under (both doors, both contexts)
# --------------------------------------------------------------------------- #



#: v1.394.0 review: True inside a MEMBER's run that :class:`member_scope`
#: held (outside a coding session). That hold is the member's OWN — a teammate
#: the member consults or hands work to steps out of it (it runs as it would
#: for any caller); a coding session's hold is never lifted.
MEMBER_RUN: ContextVar[bool] = ContextVar("ij_member_run", default=False)


class member_scope:  # noqa: N801 — a context manager read like a function
    """The context a run TASK is created in (or a consult is asked in),
    outside a coding session (a mission, a plain agent run):

    * a MEMBER with a model of its own: its model HELD (``providers.hold`` —
      no fallback, no failover, no capability reroute) and the account
      :func:`member_account` names (its own; else the caller's when of its
      vendor; else none — its provider's normal pick);
    * v1.394.0 review: anyone else, INSIDE a member's run (:data:`MEMBER_RUN`):
      out of that member's hold, and off its account pin unless the pin is of
      the target's vendor (``provider``: the target's own, or the provider it
      inherits) — before, a member's teammate on another model was refused
      by the member's hold, in a coding session's words;
    * otherwise nothing. Inside a coding session ``harness.helpers.pinned``
      does this with the session's other rules."""

    def __init__(self, platform: Any, record: Any, provider: str = "", *, pin: Any = _UNSET) -> None:
        self.on = runs_elsewhere(record)
        self.provider = str(getattr(record, "provider", "") or "").strip()
        self.model = pinned_model(platform, record) if self.on else ""
        #: v1.395.0: the hold's refusal names the MEMBER, not a Build session.
        self.who = f"member:{getattr(record, 'name', '')}" if self.on else ""
        from ..iron_proxy.pin import current

        self.pin = None
        self.lift = False
        self.drop_pin = False
        #: v1.424.0 (D6): a custom agent that is NOT on the model team but
        #: names an account of its own runs on THAT account (the pin only —
        #: no model hold: a pin on the agent's explicit provider already keeps
        #: the router from moving it, ``router._account_held``). Before, the
        #: account a non-member stored was never read: its runs took
        #: Iron-Proxy's first free account.
        self.own = False
        if self.on:
            # v1.395.0: the account the TEAM ROUTER chose for a role's piece
            # (``RolePick.pin``) when it chose one; else ``member_account``'s.
            self.pin = pin if pin is not _UNSET else member_account(platform, record, current(), coding=False)[0]
        elif has_own_account(record) and (
            member_account(platform, record, current(), coding=False)[0] or member_pin(platform, record)
        ) is not None:
            self.own = True
            # Its own account (``member_account`` step 1, the group rule
            # included — the doors refused a conflict before any session); a
            # pin the group rule withheld is still its OWN account, never
            # none: nothing may run on an account the user did not choose.
            self.pin = member_account(platform, record, current(), coding=False)[0] or member_pin(platform, record)
            # Inside a member's run: out of that member's hold too.
            self.lift = MEMBER_RUN.get()
        elif MEMBER_RUN.get():
            self.lift = True
            pin = current()
            if pin is not None:
                try:
                    from ..harness import build_accounts as BA

                    vendor = BA.vendor_of(platform, str(provider or "").strip())
                    keep = bool(vendor) and BA.VENDORS[vendor]["provider"] == getattr(pin, "ij_provider", "")
                except Exception:  # noqa: BLE001 — unsure: no pin (a lease never moves)
                    keep = False
                self.drop_pin = not keep
        self._hold = None
        self._pin = None
        self._flag = None

    def __enter__(self) -> "member_scope":
        if not (self.on or self.lift or self.own):
            return self
        from ..iron_proxy.pin import set_pin
        from ..providers.hold import set_hold

        if self.on:
            self._pin = set_pin(self.pin)
            self._hold = set_hold(self.provider, self.model, self.who)
            self._flag = MEMBER_RUN.set(True)
        elif self.own and not self.lift:
            self._pin = set_pin(self.pin)
        else:
            if self.own:
                self._pin = set_pin(self.pin)
            elif self.drop_pin:
                self._pin = set_pin(None)
            from ..providers.hold import PROVIDER_HOLD

            self._hold = PROVIDER_HOLD.set(None)
            self._flag = MEMBER_RUN.set(False)
        return self

    def __exit__(self, *exc: Any) -> None:
        if not (self.on or self.lift or self.own):
            return
        from ..iron_proxy.pin import reset_pin
        from ..providers.hold import reset_hold

        if self._flag is not None:
            try:
                MEMBER_RUN.reset(self._flag)
            except (ValueError, LookupError):
                MEMBER_RUN.set(False)
        if self._hold is not None:
            reset_hold(self._hold)
        if self._pin is not None:
            reset_pin(self._pin)


async def run_as_member(platform: Any, record: Any, make: Any, *, scope: str = "", pin: Any = _UNSET) -> Any:
    """Await a member's run INSIDE :class:`member_scope`, entered in the
    run's own task (v1.395.0, the Phase 5 review's open item): an ASSIGNMENT
    and a SCHEDULE FIRE start a run that may be parked by the session
    governor and promoted later in a fresh context — a scope entered around
    the task's creation would be gone by then. Entered here, the member's
    model is held (no fallback, no failover) and its account pinned for the
    whole run, whenever it starts. A non-member's run is awaited as it is.

    ``make`` builds the run's coroutine INSIDE the scope (a zero-argument
    callable), so a run the governor refuses before it starts leaves no
    never-awaited coroutine behind.

    v1.395.0 review: ``scope`` — the work a task an AGENT queued belongs to
    (its session): the account is worked out in that work's account group
    (:func:`work_group`), as at the doors; never across groups.

    Next leaps 46-b: ``pin`` — the account the dispatcher's look ahead moved a
    member's queued task to (another account of the same group with room);
    not given = the rules above."""
    if pin is not _UNSET and pin is not None and runs_elsewhere(record):
        with member_scope(platform, record, pin=pin):
            return await make()
    if scope and runs_elsewhere(record):
        import asyncio

        pin = await asyncio.to_thread(_queued_pin, platform, record, scope)
        with member_scope(platform, record, pin=pin):
            return await make()
    with member_scope(platform, record):
        return await make()


def _queued_pin(platform: Any, record: Any, scope: str) -> Any:
    """The account a queued member's run takes in ``scope``'s account group
    (None: no account, or one the group cannot give — the lease then says
    why). BLOCKING; never raises."""
    try:
        from ..iron_proxy.pin import current

        caller = current()
        group = work_group(platform, caller, scope)
        return member_account(platform, record, caller, group=group, recent=_placements(platform).recent)[0]
    except Exception:  # noqa: BLE001
        return None


def queued_refusal(platform: Any, record: Any, *, provider: str = "", model: str = "",
                   local_only: bool = False, by_model: bool = False, scope: str = "") -> str:
    """The sentence a QUEUED or SCHEDULED piece of work for a member is held
    or refused with BEFORE any session row exists (v1.395.0 — the doors'
    rules, at the doors that start work by themselves): its account must be
    one the user's groups allow (:func:`account_refusal`); Local only work
    never starts a member whose model leaves the network; and a task that
    names ANOTHER provider or model than the member runs on is said, never
    silently swapped (a member runs on its own model). "" when it may run.
    Never raises.

    v1.395.0 review: and decision 8's floor — the account it would run on
    (:func:`member_account`, pinned) at or past 95% of a window, or at its
    limit, is said (the dispatcher HOLDS the task and starts it once the
    numbers drop; a schedule's fire is refused in words); and a task a MODEL
    queued (``by_model`` — ``assign_work``) for a pay-per-use member is under
    the pay-per-use limit (:func:`pay_refusal`). ``scope`` — the work an
    agent's task belongs to (its session): the account stays in that work's
    account group (:func:`work_group`). BLOCKING."""
    if not runs_elsewhere(record):
        return ""
    name = str(getattr(record, "name", "") or "")
    if local_only:
        lo = local_only_refusal(platform, record, name)
        if lo:
            return lo
    own_provider = str(getattr(record, "provider", "") or "").strip()
    asked_provider = str(provider or "").strip()
    asked_model = str(model or "").strip()
    own_model = pinned_model(platform, record)
    if (asked_provider and asked_provider != own_provider) or (
            asked_model and own_model and asked_model != own_model):
        asked = "/".join(p for p in (asked_provider, asked_model) if p)
        return (
            f"'{name}' is on your model team and runs on its own model "
            f"({model_words(platform, own_provider, own_model)}), but this task names {asked}. "
            "Remove the task's model, or change the member's model in Settings › Model team."
        )
    if by_model:
        pay = pay_refusal(platform, record)
        if pay:
            return pay
    why = account_refusal(platform, record)
    if why:
        return why
    try:
        from ..iron_proxy.pin import current

        caller = current()
        group = work_group(platform, caller, scope) if scope else _UNSET
        pin, why = member_account(platform, record, caller, group=group, recent=_placements(platform).recent)
        if why:
            return why
        return floor_refusal(platform, record, pin)
    except Exception:  # noqa: BLE001 — unsure: the lease decides
        return ""


# --------------------------------------------------------------------------- #
# the planner's team list in a coding session
# --------------------------------------------------------------------------- #

TEAM_HEADER = "# Your model team"
TEAM_LEAD = (
    "Helpers you can start by name. Each one works on ITS OWN model, named here — "
    "not this session's — so hand a piece to the member whose roles fit it "
    "(read = reading and summarizing, code = writing code, review = reviewing a change, "
    "test = running and fixing tests). Free and local members cost nothing; "
    "a member near its usage limit should get less. Or ask for a ROLE instead of a "
    "name — role:read, role:code, role:review or role:test as the helper's type — and "
    "Iron Jarvis picks the member: a local one first when its record for that role is "
    "good, and no cloud account near its usage limit gets new work."
)


#: v1.400.0 (TEAM-FIRST, ``Config.team_first``, OFF by default): the user's
#: own decision to save the planner's usage. The 2026-10-26 live benchmark's
#: planner was SHOWN the team and handed it nothing in 36 runs: every word
#: above only PERMITS handing work out. With the setting on, the team section
#: ends with this instruction (:func:`team_first_words`), in the planner's own
#: terms ("role:<id>", as :data:`TEAM_LEAD` names them), naming only the roles
#: the listed members hold — a role nobody holds would be refused when asked.
TEAM_FIRST_LEAD = "Work as a team: the user wants to save this model's usage."
#: v1.400.0 review: the lead for a planner whose model STAYS ON THE USER'S
#: NETWORK (``egress.stays_on_this_network``: the user's own model server, a
#: fleet node, the demo model). Its use costs nothing per call and its team
#: may be the same model, so "save this model's usage" would be untrue and
#: would send work onto the members that DO cost; the rest of the instruction
#: is the same.
TEAM_FIRST_LOCAL_LEAD = "Work as a team: the user wants the team to take its share of this work."
#: What each role takes, in the order the instruction lists them.
TEAM_FIRST_PIECES: tuple[tuple[str, str], ...] = (
    ("read", "reading and summarizing files (role:read)"),
    ("test", "running tests and fixing what they find (role:test)"),
    ("code", "first drafts of separate parts (role:code)"),
    ("review", "reviewing a change (role:review)"),
)
TEAM_FIRST_TAIL = (
    "Start several helpers in one message when their pieces do not depend on each other. "
    "Keep the plan, the hard decisions and the final check yourself, and check what a helper "
    "hands back."
)
#: v1.621.0: what a planner ON THE USER'S NETWORK is told about reviews when
#: every member holding the Review role is a model that LEAVES the network.
#: Iron Jarvis hands that reviewer the plan and the finished change itself,
#: each as one short call (``harness/plan_read``, ``harness/change_read``); a
#: review the planner starts on its own is a whole helper run on the paid
#: model (measured 2026-11-29: 139,000 tokens against 25,000 for both reads).
#: So "reviewing a change (role:review)" is left out of its pieces and this
#: sentence stands in its place.
TEAM_FIRST_REVIEWS_ITSELF = (
    "Iron Jarvis itself hands your plan and your finished change to the team's reviewer: do not "
    "start a review yourself."
)
#: The one sentence a helper tool's description LEADS with when team-first is
#: on and the turn shows a team; ``{how}`` is that tool's own argument words
#: (:func:`team_first_tool_sentence`).
TEAM_FIRST_TOOL = "Your model team is listed under 'Your model team': for a piece that fits a role, {how}."


def _and_list(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _or_list(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " or " + items[-1]


def team_first_on(platform: Any) -> bool:
    """Is team-first switched on (``Config.team_first``, read LIVE)? Only a
    real True counts; anything unreadable is off. Never raises."""
    try:
        return getattr(getattr(platform, "config", None), "team_first", False) is True
    except Exception:  # noqa: BLE001 — unreadable: off
        return False


def team_first_words(roles: Iterable[str], *, planner_local: bool = False,
                     jarvis_reviews: bool = False) -> str:
    """The team-first instruction for a team whose listed members hold
    ``roles`` ("" when they hold none). ``planner_local``: the planner's model
    stays on the user's network, so the reason is :data:`TEAM_FIRST_LOCAL_LEAD`
    (v1.400.0 review). ``jarvis_reviews`` (v1.621.0): the reviews are Iron
    Jarvis's own short calls (:data:`TEAM_FIRST_REVIEWS_ITSELF`), so the
    planner is not told to hand a review out; with no other piece to hand
    out, that sentence is the whole instruction."""
    held = set(roles)
    if jarvis_reviews:
        held.discard("review")
    pieces = [words for rid, words in TEAM_FIRST_PIECES if rid in held]
    if not pieces:
        return TEAM_FIRST_REVIEWS_ITSELF if jarvis_reviews else ""
    lead = TEAM_FIRST_LOCAL_LEAD if planner_local else TEAM_FIRST_LEAD
    words = (f"{lead} Hand pieces to the team by role: {_and_list(pieces)}. "
             + TEAM_FIRST_TAIL)
    return f"{words} {TEAM_FIRST_REVIEWS_ITSELF}" if jarvis_reviews else words


def team_first_tool_sentence(input_schema: Any, roles: Iterable[str]) -> str:
    """The sentence a helper tool's description leads with, in THAT tool's
    argument words: ``role`` (Jarvis's own ``delegate`` / ``spawn_agent``),
    else ``subagent_type`` (Claude Code's ``Agent``) or ``agent_type``
    (Codex's ``spawn_agent``) given ``role:<id>``. Only the roles the listed
    members hold; "" for a tool that takes none of them. Never raises."""
    try:
        props = (input_schema or {}).get("properties") or {}
    except Exception:  # noqa: BLE001
        return ""
    held = [rid for rid in ROLE_IDS if rid in set(roles)]
    if not held or not isinstance(props, dict):
        return ""
    if "role" in props:
        how = "set role to " + _or_list(held)
    else:
        key = next((k for k in ("subagent_type", "agent_type") if k in props), "")
        if not key:
            return ""
        how = f"give {key} " + _or_list([f"role:{rid}" for rid in held])
    return TEAM_FIRST_TOOL.format(how=how)


def team_section(platform: Any, *, limit: int = 10, team_first: bool = False,
                 planner_local: bool = False) -> tuple[str, tuple[str, ...]]:
    """``(section, roles)`` for a coding session's prompt: :func:`team_block`'s
    text and — with ``team_first`` and a team shown — the team-first
    instruction after the member lines, and the roles the LISTED members hold
    (the helper tool's sentence names those). ``("", ())`` with no team;
    ``(team_block, ())`` with team-first off, so the prompt is byte-identical
    to v1.399.4. ``planner_local``: the planner's own model stays on the
    user's network (:func:`team_first_words`). BLOCKING (cached reads): the
    lanes call it off the loop, and their ``except`` keeps a failure from
    breaking a turn."""
    names = {f"custom:{r.name}": r for r in team_members(platform)}
    if not names:
        return "", ()
    from .roster import roster_block

    block = roster_block(platform, limit=limit, only=list(names))
    if not block:
        return "", ()
    lines = block.split("\n")
    # The roster's own header is replaced by the team's (same lines below).
    body = [ln for ln in lines[1:] if ln.startswith("- ")]
    if not body:
        return "", ()
    text = "\n".join([TEAM_HEADER, TEAM_LEAD, *body])
    if not team_first:
        return text, ()
    held: set[str] = set()
    # v1.400.0 review: a member's NAME may hold a space ("My Reviewer" — the
    # registry and POST /agents take it), so a line is matched to the name it
    # STARTS with, the longest first; cutting at the first space lost such a
    # member's roles, and a team of them got no instruction at all.
    keys = sorted(names, key=len, reverse=True)
    reviewers: list[Any] = []
    for ln in body:
        rest = ln[2:]
        key = next((k for k in keys if rest == k or rest.startswith(k + " ")), None)
        if key is not None:
            held.update(roles_of(names[key]))
            if "review" in roles_of(names[key]):
                reviewers.append(names[key])
    roles = tuple(rid for rid in ROLE_IDS if rid in held)
    # v1.621.0: a planner on this network whose every listed reviewer leaves
    # it is not told to start reviews (see TEAM_FIRST_REVIEWS_ITSELF). The
    # roles handed back are unchanged: only the words differ.
    jarvis_reviews = bool(planner_local and reviewers
                          and all(leaves_network(platform, r) for r in reviewers))
    words = team_first_words(roles, planner_local=planner_local, jarvis_reviews=jarvis_reviews)
    if not words:
        return text, ()
    return text + "\n\n" + words, roles


def team_block(platform: Any, *, limit: int = 10, team_first: bool = False) -> str:
    """The team section of a coding session's prompt: the roster's member
    lines only ("" when there are none, so every other turn's prompt is
    byte-identical). Under Local only a member whose model leaves the
    network is not listed (``roster_block`` does the filtering). With
    ``team_first`` (v1.400.0) the team-first instruction follows the member
    lines (:func:`team_section`)."""
    return team_section(platform, limit=limit, team_first=team_first)[0]


# --------------------------------------------------------------------------- #
# Make a starter team
# --------------------------------------------------------------------------- #

GROUP_LOCAL, GROUP_PLAN, GROUP_PAY = "local", "subscription", "paid"

#: The roles a starter row is offered with (decision 6: local models for
#: reading, summarizing and simple coding).
STARTER_ROLES: dict[str, list[str]] = {
    GROUP_LOCAL: ["read", "code"],
    "claude-cli": ["code", "review"],
    "codex-cli": ["code", "test"],
    GROUP_PAY: ["code", "review"],
}

#: v1.394.0 review: how many LOCAL rows the preview ticks by default (the
#: first ones in the catalog's order). A fleet can list dozens of local
#: models; every one is still OFFERED, but a press of Create must not make a
#: team of thirty — the planner's team list shows ten.
STARTER_TICKED_LOCAL = 3

NOTHING_CONNECTED = (
    "No model is connected yet, so there is no one to put on the team. Connect a "
    "local model, Claude Code or Codex in Settings › Connections first."
)
STARTER_PROMPT = (
    "You are a member of the user's model team. You are handed one piece of a larger "
    "piece of work: do exactly that piece, in the folder you are given, and report back "
    "plainly what you did, what you found and anything you could not finish."
)

_NAME_RX = re.compile(r"[^a-z0-9._-]+")


def _slug(text: str) -> str:
    s = _NAME_RX.sub("-", str(text or "").strip().lower()).strip("-._")
    s = re.sub(r"-{2,}", "-", s)
    return s[:40].strip("-._")


def _taken_names(platform: Any) -> set[str]:
    from .types import _DEFINITIONS

    out = {t.value.casefold() for t in _DEFINITIONS}
    registry = getattr(platform, "agents_registry", None)
    try:
        for r in registry.list() if registry is not None else []:
            out.add(str(r.name).casefold())
    except Exception:  # noqa: BLE001
        pass
    return out


def _unique(base: str, taken: set[str]) -> str:
    name = base or "member"
    n = 2
    while name.casefold() in taken:
        name = f"{base}-{n}"
        n += 1
    taken.add(name.casefold())
    return name


def _row_key(provider: str, model: str) -> str:
    return f"{provider}|{model}"


def starter_preview(platform: Any, catalog: list[dict[str, Any]], *, paid: bool = False) -> dict[str, Any]:
    """The preview **Make a starter team** shows — NOTHING is created here.

    ``catalog`` is the pickers' model catalog (``selectable_models``). Rows:

    * every AVAILABLE model that stays on this network (``on_this_network``)
      — ticked, roles read + code, free;
    * Claude Code and Codex (one row each, their own default model) when
      connected — UNTICKED ("add to the team"), your plan;
    * pay-per-use models — only with ``paid``, one row per provider (its
      first model in the catalog), unticked.

    A row whose model a member already runs on says so (``exists``) and is
    unticked. ``note`` says why the list is empty."""
    manager = _manager(platform)
    existing: dict[str, str] = {}
    for r in team_members(platform):
        key = _row_key(str(r.provider or ""), str(r.model or ""))
        existing.setdefault(key, r.name)
    taken = _taken_names(platform)
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    plan_done: set[str] = set()
    pay_done: set[str] = set()
    paid_available = 0
    ticked_local = 0
    try:
        from ..fleet.picker import looks_like_embedding
    except Exception:  # noqa: BLE001
        looks_like_embedding = lambda *_a: False  # noqa: E731
    from ..fleet.registry import may_pick_by_itself

    for m in catalog or []:
        try:
            if not m.get("available"):
                continue
            provider = str(m.get("provider") or "").strip()
            model = str(m.get("model") or "").strip()
            if not provider or provider == "mock":
                continue
            # Next leaps 42-a review round 5: the starter team is made of the
            # user's own models; a model a paired computer shares joins a team
            # only when a person names it (``member_for_model``).
            if not may_pick_by_itself(provider):
                continue
            key = _row_key(provider, model)
            if key in seen:
                continue
            # v1.394.0 review: an EMBEDDING model cannot chat (Ollama lists
            # every model it holds, this app's own embedder included).
            if looks_like_embedding(model):
                continue
            local = bool(m.get("on_this_network"))
            cli = _served_cli(provider, manager)
            if local:
                group = GROUP_LOCAL
                roles = list(STARTER_ROLES[GROUP_LOCAL])
                ticked = ticked_local < STARTER_TICKED_LOCAL and key not in existing
                if ticked:
                    ticked_local += 1
                base = _slug(model) or _slug(provider)
                description = "Reads, summarizes and writes simple code on a model of your own"
            elif cli in ("claude-cli", "codex-cli") and provider == cli:
                if cli in plan_done:
                    continue
                plan_done.add(cli)
                group = GROUP_PLAN
                roles = list(STARTER_ROLES[cli])
                ticked = False
                model = "subscription"
                key = _row_key(provider, model)
                base = "claude-code" if cli == "claude-cli" else "codex"
                description = (
                    "Writes and reviews code on your Claude Code plan"
                    if cli == "claude-cli"
                    else "Writes code and runs tests on your Codex plan"
                )
            elif cli:
                # A keyless API name served by a CLI (or Grok's CLI): the
                # CLI's own row stands for it.
                continue
            else:
                if provider in pay_done:
                    continue
                pay_done.add(provider)
                paid_available += 1
                if not paid:
                    continue
                group = GROUP_PAY
                roles = list(STARTER_ROLES[GROUP_PAY])
                ticked = False
                base = _slug(f"{provider}-{model}") or _slug(provider)
                description = "Writes and reviews code, billed per use"
            seen.add(key)
            exists = existing.get(key)
            row = {
                "key": key,
                "provider": provider,
                "model": model,
                "group": group,
                "roles": roles,
                "place": place_of(platform, provider, model),
                "cost": cost_type(platform, provider, model),
                "ticked": bool(ticked and not exists),
                "exists": exists or None,
                "description": description,
            }
            if m.get("name"):
                row["label"] = str(m.get("name"))
            row["name"] = _unique(base, taken) if not exists else exists
            rows.append(row)
        except Exception:  # noqa: BLE001 — one odd row, keep the rest
            continue
    order = {GROUP_LOCAL: 0, GROUP_PLAN: 1, GROUP_PAY: 2}
    rows.sort(key=lambda r: order.get(r["group"], 3))
    note = ""
    if not rows:
        note = NOTHING_CONNECTED if not paid_available else (
            "Only pay-per-use models are connected. Turn on 'Include pay-per-use models' "
            "to add one; each use is billed."
        )
    return {"rows": rows, "paid": bool(paid), "paid_available": paid_available, "note": note}


class StarterRefused(ValueError):
    """A starter-team create the route answers with a plain sentence."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def create_starter(platform: Any, preview: dict[str, Any], picks: list[dict[str, Any]]) -> dict[str, Any]:
    """Create the members the user ticked, from THIS preview (rebuilt by the
    caller at press time — a row the preview no longer offers, such as a model
    that went away or a pay-per-use one with the switch off, is skipped with
    its reason). Returns ``{created: [names], skipped: [{key, reason}]}``.
    Raises :class:`StarterRefused` when nothing could be created at all."""
    offered = {r["key"]: r for r in preview.get("rows") or []}
    if not offered:
        raise StarterRefused(preview.get("note") or NOTHING_CONNECTED, status=409)
    if not picks:
        raise StarterRefused("Tick at least one model to put on the team.")
    registry = getattr(platform, "agents_registry", None)
    if registry is None:
        raise StarterRefused("Custom agents are not available right now.", status=503)
    taken = _taken_names(platform)
    created: list[str] = []
    skipped: list[dict[str, str]] = []
    for pick in picks:
        key = str((pick or {}).get("key") or "")
        row = offered.get(key)
        if row is None:
            skipped.append({"key": key, "reason": "That model is not offered for the team right now."})
            continue
        if row.get("exists"):
            skipped.append({"key": key, "reason": f"{row['exists']} already runs on that model."})
            continue
        name = " ".join(str(pick.get("name") or row.get("name") or "").split())[:60]
        if not name:
            skipped.append({"key": key, "reason": "Give the member a name."})
            continue
        if name.casefold() in taken and name != row.get("name"):
            skipped.append({"key": key, "reason": f"{name} is already taken."})
            continue
        if registry.get(name) is not None:
            skipped.append({"key": key, "reason": f"{name} is already taken."})
            continue
        roles = clean_roles(pick.get("roles")) if pick.get("roles") is not None else list(row["roles"])
        if not roles:
            skipped.append({"key": key, "reason": "Pick at least one role for it."})
            continue
        registry.register(
            name,
            STARTER_PROMPT,
            [],
            base_type="builder",
            description=str(row.get("description") or ""),
            provider=row["provider"],
            model=row["model"],
            roles=roles,
        )
        taken.add(name.casefold())
        created.append(name)
    if not created:
        raise StarterRefused(
            "Nothing was added: " + " ".join(s["reason"] for s in skipped[:3]), status=409
        )
    return {"created": created, "skipped": skipped}


__all__ = [
    "COST_FREE", "COST_PAY", "COST_PLAN", "COST_WORDS", "MEMBER_RUN", "NOTHING_CONNECTED", "PLACE_WORDS",
    "ROLES", "ROLE_IDS", "ROLE_LABELS", "STARTER_PROMPT", "STARTER_TICKED_LOCAL", "StarterRefused",
    "TEAM_HEADER",
    "clean_roles", "cost_type", "create_starter", "facts_words", "is_member",
    "account_refusal", "leaves_network", "local_only_refusal", "member_account", "member_facts",
    "member_pin", "member_scope",
    "model_words", "place_of", "roles_of", "runs_elsewhere", "starter_preview", "team_block",
    "team_members", "unknown_roles", "usage_for", "usage_words",
]


def inherits_tools(record: Any) -> bool:
    """Does this custom agent store NO tool list (it inherits its base
    type's)? A team member that does is given, in a coding session, the tools
    its base type would get there (``harness/helpers.helper_definition``)."""
    try:
        data = json.loads(getattr(record, "tools_json", None) or "[]")
    except (TypeError, ValueError):
        return False
    return isinstance(data, list) and not data


def helper_is_custom(record: Any) -> bool:
    """The ``custom`` flag a door hands ``helpers.helper_definition``: True for
    a custom agent, except a team member that inherits its base type's tools
    (it works like that built-in in a coding session)."""
    if record is None:
        return False
    return not (is_member(record) and inherits_tools(record))


def pinned_model(platform: Any, record: Any) -> str:
    """The model a custom agent PINNED TO A PROVIDER runs: its own, else that
    provider's own default (``egress.default_model_of`` — the adapter's) —
    never the caller's model id, which belongs to another provider (and
    never ``create_session``'s configured default model, which belongs to the
    configured default provider only). "" when it pins no provider or the
    default cannot be read. Never raises."""
    provider = str(getattr(record, "provider", "") or "").strip()
    model = str(getattr(record, "model", "") or "").strip()
    if not provider or model:
        return model
    try:
        from ..providers.egress import default_model_of

        return default_model_of(provider, _manager(platform)) or ""
    except Exception:  # noqa: BLE001
        return ""


# --------------------------------------------------------------------------- #
# v1.395.0 (the long-jobs plan's Phase 6, decisions 7 and 8): THE TEAM ROUTER
# --------------------------------------------------------------------------- #
#
# The planner may name a ROLE instead of a member ("read these files", "write
# this module", "review this change") and Iron Jarvis picks the member —
# :func:`route_role`, the ONE function that decides (the doors only call it).
#
# THE FILTERS, in order: Local only (a member whose model leaves the network
# is not even considered); a paused or allowance-exhausted member is out; a
# coordinator (it hands work out itself) is out; the member's provider must be
# THERE (cached answers only — ``cli_auth.never_probe``: routing never starts
# a ``claude auth status`` or any probe); the usage thresholds from the CACHED
# Iron-Proxy snapshot (no NEW work on an account at
# ``build_accounts.NEW_WORK_MAX_PERCENT`` 80% of any window, which also keeps
# everything under the ``TAKEOVER_MAX_PERCENT`` 95% floor; an account with no
# numbers is "not known" and tried after the known-low ones — the v1.393.0
# rule; work already running is never stopped); a pay-per-use member only
# under the monthly cap (``Config.team_paid_cap_usd``, default 0 = never).
#
# THE ORDER: LOCAL members whose record for the role is good or not yet known
# (and whose box is not busy) first — good before unknown; then subscription
# members, lowest current usage first, unknown after; then pay-per-use; then,
# as a last resort, a local member that is busy or whose record is not good
# (the work goes local before it waits). The record is ``agents/team_record``
# (the finish check and the reviewer, not just "it finished"); the
# completion-only local oracle (``platform._local_oracle``) is NOT read here,
# and chat's Auto is untouched.
#
# A PIECE that failed twice on one member goes to the next member up — at most
# one step per piece (only the FIRST member it failed twice on is passed over),
# and never across Local only (the order holds local members only there).
#
# Every pick carries ONE plain sentence of why ("local: good record for
# reading", "Codex: the local box is busy", "skipped Claude Code (TSI): 83% of
# its 5-hour window"); a pick that finds no one answers in plain words naming
# what was skipped and the earliest reset — nothing starts on an account past
# the threshold, and the helper's row says it waited.

#: ``role:<id>`` in an agent name asks for a role (the dialects' own helper
#: tools carry no ``role`` argument — Claude Code's ``Agent`` and Codex's
#: ``spawn_agent`` take ``subagent_type: "role:code"``).
ROLE_PREFIX = "role:"

#: The role as a noun, in the reasons ("good record for reading").
ROLE_NOUNS: dict[str, str] = {"read": "reading", "code": "coding", "review": "reviewing", "test": "testing"}

_ROLE_WORDS: dict[str, str] = {
    **{rid: rid for rid in ROLE_IDS},
    **{label.lower(): rid for rid, label in ROLES},
    **{noun: rid for rid, noun in ROLE_NOUNS.items()},
    "reader": "read", "summarize": "read", "summarizing": "read", "summary": "read",
    "coder": "code", "write": "code", "write code": "code", "writing code": "code",
    "reviewer": "review", "tests": "test", "tester": "test", "run tests": "test",
}


def role_id(raw: Any) -> str:
    """The role id ``raw`` asks for ("read", "reading", "role:read",
    "Reading and summarizing" → ``read``), or "" when it names no role."""
    text = " ".join(str(raw or "").split()).lower()
    if text.startswith(ROLE_PREFIX):
        text = text[len(ROLE_PREFIX):].strip()
    return _ROLE_WORDS.get(text, "")


def role_named(name: Any) -> "str | None":
    """The role text after ``role:`` in an agent name, else None (a member or
    a helper type is named)."""
    text = " ".join(str(name or "").split())
    if text.lower().startswith(ROLE_PREFIX):
        return text[len(ROLE_PREFIX):].strip()
    return None


def unknown_role_refusal(raw: Any) -> str:
    """ONE sentence for a role the team does not have."""
    shown = " ".join(str(raw or "").split())[:60] or "that"
    return (
        f"'{shown}' is not a team role — ask for read, code, review or test, or name the "
        "member you want."
    )


def piece_key(piece: Any, task: Any) -> str:
    """The key a PIECE of work is known by across its tries: the planner's
    ``piece`` name when it gave one, else its task — lower-cased, spaces
    folded, at most 200 characters."""
    text = str(piece or "").strip() or str(task or "")
    return " ".join(text.lower().split())[:200]


@dataclass
class RolePick:
    """What :func:`route_role` decided for one piece."""

    role: str
    #: The member (a ``DynamicAgentRecord``), or None — then ``refusal``.
    record: Any = None
    #: ONE plain sentence of why (for the helper row and its Timeline row).
    reason: str = ""
    #: When no member can take it: the plain words the planner reads.
    refusal: str = ""
    #: The account the router chose for a subscription member (an
    #: ``AccountPin``) — used instead of ``member_account``'s when ``pin_set``.
    pin: Any = None
    pin_set: bool = False
    #: True when nothing started because every cloud account in reach is
    #: near its limit (the row says it WAITED).
    waited: bool = False


@dataclass
class _Acct:
    """One subscription member's account, as the thresholds read it."""

    usable: bool = True
    peak: "float | None" = None
    pin: Any = None
    pin_set: bool = False
    name: str = ""
    #: What was skipped, in words — ``(words, at a usage limit)`` — and when
    #: those accounts reset (ISO instants).
    skips: list = field(default_factory=list)
    resets: list = field(default_factory=list)
    limited: bool = False


@dataclass
class _Cand:
    record: Any
    tier: int
    key: tuple
    label: str
    local: bool
    reason: str = ""
    #: A local last resort: why it is not first; a pay member: its spend.
    note: str = ""
    acct: "_Acct | None" = None


# --------------------------------------------------------------------------- #
# v1.395.0 review: what the router PLACED, and where (in this process)
# --------------------------------------------------------------------------- #
#
# Iron-Proxy's numbers come from a CACHED snapshot (re-read every 30 s), and a
# vendor reports an account's usage only AFTER a call — so the pieces of one
# burst all read the same old number, and the doer's router sent every one of
# them to the same account (8 of 8 onto an account at 70%). The router now
# COUNTS what it just placed: each piece placed on an account in the last
# :data:`PLACED_RECENT_S` counts :data:`PIECE_PERCENT` toward that account's
# usage (an estimate — Phase 7 tunes it from the benchmark), so a burst
# spreads and stops at the threshold before the numbers arrive; an account
# with no numbers at all takes at most :data:`UNKNOWN_BURST_MAX` new pieces in
# that window. The same ledger remembers which accounts a piece of WORK (a
# ``scope``: the coding session, the mission's coordinator run) ran on, so
# its later pieces stay in the same account GROUP (decision 4,
# :func:`work_group`); the record keeps the account too, for after a restart.

#: How long a placed piece counts toward its account's usage: long enough for
#: its first call to report and Iron-Proxy's snapshot to be re-read.
PLACED_RECENT_S = 120.0
#: What one piece placed in that window counts as, in percent of a window.
PIECE_PERCENT = 5.0
#: New pieces an account with NO usage numbers yet takes in that window.
UNKNOWN_BURST_MAX = 3
#: Pieces of work whose accounts are remembered in memory (oldest dropped —
#: the record keeps the rest).
_SCOPES_KEPT = 500

#: The ledger's clock (a test moves it).
CLOCK = time.monotonic


class _Placements:
    """One platform's placements (see the section comment). Thread-safe:
    the doors route from worker threads, several at once in one round."""

    def __init__(self) -> None:
        #: Held for a whole pick (:func:`route_role`, :func:`named_account`),
        #: so two pieces routed at once are counted one after the other.
        self.lock = threading.RLock()
        self._times: dict[str, list[float]] = {}
        self._scopes: "OrderedDict[str, list[str]]" = OrderedDict()

    def recent(self, account: str) -> int:
        """Pieces placed on ``account`` in the last :data:`PLACED_RECENT_S`."""
        if not account:
            return 0
        cut = CLOCK() - PLACED_RECENT_S
        with self.lock:
            times = [t for t in self._times.get(account, ()) if t > cut]
            if times:
                self._times[account] = times
            else:
                self._times.pop(account, None)
            return len(times)

    def scope_accounts(self, scope: str) -> list[str]:
        with self.lock:
            return list(self._scopes.get(scope, ()))

    def note(self, scope: str, account: str) -> None:
        """A piece of ``scope`` was placed on ``account``."""
        if not account:
            return
        with self.lock:
            self._times.setdefault(account, []).append(CLOCK())
            if scope:
                seen = self._scopes.setdefault(scope, [])
                self._scopes.move_to_end(scope)
                if account not in seen:
                    seen.append(account)
                while len(self._scopes) > _SCOPES_KEPT:
                    self._scopes.popitem(last=False)

    def forget(self) -> None:
        """Everything (a restart, in a test)."""
        with self.lock:
            self._times.clear()
            self._scopes.clear()


_LEDGERS_LOCK = threading.Lock()


def _placements(platform: Any) -> _Placements:
    """The platform's ledger (made on first use; per platform, so two apps in
    one process — the test suite — never share one)."""
    led = getattr(platform, "_team_placements", None)
    if isinstance(led, _Placements):
        return led
    with _LEDGERS_LOCK:
        led = getattr(platform, "_team_placements", None)
        if not isinstance(led, _Placements):
            led = _Placements()
            try:
                setattr(platform, "_team_placements", led)
            except Exception:  # noqa: BLE001 — a platform that takes no attribute: one ledger a call
                pass
        return led


def _estimate(platform: Any, account: str, peak: "float | None") -> "float | None":
    """``peak`` plus what the pieces just placed there count for (None stays
    None: an account with no numbers is never read as a percent)."""
    if peak is None:
        return None
    return float(peak) + PIECE_PERCENT * _placements(platform).recent(account)


def work_group(platform: Any, caller: Any = None, scope: str = "") -> "tuple[str, list[str]] | None":
    """THE ACCOUNT GROUP A PIECE OF WORK IS IN (v1.395.0 review, decision 4:
    "work and personal accounts never mix"): the group of the account the
    caller runs on; else (an unpinned objective, or a caller whose own account
    is in no group) the group of the first account an earlier piece of the
    SAME work (``scope``) ran on that sits in a group — the record's rows
    first (they outlive a restart), then the pieces placed in this process;
    else None (the work has made no statement yet: any account may take its
    first grouped piece). Cached reads + one indexed query; never raises."""
    try:
        from ..harness import build_accounts as BA

        groups = getattr(_config(platform), "account_groups", None) or {}
        if not groups:
            return None
        if caller is not None:
            found = BA.group_of(groups, str(getattr(caller, "profile_id", "") or ""))
            if found is not None:
                return found
        if not scope:
            return None
        from . import team_record as TR

        accounts = TR.scope_accounts(getattr(platform, "engine", None), scope)
        accounts += [a for a in _placements(platform).scope_accounts(scope) if a not in accounts]
        for acct in accounts:
            found = BA.group_of(groups, acct)
            if found is not None:
                return found
    except Exception:  # noqa: BLE001 — unsure: no group (the caller's own rules still hold)
        log.debug("model team work group read failed", exc_info=True)
    return None


def _floor_words() -> str:
    """The floor's percent, as its sentence says it ("95%")."""
    from ..harness.build_accounts import TAKEOVER_MAX_PERCENT

    return f"{int(TAKEOVER_MAX_PERCENT)}%"


#: How a refusal ends for a PIECE of work, and for a QUESTION (``consult``).
PIECE_TAIL = " Hand this piece to another member, or do it yourself."
QUESTION_TAIL = " Ask another member, or answer it yourself."


def floor_refusal(platform: Any, record: Any, pin: Any, now: Any = None, *,
                  tail: str = PIECE_TAIL) -> str:
    """DECISION 8'S FLOOR for a piece a member is about to start (v1.395.0
    review): "never start new work on an account at 95%" — for a member the
    planner NAMED as much as for one the router picked (the router's 80% is
    its preference, and naming a member directly may pass it; the floor is
    not a preference). The sentence when the account ``pin`` names is at its
    usage limit, or at or past ``build_accounts.TAKEOVER_MAX_PERCENT`` of a
    window counting the pieces just placed there; "" otherwise — including
    when the account or its numbers are not known (the lease then decides).
    Cached reads only; never raises."""
    if pin is None:
        return ""
    try:
        from ..harness import build_accounts as BA

        svc = _svc(platform)
        snap = BA.snapshot(svc)
        aid = str(getattr(pin, "profile_id", "") or "")
        row = BA.find(svc, aid) if snap is not None and aid else None
        if row is None:
            return ""
        who = str(getattr(record, "name", "") or "This member")
        label = BA.VENDORS.get(str(row.get("vendor") or ""), {}).get("label") or "its account"
        name = f"{label} ({row.get('name')})" if row.get("name") else label
        if row.get("status") == BA.LIMIT:
            when = _reset_words(row.get("resets_at"))
            return (f"'{who}' would run on {name}, which is at its usage limit"
                    + (f" until {when}" if when else "") + " — nothing new starts there." + tail)
        state = snap[1].get(aid)
        peak = BA.peak_percent(state, now)
        est = _estimate(platform, aid, peak)
        if est is None or est < BA.TAKEOVER_MAX_PERCENT:
            return ""
        usage = BA.peak_usage(state, now) or {}
        adj = _window_adjective(usage.get("window_mins"))
        where = f"of its {adj} window" if adj else "of a usage window"
        recent = _placements(platform).recent(aid)
        burst = ""
        if peak is not None and peak < BA.TAKEOVER_MAX_PERCENT and recent:
            burst = f", and {recent} {'piece' if recent == 1 else 'pieces'} just started there"
        when = _reset_words(usage.get("resets_at"))
        return (f"'{who}' would run on {name}, which is at {int(round(peak or 0))}% {where}{burst} — "
                f"nothing new starts on an account at {_floor_words()} or more."
                + (f" It resets at {when}." if when else "") + tail)
    except Exception:  # noqa: BLE001 — unsure: the lease decides
        log.debug("model team floor read failed", exc_info=True)
        return ""


def pay_refusal(platform: Any, record: Any, now: Any = None, *, tail: str = PIECE_TAIL) -> str:
    """DECISION 8's pay-per-use rule for a member a MODEL hands work to by
    name (v1.395.0 review): "Pay-per-use only with a monthly cap you set
    (default $0)" — and the plan's promise that nothing spends pay-per-use
    money above it. The router already applies it to a role's pick; a planner
    NAMING a pay-per-use member used to pass it. The sentence when the
    member's model is pay per use and this month's team spend has reached
    ``Config.team_paid_cap_usd`` (0 = never); "" otherwise. Work the USER
    starts (the Agents page, a schedule, a task they queued) is not refused
    here — their spend still counts. BLOCKING (the month's spend);
    never raises."""
    if not runs_elsewhere(record):
        return ""
    # Next leaps 42-a review round 7: asked FIRST: a model a paired computer
    # no longer shares reads "pay per use" below, which is untrue.
    gone = peer_gone_refusal(platform, record, str(getattr(record, "name", "") or "This member"), tail=tail)
    if gone:
        return gone
    try:
        provider = str(getattr(record, "provider", "") or "").strip()
        if cost_type(platform, provider, pinned_model(platform, record)) != COST_PAY:
            return ""
        try:
            cap = max(0.0, float(getattr(_config(platform), "team_paid_cap_usd", 0.0) or 0.0))
        except (TypeError, ValueError):
            cap = 0.0
        who = str(getattr(record, "name", "") or "This member")
        if cap <= 0:
            return (f"'{who}' is a pay-per-use member, and your model team's pay-per-use limit is $0 a "
                    f"month ({PAY_PLACE}), so no pay-per-use work is handed out." + tail)
        spend = paid_spend_this_month(platform, now)
        if spend >= cap:
            return (f"'{who}' is a pay-per-use member, and this month's pay-per-use spend (${spend:.2f}) "
                    f"has reached your ${cap:.2f} limit ({PAY_PLACE})." + tail)
    except Exception:  # noqa: BLE001 — unsure: refused (the honest side for money)
        log.debug("model team pay check failed", exc_info=True)
        return "This member's cost could not be checked, so it takes no pay-per-use work now." + tail
    return ""


#: Where the pay-per-use limit is set, as a sentence says it.
PAY_PLACE = "Settings › Models › Model team"


@dataclass
class AccountPick:
    """The account a member's piece runs on (:func:`named_account`)."""

    #: The ``AccountPin`` (None: no account — a local or pay-per-use model,
    #: Iron-Proxy off, or ``refusal``).
    pin: Any = None
    refusal: str = ""
    #: Next leaps 46-b: the look ahead's sentence when the piece starts on
    #: another account of its group (:func:`forecast_move`), else "".
    note: str = ""


def named_account(platform: Any, record: Any, caller: Any = None, *, scope: str = "",
                  coding: bool = False, by_model: bool = True, now: Any = None) -> AccountPick:
    """The account a member NAMED by the planner runs its piece on (v1.395.0
    review), or the plain sentence it is refused with BEFORE any session
    exists: Phase 5's rules (:func:`member_account` — its own account, the
    caller's of the same vendor, the caller's group, else the vendor's first
    usable account, pinned), with the WORK's account group
    (:func:`work_group`), decision 8's floor (:func:`floor_refusal`) and — a
    member a model hands work to (``by_model``) — the pay-per-use limit
    (:func:`pay_refusal`). The account is counted in the ledger. BLOCKING;
    never raises."""
    if not runs_elsewhere(record):
        return AccountPick()
    led = _placements(platform)
    try:
        with led.lock:
            if by_model:
                pay = pay_refusal(platform, record, now)
                if pay:
                    return AccountPick(refusal=pay)
            group = work_group(platform, caller, scope)
            pin, why = member_account(platform, record, caller, coding=coding, group=group,
                                      recent=led.recent)
            if why:
                return AccountPick(refusal=why)
            # Next leaps 46-b: a piece that would run the account the rules
            # chose out starts on another account of the same group with room.
            pin, note = forecast_move(platform, record, pin, caller)
            floor = floor_refusal(platform, record, pin, now)
            if floor:
                return AccountPick(refusal=floor)
            if pin is not None:
                led.note(scope, str(getattr(pin, "profile_id", "") or ""))
            return AccountPick(pin=pin, note=note)
    except Exception:  # noqa: BLE001 — Phase 5's answer
        log.debug("model team named account failed", exc_info=True)
        return AccountPick(pin=member_account(platform, record, caller, coding=coding)[0])


def forecast_move(platform: Any, record: Any, pin: Any, caller: Any = None) -> "tuple[Any, str]":
    """Next leaps 46-b (R3.31), the team router's account pick: when this
    member's piece would likely run the account :func:`member_account`'s
    rules chose out (``providers.forecast``: the median of the member's last
    runs against that account's window read) and another account of the
    SAME group and vendor has room, ``(that account's pin, the sentence)``
    (D-46.1). Never the member's OWN account (the user's pick) and never the
    caller's own pin (a helper's limit is the session's limit): those stay,
    and the sentence still says how far the piece likely gets — as it does
    when no account of the group has room (a hand-off is not held: the floor
    rule stops it at 95%). ``(pin, "")`` when nothing is known or it fits.
    Cached reads and a bounded SQLite read; BLOCKING; never raises (the pin
    as it is)."""
    if pin is None:
        return pin, ""
    try:
        # Its own account (the user's pick) or the calling work's own account.
        picked = member_pin(platform, record) is not None or (caller is not None and pin is caller)
        from ..iron_proxy.pin import AccountPin
        from ..providers import forecast as F
        from .allowance import roster_name_for

        need = F.need(getattr(platform, "engine", None), F.KIND_AGENT, roster_name_for(record))
        status, look = F.assess(platform, need, str(getattr(pin, "profile_id", "") or ""), may_move=not picked)
        if status != F.SHORT or look is None:
            return pin, ""
        if not look.moved:
            return pin, look.sentence
        to = look.move_to or {}
        return (AccountPin(profile_id=str(to.get("id") or ""), ij_provider=str(to.get("provider") or ""),
                           title=str(to.get("name") or "")), look.sentence)
    except Exception:  # noqa: BLE001 — unsure: the account the rules chose
        log.debug("model team look ahead failed", exc_info=True)
        return pin, ""


def queued_account(platform: Any, record: Any, scope: str = "") -> "tuple[str, bool, bool]":
    """Next leaps 46-b: ``(account id, the user picked it, it runs on a
    subscription account at all)`` a QUEUED task for this custom agent would
    start on: its own account (picked); else, a member's, the account
    :func:`member_account` gives it in the work's group (not picked); else
    "" (an agent off the team with no account of its own runs on whichever
    account the account manager gives it: nothing is said). Cached reads;
    never raises."""
    try:
        from ..harness import build_accounts as BA

        vendor = bool(BA.vendor_of(platform, str(getattr(record, "provider", "") or "")))
        own = member_pin(platform, record)
        if own is not None:
            return str(getattr(own, "profile_id", "") or ""), True, vendor
        if not runs_elsewhere(record):
            return "", False, False
        pin = _queued_pin(platform, record, scope)
        return (str(getattr(pin, "profile_id", "") or "") if pin is not None else ""), False, vendor
    except Exception:  # noqa: BLE001
        return "", False, False


def _reset_words(iso: Any) -> str:
    """"3:40 PM" (another day: "Tue 9:00 AM") for an ISO instant, else ""."""
    if not iso:
        return ""
    try:
        from ..iron_proxy.accounts import _local_time

        return _local_time(str(iso))[0]
    except Exception:  # noqa: BLE001
        return ""


def provider_ready(platform: Any, provider: str) -> "bool | None":
    """Is ``provider`` there right now — from CACHED answers only (a CLI's
    sign-in verdict is read, never refreshed: ``cli_auth.never_probe``)?
    None when it cannot be told. Never raises."""
    manager = _manager(platform)
    if manager is None or not provider:
        return None
    if provider.strip().lower() == "opencode-cli" and getattr(manager, "_opencode_cache", None) is None:
        # v1.395.0 review: OpenCode's availability is its LOCAL model list,
        # which a cold manager reads by running ``opencode models`` — a
        # process routing must never start. Not known yet: the run decides.
        return None
    try:
        from ..providers.cli_auth import cached_verdicts, never_probe

        with cached_verdicts(), never_probe():
            return bool(manager.available(provider))
    except Exception:  # noqa: BLE001
        return None


def local_box(platform: Any, provider: str) -> str:
    """``busy`` when the fleet's latest snapshot of the box this LOCAL
    provider runs on shows requests WAITING, else ``ok`` (an unreachable box
    is told by :func:`provider_ready`, which reads the fleet's reachability
    for a fleet node). A cached read of the sampler's last pass; never a
    request, never raises."""
    try:
        from ..fleet.registry import FleetRegistry

        node = FleetRegistry._node_id_for(provider)
        sampler = getattr(platform, "fleet_sampler", None)
        if not node or sampler is None:
            return "ok"
        snap = sampler.latest(node)
        metrics = getattr(snap, "metrics", None) if snap is not None else None
        waiting = getattr(metrics, "requests_waiting", None) if metrics is not None else None
        if isinstance(waiting, (int, float)) and not isinstance(waiting, bool) and waiting > 0:
            return "busy"
    except Exception:  # noqa: BLE001
        log.debug("model team local box read failed", exc_info=True)
    return "ok"


def paid_spend_this_month(platform: Any, now: Any = None) -> float:
    """What the PAY-PER-USE members of the team spent this calendar month, in
    METERED dollars only (the allowance's reading, ``agents/allowance``: each
    run's own recorded cost — a subscription's list-price equivalent never
    counts) — and (v1.397.0 review) what ATTEMPTS on several models spent on
    pay-per-use models (``harness/attempt_spend``): work the user started
    counts toward the limit. BLOCKING; 0.0 when it cannot be read."""
    engine = getattr(platform, "engine", None)
    if engine is None:
        return 0.0
    from .allowance import _month_bounds

    start, end = _month_bounds(now)
    try:
        from ..harness.attempt_spend import metered_between

        attempts = metered_between(engine, start, end)
    except Exception:  # noqa: BLE001
        attempts = 0.0
    return attempts + _member_spend(platform, engine, start, end)


def _member_spend(platform: Any, engine: Any, start: Any, end: Any) -> float:
    """The pay-per-use members' metered dollars in ``[start, end)``."""
    names = []
    for r in team_members(platform):
        provider = str(getattr(r, "provider", "") or "").strip()
        if provider and cost_type(platform, provider, pinned_model(platform, r)) == COST_PAY:
            names.append(f"custom:{r.name}")
    if not names:
        return 0.0
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import Session
        from ..eval.pricing import is_list_price_equivalent, recorded_cost
        from .allowance import _naive

        total = 0.0
        with session_scope(engine) as db:
            for row in db.exec(select(Session).where(Session.agent_name.in_(names))):  # type: ignore[attr-defined]
                created = _naive(getattr(row, "created_at", None))
                if created is None or not (start <= created < end):
                    continue
                provider = str(getattr(row, "provider", "") or "")
                model = str(getattr(row, "model", "") or "")
                if is_list_price_equivalent(provider, model):
                    continue
                total += float(recorded_cost(
                    provider, model, int(row.input_tokens or 0), int(row.output_tokens or 0),
                    getattr(row, "cost_usd", 0.0),
                ) or 0.0)
        return total
    except Exception:  # noqa: BLE001
        log.debug("model team paid spend read failed", exc_info=True)
        return 0.0


def _coordinator(platform: Any, record: Any) -> bool:
    """Does this member hand work out itself (it would be refused as a
    target — the anti-fork-bomb rule)? Never raises (False when unsure)."""
    if str(getattr(record, "base_type", "") or "").strip().casefold() == "supervisor":
        return True
    registry = getattr(platform, "agents_registry", None)
    try:
        definition = registry.definition(record.name) if registry is not None else None
    except Exception:  # noqa: BLE001
        definition = None
    tools = list(getattr(definition, "tools", None) or []) if definition is not None else []
    return "delegate" in tools or "spawn_agent" in tools


def _account_check(label: str, row: dict, state: Any, now: Any,
                   recent: int = 0) -> "tuple[bool, float | None, str, str | None, bool]":
    """``(usable for new work, peak, why-words, resets_at, at a limit)`` of
    one account, from the cached snapshot. ``peak`` is the ESTIMATE the router
    orders by: the vendor's number plus :data:`PIECE_PERCENT` for each of the
    ``recent`` pieces just placed there (v1.395.0 review — a burst is counted
    before the numbers arrive); None when the vendor sent no number."""
    from ..harness import build_accounts as BA

    name = f"{label} ({row.get('name')})" if row.get("name") else label
    status = row.get("status")
    if status == BA.OFF:
        return False, None, f"skipped {name}: it is turned off", None, False
    if status == BA.NEEDS_SIGN_IN:
        return False, None, f"skipped {name}: it needs to sign in again", None, False
    if status == BA.LIMIT:
        when = _reset_words(row.get("resets_at"))
        return (False, None, f"skipped {name}: at its limit" + (f" until {when}" if when else ""),
                row.get("resets_at"), True)
    peak = BA.peak_percent(state, now)
    just = f"{recent} {'piece' if recent == 1 else 'pieces'} just started there"
    if peak is None:
        if recent >= UNKNOWN_BURST_MAX:
            # No numbers yet, and a burst already went there: it may be the
            # account AT its limit (numbers arrive only after a call).
            return False, None, f"skipped {name}: no usage numbers yet and {just}", None, True
        return True, None, "", None, False
    threshold = min(BA.NEW_WORK_MAX_PERCENT, BA.TAKEOVER_MAX_PERCENT)
    est = float(peak) + PIECE_PERCENT * recent
    if est >= threshold:
        usage = BA.peak_usage(state, now) or {}
        adj = _window_adjective(usage.get("window_mins"))
        where = f"of its {adj} window" if adj else "of a usage window"
        extra = f" and {just}" if (recent and peak < threshold) else ""
        return (False, est, f"skipped {name}: {int(round(peak))}% {where}{extra}", usage.get("resets_at"),
                True)
    return True, est, "", None, False


def _plan_account(platform: Any, record: Any, provider: str, caller: Any, now: Any,
                  group: Any = _UNSET) -> _Acct:
    """The account a SUBSCRIPTION member's piece would run on, by
    :func:`member_account`'s rules (its own account; the caller's when of its
    vendor; the caller's account GROUP; else the vendor's accounts) — and,
    where there is a choice, the one with the LOWEST known usage below
    ``NEW_WORK_MAX_PERCENT`` (an account with no numbers after the known-low
    ones, Iron-Proxy's order breaking a tie), PINNED. Cached reads only;
    never raises ("not known" when unsure — the lease then decides).

    v1.395.0 review: ``group`` is the WORK's account group
    (:func:`work_group`): only that group's accounts are asked — a piece of
    work whose earlier pieces ran in "work" never lands on a "personal"
    account, even when the caller itself is pinned to no group. The usage
    read counts the pieces just placed (:class:`_Placements`)."""
    from ..harness import build_accounts as BA
    from ..iron_proxy.pin import AccountPin

    try:
        svc = _svc(platform)
        vendor = BA.vendor_of(platform, provider)
        if not vendor:
            return _Acct()
        label = BA.VENDORS[vendor]["label"]
        snap = BA.snapshot(svc)
        own = member_pin(platform, record)
        rows: list[tuple[dict, Any]] = []
        if own is not None:
            if _other_group(platform, record, own, caller, group):
                return _Acct(usable=False, skips=[
                    (f"skipped {record.name}: its own account is in another account group than this work's",
                     False)])
            row = BA.find(svc, own.profile_id) if snap is not None else None
            if row is None:
                return _Acct(pin=own, pin_set=True, name=str(getattr(own, "title", "") or ""))
            rows = [(row, own)]
        elif caller is not None and str(getattr(caller, "ij_provider", "") or "") == BA.VENDORS[vendor]["provider"]:
            row = BA.find(svc, str(getattr(caller, "profile_id", "") or "")) if snap is not None else None
            if row is None:
                return _Acct(pin=caller, pin_set=True, name=str(getattr(caller, "title", "") or ""))
            rows = [(row, caller)]
        else:
            if snap is None:
                return _Acct()  # no numbers at all: "not known" — member_account decides
            every = BA.vendor_rows(snap, vendor)
            found = _caller_group(platform, caller, group)
            if found is not None:
                gname, ids = found
                every = [r for r in every if r["id"] in ids]
                if not every:
                    return _Acct(usable=False, skips=[
                        (f"skipped {record.name}: your '{gname}' account group has no {label} account", False)])
            rows = [(r, AccountPin(profile_id=r["id"], ij_provider=r["provider"], title=r["name"]))
                    for r in every]
            if not rows:
                return _Acct(usable=False, skips=[(f"skipped {record.name}: Iron-Proxy lists no {label} account",
                                                   False)])
        out = _Acct(usable=False)
        best: "tuple[tuple, dict, Any, float | None] | None" = None
        led = _placements(platform)
        for order, (row, pin) in enumerate(rows):
            state = snap[1].get(row["id"]) if snap is not None else None
            recent = led.recent(str(row["id"]))
            usable, peak, why, resets, limited = _account_check(label, row, state, now, recent)
            if not usable:
                if why and (why, limited) not in out.skips:
                    out.skips.append((why, limited))
                if resets:
                    out.resets.append(resets)
                out.limited = out.limited or limited
                continue
            # Unknown numbers after known ones; among unknowns, the fewer
            # pieces just placed first (a burst spreads there too).
            key = (peak is None, peak if peak is not None else float(recent), order)
            if best is None or key < best[0]:
                best = (key, row, pin, peak)
        if best is None:
            return out
        _key, row, pin, peak = best
        # The accounts passed over stay on the answer: the reason names them
        # ("skipped Claude Code (TSI): 83% of its 5-hour window").
        return _Acct(usable=True, peak=peak, pin=pin, pin_set=True, name=str(row.get("name") or ""),
                     skips=out.skips)
    except Exception:  # noqa: BLE001 — unsure: "not known" (the lease decides, never moves)
        log.debug("model team account read failed", exc_info=True)
        return _Acct()


def _piece_passed_over(engine: Any, scope: str, role: str, piece: str) -> str:
    """The member a piece is passed over on: the FIRST (in the order its
    members took it) that it failed ``team_record.PIECE_FAILS`` times on —
    at most one per piece, so it moves up one step and no further. ""
    otherwise."""
    from . import team_record as TR

    for member, fails in TR.piece_failures(engine, scope, role, piece):
        if fails >= TR.PIECE_FAILS:
            return member
    return ""


def route_role(platform: Any, role: str, *, local_only: bool = False, caller_pin: Any = None,
               caller_provider: str = "", caller_model: str = "", scope: str = "",
               piece: str = "", now: Any = None, team: "list[str] | None" = None,
               team_words: str = "this project's team", team_takes_role: bool = False) -> RolePick:
    """THE TEAM ROUTER: the member that takes a piece of ``role`` now, and
    why (see the section comment above). ``team`` — a PROJECT mission's team
    (roster names, ``agents/team.mission_team``): only its members are asked
    (the doors refuse anyone else). v1.403.0: or a CODING SESSION's team
    (``harness/team``: its workers for a code / test / read piece, its
    reviewer for a review), named in the refusals by ``team_words``
    ("this session's team").

    ``team_takes_role`` (v1.403.0 review): every member of ``team`` may take
    a piece of ``role`` whether or not it HOLDS that role — a coding
    session's WORKERS for a code / test / read piece (the user picked them as
    workers; a worker needs only Writing code). Without it a test or read
    piece on a code-only team was refused "no one holds …", and that refusal
    UNLOCKED the team lead's coding tools. The member's record is credited
    only for a role it holds (the doors' rule). BLOCKING (SQLite reads: the record, the
    allowance, the month's spend) — the doors call it off the loop. Never
    raises (an internal fault is a refusal in words).

    v1.395.0 review: ONE pick at a time per platform (the ledger's lock) — two
    pieces routed at once in one round are counted one after the other, never
    both onto the account that looked lowest."""
    noun = ROLE_NOUNS.get(role, role)
    try:
        with _placements(platform).lock:
            return _route(platform, role, noun, local_only=local_only, caller_pin=caller_pin,
                          caller_provider=caller_provider, caller_model=caller_model, scope=scope,
                          piece=piece, now=now, team=list(team or []), team_words=team_words,
                          team_takes_role=team_takes_role)
    except Exception:  # noqa: BLE001
        log.warning("model team routing failed", exc_info=True)
        return RolePick(role, refusal=(
            f"Iron Jarvis could not pick a team member for {noun} just now — name the member "
            "you want, or do this piece yourself."), reason=f"not started: no member picked for {noun}")


def _route(platform: Any, role: str, noun: str, *, local_only: bool, caller_pin: Any,
           caller_provider: str, caller_model: str, scope: str, piece: str, now: Any,
           team: "list[str] | None" = None, team_words: str = "this project's team",
           team_takes_role: bool = False) -> RolePick:
    from datetime import datetime, timezone

    from . import allowance
    from . import team as _team
    from . import team_record as TR

    now = now or datetime.now(timezone.utc)
    engine = getattr(platform, "engine", None)
    config = _config(platform)
    default_provider = str(getattr(config, "default_provider", "") or "")
    if team and team_takes_role:
        # v1.403.0 review: a coding session's WORKERS take every worker
        # role's piece (see ``route_role``) — the team, whatever it holds.
        members = [r for r in team_members(platform) if _team.on_team(team, f"custom:{r.name}")]
    else:
        members = [r for r in team_members(platform) if role in roles_of(r)]
    if team:
        # A PROJECT mission: only the project's team (the user picked it).
        members = [r for r in members if _team.on_team(team, f"custom:{r.name}")]
        if not members:
            return RolePick(role, reason=f"not started: no one on {team_words} holds {noun}",
                            refusal=(f"No one on {team_words} holds {noun} — hand this piece to a "
                                     f"team member by name ({', '.join(team)}), or give a member of the "
                                     "team that role in Settings › Model team."))
    from ..providers.egress import peer_gone_name
    from ..providers.failure_words import PEER_GONE_REASON

    # Next leaps 42-a review round 7: asked FIRST: a member whose own model is
    # one a paired computer no longer shares cannot take anything, and the
    # readers below would call it "off this network" and "pay per use".
    gone_skips: list[str] = []
    kept: list[Any] = []
    for r in members:
        own = str(getattr(r, "provider", "") or "").strip()
        computer = peer_gone_name(own, _manager(platform)) if own else ""
        if computer:
            gone_skips.append(f"skipped {r.name} ({computer} {PEER_GONE_REASON})")
        else:
            kept.append(r)
    members = kept
    hidden = 0
    if local_only:
        kept = [r for r in members if not leaves_network(platform, r)]
        hidden = len(members) - len(kept)
        members = kept
    if not members:
        if gone_skips:
            lo = (" (this work is Local only, so only members on this PC or your network were asked)"
                  if hidden else "")
            return RolePick(role, reason=f"not started: no team member can take {noun} now", refusal=(
                f"No team member can take {noun} now{lo}: {'; '.join(gone_skips[:6])}. Do this piece yourself."))
        if hidden:
            return RolePick(role, reason=f"not started: no member on this network holds {noun}", refusal=(
                f"No team member on this PC or your network holds {noun}, and this work is Local only "
                "— nothing leaves your network. Do this piece yourself, or give a local member that "
                "role in Settings › Model team."))
        return RolePick(role, reason=f"not started: no team member holds {noun}", refusal=(
            f"No one on your model team holds {noun} yet. Give a member that role in Settings › "
            "Model team, or hand the piece to a helper by name."))
    # v1.395.0 review: a member's record is ITS MODEL's (decision 7: "that
    # model's record") — a member moved to another model starts again.
    models = {r.name: (str(r.provider).strip(), pinned_model(platform, r))
              for r in members if str(getattr(r, "provider", "") or "").strip()}
    records = TR.records_for(engine, [r.name for r in members], role, models)
    passed_over = _piece_passed_over(engine, scope, role, piece) if piece else ""
    # v1.395.0 review: the account group this WORK is in (decision 4).
    group = work_group(platform, caller_pin, scope)
    paid_off = False
    cands: list[_Cand] = []
    skipped: list[str] = list(gone_skips)
    #: the accounts passed over for their USAGE (at or over the threshold, or
    #: at their limit) — named in a cloud pick's reason
    limit_skips: list[str] = []
    local_notes: list[str] = []
    resets: list[str] = []
    limited = False
    spend: "float | None" = None
    try:
        cap = max(0.0, float(getattr(config, "team_paid_cap_usd", 0.0) or 0.0))
    except (TypeError, ValueError):
        cap = 0.0
    for idx, r in enumerate(members):
        own_provider = str(getattr(r, "provider", "") or "").strip()
        provider = own_provider or caller_provider or default_provider
        model = pinned_model(platform, r) if own_provider else str(caller_model or "")
        computer = peer_gone_name(provider, _manager(platform))
        if computer:
            # 42-a review round 7: the model it would run on (its caller's,
            # or the default) is one a paired computer no longer shares.
            skipped.append(f"skipped {r.name} ({computer} {PEER_GONE_REASON})")
            continue
        cost = cost_type(platform, provider, model)
        local = cost == COST_FREE
        label = model_words(platform, provider, model)
        if provider.strip().lower() == "mock":
            # v1.395.0 review: the DEMO model answers with scripted words — it
            # counts as "on this PC" (Local only), so it read as a free local
            # member and was tried FIRST. Never routed to.
            skipped.append(f"skipped {r.name} (it would answer with the demo model)")
            continue
        if _coordinator(platform, r):
            skipped.append(f"skipped {r.name} (it hands work out itself)")
            continue
        if allowance.refusal_for(r, engine):
            paused = bool(allowance.paused_sentence(r))
            skipped.append(f"skipped {r.name} ({'it is paused' if paused else 'it used its monthly allowance'})")
            if local:
                local_notes.append("the local member is paused" if paused
                                   else "the local member used its monthly allowance")
            continue
        if provider_ready(platform, provider) is False:
            if local:
                skipped.append(f"skipped {r.name} (its box is not answering)")
                local_notes.append("the local box is not answering")
            else:
                skipped.append(f"skipped {r.name} ({label} is not connected)")
            continue
        rr = records.get(r.name, {}).get(role) or TR.RoleRecord()
        if local:
            box = local_box(platform, provider)
            ok_record = rr.status in (TR.GOOD, TR.UNKNOWN)
            if box == "ok" and ok_record:
                good = rr.status == TR.GOOD
                if good:
                    reason = f"local: good record for {noun}"
                elif rr.runs == 0:
                    reason = f"local: no record yet for {noun}"
                else:
                    reason = f"local: only {rr.runs} {'piece' if rr.runs == 1 else 'pieces'} of {noun} so far"
                cands.append(_Cand(r, 0, (0, 0 if good else 1, -rr.rate, idx), label, True, reason))
                continue
            if box != "ok":
                note = "the local box is busy"
            elif rr.streak >= TR.FAIL_STREAK:
                note = f"the local member failed {noun} {rr.streak} times in a row"
            else:
                note = f"the local member's record for {noun} is not good ({rr.passed} of {rr.runs} passed)"
            local_notes.append(note)
            fall = "its box is busy" if box != "ok" else f"its record is {rr.words()}"
            cands.append(_Cand(r, 3, (3, 0 if ok_record else 1, 1 if box != "ok" else 0, idx), label,
                               True, note=fall))
        elif cost == COST_PLAN:
            acct = _plan_account(platform, r, provider, caller_pin, now, group)
            for s, at_limit in acct.skips:
                if s not in skipped:
                    skipped.append(s)
                if at_limit and s not in limit_skips:
                    limit_skips.append(s)
            if not acct.usable:
                resets.extend(acct.resets)
                limited = limited or acct.limited
                continue
            shown = f"{label} ({acct.name})" if acct.name else label
            cands.append(_Cand(r, 1, (1, acct.peak is None, acct.peak or 0.0, idx), shown, False, acct=acct))
        else:
            if cap <= 0:
                skipped.append(f"skipped {r.name} (pay per use is off: your monthly cap is $0)")
                paid_off = True
                continue
            if spend is None:
                spend = paid_spend_this_month(platform, now)
            if spend >= cap:
                skipped.append(f"skipped {r.name} (this month's pay-per-use spend, ${spend:.2f}, "
                               f"reached your ${cap:.2f} cap)")
                paid_off = True
                continue
            cands.append(_Cand(r, 2, (2, 0, 0.0, idx), label, False,
                               note=f"pay per use: ${spend:.2f} of your ${cap:.2f} monthly cap used"))
    cands.sort(key=lambda c: c.key)
    moved_from = ""
    if passed_over and any(c.record.name == passed_over for c in cands):
        rest = [c for c in cands if c.record.name != passed_over]
        if rest:
            moved_from = passed_over
            cands = rest
        else:
            only = cands[0]
            stay = (f"this work is Local only and no other member on this PC or your network holds {noun}"
                    if local_only else f"nothing else can take {noun} now")
            head = "local" if only.local else only.label
            _note_placed(platform, scope, only)
            return _picked(role, only, f"{head}: this piece failed its check twice here, but {stay}")
    if not cands:
        when = _reset_words(_earliest(resets))
        listed = "; ".join(skipped[:6]) or "nothing on the team can take it"
        lo = " (this work is Local only, so only members on this PC or your network were asked)" if local_only else ""
        # v1.395.0 review: the words say what really stopped it — "near its
        # limit" only when an account was; the pay-per-use limit names its
        # setting (a later retry cannot help a $0 limit).
        refusal = (f"No team member can take {noun} now{lo}: {listed}."
                   + (f" The earliest reset is {when}." if when else "")
                   + (" Nothing was started on an account near its limit." if limited else "")
                   + (f" Pay-per-use members only take work under the monthly limit in {PAY_PLACE}."
                      if paid_off else "")
                   + (" Do this piece yourself, or hand it out again later." if limited
                      else " Do this piece yourself."))
        if limited:
            reason = (f"waited: every cloud account that can take {noun} is near its limit"
                      + (f"; the earliest reset is {when}" if when else ""))
        else:
            reason = f"not started: no team member can take {noun} now"
        return RolePick(role, reason=reason, refusal=refusal, waited=limited)
    top = cands[0]
    _note_placed(platform, scope, top)
    if moved_from:
        why_not = f"this piece failed its check twice on {moved_from}, so it moved up one"
    elif local_notes:
        why_not = local_notes[0]
    else:
        why_not = f"no local member holds {noun}"
    if top.tier == 0:
        reason = f"local: {why_not}" if moved_from else top.reason
    elif top.tier in (1, 2):
        parts = [why_not]
        if top.tier == 2 and top.note:
            parts.append(top.note)
        parts.extend(limit_skips[:2])
        reason = f"{top.label}: " + "; ".join(parts)
    else:
        if moved_from:
            head = why_not
        elif limited:
            head = f"every cloud account that can take {noun} is near its limit"
        else:
            head = f"nothing else can take {noun} now"
        reason = f"local: {head}; {top.note}" if top.note else f"local: {head}"
    return _picked(role, top, reason)


def _note_placed(platform: Any, scope: str, cand: _Cand) -> None:
    """The ledger counts the account a pick pins (v1.395.0 review)."""
    acct = cand.acct
    pin = acct.pin if acct is not None else None
    if pin is not None:
        _placements(platform).note(scope, str(getattr(pin, "profile_id", "") or ""))


def _earliest(resets: list) -> str:
    """The EARLIEST of some ISO instants (parsed — never compared as text),
    as it was given; "" when none parses."""
    from ..harness.build_accounts import _parse

    best: "tuple[Any, str] | None" = None
    for iso in resets:
        when = _parse(iso)
        if when is not None and (best is None or when < best[0]):
            best = (when, str(iso))
    return best[1] if best is not None else ""


def _picked(role: str, cand: _Cand, reason: str) -> RolePick:
    acct = cand.acct
    return RolePick(role, record=cand.record, reason=reason,
                    pin=acct.pin if acct is not None else None,
                    pin_set=bool(acct is not None and acct.pin_set))


def route_for_call(platform: Any, *, role: str, piece: str, session_id: str,
                   helper_parent: Any = None, team: "list[str] | None" = None,
                   team_words: str = "this project's team", team_takes_role: bool = False) -> RolePick:
    """:func:`route_role` for one ``delegate`` / ``spawn_agent`` call: the
    caller's account pin, model and Local only read from where the call runs
    — a coding session's turn (``helper_parent``) or the calling run's own
    row. BLOCKING (the doors call it via ``asyncio.to_thread``, which carries
    the context: the pin and the Local only scope)."""
    from ..iron_proxy.pin import current

    caller_provider = caller_model = ""
    if helper_parent is not None:
        pin = getattr(helper_parent, "pin", None)
        caller_provider = str(getattr(helper_parent, "provider", "") or "")
        caller_model = str(getattr(helper_parent, "model", "") or "")
        local_only = bool(getattr(helper_parent, "local_only", False))
    else:
        pin = current()
        try:
            from ..providers.egress import current_scope

            local_only = bool(current_scope().on)
        except Exception:  # noqa: BLE001
            local_only = False
        try:
            from ..core.db import session_scope
            from ..core.models import Session

            with session_scope(platform.engine) as db:
                row = db.get(Session, session_id)
                if row is not None:
                    caller_provider = str(row.provider or "")
                    caller_model = str(row.model or "")
        except Exception:  # noqa: BLE001
            pass
    return route_role(platform, role, local_only=local_only, caller_pin=pin,
                      caller_provider=caller_provider, caller_model=caller_model,
                      scope=str(session_id or ""), piece=piece, team=team, team_words=team_words,
                      team_takes_role=team_takes_role)


def _user_decided(report: Any) -> bool:
    """A run that ended because the USER declined its plan, or did not answer
    it in time (``runtime.PLAN_DECLINED_RESULT`` / ``PLAN_UNANSWERED_RESULT``)
    — not the member failing at its role."""
    try:
        from .runtime import PLAN_DECLINED_RESULT, PLAN_UNANSWERED_RESULT

        text = str(report or "").lstrip()
        return text.startswith(PLAN_DECLINED_RESULT) or text.startswith(PLAN_UNANSWERED_RESULT)
    except Exception:  # noqa: BLE001
        return False


def _runtime_wrote(report: Any) -> bool:
    """A result the RUNTIME wrote because the model ended silently — its last
    line is a tool's output (``runtime.RUNTIME_WROTE_RESULT``)."""
    try:
        from .runtime import RUNTIME_WROTE_RESULT

        return str(report or "").lstrip().startswith(RUNTIME_WROTE_RESULT)
    except Exception:  # noqa: BLE001
        return True


def _report_flagged(report: Any) -> bool:
    """v1.423.0 review: does a reviewer's report, AS A WHOLE, read like an
    injected instruction — ``computeruse.safety.detect_injection``, the very
    scan the finish check withholds a report from the lead by
    (``harness/finish.FinishCheck._review_text``)? Then neither its verdict
    nor its findings are read: an injected line must not judge anyone's work,
    and findings the lead was never shown could never be answered. Unscannable
    counts as flagged (nothing is read on a guess). Pure; never raises."""
    try:
        from ..computeruse import safety

        return bool(safety.detect_injection(str(report or "")).get("flagged"))
    except Exception:  # noqa: BLE001
        return True


def _low_trust(engine: Any, session_id: str) -> bool:
    """Was the piece's run at LOW trust when it settled — from the door, or
    lowered mid-run by a flagged tool result (v1.298.0)? Read off its row
    (the runtime writes a lowering there). BLOCKING; True when unsure."""
    try:
        from ..core.db import session_scope
        from ..core.models import Session
        from ..core.trust import TRUST_LOW

        with session_scope(engine) as db:
            row = db.get(Session, session_id)
            return row is None or str(getattr(row, "trust", "") or "").strip().lower() == TRUST_LOW
    except Exception:  # noqa: BLE001
        return True


async def note_piece(platform: Any, *, record: Any, role: str, session_id: str, scope: str,
                     piece: str, finished: bool, report: Any = "", provider: str = "",
                     model: str = "", account: str = "", turn: str = "",
                     asked: str = "") -> None:
    """The door's record of one settled piece (``agents/team_record``), off
    the loop: its row; and, for a ``review`` piece, the reviewer's verdict on
    the work it reviewed. Only for a member that HOLDS ``role``. Never
    raises.

    v1.395.0 review:

    * the doors call it only for a run that SETTLED (finished, or ended
      failed by itself) — a run that RAISED failed at the provider, the
      account, the network or a policy, never at its role, and writes no row
      (the doors' ``except`` paths);
    * a run that ended because the USER declined (or did not answer) its plan
      writes no row;
    * the row keeps the ``provider`` / ``model`` it ran on (the record is
      that model's), the ``account`` it was pinned to (the work's account
      group after a restart) and the coding session's REPLY (``turn``: a
      reviewer's verdict judges only its own reply's pieces);
    * a reviewer's verdict is read only from a report the reviewer WROTE (not
      the runtime's no-summary result, whose last line is a tool's output),
      only from its last line (``team_record.verdict_of``), and only when its
      run was not at LOW trust — an injected instruction may have written
      that line, and it must not judge anyone's work, good or bad.

    v1.421.0 (Wave 1, A2): the doors call it for EVERY piece a member works —
    ``role`` is the role asked for, else the one :func:`piece_role` inferred —
    and ``asked`` (``team_record.ASKED_BY_ROLE`` / ``ASKED_BY_NAME``) says
    which; the row also keeps the files the piece's session wrote
    (``team_record.piece_files``, read in the same hop off the loop). Every
    rule above holds for a named piece as for a role's.

    v1.423.0 (Team notes, Phase 1b): a ``review`` piece's report also yields
    its FINDINGS (``agents/team_findings.record_findings``) — under exactly
    the verdict's conditions (finished, written by the reviewer, not at low
    trust), whether or not its last line is a verdict. Review: and never from
    a report that reads AS A WHOLE like an instruction
    (:func:`_report_flagged`, the finish check's own scan) — neither its
    verdict nor its findings.

    Leap 06-a: a piece worked inside a REHEARSAL writes nothing — no row, no
    verdict, no finding. Its writes were held, so "finished" says nothing of
    the member's work, and the team router picks members by this record."""
    import asyncio

    from ..tools import rehearsal as _rehearsal
    from . import team_record as TR

    if record is None or not role or role not in roles_of(record):
        return
    if not finished and _user_decided(report):
        return

    def _write() -> "str | None":
        if _rehearsal.session_is_rehearsal(platform.engine, session_id):
            return None
        return TR.note_run(
            platform.engine, member=record.name, role=role, session_id=session_id,
            scope=scope, piece=piece, finished=finished, provider=provider, model=model,
            account=account, turn=turn, asked=asked,
            files=TR.piece_files(platform.engine, session_id),
        )

    try:
        row = await asyncio.to_thread(_write)
        if role == "review" and finished and row and not _runtime_wrote(report):
            # v1.423.0 review: a report the finish check would WITHHOLD from
            # the lead (it reads like an instruction) gives no verdict and no
            # finding either.
            if not await asyncio.to_thread(_low_trust, platform.engine, session_id) and \
                    not await asyncio.to_thread(_report_flagged, report):
                verdict = TR.verdict_of(report)
                if verdict:
                    await asyncio.to_thread(TR.credit_review, platform.engine, scope=scope,
                                            review_row=row, verdict=verdict)
                # v1.423.0 (Team notes, Phase 1b): the reviewer's FINDINGS
                # become records under exactly the verdict's conditions (a
                # finished run, a report the reviewer wrote, not low trust) —
                # masked, each scanned (a flagged one is dropped) and
                # attributed to the worker whose piece wrote that path
                # (``agents/team_findings``).
                from . import team_findings as TF

                await asyncio.to_thread(TF.record_findings, platform.engine, review_row=row, report=report)
    except Exception:  # noqa: BLE001 — a record never breaks a delegation
        log.debug("model team piece record failed", exc_info=True)


def piece_role(record: Any, *, asked: str = "", team: Any = None, base_type: Any = "") -> tuple[str, str]:
    """``(role, how)`` a member worked one piece as (v1.421.0, Wave 1, A2), or
    ``("", "")`` when the piece writes no row on its record.

    The record used to hold only pieces asked for by ROLE (``role`` /
    ``role:<id>``): a piece the planner handed a member BY NAME — most of a
    coding session's work — was never recorded. Now:

    * ``asked`` (the role the planner named): that role when the member
      HOLDS it (``how`` = ``team_record.ASKED_BY_ROLE``); a role it does not
      hold writes nothing (the v1.395.0 rule: the planner labelled the piece,
      and it is not relabelled);
    * else, NAMED (``how`` = ``team_record.ASKED_BY_NAME``), inside a coding
      session with a team (``team`` = its ``harness/team.TeamTurn``): the
      session's REVIEWER worked as ``review``; a WORKER by what the call
      asked — a read-only base type (``base_type`` in ``harness/helpers.
      READ_ONLY_TYPES``: researcher / reviewer / guide, where Claude Code's
      ``Explore`` / ``Plan`` and Codex's ``explorer`` land) as ``read``,
      otherwise ``code`` when it holds it, else the first role it holds in
      :data:`ROLES` order;
    * outside a session's team: the member's ONLY role when it holds one,
      else the same inference (the inference of a one-role member IS that
      role, so one rule answers both).

    A non-member (no roles) writes nothing. Pure; never raises."""
    from ..harness.helpers import READ_ONLY_TYPES
    from .team_record import ASKED_BY_NAME, ASKED_BY_ROLE

    held = roles_of(record)
    if record is None or not held:
        return "", ""
    if asked:
        return (asked, ASKED_BY_ROLE) if asked in held else ("", "")
    kind = str(getattr(base_type, "value", base_type) or "").strip().lower()

    def _inferred() -> str:
        if kind in READ_ONLY_TYPES and "read" in held:
            return "read"
        if "code" in held:
            return "code"
        return held[0]

    name = str(getattr(record, "name", "") or "")
    session = getattr(team, "team", None) if team is not None else None
    try:
        if session is not None and session.is_reviewer(name) and "review" in held:
            return "review", ASKED_BY_NAME
        if session is not None and session.is_worker(name):
            return _inferred(), ASKED_BY_NAME
    except Exception:  # noqa: BLE001 — a team that cannot be read is no team
        pass
    return _inferred(), ASKED_BY_NAME


def review_task(role: str, task: str) -> str:
    """A ``review`` piece's task with the verdict line asked for
    (``team_record.VERDICT_ASK``); any other piece's unchanged."""
    if role != "review":
        return task
    from .team_record import VERDICT_ASK

    return f"{str(task or '').rstrip()}\n\n{VERDICT_ASK}"


__all__ += [
    "ROLE_NOUNS", "ROLE_PREFIX", "RolePick", "local_box", "note_piece", "paid_spend_this_month",
    "piece_key", "provider_ready", "queued_refusal", "review_task", "role_id", "role_named",
    "route_for_call", "route_role", "run_as_member", "unknown_role_refusal",
    # v1.421.0 (A2)
    "piece_role",
    # v1.395.0 review
    "AccountPick", "PAY_PLACE", "PIECE_PERCENT", "PIECE_TAIL", "PLACED_RECENT_S", "QUESTION_TAIL",
    "UNKNOWN_BURST_MAX",
    "floor_refusal", "named_account", "pay_refusal", "work_group",
    # Next leaps 46-b (R3.31): the look ahead at the account pick and the queue.
    "forecast_move", "queued_account",
    # v1.400.0 (team-first)
    "TEAM_FIRST_LEAD", "TEAM_FIRST_LOCAL_LEAD", "TEAM_FIRST_PIECES", "TEAM_FIRST_TAIL", "TEAM_FIRST_TOOL",
    "team_first_on", "team_first_tool_sentence", "team_first_words", "team_section",
]
