/**
 * "A record changed" (next leaps 38-a, Chat beside any page).
 *
 * A change made from a chat lands as a card (components/chat/ConfigCards)
 * keyed by what it changed: `schedule.Monday backup`, `sentinel.inbox`,
 * `reflex.<id>`, `workflow.intake`, or a setting's own key (`device.theme`,
 * `double_check`). When the side chat beside the Schedules page pauses a
 * schedule, the row on that page must read "Paused until" right away, not at
 * the next poll or a reload. So the card says so ONCE per change, as a window
 * event, when the change lands and again when it is undone; each page that
 * lists records reads it again when a key it lists arrives.
 *
 * No polling, no socket: one window event, on this window only. A page that
 * does not subscribe keeps its own refresh (pinned by the 38-a test, which
 * lists the pages that do).
 */

import { useEffect, useRef } from "react";

export const RECORD_CHANGED_EVENT = "ij:record-changed";

/** The key prefixes of the record pages. A key with none of them is a
 *  setting (the Settings page's). */
export const RECORD_KEY_PREFIXES = {
  schedules: "schedule.",
  watchers: "sentinel.",
  rules: "reflex.",
  workflows: "workflow.",
  goals: "goal.",
  webhooks: "webhook.",
} as const;

const RECORD_PREFIX_LIST: readonly string[] = Object.values(RECORD_KEY_PREFIXES);

export interface RecordChangedDetail {
  key: string;
  /** "landed" when the change was made, "undone" when its Undo ran. */
  how: "landed" | "undone";
}

/** Changes already announced as landed in this window, so a card drawn
 *  again (a re-render, a chat reopened) never makes a page read again. */
const announced = new Set<string>();

/** Say a record changed. `id` (the change's own id) makes a "landed" once
 *  only; an Undo is always said. Never throws. */
export function emitRecordChanged(key: string, how: RecordChangedDetail["how"], id = ""): void {
  if (typeof window === "undefined" || !key) return;
  if (how === "landed" && id) {
    if (announced.has(id)) return;
    announced.add(id);
  }
  try {
    window.dispatchEvent(
      new CustomEvent<RecordChangedDetail>(RECORD_CHANGED_EVENT, { detail: { key, how } }),
    );
  } catch {
    /* an old engine without CustomEvent: the page's own refresh stands */
  }
}

/** Is `key` a setting (no record prefix)? The Settings page reads these. */
export function isSettingKey(key: string): boolean {
  return !!key && !RECORD_PREFIX_LIST.some((p) => key.startsWith(p));
}

/** Does `key` belong to `match`: a record prefix, or `"setting"` for any
 *  key that is not a record's. */
export function keyMatches(match: string | "setting", key: string): boolean {
  if (!key) return false;
  return match === "setting" ? isSettingKey(key) : key.startsWith(match);
}

/** Read the page again when a change to `match` lands or is undone. The
 *  callback may change between renders; the listener stays one. */
export function useRecordChanged(match: string | "setting", onChange: () => void): void {
  const cb = useRef(onChange);
  cb.current = onChange;
  useEffect(() => {
    const on = (e: Event) => {
      const key = (e as CustomEvent<RecordChangedDetail>).detail?.key;
      if (typeof key === "string" && keyMatches(match, key)) cb.current();
    };
    window.addEventListener(RECORD_CHANGED_EVENT, on);
    return () => window.removeEventListener(RECORD_CHANGED_EVENT, on);
  }, [match]);
}

/** Tests: forget what was announced. */
export function __resetRecordChanged(): void {
  announced.clear();
}

/** A page with a form (Settings) reads its values again without losing what
 *  the user is typing: a value they have not touched takes the fresh one, an
 *  edited one stays as they left it. Pure. */
export function mergeFresh(
  form: Record<string, unknown>,
  original: Record<string, unknown>,
  fresh: Record<string, unknown>,
): Record<string, unknown> {
  const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
  const out: Record<string, unknown> = { ...fresh };
  for (const k of Object.keys(form)) {
    if (!same(form[k], original[k])) out[k] = form[k];
  }
  return out;
}
