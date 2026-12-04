/**
 * THE CLICK-THROUGH under a coding reply (R4.31, phase 27-b; the daemon's
 * `harness/evidence` steps) — the pure half.
 *
 * When the agent opened, clicked and typed its way through a page in its own
 * browser, the reply line's `evidence` carries `steps`:
 * `{count, dropped, items: [{n, words, where, at, sha}], note}` (whitelisted
 * here; the daemon's twin is `evidence.saved_steps`). The record is the
 * pictures record of 27-a (`kind: "pictures"`) or, for a reply that changed
 * no screen file, the steps alone (`kind: "steps"`, never offered Show me).
 *
 * Each step's words are Iron Jarvis's own, from the tool call ("Clicked
 * “Save”"); its picture is the one the browser already made for the Browser
 * pane after that action. A step with no `sha` has no picture (the browser
 * gave none, it could not be kept on this PC, or a branched copy: they stay
 * with the session they were taken in); the daemon's `note` says which. Nothing here makes a video: the steps play as stills.
 */

import { API_BASE, ijToken } from "@/lib/api";

export interface ReplyStep {
  /** 1 … 30, in the order the agent acted. */
  n: number;
  /** What was done, in Iron Jarvis's own words. */
  words: string;
  /** host[:port] and path after the step, never the query. */
  where: string;
  /** When its picture was made (ISO, UTC). */
  at: string;
  /** The first 16 hex of its picture's hash; "" = no picture. */
  sha: string;
}

export interface ReplySteps {
  /** Every step the agent took (the kept ones plus those past the cap). */
  count: number;
  /** Steps past the cap: counted, no picture kept. */
  dropped: number;
  items: ReplyStep[];
  /** The daemon's own sentence (steps past the cap, steps with no picture). */
  note: string;
}

/** The most steps whose pictures are kept (the daemon's `MAX_STEPS`). */
export const MAX_STEPS = 30;

// ---- the words (VOCABULARY.md: Checked in the browser) ----
export const STEPS_TITLE = "Page through what the agent did in its browser during this reply";
export const STEPS_LABEL = "The agent's steps in its browser";

/** "Checked in the browser: 6 steps" (one: "1 step"). */
export function stepsHead(count: number): string {
  return `Checked in the browser: ${count} ${count === 1 ? "step" : "steps"}`;
}

function str(v: unknown, cap: number): string {
  return typeof v === "string" ? v.slice(0, cap) : "";
}

function whole(v: unknown, cap: number): number {
  return typeof v === "number" && Number.isInteger(v) && v >= 0 && v <= cap ? v : 0;
}

/** A reply line's `evidence.steps`, whitelisted; null when there are none. */
export function decodeSteps(raw: unknown): ReplySteps | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const r = raw as Record<string, unknown>;
  if (r.kind !== "pictures" && r.kind !== "steps") return null;
  const s = r.steps;
  if (!s || typeof s !== "object" || Array.isArray(s)) return null;
  const o = s as Record<string, unknown>;
  const items: ReplyStep[] = [];
  for (const it of Array.isArray(o.items) ? o.items : []) {
    if (!it || typeof it !== "object") continue;
    const x = it as Record<string, unknown>;
    const n = x.n;
    if (typeof n !== "number" || !Number.isInteger(n) || n < 1 || n > MAX_STEPS) continue;
    if (items.some((y) => y.n === n)) continue;
    items.push({
      n,
      words: str(x.words, 200),
      where: str(x.where, 200),
      at: str(x.at, 40),
      sha: str(x.sha, 16).replace(/[^0-9a-f]/gi, ""),
    });
  }
  items.sort((a, b) => a.n - b.n);
  const dropped = whole(o.dropped, 100_000);
  const count = Math.max(whole(o.count, 100_000), items.length + dropped);
  if (count < 1) return null;
  return { count, dropped, items, note: str(o.note, 400) };
}

/** The address an `<img>` loads a step's picture from (the token rides the
 *  query: an `<img>` sends no Authorization header; the hash keeps a newer
 *  picture from showing an older one). */
export function stepSrc(threadId: string, turnId: string, step: ReplyStep): string {
  const token = ijToken();
  const id = `step-${String(step.n).padStart(2, "0")}`;
  return `${API_BASE}/build/sessions/${encodeURIComponent(threadId)}/evidence/${encodeURIComponent(turnId)}/${id}?v=${encodeURIComponent(step.sha)}${token ? `&token=${encodeURIComponent(token)}` : ""}`;
}

/** "Step 3 of 6 · Clicked “Save”" — a step's name in the pictures view. */
export function stepName(step: ReplyStep, count: number): string {
  const head = `Step ${step.n} of ${count}`;
  return step.words ? `${head} · ${step.words}` : head;
}

/** The steps that have a picture to page through. */
export function steppable(steps: ReplySteps): ReplyStep[] {
  return steps.items.filter((s) => !!s.sha);
}
