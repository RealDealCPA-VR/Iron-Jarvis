"""Standalone DaemonClient-backed extensibility CLI subcommands (P1-16).

Provides Typer sub-apps for ``plugins``, ``mcp``, ``custom-tools``, and
``tokens``, all backed by :class:`~iron_jarvis.daemon.client.DaemonClient`
(which auto-discovers :func:`~iron_jarvis.daemon.client.daemon_token` for
loopback URLs while refusing to leak ``token.txt`` to remote hosts) and
supporting ``--json`` machine-readable output.

Stage 2 mounts these groups into ``daemon/cli.py`` via
:func:`register_ext_commands`.
"""

from __future__ import annotations

import json
import sys
from typing import Any
from urllib.parse import quote, urlencode

import httpx
import typer
from rich.console import Console
from rich.table import Table

from .client import DaemonClient, DaemonError

DEFAULT_DAEMON_URL = "http://127.0.0.1:8787"

console = Console()
err_console = Console(stderr=True)

plugins_app = typer.Typer(help="Inspect, scaffold, list, and manage plug-ins.")
mcp_app = typer.Typer(help="List, test, reload, and manage MCP extension servers.")
custom_tools_app = typer.Typer(help="List, reload, create starter, and test custom script tools.")
tokens_app = typer.Typer(help="Create, list, rotate, and revoke local external MCP API tokens.")


def _client(url: str, token: str | None) -> DaemonClient:
    """Build a DaemonClient that auto-discovers ``daemon_token()`` on loopback."""
    return DaemonClient(base_url=url, token=token)


def _request(
    url: str,
    token: str | None,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 30.0,
    as_json: bool = False,
) -> dict[str, Any]:
    if params:
        clean = {k: v for k, v in params.items() if v is not None and v != ""}
        if clean:
            path = f"{path}?{urlencode(clean)}"
    cli = _client(url, token)
    try:
        return cli._call(method, path, timeout=timeout, json=payload)
    except DaemonError as exc:
        if as_json:
            typer.echo(json.dumps({"ok": False, "status_code": exc.status_code, "detail": exc.detail}))
        else:
            err_console.print(f"[red]Error ({exc.status_code}):[/red] {exc.detail}")
        raise typer.Exit(code=1) from exc
    except httpx.HTTPError as exc:
        msg = f"Could not reach daemon at {url}: {exc}"
        if as_json:
            typer.echo(json.dumps({"ok": False, "detail": msg}))
        else:
            err_console.print(f"[red]Connection error:[/red] {msg}")
        raise typer.Exit(code=1) from exc


def _emit_json(data: Any) -> None:
    typer.echo(json.dumps(data, indent=2, ensure_ascii=False, default=str))


