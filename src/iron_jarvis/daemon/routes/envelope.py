"""Envelope routes: read a model's capability profile, start a quick probe.

Wave A2 of the IronCore integration (docs/IRONCORE-INTEGRATION.md, v1.201.0).
Two endpoints, provider+model addressed:

``GET /envelope/{provider}/{model:path}``
    Cloud/CLI providers answer the ``trusted`` profile by construction (full
    scores, never probed, zero loop-bending — see ``envelope/profile.py``).
    Local/custom providers answer the STORED measurement when one exists,
    else the conservative floor default, honestly labeled ``source="default"``.

``POST /envelope/{provider}/{model:path}/probe``
    Starts the quick battery IN THE BACKGROUND and returns ``{"started": true}``
    immediately (the ``POST /workflows/run`` convention). REFUSES honestly:
    400 for a trusted provider (nothing to measure), 400 for a provider with
    no configured base_url (nothing to probe), 409 while a probe for the same
    provider+model is already in flight. Publishes ``envelope.probe_started``
    and ``envelope.probe_completed`` events, both ``{provider, model, source}``
    (completed adds ``error`` when the battery itself blew up).

Design decisions, recorded here because each one had a wrong alternative:

* **Model ids carry ``/`` and ``:``** (``qwen3:30b``, ``x-ai/grok-code-fast-1``,
  ``qwen3:30b/instruct``). The route uses the ``{model:path}`` converter so
  both survive: ``:`` is a legal path character and the greedy path converter
  absorbs every ``/`` (Starlette backtracks past the literal ``/probe``
  suffix, same mechanism ``/creative/file/{name:path}`` relies on). The one
  unaddressable shape is a model id that itself ENDS in ``/probe`` — no such
  id exists in the wild, and it would misparse rather than escape.
* **The trusted verdict comes from ONE oracle** —
  ``d.platform.providers.is_trusted_provider(name)``
  (``providers/manager.py``, Wave A3, which names itself THE oracle every
  surface must consume). This route deliberately derives NOTHING itself: an
  earlier private copy here already disagreed with the manager on ``mock``
  and would have drifted on every future CLI. Consequence: ``mock`` is
  trusted (the offline suite and the first-run demo see zero envelope
  behavior, the manager's own reasoning), so ``POST /envelope/mock/.../probe``
  refuses through the trusted-400 branch, not the no-base-url one.
* **The probe transport is the adapter, DIRECTLY** —
  ``manager.get(provider, model)`` then ``adapter.complete(...)``. Not
  ``router.complete`` (failover, capability rewraps, mock semantics — a probe
  that silently measured a DIFFERENT provider would poison the profile) and
  not ``_one_shot_complete`` (cross-provider failover is its whole job). The
  adapter path records NOTHING: chat history, the ToolInvocation ledger, and
  Usage accounting all live in the layers this deliberately bypasses, so
  probe traffic cannot masquerade as user conversation or billable turns.
  The battery's ``tools`` are in the OpenAI wire shape; the transport hands
  the adapter the app's flat shape (``adapter_tools``), the one every
  adapter reads. Probes may pass ``response_format`` (the strict_json rung). Since Wave C
  (v1.203.0) the transport FORWARDS ``response_format`` / ``tool_choice`` /
  ``extra_body`` to ``adapter.complete`` — the additive guided-decoding
  kwargs — but only when the adapter's signature can accept them (checked
  once per adapter; ``**kwargs`` counts): a fake or third-party adapter
  still on the Wave-A three-argument shape must keep probing (the probes
  contract allows ignoring), never TypeError mid-battery. The profile's
  ``probe_generation`` is what records which semantics scored a battery —
  the binding Wave-A reviewer note under C2 in docs/IRONCORE-INTEGRATION.md.
* **Background = ``asyncio.create_task``, not ``d._spawn_bg``**: the spawn
  governor parks work FIFO under ``max_concurrent_sessions`` and returns
  ``None`` when parked — right for agent sessions, wrong for a bounded
  (~2min ceiling, ``runner.DEFAULT_TOTAL_TIMEOUT``) measurement that should
  never queue behind a long agent run or read as drain-refused. Strong refs
  are kept in a closure-level set so a pending task can never be GC'd.
* **Event types are plain strings** — the bus takes any string and
  ``workflow.waiting`` / ``slack.event`` / ``desktop.incident`` already ship
  without ``EventType`` members, so ``core/events.py`` (a shared file) is not
  touched.
* Everything blocking is off-loop (v1.153.1): the store read hops through
  ``asyncio.to_thread``; the battery's one disk write already does inside
  ``run_quick_battery``.
"""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException

