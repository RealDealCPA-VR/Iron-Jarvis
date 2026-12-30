"""Permanent AST choke-point lint gate & unit tests for ``iron_jarvis.core.http``.

Enforces Pattern 1 across ``src/iron_jarvis/``:
* No raw ``httpx.{Client,AsyncClient,get,post,put,patch,delete,head,request,stream}``
  calls outside ``core/http.py``.
* No raw ``urllib.request.urlopen`` calls outside ``core/http.py``,
  ``daemon/serve_fast.py``, and ``mcpserver/stdio_shim.py``.
* No duplicate ``{8787, 8788, 8765}`` control-port sets outside ``core/http.py``
  (empty allowlist: every caller routes through ``core.http.reserved_control_ports()``).
* No ``zlib.decompressobj`` HTTP stream decoders outside ``core/http.py``.
* ``core/http.py`` keeps top-level imports strictly stdlib-only so ``core`` has
  zero eager third-party or cross-package imports.

Also exercises every helper in ``core/http.py``: control ports + env overrides,
non-canonical & lenient IPv4, IPv6 transition embeddings (IPv4-mapped, 6to4,
Teredo, IPv4-compat, SIIT, RFC 6052 & RFC 8215 NAT64), SSRF policies,
DNS-guard detection, dynamic ``httpx`` / ``socket.getaddrinfo`` monkeypatching,
and sync/async bounded response reading (Content-Length, wire cap, gzip/deflate
decompression bombs, stacked encodings, MockTransport ``is_stream_consumed``,
deadlines, and truncation).
"""

from __future__ import annotations

import ast
import functools
import gzip
import ipaddress
import socket
import sys
import time
import tracemalloc
import types
import zlib
from pathlib import Path
from typing import Any

import httpx
import pytest

from iron_jarvis.core import http as core_http

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "iron_jarvis"

BANNED_HTTPX_CALLS = frozenset({
    "Client",
    "AsyncClient",
    "get",
    "post",
    "put",
    "patch",
    "delete",
    "head",
    "request",
    "stream",
})

RAW_HTTPX_ALLOWLIST = frozenset({"core/http.py"})
URLOPEN_ALLOWLIST = frozenset({
    "core/http.py",
    "daemon/serve_fast.py",
    "mcpserver/stdio_shim.py",
})
CONTROL_PORT_SET_ALLOWLIST: frozenset[str] = frozenset()
ZLIB_DECOMPRESSOBJ_ALLOWLIST = frozenset({"core/http.py"})

_CONTROL_PORTS_TRIPLE = frozenset({8787, 8788, 8765})


