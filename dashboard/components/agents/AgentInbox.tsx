"use client";

/**
 * An agent's INBOX (v1.296.0) — give an agent a job and the job waits for it.
 *
 * Until now "Give work" meant "start a session this second": a busy or paused
 * agent either refused or ran the job on top of what it was already doing.
 * The daemon now keeps a queue per assignee (`GET /agents/{name}/inbox`), and
 * this panel is where that queue is READ and FED: a health line (when it
 * last ran, how it went), what is running, what is waiting, what is blocked
 * and needs a decision, and what it did recently — with a composer on top
 * that posts a new assignment to `POST /assignments`.
 *
 * It polls (8 s, paused while the window is hidden — `usePolledApi`) and
 * refetches the moment an `assignment.*` event lands for this assignee, so a
 * job that starts, finishes or blocks shows up without waiting out the poll.
 *
 * An OLDER DAEMON has no inbox route: the GET 404s and the whole panel
 * renders nothing — the agents room looks exactly as it did in v1.295.0.
 *
 * `AssignmentRow` is exported: the project page's "Assignments" list
 * (`ProjectTasks`) draws the same row, so a queued job looks the same from
 * both ends.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { Send } from "lucide-react";
import { ApiError, post } from "@/lib/api";
import { useApi, usePolledApi } from "@/lib/useApi";
import { useEvents } from "@/lib/useEvents";
import type {
  AgentHealth,
  AgentInboxView,
  Assignment,
  AssignmentForecast,
  AssignmentStatus,
  Project,
} from "@/lib/types";
import { Badge, ErrorNote, LoaderInline, SuccessNote } from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { outcomeWords, statusWords } from "@/lib/statusWords";
import { timeAgo } from "@/lib/format";
import { agentLabel } from "@/lib/agentWorlds";
import { COMPOSER_CARD_EDGE, composerChipClass } from "@/lib/composerChips";
import { ROW_BTN, SECTION_LABEL, SUB_LABEL, primaryBtn } from "./teamLook";
import { WHERE_HERE, WHERE_LABEL, heldLead, ranOnWords, whereOptions, whereWords } from "@/lib/whereItRuns";

/** The composer's three priorities → the wire's -10..10 scale. */
export const PRIORITY_OPTIONS = [
  { label: "Low", value: -5 },
  { label: "Normal", value: 0 },
  { label: "High", value: 5 },
] as const;

/** Builtins the daemon REFUSES as an assignee: the supervisor (its base type)
 *  and any builtin whose definition carries `delegate` — today supervisor and
 *  planner. A coordinator is handed a queue of its own, never a place in one.
 *  Guide and the rest stay offered. */
export const COORDINATOR_BUILTINS: ReadonlySet<string> = new Set(["supervisor", "planner"]);

/** Can this roster name take a queued job? "custom:<slug>" always; a builtin
 *  unless it is a coordinator. (Remotes and the Team sentinel are judged by
 *  the callers — they are not roster assignees at all.) */
export function canBeAssignee(name: string): boolean {
  if (name.startsWith("custom:")) return true;
  return !COORDINATOR_BUILTINS.has(name);
}

/** The shown name: "custom:analyst" → "analyst". Builtins are bare already.
 *  Local on purpose — importing RosterStrip's `bareName` would drag the
 *  rail (and framer-motion) into the project page's chunk. */
export function bareAssignee(name: string): string {
  return name.startsWith("custom:") ? name.slice("custom:".length) : name;
}

/** v1.316.0 (UX wave 4, agent names): the assignee as a NAME inside a
 *  sentence or placeholder, where CSS `capitalize` cannot reach. A roster
 *  name with no "custom:"/"remote:" prefix is a built-in (that prefix IS the
 *  daemon's own marker — no list kept here), so "file_manager" reads "File
 *  manager"; a custom agent keeps the name the user typed. Display only: the
 *  POSTed assignee stays the raw roster name. */
export function assigneeLabel(name: string): string {
  return agentLabel(bareAssignee(name), { builtin: !name.includes(":") });
}

