"""Shared filesystem-access policy (security).

A single source of truth for *which local paths an agent tool may read*. The
daemon's HTTP file endpoints already consult :func:`fs_path_allowed`; the agent
tools (``read_document`` / ``extract_pdf`` / ``file_search``) must consult the
SAME policy, otherwise an agent can bypass ``IRONJARVIS_FS_ALLOWLIST`` and read
arbitrary host files (including the secrets/browser encryption keys).

Three layers:

* **Allowlist** (``IRONJARVIS_FS_ALLOWLIST``) — when set (a public/multi-user
  deployment), reads are confined to those roots. Unset (local single-user) →
  unrestricted, preserving the local UX.
* **The folders Jarvis may read** (v1.356.0, G81) — the ``readable_folders``
  SETTING (Settings › Permissions; ``Config.readable_folders``), read LIVE
  off the platform's config (bound by ``core.config.load_config`` through
  :func:`use_config`, held weakly). Empty (the default) = no limit, exactly
  the behaviour before it existed. When the user lists folders, reads are
  confined to them PLUS Jarvis's own working folders (its home — uploads,
  work folders, made files — and the chat files folder), because a limit
  that refused the user's own attachments would read as a broken app, not a
  safer one. When BOTH the variable and the setting are set, a path must
  satisfy BOTH: the setting narrows what an installation allows and can
  never widen it (a saved setting must not reopen a folder an operator's
  environment closed — including a setting saved BEFORE the variable was
  set). A refusal is a sentence, never the variable's name:
  :data:`READ_REFUSAL` when the setting refused (it says where to change
  it), :data:`READ_REFUSAL_INSTALL` when only the installation did.
* **Protected roots** — directories that are NEVER agent-readable on ANY
  deployment (the Fernet key dirs under ``.ironjarvis/secrets`` and
  ``.ironjarvis/browser``). The platform registers them at boot. No folder
  setting reopens them: they are checked first and stay refused inside a
  listed folder.
"""

from __future__ import annotations

import contextvars
import ipaddress
import os
import re
import stat
import sys
import tempfile
import threading
import weakref
from pathlib import Path
from typing import Any

#: The refusal when the user's own folder setting refused a read (v1.356.0,
#: G81): what happened, and where to change it — never the environment
#: variable's name. The arrow is the app's own place glyph
#: (``failure_words.ACCOUNTS_PLACE`` = "Settings › Connections").
READ_REFUSAL = (
    "That folder isn't one Jarvis may read. Change the folders in Settings › Permissions."
)
#: The refusal when only the INSTALLATION's limit refused (the setting allows
#: it, or is empty): Settings cannot change that limit, so it is not offered.
READ_REFUSAL_INSTALL = "That folder isn't one Jarvis may read."
#: The longest folder list the setting keeps (a limit, not a crawl list).
MAX_READABLE_FOLDERS = 50
#: How many of the user's folders a refused read names (v1.490.1).
HINT_FOLDERS = 6

_ENV = "IRONJARVIS_FS_ALLOWLIST"

#: The live Config whose ``readable_folders`` narrow reads — held WEAKLY so a
#: test's platform that is gone stops speaking for the process. ``None`` (or a
#: dead reference) = no setting, i.e. no limit from this layer.
_CONFIG_REF: "weakref.ReferenceType[Any] | None" = None
#: (raw folders, home, chat files root) -> canonical roots. The canonical form
#: resolves paths and the Documents folder, so it is computed once per change
#: of the setting, never once per read check.
_ROOTS_CACHE: dict[tuple[Any, ...], list[Path]] = {}
_CACHE_LOCK = threading.Lock()

# Directories whose contents must never be returned to an agent, regardless of
# the allowlist (the encrypted-secret key material lives here). Populated by the
# platform via :func:`register_protected_root` at boot.
_PROTECTED_ROOTS: set[Path] = set()

#: Key and database files that are never agent-readable by NAME, as a
#: belt-and-suspenders layer independent of directory containment (covers
#: .bak/.new/.tmp siblings and quarantined ``ironjarvis.db.corrupt-*`` copies,
#: mirroring ``desktop/main.js``; C13-C5).
_PROTECTED_NAME_PREFIXES = (
    ".secrets.key",
    ".vault.key",
    "ironjarvis.db",
    "iron_jarvis.db",
    "filesearch_cache.db",
    "phone_secure_address.json",
    "token.txt",
)

#: Single-segment protected directory/file basenames matched on local-PC shares
#: (``_share_kind(text) == "this_pc"``) where a custom share can be rooted
#: directly at a protected folder (C13-C6, C15-C4).
_THIS_PC_PROTECTED_SEGMENTS = frozenset({
    "secrets",
    "hosted",
    "phone",
    "terminals-mcp",
    "terminals-scrollback",
    "shell-logs",
    "jarvis-browser",
    "trash",
    "backups",
    "undo",
    "browser",
    ".iron-proxy",
    ".ironjarvis",
    "token.txt",
    "terminals.json",
    "filesearch_cache.db",
    "phone_secure_address.json",
    "iron-proxy.log",
    "iron-proxy.log.1",
})


def _sanitize_win_segment(seg: str) -> str:
    """Strip Windows NTFS Alternate Data Stream suffixes (``:stream[:$TYPE]``)
    and trailing dots/spaces from a single path segment (C14-C2)."""
    if not seg or seg in (".", ".."):
        return seg
    # Preserve drive anchor segments such as "C:" or "C:\\".
    if len(seg) >= 2 and seg[0].isalpha() and seg[1] == ":" and (len(seg) == 2 or seg[2:] in ("\\", "/")):
        return seg
    if ":" in seg:
        seg = seg.split(":", 1)[0]
    return seg.rstrip(". ")