from ...envelope.probes import TRIAL_TOTAL_TIMEOUT, ProbeReply, trial_battery
from ...envelope.profile import CapabilityProfile, trusted_profile
from ...envelope.runner import run_quick_battery
from ...envelope.seed import seed_profile
from ...envelope.store import load_profile
from ...providers.adapters.base import LLMMessage

#: Event types (plain strings — see the module docstring).
PROBE_STARTED = "envelope.probe_started"
PROBE_COMPLETED = "envelope.probe_completed"

_FLEET_PREFIX = "fleet-"


#: The guided-decoding kwargs the transport forwards when the adapter can
#: take them (the v1.203.0 additive ``LLMAdapter.complete`` parameters).
_GUIDED_KWARGS: tuple[str, ...] = ("response_format", "tool_choice", "extra_body")


def _accepted_guided_kwargs(adapter: Any) -> frozenset[str]:
    """Which of :data:`_GUIDED_KWARGS` this adapter's ``complete`` can accept
    — named parameters or a ``**kwargs`` catch-all. Computed ONCE per
    transport (not per trial), and an unsignaturable callable answers none:
    the conservative reading keeps a probe running instead of crashing it."""
    try:
        params = inspect.signature(adapter.complete).parameters
    except (TypeError, ValueError):  # builtins/mocks with no signature
        return frozenset()
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return frozenset(_GUIDED_KWARGS)
    return frozenset(name for name in _GUIDED_KWARGS if name in params)


def adapter_tools(tools: Any) -> list[Any]:
    """The battery's tool specs in the shape every Iron Jarvis adapter reads,
    the app's FLAT one: ``{"name", "description", "input_schema"}`` (the
    registry's own shape; ``OpenAIAdapter._to_openai_tools`` and
    ``fleet.anthropic_compat.to_tools`` read ``name`` at the top).

    The battery keeps the OpenAI wire shape it was ported with
    (``envelope/probes._TOOL_SPEC``: ``{"type": "function", "function":
    {"name", "description", "parameters"}}``). Handed on as it was, the
    OpenAI-shaped adapter raised ``KeyError: 'name'`` before any request and
    the Anthropic-shaped fleet adapter dropped the tool, so the native check
    never reached a model (every measured card read "native errored
    (KeyError: 'name')"). A nested function spec is converted; anything else
    (already flat, or a shape this does not know) passes through unchanged.
    THE one converter: every transport that hands a probe's ``tools`` to an
    adapter calls it."""
    out: list[Any] = []
    for spec in tools or []:
        fn = spec.get("function") if isinstance(spec, dict) else None
        if isinstance(fn, dict) and fn.get("name"):
            params = fn.get("parameters")
            out.append({
                "name": str(fn["name"]),
                "description": str(fn.get("description") or ""),
                "input_schema": params if isinstance(params, dict) else {},
            })
        else:
            out.append(spec)
    return out


