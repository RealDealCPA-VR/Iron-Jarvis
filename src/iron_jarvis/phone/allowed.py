"""What a paired phone may not do here, in words (next leaps 11-a).

Two lists decide every request the phone's door hands to the daemon:

* :data:`REFUSED`: the routes the phone is refused, each with its words and
  the PC page that does it. Secrets and keys, Terminals and every terminal
  socket, adding or removing destinations, apps, model servers, accounts,
  paired computers and phones, backup restore, app updates and quitting, the
  computer-use cards and the Jarvis browser's standing allows, the doors
  that belong to other computers and services, and every route that lets
  another computer, app or service in (it mints or rotates a key: the task
  door, another app's connector) or sends a key or data to a new place (a
  webhook, a model server probe, a typed key, the calendar's private link).
  Body-dependent refusals live where the body is read, each reading
  :func:`phone.context.from_phone`: the ``lan_access`` / ``phone_access`` /
  ``phone_port`` settings and every setting that sets where data goes
  (``SettingDef.destination``, ``settings/writer``), turning Emergency stop
  off (``routes/autonomy``), turning a chat's Local only off
  (``routes/build`` and ``chat_local_only``), letting another app hand Jarvis
  tasks (``routes/work_map``; turning it off is allowed), and a card that
  always asks (``routes/chat``, ``hosted/service.answer`` and the registry's
  ``ChatApprovals.resolve``: :func:`card_waits`, next leaps 11-b).
* The route census (:mod:`phone.census`): every route the phone MAY use. A
  route that is in neither list is refused ("This is not on the phone yet"),
  so a route added later is unreachable from the phone until it is classed;
  ``tests/test_leap11a_phone_refusals.py`` fails until it is.

The pages work the same way: :data:`PHONE_PAGES` are the pages checked at
390 px; any other page answers "Open this on your PC".

What a TURN from the phone may run (:data:`PHONE_HELD_TOOLS`, read by the
tool registry and ``mode_for``) and what an UNDO pressed on the phone may put
back (:func:`undo_refusal`, read by ``routes/undo.perform_undo``) are classed
below, each with its census in ``tests/test_leap11a_phone_held.py``.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import posixpath
import re
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

#: The pages a phone may open (checked at 390 px). Anything else answers
#: "Open this on your PC". Next leaps 11-b: ``/chat``'s coding view
#: (``?view=code``: the coding sessions, a night's results, a branch's changed
#: files) is checked at 375 px and opens on the phone too.
PHONE_PAGES: frozenset[str] = frozenset({"/", "/chat"})
#: The query values that make one of those pages a page not checked yet
#: (none since 11-b; kept so a view added later can wait for its check).
NOT_YET_VIEWS: frozenset[str] = frozenset()

ON_YOUR_PC = "Open this on your PC"
CODE = "phone_refused"
NOT_YET = "This is not on your phone yet. Open this on your PC."

WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})
ANY = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "WS"})


@dataclass(frozen=True)
class Refusal:
    """One class of routes the phone may not use."""

    key: str
    methods: frozenset[str]
    pattern: "re.Pattern[str]"
    words: str
    href: str


def _r(key: str, methods: frozenset[str] | set[str], pattern: str, words: str, href: str) -> Refusal:
    return Refusal(key, frozenset(methods), re.compile(pattern), words, href)


_CONNECTIONS = "/settings?section=connections"
#: 24-b: the words a merge pressed on the board on a paired phone is refused in.
BOARD_MERGE_ON_PC = (
    "A branch is merged from the Board on your PC, where its whole merge card is shown, so nothing was "
    "merged. Open this on your PC: Agent runs › Board."
)
_SEALED_ROOM_WORDS = (
    "A coding session's sealed room is turned on and off on your PC. Open this on your PC: Chat › Code."
)
#: 29-d: the phone's refusal of the sealed room's setup (Windows).
SEALED_ROOM_SETUP_ON_PC = (
    "The sealed room is set up on your PC, where its card says what is downloaded. Open this on your PC: "
    "Settings › Agents & automation › Night shift."
)
_SECRETS = (
    "Secrets and keys are typed on your PC only, on its secure card. Open this on your PC: "
    "Settings › Connections."
)

#: The phone's refusal of anything about Build terminals: the routes below,
#: and chat's ``coding_reply_check`` asked about a terminal (22-d).
TERMINALS_PC_ONLY = "Terminals open on your PC only. Open this on your PC: Build."

#: Matched against the route's TEMPLATE (``/comm/channels/{name}``), never a
#: path the phone typed. First match wins.
REFUSED: tuple[Refusal, ...] = (
    _r("secrets", ANY, r"^/secrets(/|$)", _SECRETS, _CONNECTIONS),
    _r("secrets", {"POST"}, r"^/config/secret$", _SECRETS, _CONNECTIONS),
    _r("secrets", {"POST"}, r"^/connections/\{provider\}/key$", _SECRETS, _CONNECTIONS),
    _r("terminals", ANY, r"^/terminals(/|$)", TERMINALS_PC_ONLY, "/terminals"),
    _r("terminals", {"POST"}, r"^/build/app/terminals/\{tid\}/adopt$", TERMINALS_PC_ONLY, "/terminals"),
    _r("terminals", {"POST"}, r"^/build/app/from-terminal/\{pane_id\}$", TERMINALS_PC_ONLY, "/terminals"),
    # C10-C8: prevent paired phones from executing unsandboxed host code,
    # spawning PTY terminals/studios, registering persistent custom host tools,
    # or reading/opening arbitrary host files directly.
    _r("terminals", {"POST"}, r"^/build/app/sessions/\{sid\}/open-terminal$", TERMINALS_PC_ONLY, "/terminals"),
    _r("terminals", ANY, r"^/creative/studio(/|$)", TERMINALS_PC_ONLY, "/terminals"),
    _r(
        "terminals",
        WRITES,
        r"^/code-artifacts(/.*)?$",
        "Code artifacts run and change on your PC only. Open this on your PC: Build.",
        "/terminals",
    ),
    _r(
        "apps",
        WRITES,
        r"^/tools/custom(/.*)?$",
        "Custom tools are created and removed on your PC only. Open this on your PC: Apps.",
        "/plugins",
    ),
    _r(
        "programs",
        ANY,
        r"^/documents/(file|read|open|lines|blocks|sheet|preview|page-image|siblings)$",
        "Local files are opened and read directly on your PC only. Open this on your PC: Documents.",
        "/documents",
    ),
    # C15-C1: close paired-phone census drift across remaining direct host
    # document reads/scans, host file search & directory browsing, before/after
    # file diffs, model downloads, diagnostics repair, and PC browser
    # precheck/recordings/live screen views (keeping Leap 11-b day-gated
    # FRESH_ROUTES `/build/merge` and `/build/night/.../land|undo` in ALLOWED).
    _r(
        "programs",
        ANY,
        r"^/documents/(chart|enhance|batch/preview|redact/scan|recording/\{recording_id\}/lines|versions/\{version_id\}/(blocks|chart|lines|sheet))$",
        "Local files are opened and read directly on your PC only. Open this on your PC: Documents.",
        "/documents",
    ),
    _r(
        "programs",
        {"GET"},
        r"^/filesearch(/drives)?$",
        "Local files and drives are searched directly on your PC only. Open this on your PC: Documents.",
        "/documents",
    ),
    _r(
        "programs",
        {"GET"},
        r"^/fs/(drives|files|home|list)$",
        "Local folders and drives are browsed on your PC only. Open this on your PC: Documents.",
        "/documents",
    ),
    _r(
        "programs",
        {"GET"},
        r"^/changes/\{action_id\}/before-after$",
        "Before-and-after file details are read on your PC only. Open this on your PC: Settings.",
        "/settings",
    ),
    _r(
        "programs",
        {"POST"},
        r"^/browser/jarvis/precheck$",
        "A recorded task in the Jarvis browser is checked on your PC, where its window opens. Open this on your PC: Schedules.",
        "/schedules",
    ),
    _r(
        "programs",
        {"GET"},
        r"^/(browser/jarvis/view|computeruse/(screen|approvals|runs/\{run_id\})|build/sessions/\{thread_id\}/browser(/shot)?)$",
        "Live browser screens are viewed on your PC only. Open this on your PC: Browser.",
        "/settings?section=connections-browser",
    ),
    _r(
        "programs",
        {"POST"},
        r"^/problem-reports/\{fp\}/send$",
        "Problem reports are sent from your PC only. Open this on your PC: Settings.",
        "/settings",
    ),
    _r(
        "programs",
        {"GET"},
        r"^/browser/downloads$",
        "Browser downloads and local file paths are viewed on your PC only. Open this on your PC: Browser.",
        "/settings?section=connections-browser",
    ),
    _r(
        "programs",
        {"POST"},
        r"^/worktrees/prune$",
        "Local git worktrees are cleaned up on your PC only. Open this on your PC: Build.",
        "/terminals",
    ),
    _r(
        "programs",
        WRITES,
        r"^/editor/open$",
        "Files are opened in your editor on your PC only. Open this on your PC: Build.",
        "/terminals",
    ),
    # v1.798.0: Pi's models.json / settings.json hold provider URLs, API keys
    # and local-engine settings — configured on the PC only.
    _r(
        "secrets",
        ANY,
        r"^/build/app/pi(/|$)",
        "Pi's providers, API keys and settings are configured on your PC only. Open this on your PC: Build.",
        "/terminals?view=code",
    ),
    _r("destinations", {"POST"}, r"^/comm/channels$",
       "Destinations are added on your PC. Open this on your PC: Settings › Connections.", _CONNECTIONS),
    _r("destinations", {"DELETE"}, r"^/comm/channels/\{name\}$",
       "Destinations are removed on your PC. Open this on your PC: Settings › Connections.", _CONNECTIONS),
    _r("destinations", {"POST"}, r"^/comm/telegram/detect-chat$",
       "Destinations are set up on your PC. Open this on your PC: Settings › Connections.", _CONNECTIONS),
    _r("apps", WRITES, r"^/mcp/(servers(/\{name\}(/(policy|sign-in|reload|test|tools/\{tool\}/trust))?)?|settings|import/(apply|preview))$",
       "Apps are added, changed and removed on your PC. Open this on your PC: Apps.", "/connections"),
    _r("apps", {"GET"}, r"^/mcp/import/sources$",
       "Apps are imported on your PC. Open this on your PC: Apps.", "/connections"),
    _r("apps", {"POST"}, r"^/build/app/sessions/\{sid\}/(mcp-reload|mcp/\{server\})$",
       "Session apps are changed and reloaded on your PC. Open this on your PC: Build.", "/terminals?view=code"),
    _r("apps", {"GET"}, r"^/mcp/servers/\{name\}/sign-in$",
       "Signing in to an app happens on your PC. Open this on your PC: Apps.", "/connections"),
    # 45-b: a search sends the typed words to the public list of extensions,
    # from the Directory on the PC (where its results are added).
    _r("apps", {"GET"}, r"^/mcp/public-search$",
       "The public list of extensions is searched on your PC. Open this on your PC: Directory.",
       "/settings?section=connections-apps"),
    _r("apps", ANY, r"^/mcp$",
       "Other apps reach Iron Jarvis on your PC only.", "/connections"),
    _r("apps", ANY, r"^/mcpserver(/|$)",
       "Local tool keys are managed on your PC only. Open this on your PC: Apps.", "/plugins"),
    _r("apps", WRITES, r"^/connectors/\{connector_id\}(/connect)?$",
       "Apps are connected and removed on your PC. Open this on your PC: Apps.", "/connections"),
    _r("apps", WRITES, r"^/integrations(/\{iid\}/(enable|configure))?$",
       "Apps are connected and changed on your PC. Open this on your PC: Apps.", "/connections"),
    _r("model_servers", WRITES, r"^/fleet/nodes(/\{node_id\})?$",
       "Model servers are added, changed and removed on your PC. Open this on your PC: Model servers.", "/fleet"),
    _r("model_servers", {"POST"}, r"^/connections/local-servers/\{key\}/connect$",
       "Model servers are added on your PC. Open this on your PC: Model servers.", "/fleet"),
    _r("accounts", WRITES, r"^/iron-proxy/(enable|disable|accounts(/.*)?)$",
       "Accounts are added, signed in and removed on your PC. Open this on your PC: Settings › Connections.",
       _CONNECTIONS),
    _r("accounts", WRITES, r"^/build/accounts(/.*)?$",
       "Accounts are changed on your PC. Open this on your PC: Settings › Connections.", _CONNECTIONS),
    _r("accounts", {"DELETE"}, r"^/connections/\{provider\}$",
       "Accounts are removed on your PC. Open this on your PC: Settings › Connections.", _CONNECTIONS),
    _r("accounts", ANY, r"^/oauth(/|$)",
       "Signing in to an account happens on your PC. Open this on your PC: Settings › Connections.",
       _CONNECTIONS),
    _r("accounts", WRITES, r"^/agents/remote(/\{name\}(/inbound(/(enable|disable))?)?)?$",
       "Remote agents are added, changed and removed on your PC. Open this on your PC: Agents.", "/agents"),
    # C21-C15: running/testing remote agents stays on the PC alongside add/edit/remove.
    _r("accounts", {"POST"}, r"^/agents/remote/\{name\}/(run|test)$",
       "Remote agents are tested and run on your PC. Open this on your PC: Agents.", "/agents"),
    # C13-C1: close paired-phone census drift across LTM sources (stdio MCP RCE
    # + vault write), night sealed room disable, standing goal grants, remote
    # GitHub skill installs, host file write/copy/read/open/mkdir, external CLI
    # overwrite, and default-provider / fleet coding route redirection.
    _r("accounts", WRITES, r"^/ltm/sources(/.*)?$",
       "Memory bases are added, changed and removed on your PC. Open this on your PC: Memory.", "/memory"),
    _r("accounts", {"POST"}, r"^/ltm/ingest-document$",
       "Documents are added to memory bases on your PC. Open this on your PC: Memory.", "/memory"),
    _r("accounts", WRITES, r"^/connections/\{provider\}/default$",
       "The default AI service is changed on your PC. Open this on your PC: Settings › Connections.", _CONNECTIONS),
    _r("accounts", {"POST"}, r"^/onboarding/use-model$",
       "The default AI service is changed on your PC. Open this on your PC: Settings › Connections.", _CONNECTIONS),
    _r("model_servers", WRITES, r"^/fleet/code-route$",
       "Coding model routing is changed on your PC. Open this on your PC: Model servers.", "/fleet"),
    _r("sealed_room", WRITES, r"^/build/night/room$",
       "The night shift's sealed room is changed on your PC. Open this on your PC: Settings › Agents & automation › Night shift.",
       "/settings?focus=night_sealed"),
    _r("cards", WRITES, r"^/goals/\{goal_id\}/grants$",
       "Standing permissions for a goal are changed on your PC. Open this on your PC: Goals.", "/goals"),
    _r("apps", WRITES, r"^/templates/skill-bundles/github/(load|preview)$",
       "Remote skill bundles are previewed and installed on your PC. Open this on your PC: Skills.", "/skills"),
    # C21-C15: close paired-phone census drift across skill-bundle load/remove,
    # capability/skill proposal approval, and bulk audit/session export.
    _r("apps", {"POST"}, r"^/templates/skill-bundles/\{bundle_id\}/(load|remove)$",
       "Skill bundles are installed and removed on your PC. Open this on your PC: Skills.", "/skills"),
    _r("apps", {"POST"}, r"^/(capability|skills)/proposals/\{proposal_id\}/approve$",
       "Capability and skill proposals are approved on your PC. Open this on your PC: Skills.", "/skills"),
    # C22-C15: close paired-phone census drift across MCP elicitation/sampling,
    # skill own-model promotion, build session check commands, and fleet VRAM
    # load/unload & network detect/verify probes.
    _r("apps", {"POST"}, r"^/chat/mcp/(elicitations|sampling)/\{ask_id\}$",
       "App prompts and model requests are answered on your PC. Open this on your PC: Apps.", "/connections"),
    _r("apps", {"POST"}, r"^/skills/proposals/\{proposal_id\}/own-model/accept$",
       "Skill proposals are accepted on your PC. Open this on your PC: Skills.", "/skills"),
    _r("programs", {"POST"}, r"^/build/app/sessions/\{sid\}/checks$",
       "Session check commands are set and run on your PC only. Open this on your PC: Build.", "/terminals?view=code"),
    _r("model_servers", {"POST"}, r"^/fleet/(nodes/\{node_id\}/(models/(load|unload)|detect|verify)|verify-all)$",
       "Model servers are loaded, unloaded and checked on your PC. Open this on your PC: Model servers.", "/fleet"),
    _r("programs", {"GET"}, r"^/(audit|sessions/\{session_id\})/export$",
       "Audit and session exports are downloaded on your PC only. Open this on your PC: Settings.", "/settings"),
    # C18-C3: close paired-phone census drift across public CDN publish, host
    # background downloads/deletes, file watchers, live Excel control, memory
    # profile mutations, self-fix queueing/keeping, and PC browser disconnect.
    _r("programs", {"POST"}, r"^/creative/publish$",
       "Local files are published from your PC only. Open this on your PC: Creative.", "/creative"),
    _r("programs", {"POST"}, r"^/backgrounds/\{bg_id\}/download$",
       "Backgrounds are downloaded and removed on your PC only. Open this on your PC: Settings.", "/settings"),
    _r("programs", {"DELETE"}, r"^/backgrounds/\{bg_id\}$",
       "Backgrounds are downloaded and removed on your PC only. Open this on your PC: Settings.", "/settings"),
    _r("programs", {"POST", "PATCH", "DELETE"}, r"^/sentinels(/poll|/\{name\})?$",
       "Watchers are created, changed, run and removed on your PC only. Open this on your PC: Rules.", "/reflex"),
    _r("programs", {"POST"}, r"^/excel/live/goto$",
       "Live Excel windows are controlled on your PC only. Open this on your PC: Documents.", "/documents"),
    _r("accounts", {"POST", "PATCH", "DELETE"}, r"^/brain/profiles(/\{profile_id\}(/(check|test-save))?)?$",
       "Memory profiles are added, changed, checked and removed on your PC. Open this on your PC: Memory.", "/memory"),
    _r("programs", {"POST"}, r"^/self-fixes/\{fix_id\}/(queue|keep)$",
       "Self-fixes are queued and kept on your PC only. Open this on your PC: Build.", "/terminals"),
    _r("programs", {"POST"}, r"^/browser/disconnect$",
       "The PC browser is disconnected on your PC only. Open this on your PC: Browser.",
       "/settings?section=connections-browser"),
    _r("programs", WRITES, r"^/agents/\{name\}/files/open$",
       "Files and folders open on your PC only. Open this on your PC: Agents.", "/agents"),
    _r("programs", WRITES, r"^/documents/(save-copy|write|redact/apply|blocks/edit|sheet/edit|batch|upload|workfolder|versions/\{version_id\}/restore|stack/\{plan_id\}/apply)$",
       "Local files are written and changed directly on your PC only. Open this on your PC: Documents.", "/documents"),
    _r("programs", WRITES, r"^/fs/mkdir$",
       "Local folders are created on your PC only. Open this on your PC: Documents.", "/documents"),
    _r("programs", {"GET"}, r"^/creative/file-by-path$",
       "Local files are opened and read directly on your PC only. Open this on your PC: Creative.", "/creative"),
    # C17-C1: close remaining paired-phone host media exfiltration, directory
    # enumeration, host folder/git probing/init, and PC browser test/close drift.
    _r("programs", ANY, r"^/creative/(studio-media|ingest|thumb|transcode|playable)$",
       "Local media files are read and processed on your PC only. Open this on your PC: Creative.", "/creative"),
    _r("programs", ANY, r"^/documents/(folder-check|places)$",
       "Local folders are checked and listed on your PC only. Open this on your PC: Documents.", "/documents"),
    _r("programs", ANY, r"^/build/git/(folder|init)$",
       "Local git repositories are inspected and initialized on your PC only. Open this on your PC: Build.", "/terminals"),
    _r("programs", {"POST"}, r"^/browser/(test|jarvis/close)$",
       "The PC browser is tested and closed on your PC only. Open this on your PC: Browser.",
       "/settings?section=connections-browser"),
    _r("programs", WRITES, r"^/profile/share(/\{cli\}/(overwrite|keep))?$",
       "External tool files on this PC are changed on your PC only. Open this on your PC: Settings.", "/settings"),
    _r("programs", {"POST"}, r"^/browser/jarvis/open$",
       "The Jarvis browser opens on your PC only. Open this on your PC: Browser.", "/settings?section=connections-browser"),
    _r("programs", {"POST"}, r"^/browser/request-host-permission$",
       "Browser site permissions are set up on your PC only. Open this on your PC: Browser.", "/settings?section=connections-browser"),
    _r("programs", {"POST"}, r"^/build/app/sessions/\{sid\}/summary/open$",
       "Session summaries open in a window on your PC only. Open this on your PC: Build.", "/terminals?view=code"),
    # Second review (11-a): a route that lets another computer, app or service
    # in (it mints or rotates a key, or opens a door) or sends a key or data
    # to a new place is set up on the PC. ``tests/test_leap11a_phone_refusals
    # .py`` R2b sends each through the door.
    _r("computers", WRITES, r"^/agents/task-door/(enable|disable)$",
       "Letting another computer send tasks here is turned on and off on your PC. Open this on your PC: "
       "Agents.", "/agents"),
    _r("apps", WRITES, r"^/work-record/other-apps/\{name\}/(connect|disconnect)$",
       "Other apps are connected and disconnected on your PC. Open this on your PC: Other tools, at the foot "
       "of the chat list.", "/chat"),
    _r("destinations", {"POST"}, r"^/webhooks$",
       "Webhooks are added on your PC. Open this on your PC: Webhooks.", "/webhooks"),
    _r("destinations", {"DELETE"}, r"^/webhooks/\{slug\}$",
       "Webhooks are removed on your PC. Open this on your PC: Webhooks.", "/webhooks"),
    _r("destinations", {"POST"}, r"^/webhooks/\{slug\}/test$",
       "Webhooks are tested on your PC. Open this on your PC: Webhooks.", "/webhooks"),
    _r("other_doors", {"POST"}, r"^/webhooks/\{slug\}$",
       "That door is for another computer or service, not for your phone.", "/settings"),
    _r("secrets", {"POST"}, r"^/connections/endpoints/models$", _SECRETS, _CONNECTIONS),
    _r("secrets", {"POST"}, r"^/triggers/calendar$",
       "Your calendar's private link is set on your PC only. Open this on your PC: Rules.", "/reflex"),
    _r("secrets", {"DELETE"}, r"^/triggers/calendar/url$",
       "Your calendar's private link is removed on your PC. Open this on your PC: Rules.", "/reflex"),
    # v1.672.0's routes: a model removed from a model server's drive (and the
    # card that asks first), which programs Jarvis may read on this PC, and
    # the desktop app's report that this PC is idle (never the phone's).
    _r("model_servers", {"POST"}, r"^/fleet/nodes/\{node_id\}/models/remove(/card)?$",
       "A model is removed from a model server on your PC. Open this on your PC: Model servers.", "/fleet"),
    _r("model_servers", WRITES, r"^/fleet/(nodes/\{node_id\}/models/download|speech-model(/(download|cancel))?)$",
       "Models are downloaded and removed on your PC. Open this on your PC: Model servers.", "/fleet"),
    _r("model_servers", WRITES, r"^/voice/speak/download(/cancel)?$",
       "Voice models are downloaded and removed on your PC. Open this on your PC: Settings › Voice.",
       "/settings?section=models"),
    _r("programs", WRITES, r"^/desktop/(programs|never)$",
       "Which programs Jarvis may read is set on your PC. Open this on your PC: Settings › Permissions.",
       "/settings?section=permissions-programs"),
    # 35-c: a saved desktop task's pre-check reads a program's window on this
    # PC, and its yes to run with nobody there is answered there too.
    _r("programs", {"POST"}, r"^/desktop/precheck$",
       "A recorded task in a program's window is checked on your PC, where its program's window is. Open this on your PC: "
       "Schedules.", "/schedules"),
    _r("cards", WRITES, r"^/desktop/replays/\{schedule\}/allow$",
       "This is answered on your PC: open Iron Jarvis there.", "/schedules"),
    _r("other_doors", {"POST"}, r"^/system/(idle|incident)$",
       "That door is for this PC's own app, not for your phone.", "/settings"),
    # H-15: the desktop app's word that its Stop button and key are up.
    _r("other_doors", {"POST"}, r"^/desktop/acting/shown$",
       "That door is for this PC's own app, not for your phone.", "/settings"),
    # 35-c: the steps a saved task's run is doing in a program's window, read
    # by the desktop app to show their Stop control.
    _r("other_doors", {"GET"}, r"^/desktop/acting/tasks$",
       "That door is for this PC's own app, not for your phone.", "/settings"),
    # 37-c: "Hey Jarvis" is this PC's microphone, streamed by the desktop app
    # itself; a phone never opens that socket (its status may be read).
    _r("other_doors", {"WS"}, r"^/voice/wake$",
       "That door is for this PC's own app, not for your phone.", "/settings"),
    _r("model_servers", {"POST"}, r"^/fleet/probe$",
       "Model servers are added on your PC. Open this on your PC: Model servers.", "/fleet"),
    _r("computers", ANY, r"^/(peers|peer)(/|$)",
       "Paired computers are added and removed on your PC. Open this on your PC: Settings › Connections › "
       "Your other computers.", "/settings?section=connections-computers"),
    _r("phones", ANY, r"^/phone(?!/sessions/)(/|$)",
       "Paired phones are added and switched off on your PC. Open this on your PC: Settings › Connections › "
       "Your phone.", "/settings?section=connections-phone"),
    _r("other_doors", ANY, r"^/(agents/task-door/task|comm/slack/events/\{name\}|browser/(ws|pair|forget|setup/.*))$",
       "That door is for another computer or service, not for your phone.", "/settings"),
    _r("restore", WRITES, r"^/maintenance/(restore|set-aside/(restore|keep))$",
       "A backup is restored on your PC. Open this on your PC: Settings › System.", "/settings?section=system"),
    _r("restore", WRITES, r"^/diagnostics/repair$",
       "Database repair and maintenance run on your PC only. Open this on your PC: Settings › System.",
       "/settings?section=system"),
    _r("restore", ANY, r"^/diagnostics/(issues(/.*)?|ui-fault)$",
       "Diagnostics and problem reports are viewed on your PC only. Open this on your PC: Settings › System.",
       "/settings?section=system"),
    _r("updates", WRITES, r"^/(update/(apply|stable-hold)|shutdown)$",
       "Updates and quitting are done on your PC. Open this on your PC: Updates.", "/updates"),
    # v1.801.0: refreshing coding tool checks/catalogs and opening a visible
    # update terminal run on the PC only.
    _r(
        "updates",
        {"POST"},
        r"^/build/app/cli-status/(refresh|\{tool_id\}/update)$",
        "Coding tool checks and updates run on your PC. Open this on your PC: Build.",
        "/terminals?view=code",
    ),
    _r("cards", WRITES, r"^/computeruse/(enable|approvals/\{approval_id\}/(approve|deny))$",
       "This card is answered on your PC: open Iron Jarvis there.", "/computeruse"),
    _r("cards", WRITES, r"^/browser/jarvis/(replays/\{schedule\}/allow|sites/\{host\})$",
       "This is answered on your PC: open Iron Jarvis there.", "/settings"),
    # 07-c review: a task is recorded in the Jarvis browser's own window, which
    # opens on the PC for the person there; never started or stopped from a
    # phone.
    _r("recorder", WRITES, r"^/browser/jarvis/record/(start|stop)$",
       "A task is recorded in the Jarvis browser on your PC, where its window opens. Open this on your PC: "
       "the Jarvis browser card on the Browser page.", "/settings?section=connections-browser"),
    _r("recorder", WRITES, r"^/browser/recordings$",
       "Recorded browser tasks are saved on your PC only. Open this on your PC: Browser.",
       "/settings?section=connections-browser"),
    # 29-b: a coding session's sealed room is turned on and off on the PC
    # (off lets the session's commands reach your files and the network).
    _r("sealed_room", WRITES, r"^/build/sessions/\{thread_id\}/sealed$", _SEALED_ROOM_WORDS, "/chat?view=code"),
    # 29-d: setting up the sealed room downloads a small Linux and puts it in
    # Windows' own Linux layer: done at the PC, after its card.
    _r("sealed_room", WRITES, r"^/build/night/room/setup$", SEALED_ROOM_SETUP_ON_PC, "/settings?focus=night_sealed"),
    # 24-b (D-25.2, "May you land from your phone? No"): a branch is merged
    # from the board on the PC, where its merge card is shown in full. The
    # phone may LOOK (the board, the merge card, what Queued would do).
    _r("board_merge", WRITES, r"^/board/coding/merge$", BOARD_MERGE_ON_PC, "/sessions?view=board&work=coding"),
    _r("apps", ANY, r"^/plugins/.+$",
       "Extensions and add-ons are managed on your PC. Open this on your PC: Apps.", "/plugins"),
    _r("apps", ANY, r"^/microapps(/.*)?$",
       "Interactive views run on your PC only. Open this on your PC: Chat.", "/chat"),
    _r("developer", ANY, r"^/(docs|redoc|openapi\.json)(/|$)",
       "This page is not on your phone. Open this on your PC.", "/"),
)


# --------------------------------------------------------------------------- #
# a card that always asks, answered on the phone (next leaps 11-b, D-11.2)
# --------------------------------------------------------------------------- #
#
# The cards that always ask (a commit or push, a project's own command, a
# risky page click, a spend: every card with a kind, ``ChatApprovals
# .once_kind``, and a Build › Code card filed ``once_only``, priced or Local
# only) show the whole card on the phone, so they may be answered there while
# the phone's sign-in is under a day old (``devices.SIGN_IN_FRESH_S``, read by
# the door with the cookie: ``context.signed_in_fresh``). After that an Allow
# waits for the PC; Deny is always the phone's to press. Three kinds always
# wait for the PC, because the phone may not make that change in any other
# way either (11-a): letting work leave a Local only chat ("local_only"),
# turning Local only off ("privacy"), letting Jarvis read the windows of a
# program ("program"), and (next leaps 07-c, review 5) a site's yes for the
# Jarvis browser ("jarvis_site": ``jarvis_browser_site``'s card and "Let the
# Jarvis browser open <site>?", whichever surface asks it; the site route is
# refused from the phone too, class "cards"). The ONE decision is
# :func:`card_waits`; it is asked by
# ``POST /chat/approvals/{id}`` (for its words), by ``ChatApprovals.resolve``
# (the backstop every answer path goes through) and by ``hosted/service
# .answer`` (Build › Code). Typing a secret stays on the PC (``/secrets*``).

#: The card kinds an Allow from the phone never answers, however fresh.
PC_ONLY_CARD_KINDS: frozenset[str] = frozenset({"local_only", "privacy", "program", "jarvis_site"})

#: Next leaps 07-c (review 5): the kind of a card whose Allow gives a site a
#: yes for the Jarvis browser (``browser/jarvis_tools`` and the chat lane's
#: "Let the Jarvis browser open <site>?", ``core/risk_door`` too). Answered
#: on this PC only: a paired phone may press Deny (:func:`card_waits`), and a
#: destination's Allow is refused as well (``core/approvals.ChatApprovals
#: .resolve``).
JARVIS_SITE_CARD = "jarvis_site"

#: The decisions that refuse (always the phone's to press).
DENY_DECISIONS: frozenset[str] = frozenset({"deny", "reject", "decline", "cancel"})

CARD_PC_ONLY = (
    "This card is answered on your PC: it lets work leave a Local only chat, turns Local only off, lets "
    "Iron Jarvis read more of this PC, or lets the Jarvis browser do more on a site. You can press Deny here. "
    "Open Iron Jarvis on your PC to allow it."
)


def card_stale_words(name: str) -> str:
    """The words a card that always asks waits for the PC in when the phone's
    sign-in is over a day old (D-11.2)."""
    who = str(name or "").strip() or "This phone"
    return (
        f"This card waits for your PC: {who} signed in more than a day ago, and a card that asks before a push, "
        "a spend or something that cannot be taken back is answered on a phone only within a day of signing in. "
        "You can press Deny here. To answer such cards on this phone again, press Add your phone on your PC "
        "and type the new code on this phone."
    )


def card_waits(kind: str, decision: str = "once") -> str:
    """The words an answer to a card that always asks (``kind``: the card's
    once kind, "" for an ordinary card) is refused in when it is pressed on
    a paired phone, else "". Not from a phone, an ordinary card, or a Deny:
    "". A kind in :data:`PC_ONLY_CARD_KINDS`: :data:`CARD_PC_ONLY`. Any other
    kind: allowed while the phone's sign-in is under a day old, else
    :func:`card_stale_words`. Never raises; fails closed (a phone whose
    sign-in was not read counts as over a day old)."""
    from .context import from_phone, phone_name, signed_in_fresh

    try:
        if not from_phone():
            return ""
        k = str(kind or "").strip().lower()
        if not k or str(decision or "").strip().lower() in DENY_DECISIONS:
            return ""
        if k in PC_ONLY_CARD_KINDS:
            return CARD_PC_ONLY
        if signed_in_fresh():
            return ""
        return card_stale_words(phone_name())
    except Exception:  # noqa: BLE001 — cannot tell: the card waits for the PC
        return card_stale_words("")


def refusal_for(method: str, template: str) -> Refusal | None:
    """The refusal of ``method`` (or ``WS``) on the route ``template``, or
    None when it is not refused."""
    m = "GET" if method == "HEAD" else method
    for r in REFUSED:
        if m in r.methods and r.pattern.search(template or ""):
            return r
    return None


def answer(r: Refusal) -> dict[str, Any]:
    """The 403 body for a refused route: words, the code and the PC page."""
    return {"detail": r.words, "code": CODE, "href": r.href, "place": ON_YOUR_PC}


def not_yet() -> dict[str, Any]:
    return {"detail": NOT_YET, "code": CODE, "href": "/", "place": ON_YOUR_PC}


# --------------------------------------------------------------------------- #
# matching a path the phone asked for to a route of the app
# --------------------------------------------------------------------------- #


class RouteMatcher:
    """Finds the daemon route that would serve a path the phone asked for.

    Held by the door (never at module level: a cache there would keep the
    app, and so the platform, alive). Its answers are kept, at most
    :attr:`KEEP` of them."""

    KEEP = 4096

    def __init__(self, app: Any) -> None:
        self.app = app
        self._seen: dict[tuple[str, str, str], tuple[str, str] | None] = {}

    def template(self, kind: str, method: str, path: str) -> tuple[str, str] | None:
        """``(method, template)`` of the route that would serve ``method
        path`` (``kind`` "http" or "websocket"), or None when no route serves
        it in full, or a route before it cannot be asked (H-6: refused, never
        skipped to a later route). ``HEAD`` is classed as ``GET``; a
        socket's method is ``WS``."""
        method = "GET" if method == "HEAD" else method
        key = (kind, method, path)
        if key in self._seen:
            return self._seen[key]
        from starlette.routing import Match

        scope = {"type": kind, "path": path, "method": method, "root_path": ""}
        found: tuple[str, str] | None = None
        for route in getattr(self.app, "routes", []) or []:
            try:
                match, _child = route.matches(scope)
            except Exception:  # noqa: BLE001 — H-6: a route that cannot be asked refuses (fail closed)
                found = None
                break
            if match == Match.FULL:
                found = ("WS" if kind == "websocket" else method), str(getattr(route, "path", "") or "")
                break
        if len(self._seen) >= self.KEEP:
            self._seen.clear()
        self._seen[key] = found
        return found


