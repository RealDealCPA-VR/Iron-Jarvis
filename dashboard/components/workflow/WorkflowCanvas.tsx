"use client";

// n8n-style visual workflow editor built on React Flow (@xyflow/react).
//
// A Trigger start node feeds a left-to-right chain of Step nodes (each step =
// {name, agent, task}). Edges are animated for the "moving pieces" feel. The
// toolbar adds/edits/deletes steps and runs the workflow against the daemon's
// POST /workflows/run, serializing nodes in topological order.

import { useCallback, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import {
  ReactFlow,
  ReactFlowProvider,
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  MarkerType,
  addEdge,
  useNodesState,
  useEdgesState,
  useReactFlow,
  type Node,
  type Edge,
  type Connection,
  type DefaultEdgeOptions,
  type NodeChange,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";

import Link from "next/link";
import {
  Workflow,
  Play,
  Plus,
  CircleCheck,
  CircleX,
  Circle,
  MinusCircle,
  Loader2,
  Ban,
  ChevronRight,
  FolderOpen,
  ChevronDown,
  Save,
  RefreshCw,
  CalendarClock,
  CopyPlus,
  MessageCircleQuestion,
  Hourglass,
  TriangleAlert,
  X,
  Info,
} from "lucide-react";
import { get, post, patch, del, ApiError } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { hasOpenModal } from "@/components/Modal";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import {
  WORKFLOW_RUN_TERMINAL,
  type WorkflowRun,
  type WorkflowStep,
} from "@/lib/types";
import {
  Badge,
  ConfirmButton,
  OfflineHint,
  ErrorNote,
  SuccessNote,
  LoaderInline,
} from "@/components/ui";
import { StepNode } from "./StepNode";
import { WAIT_KIND, WAIT_POLL_MS, WAITING_UNTIL, waitingUntilLine } from "./wait";
import { TriggerNode } from "./TriggerNode";
import { NodeInspector } from "./NodeInspector";
import { EachNode, type BlockNodeData } from "./EachNode";
import { IfNode } from "./IfNode";
import { BlockInspector } from "./BlockInspector";
import { BlockRunDetail } from "./BlockRunDetail";
import { MoveControls } from "./MoveControls";
import {
  addBlockNode,
  absPosition,
  centerOf,
  dropPlace,
  mkEdge,
  moveChoices,
  moveNode,
  moveRefusal,
  orderedSteps,
  topIndexAt,
  topoOrder,
  type Place,
} from "./moves";
import {
  BLOCK_META,
  BLOCK_NODE_TYPE,
  STEP_W,
  blockStatus,
  childrenOf,
  countSteps,
  hasAgentInside,
  innerEdges,
  isBlockKind,
  isBlockNode,
  isInnerEdge,
  itemRows,
  layoutBlocks,
  stepsWords,
  tookWords,
  withDescendants,
  type BlockKind,
  type ItemRow,
} from "./blocks";
import { stepProblemOf } from "@/lib/workflowStepProblems";
import { useRecordChanged, RECORD_KEY_PREFIXES } from "@/lib/recordChanged";
import { TriggerInspector } from "./TriggerInspector";
import { useCanvasColors } from "./useCanvasColorMode";
import {
  WF_GHOST,
  WF_GHOST_DANGER_SM,
  WF_GHOST_ON_SM,
  WF_ICON_GHOST,
  WF_POPOVER,
} from "./calm";
import {
  announceWorkflowsChanged,
  WORKFLOWS_LIST_EVENT,
  type WorkflowsListDetail,
} from "./SavedWorkflows";
import {
  agentMeta,
  type StepExpect,
  type StepNodeData,
  type WorkflowDef,
} from "./agents";

/* nodeTypes / edge defaults must be stable references (defined at module scope).
   Idea 09 (09-a): "each" and "if" are the two blocks, container nodes whose
   steps are child nodes (components/workflow/blocks.ts). */
const nodeTypes = { trigger: TriggerNode, step: StepNode, each: EachNode, if: IfNode };

/* The wires take the theme's own main colour (v1.317.0; they were always
   cyan). v1.313.0 found #22d3ee at 1.8:1 on the light canvas — the light
   themes' main colour is a deep ink by construction (>= 4.5:1, lib/
   themePalette.ts and the theme tests), so it reads there too. React Flow
   merges these options into every edge AT RENDER, so a new object re-inks the
   edges already on the canvas. Literal hex on purpose: the marker's colour
   becomes part of its SVG id, and a var() would put spaces and parentheses
   into an id. */
function edgeOptionsFor(ink: string): DefaultEdgeOptions {
  return {
    animated: true,
    style: { stroke: ink, strokeWidth: 2 },
    markerEnd: { type: MarkerType.ArrowClosed, color: ink, width: 18, height: 18 },
  };
}

/* ---- Seed: Trigger → Gather → Draft → Review ----------------------------- */

function mkStep(
  id: string,
  name: string,
  agent: string,
  task: string,
  x: number,
  y: number,
  tool?: string | null,
): Node {
  return {
    id,
    type: "step",
    position: { x, y },
    data: { name, agent, task, tool: tool ?? null },
  };
}
const SEED_NODES: Node[] = [
  {
    id: "trigger",
    type: "trigger",
    position: { x: 40, y: 168 },
    data: { label: "Manual run" },
    deletable: false,
  },
  mkStep("s1", "Gather", "planner", "Gather the context and requirements needed for the task.", 320, 148),
  mkStep("s2", "Draft", "builder", "Draft an initial implementation from the gathered context.", 600, 148),
  mkStep("s3", "Review", "reviewer", "Review the draft for correctness and quality; flag any fixes.", 880, 148),
];
const SEED_EDGES: Edge[] = [mkEdge("trigger", "s1"), mkEdge("s1", "s2"), mkEdge("s2", "s3")];

/** v1.314.0: the starter's name, and run()'s fallback for a blank name. */
const EXAMPLE_NAME = "Example workflow";
const UNTITLED_NAME = "Untitled workflow";

/* ---- Rebuild a node graph from saved steps (Load) ------------------------ */

const STEP_X0 = 320; // first step x (matches the seed layout)
const STEP_DX = 280; // left-to-right spacing
const STEP_Y = 148;

/** The ONE canvas step shape (v1.170.0): the shared WorkflowStep from
 *  lib/types plus the optional `expect` checks (engine v1.170.0 — not yet on
 *  the shared type). Replaces the local RawStep duplicate. */
export type CanvasStep = WorkflowStep & {
  expect?: StepExpect | null;
};

/** One saved step as canvas nodes: the step itself, and for an If or a For
 *  each (idea 09) the steps inside it as child nodes (`parentId`, their list
 *  in `branch`, their place in it in `order`), positioned later by
 *  blocks.layoutBlocks. */
function stepNodes(
  s: CanvasStep,
  id: string,
  order: number,
  parentId?: string,
  branch?: string,
): Node[] {
  const kind = String(s.kind ?? "agent");
  // A step inside a block sits in its box at its place in the list; it can
  // be dragged out, along or into another box (09-b, components/workflow/
  // moves.ts), so it is not held inside its box.
  const inside = parentId ? { parentId } : {};
  const placed = parentId ? { order, branch } : {};
  if (isBlockKind(kind)) {
    const node: Node = {
      id,
      type: BLOCK_NODE_TYPE[kind],
      position: { x: 0, y: 0 },
      data: {
        name: s.name?.trim() || (kind === "if" ? "If" : "For each"),
        kind,
        agent: String(s.agent || "builder"),
        task: s.task ?? "",
        on_failure: s.on_failure ?? "halt",
        condition: s.condition && typeof s.condition === "object" ? s.condition : {},
        over: s.over && typeof s.over === "object" ? s.over : {},
        ...(s.max_items != null ? { max_items: s.max_items } : {}),
        ...(s.parallel != null ? { parallel: s.parallel } : {}),
        ...placed,
      },
      ...inside,
    };
    const out: Node[] = [node];
    const lists: [string, CanvasStep[]][] =
      kind === "if"
        ? [["then", s.steps ?? []], ["else", s.else_steps ?? []]]
        : [["body", s.steps ?? []]];
    for (const [lane, list] of lists) {
      (Array.isArray(list) ? list : []).forEach((c, k) =>
        out.push(...stepNodes(c, `${id}.${lane[0]}${k + 1}`, k, id, lane)),
      );
    }
    return out;
  }
  // Preserve the saved agent verbatim (built-in OR dynamic) — never coerce an
  // unknown agent to "builder"; the inspector renders it as-is.
  const agent = String(s.agent || "builder");
  const node = mkStep(id, s.name?.trim() || `Step ${order + 1}`, agent, s.task ?? "", 0, 0, s.tool ?? null);
  // v1.121.0 fields ride node data verbatim — the editor must never
  // silently strip a kind/gate/group off a def it re-saves.
  node.data = {
    ...node.data,
    kind: s.kind ?? "agent",
    on_failure: s.on_failure ?? "halt",
    group: s.group ?? null,
    args: s.args && typeof s.args === "object" ? s.args : {},
    message: s.message ?? "",
    // v1.170.0: `expect` rides through load → edit → save untouched (null
    // when absent so the serializer knows to omit the key entirely).
    expect: s.expect && typeof s.expect === "object" ? s.expect : null,
    // Idea 09 (09-c): a Wait until's three fields ride the same way.
    ...(kind === WAIT_KIND
      ? {
          until: s.until && typeof s.until === "object" ? s.until : {},
          ...(s.timeout_minutes != null ? { timeout_minutes: s.timeout_minutes } : {}),
          ...(s.on_timeout ? { on_timeout: s.on_timeout } : {}),
        }
      : {}),
    ...placed,
  };
  return [Object.assign(node, inside)];
}

/** Turn a saved `[{name,agent,task}]` list into a Trigger → step₁ → … chain
 *  laid out left-to-right, mirroring the seed graph's geometry. An If or a
 *  For each (idea 09) is a box with its steps inside; the next step starts
 *  after the box. */
export function buildGraph(steps: CanvasStep[]): { nodes: Node[]; edges: Edge[] } {
  let nodes: Node[] = [
    {
      id: "trigger",
      type: "trigger",
      position: { x: 40, y: 168 },
      data: { label: "Manual run" },
      deletable: false,
    },
  ];
  const edges: Edge[] = [];
  let prev = "trigger";
  steps.forEach((s, i) => {
    const id = `s${i + 1}`;
    nodes.push(...stepNodes(s, id, i));
    edges.push(mkEdge(prev, id));
    prev = id;
  });
  nodes = layoutBlocks(nodes);
  // Left to right: a plain step every STEP_DX (as before); a box takes its
  // own width plus the same gap.
  let x = STEP_X0;
  nodes = nodes.map((n) => {
    if (n.parentId || n.id === "trigger") return n;
    const placed = { ...n, position: { x, y: STEP_Y } };
    const w = isBlockNode(n) ? Number((n.data as BlockNodeData).w ?? STEP_W) : STEP_W;
    x += w + (STEP_DX - STEP_W);
    return placed;
  });
  return { nodes, edges: [...edges, ...innerEdges(nodes)] };
}

/** Parse a `steps_json` string into a CanvasStep[] (tolerant of bad data). */
export function parseSteps(stepsJson: string | undefined | null): CanvasStep[] {
  try {
    const parsed = JSON.parse(stepsJson || "[]");
    return Array.isArray(parsed) ? (parsed as CanvasStep[]) : [];
  } catch {
    return [];
  }
}

/* ---- Run order: topoOrder and orderedSteps live in moves.ts (09-b) ------- */

/* ---- ONE serializer (v1.170.0) ------------------------------------------- */

/** The single graph → steps serializer, used by BOTH save() and run() (they
 *  used to hold divergent inline copies). Emits exactly the pre-v1.170.0 nine
 *  fields; `expect` is added ONLY when it carries a non-empty check AND the
 *  step is an agent/tool kind — the same gate the inspector's "Prove it"
 *  section and the engine itself apply. Without the kind gate, an agent step
 *  given a `files` expect and then switched to Notify kept an INVISIBLE check
 *  (the inspector only renders expect for agent/tool) that the engine fails
 *  deterministically on every run ("'files' expectations need an agent or
 *  tool step"), with no UI path to remove it. Defs that never used expect
 *  serialize byte-identically to before. */
export function stepsFromGraph(nodes: Node[], edges: Edge[]): CanvasStep[] {
  return orderedSteps(nodes, edges).map((n, i) => serializeNode(n, nodes, i));
}

/** One node as a saved step. An If or a For each (idea 09) carries its
 *  condition or list, its limits, and the steps inside it (by `branch` and
 *  `order`, never by where the boxes sit). */
function serializeNode(n: Node, nodes: Node[], i: number): CanvasStep {
  if (isBlockNode(n)) {
    const d = n.data as BlockNodeData & { agent?: string; task?: string };
    const kind = n.type === "if" ? "if" : "for_each";
    const kids = (lane: string) =>
      childrenOf(nodes, n.id, lane).map((c, k) => serializeNode(c, nodes, k));
    const step: CanvasStep = {
      name: d.name?.trim() || (kind === "if" ? "If" : "For each"),
      agent: d.agent ?? "builder",
      task: (d.task ?? "").trim(),
      tool: null,
      kind,
      on_failure: d.on_failure ?? "halt",
      group: null,
      args: {},
      message: "",
    };
    if (kind === "if") {
      step.condition = (d.condition ?? {}) as CanvasStep["condition"];
      step.steps = kids("then");
      step.else_steps = kids("else");
    } else {
      step.over = (d.over ?? {}) as CanvasStep["over"];
      step.steps = kids("body");
      if (d.max_items != null) step.max_items = d.max_items;
      if (d.parallel != null) step.parallel = d.parallel;
    }
    return step;
  }
  {
    const d = n.data as StepNodeData;
    const kind = d.kind ?? "agent";
    const step: CanvasStep = {
      name: d.name?.trim() || `step-${i + 1}`,
      agent: d.agent,
      task: (d.task ?? "").trim(),
      tool: d.tool ?? null,
      kind,
      on_failure: d.on_failure ?? "halt",
      group: d.group ?? null,
      args: d.args ?? {},
      message: d.message ?? "",
    };
    if (kind === WAIT_KIND) {
      // 09-c: what it waits for, its limit and what happens after it; a
      // wait has no group (the save check refuses one).
      step.until = d.until && typeof d.until === "object" ? d.until : {};
      if (d.timeout_minutes != null) step.timeout_minutes = d.timeout_minutes;
      if (d.on_timeout) step.on_timeout = d.on_timeout;
      step.group = null;
    }
    if (kind === "agent" || kind === "tool") {
      const files = (d.expect?.files ?? []).filter((f) => f && f.trim());
      const contains = (d.expect?.summary_contains ?? []).filter(
        (s) => s && s.trim(),
      );
      if (files.length || contains.length) {
        step.expect = {
          ...(files.length ? { files } : {}),
          ...(contains.length ? { summary_contains: contains } : {}),
        };
      }
    }
    return step;
  }
}

/** Idea 09 (09-a): a new Agent step inside a block, in `branch` ("body" for
 *  a For each, "then" / "else" for an If), right after `after` (a step
 *  already in that list) or at the end. The box grows to fit. Pure. */
export function addStepInside(
  nodes: Node[],
  blockId: string,
  branch: string,
  id: string,
  after?: string,
): Node[] {
  const kids = childrenOf(nodes, blockId, branch);
  const at = after ? kids.findIndex((k) => k.id === after) + 1 : kids.length;
  const count = nodes.filter((n) => n.type === "step").length;
  const node = mkStep(id, `Step ${count + 1}`, "builder", "", 0, 0);
  node.parentId = blockId;
  node.data = {
    ...node.data,
    kind: "agent",
    on_failure: "halt",
    group: null,
    args: {},
    message: "",
    expect: null,
    branch,
    // Between the step it follows and the next; layoutBlocks renumbers.
    order: (at > 0 ? at : 0) - 0.5,
  };
  return layoutBlocks([...nodes, node]);
}

/** The `{{names}}` a step at `nodeId` may read, for the If's value box:
 *  the workflow's earlier steps (and their data), and inside a For each its
 *  item. Earlier = before the block it sits in, or before it in its list. */
export function namesBefore(nodes: Node[], edges: Edge[], nodeId: string): string[] {
  const out: string[] = [];
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const chain: Node[] = [];
  let cur = byId.get(nodeId);
  while (cur) {
    chain.push(cur);
    cur = cur.parentId ? byId.get(cur.parentId) : undefined;
  }
  const top = chain[chain.length - 1];
  for (const n of orderedSteps(nodes, edges)) {
    if (n.id === top?.id) break;
    const nm = String((n.data as { name?: string }).name ?? "").trim();
    if (nm) out.push(`{{${nm}}}`, `{{${nm}.data}}`);
  }
  for (let k = chain.length - 1; k > 0; k -= 1) {
    const block = chain[k];
    const inner = chain[k - 1];
    if (block.type === "each") out.push("{{item}}", "{{item.name}}", "{{index}}");
    const lane = String((inner.data as { branch?: string }).branch ?? "body");
    for (const sib of childrenOf(nodes, block.id, lane)) {
      if (sib.id === inner.id) break;
      const nm = String((sib.data as { name?: string }).name ?? "").trim();
      if (nm) out.push(`{{${nm}}}`, `{{${nm}.data}}`);
    }
  }
  return Array.from(new Set(out));
}

/* ---- DAG honesty (v1.170.0) ---------------------------------------------- */

/** Why a new edge must be refused, or null when it may be drawn. The engine
 *  runs ONE linear chain (parallelism = adjacent steps sharing a group; two
 *  paths = an If, idea 09), so a second outgoing edge draws a fork that will
 *  never run as drawn. Re-drawing an existing edge is a no-op (addEdge
 *  dedupes) and is not refused. A step INSIDE an If or a For each is not
 *  wired by hand: its box runs its steps in the order shown (`nodes`, when
 *  given, says which nodes those are). */
export function connectionRefusal(edges: Edge[], c: Connection, nodes?: Node[]): string | null {
  if (!c.source || !c.target) return null;
  if (c.source === c.target) return "A step can't feed itself.";
  if (nodes?.some((n) => (n.id === c.source || n.id === c.target) && n.parentId)) {
    return "Steps inside an If or a For each run in the order shown in their box, so they are not linked by hand.";
  }
  const other = edges.some(
    (e) => e.source === c.source && e.target !== c.target && !isInnerEdge(e),
  );
  if (other) {
    return (
      "One outgoing link per step: steps run one after another. " +
      "To choose between two paths, use an If. To run steps at the same time, give adjacent steps the same Parallel group."
    );
  }
  return null;
}

/** Node ids whose parallel group is SPLIT in serialized order (members not
 *  adjacent): the engine batches only consecutive same-group steps, so a split
 *  group silently degrades to separate batches — surface it on the cards. */
export function splitGroupNodeIds(nodes: Node[], edges: Edge[]): Set<string> {
  const steps = orderedSteps(nodes, edges);
  const positions = new Map<string, { ids: string[]; indices: number[] }>();
  steps.forEach((n, i) => {
    const g = ((n.data as StepNodeData).group ?? "").trim();
    if (!g) return;
    const entry = positions.get(g) ?? { ids: [], indices: [] };
    entry.ids.push(n.id);
    entry.indices.push(i);
    positions.set(g, entry);
  });
  const out = new Set<string>();
  for (const { ids, indices } of positions.values()) {
    if (ids.length < 2) continue;
    const span = Math.max(...indices) - Math.min(...indices) + 1;
    if (span !== ids.length) for (const id of ids) out.add(id);
  }
  return out;
}

/* ---- Rename (PATCH, contract 3) + run body ------------------------------- */

/** Rename a SAVED def in place via PATCH /workflows/{name} — moves the pin
 *  row server-side and migrates the locally-saved layout — instead of forking
 *  a second row. Returns false when the old row no longer exists (404): the
 *  caller's plain save is then the correct outcome. 409 (name taken) and every
 *  other failure propagate for honest surfacing. */
export async function renameSavedDef(
  oldName: string,
  newName: string,
): Promise<boolean> {
  try {
    await patch(`/workflows/${encodeURIComponent(oldName)}`, {
      new_name: newName,
    });
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) return false;
    throw err;
  }
  try {
    const raw = localStorage.getItem(layoutKey(oldName));
    if (raw != null) {
      localStorage.setItem(layoutKey(newName), raw);
      localStorage.removeItem(layoutKey(oldName));
    }
  } catch {
    /* ignore (private mode / quota) */
  }
  return true;
}

/** Build the POST /workflows/run body. The loaded def's project pin is
 *  PRESERVED explicitly (contract 1: an explicit project_id wins) — without it
 *  a rename-then-run loses the pin because the server can only inherit by
 *  name. The key is OMITTED when there is no pin: sending "" would force an
 *  unpinned run, which is not the same thing. */
export function buildRunBody(
  name: string,
  steps: CanvasStep[],
  loadedPin: string | null,
): { name: string; steps: CanvasStep[]; project_id?: string } {
  const body: { name: string; steps: CanvasStep[]; project_id?: string } = {
    name,
    steps,
  };
  if (loadedPin) body.project_id = loadedPin;
  return body;
}

/* ---- Layout persistence (node positions per workflow name) --------------- */

const layoutKey = (name: string) => `ij.wf.layout.${name}`;

/** Persist each node's position so a reload/Load doesn't reset a hand-tuned
 *  layout back to the auto left-to-right chain. 09-b: kept under the ids a
 *  Load gives (`s1`, `s2`, … in run order: buildGraph), so a step moved in
 *  or out of a box, or a box added, never hands its place to another box
 *  after a reload; a step inside a box is placed by its box, not kept. */
export function layoutForSave(nodes: Node[], edges: Edge[]): Record<string, { x: number; y: number }> {
  const pos: Record<string, { x: number; y: number }> = {};
  const trigger = nodes.find((n) => n.id === "trigger");
  if (trigger) pos.trigger = { x: trigger.position.x, y: trigger.position.y };
  orderedSteps(nodes, edges).forEach((n, i) => {
    pos[`s${i + 1}`] = { x: n.position.x, y: n.position.y };
  });
  return pos;
}

function saveLayout(name: string, nodes: Node[], edges: Edge[]) {
  if (!name) return;
  try {
    const pos = layoutForSave(nodes, edges);
    localStorage.setItem(layoutKey(name), JSON.stringify(pos));
  } catch {
    /* ignore (private mode / quota) */
  }
}

function loadLayout(name: string): Record<string, { x: number; y: number }> | null {
  try {
    const raw = localStorage.getItem(layoutKey(name));
    if (!raw) return null;
    const p = JSON.parse(raw);
    return p && typeof p === "object" && !Array.isArray(p) ? p : null;
  } catch {
    return null;
  }
}

/** Overlay saved positions onto a freshly-built graph (ids are deterministic:
 *  trigger, s1, s2, …), leaving edges — rebuilt from step order — untouched. */
function applyLayout(
  nodes: Node[],
  layout: Record<string, { x: number; y: number }> | null,
): Node[] {
  if (!layout) return nodes;
  return nodes.map((n) => {
    // A step inside a block sits where its box puts it (blocks.layoutBlocks).
    if (n.parentId) return n;
    const p = layout[n.id];
    return p && typeof p.x === "number" && typeof p.y === "number"
      ? { ...n, position: { x: p.x, y: p.y } }
      : n;
  });
}

/* ---- Live run: derive per-step chips from a run record ------------------- */

// v1.170.0: the shared WORKFLOW_RUN_TERMINAL (lib/types) replaced the local
// copy — `waiting` (parked on an ask) and `resuming` are NOT terminal; the
// poll continues through both.

interface StepOutput {
  session_id?: string | null;
  status?: string;
  summary?: string;
  tool?: string | null;
}

interface RunStepView {
  name: string;
  agent?: string;
  status: string;
  summary?: string;
  session_id?: string | null;
  /** Idea 09: an If or a For each, with what it did (rows, the path taken). */
  kind?: string;
  rows?: ItemRow[];
  took?: string;
}

/** Parse an `outputs_json` object string into a stepName → output map. */
function parseOutputs(json: unknown): Record<string, StepOutput> {
  try {
    const p = JSON.parse(String(json ?? "{}"));
    return p && typeof p === "object" && !Array.isArray(p) ? p : {};
  } catch {
    return {};
  }
}

/** The parked ask (v1.170.0): what a `waiting` run is waiting FOR. Parsed from
 *  `waiting_json` ({index, step, question, options?} — workflows/engine.py);
 *  null unless the run's status is exactly "waiting". Corrupt JSON still
 *  returns an honest generic ask — the run IS parked either way. */
export interface WaitingAsk {
  index: number;
  step: string;
  question: string;
  options: string[];
}

export function parseWaiting(run: WorkflowRun): WaitingAsk | null {
  if (String(run.status ?? "") !== "waiting") return null;
  const fallback: WaitingAsk = {
    index: -1,
    step: "",
    question: "This run needs your answer.",
    options: [],
  };
  try {
    const w = JSON.parse(String((run as { waiting_json?: string }).waiting_json || "{}"));
    if (!w || typeof w !== "object" || Array.isArray(w)) return fallback;
    return {
      index: Number.isInteger(w.index) ? (w.index as number) : -1,
      step: typeof w.step === "string" ? w.step : "",
      question:
        typeof w.question === "string" && w.question.trim()
          ? w.question
          : fallback.question,
      options: Array.isArray(w.options)
        ? (w.options as unknown[]).filter((o): o is string => typeof o === "string")
        : [],
    };
  } catch {
    return fallback;
  }
}

/** Merge the ordered steps_json with the live outputs_json into one view list.
 *  While the run is active, the first step lacking an output entry is the one
 *  currently "running"; later un-entered steps are "pending". A `waiting` run
 *  is NOT running — the parked ask step is "waiting" (on you), never "running"
 *  (v1.170.0: labelling a parked run "running" was a lie about who's working). */
export function runStepViews(run: WorkflowRun): RunStepView[] {
  const steps = parseSteps((run as { steps_json?: string }).steps_json);
  const outputs = parseOutputs((run as { outputs_json?: string }).outputs_json);
  const waiting = parseWaiting(run);
  const active = !WORKFLOW_RUN_TERMINAL.has(String(run.status ?? ""));
  // Idea 09: an ask INSIDE a block parks the run with a path-qualified step
  // ("Each file/3/Ask"); its block (by index) is the step waiting on you.
  const namedParked = waiting
    ? steps.some((s, i) => (s.name?.trim() || `step-${i + 1}`) === waiting.step)
    : false;
  let liveAssigned = false;
  return steps.map((s, i) => {
    const nm = s.name?.trim() || `step-${i + 1}`;
    const out = outputs[nm];
    const kind = String(s.kind ?? "agent");
    const block = isBlockKind(kind)
      ? { kind, rows: itemRows(out), took: tookWords(out) }
      : {};
    let status: string;
    if (
      waiting &&
      !liveAssigned &&
      isBlockKind(kind) &&
      !namedParked &&
      waiting.step.includes("/") &&
      i === waiting.index &&
      (!out?.status || out.status === "running")
    ) {
      status = "waiting";
      liveAssigned = true;
    } else if (out?.status) status = blockStatus(out.status, !active);
    else if (waiting) {
      // Exactly ONE parked step: matched by name, else by index, else the
      // first output-less step (corrupt waiting_json). The rest are pending.
      const parked = waiting.step
        ? nm === waiting.step
        : waiting.index >= 0
          ? i === waiting.index
          : !liveAssigned;
      if (parked && !liveAssigned) {
        status = "waiting";
        liveAssigned = true;
      } else status = "pending";
    } else if (active && !liveAssigned && String(run.status ?? "") !== WAITING_UNTIL) {
      // 09-c: a run waiting until something runs no step meanwhile.
      status = "running";
      liveAssigned = true;
    } else status = "pending";
    // 09-c: the step a run waits on reads "Waiting" (it carries on by
    // itself), never "waiting on you".
    if (status === "waiting" && String(run.status ?? "") === WAITING_UNTIL) status = WAITING_UNTIL;
    return {
      name: nm,
      agent: s.agent,
      status,
      summary: out?.summary,
      session_id: out?.session_id,
      ...block,
    };
  });
}

/* v1.329.0 (calm chat wave 9, K3): tone tokens, which every theme re-inks for
   itself (Daylight included), instead of literal emerald / amber / rose. */
const CHIP_TONE: Record<string, string> = {
  completed: "border-tone-success/30 bg-tone-success/10 text-tone-success",
  running: "border-accent/40 bg-accent/10 text-accent-soft animate-pulse",
  waiting: "border-tone-warn/30 bg-tone-warn/10 text-tone-warn",
  // 09-c: waiting until something, by itself — calm, never amber.
  waiting_until: "border-accent/30 bg-accent/10 text-accent-soft",
  failed: "border-tone-danger/30 bg-tone-danger/10 text-tone-danger",
  skipped: "border-white/[0.08] text-zinc-500",
  pending: "border-white/[0.08] text-zinc-500",
};

function ChipIcon({ status }: { status: string }) {
  if (status === "completed") return <CircleCheck size={12} />;
  if (status === "failed") return <CircleX size={12} />;
  if (status === "running") return <Loader2 size={12} className="animate-spin" />;
  if (status === "waiting") return <MessageCircleQuestion size={12} />;
  if (status === WAITING_UNTIL) return <Hourglass size={12} />;
  if (status === "skipped") return <MinusCircle size={12} />;
  return <Circle size={12} />;
}

/** The live run strip: a status header + cancel, a chip per step, an inline
 *  answer box while the run is parked on an `ask` step (v1.170.0), and an
 *  honest collapsible per-step results panel (summaries; failures in red). */
export function RunProgress({
  run,
  onCancel,
  cancelling,
  onAnswered,
}: {
  run: WorkflowRun;
  onCancel: () => void;
  cancelling: boolean;
  /** Called with the answer route's returned status so the owner can reflect
   *  the resume immediately instead of waiting a poll tick. */
  onAnswered?: (status: string) => void;
}) {
  const steps = runStepViews(run);
  const status = String(run.status ?? "running");
  const active = !WORKFLOW_RUN_TERMINAL.has(status);
  const waiting = parseWaiting(run);
  // 09-c: what a run that waits until something waits for (its own line).
  const waitLine = waitingUntilLine(run);
  // Idea 09: what each block did is read from the run's own record.
  const allOutputs = parseOutputs((run as { outputs_json?: string }).outputs_json);
  const blockDefs = new Map(
    parseSteps((run as { steps_json?: string }).steps_json)
      .filter((d) => isBlockKind(String(d.kind ?? "")))
      .map((d) => [d.name?.trim() ?? "", d] as const),
  );
  const [open, setOpen] = useState<string | null>(null);
  const hasResults = steps.some((s) => s.summary || s.status === "failed");

  /* Inline answer box state. Reset when a DIFFERENT ask parks the run (a
     later ask step must not inherit the previous conflict/error). */
  const [answerText, setAnswerText] = useState("");
  const [answering, setAnswering] = useState(false);
  const answeringRef = useRef(false);
  const answerGenRef = useRef(0);
  const mountedRef = useRef(true);
  const [answerError, setAnswerError] = useState<string | null>(null);
  const [conflicted, setConflicted] = useState(false);
  const askKey = waiting ? `${waiting.index}:${waiting.step}:${waiting.question}` : "";
  const prevAskKeyRef = useRef(askKey);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      answerGenRef.current += 1;
      answeringRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevAskKeyRef.current === askKey) return;
    prevAskKeyRef.current = askKey;
    answerGenRef.current += 1;
    answeringRef.current = false;
    setAnswerText("");
    setAnswering(false);
    setAnswerError(null);
    setConflicted(false);
  }, [askKey]);

  const submitAnswer = async (text: string) => {
    const answer = text.trim();
    const id = run.id ? String(run.id) : "";
    if (!answer || !id || answeringRef.current || answering) return;
    answeringRef.current = true;
    const mine = answerGenRef.current;
    setAnswering(true);
    setAnswerError(null);
    try {
      const res = await post<{ id: string; status?: string }>(
        `/workflows/runs/${encodeURIComponent(id)}/answer`,
        { answer },
      );
      if (!mountedRef.current || answerGenRef.current !== mine) return;
      setAnswerText("");
      onAnswered?.(String(res.status ?? "running"));
    } catch (err) {
      if (!mountedRef.current || answerGenRef.current !== mine) return;
      if (err instanceof ApiError && err.status === 409) {
        // Answered from another surface (chat card / bell) — the atomic
        // waiting→resuming claim lost. Honest note, no retry; the poll
        // lands the true state.
        setConflicted(true);
        setAnswerError(err.message);
      } else {
        setAnswerError(err instanceof ApiError ? err.message : String(err));
      }
    } finally {
      if (answerGenRef.current === mine) {
        answeringRef.current = false;
        if (mountedRef.current) setAnswering(false);
      }
    }
  };

  return (
    <div data-testid="run-progress" className="space-y-2.5">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        {/* waiting/resuming get a REAL tone (amber/cyan), not the raw slate
            fallback the generic status map would render. The calm chip
            (v1.330.0): no border, the dot carries the tone. */}
        {status === "waiting" ? (
          <Badge variant="calm" value="waiting on you" tone="amber" />
        ) : status === "resuming" ? (
          <Badge variant="calm" value="resuming" tone="cyan" />
        ) : status === WAITING_UNTIL ? (
          <Badge variant="calm" value="Waiting" tone="cyan" keepCase />
        ) : (
          <Badge variant="calm" value={status} />
        )}
        <span className="text-zinc-300">
          Run <b className="font-semibold text-zinc-100">{run.workflow_name}</b>
        </span>
        {active && <LoaderInline />}
        {active && (
          <button
            type="button"
            onClick={onCancel}
            disabled={cancelling}
            className={`ml-auto ${WF_GHOST_DANGER_SM}`}
          >
            <Ban size={13} /> {cancelling ? "Cancelling…" : "Cancel"}
          </button>
        )}
      </div>

      {/* One chip per step */}
      <div className="flex flex-wrap items-center gap-1.5">
        {steps.map((s) => (
          <span
            key={s.name}
            title={`${s.name}: ${s.status === "waiting" ? "waiting on you" : s.status === WAITING_UNTIL ? "waiting" : s.status}`}
            className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px] font-medium ${
              CHIP_TONE[s.status] ?? CHIP_TONE.pending
            }`}
          >
            <ChipIcon status={s.status} />
            <span className="max-w-[140px] truncate">{s.name}</span>
            {s.status === "waiting" && (
              <span className="shrink-0 opacity-80">· waiting on you</span>
            )}
            {/* Idea 09: a For each says how far it got ("6 of 14 done"). */}
            {s.kind === "for_each" && s.summary && s.status !== "waiting" && (
              <span data-testid="each-progress" className="max-w-[160px] shrink-0 truncate opacity-80">
                · {s.summary}
              </span>
            )}
          </span>
        ))}
      </div>

      {/* 09-c: a run waiting until something says what for, and that it
          carries on by itself (Cancel above stops it). */}
      {waitLine && (
        <p data-testid="run-wait-line" className="flex items-start gap-2 text-[13px] leading-relaxed text-zinc-300">
          <Hourglass size={14} className="mt-0.5 shrink-0 text-accent-soft" />
          <span>{waitLine} It carries on by itself.</span>
        </p>
      )}

      {/* Ask gate (v1.170.0): the run is parked on an ask step — the question
          and an inline answer box, right where the user is watching the run.
          POSTs the existing /workflows/runs/{id}/answer; a 409 (answered from
          the chat card or the bell first) surfaces honestly, never retries. */}
      {waiting && !conflicted && (
        <div data-testid="run-ask-gate" className="space-y-2">
          <p className="flex items-start gap-2 text-[13px] leading-relaxed text-tone-warn">
            <MessageCircleQuestion size={14} className="mt-0.5 shrink-0" />
            <span className="whitespace-pre-wrap">{waiting.question}</span>
          </p>
          {waiting.options.length > 0 && (
            <div className="-ml-2 flex flex-wrap gap-1">
              {waiting.options.map((o) => (
                <button
                  key={o}
                  type="button"
                  disabled={answering}
                  onClick={() => submitAnswer(o)}
                  className={WF_GHOST_ON_SM}
                >
                  {o}
                </button>
              ))}
            </div>
          )}
          <div className="flex items-center gap-2">
            <input
              value={answerText}
              onChange={(e) => setAnswerText(e.target.value)}
              onKeyDown={(e) => {
                if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                if (e.key === "Enter") submitAnswer(answerText);
              }}
              placeholder="Type your answer. The run continues from here."
              aria-label={`Answer workflow ${String(run.workflow_name ?? "")}`}
              className="field min-w-0 flex-1 text-[12px]"
            />
            <button
              type="button"
              onClick={() => submitAnswer(answerText)}
              disabled={answering || !answerText.trim()}
              className={WF_GHOST_ON_SM}
            >
              {answering ? "Sending…" : "Answer"}
            </button>
          </div>
          {answerError && (
            <p role="alert" className="text-[12px] text-tone-danger">{answerError}</p>
          )}
        </div>
      )}
      {conflicted && answerError && (
        <p data-testid="run-ask-conflict" className="text-[12px] text-tone-warn">
          Already answered elsewhere. {answerError}
        </p>
      )}

      {/* Honest per-step results (collapsible summaries; failures in red) */}
      {hasResults && (
        <div className="divide-y divide-white/[0.06]">
          {steps
            .filter((s) => s.summary || s.status === "failed")
            .map((s) => {
              const failed = s.status === "failed";
              const isOpen = open === s.name;
              return (
                <div key={s.name}>
                  <button
                    type="button"
                    onClick={() => setOpen(isOpen ? null : s.name)}
                    className="flex w-full items-center gap-2 rounded-lg px-1 py-1.5 text-left text-[12px] transition-colors hover:bg-white/[0.04]"
                  >
                    <ChevronRight
                      size={13}
                      className={`shrink-0 text-zinc-500 transition-transform ${
                        isOpen ? "rotate-90" : ""
                      }`}
                    />
                    <span
                      className={`font-medium ${failed ? "text-tone-danger" : "text-zinc-200"}`}
                    >
                      {s.name}
                    </span>
                    <Badge variant="calm" value={s.status} />
                  </button>
                  {isOpen && (
                    <p
                      className={`whitespace-pre-wrap pb-2.5 pl-6 pr-1 pt-0.5 text-[12px] leading-relaxed ${
                        failed ? "text-tone-danger" : "text-zinc-400"
                      }`}
                    >
                      {s.summary || (failed ? "Step failed." : "No summary.")}
                    </p>
                  )}
                  {isOpen && s.kind && (
                    <div className="pb-2.5 pl-6 pr-1">
                      <BlockRunDetail
                        name={s.name}
                        kind={s.kind}
                        steps={blockDefs.get(s.name)?.steps}
                        elseSteps={blockDefs.get(s.name)?.else_steps}
                        outputs={allOutputs}
                        ended={!active}
                      />
                    </div>
                  )}
                </div>
              );
            })}
        </div>
      )}
    </div>
  );
}

/* -------------------------------------------------------------------------- */

interface RunResult {
  offline?: boolean;
}

function Canvas() {
  const [nodes, setNodes, onNodesChange] = useNodesState<Node>(SEED_NODES);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>(SEED_EDGES);
  // v1.314.0 (UX wave 2): a person's name for the starter, not a slug. The
  // name is free text (sent as-is to /workflows/run, restored by Load), so
  // there is NO separate slug key — saved and loaded names must agree.
  const [name, setName] = useState(EXAMPLE_NAME);
  // The fresh canvas is an EXAMPLE, and says so until the user makes it
  // theirs: hidden on Load, on any graph edit, and once it is saved.
  const [isExample, setIsExample] = useState(true);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);
  const runningRef = useRef(false);
  const runGenRef = useRef(0);
  const cancellingRef = useRef(false);
  const defsSeqRef = useRef(0);
  const epoch = useDaemonEpoch();
  const [result, setResult] = useState<RunResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  // v1.449.0 (Wave D item 42): a save the daemon refused for ONE step — the
  // node it is about and the daemon's words, shown in that step's panel.
  const [stepProblem, setStepProblem] = useState<{ nodeId: string; words: string } | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  /* v1.170.0 — which SAVED def is on the canvas (rename + pin preservation).
     loadedName: the def's name at load time (rename PATCHes from it);
     loadedPin: its project pin, carried into every run of the edited graph. */
  const [loadedName, setLoadedName] = useState<string | null>(null);
  const [loadedPin, setLoadedPin] = useState<string | null>(null);
  const pinFetchRef = useRef<string | null>(null);

  /* v1.170.0 — DAG-honesty notice for a refused edge (inline, auto-clears). */
  const [edgeNotice, setEdgeNotice] = useState<string | null>(null);
  const edgeNoticeTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const showEdgeNotice = useCallback((msg: string) => {
    setEdgeNotice(msg);
    if (edgeNoticeTimer.current) clearTimeout(edgeNoticeTimer.current);
    edgeNoticeTimer.current = setTimeout(() => setEdgeNotice(null), 8000);
  }, []);
  useEffect(
    () => () => {
      if (edgeNoticeTimer.current) clearTimeout(edgeNoticeTimer.current);
    },
    [],
  );

  /* Live run: the polled record + a Cancel-in-flight flag + the run being
   * polled. v1.333.0: the 2 s poll runs through useVisibleInterval (it used to
   * be a bare setInterval that kept reading a run parked on an ask, for days,
   * in a minimised window): no ticks while hidden, ONE read on return, and a
   * tick never starts while the previous read is still on its way. */
  const [activeRun, setActiveRun] = useState<WorkflowRun | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [pollRunId, setPollRunId] = useState<string | null>(null);
  const pollRunRef = useRef<string | null>(null);
  const pollBusyRef = useRef(false);
  const stopPolling = useCallback(() => {
    pollRunRef.current = null;
    setPollRunId(null);
  }, []);
  const pollRun = useCallback(async () => {
    const runId = pollRunRef.current;
    if (!runId || pollBusyRef.current) return;
    pollBusyRef.current = true;
    try {
      const fresh = await get<WorkflowRun>(
        `/workflows/runs/${encodeURIComponent(runId)}`,
      );
      // A newer run (or a stop) since this read left: its answer is stale.
      if (pollRunRef.current !== runId) return;
      setActiveRun(fresh);
      if (WORKFLOW_RUN_TERMINAL.has(String(fresh.status ?? ""))) {
        stopPolling();
        setBusy(false);
        setCancelling(false);
      }
    } catch {
      // Transient fetch error (daemon busy/restarting) — keep polling.
    } finally {
      pollBusyRef.current = false;
    }
  }, [stopPolling]);
  // Unmounting mid-run tears the interval down with the component.
  // 09-c: a run that waits until something (for up to 30 days) is read once
  // a minute, not every 2 seconds.
  useVisibleInterval(
    () => void pollRun(),
    String(activeRun?.status ?? "") === WAITING_UNTIL ? WAIT_POLL_MS : 2000,
    pollRunId !== null,
  );

  /* Saved/agent-authored workflow defs for the Load ▾ dropdown. */
  const [defs, setDefs] = useState<WorkflowDef[]>([]);
  const [defsLoading, setDefsLoading] = useState(false);
  const [loadOpen, setLoadOpen] = useState(false);
  const loadRef = useRef<HTMLDivElement | null>(null);
  /** v1.316.0: a blank Save puts the cursor here, so the refusal is also the
   *  way forward (the field now reads "Untitled workflow" when blank). */
  const nameRef = useRef<HTMLInputElement | null>(null);

  const idRef = useRef(4);
  const { fitView } = useReactFlow();

  /* Keep each step card's 1-based index in sync with graph order. Re-runs only
     when the edge set or node count changes — not on every data edit. */
  useEffect(() => {
    setNodes((nds) => {
      const order = orderedSteps(nds, edges).map((n) => n.id);
      const indexById = new Map(order.map((id, i) => [id, i + 1]));
      let changed = false;
      const next = nds.map((n) => {
        if (n.type !== "step" && !isBlockNode(n)) return n;
        // Idea 09: a step inside a block is numbered within its own list
        // (blocks.layoutBlocks keeps that number).
        if (n.parentId) return n;
        const idx = indexById.get(n.id);
        if ((n.data as StepNodeData).index === idx) return n;
        changed = true;
        return { ...n, data: { ...n.data, index: idx } };
      });
      return changed ? next : nds;
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [edges, nodes.length, setNodes]);

  /* Surface non-adjacent same-group degradation (v1.170.0): flag every node
     whose parallel group is split by other steps in serialized order — the
     engine batches only CONSECUTIVE same-group steps, so a split group runs
     as separate batches. Keyed on the group signature (not node data writes),
     so setting groupSplit below cannot re-trigger it. */
  const groupSig = nodes
    .filter((n) => n.type === "step")
    .map((n) => `${n.id}:${((n.data as StepNodeData).group ?? "").trim()}`)
    .join("|");
  useEffect(() => {
    setNodes((nds) => {
      const split = splitGroupNodeIds(nds, edges);
      let changed = false;
      const next = nds.map((n) => {
        if (n.type !== "step") return n;
        const flag = split.has(n.id);
        if (Boolean((n.data as StepNodeData).groupSplit) === flag) return n;
        changed = true;
        return { ...n, data: { ...n.data, groupSplit: flag } };
      });
      return changed ? next : nds;
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [groupSig, edges, setNodes]);

  const onConnect = useCallback(
    (c: Connection) => {
      // DAG honesty (v1.170.0): the engine runs ONE chain — refuse drawing a
      // branch it would never run, and say how branching actually works.
      const refusal = connectionRefusal(edges, c, nodes);
      if (refusal) {
        showEdgeNotice(refusal);
        return;
      }
      setEdges((eds) => addEdge({ ...c, animated: true }, eds));
      setIsExample(false);
    },
    [edges, nodes, setEdges, showEdgeNotice],
  );

  const onNodeClick = useCallback(
    // The trigger is selectable too (v1.122.0) — it opens the "when should
    // this run?" panel instead of the step inspector. Idea 09: an If or a
    // For each opens its own panel.
    (_: unknown, node: Node) =>
      setSelectedId(
        node.type === "step" || isBlockNode(node) || node.id === "trigger" ? node.id : null,
      ),
    [],
  );
  const onPaneClick = useCallback(() => setSelectedId(null), []);

  /* 09-b review: the keyboard opens a node's panel too. React Flow selects a
     focused node on Enter or Space (and lets it go on Escape) without calling
     onNodeClick, so a step reached with Tab never showed its panel and its
     Where it sits presses. The node's own wrapper (class react-flow__node,
     data-id) is where that key lands; a key typed in a field inside it is
     not a selection. A drag is untouched: it still opens no panel. */
  const onCanvasKeyDown = useCallback(
    (e: ReactKeyboardEvent<HTMLDivElement>) => {
      const el = e.target as HTMLElement | null;
      if (!el || !el.classList || !el.classList.contains("react-flow__node")) return;
      const id = el.getAttribute("data-id");
      if (!id) return;
      if (e.key === "Escape") {
        setSelectedId((cur) => (cur === id ? null : cur));
        return;
      }
      if (e.key !== "Enter" && e.key !== " ") return;
      const node = nodes.find((n) => n.id === id);
      if (node) onNodeClick(e, node);
    },
    [nodes, onNodeClick],
  );

  /* Idea 09 (09-a): Add step with an If or a For each selected puts the new
     step inside it (an If: under Then, or the lane asked for); with a step
     inside a block selected, right after it in the same list. */
  const addInside = useCallback(
    (blockId: string, branch: string, after?: string) => {
      const id = `step-${idRef.current++}`;
      setNodes((nds) => {
        const next = addStepInside(nds, blockId, branch, id, after);
        setEdges((eds) => [...eds.filter((e) => !isInnerEdge(e)), ...innerEdges(next)]);
        return next;
      });
      setSelectedId(id);
      setIsExample(false);
    },
    [setNodes, setEdges],
  );

  const addStep = useCallback(() => {
    const picked = nodes.find((n) => n.id === selectedId);
    if (picked && isBlockNode(picked)) {
      addInside(picked.id, picked.type === "if" ? "then" : "body");
      return;
    }
    if (picked?.parentId) {
      addInside(picked.parentId, String((picked.data as { branch?: string }).branch ?? "body"), picked.id);
      return;
    }
    const order = topoOrder(
      nodes.filter((n) => !n.parentId),
      edges.filter((e) => !isInnerEdge(e)),
    );
    const last = order[order.length - 1] ?? nodes.find((n) => n.id === "trigger")!;
    const id = `step-${idRef.current++}`;
    const stepCount = nodes.filter((n) => n.type === "step").length;
    const lastW = isBlockNode(last) ? Number((last.data as BlockNodeData).w ?? STEP_W) : STEP_W;
    const newNode = mkStep(
      id,
      `Step ${stepCount + 1}`,
      "builder",
      "",
      last.position.x + lastW + (STEP_DX - STEP_W),
      last.type === "trigger" ? last.position.y - 20 : last.position.y,
    );
    setNodes((nds) => [...nds, newNode]);
    setEdges((eds) => addEdge(mkEdge(last.id, id), eds));
    setSelectedId(id);
    setIsExample(false);
    setTimeout(() => fitView({ padding: 0.22, duration: 420 }), 60);
  }, [nodes, edges, selectedId, addInside, setNodes, setEdges, fitView]);

  const updateData = useCallback(
    (id: string, patch: Partial<StepNodeData>) => {
      setIsExample(false);
      setNodes((nds) =>
        nds.map((n) => (n.id === id ? { ...n, data: { ...n.data, ...patch } } : n)),
      );
    },
    [setNodes],
  );

  const deleteNode = useCallback(
    (id: string) => {
      if (id === "trigger") return;
      const target = nodes.find((n) => n.id === id);
      if (target?.parentId) {
        // Idea 09: a step inside a block leaves its list; the box closes up.
        setNodes((nds) => {
          const next = layoutBlocks(nds.filter((n) => !withDescendants(nds, id).has(n.id)));
          setEdges((eds) => [...eds.filter((e) => !isInnerEdge(e)), ...innerEdges(next)]);
          return next;
        });
        setSelectedId((cur) => (cur === id ? null : cur));
        setIsExample(false);
        return;
      }
      // An If or a For each goes with the steps inside it.
      const gone = withDescendants(nodes, id);
      const preds = edges.filter((e) => e.target === id).map((e) => e.source);
      const succs = edges.filter((e) => e.source === id).map((e) => e.target);
      const rewires: Edge[] = [];
      for (const p of preds)
        for (const s of succs) if (p !== s) rewires.push(mkEdge(p, s));
      setEdges((eds) => {
        let next = eds.filter((e) => !gone.has(e.source) && !gone.has(e.target));
        for (const r of rewires)
          if (!next.some((e) => e.source === r.source && e.target === r.target))
            next = [...next, r];
        return next;
      });
      setNodes((nds) => nds.filter((n) => !gone.has(n.id)));
      setSelectedId((cur) => (cur && gone.has(cur) ? null : cur));
      setIsExample(false);
    },
    [nodes, edges, setEdges, setNodes],
  );

  /* Idea 09 (09-b): every move, from a drag or from a panel's presses, is
     moves.moveNode on the canvas as it is NOW (a functional update, so a
     drag's own last position is in it). A move the engine would refuse is
     said in the notice and not made. */
  const edgesRef = useRef(edges);
  edgesRef.current = edges;
  const applyMove = useCallback(
    (id: string, to: Place, at?: { x: number; y: number }, dropped?: Node) => {
      setNodes((nds) => {
        const live = dropped
          ? nds.map((n) => (n.id === dropped.id ? { ...n, position: dropped.position } : n))
          : nds;
        const moved = moveNode(live, edgesRef.current, id, to, at);
        setEdges(moved.edges);
        return moved.nodes;
      });
      setIsExample(false);
    },
    [setNodes, setEdges],
  );
  const moveSelected = useCallback(
    (id: string, to: Place) => {
      const refusal = moveRefusal(nodes, id, to);
      if (refusal) {
        showEdgeNotice(refusal);
        return;
      }
      applyMove(id, to);
    },
    [nodes, applyMove, showEdgeNotice],
  );

  /* A drag: while a step is over a box, the list it would go into is
     outlined; where it lands decides. Into a box (or along its own list),
     out of a box onto the canvas (linked in by how far right it landed), or,
     for a step that was not in a box and lands on none, only moved on the
     canvas, as always. */
  const dragFrom = useRef<{ id: string; position: { x: number; y: number } } | null>(null);
  const dropHintKey = useRef("");
  const showDropHint = useCallback(
    (hint: Place | null) => {
      const key = hint?.parentId ? `${hint.parentId}:${hint.branch}` : "";
      if (key === dropHintKey.current) return;
      dropHintKey.current = key;
      setNodes((nds) =>
        nds.map((n) => {
          if (!isBlockNode(n)) return n;
          const lane = hint?.parentId === n.id ? hint.branch : undefined;
          if ((n.data as BlockNodeData).dropLane === lane) return n;
          return { ...n, data: { ...n.data, dropLane: lane } };
        }),
      );
    },
    [setNodes],
  );
  const onNodeDragStart = useCallback((_: unknown, node: Node) => {
    dragFrom.current = { id: node.id, position: { ...node.position } };
  }, []);
  const onNodeDrag = useCallback(
    (_: unknown, node: Node) => {
      if (node.type !== "step" && !isBlockNode(node)) return;
      const live = nodes.map((n) => (n.id === node.id ? { ...n, position: node.position } : n));
      const place = dropPlace(live, node.id, centerOf(live, node.id));
      showDropHint(place && !moveRefusal(live, node.id, place) ? place : null);
    },
    [nodes, showDropHint],
  );
  const onNodeDragStop = useCallback(
    (_: unknown, node: Node, dragged?: Node[]) => {
      showDropHint(null);
      const from = dragFrom.current;
      dragFrom.current = null;
      if (node.type !== "step" && !isBlockNode(node)) return;
      if (dragged && dragged.length > 1) {
        // Several at once: they move on the canvas only, and a step that
        // left its box goes back into its place.
        setNodes((nds) => layoutBlocks(nds));
        return;
      }
      const live = nodes.map((n) => (n.id === node.id ? { ...n, position: node.position } : n));
      const center = centerOf(live, node.id);
      const place = dropPlace(live, node.id, center);
      if (!place) {
        if (!node.parentId) return;
        applyMove(
          node.id,
          { parentId: null, branch: "", index: topIndexAt(live, edges, node.id, center.x) },
          absPosition(live, node.id),
          node,
        );
        return;
      }
      const refusal = moveRefusal(live, node.id, place);
      if (refusal) {
        showEdgeNotice(refusal);
        // Back where it was: a step in a box is put back by its box; one at
        // the top goes back where the drag started.
        setNodes((nds) =>
          layoutBlocks(
            nds.map((n) =>
              n.id === node.id && !n.parentId && from?.id === n.id ? { ...n, position: from.position } : n,
            ),
          ),
        );
        return;
      }
      applyMove(node.id, place, undefined, node);
    },
    [nodes, edges, applyMove, setNodes, showDropHint, showEdgeNotice],
  );

  /* A step in a box moved WITHOUT a drag goes straight back to its place in
     its box. React Flow moves a selected node 5 px for each arrow key
     (moveSelectedNodes) and sends that as a plain position change, with no
     drag start or stop: nothing would move the step into or out of a box,
     and the canvas would draw it outside the box Save puts it in. A mouse
     drag is left alone until it ends (onNodeDragStop decides), and so is a
     step at the top, which only moves on the canvas, as always (09-b
     review). */
  const onCanvasNodesChange = useCallback(
    (changes: NodeChange<Node>[]) => {
      onNodesChange(changes);
      if (dragFrom.current) return;
      const inBox = new Set(nodes.filter((n) => n.parentId).map((n) => n.id));
      if (changes.some((c) => c.type === "position" && !c.dragging && inBox.has(c.id))) {
        setNodes((nds) => layoutBlocks(nds));
      }
    },
    [nodes, onNodesChange, setNodes],
  );

  /* The add menu (09-b): a Step, an If or a For each. A box goes where Add
     step would put a step: inside the box selected, after the step selected
     in a box, or at the end. */
  const [addOpen, setAddOpen] = useState(false);
  const addRef = useRef<HTMLDivElement | null>(null);
  const addMenuId = useId();
  useEffect(() => {
    if (!addOpen) return;
    const onDoc = (e: MouseEvent) => {
      if (addRef.current && !addRef.current.contains(e.target as HTMLElement)) setAddOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      if (hasOpenModal()) return;
      setAddOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDoc);
      document.removeEventListener("keydown", onKey);
    };
  }, [addOpen]);
  const addBlock = useCallback(
    (kind: BlockKind) => {
      setAddOpen(false);
      const picked = nodes.find((n) => n.id === selectedId);
      let into: Place | null = null;
      if (picked && isBlockNode(picked)) {
        const branch = picked.type === "if" ? "then" : "body";
        into = { parentId: picked.id, branch, index: childrenOf(nodes, picked.id, branch).length };
      } else if (picked?.parentId) {
        const branch = String((picked.data as { branch?: string }).branch ?? "body");
        const at = childrenOf(nodes, picked.parentId, branch).findIndex((k) => k.id === picked.id);
        into = { parentId: picked.parentId, branch, index: at + 1 };
      }
      const id = `step-${idRef.current++}`;
      const res = addBlockNode(nodes, edges, kind, id, into);
      if (res.refused) {
        showEdgeNotice(res.refused);
        return;
      }
      setNodes(res.nodes);
      setEdges(res.edges);
      setSelectedId(id);
      setIsExample(false);
      if (!into) setTimeout(() => fitView({ padding: 0.22, duration: 420 }), 60);
    },
    [nodes, edges, selectedId, setNodes, setEdges, showEdgeNotice, fitView],
  );

  const onNodesDelete = useCallback(
    (deleted: Node[]) =>
      setSelectedId((cur) => (deleted.some((n) => n.id === cur) ? null : cur)),
    [],
  );

  /* ---- Load: list saved defs, rebuild a graph from one ------------------- */

  const refreshDefs = useCallback(async () => {
    const seq = ++defsSeqRef.current;
    setDefsLoading(true);
    try {
      const res = await get<{ workflows: WorkflowDef[] }>("/workflows");
      if (seq !== defsSeqRef.current) return;
      setDefs(Array.isArray(res.workflows) ? res.workflows : []);
    } catch {
      if (seq !== defsSeqRef.current) return;
      // Offline/error: leave the list empty — the dropdown shows the hint and
      // a Save/Run attempt surfaces the OfflineHint.
      setDefs([]);
    } finally {
      if (seq === defsSeqRef.current) setDefsLoading(false);
    }
  }, []);

  // Populate the Load list on mount and recover when the daemon comes back online.
  useEffect(() => {
    void refreshDefs();
  }, [refreshDefs, epoch]);
  // Next leaps 38-a: a change from Chat beside reads the list again at once.
  useRecordChanged(RECORD_KEY_PREFIXES.workflows, refreshDefs);

  // Bridge: the "Build with chat" panel (workflows/page.tsx) dispatches this
  // event with a generated {name, description, steps_json} workflow, and the
  // terminal "→ Workflow" handoff dispatches {name, description, steps: [...]}
  // — accept both shapes and load via the SAME path as the Load dropdown, then
  // refresh the saved list (the workflow was persisted server-side).
  useEffect(() => {
    type LoadDetail = Omit<WorkflowDef, "steps_json"> & {
      steps_json?: string;
      steps?: unknown[];
    };
    const onLoad = (e: Event) => {
      const def = (e as CustomEvent).detail as LoadDetail | undefined;
      if (!def) return;
      const steps_json =
        typeof def.steps_json === "string"
          ? def.steps_json
          : Array.isArray(def.steps)
            ? JSON.stringify(def.steps)
            : undefined;
      if (typeof steps_json !== "string") return;
      loadDef({ ...def, steps_json });
      refreshDefs();
    };
    window.addEventListener("ij:load-workflow", onLoad);
    return () => window.removeEventListener("ij:load-workflow", onLoad);
    // loadDef is stable (useCallback); refreshDefs too.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // v1.222.0: the page's Saved-workflows list can delete a row this canvas
  // is editing. Refresh the Load ▾ list, and if the deleted def is the one
  // loaded here, stop treating it as saved — a later Save must be a fresh
  // create (never a rename PATCH against a deleted row) and a Run must not
  // carry the deleted def's pin. Same clearing the dropdown's own delete does.
  useEffect(() => {
    const onListChanged = (e: Event) => {
      const detail = (e as CustomEvent).detail as WorkflowsListDetail | undefined;
      refreshDefs();
      const gone = detail?.deleted;
      if (!gone) return;
      try {
        localStorage.removeItem(layoutKey(gone));
      } catch {
        /* ignore */
      }
      if (gone === loadedName) {
        setLoadedName(null);
        setLoadedPin(null);
        pinFetchRef.current = null;
      }
    };
    window.addEventListener(WORKFLOWS_LIST_EVENT, onListChanged);
    return () => window.removeEventListener(WORKFLOWS_LIST_EVENT, onListChanged);
  }, [refreshDefs, loadedName]);

  // Close the Load dropdown on an outside click.
  useEffect(() => {
    if (!loadOpen) return;
    const onDoc = (e: MouseEvent) => {
      if (loadRef.current && !loadRef.current.contains(e.target as HTMLElement))
        setLoadOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, [loadOpen]);

  const loadDef = useCallback(
    (def: WorkflowDef) => {
      const steps = parseSteps(def.steps_json);
      const { nodes: nn, edges: ee } = buildGraph(steps);
      // Restore a hand-tuned layout (positions saved under this name) if present.
      idRef.current = steps.length + 1;
      setNodes(applyLayout(nn, loadLayout(def.name)));
      setEdges(ee);
      setName(def.name);
      setIsExample(false);
      // Track the loaded def for rename-in-place + pin-preserving runs. The
      // list endpoint omits project_id, so fetch the pin from the detail
      // route (stale-response guard: only the LATEST load may land it).
      setLoadedName(def.name);
      setLoadedPin(def.project_id ?? null);
      pinFetchRef.current = def.name;
      if (def.project_id === undefined) {
        get<{ project_id?: string | null }>(
          `/workflows/${encodeURIComponent(def.name)}`,
        )
          .then((r) => {
            if (pinFetchRef.current === def.name)
              setLoadedPin(r.project_id ?? null);
          })
          .catch(() => {
            /* offline/404: run() then omits project_id and the server
               inherits the pin by name — the pre-v1.170.0 behavior. */
          });
      }
      stopPolling();
      runGenRef.current += 1;
      runningRef.current = false;
      cancellingRef.current = false;
      setBusy(false);
      setCancelling(false);
      setSelectedId(null);
      setLoadOpen(false);
      setResult(null);
      setActiveRun(null);
      setError(null);
      setSuccess(`Loaded “${def.name}”: ${stepsWords(countSteps(steps))}.`);
      // Tell the "Build with chat" panel what's loaded so a follow-up refines
      // THIS workflow instead of minting a context-free new one.
      try {
        window.dispatchEvent(
          new CustomEvent("ij:workflow-changed", {
            detail: { name: def.name, steps },
          }),
        );
      } catch {
        /* ignore */
      }
      setTimeout(() => fitView({ padding: 0.22, duration: 480 }), 80);
    },
    [setNodes, setEdges, fitView, stopPolling],
  );

  /* ---- Save: serialize the graph and upsert it server-side --------------- */

  const save = useCallback(
    async (opts?: { asNew?: boolean }) => {
      if (savingRef.current) return;
      setError(null);
      setSuccess(null);
      setResult(null);
      setStepProblem(null);
      const steps = stepsFromGraph(nodes, edges);
      const wfName = name.trim();
      if (!wfName) {
        // v1.316.0 (UX wave 4): never save under a hidden fallback — a second
        // untitled save would overwrite the first. Ask, and put the cursor
        // where the answer goes.
        setError("Name the workflow before saving.");
        nameRef.current?.focus();
        return;
      }
      if (steps.length === 0) {
        setError("Add at least one step before saving.");
        return;
      }
      // Rename-in-place (v1.170.0, contract 3): editing the name of a LOADED
      // def and saving used to fork a second row (the old name lived on with
      // stale steps and kept the pin). Default = PATCH rename first, then
      // save the steps under the new name; "Save as new" keeps the fork
      // behavior, explicitly.
      const renaming = !opts?.asNew && !!loadedName && wfName !== loadedName;
      let renamed = false;
      savingRef.current = true;
      setSaving(true);
      try {
        if (renaming && loadedName) {
          // false = the old row vanished (deleted elsewhere) — the plain
          // save below is then the correct outcome, not an error.
          renamed = await renameSavedDef(loadedName, wfName);
        }
        await post("/workflows", {
          name: wfName,
          steps,
          description: "saved from the workflow editor",
        });
        // Persist the current node layout so a later Load restores it verbatim.
        saveLayout(wfName, nodes, edges);
        setLoadedName(wfName);
        if (opts?.asNew && wfName !== loadedName) {
          // "Save as new" forks an UNPINNED row: POST /workflows preserves
          // the pin of the name it saves, and a fresh name has none. Keep the
          // local pin in sync — carrying the PARENT's pin forward would make
          // run() ground the fork's canvas runs in the parent's project while
          // every other surface runs the same saved def unpinned. Also point
          // the stale-response guard at the fork so an in-flight pin fetch
          // for the parent can no longer land its pin here.
          setLoadedPin(null);
          pinFetchRef.current = wfName;
        }
        setSuccess(
          renamed
            ? `Renamed “${loadedName}” to “${wfName}” and saved ${stepsWords(countSteps(steps))}.`
            : `Saved “${wfName}”: ${stepsWords(countSteps(steps))}. It’s in the Load list.`,
        );
        // Saved = it is the user's workflow now, not the example.
        setIsExample(false);
        try {
          window.dispatchEvent(
            new CustomEvent("ij:workflow-changed", {
              detail: { name: wfName, steps },
            }),
          );
        } catch {
          /* ignore */
        }
        // The page's Saved-workflows list shows the new/renamed row at once.
        announceWorkflowsChanged({ saved: wfName });
        await refreshDefs();
      } catch (err) {
        if (err instanceof ApiError && err.status === 0)
          setResult({ offline: true });
        else {
          const words = err instanceof ApiError ? err.message : String(err);
          setError(words);
          // The refusal names one step: open it and say it there too.
          const about = stepProblemOf(words);
          const node = about ? orderedSteps(nodes, edges)[about.index] : undefined;
          if (about && node) {
            setStepProblem({ nodeId: node.id, words: about.words });
            setSelectedId(node.id);
          }
        }
      } finally {
        savingRef.current = false;
        setSaving(false);
      }
    },
    [nodes, edges, name, loadedName, refreshDefs],
  );

  const run = useCallback(async () => {
    if (runningRef.current || busy) return;
    setError(null);
    setResult(null);
    setSuccess(null);
    setActiveRun(null);
    setCancelling(false);
    cancellingRef.current = false;
    stopPolling();
    const steps = stepsFromGraph(nodes, edges);
    const wfName = name.trim() || UNTITLED_NAME;
    if (steps.length === 0) {
      setError("Add at least one step before running.");
      return;
    }
    runningRef.current = true;
    const mine = ++runGenRef.current;
    setBusy(true);
    try {
      // POST returns the freshly-created record AT ONCE (status "running"); the
      // engine runs the steps in the background. Poll for progress every 2s.
      // The loaded def's project pin rides along explicitly (buildRunBody) so
      // an edited/renamed graph keeps running grounded in its project.
      const rec = await post<WorkflowRun>(
        "/workflows/run",
        buildRunBody(wfName, steps, loadedPin),
      );
      if (runGenRef.current !== mine) return;
      setActiveRun(rec);
      const runId = rec.id ? String(rec.id) : "";
      if (!runId || WORKFLOW_RUN_TERMINAL.has(String(rec.status ?? ""))) {
        setBusy(false);
        return;
      }
      // The poll continues through `waiting` (parked on an ask) and
      // `resuming` — WORKFLOW_RUN_TERMINAL excludes both by design.
      pollRunRef.current = runId;
      setPollRunId(runId);
    } catch (err) {
      if (runGenRef.current !== mine) return;
      if (err instanceof ApiError && err.status === 0) setResult({ offline: true });
      else setError(err instanceof ApiError ? err.message : String(err));
      setBusy(false);
    } finally {
      if (runGenRef.current === mine) runningRef.current = false;
    }
  }, [busy, nodes, edges, name, loadedPin, stopPolling]);

  const cancelRun = useCallback(async () => {
    const id = activeRun?.id ? String(activeRun.id) : "";
    if (!id || cancellingRef.current || cancelling) return;
    const mine = runGenRef.current;
    cancellingRef.current = true;
    setCancelling(true);
    try {
      const res = await post<{ id: string; status: string }>(
        `/workflows/runs/${encodeURIComponent(id)}/cancel`,
      );
      if (runGenRef.current !== mine) return;
      // Reflect the returned status only if this run is still active; if already
      // terminal (e.g. a waiting_until run that cancelled synchronously), settle
      // polling/busy only when no newer run has replaced it.
      setActiveRun((r) => (r && String(r.id) === id ? { ...r, status: res.status } : r));
      if (
        WORKFLOW_RUN_TERMINAL.has(String(res.status ?? "")) &&
        (pollRunRef.current === id || pollRunRef.current === null)
      ) {
        stopPolling();
        setBusy(false);
        setCancelling(false);
      }
    } catch (err) {
      if (runGenRef.current !== mine) return;
      // 409 = the run already finished; surface it and stop the spinner unless a newer run owns polling.
      if (pollRunRef.current === id || pollRunRef.current === null) {
        setCancelling(false);
        setError(err instanceof ApiError ? err.message : String(err));
      }
    } finally {
      if (runGenRef.current === mine) cancellingRef.current = false;
    }
  }, [activeRun, cancelling, stopPolling]);

  /* ---- Delete a saved workflow from the Load list ------------------------ */

  // v1.354.0 (G68): the two presses are the row's ConfirmButton (the app's
  // one destructive confirm, the same two presses as the page's Saved list);
  // this runs only after the second press — never a native window.confirm.
  const deleteDef = useCallback(
    async (defName: string) => {
      // If the canvas is editing the row being deleted, its loaded-def
      // tracking is now stale: a later Save must be a fresh create (never a
      // rename PATCH against a deleted row) and a Run must not carry the
      // deleted def's pin. Cleared on 404 too — the row is equally gone.
      const clearIfLoaded = () => {
        if (defName !== loadedName) return;
        setLoadedName(null);
        setLoadedPin(null);
        pinFetchRef.current = null;
      };
      try {
        await del(`/workflows/${encodeURIComponent(defName)}`);
        try {
          localStorage.removeItem(layoutKey(defName));
        } catch {
          /* ignore */
        }
        clearIfLoaded();
        setSuccess(`Deleted “${defName}”.`);
        announceWorkflowsChanged({ deleted: defName });
        await refreshDefs();
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) {
          clearIfLoaded();
          announceWorkflowsChanged({ deleted: defName });
          await refreshDefs();
        } else setError(err instanceof ApiError ? err.message : String(err));
      }
    },
    [refreshDefs, loadedName],
  );

  const selected = nodes.find((n) => n.id === selectedId && n.type === "step");
  const selData = selected?.data as StepNodeData | undefined;
  // Idea 09: a selected If or For each opens its own panel.
  const selectedBlock = nodes.find((n) => n.id === selectedId && isBlockNode(n));
  const blockSteps = selectedBlock
    ? (serializeNode(selectedBlock, nodes, 0).steps ?? [])
    : [];
  // Every step, the steps inside a box counted too (09-b: blocks.countSteps
  // says the same of a saved workflow).
  const stepCount = nodes.filter((n) => n.type === "step" || isBlockNode(n)).length;
  // The name box differs from the loaded def → Save becomes a rename-in-place
  // (PATCH), with fork-a-copy still available explicitly.
  const renamePending = !!loadedName && !!name.trim() && name.trim() !== loadedName;

  // Follows the theme LIVE (v1.313.0): a light canvas on Daylight / Liquid
  // Glass instead of a black slab, flipped by the switcher without a reload.
  const { mode: colorMode, accent: wireInk } = useCanvasColors();
  const edgeOptions = useMemo(() => edgeOptionsFor(wireInk), [wireInk]);

  const miniColor = useCallback(
    (node: Node) => {
      if (node.type === "trigger" || isBlockNode(node)) return wireInk;
      return agentMeta(String((node.data as StepNodeData).agent)).hex;
    },
    [wireInk],
  );

  return (
    // v1.316.0 (UX wave 4): a capped height instead of `calc(100vh-…)`. A
    // viewport-tall editor pushed the plain-language builder and the starters
    // below the fold at EVERY window size (2400 px tall included); capped, the
    // page's easier paths stay within reach. Being no longer viewport-tall,
    // it has no demo strip to subtract (v1.314.0's --ij-strip-h rule is for
    // full-height modules). Below sm the toolbar wraps to ~200 px, so the
    // cap is taller there or the graph shrinks to a strip under the minimap.
    //
    // v1.329.0 (calm chat wave 9, K3): a plain section, not a card. The
    // toolbar is quiet ghosts with ONE filled primary (Run workflow); the
    // graph sits in a hairline frame with no fill, so the page's only card
    // is the Describe box above. The height cap above is unchanged.
    <section
      data-testid="workflow-editor"
      className="flex h-[min(64vh,680px)] min-h-[420px] flex-col overflow-hidden max-sm:h-[min(80vh,680px)]"
    >
      {/* Toolbar */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 px-1 pb-3">
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <Workflow size={16} aria-hidden className="shrink-0 text-zinc-500" />
          {/* v1.316.0 (UX wave 4): a hairline border at rest so the name
              reads as a field you can edit, not a heading; blank reads
              "Untitled workflow" — the same words run() uses for a blank
              name (Save asks for one instead). */}
          <input
            ref={nameRef}
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder={UNTITLED_NAME}
            aria-label="Workflow name"
            title="Rename this workflow"
            className="min-w-0 max-w-[280px] flex-1 rounded-lg border border-white/10 bg-transparent px-2 py-1 text-sm font-semibold text-zinc-100 outline-none transition-colors placeholder:font-normal placeholder:text-zinc-500 hover:border-white/20 focus:border-accent/50"
          />
          <span className="hidden whitespace-nowrap text-[12px] text-zinc-500 sm:inline">
            {stepCount} step{stepCount === 1 ? "" : "s"}
          </span>
        </div>
        {/* v1.313.0 (UX wave 1, phone): the actions WRAP and take their own
            full-width line below sm. With no wrap, a 390px screen sliced the
            fourth button and pushed Add step and Run workflow outside the
            card's overflow-hidden, where they could not be seen or tapped.
            Every label stays; Run workflow gets the wide tap target. */}
        {/* `relative`: the add menu (09-b) opens at this row's right edge,
            so on a phone, where the row is the full width, it never runs
            off the right of the screen. */}
        <div className="relative flex w-full flex-wrap items-center gap-1 sm:w-auto">
          {/* Load ▾ — saved & agent-authored workflows */}
          <div ref={loadRef} className="relative">
            <button
              type="button"
              onClick={() => {
                setLoadOpen((o) => {
                  if (!o) refreshDefs();
                  return !o;
                });
              }}
              aria-haspopup="listbox"
              aria-expanded={loadOpen}
              className={WF_GHOST}
            >
              <FolderOpen size={15} /> Load
              <ChevronDown
                size={14}
                className={`transition-transform ${loadOpen ? "rotate-180" : ""}`}
              />
            </button>

            {loadOpen && (
              <div className={`${WF_POPOVER} absolute left-0 top-[calc(100%+8px)] z-30 w-72 origin-top-left overflow-hidden sm:left-auto sm:right-0 sm:origin-top-right`}>
                <div className="flex items-center justify-between gap-2 border-b hairline px-3 py-1.5">
                  <span className="text-[12px] font-medium text-zinc-400">
                    {defsLoading
                      ? "Loading…"
                      : defs.length
                        ? `Loaded ${defs.length} workflow${defs.length === 1 ? "" : "s"}`
                        : "Saved workflows"}
                  </span>
                  <button
                    type="button"
                    onClick={() => refreshDefs()}
                    aria-label="Refresh list"
                    className={WF_ICON_GHOST}
                  >
                    <RefreshCw
                      size={12}
                      className={defsLoading ? "animate-spin-slow" : ""}
                    />
                  </button>
                </div>
                <div className="max-h-72 overflow-y-auto p-1.5">
                  {defs.length === 0 && !defsLoading && (
                    <div className="px-2.5 py-6 text-center text-[12px] text-zinc-500">
                      No saved workflows yet. Workflows you save, or that agents
                      author, show up here.
                    </div>
                  )}
                  {defs.map((d) => {
                    const n = countSteps(parseSteps(d.steps_json));
                    return (
                      <div
                        key={d.id ?? d.name}
                        role="group"
                        aria-label={d.name}
                        className="group flex items-center gap-1 rounded-lg pr-1 transition-colors hover:bg-white/[0.05]"
                      >
                        <button
                          type="button"
                          onClick={() => loadDef(d)}
                          className="flex min-w-0 flex-1 items-start gap-2.5 rounded-lg px-2.5 py-2 text-left"
                        >
                          <Workflow size={14} aria-hidden className="mt-0.5 shrink-0 text-zinc-500" />
                          <span className="min-w-0 flex-1">
                            <span className="block truncate text-[13px] font-medium text-zinc-100">
                              {d.name}
                            </span>
                            <span className="block truncate text-[11px] text-zinc-500">
                              {n} step{n === 1 ? "" : "s"}
                              {d.description ? ` · ${d.description}` : ""}
                            </span>
                          </span>
                        </button>
                        {/* Always visible (v1.222.0): at opacity 0 until hover
                            nobody found it — the user reported having no way
                            to delete a workflow while this button existed.
                            v1.354.0 (G68): two presses, like every other
                            delete — the first arms "Delete workflow?", the
                            second deletes; it disarms by itself after 3 s. */}
                        <ConfirmButton
                          variant="calm"
                          onConfirm={() => deleteDef(d.name)}
                          label="Delete"
                          confirmLabel="Delete workflow?"
                          title={`Delete “${d.name}”. This can’t be undone.`}
                          className="shrink-0"
                        />
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>

          <button
            type="button"
            onClick={() => save()}
            disabled={saving}
            title={
              renamePending
                ? `Rename “${loadedName}” to “${name.trim()}” and save. Its pin and schedule follow the new name.`
                : undefined
            }
            className={WF_GHOST}
          >
            {saving ? (
              <LoaderInline label="Saving…" />
            ) : renamePending ? (
              <>
                <Save size={15} /> Rename &amp; save
              </>
            ) : (
              <>
                <Save size={15} /> Save
              </>
            )}
          </button>
          {renamePending && (
            <button
              type="button"
              onClick={() => save({ asNew: true })}
              disabled={saving}
              title={`Keep “${loadedName}” and save a separate copy named “${name.trim()}”`}
              className={WF_GHOST}
            >
              <CopyPlus size={15} /> Save as new
            </button>
          )}
          <Link
            href={`/schedules?workflow=${encodeURIComponent(name)}`}
            title="Run this workflow on a schedule"
            className={WF_GHOST}
          >
            <CalendarClock size={15} /> Schedule…
          </Link>
          {/* 09-b: Add step as before; the arrow beside it is the add menu,
              where "If" and "For each" are. */}
          <div ref={addRef} className="flex items-center">
            <button type="button" onClick={addStep} className={WF_GHOST}>
              <Plus size={15} /> Add step
            </button>
            <button
              type="button"
              onClick={() => setAddOpen((o) => !o)}
              aria-haspopup="menu"
              aria-expanded={addOpen}
              aria-label="Add an If or a For each"
              title="Add an If or a For each"
              className={WF_ICON_GHOST}
            >
              <ChevronDown size={14} className={`transition-transform ${addOpen ? "rotate-180" : ""}`} />
            </button>
            {addOpen && (
              <div
                role="menu"
                aria-label="Add"
                data-testid="add-menu"
                className={`${WF_POPOVER} absolute right-0 top-[calc(100%+8px)] z-30 w-64 max-w-full origin-top-right p-1.5`}
              >
                {(
                  [
                    { key: "step", label: "Step", blurb: "An agent, a tool, a question or a message." },
                    { key: "if", label: BLOCK_META.if.label, blurb: BLOCK_META.if.blurb },
                    { key: "for_each", label: BLOCK_META.for_each.label, blurb: BLOCK_META.for_each.blurb },
                  ] as const
                ).map((item) => (
                  <button
                    key={item.key}
                    type="button"
                    role="menuitem"
                    aria-label={item.label}
                    aria-describedby={`${addMenuId}-${item.key}`}
                    onClick={() => {
                      if (item.key === "step") {
                        setAddOpen(false);
                        addStep();
                      } else addBlock(item.key);
                    }}
                    className="block w-full rounded-lg px-2.5 py-2 text-left transition-colors hover:bg-white/[0.05] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
                  >
                    <span className="block text-[13px] font-medium text-zinc-100">{item.label}</span>
                    <span id={`${addMenuId}-${item.key}`} className="block text-[11px] leading-snug text-zinc-500">
                      {item.blurb}
                    </span>
                  </button>
                ))}
              </div>
            )}
          </div>
          <button type="button" onClick={run} disabled={busy} className="btn-accent btn-md ml-1 flex-1 sm:flex-none">
            {/* The page's one filled primary (calm chat wave 9, K3). */}
            {busy ? <LoaderInline label="Running…" /> : (<><Play size={14} /> Run workflow</>)}
          </button>
        </div>
      </div>

      {/* v1.314.0 (UX wave 2): a brand-new user could not tell whether the
          starter was theirs, a template or broken state. One quiet line says
          it is an example; it goes once the graph is edited, a saved
          workflow is loaded, or it is saved. */}
      {isExample && (
        <div
          data-testid="workflow-example-notice"
          className="flex items-center gap-2 px-1 pb-2 text-[12px] text-zinc-400"
        >
          <Info size={13} className="shrink-0 text-accent-soft/70" aria-hidden />
          An example to start from. Change the steps, or Load a saved one.
        </div>
      )}

      {/* Canvas: one hairline frame, no fill (the dots and the nodes carry it). */}
      <div data-testid="workflow-canvas-frame" className="relative min-h-0 flex-1 overflow-hidden rounded-2xl border hairline" onKeyDown={onCanvasKeyDown}>
        <ReactFlow
          nodes={nodes}
          edges={edges}
          onNodesChange={onCanvasNodesChange}
          onEdgesChange={onEdgesChange}
          onConnect={onConnect}
          onNodeClick={onNodeClick}
          onNodeDragStart={onNodeDragStart}
          onNodeDrag={onNodeDrag}
          onNodeDragStop={onNodeDragStop}
          onPaneClick={onPaneClick}
          onNodesDelete={onNodesDelete}
          nodeTypes={nodeTypes}
          defaultEdgeOptions={edgeOptions}
          colorMode={colorMode}
          fitView
          fitViewOptions={{ padding: 0.25 }}
          minZoom={0.3}
          maxZoom={1.75}
          className="!bg-transparent"
        >
          <Background
            variant={BackgroundVariant.Dots}
            gap={22}
            size={1}
            color="rgb(var(--zinc-500) / 0.18)"
          />
          <Controls
            showInteractive={false}
            className="!rounded-xl !border !border-white/[0.09] !shadow-card"
          />
          <MiniMap
            pannable
            zoomable
            nodeStrokeWidth={2}
            nodeColor={miniColor}
            // Theme variables, not literal near-black (v1.313.0): every Mark
            // re-skins the minimap, light ones included.
            maskColor="rgb(var(--ink-950) / 0.72)"
            className="!rounded-xl !border !border-white/[0.09]"
            style={{ backgroundColor: "rgb(var(--ink-900) / 0.92)" }}
          />
        </ReactFlow>

        {/* Inline DAG-honesty notice: why the edge was refused, and what to do
            instead. Auto-clears; dismissable. */}
        {edgeNotice && (
          <div
            data-testid="edge-notice"
            className="absolute left-1/2 top-3 z-30 flex max-w-[420px] -translate-x-1/2 items-start gap-2 rounded-xl border hairline bg-ink-900 px-3 py-2 text-[12px] leading-relaxed text-tone-warn shadow-lg"
          >
            <TriangleAlert size={14} className="mt-0.5 shrink-0" />
            <span className="min-w-0 flex-1">{edgeNotice}</span>
            <button
              type="button"
              onClick={() => setEdgeNotice(null)}
              aria-label="Dismiss"
              className="ml-1 shrink-0 rounded-md p-0.5 text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-100"
            >
              <X size={13} />
            </button>
          </div>
        )}

        {selData && (
          <NodeInspector
            data={selData}
            onChange={(patch) => updateData(selected!.id, patch)}
            problem={stepProblem && stepProblem.nodeId === selected!.id ? stepProblem.words : null}
            onDelete={() => deleteNode(selected!.id)}
            onClose={() => setSelectedId(null)}
          >
            <MoveControls
              key={selected!.id}
              choices={moveChoices(nodes, edges, selected!.id)}
              onMove={(to) => moveSelected(selected!.id, to)}
            />
          </NodeInspector>
        )}
        {selectedBlock && (
          <BlockInspector
            data={selectedBlock.data as BlockNodeData}
            onChange={(patch) => updateData(selectedBlock.id, patch as Partial<StepNodeData>)}
            onDelete={() => deleteNode(selectedBlock.id)}
            onClose={() => setSelectedId(null)}
            onAddInside={(branch) => addInside(selectedBlock.id, branch)}
            suggestions={namesBefore(nodes, edges, selectedBlock.id)}
            hasAgent={selectedBlock.type === "each" && hasAgentInside(blockSteps)}
            problem={stepProblem && stepProblem.nodeId === selectedBlock.id ? stepProblem.words : null}
          >
            <MoveControls
              key={selectedBlock.id}
              choices={moveChoices(nodes, edges, selectedBlock.id)}
              onMove={(to) => moveSelected(selectedBlock.id, to)}
            />
          </BlockInspector>
        )}
        {selectedId === "trigger" && (
          <TriggerInspector
            workflowName={name}
            saved={defs.some((d) => d.name === name.trim())}
            onClose={() => setSelectedId(null)}
          />
        )}
      </div>

      {/* Result strip */}
      {(activeRun || result || error || success) && (
        <div className="space-y-2 px-1 pt-3">
          {result?.offline && (
            <OfflineHint detail="your workflow is still here in the editor. Try again when it's back." />
          )}
          {success && !error && <SuccessNote>{success}</SuccessNote>}
          {activeRun && (
            <RunProgress
              run={activeRun}
              onCancel={cancelRun}
              cancelling={cancelling}
              onAnswered={(status) =>
                // Reflect the resume at once (the 2s poll lands the rest);
                // waiting_json is cleared so the ask box leaves immediately.
                setActiveRun((r) =>
                  r ? { ...r, status, waiting_json: "" } : r,
                )
              }
            />
          )}
          {error && <ErrorNote>{error}</ErrorNote>}
        </div>
      )}
    </section>
  );
}

export default function WorkflowCanvas() {
  // ReactFlowProvider gives us useReactFlow() (fitView) inside <Canvas/>.
  return (
    <ReactFlowProvider>
      <Canvas />
    </ReactFlowProvider>
  );
}
