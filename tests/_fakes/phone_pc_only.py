"""THE PINNED TABLE of what stays on the PC when work comes from a paired
phone (H-8). Not a fake: the one list ``tests/test_phone_pc_only_pinned.py``
and ``tests/test_leap11a_phone_held.py`` read.

WHY A TABLE: the censuses in ``test_leap11a_phone_held.py`` check that every
tool and Undo kind is classed SOMEWHERE (held or safe, PC or phone). A
reclass is still "classed", so moving ``coding_session_sealed`` from
``phone/allowed.PHONE_HELD_TOOLS`` to ``PHONE_SAFE_RECORD_TOOLS`` (85 passed),
or the Undo kind ``session_sealed`` from ``PC_UNDO_KINDS`` to
``PHONE_UNDO_KINDS`` (72 passed), stayed green, and a chat turn or an Undo
pressed on the phone could have turned the sealed room off. Every entry here
is written out by hand, with the reason it is PC-only; the tests check each
one's EXACT class, so a reclass is a change to this file a reviewer reads.

The refused ROUTES (``phone/allowed.REFUSED``, the HTTP twins of these tools)
are pinned the same way, each with its class and the class's reason.

To make something phone-safe on purpose: take its row out here, in the same
change, and say why in the commit. To add a PC-only tool or kind: add its row
(the tests fail until every PC-only entry of ``phone/allowed`` has one).
"""

from __future__ import annotations

#: Tool name -> (the name of its words in ``phone/allowed``, why it waits for
#: the PC). Each is in ``PHONE_HELD_TOOLS`` with those words, never in
#: ``PHONE_SAFE_RECORD_TOOLS``.
PC_ONLY_TOOLS: dict[str, tuple[str, str]] = {
    # the sealed room (29-b / C16-C5)
    "coding_session_sealed": ("_SEALED_ROOM_WORDS",
                              "off lets a coding session's commands reach your files and the network"),
    "night_room_set": ("_SEALED_ROOM_WORDS",
                       "off lets night-shift coding sessions run outside the sealed room"),
    # keys (11-a)
    "config_secret": ("_SECRETS", "a key is typed on the PC's secure card only, never in a turn"),
    "secret_set": ("_SECRETS", "a key is typed on the PC's secure card only, never in a turn"),
    # webhooks (11-a)
    "webhook_add": ("_WEBHOOKS_WORDS", "a webhook takes data in from, or sends it to, an address of its own"),
    "webhook_update": ("_WEBHOOKS_WORDS", "a webhook takes data in from, or sends it to, an address of its own"),
    "webhook_delete": ("_WEBHOOKS_WORDS", "a webhook takes data in from, or sends it to, an address of its own"),
    # destinations (11-a)
    "channel_connect": ("_DESTINATIONS_WORDS", "a destination is a new place your notices and replies go"),
    "channel_remove": ("_DESTINATIONS_WORDS", "a destination is added and removed on the PC only"),
    # apps, tool servers, web services (11-a)
    "app_connect": ("_APPS_WORDS", "an app reaches this PC's tools and data"),
    "app_disconnect": ("_APPS_WORDS", "apps are added, changed and removed on the PC only"),
    "app_import": ("_APPS_WORDS", "an imported app reaches this PC's tools and data"),
    "app_switch": ("_APPS_WORDS", "switching an app on lets it reach this PC's tools again"),
    "mcp_server_add": ("_APPS_WORDS", "a tool server reaches this PC's tools and data"),
    "web_service_add": ("_APPS_WORDS", "a web service is sent this PC's data"),
    "plugin_scope_set": ("_APPS_WORDS", "switching an extension or web service on for a project lets it reach this PC's tools and data"),
    # where a model's words are sent (11-a)
    "model_server_add": ("_MODEL_SERVERS_WORDS", "a model server is a new place your words are sent"),
    "model_server_default": ("_MODEL_SERVERS_WORDS", "the default model server is where your words go"),
    "model_server_remove": ("_MODEL_SERVERS_WORDS", "model servers are added, changed and removed on the PC only"),
    # accounts (11-a)
    "account_add": ("_ACCOUNTS_WORDS", "an account lets a service in, or sends your data to it"),
    "memory_base_add": ("_ACCOUNTS_WORDS", "a memory base sends what you keep to an outside store"),
    # merging from chat (25-c, D-25.2): the phone tells you what passed
    "night_land": ("_MERGE_WORDS", "the phone tells you what passed; you merge in the app (D-25.2)"),
    "night_land_undo": ("_MERGE_WORDS", "the phone tells you what passed; you merge, and undo, in the app"),
    # watchers (C19-C4): PC filesystem/git/HTTP polling stays on the PC
    "sentinel_add": ("_WATCHERS_WORDS", "a watcher polls local files, git repos, or URLs on this PC"),
    "sentinel_delete": ("_WATCHERS_WORDS", "watchers are created, changed and removed on the PC only"),
    "sentinel_update": ("_WATCHERS_WORDS", "changing a watcher can point PC polling at a new path or URL"),
}