def verdict(matcher: RouteMatcher, kind: str, method: str, path: str) -> tuple[str, dict[str, Any] | None]:
    """``("ok", None)`` when the phone may use ``method path`` here, else
    ``("refused", body)``. A route that is not in the census, or no route at
    all, is refused (fail closed)."""
    from .census import ALLOWED

    found = matcher.template(kind, method, path)
    if found is None:
        return "refused", not_yet()
    m, template = found
    r = refusal_for(m, template)
    if r is not None:
        return "refused", answer(r)
    if (m, template) not in ALLOWED:
        return "refused", not_yet()
    return "ok", None


def is_canonical_path(path: str) -> bool:
    """True only when ``path`` is an absolute POSIX path free of backslashes,
    control characters, query/fragment delimiters, double slashes, and
    dot-segments (``.`` / ``..``) both raw and after percent-decoding (C6-C6)."""
    if not path or not path.startswith("/"):
        return False
    for candidate in (path, unquote(path)):
        if not candidate.startswith("/") or "\\" in candidate or "//" in candidate:
            return False
        if any(ord(c) < 0x20 or ord(c) == 0x7F for c in candidate):
            return False
        if "?" in candidate or "#" in candidate:
            return False
        if any(seg in (".", "..") for seg in candidate.split("/")):
            return False
        trimmed = candidate.rstrip("/") or "/"
        if posixpath.normpath(trimmed) != trimmed:
            return False
    return True


