/**
 * The model library (next leaps 43-a): Model servers › Models, and a model
 * download started from chat (its card under the reply).
 *
 * The wire, from `src/iron_jarvis/daemon/routes/fleet.py`:
 *   GET  /fleet/library?node=&q=          the list, marked against this PC
 *   POST /fleet/nodes/{id}/models/size    the exact size BEFORE it starts
 *   POST /fleet/nodes/{id}/models/download   start it (409 in words when refused)
 *   GET  /fleet/downloads                 the newest downloads
 *   POST /fleet/downloads/{id}/cancel     Cancel
 *   POST /fleet/nodes/{id}/models/load    Load (43-b): the room it was given, read back
 *   POST /fleet/nodes/{id}/models/unload  Unload (43-b)
 *   POST /fleet/nodes/{id}/models/remove/card   Remove's card words, before anything is removed
 *   POST /fleet/nodes/{id}/models/remove  Remove ({model, confirm: true}; 409 without confirm)
 * and the events `model.download.progress` / `model.download.ended`, and
 * `model.loaded` / `model.unloaded` / `model.removed` (43-b).
 *
 * Every read is decoded defensively: what a server or Hugging Face named a
 * model is text, never markup. Its own file (not lib/api.ts, which ~70 test
 * files mock).
 */

import { useEffect, useRef } from "react";
import { get, post } from "@/lib/api";
import { safeInternalHref } from "./safeExternalUrl";
import { useDocumentVisible } from "@/lib/useDocumentVisible";

export const LIBRARY_VIEW = "models";
export const SERVERS_VIEW = "servers";
export type FleetView = typeof LIBRARY_VIEW | typeof SERVERS_VIEW;
/** Where the library lives (one address per place). */
export const LIBRARY_HREF = "/fleet?view=models";

export const DOWNLOAD_EVENT_TYPES = ["model.download.progress", "model.download.ended"] as const;
/** 43-b: a model loaded, unloaded or removed (from here, chat or another window). */
export const CHANGE_EVENT_TYPES = ["model.loaded", "model.unloaded", "model.removed"] as const;

export type FitMark = "fits" | "tight" | "too_big" | "unknown";

export interface LibraryModel {
  id: string;
  name: string;
  good_at: string;
  model: string;
  source: string;
  size_bytes: number | null;
  size_words: string;
  memory_words: string;
  fit: FitMark;
  fit_words: string;
  installed: boolean;
  can_download: boolean;
  tools: boolean | null;
  vision: boolean | null;
}

/** 43-b: what the library offers for a server's installed models, or why not. */
export interface LibraryActions {
  load: boolean;
  unload: boolean;
  remove: boolean;
  why: string;
}

export interface LibraryServer {
  id: string;
  label: string;
  kind: string;
  this_pc: boolean;
  downloads: boolean;
  download_why: string;
  actions: LibraryActions;
  /** 43-d: its models are in the model menu (so a chat can be asked with
   *  them: "Try it"); when not, the one step that puts them there. */
  in_menu: boolean;
  menu_step: string;
  /** 43-c: the paired computer it is on ("" for any other server). */
  computer: string;
  /** 43-c: does that computer let this one see and manage its models?
   *  null for a server that is not on a paired computer. */
  manage: boolean | null;
  /** 43-c: where to pair the computer a server at a plain address is on
   *  ("" for this PC's servers and a paired computer's). */
  pair_it: string;
}

/** 43-c: the words of the link a server at a plain address offers. */
export const PAIR_IT = "Pair it";
/** 43-c: how often a download on another computer is read while one runs
 *  (no event reaches this computer from there). */
export const REMOTE_POLL_MS = 3000;
/** 43-c (second review): chat's card for a download on another computer
 *  stops reading after this many reads in a row that do not list it (the
 *  first one when it is shown counts), and says so. */
export const UNLISTED_AFTER_READS = 2;

/** 43-c (third review): chat's card for a download on another computer
 *  that is missing from the list while that computer did not send its
 *  downloads asks again this often instead (only while the window shows), so
 *  a download still running there is shown again when it answers. */
export const NOT_READ_POLL_MS = 30_000;

