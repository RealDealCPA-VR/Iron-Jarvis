"use client";

/**
 * The composer's MODEL chip and REASONING chip (v1.369.0, IJ harness Phase 6).
 *
 * Lifted out of the chat page, markup for markup, so Build's IJ harness
 * composer draws the SAME two chips instead of a copy: the model chip with its
 * menu (type to find, the last picks first, providers local first with where
 * each runs, a provider's models in a flyout, "Make this my default"), and the
 * reasoning level chip, drawn only for a model that offers levels.
 *
 * The page owns what a pick MEANS (its `choice`, its setup save, its default
 * note); this file owns the menu: its sub-menu, its filter and its recent
 * rows, and closing on an outside press. `open` is the page's state, because
 * the page reads it too (the jump pill steps aside while a composer menu is
 * open, and "Switch model" in Ctrl K opens it).
 *
 * THE MENU FITS THE WINDOW (2026-10-24; the user: "in chat the module, the
 * model selection is cut off"). It used to hang above the chip at its full
 * height inside the composer, so on a new chat (the composer in the middle
 * of the window) its top — the filter box and Recent — ran past the window's
 * top and was clipped by the chat's scrolling section before that. It is now
 * drawn on the page's top layer (a portal, `position: fixed` at the chip, as
 * the permission chip's menu is): above the chip when it fits there, else on
 * the side with more room (lib/modelMenuPlacement), its height capped to that
 * room. The filter box (and the local-only line) stay at its top and "Make
 * this my default" at its bottom; the rows between them scroll. It is placed
 * again when it opens, when the window changes size, when the catalog changes
 * (models load late) and follows the chip when the page scrolls. A provider's
 * model panel floats beside its row (components/chat/FitPanel `float`), since
 * the scrolling list would clip it. The IJ harness's phone sheet keeps its
 * own place along the window's bottom.
 *
 * Next leaps 28-a (Chat › Code only, `recordFolder`): each model row carries
 * one muted line from the folder's coding record (lib/scoreboard: "In this
 * folder: kept 7 of 9, passed its checks 8 of 9"), read once per opening;
 * nothing on record draws nothing. The chat's own menu never gets it.
 */

import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import { createPortal } from "react-dom";
import Link from "next/link";
import { Brain, Check, ChevronDown, ChevronRight, CircleAlert } from "lucide-react";
import { FitPanel } from "@/components/chat/FitPanel";
// v1.376.0: the IJ harness's company groups and accounts — TYPES only, so
// the chat page's menu never loads lib/harnessModelMenu.
import type { CompanyMenu, MenuAccount, MenuMatch, MenuWay } from "@/lib/harnessModelMenu";
import { ModelRowChips, modelText, modelTitle } from "@/components/ModelRowBits";
import { composerChipClass, iconOnlyTitle } from "@/lib/composerChips";
import { friendlyModelName } from "@/lib/friendlyModelName";
import { cliOutdatedLine, foldPlanRows, foldServedApis, modelGroupName, providerDisplay } from "@/lib/onboarding";
import { launchInstall } from "@/lib/cliInstall";
// v1.445.0 (ease-of-use review item 2): the menu's way out of the demo.
import { CONNECT_A_MODEL_ROW, CONNECTIONS_HREF, NOT_CONNECTED_YET } from "@/lib/demoExit";
import { matchModels, readRecentModels, rememberRecentModel } from "@/lib/recentModels";
import { RECORD_PANEL_TITLE, jarvisLine, useCodingRecord } from "@/lib/scoreboard";
import { CodingRecordPanel } from "@/components/CodingRecordPanel";
import {
  levelWords,
  reasoningChipLabel,
  reasoningDefaultOf,
  reasoningShownLevel,
  reasoningShortLabel,
  reasoningTitle,
} from "@/lib/reasoningChip";
import type { ModelOption } from "@/lib/types";
import { EFFORT_TITLE, EFFORT_WORDS, foldEffortVariants, type Effort } from "@/lib/effortVariants";
import {
  MENU_WIDTH_PX,
  appTopLimit,
  menuViewport,
  modelMenuPlacement,
  samePlacement,
  type ModelMenuPlacement,
} from "@/lib/modelMenuPlacement";

/** v1.263.0: the levels the composer may offer — the daemon's vocabulary.
 *  v1.401.2: "xhigh" ("Extra"), offered only where a row lists it. */
export const REASONING_LEVELS = ["low", "medium", "high", "xhigh"];

/** v1.277.0: how many rows a typed model filter lists. */
export const MODEL_FILTER_MAX = 12;

/** A pick's value is "provider::model"; "" is the server's default. */
export function splitChoice(choice: string): { provider?: string; model?: string } {
  const i = choice.indexOf("::");
  if (i === -1) return {};
  const provider = choice.slice(0, i);
  const model = choice.slice(i + 2);
  return provider && model ? { provider, model } : {};
}

/** The catalog row a pick (or, for "", the default) runs on. */
export function reasoningRowFor(
  choice: string,
  models: readonly ModelOption[],
  defaultProviderId: string,
  defaultModelName: string,
): ModelOption | undefined {
  const { provider, model } = choice
    ? splitChoice(choice)
    : { provider: defaultProviderId, model: defaultModelName };
  if (!provider || !model) return undefined;
  return models.find((m) => m.provider === provider && m.model === model);
}

/** The levels that row offers, in the daemon's vocabulary. */
export function reasoningLevelsOf(row: ModelOption | undefined): string[] {
  return (row?.reasoning ?? []).filter((l) => REASONING_LEVELS.includes(l));
}

/** v1.330.0: the level the row runs at when nothing is sent ("" = unknown). */
export function reasoningDefaultOfRow(row: ModelOption | undefined): string {
  return reasoningDefaultOf(row);
}

export interface ProviderRow {
  id: string;
  label: string;
  kind: string;
  available: boolean;
  size: number;
}

/** Where ONE catalog row runs, as a KIND_BADGE key ("local" / "cli" / "api" /
 *  "endpoint"). Lifted out of `modelProvidersOf` (v1.400.7) so the IJ
 *  harness's "Try on…" list marks each MODEL by the same rule; the menu's
 *  answers are unchanged.
 *
 *  v1.230.0 (U5): a keyless API provider served through the logged-in CLI
 *  (`inherited_from`) is flat-rate — it ranks and labels as a CLI
 *  ("included"), never "metered". The daemon names the CLI; /health and
 *  /connections carry the same answer.
 *  v1.352.0 re-review (G21): an endpoint the daemon classes "local" (a fleet
 *  node, a custom URL) but says is OFF the user's network (a cloud API added
 *  on Connections) runs in the cloud: its badge says so, as the reply's
 *  receipt does (`on_this_network`, the same predicate), and it ranks with
 *  the cloud rows. Absent (an older daemon): the class decides, as before. */
export function rowKind(m: ModelOption): string {
  return m.inherited_from
    ? "cli"
    : m.kind === "local" && m.on_this_network === false
      ? "endpoint"
      : m.source === "peer"
        ? "network" // next leaps 42-a: another computer of yours, on your network
        : (m.kind ?? "api");
}

/** How the menu ranks where a provider runs: your own hardware, then your
 *  plans, then metered or outside servers (v1.148.0). */
export const PROVIDER_RANK: Readonly<Record<string, number>> = { local: 0, network: 0, cli: 1, api: 2, endpoint: 2 };

/**
 * Providers for the composer's model menu, LOCAL FIRST (v1.148.0).
 *
 * The menu used to be whatever order the daemon happened to return, with no
 * indication of where anything ran — a 14B on your own box and a metered
 * frontier model read identically. Order is now: your own hardware, then
 * flat-rate subscription CLIs, then metered APIs, then anything currently
 * offline; within local, smallest model first, matching how the router now
 * escalates. `kind` comes from the daemon (one definition, shared with
 * /health), so the label can never disagree with the routing.
 */
export function modelProvidersOf(models: readonly ModelOption[]): ProviderRow[] {
  const seen = new Map<string, ProviderRow>();
  for (const m of models) {
    const kind = rowKind(m);
    const size = typeof m.size_b === "number" ? m.size_b : Number.POSITIVE_INFINITY;
    const prev = seen.get(m.provider);
    if (!prev) {
      seen.set(m.provider, {
        id: m.provider,
        // v1.353.0 (G57): a plain name ("Claude Code", "Your model
        // server"), an endpoint by the label the user gave it — never a
        // raw provider id like "claude-cli" or "opencode-cli".
        label: modelGroupName(m),
        kind,
        available: m.available !== false,
        size,
      });
    } else {
      // A provider is "available" if ANY of its models is, and sorts by its
      // SMALLEST model — the rung the router would reach for first.
      prev.available = prev.available || m.available !== false;
      prev.size = Math.min(prev.size, size);
    }
  }
  return [...seen.values()].sort(byWhereItRuns);
}

/** The menu's provider order: offline last, then local, plans, metered;
 *  within one, the smallest model first. */
function byWhereItRuns(a: ProviderRow, b: ProviderRow): number {
  if (a.available !== b.available) return a.available ? -1 : 1; // offline last
  const ra = PROVIDER_RANK[a.kind] ?? 3;
  const rb = PROVIDER_RANK[b.kind] ?? 3;
  if (ra !== rb) return ra - rb;
  if (a.size !== b.size) return a.size - b.size; // smallest local rung first
  return a.label.localeCompare(b.label);
}