/** v1.316.0: the CSS casing for an inline name — a built-in is title-cased
 *  ("Builder"); a custom or remote name reads exactly as typed (no
 *  `capitalize`, so "ledger-checker" never shows as "Ledger-checker"). The
 *  TEXT stays the bare id either way. */
function nameCase(name: string): string {
  return name.includes(":") ? "" : "capitalize";
}

/** The sentence every "Queue" surface says after a successful POST.
 *  v1.329.0: two plain sentences (it read "Queued for X — it runs when…"). */
export function queuedSentence(assignee: string): string {
  const shown = assigneeLabel(assignee);
  return `Queued for ${shown}. It runs when ${shown} is free.`;
}

/** A row's one-line title: the daemon's `title`, else the task's first line. */
export function assignmentTitle(a: Assignment): string {
  if (a.title && a.title.trim()) return a.title.trim();
  const first = (a.task ?? "").split(/\r?\n/)[0]?.trim() ?? "";
  return first.length > 90 ? `${first.slice(0, 90)}…` : first || "Untitled task";
}

/** The priority badge word for a queued row, or null for Normal. */
export function priorityLabel(priority: number): "high" | "low" | null {
  if (typeof priority !== "number" || !Number.isFinite(priority)) return null;
  if (priority > 0) return "high";
  if (priority < 0) return "low";
  return null;
}

/** Which buttons a row offers, by status. Cancel while it can still be
 *  stopped; Unblock only for a blocked row; Retry for one that failed or
 *  was cancelled (the daemon mints a NEW row for a retry) — and (v1.503.0,
 *  north-star 3.4) for a done row whose run fell short (`outcome`). */
export function rowActions(
  status: AssignmentStatus,
  outcome?: string | null,
): {
  cancel: boolean;
  unblock: boolean;
  retry: boolean;
} {
  return {
    cancel: status === "queued" || status === "claimed" || status === "running" || status === "blocked",
    unblock: status === "blocked",
    retry: status === "failed" || status === "cancelled" || (status === "done" && fellShort(outcome)),
  };
}

/** Next leaps 46-b: the look ahead a row carries (the daemon's
 *  `assignments/store.as_dict`), or null — an older daemon sends none. */
export function rowForecast(a: Assignment): AssignmentForecast | null {
  const f = a.forecast as AssignmentForecast | null | undefined;
  return f && typeof f.words === "string" && f.words.trim() ? f : null;
}

/** 46-b: the presses on a queued row held for its account (the owner's,
 *  never automatic): Start anyway always; Wait for the reset only when the
 *  reset time is known (with none there is nothing to wait for). */
export function forecastPresses(a: Assignment): { anyway: boolean; wait: boolean } {
  const f = rowForecast(a);
  const asks = a.status === "queued" && !!f?.held && !f.choice;
  return { anyway: asks, wait: asks && !!f?.resets_at };
}

/** A done row's verdict that is not "done" (statusWords' OUTCOME table). */
function fellShort(outcome: string | null | undefined): boolean {
  return outcomeWords(outcome) !== null;
}

/** v1.503.0 (north-star 3.4): the ledger's verdict a done row carries (the
 *  daemon's `assignments/store.as_dict`); absent from an older daemon. */
function rowOutcome(a: Assignment): string | null {
  const v = (a as Assignment & { outcome?: unknown }).outcome;
  return typeof v === "string" && v.trim() ? v.trim() : null;
}

export type HealthTone = "green" | "amber" | "red" | "slate";

/**
 * The health line, in words, plus the dot's tone. v1.329.0: the parts are
 * joined with the app's quiet " · " (as a project's counts line is), never a
 * dash aside.
 *   "Never ran"                                 (slate)
 *   "Last ran 12m ago · completed"              (green)
 *   "Last ran 12m ago · needs you"              (amber)
 *   "Last ran 12m ago · failed: <last_error>"   (red)
 */