def probe_transport(adapter: Any):
    """An async ``complete(messages, **kw) -> ProbeReply`` over ONE resolved
    adapter — the battery's transport seam. The adapter is resolved by the
    caller (``manager.get(provider, model)``), so the pin is total: no
    failover, no mock fallback, no router. A probe's ``tools`` reach the
    adapter in the app's flat shape (:func:`adapter_tools`).

    Guided-decoding kwargs (Wave C): ``response_format`` / ``tool_choice`` /
    ``extra_body`` are FORWARDED to ``adapter.complete`` so the strict_json
    trials run under real constrained decoding — that forwarding is what the
    probe-generation bump (``CURRENT_PROBE_GENERATION == 2``) records. An
    adapter whose ``complete`` cannot accept them (a test fake or third-party
    shim on the Wave-A three-argument shape) gets them dropped instead of a
    mid-battery TypeError — the probes contract allows a transport to ignore
    kwargs it cannot honor, and the rung is then scored on what the bare
    prompt produces."""
    accepted = _accepted_guided_kwargs(adapter)

    async def transport(messages: list[dict[str, Any]], **kw: Any) -> ProbeReply:
        system_parts: list[str] = []
        msgs: list[LLMMessage] = []
        for m in messages:
            role = str(m.get("role") or "user")
            content = str(m.get("content") or "")
            if role == "system":
                system_parts.append(content)
            else:
                msgs.append(LLMMessage(role=role, content=content))
        guided = {
            name: kw[name]
            for name in _GUIDED_KWARGS
            if name in accepted and kw.get(name) is not None
        }
        resp = await adapter.complete(
            system="\n\n".join(system_parts),
            messages=msgs,
            tools=adapter_tools(kw.get("tools")),
            **guided,
        )
        return ProbeReply(
            text=resp.text or "",
            tool_calls=[
                {"name": c.name, "arguments": dict(c.arguments or {})}
                for c in resp.tool_calls
            ],
            usage=dict(resp.usage or {}),
            thinking=str(getattr(resp, "thinking", "") or ""),
        )

    return transport


def _endpoint_base_url(d, provider: str) -> str | None:
    """The configured base_url behind a LOCAL provider, or ``None``.

    ``ollama``/``custom`` read the RAW config slots (the seeder normalizes a
    bare host itself); ``fleet-<id>`` reads the node's registry record. Every
    other name — a typo, a deleted fleet node — answers ``None``, which the
    probe route turns into an honest 400: no endpoint, no probe. (``mock``
    never reaches here: the trusted-provider refusal fires first.)"""
    cfg = getattr(d.platform, "config", None)
    if provider == "ollama":
        return (getattr(cfg, "ollama_base_url", "") or "").strip() or None
    if provider == "custom":
        return (getattr(cfg, "custom_base_url", "") or "").strip() or None
    if provider.startswith(_FLEET_PREFIX):
        fleet = getattr(d, "fleet", None) or getattr(d.platform, "fleet", None)
        if fleet is None:
            return None
        node = fleet.get(provider[len(_FLEET_PREFIX):])
        if node is None:
            return None
        return (getattr(node, "base_url", "") or "").strip() or None
    return None


def _seed_kwargs(d, provider: str, base_url: str) -> dict[str, Any]:
    """``seed_profile``'s keyword arguments for one endpoint (the gateway-key
    fix): ``headers`` (its saved key, ``FleetRegistry.headers_for``) and
    ``ollama`` (whether it may be asked Ollama's ``/api/show``) — each passed
    ONLY when known, so a seed of an endpoint nothing is known about is the
    old call. The Ollama slot is Ollama; a fleet node answers by its kind; the
    custom slot by what is known about its server. BLOCKING (a vault read):
    called inside the background probe's worker hop. Never raises."""
    kw: dict[str, Any] = {}
    fleet = getattr(d, "fleet", None) or getattr(d.platform, "fleet", None)
    if fleet is None:
        return kw
    try:
        node = None
        if provider in ("ollama", "custom"):
            node = next((n for n in fleet.seeded() if n.id == provider), None)
        elif provider.startswith(_FLEET_PREFIX):
            node = fleet.get(provider[len(_FLEET_PREFIX):])
        lookup = getattr(fleet, "headers_for", None)
        headers = dict(lookup(node) or {}) if callable(lookup) and node is not None else {}
        if headers:
            kw["headers"] = headers
        if provider == "ollama":
            kw["ollama"] = True
        else:
            ask = getattr(fleet, "ollama_style_ok", None)
            verdict = ask(base_url) if callable(ask) else None
            if verdict is not None:
                kw["ollama"] = verdict
    except Exception:  # noqa: BLE001 — the old call, never a failed probe
        return {}
    return kw


