/**
 * Try a model on your last five questions (next leaps 43-d).
 *
 * "Try it" on an installed model (Model servers › Models), or "try qwen on my
 * last five questions" in chat: the chat's last five answered questions are
 * asked of that model, and a card shows each question with the answer the
 * chat got then beside the new one, with time and tokens. Nothing is changed;
 * "Use this model" makes it that chat's model through the chat page's own
 * model menu pick.
 *
 * The wire, from `src/iron_jarvis/daemon/routes/fleet.py`:
 *   POST /chat/threads/{id}/try-model   {provider, model} or {node, model}
 *   GET  /chat/try-model/{id}           the try, as its card shows it
 *   POST /chat/try-model/{id}/stop      Stop
 * and the events `model.try.progress` (once per answer) / `model.try.ended`.
 *
 * Every read is decoded defensively: a question and an answer are text,
 * never markup. Its own file (not lib/api.ts, which ~70 test files mock).
 */

import { get, post } from "@/lib/api";

export const TRY_EVENT_TYPES = ["model.try.progress", "model.try.ended"] as const;

/** "Use this model" from a card: the chat page picks it for that chat. */
export const USE_MODEL_EVENT = "ij:use-model";
/** "Use this model" from another page lands on the chat with this param. */
export const USE_MODEL_PARAM = "use_model";

export type TryState = "asking" | "done" | "stopped" | "failed";

export interface TryAnswer {
  text: string;
  /** Seconds it took; null = not known. 0 is a measured time under 0.05 s
   *  ("under 0.1 s"). */
  seconds: number | null;
  /** Tokens it wrote; null = not known (never zero). */
  tokens: number | null;
  /** The model the chat's answer came from (the old answer only). */
  by?: string;
  /** Why the new answer did not come (the new answer only). */
  error?: string;
}

export interface TryItem {
  question: string;
  /** Files were attached to the question in the chat; the tried model got
   *  its words only. */
  attached: boolean;
  /** Sent to the tried model. Asked with no answer: a Stop came while the
   *  question was with the model. */
  asked: boolean;
  old: TryAnswer;
  /** null until the tried model has answered it. */
  new: TryAnswer | null;
}

export interface ModelTry {
  id: string;
  thread_id: string;
  chat_title: string;
  model: string;
  name: string;
  server: string;
  /** The model menu's choice ("provider::model"). */
  choice: string;
  state: TryState;
  done: number;
  total: number;
  words: string;
  tools_off_words: string;
  nothing_changed_words: string;
  items: TryItem[];
}

export interface ChatChoice {
  id: string;
  title: string;
}

const str = (v: unknown, max = 20_000): string => (typeof v === "string" ? v.slice(0, max) : "");
const num = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) && v > 0 ? v : null;
/** A time: the daemon sends null when it is not known, and a measured time
 *  rounded to tenths, so 0 is a time that WAS measured (under 0.05 s). */
const secs = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) && v >= 0 ? v : null;

function decodeAnswer(raw: unknown, side: "old" | "new"): TryAnswer | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  return {
    text: str(r.text),
    seconds: secs(r.seconds),
    tokens: num(r.tokens),
    ...(side === "old" ? { by: str(r.by, 120) } : { error: str(r.error, 400) }),
  };
}

export function decodeTry(raw: unknown): ModelTry | null {
  const outer = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : null;
  const t = outer && outer.try && typeof outer.try === "object" ? (outer.try as Record<string, unknown>) : outer;
  if (!t || !str(t.id) || !str(t.thread_id)) return null;
  const state = (["asking", "done", "stopped", "failed"] as const).find((s) => s === t.state) ?? "asking";
  const items: TryItem[] = [];
  for (const it of Array.isArray(t.items) ? t.items.slice(0, 5) : []) {
    if (!it || typeof it !== "object") continue;
    const r = it as Record<string, unknown>;
    const old = decodeAnswer(r.old, "old");
    if (!str(r.question) || !old) continue;
    const neu = decodeAnswer(r.new, "new");
    // An answer means it was asked, whatever an older daemon sent.
    items.push({ question: str(r.question), attached: r.attached === true, asked: r.asked === true || neu !== null, old, new: neu });
  }
  return {
    id: str(t.id, 80),
    thread_id: str(t.thread_id, 80),
    chat_title: str(t.chat_title, 200),
    model: str(t.model, 200),
    name: str(t.name, 120) || str(t.model, 120),
    server: str(t.server, 80),
    choice: str(t.choice, 300),
    state,
    done: typeof t.done === "number" ? t.done : items.filter((i) => i.new).length,
    total: typeof t.total === "number" ? t.total : items.length,
    words: str(t.words, 600),
    tools_off_words: str(t.tools_off_words, 400),
    nothing_changed_words: str(t.nothing_changed_words, 300),
    items,
  };
}

