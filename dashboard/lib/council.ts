/**
 * Next leaps 23-a: THE COUNCIL WITH TOOLS, FROM CHAT › CODE — the screen's
 * reading of the daemon's harness/council.py.
 *
 * One task done several ways at once: the user's own coding tools (Claude
 * Code, Codex and the other signed-in ones) and Jarvis on a model, each in
 * its own copy of the folder. The box's chip reads "Council…" (today's "Try
 * on several models" is the same thing and the same name now, D-23.1).
 *
 * A council with a coding tool in it starts only from its START CARD
 * (`POST /build/sessions/{id}/council/plan`, which reads only): each seat
 * with where it runs and what it costs, the one check every attempt is
 * judged by, and "About three times the usage of one reply". Start sends the
 * card's `plan_id` (`/council/start`), so nothing starts that the card did
 * not show. Every decoder WHITELISTS. Kept outside lib/api.ts (tests mock it
 * wholesale); the press uses `post` from it.
 */

import { ApiError, get, post } from "@/lib/api";
import { decodeCodingTools } from "@/lib/buildApp";
import type { TryOnPick } from "@/lib/buildAttempts";

/** A coding tool the chip can offer (installed, and not signed out). */
export interface CouncilTool {
  id: string;
  label: string;
}

export type SeatCost = "free" | "plan" | "pay" | "own" | "";

/** One seat of the council as its start card shows it. */
export interface CouncilSeat {
  key: string;
  label: string;
  kind: "tool" | "model";
  whereWords: string;
  cost: SeatCost;
  costWords: string;
  /** "Claude Code on your plan (42% of this window used)". */
  line: string;
  accountName: string;
  percent: number | null;
}

/** Next leaps 23-b (D-23.2): the reviewer, one more seat on the card — it
 *  reads every attempt that passes the check, side by side. */
export interface CouncilReviewer {
  label: string;
  /** "Codex reads every attempt that passes the check, side by side, on your plan." */
  line: string;
  whereWords: string;
  cost: SeatCost;
  costWords: string;
  percent: number | null;
}

/** The start card. */
export interface CouncilPlan {
  planId: string;
  title: string;
  task: string;
  lead: string;
  seats: CouncilSeat[];
  usageLine: string;
  checkWords: string;
  checkCommand: string;
  handoffWords: string;
  /** Next leaps 23-b: the reviewer's seat (null = none), and why one may
   *  not read when it may not ("No reviewer: this session is Local only…"). */
  reviewer: CouncilReviewer | null;
  reviewerNote: string;
}

const rec = (v: unknown): Record<string, unknown> | null =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
const str = (v: unknown, max = 2000): string => (typeof v === "string" ? v.slice(0, max) : "");

const COSTS: ReadonlySet<string> = new Set(["free", "plan", "pay", "own"]);

export function decodeCouncilPlan(raw: unknown): CouncilPlan | null {
  const r = rec(raw);
  const planId = str(r?.plan_id, 80);
  if (!r || !planId) return null;
  const seats: CouncilSeat[] = [];
  for (const item of Array.isArray(r.seats) ? r.seats.slice(0, 3) : []) {
    const s = rec(item);
    const label = str(s?.label, 120);
    if (!s || !label) continue;
    const pct = s.percent;
    seats.push({
      key: str(s.key, 300),
      label,
      kind: s.kind === "tool" ? "tool" : "model",
      whereWords: str(s.where_words, 60),
      cost: typeof s.cost === "string" && COSTS.has(s.cost) ? (s.cost as SeatCost) : "",
      costWords: str(s.cost_words, 60),
      line: str(s.line, 300) || label,
      accountName: str(s.account_name, 80),
      percent: typeof pct === "number" && Number.isFinite(pct) && pct >= 0 ? Math.round(pct) : null,
    });
  }
  if (!seats.length) return null;
  const check = rec(r.check);
  const rv = rec(r.reviewer);
  const rvLabel = str(rv?.label, 120);
  const rvPct = rv?.percent;
  const reviewer: CouncilReviewer | null =
    rv && rvLabel
      ? {
          label: rvLabel,
          line: str(rv.line, 400) || rvLabel,
          whereWords: str(rv.where_words, 60),
          cost: typeof rv.cost === "string" && COSTS.has(rv.cost) ? (rv.cost as SeatCost) : "",
          costWords: str(rv.cost_words, 60),
          percent: typeof rvPct === "number" && Number.isFinite(rvPct) && rvPct >= 0 ? Math.round(rvPct) : null,
        }
      : null;
  return {
    planId,
    title: str(r.title, 80) || "The council",
    task: str(r.task, 20_000),
    lead: str(r.lead, 1200),
    seats,
    usageLine: str(r.usage_line, 200),
    checkWords: str(check?.words, 600),
    checkCommand: str(check?.command, 500),
    handoffWords: str(r.handoff_words, 400),
    reviewer,
    reviewerNote: reviewer ? "" : str(r.reviewer_note, 400),
  };
}

