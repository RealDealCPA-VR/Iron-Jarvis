/**
 * Next leaps 45-b (idea 45, "Any extension with one sign-in"; master plan
 * R5.37): searching the public list of extensions from inside the
 * Directory's own search box. ONE place for the words and the reading of the
 * daemon's answer (GET /mcp/public-search, src/iron_jarvis/daemon/routes/
 * public_list.py, connectors/public_list.py).
 *
 * The words typed are sent only when the user presses Enter in the box or
 * the line under it ("Not here? Search all public extensions"), never per
 * key; nothing else is sent. A result's Add goes through the paste door
 * (components/tools/AddPack PresetAdd), so a hosted extension that wants a
 * sign-in shows 45-a's "Sign in with <company>".
 */

/** The line under the Directory's search box, once words are typed. */
export const SEARCH_PUBLIC_LABEL = "Not here? Search all public extensions";

/** Where the words go, said under the box before anything is sent. */
export function sendsWords(host: string): string {
  const where = host.trim() ? ` at ${host.trim()}` : "";
  return `Pressing it, or Enter, sends only the words you typed to the public list of extensions${where}.`;
}

/** The public list's address, said under the box before the first answer
 *  (the daemon's `sent_to` says it after). */
export const PUBLIC_LIST_HOST = "registry.modelcontextprotocol.io";

/** The heading over the results. */
export const FROM_PUBLIC_LIST = "From the public list of extensions";
export const SEARCHING_PUBLIC = "Searching the public list";
export const HIDE_PUBLIC = "Hide";
export const MORE_RESULTS = "More results";
export const ABOUT_LEFT_OUT =
  "Its description was left out: it reads like instructions to an assistant.";
/** A description the daemon could not check: left out all the same. */
export const ABOUT_UNCHECKED = "Its description was left out: Iron Jarvis could not check it.";

/** What is said in place of a description that was left out. */
export function aboutLeftOutWords(why: PublicResult["about_why"]): string {
  return why === "unchecked" ? ABOUT_UNCHECKED : ABOUT_LEFT_OUT;
}

/** Nothing matched. */
export function nothingMatches(words: string): string {
  return `Nothing in the public list of extensions matches “${words}”.`;
}

/** Results the daemon left out, counted (never named), each kind said as it
 *  is: `withdrawn` of the `n` are ones the list itself marks as removed or no
 *  longer recommended; the rest are ones Iron Jarvis cannot add safely as
 *  the list describes them (it cannot start them as described, or their name
 *  reads like instructions to an assistant or could not be checked). */
export function leftOutWords(n: number, withdrawn = 0): string {
  const total = Number.isFinite(n) && n > 0 ? Math.floor(n) : 0;
  const listed = Number.isFinite(withdrawn) && withdrawn > 0 ? Math.min(total, Math.floor(withdrawn)) : 0;
  const rest = total - listed;
  const parts: string[] = [];
  if (rest > 0) {
    parts.push(
      rest === 1
        ? "1 more was left out: Iron Jarvis cannot add it safely as the list describes it."
        : `${rest} more were left out: Iron Jarvis cannot add them safely as the list describes them.`,
    );
  }
  if (listed > 0) {
    parts.push(
      listed === 1
        ? "1 more was left out: the list marks it as removed or no longer recommended."
        : `${listed} more were left out: the list marks them as removed or no longer recommended.`,
    );
  }
  return parts.join(" ");
}

/** One result, as the daemon answers it. Every field is read defensively
 *  (`readResult`); a row without its add text is never drawn. */
export interface PublicResult {
  id: string;
  name: string;
  about: string;
  about_left_out: boolean;
  /** Why the description was left out: it reads like instructions, or it
   *  could not be checked ("" when it is shown). */
  about_why: "" | "instructions" | "unchecked";
  version: string;
  runs: "hosted" | "this_pc";
  host: string;
  company: string;
  program: string;
  /** The names the add door will ask for; of those, the ones the list marks
   *  secret, and the ones it marks optional. */
  needs: string[];
  secret_needs: string[];
  optional_needs: string[];
  add_name: string;
  add_text: string;
}

export interface PublicAnswer {
  words: string;
  results: PublicResult[];
  next: string;
  left_out: number;
  /** Of `left_out`, the ones the list marks as removed or no longer recommended. */
  left_out_withdrawn: number;
  sent_to: string;
}

function str(v: unknown): string {
  return typeof v === "string" ? v : "";
}

