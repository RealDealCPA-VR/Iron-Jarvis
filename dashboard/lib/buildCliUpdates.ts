/**
 * Coding tool CLI status, updates, and session restart client + decoders (v1.801.0).
 *
 * Wire contract (`/build/app/cli-status*` & `/build/app/sessions/{sid}/restart-cli`):
 *  - GET  /build/app/cli-status?check_latest=<0|1>
 *  - POST /build/app/cli-status/refresh        { tool?: string, checkLatest?: boolean }
 *  - POST /build/app/cli-status/{tool_id}/update
 *  - POST /build/app/sessions/{sid}/restart-cli
 */

import { get, post } from "@/lib/api";
import { toolLabel } from "@/lib/buildApp";
import type { TerminalInfo } from "@/lib/types";

export const CLI_STATUS_REFRESH_PATH = "/build/app/cli-status/refresh";

export function cliStatusPath(checkLatest = false): string {
  return `/build/app/cli-status?check_latest=${checkLatest ? "1" : "0"}`;
}

export function cliUpdatePath(toolId: string): string {
  return `/build/app/cli-status/${encodeURIComponent(toolId)}/update`;
}

export function sessionRestartCliPath(sessionId: string): string {
  return `/build/app/sessions/${encodeURIComponent(sessionId)}/restart-cli`;
}

export interface CliToolStatus {
  id: string;
  label: string;
  installed: boolean;
  binaryPath: string;
  installedVersion: string;
  latestVersion: string;
  updateAvailable: boolean;
  updateCommand: string;
  fingerprintChanged: boolean;
  doctorOk: boolean | null;
  doctorNote: string;
  checkedAt: string;
}

export interface CliRefreshResult {
  ok: boolean;
  refreshed: string[];
  tools: CliToolStatus[];
}

export interface CliUpdateTerminalResult {
  ok: boolean;
  terminalId: string;
  pane?: TerminalInfo;
  command: string;
}

export interface RestartCliResult {
  ok: boolean;
  restarted: boolean;
}

function asObj(raw: unknown): Record<string, unknown> | null {
  return raw && typeof raw === "object" && !Array.isArray(raw) ? (raw as Record<string, unknown>) : null;
}

function asStr(raw: unknown, max = 500): string {
  return typeof raw === "string" ? raw.trim().slice(0, max) : "";
}

function asBoolOrNull(raw: unknown): boolean | null {
  if (raw === true) return true;
  if (raw === false) return false;
  return null;
}

function asCheckedAt(raw: unknown): string {
  if (typeof raw === "string") return raw.trim().slice(0, 80);
  if (typeof raw === "number" && Number.isFinite(raw) && raw > 0) {
    try {
      return new Date(raw > 1e12 ? raw : raw * 1000).toISOString();
    } catch {
      return "";
    }
  }
  return "";
}

export function formatCliVersion(raw: string | null | undefined): string {
  const v = (raw ?? "").trim();
  if (!v) return "";
  return /^\d/.test(v) ? `v${v}` : v;
}

/** Preserve previously checked latest-version metadata when a local refresh
 *  (`checkLatest: false`) returns rows with empty `latestVersion`. */
export function mergeRefreshedCliTools(
  prev: readonly CliToolStatus[] | null,
  next: readonly CliToolStatus[],
): CliToolStatus[] {
  if (!prev || prev.length === 0) return [...next];
  const byId = new Map<string, CliToolStatus>();
  for (const t of prev) byId.set(t.id, t);
  return next.map((row) => {
    if (row.latestVersion) return row;
    const old = byId.get(row.id);
    if (!old || !old.latestVersion) return row;
    if (row.installedVersion === old.installedVersion) {
      return {
        ...row,
        latestVersion: old.latestVersion,
        updateAvailable: old.updateAvailable,
      };
    }
    if (
      row.installedVersion &&
      formatCliVersion(row.installedVersion).toLowerCase() === formatCliVersion(old.latestVersion).toLowerCase()
    ) {
      return {
        ...row,
        latestVersion: old.latestVersion,
        updateAvailable: false,
      };
    }
    return row;
  });
}

/** One quiet line when an open session's coding tool was updated on disk. */
export function cliUpdatedBannerWords(
  toolName: string,
  fromVersion?: string | null,
  toVersion?: string | null,
): string {
  const to = formatCliVersion(toVersion);
  if (!to) return "";
  const from = formatCliVersion(fromVersion);
  if (from && from.toLowerCase() !== to.toLowerCase()) {
    return `${toolName} updated on disk (${from} → ${to}).`;
  }
  return `${toolName} updated on disk (${to}).`;
}

