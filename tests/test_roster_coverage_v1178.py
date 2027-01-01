"""ROSTER COVERAGE (v1.178.0): a capability that is not on a roster does not exist.

Five capabilities shipped into the registry, the permission table and chat's
auto-arming — and reached NO agent session, because nothing added them to a
definition in ``agents/types.py``. ``runtime.py`` advertises exactly
``registry.specs(agent_def.tools)``, so a name that is not on the list is not a
tool the model can see:

    history_search  v1.142  — the memory steward's own prompt told the session to
                              "pull more of it with history_search"
    workflow_list   v1.172  — an agent authoring workflows could not see the ones
                              the user already had
    view_image      v1.174  — registered platform-wide since v1.89; "gives any
                              agent EYES", on no definition, so no eyes
    worklist_*      v1.177.0 — a bulk run had no durable record and finished nothing
    rename_file     v1.177.2 — the acceptance job IS "rename these files" and
                              nothing on any roster could rename one

Every one was found by a LIVE JOB FAILING, never by a test. This file turns the
pattern into assertions: names on a roster must exist in the registry, and the
tools the acceptance job needs must be REACHABLE by the definition that runs it.

Reach is measured through ``registry.specs(definition.tools)`` — the exact call
the runtime makes — because that call SILENTLY DROPS any name the registry does
not serve. A roster entry the registry lost is invisible at every other layer.
"""

from __future__ import annotations

import pytest

from iron_jarvis.agents.supervisor import WORKLIST_MARKER, with_worklist
from iron_jarvis.agents.types import AgentDefinition, get_agent_definition
from iron_jarvis.core.models import AgentType
from iron_jarvis.tools.builtins import default_registry
from iron_jarvis.worklist import WORKLIST_TOOL_NAMES

# `custom:*` and `mcp:*` are ALLOWLIST SENTINELS, not tool names. ToolRegistry
# .specs() expands them at advertise time (`wild` / `mcp_wild` in registry.py)
# to every user-authored / connected-MCP tool. No tool is ever registered under
# either literal string, so an existence check that does not exclude them
# reports two permanent false positives and gets muted — which is exactly how a
# check like this stops catching the real thing.
_SENTINELS = ("custom:*", "mcp:*")

# THE ACCEPTANCE JOB — "organise this folder of documents", the job the app is
# repeatedly tested on: survey the folder, read every file (including the PDFs
# and the scans), then rename each file to what it turned out to be. Each entry
# names the release that had to ADD it after a live run failed without it.
#
# These strings are PRINTED by a failing assertion, so they stay ASCII: the
# Windows console this project is developed on renders an em dash as a
# replacement char, and a loud message is only loud if it is readable.
_ACCEPTANCE_TOOLS = {
    "list_files": "survey the folder - the job's first move",
    "read_file": "read a plain file",
    "read_document": "read pdf/docx/xlsx/pptx/csv as text",
    "extract_pdf": "pull text + tables out of a PDF",
    # v1.174.0: on the platform since v1.89, on no definition until v1.174 — a
    # scanned receipt is unreadable without it and the run reports an empty file.
    "view_image": "v1.174.0 - eyes; a scan is unreadable without it",
    # v1.177.2: the traced run shelled out instead and renamed nothing.
    "rename_file": "v1.177.2 - the job is literally 'rename these files'",
}


def _missing_from_registry(registry, names) -> list[str]:
    """Names ``registry`` does not serve, sentinels excluded (see _SENTINELS)."""
    have = set(registry.names())
    return sorted({n for n in names if n not in _SENTINELS and n not in have})


def _advertised(registry, definition: AgentDefinition) -> set[str]:
    """The tool names a RUN of ``definition`` would actually see.

    ``registry.specs(agent_def.tools)`` is what ``agents/runtime.py`` calls to
    build the provider's tool list, so this is reach as the model experiences
    it — not what the roster list claims.
    """
    return {
        spec.get("name") for spec in registry.specs(list(definition.tools))
    } - {None}


def _missing_reach(registry, definition: AgentDefinition, wanted) -> list[str]:
    """Of ``wanted``, the names ``definition`` cannot reach on ``registry``."""
    advertised = _advertised(registry, definition)
    return sorted(n for n in wanted if n not in advertised)


# --------------------------------------------------------------------------- #
# 1. Every name on every builtin roster is a tool that exists
# --------------------------------------------------------------------------- #
def test_every_builtin_roster_tool_exists_in_the_registry(platform):
    """A roster naming a tool that was renamed or removed fails HERE, loudly.

    Run against the PLATFORM registry (~88 tools), not ``default_registry``:
    the builtin registry serves only the seven file tools, so it can say nothing
    about `extract_pdf` or `worklist_add`. Nothing is silently skipped — a name
    absent from both is reported.
    """
    broken: dict[str, list[str]] = {}
    for agent_type in AgentType:
        definition = get_agent_definition(agent_type)
        missing = _missing_from_registry(platform.registry, definition.tools)
        if missing:
            broken[agent_type.value] = missing
    assert not broken, (
        "agent definitions in agents/types.py name tools the registry does not "
        "serve - a rename or a removal left the roster behind, and every session "
        f"of these types advertises one fewer tool than the list claims: {broken}"
    )


def test_the_allowlist_sentinels_are_not_registered_tools(platform):
    """Why the exclusion above exists, pinned: the sentinels are expansions and
    the registry holds nothing under those names, so an unfiltered check would
    report them forever."""
    for sentinel in _SENTINELS:
        assert platform.registry.get(sentinel) is None
        assert sentinel not in platform.registry.names()
    assert _missing_from_registry(platform.registry, list(_SENTINELS)) == []


def test_default_registry_serves_the_file_core_including_rename(platform):
    """The builtin registry is the OTHER half of the v1.177.2 hole: a roster
    name is worthless if nothing registers the tool. ``rename_file`` is asserted
    at BOTH layers so a fix at one layer alone cannot read as complete."""
    names = set(default_registry().names())
    assert {"read_file", "write_file", "edit_file", "rename_file",
            "list_files", "grep"} <= names
    # The builtin registry's names must survive into the platform's, or the
    # rosters that name them are pointing at the shadowed copy.
    assert names <= set(platform.registry.names())