export function healthLine(h: AgentHealth | null | undefined): { text: string; tone: HealthTone } {
  if (!h || !h.last_run_at) return { text: "Never ran", tone: "slate" };
  const when = `Last ran ${timeAgo(h.last_run_at)}`;
  const outcome = String(h.last_outcome ?? "").toLowerCase();
  if (outcome === "failed" || outcome === "error") {
    return { text: `${when} · failed: ${h.last_error || "no error recorded"}`, tone: "red" };
  }
  if (outcome === "needs_you" || outcome === "completed_with_failures" || outcome === "did_nothing") {
    return { text: `${when} · ${outcome.replace(/_/g, " ")}`, tone: "amber" };
  }
  return { text: `${when} · ${outcome ? outcome.replace(/_/g, " ") : "completed"}`, tone: "green" };
}

/** The dot beside the health line: tone tokens, so a light theme re-inks it. */
const HEALTH_DOT: Record<HealthTone, string> = {
  green: "bg-tone-success",
  amber: "bg-tone-warn",
  red: "bg-tone-danger",
  slate: "bg-zinc-500",
};

function errText(err: unknown): string {
  return err instanceof ApiError ? err.message : String(err);
}

/* -------------------------------------------------------------------- row --- */

/**
 * One assignment, the same from the inbox and from a project: status chip,
 * title, priority (queued rows), the held / blocked reason, the session
 * link once there is one, and the actions its status allows. Every action
 * POSTs and then asks the owner to refetch — the row never guesses at the
 * daemon's new state.
 */
