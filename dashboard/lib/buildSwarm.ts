/**
 * Contextual Swarm / Hive visualizer data layer (v1.799.0).
 *
 * Pure module (zero React, zero lib/api imports — safe under test mocks):
 * - Typed schema matching `GET /build/app/sessions/{sid}/swarm?after=<head>`
 * - Defensive decoder (`decodeSwarmSnapshot`) + incremental merger (`mergeSwarmIncrement`)
 * - Deterministic timeline replay engine (`swarmStateAt`)
 * - Zero-overlap hexagonal honeycomb geometry (`hiveLayout`, `memberPositionsInHex`, `mentionsLayout`)
 * - Contextual swarm-event detector (`eventsHaveSwarm`)
 */

import type { CodeEvent } from "./buildApp";

export type SwarmSource = "antigravity" | "team" | "native" | "";
export type SwarmMemberRole = "coordinator" | "worker";
export type SwarmRoleKind = "lead" | "doer" | "reviewer" | "researcher" | "integrator";
export type SwarmStreamState = "active" | "queued" | "idle";
export type SwarmPlaybackPacing = "even" | "realtime";
export type SwarmMemberState = "working" | "waiting" | "stopped" | "killed" | "done";

export interface SwarmStreamPool {
  endpointKey: string;
  provider: string;
  label: string;
  model: string;
  active: number;
  maxStreams: number;
  queued: number;
  cachePct: number | null;
}

export interface SwarmGoal {
  title: string;
  line: string;
}

export interface SwarmThread {
  id: string;
  title: string;
  goal: string;
  tasks: string[];
}

export interface SwarmMember {
  name: string;
  role: SwarmMemberRole;
  /** Wire field naming the coding tool id (e.g. "antigravity", "claude-code", "pi"). */
  harness: string;
  model: string;
  state: SwarmMemberState;
  killed: boolean;
  task: string;
  lastReadSeq: number;
  lastPostSeq: number;
  lastPostTime: string;
  /** Additive Native Swarm telemetry & role metadata (v1.805.0). */
  swarmRole?: SwarmRoleKind;
  provider?: string;
  tokensIn?: number;
  tokensOut?: number;
  cachePct?: number | null;
  steps?: number;
  worktreeBranch?: string;
  streamState?: SwarmStreamState;
  streamNote?: string;
  childSessionId?: string;
}

export interface SwarmMessage {
  seq: number;
  agent: string;
  text: string;
  mentions: string[];
  time: string;
  done: boolean;
}

export interface SwarmSnapshot {
  active: boolean;
  source: SwarmSource;
  title: string;
  live: boolean;
  goal: SwarmGoal | null;
  threads: SwarmThread[];
  members: SwarmMember[];
  messages: SwarmMessage[];
  head: number;
  truncated: boolean;
  updatedAt: number;
  /** Additive per-model stream pool telemetry (defaults to `[]` when decoded). */
  streams?: SwarmStreamPool[];
}

export interface SwarmEdge {
  from: string;
  to: string;
  kind: "active" | "waiting" | "history";
  count: number;
  seq: number;
}

export interface SwarmThreadProgress {
  id: string;
  title: string;
  goal: string;
  tasks: string[];
  doneCount: number;
  totalCount: number;
  active: boolean;
  allDone: boolean;
}

export interface SwarmStateFrame {
  cursorSeq: number;
  atHead: boolean;
  /** 1-based position of cursorSeq within snap.messages (0 when empty). */
  stepIndex: number;
  totalSteps: number;
  memberStates: Record<string, SwarmMemberState>;
  visibleMembers: SwarmMember[];
  threads: SwarmThreadProgress[];
  doneTasks: number;
  totalTasks: number;
  activeMessage: SwarmMessage | null;
  messagesUpTo: SwarmMessage[];
  activeEdges: SwarmEdge[];
  waitingEdges: SwarmEdge[];
  mentionEdges: SwarmEdge[];
}

export interface HiveHexCell {
  id: string;
  kind: "coordinator" | "thread";
  q: number;
  r: number;
  cx: number;
  cy: number;
  radius: number;
  /** Pointy-top hexagon polygon vertices formatted for SVG `points`. */
  points: string;
  /** -1 for coordinator, 0..N-1 for thread cells. */
  threadIndex: number;
}

export interface HiveLayoutResult {
  coordinator: HiveHexCell;
  threads: HiveHexCell[];
  all: HiveHexCell[];
  viewBox: { x: number; y: number; width: number; height: number };
}

export interface MentionNodePosition {
  name: string;
  cx: number;
  cy: number;
  isCenter: boolean;
}

export interface MentionTreeNode extends MentionNodePosition {
  row: number;
  col: number;
  radius: number;
}

export interface MentionsTreeLayoutResult {
  nodes: MentionTreeNode[];
  viewBox: { x: number; y: number; width: number; height: number };
  rows: number;
}

export interface SwarmMentionEdgeStat {
  from: string;
  to: string;
  count: number;
  lastSeq: number;
  viaAll: boolean;
}

export interface SwarmMentionStats {
  /** Directed explicit mention edges (from -> to), excluding `@all` expansion. */
  directEdges: SwarmMentionEdgeStat[];
  /** Directed edges produced by `@all` broadcasts (from -> active recipients). */
  allEdges: SwarmMentionEdgeStat[];
  /** Count of `@all` broadcast messages up to the current cursor. */
  allBroadcastCount: number;
  /** Members that posted at least one message with zero mentions. */
  noMentionMembers: Set<string>;
  /** Number of no-mention posts per member name. */
  noMentionCounts: Record<string, number>;
  /** Sum of direct explicit mention edge counts. */
  totalDirectMentions: number;
}

export const SWARM_MAX_MERGED_MESSAGES = 1_000;

const VALID_SOURCES = new Set<string>(["antigravity", "team", "native", ""]);
const VALID_STATES = new Set<string>(["working", "waiting", "stopped", "killed", "done"]);
const VALID_SWARM_ROLES = new Set<string>(["lead", "doer", "reviewer", "researcher", "integrator"]);
const VALID_STREAM_STATES = new Set<string>(["active", "queued", "idle"]);