def _sanitize_win_path_str(raw: str) -> str:
    """Return *raw* with NTFS ADS suffixes and trailing dots/spaces stripped
    from every path component (preserving drive/UNC prefixes; C14-C2)."""
    if not raw:
        return raw
    prefix = ""
    rest = raw
    if len(rest) >= 2 and rest[0].isalpha() and rest[1] == ":":
        idx = 2
        while idx < len(rest) and rest[idx] in ("\\", "/"):
            idx += 1
        prefix = rest[:idx]
        rest = rest[idx:]
    elif (
        len(rest) >= 4
        and rest[0] in ("\\", "/")
        and rest[1:3] == "??"
        and rest[3] in ("\\", "/")
    ):
        prefix = rest[:4]
        rest = rest[4:]
    elif len(rest) >= 2 and rest[0] in ("\\", "/") and rest[1] in ("\\", "/"):
        prefix = rest[:2]
        rest = rest[2:]
    elif rest.startswith(("\\", "/")):
        prefix = rest[0]
        rest = rest[1:]
    sep = "\\" if "\\" in raw else "/"
    parts = [_sanitize_win_segment(p) for p in re.split(r"[\\/]", rest)]
    return prefix + sep.join(parts)


def _parse_lenient_ipv4(host: str) -> "ipaddress.IPv4Address | None":
    """Parse standard or legacy ``inet_aton`` IPv4 notations (decimal integer,
    hex ``0x...``, octal ``0177.0.0.1``, shorthand ``127.1``) without network
    I/O (C14-C2)."""
    if not host or any(c.isspace() or c in "+-_" for c in host):
        return None
    parts = host.split(".")
    if not 1 <= len(parts) <= 4 or any(not p for p in parts):
        return None
    nums: list[int] = []
    for p in parts:
        pl = p.lower()
        try:
            if pl.startswith("0x"):
                if len(pl) <= 2 or not all(c in "0123456789abcdef" for c in pl[2:]):
                    return None
                val = int(pl, 16)
            elif len(pl) > 1 and pl[0] == "0":
                if not all(c in "01234567" for c in pl):
                    return None
                val = int(pl, 8)
            else:
                if not pl.isascii() or not pl.isdigit():
                    return None
                val = int(pl, 10)
        except ValueError:
            return None
        nums.append(val)
    if len(nums) == 1:
        if not 0 <= nums[0] <= 0xFFFFFFFF:
            return None
        packed = nums[0]
    elif len(nums) == 2:
        if not (0 <= nums[0] <= 0xFF and 0 <= nums[1] <= 0xFFFFFF):
            return None
        packed = (nums[0] << 24) | nums[1]
    elif len(nums) == 3:
        if not (0 <= nums[0] <= 0xFF and 0 <= nums[1] <= 0xFF and 0 <= nums[2] <= 0xFFFF):
            return None
        packed = (nums[0] << 24) | (nums[1] << 16) | nums[2]
    else:
        if not all(0 <= n <= 0xFF for n in nums):
            return None
        packed = (nums[0] << 24) | (nums[1] << 16) | (nums[2] << 8) | nums[3]
    return ipaddress.IPv4Address(packed)


def _ipv6_is_loopback_or_unspecified(v6: ipaddress.IPv6Address) -> bool:
    """True when *v6* is native IPv6 loopback/unspecified or embeds a loopback
    (127.0.0.0/8) or unspecified (0.0.0.0) IPv4 address via IPv4-mapped,
    IPv4-compatible, SIIT IPv4-translated (``::ffff:0:x.x.x.x``), or NAT64
    (``64:ff9b::/96``, ``64:ff9b:1::/48``) transition prefixes (C20-C8)."""
    if v6.is_loopback or v6.is_unspecified:
        return True
    mapped = v6.ipv4_mapped
    if mapped is not None:
        return bool(mapped.is_loopback or mapped.is_unspecified)
    n = int(v6)
    hi96 = n >> 32
    lo32 = n & 0xFFFFFFFF
    # IPv4-compatible ::x.x.x.x (RFC 4291), SIIT ::ffff:0:x.x.x.x (RFC 2765),
    # NAT64 well-known 64:ff9b::/96 (RFC 6052) and local-use 64:ff9b:1::/48 (RFC 8215).
    if (
        (hi96 == 0 and lo32 not in (0, 1))
        or hi96 == 0xFFFF0000
        or hi96 == 0x0064FF9B0000000000000000
        or (n >> 80) == 0x0064FF9B0001
    ):
        v4 = ipaddress.IPv4Address(lo32)
        return bool(v4.is_loopback or v4.is_unspecified)
    return False


def _is_loopback_or_unspecified_host(host: str) -> bool:
    """True when UNC *host* names loopback or unspecified address via any
    Windows-accepted spelling: ``localhost`` / ``*.localhost``, IPv6-literal
    domains (``--1.ipv6-literal.net``, expanded, IPv4-mapped, IPv4-compatible,
    SIIT, NAT64), literal IPv6, or lenient decimal/octal/hex/shorthand IPv4
    (C14-C2, C20-C8)."""
    h = (host or "").strip().casefold().rstrip(".")
    if not h:
        return False
    if h == "localhost" or h.endswith(".localhost"):
        return True
    # Windows IPv6-literal UNC domains: replace '-' with ':' (strip optional 's<zone>').
    if h.endswith(".ipv6-literal.net"):
        raw = h[: -len(".ipv6-literal.net")]
        if "s" in raw:
            raw = raw.split("s", 1)[0]
        candidate = raw.replace("-", ":")
        try:
            v6 = ipaddress.IPv6Address(candidate)
            if _ipv6_is_loopback_or_unspecified(v6):
                return True
        except ValueError:
            # Handle malformed/over-expanded zero-padded loopback or unspecified
            # spellings like `0-0-0-0-0-0-ffff-7f00-0002.ipv6-literal.net` conservatively.
            if (
                re.fullmatch(
                    r"(?:0+:)*(?:ffff:(?:0+:)?|0*64:ff9b:(?:0*1:)?(?:[0-9a-f]{1,4}:)*)?0*7f[0-9a-f]{2}:0*[0-9a-f]{1,4}",
                    candidate,
                )
                or re.fullmatch(
                    r"(?:0+:)*(?:ffff:(?:0+:)?|0*64:ff9b:(?:0*1:)?(?:[0-9a-f]{1,4}:)*)0+:0+",
                    candidate,
                )
                or re.fullmatch(
                    r"(?:0+:)*(?:ffff:(?:0+:)?|0*64:ff9b:(?:0*1:)?(?:[0-9a-f]{1,4}:)*)?(?:127(?:\.\d{1,3}){3}|0\.0\.0\.0)",
                    candidate,
                )
                or re.fullmatch(r"(?:0+:)*0*[01]", candidate)
            ):
                return True
        return False
    # Literal IPv6 (with optional brackets / zone id).
    v6_text = h[1:-1] if h.startswith("[") and h.endswith("]") else h
    if ":" in v6_text:
        v6_text = v6_text.split("%", 1)[0]
        try:
            v6 = ipaddress.IPv6Address(v6_text)
            if _ipv6_is_loopback_or_unspecified(v6):
                return True
        except ValueError:
            return False
        return False
    # Standard and lenient IPv4 (decimal, octal, hex, shorthand, 0.0.0.0).
    v4 = _parse_lenient_ipv4(h)
    if v4 is not None and (v4.is_loopback or v4.is_unspecified):
        return True
    return False


