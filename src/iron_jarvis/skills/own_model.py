"""YOUR OWN MODEL FOR A SKILL (the skill tryouts plan, release C).

Once a new skill draft did the job 3 of 3 on the work's own model, the night
review tries it three more times on the owner's OWN model (a model on this PC
or their own network, ``providers/local``; never a cloud one): free, local.
At 3 of 3, Improvements offers "Use it for this task next time?" (Yes, use it
/ Not now). Under 3 of 3 there is no offer; the draft's card can say how it
did.

On Yes (:func:`choose`) the skill's own SKILL.md records the model in two
frontmatter keys (:data:`PROVIDER_KEY`, :data:`MODEL_KEY`), as ONE change
record with Undo (Activity › Your day; the ``skill_restore`` kind release 10
made, so Undo puts the file back exactly). From then on (:func:`preferred`)
a chat message or a task whose BEST-fitting skill (``skills/offer
.fitting_skills``, first result) records a model runs on that model, when it
is still reachable and still stays on the owner's network
(``egress.stays_on_this_network``); otherwise the turn keeps its own model,
as before. A coding session, a "/" skill pick and a run that names its own
model are never switched.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

#: The frontmatter keys a chosen model is kept in (two keys: a model name may
#: hold a colon, "qwen3:32b").
PROVIDER_KEY = "own-model-provider"
MODEL_KEY = "own-model"
#: The offer's answers, kept on the draft's tryout record (``own.answer``).
YES, NO = "yes", "no"

#: The words for where a model runs (``egress.model_place``).
PLACE_WORDS = {"this_pc": "on this PC", "network": "on your network"}


class OwnModelRefused(Exception):
    """An answer to the offer that cannot be carried out, in words."""

    def __init__(self, words: str, status: int = 409) -> None:
        super().__init__(words)
        self.words = words
        self.status = status


# --------------------------------------------------------------------------- #
# picking the owner's own model (the night review; BLOCKING)
# --------------------------------------------------------------------------- #
def pick(platform: Any, *, not_this: tuple[str, str] = ("", "")) -> "tuple[str, str] | None":
    """The owner's own model to try a draft on: the first rung of the local
    ladder (``providers/local.local_ladder``: smallest first, or the owner's
    own order) that is connected and stays on their network, and is not the
    work's own model. None when there is none. Never raises."""
    try:
        from ..providers import egress
        from ..providers.local import is_local_provider, local_ladder

        mgr = getattr(platform, "providers", None)
        cfg = getattr(platform, "config", None)
        for rung in local_ladder(mgr, cfg):
            p, m = str(rung.get("provider") or ""), str(rung.get("model") or "")
            if not p or not m or p == "mock" or not is_local_provider(p):
                continue
            if (p, m) == tuple(not_this):
                continue
            if egress.stays_on_this_network(p, mgr, cfg, m):
                return p, m
    except Exception:  # noqa: BLE001
        log.debug("own model: none could be picked", exc_info=True)
    return None


def chosen(platform: Any) -> "tuple[str, str] | None":
    """Release D3: the model the owner named in "Move taught work to"
    (``config.taught_model``, "provider:model"), or None."""
    raw = str(getattr(getattr(platform, "config", None), "taught_model", "") or "").strip()
    provider, sep, model = raw.partition(":")
    return (provider.strip().lower(), model.strip()) if sep and provider.strip() and model.strip() else None


def stays_here(platform: Any, provider: str, model: str) -> bool:
    """Does a call to this model stay on the owner's PC or network? Never
    raises (False)."""
    try:
        from ..providers import egress
        from ..providers.local import is_local_provider

        return bool(is_local_provider(provider) and egress.stays_on_this_network(
            provider, getattr(platform, "providers", None), getattr(platform, "config", None), model))
    except Exception:  # noqa: BLE001
        return False


def target(platform: Any, *, not_this: tuple[str, str] = ("", ""), local_only: bool = False
           ) -> "dict[str, Any] | None":
    """Release D3: the model a TAUGHT skill is tried on and moves to: the one
    the owner named ("Move taught work to") when it is connected, else
    :func:`pick` (their own model on this PC or network). ``{"provider",
    "model", "place", "local"}``; None when there is none, it is the work's
    own model, or the work was Local only and the model is not on the
    owner's network. BLOCKING; never raises."""
    try:
        mgr = getattr(platform, "providers", None)
        named = chosen(platform)
        same_work = named is not None and (named == tuple(not_this) or (
            not not_this[1] and named[0] == str(not_this[0] or "").lower()))
        if named is not None and not same_work:
            available = getattr(mgr, "available", None)
            if not callable(available) or available(named[0]):
                local = stays_here(platform, *named)
                if local or not local_only:
                    return {"provider": named[0], "model": named[1], "local": local,
                            "place": place_words(platform, *named) if local else ""}
        got = pick(platform, not_this=not_this)
        if got is None:
            return None
        return {"provider": got[0], "model": got[1], "local": True, "place": place_words(platform, *got)}
    except Exception:  # noqa: BLE001
        log.debug("own model: no target", exc_info=True)
        return None


