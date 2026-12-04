/**
 * Next leaps 41-b: a question from a paired computer about a task this one
 * sent it ("Which of the two price lists should I use?"), with a box to
 * answer, in the chat that sent the task.
 *
 * The daemon writes the line (`daemon/chat_append`, `peers/ask_back.clean`)
 * with `peerQuestion` beside it: {peer, id, session, state, choices, until?,
 * answer?, words?}. This file only DECODES it (a whitelist, sizes capped), so
 * a saved chat that holds anything else under the key draws no card, and says
 * the card's words (VOCABULARY.md, the row for a paired computer's question).
 *
 * The answer goes through `POST /peers/{peer}/answer` (the daemon claims the
 * question on its line, sends it to that computer, and settles the line:
 * answered, gone, or open again), so a reopened chat shows the answer, never
 * the box again.
 *
 * IMPORT-FREE (no lib/api): the chat's test files mock lib/api wholesale.
 */

export type PeerQuestionState = "open" | "sending" | "answered" | "gone";

export interface ChatPeerQuestion {
  /** The paired computer that asked (its name on this computer). */
  peer: string;
  /** The question's id, and the run on that computer that asked it. */
  id: string;
  session: string;
  state: PeerQuestionState;
  /** Up to four short choices. */
  choices: string[];
  /** When that computer stops waiting (ISO), when it said. */
  until?: string;
  /** The answer, once given. */
  answer?: string;
  /** Why it can no longer be answered, in words. */
  words?: string;
}

const STATES: readonly PeerQuestionState[] = ["open", "sending", "answered", "gone"];
const ID = /^[A-Za-z0-9_-]{1,64}$/;
export const PEER_ANSWER_CHARS = 2000;

/** The box's placeholder. */
export const PEER_ANSWER_PLACEHOLDER = "Your answer";
/** The one main button. */
export const PEER_ANSWER_SEND = "Send answer";
/** Above the answer once given. */
export const PEER_ANSWERED = "You answered:";
/** When the press could not be sent, and no sentence came back. */
export const PEER_ANSWER_FAILED = "That answer could not be sent. Try again.";

/** "desk waits for your answer until 14:32, then decides by itself." */
export function waitsWords(peer: string, until: string | undefined, fmt: (iso: string) => string): string {
  if (!until) return `${peer} waits up to 30 minutes for your answer, then decides by itself.`;
  return `${peer} waits for your answer until ${fmt(until)}, then decides by itself.`;
}

/** After a Send that reached it. */
export function sentWords(peer: string): string {
  return `Sent to ${peer}. Its task carries on with your answer.`;
}

/** A question that can no longer be answered, when the line holds no words. */
export function goneWords(peer: string): string {
  return `${peer} no longer waits for this answer: its task ended, the wait ran out, or it was answered.`;
}

/** The answer route's path. */
export function peerAnswerPath(peer: string): string {
  return `/peers/${encodeURIComponent(peer)}/answer`;
}

function line(raw: unknown, cap: number): string {
  if (typeof raw !== "string") return "";
  const flat = raw.split(/\s+/).filter(Boolean).join(" ");
  return flat.length <= cap ? flat : flat.slice(0, cap - 1).trimEnd() + "…";
}

/** The message's `peerQuestion`, or null for anything else. */
export function decodePeerQuestion(raw: unknown): ChatPeerQuestion | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const r = raw as Record<string, unknown>;
  const peer = line(r.peer, 60);
  const id = typeof r.id === "string" && ID.test(r.id) ? r.id : "";
  const session = typeof r.session === "string" && ID.test(r.session) ? r.session : "";
  if (!peer || !id || !session) return null;
  const state = STATES.includes(r.state as PeerQuestionState) ? (r.state as PeerQuestionState) : "open";
  const choices: string[] = [];
  if (Array.isArray(r.choices)) {
    for (const c of r.choices.slice(0, 16)) {
      const text = line(c, 120);
      if (text && !choices.includes(text)) choices.push(text);
      if (choices.length >= 4) break;
    }
  }
  const out: ChatPeerQuestion = { peer, id, session, state, choices };
  if (typeof r.until === "string" && !Number.isNaN(Date.parse(r.until))) out.until = r.until;
  if (typeof r.answer === "string" && r.answer.trim()) out.answer = r.answer.trim().slice(0, PEER_ANSWER_CHARS);
  if (typeof r.words === "string" && r.words.trim()) out.words = r.words.trim().slice(0, 300);
  return out;
}

/** Answers given in this window, kept for every later save of the chat (a
 *  turn that began before the press saves a history still holding the box):
 *  by question id. */
export type SettledPeerQuestions = Map<string, ChatPeerQuestion>;

export function applySettledPeerQuestions<M extends { peerQuestion?: unknown }>(
  msgs: M[],
  settled: ReadonlyMap<string, ChatPeerQuestion>,
): M[] {
  if (settled.size === 0) return msgs;
  let changed = false;
  const out = msgs.map((m) => {
    const q = decodePeerQuestion(m.peerQuestion);
    if (!q) return m;
    const done = settled.get(q.id);
    if (!done || done.state === q.state) return m;
    changed = true;
    return { ...m, peerQuestion: done };
  });
  return changed ? out : msgs;
}
