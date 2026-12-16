/**
 * THE SESSION TAB's readings (v1.404.0; the user, beside a screenshot of
 * Claude Code's own session panel: "add a sessions rail to the coding
 * sessions, next to the other icons shown, and have it display when selected
 * information like the last attachment").
 *
 * Pure words and decoders over what the screen already holds (the session
 * view, its messages), plus the one new read: the programs the session
 * started in the background (`GET /build/sessions/{id}/programs`) and the
 * user's Stop for one (`POST …/programs/{pid}/stop`). Nothing here guesses:
 * a fact the daemon did not say is left out, never filled in.
 */

import { get, post } from "@/lib/api";
import { normalizeIso, timeAgo } from "@/lib/format";
import { openWayFor } from "@/lib/mediaLightbox";

/* ------------------------------------------------------ the last attachment */

/** One message's things that rode beside its words. */
export interface SentThings {
  /** Uploaded pictures and files (absolute paths in the uploads folder). */
  files: string[];
  /** Files picked with "@" in the session's folder. */
  picks: string[];
  /** The skill picked with "/", or "". */
  skill: string;
}

/** The newest message that carried anything, and when. */
export interface LastAttachment extends SentThings {
  /** When it was sent (the message's own stamp), or null. */
  at: string | null;
  /** Its first words (one line, cut), or "" for a message sent without words. */
  words: string;
}

/** The message fields this module reads (the chat page's own shape). */
export interface RailMessage {
  role: string;
  content?: string;
  at?: string;
  steer?: boolean;
  continuation?: boolean;
  attachmentPaths?: unknown;
  filePaths?: unknown;
  skill?: unknown;
}

const strings = (v: unknown): string[] =>
  Array.isArray(v) ? v.filter((x): x is string => typeof x === "string" && x.trim() !== "") : [];

/** What `m` carried, or null when no file rode it (or it is not the user's
 *  own message: a reply, a note sent while it worked, the app's own "carry
 *  on"). A "/" skill alone is not an attachment (review: "/review fix it"
 *  after an upload buried the upload); it is shown with the files it rode
 *  beside. */
export function sentThings(m: RailMessage): SentThings | null {
  if (m.role !== "user" || m.steer === true || m.continuation === true) return null;
  const files = strings(m.attachmentPaths);
  const picks = strings(m.filePaths);
  if (!files.length && !picks.length) return null;
  const skill = typeof m.skill === "string" ? m.skill.trim() : "";
  return { files, picks, skill };
}

/** The words shown for a message: its first line, cut at 120 characters. */
export const WORDS_CHARS = 120;

function firstWords(content: string | undefined): string {
  const line = (content ?? "").split(/\r?\n/).map((l) => l.trim()).find((l) => l) ?? "";
  return line.length > WORDS_CHARS ? `${line.slice(0, WORDS_CHARS - 1).trimEnd()}…` : line;
}

/** The NEWEST message that carried a picture, a file or an "@" file — the
 *  one being sent counts (it is the newest the user did). */
export function lastAttachment(messages: readonly RailMessage[]): LastAttachment | null {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const m = messages[i];
    const things = sentThings(m);
    if (!things) continue;
    return { ...things, at: typeof m.at === "string" && m.at ? m.at : null, words: firstWords(m.content) };
  }
  return null;
}

/** How many earlier uploads the tab lists under the last one. */
export const EARLIER_MAX = 10;

/** Uploaded files sent BEFORE the last attachment, newest first, each once
 *  (a file sent twice is listed at its newest), never one the last message
 *  carried. `total` counts them all. */
export function earlierAttachments(
  messages: readonly RailMessage[],
  max = EARLIER_MAX,
): { paths: string[]; total: number } {
  let i = messages.length - 1;
  // Skip down to (and past) the newest message that carried anything.
  for (; i >= 0; i -= 1) if (sentThings(messages[i])) break;
  const newest = i >= 0 ? new Set(sentThings(messages[i])?.files ?? []) : new Set<string>();
  const seen = new Set<string>(newest);
  const all: string[] = [];
  for (i -= 1; i >= 0; i -= 1) {
    for (const p of sentThings(messages[i])?.files ?? []) {
      if (seen.has(p)) continue;
      seen.add(p);
      all.push(p);
    }
  }
  return { paths: all.slice(0, Math.max(0, max)), total: all.length };
}

/** "cart.png" from a path (either slash). */
export function baseName(path: string): string {
  return path.split(/[\\/]/).filter(Boolean).pop() || path;
}

/** "Sent 5m ago" ("Sent just now" inside a minute) — or "" when the stamp
 *  is unknown. */
