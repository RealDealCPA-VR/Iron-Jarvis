"""Skill Registry (§23).

Discovers ``<dir>/<name>/SKILL.md`` bundles, exposes search/list/get, and can
inject named skills' instructions into an agent's system prompt (§11/§23). Skill
search is intentionally simple: case-insensitive token overlap of the query
against each skill's name + description.
"""

from __future__ import annotations

import json
import os
import re
import stat
import threading
from pathlib import Path
from typing import Any, Callable

from .loader import (
    SKILL_FILE,
    Skill,
    _entry_is_link_or_junction,
    _has_link_or_junction_ancestor,
    _is_link_or_junction,
    _lstat_safe,
    load_skill,
)

#: Where the curator (v1.297.0) PARKS a skill it took out of service:
#: ``<home>/skills/.archive/<name>/``. Archived skills are not loaded, not
#: injected and not searchable — the folder is skipped by every discovery
#: path — but nothing in it is ever deleted (a destructive bulk action moves,
#: v1.256.0), and ``SkillCurator.restore`` moves one back.
ARCHIVE_DIRNAME = ".archive"


#: Directories pruned during recursive skill discovery so extra/custom skill
#: roots never walk through git history, virtualenvs, or JS dependency trees.
_SKILL_PRUNE_DIRS = frozenset({
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    "target",
    ".next",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ARCHIVE_DIRNAME,
})


def is_archived_path(path: Path) -> bool:
    """True when ``path`` (a SKILL.md or a skill dir) sits under an
    ``.archive`` folder anywhere in its parents."""
    return ARCHIVE_DIRNAME in Path(path).parts


def builtin_dir() -> Path:
    """Path to the bundled example skills shipped with Iron Jarvis (§23)."""
    return Path(__file__).resolve().parent / "builtin"


def claude_dir(home: "Path | None" = None) -> Path:
    """Claude Code's folder: ``<home>/.claude`` when a home is handed in (a
    test's fake home), else ``CLAUDE_CONFIG_DIR`` when set, else
    ``~/.claude`` — the rule every other reader of Claude Code's files here
    follows (v1.379.0 review: the skill registry read ``~/.claude`` while the
    harness's "/" commands honoured ``CLAUDE_CONFIG_DIR``; with it unset,
    nothing changes)."""
    if home is not None:
        return home / ".claude"
    raw = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".claude"


def external_skill_roots() -> list[tuple[Path, str, str]]:
    """Every user-level skill place the coding harnesses on this PC read,
    each with a source tag and how it is read — ``(path, tag, how)``, ``how``
    being ``"one"`` (``<root>/<name>/SKILL.md``), ``"tree"`` (every SKILL.md
    below it) or ``"skill"`` (the root is one skill's folder).

    v1.417.0 (skill parity, ``skills/native``): only what each harness REALLY
    loads — Claude Code's skills folder one level deep, its claude.ai synced
    skills of the SIGNED-IN account only, and the skills of the plugins it
    loads (``enabledPlugins``; before this, every plugin folder on disk —
    disabled ones and other accounts' synced ones — was read recursively);
    Codex's ``$CODEX_HOME/skills``; the Agent Skills ``~/.agents/skills``
    (Codex, Pi, Grok, OpenCode); Grok's, OpenCode's and Pi's own. Only
    existing places are returned. A caller (a test) may hand back plain
    ``(path, tag)`` pairs: those are read as ``"tree"``.
    """
    from .native import user_roots

    return user_roots()


def _is_network_or_unc(raw: Path | str) -> bool:
    """True if *raw* spells a UNC/SMB/device network path (checked BEFORE any
    filesystem ``stat``/``is_dir``/``resolve``; C22-A15)."""
    from ..tools.base import _network_spelling

    text = str(raw or "").strip()
    if not text:
        return False
    return bool(_network_spelling(text) or text.startswith(("\\\\", "//")))