export function decodeCliToolStatus(raw: unknown): CliToolStatus | null {
  const r = asObj(raw);
  if (!r) return null;
  const id = asStr(r.id, 64);
  if (!id) return null;
  const label = asStr(r.label, 80) || toolLabel(id);
  const installed = r.installed === true;
  const binaryPath = asStr(r.binaryPath ?? r.binary_path, 1_000);
  const installedVersion = asStr(r.installedVersion ?? r.installed_version, 80);
  const latestVersion = asStr(r.latestVersion ?? r.latest_version, 80);
  const updateAvailable = (r.updateAvailable ?? r.update_available) === true;
  const updateCommand = asStr(r.updateCommand ?? r.update_command, 400);
  const fingerprintChanged = (r.fingerprintChanged ?? r.fingerprint_changed) === true;
  const doctorOk = asBoolOrNull(r.doctorOk ?? r.doctor_ok);
  const doctorNote = asStr(r.doctorNote ?? r.doctor_note, 400);
  const checkedAt = asCheckedAt(r.checkedAt ?? r.checked_at);
  return {
    id,
    label,
    installed,
    binaryPath,
    installedVersion,
    latestVersion,
    updateAvailable,
    updateCommand,
    fingerprintChanged,
    doctorOk,
    doctorNote,
    checkedAt,
  };
}

export function decodeCliStatusList(raw: unknown): CliToolStatus[] {
  const list = Array.isArray(raw)
    ? raw
    : asObj(raw) && Array.isArray(asObj(raw)!.tools)
      ? (asObj(raw)!.tools as unknown[])
      : [];
  const out: CliToolStatus[] = [];
  const seen = new Set<string>();
  for (const item of list) {
    const decoded = decodeCliToolStatus(item);
    if (!decoded || seen.has(decoded.id)) continue;
    seen.add(decoded.id);
    out.push(decoded);
  }
  return out;
}

export function decodeCliRefreshResult(raw: unknown): CliRefreshResult {
  const r = asObj(raw);
  const refreshed = Array.isArray(r?.refreshed)
    ? r!.refreshed.map((x) => asStr(x, 64)).filter(Boolean)
    : [];
  return {
    ok: r?.ok === true,
    refreshed,
    tools: decodeCliStatusList(r),
  };
}

export function decodeCliUpdateResult(raw: unknown): CliUpdateTerminalResult {
  const r = asObj(raw);
  const terminalId = asStr(r?.terminal_id ?? r?.terminalId, 200);
  const rawPane = asObj(r?.pane);
  const pane =
    rawPane && typeof rawPane.id === "string" && rawPane.id === terminalId
      ? (rawPane as unknown as TerminalInfo)
      : undefined;
  return {
    ok: r?.ok === true && Boolean(terminalId),
    terminalId,
    ...(pane ? { pane } : {}),
    command: asStr(r?.command, 400),
  };
}

export function decodeRestartCliResult(raw: unknown): RestartCliResult {
  const r = asObj(raw);
  return {
    ok: r?.ok === true,
    restarted: r?.restarted === true,
  };
}

export async function fetchCliStatus(checkLatest = false): Promise<CliToolStatus[]> {
  const raw = await get<unknown>(cliStatusPath(checkLatest));
  return decodeCliStatusList(raw);
}

export async function refreshCliStatus(opts?: {
  tool?: string;
  checkLatest?: boolean;
}): Promise<CliRefreshResult> {
  const body: Record<string, unknown> = {};
  if (opts?.tool) body.tool = opts.tool;
  if (typeof opts?.checkLatest === "boolean") body.checkLatest = opts.checkLatest;
  const raw = await post<unknown>(CLI_STATUS_REFRESH_PATH, body);
  return decodeCliRefreshResult(raw);
}

export async function startCliUpdateInTerminal(toolId: string): Promise<CliUpdateTerminalResult> {
  const raw = await post<unknown>(cliUpdatePath(toolId), {});
  return decodeCliUpdateResult(raw);
}

export async function restartSessionCli(sessionId: string): Promise<RestartCliResult> {
  const raw = await post<unknown>(sessionRestartCliPath(sessionId), {});
  return decodeRestartCliResult(raw);
}
