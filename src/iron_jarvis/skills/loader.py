"""Skill loading (§23).

Parses a ``SKILL.md`` file with YAML frontmatter into a :class:`Skill`. The
frontmatter carries ``name`` / ``description``; the markdown body becomes the
skill's ``instructions``. Optional ``examples/``, ``scripts/`` and ``templates/``
subfolders are discovered as filename lists.

Provenance (v1.297.0, the skill curator): the frontmatter may also carry
``created_by`` ("user" | "agent" | "proposal"), ``created_session`` (the
session that wrote it, or ""), ``pinned`` (bool) and ``archived_at`` (ISO
timestamp, present only on an archived copy). A SKILL.md without them is a
user-authored, unpinned skill — every pre-wave file reads exactly as before.
Any OTHER key in the frontmatter is preserved on rewrite: the writers here
round-trip the whole frontmatter dict instead of rebuilding it from the two
fields they know.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_YAML_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_REAL_OS_ISJUNCTION = getattr(os.path, "isjunction", None)
_REPARSE_MOUNT_POINT = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
_REPARSE_SYMLINK = getattr(stat, "IO_REPARSE_TAG_SYMLINK", None)

SKILL_FILE = "SKILL.md"

#: Who wrote a skill. "user" is the default and the only value a plain
#: SKILL.md (no provenance keys) ever reads as.
#: v1.464.0: "starter" (a starter bundle the user loaded: Iron Jarvis's own
#: words) and "github" (loaded from a GitHub repository: somebody else's).
CREATED_BY_VALUES = ("user", "agent", "proposal", "recording", "starter", "github", "plugin")


def slugify(name: str) -> str:
    """A safe directory slug for a skill name (letters/digits/dash)."""
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    return slug or "skill"


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    """Split ``--- yaml --- body`` into (metadata, body)."""
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            meta = yaml.load(parts[1], Loader=_YAML_SAFE_LOADER) or {}
            if not isinstance(meta, dict):
                meta = {}
            return meta, parts[2].lstrip("\n")
    return {}, text


def compose_skill_md(meta: dict[str, Any], body: str) -> str:
    """Canonical SKILL.md text: the WHOLE ``meta`` dict as frontmatter (keys in
    insertion order, unknown keys included) + the body."""
    # yaml.safe_dump escapes special chars, so a name with ':' or quotes is safe.
    front = yaml.safe_dump(dict(meta), sort_keys=False, allow_unicode=True).strip()
    return f"---\n{front}\n---\n\n{(body or '').strip()}\n"


def read_skill_md(
    skill_dir: Path, *, _ancestor_cache: dict[str, bool] | None = None
) -> tuple[dict[str, Any], str]:
    """``(frontmatter dict, body)`` of ``<skill_dir>/SKILL.md``.

    Raises ``FileNotFoundError`` when there is no SKILL.md, and ``ValueError``
    when ``skill_dir``, an ancestor, or ``SKILL.md`` is a symbolic link or
    Windows NTFS junction (C21-A6).
    """
    sdir = Path(skill_dir)
    md = sdir / SKILL_FILE
    # Check ancestors BEFORE lstat(sdir) so a junction ancestor is never
    # traversed (e.g., into a UNC share) before rejection.
    if _has_link_or_junction_ancestor(sdir, _cache=_ancestor_cache, _skip_self=True):
        raise ValueError(
            "skill folder or SKILL.md cannot be or traverse a symbolic link or junction"
        )
    sdir_bad, _ = _lstat_safe(sdir)
    if sdir_bad:
        raise ValueError(
            "skill folder or SKILL.md cannot be or traverse a symbolic link or junction"
        )
    if _ancestor_cache is not None:
        _ancestor_cache[os.path.normcase(os.path.abspath(str(sdir)))] = False
    md_bad, md_st = _lstat_safe(md)
    if md_bad:
        raise ValueError(
            "skill folder or SKILL.md cannot be or traverse a symbolic link or junction"
        )
    if md_st is None or not stat.S_ISREG(md_st.st_mode):
        raise FileNotFoundError(f"no {SKILL_FILE} found in skill dir: {skill_dir}")
    return _parse_frontmatter(md.read_text(encoding="utf-8"))


_POSIX_OS_SYMLINK_DIRS: frozenset[str] = frozenset({"/var", "/tmp", "/etc"})


def _lstat_safe(path: Path) -> tuple[bool, os.stat_result | None]:
    """Single-``lstat`` symlink + Windows NTFS junction check (C15-A5 / PERF-2).

    Returns ``(is_link_or_junction_or_error, stat_result_or_None)``. Fails
    closed (``(True, None)``) on unexpected OS/value errors; a missing path
    returns ``(False, None)``. Honors test monkeypatches on
    ``os.path.isjunction`` while avoiding a redundant second ``lstat`` syscall
    in production.
    """
    cur_isj = getattr(os.path, "isjunction", None)
    if cur_isj is not _REAL_OS_ISJUNCTION and callable(cur_isj):
        try:
            if cur_isj(str(path)):
                return True, None
        except OSError:
            return True, None
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False, None
    except (OSError, ValueError):
        return True, None
    if stat.S_ISLNK(st.st_mode):
        return True, st
    if _REPARSE_MOUNT_POINT is not None:
        tag = getattr(st, "st_reparse_tag", 0)
        if tag == _REPARSE_MOUNT_POINT or (
            _REPARSE_SYMLINK is not None and tag == _REPARSE_SYMLINK
        ):
            return True, st
    elif os.name == "nt" and callable(_REAL_OS_ISJUNCTION):
        try:
            if _REAL_OS_ISJUNCTION(str(path)):
                return True, st
        except OSError:
            return True, st
    return False, st


def _entry_is_link_or_junction(entry: os.DirEntry[str]) -> bool:
    """Zero-syscall symlink/junction check on an ``os.DirEntry`` (falls back
    to ``_lstat_safe`` when ``os.path.isjunction`` is monkeypatched)."""
    cur_isj = getattr(os.path, "isjunction", None)
    if cur_isj is not _REAL_OS_ISJUNCTION and callable(cur_isj):
        return _lstat_safe(Path(entry.path))[0]
    try:
        if entry.is_symlink():
            return True
        is_junc = getattr(entry, "is_junction", None)
        if callable(is_junc):
            if is_junc():
                return True
        elif _REPARSE_MOUNT_POINT is not None:
            st = entry.stat(follow_symlinks=False)
            tag = getattr(st, "st_reparse_tag", 0)
            if tag == _REPARSE_MOUNT_POINT or (
                _REPARSE_SYMLINK is not None and tag == _REPARSE_SYMLINK
            ):
                return True
    except (OSError, ValueError):
        return True
    return False


def _is_link_or_junction(path: Path) -> bool:
    """C15-A5 (P0): True if *path* is a symlink or Windows NTFS directory
    junction; fails closed on OS errors."""
    return _lstat_safe(path)[0]


def _has_link_or_junction_ancestor(
    path: Path,
    *,
    stop_at: Path | None = None,
    _cache: dict[str, bool] | None = None,
    _skip_self: bool = False,
) -> bool:
    """C15-A5 (P0): True if *path* or any ancestor up to *stop_at* (or root)
    is a symlink or Windows NTFS directory junction.

    Optional per-scan ``_cache`` memoizes ancestor verdicts strictly within a
    single discovery/load pass (never shared globally across calls).
    """
    cur = Path(os.path.abspath(str(path)))
    if stop_at is None and _cache is not None:
        chain: list[str] = []
        node = cur
        first = True
        bad = False
        while True:
            if first and _skip_self:
                first = False
                parent = node.parent
                if parent == node:
                    break
                node = parent
                continue
            if not first and os.name != "nt" and str(node) in _POSIX_OS_SYMLINK_DIRS:
                parent = node.parent
                if parent == node:
                    break
                node = parent
                continue
            key = os.path.normcase(str(node))
            cached = _cache.get(key)
            if cached is not None:
                bad = cached
                break
            chain.append(key)
            if _is_link_or_junction(node):
                bad = True
                break
            first = False
            parent = node.parent
            if parent == node:
                break
            node = parent
        for k in chain:
            _cache[k] = bad
        return bad
    if not _skip_self and _is_link_or_junction(cur):
        return True
    stop_abs = Path(os.path.abspath(str(stop_at))) if stop_at is not None else None
    stop_resolved: Path | None = None
    if stop_at is not None:
        # C15-A5: Inspect stop_at for link/junction BEFORE calling Path.resolve()
        # so a junction pointing at a UNC share is rejected without resolving it.
        if _is_link_or_junction(Path(stop_at)) or (
            stop_abs is not None and _is_link_or_junction(stop_abs)
        ):
            return True
        try:
            stop_resolved = Path(stop_at).resolve()
        except OSError:
            return True
    while True:
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
        if os.name != "nt" and stop_resolved is None and str(cur) in _POSIX_OS_SYMLINK_DIRS:
            continue
        if _is_link_or_junction(cur):
            return True
        if stop_resolved is not None:
            if cur == stop_abs:
                return False
            try:
                if cur.resolve() == stop_resolved:
                    return False
            except OSError:
                return True
    return False


def write_skill_md(
    skill_dir: Path,
    meta: dict[str, Any],
    body: str,
    *,
    skills_root: Path | None = None,
) -> Path:
    """Write ``<skill_dir>/SKILL.md`` from a frontmatter dict + body.

    C15-A5 (P0): Refuses symlinks and Windows NTFS junctions on ``skill_dir``,
    any ancestor under ``skills_root`` (or root), and ``SKILL.md`` itself.
    """
    skill_dir = Path(skill_dir)
    md = skill_dir / SKILL_FILE
    if (
        _is_link_or_junction(skill_dir)
        or _has_link_or_junction_ancestor(skill_dir, stop_at=skills_root)
        or _is_link_or_junction(md)
    ):
        raise ValueError(
            "skill folder or SKILL.md cannot be or traverse a symbolic link or junction"
        )
    skill_dir.mkdir(parents=True, exist_ok=True)
    if _is_link_or_junction(skill_dir) or _is_link_or_junction(md):
        raise ValueError(
            "skill folder or SKILL.md cannot be a symbolic link or junction"
        )
    md.write_text(compose_skill_md(meta, body), encoding="utf-8")
    return md


def update_frontmatter(skill_dir: Path, **changes: Any) -> dict[str, Any]:
    """Rewrite ONLY the frontmatter of an existing SKILL.md.

    Every existing key (known or not) survives; a change whose value is
    ``None`` REMOVES that key. The body is written back untouched. Returns the
    frontmatter as written.
    """
    meta, body = read_skill_md(skill_dir)
    for key, value in changes.items():
        if value is None:
            meta.pop(key, None)
        else:
            meta[key] = value
    write_skill_md(skill_dir, meta, body)
    return meta


def save_skill(
    skills_root: Path,
    name: str,
    description: str,
    instructions: str,
    *,
    created_by: str | None = None,
    created_session: str | None = None,
    pinned: bool | None = None,
    client: str | None = None,
    local_only: bool | None = None,
) -> Path:
    """Write ``<skills_root>/<slug>/SKILL.md`` and return its dir.

    The frontmatter carries the display name + description; the body is the
    instructions. Overwrites an existing skill of the same slug (edit in
    place) — and when it does, every frontmatter key the file already had
    (provenance, pin, anything unknown) is carried over, so an edit never
    strips who wrote a skill or un-pins it.

    Provenance kwargs (v1.297.0): a value given here WINS; ``None`` keeps the
    file's existing value, and a brand-new file with ``None`` is a plain
    user-authored, unpinned skill (the keys are not written at all, so a
    user's own skill files look exactly as they always did).
    Raises ``ValueError`` on an empty name or empty instructions.
    """
    name = (name or "").strip()
    instructions = (instructions or "").strip()
    if not name:
        raise ValueError("skill name is required")
    if not instructions:
        raise ValueError("skill instructions are required")
    if created_by is not None and created_by not in CREATED_BY_VALUES:
        raise ValueError(f"created_by must be one of {CREATED_BY_VALUES}")
    skills_root_p = Path(skills_root)
    skill_dir = skills_root_p / slugify(name)
    md_path = skill_dir / SKILL_FILE
    if (
        _is_link_or_junction(skill_dir)
        or _has_link_or_junction_ancestor(skill_dir, stop_at=skills_root_p)
        or _is_link_or_junction(md_path)
    ):
        raise ValueError(
            "skill folder or SKILL.md cannot be or traverse a symbolic link or junction"
        )
    existing: dict[str, Any] = {}
    if md_path.is_file():
        try:
            existing, _ = read_skill_md(skill_dir)
        except Exception:  # noqa: BLE001 — a mangled file is simply overwritten
            existing = {}
    meta: dict[str, Any] = {"name": name, "description": (description or "").strip()}
    for key, value in existing.items():
        if key not in meta:
            meta[key] = value
    if created_by is not None:
        meta["created_by"] = created_by
    if created_session is not None:
        meta["created_session"] = str(created_session)
    if pinned is not None:
        meta["pinned"] = bool(pinned)
    if client is not None:
        # Next leaps 19-c: a skill for ONE client (``skills/client_only``).
        meta["client"] = str(client)
    if local_only is not None:
        # C7-A9 (P1): a skill authored in a Local-only turn stays Local only.
        if local_only:
            meta["local_only"] = True
        else:
            meta.pop("local_only", None)
    write_skill_md(skill_dir, meta, instructions, skills_root=skills_root_p)
    return skill_dir


@dataclass
class Skill:
    """A reusable instruction bundle (§23)."""

    name: str
    description: str
    instructions: str
    dir: Path
    examples: list[str] = field(default_factory=list)
    scripts: list[str] = field(default_factory=list)
    templates: list[str] = field(default_factory=list)
    #: Where this skill came from — "builtin", "user", "claude", "codex", or
    #: "custom" (a user-added search path). Surfaced in the dashboard so it's
    #: clear which skills are Iron Jarvis's own vs pulled in from Claude/Codex.
    source: str = "user"
    #: Provenance (v1.297.0): who wrote the file — "user" (the default, and
    #: what any SKILL.md without the key reads as), "agent" (``skill_create``
    #: from a run) or "proposal" (an approved learning-engine draft).
    created_by: str = "user"
    #: The session that wrote it, or "" when nobody recorded one.
    created_session: str = ""
    #: A pinned skill is exempt from the curator's automatic sweep.
    pinned: bool = False
    #: ISO timestamp stamped when the curator archived this copy; "" live.
    archived_at: str = ""
    #: v1.417.0 (skill parity): the frontmatter the harnesses a skill came
    #: from honour (Claude Code 2.1.316, Codex 0.157.0, Grok, Pi, OpenCode —
    #: the Agent Skills fields). ``when_to_use`` (``when_to_use`` /
    #: ``when-to-use``) is added to the listing's description as Claude Code
    #: does ("<description> - <when to use>").
    when_to_use: str = ""
    #: False when ``disable-model-invocation: true`` (Claude Code, Grok, Pi)
    #: or Codex's ``agents/openai.yaml`` says ``policy:
    #: allow_implicit_invocation: false``: the skill is not listed to the
    #: model, not found by ``skill_search`` and ``skill_load`` refuses it —
    #: only the user's "/name" runs it.
    model_invocable: bool = True
    #: False when ``user-invocable: false``: not offered in the "/" menu (the
    #: model may still load it).
    user_invocable: bool = True
    #: ``arguments`` — the NAMED ``$name`` placeholders (Claude Code).
    argument_names: tuple[str, ...] = ()
    #: ``argument-hint`` — the "/" menu's hint.
    argument_hint: str = ""
    #: ``allowed-tools`` as written. READ, NEVER OBEYED: Iron Jarvis's own
    #: approval rules decide every call (a skill never grants a tool).
    allowed_tools: tuple[str, ...] = ()
    #: Next leaps 19-c: ``client: client_<12 hex>`` — a skill made from ONE
    #: client's work, offered to a model only in that client's own folders
    #: (``skills/client_only.may_offer``). "" = everyone's. A value that is
    #: not a client id is kept as written, so the gate refuses it everywhere.
    client: str = ""
    #: C7-A9 (P1): True when ``local_only: true`` is recorded in frontmatter
    #: (authored during a Local-only turn). Offered/loadable only when the
    #: active turn stays on this network (``egress.may_recall_local_only_chats``).
    local_only: bool = False


def _list_files(
    directory: Path, *, _ancestor_cache: dict[str, bool] | None = None
) -> list[str]:
    """Return sorted filenames directly inside ``directory`` (empty if absent),
    refusing symlinked/junctioned directories or entries (C21-A6)."""
    d = Path(directory)
    # Verify ancestors BEFORE lstat(d) so a junctioned parent is never
    # traversed (O(1) dict hit via _ancestor_cache during load_skill/repopulate).
    if _has_link_or_junction_ancestor(d, _cache=_ancestor_cache, _skip_self=True):
        return []
    is_bad, st = _lstat_safe(d)
    if is_bad or st is None or not stat.S_ISDIR(st.st_mode):
        return []
    try:
        names: list[str] = []
        with os.scandir(d) as it:
            for entry in it:
                if _entry_is_link_or_junction(entry):
                    continue
                try:
                    if entry.is_file(follow_symlinks=False):
                        names.append(entry.name)
                except OSError:
                    continue
        names.sort()
        return names
    except OSError:
        return []


def _created_by(meta: dict) -> str:
    value = str(meta.get("created_by") or "").strip().lower()
    return value if value in CREATED_BY_VALUES else "user"


def _flag(value: Any, default: bool) -> bool:
    """A frontmatter boolean the way Claude Code reads one: true/false,
    yes/no, on/off, 1/0; anything else is ``default``."""
    if isinstance(value, bool):
        return value
    text = str(value if value is not None else "").strip().lower()
    if text in ("true", "yes", "on", "1"):
        return True
    if text in ("false", "no", "off", "0"):
        return False
    return default


def _named_args(value: Any) -> tuple[str, ...]:
    """``arguments: [issue, branch]`` (or a space-separated string)."""
    if isinstance(value, str):
        items: list[Any] = value.split()
    elif isinstance(value, list):
        items = value
    else:
        return ()
    out: list[str] = []
    for item in items:
        name = str(item or "").strip()
        if name and not name.isdigit() and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,63}", name) and name not in out:
            out.append(name)
    return tuple(out[:64])


def _hint(value: Any) -> str:
    """``argument-hint`` as Claude Code shows it: YAML reads ``[file]`` as a
    list, which JavaScript's ``String`` writes as ``file`` (items joined by a
    comma)."""
    if isinstance(value, list):
        value = ",".join(str(v) for v in value)
    return " ".join(str(value or "").split())[:200]


def _tool_list(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        items: list[Any] = re.split(r"[,\s]+", value)
    elif isinstance(value, list):
        items = value
    else:
        return ()
    return tuple(str(i).strip() for i in items if str(i or "").strip())[:64]


#: Codex's per-skill policy file (``<skill>/agents/openai.yaml``) is small.
_OPENAI_YAML_BYTES = 64 * 1024


def _codex_allows_implicit(
    skill_dir: Path, *, _ancestor_cache: dict[str, bool] | None = None
) -> bool:
    """Codex 0.157.0: ``agents/openai.yaml`` ``policy.allow_implicit_invocation:
    false`` keeps a skill out of the model's list (measured with ``codex debug
    prompt-input``: ``review-agent`` is not listed). Absent/unreadable = True."""
    sdir = Path(skill_dir)
    # Check skill_dir and its ancestors FIRST so a junctioned skill_dir is
    # never traversed into agents/openai.yaml (O(1) cache hit in load_skill).
    if _has_link_or_junction_ancestor(sdir, _cache=_ancestor_cache):
        return True
    agents_dir = sdir / "agents"
    agents_bad, agents_st = _lstat_safe(agents_dir)
    if agents_bad or agents_st is None or not stat.S_ISDIR(agents_st.st_mode):
        return True
    path = agents_dir / "openai.yaml"
    path_bad, path_st = _lstat_safe(path)
    if (
        path_bad
        or path_st is None
        or not stat.S_ISREG(path_st.st_mode)
        or path_st.st_size > _OPENAI_YAML_BYTES
    ):
        return True
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=_YAML_SAFE_LOADER) or {}
    except Exception:  # noqa: BLE001 — a bad policy file never hides a skill
        return True
    policy = data.get("policy") if isinstance(data, dict) else None
    if isinstance(policy, dict) and "allow_implicit_invocation" in policy:
        return _flag(policy.get("allow_implicit_invocation"), True)
    return True


def load_skill(
    dir: Path,
    source: str = "user",
    *,
    _ancestor_cache: dict[str, bool] | None = None,
) -> Skill:
    """Load ``dir/SKILL.md`` into a :class:`Skill` (§23).

    ``source`` tags where the skill came from (builtin/user/claude/codex/custom).
    Raises ``FileNotFoundError`` with a clear message if SKILL.md is missing.
    """
    skill_dir = Path(dir)
    cache = _ancestor_cache if _ancestor_cache is not None else {}
    meta, body = read_skill_md(skill_dir, _ancestor_cache=cache)
    name = str(meta.get("name") or skill_dir.name).strip()
    description = str(meta.get("description") or "").strip()

    return Skill(
        name=name,
        description=description,
        instructions=body.strip(),
        dir=skill_dir,
        examples=_list_files(skill_dir / "examples", _ancestor_cache=cache),
        scripts=_list_files(skill_dir / "scripts", _ancestor_cache=cache),
        templates=_list_files(skill_dir / "templates", _ancestor_cache=cache),
        source=source,
        created_by=_created_by(meta),
        created_session=str(meta.get("created_session") or "").strip(),
        pinned=bool(meta.get("pinned", False)),
        archived_at=str(meta.get("archived_at") or "").strip(),
        when_to_use=" ".join(str(meta.get("when_to_use") or meta.get("when-to-use") or "").split()),
        model_invocable=(
            not _flag(meta.get("disable-model-invocation"), False)
            and _codex_allows_implicit(skill_dir, _ancestor_cache=cache)
        ),
        user_invocable=_flag(meta.get("user-invocable", True), True),
        argument_names=_named_args(meta.get("arguments")),
        argument_hint=_hint(meta.get("argument-hint")),
        allowed_tools=_tool_list(meta.get("allowed-tools")),
        client=" ".join(str(meta.get("client") or "").split())[:80],
        local_only=_flag(meta.get("local_only"), False),
    )