function obj(v: unknown): Record<string, unknown> | null {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

function str(v: unknown, max = 2_000): string {
  return typeof v === "string" ? (v.length > max ? v.slice(0, max) : v) : "";
}

function nonNegInt(v: unknown): number {
  return typeof v === "number" && Number.isFinite(v) && v >= 0 ? Math.floor(v) : 0;
}

function finiteNum(v: unknown): number {
  return typeof v === "number" && Number.isFinite(v) ? v : 0;
}

function normalizeState(raw: unknown, killed: boolean): SwarmMemberState {
  if (killed) return "killed";
  const s = typeof raw === "string" ? raw.trim().toLowerCase() : "";
  return VALID_STATES.has(s) ? (s as SwarmMemberState) : "waiting";
}

function decodeGoal(raw: unknown): SwarmGoal | null {
  const g = obj(raw);
  if (!g) return null;
  const title = str(g.title, 300).trim();
  const line = str(g.line, 1_000).trim();
  if (!title && !line) return null;
  return { title, line };
}

function decodeThreads(raw: unknown): SwarmThread[] {
  if (!Array.isArray(raw)) return [];
  const out: SwarmThread[] = [];
  const seen = new Set<string>();
  for (const item of raw.slice(0, 64)) {
    const t = obj(item);
    if (!t) continue;
    const id = str(t.id, 120).trim() || `thread-${out.length + 1}`;
    if (seen.has(id)) continue;
    seen.add(id);
    const title = str(t.title, 200).trim() || id;
    const goal = str(t.goal, 800).trim();
    const tasks: string[] = [];
    const seenTasks = new Set<string>();
    if (Array.isArray(t.tasks)) {
      for (const task of t.tasks.slice(0, 64)) {
        const name = str(task, 120).trim();
        if (name && !seenTasks.has(name)) {
          seenTasks.add(name);
          tasks.push(name);
        }
      }
    }
    out.push({ id, title, goal, tasks });
  }
  return out;
}

function optNonNegInt(v: unknown): number | undefined {
  return typeof v === "number" && Number.isFinite(v) && v >= 0 ? Math.floor(v) : undefined;
}

function optPct(v: unknown): number | null | undefined {
  if (v === null) return null;
  if (typeof v === "number" && Number.isFinite(v)) {
    return Math.max(0, Math.min(100, Math.round(v)));
  }
  return undefined;
}

function decodeStreams(raw: unknown): SwarmStreamPool[] {
  if (!Array.isArray(raw)) return [];
  const out: SwarmStreamPool[] = [];
  const seen = new Set<string>();
  for (const item of raw.slice(0, 64)) {
    const p = obj(item);
    if (!p) continue;
    const provider = str(p.provider, 120).trim();
    const model = str(p.model, 160).trim();
    const endpointKey = str(p.endpoint_key ?? p.endpointKey, 160).trim() || `${provider}:${model}` || `pool-${out.length + 1}`;
    if (seen.has(endpointKey)) continue;
    seen.add(endpointKey);
    const label = str(p.label, 160).trim() || model || provider || endpointKey;
    const cacheRaw = optPct(p.cache_pct ?? p.cachePct);
    out.push({
      endpointKey,
      provider,
      label,
      model,
      active: nonNegInt(p.active),
      maxStreams: nonNegInt(p.max_streams ?? p.maxStreams),
      queued: nonNegInt(p.queued),
      cachePct: cacheRaw === undefined ? null : cacheRaw,
    });
  }
  return out;
}

function decodeMembers(raw: unknown): SwarmMember[] {
  if (!Array.isArray(raw)) return [];
  const out: SwarmMember[] = [];
  const seen = new Set<string>();
  for (const item of raw.slice(0, 128)) {
    const m = obj(item);
    if (!m) continue;
    const name = str(m.name, 120).trim();
    if (!name || seen.has(name)) continue;
    seen.add(name);
    const killed = m.killed === true || m.state === "killed";
    const roleRaw = str(m.role, 32).trim().toLowerCase();
    const role: SwarmMemberRole = roleRaw === "coordinator" || name === "coordinator" ? "coordinator" : "worker";
    const member: SwarmMember = {
      name,
      role,
      harness: str(m.harness, 64).trim(),
      model: str(m.model, 160).trim(),
      state: normalizeState(m.state, killed),
      killed,
      task: str(m.task, 1_000).trim(),
      lastReadSeq: nonNegInt(m.last_read_seq ?? m.lastReadSeq),
      lastPostSeq: nonNegInt(m.last_post_seq ?? m.lastPostSeq),
      lastPostTime: str(m.last_post_time ?? m.lastPostTime, 64).trim(),
    };
    const swarmRoleRaw = str(m.swarm_role ?? m.swarmRole, 32).trim().toLowerCase();
    if (VALID_SWARM_ROLES.has(swarmRoleRaw)) member.swarmRole = swarmRoleRaw as SwarmRoleKind;
    const provider = str(m.provider, 120).trim();
    if (provider) member.provider = provider;
    const tokensIn = optNonNegInt(m.tokens_in ?? m.tokensIn);
    if (tokensIn !== undefined) member.tokensIn = tokensIn;
    const tokensOut = optNonNegInt(m.tokens_out ?? m.tokensOut);
    if (tokensOut !== undefined) member.tokensOut = tokensOut;
    const cachePct = optPct(m.cache_pct ?? m.cachePct);
    if (cachePct !== undefined) member.cachePct = cachePct;
    const steps = optNonNegInt(m.steps);
    if (steps !== undefined) member.steps = steps;
    const worktreeBranch = str(m.worktree_branch ?? m.worktreeBranch, 200).trim();
    if (worktreeBranch) member.worktreeBranch = worktreeBranch;
    const streamStateRaw = str(m.stream_state ?? m.streamState, 32).trim().toLowerCase();
    if (VALID_STREAM_STATES.has(streamStateRaw)) member.streamState = streamStateRaw as SwarmStreamState;
    const streamNote = str(m.stream_note ?? m.streamNote, 200).trim();
    if (streamNote) member.streamNote = streamNote;
    const childSessionId = str(m.child_session_id ?? m.childSessionId, 160).trim();
    if (childSessionId) member.childSessionId = childSessionId;
    out.push(member);
  }
  return out;
}

function decodeMessages(raw: unknown): SwarmMessage[] {
  if (!Array.isArray(raw)) return [];
  const bySeq = new Map<number, SwarmMessage>();
  for (const item of raw.slice(0, 2_000)) {
    const m = obj(item);
    if (!m) continue;
    const seq = nonNegInt(m.seq);
    if (seq <= 0) continue;
    const agent = str(m.agent, 120).trim() || "unknown";
    const text = str(m.text, 20_000);
    const mentions: string[] = [];
    const seenMentions = new Set<string>();
    if (Array.isArray(m.mentions)) {
      for (const target of m.mentions.slice(0, 64)) {
        const clean = str(target, 120).trim().replace(/^@/, "");
        if (clean && !seenMentions.has(clean)) {
          seenMentions.add(clean);
          mentions.push(clean);
        }
      }
    }
    const time = str(m.time, 64).trim();
    const done = m.done === true;
    bySeq.set(seq, { seq, agent, text, mentions, time, done });
  }
  return [...bySeq.values()].sort((a, b) => a.seq - b.seq);
}

/** Defensively decode a `GET /build/app/sessions/{sid}/swarm` response. */
export function decodeSwarmSnapshot(raw: unknown): SwarmSnapshot | null {
  const r = obj(raw);
  if (!r) return null;
  const sourceRaw = str(r.source, 40).trim().toLowerCase();
  const source: SwarmSource = VALID_SOURCES.has(sourceRaw) ? (sourceRaw as SwarmSource) : "";
  const messages = decodeMessages(r.messages);
  const maxMsgSeq = messages.length ? messages[messages.length - 1].seq : 0;
  const head = Math.max(nonNegInt(r.head), maxMsgSeq);
  return {
    active: r.active === true,
    source,
    title: str(r.title, 300).trim(),
    live: r.live === true,
    goal: decodeGoal(r.goal),
    threads: decodeThreads(r.threads),
    members: decodeMembers(r.members),
    messages,
    head,
    truncated: r.truncated === true,
    updatedAt: finiteNum(r.updated_at ?? r.updatedAt),
    streams: decodeStreams(r.streams),
  };
}

/**
 * Merge an incremental `?after=<head>` snapshot into the previous snapshot.
 * Deduplicates messages by `seq`, keeps sorted ascending order, and updates
 * live roster, threads, goal, title, live flag, streams, and head.
 */
export function mergeSwarmIncrement(prev: SwarmSnapshot | null, next: SwarmSnapshot): SwarmSnapshot {
  if (!prev || !next.active) return next;
  // Reset cleanly if head moved backwards (new swarm started from #1) or source switched.
  if (next.head < prev.head || (prev.source && next.source && prev.source !== next.source)) {
    return next;
  }
  const bySeq = new Map<number, SwarmMessage>();
  for (const m of prev.messages) bySeq.set(m.seq, m);
  for (const m of next.messages) bySeq.set(m.seq, m);
  let merged = [...bySeq.values()].sort((a, b) => a.seq - b.seq);
  let truncated = prev.truncated || next.truncated;
  if (merged.length > SWARM_MAX_MERGED_MESSAGES) {
    merged = merged.slice(merged.length - SWARM_MAX_MERGED_MESSAGES);
    truncated = true;
  }
  const lastSeq = merged.length ? merged[merged.length - 1].seq : 0;
  const nextStreams = next.streams ?? [];
  const prevStreams = prev.streams ?? [];
  return {
    active: next.active,
    source: next.source || prev.source,
    title: next.title || prev.title,
    live: next.live,
    goal: next.goal ?? prev.goal,
    threads: next.threads.length || !prev.threads.length ? next.threads : prev.threads,
    members: next.members.length || !prev.members.length ? next.members : prev.members,
    messages: merged,
    head: Math.max(prev.head, next.head, lastSeq),
    truncated,
    updatedAt: next.updatedAt || prev.updatedAt,
    streams: nextStreams.length || !prevStreams.length ? nextStreams : prevStreams,
  };
}

/** Detect whether a session's event log includes a swarm tool call. */
const SWARM_TOOL_NAME_RE = /(?:^|[:/_.])(?:swarm(?:_[a-z0-9_-]+)?|read_board)$/i;

export function eventsHaveSwarm(events: readonly CodeEvent[]): boolean {
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const e = events[i];
    if (e.type !== "tool") continue;
    const name = e.name.trim();
    if (name && SWARM_TOOL_NAME_RE.test(name)) return true;
    if (!name && /^swarm\b/i.test(e.title.trim())) return true;
  }
  return false;
}