#: Tool name -> (argument, the values that hold it, the name of its words):
#: a phone-safe tool held for the PC only for the arguments that let
#: something in (``PHONE_HELD_WHEN``).
PC_ONLY_TOOL_ARGS: dict[str, tuple[str, frozenset[str], str, str]] = {
    "channel_toggle": ("mode", frozenset({"two_way", "chat"}), "_LISTENING_WORDS",
                       "two-way lets the people on a destination's allowlist message Iron Jarvis, "
                       "and their turns run on this PC"),
}

#: Record kind -> why its Undo is pressed on the PC (``PC_UNDO_KINDS``, never
#: ``PHONE_UNDO_KINDS``). Putting one back lets something in again, sends data
#: to a place, or turns off a wall.
PC_ONLY_UNDO_KINDS: dict[str, str] = {
    # the sealed room (29-b / C16-C5)
    "night_room": "putting the night shift's sealed room back as it was can turn it off",
    "session_sealed": "putting a session's sealed room back as it was can turn it off",
    # Local only (11-a)
    "chat_local_only": "putting a chat's Local only back can turn it off, and its work then leaves the PC",
    # reading a program's windows (v1.672.0)
    "desktop_program": "putting a program back lets Iron Jarvis read its windows again",
    # who or what can reach this PC (11-a)
    "account": "an account put back lets a service in again",
    "app": "an app put back reaches this PC's tools again",
    "app_removed": "a removed app put back reaches this PC's tools again",
    "app_switched": "an app switched back on reaches this PC's tools again",
    "app_tasks": "another app may hand Iron Jarvis tasks again",
    "custom_tool": "a tool's own command put back runs on this PC",
    "grant": "an 'always allow' put back runs a tool without asking",
    "peer_allows": "a paired computer's switches put back let it act here again",
    "phone": "a phone's switches put back let it act here again",
    "tool_server": "a tool server put back reaches this PC's tools again",
    "web_service": "a web service put back is sent this PC's data again",
    "memory_base": "a memory base put back sends what you keep to an outside store again",
    # where your data goes (11-a)
    "channel": "a destination put back is a place your notices and replies go again",
    "channel_mode": "a destination's two-way put back lets its people message Iron Jarvis again",
    "destination_removed": "a removed destination put back is sent your notices and replies again",
    "model_default": "the default model server put back is where your words go",
    "model_server": "a model server put back is sent your words again",
    "model_server_removed": "a removed model server put back is sent your words again",
    "webhook": "a webhook put back takes data in or sends it out again",
    "sentinel": "a watcher put back restarts PC filesystem, git, or URL polling",
}

#: Undo journal kind -> why it is never put back from the phone
#: (``PC_UNDO_JOURNAL_KINDS``).
PC_ONLY_JOURNAL_KINDS: dict[str, str] = {
    "secret_restore": "a key is put back on the PC's secure card only",
}

#: Card kind -> why an Allow pressed on the phone never answers it
#: (``PC_ONLY_CARD_KINDS``; Deny is always the phone's to press).
PC_ONLY_CARD_KINDS: dict[str, str] = {
    "local_only": "an Allow lets work leave a Local only chat",
    "privacy": "an Allow turns a chat's Local only off",
    "program": "an Allow lets Iron Jarvis read the windows of a program",
    # 07-c review 5: the site route is refused from the phone ("cards") too.
    "jarvis_site": "an Allow gives a site a yes for the Jarvis browser, which work with nobody there may then use",
}

