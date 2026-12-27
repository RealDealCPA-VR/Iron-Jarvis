/**
 * Typed client helpers for v1.806.0 endpoints:
 *  - Custom script tools (`/plugins/custom-tools`, `/plugins/custom-tools/reload`, `/plugins/scaffold`)
 *  - Local tool keys (`/mcpserver/tokens`, `/mcpserver/tokens/{id}`)
 *  - Opt-in extension pass-through to Build › Code (`/settings`, `/settings/values`)
 *  - Single-turn skill capture (`/skills/capture-from-turn`)
 *
 * Uses a namespace import of `@/lib/api` so tests that mock a subset of its
 * named exports (e.g. `{ ApiError, get, patch, post }`) stay green on mount.
 */

import * as apiClient from "./api";
import { RESULT_WORDS, type CheckedItem, type CheckedMark } from "./checked";
import { apiBase } from "./phoneDoor";

/** Safely read an optional export from `@/lib/api` without triggering Vitest's
 *  missing-mock-export Proxy error when a test partially mocks `@/lib/api`. */
function optionalApiFn<K extends keyof typeof apiClient>(key: K): (typeof apiClient)[K] | undefined {
  try {
    if (!Object.prototype.hasOwnProperty.call(apiClient, key)) return undefined;
    const val = apiClient[key];
    return typeof val === "function" ? val : undefined;
  } catch {
    return undefined;
  }
}

export interface CustomScriptToolSummary {
  name: string;
  id: string;
  permission_key: string;
  script_id: string;
  script_file: string;
  runtime: string;
  description: string;
  risk_class: string;
  reversibility: string;
  reach_hosts: string[];
  timeout_s: number;
  registered?: boolean;
}

export interface CustomScriptToolError {
  script_id: string;
  file: string;
  refusals: string[];
}

export interface CustomToolsListResponse {
  directory: string;
  tools: CustomScriptToolSummary[];
  errors: CustomScriptToolError[];
}

export interface CustomToolsReloadResponse {
  registered: string[];
  updated: string[];
  removed: string[];
  unchanged: string[];
  errors: CustomScriptToolError[];
  total: number;
}

export interface CustomToolStarterResponse {
  created: boolean;
  path: string;
  file?: string;
  script_id?: string;
  tool_name?: string;
  directory?: string;
  message?: string;
}

export interface CustomToolTestResponse {
  ok: boolean;
  name?: string;
  output?: string;
  stdout?: string;
  error?: string;
  traceback?: string;
  duration_ms?: number;
}

export const CUSTOM_TOOLS_RELOADED_EVENT = "ij:custom-tools-reloaded";

export function notifyCustomToolsReloaded(): void {
  if (typeof window === "undefined") return;
  try {
    window.dispatchEvent(new CustomEvent(CUSTOM_TOOLS_RELOADED_EVENT));
  } catch {
    /* ignore */
  }
}

export interface ScaffoldPluginResponse {
  folder: string;
  name: string;
  manifest: Record<string, unknown>;
  units?: { kind: string; name: string; path: string }[];
  warnings?: string[];
  written: boolean;
  manifest_path: string | null;
}

export type ExternalTokenScope = "memory" | "office" | "workmap" | "skills" | "browser";

export const EXTERNAL_TOKEN_SCOPES: readonly { id: ExternalTokenScope; label: string }[] = [
  { id: "memory", label: "Memory" },
  { id: "office", label: "Office" },
  { id: "workmap", label: "Work record" },
  { id: "skills", label: "Skills" },
  { id: "browser", label: "Browser" },
];

export const EXTERNAL_TOKEN_SCOPE_LABELS: Readonly<Record<string, string>> = Object.fromEntries(
  EXTERNAL_TOKEN_SCOPES.map((s) => [s.id, s.label]),
);

