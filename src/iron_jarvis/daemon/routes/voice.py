"""Voice routes: dictation status + server-side transcription.

Moved verbatim from daemon/app.py's create_app; closure-local state is
reached through ``d`` (see the deps object built in create_app).
"""

from __future__ import annotations

import asyncio
import json
import threading

from fastapi import FastAPI, HTTPException, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from typing import Any

from ...core.failures import plain_failure
from ...providers.adapters.base import ProviderError, scrub_sent_credentials
from ...providers.egress import LocalOnlyRefused
from ..app import _ws_token_ok
from ..schemas import TranscribeBody


class _TranscribeBody(TranscribeBody):
    """``TranscribeBody`` plus the chat's Local only posture (v1.502.0,
    north-star 2.12): ``local_only`` as the composer sends it, and the saved
    chat's id — a saved Local only chat stays Local only even when a stale
    page leaves the flag out (``egress.effective_local_only``)."""

    local_only: bool = False
    thread_id: str = ""


class _SpeakBody(BaseModel):
    """One sentence to read aloud (next leaps 37-a). The page splits a reply
    into sentences; ``text`` over ``voice_speak.MAX_CHARS`` is refused (413),
    never cut. ``thread_id`` and ``local_only`` are the chat's, as dictation
    sends them, and ``session_id`` the run's (a run's page): with OpenAI's
    voice chosen (37-d) a Local only chat or run is refused (409), nothing
    sent. This PC's voice keeps every word here, so they change nothing for
    it."""

    text: str = Field(default="", max_length=20000)
    voice: str = ""
    speed: float = 1.0
    thread_id: str = Field(default="", max_length=200)
    local_only: bool = False
    session_id: str = Field(default="", max_length=200)
    #: 37-d: which voice the page asks for: "" (whichever reads replies),
    #: "this_pc" (the natural voice: a Local only chat's reading, or OpenAI's
    #: failed, while OpenAI's voice is chosen) or "openai".
    engine: str = Field(default="", max_length=20)
    #: The page's reading this sentence belongs to (Stop names it).
    reply: str = Field(default="", max_length=80)
    #: Settings' "Hear a sample": read once the files are here, whichever
    #: voice reads replies, so the voice can be heard before it is chosen.
    sample: bool = False


class _SpeakStopBody(BaseModel):
    reply: str = Field(default="", max_length=80)


def voice_capability(d) -> dict[str, Any]:
    """Whether dictation works right now, and via what — ONE answer for every surface (v1.269.0).

    ``GET /voice/status`` returns exactly this, and the browser add-on's panel reads it
    to offer or grey its microphone. ``backend == "local"`` is the bundled offline
    Vosk model (streaming); anything else is an HTTP transcription backend that takes
    a finished clip.
    """
    backend = d._voice_backend()
    cfg = d.platform.config
    model = (getattr(cfg, "voice_transcribe_model", "") or "").strip()
    label = backend[0] if backend else None
    # Bundled OFFLINE Vosk streaming is the zero-config, no-key, no-internet
    # default that makes voice "just work" in the desktop app (the browser's
    # speech engine isn't available there). It wins over NOTHING and over a
    # `custom` chat endpoint that may not transcribe (e.g. Ollama) — but an
    # EXPLICIT higher-accuracy STT the user configured (a dedicated endpoint
    # or an OpenAI key) still takes precedence. `mode` tells the client the
    # transport: "stream" (WebSocket /voice/stream, live partials) vs "clip"
    # (POST /voice/transcribe).
    if label in (None, "custom") and d._vosk_model_path() is not None:
        return {
            "available": True,
            "backend": "local",
            "mode": "stream",
            "model": "vosk",
            "hint": "",
        }
    if backend is None:
        # v1.502.0 (D9): an OpenAI key alone no longer turns dictation on —
        # the offline model is the default, and OpenAI is used for voice only
        # when the owner picks it.
        hint = (
            "The offline speech model isn't here. Set a dedicated speech-to-text "
            "endpoint (voice_transcribe_base_url) pointing at a whisper server, or "
            "choose OpenAI under Settings (Voice: where dictation is turned into words) with an OpenAI API key on the "
            "Connections page, to enable voice dictation in the desktop app."
        )
    elif label == "custom":
        # Reusing the chat endpoint — which only transcribes if it's actually a
        # whisper server. Be honest so a failure isn't a surprise.
        hint = (
            "Using your custom chat endpoint for speech-to-text. If it isn't a "
            "whisper server (e.g. it's an Ollama LLM endpoint), set "
            "voice_transcribe_base_url to a dedicated STT server, or "
            "voice_transcribe_model to the model it serves."
        )
    else:
        hint = ""
    return {
        "available": backend is not None,
        "backend": label,
        "mode": "clip",
        "model": model or None,
        "hint": hint,
    }