export function AssignmentRow({
  assignment: a,
  onChanged,
  showAssignee = false,
}: {
  assignment: Assignment;
  onChanged: () => void;
  /** On a project's list the assignee is the fact that varies per row. */
  showAssignee?: boolean;
}) {
  const [busy, setBusy] = useState<"cancel" | "unblock" | "retry" | "anyway" | "wait" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);
  const genRef = useRef(0);
  const mountedRef = useRef(true);
  const prevIdRef = useRef(a.id);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevIdRef.current === a.id) return;
    prevIdRef.current = a.id;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(null);
    setError(null);
  }, [a.id]);
  const outcome = rowOutcome(a);
  const short = a.status === "done" && fellShort(outcome);
  const actions = rowActions(a.status, outcome);
  const prio = a.status === "queued" ? priorityLabel(a.priority) : null;
  // v1.352.0 (G17): the row's state in the ONE table's words and tone —
  // "Queued", "Working" (claimed or running), "Done", "Failed", "Needs you"
  // (blocked), "Stopped" (slate, not a failure's red) — never the raw id.
  // v1.503.0 (north-star 3.4, D12): a done row reads its run's verdict —
  // "Needs you" / "Part failed" / "Did nothing" — never "Done" over a job
  // that fell short.
  const state = statusWords(a.status, outcome);
  // Next leaps 46-b: which account it starts on, and the two presses on a
  // row held for its account.
  const forecast = rowForecast(a);
  const presses = forecastPresses(a);

  async function answer(choice: "anyway" | "wait") {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    const mine = genRef.current;
    setBusy(choice);
    setError(null);
    try {
      await post(`/assignments/${encodeURIComponent(a.id)}/forecast`, { choice });
      if (!mountedRef.current || genRef.current !== mine) return;
      onChanged();
    } catch (err) {
      if (!mountedRef.current || genRef.current !== mine) return;
      setError(errText(err));
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(null);
      }
    }
  }

  async function act(kind: "cancel" | "unblock" | "retry") {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    const mine = genRef.current;
    setBusy(kind);
    setError(null);
    try {
      await post(`/assignments/${encodeURIComponent(a.id)}/${kind}`);
      if (!mountedRef.current || genRef.current !== mine) return;
      onChanged();
    } catch (err) {
      if (!mountedRef.current || genRef.current !== mine) return;
      setError(errText(err));
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(null);
      }
    }
  }

  return (
    <li
      data-testid={`inbox-${a.status}-${a.id}`}
      className="px-1 py-1.5"
    >
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <Badge variant="calm" value={state.word} tone={state.tone} keepCase />
        {/* 46-b review 5: a minimum width, so at a phone's width the row's
            presses wrap to the next line instead of squeezing the task's
            title to a few letters. */}
        <span
          className="min-w-[9rem] flex-1 truncate text-[13px] text-zinc-200"
          title={a.task}
        >
          {showAssignee && (
            <span className="mr-1.5 text-zinc-500">{bareAssignee(a.assignee)} ·</span>
          )}
          {assignmentTitle(a)}
        </span>
        {prio && (
          <span
            data-testid={`inbox-priority-${a.id}`}
            className={`shrink-0 text-[11px] font-medium ${
              prio === "high" ? "text-tone-warn" : "text-zinc-500"
            }`}
          >
            {prio}
          </span>
        )}
        {a.coalesced_count > 0 && (
          <span
            className="shrink-0 text-[11px] text-zinc-500"
            title="The same task was asked for again while this one waited"
          >
            ×{a.coalesced_count + 1}
          </span>
        )}
        {a.session_id && (
          <Link
            href={`/sessions/${encodeURIComponent(a.session_id)}`}
            className="shrink-0 text-[12px] text-accent-soft transition-colors hover:text-accent"
          >
            session →
          </Link>
        )}
        <span className="shrink-0 text-[11px] tabular-nums text-zinc-500">
          {timeAgo(a.updated_at ?? a.created_at)}
        </span>
        {/* v1.329.0: the row's actions are ghosts (no border), each in the
            tone of what it does, filling on hover. */}
        {presses.anyway && (
          <button
            type="button"
            data-testid={`inbox-start-anyway-${a.id}`}
            onClick={() => void answer("anyway")}
            disabled={busy !== null}
            className={`${ROW_BTN} text-accent-soft`}
          >
            Start anyway
          </button>
        )}
        {presses.wait && (
          <button
            type="button"
            data-testid={`inbox-wait-reset-${a.id}`}
            onClick={() => void answer("wait")}
            disabled={busy !== null}
            className={`${ROW_BTN} text-zinc-400`}
          >
            Wait for the reset
          </button>
        )}
        {actions.unblock && (
          <button
            type="button"
            data-testid={`inbox-unblock-${a.id}`}
            onClick={() => void act("unblock")}
            disabled={busy !== null}
            className={`${ROW_BTN} text-tone-success`}
          >
            {busy === "unblock" ? "Unblocking…" : "Unblock"}
          </button>
        )}
        {actions.retry && (
          <button
            type="button"
            data-testid={`inbox-retry-${a.id}`}
            onClick={() => void act("retry")}
            disabled={busy !== null}
            className={`${ROW_BTN} text-accent-soft`}
          >
            {busy === "retry" ? "Retrying…" : "Retry"}
          </button>
        )}
        {actions.cancel && (
          <button
            type="button"
            data-testid={`inbox-cancel-${a.id}`}
            onClick={() => void act("cancel")}
            disabled={busy !== null}
            className={`${ROW_BTN} text-zinc-400 hover:text-tone-danger`}
          >
            {busy === "cancel" ? "Cancelling…" : "Cancel"}
          </button>
        )}
      </div>
      {a.held_reason && a.status === "queued" && (
        <p data-testid={`inbox-held-${a.id}`} className="mt-0.5 text-[12px] text-tone-warn">
          {heldLead(a.where, a.held_reason)}: {a.held_reason}
        </p>
      )}
      {/* Next leaps 42-b: where it may run, where it ran, and what came home. */}
      {a.status === "queued" && whereWords(a.where, a.where_name) && (
        <p data-testid={`inbox-where-${a.id}`} className="mt-0.5 break-words text-[12px] text-zinc-500">
          {whereWords(a.where, a.where_name)}
        </p>
      )}
      {a.ran_on && (
        <p data-testid={`inbox-ran-on-${a.id}`} className="mt-0.5 break-words text-[12px] text-zinc-400">
          {ranOnWords(a.status, a.ran_on, a.last_error)}
        </p>
      )}
      {a.ran_on && a.result && (
        <p
          data-testid={`inbox-result-${a.id}`}
          className="mt-0.5 line-clamp-3 whitespace-pre-line break-words text-[12px] text-zinc-300"
          title={a.result}
        >
          {a.result}
        </p>
      )}
      {a.ran_on && (a.files?.length ?? 0) > 0 && (
        <ul data-testid={`inbox-files-${a.id}`} className="mt-0.5 space-y-0.5 text-[12px] text-zinc-400">
          {(a.files ?? []).map((f) => (
            <li key={f} className="break-all font-mono text-[11px]">
              {f}
            </li>
          ))}
        </ul>
      )}
      {forecast?.moved && (
        <p data-testid={`inbox-forecast-${a.id}`} className="mt-0.5 break-words text-[12px] text-zinc-400">
          {forecast.words}
        </p>
      )}
      {a.status === "blocked" && (
        <p data-testid={`inbox-blocked-reason-${a.id}`} className="mt-0.5 text-[12px] text-tone-danger">
          {a.blocked_reason || "Blocked. No reason was recorded."}
        </p>
      )}
      {a.status === "failed" && a.last_error && (
        <p className="mt-0.5 truncate text-[12px] text-tone-danger" title={a.last_error}>
          {a.last_error}
        </p>
      )}
      {short && a.last_error && (
        <p
          data-testid={`inbox-short-reason-${a.id}`}
          className="mt-0.5 truncate text-[12px] text-tone-warn"
          title={a.last_error}
        >
          {a.last_error}
        </p>
      )}
      {error && <p role="alert" className="mt-0.5 text-[12px] text-tone-danger">{error}</p>}
    </li>
  );
}

