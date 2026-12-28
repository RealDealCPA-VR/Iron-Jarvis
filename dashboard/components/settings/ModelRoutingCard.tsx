"use client";

/**
 * Structured Model Routing & Context card (Settings › Models).
 *
 * Replaces raw JSON boxes with clear precedence + structured controls for:
 *   - Auto routing tiers (`routing_tiers_json`)
 *   - Step role overrides (`model_roles`)
 *   - Context window pins (`model_context_windows`) — also exported as
 *     `ContextWindowsCard` so every pin distinguishes pinned vs assumed windows
 *     and explains matching order (`provider::model`, then `model`, then `provider`).
 *   - Conversation compaction (`context_compaction`)
 *
 * Reads and updates the SettingsHome form state directly so edits participate
 * in the ONE Save bar and Undo journal (`PUT /settings/values`).
 */

import { useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Gauge, GitBranch } from "lucide-react";
import { get } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { providerDisplay } from "@/lib/onboarding";
import {
  ContextCompactionEditor,
  ContextWindowsEditor,
  ModelRolesEditor,
  RoutingTiersEditor,
  asNumberMap,
  asStringMap,
  formatTokens,
  parseCompaction,
  parseRoutingTiers,
} from "./StructuredRoutingEditors";

interface CatalogModelRow {
  provider?: string;
  model?: string;
  id?: string;
  available?: boolean;
}

const PRECEDENCE_STEPS = [
  { step: 1, title: "Local only", detail: "Per-chat switch or New chats start Local only" },
  { step: 2, title: "Role / task override", detail: "Step roles or coding-session folder defaults" },
  { step: 3, title: "Auto / Local-first", detail: "Prefer local when capable, tiers, and local ladder" },
  { step: 4, title: "Default AI & model", detail: "Default AI, default model, and strict pin" },
] as const;

export const MODEL_ROUTING_KEYS = [
  "routing_tiers_json",
  "model_roles",
  "model_context_windows",
  "context_compaction",
] as const;

export function ContextWindowsCard({
  defaultProvider,
  defaultModel,
  value,
  onChange,
}: {
  defaultProvider: string;
  defaultModel: string;
  value: unknown;
  onChange: (next: Record<string, number>) => void;
}) {
  const pins = asNumberMap(value);
  const activeKey = useMemo(() => {
    for (const k of [`${defaultProvider}::${defaultModel}`, defaultModel, defaultProvider]) {
      if (k && k in pins) return k;
    }
    return null;
  }, [pins, defaultProvider, defaultModel]);

  return (
    <div className="space-y-3" data-testid="context-windows-card">
      <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] px-3 py-2">
        <div className="flex flex-wrap items-baseline gap-x-2 text-[12px]">
          <span className="text-zinc-500">Your default route</span>
          <span
            className="text-zinc-300"
            title={defaultProvider ? `${defaultProvider}::${defaultModel}` : undefined}
          >
            {providerDisplay(defaultProvider) || "—"} /{" "}
            <span className="font-mono">{defaultModel || "—"}</span>
          </span>
          <span className="ml-auto">
            {activeKey ? (
              <span className="text-emerald-300" data-testid="context-window-status">
                {formatTokens(pins[activeKey])} pinned
              </span>
            ) : (
              <span className="text-amber-300" data-testid="context-window-status">
                32k assumed
              </span>
            )}
          </span>
        </div>
      </div>
      <ContextWindowsEditor
        value={pins}
        onChange={onChange}
        defaultProvider={defaultProvider}
        defaultModel={defaultModel}
        showMatchingOrder={false}
      />
      <p className="text-[11px] leading-relaxed text-zinc-500">
        Matching order for <code>model_context_windows</code>: <code>provider::model</code> first, then{" "}
        <code>model</code>, then <code>provider</code>.
      </p>
    </div>
  );
}