def page_allowed(path: str, query: dict[str, list[str]] | None = None) -> bool:
    """May the phone open the dashboard page ``path``? Only a page checked at
    390 px (:data:`PHONE_PAGES`), and not a view of it that is not checked
    yet (``/chat?view=code``)."""
    raw = path or "/"
    if not is_canonical_path(raw):
        return False
    p = raw.rstrip("/") or "/"
    if p not in PHONE_PAGES:
        return False
    views = [v.strip().lower() for v in (query or {}).get("view", [])]
    return not any(v in NOT_YET_VIEWS for v in views)


#: Next leaps 11-c: the files "Add to Home Screen" reads: the app's name and
#: colours (the manifest) and its icons (``dashboard/app/manifest.ts``,
#: ``dashboard/public``). A phone asks for them WITHOUT its cookie (a
#: browser fetches the manifest without credentials), so the door serves
#: exactly these paths, GET and HEAD only, to a caller on the allowed network
#: without one. They hold nothing about you; every other path still needs
#: the cookie (``tests/test_leap11c_home_screen.py``).
HOME_SCREEN_FILES: frozenset[str] = frozenset({
    "/manifest.webmanifest", "/icon-192.png", "/icon-512.png", "/apple-touch-icon.png", "/icon.svg",
})


def is_asset(path: str) -> bool:
    """A file the pages load (scripts, styles, fonts, icons), not a page."""
    p = path or "/"
    if not is_canonical_path(p):
        return False
    if p.startswith("/_next/"):
        return True
    last = p.rsplit("/", 1)[-1]
    return "." in last and last not in (".", "..")


