"use client";

/**
 * MultiHarnessTeamModal (v1.800.0) — quiet, on-demand modal for configuring
 * and running a multi-tool team (Lead -> Worker(s) -> optional Reviewer)
 * inside Build › Code.
 *
 * Built on shared <Modal> (portal to document.body, Escape + backdrop dismiss,
 * focus trap & restore, body scroll lock, dark & light Mark theme safe).
 * Opens ONLY when the user explicitly clicks "Multi-tool team…" (or the live
 * "Team: <stage>" header pill while a team run is active).
 */

import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import {
  BookmarkPlus,
  Check,
  Hexagon,
  Loader2,
  Play,
  Plus,
  RefreshCw,
  Square,
  Trash2,
  Users,
  X,
} from "lucide-react";
import { ApiError, del, get, post, put } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import { Modal } from "@/components/Modal";
import { ToolMark } from "@/components/buildCode/ToolMark";
import {
  effortsFor,
  folderName,
  modelGroups,
  toolLabel,
  toolUnavailable,
  type CodingTool,
} from "@/lib/buildApp";
import {
  DEFAULT_TEAM_PRESET,
  TEAM_MAX_ROUNDS,
  TEAM_MAX_WORKERS,
  TEAM_MIN_ROUNDS,
  TEAM_MIN_WORKERS,
  TEAM_PIPELINE_STAGES,
  TEAM_POLL_MS,
  decodeTeamPreset,
  decodeTeamPresets,
  decodeTeamRun,
  decodeTeamStatus,
  nextUniqueWorkerName,
  serializeTeamRoster,
  slugifyPresetId,
  teamPresetItemPath,
  teamPresetsPath,
  teamStageIndex,
  teamStageLabel,
  teamStartPath,
  teamStatusPath,
  teamStopPath,
  validateTeamPresetSave,
  validateTeamStart,
  type TeamPreset,
  type TeamRoleSeat,
  type TeamRun,
} from "@/lib/buildMultiTeam";

interface WorkerDraft extends TeamRoleSeat {
  _key: string;
}

const QUIET_BTN =
  "inline-flex h-8 items-center gap-1.5 rounded-lg px-3 text-[13px] text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50";
const MAIN_BTN =
  "inline-flex h-8 items-center gap-1.5 rounded-lg border border-accent/30 bg-accent/[0.1] px-3 text-[13px] font-medium text-accent-soft transition-colors hover:bg-accent/[0.16] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50";
const DANGER_BTN =
  "inline-flex h-8 items-center gap-1.5 rounded-lg border border-tone-danger/35 bg-tone-danger/10 px-3 text-[13px] font-medium text-tone-danger transition-colors hover:bg-tone-danger/20 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-tone-danger/60 disabled:cursor-not-allowed disabled:opacity-50";
const SUBTLE_BTN =
  "inline-flex h-7 items-center gap-1.5 rounded-lg border border-white/[0.08] bg-white/[0.03] px-2.5 text-[12px] text-zinc-300 transition-colors hover:bg-white/[0.07] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50";
const INPUT =
  "w-full rounded-lg border border-white/[0.1] bg-ink-900 px-2.5 py-1.5 text-[12.5px] text-zinc-100 placeholder:text-zinc-500 focus-visible:border-accent/50 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/40 disabled:opacity-50";

let workerKeySeq = 0;
function nextWorkerKey(): string {
  workerKeySeq += 1;
  return `w-${workerKeySeq}`;
}

function toWorkerDrafts(list: readonly TeamRoleSeat[]): WorkerDraft[] {
  const source = list.length > 0 ? list.slice(0, TEAM_MAX_WORKERS) : DEFAULT_TEAM_PRESET.workers;
  return source.map((w, i) => ({
    _key: nextWorkerKey(),
    name: w.name || `worker-${i + 1}`,
    harness: w.harness,
    model: w.model ?? "",
    effort: w.effort ?? "",
    mode: w.mode ?? "own",
    taskHint: w.taskHint ?? "",
  }));
}

function errorWords(e: unknown, fallback: string): string {
  if (e instanceof ApiError && e.message) return e.message;
  if (e instanceof Error && e.message) return e.message;
  return fallback;
}

function defaultAvailableToolId(tools: readonly CodingTool[], preferred: string): string {
  if (tools.length === 0) return preferred;
  const match = tools.find((t) => t.id === preferred && !toolUnavailable(t));
  if (match) return match.id;
  const firstAvailable = tools.find((t) => !toolUnavailable(t));
  return firstAvailable ? firstAvailable.id : preferred;
}

