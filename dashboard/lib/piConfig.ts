/**
 * Pi coding tool configuration client and decoders (v1.798.0).
 *
 * Wire contract (`/build/app/pi/*`):
 *  - GET  /build/app/pi/config
 *  - PUT  /build/app/pi/config       { providers, settings, reload: true }
 *  - POST /build/app/pi/sync-local   { engineIds?: string[] }
 *
 * Secret hygiene: GET never returns raw `apiKey` values (and our decoder
 * intentionally ignores any `apiKey` field if present), exposing only
 * `hasApiKey` and `apiKeyEnv`. PUT omits `apiKey` unless the user explicitly
 * enters a new key so existing saved secrets are preserved server-side.
 */

import { get, post, put } from "@/lib/api";

export const PI_CONFIG_PATH = "/build/app/pi/config";
export const PI_SYNC_LOCAL_PATH = "/build/app/pi/sync-local";

export const PI_API_OPTIONS = [
  { value: "openai-completions", label: "OpenAI Completions" },
  { value: "openai-responses", label: "OpenAI Responses" },
  { value: "anthropic-messages", label: "Anthropic Messages" },
  { value: "google-generative-ai", label: "Google Generative AI" },
] as const;

export const PI_THINKING_LEVELS = [
  { value: "", label: "Default" },
  { value: "off", label: "Off" },
  { value: "minimal", label: "Minimal" },
  { value: "low", label: "Low" },
  { value: "medium", label: "Medium" },
  { value: "high", label: "High" },
  { value: "xhigh", label: "Extra high" },
  { value: "max", label: "Max" },
] as const;

export interface PiModelConfig {
  id: string;
  name: string;
  reasoning: boolean;
  input: string[];
  contextWindow: number | null;
  maxTokens: number | null;
}

export interface PiProviderConfig {
  id: string;
  baseUrl: string;
  api: string;
  hasApiKey: boolean;
  apiKeyEnv: string;
  models: PiModelConfig[];
}

export interface PiProviderWrite {
  id: string;
  baseUrl: string;
  api: string;
  apiKey?: string;
  apiKeyEnv?: string;
  clearApiKey?: boolean;
  models: PiModelConfig[];
}

export interface PiCompactionSettings {
  enabled: boolean;
  reserveTokens?: number;
  keepRecentTokens?: number;
}

export type PiPackageEntry = string | Record<string, unknown>;

export interface PiSettings {
  defaultProvider: string;
  defaultModel: string;
  defaultThinkingLevel: string;
  compaction: PiCompactionSettings;
  packages: PiPackageEntry[];
}

export interface PiResources {
  extensions: string[];
  skills: string[];
  prompts: string[];
  hasAppendSystem: boolean;
}

export interface PiLocalEngineModel {
  id: string;
  name: string;
}

export interface PiLocalEngine {
  id: string;
  label: string;
  baseUrl: string;
  api: string;
  models: PiLocalEngineModel[];
}

export interface PiConfig {
  agent_dir: string;
  providers: PiProviderConfig[];
  settings: PiSettings;
  resources: PiResources;
  localEngines: PiLocalEngine[];
}

export interface PiConfigSavePayload {
  providers: PiProviderWrite[];
  settings: PiSettings;
  reload?: boolean;
}

export interface PiSaveResult {
  ok: boolean;
  reloaded: boolean;
  reloadedCount: number;
  config: PiConfig | null;
}

export interface PiSyncResult {
  ok: boolean;
  synced: string[];
  syncedCount: number;
  reloaded: boolean;
  reloadedCount: number;
  config: PiConfig | null;
}

function asObj(raw: unknown): Record<string, unknown> | null {
  return raw && typeof raw === "object" && !Array.isArray(raw) ? (raw as Record<string, unknown>) : null;
}

function asStr(raw: unknown, max = 500): string {
  return typeof raw === "string" ? raw.slice(0, max) : "";
}

function asPosIntOrNull(raw: unknown): number | null {
  return typeof raw === "number" && Number.isFinite(raw) && raw > 0 ? Math.round(raw) : null;
}