def _read_lf(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


@functools.lru_cache(maxsize=1)
def _parsed_prod_files() -> tuple[tuple[str, ast.AST], ...]:
    out: list[tuple[str, ast.AST]] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        if rel.startswith("harness_bench/") or "__pycache__" in path.parts:
            continue
        out.append((rel, ast.parse(_read_lf(path), filename=rel)))
    return tuple(out)


def _find_raw_httpx_calls(
    source: str = "", filename: str = "<string>", *, tree: ast.AST | None = None
) -> list[tuple[int, str]]:
    parsed = tree if tree is not None else ast.parse(source, filename=filename)
    imported_banned: set[str] = set()
    httpx_aliases: set[str] = {"httpx", "_httpx"}
    for node in ast.walk(parsed):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "httpx":
                    httpx_aliases.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module == "httpx":
            for alias in node.names:
                if alias.name in BANNED_HTTPX_CALLS:
                    imported_banned.add(alias.asname or alias.name)
    hits: list[tuple[int, str]] = []
    for node in ast.walk(parsed):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if (
            isinstance(f, ast.Attribute)
            and isinstance(f.value, ast.Name)
            and f.value.id in httpx_aliases
            and f.attr in BANNED_HTTPX_CALLS
        ):
            hits.append((node.lineno, f"{f.value.id}.{f.attr}"))
        elif isinstance(f, ast.Name) and f.id in imported_banned:
            hits.append((node.lineno, f.id))
    return hits


def _find_urlopen_calls(
    source: str = "", filename: str = "<string>", *, tree: ast.AST | None = None
) -> list[tuple[int, str]]:
    parsed = tree if tree is not None else ast.parse(source, filename=filename)
    imported_urlopen: set[str] = set()
    for node in ast.walk(parsed):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("urllib.request"):
            for alias in node.names:
                if alias.name == "urlopen":
                    imported_urlopen.add(alias.asname or alias.name)
    hits: list[tuple[int, str]] = []
    for node in ast.walk(parsed):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if isinstance(f, ast.Attribute) and f.attr == "urlopen":
            hits.append((node.lineno, "urlopen"))
        elif isinstance(f, ast.Name) and f.id in imported_urlopen:
            hits.append((node.lineno, f.id))
    return hits


def _find_control_port_sets(
    source: str = "", filename: str = "<string>", *, tree: ast.AST | None = None
) -> list[tuple[int, list[int]]]:
    parsed = tree if tree is not None else ast.parse(source, filename=filename)
    hits: list[tuple[int, list[int]]] = []
    for node in ast.walk(parsed):
        if isinstance(node, (ast.Set, ast.Tuple, ast.List)):
            vals = {
                e.value
                for e in node.elts
                if isinstance(e, ast.Constant)
                and isinstance(e.value, int)
                and not isinstance(e.value, bool)
            }
            if len(vals & _CONTROL_PORTS_TRIPLE) >= 2:
                hits.append((node.lineno, sorted(vals)))
    return hits


def _find_zlib_decompressobj_calls(
    source: str = "", filename: str = "<string>", *, tree: ast.AST | None = None
) -> list[tuple[int, str]]:
    parsed = tree if tree is not None else ast.parse(source, filename=filename)
    imported_dec: set[str] = set()
    zlib_aliases: set[str] = {"zlib", "_zlib"}
    for node in ast.walk(parsed):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "zlib":
                    zlib_aliases.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module == "zlib":
            for alias in node.names:
                if alias.name == "decompressobj":
                    imported_dec.add(alias.asname or alias.name)
    hits: list[tuple[int, str]] = []
    for node in ast.walk(parsed):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if (
            isinstance(f, ast.Attribute)
            and isinstance(f.value, ast.Name)
            and f.value.id in zlib_aliases
            and f.attr == "decompressobj"
        ):
            hits.append((node.lineno, f"{f.value.id}.decompressobj"))
        elif isinstance(f, ast.Name) and f.id in imported_dec:
            hits.append((node.lineno, f.id))
    return hits


# --------------------------------------------------------------------------- #
# AST choke-point gates
# --------------------------------------------------------------------------- #


def test_ast_scanners_catch_synthetic_violations():
    assert _find_raw_httpx_calls("import httpx\nhttpx.get('https://example.com')\n") == [(2, "httpx.get")]
    assert _find_raw_httpx_calls("from httpx import AsyncClient\nAsyncClient()\n") == [(2, "AsyncClient")]
    assert _find_urlopen_calls("import urllib.request\nurllib.request.urlopen('http://x')\n") == [(2, "urlopen")]
    assert _find_urlopen_calls("from urllib.request import urlopen\nurlopen('http://x')\n") == [(2, "urlopen")]
    assert _find_control_port_sets("PORTS = frozenset({8787, 8788, 8765})\n") == [(1, [8765, 8787, 8788])]
    assert _find_zlib_decompressobj_calls("import zlib\nzlib.decompressobj(16 + zlib.MAX_WBITS)\n") == [(2, "zlib.decompressobj")]


def test_no_raw_httpx_calls_outside_core_http():
    files = _parsed_prod_files()
    assert len(files) > 500, "production source tree must be scanned"
    violations: list[str] = []
    for rel, tree in files:
        if rel in RAW_HTTPX_ALLOWLIST:
            continue
        for lineno, call in _find_raw_httpx_calls(filename=rel, tree=tree):
            violations.append(f"src/iron_jarvis/{rel}:{lineno}: {call}()")
    assert not violations, (
        "Route all outbound httpx calls through iron_jarvis.core.http: "
        + "; ".join(violations)
    )


def test_no_raw_urlopen_outside_allowlist():
    violations: list[str] = []
    for rel, tree in _parsed_prod_files():
        if rel in URLOPEN_ALLOWLIST:
            continue
        for lineno, call in _find_urlopen_calls(filename=rel, tree=tree):
            violations.append(f"src/iron_jarvis/{rel}:{lineno}: {call}()")
    assert not violations, (
        "Route outbound HTTP through iron_jarvis.core.http (not urllib.request.urlopen): "
        + "; ".join(violations)
    )


def test_no_duplicate_control_port_sets_outside_core_http():
    violations: list[str] = []
    for rel, tree in _parsed_prod_files():
        if rel == "core/http.py" or rel in CONTROL_PORT_SET_ALLOWLIST:
            continue
        for lineno, vals in _find_control_port_sets(filename=rel, tree=tree):
            violations.append(f"src/iron_jarvis/{rel}:{lineno}: {vals}")
    assert not violations, (
        "Use iron_jarvis.core.http.reserved_control_ports() / CONTROL_PORTS instead of "
        "hardcoding control port sets: " + "; ".join(violations)
    )


def test_no_zlib_decompressobj_outside_core_http():
    violations: list[str] = []
    for rel, tree in _parsed_prod_files():
        if rel in ZLIB_DECOMPRESSOBJ_ALLOWLIST:
            continue
        for lineno, call in _find_zlib_decompressobj_calls(filename=rel, tree=tree):
            violations.append(f"src/iron_jarvis/{rel}:{lineno}: {call}()")
    assert not violations, (
        "Use iron_jarvis.core.http.read_bounded_response / aread_bounded_response instead of "
        "writing a custom zlib HTTP decoder: " + "; ".join(violations)
    )


def test_core_http_top_level_imports_are_stdlib_only():
    tree = ast.parse(_read_lf(SRC / "core" / "http.py"), filename="core/http.py")
    eager_roots: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                eager_roots.add(alias.name.split(".")[0])
        elif isinstance(stmt, ast.ImportFrom):
            if stmt.level > 0:
                eager_roots.add("iron_jarvis")
            elif stmt.module:
                eager_roots.add(stmt.module.split(".")[0])
    non_stdlib = sorted(
        mod
        for mod in eager_roots
        if mod != "__future__" and mod not in sys.stdlib_module_names
    )
    assert non_stdlib == [], f"core/http.py must keep top-level imports stdlib-only: {non_stdlib}"


# --------------------------------------------------------------------------- #
# Unit tests: reserved_control_ports
# --------------------------------------------------------------------------- #


def test_reserved_control_ports_defaults_and_all_env_overrides(monkeypatch):
    for var in core_http.CONTROL_PORT_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    assert core_http.reserved_control_ports() == frozenset({8787, 8788, 8765})

    overrides = {
        "IRONJARVIS_PORT": "19001",
        "IRONJARVIS_DAEMON_PORT": "19002",
        "IJ_DAEMON_PORT": "19003",
        "IRONJARVIS_DASHBOARD_PORT": "19004",
        "IJ_DASHBOARD_PORT": "19005",
        "IRON_PROXY_PORT": "19006",
        "IRONJARVIS_PROXY_PORT": "19007",
    }
    for var, val in overrides.items():
        monkeypatch.setenv(var, val)
    ports = core_http.reserved_control_ports(
        extra_ports=(8789,), extra_env_vars=("IJ_PHONE_PORT",)
    )
    assert {8787, 8788, 8765, 8789, 19001, 19002, 19003, 19004, 19005, 19006, 19007} <= ports

    # Invalid / out-of-range env overrides are ignored safely.
    monkeypatch.setenv("IRONJARVIS_PORT", "99999")
    monkeypatch.setenv("IJ_DAEMON_PORT", "not-a-port")
    monkeypatch.setenv("IRON_PROXY_PORT", "0")
    cleaned = core_http.reserved_control_ports()
    assert 99999 not in cleaned
    assert 0 not in cleaned
    assert {8787, 8788, 8765} <= cleaned


# --------------------------------------------------------------------------- #
# Unit tests: non-canonical & lenient IPv4
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "host,expected_ip",
    [
        ("2130706433", "127.0.0.1"),
        ("0x7f000001", "127.0.0.1"),
        ("0x7f.0.0.1", "127.0.0.1"),
        ("0177.0.0.1", "127.0.0.1"),
        ("127.1", "127.0.0.1"),
        ("2852039166", "169.254.169.254"),
        ("0xa9fea9fe", "169.254.169.254"),
        ("0251.0376.0251.0376", "169.254.169.254"),
        ("169.254.43518", "169.254.169.254"),
        ("10.1", "10.0.0.1"),
        ("192.168.1", "192.168.0.1"),
        ("0", "0.0.0.0"),
    ],
)
def test_noncanonical_and_lenient_ipv4(host, expected_ip):
    assert core_http.is_noncanonical_ipv4(host) is True
    assert core_http.parse_lenient_ipv4(host) == ipaddress.IPv4Address(expected_ip)


