"use client";

/**
 * Contextual Swarm / Hive visualizer for Build › Code and Chat › Code (v1.799.0 -> v1.805.0).
 *
 * Mounts ONLY when the user opens the contextual Swarm tab on a session that
 * has an active or recorded swarm (Antigravity `/swarm`, multi-tool team, or
 * Iron Jarvis Native Swarm), polling the configured snapshot endpoint only
 * while shown and the window is visible (zero background polling when closed
 * or hidden).
 */

import { Fragment, useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  ChevronLeft,
  ChevronRight,
  Download,
  Hexagon,
  Loader2,
  Maximize2,
  Minimize2,
  Pause,
  Play,
  RefreshCw,
  SkipBack,
  Users,
} from "lucide-react";
import { get } from "@/lib/api";
import { onTabListKeyDown } from "@/lib/tabListKeyDown";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import { ToolMark, hasToolMark } from "@/components/buildCode/ToolMark";
import {
  SWARM_ROLE_SPECS,
  SwarmRoleAvatar,
  SwarmRoleAvatarSvg,
  swarmRoleLabel,
} from "@/components/buildCode/SwarmRoleAvatar";
import {
  buildSwarmMentionStats,
  clipLabel,
  decodeSwarmSnapshot,
  formatCompactTokens,
  hiveLayout,
  inferSwarmRole,
  memberPositionsInHex,
  mentionsTreeLayout,
  mergeSwarmIncrement,
  shortModelLabel,
  swarmPlaybackDelayMs,
  swarmShortTime,
  swarmStateAt,
  swarmStateLabel,
  tokenizeSwarmMentions,
  type SwarmMember,
  type SwarmMemberState,
  type SwarmMessage,
  type SwarmPlaybackPacing,
  type SwarmSnapshot,
  type SwarmStateFrame,
  type SwarmStreamPool,
} from "@/lib/buildSwarm";
import { downloadSwarmGif, exportSwarmGif, swarmGifFilename } from "@/lib/swarmGifExport";

/** Poll cadence while the swarm has active work. */
export const SWARM_LIVE_POLL_MS = 2_500;
/** Poll cadence once the swarm has settled. */
export const SWARM_SETTLED_POLL_MS = 12_000;

export type SwarmSubTab = "overview" | "board" | "members" | "graph";
export type SwarmGraphMode = "hive" | "mentions";

export interface SwarmPaneProps {
  sessionId: string;
  /** False pauses all polling immediately. */
  visible: boolean;
  /** Controlled expanded overlay state (falls back to internal state when omitted). */
  expanded?: boolean;
  onExpandedChange?: (next: boolean) => void;
  /** Optional custom swarm endpoint overriding `/build/app/sessions/{id}/swarm` (e.g. Chat › Code). */
  endpoint?: string;
  /** Optional externally pushed live snapshot/SSE update merged without breaking polling. */
  liveSnapshot?: SwarmSnapshot | null;
  /** Optional callback when a user selects/opens a worker (e.g. jump to its steps/transcript). */
  onSelectWorker?: (member: SwarmMember) => void;
}

function errText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function sourceBadgeLabel(source: SwarmSnapshot["source"]): string {
  if (source === "antigravity") return "Antigravity";
  if (source === "team") return "Team";
  if (source === "native") return "Jarvis";
  return "";
}

function stateBadgeClass(state: SwarmMemberState, queued = false): string {
  if (queued) return "border-tone-warn/35 bg-tone-warn/15 text-tone-warn";
  switch (state) {
    case "working":
      return "border-accent/35 bg-accent/15 text-accent-soft";
    case "done":
      return "border-tone-success/35 bg-tone-success/15 text-tone-success";
    case "killed":
      return "border-tone-danger/35 bg-tone-danger/15 text-tone-danger";
    case "stopped":
      return "border-white/15 bg-white/[0.05] text-zinc-400";
    default:
      return "border-tone-warn/35 bg-tone-warn/12 text-tone-warn";
  }
}

/** Render message text with highlighted `@mention` inline pills. */
function RichSwarmText({ text }: { text: string }) {
  const parts = tokenizeSwarmMentions(text);
  return (
    <>
      {parts.map((part, i) =>
        part.mention ? (
          <span
            key={i}
            data-testid="swarm-mention-pill"
            className="mx-0.5 inline-block rounded bg-accent/15 px-1 py-0 text-[11px] font-medium text-accent-soft"
          >
            {part.text}
          </span>
        ) : (
          <Fragment key={i}>{part.text}</Fragment>
        ),
      )}
    </>
  );
}

/** Quadratic curved path + exact midpoint coordinates for edge count badges. */
function curvedEdgeGeometry(
  x1: number,
  y1: number,
  x2: number,
  y2: number,
  bow = 18,
  trimStartDist = 18,
  trimEndDist = 20,
): { d: string; midX: number; midY: number } {
  const dx = x2 - x1;
  const dy = y2 - y1;
  const dist = Math.hypot(dx, dy);
  if (dist < 1) {
    return { d: `M ${x1} ${y1} L ${x2} ${y2}`, midX: (x1 + x2) / 2, midY: (y1 + y2) / 2 };
  }
  const trimStart = Math.min(trimStartDist, dist * 0.24);
  const trimEnd = Math.min(trimEndDist, dist * 0.26);
  const ux = dx / dist;
  const uy = dy / dist;
  const sx = x1 + ux * trimStart;
  const sy = y1 + uy * trimStart;
  const ex = x2 - ux * trimEnd;
  const ey = y2 - uy * trimEnd;
  const mx = (sx + ex) / 2 - uy * bow;
  const my = (sy + ey) / 2 + ux * bow;
  // Exact quadratic bezier point at t = 0.5
  const midX = 0.25 * sx + 0.5 * mx + 0.25 * ex;
  const midY = 0.25 * sy + 0.5 * my + 0.25 * ey;
  return {
    d: `M ${sx.toFixed(1)} ${sy.toFixed(1)} Q ${mx.toFixed(1)} ${my.toFixed(1)} ${ex.toFixed(1)} ${ey.toFixed(1)}`,
    midX,
    midY,
  };
}

// ── Compact Stream Gauge Strip ──────────────────────────────────────────────

