"""The plug-in contract, version 1 (P0 of ``docs/PACKS-PLAN-2026-12-19.md``).

``contracts/kit/v1/fixtures.json`` is written by hand: each example names the
answer it must get. This file holds ``iron_jarvis.kits.contract`` to every one
of them, and pins the three trust rules the contract itself keeps (a plug-in
never widens, holds no secret, stays in its own folder).
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

from iron_jarvis.kits import contract as C

ROOT = Path(__file__).resolve().parents[1]
V1 = ROOT / "contracts" / "kit" / "v1"


def _read(path: Path) -> str:
    # CI's Windows runners check out with CRLF.
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


EXAMPLES = json.loads(_read(V1 / "fixtures.json"))["examples"]


def _answer(example: dict) -> list[dict[str, str]]:
    """What this implementation says about one example."""
    if "text" in example:
        value, refused = C.parse_manifest(example["text"])
        if refused:
            return [r.as_pair() for r in refused]
    else:
        value = example["manifest"]
    return [r.as_pair() for r in C.validate_manifest(value)]


def _base(**extra) -> dict:
    out = {
        "contract": 1,
        "id": "abc",
        "name": "A",
        "version": "1.0.0",
        "units": [{"kind": "skill", "path": "skills/a"}],
    }
    out.update(extra)
    return out


def _codes(manifest) -> list[str]:
    return [r.code for r in C.validate_manifest(manifest)]


# --------------------------------------------------------------------------- #
# The examples are the contract.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("example", EXAMPLES, ids=[e["name"] for e in EXAMPLES])
def test_every_example_gets_the_answer_it_names(example):
    assert _answer(example) == example["expect"]


def test_the_examples_are_well_formed_and_use_only_known_codes():
    names = [e["name"] for e in EXAMPLES]
    assert len(names) == len(set(names)), "two examples share a name"
    for example in EXAMPLES:
        assert ("manifest" in example) != ("text" in example), example["name"]
        for pair in example["expect"]:
            assert set(pair) == {"code", "where"}, example["name"]
            assert pair["code"] in C.REFUSALS, example["name"]


def test_every_refusal_code_has_an_example_or_is_named_here():
    """A code no example reaches is a code two implementations can disagree
    on. ``too_large`` cannot be an example (a quarter of a megabyte in the
    fixtures file) and has its own test below."""
    reached = {pair["code"] for e in EXAMPLES for pair in e["expect"]}
    assert set(C.REFUSALS) - reached == {"too_large"}


def test_the_examples_hold_both_valid_and_refused_manifests():
    valid = [e for e in EXAMPLES if not e["expect"]]
    assert len(valid) >= 4 and len(EXAMPLES) - len(valid) >= 40


# --------------------------------------------------------------------------- #
# Reading.
# --------------------------------------------------------------------------- #
def test_a_manifest_over_the_limit_is_refused_before_it_is_read():
    body = json.dumps(_base(description="x")).encode()
    padding = b" " * (C.MANIFEST_MAX_BYTES - len(body))
    value, refused = C.parse_manifest(body + padding)
    assert refused == [] and value["id"] == "abc"  # exactly at the limit: read
    value, refused = C.parse_manifest(body + padding + b" ")
    assert value is None and [r.code for r in refused] == ["too_large"]


def test_the_limit_counts_bytes_not_characters():
    # 100,000 three-byte characters are 300,000 bytes: over, though under in characters.
    text = json.dumps(_base(description="\u20ac" * 100_000), ensure_ascii=False)
    assert len(text) < C.MANIFEST_MAX_BYTES < len(text.encode("utf-8"))
    assert [r.code for r in C.parse_manifest(text)[1]] == ["too_large"]


def test_bytes_that_are_not_utf8_are_not_json():
    assert [r.code for r in C.parse_manifest(b'{"name": "\xff"}')[1]] == ["not_json"]


#: A well-formed fingerprint and commit (not real ones).
PRINT = "sha256:" + "0123456789abcdef" * 4
COMMIT = "0123456789abcdef" * 2 + "01234567"
GITHUB = "https://github.com/example-owner/example-project"


# --------------------------------------------------------------------------- #
# The trust rules the contract keeps.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("key", sorted(C.GRANT_KEYS))
def test_a_plug_in_never_widens_at_any_level(key):
    """Every grant key, at every level a manifest has."""
    assert _codes(_base(**{key: True})) == ["grants_refused"]
    assert _codes(_base(units=[{"kind": "skill", "path": "s", key: True}])) == ["grants_refused"]
    assert _codes(_base(needs={key: True})) == ["grants_refused"]
    assert _codes(_base(needs={"plugins": [{"id": "other", key: True}]})) == ["grants_refused"]
    assert _codes(_base(needs={"programs": [{"name": "node", key: True}]})) == ["grants_refused"]
    assert _codes(_base(needs={"packages": {"count": 0, "fingerprint": PRINT, key: True}})) == ["grants_refused"]
    assert _codes(_base(source={"kind": "app", "address": "example.com", key: True})) == ["grants_refused"]
    assert _codes(_base(reach={"pc": "sealed", key: True})) == ["grants_refused"]
    assert _codes(_base(own_pages=[{"address": "http://127.0.0.1:8765/", key: True}])) == ["grants_refused"]


@pytest.mark.parametrize("key", sorted(C.SECRET_KEYS))
def test_a_plug_in_holds_no_secret_at_any_level(key):
    assert _codes(_base(**{key: "placeholder"})) == ["secret_refused"]
    assert _codes(_base(source={"kind": "app", "address": "example.com", key: "placeholder"})) == ["secret_refused"]
    assert _codes(_base(reach={"pc": "sealed", key: "placeholder"})) == ["secret_refused"]
    assert _codes(_base(own_pages=[{"address": "http://127.0.0.1:8765/", key: "placeholder"}])) == ["secret_refused"]
    assert _codes(_base(units=[{"kind": "tool", "path": "t.json", key: "placeholder"}])) == [
        "secret_refused"
    ]


@pytest.mark.parametrize("spelling", ["auto-approve", "AUTO_APPROVE", " Auto-Approve ", "Trust-All"])
def test_a_grant_key_is_caught_however_it_is_spelled(spelling):
    assert _codes(_base(**{spelling: True})) == ["grants_refused"]


def test_the_grant_keys_cover_what_an_extension_and_an_agent_could_be_opened_with():
    """The words the existing stores use to widen: an extension's row
    (``mcp/policy.py``, ``mcp/pack_door.py``) and an agent's row
    (``agents/dynamic_models.py``). A plug-in's part is later handed to those
    doors, so each of their widening words must already be refused here."""
    assert {"auto_approve", "trust_all", "approval", "approval_mode", "permission_overrides"} <= C.GRANT_KEYS
    assert {"env_secrets", "arg_secrets", "header_secrets", "url_secret"} <= C.SECRET_KEYS


@pytest.mark.parametrize(
    "path",
    [
        "..", "../a", "a/../b", "a/./b", "/a", "a/", "a//b", "a\\b", "C:/a", "c:a", "~/a", "a b",
        "a/b.", ".a", "a/.git", "con", "a/Com1.json", "a/lpt9", "a/nul.tar.gz", "a/b/c/d/e/f/g/h/i",
        "a/\u00e9", "a\x00b", "a/b\n", "",
    ],
)
def test_a_path_that_could_leave_the_pack_or_cannot_exist_everywhere_is_refused(path):
    for kind in ("skill", "workflow"):
        assert C.path_refusal(kind, path), (kind, path)


@pytest.mark.parametrize("path", ["a", "skills/a", "a/b/c/d/e/f/g/h", "A-1_b/c.d", "console", "a/com10"])
def test_an_ordinary_folder_path_is_accepted(path):
    assert C.path_refusal("skill", path) == ""


def test_path_segments_cannot_end_in_a_newline():
    """``$`` in a Python pattern also matches before a final newline; the
    segment rule must not."""
    assert C.path_refusal("skill", "skills/a\n")
    assert _codes(_base(id="abc\n")) == ["bad_id"]
    assert _codes(_base(version="1.0.0\n")) == ["bad_version"]


# --------------------------------------------------------------------------- #
# Nothing is guessed, and everything is reported.
# --------------------------------------------------------------------------- #
def test_the_answer_is_sorted_by_where_then_code():
    found = C.validate_manifest({"units": [{"kind": 1, "path": 2, "zz": 3}], "name": 5, "aa": 1})
    pairs = [(r.where, r.code) for r in found]
    assert pairs == sorted(pairs) and len(pairs) >= 7


def test_the_validator_never_changes_what_it_is_given():
    manifest = _base(
        needs={"plugins": [{"id": "other"}], "programs": [{"name": "npx"}]},
        source={"kind": "github", "address": "https://github.com/a/b"},
        reach={"pc": "sealed", "places": ["*"]},
    )
    before = json.dumps(manifest, sort_keys=True)
    C.validate_manifest(manifest)
    assert json.dumps(manifest, sort_keys=True) == before


@pytest.mark.parametrize("value", [None, 1, "text", [], True, 1.5])
def test_anything_that_is_not_an_object_is_refused_whole(value):
    assert [r.as_pair() for r in C.validate_manifest(value)] == [{"code": "not_an_object", "where": ""}]


def test_the_most_items_allowed_is_accepted_and_one_more_is_not():
    units = [{"kind": "skill", "path": f"s{i}"} for i in range(C.UNITS_MAX)]
    assert _codes(_base(units=units)) == []
    assert _codes(_base(units=units + [{"kind": "skill", "path": "one-more"}])) == ["too_long"]


# --------------------------------------------------------------------------- #
# The published files.
# --------------------------------------------------------------------------- #
def _gen():
    spec = importlib.util.spec_from_file_location("gen_kit_contract", ROOT / "scripts" / "gen_kit_contract.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_published_files_are_in_step_with_the_code():
    assert _gen().stale() == [], "run: uv run python scripts/gen_kit_contract.py"


def test_the_generator_notices_a_changed_file(tmp_path, monkeypatch):
    gen = _gen()
    monkeypatch.setattr(gen, "OUT", tmp_path)
    assert sorted(gen.stale()) == ["manifest.schema.json", "rules.json", "unit.schema.json"]
    assert gen.main([]) == 0 and gen.stale() == []
    target = tmp_path / "rules.json"
    target.write_text(target.read_text(encoding="utf-8").replace('"units_max": 200', '"units_max": 201'), encoding="utf-8")
    assert gen.stale() == ["rules.json"] and gen.main(["--check"]) == 1
    # A Windows checkout's line ends are not a change.
    assert gen.main([]) == 0
    target.write_bytes(target.read_bytes().replace(b"\n", b"\r\n"))
    assert gen.stale() == []


def test_the_schema_and_the_validator_name_the_same_keys_kinds_and_limits():
    schema = json.loads(_read(V1 / "manifest.schema.json"))
    assert tuple(schema["properties"]) == C.TOP_KEYS
    assert tuple(schema["required"]) == C.TOP_REQUIRED
    item = schema["properties"]["units"]["items"]
    assert tuple(item["properties"]) == C.UNIT_KEYS
    assert tuple(item["properties"]["kind"]["enum"]) == C.KINDS
    assert schema["properties"]["units"]["maxItems"] == C.UNITS_MAX
    props = schema["properties"]
    for name, keys, required in [
        ("source", C.SOURCE_KEYS, C.SOURCE_REQUIRED),
        ("reach", C.REACH_KEYS, C.REACH_REQUIRED),
        ("needs", C.NEEDS_KEYS, ()),
    ]:
        assert tuple(props[name]["properties"]) == keys, name
        assert tuple(props[name].get("required", ())) == required, name
    needs = props["needs"]["properties"]
    assert tuple(needs["programs"]["items"]["properties"]) == C.PROGRAM_KEYS
    assert tuple(needs["packages"]["properties"]) == C.PACKAGES_KEYS
    assert tuple(needs["plugins"]["items"]["properties"]) == C.NEED_KEYS
    assert tuple(props["own_pages"]["items"]["properties"]) == C.OWN_PAGE_KEYS
    assert tuple(props["source"]["properties"]["kind"]["enum"]) == C.SOURCE_KINDS
    assert tuple(props["reach"]["properties"]["pc"]["enum"]) == C.REACH_PC
    assert tuple(props["logins"]["enum"]) == C.LOGINS
    assert props["reach"]["properties"]["places"]["maxItems"] == C.PLACES_MAX
    assert props["own_pages"]["maxItems"] == C.OWN_PAGES_MAX
    rules = json.loads(_read(V1 / "rules.json"))
    assert rules["refusals"].keys() == C.REFUSALS.keys()
    assert rules["grant_keys"] == sorted(C.GRANT_KEYS)
    unit = json.loads(_read(V1 / "unit.schema.json"))
    assert tuple(unit["properties"]["origin"]["enum"]) == C.ORIGINS


def test_every_valid_example_also_fits_the_published_schemas_shape():
    """No JSON Schema library ships with Iron Jarvis, so this checks the part
    of the schema a wrong edit would most likely break: every valid example
    uses only keys the schema lists, and every pattern in the schema accepts
    the example's value."""
    schema = json.loads(_read(V1 / "manifest.schema.json"))
    props = schema["properties"]
    for example in EXAMPLES:
        if example["expect"] or "manifest" not in example:
            continue
        manifest = example["manifest"]
        for key, value in manifest.items():
            assert key in props or key.startswith("x-"), (example["name"], key)
            pattern = props.get(key, {}).get("pattern")
            if pattern:
                assert re.search(pattern, value), (example["name"], key)