def test_canonical_ipv4_and_hostnames_not_noncanonical():
    for canonical in ("127.0.0.1", "0.0.0.0", "192.168.1.20", "93.184.216.34"):
        assert core_http.is_noncanonical_ipv4(canonical) is False
        assert core_http.parse_lenient_ipv4(canonical) == ipaddress.IPv4Address(canonical)
    for normal_host in ("example.com", "api.123.example.com", "::1", ""):
        assert core_http.is_noncanonical_ipv4(normal_host) is False
        assert core_http.parse_lenient_ipv4(normal_host) is None
    # Invalid octal digit 8: rejected as non-canonical and fails lenient parse.
    assert core_http.is_noncanonical_ipv4("08.0.0.1") is True
    assert core_http.parse_lenient_ipv4("08.0.0.1") is None


# --------------------------------------------------------------------------- #
# Unit tests: ip_candidates & IP classifiers (NAT64, SIIT, 6to4, Teredo, etc.)
# --------------------------------------------------------------------------- #


def test_ip_candidates_extracts_all_transition_embeddings():
    cases = [
        ("::ffff:169.254.169.254", "169.254.169.254"),
        ("2002:a9fe:a9fe::1", "169.254.169.254"),
        ("::169.254.169.254", "169.254.169.254"),
        ("::ffff:0:169.254.169.254", "169.254.169.254"),
        ("64:ff9b::169.254.169.254", "169.254.169.254"),
        ("64:ff9b:1::10.0.0.1", "10.0.0.1"),
    ]
    for raw_v6, expected_v4 in cases:
        cands = core_http.ip_candidates(ipaddress.IPv6Address(raw_v6))
        assert ipaddress.IPv4Address(expected_v4) in cands, (raw_v6, cands)

    # Teredo embeds both server and client IPv4.
    teredo_ip = ipaddress.IPv6Address("2001:0000:4136:e378:8000:63bf:3fff:fdd2")
    teredo_cands = core_http.ip_candidates(teredo_ip)
    assert teredo_ip.teredo is not None
    assert teredo_ip.teredo[0] in teredo_cands
    assert teredo_ip.teredo[1] in teredo_cands

    # ::1 and :: must NOT extract 0.0.0.1 / 0.0.0.0 via ::/96.
    assert core_http.ip_candidates(ipaddress.IPv6Address("::1")) == [ipaddress.IPv6Address("::1")]
    assert core_http.ip_candidates(ipaddress.IPv6Address("::")) == [ipaddress.IPv6Address("::")]

    # 6to4 wrapping a public IPv4 exposes that public candidate for Local-only checks.
    sixtofour_pub = core_http.ip_candidates(ipaddress.IPv6Address("2002:5db8:d822::1"))
    assert ipaddress.IPv4Address("93.184.216.34") in sixtofour_pub
    assert core_http.is_private_or_reserved_ip(ipaddress.IPv4Address("93.184.216.34")) is False