# --------------------------------------------------------------------------- #
# plugins
# --------------------------------------------------------------------------- #
@plugins_app.command("list")
def plugins_list(
    project: str | None = typer.Option(None, "--project", help="Filter plug-in scope for a project id or folder."),
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token (auto-discovered on loopback)."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """List installed plug-ins and connected extensions."""
    data = _request(url, token, "GET", "/plugins", params={"project": project}, as_json=as_json)
    if as_json:
        _emit_json(data)
        return
    kits = list(data.get("kits") or [])
    items = list(data.get("plugins") or data.get("items") or [])
    if not kits and not items:
        console.print("No plug-ins or extensions installed.")
        return
    table = Table(title="Extensions")
    table.add_column("ID")
    table.add_column("Kind")
    table.add_column("Name")
    table.add_column("Enabled")
    for k in kits:
        table.add_row(str(k.get("id") or ""), "kit", str(k.get("name") or ""), "yes" if k.get("enabled") else "no")
    for it in items:
        is_on = it.get("on", it.get("enabled", True))
        if is_on is None:
            is_on = it.get("enabled", True)
        table.add_row(
            str(it.get("id") or ""),
            str(it.get("kind") or ""),
            str(it.get("name") or ""),
            "yes" if is_on else "no",
        )
    console.print(table)


@plugins_app.command("inspect")
def plugins_inspect(
    target: str = typer.Argument(..., help="Local file/folder, app name, or repository URL to inspect."),
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """Inspect a candidate plug-in target read-only without running code."""
    data = _request(url, token, "POST", "/plugins/inspect", payload={"target": target}, as_json=as_json)
    if as_json:
        _emit_json(data)
        return
    console.print(f"[bold]{data.get('name') or target}[/bold] ({data.get('detected_kind')})")
    console.print(str(data.get("what_it_is") or ""))
    console.print(f"Supported: {'yes' if data.get('supported') else 'no'}")
    if data.get("refusal_reason"):
        console.print(f"[yellow]Refusal:[/yellow] {data['refusal_reason']}")
    for w in data.get("warnings") or []:
        console.print(f"[yellow]Warning:[/yellow] {w}")


@plugins_app.command("scaffold")
def plugins_scaffold(
    folder: str = typer.Argument(..., help="Local project folder to introspect."),
    name: str = typer.Option("", "--name", help="Optional display name override."),
    write: bool = typer.Option(False, "--write", help="Write plugin.json into the folder."),
    overwrite: bool = typer.Option(False, "--overwrite", help="Overwrite an existing plugin.json."),
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """Preview (or write) a contract-valid plugin.json for a local project folder."""
    data = _request(
        url,
        token,
        "POST",
        "/plugins/scaffold",
        payload={"folder": folder, "name": name, "write": write, "overwrite": overwrite},
        as_json=as_json,
    )
    if as_json:
        _emit_json(data)
        return
    console.print(str(data.get("summary") or ""))
    units = list(data.get("units") or (data.get("manifest") or {}).get("units") or [])
    console.print(f"Units ({len(units)}): " + ", ".join(f"{u.get('kind')}:{u.get('name')}" for u in units))
    if data.get("written"):
        console.print(f"[green]Wrote:[/green] {data.get('manifest_path')}")


@plugins_app.command("add")
def plugins_add(
    target: str = typer.Argument(..., help="Target file, folder, or app name to add."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Approve and install immediately."),
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """Install a plug-in target (pass --yes to approve)."""
    data = _request(
        url,
        token,
        "POST",
        "/plugins/add",
        payload={"target": target, "approved": yes},
        timeout=60.0,
        as_json=as_json,
    )
    if as_json:
        _emit_json(data)
        return
    if data.get("needs_approval"):
        console.print("Approval required. Re-run with --yes after reviewing `plugins inspect`.")
        return
    console.print(f"[green]Added:[/green] {data.get('name') or data.get('id')} ({data.get('kind')})")


@plugins_app.command("remove")
def plugins_remove(
    kit_id: str = typer.Argument(..., help="Installed kit id to remove."),
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """Remove an installed plug-in kit (moves to reversible trash)."""
    data = _request(
        url,
        token,
        "POST",
        f"/plugins/{quote(kit_id, safe='')}/remove",
        as_json=as_json,
    )
    if as_json:
        _emit_json(data)
        return
    console.print(f"Removed '{kit_id}'. Undo id: {data.get('undo_id')}")


@plugins_app.command("passthrough-preview")
def plugins_passthrough_preview(
    folder: str = typer.Option("", "--folder", help="Optional session folder for scope evaluation."),
    project: str | None = typer.Option(None, "--project", help="Optional project id."),
    local_only: bool = typer.Option(False, "--local-only", help="Simulate Local only mode."),
    harness: str = typer.Option("", "--harness", help="Optional coding tool harness (e.g. codex, claude-code)."),
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """Preview which MCP servers pass through to Build > Code vs are skipped."""
    data = _request(
        url,
        token,
        "GET",
        "/plugins/passthrough-preview",
        params={
            "folder": folder,
            "project": project,
            "local_only": "true" if local_only else "false",
            "harness": harness,
        },
        as_json=as_json,
    )
    if as_json:
        _emit_json(data)
        return
    console.print(f"Pass-through enabled: {'yes' if data.get('enabled') else 'no'}")
    for srv in data.get("included") or []:
        console.print(f"  [green]+[/green] {srv.get('name')} ({srv.get('type')})")
    for sk in data.get("skipped") or []:
        console.print(f"  [yellow]-[/yellow] {sk.get('name')}: {sk.get('reason')}")


# --------------------------------------------------------------------------- #
# mcp
# --------------------------------------------------------------------------- #
@mcp_app.command("list")
def mcp_list(
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """List configured MCP extension servers and their live status."""
    data = _request(url, token, "GET", "/mcp/servers", as_json=as_json)
    if as_json:
        _emit_json(data)
        return
    servers = list(data.get("servers") or [])
    if not servers:
        console.print("No MCP servers configured.")
        return
    table = Table(title="MCP Servers")
    table.add_column("Name")
    table.add_column("Transport")
    table.add_column("State")
    table.add_column("Tools")
    for s in servers:
        table.add_row(
            str(s.get("name") or ""),
            str(s.get("transport") or "stdio"),
            str(s.get("state") or ("enabled" if s.get("enabled", True) else "disabled")),
            str(s.get("tools_loaded", "")),
        )
    console.print(table)


@mcp_app.command("test")
def mcp_test(
    name: str = typer.Argument(..., help="Configured MCP server name."),
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """Probe a configured MCP server without modifying its live registration."""
    data = _request(
        url,
        token,
        "POST",
        f"/mcp/servers/{quote(name, safe='')}/test",
        timeout=60.0,
        as_json=as_json,
    )
    if as_json:
        _emit_json(data)
        if not data.get("ok"):
            raise typer.Exit(code=1)
        return
    ok = data.get("ok")
    tool_count = data.get("count", data.get("tools_count", len(data.get("tools") or [])))
    console.print(f"{name}: {'OK' if ok else 'FAILED'} ({tool_count} tools)")
    if data.get("reason") or data.get("error"):
        console.print(f"Reason: {data.get('reason') or data.get('error')}")
    if not ok:
        raise typer.Exit(code=1)


@mcp_app.command("reload")
def mcp_reload(
    name: str = typer.Argument(..., help="Configured MCP server name to reload."),
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """Reload one configured MCP server."""
    data = _request(
        url,
        token,
        "POST",
        f"/mcp/servers/{quote(name, safe='')}/reload",
        params={"detail": "1"},
        timeout=60.0,
        as_json=as_json,
    )
    if as_json:
        _emit_json(data)
        if not data.get("ok"):
            raise typer.Exit(code=1)
        return
    ok = bool(data.get("ok"))
    tools_loaded = int(data.get("tools_loaded") or 0)
    if ok:
        console.print(f"Reloaded '{name}' ({tools_loaded} tool(s) loaded).")
        return
    err_console.print(f"Reload failed for '{name}' ({tools_loaded} tool(s) loaded).")
    sign_in = data.get("sign_in")
    if isinstance(sign_in, dict) and sign_in.get("needed"):
        company = str(sign_in.get("company") or name)
        err_console.print(f"Sign-in needed: sign in with {company} to finish connecting '{name}'.")
    reason = str(data.get("reason") or "").strip()
    fix = str(data.get("fix") or "").strip()
    last_error = str(data.get("last_error") or "").strip()
    if reason:
        err_console.print(f"Reason: {reason}")
    if fix:
        err_console.print(f"Fix: {fix}")
    if last_error and last_error != reason:
        err_console.print(f"Error: {last_error}")
    raise typer.Exit(code=1)


@mcp_app.command("remove")
def mcp_remove(
    name: str = typer.Argument(..., help="Configured MCP server name to remove."),
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """Remove a configured MCP server and clean up its vault keys."""
    data = _request(
        url,
        token,
        "DELETE",
        f"/mcp/servers/{quote(name, safe='')}",
        as_json=as_json,
    )
    if as_json:
        _emit_json(data)
        return
    console.print(f"Removed MCP server '{name}'.")


# --------------------------------------------------------------------------- #
# custom-tools
# --------------------------------------------------------------------------- #
@custom_tools_app.command("list")
def custom_tools_list(
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """List discovered drop-in custom script tools."""
    data = _request(url, token, "GET", "/plugins/custom-tools", as_json=as_json)
    if as_json:
        _emit_json(data)
        return
    console.print(f"Folder: {data.get('directory')}")
    tools = list(data.get("tools") or [])
    if not tools:
        console.print("No custom script tools found.")
        return
    table = Table(title="Custom Script Tools")
    table.add_column("Name")
    table.add_column("File")
    table.add_column("Runtime")
    table.add_column("Risk")
    table.add_column("Registered")
    for t in tools:
        table.add_row(
            str(t.get("name") or ""),
            str(t.get("script_file") or ""),
            str(t.get("runtime") or ""),
            str(t.get("risk_class") or ""),
            "yes" if t.get("registered") else "no",
        )
    console.print(table)


@custom_tools_app.command("reload")
def custom_tools_reload(
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """Hot-reload scripts in custom-tools/."""
    data = _request(url, token, "POST", "/plugins/custom-tools/reload", as_json=as_json)
    if as_json:
        _emit_json(data)
        return
    console.print(
        f"Custom tools reloaded (total: {data.get('total', 0)}, "
        f"+{len(data.get('registered') or [])}, ~{len(data.get('updated') or [])}, "
        f"-{len(data.get('removed') or [])})."
    )


@custom_tools_app.command("starter")
def custom_tools_starter(
    name: str = typer.Option("", "--name", help="Optional script/tool name (default: hello_tool)."),
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """Create a safe starter @jarvis_tool script in custom-tools/ and reload."""
    data = _request(
        url,
        token,
        "POST",
        "/plugins/custom-tools/starter",
        payload={"name": name},
        as_json=as_json,
    )
    if as_json:
        _emit_json(data)
        return
    console.print(f"[green]Created:[/green] {data.get('path')} (tool: {data.get('tool_name')})")


@custom_tools_app.command("test")
def custom_tools_test(
    name: str = typer.Argument(..., help="Registered custom script tool name."),
    args_json: str = typer.Option("{}", "--args", help="JSON object of tool arguments."),
    workspace: str = typer.Option("", "--workspace", help="Optional workspace folder path."),
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """Test-invoke a custom script tool through ToolRegistry gating."""
    try:
        parsed_args = json.loads(args_json)
        if not isinstance(parsed_args, dict):
            raise ValueError("--args must be a JSON object")
    except ValueError as exc:
        if as_json:
            typer.echo(json.dumps({"ok": False, "detail": str(exc)}))
        else:
            err_console.print(f"[red]Invalid --args:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    data = _request(
        url,
        token,
        "POST",
        f"/plugins/custom-tools/{quote(name, safe='')}/test",
        payload={"arguments": parsed_args, "workspace": workspace},
        timeout=130.0,
        as_json=as_json,
    )
    if as_json:
        _emit_json(data)
        if not data.get("ok"):
            raise typer.Exit(code=1)
        return
    status_str = "[green]OK[/green]" if data.get("ok") else "[red]FAILED[/red]"
    console.print(f"{name}: {status_str} ({data.get('duration_ms', 0)} ms)")
    if data.get("output"):
        console.print(str(data["output"]))
    if data.get("stdout"):
        console.print(f"[dim]stdout:[/dim]\n{data['stdout']}")
    if data.get("error"):
        err_console.print(f"[red]error:[/red] {data['error']}")
    if data.get("traceback"):
        err_console.print(f"[dim]{data['traceback']}[/dim]")
    if not data.get("ok"):
        raise typer.Exit(code=1)


# --------------------------------------------------------------------------- #
# tokens
# --------------------------------------------------------------------------- #
@tokens_app.command("list")
def tokens_list(
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """List local external MCP API tokens and connection metadata."""
    data = _request(url, token, "GET", "/mcpserver/tokens", as_json=as_json)
    if as_json:
        _emit_json(data)
        return
    if data.get("endpoint_url"):
        console.print(f"Endpoint: {data['endpoint_url']}")
    rows = list(data.get("tokens") or [])
    if not rows:
        console.print("No local external API tokens created.")
        return
    table = Table(title="External MCP API Tokens")
    table.add_column("ID")
    table.add_column("Label")
    table.add_column("Scopes")
    table.add_column("Local only")
    table.add_column("Uses")
    table.add_column("Last used")
    table.add_column("Expires")
    for r in rows:
        table.add_row(
            str(r.get("id") or ""),
            str(r.get("label") or ""),
            ", ".join(r.get("capabilities") or []),
            "yes" if r.get("local_only") else "no",
            str(r.get("use_count", 0)),
            str(r.get("last_used_at") or "Never"),
            str(r.get("expires_at") or "Never"),
        )
    console.print(table)


@tokens_app.command("create")
def tokens_create(
    label: str = typer.Option(..., "--label", help="Human-readable label for this token."),
    cap: list[str] = typer.Option(..., "--cap", help="Allowed capability (repeatable: memory, office, workmap, skills, browser)."),
    local_only: bool = typer.Option(True, "--local-only/--no-local-only", help="Restrict token to local-only tools."),
    expires_in_days: int | None = typer.Option(None, "--expires-in-days", help="Optional expiry TTL in days."),
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """Mint a new scoped localhost-only external MCP API token."""
    payload: dict[str, Any] = {
        "label": label,
        "capabilities": list(cap),
        "local_only": local_only,
    }
    if expires_in_days is not None:
        payload["expires_in_days"] = expires_in_days
    data = _request(url, token, "POST", "/mcpserver/tokens", payload=payload, as_json=as_json)
    if as_json:
        _emit_json(data)
        return
    console.print(f"[green]Created token:[/green] {data.get('id')} ({data.get('label')})")
    console.print(f"Secret (shown once): {data.get('token')}")
    if data.get("endpoint_url"):
        console.print(f"Endpoint: {data['endpoint_url']}")


@tokens_app.command("rotate")
def tokens_rotate(
    token_id: str = typer.Argument(..., help="External API token id to rotate."),
    expires_in_days: int | None = typer.Option(None, "--expires-in-days", help="Optional new expiry TTL in days."),
    clear_expiry: bool = typer.Option(False, "--clear-expiry", help="Clear expiry on the rotated token so it does not expire."),
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """Atomically rotate an external API token secret."""
    payload: dict[str, Any] = {}
    if expires_in_days is not None:
        payload["expires_in_days"] = expires_in_days
    if clear_expiry:
        payload["clear_expiry"] = True
    data = _request(
        url,
        token,
        "POST",
        f"/mcpserver/tokens/{quote(token_id, safe='')}/rotate",
        payload=payload,
        as_json=as_json,
    )
    if as_json:
        _emit_json(data)
        return
    console.print(f"[green]Rotated token:[/green] {data.get('id')}")
    console.print(f"New secret (shown once): {data.get('token')}")


@tokens_app.command("revoke")
def tokens_revoke(
    token_id: str = typer.Argument(..., help="External API token id to revoke."),
    url: str = typer.Option(DEFAULT_DAEMON_URL, "--url", help="Daemon base URL."),
    token: str | None = typer.Option(None, "--token", help="Daemon bearer token."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON output."),
) -> None:
    """Revoke an external API token immediately."""
    data = _request(
        url,
        token,
        "DELETE",
        f"/mcpserver/tokens/{quote(token_id, safe='')}",
        as_json=as_json,
    )
    if as_json:
        _emit_json(data)
        return
    console.print(f"Revoked token '{token_id}'.")


def register_ext_commands(root_app: typer.Typer) -> None:
    """Mount ``plugins``, ``mcp``, ``custom-tools``, and ``tokens`` on *root_app*."""
    root_app.add_typer(plugins_app, name="plugins")
    root_app.add_typer(mcp_app, name="mcp")
    root_app.add_typer(custom_tools_app, name="custom-tools")
    root_app.add_typer(tokens_app, name="tokens")


__all__ = [
    "DEFAULT_DAEMON_URL",
    "custom_tools_app",
    "mcp_app",
    "plugins_app",
    "register_ext_commands",
    "tokens_app",
]