# --------------------------------------------------------------------------- #
# a turn that came from the phone: the tools held for the PC (third review)
# --------------------------------------------------------------------------- #
#
# A chat or agent turn typed on the phone runs with ``from_phone()`` set (the
# context is copied into every task it starts). The routes above refuse the
# phone's PAGES; these refuse the same changes made by a TOOL in such a turn,
# whatever the card, a tick or "for this conversation" said:
# ``tools/registry.invoke`` refuses them in these words (ledgered,
# :func:`held_for_pc`), and ``tools/permissions.mode_for`` asks the same
# question (:func:`held_now`, with the call's arguments where a lane cards one
# call) and answers ``deny`` so no lane shows a card an Allow could not keep
# (fifth review). Every record tool (``settings/records
# .RECORD_TOOL_TIERS`` and ``RECORD_CREATE_TOOLS``) is classed here or in
# :data:`PHONE_SAFE_RECORD_TOOLS`; ``tests/test_leap11a_phone_held.py`` fails
# on one that is in neither.

_WEBHOOKS_WORDS = "Webhooks are added, changed and removed on your PC. Open this on your PC: Webhooks."
_DESTINATIONS_WORDS = (
    "Destinations are added and removed on your PC. Open this on your PC: Settings › Connections."
)
_APPS_WORDS = "Apps are added, changed and removed on your PC. Open this on your PC: Apps."
_MODEL_SERVERS_WORDS = (
    "Model servers are added, changed and removed on your PC. Open this on your PC: Model servers."
)
_ACCOUNTS_WORDS = "Accounts are added on your PC. Open this on your PC: Settings › Connections."
#: C19-C4: file/git/HTTP watchers run on this PC and stay PC-only.
_WATCHERS_WORDS = (
    "Watchers are created, changed and removed on your PC. Open this on your PC: Rules."
)
#: 25-c (D-25.2): a merge from chat waits for the app on your PC.
_MERGE_WORDS = (
    "Chat merges branches only in the app on your PC: the phone tells you what passed. Open this on your PC: "
    "Coding sessions › Last night."
)