def test_the_package_imports_nothing_it_does_not_need():
    """The contract is pure: a second implementation has only these rules to
    follow, so this one must not lean on the rest of Iron Jarvis."""
    source = _read(ROOT / "src" / "iron_jarvis" / "kits" / "contract.py")
    imports = re.findall(r"^(?:from|import)\s+(\S+)", source, flags=re.M)
    assert sorted(imports) == ["__future__", "dataclasses", "json", "re", "typing"]


# --------------------------------------------------------------------------- #
# What was approved is what runs; what it may reach is written narrowly.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "revision",
    ["main", "v1.2.3", "HEAD", "0123456", COMMIT[:39], COMMIT + "0", COMMIT.upper(), "refs/heads/main", COMMIT + "\n"],
)
def test_a_github_source_is_pinned_to_one_full_commit_and_nothing_else(revision):
    """A branch, a tag and a short commit can all point somewhere else after
    the user's yes. Only a full commit cannot."""
    assert _codes(_base(source={"kind": "github", "address": GITHUB, "revision": COMMIT})) == []
    found = C.validate_manifest(_base(source={"kind": "github", "address": GITHUB, "revision": revision}))
    assert [r.as_pair() for r in found] == [{"code": "not_pinned", "where": "/source/revision"}]


@pytest.mark.parametrize(
    "address",
    [
        GITHUB + "/",
        GITHUB + ".git/hooks",
        GITHUB + "/tree/main",
        GITHUB + "?ref=main",
        GITHUB + "#readme",
        "https://github.com/example-owner",
        "https://GitHub.com/example-owner/example-project",
        "https://someone@github.com/example-owner/example-project",
        "https://github.com.example.org/example-owner/example-project",
        "https://example.org/github.com/example-owner/example-project",
        "git@github.com:example-owner/example-project",
        GITHUB + "\n",
    ],
)
def test_a_github_address_is_the_project_and_nothing_else(address):
    found = C.validate_manifest(_base(source={"kind": "github", "address": address, "revision": COMMIT}))
    assert [r.as_pair() for r in found] == [{"code": "bad_address", "where": "/source/address"}]


