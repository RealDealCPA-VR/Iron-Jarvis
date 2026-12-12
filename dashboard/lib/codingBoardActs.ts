// ACT FROM THE BOARD (24-b, R4.12 of docs/BUILD-OUT-PLAN-2026-11-20.md;
// idea 24 of docs/next-leaps/06-coding-proof-council-board-landing.md).
//
// Two drops act on the Board's Coding view, and nothing else does
// (lib/kanban.codingDropAction, the daemon's harness/board.acts_of):
//
//  - a card onto Queued: the "Do this tonight?" card reads what tonight would
//    do (GET /board/coding/tonight), and its Queue it press puts the work on
//    Tonight's list (POST /build/night {from: {kind, id}}): a Chat › Code
//    session on its own branch is carried on IN that session; any other card
//    is a new night task in its folder with a summary of the session;
//  - a card from Ready to review onto Merged: the merge card reads what
//    would be merged (GET /board/coding/merge, 25-a's preview for ONE
//    branch) and its Merge it press merges exactly that (POST
//    /board/coding/merge with the preview's id); the result and its Undo are
//    25-a's own record (/build/night/land/{id}).
//
// The drag, the keyboard drag and the card's Move to… menu all go through
// ONE act. Words follow VOCABULARY.md: Merged, never landed.

import { get, post } from "@/lib/api";
import { decodeLanding, decodeMerge, type Landing, type MergeRecord } from "@/lib/nightLand";
import { cardHref, cardSessionHref, type CodingCardView, type CodingLaneId } from "@/lib/codingBoard";
import { codingDropAction, type CodingDropAction } from "@/lib/kanban";