#: Tool name → the words it is refused in when the turn came from a phone.
PHONE_HELD_TOOLS: dict[str, str] = {
    # a webhook receives from, or sends to, an address of its own
    "webhook_add": _WEBHOOKS_WORDS,
    "webhook_update": _WEBHOOKS_WORDS,
    "webhook_delete": _WEBHOOKS_WORDS,
    # a destination is a place your notices and replies go
    "channel_connect": _DESTINATIONS_WORDS,
    "channel_remove": _DESTINATIONS_WORDS,
    # an app, a tool server or a web service reaches this PC's tools
    "app_connect": _APPS_WORDS,
    "app_disconnect": _APPS_WORDS,
    "app_import": _APPS_WORDS,
    "app_switch": _APPS_WORDS,
    "mcp_server_add": _APPS_WORDS,
    "web_service_add": _APPS_WORDS,
    "plugin_scope_set": _APPS_WORDS,
    # where a model's words are sent
    "model_server_add": _MODEL_SERVERS_WORDS,
    "model_server_default": _MODEL_SERVERS_WORDS,
    "model_server_remove": _MODEL_SERVERS_WORDS,
    "account_add": _ACCOUNTS_WORDS,
    "memory_base_add": _ACCOUNTS_WORDS,
    # 29-b / C16-C5: off lets a coding session's or night shift's commands reach
    # your files and the network (its card waits for the PC; on is pressed there too)
    "coding_session_sealed": _SEALED_ROOM_WORDS,
    "night_room_set": _SEALED_ROOM_WORDS,
    # a key is typed on the PC's secure card only
    "config_secret": _SECRETS,
    "secret_set": _SECRETS,
    # 25-c (D-25.2): no merge from the phone's chat or a destination's
    # message: the phone tells you what passed; you merge in the app.
    "night_land": _MERGE_WORDS,
    "night_land_undo": _MERGE_WORDS,
    # C19-C4: watchers monitor local files, git repos, and URLs on this PC.
    "sentinel_add": _WATCHERS_WORDS,
    "sentinel_delete": _WATCHERS_WORDS,
    "sentinel_update": _WATCHERS_WORDS,
}