/** 43-c (third review): what asking another computer for its downloads came
 *  to, by its server's id (GET /fleet/downloads `read`), and (fourth review)
 *  by its pairing's id (`paired`): it sent them, it did not answer, it
 *  answered without them, it said no for good, or this computer can no
 *  longer ask it (the pairing is gone, or has to be made again). */
export type DownloadsRead = "answered" | "unanswered" | "unsent" | "refused" | "unpaired";
const DOWNLOADS_READS: ReadonlySet<string> = new Set(["answered", "unanswered", "unsent", "refused", "unpaired"]);
/** 43-c (fourth review): a card told one of these reads nothing again. */
export const READ_ENDS: ReadonlySet<string> = new Set(["refused", "unpaired"]);

/** 43-c (fourth review): what the list says of the computer a chat card's
 *  download runs on: by its server (`read`), else by the pairing the card
 *  names (`paired` names every pairing this computer has, so one it does
 *  not name is gone); "" when nothing places it (the card names no pairing,
 *  or the daemon could not read its pairings: `paired` null). */
export function cardRead(
  serverId: string,
  pairing: string,
  read: Record<string, DownloadsRead>,
  paired: Record<string, DownloadsRead | ""> | null,
): DownloadsRead | "" {
  const named = read[serverId];
  if (named) return named;
  if (!pairing || paired === null) return "";
  return Object.prototype.hasOwnProperty.call(paired, pairing) ? paired[pairing] : "unpaired";
}

/** 43-c (second review): a chat card whose download the list no longer
 *  holds: this PC's own list, or another computer that answered with its
 *  downloads and without this one (it is older than the newest 20, or that
 *  computer lost it). Third review: never said of a computer that did not
 *  send its downloads (notReadWords). */
export function unlistedWords(server: string, remote: boolean): string {
  const where = remote ? server || "That computer" : "This computer";
  return `${where} no longer lists this download, so how far it got is not known here. Model servers › Models shows what is there now.`;
}

/** 43-c (third review): chat's card for a download on another computer that
 *  is missing from the list because that computer's downloads could not be
 *  read (`how`, cardRead). Says what happened, and never that it stopped.
 *  Fourth review: "asked again every 30 seconds" only where the daemon does
 *  ask it at each read (it did not answer, or answered without them); a
 *  computer that said no, or is no longer paired, is not read again; "" (the
 *  card cannot be placed) names the Check that asks it. */
export function notReadWords(server: string, how: DownloadsRead | ""): string {
  const where = server || "that computer";
  const unknown = "so how far this download got is not known here.";
  const again = "It is asked again every 30 seconds while this window is open.";
  if (how === "unanswered") return `${server || "That computer"} did not answer just now, ${unknown} ${again}`;
  if (how === "unsent") return `${server || "That computer"} answered without its downloads just now, ${unknown} ${again}`;
  if (how === "refused") return `${server || "That computer"} no longer lets this computer see its downloads, ${unknown}`;
  // Fifth review: true of both states "unpaired" stands for (the pairing
  // was removed, or this computer lost its token for it).
  if (how === "unpaired")
    return `${server || "That computer"} can no longer be asked from this computer (the pairing was removed, or has to be made again), ${unknown}`;
  return `This computer cannot see the downloads on ${where} just now, ${unknown} Check on Your other computers asks that computer again.`;
}

/** 43-b: one model a server has installed. `loaded` null = not known. */
export interface InstalledModel {
  id: string;
  name: string;
  size_words: string;
  loaded: boolean | null;
  room_words: string;
  memory_words: string;
  can_load: boolean;
  can_unload: boolean;
  can_remove: boolean;
}

/** What Load, Unload or Remove did, in the daemon's words. */
export interface ActionResult {
  words: string;
  advice: string;
}

export interface RemoveCard {
  model: string;
  name: string;
  words: string;
}

export interface LibraryView {
  servers: LibraryServer[];
  server: LibraryServer | null;
  summary: string;
  models: LibraryModel[];
  search: { words: string; models: LibraryModel[]; why: string };
  checked: string;
  /** 43-b: what the server has installed, loaded or not. */
  installed: InstalledModel[];
  installed_why: string;
  error?: string;
}

export interface DownloadSize {
  model: string;
  name: string;
  source: string;
  size_words: string;
  size_from: "measured" | "about" | "";
  free_after_words: string;
  refusal: string;
  can_start: boolean;
  partial_words: string;
}

