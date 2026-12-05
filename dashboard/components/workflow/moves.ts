// Moving steps in, out of and around the "If" and "For each" boxes on the
// workflow canvas (idea 09, phase 09-b). Pure: no React.
//
// ONE function makes every move, `moveNode`, whether the move came from a
// drag (WorkflowCanvas's onNodeDragStop, which asks `dropPlace` where the
// step landed) or from the keyboard (the panel's Move earlier / Move later /
// Take it out / Put it inside, whose places `moveChoices` works out). A move
// that would make a workflow the engine refuses is refused here first, in
// words (`moveRefusal`): a box inside itself, or blocks deeper than
// validate.MAX_NESTING.
//
// What a step's place IS: inside a box, its `parentId`, `branch` ("body" |
// "then" | "else") and `order` (blocks.ts); at the top, its place in the
// chain of links from the start. So a move into a box takes the step out of
// the chain (its neighbours are linked up, as Delete does) and a move out of
// a box links it into the chain at its new place. The serializer reads only
// those, never where a box sits, so a saved workflow is the order shown.

import type { Edge, Node } from "@xyflow/react";
import {
  OTHERWISE_WORD,
  STEP_H,
  STEP_W,
  THEN_WORD,
  childrenOf,
  innerEdges,
  isBlockNode,
  isInnerEdge,
  layoutBlocks,
  withDescendants,
} from "./blocks";

/** How deep blocks may sit inside one another (validate.MAX_NESTING). */
export const MAX_NESTING = 3;

/** The space between two boxes in the chain (WorkflowCanvas STEP_DX - STEP_W). */
const CHAIN_GAP = 50;

/** Where a step sits: inside a box (`parentId`, its list, its place in that
 *  list) or at the top (`parentId` null, its place in the run order). */
export interface Place {
  parentId: string | null;
  branch: string;
  index: number;
}

export function mkEdge(source: string, target: string): Edge {
  return { id: `${source}->${target}`, source, target, animated: true };
}

/** A step, an If or a For each: the things a person can move. */
export function isMovable(n: Node | undefined | null): n is Node {
  return !!n && (n.type === "step" || isBlockNode(n));
}

/** The lists a box has: an If, Then and Otherwise; a For each, one. */
export function lanesOf(block: Pick<Node, "type">): string[] {
  return block.type === "if" ? ["then", "else"] : ["body"];
}

/* ---- Run order at the top (moved here from WorkflowCanvas for 09-b) ----- */

export function topoOrder(nodes: Node[], edges: Edge[]): Node[] {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const indeg = new Map(nodes.map((n) => [n.id, 0]));
  const adj = new Map<string, string[]>(nodes.map((n) => [n.id, []]));
  for (const e of edges) {
    if (!adj.has(e.source) || !indeg.has(e.target)) continue;
    adj.get(e.source)!.push(e.target);
    indeg.set(e.target, (indeg.get(e.target) ?? 0) + 1);
  }
  const byX = (a: Node, b: Node) => a.position.x - b.position.x;
  const queue = nodes
    .filter((n) => (indeg.get(n.id) ?? 0) === 0)
    .sort(byX)
    .map((n) => n.id);
  const seen = new Set<string>();
  const out: Node[] = [];
  while (queue.length) {
    const id = queue.shift()!;
    if (seen.has(id)) continue;
    seen.add(id);
    const node = byId.get(id);
    if (node) out.push(node);
    const nexts = (adj.get(id) ?? [])
      .map((t) => byId.get(t))
      .filter((n): n is Node => !!n)
      .sort(byX);
    for (const nx of nexts) {
      indeg.set(nx.id, (indeg.get(nx.id) ?? 1) - 1);
      if ((indeg.get(nx.id) ?? 0) <= 0) queue.push(nx.id);
    }
  }
  // Append anything stranded by a cycle, ordered by x.
  for (const n of [...nodes].sort(byX)) if (!seen.has(n.id)) out.push(n);
  return out;
}

/** The workflow's own steps in run order (a block counts as one; the steps
 *  inside a block are ordered by the block, never by the wires). */
export function orderedSteps(nodes: Node[], edges: Edge[]): Node[] {
  const top = nodes.filter((n) => !n.parentId);
  const ids = new Set(top.map((n) => n.id));
  return topoOrder(
    top,
    edges.filter((e) => ids.has(e.source) && ids.has(e.target)),
  ).filter((n) => n.type === "step" || isBlockNode(n));
}

/* ---- Geometry ----------------------------------------------------------- */

function sizeOf(n: Node): { w: number; h: number } {
  if (isBlockNode(n)) {
    const d = n.data as { w?: number; h?: number };
    return { w: Number(d.w ?? STEP_W), h: Number(d.h ?? STEP_H) };
  }
  return { w: STEP_W, h: STEP_H };
}