#: The class of refused routes (``phone/allowed.REFUSED``, by its key) -> why
#: a paired phone is refused that class. Every class has a reason here.
PC_ONLY_ROUTE_CLASSES: dict[str, str] = {
    "secrets": "a key or a private link is typed on the PC's secure card only, never sent from the phone",
    "terminals": "a terminal runs any command on this PC",
    "destinations": "a destination or webhook is a new place your notices, replies or data go",
    "apps": "an app or tool server reaches this PC's tools and data; trusting its tool runs it unasked",
    "model_servers": "a model server is a new place your words are sent, or a model leaves its drive",
    "accounts": "an account or remote agent lets a service in, or sends your data to it",
    "computers": "a paired computer, or one that sends tasks here, acts on this PC",
    "other_doors": "the door belongs to another computer, service or this PC's own app, never to a phone",
    "programs": "which programs Iron Jarvis may read the windows of is set on the PC",
    "phones": "a phone is added and switched off on the PC, never by a phone",
    "restore": "a backup restored replaces what is on this PC",
    "updates": "an update or quitting changes the app the PC runs",
    "cards": "computer use and the Jarvis browser's standing allows act on this PC unasked",
    "recorder": "a task is recorded in the Jarvis browser's own window, which opens on this PC (07-c)",
    "sealed_room": "off lets a coding session's commands reach your files and the network (29-b)",
    "board_merge": "a branch is merged where its merge card is shown in full (24-b)",
    "developer": "the developer pages list every route; they are not for the phone",
}

