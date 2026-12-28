"""Creative routes: the gallery, media file serving, Pixio publish/upload.

The gallery lists media ARTIFACTS (pixio generations save into the store via
the artifact sink; screenshots and uploads live there too). File serving
carries proper content-types so the dashboard can render <img>/<video>/<audio>
directly (the token middleware already accepts ?token= for exactly this).
"""

from __future__ import annotations

import base64
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote as _url_quote

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response

from ...core.failures import plain_failure
from ..schemas import (
    CreativeIngestBody,
    CreativeIntakeBody,
    CreativePublishBody,
    CreativeTranscodeBody,
    CreativeUploadBody,
    StudioSayBody,
    StudioStartBody,
)
from ...core.fs_policy import fs_read_ok
from ...creative.service import is_svg, list_media, media_kind, mime_for
from ...terminals.ai_clis import AUTOPILOT_FLAGS

#: Per-CLI "run without permission prompts" LAUNCH FLAGS for studio autopilot.
#: Claude uses --dangerously-skip-permissions: on current Claude Code, Shift+Tab
#: only cycles normal → accept-edits → plan → normal, and "accept edits" STILL
#: prompts on every shell command (python/ffmpeg/curl — exactly what media skills
#: run), so cycling could never reach a truly hands-off mode and a generation
#: stalled at the first command prompt (the "stuck, go to Build" failure). The
#: flag launches Claude genuinely hands-off from boot; its one-time acceptance
#: screen is auto-answered by _engage_claude_automode. Codex ≥0.4x removed
#: --full-auto (launching with it was an instant unknown-argument exit — the
#: studio's "codex failed" report, live-hit 2026-07-18), so it takes its own
#: equivalent flag; same opt-in posture, and codex's sandbox is unreliable on
#: native Windows anyway. It's opt-in (the autopilot toggle) and scoped to the
#: studio's chosen folder.
#:
#: THE TABLE ITSELF now lives with the CLI catalog in ``terminals/ai_clis.py``
#: and rides on every detected CLI record as ``autopilot_flag`` (v1.175.0), so
#: the dashboard renders the exact flag rather than a prose copy that goes
#: stale. Re-exported here under the original name: this module's readers (and
#: tests) have always reached for ``_AUTOPILOT_FLAGS``.
_AUTOPILOT_FLAGS = AUTOPILOT_FLAGS

#: Shift+Tab as a terminal keystroke (CSI Z) — cycles Claude Code's permission
#: mode. The current cycle is: manual → accept-edits → plan → auto → manual.
_SHIFT_TAB = "\x1b[Z"

#: Bracketed-paste markers (DECSET 2004). Wrapping a brief in these tells the TUI
#: "everything between is ONE literal paste" — so a long brief lands intact and no
#: interior byte (or a following Enter) can split it into an orphan fragment. A
#: TUI that supports pasting large text (Claude Code does) enables this mode while
#: its composer is active, which is the only time the studio sends.
_PASTE_BEGIN = "\x1b[200~"
_PASTE_END = "\x1b[201~"

#: Permission-mode banners Claude Code paints (ANSI already stripped by
#: output_tail). CURRENT strings first, older aliases kept so a machine on an
#: earlier Claude still works. Longer alternatives precede their prefixes so the
#: regex prefers "auto-accept edits on" over the "accept edits on" inside it.
_MODE_RE = re.compile(
    r"auto-accept edits on"  # older Claude alias for accept-edits
    r"|accept edits on"  # current: auto-accepts file edits (the mild autopilot)
    r"|bypass permissions on"  # older Claude alias for full-auto
    r"|auto mode on"  # current: full auto, no prompts
    r"|plan mode on"  # read-only planning — NOT an autopilot mode
    r"|manual mode on"  # current default: asks every time
)

#: TRULY hands-off modes — the CLI runs file edits AND shell commands without
#: ever stopping to ask. Media skills run commands (python, ffmpeg, curl), so
#: the studio must reach one of these or a generation stalls at the first
#: command prompt. "accept edits on" is deliberately EXCLUDED: it auto-accepts
#: edits but still prompts on every command (live-hit 2026-07-07 — a PowerShell
#: write blocked on "Do you want to proceed?"). "plan"/"manual" also excluded.
_AUTO_MODES = frozenset({"auto mode on", "bypass permissions on"})

#: The mild mode Shift+Tab hits FIRST in the cycle (manual → accept-edits →
#: plan → auto). We cycle PAST it to full auto, but recognise it so the loop
#: knows it hasn't arrived yet.
_MILD_EDIT_MODES = frozenset({"accept edits on", "auto-accept edits on"})


def latest_claude_mode(tail: str) -> str | None:
    """The MOST RECENT permission-mode banner in the clean tail (the TUI
    repaints the banner each cycle, so the last match wins), or None when no
    banner has been seen (default mode)."""
    last: str | None = None
    for m in _MODE_RE.finditer(tail[-4000:]):
        last = m.group(0)
    return last


#: Painted by Claude Code (and Codex) in the live status bar while a turn is
#: actually RUNNING — the honest "working" signal, vs. guessing from idle time.
_WORKING_MARKER = "esc to interrupt"

#: A shell prompt as the LAST thing in the tail = the CLI has exited back to
#: the shell. PowerShell ("PS C:\...>") and cmd ("C:\...>") shapes.
_PROMPT_AT_END_RE = re.compile(r"(?:^|\n)(?:PS [^\n]*|[A-Za-z]:\\[^\n]*)>\s*$")


#: ConPTY/xterm sequence a program emits when it takes over the ALTERNATE
#: SCREEN BUFFER. This is the one unambiguous "a full-screen TUI is now
#: running" signal available, and it is what the text heuristics below are
#: approximating: shells do not switch buffers, so it cannot false-positive on
#: a shell that is merely echoing. Matched against the RAW scrollback (ANSI
#: intact) — ``output_tail()`` strips exactly this class of sequence.
_ALT_SCREEN_RE = re.compile(rb"\x1b\[\?(?:1049|1047|47)h")

#: Minimum characters a CLI must have painted AFTER its echoed launch command
#: before volume alone counts as readiness.
_READY_BODY_CHARS = 80


def studio_ready(full: str, *, raw: bytes | None = None, command: str = "") -> bool:
    """Has the launched CLI actually come up and started listening?

    The gate matters because a brief typed before the CLI is listening lands in
    the SHELL and runs as a command. Any ONE of these is enough:

    1. a Claude permission-mode banner, or a known TUI marker;
    2. **the alternate screen buffer was entered** (:data:`_ALT_SCREEN_RE`) —
       added v1.147.0, and the only signal here that cannot be faked by a shell;
    3. volume: enough text painted AFTER the echoed launch command, containing
       at least one NEWLINE, with no shell prompt at the end.

    TWO BUGS FIXED IN RULE 3 (v1.147.0), both found from a real captured tail:

    * it used ``full.splitlines()[2:]`` — "drop the banner and the echoed
      command" — which assumes the CLI's output arrives as LINES. A full-screen
      TUI paints with cursor addressing, and PowerShell's PSReadLine repaints
      the prompt line IN PLACE, so a real capture was a single 158-char line:
      ``splitlines()[2:]`` was ``[]``, the body was ``""``, and readiness could
      never trip at all. The composer then waited out the frontend's 45s
      safety-net timer on every launch. Now the body is whatever follows the
      echoed command, measured by length.
    * measuring that repaint noise by length ALONE would be worse than the bug:
      PSReadLine's predictive completions painted 130 characters while the
      shell was still at its prompt, so a pure character count would have
      declared readiness and sent the user's first brief to the SHELL. Hence
      the newline requirement — a repaint never emits one, a program that has
      actually printed something always does.

    ``command`` is the launch line the studio typed; when known, the body is
    taken after its FIRST occurrence (it repeats across repaints).
    """
    low = full.lower()
    if latest_claude_mode(full) or any(
        m in low for m in ("? for shortcuts", "shift+tab", _WORKING_MARKER)
    ):
        return True
    if raw and _ALT_SCREEN_RE.search(raw):
        return True
    body = ""
    cmd = (command or "").strip()
    if cmd and cmd in full:
        body = full.split(cmd, 1)[1]
    else:
        # No command recorded (an older session): fall back to dropping the
        # first line only — never index past the end of a short capture.
        parts = full.strip().splitlines()
        body = "\n".join(parts[1:]) if len(parts) > 1 else ""
    return (
        len(body.strip()) >= _READY_BODY_CHARS
        # NOT ``body.strip()``: stripping removes the very newlines that prove a
        # line break happened. The pairing is "enough content" AND "a line was
        # actually emitted" — shell repaints satisfy the first, never the second.
        and "\n" in body
        # Volume is not readiness when the shell prompt is the LAST thing
        # painted — that is a CLI that errored or quit, not a TUI waiting.
        and not _PROMPT_AT_END_RE.search(full[-300:].rstrip())
    )