def test_ip_classifiers():
    always_blocked = [
        "169.254.169.254",
        "169.254.170.2",
        "100.100.100.200",
        "fd00:ec2::254",
        "fe80::1",
        "0.0.0.0",
        "0.1.2.3",
        "::",
        "224.0.0.1",
        "240.0.0.1",
        "::ffff:169.254.169.254",
        "::ffff:0:169.254.169.254",
        "64:ff9b::169.254.169.254",
        "64:ff9b:1::93.184.216.34",
        "64:ff9b:1::10.0.0.1",
        "2002:a9fe:a9fe::1",
        "::169.254.169.254",
    ]
    for addr in always_blocked:
        ip = ipaddress.ip_address(addr)
        assert core_http.is_always_blocked_ip(ip) is True, addr
        assert core_http.is_private_or_reserved_ip(ip) is True, addr

    allowed_private = [
        "127.0.0.1",
        "::1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.20",
        "100.64.0.5",
        "fd12::1",
        "::ffff:192.168.1.20",
    ]
    for addr in allowed_private:
        ip = ipaddress.ip_address(addr)
        assert core_http.is_always_blocked_ip(ip) is False, addr
        assert core_http.is_private_or_reserved_ip(ip) is True, addr

    for pub in ("93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"):
        ip = ipaddress.ip_address(pub)
        assert core_http.is_always_blocked_ip(ip) is False, pub
        assert core_http.is_private_or_reserved_ip(ip) is False, pub

    for lb in (
        "127.0.0.1",
        "::1",
        "::ffff:127.0.0.1",
        "::ffff:0:127.0.0.1",
        "64:ff9b::127.0.0.1",
        "2002:7f00:0001::1",
        "::127.0.0.1",
    ):
        assert core_http.is_loopback_ip(ipaddress.ip_address(lb)) is True, lb
    assert core_http.is_loopback_ip(ipaddress.ip_address("10.0.0.1")) is False


# --------------------------------------------------------------------------- #
# Unit tests: dns_guard_active & validate_outbound_url
# --------------------------------------------------------------------------- #


def _fake_gai(ips: list[str]):
    def _gai(host, port, *a, **kw):
        out = []
        for ip in ips:
            fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
            out.append((fam, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port or 0)))
        return out

    return _gai


def test_dns_guard_detection(monkeypatch):
    def _custom_stub(*a, **kw):
        return []

    _custom_stub.__module__ = "tests.custom_dns_stub"
    monkeypatch.setattr(socket, "getaddrinfo", _custom_stub)
    assert core_http.dns_guard_active() is False
    assert core_http.dns_is_custom_stub() is True

    def _no_net_stub(*a, **kw):
        raise OSError("blocked")

    _no_net_stub.__module__ = "tests._fakes.no_network"
    monkeypatch.setattr(socket, "getaddrinfo", _no_net_stub)
    assert core_http.dns_guard_active() is True
    assert core_http.dns_is_custom_stub() is False