def _network_text(path: str | Path) -> bool:
    r"""Windows only: is *path* SPELLED as a place on another computer or a
    device (``\\host\share``, ``//host/share``, ``\/host\share``, ``/\host/share``,
    ``\\?\UNC\host``, ``\\?\GLOBALROOT\…``, ``\\?\Volume{…}``, ``\??\UNC\…``)?
    The one rule, ``tools/base._network_spelling``, read from the TEXT: nothing
    is opened. A local drive behind a long-path prefix (``\\?\C:\x``) is not
    one, and a mapped drive letter (``Z:\``) is not one either: the user mapped
    it."""
    if os.name != "nt":
        return False
    from ..tools.base import _network_spelling  # lazy: core never loads tools at import

    try:
        raw = os.fspath(path)
    except TypeError:
        return False
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8", errors="surrogateescape")
        except Exception:  # noqa: BLE001
            return False
    else:
        text = str(raw)
    # C17-C14: normalize mixed-slash leading UNC/NT prefixes (`\/`, `/\`, `\??\`,
    # `/??/`) before consulting `_network_spelling` so zero SMB/NTLM I/O occurs.
    norm = text.strip().replace("/", "\\")
    if norm.startswith(("\\\\", "\\??\\")):
        return _network_spelling(norm)
    return _network_spelling(text)


#: The names a share on THIS PC is written with, besides this PC's own name.
_THIS_PC_HOSTS = frozenset({"localhost", "::1", "0--1.ipv6-literal.net", "0:0:0:0:0:0:0:1"})


def _share_form(text: str) -> str:
    r"""A network spelling in ONE form, by text alone: ``/`` as ``\``, and the
    long ways in (``\\?\UNC\``, ``\\.\UNC\``, ``\??\UNC\``) as ``\\``. ``..``
    and ``.`` are folded LEXICALLY (``ntpath.normpath``: it never opens
    anything, and it never climbs above ``\\host\share``)."""
    import ntpath
    import re

    t = str(text).strip().replace("/", "\\")
    m_unc = re.match(r"^(?:\\\\[?.]|\\\?\?)\\+unc\\+(.+)$", t, re.IGNORECASE)
    if m_unc:
        t = "\\\\" + m_unc.group(1)
    # Doubled separators (``\\\\server\\share``, as text pasted from an
    # escaped string) name the same share: two at the start, one elsewhere.
    lead = "\\\\" if t.startswith("\\\\") else ""
    t = lead + re.sub(r"\\{2,}", "\\\\", t[len(lead):].lstrip("\\") if lead else t)
    return ntpath.normpath(t)


def _share_kind(text: str) -> str:
    r"""What a network spelling reaches, by its TEXT (Windows only): ``""``
    for a path that is not one, ``"device"`` for a device path (anything
    behind ``\\?\``, ``\\.\`` or ``\??\`` that is neither a drive letter nor
    UNC — ``GLOBALROOT`` can reach the network and a volume name can reach
    this PC's own disk, and neither can be told apart without opening it),
    ``"this_pc"`` for a share named by this PC's own name or a loopback
    address (``\\localhost\C$`` is this PC's C: drive), else ``"network"``.
    Never opens anything (``socket.gethostname`` reads this PC's own name)."""
    if not _network_text(text):
        return ""
    t = _share_form(text)
    if t.startswith(("\\\\?\\", "\\\\.\\", "\\??\\")) or not t.startswith("\\\\"):
        return "device"
    host = t[2:].split("\\", 1)[0].split("@", 1)[0].casefold().rstrip(".")
    if not host:
        return "device"
    names = set(_THIS_PC_HOSTS)
    try:
        import socket

        names.add(socket.gethostname().casefold().rstrip("."))
    except OSError:  # pragma: no cover - defensive
        pass
    names.add(os.environ.get("COMPUTERNAME", "").casefold().rstrip("."))
    names.discard("")
    if (
        host in names
        or (host.startswith("127.") and host.replace(".", "").isdigit())
        or _is_loopback_or_unspecified_host(host)
    ):
        return "this_pc"
    return "network"


#: The refusal when a path is a DEVICE path (``\\?\GLOBALROOT\…``,
#: ``\\?\Volume{…}\…``, ``\\.\pipe\…``): what it reaches, this PC's own
#: disk or another computer, cannot be told without opening it, so it is
#: refused and the ordinary path is asked for.
SHARE_REFUSAL = (
    "That path is written as a device path, which Jarvis does not read. "
    "Use the folder's ordinary path instead (like C:\\Users\\... or \\\\server\\share\\...)."
)


#: Windows NTFS 8.3 short-name segment pattern (e.g. IRONJA~1, SECRET~1.KEY).
_SHORT_83_SEG = re.compile(r"~\d+(?:\.|$)")


def _is_local_drive(letter: str) -> bool:
    """True when Windows drive *letter* is a non-network local drive.

    Uses ``GetDriveTypeW`` (kernel metadata only, never opens network/SMB).
    """
    if os.name != "nt" or len(letter) != 1 or not letter.isalpha():
        return False
    try:
        import ctypes

        # 2=REMOVABLE, 3=FIXED, 5=CDROM, 6=RAMDISK (4=REMOTE excluded)
        dtype = ctypes.windll.kernel32.GetDriveTypeW(f"{letter.upper()}:\\")
        return dtype in (2, 3, 5, 6)
    except Exception:  # pragma: no cover - defensive
        return False