function decodeReloaded(raw: unknown): { reloaded: boolean; reloadedCount: number } {
  if (typeof raw === "number" && Number.isFinite(raw)) {
    const count = Math.max(0, Math.round(raw));
    return { reloaded: count > 0, reloadedCount: count };
  }
  if (raw === true) return { reloaded: true, reloadedCount: 1 };
  return { reloaded: false, reloadedCount: 0 };
}

export function packageEntryLabel(entry: PiPackageEntry): string {
  if (typeof entry === "string") return entry;
  const src = typeof entry.source === "string" ? entry.source.trim() : "";
  if (src) return src;
  try {
    return JSON.stringify(entry);
  } catch {
    return "[package]";
  }
}

function asNameList(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  const out: string[] = [];
  for (const item of raw) {
    if (typeof item === "string" && item.trim()) {
      out.push(item.trim().slice(0, 300));
    } else {
      const o = asObj(item);
      const label = o ? asStr(o.name, 300).trim() || asStr(o.path, 300).trim() : "";
      if (label) out.push(label);
    }
  }
  return out;
}

export function isValidPiBaseUrl(url: string): boolean {
  const trimmed = url.trim();
  if (!trimmed || /\s/.test(trimmed)) return false;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return false;
    if (!parsed.hostname || parsed.username || parsed.password) return false;
    return true;
  } catch {
    return false;
  }
}

export function decodePiModel(raw: unknown): PiModelConfig | null {
  const o = asObj(raw);
  if (!o) return null;
  const id = asStr(o.id, 300).trim();
  if (!id) return null;
  const name = asStr(o.name, 300).trim() || id;
  const rawInput = Array.isArray(o.input)
    ? o.input.filter((x): x is string => typeof x === "string" && x.trim().length > 0).map((x) => x.trim())
    : [];
  const input = rawInput.length > 0 ? rawInput : ["text"];
  return {
    id,
    name,
    reasoning: o.reasoning === true,
    input,
    contextWindow: asPosIntOrNull(o.contextWindow),
    maxTokens: asPosIntOrNull(o.maxTokens),
  };
}

export function decodePiProvider(raw: unknown): PiProviderConfig | null {
  const o = asObj(raw);
  if (!o) return null;
  const id = asStr(o.id, 200).trim();
  if (!id) return null;
  const models: PiModelConfig[] = [];
  if (Array.isArray(o.models)) {
    for (const m of o.models) {
      const decoded = decodePiModel(m);
      if (decoded) models.push(decoded);
    }
  }
  return {
    id,
    baseUrl: asStr(o.baseUrl, 500).trim(),
    api: asStr(o.api, 120).trim() || "openai-completions",
    hasApiKey: o.hasApiKey === true,
    apiKeyEnv: asStr(o.apiKeyEnv, 200).trim(),
    models,
  };
}

export function decodePiSettings(raw: unknown): PiSettings {
  const o = asObj(raw) ?? {};
  const compRaw = asObj(o.compaction);
  const compaction: PiCompactionSettings = {
    enabled: compRaw ? compRaw.enabled !== false : true,
    ...(compRaw && typeof compRaw.reserveTokens === "number" && Number.isFinite(compRaw.reserveTokens)
      ? { reserveTokens: Math.round(compRaw.reserveTokens) }
      : {}),
    ...(compRaw && typeof compRaw.keepRecentTokens === "number" && Number.isFinite(compRaw.keepRecentTokens)
      ? { keepRecentTokens: Math.round(compRaw.keepRecentTokens) }
      : {}),
  };
  const packages: PiPackageEntry[] = [];
  if (Array.isArray(o.packages)) {
    for (const item of o.packages) {
      if (typeof item === "string" && item.trim()) {
        packages.push(item.trim().slice(0, 400));
      } else {
        const po = asObj(item);
        if (po) packages.push({ ...po });
      }
    }
  }
  return {
    defaultProvider: asStr(o.defaultProvider, 200).trim(),
    defaultModel: asStr(o.defaultModel, 300).trim(),
    defaultThinkingLevel: asStr(o.defaultThinkingLevel, 60).trim(),
    compaction,
    packages,
  };
}