#: The record tools a turn from the phone may run (each still asks on its
#: card as on the PC). Narrowing switches (``peer_allow_off``,
#: ``app_tasks_off``, ``phone_switch_off``, ``desktop_program_off``) are here; ``chat_local_only``'s
#: OFF is a card answered one action at a time, which waits for the PC.
PHONE_SAFE_RECORD_TOOLS: frozenset[str] = frozenset({
    "agent_create", "agent_delete", "agent_pause", "agent_update",
    "app_tasks_off",
    "build_checks_set", "build_defaults_clear", "build_defaults_set", "build_folder_show",
    "build_team_clear", "build_team_set",
    "channel_alerts", "channel_toggle",
    "chat_local_only",
    "client_answer", "client_preference_add", "client_preference_change", "client_preference_forget",
    "client_update",
    "code_carry_on", "code_list", "code_start", "coding_board", "coding_reply_check",
    # 29-e: what a Build › Code session's tool reports about its protection (reads).
    "coding_tool_protection",
    # 23-c: the phone's own chat (the POST lane) never arms it, and armed by
    # name it is refused in words (an ask it cannot show as a card). A chat
    # opened on the phone's page is the stream lane: there the start card is
    # shown whole, and only its "Allow once" starts the council.
    "council_start",
    "desktop_program_off",
    "goal_add", "goal_delete", "goal_start", "goal_update",
    "grant_revoke",
    "lesson_add",
    "memory_fix",
    "night_issues_set", "night_task_add", "night_task_answer", "night_task_cancel",
    "night_task_list", "night_task_move",
    # 25-c: what would be merged (reads; the merge itself is held, D-25.2).
    "night_land_preview",
    "peer_allow_off",
    "persona_create", "persona_delete", "persona_update",
    "phone_switch_off",
    # 10-c: a file sent to a destination already set up (its card names it).
    "phone_send",
    "pr_comments_list", "pr_comments_quiet",
    "preference_edit", "preference_forget",
    "project_archive", "project_create", "project_focus", "project_update",
    "reflex_create", "reflex_delete", "reflex_update",
    "schedule_create", "schedule_delete", "schedule_update",
    "workflow_create", "workflow_delete", "workflow_put_back", "workflow_schedule", "workflow_update",
    "workflow_versions",
})


#: Fourth review: a phone-safe tool held for the PC only for some of its
#: arguments, the ones that let something in. ``channel_toggle``'s ``two_way``
#: and ``chat`` let the people on a destination's allowlist message and chat
#: with Iron Jarvis (turns run on this PC); ``off`` only narrows.
_LISTENING_WORDS = (
    "Two-way listening on a destination is turned on at your PC. Open this on your PC: Settings › Connections."
)
PHONE_HELD_WHEN: dict[str, tuple[str, frozenset[str], str]] = {
    "channel_toggle": ("mode", frozenset({"two_way", "chat"}), _LISTENING_WORDS),
}

#: Sixth review: what a destination is told when it answers Allow to a card
#: for a held tool (``comm/inbound``), before the tool's own words.
CARD_WAITS_FOR_PC = "Nothing was allowed: this card waits for your PC. "

#: Fourth review: what a held tool says in work that runs on its own.
ON_ITS_OWN = (
    "Work that runs on its own (a schedule, a rule, a webhook, a watcher, a goal or a queued task) does not "
    "do this once a phone has been paired with this PC. "
)
#: Fifth review: what it says in a turn from a destination's message.
FROM_A_DESTINATION = (
    "A message from a destination (Slack, email, Telegram and the like) does not do this once a phone has "
    "been paired with this PC. "
)
#: Fifth review: what it says in work another computer, app or service sent
#: through a door of its own.
FROM_ANOTHER_DOOR = (
    "Work sent here by another computer, app or service does not do this once a phone has been paired with "
    "this PC. "
)


