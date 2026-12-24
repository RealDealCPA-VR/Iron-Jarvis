/**
 * Multi-Tool Team Presets & Orchestration data layer (v1.800.0).
 *
 * Pure module (zero React, zero lib/api imports — safe under test mocks):
 * - Typed contract matching `/build/app/team-presets*` and
 *   `/build/app/sessions/{sid}/team*`
 * - Defensive whitelisting decoders (`decodeTeamPresets`, `decodeTeamStatus`,
 *   `decodeTeamRun`)
 * - Stage label & progress helpers (`teamStageLabel`, `teamStageIndex`)
 * - Client-side validation helpers (`validateTeamStart`, `validateTeamPresetSave`)
 */

import { toolLabel, toolUnavailable, type CodingTool } from "./buildApp";

export interface TeamRoleSeat {
  name?: string;
  harness: string;
  model?: string;
  effort?: string;
  mode?: string;
  taskHint?: string;
}

export interface TeamPreset {
  id: string;
  name: string;
  folder?: string;
  builtin: boolean;
  lead: TeamRoleSeat;
  workers: TeamRoleSeat[];
  reviewer: TeamRoleSeat | null;
  maxRounds: number;
}

export type TeamRunStatus = "running" | "done" | "stopped" | "failed";

export type TeamRunStage =
  | "planning"
  | "working"
  | "reviewing"
  | "summarizing"
  | "done"
  | "stopped"
  | "failed";

export interface TeamRun {
  id: string;
  sessionId: string;
  status: TeamRunStatus;
  stage: TeamRunStage;
  round: number;
  maxRounds: number;
  task: string;
  presetId: string;
  lead: TeamRoleSeat;
  workers: TeamRoleSeat[];
  reviewer: TeamRoleSeat | null;
  summary: string;
  error: string;
  startedAt: number;
  finishedAt: number;
}

export interface TeamStatus {
  active: boolean;
  run: TeamRun | null;
}

export const TEAM_MIN_WORKERS = 1;
export const TEAM_MAX_WORKERS = 3;
export const TEAM_MIN_ROUNDS = 1;
export const TEAM_MAX_ROUNDS = 4;
export const TEAM_POLL_MS = 2_500;

export const TEAM_PIPELINE_STAGES: readonly TeamRunStage[] = [
  "planning",
  "working",
  "reviewing",
  "summarizing",
];

export const BUILTIN_DEFAULT_PRESET_ID = "claude-pi-antigravity";

/** Default fallback preset matching Iron Jarvis's built-in preset. */
export const DEFAULT_TEAM_PRESET: TeamPreset = {
  id: BUILTIN_DEFAULT_PRESET_ID,
  name: "Claude Lead · Pi Worker · Antigravity Review",
  builtin: true,
  lead: { name: "lead", harness: "claude-code", mode: "plan" },
  workers: [
    {
      name: "worker-1",
      harness: "pi",
      mode: "own",
      taskHint: "Implement changes and run targeted tests",
    },
  ],
  reviewer: { name: "reviewer", harness: "antigravity", mode: "plan" },
  maxRounds: 2,
};

const VALID_STATUSES = new Set<string>(["running", "done", "stopped", "failed"]);
const VALID_STAGES = new Set<string>([
  "planning",
  "working",
  "reviewing",
  "summarizing",
  "done",
  "stopped",
  "failed",
]);

