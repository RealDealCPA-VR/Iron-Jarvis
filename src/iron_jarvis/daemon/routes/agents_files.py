"""Agent folder, inbox, avatar, and face routes (split flat from :mod:`daemon.routes.agents`)."""

from __future__ import annotations

import asyncio
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from ...agents import faces
from ...agents.files import agent_slug
from ...core.failures import plain_failure
from ...core.logging import get_logger
from ...core.models import AgentType


def _agents_mod():
    from . import agents

    return agents

log = get_logger("daemon.routes.agents")

class AgentFilesInstructions(BaseModel):
    """``PUT /agents/{name}/files/instructions`` — the new AGENTS.md text and
    an optional one-line reason kept on the revision of the previous text."""

    text: str
    reason: str = ""


class AgentFilesNotes(BaseModel):
    """``PUT /agents/{name}/files/notes`` — the whole notebook, replaced."""

    text: str


# --- agent identity: portraits + roster activity (v1.171.0) -----------------
# Storage is BY NAME under <home>/avatars/<slug>.png — the file's existence IS
# the record (no schema change). Module-level pure helpers so tests can drive
# them directly, and so `_generate_avatar_bytes` is monkeypatchable (looked up
# on the module at call time, the `_open_native` pattern from routes/documents).

#: Decoded upload cap — a portrait, not a photo archive.
_AVATAR_MAX_BYTES = 2 * 1024 * 1024
#: Stored portraits are normalized to ≤512px PNG.
_AVATAR_MAX_DIM = 512
#: last_message preview cap (frozen contract: ≤140 chars, plain text).
_PREVIEW_CHARS = 140

_NO_IMAGE_MODEL = (
    # v1.358.0 (integrate, G41): where a person adds the key, never a vault
    # name or an environment variable.
    "no image model is connected — add your Pixio key in Settings › Connections "
    "to make a portrait"
)

_AVATAR_PROMPT = (
    "A friendly square profile avatar portrait for an AI assistant agent "
    "named {name}. {purpose}Minimal flat vector style, bold simple shapes, "
    "dark studio background, centered head-and-shoulders composition, "
    "no text, no watermark."
)

def _avatar_slug(name: str) -> str:
    """One path-safe filename segment that never EATS the identity (v1.153.2).

    v1.297.0: the rule LIVES in ``agents/files.agent_slug`` now — the agent's
    folder, portrait and face key are built from that ONE sanitizer, so the
    three can never disagree. This name is kept for the portrait/face paths
    below and the tests that import it. See ``agent_slug`` for the contract
    (clean lowercase passes verbatim; any touched or case-folded name carries
    a digest of the original; Windows device names get it prefixed).
    """
    return agent_slug(name)


#: Non-whitespace C0/C1 controls (ESC/BEL/NUL survive a whitespace collapse)
#: plus the Unicode bidi controls (U+202E RLO can visually REVERSE a preview,
#: spoofing what the agent appears to have said). Stripped, never rendered.
_PREVIEW_UNSAFE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f"  # C0 (sans \t\n, already collapsed) + DEL + C1
    "\u200e\u200f"  # LRM / RLM
    "\u202a-\u202e"  # LRE / RLE / PDF / LRO / RLO
    "\u2066-\u2069]"  # LRI / RLI / FSI / PDI
)


def _preview_text(text: Any) -> str:
    """Injection-safe one-line preview: whitespace runs (incl. newlines /
    control separators) collapse to single spaces, remaining control and
    bidi-override characters are STRIPPED (a whitespace collapse alone lets
    ESC/BEL/NUL and U+202E through verbatim — measured), clipped to ≤140
    chars. A stored message must never escape into layout or terminal/bidi
    trickery."""
    flat = " ".join(str(text or "").split())
    flat = " ".join(_PREVIEW_UNSAFE.sub("", flat).split())
    if len(flat) <= _PREVIEW_CHARS:
        return flat
    return flat[: _PREVIEW_CHARS - 1].rstrip() + "…"