def marketplace_catalog_dirs(home: "Path | None" = None) -> list[Path]:
    """Cloned plugin-MARKETPLACE checkouts, which must NOT be read as installed
    skills (v1.98.0).

    Adding a marketplace clones its whole catalog into
    ``~/.claude/plugins/marketplaces/<name>/`` so it can be BROWSED — sample
    plugins, authoring kits, and every listed plugin's payload. A plain
    ``**/SKILL.md`` glob can't tell "available in a store" from "installed by
    the user", so it swallowed the lot: on this machine that was 27 skills
    (``plugin-dev``, ``mcp-server-dev``, discord/imessage/telegram, and one
    literally named ``example-plugin``) against 13 real ones — skills the user
    never installed, searchable by agents and injected into prompts.

    Catalogs are identified from ``known_marketplaces.json`` (the file Claude
    Code actually maintains) so a marketplace installed anywhere is caught, with
    the conventional ``plugins/marketplaces/*`` layout as the fallback for a
    missing or unreadable manifest. Genuinely installed plugins living ELSEWHERE
    under ``plugins/`` keep loading exactly as before.
    """
    from .loader import _has_link_or_junction_ancestor, _is_link_or_junction

    root = claude_dir(home) / "plugins"
    if _is_network_or_unc(root) or _is_link_or_junction(root) or not root.is_dir():
        return []
    found: list[Path] = []
    manifest = root / "known_marketplaces.json"
    try:
        if not _is_link_or_junction(manifest) and manifest.is_file():
            data = json.loads(manifest.read_text(encoding="utf-8"))
            for entry in (data or {}).values():
                loc = str((entry or {}).get("installLocation") or "").strip()
                if not loc or _is_network_or_unc(loc):
                    continue
                p_loc = Path(loc)
                if _is_link_or_junction(p_loc) or _has_link_or_junction_ancestor(p_loc):
                    continue
                found.append(p_loc)
    except Exception:  # noqa: BLE001 — absent/corrupt manifest -> use the layout
        pass
    # Fallback + belt-and-braces: the conventional location, whether or not the
    # manifest listed it. A catalog missed here would silently re-pollute.
    conventional = root / "marketplaces"
    if not _is_network_or_unc(conventional) and not _is_link_or_junction(conventional) and conventional.is_dir():
        found.extend(
            p for p in conventional.iterdir()
            if not _is_link_or_junction(p) and p.is_dir()
        )
        found.append(conventional)
    out: list[Path] = []
    for p in found:
        if _is_network_or_unc(p) or _is_link_or_junction(p):
            continue
        try:
            rp = p.resolve()
        except OSError:
            continue
        if rp not in out:
            out.append(rp)
    return out


def claude_trash_dirs(home: "Path | None" = None) -> list[Path]:
    """Where Claude Code PUTS AWAY what is no longer installed (v1.379.0):
    ``~/.claude/plugins/.trash`` (plugins the claude.ai sync removed) and
    ``~/.claude/skills/.trash`` (skill folders it moved aside). Claude Code
    does not load either, so neither may the app — the recursive scan walked
    straight into a removed plugin's copy and, sorting first, served ITS
    skill text over the installed copy of the same name."""
    from .loader import _is_link_or_junction

    base = claude_dir(home)
    out: list[Path] = []
    for p in (base / "plugins" / ".trash", base / "skills" / ".trash"):
        if _is_network_or_unc(p) or _is_link_or_junction(p):
            continue
        if p.is_dir():
            try:
                out.append(p.resolve())
            except OSError:
                out.append(p)
    return out


def _resolve_excludes(
    exclude: "list[Path] | None",
    *,
    _ancestor_cache: dict[str, bool] | None = None,
) -> list[Path]:
    """Pre-resolve safe exclusion roots once per discovery pass, skipping UNC
    or symlinked/junctioned entries (and any path beneath a symlink/junction
    ancestor) BEFORE calling ``Path.resolve()`` (C22-A15)."""
    out: list[Path] = []
    for raw in exclude or []:
        if _is_network_or_unc(raw):
            continue
        p = Path(raw)
        if _has_link_or_junction_ancestor(
            p, _cache=_ancestor_cache, _skip_self=True
        ) or _is_link_or_junction(p):
            continue
        try:
            rp = p.resolve()
        except OSError:
            rp = p
        if rp not in out:
            out.append(rp)
    return out


def _under_any(path: Path, roots: list[Path], *, _already_checked: bool = False) -> bool:
    """True when ``path`` lives inside any of ``roots`` (resolved, so a symlinked
    or differently-cased marketplace clone is still recognised)."""
    if not _already_checked and (_is_network_or_unc(path) or _is_link_or_junction(path)):
        return False
    try:
        rp = path.resolve()
    except OSError:
        rp = path
    for root in roots:
        try:
            if rp == root or rp.is_relative_to(root):
                return True
        except (OSError, ValueError):
            continue
    return False


