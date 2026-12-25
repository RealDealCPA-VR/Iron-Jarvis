"use client";

/**
 * Custom offline SVG role avatars for Iron Jarvis Swarm visualizers (v1.805.0).
 *
 * Provides both:
 * - `SwarmRoleAvatar`: standalone React `<svg>` badge for HTML cards, member
 *   rows, headers, and hover/select telemetry bars.
 * - `SwarmRoleAvatarSvg`: embeddable SVG `<g>` renderer positioned directly
 *   inside Hive hexagons and top-down Mentions graph nodes.
 *
 * Every role carries a distinct silhouette + dark emerald/zinc accent + title,
 * and every execution/stream state carries a non-colour cue (ring dash pattern,
 * checkmark badge, queued clock pip, or retired slash) so state is never told
 * by hue alone.
 */

import type { SwarmMemberState, SwarmRoleKind, SwarmStreamState } from "@/lib/buildSwarm";

export interface SwarmRoleVisualSpec {
  role: SwarmRoleKind;
  label: string;
  /** Primary stroke / emblem tint (hex for Canvas/GIF parity and crisp dark UI). */
  accent: string;
  /** Secondary emblem highlight tint. */
  highlight: string;
  /** Soft circular fill tint behind the emblem. */
  fill: string;
  /** Tailwind badge classes for HTML role pills. */
  pillClass: string;
}

export const SWARM_ROLE_SPECS: Readonly<Record<SwarmRoleKind, SwarmRoleVisualSpec>> = {
  lead: {
    role: "lead",
    label: "Lead",
    accent: "#34d399",
    highlight: "#fbbf24",
    fill: "rgba(16, 185, 129, 0.20)",
    pillClass: "border-tone-success/35 bg-tone-success/12 text-tone-success",
  },
  doer: {
    role: "doer",
    label: "Doer",
    accent: "#22d3ee",
    highlight: "#34d399",
    fill: "rgba(34, 211, 238, 0.16)",
    pillClass: "border-accent/35 bg-accent/12 text-accent-soft",
  },
  reviewer: {
    role: "reviewer",
    label: "Reviewer",
    accent: "#a78bfa",
    highlight: "#fbbf24",
    fill: "rgba(167, 139, 250, 0.18)",
    pillClass: "border-tone-violet/35 bg-tone-violet/12 text-tone-violet",
  },
  researcher: {
    role: "researcher",
    label: "Researcher",
    accent: "#38bdf8",
    highlight: "#2dd4bf",
    fill: "rgba(56, 189, 248, 0.17)",
    pillClass: "border-tone-info/35 bg-tone-info/12 text-tone-info",
  },
  integrator: {
    role: "integrator",
    label: "Integrator",
    accent: "#10b981",
    highlight: "#6ee7b7",
    fill: "rgba(16, 185, 129, 0.18)",
    pillClass: "border-tone-success/35 bg-tone-success/12 text-tone-success",
  },
};

export function swarmRoleLabel(role: SwarmRoleKind): string {
  return SWARM_ROLE_SPECS[role].label;
}

function stateCueLabel(state?: SwarmMemberState, streamState?: SwarmStreamState): string {
  if (streamState === "queued") return "Queued for stream";
  switch (state) {
    case "working":
      return "Working";
    case "done":
      return "Done";
    case "killed":
      return "Retired";
    case "stopped":
      return "Stopped";
    case "waiting":
      return "Waiting";
    default:
      return "";
  }
}

function ringStrokeFor(
  role: SwarmRoleKind,
  state?: SwarmMemberState,
  streamState?: SwarmStreamState,
): { stroke: string; dash?: string; width: number; opacity: number } {
  const spec = SWARM_ROLE_SPECS[role];
  if (streamState === "queued") {
    return { stroke: "#fbbf24", dash: "3.5 2.5", width: 2, opacity: 1 };
  }
  switch (state) {
    case "working":
      return { stroke: spec.accent, width: 2.1, opacity: 1 };
    case "done":
      return { stroke: "#34d399", width: 2, opacity: 1 };
    case "killed":
      return { stroke: "#fb7185", dash: "2 2", width: 1.6, opacity: 0.58 };
    case "stopped":
      return { stroke: "#94a3b8", dash: "2 2", width: 1.5, opacity: 0.65 };
    case "waiting":
      return { stroke: spec.accent, dash: "4 2.5", width: 1.5, opacity: 0.9 };
    default:
      return { stroke: spec.accent, width: 1.6, opacity: 1 };
  }
}