export function sentWhen(at: string | null, now: number = Date.now()): string {
  if (!at) return "";
  const t = new Date(normalizeIso(at)).getTime();
  if (Number.isNaN(t)) return "";
  if (now - t < 60_000) return "Sent just now";
  return `Sent ${timeAgo(at)}`;
}

/** The path an Open press hands POST /documents/open, or null: a file on this
 *  PC, never an .svg (it can carry script and its default app is often a
 *  browser — lib/mediaLightbox openWayFor's rule). The daemon still decides
 *  what it will open. */
export function openablePath(path: string): string | null {
  const way = openWayFor(path);
  return way?.kind === "file" ? way.path : null;
}

/* -------------------------------------------------------- where it works */

/** The branch line: "ij/fix-login-3a1c from main", with what became of it. */
export function branchWords(git: { branch: string; base: string; merged: boolean; mergedInto: string; removed: boolean } | null): string {
  if (!git) return "Works in the folder directly, on no branch of its own.";
  const from = git.base ? ` from ${git.base}` : "";
  if (git.removed) return `${git.branch}${from} (its folder was removed; the branch is kept)`;
  if (git.merged) return `${git.branch}${from} (merged${git.mergedInto ? ` into ${git.mergedInto}` : ""})`;
  return `${git.branch}${from}`;
}

/** "Follows CLAUDE.md and AGENTS.md" for the instruction files the newest
 *  reply read, or null when it read none (or no reply says). */
export function instructionWords(names: readonly string[]): string | null {
  if (!names.length) return null;
  const list = names.length === 1 ? names[0] : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
  return `Follows ${list}`;
}

/* --------------------------------------------------------- background */

/** One program the session started in the background (process_start). */
export interface SessionProgram {
  id: string;
  /** The command, masked and cut to one line by the daemon. */
  command: string;
  /** It, or something it started, still runs. */
  running: boolean;
  /** Its command ended but what it started still runs (`start /b …`). */
  leftRunning: boolean;
  /** The user (or the session) stopped it. */
  stopped: boolean;
  /** Its exit code once it ended by itself, else null. */
  exitCode: number | null;
  /** How long it ran (to now while it runs), in seconds. */
  ranS: number;
  /** 29-b: it runs in the session's sealed room, not on this PC. */
  room?: boolean;
}

const rec = (v: unknown): Record<string, unknown> | null =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
const secs = (v: unknown): number =>
  typeof v === "number" && Number.isFinite(v) && v >= 0 ? Math.floor(v) : 0;

export function decodeProgram(raw: unknown): SessionProgram | null {
  const r = rec(raw);
  const id = typeof r?.id === "string" ? r.id.trim().slice(0, 40) : "";
  if (!r || !id) return null;
  const running = r.running === true;
  const stopped = !running && r.stopped === true;
  return {
    id,
    command: typeof r.command === "string" ? r.command.slice(0, 400) : "",
    running,
    leftRunning: running && r.left_running === true,
    stopped,
    exitCode: !running && !stopped && typeof r.exit_code === "number" && Number.isInteger(r.exit_code) ? r.exit_code : null,
    ranS: secs(r.ran_s),
    ...(r.room === true ? { room: true } : {}),
  };
}

/** `GET /build/sessions/{id}/programs`: the list (junk rows dropped) and
 *  `others` — how many of the session's commands left a program running
 *  with no handle to it (`npm run dev &`). */
export interface SessionPrograms {
  programs: SessionProgram[];
  others: number;
  /** 29-b: what the session's sealed room holds (absent = not sealed). */
  room?: SessionRoom;
}

/** 29-b (R4.33): one port of the room's page door. */
export interface RoomDoor {
  port: number;
  /** Its address on this PC ("" = the door is not open). */
  address: string;
  /** A program in the room serves it now. */
  listening: boolean;
}

/** 29-b: what the Session tab lists of a sealed session's room. */
export interface SessionRoom {
  state: "ready" | "getting_ready" | "not_ready";
  why: string;
  image: string;
  /** The session's own copy of the folder (the only folder the room holds). */
  copy: string;
  /** The package folders its setup filled. */
  packages: string[];
  /** The room is up now. */
  running: boolean;
  door: RoomDoor[];
  /** The ports its page door leads to (none: the room has no page door). */
  ports: number[];
  /** 29-c: "bwrap" when bubblewrap makes the room (no image, no page door);
   *  29-d: "wsl" when it is Iron Jarvis's own small Linux on Windows. */
  kind: string;
}

