"""Layered configuration (§8).

Precedence (lowest → highest): built-in defaults → global
``~/.ironjarvis/config.toml`` → project ``<root>/.ironjarvis/config.toml``.
Per-agent overrides are applied later by the agent definition (§20 scope model:
global < project < agent).
"""

from __future__ import annotations

import logging
import os
import tempfile
import threading
import time
import tomllib
from pathlib import Path
from typing import Any, Callable

import tomli_w
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

_log = logging.getLogger("iron_jarvis.config")

#: Serializes the read-modify-write of config.toml across the daemon's threads so
#: concurrent persisters (PUT /settings, /autonomy/kill, provider auto-promote)
#: can't lose each other's keys or collide on the temp file (a 500 on Windows).
_CONFIG_WRITE_LOCK = threading.Lock()

#: v1.393.0: an account group's name is at most this many characters
#: (``Config.account_groups``; the settings schema refuses a longer one).
ACCOUNT_GROUP_NAME_MAX = 40

#: Next leaps 37-b: the talk key's choices (``Config.talk_shortcut``): "off", then
#: the keys offered, the suggested one first (D-37.2). Pinned equal to the
#: settings row's options and to desktop/main.js ``TALK_KEY_ACCELERATORS``.
TALK_KEY_CHOICES = ("off", "ctrl+alt+space", "ctrl+shift+alt+space", "ctrl+alt+enter")