/** Where a node sits on the canvas itself (a child's position is its box's
 *  plus its own). */
export function absPosition(nodes: Node[], id: string): { x: number; y: number } {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  let x = 0;
  let y = 0;
  let cur = byId.get(id);
  let hops = 0;
  while (cur && hops < 32) {
    x += cur.position.x;
    y += cur.position.y;
    cur = cur.parentId ? byId.get(cur.parentId) : undefined;
    hops += 1;
  }
  return { x, y };
}

/** The middle of a node, on the canvas itself. */
export function centerOf(nodes: Node[], id: string): { x: number; y: number } {
  const n = nodes.find((x) => x.id === id);
  const p = absPosition(nodes, id);
  if (!n) return p;
  const { w, h } = sizeOf(n);
  return { x: p.x + w / 2, y: p.y + h / 2 };
}

/** How many boxes hold `parentId`'s lists, itself included (null: 0). */
export function levelOf(nodes: Node[], parentId: string | null | undefined): number {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  let level = 0;
  let cur = parentId ? byId.get(parentId) : undefined;
  while (cur && level < 32) {
    if (isBlockNode(cur)) level += 1;
    cur = cur.parentId ? byId.get(cur.parentId) : undefined;
  }
  return level;
}

/** How many boxes deep a node is in itself: a step 0, a box 1 + the deepest
 *  box inside it. */
export function heightOf(nodes: Node[], id: string, guard = 0): number {
  const n = nodes.find((x) => x.id === id);
  if (!n || !isBlockNode(n) || guard > 32) return 0;
  let inner = 0;
  for (const kid of nodes) {
    if (kid.parentId === id) inner = Math.max(inner, heightOf(nodes, kid.id, guard + 1));
  }
  return 1 + inner;
}

/** React Flow needs every box before the steps inside it. Stable. */
export function parentsFirst(nodes: Node[]): Node[] {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const depth = (n: Node) => {
    let d = 0;
    let cur: Node | undefined = n;
    while (cur?.parentId && d < 32) {
      d += 1;
      cur = byId.get(cur.parentId);
    }
    return d;
  };
  return nodes
    .map((n, i) => ({ n, i, d: depth(n) }))
    .sort((a, b) => a.d - b.d || a.i - b.i)
    .map((x) => x.n);
}

/* ---- What may move where ----------------------------------------------- */

export const MOVE_INTO_ITSELF = "An If or a For each can't go inside itself.";
export const MOVE_TOO_DEEP =
  `Blocks go at most ${MAX_NESTING} deep (an If or a For each inside another), so it can't go there.`;

/** Why `id` may not move to `to`, in words, or null when it may. */
export function moveRefusal(nodes: Node[], id: string, to: Place): string | null {
  const n = nodes.find((x) => x.id === id);
  if (!isMovable(n)) return "Only a step, an If or a For each can be moved.";
  if (to.parentId === null) return null;
  const box = nodes.find((x) => x.id === to.parentId);
  if (!box || !isBlockNode(box)) return "Steps go inside an If or a For each.";
  if (!lanesOf(box).includes(to.branch)) return "That box has no such list.";
  if (withDescendants(nodes, id).has(box.id)) return MOVE_INTO_ITSELF;
  if (levelOf(nodes, box.id) + heightOf(nodes, id) > MAX_NESTING) return MOVE_TOO_DEEP;
  return null;
}

/** Where a node is now. */
export function placeOf(nodes: Node[], edges: Edge[], id: string): Place | null {
  const n = nodes.find((x) => x.id === id);
  if (!isMovable(n)) return null;
  if (n.parentId) {
    const branch = String((n.data as { branch?: string }).branch ?? "body");
    const index = childrenOf(nodes, n.parentId, branch).findIndex((k) => k.id === id);
    return { parentId: n.parentId, branch, index };
  }
  return { parentId: null, branch: "", index: orderedSteps(nodes, edges).findIndex((k) => k.id === id) };
}

/* ---- The one move ------------------------------------------------------- */

/** Move `id` (with everything inside it) to `to`: inside a box at `index`
 *  of that list, or at the top at `index` of the run order. `at`, for a
 *  move to the top, is where it lands on the canvas (a drag); without it the
 *  step goes just right of the box it came out of and the steps to its right
 *  move along. A refused move returns the canvas as it was (ask
 *  `moveRefusal` first to say why). Pure. */