/** "2.5 s", "1 min 4 s", "under 0.1 s" for a measured time too short to
 *  show in tenths; "time not known" when it is not known. */
export function secondsWords(s: number | null): string {
  if (s === null) return "time not known";
  if (s < 0.05) return "under 0.1 s";
  if (s < 60) return `${s.toFixed(1).replace(/\.0$/, "")} s`;
  const m = Math.floor(s / 60);
  return `${m} min ${Math.round(s - m * 60)} s`;
}

/** "412 tokens"; "tokens not known" when they are not. */
export function tokensWords(n: number | null): string {
  if (n === null) return "tokens not known";
  return `${Math.round(n).toLocaleString("en-US")} token${n === 1 ? "" : "s"}`;
}

/** The card's one-line progress: "Asking Qwen3 8B: 2 of 5 answered." */
export function tryProgressWords(t: Pick<ModelTry, "state" | "name" | "done" | "total" | "words">): string {
  if (t.state === "asking") return `Asking ${t.name}: ${t.done} of ${t.total} answered.`;
  return t.words;
}

export async function startTry(threadId: string, body: { provider?: string; node?: string; model: string }): Promise<ModelTry | null> {
  return decodeTry(await post<unknown>(`/chat/threads/${encodeURIComponent(threadId)}/try-model`, body));
}

export async function readTry(id: string): Promise<ModelTry | null> {
  return decodeTry(await get<unknown>(`/chat/try-model/${encodeURIComponent(id)}`));
}

export async function stopTry(id: string): Promise<ModelTry | null> {
  return decodeTry(await post<unknown>(`/chat/try-model/${encodeURIComponent(id)}/stop`, {}));
}

/** The newest chats, for "Try it"'s choice of chat (newest first). */
export async function readRecentChats(limit = 8): Promise<ChatChoice[]> {
  const raw = await get<unknown>(`/chat/threads?limit=${limit}`);
  const rows = raw && typeof raw === "object" ? (raw as { threads?: unknown }).threads : null;
  const out: ChatChoice[] = [];
  for (const r of Array.isArray(rows) ? rows : []) {
    if (!r || typeof r !== "object") continue;
    const row = r as Record<string, unknown>;
    if (!str(row.id)) continue;
    out.push({ id: str(row.id, 80), title: str(row.title, 120) || "Untitled chat" });
  }
  return out;
}

/** "Use this model" from another page: the chat, with the model picked. */
export function pickModelHref(threadId: string, choice: string): string {
  return `/chat?thread=${encodeURIComponent(threadId)}&${USE_MODEL_PARAM}=${encodeURIComponent(choice)}`;
}

/** "Use this model" on a card in the chat page: the page picks it. True
 *  only when the chat page TOOK the pick (its listener marks the event
 *  handled, `takeModelPick`); false when nothing here listens (Chat beside,
 *  any other page), so a card never says "Picked" over a pick nobody made. */
export function announceModelPick(threadId: string, choice: string): boolean {
  const ev = new CustomEvent(USE_MODEL_EVENT, { detail: { thread: threadId, choice }, cancelable: true });
  return !window.dispatchEvent(ev);
}

/** The chat page's side: the pick an event carries, marked as taken (the
 *  card then says "Picked for this chat"); null, and NOT taken, when it is
 *  not well formed. */
export function takeModelPick(e: Event): { thread: string; choice: string } | null {
  const want = modelPickOfEvent(e);
  if (want) e.preventDefault();
  return want;
}

/** What a USE_MODEL_EVENT carries; null when it is not well formed. */
export function modelPickOfEvent(e: Event): { thread: string; choice: string } | null {
  const d = (e as CustomEvent<{ thread?: unknown; choice?: unknown }>).detail;
  const thread = d && typeof d.thread === "string" ? d.thread.trim() : "";
  const choice = d && typeof d.choice === "string" ? d.choice.trim() : "";
  return thread && choice.includes("::") ? { thread, choice } : null;
}