def default_permissions() -> dict[str, str]:
    """Default per-tool permission modes (§20 examples + §17 intent)."""
    return {
        "read_file": "allow",
        "write_file": "allow",
        "edit_file": "allow",
        # rename_file (v1.178.0). It shipped in v1.177.2 with NO entry here, and
        # an absent key fail-closes to "ask" — which in a headless agent run
        # means DENIED (`headless_ask_resolver` auto-approves only delegate/
        # spawn_agent). So the tool built to fix "rename all files in this
        # folder" could not be called by the agent doing that job. It sits at
        # the same tier as `edit_file`: workspace-confined, refuses to clobber,
        # and TX-01 undoable — strictly less destructive than the overwrite
        # `write_file` has always been allowed to do.
        "rename_file": "allow",
        # v1.444.0: the browser's downloads. Listing them only reads the kept
        # list; download_manage renames / moves / copies a file OUTSIDE the
        # work folder (only one the browser downloaded), so it asks every time.
        "downloads_list": "allow",
        "download_manage": "ask",
        "list_files": "allow",
        "grep": "allow",
        # IJ HARNESS (v1.364.0, Phase 1). The editors sit at edit_file's tier:
        # workspace-confined (`safe_path`), all or nothing, and TX-01
        # undoable — `apply_patch` included, whose delete keeps the deleted
        # file's bytes for its Undo. `glob` and `plan_update` only read (the
        # plan writes nothing). An app's resources are READ from a pack the
        # user installed (fenced as untrusted content; a local-only turn cards
        # the read, providers/egress.READS_APP_RESOURCES_TOOLS).
        "multi_edit": "allow",
        "apply_patch": "allow",
        "notebook_edit": "allow",
        "glob": "allow",
        "file_outline": "allow",
        "symbol_info": "allow",
        "plan_update": "allow",
        "mcp_list_resources": "allow",
        "mcp_read_resource": "allow",
        # v1.577.0: searches the tools of the apps already in a reply (names
        # and descriptions only, nothing is called); what it finds joins at
        # the tier its app already has (mcp/reach).
        "app_tools_find": "allow",
        # v1.421.0 (Wave 1, A4): read-only git for the team's reviewer
        # (harness/git_read): it runs no program, writes no file and reads
        # inside the folder only; armed for a review-only helper and nowhere
        # else.
        "git_read": "allow",
        # A long-running program is `shell`'s power that keeps going: start
        # and write ASK and sit on the deny floor (tools/permissions), like
        # shell and pane_spawn/pane_send. Reading the session's OWN program's
        # output and stopping it only observe or narrow what runs — `allow`,
        # so a dev server's log is not a card per read (process_read and
        # process_stop can only reach a program this session started).
        "process_start": "ask",
        "process_write": "ask",
        "process_read": "allow",
        "process_stop": "allow",
        # v1.371.0: a screenshot of a page on this PC or the user's network
        # goes to the turn's model. ASK, and the tool's own spend_check lifts
        # the card ONLY for the dev server the Browser pane shows (the user
        # opened it); any other local page cards in every posture.
        "page_screenshot": "ask",
        # v1.376.0 (IJ harness part 2, Phase 5): the agent's own browser.
        # Opening a page is page_screenshot's tier and rule (its spend check
        # lifts the card for the Browser pane's dev server and an address the
        # user already allowed for that browser; any other local page asks).
        # Clicking, typing and reading act only on the page the browser is
        # on, which the address rules keep to pages the user opened or
        # allowed (harness/page_browser) — allow, like the readers and the
        # editors; the table can still make them ask or deny.
        "page_open": "ask",
        "page_click": "allow",
        "page_type": "allow",
        "page_read": "allow",
        # IJ HARNESS SESSIONS (v1.367.0, Phase 4). ask_user only ASKS (the
        # question itself is the consent surface; it changes nothing).
        # exit_plan_mode is the plan-mode door: ASK, and the stream lane cards
        # it once-only in every posture (harness/mode.ONCE_ONLY_TOOLS).
        "ask_user": "allow",
        "exit_plan_mode": "ask",
        "search_codebase": "deny",  # no tool yet — fail-closed (use grep/file_search)
        "shell": "ask",
        # The session namespace (v1.159.0). Same gate as shell and for a
        # stronger reason: it runs model-written code AND keeps the
        # namespace alive for the whole session, so consent to one call
        # is not consent to what accumulates. Also on the deny floor.
        "repl": "ask",
        # v1.470.0: a script that calls the turn's READ-ONLY tools itself. It
        # runs isolated (no network, no other program, no file writes) and can
        # reach a tool only through the registry's own gate, so it runs
        # without asking; set it to Ask or Never here to change that.
        "tool_script": "allow",
        "git_status": "deny",  # no agent git tool yet — fail-closed
        "git_diff": "deny",
        "git_commit": "ask",
        "memory_read": "allow",
        "memory_write": "allow",
        "memory_search": "allow",
        "skill_search": "allow",
        "skill_load": "allow",
        "delegate": "ask",
        # v1.433.0 (Wave 1, A17): spelled out so the Permissions screen shows
        # them and a user can tune them. Both still ASK by default, exactly
        # as their absence did: `delegate_remote` sends the task to another
        # computer, and `pixio` (the key of every pixio_* tool) spends credits.
        "delegate_remote": "ask",
        "pixio": "ask",
        # Read-only web retrieval — allow-by-default so headless agent runs and
        # scheduled workflows can research (the engine enforces the same tier;
        # an explicit user "deny" always wins).
        "web_search": "allow",
        "web_fetch": "allow",
        "browser_use": "deny",  # computer-control capability — never default-allow
        "mcp_call": "ask",
        # The Build canvas (v1.217.0). Reading which panes exist and what they
        # are doing is the same tier as any other read; ACTING on a pane is
        # not. `pane_send` types into a live terminal and `pane_spawn` starts a
        # process, so both sit at "ask" AND on the deny floor — an agent
        # definition may lower them, never raise them.
        "pane_list": "allow",
        "pane_read": "allow",
        "pane_wait": "allow",
        "pane_send": "ask",
        "pane_spawn": "ask",
        "create_document": "deny",  # superseded by write_document — fail-closed
        "image_analysis": "deny",  # no tool yet — fail-closed
        "delete_file": "ask",
        "internet": "ask",
        # Robust feature set: reads are allowed; actions/secret-writes ask.
        "secret_list": "allow",
        "secret_set": "ask",
        "integration_list": "allow",
        "integration_test": "ask",
        # v1.357.0 (G84): ONE call to a path on one of the user's REST
        # hookups, with its saved key — it reaches the user's own service, so
        # it asks on the ordinary card (and a call that CHANGES something asks
        # every time: its spend check). Denied under low trust
        # (core/trust.LOW_TRUST_DENY).
        "rest_call": "ask",
        "notify": "ask",
        "file_search": "allow",
        "recall": "allow",  # semantic recall across indexed roots + long-term memory
        # Ranked read-only search over the user's OWN past conversations — same
        # read-only tier as recall/ltm_search. Without an entry here the engine
        # is fail-closed ("ask"), and an "ask" with no resolver is a DENY in the
        # headless daemon: agents and scheduled runs could never search history.
        "history_search": "allow",
        "ltm_search": "allow",
        "ltm_append": "allow",
        # Brain Profiles (v1.406.0): the normalized tools over the profile's
        # primary memory base. Reads and saves sit beside ltm_search /
        # ltm_append; a save the profile wants asked, and EVERY structural
        # change, cards through the tool's own spend_check (Allow once).
        "brain_search": "allow",
        "brain_read": "allow",
        # v1.474.0 (Hand off): reached only over a Build › Code session's own
        # MCP link and only while the user ticked its "Hand off" box (that is
        # the consent; each coding tool also asks before an MCP call under its
        # own rules). A helper asks the user itself for its own work.
        "code_handoff_start": "allow",
        "code_handoff_check": "allow",
        "code_handoff_stop": "allow",
        "code_handoff_list": "allow",
        # v1.528.0: reached only over the connector to an app the owner
        # CONNECTED (Claude desktop, Codex; the press is the consent). One
        # writes into Iron Jarvis's own table (with Undo), one reads the work
        # record behind the strictest client wall.
        "chat_record": "allow",
        "work_search": "allow",
        # Next leaps 44-a (mcpserver/app_work): reached only over the
        # connector, and only while the owner's per-app switch "Let <app>
        # hand Jarvis tasks" is on (D-44.2: that switch is the consent). The
        # task they start runs at low trust and asks in the bell itself.
        "jarvis_task_start": "allow",
        "jarvis_task_check": "allow",
        "jarvis_task_stop": "allow",
        # Next leaps 44-b: the same switch, and the tool asks the owner on
        # its OWN card every time it would start a saved workflow (so the
        # door does not ask a second time).
        "jarvis_workflow_start": "allow",
        # v1.547.0 (next leaps 13-a): the owner's own turns ask the work
        # record. Read-only, behind the turn's client wall; without "allow" a
        # headless run's ask is a deny and agents could never ask it.
        "work_history": "allow",
        # Next leaps 04-b (workmap/open_item_tools): a folder's open item
        # closed or reopened from chat, at the owner's words. Only Iron
        # Jarvis's own list on this PC changes; Reopen (and Undo) puts it back.
        "open_item_close": "allow",
        "open_item_reopen": "allow",
        # The intelligence plan, release 6: "why is this chat getting full?"
        # reads the calling chat's own record of sizes. Read-only.
        "chat_fullness": "allow",
        # The intelligence plan, release 8: reads a part of a long result Iron
        # Jarvis kept for the calling chat (its own results only). Read-only.
        "kept_result_read": "allow",
        # The intelligence plan, release 5: "what did you check?" reads Iron
        # Jarvis's own record of checks for the calling chat. Read-only.
        "checks_list": "allow",
        "brain_save": "allow",
        "brain_change": "ask",
        # Memory housekeeping (v1.143.0): FILE a suggest-only cleanup proposal.
        # It writes NOTHING — it queues a row the user must approve before a
        # single note changes — so it sits strictly below ltm_append, which the
        # same session already holds and which really does write a file.
        # Declared here for the fail-closed reason above: with no entry the
        # engine resolves "ask", and an "ask" with no resolver is a DENY in the
        # headless daemon, so the scheduled steward could never file anything
        # and the review queue would stay empty with nobody seeing an error.
        "memory_propose": "allow",
        # Capability requests (v1.178.0): the agent SAYS the app has no verb for
        # the job instead of shelling out around it. Same tier and the same
        # fail-closed reasoning as memory_propose above — it files a row the
        # user must approve before anything is created, so filing is strictly
        # weaker than every write tool the session already holds, and an absent
        # key would resolve to "ask" and be DENIED in exactly the headless agent
        # runs that hit the gap. A tool for reporting "I cannot do this" that is
        # itself silently denied would reproduce the failure it exists to end.
        "capability_propose": "allow",
        "list_agents": "allow",
        "create_agent": "ask",
        "spawn_agent": "ask",
        # v1.296.0: queueing a job for an agent spends a whole session of its
        # allowance — the same tier as spawn_agent; headless runs reach it
        # through SAFE_HEADLESS_TOOLS, never through "allow".
        "assign_work": "ask",
        # v1.297.0: a named agent's OWN notebook (NOTES.md in its folder) —
        # bounded, confined to `<home>/agents/<slug>/`, and strictly weaker
        # than the write_file the same run already holds. Declared "allow"
        # for the fail-closed reason above: an absent key resolves to "ask",
        # which a headless run DENIES, and a note the agent cannot take is
        # exactly the forgetting the notebook exists to end.
        "notebook": "allow",
        # Departments: the shared blackboard. Posting/reading notes and messaging
        # a sibling are low-risk, local, and user-visible — allowed.
        "blackboard_post": "allow",
        "blackboard_read": "allow",
        "message_agent": "allow",
        # Asking a named teammate for its judgement (v1.193.0). Read-only by
        # construction — the consulted agent answers with tools=[], so it can
        # advise but cannot act, and it cannot consult back (no fan-out).
        "consult": "allow",
        # v1.604.0 (the team talks): a worker's question to its team lead,
        # answered in words by the lead's own model with no tools; armed only
        # for a worker on a coding session's team (harness/ask_lead).
        "ask_lead": "allow",
        # Next leaps 41-b: a task another computer sent asks that computer's
        # person a question; armed only for that task's own run, when its
        # sender allows it (agents/remote_ask).
        "ask_sender": "allow",
        # v1.606.0: a worker's short note for the rest of its team; kept in
        # memory for the reply, calls no model (harness/team_talk).
        "tell_team": "allow",
        # v1.805.0 (Native Swarm): armed ONLY when team.mode == "swarm";
        # each worker's own writes/commands still pass the session's approvals.
        "swarm_plan": "allow",
        "swarm_spawn": "allow",
        "swarm_post": "allow",
        "swarm_read": "allow",
        "swarm_wait": "allow",
        "swarm_merge": "allow",
        "swarm_retire": "allow",
        # Agents authoring their own reusable tools. Listing is read-only; creating
        # or deleting a tool (it runs commands) asks for approval like create_agent.
        # Each created tool runs under "custom:<name>", which defaults to ASK.
        "tool_list": "allow",
        "tool_create": "ask",
        "tool_delete": "ask",
        # Agent self-service (local, user-visible, reversible) — allowed.
        "schedule_create": "allow",
        # v1.502.0 (north-star D6): allow is for an INBOUND trigger; an
        # OUTBOUND webhook (Iron Jarvis's events sent to another address) is
        # asked about every time by the tool's own check
        # (``webhooks/tools.WebhookAddTool.spend_check``), in every lane.
        "webhook_add": "allow",
        "workflow_create": "allow",
        # v1.170.0: chat can SEE saved workflows — listing is read-only.
        # workflow_run deliberately has NO entry here: the permission engine
        # fail-closes absent tools to "ask", and an entry would make the
        # settings display imply a configured choice nobody made (P3's pinned
        # design — see test_workflow_tools_v1170).
        "workflow_list": "allow",
        # THE GUIDE'S TOOLS (v1.224.0): read-only lookups over the app's own
        # docs/catalogs and the user's things in this install.
        "guide_search": "allow",
        "guide_read": "allow",
        "app_search": "allow",
        "app_status": "allow",
        # SELF-CARE (v1.344.0, "Jarvis looks after itself"): the three readers
        # answer "is the app healthy" from cached state only (no probe, no
        # spawn, never a secret value), so a scheduled run may check on itself
        # unasked; the two repairs respawn a pack child / re-probe sign-ins and
        # ask on the ordinary card (and are denied under low trust —
        # core/trust.LOW_TRUST_DENY).
        "app_health": "allow",
        "pack_status": "allow",
        "run_doctor": "allow",
        "pack_restart": "ask",
        "provider_rescan": "ask",
        # MEDIA IN CHAT (v1.346.0): a generation can cost money, so the base
        # verdict is ASK. The tool's own ``spend_check`` lets a quote the
        # service calls FREE run without a card (unless ``media_ask_when_free``);
        # a paid or unknown price always cards, with the price on the card.
        "generate_media": "ask",
        # THE DURABLE WORKLIST (v1.177.0, permissioned v1.178.0). These four had
        # NO entry, so they fail-closed to "ask" and a headless agent run —
        # every agent run — was DENIED all four. The whole checkpointing
        # mechanism built to make a 26-file job survivable could not be called
        # by the lane it was built for, which is why the measured run showed
        # ZERO worklist calls and got blamed on the planner. They are pure
        # bookkeeping in this app's own SQLite: no host reach, no network, no
        # user files touched, and the claim/report cycle is the thing that makes
        # a bulk job resumable at all.
        "worklist_add": "allow",
        "worklist_next": "allow",
        "worklist_done": "allow",
        "worklist_status": "allow",
        # Documents (read any file type; write within the workspace).
        "read_document": "allow",
        "write_document": "allow",
        "extract_pdf": "allow",
        # Whole-folder read (v1.174.0) and format conversion, both permissioned
        # in v1.178.0 for the same reason as the worklist: absent meant denied.
        # `batch_documents` is the bulk-read path built FOR the folder job;
        # `convert_document` writes only a NEW file; `list_folder` is READONLY
        # and already narrowed by `fs_read_ok` (reads stay broad on purpose —
        # the user's documents live all over the disk, see repl confinement).
        "batch_documents": "allow",
        "convert_document": "allow",
        "list_folder": "allow",
        # `images` is the ONE key behind view_image + image_convert/resize/info
        # (tools/images.py). view_image was put on every agent roster in
        # v1.174.0 as "eyes for any agent" and was denied in every headless run
        # for want of this line. Looking at an image is a read.
        "images": "allow",
        # Page-level PDF ops (arrange/split): inputs read-gated, outputs are
        # NEW workspace files only (never the source) and TX-01 undoable.
        "pdf_arrange": "allow",
        "pdf_split": "allow",
        # v1.564.0 (idea 31-a): planning how to sort a scan reads it on this
        # PC and writes no file of the user's; writing the plan asks (the
        # card's Confirm is the answer), and its one Undo removes the files.
        "stack_plan": "allow",
        "stack_apply": "ask",
        # Idea 31-b: many files moved in one call (a folder's sorting plan);
        # it asks (the card's Confirm is the answer), and one Undo puts every
        # file back.
        "files_move": "ask",
        # Idea 33-a: a recording handed to a chat becomes a transcript and
        # notes — NEW files in the chat's folder, journaled, one Undo.
        "transcribe_recording": "allow",
        # Confirmed redaction: the scan is read-only; redact_pii writes only a
        # NEW .redacted copy (never the source) and is TX-01 undoable.
        "redact_scan": "allow",
        "redact_pii": "allow",
        # Excel intelligence: reads/analysis allowed (fs-policy confined);
        # writes match write_document (workspace-confined + TX-01 undoable).
        "excel_read": "allow",
        "excel_profile": "allow",
        "excel_query": "allow",
        "excel_formula_check": "allow",
        "calculate": "allow",  # v1.465.0: arithmetic only; reads and writes nothing
        "find_capability": "allow",  # capability search: looks up what the app can do; reads only
        "excel_accounts_diff": "allow",
        "excel_sheet_spec": "allow",
        "excel_edit": "allow",
        "excel_apply_spec": "allow",
        # v1.466.0, live Excel: looking is a read; a change to a workbook that
        # is open in Excel asks (it is outside the work folder), and a step
        # that cannot be put back asks every time (the tool's own check).
        "excel_live_look": "allow",
        "excel_live_edit": "ask",
        # Idea 32-a: the document open in Word. Looking reads what is selected;
        # a change asks (all or nothing, listed, one Undo, never saved).
        "word_live_look": "allow",
        # Next leaps 35-a: other programs' windows on this PC. Reading only;
        # each program is asked about once by the tool's own door
        # (desktop/tools.py), and the never list is code.
        "desktop_windows": "allow",
        "desktop_look": "allow",
        "desktop_programs": "allow",
        "word_live_edit": "ask",
        # Idea 32-b: the deck open in PowerPoint. Looking reads the slides and
        # their words; a change asks (all or nothing, listed, one Undo, never
        # saved), and a removal asks every time (the tool's own check).
        "slides_live_look": "allow",
        "slides_live_edit": "ask",
        "excel_trace": "allow",  # v1.467.0: reads and works out; changes nothing
        # v1.469.0: reads two lists; writes only a NEW result file in the
        # workspace when asked to (like convert_document).
        "excel_reconcile": "allow",
        # Office capability tools (C-03/C-07/C-09): docx_edit and pdf_form_fill
        # write workspace-confined, TX-01 undoable files (a copy by default) —
        # the same three facts that put excel_edit here. compare_documents and
        # pdf_form_fields only read, through the same fs policy as read_document.
        "docx_edit": "allow",
        # Idea 32-c: a saved deck's words, on docx_edit's facts (a copy by
        # default, TX-01 undoable, workspace-confined).
        "pptx_edit": "allow",
        "compare_documents": "allow",
        "pdf_form_fields": "allow",
        "pdf_form_fill": "allow",
        # Idea 34-a: the canvas's versions from chat. The list only reads;
        # the restore writes a workspace-confined, TX-01 undoable file (the
        # same facts as docx_edit in place).
        "document_versions": "allow",
        "restore_document_version": "allow",
        # v1.806.0: zero-network confined Python data & office script sandbox
        # (workspace-confined OUTPUT_DIR, read-only INPUT_DIR, no network/subproc).
        "run_data_script": "allow",
        # Option B: on-demand sealed micro-apps in the chat side canvas
        # (offline, zero-network HTML stored in SQLite with version rollback and Undo).
        "microapp_render": "allow",
        "microapp_update": "allow",
        # Disposable code — same trust tier as shell (arming in chat = consent).
        "run_code": "ask",
        # Code Lab reuse (v1.97.0): finding and READING a saved script is text
        # retrieval — allowed, so an agent can check for prior art without a
        # prompt every time. RUNNING one executes arbitrary saved code, which is
        # exactly run_code's power, so it keeps run_code's tier.
        "code_search": "allow",
        "code_load": "allow",
        "code_run": "ask",
        # Skills inject into future prompts, so creating one asks first.
        "skill_create": "ask",
        # v1.473.0: so does changing one.
        "skill_update": "ask",
        # v1.473.0: many file changes after ONE approval. The card lists every
        # change; each still runs through its own tool's gate and Undo.
        "apply_changes": "ask",
        # Self-correcting learning loop.
        "remember_preference": "allow",
        # Calm UI redesign S3/S4: chat's settings tools. The TIER of a change
        # is chosen by which tool it must go through (settings.tools): allow
        # settings apply at once, the other two ask on the ordinary card;
        # config_secret only shows a credential card (the value never passes
        # through the model).
        "config_list": "allow",
        "config_set": "allow",
        "config_change": "ask",
        "config_change_protected": "ask",
        "config_secret": "allow",
        # Calm UI redesign S5: the user's records from chat (settings.records).
        # Each asks on the ordinary card and has an Undo.
        "schedule_update": "ask",
        "schedule_delete": "ask",
        "workflow_update": "ask",
        # The intelligence plan, release 11: a workflow's earlier versions.
        "workflow_versions": "allow",
        "workflow_put_back": "ask",
        "workflow_delete": "ask",
        "workflow_schedule": "ask",
        "channel_toggle": "ask",
        "channel_connect": "ask",
        "app_connect": "ask",
        # v1.435.0 (chat-first plan Wave 3 group H, settings/records_apps):
        # an app's switch, disconnect and import; a destination's removal
        # and alerts — ask, with an Undo.
        "app_switch": "ask",
        "app_disconnect": "ask",
        "app_import": "ask",
        "channel_remove": "ask",
        "channel_alerts": "ask",
        # The rest of AUDIT §6.3: webhooks, sentinels, goals and reflex rules
        # change unattended work — ask, with an Undo. Taking back an "always
        # allow" only narrows what runs unasked — allow, with an Undo. "Undo
        # that" from chat is itself a change — ask.
        "webhook_update": "ask",
        "webhook_delete": "ask",
        "sentinel_update": "ask",
        "sentinel_delete": "ask",
        "goal_update": "ask",
        "goal_delete": "ask",
        "reflex_create": "ask",
        "reflex_update": "ask",
        "reflex_delete": "ask",
        "grant_revoke": "allow",
        "config_undo": "ask",
        # v1.435.0 (chat-first plan Wave 3 group G): projects and the user's
        # own agents from chat (settings.records_projects) — each asks on the
        # card and has an Undo.
        "project_create": "ask",
        "project_update": "ask",
        "project_archive": "ask",
        "project_focus": "ask",
        "agent_create": "ask",
        "agent_update": "ask",
        "agent_pause": "ask",
        "agent_delete": "ask",
        # v1.438.0 (chat-first plan Wave 4 group B, settings.records_connections):
        # a model server, its default model, an Iron-Proxy account and a memory
        # base from chat — each asks on the card and has an Undo.
        "model_server_add": "ask",
        "model_server_default": "ask",
        "model_server_remove": "ask",
        "account_add": "ask",
        "memory_base_add": "ask",
        # v1.448.0 (Wave A item 4, settings/records_tools): a tool server (an
        # MCP server) and a web service (a REST hookup) from chat — each asks
        # on the card and has an Undo.
        "mcp_server_add": "ask",
        "web_service_add": "ask",
        # v1.435.0 (chat-first plan, Wave 3 group I, D3/D4): Local only for
        # THIS chat — turning it on only narrows (allow); turning it OFF asks
        # every time through the tool's own once-only check. The change
        # history is read-only (allow); undoing one of its changes is itself
        # a change and always shows a card naming it (ask).
        "chat_local_only": "allow",
        "changes_list": "allow",
        "change_undo": "ask",
        # v1.438.0 (chat-first plan Wave 4 group C, settings.records_self):
        # the user's kept preferences and lessons, and the chat personas.
        # Reading the kept list is allowed; every change asks on a card that
        # quotes the words, and has an Undo.
        "preference_list": "allow",
        "preference_edit": "ask",
        "preference_forget": "ask",
        "lesson_add": "ask",
        "persona_create": "ask",
        "persona_update": "ask",
        "persona_delete": "ask",
        # v1.499.0 (vision plan leap 3 Phase 3, settings.records_clients): the
        # owner's clients from chat. Listing them (walled: a chat in one
        # client's folder hears of no other client) is allowed; answering
        # whether a name is a client, changing a client and keeping, changing
        # or forgetting a preference for one client each ask on a card that
        # names the client, and have an Undo.
        "client_list": "allow",
        # v1.506.0 (north-star plan 6.2, inbox/tools): the Improvements page's
        # suggestions from chat. Listing them reads only; answering one goes
        # through that suggestion's own route and always shows a card (an
        # accept may start a task, make a tool or rewrite notes).
        "suggestion_list": "allow",
        "suggestion_answer": "ask",
        # 18-a (improve/results): "did that change help?" — the results of the
        # changes the owner accepted, counted from the records. Reads only.
        "change_results": "allow",
        # 17-b (improve/tools): the night's review now. It spends plan usage,
        # so its own spend check cards EVERY time (Allow once only).
        "night_review_run": "ask",
        # v1.506.0 (north-star plan 6.3, settings/records_upkeep): a backup
        # made now only adds an archive (the newest seven are kept, as for
        # the daily one and the Back up now press).
        "backup_now": "allow",
        # Next leaps 41-a (settings/records_peers): what a paired computer may
        # do here. Listing reads only; turning a switch OFF only narrows (its
        # Undo is the user's press). Turning one ON is never a tool (D-41.2).
        "peer_allows": "allow",
        "peer_allow_off": "allow",
        # Next leaps 41-c (peers/hand_over_tool): a whole chat sent to a
        # paired computer. Its own check asks every time ("Allow once").
        "send_to_computer": "ask",
        # Next leaps 44-a (settings/records_app_tasks): which other apps may
        # hand Jarvis tasks. Listing reads only; turning one OFF only narrows
        # (its Undo is the user's press). Turning one ON is never a tool.
        "app_tasks": "allow",
        "app_tasks_off": "allow",
        # Next leaps 35-a (settings/records_desktop): a program switched OFF
        # from chat; it only narrows what Jarvis reads. Its Undo is a press.
        "desktop_program_off": "allow",
        # Next leaps 11-a (settings/records_phone): the paired phones. Listing
        # reads only; switching one OFF only narrows (its Undo is the user's
        # press on this PC). Adding a phone is never a tool (the card's code).
        "phone_status": "allow",
        "phone_switch_off": "allow",
        # 10-c (comm/phone_send): a file sent to the phone. Allow so the
        # phone's own turn can offer it (it sends nothing there; only the
        # sender's Send does); on the PC its own check cards EVERY call.
        "phone_send": "allow",
        # Next leaps 43-a (settings/records_library): the model library. What fits
        # reads only; a download asks every time (its card is once-only and
        # names the size and the free space after).
        "model_library": "allow",
        "model_download": "ask",
        # Next leaps 43-b: Load and Unload change only what the user's own
        # model server keeps in memory; Remove deletes a model's files and
        # asks every time (its card is once-only).
        "model_load": "allow",
        "model_unload": "allow",
        "model_remove": "ask",
        # Next leaps 43-d: trying a model of your own on this chat's last
        # questions changes nothing (no message, no setting, not the chat's
        # model) and costs nothing (only a model on this PC or your network).
        "model_try": "allow",
        # The intelligence plan, release 9 (settings/records_models): what
        # your own model is good at reads only; measuring it presses the
        # Measure button (made-up text, your own model server, nothing paid).
        "model_report": "allow",
        "model_measure": "allow",
        # Next leaps 46-a (settings/records_usage): what everything cost, by
        # folder, client, automation or agent. Reads only, through the wall.
        "usage_report": "allow",
        # Next leaps 28-a (settings/records_scoreboard): the folder's coding
        # record, per tool and model. Reads only, through the wall.
        "coding_record": "allow",
        # Plug-in plan P1a–P1c (settings/records_plugins): list & inspect read
        # only; per-project switch asks on the card.
        "plugin_list": "allow",
        "plugin_inspect": "allow",
        "plugin_scope_set": "ask",
        # Next leaps 15-b (settings/records_memory): what the last reply was
        # given from memory (reads its own list) and That's wrong (asks; Undo).
        "memory_used": "allow",
        "memory_fix": "ask",
        "client_answer": "ask",
        "client_update": "ask",
        "client_preference_add": "ask",
        "client_preference_change": "ask",
        "client_preference_forget": "ask",
        # v1.438.0 (chat-first plan Wave 4 group A, settings/records_build):
        # the night shift and a folder's coding-session defaults and team.
        # Queuing, cancelling and moving a night task and changing a folder's
        # defaults or team ask on the card (each with an Undo); reading
        # tonight's list or a folder's settings is allowed.
        "night_task_add": "ask",
        "night_task_list": "allow",
        "night_task_cancel": "ask",
        "night_task_move": "ask",
        "build_folder_show": "allow",
        "build_defaults_set": "ask",
        "build_defaults_clear": "ask",
        "build_team_set": "ask",
        "build_team_clear": "ask",
        # 22-a (R1.9): Iron Jarvis's check after each Build › Code reply:
        # turning it on or off for a folder asks (with an Undo); reading the
        # newest check of a session is allowed.
        "build_checks_set": "ask",
        "coding_reply_check": "allow",
        # 29-a (R3.9): a folder's sealed room for night tasks — a yes is the
        # consent to download its image and run its install step with the
        # internet on, so it asks (with an Undo).
        "night_room_set": "ask",
        # 29-b (R4.33): a coding session's own "Sealed room" switch — off lets
        # its commands reach the user's files and the network again, so it
        # asks (on its card in every posture; with an Undo).
        "coding_session_sealed": "ask",
        # 26-c (R3.11): a folder's "Queue issues labelled jarvis" switch —
        # turning it on lets labelled issues queue night work, so it asks
        # (with an Undo).
        "night_issues_set": "ask",
        # Next leaps 46-b (R3.31): Start anyway / Wait for the reset on a night
        # task the look ahead holds — Start anyway starts unattended work on an
        # account that will likely run out, so it asks (with an Undo).
        "night_task_answer": "ask",
        # Next leaps 12-a: coding work started from the phone — the tool only
        # asks the sender on ONE card (Start, Not now); their Start queues it.
        "code_start": "allow",
        # Next leaps 12-b: the list only reads; the carry-on only asks the
        # sender on ONE card (Carry on, Not now); their Carry on queues it.
        "code_list": "allow",
        "code_carry_on": "allow",
        # Next leaps 23-c: the council asked in chat — its card is the
        # council's start card (each seat and its cost), asked every time.
        "council_start": "ask",
        # 26-a (R2.16): the review comments on a coding session's pull
        # request: reading them is allowed; "Stop telling me about comments
        # here" asks (with an Undo).
        "pr_comments_list": "allow",
        "pr_comments_quiet": "ask",
        # 24-a (R3.6): the board's Coding view in words (read only).
        "coding_board": "allow",
        # 29-e (R5.22): what a Build › Code session's tool reports about its
        # own protection (read only).
        "coding_tool_protection": "allow",
        # 25-c (R5.17): merge from chat — the preview reads; the merge (its
        # card is the preview) and its Undo ask every time.
        "night_land_preview": "allow",
        "night_land": "ask",
        "night_land_undo": "ask",
        "recall_lessons": "allow",
        # Motivation Layer: recording a standing goal is local + reversible and
        # never acts on its own (acting is gated by the autonomy dial + budget +
        # autonomy_enabled), so listing/adding goals is allowed.
        "goal_add": "allow",
        "goal_list": "allow",
        # Leap 08-a (goals/tools.py): goal_start makes a goal one of your
        # agents works on, starts its first try and spends its budget, so it
        # asks on a card (with an Undo that removes the goal).
        "goal_start": "ask",
        # v1.486.0: listing the scheduled tasks only reads.
        "schedule_list": "allow",
        # Leap 05-b: listing what runs on its own (schedules and rules) only reads.
        "start_list": "allow",
        # Leap 06-a: a rehearsal of a rule or a schedule changes nothing.
        "rehearse": "allow",
        # Sentinels: registering an always-on watcher is local + reversible and
        # never acts on its own (a fired Sentinel only mints a suggest-only
        # proposal, and the runner is OFF unless sentinels_enabled), so allowed.
        "sentinel_add": "allow",
        # Computer use (opt-in): reads allowed but still gated by policy.enabled;
        # actions ask. The capability is OFF unless the user enables it.
        "browse": "allow",
        "web_extract": "allow",
        # v1.433.0 (Wave 1, A17): `web_look` is the read-only sibling of
        # browse / web_extract (a screenshot read by a vision model), gated by
        # the same computer-use switch. It had no row, so it asked every time
        # and the Permissions screen could not show or tune it.
        "web_look": "allow",
        "computer_use_status": "allow",
        "web_action": "ask",
        # Browser (v1.235.0): the user's OWN Chrome, over the paired add-on.
        # These three only observe (status + tab metadata), so they are `allow`
        # — and they are spelled out rather than left to the fail-closed
        # default because the permissions screen renders this dict, and a
        # capability whose keys are invisible there cannot be tuned by the
        # user. The `browser_access` setting (off | read_only | interactive)
        # gates them independently of these tiers, so `allow` here still means
        # "nothing until the user turns Browser access on".
        "browser_get_status": "allow",
        "browser_list_tabs": "allow",
        "browser_get_active_tab": "allow",
        # Browser (v1.236.0): reading a page. Still observation only — no page
        # state changes — so `allow`, and still nothing at all until Browser
        # access is on. `browser_read_page` and `browser_get_elements` collect no
        # input field's VALUE for any field type (plan §9.4), and
        # `browser_screenshot` writes a normal artifact the user can open, which
        # is why reading a page needs no separate ask.
        "browser_read_page": "allow",
        "browser_get_elements": "allow",
        "browser_screenshot": "allow",
        # Browser (v1.237.0): ACTING. Every one of these changes something in the
        # browser the user is actually logged into, so every one of them is
        # `ask` — plan §8.4. Absent keys already fail closed to `ask`, so these
        # exist for LEGIBILITY: the permissions screen renders this dict, and a
        # capability the user cannot see is one they cannot tune or revoke.
        #
        # The four LOCAL_UI tools move the user's own view and change no page,
        # which is why they are not on the deny floor — but they are still `ask`,
        # because a tab closing under the user's hands is startling even when it
        # is harmless, and closing one is not undoable.
        "browser_activate_tab": "ask",
        "browser_scroll": "ask",
        "browser_create_tab": "ask",
        "browser_close_tab": "ask",
        # The four PAGE_ACTION tools are ALSO on `DENY_FLOOR_TOOLS` (D11), which
        # is what makes this `ask` un-lowerable: an agent definition's `allow`
        # override is dropped and a capability proposal naming one is refused. A
        # per-session grant still lifts the ask, which is what makes the approval
        # card's "Allow for this conversation" work.
        "browser_click": "ask",
        "browser_type": "ask",
        "browser_press_key": "ask",
        "browser_navigate": "ask",
        # v1.400.9: a form in one call — ask, on the deny floor, like the four
        # tools its steps run through.
        "browser_fill_form": "ask",
        # Next leaps 35-b: acting in another program's window, on the deny
        # floor like the browser's four.
        "desktop_press": "ask",
        "desktop_type": "ask",
        "desktop_choose": "ask",
        "desktop_key": "ask",
        # 07-a: the Jarvis browser's two chat tools. Status reads; open shows
        # the user a window on their own PC (nothing is done in it).
        "jarvis_browser_status": "allow",
        "jarvis_browser_open": "allow",
        # Next leaps 07-c: one site's yes, said in chat (its card asks every
        # time; taking it back asks nothing, ``browser/jarvis_tools``).
        "jarvis_browser_site": "ask",
        # 07-b: a recorded task run in the Jarvis browser from its schedule.
        # It runs only under the schedule's standing OK for the recording as
        # it is (``browser/replay.fire`` lowers any other setting to ask);
        # Deny here refuses every run.
        "browser_replay": "ask",
        # Next leaps 35-c: a task saved from a chat's work in a program's
        # window, run from its schedule. It runs only under the schedule's
        # standing OK for the task as it is (``desktop/replay.fire`` lowers
        # any other setting to ask); Deny here refuses every run.
        "desktop_replay": "ask",
        # 35-c: saving that task from the chat writes its steps file only;
        # nothing runs until the person presses Allow on its schedule's row.
        "desktop_save_task": "allow",
    }


