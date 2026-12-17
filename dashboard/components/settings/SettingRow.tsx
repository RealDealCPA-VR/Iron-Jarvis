"use client";

/**
 * One setting, drawn from its definition in the ONE settings schema (calm UI
 * redesign S10): the control follows the type (bool → switch, enum → select,
 * number, text, a list as lines, a dict as JSON), the label and help are the
 * schema's words, and a protected setting says it always asks in chat.
 */

import { useState } from "react";
import { ShieldAlert } from "lucide-react";
import { providerDisplay, providerHeading } from "@/lib/onboarding";
import { CHOOSE_FOLDER_WORDS, useFolderPicker } from "@/components/folders/FolderChip";
import { DefaultModelPicker } from "./DefaultModelPicker";
import { RESTART_WORDS } from "@/lib/restartWords";
import { VOICE_BACKEND_KEY, useOpenAIKeySaved, voiceBackendChoices } from "@/lib/cloudVoiceOffer";

/** Next leaps 21-a: settings that hold ONE folder and are picked with the
 *  folder picker (Windows' own in the desktop app, the app's folder tree in a
 *  browser) beside the text box: the Iron Jarvis source folder. The daemon's
 *  own check decides when it is saved (a refusal comes back in its words). */
export const FOLDER_PICK_KEYS: ReadonlySet<string> = new Set(["self_dev_root"]);

