/**
 * THE SEALED ROOM (next leaps 29-a, master plan R3.9): where a night task's
 * commands run on a PC with Docker or Podman — a room that holds only the
 * task's own copy of the folder, with no network. The daemon's
 * sandbox/room.py, harness/night_room.py and routes/night_room.py.
 *
 * Read in three places: Settings › Agents & automation › Night shift (how it
 * stands, and the folders set up), the Tonight list (ONE card per folder that
 * has not answered yet) and a night task's row (the sealed sentence, and the
 * changed files that run by themselves). Only "sealed room" on screen
 * (VOCABULARY.md).
 *
 * 29-b (R4.33): ANY Chat › Code session the user chooses — its own "Sealed
 * room" switch (the session's menu and the start box), the "Sealed" mark, and
 * the room's page door (a dev server in the room seen in the Browser pane).
 * The daemon's harness/sealed_session.py and routes/build_sealed.py.
 */

import { ApiError, get, post } from "@/lib/api";

export interface RoomAsk {
  folder: string;
  image: string;
  /** Where the image is downloaded from ("Docker Hub", "ghcr.io"). */
  source: string;
  /** The folder's install step ("" = none). */
  prepare: string;
  depPaths: string[];
  /** "Docker" or "Podman". */
  engine: string;
  /** 29-b: the ports of the room's page door (a dev server's), first guessed
   *  from the folder's files; kept with the yes. */
  ports?: number[];
}

export interface RoomFolder {
  folder: string;
  answer: "yes" | "no" | "";
  image: string;
  prepare: string;
  depPaths: string[];
  /** 29-c (review): where bubblewrap makes the room, why it cannot hold this
   *  folder (inside /opt, /usr, ...: its night tasks run as before); "" otherwise. */
  why?: string;
}

export interface RoomStatus {
  /** null = not asked (nothing queued, or the setting is off). */
  ready: boolean | null;
  engine: string;
  reason: string;
  on: boolean;
  /** 29-c: "bwrap" when bubblewrap makes the room (Linux, no Docker or
   *  Podman); 29-d: "wsl" when it is Iron Jarvis's own small Linux (Windows,
   *  no Docker or Podman); "" otherwise. */
  kind?: string;
  /** 29-c: the daemon's words beside a room bubblewrap makes (what it is,
   *  and that it is weaker); "" otherwise. */
  note?: string;
}

/** 29-d: the setup of Iron Jarvis's own small Linux (Windows only; absent
 *  elsewhere). */
export interface RoomSetup {
  /** Windows' own Linux layer is on and the room is not ready: offer the setup. */
  offer: boolean;
  /** Windows' own Linux layer is off: say so and open Microsoft's page. */
  layerOff: boolean;
  /** Microsoft's page about turning the layer on (only ever learn.microsoft.com). */
  page: string;
  /** The card's words: what is downloaded and from where (D-29.3). */
  card: string;
  state: "idle" | "running" | "done" | "failed";
  /** The running step's words. */
  step: string;
  /** The last setup's answer (why it failed, or what it found). */
  words: string;
}

export interface RoomView extends RoomStatus {
  folders: RoomFolder[];
  setup?: RoomSetup | null;
  /** 29-f: the fence (Windows only; absent elsewhere). */
  fence?: FenceView | null;
}

/** 29-f (R5.23): one folder whose own check was tried fenced. */
export interface FenceFolder {
  folder: string;
  fenced: boolean;
  /** The daemon's words: "Fenced: …" or "Not fenced: …". */
  line: string;
}

/** 29-f: the fence for night tasks the sealed room cannot hold (Windows). */
export interface FenceView {
  ready: boolean;
  /** The daemon's line: when the fence is used, or why it does not work here. */
  line: string;
  on: boolean;
  folders: FenceFolder[];
}

export interface RoomPart extends RoomStatus {
  asks: RoomAsk[];
}