def default_computer_use() -> dict[str, Any]:
    """Computer-use policy (§ best practices) — DISABLED by default."""
    return {
        "enabled": False,
        "domain_allowlist": [],
        "action_allowlist": ["navigate", "read", "extract", "wait"],
        "isolation": "isolated",
        "max_steps": 20,
        "max_retries": 2,
    }


def default_sandbox_policy() -> dict[str, Any]:
    """Default sandbox security policy (§17)."""
    return {
        "filesystem": "workspace_only",
        "internet": "ask",
        "process_spawn": "allow",
        "delete_files": "ask",
        "modify_env": "deny",
        "host_access": "deny",
    }


#: v1.454.0: the most characters the browsing preferences may hold. They ride
#: every browser turn's system prompt, which the history planner cannot shrink.
BROWSING_PREFERENCES_MAX = 2000

#: v1.490.0 (the owner, 2026-11-13: "Turn them on"): the three Feature
#: lookup settings are ON for an install that never chose (a value saved in
#: config.toml, on or off, still wins: only changed settings are saved).
#: Measured before the change, 111 practice requests, right tool used: Claude
#: Haiku 74% -> 97%. ONE seam, read when a Config is made: the test suite
#: sets it False for bare tests (tests/conftest.py), because with it on every
#: scripted chat turn would get one more tool and up to two more model calls;
#: the lookup's own tests turn the settings on themselves.
LOOKUP_ON_BY_DEFAULT = True


def _lookup_default() -> bool:
    return bool(LOOKUP_ON_BY_DEFAULT)


