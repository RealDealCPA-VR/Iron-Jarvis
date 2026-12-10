/**
 * Next leaps 41-c: "Send this chat to my desk". The words and the shapes, in
 * one place; pure helpers only (no fetches: many tests mock lib/api).
 *
 * The daemon side:
 *   GET  /peers/{name}/hand-over?thread_id=   what would go (the card)
 *   POST /peers/{name}/hand-over {thread_id}   send it (agents/hand_over.send_chat)
 * A chat's lines carry:
 *   handedTo   {peer, id, state, at?, backAt?}  on the chat that was sent
 *   handedFrom {peer, id, at?, note?}            on each line of the chat that
 *                                                arrived from another computer
 */

/** The switch on the OTHER computer's card that lets this one hand it a chat
 *  (peers/allows.HAND_OVER). */
export const HAND_OVER_SWITCH = "may_hand_over";

/** The words a handed line opens with when it goes to the model: the
 *  daemon fences what follows as data (agents/chat_delivery.HANDED_LINE_PREFIX).
 *  Both roles: the person there is not the person here. */
export const HANDED_LINE_PREFIX = "[Handed over from ";

export type HandedState = "working" | "back" | "failed";

export interface HandedTo {
  peer: string;
  id: string;
  state: HandedState;
  at?: string;
  backAt?: string;
}

export interface HandedFrom {
  peer: string;
  id: string;
  at?: string;
  /** The arrival line (or a "left out" note), Iron Jarvis's words here. */
  note?: boolean;
}

export interface HandOverFile {
  name: string;
  size: number;
}

/** GET /peers/{name}/hand-over: the card's facts (never a path, never the
 *  chat's words). */
export interface HandOverView {
  peer: string;
  title: string;
  messages: number;
  sentMessages: number;
  leftOut: number;
  files: HandOverFile[];
  totalBytes: number;
  outside: number;
  folderName: string;
  localOnly: boolean;
  /** Words: why it may not go ("" when it may). */
  refusal: string;
  plainHttp: string;
  /** 41-d: a coding session's work (its branch, commits, uncommitted
   *  changes, whether a hand-off note goes); null for a chat. */
  code: HandOverCode | null;
}

/** H-11: one uncommitted change that travels, by its path in the repository;
 *  `how` marks a file never committed ("new") or deleted ("deleted"). */
export interface CodeFile {
  path: string;
  how: "" | "new" | "deleted";
}

/** 41-d: what of a Chat › Code session goes (never its words). H-11: the
 *  uncommitted changes by name, read on this PC's own page only. */
export interface HandOverCode {
  branch: string;
  commits: number;
  changes: number;
  handoff: boolean;
  /** A session of an outside coding tool (Build › Code): where it carries
   *  on there, and why (the daemon's words; "" for Iron Jarvis's own). */
  toolNote: string;
  /** Files git keeps through a filter: which travel as large file storage's
   *  stand-ins, which as git stores them (the daemon's words; "" for none). */
  filterNote: string;
  /** A session in a subfolder of a bigger repository: the whole repository's
   *  committed files go, not only that folder (the daemon's words; "" when
   *  the session works at the repository's top). */
  repoNote: string;
  /** H-11: the files the patch carries (the daemon's own list, the one its
   *  count and Send come from), at most 500; `more` counts the rest. */
  files: CodeFile[];
  more: number;
  /** H-11: repositories inside the folder (submodules), which stay here, by
   *  name (the daemon's words; "" for none). */
  submoduleNote: string;
  /** H-11: the mark of what this card names; Send sends only that. */
  seen: string;
}

// --------------------------------------------------------------------------- //
// words (VOCABULARY.md: "Send to", "handed over")
// --------------------------------------------------------------------------- //

export function sendToLabel(name: string): string {
  return `Send to ${name}`;
}

export function cardTitle(name: string): string {
  return `Send this chat to ${name}`;
}

export const SEND = "Send";
export const CANCEL = "Cancel";
export const SENDING = "Sending…";
export const READING = "Reading what would go…";
export const NOT_READ = "Iron Jarvis could not read this chat just now. Nothing was sent.";
export const NOT_SAVED = "This chat is not saved yet. It saves after its first reply; then it can be sent.";
export const CARRIES_ON =
  "It carries on there by itself, as a new chat in a new folder. The result and its files come back into this chat.";
export const LOCAL_ONLY_LINE = "This chat is Local only: it stays on computers on your own network.";

export function hint(name: string): string {
  return `Hand this chat over to ${name}`;
}

// 41-d: a coding session (Chat › Code's ⋯ menu).
export function codeCardTitle(name: string): string {
  return `Send this coding session to ${name}`;
}

export function codeHint(name: string): string {
  return `Hand this coding session over to ${name}, with its branch and your uncommitted changes`;
}

export const CODE_CARRIES_ON =
  "It carries on there by itself, as a coding session on its own branch with your uncommitted changes in place. The result comes back into this session.";