/** Crisp 24×24 role glyph paths centered in `(0..24, 0..24)`. */
function RoleEmblemPaths({ role }: { role: SwarmRoleKind }) {
  const spec = SWARM_ROLE_SPECS[role];
  switch (role) {
    case "lead":
      // Command Crown inside subtle Hex Core
      return (
        <g data-role-emblem="lead">
          <polygon
            points="12,2.2 20.4,7 20.4,17 12,21.8 3.6,17 3.6,7"
            fill="none"
            stroke={spec.accent}
            strokeWidth={1.5}
            strokeLinejoin="round"
            opacity={0.75}
          />
          <path
            d="M6.4 15.8L5.6 9.3L9.3 11.8L12 7.2L14.7 11.8L18.4 9.3L17.6 15.8Z"
            fill={spec.highlight}
            stroke={spec.highlight}
            strokeWidth={0.9}
            strokeLinejoin="round"
          />
          <line x1="7" y1="17.8" x2="17" y2="17.8" stroke={spec.accent} strokeWidth={1.6} strokeLinecap="round" />
        </g>
      );
    case "doer":
      // Forge Wrench + Hammer cross silhouette
      return (
        <g data-role-emblem="doer">
          <path
            d="M15.6 4.4a4 4 0 0 0-4.7 5.2L5.6 14.9a1.8 1.8 0 0 0 2.5 2.5l5.3-5.3a4 4 0 0 0 5.2-4.7l-2.3 2.3-2.1-.6-.6-2.1 2-2.6Z"
            fill={spec.accent}
            fillOpacity={0.28}
            stroke={spec.accent}
            strokeWidth={1.55}
            strokeLinejoin="round"
          />
          <path
            d="M14.5 14.5l4.2 4.2"
            stroke={spec.highlight}
            strokeWidth={2}
            strokeLinecap="round"
          />
          <circle cx="7" cy="16.2" r="1.05" fill={spec.highlight} />
        </g>
      );
    case "reviewer":
      // Shield + Check emblem
      return (
        <g data-role-emblem="reviewer">
          <path
            d="M12 3.2L18.8 6v5.2c0 4.4-2.8 7.6-6.8 9.4-4-1.8-6.8-5-6.8-9.4V6L12 3.2Z"
            fill={spec.accent}
            fillOpacity={0.22}
            stroke={spec.accent}
            strokeWidth={1.6}
            strokeLinejoin="round"
          />
          <path
            d="M8.6 12.1l2.3 2.4 4.7-4.8"
            fill="none"
            stroke={spec.highlight}
            strokeWidth={2}
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </g>
      );
    case "researcher":
      // Compass / Radar emblem
      return (
        <g data-role-emblem="researcher">
          <circle
            cx="12"
            cy="12"
            r="8.4"
            fill="none"
            stroke={spec.accent}
            strokeWidth={1.5}
            strokeDasharray="11 2.5"
          />
          <polygon
            points="12,5.6 14.4,12 12,18.4 9.6,12"
            fill={spec.highlight}
            fillOpacity={0.32}
            stroke={spec.highlight}
            strokeWidth={1.3}
            strokeLinejoin="round"
          />
          <polygon points="12,5.6 14.1,12 12,11.2 9.9,12" fill={spec.accent} />
          <circle cx="12" cy="12" r="1.4" fill="#f8fafc" />
        </g>
      );
    case "integrator":
      // Git-Merge Branch emblem
      return (
        <g data-role-emblem="integrator">
          <line x1="7.5" y1="6.8" x2="7.5" y2="17.2" stroke={spec.accent} strokeWidth={1.8} strokeLinecap="round" />
          <path
            d="M16.5 8.8c0 3.4-2.2 4.6-6.4 5.2l-2.6.3"
            fill="none"
            stroke={spec.highlight}
            strokeWidth={1.8}
            strokeLinecap="round"
          />
          <circle cx="7.5" cy="6.2" r="2.2" fill="#0b0d11" stroke={spec.accent} strokeWidth={1.7} />
          <circle cx="16.5" cy="7.2" r="2.2" fill="#0b0d11" stroke={spec.highlight} strokeWidth={1.7} />
          <circle cx="7.5" cy="17.8" r="2.2" fill={spec.accent} stroke={spec.highlight} strokeWidth={1.3} />
        </g>
      );
  }
}