/**
 * ONE "Local models" ROW (2026-12-15; the owner, a screenshot of the chat's
 * menu: two "Your model server" rows, "Custom endpoint", a Mac Studio row and
 * OpenCode, "all local models should simply be behind one option"). The chat
 * menu lists every model that runs on the user's own hardware (this PC or a
 * machine on their network) under one row, `LOCAL_GROUP_ID`, whose panel
 * names where each runs when there is more than one place. A pick is still
 * that model's own `provider::model`: nothing about what runs changes.
 */
export const LOCAL_GROUP_ID = "local-models";
export const LOCAL_GROUP_LABEL = "Local models";
export const LOCAL_GROUP_OFFLINE = "None of your own models is reachable. Set one up on Connections.";

/** A row that runs on the user's own hardware (the "Local models" row). */
export function isLocalRow(m: ModelOption): boolean {
  const kind = rowKind(m);
  return kind === "local" || kind === "network";
}

/** The Settings slots the daemon also lists as a model-server entry reading
 *  the same address (`routes/connections._SLOT_TWINS`): the entry -> its slot. */
const SLOT_TWIN_OF: Readonly<Record<string, string>> = { "fleet-custom": "custom", "fleet-ollama": "ollama" };
/** OpenCode in the chat answers with one of the user's own models, which the
 *  menu already lists: a second way to the same model is not a choice. */
const OPENCODE_PROVIDER = "opencode-cli";

/**
 * The chat menu's rows with the repeats of the user's own models taken out
 * (pure): a model-server entry's copy of a Settings slot's model (the same
 * server, read twice: "Custom endpoint" beside "Your model server"), and
 * OpenCode on a local model while any other local model is listed. `alias` maps a dropped
 * row's value to the one that stands for it, so a saved pick is marked there;
 * `hidden` holds the dropped rows with no stand-in (OpenCode), which Recent
 * leaves out too. A saved pick of one still runs, and the chip still names it.
 */
export function foldLocalRepeats<T extends ModelOption>(
  models: readonly T[],
): { models: T[]; alias: Record<string, string>; hidden: Set<string> } {
  const key = (p: string, m: string) => `${p}::${m}`;
  const listed = new Set(models.map((m) => key(m.provider, m.model)));
  const otherLocal = models.some((m) => m.provider !== OPENCODE_PROVIDER && isLocalRow(m));
  const out: T[] = [];
  const alias: Record<string, string> = {};
  const hidden = new Set<string>();
  for (const m of models) {
    const v = key(m.provider, m.model);
    const slot = SLOT_TWIN_OF[m.provider];
    if (slot && listed.has(key(slot, m.model))) {
      alias[v] = key(slot, m.model);
      continue;
    }
    // Only a LOCAL OpenCode row repeats the user's own models: OpenCode set
    // up with a cloud model is a way to that model, and keeps its row.
    if (m.provider === OPENCODE_PROVIDER && otherLocal && isLocalRow(m)) {
      hidden.add(v);
      continue;
    }
    out.push(m);
  }
  return { models: out, alias, hidden };
}

/** The chat menu's provider rows with every local model under ONE row
 *  (`LOCAL_GROUP_ID`), placed by the same order as the rest; a provider
 *  that also lists a model off the user's network keeps a row for those. */
export function providersWithLocalGroup(models: readonly ModelOption[]): ProviderRow[] {
  const local = models.filter(isLocalRow);
  const rest = modelProvidersOf(models.filter((m) => !isLocalRow(m)));
  if (local.length === 0) return rest;
  const sizes = local.map((m) => (typeof m.size_b === "number" ? m.size_b : Number.POSITIVE_INFINITY));
  const group: ProviderRow = {
    id: LOCAL_GROUP_ID,
    label: LOCAL_GROUP_LABEL,
    kind: "local",
    available: local.some((m) => m.available !== false),
    size: Math.min(...sizes),
  };
  return [group, ...rest].sort(byWhereItRuns);
}

/** The "Local models" panel's rows: by where they run (the menu's provider
 *  order, smallest first), each place's models in the catalog's order. */
export function localGroupRows<T extends ModelOption>(models: readonly T[]): T[] {
  const local = models.filter(isLocalRow);
  const order = modelProvidersOf(local).map((p) => p.id);
  return order.flatMap((id) => local.filter((m) => m.provider === id));
}

/** Badge for a provider row: where it runs, and for a cloud model how it
 *  is paid for (v1.352.0, G21: "included" was a billing word for a model
 *  that runs in the cloud; the receipt under a reply says "local" /
 *  "cloud" in the same words). The title says the cost in full. */
export const KIND_BADGE: Record<string, { text: string; cls: string; title: string }> = {
  local: {
    text: "local",
    cls: "text-tone-success",
    title: "Runs on your own hardware: this PC or a machine on your network. No charge per message.",
  },
  // Next leaps 42-a: a model another computer of yours shares ("on desk").
  network: {
    text: "your network",
    cls: "text-tone-success",
    title:
      "Runs on a paired computer on your network, which lets this one use its models. No charge per message. Its own work goes first.",
  },
  cli: {
    text: "cloud · on your plan",
    cls: "text-tone-info",
    title: "Runs in the cloud through a subscription you already have. No charge per message; your plan's limits apply.",
  },
  api: {
    text: "cloud · pay per use",
    cls: "text-zinc-500",
    title: "Runs in the cloud on your API key. Each message is billed to that account.",
  },
  // v1.352.0 re-review: an endpoint you added that is not on your network.
  endpoint: {
    text: "cloud",
    cls: "text-zinc-500",
    title: "Runs on a server outside your network, at an address you added on Connections. That service sets any charge.",
  },
};

/** The words on the model chip: what it shows, the record behind it (the
 *  chip's inner title) and whether it is the default. */
export interface ModelTrigger {
  text: string;
  raw: string;
  isDefault: boolean;
  /** v1.376.0 (IJ harness): the Iron-Proxy account the session runs on,
   *  shown after the model ("Opus 4.8 · Work"). Absent = no account part. */
  account?: string;
}

/**
 * v1.300.0: the trigger says the picker's label ("Opus 5.5") for a pick
 * whose catalog row carries one; every other case is the plain label.
 * v1.314.0 (composer-footer-jargon): the DEFAULT gets the same lookup, read
 * as "Default: Claude Opus 4.8" — the raw id only when the catalog has no
 * label for it (nothing invented). A default on the scripted demo model is
 * named as that, never as the model id it pretends to be. The raw id the
 * turn will run on stays in `raw` (the trigger's inner title).
 * v1.329.0 (calm chat F7): the chip SHOWS only the name ("Opus 4.8");
 * "Default:" stays in the words a screen reader hears (an sr-only span,
 * `isDefault`) and in the title.
 */
export function modelTriggerOf(
  choice: string,
  models: readonly ModelOption[],
  defaultProviderId: string,
  defaultModelName: string,
): ModelTrigger {
  let label: string;
  if (!choice) {
    label = defaultModelName ? `default · ${defaultModelName}` : "default model";
  } else {
    const { model } = splitChoice(choice);
    label = model || choice.replace("::", " · ");
  }
  let text: string;
  if (!choice) {
    if (!defaultModelName) text = label;
    else if (defaultProviderId === "mock") text = providerDisplay("mock");
    else {
      const row = models.find((m) => m.provider === defaultProviderId && m.model === defaultModelName);
      // v1.359.0 (lane 9B): the menu row's own words (modelText), so the
      // chip never says "subscription" for the row that read "Your Claude
      // plan"; a default the catalog does not list is named the same way.
      text = modelText(row ?? { provider: defaultProviderId, model: defaultModelName }, models);
    }
  } else {
    const { provider, model } = splitChoice(choice);
    const row = models.find((m) => m.provider === provider && m.model === model);
    // v1.329.0: no label → the name people say ("Opus 4.8"), derived only
    // from what the id spells; an id it cannot read stays as it is.
    // v1.359.0 integrate (lane 9B review): a pick /models does not list (yet:
    // a restored thread while the catalog loads, or an endpoint since
    // removed) reads in the menu's words too, never "subscription".
    if (row) text = modelText(row, models);
    else text = provider && model ? modelText({ provider, model }, models) : friendlyModelName(label);
  }
  const raw = !choice
    ? defaultModelName
      ? [defaultProviderId, defaultModelName].filter(Boolean).join(" · ")
      : ""
    : choice.replace("::", " · ");
  return { text, raw, isDefault: !choice && !!defaultModelName };
}

/**
 * The reasoning level chip (v1.263.0), ONLY for a model that offers one (the
 * daemon's catalog says which; the caller draws nothing otherwise).
 * v1.330.0: the chip's WORDS are this span; the native select lies invisibly
 * over it (same box). The select keeps its name, value, keyboard and phone
 * picker. v1.401.2: its list holds the levels only (no "Default" row); with
 * nothing picked it marks the model's own level when known, and a pick of that
 * same level changes nothing, so nothing is sent until the user picks another.
 */