function decodeRoom(raw: unknown): SessionRoom | null {
  const r = rec(raw);
  if (!r || r.on !== true) return null;
  const str = (v: unknown, n: number) => (typeof v === "string" ? v.slice(0, n) : "");
  const door = (Array.isArray(r.door) ? r.door : [])
    .map((d): RoomDoor | null => {
      const x = rec(d);
      const port = x?.port;
      if (typeof port !== "number" || !Number.isInteger(port) || port < 1 || port > 65535) return null;
      const address = str(x?.address, 200);
      // Only an address on this PC is ever shown as the door's.
      return { port, address: /^http:\/\/127\.0\.0\.1:\d{1,5}$/.test(address) ? address : "", listening: x?.listening === true };
    })
    .filter((d): d is RoomDoor => d !== null)
    .slice(0, 4);
  return {
    state: r.state === "ready" || r.state === "getting_ready" ? r.state : "not_ready",
    why: str(r.why, 400),
    image: str(r.image, 200),
    copy: str(r.copy, 1000),
    packages: (Array.isArray(r.packages) ? r.packages : []).map((x) => str(x, 200)).filter(Boolean).slice(0, 6),
    running: r.running === true,
    door,
    ports: (Array.isArray(r.ports) ? r.ports : [])
      .filter((p): p is number => typeof p === "number" && Number.isInteger(p) && p >= 1 && p <= 65535)
      .slice(0, 4),
    kind: r.kind === "bwrap" || r.kind === "wsl" ? r.kind : "",
  };
}

/** Review 1 of 29-b: a ready room with no page door says so (a dev server
 *  in it cannot be looked at); "" otherwise. */
export function noDoorWords(room: SessionRoom): string {
  if (room.state !== "ready" || room.ports.length > 0) return "";
  if (room.kind === "bwrap") {
    // 29-c: the daemon's harness/sealed_session.NO_DOOR_BWRAP, word for word.
    return "It has no page door: in a room bubblewrap makes, each command has a network of its own, so a page served in it cannot be seen here.";
  }
  if (room.kind === "wsl") {
    // 29-d: the daemon's sandbox/room_wsl.NO_DOOR, word for word.
    return "It has no page door: in Iron Jarvis's own small Linux each command has a network of its own, so a page served in it cannot be seen here.";
  }
  return "It has no page door: this folder's room names no port, so a page served in it cannot be seen here.";
}

/** The room's lines on the Session tab. */
export function roomHeadline(room: SessionRoom): string {
  if (room.state === "getting_ready") return "Sealed room: getting ready";
  if (room.state === "not_ready") return `Sealed room: not ready (${room.why || "not set up"})`;
  const named =
    room.image || (room.kind === "bwrap" ? "bubblewrap" : room.kind === "wsl" ? "Iron Jarvis's own small Linux" : "");
  return `Sealed room: ${room.running ? "running" : "ready"}${named ? ` (${named})` : ""}`;
}

export function roomHoldsWords(room: SessionRoom): string {
  if (room.kind === "bwrap") {
    // 29-c: no image: the PC's own programs and the main folder's packages, read-only.
    const pk = room.packages.length ? `, your main folder's ${room.packages.join(" and ")}` : "";
    return `It holds this session's copy of the folder, and shows this PC's system folders and programs${pk}, read-only. No network.`;
  }
  if (room.kind === "wsl") {
    // 29-d: the small Linux's own programs (a shell and git), never Windows' files or programs.
    return "It holds only this session's copy of the folder and the small Linux's own programs (a shell and git). No network, none of your other files, no Windows programs.";
  }
  const pk = room.packages.length ? `, its packages (${room.packages.join(", ")})` : "";
  return `It holds only this session's copy of the folder${pk}. No network, none of your other files.`;
}

export function doorWords(d: RoomDoor): string {
  if (!d.address) return `Port ${d.port}: its page door opens when the room runs.`;
  return d.listening
    ? `Port ${d.port} in the room is ${d.address} on this PC.`
    : `Port ${d.port} in the room is ${d.address} on this PC (nothing serves it yet).`;
}

export function decodePrograms(raw: unknown): SessionPrograms {
  const r = rec(raw);
  const list = r?.programs;
  const room = decodeRoom(r?.room);
  return {
    programs: Array.isArray(list) ? list.map(decodeProgram).filter((p): p is SessionProgram => p !== null) : [],
    others: secs(r?.others),
    ...(room ? { room } : {}),
  };
}

