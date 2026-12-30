"use client";

import { RehearseFirstLine } from "@/components/RehearseFirstLine";
import { useEffect, useId, useRef, useState } from "react";
import Link from "next/link";
import {
  CalendarClock,
  Plus,
  Eye,
  Clock,
  Repeat,
  Timer,
  Sparkles,
  Workflow,
  Radio,
  ArrowUpRight,
  Pencil,
  X,
} from "lucide-react";
import { post, del, get, patch, ApiError } from "@/lib/api";
import {
  CRON_TO_LABEL,
  EVERY_MINUTE_CRON,
  EVERY_MINUTE_WARNING,
  REPEAT_PRESETS,
  nameFromTask,
  uniqueScheduleName,
  nameHintWords,
} from "@/lib/schedules";
import {
  CUSTOM_SCHEDULE_WORDS,
  DAY_ORDER,
  DAY_WORDS,
  REPEAT_KINDS,
  buildCron,
  parseCron,
  planWords,
  readTime,
  timeValue,
  type CronPlan,
  type RepeatKind,
} from "@/lib/scheduleCron";
import { usePolledApi, useApi } from "@/lib/useApi";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useRecordChanged, RECORD_KEY_PREFIXES } from "@/lib/recordChanged";
import type { Schedule, ScheduleScript } from "@/lib/types";
import { Modal } from "@/components/Modal";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { HeldOks } from "@/components/workflow/HeldOks";
import { RecordedTaskRow } from "@/components/schedules/RecordedTaskRow";
import { DesktopTaskRow } from "@/components/schedules/DesktopTaskRow";
import { JarvisBrowserUse } from "@/components/browser/JarvisBrowserUse";
import { ReportsTo } from "@/components/ReportsTo";
import { CHOOSE_FOLDER_WORDS, useFolderPicker } from "@/components/folders/FolderChip";
import {
  Card,
  Badge,
  Dot,
  OfflineHint,
  Empty,
  SkeletonRows,
  ErrorNote,
  SuccessNote,
  WarnNote,
  LoaderInline,
  ConfirmButton,
} from "@/components/ui";
import { PageHeader } from "@/components/PageHeader";
import { PageShell, Reveal } from "@/components/motion";
import { RehearsalReport, decodeRehearsal, type RehearsalView } from "@/components/RehearsalReport";
import { RowMenu } from "@/components/RowMenu";
import { ChooserTiles } from "@/components/ChooserTiles";
import { useFocusRef } from "@/lib/useFocusRef";
import AgentFace from "@/components/agents/AgentFace";
import { PageGrid } from "@/components/PageGrid";
// v1.316.0 (agent-names-raw-lowercase): THE agent-name rule — built-ins
// read as words ("guide" → "Guide"), a custom agent keeps the name the user
// typed. The workflow editor's map knew only its own five agents.
import { agentLabel } from "@/lib/agentWorlds";
// v1.351.0 (readiness audit G01): how a last run went — the detail and the
// Run now note (lib/scheduleOutcome, shared with a project's Schedules list).
import { runNowNote, scheduleDetail } from "@/lib/scheduleOutcome";
// v1.352.0 (G17): the row's WORD and tone come from the ONE status table —
// "Done", "Needs you", "Part failed", "Failed", "Stopped" (v1.358.0: the row
// LEADS with the outcome) — the same words a session, a mission and the
// board say for the same run; `toneTextClass` inks a warn/danger word itself.
import { scheduleRunWords, toneTextClass } from "@/lib/statusWords";
// v1.355.0 (G65): the five-minute sentence every unattended-work form shows.
import { UnattendedAskNote } from "@/components/UnattendedAskNote";
import { DisabledNote } from "@/components/DisabledNote";
import { whyDisabled } from "@/lib/whyDisabled";
import { SEND_FILES_HELP, SEND_FILES_LABEL, SEND_FILES_SILENT_WORDS, SENDS_FILES_WORDS } from "@/lib/phoneFiles";
// v1.446.0 (review item 23): is Emergency stop on — the app-wide store the
// strip in the layout keeps (no poll of its own here).
import { useEmergencyStop } from "@/components/EmergencyStopStrip";
// v1.446.0 (review items 24-25): pause words and the edit window's presets.
import {
  EMERGENCY_STOP_SCHEDULES_WORDS,
  PAUSED_BY_STOP_WORDS,
  PAUSED_WORDS,
  pauseDoneWords,
  pausedUntilWords,
} from "@/lib/schedules";

/** Fallback only — the real list comes live from GET /agents (builtin +
 * dynamic), the same source NewSessionForm's picker uses. */
const FALLBACK_AGENTS = ["builder", "supervisor", "planner", "researcher", "reviewer"];

/** What a fire DOES (v1.119.0) — task leads because "have an agent do X every
 * morning" is the schedule people actually mean; workflow/event serve
 * canvas-builders and API callers. Matches scheduling/models.py KINDS. */
const KIND_OPTIONS = [
  {
    key: "task",
    label: "Run a task",
    blurb: "An agent does this on schedule and reports back.",
    needs: "just the words — plus, optionally, a project and where to send the result",
    effort: "quickest" as const,
    icon: <Sparkles size={15} />,
  },
  {
    key: "workflow",
    label: "Run a saved workflow",
    blurb: "Fire a multi-step workflow you built on the canvas.",
    needs: "a saved workflow to pick",
    effort: "easy" as const,
    icon: <Workflow size={15} />,
  },
  {
    key: "event",
    label: "Emit an event",
    blurb: "Publish a raw event on the internal bus — for automation builders.",
    needs: "an event type string (optional)",
    effort: "technical" as const,
    icon: <Radio size={15} />,
  },
];

/** Ready-made schedules (the on-ramp): one click fills the whole form with a
 * real, useful recipe — answering "what would I even use this for?". */
const TEMPLATES: { label: string; name: string; task: string; cron: string }[] = [
  {
    label: "Morning briefing",
    name: "morning-briefing",
    task: "Write my morning briefing: summarize what happened yesterday across my projects and what is scheduled today, in five crisp bullet points.",
    cron: "0 8 * * 1-5",
  },
  {
    label: "Friday digest",
    name: "friday-digest",
    task: "Write a Friday digest of this week's work: what got done, what is still open, and what deserves attention next week.",
    cron: "0 16 * * 5",
  },
  {
    label: "Tidy Downloads",
    name: "tidy-downloads",
    task: "Tidy my Downloads folder: group files by type into subfolders, list exactly what you moved, and flag anything you were unsure about.",
    cron: "0 18 * * *",
  },
];

/** Friendly repeat presets that each map to a 5-field cron expression. */
// Sentinel <select> values for the two non-preset modes.
const ADVANCED = "__advanced__";
const ONCE = "__once__";


/** v1.314.0: a next/once run reads short and human ("Tomorrow · 8:00 AM");
 *  the exact date sits in the cell's title (fullWhen). Parsing is unchanged —
 *  the same `new Date(value)` the row always used. */
function shortWhen(value: string): string {
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  const time = d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  const day = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const diff = Math.round((day - today) / 86_400_000);
  if (diff === 0) return `Today · ${time}`;
  if (diff === 1) return `Tomorrow · ${time}`;
  const date = d.toLocaleDateString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
    ...(d.getFullYear() !== now.getFullYear() ? { year: "numeric" } : {}),
  });
  return `${date} · ${time}`;
}

/** The full value, for a title attribute (the record stays reachable). */
function fullWhen(value: string): string {
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleString(undefined, { dateStyle: "full", timeStyle: "long" });
}

/** A "once" schedule whose time has passed: it ran (or was missed) and is
 *  finished — resuming it would only re-arm a moment in the past. */
function onceIsOver(s: Schedule): boolean {
  const tt = (s.trigger_type ?? "").toLowerCase();
  const once = tt === "date" || (!s.cron && !!s.run_at);
  if (!once || !s.run_at) return false;
  const t = new Date(s.run_at).getTime();
  return !Number.isNaN(t) && t <= Date.now();
}

/** A human-readable description of a stored schedule's trigger. */
function triggerLabel(s: Schedule): string {
  const tt = (s.trigger_type ?? "").toLowerCase();
  if (tt === "date" || (!s.cron && s.run_at)) {
    return s.run_at ? `Once · ${shortWhen(s.run_at)}` : "Once";
  }
  if (tt === "interval" || (!s.cron && s.interval_seconds)) {
    return s.interval_seconds ? `Every ${s.interval_seconds}s` : "Interval";
  }
  if (s.cron) return CRON_TO_LABEL.get(s.cron) ?? "Custom cron";
  return "—";
}

function parsePayloadObject(raw: string | null | undefined): Record<string, unknown> {
  try {
    const parsed: unknown = JSON.parse(raw || "{}");
    return parsed && typeof parsed === "object" && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : {};
  } catch {
    return {};
  }
}

/** Which agent a task row fires as (v1.171.0). Prefers the server-decoded
 * `agent_type` field; falls back to the payload blob for a daemon older than
 * this dashboard. "" / garbage decays to "builder" — the fire's own default —
 * never to an invented name. */
function scheduleAgent(s: Schedule): string {
  const decoded = (s as { agent_type?: unknown }).agent_type;
  if (typeof decoded === "string" && decoded.trim()) return decoded.trim();
  const p = parsePayloadObject(s.payload_json);
  if (typeof p.agent_type === "string" && p.agent_type.trim()) {
    return p.agent_type.trim();
  }
  return "builder";
}

/** One-line "what this schedule does" for the row (task text > workflow name). */
function whatLabel(s: Schedule): string {
  const p = parsePayloadObject(s.payload_json);
  if (s.kind === "task") return String(p.task ?? "");
  if (s.kind === "workflow") return `Workflow: ${p.workflow ?? p.name ?? "?"}`;
  return `Event: ${p.type ?? "schedule.fired"}`;
}

/* ---- v1.299.0 knobs: skills, folder, chain, pre-run script, skip-memory --- */

/** The knob keys the daemon surfaces on GET rows (and accepts in a payload). */
const KNOB_KEYS = ["skills", "workspace_root", "context_from", "script", "skip_memory", "send_files"] as const;