# --------------------------------------------------------------------------- #
# 1b. THE DIRECTION THAT ACTUALLY FAILED (added in review)
# --------------------------------------------------------------------------- #
# The check above runs roster -> registry: a roster naming a tool nobody serves.
# That has never once been the bug. All five incidents in this file's header ran
# the OTHER way — the tool was registered, permissioned and auto-armed, and no
# roster named it — and the only guard against that here was the six hand-listed
# entries of ``_ACCEPTANCE_TOOLS``. A capability shipped next release still
# reaches no session and every test above stays green.
#
# So: every registered tool must be reachable by SOME builtin definition, or be
# listed below. The list is a SNAPSHOT taken in review, not a blessing — the
# names under OPEN are current gaps of exactly the shape that shipped five
# times, and this file cannot fix them (that is a change to ``agents/types.py``,
# which it does not own). What the assertion buys is the forcing function that
# was missing: registering a NEW tool and giving it to nobody now goes red at
# the moment it happens instead of at the next live job.
#
# Custom/MCP tools are excluded by construction, not by name: the `custom:*` and
# `mcp:*` sentinels already reach every one of them, so a registry holding them
# is covered. (A bare test platform has none, but a fixture that registered one
# would otherwise report a phantom orphan.)
_OFF_ROSTER_BY_DESIGN = {
    # THE LOOKUP (capability search plan, Phase 1): chat arms it in its own
    # place while the `capability_search` setting is on
    # (chat_turn._resolve_armed_tools); agent runs keep their own tool lists.
    "find_capability",
    # TOOL SCRIPTS (v1.470.0): offered by chat beside a turn's read-only
    # tools (chat_turn._resolve_armed_tools) and, since v1.473.0, armed for
    # an agent run at the runtime seam; a custom agent can list it by name.
    # No built-in roster carries it.
    "tool_script",
    # Leap 06-a: "rehearse it" is the USER's request about one of their rules
    # or schedules, armed by both chat lanes from their words
    # (settings/records._REHEARSE_WORDS); an agent run has no use for it, and
    # a rehearsal cannot start another (the tool refuses inside one).
    "rehearse",
    # v1.473.0: many file changes after ONE approval card. Chat's stream lane
    # ask-arms it beside the script tool; a run has no card for a whole list.
    "apply_changes",
    # v1.473.0: chat changes a skill when asked (its card); agents may make
    # one on some rosters but none changes the user's.
    "skill_update",
    # LIVE EXCEL (v1.466.0): reached from CHAT, where a person is present.
    # They act on whatever workbook is open on the user's screen, outside any
    # run's work folder, so no agent roster carries them.
    "excel_live_look", "excel_live_edit",
    # LIVE WORD (idea 32-a): the same, for the document open in Word.
    "word_live_look", "word_live_edit",
    # LIVE POWERPOINT (idea 32-b): and for the deck open in PowerPoint.
    "slides_live_look", "slides_live_edit",
    # HAND OFF (v1.474.0): served ONLY over a Build › Code session's own MCP
    # link while its "Hand off" box is ticked (mcpserver CAPABILITY_TOOLS);
    # an agent run is never a Code session, so no roster carries them.
    "code_handoff_start", "code_handoff_check", "code_handoff_stop", "code_handoff_list",
    # CONNECTED APPS (v1.528.0): served ONLY over the connector to an app the
    # owner connected (Claude desktop, Codex), through its one "record" box.
    "chat_record", "work_search",
    # Next leaps 44-a: served ONLY over the connector to an app the owner
    # connected, through its "work" box while the owner's switch for that app
    # is on (mcpserver/app_work); no roster carries them.
    "jarvis_task_start", "jarvis_task_check", "jarvis_task_stop",
    # Next leaps 44-b: the same box, the same reason.
    "jarvis_workflow_start",
    # Reached through `with_worklist`, not through a roster — asserted in §3.
    "worklist_add", "worklist_next", "worklist_done", "worklist_status",
    # YOUR BROWSER (v1.235.0) — reached from CHAT and, from Ship 4, from an
    # external Build harness over the outward MCP server. Deliberately on no
    # agent roster, and this is the one entry in this file where "unreachable by
    # an agent" is the FEATURE: these tools drive the browser the user is sitting
    # in front of, so they belong to a surface where the user is present to
    # approve a click. A background agent run at 3am has nobody to ask, and
    # handing it the user's logged-in sessions is the blast radius this
    # capability ships `off` to avoid. Chat arms them through
    # `tools/autoselect.AUTO_SAFE_TOOLS` (read tier) and the ask tier (acting
    # tier, Ship 3). `test_the_browser_read_tier_is_reachable_from_chat` below
    # pins that, so this exemption cannot quietly become "reachable by nobody".
    "browser_get_status", "browser_list_tabs", "browser_get_active_tab",
    # Ship 2 (v1.236.0) added the reading half of the same tier. Same reasoning,
    # and it gets stronger the more a browser tool can see: a snapshot of the page
    # the user is looking at belongs to a surface where the user is present.
    "browser_read_page", "browser_get_elements", "browser_screenshot",
    # Ship 3 (v1.237.0) added the acting half, and here the reasoning gets
    # STRONGER rather than weaker. These change a page in the browser the user
    # is logged into. They ride the ASK tier, so a call pauses for an approval
    # card — and a card needs somebody in front of it. A background agent run at
    # 3am has nobody to ask, which is exactly why none of these is on a roster.
    "browser_activate_tab", "browser_scroll", "browser_create_tab", "browser_close_tab",
    "browser_click", "browser_type", "browser_press_key", "browser_navigate",
    # v1.400.9: a whole form in one call — the same tier, the same reason.
    "browser_fill_form",
    # Next leaps 07-a: the Jarvis browser's status and its sign-in window.
    # The window is for the USER, who must be in front of it to sign in; a
    # background run has nobody there. Chat reaches both through the lookup
    # (capability_search/phrasings.py), pinned by
    # tests/test_leap07a_open_lock.py.
    "jarvis_browser_status", "jarvis_browser_open",
    # Next leaps 07-c: one site's yes is the person's, said in a chat (its
    # card asks every time); no run may give itself one
    # (tests/test_leap07c_site_yes.py).
    "jarvis_browser_site",
    # Next leaps 07-b: a recorded task's replay runs only through its
    # schedule's door (browser/replay.fire, with nobody there and both
    # yeses), never from a roster; any other caller is refused in words
    # (tests/test_leap07b_never_yours.py).
    "browser_replay",
    # SETTINGS FROM CHAT (calm UI redesign S3/S4) — the same reasoning as the
    # browser: they change the user's own configuration and ask for their
    # credentials, so they belong to the surface where the user is present to
    # see the "Setting changed [Undo]" card and paste into the secure card. A
    # background agent run must never change settings off its task text.
    # Chat arms them (settings.tools.wants_settings); pinned by
    # tests/test_settings_chat_tools_v1321.py.
    "config_list", "config_set", "config_change", "config_change_protected", "config_secret",
    # RECORDS FROM CHAT (redesign S5) — the same reasoning: changing or
    # removing the user's schedules and workflows, a channel's two-way switch,
    # connecting a channel or an app each asks on a card with an Undo where the
    # user is present. Chat arms them (settings.records.record_tools_for);
    # pinned by tests/test_settings_records_v1321.py.
    "schedule_update", "schedule_delete", "workflow_update", "workflow_delete",
    "workflow_schedule", "channel_toggle", "channel_connect", "app_connect",
    # The intelligence plan, release 11: a workflow's earlier versions, read and
    # put back from chat (a card + Undo where the user is present); pinned by
    # tests/test_intel_11_put_back.py.
    "workflow_versions", "workflow_put_back",
    # The rest of AUDIT §6.3 + "undo that" — same reasoning: a card + Undo where the user is present.
    "webhook_update", "webhook_delete", "sentinel_update", "sentinel_delete", "goal_update",
    "goal_delete", "reflex_create", "reflex_update", "reflex_delete", "grant_revoke", "config_undo",
    # v1.435.0 (chat-first plan Wave 3 group G): projects and the user's own
    # agents from chat — same reasoning: a card + Undo where the user is
    # present. Chat arms them (settings.records_projects.projects_tools_for,
    # through record_tools_for); pinned by tests/test_records_projects_v14350.py.
    "project_create", "project_update", "project_archive", "project_focus",
    "agent_create", "agent_update", "agent_pause", "agent_delete",
    # v1.435.0 (chat-first plan Wave 3 group H, settings/records_apps): an
    # app's switch / disconnect / import, a destination's removal / alerts —
    # a card + Undo where the user is present; pinned by
    # tests/test_apps_destinations_v14350.py.
    "app_switch", "app_disconnect", "app_import", "channel_remove", "channel_alerts",
    # v1.435.0 (chat-first plan, Wave 3 group I): Local only for THIS chat and
    # the change history — the same reasoning: the chat that owns the switch,
    # and the Undo card, are where the user is present. Chat arms them
    # (settings.records_history.history_tools_for); pinned by
    # tests/test_chat_history_tools_v14350.py.
    "chat_local_only", "changes_list", "change_undo",
    # v1.438.0 (chat-first plan Wave 4 group C): the user's own preferences,
    # lessons and chat personas — read, changed and removed where the user is
    # present (the card quotes the words; the Undo is on it). Chat arms them
    # (settings.records_self.self_tools_for); pinned by
    # tests/test_records_self_v14380.py.
    "preference_list", "preference_edit", "preference_forget", "lesson_add",
    "persona_create", "persona_update", "persona_delete",
    # v1.438.0 (chat-first plan Wave 4 group A, settings/records_build): the
    # night shift and a folder's coding-session defaults and team — a card +
    # Undo where the user is present (a night task then runs unattended on
    # the user's own say-so). Chat arms them (records_build.build_tools_for);
    # pinned by tests/test_records_build_v14380.py.
    "night_task_add", "night_task_list", "night_task_cancel", "night_task_move",
    "build_folder_show", "build_defaults_set", "build_defaults_clear", "build_team_set", "build_team_clear",
    # 22-a (R1.9): Iron Jarvis's check after each Build › Code reply, on or off
    # for a folder (a card + Undo where the user is present) and the newest
    # check of a session (read only); chat arms them
    # (records_build.build_tools_for); pinned by tests/test_records_build_checks_v1.py.
    "build_checks_set", "coding_reply_check",
    # The intelligence plan, release 6: "why is this chat getting full?" reads
    # the record of the chat it is ASKED IN, so it is chat's: chat arms it by
    # its words (tools.autoselect) and the lookup finds it. An agent run has
    # no chat to be full: a run's task words never arm it
    # (agents.runtime._CHAT_ONLY_AUTO) and inside a run it says so. Pinned by
    # tests/test_intel_06_chat_fullness.py.
    "chat_fullness",
    # The intelligence plan, release 8: it reads a part of a long result that
    # was kept for the chat, run or coding session it is asked in. No roster
    # lists it and no words arm it: a lane puts it on a turn only when that
    # turn's own result was kept (tools/kept_results.arm_chat / arm_run).
    # Pinned by tests/test_intel_08_kept_results_lanes.py.
    "kept_result_read",
    # The intelligence plan, release 5: "what did you check?" reads the one
    # record of checks for the chat it is ASKED IN, so it is chat's: chat
    # arms it by its words (tools.autoselect) and the lookup finds it. An
    # agent run's own checks are on its result card. Pinned by
    # tests/test_intel_05_what_was_checked_tool.py.
    "checks_list",
    # Next leaps 12-a: coding work from the phone — the card goes to the
    # sender the phone door proved, so only the phone's own chat turn arms it
    # (records_build.build_tools_for, phone_code.door_open); an agent run has
    # nobody's phone to ask. Pinned by tests/test_leap12a_tool_starts_nothing.py.
    "code_start",
    # Next leaps 12-b: following and carrying on that work — the same door
    # (records_build.phone_code_follow_tools: the phone's own turn, a sender
    # with work of their own today). Pinned by tests/test_leap12b_carry_on.py
    # and tests/test_leap12b_status_stop.py.
    "code_list", "code_carry_on",
    # Next leaps 23-c (R4.13): the council asked in chat — its card is the
    # start card, asked every time; chat arms it (records_build.build_tools_for);
    # pinned by tests/test_council_chat_v1.py.
    "council_start",
    # 26-a (R2.16): the review comments on a coding session's pull request
    # (read only) and "Stop telling me about comments here" (a card + Undo
    # where the user is present); chat arms them (records_build.build_tools_for);
    # pinned by tests/test_records_pr_comments.py.
    "pr_comments_list", "pr_comments_quiet",
    # 24-a (R3.6): the board's Coding view in words (read only); chat arms it
    # (records_build.build_tools_for); pinned by tests/test_board_coding_tool_v1.py.
    "coding_board",
    # 29-a (R3.9): a folder's sealed room for night tasks (the Tonight card's
    # answer); chat arms it (records_build.build_tools_for); pinned by
    # tests/test_sealed_room_chat.py.
    "night_room_set",
    # 29-e (R5.22): what a Build › Code session's tool reports about its own
    # protection (read only); chat arms it (records_build.build_tools_for);
    # pinned by tests/test_sealed_room_tools.py.
    "coding_tool_protection",
    # 29-b (R4.33): a coding session's own "Sealed room" switch (off asks on
    # its card; Undo); chat arms it beside night_room_set; pinned by
    # tests/test_sealed_room_session.py.
    "coding_session_sealed",
    # 26-c (R3.11): a folder's "Queue issues labelled jarvis" switch (a card +
    # Undo where the user is present); chat arms it (records_build.build_tools_for);
    # pinned by tests/test_github_issues_chat.py.
    "night_issues_set",
    # Next leaps 46-b (R3.31): the Tonight row's two presses on a task held for
    # its account (a card + Undo where the user is present); chat arms it
    # (records_build.build_tools_for); pinned by tests/test_next_leaps_46b_chat.py.
    "night_task_answer",
    # 25-c (R5.17): merge from chat — what would be merged, the merge (its
    # card is the preview, asked every time) and its Undo; chat arms them
    # (records_merge.merge_tools_for); pinned by tests/test_landing_chat_v1.py.
    "night_land_preview", "night_land", "night_land_undo",
    # v1.438.0 (chat-first plan Wave 4 group B, settings/records_connections):
    # a model server, its default model, an Iron-Proxy account and a memory
    # base from chat — a card + Undo where the user is present; pinned by
    # tests/test_records_connections_v14380.py.
    "model_server_add", "model_server_default", "model_server_remove", "account_add", "memory_base_add",
    # v1.448.0 (Wave A item 4, settings/records_tools): a tool server (an MCP
    # server) and a web service (a REST hookup) from chat — a card + Undo where
    # the user is present; pinned by tests/test_records_tools_v14480.py.
    "mcp_server_add", "web_service_add",
    # SELF-CARE (v1.344.0): chat arms the readers via autoselect.AUTO_SAFE_TOOLS
    # and the repairers via ASK_TIER_TOOLS; pinned by
    # tests/test_autoselect_failure_vocab_v1344.py
    "app_health", "pack_status", "run_doctor", "pack_restart", "provider_rescan",
    # MEDIA IN CHAT (v1.346.0): `generate_media` SPENDS the user's credits on
    # a hosted service, so every paid call needs a card and a card needs
    # somebody in front of it — the same reasoning as the acting browser
    # tools. A background agent run at 3am has nobody to ask, which is why no
    # builtin roster carries it. Chat ASK-arms it from a media-making sentence
    # (autoselect.ASK_TIER_TOOLS + the v1.346.0 rule; pinned by
    # tests/test_media_vocab_v1346.py) and a run escalated FROM a chat
    # inherits the chat's armed tools, with the chat's thread id so the
    # media comes home (tests/test_generate_media_tool_v1346.py).
    "generate_media",
    # A REST HOOKUP JARVIS CAN CALL (v1.357.0, G84): `rest_call` reaches the
    # user's own service with their saved key, and every call needs a card
    # (a call that changes something asks every time) - the same reasoning
    # as the acting browser tools: a card needs somebody in front of it. The
    # stream chat lane ASK-arms it when a message names a saved hookup
    # (integrations/hookups.named_hookup_ask_tools); pinned by
    # tests/test_rest_call_v13570.py.
    "rest_call",
    # THE IJ HARNESS TOOLS (v1.364.0, Phase 1): armed by the IJ harness
    # (Phase 3/4) — the build session arms them by name for the model family
    # it serves (the dialect table). Deliberately on NO roster and in no
    # autoselect rule yet, so the agent rosters' tool counts and every chat
    # turn are exactly what they were; they are REGISTERED so a caller can
    # arm them by name (tests/test_harness_tools_parity_v1364.py pins that).
    "multi_edit", "apply_patch", "glob", "file_outline", "symbol_info", "plan_update", "notebook_edit",
    "mcp_list_resources", "mcp_read_resource",
    "process_start", "process_read", "process_write", "process_stop",
    # IJ HARNESS SESSIONS (v1.367.0, Phase 4): a question for the user and
    # the plan-mode door. Both need a PERSON watching a Build session's turn
    # (harness/mode.plan_tools arms them only there); an agent run at 3am has
    # nobody to answer. Pinned by tests/test_build_sessions_v1367.py.
    "ask_user", "exit_plan_mode",
    # v1.371.0: looking at the user's dev server — armed by an IJ harness
    # turn only (harness/mode.CODING_TOOLS), like the coding tools above.
    "page_screenshot",
    # v1.376.0: the agent's own browser (harness/page_act) — the same rule.
    "page_open", "page_click", "page_type", "page_read",
    # v1.421.0 (Wave 1, A4): read-only git for the team's REVIEWER only —
    # harness/helpers.helper_definition arms it for a review-only helper and
    # nothing else does (tests/test_git_read_v14210.py pins that).
    "git_read",
    # v1.604.0 (the team talks): a worker's question to its team lead. Armed
    # only for a worker on a coding session's team (harness/helpers.
    # helper_definition); tests/test_ask_lead_v1604.py pins that.
    "ask_lead",
    # Next leaps 41-b: a task another computer sent asks that computer's
    # person a question. Armed only for that task's own run whose sender
    # allows it (agents/runtime, remote_ask.may_ask); pinned by
    # tests/test_next_leaps_41b_ask_back.py.
    "ask_sender",
    # v1.606.0: a worker's note for its team; the same arming
    # (tests/test_team_talk_v1606.py pins that).
    "tell_team",
    # v1.805.0 (Native Swarm): armed ONLY in Chat › Code turns when
    # team.mode == "swarm" (lead gets all 7, workers get post/read/wait);
    # never armed in plain chat, Solo, Standard Team, or agent rosters.
    # Pinned by tests/test_ns_engine_v1805.py.
    "swarm_plan", "swarm_spawn", "swarm_post", "swarm_read", "swarm_wait",
    "swarm_merge", "swarm_retire",
    # v1.499.0 (leap 3 Phase 3): the owner's clients from chat, where the
    # owner is present (the card names the client; the Undo is on it); chat
    # arms them (settings.records_clients.clients_tools_for). Pinned by
    # tests/test_clients_chat_v1499.py.
    "client_list", "client_answer", "client_update", "client_preference_add",
    "client_preference_change", "client_preference_forget",
    # v1.506.0 (north-star plan 6.2, 6.3): the Improvements page's suggestions
    # (answering one is the OWNER's card) and a backup of Iron Jarvis made now,
    # from chat, where the owner is present; chat arms them
    # (settings.records.record_tools_for). Pinned by
    # tests/test_north_star_suggestions_v1506.py and _reach_v1506.py.
    "suggestion_list", "suggestion_answer", "backup_now",
    # 18-a: the results of the changes the OWNER accepted, from chat, where
    # the owner asks "did that change help?"; chat arms it
    # (settings.records.record_tools_for). Pinned by
    # tests/test_next_leaps_18a_results.py.
    "change_results",
    # 17-b: the night review run now, from chat, where the owner asks for it
    # (a card every time); chat arms it (settings.records.record_tools_for).
    # Pinned by tests/test_next_leaps_17b_morning_line.py.
    "night_review_run",
    # Next leaps 41-a: what a paired computer may do here, shown and turned
    # OFF from chat, where the owner is present (its Undo is the owner's own
    # press); chat arms them (settings.records_peers.peers_tools_for). An
    # agent run has no business changing what another computer may do.
    # Pinned by tests/test_next_leaps_41a_peer_switches.py.
    "peer_allows", "peer_allow_off",
    # Next leaps 41-c: this chat sent to a paired computer, from chat, where
    # the owner is present (a card every time, "Allow once" only); chat arms
    # it by its words (tools/autoselect._ASK_RULES). An agent run never sends
    # a chat away. Pinned by tests/test_next_leaps_41c_hand_over.py.
    "send_to_computer",
    # Next leaps 44-a: which other apps may hand Jarvis tasks, shown and
    # turned OFF from chat, where the owner is present (its Undo is the
    # owner's own press); chat arms them (settings.records_app_tasks). An
    # agent run has no business changing what another app may do. Pinned by
    # tests/test_next_leaps_44a_app_tasks.py.
    "app_tasks", "app_tasks_off",
    # Next leaps 35-a: other programs' windows on this PC, read only from a
    # chat-page turn where the owner answers each program's question; chat
    # arms them (autoselect.wants_desktop, settings.records_desktop). An
    # agent run's roster never carries them. Pinned by tests/test_leap35a_*.
    "desktop_windows", "desktop_look", "desktop_programs", "desktop_program_off",
    # Next leaps 35-b: acting in an allowed program's window, only from a
    # chat-page turn the owner can watch and stop (each acting tool is on the
    # deny floor; chat arms them through autoselect.wants_desktop_act). An
    # agent run's roster never carries them. Pinned by tests/test_leap35b_*.
    "desktop_press", "desktop_type", "desktop_choose", "desktop_key",
    # Next leaps 35-c: a task saved from what Jarvis did there, from the chat
    # it was done in (the owner watched it), and its run, only through its
    # schedule's door (desktop/replay.fire, with nobody there and both
    # yeses). An agent run's roster never carries them. Pinned by
    # tests/test_leap35c_*.
    "desktop_save_task", "desktop_replay",
    # Next leaps 11-a: the paired phones, shown and switched OFF from chat,
    # where the owner is present (letting one in again is the owner's own
    # press on the PC); chat arms them (settings.records_phone). An agent
    # run has no business switching a phone off. Pinned by
    # tests/test_leap11a_phone_records.py.
    "phone_status", "phone_switch_off",
    # Next leaps 10-c: one file sent to the phone, asked for in chat, where
    # the owner is present (a card every time on the PC; on the phone only
    # into the chat that asked); chat arms it by its words
    # (comm.phone_send.tools_for). An agent run never sends a file out by
    # itself. Pinned by tests/test_leap10c_send_to_phone.py.
    "phone_send",
    # Next leaps 43-a: the model library from chat, where the owner is
    # present (a download asks on its own once-only card, every time); chat
    # arms them (settings.records_library.library_tools_for). Pinned by
    # tests/test_next_leaps_43a_library.py.
    "model_library", "model_download",
    # Next leaps 43-b: Load, Unload and Remove from chat, armed by the same
    # words (Remove asks on its own once-only card, every time). Pinned by
    # tests/test_next_leaps_43b_load.py.
    "model_load", "model_unload", "model_remove",
    # Next leaps 43-d: try a model on THIS chat's last questions; chat arms it
    # by the same words (it needs the chat it was asked in). Pinned by
    # tests/test_next_leaps_43d_try.py.
    "model_try",
    # The intelligence plan, release 9: what the owner's own models are good
    # at, and measuring one, asked in chat where the owner is present; chat
    # arms them (settings.records_models.model_tools_for). An agent run has
    # no reason to use the owner's model server for a measurement. Pinned by
    # tests/test_intel_r9_chat_tools.py.
    "model_report", "model_measure",
    # v1.564.0 (idea 31-a): sorting a scan is a PLAN the owner looks at on a
    # card and confirms there (the press answers `stack_apply`'s ask); chat
    # arms the plan (`autoselect.wants_stack`). An agent run has no card to
    # show it on. Pinned by tests/test_leap31a_boundaries.py and _apply.py.
    "stack_plan", "stack_apply",
    # Idea 31-b: a FOLDER's plan is confirmed on its card too, and the press
    # answers `files_move`'s ask (one call, one Undo); no lane arms it for a
    # model. Pinned by tests/test_leap31b_files_move.py.
    "files_move",
    # Next leaps 46-a: what everything cost, asked in chat, where the owner is
    # present and the turn's client wall decides what may be named; chat arms
    # it (settings.records_usage.usage_tools_for). Pinned by
    # tests/test_next_leaps_46a_usage_by.py.
    "usage_report",
    # Next leaps 04-b: a folder's open item closed or reopened from chat, at
    # the owner's own words (D-04.3: an item that only looks done is the
    # owner's to close); chat arms them (chat_turn.settings_ask_tools →
    # workmap/open_item_tools.open_item_tools_for). An agent run reports;
    # it never clears the owner's list. Pinned by tests/test_open_items.py.
    "open_item_close", "open_item_reopen",
    # Next leaps 28-a: the folder's coding record, asked in chat, where the
    # owner is present and the turn's client wall decides what may be named;
    # chat arms it (settings.records_scoreboard.scoreboard_tools_for). Pinned
    # by tests/test_scoreboard_words.py.
    "coding_record",
    # Plug-in plan P1a: what the owner plugged in, asked in chat; chat arms it
    # Plug-in plan P1a–P1c: chat's read-only list & inspect and per-project
    # switch, armed by chat (settings.records_plugins.*). An agent run never
    # inspects or flips plug-in scopes. Pinned by tests/test_plugins_chat_p1a.py
    # and tests/test_plugins_real_wiring.py.
    "plugin_list", "plugin_inspect", "plugin_scope_set",
    # Next leaps 15-b: what memory gave the chat's last reply, and That's
    # wrong on one of its items. Both work on a CHAT's own reply list, so
    # chat arms them (settings.records_memory.memory_tools_for); an agent run
    # has no such list. Pinned by tests/test_next_leaps_15b_fix.py.
    "memory_used", "memory_fix",
    # Leap 08-a: goal_start makes a goal one of the user's agents keeps at,
    # starting its first try and spending its budget: the owner's own
    # request, on a card. Chat arms it (settings.records.record_tools_for);
    # an agent run never starts unattended work of its own this way. Pinned
    # by tests/test_leap08a_goal_start_tool.py.
    "goal_start",
    # C5: PC Chat controls for Coding Sessions (Chat > Code / Build > Code),
    # Team Missions and the Agent Assignment Queue. Armed in PC Chat by
    # settings.records_build.build_tools_for (readers are allow/READONLY;
    # writers are ask-tier and show approval cards). An unattended agent run
    # does not launch or steer coding sessions or missions from this chat door.
    "coding_session_list", "coding_session_start", "coding_session_steer",
    "mission_list", "mission_start",
    "assignment_list", "assignment_manage",
    # Option B: sealed interactive views rendered inside a chat thread's side
    # canvas (microapp://<id>). Chat turns open and update views for the active
    # conversation; unattended background agent runs have no side canvas to
    # display them on. Pinned by tests/test_microapps_core.py and
    # tests/test_microapps_routes.py.
    "microapp_render", "microapp_update",
}