function SwarmStreamStrip({ streams }: { streams: readonly SwarmStreamPool[] }) {
  if (streams.length === 0) return null;
  return (
    <div
      data-testid="swarm-stream-strip"
      aria-label="Model stream load"
      className="flex flex-wrap items-center gap-1.5"
    >
      {streams.map((pool, idx) => {
        const pct = pool.maxStreams > 0 ? Math.min(100, Math.round((pool.active / pool.maxStreams) * 100)) : 0;
        const saturated = pool.maxStreams > 0 && pool.active >= pool.maxStreams;
        const hasQueue = pool.queued > 0;
        return (
          <div
            key={pool.endpointKey || idx}
            data-testid={`swarm-stream-pool-${idx}`}
            className={`inline-flex items-center gap-1.5 rounded-lg border px-2 py-1 text-[11px] ${
              hasQueue
                ? "border-tone-warn/30 bg-tone-warn/[0.08] text-zinc-200"
                : saturated
                  ? "border-accent/30 bg-accent/[0.08] text-zinc-200"
                  : "border-white/[0.08] bg-ink-900/70 text-zinc-300"
            }`}
          >
            <span className="max-w-[11rem] truncate font-medium text-zinc-100">{pool.label}</span>
            <span className="text-zinc-500" aria-hidden>
              ·
            </span>
            <span className="font-mono tabular-nums text-zinc-200">
              {pool.active}/{pool.maxStreams} streams
            </span>
            <span
              className="inline-block h-1.5 w-8 overflow-hidden rounded-full bg-white/[0.08]"
              aria-hidden
            >
              <span
                className={`block h-full rounded-full ${
                  hasQueue ? "bg-tone-warn" : saturated ? "bg-accent" : "bg-tone-success"
                }`}
                style={{ width: `${pct}%` }}
              />
            </span>
            {pool.cachePct !== null ? (
              <>
                <span className="text-zinc-500" aria-hidden>
                  ·
                </span>
                <span className="font-mono tabular-nums text-tone-success">{pool.cachePct}% cached</span>
              </>
            ) : null}
            {hasQueue ? (
              <>
                <span className="text-zinc-500" aria-hidden>
                  ·
                </span>
                <span className="font-mono font-medium tabular-nums text-tone-warn">
                  {pool.queued} queued
                </span>
              </>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}

// ── Hive SVG View ───────────────────────────────────────────────────────────

function SwarmHiveGraph({
  frame,
  membersByName,
  expanded,
  selectedMember,
  onSelectMember,
  onHoverMember,
}: {
  frame: SwarmStateFrame;
  membersByName: ReadonlyMap<string, SwarmMember>;
  expanded: boolean;
  selectedMember: string | null;
  onSelectMember: (name: string | null) => void;
  onHoverMember: (name: string | null) => void;
}) {
  const markerPrefix = useId().replace(/:/g, "");
  const layout = useMemo(
    () => hiveLayout(frame.threads, { radius: expanded ? 92 : 84, gap: 14, padding: 28 }),
    [frame.threads, expanded],
  );

  // Map every member name -> exact SVG (x, y) anchor for edges.
  const anchors = useMemo(() => {
    const map = new Map<string, { x: number; y: number }>();
    map.set("coordinator", { x: layout.coordinator.cx, y: layout.coordinator.cy });
    for (const m of frame.visibleMembers) {
      if (m.role === "coordinator") map.set(m.name, { x: layout.coordinator.cx, y: layout.coordinator.cy });
    }
    for (const cell of layout.threads) {
      const thread = frame.threads[cell.threadIndex];
      if (!thread) continue;
      const shown = thread.tasks.slice(0, 6);
      const pts = memberPositionsInHex(cell.cx, cell.cy, cell.radius, shown.length);
      for (let i = 0; i < shown.length; i += 1) {
        map.set(shown[i], pts[i]);
      }
      for (const extra of thread.tasks.slice(6)) {
        map.set(extra, { x: cell.cx, y: cell.cy + cell.radius * 0.62 });
      }
    }
    return map;
  }, [layout, frame.threads, frame.visibleMembers]);

  const coordMember = useMemo(
    () =>
      membersByName.get("coordinator") ??
      frame.visibleMembers.find((m) => m.role === "coordinator") ??
      null,
    [membersByName, frame.visibleMembers],
  );
  const coordState: SwarmMemberState = coordMember ? (frame.memberStates[coordMember.name] ?? "waiting") : "waiting";
  const coordRole = inferSwarmRole(coordMember ?? { name: "coordinator", role: "coordinator" });
  const coordActive =
    coordState === "working" ||
    frame.activeMessage?.agent === "coordinator" ||
    frame.activeEdges.some((e) => e.from === "coordinator" || e.to === "coordinator");

  const vb = layout.viewBox;

  return (
    <div className="relative overflow-hidden rounded-xl border border-white/[0.08] bg-ink-950/60">
      <svg
        data-testid="swarm-hive-svg"
        role="img"
        aria-label="Swarm hive layout"
        viewBox={`${vb.x} ${vb.y} ${vb.width} ${vb.height}`}
        preserveAspectRatio="xMidYMid meet"
        className={`block w-full select-none ${expanded ? "h-[460px] max-h-[54vh]" : "h-[268px]"}`}
      >
        <defs>
          <marker
            id={`${markerPrefix}-arrow-active`}
            viewBox="0 0 10 10"
            refX="8"
            refY="5"
            markerWidth="6"
            markerHeight="6"
            orient="auto-start-reverse"
          >
            <path d="M 0 1 L 10 5 L 0 9 z" fill="rgb(var(--accent-rgb))" />
          </marker>
          <marker
            id={`${markerPrefix}-arrow-wait`}
            viewBox="0 0 10 10"
            refX="8"
            refY="5"
            markerWidth="5"
            markerHeight="5"
            orient="auto-start-reverse"
          >
            <path d="M 0 1.5 L 10 5 L 0 8.5 z" fill="rgb(var(--tone-warn) / 0.75)" />
          </marker>
        </defs>

        {/* Thread Hexagons */}
        {layout.threads.map((cell) => {
          const thread = frame.threads[cell.threadIndex];
          if (!thread) return null;
          const stroke = thread.allDone
            ? "rgb(var(--tone-success) / 0.8)"
            : thread.active
              ? "rgb(var(--accent-rgb) / 0.85)"
              : "rgb(var(--white) / 0.14)";
          const fill = thread.allDone
            ? "rgb(var(--tone-success) / 0.08)"
            : thread.active
              ? "rgb(var(--accent-rgb) / 0.08)"
              : "rgb(var(--ink-850) / 0.72)";
          const shownTasks = thread.tasks.slice(0, 6);
          const overflow = Math.max(0, thread.tasks.length - shownTasks.length);
          const pts = memberPositionsInHex(cell.cx, cell.cy, cell.radius, shownTasks.length);

          return (
            <g
              key={cell.id}
              data-testid={`swarm-hex-${thread.id}`}
              data-state={thread.allDone ? "done" : thread.active ? "active" : "idle"}
            >
              <polygon
                points={cell.points}
                fill={fill}
                stroke={stroke}
                strokeWidth={thread.active || thread.allDone ? 1.8 : 1.1}
              />
              <title>
                {thread.title} ({thread.doneCount}/{thread.totalCount} done)
                {thread.goal ? ` — ${thread.goal}` : ""}
              </title>
              {/* Thread title */}
              <text
                x={cell.cx}
                y={cell.cy - cell.radius * 0.56}
                textAnchor="middle"
                fill="rgb(var(--zinc-100))"
                fontSize="10"
                fontWeight="600"
              >
                {clipLabel(thread.title, 15)}
              </text>
              {/* Thread done/total counter */}
              <text
                data-testid={`swarm-thread-count-${thread.id}`}
                x={cell.cx}
                y={cell.cy - cell.radius * 0.38}
                textAnchor="middle"
                fill={thread.allDone ? "rgb(var(--tone-success))" : "rgb(var(--zinc-400))"}
                fontSize="9"
                fontWeight="500"
              >
                {thread.doneCount}/{thread.totalCount} done
              </text>

              {/* Member nodes inside thread hex */}
              {shownTasks.map((taskName, idx) => {
                const pos = pts[idx];
                const member = membersByName.get(taskName);
                const st: SwarmMemberState = frame.memberStates[taskName] ?? member?.state ?? "waiting";
                const role = inferSwarmRole(member ?? { name: taskName, role: "worker" });
                const isQueued = member?.streamState === "queued";
                const isSelected = selectedMember === taskName;
                const isHighlighted =
                  isSelected ||
                  frame.activeMessage?.agent === taskName ||
                  frame.activeEdges.some((e) => e.to === taskName);
                const r = shownTasks.length <= 2 ? 15 : 13;
                const showModelTag = shownTasks.length <= 2 && !isQueued && Boolean(member?.model);
                return (
                  <g
                    key={taskName}
                    data-testid={`swarm-member-node-${taskName}`}
                    data-state={st}
                    role="button"
                    tabIndex={0}
                    aria-label={`${taskName}: ${swarmRoleLabel(role)}, ${isQueued ? "Queued" : swarmStateLabel(st)}`}
                    onClick={() => onSelectMember(isSelected ? null : taskName)}
                    onMouseEnter={() => onHoverMember(taskName)}
                    onMouseLeave={() => onHoverMember(null)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        onSelectMember(isSelected ? null : taskName);
                      }
                    }}
                    className="cursor-pointer outline-none"
                  >
                    <title>
                      {taskName} · {swarmRoleLabel(role)} · {isQueued ? "Queued" : swarmStateLabel(st)}
                      {member?.model ? ` · ${member.model}` : ""}
                      {member?.task ? ` — ${member.task}` : ""}
                    </title>
                    <SwarmRoleAvatarSvg
                      role={role}
                      cx={pos.x}
                      cy={pos.y}
                      radius={r}
                      state={st}
                      streamState={member?.streamState}
                      highlighted={isHighlighted}
                    />
                    {member && hasToolMark(member.harness) ? (
                      <g
                        transform={`translate(${(pos.x - r - 1).toFixed(1)}, ${(pos.y + r - 9).toFixed(1)})`}
                      >
                        <circle cx={5} cy={5} r={5.6} fill="#0b0d11" stroke="rgba(255,255,255,0.18)" strokeWidth={0.8} />
                        <g transform="translate(1, 1)">
                          <ToolMark id={member.harness} size={8} />
                        </g>
                      </g>
                    ) : null}
                    <text
                      x={pos.x}
                      y={pos.y + r + 10}
                      textAnchor="middle"
                      fill="rgb(var(--zinc-200))"
                      fontSize="8.5"
                      fontWeight="500"
                    >
                      {clipLabel(taskName, shownTasks.length <= 2 ? 12 : 9)}
                    </text>
                    {isQueued ? (
                      <text
                        data-testid={`swarm-member-queued-${taskName}`}
                        x={pos.x}
                        y={pos.y + r + 19}
                        textAnchor="middle"
                        fill="rgb(var(--tone-warn))"
                        fontSize="7.5"
                        fontWeight="600"
                      >
                        queued
                      </text>
                    ) : showModelTag && member ? (
                      <text
                        x={pos.x}
                        y={pos.y + r + 19}
                        textAnchor="middle"
                        fill="rgb(var(--zinc-400))"
                        fontSize="7.2"
                      >
                        {shortModelLabel(member.model, 12)}
                      </text>
                    ) : null}
                  </g>
                );
              })}

              {overflow > 0 ? (
                <text
                  x={cell.cx}
                  y={cell.cy + cell.radius * 0.78}
                  textAnchor="middle"
                  fill="rgb(var(--zinc-400))"
                  fontSize="9"
                >
                  +{overflow} more
                </text>
              ) : null}
            </g>
          );
        })}

        {/* Coordinator Center Hex */}
        <g
          data-testid="swarm-hex-coordinator"
          data-state={coordState}
          role="button"
          tabIndex={0}
          aria-label={`Coordinator: ${frame.doneTasks} of ${frame.totalTasks} done`}
          onClick={() => onSelectMember(selectedMember === "coordinator" ? null : "coordinator")}
          onMouseEnter={() => onHoverMember("coordinator")}
          onMouseLeave={() => onHoverMember(null)}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              onSelectMember(selectedMember === "coordinator" ? null : "coordinator");
            }
          }}
          className="cursor-pointer outline-none"
        >
          <polygon
            points={layout.coordinator.points}
            fill={coordActive ? "rgb(var(--accent-rgb) / 0.14)" : "rgb(var(--ink-850) / 0.92)"}
            stroke={coordActive ? "rgb(var(--accent-rgb) / 0.9)" : "rgb(var(--white) / 0.2)"}
            strokeWidth={coordActive ? 2.2 : 1.4}
          />
          <title>
            Coordinator · {swarmRoleLabel(coordRole)} · {swarmStateLabel(coordState)} · {frame.doneTasks} of{" "}
            {frame.totalTasks} done
            {coordMember?.model ? ` · ${coordMember.model}` : ""}
          </title>
          <SwarmRoleAvatarSvg
            role={coordRole}
            cx={layout.coordinator.cx}
            cy={layout.coordinator.cy - 22}
            radius={17}
            state={coordState}
            streamState={coordMember?.streamState}
            highlighted={coordActive || selectedMember === "coordinator"}
          />
          {coordMember && hasToolMark(coordMember.harness) ? (
            <g
              transform={`translate(${(layout.coordinator.cx - 21).toFixed(1)}, ${(layout.coordinator.cy - 14).toFixed(1)})`}
            >
              <circle cx={6} cy={6} r={6.4} fill="#0b0d11" stroke="rgba(255,255,255,0.2)" strokeWidth={0.8} />
              <g transform="translate(1.5, 1.5)">
                <ToolMark id={coordMember.harness} size={9} />
              </g>
            </g>
          ) : null}
          <text
            x={layout.coordinator.cx}
            y={layout.coordinator.cy + 10}
            textAnchor="middle"
            fill="rgb(var(--zinc-50))"
            fontSize="11"
            fontWeight="600"
          >
            Coordinator
          </text>
          <text
            data-testid="swarm-coordinator-progress"
            x={layout.coordinator.cx}
            y={layout.coordinator.cy + 25}
            textAnchor="middle"
            fill={
              frame.totalTasks > 0 && frame.doneTasks === frame.totalTasks
                ? "rgb(var(--tone-success))"
                : "rgb(var(--accent-soft-rgb))"
            }
            fontSize="10"
            fontWeight="600"
          >
            {frame.doneTasks} of {frame.totalTasks} done
          </text>
          <text
            x={layout.coordinator.cx}
            y={layout.coordinator.cy + 40}
            textAnchor="middle"
            fill="rgb(var(--zinc-400))"
            fontSize="8.5"
          >
            {coordMember?.model ? shortModelLabel(coordMember.model, 15) : swarmStateLabel(coordState)}
          </text>
        </g>

        {/* Waiting-on dashed connector lines */}
        <g pointerEvents="none">
          {frame.waitingEdges.map((edge) => {
            const from = anchors.get(edge.from);
            const to = anchors.get(edge.to);
            if (!from || !to) return null;
            const geom = curvedEdgeGeometry(from.x, from.y, to.x, to.y, 16);
            return (
              <path
                key={`wait-${edge.from}-${edge.to}-${edge.seq}`}
                data-testid="swarm-edge-waiting"
                d={geom.d}
                fill="none"
                stroke="rgb(var(--tone-warn) / 0.72)"
                strokeWidth={1.4}
                strokeDasharray="4 4"
                markerEnd={`url(#${markerPrefix}-arrow-wait)`}
              />
            );
          })}

          {/* Active sender -> @mention connector lines */}
          {frame.activeEdges.map((edge) => {
            const from = anchors.get(edge.from);
            const to = anchors.get(edge.to);
            if (!from || !to) return null;
            const geom = curvedEdgeGeometry(from.x, from.y, to.x, to.y, -16);
            return (
              <path
                key={`active-${edge.from}-${edge.to}-${edge.seq}`}
                data-testid="swarm-edge-active"
                d={geom.d}
                fill="none"
                stroke="rgb(var(--accent-rgb))"
                strokeWidth={2.2}
                strokeLinecap="round"
                markerEnd={`url(#${markerPrefix}-arrow-active)`}
              />
            );
          })}
        </g>
      </svg>
    </div>
  );
}

// ── Top-Down Mentions SVG View ──────────────────────────────────────────────

function SwarmMentionsGraph({
  frame,
  membersByName,
  expanded,
  expandAll,
  onToggleExpandAll,
  selectedMember,
  onSelectMember,
  onHoverMember,
}: {
  frame: SwarmStateFrame;
  membersByName: ReadonlyMap<string, SwarmMember>;
  expanded: boolean;
  expandAll: boolean;
  onToggleExpandAll: () => void;
  selectedMember: string | null;
  onSelectMember: (name: string | null) => void;
  onHoverMember: (name: string | null) => void;
}) {
  const markerPrefix = useId().replace(/:/g, "");
  const layout = useMemo(
    () =>
      mentionsTreeLayout(frame.visibleMembers, {
        coordRadius: expanded ? 27 : 24,
        nodeRadius: expanded ? 22 : 20,
        colGap: expanded ? 148 : 136,
        rowGap: expanded ? 132 : 120,
        padding: 66,
      }),
    [frame.visibleMembers, expanded],
  );

  const mentionStats = useMemo(
    () => buildSwarmMentionStats(frame.messagesUpTo, frame.visibleMembers),
    [frame.messagesUpTo, frame.visibleMembers],
  );

  const posMap = useMemo(() => {
    const map = new Map<string, { x: number; y: number; r: number }>();
    for (const n of layout.nodes) map.set(n.name, { x: n.cx, y: n.cy, r: n.radius });
    return map;
  }, [layout.nodes]);

  const activePairs = useMemo(
    () => new Set(frame.activeEdges.map((e) => `${e.from}->${e.to}`)),
    [frame.activeEdges],
  );

  const directPairSet = useMemo(
    () => new Set(mentionStats.directEdges.map((e) => `${e.from}->${e.to}`)),
    [mentionStats.directEdges],
  );

  const vb = layout.viewBox;

  return (
    <div className="relative overflow-hidden rounded-xl border border-white/[0.08] bg-ink-950/60">
      {/* Top-right Mentions overlay bar (`Expand @all` toggle) */}
      <div className="flex items-center justify-between gap-2 border-b border-white/[0.06] bg-ink-900/50 px-2.5 py-1.5 text-[11px]">
        <span className="text-zinc-400">
          {mentionStats.totalDirectMentions} direct{" "}
          {mentionStats.totalDirectMentions === 1 ? "mention" : "mentions"}
          {mentionStats.allBroadcastCount > 0 ? ` · ${mentionStats.allBroadcastCount} @all` : ""}
        </span>
        <button
          type="button"
          data-testid="swarm-expand-all-toggle"
          aria-pressed={expandAll}
          onClick={onToggleExpandAll}
          className={`inline-flex h-6 items-center gap-1 rounded-md border px-2 text-[11px] font-medium transition-colors ${
            expandAll
              ? "border-accent/40 bg-accent/15 text-accent-soft"
              : "border-white/10 bg-white/[0.04] text-zinc-400 hover:bg-white/[0.08] hover:text-zinc-200"
          }`}
        >
          <span>Expand @all</span>
          {mentionStats.allBroadcastCount > 0 ? (
            <span className="rounded bg-white/[0.08] px-1 font-mono text-[10px]">
              {mentionStats.allBroadcastCount}
            </span>
          ) : null}
        </button>
      </div>

      <svg
        data-testid="swarm-mentions-svg"
        role="img"
        aria-label="Swarm mentions flow graph"
        viewBox={`${vb.x} ${vb.y} ${vb.width} ${vb.height}`}
        preserveAspectRatio="xMidYMid meet"
        className={`block w-full select-none ${expanded ? "h-[430px] max-h-[50vh]" : "h-[250px]"}`}
      >
        <defs>
          <marker
            id={`${markerPrefix}-m-hist`}
            viewBox="0 0 10 10"
            refX="8"
            refY="5"
            markerWidth="5"
            markerHeight="5"
            orient="auto-start-reverse"
          >
            <path d="M 0 1.5 L 10 5 L 0 8.5 z" fill="rgb(var(--zinc-400) / 0.72)" />
          </marker>
          <marker
            id={`${markerPrefix}-m-all`}
            viewBox="0 0 10 10"
            refX="8"
            refY="5"
            markerWidth="5"
            markerHeight="5"
            orient="auto-start-reverse"
          >
            <path d="M 0 1.5 L 10 5 L 0 8.5 z" fill="rgb(var(--zinc-400) / 0.52)" />
          </marker>
          <marker
            id={`${markerPrefix}-m-active`}
            viewBox="0 0 10 10"
            refX="8"
            refY="5"
            markerWidth="6"
            markerHeight="6"
            orient="auto-start-reverse"
          >
            <path d="M 0 1 L 10 5 L 0 9 z" fill="rgb(var(--accent-rgb))" />
          </marker>
        </defs>

        {/* Edges layer */}
        <g pointerEvents="none">
          {/* Dashed @all edges when expanded */}
          {expandAll
            ? mentionStats.allEdges.map((edge) => {
                const from = posMap.get(edge.from);
                const to = posMap.get(edge.to);
                if (!from || !to) return null;
                const geom = curvedEdgeGeometry(from.x, from.y, to.x, to.y, 28, from.r + 3, to.r + 6);
                return (
                  <g key={`all-${edge.from}-${edge.to}`} data-testid="swarm-mention-all-edge">
                    <path
                      d={geom.d}
                      fill="none"
                      stroke="rgb(var(--zinc-400) / 0.48)"
                      strokeWidth={1.3}
                      strokeDasharray="5 4"
                      markerEnd={`url(#${markerPrefix}-m-all)`}
                    />
                    {edge.count > 1 ? (
                      <g>
                        <rect
                          x={geom.midX - 8}
                          y={geom.midY - 7}
                          width={16}
                          height={14}
                          rx={7}
                          fill="#0b0d11"
                          stroke="rgb(var(--zinc-500) / 0.6)"
                          strokeWidth={0.9}
                        />
                        <text
                          x={geom.midX}
                          y={geom.midY + 3.2}
                          textAnchor="middle"
                          fill="rgb(var(--zinc-300))"
                          fontSize="8.5"
                          fontFamily="ui-monospace, monospace"
                        >
                          {edge.count}
                        </text>
                      </g>
                    ) : null}
                  </g>
                );
              })
            : null}

          {/* Directed explicit mention edges with thickness scaled by count + count badge */}
          {mentionStats.directEdges.map((edge) => {
            const from = posMap.get(edge.from);
            const to = posMap.get(edge.to);
            if (!from || !to) return null;
            const isActive = activePairs.has(`${edge.from}->${edge.to}`);
            const hasReverse = directPairSet.has(`${edge.to}->${edge.from}`);
            const bow = hasReverse ? 24 : isActive ? -16 : 14;
            const geom = curvedEdgeGeometry(from.x, from.y, to.x, to.y, bow, from.r + 3, to.r + 6);
            const strokeW = Math.min(4.2, 1.3 + Math.log2(edge.count + 1) * 1.1);
            const countText = String(edge.count);
            const pillW = Math.max(16, countText.length * 6.5 + 8);
            return (
              <g key={`direct-${edge.from}-${edge.to}`}>
                <path
                  data-testid={isActive ? "swarm-edge-active" : "swarm-mention-edge"}
                  d={geom.d}
                  fill="none"
                  stroke={isActive ? "rgb(var(--accent-rgb))" : "rgb(var(--white) / 0.34)"}
                  strokeWidth={isActive ? Math.max(2.4, strokeW) : strokeW}
                  strokeLinecap="round"
                  markerEnd={`url(#${markerPrefix}-${isActive ? "m-active" : "m-hist"})`}
                />
                <g data-testid={`swarm-mention-count-${edge.from}-${edge.to}`}>
                  <rect
                    x={geom.midX - pillW / 2}
                    y={geom.midY - 7.5}
                    width={pillW}
                    height={15}
                    rx={7.5}
                    fill="#0b0d11"
                    stroke={isActive ? "rgb(var(--accent-rgb) / 0.85)" : "rgb(var(--white) / 0.24)"}
                    strokeWidth={1}
                  />
                  <text
                    x={geom.midX}
                    y={geom.midY + 3.2}
                    textAnchor="middle"
                    fill={isActive ? "rgb(var(--accent-soft-rgb))" : "rgb(var(--zinc-200))"}
                    fontSize="9"
                    fontWeight="600"
                    fontFamily="ui-monospace, monospace"
                  >
                    {countText}
                  </text>
                </g>
              </g>
            );
          })}

          {/* Active edges produced solely by an @all message when not already drawn as direct */}
          {frame.activeEdges
            .filter((e) => !directPairSet.has(`${e.from}->${e.to}`))
            .map((edge) => {
              const from = posMap.get(edge.from);
              const to = posMap.get(edge.to);
              if (!from || !to) return null;
              const geom = curvedEdgeGeometry(from.x, from.y, to.x, to.y, -18, from.r + 3, to.r + 6);
              return (
                <path
                  key={`mact-${edge.from}-${edge.to}-${edge.seq}`}
                  data-testid="swarm-edge-active"
                  d={geom.d}
                  fill="none"
                  stroke="rgb(var(--accent-rgb))"
                  strokeWidth={2.2}
                  strokeDasharray="5 4"
                  strokeLinecap="round"
                  markerEnd={`url(#${markerPrefix}-m-active)`}
                />
              );
            })}

          {/* Waiting dashed edges */}
          {frame.waitingEdges.map((edge) => {
            const from = posMap.get(edge.from);
            const to = posMap.get(edge.to);
            if (!from || !to) return null;
            const geom = curvedEdgeGeometry(from.x, from.y, to.x, to.y, 22, from.r + 3, to.r + 6);
            return (
              <path
                key={`mwait-${edge.from}-${edge.to}-${edge.seq}`}
                data-testid="swarm-edge-waiting"
                d={geom.d}
                fill="none"
                stroke="rgb(var(--tone-warn) / 0.65)"
                strokeWidth={1.3}
                strokeDasharray="4 4"
              />
            );
          })}
        </g>

        {/* Top-down Member Nodes */}
        {layout.nodes.map((node) => {
          const member = membersByName.get(node.name);
          const st: SwarmMemberState = frame.memberStates[node.name] ?? member?.state ?? "waiting";
          const role = inferSwarmRole(member ?? { name: node.name, role: node.isCenter ? "coordinator" : "worker" });
          const hasNoMention = mentionStats.noMentionMembers.has(node.name);
          const isSelected = selectedMember === node.name;
          const isActive =
            frame.activeMessage?.agent === node.name ||
            frame.activeEdges.some((e) => e.to === node.name);

          return (
            <g
              key={node.name}
              data-testid={`swarm-mention-node-${node.name}`}
              data-row={node.row}
              role="button"
              tabIndex={0}
              aria-label={`${node.name}: ${swarmRoleLabel(role)}, ${swarmStateLabel(st)}`}
              onClick={() => onSelectMember(isSelected ? null : node.name)}
              onMouseEnter={() => onHoverMember(node.name)}
              onMouseLeave={() => onHoverMember(null)}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  onSelectMember(isSelected ? null : node.name);
                }
              }}
              className="cursor-pointer outline-none"
            >
              <title>
                {node.name} · {swarmRoleLabel(role)} · {swarmStateLabel(st)}
                {member?.model ? ` · ${member.model}` : ""}
                {hasNoMention ? " · Posted with no mention" : ""}
              </title>
              {hasNoMention ? (
                <circle
                  data-testid={`swarm-no-mention-ring-${node.name}`}
                  cx={node.cx}
                  cy={node.cy}
                  r={node.radius + 6.5}
                  fill="none"
                  stroke="rgb(var(--zinc-400) / 0.72)"
                  strokeWidth={1.4}
                  strokeDasharray="2.5 3.5"
                />
              ) : null}
              <SwarmRoleAvatarSvg
                role={role}
                cx={node.cx}
                cy={node.cy}
                radius={node.radius}
                state={st}
                streamState={member?.streamState}
                highlighted={isActive || isSelected}
              />
              {member && hasToolMark(member.harness) ? (
                <g
                  transform={`translate(${(node.cx - node.radius - 2).toFixed(1)}, ${(node.cy + node.radius - 10).toFixed(1)})`}
                >
                  <circle cx={6} cy={6} r={6.2} fill="#0b0d11" stroke="rgba(255,255,255,0.2)" strokeWidth={0.8} />
                  <g transform="translate(1.5, 1.5)">
                    <ToolMark id={member.harness} size={9} />
                  </g>
                </g>
              ) : null}
              <text
                x={node.cx}
                y={node.cy + node.radius + 14}
                textAnchor="middle"
                fill="rgb(var(--zinc-100))"
                fontSize="10.5"
                fontWeight={node.isCenter ? "600" : "500"}
              >
                {clipLabel(node.name, 16)}
              </text>
              {member?.model ? (
                <text
                  x={node.cx}
                  y={node.cy + node.radius + 25}
                  textAnchor="middle"
                  fill="rgb(var(--zinc-400))"
                  fontSize="8.5"
                >
                  {shortModelLabel(member.model, 16)}
                </text>
              ) : null}
            </g>
          );
        })}
      </svg>
    </div>
  );
}