export type DownloadState = "downloading" | "done" | "stopped" | "failed";

export interface Download {
  id: string;
  node_id: string;
  model: string;
  name: string;
  bytes_total: number | null;
  bytes_done: number;
  percent: number | null;
  state: DownloadState;
  error: string;
  /** The server it downloads into, by its name ("" = not known). */
  server: string;
  /** Do this server's models reach the model menu (a server the menu lists,
   *  or Ollama on this PC once its address is saved)? Only then does a
   *  finished row say so. */
  in_menu: boolean;
  /** When it is not in the menu, the one step that puts it there, in the
   *  daemon's words ("" = none known). */
  menu_step: string;
  /** 43-c: it runs on a paired computer (its progress is read from there). */
  remote: boolean;
  /** 43-c: the paired computer that asked for it, on the computer it runs
   *  on ("" for this computer's own). */
  asked_by: string;
  /** Cancel is offered: this computer's own, or one it asked another for. */
  can_cancel: boolean;
  /** 43-c: the computer it runs on did not answer the last read; the row is
   *  its last word, and this says so ("" / absent = it answered). */
  unanswered?: string;
}

const str = (v: unknown, max = 300): string => (typeof v === "string" ? v.slice(0, max) : "");
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? v : null);
const bool = (v: unknown): boolean | null => (typeof v === "boolean" ? v : null);
const FITS: readonly FitMark[] = ["fits", "tight", "too_big", "unknown"];
const STATES: readonly DownloadState[] = ["downloading", "done", "stopped", "failed"];

function decodeModel(raw: unknown): LibraryModel | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const model = str(r.model, 200);
  if (!model) return null;
  const fit = FITS.includes(r.fit as FitMark) ? (r.fit as FitMark) : "unknown";
  return {
    id: str(r.id, 200) || model,
    name: str(r.name, 120) || model,
    good_at: str(r.good_at, 200),
    model,
    source: str(r.source, 40),
    size_bytes: num(r.size_bytes),
    size_words: str(r.size_words, 60),
    memory_words: str(r.memory_words, 60),
    fit,
    fit_words: str(r.fit_words, 60) || "Fit not known",
    installed: r.installed === true,
    can_download: r.can_download === true,
    tools: bool(r.tools),
    vision: bool(r.vision),
  };
}

function decodeServer(raw: unknown): LibraryServer | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const id = str(r.id, 120);
  if (!id) return null;
  const a = r.actions && typeof r.actions === "object" ? (r.actions as Record<string, unknown>) : {};
  return {
    id,
    label: str(r.label, 80) || id,
    kind: str(r.kind, 40),
    this_pc: r.this_pc === true,
    downloads: r.downloads === true,
    download_why: str(r.download_why, 400),
    actions: { load: a.load === true, unload: a.unload === true, remove: a.remove === true, why: str(a.why, 400) },
    in_menu: r.in_menu === true,
    menu_step: str(r.menu_step, 300),
    computer: str(r.computer, 80),
    manage: r.manage === true ? true : r.manage === false ? false : null,
    pair_it: safeInternalHref(r.pair_it).slice(0, 200),
  };
}

function decodeInstalled(raw: unknown): InstalledModel | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const id = str(r.id, 200);
  if (!id) return null;
  const loaded = r.loaded === true ? true : r.loaded === false ? false : null;
  return {
    id,
    name: str(r.name, 120) || id,
    size_words: str(r.size_words, 40),
    loaded,
    room_words: str(r.room_words, 80),
    memory_words: str(r.memory_words, 40),
    can_load: r.can_load === true && loaded !== true,
    can_unload: r.can_unload === true && loaded === true,
    can_remove: r.can_remove === true,
  };
}