class SpeechKeptHere(LocalOnlyRefused):
    """Nothing was sent: the chat is Local only and the speech service runs
    off this network (v1.502.0, north-star 2.12). A :class:`LocalOnlyRefused`
    so the app's one handler answers it: 409 ``{detail, code: "local_only",
    provider, model}``."""

    def __init__(self, provider: str, who: str, words: str = "") -> None:
        self.provider = str(provider or "")
        self.model = ""
        ProviderError.__init__(
            self,
            words
            or (
                f"This chat is local only, so nothing was sent to {who} for "
                "speech-to-text. Use the offline speech model or a speech server on "
                "this network, or type the message."
            ),
            transient=False,
        )


def _refuse_off_network(
    label: str,
    url: str,
    *,
    platform: Any = None,
    model: str = "",
) -> None:
    """Raise :class:`SpeechKeptHere` when the speech service at *url* runs
    off this network (v1.502.0) or is a local proxy whose upstream for *model*
    resolves to cloud (C6-B14). ``openai`` is OpenAI's cloud; any other
    backend is judged by its address (``egress.private_host``, no DNS, fail
    closed), cloud model suffix, and ``platform.providers.upstream_place`` /
    ``egress.proxy_routes_to_cloud`` (failing closed on oracle errors)."""
    from urllib.parse import urlsplit

    from ...fleet.library import is_cloud_name
    from ...providers import egress as _egress

    if label == "openai":
        raise SpeechKeptHere("openai", "OpenAI")
    try:
        parsed = urlsplit(str(url or "").strip())
        who = parsed.hostname or "that speech server"
    except Exception:  # noqa: BLE001
        parsed = None
        who = "that speech server"
    if not _egress.private_host(url):
        raise SpeechKeptHere(label, who)
    m = (model or "").strip()
    if m and is_cloud_name(m):
        raise SpeechKeptHere(
            label,
            who,
            f"This chat is local only, and {m} runs on a cloud service, so nothing "
            "was sent for speech-to-text. Use the offline speech model or a local "
            "speech model on this network, or type the message.",
        )
    if platform is None:
        return
    providers = getattr(platform, "providers", None)
    fleet = getattr(platform, "fleet", None)
    config = getattr(platform, "config", None)
    routed_cloud = False
    try:
        if providers is not None:
            if label == "custom":
                oracle = getattr(providers, "upstream_place", None)
                place = oracle("custom", m) if callable(oracle) else None
                if place == "cloud" or _egress.proxy_routes_to_cloud("custom", m, providers):
                    routed_cloud = True
            if not routed_cloud:
                by_url = getattr(providers, "upstream_place_for_url", None)
                if callable(by_url) and by_url(url, m, config) == "cloud":
                    routed_cloud = True
        if not routed_cloud and fleet is not None:
            want_hp = _egress.endpoint_host_port(url)
            if want_hp is not None:
                nodes_fn = getattr(fleet, "nodes", None)
                routes_fn = getattr(fleet, "routes_for", None)
                if callable(nodes_fn) and callable(routes_fn):
                    for node in nodes_fn():
                        ep_hp = _egress.endpoint_host_port(getattr(node, "base_url", ""))
                        if ep_hp is None or ep_hp != want_hp:
                            continue
                        table = routes_fn(getattr(node, "id", ""))
                        if table is not None and table.place(m) == "cloud":
                            routed_cloud = True
                            break
    except Exception:  # noqa: BLE001 — fail closed
        routed_cloud = True
    if routed_cloud:
        what = m or "speech-to-text"
        raise SpeechKeptHere(
            label,
            who,
            f"This chat is local only, and {who} sends {what} to a cloud service, "
            "so nothing was sent. Use the offline speech model or a speech model "
            "served on this network, or type the message.",
        )


#: At most this many timed segments are kept from one answer (33-b).
MAX_SEGMENTS = 400


def _segments_of(body: Any) -> "list[dict[str, Any]]":
    """The timed segments of a speech server's answer (33-b), each
    ``{"start", "end", "text"}`` in seconds from the clip's start; ``[]`` when
    it gave none. Anything else in the answer is dropped."""
    raw = body.get("segments") if isinstance(body, dict) else None
    out: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return out
    for seg in raw[:MAX_SEGMENTS]:
        if not isinstance(seg, dict):
            continue
        try:
            start = float(seg.get("start") or 0.0)
            end = float(seg.get("end") or start)
        except (TypeError, ValueError):
            continue
        text = " ".join(str(seg.get("text") or "").split())
        if text:
            out.append({"start": start, "end": end, "text": text[:2000]})
    return out