/** Effective threads for Hive rendering: preserves planned threads, appends any
 *  unassigned workers cleanly, or groups all workers when no plan threads exist. */
export function resolveEffectiveThreads(snap: Pick<SwarmSnapshot, "threads" | "members">): SwarmThread[] {
  const workers = snap.members.filter((m) => m.role !== "coordinator" && m.name !== "coordinator");
  if (snap.threads.length === 0) {
    if (workers.length === 0) return [];
    return [
      {
        id: "workers",
        title: "Workers",
        goal: "",
        tasks: workers.map((w) => w.name),
      },
    ];
  }
  const assigned = new Set<string>();
  for (const t of snap.threads) {
    for (const task of t.tasks) assigned.add(task);
  }
  const unassigned = workers.filter((w) => !assigned.has(w.name)).map((w) => w.name);
  if (unassigned.length === 0) return snap.threads;
  return [
    ...snap.threads,
    {
      id: "unassigned",
      title: "Other workers",
      goal: "",
      tasks: unassigned,
    },
  ];
}

/**
 * Pure timeline replay engine: compute member states, thread completion counts,
 * active message, sender -> @mention edges, waiting-on dashed edges, and
 * aggregated mention history at `cursorSeq`.
 */
export function swarmStateAt(snap: SwarmSnapshot, cursorSeq?: number): SwarmStateFrame {
  const maxSeq = Math.max(snap.head, snap.messages.length ? snap.messages[snap.messages.length - 1].seq : 0);
  const effectiveCursor =
    cursorSeq === undefined || cursorSeq === null
      ? maxSeq
      : Math.max(0, Math.min(Math.floor(cursorSeq), maxSeq));
  const atHead = maxSeq === 0 || effectiveCursor >= maxSeq;

  const messagesUpTo = snap.messages.filter((m) => m.seq <= effectiveCursor);
  const exactIndex = snap.messages.findIndex((m) => m.seq === effectiveCursor);
  const activeMessage =
    effectiveCursor === 0
      ? null
      : exactIndex >= 0
        ? snap.messages[exactIndex]
        : messagesUpTo.length > 0
          ? messagesUpTo[messagesUpTo.length - 1]
          : null;
  const stepIndex = activeMessage ? snap.messages.findIndex((m) => m.seq === activeMessage.seq) + 1 : 0;

  // Build roster map (known members + any sender appearing in messagesUpTo).
  const memberMap = new Map<string, SwarmMember>();
  for (const m of snap.members) memberMap.set(m.name, m);
  for (const msg of messagesUpTo) {
    if (!memberMap.has(msg.agent)) {
      memberMap.set(msg.agent, {
        name: msg.agent,
        role: msg.agent === "coordinator" ? "coordinator" : "worker",
        harness: "",
        model: "",
        state: "waiting",
        killed: false,
        task: "",
        lastReadSeq: 0,
        lastPostSeq: msg.seq,
        lastPostTime: msg.time,
      });
    }
  }
  const visibleMembers = [...memberMap.values()];
  const allNames = visibleMembers.map((m) => m.name);

  // Track last done seq and last mention seq per member up to cursorSeq.
  const postedDone = new Set<string>();
  const lastDoneSeq = new Map<string, number>();
  const lastMentionedSeq = new Map<string, number>();
  const lastPostBy = new Map<string, number>();
  // Pending handoffs: key `${from}->${to}` => { from, to, seq }
  const pendingHandoffs = new Map<string, { from: string; to: string; seq: number }>();
  // Aggregated mention counts up to cursorSeq
  const mentionMap = new Map<string, SwarmEdge>();

  const statesFromHistory: Record<string, SwarmMemberState> = {};
  for (const m of visibleMembers) {
    statesFromHistory[m.name] = "waiting";
  }

  for (const msg of messagesUpTo) {
    lastPostBy.set(msg.agent, msg.seq);
    // Any pending handoff where `msg.agent` was the target is now answered.
    for (const [k, h] of pendingHandoffs.entries()) {
      if (h.to === msg.agent) pendingHandoffs.delete(k);
    }

    const explicitSet = new Set(
      msg.mentions
        .map((m) => m.trim().replace(/^@/, "").toLowerCase())
        .filter((m) => m && m !== "all"),
    );
    const targets = expandMentions(msg.mentions, msg.agent, allNames, memberMap);
    if (msg.done) {
      postedDone.add(msg.agent);
      lastDoneSeq.set(msg.agent, msg.seq);
      statesFromHistory[msg.agent] = "done";
      for (const target of targets) {
        if (target === msg.agent) continue;
        const isExplicit = explicitSet.has(target.toLowerCase());
        if (isExplicit) {
          lastMentionedSeq.set(target, msg.seq);
          postedDone.delete(target);
          statesFromHistory[target] = "working";
        } else if (statesFromHistory[target] !== "done") {
          lastMentionedSeq.set(target, msg.seq);
          statesFromHistory[target] = "working";
        }
        recordMentionEdge(mentionMap, msg.agent, target, msg.seq);
      }
    } else if (targets.length > 0) {
      statesFromHistory[msg.agent] = "waiting";
      for (const target of targets) {
        if (target === msg.agent) continue;
        const isExplicit = explicitSet.has(target.toLowerCase());
        if (isExplicit) {
          lastMentionedSeq.set(target, msg.seq);
          postedDone.delete(target);
          statesFromHistory[target] = "working";
        } else if (statesFromHistory[target] !== "done") {
          lastMentionedSeq.set(target, msg.seq);
          statesFromHistory[target] = "working";
        }
        pendingHandoffs.set(`${msg.agent}->${target}`, { from: msg.agent, to: target, seq: msg.seq });
        recordMentionEdge(mentionMap, msg.agent, target, msg.seq);
      }
    } else {
      statesFromHistory[msg.agent] = "working";
    }
  }

  // Finalize memberStates: at head, combine live roster with [done] completions;
  // in the past, rely on reconstructed history states.
  const memberStates: Record<string, SwarmMemberState> = {};
  if (atHead) {
    for (const m of visibleMembers) {
      if (m.killed || m.state === "killed") {
        memberStates[m.name] = "killed";
      } else if (m.state === "working") {
        memberStates[m.name] = "working";
      } else if (m.state === "done") {
        memberStates[m.name] = "done";
      } else {
        const doneAt = lastDoneSeq.get(m.name) ?? 0;
        const mentionedAt = lastMentionedSeq.get(m.name) ?? 0;
        if (doneAt > 0 && doneAt >= mentionedAt) {
          memberStates[m.name] = "done";
        } else {
          memberStates[m.name] = m.state;
        }
      }
    }
  } else {
    for (const m of visibleMembers) {
      memberStates[m.name] = statesFromHistory[m.name] ?? "waiting";
    }
  }

  // Active edges for activeMessage.
  const activeEdges: SwarmEdge[] = [];
  const activeKeySet = new Set<string>();
  if (activeMessage) {
    const targets = expandMentions(activeMessage.mentions, activeMessage.agent, allNames, memberMap);
    for (const target of targets) {
      if (target === activeMessage.agent) continue;
      const key = `${activeMessage.agent}->${target}`;
      if (activeKeySet.has(key)) continue;
      activeKeySet.add(key);
      activeEdges.push({
        from: activeMessage.agent,
        to: target,
        kind: "active",
        count: 1,
        seq: activeMessage.seq,
      });
    }
  }

  // Waiting edges: unresolved handoffs not already drawn as activeEdges.
  const waitingEdges: SwarmEdge[] = [];
  for (const [k, h] of pendingHandoffs.entries()) {
    if (activeKeySet.has(k)) continue;
    const toState = memberStates[h.to];
    if (toState === "done" || toState === "killed") continue;
    const fromPost = lastPostBy.get(h.from) ?? 0;
    if (fromPost > h.seq) continue;
    waitingEdges.push({
      from: h.from,
      to: h.to,
      kind: "waiting",
      count: 1,
      seq: h.seq,
    });
  }

  // Thread progress counts.
  const effectiveThreads = resolveEffectiveThreads(snap);
  const activeInvolved = new Set<string>();
  if (activeMessage) {
    activeInvolved.add(activeMessage.agent);
    for (const e of activeEdges) activeInvolved.add(e.to);
  }

  const threads: SwarmThreadProgress[] = effectiveThreads.map((t) => {
    let doneCount = 0;
    let hasWorking = false;
    for (const taskName of t.tasks) {
      const st = memberStates[taskName];
      const completed = st === "done" || (st === "killed" && postedDone.has(taskName));
      if (completed) doneCount += 1;
      if (st === "working" || activeInvolved.has(taskName)) hasWorking = true;
    }
    const totalCount = t.tasks.length;
    const allDone = totalCount > 0 && doneCount === totalCount;
    return {
      id: t.id,
      title: t.title,
      goal: t.goal,
      tasks: t.tasks,
      doneCount,
      totalCount,
      active: !allDone && hasWorking,
      allDone,
    };
  });

  let doneTasks = 0;
  let totalTasks = 0;
  for (const t of threads) {
    doneTasks += t.doneCount;
    totalTasks += t.totalCount;
  }

  return {
    cursorSeq: effectiveCursor,
    atHead,
    stepIndex,
    totalSteps: snap.messages.length,
    memberStates,
    visibleMembers,
    threads,
    doneTasks,
    totalTasks,
    activeMessage,
    messagesUpTo,
    activeEdges,
    waitingEdges,
    mentionEdges: [...mentionMap.values()],
  };
}