def _protected_by_text(target: Path) -> bool:
    r"""Is the network-spelled *target* (already in :func:`_share_form`) one
    of Iron Jarvis's own protected places, judged from its TEXT only? A share
    can be this PC's own disk under a name the text cannot reveal (this PC's
    address on the local network), and the old answer — ``os.stat`` up the
    path — opened a connection to whatever host the text named. So: a device
    path is refused outright; a share, on this PC or another computer, is
    refused when an admin share (``\\host\C$\rest``, read as ``C:\rest``)
    lands in a protected folder (resolving local drive paths on local disk to
    defeat 8.3 short names and symlinks/junctions without touching SMB), or
    its path holds a protected folder's last two names in a row
    (``.ironjarvis\secrets``)."""
    kind = _share_kind(str(target))
    if kind == "device":
        return True
    raw_parts = [p.casefold() for p in str(target)[2:].split("\\") if p]
    parts = [_sanitize_win_segment(p).casefold() for p in raw_parts]
    if parts:
        leaf = parts[-1]
        if any(leaf.startswith(p) for p in _PROTECTED_NAME_PREFIXES):
            return True
    resolved_local_admin: Path | None = None
    if len(parts) >= 2 and len(parts[1]) == 2 and parts[1][1] == "$" and parts[1][0].isalpha():
        drive = parts[1][0].upper()
        as_drive = Path(drive + ":\\" + "\\".join(parts[2:]))
        if any(_within(as_drive, root) for root in _PROTECTED_ROOTS):
            return True
        if kind == "this_pc" or _is_local_drive(drive):
            try:
                resolved_local_admin = _canonical(as_drive)
            except Exception:
                return True  # fail closed if local admin-share path cannot resolve
            if _network_text(resolved_local_admin):
                return True  # local symlink redirecting to UNC/device path
            rname = _sanitize_win_segment(resolved_local_admin.name).lower()
            if any(rname.startswith(p) for p in _PROTECTED_NAME_PREFIXES):
                return True
            if any(_within(resolved_local_admin, root) for root in _PROTECTED_ROOTS):
                return True
    # C13-C6: Fail closed on unexpanded Windows 8.3 short-name segments (e.g.
    # IRONJA~1, SECRET~1.KEY, VAULT~1.JSO) across ALL UNC share paths — not
    # only X$ admin shares — unless a local admin-share resolution already
    # expanded every 8.3 segment and verified it outside protected roots.
    if any(_SHORT_83_SEG.search(seg) for seg in (*raw_parts[1:], *parts[1:])):
        if resolved_local_admin is None or any(_SHORT_83_SEG.search(seg) for seg in resolved_local_admin.parts):
            return True
    # C13-C6 + C14-C2: On shares hosted on this PC (\\localhost\secrets\...,
    # \\127.0.0.1\..., IPv6-literal / lenient IPv4 loopback), a share can be
    # mounted directly at a protected directory/file without the parent
    # `.ironjarvis` segment. Match sanitized protected single segments & prefixes.
    if kind == "this_pc":
        for seg in parts[1:]:
            if seg in _THIS_PC_PROTECTED_SEGMENTS or any(seg.startswith(p) for p in _PROTECTED_NAME_PREFIXES):
                return True
    for root in _PROTECTED_ROOTS:
        tail = [_sanitize_win_segment(p).casefold() for p in root.parts[-2:]]
        if len(tail) == 2 and any(parts[i : i + 2] == tail for i in range(len(parts) - 1)):
            return True
    return False


def _canonical(path: str | Path) -> Path:
    """Resolve a path to a canonical form, FIRST stripping Windows device /
    extended-length prefixes that otherwise bypass the protected-root check.

    ``\\\\?\\C:\\...`` resolves with an anchor of ``\\\\?\\C:\\`` (not ``C:\\``), so
    ``is_relative_to`` / string containment against a normal root silently returns
    False while ``open()`` still honors the path — a real protected-root bypass.
    Stripping ``\\\\?\\``, ``\\\\.\\`` and ``\\\\?\\UNC\\`` (and forward-slash
    variants) before ``resolve()`` makes the anchors line up again.

    A NETWORK spelling (``\\\\host\\share``, ``//host/share``,
    ``\\\\?\\UNC\\…``, a device path) is NEVER resolved: ``resolve()`` opens
    it, and opening ``\\\\host\\share`` makes Windows connect to that host
    and offer it this PC's sign-in before any refusal (review of v1.772.0).
    It is folded by its text alone (:func:`_share_form`); a share's links
    are not followed."""
    s = os.fspath(path)
    if isinstance(s, bytes):
        s = s.decode("utf-8", errors="surrogateescape")
    if os.name == "nt":
        # C22-C6: normalize Windows Win32/NT prefixes (`\\?\`, `\\.\`, `\??\`,
        # including repeated slashes like `\??\\C:\...` and `/??//C:/...`)
        # before `Path.resolve()` so NT Object Manager paths can never bypass
        # protected-root containment.
        t = str(s).replace("/", "\\")
        t_lead = t.lstrip()
        m_unc = re.match(r"^(?:\\\\[?.]|\\\?\?)\\+unc\\+(.+)$", t_lead, re.IGNORECASE)
        if m_unc:
            return Path(_share_form("\\\\" + m_unc.group(1)))
        m_drv = re.match(r"^(?:\\\\[?.]|\\\?\?)\\+([A-Za-z]:(?:\\.*)?)$", t_lead)
        if m_drv:
            return Path(m_drv.group(1)).resolve()
        if _network_text(s):
            return Path(_share_form(s))
        s = t
    return Path(s).resolve()