// ── Main SwarmPane ──────────────────────────────────────────────────────────

export function SwarmPane({
  sessionId,
  visible,
  expanded: expandedProp,
  onExpandedChange,
  endpoint,
  liveSnapshot,
  onSelectWorker,
}: SwarmPaneProps) {
  const [snapshot, setSnapshot] = useState<SwarmSnapshot | null>(() => liveSnapshot ?? null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(() => !liveSnapshot);
  const [subTab, setSubTab] = useState<SwarmSubTab>("graph");
  const [graphMode, setGraphMode] = useState<SwarmGraphMode>("hive");
  const [expandAll, setExpandAll] = useState(false);
  const [followingLive, setFollowingLive] = useState(true);
  const [cursorSeq, setCursorSeq] = useState<number | null>(null);
  const [playing, setPlaying] = useState(false);
  const [playSpeed, setPlaySpeed] = useState<1 | 2>(1);
  const [pacing, setPacing] = useState<SwarmPlaybackPacing>("even");
  const [boardFilter, setBoardFilter] = useState<string | null>(null);
  const [selectedMember, setSelectedMember] = useState<string | null>(null);
  const [hoveredMember, setHoveredMember] = useState<string | null>(null);
  const [internalExpanded, setInternalExpanded] = useState(false);
  const [exportingGif, setExportingGif] = useState(false);
  const [exportProgress, setExportProgress] = useState<string>("");
  const [exportError, setExportError] = useState<string | null>(null);

  const isExpanded = expandedProp !== undefined ? expandedProp : internalExpanded;
  const setExpanded = useCallback(
    (next: boolean) => {
      if (onExpandedChange) onExpandedChange(next);
      else setInternalExpanded(next);
    },
    [onExpandedChange],
  );

  // Refs for race-free polling, live SSE push coordination, and export lifecycle.
  const headRef = useRef(liveSnapshot?.head ?? 0);
  const seqRef = useRef(0);
  const inFlightRef = useRef(0);
  const followingRef = useRef(followingLive);
  followingRef.current = followingLive;
  const sessionKeyRef = useRef(`${sessionId}|${endpoint ?? ""}`);
  const liveSnapshotRef = useRef(liveSnapshot);
  liveSnapshotRef.current = liveSnapshot;
  const mountedRef = useRef(true);
  const exportingRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // Reset state cleanly when switching sessions or endpoints.
  useEffect(() => {
    const key = `${sessionId}|${endpoint ?? ""}`;
    if (sessionKeyRef.current === key) return;
    sessionKeyRef.current = key;
    seqRef.current += 1;
    inFlightRef.current = 0;
    headRef.current = liveSnapshot?.head ?? 0;
    setSnapshot(liveSnapshot ?? null);
    setError(null);
    setLoading(!liveSnapshot);
    setFollowingLive(true);
    setCursorSeq(null);
    setPlaying(false);
    setBoardFilter(null);
    setSelectedMember(null);
    setHoveredMember(null);
    setExportError(null);
  }, [sessionId, endpoint, liveSnapshot]);

  // Merge externally pushed live snapshots/SSE frames cleanly without breaking polling.
  useEffect(() => {
    if (!liveSnapshot) return;
    // Invalidate any older in-flight poll so it cannot clobber or wipe pushed messages.
    seqRef.current += 1;
    inFlightRef.current = 0;
    if (liveSnapshot.active && liveSnapshot.head >= headRef.current) {
      headRef.current = liveSnapshot.head;
    } else if (!liveSnapshot.active) {
      headRef.current = 0;
    }
    setSnapshot((prev) => {
      const next = prev ? mergeSwarmIncrement(prev, liveSnapshot) : liveSnapshot;
      headRef.current = next.head;
      return next;
    });
    setError(null);
    setLoading(false);
  }, [liveSnapshot]);

  const fetchSwarm = useCallback(
    (full = false) => {
      if (!visible || (!sessionId && !endpoint)) return;
      const n = ++seqRef.current;
      inFlightRef.current = n;
      const after = !full && headRef.current > 0 ? headRef.current : 0;
      const baseUrl = endpoint || `/build/app/sessions/${encodeURIComponent(sessionId)}/swarm`;
      const sep = baseUrl.includes("?") ? "&" : "?";
      const url = after > 0 ? `${baseUrl}${sep}after=${after}` : baseUrl;
      get<unknown>(url)
        .then((raw) => {
          if (n !== seqRef.current) return;
          const decoded = decodeSwarmSnapshot(raw);
          if (!decoded) {
            setError("Swarm data could not be read.");
            setLoading(false);
            return;
          }
          setSnapshot((prev) => {
            // Never let a stale incremental poll with 0 new messages regress or wipe a newer live head.
            if (after > 0 && prev && decoded.active && decoded.head < prev.head && decoded.messages.length === 0) {
              headRef.current = prev.head;
              return prev;
            }
            // Never let a full fetch behind a newer externally pushed liveSnapshot regress state.
            if (after === 0 && prev && decoded.active && decoded.head < prev.head && liveSnapshotRef.current) {
              const merged = mergeSwarmIncrement(prev, { ...decoded, head: prev.head });
              headRef.current = merged.head;
              return merged;
            }
            const next = after > 0 ? mergeSwarmIncrement(prev, decoded) : decoded;
            headRef.current = next.head;
            return next;
          });
          setError(null);
          setLoading(false);
        })
        .catch((e) => {
          if (n !== seqRef.current) return;
          setError(errText(e));
          setLoading(false);
        })
        .finally(() => {
          if (inFlightRef.current === n) inFlightRef.current = 0;
        });
    },
    [sessionId, endpoint, visible],
  );

  const overlayRef = useRef<HTMLDivElement | null>(null);
  const dockedExpandBtnRef = useRef<HTMLButtonElement | null>(null);
  const openerRef = useRef<HTMLElement | null>(null);
  const wasOverlayOpenRef = useRef(false);
  const overlayOpen = isExpanded && visible;

  // Initial fetch on mount / session change, or incremental catch-up when returning visible.
  useEffect(() => {
    if (!visible) return;
    fetchSwarm(headRef.current === 0);
  }, [fetchSwarm, visible]);

  // Visible-only polling (2.5s live, 12s settled, paused when hidden or closed).
  const pollMs = snapshot && !snapshot.live ? SWARM_SETTLED_POLL_MS : SWARM_LIVE_POLL_MS;
  const pollEnabled = visible && (snapshot === null || snapshot.active);
  const onTick = useCallback(() => {
    if (inFlightRef.current === 0) fetchSwarm(false);
  }, [fetchSwarm]);
  useVisibleInterval(onTick, pollMs, pollEnabled);

  // Escape docks the expanded overlay only when it is the top-most modal.
  useEffect(() => {
    if (!overlayOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.key !== "Escape") return;
      const box = overlayRef.current;
      if (box) {
        const modals = Array.from(document.querySelectorAll('[aria-modal="true"]'));
        const idx = modals.indexOf(box);
        if (idx >= 0 && idx < modals.length - 1) return;
      }
      e.preventDefault();
      setExpanded(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [overlayOpen, setExpanded]);

  // Lock body scroll while expanded overlay is open, restoring the prior value on close.
  useEffect(() => {
    if (!overlayOpen || typeof document === "undefined") return;
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = prev;
    };
  }, [overlayOpen]);

  // Move focus into expanded overlay on open, trap Tab while top-most, and
  // restore focus to the opener (or remounted docked Expand button) on close.
  useEffect(() => {
    if (typeof document === "undefined") return;
    if (!overlayOpen) {
      if (wasOverlayOpenRef.current) {
        wasOverlayOpenRef.current = false;
        const now = document.activeElement;
        if (!now || now === document.body) {
          const opener = openerRef.current;
          if (opener && opener !== document.body && opener.isConnected) {
            opener.focus();
          } else if (dockedExpandBtnRef.current?.isConnected) {
            dockedExpandBtnRef.current.focus();
          }
        }
        openerRef.current = null;
      }
      return;
    }
    wasOverlayOpenRef.current = true;
    const box = overlayRef.current;
    const selector =
      'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
    if (box && !box.contains(document.activeElement)) {
      openerRef.current = document.activeElement as HTMLElement | null;
      const firstFocusable = box.querySelector<HTMLElement>(selector);
      (firstFocusable ?? box).focus();
    }
    const onTab = (e: KeyboardEvent) => {
      if (e.key !== "Tab" || !box) return;
      const modals = Array.from(document.querySelectorAll('[aria-modal="true"]'));
      const idx = modals.indexOf(box);
      if (idx >= 0 && idx < modals.length - 1) return;
      const items = Array.from(box.querySelectorAll<HTMLElement>(selector)).filter(
        (el) => !el.closest("[hidden], [inert]"),
      );
      if (items.length === 0) {
        e.preventDefault();
        box.focus();
        return;
      }
      const first = items[0];
      const last = items[items.length - 1];
      const activeEl = document.activeElement;
      const inside = !!activeEl && box.contains(activeEl);
      if (e.shiftKey && (!inside || activeEl === first || activeEl === box)) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && (!inside || activeEl === last)) {
        e.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", onTab);
    return () => {
      document.removeEventListener("keydown", onTab);
    };
  }, [overlayOpen]);

  const messages = useMemo(() => snapshot?.messages ?? [], [snapshot]);
  const messagesRef = useRef(messages);
  messagesRef.current = messages;

  // Derive active cursor seq: live head when followingLive, else scrubbed seq.
  const effectiveCursorSeq = useMemo(() => {
    if (!snapshot) return 0;
    if (followingLive || cursorSeq === null) {
      return Math.max(snapshot.head, messages.length ? messages[messages.length - 1].seq : 0);
    }
    return cursorSeq;
  }, [snapshot, followingLive, cursorSeq, messages]);

  const currentMessageIndex = useMemo(() => {
    if (messages.length === 0) return -1;
    const exact = messages.findIndex((m) => m.seq === effectiveCursorSeq);
    if (exact >= 0) return exact;
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      if (messages[i].seq <= effectiveCursorSeq) return i;
    }
    return 0;
  }, [messages, effectiveCursorSeq]);

  const currentMessageIndexRef = useRef(currentMessageIndex);
  currentMessageIndexRef.current = currentMessageIndex;

  // Pause playback immediately when hidden/parked or away from the Graph sub-tab.
  useEffect(() => {
    if (!visible || subTab !== "graph") setPlaying(false);
  }, [visible, subTab]);

  // Animated playback stepping through available messages under Even or Real-time pacing.
  useEffect(() => {
    if (!playing || !visible || subTab !== "graph") return;
    if (pacing === "even") {
      const stepMs = playSpeed === 2 ? 600 : 1_200;
      const id = window.setInterval(() => {
        const list = messagesRef.current;
        if (list.length <= 1) {
          setPlaying(false);
          return;
        }
        const nextIdx = currentMessageIndexRef.current + 1;
        if (nextIdx >= list.length - 1) {
          currentMessageIndexRef.current = list.length - 1;
          setCursorSeq(list[list.length - 1].seq);
          setFollowingLive(true);
          setPlaying(false);
        } else {
          currentMessageIndexRef.current = nextIdx;
          setCursorSeq(list[nextIdx].seq);
        }
      }, stepMs);
      return () => window.clearInterval(id);
    }

    // Real-time pacing: schedule each step proportionally to timestamp deltas.
    let timerId = 0;
    let alive = true;
    const scheduleNext = () => {
      const list = messagesRef.current;
      const curIdx = currentMessageIndexRef.current;
      if (!alive || list.length <= 1 || curIdx >= list.length - 1) {
        setPlaying(false);
        return;
      }
      const nextIdx = curIdx + 1;
      const delay = swarmPlaybackDelayMs(list[curIdx], list[nextIdx], "realtime", playSpeed);
      timerId = window.setTimeout(() => {
        if (!alive) return;
        const latest = messagesRef.current;
        if (latest.length <= 1) {
          setPlaying(false);
          return;
        }
        if (nextIdx >= latest.length - 1) {
          currentMessageIndexRef.current = latest.length - 1;
          setCursorSeq(latest[latest.length - 1].seq);
          setFollowingLive(true);
          setPlaying(false);
        } else {
          currentMessageIndexRef.current = nextIdx;
          setCursorSeq(latest[nextIdx].seq);
          scheduleNext();
        }
      }, delay);
    };
    scheduleNext();
    return () => {
      alive = false;
      window.clearTimeout(timerId);
    };
  }, [playing, playSpeed, pacing, visible, subTab]);

  const stepToIndex = useCallback(
    (idx: number) => {
      if (messages.length === 0) return;
      const clamped = Math.max(0, Math.min(idx, messages.length - 1));
      setPlaying(false);
      setCursorSeq(messages[clamped].seq);
      setFollowingLive(clamped === messages.length - 1);
    },
    [messages],
  );

  const jumpLive = useCallback(() => {
    setPlaying(false);
    setFollowingLive(true);
    setCursorSeq(null);
  }, []);

  const togglePlay = useCallback(() => {
    if (messages.length <= 1) return;
    if (playing) {
      setPlaying(false);
      return;
    }
    const atEnd = currentMessageIndex < 0 || currentMessageIndex >= messages.length - 1;
    if (atEnd) {
      setFollowingLive(false);
      setCursorSeq(messages[0].seq);
    } else {
      setFollowingLive(false);
      setCursorSeq(messages[currentMessageIndex].seq);
    }
    setPlaying(true);
  }, [messages, playing, currentMessageIndex]);

  const frame = useMemo(
    () => (snapshot ? swarmStateAt(snapshot, effectiveCursorSeq) : null),
    [snapshot, effectiveCursorSeq],
  );

  const membersByName = useMemo(() => {
    const map = new Map<string, SwarmMember>();
    if (frame) {
      for (const m of frame.visibleMembers) map.set(m.name, m);
    }
    return map;
  }, [frame]);

  const handleSelectMember = useCallback(
    (name: string | null) => {
      setSelectedMember(name);
      if (name && onSelectWorker) {
        const m = membersByName.get(name);
        if (m) onSelectWorker(m);
      }
    },
    [membersByName, onSelectWorker],
  );

  const handleExportGif = useCallback(async () => {
    if (!snapshot || snapshot.messages.length === 0 || exportingRef.current || exportingGif) return;
    exportingRef.current = true;
    const exportSessionKey = sessionKeyRef.current;
    setExportingGif(true);
    setExportError(null);
    setExportProgress("Exporting…");
    try {
      const blob = await exportSwarmGif(snapshot, {
        mode: graphMode,
        pacing,
        speed: playSpeed,
        expandAll,
        onProgress: (cur, total) => {
          if (mountedRef.current && sessionKeyRef.current === exportSessionKey) {
            setExportProgress(`Exporting ${cur}/${total}…`);
          }
        },
      });
      if (!mountedRef.current || sessionKeyRef.current !== exportSessionKey) return;
      downloadSwarmGif(blob, swarmGifFilename(snapshot.title || "swarm", graphMode));
    } catch (e) {
      if (mountedRef.current && sessionKeyRef.current === exportSessionKey) {
        setExportError(errText(e));
      }
    } finally {
      exportingRef.current = false;
      if (mountedRef.current) {
        setExportingGif(false);
        setExportProgress("");
      }
    }
  }, [snapshot, exportingGif, graphMode, pacing, playSpeed, expandAll]);

  const filteredMessages = useMemo(() => {
    if (!boardFilter) return messages;
    return messages.filter((m) => m.agent === boardFilter || m.mentions.includes(boardFilter));
  }, [messages, boardFilter]);

  const inspectName = selectedMember ?? hoveredMember;
  const inspectMember = inspectName ? (membersByName.get(inspectName) ?? null) : null;

  const renderContent = (expandedView: boolean) => (
    <div
      data-testid="swarm-pane"
      className={`flex min-h-0 flex-col gap-2.5 ${expandedView ? "h-full p-4" : "pb-4"}`}
    >
      {/* Header bar */}
      <div className="flex items-center gap-2 border-b border-white/[0.06] pb-2">
        <Hexagon size={15} aria-hidden className="shrink-0 text-accent" />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5">
            <h3 data-testid="swarm-title" className="truncate text-[13px] font-medium text-zinc-100">
              {snapshot?.title || "Swarm"}
            </h3>
            {snapshot && sourceBadgeLabel(snapshot.source) ? (
              <span className="shrink-0 rounded bg-white/[0.06] px-1.5 py-0.5 text-[10px] font-medium text-zinc-400">
                {sourceBadgeLabel(snapshot.source)}
              </span>
            ) : null}
          </div>
        </div>
        {snapshot?.active ? (
          <span
            data-testid="swarm-status-badge"
            className={`inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px] font-medium ${
              snapshot.live
                ? "border-tone-success/30 bg-tone-success/10 text-tone-success"
                : "border-white/10 bg-white/[0.04] text-zinc-400"
            }`}
          >
            <span
              aria-hidden
              className={`h-1.5 w-1.5 rounded-full ${snapshot.live ? "bg-tone-success" : "bg-zinc-500"}`}
            />
            {snapshot.live ? "Live" : "Settled"}
          </span>
        ) : null}
        <button
          type="button"
          data-testid="swarm-refresh"
          aria-label="Refresh swarm"
          title="Refresh swarm"
          onClick={() => fetchSwarm(true)}
          className="grid h-7 w-7 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
        >
          <RefreshCw size={13} aria-hidden />
        </button>
        <button
          ref={expandedView ? undefined : dockedExpandBtnRef}
          type="button"
          data-testid="swarm-expand-toggle"
          aria-expanded={expandedView}
          aria-label={expandedView ? "Dock Swarm" : "Expand Swarm"}
          title={expandedView ? "Dock Swarm" : "Expand Swarm"}
          onClick={() => setExpanded(!expandedView)}
          className="inline-flex h-7 shrink-0 items-center gap-1 rounded-md px-2 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
        >
          {expandedView ? <Minimize2 size={13} aria-hidden /> : <Maximize2 size={13} aria-hidden />}
          <span>{expandedView ? "Dock" : "Expand"}</span>
        </button>
      </div>

      {/* Loading / Error / Inactive states */}
      {loading && !snapshot ? (
        <p data-testid="swarm-loading" className="flex items-center gap-1.5 py-4 text-[12px] text-zinc-500">
          <Loader2 size={12} className="animate-spin" aria-hidden /> Reading swarm…
        </p>
      ) : error && !snapshot ? (
        <div role="alert" data-testid="swarm-error" className="space-y-2 py-2">
          <p className="text-[12px] text-tone-danger">Swarm status could not be read: {error}</p>
          <button
            type="button"
            onClick={() => fetchSwarm(true)}
            className="rounded-md bg-white/[0.06] px-2.5 py-1 text-[12px] text-zinc-200 hover:bg-white/[0.1]"
          >
            Try again
          </button>
        </div>
      ) : !snapshot || !snapshot.active || !frame ? (
        <p data-testid="swarm-empty" className="py-4 text-[13px] text-zinc-400">
          No swarm activity recorded for this session yet.
        </p>
      ) : (
        <>
          {error ? (
            <p role="alert" data-testid="swarm-error-inline" className="text-[11px] text-tone-danger">
              Could not refresh swarm: {error}
            </p>
          ) : null}

          {/* Compact Stream Gauge Strip */}
          {snapshot.streams && snapshot.streams.length > 0 ? (
            <SwarmStreamStrip streams={snapshot.streams} />
          ) : null}

          {/* 4 Sub-tabs */}
          <div
            role="tablist"
            aria-label="Swarm views"
            data-testid="swarm-subtabs"
            className="flex shrink-0 flex-wrap items-center gap-1"
          >
            {(
              [
                { id: "overview", label: "Overview" },
                { id: "board", label: `Board ${messages.length}` },
                { id: "members", label: `Members ${frame.visibleMembers.length}` },
                { id: "graph", label: "Graph" },
              ] as const
            ).map((t) => {
              const active = subTab === t.id;
              return (
                <button
                  key={t.id}
                  type="button"
                  role="tab"
                  id={`swarm-subtab-${t.id}`}
                  aria-selected={active}
                  aria-controls={`swarm-panel-${t.id}`}
                  tabIndex={active ? 0 : -1}
                  data-testid={`swarm-subtab-${t.id}`}
                  onClick={() => setSubTab(t.id)}
                  onKeyDown={(e) =>
                    onTabListKeyDown(
                      e,
                      ["overview", "board", "members", "graph"] as const,
                      subTab,
                      setSubTab,
                    )
                  }
                  className={`h-7 rounded-md px-2 text-[12px] font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
                    active
                      ? "bg-white/[0.09] text-zinc-100"
                      : "text-zinc-500 hover:bg-white/[0.04] hover:text-zinc-200"
                  }`}
                >
                  {t.label}
                </button>
              );
            })}
          </div>

          <div
            id={`swarm-panel-${subTab}`}
            role="tabpanel"
            aria-labelledby={`swarm-subtab-${subTab}`}
            className={expandedView ? "min-h-0 flex-1 overflow-y-auto pr-1" : "space-y-2.5"}
          >
            {/* ── GRAPH SUB-TAB ── */}
            {subTab === "graph" ? (
              <div data-testid="swarm-tab-graph" className="space-y-2.5">
                {/* Playback + Mode + Export controls */}
                <div
                  data-testid="swarm-playback"
                  className="space-y-2 rounded-xl border border-white/[0.07] bg-ink-900/60 p-2"
                >
                  <div className="flex flex-wrap items-center justify-between gap-1.5">
                    <div className="flex flex-wrap items-center gap-0.5">
                      <button
                        type="button"
                        data-testid="swarm-step-first"
                        aria-label="First message"
                        title="First message"
                        disabled={messages.length === 0 || currentMessageIndex <= 0}
                        onClick={() => stepToIndex(0)}
                        className="grid h-6 w-6 place-items-center rounded text-zinc-400 transition-colors hover:bg-white/[0.08] hover:text-zinc-100 disabled:opacity-35"
                      >
                        <SkipBack size={12} aria-hidden />
                      </button>
                      <button
                        type="button"
                        data-testid="swarm-step-prev"
                        aria-label="Previous message"
                        title="Previous message"
                        disabled={messages.length === 0 || currentMessageIndex <= 0}
                        onClick={() => stepToIndex(currentMessageIndex - 1)}
                        className="grid h-6 w-6 place-items-center rounded text-zinc-400 transition-colors hover:bg-white/[0.08] hover:text-zinc-100 disabled:opacity-35"
                      >
                        <ChevronLeft size={13} aria-hidden />
                      </button>
                      <button
                        type="button"
                        data-testid="swarm-play-toggle"
                        aria-label={playing ? "Pause playback" : "Play timeline"}
                        title={playing ? "Pause playback" : "Play timeline"}
                        disabled={messages.length <= 1}
                        onClick={togglePlay}
                        className="grid h-6 w-6 place-items-center rounded bg-white/[0.06] text-zinc-200 transition-colors hover:bg-white/[0.12] disabled:opacity-35"
                      >
                        {playing ? <Pause size={12} aria-hidden /> : <Play size={12} aria-hidden />}
                      </button>
                      <button
                        type="button"
                        data-testid="swarm-step-next"
                        aria-label="Next message"
                        title="Next message"
                        disabled={messages.length === 0 || currentMessageIndex >= messages.length - 1}
                        onClick={() => stepToIndex(currentMessageIndex + 1)}
                        className="grid h-6 w-6 place-items-center rounded text-zinc-400 transition-colors hover:bg-white/[0.08] hover:text-zinc-100 disabled:opacity-35"
                      >
                        <ChevronRight size={13} aria-hidden />
                      </button>
                      <button
                        type="button"
                        data-testid="swarm-pacing-toggle"
                        aria-pressed={pacing === "realtime"}
                        title="Switch between even step pacing and message timestamp pacing"
                        onClick={() => setPacing((p) => (p === "even" ? "realtime" : "even"))}
                        className="ml-1 h-6 rounded border border-white/[0.08] bg-white/[0.03] px-1.5 text-[11px] text-zinc-300 transition-colors hover:bg-white/[0.08] hover:text-zinc-100"
                      >
                        {pacing === "even" ? "Even pacing" : "Real-time"}
                      </button>
                      <button
                        type="button"
                        data-testid="swarm-play-speed"
                        aria-label={`Playback speed ${playSpeed}x`}
                        title="Switch playback speed"
                        onClick={() => setPlaySpeed((s) => (s === 1 ? 2 : 1))}
                        className="ml-0.5 h-6 rounded px-1.5 font-mono text-[11px] text-zinc-400 transition-colors hover:bg-white/[0.08] hover:text-zinc-100"
                      >
                        {playSpeed}x
                      </button>
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5">
                      <button
                        type="button"
                        data-testid="swarm-export-gif"
                        disabled={messages.length === 0 || exportingGif}
                        title={
                          messages.length === 0
                            ? "Export GIF (no messages yet)"
                            : `Export ${graphMode} timeline as animated GIF`
                        }
                        onClick={() => void handleExportGif()}
                        className="inline-flex h-6 items-center gap-1 rounded-md border border-white/[0.09] bg-white/[0.04] px-2 text-[11px] font-medium text-zinc-300 transition-colors hover:bg-white/[0.09] hover:text-zinc-100 disabled:cursor-not-allowed disabled:opacity-40"
                      >
                        {exportingGif ? (
                          <Loader2 size={11} className="animate-spin" aria-hidden />
                        ) : (
                          <Download size={11} aria-hidden />
                        )}
                        <span>{exportingGif ? exportProgress || "Exporting…" : "Export GIF"}</span>
                      </button>

                      <button
                        type="button"
                        data-testid="swarm-jump-live"
                        aria-pressed={followingLive && frame.atHead}
                        onClick={jumpLive}
                        className={`h-6 rounded-full px-2 text-[11px] font-medium transition-colors ${
                          followingLive && frame.atHead
                            ? "bg-tone-success/15 text-tone-success"
                            : "bg-white/[0.06] text-zinc-400 hover:bg-white/[0.1] hover:text-zinc-100"
                        }`}
                      >
                        Live
                      </button>

                      <div
                        role="group"
                        aria-label="Graph view mode"
                        className="inline-flex rounded-md border border-white/[0.08] bg-ink-950/60 p-0.5"
                      >
                        <button
                          type="button"
                          data-testid="swarm-graph-mode-hive"
                          aria-pressed={graphMode === "hive"}
                          onClick={() => setGraphMode("hive")}
                          className={`rounded px-2 py-0.5 text-[11px] font-medium transition-colors ${
                            graphMode === "hive" ? "bg-white/[0.1] text-zinc-100" : "text-zinc-500 hover:text-zinc-200"
                          }`}
                        >
                          Hive
                        </button>
                        <button
                          type="button"
                          data-testid="swarm-graph-mode-mentions"
                          aria-pressed={graphMode === "mentions"}
                          onClick={() => setGraphMode("mentions")}
                          className={`rounded px-2 py-0.5 text-[11px] font-medium transition-colors ${
                            graphMode === "mentions"
                              ? "bg-white/[0.1] text-zinc-100"
                              : "text-zinc-500 hover:text-zinc-200"
                          }`}
                        >
                          Mentions
                        </button>
                      </div>
                    </div>
                  </div>

                  {exportError ? (
                    <p role="alert" data-testid="swarm-export-error" className="text-[11px] text-tone-danger">
                      Could not export GIF: {exportError}
                    </p>
                  ) : null}

                  {/* Range scrubber + step readout */}
                  <div className="flex items-center gap-2">
                    <input
                      type="range"
                      data-testid="swarm-scrubber"
                      aria-label="Swarm timeline scrubber"
                      min={0}
                      max={Math.max(0, messages.length - 1)}
                      step={1}
                      disabled={messages.length <= 1}
                      value={Math.max(0, currentMessageIndex)}
                      onChange={(e) => stepToIndex(Number(e.target.value))}
                      className="h-1.5 min-w-0 flex-1 cursor-pointer accent-accent disabled:cursor-default disabled:opacity-40"
                    />
                    <span
                      data-testid="swarm-step-readout"
                      className="shrink-0 font-mono text-[11px] tabular-nums text-zinc-400"
                    >
                      {frame.activeMessage
                        ? `${frame.stepIndex} of ${frame.totalSteps} · #${frame.activeMessage.seq}${
                            swarmShortTime(frame.activeMessage.time)
                              ? ` · ${swarmShortTime(frame.activeMessage.time)}`
                              : ""
                          }`
                        : "0 of 0"}
                    </span>
                  </div>
                </div>

                {/* SVG Stage */}
                {graphMode === "hive" ? (
                  <SwarmHiveGraph
                    frame={frame}
                    membersByName={membersByName}
                    expanded={expandedView}
                    selectedMember={selectedMember}
                    onSelectMember={handleSelectMember}
                    onHoverMember={setHoveredMember}
                  />
                ) : (
                  <SwarmMentionsGraph
                    frame={frame}
                    membersByName={membersByName}
                    expanded={expandedView}
                    expandAll={expandAll}
                    onToggleExpandAll={() => setExpandAll((v) => !v)}
                    selectedMember={selectedMember}
                    onSelectMember={handleSelectMember}
                    onHoverMember={setHoveredMember}
                  />
                )}

                {/* Hover / Selected member telemetry card */}
                {inspectName ? (
                  <div
                    data-testid="swarm-selected-member"
                    className="space-y-1.5 rounded-lg border border-accent/25 bg-accent/[0.06] px-2.5 py-2 text-[12px]"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex min-w-0 items-center gap-2">
                        {(() => {
                          const role = inferSwarmRole(
                            inspectMember ?? { name: inspectName, role: inspectName === "coordinator" ? "coordinator" : "worker" },
                          );
                          const st = frame.memberStates[inspectName] ?? inspectMember?.state ?? "waiting";
                          const isQueued = inspectMember?.streamState === "queued";
                          return (
                            <>
                              <SwarmRoleAvatar
                                role={role}
                                size={22}
                                state={st}
                                streamState={inspectMember?.streamState}
                              />
                              {inspectMember && hasToolMark(inspectMember.harness) ? (
                                <ToolMark id={inspectMember.harness} size={13} />
                              ) : null}
                              <span className="truncate font-medium text-zinc-100">{inspectName}</span>
                              <span
                                className={`rounded-full border px-1.5 py-0 text-[10px] font-medium ${SWARM_ROLE_SPECS[role].pillClass}`}
                              >
                                {swarmRoleLabel(role)}
                              </span>
                              <span
                                className={`rounded-full border px-1.5 py-0 text-[10px] ${stateBadgeClass(st, isQueued)}`}
                              >
                                {isQueued ? "Queued" : swarmStateLabel(st)}
                              </span>
                            </>
                          );
                        })()}
                      </div>
                      <div className="flex items-center gap-1">
                        {onSelectWorker && inspectMember ? (
                          <button
                            type="button"
                            data-testid="swarm-open-worker-steps"
                            onClick={() => onSelectWorker(inspectMember)}
                            className="shrink-0 rounded bg-accent/15 px-2 py-0.5 text-[11px] font-medium text-accent-soft hover:bg-accent/25"
                          >
                            Open steps
                          </button>
                        ) : null}
                        <button
                          type="button"
                          onClick={() => {
                            setBoardFilter(inspectName);
                            setSubTab("board");
                          }}
                          className="shrink-0 rounded px-2 py-0.5 text-[11px] text-accent-soft hover:bg-accent/15"
                        >
                          View posts
                        </button>
                      </div>
                    </div>

                    {inspectMember &&
                    (inspectMember.model ||
                      inspectMember.tokensIn !== undefined ||
                      inspectMember.tokensOut !== undefined ||
                      inspectMember.cachePct != null ||
                      inspectMember.steps !== undefined ||
                      inspectMember.worktreeBranch ||
                      inspectMember.streamNote) ? (
                      <div
                        data-testid="swarm-member-telemetry"
                        className="flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-[11px] text-zinc-400"
                      >
                        {inspectMember.model ? (
                          <span className="text-zinc-200">{inspectMember.model}</span>
                        ) : null}
                        {inspectMember.tokensIn !== undefined || inspectMember.tokensOut !== undefined ? (
                          <span>
                            {formatCompactTokens(inspectMember.tokensIn ?? 0)} in /{" "}
                            {formatCompactTokens(inspectMember.tokensOut ?? 0)} out
                          </span>
                        ) : null}
                        {inspectMember.cachePct != null ? (
                          <span className="text-tone-success">{inspectMember.cachePct}% cached</span>
                        ) : null}
                        {inspectMember.steps !== undefined ? (
                          <span>
                            {inspectMember.steps} {inspectMember.steps === 1 ? "step" : "steps"}
                          </span>
                        ) : null}
                        {inspectMember.worktreeBranch ? (
                          <span title="Its own copy of the folder">Branch: {inspectMember.worktreeBranch}</span>
                        ) : null}
                        {inspectMember.streamNote ? (
                          <span className="text-tone-warn">{inspectMember.streamNote}</span>
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                ) : null}

                {/* Legend */}
                {graphMode === "hive" ? (
                  <div
                    data-testid="swarm-legend"
                    className="flex flex-wrap items-center gap-x-3 gap-y-1 px-1 text-[11px] text-zinc-500"
                  >
                    <span className="inline-flex items-center gap-1">
                      <span className="h-2 w-2 rounded-full bg-tone-success" aria-hidden /> Tasks done
                    </span>
                    <span className="inline-flex items-center gap-1">
                      <span className="inline-block h-0.5 w-3 bg-accent" aria-hidden /> Message just sent
                    </span>
                    <span className="inline-flex items-center gap-1">
                      <span className="inline-block w-3 border-t border-dashed border-tone-warn" aria-hidden /> Waiting on
                    </span>
                    <span className="inline-flex items-center gap-1">
                      <span className="h-2 w-2 rounded-full bg-accent" aria-hidden /> Working
                    </span>
                    <span className="inline-flex items-center gap-1">
                      <span className="h-2 w-2 rounded-full border border-dashed border-tone-warn" aria-hidden /> Queued
                    </span>
                  </div>
                ) : (
                  <div
                    data-testid="swarm-legend"
                    className="flex flex-wrap items-center gap-x-3 gap-y-1 px-1 text-[11px] text-zinc-500"
                  >
                    <span className="inline-flex items-center gap-1">
                      <span className="inline-block h-0.5 w-3 bg-zinc-300" aria-hidden /> Direct @mention (count)
                    </span>
                    <span className="inline-flex items-center gap-1">
                      <span className="inline-block h-0.5 w-3 bg-accent" aria-hidden /> Message just sent
                    </span>
                    <span className="inline-flex items-center gap-1">
                      <span className="inline-block w-3 border-t border-dashed border-zinc-400" aria-hidden /> @all broadcast
                    </span>
                    <span className="inline-flex items-center gap-1">
                      <span className="h-2.5 w-2.5 rounded-full border border-dotted border-zinc-400" aria-hidden /> Posted with no mention
                    </span>
                  </div>
                )}

                {/* Active message footer card */}
                <div
                  data-testid="swarm-active-message"
                  className="rounded-xl border border-white/[0.08] bg-ink-900/70 p-2.5"
                >
                  {frame.activeMessage ? (
                    <div className="space-y-1.5">
                      <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                        <span className="rounded bg-white/[0.07] px-1.5 py-0.5 font-mono text-zinc-300">
                          #{frame.activeMessage.seq}
                        </span>
                        {(() => {
                          const sender = membersByName.get(frame.activeMessage.agent);
                          const role = inferSwarmRole(
                            sender ?? {
                              name: frame.activeMessage.agent,
                              role: frame.activeMessage.agent === "coordinator" ? "coordinator" : "worker",
                            },
                          );
                          return (
                            <>
                              <SwarmRoleAvatar role={role} size={16} showStateCue={false} />
                              {sender && hasToolMark(sender.harness) ? (
                                <ToolMark id={sender.harness} size={12} />
                              ) : null}
                            </>
                          );
                        })()}
                        <span className="font-medium text-zinc-100">{frame.activeMessage.agent}</span>
                        {frame.activeMessage.done ? (
                          <span className="rounded-full border border-tone-success/30 bg-tone-success/10 px-1.5 py-0 text-[10px] font-medium text-tone-success">
                            done
                          </span>
                        ) : null}
                        {frame.activeMessage.time ? (
                          <span className="ml-auto font-mono text-zinc-500">
                            {swarmShortTime(frame.activeMessage.time)}
                          </span>
                        ) : null}
                      </div>
                      <p className="max-h-28 overflow-y-auto whitespace-pre-wrap break-words text-[12px] leading-relaxed text-zinc-300">
                        <RichSwarmText text={frame.activeMessage.text} />
                      </p>
                    </div>
                  ) : (
                    <p className="text-[12px] text-zinc-500">No board messages yet.</p>
                  )}
                </div>
              </div>
            ) : null}

            {/* ── OVERVIEW SUB-TAB ── */}
            {subTab === "overview" ? (
              <div data-testid="swarm-tab-overview" className="space-y-3">
                <div
                  data-testid="swarm-goal-card"
                  className="space-y-2 rounded-xl border border-white/[0.08] bg-ink-900/70 p-3"
                >
                  <div className="flex items-center justify-between gap-2">
                    <h4 className="text-[12px] font-semibold uppercase tracking-wide text-zinc-400">Goal</h4>
                    <span className="font-mono text-[11px] text-accent-soft">
                      {frame.doneTasks} of {frame.totalTasks} done
                    </span>
                  </div>
                  <p className="text-[13px] font-medium text-zinc-100">
                    {snapshot.goal?.title || snapshot.title || "Active swarm"}
                  </p>
                  {snapshot.goal?.line ? (
                    <p className="text-[12px] leading-relaxed text-zinc-400">{snapshot.goal.line}</p>
                  ) : null}
                  {frame.totalTasks > 0 ? (
                    <div className="h-1.5 overflow-hidden rounded-full bg-white/[0.07]" aria-hidden>
                      <div
                        className={`h-full rounded-full transition-all ${
                          frame.doneTasks === frame.totalTasks ? "bg-tone-success" : "bg-accent"
                        }`}
                        style={{ width: `${Math.round((frame.doneTasks / frame.totalTasks) * 100)}%` }}
                      />
                    </div>
                  ) : null}
                </div>

                {frame.threads.length === 0 ? (
                  <p className="text-[12px] text-zinc-500">No workstreams yet.</p>
                ) : (
                  <div data-testid="swarm-thread-list" className="space-y-2">
                    {frame.threads.map((t) => {
                      const pct = t.totalCount > 0 ? Math.round((t.doneCount / t.totalCount) * 100) : 0;
                      return (
                        <div
                          key={t.id}
                          data-testid={`swarm-overview-thread-${t.id}`}
                          className="space-y-2 rounded-xl border border-white/[0.08] bg-ink-900/50 p-3"
                        >
                          <div className="flex items-start justify-between gap-2">
                            <div className="min-w-0">
                              <p className="truncate text-[13px] font-medium text-zinc-100">{t.title}</p>
                              {t.goal ? <p className="text-[12px] text-zinc-400">{t.goal}</p> : null}
                            </div>
                            <span
                              className={`shrink-0 rounded-full border px-2 py-0.5 font-mono text-[11px] ${
                                t.allDone
                                  ? "border-tone-success/35 bg-tone-success/10 text-tone-success"
                                  : t.active
                                    ? "border-accent/35 bg-accent/10 text-accent-soft"
                                    : "border-white/10 bg-white/[0.04] text-zinc-400"
                              }`}
                            >
                              {t.doneCount}/{t.totalCount}
                            </span>
                          </div>
                          <div className="h-1 overflow-hidden rounded-full bg-white/[0.06]" aria-hidden>
                            <div
                              className={`h-full rounded-full ${t.allDone ? "bg-tone-success" : "bg-accent"}`}
                              style={{ width: `${pct}%` }}
                            />
                          </div>
                          <ul className="space-y-1.5">
                            {t.tasks.map((taskName) => {
                              const m = membersByName.get(taskName);
                              const st = frame.memberStates[taskName] ?? m?.state ?? "waiting";
                              const role = inferSwarmRole(m ?? { name: taskName, role: "worker" });
                              return (
                                <li
                                  key={taskName}
                                  className="flex items-start gap-2 rounded-lg bg-white/[0.03] px-2 py-1.5 text-[12px]"
                                >
                                  <span className="mt-0.5 flex shrink-0 items-center gap-1">
                                    <SwarmRoleAvatar
                                      role={role}
                                      size={18}
                                      state={st}
                                      streamState={m?.streamState}
                                    />
                                    {m && hasToolMark(m.harness) ? (
                                      <ToolMark id={m.harness} size={12} />
                                    ) : null}
                                  </span>
                                  <div className="min-w-0 flex-1">
                                    <div className="flex items-center gap-1.5">
                                      {onSelectWorker && m ? (
                                        <button
                                          type="button"
                                          onClick={() => onSelectWorker(m)}
                                          className="truncate font-medium text-zinc-200 hover:text-accent-soft hover:underline"
                                        >
                                          {taskName}
                                        </button>
                                      ) : (
                                        <span className="truncate font-medium text-zinc-200">{taskName}</span>
                                      )}
                                      <span
                                        className={`ml-auto shrink-0 rounded-full border px-1.5 py-0 text-[10px] font-medium ${stateBadgeClass(
                                          st,
                                          m?.streamState === "queued",
                                        )}`}
                                      >
                                        {m?.streamState === "queued" ? "Queued" : swarmStateLabel(st)}
                                      </span>
                                    </div>
                                    {m?.task ? (
                                      <p className="mt-0.5 line-clamp-2 text-[11px] text-zinc-400">{m.task}</p>
                                    ) : null}
                                  </div>
                                </li>
                              );
                            })}
                          </ul>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            ) : null}

            {/* ── BOARD SUB-TAB ── */}
            {subTab === "board" ? (
              <div data-testid="swarm-tab-board" className="space-y-2.5">
                <div
                  data-testid="swarm-board-filters"
                  className="flex flex-wrap items-center gap-1"
                  role="group"
                  aria-label="Filter messages by member"
                >
                  <button
                    type="button"
                    data-testid="swarm-filter-all"
                    aria-pressed={boardFilter === null}
                    onClick={() => setBoardFilter(null)}
                    className={`h-6 rounded-full px-2.5 text-[11px] font-medium transition-colors ${
                      boardFilter === null
                        ? "bg-accent/15 text-accent-soft"
                        : "bg-white/[0.05] text-zinc-400 hover:bg-white/[0.09] hover:text-zinc-200"
                    }`}
                  >
                    All ({messages.length})
                  </button>
                  {frame.visibleMembers.map((m) => (
                    <button
                      key={m.name}
                      type="button"
                      data-testid={`swarm-filter-${m.name}`}
                      aria-pressed={boardFilter === m.name}
                      onClick={() => setBoardFilter((cur) => (cur === m.name ? null : m.name))}
                      className={`inline-flex h-6 items-center gap-1 rounded-full px-2 text-[11px] font-medium transition-colors ${
                        boardFilter === m.name
                          ? "bg-accent/15 text-accent-soft"
                          : "bg-white/[0.05] text-zinc-400 hover:bg-white/[0.09] hover:text-zinc-200"
                      }`}
                    >
                      <SwarmRoleAvatar role={inferSwarmRole(m)} size={14} showStateCue={false} />
                      {hasToolMark(m.harness) ? <ToolMark id={m.harness} size={11} /> : null}
                      <span>{m.name}</span>
                    </button>
                  ))}
                </div>

                {snapshot.truncated ? (
                  <p data-testid="swarm-truncated-note" className="text-[11px] text-zinc-500">
                    Showing the newest board messages; older posts were trimmed.
                  </p>
                ) : null}

                {filteredMessages.length === 0 ? (
                  <p className="py-3 text-[12px] text-zinc-500">No messages match this filter.</p>
                ) : (
                  <ul data-testid="swarm-board-list" className="space-y-2">
                    {filteredMessages.map((msg: SwarmMessage) => {
                      const sender = membersByName.get(msg.agent);
                      const role = inferSwarmRole(
                        sender ?? { name: msg.agent, role: msg.agent === "coordinator" ? "coordinator" : "worker" },
                      );
                      return (
                        <li
                          key={msg.seq}
                          data-testid={`swarm-msg-${msg.seq}`}
                          className="space-y-1 rounded-xl border border-white/[0.07] bg-ink-900/60 p-2.5"
                        >
                          <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                            <button
                              type="button"
                              title={`Inspect #${msg.seq} on Graph`}
                              onClick={() => {
                                const idx = messages.findIndex((m) => m.seq === msg.seq);
                                if (idx >= 0) stepToIndex(idx);
                                setSubTab("graph");
                              }}
                              className="rounded bg-white/[0.07] px-1.5 py-0.5 font-mono text-zinc-300 transition-colors hover:bg-accent/20 hover:text-accent-soft"
                            >
                              #{msg.seq}
                            </button>
                            <SwarmRoleAvatar role={role} size={16} showStateCue={false} />
                            {sender && hasToolMark(sender.harness) ? <ToolMark id={sender.harness} size={12} /> : null}
                            <span className="font-medium text-zinc-100">{msg.agent}</span>
                            {msg.done ? (
                              <span
                                data-testid={`swarm-msg-done-${msg.seq}`}
                                className="rounded-full border border-tone-success/30 bg-tone-success/10 px-1.5 py-0 text-[10px] font-medium text-tone-success"
                              >
                                done
                              </span>
                            ) : null}
                            {msg.time ? (
                              <span className="ml-auto font-mono text-zinc-500">{swarmShortTime(msg.time)}</span>
                            ) : null}
                          </div>
                          <p className="whitespace-pre-wrap break-words text-[12px] leading-relaxed text-zinc-300">
                            <RichSwarmText text={msg.text} />
                          </p>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </div>
            ) : null}

            {/* ── MEMBERS SUB-TAB ── */}
            {subTab === "members" ? (
              <div data-testid="swarm-tab-members" className="space-y-2">
                {frame.visibleMembers.length === 0 ? (
                  <p className="py-3 text-[12px] text-zinc-500">No members listed yet.</p>
                ) : (
                  <ul data-testid="swarm-members-list" className="space-y-2">
                    {frame.visibleMembers.map((m) => {
                      const st = frame.memberStates[m.name] ?? m.state;
                      const role = inferSwarmRole(m);
                      const isQueued = m.streamState === "queued";
                      return (
                        <li
                          key={m.name}
                          data-testid={`swarm-member-row-${m.name}`}
                          className="space-y-1.5 rounded-xl border border-white/[0.07] bg-ink-900/60 p-2.5"
                        >
                          <div className="flex flex-wrap items-center gap-1.5">
                            <SwarmRoleAvatar role={role} size={22} state={st} streamState={m.streamState} />
                            {hasToolMark(m.harness) ? <ToolMark id={m.harness} size={13} /> : null}
                            {onSelectWorker ? (
                              <button
                                type="button"
                                onClick={() => onSelectWorker(m)}
                                className="text-[13px] font-medium text-zinc-100 hover:text-accent-soft hover:underline"
                              >
                                {m.name}
                              </button>
                            ) : (
                              <span className="text-[13px] font-medium text-zinc-100">{m.name}</span>
                            )}
                            <span
                              className={`rounded-full border px-1.5 py-0 text-[10px] font-medium ${SWARM_ROLE_SPECS[role].pillClass}`}
                            >
                              {swarmRoleLabel(role)}
                            </span>
                            <span className="rounded bg-white/[0.06] px-1.5 py-0.5 text-[10px] font-medium text-zinc-400">
                              {m.role === "coordinator" ? "Coordinator" : "Worker"}
                            </span>
                            <span
                              data-testid={`swarm-member-state-${m.name}`}
                              className={`ml-auto rounded-full border px-2 py-0.5 text-[11px] font-medium ${stateBadgeClass(
                                st,
                                isQueued,
                              )}`}
                            >
                              {isQueued ? "Queued" : swarmStateLabel(st)}
                            </span>
                          </div>
                          {m.model ? (
                            <p className="truncate font-mono text-[11px] text-zinc-400" title={m.model}>
                              {m.model}
                            </p>
                          ) : null}
                          {m.tokensIn !== undefined ||
                          m.tokensOut !== undefined ||
                          m.cachePct != null ||
                          m.steps !== undefined ||
                          m.worktreeBranch ? (
                            <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 font-mono text-[10.5px] text-zinc-400">
                              {m.tokensIn !== undefined || m.tokensOut !== undefined ? (
                                <span>
                                  {formatCompactTokens(m.tokensIn ?? 0)} in / {formatCompactTokens(m.tokensOut ?? 0)} out
                                </span>
                              ) : null}
                              {m.cachePct != null ? (
                                <span className="text-tone-success">{m.cachePct}% cached</span>
                              ) : null}
                              {m.steps !== undefined ? (
                                <span>
                                  {m.steps} {m.steps === 1 ? "step" : "steps"}
                                </span>
                              ) : null}
                              {m.worktreeBranch ? <span>Branch: {m.worktreeBranch}</span> : null}
                            </div>
                          ) : null}
                          {m.streamNote ? (
                            <p className="text-[11px] text-tone-warn">{m.streamNote}</p>
                          ) : null}
                          {m.task ? <p className="text-[12px] leading-snug text-zinc-300">{m.task}</p> : null}
                          <div className="flex items-center justify-between gap-2 text-[11px] text-zinc-500">
                            <span>
                              {m.lastPostSeq > 0 ? `Last post #${m.lastPostSeq}` : "No posts yet"}
                              {m.lastPostTime ? ` · ${swarmShortTime(m.lastPostTime)}` : ""}
                            </span>
                            <div className="flex items-center gap-2">
                              {onSelectWorker ? (
                                <button
                                  type="button"
                                  onClick={() => onSelectWorker(m)}
                                  className="text-zinc-300 hover:text-accent-soft hover:underline"
                                >
                                  Open steps
                                </button>
                              ) : null}
                              <button
                                type="button"
                                onClick={() => {
                                  setBoardFilter(m.name);
                                  setSubTab("board");
                                }}
                                className="text-accent-soft hover:underline"
                              >
                                Board posts
                              </button>
                            </div>
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </div>
            ) : null}
          </div>
        </>
      )}
    </div>
  );

  if (overlayOpen && typeof document !== "undefined") {
    return (
      <>
        <div
          data-testid="swarm-docked-placeholder"
          className="space-y-2 rounded-xl border border-white/[0.08] bg-ink-900/50 p-3 text-[12px] text-zinc-400"
        >
          <p>Swarm is open in expanded view.</p>
          <button
            type="button"
            data-testid="swarm-dock-inline"
            onClick={() => setExpanded(false)}
            className="inline-flex items-center gap-1.5 rounded-md bg-white/[0.07] px-2.5 py-1 text-[12px] text-zinc-200 transition-colors hover:bg-white/[0.12]"
          >
            <Minimize2 size={12} aria-hidden />
            Dock here
          </button>
        </div>
        {createPortal(
          <div
            data-testid="swarm-expanded-backdrop"
            onClick={(e) => {
              if (e.target === e.currentTarget) setExpanded(false);
            }}
            className="fixed inset-0 z-50 flex items-center justify-center bg-ink-950/75 p-4 backdrop-blur-sm"
          >
            <div
              ref={overlayRef}
              role="dialog"
              aria-modal="true"
              aria-label={snapshot?.title ? `${snapshot.title} — Swarm` : "Swarm"}
              tabIndex={-1}
              data-testid="swarm-expanded-overlay"
              className="flex h-[84vh] w-full max-w-6xl flex-col overflow-hidden rounded-2xl border border-white/10 bg-ink-900 shadow-card outline-none"
            >
              {renderContent(true)}
            </div>
          </div>,
          document.body,
        )}
      </>
    );
  }

  return renderContent(false);
}