export function ModelRoutingCard({
  form,
  availableKeys,
  onChange,
}: {
  form: Record<string, unknown>;
  availableKeys: ReadonlySet<string>;
  onChange: (key: string, value: unknown) => void;
}) {
  const epoch = useDaemonEpoch();
  const [openSection, setOpenSection] = useState<string>("");
  const [modelSuggestions, setModelSuggestions] = useState<string[]>([]);

  const hasTiers = availableKeys.has("routing_tiers_json");
  const hasRoles = availableKeys.has("model_roles");
  const hasWindows = availableKeys.has("model_context_windows");
  const hasCompaction = availableKeys.has("context_compaction");
  const hasAny = hasTiers || hasRoles || hasWindows || hasCompaction;

  useEffect(() => {
    if (!hasAny) return;
    let alive = true;
    get<{ models?: CatalogModelRow[] }>("/models")
      .then((res) => {
        if (!alive) return;
        const seen = new Set<string>();
        const list: string[] = [];
        for (const m of res.models ?? []) {
          if (m.available === false) continue;
          const prov = String(m.provider || "").trim();
          const mod = String(m.model || m.id || "").trim();
          if (!mod || prov === "mock") continue;
          const label = prov ? `${prov}:${mod}` : mod;
          if (!seen.has(label)) {
            seen.add(label);
            list.push(label);
          }
        }
        setModelSuggestions(list);
      })
      .catch(() => {
        /* best-effort suggestions only */
      });
    return () => {
      alive = false;
    };
  }, [hasAny, epoch]);

  if (!hasAny) return null;

  const defaultProvider = String(form.default_provider ?? "");
  const defaultModel = String(form.default_model ?? "");
  const tierCount = Object.values(parseRoutingTiers(form.routing_tiers_json)).filter((v) => v.trim()).length;
  const roleCount = Object.values(asStringMap(form.model_roles)).filter((v) => v.trim()).length;
  const windowCount = Object.keys(asNumberMap(form.model_context_windows)).length;
  const compaction = parseCompaction(form.context_compaction);

  const toggle = (id: string) => setOpenSection((cur) => (cur === id ? "" : id));

  return (
    <section
      data-testid="model-routing-card"
      className="rounded-2xl border border-white/[0.06] bg-white/[0.015] p-3"
    >
      <div className="flex items-center gap-2">
        <GitBranch size={14} className="text-zinc-400" aria-hidden />
        <h3 className="text-[13px] font-medium text-zinc-100">How Iron Jarvis picks a model</h3>
      </div>

      {/* Clear visual precedence strip */}
      <ol
        data-testid="routing-precedence-strip"
        className="mt-2.5 grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4"
      >
        {PRECEDENCE_STEPS.map((s) => (
          <li
            key={s.step}
            className="rounded-xl border border-white/[0.06] bg-white/[0.02] px-2.5 py-2"
          >
            <div className="flex items-center gap-1.5 text-[11.5px] font-medium text-zinc-200">
              <span className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-accent/20 text-[10px] text-accent-soft">
                {s.step}
              </span>
              {s.title}
            </div>
            <p className="mt-0.5 text-[11px] leading-snug text-zinc-500">{s.detail}</p>
          </li>
        ))}
      </ol>

      <div className="mt-3 divide-y divide-white/[0.05] rounded-xl border border-white/[0.06]">
        {hasTiers && (
          <div>
            <button
              type="button"
              data-testid="routing-section-tiers"
              aria-expanded={openSection === "tiers"}
              onClick={() => toggle("tiers")}
              className="flex w-full items-center gap-2 px-3 py-2 text-left text-[12.5px] text-zinc-200 hover:bg-white/[0.02]"
            >
              {openSection === "tiers" ? <ChevronDown size={14} className="text-zinc-400" /> : <ChevronRight size={14} className="text-zinc-400" />}
              <span className="font-medium">Auto routing tiers</span>
              <span className="ml-auto text-[11.5px] text-zinc-500">
                {tierCount > 0 ? `${tierCount} set` : "Auto"}
              </span>
            </button>
            {openSection === "tiers" && (
              <div className="border-t border-white/[0.05] px-3 py-3">
                <RoutingTiersEditor
                  value={form.routing_tiers_json}
                  onChange={(v) => onChange("routing_tiers_json", v)}
                  modelSuggestions={modelSuggestions}
                />
              </div>
            )}
          </div>
        )}

        {hasRoles && (
          <div>
            <button
              type="button"
              data-testid="routing-section-roles"
              aria-expanded={openSection === "roles"}
              onClick={() => toggle("roles")}
              className="flex w-full items-center gap-2 px-3 py-2 text-left text-[12.5px] text-zinc-200 hover:bg-white/[0.02]"
            >
              {openSection === "roles" ? <ChevronDown size={14} className="text-zinc-400" /> : <ChevronRight size={14} className="text-zinc-400" />}
              <span className="font-medium">Step role overrides</span>
              <span className="ml-auto text-[11.5px] text-zinc-500">
                {roleCount > 0 ? `${roleCount} set` : "Default"}
              </span>
            </button>
            {openSection === "roles" && (
              <div className="border-t border-white/[0.05] px-3 py-3">
                <ModelRolesEditor
                  value={form.model_roles}
                  onChange={(v) => onChange("model_roles", v)}
                  modelSuggestions={modelSuggestions}
                />
              </div>
            )}
          </div>
        )}

        {hasWindows && (
          <div>
            <button
              type="button"
              data-testid="routing-section-windows"
              aria-expanded={openSection === "windows"}
              onClick={() => toggle("windows")}
              className="flex w-full items-center gap-2 px-3 py-2 text-left text-[12.5px] text-zinc-200 hover:bg-white/[0.02]"
            >
              {openSection === "windows" ? <ChevronDown size={14} className="text-zinc-400" /> : <ChevronRight size={14} className="text-zinc-400" />}
              <Gauge size={13} className="text-zinc-400" aria-hidden />
              <span className="font-medium">Context windows</span>
              <span className="ml-auto text-[11.5px] text-zinc-500">
                {windowCount > 0 ? `${windowCount} pinned` : "32k assumed"}
              </span>
            </button>
            {openSection === "windows" && (
              <div className="border-t border-white/[0.05] px-3 py-3">
                <ContextWindowsCard
                  defaultProvider={defaultProvider}
                  defaultModel={defaultModel}
                  value={form.model_context_windows}
                  onChange={(v) => onChange("model_context_windows", v)}
                />
              </div>
            )}
          </div>
        )}

        {hasCompaction && (
          <div>
            <button
              type="button"
              data-testid="routing-section-compaction"
              aria-expanded={openSection === "compaction"}
              onClick={() => toggle("compaction")}
              className="flex w-full items-center gap-2 px-3 py-2 text-left text-[12.5px] text-zinc-200 hover:bg-white/[0.02]"
            >
              {openSection === "compaction" ? <ChevronDown size={14} className="text-zinc-400" /> : <ChevronRight size={14} className="text-zinc-400" />}
              <span className="font-medium">Conversation compaction</span>
              <span className="ml-auto text-[11.5px] text-zinc-500">
                {compaction.enabled
                  ? `Suggest ${Math.round(compaction.suggest_at * 100)}% · Auto ${Math.round(compaction.auto_at * 100)}%`
                  : "Off"}
              </span>
            </button>
            {openSection === "compaction" && (
              <div className="border-t border-white/[0.05] px-3 py-3">
                <ContextCompactionEditor
                  value={form.context_compaction}
                  onChange={(v) => onChange("context_compaction", v)}
                />
              </div>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