export function moveNode(
  nodes: Node[],
  edges: Edge[],
  id: string,
  to: Place,
  at?: { x: number; y: number },
): { nodes: Node[]; edges: Edge[] } {
  if (moveRefusal(nodes, id, to)) return { nodes, edges };
  const was = nodes.find((x) => x.id === id)!;
  let links = edges.filter((e) => !isInnerEdge(e));

  // 1. Out of the chain, when it was at the top: its neighbours are linked
  //    up, as Delete does.
  if (!was.parentId) {
    const preds = links.filter((e) => e.target === id).map((e) => e.source);
    const succs = links.filter((e) => e.source === id).map((e) => e.target);
    links = links.filter((e) => e.source !== id && e.target !== id);
    for (const p of preds)
      for (const s of succs)
        if (p !== s && !links.some((e) => e.source === p && e.target === s)) links.push(mkEdge(p, s));
  }

  let next: Node[] = nodes.map((n) => ({ ...n, data: { ...n.data } }));
  const me = next.find((x) => x.id === id)!;
  const strip = (n: Node) => {
    delete n.extent;
    delete n.draggable;
  };

  if (to.parentId) {
    // 2a. Into a box: its list is renumbered with it at `index`.
    const kids = childrenOf(next, to.parentId, to.branch).filter((k) => k.id !== id);
    const k = Math.max(0, Math.min(to.index, kids.length));
    kids.splice(k, 0, me);
    me.parentId = to.parentId;
    strip(me);
    kids.forEach((kid, i) => {
      kid.data = { ...kid.data, order: i, branch: to.branch };
    });
  } else {
    // 2b. To the top: off the box, onto the canvas, into the chain.
    const fromBox = was.parentId ? nodes.find((x) => x.id === was.parentId) : undefined;
    let land = at;
    if (!land && fromBox) {
      // Just right of the outermost box it was in, at that box's height.
      let outer: Node = fromBox;
      for (let hops = 0; outer.parentId && hops < 32; hops += 1) {
        const up = nodes.find((x) => x.id === outer.parentId);
        if (!up) break;
        outer = up;
      }
      const p = absPosition(nodes, outer.id);
      const x = p.x + sizeOf(outer).w + CHAIN_GAP;
      land = { x, y: p.y };
      // What sat to its right moves along, so nothing lands on top of it.
      next = next.map((n) =>
        !n.parentId && n.id !== id && n.position.x >= x
          ? { ...n, position: { x: n.position.x + STEP_W + CHAIN_GAP, y: n.position.y } }
          : n,
      );
    }
    const moved = next.find((x) => x.id === id)!;
    if (land) moved.position = { x: land.x, y: land.y };
    else if (was.parentId) moved.position = absPosition(nodes, id);
    delete moved.parentId;
    strip(moved);
    const { branch: _b, order: _o, ...rest } = moved.data as Record<string, unknown>;
    moved.data = rest;
    // Linked in after the step now at `index - 1` (the start at 0): what
    // that one led to, this one leads to.
    const order = orderedSteps(next, links).filter((n) => n.id !== id);
    const k = Math.max(0, Math.min(to.index, order.length));
    const prev = k === 0 ? "trigger" : order[k - 1].id;
    const outs = links.filter((e) => e.source === prev).map((e) => e.target);
    links = links.filter((e) => e.source !== prev);
    links.push(mkEdge(prev, id));
    for (const t of outs) if (t !== id && !links.some((e) => e.source === id && e.target === t)) links.push(mkEdge(id, t));
  }

  // 3. Laid out again; nothing inside a box keeps a link of its own.
  next = layoutBlocks(parentsFirst(next));
  const inside = new Set(next.filter((n) => n.parentId).map((n) => n.id));
  links = links.filter((e) => !inside.has(e.source) && !inside.has(e.target));
  return { nodes: next, edges: [...links, ...innerEdges(next)] };
}

/* ---- A drag: where it landed ------------------------------------------- */

const LANE_LABEL = 22;
const GAP = 24;

/** The box list a node dropped with its middle at `point` goes into: the
 *  deepest box under that point (never the node itself or a box inside it),
 *  the lane under it (an If's Then or Otherwise), and its place in that list
 *  by how far right it is. Null: it landed on no box. */
export function dropPlace(nodes: Node[], id: string, point: { x: number; y: number }): Place | null {
  const mine = withDescendants(nodes, id);
  let best: { box: Node; level: number; top: number } | null = null;
  for (const box of nodes) {
    if (!isBlockNode(box) || mine.has(box.id)) continue;
    const p = absPosition(nodes, box.id);
    const { w, h } = sizeOf(box);
    if (point.x < p.x || point.x > p.x + w || point.y < p.y || point.y > p.y + h) continue;
    const level = levelOf(nodes, box.id);
    if (!best || level > best.level) best = { box, level, top: p.y };
  }
  if (!best) return null;
  const { box } = best;
  let branch = "body";
  if (box.type === "if") {
    const d = box.data as { laneTops?: Record<string, number> };
    const elseTop = Number(d.laneTops?.else ?? Infinity);
    branch = point.y - best.top >= elseTop - LANE_LABEL - GAP / 2 ? "else" : "then";
  }
  const kids = childrenOf(nodes, box.id, branch).filter((k) => k.id !== id);
  const index = kids.filter((k) => centerOf(nodes, k.id).x < point.x).length;
  return { parentId: box.id, branch, index };
}