def away_words() -> str:
    """The first sentence of a hold in work no person at this PC started:
    where that work came from (``phone/context.started_from``)."""
    from .context import FROM_DESTINATION, FROM_DOOR, started_from

    came = started_from()
    if came == FROM_DESTINATION:
        return FROM_A_DESTINATION
    if came == FROM_DOOR:
        return FROM_ANOTHER_DOOR
    return ON_ITS_OWN


#: H-6: what a tool is held in when Iron Jarvis could not tell whether it
#: may run from here (a check that raised). FAIL CLOSED: never "allowed".
CANNOT_TELL = (
    "Iron Jarvis could not tell whether this may run from here, so it waits for your PC. "
    "Open this on your PC."
)


def held_words(name: str, args: object = None) -> str:
    """The words tool ``name`` is held for the PC in, wherever the work came
    from ("" for a tool that is not held, or not with these ``args``).
    Never raises; a check that raises holds it (:data:`CANNOT_TELL`)."""
    try:
        key = str(name or "")
        if key in PHONE_HELD_TOOLS:
            return PHONE_HELD_TOOLS[key]
        when = PHONE_HELD_WHEN.get(key)
        if when is not None and isinstance(args, dict):
            field, values, words = when
            if str(args.get(field) or "") in values:
                return words
        return ""
    except Exception:  # noqa: BLE001 — cannot tell: held (fails closed)
        return CANNOT_TELL


def tool_refusal(name: str, args: object = None) -> str:
    """The words tool ``name`` is refused in, when the work came from a
    paired phone and the tool is held for the PC; else "". ``args`` matters
    only for :data:`PHONE_HELD_WHEN`. Never raises; a check that raises
    holds it (:data:`CANNOT_TELL`)."""
    from .context import from_phone

    try:
        if not from_phone():
            return ""
        return held_words(name, args)
    except Exception:  # noqa: BLE001 — cannot tell: held (fails closed)
        return CANNOT_TELL


def paired_here(engine: object) -> bool:
    """Has a phone ever been paired with this database's PC? BLOCKING the
    first time per database (``devices.PhoneDevices.paired_once``; the
    platform reads it once when it is built), then from memory. Fails
    closed: a record that cannot be read counts as paired (and is read
    again at the next ask: nothing is kept from a failed read)."""
    if engine is None:
        return False
    try:
        from .devices import store_for_engine

        return bool(store_for_engine(engine).paired_once())
    except Exception:  # noqa: BLE001 — unreadable: held (fails closed)
        return True


# Sixth review: THE EVENT LOOP NEVER WAITS HERE. ``tools/permissions.mode_for``
# (every lane's card question, the roster filters, Auto's candidates) runs
# synchronously on the loop, and the store's lock is held by threads across
# SQLite commits (busy timeout 30 s). On the loop the pairing answer is read
# from memory only (:func:`paired_cached`: no lock, no database); while it is
# unknown the tool is held (fails closed) and ONE read is started off the loop
# (:func:`read_pairing_later`). A failed read keeps nothing, so the next ask
# starts another (at most one at a time per database, and not sooner than
# :data:`RETRY_AFTER_S` after a failure). Off the loop (a worker thread) the
# read may wait, as before. ``tests/test_leap11a_phone_loop.py`` holds the
# lock in a thread for every loop caller.

#: How long after a failed read of the pairing record the next one starts.
RETRY_AFTER_S = 5.0
_READS_LOCK = threading.Lock()  # guards the two dicts below only (no I/O under it)
#: The newest read of each database (one entry per database, kept when done).
_READING: dict[int, "concurrent.futures.Future[bool]"] = {}
_FAILED_AT: dict[int, float] = {}
#: The clock the wait after a failed read is measured on (injected in tests).
_clock = time.monotonic


def paired_cached(engine: object) -> bool | None:
    """Has a phone ever been paired here, from memory only: None while it is
    not known yet. Never waits on a lock and never reads the database (the
    event loop's question). Never raises."""
    if engine is None:
        return False
    try:
        from .devices import peek_store

        store = peek_store(engine)
        return None if store is None else store.paired_known()
    except Exception:  # noqa: BLE001 — unknown
        return None


def _on_the_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def _read_now(engine: object) -> bool:
    """The read :func:`read_pairing_later` runs off the loop: the answer, or
    a failure noted so the next ask waits :data:`RETRY_AFTER_S` first."""
    from .devices import store_for_engine

    try:
        got = bool(store_for_engine(engine).paired_once())
    except Exception:  # noqa: BLE001 — unreadable: held, read again later
        with _READS_LOCK:
            _FAILED_AT[id(engine)] = _clock()
        return True
    with _READS_LOCK:
        _FAILED_AT.pop(id(engine), None)
    return got


def read_pairing_later(engine: object) -> "concurrent.futures.Future[bool] | None":
    """Start the one read of the pairing record of ``engine`` off the event
    loop, in a thread of its own, and return it (the read already running,
    when there is one). None for no database, or within
    :data:`RETRY_AFTER_S` of a failed read. Never waits on the store's lock
    and never raises."""
    if engine is None:
        return None
    key = id(engine)
    try:
        with _READS_LOCK:
            running = _READING.get(key)
            if running is not None and not running.done():
                return running
            failed = _FAILED_AT.get(key)
            if failed is not None and _clock() - failed < RETRY_AFTER_S:
                return None
            fut: concurrent.futures.Future[bool] = concurrent.futures.Future()
            _READING[key] = fut

        def _run() -> None:
            try:
                fut.set_result(_read_now(engine))
            except BaseException as exc:  # noqa: BLE001 — handed to whoever waits
                fut.set_exception(exc)

        threading.Thread(target=_run, name="phone-paired-read", daemon=True).start()
        return fut
    except Exception:  # noqa: BLE001 — never raises
        return None


def last_read(engine: object) -> "concurrent.futures.Future[bool] | None":
    """The newest read :func:`read_pairing_later` started for ``engine``
    (running or done), else None. Memory only."""
    with _READS_LOCK:
        return _READING.get(id(engine))


def paired_for_now(engine: object) -> bool:
    """Has a phone ever been paired here, for a caller that may be on the
    event loop: from memory when known; on the loop, while unknown, True
    (held: fails closed) with the read started off the loop; off the loop,
    the read itself (:func:`paired_here`, which may wait)."""
    known = paired_cached(engine)
    if known is not None:
        return known
    if not _on_the_loop():
        return paired_here(engine)
    read_pairing_later(engine)
    return True


def held_for_destinations(name: str, args: object, engine: object) -> str:
    """The words a card for ``name`` with ``args`` waits for the PC in for a
    destination (Slack, Telegram, email: its alert, its prompt and its
    Allow), else "" (seventh review): :func:`held_words` once a phone has
    ever been paired with ``engine``'s PC (:func:`paired_for_now`: memory on
    the event loop, held while unknown); "" before any phone was paired, so
    a PC that never turned phone access on answers every card from its
    destinations as before. No database: "". Never raises; fails closed."""
    words = held_words(name, args)
    if not words or engine is None:
        return ""
    try:
        return words if paired_for_now(engine) else ""
    except Exception:  # noqa: BLE001 — cannot tell: held (fails closed)
        return words


def _held(name: str, args: object, engine: object, paired) -> str:
    """The one decision both askers share (:func:`held_now`,
    :func:`held_for_pc`); ``paired`` is asked only when it matters."""
    from .context import from_phone, pc_started

    words = held_words(name, args)
    if not words:
        return ""
    if from_phone():
        return words
    if pc_started() or engine is None:
        return ""
    return away_words() + words if paired() else ""


