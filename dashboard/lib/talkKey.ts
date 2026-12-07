/**
 * THE TALK KEY (next leaps 37-b, R4.9, D-37.2): the page's half.
 *
 * A press of the talk key in any program opens Quick Ask listening
 * (desktop/main.js `pressTalkKey`, the page's half in lib/quickListen). The
 * key is the `talk_shortcut` setting (Settings › System › Desktop app): a
 * global key takes that key from every other program, so it is OFFERED ONCE,
 * with Ctrl+Alt+Space suggested and changeable, and never registered until
 * the user says yes. Not set = never answered; "off" = no.
 *
 * What the desktop app really holds is read from it, never assumed: the
 * shell's state (`shell.getState()`: `hotkeys.talk`, `preferred.talk`,
 * `talkKey {choice, taken}`) or a fresh read (`talkKey.refresh()`, which
 * reads the setting again at once). A key another program holds is said as
 * taken, never printed as the key.
 *
 * The setting's name holds no "key": a name that does is taken for a secret
 * and has no Undo (tests/test_leap37b_talk_key.py).
 */

import { put } from "@/lib/api";
import { shellBridge } from "@/lib/desktopShell";

/** The setting (settings/schema.py `talk_shortcut`). */
export const TALK_SHORTCUT_SETTING = "talk_shortcut";
/** The key suggested when it is offered (D-37.2), and how it is pressed. */
export const TALK_KEY_SUGGESTED = "ctrl+alt+space";
export const TALK_KEY_SUGGESTED_LABEL = "Ctrl+Alt+Space";
/** Where the key is changed: its row in Settings. */
export const TALK_KEY_SETTINGS_HREF = "/settings?focus=talk_shortcut";
/** Offered once: remembered on this computer the moment the offer shows. */
export const TALK_KEY_OFFERED = "ij.talkKey.offered";

/** The talk key as the desktop app holds it. `choice`: the setting ("off",
 *  a key, or null when never answered); `key`: the key really held, as it is
 *  pressed, or null; `wanted`: the key picked; `taken`: another program
 *  holds the key picked, so none is held. */
export interface TalkKeyState {
  choice: string | null;
  key: string | null;
  wanted: string | null;
  taken: boolean;
}

const label = (v: unknown): string | null =>
  typeof v === "string" && v.trim() && v.length <= 60 ? v.trim() : null;
const choiceOf = (v: unknown): string | null =>
  typeof v === "string" && /^[a-z+]{2,40}$/.test(v) ? v : null;

/** The talk key out of `shell.getState()` or a `talkKey.refresh()` answer.
 *  Null for a refused read, an older desktop app with no talk key, or
 *  anything malformed. Pure. */
export function talkKeyOf(state: unknown): TalkKeyState | null {
  if (!state || typeof state !== "object") return null;
  const s = state as Record<string, unknown>;
  if ("choice" in s && "taken" in s && !("talkKey" in s)) {
    return { choice: choiceOf(s.choice), key: label(s.key), wanted: label(s.wanted), taken: s.taken === true };
  }
  const t = s.talkKey;
  if (!t || typeof t !== "object") return null;
  const tk = t as Record<string, unknown>;
  const h = (s.hotkeys && typeof s.hotkeys === "object" ? s.hotkeys : {}) as Record<string, unknown>;
  const p = (s.preferred && typeof s.preferred === "object" ? s.preferred : {}) as Record<string, unknown>;
  return { choice: choiceOf(tk.choice), key: label(h.talk), wanted: label(p.talk), taken: tk.taken === true };
}

/** The talk key as the desktop app holds it now, or null outside it (a
 *  browser, an older app). Never throws. */
export async function readTalkKey(): Promise<TalkKeyState | null> {
  const fn = shellBridge()?.getState;
  if (typeof fn !== "function") return null;
  try {
    return talkKeyOf(await fn());
  } catch {
    return null;
  }
}

/** Ask the desktop app to read the setting again NOW (just after it was
 *  saved), and say what it holds. Null outside it. Never throws. */
export async function refreshTalkKey(): Promise<TalkKeyState | null> {
  try {
    const b = (window as unknown as { ironjarvis?: { talkKey?: { refresh?: unknown } } }).ironjarvis?.talkKey;
    const fn = b?.refresh;
    if (typeof fn !== "function") return readTalkKey();
    return talkKeyOf(await (fn as () => Promise<unknown>)());
  } catch {
    return null;
  }
}

/** Save the talk key (one ledger row with Undo, like any setting). */
export async function saveTalkKey(choice: string): Promise<void> {
  await put("/settings/values", { values: { [TALK_SHORTCUT_SETTING]: choice } });
}

/** Has the talk key been offered on this computer? Never throws. */
export function talkKeyOffered(): boolean {
  try {
    return window.localStorage.getItem(TALK_KEY_OFFERED) === "1";
  } catch {
    return true; // storage blocked: never offer it again and again
  }
}

export function markTalkKeyOffered(): void {
  try {
    window.localStorage.setItem(TALK_KEY_OFFERED, "1");
  } catch {
    /* storage blocked */
  }
}

/** Is the offer due: the desktop app has the talk key, the user never
 *  answered, and it was never offered here. Pure but for the storage read. */
export function talkKeyOfferDue(state: TalkKeyState | null): boolean {
  return !!state && state.choice === null && !talkKeyOffered();
}

/** One sentence for the talk key's state (Settings, Help, the offer's
 *  answer). Pure. */
export function talkKeyWords(state: TalkKeyState): string {
  if (state.key) {
    return `On: press ${state.key} in any program and say what you want. A pause, or ${state.key} again, sends it.`;
  }
  if (state.taken) {
    return `${state.wanted ?? "The key you picked"} is taken by another program, so no talk key is on. Pick another key; Iron Jarvis also tries again later.`;
  }
  if (state.choice === "off") return "Off. No key is held. Pick one to talk to Iron Jarvis from any program.";
  if (state.choice && state.wanted) return `Turning on ${state.wanted}: the desktop app picks it up within about 15 seconds.`;
  return "Not set, so no key is held. Pick one to talk to Iron Jarvis from any program.";
}