/** For a node dropped on no box: its place at the top, by how far right it
 *  landed among the steps of the run order. */
export function topIndexAt(nodes: Node[], edges: Edge[], id: string, x: number): number {
  return orderedSteps(nodes, edges).filter((n) => n.id !== id && centerOf(nodes, n.id).x < x).length;
}

/* ---- The keyboard: the same moves from the panel ----------------------- */

export interface MoveChoice {
  key: string;
  label: string;
  place: Place;
}

export interface MoveChoices {
  earlier: Place | null;
  later: Place | null;
  /** Out of the box it is in, to just after that box. */
  out: { place: Place; boxName: string } | null;
  /** Every list of every box it may go into (at the end of that list). */
  into: MoveChoice[];
}

const nameOf = (n: Node) => String((n.data as { name?: string }).name ?? "").trim();

/** What the panel offers for `id`: the moves a drag can make, as presses. */
export function moveChoices(nodes: Node[], edges: Edge[], id: string): MoveChoices {
  const none: MoveChoices = { earlier: null, later: null, out: null, into: [] };
  const n = nodes.find((x) => x.id === id);
  const here = placeOf(nodes, edges, id);
  if (!isMovable(n) || !here) return none;
  const out: MoveChoices = { ...none, into: [] };
  if (n.parentId) {
    const count = childrenOf(nodes, n.parentId, here.branch).length;
    if (here.index > 0) out.earlier = { ...here, index: here.index - 1 };
    if (here.index < count - 1) out.later = { ...here, index: here.index + 1 };
    const box = nodes.find((x) => x.id === n.parentId)!;
    const boxPlace = placeOf(nodes, edges, box.id);
    if (boxPlace) out.out = { place: { ...boxPlace, index: boxPlace.index + 1 }, boxName: nameOf(box) };
  }
  for (const box of nodes) {
    if (!isBlockNode(box)) continue;
    for (const lane of lanesOf(box)) {
      if (box.id === n.parentId && lane === here.branch) continue;
      const end = childrenOf(nodes, box.id, lane).filter((k) => k.id !== id).length;
      const place = { parentId: box.id, branch: lane, index: end };
      if (moveRefusal(nodes, id, place)) continue;
      const name = nameOf(box) || (box.type === "if" ? "If" : "For each");
      const label =
        box.type === "if" ? `${name} · ${lane === "then" ? THEN_WORD : OTHERWISE_WORD}` : name;
      out.into.push({ key: `${box.id}:${lane}`, label, place });
    }
  }
  return out;
}

/* ---- A new box from the add menu --------------------------------------- */

/** "If", "If 2", … : a name no step of the workflow has yet (a box's steps
 *  are kept under its name, so two boxes of one name would clash). */
export function freshBlockName(nodes: Node[], kind: "if" | "for_each"): string {
  const base = kind === "if" ? "If" : "For each";
  const taken = new Set(nodes.filter(isMovable).map(nameOf));
  if (!taken.has(base)) return base;
  let k = 2;
  while (taken.has(`${base} ${k}`)) k += 1;
  return `${base} ${k}`;
}

/** A new, empty If or For each: at the end of the run order, or at `into`
 *  (a box's list) when one is given. `refused` says why it could not go
 *  there; the canvas is then as it was. Pure. */
export function addBlockNode(
  nodes: Node[],
  edges: Edge[],
  kind: "if" | "for_each",
  id: string,
  into: Place | null,
): { nodes: Node[]; edges: Edge[]; refused?: string } {
  const order = orderedSteps(nodes, edges);
  const last = order[order.length - 1] ?? nodes.find((n) => n.id === "trigger");
  const lastW = last ? sizeOf(last).w : 0;
  const node: Node = {
    id,
    type: kind === "if" ? "if" : "each",
    position: last
      ? { x: last.position.x + lastW + CHAIN_GAP, y: last.type === "trigger" ? last.position.y - 20 : last.position.y }
      : { x: 320, y: 148 },
    data: {
      name: freshBlockName(nodes, kind),
      kind,
      agent: "builder",
      task: "",
      on_failure: "halt",
      condition: {},
      over: {},
    },
  };
  const laid = layoutBlocks([...nodes, node]);
  const linked = last ? [...edges, mkEdge(last.id, id)] : [...edges];
  if (!into) return { nodes: laid, edges: linked };
  const refused = moveRefusal(laid, id, into);
  if (refused) return { nodes, edges, refused };
  return moveNode(laid, linked, id, into);
}