/** Non-color corner status marker rendered inside the SVG group around `(cx, cy, radius)`. */
function StateCornerCue({
  cx,
  cy,
  radius,
  state,
  streamState,
}: {
  cx: number;
  cy: number;
  radius: number;
  state?: SwarmMemberState;
  streamState?: SwarmStreamState;
}) {
  const bx = cx + radius * 0.72;
  const by = cy - radius * 0.68;
  const br = Math.max(4.4, radius * 0.3);

  if (streamState === "queued") {
    // Queued-for-stream clock badge
    return (
      <g data-swarm-state-cue="queued">
        <circle cx={bx} cy={by} r={br} fill="#181c25" stroke="#fbbf24" strokeWidth={1.2} />
        <path
          d={`M ${bx.toFixed(1)} ${(by - br * 0.48).toFixed(1)} L ${bx.toFixed(1)} ${by.toFixed(1)} L ${(bx + br * 0.42).toFixed(1)} ${(by + br * 0.24).toFixed(1)}`}
          fill="none"
          stroke="#fbbf24"
          strokeWidth={1.2}
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </g>
    );
  }
  if (state === "done") {
    // Completed checkmark badge
    return (
      <g data-swarm-state-cue="done">
        <circle cx={bx} cy={by} r={br} fill="#064e3b" stroke="#34d399" strokeWidth={1.2} />
        <path
          d={`M ${(bx - br * 0.45).toFixed(1)} ${by.toFixed(1)} L ${(bx - br * 0.1).toFixed(1)} ${(by + br * 0.38).toFixed(1)} L ${(bx + br * 0.48).toFixed(1)} ${(by - br * 0.38).toFixed(1)}`}
          fill="none"
          stroke="#6ee7b7"
          strokeWidth={1.35}
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </g>
    );
  }
  if (state === "working") {
    // Active double-dot working pip
    return (
      <g data-swarm-state-cue="working">
        <circle cx={bx} cy={by} r={br} fill="#0b0d11" stroke="#34d399" strokeWidth={1.2} />
        <circle cx={bx} cy={by} r={br * 0.45} fill="#22d3ee" />
      </g>
    );
  }
  if (state === "killed") {
    // Retired X badge
    const d = br * 0.42;
    return (
      <g data-swarm-state-cue="killed">
        <circle cx={bx} cy={by} r={br} fill="#181c25" stroke="#fb7185" strokeWidth={1.2} />
        <path
          d={`M ${(bx - d).toFixed(1)} ${(by - d).toFixed(1)} L ${(bx + d).toFixed(1)} ${(by + d).toFixed(1)} M ${(bx + d).toFixed(1)} ${(by - d).toFixed(1)} L ${(bx - d).toFixed(1)} ${(by + d).toFixed(1)}`}
          stroke="#fb7185"
          strokeWidth={1.3}
          strokeLinecap="round"
        />
      </g>
    );
  }
  if (state === "stopped") {
    // Stopped pause bars badge
    const h = br * 0.46;
    const w = br * 0.26;
    return (
      <g data-swarm-state-cue="stopped">
        <circle cx={bx} cy={by} r={br} fill="#181c25" stroke="#94a3b8" strokeWidth={1.1} />
        <line x1={bx - w} y1={by - h} x2={bx - w} y2={by + h} stroke="#cbd5e1" strokeWidth={1.2} strokeLinecap="round" />
        <line x1={bx + w} y1={by - h} x2={bx + w} y2={by + h} stroke="#cbd5e1" strokeWidth={1.2} strokeLinecap="round" />
      </g>
    );
  }
  return null;
}

export interface SwarmRoleAvatarSvgProps {
  role: SwarmRoleKind;
  cx: number;
  cy: number;
  radius?: number;
  state?: SwarmMemberState;
  streamState?: SwarmStreamState;
  highlighted?: boolean;
  /** Optional dotted outer halo when this member posted with no mention. */
  noMentionRing?: boolean;
  /** Optional custom accessible title (defaults to role label + state). */
  title?: string;
}