def _within(target: Path, root: Path) -> bool:
    """Containment of ``target`` within ``root`` — robust to path-spelling tricks.

    First a case-insensitive string-prefix check (fast path), then an INODE
    IDENTITY check: walk target's ancestors and compare ``(st_dev, st_ino)`` to
    ``root``. Two spellings of the same directory (drive-letter ``C:\\...`` vs a
    local admin share ``\\\\localhost\\C$\\...``, an 8.3 short name, or a symlink)
    have the same inode, so this catches containment even when the strings diverge.
    """
    t = os.path.normcase(str(target))
    r = os.path.normcase(str(root))
    if t == r or t.startswith(r + os.sep):
        return True
    if os.name == "nt":
        # C14-C2: strip Windows NTFS ADS (`:stream` / `::$DATA`) and trailing
        # dots/spaces on every segment before containment comparison.
        t_clean = os.path.normcase(_sanitize_win_path_str(str(target)))
        r_clean = os.path.normcase(_sanitize_win_path_str(str(root)))
        if t_clean == r_clean or t_clean.startswith(r_clean + os.sep):
            return True
    # A root written with its trailing separator (``C:\``, and EVERY share
    # root: pathlib writes ``\\nas\clients`` as ``\\nas\clients\``, and a
    # mapped ``Z:\`` resolves to it) still holds what is under it (review of
    # the v1.772.0 fix: a share listed as a readable folder refused every file).
    seps = "\\/" if os.name == "nt" else "/"
    r_bare, t_bare = r.rstrip(seps), t.rstrip(seps)
    if r_bare != r and (t_bare == r_bare or t.startswith(r_bare + os.sep)):
        return True
    # The string prefix only diverges from a drive-letter root for a Windows UNC /
    # admin-share spelling (\\host\C$\...) — resolve() normalizes everything else.
    # Restrict the (per-ancestor stat) identity walk to that case so normal reads
    # keep the cheap string check.
    if os.name != "nt" or not str(target).startswith("\\\\"):
        return False
    # Review of v1.772.0: a target SPELLED as a share or a device is never
    # stat'ed — ``os.stat(\\host\share\…)`` connects to that host and offers
    # it this PC's sign-in. Containment of such a spelling is its text alone
    # (above); whether it is one of Iron Jarvis's own folders is
    # :func:`_protected_by_text`'s answer, in :func:`is_protected_path`.
    if _network_text(target) or _network_text(root):
        return False
    try:
        st = os.stat(root)
        root_id = (st.st_dev, st.st_ino)
    except OSError:
        return False  # root not statable → rely on the (failed) string check
    cur = target
    for _ in range(64):  # bounded ancestor walk
        try:
            s = os.stat(cur)
            if (s.st_dev, s.st_ino) == root_id:
                return True
        except OSError:
            pass
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return False


def register_protected_root(path: str | Path) -> None:
    """Mark *path* (and everything under it) as never agent-readable."""
    try:
        _PROTECTED_ROOTS.add(_canonical(path))
    except Exception:  # pragma: no cover - defensive
        pass


def protected_roots() -> list[Path]:
    """The registered protected roots, canonical.

    Exposed because the REPL worker enforces the same rule from INSIDE a child
    process (it cannot import this module — it is deliberately stdlib-only), so
    the parent has to hand it the roots. Policy stays here; only enforcement
    moves. Returning a copy keeps the registry itself append-only via
    :func:`register_protected_root`.
    """
    return sorted(_PROTECTED_ROOTS)


def use_config(config: Any) -> None:
    """Read the ``readable_folders`` setting LIVE from *config* (v1.356.0,
    G81). Called by ``core.config.load_config`` — the one place every
    platform's config is made — so the daemon, the CLI and every test
    platform bind the config they run on; the settings writer then changes
    that same object in place, and the next read check sees it. Held weakly:
    a config nobody holds any more stops limiting anything. ``None`` unbinds.
    """
    global _CONFIG_REF
    if config is None:
        _CONFIG_REF = None
        return
    try:
        _CONFIG_REF = weakref.ref(config)
    except TypeError:  # pragma: no cover - a config type with no weakref slot
        _CONFIG_REF = None


def _bound_config() -> Any:
    ref = _CONFIG_REF
    return ref() if ref is not None else None


def setting_folders() -> list[str]:
    """The folders the user listed in Settings › Permissions, as typed (blank
    entries dropped), or ``[]`` when there is no setting (no limit)."""
    cfg = _bound_config()
    raw = getattr(cfg, "readable_folders", None) if cfg is not None else None
    if not isinstance(raw, (list, tuple)):
        return []
    return [s.strip() for s in raw if isinstance(s, str) and s.strip()][:MAX_READABLE_FOLDERS]


def readable_hint() -> str:
    """ONE sentence naming the folders the user's setting lets Jarvis read
    ("" when there is no setting). Added to a read the SETTING refused
    (:func:`fs_read_ok`), because a refusal alone leaves a model guessing:
    seen live, a model that tried the usual Downloads place on a PC
    whose readable home was elsewhere told the user to change their
    permissions, when the Downloads folder it wanted was readable all along
    under the home folder the setting names. The folders are the user's own
    setting, as typed; at most :data:`HINT_FOLDERS`, the rest counted."""
    folders = setting_folders()
    if not folders:
        return ""
    shown = [f[:200] for f in folders[:HINT_FOLDERS]]
    text = "Jarvis may read: " + "; ".join(shown)
    more = len(folders) - len(shown)
    if more > 0:
        text += f"; and {more} more"
    return text + ". If what you want is inside one of them, use its full path there."


#: How many trailing parts of a refused path are looked for inside the
#: folders Jarvis may read ("Desktop/Quotes" before "Quotes").
SAME_NAME_PARTS = 3


