"use client";

// The workflow draft card (v1.120.0) — the moment a conversation crystallizes
// into a process. Chat's workflow_draft exit tool (or a thread's "Turn into
// workflow") produces a draft; this card renders its steps in-thread with the
// three decisions that matter: Save it, Run it once right now, or Open it in
// the editor. Running streams the run LIVE through the engine's
// workflow.step_started/step_completed events — each step chip lights up as
// its agent works, with a 2s run-record poll as the fallback/authority so a
// dropped socket can never leave the card lying about a finished run.
//
// v1.170.0 splits the RUN machinery (live narration + poll authority + the
// ask-gate answer box) into `useWorkflowRun`, shared with the exported
// `WorkflowRunChip` — the compact card chat renders when a reply payload
// carries `workflow_run` (the model ran a saved workflow via the tool) or the
// user starts one from the "+" menu. Two surfaces, ONE state machine: the
// chip must never disagree with the card about what "finished" means, so both
// read the shared WORKFLOW_RUN_TERMINAL set from lib/types.

import { useCallback, useContext, useEffect, useRef, useState } from "react";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import { useEvents } from "@/lib/useEvents";
import { useRouter } from "next/navigation";
import {
  Check,
  CircleAlert,
  ExternalLink,
  GitBranch,
  Loader2,
  Play,
  Save,
} from "lucide-react";

import { ApiError, get, post } from "@/lib/api";
import { WORKFLOW_RUN_TERMINAL } from "@/lib/types";
import { CompactChatContext, PENDING_WORKFLOW_KEY, WORKFLOWS_HREF, doorToMainWindow } from "@/lib/quickAnswer";
import type {
  IJEvent,
  WorkflowDraft,
  WorkflowRun,
  WorkflowStep,
} from "@/lib/types";
import {
  agentLabel,
  agentMeta,
  KIND_META,
  type StepKind,
} from "@/components/workflow/agents";
import {
  BLOCK_META,
  DEFAULT_MAX_ITEMS,
  EACH_COST_LINE,
  OTHERWISE_WORD,
  THEN_WORD,
  describeCondition,
  describeOver,
  eachHoldsAgent,
  isBlockKind,
} from "@/components/workflow/blocks";
import { WAIT_POLL_MS, WAITING_UNTIL, waitStepWords } from "@/components/workflow/wait";

/** A step whose kind this version does not know (a model's own word for
 *  it): said as it is, never shown as an Agent step. Saving it is refused by
 *  name. */
const UNKNOWN_STEP = {
  label: "Unknown step",
  chip: "border-tone-danger/30 bg-tone-danger/10 text-tone-danger",
};

/** 09-c: a Wait until step says what it waits for. */
const WAIT_KIND_DRAFT = "wait_until";

function knownKind(kind: string): boolean {
  return isBlockKind(kind) || kind in KIND_META;
}

type StepState = "pending" | "running" | "completed" | "failed" | "skipped";

/** Idea 09 (09-a): an If's or a For each's line on the card, in words. */
function blockDetail(s: WorkflowStep): string {
  if (s.kind === "if") {
    const said = describeCondition(s.condition);
    return said ? `If ${said}` : "If: what it checks is not set yet";
  }
  const over = describeOver(s.over);
  const max = typeof s.max_items === "number" ? s.max_items : DEFAULT_MAX_ITEMS;
  return `${over ? `For ${over}` : "For each item"}, at most ${max.toLocaleString()}`;
}

