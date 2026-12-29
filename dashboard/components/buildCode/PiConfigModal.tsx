"use client";

/**
 * PiConfigModal (v1.798.0) — quiet modal for configuring Pi's custom providers,
 * models, local-engine sync, settings, and inspecting extensions/skills.
 *
 * Built on <Modal> (portal to document.body, Escape + backdrop dismiss, focus
 * trap & restore, body scroll lock, dark & light Mark theme contrast safe).
 * Only opens when the user explicitly clicks "Configure Pi".
 */

import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import {
  Check,
  ChevronDown,
  ChevronRight,
  FolderOpen,
  KeyRound,
  Loader2,
  Plus,
  RefreshCw,
  Server,
  Trash2,
  X,
} from "lucide-react";
import { ApiError } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { onTabListKeyDown } from "@/lib/tabListKeyDown";
import { Modal } from "@/components/Modal";
import { ToolMark } from "@/components/buildCode/ToolMark";
import {
  PI_API_OPTIONS,
  PI_THINKING_LEVELS,
  fetchPiConfig,
  isValidPiBaseUrl,
  packageEntryLabel,
  savePiConfig,
  syncPiLocalEngines,
  type PiConfig,
  type PiModelConfig,
  type PiProviderConfig,
  type PiProviderWrite,
  type PiSettings,
} from "@/lib/piConfig";

type PiTab = "providers" | "settings" | "resources";

interface ModelDraft {
  _key: string;
  id: string;
  name: string;
  reasoning: boolean;
  vision: boolean;
  contextWindow: string;
  maxTokens: string;
}

interface ProviderDraft {
  _key: string;
  id: string;
  baseUrl: string;
  api: string;
  hasApiKey: boolean;
  apiKeyInput: string;
  apiKeyEnv: string;
  initialApiKeyEnv: string;
  clearApiKey: boolean;
  models: ModelDraft[];
  expanded: boolean;
}

const TABS: readonly { id: PiTab; label: string }[] = [
  { id: "providers", label: "Providers & Models" },
  { id: "settings", label: "Settings" },
  { id: "resources", label: "Extensions & Skills" },
];

const QUIET_BTN =
  "inline-flex h-8 items-center gap-1.5 rounded-lg px-3 text-[13px] text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50";
const MAIN_BTN =
  "inline-flex h-8 items-center gap-1.5 rounded-lg border border-accent/30 bg-accent/[0.08] px-3 text-[13px] font-medium text-accent-soft transition-colors hover:bg-accent/[0.14] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50";
const SUBTLE_BTN =
  "inline-flex h-7 items-center gap-1.5 rounded-lg border border-white/[0.08] bg-white/[0.03] px-2.5 text-[12px] text-zinc-300 transition-colors hover:bg-white/[0.07] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50";
const INPUT =
  "w-full rounded-lg border border-white/[0.1] bg-ink-900 px-2.5 py-1.5 text-[12.5px] text-zinc-100 placeholder:text-zinc-500 focus-visible:border-accent/50 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/40 disabled:opacity-50";

let keyCounter = 0;
function nextKey(prefix: string): string {
  keyCounter += 1;
  return `${prefix}-${keyCounter}`;
}

function toProviderDrafts(providers: readonly PiProviderConfig[]): ProviderDraft[] {
  return providers.map((p, idx) => ({
    _key: nextKey("prov"),
    id: p.id,
    baseUrl: p.baseUrl,
    api: p.api || "openai-completions",
    hasApiKey: p.hasApiKey,
    apiKeyInput: "",
    apiKeyEnv: p.apiKeyEnv,
    initialApiKeyEnv: p.apiKeyEnv,
    clearApiKey: false,
    expanded: idx === 0,
    models: p.models.map((m) => ({
      _key: nextKey("mod"),
      id: m.id,
      name: m.name,
      reasoning: m.reasoning,
      vision: m.input.includes("image"),
      contextWindow: m.contextWindow !== null ? String(m.contextWindow) : "",
      maxTokens: m.maxTokens !== null ? String(m.maxTokens) : "",
    })),
  }));
}

function parseOptionalPositiveInt(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const n = Number(trimmed);
  return Number.isFinite(n) && n > 0 ? Math.round(n) : null;
}

function errorWords(e: unknown, fallback: string): string {
  if (e instanceof ApiError && e.message) return e.message;
  if (e instanceof Error && e.message) return e.message;
  return fallback;
}

export interface PiConfigModalProps {
  open: boolean;
  onClose: () => void;
  /** Invoked after Save & Reload or Sync Local succeeds so Build refreshes
   *  its tool and model list right away. */
  onSaved?: () => void;
}