def _tokens(text: str) -> list[str]:
    """Lowercase alphanumeric tokens used for relevance ranking."""
    return re.findall(r"[a-z0-9]+", text.lower())


#: Skill sources that are the user's own words (or ours) and are NOT scanned.
TRUSTED_SKILL_SOURCES = frozenset({"builtin", "user"})
#: ``created_by`` values that mean somebody other than the user wrote the file.
#: v1.464.0: "github" (somebody else's words, loaded by the user) is scanned
#: every time; "starter" (ours) is not.
SCANNED_CREATED_BY = frozenset({"agent", "proposal", "recording", "github", "plugin"})


def scans_skill(skill: Skill) -> bool:
    """True when ``skill``'s instructions must go through the injection scan
    before they ride a prompt (v1.298.0): an external root (claude / codex /
    plugins / custom) or a file an agent or a proposal wrote."""
    source = str(getattr(skill, "source", "") or "").strip().lower()
    created_by = str(getattr(skill, "created_by", "") or "").strip().lower()
    return source not in TRUSTED_SKILL_SOURCES or created_by in SCANNED_CREATED_BY


def guarded_instructions(
    skill: Skill,
    *,
    event_bus=None,
    session_id: "str | None" = None,
    cap: "int | None" = None,
) -> str:
    """``skill.instructions`` as a prompt may carry them (v1.298.0): scanned
    through ``core/promptguard`` when :func:`scans_skill` says so, verbatim
    otherwise. ``inject`` and the user-invoked "/skill" playbook in BOTH chat
    lanes call this — one rule, one place. ``cap`` (wave-4a review, PERF) is
    the caller's own HEAD clip (the playbook's ``[:8000]``), applied before
    the scan so the scan never reads what the prompt will not carry."""
    text = skill.instructions
    if cap and cap > 0:
        text = text[:cap]
    if not scans_skill(skill):
        return text
    from ..core.promptguard import guard

    return guard(
        text,
        source=f"skill {skill.name} ({skill.source})",
        event_bus=event_bus,
        session_id=session_id,
    )


