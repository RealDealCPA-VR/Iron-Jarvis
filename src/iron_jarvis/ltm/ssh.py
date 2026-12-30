"""Remote long-term-memory over SSH/SFTP (§21 extension).

A directory of markdown notes on a REMOTE host, reachable over SSH — so a user's
"second brain" can live on a server/NAS and still be searched + appended to. Same
uniform hit shape as the local markdown connector, but files are listed / read /
written over an SFTP channel.

The SFTP client is INJECTABLE (``sftp_factory``) so tests run fully offline;
production lazily builds a ``paramiko`` client (auth by a password resolved from
the vault, or a private-key file). paramiko is imported lazily so this module
imports cleanly even where it isn't installed.
"""

from __future__ import annotations

import ipaddress
import math
import os
import posixpath
import re
import socket
import types
from typing import Any, Callable

from .base import (
    LTMConnector,
    LTMWriteRefused,
    MarkdownDirConnector,
    _mask_ltm_text,
    _snippet,
    slugify,
)
from .cloud_base import _is_noncanonical_ipv4_host
from .http_rag import _METADATA_HOSTS, _THIS_NET_V4

#: C14-B7 (P1): Hard bounds on SFTP directory listing and single note reads.
_MAX_SSH_FILES = 500
_MAX_SSH_READ_BYTES = 2 * 1024 * 1024
_SSH_HOST_RE = re.compile(
    r"^[a-z0-9_](?:[a-z0-9_-]{0,62})(?:\.[a-z0-9_](?:[a-z0-9_-]{0,62}))*$"
)
_SSH_QUERY_SECRET_RE = re.compile(
    r"([?&](?:key|api[_-]?key|token|access_token|secret|auth)=)[^&\s'\"]+",
    re.IGNORECASE,
)


def _scrub_ssh_error(exc: BaseException, *, limit: int = 300) -> str:
    """Mask credential/token shapes and URL query secrets in SSH/SFTP error
    details surfaced to tools and routes (C22-B10)."""
    raw = f"{type(exc).__name__}: {exc}"
    try:
        cleaned = _mask_ltm_text(raw)
    except Exception:  # noqa: BLE001
        cleaned = type(exc).__name__
    cleaned = _SSH_QUERY_SECRET_RE.sub(r"\1***", cleaned)
    return cleaned[:limit]


#: AWS IPv6 IMDS endpoint and IPv6-transition networks (always blocked, C14-B7 / C16-B5).
_AWS_IPV6_IMDS = ipaddress.IPv6Address("fd00:ec2::254")
_UNSPEC_V6 = ipaddress.IPv6Address("::")
_LOOPBACK_V6 = ipaddress.IPv6Address("::1")
_IPV4_COMPAT_NET = ipaddress.IPv6Network("::/96")
_SIIT_NET = ipaddress.IPv6Network("::ffff:0:0:0/96")
_NAT64_WK_NET = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL_NET = ipaddress.IPv6Network("64:ff9b:1::/48")
_ALIBABA_IMDS_V4 = ipaddress.IPv4Address("100.100.100.200")