def same_name_inside(path: str | Path) -> str:
    """Where the END of a refused *path* exists inside a folder the user's
    setting lets Jarvis read, or "" (v1.490.2).

    Seen live on a local model: refused the usual place for Downloads and
    shown the folders it may read, it listed another folder under the right
    home and still told the user that Downloads was not readable. The
    Downloads folder was there. This names it.

    Only the refused path's own last parts are used, as NAMES: the refused
    path is never touched. They are looked up inside the first
    :data:`HINT_FOLDERS` of the user's folders, the longest tail first
    (``Desktop/Quotes`` before ``Quotes``), so at most a few local stats, and
    only when a read was refused. A tail holding ``..``, a drive or an empty
    part is not used. One name alone is only ever a FOLDER (a file of the
    same name somewhere else is another file); a file is named with the
    folder it is in. BLOCKING (a few stats). Never raises."""
    try:
        folders = setting_folders()[:HINT_FOLDERS]
        if not folders:
            return ""
        text = os.fspath(path).replace("\\", "/")
        parts = [s for s in text.split("/") if s]
        if parts and parts[0].endswith(":"):
            parts = parts[1:]
        parts = parts[-SAME_NAME_PARTS:]
        for k in range(len(parts), 0, -1):
            tail = parts[-k:]
            if any(s in (".", "..") or ":" in s or len(s) > 200 for s in tail):
                continue
            for folder in folders:
                candidate = Path(folder).joinpath(*tail)
                try:
                    # ``lexists``: a link is named, never followed. A place
                    # Jarvis may not read anyway (a protected folder, the
                    # installation's own limit) is never named.
                    if not os.path.lexists(candidate):
                        continue
                    # One name alone must be a FOLDER: a file called
                    # notes.txt somewhere else is another file, not this one.
                    if k == 1 and not stat.S_ISDIR(os.lstat(candidate).st_mode):
                        continue
                    if is_protected_path(candidate) or _read_refusal(candidate):
                        continue
                    return f"There is a {' / '.join(tail)} at {candidate}."[:400]
                except OSError:
                    continue
    except Exception:  # noqa: BLE001 - a hint never fails a read check
        return ""
    return ""


def _env_roots() -> list[Path] | None:
    """Canonical ``IRONJARVIS_FS_ALLOWLIST`` roots; ``None`` = the variable is
    not set (no limit from it). A set variable whose folders all fail to
    resolve is ``[]`` — limited to nothing, as it always was."""
    allow = os.environ.get(_ENV, "").strip()
    if not allow:
        return None
    roots: list[Path] = []
    for raw in (r.strip() for r in allow.split(",") if r.strip()):
        try:
            roots.append(_canonical(raw))
        except Exception:  # pragma: no cover - defensive
            continue
    return roots


def _app_folders(cfg: Any) -> list[str]:
    """Jarvis's own working folders, readable whenever the setting is on: its
    home (uploads, work folders, made files — the protected roots inside it
    stay refused) and the chat files folder."""
    out: list[str] = []
    try:
        home = getattr(cfg, "home", None)
        if home:
            out.append(os.fspath(home))
    except Exception:  # noqa: BLE001 - defensive
        pass
    try:
        out.append(os.fspath(cfg.chat_files_dir))
    except Exception:  # noqa: BLE001 - no Documents folder resolvable
        pass
    return out


def _setting_roots() -> list[Path] | None:
    """Canonical roots the setting allows (the user's folders + Jarvis's own),
    or ``None`` when the setting is empty (no limit from it)."""
    folders = setting_folders()
    if not folders:
        return None
    cfg = _bound_config()
    key = (
        tuple(folders),
        os.fspath(getattr(cfg, "home", "") or ""),
        str(getattr(cfg, "chat_files_root", "") or ""),
    )
    with _CACHE_LOCK:
        hit = _ROOTS_CACHE.get(key)
    if hit is not None:
        return list(hit)
    roots: list[Path] = []
    for raw in [*folders, *_app_folders(cfg)]:
        try:
            p = _canonical(raw)
        except Exception:  # noqa: BLE001 - an unparseable entry limits to nothing
            continue
        if p not in roots:
            roots.append(p)
    with _CACHE_LOCK:
        if len(_ROOTS_CACHE) > 16:
            _ROOTS_CACHE.clear()
        _ROOTS_CACHE[key] = list(roots)
    return roots


def _within_any(target: Path, roots: list[Path]) -> bool:
    return any(_within(target, root) for root in roots)


#: What :func:`allowlist_roots` answers when the limits are on but no folder
#: satisfies both (the installation's folders and the setting's share none):
#: one folder that holds nothing, so a child enforcing "only inside these"
#: (the REPL) reads nothing too — an empty list would read as "no limit".
NOTHING_READABLE = Path(tempfile.gettempdir()) / "ironjarvis-no-readable-folders"


def allowlist_roots() -> list[Path]:
    """The canonical roots reads are confined to; empty means unrestricted.

    Intersects the active read-confinement layers: any per-context
    :func:`confine_reads` scope, ``IRONJARVIS_FS_ALLOWLIST``, and the setting's
    roots (the user's folders + Jarvis's own working folders). When any layer
    is active and no folder satisfies all active layers, fails closed with
    ``[NOTHING_READABLE]``. The REPL hands this list to its child and the
    access summary shows it, so it says exactly what :func:`fs_path_allowed`
    and :func:`fs_read_ok` enforce."""
    confined = _CONFINED.get()
    env = _env_roots()
    setting = _setting_roots()
    layers: list[list[Path]] = []
    if confined is not None:
        layers.append(list(confined))
    if env is not None:
        layers.append(list(env))
    if setting is not None:
        layers.append(list(setting))
    if not layers:
        return []
    acc = list(dict.fromkeys(layers[0]))
    if not acc:
        return [NOTHING_READABLE]
    for layer in layers[1:]:
        if not layer:
            return [NOTHING_READABLE]
        both: list[Path] = []
        for p in [*(a for a in acc if _within_any(a, layer)), *(b for b in layer if _within_any(b, acc))]:
            if p not in both:
                both.append(p)
        acc = both
        if not acc:
            return [NOTHING_READABLE]
    return acc


#: v1.509.0 (lead review of second-review F1): the folders a run's reads
#: are CONFINED to, or None (every other run: no extra limit). Set by the
#: agent runtime around a run another computer's task started, so the
#: readers that take an absolute path (``list_folder``, ``read_document``,
#: ``extract_pdf``, the spreadsheet readers) cannot list or read this
#: computer's folders for a computer that will be sent the answer. A context
#: value, so a helper awaited inside the run and a worker thread started by
#: one of its tools (``asyncio.to_thread`` copies the context) are confined
#: too. A daemon route never sets it.
_CONFINED: "contextvars.ContextVar[tuple[Path, ...] | None]" = contextvars.ContextVar(
    "iron_jarvis_reads_confined", default=None
)

CONFINED_REFUSAL = (
    "This task came from another computer, so it may read only its own folder."
)