def _thread_activity(records: Any) -> dict[str, tuple[str, str]]:
    """Newest agent-thread entry per participant key → {key: (iso_at, preview)}.

    ONE pass over already-fetched thread rows (the caller does a single
    ``AgentThreads.list()`` — never N+1 queries). User turns are skipped:
    the roster asks what the AGENT last said, not what was said to it.
    Defensive per-row: one corrupt blob costs that thread's contribution only.
    """
    import json as _json
    from datetime import datetime

    newest: dict[str, tuple[datetime, str, str]] = {}
    for rec in records or []:
        try:
            msgs = _json.loads(getattr(rec, "messages_json", "") or "[]")
        except (TypeError, ValueError):
            continue
        if not isinstance(msgs, list):
            continue
        for m in msgs:
            if not isinstance(m, dict):
                continue
            who = str(m.get("who") or "")
            if not who or who == "user":
                continue
            raw_at = str(m.get("at") or "")
            try:
                at = datetime.fromisoformat(raw_at)
            except ValueError:
                continue
            prev = newest.get(who)
            try:
                is_newer = prev is None or at > prev[0]
            except TypeError:  # naive vs aware timestamps in one store
                is_newer = False
            if is_newer:
                text = m.get("content") or m.get("error") or ""
                newest[who] = (at, raw_at, _preview_text(text))
    return {key: (raw_at, preview) for key, (_at, raw_at, preview) in newest.items()}