function expandMentions(
  mentions: readonly string[],
  sender: string,
  allNames: readonly string[],
  memberMap: ReadonlyMap<string, SwarmMember>,
): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const raw of mentions) {
    const clean = raw.trim().replace(/^@/, "");
    if (!clean) continue;
    if (clean.toLowerCase() === "all") {
      for (const name of allNames) {
        if (name === sender || seen.has(name)) continue;
        const m = memberMap.get(name);
        if (m?.killed) continue;
        seen.add(name);
        out.push(name);
        if (out.length >= 12) break;
      }
      continue;
    }
    if (clean !== sender && !seen.has(clean)) {
      seen.add(clean);
      out.push(clean);
    }
  }
  return out;
}

function recordMentionEdge(map: Map<string, SwarmEdge>, from: string, to: string, seq: number): void {
  const key = `${from}->${to}`;
  const existing = map.get(key);
  if (existing) {
    existing.count += 1;
    existing.seq = Math.max(existing.seq, seq);
  } else {
    map.set(key, { from, to, kind: "history", count: 1, seq });
  }
}

// ── Hexagonal Honeycomb Layout ──────────────────────────────────────────────

const SQRT3 = Math.sqrt(3);

/** Pointy-top hexagon vertices around (cx, cy) with circumradius R. */
export function hexPoints(cx: number, cy: number, radius: number): string {
  const pts: string[] = [];
  for (let i = 0; i < 6; i += 1) {
    const rad = ((60 * i - 30) * Math.PI) / 180;
    const x = cx + radius * Math.cos(rad);
    const y = cy + radius * Math.sin(rad);
    pts.push(`${round2(x)},${round2(y)}`);
  }
  return pts.join(" ");
}