def confine_reads(roots: "list[str | Path]") -> "contextvars.Token":
    """Confine this context's reads to *roots* PLUS whatever it is already
    confined to (a helper's own folder is added to its parent's, never
    swapped for it). A root that cannot be resolved is left out, so an
    unreadable list confines to nothing rather than to everything. Returns
    the token for :func:`release_reads`."""
    kept: list[Path] = list(_CONFINED.get() or ())
    for root in roots or []:
        try:
            if str(root or "").strip():
                kept.append(_canonical(root))
        except Exception:  # noqa: BLE001 — left out: fail closed
            continue
    return _CONFINED.set(tuple(kept))


def release_reads(token: "contextvars.Token") -> None:
    """Undo :func:`confine_reads`. Never raises."""
    try:
        _CONFINED.reset(token)
    except (ValueError, LookupError, RuntimeError):  # another context's token
        _CONFINED.set(None)


def reads_confined() -> bool:
    """Is this context's reading confined (:func:`confine_reads`)?"""
    return _CONFINED.get() is not None


def _read_refusal(path: str | Path) -> str:
    """``""`` when the folder layers allow *path*, else the sentence that says
    which limit refused it. The protected layer is NOT checked here."""
    confined = _CONFINED.get()
    if confined is not None:
        try:
            if not _within_any(_canonical(path), list(confined)):
                return CONFINED_REFUSAL
        except Exception:  # noqa: BLE001 — unreadable: refuse
            return CONFINED_REFUSAL
    env = _env_roots()
    setting = _setting_roots()
    if env is None and setting is None:
        return ""
    try:
        target = _canonical(path)
    except Exception:
        return READ_REFUSAL_INSTALL if env is not None else READ_REFUSAL
    # The installation's limit first: when IT refuses, Settings cannot help
    # (a listed folder must sit inside it), so the sentence does not send the
    # user there.
    if env is not None and not _within_any(target, env):
        return READ_REFUSAL_INSTALL
    if setting is not None and not _within_any(target, setting):
        return READ_REFUSAL
    return ""


def read_limits_set() -> bool:
    """Whether reading is confined to listed folders at all: the
    installation's own limit, or the user's "Folders Jarvis may read"."""
    return _env_roots() is not None or _setting_roots() is not None


def is_protected_path(path: str | Path) -> bool:
    """True if *path* resolves inside any registered protected root (or is a key
    file by name), robust to Windows ``\\\\?\\`` / ``\\??\\`` device-prefix,
    NTFS ADS (``:stream`` / ``::$DATA``), trailing dots/spaces, and case tricks."""
    raw_is_network = _network_text(path)
    try:
        target = _canonical(path)
    except Exception:
        return True  # un-resolvable → treat as protected (fail-closed)
    if os.name == "nt":
        target_norm = str(target).replace("/", "\\")
        if target_norm.startswith(("\\\\?\\", "\\\\.\\", "\\??\\")):
            return True  # C22-C6: fail closed on any unstripped NT/device prefix
        if raw_is_network and not _network_text(target):
            try:
                raw_text = os.fspath(path)
                if isinstance(raw_text, bytes):
                    raw_text = raw_text.decode("utf-8", errors="surrogateescape")
                if _protected_by_text(Path(_share_form(str(raw_text)))):
                    return True
            except Exception:  # noqa: BLE001 — fail closed on malformed raw share
                return True
    candidates: list[Path] = [target]
    if os.name == "nt" and not _network_text(target):
        sanitized_str = _sanitize_win_path_str(str(target))
        if sanitized_str != str(target):
            sanitized = Path(sanitized_str)
            candidates.append(sanitized)
            try:
                resolved_sanitized = _canonical(sanitized)
                if resolved_sanitized not in candidates:
                    candidates.append(resolved_sanitized)
            except Exception:
                return True  # fail closed if sanitized local path cannot resolve
    for cand in candidates:
        name = _sanitize_win_segment(cand.name).lower() if os.name == "nt" else cand.name.lower()
        if any(name.startswith(p) for p in _PROTECTED_NAME_PREFIXES):
            return True
    # A share or a device path (as typed, or as a mapped drive resolved to)
    # is judged by its TEXT, never opened (review of v1.772.0).
    for cand in candidates:
        if _network_text(cand):
            if _protected_by_text(cand):
                return True
            if cand is target:
                return False
    if not _PROTECTED_ROOTS:
        return False
    return any(_within(cand, root) for cand in candidates for root in _PROTECTED_ROOTS)


def fs_path_allowed(path: str | Path) -> bool:
    """Do the folder limits allow reading *path*?

    ``IRONJARVIS_FS_ALLOWLIST`` (an installation's limit) and the
    ``readable_folders`` setting (the user's, v1.356.0 G81) each confine
    reads when set; both set = both must allow it. Neither set (the local
    default) → unrestricted. This is the folder layer ONLY; callers should
    also reject :func:`is_protected_path` paths.
    """
    return _read_refusal(path) == ""


def read_root_problem(root: str | Path, *, must_exist: bool = True) -> str | None:
    """Why *root* cannot be one of the folders Jarvis may read, or None
    (v1.356.0, G81) — the check the settings writer runs on every folder the
    user lists, before it is saved.

    The first three of :func:`root_problem`'s answers, asked for READING:
    absolute, a folder on this machine, not a protected folder and inside
    the installation's own limit when it has one. It never consults the
    setting it is validating (changing the folders must not be refused by
    the old ones) and never probes writability (a read-only share is a
    perfectly good folder to read). ``must_exist=False`` (an Undo putting a
    saved limit back) skips only "not a folder on this machine": a folder
    that went missing reads nothing, and refusing the restore would leave
    reads unlimited. BLOCKING (it stats the folder): call it off the event
    loop."""
    return root_problem(root, for_reading=True, _must_exist=must_exist)