/** "The branch main with 3 commits, and 4 uncommitted changes." */
export function codeLine(c: HandOverCode): string {
  const on = c.branch ? `The branch ${c.branch}` : "The branch";
  let s = `${on} with ${c.commits} commit${c.commits === 1 ? "" : "s"}`;
  s += c.changes > 0 ? `, and ${c.changes} uncommitted change${c.changes === 1 ? "" : "s"}.` : ", and no uncommitted changes.";
  return s;
}

export const CODE_HANDOFF_LINE = "A note of what was done so far, written from Iron Jarvis's own record.";

/** H-11 (the owner: "Yes, name them"): the card names the uncommitted
 *  changes, the first this many, then "and N more" and "Show all". */
export const CARD_NAMES = 8;
export const SHOW_ALL = "Show all";
export const SHOW_FEWER = "Show fewer";
export const NEW_MARK = "new";
export const DELETED_MARK = "deleted";
/** A path longer than this is shortened in the middle (its whole path stays
 *  in the line's title). */
export const PATH_CHARS = 48;

export function moreLine(n: number): string {
  return `and ${n} more`;
}

/** `path` whole when it fits, else its start and its end with "…" between,
 *  the file's own name kept whole where it can be. */
export function shortPath(path: string, limit: number = PATH_CHARS): string {
  const text = path.split(/\s+/).filter(Boolean).join(" ");
  if (text.length <= limit) return text;
  const keep = Math.max(1, limit - 1);
  const base = text.slice(text.lastIndexOf("/") + 1);
  const tail = Math.max(Math.floor(keep / 2), Math.min(base.length, keep - 8));
  const head = Math.max(1, keep - tail);
  return `${text.slice(0, head)}…${text.slice(text.length - tail)}`;
}

export function codeSizeLine(totalBytes: number): string {
  return `${mb(totalBytes)} in all.`;
}

export function mb(size: number): string {
  const n = size / (1024 * 1024);
  if (n < 0.1) return "under 0.1 MB";
  return n < 10 ? `${n.toFixed(1)} MB` : `${Math.round(n)} MB`;
}

export function messagesLine(v: HandOverView): string {
  const n = v.sentMessages;
  let s = `${n} message${n === 1 ? "" : "s"}`;
  if (v.leftOut > 0) s += ` (the first and the newest; ${v.leftOut} older left out to fit)`;
  return s;
}

export function filesLine(v: HandOverView): string {
  const n = v.files.length;
  if (n === 0) return "No files.";
  return `${n} file${n === 1 ? "" : "s"}, ${mb(v.totalBytes)} in all${v.folderName ? `, from the folder ${v.folderName}` : ""}:`;
}

export function outsideLine(n: number): string {
  if (n <= 0) return "";
  return `${n} file${n === 1 ? "" : "s"} this chat used outside its folder stay${n === 1 ? "s" : ""} here.`;
}

function clock(iso: string | undefined): string {
  if (!iso) return "";
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "";
  return new Date(t).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
}

/** "Sent to desk at 3:12 pm, back at 4:05 pm." — the sent chat's line. */
export function handedToWords(h: HandedTo, fmt: (iso: string | undefined) => string = clock): string {
  const at = fmt(h.at);
  let s = `Sent to ${h.peer}${at ? ` at ${at}` : ""}`;
  if (h.state === "back") {
    const back = fmt(h.backAt);
    s += back ? `, back at ${back}.` : ", and the result came back.";
  } else if (h.state === "failed") {
    // The daemon's note_unheard: no answer came within the asking side's
    // limit. The chat can be sent again; a late answer turns this to back.
    s += `. No result has come back from ${h.peer}.`;
  } else {
    s += `. Working on ${h.peer}; the result comes back here.`;
  }
  return s;
}

/** The yes press of the question below. */
export const SEND_HERE = "Send here";

/** The question a press asks before it starts a reply HERE while the chat is
 *  working on another computer (the plan's risk: the chat would split). */
export function splitAskWords(peer: string): string {
  return `This chat is working on ${peer}. Send this here anyway? The result from ${peer} still comes back here.`;
}

/** The hand-over this chat is still working on elsewhere, if any: the newest
 *  `handedTo` line whose state is "working" and whose question was not
 *  already answered "Send here" (`answered`: hand-over ids). A line that is
 *  back, or says no result came, asks nothing. */
export function workingHandOver(
  lines: readonly { role?: string; handedTo?: unknown }[],
  answered: ReadonlySet<string> = new Set(),
): HandedTo | null {
  for (let i = lines.length - 1; i >= 0; i--) {
    const m = lines[i];
    if (m?.role !== "assistant") continue;
    const h = decodeHandedTo(m.handedTo);
    if (h && h.state === "working" && !answered.has(h.id)) return h;
  }
  return null;
}