/** The steps inside a block, indented under it (an If's two lanes named). */
function DraftBlockSteps({ step }: { step: WorkflowStep }) {
  const lanes: [string | null, WorkflowStep[]][] =
    step.kind === "if"
      ? [
          [THEN_WORD, step.steps ?? []],
          [OTHERWISE_WORD, step.else_steps ?? []],
        ]
      : [[null, step.steps ?? []]];
  return (
    <div data-testid="draft-block-steps" className="mt-1 space-y-1 border-l hairline pl-2.5">
      {lanes.map(([word, list], li) => (
        <div key={li}>
          {word && <p className="text-[11px] font-medium text-zinc-400">{word}</p>}
          {list.length === 0 ? (
            <p className="text-[11px] italic text-zinc-600">Nothing.</p>
          ) : (
            <ol className="space-y-0.5">
              {list.map((c, k) => {
                const ck = String(c.kind ?? "agent");
                const cb = isBlockKind(ck) ? BLOCK_META[ck] : null;
                const label = cb
                  ? cb.label
                  : ck === "agent"
                    ? agentLabel(c.agent ?? "") || "Agent"
                    : knownKind(ck)
                      ? KIND_META[ck as StepKind].label
                      : UNKNOWN_STEP.label;
                const what = cb
                  ? blockDetail(c)
                  : ck === "ask" || ck === "notify"
                    ? c.message || c.task || ""
                    : c.task || (ck === "tool" ? c.tool ?? "" : "");
                return (
                  <li key={`${c.name}-${k}`} className="text-[12px] leading-snug">
                    <span className="text-zinc-300">{c.name}</span>
                    <span className="text-zinc-500"> · {label}</span>
                    {what ? <span className="block truncate text-zinc-500" title={what}>{what}</span> : null}
                    {cb && <DraftBlockSteps step={c} />}
                  </li>
                );
              })}
            </ol>
          )}
        </div>
      ))}
    </div>
  );
}

export interface LiveStep {
  state: StepState;
  summary?: string;
}

/** The record-gone sentinel: the run RECORD no longer exists (pruned — runs
 *  keep only a bounded history since v1.170.0, or deleted). Not a member of
 *  WORKFLOW_RUN_TERMINAL because it is not a run outcome; it still SETTLES the
 *  chip — polling a deleted record forever is a spinner that never stops. */
export const RUN_RECORD_GONE = "record-gone";

/** A run is LIVE (keep polling, show the spinner) while its status is neither
 *  a terminal outcome nor the record-gone sentinel. */
export function runIsLive(status: string | null): boolean {
  return (
    !status ||
    (!WORKFLOW_RUN_TERMINAL.has(status) && status !== RUN_RECORD_GONE)
  );
}

/** Compact one-line preview of a tool step's arguments ("path=report.md ·
 *  q=Q3") so a deterministic step says what it will actually do. Values are
 *  stringified shallowly and the whole line clipped — this is a glance, not an
 *  inspector. Returns "" for absent/empty args. */