async def run_trial(
    d, base: CapabilityProfile, adapter: Any, provider: str, model: str, home: Path,
    *, sized: bool = True,
):
    """THE measurement both doors run (Measure and the idle trial, release 9):
    the quick battery, then how fast it writes and how much it holds, against
    the ONE pinned adapter, under :data:`TRIAL_TOTAL_TIMEOUT`. The HOLD probe
    fills the window the app really plans with (``chat_turn.
    _context_window_source``, the one ladder), read off the loop. Made-up
    text only: every probe's material is its own.

    ``sized=False`` (release 9 re-check, the coordinator's decision): a model
    NOT proven to stay on this network that the user measures by their own
    press gets exactly the battery Measure ran before release 9 — the tool
    trials only — never HOLD's long texts or SPEED's stories (they may be
    billed by a service behind it)."""
    if not sized:
        return await run_quick_battery(base, probe_transport(adapter), home=home)
    from ..chat_turn import _context_window_source

    try:
        limit, _src = await asyncio.to_thread(_context_window_source, d, provider, model)
    except Exception:  # noqa: BLE001 — no window known: HOLD says nothing
        limit = None
    battery = trial_battery(limit_tokens=limit, chars_per_token=base.chars_per_token)
    return await run_quick_battery(
        base, probe_transport(adapter), probes=battery, home=home,
        total_timeout=TRIAL_TOTAL_TIMEOUT,
    )


#: Model names a model proxy passes on to a cloud service under their maker's
#: name. A server we could not read the routing of is still never tried with
#: one of these (release 9). Lower-case prefixes; ``gpt-oss`` (an open model
#: people run at home) is deliberately not one.
_CLOUD_NAME_PREFIXES: tuple[str, ...] = (
    "openai/", "anthropic/", "google/", "gemini/", "x-ai/", "xai/", "openrouter/",
    "azure/", "bedrock/", "vertex_ai/", "groq/", "together_ai/", "mistral/", "cohere/",
    "deepseek/", "fireworks_ai/", "perplexity/",
    "gpt-3", "gpt-4", "gpt-5", "chatgpt", "o1", "o3", "o4", "claude", "gemini", "grok",
)

#: What the idle trial says when it leaves a model alone (kept in trials.json).
NEVER_CLOUD = "a cloud model"
NEVER_FORWARDED = "its model server may pass it on to a cloud service"
NEVER_NO_ADDRESS = "no model server address is saved for it"