def _ssh_ip_candidates(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            candidates.append(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            candidates.append(ip.sixtofour)
        if ip.teredo is not None:
            candidates.extend(ip.teredo)
        if (
            (ip in _IPV4_COMPAT_NET and ip not in (_UNSPEC_V6, _LOOPBACK_V6))
            or ip in _SIIT_NET
            or ip in _NAT64_WK_NET
            or ip in _NAT64_LOCAL_NET
        ):
            candidates.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return candidates


def _check_ssh_ip(ip: Any) -> str | None:
    """Return a refusal reason if *ip* is a disallowed SSH SSRF target, else None."""
    if isinstance(ip, ipaddress.IPv6Address) and ip in _NAT64_LOCAL_NET:
        return "NAT64 address is blocked"
    for cand in _ssh_ip_candidates(ip):
        suffix = f" (via {ip})" if cand != ip else ""
        if cand == _AWS_IPV6_IMDS or cand == _ALIBABA_IMDS_V4:
            return f"cloud metadata address is blocked{suffix}"
        if cand.is_link_local:
            return f"link-local or cloud metadata address is blocked{suffix}"
        if cand.is_unspecified or (isinstance(cand, ipaddress.IPv4Address) and cand in _THIS_NET_V4):
            return f"unspecified or this-network address is blocked{suffix}"
        if cand.is_loopback:
            return f"loopback address is blocked{suffix}"
        if cand.is_multicast:
            return f"multicast address is blocked{suffix}"
        if cand.is_reserved:
            return f"reserved address is blocked{suffix}"
    return None


def _validate_ssh_local_file(raw_path: str, label: str) -> str:
    """Validate a local SSH credential/config path (``key_path`` or
    ``known_hosts_path``) BEFORE Paramiko touches the filesystem (C14-B7).

    Expands ``~`` (matching Paramiko's ``os.path.expanduser``) and checks
    network spellings, protected paths, and ``fs_read_ok`` on the expanded
    path before returning it."""
    text = str(raw_path or "").strip()
    if not text:
        return ""
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise ValueError(f"SSH {label} contains control characters")
    from ..core.fs_policy import fs_read_ok, is_protected_path
    from ..tools.base import _network_spelling

    if _network_spelling(text):
        raise ValueError(
            f"SSH {label} cannot use a network share or device path"
        )
    expanded = os.path.expanduser(text)
    if _network_spelling(expanded):
        raise ValueError(
            f"SSH {label} cannot use a network share or device path"
        )
    if is_protected_path(text) or is_protected_path(expanded):
        raise ValueError(
            f"SSH {label} cannot point to a protected Iron Jarvis path"
        )
    ok, reason = fs_read_ok(expanded)
    if not ok:
        raise ValueError(f"SSH {label} is not allowed: {reason}")
    return expanded


def validate_ssh_source(
    host: str,
    port: Any = 22,
    remote_path: str = "",
    key_path: str = "",
    known_hosts_path: str = "",
    *,
    resolve_dns: bool = False,
    resolver: Callable[[str], list[str]] | None = None,
) -> tuple[str, int, str, str, str]:
    """C14-B7 (P1): Validate SSH memory base host, port, remote path, and local
    key/known_hosts paths before persistence or Paramiko connection.

    Returns ``(clean_host, clean_port, clean_remote_path, clean_key_path, clean_known_hosts_path)``.
    """
    raw_host = str(host or "").strip()
    if not raw_host:
        raise ValueError("an ssh source needs a host and a remote path")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in raw_host):
        raise ValueError("SSH host contains whitespace or control characters")
    if any(ch in raw_host for ch in ("/", "\\", "@", "?", "#")):
        raise ValueError("SSH host contains disallowed characters")

    clean_remote = str(remote_path or "").strip()
    if not clean_remote:
        raise ValueError("an ssh source needs a host and a remote path")
    if any(ch in clean_remote for ch in ("\x00", "\r", "\n")):
        raise ValueError("SSH remote path contains disallowed control characters")

    if port is None:
        port_val = 22
    elif isinstance(port, bool):
        raise ValueError("SSH port must be an integer between 1 and 65535")
    elif isinstance(port, float) and (not math.isfinite(port) or not port.is_integer()):
        raise ValueError("SSH port must be an integer between 1 and 65535")
    else:
        try:
            port_val = int(port)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("SSH port must be an integer between 1 and 65535") from exc
    if not (1 <= port_val <= 65535):
        raise ValueError("SSH port must be between 1 and 65535")

    unbracketed = raw_host[1:-1] if (raw_host.startswith("[") and raw_host.endswith("]")) else raw_host
    low_host = unbracketed.lower().rstrip(".")
    if not low_host:
        raise ValueError("SSH host is invalid")
    if (
        low_host in _METADATA_HOSTS
        or low_host == "ipv6-literal.net"
        or low_host.endswith(
            (
                ".metadata.google.internal",
                ".metadata.goog",
                ".metadata.azure.internal",
                ".ipv6-literal.net",
            )
        )
    ):
        raise ValueError(f"SSH host {raw_host!r} is a blocked metadata host")
    if low_host == "localhost" or low_host.endswith(".localhost"):
        raise ValueError(f"SSH host {raw_host!r} is a blocked loopback host")
    if _is_noncanonical_ipv4_host(low_host):
        raise ValueError(f"SSH host {raw_host!r} uses a non-canonical IPv4 address")

    bare_ip_host = low_host.split("%", 1)[0] if ":" in low_host else low_host
    try:
        literal_ip = ipaddress.ip_address(bare_ip_host)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        why = _check_ssh_ip(literal_ip)
        if why:
            raise ValueError(f"SSH host {raw_host!r} refused: {why}")
    else:
        if "%" in low_host or ":" in low_host or not _SSH_HOST_RE.match(low_host):
            raise ValueError(f"SSH host {raw_host!r} is not a valid hostname or IP")
        if resolve_dns:
            try:
                if resolver is not None:
                    addrs = list(resolver(low_host))
                else:
                    infos = socket.getaddrinfo(low_host, port_val, type=socket.SOCK_STREAM)
                    addrs = list(dict.fromkeys(str(info[4][0]).split("%")[0] for info in infos))
            except OSError as exc:
                # C16-B5 (P0): Fail closed on DNS errors when resolve_dns=True.
                raise ValueError(f"SSH host {raw_host!r} could not be resolved") from exc
            if not addrs:
                raise ValueError(f"SSH host {raw_host!r} could not be resolved")
            for raw_addr in addrs:
                try:
                    ip = ipaddress.ip_address(str(raw_addr).split("%")[0])
                except ValueError as exc:
                    raise ValueError(
                        f"SSH host {raw_host!r} resolved to invalid IP {raw_addr!r}"
                    ) from exc
                why = _check_ssh_ip(ip)
                if why:
                    raise ValueError(
                        f"SSH host {raw_host!r} resolves to refused IP {ip}: {why}"
                    )

    clean_key = _validate_ssh_local_file(key_path, "key_path")
    clean_kh = _validate_ssh_local_file(known_hosts_path, "known_hosts_path")
    return unbracketed, port_val, clean_remote, clean_key, clean_kh


def _is_safe_sftp_filename(name: Any) -> bool:
    """True when an SFTP ``listdir`` entry is a single basename with no path
    separators, traversal segments, or NUL bytes (C14-B7)."""
    s = str(name or "")
    if not s or not s.endswith(".md"):
        return False
    if "\x00" in s or "/" in s or "\\" in s:
        return False
    if s in (".", "..") or posixpath.basename(s) != s:
        return False
    return True


class SSHBrainConnector(LTMConnector):
    """Search / append a remote folder of ``.md`` notes over SSH (SFTP)."""

    name = "ssh"

    def __init__(
        self,
        host: str,
        remote_path: str,
        *,
        port: int = 22,
        username: str = "",
        password_resolver: Callable[[], str | None] | None = None,
        key_path: str = "",
        known_hosts_path: str = "",
        sftp_factory: Callable[[], Any] | None = None,
        timeout: int = 10,
    ) -> None:
        self.host = host
        self.remote_path = remote_path or "."
        if port is None:
            self.port: Any = 22
        elif isinstance(port, (bool, float)):
            self.port = port
        else:
            try:
                self.port = int(port)
            except (TypeError, ValueError, OverflowError):
                self.port = port
        self.username = username
        self._password_resolver = password_resolver or (lambda: None)
        self.key_path = key_path
        self.known_hosts_path = known_hosts_path
        self._sftp_factory = sftp_factory
        self._timeout = timeout

    # -- connection -------------------------------------------------------
    def _check_local_only(self) -> None:
        """C14-B4 (P0): Refuse outbound SSH memory base access while Local only is active."""
        try:
            from ..providers import egress as _egress

            sc = _egress.current_scope()
            local_only_on = bool(sc.on or sc.unread)
        except Exception as exc:  # noqa: BLE001 — fail closed
            raise LTMWriteRefused(
                "Local only status could not be checked, so that SSH memory base was not contacted."
            ) from exc
        if local_only_on:
            raise LTMWriteRefused(
                f"Local only is on, so {self.name} (an SSH memory base) cannot be accessed."
            )

    def _connect(self) -> tuple[Callable[[], None], Any]:
        """Return ``(closer, sftp)``; ``closer()`` tears the connection down.

        A ``sftp_factory`` (tests) short-circuits the network entirely. Otherwise
        a paramiko SSHClient connects with verified host keys (system
        ``known_hosts`` plus optional ``known_hosts_path`` under
        ``RejectPolicy``), a private key (``key_path``) or the vault-resolved
        password, and opens an SFTP channel.
        """
        self._check_local_only()
        clean_host, clean_port, _clean_rpath, clean_key, clean_kh = validate_ssh_source(
            self.host,
            self.port,
            self.remote_path,
            key_path=self.key_path,
            known_hosts_path=self.known_hosts_path,
            resolve_dns=False,
        )
        if self._sftp_factory is not None:
            sftp = self._sftp_factory()
            return (getattr(sftp, "close", lambda: None), sftp)

        import paramiko  # lazy: only when a real remote source is used

        # Only perform live DNS SSRF rebinding check when using the real
        # paramiko library (matching http_rag._uses_mock_or_double_client so
        # offline tests injecting a fake paramiko module never touch DNS).
        ssh_cls = getattr(paramiko, "SSHClient", None)
        is_real_paramiko = isinstance(paramiko, types.ModuleType) and str(
            getattr(ssh_cls, "__module__", "")
        ).startswith("paramiko")
        if is_real_paramiko:
            validate_ssh_source(
                clean_host,
                clean_port,
                self.remote_path,
                key_path=clean_key,
                known_hosts_path=clean_kh,
                resolve_dns=True,
            )

        client = paramiko.SSHClient()
        load_system = getattr(client, "load_system_host_keys", None)
        if callable(load_system):
            load_system()
        if clean_kh:
            load_custom = getattr(client, "load_host_keys", None)
            if callable(load_custom):
                load_custom(clean_kh)
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        kwargs: dict[str, Any] = {
            "hostname": clean_host,
            "port": clean_port,
            "username": self.username or None,
            "timeout": self._timeout,
            "allow_agent": False,
            "look_for_keys": False,
        }
        if clean_key:
            kwargs["key_filename"] = clean_key
        else:
            kwargs["password"] = self._password_resolver()
        try:
            client.connect(**kwargs)
        except Exception as exc:  # noqa: BLE001 — surface as a clean, actionable error
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
            raise ValueError(
                f"could not connect to {self.host}:{self.port}: "
                f"{_scrub_ssh_error(exc)}"
            ) from exc
        try:
            sftp = client.open_sftp()
        except Exception as exc:  # noqa: BLE001 — never leak the open SSH socket
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
            raise ValueError(
                f"could not open SFTP session on {self.host}:{self.port}: "
                f"{_scrub_ssh_error(exc)}"
            ) from exc

        def _close() -> None:
            try:
                sftp_close = getattr(sftp, "close", None)
                if callable(sftp_close):
                    sftp_close()
            finally:
                client.close()

        return (_close, sftp)

    def _md_files(self, sftp: Any) -> list[str]:
        try:
            names = sftp.listdir(self.remote_path)
        except Exception:  # noqa: BLE001 — a missing/denied dir yields no notes
            return []
        safe = [str(n) for n in sorted(names) if _is_safe_sftp_filename(n)]
        return safe[:_MAX_SSH_FILES]

    @staticmethod
    def _read(sftp: Any, path: str) -> str:
        try:
            with sftp.open(path, "r") as fh:
                data = fh.read(_MAX_SSH_READ_BYTES + 1)
        except Exception:  # noqa: BLE001
            return ""
        if len(data) > _MAX_SSH_READ_BYTES:
            data = data[:_MAX_SSH_READ_BYTES]
        return data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data)

    # -- LTMConnector -----------------------------------------------------
    def search(self, query: str, k: int = 5) -> list[dict[str, Any]]:
        closer, sftp = self._connect()
        try:
            scored: list[tuple[float, dict[str, Any]]] = []
            for name in self._md_files(sftp):
                if not _is_safe_sftp_filename(name):
                    continue
                path = posixpath.join(self.remote_path, name)
                text = self._read(sftp, path)
                title = name[:-3] if name.endswith(".md") else name
                score = MarkdownDirConnector._lexical_score(title, text, query)
                if score <= 0.0:
                    continue
                scored.append(
                    (
                        score,
                        {
                            "title": title,
                            "snippet": _snippet(text, query),
                            "ref": f"{self.host}:{path}",
                            "source": self.name,
                        },
                    )
                )
            scored.sort(key=lambda item: item[0], reverse=True)
            return [hit for _, hit in scored[:k]]
        finally:
            try:
                closer()
            except Exception:  # noqa: BLE001
                pass

    def append(self, title: str, content: str) -> str:
        # C18-B4 (P0): Mask secret-shaped values before writing off-machine via SFTP.
        safe_title = _mask_ltm_text(str(title or ""))
        safe_content = _mask_ltm_text(str(content or ""))
        closer, sftp = self._connect()
        try:
            path = posixpath.join(self.remote_path, f"{slugify(safe_title)}.md")
            existing = self._read(sftp, path).rstrip()
            body = (
                f"{existing}\n\n{safe_content.rstrip()}\n"
                if existing
                else f"# {safe_title}\n\n{safe_content.rstrip()}\n"
            )
            with sftp.open(path, "w") as fh:
                fh.write(body)
            return f"{self.host}:{path}"
        finally:
            try:
                closer()
            except Exception:  # noqa: BLE001
                pass