export function formatExternalScopeLabel(scope: string): string {
  const key = (scope || "").trim().toLowerCase();
  if (EXTERNAL_TOKEN_SCOPE_LABELS[key]) return EXTERNAL_TOKEN_SCOPE_LABELS[key];
  if (!key) return "";
  return key
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

export interface ExternalTokenSummary {
  id: string;
  label: string;
  capabilities: string[];
  local_only: boolean;
  created_at: string;
  last_used_at: string | null;
  use_count?: number;
  expires_at?: string | null;
  expired?: boolean;
}

export interface ExternalTokensListResponse {
  tokens: ExternalTokenSummary[];
  endpoint_url?: string;
  bridge_path?: string;
  bridge_command?: string;
  bridge_args?: string[];
  launch_argv?: string[];
  scope_tools?: Record<string, string[]>;
}

export interface ExternalTokenCreateResponse {
  id: string;
  label: string;
  token: string;
  capabilities: string[];
  local_only: boolean;
  created_at: string;
  expires_at?: string | null;
  endpoint_url?: string;
  bridge_path?: string;
  bridge_command?: string;
  bridge_args?: string[];
  launch_argv?: string[];
}

export interface McpPassthroughPreviewItem {
  name: string;
  type?: string;
  transport?: string;
}

export interface McpPassthroughPreviewParams {
  folder?: string;
  project?: string;
  local_only?: boolean;
}

export function passthroughItemTransport(item: McpPassthroughPreviewItem): string {
  return (item.type ?? item.transport ?? "").trim();
}

export interface McpPassthroughSkippedItem {
  name: string;
  reason: string;
}

export interface McpPassthroughPreviewResponse {
  enabled?: boolean;
  included: McpPassthroughPreviewItem[];
  skipped: McpPassthroughSkippedItem[];
}

export interface PhoneDeliverableCheck {
  id?: string;
  check?: string;
  file?: string;
  folder?: string;
  result?: string;
  detail?: string;
  by?: string;
  at?: string;
  turn_id?: string;
}

export interface PhoneDeliverableItem {
  name: string;
  rel_path?: string;
  kind?: string;
  result?: string;
  turn_id?: string;
}

export interface PhoneWorkspaceFile {
  name: string;
  rel_path: string;
  size_bytes?: number;
  size?: number;
  ext?: string;
}

export function workspaceFileSizeBytes(f: PhoneWorkspaceFile): number | undefined {
  if (typeof f.size_bytes === "number" && Number.isFinite(f.size_bytes)) return f.size_bytes;
  if (typeof f.size === "number" && Number.isFinite(f.size)) return f.size;
  return undefined;
}

export interface PhoneSessionDeliverablesResponse {
  thread_id: string;
  title?: string;
  local_only?: boolean;
  summary_line?: string;
  summary_tone?: string;
  checks: PhoneDeliverableCheck[];
  deliverables: PhoneDeliverableItem[];
  workspace_files: PhoneWorkspaceFile[];
  truncated?: boolean;
}

export interface CaptureSkillResponse {
  ok: boolean;
  mode: "proposal" | "saved";
  saved_directly: boolean;
  skill_name: string;
  slug: string;
  description: string;
  clean: boolean;
  proposal_id?: string;
  path?: string;
}

export function listCustomScriptTools(): Promise<CustomToolsListResponse> {
  return apiClient.get<CustomToolsListResponse>("/plugins/custom-tools");
}

export function reloadCustomScriptTools(): Promise<CustomToolsReloadResponse> {
  return apiClient.post<CustomToolsReloadResponse>("/plugins/custom-tools/reload", {});
}

export function createCustomToolStarter(): Promise<CustomToolStarterResponse> {
  return apiClient.post<CustomToolStarterResponse>("/plugins/custom-tools/starter", {});
}

export function testCustomScriptTool(
  name: string,
  args: Record<string, unknown> = {},
): Promise<CustomToolTestResponse> {
  return apiClient.post<CustomToolTestResponse>(
    `/plugins/custom-tools/${encodeURIComponent(name)}/test`,
    { arguments: args },
  );
}

export function scaffoldProjectPlugin(body: {
  folder: string;
  name?: string;
  write?: boolean;
  overwrite?: boolean;
}): Promise<ScaffoldPluginResponse> {
  return apiClient.post<ScaffoldPluginResponse>("/plugins/scaffold", body);
}

export function listExternalTokens(): Promise<ExternalTokensListResponse> {
  return apiClient.get<ExternalTokensListResponse>("/mcpserver/tokens");
}

export function createExternalToken(body: {
  label: string;
  capabilities: string[];
  local_only?: boolean;
  expires_in_days?: number | null;
}): Promise<ExternalTokenCreateResponse> {
  return apiClient.post<ExternalTokenCreateResponse>("/mcpserver/tokens", body);
}

export interface RotateExternalTokenOptions {
  expires_in_days?: number;
  clear_expiry?: boolean;
}

export function rotateExternalToken(
  tokenId: string,
  opts?: RotateExternalTokenOptions,
): Promise<ExternalTokenCreateResponse> {
  const body: Record<string, unknown> = {};
  if (opts) {
    if (opts.clear_expiry === true) {
      body.clear_expiry = true;
    } else if (
      typeof opts.expires_in_days === "number" &&
      Number.isFinite(opts.expires_in_days) &&
      opts.expires_in_days > 0
    ) {
      body.expires_in_days = opts.expires_in_days;
    }
  }
  return apiClient.post<ExternalTokenCreateResponse>(
    `/mcpserver/tokens/${encodeURIComponent(tokenId)}/rotate`,
    body,
  );
}

export function revokeExternalToken(tokenId: string): Promise<{ revoked: boolean; id: string }> {
  const path = `/mcpserver/tokens/${encodeURIComponent(tokenId)}`;
  const delFn = optionalApiFn("del");
  if (delFn) {
    return delFn<{ revoked: boolean; id: string }>(path);
  }
  return apiClient.api<{ revoked: boolean; id: string }>(path, { method: "DELETE" });
}

export async function getMcpPassthroughSetting(): Promise<boolean> {
  const raw = await apiClient.get<{ settings?: Record<string, unknown>; mcp_passthrough_to_harnesses?: unknown }>(
    "/settings",
  );
  const bag = raw?.settings && typeof raw.settings === "object" ? raw.settings : raw;
  return bag?.mcp_passthrough_to_harnesses === true;
}

export async function getMcpPassthroughPreview(
  params?: McpPassthroughPreviewParams,
): Promise<McpPassthroughPreviewResponse> {
  const qs = new URLSearchParams();
  if (params?.folder) qs.set("folder", params.folder);
  if (params?.project) qs.set("project", params.project);
  if (params?.local_only !== undefined) qs.set("local_only", params.local_only ? "true" : "false");
  const query = qs.toString();
  const raw = await apiClient.get<McpPassthroughPreviewResponse>(
    query ? `/plugins/passthrough-preview?${query}` : "/plugins/passthrough-preview",
  );
  if (!raw || typeof raw !== "object") {
    return { included: [], skipped: [] };
  }
  const included = Array.isArray(raw.included)
    ? raw.included.map((item) => {
        const resolvedType = item.type ?? item.transport;
        return {
          ...item,
          ...(resolvedType !== undefined ? { type: resolvedType, transport: resolvedType } : {}),
        };
      })
    : [];
  return {
    ...raw,
    included,
    skipped: Array.isArray(raw.skipped) ? raw.skipped : [],
  };
}

export function setMcpPassthroughSetting(enabled: boolean): Promise<Record<string, unknown>> {
  const body = { values: { mcp_passthrough_to_harnesses: enabled } };
  const putFn = optionalApiFn("put");
  if (putFn) {
    return putFn<Record<string, unknown>>("/settings/values", body);
  }
  return apiClient.api<Record<string, unknown>>("/settings/values", {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export function openLocalFolder(path: string): Promise<unknown> {
  return apiClient.post("/documents/open", { path });
}

export async function getPhoneSessionDeliverables(
  threadId: string,
): Promise<PhoneSessionDeliverablesResponse> {
  const raw = await apiClient.get<PhoneSessionDeliverablesResponse>(
    `/phone/sessions/${encodeURIComponent(threadId)}/deliverables`,
  );
  if (!raw || typeof raw !== "object") return raw;
  const workspace_files = Array.isArray(raw.workspace_files)
    ? raw.workspace_files.map((f) => {
        const bytes = workspaceFileSizeBytes(f);
        return bytes !== undefined ? { ...f, size_bytes: bytes } : f;
      })
    : [];
  return { ...raw, workspace_files };
}

export function phoneDeliverableDownloadUrl(
  threadId: string,
  relPath: string,
  download = true,
): string {
  const base = apiBase().replace(/\/$/, "");
  const query = `rel_path=${encodeURIComponent(relPath)}${download ? "&download=1" : ""}`;
  return `${base}/phone/sessions/${encodeURIComponent(threadId)}/deliverables/file?${query}`;
}

export function captureSkillFromTurn(body: {
  thread_id: string;
  turn_id?: string;
  title?: string;
  save_directly?: boolean;
  overwrite?: boolean;
}): Promise<CaptureSkillResponse> {
  return apiClient.post<CaptureSkillResponse>("/skills/capture-from-turn", body);
}

/** Structured Office deliverable audit decoded from `done_frame.office_audit`
 *  (keeping privacy/leak warnings and Excel-only unverified formulas distinct
 *  from genuine formula errors). Lives in `v1806Client` (and is re-exported
 *  by `useChatStream`) so tests that mock `@/lib/useChatStream` partially
 *  never throw on missing named exports. */
export interface OfficeAuditMark {
  ok: boolean;
  filesChecked: number;
  formulasChecked: number;
  formulaErrors: string[];
  unverifiedFormulas: string[];
  structuralIssues: string[];
  leakWarnings: string[];
  summaryLine: string;
}

const EXCEL_ONLY_UNVERIFIED_RX = /needs\s+excel|uncomputed\s+formula\s+blank|excel-only/i;

function strList(v: unknown, cap = 30): string[] {
  if (!Array.isArray(v)) return [];
  const out: string[] = [];
  for (const item of v) {
    if (typeof item === "string") {
      const s = item.trim();
      if (s) out.push(s.slice(0, 400));
    }
    if (out.length >= cap) break;
  }
  return out;
}

/** Decode `done_frame.office_audit` cleanly, separating `leak_warnings` and
 *  `unverified_formulas` (Excel-only functions) from genuine `formula_errors`. */
export function decodeOfficeAudit(raw: unknown): OfficeAuditMark | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const o = raw as Record<string, unknown>;
  const filesChecked =
    typeof o.files_checked === "number" && Number.isFinite(o.files_checked)
      ? Math.max(0, Math.floor(o.files_checked))
      : typeof o.filesChecked === "number" && Number.isFinite(o.filesChecked)
        ? Math.max(0, Math.floor(o.filesChecked))
        : 0;
  const rawFormulaErrors = strList(o.formula_errors ?? o.formulaErrors);
  const explicitUnverified = strList(o.unverified_formulas ?? o.unverifiedFormulas);
  const formulaErrors: string[] = [];
  const unverifiedFormulas: string[] = [...explicitUnverified];
  for (const err of rawFormulaErrors) {
    if (EXCEL_ONLY_UNVERIFIED_RX.test(err)) {
      if (!unverifiedFormulas.includes(err)) unverifiedFormulas.push(err);
    } else {
      formulaErrors.push(err);
    }
  }
  const structuralIssues = strList(o.structural_issues ?? o.structuralIssues);
  const leakWarnings = strList(o.leak_warnings ?? o.leakWarnings);
  const summaryLine =
    typeof o.summary_line === "string"
      ? o.summary_line.trim().slice(0, 600)
      : typeof o.summaryLine === "string"
        ? o.summaryLine.trim().slice(0, 600)
        : "";
  if (
    filesChecked === 0 &&
    !summaryLine &&
    formulaErrors.length === 0 &&
    unverifiedFormulas.length === 0 &&
    structuralIssues.length === 0 &&
    leakWarnings.length === 0
  ) {
    return null;
  }
  const formulasChecked =
    typeof o.formulas_checked === "number" && Number.isFinite(o.formulas_checked)
      ? Math.max(0, Math.floor(o.formulas_checked))
      : typeof o.formulasChecked === "number" && Number.isFinite(o.formulasChecked)
        ? Math.max(0, Math.floor(o.formulasChecked))
        : 0;
  const hasRealProblem =
    structuralIssues.length > 0 || formulaErrors.length > 0 || leakWarnings.length > 0;
  const ok = o.ok === true || (!hasRealProblem && o.ok !== false);
  return {
    ok,
    filesChecked,
    formulasChecked,
    formulaErrors,
    unverifiedFormulas,
    structuralIssues,
    leakWarnings,
    summaryLine,
  };
}

/** Convert an `OfficeAuditMark` into a `CheckedMark` for `CheckedLine`,
 *  keeping privacy/leak warnings and unverified Excel-only formulas distinct
 *  from genuine formula errors. */
export function officeAuditToCheckedMark(audit: OfficeAuditMark): CheckedMark {
  const checks: CheckedItem[] = [];
  for (const issue of audit.structuralIssues) {
    checks.push({
      check: "file_opens",
      label: "Office file check",
      said: issue,
      result: "failed",
      resultWords: RESULT_WORDS.failed,
      who: "by Iron Jarvis",
    });
  }
  for (const err of audit.formulaErrors) {
    checks.push({
      check: "sheet_no_error_cells",
      label: "Formula error",
      said: err,
      result: "failed",
      resultWords: RESULT_WORDS.failed,
      who: "by Iron Jarvis",
    });
  }
  for (const leak of audit.leakWarnings) {
    checks.push({
      check: "claims_match_record",
      label: "Privacy warning",
      said: leak,
      result: "look",
      resultWords: RESULT_WORDS.look,
      who: "by Iron Jarvis",
    });
  }
  for (const unv of audit.unverifiedFormulas) {
    checks.push({
      check: "sheet_totals",
      label: "Excel-only formula",
      said: unv,
      result: "not_checked",
      resultWords: RESULT_WORDS.not_checked,
      who: "by Iron Jarvis",
    });
  }
  if (checks.length === 0) {
    checks.push({
      check: "file_opens",
      label: audit.filesChecked === 1 ? "Office file" : `${audit.filesChecked} Office files`,
      said:
        audit.formulasChecked > 0
          ? `${audit.formulasChecked} formula${audit.formulasChecked === 1 ? "" : "s"} checked`
          : "Opens cleanly",
      result: "passed",
      resultWords: RESULT_WORDS.passed,
      who: "by Iron Jarvis",
    });
  }
  const warn =
    audit.structuralIssues.length > 0 ||
    audit.formulaErrors.length > 0 ||
    audit.leakWarnings.length > 0;
  const fallbackLine = warn
    ? audit.leakWarnings.length > 0 && audit.formulaErrors.length === 0 && audit.structuralIssues.length === 0
      ? `Checked by Iron Jarvis: ${audit.leakWarnings.length} privacy warning${audit.leakWarnings.length === 1 ? "" : "s"}.`
      : `Checked by Iron Jarvis: found issues in ${audit.filesChecked || 1} Office file${audit.filesChecked === 1 ? "" : "s"}.`
    : audit.unverifiedFormulas.length > 0
      ? `Checked by Iron Jarvis: ${audit.unverifiedFormulas.length} formula${audit.unverifiedFormulas.length === 1 ? "" : "s"} calculate when opened in Excel.`
      : `Checked by Iron Jarvis: ${audit.filesChecked || 1} Office file${audit.filesChecked === 1 ? "" : "s"} checked.`;
  return {
    line: audit.summaryLine || fallbackLine,
    tone: warn ? "warn" : "quiet",
    checks,
    more: 0,
    moreWords: "",
  };
}