/** Does THIS daemon know the knobs? GET rows carry them (every one present,
 *  possibly empty) once it does. With no rows there is nothing to read, so the
 *  controls show — an older daemon simply ignores unknown payload keys. */
function knobsSupported(rows: Schedule[]): boolean {
  if (rows.length === 0) return true;
  return rows.some((s) => KNOB_KEYS.some((k) => k in s));
}

/** One schedule's knob values — the row's own fields first, the payload blob
 *  for a daemon that stores them but does not surface them. */
interface ScheduleKnobs {
  task: string;
  skills: string[];
  workspace_root: string;
  context_from: string;
  script: ScheduleScript | null;
  skip_memory: boolean;
  /** 10-c: "Send its files to my phone" (off unless ticked). */
  send_files: boolean;
}

function knobsOf(s: Schedule): ScheduleKnobs {
  const p = parsePayloadObject(s.payload_json);
  const pick = <T,>(key: (typeof KNOB_KEYS)[number], ok: (v: unknown) => v is T): T | undefined => {
    if (ok(s[key])) return s[key];
    if (ok(p[key])) return p[key];
    return undefined;
  };
  const isStrList = (v: unknown): v is string[] =>
    Array.isArray(v) && v.every((x) => typeof x === "string");
  const isStr = (v: unknown): v is string => typeof v === "string";
  const isBool = (v: unknown): v is boolean => typeof v === "boolean";
  const isScript = (v: unknown): v is ScheduleScript =>
    !!v && typeof v === "object" && typeof (v as ScheduleScript).command === "string";
  return {
    task: typeof p.task === "string" ? p.task : "",
    skills: pick("skills", isStrList) ?? [],
    workspace_root: pick("workspace_root", isStr) ?? "",
    context_from: pick("context_from", isStr) ?? "",
    script: pick("script", isScript) ?? null,
    skip_memory: pick("skip_memory", isBool) ?? false,
    send_files: pick("send_files", isBool) ?? false,
  };
}

/** 10-c review 3: is this schedule set to "Don't notify" (`payload.notify`
 *  false)? Then it sends no files either, and its row never says it does. */
function silenced(s: Schedule): boolean {
  return parsePayloadObject(s.payload_json).notify === false;
}

/** The pre-run script object the payload carries — only the keys that are set. */
function scriptOf(command: string, timeout: string, cwd: string): ScheduleScript | null {
  const cmd = command.trim();
  if (!cmd) return null;
  const out: ScheduleScript = { command: cmd };
  const t = Number(timeout);
  if (timeout.trim() && Number.isFinite(t) && t > 0) out.timeout_s = Math.round(t);
  if (cwd.trim()) out.cwd = cwd.trim();
  return out;
}

/** Add the knobs to a CREATE payload — only the ones the user set, so a form
 *  with none touched posts exactly the body an older dashboard posted. */
function applyKnobs(
  payload: Record<string, unknown>,
  k: {
    skills: string[];
    workspaceRoot: string;
    contextFrom: string;
    scriptCommand: string;
    scriptTimeout: string;
    scriptCwd: string;
    skipMemory: boolean;
    sendFiles: boolean;
  },
) {
  if (k.skills.length > 0) payload.skills = k.skills;
  if (k.workspaceRoot.trim()) payload.workspace_root = k.workspaceRoot.trim();
  if (k.contextFrom) payload.context_from = k.contextFrom;
  const script = scriptOf(k.scriptCommand, k.scriptTimeout, k.scriptCwd);
  if (script) payload.script = script;
  if (k.skipMemory) payload.skip_memory = true;
  if (k.sendFiles) payload.send_files = true;
}

/** The PATCH body for an edit (v1.299.0): `payload_set` carries every knob
 *  that changed to a value, `payload_unset` every knob cleared; name and
 *  trigger ride top-level. Empty = nothing to send (pinned through the UI). */
function editBody(
  before: Schedule,
  after: {
    name: string;
    cron: string;
    runAt: string;
    intervalSeconds: string;
    task: string;
    skills: string[];
    workspaceRoot: string;
    contextFrom: string;
    scriptCommand: string;
    scriptTimeout: string;
    scriptCwd: string;
    skipMemory: boolean;
    sendFiles: boolean;
    /** v1.449.0 (Wave D item 35): who runs it ("builder" = the default). */
    agent?: string;
  },
): Record<string, unknown> {
  const body: Record<string, unknown> = {};
  // The name is the row's key: PATCH /schedules/{name} has no `name` field
  // (SchedulePatch), so a rename is not something this editor can send.
  const cron = after.cron.trim();
  if (cron && cron !== (before.cron ?? "")) body.cron = cron;
  if (after.runAt) {
    const d = new Date(after.runAt);
    if (!Number.isNaN(d.getTime()) && d.toISOString() !== before.run_at) body.run_at = d.toISOString();
  }
  if (after.intervalSeconds.trim()) {
    const n = Number(after.intervalSeconds);
    if (Number.isFinite(n) && n > 0 && n !== before.interval_seconds) body.interval_seconds = Math.round(n);
  }
  const was = knobsOf(before);
  const set: Record<string, unknown> = {};
  const unset: string[] = [];
  const task = after.task.trim();
  if (before.kind === "task" && task && task !== was.task) set.task = task;
  if (before.kind === "task" && after.agent !== undefined) {
    const now = after.agent.trim() || "builder";
    if (now !== scheduleAgent(before)) {
      // "builder" is the fire's own default: stored as no agent_type at all.
      if (now === "builder") unset.push("agent_type");
      else set.agent_type = now;
    }
  }
  if (after.skills.length > 0) {
    if (JSON.stringify(after.skills) !== JSON.stringify(was.skills)) set.skills = after.skills;
  } else if (was.skills.length > 0) unset.push("skills");
  const root = after.workspaceRoot.trim();
  if (root) {
    if (root !== was.workspace_root) set.workspace_root = root;
  } else if (was.workspace_root) unset.push("workspace_root");
  if (after.contextFrom) {
    if (after.contextFrom !== was.context_from) set.context_from = after.contextFrom;
  } else if (was.context_from) unset.push("context_from");
  const script = scriptOf(after.scriptCommand, after.scriptTimeout, after.scriptCwd);
  if (script) {
    if (JSON.stringify(script) !== JSON.stringify(was.script)) set.script = script;
  } else if (was.script) unset.push("script");
  if (after.skipMemory) {
    if (!was.skip_memory) set.skip_memory = true;
  } else if (was.skip_memory) unset.push("skip_memory");
  if (after.sendFiles) {
    if (!was.send_files) set.send_files = true;
  } else if (was.send_files) unset.push("send_files");
  if (Object.keys(set).length > 0) body.payload_set = set;
  if (unset.length > 0) body.payload_unset = unset;
  return body;
}

/** Leap 06-a: the most rehearsal reports shown above the list at once. */
const REHEARSALS_SHOWN = 3;

/** `first` then `rest`, one report per schedule (the first one met wins),
 *  at most REHEARSALS_SHOWN. */
function withRehearsals(first: RehearsalView[], rest: RehearsalView[]): RehearsalView[] {
  const out: RehearsalView[] = [];
  for (const v of [...first, ...rest]) {
    if (out.some((o) => o.id === v.id || (o.subject.name && o.subject.name === v.subject.name))) continue;
    out.push(v);
    if (out.length >= REHEARSALS_SHOWN) break;
  }
  return out;
}

