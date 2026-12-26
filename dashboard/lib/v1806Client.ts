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

export interface ExternalTokenSummary {
  id: string;
  label: string;
  capabilities: string[];
  local_only: boolean;
  created_at: string;
  last_used_at: string | null;
}

export interface ExternalTokensListResponse {
  tokens: ExternalTokenSummary[];
}

export interface ExternalTokenCreateResponse {
  id: string;
  label: string;
  token: string;
  capabilities: string[];
  local_only: boolean;
  created_at: string;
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
}): Promise<ExternalTokenCreateResponse> {
  return apiClient.post<ExternalTokenCreateResponse>("/mcpserver/tokens", body);
}

export function revokeExternalToken(tokenId: string): Promise<{ revoked: boolean; id: string }> {
  const path = `/mcpserver/tokens/${encodeURIComponent(tokenId)}`;
  if (typeof apiClient.del === "function") {
    return apiClient.del<{ revoked: boolean; id: string }>(path);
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

export function setMcpPassthroughSetting(enabled: boolean): Promise<Record<string, unknown>> {
  const body = { values: { mcp_passthrough_to_harnesses: enabled } };
  if (typeof apiClient.put === "function") {
    return apiClient.put<Record<string, unknown>>("/settings/values", body);
  }
  return apiClient.api<Record<string, unknown>>("/settings/values", {
    method: "PUT",
    body: JSON.stringify(body),
  });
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