function names(v: unknown): string[] {
  return Array.isArray(v) ? v.filter((x): x is string => typeof x === "string" && x.trim() !== "") : [];
}

/** One result read off the answer, or null when it cannot be added. */
export function readResult(raw: unknown): PublicResult | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const addName = str(r.add_name);
  const addText = str(r.add_text);
  const runs = r.runs === "hosted" ? "hosted" : r.runs === "this_pc" ? "this_pc" : null;
  if (!addName || !addText || !runs) return null;
  const leftOut = r.about_left_out === true;
  return {
    id: str(r.id),
    name: str(r.name) || addName,
    about: leftOut ? "" : str(r.about),
    about_left_out: leftOut,
    about_why: !leftOut ? "" : r.about_why === "unchecked" ? "unchecked" : "instructions",
    version: str(r.version),
    runs,
    host: str(r.host),
    company: str(r.company),
    program: str(r.program),
    needs: names(r.needs),
    secret_needs: names(r.secret_needs),
    optional_needs: names(r.optional_needs),
    add_name: addName,
    add_text: addText,
  };
}

function count(v: unknown): number {
  return typeof v === "number" && Number.isFinite(v) && v > 0 ? Math.floor(v) : 0;
}

/** The daemon's answer, read defensively. */
export function readAnswer(raw: unknown): PublicAnswer {
  const r = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const results = (Array.isArray(r.results) ? r.results : [])
    .map(readResult)
    .filter((x): x is PublicResult => x !== null);
  const left = count(r.left_out);
  return {
    words: str(r.words),
    results,
    next: str(r.next),
    left_out: left,
    left_out_withdrawn: Math.min(left, count(r.left_out_withdrawn)),
    sent_to: str(r.sent_to),
  };
}

/** Where it runs, in one line. */
export function runsWords(r: Pick<PublicResult, "runs" | "host">): string {
  if (r.runs === "hosted") return r.host ? `Hosted at ${r.host}` : "Hosted on the web";
  return "Runs on this PC";
}

/** Whether it needs a sign-in or a key, in one line, saying only what the
 *  list says: a key or a value it marks required, one it marks optional
 *  ("(optional)": asked, and may be left empty), or that it names none. A
 *  hosted extension's sign-in cannot be known before it is added (nothing is
 *  sent to it from a search), so unless it needs a key it is said as it is:
 *  if it asks, it is on its own page. A program on this PC that names
 *  nothing may still want a sign-in of its own: the list cannot say. */
export function accessWords(
  r: Pick<PublicResult, "runs" | "company" | "needs" | "secret_needs"> & Partial<Pick<PublicResult, "optional_needs">>,
): string {
  const optional = r.optional_needs ?? [];
  const isKey = (n: string) => r.secret_needs.includes(n);
  const isOptional = (n: string) => optional.includes(n);
  const keys = r.needs.filter((n) => isKey(n) && !isOptional(n));
  const optionalKeys = r.needs.filter((n) => isKey(n) && isOptional(n));
  const values = r.needs.filter((n) => !isKey(n) && !isOptional(n));
  const optionalValues = r.needs.filter((n) => !isKey(n) && isOptional(n));
  const parts: string[] = [];
  if (keys.length > 0) parts.push(`Needs a key: ${keys.join(", ")}.`);
  if (optionalKeys.length > 0) parts.push(`Can take a key: ${optionalKeys.join(", ")} (optional).`);
  if (values.length > 0) parts.push(`Asks for: ${values.join(", ")}.`);
  if (optionalValues.length > 0) parts.push(`Can take a value: ${optionalValues.join(", ")} (optional).`);
  if (r.runs === "hosted" && keys.length === 0) {
    const who = r.company.trim();
    parts.push(
      who ? `If it asks you to sign in, you do it on ${who}'s own page.` : "If it asks you to sign in, you do it on its own page.",
    );
  }
  if (parts.length === 0) return "The list names no key or sign-in for it.";
  return parts.join(" ");
}

/** The address of one search (the words, and the list's own cursor and the
 *  names already shown for a next page). */
export function searchPath(words: string, cursor = "", shown: readonly string[] = []): string {
  const q = new URLSearchParams({ q: words });
  if (cursor) q.set("cursor", cursor);
  if (cursor && shown.length > 0) q.set("shown", shown.join(","));
  return `/mcp/public-search?${q.toString()}`;
}

/** Where the paste door's rows came from, in its row words. */
export const PUBLIC_LIST_APP = "the public list";