def place_words(platform: Any, provider: str, model: str) -> str:
    """"on this PC" / "on your network" ("" when it is neither: never a
    guess). Never raises."""
    try:
        from ..providers import egress

        return PLACE_WORDS.get(egress.model_place(provider, getattr(platform, "providers", None),
                                                  getattr(platform, "config", None), model), "")
    except Exception:  # noqa: BLE001
        return ""


# --------------------------------------------------------------------------- #
# what the skill records, and when a turn uses it
# --------------------------------------------------------------------------- #
def recorded(skill: Any) -> "tuple[str, str] | None":
    """The ``(provider, model)`` a skill's SKILL.md records, or None. Never
    raises (BLOCKING: reads the file)."""
    try:
        from .loader import read_skill_md

        meta, _body = read_skill_md(Path(getattr(skill, "dir")))
        p, m = str(meta.get(PROVIDER_KEY) or "").strip(), str(meta.get(MODEL_KEY) or "").strip()
        return (p, m) if p and m else None
    except Exception:  # noqa: BLE001
        return None


def match_tokens(words: str) -> list[str]:
    """The words of the owner's request the switch compares a new message
    with (``templates.task_tokens`` of the masked words: the repeat rule's own
    words, never a figure or an identifier). Pure."""
    from ..detections.redact import mask
    from ..templates import task_tokens

    return sorted(task_tokens(mask(str(words or ""))))


def preferred(platform: Any, text: str, *, local_only: bool = False) -> "dict[str, str] | None":
    """The model the owner chose (Yes, use it) for a skill whose task ``text``
    IS: the same kind of task by the repeat rule that found the work in the
    first place (``templates.similarity`` of the words >= ``SAME_TASK``,
    against the request the skill was tried on), the skill still added and
    still recording the model (Undo removes it), and that model local,
    connected and on the owner's network now. ``{"provider", "model",
    "skill"}``; None otherwise (the turn keeps its own model). A skill file
    that carries the keys but whose model the owner never chose here never
    switches anything. BLOCKING; never raises."""
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..providers import egress
        from ..providers.local import is_local_provider
        from ..skills.learning_models import SkillProposalRecord as P
        from ..templates import MIN_TOKENS, SAME_TASK, similarity, task_tokens
        from . import tryout as T

        registry = getattr(platform, "skills", None)
        said = task_tokens(str(text or ""))
        if registry is None or len(said) < MIN_TOKENS:
            return None
        with session_scope(platform.engine) as db:
            rows = list(db.exec(select(P).where(P.status == "approved",
                                                P.tryout_json.like('%"answer": "yes"%'))))  # type: ignore[union-attr]
            for r in rows:
                db.expunge(r)
        best: "tuple[float, Any, dict[str, Any]] | None" = None
        for row in rows:
            own = T.load(row.tryout_json).get("own")
            if not isinstance(own, dict) or own.get("answer") != YES:
                continue
            score = similarity(said, frozenset(str(w) for w in own.get("match") or []))
            if score >= SAME_TASK and (best is None or score > best[0]):
                best = (score, row, own)
        if best is None:
            return None
        _score, row, own = best
        skill = registry.get(row.skill_name)
        got = recorded(skill) if skill is not None else None
        if got is None or got != (str(own.get("provider") or ""), str(own.get("model") or "")):
            return None
        p, m = got
        cfg = getattr(platform, "config", None)
        mgr = getattr(platform, "providers", None)
        local = is_local_provider(p) and egress.stays_on_this_network(p, mgr, cfg, m)
        # Release D3: a model off the owner's network only when it is the one
        # they named in "Move taught work to", and never for Local only work.
        if not local and (local_only or (p, m) != chosen(platform)):
            return None
        available = getattr(mgr, "available", None)
        if callable(available) and not available(p):
            return None
        return {"provider": p, "model": m, "skill": str(skill.name)}
    except Exception:  # noqa: BLE001 — a matcher fault switches nothing
        log.debug("own model: no preference read", exc_info=True)
        return None


# --------------------------------------------------------------------------- #
# the owner's answer (BLOCKING)
# --------------------------------------------------------------------------- #
def offered(proposal: Any) -> "dict[str, Any] | None":
    """The offer a draft carries: its own-model tries did the job every
    time and the owner has not answered. None otherwise."""
    from . import tryout as T

    t = T.load(getattr(proposal, "tryout_json", ""))
    own = t.get("own") if isinstance(t.get("own"), dict) else None
    if own is None or not T.own_passed(own) or own.get("answer"):
        return None
    return own


def _answer(platform: Any, proposal_id: str, answer: str) -> tuple[Any, dict[str, Any]]:
    from ..core.db import session_scope
    from ..skills.learning_models import SkillProposalRecord as P
    from . import tryout as T

    with session_scope(platform.engine) as db:
        row = db.get(P, proposal_id)
        if row is None:
            raise OwnModelRefused("That suggestion is gone.", 404)
        own = offered(row)
        if own is None:
            raise OwnModelRefused("That suggestion was already answered.")
        t = T.load(row.tryout_json)
        t["own"] = {**own, "answer": answer}
        row.tryout_json = json.dumps(t)
        db.add(row)
        db.commit()
        db.refresh(row)
        db.expunge(row)
        return row, t["own"]


