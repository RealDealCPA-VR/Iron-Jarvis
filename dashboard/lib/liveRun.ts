/**
 * BIG TASKS START INSIDE THE CHAT, AS A LIVE CARD (idea 39, phase 39-b).
 *
 * A long request of several pieces of work, or a request to build software,
 * still gets its link out of the chat (the team's objective composer, Chat ›
 * Code). The same door now also carries `start` ({kind, request_turn}) from
 * the daemon (`daemon/start_here.offer_start`), and the doors row draws
 * **Start it here** / **Start a coding session here** as the main button
 * beside the link. Nothing starts until it is pressed; the press sends the
 * user's OWN message (the request the reply answers, `requestBefore`), never
 * the model's words.
 *
 * The daemon then writes the card's line into the chat
 * (`{liveRun: {kind, id, turn?, fromTurn?}}`), so a reload or another window
 * finds it; the page draws that line as `components/chat/LiveRunCard`, which
 * refreshes ONLY while it is on screen and its task is still going. How the
 * task ended is read from the daemon's record (the run's status and the
 * ledger's verdict; a coding reply's saved line), never the model's closing
 * words. The result itself comes home as its own line.
 *
 * Import-light: the decoders are pure, so the page and the tests share them.
 */

/** The two kinds of work that start here (`start_here.START_KINDS`). */
export type LiveRunKind = "objective" | "coding";

/** A card's line, as the daemon wrote it. */
export interface LiveRun {
  kind: LiveRunKind;
  /** The objective's run id, or the coding session's id. */
  id: string;
  /** A coding session's first turn (its Stop and note go to it). */
  turn?: string;
  /** The chat turn whose request it started. */
  fromTurn?: string;
}

/** What a door's `start` says. */
export interface DoorStart {
  kind: LiveRunKind;
  /** The chat turn whose request the press sends (may be ""). */
  requestTurn: string;
}

/** The doors row's main button, by kind. */
export const START_HERE_LABEL = "Start it here";
export const START_CODING_HERE_LABEL = "Start a coding session here";

/** How often a card that is ON SCREEN reads its task again while it goes. */
export const LIVE_RUN_REFRESH_MS = 3000;

/** The card's words. */
export const LIVE_RUN_WORDS = {
  objectiveTitle: "Team objective",
  codingTitle: "Coding session",
  working: "Working",
  planning: "Jarvis is planning the work",
  codingWorking: "Writing the reply",
  codingDone: "Reply finished. It is below.",
  codingUnfinished: "The reply did not finish. What it wrote is below.",
  /** No report of it is in this chat (it ended across a restart, was
   *  carried on under a new turn, or could not be written here). */
  codingDoneElsewhere: "Reply finished. Open it in Chat › Code to read it.",
  codingUnfinishedElsewhere: "The reply did not finish. Open it in Chat › Code to see where it stopped.",
  noteLabel: "Add a note",
  notePlaceholder: "Add a note while it works",
  noteSend: "Send note",
  noteSent: "Note sent. It is read at the next step.",
  stop: "Stop",
  stopping: "Stopping…",
  openObjective: "Open the full page",
  openCoding: "Open in Chat › Code",
  gone: "This task could not be found.",
  cantRead: "Could not read how it is going. It tries again while this card is on screen.",
} as const;

const KINDS: ReadonlySet<string> = new Set(["objective", "coding"]);

function str(v: unknown): string {
  return typeof v === "string" ? v.trim() : "";
}

/** A saved line's card, shape-checked (a reopened chat hands back whatever
 *  the disk held), or null. */
export function decodeLiveRun(raw: unknown): LiveRun | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const kind = str(r.kind);
  const id = str(r.id);
  if (!KINDS.has(kind) || !id) return null;
  const out: LiveRun = { kind: kind as LiveRunKind, id };
  const turn = str(r.turn);
  const fromTurn = str(r.fromTurn);
  if (turn) out.turn = turn;
  if (fromTurn) out.fromTurn = fromTurn;
  return out;
}

/** A door's `start` (the daemon's `{kind, request_turn}`), or null. */
export function decodeDoorStart(raw: unknown): DoorStart | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const kind = str(r.kind);
  if (!KINDS.has(kind)) return null;
  return { kind: kind as LiveRunKind, requestTurn: str(r.request_turn ?? r.requestTurn) };
}

/** The main button's words for a door's start. */
export function startLabel(start: DoorStart): string {
  return start.kind === "coding" ? START_CODING_HERE_LABEL : START_HERE_LABEL;
}

/** The first line of a request, cut at `cap` characters (a session's title). */
export function firstLine(text: string, cap = 80): string {
  const line = String(text ?? "").trim().split("\n")[0].trim();
  return line.length > cap ? `${line.slice(0, cap - 1).trimEnd()}…` : line;
}

/** The body of the press for an objective (`POST /missions`). */
export function objectiveStartBody(input: {
  request: string;
  chatId: string;
  requestTurn: string;
  folder?: string | null;
  projectId?: string | null;
}): Record<string, unknown> {
  return {
    objective: input.request,
    chat_thread_id: input.chatId,
    request_turn: input.requestTurn,
    ...(input.folder ? { workspace_root: input.folder } : {}),
    ...(input.projectId ? { project_id: input.projectId } : {}),
  };
}