function rec(v: unknown): Record<string, unknown> | null {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

function str(v: unknown, cap = 600): string {
  return typeof v === "string" ? v.slice(0, cap) : "";
}

/** The Move to… menu's title (the keyboard and touch way to every drop). */
export const MOVE_TO_LABEL = "Move to…";
/** The "Do this tonight?" card. */
export const TONIGHT_HEAD = "Do this tonight?";
export const TONIGHT_PRESS = "Queue it";
export const NOT_NOW = "Not now";
/** Said once it is on Tonight's list. */
export const TONIGHT_DONE = "On Tonight's list.";
/** The main button of each lane (ONE per lane: the calm note). */
export const ANSWER_LABEL = "Answer";
export const MERGE_LABEL = "Merge";
export const STOP_LABEL = "Stop";
export const OPEN_PR_LABEL = "Open a pull request";
export const OPEN_PR_TITLE = "Opens the session, where Open a pull request is";

/** One choice of a card's Move to… menu. */
export interface MoveChoice {
  id: "queued" | "merged" | "stop" | "open_pr";
  label: string;
  /** What it does: a drop's act, Stop, or opening the session. */
  act: CodingDropAction | "stop" | "open";
  title?: string;
  /** An "open" choice's page (Open a pull request: the session itself). */
  href?: string;
}

/** The Move to… menu of a card: the lanes a drop would act on (by the ONE
 *  drop rule), then Stop while it works, then Open a pull request for a
 *  session on its own branch with none open. Empty: no menu. */
export function moveChoices(card: CodingCardView): MoveChoice[] {
  const out: MoveChoice[] = [];
  const lane = card.lane as CodingLaneId;
  if (codingDropAction(lane, "queued", card) === "queue_tonight" && card.tonight) {
    out.push({ id: "queued", label: "Queued", act: "queue_tonight", title: "Put it on Tonight's list" });
  }
  if (codingDropAction(lane, "merged", card) === "land" && card.merge) {
    out.push({ id: "merged", label: "Merged", act: "land", title: "See what would be merged, then merge it" });
  }
  if (card.stop) out.push({ id: "stop", label: STOP_LABEL, act: "stop" });
  if (
    (card.kind === "code" || card.kind === "tool") &&
    !!card.branch &&
    !card.pr &&
    (lane === "ready" || lane === "needs_you")
  ) {
    // 24-c review 5: the session's own page, where that press is, even while
    // a terminal holds its conversation (its card and Answer open the terminal).
    out.push({ id: "open_pr", label: OPEN_PR_LABEL, act: "open", title: OPEN_PR_TITLE, href: cardSessionHref(card) });
  }
  return out;
}

/** The ONE main button of a card's lane (Needs you: Answer; Ready to
 *  review: Merge), or null. */
export function mainButton(card: CodingCardView): { label: string; act: "open" | "land" } | null {
  // 24-c: a terminal waiting on its coding tool's question is answered in
  // the terminal itself (Answer opens it on Build).
  if (
    card.lane === "needs_you" &&
    (card.kind === "code" || card.kind === "tool" || card.kind === "night" || card.kind === "terminal")
  ) {
    return { label: ANSWER_LABEL, act: "open" };
  }
  if (card.lane === "ready" && card.merge) return { label: MERGE_LABEL, act: "land" };
  return null;
}

/** A card's id as `{kind, id}` (`code:abc` -> {code, abc}). */
export function cardFrom(card: Pick<CodingCardView, "id">): { kind: string; id: string } | null {
  const i = card.id.indexOf(":");
  if (i <= 0) return null;
  return { kind: card.id.slice(0, i), id: card.id.slice(i + 1) };
}

/** What a drop on Queued would do, read before anything is queued. */
export interface TonightLook {
  card: string;
  /** Why it cannot ("" = it can). */
  refused: string;
  continues: boolean;
  words: string;
  folderName: string;
  branch: string;
  sentence: string;
  when: string;
  from: { kind: string; id: string } | null;
}

export function decodeTonight(raw: unknown, card: string): TonightLook {
  const r = rec(raw);
  const f = rec(r?.from);
  return {
    card: str(r?.card, 320) || card,
    refused: str(r?.refused, 600),
    continues: r?.continues === true,
    words: str(r?.words, 400),
    folderName: str(r?.folder_name, 300),
    branch: str(r?.branch, 300),
    sentence: str(r?.sentence, 600),
    when: str(r?.when, 400),
    from: f && str(f.kind, 20) && str(f.id, 300) ? { kind: str(f.kind, 20), id: str(f.id, 300) } : null,
  };
}

export async function readTonight(card: string): Promise<TonightLook> {
  return decodeTonight(await get<unknown>(`/board/coding/tonight?card=${encodeURIComponent(card)}`), card);
}

/** The Queue it press: the daemon works everything out again from its own
 *  records; one task per card. */
export async function queueTonight(from: { kind: string; id: string }): Promise<void> {
  await post<unknown>("/build/night", { from });
}

/** The merge card: what would be merged, with its id. */
export interface MergeLookView {
  card: string;
  title: string;
  landing: Landing | null;
  merges: MergeRecord[];
  emergencyStop: boolean;
}

export function decodeMergeLook(raw: unknown, card: string): MergeLookView {
  const r = rec(raw);
  return {
    card: str(r?.card, 320) || card,
    title: str(r?.title, 300),
    landing: decodeLanding(r?.landing),
    merges: (Array.isArray(r?.merges) ? (r?.merges as unknown[]) : [])
      .map(decodeMerge)
      .filter((m): m is MergeRecord => m !== null),
    emergencyStop: r?.emergency_stop === true,
  };
}

export async function readMergeLook(card: string): Promise<MergeLookView> {
  return decodeMergeLook(await get<unknown>(`/board/coding/merge?card=${encodeURIComponent(card)}`), card);
}

/** Merge it: exactly the merge card's preview (its id). */
export async function startBoardMerge(card: string, previewId: string): Promise<MergeRecord | null> {
  const r = rec(await post<unknown>("/board/coding/merge", { card, preview_id: previewId }));
  return decodeMerge(r?.merge);
}

/** Stop, by what the card says it is (its night task, a reply). */
export async function stopCard(card: CodingCardView): Promise<void> {
  if (card.stop === "night" && card.task_id) {
    await post(`/build/night/${encodeURIComponent(card.task_id)}/cancel`, {});
  } else if (card.stop === "turn" && card.turn_id) {
    await post(`/chat/turns/${encodeURIComponent(card.turn_id)}/stop`, {});
  } else if (card.stop === "tool" && card.session_id) {
    await post(`/build/app/sessions/${encodeURIComponent(card.session_id)}/interrupt`, {});
  } else {
    throw new Error("This card has nothing running to stop.");
  }
}

/** Where Answer goes: where the card lives (a terminal holding the session:
 *  that terminal, where its question is answered). An "open" choice of Move
 *  to… goes to its own `href` (Open a pull request: the session itself). */
export function openHref(card: CodingCardView, choice?: Pick<MoveChoice, "href">): string {
  return choice?.href || cardHref(card);
}