def trial_refusal(d, provider: str, model: str) -> str:
    """May the IDLE trial try ``model`` on ``provider`` (release 9)? ``""``
    yes; :data:`~...envelope.autotrial.WAIT` not known yet (ask again later);
    anything else is the reason it never will. BLOCKING (a fleet read).

    A model is tried unasked only when it is CERTAIN that it stays on this
    network:

    * a trusted provider (every cloud API and subscription tool) — never;
    * an Ollama cloud model (``…:cloud`` / ``…-cloud``) — never;
    * the address must pass ``egress.stays_on_this_network`` (private address
      AND, when its routing table was read, not sent to a cloud service);
    * and the routing must be KNOWN: the model proxy's own table says this
      name stays here (``upstream_place == "local"``), or the sampler read
      that the server answers itself (``FleetRegistry.answers_itself``). A
      server nobody has read yet WAITS;
    * a name in the maker's own spelling (``openai/…``, ``claude-…``) is
      never tried even then: a proxy we cannot read (not LiteLLM) may pass it
      on.
    Measure stays the user's own button and is not gated by this."""
    from ...envelope.autotrial import WAIT
    from ...fleet.library import is_cloud_name
    from ...providers import egress

    platform = d.platform
    pm = platform.providers
    if pm.is_trusted_provider(provider):
        return NEVER_CLOUD
    name = (model or "").strip()
    low = name.lower()
    if is_cloud_name(name) or any(low.startswith(p) for p in _CLOUD_NAME_PREFIXES):
        return NEVER_CLOUD
    if not _endpoint_base_url(d, provider):
        return NEVER_NO_ADDRESS
    if not egress.stays_on_this_network(provider, pm, platform.config, name):
        return NEVER_FORWARDED
    place = pm.upstream_place(provider, name)
    if place == "cloud":
        return NEVER_FORWARDED
    fleet = getattr(d, "fleet", None) or getattr(platform, "fleet", None)
    # Release 9 review: a LiteLLM proxy's FALLBACKS are invisible in its
    # /model/info, so a proxy whose table holds ANY cloud entry may pass even
    # a "local" name on. Never tried unasked (Measure stays the user's press).
    holds = getattr(fleet, "table_holds_cloud", None)
    if callable(holds) and holds(provider):
        return NEVER_FORWARDED
    if place == "local":
        return ""
    ask = getattr(fleet, "answers_itself", None)
    if callable(ask) and ask(provider):
        return ""
    return WAIT


def trial_fingerprint(d, provider: str) -> str:
    """What a trial's verdict was decided ON (release 9 review): the
    endpoint's address, the fleet's routing revision, and the two readings
    above. When it changes, a model left alone (or refused) is looked at
    again. BLOCKING-cheap (no network); never raises."""
    try:
        platform = d.platform
        fleet = getattr(d, "fleet", None) or getattr(platform, "fleet", None)
        url = _endpoint_base_url(d, provider) or ""
        rev = getattr(fleet, "revision", None)
        rev = rev() if callable(rev) else rev
        ask = getattr(fleet, "answers_itself", None)
        holds = getattr(fleet, "table_holds_cloud", None)
        return "|".join((
            url, str(rev),
            str(bool(ask(provider))) if callable(ask) else "",
            str(holds(provider)) if callable(holds) else "",
        ))
    except Exception:  # noqa: BLE001
        return ""


#: Said on the card and in chat for a model NOT proven to stay on this
#: network (release 9 re-check): only what is known — its server is off this
#: network, or MAY pass the name on to a cloud service.
SIZED_ONLY_LOCAL_WORDS = (
    "How much a model holds and how fast it writes are measured only for models on this PC or "
    "your network. This one's model server is not, or may pass it on to a cloud service, so "
    "Measure checks only how it uses tools."
)


def measure_refusal(d, provider: str, model: str) -> str:
    """Is this model PROVEN to stay on this network? "" yes; else
    :data:`SIZED_ONLY_LOCAL_WORDS`. Measure no longer refuses on it (the
    button stays): it decides whether the press gets the size and speed
    trials. BLOCKING-cheap; never raises (a fault reads as not proven)."""
    from ...providers import egress

    try:
        pm = d.platform.providers
        # The same test as ``egress.stays_on_this_network``, on the address
        # Measure itself will call (``_endpoint_base_url``): a provider that
        # is local by name, a private address, not passed on to the cloud.
        base = _endpoint_base_url(d, provider) or ""
        if not (egress.is_local_provider(provider) and base and egress.private_host(base)):
            return SIZED_ONLY_LOCAL_WORDS
        if egress.proxy_routes_to_cloud(provider, model, pm):
            return SIZED_ONLY_LOCAL_WORDS
        place = getattr(pm, "upstream_place", None)
        if callable(place) and place(provider, model) == "cloud":
            return SIZED_ONLY_LOCAL_WORDS
        return ""
    except Exception:  # noqa: BLE001 — fail closed
        return SIZED_ONLY_LOCAL_WORDS