export function ReasoningChip({
  levels,
  value,
  def,
  disabled = false,
  short = false,
  onChange,
}: {
  /** The levels the model offers (never empty: the caller checks). */
  levels: readonly string[];
  /** The picked level ("" = send nothing; the model's default). */
  value: string;
  /** The model's own default level ("" = unknown). */
  def: string;
  disabled?: boolean;
  /** v1.400.0: the toolbar it sits in (lib/toolbarFit) has taken its `short`
   *  step and the chip's words give way to a brain icon (`data-fit-short`,
   *  CSS; a level such as "Medium" keeps its word): its tooltip then leads
   *  with the whole words. */
  short?: boolean;
  onChange: (level: string) => void;
}) {
  const picked = levels.includes(value) ? value : "";
  const words = reasoningChipLabel(picked, def);
  const shown = reasoningShownLevel(levels, picked, def);
  const shortWords = reasoningShortLabel(picked, def);
  return (
    <span
      className={`relative inline-flex h-[30px] shrink-0 items-center rounded-lg pl-2 pr-6 text-[13px] text-zinc-400 transition-colors has-[:focus-visible]:ring-1 has-[:focus-visible]:ring-accent/50 ${
        disabled ? "opacity-40" : "hover:bg-white/[0.06] hover:text-zinc-200"
      }`}
    >
      {/* v1.400.0: the LAST words a tight toolbar gives up — after the model's
          name has truncated and the chips on the left have dropped theirs.
          A level ("Medium") is short and stays; "Reasoning", "Model decides"
          and "Thinking off" give way to a brain (with "Off" for the last).
          The review: the first cut cut the words to "Reaso…". */}
      <span
        aria-hidden
        data-testid="reasoning-chip-words"
        className={`max-w-[10rem] truncate whitespace-nowrap${
          shortWords === null ? "" : " group-data-[fit-short]/fit:hidden"
        }`}
      >
        {words}
      </span>
      {shortWords !== null ? (
        <span
          aria-hidden
          data-testid="reasoning-chip-short"
          className="hidden items-center gap-1 whitespace-nowrap group-data-[fit-short]/fit:inline-flex"
        >
          <Brain size={14} className="shrink-0" />
          {shortWords ? <span>{shortWords}</span> : null}
        </span>
      ) : null}
      <select
        aria-label="Reasoning level"
        data-testid="reasoning-level"
        value={shown}
        onChange={(e) => {
          if (e.target.value !== shown) onChange(e.target.value);
        }}
        disabled={disabled}
        title={short && shortWords !== null ? iconOnlyTitle(words, reasoningTitle(def)) : reasoningTitle(def)}
        className="absolute inset-0 h-full w-full cursor-pointer appearance-none rounded-lg border-0 bg-transparent text-[13px] opacity-0 focus-visible:outline-none disabled:cursor-default"
      >
        {/* v1.326.0: short words for a chip beside the model ("High"); the
            select's name says what they measure. v1.401.2: the levels only,
            in the vendor's words ("Extra" is Claude Code's xhigh); no
            "Default" row. With no level to mark (nothing picked, the model's
            own level unknown or not one of these), a HIDDEN placeholder holds
            the selection: a select whose value matches no option selects its
            first one, so "Low" read as picked and choosing it did nothing. */}
        {shown === "" ? (
          <option value="" disabled hidden className="bg-ink-900 text-zinc-200">
            {words}
          </option>
        ) : null}
        {levels.map((lvl) => (
          <option key={lvl} value={lvl} className="bg-ink-900 text-zinc-200">
            {levelWords(lvl) || lvl}
          </option>
        ))}
      </select>
      <ChevronDown size={12} aria-hidden className="pointer-events-none absolute right-2 text-zinc-500" />
    </span>
  );
}

/**
 * How hard the model thinks, for a model server that runs each effort as its
 * own model (lib/effortVariants: `glm-5.3-flash`, `-fast`, `-think`). Drawn
 * beside the model chip ONLY when the picked model has more than one effort;
 * a pick here is the server's own model for that effort, so the turn goes
 * where it went before. Same look as the Reasoning chip.
 */
export function EffortChip({
  efforts,
  value,
  disabled = false,
  onChange,
}: {
  /** The efforts the server offers for the picked model (two or more). */
  efforts: readonly Effort[];
  /** The effort the pick runs at. */
  value: Effort;
  disabled?: boolean;
  onChange: (effort: Effort) => void;
}) {
  const words = EFFORT_WORDS[value];
  return (
    <span
      className={`relative inline-flex h-[30px] shrink-0 items-center rounded-lg pl-2 pr-6 text-[13px] text-zinc-400 transition-colors has-[:focus-visible]:ring-1 has-[:focus-visible]:ring-accent/50 ${
        disabled ? "opacity-40" : "hover:bg-white/[0.06] hover:text-zinc-200"
      }`}
    >
      <span aria-hidden data-testid="effort-chip-words" className="whitespace-nowrap">
        {words}
      </span>
      <select
        aria-label="Reasoning level"
        data-testid="effort-level"
        value={value}
        onChange={(e) => {
          const next = e.target.value as Effort;
          if (next !== value) onChange(next);
        }}
        disabled={disabled}
        title={EFFORT_TITLE}
        className="absolute inset-0 h-full w-full cursor-pointer appearance-none rounded-lg border-0 bg-transparent text-[13px] opacity-0 focus-visible:outline-none disabled:cursor-default"
      >
        {efforts.map((e) => (
          <option key={e || "normal"} value={e} className="bg-ink-900 text-zinc-200">
            {EFFORT_WORDS[e]}
          </option>
        ))}
      </select>
      <ChevronDown size={12} aria-hidden className="pointer-events-none absolute right-2 text-zinc-500" />
    </span>
  );
}

/** v1.376.0: an account's state in the IJ harness's menu — its words, and a
 *  second cue beyond colour: a mark for a state that asks the user to act,
 *  a small meter for a percent the vendor sent. */
function AccountState({ state }: { state: MenuAccount["state"] }) {
  if (!state.text) return null;
  return (
    <span
      data-testid="model-account-state"
      data-kind={state.kind}
      className={`flex min-w-0 items-center gap-1 text-[11px] ${state.warn ? "text-tone-warn" : "text-zinc-500"}`}
    >
      {state.warn ? <CircleAlert size={11} aria-hidden data-testid="model-account-warn" className="shrink-0" /> : null}
      {typeof state.percent === "number" ? (
        <span aria-hidden data-testid="model-account-meter" className="h-1 w-6 shrink-0 overflow-hidden rounded-full bg-white/[0.08]">
          <span
            className={`block h-full rounded-full ${state.warn ? "bg-tone-warn" : "bg-accent"}`}
            style={{ width: `${Math.max(2, Math.min(100, state.percent))}%` }}
          />
        </span>
      ) : null}
      {/* Wraps rather than cuts: "resets 4:12 PM" is the part that matters. */}
      <span className="min-w-0 break-words">{state.text}</span>
    </span>
  );
}

/** The menu, at the chip on the page's top layer (its edges and its height
 *  come from lib/modelMenuPlacement). A column: the filter box on top, the
 *  rows scrolling under it, "Make this my default" at the bottom. */
const MODEL_MENU =
  "fixed z-50 flex w-60 max-w-[calc(100vw-1rem)] flex-col rounded-xl border border-white/10 bg-ink-900 p-1 shadow-lg shadow-black/40";
/** The open menu's id, named by the chip (`aria-controls`): on the page's
 *  top layer the menu is no longer the element after the chip, so a screen
 *  reader is told where it is. One menu is open at a time. */
export const MODEL_MENU_ID = "ij-model-menu";
/** The rows between the filter box and the footer: the part that scrolls. */
const MODEL_MENU_LIST = "min-h-0 overflow-y-auto overscroll-contain";

/** The menu's edges and height for a placement. Before the first placement
 *  (one layout pass, before paint) it sits at the window's corner to be
 *  measured — never hidden: the filter box takes the focus in that same
 *  pass, and a hidden box cannot. The phone sheet: its classes place it. */
function menuStyle(place: ModelMenuPlacement | "sheet" | null): CSSProperties | undefined {
  if (place === "sheet") return undefined;
  if (!place) return { left: 0, top: 0 };
  return place.side === "above"
    ? { left: place.left, bottom: place.bottom, maxHeight: place.maxHeight }
    : { left: place.left, top: place.top, maxHeight: place.maxHeight };
}
/** v1.376.0 (IJ harness): below `sm` the menu is a sheet along the window's
 *  bottom edge that scrolls inside — with a company's ways and accounts (and
 *  a model panel opened under its row) it is taller than the room above the
 *  chip, and it ran past the window's top at 390 px (measured in a real
 *  browser, e2e/ij-harness.spec.ts). */
const MODEL_MENU_PHONE_SHEET =
  "max-sm:fixed max-sm:inset-x-2 max-sm:bottom-2 max-sm:mb-0 max-sm:w-auto max-sm:max-h-[70dvh] max-sm:overflow-y-auto";
/** The sheet's width: below it, the harness menu is a sheet. */
const PHONE_QUERY = "(max-width: 639.98px)";