/** Does this pick list need the start card (a coding tool is in it)? A
 *  council of models only starts at once, as "Try on several models" did. */
export function needsStartCard(picks: readonly TryOnPick[]): boolean {
  return picks.some((p) => !!p.tool);
}

/** The seats the start card is asked for (tools by id, models by row). */
export function councilSeats(picks: readonly TryOnPick[]): Record<string, string>[] {
  return picks.map((p): Record<string, string> => (p.tool ? { tool: p.tool } : { provider: p.provider, model: p.model }));
}

export interface PlanAnswer {
  plan: CouncilPlan | null;
  /** The daemon's one sentence when it refused (nothing started). */
  refused: string;
}

/** POST /build/sessions/{id}/council/plan — reads only, starts nothing. */
export async function planCouncil(threadId: string, task: string, picks: readonly TryOnPick[]): Promise<PlanAnswer> {
  try {
    const raw = await post<unknown>(`/build/sessions/${encodeURIComponent(threadId)}/council/plan`, {
      task,
      seats: councilSeats(picks),
    });
    const plan = decodeCouncilPlan(raw);
    return plan ? { plan, refused: "" } : { plan: null, refused: "The council's card could not be read. Try again." };
  } catch (e) {
    const words = e instanceof ApiError || e instanceof Error ? e.message : "";
    return { plan: null, refused: words || "The council's card could not be read. Try again." };
  }
}

/** Where Start goes (the turn's frames come back on it, like a message). */
export function councilStartPath(threadId: string): string {
  return `/build/sessions/${encodeURIComponent(threadId)}/council/start`;
}

/** The coding tools the chip lists above the models: installed and not
 *  signed out (GET /build/app/harnesses, cached reads only). Never throws. */
export async function councilTools(): Promise<CouncilTool[]> {
  try {
    const raw = await Promise.resolve().then(() => get<unknown>("/build/app/harnesses"));
    return decodeCodingTools(raw)
      .filter((t) => t.installed && t.signedIn !== false)
      .map((t) => ({ id: t.id, label: t.label }));
  } catch {
    return [];
  }
}

/** One coding tool as a pick of the chip. */
export function toolPick(t: CouncilTool): TryOnPick {
  return { provider: "", model: "", label: t.label, tool: t.id };
}

/** Next leaps 23-b: the frame the council's turn sends while its reviewer
 *  reads the attempts that passed (state "reading"), and when it has read. */
export const COUNCIL_REVIEW_FRAME = "council_review";

export interface CouncilReading {
  reviewer: string;
  count: number;
}

/** The frame's data while the reviewer reads; null once it has read. */
export function decodeCouncilReading(raw: unknown): CouncilReading | null {
  const r = rec(raw);
  if (!r || r.state !== "reading") return null;
  const n = typeof r.count === "number" && Number.isFinite(r.count) ? Math.max(1, Math.min(3, Math.round(r.count))) : 1;
  return { reviewer: str(r.reviewer, 120) || "The reviewer", count: n };
}

/** "Codex, the reviewer, is reading the 2 attempts that passed, side by side." */
export function councilReadingWords(r: CouncilReading): string {
  const what = r.count === 1 ? "the attempt that passed" : `the ${r.count} attempts that passed, side by side`;
  return r.reviewer === "The reviewer" ? `The reviewer is reading ${what}.` : `${r.reviewer}, the reviewer, is reading ${what}.`;
}