#: The eight that CHANGE something, named once so the exemption above and the
#: reachability pin below cannot drift apart.
_BROWSER_ACTING = frozenset({
    "browser_activate_tab", "browser_scroll", "browser_create_tab", "browser_close_tab",
    "browser_click", "browser_type", "browser_press_key", "browser_navigate",
    # v1.400.9: a whole form in one call.
    "browser_fill_form",
})
_OFF_ROSTER_OPEN = {
    # v1.577.0: searches the tools of the apps already in a CHAT reply and
    # brings what it finds into that reply (mcp/reach). An agent run that
    # holds an app (`mcp:*`) already holds every one of its tools.
    "app_tools_find",
    # Documents/media the acceptance job plausibly needs, on no definition:
    "convert_document",   # `_DOCUMENT_TOOLS` has read/write/extract_pdf, not this
    # Idea 32-c: a saved deck's words. A run whose TASK asks to change a deck
    # gets it from the task's words (`arm_for_task`; `_WRITE_TIER` keeps it off
    # a read-only agent): on a standing roster it cost every builder step ~530
    # tokens of definition (tests/test_agent_too_small_v14210.py went red).
    # Pinned by tests/test_leap32c_pptx_edit.py::
    # test_an_agent_run_asked_to_change_a_deck_gets_the_deck_editor.
    "pptx_edit",
    "batch_documents",    # whole-folder read without blowing the window
    "list_folder",        # lists a REAL folder (Downloads/Documents) — the
                          # acceptance job's folder is not always the workspace
    "image_convert", "image_resize", "image_info",  # view_image's siblings; only
                          # view_image was added in v1.174
    # Author + see a workflow but not run one:
    "workflow_run",
    # Skills: agents can search/load (`_KNOWLEDGE_TOOLS`) but not save one:
    "skill_create",
    # Web: researcher has browse/web_extract/web_look/web_search, not this
    # (v1.433.0, Wave 1 A17, moved on purpose: web_look joined the researcher
    # and the automation agent beside browse / web_extract):
    "web_fetch",
    "delegate_remote",
    # v1.434.0 (chat-first plan, Wave 2 group E, B1.3), moved on purpose:
    # `sentinel_add` joined the Automation agent (a watcher only suggests),
    # so it left this list.
    # v1.296.0: assign_work hands a job to another agent's queue. The two
    # builtins that coordinate (supervisor, planner) already delegate — a
    # second hand-out door on a coordinator is the fork-bomb shape — and a
    # worker type has no business queueing work for its peers unasked; a
    # custom agent opts in by naming it in its tool list.
    "assign_work",
    # v1.297.0: `notebook` is a custom agent's OWN NOTES.md. It is on no
    # builtin roster on purpose — the runtime arms it at the seam for every
    # `custom:<slug>` run after `arm_for_task` (a builtin has no folder, so
    # the tool would only ever refuse it). Reachability is pinned by
    # tests/test_agent_files_v1297.py::test_runtime_injects_the_notebook_and_arms_the_tool_for_a_custom_run_only.
    "notebook",
    # BRAIN PROFILES (v1.406.0): armed by the chat lanes and the runtime only
    # while a Brain Profile applies (the profile is the consent) — never on a
    # roster the user edits. Pinned by tests/test_brain_profiles_v1406.py.
    "brain_search", "brain_read", "brain_save", "brain_change",
    # Plausibly withheld on purpose (cost, consent, secrets) — NOT verified here,
    # which is why they sit under OPEN rather than BY_DESIGN:
    "repl", "run_code", "secret_set", "secret_list",
    "pixio_generate", "pixio_models", "pixio_params", "pixio_status",
    "pixio_upload",
}
_OFF_ROSTER = _OFF_ROSTER_BY_DESIGN | _OFF_ROSTER_OPEN