export function decodePiResources(raw: unknown): PiResources {
  const o = asObj(raw) ?? {};
  return {
    extensions: asNameList(o.extensions),
    skills: asNameList(o.skills),
    prompts: asNameList(o.prompts),
    hasAppendSystem: o.hasAppendSystem === true,
  };
}

export function decodePiLocalEngine(raw: unknown): PiLocalEngine | null {
  const o = asObj(raw);
  if (!o) return null;
  const id = asStr(o.id, 200).trim();
  if (!id) return null;
  const models: PiLocalEngineModel[] = [];
  if (Array.isArray(o.models)) {
    for (const m of o.models) {
      const mo = asObj(m);
      if (!mo) continue;
      const mid = asStr(mo.id, 300).trim();
      if (!mid) continue;
      models.push({ id: mid, name: asStr(mo.name, 300).trim() || mid });
    }
  }
  return {
    id,
    label: asStr(o.label, 200).trim() || id,
    baseUrl: asStr(o.baseUrl, 500).trim(),
    api: asStr(o.api, 120).trim() || "openai-completions",
    models,
  };
}

export function decodePiConfig(raw: unknown): PiConfig | null {
  const o = asObj(raw);
  if (!o) return null;
  const providers: PiProviderConfig[] = [];
  if (Array.isArray(o.providers)) {
    for (const p of o.providers) {
      const decoded = decodePiProvider(p);
      if (decoded) providers.push(decoded);
    }
  }
  const localEngines: PiLocalEngine[] = [];
  if (Array.isArray(o.localEngines)) {
    for (const e of o.localEngines) {
      const decoded = decodePiLocalEngine(e);
      if (decoded) localEngines.push(decoded);
    }
  }
  return {
    agent_dir: asStr(o.agent_dir, 500).trim(),
    providers,
    settings: decodePiSettings(o.settings),
    resources: decodePiResources(o.resources),
    localEngines,
  };
}

export function decodePiSaveResult(raw: unknown): PiSaveResult {
  const o = asObj(raw) ?? {};
  const { reloaded, reloadedCount } = decodeReloaded(o.reloaded);
  return {
    ok: o.ok === true,
    reloaded,
    reloadedCount,
    config: decodePiConfig(o.config),
  };
}

export function decodePiSyncResult(raw: unknown): PiSyncResult {
  const o = asObj(raw) ?? {};
  const { reloaded, reloadedCount } = decodeReloaded(o.reloaded);
  let synced: string[] = [];
  let syncedCount = 0;
  if (Array.isArray(o.synced)) {
    synced = o.synced.filter((x): x is string => typeof x === "string" && x.trim().length > 0);
    syncedCount = synced.length;
  } else if (typeof o.synced === "number" && Number.isFinite(o.synced) && o.synced >= 0) {
    syncedCount = Math.round(o.synced);
  }
  return {
    ok: o.ok === true,
    synced,
    syncedCount,
    reloaded,
    reloadedCount,
    config: decodePiConfig(o.config),
  };
}

export async function fetchPiConfig(): Promise<PiConfig> {
  const raw = await get<unknown>(PI_CONFIG_PATH);
  const decoded = decodePiConfig(raw);
  if (!decoded) throw new Error("Pi configuration could not be read.");
  return decoded;
}

export async function savePiConfig(payload: PiConfigSavePayload): Promise<PiSaveResult> {
  const raw = await put<unknown>(PI_CONFIG_PATH, {
    providers: payload.providers,
    settings: payload.settings,
    reload: payload.reload ?? true,
  });
  return decodePiSaveResult(raw);
}

export async function syncPiLocalEngines(engineIds?: string[]): Promise<PiSyncResult> {
  const body = engineIds && engineIds.length > 0 ? { engineIds } : {};
  const raw = await post<unknown>(PI_SYNC_LOCAL_PATH, body);
  return decodePiSyncResult(raw);
}
