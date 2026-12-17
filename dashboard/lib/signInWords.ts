/**
 * Next leaps 45-a (idea 45, "Any extension with one sign-in"): the words of
 * signing in to an extension reached by its web address, in the user's own
 * browser. ONE place for them: the add door's outcome and the extension's
 * row in Tools draw the same press (components/tools/SignInPress).
 *
 * The daemon's side is src/iron_jarvis/mcp/sign_in.py (its words for a
 * failure arrive in `words` and are shown as they are); the press never
 * sees a token: the daemon answers only the company's page to open.
 */

/** The daemon's sign-in block on an extension's row (GET /mcp/servers),
 *  present only for one that signs in through the browser. */
export interface ExtensionSignIn {
  company: string;
  signed_in: boolean;
  needed: boolean;
}

/** GET /mcp/servers/{name}/sign-in. */
export interface SignInWhere {
  name?: string;
  state: "waiting" | "signed_in" | "failed" | "needed" | string;
  company?: string;
  words?: string;
  tools_loaded?: number;
  /** Next leaps 45-c: once signed in, the tools that are ready (by the
   *  names the Tools row shows, at most 8) and how many there are. */
  tool_names?: string[];
  tools_ready?: number;
}

/** POST /mcp/servers/{name}/sign-in. */
export interface SignInStart {
  name?: string;
  state?: string;
  address: string;
  company: string;
}

/** How often the "waiting for your browser" line asks, while it is on
 *  screen and the page is visible (G7); and at once when the window gets
 *  the focus back (the user returns from the browser). */
export const SIGN_IN_POLL_MS = 2000;
/** Past this the line stops asking: the daemon refuses a sign-in older
 *  than 10 minutes anyway (mcp/sign_in.PENDING_TTL_S). */
export const SIGN_IN_WAIT_LIMIT_MS = 10 * 60 * 1000;

/** The press. */
export function signInLabel(company: string): string {
  return `Sign in with ${company || "the extension"}`;
}

/** While the company's page is open. */
export function waitingWords(company: string): string {
  return `Waiting for your browser. Press Allow on ${company || "the sign-in"}'s page, then come back here.`;
}

/** The quiet link that opens the page again (a blocked pop-up). */
export function openAgainLabel(company: string): string {
  return `Open ${company || "the sign-in"}'s page again`;
}

export const STOP_WAITING = "Stop waiting";

/** Signed in, and what the extension now holds. */
export function signedInWords(company: string, tools?: number): string {
  const head = `Signed in to ${company || "the extension"}.`;
  if (typeof tools !== "number") return head;
  if (tools <= 0) return `${head} Its tools did not load yet: see its row below.`;
  return `${head} ${tools} tool${tools === 1 ? "" : "s"} ready.`;
}

/** Next leaps 45-c: the chat's card once signed in: which tools are ready,
 *  by name (the first few; the rest are counted). Falls back to
 *  `signedInWords` when the daemon named none. */
export function toolsReadyWords(company: string, total?: number, names?: string[]): string {
  const shown = (names ?? []).filter((n) => typeof n === "string" && n.trim()).map((n) => n.trim());
  if (typeof total !== "number" || total <= 0 || !shown.length) return signedInWords(company, total);
  const head = `Signed in to ${company || "the extension"}.`;
  const more = total - shown.length;
  const list = shown.join(", ") + (more > 0 ? `, and ${more} more` : "");
  return `${head} ${total === 1 ? "Its tool is" : `Its ${total} tools are`} ready: ${list}.`;
}

/** Next leaps 45-c: the chat's card for an extension added from chat that
 *  signs in on its company's own page (the press and the waiting line are
 *  SignInPress's own). */
export function chatSignInTitle(name: string, company: string): string {
  return `${name}: sign in on ${company || "its company"}'s own page`;
}

/** The add door's line after an extension that signs in through the
 *  browser was added (its name leads the line). */
export function addedNeedsSignInWords(company: string): string {
  const who = company || "the extension";
  return `was added. It signs in on ${who}'s own page in your browser: press the button, then Allow there.`;
}

/** The sign-in stopped without words from the daemon (a restart, the
 *  10-minute limit). */
export function notFinishedWords(company: string): string {
  return `The sign-in was not finished. Press ${signInLabel(company)} again.`;
}

/** The row's line while it needs the user (the daemon's reason leads when
 *  there is one). */
export function needsSignInLine(name: string, reason?: string | null): string {
  const r = (reason ?? "").trim();
  if (r) return `${name}: ${r.replace(/^it\s+/i, "")}.`.replace(/\.\.$/, ".");
  return `${name} needs you to sign in.`;
}

/** Read a row's sign-in block, defensively (an older daemon has none). */
export function rowSignIn(row: { sign_in?: unknown } | null | undefined): ExtensionSignIn | null {
  const s = row?.sign_in;
  if (!s || typeof s !== "object") return null;
  const o = s as Record<string, unknown>;
  return {
    company: typeof o.company === "string" ? o.company : "",
    signed_in: o.signed_in === true,
    needed: o.needed === true,
  };
}
