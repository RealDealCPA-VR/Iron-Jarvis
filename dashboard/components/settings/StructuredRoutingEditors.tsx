"use client";

/**
 * Structured editors replacing the five raw JSON textareas in Settings:
 *   - routing_tiers_json    (JSON string: {light, standard, heavy})
 *   - model_roles           (dict: role -> "provider:model" | "model")
 *   - model_context_windows (dict: "provider::model" | "model" | "provider" -> tokens)
 *   - context_compaction    (dict: {enabled, suggest_at, auto_at})
 *   - media_default_models  (dict: image|video|audio|music -> model id)
 *
 * Shared by both <ModelRoutingCard /> (top of Settings › Models) and
 * <SettingRow /> (when opened inside "More options" or via ?focus= / #settings-).
 * Every editor includes a collapsed "Raw JSON" disclosure fallback so power
 * users can still paste or inspect raw JSON without making it the default UI.
 *
 * Note: compact inline mode (used inside SettingRow under "More options")
 * avoids `<button>` elements and `<h3>` headings so Settings fold queries
 * keep targeting only the fold header, and namespaces its testids and
 * aria-labels so opening "More options" never collides with <ModelRoutingCard />.
 */

import { useEffect, useRef, useState } from "react";
import { Plus, Trash2 } from "lucide-react";

export const STRUCTURED_JSON_KEYS: ReadonlySet<string> = new Set([
  "routing_tiers_json",
  "model_roles",
  "model_context_windows",
  "context_compaction",
  "media_default_models",
]);

export const ROUTING_TIERS: readonly { key: string; label: string; hint: string }[] = [
  { key: "light", label: "Light", hint: "Quick questions and short replies" },
  { key: "standard", label: "Standard", hint: "Everyday work" },
  { key: "heavy", label: "Heavy", hint: "Complex reasoning and long tasks" },
];

export const MODEL_ROLE_SLOTS: readonly { key: string; label: string }[] = [
  { key: "plan", label: "Planning" },
  { key: "synthesize", label: "Writing & synthesis" },
  { key: "extract", label: "Extraction" },
  { key: "judge", label: "Review & checking" },
  { key: "vision", label: "Images & vision" },
];

export const MEDIA_SLOTS: readonly { key: string; label: string }[] = [
  { key: "image", label: "Image" },
  { key: "video", label: "Video" },
  { key: "audio", label: "Audio" },
  { key: "music", label: "Music" },
];

export function parseRoutingTiers(raw: unknown): Record<string, string> {
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return {};
    try {
      const parsed = JSON.parse(trimmed);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        return Object.fromEntries(
          Object.entries(parsed as Record<string, unknown>).map(([k, v]) => [k, String(v ?? "")]),
        );
      }
    } catch {
      return {};
    }
  }
  if (raw && typeof raw === "object" && !Array.isArray(raw)) {
    return Object.fromEntries(
      Object.entries(raw as Record<string, unknown>).map(([k, v]) => [k, String(v ?? "")]),
    );
  }
  return {};
}

export function serializeRoutingTiers(map: Record<string, string>): string {
  const clean: Record<string, string> = {};
  for (const [k, v] of Object.entries(map)) {
    const t = v.trim();
    if (t) clean[k] = t;
  }
  return Object.keys(clean).length === 0 ? "" : JSON.stringify(clean);
}

export function asStringMap(raw: unknown): Record<string, string> {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  return Object.fromEntries(
    Object.entries(raw as Record<string, unknown>).map(([k, v]) => [k, String(v ?? "")]),
  );
}

export function asNumberMap(raw: unknown): Record<string, number> {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  const out: Record<string, number> = {};
  for (const [k, v] of Object.entries(raw as Record<string, unknown>)) {
    const n = Number(v);
    if (Number.isFinite(n) && n > 0) out[k] = Math.round(n);
  }
  return out;
}

export interface CompactionConfig {
  enabled: boolean;
  suggest_at: number;
  auto_at: number;
}