def held_now(name: str, args: object = None, engine: object = None) -> str:
    """The words a call of ``name`` with ``args`` is held for the PC in,
    else "" (fifth review: the card's question, ``tools/permissions
    .mode_for``, the same as the registry's :func:`held_for_pc`).

    * from a paired phone: the tool's words;
    * in work no person at this PC started (``context.pc_started`` is
      False: a schedule, a rule, a watcher, a goal, a parked run, a
      destination's message, another computer) once a phone has ever been
      paired here: :func:`away_words` and the tool's words. Before any
      phone was paired nothing changes.
    Without ``args`` a tool held only for some of its arguments
    (:data:`PHONE_HELD_WHEN`) is not held. Never raises; a check that
    raises holds the call (:data:`CANNOT_TELL`, H-6: fails closed)."""
    try:
        return _held(name, args, engine, lambda: paired_for_now(engine))
    except Exception:  # noqa: BLE001 — cannot tell: held (fails closed)
        return CANNOT_TELL


async def held_for_pc(name: str, args: object, engine: object) -> str:
    """The registry's question (fourth review): :func:`held_now`, with the
    pairing record read off the event loop. Never raises; a check that
    raises holds the call (:data:`CANNOT_TELL`)."""
    from .context import from_phone, pc_started

    try:
        if not held_words(name, args) or from_phone() or pc_started() or engine is None:
            return held_now(name, args, engine)
        known = paired_cached(engine)
        paired = known if known is not None else await asyncio.to_thread(paired_here, engine)
        return _held(name, args, engine, lambda: paired)
    except Exception:  # noqa: BLE001 — cannot tell: held (fails closed)
        return CANNOT_TELL


# --------------------------------------------------------------------------- #
# an Undo pressed on the phone (third review)
# --------------------------------------------------------------------------- #
#
# Every Undo (``POST /undo/{id}``, ``/changes/undo``, ``/changes/results/{id}
# /undo``, chat's ``config_undo`` and ``change_undo``) runs
# ``routes/undo.perform_undo``, which asks :func:`undo_refusal` first. FAIL
# CLOSED: from a phone, a record's Undo runs only for a kind in
# :data:`PHONE_UNDO_KINDS`; every other kind, a kind added later included,
# and a key put back, waits for the PC. ``tests/test_leap11a_phone_held.py``
# lists every kind ``settings/records.restore`` serves and fails on one that
# is in neither set.

UNDO_ON_PC = (
    "An Undo that changes who or what can reach this PC, or where your data goes, is pressed on your PC. "
    "Nothing was changed. Open this on your PC: Activity › Your day."
)
#: Review 1 of H-6: what an Undo is refused in when Iron Jarvis could not
#: tell what it changes (a journal kind or record kind added later, a row or
#: record it cannot read, a check that raised). It claims nothing about the
#: change: UNDO_ON_PC is kept for kinds known to be put back on the PC only.
UNDO_CANNOT_TELL = (
    "Iron Jarvis could not tell what this Undo changes, so it is pressed on your PC. "
    "Nothing was changed. Open this on your PC: Activity › Your day."
)
UNDO_KEY_ON_PC = (
    "A key is put back on your PC only, on its secure card. Nothing was changed. Open this on your PC: "
    "Activity › Your day."
)

#: The record kinds whose Undo only puts back your own work here: it lets
#: nothing in and sends nothing to a new place.
PHONE_UNDO_KINDS: frozenset[str] = frozenset({
    "agent", "build_checks", "build_defaults", "build_team", "client", "destination_alerts", "goal",
    "goal_contract", "memory_fix", "night_answer", "night_issues", "night_order",
    "night_task", "persona", "pr_comments_quiet", "preference", "project", "reflex", "schedule",
    "workflow",
    # Intent-first release 6: a way you asked for something, put back on
    # this PC's own list (it is shown only to the provider it went to).
    "asked_example",
})

#: The record kinds whose Undo is pressed on the PC: putting one back lets a
#: computer, app, service or account in again, sends data to a place, puts
#: back an "always allow", a tool's command or a chat's Local only.
PC_UNDO_KINDS: frozenset[str] = frozenset({
    "account", "app", "app_removed", "app_switched", "app_tasks", "channel", "channel_mode",
    "chat_local_only", "custom_tool", "destination_removed", "grant", "memory_base", "model_default",
    "model_server", "model_server_removed", "peer_allows", "phone", "tool_server", "web_service",
    "webhook",
    # v1.672.0: a program Jarvis may read again (it reads more of this PC).
    "desktop_program",
    # 29-b / C16-C5: putting back a coding session's or night shift's sealed
    # room as it was can turn it off (its commands reach your files and the
    # network again).
    "night_room",
    "session_sealed",
    # C19-C4: putting a removed watcher back restarts PC filesystem/git/HTTP polling.
    "sentinel",
})


#: H-6: the undo journal's kinds (``UndoJournal.kind``) an Undo pressed on
#: the phone may run, beside ``record_restore`` (classed by its record's kind
#: above) and ``secret_restore`` (a key: never from the phone). Every other
#: kind, a kind added later and a row with no kind, waits for the PC (FAIL
#: CLOSED). ``tests/test_leap11a_phone_fail_closed.py`` reads every branch of
#: ``routes/undo.perform_undo`` and the file kinds of ``tools/undo`` and fails
#: on one that is not classed.
PHONE_UNDO_JOURNAL_KINDS: frozenset[str] = frozenset({
    # perform_undo's own branches that put back your own work (the settings
    # writer still refuses the phone's settings and every destination itself)
    "setting_restore", "skill_restore", "excel_live_restore", "office_live_restore",
    # a tool's own revert (the tool's permission, and a turn from the phone's
    # held tools, are still asked): files, notes, a download, a chat report,
    # an open item
    "file_restore", "file_delete", "files_delete", "files_patch", "file_rename",
    "memory_restore", "memory_delete_file", "pdf_split_delete", "download_change",
    "reported_chat", "open_item",
})
#: The journal kinds that are never put back from the phone.
PC_UNDO_JOURNAL_KINDS: frozenset[str] = frozenset({"secret_restore"})
RECORD_JOURNAL_KIND = "record_restore"


def undo_refusal(journal_kind: str, pre_inline: object) -> str:
    """The words an Undo of a ``journal_kind`` change is refused in when it
    was pressed on a paired phone, else "". ``pre_inline`` is the journal's
    captured inverse (a record's kind is read from it).

    FAIL CLOSED (H-6): from the phone only a journal kind in
    :data:`PHONE_UNDO_JOURNAL_KINDS`, or a record whose kind is in
    :data:`PHONE_UNDO_KINDS`, runs; a key is refused in its own words, a
    record kind in :data:`PC_UNDO_KINDS` in :data:`UNDO_ON_PC`; an unknown
    or empty journal kind, a record kind added later, an empty or unreadable
    record, and any check that raises are refused in
    :data:`UNDO_CANNOT_TELL`. Never raises."""
    from .context import from_phone

    try:
        if not from_phone():
            return ""
    except Exception:  # noqa: BLE001 — cannot tell where it came from: refused
        return UNDO_CANNOT_TELL
    try:
        kind_of_journal = str(journal_kind or "")
        if kind_of_journal in PC_UNDO_JOURNAL_KINDS:
            return UNDO_KEY_ON_PC
        if kind_of_journal in PHONE_UNDO_JOURNAL_KINDS:
            return ""
        if kind_of_journal != RECORD_JOURNAL_KIND:
            return UNDO_CANNOT_TELL
        import json

        rec = json.loads(str(pre_inline or "{}"))
        if not isinstance(rec, dict):
            return UNDO_CANNOT_TELL
        kind = rec.get("record")
        if isinstance(kind, str) and kind and kind in PHONE_UNDO_KINDS:
            return ""
        if isinstance(kind, str) and kind in PC_UNDO_KINDS:
            return UNDO_ON_PC
        return UNDO_CANNOT_TELL
    except Exception:  # noqa: BLE001 — unreadable: refused (fails closed)
        return UNDO_CANNOT_TELL