function round2(n: number): number {
  return Math.round(n * 100) / 100;
}

/** Balanced axial coordinates for thread count N (ring 1 for 1..6, ring 2 for 7..18). */
function ringCoordsFor(count: number): Array<[number, number]> {
  if (count <= 0) return [];
  if (count === 1) return [[1, 0]];
  if (count === 2) return [[-1, 0], [1, 0]];
  if (count === 3) return [[0, -1], [1, 0], [-1, 1]];
  // Ring 1 (6 balanced neighbors around center, clockwise from top-left)
  const ring1: Array<[number, number]> = [
    [0, -1],
    [1, -1],
    [1, 0],
    [0, 1],
    [-1, 1],
    [-1, 0],
  ];
  if (count <= 6) return ring1.slice(0, count);
  // Ring 2 (12 hexes around ring 1, axial distance = 2)
  const ring2: Array<[number, number]> = [
    [0, -2],
    [1, -2],
    [2, -2],
    [2, -1],
    [2, 0],
    [1, 1],
    [0, 2],
    [-1, 2],
    [-2, 2],
    [-2, 1],
    [-2, 0],
    [-1, -1],
  ];
  const combined = [...ring1, ...ring2];
  // Ring 3 fallback if ever > 18 threads (procedural axial ring walk).
  if (count > combined.length) {
    const dirs: Array<[number, number]> = [
      [1, 0],
      [0, 1],
      [-1, 1],
      [-1, 0],
      [0, -1],
      [1, -1],
    ];
    let ring = 3;
    while (combined.length < count) {
      let q = 0;
      let r = -ring;
      for (let side = 0; side < 6 && combined.length < count; side += 1) {
        const [dq, dr] = dirs[side];
        for (let step = 0; step < ring && combined.length < count; step += 1) {
          combined.push([q, r]);
          q += dq;
          r += dr;
        }
      }
      ring += 1;
    }
  }
  return combined.slice(0, count);
}

/**
 * Pure hexagonal honeycomb layout placing Coordinator at `(0, 0)` and thread
 * hexagons cleanly around it with mathematically guaranteed zero overlap.
 */