async def transcribe_clip(
    d, *, audio_b64: str = "", mime: str = "audio/webm", language: str = "",
    local_only: bool = False, data: bytes | None = None, timed: bool = False,
) -> dict[str, Any]:
    """Transcribe one finished clip through the configured HTTP backend (v1.269.0: shared).

    The body of ``POST /voice/transcribe``, lifted so the browser add-on's panel can
    dictate through the SAME backend and the same model ladder. Raises
    ``HTTPException`` exactly as the route does (424 = no backend / backend refused,
    400 = bad audio, 413 = too large); the route re-raises, the panel turns the
    ``detail`` into one sentence.

    ``local_only`` (v1.502.0, north-star 2.12): the chat this dictation is for
    is Local only — a speech service off this network is refused (409, by
    name), before anything is read or sent.

    ``data`` (10-a): the clip as bytes, in place of ``audio_b64`` (a voice
    note from the phone, read from the chat's folder; ``comm/voice_note``).

    ``timed`` (33-b, a recording's piece sent to a speech server): the answer
    with times is asked for (``response_format=verbose_json``); the
    ``segments`` it gives are returned with the text. A server that refuses
    that ask is asked again plainly, and the answer says so
    (``timed_refused``: the recording asks it no more). Segments a server
    sends unasked are kept too.
    """
    backend = await asyncio.to_thread(d._voice_backend)
    if backend is None:
        raise HTTPException(
            status_code=424,
            detail=(
                "No speech-to-text backend connected. Set a speech-to-text server "
                "(voice_transcribe_base_url, or a custom endpoint serving "
                "/v1/audio/transcriptions), or choose OpenAI for voice with an "
                "OpenAI API key on the Connections page, to use voice in the "
                "desktop app."
            ),
        )
    label, url, key = backend
    from ...providers import egress as _egress

    # C21-B12: honor ambient local_only_scope (both on and unread) at every gate.
    local_only = bool(local_only) or _egress.local_only_now()
    override = (getattr(d.platform.config, "voice_transcribe_model", "") or "").strip()
    if local_only:
        # LOCAL ONLY (v1.502.0, north-star 2.12; C6-B14): the chat's words never
        # leave this network unasked, and dictation IS the chat's words.
        _refuse_off_network(label, url, platform=d.platform, model=override)

    # C21-B12: validate transcription endpoint against IMDS, link-local,
    # DNS-rebinding, reserved loopback control ports, and plaintext keys over
    # non-local HTTP BEFORE opening any socket or attaching Bearer auth.
    from ...fleet.library import _library_address_problem

    def _voice_url_problem(target_url: str, *, keyed: bool) -> str:
        import httpx as _httpx

        from ...core import http as _core_http
        from ...fleet.probes import _probe_dns_guard_active, _probe_dns_is_custom_stub

        ac_mod = str(getattr(_core_http.async_client, "__module__", "") or "")
        ac_patched = not (ac_mod.endswith(".http") or ac_mod == "http")
        httpx_patched = not str(
            getattr(_httpx.AsyncClient, "__module__", "") or ""
        ).startswith("httpx")
        if _probe_dns_is_custom_stub():
            resolve: bool | None = True
        elif _probe_dns_guard_active() or ac_patched or httpx_patched:
            resolve = False
        else:
            resolve = None
        return _library_address_problem(target_url, keyed=keyed, resolve_dns=resolve)

    addr_problem = await asyncio.to_thread(_voice_url_problem, url, keyed=bool(key))
    if addr_problem:
        raise HTTPException(status_code=400, detail=addr_problem)
    import base64

    if data is None:
        # C10-B15: enforce size ceiling BEFORE base64 decoding and decode off
        # the event loop so oversized payloads cannot stall or spike RAM.
        max_b64_len = (d._VOICE_MAX_BYTES * 4 // 3) + 16
        if len(audio_b64) > max_b64_len:
            raise HTTPException(status_code=413, detail="audio too large (25MB max)")
        try:
            data = await asyncio.to_thread(base64.b64decode, audio_b64, validate=False)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=plain_failure("That recording could not be read.", exc))
    if not data:
        raise HTTPException(status_code=400, detail="empty audio")
    if len(data) > d._VOICE_MAX_BYTES:
        raise HTTPException(status_code=413, detail="audio too large (25MB max)")

    import httpx  # lazy: keep import cost off the offline path

    mime = (mime or "audio/webm").split(";")[0].strip()
    ext = {
        "audio/webm": "webm",
        "audio/ogg": "ogg",
        "audio/mp4": "m4a",
        "audio/mpeg": "mp3",
        "audio/wav": "wav",
        "audio/x-wav": "wav",
    }.get(mime, mime.split("/")[-1] or "webm")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    # Which transcription model(s) to try:
    #  * an explicit `voice_transcribe_model` config wins (no guessing);
    #  * OpenAI has a known ladder (current model + classic whisper-1);
    #  * a custom / dedicated-STT endpoint is DISCOVERED (GET /v1/models,
    #    pick ids that look like whisper/transcribe) then falls back to a
    #    ladder of the common self-hosted-server names — so "whisper-1" is no
    #    longer the only thing tried (that was the bug: an Ollama endpoint,
    #    or any server that names its model differently, only ever 404'd).
    last_err = "transcription failed"
    from ...core import http as _http  # v1.332.0: the shared TLS context

    # C7-B1: disable ambient proxy env vars for Local-only dictation and for
    # any on-network speech server so audio & auth keys never leak to HTTP_PROXY.
    no_proxy = bool(local_only or _egress.local_only_now() or _egress.private_host(url))
    client_kw: dict[str, Any] = {"timeout": 60.0, "follow_redirects": False}
    if no_proxy:
        client_kw["trust_env"] = False
    _VOICE_MAX_RESP_BYTES = 4 * 1024 * 1024

    async def _bounded_voice_request(
        client: Any, method: str, target_url: str, **req_kw: Any
    ) -> Any:
        import zlib

        req_headers = dict(req_kw.get("headers") or {})
        if not any(str(k).lower() == "accept-encoding" for k in req_headers):
            req_headers["Accept-Encoding"] = "gzip, deflate"
        stream_kw = {**req_kw, "headers": req_headers}
        stream_fn = getattr(client, "stream", None)
        if callable(stream_fn):
            try:
                async with stream_fn(method, target_url, **stream_kw) as r:
                    hdrs = getattr(r, "headers", None) or {}
                    req = getattr(r, "request", None)

                    def _hdr(name: str) -> str:
                        low = name.lower()
                        if hasattr(hdrs, "get"):
                            val = hdrs.get(name)
                            if val is None:
                                val = hdrs.get(low)
                            if val is not None:
                                return str(val)
                        try:
                            for k, v in dict(hdrs).items():
                                if str(k).lower() == low:
                                    return str(v)
                        except Exception:  # noqa: BLE001
                            pass
                        return ""

                    def _too_large() -> Any:
                        return httpx.ReadError(
                            f"voice server response exceeded {_VOICE_MAX_RESP_BYTES} bytes",
                            request=req,
                        )

                    declared = _hdr("content-length").strip()
                    if declared.isdigit() and int(declared) > _VOICE_MAX_RESP_BYTES:
                        raise _too_large()

                    ce_raw = _hdr("content-encoding").strip().lower()
                    encodings = [
                        p.strip()
                        for p in ce_raw.split(",")
                        if p.strip() and p.strip() != "identity"
                    ]
                    aiter_raw = getattr(r, "aiter_raw", None)
                    aiter_bytes = getattr(r, "aiter_bytes", None)
                    buf = bytearray()
                    decoded_here = False
                    already_buffered = (
                        bool(getattr(r, "is_stream_consumed", False))
                        and isinstance(getattr(r, "_content", None), (bytes, bytearray))
                    )

                    if encodings and not (
                        len(encodings) == 1 and encodings[0] in ("gzip", "x-gzip", "deflate")
                    ):
                        raise httpx.ReadError(
                            f"unsupported or stacked Content-Encoding: {ce_raw}",
                            request=req,
                        )
                    if already_buffered:
                        cached = getattr(r, "_content")
                        if len(cached) > _VOICE_MAX_RESP_BYTES:
                            raise _too_large()
                        buf.extend(cached)
                        decoded_here = bool(encodings)
                    elif not encodings:
                        src_iter = aiter_raw if callable(aiter_raw) else aiter_bytes
                        if not callable(src_iter):
                            raise AttributeError("response lacks async stream iterator")
                        async for chunk in src_iter():
                            if len(buf) + len(chunk) > _VOICE_MAX_RESP_BYTES:
                                raise _too_large()
                            buf.extend(chunk)
                    else:
                        if not callable(aiter_raw):
                            raise httpx.ReadError(
                                "cannot safely bound compressed voice response without aiter_raw",
                                request=req,
                            )
                        is_gzip = encodings[0] in ("gzip", "x-gzip")
                        wbits = (16 + zlib.MAX_WBITS) if is_gzip else zlib.MAX_WBITS
                        decomp = zlib.decompressobj(wbits)
                        raw_fallback_tried = False
                        raw_total = 0

                        def _feed_zlib(data_chunk: bytes) -> None:
                            nonlocal decomp, raw_fallback_tried
                            pending = data_chunk
                            while pending:
                                remaining = _VOICE_MAX_RESP_BYTES - len(buf)
                                try:
                                    out_b = decomp.decompress(pending, remaining + 1)
                                except zlib.error as exc:
                                    if not is_gzip and not raw_fallback_tried and not buf:
                                        raw_fallback_tried = True
                                        decomp = zlib.decompressobj(-zlib.MAX_WBITS)
                                        try:
                                            out_b = decomp.decompress(pending, remaining + 1)
                                        except zlib.error as exc2:
                                            raise httpx.DecodingError(str(exc2), request=req) from exc2
                                    else:
                                        raise httpx.DecodingError(str(exc), request=req) from exc
                                if len(buf) + len(out_b) > _VOICE_MAX_RESP_BYTES or decomp.unconsumed_tail:
                                    raise _too_large()
                                buf.extend(out_b)
                                if is_gzip and decomp.eof and decomp.unused_data:
                                    pending = decomp.unused_data
                                    decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
                                else:
                                    pending = b""

                        async for chunk in aiter_raw():
                            raw_total += len(chunk)
                            if raw_total > _VOICE_MAX_RESP_BYTES:
                                raise _too_large()
                            if chunk:
                                _feed_zlib(chunk)
                        try:
                            tail = decomp.flush(max(1, _VOICE_MAX_RESP_BYTES - len(buf) + 1))
                        except zlib.error as exc:
                            raise httpx.DecodingError(str(exc), request=req) from exc
                        if len(buf) + len(tail) > _VOICE_MAX_RESP_BYTES:
                            raise _too_large()
                        buf.extend(tail)
                        decoded_here = True

                    if decoded_here:
                        raw_items = (
                            hdrs.multi_items()
                            if hasattr(hdrs, "multi_items")
                            else dict(hdrs).items()
                        )
                        out_headers: Any = [
                            (k, v)
                            for k, v in raw_items
                            if str(k).lower() not in ("content-encoding", "content-length")
                        ]
                    else:
                        out_headers = hdrs
                    return httpx.Response(
                        int(getattr(r, "status_code", 200)),
                        headers=out_headers,
                        content=bytes(buf),
                        request=req,
                    )
            except (AttributeError, NotImplementedError):
                pass
        if method.upper() == "GET":
            r = await client.get(target_url, **req_kw)
        else:
            r = await client.post(target_url, **req_kw)
        raw = getattr(r, "content", None)
        if isinstance(raw, (bytes, bytearray)) and len(raw) > _VOICE_MAX_RESP_BYTES:
            raise httpx.ReadError(
                f"voice server response exceeded {_VOICE_MAX_RESP_BYTES} bytes"
            )
        return r

    async with _http.async_client(**client_kw) as client:
        if override:
            models = [override]
        elif label == "openai":
            models = ["gpt-4o-mini-transcribe", "whisper-1"]
        else:
            discovered: list[str] = []
            try:
                models_url = url.rsplit("/audio/transcriptions", 1)[0] + "/models"
                models_problem = await asyncio.to_thread(
                    _voice_url_problem, models_url, keyed=bool(key)
                )
                if not models_problem:
                    mr = await _bounded_voice_request(
                        client, "GET", models_url, headers=headers, timeout=8.0
                    )
                    if mr.status_code == 200:
                        for m in mr.json().get("data") or []:
                            mid = str(m.get("id") or "")
                            low = mid.lower()
                            if mid and ("whisper" in low or "transcrib" in low):
                                discovered.append(mid)
            except Exception:  # noqa: BLE001 — discovery is best-effort
                pass
            ladder = [
                "whisper-1", "whisper", "whisper-large-v3",
                "whisper-large-v3-turbo", "Systran/faster-whisper-large-v3",
                "distil-whisper-large-v3-en", "gpt-4o-mini-transcribe",
            ]
            seen: set[str] = set()
            models = [m for m in discovered + ladder if not (m in seen or seen.add(m))]
        given_up = False
        cloud_refused: SpeechKeptHere | None = None
        attempted = 0
        for model in models:
            if local_only:
                try:
                    _refuse_off_network(label, url, platform=d.platform, model=model)
                except SpeechKeptHere as exc:
                    if cloud_refused is None:
                        cloud_refused = exc
                    continue
            attempted += 1
            # 33-b ``timed``: the timed answer is asked first; a server that
            # refuses that ask (400) is asked once more, plainly.
            for with_times in ((True, False) if timed else (False,)):
                form: dict[str, Any] = {"model": model}
                if language.strip():
                    form["language"] = language.strip()
                if with_times:
                    form["response_format"] = "verbose_json"
                try:
                    resp = await _bounded_voice_request(
                        client,
                        "POST",
                        url,
                        headers=headers,
                        data=form,
                        files={
                            "file": (
                                f"dictation.{ext}",
                                data,
                                mime or "application/octet-stream",
                            )
                        },
                    )
                except httpx.HTTPError as exc:
                    raise HTTPException(
                        status_code=424,
                        detail=plain_failure(f"{label} transcription could not be reached. Check your connection and try again.", exc),
                    )
                if resp.status_code == 200:
                    body: Any = None
                    try:
                        body = resp.json()
                    except Exception:  # noqa: BLE001 - some servers reply text/plain
                        text = resp.text.strip()
                    else:
                        if isinstance(body, dict):
                            raw_text = body.get("text")
                            text = "" if raw_text is None else str(raw_text).strip()
                        elif isinstance(body, str):
                            text = body.strip()
                        else:
                            text = ""
                    out: dict[str, Any] = {"text": text, "backend": label, "model": model}
                    segments = _segments_of(body)
                    if segments:
                        out["segments"] = segments
                    if timed and not with_times:
                        out["timed_refused"] = True
                    return out
                # A server may echo the key it was sent; never show it.
                last_err = scrub_sent_credentials(resp.text, resp)[:300]
                if resp.status_code not in (400, 404):
                    given_up = True  # auth/rate/server trouble — a different model won't help
                    break
                if resp.status_code == 404 or not with_times:
                    break  # this model is not served here: the next one
            if given_up:
                break
        if attempted == 0 and cloud_refused is not None:
            raise cloud_refused
    guidance = (
        ""
        if label == "openai"
        else (
            " — this endpoint didn't accept any known transcription model. "
            "Set `voice_transcribe_model` to the exact model your server "
            "serves, or point `voice_transcribe_base_url` at a dedicated "
            "speech-to-text server (a plain LLM endpoint like Ollama can't "
            "transcribe)."
        )
    )
    raise HTTPException(
        status_code=424,
        detail=f"{label} transcription failed: {last_err}{guidance}",
    )