/** Compact tool-logo selector + optional model & effort dropdowns for one seat. */
function SeatPicker({
  roleKey,
  seat,
  tools,
  disabled,
  onChange,
}: {
  roleKey: string;
  seat: TeamRoleSeat;
  tools: readonly CodingTool[];
  disabled: boolean;
  onChange: (next: TeamRoleSeat) => void;
}) {
  const displayTools = useMemo(() => {
    const hasSelected = !seat.harness || tools.some((t) => t.id === seat.harness);
    if (hasSelected) return tools;
    const missing: CodingTool = {
      id: seat.harness,
      label: toolLabel(seat.harness),
      installed: false,
      ownSignIn: false,
      signedIn: null,
      version: "",
      modes: [],
      hiddenModes: [],
      models: [],
      efforts: [],
      accounts: [],
      commands: [],
    };
    return [...tools, missing];
  }, [tools, seat.harness]);

  const selectedTool = useMemo(
    () => displayTools.find((t) => t.id === seat.harness) ?? null,
    [displayTools, seat.harness],
  );
  const selectedUnavailable = selectedTool ? toolUnavailable(selectedTool) : null;
  const models = selectedTool?.models ?? [];
  const groups = useMemo(() => modelGroups(models), [models]);
  const efforts = useMemo(() => effortsFor(selectedTool, seat.model ?? ""), [selectedTool, seat.model]);
  const hasCustomModel = Boolean(seat.model && !models.some((m) => m.id === seat.model));
  const hasCustomEffort = Boolean(seat.effort && !efforts.includes(seat.effort));

  function pickTool(toolId: string) {
    if (toolId === seat.harness) return;
    onChange({
      ...seat,
      harness: toolId,
      model: "",
      effort: "",
    });
  }

  function pickModel(nextModel: string) {
    const nextEfforts = effortsFor(selectedTool, nextModel);
    const keepEffort = seat.effort && nextEfforts.includes(seat.effort) ? seat.effort : "";
    onChange({
      ...seat,
      model: nextModel,
      effort: keepEffort,
    });
  }

  return (
    <div className="space-y-2.5">
      <div
        role="group"
        aria-label={`Coding tool for ${roleKey}`}
        className="flex flex-wrap items-center gap-1.5"
      >
        {displayTools.map((t) => {
          const selected = t.id === seat.harness;
          const reason = toolUnavailable(t);
          const isUnavailable = Boolean(reason);
          return (
            <button
              key={t.id}
              type="button"
              data-testid={`multi-team-${roleKey}-tool-${t.id}`}
              aria-pressed={selected}
              disabled={disabled || isUnavailable}
              title={reason ?? `Use ${t.label}`}
              onClick={() => pickTool(t.id)}
              className={`inline-flex h-7 items-center gap-1.5 rounded-lg border px-2.5 text-[12px] transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
                selected
                  ? isUnavailable
                    ? "border-tone-warn/40 bg-tone-warn/10 text-tone-warn opacity-80"
                    : "border-accent/45 bg-accent/[0.12] font-medium text-zinc-100"
                  : isUnavailable
                    ? "cursor-not-allowed border-white/[0.06] bg-ink-900/40 text-zinc-500 opacity-45"
                    : "border-white/[0.08] bg-ink-900/60 text-zinc-300 hover:border-white/[0.16] hover:bg-white/[0.05] hover:text-zinc-100"
              }`}
            >
              <ToolMark id={t.id} size={13} className="shrink-0" />
              <span>{t.label}</span>
            </button>
          );
        })}
      </div>

      {selectedUnavailable ? (
        <p data-testid={`multi-team-${roleKey}-unavailable`} className="text-[11.5px] text-tone-warn">
          {selectedUnavailable} Pick another installed coding tool above.
        </p>
      ) : null}

      <div className="grid gap-2 sm:grid-cols-2">
        <label className="block space-y-1">
          <span className="text-[11px] text-zinc-500">Model</span>
          <select
            data-testid={`multi-team-${roleKey}-model`}
            value={seat.model ?? ""}
            disabled={disabled || (models.length === 0 && !hasCustomModel)}
            onChange={(e) => pickModel(e.target.value)}
            className={INPUT}
          >
            <option value="">
              {selectedTool?.defaultName ? `Default (${selectedTool.defaultName})` : "Tool default"}
            </option>
            {groups.map((g) =>
              g.group ? (
                <optgroup key={g.group} label={g.group}>
                  {g.models.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.label}
                    </option>
                  ))}
                </optgroup>
              ) : (
                g.models.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.label}
                  </option>
                ))
              ),
            )}
            {hasCustomModel ? <option value={seat.model}>{seat.model}</option> : null}
          </select>
        </label>

        <label className="block space-y-1">
          <span className="text-[11px] text-zinc-500">Effort</span>
          <select
            data-testid={`multi-team-${roleKey}-effort`}
            value={seat.effort ?? ""}
            disabled={disabled || (efforts.length === 0 && !hasCustomEffort)}
            onChange={(e) => onChange({ ...seat, effort: e.target.value })}
            className={INPUT}
          >
            <option value="">{efforts.length === 0 ? "Not set" : "Default effort"}</option>
            {efforts.map((level) => (
              <option key={level} value={level}>
                {level}
              </option>
            ))}
            {hasCustomEffort ? <option value={seat.effort}>{seat.effort}</option> : null}
          </select>
        </label>
      </div>
    </div>
  );
}

export interface MultiHarnessTeamModalProps {
  open: boolean;
  sessionId: string;
  folder?: string | null;
  tools: readonly CodingTool[];
  /** Optional run owned by the parent (`SessionPane`) for unified live polling. */
  activeRun?: TeamRun | null;
  /** True when the parent already polls `/team` while a run is running. */
  managedPolling?: boolean;
  onClose: () => void;
  /** Called whenever the run state updates from fetch, start, or stop. */
  onRunChange?: (run: TeamRun | null) => void;
  /** Called immediately after `POST .../team/start` succeeds. */
  onStarted?: (run: TeamRun) => void;
  /** Called when the user clicks "View Hive" to jump to the Swarm tab. */
  onViewHive?: () => void;
}

