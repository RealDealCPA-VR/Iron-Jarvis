// THE TEAM LAYOUT of a board's lanes (v1.168.0; moved here from
// components/kanban/KanbanBoard in 24-b so the Board's Coding view does not
// load the agent-runs board to lay out its cards). Pure: no React, no fetch.

/** A card the team layout can nest: an agent run, or (24-a) a coding card
 *  of the Board's Coding view, whose attempts and helpers nest the same way. */
export interface TeamCard {
  id: string;
  created_at?: string;
}

export interface TeamRow<T extends TeamCard = TeamCard> {
  session: T;
  /** 0 = root; >0 = nested this many levels under the preceding parent. */
  depth: number;
}

export interface TeamLayout<L extends string = string, T extends TeamCard = TeamCard> {
  rows: Record<L, TeamRow<T>[]>;
  /** session id -> descendants ON THE BOARD under it (the "Team of N" count). */
  counts: Map<string, number>;
}

/** Visual cap only — a corrupt 50-deep chain must not push cards off-screen. */
const MAX_TEAM_DEPTH = 3;

/**
 * Pure lane→rows layout. Children move into their parent's lane, right after
 * the parent, depth-first, siblings in created_at order; collapsed parents
 * keep their descendants off the board. Corrupt data degrades flat, never
 * silently drops a session: self-links are ignored and a parent cycle
 * (a→b→a — both "children", so neither would ever be emitted) falls through
 * to the second pass, which renders survivors flat in their own lane.
 */
export function layoutTeams<L extends string, T extends TeamCard>(
  lanes: Record<L, T[]>,
  parents: Record<string, string>,
  collapsed: ReadonlySet<string>,
  // The lanes, left to right: agent runs' six, or (24-a) the Coding view's five.
  order: readonly L[],
): TeamLayout<L, T> {
  const present = new Map<string, T>();
  for (const laneId of order) {
    for (const s of lanes[laneId] ?? []) present.set(s.id, s);
  }

  const childrenOf = new Map<string, T[]>();
  const isChild = new Set<string>();
  for (const [cid, pid] of Object.entries(parents)) {
    if (cid === pid) continue; // self-link: corrupt, ignore
    const child = present.get(cid);
    if (!child || !present.has(pid)) continue; // parent off the board → flat
    const arr = childrenOf.get(pid);
    if (arr) arr.push(child);
    else childrenOf.set(pid, [child]);
    isChild.add(cid);
  }
  for (const arr of childrenOf.values()) {
    arr.sort(
      (a, b) =>
        new Date(a.created_at ?? 0).getTime() - new Date(b.created_at ?? 0).getTime(),
    );
  }

  const counts = new Map<string, number>();
  function countUnder(id: string, seen: Set<string>): number {
    let n = 0;
    for (const c of childrenOf.get(id) ?? []) {
      if (seen.has(c.id)) continue; // cycle guard
      seen.add(c.id);
      n += 1 + countUnder(c.id, seen);
    }
    return n;
  }
  for (const pid of childrenOf.keys()) {
    counts.set(pid, countUnder(pid, new Set([pid])));
  }

  const rows = {} as Record<L, TeamRow<T>[]>;
  for (const laneId of order) rows[laneId] = [];
  const emitted = new Set<string>();
  function emit(laneId: L, s: T, depth: number) {
    if (emitted.has(s.id)) return; // cycle guard — a card renders exactly once
    emitted.add(s.id);
    rows[laneId].push({ session: s, depth });
    if (collapsed.has(s.id)) return;
    for (const c of childrenOf.get(s.id) ?? []) {
      emit(laneId, c, Math.min(depth + 1, MAX_TEAM_DEPTH));
    }
  }
  for (const laneId of order) {
    for (const s of lanes[laneId] ?? []) {
      if (!isChild.has(s.id)) emit(laneId, s, 0);
    }
  }
  // Second pass: anything still unplaced (parent cycles) renders flat in its
  // OWN lane — unless a collapsed ancestor legitimately hides it.
  for (const laneId of order) {
    for (const s of lanes[laneId] ?? []) {
      if (emitted.has(s.id)) continue;
      if (hiddenByCollapse(s.id, parents, present, collapsed)) continue;
      emit(laneId, s, 0);
    }
  }
  return { rows, counts };
}

/** Is some ancestor of `id` on the board AND collapsed? (Walk is cycle-safe.) */
function hiddenByCollapse(
  id: string,
  parents: Record<string, string>,
  present: ReadonlyMap<string, TeamCard>,
  collapsed: ReadonlySet<string>,
): boolean {
  const seen = new Set<string>([id]);
  let cur = parents[id];
  while (cur && present.has(cur) && !seen.has(cur)) {
    if (collapsed.has(cur)) return true;
    seen.add(cur);
    cur = parents[cur];
  }
  return false;
}