def test_a_newly_registered_tool_reaches_some_agent_roster(platform):
    """A tool nobody can call is the bug this whole file exists for."""
    reachable: set[str] = set()
    for agent_type in AgentType:
        reachable |= set(get_agent_definition(agent_type).tools)
    sentinel_covered = set(platform.registry.custom_names()) | set(
        platform.registry.mcp_names()
    )
    orphans = sorted(
        set(platform.registry.names()) - reachable - sentinel_covered - _OFF_ROSTER
    )
    assert not orphans, (
        "these tools are registered, permissioned and armed - and named by NO "
        "agent definition, so no agent session can call them. That is exactly "
        "how history_search, workflow_list, view_image, the worklist and "
        "rename_file each shipped dead. Put each one on the roster that needs "
        "it in agents/types.py, or add it to _OFF_ROSTER_OPEN above WITH the "
        f"reason it is deliberately unreachable: {orphans}"
    )


def test_the_work_record_reaches_every_roster_that_searches_history(platform):
    """v1.547.0 (next leaps 13-a): ``work_history`` sits beside
    ``history_search`` on the knowledge rosters, so an agent can ask what was
    done before in a folder (reach measured the runtime's way)."""
    for agent_type in AgentType:
        definition = get_agent_definition(agent_type)
        if "memory_search" in definition.tools and "history_search" in definition.tools:
            assert "work_history" in _advertised(platform.registry, definition), agent_type