export default function SchedulesPage() {
  // v1.316.0 (form-labels-not-associated): one useId per form, so each
  // <label htmlFor> names exactly ONE control even when two copies of a
  // form are on screen (the Schedules add form + its edit dialog).
  const fid = useId();
  const { data, error, loading, reload } = usePolledApi<{ schedules: Schedule[] }>(
    "/schedules",
    8000,
  );
  // Next leaps 38-a: a change from Chat beside (or any chat) reads the rows
  // again at once ("Paused until" on the row it paused).
  useRecordChanged(RECORD_KEY_PREFIXES.schedules, reload);
  const offline = error && error.status === 0;
  const schedules = data?.schedules ?? [];
  // Saved workflows a "workflow" schedule can reference by name.
  const workflows = useApi<{ workflows: { name: string }[] }>("/workflows");
  const workflowNames = workflows.data?.workflows?.map((w) => w.name) ?? [];
  // Agents a task schedule can run as (builtin + dynamic — NewSessionForm's source).
  const { data: agentsData } = useApi<{ builtin: string[]; dynamic: { name: string }[] }>(
    "/agents",
  );
  const builtinAgents = agentsData?.builtin ?? FALLBACK_AGENTS;
  // Built-in comes from the roster's builtin list (the fallback names before
  // /agents answers) — never a list kept here.
  const nameOf = (a: string) => agentLabel(a, { builtin: builtinAgents.includes(a) });
  const dynamicAgents = (agentsData?.dynamic ?? []).map((a) => a.name);
  // Projects a task schedule can run inside; destinations its result can reach.
  const epoch = useDaemonEpoch();
  const [projects, setProjects] = useState<{ id: string; name: string }[]>([]);
  const [destinations, setDestinations] = useState<string[]>([]);
  const projectsLoadedRef = useRef(false);
  const destinationsLoadedRef = useRef(false);
  useEffect(() => {
    let cancelled = false;
    if (!projectsLoadedRef.current) {
      get<{ projects: { id: string; name: string }[] }>("/projects")
        .then((r) => {
          if (cancelled) return;
          projectsLoadedRef.current = true;
          setProjects(r.projects ?? []);
        })
        .catch(() => {
          if (!cancelled && !projectsLoadedRef.current) setProjects([]);
        });
    }
    if (!destinationsLoadedRef.current) {
      get<{ channels: { name: string }[] }>("/comm/channels")
        .then((r) => {
          if (cancelled) return;
          destinationsLoadedRef.current = true;
          setDestinations(
            (r.channels ?? [])
              .map((c) => c.name)
              // Internal test channels aren't a place a person sends results.
              .filter((n) => n !== "mock" && n !== "console"),
          );
        })
        .catch(() => {
          if (!cancelled && !destinationsLoadedRef.current) setDestinations([]);
        });
    }
    return () => {
      cancelled = true;
    };
  }, [epoch]);

  const [name, setName] = useState("");
  const [kind, setKind] = useState("task");
  const [taskText, setTaskText] = useState("");
  const [agentName, setAgentName] = useState("builder");
  const [projectId, setProjectId] = useState("");
  // "all" = every destination (the default), "none" = silent, else one name.
  const [dest, setDest] = useState("all");
  const [workflowName, setWorkflowName] = useState("");
  const [eventType, setEventType] = useState("");
  // "repeat" holds a preset cron, or the ADVANCED / ONCE sentinels.
  const [repeat, setRepeat] = useState<string>("0 9 * * *");
  const [advancedCron, setAdvancedCron] = useState("");
  const [runAt, setRunAt] = useState(""); // datetime-local value
  // v1.299.0 knobs (task kind): what the run carries beyond its words.
  const [skills, setSkills] = useState<string[]>([]);
  const [workspaceRoot, setWorkspaceRoot] = useState("");
  const [contextFrom, setContextFrom] = useState("");
  const [scriptCommand, setScriptCommand] = useState("");
  const [scriptTimeout, setScriptTimeout] = useState("");
  const [scriptCwd, setScriptCwd] = useState("");
  const [skipMemory, setSkipMemory] = useState(false);
  // 10-c: "Send its files to my phone" (off unless ticked).
  const [sendFiles, setSendFiles] = useState(false);
  // The row being edited (v1.299.0) — PATCH /schedules/{name}.
  const [editing, setEditing] = useState<Schedule | null>(null);
  const knobs = knobsSupported(schedules);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);
  // v1.351.0 (G01): Run now's amber answer — a run that finished short of
  // the job, or did not run at all, is neither "Ran ✓" nor an error.
  const [warn, setWarn] = useState<string | null>(null);
  const [acting, setActing] = useState<string | null>(null);
  // Leap 06-a: the rehearsals on screen, above the list (newest first, one
  // per schedule, at most REHEARSALS_SHOWN). A report still running, or
  // finished and not kept, comes back after a reload (GET /rehearsals).
  const [rehearsals, setRehearsals] = useState<RehearsalView[]>([]);
  useEffect(() => {
    let alive = true;
    get<{ rehearsals?: unknown[] }>("/rehearsals?kind=schedule")
      .then((r) => {
        if (!alive) return;
        const back = (Array.isArray(r?.rehearsals) ? r.rehearsals : [])
          .map(decodeRehearsal)
          .filter((v): v is RehearsalView => !!v);
        setRehearsals((cur) => withRehearsals(cur, back));
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [epoch]);
  // v1.446.0 (review item 23): while Emergency stop is on nothing here runs.
  const emergencyStop = useEmergencyStop().on;

  // ?focus=add (the global search's deep link) rings the add card.
  const addFocusRef = useFocusRef<HTMLDivElement>("add");
  // v1.314.0: the empty state's "Try the morning briefing" applies the REAL
  // preset and moves focus INTO the add form (the task box). addFocusRef's
  // div sits outside the <form>, so the focus target is the field itself.
  const taskFieldRef = useRef<HTMLTextAreaElement | null>(null);
  const [focusTask, setFocusTask] = useState(0);
  useEffect(() => {
    if (!focusTask) return;
    const el = taskFieldRef.current;
    if (!el) return;
    el.scrollIntoView?.({ behavior: "smooth", block: "center" });
    el.focus();
  }, [focusTask]);

  // Deep-link from the workflow editor's "Schedule…" button: ?workflow=<name>
  // prefills the create form for that workflow. Read window.location to avoid a
  // useSearchParams Suspense boundary under static export.
  useEffect(() => {
    try {
      const wf = new URLSearchParams(window.location.search).get("workflow");
      if (wf) {
        setKind("workflow");
        setWorkflowName(wf);
      }
    } catch {
      /* ignore */
    }
  }, []);

  const isOnce = repeat === ONCE;
  const isAdvanced = repeat === ADVANCED;

  // Whether the schedule-defining field for the current mode is filled in.
  const triggerReady = isOnce ? !!runAt : isAdvanced ? !!advancedCron.trim() : !!repeat;
  // A task schedule needs its words; a workflow schedule MUST reference a saved
  // workflow, else it would fire and run nothing.
  const payloadReady =
    kind === "task" ? !!taskText.trim() : kind === "workflow" ? !!workflowName : true;
  // v1.449.0 (Wave D item 35): a task schedule the user did not name is named
  // from its task's first words (said under the Name box before Add).
  const suggestedName =
    kind === "task" ? uniqueScheduleName(nameFromTask(taskText), schedules.map((s) => s.name)) : "";
  const finalName = name.trim() || suggestedName;
  // v1.455.0 (0j.4 item 26): Add greyed out with no visible reason. The
  // first thing it waits for, in words (lib/whyDisabled), as the press's
  // title AND a line under it.
  const addWhy = busy
    ? null
    : whyDisabled(
        kind === "task" && !taskText.trim() && "Write what the task should do first.",
        kind === "workflow" && !workflowName && "Choose a saved workflow first.",
        !finalName && "Give the schedule a name first.",
        !triggerReady &&
          (isOnce
            ? "Pick the date and time it runs first."
            : isAdvanced
              ? "Type a custom repeat rule first."
              : "Choose how often it repeats first."),
      );

  function applyTemplate(t: (typeof TEMPLATES)[number]) {
    setKind("task");
    setName(t.name);
    setTaskText(t.task);
    setRepeat(t.cron);
    setOk(null);
    setWarn(null);
    setFormError(null);
  }

  const busyRef = useRef(false);
  const actingRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      busyRef.current = false;
      actingRef.current = false;
    };
  }, []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy || busyRef.current) return;
    if (!finalName || !triggerReady || !payloadReady) return;
    busyRef.current = true;
    setBusy(true);
    setFormError(null);
    setOk(null);
    setWarn(null);

    // Exactly one of cron / run_at must be sent. The payload carries what the
    // fire should do — and, for tasks, where the result should go.
    let payload: Record<string, unknown> = {};
    if (kind === "task") {
      payload = { task: taskText.trim() };
      // Absent = builder, exactly the daemon's default — an explicit
      // "builder" pick stays omitted so default payloads look like today's.
      if (agentName && agentName !== "builder") payload.agent_type = agentName;
      if (projectId) payload.project_id = projectId;
      if (dest === "none") payload.notify = false;
      else if (dest !== "all") payload.notify_channels = [dest];
      // v1.299.0: only the knobs the user set — an untouched form posts
      // exactly the body it always did.
      applyKnobs(payload, {
        skills,
        workspaceRoot,
        contextFrom,
        scriptCommand,
        scriptTimeout,
        scriptCwd,
        skipMemory,
        // 10-c review 3: "Don't notify" clears it (the select's onChange).
        sendFiles,
      });
    } else if (kind === "workflow") {
      payload = { workflow: workflowName };
      if (dest === "none") payload.notify = false;
      else if (dest !== "all") payload.notify_channels = [dest];
    } else if (eventType.trim()) {
      payload = { type: eventType.trim() };
    }
    const body: Record<string, unknown> = { name: finalName, kind, payload };
    if (isOnce) {
      const d = new Date(runAt);
      if (Number.isNaN(d.getTime())) {
        setFormError("Pick a valid date and time.");
        busyRef.current = false;
        setBusy(false);
        return;
      }
      body.run_at = d.toISOString();
    } else {
      body.cron = isAdvanced ? advancedCron.trim() : repeat;
    }

    try {
      await post("/schedules", body);
      if (!mountedRef.current) return;
      setOk(`Schedule "${finalName}" added.`);
      setName("");
      setTaskText("");
      setAgentName("builder");
      setProjectId("");
      setDest("all");
      setRepeat("0 9 * * *");
      setAdvancedCron("");
      setRunAt("");
      setKind("task");
      setWorkflowName("");
      setEventType("");
      setSkills([]);
      setWorkspaceRoot("");
      setContextFrom("");
      setScriptCommand("");
      setScriptTimeout("");
      setScriptCwd("");
      setSkipMemory(false);
      setSendFiles(false);
      reload();
    } catch (err) {
      if (!mountedRef.current) return;
      // The daemon's 400 detail is already specific (bad cron, duplicate name,
      // missing task text, unknown destination) — show it verbatim.
      setFormError(err instanceof ApiError ? err.message : String(err));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  async function runNow(schedName: string) {
    if (acting || actingRef.current) return;
    actingRef.current = true;
    setActing(`run:${schedName}`);
    setOk(null);
    setWarn(null);
    setFormError(null);
    try {
      // Run-now returns the OUTCOME (v1.119.0) — report how it went, not
      // just that a trigger was pulled.
      const r = await post<{
        ran: string;
        last_status: string;
        last_detail: string;
      }>(`/schedules/${encodeURIComponent(schedName)}/run`);
      if (!mountedRef.current) return;
      // v1.351.0 (G01): the same verdict the row shows — amber for a run
      // that finished but needs the user, partly failed, or did not run.
      const note = runNowNote(schedName, r.last_status, r.last_detail);
      if (note.tone === "danger") setFormError(note.text);
      else if (note.tone === "warn") setWarn(note.text);
      else setOk(note.text);
      reload();
    } catch (err) {
      if (!mountedRef.current) return;
      setFormError(err instanceof ApiError ? err.message : String(err));
    } finally {
      actingRef.current = false;
      if (mountedRef.current) setActing(null);
    }
  }

  /** Leap 06-a: Rehearse runs a task schedule once, changing nothing; its
   *  report shows above the list. (Run now, in the row's menu, runs it for
   *  real.) */
  async function rehearse(schedName: string) {
    if (acting || actingRef.current) return;
    actingRef.current = true;
    setActing(`rehearse:${schedName}`);
    setOk(null);
    setWarn(null);
    setFormError(null);
    try {
      const view = decodeRehearsal(await post<unknown>("/rehearsals", { kind: "schedule", id: schedName }));
      if (!mountedRef.current) return;
      // The new one goes first; another schedule's report stays on screen.
      if (view) setRehearsals((cur) => withRehearsals([view], cur));
    } catch (err) {
      if (!mountedRef.current) return;
      setFormError(err instanceof ApiError ? err.message : String(err));
    } finally {
      actingRef.current = false;
      if (mountedRef.current) setActing(null);
    }
  }

  /** v1.446.0 (review item 24): pause or resume one schedule — the daemon's
   *  PATCH /schedules/{name} {enabled}, which disarms (or re-arms) its job
   *  at once — then read the list again. */
  async function setEnabled(s: Schedule, enabled: boolean) {
    if (acting || actingRef.current) return;
    actingRef.current = true;
    setActing(`pause:${s.name}`);
    setOk(null);
    setWarn(null);
    setFormError(null);
    try {
      await patch(`/schedules/${encodeURIComponent(s.name)}`, { enabled });
      if (!mountedRef.current) return;
      setOk(pauseDoneWords(s.name, enabled));
      reload();
    } catch (err) {
      if (!mountedRef.current) return;
      setFormError(err instanceof ApiError ? err.message : String(err));
    } finally {
      actingRef.current = false;
      if (mountedRef.current) setActing(null);
    }
  }

  async function remove(schedName: string) {
    if (acting || actingRef.current) return;
    actingRef.current = true;
    setActing(`del:${schedName}`);
    setFormError(null);
    try {
      await del(`/schedules/${encodeURIComponent(schedName)}`);
      if (!mountedRef.current) return;
      reload();
    } catch (err) {
      if (!mountedRef.current) return;
      setFormError(err instanceof ApiError ? err.message : String(err));
    } finally {
      actingRef.current = false;
      if (mountedRef.current) setActing(null);
    }
  }

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="Schedules"
          subtitle="Hand work to an agent on a schedule — it runs the task, records how it went, and sends the result to your destinations."
        />
      </Reveal>
      {offline && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}

      <Reveal>
        <PageGrid cols={3}>
          <div className="lg:col-span-1">
            <div ref={addFocusRef}>
            <Card title="Add schedule" icon={<Plus size={15} />}>
              <form onSubmit={submit} className="space-y-3.5">
                <div>
                  {/* v1.316.0: this names the GROUP below (a radiogroup with
                      its own aria-label), so it is not a <label>. */}
                  <p className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    What should happen?
                  </p>
                  <ChooserTiles
                    ariaLabel="Schedule kind"
                    value={kind}
                    onChange={(k) => {
                      setKind(k);
                      setFormError(null);
                    }}
                    options={KIND_OPTIONS}
                  />
                  {kind === "task" && (
                    <div className="mt-2 flex flex-wrap items-center gap-1.5">
                      <span className="text-[11px] text-zinc-600">Try:</span>
                      {TEMPLATES.map((t) => (
                        <button
                          key={t.name}
                          type="button"
                          onClick={() => applyTemplate(t)}
                          className="rounded-full border border-accent/25 bg-accent/[0.06] px-2.5 py-1 text-[11.5px] text-accent-soft transition-colors hover:bg-accent/[0.12]"
                        >
                          {t.label}
                        </button>
                      ))}
                    </div>
                  )}
                </div>

                {kind === "task" && (
                  <>
                    <div>
                      <label htmlFor={`${fid}-task`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                        The task
                      </label>
                      <textarea
                        id={`${fid}-task`}
                        value={taskText}
                        onChange={(e) => setTaskText(e.target.value)}
                        placeholder="Every fire, an agent gets exactly these words. e.g. Summarize yesterday's work and today's plan."
                        rows={3}
                        aria-label="Task text"
                        ref={taskFieldRef}
                        className="field resize-y text-sm leading-relaxed"
                      />
                    </div>
                    <div>
                      <label htmlFor={`${fid}-agent`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                        Who runs it
                      </label>
                      <div className="flex items-center gap-2">
                        <AgentFace name={agentName} size={22} />
                        <select
                          id={`${fid}-agent`}
                          aria-label="Agent"
                          value={agentName}
                          onChange={(e) => setAgentName(e.target.value)}
                          className="field"
                        >
                          {/* v1.314.0: friendly names first; the VALUE stays
                              the agent id the payload carries. */}
                          {builtinAgents.map((t) => (
                            <option key={t} value={t}>
                              {nameOf(t)}
                            </option>
                          ))}
                          {/* A dynamic agent named exactly like a builtin
                              would render a SECOND option with the same
                              value — indistinguishable to the select, and
                              picking the "custom" one would silently fire
                              the BUILTIN (agent_type==="builder" is omitted
                              from the payload). The builtin option already
                              covers the name; at fire time the daemon
                              resolves it dynamic-first anyway. */}
                          {dynamicAgents
                            .filter((t) => !builtinAgents.includes(t))
                            .map((t) => (
                              <option key={`custom:${t}`} value={t}>
                                {t} (custom)
                              </option>
                            ))}
                        </select>
                      </div>
                      {/* Only when a custom agent is picked — it explains
                          THAT choice, not the built-ins (v1.314.0). */}
                      {dynamicAgents.includes(agentName) && !builtinAgents.includes(agentName) && (
                        <div className="mt-1 text-[11px] text-zinc-600">
                          Custom agents fire with their own prompt and tools.
                        </div>
                      )}
                    </div>
                    <div>
                      <label htmlFor={`${fid}-project`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                        Run inside a project
                      </label>
                      <select
                        id={`${fid}-project`}
                        aria-label="Project"
                        value={projectId}
                        onChange={(e) => setProjectId(e.target.value)}
                        className="field"
                      >
                        <option value="">No project</option>
                        {projects.map((p) => (
                          <option key={p.id} value={p.id}>
                            {p.name}
                          </option>
                        ))}
                      </select>
                      <div className="mt-1 text-[11px] text-zinc-600">
                        The agent runs with that project&apos;s context and files.
                      </div>
                    </div>
                    {/* v1.299.0 knobs — folded; most schedules need none. Hidden
                        on a daemon whose rows do not carry them. */}
                    {knobs && (
                      <details data-testid="schedule-knobs" className="rounded-lg border border-white/[0.06] px-3 py-2">
                        <summary className="cursor-pointer text-[12px] font-medium text-zinc-400">
                          More: skills, folder, chain, pre-run script, memory
                        </summary>
                        <div className="mt-3 space-y-3">
                          <SkillChips value={skills} onChange={setSkills} scope="this schedule" testId="schedule-skills" />
                          <KnobFields
                            others={schedules.map((s) => s.name)}
                            self={name.trim()}
                            workspaceRoot={workspaceRoot}
                            setWorkspaceRoot={setWorkspaceRoot}
                            contextFrom={contextFrom}
                            setContextFrom={setContextFrom}
                            scriptCommand={scriptCommand}
                            setScriptCommand={setScriptCommand}
                            scriptTimeout={scriptTimeout}
                            setScriptTimeout={setScriptTimeout}
                            scriptCwd={scriptCwd}
                            setScriptCwd={setScriptCwd}
                            skipMemory={skipMemory}
                            setSkipMemory={setSkipMemory}
                            sendFiles={sendFiles}
                            setSendFiles={setSendFiles}
                            sendFilesOff={dest === "none" ? SEND_FILES_SILENT_WORDS : null}
                          />
                        </div>
                      </details>
                    )}
                  </>
                )}

                {kind === "workflow" && (
                  <div>
                    {/* v1.316.0: a <label> only when the picker renders. */}
                    {workflowNames.length > 0 ? (
                      <label htmlFor={`${fid}-workflow`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                        Workflow to run
                      </label>
                    ) : (
                      <p className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                        Workflow to run
                      </p>
                    )}
                    {workflowNames.length === 0 ? (
                      <div className="text-[11px] text-amber-300/80">
                        No saved workflows yet — create one on the Workflows page first.
                      </div>
                    ) : (
                      <select
                        id={`${fid}-workflow`}
                        aria-label="Workflow to run"
                        value={workflowName}
                        onChange={(e) => setWorkflowName(e.target.value)}
                        className="field"
                      >
                        <option value="">Select a workflow…</option>
                        {workflowNames.map((w) => (
                          <option key={w} value={w}>
                            {w}
                          </option>
                        ))}
                      </select>
                    )}
                  </div>
                )}

                {kind === "event" && (
                  <div>
                    <label htmlFor={`${fid}-event`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                      Event type
                    </label>
                    <input
                      id={`${fid}-event`}
                      value={eventType}
                      onChange={(e) => setEventType(e.target.value)}
                      placeholder="schedule.fired"
                      aria-label="Event type"
                      className="field font-mono text-sm"
                    />
                  </div>
                )}

                {kind !== "event" && (
                  <div>
                    <label htmlFor={`${fid}-dest`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                      Send the result to
                    </label>
                    <select
                      id={`${fid}-dest`}
                      aria-label="Send the result to"
                      value={dest}
                      onChange={(e) => {
                        setDest(e.target.value);
                        // 10-c review 3: "Don't notify" sends no files either.
                        if (e.target.value === "none") setSendFiles(false);
                      }}
                      className="field"
                    >
                      <option value="all">All destinations</option>
                      {destinations.map((d) => (
                        <option key={d} value={d}>
                          {d === "this-pc" ? "This PC" : d}
                        </option>
                      ))}
                      <option value="none">Don&apos;t notify</option>
                    </select>
                    <div className="mt-1 text-[11px] text-zinc-600">
                      Add more on the{" "}
                      <Link href="/channels" className="text-accent-soft underline-offset-2 hover:underline">
                        Notifications page
                      </Link>
                      . Telegram puts results on your phone.
                    </div>
                  </div>
                )}

                <div>
                  <label htmlFor={`${fid}-name`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Name
                  </label>
                  <input
                    id={`${fid}-name`}
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="morning-briefing"
                    className="field"
                  />
                  {!name.trim() && kind === "task" && (
                    <div data-testid="schedule-name-hint" className="mt-1 text-[11px] text-zinc-500">
                      {nameHintWords(suggestedName)}
                    </div>
                  )}
                </div>

                <div>
                  <label htmlFor={`${fid}-repeat`} className="mb-1.5 flex items-center gap-1.5 text-[12px] font-medium text-zinc-400">
                    <Repeat size={12} /> Repeat
                  </label>
                  <select
                    id={`${fid}-repeat`}
                    aria-label="Repeat"
                    value={repeat}
                    onChange={(e) => setRepeat(e.target.value)}
                    className="field"
                  >
                    {REPEAT_PRESETS.map((p) => (
                      <option key={p.cron} value={p.cron}>
                        {p.label}
                      </option>
                    ))}
                    <option value={ONCE}>Once at a specific time…</option>
                    <option value={ADVANCED}>Custom repeat rule…</option>
                  </select>
                  {repeat === EVERY_MINUTE_CRON && (
                    <div data-testid="schedule-every-minute-warning" className="mt-1.5">
                      <WarnNote>{EVERY_MINUTE_WARNING}</WarnNote>
                    </div>
                  )}
                </div>

                {isOnce && (
                  <div>
                    <label htmlFor={`${fid}-runat`} className="mb-1.5 flex items-center gap-1.5 text-[12px] font-medium text-zinc-400">
                      <Timer size={12} /> Run at
                    </label>
                    <input
                      id={`${fid}-runat`}
                      type="datetime-local"
                      value={runAt}
                      onChange={(e) => setRunAt(e.target.value)}
                      className="field"
                    />
                    <div className="mt-1 text-[11px] text-zinc-600">
                      Fires once, then completes.
                    </div>
                  </div>
                )}

                {isAdvanced && (
                  <div>
                    <label htmlFor={`${fid}-cron`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                      Cron expression
                    </label>
                    <input
                      id={`${fid}-cron`}
                      value={advancedCron}
                      onChange={(e) => setAdvancedCron(e.target.value)}
                      placeholder="0 9 * * *"
                      className="field font-mono"
                    />
                    <div className="mt-1 text-[11px] text-zinc-600">min hour day month weekday</div>
                  </div>
                )}

                <button
                  type="submit"
                  disabled={busy || !finalName || !triggerReady || !payloadReady}
                  title={addWhy ?? undefined}
                  aria-describedby={addWhy ? `${fid}-add-why` : undefined}
                  className="btn-accent w-full"
                >
                  {busy ? <LoaderInline label="Adding…" /> : <><Plus size={14} /> Add schedule</>}
                </button>
                <DisabledNote why={addWhy} id={`${fid}-add-why`} testId="schedule-add-why" />
                {/* v1.355.0 (G65): a schedule runs with nobody watching, so an
                    ask waits 5 minutes and then that step is skipped — said
                    BEFORE the user relies on it. Not for an event schedule:
                    it only emits an event, no step can ask. */}
                {kind !== "event" && <UnattendedAskNote />}
                {ok && <SuccessNote>{ok}</SuccessNote>}
                {/* Run now's amber answer (v1.351.0, G01): a run that finished
                    short of the job, or did not run — ui's WarnNote. */}
                {warn && (
                  <div data-testid="schedule-run-warn">
                    <WarnNote>{warn}</WarnNote>
                  </div>
                )}
                {formError && <ErrorNote>{formError}</ErrorNote>}
              </form>
            </Card>
            </div>
          </div>

          <div className="lg:col-span-2">
            <Card
              title={`Schedules${schedules.length ? ` · ${schedules.length}` : ""}`}
              icon={<CalendarClock size={15} />}
            >
              {emergencyStop && (
                <div className="mb-3" data-testid="schedules-emergency-stop">
                  <WarnNote>{EMERGENCY_STOP_SCHEDULES_WORDS}</WarnNote>
                </div>
              )}
              {rehearsals.length > 0 && (
                <div className="mb-3 space-y-2" data-testid="schedules-rehearsal">
                  {rehearsals.map((one) => (
                    <RehearsalReport
                      key={one.id}
                      id={one.id}
                      initial={one}
                      onClose={() => setRehearsals((cur) => cur.filter((v) => v.id !== one.id))}
                      onKept={() => reload()}
                      onChange={(v) => setRehearsals((cur) => cur.map((x) => (x.id === v.id ? v : x)))}
                    />
                  ))}
                </div>
              )}
              {loading && !data ? (
                <SkeletonRows rows={5} />
              ) : error && !data ? (
                <LoadFailedLine thing="Schedules" error={error} onRetry={reload} />
              ) : schedules.length === 0 ? (
                // v1.314.0: teach, and wire the button to the REAL preset —
                // applyTemplate fills the existing form, then focus moves into
                // its task box (never a second form).
                <Empty
                  icon={<CalendarClock size={24} />}
                  title="Run something on a timer"
                  examples={TEMPLATES.map((t) => `${t.label} — ${CRON_TO_LABEL.get(t.cron) ?? t.cron}`)}
                  action={{
                    label: "Try the morning briefing",
                    onClick: () => {
                      applyTemplate(TEMPLATES[0]);
                      setFocusTask((n) => n + 1);
                    },
                  }}
                >
                  An agent does a task on the days and times you pick, and sends you the result.
                </Empty>
              ) : (
                <div className="-mx-1 overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead>
                      <tr className="border-b hairline text-[12px] font-medium text-zinc-400">
                        <th className="px-2 py-2.5 font-medium">Name</th>
                        <th className="px-2 py-2.5 font-medium">Repeat</th>
                        <th className="px-2 py-2.5 font-medium">Last result</th>
                        <th className="px-2 py-2.5 font-medium">Next run</th>
                        <th className="px-2 py-2.5 font-medium" />
                      </tr>
                    </thead>
                    <tbody>
                      {schedules.map((s) => (
                        <tr
                          key={s.name}
                          className="border-b border-white/[0.04] align-middle last:border-0 hover:bg-white/[0.02]"
                        >
                          <td className="px-2 py-2.5">
                            <span className="flex items-center gap-2">
                              <Dot on={!!s.enabled} />
                              <span className="min-w-0">
                                <span className="block text-zinc-100">{s.name}</span>
                                {whatLabel(s) && (
                                  <span
                                    className="block max-w-[260px] truncate text-[11px] text-zinc-500"
                                    title={whatLabel(s)}
                                  >
                                    {whatLabel(s)}
                                  </span>
                                )}
                                {s.kind === "task" && (
                                  <span
                                    className="mt-0.5 flex items-center gap-1.5 text-[11px] text-zinc-500"
                                    data-testid="schedule-agent"
                                    title={scheduleAgent(s)}
                                  >
                                    <AgentFace name={scheduleAgent(s)} size={14} />
                                    {/* v1.314.0: the same friendly name the picker shows;
                                        the agent id stays in the title (v1.316.0:
                                        lib/agentWorlds.agentLabel). */}
                                    {nameOf(scheduleAgent(s))}
                                  </span>
                                )}
                                {/* 10-c review: a schedule that sends its files
                                    off this PC says so on its row, as a rule does
                                    (review 3: never one set to "Don't notify"). */}
                                {s.kind === "task" && knobsOf(s).send_files && !silenced(s) ? (
                                  <span
                                    className="mt-0.5 block text-[11px] text-zinc-500"
                                    data-testid={`schedule-sends-files-${s.name}`}
                                  >
                                    {SENDS_FILES_WORDS}
                                  </span>
                                ) : null}
                                {/* v1.505.0 (D10): what "Always for this
                                    schedule" let it do, each with Remove. */}
                                <HeldOks
                                  grants={s.standing_grants}
                                  place="schedule"
                                  name={s.name}
                                  onRemoved={reload}
                                />
                                {/* Next leaps 07-b: a recorded task's last proof,
                                    its picture, Allow and Check it. */}
                                <RecordedTaskRow
                                  name={s.name}
                                  skill={s.replay}
                                  browser={s.browser}
                                  proof={s.proof}
                                  onChanged={reload}
                                />
                                {/* Next leaps 35-c: a recorded task in a
                                    program's window: its proof, its picture,
                                    Allow (naming each program) and Check it. */}
                                <DesktopTaskRow
                                  name={s.name}
                                  task={s.desktop}
                                  proof={s.proof}
                                  onChanged={reload}
                                />
                                {/* Next leaps 07-c: its agent uses the Jarvis
                                    browser with nobody there. */}
                                <JarvisBrowserUse kind="schedule" id={s.name} browser={s.browser} replay={s.replay} />
                                {/* Idea 39 (39-a): made in a chat, it reports there. */}
                                {s.id ? (
                                  <ReportsTo kind="schedule" id={s.id} to={s.reports_to}
                                    // 39-c: a task schedule says when it reports.
                                    when={s.kind === "task" ? String(s.report_when ?? "always") : undefined}
                                    onChanged={reload}
                                  />
                                ) : null}
                              </span>
                            </span>
                          </td>
                          <td className="px-2 py-2.5">
                            <div className="text-zinc-200">{triggerLabel(s)}</div>
                            {s.cron && (
                              <div className="font-mono text-[11px] text-accent-soft/70">
                                {s.cron}
                              </div>
                            )}
                          </td>
                          <td className="px-2 py-2.5">
                            {/* The row tells the TRUTH (v1.119.0): how the last
                                fire went + a link to the actual session.
                                v1.351.0 (G01): every verdict the daemon writes
                                has its words — a run that finished but needs
                                the user, or partly failed, is amber, never a
                                green "Done" and never "Not run yet"; the detail
                                is plain words, never the report's markdown.
                                v1.352.0 (G17): the words are the ONE status
                                table's (lib/statusWords.scheduleRunWords).
                                v1.356.0 (G80): drawn as the calm Badge every
                                other status list uses (Sessions, Tools) —
                                the words neutral, the tone on its dot.
                                v1.358.0 (lane 8A): a word that needs the
                                user or reports a failure ("Needs you",
                                "Part failed", "Failed", "Skipped") reads in
                                its own warn/danger tone token, not only on
                                the dot — the re-audit read a grey "Done ·
                                needs you" with an amber dot. "Done" and
                                "Stopped" stay the calm grey. */}
                            <Badge
                              value={scheduleRunWords(s.last_status).word}
                              tone={scheduleRunWords(s.last_status).tone}
                              keepCase
                              className={toneTextClass(scheduleRunWords(s.last_status).tone)}
                              data-testid={`schedule-status-${s.name}`}
                              data-status={s.last_status || "none"}
                            />
                            {s.last_detail ? (
                              <div
                                className="max-w-[220px] truncate text-[11px] text-zinc-500"
                                title={scheduleDetail(s.last_detail)}
                                data-testid={`schedule-detail-${s.name}`}
                              >
                                {scheduleDetail(s.last_detail)}
                              </div>
                            ) : null}
                            {s.last_session_id ? (
                              <Link
                                href={`/sessions/${s.last_session_id}`}
                                className="mt-0.5 inline-flex items-center gap-1 text-[11px] text-accent-soft transition-colors hover:text-accent"
                              >
                                open run <ArrowUpRight size={11} />
                              </Link>
                            ) : null}
                            {/* Leap 06-a: Keep it on a rehearsal stamps the row. */}
                            {typeof s.rehearsed_at === "string" && s.rehearsed_at ? (
                              <div
                                className="text-[11px] text-zinc-500"
                                data-testid={`schedule-rehearsed-${s.name}`}
                              >
                                Rehearsed{" "}
                                {new Date(s.rehearsed_at).toLocaleDateString(undefined, { day: "numeric", month: "short" })}
                              </div>
                            ) : null}
                            {/* Leap 06-c: made in chat, it waits to be kept. */}
                            <RehearseFirstLine kind="schedule" id={s.id ?? ""} raw={s.rehearse} onChanged={reload} />
                          </td>
                          <td className="px-2 py-2.5 text-zinc-500" data-testid={`schedule-next-${s.name}`}>
                            {/* v1.446.0 (review items 23-24): a paused row
                                promises no time; under Emergency stop the
                                time it WOULD run stays in the title only. */}
                            {!s.enabled && !onceIsOver(s) ? (
                              <span className="inline-flex items-center gap-1.5 text-zinc-400">
                                {/* 38-a: "Paused until 1 January 2027" when a day ends it. */}
                                {pausedUntilWords(s.resume_at)}
                              </span>
                            ) : s.next_run && emergencyStop ? (
                              <span
                                className="inline-flex items-center gap-1.5 text-tone-warn"
                                title={`Would run ${fullWhen(s.next_run)} — skipped while Emergency stop is on`}
                              >
                                <Clock size={12} className="text-zinc-600" />
                                {PAUSED_BY_STOP_WORDS}
                              </span>
                            ) : (
                              <span
                                className="inline-flex items-center gap-1.5"
                                title={s.next_run ? fullWhen(s.next_run) : undefined}
                              >
                                <Clock size={12} className="text-zinc-600" />
                                {s.next_run ? shortWhen(s.next_run) : "—"}
                              </span>
                            )}
                          </td>
                          <td className="px-2 py-2.5 text-right">
                            <div className="flex items-center justify-end gap-1.5">
                              {/* v1.446.0 (review item 24): pause and resume
                                  in one press — nothing deleted, nothing to
                                  re-enter. A finished one-time schedule has
                                  nothing to resume. */}
                              {!onceIsOver(s) && (
                                <button
                                  type="button"
                                  role="switch"
                                  aria-checked={!!s.enabled}
                                  aria-label={`Run ${s.name} on schedule`}
                                  onClick={() => setEnabled(s, !s.enabled)}
                                  disabled={acting === `pause:${s.name}`}
                                  title={s.enabled ? `Pause "${s.name}"` : `Resume "${s.name}"`}
                                  data-testid={`schedule-pause-${s.name}`}
                                  className={`inline-flex items-center gap-1.5 rounded-lg border px-2 py-1 text-[11px] font-medium transition-colors disabled:opacity-40 ${
                                    s.enabled
                                      ? "border-white/10 text-zinc-300 hover:border-accent/40 hover:text-accent-soft"
                                      : "border-white/15 bg-white/[0.04] text-zinc-400 hover:border-accent/40 hover:text-accent-soft"
                                  }`}
                                >
                                  <span
                                    aria-hidden="true"
                                    className={`relative inline-block h-3 w-5 rounded-full transition-colors ${s.enabled ? "bg-accent/70" : "bg-white/15"}`}
                                  >
                                    <span
                                      className={`absolute top-0.5 h-2 w-2 rounded-full bg-white transition-all ${s.enabled ? "left-2.5" : "left-0.5"}`}
                                    />
                                  </span>
                                  {s.enabled ? "On" : PAUSED_WORDS}
                                </button>
                              )}
                              {knobs && (
                                <button
                                  type="button"
                                  onClick={() => setEditing(s)}
                                  title={`Edit schedule "${s.name}"`}
                                  aria-label={`Edit schedule ${s.name}`}
                                  data-testid={`schedule-edit-${s.name}`}
                                  className="rounded-lg border border-white/10 p-1.5 text-zinc-400 transition-colors hover:border-accent/40 hover:text-accent-soft"
                                >
                                  <Pencil size={14} />
                                </button>
                              )}
                              {/* Leap 06-a: Rehearse is the row's press (a
                                  task schedule; it changes nothing); Run now
                                  waits in the row's menu. */}
                              {s.kind === "task" && (
                                <button
                                  type="button"
                                  onClick={() => rehearse(s.name)}
                                  disabled={
                                    acting === `rehearse:${s.name}` ||
                                    rehearsals.some((v) => v.subject.name === s.name && v.status === "running")
                                  }
                                  title={`Rehearse "${s.name}": run it once and see what it would do, changing nothing`}
                                  aria-label={`Rehearse ${s.name}`}
                                  data-testid={`schedule-rehearse-${s.name}`}
                                  className="inline-flex items-center gap-1 rounded-lg border border-white/10 px-2 py-1 text-[11px] font-medium text-zinc-400 transition-colors hover:border-accent/40 hover:text-accent-soft disabled:opacity-40"
                                >
                                  {acting === `rehearse:${s.name}` ? <LoaderInline /> : <Eye size={12} aria-hidden="true" />}
                                  {/* The word from sm up; a phone's narrow row shows the icon (its name is the aria-label). */}
                                  <span className="hidden sm:inline">Rehearse</span>
                                </button>
                              )}
                              <ConfirmButton
                                onConfirm={() => remove(s.name)}
                                label="Delete"
                                title={`Delete schedule "${s.name}"`}
                              />
                              <RowMenu
                                label={`More for schedule ${s.name}`}
                                testId={`schedule-more-${s.name}`}
                                items={[
                                  {
                                    label: acting === `run:${s.name}` ? "Running…" : "Run now",
                                    title: "Run now",
                                    onSelect: () => void runNow(s.name),
                                    disabled: acting === `run:${s.name}`,
                                    testId: `schedule-run-now-${s.name}`,
                                  },
                                ]}
                              />
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>
          </div>
        </PageGrid>
      </Reveal>
      {editing && (
        <ScheduleEditor
          schedule={editing}
          others={schedules.map((s) => s.name)}
          agents={[...builtinAgents, ...dynamicAgents.filter((t) => !builtinAgents.includes(t))]}
          agentName={nameOf}
          onClose={() => setEditing(null)}
          onSaved={(msg) => {
            setEditing(null);
            setOk(msg);
            setWarn(null);
            setFormError(null);
            reload();
          }}
        />
      )}
    </PageShell>
  );
}

/* ---- v1.299.0: the knob controls, shared by Add and Edit ------------------ */

/** Skills as chips — a local copy of SetupCard's NameChips (not exported
 *  there): type one, Enter adds it, × takes it off. */
function SkillChips({
  value,
  onChange,
  scope,
  testId,
}: {
  value: string[];
  onChange: (next: string[]) => void;
  scope: string;
  testId: string;
}) {
  const [text, setText] = useState("");
  function add() {
    const t = text.trim();
    if (!t) return;
    if (!value.includes(t)) onChange([...value, t]);
    setText("");
  }
  return (
    <div data-testid={testId} className="space-y-1">
      <span className="block text-[10px] uppercase tracking-[0.12em] text-zinc-500">
        Skills it carries
      </span>
      {value.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {value.map((t) => (
            <span
              key={t}
              className="inline-flex items-center gap-1 rounded border border-accent/30 bg-accent/[0.08] px-1 py-px font-mono text-[10px] text-accent-soft"
            >
              {t}
              <button
                type="button"
                onClick={() => onChange(value.filter((v) => v !== t))}
                aria-label={`Remove skill ${t} for ${scope}`}
                className="grid h-3 w-3 place-items-center rounded text-accent-soft/80 hover:text-accent-soft"
              >
                <X size={9} />
              </button>
            </span>
          ))}
        </div>
      )}
      <input
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.nativeEvent.isComposing || e.keyCode === 229) return;
          if (e.key === "Enter") {
            e.preventDefault();
            add();
          }
        }}
        placeholder="skill name, then Enter"
        aria-label={`Add a skill for ${scope}`}
        className="field text-xs"
      />
    </div>
  );
}

function KnobFields({
  others,
  self,
  workspaceRoot,
  setWorkspaceRoot,
  contextFrom,
  setContextFrom,
  scriptCommand,
  setScriptCommand,
  scriptTimeout,
  setScriptTimeout,
  scriptCwd,
  setScriptCwd,
  skipMemory,
  setSkipMemory,
  sendFiles,
  setSendFiles,
  sendFilesOff = null,
}: {
  others: string[];
  self: string;
  workspaceRoot: string;
  setWorkspaceRoot: (v: string) => void;
  contextFrom: string;
  setContextFrom: (v: string) => void;
  scriptCommand: string;
  setScriptCommand: (v: string) => void;
  scriptTimeout: string;
  setScriptTimeout: (v: string) => void;
  scriptCwd: string;
  setScriptCwd: (v: string) => void;
  skipMemory: boolean;
  setSkipMemory: (v: boolean) => void;
  sendFiles: boolean;
  setSendFiles: (v: boolean) => void;
  /** 10-c review 3: why the box is off and cannot be ticked (a schedule set
   *  to "Don't notify"), or null. */
  sendFilesOff?: string | null;
}) {
  // A schedule cannot chain to itself (the daemon 422s); a stored pick that
  // names a deleted schedule still renders so it can be cleared.
  const choices = Array.from(new Set([...others.filter((n) => n && n !== self), contextFrom].filter(Boolean)));
  // v1.316.0: its own ids — KnobFields renders in the add form AND the editor.
  const fid = useId();
  const folderPicker = useFolderPicker({
    folder: workspaceRoot.trim() || null,
    onPick: setWorkspaceRoot,
    testId: `${fid}-folder-picker`,
  });
  return (
    <>
      <div>
        <label htmlFor={`${fid}-folder`} className="mb-1 block text-[10px] uppercase tracking-[0.12em] text-zinc-500">
          Folder
        </label>
        <div className="flex items-center gap-1.5">
          <input
            id={`${fid}-folder`}
            value={workspaceRoot}
            onChange={(e) => setWorkspaceRoot(e.target.value)}
            placeholder="C:\\Users\\you\\Documents\\reports"
            aria-label="Folder"
            className="field min-w-0 flex-1 font-mono text-xs"
          />
          {/* v1.449.0 (Wave D): the shared picker (Windows' own in the
              desktop app), never a typed path alone. */}
          <button
            type="button"
            onClick={() => void folderPicker.choose()}
            disabled={folderPicker.asking}
            data-testid="schedule-folder-choose"
            className="btn-ghost shrink-0 px-2 py-1 text-xs"
          >
            {CHOOSE_FOLDER_WORDS}
          </button>
        </div>
        {folderPicker.dialog}
        <div className="mt-1 text-[11px] text-zinc-600">
          The agent runs in that folder; a rules file AGENTS.md or .ironjarvis.md in that
          folder loads.
        </div>
      </div>
      <div>
        <label htmlFor={`${fid}-context`} className="mb-1 block text-[10px] uppercase tracking-[0.12em] text-zinc-500">
          Use the result of
        </label>
        <select
          id={`${fid}-context`}
          aria-label="Use the result of"
          value={contextFrom}
          onChange={(e) => setContextFrom(e.target.value)}
          className="field text-xs"
        >
          <option value="">Nothing — start fresh</option>
          {choices.map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
        </select>
        <div className="mt-1 text-[11px] text-zinc-600">
          That schedule&apos;s last result is handed to this run.
        </div>
      </div>
      <div>
        <label htmlFor={`${fid}-script`} className="mb-1 block text-[10px] uppercase tracking-[0.12em] text-zinc-500">
          Pre-run script
        </label>
        <input
          id={`${fid}-script`}
          value={scriptCommand}
          onChange={(e) => setScriptCommand(e.target.value)}
          placeholder="git pull"
          aria-label="Pre-run command"
          className="field font-mono text-xs"
        />
        <div className="mt-1.5 grid grid-cols-2 gap-2">
          <input
            type="number"
            min={1}
            max={120}
            value={scriptTimeout}
            onChange={(e) => setScriptTimeout(e.target.value)}
            placeholder="timeout s (≤ 120)"
            aria-label="Pre-run timeout (seconds)"
            className="field text-xs"
          />
          {/* The daemon accepts exactly two places (scheduling/knobs.SCRIPT_CWDS):
              the run's workspace or the app home — never a free path. */}
          <select
            value={scriptCwd}
            onChange={(e) => setScriptCwd(e.target.value)}
            aria-label="Pre-run folder"
            className="field text-xs"
          >
            <option value="">Run in the task&apos;s folder (workspace)</option>
            <option value="workspace">workspace</option>
            <option value="home">Iron Jarvis home</option>
          </select>
        </div>
        <div className="mt-1 text-[11px] text-zinc-600">
          Runs before the agent, under the shell tool&apos;s confinement; its output is
          handed to the run.
        </div>
      </div>
      <label className="flex items-center gap-2 text-xs text-zinc-300">
        <input
          type="checkbox"
          checked={skipMemory}
          onChange={(e) => setSkipMemory(e.target.checked)}
          aria-label="Skip memory"
          className="accent-current"
        />
        Skip memory — no lessons or memory are injected into this run
      </label>
      {/* 10-c: off unless ticked; the daemon's one door holds the caps.
          Review 3: off, and saying why, on a schedule set to "Don't notify". */}
      <label className="flex items-start gap-2 text-xs text-zinc-300">
        <input
          type="checkbox"
          checked={sendFiles && !sendFilesOff}
          disabled={!!sendFilesOff}
          onChange={(e) => setSendFiles(e.target.checked)}
          aria-label={SEND_FILES_LABEL}
          aria-describedby={sendFilesOff ? `${fid}-send-files-off` : undefined}
          className="mt-0.5 shrink-0 accent-current"
        />
        <span className="min-w-0 break-words">
          {SEND_FILES_LABEL}
          {sendFilesOff ? (
            <span
              id={`${fid}-send-files-off`}
              data-testid="schedule-send-files-off"
              className="block text-[11px] text-zinc-500"
            >
              {sendFilesOff}
            </span>
          ) : (
            <span className="block text-[11px] text-zinc-600">{SEND_FILES_HELP}</span>
          )}
        </span>
      </label>
    </>
  );
}

/** Edit one schedule (v1.299.0): name, trigger, task text and the knobs, sent
 *  as ONE PATCH /schedules/{name} — top-level name/cron/run_at/interval_seconds,
 *  `payload_set` for knobs set, `payload_unset` for knobs cleared. Only what
 *  changed is sent; nothing changed = nothing sent. */
function ScheduleEditor({
  schedule,
  others,
  agents = [],
  agentName = (a: string) => a,
  onClose,
  onSaved,
}: {
  schedule: Schedule;
  others: string[];
  /** v1.449.0: who may run it (built-in + custom), the add form's list. */
  agents?: string[];
  agentName?: (a: string) => string;
  onClose: () => void;
  onSaved: (msg: string) => void;
}) {
  const was = knobsOf(schedule);
  const fid = useId(); // v1.316.0: ties the editor's labels
  const tt = (schedule.trigger_type ?? "").toLowerCase();
  const isOnce = tt === "date" || (!schedule.cron && !!schedule.run_at);
  const isInterval = tt === "interval" || (!schedule.cron && !!schedule.interval_seconds);
  const name = schedule.name;
  const [cron, setCron] = useState(schedule.cron ?? "");
  // v1.449.0 (Wave D item 35): the stored cron is READ BACK into plain
  // choices — how often, the time, the days — and written again from them
  // (lib/scheduleCron). A cron that reader cannot name is "Custom schedule
  // (advanced)", its string in a fold; the user never has to read one.
  const readPlan = parseCron(schedule.cron ?? "");
  const [plan, setPlan] = useState<CronPlan>(
    readPlan ?? { kind: "daily", everyMinutes: 15, minute: 0, hour: 9, days: [1, 2, 3, 4, 5], dayOfMonth: 1 },
  );
  const [repeatKind, setRepeatKind] = useState<RepeatKind | "custom">(readPlan ? readPlan.kind : "custom");
  const [agent, setAgent] = useState(scheduleAgent(schedule));
  const agentChoices = Array.from(new Set([...agents, agent].filter(Boolean)));
  // An untouched plan keeps the stored spelling (1,2,3,4,5 is not rewritten
  // to 1-5 by just opening and saving): only a changed choice sends a cron.
  const untouched =
    !!readPlan && repeatKind === readPlan.kind && JSON.stringify(plan) === JSON.stringify(readPlan);
  const effectiveCron = repeatKind === "custom" ? cron : untouched ? (schedule.cron ?? "") : buildCron(plan);
  const setPlanPart = (part: Partial<CronPlan>) => setPlan((p) => ({ ...p, ...part }));
  const [runAt, setRunAt] = useState("");
  const [intervalSeconds, setIntervalSeconds] = useState(
    schedule.interval_seconds ? String(schedule.interval_seconds) : "",
  );
  const [task, setTask] = useState(was.task);
  const [skills, setSkills] = useState<string[]>(was.skills);
  const [workspaceRoot, setWorkspaceRoot] = useState(was.workspace_root);
  const [contextFrom, setContextFrom] = useState(was.context_from);
  const [scriptCommand, setScriptCommand] = useState(was.script?.command ?? "");
  const [scriptTimeout, setScriptTimeout] = useState(
    was.script?.timeout_s ? String(was.script.timeout_s) : "",
  );
  const [scriptCwd, setScriptCwd] = useState(was.script?.cwd ?? "");
  const [skipMemory, setSkipMemory] = useState(was.skip_memory);
  const [sendFiles, setSendFiles] = useState(was.send_files);
  // 10-c review 3: a schedule set to "Don't notify" sends no files either.
  const silent = silenced(schedule);
  const savingRef = useRef(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (savingRef.current) return;
    const body = editBody(schedule, {
      name,
      cron: isOnce || isInterval ? "" : effectiveCron,
      runAt: isOnce ? runAt : "",
      intervalSeconds: isInterval ? intervalSeconds : "",
      task,
      agent: schedule.kind === "task" ? agent : undefined,
      skills,
      workspaceRoot,
      contextFrom,
      scriptCommand,
      scriptTimeout,
      scriptCwd,
      skipMemory,
      sendFiles: sendFiles && !silent,
    });
    if (Object.keys(body).length === 0) {
      onClose();
      return;
    }
    savingRef.current = true;
    setSaving(true);
    setError(null);
    try {
      await patch(`/schedules/${encodeURIComponent(schedule.name)}`, body);
      onSaved(`Schedule "${schedule.name}" updated.`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setError("This version of Iron Jarvis cannot edit schedules yet — update it, or delete and re-add the schedule.");
      } else {
        setError(err instanceof ApiError ? err.message : String(err));
      }
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  }

  return (
    <Modal
      label={`Edit schedule ${schedule.name}`}
      onClose={onClose}
      busy={saving}
      className="w-full max-w-lg"
      testId="schedule-editor"
    >
      <header className="flex shrink-0 items-center gap-2 border-b hairline px-4 py-3">
        <Pencil size={14} className="text-accent-soft" aria-hidden />
        <h2 className="text-[13px] font-semibold tracking-wide text-zinc-100">
          Edit “{schedule.name}”
        </h2>
      </header>
      <form onSubmit={save} className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4">
        <div>
          <label htmlFor={`${fid}-name`} className="mb-1 block text-[10px] uppercase tracking-[0.12em] text-zinc-500">
            Name
          </label>
          <input
            id={`${fid}-name`}
            value={name}
            readOnly
            aria-label="Schedule name"
            title="The name is the schedule's key — delete and re-add to rename it"
            className="field text-sm opacity-70"
          />
        </div>
        {isOnce ? (
          <div>
            <label htmlFor={`${fid}-runat`} className="mb-1 block text-[10px] uppercase tracking-[0.12em] text-zinc-500">
              Run at
            </label>
            <input
              id={`${fid}-runat`}
              type="datetime-local"
              value={runAt}
              onChange={(e) => setRunAt(e.target.value)}
              aria-label="Run at"
              className="field text-sm"
            />
            <div className="mt-1 text-[11px] text-zinc-600">
              Currently {schedule.run_at ? new Date(schedule.run_at).toLocaleString() : "—"}; leave
              empty to keep it.
            </div>
          </div>
        ) : isInterval ? (
          <div>
            <label htmlFor={`${fid}-interval`} className="mb-1 block text-[10px] uppercase tracking-[0.12em] text-zinc-500">
              Every (seconds)
            </label>
            <input
              id={`${fid}-interval`}
              type="number"
              min={1}
              value={intervalSeconds}
              onChange={(e) => setIntervalSeconds(e.target.value)}
              aria-label="Interval seconds"
              className="field text-sm"
            />
          </div>
        ) : (
          <div className="space-y-2">
            <div>
              <label htmlFor={`${fid}-repeat`} className="mb-1 block text-[10px] uppercase tracking-[0.12em] text-zinc-500">
                Repeat
              </label>
              <select
                id={`${fid}-repeat`}
                aria-label="Repeat"
                value={repeatKind}
                onChange={(e) => {
                  const v = e.target.value as RepeatKind | "custom";
                  setRepeatKind(v);
                  if (v === "custom") setCron(buildCron(plan));
                  else setPlanPart({ kind: v });
                }}
                data-testid="schedule-editor-repeat"
                className="field text-sm"
              >
                {REPEAT_KINDS.map((k) => (
                  <option key={k.kind} value={k.kind}>
                    {k.label}
                  </option>
                ))}
                <option value="custom">{CUSTOM_SCHEDULE_WORDS}</option>
              </select>
            </div>
            {repeatKind === "minutes" && (
              <div>
                <label htmlFor={`${fid}-every`} className="mb-1 block text-[11px] font-medium text-zinc-400">
                  Every (minutes)
                </label>
                <input
                  id={`${fid}-every`}
                  type="number"
                  min={2}
                  max={59}
                  value={plan.everyMinutes}
                  onChange={(e) => {
                    const n = Math.round(Number(e.target.value));
                    if (Number.isFinite(n)) setPlanPart({ everyMinutes: Math.min(59, Math.max(2, n)) });
                  }}
                  aria-label="Every (minutes)"
                  className="field w-28 text-sm"
                />
              </div>
            )}
            {repeatKind === "hourly" && (
              <div>
                <label htmlFor={`${fid}-minute`} className="mb-1 block text-[11px] font-medium text-zinc-400">
                  Minutes past the hour
                </label>
                <input
                  id={`${fid}-minute`}
                  type="number"
                  min={0}
                  max={59}
                  value={plan.minute}
                  onChange={(e) => {
                    const n = Math.round(Number(e.target.value));
                    if (Number.isFinite(n)) setPlanPart({ minute: Math.min(59, Math.max(0, n)) });
                  }}
                  aria-label="Minutes past the hour"
                  className="field w-28 text-sm"
                />
              </div>
            )}
            {(repeatKind === "daily" || repeatKind === "weekly" || repeatKind === "monthly") && (
              <div>
                <label htmlFor={`${fid}-time`} className="mb-1 block text-[11px] font-medium text-zinc-400">
                  Time
                </label>
                <input
                  id={`${fid}-time`}
                  type="time"
                  value={timeValue(plan)}
                  onChange={(e) => {
                    const t = readTime(e.target.value);
                    if (t) setPlanPart(t);
                  }}
                  aria-label="Time"
                  className="field w-36 text-sm"
                />
              </div>
            )}
            {repeatKind === "weekly" && (
              <fieldset data-testid="schedule-editor-days">
                <legend className="mb-1 block text-[11px] font-medium text-zinc-400">Days</legend>
                <div className="flex flex-wrap gap-1.5">
                  {DAY_ORDER.map((day) => {
                    const on = plan.days.includes(day);
                    return (
                      <label key={day} className="flex items-center gap-1 text-xs text-zinc-300">
                        <input
                          type="checkbox"
                          checked={on}
                          aria-label={DAY_WORDS[day]}
                          // Never no day: the last one ticked stays ticked.
                          disabled={on && plan.days.length === 1}
                          onChange={() =>
                            setPlanPart({
                              days: on ? plan.days.filter((d) => d !== day) : [...plan.days, day].sort((a, b) => a - b),
                            })
                          }
                        />
                        {DAY_WORDS[day]}
                      </label>
                    );
                  })}
                </div>
              </fieldset>
            )}
            {repeatKind === "monthly" && (
              <div>
                <label htmlFor={`${fid}-dom`} className="mb-1 block text-[11px] font-medium text-zinc-400">
                  Day of the month
                </label>
                <input
                  id={`${fid}-dom`}
                  type="number"
                  min={1}
                  max={31}
                  value={plan.dayOfMonth}
                  onChange={(e) => {
                    const n = Math.round(Number(e.target.value));
                    if (Number.isFinite(n)) setPlanPart({ dayOfMonth: Math.min(31, Math.max(1, n)) });
                  }}
                  aria-label="Day of the month"
                  className="field w-28 text-sm"
                />
              </div>
            )}
            {repeatKind !== "custom" && (
              <div data-testid="schedule-editor-plan" className="text-[11px] text-zinc-500">
                {planWords(plan)}
              </div>
            )}
            {repeatKind === "minute" && (
              <div data-testid="schedule-editor-every-minute-warning">
                <WarnNote>{EVERY_MINUTE_WARNING}</WarnNote>
              </div>
            )}
            {repeatKind === "custom" && (
              <details data-testid="schedule-editor-custom" open={!readPlan}>
                <summary className="cursor-pointer text-[11px] text-zinc-500 hover:text-zinc-300">
                  The schedule as stored (advanced)
                </summary>
                <div className="mt-2">
                  <label htmlFor={`${fid}-cron`} className="mb-1 block text-[11px] font-medium text-zinc-400">
                    Cron expression
                  </label>
                  <input
                    id={`${fid}-cron`}
                    value={cron}
                    onChange={(e) => setCron(e.target.value)}
                    aria-label="Cron expression"
                    className="field font-mono text-sm"
                  />
                  <div className="mt-1 font-mono text-[11px] text-zinc-600">
                    min hour day month weekday{CRON_TO_LABEL.get(cron.trim()) ? ` · ${CRON_TO_LABEL.get(cron.trim())}` : ""}
                  </div>
                </div>
              </details>
            )}
          </div>
        )}
        {schedule.kind === "task" && (
          <>
            <div>
              <label htmlFor={`${fid}-task`} className="mb-1 block text-[10px] uppercase tracking-[0.12em] text-zinc-500">
                The task
              </label>
              <textarea
                id={`${fid}-task`}
                value={task}
                onChange={(e) => setTask(e.target.value)}
                rows={3}
                aria-label="Task text"
                className="field resize-y text-sm leading-relaxed"
              />
            </div>
            <div>
              <label htmlFor={`${fid}-agent`} className="mb-1 block text-[11px] font-medium text-zinc-400">
                Who runs it
              </label>
              <select
                id={`${fid}-agent`}
                aria-label="Agent"
                value={agent}
                onChange={(e) => setAgent(e.target.value)}
                data-testid="schedule-editor-agent"
                className="field text-sm"
              >
                {agentChoices.map((a) => (
                  <option key={a} value={a}>
                    {agentName(a)}
                  </option>
                ))}
              </select>
            </div>
            <SkillChips value={skills} onChange={setSkills} scope={schedule.name} testId="edit-skills" />
            <KnobFields
              others={others}
              self={schedule.name}
              workspaceRoot={workspaceRoot}
              setWorkspaceRoot={setWorkspaceRoot}
              contextFrom={contextFrom}
              setContextFrom={setContextFrom}
              scriptCommand={scriptCommand}
              setScriptCommand={setScriptCommand}
              scriptTimeout={scriptTimeout}
              setScriptTimeout={setScriptTimeout}
              scriptCwd={scriptCwd}
              setScriptCwd={setScriptCwd}
              skipMemory={skipMemory}
              setSkipMemory={setSkipMemory}
              sendFiles={sendFiles}
              setSendFiles={setSendFiles}
              sendFilesOff={silent ? SEND_FILES_SILENT_WORDS : null}
            />
          </>
        )}
        {error && <ErrorNote>{error}</ErrorNote>}
        <footer className="flex items-center justify-end gap-2 border-t hairline pt-3">
          <button type="button" onClick={onClose} disabled={saving} className="btn-ghost py-1.5 text-xs">
            Cancel
          </button>
          <button type="submit" disabled={saving} data-testid="schedule-editor-save" className="btn-accent py-1.5 text-xs">
            {saving ? <LoaderInline label="Saving…" /> : "Save changes"}
          </button>
        </footer>
      </form>
    </Modal>
  );
}