export function toolArgsPreview(args?: Record<string, unknown> | null): string {
  if (!args || typeof args !== "object") return "";
  try {
    const parts = Object.entries(args).map(
      ([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`,
    );
    if (parts.length === 0) return "";
    return parts.join(" · ").slice(0, 160);
  } catch {
    return "";
  }
}

/**
 * The RUN state machine (v1.170.0), extracted from the draft card so the run
 * chip shares it verbatim:
 *
 *  - LIVE NARRATION: workflow.step_started / step_completed / waiting /
 *    completed events for THIS run id fold into per-step state. useEvents
 *    re-delivers its rolling window every render, so consumption dedupes by
 *    event id; other runs' events are filtered by run_id.
 *  - POLL AUTHORITY: a 2s GET of the run record (plus one immediate read, so
 *    a chip mounted on a reloaded thread doesn't spin for 2s on a run that
 *    finished yesterday). Polls until the RECORD confirms a terminal state —
 *    a workflow.completed learned via the event alone must not stop
 *    reconciliation, or a lost step event leaves a chip spinning forever.
 *    `waiting` and `resuming` are NOT terminal (WORKFLOW_RUN_TERMINAL) — the
 *    poll continues through both.
 *  - ASK GATE: a parked run's question + the reply being typed. A question
 *    already answered must not be resurrected by a stale poll/event replaying
 *    the SAME text (a later, different ask still shows).
 */
/** The frames `useWorkflowRun` folds (v1.333.0): a card subscribing for
 *  itself takes only these, so another type's frame re-renders no card. */
export const WORKFLOW_RUN_EVENTS = {
  types: [
    "workflow.step_started",
    "workflow.step_completed",
    "workflow.waiting",
    // 09-c: the run waits until something, and carries on by itself.
    "workflow.waiting_until",
    "workflow.completed",
  ],
};

export function useWorkflowRun(runId: string | null, events: IJEvent[]) {
  const [steps, setSteps] = useState<Record<string, LiveStep>>({});
  const [runStatus, setRunStatus] = useState<string | null>(null);
  // True once the run RECORD confirmed the terminal state — events alone may
  // have gaps (the WS has no replay), so the record stays the authority.
  const [reconciled, setReconciled] = useState(false);
  const [waitingQ, setWaitingQ] = useState<string | null>(null);
  // 09-c: what a run that waits until something waits for (its own line).
  const [waitLine, setWaitLine] = useState<string | null>(null);
  const [answerText, setAnswerText] = useState("");
  const [answering, setAnswering] = useState(false);
  const [answerError, setAnswerError] = useState<string | null>(null);
  const answeredQRef = useRef<string | null>(null);
  // Events already applied to `steps` — dedupe by id (see doc above).
  const seenRef = useRef<Set<string>>(new Set());
  // The latest poll, so the visible-only repeat below can reach it (S-09).
  const pollRef = useRef<() => void>(() => {});

  const answeringRef = useRef(false);
  const mountedRunRef = useRef(true);
  const runIdRef = useRef(runId);
  runIdRef.current = runId;
  const runGenRef = useRef(0);
  const prevRunIdRef = useRef(runId);

  useEffect(() => {
    mountedRunRef.current = true;
    return () => {
      mountedRunRef.current = false;
      runGenRef.current += 1;
      answeringRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevRunIdRef.current === runId) return;
    prevRunIdRef.current = runId;
    runGenRef.current += 1;
    answeringRef.current = false;
    setAnswering(false);
    setAnswerError(null);
  }, [runId]);

  /** Clear every trace of the previous run BEFORE starting a new one: with
   *  the old id still live, run 1's events sitting in the rolling window
   *  (plus the 2s poll) would instantly repaint run 1's finished steps as
   *  run 2's state. */
  const reset = useCallback(() => {
    runGenRef.current += 1;
    answeringRef.current = false;
    setSteps({});
    setRunStatus(null);
    setReconciled(false);
    setWaitingQ(null);
    setWaitLine(null);
    setAnswerText("");
    setAnswering(false);
    setAnswerError(null);
    answeredQRef.current = null;
    seenRef.current = new Set();
  }, []);

  // Live narration: fold this run's step events into per-step state.
  useEffect(() => {
    if (!runId) return;
    for (const ev of [...events].reverse()) {
      if (!ev.id || seenRef.current.has(ev.id)) continue;
      const p = ev.payload as Record<string, unknown>;
      if (p?.run_id !== runId) continue;
      // Idea 09: a step INSIDE an If or a For each names its block; the card
      // shows the block's own progress ("6 of 14 done"), not one row per
      // item's step.
      if (p?.block && (ev.type === "workflow.step_started" || ev.type === "workflow.step_completed")) {
        seenRef.current.add(ev.id);
        continue;
      }
      if (ev.type === "workflow.step_started") {
        seenRef.current.add(ev.id);
        setSteps((s) => ({ ...s, [String(p.step)]: { state: "running" } }));
      } else if (ev.type === "workflow.step_completed") {
        seenRef.current.add(ev.id);
        const ok = p.status === "completed";
        setSteps((s) => ({
          ...s,
          [String(p.step)]: {
            state: ok ? "completed" : "failed",
            summary: String(p.summary ?? ""),
          },
        }));
      } else if (ev.type === "workflow.waiting") {
        seenRef.current.add(ev.id);
        const q = String(p.question ?? "This run needs your answer.");
        if (q !== answeredQRef.current) {
          setRunStatus("waiting");
          setWaitingQ(q);
        }
      } else if (ev.type === "workflow.waiting_until") {
        seenRef.current.add(ev.id);
        setRunStatus(WAITING_UNTIL);
        setWaitLine(String(p.line ?? "") || null);
      } else if (ev.type === "workflow.completed") {
        seenRef.current.add(ev.id);
        setRunStatus(String(p.status ?? "completed"));
      }
    }
  }, [events, runId]);

  // Poll fallback + authority (see the hook doc above).
  useEffect(() => {
    if (!runId || reconciled) return;
    let stop = false;
    let inFlight = false;
    const poll = async () => {
      if (inFlight) return;
      inFlight = true;
      try {
        const rec = await get<WorkflowRun>(`/workflows/runs/${encodeURIComponent(runId)}`);
        if (stop) return;
        const parseJsonObject = (raw: unknown): Record<string, unknown> | null => {
          try {
            const parsed: unknown = JSON.parse(String(raw || "{}"));
            return parsed && typeof parsed === "object" && !Array.isArray(parsed)
              ? (parsed as Record<string, unknown>)
              : null;
          } catch {
            return null;
          }
        };
        if (rec.status === WAITING_UNTIL) {
          // 09-c: parked until something; the poll slows to once a minute.
          setRunStatus(WAITING_UNTIL);
          const w = parseJsonObject(rec.waiting_json);
          setWaitLine(typeof w?.line === "string" && w.line ? w.line : null);
        } else if (rec.status === "running") {
          setRunStatus((s) => (s === WAITING_UNTIL ? "running" : s));
        }
        if (rec.status === "waiting") {
          const w = parseJsonObject(rec.waiting_json);
          const q =
            (typeof w?.question === "string" && w.question) ||
            "This run needs your answer.";
          if (q !== answeredQRef.current) {
            setRunStatus("waiting");
            setWaitingQ(q);
          }
        }
        if (rec.status && WORKFLOW_RUN_TERMINAL.has(rec.status)) {
          setRunStatus(rec.status);
          setReconciled(true);
          const outs = parseJsonObject(rec.outputs_json);
          if (outs) {
            setSteps((s) => {
              const next = { ...s };
              for (const [name, rawOut] of Object.entries(outs)) {
                const o =
                  rawOut && typeof rawOut === "object" && !Array.isArray(rawOut)
                    ? (rawOut as { status?: unknown; summary?: unknown })
                    : null;
                const st = typeof o?.status === "string" ? o.status : undefined;
                next[name] = {
                  state:
                    st === "completed"
                      ? "completed"
                      : st === "skipped"
                        ? "skipped"
                        : "failed",
                  summary:
                    typeof o?.summary === "string" ? o.summary : next[name]?.summary,
                };
              }
              return next;
            });
          }
        }
      } catch (e) {
        // A 404 is not "try again": the record is GONE (pruned/deleted), and
        // nothing a later tick learns can change that. Settle honestly rather
        // than spin forever — but never overwrite a terminal outcome already
        // learned from an event.
        if (e instanceof ApiError && e.status === 404 && !stop) {
          setReconciled(true);
          setRunStatus((s) =>
            s && WORKFLOW_RUN_TERMINAL.has(s) ? s : RUN_RECORD_GONE,
          );
          return;
        }
        /* daemon briefly unreachable — the next tick retries */
      } finally {
        inFlight = false;
      }
    };
    void poll(); // immediate read — a reloaded thread's chip settles now, not in 2s
    // v1.250.0 (S-09): the 2 s repeat runs through useVisibleInterval below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    pollRef.current = () => void poll();
    return () => {
      stop = true;
      pollRef.current = () => {};
    };
  }, [runId, reconciled]);
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (runId && !reconciled) pollRef.current();
  }, [epoch, runId, reconciled]);
  useVisibleInterval(
    () => pollRef.current(),
    // 09-c: a run that waits for days is read once a minute.
    runStatus === WAITING_UNTIL ? WAIT_POLL_MS : 2000,
    Boolean(runId) && !reconciled,
  );

  const submitAnswer = useCallback(async () => {
    const text = answerText.trim();
    if (!text || !runId || answering || answeringRef.current) return;
    answeringRef.current = true;
    const reqRunId = runId;
    const mine = runGenRef.current;
    setAnswering(true);
    setAnswerError(null);
    try {
      await post(`/workflows/runs/${encodeURIComponent(reqRunId)}/answer`, { answer: text });
      if (!mountedRunRef.current || runGenRef.current !== mine || runIdRef.current !== reqRunId) return;
      answeredQRef.current = waitingQ;
      setWaitingQ(null);
      setAnswerText("");
      setRunStatus("running"); // the stream takes it from here
    } catch (e) {
      if (mountedRunRef.current && runGenRef.current === mine && runIdRef.current === reqRunId) {
        setAnswerError(e instanceof ApiError ? e.message : String(e));
      }
    } finally {
      if (runGenRef.current === mine) {
        answeringRef.current = false;
        if (mountedRunRef.current) setAnswering(false);
      }
    }
  }, [answerText, runId, answering, waitingQ]);

  return {
    steps,
    runStatus,
    setRunStatus,
    reconciled,
    waitingQ,
    waitLine,
    answerText,
    setAnswerText,
    answering,
    answerError,
    submitAnswer,
    reset,
  };
}

type RunState = ReturnType<typeof useWorkflowRun>;

/** The ask-gate box: a parked run's question + the reply being typed. A run
 *  that waits until something (09-c) says what for, and asks nothing. */
function WaitingBox({ run }: { run: RunState }) {
  if (run.runStatus === WAITING_UNTIL)
    return (
      <p data-testid="draft-wait-line" className="mx-3.5 mb-2.5 text-[12px] leading-snug text-zinc-400">
        {run.waitLine || "Waiting until something happens."} It carries on by itself.
      </p>
    );
  if (run.runStatus !== "waiting" || !run.waitingQ) return null;
  return (
    <div className="mx-3.5 mb-2.5 rounded-lg border border-tone-warn/25 bg-tone-warn/[0.06] px-2.5 py-2">
      <p className="text-[12px] text-tone-warn">{run.waitingQ}</p>
      <div className="mt-1.5 flex items-center gap-1.5">
        <input
          value={run.answerText}
          onChange={(e) => run.setAnswerText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.nativeEvent.isComposing) {
              e.preventDefault();
              void run.submitAnswer();
            }
          }}
          placeholder="Type your answer — the run continues from here"
          aria-label="Answer the workflow"
          className="field flex-1 py-1.5 text-[13px]"
        />
        <button
          type="button"
          onClick={() => void run.submitAnswer()}
          disabled={run.answering || !run.answerText.trim()}
          className="btn-accent px-3 py-1.5 text-[12px] disabled:opacity-50"
        >
          {run.answering ? "Sending…" : "Answer"}
        </button>
      </div>
    </div>
  );
}

/** The terminal banner — one honest sentence about how the run ended (or the
 *  muted admission that the record no longer exists to say). */
function OutcomeBanner({ status }: { status: string | null }) {
  if (!status || runIsLive(status)) return null;
  if (status === RUN_RECORD_GONE)
    return (
      <div className="mx-3.5 mb-2.5 rounded-lg border border-white/[0.08] bg-white/[0.03] px-2.5 py-1.5 text-[12px] text-zinc-500">
        Iron Jarvis no longer has this run&apos;s record (old runs are pruned)
        — no outcome to show.
      </div>
    );
  return (
    <div
      className={`mx-3.5 mb-2.5 rounded-lg border px-2.5 py-1.5 text-[12px] ${
        status === "completed"
          ? "border-tone-success/25 bg-tone-success/[0.06] text-tone-success"
          : "border-tone-danger/25 bg-tone-danger/[0.06] text-tone-danger"
      }`}
    >
      {status === "completed"
        ? "Run finished — every step completed."
        : `Run ${status} — the step marked above is where it stopped.`}
    </div>
  );
}

/** Per-step status glyph shared by the card's plan rows and the chip's
 *  discovered rows. `fallback` renders when the step has no live state yet. */
function StepGlyph({ live, index }: { live?: LiveStep; index: number }) {
  return (
    <span className="mt-0.5 w-5 shrink-0 text-center">
      {live?.state === "running" ? (
        <Loader2 size={13} className="inline animate-spin text-accent-soft" />
      ) : live?.state === "completed" ? (
        <Check size={13} className="inline text-tone-success" />
      ) : live?.state === "failed" ? (
        <CircleAlert size={13} className="inline text-tone-danger" />
      ) : (
        <span
          className={`font-mono text-[11px] ${
            live?.state === "skipped"
              ? "text-zinc-600 line-through"
              : "text-zinc-500"
          }`}
        >
          {index + 1}
        </span>
      )}
    </span>
  );
}

/**
 * A LIVE workflow run, compact (v1.170.0) — rendered in-thread when a chat
 * reply's payload carries `workflow_run` (the model ran a saved workflow via
 * the tool) or when the user starts one from the "+" menu. Unlike the draft
 * card it does not know the plan up front: steps appear as their events (or
 * the run record's outputs) name them. Same machinery, same authority rules.
 */
export function WorkflowRunChip({
  runId,
  name,
  events,
}: {
  runId: string;
  name: string;
  /** v1.250.0 (S-05): OPTIONAL. The chat page used to hand every message row
   *  its event window, so one daemon event re-rendered the whole conversation.
   *  Omit it and the chip subscribes for itself — the same fan-out socket, one
   *  subscriber per chip, and a memoized row that no longer redraws. */
  events?: IJEvent[];
}) {
  const own = useEvents(120, WORKFLOW_RUN_EVENTS);
  const run = useWorkflowRun(runId, events ?? own.events);
  const status = run.runStatus;
  const terminal = Boolean(status && WORKFLOW_RUN_TERMINAL.has(status));
  const live = runIsLive(status);
  const entries = Object.entries(run.steps);
  return (
    <div
      data-testid="workflow-run-chip"
      className="max-w-[640px] rounded-xl border border-accent/20 bg-accent/[0.04]"
    >
      <div className="flex items-center gap-2.5 border-b border-white/[0.05] px-3.5 py-2.5">
        <GitBranch size={15} className="shrink-0 text-accent-soft" />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline gap-x-2">
            <span className="font-mono text-[13px] text-zinc-100">{name}</span>
            <span className="text-[10px] uppercase tracking-[0.1em] text-zinc-500">
              workflow run
            </span>
          </div>
        </div>
        {terminal ? (
          status === "completed" ? (
            <Check size={14} className="shrink-0 text-tone-success" />
          ) : (
            <CircleAlert size={14} className="shrink-0 text-tone-danger" />
          )
        ) : status === "waiting" ? (
          <span className="shrink-0 rounded-full border border-tone-warn/25 bg-tone-warn/[0.08] px-2 py-0.5 text-[11px] text-tone-warn">
            waiting on you
          </span>
        ) : status === WAITING_UNTIL ? (
          <span className="shrink-0 rounded-full border border-accent/25 bg-accent/[0.06] px-2 py-0.5 text-[11px] text-accent-soft">
            Waiting
          </span>
        ) : live ? (
          <Loader2 size={14} className="shrink-0 animate-spin text-accent-soft" />
        ) : null}
      </div>
      {entries.length > 0 ? (
        <ol className="space-y-1 px-3.5 py-2.5">
          {entries.map(([stepName, live], i) => (
            <li key={stepName} className="flex items-start gap-2.5">
              <StepGlyph live={live} index={i} />
              <div className="min-w-0 flex-1">
                <span className="text-[13px] text-zinc-200">{stepName}</span>
                {live.summary && live.state !== "running" && (
                  <p
                    className="mt-0.5 line-clamp-2 text-[12px] leading-snug text-zinc-400"
                    title={live.summary}
                  >
                    {live.summary}
                  </p>
                )}
              </div>
            </li>
          ))}
        </ol>
      ) : (
        live && (
          <p className="px-3.5 py-2.5 text-[12px] text-zinc-500">
            Run started — steps light up here as they happen.
          </p>
        )
      )}
      <WaitingBox run={run} />
      <OutcomeBanner status={status} />
      {run.answerError && (
        <div role="alert" className="mx-3.5 mb-2.5 rounded-lg border border-tone-danger/25 bg-tone-danger/[0.06] px-2.5 py-1.5 text-[12px] text-tone-danger">
          {run.answerError}
        </div>
      )}
    </div>
  );
}

export function WorkflowDraftCard({
  draft,
  events,
}: {
  draft: WorkflowDraft;
  /** v1.250.0 (S-05): OPTIONAL, like WorkflowRunChip's. A memoized message row
   *  no longer hands every card the page's event window — the card subscribes
   *  for itself, off the same one-socket fan-out. */
  events?: IJEvent[];
}) {
  const router = useRouter();
  // 36-a review: in Quick Ask's window the editor opens in the MAIN window.
  const compact = useContext(CompactChatContext);
  const own = useEvents(120, WORKFLOW_RUN_EVENTS);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [starting, setStarting] = useState(false);
  // The name actually saved under — suffixed when the model-chosen name would
  // silently OVERWRITE an existing saved workflow (upsert-by-name semantics).
  const [savedAs, setSavedAs] = useState<string | null>(null);
  const [runId, setRunId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const savingRef = useRef(false);
  const startingRef = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  const run = useWorkflowRun(runId, events ?? own.events);
  // The ONE step shape (v1.170.0): drafts widened to full step kinds (tool
  // args, on_failure, group) — view them through the shared type so the card
  // can say what a non-agent step really does.
  const draftSteps: WorkflowStep[] = draft.steps;

  async function save() {
    if (savingRef.current || saving || saved) return;
    savingRef.current = true;
    setSaving(true);
    setError(null);
    try {
      // POST /workflows upserts by name — and this name is MODEL-CHOSEN, so a
      // collision would silently clobber a workflow the user hand-tuned.
      // Mirror the generate path's never-clobber rule: suffix to a free name.
      const existing = new Set(
        (await get<{ workflows: { name: string }[] }>("/workflows")).workflows.map(
          (w) => w.name,
        ),
      );
      if (!mountedRef.current) return;
      let name = draft.name;
      for (let i = 2; existing.has(name); i += 1) name = `${draft.name}-${i}`;
      await post("/workflows", {
        name,
        steps: draft.steps,
        description: draft.description || "saved from chat",
        ...(draft.project_id ? { project_id: draft.project_id } : {}),
      });
      if (!mountedRef.current) return;
      setSaved(true);
      setSavedAs(name);
    } catch (e) {
      if (mountedRef.current) setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      savingRef.current = false;
      if (mountedRef.current) setSaving(false);
    }
  }

  async function runOnce() {
    if (startingRef.current || starting || (Boolean(runId) && runIsLive(run.runStatus))) return;
    startingRef.current = true;
    setStarting(true);
    setError(null);
    // Clear the PREVIOUS run FIRST (see useWorkflowRun.reset): with the old id
    // still set, run 1's events sitting in the rolling window (plus the 2s
    // poll) would instantly repaint run 1's finished steps as run 2's state.
    setRunId(null);
    run.reset();
    try {
      const rec = await post<WorkflowRun>("/workflows/run", {
        name: draft.name,
        steps: draft.steps,
        // Explicit pin: "" = force-unpinned. Without this the route would
        // inherit the pin of any SAVED workflow sharing this (model-chosen)
        // name — grounding the run in a different project's folder.
        project_id: draft.project_id ?? "",
      });
      if (!mountedRef.current) return;
      setRunId(String(rec.id ?? "") || null);
      run.setRunStatus(String(rec.status || "running"));
    } catch (e) {
      if (mountedRef.current) setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      startingRef.current = false;
      if (mountedRef.current) setStarting(false);
    }
  }

  function openInEditor() {
    const stage = () => {
      try {
        sessionStorage.setItem(
          PENDING_WORKFLOW_KEY,
          JSON.stringify({
            name: draft.name,
            description: draft.description,
            steps: draft.steps,
          }),
        );
      } catch {
        /* private mode — the editor just won't auto-load */
      }
    };
    // 36-a review: in Quick Ask's window the draft goes with the page to the
    // main window (lib/quickAnswer.doorToMainWindow); this window's own
    // storage is never the main window's.
    if (compact && doorToMainWindow(WORKFLOWS_HREF, stage)) return;
    stage();
    router.push(WORKFLOWS_HREF);
  }

  const running = starting || (Boolean(runId) && runIsLive(run.runStatus));

  return (
    <div className="max-w-[640px] rounded-xl border border-accent/20 bg-accent/[0.04]">
      <div className="flex items-start gap-2.5 border-b border-white/[0.05] px-3.5 py-2.5">
        <GitBranch size={15} className="mt-0.5 shrink-0 text-accent-soft" />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline gap-x-2">
            <span className="font-mono text-[13px] text-zinc-100">{draft.name}</span>
            <span className="text-[10px] uppercase tracking-[0.1em] text-zinc-500">
              workflow draft
            </span>
          </div>
          {draft.description && (
            <p className="mt-0.5 text-[12px] leading-snug text-zinc-400">
              {draft.description}
            </p>
          )}
        </div>
      </div>

      <ol className="space-y-1 px-3.5 py-2.5">
        {draftSteps.map((s, i) => {
          const live = run.steps[s.name];
          const kind = (s.kind ?? "agent") as string;
          const kindMeta = knownKind(kind) && !isBlockKind(kind) ? KIND_META[kind as StepKind] : UNKNOWN_STEP;
          const meta = agentMeta(s.agent ?? "");
          // Say what each kind actually DOES (v1.170.0): ask/notify lead with
          // their message (the question / the notification), a tool step names
          // the tool and previews its args — a draft the user can't read is a
          // draft they can't trust before running it.
          const block = isBlockKind(kind) ? BLOCK_META[kind] : null;
          const detail = block
            ? blockDetail(s)
            : kind === WAIT_KIND_DRAFT
              ? waitStepWords(s.until)
              : kind === "ask" || kind === "notify"
              ? s.message || s.task || ""
              : s.task ||
                s.message ||
                (kind === "tool" ? toolArgsPreview(s.args) : "");
          return (
            <li key={`${s.name}-${i}`} className="flex items-start gap-2.5">
              <StepGlyph live={live} index={i} />
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-baseline gap-x-2">
                  <span className="text-[13px] text-zinc-200">{s.name}</span>
                  {block ? (
                    <span className={`rounded-full border px-1.5 py-px text-[10px] ${block.chip}`}>
                      {block.label}
                    </span>
                  ) : kind === "agent" ? (
                    <span
                      className={`rounded-full border px-1.5 py-px text-[10px] ${meta.chip}`}
                    >
                      {agentLabel(s.agent ?? "") || "Agent"}
                    </span>
                  ) : (
                    <>
                      <span
                        className={`rounded-full border px-1.5 py-px text-[10px] ${kindMeta.chip}`}
                      >
                        {kindMeta.label}
                      </span>
                      {kind === "tool" && s.tool && (
                        <span className="font-mono text-[11px] text-tone-info">
                          {s.tool}
                        </span>
                      )}
                    </>
                  )}
                </div>
                <p
                  className="line-clamp-2 text-[12px] leading-snug text-zinc-500"
                  title={detail}
                >
                  {detail}
                </p>
                {block && <DraftBlockSteps step={s} />}
                {live?.summary && live.state !== "running" && (
                  <p
                    className="mt-0.5 line-clamp-2 text-[12px] leading-snug text-zinc-400"
                    title={live.summary}
                  >
                    {live.summary}
                  </p>
                )}
              </div>
            </li>
          );
        })}
      </ol>

      {/* D-09.1: a For each with an Agent step inside costs one model run
          per item, and the card says so before anything runs. */}
      {eachHoldsAgent(draftSteps) && (
        <p data-testid="draft-each-cost" className="px-3.5 pb-2 text-[12px] leading-snug text-tone-warn">
          {EACH_COST_LINE} A For each works through at most {DEFAULT_MAX_ITEMS} items unless it says
          otherwise.
        </p>
      )}
      <WaitingBox run={run} />
      <OutcomeBanner status={run.runStatus} />
      {(error || run.answerError) && (
        <div role="alert" className="mx-3.5 mb-2.5 rounded-lg border border-tone-danger/25 bg-tone-danger/[0.06] px-2.5 py-1.5 text-[12px] text-tone-danger">
          {error || run.answerError}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-1.5 border-t border-white/[0.05] px-3.5 py-2">
        <button
          type="button"
          onClick={() => void save()}
          disabled={saving || saved}
          className="btn-ghost px-2.5 py-1.5 text-[12px] disabled:opacity-60"
        >
          {saved ? (
            <>
              <Check size={13} className="text-tone-success" /> Saved
            </>
          ) : (
            <>
              <Save size={13} /> {saving ? "Saving…" : "Save workflow"}
            </>
          )}
        </button>
        <button
          type="button"
          onClick={() => void runOnce()}
          disabled={running}
          className="btn-ghost px-2.5 py-1.5 text-[12px] disabled:opacity-60"
        >
          {running ? (
            <>
              <Loader2 size={13} className="animate-spin" /> Running…
            </>
          ) : (
            <>
              <Play size={13} /> Run once
            </>
          )}
        </button>
        <button
          type="button"
          onClick={openInEditor}
          className="btn-ghost px-2.5 py-1.5 text-[12px]"
        >
          <ExternalLink size={13} /> Open in editor
        </button>
        {saved && (
          <span className="ml-auto text-[11px] text-zinc-500">
            {savedAs && savedAs !== draft.name
              ? `saved as “${savedAs}” (the original name was taken)`
              : "find it on the Workflows page — or schedule it"}
          </span>
        )}
      </div>
    </div>
  );
}