def test_the_browser_read_tier_is_reachable_from_chat(platform):
    """The one exemption above that is only honest if ANOTHER surface reaches them.

    Every other name in ``_OFF_ROSTER_BY_DESIGN`` is reached through
    ``with_worklist``, and §3 proves it. The browser read tier is reached from
    chat instead, so without this pin the exemption would be indistinguishable
    from the bug: three tools registered, permissioned, and callable by nothing.

    Asserted against the REGISTRY and the SELECTOR together, because either half
    alone can pass while the feature is dead — a name in ``AUTO_SAFE_TOOLS`` that
    the registry does not hold arms nothing, and a registered tool the selector
    has never heard of is never offered.

    THE SELECTOR HALF DRIVES REAL SENTENCES, and it has to. The first cut of this
    test asserted ``read_tier <= AUTO_SAFE_TOOLS`` — set membership — and was
    GREEN over a completely dead path: ``AUTO_SAFE_TOOLS`` is only the allowlist
    filter at the END of ``select_auto_tools``, and with no ``_RULES`` entry
    naming a browser tool the selector returned ``[]`` for every browser sentence
    a user could type. A membership assertion cannot see that, which makes it the
    exact instrument this file's own header warns about: green over the state its
    docstring calls the bug. So the pin below types what the user types.
    """
    from iron_jarvis.tools.autoselect import AUTO_SAFE_TOOLS, select_auto_tools

    read_tier = {
        "browser_get_status",
        "browser_list_tabs",
        "browser_get_active_tab",
        "browser_read_page",
        "browser_get_elements",
        "browser_screenshot",
    }
    registered = set(platform.registry.names())
    assert read_tier <= registered, (
        f"not registered: {sorted(read_tier - registered)} — platform.py builds the "
        "BrowserRuntime and registers browser_tools(browser)"
    )
    assert read_tier <= AUTO_SAFE_TOOLS, (
        f"not auto-armable: {sorted(read_tier - AUTO_SAFE_TOOLS)} — chat is the only "
        "surface that reaches these, so dropping one here makes it unreachable while "
        "this file's orphan check still passes"
    )
    # Sentence -> the tool that MUST come back for it. Each is a thing the user
    # says out loud about their own browser; between them they cover the three
    # tools, so no one of them can go dark while this test passes.
    wanted = {
        "what tabs do I have open in my browser?": "browser_list_tabs",
        "list my chrome tabs": "browser_list_tabs",
        "what page am I looking at right now?": "browser_get_active_tab",
        "what am I looking at?": "browser_get_active_tab",
        "is my browser connected to Jarvis?": "browser_get_status",
        "is my browser paired?": "browser_get_status",
    }
    for sentence, tool in wanted.items():
        armed = select_auto_tools(sentence)
        assert tool in armed, (
            f"{sentence!r} armed {armed} — {tool} was not offered, so nothing the "
            "user types reaches it. Membership in AUTO_SAFE_TOOLS arms nothing on "
            "its own: tools/autoselect._RULES needs a vocabulary entry awarding "
            "these names, and without one the read tier is reachable from NO "
            "surface and the _OFF_ROSTER_BY_DESIGN exemption above is a fiction"
        )
    # And the selector's own boundary: an unrelated request must not arm them.
    quiet = select_auto_tools("summarize the K-1 I just attached")
    assert not (read_tier & set(quiet)), (
        f"a document request armed browser tools: {sorted(read_tier & set(quiet))}"
    )


