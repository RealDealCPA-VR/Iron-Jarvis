"""Permission Engine (§20).

Every tool invocation passes through here. Modes: allow / ask / deny. Scopes
merge with precedence agent > project/global. The engine is **fail-closed**: an
unknown tool defaults to ``ask``, and ``ask`` with no resolver (headless) denies.

**Read-only web retrieval tier.** The tools in :data:`READ_ONLY_WEB_TOOLS`
(``web_search``/``web_fetch``) are classified allow-by-default, the same tier as
the other read-only tools (read_file/grep/ltm_search): an ``ask`` resolution for
them — including the stale ``ask`` persisted into live installs' config.toml by
older defaults — upgrades to ``allow``. Without this, headless runs (researcher
agents, scheduled workflow steps) could NEVER research: ``ask`` with no resolver
fail-closes. An explicit ``deny`` (base policy or agent override) ALWAYS wins —
the upgrade only ever touches ``ask``.

**Deny-floor invariant.** Agent-definition ``permission_overrides`` normally
outrank the base policy, but the host-touching tools in :data:`DENY_FLOOR_TOOLS`
are exempt: an agent definition may keep or *lower* them (to ask/deny) yet can
NEVER *raise* them to ``allow``. This closes the path where an unattended,
headless spawn of a user-authored dynamic agent (``spawn_agent`` auto-approves
in headless mode) reaches the host shell purely because the agent's own
definition set ``shell: allow``. The sanctioned way to grant one of these for a
single task is the interactive per-session grant (``session_allow`` in
:meth:`PermissionEngine.authorize`), never an agent definition. A base ``deny``
remains a hard floor that neither an override nor a session grant can lift.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Iterable

from ..core.models import PermissionMode

if TYPE_CHECKING:  # pragma: no cover
    from ..core.grants import GrantStore

# A resolver answers an interactive "ask": True = allow this call, False = deny.
AskResolver = Callable[[str, dict], bool]

# Low-risk *orchestration* tools that are safe to auto-approve when no human is
# present to answer an "ask" (headless daemon mode). ``delegate`` only spawns a
# subagent in an isolated workspace — it never touches the host — so a Supervisor
# can decompose work without a prompt. Genuinely dangerous tools (e.g. ``shell``)
# are deliberately excluded and stay fail-closed.
# ``assign_work`` joined in v1.296.0: it QUEUES a job for another agent (a
# row, no run, no host touch) — an unattended schedule/goal run may hand
# work out exactly as it may delegate, so it must not park on an ask nobody
# is there to answer. It is NOT deadline-exempt: nothing runs inside it.
SAFE_HEADLESS_TOOLS: frozenset[str] = frozenset({"delegate", "spawn_agent", "assign_work"})

# Host-touching capabilities that an agent-definition ``permission_override`` may
# keep or LOWER (to ask/deny) but must NEVER RAISE to ``allow``. See the module
# docstring: this is the deny-floor that prevents a user-authored dynamic agent
# from silently arming the host shell for an unattended headless spawn. Granting
# one of these for a single task must go through ``session_allow`` instead.
DENY_FLOOR_TOOLS: frozenset[str] = frozenset(
    # `repl` joined in v1.159.0: it executes arbitrary model-written code
    # with a namespace that PERSISTS across a whole session, which is
    # strictly more reach than `shell` (each shell call starts clean).
    # Fail-closed at `ask` was already the default for an unknown tool,
    # but without the floor an agent definition could raise it to allow
    # and hand an unattended headless run a live interpreter.
    # `pane_send`/`pane_spawn` joined in v1.217.0. `pane_send` types into a
    # LIVE PTY, which is strictly more reach than `shell`: the shell it types
    # into is already running, already in a folder, and may already be
    # authenticated to something the agent never had to ask for. `pane_spawn`
    # starts a host process. The read-only three (`pane_list`, `pane_read`,
    # `pane_wait`) are NOT here — they observe and cannot act.
    # The four PAGE_ACTION browser tools joined in v1.237.0 (D11, plan §8.3).
    # They act on the user's REAL, logged-in browser — their bank, their email,
    # their client portal — so a wrong click is not a failed test, it is an
    # action taken in someone's account. The read tools (`browser_read_page`,
    # `browser_get_elements`, `browser_screenshot`, the three identity tools)
    # and the four LOCAL_UI tools (`browser_activate_tab`, `browser_scroll`,
    # `browser_create_tab`, `browser_close_tab`) are NOT here: they observe, or
    # move the user's own view, and cannot commit anything on a page.
    #
    # What the floor does to these four, all three consequences intended:
    #   * an agent-definition `allow` override is DROPPED (`mode_for` above), so
    #     a user-authored dynamic agent cannot arm page-acting on itself and
    #     then be spawned headless;
    #   * `capability/store.py:floor_violation` REFUSES a capability proposal
    #     naming one, because that check consults this module set, not the
    #     tool's `risk_class` attribute (an attribute may raise the effective
    #     bar, never lower it);
    #   * an interactive per-session grant STILL lifts the `ask` (`authorize`
    #     below) — which is exactly what makes "Allow for this conversation" on
    #     the approval card work. Do not weaken that: without it every step of a
    #     multi-step flow would re-ask, and a user clicking through five
    #     identical cards is a user who has stopped reading them.
    {
        # Calm UI redesign S3: protected settings (AUDIT §6 ask-floor) —
        # never raised to allow by an agent definition.
        "config_change_protected",
        "shell",
        "browser_use",
        "web_action",
        "mcp_call",
        "repl",
        # Disposable and saved-script code execution: arbitrary model-written
        # code on the host (same reach as `shell` and `repl`), so agent
        # overrides, standing grants, goal grants, and capability proposals
        # must never raise them past the deny floor.
        "run_code",
        "code_run",
        "pane_send",
        "pane_spawn",
        # IJ harness (v1.364.0): a program that keeps running, and typing
        # into it — shell's power, so shell's floor.
        "process_start",
        "process_write",
        "browser_click",
        "browser_type",
        "browser_press_key",
        "browser_navigate",
        # Next leaps 35-b: acting in another program's window on this PC
        # (desktop/acting.py) — the user's own programs, as real as their
        # browser. Same floor, same consequences.
        "desktop_press",
        "desktop_type",
        "desktop_choose",
        "desktop_key",
        # v1.400.9: a whole form in one call, through the three above.
        "browser_fill_form",
    }
)

# READ-ONLY web retrieval — classified allow-by-default, same tier as the other
# read-only tools (read_file/grep/ltm_search). These only READ the public web:
# no host access, no side effects, and their output is already injection-scanned
# + fenced as untrusted data at the tool layer. An ``ask`` tier for them is
# unanswerable headless (no resolver => fail-closed deny), which silently
# blinded researcher agents and scheduled workflow steps — and first-boot wrote
# ``web_search = "ask"`` into live installs' config.toml, so the fix must live
# HERE, not in the config default alone. Resolution: ``ask`` upgrades to
# ``allow``; an explicit ``deny`` always wins; everything else (shell,
# web_action, browser_use, mcp_call, writes) keeps its gate exactly.
READ_ONLY_WEB_TOOLS: frozenset[str] = frozenset({"web_search", "web_fetch"})


def headless_ask_resolver(
    allow: Iterable[str] = SAFE_HEADLESS_TOOLS,
) -> AskResolver:
    """Build an :data:`AskResolver` that auto-approves an allowlist, denies else.

    Used by the daemon (§9) so supervised sessions can ``delegate`` end-to-end
    without an interactive approver, while every other ``ask`` tool — notably
    ``shell`` — remains denied (fail-closed, §20).
    """
    allowed = frozenset(allow)

    def _resolve(tool_name: str, _args: dict) -> bool:
        return tool_name in allowed

    # NOBODY IS ASKED HERE (v1.154.2). Marked so :meth:`PermissionEngine.
    # authorize` can say what actually happened: this resolver decides from a
    # fixed allowlist, and reporting its refusals as "rejected by user" told
    # users they had declined something they were never shown. This is the only
    # resolver the app installs, so that message was ALWAYS false.
    _resolve.interactive = False  # type: ignore[attr-defined]
    return _resolve


def asks_each_use(tool: object) -> bool:
    """Is *tool* one the gate holds for a card about THIS call, whatever the
    turn armed or granted? Two kinds (owner decision 8, v1.529.0):

    * a HELD-BACK app tool (``quarantined``, v1.299.0): it arrived in a later
      update of its app and can change things; and
    * every tool of a LOCKED app (``locked``, Microsoft 365): its card and the
      Handbook promise "Jarvis asks you before each use of it". Read from the
      lock ITSELF, never from "a locked app is also kept on your own models"
      (``local_only``), which the catalog ties to it today.

    * (v1.577.0) a tool whose app's own setting says Iron Jarvis asks before
      it (``mcp.policy.policy_asks``: "Ask before every tool", or "Ask only
      before changes" for a tool that can change things).

    The one predicate the gate (``registry.invoke``) and every lane that cards
    or refuses such a tool read. Never raises: ``None`` is no tool."""
    if getattr(tool, "quarantined", False) or getattr(tool, "locked", False):
        return True
    if tool is None or not getattr(tool, "remote_name", None):
        return False
    try:
        from ..mcp.policy import policy_asks

        return bool(policy_asks(tool))
    except Exception:  # noqa: BLE001 — cannot tell: as before
        return False


def runs_unasked(tool: object) -> bool:
    """Does *tool*'s app say Iron Jarvis needs no card for it (v1.577.0,
    ``mcp.policy.runs_unasked``: "The app asks in its own window", or a
    reading tool under "Ask only before changes")? Never a held-back or
    LOCKED app's tool. Read by the gate (``registry.invoke``, which lifts the
    ask for that call) and by every lane that would card it. Never raises."""
    if tool is None or not getattr(tool, "remote_name", None):
        return False
    try:
        from ..mcp.policy import runs_unasked as _runs_unasked

        return bool(_runs_unasked(tool))
    except Exception:  # noqa: BLE001 — cannot tell: it asks
        return False


@dataclass
class PermissionDecision:
    allowed: bool
    mode: PermissionMode
    reason: str
    #: v1.299.0: the standing grant (``core/grants.py``) that lifted an ASK,
    #: when one did — the registry records it on the ``ToolInvocation`` row.
    grant_id: str = ""
    #: Next leaps 11-a (fifth review): the words a hold for the PC refused
    #: this call in ("" when it is not held).
    held: str = ""


class PermissionEngine:
    def __init__(
        self,
        base: dict[str, str],
        ask_resolver: AskResolver | None = None,
        engine: object = None,
    ) -> None:
        self._base = dict(base)
        self._ask_resolver = ask_resolver
        #: The database whose paired phones decide the holds (next leaps
        #: 11-a); None: nothing is held but a phone's own turn.
        self.engine = engine

    def held(self, tool_name: str, args: object = None) -> str:
        """The words a call of *tool_name* with *args* is held for the PC in
        here, else "" (next leaps 11-a, ``phone/allowed.held_now``: the same
        question the registry asks). Never raises."""
        from ..phone.allowed import held_now

        return held_now(tool_name, args, self.engine)

    def mode_for(
        self,
        tool_name: str,
        agent_overrides: dict[str, str] | None = None,
        *,
        args: object = None,
    ) -> PermissionMode:
        """Resolve the effective mode for *tool_name*.

        Agent-definition ``agent_overrides`` take precedence over the base
        policy, with ONE exception: a tool in :data:`DENY_FLOOR_TOOLS` can never
        be *raised* to ``allow`` by an override. An ``allow`` override on a floor
        tool is dropped and the base policy applies instead (an override to
        ``ask``/``deny`` — keeping or lowering — still takes effect). Unknown
        tools fail closed to ``ask`` — EXCEPT :data:`READ_ONLY_WEB_TOOLS`, whose
        ``ask``/unknown resolution upgrades to ``allow`` (an explicit ``deny``
        on them still wins).
        """
        # Next leaps 11-a (third and fifth review): a tool held for the PC is
        # DENY wherever the registry would refuse it (a turn from a paired
        # phone; work no person at this PC started once a phone was paired),
        # so no lane shows a card whose Allow could not be kept. ``args``: the
        # call's arguments, where a lane decides about one call (a tool held
        # only for some of them, phone/allowed.PHONE_HELD_WHEN).
        if self.held(tool_name, args):
            return PermissionMode.DENY
        raw = None
        if agent_overrides and tool_name in agent_overrides:
            candidate = agent_overrides[tool_name]
            # Deny-floor: an agent-definition override must not RAISE a
            # host-touching tool to "allow". Drop such an override and fall
            # through to the base policy; ask/deny overrides still apply.
            if (
                tool_name in DENY_FLOOR_TOOLS
                and str(candidate) == PermissionMode.ALLOW.value
            ):
                candidate = None
            raw = candidate
        if raw is None and tool_name in self._base:
            raw = self._base[tool_name]
        if raw is None:
            mode = PermissionMode.ASK  # fail-closed default for unknown tools
        else:
            try:
                mode = PermissionMode(raw)
            except ValueError:
                mode = PermissionMode.ASK
        # Read-only web retrieval tier: an ``ask`` here is unanswerable headless
        # (fail-closed deny), so it upgrades to ``allow`` — this is what lets
        # researcher agents and scheduled workflows actually search. Only ASK is
        # touched: an explicit deny (base or override) resolved above passes
        # through unchanged, so a user denial always wins.
        if mode is PermissionMode.ASK and tool_name in READ_ONLY_WEB_TOOLS:
            return PermissionMode.ALLOW
        return mode

    def authorize(
        self,
        tool_name: str,
        args: dict,
        agent_overrides: dict[str, str] | None = None,
        session_allow: "Iterable[str] | None" = None,
        *,
        grants: "GrantStore | None" = None,
        scopes: "list[tuple[str, str]] | None" = None,
        call_name: str = "",
        quarantined: bool = False,
        card_allow: "Iterable[str] | None" = None,
    ) -> PermissionDecision:
        """Decide one call. ``grants``/``scopes`` (v1.299.0): the standing
        grant store and the scopes THIS call runs under (``[("goal", id),
        ("agent", name), ("project", id), ("chat", "chat")]``); consulted
        ONLY for an ASK that nothing above lifted — a deny (base, override,
        low trust) is decided before the store is read, so a grant can never
        lift one. ``call_name`` is the tool NAME the call was made by when it
        differs from ``tool_name`` (the permission key); a grant stores the
        name, the match accepts either.

        ``quarantined`` (v1.299.0, the pack-tool quarantine): every MCP tool
        shares the permission key ``mcp_call``, so a per-run name grant on
        ``mcp_call`` — or a standing grant — would lift a tool the user never
        knowingly installed before the platform's quarantine resolver was
        ever consulted. A quarantined tool is lifted by NEITHER of those: it
        stays an ASK (a card where the origin can ask, the resolver's refusal
        headless) until ``POST /mcp/servers/{s}/tools/{t}/trust`` — and the
        ONE lift it keeps is the user's answer to a card about THIS tool
        (``call_name`` in ``session_allow``; review fix, see below). The
        registry passes it for every tool :func:`asks_each_use` names: a
        LOCKED app's tool takes this same path (owner decision 8, v1.529.0).

        ``card_allow`` (third fix plan, PG1/K1): the names the USER allowed
        on a card about that tool (once, or for this conversation), handed
        apart from ``session_allow`` — which a chat lane also fills with
        every name it ARMED (an app switched on for the chat arms each of its
        tools by name). When given, a held-back tool is lifted ONLY by its
        own name in ``card_allow``; when ``None`` (a caller that keeps one
        set: the agent runtime, whose set holds the card answers and the
        names the user typed at the door), ``session_allow`` is read as
        before. For a held-back tool an ``allow`` from an override or the
        base policy lifts nothing either (a ``deny`` still denies)."""
        mode = self.mode_for(tool_name, agent_overrides, args=args)
        if mode is PermissionMode.DENY:
            # A hard deny is NEVER lifted by a session grant — safety floor.
            # Next leaps 11-a: a hold for the PC says so (``held``).
            held = self.held(tool_name, args)
            return PermissionDecision(False, mode, held or "denied by policy", held=held)
        if mode is PermissionMode.ALLOW:
            if not quarantined:
                return PermissionDecision(True, mode, "allowed by policy")
            # HELD BACK (PG1): an allow that came from arming (the chat's
            # override for the app's shared key) or from a blanket base
            # policy is not the user's answer about THIS tool. It asks.
            mode = PermissionMode.ASK
        # mode is ASK
        # Per-session grant: the user bundle-approved this tool for THIS task
        # before it ran, so we don't re-ask (and headless doesn't fail-close it).
        # This is ALSO the sanctioned way to grant a DENY_FLOOR_TOOLS capability
        # for one task — the deny-floor blocks agent definitions from raising it,
        # but an explicit interactive session grant on an ``ask`` floor tool still
        # lifts it here (a base ``deny`` above is never lifted).
        if quarantined:
            # QUARANTINE (v1.299.0): the SHARED key (``mcp_call`` — a sibling's
            # "for this run", the pack's switch) lifts nothing, and no standing
            # grant does. The ONE lift kept is the user's own answer to THIS
            # tool's card: both lanes hand the registry ``{<tool name>,
            # "mcp_call"}`` for once/conversation, and the tool's NAME is a
            # string only a card about this tool (or the user naming it at the
            # door) can add. Without it a card's Allow ran nothing (review fix).
            # PG1 (third fix plan): a caller that hands its card answers
            # apart (`card_allow`, both chat lanes) is read from THAT set
            # only — its `session_allow` also holds every name it armed.
            own = call_name if call_name and call_name != tool_name else ""
            lifts = card_allow if card_allow is not None else session_allow
            if own and lifts is not None and own in lifts:
                return PermissionDecision(True, mode, "granted for this task")
            session_allow = None
            grants = None
        if session_allow is not None and tool_name in session_allow:
            return PermissionDecision(True, mode, "granted for this task")
        # STANDING GRANT (v1.299.0): the user answered "always" to THIS call
        # (exact arguments) in one of these scopes, or the goals ladder
        # granted the tool for a goal. Read AFTER the deny check above (a
        # deny is never lifted) and after the name grant (which already said
        # yes). The store refuses an any-args grant on a floor tool at match
        # time, so ``shell`` lifts only for the exact command.
        if grants is not None and scopes:
            try:
                hit = grants.match(
                    scopes,
                    call_name or tool_name,
                    args,
                    aliases=((tool_name,) if call_name and call_name != tool_name else ()),
                )
            except Exception:  # noqa: BLE001 — a store fault must never widen OR crash a call
                hit = None
            if hit is not None:
                return PermissionDecision(
                    True, mode, f"standing grant {hit.id}", grant_id=str(hit.id)
                )
        if self._ask_resolver is None:
            return PermissionDecision(
                False, mode, "requires approval; no resolver in headless mode"
            )
        granted = bool(self._ask_resolver(tool_name, args))
        if granted:
            interactive = getattr(self._ask_resolver, "interactive", True)
            return PermissionDecision(
                True, mode, "approved by user" if interactive else "auto-approved"
            )
        # A refusal must never be attributed to someone who was never asked.
        # The daemon's resolver is a fixed allowlist with no human attached, so
        # saying "rejected by user" invented a decision the user did not make —
        # and left them looking for a prompt that had never appeared.
        if getattr(self._ask_resolver, "interactive", True):
            return PermissionDecision(False, mode, "rejected by user")
        return PermissionDecision(False, mode, nobody_to_ask_refusal(tool_name))


def nobody_to_ask_refusal(tool_name: str) -> str:
    """The refusal when an approval was needed and nothing could ask the user
    (third fix plan, PG10). Read by the model and shown on the Activity page,
    so plain words: no ``allow_tools``, no ``permissions.<tool>``. A floor tool
    (:data:`DENY_FLOOR_TOOLS`) is never advised to Settings, which refuses to
    let one run without asking (``settings/writer._check_permission``).

    The opening words "needs approval and nothing here could ask" are matched
    by ``agents/fix_request._NOTHING_ASKED`` and ``detections/ledger.
    _REFUSAL_MARKERS`` — keep them."""
    lead = f"{tool_name} needs approval and nothing here could ask you, so it was not run."
    if tool_name in DENY_FLOOR_TOOLS:
        return (
            f"{lead} It is one of the tools that always ask first: ask for it in a "
            "chat in the Iron Jarvis window, where you can approve it."
        )
    return (
        f"{lead} Ask for it in a chat in the Iron Jarvis window, where you can "
        'approve it, or set this tool to "Run without asking" in Settings.'
    )