export function MultiHarnessTeamModal({
  open,
  sessionId,
  folder = null,
  tools,
  activeRun = null,
  managedPolling = false,
  onClose,
  onRunChange,
  onStarted,
  onViewHive,
}: MultiHarnessTeamModalProps) {
  const [loading, setLoading] = useState(false);
  const [presets, setPresets] = useState<TeamPreset[]>([]);
  const [selectedPresetId, setSelectedPresetId] = useState<string>("");
  const [lead, setLead] = useState<TeamRoleSeat>(() => ({ ...DEFAULT_TEAM_PRESET.lead }));
  const [workers, setWorkers] = useState<WorkerDraft[]>(() => toWorkerDrafts(DEFAULT_TEAM_PRESET.workers));
  const [reviewer, setReviewer] = useState<TeamRoleSeat | null>(() =>
    DEFAULT_TEAM_PRESET.reviewer ? { ...DEFAULT_TEAM_PRESET.reviewer } : null,
  );
  const [maxRounds, setMaxRounds] = useState<number>(DEFAULT_TEAM_PRESET.maxRounds);
  const [task, setTask] = useState("");
  const [localRun, setLocalRun] = useState<TeamRun | null>(activeRun);

  const [saveOpen, setSaveOpen] = useState(false);
  const [saveName, setSaveName] = useState("");
  const [saveForFolder, setSaveForFolder] = useState(false);
  const [savingPreset, setSavingPreset] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [status, setStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [statusUnavailable, setStatusUnavailable] = useState(false);
  const taskInputId = useId();

  const loadSeqRef = useRef(0);
  const pollSeqRef = useRef(0);
  const actingRef = useRef(false);
  const mountedRef = useRef(true);
  const actGenRef = useRef(0);
  const openContext = `${open ? "1" : "0"}\0${sessionId}\0${folder}`;
  const prevOpenContextRef = useRef(openContext);
  const sessionIdRef = useRef(sessionId);
  sessionIdRef.current = sessionId;
  const epoch = useDaemonEpoch();
  const prevEpochRef = useRef(epoch);
  const openRef = useRef(open);
  openRef.current = open;
  const onRunChangeRef = useRef(onRunChange);
  onRunChangeRef.current = onRunChange;
  const onStartedRef = useRef(onStarted);
  onStartedRef.current = onStarted;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      loadSeqRef.current += 1;
      pollSeqRef.current += 1;
      actGenRef.current += 1;
      actingRef.current = false;
    };
  }, []);

  // Sync controlled run prop when provided by SessionPane.
  useEffect(() => {
    setLocalRun(activeRun);
  }, [activeRun]);

  const applyPreset = useCallback((p: TeamPreset) => {
    setSelectedPresetId(p.id);
    setLead({
      name: p.lead.name || "lead",
      harness: p.lead.harness,
      model: p.lead.model ?? "",
      effort: p.lead.effort ?? "",
      mode: p.lead.mode ?? "plan",
    });
    setWorkers(toWorkerDrafts(p.workers));
    setReviewer(
      p.reviewer
        ? {
            name: p.reviewer.name || "reviewer",
            harness: p.reviewer.harness,
            model: p.reviewer.model ?? "",
            effort: p.reviewer.effort ?? "",
            mode: p.reviewer.mode ?? "plan",
          }
        : null,
    );
    setMaxRounds(p.maxRounds);
    setError(null);
  }, []);

  const loadInitial = useCallback(async () => {
    const seq = ++loadSeqRef.current;
    pollSeqRef.current += 1;
    setLoading(true);
    setLoadError(null);
    setStatusUnavailable(false);
    setError(null);
    setStatus(null);
    try {
      const [presetsRes, statusRes] = await Promise.allSettled([
        get<unknown>(teamPresetsPath(folder)),
        get<unknown>(teamStatusPath(sessionId)),
      ]);
      if (!mountedRef.current || seq !== loadSeqRef.current || !openRef.current) return;

      const presetsFailed = presetsRes.status === "rejected";
      const statusFailed = statusRes.status === "rejected";

      if (!presetsFailed) {
        const decodedPresets = decodeTeamPresets(presetsRes.value);
        const list = decodedPresets.length > 0 ? decodedPresets : [DEFAULT_TEAM_PRESET];
        setPresets(list);
        const picked = list[0];
        if (picked) applyPreset(picked);
      } else {
        setPresets([DEFAULT_TEAM_PRESET]);
        applyPreset(DEFAULT_TEAM_PRESET);
      }

      if (!statusFailed) {
        const st = decodeTeamStatus(statusRes.value);
        setLocalRun(st.run);
        onRunChangeRef.current?.(st.run);
        setStatusUnavailable(false);
      } else {
        setStatusUnavailable(true);
      }

      if (statusFailed && presetsFailed) {
        setLoadError(
          errorWords(statusRes.reason, "Team status and presets could not be loaded."),
        );
      } else if (statusFailed) {
        setLoadError(
          errorWords(statusRes.reason, "Could not check whether a team is already running."),
        );
      } else if (presetsFailed) {
        setLoadError(
          errorWords(presetsRes.reason, "Saved team presets could not be loaded."),
        );
      }
    } finally {
      if (mountedRef.current && seq === loadSeqRef.current && openRef.current) setLoading(false);
    }
  }, [folder, sessionId, applyPreset]);

  useEffect(() => {
    pollSeqRef.current += 1;
    if (prevOpenContextRef.current !== openContext) {
      prevOpenContextRef.current = openContext;
      actGenRef.current += 1;
      actingRef.current = false;
      setSavingPreset(false);
      setDeletingId(null);
      setStarting(false);
      setStopping(false);
    }
    if (!open) {
      loadSeqRef.current += 1;
      setLoading(false);
      setLoadError(null);
      setStatusUnavailable(false);
      setSaveOpen(false);
      return;
    }
    setSaveOpen(false);
    setSaveName("");
    setSaveForFolder(false);
    void loadInitial();
  }, [open, openContext, loadInitial]);

  useEffect(() => {
    if (epoch === prevEpochRef.current) return;
    prevEpochRef.current = epoch;
    if (open && loadError && !loading) {
      void loadInitial();
    }
  }, [epoch, open, loadError, loading, loadInitial]);

  // Standalone modal polling when not managed by SessionPane.
  const run = localRun;
  const isRunning = run?.status === "running";
  const pollRun = useCallback(() => {
    if (!open || !isRunning || managedPolling) return;
    const reqSessionId = sessionId;
    const seq = ++pollSeqRef.current;
    get<unknown>(teamStatusPath(reqSessionId))
      .then((raw) => {
        if (!mountedRef.current || !openRef.current || seq !== pollSeqRef.current || sessionIdRef.current !== reqSessionId) return;
        const st = decodeTeamStatus(raw);
        setLocalRun(st.run);
        onRunChangeRef.current?.(st.run);
      })
      .catch(() => {
        /* keep previous state */
      });
  }, [open, isRunning, managedPolling, sessionId]);
  useVisibleInterval(pollRun, TEAM_POLL_MS, open && isRunning && !managedPolling);

  const busy = starting || stopping || savingPreset || deletingId !== null;
  if (!open) return null;

  function addWorker() {
    if (workers.length >= TEAM_MAX_WORKERS) return;
    setError(null);
    const defaultHarness = defaultAvailableToolId(tools, "pi");
    setWorkers((cur) => {
      if (cur.length >= TEAM_MAX_WORKERS) return cur;
      const reserved = [lead.name || "lead", reviewer?.name || "reviewer"];
      return [
        ...cur,
        {
          _key: nextWorkerKey(),
          name: nextUniqueWorkerName(cur, reserved),
          harness: defaultHarness,
          model: "",
          effort: "",
          mode: "own",
          taskHint: "",
        },
      ];
    });
  }

  function updateWorker(key: string, patch: Partial<WorkerDraft>) {
    setError(null);
    setWorkers((cur) => cur.map((w) => (w._key === key ? { ...w, ...patch } : w)));
  }

  function removeWorker(key: string) {
    if (workers.length <= TEAM_MIN_WORKERS) return;
    setError(null);
    setWorkers((cur) => cur.filter((w) => w._key !== key));
  }

  function toggleReviewer(enabled: boolean) {
    setError(null);
    if (!enabled) {
      setReviewer(null);
      return;
    }
    setReviewer({
      name: "reviewer",
      harness: defaultAvailableToolId(tools, "antigravity"),
      model: "",
      effort: "",
      mode: "plan",
    });
  }

  async function handleSavePreset() {
    if (actingRef.current || busy) return;
    setError(null);
    setStatus(null);
    const validation = validateTeamPresetSave({
      name: saveName,
      lead,
      workers,
      reviewer,
      maxRounds,
    });
    if (validation) {
      setError(validation);
      return;
    }
    const trimmedName = saveName.trim();
    const presetId = slugifyPresetId(saveName, presets);
    const roster = serializeTeamRoster({ lead, workers, reviewer });
    actingRef.current = true;
    const mine = actGenRef.current;
    setSavingPreset(true);
    try {
      const raw = await put<unknown>(teamPresetItemPath(presetId, folder), {
        name: trimmedName,
        ...(saveForFolder && folder ? { folder } : {}),
        ...roster,
        maxRounds,
      });
      if (!mountedRef.current || !openRef.current || actGenRef.current !== mine) return;
      const updated = decodeTeamPresets(raw);
      const saved =
        raw && typeof raw === "object" && "preset" in raw
          ? decodeTeamPreset((raw as { preset?: unknown }).preset)
          : null;
      if (updated.length > 0) {
        setPresets(updated);
      } else if (saved) {
        setPresets((cur) => [...cur.filter((p) => p.id !== saved.id), saved]);
      }
      setSelectedPresetId(saved?.id || presetId);
      setSaveOpen(false);
      setSaveName("");
      setStatus(`Saved preset "${trimmedName}".`);
    } catch (e) {
      if (!mountedRef.current || !openRef.current || actGenRef.current !== mine) return;
      setError(errorWords(e, "Preset could not be saved."));
    } finally {
      if (actGenRef.current === mine) {
        actingRef.current = false;
        if (mountedRef.current) setSavingPreset(false);
      }
    }
  }

  async function handleDeletePreset(preset: TeamPreset) {
    if (actingRef.current || busy || preset.builtin) return;
    setError(null);
    setStatus(null);
    actingRef.current = true;
    const mine = actGenRef.current;
    setDeletingId(preset.id);
    try {
      const raw = await del<unknown>(teamPresetItemPath(preset.id, folder));
      if (!mountedRef.current || !openRef.current || actGenRef.current !== mine) return;
      const updated = decodeTeamPresets(raw);
      const nextList = updated.length > 0 ? updated : presets.filter((p) => p.id !== preset.id);
      setPresets(nextList);
      if (selectedPresetId === preset.id && nextList[0]) {
        applyPreset(nextList[0]);
      }
      setStatus(`Deleted preset "${preset.name}".`);
    } catch (e) {
      if (!mountedRef.current || !openRef.current || actGenRef.current !== mine) return;
      setError(errorWords(e, "Preset could not be deleted."));
    } finally {
      if (actGenRef.current === mine) {
        actingRef.current = false;
        if (mountedRef.current) setDeletingId(null);
      }
    }
  }

  async function handleStart() {
    if (actingRef.current || busy || isRunning || statusUnavailable) return;
    setError(null);
    setStatus(null);
    const validation = validateTeamStart(
      { task, folder, lead, workers, reviewer, maxRounds },
      tools,
    );
    if (validation) {
      setError(validation);
      return;
    }

    const reqSessionId = sessionId;
    const roster = serializeTeamRoster({ lead, workers, reviewer });
    actingRef.current = true;
    const mine = actGenRef.current;
    pollSeqRef.current += 1;
    setStarting(true);
    try {
      const raw = await post<unknown>(teamStartPath(reqSessionId), {
        task: task.trim(),
        ...roster,
        maxRounds,
        ...(selectedPresetId ? { presetId: selectedPresetId } : {}),
      });
      if (!mountedRef.current || !openRef.current || actGenRef.current !== mine || sessionIdRef.current !== reqSessionId) {
        return;
      }
      const started = decodeTeamRun(raw);
      if (!started) {
        setError("Team started with an unreadable status.");
        return;
      }
      setLocalRun(started);
      onRunChangeRef.current?.(started);
      onStartedRef.current?.(started);
    } catch (e) {
      if (mountedRef.current && openRef.current && actGenRef.current === mine && sessionIdRef.current === reqSessionId) {
        setError(errorWords(e, "Team could not be started."));
      }
    } finally {
      if (actGenRef.current === mine) {
        actingRef.current = false;
        if (mountedRef.current) setStarting(false);
      }
    }
  }

  async function handleStop() {
    if (actingRef.current || busy || !isRunning) return;
    const reqSessionId = sessionId;
    setError(null);
    setStatus(null);
    actingRef.current = true;
    const mine = actGenRef.current;
    pollSeqRef.current += 1;
    setStopping(true);
    try {
      const raw = await post<unknown>(teamStopPath(reqSessionId), {});
      if (!mountedRef.current || !openRef.current || actGenRef.current !== mine || sessionIdRef.current !== reqSessionId) {
        return;
      }
      const stopped = decodeTeamRun(raw);
      setLocalRun(stopped);
      onRunChangeRef.current?.(stopped);
      setStatus("Team stopped.");
    } catch (e) {
      if (mountedRef.current && openRef.current && actGenRef.current === mine && sessionIdRef.current === reqSessionId) {
        setError(errorWords(e, "Stop did not reach the team."));
      }
    } finally {
      if (actGenRef.current === mine) {
        actingRef.current = false;
        if (mountedRef.current) setStopping(false);
      }
    }
  }

  const stageIdx = run ? teamStageIndex(run.stage) : -1;
  const visibleStages =
    run && !run.reviewer
      ? TEAM_PIPELINE_STAGES.filter((s) => s !== "reviewing")
      : TEAM_PIPELINE_STAGES;

  return (
    <Modal
      label="Multi-tool team"
      onClose={onClose}
      busy={busy}
      className="w-full max-w-3xl"
      testId="multi-team-modal"
    >
      {/* Header */}
      <div className="flex shrink-0 items-center justify-between gap-3 border-b border-white/[0.08] px-5 py-4">
        <div className="flex min-w-0 items-center gap-2.5">
          <span className="grid h-8 w-8 shrink-0 place-items-center rounded-xl border border-accent/25 bg-accent/[0.08] text-accent-soft">
            <Users size={16} aria-hidden="true" />
          </span>
          <div className="min-w-0">
            <h2 className="text-[15px] font-medium text-zinc-100">Multi-tool team</h2>
            <p className="truncate text-[12px] text-zinc-500">
              {folder
                ? `Coordinate Lead, Workers, and Reviewer in ${folderName(folder)}`
                : "Coordinate Lead, Workers, and Reviewer across your coding tools"}
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          disabled={busy}
          aria-label="Close"
          data-testid="multi-team-close"
          className="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-50"
        >
          <X size={15} />
        </button>
      </div>

      {/* Body */}
      <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-5 py-4">
        {loading ? (
          <div
            data-testid="multi-team-loading"
            className="flex items-center gap-2 py-10 text-[13px] text-zinc-400"
          >
            <Loader2 size={15} className="animate-spin" aria-hidden="true" />
            Reading team presets…
          </div>
        ) : (
          <>
            {loadError ? (
              <div
                role="alert"
                data-testid="multi-team-load-error"
                className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-tone-warn/30 bg-tone-warn/10 px-3.5 py-2.5 text-[12.5px] text-tone-warn"
              >
                <span>{loadError}</span>
                <button
                  type="button"
                  data-testid="multi-team-retry"
                  disabled={busy || loading}
                  onClick={() => void loadInitial()}
                  className={QUIET_BTN}
                >
                  <RefreshCw size={12} aria-hidden="true" /> Retry
                </button>
              </div>
            ) : null}
            {isRunning && run ? (
          /* Active live run view */
          <section
            data-testid="multi-team-active-run"
            className="space-y-4 rounded-xl border border-accent/25 bg-ink-900/60 p-4"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Loader2 size={15} className="animate-spin text-accent-soft" aria-hidden="true" />
                <span className="text-[14px] font-medium text-zinc-100">
                  {teamStageLabel(run.stage)}
                </span>
                <span
                  data-testid="multi-team-round-badge"
                  className="rounded-full border border-white/[0.1] bg-white/[0.04] px-2 py-0.5 text-[11px] text-zinc-300"
                >
                  Round {run.round} of {run.maxRounds}
                </span>
              </div>
              <div className="flex items-center gap-2">
                {onViewHive ? (
                  <button
                    type="button"
                    data-testid="multi-team-view-hive"
                    onClick={onViewHive}
                    className={MAIN_BTN}
                  >
                    <Hexagon size={13} aria-hidden="true" /> View Hive
                  </button>
                ) : null}
                <button
                  type="button"
                  data-testid="multi-team-stop"
                  disabled={busy}
                  onClick={() => void handleStop()}
                  className={DANGER_BTN}
                >
                  {stopping ? (
                    <Loader2 size={13} className="animate-spin" aria-hidden="true" />
                  ) : (
                    <Square size={12} aria-hidden="true" />
                  )}
                  Stop team
                </button>
              </div>
            </div>

            {/* Stage progress bar */}
            <ol
              data-testid="multi-team-stage-steps"
              className="grid gap-2 sm:grid-cols-4"
              aria-label="Team stages"
            >
              {visibleStages.map((s) => {
                const idx = teamStageIndex(s);
                const done = stageIdx > idx;
                const current = run.stage === s;
                return (
                  <li
                    key={s}
                    data-stage={s}
                    data-state={current ? "current" : done ? "done" : "upcoming"}
                    className={`flex items-center gap-1.5 rounded-lg border px-2.5 py-2 text-[12px] ${
                      current
                        ? "border-accent/40 bg-accent/[0.1] font-medium text-accent-soft"
                        : done
                          ? "border-tone-success/25 bg-tone-success/10 text-tone-success"
                          : "border-white/[0.06] bg-ink-850/50 text-zinc-500"
                    }`}
                  >
                    {done ? (
                      <Check size={12} className="shrink-0" aria-hidden="true" />
                    ) : current ? (
                      <Loader2 size={12} className="shrink-0 animate-spin" aria-hidden="true" />
                    ) : (
                      <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-zinc-600" aria-hidden="true" />
                    )}
                    <span>{teamStageLabel(s)}</span>
                  </li>
                );
              })}
            </ol>

            {/* Task summary */}
            {run.task ? (
              <div className="rounded-lg border border-white/[0.06] bg-ink-850/60 px-3 py-2">
                <p className="text-[11px] text-zinc-500">Task</p>
                <p className="mt-0.5 whitespace-pre-wrap text-[12.5px] text-zinc-200">{run.task}</p>
              </div>
            ) : null}

            {/* Active team roster chips */}
            <div className="flex flex-wrap items-center gap-2">
              {run.lead.harness ? (
                <span className="inline-flex items-center gap-1.5 rounded-lg border border-white/[0.08] bg-ink-850/70 px-2.5 py-1 text-[12px] text-zinc-200">
                  <ToolMark id={run.lead.harness} size={13} />
                  <span className="text-zinc-500">Lead:</span>
                  <span>{toolLabel(run.lead.harness, tools)}</span>
                  {run.lead.model ? <span className="font-mono text-[11px] text-zinc-500">· {run.lead.model}</span> : null}
                </span>
              ) : null}
              {run.workers.map((w, i) => (
                <span
                  key={`run-w-${i}`}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-white/[0.08] bg-ink-850/70 px-2.5 py-1 text-[12px] text-zinc-200"
                >
                  <ToolMark id={w.harness} size={13} />
                  <span className="text-zinc-500">Worker {i + 1}:</span>
                  <span>{toolLabel(w.harness, tools)}</span>
                  {w.model ? <span className="font-mono text-[11px] text-zinc-500">· {w.model}</span> : null}
                </span>
              ))}
              {run.reviewer ? (
                <span className="inline-flex items-center gap-1.5 rounded-lg border border-white/[0.08] bg-ink-850/70 px-2.5 py-1 text-[12px] text-zinc-200">
                  <ToolMark id={run.reviewer.harness} size={13} />
                  <span className="text-zinc-500">Reviewer:</span>
                  <span>{toolLabel(run.reviewer.harness, tools)}</span>
                  {run.reviewer.model ? (
                    <span className="font-mono text-[11px] text-zinc-500">· {run.reviewer.model}</span>
                  ) : null}
                </span>
              ) : null}
            </div>
          </section>
        ) : (
          <>
            {/* Last finished / stopped / failed run outcome */}
            {run && run.status !== "running" ? (
              <section
                data-testid="multi-team-last-run"
                className={`space-y-2 rounded-xl border p-3.5 ${
                  run.status === "failed"
                    ? "border-tone-danger/30 bg-tone-danger/[0.06]"
                    : run.status === "done"
                      ? "border-tone-success/25 bg-tone-success/[0.06]"
                      : "border-white/[0.08] bg-ink-900/50"
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span
                      data-testid="multi-team-last-status"
                      className={`text-[12.5px] font-medium ${
                        run.status === "failed"
                          ? "text-tone-danger"
                          : run.status === "done"
                            ? "text-tone-success"
                            : "text-zinc-300"
                      }`}
                    >
                      Last run: {teamStageLabel(run.status)}
                    </span>
                    <span className="text-[11.5px] text-zinc-500">
                      Round {run.round} of {run.maxRounds}
                    </span>
                  </div>
                  {onViewHive ? (
                    <button
                      type="button"
                      data-testid="multi-team-view-hive"
                      onClick={onViewHive}
                      className={SUBTLE_BTN}
                    >
                      <Hexagon size={12} aria-hidden="true" /> View Hive
                    </button>
                  ) : null}
                </div>
                {run.summary ? (
                  <p
                    data-testid="multi-team-last-summary"
                    className="max-h-36 overflow-y-auto whitespace-pre-wrap text-[12.5px] text-zinc-200"
                  >
                    {run.summary}
                  </p>
                ) : null}
                {run.error ? (
                  <p
                    role="alert"
                    data-testid="multi-team-last-error"
                    className="whitespace-pre-wrap text-[12.5px] text-tone-danger"
                  >
                    {run.error}
                  </p>
                ) : null}
              </section>
            ) : null}

            {/* Preset Bar */}
            <section data-testid="multi-team-presets" className="space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-[12.5px] font-medium text-zinc-200">Presets</h3>
                <button
                  type="button"
                  data-testid="multi-team-save-preset-toggle"
                  disabled={busy}
                  onClick={() => {
                    setSaveOpen((v) => !v);
                    setError(null);
                  }}
                  className={SUBTLE_BTN}
                >
                  <BookmarkPlus size={12} aria-hidden="true" />
                  Save preset
                </button>
              </div>

              <div className="flex flex-wrap gap-2">
                {presets.map((p) => {
                  const selected = p.id === selectedPresetId;
                  const seatIds = [
                    p.lead.harness,
                    ...p.workers.map((w) => w.harness),
                    ...(p.reviewer ? [p.reviewer.harness] : []),
                  ];
                  const uniqueMarks = seatIds.filter((id, i) => id && seatIds.indexOf(id) === i);
                  return (
                    <div
                      key={p.id}
                      className={`inline-flex items-center rounded-xl border transition-colors ${
                        selected
                          ? "border-accent/45 bg-accent/[0.1]"
                          : "border-white/[0.08] bg-ink-900/50 hover:border-white/[0.16]"
                      }`}
                    >
                      <button
                        type="button"
                        data-testid={`multi-team-preset-${p.id}`}
                        aria-pressed={selected}
                        disabled={busy}
                        onClick={() => applyPreset(p)}
                        className="flex items-center gap-2 px-3 py-1.5 text-left text-[12.5px] text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 rounded-xl"
                      >
                        <span className="flex items-center gap-1" aria-hidden="true">
                          {uniqueMarks.map((mid) => (
                            <ToolMark key={mid} id={mid} size={13} />
                          ))}
                        </span>
                        <span className={selected ? "font-medium text-zinc-100" : ""}>{p.name}</span>
                        {p.folder ? (
                          <span className="rounded bg-white/[0.06] px-1.5 py-0.5 text-[10px] text-zinc-400">
                            {folderName(p.folder)}
                          </span>
                        ) : null}
                      </button>
                      {!p.builtin ? (
                        <button
                          type="button"
                          data-testid={`multi-team-preset-delete-${p.id}`}
                          aria-label={`Delete preset ${p.name}`}
                          disabled={busy}
                          onClick={() => void handleDeletePreset(p)}
                          className="mr-1 grid h-6 w-6 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-tone-danger/15 hover:text-tone-danger disabled:opacity-50"
                        >
                          {deletingId === p.id ? (
                            <Loader2 size={11} className="animate-spin" aria-hidden="true" />
                          ) : (
                            <Trash2 size={12} aria-hidden="true" />
                          )}
                        </button>
                      ) : null}
                    </div>
                  );
                })}
              </div>

              {saveOpen ? (
                <div
                  data-testid="multi-team-save-preset-form"
                  className="flex flex-wrap items-center gap-2 rounded-xl border border-white/[0.08] bg-ink-900/60 p-3"
                >
                  <input
                    type="text"
                    data-testid="multi-team-preset-name"
                    aria-label="Preset name"
                    value={saveName}
                    onChange={(e) => setSaveName(e.target.value)}
                    placeholder="Preset name, e.g. Fast Frontend Trio"
                    className={`${INPUT} min-w-[12rem] flex-1`}
                  />
                  {folder ? (
                    <label className="flex cursor-pointer items-center gap-1.5 text-[12px] text-zinc-400">
                      <input
                        type="checkbox"
                        data-testid="multi-team-preset-folder-scope"
                        checked={saveForFolder}
                        onChange={(e) => setSaveForFolder(e.target.checked)}
                      />
                      <span>This folder only</span>
                    </label>
                  ) : null}
                  <button
                    type="button"
                    data-testid="multi-team-preset-save"
                    disabled={busy}
                    onClick={() => void handleSavePreset()}
                    className={MAIN_BTN}
                  >
                    {savingPreset ? <Loader2 size={12} className="animate-spin" aria-hidden="true" /> : null}
                    Save
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => setSaveOpen(false)}
                    className={QUIET_BTN}
                  >
                    Cancel
                  </button>
                </div>
              ) : null}
            </section>

            {/* Role Roster Builder */}
            <section data-testid="multi-team-roster" className="space-y-3">
              {/* Lead */}
              <div
                data-testid="multi-team-lead-section"
                className="space-y-2.5 rounded-xl border border-white/[0.08] bg-ink-900/40 p-3.5"
              >
                <div className="flex items-baseline justify-between gap-2">
                  <h3 className="text-[13px] font-medium text-zinc-100">Lead</h3>
                  <span className="text-[11.5px] text-zinc-500">
                    Plans the task and writes the final summary
                  </span>
                </div>
                <SeatPicker
                  roleKey="lead"
                  seat={lead}
                  tools={tools}
                  disabled={busy}
                  onChange={setLead}
                />
              </div>

              {/* Workers (1-3) */}
              <div
                data-testid="multi-team-workers-section"
                className="space-y-2.5 rounded-xl border border-white/[0.08] bg-ink-900/40 p-3.5"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h3 className="text-[13px] font-medium text-zinc-100">
                      Workers ({workers.length}/{TEAM_MAX_WORKERS})
                    </h3>
                    <p className="text-[11.5px] text-zinc-500">
                      Implement changes and run targeted checks in this folder
                    </p>
                  </div>
                  <button
                    type="button"
                    data-testid="multi-team-add-worker"
                    disabled={busy || workers.length >= TEAM_MAX_WORKERS}
                    onClick={addWorker}
                    className={SUBTLE_BTN}
                  >
                    <Plus size={12} aria-hidden="true" /> Add worker
                  </button>
                </div>

                <div className="space-y-2.5">
                  {workers.map((w, idx) => (
                    <div
                      key={w._key}
                      data-testid={`multi-team-worker-${idx}`}
                      className="space-y-2.5 rounded-lg border border-white/[0.06] bg-ink-850/60 p-3"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-[12px] font-medium text-zinc-300">Worker {idx + 1}</span>
                        {workers.length > TEAM_MIN_WORKERS ? (
                          <button
                            type="button"
                            data-testid={`multi-team-worker-remove-${idx}`}
                            aria-label={`Remove Worker ${idx + 1}`}
                            disabled={busy}
                            onClick={() => removeWorker(w._key)}
                            className="grid h-6 w-6 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-tone-danger/15 hover:text-tone-danger disabled:opacity-50"
                          >
                            <Trash2 size={12} aria-hidden="true" />
                          </button>
                        ) : null}
                      </div>
                      <SeatPicker
                        roleKey={`worker-${idx}`}
                        seat={w}
                        tools={tools}
                        disabled={busy}
                        onChange={(next) => updateWorker(w._key, next)}
                      />
                      <label className="block space-y-1">
                        <span className="text-[11px] text-zinc-500">Focus note (optional)</span>
                        <input
                          type="text"
                          data-testid={`multi-team-worker-hint-${idx}`}
                          value={w.taskHint ?? ""}
                          disabled={busy}
                          onChange={(e) => updateWorker(w._key, { taskHint: e.target.value })}
                          placeholder="e.g. Implement backend routes and tests"
                          className={INPUT}
                        />
                      </label>
                    </div>
                  ))}
                </div>
              </div>

              {/* Reviewer (optional) */}
              <div
                data-testid="multi-team-reviewer-section"
                className="space-y-2.5 rounded-xl border border-white/[0.08] bg-ink-900/40 p-3.5"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <label className="flex cursor-pointer items-center gap-2 text-[13px] font-medium text-zinc-100">
                    <input
                      type="checkbox"
                      data-testid="multi-team-reviewer-toggle"
                      checked={reviewer !== null}
                      disabled={busy}
                      onChange={(e) => toggleReviewer(e.target.checked)}
                    />
                    <span>Reviewer</span>
                  </label>
                  <span className="text-[11.5px] text-zinc-500">
                    Audits changes and requests fixes before the Lead summarizes
                  </span>
                </div>

                {reviewer ? (
                  <div className="space-y-2.5 pt-1">
                    <SeatPicker
                      roleKey="reviewer"
                      seat={reviewer}
                      tools={tools}
                      disabled={busy}
                      onChange={setReviewer}
                    />
                    <label className="flex items-center justify-between gap-3 pt-1">
                      <span className="text-[12px] text-zinc-400">Max review rounds</span>
                      <select
                        data-testid="multi-team-max-rounds"
                        value={maxRounds}
                        disabled={busy}
                        onChange={(e) => setMaxRounds(Number(e.target.value))}
                        className="w-36 rounded-lg border border-white/[0.1] bg-ink-900 px-2.5 py-1.5 text-[12.5px] text-zinc-100 focus-visible:border-accent/50 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/40 disabled:opacity-50"
                      >
                        {Array.from(
                          { length: TEAM_MAX_ROUNDS - TEAM_MIN_ROUNDS + 1 },
                          (_, i) => TEAM_MIN_ROUNDS + i,
                        ).map((n) => (
                          <option key={n} value={n}>
                            {n} {n === 1 ? "round" : "rounds"}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>
                ) : null}
              </div>
            </section>

            {/* Task prompt */}
            <section className="space-y-1.5">
              <label htmlFor={taskInputId} className="block text-[12.5px] font-medium text-zinc-200">
                Task
              </label>
              <textarea
                id={taskInputId}
                data-testid="multi-team-task"
                rows={3}
                value={task}
                disabled={busy}
                onChange={(e) => {
                  setTask(e.target.value);
                  if (error) setError(null);
                }}
                placeholder="Describe what you want the team to plan, build, and review…"
                className={`${INPUT} resize-y`}
              />
              {!folder ? (
                <p data-testid="multi-team-no-folder" className="text-[12px] text-tone-warn">
                  This session does not have a folder yet. Open a session in a folder before starting a team.
                </p>
              ) : null}
            </section>
          </>
        )}
          </>
        )}
      </div>

      {/* Footer */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-t border-white/[0.08] px-5 py-3.5">
        <div className="min-w-0 flex-1">
          {error ? (
            <p role="alert" data-testid="multi-team-error" className="text-[12px] text-tone-danger">
              {error}
            </p>
          ) : status ? (
            <p role="status" data-testid="multi-team-status" className="text-[12px] text-tone-success">
              {status}
            </p>
          ) : null}
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            className={QUIET_BTN}
          >
            {isRunning ? "Close" : "Cancel"}
          </button>
          {!isRunning ? (
            <button
              type="button"
              data-testid="multi-team-start"
              disabled={busy || loading || statusUnavailable || !folder}
              onClick={() => void handleStart()}
              className={MAIN_BTN}
            >
              {starting ? (
                <Loader2 size={13} className="animate-spin" aria-hidden="true" />
              ) : (
                <Play size={12} aria-hidden="true" />
              )}
              Start team
            </button>
          ) : null}
        </div>
      </div>
    </Modal>
  );
}