def test_the_browser_acting_tier_is_reachable_and_only_through_the_ask_tier():
    """The acting tools' exemption is honest ONLY if two things are true at once.

    They are on no agent roster (see ``_OFF_ROSTER_BY_DESIGN``), so if chat could
    not reach them either, eight tools would be registered and callable by nobody —
    the shape this file exists to catch. And if chat reached them through the AUTO
    tier they would run without asking, which is the opposite of what the deny floor
    and the approval card are for.

    So: reachable through ``select_ask_tools``, and absent from ``select_auto_tools``.
    Driven with sentences a user would actually type, never asserted as set
    membership — Ship 1 shipped a tier that was in ``AUTO_SAFE_TOOLS`` and armed by
    nothing, because membership without a rule arms nothing at all.
    """
    from iron_jarvis.tools.autoselect import select_ask_tools, select_auto_tools

    sentences = {
        "click the sign in button": "browser_click",
        "type my email into the form": "browser_type",
        "scroll down the page": "browser_scroll",
        "open a new tab": "browser_create_tab",
    }
    for sentence, expected in sentences.items():
        asked = [n for n in select_ask_tools(sentence) if n.startswith("browser_")]
        assert expected in asked, (
            f"{sentence!r} does not arm {expected} on the ask tier, so the tool is "
            "registered, permissioned and reachable by nothing"
        )

    # NOTHING auto-arms an acting tool — and the sentences that matter here are the
    # READING ones as much as the acting ones. The first version of this pin only
    # drove the four acting sentences and missed the realistic regression entirely:
    # an acting tool riding along on a READ rule ("what does this page say?" arming
    # browser_click beside browser_read_page). Arming IS granting in both chat lanes,
    # so an acting tool on the auto tier changes a page with no card and no ask.
    for sentence in (
        *sentences,
        "what does this page say?",
        "what page am I looking at?",
        "what tabs do I have open?",
        "read the page I have open",
        "take a screenshot of this page",
        "summarise this article for me",
    ):
        auto = [n for n in select_auto_tools(sentence) if n.startswith("browser_")]
        leaked = sorted(set(auto) & _BROWSER_ACTING)
        assert not leaked, (
            f"{sentence!r} auto-armed {leaked}. An acting tool on the auto tier is "
            "granted rather than offered, so it would change a page in the user's "
            "real browser with no approval card in front of anybody"
        )


