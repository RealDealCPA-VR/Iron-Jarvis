"""GITHUB ISSUES INTO TONIGHT: THE PASS AND THE ROUTES (next leaps 26-c,
master plan R3.11; the record and the reads are ``harness/github_issues``).

* :func:`issues_pass` — run by the checks watcher's loop
  (``routes/ci_watch.ci_loop``) after each checks pass, serialized per
  platform: for every folder whose switch is ON and whose next read has come
  (the clock backs off when nothing changes), it reads the repository's open
  issues labelled ``jarvis`` with the user's own ``gh``; each issue not seen
  before is QUEUED as a night task when the signed-in user put the label on
  (D-26.2), else OFFERED. Nothing is read under Emergency stop. Nothing is
  ever written to GitHub.
* ``POST /build/night/issues {folder, on}`` — the folder's switch ("Queue
  issues labelled jarvis"). On is refused in words for a folder that cannot
  have night tasks, has no GitHub remote, or a PC with no GitHub CLI.
* ``POST /build/night/issues/offer {id, queue}`` — an offer's Queue it (the
  issue is read again: still open, still this folder's repository) or Not now
  (never offered again).

The Tonight list's own read (``GET /build/night``) carries ``issues``: each
folder's switch and the offers waiting (:func:`list_part`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from ...harness import github_issues as GI
from ...harness import night as N

log = logging.getLogger(__name__)

#: The folders one pass reads at most (the rest are due at the next pass).
FOLDERS_PER_PASS = 3


class IssueSwitch(BaseModel):
    folder: str = Field(min_length=1, max_length=2000)
    on: bool


class OfferAnswer(BaseModel):
    id: str = Field(min_length=1, max_length=400)
    queue: bool


def list_part(d: Any) -> dict[str, Any]:
    """``issues`` on ``GET /build/night``. BLOCKING (two small reads)."""
    engine = d.platform.engine
    return {"label": GI.LABEL, "folders": GI.watches(engine), "offers": GI.offers(engine)}


def _emergency(d: Any) -> bool:
    from ...agents.orchestrator import emergency_stop_on

    return emergency_stop_on(getattr(d.platform, "config", None))


def _pass_lock(platform: Any) -> asyncio.Lock:
    lock = getattr(platform, "_issues_pass_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        with contextlib.suppress(Exception):
            platform._issues_pass_lock = lock
    return lock


def _read(folder: str, label: str) -> "tuple[GI.Repo, str, list[dict[str, Any]]]":
    """The folder's repository, the signed-in login and the labelled issues.
    BLOCKING; :class:`~iron_jarvis.harness.github_issues.IssueRefused` in
    words."""
    repo = GI.folder_repo(folder)
    if repo is None:
        raise GI.IssueRefused(GI.NO_GITHUB_REMOTE)
    cwd = Path(folder)
    login = GI.signed_in_login(repo, cwd)
    return repo, login, GI.list_labelled(repo, label, cwd)


async def issues_pass(d: Any, at: Any = None) -> dict[str, list[str]]:
    """ONE pass over the switched-on folders whose read has come. Returns
    what it did: ``read`` / ``failed`` folders, ``queued`` task ids,
    ``offered`` issue ids."""
    async with _pass_lock(d.platform):
        out: dict[str, list[str]] = {"read": [], "failed": [], "queued": [], "offered": []}
        if _emergency(d):
            return out
        engine = d.platform.engine
        moment = GI._naive(at) or GI.now()  # noqa: SLF001 — the module's own clock
        due = await asyncio.to_thread(GI.due, engine, moment)
        for watch in due[:FOLDERS_PER_PASS]:
            if _emergency(d):
                break
            try:
                await _read_folder(d, watch, moment, out)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — one folder never stops the pass
                log.warning("reading the GitHub issues of %s failed", watch.get("folder"), exc_info=True)
                await asyncio.to_thread(GI.read_failed, engine, watch["key"], GI.READ_WORDS, moment)
                out["failed"].append(watch["folder"])
        if out["queued"]:
            from .night import wake_night_loop

            wake_night_loop()
        return out


async def _read_folder(d: Any, watch: dict[str, Any], moment: Any, out: dict[str, list[str]]) -> None:
    from .night import _check_folder

    engine = d.platform.engine
    key, folder, label = watch["key"], str(watch["folder"]), str(watch["label"] or GI.LABEL)
    try:
        await _check_folder(folder)
        repo, login, issues = await asyncio.to_thread(_read, folder, label)
    except (GI.IssueRefused, N.NightRefused) as exc:
        await asyncio.to_thread(GI.read_failed, engine, key, str(exc), moment)
        out["failed"].append(folder)
        return
    known = await asyncio.to_thread(GI.seen, engine, [repo.key(i["number"]) for i in issues])
    fresh = [i for i in issues if repo.key(i["number"]) not in known]
    for issue in fresh[:GI.NEW_PER_READ]:
        if _emergency(d):
            break
        who = await asyncio.to_thread(GI.labelled_by, repo, issue["number"], label, Path(folder))
        if who and who.lower() == login.lower():
            # D-26.2: the signed-in user's own label queues it by itself.
            try:
                task = await asyncio.to_thread(GI.queue, engine, folder, repo, issue, who)
            except N.NightRefused as exc:
                # The list is full (or a race queued it): offered, never lost.
                log.info("issue %s was offered, not queued: %s", repo.ref(issue["number"]), exc)
            else:
                out["queued"].append(str(task.get("id") or ""))
                continue
        if await asyncio.to_thread(GI.offer, engine, folder, repo, issue, who or "someone"):
            out["offered"].append(repo.key(issue["number"]))
    await asyncio.to_thread(GI.read_done, engine, key, fresh=bool(fresh), who=login, repo=repo, at=moment)
    out["read"].append(folder)


async def set_switch(d: Any, folder: str, on: bool) -> dict[str, Any]:
    """Turn a folder's "Queue issues labelled jarvis" on (checked: a folder
    night tasks can use, a GitHub remote, the GitHub CLI) or off. Returns the
    folder's switch. :class:`~iron_jarvis.harness.github_issues.IssueRefused`
    or ``NightRefused`` in words."""
    from ...harness import branches as B
    from ...harness import sessions as S
    from .ci_watch import wake_ci_loop
    from .night import _check_folder

    engine = d.platform.engine
    if not on:
        return await asyncio.to_thread(GI.set_watch, engine, S.resolved_folder(folder), False)
    checked = await _check_folder(folder)
    repo = await asyncio.to_thread(GI.folder_repo, checked)
    if repo is None:
        raise GI.IssueRefused(GI.NO_GITHUB_REMOTE)
    if not B.gh_path():
        raise GI.IssueRefused(GI.NO_GH)
    view = await asyncio.to_thread(GI.set_watch, engine, checked, True, repo)
    wake_ci_loop()
    return view


async def answer_offer(d: Any, offer_id: str, queue: bool) -> dict[str, Any]:
    """An offer's Queue it (the issue read again: still open and still this
    folder's repository) or Not now. Returns the task queued, or the offer
    set aside."""
    from .night import _check_folder, queue_issue, wake_night_loop

    engine = d.platform.engine
    rec = await asyncio.to_thread(GI.get_issue_record, engine, offer_id)
    if rec is None or rec["state"] != GI.OFFERED:
        raise GI.IssueRefused(GI.NO_SUCH_OFFER, 404)
    if not queue:
        return {"offer": await asyncio.to_thread(GI.set_aside, engine, offer_id)}
    folder = await _check_folder(rec["folder"])
    repo = await asyncio.to_thread(GI.folder_repo, folder)
    if repo is None or repo.key(rec["number"]) != rec["id"]:
        raise GI.IssueRefused(GI.NO_GITHUB_REMOTE if repo is None else
                              "This folder's repository is no longer the one that issue is in, so it was not queued.")
    task = await asyncio.to_thread(queue_issue, engine, folder, int(rec["number"]), "", who=rec["labelled_by"])
    wake_night_loop()
    return {"task": task}


def register(app: FastAPI, d: Any) -> None:
    def _refused(exc: Exception) -> HTTPException:
        return HTTPException(status_code=int(getattr(exc, "status", 409) or 409), detail=str(exc))

    @app.post("/build/night/issues")
    async def night_issues_switch(body: IssueSwitch) -> dict[str, Any]:
        """A folder's "Queue issues labelled jarvis" switch (off until the
        user turns it on)."""
        try:
            view = await set_switch(d, body.folder.strip(), body.on)
        except (GI.IssueRefused, N.NightRefused) as exc:
            raise _refused(exc) from None
        return {"folder": view, **(await asyncio.to_thread(list_part, d))}

    @app.post("/build/night/issues/offer")
    async def night_issues_offer(body: OfferAnswer) -> dict[str, Any]:
        """An issue labelled by someone else: Queue it, or Not now."""
        try:
            done = await answer_offer(d, body.id.strip(), body.queue)
        except (GI.IssueRefused, N.NightRefused) as exc:
            raise _refused(exc) from None
        return {**done, **(await asyncio.to_thread(list_part, d))}


__all__ = ["FOLDERS_PER_PASS", "IssueSwitch", "OfferAnswer", "answer_offer", "issues_pass", "list_part",
           "register", "set_switch"]