def _output_age(session) -> float | None:
    """Seconds since this terminal last printed anything (``None`` = never).

    The freshness input :func:`derive_phase` needs. EVERY caller of
    ``derive_phase`` on a live session must pass it: the tail is APPEND-ONLY, so
    a CLI that crashed mid-turn leaves its last "esc to interrupt" repaint
    sitting in the phase window right next to the shell prompt that replaced it,
    and without this the marker is trusted FOREVER (v1.192.0 — the studio_say
    safety gate read "thinking" for an exited engine and pasted the brief into a
    BARE SHELL, where it ran as a command).
    """
    import time as _time

    loa = getattr(session, "last_output_at", 0.0)
    return max(0.0, _time.monotonic() - loa) if loa else None


def derive_phase(
    full: str, *, ready: bool, output_age: float | None = None
) -> tuple[str, str | None]:
    """The engine's live lifecycle phase from its (ANSI-stripped) output tail.

    Returns ``(phase, status_line)`` where phase is one of:
    ``booting`` (CLI hasn't painted yet), ``thinking`` (a turn is running —
    the TUI shows its esc-to-interrupt status bar), ``exited`` (the CLI quit;
    the LAST thing in the tail is a bare shell prompt — typing another brief
    would run it as a SHELL COMMAND, so callers must refuse), or ``idle``
    (CLI up, waiting for input). ``status_line`` is the CLI's own live
    progress line while thinking (e.g. "✻ Cerebrating… (14s · esc to
    interrupt)"), else None.

    ``output_age`` (seconds since the terminal last printed anything) guards
    "thinking": a running TUI repaints its status bar about once a second, so
    a marker with STALE output is a leftover in the append-only tail, not a
    live turn. ``None`` = unknown → trust the marker.
    """
    if not ready:
        return "booting", None
    window = full[-600:]
    low = window.lower()
    if _WORKING_MARKER in low and (output_age is None or output_age < 6.0):
        # Surface the CLI's own status line — the last line carrying the marker.
        status: str | None = None
        for line in re.split(r"[\r\n]+", window):
            if _WORKING_MARKER in line.lower():
                cleaned = " ".join(line.split()).strip()
                if cleaned:
                    status = cleaned[:140]
        return "thinking", status
    if _PROMPT_AT_END_RE.search(full[-300:].rstrip()):
        return "exited", None
    return "idle", None


#: Never send an automode Shift+Tab within this many seconds of a studio_say —
#: a keystroke landing between a typed brief and its Enter would corrupt it.
_SAY_QUIET_SECONDS = 2.5


#: Claude Code's one-time "--dangerously-skip-permissions" warning screen. We
#: only act when BOTH the warning AND its accept option are on screen, then
#: select "Yes, I accept" (the menu takes number keys — "2" picks option 2).
_BYPASS_WARNING_RE = re.compile(r"bypass permissions|skip permissions|dangerously.skip", re.I)
_BYPASS_ACCEPT_RE = re.compile(r"yes,?\s*i\s*accept|accept.*(risk|responsib)", re.I)


#: Signals that Claude's interactive COMPOSER is up (past boot + any acceptance
#: screen) and ready to accept a brief.
_COMPOSER_MARKERS = ("? for shortcuts", "esc to interrupt", "shift+tab")


def _acceptance_screen_showing(recent_low: str) -> bool:
    """True when the bypass acceptance MENU is the CURRENT screen (both the
    warning and its accept option are in the recent tail window)."""
    return bool(_BYPASS_WARNING_RE.search(recent_low)) and bool(
        _BYPASS_ACCEPT_RE.search(recent_low)
    )


def _engage_claude_automode(session) -> None:
    """Background watcher that confirms Claude is genuinely hands-off and ready.

    Claude launches with ``--dangerously-skip-permissions`` (see _AUTOPILOT_FLAGS)
    — hands-off from boot, but with a ONE-TIME acceptance screen the first time
    it's used. The frontend fires the first brief the instant auto-mode reads
    confirmed, so this thread must NOT confirm it until the real composer is up
    (else the brief lands in the boot/acceptance menu and is eaten). Steps:
    (1) wait for boot, (2) auto-answer the acceptance screen, (3) confirm
    auto-mode only once the composer is up — the flag guarantees the mode, so no
    dependency on exact banner text. Falls back to Shift+Tab cycling for an older
    Claude that doesn't honor the flag. Keystrokes are held out of the
    _SAY_QUIET_SECONDS window so they can never land inside a typed brief."""
    import time

    def quiet() -> bool:
        return time.time() - getattr(session, "_last_say_ts", 0.0) >= _SAY_QUIET_SECONDS

    deadline = time.time() + 90
    accepted = False
    while time.time() < deadline:
        if not session.alive:
            return
        tail = session.output_tail()
        low = tail.lower()
        recent = low[-1500:]  # only the CURRENT screen, not scrolled history
        # Auto-accept the bypass warning while it IS the current screen.
        if not accepted and _acceptance_screen_showing(recent):
            if quiet():
                session.write("2")  # "2. Yes, I accept" — number-key selection
                time.sleep(0.3)
                session.write("\r")
                accepted = True
                time.sleep(2.0)
            else:
                time.sleep(0.4)
            continue
        mode = latest_claude_mode(tail)
        if mode in _AUTO_MODES:
            setattr(session, "_studio_automode", True)  # a real hands-off banner
            return
        composer_up = (mode is not None) or any(m in low for m in _COMPOSER_MARKERS)
        if composer_up and not _acceptance_screen_showing(recent):
            if mode is None:
                # The flag's bypass mode frequently shows no cycleable banner —
                # the composer is up, so trust the flag and confirm now.
                setattr(session, "_studio_automode", True)
                return
            # A NON-auto banner (manual/accept-edits/plan) is showing → the flag
            # didn't put this Claude in bypass; cycle Shift+Tab to reach it.
            break
        time.sleep(0.8)
    # Fallback (older Claude without the flag): cycle Shift+Tab to a hands-off
    # mode, verifying against the repainted banner.
    presses = 0
    while presses < 8:
        if not session.alive or time.time() > deadline + 30:
            return
        if latest_claude_mode(session.output_tail()) in _AUTO_MODES:
            setattr(session, "_studio_automode", True)
            return
        if not quiet():
            time.sleep(0.5)
            continue
        session.write(_SHIFT_TAB)
        presses += 1
        time.sleep(1.8)
    # Last resort: if the composer is clearly up, trust the flag.
    if any(m in session.output_tail().lower() for m in _COMPOSER_MARKERS):
        setattr(session, "_studio_automode", True)