export function hiveLayout(
  threads: readonly Pick<SwarmThread, "id">[],
  opts: { radius?: number; gap?: number; padding?: number } = {},
): HiveLayoutResult {
  const radius = opts.radius ?? 84;
  const gap = opts.gap ?? 14;
  const padding = opts.padding ?? 28;
  // Flat-to-flat distance between adjacent pointy-top hexes is sqrt(3) * radius.
  const step = SQRT3 * radius + gap;

  const coordinator: HiveHexCell = {
    id: "coordinator",
    kind: "coordinator",
    q: 0,
    r: 0,
    cx: 0,
    cy: 0,
    radius,
    points: hexPoints(0, 0, radius),
    threadIndex: -1,
  };

  const coords = ringCoordsFor(threads.length);
  const threadCells: HiveHexCell[] = threads.map((t, i) => {
    const [q, r] = coords[i];
    const cx = round2(step * (q + r / 2));
    const cy = round2(step * ((r * SQRT3) / 2));
    return {
      id: t.id,
      kind: "thread",
      q,
      r,
      cx,
      cy,
      radius,
      points: hexPoints(cx, cy, radius),
      threadIndex: i,
    };
  });

  const all = [coordinator, ...threadCells];
  const halfW = (SQRT3 / 2) * radius;
  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  for (const cell of all) {
    minX = Math.min(minX, cell.cx - halfW);
    maxX = Math.max(maxX, cell.cx + halfW);
    minY = Math.min(minY, cell.cy - radius);
    maxY = Math.max(maxY, cell.cy + radius);
  }
  const viewBox = {
    x: round2(minX - padding),
    y: round2(minY - padding),
    width: round2(maxX - minX + padding * 2),
    height: round2(maxY - minY + padding * 2),
  };

  return { coordinator, threads: threadCells, all, viewBox };
}

/** Position 1..N member chips neatly inside a thread hexagon below its title header. */
export function memberPositionsInHex(
  cx: number,
  cy: number,
  radius: number,
  count: number,
): Array<{ x: number; y: number }> {
  if (count <= 0) return [];
  if (count === 1) return [{ x: round2(cx), y: round2(cy + radius * 0.14) }];
  if (count === 2) {
    const dx = radius * 0.34;
    const y = cy + radius * 0.14;
    return [
      { x: round2(cx - dx), y: round2(y) },
      { x: round2(cx + dx), y: round2(y) },
    ];
  }
  if (count === 3) {
    const dx = radius * 0.34;
    return [
      { x: round2(cx - dx), y: round2(cy - radius * 0.02) },
      { x: round2(cx + dx), y: round2(cy - radius * 0.02) },
      { x: round2(cx), y: round2(cy + radius * 0.42) },
    ];
  }
  if (count === 4) {
    const dx = radius * 0.32;
    return [
      { x: round2(cx - dx), y: round2(cy - radius * 0.04) },
      { x: round2(cx + dx), y: round2(cy - radius * 0.04) },
      { x: round2(cx - dx), y: round2(cy + radius * 0.4) },
      { x: round2(cx + dx), y: round2(cy + radius * 0.4) },
    ];
  }
  // 5..6 members: 3 on middle row + remainder on lower row.
  const shown = Math.min(count, 6);
  const topCount = 3;
  const botCount = shown - topCount;
  const pts: Array<{ x: number; y: number }> = [];
  const topSpread = radius * 0.44;
  for (let i = 0; i < topCount; i += 1) {
    const t = (i / (topCount - 1)) * 2 - 1;
    pts.push({ x: round2(cx + t * topSpread), y: round2(cy - radius * 0.04) });
  }
  const botSpread = botCount === 1 ? 0 : botCount === 2 ? radius * 0.28 : radius * 0.38;
  for (let i = 0; i < botCount; i += 1) {
    const t = botCount === 1 ? 0 : (i / (botCount - 1)) * 2 - 1;
    pts.push({ x: round2(cx + t * botSpread), y: round2(cy + radius * 0.4) });
  }
  return pts;
}

/** Hub-and-spoke layout for the Mentions SVG graph (Coordinator centered if present). */
export function mentionsLayout(
  members: readonly Pick<SwarmMember, "name" | "role">[],
  opts: { radius?: number; padding?: number } = {},
): { nodes: MentionNodePosition[]; viewBox: { x: number; y: number; width: number; height: number } } {
  const ringRadius = opts.radius ?? 140;
  const padding = opts.padding ?? 68;
  const coord = members.find((m) => m.role === "coordinator" || m.name === "coordinator");
  const ringMembers = members.filter((m) => m !== coord);

  const nodes: MentionNodePosition[] = [];
  if (coord) {
    nodes.push({ name: coord.name, cx: 0, cy: 0, isCenter: true });
  }
  const count = ringMembers.length;
  for (let i = 0; i < count; i += 1) {
    const angle = -Math.PI / 2 + (2 * Math.PI * i) / Math.max(1, count);
    const r = count === 1 && !coord ? 0 : ringRadius;
    nodes.push({
      name: ringMembers[i].name,
      cx: round2(r * Math.cos(angle)),
      cy: round2(r * Math.sin(angle)),
      isCenter: false,
    });
  }

  const extent = count > 0 ? ringRadius + padding : padding + 40;
  return {
    nodes,
    viewBox: { x: -extent, y: -extent, width: extent * 2, height: extent * 2 },
  };
}

/** Infer one of the 5 Swarm visual role kinds from explicit `swarmRole`, `role`, or member name. */
export function inferSwarmRole(member: Pick<SwarmMember, "name" | "role" | "swarmRole">): SwarmRoleKind {
  if (member.swarmRole && VALID_SWARM_ROLES.has(member.swarmRole)) {
    return member.swarmRole;
  }
  const lower = member.name.trim().toLowerCase();
  if (member.role === "coordinator" || lower === "coordinator" || lower === "lead" || /^(?:coord|lead)(?:[-_.\s]|$)/.test(lower)) {
    return "lead";
  }
  const parts = lower.split(/[^a-z0-9]+/).filter(Boolean);
  const matchesAny = (re: RegExp) => re.test(lower) || parts.some((p) => re.test(p));
  if (matchesAny(/^(?:rev|review|verif)/)) return "reviewer";
  if (matchesAny(/^(?:research|audit|explor|scout)/)) return "researcher";
  if (matchesAny(/^(?:integrat|merge|ship|release)/)) return "integrator";
  return "doer";
}