def _busy_now(d) -> bool:
    """A chat reply is being written, or a run, a workflow or a coding task
    is working (``routes/system.activity_snapshot``'s ``working``, the sleep
    blocker's own reading). BLOCKING; a reading that fails is busy."""
    try:
        from ...core.turns import CHAT_INFLIGHT

        if CHAT_INFLIGHT.count() > 0:
            return True
        from .system import activity_snapshot

        return bool(activity_snapshot(d).get("working"))
    except Exception:  # noqa: BLE001
        return True


def register(app: FastAPI, d) -> None:
    """Attach these routes to *app*; ``d`` is the create_app deps object."""

    #: Probes in flight, keyed (provider, model) — the 409 gate. Closure-level
    #: so each registered app owns its own set (the test-isolation shape).
    #: Reserved SYNCHRONOUSLY in the route (no await between check and add),
    #: so two concurrent POSTs cannot both pass the gate.
    inflight: set[tuple[str, str]] = set()
    #: Strong refs to running probe tasks — a pending asyncio task with no
    #: reference can be garbage-collected mid-flight.
    tasks: set[asyncio.Task] = set()

    async def _run_probe(
        key: tuple[str, str],
        provider: str,
        model: str,
        base_url: str,
        home: Path,
        stored: CapabilityProfile | None,
        *,
        auto: bool = False,
        sized: bool = True,
    ) -> None:
        """The background body: seed if nothing is stored, run the battery
        against the pinned adapter, publish the honest outcome. The battery
        itself absorbs per-probe failure; only a failure OUTSIDE it (adapter
        resolution, the seeder raising through its guards) lands in the
        ``error`` branch — reported as ``probe_failed`` with the exception,
        never swallowed."""
        source = "probe_failed"
        error: str | None = None
        try:
            base = stored
            if base is None:
                # seed_profile never raises by contract and answers None when
                # the endpoint ignored both introspection calls — the floor
                # default then keeps the job, honestly labeled. The
                # gateway-key fix: with the endpoint's saved key, asked the
                # way that endpoint is (never Ollama's /api/show for a
                # LiteLLM gateway).
                seed_kw = await asyncio.to_thread(_seed_kwargs, d, provider, base_url)
                base = await seed_profile(provider, model, base_url, **seed_kw)
            if base is None:
                base = CapabilityProfile(model_id=model, provider=provider)
            adapter = d.platform.providers.get(provider, model)
            session = await run_trial(d, base, adapter, provider, model, home, sized=sized)
            source = session.source
        except asyncio.CancelledError:  # daemon shutdown: release, no event
            inflight.discard(key)
            raise
        except Exception as exc:  # noqa: BLE001 — reported, never swallowed
            error = f"{type(exc).__name__}: {exc}"
        # Release BEFORE publishing: by the time probe_completed is observable
        # the key is free, so "wait for the event, probe again" cannot 409.
        inflight.discard(key)
        payload: dict[str, Any] = {"provider": provider, "model": model, "source": source}
        if auto:
            # Release 9: the idle trial's own run (no started event, no notice;
            # the card refetches on this one).
            payload["auto"] = True
        if error:
            payload["error"] = error
        try:
            await d.platform.event_bus.publish(PROBE_COMPLETED, payload)
        except Exception:  # noqa: BLE001 — a bus fault must not kill the task
            pass

    # ------------------------------------------------------------------ #
    # THE IDLE TRIAL (the intelligence plan, release 9): the same battery,
    # unasked, one model at a time, only while the PC is idle. It shares the
    # 409 gate above, so Measure and the trial never measure one model twice.
    # The worker is started by the lifespan (``d.auto_trials.run_forever``).
    # ------------------------------------------------------------------ #
    async def _auto_run(provider: str, model: str) -> None:
        key = (provider, model)
        if key in inflight:
            return  # Measure is measuring it right now
        base_url = _endpoint_base_url(d, provider)
        if not base_url:
            return
        inflight.add(key)
        try:
            home = Path(d.platform.config.home)
            stored = await asyncio.to_thread(load_profile, home, provider, model)
        except BaseException:
            inflight.discard(key)
            raise
        await _run_probe(key, provider, model, base_url, home, stored, auto=True)

    def _measured(provider: str, model: str) -> bool:
        # A card whose native check never reached the model (saved before the
        # probe transport converted the tool spec) is not a measurement the
        # idle trial may skip: its look is not done until that check ran.
        profile = load_profile(Path(d.platform.config.home), provider, model)
        return (
            profile is not None and profile.is_measured()
            and not _autotrial.native_check_unread(profile)
        )

    def _one_more_look(provider: str, model: str) -> bool:
        return _autotrial.native_check_unread(
            load_profile(Path(d.platform.config.home), provider, model)
        )

    def _stopped() -> bool:
        from ...agents.orchestrator import emergency_stop_on

        return emergency_stop_on(d.platform.config)

    from ...envelope import autotrial as _autotrial
    from ...envelope.idle import input_idle_seconds

    trials = _autotrial.AutoTrials(
        home=Path(d.platform.config.home),
        # Only the user's OWN model servers are noted (a cloud or CLI provider,
        # and any other name that is not a local server, never).
        is_trusted=lambda provider: not d.platform.providers.is_own_model_provider(provider),
        measured=_measured,
        one_more_look=_one_more_look,
        refusal=lambda provider, model: trial_refusal(d, provider, model),
        run=_auto_run,
        idle_seconds=input_idle_seconds,
        busy=lambda: _busy_now(d),
        stopped=_stopped,
        fingerprint=lambda provider, model: trial_fingerprint(d, provider),
    )
    d.auto_trials = trials
    _autotrial.install(trials)
    # Chat's "Measure my model" presses the same button (settings/records_models).
    d.start_measure = lambda provider, model: _start_measure(provider, model)

    @app.get("/envelope/{provider}/{model:path}")
    async def envelope_get(provider: str, model: str) -> dict[str, Any]:
        """The capability profile for one provider+model. Trusted providers
        answer by construction; local providers answer the stored measurement
        or the floor. ``stored`` says which, so a UI can render provenance
        without re-deriving it.

        ``effective_window`` (v1.204.0, live finding): the profile's context
        fields are the FLOOR until a deep CTX battery measures them
        (8192/4096, honestly absent from ``measured_fields``), but the card
        rendered them raw — the user read the floor as the window the app
        plans with. This key carries the window chat ACTUALLY uses,
        ``{"value": int|null, "source": "pin"|"measured"|"endpoint"|
        "default"}``, resolved by THE one ladder
        (``chat_turn._context_window_source`` — the same function both chat
        lanes and the agent runtime plan through). Deliberately NOT re-derived
        here: two window ladders drift, same as two trusted oracles did."""
        model = model.strip()
        if not model:
            raise HTTPException(status_code=400, detail="model id required after the provider")
        # Lazy import, the routes/chat.py idiom for chat_turn helpers (the
        # module is heavy and this avoids a cycle at registration time).
        from ..chat_turn import _context_window_source

        # The measured rung stats/reads the envelope store — off the loop.
        value, source = await asyncio.to_thread(
            _context_window_source, d, provider, model
        )
        effective_window = {"value": value, "source": source}
        if d.platform.providers.is_trusted_provider(provider):
            return {
                "provider": provider,
                "model": model,
                "trusted": True,
                "stored": False,
                "profile": trusted_profile(provider, model).to_dict(),
                "effective_window": effective_window,
            }
        home = Path(d.platform.config.home)
        # load_profile never raises, but it reads disk — off the loop (v1.153.1).
        stored = await asyncio.to_thread(load_profile, home, provider, model)
        profile = stored if stored is not None else CapabilityProfile(
            model_id=model, provider=provider
        )
        # Release 9: is it being guided step by step right now (it kept
        # stumbling with tools)? The manager's own reading (one stat a file).
        ask = getattr(d.platform.providers, "reply_guided", None)
        guided = await asyncio.to_thread(ask, provider, model) if callable(ask) else False
        # v1.630.0: are chats sent to this model's server with their blocks
        # kept in place right now (its own reuse counts decide,
        # ``envelope/outcomes``)? The manager's own reading. (Since when is
        # in the model's record; no page shows it, so it is not sent.)
        ask_notes = getattr(d.platform.providers, "keeps_notes", None)
        notes_kept = await asyncio.to_thread(ask_notes, provider, model) if callable(ask_notes) else False
        return {
            "provider": provider,
            "model": model,
            "trusted": False,
            "stored": stored is not None,
            "profile": profile.to_dict(),
            "effective_window": effective_window,
            "guided": bool(guided),
            "keeps_notes": bool(notes_kept),
            # Release 9 re-check: size and speed are measured only for a
            # model proven to stay on this network (the card says so).
            "sized": not await asyncio.to_thread(measure_refusal, d, provider, model),
        }

    @app.post("/envelope/{provider}/{model:path}/probe")
    async def envelope_probe(provider: str, model: str) -> dict[str, Any]:
        """Start the quick battery in the background. Refusals are honest and
        specific — see the module docstring for the three shapes."""
        return await _start_measure(provider, model)

    async def _start_measure(provider: str, model: str) -> dict[str, Any]:
        """THE Measure press (the route above, and chat's ``model_measure``,
        release 9): the same refusals, the same 409 gate, the same events."""
        model = model.strip()
        if not model:
            raise HTTPException(status_code=400, detail="model id required after the provider")
        if d.platform.providers.is_trusted_provider(provider):
            # Wording chosen to read honestly for mock too: "gets the trusted
            # envelope by construction" is the manager's verdict verbatim,
            # whereas "is fully capable" would be a strange claim about the
            # offline mock (trusted so the offline suite and demo see zero
            # envelope behavior, not because it is a frontier model).
            raise HTTPException(
                status_code=400,
                detail=(
                    f"nothing to measure — provider '{provider}' gets the trusted "
                    "envelope by construction; probing exists for local/custom endpoints"
                ),
            )
        base_url = _endpoint_base_url(d, provider)
        if not base_url:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"provider '{provider}' has no configured base_url to probe — "
                    "connect the endpoint on the Connections page first"
                ),
            )
        # Release 9 re-check: the button STAYS for every model it measured
        # before; a model not proven to stay on this network gets the tool
        # trials only (the pre-release-9 battery), never the size and speed
        # trials.
        sized = not await asyncio.to_thread(measure_refusal, d, provider, model)
        key = (provider, model)
        if key in inflight:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"a probe for {provider}/{model} is already running — "
                    "wait for envelope.probe_completed"
                ),
            )
        inflight.add(key)  # reserved with no await since the check — no race window
        try:
            home = Path(d.platform.config.home)
            stored = await asyncio.to_thread(load_profile, home, provider, model)
            # The STARTED source is what the record says right now ("default"
            # when nothing is stored — a seed that has not run yet is not
            # claimed). The COMPLETED event carries what the battery earned.
            source = stored.source if stored is not None else "default"
            await d.platform.event_bus.publish(
                PROBE_STARTED, {"provider": provider, "model": model, "source": source}
            )
            task = asyncio.create_task(
                _run_probe(key, provider, model, base_url, home, stored, sized=sized)
            )
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        except BaseException:
            inflight.discard(key)  # a failed launch must not wedge the 409 gate
            raise
        return {"started": True, "provider": provider, "model": model, "source": source}