export function PiConfigModal({ open, onClose, onSaved }: PiConfigModalProps) {
  const [tab, setTab] = useState<PiTab>("providers");
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [config, setConfig] = useState<PiConfig | null>(null);
  const [providers, setProviders] = useState<ProviderDraft[]>([]);
  const [settings, setSettings] = useState<PiSettings>({
    defaultProvider: "",
    defaultModel: "",
    defaultThinkingLevel: "",
    compaction: { enabled: true },
    packages: [],
  });
  const [newPackage, setNewPackage] = useState("");
  const [saving, setSaving] = useState(false);
  const [syncingId, setSyncingId] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const baseId = useId();
  const loadSeqRef = useRef(0);
  const openRef = useRef(open);
  openRef.current = open;
  const prevOpenRef = useRef(open);
  const openGenRef = useRef(0);
  const actionBusyRef = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      openGenRef.current += 1;
      actionBusyRef.current = false;
    };
  }, []);
  const epoch = useDaemonEpoch();
  const prevEpochRef = useRef(epoch);
  const tabIds = useMemo(() => TABS.map((t) => t.id), []);

  const applyConfig = useCallback((next: PiConfig) => {
    setConfig(next);
    setProviders(toProviderDrafts(next.providers));
    setSettings(next.settings);
  }, []);

  const load = useCallback(async () => {
    const seq = ++loadSeqRef.current;
    setLoading(true);
    setLoadError(null);
    setError(null);
    try {
      const got = await fetchPiConfig();
      if (seq !== loadSeqRef.current || !openRef.current || !mountedRef.current) return;
      applyConfig(got);
    } catch (e) {
      if (seq !== loadSeqRef.current || !openRef.current || !mountedRef.current) return;
      setLoadError(errorWords(e, "Pi configuration could not be loaded."));
    } finally {
      if (seq === loadSeqRef.current && openRef.current && mountedRef.current) setLoading(false);
    }
  }, [applyConfig]);

  useEffect(() => {
    if (prevOpenRef.current !== open) {
      prevOpenRef.current = open;
      openGenRef.current += 1;
      actionBusyRef.current = false;
      setSaving(false);
      setSyncingId(null);
    }
    if (!open) {
      loadSeqRef.current += 1;
      setLoading(false);
      return;
    }
    setTab("providers");
    setStatus(null);
    setError(null);
    setNewPackage("");
    void load();
  }, [open, load]);

  useEffect(() => {
    if (epoch === prevEpochRef.current) return;
    prevEpochRef.current = epoch;
    if (open && epoch > 0 && loadError && !config && !actionBusyRef.current) {
      void load();
    }
  }, [epoch, open, loadError, config, load]);

  const busy = saving || syncingId !== null;

  const providerIds = useMemo(
    () => providers.map((p) => p.id.trim()).filter(Boolean),
    [providers],
  );
  const defaultProviderModels = useMemo(() => {
    const match = providers.find((p) => p.id.trim() === settings.defaultProvider.trim());
    return match ? match.models.map((m) => m.id.trim()).filter(Boolean) : [];
  }, [providers, settings.defaultProvider]);

  if (!open) return null;

  function addProvider() {
    setStatus(null);
    setError(null);
    setProviders((cur) => [
      ...cur,
      {
        _key: nextKey("prov"),
        id: "",
        baseUrl: "",
        api: "openai-completions",
        hasApiKey: false,
        apiKeyInput: "",
        apiKeyEnv: "",
        initialApiKeyEnv: "",
        clearApiKey: false,
        models: [],
        expanded: true,
      },
    ]);
  }

  function updateProvider(key: string, patch: Partial<ProviderDraft>) {
    setStatus(null);
    setProviders((cur) => cur.map((p) => (p._key === key ? { ...p, ...patch } : p)));
  }

  function removeProvider(key: string) {
    setStatus(null);
    setProviders((cur) => cur.filter((p) => p._key !== key));
  }

  function addModel(providerKey: string) {
    setStatus(null);
    setProviders((cur) =>
      cur.map((p) =>
        p._key === providerKey
          ? {
              ...p,
              expanded: true,
              models: [
                ...p.models,
                {
                  _key: nextKey("mod"),
                  id: "",
                  name: "",
                  reasoning: false,
                  vision: false,
                  contextWindow: "128000",
                  maxTokens: "16384",
                },
              ],
            }
          : p,
      ),
    );
  }

  function updateModel(providerKey: string, modelKey: string, patch: Partial<ModelDraft>) {
    setStatus(null);
    setProviders((cur) =>
      cur.map((p) =>
        p._key === providerKey
          ? { ...p, models: p.models.map((m) => (m._key === modelKey ? { ...m, ...patch } : m)) }
          : p,
      ),
    );
  }

  function removeModel(providerKey: string, modelKey: string) {
    setStatus(null);
    setProviders((cur) =>
      cur.map((p) =>
        p._key === providerKey
          ? { ...p, models: p.models.filter((m) => m._key !== modelKey) }
          : p,
      ),
    );
  }

  function addPackage() {
    const trimmed = newPackage.trim();
    if (!trimmed) return;
    if (settings.packages.some((x) => packageEntryLabel(x) === trimmed)) {
      setNewPackage("");
      return;
    }
    setStatus(null);
    setSettings((cur) => ({ ...cur, packages: [...cur.packages, trimmed] }));
    setNewPackage("");
  }

  function removePackage(index: number) {
    setStatus(null);
    setSettings((cur) => ({ ...cur, packages: cur.packages.filter((_, i) => i !== index) }));
  }

  async function handleSyncLocal(engineId?: string) {
    if (actionBusyRef.current || busy) return;
    actionBusyRef.current = true;
    const gen = openGenRef.current;
    setSyncingId(engineId ?? "__all__");
    setStatus(null);
    setError(null);
    try {
      const res = await syncPiLocalEngines(engineId ? [engineId] : undefined);
      if (!mountedRef.current || !openRef.current || openGenRef.current !== gen) return;
      if (res.config) applyConfig(res.config);
      const count = res.syncedCount;
      const names = res.synced.length > 0 ? res.synced.join(", ") : `${count} local ${count === 1 ? "engine" : "engines"}`;
      setStatus(
        count > 0
          ? res.reloaded
            ? `Synced ${names} and reloaded Pi.`
            : `Synced ${names}.`
          : "Local engines are already up to date.",
      );
      onSaved?.();
    } catch (e) {
      if (!mountedRef.current || !openRef.current || openGenRef.current !== gen) return;
      setError(errorWords(e, "Local engines could not be synced."));
    } finally {
      if (openGenRef.current === gen) {
        actionBusyRef.current = false;
        if (mountedRef.current) setSyncingId(null);
      }
    }
  }

  async function handleSave() {
    if (actionBusyRef.current || busy) return;
    setStatus(null);
    setError(null);

    const seen = new Set<string>();
    const serialized: PiProviderWrite[] = [];
    for (let i = 0; i < providers.length; i += 1) {
      const p = providers[i];
      const id = p.id.trim();
      const baseUrl = p.baseUrl.trim();
      if (!id) {
        setTab("providers");
        setError(`Provider #${i + 1} needs an ID.`);
        return;
      }
      if (seen.has(id)) {
        setTab("providers");
        setError(`Duplicate provider ID "${id}".`);
        return;
      }
      seen.add(id);
      if (!isValidPiBaseUrl(baseUrl)) {
        setTab("providers");
        setError(`Provider "${id}" needs a valid http:// or https:// base URL.`);
        return;
      }
      const models: PiModelConfig[] = [];
      for (const m of p.models) {
        const mid = m.id.trim();
        if (!mid) {
          setTab("providers");
          setError(`A model under "${id}" is missing its model ID.`);
          return;
        }
        models.push({
          id: mid,
          name: m.name.trim() || mid,
          reasoning: m.reasoning,
          input: m.vision ? ["text", "image"] : ["text"],
          contextWindow: parseOptionalPositiveInt(m.contextWindow),
          maxTokens: parseOptionalPositiveInt(m.maxTokens),
        });
      }
      const typedKey = p.apiKeyInput.trim();
      const typedEnv = p.apiKeyEnv.trim();
      const clearedEnv = Boolean(p.initialApiKeyEnv) && !typedEnv && !typedKey;
      const shouldClearKey = (p.clearApiKey || clearedEnv) && !typedKey && !typedEnv;
      const item: PiProviderWrite = {
        id,
        baseUrl,
        api: p.api.trim() || "openai-completions",
        apiKeyEnv: typedEnv,
        models,
      };
      if (typedKey) {
        item.apiKey = typedKey;
      } else if (shouldClearKey) {
        item.clearApiKey = true;
      }
      serialized.push(item);
    }

    actionBusyRef.current = true;
    const gen = openGenRef.current;
    setSaving(true);
    try {
      const res = await savePiConfig({
        providers: serialized,
        settings: {
          defaultProvider: settings.defaultProvider.trim(),
          defaultModel: settings.defaultModel.trim(),
          defaultThinkingLevel: settings.defaultThinkingLevel.trim(),
          compaction: settings.compaction,
          packages: settings.packages,
        },
        reload: true,
      });
      if (!mountedRef.current || !openRef.current || openGenRef.current !== gen) return;
      if (res.config) {
        applyConfig(res.config);
      } else {
        // Clear entered secrets from local input state even if config wasn't echoed.
        setProviders((cur) =>
          cur.map((p) => {
            const typedKey = p.apiKeyInput.trim();
            const typedEnv = p.apiKeyEnv.trim();
            const clearedEnv = Boolean(p.initialApiKeyEnv) && !typedEnv && !typedKey;
            const cleared = (p.clearApiKey || clearedEnv) && !typedKey && !typedEnv;
            return {
              ...p,
              hasApiKey: cleared ? false : p.hasApiKey || Boolean(typedKey || typedEnv),
              initialApiKeyEnv: typedEnv,
              clearApiKey: false,
              apiKeyInput: "",
            };
          }),
        );
      }
      setStatus(res.reloaded ? "Saved and reloaded Pi." : "Saved Pi configuration.");
      onSaved?.();
    } catch (e) {
      if (!mountedRef.current || !openRef.current || openGenRef.current !== gen) return;
      setError(errorWords(e, "Pi configuration could not be saved."));
    } finally {
      if (openGenRef.current === gen) {
        actionBusyRef.current = false;
        if (mountedRef.current) setSaving(false);
      }
    }
  }

  return (
    <Modal
      label="Configure Pi"
      onClose={onClose}
      busy={busy}
      className="w-full max-w-3xl"
      testId="pi-config-modal"
    >
      {/* Header */}
      <div className="flex shrink-0 items-center justify-between gap-3 border-b border-white/[0.08] px-5 py-4">
        <div className="flex min-w-0 items-center gap-2.5">
          <ToolMark id="pi" size={18} className="shrink-0" />
          <div className="min-w-0">
            <h2 className="text-[15px] font-medium text-zinc-100">Configure Pi</h2>
            {config?.agent_dir ? (
              <p
                data-testid="pi-config-agent-dir"
                className="truncate font-mono text-[11px] text-zinc-500"
                title={config.agent_dir}
              >
                {config.agent_dir}
              </p>
            ) : null}
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          disabled={busy}
          aria-label="Close"
          data-testid="pi-config-x"
          className="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-50"
        >
          <X size={15} />
        </button>
      </div>

      {/* Tabs */}
      <div
        role="tablist"
        aria-label="Pi configuration sections"
        className="flex shrink-0 items-center gap-1 border-b border-white/[0.06] px-5 pt-2"
      >
        {TABS.map((t) => {
          const selected = tab === t.id;
          return (
            <button
              key={t.id}
              type="button"
              role="tab"
              id={`${baseId}-tab-${t.id}`}
              aria-selected={selected}
              aria-controls={`${baseId}-panel-${t.id}`}
              tabIndex={selected ? 0 : -1}
              data-testid={`pi-config-tab-${t.id}`}
              onClick={() => setTab(t.id)}
              onKeyDown={(e) => onTabListKeyDown(e, tabIds, tab, setTab)}
              className={`border-b-2 px-3 pb-2.5 pt-1 text-[13px] transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
                selected
                  ? "border-accent font-medium text-zinc-100"
                  : "border-transparent text-zinc-500 hover:text-zinc-200"
              }`}
            >
              {t.label}
            </button>
          );
        })}
      </div>

      {/* Body */}
      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
        {loading ? (
          <div data-testid="pi-config-loading" className="flex items-center gap-2 py-10 text-[13px] text-zinc-400">
            <Loader2 size={15} className="animate-spin" aria-hidden="true" />
            Reading Pi configuration…
          </div>
        ) : loadError && !config ? (
          <div data-testid="pi-config-load-error" className="space-y-3 py-8">
            <p role="alert" className="text-[13px] text-tone-danger">
              {loadError}
            </p>
            <button type="button" onClick={() => void load()} className={SUBTLE_BTN}>
              <RefreshCw size={12} aria-hidden="true" /> Try again
            </button>
          </div>
        ) : (
          <>
            {/* Tab 1: Providers & Models */}
            {tab === "providers" ? (
              <div
                id={`${baseId}-panel-providers`}
                role="tabpanel"
                aria-labelledby={`${baseId}-tab-providers`}
                className="space-y-5"
              >
                {/* Import from Local Engines */}
                <section
                  data-testid="pi-config-local-engines"
                  className="rounded-xl border border-white/[0.08] bg-ink-900/50 p-3.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Server size={14} aria-hidden="true" className="text-accent-soft" />
                      <h3 className="text-[13px] font-medium text-zinc-100">Import from Local Engines</h3>
                    </div>
                    {(config?.localEngines.length ?? 0) > 0 ? (
                      <button
                        type="button"
                        data-testid="pi-config-sync-all"
                        disabled={busy}
                        onClick={() => void handleSyncLocal()}
                        className={MAIN_BTN}
                      >
                        {syncingId === "__all__" ? (
                          <Loader2 size={13} className="animate-spin" aria-hidden="true" />
                        ) : (
                          <RefreshCw size={13} aria-hidden="true" />
                        )}
                        Sync all local engines
                      </button>
                    ) : null}
                  </div>
                  <p className="mt-1 text-[12px] text-zinc-500">
                    Sync detected Iron Jarvis local model servers into Pi&apos;s <span className="font-mono">models.json</span> without removing your custom providers.
                  </p>
                  {(config?.localEngines.length ?? 0) === 0 ? (
                    <p data-testid="pi-config-no-local-engines" className="mt-2.5 text-[12px] text-zinc-500">
                      No running local engines detected right now (such as oMLX, vLLM, TensorFold, or Strata).
                    </p>
                  ) : (
                    <ul className="mt-3 space-y-2">
                      {config!.localEngines.map((eng) => (
                        <li
                          key={eng.id}
                          data-testid={`pi-local-engine-${eng.id}`}
                          className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-white/[0.06] bg-ink-850/70 px-3 py-2"
                        >
                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="text-[13px] font-medium text-zinc-200">{eng.label}</span>
                              <span className="rounded-md bg-white/[0.05] px-1.5 py-0.5 font-mono text-[11px] text-zinc-400">
                                {eng.models.length} {eng.models.length === 1 ? "model" : "models"}
                              </span>
                            </div>
                            <p className="truncate font-mono text-[11px] text-zinc-500" title={eng.baseUrl}>
                              {eng.baseUrl}
                            </p>
                          </div>
                          <button
                            type="button"
                            data-testid={`pi-config-sync-${eng.id}`}
                            disabled={busy}
                            onClick={() => void handleSyncLocal(eng.id)}
                            className={SUBTLE_BTN}
                          >
                            {syncingId === eng.id ? (
                              <Loader2 size={12} className="animate-spin" aria-hidden="true" />
                            ) : (
                              <RefreshCw size={12} aria-hidden="true" />
                            )}
                            Sync
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                </section>

                {/* Custom Providers (models.json) */}
                <section data-testid="pi-config-providers-list" className="space-y-3">
                  <div className="flex items-center justify-between gap-2">
                    <div>
                      <h3 className="text-[13px] font-medium text-zinc-100">Custom providers</h3>
                      <p className="text-[12px] text-zinc-500">
                        Stored in <span className="font-mono">models.json</span> inside Pi&apos;s agent folder.
                      </p>
                    </div>
                    <button
                      type="button"
                      data-testid="pi-config-add-provider"
                      disabled={busy}
                      onClick={addProvider}
                      className={SUBTLE_BTN}
                    >
                      <Plus size={12} aria-hidden="true" /> Add provider
                    </button>
                  </div>

                  {providers.length === 0 ? (
                    <p data-testid="pi-config-no-providers" className="rounded-xl border border-white/[0.06] px-4 py-6 text-center text-[12.5px] text-zinc-500">
                      No custom providers configured yet. Add a provider or sync a local engine above.
                    </p>
                  ) : (
                    <div className="space-y-2.5">
                      {providers.map((p, pIdx) => {
                        const urlInvalid = p.baseUrl.trim().length > 0 && !isValidPiBaseUrl(p.baseUrl);
                        const hasCustomApi =
                          p.api.trim().length > 0 && !PI_API_OPTIONS.some((o) => o.value === p.api);
                        return (
                          <div
                            key={p._key}
                            data-testid={`pi-provider-card-${pIdx}`}
                            className="rounded-xl border border-white/[0.08] bg-ink-900/40"
                          >
                            <div className="flex items-center gap-2 px-3 py-2.5">
                              <button
                                type="button"
                                aria-expanded={p.expanded}
                                onClick={() => updateProvider(p._key, { expanded: !p.expanded })}
                                className="flex min-w-0 flex-1 items-center gap-2 text-left focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 rounded-md"
                              >
                                {p.expanded ? (
                                  <ChevronDown size={14} className="shrink-0 text-zinc-500" aria-hidden="true" />
                                ) : (
                                  <ChevronRight size={14} className="shrink-0 text-zinc-500" aria-hidden="true" />
                                )}
                                <span className="truncate font-mono text-[13px] font-medium text-zinc-200">
                                  {p.id.trim() || "New provider"}
                                </span>
                                {p.baseUrl.trim() ? (
                                  <span className="hidden truncate font-mono text-[11px] text-zinc-500 sm:inline">
                                    {p.baseUrl.trim()}
                                  </span>
                                ) : null}
                              </button>
                              {p.hasApiKey && !p.clearApiKey ? (
                                <span className="inline-flex shrink-0 items-center gap-1">
                                  <span
                                    data-testid={`pi-provider-key-saved-${pIdx}`}
                                    className="inline-flex items-center gap-1 rounded-md border border-tone-success/25 bg-tone-success/10 px-1.5 py-0.5 text-[11px] text-tone-success"
                                  >
                                    <KeyRound size={10} aria-hidden="true" /> Saved
                                  </span>
                                  <button
                                    type="button"
                                    data-testid={`pi-provider-key-clear-${pIdx}`}
                                    disabled={busy}
                                    title="Remove saved API key on save"
                                    onClick={() =>
                                      updateProvider(p._key, { clearApiKey: true, apiKeyInput: "", apiKeyEnv: "" })
                                    }
                                    className="rounded-md px-1.5 py-0.5 text-[11px] text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 disabled:opacity-50"
                                  >
                                    Clear
                                  </button>
                                </span>
                              ) : p.clearApiKey ? (
                                <span className="inline-flex shrink-0 items-center gap-1">
                                  <span
                                    data-testid={`pi-provider-key-clearing-${pIdx}`}
                                    className="rounded-md border border-tone-warn/30 bg-tone-warn/10 px-1.5 py-0.5 text-[11px] text-tone-warn"
                                  >
                                    Will clear
                                  </span>
                                  <button
                                    type="button"
                                    data-testid={`pi-provider-key-keep-${pIdx}`}
                                    disabled={busy}
                                    onClick={() =>
                                      updateProvider(p._key, { clearApiKey: false, apiKeyEnv: p.initialApiKeyEnv })
                                    }
                                    className="rounded-md px-1.5 py-0.5 text-[11px] text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 disabled:opacity-50"
                                  >
                                    Keep
                                  </button>
                                </span>
                              ) : null}
                              <span className="shrink-0 text-[11px] text-zinc-500">
                                {p.models.length} {p.models.length === 1 ? "model" : "models"}
                              </span>
                              <button
                                type="button"
                                data-testid={`pi-provider-remove-${pIdx}`}
                                aria-label={`Remove provider ${p.id.trim() || pIdx + 1}`}
                                disabled={busy}
                                onClick={() => removeProvider(p._key)}
                                className="grid h-7 w-7 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-tone-danger/15 hover:text-tone-danger disabled:opacity-50"
                              >
                                <Trash2 size={13} aria-hidden="true" />
                              </button>
                            </div>

                            {p.expanded ? (
                              <div className="space-y-3 border-t border-white/[0.06] px-3.5 pb-3.5 pt-3">
                                <div className="grid gap-3 sm:grid-cols-3">
                                  <label className="block space-y-1">
                                    <span className="text-[11.5px] text-zinc-400">Provider ID</span>
                                    <input
                                      type="text"
                                      data-testid={`pi-provider-id-${pIdx}`}
                                      value={p.id}
                                      onChange={(e) => updateProvider(p._key, { id: e.target.value })}
                                      placeholder="e.g. omlx"
                                      className={INPUT}
                                    />
                                  </label>
                                  <label className="block space-y-1 sm:col-span-2">
                                    <span className="text-[11.5px] text-zinc-400">Base URL</span>
                                    <input
                                      type="url"
                                      data-testid={`pi-provider-url-${pIdx}`}
                                      value={p.baseUrl}
                                      onChange={(e) => updateProvider(p._key, { baseUrl: e.target.value })}
                                      placeholder="http://127.0.0.1:8000/v1"
                                      className={INPUT}
                                    />
                                    {urlInvalid ? (
                                      <span className="block text-[11px] text-tone-danger">
                                        Use an http:// or https:// address.
                                      </span>
                                    ) : null}
                                  </label>
                                </div>

                                <div className="grid gap-3 sm:grid-cols-3">
                                  <label className="block space-y-1">
                                    <span className="text-[11.5px] text-zinc-400">API format</span>
                                    <select
                                      data-testid={`pi-provider-api-${pIdx}`}
                                      value={p.api}
                                      onChange={(e) => updateProvider(p._key, { api: e.target.value })}
                                      className={INPUT}
                                    >
                                      {PI_API_OPTIONS.map((opt) => (
                                        <option key={opt.value} value={opt.value}>
                                          {opt.label}
                                        </option>
                                      ))}
                                      {hasCustomApi ? <option value={p.api}>{p.api}</option> : null}
                                    </select>
                                  </label>
                                  <label className="block space-y-1">
                                    <span className="text-[11.5px] text-zinc-400">
                                      API key {p.hasApiKey && !p.clearApiKey ? "(saved)" : "(optional)"}
                                    </span>
                                    <input
                                      type="password"
                                      autoComplete="off"
                                      data-testid={`pi-provider-apikey-${pIdx}`}
                                      value={p.apiKeyInput}
                                      onChange={(e) =>
                                        updateProvider(p._key, {
                                          apiKeyInput: e.target.value,
                                          ...(e.target.value.trim() ? { clearApiKey: false } : {}),
                                        })
                                      }
                                      placeholder={
                                        p.hasApiKey && !p.clearApiKey
                                          ? "Leave blank to keep saved key"
                                          : "Enter API key"
                                      }
                                      className={INPUT}
                                    />
                                  </label>
                                  <label className="block space-y-1">
                                    <span className="text-[11.5px] text-zinc-400">API key env var</span>
                                    <input
                                      type="text"
                                      data-testid={`pi-provider-apikeyenv-${pIdx}`}
                                      value={p.apiKeyEnv}
                                      onChange={(e) =>
                                        updateProvider(p._key, {
                                          apiKeyEnv: e.target.value,
                                          ...(e.target.value.trim() ? { clearApiKey: false } : {}),
                                        })
                                      }
                                      placeholder="e.g. OPENAI_API_KEY"
                                      className={INPUT}
                                    />
                                  </label>
                                </div>

                                {/* Models inside this provider */}
                                <div className="space-y-2 pt-1">
                                  <div className="flex items-center justify-between gap-2">
                                    <span className="text-[12px] font-medium text-zinc-300">Models</span>
                                    <button
                                      type="button"
                                      data-testid={`pi-provider-add-model-${pIdx}`}
                                      disabled={busy}
                                      onClick={() => addModel(p._key)}
                                      className={SUBTLE_BTN}
                                    >
                                      <Plus size={11} aria-hidden="true" /> Add model
                                    </button>
                                  </div>
                                  {p.models.length === 0 ? (
                                    <p className="text-[12px] text-zinc-500">
                                      No models listed for this provider yet.
                                    </p>
                                  ) : (
                                    <div className="space-y-2">
                                      {p.models.map((m, mIdx) => (
                                        <div
                                          key={m._key}
                                          data-testid={`pi-model-row-${pIdx}-${mIdx}`}
                                          className="space-y-2 rounded-lg border border-white/[0.06] bg-ink-850/60 p-2.5"
                                        >
                                          <div className="grid gap-2 sm:grid-cols-[1fr_1fr_auto]">
                                            <label className="block space-y-0.5">
                                              <span className="text-[11px] text-zinc-500">Model ID</span>
                                              <input
                                                type="text"
                                                data-testid={`pi-model-id-${pIdx}-${mIdx}`}
                                                value={m.id}
                                                onChange={(e) => updateModel(p._key, m._key, { id: e.target.value })}
                                                placeholder="model-id"
                                                className={INPUT}
                                              />
                                            </label>
                                            <label className="block space-y-0.5">
                                              <span className="text-[11px] text-zinc-500">Display name</span>
                                              <input
                                                type="text"
                                                data-testid={`pi-model-name-${pIdx}-${mIdx}`}
                                                value={m.name}
                                                onChange={(e) => updateModel(p._key, m._key, { name: e.target.value })}
                                                placeholder="Display name"
                                                className={INPUT}
                                              />
                                            </label>
                                            <div className="flex items-end">
                                              <button
                                                type="button"
                                                data-testid={`pi-model-remove-${pIdx}-${mIdx}`}
                                                aria-label={`Remove model ${m.id.trim() || mIdx + 1}`}
                                                disabled={busy}
                                                onClick={() => removeModel(p._key, m._key)}
                                                className="grid h-8 w-8 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-tone-danger/15 hover:text-tone-danger disabled:opacity-50"
                                              >
                                                <Trash2 size={13} aria-hidden="true" />
                                              </button>
                                            </div>
                                          </div>
                                          <div className="flex flex-wrap items-center gap-3">
                                            <label className="flex items-center gap-1.5 text-[11.5px] text-zinc-400">
                                              <span>Context</span>
                                              <input
                                                type="number"
                                                min={1024}
                                                placeholder="128000"
                                                data-testid={`pi-model-context-${pIdx}-${mIdx}`}
                                                value={m.contextWindow}
                                                onChange={(e) =>
                                                  updateModel(p._key, m._key, { contextWindow: e.target.value })
                                                }
                                                className="w-24 rounded-md border border-white/[0.1] bg-ink-900 px-2 py-1 font-mono text-[11.5px] text-zinc-200"
                                              />
                                            </label>
                                            <label className="flex items-center gap-1.5 text-[11.5px] text-zinc-400">
                                              <span>Max tokens</span>
                                              <input
                                                type="number"
                                                min={256}
                                                placeholder="16384"
                                                data-testid={`pi-model-maxtokens-${pIdx}-${mIdx}`}
                                                value={m.maxTokens}
                                                onChange={(e) =>
                                                  updateModel(p._key, m._key, { maxTokens: e.target.value })
                                                }
                                                className="w-24 rounded-md border border-white/[0.1] bg-ink-900 px-2 py-1 font-mono text-[11.5px] text-zinc-200"
                                              />
                                            </label>
                                            <label className="flex cursor-pointer items-center gap-1.5 text-[12px] text-zinc-300">
                                              <input
                                                type="checkbox"
                                                data-testid={`pi-model-reasoning-${pIdx}-${mIdx}`}
                                                checked={m.reasoning}
                                                onChange={(e) =>
                                                  updateModel(p._key, m._key, { reasoning: e.target.checked })
                                                }
                                              />
                                              Reasoning
                                            </label>
                                            <label className="flex cursor-pointer items-center gap-1.5 text-[12px] text-zinc-300">
                                              <input
                                                type="checkbox"
                                                data-testid={`pi-model-vision-${pIdx}-${mIdx}`}
                                                checked={m.vision}
                                                onChange={(e) =>
                                                  updateModel(p._key, m._key, { vision: e.target.checked })
                                                }
                                              />
                                              Vision
                                            </label>
                                          </div>
                                        </div>
                                      ))}
                                    </div>
                                  )}
                                </div>
                              </div>
                            ) : null}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </section>
              </div>
            ) : null}

            {/* Tab 2: Settings */}
            {tab === "settings" ? (
              <div
                id={`${baseId}-panel-settings`}
                role="tabpanel"
                aria-labelledby={`${baseId}-tab-settings`}
                className="space-y-4"
              >
                <div className="grid gap-3 sm:grid-cols-2">
                  <label className="block space-y-1">
                    <span className="text-[12px] text-zinc-400">Default provider</span>
                    <input
                      type="text"
                      list={`${baseId}-providers-dl`}
                      data-testid="pi-settings-default-provider"
                      value={settings.defaultProvider}
                      onChange={(e) => {
                        setStatus(null);
                        setSettings((cur) => ({ ...cur, defaultProvider: e.target.value }));
                      }}
                      placeholder="e.g. anthropic or omlx"
                      className={INPUT}
                    />
                    <datalist id={`${baseId}-providers-dl`}>
                      {providerIds.map((pid) => (
                        <option key={pid} value={pid} />
                      ))}
                    </datalist>
                  </label>
                  <label className="block space-y-1">
                    <span className="text-[12px] text-zinc-400">Default model</span>
                    <input
                      type="text"
                      list={`${baseId}-models-dl`}
                      data-testid="pi-settings-default-model"
                      value={settings.defaultModel}
                      onChange={(e) => {
                        setStatus(null);
                        setSettings((cur) => ({ ...cur, defaultModel: e.target.value }));
                      }}
                      placeholder="e.g. qwen3-coder"
                      className={INPUT}
                    />
                    <datalist id={`${baseId}-models-dl`}>
                      {defaultProviderModels.map((mid) => (
                        <option key={mid} value={mid} />
                      ))}
                    </datalist>
                  </label>
                </div>

                <label className="block max-w-xs space-y-1">
                  <span className="text-[12px] text-zinc-400">Default thinking level</span>
                  <select
                    data-testid="pi-settings-thinking"
                    value={settings.defaultThinkingLevel}
                    onChange={(e) => {
                      setStatus(null);
                      setSettings((cur) => ({ ...cur, defaultThinkingLevel: e.target.value }));
                    }}
                    className={INPUT}
                  >
                    {PI_THINKING_LEVELS.map((lvl) => (
                      <option key={lvl.value || "default"} value={lvl.value}>
                        {lvl.label}
                      </option>
                    ))}
                    {settings.defaultThinkingLevel &&
                    !PI_THINKING_LEVELS.some((lvl) => lvl.value === settings.defaultThinkingLevel) ? (
                      <option value={settings.defaultThinkingLevel}>{settings.defaultThinkingLevel}</option>
                    ) : null}
                  </select>
                </label>

                <label className="flex cursor-pointer items-start gap-2.5 rounded-xl border border-white/[0.08] bg-ink-900/40 px-3.5 py-2.5">
                  <input
                    type="checkbox"
                    data-testid="pi-settings-compaction"
                    checked={settings.compaction.enabled}
                    onChange={(e) => {
                      setStatus(null);
                      setSettings((cur) => ({
                        ...cur,
                        compaction: { ...cur.compaction, enabled: e.target.checked },
                      }));
                    }}
                    className="mt-0.5"
                  />
                  <span>
                    <span className="block text-[13px] text-zinc-200">Automatic compaction</span>
                    <span className="block text-[12px] text-zinc-500">
                      Let Pi summarize older turns automatically when a long conversation nears its limit.
                    </span>
                  </span>
                </label>

                <div className="space-y-2">
                  <span className="block text-[12px] text-zinc-400">Packages</span>
                  <div className="flex gap-2">
                    <input
                      type="text"
                      data-testid="pi-settings-package-input"
                      value={newPackage}
                      onChange={(e) => setNewPackage(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                        if (e.key === "Enter") {
                          e.preventDefault();
                          addPackage();
                        }
                      }}
                      placeholder="e.g. npm:@scope/pi-tools"
                      className={INPUT}
                    />
                    <button
                      type="button"
                      data-testid="pi-settings-package-add"
                      disabled={busy || !newPackage.trim()}
                      onClick={addPackage}
                      className={SUBTLE_BTN}
                    >
                      <Plus size={12} aria-hidden="true" /> Add
                    </button>
                  </div>
                  {settings.packages.length === 0 ? (
                    <p className="text-[12px] text-zinc-500">No packages listed.</p>
                  ) : (
                    <ul data-testid="pi-settings-packages-list" className="space-y-1.5">
                      {settings.packages.map((pkg, pkgIdx) => {
                        const label = packageEntryLabel(pkg);
                        return (
                          <li
                            key={`${pkgIdx}:${label}`}
                            className="flex items-center justify-between gap-2 rounded-lg border border-white/[0.06] bg-ink-900/40 px-3 py-1.5 text-[12.5px] text-zinc-200"
                          >
                            <span className="min-w-0 truncate font-mono">{label}</span>
                            <button
                              type="button"
                              aria-label={`Remove package ${label}`}
                              disabled={busy}
                              onClick={() => removePackage(pkgIdx)}
                              className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-tone-danger/15 hover:text-tone-danger disabled:opacity-50"
                            >
                              <Trash2 size={12} aria-hidden="true" />
                            </button>
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </div>
              </div>
            ) : null}

            {/* Tab 3: Extensions & Skills */}
            {tab === "resources" ? (
              <div
                id={`${baseId}-panel-resources`}
                role="tabpanel"
                aria-labelledby={`${baseId}-tab-resources`}
                className="space-y-4"
              >
                <p className="text-[12.5px] text-zinc-500">
                  Read-only overview of resources found in{" "}
                  <span className="font-mono text-zinc-300">{config?.agent_dir || "~/.pi/agent"}</span>.
                </p>

                <div className="flex items-center justify-between rounded-xl border border-white/[0.08] bg-ink-900/40 px-3.5 py-2.5">
                  <div className="flex items-center gap-2 text-[13px] text-zinc-200">
                    <FolderOpen size={14} aria-hidden="true" className="text-zinc-500" />
                    <span className="font-mono">APPEND_SYSTEM.md</span>
                  </div>
                  <span
                    data-testid="pi-resource-append-system"
                    className={`inline-flex items-center gap-1 text-[12px] ${
                      config?.resources.hasAppendSystem ? "text-tone-success" : "text-zinc-500"
                    }`}
                  >
                    {config?.resources.hasAppendSystem ? (
                      <>
                        <Check size={12} aria-hidden="true" /> Present
                      </>
                    ) : (
                      "Not present"
                    )}
                  </span>
                </div>

                <ResourceGroup
                  title="Extensions"
                  items={config?.resources.extensions ?? []}
                  testId="pi-resources-extensions"
                />
                <ResourceGroup
                  title="Skills"
                  items={config?.resources.skills ?? []}
                  testId="pi-resources-skills"
                />
                <ResourceGroup
                  title="Prompts"
                  items={config?.resources.prompts ?? []}
                  testId="pi-resources-prompts"
                />
              </div>
            ) : null}
          </>
        )}
      </div>

      {/* Footer */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-t border-white/[0.08] px-5 py-3.5">
        <div className="min-w-0 flex-1 text-[12px]">
          {error ? (
            <p role="alert" data-testid="pi-config-error" className="text-tone-danger">
              {error}
            </p>
          ) : status ? (
            <p role="status" data-testid="pi-config-status" className="text-tone-success">
              {status}
            </p>
          ) : null}
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            data-testid="pi-config-close"
            disabled={busy}
            onClick={onClose}
            className={QUIET_BTN}
          >
            Close
          </button>
          <button
            type="button"
            data-testid="pi-config-save"
            disabled={busy || loading || !config}
            onClick={() => void handleSave()}
            className={MAIN_BTN}
          >
            {saving ? <Loader2 size={13} className="animate-spin" aria-hidden="true" /> : null}
            {saving ? "Saving…" : "Save & Reload"}
          </button>
        </div>
      </div>
    </Modal>
  );
}

function ResourceGroup({
  title,
  items,
  testId,
}: {
  title: string;
  items: readonly string[];
  testId: string;
}) {
  return (
    <section data-testid={testId} className="space-y-1.5">
      <h3 className="text-[12px] font-medium text-zinc-400">
        {title} ({items.length})
      </h3>
      {items.length === 0 ? (
        <p className="text-[12px] text-zinc-500">None found.</p>
      ) : (
        <ul className="space-y-1">
          {items.map((name) => (
            <li
              key={name}
              className="rounded-lg border border-white/[0.06] bg-ink-900/40 px-3 py-1.5 font-mono text-[12px] text-zinc-300"
            >
              {name}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export default PiConfigModal;