def _sniff_image(data: bytes) -> str | None:
    """PNG/JPEG/WebP magic-byte sniff — the CONTENT decides, never the name."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _normalize_avatar_png(data: bytes) -> bytes:
    """Decode + normalize to a ≤512px PNG. Raises on undecodable bytes —
    the caller turns that into an honest 415, never stores garbage."""
    from io import BytesIO

    from PIL import Image

    with Image.open(BytesIO(data)) as im:
        im = im.convert("RGBA")
        im.thumbnail((_AVATAR_MAX_DIM, _AVATAR_MAX_DIM))
        out = BytesIO()
        im.save(out, format="PNG")
    return out.getvalue()


def _generate_avatar_bytes(key: str, prompt: str, *, timeout_seconds: int = 180) -> bytes:
    """Generate ONE portrait through the platform's EXISTING image path —
    the same Pixio API :mod:`iron_jarvis.tools.pixio` speaks (model ids are
    DISCOVERED from ``/api/v1/models``, never invented). SYNC on purpose: the
    avatar route is a sync handler, so this runs in FastAPI's threadpool and
    never blocks the event loop. Raises ``RuntimeError`` with an honest
    message on ANY failure — there is deliberately no placeholder image.
    """
    from ...tools.pixio import _BASE_URL, _default_http, _detail, _http_error, _output_url

    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}

    def _api(method: str, path: str, body: dict | None = None) -> Any:
        resp = _default_http(method, _BASE_URL + path, headers, body)
        status = int(getattr(resp, "status_code", 0) or 0)
        try:
            payload = resp.json()
        except Exception:  # noqa: BLE001 — non-JSON error bodies happen
            payload = {}
        err = _http_error(status, payload if isinstance(payload, dict) else {})
        if err:
            raise RuntimeError(err)
        return payload

    models = _api("GET", "/api/v1/models")
    if isinstance(models, dict):
        models = models.get("models") or models.get("data") or []
    image_models: list[str] = []
    for m in models or []:
        if not isinstance(m, dict):
            continue
        kind = str(m.get("type") or m.get("category") or "").lower()
        model_id = str(m.get("id") or m.get("modelId") or "")
        if model_id and "image" in kind:
            image_models.append(model_id)
    if not image_models:
        raise RuntimeError("no image-capable Pixio model is visible to this account")
    chosen = next(
        (m for m in image_models if "nano-banana" in m),
        next((m for m in image_models if "flux" in m), image_models[0]),
    )

    body = _api(
        "POST",
        "/api/v1/generate",
        {"providerId": "pixio", "modelId": chosen, "params": {"prompt": prompt}},
    )
    body = body if isinstance(body, dict) else {}
    generation_id = str(body.get("contentId") or body.get("id") or "").strip()
    if (
        not generation_id
        or generation_id in (".", "..")
        or ".." in generation_id
        or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", generation_id)
    ):
        raise RuntimeError("Pixio generate returned an invalid generation id")

    deadline = time.monotonic() + max(1, timeout_seconds)
    while True:
        body = _api("GET", f"/api/v1/generations/{quote(generation_id, safe='')}")
        body = body if isinstance(body, dict) else {}
        state = str(body.get("status") or "").lower()
        if state == "succeeded":
            url = _output_url(body)
            if not url:
                raise RuntimeError("generation succeeded but returned no output url")
            from ...media.base import MediaError, fetch_public

            # Public CDN link — SSRF-guarded streaming download with strict byte
            # cap and no auth headers (C13-A10).
            try:
                return fetch_public(url, http=_default_http, max_bytes=_AVATAR_MAX_BYTES)
            except MediaError as exc:
                raise RuntimeError(exc.words) from None
        if state == "failed":
            raise RuntimeError(
                f"generation failed: {_detail(body) or 'no error detail from Pixio'}"
            )
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"generation still '{state or 'pending'}' after {timeout_seconds}s"
            )
        time.sleep(5.0)



def avatar_path(d, name: str) -> Path:
    return d.platform.config.home / "avatars" / f"{_avatar_slug(name)}.png"


def _checked_avatar_path(d, name: str, *, must_exist: bool) -> Path:
    """C20-A8 (P1): Reject symlinks/junctions and verify containment inside
    ``<home>/avatars`` before serving, writing, or unlinking an avatar file."""
    from ...core import pathcase
    from ...kits.script_tools import has_link_or_junction_ancestor, is_link_or_junction

    avatars_dir = d.platform.config.home / "avatars"
    p = avatar_path(d, name)
    if is_link_or_junction(avatars_dir) or is_link_or_junction(p):
        raise HTTPException(status_code=400, detail="portrait path cannot be a link")
    if avatars_dir.exists() and has_link_or_junction_ancestor(p, stop_at=avatars_dir):
        raise HTTPException(status_code=400, detail="portrait path cannot be a link")
    if must_exist and not p.is_file():
        raise HTTPException(status_code=404, detail="no stored portrait for this agent")
    try:
        resolved_dir = avatars_dir.resolve()
        resolved_p = p.resolve()
    except OSError:
        raise HTTPException(status_code=400, detail="portrait path could not be verified") from None
    if not pathcase.within(resolved_p, resolved_dir):
        raise HTTPException(status_code=400, detail="portrait path is outside the avatars folder")
    return p


def face_slug(name: str) -> str:
    return _avatar_slug(name)


def image_key(d) -> str | None:
    """Same key resolution as the creative routes: vault first, env second."""
    try:
        key = d.platform.secrets.get("pixio")
    except Exception:  # noqa: BLE001 — vault miss = not configured
        key = None
    return key or os.environ.get("PIXIO_API_KEY") or None


def register(app: FastAPI, d) -> None:
    """Attach agent folder, inbox, avatar, and face routes in original ``routes/agents.py`` order."""
    # --- The folder (v1.297.0) ----------------------------------------------
    # `<home>/agents/<slug>/`: AGENTS.md (the instructions — the SAME text as
    # the row's system_prompt; an edit here goes THROUGH the registry so the
    # DB mirror and the revision both land), NOTES.md (the notebook) and
    # revisions/. Every disk read is in a sync `def` (threadpool). After the
    # /agents/remote/* block, BEFORE the /agents/{name} catch-alls.

    def _agent_files():
        files = getattr(d.platform.agents_registry, "files", None)
        if files is None:
            raise HTTPException(status_code=503, detail="agent folders are not available")
        return files

    def _folder_record(name: str):
        """The custom agent's record, or the right 404: a builtin type has no
        folder of its own, an unknown name has nothing."""
        rec = d.platform.agents_registry.get(name)
        if rec is not None:
            return rec
        try:
            AgentType(name)
        except ValueError:
            raise HTTPException(status_code=404, detail="unknown agent") from None
        raise HTTPException(
            status_code=404, detail="only your own agents have a folder"
        )

    def _files_view(rec) -> dict[str, Any]:
        files = _agent_files()
        instructions = files.read_instructions(rec.name)
        if instructions is None:
            # A folder that has not been written yet still SHOWS the row's
            # text — the DB is the truth; the file is the copy.
            instructions = rec.system_prompt or ""
        return {
            "name": rec.name,
            "instructions": instructions,
            "notes": files.read_notes(rec.name),
            "revisions": files.list_revisions(rec.name),
            "folder": str(files.folder(rec.name)),
        }

    @app.get("/agents/{name}/files")
    def agent_files(name: str) -> dict[str, Any]:
        """``{name, instructions, notes, revisions: [{id, at, reason, bytes}],
        folder}`` for a custom agent; 404 for a builtin or an unknown name."""
        return _files_view(_folder_record(name))

    @app.put("/agents/{name}/files/instructions")
    def put_agent_instructions(name: str, body: AgentFilesInstructions) -> dict[str, Any]:
        """The same effect as ``PATCH {system_prompt}``, THROUGH the registry:
        the row changes, AGENTS.md follows, and the previous text is kept as
        a revision tagged ``reason``. Answers the files view."""
        rec = _folder_record(name)
        _agent_files()
        reason = " ".join(str(body.reason or "").split()) or "edit"
        updated = d.platform.agents_registry.register(
            rec.name,
            body.text,
            _agents_mod()._json_list(rec.tools_json),
            base_type=rec.base_type,
            description=rec.description,
            provider=rec.provider,
            model=rec.model,
            prompt_reason=reason,
        )
        return _files_view(updated)

    @app.put("/agents/{name}/files/notes")
    def put_agent_notes(name: str, body: AgentFilesNotes) -> dict[str, Any]:
        rec = _folder_record(name)
        _agent_files().write_notes(rec.name, body.text)
        return _files_view(rec)

    @app.get("/agents/{name}/files/revisions/{revision_id}")
    def agent_files_revision(name: str, revision_id: str) -> dict[str, Any]:
        rec = _folder_record(name)
        found = _agent_files().read_revision(rec.name, revision_id)
        if found is None:
            raise HTTPException(status_code=404, detail="unknown revision")
        return found

    @app.post("/agents/{name}/files/revisions/{revision_id}/restore")
    def restore_agent_files_revision(name: str, revision_id: str) -> dict[str, Any]:
        """Put a revision's text back — through the registry, so the row and
        the file agree and the text being replaced is kept as a revision."""
        rec = _folder_record(name)
        found = _agent_files().read_revision(rec.name, revision_id)
        if found is None:
            raise HTTPException(status_code=404, detail="unknown revision")
        updated = d.platform.agents_registry.register(
            rec.name,
            found["text"],
            _agents_mod()._json_list(rec.tools_json),
            base_type=rec.base_type,
            description=rec.description,
            provider=rec.provider,
            model=rec.model,
            prompt_reason=f"restore {found['id']}",
        )
        return _files_view(updated)

    @app.post("/agents/{name}/files/open")
    def open_agent_folder(name: str) -> dict[str, Any]:
        """Show the folder in the OS file manager (it is created if missing,
        so the user never lands on a 'path not found')."""
        rec = _folder_record(name)
        folder = _agent_files().folder(rec.name)
        folder.mkdir(parents=True, exist_ok=True)
        try:
            _agents_mod()._open_folder(str(folder))
        except OSError as exc:
            raise HTTPException(status_code=500, detail=plain_failure("That folder could not be opened.", exc)) from exc
        return {"opened": str(folder)}

    # --- The inbox (v1.296.0) -----------------------------------------------
    # What is waiting for ONE agent: its assignment queue and health. After
    # the /agents/remote/* block (same reason as the portraits below) and
    # BEFORE the /agents/{name} catch-alls, or PATCH/DELETE would swallow it.

    @app.get("/agents/{name}/inbox")
    def agent_inbox(name: str) -> dict[str, Any]:
        """``{assignee, inbox: {queued, claimed, running, blocked, recent},
        health}`` for a builtin type or a custom agent (bare name or
        ``custom:<name>``); 404 for a name nobody answers to."""
        from .assignments import resolve_assignee

        try:
            assignee = resolve_assignee(d, name)
        except HTTPException as exc:
            raise HTTPException(status_code=404, detail=str(exc.detail))
        store = getattr(d.platform, "assignments", None)
        if store is None:
            # v1.358.0 (lane 8E, G76): the canon's words — a queued task, and
            # Iron Jarvis (never "assignments" or "this daemon").
            raise HTTPException(
                status_code=503,
                detail="Queued tasks are not available right now. Restart Iron Jarvis to bring them back.",
            )
        raw = store.inbox(assignee) or {}
        inbox = {
            key: [store.as_dict(r) for r in (raw.get(key) or [])]
            for key in ("queued", "claimed", "running", "blocked", "recent")
        }
        try:
            from ...assignments.health import agent_health

            health = agent_health(d.platform.engine, store, assignee)
        except Exception:  # noqa: BLE001 — the inbox is the job; health is a bonus
            log.debug("agent_health failed for %s", assignee, exc_info=True)
            health = None
        return {"assignee": assignee, "inbox": inbox, "health": health}

    # --- Agent portraits (v1.171.0) -----------------------------------------
    # Registered AFTER the /agents/remote/* block on purpose: /agents/remote/…
    # paths keep their priority for the (pathological) agent name "remote".
    # Works for BUILTIN names and dynamic slugs alike — storage is by name and
    # the file's existence is the whole record.

    @app.get("/agents/{name}/avatar")
    def get_agent_avatar(name: str):
        """The stored portrait's bytes — INLINE disposition (the v1.166 lesson:
        an <img> must render it, not trigger a download). 404 when none."""
        from fastapi.responses import FileResponse

        name = (name or "").strip()
        if not name:
            raise HTTPException(status_code=404, detail="no stored portrait for this agent")
        p = _checked_avatar_path(d, name, must_exist=True)
        return FileResponse(
            str(p),
            media_type="image/png",
            filename=p.name,
            content_disposition_type="inline",
        )

    @app.post("/agents/{name}/avatar")
    def set_agent_avatar(name: str, body: dict) -> dict[str, Any]:
        """Store a portrait: upload (``image_b64``) or generate (``generate``).

        Upload: ≤2MB decoded, PNG/JPEG/WebP sniffed by CONTENT, normalized to
        a ≤512px PNG. Generate: through the platform's existing Pixio image
        path — and when no image model is configured, an HONEST 409 naming
        what's missing. There is deliberately NO placeholder image: a face
        that pretends a portrait exists is the dishonest kind of warmth.

        Sync handler on purpose — the (possibly minutes-long) generation runs
        in FastAPI's threadpool, never on the event loop.
        """
        import base64

        name = (name or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="agent name is required")
        image_b64 = str(body.get("image_b64") or "")
        generate = bool(body.get("generate"))
        if bool(image_b64) == generate:
            raise HTTPException(
                status_code=400, detail="give exactly one of image_b64 or generate"
            )

        if image_b64:
            # Reject on the base64 length BEFORE decoding (4/3 expansion) so an
            # oversized body never gets buffered — the uploads-route pattern.
            approx = (len(image_b64) * 3) // 4
            if approx > _AVATAR_MAX_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail=(
                        f"portrait too large (~{approx // (1024 * 1024)} MB); "
                        "limit is 2 MB"
                    ),
                )
            try:
                data = base64.b64decode(image_b64, validate=False)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=400, detail=plain_failure("That picture could not be read. Choose another file.", exc))
            if len(data) > _AVATAR_MAX_BYTES:
                raise HTTPException(
                    status_code=413, detail="portrait too large; limit is 2 MB"
                )
            source = "upload"
        else:
            from ...providers import egress as _egress

            if bool(getattr(getattr(d.platform, "config", None), "local_only", False)) or _egress.local_only_now():
                raise HTTPException(
                    status_code=409,
                    detail="Local only is on, so cloud portrait generation is turned off. Upload an image instead.",
                )
            key = image_key(d)
            if not key:
                # The honest degradation the wave exists for: say what's
                # missing, never hand back a placeholder.
                raise HTTPException(status_code=409, detail=_NO_IMAGE_MODEL)
            purpose = ""
            try:
                rec = d.platform.agents_registry.get(name)
                if rec is not None and (rec.description or "").strip():
                    purpose = " ".join(str(rec.description).split())[:300]
            except Exception:  # noqa: BLE001 — a purposeless prompt still works
                purpose = ""
            prompt = _AVATAR_PROMPT.format(
                name=name, purpose=f"Its purpose: {purpose}. " if purpose else ""
            )
            try:
                data = _agents_mod()._generate_avatar_bytes(key, prompt)
            except RuntimeError as exc:
                # Configured but failing is a dependency failure, not a
                # conflict — mirrors /creative/publish's 424.
                raise HTTPException(status_code=424, detail=plain_failure("The picture could not be made. Try again, or choose a picture instead.", exc))
            source = "generated"

        if _sniff_image(data) is None:
            raise HTTPException(
                status_code=415,
                detail=(
                    "the image model returned data that is not PNG/JPEG/WebP"
                    if source == "generated"
                    else "not a PNG/JPEG/WebP image"
                ),
            )
        try:
            png = _normalize_avatar_png(data)
        except Exception as exc:  # noqa: BLE001 — decode failure, honest 415
            raise HTTPException(
                status_code=415, detail=plain_failure("That picture could not be read. Choose another file.", exc)
            )
        p = _checked_avatar_path(d, name, must_exist=False)
        p.parent.mkdir(parents=True, exist_ok=True)
        # Atomic publish (the creative-thumbs/backup convention): write a
        # unique temp file beside the target, then os.replace. A concurrent
        # GET (the roster's <img> refetch) must never be served a half-written
        # PNG, and a crash mid-write must not leave a corrupt file that then
        # serves as a "valid" portrait forever.
        import uuid

        tmp = p.parent / f"{p.name}.{uuid.uuid4().hex}.tmp"
        try:
            tmp.write_bytes(png)
            os.replace(tmp, p)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        return {
            "name": name,
            "avatar": f"/agents/{quote(name, safe='')}/avatar",
            "source": source,
            "bytes": len(png),
        }

    @app.delete("/agents/{name}/avatar")
    def delete_agent_avatar(name: str) -> dict[str, Any]:
        name = (name or "").strip()
        if not name:
            raise HTTPException(status_code=404, detail="no stored portrait for this agent")
        p = _checked_avatar_path(d, name, must_exist=True)
        p.unlink()
        return {"removed": name}

    # --- Agent face overrides (v1.180.0) ------------------------------------
    # The drawn face is seeded from the agent's NAME; these routes let the user
    # choose the shape, the eyes and the colour instead. Each field is
    # INDEPENDENT — one set field overrides that one aspect and the rest keep
    # deriving — and an ABSENT field means "derive", never "empty".
    #
    # A stored PORTRAIT still wins over both (the client's precedence, unchanged
    # since v1.171.0): a real picture is a stronger identity than a chosen
    # geometry, and swapping that order would make an upload look like it failed.
    #
    # `async def` + `asyncio.to_thread` for every filesystem step: the daemon is
    # ONE loop and a face read is real blocking IO (v1.153.1).

    @app.get("/agents/faces")
    async def list_agent_faces() -> dict[str, Any]:
        """Every stored override at once, keyed by agent name, plus the allowed
        sets a picker may offer.

        ONE call instead of one per agent: the Setup card renders a face for
        every built-in, dynamic and remote agent it lists, and per-row fetches
        would be N round-trips for a card that is collapsed by default.
        `options` is served rather than hardcoded client-side so the picker can
        never offer a value this daemon would 400.
        """
        try:
            stored = await asyncio.to_thread(faces.list_faces, d.platform.config.home)
        except Exception:  # noqa: BLE001 — an empty map beats a 500; faces derive
            stored = {}
        return {"faces": stored, "options": faces.face_options()}

    @app.get("/agents/{name}/face")
    async def get_agent_face(name: str) -> dict[str, Any]:
        """This agent's override, or ``face: null`` when it derives from its
        name. 200 either way — "no override" is a normal state, not a 404."""
        name = (name or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="agent name is required")
        stored = await asyncio.to_thread(
            faces.read_face, d.platform.config.home, face_slug(name)
        )
        return {"name": name, "face": stored or None, "options": faces.face_options()}

    @app.put("/agents/{name}/face")
    async def set_agent_face(name: str, body: dict) -> dict[str, Any]:
        """Set a partial override. Every field is validated against the
        daemon's allowed set and an invalid value is an HONEST 400 naming the
        field and what it accepts — never a silent default, which would tell
        the user they picked something they did not.

        The write REPLACES the record, so a field left out of the body goes
        back to deriving. That is the whole vocabulary of this endpoint: send
        what should be pinned, DELETE to pin nothing.
        """
        name = (name or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="agent name is required")
        try:
            override = faces.normalize_override(body or {})
        except faces.FaceValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if not override:
            raise HTTPException(
                status_code=400,
                detail=(
                    "give at least one of shape, color or eyes — "
                    f"DELETE /agents/{name}/face resets to the derived face"
                ),
            )
        stored = await asyncio.to_thread(
            faces.write_face,
            d.platform.config.home,
            face_slug(name),
            override,
            name=name,
        )
        return {"name": name, "face": stored}

    @app.delete("/agents/{name}/face")
    async def delete_agent_face(name: str) -> dict[str, Any]:
        """Back to the face the NAME draws.

        Idempotent 200 (unlike the portrait's DELETE, which 404s): "reset" is a
        state the user asked for, and a Reset button that errors on an
        already-derived face reports a failure where nothing failed. `removed`
        says whether a record actually existed, so the caller still knows.
        """
        name = (name or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="agent name is required")
        removed = await asyncio.to_thread(
            faces.delete_face, d.platform.config.home, face_slug(name)
        )
        return {"name": name, "removed": removed, "face": None}

