"""Landing finished media (v1.346.0) — the delivery path LIFTED out of
``tools/pixio.py``'s ``_deliver`` so every provider lands files the same way.

Two copies of a generation: a WORKSPACE file (``media/<provider>/<job>.<ext>``
by default — the pixio tools keep their documented ``pixio/<id>`` folder via
``rel_dir``) that downstream tools and the chat's files rail reach by absolute
path, and a DURABLE copy in the Creative gallery through the artifact sink
(``ArtifactStore.save`` in production: fires ``artifact.generated``, so the
gallery updates live; tagged with the project when the producing context
carries one). The workspace copy is disposable; without the gallery copy a
creation would vanish with the session.

SYNC on purpose: the callers are async and run it through ``asyncio.to_thread``
(a 50 MB video write must not sit on the event loop).
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Callable

from .pixio_http import safe_name

_EXT_CLEAN_RE = re.compile(r"^[A-Za-z0-9]{1,8}$")


def _clean_ext(ext: str) -> str:
    """Sanitize a media file extension to ``.<alnum 1..8>`` (fallback ``.bin``, C9-B13)."""
    raw = str(ext or "").strip()
    if raw.startswith("."):
        raw = raw[1:]
    return f".{raw}" if _EXT_CLEAN_RE.fullmatch(raw) else ".bin"


def _validate_rel_dir(rel_dir: str) -> str:
    """Validate a workspace-relative delivery directory (C9-B13).

    Rejects absolute paths, drive prefixes, backslashes, NUL bytes, and
    ``.``/``..`` traversal segments with ``ValueError``."""
    if not isinstance(rel_dir, str):
        raise ValueError("invalid media delivery directory")
    if (
        not rel_dir
        or rel_dir.startswith("/")
        or "\\" in rel_dir
        or ":" in rel_dir
        or "\x00" in rel_dir
    ):
        raise ValueError(f"unsafe media delivery directory: {rel_dir!r}")
    parts: list[str] = []
    for seg in rel_dir.split("/"):
        if not seg:
            continue
        if seg != seg.strip() or seg.rstrip(". ") in ("", ".", "..") or seg.endswith("."):
            raise ValueError(f"unsafe media delivery directory: {rel_dir!r}")
        parts.append(seg)
    if not parts:
        raise ValueError(f"unsafe media delivery directory: {rel_dir!r}")
    return "/".join(parts)

#: (artifact_name, blob, filename, kind, session_id, *, project_id=...) — the
#: durable gallery sink. ``project_id`` rides as a KEYWORD, and only when the
#: producing context carries one, so a five-arg sink double keeps working.
ArtifactSink = Callable[..., Any]


def deliver(
    data: bytes,
    *,
    kind: str,
    provider: str,
    job_id: str,
    ext: str,
    workspace: Path,
    session_id: str | None,
    project_id: str | None = None,
    artifact_sink: ArtifactSink | None = None,
    rel_dir: str | None = None,
) -> dict[str, Any]:
    """Write ``data`` under the workspace and copy it to the gallery.

    Returns ``{"abs_path", "rel", "artifact", "created"}``: ``abs_path`` is
    the RESOLVED absolute path (chat drops relative ``created_paths`` by
    design, and the workspace itself may be relative); ``rel`` the workspace-
    relative path; ``artifact`` the gallery name ("" when no sink or the sink
    failed — the gallery is a bonus, never a reason to lose the file);
    ``created`` whether THIS call brought the file into existence (a
    re-delivery over an existing file must not be journaled as a creation).
    """
    from ..creative.service import media_kind

    folder = (
        _validate_rel_dir(rel_dir)
        if rel_dir is not None
        else f"media/{safe_name(provider or 'media')}"
    )
    suffix = _clean_ext(ext)
    rel = f"{folder}/{safe_name(job_id)}{suffix}".replace("//", "/")
    ws_root = Path(workspace).resolve()
    dest = (ws_root / rel).resolve()
    if not dest.is_relative_to(ws_root) or dest == ws_root:
        raise ValueError(f"media delivery path escapes workspace: {rel!r}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    existed = dest.exists()
    dest.write_bytes(data)
    artifact = ""
    if artifact_sink is not None:
        try:
            artifact = f"creative-{safe_name(job_id)}"
            sink_kwargs: dict[str, Any] = {}
            if project_id:
                sink_kwargs["project_id"] = project_id
            artifact_sink(
                artifact,
                data,
                dest.name,
                media_kind(dest.name) or kind or "file",
                session_id,
                **sink_kwargs,
            )
        except Exception:  # noqa: BLE001 — the gallery is a bonus, never break delivery
            artifact = ""
    return {"abs_path": str(dest), "rel": rel, "artifact": artifact, "created": not existed}