/** "12 s", "3 min", "1 h 5 min". */
export function durationWords(s: number): string {
  const v = Math.max(0, Math.floor(s));
  if (v < 60) return `${v} s`;
  const m = Math.floor(v / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  const rest = m % 60;
  return rest ? `${h} h ${rest} min` : `${h} h`;
}

/** A program's state in words: "Running · 3 min", "Stopped after 4 s",
 *  "Ended (exit 0) after 12 s". */
export function programWords(p: SessionProgram): string {
  if (p.room && p.running) return `Running in the sealed room · ${durationWords(p.ranS)}`;
  if (p.leftRunning) return `Its command ended; what it started still runs · ${durationWords(p.ranS)}`;
  if (p.running) return `Running · ${durationWords(p.ranS)}`;
  if (p.stopped) return `Stopped after ${durationWords(p.ranS)}`;
  return p.exitCode !== null
    ? `Ended (exit ${p.exitCode}) after ${durationWords(p.ranS)}`
    : `Ended after ${durationWords(p.ranS)}`;
}

export async function fetchPrograms(threadId: string): Promise<SessionPrograms> {
  return decodePrograms(await get<unknown>(`/build/sessions/${encodeURIComponent(threadId)}/programs`));
}

/** "2 commands left programs running. They are stopped when the session is
 *  archived or deleted, or when you quit Iron Jarvis." — or "" for none. Only
 *  windowless programs are counted: a window a command opened is spared. */
export function othersWords(n: number): string {
  if (n <= 0) return "";
  const head = n === 1 ? "1 command left a program running" : `${n} commands left programs running`;
  return `${head}. They are stopped when the session is archived or deleted, or when you quit Iron Jarvis.`;
}

/** The user's Stop: the program and everything it started. The daemon keeps
 *  it listed, as stopped. */
export async function stopProgram(threadId: string, programId: string): Promise<SessionProgram | null> {
  const res = await post<unknown>(
    `/build/sessions/${encodeURIComponent(threadId)}/programs/${encodeURIComponent(programId)}/stop`,
    {},
  );
  return decodeProgram(rec(res)?.program);
}

/** How often the tab reads the programs again while one runs or the
 *  session works (and only while the tab and the window are shown). */
export const PROGRAMS_POLL_MS = 5_000;

/** How often the changed-files count is read again while a reply works. */
export const CHANGES_POLL_MS = 15_000;

/** The Local only line (the chat's own promise, LOCAL_ONLY_TITLE_ON, said of
 *  a session: a cloud model may still be used once, after asking). */
export const LOCAL_ONLY_LINE = "Local only: nothing in this session leaves this PC without asking you.";

/** Helper agents counted as working now. */
export function helpersWorking(helpers: readonly { state: string }[]): number {
  return helpers.filter((h) => h.state === "starting" || h.state === "queued" || h.state === "running" || h.state === "waiting").length;
}

/* ------------------------------------------- the instructions (v1.426.0, E1) */

/**
 * WHAT IRON JARVIS TELLS THE MODEL (v1.426.0, Wave 6, E1 of the 2026-11-01
 * audit: "the harness's own instructions are invisible; an invalid folder
 * setup is ignored silently"). Both chat lanes put `route.harness = {family,
 * dialect, fingerprint, layers, nudged[, note][, mode]}` on every coding
 * reply (v1.366.0) and the reply line keeps the route whole; this reads it.
 * `note` is the daemon's own sentence when the folder's own instruction files
 * (`.ironjarvis/harness`) were NOT used, and why.
 */
export interface ReplyInstructions {
  /** The model family the turn read off its model ("claude", "gpt", "glm"…). */
  family: string;
  /** Whose tool names and words the model was shown ("claude", "gpt"…). */
  dialect: string;
  /** What the instructions were built from, in order ("default",
   *  "family:<dialect>", "project", "library"). */
  layers: string[];
  /** The folder's own files were not used: the daemon's sentence, or "". */
  note: string;
  /** The reply was a planning turn (read-only tools). */
  plan: boolean;
}

/** The dialect table's own names (`harness/dialects.DIALECTS[id].label` —
 *  tests/test_build_harness_view_v14260 holds the two equal). */
export const HARNESS_DIALECT_LABELS: Record<string, string> = {
  claude: "Claude Code",
  gpt: "Codex",
  qwen: "Qwen Code",
  generic: "Iron Jarvis",
};

/** A model family in words (`harness/dialects.family_for`). "generic" (a
 *  model of no known family) says nothing. */
const FAMILY_WORDS: Record<string, string> = {
  claude: "Claude",
  gpt: "GPT",
  glm: "GLM",
  qwen: "Qwen",
  deepseek: "DeepSeek",
};

const NOTE_CHARS = 600;

/** A reply route's instructions, or null (not a coding reply, or a line an
 *  older Iron Jarvis wrote). Only the keys the daemon sends; a junk value is
 *  dropped, never shown. */
export function decodeReplyInstructions(route: unknown): ReplyInstructions | null {
  const h = rec(rec(route)?.harness);
  const dialect = typeof h?.dialect === "string" ? h.dialect.trim().slice(0, 40) : "";
  if (!h || !dialect) return null;
  const layers = Array.isArray(h.layers)
    ? h.layers.filter((x): x is string => typeof x === "string" && x.trim() !== "").map((x) => x.slice(0, 60))
    : [];
  return {
    family: typeof h.family === "string" ? h.family.trim().slice(0, 40) : "",
    dialect,
    layers,
    note: typeof h.note === "string" ? h.note.trim().slice(0, NOTE_CHARS) : "",
    plan: h.mode === "plan",
  };
}

/** The NEWEST reply's instructions (the newest coding reply that says). */
export function newestInstructions(
  messages: readonly { role: string; route?: unknown }[],
): ReplyInstructions | null {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const m = messages[i];
    if (m.role !== "assistant") continue;
    const got = decodeReplyInstructions(m.route);
    if (got) return got;
  }
  return null;
}