class SkillRegistry:
    """In-memory registry of discovered skills (§23)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._skills: dict[str, Skill] = {}
        self._generation: int = 0
        #: The use-counting seam (v1.297.0): called with the list of skill
        #: names ``inject`` actually appended to a prompt. The learning engine
        #: binds ``record_injected`` here (platform.py); None = nobody counts.
        #: Errors in the callback are swallowed — counting must never break
        #: a prompt build.
        self.on_inject: "Callable[[list[str]], None] | None" = None

    # Allow both ``SkillRegistry.builtin_dir()`` and ``framework.builtin_dir()``.
    builtin_dir = staticmethod(builtin_dir)

    def discover(
        self,
        *dirs: Path,
        source: str = "user",
        _ancestor_cache: dict[str, bool] | None = None,
    ) -> "SkillRegistry":
        """Load every ``<dir>/<name>/SKILL.md`` (one level) found under each ``dir``.

        Last-wins on name collision. Missing directories are skipped so callers
        can pass an as-yet-uncreated ``config.home/'skills'`` safely. A dot
        folder (``.archive`` above all — the curator's parking lot, which
        holds ``<name>/SKILL.md`` bundles one level deeper and so would be
        invisible here anyway) is never entered. Returns self for chaining.
        """
        cache = _ancestor_cache if _ancestor_cache is not None else {}
        for d in dirs:
            if _is_network_or_unc(d):
                continue
            base = Path(d)
            if _has_link_or_junction_ancestor(base, _cache=cache, _skip_self=True):
                continue
            base_bad, base_st = _lstat_safe(base)
            if base_bad or base_st is None or not stat.S_ISDIR(base_st.st_mode):
                continue
            cache[os.path.normcase(os.path.abspath(str(base)))] = False
            try:
                with os.scandir(base) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except OSError:
                continue
            for entry in entries:
                if entry.name.startswith("."):
                    continue  # .archive (and any other dot folder) is not a skill
                if _entry_is_link_or_junction(entry):
                    continue
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                child = Path(entry.path)
                md_bad, md_st = _lstat_safe(child / SKILL_FILE)
                if md_bad or md_st is None or not stat.S_ISREG(md_st.st_mode):
                    continue
                try:
                    skill = load_skill(child, source=source, _ancestor_cache=cache)
                except Exception:  # a malformed SKILL.md shouldn't kill discovery
                    continue
                with self._lock:
                    self._skills[skill.name] = skill
                    self._generation += 1
        return self

    def discover_first(
        self,
        root: Path,
        *,
        source: str,
        exclude: "list[Path] | None" = None,
        _ancestor_cache: dict[str, bool] | None = None,
        _resolved_excludes: list[Path] | None = None,
    ) -> "SkillRegistry":
        """``<root>/<name>/SKILL.md`` one level deep (Claude Code's own skills
        folder, Grok's), FIRST-wins like :meth:`discover_recursive` — an
        external skill never replaces a builtin or user one. Dot folders
        (``synced``'s buckets are read as roots of their own; ``.trash``,
        ``.archive``) are skipped."""
        if _is_network_or_unc(root):
            return self
        cache = _ancestor_cache if _ancestor_cache is not None else {}
        base = Path(root)
        if _has_link_or_junction_ancestor(base, _cache=cache, _skip_self=True):
            return self
        base_bad, base_st = _lstat_safe(base)
        if base_bad or base_st is None or not stat.S_ISDIR(base_st.st_mode):
            return self
        cache[os.path.normcase(os.path.abspath(str(base)))] = False
        skips = (
            _resolved_excludes
            if _resolved_excludes is not None
            else _resolve_excludes(exclude, _ancestor_cache=cache)
        )
        try:
            with os.scandir(base) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            return self
        for entry in entries:
            if entry.name.startswith(".") or _entry_is_link_or_junction(entry):
                continue
            self.add_first(
                Path(entry.path),
                source=source,
                _ancestor_cache=cache,
                _resolved_excludes=skips,
            )
        return self

    def add_first(
        self,
        skill_dir: Path,
        *,
        source: str,
        exclude: "list[Path] | None" = None,
        _ancestor_cache: dict[str, bool] | None = None,
        _resolved_excludes: list[Path] | None = None,
    ) -> "SkillRegistry":
        """Load ONE skill folder unless its name is already registered."""
        if _is_network_or_unc(skill_dir):
            return self
        cache = _ancestor_cache if _ancestor_cache is not None else {}
        d = Path(skill_dir)
        if _has_link_or_junction_ancestor(d, _cache=cache, _skip_self=True):
            return self
        d_bad, d_st = _lstat_safe(d)
        if d_bad or d_st is None or not stat.S_ISDIR(d_st.st_mode):
            return self
        cache[os.path.normcase(os.path.abspath(str(d)))] = False
        md = d / SKILL_FILE
        md_bad, md_st = _lstat_safe(md)
        if md_bad or md_st is None or not stat.S_ISREG(md_st.st_mode):
            return self
        skips = (
            _resolved_excludes
            if _resolved_excludes is not None
            else _resolve_excludes(exclude, _ancestor_cache=cache)
        )
        if skips and _under_any(md, skips, _already_checked=True):
            return self
        if is_archived_path(d):
            return self
        try:
            skill = load_skill(d, source=source, _ancestor_cache=cache)
        except Exception:  # noqa: BLE001 — a malformed SKILL.md is skipped
            return self
        if skill.name:
            with self._lock:
                if skill.name not in self._skills:
                    self._skills[skill.name] = skill
                    self._generation += 1
        return self

    def discover_recursive(
        self,
        *dirs: Path,
        source: str = "custom",
        max_files: int = 2000,
        exclude: "list[Path] | None" = None,
        _ancestor_cache: dict[str, bool] | None = None,
        _resolved_excludes: list[Path] | None = None,
    ) -> "SkillRegistry":
        """Load EVERY ``<root>/**/SKILL.md`` (any depth) under each root.

        This is what picks up Claude/Codex/plugin skills laid out in nested
        folders. FIRST-wins on name collision, so already-registered builtin/user
        skills are never clobbered by an external one of the same name. Bounded
        (``max_files`` per root) and fault-tolerant (a bad SKILL.md is skipped).

        ``exclude`` drops any SKILL.md living under one of those directories —
        used to skip cloned marketplace CATALOGS, which are a store to browse
        rather than skills the user installed (see
        :func:`marketplace_catalog_dirs`).
        """
        cache = _ancestor_cache if _ancestor_cache is not None else {}
        skips = (
            _resolved_excludes
            if _resolved_excludes is not None
            else _resolve_excludes(exclude, _ancestor_cache=cache)
        )
        for d in dirs:
            if _is_network_or_unc(d):
                continue
            base = Path(d)
            if _has_link_or_junction_ancestor(base, _cache=cache, _skip_self=True):
                continue
            base_bad, base_st = _lstat_safe(base)
            if base_bad or base_st is None or not stat.S_ISDIR(base_st.st_mode):
                continue
            cache[os.path.normcase(os.path.abspath(str(base)))] = False
            files: list[Path] = []
            try:
                for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
                    # Prune noisy / archived / linked / excluded trees in-place
                    # BEFORE calling _under_any (which calls Path.resolve()).
                    cur = Path(dirpath)
                    kept: list[str] = []
                    for dn in sorted(dirnames):
                        if dn in _SKILL_PRUNE_DIRS:
                            continue
                        sub = cur / dn
                        if _is_link_or_junction(sub):
                            continue
                        if skips and _under_any(sub, skips, _already_checked=True):
                            continue
                        kept.append(dn)
                    dirnames[:] = kept
                    if SKILL_FILE in filenames:
                        candidate = cur / SKILL_FILE
                        if (
                            not _is_link_or_junction(candidate)
                            and (not skips or not _under_any(candidate, skips, _already_checked=True))
                            and not is_archived_path(candidate)
                        ):
                            files.append(candidate)
            except OSError:
                continue
            files.sort()
            for md in files[:max_files]:
                try:
                    skill = load_skill(md.parent, source=source, _ancestor_cache=cache)
                except Exception:
                    continue
                if skill.name:
                    with self._lock:
                        if skill.name not in self._skills:
                            self._skills[skill.name] = skill
                            self._generation += 1
        return self

    def repopulate(
        self, home: Path, extra_paths: list[str] | None = None
    ) -> "SkillRegistry":
        """Rebuild the WHOLE registry from every source, in precedence
        order: builtin < user < external (Claude/Codex) < custom paths, with
        builtin/user winning over external of the same name.

        Scans all roots into a fresh registry off-lock, then updates
        ``self._skills`` in place under ``self._lock`` (without ``.clear()``,
        preserving dict identity for any bound tool holding a reference) so
        concurrent ``get()``/``list()``/``search()``/``inject()`` callers never
        observe an empty registry or mutate-during-iteration errors, then bumps
        ``_generation``.
        """
        fresh = SkillRegistry()
        ancestor_cache: dict[str, bool] = {}
        fresh.discover(builtin_dir(), source="builtin", _ancestor_cache=ancestor_cache)
        fresh.discover(Path(home) / "skills", source="user", _ancestor_cache=ancestor_cache)
        # A cloned marketplace is a STORE to browse, not skills the user
        # installed — excluded so the catalog's sample/authoring plugins never
        # enter the registry (v1.98.0).
        catalogs = marketplace_catalog_dirs() + claude_trash_dirs()
        resolved_catalogs = _resolve_excludes(catalogs, _ancestor_cache=ancestor_cache)
        for entry in external_skill_roots():
            root_raw = entry[0]
            if _is_network_or_unc(root_raw):
                continue
            root, tag = Path(root_raw), str(entry[1])
            how = str(entry[2]) if len(entry) > 2 else "tree"
            if how == "one":
                fresh.discover_first(
                    root,
                    source=tag,
                    _ancestor_cache=ancestor_cache,
                    _resolved_excludes=resolved_catalogs,
                )
            elif how == "skill":
                fresh.add_first(
                    root,
                    source=tag,
                    _ancestor_cache=ancestor_cache,
                    _resolved_excludes=resolved_catalogs,
                )
            else:
                fresh.discover_recursive(
                    root,
                    source=tag,
                    _ancestor_cache=ancestor_cache,
                    _resolved_excludes=resolved_catalogs,
                )
        for extra in extra_paths or []:
            raw_extra = str(extra or "").strip()
            if not raw_extra or _is_network_or_unc(raw_extra):
                continue
            try:
                expanded = Path(raw_extra).expanduser()
                if _is_network_or_unc(expanded):
                    continue
                fresh.discover_recursive(
                    expanded, source="custom", _ancestor_cache=ancestor_cache
                )
            except (OSError, ValueError):
                continue
        with self._lock:
            stale = [k for k in self._skills if k not in fresh._skills]
            self._skills.update(fresh._skills)
            for k in stale:
                self._skills.pop(k, None)
            self._generation += 1
        return self

    def get(self, name: str) -> Skill | None:
        with self._lock:
            return self._skills.get(name)

    def list(self) -> list[Skill]:
        with self._lock:
            items = list(self._skills.items())
        return [skill for _, skill in sorted(items, key=lambda pair: pair[0])]

    def search(self, query: str, k: int = 5) -> list[Skill]:
        """Rank skills by token overlap of ``query`` vs name + description."""
        terms = set(_tokens(query))
        if not terms:
            return []
        with self._lock:
            snapshot = list(self._skills.values())
        scored: list[tuple[int, Skill]] = []
        for skill in snapshot:
            # v1.417.0: a skill only the user's "/name" may run
            # (``disable-model-invocation``) is never found for a model.
            if not getattr(skill, "model_invocable", True):
                continue
            hay = set(
                _tokens(f"{skill.name} {skill.description} {getattr(skill, 'when_to_use', '')}")
            )
            score = len(terms & hay)
            if score:
                scored.append((score, skill))
        scored.sort(key=lambda pair: (-pair[0], pair[1].name))
        return [skill for _, skill in scored[:k]]

    def inject(
        self,
        system_prompt: str,
        skill_names: list[str],
        *,
        event_bus=None,
        session_id: "str | None" = None,
    ) -> str:
        """Append a ``# Skills`` section with each named skill's instructions.

        Every name that actually lands in the prompt is reported to
        ``on_inject`` (v1.297.0) so the curator can tell "injected into runs"
        from "never touched"; an unknown name is not an injection and is not
        counted. This is NOT a use: ``use_count`` stays "the agent chose to
        load it" (``skill_load``), and the inject tally is its own column.

        v1.298.0: a skill that did NOT come from the user is SCANNED for prompt
        injection before it rides the prompt (``core/promptguard``) — one
        pulled in from ``~/.claude`` / ``~/.codex`` / a plugin / an extra
        search path (``source`` not builtin/user), or one an agent or a
        learning proposal wrote (``created_by`` agent/proposal). The user's
        OWN skills and the bundled builtins are injected verbatim: they are
        the user's words, and "ignore the above" in a playbook the user wrote
        is an instruction, not an attack. See :func:`scans_skill`.
        """
        from .client_only import may_offer

        blocks: list[str] = []
        injected: list[str] = []
        with self._lock:
            selected = [self._skills.get(name) for name in skill_names]
        for skill in selected:
            if skill is None:
                continue
            if not may_offer(skill) or not skill_local_only_allowed(skill):
                # Next leaps 19-c + C18-A1: a client's skill rides a prompt
                # only inside that client's folders, and a Local-only skill
                # only inside a Local-only turn.
                continue
            instructions = guarded_instructions(
                skill, event_bus=event_bus, session_id=session_id
            )
            blocks.append(f"## {skill.name}\n{instructions}")
            injected.append(skill.name)
        if not blocks:
            return system_prompt
        if self.on_inject is not None:
            try:
                self.on_inject(injected)
            except Exception:  # noqa: BLE001 — counting must never break a prompt
                pass
        return system_prompt + "\n\n# Skills\n" + "\n\n".join(blocks)


def skill_local_only_allowed(skill: Any) -> bool:
    """C18-A1 (P0): Gate ``local_only`` skills on Local-only egress across
    prompt-injection seams (fail closed when unreadable or outside)."""
    if not bool(getattr(skill, "local_only", False)):
        return True
    try:
        from ..providers import egress as _egress
        from ..workmap.clients import wall as _wall

        cur_turn = _wall.current()
        if bool(getattr(cur_turn, "outside", False)) or not bool(getattr(cur_turn, "ok", True)):
            return False
        sc = _egress.current_scope()
        if bool(getattr(sc, "unread", False)):
            return False
        return bool(_egress.may_recall_local_only_chats())
    except Exception:  # noqa: BLE001 — fail closed
        return False
