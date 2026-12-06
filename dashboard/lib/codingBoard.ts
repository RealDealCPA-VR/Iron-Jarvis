// THE BOARD'S CODING VIEW (24-a, R3.6 of docs/BUILD-OUT-PLAN-2026-11-20.md;
// idea 24, choices D-24.1 and D-24.2).
//
// The board you already have gets a second view, Coding: every coding session
// from every tool, every night task and every open pull request is ONE card in
// one of five lanes — Queued, Working, Needs you, Ready to review, Merged —
// worked out by the daemon from Iron Jarvis's own records
// (`GET /board/coding`, harness/board). This file only words and opens them.
//
// Calm (the row's note): at phone width ONE lane at a time with a lane picker;
// the view is read only while it is on screen (usePolledApi stops while the
// window is hidden, and nothing reads it while Agent runs is shown), and again
// when a coding session's event arrives. The Code views reach it through
// their menus, never a new header button. Acting from the board is 24-b
// (lib/codingBoardActs.ts); terminals on it (24-c) are a later phase.
//
// Pure: no React, no fetch. Kept out of lib/api.ts (tests mock it wholesale).

import { buildCodeHref, toolLabel } from "./buildApp";
import { buildSessionHref, CODE_VIEW_LINK } from "./buildLinks";
import { CODING_SESSION_JARVIS, codingSessionWith } from "./buildWords";
import { statusWords } from "./statusWords";

/** The daemon's read of the Coding view. */
export const CODING_BOARD_PATH = "/board/coding";
/** How often the view re-reads the board while it is on screen (ms). */
export const CODING_BOARD_POLL_MS = 15_000;
/** The events that make the view read the board again at once. */
export const CODING_BOARD_EVENTS = ["build.*"] as const;
/** The Board page's address with the Coding view in front (the Code views'
 *  menu link, and `/kanban?work=coding`). */
export const CODING_BOARD_HREF = "/sessions?view=board&work=coding";
/** The menu link's words in both Code views. */
export const OPEN_BOARD_LABEL = "Open the Board";
export const OPEN_BOARD_TITLE = "Every coding session, night task and pull request, in lanes";

export type CodingLaneId = "queued" | "working" | "needs_you" | "ready" | "merged";

/** The lanes, left to right. */
export const CODING_LANE_ORDER: readonly CodingLaneId[] = ["queued", "working", "needs_you", "ready", "merged"];

export interface CodingCardView {
  id: string;
  kind: "code" | "tool" | "night" | "pr" | "attempt";
  lane: CodingLaneId;
  title: string;
  /** "jarvis" for Chat › Code, else the Build › Code tool's id. */
  tool: string;
  folder: string;
  folder_name?: string;
  branch?: string;
  pr?: { url: string; number?: string; checks?: string } | null;
  /** The newest check, in the record's own words ("14 of 14 passed"). */
  check?: string;
  /** Why it is in its lane. */
  why: string;
  at?: string;
  thread_id?: string;
  session_id?: string;
  task_id?: string;
  night?: boolean;
  /** 24-b: a drop on Queued puts it on Tonight's list (harness/board.acts_of). */
  tonight?: boolean;
  /** 24-b: a drop from Ready to review on Merged opens its merge card. */
  merge?: boolean;
  /** 24-b: what Stop ends while it works: its night task, a Chat › Code
   *  reply (`turn_id`) or a Build › Code reply; "" = no Stop. */
  stop?: "" | "night" | "turn" | "tool";
  turn_id?: string;
  /** The team layout sorts siblings by it (lib/teamLayout.layoutTeams). */
  created_at?: string;
}

export interface CodingBoardData {
  cards: CodingCardView[];
  parents: Record<string, string>;
  counts: Partial<Record<CodingLaneId, number>>;
  truncated?: boolean;
}

/** The first card a lane has when nothing was picked: where the user is
 *  needed first, then what runs, then what waits for a review. */
const DEFAULT_PICK: readonly CodingLaneId[] = ["needs_you", "working", "ready", "queued", "merged"];