#: Every route a paired phone is refused, by (method, template) -> its class
#: in ``PC_ONLY_ROUTE_CLASSES``. Written out by hand: the route census only
#: proves each route is classed SOMEWHERE, so narrowing a ``REFUSED`` pattern
#: and adding the route to ``phone/census.ALLOWED`` stayed green (the trust
#: route of an app's tool: 278 passed). A new refused route gets a row here.
PC_ONLY_ROUTES: dict[tuple[str, str], str] = {
    # secrets
    # v1.798.0: Pi's models.json / settings.json hold provider URLs and API keys
    ('GET', '/build/app/pi/config'): 'secrets',
    ('PUT', '/build/app/pi/config'): 'secrets',
    ('POST', '/build/app/pi/sync-local'): 'secrets',
    ('POST', '/config/secret'): 'secrets',
    ('POST', '/connections/endpoints/models'): 'secrets',
    ('POST', '/connections/{provider}/key'): 'secrets',
    ('GET', '/secrets'): 'secrets',
    ('POST', '/secrets'): 'secrets',
    ('DELETE', '/secrets/{name}'): 'secrets',
    ('POST', '/triggers/calendar'): 'secrets',
    ('DELETE', '/triggers/calendar/url'): 'secrets',
    # terminals
    ('POST', '/build/app/from-terminal/{pane_id}'): 'terminals',
    ('POST', '/build/app/sessions/{sid}/open-terminal'): 'terminals',
    ('POST', '/build/app/terminals/{tid}/adopt'): 'terminals',
    ('POST', '/code-artifacts'): 'terminals',
    ('DELETE', '/code-artifacts/{artifact_id}'): 'terminals',
    ('POST', '/code-artifacts/{artifact_id}/run'): 'terminals',
    ('POST', '/creative/studio/start'): 'terminals',
    ('POST', '/creative/studio/{terminal_id}/say'): 'terminals',
    ('GET', '/creative/studio/{terminal_id}/tail'): 'terminals',
    ('GET', '/terminals'): 'terminals',
    ('POST', '/terminals'): 'terminals',
    ('GET', '/terminals/activity'): 'terminals',
    ('GET', '/terminals/ai-clis'): 'terminals',
    # 22-d: Check this folder on a Build terminal
    ('POST', '/terminals/{term_id}/check'): 'terminals',
    ('POST', '/terminals/{term_id}/check/dismiss'): 'terminals',
    ('POST', '/terminals/{term_id}/check/stop'): 'terminals',
    ('POST', '/terminals/launch'): 'terminals',
    ('POST', '/terminals/launch-with-tools'): 'terminals',
    ('DELETE', '/terminals/not-reopened/{term_id}'): 'terminals',
    ('POST', '/terminals/not-reopened/{term_id}/retry'): 'terminals',
    ('GET', '/terminals/shells'): 'terminals',
    ('DELETE', '/terminals/{term_id}'): 'terminals',
    ('PATCH', '/terminals/{term_id}'): 'terminals',
    ('POST', '/terminals/{term_id}/ai'): 'terminals',
    ('GET', '/terminals/{term_id}/context'): 'terminals',
    ('POST', '/terminals/{term_id}/continue-on-next'): 'terminals',
    ('POST', '/terminals/{term_id}/snippet'): 'terminals',
    ('POST', '/terminals/{term_id}/start-fresh-with-handoff'): 'terminals',
    ('POST', '/terminals/{term_id}/workflow'): 'terminals',
    ('WS', '/terminals/{term_id}/ws'): 'terminals',
    # destinations
    ('POST', '/comm/channels'): 'destinations',
    ('DELETE', '/comm/channels/{name}'): 'destinations',
    ('POST', '/comm/telegram/detect-chat'): 'destinations',
    ('POST', '/webhooks'): 'destinations',
    ('DELETE', '/webhooks/{slug}'): 'destinations',
    ('POST', '/webhooks/{slug}/test'): 'destinations',
    # apps
    ('POST', '/build/app/sessions/{sid}/mcp-reload'): 'apps',
    ('POST', '/build/app/sessions/{sid}/mcp/{server}'): 'apps',
    ('DELETE', '/connectors/{connector_id}'): 'apps',
    ('POST', '/connectors/{connector_id}/connect'): 'apps',
    ('POST', '/integrations'): 'apps',
    ('POST', '/integrations/{iid}/configure'): 'apps',
    ('POST', '/integrations/{iid}/enable'): 'apps',
    ('DELETE', '/mcp'): 'apps',
    ('GET', '/mcp'): 'apps',
    ('POST', '/mcp'): 'apps',
    ('GET', '/mcpserver/tokens'): 'apps',
    ('POST', '/mcpserver/tokens'): 'apps',
    ('POST', '/mcpserver/tokens/{token_id}/rotate'): 'apps',
    ('DELETE', '/mcpserver/tokens/{token_id}'): 'apps',
    ('POST', '/mcp/import/apply'): 'apps',
    ('POST', '/mcp/import/preview'): 'apps',
    ('GET', '/mcp/import/sources'): 'apps',
    ('POST', '/mcp/servers'): 'apps',
    ('DELETE', '/mcp/servers/{name}'): 'apps',
    ('PATCH', '/mcp/servers/{name}'): 'apps',
    ('PUT', '/mcp/servers/{name}/policy'): 'apps',
    ('POST', '/mcp/servers/{name}/reload'): 'apps',
    ('POST', '/mcp/servers/{name}/test'): 'apps',
    # 45-b: a search sends the typed words to the public list of extensions
    ('GET', '/mcp/public-search'): 'apps',
    ('GET', '/mcp/servers/{name}/sign-in'): 'apps',
    ('POST', '/mcp/servers/{name}/sign-in'): 'apps',
    ('POST', '/mcp/servers/{name}/tools/{tool}/trust'): 'apps',
    ('PATCH', '/mcp/settings'): 'apps',
    ('POST', '/work-record/other-apps/{name}/connect'): 'apps',
    ('POST', '/work-record/other-apps/{name}/disconnect'): 'apps',
    ('POST', '/plugins/add'): 'apps',
    ('GET', '/plugins/custom-tools'): 'apps',
    ('POST', '/plugins/custom-tools/reload'): 'apps',
    ('POST', '/plugins/custom-tools/starter'): 'apps',
    ('POST', '/plugins/custom-tools/{name}/test'): 'apps',
    ('POST', '/plugins/export'): 'apps',
    ('POST', '/plugins/inspect'): 'apps',
    ('POST', '/plugins/notices/dismiss'): 'apps',
    ('GET', '/plugins/passthrough-preview'): 'apps',
    ('GET', '/plugins/runtimes'): 'apps',
    ('POST', '/plugins/runtimes/install'): 'apps',
    ('POST', '/plugins/scaffold'): 'apps',
    ('POST', '/plugins/suggestions/dismiss'): 'apps',
    ('PATCH', '/plugins/scope'): 'apps',
    ('POST', '/plugins/undo/{undo_id}'): 'apps',
    ('PATCH', '/plugins/{kind}/{item_id}/reach'): 'apps',
    ('POST', '/plugins/{kit_id}/check-update'): 'apps',
    ('POST', '/plugins/{kit_id}/mute-updates'): 'apps',
    ('POST', '/plugins/{kit_id}/remove'): 'apps',
    ('POST', '/plugins/{kit_id}/rollback'): 'apps',
    ('GET', '/plugins/{kit_id}/screen'): 'apps',
    ('POST', '/plugins/{kit_id}/screen-ask'): 'apps',
    ('POST', '/plugins/{kit_id}/update'): 'apps',
    ('GET', '/microapps/thread/{thread_id}'): 'apps',
    ('GET', '/microapps/{microapp_id}'): 'apps',
    ('POST', '/microapps/{microapp_id}/pin'): 'apps',
    ('POST', '/microapps/{microapp_id}/proposals/{proposal_id}/decide'): 'apps',
    ('POST', '/microapps/{microapp_id}/propose'): 'apps',
    ('POST', '/microapps/{microapp_id}/read'): 'apps',
    ('POST', '/microapps/{microapp_id}/rollback'): 'apps',
    ('PUT', '/microapps/{microapp_id}/state'): 'apps',
    ('POST', '/tools/custom'): 'apps',
    ('POST', '/tools/custom/generate'): 'apps',
    ('DELETE', '/tools/custom/{name}'): 'apps',
    ('POST', '/templates/skill-bundles/github/load'): 'apps',
    ('POST', '/templates/skill-bundles/github/preview'): 'apps',
    ('POST', '/templates/skill-bundles/{bundle_id}/load'): 'apps',
    ('POST', '/templates/skill-bundles/{bundle_id}/remove'): 'apps',
    ('POST', '/capability/proposals/{proposal_id}/approve'): 'apps',
    ('POST', '/chat/mcp/elicitations/{ask_id}'): 'apps',
    ('POST', '/chat/mcp/sampling/{ask_id}'): 'apps',
    ('POST', '/skills/proposals/{proposal_id}/approve'): 'apps',
    ('POST', '/skills/proposals/{proposal_id}/own-model/accept'): 'apps',
    # model_servers
    ('POST', '/connections/local-servers/{key}/connect'): 'model_servers',
    ('PUT', '/fleet/code-route'): 'model_servers',
    ('POST', '/fleet/nodes'): 'model_servers',
    ('DELETE', '/fleet/nodes/{node_id}'): 'model_servers',
    ('PATCH', '/fleet/nodes/{node_id}'): 'model_servers',
    ('POST', '/fleet/nodes/{node_id}/detect'): 'model_servers',
    ('POST', '/fleet/nodes/{node_id}/models/download'): 'model_servers',
    ('POST', '/fleet/nodes/{node_id}/models/load'): 'model_servers',
    ('POST', '/fleet/nodes/{node_id}/models/remove'): 'model_servers',
    ('POST', '/fleet/nodes/{node_id}/models/remove/card'): 'model_servers',
    ('POST', '/fleet/nodes/{node_id}/models/unload'): 'model_servers',
    ('POST', '/fleet/nodes/{node_id}/verify'): 'model_servers',
    ('POST', '/fleet/probe'): 'model_servers',
    ('POST', '/fleet/verify-all'): 'model_servers',
    ('DELETE', '/fleet/speech-model'): 'model_servers',
    ('POST', '/fleet/speech-model/cancel'): 'model_servers',
    ('POST', '/fleet/speech-model/download'): 'model_servers',
    ('DELETE', '/voice/speak/download'): 'model_servers',
    ('POST', '/voice/speak/download'): 'model_servers',
    ('POST', '/voice/speak/download/cancel'): 'model_servers',
    # accounts
    ('POST', '/agents/remote'): 'accounts',
    ('DELETE', '/agents/remote/{name}'): 'accounts',
    ('PATCH', '/agents/remote/{name}'): 'accounts',
    ('POST', '/agents/remote/{name}/inbound'): 'accounts',
    ('POST', '/agents/remote/{name}/inbound/disable'): 'accounts',
    ('POST', '/agents/remote/{name}/inbound/enable'): 'accounts',
    ('POST', '/agents/remote/{name}/run'): 'accounts',
    ('POST', '/agents/remote/{name}/test'): 'accounts',
    ('POST', '/brain/profiles'): 'accounts',
    ('DELETE', '/brain/profiles/{profile_id}'): 'accounts',
    ('PATCH', '/brain/profiles/{profile_id}'): 'accounts',
    ('POST', '/brain/profiles/{profile_id}/check'): 'accounts',
    ('POST', '/brain/profiles/{profile_id}/test-save'): 'accounts',
    ('POST', '/build/accounts/{account_id}/default'): 'accounts',
    ('POST', '/build/accounts/{account_id}/usage/refresh'): 'accounts',
    ('DELETE', '/connections/{provider}'): 'accounts',
    ('POST', '/connections/{provider}/default'): 'accounts',
    ('POST', '/ltm/ingest-document'): 'accounts',
    ('POST', '/ltm/sources'): 'accounts',
    ('DELETE', '/ltm/sources/{name}'): 'accounts',
    ('PUT', '/ltm/sources/{name}/roles'): 'accounts',
    ('POST', '/onboarding/use-model'): 'accounts',
    ('POST', '/iron-proxy/accounts'): 'accounts',
    ('POST', '/iron-proxy/accounts/adopt'): 'accounts',
    ('POST', '/iron-proxy/accounts/reorder'): 'accounts',
    ('DELETE', '/iron-proxy/accounts/{account_id}'): 'accounts',
    ('PATCH', '/iron-proxy/accounts/{account_id}'): 'accounts',
    ('POST', '/iron-proxy/accounts/{account_id}/check'): 'accounts',
    ('POST', '/iron-proxy/accounts/{account_id}/open'): 'accounts',
    ('POST', '/iron-proxy/accounts/{account_id}/signin'): 'accounts',
    ('POST', '/iron-proxy/accounts/{account_id}/signout'): 'accounts',
    ('POST', '/iron-proxy/accounts/{account_id}/unpark'): 'accounts',
    ('POST', '/iron-proxy/disable'): 'accounts',
    ('POST', '/iron-proxy/enable'): 'accounts',
    ('GET', '/oauth/{provider}/callback'): 'accounts',
    ('POST', '/oauth/{provider}/complete'): 'accounts',
    ('GET', '/oauth/{provider}/start'): 'accounts',
    # computers
    ('POST', '/agents/task-door/disable'): 'computers',
    ('POST', '/agents/task-door/enable'): 'computers',
    ('POST', '/peer/v1/allows'): 'computers',
    ('POST', '/peer/v1/answer'): 'computers',
    ('POST', '/peer/v1/code'): 'computers',
    ('GET', '/peer/v1/code/folders'): 'computers',
    ('POST', '/peer/v1/hand-over'): 'computers',
    ('PUT', '/peer/v1/hand-over/{hid}/files/{n}'): 'computers',
    ('GET', '/peer/v1/hardware'): 'computers',
    ('GET', '/peer/v1/library/downloads'): 'computers',
    ('POST', '/peer/v1/library/downloads/{download_id}/cancel'): 'computers',
    ('GET', '/peer/v1/library/{server_id}'): 'computers',
    ('POST', '/peer/v1/library/{server_id}/{press}'): 'computers',
    ('GET', '/peer/v1/load'): 'computers',
    ('GET', '/peer/v1/models'): 'computers',
    ('POST', '/peer/v1/models/{server_id}/v1/chat/completions'): 'computers',
    ('GET', '/peers'): 'computers',
    ('GET', '/peers/asks/{ask_id}/names'): 'computers',
    ('POST', '/peers/check'): 'computers',
    ('POST', '/peers/code'): 'computers',
    ('POST', '/peers/code/cancel'): 'computers',
    ('POST', '/peers/join'): 'computers',
    ('POST', '/peers/pair'): 'computers',
    ('POST', '/peers/sync'): 'computers',
    ('POST', '/peers/unpair'): 'computers',
    ('DELETE', '/peers/{name}'): 'computers',
    ('PATCH', '/peers/{name}/address'): 'computers',
    ('PATCH', '/peers/{name}/allows'): 'computers',
    ('POST', '/peers/{name}/answer'): 'computers',
    ('POST', '/peers/{name}/check'): 'computers',
    ('GET', '/peers/{name}/hand-over'): 'computers',
    ('POST', '/peers/{name}/hand-over'): 'computers',
    ('PATCH', '/peers/{name}/send-queued'): 'computers',
    # other_doors
    ('GET', '/agents/task-door/task'): 'other_doors',
    ('POST', '/agents/task-door/task'): 'other_doors',
    ('POST', '/browser/forget'): 'other_doors',
    ('POST', '/browser/pair'): 'other_doors',
    ('POST', '/browser/setup/arm'): 'other_doors',
    ('POST', '/browser/setup/disarm'): 'other_doors',
    ('WS', '/browser/ws'): 'other_doors',
    ('POST', '/comm/slack/events/{name}'): 'other_doors',
    ('POST', '/system/idle'): 'other_doors',
    ('POST', '/system/incident'): 'other_doors',
    ('POST', '/desktop/acting/shown'): 'other_doors',  # H-15: the desktop app says its Stop control is up
    ('GET', '/desktop/acting/tasks'): 'other_doors',  # 35-c: the desktop app reads a task's steps to show Stop
    ('WS', '/voice/wake'): 'other_doors',  # 37-c: "Hey Jarvis" streams THIS PC's microphone, from its own app
    ('POST', '/webhooks/{slug}'): 'other_doors',
    # programs
    ('POST', '/agents/{name}/files/open'): 'programs',
    ('GET', '/audit/export'): 'programs',
    ('GET', '/sessions/{session_id}/export'): 'programs',
    ('DELETE', '/backgrounds/{bg_id}'): 'programs',
    ('POST', '/backgrounds/{bg_id}/download'): 'programs',
    ('POST', '/browser/disconnect'): 'programs',
    ('GET', '/browser/downloads'): 'programs',
    ('POST', '/browser/jarvis/close'): 'programs',
    ('POST', '/browser/jarvis/open'): 'programs',
    ('POST', '/browser/jarvis/precheck'): 'programs',
    ('GET', '/browser/jarvis/view'): 'programs',
    ('POST', '/browser/request-host-permission'): 'programs',
    ('POST', '/browser/test'): 'programs',
    ('POST', '/build/app/sessions/{sid}/checks'): 'programs',
    ('POST', '/build/app/sessions/{sid}/summary/open'): 'programs',
    ('GET', '/build/git/folder'): 'programs',
    ('POST', '/build/git/init'): 'programs',
    ('GET', '/build/sessions/{thread_id}/browser'): 'programs',
    ('GET', '/build/sessions/{thread_id}/browser/shot'): 'programs',
    ('GET', '/changes/{action_id}/before-after'): 'programs',
    ('GET', '/computeruse/approvals'): 'programs',
    ('GET', '/computeruse/runs/{run_id}'): 'programs',
    ('GET', '/computeruse/screen'): 'programs',
    ('GET', '/creative/file-by-path'): 'programs',
    ('POST', '/creative/ingest'): 'programs',
    ('GET', '/creative/playable'): 'programs',
    ('POST', '/creative/publish'): 'programs',
    ('GET', '/creative/studio-media'): 'programs',
    ('GET', '/creative/thumb'): 'programs',
    ('POST', '/creative/transcode'): 'programs',
    ('POST', '/desktop/never'): 'programs',
    ('PATCH', '/desktop/programs'): 'programs',
    ('POST', '/desktop/precheck'): 'programs',  # 35-c: a saved task's pre-check reads a window on the PC
    ('POST', '/documents/batch'): 'programs',
    ('POST', '/documents/batch/preview'): 'programs',
    ('GET', '/documents/blocks'): 'programs',
    ('POST', '/documents/blocks/edit'): 'programs',
    ('GET', '/documents/chart'): 'programs',
    ('POST', '/documents/enhance'): 'programs',
    ('GET', '/documents/file'): 'programs',
    ('POST', '/documents/folder-check'): 'programs',
    ('GET', '/documents/lines'): 'programs',
    ('POST', '/documents/open'): 'programs',
    ('GET', '/documents/page-image'): 'programs',
    ('GET', '/documents/places'): 'programs',
    ('GET', '/documents/preview'): 'programs',
    ('GET', '/documents/read'): 'programs',
    ('GET', '/documents/recording/{recording_id}/lines'): 'programs',
    ('POST', '/documents/redact/apply'): 'programs',
    ('POST', '/documents/redact/scan'): 'programs',
    ('POST', '/documents/save-copy'): 'programs',
    ('GET', '/documents/sheet'): 'programs',
    ('POST', '/documents/sheet/edit'): 'programs',
    ('GET', '/documents/siblings'): 'programs',
    ('POST', '/documents/stack/{plan_id}/apply'): 'programs',
    ('POST', '/documents/upload'): 'programs',
    ('GET', '/documents/versions/{version_id}/blocks'): 'programs',
    ('GET', '/documents/versions/{version_id}/chart'): 'programs',
    ('GET', '/documents/versions/{version_id}/lines'): 'programs',
    ('POST', '/documents/versions/{version_id}/restore'): 'programs',
    ('GET', '/documents/versions/{version_id}/sheet'): 'programs',
    ('POST', '/documents/workfolder'): 'programs',
    ('POST', '/documents/write'): 'programs',
    ('POST', '/editor/open'): 'programs',
    ('POST', '/excel/live/goto'): 'programs',
    ('GET', '/filesearch'): 'programs',
    ('GET', '/filesearch/drives'): 'programs',
    ('GET', '/fs/drives'): 'programs',
    ('GET', '/fs/files'): 'programs',
    ('GET', '/fs/home'): 'programs',
    ('GET', '/fs/list'): 'programs',
    ('POST', '/fs/mkdir'): 'programs',
    ('POST', '/problem-reports/{fp}/send'): 'programs',
    ('PUT', '/profile/share'): 'programs',
    ('POST', '/profile/share/{cli}/keep'): 'programs',
    ('POST', '/profile/share/{cli}/overwrite'): 'programs',
    ('POST', '/self-fixes/{fix_id}/keep'): 'programs',
    ('POST', '/self-fixes/{fix_id}/queue'): 'programs',
    ('POST', '/sentinels'): 'programs',
    ('POST', '/sentinels/poll'): 'programs',
    ('DELETE', '/sentinels/{name}'): 'programs',
    ('PATCH', '/sentinels/{name}'): 'programs',
    ('POST', '/worktrees/prune'): 'programs',
    # phones
    ('GET', '/phone'): 'phones',
    ('POST', '/phone/code'): 'phones',
    ('POST', '/phone/code/cancel'): 'phones',
    ('DELETE', '/phone/devices/{phone_id}'): 'phones',
    ('PATCH', '/phone/devices/{phone_id}'): 'phones',
    ('POST', '/phone/devices/{phone_id}/off'): 'phones',
    ('GET', '/phone/qr.svg'): 'phones',
    ('GET', '/phone/secure'): 'phones',
    ('POST', '/phone/secure'): 'phones',
    ('POST', '/phone/secure/off'): 'phones',
    # restore
    ('DELETE', '/diagnostics/issues'): 'restore',
    ('GET', '/diagnostics/issues'): 'restore',
    ('GET', '/diagnostics/issues/{fingerprint}/bundle'): 'restore',
    ('POST', '/diagnostics/issues/{fingerprint}/resolve'): 'restore',
    ('POST', '/diagnostics/repair'): 'restore',
    ('POST', '/diagnostics/ui-fault'): 'restore',
    ('POST', '/maintenance/restore'): 'restore',
    ('POST', '/maintenance/set-aside/keep'): 'restore',
    ('POST', '/maintenance/set-aside/restore'): 'restore',
    # updates
    ('POST', '/build/app/cli-status/refresh'): 'updates',
    ('POST', '/build/app/cli-status/{tool_id}/update'): 'updates',
    ('POST', '/shutdown'): 'updates',
    ('POST', '/update/apply'): 'updates',
    ('POST', '/update/stable-hold'): 'updates',
    # cards
    ('POST', '/browser/jarvis/replays/{schedule}/allow'): 'cards',
    ('POST', '/desktop/replays/{schedule}/allow'): 'cards',  # 35-c: the yes to run with nobody there
    ('DELETE', '/browser/jarvis/sites/{host}'): 'cards',
    ('PATCH', '/browser/jarvis/sites/{host}'): 'cards',
    ('POST', '/computeruse/approvals/{approval_id}/approve'): 'cards',
    ('POST', '/computeruse/approvals/{approval_id}/deny'): 'cards',
    ('POST', '/computeruse/enable'): 'cards',
    ('PATCH', '/goals/{goal_id}/grants'): 'cards',
    # recorder
    ('POST', '/browser/jarvis/record/start'): 'recorder',
    ('POST', '/browser/jarvis/record/stop'): 'recorder',
    ('POST', '/browser/recordings'): 'recorder',
    # sealed_room
    ('POST', '/build/sessions/{thread_id}/sealed'): 'sealed_room',
    ('POST', '/build/night/room'): 'sealed_room',
    # 29-d: the sealed room's setup on Windows (a download, done at the PC)
    ('POST', '/build/night/room/setup'): 'sealed_room',
    # board_merge
    ('POST', '/board/coding/merge'): 'board_merge',
    # developer
    ('GET', '/docs'): 'developer',
    ('GET', '/docs/oauth2-redirect'): 'developer',
    ('GET', '/openapi.json'): 'developer',
    ('GET', '/redoc'): 'developer',
}