# --------------------------------------------------------------------------- #
# 2. The acceptance job's coverage table
# --------------------------------------------------------------------------- #
def test_builder_reaches_every_acceptance_job_tool(platform):
    """The document-organisation job, tool by tool, against the BUILDER.

    BUILDER because that is what actually runs it: ``SessionCreate.agent_type``
    defaults to ``"builder"`` and ``orchestrator.run_session`` sends every
    non-SUPERVISOR session to ``runtime.run`` with the canonical definition.
    """
    builder = get_agent_definition(AgentType.BUILDER)
    missing = _missing_reach(platform.registry, builder, _ACCEPTANCE_TOOLS)
    assert not missing, (
        "the BUILDER cannot reach these acceptance-job tools, so a live "
        "'organise this folder' run will fail the same way the release named "
        "beside each one did: "
        + "; ".join(f"{n} ({_ACCEPTANCE_TOOLS[n]})" for n in missing)
    )


@pytest.mark.parametrize("tool_name", sorted(_ACCEPTANCE_TOOLS))
def test_acceptance_tool_is_on_the_builder_roster_by_name(tool_name):
    """The same table read off the roster LIST rather than through specs(), so
    a registry that stopped serving a tool and a roster that stopped naming it
    are distinguishable failures instead of one ambiguous red."""
    builder = get_agent_definition(AgentType.BUILDER)
    assert tool_name in builder.tools, (
        f"{tool_name} is not on the builder roster - {_ACCEPTANCE_TOOLS[tool_name]}"
    )