#: Seconds to let a bracketed paste settle in the composer before the SEPARATE
#: Enter that submits it. A "\r" sent too soon (or without bracketing) is
#: captured as a newline inside the paste rather than a submit — or splits a long
#: brief mid-stream — so give the TUI a moment to close the paste first.
_SUBMIT_SETTLE_SECONDS = 0.5


def _type_and_submit(session, text: str) -> None:
    """Insert ``text`` as ONE atomic bracketed paste, then submit it with a
    SEPARATE Enter, and confirm the turn started.

    Bracketed paste is what makes a long brief land INTACT. Written raw, the TUI
    treats a big blob as fast typing and the following Enter can split it
    mid-stream — the bulk lands but the tail is orphaned and submitted as its own
    stray message (the '…elling' of 'storytelling' the user hit). Wrapped in
    \\x1b[200~ … \\x1b[201~ the whole brief is one literal paste no keystroke can
    break. If the turn doesn't start (the Enter was swallowed while the paste
    rendered), NUDGE once more with a lone Enter — never clear or re-type, which
    duplicates/corrupts the brief."""
    import time

    # BASELINE THE MARKER BEFORE TYPING. The tail is APPEND-ONLY, so after any
    # previous turn it still holds hundreds of THAT turn's "esc to interrupt"
    # repaints. A bare ``marker in tail`` confirmation is therefore vacuously
    # true on the first poll of every brief after the first, and the recovery
    # below could never fire — the swallowed brief just sat in the composer and
    # the generation silently never started. Only a marker count ABOVE what was
    # already there proves a NEW turn began. (If more than the 32KB decode
    # window rolls past, old markers scroll out and the count can fall instead
    # of rise; the recovery then sends its one extra Enter, which is a harmless
    # empty submit on a turn that is genuinely running.)
    before = session.output_tail().lower().count(_WORKING_MARKER)
    session.write(_PASTE_BEGIN + text + _PASTE_END)
    time.sleep(_SUBMIT_SETTLE_SECONDS)
    session.write("\r")
    # A real turn paints the "esc to interrupt" bar within ~1-3s; if it doesn't,
    # the submit was swallowed — send exactly one more Enter (a harmless empty
    # submit if it actually did start).
    for _ in range(12):
        time.sleep(0.25)
        if not session.alive:
            return
        if session.output_tail().lower().count(_WORKING_MARKER) > before:
            return
    session.write("\r")


#: Media-generation skills the studio brief points the CLI at when the user
#: picks "Auto" — the CLI (e.g. Claude Code) discovers these from
#: ~/.claude/skills on this machine and routes by description.
_AUTO_SKILL_HINT = (
    "Pick the best media-generation skill you have for what I describe "
    "(pixio-story for narrative video, seedance-storyboard for cinematic "
    "clips, pixio-song for music, pixio-skill for single images/audio/video)."
)

#: The known media skills, for the portable Auto menu (name → one-line role).
_MEDIA_SKILLS = {
    "pixio-story": "narrative multi-shot video",
    "seedance-storyboard": "cinematic clips",
    "pixio-song": "music",
    "pixio-skill": "single images/audio/video",
}


def _portable_skill_line(registry, skill: str) -> str:
    """The brief's skill instruction for a CLI that CANNOT discover skills.

    Only Claude Code auto-loads ~/.claude/skills; "Use your 'X' skill" is
    gibberish to codex/grok (live-hit 2026-07-18 — a codex studio run had no
    idea what the named skill was). Every CLI can READ FILES though, so point
    it at the skill's SKILL.md on disk. Unknown/undiscovered skills degrade to
    the generic hint rather than a dead file path.
    """
    if skill:
        s = registry.get(skill)
        if s is not None:
            return (
                f"Read the file '{s.dir / 'SKILL.md'}' now and follow its "
                "instructions as your playbook for this task."
            )
        return f"Use your '{skill}' skill."  # unknown here; the CLI may know it
    lines = []
    for name, role in _MEDIA_SKILLS.items():
        s = registry.get(name)
        if s is not None:
            lines.append(f"'{name}' for {role}: read {s.dir / 'SKILL.md'}")
    if not lines:
        return _AUTO_SKILL_HINT
    return (
        "Pick the best media-generation playbook for what I describe, then READ "
        "its file and follow it: " + "; ".join(lines) + "."
    )

_MISSING_KEY = (
    "Pixio isn't connected — add your key on the Connections page (or a secret "
    "named 'pixio') to publish media."
)