export function decodeLibrary(raw: unknown): LibraryView {
  const r = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const list = (v: unknown) => (Array.isArray(v) ? v.slice(0, 60).map(decodeModel).filter((m): m is LibraryModel => !!m) : []);
  const search = r.search && typeof r.search === "object" ? (r.search as Record<string, unknown>) : {};
  return {
    servers: Array.isArray(r.servers) ? r.servers.map(decodeServer).filter((s): s is LibraryServer => !!s) : [],
    server: decodeServer(r.server),
    summary: str(r.summary, 400),
    models: list(r.models),
    search: { words: str(search.words, 80), models: list(search.models), why: str(search.why, 200) },
    checked: str(r.checked, 20),
    installed: Array.isArray(r.installed_models)
      ? r.installed_models.slice(0, 100).map(decodeInstalled).filter((m): m is InstalledModel => !!m)
      : [],
    installed_why: str(r.installed_why, 200),
    ...(str(r.error) ? { error: str(r.error) } : {}),
  };
}

export function decodeSize(raw: unknown): DownloadSize {
  const r = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const from = r.size_from === "measured" || r.size_from === "about" ? r.size_from : "";
  return {
    model: str(r.model, 200),
    name: str(r.name, 120) || str(r.model, 200),
    source: str(r.source, 40),
    size_words: str(r.size_words, 60),
    size_from: from,
    free_after_words: str(r.free_after_words, 120),
    refusal: str(r.refusal, 400),
    can_start: r.can_start === true && !str(r.refusal),
    partial_words: str(r.partial_words, 200),
  };
}

export function decodeDownload(raw: unknown): Download | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const id = str(r.id, 80);
  if (!id) return null;
  const state = STATES.includes(r.state as DownloadState) ? (r.state as DownloadState) : "downloading";
  const total = num(r.bytes_total);
  const done = num(r.bytes_done) ?? 0;
  let percent = num(r.percent);
  if (percent === null && total) percent = Math.min(100, Math.floor((done * 100) / total));
  if (state === "done") percent = 100;
  return {
    id,
    node_id: str(r.node_id, 120),
    model: str(r.model, 200),
    name: str(r.name, 120) || str(r.model, 200),
    bytes_total: total,
    bytes_done: done,
    percent: percent === null ? null : Math.max(0, Math.min(100, Math.round(percent))),
    state,
    error: str(r.error, 400),
    server: str(r.server, 80),
    in_menu: r.in_menu === true,
    menu_step: r.in_menu === true ? "" : str(r.menu_step, 200),
    remote: r.remote === true,
    asked_by: str(r.asked_by, 80),
    can_cancel: state === "downloading" && (r.remote === true ? r.can_cancel === true : true),
    unanswered: r.remote === true ? str(r.unanswered, 200) : "",
  };
}

/** 43-c: a download on another computer is listed here as
 *  `<server id>~<its id there>` (peers/library_door.REMOTE_SEP). */
export function isRemoteDownload(id: string): boolean {
  return id.includes("~");
}

/** 43-c: is a download on another computer running (then, and only then,
 *  the list is read again every REMOTE_POLL_MS)? */
export function remoteRunning(list: Download[]): boolean {
  return list.some((d) => d.remote && d.state === "downloading");
}

/** 43-c: a download on another computer sends no event here. While `active`
 *  (one runs there, and only then), the downloads are read again every
 *  `every` ms (REMOTE_POLL_MS unless said), one read at a time (a computer
 *  slow to answer never piles reads up), and not while the window is hidden;
 *  each list read goes to `onList` with what asking each other computer came
 *  to (`read`). The Models tab and the chat card under a reply both use it. */
export function useRemoteDownloadsPoll(
  active: boolean,
  onList: (list: Download[], read: Record<string, DownloadsRead>, paired: DownloadsPaired) => void,
  every: number = REMOTE_POLL_MS,
): void {
  const visible = useDocumentVisible();
  const latest = useRef(onList);
  latest.current = onList;
  const wasHiddenRef = useRef(!visible);
  useEffect(() => {
    if (!active) {
      wasHiddenRef.current = !visible;
      return;
    }
    if (!visible) {
      wasHiddenRef.current = true;
      return;
    }
    let live = true;
    let reading = false;
    const pollOnce = () => {
      if (reading) return;
      if (typeof document !== "undefined" && (document.hidden || document.visibilityState === "hidden")) return;
      reading = true;
      readDownloadList()
        .then((got) => {
          if (live) latest.current(got.downloads, got.read, got.paired);
        })
        .catch(() => undefined)
        .finally(() => {
          reading = false;
        });
    };
    if (wasHiddenRef.current) {
      wasHiddenRef.current = false;
      pollOnce();
    }
    const t = setInterval(pollOnce, every);
    return () => {
      live = false;
      clearInterval(t);
    };
  }, [active, every, visible]);
}