/** A provider's model panel: beside its row. */
const MODEL_PANEL =
  "absolute right-full z-30 mr-1 w-56 rounded-xl border border-white/10 bg-ink-900 p-1 shadow-lg shadow-black/40";
/** v1.376.0 (IJ harness): below `sm` the panel opens UNDER its row, inside
 *  the menu — beside it, a phone's window has no room on the left (the
 *  menu sits by Send at the right edge), so an account's models could not
 *  be reached. The chat's menu does the same (review, 2026-10-24): beside
 *  the menu the panel was shifted back into the window, over the rows it
 *  belongs to. */
const MODEL_PANEL_PHONE_INLINE = "max-sm:static max-sm:mr-0 max-sm:mt-0.5 max-sm:w-full";

/** v1.424.0 (D6): the CHAT's Iron-Proxy accounts, per subscription CLI
 *  (lib/harnessModelMenu `cliAccounts` — the harness menu's own rule). */
export interface ChatAccounts {
  /** cli provider -> its account entries (null / absent = none: its row is
   *  the one row it was). */
  byProvider: ReadonlyMap<string, MenuAccount[] | null>;
  /** The account this chat runs on ("" = none: Iron-Proxy's normal pick). */
  current: string;
  /** Iron-Proxy's own note (off, needs an update), "" when none. */
  note: string;
}

/** v1.424.0 (D6): the chat's "no account of its own" entry under a CLI. */
export const ANY_ACCOUNT_WORDS = "Any free account";
// Wave D item 33 (canon row 29): on the chat and coding surfaces the account
// manager is "your accounts"; its program name stays on its Connections card.
export const ANY_ACCOUNT_STATE = "the first free account is used";

/** Why a harness filter / Recent row cannot be picked ("" = it can). */
/** v1.445.0 (ease-of-use review item 2): a provider row's name, and on a
 *  greyed row the reason in words on the screen (it used to be a hover
 *  tooltip only, which a touch screen never shows). */
function RowName({ label, available }: { label: string; available: boolean }) {
  return (
    <>
      <span className="min-w-0 truncate">{label}</span>
      {available ? null : (
        <span data-testid="model-row-reason" className="shrink-0 text-[11px] text-zinc-500">
          {NOT_CONNECTED_YET}
        </span>
      )}
    </>
  );
}

/** The same reason after a filter or Recent row's provider name. */
function NotConnectedTail() {
  return <span data-testid="model-row-reason">{` · ${NOT_CONNECTED_YET.toLowerCase()}`}</span>;
}

function matchBlocked(m: MenuMatch): string {
  if (m.row.available === false) return `${m.group} isn't connected`;
  if (m.account && !m.account.pickable) return `${m.account.name}: ${m.account.state.text}. ${m.account.reason}`;
  return "";
}