def test_validate_outbound_url_policies_control_ports_and_dns(monkeypatch):
    # Literal IP under allow_private makes ZERO getaddrinfo calls.
    def _boom(*a, **kw):
        raise AssertionError("getaddrinfo must not run on literal IP")

    monkeypatch.setattr(socket, "getaddrinfo", _boom)
    assert core_http.validate_outbound_url(
        "http://127.0.0.1:11434/", policy="allow_private"
    ) == ["127.0.0.1"]
    assert core_http.validate_outbound_url(
        "http://192.168.1.20:8000/", policy="allow_private"
    ) == ["192.168.1.20"]
    assert core_http.validate_outbound_url(
        "http://127.0.0.1:11434/", policy="loopback_ok"
    ) == ["127.0.0.1"]
    # loopback_ok still blocks RFC1918 private LAN.
    with pytest.raises(ValueError, match="non-public"):
        core_http.validate_outbound_url("http://192.168.1.20:8000/", policy="loopback_ok")

    # Control ports blocked on loopback under every policy when block_control_ports=True.
    monkeypatch.setenv("IRONJARVIS_PROXY_PORT", "18765")
    for bad_cp in (
        "http://127.0.0.1:8787/",
        "http://[::1]:8788/",
        "http://localhost:8765/",
        "http://127.0.0.1:18765/",
    ):
        with pytest.raises(ValueError, match="reserved local control port"):
            core_http.validate_outbound_url(bad_cp, policy="allow_private", block_control_ports=True)

    # Always-blocked targets rejected even under allow_private & block_control_ports=False.
    for always_bad in (
        "http://169.254.169.254/latest/meta-data",
        "http://[64:ff9b::169.254.169.254]/",
        "http://[64:ff9b:1::10.0.0.1]/",
        "http://[::ffff:0:169.254.169.254]/",
        "http://[2001:0:a9fe:a9fe:0:0:f7f7:f7f7]/",
        "http://0x7f000001/",
        "http://2130706433/",
        "http://metadata.google.internal/",
        "http://169-254-169-254.ipv6-literal.net/",
    ):
        with pytest.raises(ValueError, match="non-public"):
            core_http.validate_outbound_url(
                always_bad, policy="allow_private", block_control_ports=False
            )

    # Leading/trailing CR/LF control characters must be rejected BEFORE stripping.
    for crlf_url in (
        "http://127.0.0.1:9999/v1/models\r\n",
        "\r\nhttp://127.0.0.1:9999/v1/models",
        "http://127.0.0.1:9999/v1/models\nX-Injected: 1",
    ):
        with pytest.raises(ValueError, match="invalid characters"):
            core_http.validate_outbound_url(crlf_url, policy="allow_private")

    # DNS resolution: public allowed, rebind to private/IMDS/control-port blocked.
    monkeypatch.setattr(socket, "getaddrinfo", _fake_gai(["93.184.216.34"]))
    assert core_http.validate_outbound_url("https://example.com/ok", policy="public") == [
        "93.184.216.34"
    ]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_gai(["10.0.0.5"]))
    with pytest.raises(ValueError, match="non-public"):
        core_http.validate_outbound_url("https://rebind.example/x", policy="public")

    monkeypatch.setattr(socket, "getaddrinfo", _fake_gai(["127.0.0.1"]))
    with pytest.raises(ValueError, match="reserved local control port"):
        core_http.validate_outbound_url("http://rebind.example:8787/", policy="allow_private")

    # DNS failure fails closed under public, stays open under allow_private.
    def _nx(*a, **kw):
        raise socket.gaierror("NXDOMAIN")

    monkeypatch.setattr(socket, "getaddrinfo", _nx)
    with pytest.raises(ValueError, match="could not be resolved"):
        core_http.validate_outbound_url("https://nx.example/x", policy="public")
    assert core_http.validate_outbound_url("http://lan-box/x", policy="allow_private") == []

    # Non-gaierror OSError from OS/custom DNS stub maps to ValueError (public) or []
    # (allow_private), while pytest's no_network guard (NetworkRefused) still propagates.
    def _transient_oserr(*a, **kw):
        raise OSError("transient dns failure")

    _transient_oserr.__module__ = "tests.custom_dns_stub"
    monkeypatch.setattr(socket, "getaddrinfo", _transient_oserr)
    with pytest.raises(ValueError, match="could not be resolved"):
        core_http.validate_outbound_url("https://flaky.example/x", policy="public")
    assert core_http.validate_outbound_url("http://lan-box/x", policy="allow_private") == []

    class _FakeNetworkRefused(OSError):
        pass

    def _no_net_refuse(*a, **kw):
        raise _FakeNetworkRefused("blocked by test guard")

    _no_net_refuse.__module__ = "tests._fakes.no_network"
    monkeypatch.setattr(socket, "getaddrinfo", _no_net_refuse)
    with pytest.raises(_FakeNetworkRefused):
        core_http.validate_outbound_url(
            "https://example.com/x", policy="public", respect_dns_guard=False
        )


