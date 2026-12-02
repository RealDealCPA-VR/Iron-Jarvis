"""Self-development support — locate Iron Jarvis's OWN source repository.

The goal: an Iron Jarvis agent (the Maintainer) can read, edit, test, and fix
the Iron Jarvis source tree itself — safely, on a git worktree, with the same
review/approve gate (never auto-merge). This module answers "where is my own
repo?" so the orchestrator can root a self-dev session's worktree there.

It is OFF unless ``config.self_dev_enabled`` is True. When running from an
installed wheel (no ``.git``), auto-detection returns ``None`` and the user must
point ``config.self_dev_root`` at a checkout.
"""

from __future__ import annotations

from pathlib import Path


def _is_iron_jarvis_repo(p: Path) -> bool:
    """True if *p* is a git checkout of the Iron Jarvis project itself."""
    if not (p / ".git").exists():
        return False
    pyproject = p / "pyproject.toml"
    if not pyproject.is_file():
        return False
    try:
        text = pyproject.read_text(encoding="utf-8")
    except Exception:  # pragma: no cover - defensive
        return False
    return "iron-jarvis" in text or "iron_jarvis" in text


def iron_jarvis_repo_root(config: object | None = None) -> Path | None:
    """Return the Iron Jarvis git repo root, or ``None`` if it can't be found.

    Resolution order:
    1. ``config.self_dev_root`` (an explicit override) — used only if it is a
       real Iron Jarvis git checkout (held to the SAME identity check as
       auto-detection, so a stray ``.git`` dir can't redirect the Maintainer).
    2. Walk up from this module's location looking for the Iron Jarvis repo.
    """
    override = getattr(config, "self_dev_root", None) if config is not None else None
    if override:
        p = Path(override).expanduser().resolve()
        return p if _is_iron_jarvis_repo(p) else None

    here = Path(__file__).resolve()
    for parent in (here, *here.parents):
        if _is_iron_jarvis_repo(parent):
            return parent
    return None


def folder_version(folder: object) -> str:
    """The version a copy of Iron Jarvis's source says it is (its
    ``pyproject.toml``'s ``[project] version``), "" when it cannot be read.
    21-a: shown beside the app's own version, so a fix made in a folder far
    from the running app says so. Never raises; reads one small file."""
    try:
        import tomllib

        text = (Path(str(folder)) / "pyproject.toml").read_text(encoding="utf-8")
        got = tomllib.loads(text).get("project", {}).get("version", "")
        version = str(got or "").strip()
        return version if len(version) <= 40 else ""
    except Exception:  # noqa: BLE001
        return ""


def app_version() -> str:
    try:
        from .. import __version__

        return str(__version__)
    except Exception:  # noqa: BLE001
        return ""


def self_dev_status(config: object) -> dict:
    """A small status descriptor for the daemon/CLI ``self-dev`` surface.

    21-a: ``named`` (an Iron Jarvis source folder is set: ``self_dev_root``),
    ``folder_version`` (that copy's own version, "" when it is not a copy of
    the source or cannot be read) beside ``app_version`` (this app's)."""
    enabled = bool(getattr(config, "self_dev_enabled", False))
    root = iron_jarvis_repo_root(config)
    named = bool(str(getattr(config, "self_dev_root", "") or "").strip())
    return {
        "enabled": enabled,
        "repo_root": str(root) if root is not None else None,
        "named": named,
        "folder_version": folder_version(root) if (named and root is not None) else "",
        "app_version": app_version(),
        "available": enabled and root is not None,
        "reason": (
            "self-dev disabled (set self_dev_enabled = true)"
            if not enabled
            else (
                "Iron Jarvis git repo not found (set self_dev_root)"
                if root is None
                else "ready"
            )
        ),
    }


def self_dev_available(config: object) -> bool:
    """True only when a "fix Iron Jarvis's own code" task could really run
    here: Self-development is on AND a checkout of Iron Jarvis is found
    (problem reports, Phase 1). An installed app has no source, so this is
    False there even with the setting on. Never raises."""
    try:
        return bool(getattr(config, "self_dev_enabled", False)) and iron_jarvis_repo_root(config) is not None
    except Exception:  # noqa: BLE001 - a status read never breaks its caller
        return False