/** The model chip and its menu. */
export function ModelMenu({
  open,
  onOpenChange,
  choice,
  models,
  trigger,
  onPick,
  disabled = false,
  disabledTitle = "Start a new chat to switch models",
  localOnlyLine,
  onMakeDefault,
  defaultNote = "",
  companies,
  chatAccounts,
  onConnect,
  recordFolder,
  foldEfforts = false,
  oneLocalGroup = false,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The current pick ("provider::model", "" = the default). */
  choice: string;
  /** The catalog (lib/useModels — the whole list, unavailable rows greyed). */
  models: ModelOption[];
  trigger: ModelTrigger;
  /** A row was picked ("" = the default model). The menu closes itself.
   *  v1.376.0: `account` — the Iron-Proxy account the row was picked under
   *  (the IJ harness's menu only; the chat's picks never carry one). */
  onPick: (value: string, account?: string) => void;
  disabled?: boolean;
  disabledTitle?: string;
  /** v1.332.0: the one line a "local only" conversation adds to the menu. */
  localOnlyLine?: string | null;
  /** "Make this my default": the caller saves it (absent = not offered). */
  onMakeDefault?: () => void;
  /** What the last "Make this my default" said. */
  defaultNote?: string;
  /** v1.376.0 (IJ harness only): one group per COMPANY, the ways to reach
   *  it, and the Iron-Proxy accounts (lib/harnessModelMenu). Absent = the
   *  chat's menu, one row per provider, exactly as before. */
  companies?: CompanyMenu;
  /** v1.424.0 (D6, the CHAT page only): the Iron-Proxy accounts of each
   *  subscription CLI. A Claude Code / Codex / Grok row with accounts lists
   *  "Any free account" and then one entry per account (the harness menu's
   *  entries, `cliAccounts`), each opening that CLI's models; a pick under an
   *  account names it (`onPick(value, account)`). Absent, or a CLI with none
   *  (Iron-Proxy off): the row exactly as before. */
  chatAccounts?: ChatAccounts;
  /** v1.445.0 (ease-of-use review item 2): the menu ends with a "Connect a
   *  model…" row. It closes the menu and calls this, which shows the connect
   *  choices where the user is and answers true (lib/demoExit.openConnect);
   *  false lets the row's link go to Settings › Connections. Absent: no row
   *  (the IJ harness's menu, exactly as before). */
  onConnect?: () => boolean;
  /** Next leaps 28-a (a coding session's menu only): the folder whose coding
   *  record goes under each model row. Absent: no line, no read. */
  recordFolder?: string | null;
  /** The chat composer only: a model server's `x-fast` / `x-think` rows are
   *  listed once, as `x` (lib/effortVariants); the composer's EffortChip
   *  picks among them. Absent: one row per model, exactly as before. */
  foldEfforts?: boolean;
  /** The chat composer only (2026-12-15): every model on the user's own
   *  hardware under ONE "Local models" row, each listed once
   *  (`foldLocalRepeats`, `providersWithLocalGroup`). Absent: one row per
   *  provider, exactly as before. */
  oneLocalGroup?: boolean;
}) {
  const popRef = useRef<HTMLDivElement>(null);
  // Next leaps 28-a: read once per opening (never while closed).
  const record = useCodingRecord(recordFolder, open);
  // Next leaps 28-b: "This folder's record", opened from the menu's quiet
  // press (a coding session's menu only, and only when there is a record).
  const [recordOpen, setRecordOpen] = useState(false);
  /** A model row's name — and, in a coding session's menu, the muted line
   *  under it ("" on record = none). Without `recordFolder` the chat's own
   *  markup, exactly as before. */
  const nameCell = (title: string | undefined, text: string, value: string) => {
    if (!recordFolder) {
      return (
        <span className="min-w-0 truncate" title={title}>
          {text}
        </span>
      );
    }
    const said = jarvisLine(record, value);
    return (
      <span className="min-w-0">
        <span className="block truncate" title={title}>
          {text}
        </span>
        {said ? (
          <span data-testid="model-record" className="block whitespace-normal break-words font-sans text-[11px] text-zinc-500">
            {said}
          </span>
        ) : null}
      </span>
    );
  };
  const [sub, setSub] = useState<string | null>(null);
  // v1.277.0: FIND A MODEL BY TYPING, AND THE LAST PICKS FIRST. The tree below
  // is 12 providers deep on the daily driver; a typed word lists every model
  // whose id, provider or name contains it (Enter picks the first), and an
  // empty box opens on the last three picks. Both are read when the menu
  // opens, never per keystroke of the composer (S-05).
  const [filter, setFilter] = useState("");
  const [activeIdx, setActiveIdx] = useState<number | null>(null);
  const [recent, setRecent] = useState<string[]>([]);
  // Each opening starts from an empty box, no open panel and the last picks.
  // Reset WHILE RENDERING the opening (React's "adjust state when a prop
  // changes"), not in an effect: the menu is measured before paint to choose
  // where it goes, and an effect's reset landed after that measurement — a
  // menu reopened on a typed word was placed for one row, then drew all of
  // them squeezed into the room on the wrong side.
  const [openedFor, setOpenedFor] = useState(false);
  if (open !== openedFor) {
    setOpenedFor(open);
    if (open) {
      setFilter("");
      setActiveIdx(null);
      setSub(null);
      setRecent(readRecentModels());
    }
  }

  // Keep the keyboard-highlighted search result scrolled into view.
  useEffect(() => {
    if (!open || !filter.trim() || activeIdx === null) return;
    const el = menuRef.current?.querySelector<HTMLElement>('[data-testid="model-match"][data-active="true"]');
    el?.scrollIntoView?.({ block: "nearest" });
  }, [open, filter, activeIdx]);
  // v1.401.2: the chat's rows with the CLI's own-default row folded into the
  // model it runs ("Your Claude plan" was Opus 5.5 under a second name); a
  // saved pick of it is marked on that model (`plan.alias`).
  const plan = useMemo(() => foldPlanRows(models), [models]);
  // v1.640.0: a keyless "Anthropic" served by Claude Code is listed once,
  // under Claude Code (the harness folds it the same way, companyMenu).
  // 2026-12-15 (`oneLocalGroup`): the repeats of the user's own models are
  // taken out first, so the effort fold below sees each model once.
  const localFold = useMemo(
    () => (oneLocalGroup ? foldLocalRepeats(foldServedApis(plan.models).models) : null),
    [plan, oneLocalGroup],
  );
  const served = useMemo(() => {
    const s0 = foldServedApis(plan.models);
    const s = localFold
      ? {
          models: localFold.models,
          alias: {
            ...localFold.alias,
            ...Object.fromEntries(Object.entries(s0.alias).map(([k, v]) => [k, localFold.alias[v] ?? v])),
          },
        }
      : s0;
    if (!foldEfforts) return s;
    const e = foldEffortVariants(s.models);
    const alias: Record<string, string> = {};
    for (const [k, v] of Object.entries(s.alias)) alias[k] = e.alias[v] ?? v;
    return { models: e.models, alias: { ...e.alias, ...alias } };
  }, [plan, foldEfforts, localFold]);
  const matches = useMemo(
    // Named from the WHOLE catalog: a machine's name ("DGX Spark") can live on a
    // model-server twin the local fold took out (`foldLocalRepeats`).
    () => matchModels(served.models, filter, MODEL_FILTER_MAX, models),
    [served, filter, models],
  );
  const providers = useMemo(
    () =>
      localFold
        ? providersWithLocalGroup(localFold.models)
        : modelProvidersOf(foldServedApis(models).models),
    [models, localFold],
  );
  /** v1.640.0: Claude Code's update press: idle, opened, or its error. */
  const [cliUpdate, setCliUpdate] = useState<"" | "busy" | "opened" | string>("");
  const cliUpdateBusyRef = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  // v1.376.0 (IJ harness): the rows listed (a keyless API folded into the
  // CLI that serves it), the pick as that list spells it, and the filter and
  // Recent rows, each on the account it runs on. The chat: its own catalog
  // and pick, untouched.
  const listed = companies ? companies.models : served.models;
  const planChoice = plan.alias[choice] ?? choice;
  const chosen = companies ? companies.choice : (served.alias[planChoice] ?? planChoice);
  /** The chat's Recent picks as the folded list spells them, each once. */
  const chatRecent = useMemo(
    () =>
      [
        ...new Set(
          recent
            .filter((v) => !localFold?.hidden.has(v))
            .map((v) => plan.alias[v] ?? v)
            .map((v) => served.alias[v] ?? v),
        ),
      ],
    [recent, plan, served, localFold],
  );
  const companyMatches = useMemo(
    () => (companies ? companies.match(filter, MODEL_FILTER_MAX) : []),
    [companies, filter],
  );
  const companyRecent = useMemo(() => (companies ? companies.recent(recent) : []), [companies, recent]);
  // v1.376.0: on a phone the harness menu is a sheet that scrolls, and a
  // model panel opens under its row: bring the panel into view.
  const menuRef = useRef<HTMLDivElement>(null);
  /** Review (harness only): Escape closes the menu from ANY row (a phone's
   *  sheet is all rows) and hands focus back to the chip that opened it. */
  const chipRef = useRef<HTMLButtonElement>(null);
  const closeToChip = () => {
    onOpenChange(false);
    setSub(null);
    chipRef.current?.focus();
  };
  /** The menu is on the page's top layer — the END of the page in tab order —
   *  so Tab keeps the order it had when the menu sat right after the chip:
   *  Shift+Tab from its first control goes back to the chip, and Tab from its
   *  last moves on from the chip (to the next control in the box) instead of
   *  out of the page. The menu stays open either way, as it did. */
  const tabAcrossTheEdge = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    const items = Array.from(
      e.currentTarget.querySelectorAll<HTMLElement>("input:not([disabled]), button:not([disabled])"),
    );
    if (items.length === 0) return;
    const at = document.activeElement;
    if (e.shiftKey && at === items[0]) {
      e.preventDefault();
      chipRef.current?.focus();
    } else if (!e.shiftKey && at === items[items.length - 1]) {
      // No preventDefault: the browser's own Tab then moves on from the chip.
      chipRef.current?.focus();
    }
  };
  useEffect(() => {
    if (!sub || typeof window === "undefined") return;
    if (!window.matchMedia?.(PHONE_QUERY)?.matches) return;
    const panel = menuRef.current?.querySelector<HTMLElement>('[data-testid="model-sub"]');
    // The row AND its panel (the panel is capped to fit under its row in
    // what the list shows — components/chat/FitPanel), not the panel alone,
    // which scrolled the row it belongs to out of sight.
    const rowAndPanel = panel?.parentElement ?? panel;
    rowAndPanel?.scrollIntoView?.({ block: "nearest" });
  }, [sub]);
  useEffect(() => {
    if (!open) return;
    // The menu is portaled: it is not inside the chip's wrapper, so a press
    // in it is checked on its own.
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node;
      if (!popRef.current?.contains(t) && !menuRef.current?.contains(t)) {
        onOpenChange(false);
        setSub(null);
      }
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open, onOpenChange]);

  // WHERE THE MENU GOES (lib/modelMenuPlacement). `null` = not placed yet
  // (measured at the window's corner for the one layout pass before paint);
  // "sheet" = the IJ harness's phone sheet, whose classes place it along the
  // window's bottom.
  const listRef = useRef<HTMLDivElement>(null);
  const filterRef = useRef<HTMLInputElement>(null);
  const [place, setPlace] = useState<ModelMenuPlacement | "sheet" | null>(null);
  const placeRef = useRef<ModelMenuPlacement | "sheet" | null>(null);
  /** The chip has been seen with a box this opening (it can vanish later:
   *  a question takes the composer's place). */
  const chipSeenRef = useRef(false);
  function placeMenu(redecide: boolean) {
    const chip = chipRef.current;
    const menu = menuRef.current;
    if (!chip || !menu || typeof window === "undefined") return;
    const prev = placeRef.current;
    let next: ModelMenuPlacement | "sheet";
    if (companies && window.matchMedia?.(PHONE_QUERY)?.matches) {
      next = "sheet";
    } else {
      const r = chip.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) chipSeenRef.current = true;
      const list = listRef.current;
      // Its whole height, rows and all, even while a cap holds it shorter.
      const natural = list
        ? menu.offsetHeight - list.clientHeight + list.scrollHeight
        : menu.scrollHeight + (menu.offsetHeight - menu.clientHeight);
      next = modelMenuPlacement(
        { top: r.top, bottom: r.bottom, left: r.left, right: r.right },
        menuViewport(),
        { width: menu.offsetWidth || MENU_WIDTH_PX, height: natural },
        { topLimit: appTopLimit(), keepSide: !redecide && prev && prev !== "sheet" ? prev.side : undefined },
      );
    }
    const same = next === "sheet" || prev === "sheet" ? next === prev : samePlacement(prev, next);
    if (same) return;
    placeRef.current = next;
    setPlace(next);
  }
  // On open, and when the catalog changes under an open menu (the models
  // load after it opened), the side is chosen again from the menu's real
  // height — before paint. A typed filter keeps the side it opened on: the
  // cap is the room on that side, whatever the rows.
  const listKey = `${models.length}:${companies?.models.length ?? -1}:${companies?.entries.length ?? -1}`;
  const hasLocalOnlyLine = !!localOnlyLine;
  useLayoutEffect(() => {
    if (!open) {
      placeRef.current = null;
      chipSeenRef.current = false;
      setPlace(null);
      return;
    }
    placeMenu(true);
    // `placeMenu` reads refs and this render's props.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, listKey, hasLocalOnlyLine]);
  // The filter box takes the focus once per opening (it used to be an
  // `autoFocus`), WITHOUT scrolling anything to it: the menu is on the top
  // layer, so nothing behind it needs to move. Inside the composer, the
  // focus scrolled the chat's clipped section to "show" a box above it.
  useLayoutEffect(() => {
    if (open) filterRef.current?.focus({ preventScroll: true });
  }, [open]);
  // The menu is fixed to the window: it follows the chip when the page
  // scrolls, is placed again when the window changes size, and closes when
  // the chip goes away under it.
  //
  // Review (2026-10-24): a scroll and a resize are not the only things that
  // move the chip. "Make this my default" ends the demo strip above the page,
  // a notice comes or goes above the composer — the chip moves, no event
  // fires, and a fixed menu stays where the chip WAS. So while the menu is
  // open the chip's box is read once a frame (one read; the menu is placed
  // again only when the box changed), which also sees the chip go away.
  useEffect(() => {
    if (!open) return;
    const follow = (e: Event) => {
      if (menuRef.current && e.target instanceof Node && menuRef.current.contains(e.target)) return;
      placeMenu(false);
    };
    const resized = () => placeMenu(true);
    window.addEventListener("scroll", follow, true);
    window.addEventListener("resize", resized);
    let frame = 0;
    let last = "";
    const watch = () => {
      const chip = chipRef.current;
      if (chip) {
        const r = chip.getBoundingClientRect();
        const box = `${r.left},${r.top},${r.width},${r.height}`;
        if (box !== last) {
          last = box;
          if (r.width > 0 && r.height > 0) placeMenu(false);
          else if (chipSeenRef.current) {
            onOpenChange(false);
            setSub(null);
            return;
          }
        }
      }
      frame = window.requestAnimationFrame(watch);
    };
    if (typeof window.requestAnimationFrame === "function") frame = window.requestAnimationFrame(watch);
    return () => {
      window.removeEventListener("scroll", follow, true);
      window.removeEventListener("resize", resized);
      if (frame) window.cancelAnimationFrame(frame);
    };
    // `placeMenu` and `onOpenChange` are read at the event; this runs once
    // per opening.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  /** The ONE way a menu row picks: the caller's choice, the menu, the memory.
   *  v1.376.0: a row under an Iron-Proxy account names it (harness only). */
  function pick(v: string, account?: string) {
    // v1.424.0: "" = the chat's "Any free account" (no account, said).
    if (account !== undefined) onPick(v, account);
    else onPick(v);
    onOpenChange(false);
    setSub(null);
    if (v) setRecent(rememberRecentModel(v));
    // The IJ harness reads its keys (Esc stops a reply) by where the focus
    // is: the row picked was inside the harness until the menu moved to the
    // page's top layer, so the focus goes back to the chip, inside it.
    if (companies) chipRef.current?.focus();
  }

  /** Where a provider runs, and how it is paid for (a provider row and, in
   *  the harness, a way to reach a company). */
  const kindBadge = (kind: string, available: boolean) => (
    <span
      data-testid="model-kind-badge"
      title={available ? (KIND_BADGE[kind] ?? KIND_BADGE.api).title : undefined}
      className={`shrink-0 text-[10px] ${(KIND_BADGE[kind] ?? KIND_BADGE.api).cls}`}
    >
      {available ? (KIND_BADGE[kind] ?? KIND_BADGE.api).text : "offline"}
    </span>
  );

  /** A provider's models in its side panel. `account` (harness only): the
   *  Iron-Proxy account they are listed under — a pick switches to it, and a
   *  row is marked only under the account the session runs on. */
  const modelRows = (provider: string, account?: MenuAccount, anyAccount = false) => {
    const group = provider === LOCAL_GROUP_ID;
    const rows = group
      ? localGroupRows(listed)
      : listed.filter((m) => m.provider === provider && !(localFold && isLocalRow(m)));
    // "Local models": where each runs, only when there is more than one place.
    const places = group ? new Set(rows.map((m) => modelGroupName(m))).size : 0;
    return rows.map((m) => {
        const v = `${m.provider}::${m.model}`;
        // v1.424.0: under the chat's "Any free account", a row is the pick
        // only while the chat has no account of its own.
        const on = chosen === v && (anyAccount ? !chatAccounts?.current : !account || account.current);
        const offline = group && m.available === false;
        return (
          <button
            key={v}
            type="button"
            onClick={() => pick(v, anyAccount ? "" : account?.id)}
            disabled={offline}
            className={`flex w-full items-center rounded-lg px-2.5 py-1.5 text-left font-mono text-[12px] transition-colors hover:bg-white/[0.06] ${
              group ? "disabled:cursor-not-allowed disabled:opacity-45 disabled:hover:bg-transparent " : ""
            }${on ? "text-accent-soft" : "text-zinc-300"}`}
          >
            {places > 1 || offline ? (
              <span className="min-w-0">
                <span className="block truncate" title={modelTitle(m, models)}>
                  {modelText(m, models)}
                </span>
                <span data-testid="model-where" className="block truncate font-sans text-[11px] text-zinc-500">
                  {modelGroupName(m)}
                  {offline ? <NotConnectedTail /> : null}
                </span>
              </span>
            ) : (
              nameCell(modelTitle(m, models), modelText(m, models), v)
            )}
            <span className="ml-1.5 inline-flex shrink-0 items-center gap-1">
              <ModelRowChips m={m} />
            </span>
            {on && <Check size={11} className="ml-auto shrink-0" />}
          </button>
        );
      });
  };

  /** A model's side panel, beside the row that opened it. */
  const modelPanel = (provider: string, account?: MenuAccount, anyAccount = false) => (
    /* Anchored to the BOTTOM so a long catalog (OpenRouter)
       grows UPWARD over the chat area instead of being
       clipped at the card edge — and v1.350.1: never past
       the WINDOW's top (FitPanel caps it to the room above,
       or opens it downward when a row sits high). It FLOATS
       (fixed at its row): the menu's rows scroll, and the
       scrolling list would clip a panel hanging out of it.
       The harness's phone sheet keeps it under its row. */
    <FitPanel
      testId="model-sub"
      className={`${MODEL_PANEL} ${MODEL_PANEL_PHONE_INLINE}`}
      float
      inlineQuery={PHONE_QUERY}
      refitKey={place}
    >
      {modelRows(provider, account, anyAccount)}
      {provider === "claude-cli" && !companies && cliUpdateNote()}
    </FitPanel>
  );

  /** v1.640.0: an out-of-date Claude Code keeps its old model list (Opus 4.8
   *  while Opus 5.5 is out). Say so under its models and offer the update:
   *  the press runs Claude Code's own installer in a Build terminal the user
   *  watches (lib/cliInstall); the new models show once the list is read
   *  again (every 10 minutes). */
  const cliUpdateNote = () => {
    const newer = listed.find((m) => m.provider === "claude-cli" && m.cli_newer?.length)?.cli_newer;
    if (!newer?.length) return null;
    const start = async () => {
      if (cliUpdateBusyRef.current) return;
      cliUpdateBusyRef.current = true;
      setCliUpdate("busy");
      try {
        await launchInstall("claude");
        if (mountedRef.current) setCliUpdate("opened");
      } catch (e) {
        if (mountedRef.current) setCliUpdate(e instanceof Error ? e.message : String(e));
      } finally {
        cliUpdateBusyRef.current = false;
      }
    };
    return (
      <div data-testid="claude-code-outdated" className="mt-1 border-t border-white/[0.06] px-2.5 pb-1 pt-2 text-[11px] leading-snug text-zinc-400">
        <p>{cliOutdatedLine(newer)}</p>
        {cliUpdate === "opened" ? (
          <p className="mt-1 text-zinc-300">
            A Build terminal opened and is updating Claude Code. The new models show here within 10 minutes of it finishing.
          </p>
        ) : (
          <button
            type="button"
            onClick={start}
            disabled={cliUpdate === "busy"}
            className="mt-1.5 rounded-md bg-white/[0.08] px-2 py-1 text-[11px] text-zinc-200 hover:bg-white/[0.12] disabled:opacity-60"
          >
            Update Claude Code
          </button>
        )}
        {cliUpdate && cliUpdate !== "busy" && cliUpdate !== "opened" && (
          <p role="alert" className="mt-1 text-tone-danger">{cliUpdate}</p>
        )}
      </div>
    );
  };

  /** One provider's row and its panel (the chat's tree; in the harness every
   *  provider that is not a company's). */
  const providerRow = (p: ProviderRow) => (
    <div key={p.id} className="relative">
      <button
        type="button"
        data-testid={p.id === LOCAL_GROUP_ID ? "model-local-group" : undefined}
        onClick={() => setSub(sub === p.id ? null : p.id)}
        disabled={!p.available}
        title={
          p.id === LOCAL_GROUP_ID
            ? p.available
              ? KIND_BADGE.local.title
              : LOCAL_GROUP_OFFLINE
            : p.available
              ? undefined
              : `${p.label} isn't connected. Set it up on Connections.`
        }
        aria-expanded={sub === p.id}
        className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-[12px] transition-colors hover:bg-white/[0.06] disabled:cursor-not-allowed disabled:opacity-45 disabled:hover:bg-transparent ${
          (
            p.id === LOCAL_GROUP_ID
              ? localGroupRows(listed).some((m) => `${m.provider}::${m.model}` === chosen)
              : splitChoice(chosen).provider === p.id &&
                !(localFold && listed.some((m) => `${m.provider}::${m.model}` === chosen && isLocalRow(m)))
          )
            ? "text-accent-soft"
            : "text-zinc-300"
        }`}
      >
        <RowName label={p.label} available={p.available} />
        {/* Where it runs — the whole point of the reorder: a list
            you can act on without knowing which of your
            providers costs money. "Local models" says it in its name. */}
        {p.id === LOCAL_GROUP_ID ? null : kindBadge(p.kind, p.available)}
        <ChevronRight size={12} className="ml-auto shrink-0 text-zinc-500" />
      </button>
      {sub === p.id && modelPanel(p.id)}
    </div>
  );

  /** v1.376.0: a harness filter / Recent row — the model, and where it runs
   *  (the way to the company, and the account when it has one). */
  const matchRow = (m: MenuMatch, testId: string, active = false) => {
    const blocked = matchBlocked(m);
    const on = chosen === m.value && (!m.account || m.account.current);
    return (
      <button
        key={`${testId}-${m.value}-${m.account?.id ?? ""}`}
        type="button"
        data-testid={testId}
        data-account={m.account?.id}
        data-active={active ? "true" : undefined}
        onClick={() => pick(m.value, m.account?.id)}
        disabled={!!blocked}
        title={blocked || undefined}
        className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left font-mono text-[12px] transition-colors hover:bg-white/[0.06] disabled:cursor-not-allowed disabled:opacity-45 ${
          active ? "bg-white/[0.08]" : ""
        } ${on ? "text-accent-soft" : "text-zinc-300"}`}
      >
        {nameCell(modelTitle(m.row, models), modelText(m.row, models), m.value)}
        <ModelRowChips m={m.row} />
        <span className="ml-auto flex min-w-0 shrink items-center gap-1 font-sans text-[10px] text-zinc-500">
          <span className="min-w-0 truncate">{m.group}</span>
          {m.account?.state.warn ? (
            <CircleAlert size={10} aria-label={m.account.state.text} className="shrink-0 text-tone-warn" />
          ) : null}
        </span>
      </button>
    );
  };

  /** v1.376.0: a way to reach a company with no accounts — one row. */
  const wayRow = (w: MenuWay) => (
    <div key={w.provider} className="relative">
      <button
        type="button"
        data-testid={`model-way-${w.provider}`}
        onClick={() => setSub(sub === w.provider ? null : w.provider)}
        disabled={!w.available}
        title={w.available ? undefined : `${w.label} isn't connected. Set it up on Connections.`}
        aria-expanded={sub === w.provider}
        className={`flex w-full items-center gap-2 rounded-lg py-1.5 pl-5 pr-2.5 text-left text-[12px] transition-colors hover:bg-white/[0.06] disabled:cursor-not-allowed disabled:opacity-45 disabled:hover:bg-transparent ${
          splitChoice(chosen).provider === w.provider ? "text-accent-soft" : "text-zinc-300"
        }`}
      >
        <RowName label={w.label} available={w.available} />
        {kindBadge(w.kind, w.available)}
        <ChevronRight size={12} className="ml-auto shrink-0 text-zinc-500" />
      </button>
      {sub === w.provider && modelPanel(w.provider)}
    </div>
  );

  /** v1.376.0: a way reached through Iron-Proxy accounts — its name and how
   *  it is paid for, then ONE entry per account: name, plan, state in words,
   *  the session's own marked; one that cannot serve is shown, not picked. */
  const accountWay = (w: MenuWay, accounts: MenuAccount[], chat = false) => (
    <div key={w.provider} data-testid={`model-way-${w.provider}`}>
      <p className="flex items-center gap-2 py-1 pl-5 pr-2.5 text-[12px] text-zinc-400">
        <span className="min-w-0 truncate">{w.label}</span>
        {kindBadge(w.kind, w.available)}
      </p>
      {w.note ? <p className="pb-1 pl-5 pr-2.5 text-[11px] text-tone-warn">{w.note}</p> : null}
      {/* v1.424.0 (D6): the chat may also run on no account of its own —
          Iron-Proxy then picks, exactly as before accounts could be chosen. */}
      {chat ? (
        <div className="relative">
          <button
            type="button"
            data-testid={`model-account-any-${w.provider}`}
            data-current={!chatAccounts?.current ? "true" : undefined}
            onClick={() => setSub(sub === `${w.provider}@` ? null : `${w.provider}@`)}
            disabled={!w.available}
            title={w.available ? undefined : `${w.label} isn't connected. Set it up on Connections.`}
            aria-expanded={sub === `${w.provider}@`}
            className={`flex w-full items-center gap-2 rounded-lg py-1.5 pl-7 pr-2.5 text-left text-[12px] transition-colors hover:bg-white/[0.06] disabled:cursor-not-allowed disabled:opacity-60 disabled:hover:bg-transparent ${
              !chatAccounts?.current && splitChoice(chosen).provider === w.provider ? "text-accent-soft" : "text-zinc-300"
            }`}
          >
            <span className="flex min-w-0 flex-1 flex-col">
              <span className="min-w-0 truncate">{ANY_ACCOUNT_WORDS}</span>
              <span className="text-[11px] text-zinc-500">{ANY_ACCOUNT_STATE}</span>
            </span>
            <ChevronRight size={12} className="ml-auto shrink-0 text-zinc-500" />
          </button>
          {sub === `${w.provider}@` && modelPanel(w.provider, undefined, true)}
        </div>
      ) : null}
      {accounts.map((a) => {
        const key = `${w.provider}@${a.id}`;
        const blocked = !w.available
          ? `${w.label} isn't connected. Set it up on Connections.`
          : a.pickable
            ? ""
            : `${a.state.text}. ${a.reason}`;
        return (
          <div key={key} className="relative">
            <button
              type="button"
              data-testid={`model-account-${a.id}`}
              data-current={a.current ? "true" : undefined}
              onClick={() => setSub(sub === key ? null : key)}
              disabled={!!blocked}
              title={blocked || undefined}
              aria-expanded={sub === key}
              className={`flex w-full items-center gap-2 rounded-lg py-1.5 pl-7 pr-2.5 text-left text-[12px] transition-colors hover:bg-white/[0.06] disabled:cursor-not-allowed disabled:opacity-60 disabled:hover:bg-transparent ${
                a.current ? "text-accent-soft" : "text-zinc-300"
              }`}
            >
              <span className="flex min-w-0 flex-1 flex-col">
                <span className="flex min-w-0 items-center gap-1">
                  <span data-testid="model-account-name" className="min-w-0 truncate">
                    {a.name}
                  </span>
                  {a.plan ? <span className="shrink-0 text-[11px] text-zinc-500">· {a.plan}</span> : null}
                  {a.current ? (
                    <>
                      <Check size={11} aria-hidden data-testid="model-account-current" className="shrink-0" />
                      <span className="sr-only">{chat ? " (this chat's account)" : " (this session's account)"}</span>
                    </>
                  ) : null}
                </span>
                <AccountState state={a.state} />
              </span>
              <ChevronRight size={12} className="ml-auto shrink-0 text-zinc-500" />
            </button>
            {sub === key && modelPanel(w.provider, a)}
          </div>
        );
      })}
    </div>
  );

  return (
    // v1.400.0: the wrapper is the toolbar item that SHRINKS (min-w-0) and the
    // chip fills it (w-full), so a long name truncates in place instead of
    // pushing the row onto a second line; a toolbar that fits itself
    // (lib/toolbarFit) sets the wrapper's floor (`data-fit-model`) so the name
    // never truncates past about thirteen characters (nine at its tightest).
    <div ref={popRef} data-fit-model="" className="relative min-w-0">
      <button
        ref={chipRef}
        type="button"
        onClick={() => {
          onOpenChange(!open);
          setSub(null);
        }}
        disabled={disabled}
        aria-expanded={open}
        aria-haspopup="true"
        aria-controls={open ? MODEL_MENU_ID : undefined}
        title={disabled ? disabledTitle : "Switch model"}
        className={`${composerChipClass(false)} w-full max-w-[11rem] sm:max-w-[16rem]`}
      >
        <span
          data-testid="model-chip-words"
          className="min-w-0 truncate"
          title={trigger.raw ? (trigger.isDefault ? `The default model: ${trigger.raw}` : trigger.raw) : undefined}
        >
          {trigger.isDefault && <span className="sr-only">Default: </span>}
          {trigger.text}
        </span>
        {/* v1.376.0 (IJ harness): the session's account after the model
            ("Opus 4.8 · Work"), cut on its own so a long model name never
            hides it; the chip keeps its width, so Send stays in the box. */}
        {trigger.account ? (
          <span data-testid="model-chip-account" className="min-w-0 max-w-[6rem] shrink-0 truncate" title={trigger.account}>
            {" · "}
            {trigger.account}
          </span>
        ) : null}
        <ChevronDown size={12} className="shrink-0 opacity-70" />
      </button>
      {open &&
        typeof document !== "undefined" &&
        createPortal(
          <div
            ref={menuRef}
            id={MODEL_MENU_ID}
            data-testid="model-menu"
            data-side={place && place !== "sheet" ? place.side : undefined}
            className={companies ? `${MODEL_MENU} ${MODEL_MENU_PHONE_SHEET}` : MODEL_MENU}
            style={menuStyle(place)}
            onKeyDown={(e) => {
              // An IME composing a word owns its keys (its Escape drops the word).
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (e.key === "Tab") {
                tabAcrossTheEdge(e);
                return;
              }
              if (e.key !== "Escape") return;
              // v1.450.0 (Wave D, item 38): Escape closes the menu from ANY
              // row in the chat too (it closed only from the find box). The
              // find box's own Escape closes it there and keeps the focus
              // where it was (pinned by chat-model-menu-unchanged-v1376).
              if (!companies && e.target === filterRef.current) return;
              e.preventDefault();
              e.stopPropagation();
              closeToChip();
            }}
          >
            {/* v1.332.0: the one line a "local only" chat adds here. */}
            {localOnlyLine && (
              <p data-testid="model-menu-local-only" className="px-2.5 pb-1 pt-0.5 text-[12px] text-zinc-500">
                {localOnlyLine}
              </p>
            )}
            {/* v1.277.0: type to find a model across every provider. */}
            <input
              data-testid="model-filter"
              value={filter}
              onChange={(e) => {
                setFilter(e.target.value);
                setActiveIdx(null);
              }}
              onKeyDown={(e) => {
                // Enter that finishes an IME word is the IME's, not a pick.
                if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                const count = companies ? companyMatches.length : matches.length;
                if (e.key === "ArrowDown" && filter.trim() && count > 0) {
                  e.preventDefault();
                  setActiveIdx((i) => ((i ?? 0) + 1) % count);
                  return;
                }
                if (e.key === "ArrowUp" && filter.trim() && count > 0) {
                  e.preventDefault();
                  setActiveIdx((i) => ((i ?? 0) - 1 + count) % count);
                  return;
                }
                if (companies && e.key === "Enter") {
                  // v1.376.0 + v1.791.0: the highlighted harness match (default 0).
                  const idx = Math.min(activeIdx ?? 0, Math.max(0, companyMatches.length - 1));
                  const hit = companyMatches[idx];
                  if (hit) {
                    e.preventDefault();
                    if (!matchBlocked(hit)) pick(hit.value, hit.account?.id);
                  }
                } else if (e.key === "Enter" && matches.length > 0) {
                  const idx = Math.min(activeIdx ?? 0, matches.length - 1);
                  const hit = matches[idx];
                  if (hit) {
                    e.preventDefault();
                    if (hit.available !== false) pick(`${hit.provider}::${hit.model}`);
                  }
                } else if (e.key === "Escape") {
                  onOpenChange(false);
                  setSub(null);
                }
              }}
              placeholder="Type to find a model…"
              aria-label="Find a model"
              ref={filterRef}
              className="mb-1 w-full rounded-lg border border-white/10 bg-black/20 px-2 py-1 text-[12px] text-zinc-200 outline-none placeholder:text-zinc-600 focus:border-accent/40"
            />
            {/* The rows: the part of the menu that scrolls (the filter box
                above and "Make this my default" below stay put). */}
            <div ref={listRef} data-testid="model-menu-list" className={MODEL_MENU_LIST}>
              {filter.trim() && companies ? (
                companyMatches.length === 0 ? (
                  <p className="px-2.5 py-1.5 text-[12px] text-zinc-500">No model matches.</p>
                ) : (
                  companyMatches.map((m, idx) =>
                    matchRow(
                      m,
                      "model-match",
                      activeIdx !== null && idx === Math.min(activeIdx, companyMatches.length - 1),
                    ),
                  )
                )
              ) : filter.trim() ? (
                matches.length === 0 ? (
                  <p className="px-2.5 py-1.5 text-[12px] text-zinc-500">No model matches.</p>
                ) : (
                  matches.map((m, idx) => {
                    const v = `${m.provider}::${m.model}`;
                    const active = activeIdx !== null && idx === Math.min(activeIdx, matches.length - 1);
                    return (
                      <button
                        key={`match-${v}`}
                        type="button"
                        data-testid="model-match"
                        data-active={active ? "true" : undefined}
                        onClick={() => pick(v)}
                        disabled={m.available === false}
                        title={m.available === false ? `${modelGroupName(m)} isn't connected` : undefined}
                        className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left font-mono text-[12px] transition-colors hover:bg-white/[0.06] disabled:cursor-not-allowed disabled:opacity-45${
                          active ? " bg-white/[0.08]" : ""
                        } ${chosen === v ? "text-accent-soft" : "text-zinc-300"}`}
                      >
                        <span className="min-w-0 truncate" title={modelTitle(m, models)}>
                          {modelText(m, models)}
                        </span>
                        <ModelRowChips m={m} />
                        <span className="ml-auto shrink-0 font-sans text-[10px] text-zinc-500">
                          {modelGroupName(m)}
                          {m.available === false ? <NotConnectedTail /> : null}
                        </span>
                      </button>
                    );
                  })
                )
              ) : companies ? (
                /* v1.376.0 (IJ harness): Recent on its accounts, the default
                   model, then one group per COMPANY — the ways to reach it, and
                   its Iron-Proxy accounts — and every other provider as in the
                   chat. */
                <>
                  {companyRecent.length > 0 && (
                    <div data-testid="model-recent" className="mb-1 border-b border-white/[0.06] pb-1">
                      <p className="px-2.5 pb-0.5 text-[10px] uppercase tracking-wide text-zinc-600">Recent</p>
                      {companyRecent.map((m) => matchRow(m, "model-recent-row"))}
                    </div>
                  )}
                  <button
                    type="button"
                    onClick={() => pick("")}
                    className={`flex w-full items-center rounded-lg px-2.5 py-1.5 text-left text-[12px] transition-colors hover:bg-white/[0.06] ${
                      !chosen ? "text-accent-soft" : "text-zinc-300"
                    }`}
                  >
                    default model
                  </button>
                  {companies.entries.map((entry) =>
                    entry.type === "provider" ? (
                      providerRow(entry.row)
                    ) : (
                      <div
                        key={`company-${entry.id}`}
                        role="group"
                        aria-label={entry.label}
                        data-testid="model-company"
                        data-company={entry.id}
                      >
                        <p aria-hidden className="px-2.5 pb-0.5 pt-1.5 text-[11px] font-medium text-zinc-400">
                          {entry.label}
                        </p>
                        {entry.ways.map((w) => (w.accounts ? accountWay(w, w.accounts) : wayRow(w)))}
                      </div>
                    ),
                  )}
                </>
              ) : (
                <>
                  {chatRecent.length > 0 && (
                    <div data-testid="model-recent" className="mb-1 border-b border-white/[0.06] pb-1">
                      <p className="px-2.5 pb-0.5 text-[10px] uppercase tracking-wide text-zinc-600">Recent</p>
                      {chatRecent.map((v) => {
                        const { provider, model } = splitChoice(v);
                        const row = plan.models.find((m) => m.provider === provider && m.model === model);
                        if (!row) return null;
                        return (
                          <button
                            key={`recent-${v}`}
                            type="button"
                            onClick={() => pick(v)}
                            disabled={row.available === false}
                            className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left font-mono text-[12px] transition-colors hover:bg-white/[0.06] disabled:cursor-not-allowed disabled:opacity-45 ${
                              chosen === v ? "text-accent-soft" : "text-zinc-300"
                            }`}
                          >
                            <span className="min-w-0 truncate" title={modelTitle(row, models)}>
                              {modelText(row, models)}
                            </span>
                            <ModelRowChips m={row} />
                            <span className="ml-auto shrink-0 font-sans text-[10px] text-zinc-500">
                              {modelGroupName(row)}
                              {row.available === false ? <NotConnectedTail /> : null}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  )}
                  <button
                    type="button"
                    onClick={() => pick("")}
                    className={`flex w-full items-center rounded-lg px-2.5 py-1.5 text-left text-[12px] transition-colors hover:bg-white/[0.06] ${
                      !choice ? "text-accent-soft" : "text-zinc-300"
                    }`}
                  >
                    default model
                  </button>
                  {providers.map((p) => {
                    // v1.424.0 (D6): a subscription CLI with Iron-Proxy
                    // accounts lists them (the harness menu's entries).
                    const accts = chatAccounts?.byProvider.get(p.id) ?? null;
                    return accts
                      ? accountWay(
                          {
                            provider: p.id,
                            label: p.label,
                            kind: p.kind,
                            available: p.available,
                            accounts: accts,
                            note: chatAccounts?.note ?? "",
                          },
                          accts,
                          true,
                        )
                      : providerRow(p);
                  })}
                </>
              )}
            </div>
            {onMakeDefault && splitChoice(choice).provider && (
              <div className="mt-1 border-t border-white/[0.06] pt-1">
                <button
                  type="button"
                  data-testid="model-make-default"
                  onClick={() => onMakeDefault()}
                  className="w-full rounded-lg px-2.5 py-1.5 text-left text-[12px] text-zinc-300 hover:bg-white/[0.06]"
                >
                  Make this my default
                </button>
                {defaultNote && (
                  <p role="status" className="px-2.5 pb-1 text-[11px] text-zinc-500">
                    {defaultNote}
                  </p>
                )}
              </div>
            )}
            {/* v1.445.0 (ease-of-use review item 2): the way to connect a
                model, from the menu where the greyed rows are. A link, so a
                screen with no connect choices of its own goes to Connections. */}
            {onConnect && (
              <div className="mt-1 border-t border-white/[0.06] pt-1">
                <Link
                  href={CONNECTIONS_HREF}
                  data-testid="model-menu-connect"
                  onClick={(e) => {
                    onOpenChange(false);
                    setSub(null);
                    if (onConnect()) e.preventDefault();
                  }}
                  className="block w-full rounded-lg px-2.5 py-1.5 text-left text-[12px] text-zinc-300 hover:bg-white/[0.06] focus-visible:bg-white/[0.06] focus-visible:outline-none"
                >
                  {CONNECT_A_MODEL_ROW}
                </Link>
              </div>
            )}
            {recordFolder && record && record.rows.length > 0 && (
              <div className="mt-1 border-t border-white/[0.06] pt-1">
                <button
                  type="button"
                  data-testid="model-record-open"
                  onClick={() => {
                    onOpenChange(false);
                    setSub(null);
                    setRecordOpen(true);
                  }}
                  className="w-full rounded-lg px-2.5 py-1.5 text-left text-[12px] text-zinc-300 hover:bg-white/[0.06] focus-visible:bg-white/[0.06] focus-visible:outline-none"
                >
                  {RECORD_PANEL_TITLE}
                </button>
              </div>
            )}
          </div>,
          document.body,
        )}
      {recordFolder ? (
        <CodingRecordPanel
          folder={recordFolder}
          open={recordOpen}
          onClose={() => {
            setRecordOpen(false);
            chipRef.current?.focus();
          }}
        />
      ) : null}
    </div>
  );
}