/* ----------------------------------------------------------------- inbox --- */

function Section({
  label,
  rows,
  onChanged,
}: {
  label: string;
  rows: Assignment[];
  onChanged: () => void;
}) {
  if (rows.length === 0) return null;
  return (
    <div>
      <div className={`mb-0.5 px-1 ${SUB_LABEL}`}>
        {label} · {rows.length}
      </div>
      <ul className="divide-y divide-white/[0.06] border-t hairline">
        {rows.map((a) => (
          <AssignmentRow key={a.id} assignment={a} onChanged={onChanged} />
        ))}
      </ul>
    </div>
  );
}

/** "Assign work": task, optional reason, priority, optional project →
 *  POST /assignments for this agent. */
function AssignComposer({
  name,
  onQueued,
  defaultProjectId = "",
}: {
  name: string;
  onQueued: () => void;
  /** v1.304.0: opened from a PROJECT room's seat, the work belongs to that
   *  project unless the user picks another. */
  defaultProjectId?: string;
}) {
  const bare = bareAssignee(name);
  const [task, setTask] = useState("");
  const [reason, setReason] = useState("");
  const [priority, setPriority] = useState("0");
  const [projectId, setProjectId] = useState(defaultProjectId);
  const [where, setWhere] = useState(WHERE_HERE);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const genRef = useRef(0);
  const mountedRef = useRef(true);
  const assignKey = `${name}\u0000${defaultProjectId ?? ""}`;
  const prevAssignKeyRef = useRef(assignKey);
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevAssignKeyRef.current === assignKey) return;
    prevAssignKeyRef.current = assignKey;
    genRef.current += 1;
    busyRef.current = false;
    setProjectId(defaultProjectId);
    setBusy(false);
    setNote(null);
    setError(null);
  }, [assignKey, defaultProjectId]);

  // The same live project list the job card offers (non-archived, by name).
  const { data: projData } = useApi<{ projects: Project[] }>("/projects");
  const projects = useMemo(
    () =>
      (projData?.projects ?? [])
        .filter((p) => p.status !== "archived")
        .sort((a, b) => a.name.localeCompare(b.name)),
    [projData],
  );
  // Next leaps 42-b: "Where it may run", offered only once a computer is paired.
  const { data: peerData } = useApi<{ peers?: { name?: unknown }[] }>("/peers");
  const whereChoices = useMemo(
    () =>
      whereOptions(
        (Array.isArray(peerData?.peers) ? peerData.peers : [])
          .map((p) => (typeof p?.name === "string" ? p.name : ""))
          .filter(Boolean),
      ),
    [peerData],
  );

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const t = task.trim();
    if (!t || busyRef.current || busy) return;
    busyRef.current = true;
    const mine = genRef.current;
    setBusy(true);
    setError(null);
    setNote(null);
    try {
      const body: Record<string, unknown> = {
        assignee: name,
        task: t,
        priority: Number(priority),
      };
      if (projectId) body.project_id = projectId;
      if (reason.trim()) body.reason = reason.trim();
      if (where !== WHERE_HERE) body.where = where;
      await post<{ assignment: Assignment; created: boolean }>("/assignments", body);
      if (!mountedRef.current || genRef.current !== mine) return;
      setTask("");
      setReason("");
      setNote(queuedSentence(name));
      onQueued();
    } catch (err) {
      if (!mountedRef.current || genRef.current !== mine) return;
      setError(errText(err));
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  const id = `inbox-${bare}`;
  const ready = !busy && Boolean(task.trim());
  return (
    // v1.329.0 (calm chat wave 9, K4): drawn like the mission composer on
    // the New task view. The box is the one card on the agent's screen, the
    // task field is borderless inside it, the reason, priority and project
    // are quiet chips on its bottom row, and "Queue for …" is the section's
    // one primary: quiet until there is a task, then the accent.
    <form onSubmit={submit} data-testid={`inbox-assign-${name}`} className="space-y-2">
      <label htmlFor={`${id}-task`} className={`block px-1 ${SUB_LABEL}`}>
        Assign work
      </label>
      <div
        data-testid={`inbox-assign-card-${name}`}
        className={`flex flex-col rounded-[20px] bg-ink-800 ${COMPOSER_CARD_EDGE}`}
      >
        <textarea
          id={`${id}-task`}
          value={task}
          onChange={(e) => setTask(e.target.value)}
          rows={2}
          placeholder={`What should ${assigneeLabel(name)} do next? It waits its turn.`}
          className="block max-h-60 min-h-[3.75rem] w-full resize-none rounded-t-[20px] bg-transparent px-4 pb-1 pt-3 text-[13px] leading-6 text-zinc-100 caret-accent placeholder:text-zinc-500 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent/40"
        />
        <div className="flex flex-wrap items-center gap-1 px-2 pb-2 pt-1">
          <input
            type="text"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            aria-label="Reason (optional)"
            placeholder="Reason (optional)"
            className={`${composerChipClass(Boolean(reason.trim()))} w-[11rem] min-w-0 bg-transparent placeholder:text-zinc-500 focus:bg-white/[0.04] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40`}
          />
          <select
            aria-label="Priority"
            value={priority}
            onChange={(e) => setPriority(e.target.value)}
            title="Priority"
            className={`${composerChipClass(priority !== "0")} cursor-pointer bg-transparent`}
          >
            {PRIORITY_OPTIONS.map((o) => (
              <option key={o.value} value={String(o.value)}>
                {o.label}
              </option>
            ))}
          </select>
          <select
            aria-label="Project (optional)"
            value={projectId}
            onChange={(e) => setProjectId(e.target.value)}
            title="The project this task belongs to"
            className={`${composerChipClass(Boolean(projectId))} max-w-[12rem] cursor-pointer truncate bg-transparent`}
          >
            <option value="">No project</option>
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
          {whereChoices.length > 0 && (
            <select
              aria-label={WHERE_LABEL}
              data-testid={`inbox-where-pick-${name}`}
              value={where}
              onChange={(e) => setWhere(e.target.value)}
              title={WHERE_LABEL}
              className={`${composerChipClass(where !== WHERE_HERE)} max-w-[12rem] cursor-pointer truncate bg-transparent`}
            >
              {whereChoices.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          )}
          <button
            type="submit"
            data-testid={`inbox-queue-${name}`}
            disabled={!ready}
            className={`ml-auto ${primaryBtn(ready)}`}
          >
            {busy ? (
              <LoaderInline label="Queueing…" />
            ) : (
              <>
                {/* v1.315.0: the name is title-cased by CSS (it sits under the
                    title-cased agent heading); the TEXT stays the raw id, so the
                    button's accessible name is unchanged. One inline wrapper so
                    the button's flex gap never splits "for" from the name. */}
                <Send size={13} />{" "}
                <span>
                  Queue for <span className={nameCase(name)}>{bare}</span>
                </span>
              </>
            )}
          </button>
        </div>
      </div>
      {note && <SuccessNote>{note}</SuccessNote>}
      {error && <ErrorNote>{error}</ErrorNote>}
    </form>
  );
}

const ASSIGNMENT_EVENTS = { types: ["assignment.*"] };

/**
 * `<AgentInbox name="builder" />` / `<AgentInbox name="custom:analyst" />` —
 * `name` is the ROSTER name, exactly as the daemon keys the queue.
 */
export function AgentInbox({ name, projectId }: { name: string; projectId?: string }) {
  const bare = bareAssignee(name);
  const path = `/agents/${encodeURIComponent(name)}/inbox`;
  const { data, error, reload } = usePolledApi<AgentInboxView>(path, 8000);

  // Refetch on the first unseen assignment.* event that concerns this
  // assignee (a requeue after a restart names no assignee, so it counts too).
  // v1.333.0: only assignment.* frames reach this window.
  const { events } = useEvents(60, ASSIGNMENT_EVENTS);
  const seenRef = useRef<string | null>(null);
  useEffect(() => {
    const hit = events.find((e) => {
      if (typeof e.type !== "string" || !e.type.startsWith("assignment.")) return false;
      if (e.type === "assignment.requeued") return true;
      return e.payload?.assignee === name;
    });
    if (!hit || hit.id === seenRef.current) return;
    seenRef.current = hit.id;
    reload();
  }, [events, name, reload]);

  // An older daemon (404) draws nothing; other initial load failures say so honestly.
  if (error && error.status === 404) return null;
  if (error && !data) {
    return (
      <section data-testid={`agent-inbox-${name}`} className="space-y-3 border-t hairline pt-4">
        <div className="flex items-center gap-2 px-1">
          <h3 className={SECTION_LABEL}>Inbox</h3>
        </div>
        <LoadFailedLine thing="Inbox" error={error} onRetry={reload} className="px-1 text-[12px] text-zinc-500" />
      </section>
    );
  }
  if (!data) return null;

  const inbox = data.inbox ?? { queued: [], claimed: [], running: [], blocked: [], recent: [] };
  const running = [...(inbox.running ?? []), ...(inbox.claimed ?? [])];
  const queued = inbox.queued ?? [];
  const blocked = inbox.blocked ?? [];
  const recent = (inbox.recent ?? []).slice(0, 10);
  const health = healthLine(data.health);
  const empty = running.length + queued.length + blocked.length + recent.length === 0;

  return (
    // v1.329.0: a plain section under a hairline with a quiet label, like
    // the New task view's sections; the composer inside is its one card.
    <section data-testid={`agent-inbox-${name}`} className="space-y-3 border-t hairline pt-4">
      <div className="flex items-center gap-2 px-1">
        <h3 className={SECTION_LABEL}>Inbox</h3>
        <p
          data-testid={`inbox-health-${name}`}
          data-tone={health.tone}
          className="ml-auto flex min-w-0 items-center gap-1.5 text-[12px] text-zinc-500"
          title={data.health?.last_error ?? undefined}
        >
          <span aria-hidden className={`h-1.5 w-1.5 shrink-0 rounded-full ${HEALTH_DOT[health.tone]}`} />
          <span className="truncate">{health.text}</span>
        </p>
      </div>

      <AssignComposer name={name} onQueued={reload} defaultProjectId={projectId ?? ""} />

      {empty ? (
        <p data-testid={`inbox-empty-${name}`} className="px-1 text-[12px] leading-relaxed text-zinc-500">
          {/* v1.315.0: CSS casing only. v1.329.0: two plain sentences. */}
          Nothing queued. Give <span className={nameCase(name)}>{bare}</span> a task above and it runs when{" "}
          <span className={nameCase(name)}>{bare}</span> is free.
        </p>
      ) : (
        <div className="space-y-3">
          <Section label="Running" rows={running} onChanged={reload} />
          <Section label="Queued" rows={queued} onChanged={reload} />
          <Section label="Blocked" rows={blocked} onChanged={reload} />
          <Section label="Recent" rows={recent} onChanged={reload} />
        </div>
      )}
    </section>
  );
}

export default AgentInbox;