/** The lane the phone's lane picker opens on. */
export function defaultLane(counts: Partial<Record<CodingLaneId, number>> | null | undefined): CodingLaneId {
  for (const lane of DEFAULT_PICK) if ((counts?.[lane] ?? 0) > 0) return lane;
  return "working";
}

/** A lane's title and tone from the ONE status table (Queued, Working and
 *  Needs you are its words; Ready to review and Merged are added there). */
export function codingLaneWords(lane: CodingLaneId): { title: string; tone: ReturnType<typeof statusWords>["tone"] } {
  // "waiting_you" is the table's raw status for "Needs you" (a teammate
  // waiting on the user): the same object, so the same word and tone.
  const raw = lane === "ready" ? "ready_to_review" : lane === "needs_you" ? "waiting_you" : lane;
  const w = statusWords(raw);
  return { title: w.word, tone: w.tone };
}

/** What an empty lane says. */
export const CODING_LANE_EMPTY: Readonly<Record<CodingLaneId, string>> = {
  queued: "Nothing is queued for tonight",
  working: "Nothing is working right now",
  needs_you: "Nothing is waiting for you",
  ready: "Nothing is ready to review",
  merged: "Nothing was merged in the last two weeks",
};

/** The hint under a lane's title (never a second status word). */
export const CODING_LANE_HINT: Readonly<Record<CodingLaneId, string>> = {
  queued: "On Tonight's list",
  working: "A reply, a night task or a check running",
  needs_you: "A question, a failed check or a stop",
  ready: "Changes not merged yet",
  merged: "The last two weeks",
};

/** Which coding session a card is: "Coding session (Codex)", "Coding
 *  session (Jarvis)"; a night task says so. */
export function cardToolWords(card: CodingCardView): string {
  if (card.kind === "night") return "Night task";
  if (card.kind === "pr") return "Pull request";
  if (card.kind === "attempt") return "Attempt";
  if (!card.tool || card.tool === "jarvis") return card.night ? `${CODING_SESSION_JARVIS}, night task` : CODING_SESSION_JARVIS;
  return codingSessionWith(toolLabel(card.tool));
}

/** Where a card opens: where it lives. A pull request whose session is
 *  archived opens that session too (its record is kept there). */
export function cardHref(card: CodingCardView): string {
  if (card.kind === "tool" && card.session_id) return buildCodeHref(card.session_id);
  if (card.thread_id) return buildSessionHref(card.thread_id);
  return CODE_VIEW_LINK;
}

/** The pull request chip's words: "Pull request #12 · checks pass". */
export function prWords(pr: CodingCardView["pr"]): string {
  if (!pr || !pr.url) return "";
  const head = pr.number ? `Pull request #${pr.number}` : "Pull request";
  const checks =
    pr.checks === "passing"
      ? "checks pass"
      : pr.checks === "failing"
        ? "checks fail"
        : pr.checks === "fixing"
          ? "checks being fixed"
          : pr.checks === "waiting"
            ? "checks not finished"
            : "";
  return checks ? `${head} · ${checks}` : head;
}

/** The board's cards by lane, each card's `created_at` from its `at`. */
export function codingLanes(data: CodingBoardData | null | undefined): Record<CodingLaneId, CodingCardView[]> {
  const out = { queued: [], working: [], needs_you: [], ready: [], merged: [] } as Record<CodingLaneId, CodingCardView[]>;
  for (const c of data?.cards ?? []) {
    const lane = (CODING_LANE_ORDER as readonly string[]).includes(c.lane) ? c.lane : null;
    if (!lane) continue; // a lane this page does not know is never guessed into another
    out[lane].push({ ...c, created_at: c.created_at ?? c.at ?? "" });
  }
  return out;
}

/** Which view of the Board a URL names (`work=coding`), else null. */
export function workOfSearch(search: string | null | undefined): "coding" | "runs" | null {
  try {
    const w = new URLSearchParams(search ?? "").get("work");
    return w === "coding" ? "coding" : w === "runs" ? "runs" : null;
  } catch {
    return null;
  }
}