/** Fold one download event into a list (newest first), by id. */
export function foldDownload(list: Download[], payload: unknown): Download[] {
  const next = decodeDownload(payload);
  if (!next) return list;
  const at = list.findIndex((d) => d.id === next.id);
  if (at < 0) return [next, ...list].slice(0, 20);
  // An event that does not say the row's name or where the model lands keeps
  // what was read (decodeDownload falls back to the model id for a missing
  // name, so the name is taken only when the event carries one).
  const sent = payload as Record<string, unknown>;
  const merged = {
    ...list[at],
    ...next,
    name: str(sent.name, 120) ? next.name : list[at].name,
    server: next.server || list[at].server,
    in_menu: next.in_menu || list[at].in_menu,
    menu_step: next.in_menu || list[at].in_menu ? "" : next.menu_step || list[at].menu_step,
  };
  // A late progress event never takes an ended row back to downloading.
  if (list[at].state !== "downloading" && next.state === "downloading") return list;
  const out = list.slice();
  out[at] = merged;
  return out;
}

/** "2.0 GB" / "274 MB" (decimal, as the daemon writes sizes). */
export function bytesWords(n: number | null | undefined): string {
  if (typeof n !== "number" || !Number.isFinite(n) || n < 0) return "";
  if (n >= 1e9) {
    const gb = n / 1e9;
    return gb < 10 ? `${gb.toFixed(1)} GB` : `${Math.round(gb)} GB`;
  }
  if (n >= 1e6) return `${Math.round(n / 1e6)} MB`;
  return `${Math.max(1, Math.round(n / 1e3))} KB`;
}

export function progressWords(d: Download): string {
  const done = bytesWords(d.bytes_done) || "0 MB";
  const total = bytesWords(d.bytes_total);
  if (d.state === "done") {
    // "In the model menu" only when it is (Trust: never claim a change it
    // did not make); else only where the model is, and the step that puts it
    // in the menu when the daemon named one.
    const where = d.in_menu
      ? " It is in the model menu now."
      : `${d.server ? ` It is on ${d.server} now.` : ""}${d.menu_step ? ` ${d.menu_step}` : ""}`;
    return `${total ? `Downloaded, ${total}.` : "Downloaded."}${where}`;
  }
  const by = d.asked_by ? ` Asked by ${d.asked_by}.` : "";
  if (d.state !== "downloading")
    return (d.error || (d.state === "stopped" ? "Stopped." : "The download did not finish.")) + by;
  const on = d.remote && d.server ? ` · on ${d.server}` : "";
  const quiet = d.unanswered ? ` · ${d.unanswered}` : "";
  if (!total) return `${done} so far${on}${by ? ` ·${by}` : ""}${quiet}`;
  return `${done} of ${total}${d.percent !== null ? ` · ${d.percent}%` : ""}${on}${by ? ` ·${by}` : ""}${quiet}`;
}

/** 43-d: why "Try it" is not on a server's installed models (its models are
 *  not in the model menu, so no chat can be asked with them), and the one
 *  step that puts them there when the daemon named one. "" when it is in the
 *  menu (Try it is there). */
export function notInMenuWords(server: Pick<LibraryServer, "label" | "in_menu" | "menu_step">): string {
  if (server.in_menu) return "";
  const step = server.menu_step.trim();
  return `${server.label} is not in the model menu yet, so Try it is not offered for its models.${step ? ` ${step}` : ""}`;
}

/** The step names the Connections page: the line opens it too. */
export const STEP_ON_CONNECTIONS = /\bon Connections\b/;

/** The mark's tone for the calm badge. */
export function fitTone(mark: FitMark): "green" | "amber" | "red" | "slate" {
  return mark === "fits" ? "green" : mark === "tight" ? "amber" : mark === "too_big" ? "red" : "slate";
}

/** The view an address asks for (`?view=models`), else null. */
export function viewFromSearch(search: string): FleetView | null {
  try {
    const v = new URLSearchParams(search).get("view");
    return v === LIBRARY_VIEW || v === SERVERS_VIEW ? v : null;
  } catch {
    return null;
  }
}

