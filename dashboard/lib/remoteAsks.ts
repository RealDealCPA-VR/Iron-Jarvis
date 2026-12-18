/**
 * REMOTE: the coding composers' switch beside the model name (Chat › Code
 * and Build › Code; the plain chat has none, v1.765.0).
 *
 * While it is ON, an ask for your OK (a chat's, a coding session's, any
 * agent's) also goes to your destinations (Slack, Telegram, email) and can be
 * answered there. OFF (the default): asks wait in Iron Jarvis only, and
 * nothing about them is sent (daemon: `config.remote_asks`, read by
 * `comm/notifier` and `comm/prompts`).
 *
 * One setting for the whole app, saved through THE writer
 * (`PUT /settings/values`), so a press has Undo in the ledger like a change
 * made in chat. With no destination set up, the chip opens Settings ›
 * Notifications instead, where one is added.
 *
 * Dependency-free apart from the fetch helpers (the chip and tests import it).
 */

import { get, put } from "@/lib/api";

/** The setting (settings/schema.py). */
export const REMOTE_SETTING = "remote_asks";
/** Where a destination is set up. */
export const REMOTE_SETUP_HREF = "/settings?section=connections-notifications";

/** How a press with no destination goes to the setup: a plain page load, not
 *  the app router. The chip sits in a coding session and the new-session
 *  box, which are drawn in places with no app router (a pop-out window, and
 *  every test that renders those pages); `useRouter` there throws. The same
 *  seam as `doorNav` in lib/improvements: a test replaces `go`. */
export const remoteNav = {
  go(href: string): void {
    window.location.assign(href);
  },
};

export const REMOTE_LABEL = "Remote";
export const REMOTE_ON_TITLE =
  "Remote is on: when work needs your OK, the ask also goes to {where}, and you can answer it there. Press to turn it off.";
export const REMOTE_OFF_TITLE =
  "Remote is off: asks for your OK wait here in Iron Jarvis. Press to also send them to {where}.";
export const REMOTE_SETUP_TITLE =
  "Remote sends asks for your OK to your phone. No destination is set up yet: press to add Slack, Telegram or email in Settings › Notifications.";
export const REMOTE_FAILED = "Remote could not be changed. Nothing was changed.";

export interface RemoteState {
  /** The switch as saved. */
  on: boolean;
  /** The destinations an ask could go to (never "This PC"). */
  destinations: string[];
}

function obj(v: unknown): Record<string, unknown> | null {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

/** `GET /comm/channels` read as Remote's state. A built-in destination
 *  ("This PC", the console) is not one an ask goes to. Pure. */
export function remoteStateOf(raw: unknown): RemoteState {
  const r = obj(raw);
  const rows = Array.isArray(r?.channels) ? (r!.channels as unknown[]) : [];
  const destinations: string[] = [];
  for (const row of rows) {
    const c = obj(row);
    if (!c || c.builtin === true) continue;
    const name = typeof c.name === "string" ? c.name.trim() : "";
    if (name) destinations.push(name);
  }
  return { on: r?.remote_asks === true, destinations };
}

/** The destinations named in a title: "Slack", "Slack and email",
 *  "Slack, Telegram and email". */
export function whereWords(destinations: string[]): string {
  const names = destinations.filter(Boolean);
  if (!names.length) return "your destinations";
  if (names.length === 1) return names[0];
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

/** The chip's title for a state. Pure. */
export function remoteTitle(state: RemoteState | null): string {
  if (!state) return "Remote: reading whether asks go to your phone…";
  if (!state.destinations.length) return REMOTE_SETUP_TITLE;
  return (state.on ? REMOTE_ON_TITLE : REMOTE_OFF_TITLE).replace("{where}", whereWords(state.destinations));
}

/** What a press does: open the setup (no destination yet) or switch. Pure. */
export function remotePress(state: RemoteState | null): "setup" | "toggle" | "wait" {
  if (!state) return "wait";
  return state.destinations.length ? "toggle" : "setup";
}

export async function readRemote(): Promise<RemoteState> {
  return remoteStateOf(await get<unknown>("/comm/channels"));
}

export async function saveRemote(on: boolean): Promise<void> {
  await put("/settings/values", { values: { [REMOTE_SETTING]: on } });
}