function obj(v: unknown): Record<string, unknown> | null {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

function str(v: unknown, max = 2_000): string {
  return typeof v === "string" ? (v.length > max ? v.slice(0, max) : v) : "";
}

function finiteNum(v: unknown): number {
  return typeof v === "number" && Number.isFinite(v) ? v : 0;
}

function clampRounds(v: unknown, fallback = 2): number {
  if (typeof v !== "number" || !Number.isFinite(v)) return fallback;
  const n = Math.floor(v);
  if (n < TEAM_MIN_ROUNDS) return TEAM_MIN_ROUNDS;
  if (n > TEAM_MAX_ROUNDS) return TEAM_MAX_ROUNDS;
  return n;
}

function clampRoundCount(v: unknown, fallback = 1): number {
  if (typeof v !== "number" || !Number.isFinite(v) || v < 0) return fallback;
  return Math.floor(v);
}

/** Defensively decode one role seat. Returns null if `harness` is missing. */
export function decodeTeamSeat(raw: unknown): TeamRoleSeat | null {
  const r = obj(raw);
  if (!r) return null;
  const harness = str(r.harness, 64).trim();
  if (!harness) return null;
  const name = str(r.name, 80).trim();
  const model = str(r.model, 200).trim();
  const effort = str(r.effort, 40).trim();
  const mode = str(r.mode, 64).trim();
  const taskHint = str(r.taskHint ?? r.task_hint, 600).trim();
  return {
    harness,
    ...(name ? { name } : {}),
    ...(model ? { model } : {}),
    ...(effort ? { effort } : {}),
    ...(mode ? { mode } : {}),
    ...(taskHint ? { taskHint } : {}),
  };
}

/** Defensively decode one preset. Returns null if required fields are invalid. */
export function decodeTeamPreset(raw: unknown): TeamPreset | null {
  const r = obj(raw);
  if (!r) return null;
  const id = str(r.id, 120).trim();
  const name = str(r.name, 160).trim();
  const lead = decodeTeamSeat(r.lead);
  if (!id || !name || !lead) return null;

  const workers: TeamRoleSeat[] = [];
  if (Array.isArray(r.workers)) {
    for (const item of r.workers.slice(0, TEAM_MAX_WORKERS)) {
      const seat = decodeTeamSeat(item);
      if (seat) workers.push(seat);
    }
  }
  if (workers.length < TEAM_MIN_WORKERS) return null;

  const reviewer = r.reviewer ? decodeTeamSeat(r.reviewer) : null;
  const folder = str(r.folder, 1_000).trim();
  const maxRounds = clampRounds(r.maxRounds ?? r.max_rounds, 2);

  return {
    id,
    name,
    ...(folder ? { folder } : {}),
    builtin: r.builtin === true,
    lead,
    workers,
    reviewer,
    maxRounds,
  };
}

/** Decode `GET /build/app/team-presets` or `{ presets: [...] }` or an array. */
export function decodeTeamPresets(raw: unknown): TeamPreset[] {
  const list = Array.isArray(raw) ? raw : obj(raw) && Array.isArray(obj(raw)!.presets) ? (obj(raw)!.presets as unknown[]) : [];
  const out: TeamPreset[] = [];
  const seen = new Set<string>();
  for (const item of list.slice(0, 100)) {
    const p = decodeTeamPreset(item);
    if (!p || seen.has(p.id)) continue;
    seen.add(p.id);
    out.push(p);
  }
  return out;
}

/** Defensively decode a `TeamRun` (either direct or wrapped as `{ run }`). */
export function decodeTeamRun(raw: unknown): TeamRun | null {
  let r = obj(raw);
  if (r && obj(r.run) && !str(r.id)) r = obj(r.run);
  if (!r) return null;
  const id = str(r.id, 120).trim();
  if (!id) return null;

  const statusRaw = str(r.status, 32).trim().toLowerCase();
  const status: TeamRunStatus = VALID_STATUSES.has(statusRaw) ? (statusRaw as TeamRunStatus) : "failed";

  const stageRaw = str(r.stage, 32).trim().toLowerCase();
  const stage: TeamRunStage = VALID_STAGES.has(stageRaw)
    ? (stageRaw as TeamRunStage)
    : status === "running"
      ? "planning"
      : status;

  const lead = decodeTeamSeat(r.lead) ?? { harness: "" };
  const workers: TeamRoleSeat[] = [];
  if (Array.isArray(r.workers)) {
    for (const item of r.workers.slice(0, TEAM_MAX_WORKERS)) {
      const seat = decodeTeamSeat(item);
      if (seat) workers.push(seat);
    }
  }
  const reviewer = r.reviewer ? decodeTeamSeat(r.reviewer) : null;

  return {
    id,
    sessionId: str(r.sessionId ?? r.session_id, 200).trim(),
    status,
    stage,
    round: clampRoundCount(r.round, 1),
    maxRounds: clampRounds(r.maxRounds ?? r.max_rounds, 2),
    task: str(r.task, 10_000),
    presetId: str(r.presetId ?? r.preset_id, 120).trim(),
    lead,
    workers,
    reviewer,
    summary: str(r.summary, 20_000),
    error: str(r.error, 4_000),
    startedAt: finiteNum(r.startedAt ?? r.started_at),
    finishedAt: finiteNum(r.finishedAt ?? r.finished_at),
  };
}

/** Defensively decode `GET /build/app/sessions/{sid}/team`. */
export function decodeTeamStatus(raw: unknown): TeamStatus {
  const r = obj(raw);
  if (!r) return { active: false, run: null };
  const run = r.run ? decodeTeamRun(r.run) : null;
  const active = r.active === true || run?.status === "running";
  return { active, run };
}

/** Human-readable label for a team run stage. */
export function teamStageLabel(stage: TeamRunStage | string): string {
  switch (stage) {
    case "planning":
      return "Planning";
    case "working":
      return "Working";
    case "reviewing":
      return "Reviewing";
    case "summarizing":
      return "Summarizing";
    case "done":
      return "Done";
    case "stopped":
      return "Stopped";
    case "failed":
      return "Failed";
    default:
      return "Working";
  }
}

/** Pipeline step index (0..3) for progress rendering; 4 when done, -1 when stopped/failed. */
export function teamStageIndex(stage: TeamRunStage): number {
  const idx = TEAM_PIPELINE_STAGES.indexOf(stage);
  if (idx >= 0) return idx;
  return stage === "done" ? TEAM_PIPELINE_STAGES.length : -1;
}

/** Strip empty optional fields before sending a seat over the wire. */
export function serializeSeat(seat: TeamRoleSeat): TeamRoleSeat {
  const harness = seat.harness.trim();
  const name = seat.name?.trim() ?? "";
  const model = seat.model?.trim() ?? "";
  const effort = seat.effort?.trim() ?? "";
  const mode = seat.mode?.trim() ?? "";
  const taskHint = seat.taskHint?.trim() ?? "";
  return {
    harness,
    ...(name ? { name } : {}),
    ...(model ? { model } : {}),
    ...(effort ? { effort } : {}),
    ...(mode ? { mode } : {}),
    ...(taskHint ? { taskHint } : {}),
  };
}

/** Generate a clean URL-safe custom preset id that never collides with built-ins. */
export function slugifyPresetId(name: string, existing: readonly TeamPreset[] = []): string {
  const base =
    name
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 48) || "custom-team";
  const builtins = new Set(existing.filter((p) => p.builtin).map((p) => p.id));
  if (!builtins.has(base)) return base;
  let n = 2;
  while (builtins.has(`${base}-${n}`)) n += 1;
  return `${base}-${n}`;
}