# --------------------------------------------------------------------------- #
# Unit tests: read_bounded_response & aread_bounded_response
# --------------------------------------------------------------------------- #


class _SyncStreamResp:
    def __init__(
        self,
        chunks: list[bytes],
        *,
        headers: dict[str, str] | None = None,
        status_code: int = 200,
    ) -> None:
        self.status_code = status_code
        self.headers = httpx.Headers(headers or {})
        self.request = httpx.Request("GET", "https://example.com/data")
        self.is_stream_consumed = False
        self._chunks = chunks

    def iter_raw(self, chunk_size: int = 65_536):
        for c in self._chunks:
            yield c


class _AsyncStreamResp:
    def __init__(
        self,
        chunks: list[bytes],
        *,
        headers: dict[str, str] | None = None,
        status_code: int = 200,
    ) -> None:
        self.status_code = status_code
        self.headers = httpx.Headers(headers or {})
        self.request = httpx.Request("GET", "https://example.com/data")
        self.is_stream_consumed = False
        self._chunks = chunks

    async def aiter_raw(self, chunk_size: int = 65_536):
        for c in self._chunks:
            yield c


def test_read_bounded_response_sync_gzip_deflate_bomb_stacked_mock_and_deadline():
    # Plain identity body
    plain = _SyncStreamResp([b"hel", b"lo"])
    out = core_http.read_bounded_response(plain, 10)
    assert out.content == b"hello"

    # Content-Length overflow rejected up front
    cl_bad = _SyncStreamResp([b"x"], headers={"Content-Length": "999"})
    with pytest.raises(httpx.ReadError, match="exceeded"):
        core_http.read_bounded_response(cl_bad, 100)

    # Valid gzip & multi-member gzip decoded and Content-Encoding stripped
    gz_payload = gzip.compress(b"part1-") + gzip.compress(b"part2")
    gz_resp = _SyncStreamResp([gz_payload[:10], gz_payload[10:]], headers={"Content-Encoding": "gzip"})
    gz_out = core_http.read_bounded_response(gz_resp, 100)
    assert gz_out.content == b"part1-part2"
    assert "content-encoding" not in gz_out.headers

    # Raw deflate (-MAX_WBITS) fallback
    raw_co = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    raw_deflate = raw_co.compress(b"raw-deflate-ok") + raw_co.flush()
    def_resp = _SyncStreamResp([raw_deflate], headers={"Content-Encoding": "deflate"})
    assert core_http.read_bounded_response(def_resp, 100).content == b"raw-deflate-ok"

    # Gzip decompression bomb: 20 MiB compressed to ~20 KiB must fail at 4 KiB cap with bounded RAM
    bomb = gzip.compress(b"A" * (20 * 1024 * 1024), compresslevel=9)
    assert len(bomb) < 64 * 1024
    bomb_resp = _SyncStreamResp(
        [bomb[i : i + 4096] for i in range(0, len(bomb), 4096)],
        headers={"Content-Encoding": "gzip"},
    )
    tracemalloc.start()
    try:
        with pytest.raises(httpx.ReadError, match="exceeded"):
            core_http.read_bounded_response(bomb_resp, 4096)
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 4 * 1024 * 1024, f"gzip bomb inflated RAM to {peak} bytes"

    # Stacked / unsupported Content-Encoding refused before decoding
    for bad_enc in ("gzip, gzip", "br", "zstd"):
        stacked = _SyncStreamResp([b"abc"], headers={"Content-Encoding": bad_enc})
        with pytest.raises(httpx.ReadError, match="unsupported or stacked"):
            core_http.read_bounded_response(stacked, 100)

    # MockTransport is_stream_consumed compatibility (plain + gzip)
    def _handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/gz":
            return httpx.Response(
                200, content=gzip.compress(b"mock-gz"), headers={"Content-Encoding": "gzip"}
            )
        return httpx.Response(200, content=b"mock-plain")

    with core_http.client(transport=httpx.MockTransport(_handler)) as c:
        with c.stream("GET", "https://example.com/plain") as r:
            assert core_http.read_bounded_response(r, 100).content == b"mock-plain"
        with c.stream("GET", "https://example.com/gz") as r:
            assert core_http.read_bounded_response(r, 100).content == b"mock-gz"

    # Deadline check
    expired = _SyncStreamResp([b"abc"])
    with pytest.raises(httpx.ReadTimeout, match="too slow"):
        core_http.read_bounded_response(
            expired, 100, deadline=time.monotonic() - 1.0, timeout_message="too slow"
        )

    # Truncate mode caps without raising, including exact-boundary 2-chunk detection
    trunc_resp = _SyncStreamResp([b"abcdef", b"ghijkl"])
    trunc_out = core_http.read_bounded_response(trunc_resp, 8, truncate=True)
    assert trunc_out.content == b"abcdefgh"
    assert trunc_out._ij_truncated is True

    exact_eof = _SyncStreamResp([b"0123456789"])
    body, dec, trunc = core_http.read_bounded_bytes(exact_eof, 10, truncate=True)
    assert (body, dec, trunc) == (b"0123456789", False, False)

    exact_plus_more = _SyncStreamResp([b"0123456789", b"more"])
    body, dec, trunc = core_http.read_bounded_bytes(exact_plus_more, 10, truncate=True)
    assert (body, dec, trunc) == (b"0123456789", False, True)

    # stop_at_limit=True stops right at max_bytes without pulling another chunk
    pulled = 0

    class _CountingStream(_SyncStreamResp):
        def iter_raw(self, chunk_size: int = 65_536):
            nonlocal pulled
            for c in self._chunks:
                pulled += len(c)
                yield c

    body, dec, _ = core_http.read_bounded_bytes(
        _CountingStream([b"0123456789", b"never-pulled"]), 10, truncate=True, stop_at_limit=True
    )
    assert body == b"0123456789" and dec is False and pulled == 10

    # Compressed truncate=True: small gzip, OpenAI error payload, incompressible 100B,
    # exact-boundary single vs multi-member gzip, and endless zero-output wire cap.
    small_gz = gzip.compress(b"hello")
    body, dec, trunc = core_http.read_bounded_bytes(
        _SyncStreamResp([small_gz[:10], small_gz[10:]], headers={"Content-Encoding": "gzip"}),
        10,
        truncate=True,
    )
    assert (body, dec, trunc) == (b"hello", True, False)

    err_json = b'{"error":"boom"}'
    err_gz = gzip.compress(err_json)
    body, dec, trunc = core_http.read_bounded_bytes(
        _SyncStreamResp([err_gz[:16], err_gz[16:]], headers={"Content-Encoding": "gzip"}),
        16,
        truncate=True,
    )
    assert (body, dec, trunc) == (err_json, True, False)

    incomp = bytes((i * 73 + 19) % 256 for i in range(100))
    incomp_gz = gzip.compress(incomp)
    assert len(incomp_gz) > 100
    body, dec, trunc = core_http.read_bounded_bytes(
        _SyncStreamResp([incomp_gz[:100], incomp_gz[100:]], headers={"Content-Encoding": "gzip"}),
        100,
        truncate=True,
    )
    assert (body, dec, trunc) == (incomp, True, False)

    exact_gz = gzip.compress(b"0123456789")
    body, dec, trunc = core_http.read_bounded_bytes(
        _SyncStreamResp([exact_gz[:16], exact_gz[16:]], headers={"Content-Encoding": "gzip"}),
        10,
        truncate=True,
    )
    assert (body, dec, trunc) == (b"0123456789", True, False)

    two_member_gz = gzip.compress(b"0123456789") + gzip.compress(b"more")
    body, dec, trunc = core_http.read_bounded_bytes(
        _SyncStreamResp(
            [two_member_gz[: len(exact_gz)], two_member_gz[len(exact_gz) :]],
            headers={"Content-Encoding": "gzip"},
        ),
        10,
        truncate=True,
    )
    assert (body, dec, trunc) == (b"0123456789", True, True)

    # Zero-output gzip FCOMMENT padding past wire_cap stops and reports truncated=True.
    padded_hdr = b"\x1f\x8b\x08\x10\x00\x00\x00\x00\x00\xff" + (b"x" * 600)
    body, dec, trunc = core_http.read_bounded_bytes(
        _SyncStreamResp([padded_hdr[:300], padded_hdr[300:]], headers={"Content-Encoding": "gzip"}),
        16,
        truncate=True,
    )
    assert body == b"" and dec is True and trunc is True


