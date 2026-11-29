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
 */

import { get, post } from "@/lib/api";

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
}

export interface RoomFolder {
  folder: string;
  answer: "yes" | "no" | "";
  image: string;
  prepare: string;
  depPaths: string[];
}

export interface RoomStatus {
  /** null = not asked (nothing queued, or the setting is off). */
  ready: boolean | null;
  engine: string;
  reason: string;
  on: boolean;
}

export interface RoomView extends RoomStatus {
  folders: RoomFolder[];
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

function decodeStatus(r: Record<string, unknown> | null): RoomStatus {
  return {
    ready: r?.ready === true ? true : r?.ready === false ? false : null,
    engine: str(r?.engine, 40),
    reason: str(r?.reason, 400),
    on: r?.on !== false,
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
      return { folder, image, source: str(x?.source, 200) || "Docker Hub", prepare: str(x?.prepare, 500),
               depPaths: strs(x?.dep_paths), engine: str(x?.engine, 40) };
    })
    .filter((a): a is RoomAsk => a !== null);
  return { ...decodeStatus(r), asks };
}

export function decodeRoomView(raw: unknown): RoomView {
  const r = rec(raw);
  const folders = (Array.isArray(r?.folders) ? (r?.folders as unknown[]) : [])
    .map((f): RoomFolder | null => {
      const x = rec(f);
      const folder = str(x?.folder, 1000);
      if (!folder) return null;
      const answer = x?.answer === "yes" || x?.answer === "no" ? x.answer : "";
      return { folder, answer, image: str(x?.image, 200), prepare: str(x?.prepare, 500), depPaths: strs(x?.dep_paths) };
    })
    .filter((f): f is RoomFolder => f !== null);
  return { ...decodeStatus(r), folders };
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
  }
  return decodeRoomView(await post<unknown>("/build/night/room", body));
}

// ------------------------------------------------------------------ words

/** The one name (VOCABULARY.md). */
export const ROOM_NAME = "Sealed room";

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

/** A night task's row: the sealed sentence (kind "sealed"), else "". */
export function sealedWords(notes: readonly { kind: string; text: string }[]): string {
  return notes.find((n) => n.kind === "sealed")?.text ?? "";
}

/** A night task's row: the changed files that run by themselves (kind
 *  "runs_itself"), else "" — never folded. */
export function runsItselfWords(notes: readonly { kind: string; text: string }[]): string {
  return notes.find((n) => n.kind === "runs_itself")?.text ?? "";
}
