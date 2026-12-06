"""A SKILL FOR ONE CLIENT ONLY (next leaps 19-c, build-out plan R5.10, idea 19;
D-19.2: a job done in a client's folders may become a skill only when it names
no client, or when it is used only in that client's folders).

A skill whose frontmatter says ``client: client_<12 hex>`` (``loader.Skill.
client``) was made from ONE client's work. It reaches a model ONLY in a turn
whose wall says that client's folder is open: ``wall.current()`` read fine
(``ok``), the turn is in exactly that client's folders (``owner ==
"client:<id>"``), and the asker is not another app (``outside``). Anywhere
else it is as if the skill did not exist: never offered, never listed, never
found by a search, never loaded by name. A ``client`` value that is not a
client id (a name typed by hand, a list) is offered NOWHERE: unsure is
closed.

Every door a skill reaches a model by asks :func:`may_offer` (pinned one by
one in ``tests/test_next_leaps_19c_moment.py``):

* the skills offered beside a chat message (``offer.fitting_skills`` and the
  block's own lines, ``offer.offer_block``);
* a coding session's list of skills (``native.session_skills``) and a skill
  found by name for it (``native.find``);
* the model's own ``skill_search`` and ``skill_load`` (``skills/tools``);
* the Guide's catalog and its find-things list (``guide/corpus``,
  ``guide/tools``): the Guide never lists a client's skill.

Every door that NAMES a skill the model chose asks :func:`hidden_dir`, so
another client's chat is never told such a skill exists (the review of
19-c, "close the kind"):

* ``skill_update`` answers exactly as for a skill that is not there;
* ``skill_create`` refuses the name in words that never say a skill has it
  (it never writes over the client's skill either);
* ``tool_script(saved=...)`` (``saved_scripts.read_script``) answers as for
  a skill that is not there;
* a schedule's ``skills`` list (``scheduling/knobs``) answers "unknown
  skill", as for any name the registry does not have.

The OWNER's own screens (the Skills page, Improvements) show every skill: a
client's skill is the owner's to see. The owner's own "/" pick is the owner's
words, like a client the owner names.

Text only, no I/O; never raises (an error is False).
"""

from __future__ import annotations

import logging
from typing import Any, Iterable

log = logging.getLogger(__name__)

_CLIENT = "client:"


def client_of(skill: Any) -> str:
    """The skill's ``client`` as written ("" = everyone's)."""
    try:
        return " ".join(str(getattr(skill, "client", "") or "").split())
    except Exception:  # noqa: BLE001
        return "?"


def may_offer(skill: Any, turn: Any = None) -> bool:
    """May a model in ``turn`` (None = the turn in flight, ``wall.current()``)
    be told about ``skill``? True for a skill with no client; for a client's
    skill, only inside that client's own folders (module docstring). Never
    raises."""
    try:
        cid = client_of(skill)
        if not cid:
            return True
        from ..workmap.clients import CLIENT_ID_RE, TurnWall
        from ..workmap.clients import wall as _wall

        if not CLIENT_ID_RE.match(cid):
            return False
        got = turn if turn is not None else _wall.current()
        if not isinstance(got, TurnWall):
            return False
        return bool(got.ok) and not bool(got.outside) and got.owner == _CLIENT + cid
    except Exception:  # noqa: BLE001 — unsure: not told
        log.debug("a client's skill could not be checked; it is left out", exc_info=True)
        return False


def hidden_dir(skill_dir: Any, turn: Any = None) -> bool:
    """Is the skill kept in ``skill_dir`` (its ``SKILL.md``) one ``turn``
    (None = the turn in flight) may NOT be told about? Read off the file's
    own frontmatter (``client``), so a door that names a skill by its folder
    asks the same question :func:`may_offer` answers. No ``SKILL.md`` = not
    hidden (the caller's own "not there" answer stands). A file that cannot
    be read is hidden: unsure is closed. BLOCKING (one small read); never
    raises."""
    try:
        from pathlib import Path

        from .loader import SKILL_FILE, read_skill_md

        if not (Path(skill_dir) / SKILL_FILE).is_file():
            return False
        meta, _body = read_skill_md(Path(skill_dir))
        raw = meta.get("client") if isinstance(meta, dict) else None
        client = " ".join(str(raw or "").split())[:80] if isinstance(raw, (str, type(None))) else "?"
        return not may_offer(_Named(client), turn)
    except Exception:  # noqa: BLE001 — unsure: hidden
        log.debug("a skill's client could not be read; it is kept from this turn", exc_info=True)
        return True


class _Named:
    __slots__ = ("client",)

    def __init__(self, client: str) -> None:
        self.client = client


def offered(skills: Iterable[Any], turn: Any = None) -> list[Any]:
    """``skills`` less the ones :func:`may_offer` keeps from ``turn``."""
    return [s for s in (skills or ()) if may_offer(s, turn)]


__all__ = ["client_of", "hidden_dir", "may_offer", "offered"]