/** The text box and Choose… for a FOLDER_PICK_KEYS setting. */
function FolderSettingControl({
  id,
  value,
  placeholder,
  onChange,
}: {
  id: string;
  value: string;
  placeholder: string;
  onChange: (v: unknown) => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const shown = draft ?? value;
  const picker = useFolderPicker({
    folder: value || null,
    onPick: (path) => {
      setDraft(path);
      onChange(path);
    },
    testId: `${id}-picker`,
  });
  return (
    <div className="flex min-w-0 items-center gap-2">
      <input
        id={`${id}-control`}
        aria-labelledby={`${id}-label`}
        type="text"
        value={shown}
        placeholder={placeholder}
        onChange={(e) => {
          setDraft(e.target.value);
          onChange(e.target.value);
        }}
        className="field min-w-0 flex-1 py-1.5 text-[13px]"
      />
      <button
        type="button"
        data-testid={`${id}-choose`}
        disabled={picker.asking}
        onClick={() => void picker.choose()}
        className="shrink-0 rounded-lg px-2 py-1.5 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-50"
      >
        {CHOOSE_FOLDER_WORDS}
      </button>
      {picker.dialog}
    </div>
  );
}

/** v1.356.0 (G77): where a "restart" setting is applied, said on its tag.
 *  "after a restart" never said HOW; the tag now names the place, and with
 *  `onOpenMaintenance` it opens it. Settings › System › Maintenance holds
 *  "Restart Iron Jarvis" (lib/restartWords). */
export const MAINTENANCE_PLACE = "Settings › System › Maintenance";
export const RESTART_TAG_TITLE = `${RESTART_WORDS.tagTitle}. Use “${RESTART_WORDS.label}” in ${MAINTENANCE_PLACE}.`;
export const RESTART_TAG_LINK_TITLE = `${RESTART_WORDS.tagTitle}. Press to open ${MAINTENANCE_PLACE}, where “${RESTART_WORDS.label}” is.`;

export interface SchemaSetting {
  key: string;
  label: string;
  group: string;
  section: string;
  type: "bool" | "enum" | "string" | "number" | "list" | "dict";
  help?: string;
  options?: { value: unknown; label: string }[];
  tier?: "allow" | "ask" | "ask-floor";
  restart?: boolean;
  advanced?: boolean;
  aliases?: string[];
  store?: "config" | "device" | "profile";
  placeholder?: string;
  pattern?: boolean;
  /** Wave D review: a fresh install's value (config rows only; absent = not known). */
  default?: unknown;
}

/** A list is edited as one item per line; a dict as JSON. */
export function toText(def: SchemaSetting, v: unknown): string {
  if (v === null || v === undefined) return "";
  if (def.type === "list") return Array.isArray(v) ? v.join("\n") : String(v);
  if (def.type === "dict") {
    try {
      return JSON.stringify(v, null, 2);
    } catch {
      return "";
    }
  }
  return String(v);
}

/** v1.356.0 integrate (G81): lists of FOLDERS split on new lines only — a
 *  client folder named like `C:\Clients\Smith, John` is one folder, and a
 *  comma split it in two (the save was then refused). Every other list still
 *  takes commas too. */
export const FOLDER_LIST_KEYS: ReadonlySet<string> = new Set([
  "readable_folders",
  "search_roots",
  "extra_skill_paths",
]);

/** The value to send for what the user typed; `undefined` = not valid yet. */
export function fromText(def: SchemaSetting, text: string): unknown {
  if (def.type === "list") {
    const sep = FOLDER_LIST_KEYS.has(def.key) ? /\r?\n/ : /\r?\n|,/;
    return text.split(sep).map((s) => s.trim()).filter(Boolean);
  }
  if (def.type === "dict") {
    if (!text.trim()) return {};
    try {
      const v = JSON.parse(text);
      return v && typeof v === "object" && !Array.isArray(v) ? v : undefined;
    } catch {
      return undefined;
    }
  }
  if (def.type === "number") {
    if (!text.trim()) return null;
    const n = Number(text);
    return Number.isFinite(n) ? n : undefined;
  }
  return text;
}

export function SettingRow({
  def,
  value,
  changed,
  highlight,
  onChange,
  providerOptions,
  modelProvider,
  onOpenMaintenance,
}: {
  def: SchemaSetting;
  value: unknown;
  changed: boolean;
  highlight?: boolean;
  onChange: (v: unknown) => void;
  /** default_provider is a choice among the providers this PC has. */
  providerOptions?: string[];
  /** v1.353.0 (G57): default_model is picked from THIS provider's models (the
   *  form's current default provider). Absent: the saved default's. */
  modelProvider?: string;
  /** v1.356.0 (G77): open Settings › System › Maintenance in place (the page's
   *  own `goTo`; never a `/settings?section=` link). Absent: the tag says
   *  where in words. */
  onOpenMaintenance?: () => void;
}) {
  const id = `setting-${def.key}`;
  const [draft, setDraft] = useState<string | null>(null);
  const [bad, setBad] = useState(false);
  // 37-d: "OpenAI voice" is offered only once an OpenAI key is on Connections.
  const openaiKeySaved = useOpenAIKeySaved(def.key === VOICE_BACKEND_KEY);
  const textValue = draft ?? toText(def, value);

  let control: React.ReactNode;
  if (def.type === "bool") {
    const on = value === true;
    control = (
      <button
        type="button"
        role="switch"
        id={`${id}-control`}
        aria-checked={on}
        aria-labelledby={`${id}-label`}
        onClick={() => onChange(!on)}
        className={`relative h-6 w-11 shrink-0 rounded-full border transition-colors ${
          on ? "border-accent/50 bg-accent/30" : "border-white/10 bg-white/[0.04]"
        }`}
      >
        <span
          className={`absolute top-1/2 h-4 w-4 -translate-y-1/2 rounded-full transition-all ${on ? "left-6 bg-accent" : "left-1 bg-zinc-500"}`}
        />
      </button>
    );
  } else if (def.type === "enum" || (def.key === "default_provider" && providerOptions?.length)) {
    const enumOpts = (def.options ?? []).map((o) => ({ value: String(o.value), label: o.label || String(o.value) }));
    const opts =
      def.type === "enum"
        ? def.key === VOICE_BACKEND_KEY
          ? voiceBackendChoices(enumOpts, openaiKeySaved, value)
          : enumOpts
        : Array.from(new Set([...(providerOptions ?? []), String(value ?? "")]))
            .filter(Boolean)
            // v1.353.0 (G57): names, not ids ("Claude Code", not "claude-cli");
            // the value saved stays the id.
            .map((p) => ({ value: p, label: providerHeading(p) || providerDisplay(p) || p }));
    control = (
      <select
        id={`${id}-control`}
        aria-labelledby={`${id}-label`}
        value={value === null || value === undefined ? "" : String(value)}
        onChange={(e) => {
          const raw = e.target.value;
          const match = (def.options ?? []).find((o) => String(o.value) === raw);
          onChange(match ? match.value : raw);
        }}
        className="field w-full py-1.5 text-[13px]"
      >
        {value === null || value === undefined || value === "" ? <option value="">(not set)</option> : null}
        {opts.map((o) => (
          <option key={o.value} value={o.value} className="bg-ink-900">
            {o.label}
          </option>
        ))}
      </select>
    );
  } else if (def.key === "default_model") {
    // v1.353.0 (G57): picked from a list (the composer's catalogue), not
    // typed from memory; "Other…" still takes any id.
    control = (
      <DefaultModelPicker
        id={`${id}-control`}
        labelledBy={`${id}-label`}
        provider={modelProvider}
        value={value === null || value === undefined ? "" : String(value)}
        onChange={onChange}
      />
    );
  } else if (def.type === "string" && FOLDER_PICK_KEYS.has(def.key)) {
    control = (
      <FolderSettingControl
        id={id}
        value={value === null || value === undefined ? "" : String(value)}
        placeholder={def.placeholder || ""}
        onChange={onChange}
      />
    );
  } else if (def.type === "list" || def.type === "dict") {
    control = (
      <textarea
        id={`${id}-control`}
        aria-labelledby={`${id}-label`}
        value={textValue}
        rows={def.type === "dict" ? 4 : 3}
        spellCheck={false}
        placeholder={def.placeholder || (def.type === "list" ? "One per line" : "{}")}
        onChange={(e) => {
          setDraft(e.target.value);
          const v = fromText(def, e.target.value);
          setBad(v === undefined);
          if (v !== undefined) onChange(v);
        }}
        className={`field w-full font-mono text-[12px] ${bad ? "border-tone-danger/60" : ""}`}
      />
    );
  } else {
    control = (
      <input
        id={`${id}-control`}
        aria-labelledby={`${id}-label`}
        type={def.type === "number" ? "number" : "text"}
        value={textValue}
        placeholder={def.placeholder || ""}
        onChange={(e) => {
          setDraft(e.target.value);
          const v = fromText(def, e.target.value);
          setBad(v === undefined);
          if (v !== undefined) onChange(v);
        }}
        className={`field w-full py-1.5 text-[13px] ${bad ? "border-tone-danger/60" : ""}`}
      />
    );
  }

  return (
    <div
      id={id}
      data-testid={id}
      // Next leaps 38-c: a row Chat beside's Point can point at, named by
      // its label (the tags beside the label are not its name).
      data-ij-row=""
      data-changed={changed ? "true" : undefined}
      className={`grid scroll-mt-24 grid-cols-[minmax(0,1fr)] gap-2 rounded-xl px-3 py-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,18rem)] sm:items-start sm:gap-6 ${
        highlight ? "ring-2 ring-accent/50" : ""
      } ${changed ? "bg-accent/[0.04]" : ""}`}
    >
      <div className="min-w-0">
        <div
          id={`${id}-label`}
          data-ij-row-name=""
          className="flex flex-wrap items-center gap-2 text-[13px] font-medium text-zinc-100"
        >
          {def.label}
          {def.tier === "ask-floor" && (
            <span
              title="Protected: changing it from chat always asks first"
              className="inline-flex items-center gap-1 rounded-full border border-white/10 px-1.5 py-px text-[11px] font-normal text-zinc-400"
            >
              <ShieldAlert size={10} aria-hidden /> protected
            </span>
          )}
          {def.restart &&
            (onOpenMaintenance ? (
              <button
                type="button"
                data-testid={`${id}-restart`}
                onClick={onOpenMaintenance}
                title={RESTART_TAG_LINK_TITLE}
                className="rounded text-[11px] font-normal text-tone-warn underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
              >
                after a restart
              </button>
            ) : (
              <span
                data-testid={`${id}-restart`}
                title={RESTART_TAG_TITLE}
                className="text-[11px] font-normal text-tone-warn"
              >
                after a restart
              </span>
            ))}
          {def.store === "device" && <span className="text-[11px] font-normal text-zinc-500">this device</span>}
        </div>
        {def.help && <p className="mt-0.5 text-[12px] leading-relaxed text-zinc-500">{def.help}</p>}
        {bad && (
          <p role="alert" className="mt-1 text-[12px] text-tone-danger">
            {def.type === "dict" ? "That isn't valid JSON yet." : "That isn't a number."}
          </p>
        )}
      </div>
      <div className="w-full">{control}</div>
    </div>
  );
}
