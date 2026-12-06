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

To make something phone-safe on purpose: take its row out here, in the same
change, and say why in the commit. To add a PC-only tool or kind: add its row
(the tests fail until every PC-only entry of ``phone/allowed`` has one).
"""

from __future__ import annotations

#: Tool name -> (the name of its words in ``phone/allowed``, why it waits for
#: the PC). Each is in ``PHONE_HELD_TOOLS`` with those words, never in
#: ``PHONE_SAFE_RECORD_TOOLS``.
PC_ONLY_TOOLS: dict[str, tuple[str, str]] = {
    # the sealed room (29-b)
    "coding_session_sealed": ("_SEALED_ROOM_WORDS",
                              "off lets a coding session's commands reach your files and the network"),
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
    # where a model's words are sent (11-a)
    "model_server_add": ("_MODEL_SERVERS_WORDS", "a model server is a new place your words are sent"),
    "model_server_default": ("_MODEL_SERVERS_WORDS", "the default model server is where your words go"),
    "model_server_remove": ("_MODEL_SERVERS_WORDS", "model servers are added, changed and removed on the PC only"),
    # accounts (11-a)
    "account_add": ("_ACCOUNTS_WORDS", "an account lets a service in, or sends your data to it"),
    "memory_base_add": ("_ACCOUNTS_WORDS", "a memory base sends what you keep to an outside store"),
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
    # the sealed room (29-b)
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
}