/** The body of the press for a coding session (`POST /build/sessions`): the
 *  chat's folder when it has one (else a session in its own folder), the
 *  request as its first message, Local only carried (the daemon also reads
 *  the chat's own switch). */
export function codingStartBody(input: {
  request: string;
  chatId: string;
  requestTurn: string;
  folder?: string | null;
  localOnly?: boolean;
}): Record<string, unknown> {
  return {
    folder: input.folder || "",
    title: firstLine(input.request, 60),
    chat_thread_id: input.chatId,
    first_message: input.request,
    request_turn: input.requestTurn,
    ...(input.localOnly ? { local_only: true } : {}),
  };
}

/** A coding session's view, as the card reads it from
 *  `GET /build/sessions/{id}` (only what the card shows). */
export interface CodingCardView {
  title: string;
  folderName: string;
  running: boolean;
  /** How the card's turn ended, from the session's saved reply:
   *  "working" while it runs, "done" for a reply that finished, "unfinished"
   *  for one stopped, failed or cut short (its line carries `error` or
   *  `interrupted`), or not saved at all. */
  state: "working" | "done" | "unfinished";
  /** The turn the card's Stop and note go to while it works: the running
   *  turn when it is the card's own or carries it on (a restart's pass),
   *  else the card's turn. "" once it ended. */
  liveTurn: string;
}

/** The turns that carry the card's turn on: the turn itself, and every turn
 *  whose line says it resumed or continued one of them (`resumedFrom`,
 *  `continuedFrom`: a restart's pass, a "Continue from where it stopped"). */
function carriedTurns(msgs: unknown[], turn: string): Set<string> {
  const out = new Set<string>([turn]);
  for (const m of msgs) {
    if (!m || typeof m !== "object") continue;
    const x = m as Record<string, unknown>;
    const from = str(x.resumedFrom) || str(x.continuedFrom);
    const id = str(x.turnId);
    if (from && id && out.has(from)) out.add(id);
  }
  return out;
}

/** Read the card's state off a coding session's view. The turn's saved
 *  reply says how it ended (`interrupted` = stopped or cut short); a turn
 *  still running is "working". A turn carried on under a new turn id (a
 *  restart's pass) is read from the newest reply of that chain, and its
 *  Stop and note go to that running turn (`liveTurn`). A LATER reply of the
 *  session (`turn_id` outside the chain) is not the card's work: the card
 *  says how its own ended and takes no Stop or note (39-b review). Never
 *  throws. */
export function decodeCodingView(raw: unknown, turn: string | undefined): CodingCardView | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const running = r.running === true;
  const runningTurn = str(r.turn_id);
  const msgs = Array.isArray(r.messages) ? (r.messages as unknown[]) : [];
  const chain = turn ? carriedTurns(msgs, turn) : null;
  // Running with no turn named yet (it is starting) counts as the card's.
  const ours = running && (!chain || !runningTurn || chain.has(runningTurn));
  let state: CodingCardView["state"] = ours ? "working" : "unfinished";
  if (!ours) {
    const reply = [...msgs].reverse().find((m) => {
      if (!m || typeof m !== "object") return false;
      const x = m as Record<string, unknown>;
      return x.role === "assistant" && (!chain || chain.has(str(x.turnId)));
    }) as Record<string, unknown> | undefined;
    if (reply) state = reply.interrupted === true || !!reply.error ? "unfinished" : "done";
  }
  return {
    title: str(r.title),
    folderName: str(r.folder_name),
    running,
    state,
    liveTurn: ours ? runningTurn || turn || "" : "",
  };
}

/** The `reportKey` a coding card's reply comes home under
 *  (`start_here.coding_report`'s key). A Local only reply whose words stay
 *  home is keyed `coding-home:<turn>` instead, so the card never says it is
 *  below (39-b review). */
export function codingReportKey(turn: string): string {
  return `coding:${turn}`;
}

/** Every `reportKey` among a chat's lines (what has come home there). */
export function reportKeysOf(messages: readonly unknown[]): Set<string> {
  const out = new Set<string>();
  for (const m of messages) {
    if (!m || typeof m !== "object") continue;
    const k = str((m as Record<string, unknown>).reportKey);
    if (k) out.add(k);
  }
  return out;
}

/** Is a card line's result already in the chat below it? Only a coding
 *  card's report is looked for (an objective's headline never says
 *  "below"). False when it is not known. */
export function liveResultBelow(rawLive: unknown, keys: ReadonlySet<string>): boolean {
  const live = decodeLiveRun(rawLive);
  return !!live && live.kind === "coding" && !!live.turn && keys.has(codingReportKey(live.turn));
}

/** A coding card's headline once its reply ended. It says the reply is
 *  "below" ONLY when its report is in the chat (`resultBelow`); otherwise
 *  it points at Chat › Code, where the session keeps the reply. */
export function codingEndedWords(state: "done" | "unfinished", resultBelow: boolean): string {
  if (state === "done") return resultBelow ? LIVE_RUN_WORDS.codingDone : LIVE_RUN_WORDS.codingDoneElsewhere;
  return resultBelow ? LIVE_RUN_WORDS.codingUnfinished : LIVE_RUN_WORDS.codingUnfinishedElsewhere;
}
