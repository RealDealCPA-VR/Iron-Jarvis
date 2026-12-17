/**
 * 2026-12-17 — THE SIDEBAR DOCK (the owner: "Other tools, Terminals and
 * Projects should be represented as icons only at the bottom. If the user
 * picks one then they occupy the space for the time the user needs them and
 * then they return to being icons").
 *
 * One row of icons at the foot of the sidebar. Each part (Other tools,
 * Terminals, Projects) stays mounted where its data lives (the chat list,
 * Chat › Code's session list, the sidebar) and REPORTS itself here: its name,
 * its icon and what it holds. The dock draws the icons; the part that is open
 * portals its list into the dock's panel. Nothing is remembered between
 * visits: every part starts as an icon, and goes back to one when the owner
 * moves on (a press outside, Escape, the same icon again, another page).
 *
 * A window with no dock (a pop-out window; a phone with the drawer shut, where
 * the list stays in the page) has no host: each part then draws itself inline,
 * open, the way it did before.
 *
 * Per window, in memory only (module state + useSyncExternalStore).
 */
import { useEffect, useRef, useSyncExternalStore } from "react";
import type { LucideIcon } from "lucide-react";

export type DockKey = "other-tools" | "terminals" | "projects";

/** The icons' order, left to right. */
export const DOCK_ORDER: readonly DockKey[] = ["other-tools", "terminals", "projects"];

/** How loud the icon's count is: "needs" (something waits on the owner),
 *  "news" (new or working), "quiet" (a plain count, shown only in words). */
export type DockTone = "quiet" | "news" | "needs";

export type DockPartInfo = {
  key: DockKey;
  label: string;
  icon: LucideIcon;
  /** What it holds, in words ("3 new", "1 needs you", "2 open"); "" for none. */
  note: string;
  /** The number the icon carries when the tone is not quiet. */
  count: number;
  tone: DockTone;
};

type Entry = { owner: number; info: DockPartInfo };
type Host = { id: number; panel: HTMLElement };

export type DockState = {
  /** The parts to draw, one per key (the latest owner of a key wins), in
   *  DOCK_ORDER. */
  parts: DockPartInfo[];
  open: DockKey | null;
  /** The panel the open part portals into; null when no dock is showing. */
  host: HTMLElement | null;
  /** The id of the dock that is showing (the newest one claimed). */
  hostId: number | null;
};

let entries: Entry[] = [];
let hosts: Host[] = [];
let open: DockKey | null = null;
let nextId = 1;
const listeners = new Set<() => void>();

const EMPTY: DockState = { parts: [], open: null, host: null, hostId: null };
let snapshot: DockState = EMPTY;

function rebuild() {
  const byKey = new Map<DockKey, DockPartInfo>();
  for (const e of entries) byKey.set(e.info.key, e.info);
  const parts = DOCK_ORDER.map((k) => byKey.get(k)).filter((p): p is DockPartInfo => !!p);
  if (open && !byKey.has(open)) open = null;
  const top = hosts[hosts.length - 1] ?? null;
  snapshot = { parts, open, host: top?.panel ?? null, hostId: top?.id ?? null };
  for (const l of listeners) l();
}

function subscribe(l: () => void) {
  listeners.add(l);
  return () => listeners.delete(l);
}

export function useDock(): DockState {
  return useSyncExternalStore(subscribe, () => snapshot, () => EMPTY);
}

/** A dock showing in this window offers its panel; the newest claim wins
 *  (the phone drawer over the wide rail). Returns its release. */
export function claimDockHost(panel: HTMLElement): { id: number; release: () => void } {
  const id = nextId++;
  hosts = [...hosts, { id, panel }];
  rebuild();
  return {
    id,
    release: () => {
      hosts = hosts.filter((h) => h.id !== id);
      rebuild();
    },
  };
}

export function toggleDock(key: DockKey) {
  open = open === key ? null : key;
  rebuild();
}

export function closeDock() {
  if (open === null) return;
  open = null;
  rebuild();
}

function same(a: DockPartInfo, b: DockPartInfo) {
  return a.key === b.key && a.label === b.label && a.icon === b.icon && a.note === b.note && a.count === b.count && a.tone === b.tone;
}

function put(owner: number, info: DockPartInfo) {
  const at = entries.findIndex((e) => e.owner === owner);
  if (at >= 0 && same(entries[at].info, info)) return;
  entries = at >= 0 ? entries.map((e, i) => (i === at ? { owner, info } : e)) : [...entries, { owner, info }];
  rebuild();
}

function drop(owner: number) {
  if (!entries.some((e) => e.owner === owner)) return;
  entries = entries.filter((e) => e.owner !== owner);
  rebuild();
}

/** For tests: forget every part, host and choice. */
export function resetDock() {
  entries = [];
  hosts = [];
  open = null;
  rebuild();
}

/** A part reports itself (null: it has nothing to show, so no icon). Returns
 *  where it draws: `host` is the panel to portal into while it is `open`;
 *  with no host the part draws itself inline. */
export function useDockPart(info: DockPartInfo | null): { host: HTMLElement | null; open: boolean } {
  const owner = useRef(0);
  if (owner.current === 0) owner.current = nextId++;
  const state = useDock();
  const key = info?.key;
  const { label, icon, note, count, tone } = info ?? ({} as Partial<DockPartInfo>);
  useEffect(() => {
    if (!key || !label || !icon) {
      drop(owner.current);
      return;
    }
    put(owner.current, { key, label, icon, note: note ?? "", count: count ?? 0, tone: tone ?? "quiet" });
  }, [key, label, icon, note, count, tone]);
  useEffect(() => {
    const me = owner.current;
    return () => drop(me);
  }, []);
  // The part this owner reports is the one drawn (the latest owner of a key).
  const mine = !!key && entries.some((e) => e.owner === owner.current) && lastOwnerOf(key) === owner.current;
  return { host: state.host, open: !!key && state.open === key && mine };
}

function lastOwnerOf(key: DockKey): number | null {
  for (let i = entries.length - 1; i >= 0; i--) if (entries[i].info.key === key) return entries[i].owner;
  return null;
}