export async function readLibrary(node: string, q = ""): Promise<LibraryView> {
  const params = new URLSearchParams();
  if (node) params.set("node", node);
  if (q.trim()) params.set("q", q.trim());
  const qs = params.toString();
  return decodeLibrary(await get<unknown>(`/fleet/library${qs ? `?${qs}` : ""}`));
}

export async function readSize(node: string, model: string): Promise<DownloadSize> {
  return decodeSize(await post<unknown>(`/fleet/nodes/${encodeURIComponent(node)}/models/size`, { model }));
}

export async function startDownload(node: string, model: string): Promise<Download | null> {
  const res = await post<{ download?: unknown }>(`/fleet/nodes/${encodeURIComponent(node)}/models/download`, { model });
  return decodeDownload(res?.download);
}

/** 43-c (fourth review): what asking each paired computer came to, by EVERY
 *  pairing's id ("" = it could not be asked from here just now); null when
 *  the daemon did not say (it could not read its pairings). */
export type DownloadsPaired = Record<string, DownloadsRead | ""> | null;

/** The newest downloads, and (43-c, third review) what asking each other
 *  computer for its downloads came to, by its server's id, and (fourth
 *  review) by its pairing's id. */
export async function readDownloadList(): Promise<{
  downloads: Download[];
  read: Record<string, DownloadsRead>;
  paired: DownloadsPaired;
}> {
  const res = await get<{ downloads?: unknown; read?: unknown; paired?: unknown }>("/fleet/downloads");
  const downloads = Array.isArray(res?.downloads)
    ? res.downloads.map(decodeDownload).filter((d): d is Download => !!d)
    : [];
  const read: Record<string, DownloadsRead> = {};
  const raw = res?.read;
  if (raw && typeof raw === "object" && !Array.isArray(raw)) {
    for (const [id, how] of Object.entries(raw as Record<string, unknown>).slice(0, 200)) {
      if (typeof how === "string" && DOWNLOADS_READS.has(how)) read[id.slice(0, 80)] = how as DownloadsRead;
    }
  }
  let paired: DownloadsPaired = null;
  const said = res?.paired;
  if (said && typeof said === "object" && !Array.isArray(said)) {
    paired = {};
    for (const [id, how] of Object.entries(said as Record<string, unknown>).slice(0, 200)) {
      if (typeof how !== "string") continue;
      paired[id.slice(0, 80)] = DOWNLOADS_READS.has(how) ? (how as DownloadsRead) : "";
    }
  }
  return { downloads, read, paired };
}

export async function readDownloads(): Promise<Download[]> {
  return (await readDownloadList()).downloads;
}

export async function cancelDownload(id: string): Promise<Download | null> {
  const res = await post<{ download?: unknown }>(`/fleet/downloads/${encodeURIComponent(id)}/cancel`, {});
  return decodeDownload(res?.download);
}

// --------------------------------------------------------------------------- //
// 43-b: Load, Unload, Remove
// --------------------------------------------------------------------------- //
function decodeResult(raw: unknown): ActionResult {
  const r = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  return { words: str(r.words, 600), advice: str(r.advice, 400) };
}

export async function loadModel(node: string, model: string): Promise<ActionResult> {
  return decodeResult(await post<unknown>(`/fleet/nodes/${encodeURIComponent(node)}/models/load`, { model }));
}

export async function unloadModel(node: string, model: string): Promise<ActionResult> {
  return decodeResult(await post<unknown>(`/fleet/nodes/${encodeURIComponent(node)}/models/unload`, { model }));
}

/** Remove's card, read BEFORE anything is removed. */
export async function readRemoveCard(node: string, model: string): Promise<RemoveCard> {
  const r = (await post<unknown>(`/fleet/nodes/${encodeURIComponent(node)}/models/remove/card`, { model })) as Record<string, unknown> | null;
  return { model: str(r?.model, 200) || model, name: str(r?.name, 120) || model, words: str(r?.words, 600) };
}

/** Remove, from the card's own press only (`confirm: true`). */
export async function removeModel(node: string, model: string): Promise<ActionResult> {
  return decodeResult(await post<unknown>(`/fleet/nodes/${encodeURIComponent(node)}/models/remove`, { model, confirm: true }));
}