export function parseCompaction(raw: unknown): CompactionConfig {
  const r = raw && typeof raw === "object" && !Array.isArray(raw) ? (raw as Record<string, unknown>) : {};
  const enabled = typeof r.enabled === "boolean" ? r.enabled : true;
  const s = Number(r.suggest_at);
  const a = Number(r.auto_at);
  return {
    enabled,
    suggest_at: Number.isFinite(s) && s >= 0.05 && s <= 0.99 ? s : 0.7,
    auto_at: Number.isFinite(a) && a >= 0.1 && a <= 1.5 ? a : 0.92,
  };
}

export function formatTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(n % 1_000_000 ? 1 : 0)}M`;
  if (n >= 1000) return `${Math.round(n / 1000)}k`;
  return String(n);
}

function RawJsonDisclosure({
  settingKey,
  rawText,
  onRawChange,
  compact = false,
}: {
  settingKey: string;
  rawText: string;
  onRawChange: (text: string) => boolean;
  compact?: boolean;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const [bad, setBad] = useState(false);
  const prevRawTextRef = useRef(rawText);

  // Clear stale draft/error whenever external value changes (Reset, Undo, SSE).
  useEffect(() => {
    if (prevRawTextRef.current === rawText) return;
    prevRawTextRef.current = rawText;
    setDraft(null);
    setBad(false);
  }, [rawText]);

  const shown = draft ?? rawText;
  const suffix = compact ? "-inline" : "";

  return (
    <details className="mt-2" data-testid={`raw-json-disclosure-${settingKey}${suffix}`}>
      <summary
        data-testid={`raw-json-toggle-${settingKey}${suffix}`}
        className="cursor-pointer select-none text-[11px] text-zinc-500 hover:text-zinc-300"
      >
        Raw JSON
      </summary>
      <div className="mt-1.5">
        <textarea
          aria-label={compact ? `Inline raw JSON for ${settingKey}` : `Raw JSON for ${settingKey}`}
          data-testid={`raw-json-input-${settingKey}${suffix}`}
          value={shown}
          rows={4}
          spellCheck={false}
          onChange={(e) => {
            const next = e.target.value;
            setDraft(next);
            setBad(!onRawChange(next));
          }}
          onBlur={() => {
            if (!bad) setDraft(null);
          }}
          className={`field w-full font-mono text-[11.5px] ${bad ? "border-tone-danger/60" : ""}`}
        />
        {bad && (
          <p role="alert" className="mt-1 text-[11px] text-tone-danger">
            That isn&apos;t valid JSON yet.
          </p>
        )}
      </div>
    </details>
  );
}

export function RoutingTiersEditor({
  value,
  onChange,
  modelSuggestions = [],
  compact = false,
}: {
  value: unknown;
  onChange: (next: string) => void;
  modelSuggestions?: string[];
  compact?: boolean;
}) {
  const parsed = parseRoutingTiers(value);
  const listId = compact ? "routing-tiers-models-inline" : "routing-tiers-models-card";

  function setTier(tier: string, val: string) {
    onChange(serializeRoutingTiers({ ...parsed, [tier]: val }));
  }

  return (
    <div className="space-y-2" data-testid={`structured-editor-routing_tiers_json${compact ? "-inline" : ""}`}>
      {modelSuggestions.length > 0 && (
        <datalist id={listId}>
          {modelSuggestions.map((m) => (
            <option key={m} value={m} />
          ))}
        </datalist>
      )}
      {ROUTING_TIERS.map((t) => (
        <div key={t.key} className="grid grid-cols-[5.5rem_minmax(0,1fr)] items-center gap-2">
          <label className="text-[12px] text-zinc-400" title={t.hint}>
            {t.label}
          </label>
          <input
            type="text"
            list={modelSuggestions.length > 0 ? listId : undefined}
            aria-label={compact ? `${t.label} tier model (inline)` : `${t.label} tier model`}
            value={parsed[t.key] ?? ""}
            placeholder="Auto"
            spellCheck={false}
            onChange={(e) => setTier(t.key, e.target.value)}
            className="field min-w-0 py-1 text-[12px] font-mono"
          />
        </div>
      ))}
      <RawJsonDisclosure
        settingKey="routing_tiers_json"
        compact={compact}
        rawText={typeof value === "string" ? value : serializeRoutingTiers(parsed)}
        onRawChange={(txt) => {
          const trimmed = txt.trim();
          if (!trimmed) {
            onChange("");
            return true;
          }
          try {
            const v = JSON.parse(trimmed);
            if (!v || typeof v !== "object" || Array.isArray(v)) return false;
            onChange(trimmed);
            return true;
          } catch {
            return false;
          }
        }}
      />
    </div>
  );
}

export function ModelRolesEditor({
  value,
  onChange,
  modelSuggestions = [],
  compact = false,
}: {
  value: unknown;
  onChange: (next: Record<string, string>) => void;
  modelSuggestions?: string[];
  compact?: boolean;
}) {
  const map = asStringMap(value);
  const [newRole, setNewRole] = useState("");
  const [newModel, setNewModel] = useState("");
  const knownKeys = new Set(MODEL_ROLE_SLOTS.map((s) => s.key));
  const mapExtras = Object.keys(map).filter((k) => !knownKeys.has(k));
  // Keep custom keys mounted while the user backspaces/retypes their value.
  const [keptCustom, setKeptCustom] = useState<string[]>(mapExtras);

  useEffect(() => {
    setKeptCustom((prev) => {
      const next = new Set(prev);
      for (const k of Object.keys(map)) {
        if (!knownKeys.has(k)) next.add(k);
      }
      return Array.from(next);
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  const extraKeys = Array.from(new Set([...keptCustom, ...mapExtras]));
  const listId = compact ? "model-roles-models-inline" : "model-roles-models-card";

  function update(role: string, val: string) {
    const next = { ...map };
    if (val.trim()) next[role] = val.trim();
    else delete next[role];
    onChange(next);
  }

  function pruneEmptyCustom(role: string) {
    if (!(map[role] ?? "").trim()) {
      setKeptCustom((prev) => prev.filter((k) => k !== role));
    }
  }

  function removeCustom(role: string) {
    setKeptCustom((prev) => prev.filter((k) => k !== role));
    if (role in map) {
      const next = { ...map };
      delete next[role];
      onChange(next);
    }
  }

  function addCustom() {
    const r = newRole.trim();
    const m = newModel.trim();
    if (!r || !m) return;
    if (!knownKeys.has(r)) setKeptCustom((prev) => (prev.includes(r) ? prev : [...prev, r]));
    onChange({ ...map, [r]: m });
    setNewRole("");
    setNewModel("");
  }

  return (
    <div className="space-y-2" data-testid={`structured-editor-model_roles${compact ? "-inline" : ""}`}>
      {modelSuggestions.length > 0 && (
        <datalist id={listId}>
          {modelSuggestions.map((m) => (
            <option key={m} value={m} />
          ))}
        </datalist>
      )}
      {MODEL_ROLE_SLOTS.map((slot) => (
        <div key={slot.key} className="grid grid-cols-[7.5rem_minmax(0,1fr)] items-center gap-2">
          <label className="truncate text-[12px] text-zinc-400" title={slot.key}>
            {slot.label}
          </label>
          <input
            type="text"
            list={modelSuggestions.length > 0 ? listId : undefined}
            aria-label={compact ? `${slot.label} role model (inline)` : `${slot.label} role model`}
            value={map[slot.key] ?? ""}
            placeholder="Default model"
            spellCheck={false}
            onChange={(e) => update(slot.key, e.target.value)}
            className="field min-w-0 py-1 text-[12px] font-mono"
          />
        </div>
      ))}
      {extraKeys.map((k) => (
        <div key={k} className="grid grid-cols-[7.5rem_minmax(0,1fr)] items-center gap-2">
          <label className="truncate font-mono text-[11.5px] text-zinc-400">{k}</label>
          <div className="flex min-w-0 items-center gap-1.5">
            <input
              type="text"
              list={modelSuggestions.length > 0 ? listId : undefined}
              aria-label={compact ? `${k} role model (inline)` : `${k} role model`}
              value={map[k] ?? ""}
              spellCheck={false}
              onChange={(e) => update(k, e.target.value)}
              onBlur={() => pruneEmptyCustom(k)}
              className="field min-w-0 flex-1 py-1 text-[12px] font-mono"
            />
            {!compact && (
              <button
                type="button"
                onClick={() => removeCustom(k)}
                aria-label={`Remove role ${k}`}
                className="shrink-0 text-zinc-500 transition-colors hover:text-rose-300"
              >
                <Trash2 size={13} />
              </button>
            )}
          </div>
        </div>
      ))}
      {!compact && (
        <div className="flex flex-wrap items-center gap-2 pt-1">
          <input
            type="text"
            value={newRole}
            onChange={(e) => setNewRole(e.target.value)}
            placeholder="Other role name"
            aria-label="Other role name"
            spellCheck={false}
            className="field w-32 py-1 text-[12px]"
          />
          <input
            type="text"
            list={modelSuggestions.length > 0 ? listId : undefined}
            value={newModel}
            onChange={(e) => setNewModel(e.target.value)}
            placeholder="provider:model"
            aria-label="Other role model"
            spellCheck={false}
            className="field min-w-0 flex-1 py-1 text-[12px] font-mono"
          />
          <button
            type="button"
            onClick={addCustom}
            disabled={!newRole.trim() || !newModel.trim()}
            className="btn-ghost btn-sm inline-flex items-center gap-1 disabled:opacity-40"
          >
            <Plus size={12} aria-hidden /> Add
          </button>
        </div>
      )}
      <RawJsonDisclosure
        settingKey="model_roles"
        compact={compact}
        rawText={JSON.stringify(map, null, 2)}
        onRawChange={(txt) => {
          if (!txt.trim()) {
            onChange({});
            return true;
          }
          try {
            const v = JSON.parse(txt);
            if (!v || typeof v !== "object" || Array.isArray(v)) return false;
            onChange(asStringMap(v));
            return true;
          } catch {
            return false;
          }
        }}
      />
    </div>
  );
}

export function ContextWindowsEditor({
  value,
  onChange,
  defaultProvider = "",
  defaultModel = "",
  compact = false,
  showMatchingOrder = true,
}: {
  value: unknown;
  onChange: (next: Record<string, number>) => void;
  defaultProvider?: string;
  defaultModel?: string;
  compact?: boolean;
  showMatchingOrder?: boolean;
}) {
  const pins = asNumberMap(value);
  const pinsSig = JSON.stringify(pins);
  const [newKey, setNewKey] = useState("");
  const [newTokens, setNewTokens] = useState("");
  const [err, setErr] = useState("");
  // Compact inline numeric drafts: allow multi-digit typing without dropping
  // intermediate digits (< 1000) or deleting the row on an empty keystroke.
  const [inlineDrafts, setInlineDrafts] = useState<Record<string, string>>(() =>
    Object.fromEntries(Object.entries(pins).map(([k, v]) => [k, String(v)])),
  );
  const [inlineErr, setInlineErr] = useState("");
  const prevPinsSigRef = useRef(pinsSig);

  useEffect(() => {
    if (prevPinsSigRef.current === pinsSig) return;
    prevPinsSigRef.current = pinsSig;
    setInlineDrafts(Object.fromEntries(Object.entries(pins).map(([k, v]) => [k, String(v)])));
    setInlineErr("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pinsSig]);

  const entries = Object.entries(pins);

  function addPin() {
    const k = newKey.trim();
    const n = Number(newTokens.replace(/[_,\s]/g, ""));
    if (!k) {
      setErr("Name the model (or provider) this applies to.");
      return;
    }
    if (!Number.isFinite(n) || n < 1000) {
      setErr("Give the window in tokens, for example 1000000.");
      return;
    }
    setErr("");
    onChange({ ...pins, [k]: Math.round(n) });
    setNewKey("");
    setNewTokens("");
  }

  function changeInlinePin(k: string, raw: string) {
    setInlineDrafts((d) => ({ ...d, [k]: raw }));
    const cleaned = raw.replace(/[_,\s]/g, "").trim();
    if (!cleaned) {
      setInlineErr("Enter at least 1,000 tokens (use Context windows above to remove a pin).");
      return;
    }
    const n = Number(cleaned);
    if (Number.isFinite(n) && n >= 1000) {
      setInlineErr("");
      onChange({ ...pins, [k]: Math.round(n) });
    } else {
      setInlineErr("Give at least 1,000 tokens.");
    }
  }

  function blurInlinePin(k: string) {
    const raw = inlineDrafts[k] ?? "";
    const cleaned = raw.replace(/[_,\s]/g, "").trim();
    const n = Number(cleaned);
    if (!cleaned || !Number.isFinite(n) || n < 1000) {
      // Restore the last valid number rather than deleting the pin row.
      setInlineDrafts((d) => ({ ...d, [k]: String(pins[k]) }));
      setInlineErr("");
    }
  }

  return (
    <div className="space-y-2" data-testid={`structured-editor-model_context_windows${compact ? "-inline" : ""}`}>
      {entries.length > 0 ? (
        <div className="space-y-1.5">
          {entries.map(([k, v]) => (
            <div key={k} className="flex items-center gap-2 rounded-lg border border-white/[0.06] px-2.5 py-1.5">
              <span className="min-w-0 flex-1 truncate font-mono text-[11.5px] text-zinc-300">{k}</span>
              {compact ? (
                <input
                  type="text"
                  inputMode="numeric"
                  aria-label={`Tokens for ${k} (inline)`}
                  value={inlineDrafts[k] ?? String(v)}
                  onChange={(e) => changeInlinePin(k, e.target.value)}
                  onBlur={() => blurInlinePin(k)}
                  className="field w-28 py-0.5 text-right text-[11.5px] tabular-nums"
                />
              ) : (
                <>
                  <span className="shrink-0 text-[11.5px] tabular-nums text-zinc-400">{formatTokens(v)}</span>
                  <button
                    type="button"
                    onClick={() => {
                      const next = { ...pins };
                      delete next[k];
                      onChange(next);
                    }}
                    aria-label={`Remove the ${k} pin`}
                    className="shrink-0 text-zinc-500 transition-colors hover:text-rose-300"
                  >
                    <Trash2 size={13} />
                  </button>
                </>
              )}
            </div>
          ))}
        </div>
      ) : (
        <p className="text-[11.5px] text-zinc-500">No pinned windows yet (models that do not report one are assumed 32k).</p>
      )}
      {inlineErr && (
        <p role="alert" className="text-[11px] text-tone-danger">
          {inlineErr}
        </p>
      )}
      {!compact && (
        <div className="flex flex-wrap items-center gap-2 pt-1">
          <input
            type="text"
            value={newKey}
            onChange={(e) => setNewKey(e.target.value)}
            placeholder={defaultModel ? `${defaultProvider ? `${defaultProvider}::` : ""}${defaultModel}` : "provider::model or model"}
            aria-label="Context window model key"
            spellCheck={false}
            className="field min-w-0 flex-1 py-1 text-[12px] font-mono"
          />
          <input
            type="text"
            inputMode="numeric"
            value={newTokens}
            onChange={(e) => setNewTokens(e.target.value)}
            placeholder="tokens, e.g. 200000"
            aria-label="Context window tokens"
            className="field w-40 py-1 text-[12px]"
          />
          <button type="button" onClick={addPin} className="btn-accent btn-sm shrink-0">
            Pin
          </button>
        </div>
      )}
      {err && (
        <p role="alert" className="text-[11px] text-tone-danger">
          {err}
        </p>
      )}
      {showMatchingOrder && (
        <p className="text-[11px] leading-relaxed text-zinc-500">
          Matched most-specific first: <code>provider::model</code>, then <code>model</code>, then <code>provider</code>.
        </p>
      )}
      <RawJsonDisclosure
        settingKey="model_context_windows"
        compact={compact}
        rawText={JSON.stringify(pins, null, 2)}
        onRawChange={(txt) => {
          if (!txt.trim()) {
            onChange({});
            return true;
          }
          try {
            const v = JSON.parse(txt);
            if (!v || typeof v !== "object" || Array.isArray(v)) return false;
            onChange(asNumberMap(v));
            return true;
          } catch {
            return false;
          }
        }}
      />
    </div>
  );
}

export function ContextCompactionEditor({
  value,
  onChange,
  compact = false,
}: {
  value: unknown;
  onChange: (next: CompactionConfig) => void;
  compact?: boolean;
}) {
  const cfg = parseCompaction(value);
  const suggestPct = Math.round(cfg.suggest_at * 100);
  const autoPct = Math.round(cfg.auto_at * 100);

  const [suggestDraft, setSuggestDraft] = useState(String(suggestPct));
  const [autoDraft, setAutoDraft] = useState(String(autoPct));
  const [rangeHint, setRangeHint] = useState("");

  useEffect(() => {
    setSuggestDraft(String(suggestPct));
  }, [suggestPct]);

  useEffect(() => {
    setAutoDraft(String(autoPct));
  }, [autoPct]);

  function onSuggestChange(raw: string) {
    setSuggestDraft(raw);
    const trimmed = raw.trim();
    if (!trimmed) {
      setRangeHint("Suggest at must be between 5% and 99%.");
      return;
    }
    const n = Number(trimmed);
    if (Number.isFinite(n) && n >= 5 && n <= 99) {
      setRangeHint("");
      onChange({ ...cfg, suggest_at: Math.round(n) / 100 });
    } else {
      setRangeHint("Suggest at must be between 5% and 99%.");
    }
  }

  function onSuggestBlur() {
    const n = Number(suggestDraft.trim());
    if (!suggestDraft.trim() || !Number.isFinite(n)) {
      setSuggestDraft(String(suggestPct));
      setRangeHint("");
      return;
    }
    const clamped = Math.min(99, Math.max(5, Math.round(n)));
    setSuggestDraft(String(clamped));
    setRangeHint("");
    if (clamped !== suggestPct) onChange({ ...cfg, suggest_at: clamped / 100 });
  }

  function onAutoChange(raw: string) {
    setAutoDraft(raw);
    const trimmed = raw.trim();
    if (!trimmed) {
      setRangeHint("Auto-compact at must be between 10% and 150%.");
      return;
    }
    const n = Number(trimmed);
    if (Number.isFinite(n) && n >= 10 && n <= 150) {
      setRangeHint("");
      onChange({ ...cfg, auto_at: Math.round(n) / 100 });
    } else {
      setRangeHint("Auto-compact at must be between 10% and 150%.");
    }
  }

  function onAutoBlur() {
    const n = Number(autoDraft.trim());
    if (!autoDraft.trim() || !Number.isFinite(n)) {
      setAutoDraft(String(autoPct));
      setRangeHint("");
      return;
    }
    const clamped = Math.min(150, Math.max(10, Math.round(n)));
    setAutoDraft(String(clamped));
    setRangeHint("");
    if (clamped !== autoPct) onChange({ ...cfg, auto_at: clamped / 100 });
  }

  return (
    <div className="space-y-2" data-testid={`structured-editor-context_compaction${compact ? "-inline" : ""}`}>
      <label className="flex items-center gap-2 text-[12px] text-zinc-300">
        <input
          type="checkbox"
          aria-label={compact ? "Compact long conversations (inline)" : "Compact long conversations"}
          checked={cfg.enabled}
          onChange={(e) => onChange({ ...cfg, enabled: e.target.checked })}
          className="h-3.5 w-3.5 accent-accent"
        />
        Compact long conversations
      </label>
      <div className="grid grid-cols-2 gap-2">
        <label className="space-y-1 text-[11.5px] text-zinc-400">
          <span>Suggest at (%)</span>
          <input
            type="text"
            inputMode="numeric"
            aria-label={compact ? "Suggest at (%) (inline)" : "Suggest at (%)"}
            value={suggestDraft}
            disabled={!cfg.enabled}
            onChange={(e) => onSuggestChange(e.target.value)}
            onBlur={onSuggestBlur}
            className="field w-full py-1 text-[12px] tabular-nums disabled:opacity-50"
          />
        </label>
        <label className="space-y-1 text-[11.5px] text-zinc-400">
          <span>Auto-compact at (%)</span>
          <input
            type="text"
            inputMode="numeric"
            aria-label={compact ? "Auto-compact at (%) (inline)" : "Auto-compact at (%)"}
            value={autoDraft}
            disabled={!cfg.enabled}
            onChange={(e) => onAutoChange(e.target.value)}
            onBlur={onAutoBlur}
            className="field w-full py-1 text-[12px] tabular-nums disabled:opacity-50"
          />
        </label>
      </div>
      {rangeHint && (
        <p role="alert" className="text-[11px] text-tone-danger">
          {rangeHint}
        </p>
      )}
      <RawJsonDisclosure
        settingKey="context_compaction"
        compact={compact}
        rawText={JSON.stringify(cfg, null, 2)}
        onRawChange={(txt) => {
          if (!txt.trim()) {
            onChange(parseCompaction({}));
            return true;
          }
          try {
            const v = JSON.parse(txt);
            if (!v || typeof v !== "object" || Array.isArray(v)) return false;
            onChange(parseCompaction(v));
            return true;
          } catch {
            return false;
          }
        }}
      />
    </div>
  );
}

export function MediaDefaultsEditor({
  value,
  onChange,
  compact = false,
}: {
  value: unknown;
  onChange: (next: Record<string, string>) => void;
  compact?: boolean;
}) {
  const map = asStringMap(value);
  const known = new Set(MEDIA_SLOTS.map((s) => s.key));
  const mapExtras = Object.keys(map).filter((k) => !known.has(k));
  const [keptCustom, setKeptCustom] = useState<string[]>(mapExtras);

  useEffect(() => {
    setKeptCustom((prev) => {
      const next = new Set(prev);
      for (const k of Object.keys(map)) {
        if (!known.has(k)) next.add(k);
      }
      return Array.from(next);
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  const extra = Array.from(new Set([...keptCustom, ...mapExtras]));

  function update(slot: string, val: string) {
    const next = { ...map };
    if (val.trim()) next[slot] = val.trim();
    else delete next[slot];
    onChange(next);
  }

  function pruneEmptyCustom(slot: string) {
    if (!(map[slot] ?? "").trim()) {
      setKeptCustom((prev) => prev.filter((k) => k !== slot));
    }
  }

  return (
    <div className="space-y-2" data-testid={`structured-editor-media_default_models${compact ? "-inline" : ""}`}>
      {MEDIA_SLOTS.map((slot) => (
        <div key={slot.key} className="grid grid-cols-[5rem_minmax(0,1fr)] items-center gap-2">
          <label className="text-[12px] text-zinc-400">{slot.label}</label>
          <input
            type="text"
            aria-label={`${slot.label} default model`}
            value={map[slot.key] ?? ""}
            placeholder="Service default"
            spellCheck={false}
            onChange={(e) => update(slot.key, e.target.value)}
            className="field min-w-0 py-1 text-[12px] font-mono"
          />
        </div>
      ))}
      {extra.map((k) => (
        <div key={k} className="grid grid-cols-[5rem_minmax(0,1fr)] items-center gap-2">
          <label className="truncate font-mono text-[11.5px] text-zinc-400">{k}</label>
          <input
            type="text"
            aria-label={`${k} default model`}
            value={map[k] ?? ""}
            placeholder="Service default"
            spellCheck={false}
            onChange={(e) => update(k, e.target.value)}
            onBlur={() => pruneEmptyCustom(k)}
            className="field min-w-0 py-1 text-[12px] font-mono"
          />
        </div>
      ))}
      <RawJsonDisclosure
        settingKey="media_default_models"
        compact={false}
        rawText={JSON.stringify(map, null, 2)}
        onRawChange={(txt) => {
          if (!txt.trim()) {
            onChange({});
            return true;
          }
          try {
            const v = JSON.parse(txt);
            if (!v || typeof v !== "object" || Array.isArray(v)) return false;
            onChange(asStringMap(v));
            return true;
          } catch {
            return false;
          }
        }}
      />
    </div>
  );
}