@pytest.mark.parametrize(
    "place",
    ["*", "*.example.com", "example.*", ".example.com", "example.com.", "example..com", "-a.example.com",
     "a-.example.com", "EXAMPLE.com", "example.com:443", "https://example.com", "example.com/x", "user@example.com",
     "localhost", "com", "", " example.com", "example.com\n", "exa mple.com", "a" * 64 + ".example.com"],
)
def test_a_place_is_one_whole_host_name_never_everywhere(place):
    assert _codes(_base(reach={"pc": "sealed", "places": ["ok.example.com"]})) == []
    found = C.validate_manifest(_base(reach={"pc": "sealed", "places": [place]}))
    assert [r.as_pair() for r in found] == [{"code": "bad_place", "where": "/reach/places/0"}]


@pytest.mark.parametrize(
    "address",
    ["http://localhost:8765/", "https://127.0.0.1:8765/", "http://127.0.0.1/", "http://127.0.0.1:0/",
     "http://127.0.0.1:08765/", "http://127.0.0.2:8765/", "http://127.0.0.1.example.com:8765/",
     "http://0.0.0.0:8765/", "http://192.168.1.5:8765/", "http://127.0.0.1:8765/?next=x",
     "http://127.0.0.1:8765/a#b", "http://127.0.0.1:8765@example.com/", "http://127.0.0.1:876543/",
     "//127.0.0.1:8765/", "http://127.0.0.1:8765/\n"],
)
def test_a_page_of_its_own_is_on_this_pc_only(address):
    assert _codes(_base(own_pages=[{"address": "http://127.0.0.1:8765/logins/index.html"}])) == []
    found = C.validate_manifest(_base(own_pages=[{"address": address}]))
    assert [r.as_pair() for r in found] == [{"code": "bad_address", "where": "/own_pages/0/address"}]