# --------------------------------------------------------------------------- #
# 3. The worklist reaches a BULK run
# --------------------------------------------------------------------------- #
def test_bulk_builder_reaches_the_worklist_tools(platform):
    """v1.177.0: the wrapped builder is what a bulk job runs, so the four
    worklist tools must be advertised by the WRAP, not merely registered."""
    bulk = with_worklist(get_agent_definition(AgentType.BUILDER))
    missing = _missing_reach(platform.registry, bulk, WORKLIST_TOOL_NAMES)
    assert not missing, (
        "with_worklist(builder) cannot reach the worklist tools, so a bulk run "
        "has no durable record and finishes nothing while reporting progress: "
        f"{missing}"
    )
    assert WORKLIST_MARKER in bulk.system_prompt, (
        "the roster half is fixed and the prompt half is open - a definition "
        "holding the worklist tools with no instruction to use them is the "
        "v1.142 hole half-fixed"
    )


def test_with_worklist_does_not_mutate_the_shared_builtin_definition():
    """``get_agent_definition`` hands back the MODULE-LEVEL record. Appending to
    its tools or its prompt in place would rewrite the builder for every later
    run in the process — the shared-mutable trap that made ``specs()``
    permanently rewrite tool schemas (v1.165.0)."""
    base = get_agent_definition(AgentType.BUILDER)
    tools_before = list(base.tools)
    prompt_before = base.system_prompt

    bulk = with_worklist(base)

    assert bulk is not base
    assert set(WORKLIST_TOOL_NAMES) <= set(bulk.tools)   # the copy got them
    assert base.tools == tools_before                    # the shared record did not
    assert base.system_prompt == prompt_before
    assert get_agent_definition(AgentType.BUILDER).tools == tools_before
    assert not (set(WORKLIST_TOOL_NAMES) & set(get_agent_definition(
        AgentType.BUILDER).tools))
    # Idempotent: wrapping the wrap adds nothing and doubles no prompt.
    twice = with_worklist(bulk)
    assert twice.tools == bulk.tools
    assert twice.system_prompt == bulk.system_prompt


# --------------------------------------------------------------------------- #
# 4. Proof the checks above can go red
# --------------------------------------------------------------------------- #
# A coverage test that cannot fail is worse than no test: it reads as proof.
# These mutate the roster IN MEMORY (monkeypatch — never the source, so the
# mutation cannot outlive the test) into the exact shape a shipped release was
# in, and require the helpers to name the missing tool.
def _crippled(base: AgentDefinition, *, drop: str = "", rename: tuple[str, str] = ()):
    tools = []
    for name in base.tools:
        if name == drop:
            continue
        tools.append(rename[1] if rename and name == rename[0] else name)
    return AgentDefinition(
        type=base.type,
        system_prompt=base.system_prompt,
        tools=tools,
        permission_overrides=dict(base.permission_overrides),
    )


def test_acceptance_check_catches_a_tool_dropped_from_the_roster(
    platform, monkeypatch
):
    """The v1.177.2 state, reconstructed: a builder with no ``rename_file``."""
    from iron_jarvis.agents import types as agent_types

    base = get_agent_definition(AgentType.BUILDER)
    monkeypatch.setitem(
        agent_types._DEFINITIONS, AgentType.BUILDER, _crippled(base, drop="rename_file")
    )
    builder = get_agent_definition(AgentType.BUILDER)
    assert "rename_file" not in builder.tools
    assert _missing_reach(platform.registry, builder, _ACCEPTANCE_TOOLS) == [
        "rename_file"
    ]


def test_existence_check_catches_a_tool_that_was_renamed_away(platform, monkeypatch):
    """The other direction: the roster still names a tool, the registry no
    longer serves it under that name. ``specs()`` would drop it in silence."""
    from iron_jarvis.agents import types as agent_types

    base = get_agent_definition(AgentType.BUILDER)
    monkeypatch.setitem(
        agent_types._DEFINITIONS,
        AgentType.BUILDER,
        _crippled(base, rename=("read_document", "read_document_v2")),
    )
    builder = get_agent_definition(AgentType.BUILDER)
    assert _missing_from_registry(platform.registry, builder.tools) == [
        "read_document_v2"
    ]
    # And the sentinels on that same list still do NOT show up as missing.
    assert "custom:*" in builder.tools and "mcp:*" in builder.tools


def test_worklist_check_catches_a_wrap_that_lost_a_tool(platform, monkeypatch):
    """A ``with_worklist`` that stopped appending one of the four is caught by
    name, not by a vague 'bulk runs are broken'."""
    from iron_jarvis.agents import supervisor as supervisor_mod

    real = supervisor_mod.with_worklist

    def lossy(base):
        wrapped = real(base)
        return AgentDefinition(
            type=wrapped.type,
            system_prompt=wrapped.system_prompt,
            tools=[t for t in wrapped.tools if t != "worklist_next"],
            permission_overrides=dict(wrapped.permission_overrides),
        )

    monkeypatch.setattr(supervisor_mod, "with_worklist", lossy)
    bulk = supervisor_mod.with_worklist(get_agent_definition(AgentType.BUILDER))
    assert _missing_reach(platform.registry, bulk, WORKLIST_TOOL_NAMES) == [
        "worklist_next"
    ]