function rec(v: unknown): Record<string, unknown> | null {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

function str(v: unknown, max = 2000): string {
  return typeof v === "string" ? v.slice(0, max) : "";
}

function strs(v: unknown): string[] {
  return (Array.isArray(v) ? v : []).map((x) => str(x, 200)).filter(Boolean).slice(0, 6);
}

/** 29-b: a door's ports (whole numbers 1–65535, at most 4, no repeats). */
export function ports(v: unknown): number[] {
  const out: number[] = [];
  for (const x of Array.isArray(v) ? v : []) {
    if (typeof x === "number" && Number.isInteger(x) && x > 0 && x < 65536 && !out.includes(x)) out.push(x);
    if (out.length >= 4) break;
  }
  return out;
}

function decodeStatus(r: Record<string, unknown> | null): RoomStatus {
  return {
    ready: r?.ready === true ? true : r?.ready === false ? false : null,
    engine: str(r?.engine, 40),
    reason: str(r?.reason, 400),
    on: r?.on !== false,
    kind: r?.kind === "bwrap" || r?.kind === "wsl" ? r.kind : "",
    note: str(r?.note, 400),
  };
}

export function decodeRoomPart(raw: unknown): RoomPart {
  const r = rec(raw);
  const asks = (Array.isArray(r?.asks) ? (r?.asks as unknown[]) : [])
    .map((a): RoomAsk | null => {
      const x = rec(a);
      const folder = str(x?.folder, 1000);
      const image = str(x?.image, 200);
      if (!folder || !image) return null;
      return decodeAsk(x);
    })
    .filter((a): a is RoomAsk => a !== null);
  return { ...decodeStatus(r), asks };
}

/** One folder's card (the Tonight list's, and 29-b's refusal `card`). */
export function decodeAsk(raw: unknown): RoomAsk | null {
  const x = rec(raw);
  const folder = str(x?.folder, 1000);
  const image = str(x?.image, 200);
  if (!folder || !image) return null;
  return { folder, image, source: str(x?.source, 200) || "Docker Hub", prepare: str(x?.prepare, 500),
           depPaths: strs(x?.dep_paths), engine: str(x?.engine, 40), ports: ports(x?.ports) };
}

export function decodeRoomView(raw: unknown): RoomView {
  const r = rec(raw);
  const folders = (Array.isArray(r?.folders) ? (r?.folders as unknown[]) : [])
    .map((f): RoomFolder | null => {
      const x = rec(f);
      const folder = str(x?.folder, 1000);
      if (!folder) return null;
      const answer = x?.answer === "yes" || x?.answer === "no" ? x.answer : "";
      return { folder, answer, image: str(x?.image, 200), prepare: str(x?.prepare, 500), depPaths: strs(x?.dep_paths),
               why: str(x?.why, 400) };
    })
    .filter((f): f is RoomFolder => f !== null);
  return { ...decodeStatus(r), folders, setup: decodeSetup(r?.setup), fence: decodeFence(r?.fence) };
}

/** 29-f: the fence's part of the view; null when absent (not Windows, or an
 *  older Iron Jarvis). */
export function decodeFence(raw: unknown): FenceView | null {
  const x = rec(raw);
  if (!x) return null;
  const folders = (Array.isArray(x.folders) ? (x.folders as unknown[]) : [])
    .map((f): FenceFolder | null => {
      const y = rec(f);
      const folder = str(y?.folder, 1000);
      const line = str(y?.line, 600);
      if (!folder || !line) return null;
      return { folder, fenced: y?.fenced === true, line };
    })
    .filter((f): f is FenceFolder => f !== null)
    .slice(0, 50);
  return { ready: x.ready === true, line: str(x.line, 600), on: x.on !== false, folders };
}

/** 29-d: Microsoft's own page only (the app never changes Windows features itself). */
const MICROSOFT_PAGE = /^https:\/\/learn\.microsoft\.com\/[A-Za-z0-9/_.#-]*$/;

export function decodeSetup(raw: unknown): RoomSetup | null {
  const x = rec(raw);
  if (!x) return null;
  const state = x.state === "running" || x.state === "done" || x.state === "failed" ? x.state : "idle";
  const page = str(x.page, 300);
  return {
    offer: x.offer === true,
    layerOff: x.layer_off === true,
    page: MICROSOFT_PAGE.test(page) ? page : "",
    card: str(x.card, 1500),
    state,
    step: str(x.step, 200),
    words: str(x.words, 600),
  };
}

/** 29-d: Settings' press, after the card's yes (the daemon refuses without it). */
export async function startRoomSetup(): Promise<RoomView> {
  return decodeRoomView(await post<unknown>("/build/night/room/setup", { confirm: true }));
}

export async function fetchRoom(): Promise<RoomView> {
  return decodeRoomView(await get<unknown>("/build/night/room"));
}

/** The folder's answer: "yes" keeps EXACTLY what the card showed. */
export async function answerRoom(folder: string, answer: "yes" | "no" | "forget", ask?: RoomAsk): Promise<RoomView> {
  const body: Record<string, unknown> = { folder, answer };
  if (answer === "yes" && ask) {
    body.image = ask.image;
    body.prepare = ask.prepare;
    body.dep_paths = ask.depPaths;
    if (ask.ports?.length) body.ports = ask.ports;
  }
  return decodeRoomView(await post<unknown>("/build/night/room", body));
}

// ------------------------------------------------------------------ words

/** The one name (VOCABULARY.md). */
export const ROOM_NAME = "Sealed room";

/** 29-d: the setup's words on screen. */
export const SETUP_PRESS = "Set up the sealed room";
export const SETUP_YES = "Download and set up";
export const SETUP_NOT_NOW = "Not now";
export const LAYER_OFF_WORDS =
  "The sealed room needs Windows' own Linux layer, which is off on this PC. Iron Jarvis never turns Windows features on itself; Microsoft's page shows how.";
export const LAYER_OFF_PAGE = "Open Microsoft's page";
export function setupStepWords(s: Pick<RoomSetup, "step">): string {
  return `Setting up the sealed room: ${s.step || "starting"}…`;
}

/** Imageless rooms (29-c bubblewrap, 29-d the small Linux): nothing is
 *  downloaded per folder, so there is no folder card. */
export function imageless(kind: string | undefined): boolean {
  return kind === "bwrap" || kind === "wsl";
}

/** Settings' line: how the room stands on this PC. */
export function roomStatusLine(s: Pick<RoomStatus, "ready" | "engine" | "on">): string {
  if (!s.on) return "Sealed room: turned off. Night tasks run as before.";
  if (s.ready) return `Sealed room: ready (${s.engine || "Docker"})`;
  return "Sealed room: not available on this PC: night tasks run as before.";
}

/** The Tonight card's sentence for a folder with no answer yet. */
export function askWords(ask: RoomAsk, folderName: string): string {
  const step = ask.prepare
    ? `, then runs its install step (${ask.prepare}) once before each task. This step uses the internet; the task itself has none`
    : ". The task itself has no internet";
  return (
    `Night tasks in ${folderName} can run their commands in a sealed room that holds only their own copy of the ` +
    `folder, with none of your other files and no network. Setting it up downloads ${ask.image} from ` +
    `${ask.source} when it is not on this PC${step}.`
  );
}

/** The card's one honest warning (the plan's Risk: the install step holds a
 *  copy of the code with the internet on, so a package that is already
 *  harmful could send it out — the card says so in those words). */
export const ASK_RISK =
  "The install step runs this project's own install scripts with the internet on, before any model has written a line. " +
  "It holds a copy of this folder's code, so a harmful package could send that code out.";

export const SET_UP_WORDS = "Set it up";
export const NOT_HERE_WORDS = "Not for this folder";
export const FORGET_WORDS = "Ask again";
/** 29-c (review): where bubblewrap makes the room nothing is ever asked, so a
 *  folder's "no" is taken back by this press (the daemon forgets the answer). */
export const USE_ROOM_WORDS = "Use the sealed room";

/** Settings' words for one folder's answer; 29-c: where bubblewrap makes the
 *  room (`bwrap`), a yes uses no image. */
export function folderAnswerWords(f: Pick<RoomFolder, "answer" | "image" | "why">, bwrap: boolean): string {
  // 29-c (review): a folder bubblewrap's room cannot hold runs as before, whatever its answer.
  if (bwrap && f.why) return `night tasks here run without the sealed room: ${f.why}`;
  if (f.answer === "yes") return bwrap ? "uses the sealed room" : `set up (${f.image})`;
  return "night tasks here run without the sealed room";
}

/** The folder row's press, or "" for none: "Ask again" brings a folder's card
 *  back; where bubblewrap makes the room there is no card, so a "no" is taken
 *  back and a yes has nothing to take back. */
export function folderPressWords(f: Pick<RoomFolder, "answer" | "why">, bwrap: boolean): string {
  if (!bwrap) return FORGET_WORDS;
  if (f.why) return ""; // 29-c (review): nothing a press could change
  return f.answer === "yes" ? "" : USE_ROOM_WORDS;
}
/** 29-b: a session's card's quiet press (nothing is saved for the folder). */
export const NOT_NOW_WORDS = "Not now";

// ------------------------------------------------------- 29-b: one session

/** The mark on a sealed session (its header and its row in the list). */
export const SEALED_MARK = "Sealed";
export const SEALED_MARK_TITLE =
  "Sealed room: this session's commands and programs run in a box with its own copy of the folder and no network";

export type SealedState = "ready" | "getting_ready" | "not_ready";

/** A session's `sealed` (null = not sealed). */
export interface SessionSealed {
  held: boolean;
  state: SealedState;
  /** Why it is not ready (state not_ready), in words. */
  why: string;
  image: string;
  ports: number[];
}

export function decodeSessionSealed(raw: unknown): SessionSealed | null {
  const r = rec(raw);
  if (!r || r.on !== true) return null;
  const state: SealedState =
    r.state === "ready" || r.state === "getting_ready" ? r.state : "not_ready";
  return { held: r.held === true, state, why: str(r.why, 400), image: str(r.image, 200), ports: ports(r.ports) };
}

/** A refusal of the switch (or of a sealed start): its words, its code and,
 *  for a folder not set up yet, the folder's card. */
export interface SealedRefusal {
  words: string;
  code: "confirm" | "held" | "room_setup" | "not_available" | "needs_copy" | "";
  ask: RoomAsk | null;
}

export function sealedRefusal(e: unknown): SealedRefusal | null {
  if (!(e instanceof ApiError)) return null;
  const b = rec(e.body);
  const code = b?.code;
  if (code !== "confirm" && code !== "held" && code !== "room_setup" && code !== "not_available" && code !== "needs_copy") {
    return null;
  }
  return { words: str(b?.detail, 600) || e.message, code, ask: decodeAsk(b?.card) };
}

/** The session's switch: on, or off after the ask (`confirm`). Resolves to
 *  the session's `sealed` as it now stands. */
export async function switchSealed(threadId: string, on: boolean, confirm = false): Promise<SessionSealed | null> {
  const got = await post<unknown>(`/build/sessions/${encodeURIComponent(threadId)}/sealed`, { on, confirm });
  return decodeSessionSealed(rec(got)?.sealed);
}

/** The menu's ask before off (the daemon's own words, `sealed_session.OFF_ASK`). */
export const SEALED_OFF_ASK =
  "Turn off the sealed room for this session? Its next commands run on your PC, as you, and can reach your other folders and the network.";
export const SEALED_OFF_YES = "Turn it off";
export const SEALED_TRY_AGAIN = "Try again";

/** The line under the menu's switch. */
export function sealedStateLine(s: SessionSealed | null): string {
  if (!s) return "Off: this session's commands run on your PC.";
  if (s.state === "getting_ready") return "Getting ready: its commands wait until the room is set up.";
  if (s.state === "not_ready") return `Not ready: ${s.why || "the room is not set up"}. Its commands are refused until it is.`;
  return "On: its commands and programs run in the room, with no network.";
}

/** The start box's switch, in words. */
export const SEALED_START_TITLE =
  "Run this session's commands and programs in a sealed room: a box with its own copy of this folder and no network";

/** The card's sentence when a SESSION asks for a folder's room (the same
 *  answer is kept for the folder's night tasks). */
export function sessionAskWords(ask: RoomAsk, folderName: string): string {
  const step = ask.prepare
    ? `, then runs its install step (${ask.prepare}) once with the internet on, before any model writes a line. After that the room has no network`
    : ". The room has no network";
  const door = ask.ports?.length
    ? ` A dev server in it can be seen on this PC through its page door (port ${ask.ports.join(", ")}).`
    : "";
  return (
    `This session can run its commands in a sealed room that holds only its own copy of ${folderName}, with none ` +
    `of your other files. Setting it up downloads ${ask.image} from ${ask.source} when it is not on this PC` +
    `${step}.${door} The same answer is kept for night tasks in this folder.`
  );
}

/** A night task's row: the sealed sentence (kind "sealed"), else "". */
export function sealedWords(notes: readonly { kind: string; text: string }[]): string {
  return notes.find((n) => n.kind === "sealed")?.text ?? "";
}

/** 29-f: a night task's row: the fenced sentence (kind "fenced"), else "".
 *  A fenced task's record never says "sealed". */
export function fencedWords(notes: readonly { kind: string; text: string }[]): string {
  return notes.find((n) => n.kind === "fenced")?.text ?? "";
}

/** A night task's row: the changed files that run by themselves (kind
 *  "runs_itself"), else "" — never folded. */
export function runsItselfWords(notes: readonly { kind: string; text: string }[]): string {
  return notes.find((n) => n.kind === "runs_itself")?.text ?? "";
}