def dir_writable(path: str | Path) -> bool:
    """Can this app create a file in *path* RIGHT NOW? (v1.228.0, audit T3)

    Probed, never inferred: ``os.access(W_OK)`` lies on Windows (it ignores
    ACLs), so the one honest answer is to create a file and delete it. ONE
    ``os.open(O_CREAT|O_EXCL)`` of a hidden ``.ij-probe-*`` name, unlinked
    right after. Any ``OSError`` (EACCES/EPERM, a read-only mount, a
    vanished folder) is "not writable".

    NOT ``tempfile.NamedTemporaryFile``/``mkstemp``: on Windows they catch
    ``PermissionError`` and RETRY up to ``TMP_MAX`` (10,000) times as long as
    ``os.access(dir, W_OK)`` says writable — which, per the lie above, it
    always does — so on a real RX-only folder the "probe" spun for minutes
    (measured on this task's first cut).

    BLOCKING: this touches the filesystem — a network share or an unhydrated
    OneDrive path stalls for as long as the OS takes — so every caller on the
    event loop goes through ``asyncio.to_thread`` (the v1.153.1 rule).
    """
    import secrets

    probe = os.path.join(os.fspath(path), f".ij-probe-{os.getpid()}-{secrets.token_hex(4)}")
    try:
        fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        return False
    try:
        os.close(fd)
    finally:
        try:
            os.unlink(probe)
        except OSError:
            pass
    return True


def root_problem(
    root: str | Path, *, for_reading: bool = False, _must_exist: bool = True
) -> str | None:
    """Why a folder cannot be worked in DIRECTLY, or None when it can — THE
    one definition behind every "work in the user's own folder" door
    (v1.231.0, audit AE1/T4; it used to live in ``routes/projects`` as
    ``_root_problem`` while ``usable_workspace_root`` re-derived the same
    predicate as a bool, and ``Orchestrator.create_session`` — the seam every
    schedule, reflex, goal and phone door ends in — asked neither).

    Four honest answers, in the order a user would fix them: not absolute,
    not a folder on this machine, a folder the app's file policy refuses (a
    protected root such as the secrets/undo stores, or a path outside the
    ``IRONJARVIS_FS_ALLOWLIST``), or a folder this app cannot save a file in
    (v1.228.0, audit T3 — ``C:\\Users``, ``C:\\``, an RX-only share).
    BLOCKING (the writability probe creates a file): call it off the event
    loop — ``asyncio.to_thread`` at every route/lane seam.

    ``for_reading`` (v1.356.0, G81 — :func:`read_root_problem`): the same
    door for a folder the user lists in "Folders Jarvis may read": only the
    PROTECTED and the INSTALLATION's limits apply (never the setting being
    changed), and there is no writability probe.
    """
    p = Path(root)
    if not p.is_absolute():
        return "folder must be an absolute path"
    kind = _share_kind(str(root))
    if kind == "device":
        return f"{SHARE_REFUSAL} ({root})"
    if kind and not for_reading:
        return (
            f"network share folders cannot be used as a working folder here: {root}. "
            "Use a local folder on this PC."
        )
    if for_reading:
        if is_protected_path(str(p)):
            return f"that folder holds Iron Jarvis's own keys or records, which are never read: {root}"
        env = _env_roots()
        if env is not None:
            try:
                inside = _within_any(_canonical(p), env)
            except Exception:  # noqa: BLE001 - unresolvable = not inside
                inside = False
            if not inside:
                return f"this installation does not allow reading that folder: {root}"
        if _must_exist and not p.is_dir():
            return f"folder does not exist on this machine: {root}"
        return None
    if not p.is_dir():
        return f"folder does not exist on this machine: {root}"
    if not is_protected_path(str(p)) and _read_refusal(p) == READ_REFUSAL:
        # v1.356.0 integrate (G81): the USER's "Folders Jarvis may read"
        # refused it — say where that is changed (a project root, a chat's
        # work folder or a schedule's folder outside the listed ones).
        return (
            f"that folder isn't one Jarvis may read or work in: {root} "
            "— change the folders in Settings › Permissions, or pick one of them"
        )
    if not fs_path_allowed(str(p)) or is_protected_path(str(p)):
        return (
            f"folder is protected or outside the app's allowed file roots: {root} "
            "— pick a folder this app may read and write in"
        )
    if not dir_writable(p):
        return (
            f"folder is not writable by this app: {root} "
            "— pick a folder you can save files in"
        )
    return None


def usable_workspace_root(path: str | Path) -> bool:
    """May a session/turn run DIRECTLY in this folder? (v1.189.0)

    The one predicate behind every "work in the user's own folder" door —
    chat's workspace pick, ``POST /sessions``' ``workspace_root``, the dynamic
    spawn's, a project root. Absolute + an existing directory +
    allowlist-clean + not a protected root + WRITABLE (v1.228.0: a live chat
    bound to ``C:\\Users`` passed every check here and then failed its
    ``write_document`` naming a hidden ``.tmp`` file — a folder the app cannot
    save in is refused at the door, with the reason). One definition, because
    the measured failure mode of this area is two doors answering differently
    and a job losing its folder on the way through the second one.

    BLOCKING (the writability probe creates a file): call it off the event
    loop — ``asyncio.to_thread`` at every route/lane seam.
    """
    try:
        return root_problem(path) is None
    except Exception:  # noqa: BLE001 — an unparseable path is not a workspace
        return False


def fs_read_ok(path: str | Path) -> tuple[bool, str]:
    """Combined read gate for agent file tools.

    Returns ``(ok, reason)``. A path is readable only if it is not a protected
    root and satisfies the folder limits. ``reason`` is a user-facing error
    when not ``ok``: a folder-limit refusal is ONE plain sentence that says
    where to change it when the user's setting refused (:data:`READ_REFUSAL`)
    — it never names the environment variable (v1.356.0, G81).
    """
    if is_protected_path(path):
        if _share_kind(os.fspath(path)) == "device":
            return False, SHARE_REFUSAL
        return False, "path is a protected secrets/key directory and is not readable"
    why = _read_refusal(path)
    if why:
        if why == READ_REFUSAL:
            # v1.490.1: say what MAY be read, so a wrong guess at a folder's
            # place is corrected instead of ending in "change your permissions".
            hint = readable_hint()
            if hint:
                why = why + " " + hint
                # v1.490.2: and where a folder of that name IS readable.
                found = same_name_inside(path)
                if found:
                    why = why + " " + found
        return False, why
    return True, ""