#: Serializes lazy Vosk model loading across concurrent ``/voice/wake`` and
#: ``/voice/stream`` requests so two threads never load duplicate 50–100 MB
#: Vosk models into RAM at the same time.
_VOSK_LOAD_LOCK = threading.Lock()


def _load_vosk_model(d: Any) -> Any:
    """Thread-safe lazy Vosk model loader shared by ``/voice/wake`` and
    ``/voice/stream``. Reuses the cached model on ``d`` when the loader and
    model path are unchanged, preventing concurrent duplicate loads. BLOCKING:
    always run through ``asyncio.to_thread``."""
    with _VOSK_LOAD_LOCK:
        loader = d._vosk_model
        path_fn = getattr(d, "_vosk_model_path", None)
        path = path_fn() if callable(path_fn) else None
        cache = getattr(d, "_ij_vosk_model_cache", None)
        if isinstance(cache, dict) and cache.get("loader") is loader and cache.get("path") == path:
            cached = cache.get("model")
            if cached is not None:
                return cached
        model = loader()
        if model is not None:
            try:
                d._ij_vosk_model_cache = {"loader": loader, "path": path, "model": model}
            except Exception:  # noqa: BLE001 — read-only deps double
                pass
        return model


def _recognizer(model: Any) -> Any:
    """A fresh 16 kHz Vosk recognizer for *model*. BLOCKING (the first call
    imports the native library): run it in a worker thread."""
    import vosk

    return vosk.KaldiRecognizer(model, 16000)