def decline(platform: Any, proposal_id: str) -> dict[str, Any]:
    """Not now: the offer is not made again for this draft."""
    _answer(platform, proposal_id, NO)
    return {"ok": True, "note": "Kept as it is: the skill uses the model of the chat or task."}


def choose(platform: Any, proposal_id: str) -> dict[str, Any]:
    """Yes, use it: the skill records the owner's own model, as ONE change
    record with Undo. The file is written first; the answer and the record
    are then kept in ONE write that checks the offer is still open (a second
    press, or one made meanwhile, puts the file back and is refused). Refused
    in words when the skill is not added yet, is gone, or the change could
    not be kept: then nothing is changed and the offer stays."""
    from ..core.db import session_scope
    from ..core.ids import new_id
    from ..core.models import PermissionMode, ToolInvocation, UndoJournal
    from ..skills.learning_models import SkillProposalRecord as P
    from ..tools import undo as U
    from ..tools.base import Reversibility
    from . import tryout as T
    from .learning import IMPROVEMENTS_SOURCE, SKILL_CHANGE_TOOL, SKILL_RESTORE
    from .loader import SKILL_FILE, update_frontmatter

    with session_scope(platform.engine) as db:
        row = db.get(P, proposal_id)
        if row is not None:
            db.expunge(row)
    if row is None:
        raise OwnModelRefused("That suggestion is gone.", 404)
    own = offered(row)
    if own is None:
        raise OwnModelRefused("That suggestion was already answered.")
    if row.status != "approved":
        raise OwnModelRefused("Add the skill first; then your own model can be used for it.")
    provider, model = str(own.get("provider") or ""), str(own.get("model") or "")
    local = own.get("local") is not False
    if not local and chosen(platform) != (provider, model):
        raise OwnModelRefused(f"{model} is no longer the model in Move taught work to, so nothing was changed. "
                              "Name it there again to use it for this skill.")
    registry = getattr(platform, "skills", None)
    skill = registry.get(row.skill_name) if registry is not None else None
    home = Path(platform.config.home)
    target = Path(getattr(skill, "dir", "")) / SKILL_FILE if skill is not None else None
    if target is None or not target.is_file() or target.parent.parent != home / "skills":
        raise OwnModelRefused(f"The skill {row.skill_name} is not in your skills any more, so nothing was changed.")
    change_id = new_id("tool")
    before = b""
    try:
        before = target.read_bytes()
        ref = U.save_preimage(home, change_id, before)
        update_frontmatter(target.parent, **{PROVIDER_KEY: provider, MODEL_KEY: model})
        after = target.read_bytes()
        with session_scope(platform.engine) as db:
            live = db.get(P, proposal_id)
            if live is None or live.status != "approved" or offered(live) is None:
                raise OwnModelRefused("That suggestion was already answered.")
            t = T.load(live.tryout_json)
            t["own"] = {**t["own"], "answer": YES}
            live.tryout_json = json.dumps(t)
            db.add(live)
            db.add(ToolInvocation(
                id=change_id, session_id=IMPROVEMENTS_SOURCE, agent_run_id="", tool=SKILL_CHANGE_TOOL,
                args_json=json.dumps({"name": row.skill_name, "provider": provider, "model": model}),
                verdict=PermissionMode.ALLOW, ok=True,
                output=(f"the skill {row.skill_name} now uses your own model {model}" if local
                        else f"the skill {row.skill_name} now uses {model}, the model you chose for taught work"),
                reversibility=Reversibility.REVERSIBLE.value,
            ))
            db.add(UndoJournal(
                action_id=change_id, session_id=IMPROVEMENTS_SOURCE, tool=SKILL_CHANGE_TOOL,
                kind=SKILL_RESTORE, reversible=True, pre_ref=ref,
                pre_inline=json.dumps({"path": str(target), "name": row.skill_name, "existed": True}),
                pre_sha256=U.sha256_bytes(before), post_sha256=U.sha256_bytes(after),
            ))
            db.commit()
    except Exception as exc:  # noqa: BLE001 — nothing half-done: the file back, the offer open
        try:
            if before:
                target.write_bytes(before)
        except OSError:
            pass
        if isinstance(exc, OwnModelRefused):
            raise
        log.warning("own model: the choice could not be kept", exc_info=True)
        raise OwnModelRefused(f"Nothing was changed: the choice could not be kept ({type(exc).__name__}).") from exc
    if registry is not None:
        try:
            registry.repopulate(platform.config.home, getattr(platform.config, "extra_skill_paths", None))
        except Exception:  # noqa: BLE001
            log.warning("own model: the skills could not be read again", exc_info=True)
    where = " ".join(x for x in (model, place_words(platform, provider, model)) if x)
    return {"ok": True, "change_id": change_id,
            "note": f"The skill {row.skill_name} now uses {where}. Undo is in Activity › Your day."}