/** Embeddable SVG `<g>` renderer for Hive hexes and Mentions graphs. */
export function SwarmRoleAvatarSvg({
  role,
  cx,
  cy,
  radius = 16,
  state,
  streamState,
  highlighted = false,
  noMentionRing = false,
  title,
}: SwarmRoleAvatarSvgProps) {
  const spec = SWARM_ROLE_SPECS[role];
  const ring = ringStrokeFor(role, state, streamState);
  const iconBox = radius * 1.24;
  const scale = iconBox / 24;
  const tx = cx - iconBox / 2;
  const ty = cy - iconBox / 2;
  const stateLabel = stateCueLabel(state, streamState);
  const effectiveTitle = title ?? (stateLabel ? `${spec.label} · ${stateLabel}` : spec.label);

  return (
    <g
      data-swarm-role={role}
      data-swarm-state={streamState === "queued" ? "queued" : (state ?? "idle")}
      opacity={ring.opacity}
    >
      <title>{effectiveTitle}</title>
      {noMentionRing ? (
        <circle
          cx={cx}
          cy={cy}
          r={radius + 6}
          fill="none"
          stroke="#94a3b8"
          strokeWidth={1.4}
          strokeDasharray="2.5 3.5"
        />
      ) : null}
      {highlighted ? (
        <circle
          cx={cx}
          cy={cy}
          r={radius + 3.5}
          fill="none"
          stroke={spec.accent}
          strokeWidth={1.6}
          opacity={0.7}
        />
      ) : null}
      <circle cx={cx} cy={cy} r={radius} fill="#0b0d11" />
      <circle
        cx={cx}
        cy={cy}
        r={radius}
        fill={spec.fill}
        stroke={ring.stroke}
        strokeWidth={ring.width}
        strokeDasharray={ring.dash}
      />
      <g transform={`translate(${tx.toFixed(2)}, ${ty.toFixed(2)}) scale(${scale.toFixed(4)})`}>
        <RoleEmblemPaths role={role} />
      </g>
      <StateCornerCue cx={cx} cy={cy} radius={radius} state={state} streamState={streamState} />
    </g>
  );
}

export interface SwarmRoleAvatarProps {
  role: SwarmRoleKind;
  size?: number;
  state?: SwarmMemberState;
  streamState?: SwarmStreamState;
  className?: string;
  /** Accessible title override (defaults to role name). */
  title?: string;
  showStateCue?: boolean;
}

/** Standalone React SVG avatar for HTML cards, member lists, and tooltips. */
export function SwarmRoleAvatar({
  role,
  size = 24,
  state,
  streamState,
  className,
  title,
  showStateCue = true,
}: SwarmRoleAvatarProps) {
  const spec = SWARM_ROLE_SPECS[role];
  const stateLabel = showStateCue ? stateCueLabel(state, streamState) : "";
  const ariaLabel = title ?? (stateLabel ? `${spec.label} (${stateLabel})` : spec.label);
  const ring = ringStrokeFor(role, showStateCue ? state : undefined, showStateCue ? streamState : undefined);

  return (
    <svg
      role="img"
      aria-label={ariaLabel}
      data-testid={`swarm-role-avatar-${role}`}
      data-swarm-role={role}
      data-swarm-state={streamState === "queued" ? "queued" : (state ?? "idle")}
      viewBox="0 0 36 36"
      width={size}
      height={size}
      className={["shrink-0", className].filter(Boolean).join(" ")}
    >
      <title>{ariaLabel}</title>
      <g opacity={ring.opacity}>
        <circle cx="18" cy="18" r="15" fill="#0b0d11" />
        <circle
          cx="18"
          cy="18"
          r="15"
          fill={spec.fill}
          stroke={ring.stroke}
          strokeWidth={ring.width}
          strokeDasharray={ring.dash}
        />
        <g transform="translate(6.6, 6.6) scale(0.95)">
          <RoleEmblemPaths role={role} />
        </g>
        {showStateCue ? (
          <StateCornerCue cx={18} cy={18} radius={15} state={state} streamState={streamState} />
        ) : null}
      </g>
    </svg>
  );
}
