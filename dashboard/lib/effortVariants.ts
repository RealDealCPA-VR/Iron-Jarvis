/**
 * How hard a model thinks, when a model server offers it as SEPARATE MODELS
 * (the owner's server: `glm-5.3-flash`, `glm-5.3-flash-think`,
 * `glm-5.3-flash-fast`). The model menu listed one row per variant, so
 * changing how hard the model thinks meant opening the menu, opening the
 * server's panel and picking another row.
 *
 * This module groups those rows under the one model name, and the chat
 * composer's effort chip (components/chat/ModelMenu `EffortChip`) switches
 * between them from the bar. A pick is still the exact model the server
 * lists (`provider::glm-5.3-flash-think`), so a turn goes through the same
 * path to the same server as before: nothing is sent to another provider,
 * and there is no second effort setting in the daemon. A model whose catalog
 * row offers the daemon's own levels (`reasoning`) keeps the Reasoning chip.
 *
 * A group exists only when the server lists the plain model AND at least one
 * variant of it; a lone `x-think` stays a row of its own, named as it is.
 */

/** The efforts, slowest last; "" is the plain model. */
export type Effort = "fast" | "" | "think";

/** The suffixes that name an effort, as servers spell them. */
const SUFFIXES: ReadonlyArray<readonly [string, Effort]> = [
  ["-thinking", "think"],
  ["-think", "think"],
  ["-fast", "fast"],
];

const ORDER: readonly Effort[] = ["fast", "", "think"];

/** What each effort is called on the chip and in its list. */
export const EFFORT_WORDS: Readonly<Record<Effort, string>> = {
  fast: "Fast",
  "": "Normal",
  think: "Think",
};

/** The chip's tooltip. */
export const EFFORT_TITLE =
  "How hard the model thinks before answering. Think is slower; Fast answers soonest. " +
  "Your model server runs each as its own model, so this picks which one answers.";

interface Row {
  provider: string;
  model: string;
}

/** `model` split into its plain name and effort; null when no suffix names one. */
export function splitEffort(model: string): { base: string; effort: Effort } | null {
  const lower = model.toLowerCase();
  for (const [suffix, effort] of SUFFIXES) {
    if (lower.endsWith(suffix) && model.length > suffix.length) {
      return { base: model.slice(0, model.length - suffix.length), effort };
    }
  }
  return null;
}

export interface EffortGroup {
  provider: string;
  /** The plain model's id. */
  base: string;
  /** Effort → the model id the server lists for it, in ORDER. */
  variants: Array<{ effort: Effort; model: string }>;
}

const CACHE = new WeakMap<readonly Row[], Map<string, EffortGroup>>();

/** Every group in the catalog, keyed by `provider::model` of EACH member. */
export function effortGroups(models: readonly Row[]): Map<string, EffortGroup> {
  // The chat page asks several times per render over the same catalog
  // (hundreds of rows): read each catalog once.
  const cached = CACHE.get(models);
  if (cached) return cached;
  const byProvider = new Map<string, Set<string>>();
  for (const m of models) {
    const set = byProvider.get(m.provider) ?? new Set<string>();
    set.add(m.model);
    byProvider.set(m.provider, set);
  }
  const groups = new Map<string, EffortGroup>();
  for (const [provider, ids] of byProvider) {
    const found = new Map<string, Map<Effort, string>>();
    for (const id of ids) {
      const s = splitEffort(id);
      if (!s || !ids.has(s.base)) continue;
      const efforts = found.get(s.base) ?? new Map<Effort, string>([["", s.base]]);
      // Two spellings of one effort ("-think" and "-thinking"): the first
      // listed wins, the other stays a row of its own.
      if (!efforts.has(s.effort)) efforts.set(s.effort, id);
      found.set(s.base, efforts);
    }
    for (const [base, efforts] of found) {
      const group: EffortGroup = {
        provider,
        base,
        variants: ORDER.filter((e) => efforts.has(e)).map((e) => ({ effort: e, model: efforts.get(e) as string })),
      };
      for (const v of group.variants) groups.set(`${provider}::${v.model}`, group);
    }
  }
  CACHE.set(models, groups);
  return groups;
}

/** The catalog with each group listed ONCE (its plain model), and the pick
 *  of a variant spelled as that row (`alias`), so the menu marks it. */
export function foldEffortVariants<T extends Row>(models: readonly T[]): { models: T[]; alias: Record<string, string> } {
  const groups = effortGroups(models);
  const alias: Record<string, string> = {};
  const out: T[] = [];
  for (const m of models) {
    const key = `${m.provider}::${m.model}`;
    const g = groups.get(key);
    if (g && g.base !== m.model) {
      alias[key] = `${g.provider}::${g.base}`;
      continue;
    }
    out.push(m);
  }
  return { models: out, alias };
}

/** The group a `provider::model` value belongs to, if any. */
export function effortGroupOf(value: string, models: readonly Row[]): EffortGroup | undefined {
  return value ? effortGroups(models).get(value) : undefined;
}

/** The effort a value runs at ("" for the plain model or no group). */
export function effortOf(value: string, models: readonly Row[]): Effort {
  const g = effortGroupOf(value, models);
  if (!g) return "";
  return g.variants.find((v) => `${g.provider}::${v.model}` === value)?.effort ?? "";
}

/** `value`'s group member at `effort`; `value` itself when it has no group or
 *  the group has no such effort (never another model or provider). */
export function withEffort(value: string, effort: Effort, models: readonly Row[]): string {
  const g = effortGroupOf(value, models);
  if (!g) return value;
  const v = g.variants.find((x) => x.effort === effort);
  return v ? `${g.provider}::${v.model}` : value;
}

/** The plain model's value for a group member (the menu's row, the chip's
 *  name); `value` itself otherwise. */
export function effortBase(value: string, models: readonly Row[]): string {
  const g = effortGroupOf(value, models);
  return g ? `${g.provider}::${g.base}` : value;
}