def register(app: FastAPI, d) -> None:
    """Attach these routes to *app*; ``d`` is the create_app deps object."""
    @app.get("/voice/status")
    def voice_status() -> dict[str, Any]:
        """Whether server-side dictation works right now (and via what), so the
        dashboard can offer or grey the mic honestly instead of failing late."""
        return voice_capability(d)

    # ---- the natural voice (next leaps 37-a) ------------------------------
    from ... import voice_model as _vm
    from ... import voice_speak as _vs

    def _home():
        return d.platform.config.home

    @app.get("/voice/speak/status")
    def voice_speak_status() -> dict[str, Any]:
        """Which voice reads replies now, the voices, and the download."""
        return _vs.speak_capability(d.platform)

    @app.post("/voice/speak")
    async def voice_speak(body: _SpeakBody) -> Response:
        """One sentence read aloud, as a WAV file. 413 over the limit, 429
        with four in hand, 409 once stopped, 503 in words when this PC's
        voice is not chosen (a ``sample`` skips only that), not downloaded or
        could not start (the page then reads with the Windows voice and says
        why, D-37.4).

        37-d: with OpenAI's voice chosen and a key saved, a sentence the page
        does not ask of the natural voice (``engine: "this_pc"``) is read by
        OpenAI, except for a Local only chat or run: 409 ``local_only`` with
        :data:`voice_speak.KEPT_HERE` (``SpeechKeptHere``), decided before
        the key is read and again when the sentence reaches the front of the
        queue (just before it would be sent). A failure is 503 with words that name OpenAI; it is
        never sent anywhere else."""
        text = str(body.text or "")
        if len(text.strip()) > _vs.MAX_CHARS:
            raise HTTPException(413, f"A sentence to read aloud may be at most {_vs.MAX_CHARS} characters.")
        want = str(body.engine or "").strip().lower()
        cloud_asked = (
            _vs.backend_of(d.platform.config) == _vs.CLOUD and want != "this_pc" and not body.sample
        )

        async def keep_here() -> None:
            """Local only refuses the sentence (409 ``local_only``): the chat
            says so, its saved switch says so or cannot be read, or the run
            is Local only."""
            from ...providers import egress as _egress

            keep = await _egress.effective_local_only(
                getattr(d.platform, "engine", None), body.local_only, body.thread_id
            )
            run = False
            if not keep and body.session_id:
                keep = run = await asyncio.to_thread(_vs.run_keeps_here, d.platform, body.session_id)
            if keep:
                words = await asyncio.to_thread(_vs.kept_here_words, d.platform, run=bool(run))
                raise SpeechKeptHere(_vs.CLOUD, "OpenAI", words)

        if cloud_asked:
            # Local only is decided FIRST: before the key is read, before
            # anything could be sent.
            await keep_here()
        cap = await asyncio.to_thread(_vs.speak_capability, d.platform)
        if cloud_asked and cap["engine"] == _vs.CLOUD:
            key = await asyncio.to_thread(_vs.openai_key, d.platform)
            if not key:  # removed since the status was read
                now = await asyncio.to_thread(_vs.speak_capability, d.platform)
                raise HTTPException(503, now["words"])
            local = cap["fallback"]

            async def cloud(sentence: str) -> bytes:
                # Again at the front of the queue: a sentence that waited
                # behind others is not sent once the chat or run turned
                # Local only meanwhile.
                await keep_here()
                return await _vs.speak_cloud(sentence, key, local)

            try:
                wav = await _vs.service_for(_home()).speak(text, reply=body.reply, cloud=cloud)
            except _vs.SpeakRefused as exc:
                raise HTTPException(exc.status, exc.words) from None
            return Response(content=wav, media_type="audio/wav")
        if want == _vs.CLOUD:
            # OpenAI's voice was asked for by name, but it does not read
            # replies now (not chosen, or no key): nothing is sent.
            raise HTTPException(503, cap["words"])
        ready = cap["download"]["state"] == _vm.READY
        # A sample needs only the files; a reply also needs the voice chosen.
        # With OpenAI's voice chosen, the page asks the natural voice by name
        # for what OpenAI's does not read (a Local only chat, a failure).
        natural = cap["engine"] == "this_pc" or (
            ready and (body.sample or (want == "this_pc" and cap["backend"] == _vs.CLOUD))
        )
        if not natural:
            raise HTTPException(503, cap["words"])
        voice = body.voice if body.voice in _vm.VOICES else cap["voice"]
        try:
            wav = await _vs.service_for(_home()).speak(text, voice, body.speed, body.reply)
        except _vs.SpeakRefused as exc:
            raise HTTPException(exc.status, exc.words) from None
        return Response(content=wav, media_type="audio/wav")

    @app.post("/voice/speak/stop")
    async def voice_speak_stop(body: _SpeakStopBody | None = None) -> dict[str, Any]:
        """Drop the sentences in hand: the named reading's, or every one."""
        home = _home()
        reply_id = (body.reply if body else "") or ""
        return await asyncio.to_thread(lambda: _vs.service_for(home).stop(reply_id))

    @app.post("/voice/speak/download")
    def voice_speak_download() -> dict[str, Any]:
        """Settings' press: download the natural voice (D-37.1)."""
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Voice models are downloaded and removed on your PC. Open this on your PC: Settings › Voice.",
            )
        try:
            return _vm.download_for(_home()).start()
        except _vm.DownloadRefused as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/voice/speak/download/cancel")
    def voice_speak_download_cancel() -> dict[str, Any]:
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Voice models are downloaded and removed on your PC. Open this on your PC: Settings › Voice.",
            )
        return _vm.download_for(_home()).cancel()

    @app.delete("/voice/speak/download")
    def voice_speak_remove() -> dict[str, Any]:
        """Remove the natural voice's files (they can be downloaded again).
        The worker is stopped first: it holds the model file open."""
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Voice models are downloaded and removed on your PC. Open this on your PC: Settings › Voice.",
            )
        try:
            return _vs.service_for(_home()).with_worker_stopped(_vm.download_for(_home()).remove)
        except _vm.DownloadRefused as exc:
            raise HTTPException(409, str(exc)) from None
        except OSError:
            raise HTTPException(
                409,
                "The natural voice's files could not be removed: one is in use or cannot be changed. "
                "Close Iron Jarvis's other windows and try again.",
            ) from None

    @app.post("/voice/transcribe")
    async def voice_transcribe(body: _TranscribeBody) -> dict[str, Any]:
        """Transcribe one dictation clip. Explicit error (never fabricated text)
        when no speech-to-text backend is connected. 424, not 5xx: a missing
        backend is a config precondition, and the dashboard's api client shows a
        global "daemon error" banner for any 5xx — wrong signal here. Under the
        chat's Local only (v1.502.0) a speech service off this network is 409."""
        from ...providers import egress as _egress

        local_only = await _egress.effective_local_only(
            getattr(d.platform, "engine", None), body.local_only, body.thread_id
        )
        return await transcribe_clip(
            d, audio_b64=body.audio_b64, mime=body.mime, language=body.language,
            local_only=local_only,
        )

    # ---- listen for "Hey Jarvis" (next leaps 37-c, D-37.3) ----------------
    from ... import voice_wake as _vw

    @app.get("/voice/wake/status")
    def voice_wake_status() -> dict[str, Any]:
        """Whether "Hey Jarvis" is on, why Iron Jarvis pauses it, whether a
        microphone streams to it, and the processor share it takes."""
        return _vw.status(d.platform.config)

    @app.websocket("/voice/wake")
    async def voice_wake(ws: WebSocket) -> None:
        """The wake word's ears. The desktop app's main process streams its
        hidden listening window's microphone as 16 kHz mono PCM16 (it opens
        this socket itself: a page loaded from the app's files sends
        ``Origin: null``, which the origin guard refuses); the bundled
        offline model, with the
        two-phrase grammar (``voice_wake.WAKE_GRAMMAR``), answers ``{"wake":
        true}`` when it hears "Hey Jarvis" and nothing else, ever: no words,
        no log, nothing kept. ``{"paused": "off" | "emergency_stop"}`` (then
        closed) while the setting is off or Emergency stop is engaged, checked
        before anything is built and again for every frame. The model load,
        the recognizer and every decode run OFF the loop."""
        if not _ws_token_ok(ws):
            await ws.close(code=1008)
            return
        why = _vw.paused_why(d.platform.config)
        if why:
            await ws.accept()
            await ws.send_json({"paused": why})
            await ws.close()
            return
        def _vosk_model() -> Any:
            return _load_vosk_model(d)

        model = await asyncio.to_thread(_vosk_model)
        if model is None:
            await ws.accept()
            await ws.send_json({"error": "offline speech model not available"})
            await ws.close()
            return
        rec = await asyncio.to_thread(_vw.recognizer, model)
        await ws.accept()
        # Counted as listening from here (before "ready", so a reading taken
        # the moment the desktop app hears it already sees this stream).
        _vw.METER.started()
        last_wake = float("-inf")
        try:
            await ws.send_json({"ready": True})
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    break
                why = _vw.paused_why(d.platform.config)
                if why:
                    await ws.send_json({"paused": why})
                    break
                pcm = msg.get("bytes")
                if not pcm or len(pcm) > _vw.MAX_FRAME_BYTES:
                    continue
                hit, cpu = await asyncio.to_thread(_vw.feed, rec, pcm)
                _vw.METER.add(cpu)
                if hit:
                    now = _vw.now()
                    if now - last_wake >= _vw.COOLDOWN_S:
                        last_wake = now
                        await ws.send_json({"wake": True})
        except WebSocketDisconnect:
            pass
        except Exception:  # noqa: BLE001 — a bad frame must never crash the daemon
            pass
        finally:
            _vw.METER.ended()
            try:
                await ws.close()
            except Exception:  # noqa: BLE001
                pass

    @app.websocket("/voice/stream")
    async def voice_stream(ws: WebSocket) -> None:
        """Real-time OFFLINE dictation (bundled Vosk). The client streams 16 kHz
        mono PCM16 binary frames; we feed a KaldiRecognizer and send back live
        ``{"partial": …}`` as words form and ``{"text": …, "final": true}`` at
        each pause — the browser-like feel, with NO key, NO server, NO internet.
        A ``{"eof": true}`` text control flushes the final hypothesis."""
        # BaseHTTPMiddleware can't see WS scope, so guard the ?token= here (same
        # as the /events + terminal sockets).
        if not _ws_token_ok(ws):
            await ws.close(code=1008)
            return
        # v1.333.0 (D10): the model load (~1 s, a disk read and a native
        # decoder) and each recognizer build run OFF the loop, as the browser
        # panel's dictation does — on the loop they froze every request,
        # terminal and chat stream for that second.
        def _vosk_model() -> Any:
            return _load_vosk_model(d)

        model = await asyncio.to_thread(_vosk_model)
        if model is None:
            await ws.accept()
            await ws.send_json({"error": "offline speech model not available"})
            await ws.close()
            return
        rec = await asyncio.to_thread(_recognizer, model)
        await ws.accept()
        def _step_pcm(recognizer: Any, data: bytes) -> tuple[bool, str]:
            if recognizer.AcceptWaveform(data):
                return True, json.loads(recognizer.Result()).get("text", "")
            return False, json.loads(recognizer.PartialResult()).get("partial", "")

        def _finish_eof(recognizer: Any) -> str:
            return json.loads(recognizer.FinalResult()).get("text", "")

        try:
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    break
                pcm = msg.get("bytes")
                if pcm:
                    # C9-B14: enforce MAX_FRAME_BYTES (matching /voice/wake) and
                    # bundle all CPU-bound Kaldi calls off the event loop.
                    if len(pcm) > _vw.MAX_FRAME_BYTES:
                        continue
                    done, val = await asyncio.to_thread(_step_pcm, rec, pcm)
                    if done:
                        if val:
                            await ws.send_json({"text": val, "final": True})
                    else:
                        await ws.send_json({"partial": val})
                    continue
                text_msg = msg.get("text")
                if text_msg:
                    try:
                        obj = json.loads(text_msg)
                    except (ValueError, TypeError):
                        obj = None
                    if isinstance(obj, dict) and obj.get("eof"):
                        final = await asyncio.to_thread(_finish_eof, rec)
                        await ws.send_json({"text": final, "final": True})
                        rec = await asyncio.to_thread(_recognizer, model)  # ready for next
        except WebSocketDisconnect:
            pass
        except Exception:  # noqa: BLE001 — a bad frame must never crash the daemon
            pass
        finally:
            try:
                await ws.close()
            except Exception:  # noqa: BLE001
                pass