/**
 * Pure top-down hierarchical layout for the Mentions graph:
 * places Coordinator centered on row 0 and workers in balanced, tidy rows
 * underneath with mathematically guaranteed zero overlap and generous room
 * for directed arrows, edge count badges, `@all` dashed links, and
 * no-mention rings.
 */
export function mentionsTreeLayout(
  members: readonly Pick<SwarmMember, "name" | "role">[],
  opts: {
    nodeRadius?: number;
    coordRadius?: number;
    colGap?: number;
    rowGap?: number;
    maxPerRow?: number;
    padding?: number;
  } = {},
): MentionsTreeLayoutResult {
  const coordRadius = opts.coordRadius ?? 26;
  const nodeRadius = opts.nodeRadius ?? 22;
  const colGap = Math.max(opts.colGap ?? 136, nodeRadius * 2 + 54);
  const rowGap = Math.max(opts.rowGap ?? 124, coordRadius + nodeRadius + 56);
  const padding = opts.padding ?? 68;

  const coord = members.find((m) => m.role === "coordinator" || m.name === "coordinator");
  const workers = members.filter((m) => m !== coord);

  const nodes: MentionTreeNode[] = [];
  if (coord) {
    nodes.push({
      name: coord.name,
      cx: 0,
      cy: 0,
      isCenter: true,
      row: 0,
      col: 0,
      radius: coordRadius,
    });
  }

  const workerCount = workers.length;
  let workerRows = 0;
  if (workerCount > 0) {
    const defaultMaxPerRow =
      workerCount <= 4 ? workerCount : workerCount <= 8 ? Math.ceil(workerCount / 2) : 5;
    const perRow = Math.max(1, opts.maxPerRow ?? defaultMaxPerRow);
    const numRows = Math.ceil(workerCount / perRow);
    workerRows = numRows;
    // Distribute workers evenly across numRows so rows stay visually balanced.
    const baseSize = Math.floor(workerCount / numRows);
    const extra = workerCount % numRows;
    let cursor = 0;
    for (let r = 0; r < numRows; r += 1) {
      const countInRow = baseSize + (r < extra ? 1 : 0);
      const y = round2((coord ? r + 1 : r) * rowGap);
      for (let c = 0; c < countInRow; c += 1) {
        const x = round2((c - (countInRow - 1) / 2) * colGap);
        nodes.push({
          name: workers[cursor].name,
          cx: x,
          cy: y,
          isCenter: false,
          row: coord ? r + 1 : r,
          col: c,
          radius: nodeRadius,
        });
        cursor += 1;
      }
    }
  }

  if (nodes.length === 0) {
    return {
      nodes: [],
      viewBox: { x: -padding, y: -padding, width: padding * 2, height: padding * 2 },
      rows: 0,
    };
  }

  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  for (const n of nodes) {
    minX = Math.min(minX, n.cx - n.radius);
    maxX = Math.max(maxX, n.cx + n.radius);
    minY = Math.min(minY, n.cy - n.radius);
    maxY = Math.max(maxY, n.cy + n.radius);
  }

  const contentW = maxX - minX + padding * 2;
  const width = round2(Math.max(240, contentW));
  const x = round2((minX + maxX) / 2 - width / 2);

  const topPad = padding * 0.72;
  const botPad = padding * 0.93;
  const contentH = maxY - minY + topPad + botPad;
  const height = round2(Math.max(180, contentH));
  const extraH = Math.max(0, height - contentH);
  const y = round2(minY - topPad - extraH / 2);

  const viewBox = { x, y, width, height };

  return {
    nodes,
    viewBox,
    rows: (coord ? 1 : 0) + workerRows,
  };
}

const VALID_MENTION_NAME_RE = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/;

/**
 * Aggregate directed explicit `(from -> to)` mention counts, `@all` broadcast
 * edge counts, and the set of members that posted at least one message with no
 * valid outgoing mentions up to the current cursor.
 */
export function buildSwarmMentionStats(
  messagesUpTo: readonly SwarmMessage[],
  members: readonly Pick<SwarmMember, "name" | "killed">[],
): SwarmMentionStats {
  const memberMap = new Map<string, { name: string; killed: boolean }>();
  for (const m of members) memberMap.set(m.name, { name: m.name, killed: m.killed });
  for (const msg of messagesUpTo) {
    if (!memberMap.has(msg.agent)) memberMap.set(msg.agent, { name: msg.agent, killed: false });
  }
  const allNames = [...memberMap.keys()];

  const directMap = new Map<string, SwarmMentionEdgeStat>();
  const allMap = new Map<string, SwarmMentionEdgeStat>();
  const noMentionMembers = new Set<string>();
  const noMentionCounts: Record<string, number> = {};
  let allBroadcastCount = 0;
  let totalDirectMentions = 0;

  const bump = (map: Map<string, SwarmMentionEdgeStat>, from: string, to: string, seq: number, viaAll: boolean) => {
    const key = `${from}->${to}`;
    const existing = map.get(key);
    if (existing) {
      existing.count += 1;
      existing.lastSeq = Math.max(existing.lastSeq, seq);
    } else {
      map.set(key, { from, to, count: 1, lastSeq: seq, viaAll });
    }
  };

  for (const msg of messagesUpTo) {
    let hasAll = false;
    const seenDirect = new Set<string>();
    for (const rawTarget of msg.mentions) {
      const trimmed = rawTarget.trim();
      if (!trimmed) continue;
      const target = trimmed.startsWith("@") ? trimmed.slice(1) : trimmed;
      if (!target) continue;
      if (target.toLowerCase() === "all") {
        hasAll = true;
        continue;
      }
      if (!memberMap.has(target) && !VALID_MENTION_NAME_RE.test(target)) continue;
      if (target === msg.agent || seenDirect.has(target)) continue;
      seenDirect.add(target);
      bump(directMap, msg.agent, target, msg.seq, false);
      totalDirectMentions += 1;
    }
    if (hasAll) {
      allBroadcastCount += 1;
      for (const name of allNames) {
        if (name === msg.agent) continue;
        if (memberMap.get(name)?.killed) continue;
        bump(allMap, msg.agent, name, msg.seq, true);
      }
    }
    if (seenDirect.size === 0 && !hasAll) {
      noMentionMembers.add(msg.agent);
      noMentionCounts[msg.agent] = (noMentionCounts[msg.agent] ?? 0) + 1;
    }
  }

  return {
    directEdges: [...directMap.values()],
    allEdges: [...allMap.values()],
    allBroadcastCount,
    noMentionMembers,
    noMentionCounts,
    totalDirectMentions,
  };
}