async def test_aread_bounded_response_async_gzip_bomb_and_stacked():
    bomb = gzip.compress(b"B" * (512 * 1024))
    assert len(bomb) < 2048
    bomb_resp = _AsyncStreamResp([bomb], headers={"Content-Encoding": "gzip"})
    with pytest.raises(httpx.ReadError, match="exceeded"):
        await core_http.aread_bounded_response(bomb_resp, 1024)

    # Truncate mode on gzip bomb returns exact capped bytes without raising
    bomb_trunc = _AsyncStreamResp([bomb], headers={"Content-Encoding": "gzip"})
    trunc_out = await core_http.aread_bounded_response(bomb_trunc, 64, truncate=True)
    assert trunc_out.content == b"B" * 64
    assert trunc_out._ij_truncated is True

    # Stacked encoding rejected
    stacked = _AsyncStreamResp([b"x"], headers={"Content-Encoding": "gzip, deflate"})
    with pytest.raises(httpx.ReadError, match="unsupported or stacked"):
        await core_http.aread_bounded_response(stacked, 100)

    # Valid gzip async response
    ok_gz = _AsyncStreamResp(
        [gzip.compress(b"async-gzip-ok")], headers={"Content-Encoding": "gzip"}
    )
    res = await core_http.aread_bounded_response(ok_gz, 100)
    assert res.content == b"async-gzip-ok"
    assert "content-encoding" not in res.headers

    # httpx.Response built without request= (its .request property raises RuntimeError)
    class _UnattachedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield gzip.compress(b"no-req-attached")

    unattached = httpx.Response(500, headers={"Content-Encoding": "gzip"}, stream=_UnattachedStream())
    data, decoded, trunc = await core_http.aread_bounded_bytes(unattached, 100, truncate=True)
    assert data == b"no-req-attached" and decoded is True and trunc is False