function seatAvailabilityError(toolId: string, tools?: readonly CodingTool[] | null): string | null {
  if (!tools || tools.length === 0) return null;
  const found = tools.find((t) => t.id === toolId);
  if (!found) return `${toolLabel(toolId)} is not installed on this PC.`;
  return toolUnavailable(found);
}

/** Validate a team roster before saving a preset. Returns null when valid. */
export function validateTeamPresetSave(draft: {
  name: string;
  lead: TeamRoleSeat;
  workers: readonly TeamRoleSeat[];
  reviewer: TeamRoleSeat | null;
  maxRounds: number;
}): string | null {
  if (!draft.name.trim()) return "Give this preset a name first.";
  if (!draft.lead.harness.trim()) return "Choose a coding tool for the Lead role.";
  if (draft.workers.length < TEAM_MIN_WORKERS || draft.workers.length > TEAM_MAX_WORKERS) {
    return `Add between ${TEAM_MIN_WORKERS} and ${TEAM_MAX_WORKERS} workers.`;
  }
  for (let i = 0; i < draft.workers.length; i += 1) {
    if (!draft.workers[i].harness.trim()) {
      return `Choose a coding tool for Worker ${i + 1}.`;
    }
  }
  if (draft.reviewer && !draft.reviewer.harness.trim()) {
    return "Choose a coding tool for the Reviewer role.";
  }
  if (
    !Number.isInteger(draft.maxRounds) ||
    draft.maxRounds < TEAM_MIN_ROUNDS ||
    draft.maxRounds > TEAM_MAX_ROUNDS
  ) {
    return `Max review rounds must be between ${TEAM_MIN_ROUNDS} and ${TEAM_MAX_ROUNDS}.`;
  }
  return null;
}