function parseClockSeconds(raw: string): number | null {
  const s = raw.trim();
  if (!s) return null;
  const isoMs = Date.parse(s.includes("T") ? s : s.replace(" ", "T"));
  if (Number.isFinite(isoMs)) return isoMs / 1000;
  const m = s.match(/(\d{1,2}):(\d{2})(?::(\d{2}))?/);
  if (!m) return null;
  const hh = Number(m[1]);
  const mm = Number(m[2]);
  const ss = m[3] ? Number(m[3]) : 0;
  return hh * 3600 + mm * 60 + ss;
}

/** Step delay in ms for Graph timeline playback and GIF export under `even` vs `realtime` pacing. */
export function swarmPlaybackDelayMs(
  prevMsg: Pick<SwarmMessage, "time"> | null | undefined,
  nextMsg: Pick<SwarmMessage, "time"> | null | undefined,
  pacing: SwarmPlaybackPacing,
  speed: 1 | 2,
): number {
  const baseEven = speed === 2 ? 600 : 1_200;
  if (pacing !== "realtime" || !prevMsg || !nextMsg) return baseEven;
  const t0 = parseClockSeconds(prevMsg.time);
  const t1 = parseClockSeconds(nextMsg.time);
  if (t0 === null || t1 === null) return baseEven;
  let diffSec = t1 - t0;
  if (diffSec < 0) diffSec += 86_400;
  if (diffSec <= 0) return Math.round(baseEven * 0.45);
  // Map real seconds smoothly into a watchable range [350ms, 3400ms] scaled by speed.
  const scaledMs = Math.round((diffSec * 1000) / (speed === 2 ? 20 : 10));
  return Math.max(350, Math.min(3_400, scaledMs));
}

/** Compact short model display name for tight SVG slots. */
export function shortModelLabel(model: string, max = 14): string {
  const trimmed = model.trim();
  if (!trimmed) return "";
  const slash = trimmed.lastIndexOf("/");
  const base = slash >= 0 ? trimmed.slice(slash + 1) : trimmed;
  return clipLabel(base, max);
}

/** Format token count cleanly (`14200` -> `14.2k`, `1250000` -> `1.3M`). */
export function formatCompactTokens(n: number): string {
  if (!Number.isFinite(n) || n < 0) return "0";
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(n >= 10_000 ? 0 : 1)}k`;
  return String(Math.floor(n));
}

/** Format a board timestamp ("2026-12-23 16:09:15" or ISO) into a crisp HH:MM:SS clock label. */
export function swarmShortTime(raw: string): string {
  const s = raw.trim();
  if (!s) return "";
  const m = s.match(/(\d{2}:\d{2}:\d{2})/);
  if (m) return m[1];
  const m2 = s.match(/(\d{2}:\d{2})/);
  return m2 ? m2[1] : s.slice(0, 16);
}

/** Human label for a member state (plain words, VOCABULARY.md-clean). */
export function swarmStateLabel(state: SwarmMemberState): string {
  switch (state) {
    case "working":
      return "Working";
    case "done":
      return "Done";
    case "killed":
      return "Killed";
    case "stopped":
      return "Stopped";
    default:
      return "Waiting";
  }
}

/** Short 1-2 letter monogram for a worker without a brand mark. */
export function memberMonogram(name: string): string {
  const parts = name
    .replace(/[^a-zA-Z0-9]+/g, " ")
    .trim()
    .split(/\s+/)
    .filter(Boolean);
  if (parts.length >= 2) return `${parts[0][0]}${parts[1][0]}`.toUpperCase();
  return (parts[0]?.slice(0, 2) || "?").toUpperCase();
}

/** Truncate label for SVG text slots. */
export function clipLabel(text: string, max: number): string {
  const s = text.trim();
  return s.length > max ? `${s.slice(0, Math.max(1, max - 1))}…` : s;
}

const MENTION_TOKEN_RE = /@[a-zA-Z0-9][a-zA-Z0-9_-]{0,23}/g;
const MENTION_BEFORE_BLOCK = /[A-Za-z0-9_.+:/-]/;

/** Split message text into plain and `@mention` spans using a strict leading
 *  boundary guard so emails (`user@example.com`) and scoped package paths
 *  (`npm:@scope/pkg`, `@types/react`) are never rendered as mention pills. */
export function tokenizeSwarmMentions(text: string): Array<{ text: string; mention: boolean }> {
  const out: Array<{ text: string; mention: boolean }> = [];
  let lastIdx = 0;
  MENTION_TOKEN_RE.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = MENTION_TOKEN_RE.exec(text)) !== null) {
    const start = match.index;
    const end = start + match[0].length;
    const prevCh = start > 0 ? text[start - 1] : "";
    const nextCh = end < text.length ? text[end] : "";
    if ((prevCh && MENTION_BEFORE_BLOCK.test(prevCh)) || nextCh === "/") {
      continue;
    }
    if (start > lastIdx) out.push({ text: text.slice(lastIdx, start), mention: false });
    out.push({ text: match[0], mention: true });
    lastIdx = end;
  }
  if (lastIdx < text.length) out.push({ text: text.slice(lastIdx), mention: false });
  return out;
}