def test_a_single_file_is_pinned_by_its_fingerprint_and_a_folder_is_not():
    assert _codes(_base(source={"kind": "file", "address": "a.html"})) == ["not_pinned"]
    assert _codes(_base(source={"kind": "file", "address": "a.html", "fingerprint": PRINT})) == []
    assert _codes(_base(source={"kind": "folder", "address": "C:/Projects/Example"})) == []
    assert _codes(_base(source={"kind": "app", "address": "https://app.example.com"})) == []


@pytest.mark.parametrize("value", ["SHA256:" + "0" * 64, "sha256:" + "0" * 63, "sha256:" + "0" * 65, "sha256:" + "G" * 64,
                                   "md5:" + "0" * 32, "0" * 64, PRINT + "\n", ""])
def test_a_fingerprint_is_one_exact_shape(value):
    found = C.validate_manifest(_base(needs={"packages": {"count": 1, "fingerprint": value}}))
    assert [r.as_pair() for r in found] == [{"code": "bad_fingerprint", "where": "/needs/packages/fingerprint"}]


def test_with_no_reach_written_a_plug_in_is_shut_in():
    """The narrowest answer is the one nobody had to write. The contract says
    so in its rules file, where a second implementation reads it."""
    rules = json.loads(_read(V1 / "rules.json"))
    assert rules["reach"].startswith("absent means pc sealed and no places")
    assert rules["reach_pc"][0] == "sealed" and C.REACH_PC[0] == "sealed"


def test_every_kind_has_exactly_one_file_shape():
    """A skill is a folder, a saved page is .html, everything else is .json:
    the right shape passes and each wrong one is refused."""
    shapes = {"folder": "parts/thing", ".json": "parts/thing.json", ".html": "parts/thing.html"}
    for kind in C.KINDS:
        right = "folder" if kind in C.FOLDER_KINDS else C.KIND_SUFFIX.get(kind, C.FILE_SUFFIX)
        for shape, path in shapes.items():
            got = _codes(_base(units=[{"kind": kind, "path": path}]))
            # A skill's folder may be named anything that is not a .json file.
            allowed = shape == right or (kind in C.FOLDER_KINDS and shape == ".html")
            assert got == ([] if allowed else ["bad_path"]), (kind, shape)