class Config(BaseModel):
    # Validate on assignment so a bad value via PUT /settings is rejected (400)
    # rather than silently persisted to config.toml and bricking the next boot.
    model_config = ConfigDict(validate_assignment=True)

    project_root: Path
    home: Path
    default_provider: str = "mock"
    default_model: str = "claude-opus-4-8"
    # Default persona for conversational turns — a persona slug or FREE TEXT,
    # the same contract as ChatBody.persona. Consulted whenever a turn carries
    # no explicit persona (desktop chat, stream, phone); an explicit pick, a
    # thread's own persona, and user overrides of this slug all still win.
    default_persona: str = "assistant"
    max_agent_steps: int = 12
    #: STEPS FOR RUNS YOU START (v1.402.0): the step budget of an agent run a
    #: person is watching (``agents/runtime.ATTENDED_ORIGINS`` — a chat
    #: hand-off, a mission, a project task, a run you started) when its caller
    #: set none; ``max_agent_steps`` stays the background doors' ceiling. At
    #: this budget such a run carries on ONCE by itself before it stops
    #: (``runtime.carries_on_at_step_limit``). Read live. 12..200.
    attended_run_steps: int = 60
    #: THE TOOL-CALL DEADLINE (v1.228.0, RT6): seconds a single tool call in
    #: an agent run may take before it is stopped and recorded as a failed
    #: call ("<tool> did not finish within N s — it was stopped"); the run
    #: continues to its next step. 0 = no deadline. Chat is not affected.
    tool_call_timeout_s: int = 600
    # SESSION QUEUE (v1.166.0): cap on concurrently RUNNING managed agent
    # sessions — spawns beyond the cap park FIFO as QUEUED and start as slots
    # free (agents/orchestrator.spawn_managed). 0 (the default) = unlimited,
    # keeping spawn semantics byte-identical to before the queue existed.
    max_concurrent_sessions: int = 0
    #: THE BUSY NOTICE (v1.333.0): with no cap set, more than this many
    #: unattended runs (schedules, goals, workflows, assignments, the phone)
    #: working at once rings the bell once and asks whether to queue the
    #: extras. 0 = never. Never rings while ``max_concurrent_sessions`` > 0.
    busy_runs_notice_at: int = 4
    #: v1.433.0 (Wave 1, A12): names the code already read with
    #: ``getattr(config, name, default)`` but the Config model dropped at
    #: load (``_load_config`` keeps only ``model_fields``), so config.toml
    #: could never set them. Typed here with the defaults the readers used.
    #:
    #: How many helpers ONE delegating agent may run at the same time
    #: (``agents/orchestrator.max_concurrent_children``, read at each hand-out;
    #: <= 0 = no limit, settable only in config.toml). Settings' range is 1–16.
    max_concurrent_children: int = 4
    #: The assignment dispatcher (v1.296.0) is armed at boot only while this
    #: is on (``daemon/app.py``), so a change takes effect after a restart.
    assignments_enabled: bool = True
    #: THE SKILL CURATOR (v1.297.0, ``skills/curator.py``) — read live on every
    #: pass: the loop is armed at boot and skips the sweep while this is off.
    curator_enabled: bool = True
    #: An agent-made skill younger than this many days is never archived.
    curator_min_age_days: int = Field(default=14, ge=0)
    #: An agent-made skill idle this many days is archived (never deleted).
    curator_stale_after_days: int = Field(default=30, ge=0)
    #: Hours between sweeps. At least 1: a 0 would make the loop sweep
    #: without pause (a hand-edited config.toml with 0 falls back to 24).
    curator_interval_hours: int = Field(default=24, ge=1)
    #: v1.367.0 (IJ harness Phase 4): how many tool rounds ONE Build session
    #: turn may take before it ends in its own conversation with an answer
    #: (it never hands the work to an agent run).
    #: v1.384.0: 0 = NO LIMIT, the default — like Claude Code, a Build reply
    #: works until the model is done or the user presses Stop, with a safety
    #: stop at ``harness.mode.BUILD_SAFETY_ROUNDS`` (1,000). A number the user
    #: sets (1..1000) is honoured. (The old default, 60, ended the user's
    #: 117-minute reply on "Nothing is built yet".)
    build_round_budget: int = 0
    #: v1.370.0 (IJ harness Phase 7): once a Build session has been idle
    #: after replies that changed files or ran commands, the EXPERIENCE
    #: LIBRARY may suggest one lesson for that folder (and one edit to its
    #: harness files) — ONE extra model call per idle period, on the session's
    #: own model and account (it counts toward a subscription plan's limits;
    #: skipped while that account is at or near its limit). Nothing is kept
    #: until the user accepts it.
    build_reflect: bool = True
    #: v1.492.0 (vision plan leap 3, Phase 2): once a chat or a coding
    #: session in Chat › Code has been quiet for 10 minutes, ONE model call
    #: writes a short recap of it (done / decided / open), which is checked
    #: against the conversation's own record before it is kept
    #: (``workmap/recap``). On the conversation's own model and account;
    #: Local only work only on a model on this network; at most 30 a day;
    #: never for work from before this was first switched on.
    work_recaps: bool = True
    #: Next leaps 14-b (build-out plan R3.19, D-14.1): a finished AGENT RUN
    #: in a folder gets a recap too, on the run's own served model and its
    #: own account, under ``work_recaps`` and its limit of 30 a day.
    #: ``None`` = NOT ANSWERED YET: offered once on Improvements and nothing
    #: is sent for a run until the owner says yes; True = on; False = off
    #: (the offer is not shown again).
    work_recaps_runs: bool | None = None
    #: Next leaps 14-c (build-out plan R4.24, D-14.1): a quiet Claude Code or
    #: Codex session in Build › Code gets a recap too, on the session's own
    #: model and its own account, under ``work_recaps`` and its limit of 30
    #: a day. The owner's OWN switch, OFF until they turn it on (it spends
    #: their coding plans' usage): never offered, never on by itself.
    work_recaps_coding_tools: bool = False
    #: v1.499.0 (vision plan leap 3, Phase 3): notice names in the work
    #: record's own folder names that look like clients (no model call, no
    #: file read; ``workmap/clients/detect``) and ask about each ONCE, under
    #: one reply and on the Clients page. Off = nothing new is noticed or
    #: asked; clients the owner already confirmed keep working, and their
    #: folders stay walled.
    notice_clients: bool = True
    #: v1.518.0: which other coding tools' chats on this PC enter the work
    #: record, and so may be told to a chat in the same folder (titles and
    #: folder names only; ``workmap/outside.py``): "all" | "claude-code" |
    #: "codex" | "none". The sidebar's own list of those chats does not
    #: depend on it. An unknown value means none.
    other_tools_in_memory: str = "all"
    #: 17-a (build-out plan R1.8, idea 17): THE NIGHT REVIEW
    #: (``improve/night_review``). Each night, inside the night window and
    #: while Iron Jarvis is idle, it looks at what went wrong during the day
    #: and leaves suggestions in Improvements, spending at most
    #: ``night_review_requests`` model requests on a plan, this PC or the
    #: owner's network (never pay per use, never an account at 70% of a
    #: window). ``None`` = NOT ANSWERED YET: it is offered once on
    #: Improvements (D-17.1) and nothing runs until the owner says yes; True =
    #: on; False = off (the offer is not shown again).
    night_review: bool | None = None
    #: The night's cap on model requests (1 to 20; D-17.1: 6).
    night_review_requests: int = 6
    #: The skill tryouts plan, release D3: the model a skill the owner TAUGHT
    #: (``skills/teach``) is tried on and moves to, as "provider:model" (a
    #: model may hold a colon: the first one splits). "" = the owner's own
    #: model on this PC or network when one is connected (D1), else the
    #: subscription the chat came from. Only ever a model the owner names.
    taught_model: str = ""
    #: One bell row the morning after the review made suggestions (its
    #: "stop this kind" answer). Off: the suggestions still wait in
    #: Improvements; nothing rings.
    night_review_notice: bool = True
    #: Next leaps 19-c: the line under a chat reply that finished, on a third
    #: day, a kind of task last night's review saw done twice ("This is the
    #: third time you've done this. I can draft a skill for this in
    #: tonight's review."), once per kind of task. Its "stop this kind"
    #: answer, "Stop noticing repeats". Off: no line; the night review still
    #: drafts repeats into Improvements.
    repeat_notice: bool = True
    #: 17-b (D-17.3): ONE message a night to the owner's destinations (never
    #: "This PC": the bell and the tray say it there) when last night's
    #: review made suggestions, the COUNT only ("Iron Jarvis has 3
    #: suggestions from last night."), never a suggestion's words. Off until
    #: the owner turns it on under Notifications; turning it on from chat
    #: asks every time.
    night_review_phone: bool = False
    #: Remote (the composer's switch beside the model): while it is ON, an
    #: ask for your OK (``approval.requested``) also goes to your destinations
    #: (Slack, Telegram, email...) and can be answered there. OFF (the
    #: default): asks wait in Iron Jarvis only; nothing is sent and no phone
    #: answer is taken (``comm/notifier`` and ``comm/prompts`` read it).
    remote_asks: bool = False
    #: Next leaps 36-c (R4.42): a Quick Ask answer that finished while its
    #: window was closed always gets a small dot (the tray icon, the main
    #: window's taskbar button); this row ADDS a notice ("Your quick answer
    #: is ready") and a taskbar flash, once per answer, with no word from the
    #: chat. Off until the owner turns it on under Notifications. Read by the
    #: DESKTOP SHELL from config.toml at the answer's end
    #: (desktop/main.js ``readQuickAskNotice``); the daemon never acts on it.
    quick_ask_notice: bool = False
    #: v1.807.0: walk-away phone summaries for finished Swarm runs and audited
    #: Office files (``comm/notifier.notify_walkaway_event`` +
    #: ``dashboard/components/settings/BellNotices.tsx``).
    walkaway_notices: bool = True
    #: When True, finished Local only work sends only a generic bare ping with
    #: zero title, file names, or details. Off by default.
    walkaway_local_ping: bool = False
    #: Local quiet hours window pausing walk-away phone summaries.
    quiet_hours_enabled: bool = False
    quiet_hours_start: str = "22:00"
    quiet_hours_end: str = "07:00"
    #: Next leaps 03-a (build-out plan R3.1, idea 03; D-03.1 on from the
    #: start): SUGGESTIONS ABOUT YOUR WORK (``motivation/notices``). Every 4
    #: hours, with no model, Iron Jarvis looks at its own record (open items
    #: that have waited, work that did not finish) and leaves at most
    #: ``notice_max_per_day`` suggestions a day on Improvements and as a
    #: quiet bell row. It starts nothing. ``notice_work`` is the master
    #: switch; each kind has its own (the answer "Stop suggesting this kind"
    #: turns one off).
    notice_work: bool = True
    notice_open_items: bool = True
    notice_stalled_work: bool = True
    notice_new_files: bool = True
    #: Next leaps 03-c (D-03.4, G10): one switch per connection, OFF until
    #: the owner turns it on (``None`` = never answered: offered once on
    #: Improvements). Mail: subjects and dates only; calendar: titles and
    #: dates only (``motivation/outside``).
    notice_mail: bool | None = None
    notice_calendar: bool | None = None
    #: New suggestions about your work in any 24 hours (0 to 10; D-03.1: 3).
    notice_max_per_day: int = 3
    #: Next leaps 03-b (D-03.2): each NEW suggestion about your work also goes,
    #: once, to the two-way destinations the owner talks to Iron Jarvis from
    #: (``motivation/notice_phone``), answered with a number. Off until the
    #: owner turns it on; never a Local only one or a client's folder.
    notice_to_destination: bool = False
    #: The intelligence plan, 5b: a SECOND MODEL double-checks finished work
    #: (``checks/second``). ``None`` = NOT ANSWERED: a person with more than
    #: one model account is offered it ONCE, on a card under a reply that made
    #: or changed a file; ``""`` = no (Iron Jarvis's own checks only); else
    #: the exact choice the yes was given for, ``<account id>|<provider>|<model>``
    #: (one small request per task, to that model, on that account, and on
    #: nothing else). A value that does not have that shape reads as no.
    double_check: str | None = None
    #: When the once-only card was shown ("" = never). Once set, the card is
    #: never shown again, answered or not; Settings still changes the row.
    double_check_offered: str = ""
    #: Next leaps 15-a (master plan R2.7, decision D-15.1): the "From memory"
    #: pop-up under a chat reply. "auto" = it appears by itself for about
    #: eight seconds after the newest reply, only when memory shaped that
    #: reply and only for items this chat has not shown yet; "press" = only
    #: when the "From memory: N" line is pressed. Read by the chat page
    #: (``GET /settings``) when a reply ends. Anything else reads as "auto".
    memory_used_popup: str = "auto"
    #: v1.405.0: the code editor a coding session's "Open in …" presses open
    #: (harness/code_editor): "auto" = VS Code when installed, else Cursor;
    #: "vscode" / "cursor" = that one. Read live by GET /editor/options.
    code_editor: str = "auto"
    #: OCR (v1.174.0) — scanned documents are transcribed by a VISION model
    #: (there is no tesseract in this app); off means a scan honestly reports
    #: "no text layer" instead of costing vision calls. `ocr_max_pages` bounds
    #: the spend per document: one vision call per page.
    ocr_enabled: bool = True
    ocr_max_pages: int = 10
    #: C-05: read scans ON THIS PC first (Windows' built-in OCR, offline) and
    #: use a vision model only for pages it doubts. Off = the vision-only path.
    ocr_local: bool = True
    permissions: dict[str, str] = Field(default_factory=default_permissions)
    sandbox: dict[str, Any] = Field(default_factory=default_sandbox_policy)
    sandbox_runtime: str = "native"  # "native" | "docker" (§16)
    git_native: bool = False  # run sessions on a git worktree branch (§27)
    # Self-development (opt-in, OFF by default): when enabled, a `self_dev`
    # session runs a Maintainer agent on a git worktree of Iron Jarvis's OWN
    # source so agents can read/edit/fix this project — changes land only via
    # the same review/approve gate (never auto-merge). `self_dev_root` overrides
    # the auto-detected repo path (e.g. when running from an installed package).
    self_dev_enabled: bool = False
    self_dev_root: str | None = None
    default_skills: list[str] = Field(default_factory=list)  # auto-injected (§23)
    # Extra directories to recursively scan for <..>/SKILL.md, on top of the
    # built-in Claude (~/.claude/skills, plugins) + Codex (~/.codex/skills) roots.
    extra_skill_paths: list[str] = Field(default_factory=list)
    # The ACTIVE project (context spine): new sessions/chats default into it,
    # and its brief + recent activity inject into tagged agent calls.
    active_project_id: str | None = None
    comm: dict[str, Any] = Field(default_factory=dict)  # communication channels
    #: TRUST posture of a run started from an inbound channel message
    #: (v1.298.0): "low" (default — it may read and answer, not change memory,
    #: agents, skills or schedules; ``core/trust.py``) or "full".
    comm_trust: str = "low"
    #: 10-a (decision D-10.2): the largest file taken from the phone (a photo,
    #: a PDF, a voice note sent to a two-way destination), in MB. 20 is
    #: Telegram's own limit for bots.
    phone_file_max_mb: float = 20.0
    #: 10-a (decision D-10.1): may a phone voice note go to the speech service
    #: chosen for dictation when the offline model on this PC is missing or
    #: hears nothing? "ask" (default: the phone asks once, and the answer is
    #: kept here), "yes", "no". Never off the network in a Local only chat.
    phone_voice_service: str = "ask"
    #: 10-a (D-10.1): the speech service a yes said ON THE PHONE was for
    #: (``comm/voice_note.service_key``: "openai", "stt:<host>"). Not a
    #: setting of its own: a record of what that yes named, written beside
    #: it. When Settings names another service, the phone asks again. ""
    #: (a yes chosen in Settings) follows the service chosen there.
    phone_voice_service_for: str = ""
    #: 10-b (build-out R2.4): may the files Jarvis made for a message sent
    #: from the phone go back to it with the answer? "ask" (default: the
    #: first time on each destination the phone is asked, naming how many
    #: files and their size, and each destination's answer is kept for it),
    #: "yes", "no". A Local only chat asks every time and never names a file
    #: (D-10.3). How the two records below are read: ``comm/files_back.consent``.
    phone_send_files: str = "ask"
    #: 10-b: the destinations whose answer ON THE PHONE was Send (their
    #: names). Not a setting of its own: a record written beside the
    #: setting. A destination in neither list is asked its first time.
    phone_send_files_to: list[str] = Field(default_factory=list)
    #: 10-b: the destinations whose answer on the phone was Keep it on the
    #: PC: kept for that destination only (a Keep on Slack never stops a
    #: Telegram that said Send).
    phone_send_files_kept: list[str] = Field(default_factory=list)
    #: 10-b review: the value the phone's answers last gave the row ("yes"
    #: or "ask"); the two records above decide only while the row still
    #: reads it. "" = none stands: no answer yet, or a choice of the row
    #: made in Settings or chat since (``settings/writer`` clears it), so
    #: every destination is asked again.
    phone_send_files_answered: str = ""
    search_roots: list[str] = Field(default_factory=list)  # extra file_search roots
    #: THE FOLDERS JARVIS MAY READ (v1.356.0, G81) — Settings › Permissions.
    #: Empty (the default) = no limit: chat and agents read any file except
    #: the protected folders, exactly as before this setting existed. A list
    #: confines every read (``core/fs_policy``, read LIVE off this object) to
    #: these folders plus Jarvis's own working folders; with
    #: ``IRONJARVIS_FS_ALLOWLIST`` also set, a read must satisfy both. Each
    #: folder is checked when it is SAVED (``fs_policy.read_root_problem``,
    #: through the one settings writer), never at load: an unplugged drive
    #: must not stop the app starting — it just reads nothing there.
    readable_folders: list[str] = Field(default_factory=list)
    #: LET OTHER COMPUTERS ON MY NETWORK REACH THIS IRON JARVIS (v1.358.0,
    #: G61) — Settings › Connections, off by default, saved only through the
    #: one settings writer. The DESKTOP SHELL reads it from config.toml at
    #: every daemon spawn (desktop/main.js ``readDaemonNetwork``): on, with a
    #: private network address, the daemon listens on every interface and
    #: ``IRONJARVIS_HOST_ALLOWLIST`` names this PC's own private addresses.
    #: The daemon never opens anything from this field itself — it takes
    #: effect through a restart, and every request still needs a token (the
    #: install token; each door its own). Read by ``routes/agents.reachability``
    #: so the doors' sentence points at THIS setting, never a command line.
    lan_access: bool = False
    #: Next leaps 11-a: a paired phone may open the real app through Tailscale
    #: (``phone/door.py``, a second server inside the daemon). Off until the
    #: user turns it on; the door starts and stops with it, no restart.
    phone_access: bool = False
    #: The door's own port (never 8787, 8788 or 8765).
    phone_port: int = 8789
    #: v1.391.0 (the long-jobs plan's Phase 2, decision 1): the desktop app
    #: keeps this PC from SLEEPING while work runs (a reply, an agent run or a
    #: mission, a workflow run, a coding tool working in a Build terminal) and
    #: lets it sleep the moment nothing does. The screen can still turn off.
    #: Read LIVE: ``GET /system/activity`` answers it beside ``busy``, and the
    #: desktop's keep-awake check reads both (desktop/main.js) — a change
    #: applies at the next check, no restart.
    keep_awake: bool = True
    #: THE UPDATE CHANNEL (v1.405.0) — Settings › System › Updates. "fresh"
    #: (the default, every release as it is published) or "stable" (a release
    #: once it has been out for a day with its Tests run green, unless the
    #: user held it back — the updates-stable branch, written only by
    #: .github/workflows/stable.yml). The DESKTOP SHELL reads it from
    #: config.toml at EVERY update check (desktop/main.js ``updateChannelOf``),
    #: so a change applies at the next check; the daemon never acts on it.
    update_channel: str = "fresh"
    #: THE DESKTOP APP'S OWN TWO SWITCHES (v1.438.0, chat-first plan Wave 4
    #: group C, decision D5): "Start Iron Jarvis with Windows" and "Keep
    #: running in the background when I close the window". None = never
    #: chosen here (the tray and the close question decide, as before). The
    #: DESKTOP SHELL reads both from config.toml at start and about every 15
    #: seconds after (desktop/main.js ``readDesktopAppSettings``) and applies
    #: a value only when it CHANGED since the shell last saw it, so a tray
    #: press is never undone by an old value; a tray press writes the new
    #: value back through ``PUT /settings/values`` (actor "desktop"). The
    #: daemon itself never acts on either.
    start_with_windows: bool | None = None
    keep_running_in_background: bool | None = None
    #: THE TALK KEY (next leaps 37-b, R4.9, D-37.2): the key that opens Quick
    #: Ask listening from any program. None = never answered: the key is
    #: offered once and NOTHING is registered; "off" = answered no; otherwise
    #: the one key the user picked (``TALK_KEY_CHOICES``, pinned equal to the
    #: settings row's options and desktop/main.js ``TALK_KEY_ACCELERATORS``).
    #: The desktop shell reads it from config.toml about every 15 seconds
    #: (``readTalkKeySetting``); the daemon never acts on it.
    talk_shortcut: str | None = None
    #: HOLD TO TALK (next leaps 37-c, R5.30): hold the talk key, talk while
    #: it is down, let go to send. Off by default, and the keyboard hook that
    #: sees the key go up is loaded by the desktop shell ONLY while this is
    #: on (desktop/main.js ``startKeyHook``). Read from config.toml by the
    #: shell (``readVoiceSwitches``: only a literal ``true`` is on); the
    #: daemon never acts on it.
    talk_hold: bool = False
    #: LISTEN FOR "HEY JARVIS" (next leaps 37-c, R5.30, D-37.3): off until
    #: the user turns it on. While on, the desktop shell keeps one hidden
    #: window whose microphone feeds ``/voice/wake`` (voice_wake.py: the
    #: bundled offline model with a two-phrase grammar); paused under
    #: Emergency stop, while the PC is locked and on battery below 20%, and
    #: never listening on a system whose lock the shell cannot hear (Linux).
    wake_word: bool = False
    # Where a chat with NO project keeps the files it was handed and the files
    # it makes (v1.244.0): one dated folder per conversation, so the work lands
    # somewhere the user will look. "" = <Documents>\Iron Jarvis. Read through
    # `chat_files_dir`; see documents/workfolder.py for why it exists.
    chat_files_root: str = ""
    #: Follow-up questions under a chat reply (v1.323.0): one extra short call
    #: to the same model after each reply. Off by default.
    chat_followups: bool = False
    #: Capability search plan, Phase 1: chat may look up what Iron Jarvis can
    #: do (``find_capability``). On by default since v1.490.0
    #: (``LOOKUP_ON_BY_DEFAULT``).
    capability_search: bool = Field(default_factory=_lookup_default)
    #: v1.480.0: with the lookup on, a chat reply that is about to end on
    #: words (no lookup, nothing but reading) is asked ONCE whether it should
    #: look the request up first (``chat_turn.look_first_wanted``). It is
    #: one more model call on every such reply (measured: about five
    #: seconds on a Claude plan). Does nothing without
    #: ``capability_search``. On by default since v1.490.0.
    capability_look_first: bool = Field(default_factory=_lookup_default)
    #: v1.489.0: with the lookup on, Iron Jarvis looks a chat message up
    #: ITSELF before the model answers (``capability_search/route``): one
    #: small call on the turn's own model that is shown the list of what Iron
    #: Jarvis has and picks what the message needs; the picks join the reply
    #: through the lookup's own join. It is one more model call on every
    #: chat message. Does nothing without ``capability_search``. On by
    #: default since v1.490.0.
    capability_route: bool = Field(default_factory=_lookup_default)
    #: START NEW CHATS LOCAL ONLY (v1.435.0, chat-first plan Wave 3 group I,
    #: D3): the chat page reads it when it starts a new chat and turns that
    #: chat's Local only switch on. The daemon enforces Local only per chat
    #: (the switch rides every turn); this is the page's starting point.
    #: Off by default. Turning it off from chat always asks (ask-floor).
    chat_new_local_only: bool = False
    #: Project folder instructions (AGENTS.md / CLAUDE.md) in every chat
    #: turn (v1.326.0). On by default.
    chat_folder_rules: bool = True
    #: BRAIN PROFILE (v1.406.0): the app-wide Brain Profile id ("" = none). A
    #: project may override it (``Project.brain_profile``); read only through
    #: ``brain.profiles.resolve``. A stale id reads as none.
    brain_profile: str = ""
    #: MEDIA IN CHAT (v1.346.0). Which service makes images/video/audio for
    #: ``generate_media``: "auto" = the only connected one (two connected =
    #: the user is asked to pick), else a provider id (pixio, openai_images).
    media_provider: str = "auto"
    #: A quote the service verified as FREE (Pixio's Maker allowance, a
    #: plan-covered model) runs without an approval card unless this is on.
    #: A paid or unknown price ALWAYS asks.
    media_ask_when_free: bool = False
    #: An image (any job whose eta is at most this) is waited for inline;
    #: longer work finishes in the background and the bell says so.
    media_inline_wait_s: int = 45
    #: A background media job older than this is given up on (seconds).
    media_job_max_s: int = 1800
    #: Pinned default model per kind (image/video/audio/music) for the chosen
    #: provider; empty = the provider's cheapest model of that kind.
    media_default_models: dict[str, str] = Field(default_factory=dict)
    # A SECOND copy of every backup (v1.249.0, R-05): after each automatic or
    # manual backup the newest archive is copied here and pruned to the same
    # keep count, and — with backup_mirror_media — the generated-media library
    # (artifacts/ + creative-thumbs/, which no archive includes) is copied
    # incrementally under <dir>/media. "" = off. Validated at PUT /settings
    # (maintenance.mirror_dir_problem), NEVER at load: an unplugged drive must
    # not stop the app from starting.
    backup_mirror_dir: str = ""
    backup_mirror_media: bool = True
    obsidian_vault: str | None = None  # long-term memory vault path
    notion_database_id: str | None = None  # long-term memory Notion DB
    computer_use: dict[str, Any] = Field(default_factory=default_computer_use)
    mcp_servers: list[dict[str, Any]] = Field(default_factory=list)  # external MCP servers (mcp_call)
    # The Tools page's "Let agents use plug-in tools without asking" checkbox —
    # a real persisted setting (v1.127.0; it used to be an unsaved per-connect
    # form field, reported twice as "the box doesn't stick"). Coarse by design:
    # mcp_call is one permission key, so this trusts EVERY connected plug-in.
    mcp_auto_approve: bool = False
    # v1.806.0: Global opt-in MCP pass-through into Build › Code sessions
    # (hosted/jarvis_tools.passthrough_mcp_servers). Strictly OFF by default so
    # existing hosted coding sessions stay byte-identical unless explicitly
    # enabled; honors project/folder scoping, Local only, and secret stripping.
    mcp_passthrough_to_harnesses: bool = False
    # SKILL LEARNING (v1.135.0) — finished sessions feed a suggest-only skill
    # loop: candidate gating is pure-DB and free (so ON by default costs
    # nothing); the distill step additionally requires a REAL provider and
    # never runs under mock. OFF stops new candidates/proposals; passive
    # use/stat telemetry keeps accruing either way.
    skill_learning_enabled: bool = True
    # The explicit escape hatch from review: a freshly distilled proposal is
    # approved (written to the skills directory) immediately. OFF by default —
    # suggest-don't-act is the product thesis; flipping this is the user
    # consciously trading review for speed.
    skill_learning_auto_approve: bool = False
    # MEMORY STEWARD (v1.143.0) — the periodic curation review. ON by default
    # because it costs nothing until a schedule fires it: the steward is a
    # window + a prompt, never a background loop. What it does when it DOES
    # run is asymmetric on purpose — notes are appended (undoable on markdown
    # bases), while every change or removal of an existing note is only ever
    # QUEUED for the user's approval on the Memory page. OFF stops the
    # windowing entirely, so a scheduled fire skips without spawning a session.
    memory_steward_enabled: bool = True
    # Bounded rolling window (was 0 = keep-forever). The persisted event log grows
    # with every session/tool/autonomous tick and is the root of the unbounded
    # EventRecord table that made /metrics, memory-recall, integrity_check and
    # backups scale with uptime. 90 days keeps ample history while capping growth;
    # set 0 to keep forever, or lower to stay leaner. Pruned on boot and once a
    # day (daemon/app._event_prune_loop). What goes (v1.504.0, north-star plan
    # 4.9, D8): events, tool calls and the Undo journal older than this; each
    # run's own row (its final answer) is kept, and an aged run's page says its
    # details were removed (orchestrator.transcript).
    event_retention_days: int = 90
    ollama_base_url: str | None = None  # local OpenAI-compatible (Ollama) endpoint URL
    ollama_model: str = "llama3.1"  # default model for the local "ollama" provider
    # CUSTOM inference endpoint — any OpenAI-compatible API the user points at:
    # aggregators (OpenRouter has its own built-in provider), Ollama Cloud
    # (https://ollama.com), LM Studio, vLLM, llama.cpp server... The optional key
    # lives in the vault (custom_api_key via Connections); keyless local servers
    # work too.
    custom_base_url: str | None = None
    custom_model: str = ""  # default model id for the "custom" provider
    # STRICT MODEL PIN — when ON, a request that EXPLICITLY names a provider
    # (the chat/session model picker) must be answered by THAT provider or
    # fail honestly: no capability swap, no cross-provider failover, no mock.
    # The "my local models do the work, never a frontier substitute" guarantee.
    # OFF by default: the router's answer-if-anyone-can behavior is unchanged.
    strict_model_pin: bool = False
    # LOCAL PRIMARY POLICY (v1.228.0) — what the router does when the PRIMARY
    # provider is one of the user's own machines (ollama / custom / fleet-*)
    # and it ANSWERS with an error (429, 5xx, 404 "model not found"):
    #   "refuse"   (default) — the turn fails honestly, by name, and no other
    #              provider stands in. This box holds client documents, and a
    #              proxy answering 500 because its GPU box is down is not
    #              "up" in any sense that should move a chat to a cloud API.
    #   "failover" — the pre-v1.228.0 behaviour: an answered error is
    #              ordinary reliability arbitrage across connected providers.
    # A local endpoint that never ANSWERED (unreachable / no reply in time /
    # dropped mid-request) refuses under BOTH values (v1.162.0), and the Auto
    # route stays the one exception. Any value other than "failover" reads as
    # "refuse" — the fail-closed direction. Settings toggle, no restart.
    local_primary_policy: str = "refuse"
    # SPEECH-TO-TEXT (voice dictation) — an OPTIONAL dedicated transcription
    # backend, so a self-hosted whisper server (faster-whisper-server / Speaches /
    # LocalAI / a Groq endpoint) can be used INDEPENDENTLY of the chat endpoint.
    # This matters because an Ollama LLM server can't transcribe at all, yet it's
    # the `custom` fallback — pointing STT at it only ever 404s. When
    # `voice_transcribe_base_url` is set it wins; when `voice_transcribe_model` is
    # set that exact model is requested (no name guessing). Both empty => fall back
    # to an OpenAI key, then the custom endpoint (with model auto-discovery). The
    # optional key for a dedicated endpoint lives in the vault as
    # `voice_transcribe_key`.
    # v1.502.0 (north-star 2.12, decision D9): WHERE dictation is turned into
    # words. "this_pc" (the default): the offline model, or a speech server the
    # owner set below. "openai": OpenAI's audio service, with the OpenAI key.
    # An OpenAI key added for CHAT used to send every dictated clip to OpenAI.
    voice_backend: str = "this_pc"
    #: Next leaps 37-a: how replies are READ ALOUD. "this_pc" (the default):
    #: the natural voice on this PC (``voice_speak``), once its files are
    #: downloaded (Settings, Voice); until then, and when it cannot start, the
    #: Windows voice. "system": always the Windows voice. Never a cloud voice.
    voice_speak_backend: str = "this_pc"
    #: Which natural voice reads (``voice_model.VOICES``).
    voice_speak_voice: str = "af_heart"
    voice_transcribe_base_url: str = ""  # OpenAI-compatible /v1 base for STT
    voice_transcribe_model: str = ""  # exact model id the STT server serves
    # BUNDLED OFFLINE speech-to-text (Vosk) — a fully local, real-time dictation
    # model that ships with the desktop app (no key, no server, no internet). The
    # desktop app points IRONJARVIS_VOSK_MODEL at its bundled copy; this override
    # lets a dev/user name a model dir explicitly. Empty => also look at
    # <home>/vosk-model. When a model is found, /voice/status prefers it and the
    # client streams over the /voice/stream WebSocket.
    voice_vosk_model_path: str = ""
    #: Idea 33-a: who turns a RECORDING handed to a chat into text.
    #: "same_as_voice" (default): the speech server chosen for voice when it
    #: is on this network, else the offline model on this PC. "this_pc": only
    #: that model. "voice_service": the speech service chosen for voice,
    #: wherever it is (OpenAI bills per minute). A Local only chat never
    #: sends a recording off the network (``documents/recording``).
    recording_transcriber: str = "same_as_voice"
    # User-added REST integrations (id/name/description); re-registered at boot so
    # they survive a restart. Their per-instance config (base_url, auth secret
    # NAME) lives in the IntegrationRecord table; the token lives in the vault.
    custom_integrations: list[dict[str, Any]] = Field(default_factory=list)
    # LOCAL FLEET — extra inference nodes ON TOP of the two endpoint slots above
    # (ollama_base_url / custom_base_url), which are auto-seeded into the fleet, so
    # this stays empty by default and the feature works with zero setup. Same
    # list-of-dict shape as mcp_servers/custom_integrations; managed by /fleet/nodes
    # (NOT via PUT /settings — a UI round-trip of a complex list loses nodes).
    fleet_nodes: list[dict[str, Any]] = Field(default_factory=list)
    #: OpenCode's data dir (or its opencode.db directly) — the Usage page
    #: merges OpenCode's own session tokens so local work done there counts.
    #: "" = the standard ~/.local/share/opencode location.
    opencode_data_dir: str = ""
    #: Pi coding agent's session store dir — the Usage page merges Pi's own
    #: per-message tokens/costs so CLI work done in Build terminals counts.
    #: "" = the standard ~/.pi/agent/sessions location.
    pi_sessions_dir: str = ""
    #: Known context windows (TOKENS) for budget scaling, keyed by
    #: "provider::model", "model", or "provider" (most-specific wins). Local
    #: endpoints rarely advertise their window, so this pin lets big-context
    #: fleet models receive whole documents inline while small ones get
    #: retrieval instead of overflow. Empty = conservative defaults.
    model_context_windows: dict[str, int] = Field(default_factory=dict)
    #: Context COMPACTION (v1.153.0). ``{"enabled": bool, "suggest_at": float,
    #: "auto_at": float}`` as fractions of the window. Empty = the defaults:
    #: tell the user at 0.70 and let them choose, compact without asking at
    #: 0.92. A ceiling at or below the signal is corrected at read time, since
    #: it would otherwise compact the instant the offer appeared.
    context_compaction: dict[str, float | bool] = Field(default_factory=dict)
    fleet_sampling_enabled: bool = True  # background telemetry loop (30s idle)
    fleet_sampling_seconds: int = 30  # idle cadence; a watched page samples at 2s
    #: "provider:model" the local-vs-cloud savings estimate is priced against —
    #: an estimate is only honest when its BASIS is named. "" = the built-in default.
    fleet_savings_baseline: str = ""
    # Code routing (Wave 2) — send coding work to a chosen local model. OFF by
    # default; with it off, routing is byte-for-byte unchanged.
    fleet_code_route_enabled: bool = False
    fleet_code_target: str = ""  # "provider:model" (providers/routing.parse_pm)
    fleet_code_task_classes: str = ""  # CSV override; "" = the built-in set
    #: OpenCode CLI provider: the models it may serve, as CSV "provider/model".
    #: "" = auto-detect the ones that genuinely run on your own hardware. The
    #: provider is LOCAL-ONLY by design — OpenCode's hosted tier and any paid
    #: passthrough alias are excluded, so it can never bill you by surprise.
    opencode_local_models: str = ""
    # STEP-AWARE ROUTING (v1.135.0) — role → model for the ONE-SHOT steps inside
    # multi-step local runs: planning/synthesis on the strongest local model,
    # per-doc extraction on the cheap one, image checks on the vision one. Keys
    # are the step roles ("plan", "synthesize", "extract", "judge", "vision");
    # values are "provider:model" or a bare "model" (same provider). Resolution
    # (providers/roles.py) is fail-open: an unmapped role, unknown provider, or
    # unavailable provider keeps the call's own provider/model unchanged — so
    # with this dict empty (the default; a persisted config without the key
    # loads cleanly to {}) the feature is fully dormant.
    model_roles: dict[str, str] = Field(default_factory=dict)
    #: When True, any unavailable provider named in ``model_roles`` refuses by
    #: name instead of falling back (local providers already refuse by name
    #: whenever ``local_primary_policy == "refuse"``).
    model_roles_strict: bool = False
    #: Opt-in standalone cross-model diff critic at FinishCheck for solo Build
    #: coding turns (uses model_roles["review"/"judge"] or a Model Team reviewer
    #: in one diff-only call without requiring team_first lead-only mode).
    finish_diff_review: bool = False
    #: Opt-in strict post-edit verification gate requiring a ledger-recorded
    #: verification pass (test/checker command, or re-read when no shell is
    #: armed) after the final code mutation before OUTCOME_COMPLETED.
    require_post_edit_verify: bool = False
    #: Opt-in strict abstention mode for AgentRuntime runs: arms ask_user,
    #: requires at least one grounding tool call when readers are armed before
    #: abstaining, and derives OUTCOME_NEEDS_YOU from the ToolInvocation ledger.
    strict_abstention: bool = False
    #: Optional per-phase reasoning_effort overrides for local coding turns
    #: (keys: "planning", "recovery", "routine"; values: "low" | "medium" | "high",
    #: with "max" normalized to "high"). Empty = built-in adaptive defaults
    #: ("high" on plan mode & error recovery, "low" on routine mechanical rounds
    #: for OpenAI-compatible local reasoning endpoints).
    local_reasoning_effort: dict[str, str] = Field(default_factory=dict)
    # SHORT-HORIZON DECOMPOSITION (v1.132.0) — when a run's model is a local
    # text-only adapter served via the prompted-tools scaffold, a plausibly
    # multi-step task is split into plan → execute → verify → assemble
    # (agents/decompose.py) so a small model that loses the thread over a long
    # flat loop still lands multi-step work. ON by default: it only ever
    # engages for prompted-mode adapters, so frontier/native-tool runs are
    # byte-for-byte unchanged. A persisted config without this key defaults
    # cleanly to True (pydantic field default).
    decompose_local_tasks: bool = True
    # DECOMPOSE EVERYTHING (v1.166.0) — extend plan → execute → verify →
    # assemble beyond prompted-mode local adapters: when ON, any plausibly
    # multi-step task takes the decomposed path regardless of the resolved
    # ``tool_use_mode`` (agents/decompose.should_decompose). OFF by default
    # so the flat loop and the offline suite stay byte-for-byte unchanged; a
    # persisted config without this key defaults cleanly to False.
    decompose_all_tasks: bool = False
    #: PLAN APPROVAL (v1.350.0): when an agent run splits its job into steps
    #: (``agents/decompose.run_decomposed``), show the plan and WAIT for the
    #: user's Approve before any step runs. Only runs a person is watching ask
    #: (``runtime.ATTENDED_ORIGINS``: chat, a job from the Agents page, a
    #: project task, a user-started run); schedules, goals, workflows, the
    #: phone and every other background door never wait, and a resumed run
    #: carries on in the plan it already had. OFF by default (the user's
    #: decision, 2026-10-17): the plan shows as a live checklist and nothing
    #: waits. A persisted config without the key loads cleanly to False.
    plan_approval: bool = False
    # Self-tuning router (§6 phase-1) — OFF by default. When enabled AND the local
    # Ollama model is configured AND eval/observability shows it has met the
    # quality bar for a task class, the router prefers it for that class. With the
    # flag off (default) routing is byte-for-byte unchanged and fully offline-safe.
    #: The escalation ladder for local-first routing (v1.148.0): an ORDERED list
    #: of "provider:model" rungs, smallest/cheapest first (e.g. a 14B, then a
    #: 32B, then a 120B). Empty = derive it from the connected local models by
    #: parameter size. A rung whose machine is off is skipped, not an error.
    routing_local_ladder: list[str] = Field(default_factory=list)
    prefer_local_when_capable: bool = False
    local_quality_bar: float = 0.75  # avg completion a local model must clear
    local_quality_min_samples: int = 3  # evaluated sessions needed before trusting
    # Auto model routing (§6 — the routing model). OFF unless the user selects
    # "Auto" (``default_provider == "auto"``). ``routing_model`` is the cheap
    # classifier ("provider:model"); ``routing_tiers_json`` optionally overrides
    # the light/standard/heavy targets (else derived from connected models). With
    # Auto off, routing is byte-for-byte identical to before.
    routing_model: str = ""
    routing_tiers_json: str = ""
    # Embeddings (§22 Total Recall): pick a real local embedder when one is
    # reachable, else the offline MockEmbedder. "auto" probes Ollama once and
    # falls back silently; "ollama" forces the real path (still safe-fallback if
    # unreachable); "mock" pins the deterministic offline embedder.
    embedder_provider: str = "auto"  # "auto" | "ollama" | "mock"
    embedder_model: str = "nomic-embed-text"  # local embedding model (Ollama)
    # Motivation Layer ("the pulse") — OFF by default, exactly like computer_use
    # and self_dev. When disabled NO deliberation tick runs and no goal acts, so
    # the default install + the offline test suite are untouched.
    autonomy_enabled: bool = False
    # Global dial ceiling: caps EVERY goal's own dial (suggest < act_low < act_all).
    # "suggest" => every deliberated action is a proposal, never auto-executed.
    autonomy_level: str = "suggest"  # suggest | act_low | act_all
    autonomy_dry_run: bool = False  # log/propose what it WOULD do, never execute
    autonomy_kill_switch: bool = False  # global emergency stop (POST /autonomy/kill)
    autonomy_tick_seconds: int = 900  # deliberation cadence (background loop)
    autonomy_max_actions_per_day: int = 5  # global rolling self-initiated action cap
    autonomy_max_tokens_per_day: int = 50000  # global rolling self-initiated token cap
    # Sentinels ("always-on watchers") — OFF by default, exactly like autonomy and
    # computer_use. When disabled NO watcher runs and nothing is polled, so the
    # default install + the offline test suite are untouched. A fired Sentinel
    # only mints a SUGGEST-ONLY proposal into the Motivation Layer backlog; it
    # never executes (the autonomy dial + budget + approval still gate any action).
    sentinels_enabled: bool = False
    sentinels_tick_seconds: int = 300  # filesystem poll cadence (background loop)
    # CX-05 "inbound everything" — calendar trigger. OFF by default, exactly like
    # autonomy/sentinels. When enabled AND a secret ICS URL is stored (vault key
    # "calendar_ics_url"), a background loop polls the calendar and fires matching
    # `calendar` reflex rules for events coming due within `lead_minutes`. Email
    # triggers ride the existing per-channel comm inbound toggle (no global flag),
    # and Slack triggers ride the existing Slack channel/socket path.
    calendar_trigger_enabled: bool = False
    calendar_tick_seconds: int = 300  # calendar poll cadence (background loop)
    calendar_lead_minutes: int = 15  # fire when an event starts within this window
    # BROWSER CAPABILITY (v1.235.0, D09) — the user's own Chrome, driven over the
    # paired add-on. OFF by default, exactly like computer_use/autonomy/sentinels:
    # this one reaches the browser the user is actually logged into, so a default
    # of anything else would hand a fresh install their real sessions.
    #   off          → no browser tool is available at all
    #   read_only    → the inspection tools only
    #   interactive  → the full MVP tool set (risk classification still applies)
    browser_access: str = "off"
    # 07-a (next leaps): the JARVIS BROWSER, Iron Jarvis's own Edge with the
    # sign-ins the user makes in it (browser/managed_backend.py). Same three
    # words as browser_access, OFF by default: someone who does nothing sees
    # one new card on the Browser page and nothing runs.
    jarvis_browser_access: str = "off"
    # v1.454.0: the user's standing instructions for working on web pages
    # ("look for primary sources", "answer concisely"), added to every turn
    # that has a browser tool (chat_turn.browsing_preferences_block). "" =
    # nothing added. Capped at BROWSING_PREFERENCES_MAX characters.
    browsing_preferences: str = ""
    # IRON-PROXY (v1.301.0) — shared subscription accounts. OFF by default:
    # when on, the daemon starts (or reuses) Iron-Proxy and runs CLI-lane calls
    # AS the account it picks. Managed by POST /iron-proxy/enable|disable (which
    # start/stop the proxy and persist this flag), deliberately NOT in
    # _SETTINGS_KEYS: a settings-page write would flip the flag without
    # starting or stopping anything.
    iron_proxy_enabled: bool = False
    #: v1.424.0 (audit D4): Claude Code on an Iron-Proxy account that is NOT
    #: this PC's own login starts with the owner's MCP servers, skills,
    #: commands, agents, hooks and installed plugins — through one environment
    #: variable naming Iron Jarvis's own plugin folder
    #: (``iron_proxy/claude_setup.py``; nothing written in the account's home,
    #: no credential copied). Off: a Build terminal and a Build › Code process
    #: start exactly as before. Read live at every start.
    accounts_share_claude_setup: bool = True
    #: v1.393.0 (the long-jobs plan's Phase 4, decision 4): when a coding
    #: session's account reaches its limit, the reply WAITS for the reset and
    #: carries on by itself — "Resume when ready" armed with no press (the
    #: same durable wait, the same loop). Off: the limit card waits for the
    #: user's press, as before. Read live by ``routes/build``.
    build_auto_resume: bool = True
    #: R2.15 (27-a, decision D-27.1, ``harness/evidence``): "Take before and
    #: after pictures by themselves". True: a Chat › Code reply that changes a
    #: screen file, with a page open in the Browser, gets a picture of the
    #: page before the change and after it (an invisible browser started as
    #: each reply with the page open begins, and again when it changed a
    #: screen file). None = never chosen (off, and Show me offers it ONCE); False =
    #: off. Asking ("show me it works") or Show me always works. Read live.
    reply_pictures: bool | None = None
    #: v1.406.0 part 3 (``daemon/routes/ci_watch``): a coding session that
    #: opened a pull request has its CHECKS watched; a failed check is fixed
    #: in that session by itself, reviewed by ``ci_reviewer`` (a cloud
    #: reviewer, never a Local only session's), and only an APPROVED fix is
    #: pushed — to the pull request's own ``ij/`` branch, never its base,
    #: never with force; a fix not approved waits on a side branch. At most
    #: ``harness/ci_fix.MAX_ROUNDS`` rounds per failing streak. Off: nothing
    #: is watched (the Branch view still shows the checks). Read live; turning
    #: it ON from chat asks first (the schema's ``floor_when``).
    ci_autofix: bool = True
    #: v1.406.0 part 3: who reviews a check fix before it is pushed —
    #: "auto" (Claude Code or Codex, whichever is connected and is not the
    #: session's own provider when there is one), "claude-cli" or "codex-cli".
    #: None connected: the fix waits for the user, never pushed by itself.
    ci_reviewer: str = "auto"
    #: 22-c (R4.10, ``hosted/ci_fix_app``): Build › Code's pull requests too.
    #: A Build › Code session on its OWN branch whose pull request has a
    #: failed check gets the failure as a hidden message to its own coding
    #: tool; ``ci_reviewer`` approves the fix before Iron Jarvis pushes it
    #: (the same watch, rounds and refusals as above). None = never chosen:
    #: the first failed check asks ONCE on that session's line; until then,
    #: and when False, the line offers Fix it (an ordinary message). Needs
    #: ``ci_autofix`` on too. Read live; ON from chat asks first.
    ci_autofix_build_code: bool | None = None
    #: v1.393.0 (decision 4): ACCOUNT GROUPS — ``{group name: [Iron-Proxy
    #: account ids]}``, made by the user on the Iron-Proxy card. A coding
    #: session whose account reaches its limit moves BY ITSELF only to another
    #: account in the SAME group and of the SAME vendor (Claude to Claude,
    #: Codex to Codex); an account in no group never moves and never receives
    #: a move, so work and personal accounts never mix. Empty (the default) =
    #: no move ever. Kept HERE (Iron Jarvis's config, through the one settings
    #: writer), never in Iron-Proxy. Which ids exist is checked when it is
    #: SAVED (``harness/build_accounts.group_problem``), never at load.
    account_groups: dict[str, list[str]] = Field(default_factory=dict)
    #: v1.395.0 (the long-jobs plan's Phase 6, decision 8): the MONTHLY cap,
    #: in US dollars, on what the model team's PAY-PER-USE members may spend
    #: (metered spend only — a subscription's list-price equivalent never
    #: counts). 0 (the default) = the team router never gives work to a
    #: pay-per-use member. Read live by ``agents/model_team.route_role`` and
    #: (v1.395.0 review) ``model_team.pay_refusal`` — a member a MODEL names
    #: directly (``delegate`` / ``spawn_agent``, a task an agent queued) is
    #: held to it too; work the USER starts is not, but its spend counts.
    team_paid_cap_usd: float = Field(default=0.0, ge=0.0)
    #: v1.400.0 (TEAM-FIRST): a coding session's planner is TOLD to hand
    #: reading, test runs, first drafts and reviews to the model team by role,
    #: keeping the plan, the hard decisions and the final check on its own
    #: model (``agents/model_team.team_section``; the helper tool's description
    #: leads with the team too). OFF by default: a planner shown the team then
    #: reads exactly what it read before. It changes only what the planner is
    #: told — never the team router, its floors, account groups or pay limit.
    #: Read live; saved only through the settings writer.
    team_first: bool = False
    #: v1.423.0 (Team notes, Phase 2): a model team member's CONFIRMED review
    #: findings are distilled into working habits the owner accepts or
    #: declines on its coach card (``agents/team_notes``); accepted habits
    #: ride ONLY that member's team pieces (a coding session's helper, a
    #: mission's teammate). ON by default (the owner's decision). Off: no
    #: distilling and no injection — the accepted habits are kept, not shown
    #: to a model. Read live; saved only through the settings writer.
    team_notes: bool = True
    #: v1.398.0 (night shift N1, ``harness/night``): the NIGHT WINDOW, local
    #: time "HH:MM" — queued coding tasks start only inside it (it may cross
    #: midnight); a task not started by its end waits for the next night.
    #: TOLERANT at load (a hand-edited value never stops a boot: an unreadable
    #: one reads as the default); the settings writer refuses one in words.
    night_window_start: str = "23:00"
    night_window_end: str = "07:00"
    #: How many night tasks may run at once (one per folder whatever this says).
    night_max_at_once: int = Field(default=2, ge=1, le=8)
    #: Each night task's time limit, in minutes (its session's reply cap).
    night_task_minutes: int = Field(default=90, ge=5, le=1440)
    #: How long a question in a night task waits for an answer (the phone gets
    #: it meanwhile) before that one step is declined and the task carries on.
    night_card_wait_minutes: int = Field(default=15, ge=1, le=240)
    #: 29-a (R3.9, D-29.1): once a sealed room works on this PC (Docker or
    #: Podman with Linux containers) and a folder's room is set up, its night
    #: tasks run their commands there by themselves. Off (turning it off from
    #: chat asks every time): night tasks run as before, "not sealed".
    night_sealed: bool = True
    #: 28-c (R5.19, D-28.3): the folders whose past kept changes are tested on
    #: the models of their record at night ("Nightly test"). Empty by default:
    #: nothing is tested until the user turns it on for a folder (the panel
    #: "This folder's record", or chat). One folder per entry, kept once.
    nightly_test_folders: list[str] = Field(default_factory=list)
    # SHARE MY PROFILE WITH BUILD (v1.306.0) — one switch per vendor CLI, OFF
    # by default: when on, Iron Jarvis keeps a generated block (the profile +
    # confirmed preferences) in that CLI's user-level instruction file
    # (profile/share.py). Persisted by PUT /profile/share ONLY, like
    # iron_proxy_enabled and for the same reason: a settings-page write would
    # flip the flag without writing or removing anything.
    profile_share_claude_code: bool = False
    profile_share_codex: bool = False
    #: v1.414.0: Pi and OpenCode too (each verified against the installed
    #: program: Pi reads ``<PI_CODING_AGENT_DIR or ~/.pi/agent>/AGENTS.md``,
    #: OpenCode ``<XDG_CONFIG_HOME or ~/.config>/opencode/AGENTS.md``).
    profile_share_pi: bool = False
    profile_share_opencode: bool = False
    #: v1.441.0: Grok (``<GROK_HOME or ~/.grok>/AGENTS.md``, measured with
    #: ``grok inspect --json``).
    profile_share_grok: bool = False
    #: v1.447.0: Antigravity (``~/.gemini/config/AGENTS.md``, measured: agy
    #: 1.5.3 reads it with the other three ~/.gemini rule files).
    profile_share_antigravity: bool = False

    @field_validator("autonomy_level")
    @classmethod
    def _valid_autonomy_level(cls, v: str) -> str:
        # Reject a bad /settings value (422) rather than persist it + skew the
        # global ceiling. validate_assignment=True applies this on PUT /settings too.
        if v not in ("suggest", "act_low", "act_all"):
            raise ValueError("autonomy_level must be suggest | act_low | act_all")
        return v

    @field_validator("comm_trust")
    @classmethod
    def _valid_comm_trust(cls, v: str) -> str:
        # A typo ("lo", "Full ") must not quietly read as one posture at the
        # door and another on the row. validate_assignment applies on PUT too.
        if v not in ("low", "full"):
            raise ValueError("comm_trust must be low | full")
        return v

    @field_validator("recording_transcriber", mode="before")
    @classmethod
    def _clean_recording_transcriber(cls, v: Any) -> str:
        # 33-a: TOLERANT, like phone_voice_service: a hand-edited value that
        # is not one of the three reads as the default (local first).
        text = str(v or "").strip().lower()
        return text if text in ("same_as_voice", "this_pc", "voice_service") else "same_as_voice"

    @field_validator("phone_voice_service", mode="before")
    @classmethod
    def _clean_phone_voice_service(cls, v: Any) -> str:
        # 10-a: TOLERANT, like code_editor: a hand-edited value that is not
        # one of the three reads as "ask" (the safe one: nothing is sent
        # before the user says yes); the settings schema offers only these.
        text = str(v or "").strip().lower()
        return text if text in ("ask", "yes", "no") else "ask"

    @field_validator("phone_send_files", mode="before")
    @classmethod
    def _clean_phone_send_files(cls, v: Any) -> str:
        # 10-b: TOLERANT, like phone_voice_service: anything else reads as
        # "ask" (nothing leaves the PC before the user says yes).
        text = str(v or "").strip().lower()
        return text if text in ("ask", "yes", "no") else "ask"

    @field_validator("phone_send_files_to", "phone_send_files_kept", mode="before")
    @classmethod
    def _clean_phone_send_files_to(cls, v: Any) -> list[str]:
        # 10-b: one name typed by hand is a list of one; anything else that
        # is not a list of names reads as none.
        if isinstance(v, str):
            v = [v]
        if not isinstance(v, (list, tuple)):
            return []
        return [str(x).strip() for x in v if str(x or "").strip()][:50]

    @field_validator("phone_send_files_answered", mode="before")
    @classmethod
    def _clean_phone_send_files_answered(cls, v: Any) -> str:
        # 10-b review: anything but "yes" or "ask" reads as no answer
        # standing (every destination is asked again).
        text = str(v or "").strip().lower()
        return text if text in ("ask", "yes") else ""

    @field_validator("phone_file_max_mb", mode="before")
    @classmethod
    def _clean_phone_file_max_mb(cls, v: Any) -> float:
        # 10-a: a value that is not a positive number reads as the default.
        try:
            mb = float(v)
        except (TypeError, ValueError):
            return 20.0
        return mb if mb > 0 else 20.0

    @field_validator("code_editor", mode="before")
    @classmethod
    def _clean_code_editor(cls, v: Any) -> str:
        # v1.405.0: TOLERANT — an unknown value reads as "auto" (a hand-edited
        # config.toml never stops a boot); the settings writer refuses it in
        # words first (an enum's options).
        from ..harness.code_editor import clean_setting

        return clean_setting(v)

    @field_validator("readable_folders")
    @classmethod
    def _clean_readable_folders(cls, v: list[str]) -> list[str]:
        # v1.356.0 (G81): one folder per entry, blanks dropped, a repeat kept
        # once (case-blind on Windows), at most fs_policy's cap. Whether each
        # folder EXISTS is the writer's check at save time, never here — a
        # load must not depend on a drive being plugged in.
        from .fs_policy import MAX_READABLE_FOLDERS

        out: list[str] = []
        seen: set[str] = set()
        for raw in v:
            s = str(raw).strip()
            if not s:
                continue
            k = os.path.normcase(os.path.normpath(s))
            if k in seen:
                continue
            seen.add(k)
            out.append(s)
        if len(out) > MAX_READABLE_FOLDERS:
            raise ValueError(f"at most {MAX_READABLE_FOLDERS} folders")
        return out

    @field_validator("nightly_test_folders", mode="before")
    @classmethod
    def _clean_nightly_test_folders(cls, v: Any) -> list[str]:
        # 28-c: one folder per entry, blanks dropped, a folder kept once by
        # the coding record's own key (``harness/replay_folders.clean``).
        from ..harness_bench.replay_folders import clean

        return clean(v)

    @field_validator("account_groups")
    @classmethod
    def _clean_account_groups(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        # v1.393.0: TOLERANT — a hand-edited config.toml never stops a boot.
        # Names trimmed (a blank or over-long one dropped), ids trimmed and
        # kept once, an id already in an earlier group dropped (one group per
        # account), an empty group dropped. The writer refuses those shapes
        # in words before they are saved (``settings.schema``'s check).
        out: dict[str, list[str]] = {}
        seen: set[str] = set()
        for raw_name, raw_ids in v.items():
            name = " ".join(str(raw_name).split())
            if not name or len(name) > ACCOUNT_GROUP_NAME_MAX:
                continue
            ids: list[str] = []
            for raw in raw_ids:
                pid = str(raw).strip()
                if pid and pid not in seen:
                    seen.add(pid)
                    ids.append(pid)
            if ids:
                out[name] = ids
        return out

    @field_validator("night_window_start", "night_window_end", mode="before")
    @classmethod
    def _clean_night_time(cls, v: Any, info: Any) -> str:
        # v1.398.0: TOLERANT — "7:00", " 23:00 " read as "07:00" / "23:00";
        # anything that is not a time of day reads as the field's default
        # (a load never fails over it; the writer refuses it in words first).
        from ..harness.night_window import clean_time

        default = "23:00" if info.field_name == "night_window_start" else "07:00"
        return clean_time(v) or default

    @field_validator("quiet_hours_start", "quiet_hours_end", mode="before")
    @classmethod
    def _clean_quiet_hours_time(cls, v: Any, info: Any) -> str:
        # v1.807.0: TOLERANT like _clean_night_time — a hand-edited config.toml
        # never stops a boot; the settings writer refuses invalid times first.
        from ..harness.night_window import clean_time

        default = "22:00" if info.field_name == "quiet_hours_start" else "07:00"
        return clean_time(v) or default

    @field_validator("update_channel", mode="before")
    @classmethod
    def _clean_update_channel(cls, v: Any) -> str:
        # v1.405.0: TOLERANT, and the same reading of ONE value as the desktop
        # shell's (desktop/main.js updateChannelSetting): " Stable " is
        # stable; anything that is not stable is fresh — a hand edit never
        # stops a boot. WHICH file: this value is layered like every field
        # (~/.ironjarvis/config.toml under the state home's config.toml), and
        # the shell's readUpdateChannel reads those same two files in that
        # order. What can still differ: a home config.toml so torn that
        # _read_toml drops the whole file (the shell still finds the line), and
        # a hand edit of a file while the daemon runs (the shell reads the
        # files at each check; the daemon reads them when it starts). The
        # settings writer refuses any other value in words first (the schema
        # row is an enum).
        return "stable" if str(v or "").strip().lower() == "stable" else "fresh"

    @field_validator("start_with_windows", "keep_running_in_background", mode="before")
    @classmethod
    def _clean_desktop_switch(cls, v: Any) -> "bool | None":
        # v1.438.0: TOLERANT like update_channel — a hand edit never stops a
        # boot. Only a real true/false is a choice; anything else is "not
        # chosen here", the desktop shell's own reading (desktopSwitchSetting).
        return v if isinstance(v, bool) else None

    @field_validator("talk_shortcut", mode="before")
    @classmethod
    def _clean_talk_shortcut(cls, v: Any) -> "str | None":
        # 37-b: TOLERANT like the desktop switches — a hand edit never stops a
        # boot, and never names a key the user did not pick: anything but
        # "off" or one of the offered keys reads as "never answered", which
        # registers nothing (desktop/main.js ``talkKeySetting`` reads the same).
        if not isinstance(v, str):
            return None
        s = v.strip().lower()
        return s if s in TALK_KEY_CHOICES else None

    @field_validator("talk_hold", "wake_word", mode="before")
    @classmethod
    def _clean_voice_switch(cls, v: Any) -> bool:
        # 37-c: TOLERANT, and the desktop shell's own reading
        # (``desktopSwitchSetting``): only a real ``true`` is on. A hand edit
        # ("yes", 1) never turns on a keyboard hook or a microphone the shell
        # would not turn on, and never stops a boot.
        return v is True

    @field_validator("reply_pictures", mode="before")
    @classmethod
    def _clean_reply_pictures(cls, v: Any) -> "bool | None":
        # R2.15: tolerant — a hand edit never stops a boot; only a real
        # true/false is a choice, anything else is "never chosen" (off).
        return v if isinstance(v, bool) else None

    @field_validator("double_check", mode="before")
    @classmethod
    def _clean_double_check(cls, v: Any) -> "str | None":
        # 5b: a hand edit never stops a boot, and never names a model or an
        # account the owner did not say yes to in a shape the app can use:
        # anything but "not answered" or a whole choice reads as no.
        if v is None:
            return None
        text = " ".join(str(v).split()) if isinstance(v, str) else ""
        parts = text.split("|")
        if len(parts) == 3 and all(p.strip() for p in parts) and len(text) <= 400:
            return "|".join(p.strip() for p in parts)
        return ""

    @field_validator("work_recaps_runs", mode="before")
    @classmethod
    def _clean_work_recaps_runs(cls, v: Any) -> "bool | None":
        # 14-b: only a real true/false is an answer; anything else is "not
        # answered yet" (the offer shows, and nothing is sent for a run).
        return v if isinstance(v, bool) else None

    @field_validator("night_review", mode="before")
    @classmethod
    def _clean_night_review(cls, v: Any) -> "bool | None":
        # 17-a: a hand edit never stops a boot. Only a real true/false is an
        # answer; anything else is "not answered yet" (the offer shows, and
        # nothing is spent).
        return v if isinstance(v, bool) else None

    @field_validator("notice_mail", "notice_calendar", mode="before")
    @classmethod
    def _clean_notice_outside(cls, v: Any) -> "bool | None":
        # 03-c: only a real true/false is an answer; anything else is "not
        # answered yet" (off; the offer shows).
        return v if isinstance(v, bool) else None

    @field_validator("notice_max_per_day", mode="before")
    @classmethod
    def _clean_notice_max_per_day(cls, v: Any) -> int:
        # 03-a: bounded 0 to 10; anything that is not a whole number is the
        # default (3). The settings writer refuses a value out of range in
        # words first (the schema row's check).
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return 3
        return max(0, min(10, int(v)))

    @field_validator("taught_model", mode="before")
    @classmethod
    def _clean_taught_model(cls, v: Any) -> str:
        # Release D3: tolerant; anything that is not "provider:model" is unset.
        text = str(v or "").strip()
        provider, sep, model = text.partition(":")
        return f"{provider.strip().lower()}:{model.strip()}" if sep and provider.strip() and model.strip() else ""

    @field_validator("night_review_requests", mode="before")
    @classmethod
    def _clean_night_review_requests(cls, v: Any) -> int:
        # 17-a: bounded 1 to 20; anything that is not a whole number is the
        # default (6). The settings writer refuses a value out of range in
        # words first (the schema row's check).
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return 6
        return max(1, min(20, int(v)))
    @field_validator("memory_used_popup", mode="before")
    @classmethod
    def _clean_memory_used_popup(cls, v: Any) -> str:
        # Next leaps 15-a: tolerant — a hand edit never stops a boot; only
        # "press" turns the pop-up off by itself, anything else is the default.
        return "press" if str(v or "").strip().lower() == "press" else "auto"

    @field_validator("browsing_preferences")
    @classmethod
    def _valid_browsing_preferences(cls, v: str) -> str:
        # v1.454.0: a hand-edited config.toml can hold anything. Loading never
        # refuses (a refusal here would stop the app starting); a value past the
        # cap is kept cut to it. Saving one is refused in words before it gets
        # here (settings/schema.py `_browsing_preferences_text`).
        return str(v or "")[:BROWSING_PREFERENCES_MAX]

    @field_validator("browser_access", "jarvis_browser_access")
    @classmethod
    def _valid_browser_access(cls, v: str) -> str:
        # Reject a bad /settings value (400) rather than persist it. The silent
        # failure this catches is a typo like "readonly" landing in config.toml:
        # every access check compares against the three spellings below, so an
        # unknown value would read as "not interactive" in one place and "not
        # off" in another — a capability half on, with nothing saying so.
        # validate_assignment=True applies this on PUT /settings too.
        if v not in ("off", "read_only", "interactive"):
            raise ValueError("browser_access must be off | read_only | interactive")
        return v

    @property
    def db_path(self) -> Path:
        return self.home / "ironjarvis.db"

    @property
    def workspaces_dir(self) -> Path:
        return self.home / "workspaces"

    @property
    def chat_files_dir(self) -> Path:
        """Where no-project conversations get their folders (v1.244.0):
        ``chat_files_root`` when set, else ``<Documents>\\Iron Jarvis``."""
        raw = (self.chat_files_root or "").strip()
        if raw:
            return Path(raw).expanduser()
        from .userdirs import documents_dir

        return documents_dir() / "Iron Jarvis"

    @property
    def browser_dir(self) -> Path:
        return self.home / "browser"

    @property
    def memory_dir(self) -> Path:
        return self.home / "memory"

    @property
    def artifacts_dir(self) -> Path:
        return self.home / "artifacts"

    @property
    def codelab_dir(self) -> Path:
        """Durable working directory for saved code artifacts (v1.95.0). Each
        artifact re-runs in ``codelab/<id>/`` — a script's output files persist
        between runs instead of dying with the session workspace it was born in."""
        return self.home / "codelab"

    def ensure_dirs(self) -> None:
        for d in (
            self.home,
            self.workspaces_dir,
            self.browser_dir,
            self.memory_dir,
            self.artifacts_dir,
            self.codelab_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _read_toml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        with path.open("rb") as fh:
            return tomllib.load(fh)
    except (tomllib.TOMLDecodeError, OSError) as exc:
        # A torn/corrupt config (e.g. a crash mid-write) must NOT abort boot —
        # fall back to defaults loudly so the daemon still starts and can be fixed
        # from within the app, instead of being wedged before it can self-correct.
        _log.error("ignoring unreadable config %s: %s", path, exc)
        return {}


def atomic_write_toml(path: Path, doc: dict[str, Any]) -> None:
    """Write ``doc`` to ``path`` crash-safely: dump to a UNIQUE sibling temp then
    ``os.replace`` (atomic on the same filesystem). A power loss mid-write leaves
    either the old file or the new one — never a truncated config that bricks boot.
    A unique temp name (not a fixed ``.tmp``) means two concurrent writers can't
    clobber each other's temp or fail os.replace. ``None`` values are dropped."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            tomli_w.dump({k: v for k, v in doc.items() if v is not None}, fh)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class ConfigUnreadableError(OSError):
    """``config.toml`` exists but could not be read or understood, so a save
    was REFUSED rather than written over it (the message is plain words)."""


#: A settings save re-reads ``config.toml`` this many times before refusing:
#: antivirus and the search indexer hold a just-written file for a moment.
_PERSIST_READ_ATTEMPTS = 5
_PERSIST_READ_PAUSE_S = 0.2


def _keep_corrupt_copy(path: Path, raw: bytes) -> Path | None:
    """Copy a config that cannot be parsed beside it, once per content."""
    import hashlib

    bak = path.with_name(
        f"{path.name}.unreadable-{hashlib.sha1(raw).hexdigest()[:8]}.bak"
    )
    try:
        if not bak.exists():
            bak.write_bytes(raw)
        return bak
    except OSError as exc:
        _log.error("could not keep a copy of the unreadable config %s: %s", path, exc)
        return None


def _read_toml_for_update(path: Path, sleep: Callable[[float], None]) -> dict[str, Any]:
    """The base a save merges onto (v1.499.3). Unlike boot's tolerant
    :func:`_read_toml`, an EXISTING file that cannot be read or parsed is
    never treated as empty: one sharing violation from antivirus during a
    settings save used to rewrite config.toml with only the new keys, erasing
    Local only, the phone channels and every app. Retries briefly, then
    raises :class:`ConfigUnreadableError`; a file that does not parse is
    copied to a ``.bak`` first."""
    if not path.exists():
        return {}
    last: Exception | None = None
    raw = b""
    for attempt in range(_PERSIST_READ_ATTEMPTS):
        if attempt:
            sleep(_PERSIST_READ_PAUSE_S)
        try:
            with path.open("rb") as fh:
                raw = fh.read()
            return tomllib.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            last = exc
    if isinstance(last, OSError):
        _log.error("config %s could not be read for a save: %s", path, last)
        raise ConfigUnreadableError(
            f"The settings were not saved: the settings file {path} could not be "
            "read (another program may be holding it). Nothing was changed; "
            "try again in a moment."
        ) from last
    bak = _keep_corrupt_copy(path, raw)
    _log.error("config %s is not valid TOML; a save was refused: %s", path, last)
    kept = f" A copy was kept at {bak}." if bak is not None else ""
    raise ConfigUnreadableError(
        f"The settings were not saved: the settings file {path} is damaged and "
        f"could not be understood, so it was left as it is.{kept}"
    ) from last


def persist_config_values(
    home: str | Path,
    values: dict[str, Any],
    *,
    _sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Merge ``values`` into ``<home>/config.toml`` atomically AND concurrency-safely.

    The whole read-merge-write is held under a process lock so two overlapping
    persisters (e.g. a settings save racing the kill-switch persist) can't read the
    same base and drop one another's keys — without it, a lost kill-switch write
    would silently re-enable autonomy on the next boot. An existing file that
    cannot be read or parsed raises :class:`ConfigUnreadableError` and is left
    untouched (never merged onto an empty base). ``_sleep`` is the retry pause,
    injected by tests."""
    path = Path(home) / "config.toml"
    with _CONFIG_WRITE_LOCK:
        doc = _read_toml_for_update(path, _sleep)
        doc.update(values)
        atomic_write_toml(path, doc)


#: A config KEY whose name matches one of these fragments is treated as carrying
#: a plaintext credential and is NEVER snapshotted into the undo journal (that
#: would spill a secret into the DB + backups, defeating the encrypted vault).
#: None of the current settings keys carry secrets — credentials live in the
#: Fernet vault — but this fails safe if one is ever added.
_SECRET_KEY_FRAGMENTS = ("key", "secret", "token", "password", "passwd", "credential")


def is_secret_config_key(key: str) -> bool:
    """True when ``key`` looks like it holds a plaintext secret (see above)."""
    k = key.lower()
    return any(frag in k for frag in _SECRET_KEY_FRAGMENTS)


def capture_config_undo(cfg: "Config", keys: list[str]) -> dict[str, Any]:
    """Snapshot the PRIOR values of ``keys`` for a settings-change undo (TX-01).

    Returns a ``setting_restore`` descriptor: ``prior`` maps each SAFE key to its
    value before the change, and ``skipped`` lists secret-looking keys that were
    deliberately NOT captured (so a credential never lands in the undo journal in
    plaintext). Reverting applies :func:`restore_config_values` to ``prior``."""
    prior: dict[str, Any] = {}
    skipped: list[str] = []
    for key in keys:
        if is_secret_config_key(key):
            skipped.append(key)
            continue
        prior[key] = getattr(cfg, key, None)
    return {"kind": "setting_restore", "prior": prior, "skipped": skipped}


def restore_config_values(cfg: "Config", prior: dict[str, Any]) -> list[str]:
    """Re-apply prior config values (the inverse of a settings change) to the live
    ``cfg`` AND persist them, so the restore survives a restart. Returns the keys
    restored. A single invalid value is skipped rather than aborting the whole
    revert (validate_assignment would raise on assignment)."""
    updated: list[str] = []
    for key, value in prior.items():
        try:
            setattr(cfg, key, value)
        except Exception:  # noqa: BLE001 — pydantic validation on assignment
            continue
        updated.append(key)
    if updated:
        persist_config_values(cfg.home, {k: getattr(cfg, k, None) for k in updated})
    return updated


def global_config_path() -> Path:
    return Path.home() / ".ironjarvis" / "config.toml"


def resolve_home(project_root: str | Path) -> Path:
    """The state home (DB, secrets, memory, sessions, schedules, workspaces).

    ``IRONJARVIS_HOME`` (when set) DECOUPLES all persistent state from the
    per-invocation project directory, so ONE Iron Jarvis brain — one vault of
    provider logins/keys, one memory, one session history — serves EVERY project
    the owner works in (the "daily driver for all projects" model). Unset (the
    default) keeps the per-project ``<project_root>/.ironjarvis`` home, so existing
    behavior is unchanged and each project stays fully isolated."""
    override = os.environ.get("IRONJARVIS_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return Path(project_root).resolve() / ".ironjarvis"


def load_config(project_root: str | Path) -> Config:
    """Load merged config for a project root.

    v1.356.0 (G81): the config returned is the one the file policy reads the
    "Folders Jarvis may read" setting from (``fs_policy.use_config``) — this
    is the one place every platform's config is made (``build_platform`` for
    the daemon and every CLI door), and the settings writer changes this same
    object in place, so a saved change limits the very next read."""
    cfg = _load_config(project_root)
    try:
        from .fs_policy import use_config

        use_config(cfg)
    except Exception:  # noqa: BLE001 — the policy binding must never stop a boot
        _log.warning("could not bind the readable-folders setting", exc_info=True)
    return cfg


def _load_config(project_root: str | Path) -> Config:
    """The merge behind :func:`load_config` (unchanged since before v1.356.0)."""
    root = Path(project_root).resolve()
    home = resolve_home(root)

    layered: dict[str, Any] = {}
    layered = _deep_merge(layered, _read_toml(global_config_path()))
    layered = _deep_merge(layered, _read_toml(home / "config.toml"))

    # Merge nested dicts onto code defaults so a partial config file does not
    # wipe out unspecified permission/sandbox keys.
    permissions = _deep_merge(default_permissions(), layered.pop("permissions", {}))
    sandbox = _deep_merge(default_sandbox_policy(), layered.pop("sandbox", {}))

    overrides = {k: v for k, v in layered.items() if k in Config.model_fields}
    try:
        return Config(
            project_root=root, home=home, permissions=permissions, sandbox=sandbox, **overrides
        )
    except ValidationError as exc:
        # Self-heal a hand-edited config.toml with a WRONG-TYPED value (e.g. a
        # quoted number) the same way the DB self-heals a corrupt file: drop just
        # the offending keys (fall back to their defaults) and retry, so a single
        # typo in the primary user-edited file never bricks boot. Torn/unreadable
        # TOML is already handled by _read_toml.
        bad = {str(e["loc"][0]) for e in exc.errors() if e.get("loc")}
        for key in bad:
            overrides.pop(key, None)
            _log.error("ignoring invalid config value for %r — using its default", key)
        if "permissions" in bad:
            permissions = default_permissions()
        if "sandbox" in bad:
            sandbox = default_sandbox_policy()
        try:
            return Config(
                project_root=root, home=home, permissions=permissions, sandbox=sandbox, **overrides
            )
        except ValidationError:
            _log.error("config.toml has multiple invalid values — falling back to all defaults")
            return Config(project_root=root, home=home)


def write_default_config(project_root: str | Path) -> Path:
    """Write a starter project config file; returns its path."""
    root = Path(project_root).resolve()
    home = root / ".ironjarvis"
    home.mkdir(parents=True, exist_ok=True)
    path = home / "config.toml"
    if not path.exists():
        doc = {
            "default_provider": "mock",
            "default_model": "claude-opus-4-8",
            "max_agent_steps": 12,
            "permissions": default_permissions(),
            "sandbox": default_sandbox_policy(),
        }
        with path.open("wb") as fh:
            tomli_w.dump(doc, fh)
    return path