/** "Instructions written for Claude models" — the model family the
 *  instructions were written for (v1.450.0, ease item 73: it said "Claude
 *  Code's tool names, for a Claude model", an engine-room reading). With no
 *  known family, the tool whose words they follow ("Instructions written the
 *  way Qwen Code writes them"); Iron Jarvis's own words are its own. */
export function instructionToolWords(h: ReplyInstructions): string {
  const label = HARNESS_DIALECT_LABELS[h.dialect];
  const family = FAMILY_WORDS[h.family];
  if (family) return `Instructions written for ${family} models`;
  if (label === "Iron Jarvis") return "Iron Jarvis's own instructions";
  if (label) return `Instructions written the way ${label} writes them`;
  return "";
}

/** What the instructions were built from, in words: "Iron Jarvis's
 *  defaults, Claude Code's tool words, this folder's own instructions,
 *  lessons kept for this folder". An unknown part is left out. */
export function instructionLayerWords(layers: readonly string[]): string {
  const words: string[] = [];
  for (const layer of layers) {
    if (layer === "default") words.push("Iron Jarvis's defaults");
    else if (layer.startsWith("family:")) {
      const label = HARNESS_DIALECT_LABELS[layer.slice("family:".length)];
      if (label) words.push(label === "Iron Jarvis" ? "Iron Jarvis's own tool words" : `${label}'s tool words`);
    } else if (layer === "project") words.push("this folder's own instructions");
    else if (layer === "library") words.push("lessons kept for this folder");
  }
  return words.join(", ");
}

/** `GET /build/sessions/{id}/harness`: the instructions Iron Jarvis gives
 *  this session's model NOW, put together as a turn does (read-only, never
 *  stored, masked and cut by the daemon). */
export interface SessionInstructions {
  text: string;
  /** The daemon cut the text at its limit. */
  cut: boolean;
  /** The folder's own files were not used: the daemon's sentence, or "". */
  note: string;
  layers: string[];
  /** Instruction files of the folder the text refers to (AGENTS.md …). */
  ruleFiles: string[];
  plan: boolean;
  /** The daemon could not put them together: its sentence, or "". */
  error: string;
  /** v1.513.0 (second review S3): "This folder turned the finish check
   *  off." when the folder's own finish.toml did, else "". */
  finishOff: string;
}

/** The longest text the view keeps (the daemon cuts at 80,000). */
const INSTRUCTIONS_CHARS = 120_000;

export function decodeSessionInstructions(raw: unknown): SessionInstructions {
  const r = rec(raw) ?? {};
  const strings = (v: unknown) =>
    Array.isArray(v) ? v.filter((x): x is string => typeof x === "string" && x.trim() !== "").slice(0, 20) : [];
  return {
    text: typeof r.text === "string" ? r.text.slice(0, INSTRUCTIONS_CHARS) : "",
    cut: r.cut === true,
    note: typeof r.note === "string" ? r.note.trim().slice(0, NOTE_CHARS) : "",
    layers: strings(r.layers),
    ruleFiles: strings(r.rule_files),
    plan: r.mode === "plan",
    error: typeof r.error === "string" ? r.error.trim().slice(0, NOTE_CHARS) : "",
    finishOff: typeof r.finish_off === "string" ? r.finish_off.trim().slice(0, NOTE_CHARS) : "",
  };
}

export async function fetchSessionInstructions(threadId: string): Promise<SessionInstructions> {
  return decodeSessionInstructions(await get<unknown>(`/build/sessions/${encodeURIComponent(threadId)}/harness`));
}