def register(app: FastAPI, d) -> None:
    """Attach these routes to *app*; ``d`` is the create_app deps object."""

    def _pixio_key() -> str | None:
        try:
            key = d.platform.secrets.get("pixio")
        except Exception:  # noqa: BLE001 — vault miss = not configured
            key = None
        return key or os.environ.get("PIXIO_API_KEY") or None

    # Background media jobs (v1.346.0): what ``generate_media`` handed to the
    # background and how it went. Rows carry the user's OWN file paths and the
    # service's job id — never a key (the job store builds its views so).
    @app.get("/media/jobs")
    def media_jobs(thread_id: str = "", limit: int = 50) -> dict[str, Any]:
        """Media jobs, newest first; ``thread_id`` scopes to one chat."""
        jobs = getattr(d.platform, "media_jobs", None)
        if jobs is None:
            raise HTTPException(status_code=503, detail="Making media is not available right now. Restart Iron Jarvis to bring it back.")
        rows = jobs.list_jobs(thread_id=thread_id.strip(), limit=limit)
        return {"jobs": rows, "count": len(rows)}

    @app.get("/media/jobs/{job_id}")
    def media_job(job_id: str) -> dict[str, Any]:
        """One media job (404 unknown)."""
        jobs = getattr(d.platform, "media_jobs", None)
        if jobs is None:
            raise HTTPException(status_code=503, detail="Making media is not available right now. Restart Iron Jarvis to bring it back.")
        row = jobs.get_job(job_id.strip())
        if row is None:
            raise HTTPException(status_code=404, detail="no such media task")
        return row

    @app.get("/creative/items")
    def creative_items(limit: int = 200, project_id: str = "") -> dict[str, Any]:
        """The gallery: every media artifact, newest first. ``project_id`` scopes
        to one project's creations (its workspace Media view)."""
        items = list_media(
            d.platform, limit=limit, project_id=(project_id.strip() or None)
        )
        return {"items": items, "count": len(items)}

    # `{name:path}` (not `{name}`): artifact names may legitimately contain
    # slashes (computer-use screenshots do) — a plain segment param 404s them.
    # Traversal-safe regardless: the store slugifies names into ONE segment.
    @app.delete("/creative/items/{name:path}")
    def creative_delete(name: str) -> dict[str, Any]:
        """Remove a gallery artifact for good — every stored version plus its
        records. GALLERY ARTIFACTS ONLY: there is deliberately no delete-by-
        filesystem-path anywhere in the daemon."""
        if not d.platform.artifacts.delete(name):
            raise HTTPException(status_code=404, detail="no such media")
        return {"deleted": name}

    def _media_file_response(path: Path) -> FileResponse:
        """Serve a media file with ``X-Content-Type-Options: nosniff`` and, for
        SVG/SVGZ active content, sandbox CSP + attachment disposition so opening
        the URL in a browser tab cannot execute same-origin script (C12-B7)."""
        headers = {"X-Content-Type-Options": "nosniff"}
        if is_svg(path.name):
            headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
            return FileResponse(
                path,
                media_type=mime_for(path.name),
                filename=path.name,
                content_disposition_type="attachment",
                headers=headers,
            )
        return FileResponse(path, media_type=mime_for(path.name), headers=headers)

    @app.get("/creative/file/{name:path}")
    def creative_file(name: str, version: int | None = None):
        """Serve one gallery item's bytes with its real content-type.
        <img src>/<video src> can't send an Authorization header — the token
        middleware accepts ?token= (same pattern as the /events WebSocket)."""
        path = d.platform.artifacts.version_path(name, version)
        if path is None or not path.is_file():
            raise HTTPException(status_code=404, detail="no such media")
        if media_kind(path.name) is None:
            raise HTTPException(status_code=415, detail="not a media artifact")
        return _media_file_response(path)

    def _resolve_local_media_path(raw_path: str, *, require_kind: str | None = None) -> Path:
        """Validate a local media path without probing UNC/device paths before
        policy checks, and resolve symlinks before checking media extension
        (C10-B3)."""
        from ...tools.base import _network_spelling

        raw = (raw_path or "").strip()
        p = Path(raw)
        if _network_spelling(raw):
            kind_raw = media_kind(p.name)
            if require_kind is None and kind_raw is None:
                raise HTTPException(status_code=415, detail="not a media file")
            ok, reason = fs_read_ok(raw)
            if not ok:
                raise HTTPException(status_code=403, detail=f"blocked: {reason}")
            raise HTTPException(status_code=403, detail="blocked: network or device path is not allowed")
        if not p.is_absolute():
            raise HTTPException(status_code=400, detail="absolute path required")
        if require_kind is None and media_kind(p.name) is None:
            raise HTTPException(status_code=415, detail="not a media file")
        ok, reason = fs_read_ok(str(p))
        if not ok:
            raise HTTPException(status_code=403, detail=f"blocked: {reason}")
        try:
            resolved = p.resolve(strict=True)
        except OSError:
            raise HTTPException(status_code=404, detail="no such file") from None
        if not resolved.is_file():
            raise HTTPException(status_code=404, detail="no such file")
        ok2, reason2 = fs_read_ok(str(resolved))
        if not ok2:
            raise HTTPException(status_code=403, detail=f"blocked: {reason2}")
        actual_kind = media_kind(resolved.name)
        if require_kind is not None:
            if actual_kind != require_kind:
                raise HTTPException(status_code=415, detail=f"not a {require_kind} file")
        elif actual_kind is None:
            raise HTTPException(status_code=415, detail="not a media file")
        return resolved

    def _read_bounded_media(
        target: Path,
        max_bytes: int,
        *,
        too_large_detail: str = "file too large to publish (200MB max)",
    ) -> bytes:
        chunks: list[bytes] = []
        total = 0
        with open(target, "rb") as fh:
            while True:
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise HTTPException(status_code=413, detail=too_large_detail)
                chunks.append(chunk)
        return b"".join(chunks)

    @app.get("/creative/thumb")
    def creative_thumb(path: str = "", name: str = "", version: int | None = None):
        """A small cached JPEG preview for any media item — gallery artifact
        (``name``) or local file (``path``). 404 = no thumbnail possible
        (audio/SVG/no-ffmpeg): the UI falls back to the original or a glyph."""
        from ...creative.service import thumbnail_for

        if bool(path.strip()) == bool(name.strip()):
            raise HTTPException(status_code=400, detail="give exactly one of path or name")
        if name.strip():
            p = d.platform.artifacts.version_path(name.strip(), version)
            if p is None or not p.is_file():
                raise HTTPException(status_code=404, detail="no such media")
        else:
            p = _resolve_local_media_path(path)
        thumb = thumbnail_for(d.platform, p)
        if thumb is None:
            raise HTTPException(status_code=404, detail="no thumbnail for this file")
        # Serve BYTES, not the path (v1.123.1): FileResponse streams the cache
        # file lazily, and on Windows a concurrent request atomically
        # publishing the SAME key (os.replace) collides with that open handle —
        # a sharing-violation PermissionError in the response path. Thumbs are
        # tiny; a whole-file read with a short retry closes the race, and
        # os.replace's atomicity guarantees every read sees a complete JPEG.
        import time as _time

        for attempt in range(5):
            try:
                return Response(content=thumb.read_bytes(), media_type="image/jpeg")
            except OSError:
                if attempt == 4:
                    raise HTTPException(
                        status_code=503, detail="thumbnail cache busy — retry"
                    )
                _time.sleep(0.03)

    @app.get("/creative/file-by-path")
    def creative_file_by_path(path: str):
        """Serve a LOCAL media file (chat replies embed generated media by its
        absolute workspace path). Media extensions only + the fs policy guard —
        never a vault key or arbitrary file."""
        resolved = _resolve_local_media_path(path)
        return _media_file_response(resolved)

    def _resolve_media_source(name: str, path: str, version: int | None) -> Path:
        """Resolve exactly one of (gallery name, local path) to a readable video
        file — the shared front-door for /creative/playable and /creative/transcode."""
        sources = [bool(name.strip()), bool(path.strip())]
        if sum(sources) != 1:
            raise HTTPException(status_code=400, detail="give exactly one of name or path")
        if name.strip():
            p = d.platform.artifacts.version_path(name.strip(), version)
            if p is None or not p.is_file():
                raise HTTPException(status_code=404, detail="no such media")
            if media_kind(p.name) != "video":
                raise HTTPException(status_code=415, detail="not a video file")
            return p
        return _resolve_local_media_path(path, require_kind="video")

    @app.get("/creative/playable")
    def creative_playable(path: str = "", name: str = "", version: int | None = None):
        """Is this video broadly playable (Windows Media Player / <video>)? Lets
        the UI show a 'Make playable' button only when the encoding needs it."""
        from ...creative.service import video_playability

        p = _resolve_media_source(name, path, version)
        return video_playability(p)

    @app.post("/creative/transcode")
    def creative_transcode(body: CreativeTranscodeBody) -> dict[str, Any]:
        """Re-encode a video to a universally-playable MP4 (H.264 / yuv420p /
        +faststart) — the cure for 'can't open, unsupported encoding 0x80004005'.
        A local file gets a '<name>.playable.mp4' sibling in the same folder (so
        it's right there when you open the folder); a gallery item becomes a new
        gallery artifact. Honest 424 when ffmpeg isn't installed."""
        from ...core.fs_policy import fs_path_allowed, is_protected_path
        from ...creative.service import ffmpeg_exe, transcode_to_playable

        # Validate the request (400/415/403/404) BEFORE the capability check, so a
        # malformed request always reads 400 regardless of whether ffmpeg exists.
        src = _resolve_media_source(body.name, body.path, body.version)
        if ffmpeg_exe() is None:
            raise HTTPException(
                status_code=424,
                detail="ffmpeg isn't available — install it (winget install Gyan.FFmpeg) to make videos playable.",
            )
        if body.path.strip():
            # Local file → a playable sibling next to it (must be an allowed,
            # non-protected write target).
            dst = src.with_name(f"{src.stem}.playable.mp4")
            if is_protected_path(str(dst)) or not fs_path_allowed(str(dst)):
                raise HTTPException(status_code=403, detail="cannot write next to that file")
            try:
                transcode_to_playable(src, dst)
            except RuntimeError as exc:
                raise HTTPException(status_code=422, detail=plain_failure("That file could not be converted.", exc))
            return {
                "path": str(dst),
                "filename": dst.name,
                "url": f"/creative/file-by-path?path={_url_quote(str(dst), safe='')}",
            }
        # Gallery item → transcode into a unique temp file, then save as a new artifact (C12-B14).
        import tempfile

        with tempfile.NamedTemporaryFile(
            prefix="ij-playable-", suffix=".mp4", delete=False
        ) as fh:
            tmp = Path(fh.name)
        try:
            transcode_to_playable(src, tmp)
            blob = tmp.read_bytes()
        except RuntimeError as exc:
            raise HTTPException(status_code=422, detail=plain_failure("That file could not be converted.", exc))
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        new_name = f"{body.name.strip()}-playable"
        rec = d.platform.artifacts.save(
            new_name, blob, kind="video", filename=f"{new_name}.mp4"
        )
        saved_name = getattr(rec, "name", new_name)
        return {
            "name": saved_name,
            "filename": f"{new_name}.mp4",
            "url": f"/creative/file/{_url_quote(str(saved_name), safe='/')}",
        }

    #: Sensible clarifying questions when no real model is connected (or as a
    #: fallback). Answering these folds concrete direction into the brief.
    _DEFAULT_INTAKE = [
        {"key": "duration", "label": "How long should it be?",
         "options": ["5 seconds", "10 seconds", "15 seconds", "30 seconds"], "allow_custom": True},
        {"key": "style", "label": "What visual style?",
         "options": ["Cinematic", "Photorealistic", "Anime", "3D render", "Illustrated", "Minimal"], "allow_custom": True},
        {"key": "aspect", "label": "Aspect ratio?",
         "options": ["16:9 (landscape)", "9:16 (vertical)", "1:1 (square)"], "allow_custom": True},
        {"key": "mood", "label": "Mood / tone?",
         "options": ["Upbeat", "Dramatic", "Calm", "Playful", "Epic"], "allow_custom": True},
    ]

    @app.post("/creative/intake")
    async def creative_intake(body: CreativeIntakeBody) -> dict[str, Any]:
        """Propose a few targeted questions (duration, style, aspect, mood, …) to
        sharpen a brief BEFORE generating — answers fold in for far better
        results. Uses the connected model when there is one; always falls back to
        a sensible default set so the step works offline."""
        brief = (body.brief or "").strip()
        if not brief:
            raise HTTPException(status_code=400, detail="brief is required")
        provider = (body.provider or "").strip() or d.platform.config.default_provider
        model = (body.model or "").strip() or d.platform.config.default_model
        # No real model? Return the defaults rather than failing the step.
        from ...providers.adapters.mock import MockLLMAdapter

        try:
            adapter = d.platform.providers.get(provider, model)
        except Exception:  # noqa: BLE001 — provider unavailable → defaults
            adapter = None
        if adapter is None or isinstance(adapter, MockLLMAdapter):
            return {"questions": _DEFAULT_INTAKE, "source": "default"}

        import json as _json

        from ...providers.adapters.base import LLMMessage

        skill_note = f" The chosen tool/skill is '{body.skill.strip()}'." if body.skill.strip() else ""
        system = (
            "You help refine a MEDIA GENERATION brief (image/video/music). Given "
            "the brief, return 3-5 SHORT clarifying questions that would most "
            "improve the result — things like duration, visual style, aspect "
            "ratio, mood, or key subject details. Respond with ONLY JSON of the "
            'form {"questions":[{"key":"duration","label":"How long?",'
            '"options":["5 seconds","10 seconds"],"allow_custom":true}]}. '
            "Keep each label under 8 words and give 3-6 quick options each."
        )
        try:
            resp, _p, _m = await d._one_shot_complete(
                provider,
                adapter,
                system=system,
                messages=[LLMMessage(role="user", content=f"Brief: {brief}.{skill_note}")],
            )
            text = resp.text or ""
            start, end = text.find("{"), text.rfind("}")
            data = _json.loads(text[start : end + 1]) if start != -1 and end > start else {}
            questions = data.get("questions")
            if isinstance(questions, list) and questions:
                clean = []
                for q in questions[:6]:
                    if not isinstance(q, dict) or not q.get("label"):
                        continue
                    clean.append({
                        "key": str(q.get("key") or q.get("label"))[:40],
                        "label": str(q["label"])[:120],
                        "options": [str(o)[:60] for o in (q.get("options") or [])][:8],
                        "allow_custom": bool(q.get("allow_custom", True)),
                    })
                if clean:
                    return {"questions": clean, "source": "model", "model": _m}
        except Exception:  # noqa: BLE001 — any failure → the reliable defaults
            pass
        return {"questions": _DEFAULT_INTAKE, "source": "default"}

    @app.post("/creative/publish")
    async def creative_publish(body: CreativePublishBody) -> dict[str, Any]:
        """Publish media to Pixio's CDN → a clean, PERMANENT, PUBLIC url usable
        directly in generation params. Source: gallery name, local path, or a
        remote url to mirror. Honest 424 when Pixio isn't connected."""
        import asyncio

        from ...media.pixio_http import local_upload_problem
        from ...tools.base import _network_spelling
        from ...tools.pixio import PixioUploadTool, client_wall_upload_problem, pixio_publish

        key = await asyncio.to_thread(_pixio_key)
        if not key:
            raise HTTPException(status_code=424, detail=_MISSING_KEY)
        sources = [bool(body.name.strip()), bool(body.path.strip()), bool(body.url.strip())]
        if sum(sources) != 1:
            raise HTTPException(
                status_code=400, detail="give exactly one of name, path, or url"
            )
        endpoint = "images" if body.endpoint == "images" else "media"
        max_upload = PixioUploadTool._MAX_UPLOAD
        try:
            if body.url.strip():
                url = await asyncio.to_thread(
                    pixio_publish, key, url=body.url.strip(), endpoint=endpoint
                )
                return {"url": url}

            def _validate_and_publish_file() -> str:
                if body.name.strip():
                    p = d.platform.artifacts.version_path(body.name.strip(), body.version)
                    if p is None:
                        raise HTTPException(status_code=404, detail="no such media")
                    try:
                        resolved = p.resolve(strict=True)
                    except OSError:
                        raise HTTPException(status_code=404, detail="no such media") from None
                    if not resolved.is_file():
                        raise HTTPException(status_code=404, detail="no such media")
                    if media_kind(resolved.name) is None:
                        raise HTTPException(
                            status_code=415,
                            detail="only image/video/audio may be published to the public CDN",
                        )
                    wall_err = client_wall_upload_problem(p, resolved, engine=d.platform.engine)
                    if wall_err:
                        raise HTTPException(status_code=403, detail=wall_err)
                    if resolved.stat().st_size > max_upload:
                        raise HTTPException(
                            status_code=413, detail="file too large to publish (200MB max)"
                        )
                else:
                    raw = body.path.strip()
                    p = Path(raw)
                    if _network_spelling(raw):
                        if media_kind(p.name) is None:
                            raise HTTPException(
                                status_code=415,
                                detail="only image/video/audio may be published to the public CDN",
                            )
                        ok_net, reason_net = fs_read_ok(raw)
                        if not ok_net:
                            raise HTTPException(status_code=403, detail=f"blocked: {reason_net}")
                        raise HTTPException(
                            status_code=403,
                            detail="blocked: network or device path is not allowed",
                        )
                    if not p.is_absolute():
                        raise HTTPException(status_code=404, detail="no such file")
                    # Route through shared local_upload_problem() with engine so
                    # symlinks, media_kind, and Client Wall are enforced (C10-B3, C13-B6).
                    problem = local_upload_problem(
                        raw, state=True, max_bytes=max_upload, engine=d.platform.engine
                    )
                    if problem:
                        if "file too large" in problem:
                            raise HTTPException(
                                status_code=413,
                                detail="file too large to publish (200MB max)",
                            )
                        if "not a media file" in problem:
                            raise HTTPException(
                                status_code=415,
                                detail="only image/video/audio may be published to the public CDN",
                            )
                        if problem.startswith("blocked:"):
                            raise HTTPException(status_code=403, detail=problem)
                        raise HTTPException(status_code=404, detail="no such file")
                    try:
                        resolved = p.resolve(strict=True)
                    except OSError:
                        raise HTTPException(status_code=404, detail="no such file") from None
                    if media_kind(resolved.name) is None:
                        raise HTTPException(
                            status_code=415,
                            detail="only image/video/audio may be published to the public CDN",
                        )
                    ok_res, reason_res = fs_read_ok(str(resolved))
                    if not ok_res:
                        raise HTTPException(status_code=403, detail=f"blocked: {reason_res}")
                blob = _read_bounded_media(resolved, max_upload)
                return pixio_publish(
                    key,
                    blob=blob,
                    filename=resolved.name,
                    mime=mime_for(resolved.name),
                    endpoint=endpoint,
                )

            url = await asyncio.to_thread(_validate_and_publish_file)
            return {"url": url}
        except RuntimeError as exc:  # honest Pixio-side failure
            raise HTTPException(status_code=424, detail=plain_failure("Publishing did not finish. Try again.", exc))

    # --- Creative Studio: drive an AI CLI from the Creative page -----------
    # The user's real creative workflow is a CLI (Claude Code + the pixio
    # skills). The studio opens a MANAGED terminal (it appears on the Build
    # page like any other), launches the chosen CLI in the chosen destination
    # folder, and relays chat-style messages into it.

    @app.post("/creative/studio/start")
    def studio_start(body: StudioStartBody) -> dict[str, Any]:
        import shlex as _shlex

        from ...core.fs_policy import is_protected_path
        from ...sandbox.native import build_env
        from ...terminals.ai_clis import detect_ai_clis
        from ...tools.base import _network_spelling
        from ...workmap.clients import store as client_store
        from ...workmap.clients import wall

        raw_cwd = (body.cwd or "").strip()
        if not raw_cwd:
            raise HTTPException(status_code=400, detail="cwd must be an existing folder")
        # C13-B6: reject UNC/device spellings purely by text BEFORE any disk probe.
        if _network_spelling(raw_cwd):
            raise HTTPException(
                status_code=403,
                detail="blocked: network or device path is not allowed",
            )
        cwd = Path(raw_cwd)
        if not cwd.is_absolute():
            raise HTTPException(status_code=400, detail="cwd must be an existing folder")
        home_resolved = Path(d.platform.config.home).resolve()

        def _is_home_or_protected(candidate: Path) -> bool:
            if is_protected_path(candidate):
                return True
            try:
                cand_res = candidate.resolve(strict=False)
            except OSError:
                return True
            return cand_res == home_resolved or cand_res.is_relative_to(home_resolved)

        if _is_home_or_protected(cwd):
            raise HTTPException(
                status_code=403,
                detail="blocked: that folder is protected and cannot be opened in Studio",
            )
        ok_cwd, reason_cwd = fs_read_ok(str(cwd))
        if not ok_cwd:
            raise HTTPException(status_code=403, detail=f"blocked: {reason_cwd}")
        try:
            resolved_cwd = cwd.resolve(strict=True)
        except OSError:
            raise HTTPException(status_code=400, detail="cwd must be an existing folder") from None
        if not resolved_cwd.is_dir():
            raise HTTPException(status_code=400, detail="cwd must be an existing folder")
        if _network_spelling(str(resolved_cwd)):
            raise HTTPException(
                status_code=403,
                detail="blocked: network or device path is not allowed",
            )
        if _is_home_or_protected(resolved_cwd):
            raise HTTPException(
                status_code=403,
                detail="blocked: that folder is protected and cannot be opened in Studio",
            )
        ok_res, reason_res = fs_read_ok(str(resolved_cwd))
        if not ok_res:
            raise HTTPException(status_code=403, detail=f"blocked: {reason_res}")
        if not wall.on_owner_screen():
            turn = wall.current()
            if not getattr(turn, "ok", False):
                raise HTTPException(
                    status_code=403,
                    detail="blocked: Client Wall could not be verified for that folder",
                )
            try:
                cmap = client_store.load_wall_map(d.platform.engine)
            except Exception:  # noqa: BLE001 — fail closed
                raise HTTPException(
                    status_code=403,
                    detail="blocked: Client Wall could not be read for that folder",
                ) from None
            for cand in (cwd, resolved_cwd):
                if not wall.may_tell(turn, cmap, folder=str(cand), title=cand.name):
                    raise HTTPException(
                        status_code=403,
                        detail="blocked: that folder belongs to a client and cannot be opened in Studio",
                    )
        cli = next((c for c in detect_ai_clis() if c["id"] == body.cli), None)
        if cli is None:
            raise HTTPException(status_code=404, detail=f"unknown CLI '{body.cli}'")
        if not cli.get("installed"):
            raise HTTPException(
                status_code=424,
                detail=f"{cli['label']} isn't installed on this machine ({cli['url']})",
            )
        command = str(cli["command"]).strip()
        # Detection searches BEYOND the shell's PATH (~/.grok/bin, npm shims…)
        # — when the bare command wouldn't resolve in the spawned shell, launch
        # via the resolved executable instead of typing a name that errors.
        import shutil as _shutil

        exe = command.split()[0] if command else command
        def _has_control_chars(s: str) -> bool:
            return any(ord(ch) < 32 or ch in ("\x7f", "\u0085", "\u2028", "\u2029") for ch in s)

        if cli.get("path") and _shutil.which(exe) is None:
            rest = command[len(exe):]
            resolved = str(cli["path"])
            if _has_control_chars(resolved):
                raise HTTPException(
                    status_code=400,
                    detail="blocked: CLI executable path contains invalid control characters",
                )
            if os.name == "nt":
                # Windows PowerShell 5.1 treats ASCII ' AND Unicode curly single
                # quotes (\u2018-\u201b) as single-quote string delimiters; double all 5.
                safe_resolved = resolved
                for q_char in ("'", "\u2018", "\u2019", "\u201a", "\u201b"):
                    safe_resolved = safe_resolved.replace(q_char, q_char + q_char)
                command = f"& '{safe_resolved}'{rest}"
            else:
                command = f"{_shlex.quote(resolved)}{rest}"
        flag = _AUTOPILOT_FLAGS.get(body.cli, "") if body.autopilot else ""
        if flag:
            command = f"{command} {flag}"
        if _has_control_chars(command):
            raise HTTPException(
                status_code=400,
                detail="blocked: CLI launch command contains invalid control characters",
            )
        # Scrub daemon secrets before injecting only the vaulted PIXIO_API_KEY
        # so the spawned Studio terminal never inherits unscrubbed daemon env (C13-B6).
        env = build_env()
        key = _pixio_key()
        if key:
            env["PIXIO_API_KEY"] = key
        try:
            session = d.platform.terminals.create(cwd=str(resolved_cwd), env=env)
        except RuntimeError as exc:  # session cap reached
            raise HTTPException(status_code=429, detail=plain_failure("Too many terminals are open. Close one and try again.", exc))
        # CRITICAL: the studio drives this terminal purely over HTTP — no Build
        # WebSocket is attached — so start the background reader NOW, before the
        # CLI prints anything. Without it the output is never consumed: the tail
        # stays blank, auto-mode detection never sees Claude boot, and a
        # full-screen TUI stalls once its output buffer fills (= the "chat
        # initialises then nothing generates" failure this fixes).
        session.start_autodrain()
        # studio_say composes the first brief PER ENGINE (skill discovery is a
        # Claude-only capability — other CLIs get file paths to read).
        setattr(session, "_studio_cli", body.cli)
        if key:
            # studio_say adds a "your PIXIO_API_KEY is set" line to the first
            # brief so the CLI's skills use it instead of asking for a key.
            setattr(session, "_studio_pixio_env", True)
        # Remember the launch line: /tail's readiness rule measures what the CLI
        # painted AFTER its own echoed command, and the command repeats across
        # PSReadLine repaints — so the text is needed, not a line index.
        setattr(session, "_studio_command", command)
        # Type the launch into the shell ("\r" = Enter, same as a keystroke).
        session.write(command + "\r")
        # Claude's auto mode is engaged like a human does it: Shift+Tab cycles
        # after boot. Background + best-effort; /tail reports the live mode.
        automode_method = "flag" if flag else None
        # A flag-launched autopilot paints no mode banner immediately. For
        # NON-Claude CLIs (codex's bypass flag) there's no acceptance screen and no
        # further confirmation, so mark it engaged up front. For Claude we do NOT
        # claim auto-mode yet: the flag shows a one-time acceptance screen and the
        # composer takes a moment to come up, and the frontend fires the first
        # brief the instant auto-mode reads confirmed — claiming it prematurely
        # sent the brief into the booting CLI / acceptance menu, where it was
        # eaten (only a fragment reached the composer). The watcher confirms
        # auto-mode below, once the composer is genuinely ready.
        if flag and body.cli != "claude":
            setattr(session, "_studio_automode", True)
        if body.autopilot and body.cli == "claude":
            # Claude launches with --dangerously-skip-permissions (a flag). The
            # watcher answers its one-time acceptance screen, waits for the real
            # composer, THEN confirms auto-mode (the flag guarantees the mode, so
            # no dependency on exact banner text) — and Shift+Tab-cycles as a
            # fallback for an older Claude that doesn't honor the flag.
            import threading

            threading.Thread(
                target=_engage_claude_automode, args=(session,), daemon=True
            ).start()
        return {
            "terminal_id": session.id,
            "command": command,
            "cwd": str(cwd),
            "autopilot": bool(flag) or automode_method == "shift-tab",
            "automode_method": automode_method,
            "cli": cli["label"],
        }

    @app.post("/creative/studio/{terminal_id}/say")
    def studio_say(terminal_id: str, body: StudioSayBody) -> dict[str, Any]:
        session = d.platform.terminals.get(terminal_id)
        if session is None:
            raise HTTPException(status_code=404, detail="no such terminal")
        if not session.alive:
            raise HTTPException(status_code=409, detail="the terminal has exited")
        # SAFETY: a brief typed at a bare shell prompt runs as a SHELL COMMAND.
        # Refuse honestly whether the CLI exited (ready seen, prompt back) or
        # never came up at all (launch error, prompt still waiting).
        tail_now = session.output_tail()
        if getattr(session, "_studio_ready", False):
            # output_age is NOT optional here — it is the whole gate. The tail is
            # append-only, so a CLI that died mid-turn leaves its last
            # "esc to interrupt" repaint inside derive_phase's window alongside
            # the shell prompt that replaced it; with age unknown the marker wins
            # forever, the phase reads "thinking", and the brief gets pasted into
            # a bare shell. Same computation studio_tail does — see _output_age.
            ph, _ = derive_phase(
                tail_now, ready=True, output_age=_output_age(session)
            )
            if ph == "exited":
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "the engine exited in this terminal — start a new session "
                        "(the terminal is still available on the Build page)"
                    ),
                )
        elif _PROMPT_AT_END_RE.search(tail_now[-300:].rstrip()):
            raise HTTPException(
                status_code=409,
                detail=(
                    "the engine hasn't started in this terminal — a bare shell "
                    "prompt is waiting, so a brief would run as a shell command. "
                    "Check the terminal on the Build page."
                ),
            )
        # Newlines would submit a CLI prompt early — flatten to one line.
        text = " ".join((body.text or "").split())
        if not text:
            raise HTTPException(status_code=400, detail="text is required")
        if body.first:
            skill = (body.skill or "").strip()
            # Claude discovers ~/.claude/skills natively; every other engine
            # gets the skill as a FILE PATH to read (universal across CLIs).
            if getattr(session, "_studio_cli", "claude") == "claude":
                skill_line = (
                    f"Use your '{skill}' skill." if skill else _AUTO_SKILL_HINT
                )
            else:
                skill_line = _portable_skill_line(d.platform.skills, skill)
            # The skills' own docs say "ask the user for a key" — preempt that:
            # the studio injected the vault key into this terminal's env.
            pixio_note = (
                " A Pixio API key is already set in the PIXIO_API_KEY "
                "environment variable — use it directly, never ask me for one."
                if getattr(session, "_studio_pixio_env", False)
                else ""
            )
            where = (body.save_dir or "").strip() or "the current working directory"
            text = (
                f"{skill_line}{pixio_note} Save every final media file into {where} "
                "(you are already in it). For any FINAL video, encode it as MP4 "
                "H.264 with pixel format yuv420p, AAC audio, and +faststart "
                "(ffmpeg: -c:v libx264 -pix_fmt yuv420p -movflags +faststart) so it "
                "plays everywhere including Windows Media Player. Work autonomously "
                "until the generation is fully complete — make reasonable creative "
                f"choices instead of asking me questions. Here is the brief: {text}"
            )
        # Open the quiet window BEFORE typing: the automode thread never sends a
        # Shift+Tab within _SAY_QUIET_SECONDS of this stamp, so a mode keystroke
        # can't land in the middle of the brief (or between it and its Enter).
        import time as _time

        setattr(session, "_last_say_ts", _time.time())
        _type_and_submit(session, text)
        return {"typed": True, "chars": len(text)}

    @app.get("/creative/studio/{terminal_id}/tail")
    def studio_tail(terminal_id: str, chars: int = 4000) -> dict[str, Any]:
        """Clean (ANSI-stripped) recent output for the studio's console preview
        — the full interactive pane lives on the Build page."""
        session = d.platform.terminals.get(terminal_id)
        if session is None:
            raise HTTPException(status_code=404, detail="no such terminal")
        chars = max(200, min(int(chars), 32_000))
        full = session.output_tail()
        mode = latest_claude_mode(full)
        # "The CLI has booted and is ready to accept a brief" — see
        # :func:`studio_ready` for every signal and why each one is there.
        # STICKY once true: boot hints scroll out of the tail window, readiness
        # does not regress. The RAW scrollback is passed so the alternate-screen
        # check can see the escape sequence ``output_tail()`` strips.
        try:
            raw = session.scrollback_bytes()
        except Exception:  # noqa: BLE001 — the text signals still apply
            raw = None
        if studio_ready(
            full, raw=raw, command=str(getattr(session, "_studio_command", "") or "")
        ):
            setattr(session, "_studio_ready", True)
        ready = bool(getattr(session, "_studio_ready", False))
        # Automode: the LATEST banner wins; when every banner has scrolled out
        # of the window, hold the last verified verdict instead of flickering.
        if mode is not None:
            setattr(session, "_studio_automode", mode in _AUTO_MODES)
        automode = bool(getattr(session, "_studio_automode", False))
        # Live lifecycle phase from the CLI's own output (freshness-guarded).
        phase, status_line = derive_phase(
            full, ready=ready, output_age=_output_age(session)
        )
        if not session.alive:
            phase = "exited"
        return {
            "tail": full[-chars:],
            "alive": session.alive,
            "exit_code": session.exit_code,
            # The LATEST permission-mode banner painted by the CLI (Claude):
            # lets the UI show an honest "auto mode engaged" badge.
            "mode": mode,
            "automode": automode,
            # Boot-readiness gate for the composer (see above).
            "ready": ready,
            # booting | thinking | idle | exited — the honest "is it working?"
            # signal (replaces the UI's old guess-from-idle-time fallback), plus
            # the CLI's own live progress line while a turn runs.
            "phase": phase,
            "status_line": status_line,
        }

    @app.get("/creative/studio-media")
    def studio_media(path: str, depth: int = 3) -> dict[str, Any]:
        """Recursively list media files under a studio destination (bounded
        walk). The Studio's new-media watcher uses this instead of a flat
        /fs/list so generations saved into SUBFOLDERS (pixio-story's normal
        output layout) still appear in the conversation."""
        import os as _os

        from ...tools.base import _network_spelling

        raw = (path or "").strip()
        if _network_spelling(raw):
            ok_net, reason_net = fs_read_ok(raw)
            if not ok_net:
                raise HTTPException(status_code=403, detail=f"blocked: {reason_net}")
            raise HTTPException(
                status_code=403, detail="blocked: network or device path is not allowed"
            )
        p = Path(raw)
        if not p.is_absolute():
            raise HTTPException(status_code=400, detail="absolute path required")
        ok, reason = fs_read_ok(str(p))
        if not ok:
            raise HTTPException(status_code=403, detail=f"blocked: {reason}")
        if not p.is_dir():
            raise HTTPException(status_code=404, detail="no such folder")
        depth = max(1, min(int(depth), 5))
        files: list[dict[str, Any]] = []
        scanned = 0
        truncated = False
        base_depth = len(p.parts)
        for root, dirs, names in _os.walk(str(p)):
            rp = Path(root)
            # Bound the walk: prune hidden dirs, stop descending past `depth`.
            dirs[:] = [x for x in dirs if not x.startswith(".")]
            if len(rp.parts) - base_depth >= depth:
                dirs[:] = []
            for n in names:
                scanned += 1
                if scanned > 4000 or len(files) >= 800:
                    truncated = True
                    break
                if media_kind(n) is None:
                    continue
                fp = rp / n
                try:
                    resolved_fp = fp.resolve(strict=True)
                    if not resolved_fp.is_file():
                        continue
                    resolved_kind = media_kind(resolved_fp.name)
                    if resolved_kind is None:
                        continue
                    ok_fp, _reason_fp = fs_read_ok(str(resolved_fp))
                    if not ok_fp:
                        continue
                    st = resolved_fp.stat()
                except OSError:
                    continue
                files.append(
                    {
                        "path": str(fp),
                        "name": fp.relative_to(p).as_posix(),
                        "media": resolved_kind,
                        "size": st.st_size,
                        "mtime": st.st_mtime,
                    }
                )
            if truncated:
                break
        return {"files": files, "truncated": truncated}

    @app.post("/creative/ingest")
    def creative_ingest(body: CreativeIngestBody) -> dict[str, Any]:
        """Bring a local media file (a Studio generation on disk) into the
        durable gallery — the artifact store — so the Create tab's output shows
        up in Gallery, Share, and chat like every other creation. Idempotent:
        the artifact name embeds a content hash, so re-ingesting the same bytes
        returns the existing artifact instead of stacking versions."""
        import hashlib

        from ...tools.pixio import PixioUploadTool

        resolved = _resolve_local_media_path(body.path)
        max_upload = PixioUploadTool._MAX_UPLOAD
        # Enforce cap before AND during read (zero TOCTOU, C10-B3).
        if resolved.stat().st_size > max_upload:
            raise HTTPException(status_code=413, detail="file too large to ingest (200MB max)")
        blob = _read_bounded_media(
            resolved, max_upload, too_large_detail="file too large to ingest (200MB max)"
        )
        digest = hashlib.sha1(blob).hexdigest()[:8]
        name = f"studio-{resolved.stem[:60]}-{digest}"
        kind = media_kind(resolved.name) or "file"
        existing = d.platform.artifacts.versions(name)
        if existing:
            return {"name": name, "version": existing[-1], "media": kind, "ingested": False}
        # v1.200.0: an optional project_id in the body scopes the artifact to a
        # project's Media view — the Studio has no picker yet, so it's opt-in.
        artifact = d.platform.artifacts.save(
            name, blob, kind=kind, filename=resolved.name, project_id=body.project_id
        )
        return {
            "name": artifact.name,
            "version": artifact.version,
            "media": kind,
            "size": artifact.size,
            "ingested": True,
        }

    @app.post("/creative/upload")
    async def creative_upload(body: CreativeUploadBody) -> dict[str, Any]:
        """Add a media file to the gallery (durable, versioned); optionally
        also publish it to Pixio's CDN for a permanent public url."""
        name = Path(body.filename).name.strip()
        if not name or media_kind(name) is None:
            raise HTTPException(
                status_code=415, detail="only image/video/audio files belong in the gallery"
            )
        import asyncio

        from .. import app as _app

        # C12-B14: reject oversized base64 payloads BEFORE decoding into RAM
        # (allowing proportional slack for MIME line-wrap whitespace).
        max_b64_len = ((_app._MAX_UPLOAD_BYTES + 2) // 3) * 4 + max(
            64, _app._MAX_UPLOAD_BYTES // 8
        )
        if len(body.content_b64) > max_b64_len:
            raise HTTPException(status_code=413, detail="file too large")

        # Decode the whole (up to _MAX_UPLOAD_BYTES) payload OFF the loop.
        try:
            blob = await asyncio.to_thread(
                base64.b64decode, body.content_b64, validate=False
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=plain_failure("That file could not be read. Choose another file.", exc))
        if not blob:
            raise HTTPException(status_code=400, detail="empty file")
        if len(blob) > _app._MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="file too large")
        # A content-hash suffix keeps DIFFERENT files sharing a stem from
        # silently merging into one artifact (where Delete would nuke both).
        import hashlib

        digest = hashlib.sha1(blob).hexdigest()[:8]
        # save() writes the blob to disk synchronously — keep it off the loop.
        # v1.200.0: an optional project_id in the body scopes the artifact to a
        # project's Media view — the Studio has no picker yet, so it's opt-in.
        artifact = await asyncio.to_thread(
            d.platform.artifacts.save,
            f"upload-{Path(name).stem[:60]}-{digest}",
            blob,
            kind=media_kind(name) or "file",
            filename=name,
            project_id=body.project_id,
        )
        out: dict[str, Any] = {
            "name": artifact.name,
            "version": artifact.version,
            "media": media_kind(name),
            "size": artifact.size,
        }
        if body.publish:
            from ...tools.pixio import pixio_publish

            key = _pixio_key()
            if not key:
                out["publish_error"] = _MISSING_KEY
                return out
            try:
                out["url"] = await asyncio.to_thread(
                    pixio_publish, key, blob=blob, filename=name, mime=mime_for(name)
                )
            except RuntimeError as exc:
                out["publish_error"] = str(exc)
        return out