/** The small label over a line that arrived from another computer. */
export function handedFromLabel(h: HandedFrom): string {
  return `From ${h.peer}`;
}

/** What a handed line says to the model: labelled, so the person there is
 *  never read as the person here (the daemon fences the rest). */
export function handedRequestContent(h: HandedFrom, content: string): string {
  return `${HANDED_LINE_PREFIX}${h.peer}: said on that computer, not by the person here]\n${content}`;
}

// --------------------------------------------------------------------------- //
// shapes
// --------------------------------------------------------------------------- //

const ID_RX = /^[A-Za-z0-9_-]{1,80}$/;

function str(raw: unknown): string {
  return typeof raw === "string" ? raw : "";
}

export function decodeHandedTo(raw: unknown): HandedTo | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const peer = str(r.peer).trim();
  const id = str(r.id);
  const state = r.state;
  if (!peer || !ID_RX.test(id) || (state !== "working" && state !== "back" && state !== "failed")) return null;
  const out: HandedTo = { peer, id, state };
  if (str(r.at)) out.at = str(r.at);
  if (str(r.backAt)) out.backAt = str(r.backAt);
  return out;
}

export function decodeHandedFrom(raw: unknown): HandedFrom | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const peer = str(r.peer).trim();
  const id = str(r.id);
  if (!peer || !ID_RX.test(id)) return null;
  const out: HandedFrom = { peer, id };
  if (str(r.at)) out.at = str(r.at);
  if (r.note === true) out.note = true;
  return out;
}

export function decodeView(raw: unknown, peer: string): HandOverView | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? v : 0);
  const files = Array.isArray(r.files)
    ? r.files
        .map((f) => {
          const o = (f && typeof f === "object" ? f : {}) as Record<string, unknown>;
          return { name: str(o.name), size: num(o.size) };
        })
        .filter((f) => f.name)
    : [];
  return {
    peer: str(r.peer) || peer,
    title: str(r.title),
    messages: num(r.messages),
    sentMessages: num(r.sent_messages),
    leftOut: num(r.left_out),
    files,
    totalBytes: num(r.total_bytes),
    outside: num(r.outside),
    folderName: str(r.folder_name),
    localOnly: r.local_only === true,
    refusal: str(r.refusal),
    plainHttp: str(r.plain_http),
    code: decodeCode(r.code),
  };
}

function decodeCode(raw: unknown): HandOverCode | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? Math.floor(v) : 0);
  return {
    branch: str(r.branch),
    commits: num(r.commits),
    changes: num(r.changes),
    handoff: r.handoff === true,
    toolNote: str(r.tool_note),
    filterNote: str(r.filter_note),
    repoNote: str(r.repo_note),
    files: Array.isArray(r.files)
      ? r.files
          .map((f) => {
            const o = (f && typeof f === "object" ? f : {}) as Record<string, unknown>;
            const how = o.how === "new" || o.how === "deleted" ? o.how : "";
            return { path: str(o.path), how } as CodeFile;
          })
          .filter((f) => f.path)
      : [],
    more: num(r.more),
    submoduleNote: str(r.submodule_note),
    seen: str(r.seen).slice(0, 64),
  };
}

/** H-11: the names a chat's ask card shows on this PC (`GET /peers/asks/
 *  {id}/names`, a path the phone's door refuses). */
export interface AskNames {
  files: CodeFile[];
  more: number;
  submoduleNote: string;
}

/** The chat's tool whose ask card names a coding session's files. */
export const SEND_TO_COMPUTER_TOOL = "send_to_computer";

/** H-16: the chat's ask card whose names are no longer kept on this PC (a
 *  newer card pushed them out, or Iron Jarvis restarted): its Send is refused
 *  by the daemon too (the mark goes with the names: Allow once sends
 *  nothing), so the card says so instead of a list it can no longer show. */
export const NAMES_GONE =
  "This card's list of changes is no longer kept on this PC, so allowing it sends nothing. Ask again for a new card that names them.";

export function askNamesPath(askId: string): string {
  return `/peers/asks/${encodeURIComponent(askId)}/names`;
}

export function decodeAskNames(raw: unknown): AskNames | null {
  const c = decodeCode(raw);
  if (!c || (c.files.length === 0 && !c.submoduleNote)) return null;
  return { files: c.files, more: c.more, submoduleNote: c.submoduleNote };
}

export function handOverPath(name: string): string {
  return `/peers/${encodeURIComponent(name)}/hand-over`;
}

/** The paired computers whose own card lets THIS one hand them a chat (their
 *  last answer; each checks its own switch again at its door). */
export function computersThatTakeChats<P extends { name: string; theyAllow: { known: boolean; allows: string[]; older: boolean } }>(
  peers: readonly P[],
): P[] {
  return peers.filter((p) => p.theyAllow.known && !p.theyAllow.older && p.theyAllow.allows.includes(HAND_OVER_SWITCH));
}
