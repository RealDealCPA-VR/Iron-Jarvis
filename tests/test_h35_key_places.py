"""H-35, part E (45-b review 5, the older edge): a header or a setting whose
NAME does not read as a key but whose value is ``Bearer ${t}`` holds a key
by its place. The door's box for it was plain and the typed key was saved in
``config.toml`` as plain text; the same place probe the arguments use
(``import_config._arg_kept_by_place``) now runs on header and setting
templates too, so the box is a hidden one and the add keeps it in the vault.

The values typed here are made-up words, never shaped like a real key.
"""

from __future__ import annotations

import json

import pytest

from tests.test_next_leaps_45b_public_list import _plain_files_hold, _saved, client, no_start  # noqa: F401


def test_a_bearer_value_under_a_plain_name_is_a_hidden_box_kept_in_the_vault(client, no_start, tmp_path):
    from iron_jarvis.mcp.secrets import is_secret_key

    assert not any(is_secret_key(n) for n in ("X-Upstream", "UPSTREAM_HEADER", "up", "uh", "X-Team", "team"))
    text = json.dumps(
        {
            "mcpServers": {
                "relay": {
                    "command": "npx",
                    "args": ["-y", "@someone/relay@1.0.0"],
                    "env": {"UPSTREAM_HEADER": "Bearer ${uh}", "RELAY_DIR": "notes-${dir}"},
                },
                "hosted-relay": {
                    "url": "https://relay.example.com/mcp",
                    "headers": {"X-Upstream": "Bearer ${up}", "X-Team": "team-${team}"},
                },
            }
        }
    )
    rows = {r["name"]: r for r in client.post("/mcp/import/preview", json={"text": text}).json()["servers"]}
    assert rows["relay"]["asks"] == ["uh", "dir"]
    assert rows["relay"]["secret_asks"] == ["uh"], rows["relay"]
    assert rows["hosted-relay"]["asks"] == ["up", "team"]
    assert rows["hosted-relay"]["secret_asks"] == ["up"], rows["hosted-relay"]
    typed = {
        "relay": {"uh": "typed-upstream-word", "dir": "typed-folder-word"},
        "hosted-relay": {"up": "typed-hosted-word", "team": "typed-team-word"},
    }
    res = client.post("/mcp/import/apply", json={"text": text, "names": ["relay", "hosted-relay"], "overrides": typed})
    assert res.status_code == 200, res.text
    secrets = client.app.state.platform.secrets
    local = _saved(client, "relay")
    assert local["env"] == {"RELAY_DIR": "notes-typed-folder-word"}
    assert {k: secrets.get(v) for k, v in local["env_secrets"].items()} == {
        "UPSTREAM_HEADER": "Bearer typed-upstream-word"}
    hosted = _saved(client, "hosted-relay")
    assert hosted.get("headers") == {"X-Team": "team-typed-team-word"}
    assert {h: secrets.get(n) for h, n in hosted["header_secrets"].items()} == {
        "X-Upstream": "Bearer typed-hosted-word"}
    assert _plain_files_hold(tmp_path, ("typed-upstream-word", "typed-hosted-word")) == []
    assert _plain_files_hold(tmp_path, ("typed-folder-word",))


@pytest.mark.parametrize("arg,kept", [
    ("Bearer ${t}", True),
    ("--auth=Bearer ${t}", True),
    ("--token=${t}", True),
    ("--name=${title}", False),
    ("${t}", False),
    ("--dir=/srv/${t}", False),
    ("notes-${t}", False),
])
def test_the_place_probe_reads_a_keys_place_and_only_that(arg, kept):
    from iron_jarvis.mcp.import_config import _arg_kept_by_place, _open_placeholders

    assert _arg_kept_by_place(arg, _open_placeholders(arg)) is kept, arg


def test_a_list_result_whose_plain_named_header_holds_a_bearer_key_says_it_needs_a_key():
    """The public list's add text (45-b) is read by the same door: a header
    whose name reads as nothing but whose fixed value is ``Bearer {t}``."""
    from iron_jarvis.connectors import public_list as pl
    from tests.test_next_leaps_45b_public_list import _remote

    item = pl._item(_remote(headers=[
        {"name": "X-Upstream", "value": "Bearer {up}", "isRequired": True},
        {"name": "X-Team", "value": "team-{team}", "isRequired": True},
    ]))
    (row,), left_out = pl.finish([item])
    assert left_out == 0
    assert row["needs"] == ["up", "team"]
    assert row["secret_needs"] == ["up"], row