# --------------------------------------------------------------------------- #
# Unit tests: dynamic httpx lookup & test-double kwarg fallback
# --------------------------------------------------------------------------- #


def test_dynamic_httpx_factories_and_double_fallback(monkeypatch):
    seen: list[tuple[str, dict[str, Any]]] = []

    class _MinimalClient:
        def __init__(self, *, timeout=None):
            seen.append(("Client", {"timeout": timeout}))

    def _minimal_post(url: str, *, json=None, timeout=None):
        seen.append(("post", {"url": url, "json": json, "timeout": timeout}))
        return types.SimpleNamespace(status_code=200)

    def _minimal_request(method: str, url: str, *, timeout=None):
        seen.append(("request", {"method": method, "url": url, "timeout": timeout}))
        return types.SimpleNamespace(status_code=200)

    monkeypatch.setattr(httpx, "Client", _MinimalClient)
    monkeypatch.setattr(httpx, "post", _minimal_post)
    monkeypatch.setattr(httpx, "request", _minimal_request)

    assert isinstance(core_http.client(timeout=5.0, follow_redirects=False, trust_env=False), _MinimalClient)
    assert core_http.post("https://example.com/a", json={"x": 1}, timeout=3.0).status_code == 200
    assert core_http.request("GET", "https://example.com/b", timeout=2.0).status_code == 200
    assert seen == [
        ("Client", {"timeout": 5.0}),
        ("post", {"url": "https://example.com/a", "json": {"x": 1}, "timeout": 3.0}),
        ("request", {"method": "GET", "url": "https://example.com/b", "timeout": 2.0}),
    ]

    # A **kw test double raising TypeError internally must be called ONCE and never
    # retried with verify/trust_env stripped.
    var_kw_calls: list[dict[str, Any]] = []

    class _VarKwBugClient:
        def __init__(self, **kw: Any) -> None:
            var_kw_calls.append(dict(kw))
            raise TypeError("internal bug")

    monkeypatch.setattr(httpx, "Client", _VarKwBugClient)
    with pytest.raises(TypeError, match="internal bug"):
        core_http.client(timeout=5.0, trust_env=False)
    assert len(var_kw_calls) == 1
    assert var_kw_calls[0]["trust_env"] is False
    assert "verify" in var_kw_calls[0]

    # A **kw forwarding wrapper (like Starlette TestClient.request in tests) that
    # rejects injected verify/trust_env strips ONLY those rejected kwargs while
    # preserving follow_redirects and other caller kwargs.
    fwd_seen: list[dict[str, Any]] = []

    def _inner_tc_request(method: str, url: str, *, headers=None, follow_redirects=False):
        fwd_seen.append({"method": method, "url": url, "headers": headers, "follow_redirects": follow_redirects})
        return types.SimpleNamespace(status_code=200)

    def _forwarding_request(method: str, url: str, **kw: Any):
        return _inner_tc_request(method, url, **kw)

    monkeypatch.setattr(httpx, "request", _forwarding_request)
    assert core_http.request(
        "GET",
        "http://127.0.0.1:8787/sessions",
        headers={"X-Test": "1"},
        follow_redirects=False,
        trust_env=False,
    ).status_code == 200
    assert fwd_seen == [
        {"method": "GET", "url": "http://127.0.0.1:8787/sessions", "headers": {"X-Test": "1"}, "follow_redirects": False}
    ]