/** Validate a team run before calling `POST /build/app/sessions/{sid}/team/start`. */
export function validateTeamStart(
  draft: {
    task: string;
    folder?: string | null;
    lead: TeamRoleSeat;
    workers: readonly TeamRoleSeat[];
    reviewer: TeamRoleSeat | null;
    maxRounds: number;
  },
  tools?: readonly CodingTool[] | null,
): string | null {
  if (draft.folder !== undefined && !String(draft.folder || "").trim()) {
    return "Open a session with a folder before starting a team.";
  }
  if (!draft.task.trim()) return "Describe the task for the team first.";
  if (!draft.lead.harness.trim()) return "Choose a coding tool for the Lead role.";
  const leadErr = seatAvailabilityError(draft.lead.harness.trim(), tools);
  if (leadErr) return leadErr;

  if (draft.workers.length < TEAM_MIN_WORKERS || draft.workers.length > TEAM_MAX_WORKERS) {
    return `Add between ${TEAM_MIN_WORKERS} and ${TEAM_MAX_WORKERS} workers.`;
  }
  for (let i = 0; i < draft.workers.length; i += 1) {
    const wId = draft.workers[i].harness.trim();
    if (!wId) return `Choose a coding tool for Worker ${i + 1}.`;
    const wErr = seatAvailabilityError(wId, tools);
    if (wErr) return wErr;
  }
  if (draft.reviewer) {
    const rId = draft.reviewer.harness.trim();
    if (!rId) return "Choose a coding tool for the Reviewer role.";
    const rErr = seatAvailabilityError(rId, tools);
    if (rErr) return rErr;
  }
  if (
    !Number.isInteger(draft.maxRounds) ||
    draft.maxRounds < TEAM_MIN_ROUNDS ||
    draft.maxRounds > TEAM_MAX_ROUNDS
  ) {
    return `Max review rounds must be between ${TEAM_MIN_ROUNDS} and ${TEAM_MAX_ROUNDS}.`;
  }
  return null;
}

/** Pick the lowest unused `worker-N` seat name not already present. */
export function nextUniqueWorkerName(
  existing: readonly Pick<TeamRoleSeat, "name">[],
  reserved: readonly string[] = ["lead", "reviewer"],
): string {
  const used = new Set<string>(reserved.map((r) => r.trim().toLowerCase()).filter(Boolean));
  for (const seat of existing) {
    const clean = seat.name?.trim().toLowerCase();
    if (clean) used.add(clean);
  }
  let n = 1;
  while (used.has(`worker-${n}`)) n += 1;
  return `worker-${n}`;
}

/** Serialize Lead, Workers, and optional Reviewer with safe fallback names/modes
 *  and guaranteed unique seat names across the roster. */
export function serializeTeamRoster(roster: {
  lead: TeamRoleSeat;
  workers: readonly TeamRoleSeat[];
  reviewer: TeamRoleSeat | null;
}): { lead: TeamRoleSeat; workers: TeamRoleSeat[]; reviewer: TeamRoleSeat | null } {
  const lead = serializeSeat({
    ...roster.lead,
    name: roster.lead.name?.trim() || "lead",
    mode: roster.lead.mode?.trim() || "plan",
  });
  const reviewer = roster.reviewer
    ? serializeSeat({
        ...roster.reviewer,
        name: roster.reviewer.name?.trim() || "reviewer",
        mode: roster.reviewer.mode?.trim() || "plan",
      })
    : null;
  const used = new Set<string>();
  if (lead.name) used.add(lead.name.toLowerCase());
  if (reviewer?.name) used.add(reviewer.name.toLowerCase());

  const workers = roster.workers.map((w) => {
    let name = w.name?.trim() || "";
    if (!name || used.has(name.toLowerCase())) {
      let n = 1;
      while (used.has(`worker-${n}`)) n += 1;
      name = `worker-${n}`;
    }
    used.add(name.toLowerCase());
    return serializeSeat({
      ...w,
      name,
      mode: w.mode?.trim() || "own",
    });
  });

  return { lead, workers, reviewer };
}

export function teamPresetsPath(folder?: string | null): string {
  const clean = typeof folder === "string" ? folder.trim() : "";
  return clean ? `/build/app/team-presets?folder=${encodeURIComponent(clean)}` : "/build/app/team-presets";
}

export function teamPresetItemPath(presetId: string, folder?: string | null): string {
  const base = `/build/app/team-presets/${encodeURIComponent(presetId)}`;
  const clean = typeof folder === "string" ? folder.trim() : "";
  return clean ? `${base}?folder=${encodeURIComponent(clean)}` : base;
}

export function teamStatusPath(sessionId: string): string {
  return `/build/app/sessions/${encodeURIComponent(sessionId)}/team`;
}

export function teamStartPath(sessionId: string): string {
  return `/build/app/sessions/${encodeURIComponent(sessionId)}/team/start`;
}

export function teamStopPath(sessionId: string): string {
  return `/build/app/sessions/${encodeURIComponent(sessionId)}/team/stop`;
}
