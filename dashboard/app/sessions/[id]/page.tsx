"use client";

import dynamic from "next/dynamic";
import { memo, use, useEffect, useId, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import {
  ArrowLeft,
  ChevronRight,
  FileText,
  Gauge,
  ListTree,
  Wrench,
  Square,
  RotateCw,
  Send,
  Download,
  Radio,
  History,
  ShieldAlert,
  Volume2,
  VolumeX,
} from "lucide-react";
import { useApi } from "@/lib/useApi";
import { useEvents } from "@/lib/useEvents";
import { useDocumentVisible } from "@/lib/useDocumentVisible";
import { useRunStream, type UseRunStream } from "@/lib/useRunStream";
import { useLiveText } from "@/lib/useChatStream";
import { useTTS } from "@/lib/useTTS";
import { useModels } from "@/lib/useModels";
import { get, post, del, API_BASE, ijToken, ApiError } from "@/lib/api";
import { Markdown, CopyIconButton } from "@/components/Markdown";
import type {
  SessionDetail,
  SessionView,
  Evaluation,
  Review,
} from "@/lib/types";
import {
  Card,
  Badge,
  Stat,
  StatusDot,
  OfflineHint,
  Empty,
  MockChip,
  SkeletonRows,
  ConfirmButton,
  DataError,
  ErrorNote,
  LoaderInline,
} from "@/components/ui";
import { PageHeader } from "@/components/PageHeader";
import { TeamTree } from "@/components/sessions/TeamTree";
import { SessionFiles, type SessionResult } from "@/components/sessions/SessionFiles";
import OriginChip from "@/components/sessions/OriginChip";
import TrustChip from "@/components/TrustChip";
import ConfinementChip from "@/components/sessions/ConfinementChip";
import { SessionStatusBadge } from "@/components/sessions/SessionStatusBadge";
import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { PlanChecklist, useLivePlan } from "@/components/chat/PlanChecklist";
import { LiveToolRows } from "@/components/chat/WorkLine";
import { withoutRuntimeNotes } from "@/lib/stepDetail";
import { secondsText } from "@/components/chat/TurnReceipt";
import { MemoryUsed } from "@/components/chat/MemoryUsed";
import { decodeMemoryUsed, decodeUsedMore } from "@/lib/memoryUsed";
import { SessionFeedback } from "@/components/SessionFeedback";

const DocPreview = dynamic(
  () => import("@/components/chat/DocPreview").then((m) => ({ default: m.DocPreview })),
  { ssr: false },
);
const BlackboardPanel = dynamic(
  () => import("@/components/sessions/BlackboardPanel").then((m) => ({ default: m.BlackboardPanel })),
  { ssr: false },
);
const WorklistPanel = dynamic(
  () => import("@/components/sessions/WorklistPanel").then((m) => ({ default: m.WorklistPanel })),
  { ssr: false },
);
const ReviewPanel = dynamic(
  () => import("@/components/ReviewPanel").then((m) => ({ default: m.ReviewPanel })),
  { ssr: false },
);
const TracesPanel = dynamic(
  () => import("@/components/TracesPanel").then((m) => ({ default: m.TracesPanel })),
  { ssr: false },
);
const TimeTravelFeed = dynamic(
  () => import("@/components/TimeTravelFeed").then((m) => ({ default: m.TimeTravelFeed })),
  { ssr: false },
);
import { InterruptedJobActions, CONTINUE_AFTER_RESTART } from "@/components/InterruptedJobs";
import { PageShell, Reveal } from "@/components/motion";
import { pct, num, clockTime, shortId, normalizeIso } from "@/lib/format";
import { agentDisplayName, bareMemberName } from "@/lib/agentWorlds";
import { isMissionRow } from "@/lib/missionLinks";
import { tookMs } from "@/lib/ranOnWords";
import { phaseLabel } from "@/lib/stepWords";
import { LOW_TRUST_CANNOT } from "@/lib/trustWords";
import { DETAILS_WORDS } from "@/lib/failureActions";
import { askWhyOf, RUN_REDIRECT_KEPT } from "@/lib/askWhy";
import { isGoalTry, withoutGoalList } from "@/lib/goalTryWords";
import { GoalTryDoorsNote } from "@/components/sessions/GoalTryDoorsNote";
import {
  failureDetailShown,
  findContinuation,
  liveEventWords,
  offersRestartContinue,
  RESTART_WORDS,
  runModelWords,
  runReachedAModel,
  runTitle,
  runWhere,
  RUN_TITLE_FALLBACK,
  shownSummary,
  detailsRemovedWords,
  startedWith,
  STARTED_WITH_LABEL,
  type ContinuationRow,
} from "@/components/sessions/runPageWords";

/** Session statuses that represent in-flight work (cancellable). "queued"
 *  (v1.166.0) is parked behind the concurrency cap — not yet running, but
 *  Stop must work on it (cancel_session dequeues + finalizes honestly). */
/** FE-P1-6: leaf-subscribed live token box so streaming tokens never redraw
 *  SessionDetailPage while preserving follow-scroll and unpinning on scroll up. */
const LiveRunText = memo(function LiveRunText({ stream }: { stream: UseRunStream }) {
  const text = useLiveText(stream);
  const liveTextRef = useRef<HTMLPreElement | null>(null);
  const livePinnedRef = useRef(true);
  useEffect(() => {
    const el = liveTextRef.current;
    if (el && livePinnedRef.current) el.scrollTop = el.scrollHeight;
  }, [text]);
  if (!text) {
    return (
      <div className="text-xs text-zinc-500">
        Started. Waiting for its first words…
      </div>
    );
  }
  return (
    <pre
      ref={liveTextRef}
      data-testid="live-run-text"
      onScroll={(e) => {
        const el = e.currentTarget;
        // Re-pin only when the reader returns to (near) the bottom; anywhere
        // above it, new tokens must not yank.
        livePinnedRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
      }}
      className="max-h-56 overflow-y-auto whitespace-pre-wrap rounded-xl border border-white/[0.05] bg-white/[0.02] px-3 py-2.5 font-mono text-xs leading-relaxed text-zinc-300"
    >
      {text}
    </pre>
  );
});

const ACTIVE = new Set(["active", "running", "pending", "queued"]);
/** Event types that should trigger a live detail/transcript refetch. */
const REFETCH_EVENTS = new Set([
  "tool.executed",
  "agent.state_changed",
  "session.completed",
  // A pause/resume flips `waiting_on` on the session row (v1.227.0); refetch
  // so the ApprovalCard appears the moment the run asks and leaves when it
  // is answered (from here, chat, or the bell).
  "approval.requested",
  "approval.resolved",
]);

/** The next paint (a timer where there is no animation frame). */
function nextFrame(fn: () => void): number {
  if (typeof requestAnimationFrame === "function") return requestAnimationFrame(() => fn());
  return window.setTimeout(fn, 16);
}
function cancelFrame(id: number): void {
  if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(id);
  else window.clearTimeout(id);
}

export default function SessionDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const router = useRouter();
  const encId = encodeURIComponent(id);
  const detail = useApi<SessionDetail>(`/sessions/${encId}`);
  const evaluation = useApi<Evaluation>(`/sessions/${encId}/evaluation`);
  // v1.232.0 (audit U14): a session with no review answers 200 {review: null}
  // (it used to 404 on every detail visit); a real review is still flat.
  const reviewRes = useApi<Review | { review: null }>(`/sessions/${encId}/review`);
  const review = {
    ...reviewRes,
    data:
      reviewRes.data && (reviewRes.data as { review?: unknown }).review !== null
        ? (reviewRes.data as Review)
        : null,
  };

  const offline = detail.error && detail.error.status === 0;
  const notFound = detail.error && detail.error.status === 404;

  // C7-D5: only bind data whose session id matches the current route `id`, so
  // switching to a failing/404 run never hides DataError or mutates the wrong run.
  const matchedDetail = detail.data?.session?.id === id ? detail.data : null;
  const session = matchedDetail?.session;
  const runs = matchedDetail?.transcript.runs ?? [];
  const tools = matchedDetail?.transcript.tools ?? [];
  // v1.504.0 (north-star plan 4.9): an aged run says its details were removed.
  const detailsRemoved = detailsRemovedWords(matchedDetail?.transcript.details_removed_after_days);

  // Token usage is present on the live session view but not on the static type.
  const tokens = session as
    | (SessionView & { input_tokens?: number; output_tokens?: number })
    | undefined;
  const inTok = tokens?.input_tokens ?? 0;
  const outTok = tokens?.output_tokens ?? 0;

  const status = (session?.status ?? "").toLowerCase();
  const isActive = ACTIVE.has(status);
  // Queued = parked, not running: no token stream exists yet, and the badge
  // must not read like "Running now".
  const isQueued = status === "queued";
  // v1.354.0 (G20): a run a RESTART cut off (an update, a crash) is not a
  // failure the user should read in red: the boot reconcile tags it, and it
  // can pick its own conversation back up. The tag clears once continued or
  // dismissed.
  const interrupted = status === "failed" && !!session?.interrupted_at;
  // v1.354.0 review: Continue / Dismiss (and a resuming follow-up) only
  // where the bell offers them — never on a mission teammate or a delegated
  // child, whose job continues from the run that started it.
  const restartOffer = session ? offersRestartContinue(session, runs) : false;
  // H-3 (fix 2): a goal's try offers no Continue, Run again or "Re-run the
  // failed items": the goal's next try takes up its list (the daemon refuses
  // them too). One sentence says so where they would be.
  const goalTry = isGoalTry(session?.origin);
  const summaryShown = session ? shownSummary(session.summary, interrupted) : null;
  // Readiness 12A (G28): a failed run's summary is one plain sentence; the
  // failure's own (masked) words are folded under it, never in it. Read off
  // GET /sessions/{id} only (the lists do not carry them).
  const failureDetail = interrupted
    ? null
    : failureDetailShown(session as (SessionView & { failure_detail?: unknown }) | undefined);
  // v1.554.0 (next leaps 14-a): what the run was given before it started
  // ("Earlier work on record"), read off GET /sessions/{id} only.
  const told = startedWith(session as (SessionView & { told?: unknown }) | undefined);
  // Next leaps 15-c: what the run was given from memory, the chat reply's
  // own "From memory: N" line and pop-up, read off GET /sessions/{id} only.
  const memoryUsed = decodeMemoryUsed((session as (SessionView & { used?: unknown }) | undefined)?.used);
  const memoryMore = memoryUsed.length
    ? decodeUsedMore((session as (SessionView & { used_more?: unknown }) | undefined)?.used_more)
    : 0;

  /* ---- The receipt's words (v1.354.0, G20) -------------------------------
   * The task's first line is the title (the id sits behind a copy button);
   * the model server reads by the name the model menu gives it. */
  const { models: catalog } = useModels();
  const heading = session ? runTitle(session.task) : { title: RUN_TITLE_FALLBACK, full: null };
  const took = session ? secondsText(tookMs(session.created_at, session.finished_at)) : null;
  // The live line's clock counts the whole run, from the daemon's own stamp
  // (read as UTC — an unzoned stamp parsed as local time would be hours off).
  const runSince = session?.created_at ? Date.parse(normalizeIso(session.created_at)) : NaN;
  const agentRaw = (session?.agent_name ?? "").trim();
  const agentShown = session
    ? agentRaw
      ? agentDisplayName(bareMemberName(agentRaw), session.origin)
      : agentDisplayName(session.agent_type, session.origin)
    : "";
  // A custom or remote agent's name is shown as the user typed it; a
  // built-in id is cased by CSS (v1.315.0).
  const agentCustom = agentRaw.startsWith("custom:") || agentRaw.startsWith("remote:");
  // v1.360.1 (G21): where a FINISHED run ran ("local" / "cloud"), said beside
  // the model in the chat receipt's words (runPageWords.runWhere). The run's
  // own receipt is the read SessionFiles already makes (no second request);
  // until it lands, or when it cannot say, the /models row decides; unknown
  // says nothing. A run still going has not written its served model yet.
  const [receipt, setReceipt] = useState<SessionResult | null>(null);
  // A run stopped while it was still queued never reached a model (no agent
  // run in its transcript): saying "cloud" there would claim a message left
  // the network when nothing was sent, so it says nothing (review, v1.360.1).
  // v1.361.0: nor did a run the router refused before sending anything (its
  // agent run is saved before the first model call, so "a run exists" is not
  // the sign): only a step a model answered, its tokens, or a tool call it
  // asked for is (runPageWords.runReachedAModel).
  const reachedAModel = runReachedAModel(runs, tools, receipt?.session_id === id ? receipt : null);
  const where =
    session && !isActive && reachedAModel
      ? runWhere(session.provider, session.model, catalog, receipt?.session_id === id ? receipt : null)
      : null;
  const recordId = useId();
  const [recordOpen, setRecordOpen] = useState(false);

  /* ---- Live run stream (v1.166.0, B2): tokens + tool activity over SSE ----
   * `GET /sessions/{id}/stream` via the same hook chat uses for its agent
   * bubble. Opened ONCE per visit when the session is genuinely running (a
   * queued session has nothing to stream); the daemon closes the stream on the
   * terminal frame, at which point we fall back to the existing reload flow so
   * the transcript/summary cards take over. The once-guard is a ref: when the
   * stream closes, `runStream.active` flips false while `isActive` is still
   * true for a beat — restarting on that beat would loop forever. */
  const runStream = useRunStream({ textInState: false });
  const streamStartedRef = useRef(false);
  useEffect(() => {
    if (isActive && !isQueued && !streamStartedRef.current) {
      streamStartedRef.current = true;
      runStream.start(id);
    }
    // The cleanup MUST release the guard and stop the stream, or StrictMode's
    // dev-only mount→cleanup→mount cycle strands the page: the first mount sets
    // the ref and opens the stream, the simulated unmount runs useRunStream's
    // cleanup (which closes the socket WITHOUT flipping `active`), and the
    // remounted effect is then blocked by the still-true ref — `active` stays
    // true forever over a stream that no longer exists, showing a permanent
    // "Live run" card. stop() (not just close) keeps `active` truthful. This is
    // still loop-safe against the restart loop the guard exists for: a
    // terminal-frame close changes `runStream.active` but none of these deps,
    // so the effect never re-runs to reopen a finished stream; the
    // queued→active flip and a remount both re-run it with the ref reset.
    return () => {
      streamStartedRef.current = false;
      runStream.stop();
    };
    // start()/stop() are stable useCallbacks; the trigger is the status flip.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isActive, isQueued, id]);
  const wasStreamingRef = useRef(false);
  useEffect(() => {
    if (wasStreamingRef.current && !runStream.active) {
      // Stream just ended (terminal frame or transport drop) — refetch so the
      // finished transcript replaces the live strip.
      detail.reload();
      evaluation.reload();
    }
    wasStreamingRef.current = runStream.active;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runStream.active]);

  /* ---- Voice: speak the assistant's summary aloud (behind a toggle) ------- */
  // 37-d: the run's id goes with each sentence, so a Local only run is never
  // read by OpenAI's voice (the daemon reads the run's own row).
  const tts = useTTS({ sessionId: id });
  const summary = session?.summary ?? "";
  useEffect(() => {
    if (tts.enabled && summary) tts.speak(summary);
    // speak() dedupes identical text, so re-runs are harmless.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [summary, tts.enabled]);

  /* ---- Live feed: filter the global event stream to this session (FE-P1-6) */
  const { events } = useEvents(100, { sessionId: id });
  const sessionEvents = useMemo(
    () => events.filter((e) => e.session_id === id),
    [events, id],
  );
  /* ---- The run's plan (v1.350.0, lane C1): the chat's checklist ---------
   * A run that makes a plan (the decomposed lane) shows it in the Live run
   * card, under the phase line: the same checklist the chat's helper-agent
   * row shows, folded from this page's own plan.* events. A page opened on a
   * run already under way reads the daemon's copy once (plan.created came
   * before it was watching); a 404 (no plan, or an older daemon) leaves what
   * the events said, or nothing.
   * A run that goes live while this page is open on the same session (a
   * queued run promoted, or a run restarted under its own id; "Send a
   * follow-up" opens a NEW session's page) starts its checklist after the
   * newest event this page held while the session sat idle, so an earlier
   * run's plan (its events, or the daemon's copy read for it) never shows
   * as this one's. A page opened on a live run has no boundary: the whole
   * window is this run's. */
  const planLive = isActive && !isQueued;
  const planSinceRef = useRef<string | null>(null);
  if (!planLive) planSinceRef.current = events[0]?.id ?? null;
  const livePlan = useLivePlan({
    session: planLive ? id : null,
    events,
    boundary: planSinceRef.current,
    eager: true,
    hint: runStream.phase?.detail ?? null,
  });
  // The newest session-scoped event that warrants a refetch.
  const latestRefetch = sessionEvents.find((e) => REFETCH_EVENTS.has(e.type));
  /* Reload channel for SessionFiles (v1.168.0, P2): a finished session's
   * panel does not poll, but the SAME page's Time-travel feed can undo a
   * write — and an undo is a ledger row that arrives here as tool.executed.
   * Bumping the nonce makes the panel refetch so its counts/rows never
   * present a just-reverted handover as current. */
  const [filesNonce, setFilesNonce] = useState(0);
  // v1.333.0: one refetch per FRAME, and none while the window is hidden. A
  // busy run sends tool.executed in bursts, and each one re-read the whole
  // transcript, the evaluation and the files panel, minimised too. Now a
  // burst inside one frame costs one refetch, and frames that land while
  // hidden cost one refetch the moment the window is visible again.
  const visible = useDocumentVisible();
  const refetchOwedRef = useRef(false);
  const refetchFrameRef = useRef<number | null>(null);
  const refetchNow = useRef(() => {});
  refetchNow.current = () => {
    refetchOwedRef.current = false;
    detail.reload();
    evaluation.reload();
    setFilesNonce((n) => n + 1);
  };
  useEffect(() => {
    if (!latestRefetch) return;
    refetchOwedRef.current = true;
    if (!visible || refetchFrameRef.current !== null) return;
    refetchFrameRef.current = nextFrame(() => {
      refetchFrameRef.current = null;
      if (refetchOwedRef.current) refetchNow.current();
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [latestRefetch?.id]);
  useEffect(() => {
    if (visible && refetchOwedRef.current && refetchFrameRef.current === null) refetchNow.current();
  }, [visible]);
  useEffect(
    () => () => {
      if (refetchFrameRef.current !== null) cancelFrame(refetchFrameRef.current);
    },
    [],
  );

  /* ---- Lifecycle actions -------------------------------------------------- */
  const [acting, setActing] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [followup, setFollowup] = useState("");
  const actingRef = useRef(false);
  const actingGenRef = useRef(0);
  const interruptedLookupRef = useRef(false);
  const interruptedGenRef = useRef(0);
  const mountedRef = useRef(true);
  const idRef = useRef(id);
  idRef.current = id;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      actingRef.current = false;
      actingGenRef.current += 1;
      interruptedLookupRef.current = false;
      interruptedGenRef.current += 1;
    };
  }, []);

  /* ---- Files handover (v1.168.0, P2): preview target for SessionFiles rows
   * and TeamTree file chips. One state at the page level so both surfaces
   * drive the SAME embedded DocPreview (the chat right-rail component, reused
   * — never chat/page.tsx). */
  const [previewPath, setPreviewPath] = useState<string | null>(null);
  const [redirectNote, setRedirectNote] = useState<string | null>(null);

  const prevIdRef = useRef(id);

  // C7-D5 + C18-D6: clear per-run local drafts & UI state only when the route `id` actually changes.
  useEffect(() => {
    if (prevIdRef.current === id) return;
    prevIdRef.current = id;
    actingRef.current = false;
    actingGenRef.current += 1;
    interruptedLookupRef.current = false;
    interruptedGenRef.current += 1;
    setActing(null);
    setActionError(null);
    setFollowup("");
    setRedirectNote(null);
    setPreviewPath(null);
    setRecordOpen(false);
    setReceipt(null);
  }, [id]);

  async function stop() {
    if (actingRef.current || acting !== null) return;
    actingRef.current = true;
    const gen = ++actingGenRef.current;
    const startedId = idRef.current;
    setActing("stop");
    setActionError(null);
    try {
      await post(`/sessions/${encodeURIComponent(startedId)}/cancel`);
      if (mountedRef.current && actingGenRef.current === gen && idRef.current === startedId) detail.reload();
    } catch (err) {
      if (mountedRef.current && actingGenRef.current === gen && idRef.current === startedId) {
        setActionError(err instanceof ApiError ? err.message : String(err));
      }
    } finally {
      if (actingGenRef.current === gen && idRef.current === startedId) {
        actingRef.current = false;
        if (mountedRef.current) setActing(null);
      }
    }
  }

  async function rerun() {
    if (actingRef.current || acting !== null) return;
    actingRef.current = true;
    const gen = ++actingGenRef.current;
    const startedId = idRef.current;
    setActing("rerun");
    setActionError(null);
    try {
      const s = await post<SessionView>(`/sessions/${encodeURIComponent(startedId)}/rerun?wait=false`);
      if (!mountedRef.current || actingGenRef.current !== gen || idRef.current !== startedId) return;
      if (s?.id) {
        router.push(`/sessions/${encodeURIComponent(s.id)}`);
      } else {
        setActionError("Could not open the new run. Try refreshing your runs list.");
      }
    } catch (err) {
      if (mountedRef.current && actingGenRef.current === gen && idRef.current === startedId) {
        setActionError(err instanceof ApiError ? err.message : String(err));
      }
    } finally {
      if (actingGenRef.current === gen && idRef.current === startedId) {
        actingRef.current = false;
        if (mountedRef.current) setActing(null);
      }
    }
  }

  /** v1.455.0 (Wave F, item 13): the card's "No, tell it what to do instead".
   *  The card has declined the step; an agent run takes no note while it
   *  works, so the words wait in the follow-up box (and say so) until it has
   *  finished — a run that already finished is followed up at once. */
  const isActiveRef = useRef(isActive);
  isActiveRef.current = isActive;
  async function redirectRun(words: string): Promise<void> {
    const note = words.trim();
    if (!note) return;
    setFollowup(note);
    if (isActiveRef.current) {
      setRedirectNote(RUN_REDIRECT_KEPT);
      return;
    }
    await continueSession(note);
  }

  async function continueSession(words?: string) {
    if (actingRef.current || acting !== null) return;
    const message = (words ?? followup).trim();
    if (!message) return;
    actingRef.current = true;
    const gen = ++actingGenRef.current;
    const startedId = idRef.current;
    setRedirectNote(null);
    setActing("continue");
    setActionError(null);
    try {
      const s = await post<SessionView>(`/sessions/${encodeURIComponent(startedId)}/continue`, {
        message,
        wait: false,
        // v1.354.0 (G20): a follow-up to a run a restart cut off RESUMES its
        // own conversation (v1.337.0), the same as the restart Continue —
        // the run picks up where it was, with these words added.
        ...(restartOffer ? { resume: true } : {}),
      });
      if (!mountedRef.current || actingGenRef.current !== gen || idRef.current !== startedId) return;
      if (s?.id) {
        router.push(`/sessions/${encodeURIComponent(s.id)}`);
      } else {
        setActionError("Could not open the continued run. Try refreshing your runs list.");
      }
    } catch (err) {
      if (mountedRef.current && actingGenRef.current === gen && idRef.current === startedId) {
        setActionError(err instanceof ApiError ? err.message : String(err));
      }
    } finally {
      if (actingGenRef.current === gen && idRef.current === startedId) {
        actingRef.current = false;
        if (mountedRef.current) setActing(null);
      }
    }
  }

  /* v1.354.0 (G20): the restart Continue is the bell's and the Overview's own
   * (InterruptedJobActions: Continue with `resume: true`, or Dismiss). It
   * answers only "gone", and a continuation is a NEW run, so the page reads
   * the newest runs back and follows the one that Continue just started
   * (components/sessions/runPageWords.findContinuation — never a guess); a
   * mission is already on its way to its own screen; anything else (a
   * Dismiss) re-reads this run. */
  const interruptedPressRef = useRef(0);
  function onInterruptedGone() {
    if (!session || isMissionRow(session)) {
      detail.reload();
      return;
    }
    if (interruptedLookupRef.current) return;
    interruptedLookupRef.current = true;
    const startedId = idRef.current;
    const gen = ++interruptedGenRef.current;
    const since = interruptedPressRef.current || Date.now();
    const workspace = session.workspace_path;
    void (async () => {
      let next: string | null = null;
      try {
        try {
          const res = await get<{ sessions?: ContinuationRow[] }>("/sessions?limit=10");
          if (!mountedRef.current || idRef.current !== startedId || interruptedGenRef.current !== gen) return;
          next = findContinuation(res?.sessions, { id: startedId, workspace, since });
        } catch {
          next = null;
        }
        if (!mountedRef.current || idRef.current !== startedId || interruptedGenRef.current !== gen) return;
        if (next) router.push(`/sessions/${encodeURIComponent(next)}`);
        else detail.reload();
      } finally {
        if (interruptedGenRef.current === gen) {
          interruptedLookupRef.current = false;
        }
      }
    })();
  }

  async function remove() {
    if (actingRef.current || acting !== null) return;
    actingRef.current = true;
    const gen = ++actingGenRef.current;
    const startedId = idRef.current;
    setActing("delete");
    setActionError(null);
    try {
      await del(`/sessions/${encodeURIComponent(startedId)}`);
      if (!mountedRef.current || actingGenRef.current !== gen || idRef.current !== startedId) return;
      router.push("/sessions");
    } catch (err) {
      if (actingGenRef.current === gen && idRef.current === startedId) {
        actingRef.current = false;
        if (mountedRef.current) {
          setActionError(err instanceof ApiError ? err.message : String(err));
          setActing(null);
        }
      }
    }
  }

  function exportUrl(format: "md" | "json") {
    const base = `${API_BASE}/sessions/${encodeURIComponent(id)}/export?format=${format}`;
    const t = ijToken();
    return t ? `${base}&token=${encodeURIComponent(t)}` : base;
  }

  return (
    <PageShell>
      <Reveal>
        {/* v1.354.0 (G20): the run is titled by what it was asked (its first
            line, plain text, clipped; the whole task on demand), never
            "Session / session_7b32…" — the id sits behind a copy button.
            Back goes back to where the user came from (a chat, the board)
            when there is somewhere to go, else to the list of runs. */}
        <PageHeader
          title={heading.title}
          subtitle={heading.full ?? undefined}
          actions={
            <>
              <CopyIconButton text={id} title="Copy run id" />
              <Link
                href="/sessions"
                data-testid="run-back"
                title="Back to where you were"
                onClick={(e) => {
                  if (e.defaultPrevented || e.button !== 0) return;
                  if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
                  if (typeof window === "undefined" || window.history.length <= 1) return;
                  if (typeof router.back !== "function") return;
                  e.preventDefault();
                  router.back();
                }}
                className="flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/[0.03] px-3 py-1.5 text-sm text-zinc-300 transition-colors hover:border-white/20 hover:text-zinc-100"
              >
                <ArrowLeft size={14} /> Back
              </Link>
            </>
          }
        />
      </Reveal>

      {offline && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}
      {notFound && (
        <Reveal>
          <Card>
            <Empty>Session not found.</Empty>
          </Card>
        </Reveal>
      )}

      {detail.loading && !matchedDetail ? (
        <Reveal>
          <Card title="Loading session" icon={<FileText size={15} />}>
            <SkeletonRows rows={5} />
          </Card>
        </Reveal>
      ) : !offline && !notFound && detail.error && !matchedDetail ? (
        <Reveal>
          <Card>
            <DataError error={detail.error} what="this agent run" onRetry={detail.reload} />
          </Card>
        </Reveal>
      ) : session ? (
        <>
          {/* Trust posture (v1.298.0): ONE line under the header when the run
              is in low trust — the daemon's reason, and what that means. A
              full-trust (or untagged) run shows nothing here. */}
          {session.trust === "low" && (
            <Reveal>
              <div
                data-testid="trust-banner"
                role="status"
                className="flex items-start gap-2 rounded-xl border border-amber-400/30 bg-amber-400/10 px-3.5 py-2.5 text-[13px] text-amber-200"
              >
                <ShieldAlert size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
                <span>
                  This run is in low trust
                  {session.trust_reason?.trim() ? `: ${session.trust_reason.trim()}` : ""}.
                  {/* v1.356.0 integrate (G77): the chip's own words (lib/trustWords). */}
                  {" "}
                  {LOW_TRUST_CANNOT}
                </span>
              </div>
            </Reveal>
          )}
          <Reveal>
            <Card
              title="Summary"
              icon={<FileText size={15} />}
              right={
                <span className="flex items-center gap-2">
                  {tts.supported && (
                    <button
                      type="button"
                      onClick={tts.toggle}
                      title={
                        tts.enabled
                          ? "Voice on: Iron Jarvis reads replies aloud"
                          : "Voice off: click to hear replies"
                      }
                      aria-pressed={tts.enabled}
                      className={`inline-flex h-7 w-7 items-center justify-center rounded-lg border transition-colors ${
                        tts.enabled
                          ? "border-accent/40 text-accent-soft"
                          : "border-white/10 text-zinc-400 hover:border-white/20 hover:text-zinc-200"
                      }`}
                    >
                      {tts.enabled ? <Volume2 size={14} /> : <VolumeX size={14} />}
                    </button>
                  )}
                  {/* Origin chip (v1.168.0): who started this session — a
                      scheduled/automated session says so where the user reads
                      its outcome. Renders nothing when origin is absent. */}
                  <OriginChip origin={session.origin} />
                  <TrustChip
                    trust={session.trust}
                    reason={session.trust_reason}
                    taintedAt={session.tainted_at}
                  />
                  {session.provider === "mock" && <MockChip />}
                  {/* v1.232.0 (audit T5): ONE chip per session when any shell
                      call ran on the native runtime with the policy
                      unenforced — read off the ledger rows, so it is true for
                      a finished session too, not only while events stream. */}
                  {tools.some((t) => t.confinement === "native-unconfined") && (
                    <ConfinementChip />
                  )}
                  {/* "queued" predates statusTone's table — style it here so it
                      reads as "parked", not the slate unknown-status grey. */}
                  {/* Amber "Waiting for you · tool" / "Completed · needs you"
                      / "Completed · with failures" (v1.227.0); the plain
                      status badge only when it tells the truth. */}
                  {/* v1.354.0 (G20): a run a restart cut off reads
                      "Interrupted" (the badge reads `interrupted_at`). */}
                  <SessionStatusBadge
                    session={session}
                    tone={isQueued ? "violet" : undefined}
                  />
                </span>
              }
            >
              <div className="mb-4 flex items-start gap-2.5 text-[15px] text-zinc-100">
                <StatusDot status={session.status} className="mt-1.5" />
                {/* Leap 08-b: a goal's try in its goal's words; the list
                    block the daemon adds for the model is shown by the
                    goal's list panel below, never as the task. */}
                <span data-testid="run-task">{withoutGoalList(session.task)}</span>
              </div>
              {/* v1.354.0 (G20): a run a restart cut off says so in words, in
                  the warn tone (never a red failure), with the same Continue /
                  Dismiss the bell and the Overview offer. Continue RESUMES the
                  run's own conversation; the page then follows the new run. */}
              {interrupted && (
                <div
                  data-testid="session-interrupted"
                  role="status"
                  className="mb-4 text-[13px]"
                  onClickCapture={() => {
                    interruptedPressRef.current = Date.now();
                  }}
                >
                  <div className="flex items-center gap-2 font-medium text-tone-warn">
                    <History size={14} aria-hidden="true" className="shrink-0" />
                    <span>{RESTART_WORDS}</span>
                  </div>
                  {restartOffer ? (
                    <>
                      {!goalTry && (
                        <p className="mt-0.5 text-zinc-400">
                          Continue picks up its own conversation where it left off.
                        </p>
                      )}
                      <InterruptedJobActions
                        job={{
                          id: session.id,
                          task: session.task,
                          agentType: session.agent_type,
                          interruptedAt: session.interrupted_at ?? "",
                          origin: session.origin ?? null,
                          projectId: session.project_id ?? null,
                        }}
                        onGone={onInterruptedGone}
                      />
                    </>
                  ) : (
                    <p data-testid="session-interrupted-part" className="mt-0.5 text-zinc-400">
                      It was part of a bigger task. Continue that task instead.
                    </p>
                  )}
                </div>
              )}
              {summaryShown && (
                // The summary is model-written markdown (v1.230.0, U2): it
                // renders through the shared chat renderer, never as raw text
                // with its asterisks showing. v1.314.0 (UX wave 2): it sits
                // DIRECTLY under the task — what the agent produced is read
                // first; the folder and model below are the record.
                <div
                  data-testid="session-summary"
                  className="mb-4 rounded-xl border border-white/[0.05] bg-white/[0.02] px-3 py-2.5 text-sm text-zinc-300"
                >
                  <Markdown content={summaryShown} />
                </div>
              )}
              {failureDetail && (
                <details data-testid="session-failure-details" className="-mt-2 mb-4 px-1 text-xs text-zinc-500">
                  <summary className="cursor-pointer select-none hover:text-zinc-300">{DETAILS_WORDS}</summary>
                  <p
                    data-testid="session-failure-technical"
                    className="mt-1.5 whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-zinc-400"
                  >
                    {failureDetail}
                  </p>
                </details>
              )}
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
                {/* v1.315.0 (one AI identity): a mission's coordinator is
                    "Jarvis"; any other id keeps its text, title-cased by CSS;
                    the raw id stays in the title. */}
                {/* v1.354.0 (G20): the roster name the door recorded
                    (`agent_name`, "custom:tax-preparer" → "tax-preparer"),
                    never only the base type a custom agent runs on; the raw
                    name stays in the title. */}
                <Meta
                  label="Agent"
                  value={
                    <span
                      title={agentRaw || session.agent_type}
                      className={agentCustom ? undefined : "capitalize"}
                    >
                      {agentShown}
                    </span>
                  }
                />
                {/* v1.314.0: the model in words ("Demo model (scripted)",
                    "OpenAI · gpt-x"); the raw provider / model is the record
                    of what ran, so it stays in the title. v1.354.0 (G20): a
                    model server the user set up reads by the name the model
                    menu gives it, not "fleet-a1b2c3". v1.360.1 (G21): a
                    finished run adds where it ran, quietly ("· local" /
                    "· cloud", the chat receipt's words; why on hover). */}
                <Meta
                  label="Model"
                  value={
                    <>
                      <span title={`${session.provider} / ${session.model}`}>
                        {runModelWords(session.provider, session.model, catalog)}
                      </span>
                      {where?.tail && (
                        <span data-testid="run-where" title={where.title} className="text-zinc-500">
                          {` · ${where.tail}`}
                        </span>
                      )}
                    </>
                  }
                />
                <Meta label="Created" value={clockTime(session.created_at)} />
                <Meta label="Finished" value={clockTime(session.finished_at)} />
                {/* v1.354.0 (G20): how long it took, in the chat receipt's
                    clock words ("2 min 5 s"); nothing while it runs. */}
                {took && <Meta label="Took" value={<span data-testid="run-took">{took}</span>} />}
                {/* v1.314.0: one truncated line (it used to wrap to three)
                    — the full path in the title and one press to copy. */}
                <Meta
                  label="Folder"
                  className="sm:col-span-2"
                  value={
                    <span className="flex min-w-0 items-center gap-1">
                      <span
                        className="truncate font-mono text-xs text-zinc-400"
                        title={session.workspace_path}
                      >
                        {session.workspace_path}
                      </span>
                      {session.workspace_path && (
                        <CopyIconButton
                          text={session.workspace_path}
                          title="Copy folder path"
                          className="grid h-5 w-5 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
                        />
                      )}
                    </span>
                  }
                />
                {/* v1.554.0 (next leaps 14-a): what the run was given before
                    it started, quietly; nothing when it was given none. */}
                {told.length > 0 && (
                  <Meta
                    label={STARTED_WITH_LABEL}
                    value={<span data-testid="run-started-with">{told.join(", ")}</span>}
                  />
                )}
              </div>
              {/* Next leaps 15-c: "From memory: N", quiet, under what the run
                  started with; a press opens what it was given. */}
              {memoryUsed.length > 0 && session && (
                <div data-testid="run-memory" className="-ml-1.5 mt-2 flex flex-wrap items-center">
                  <MemoryUsed items={memoryUsed} more={memoryMore} sessionId={session.id} />
                </div>
              )}
              {(inTok > 0 || outTok > 0) && (
                <div className="mt-4 flex flex-wrap items-center gap-2">
                  <span className="text-[11px] font-medium uppercase tracking-[0.1em] text-zinc-400">
                    Tokens
                  </span>
                  {inTok > 0 && (
                    <Badge value={`${inTok.toLocaleString()} in`} tone="violet" />
                  )}
                  {outTok > 0 && (
                    <Badge value={`${outTok.toLocaleString()} out`} tone="cyan" />
                  )}
                </div>
              )}
            </Card>
          </Reveal>

          {/* PAUSED FOR THE USER (v1.227.0, A4). The run is holding a tool
              call and waiting for a decision; until now this page showed it
              as "active" and the only answer path was the bell (≤15 s poll)
              or the chat thread that launched it. Same card, same
              POST /chat/approvals/{id} route as chat's own ask — one answer
              path serves every surface. Keyed on the approval id so a
              second ask after the first is answered mounts a fresh card. */}
          {session.waiting_on?.approval_id && (
            <Reveal>
              <div data-testid="session-approval" className="max-w-[640px]">
                <ApprovalCard
                  key={session.waiting_on.approval_id}
                  // v1.352.0 (G24): an agent run's ask — the wider answer is
                  // "Allow for this run" (the card infers it too; said here).
                  scope="run"
                  approval={{
                    id: session.waiting_on.approval_id,
                    callId: "",
                    tool: session.waiting_on.tool,
                    // v1.247.0: a batched ask's count rides the row.
                    count: (session.waiting_on as { count?: number }).count,
                    // v1.299.0: the daemon's "always" offer rides the row too;
                    // absent on an older daemon = the three answers of today.
                    canAlways: session.waiting_on.can_always === true,
                    // v1.505.0: where "Always" keeps the grant, so the card
                    // says "Always for this schedule" / "... workflow".
                    alwaysScope: session.waiting_on.always_scope,
                    argsHash: session.waiting_on.args_hash,
                    // v1.352.0 (G25): the undo line, when the daemon said.
                    ...(typeof session.waiting_on.reversible === "boolean"
                      ? { reversible: session.waiting_on.reversible }
                      : {}),
                    // v1.455.0 (Wave F, item 13): with the daemon's `why` the
                    // card is the short one, with its redirect.
                    ...askWhyOf(session.waiting_on),
                  }}
                  // H-3: a goal's try is never followed up from here.
                  onRedirect={goalTry ? undefined : redirectRun}
                />
              </div>
            </Reveal>
          )}
          {redirectNote && (
            <p data-testid="session-redirect-note" role="status" className="max-w-[640px] text-[12px] text-zinc-400">
              {redirectNote}
            </p>
          )}

          {/* Worklist (v1.174.0, P3) — "12 of 26 done", counted from the
              durable per-item record rather than read out of the run's prose.
              Sits directly under the Summary because on a bulk job it answers
              the question the summary could not: a run that stopped at its step
              ceiling still says exactly what it finished and what is left.
              Renders nothing for a session that queued no items, which is
              almost all of them. */}
          <WorklistPanel key={`worklist:${id}`} sessionId={id} active={isActive} />

          {/* Files handover (v1.168.0, P2) — what this session's tool ledger
              says it wrote, previewable/downloadable right here. Renders
              nothing when the session produced no files.
              v1.315.0 (UX wave 3, "reads as a story"): it sits right under
              the Summary (and the worklist), BEFORE Run controls — what the
              run made is the second thing a reader wants, after what it
              said. The raw record (live feed, Time-travel, runs, tool
              table) still follows below, nothing removed. */}
          <SessionFiles
            key={`files:${id}`}
            sessionId={id}
            workspacePath={session.workspace_path}
            active={isActive}
            onPreview={setPreviewPath}
            reloadNonce={filesNonce}
            onResult={setReceipt}
          />

          {/* Embedded preview for a handed-over file — the chat's DocPreview,
              driven by SessionFiles rows AND TeamTree file chips. */}
          {previewPath && (
            <Reveal>
              <div className="h-[34rem]" data-testid="session-doc-preview">
                <DocPreview
                  path={previewPath}
                  onClose={() => setPreviewPath(null)}
                />
              </div>
            </Reveal>
          )}

          {/* Lifecycle controls */}
          <Reveal>
            <Card title="Run controls" icon={<Wrench size={15} />}>
              <div className="flex flex-wrap items-center gap-2">
                {isActive && (
                  <button
                    type="button"
                    onClick={stop}
                    disabled={acting !== null}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-3 py-1.5 text-sm font-medium text-zinc-300 transition-colors hover:border-amber-500/40 hover:text-amber-300 disabled:opacity-50"
                  >
                    {acting === "stop" ? (
                      <LoaderInline label="Stopping…" />
                    ) : (
                      <>
                        <Square size={14} /> Stop
                      </>
                    )}
                  </button>
                )}
                {!goalTry && (
                  <button
                    type="button"
                    onClick={rerun}
                    disabled={acting !== null}
                    title="Clone this session and run it again"
                    className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-3 py-1.5 text-sm font-medium text-zinc-300 transition-colors hover:border-accent/40 hover:text-accent-soft disabled:opacity-50"
                  >
                    {acting === "rerun" ? (
                      <LoaderInline label="Rerunning…" />
                    ) : (
                      <>
                        <RotateCw size={14} /> Rerun
                      </>
                    )}
                  </button>
                )}
                <a
                  href={exportUrl("md")}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-3 py-1.5 text-sm font-medium text-zinc-300 transition-colors hover:border-white/20 hover:text-zinc-100"
                >
                  <Download size={14} /> Export .md
                </a>
                <a
                  href={exportUrl("json")}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-3 py-1.5 text-sm font-medium text-zinc-300 transition-colors hover:border-white/20 hover:text-zinc-100"
                >
                  <Download size={14} /> Export .json
                </a>
                <ConfirmButton
                  label="Delete session"
                  confirmLabel="Confirm delete?"
                  // v1.504.0 (north-star plan 4.2): a Delete MOVES the run.
                  title="Moves this run to the app's trash: the files it wrote, and its record (kept there 30 days). Your own folder is never moved."
                  disabled={acting !== null}
                  onConfirm={remove}
                  className="!px-3 !py-1.5 !text-sm"
                />
              </div>

              {/* H-3: a goal's try says where its work goes on instead (the
                  interrupted note above already says it for a cut-off try). */}
              {goalTry && !(interrupted && restartOffer) && <GoalTryDoorsNote className="mt-3" />}
              {/* Continue: a follow-up that reuses the same workspace */}
              {!goalTry && (
                <div className="mt-3 flex flex-wrap items-stretch gap-2">
                  <input
                    value={followup}
                    disabled={acting !== null}
                    onChange={(e) => setFollowup(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                      if (e.key === "Enter" && !e.shiftKey) {
                        e.preventDefault();
                        void continueSession();
                      }
                    }}
                    placeholder="Send a follow-up (reuses this workspace)…"
                    className="min-w-[200px] flex-1 rounded-lg border border-white/[0.08] bg-ink-900/80 px-3 py-1.5 text-sm text-zinc-100 outline-none transition-colors placeholder:text-zinc-600 focus:border-accent/60 disabled:opacity-50"
                  />
                  <button
                    type="button"
                    onClick={() => void continueSession()}
                    disabled={acting !== null || !followup.trim()}
                    className="btn-accent !py-1.5"
                  >
                    {acting === "continue" ? (
                      <LoaderInline label="Sending…" />
                    ) : (
                      <>
                        <Send size={14} /> Send
                      </>
                    )}
                  </button>
                </div>
              )}

              {actionError && (
                <div className="mt-3">
                  <ErrorNote>{actionError}</ErrorNote>
                </div>
              )}
            </Card>
          </Reveal>

          {/* Live run stream (v1.166.0, B2): tokens + tool cards as they happen.
              Only while the SSE stream is open — once the daemon sends the
              terminal frame, the reload flow above swaps in the real transcript. */}
          {runStream.active && (
            <Reveal>
              <Card
                title="Live run"
                icon={<Radio size={15} />}
                right={
                  /* v1.354.0 (G20): the run's phase in the chat's words
                     (lib/stepWords.phaseLabel — "Planning the work", never
                     the raw "planning"); before the daemon names one, it is
                     simply working. */
                  runStream.phase ? (
                    <span data-testid="live-run-phase" className="text-[11px] text-accent-soft/80">
                      {runStream.phase.detail
                        ? `${phaseLabel(runStream.phase.phase).replace(/…$/, "")} — ${runStream.phase.detail}`
                        : phaseLabel(runStream.phase.phase)}
                    </span>
                  ) : (
                    <span data-testid="live-run-phase" className="text-[11px] text-zinc-500">
                      Working…
                    </span>
                  )
                }
              >
                {livePlan ? <PlanChecklist plan={livePlan} className="mb-2.5" /> : null}
                {/* v1.354.0 (G20): the run's steps as the chat's quiet rows
                    ("Working for 12 s · read 2 files", then the newest steps
                    in words), never a row of monospace tool-id chips. */}
                {runStream.tools.length > 0 && (
                  <div className="mb-2.5">
                    <LiveToolRows
                      cards={runStream.tools}
                      since={Number.isFinite(runSince) ? runSince : null}
                    />
                  </div>
                )}
                <LiveRunText stream={runStream} />
              </Card>
            </Reveal>
          )}

          {/* Team + blackboard (v1.166.0, B3) — both render nothing for a
              solo session, so most pages are unchanged. */}
          <TeamTree
            key={`team:${id}`}
            sessionId={id}
            active={isActive}
            onPreviewFile={setPreviewPath}
          />
          <BlackboardPanel key={`blackboard:${id}`} sessionId={id} active={isActive} />

          {/* Live activity feed (filtered to this session) */}
          <Reveal>
            <Card
              title="Live activity"
              icon={<Radio size={15} />}
              right={
                <span className="text-[11px] text-zinc-500">
                  {sessionEvents.length} event{sessionEvents.length === 1 ? "" : "s"}
                </span>
              }
            >
              {sessionEvents.length === 0 ? (
                // v1.315.0: "No live events yet" is only true while the run
                // can still produce some. A FINISHED run says it is over and
                // points at the record of every step (Time-travel, below).
                // A finished run gets ONE quiet line, not a tall empty box.
                isActive ? (
                  <Empty icon={<Radio size={22} />}>
                    No live events yet. New activity streams in here as the agent works.
                  </Empty>
                ) : (
                  <p className="text-xs text-zinc-500">
                    This run has finished. Every step it took is in the Full record below.
                  </p>
                )
              ) : (
                <div className="max-h-72 space-y-1 overflow-y-auto font-mono text-xs">
                  {sessionEvents.slice(0, 30).map((e) => {
                    // v1.232.0 (audit U9): the human label chat already uses
                    // for the same events; the raw type stays on hover for
                    // anyone who wants it. v1.354.0 (G20): a tool step in the
                    // chat's step words and every other event in the
                    // Time-travel feed's words — never the payload as JSON.
                    const words = liveEventWords(e);
                    return (
                      <div
                        key={e.id}
                        data-testid="live-activity-row"
                        className="flex items-start gap-2 rounded-lg border border-white/[0.04] bg-white/[0.015] px-2.5 py-1.5"
                      >
                        <span className="shrink-0 text-zinc-600">{clockTime(e.ts)}</span>
                        <span className="shrink-0 text-accent-soft/80" title={e.type}>
                          {words.label}
                        </span>
                        <span className="min-w-0 flex-1 truncate text-zinc-400">{words.detail}</span>
                      </div>
                    );
                  })}
                </div>
              )}
            </Card>
          </Reveal>

          {/* Feedback — how did I do? */}
          <Reveal>
            <SessionFeedback sessionId={id} />
          </Reveal>

          {/* Review (only when present) */}
          {review.data && !(review.error && review.error.status === 404) && (
            <Reveal>
              <ReviewPanel
                sessionId={id}
                review={review.data}
                onAction={() => {
                  review.reload();
                  detail.reload();
                }}
              />
            </Reveal>
          )}

          {/* THE FULL RECORD (v1.354.0, G20). Everything above is the receipt:
              what was asked, what it said, what it made, how long it took.
              The raw record (every action in Time-travel with its undo, the
              evaluation, the agent-run and tool tables, and the model calls) is
              one quiet chevron below it, closed until asked for. The cards
              are the same cards; only the fold is new. */}
          <Reveal>
            <button
              type="button"
              data-testid="full-record-toggle"
              aria-expanded={recordOpen}
              aria-controls={recordId}
              onClick={() => setRecordOpen((v) => !v)}
              className="flex min-w-0 items-center gap-2 text-left text-[13px] leading-5 text-zinc-500 transition-colors hover:text-zinc-300 focus-visible:text-zinc-300 focus-visible:underline focus-visible:underline-offset-[3px] focus-visible:outline-none motion-reduce:transition-none"
            >
              <ChevronRight
                size={14}
                aria-hidden="true"
                className={`shrink-0 transition-transform motion-reduce:transition-none ${recordOpen ? "rotate-90" : ""}`}
              />
              <span className="font-medium text-zinc-400">Full record</span>
              <span className="min-w-0 truncate">
                · every action, with undo, the checks and the raw tables
              </span>
            </button>
          </Reveal>
          {recordOpen && (
            <div id={recordId} data-testid="full-record" className="space-y-6">
              {/* Time-travel — replay every action/token/decision, undo what allows */}
              <Card
                title="Time-travel"
                icon={<History size={15} />}
                right={
                  <span className="text-[11px] text-zinc-500">
                    every action this run took, newest first — undo what allows it
                  </span>
                }
              >
                <TimeTravelFeed sessionId={id} />
              </Card>

              {/* Evaluation */}
              <Card title="Evaluation" icon={<Gauge size={15} />}>
                {evaluation.error && evaluation.error.status === 404 ? (
                  <Empty icon={<Gauge size={22} />}>No evaluation recorded for this session.</Empty>
                ) : evaluation.loading && !evaluation.data ? (
                  <SkeletonRows rows={2} />
                ) : evaluation.data ? (
                  <div className="grid grid-cols-2 gap-4 md:grid-cols-5">
                    <Stat label="Completion" value={pct(evaluation.data.completion)} accent />
                    <Stat label="Tool success" value={pct(evaluation.data.tool_success_rate)} />
                    <Stat label="Tool calls" value={evaluation.data.tool_calls} />
                    <Stat label="Steps" value={evaluation.data.step_count} />
                    <Stat label="Latency" value={`${num(evaluation.data.latency_s)}s`} />
                  </div>
                ) : (
                  <Empty>No evaluation.</Empty>
                )}
              </Card>

              {/* Transcript: agent runs */}
              <Card title={`Agent runs · ${runs.length}`} icon={<ListTree size={15} />}>
                {runs.length === 0 ? (
                  <Empty>No agent runs.</Empty>
                ) : (
                  <div className="-mx-1 overflow-x-auto">
                    <table className="w-full text-left text-sm">
                      <thead>
                        <tr className="border-b hairline text-[12px] font-medium text-zinc-400">
                          <th className="px-2 py-2.5 font-medium">Run</th>
                          <th className="px-2 py-2.5 font-medium">Agent</th>
                          <th className="px-2 py-2.5 font-medium">State</th>
                          <th className="px-2 py-2.5 font-medium">Steps</th>
                          <th className="px-2 py-2.5 font-medium">Parent</th>
                          <th className="px-2 py-2.5 font-medium">Result</th>
                        </tr>
                      </thead>
                      <tbody>
                        {runs.map((r) => (
                          <tr
                            key={r.id}
                            className="border-b border-white/[0.04] align-top last:border-0 hover:bg-white/[0.02]"
                          >
                            <td className="px-2 py-2.5 font-mono text-[11px] text-zinc-500">
                              {shortId(r.id)}
                            </td>
                            <td className="px-2 py-2.5 text-zinc-300">{r.agent_type}</td>
                            <td className="px-2 py-2.5">
                              <Badge value={r.state} />
                            </td>
                            <td className="px-2 py-2.5 text-zinc-400">{r.steps}</td>
                            <td className="px-2 py-2.5 font-mono text-[11px] text-zinc-600">
                              {r.parent_id ? shortId(r.parent_id) : "—"}
                            </td>
                            <td className="max-w-sm px-2 py-2.5 text-zinc-400">
                              <span className="line-clamp-2">{r.result || "—"}</span>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </Card>

              {/* Transcript: tool invocations */}
              <Card title={`Tool invocations · ${tools.length}`} icon={<Wrench size={15} />}>
                {tools.length === 0 ? (
                  <Empty>{detailsRemoved ?? "No tool invocations."}</Empty>
                ) : (
                  <div className="-mx-1 overflow-x-auto">
                    <table className="w-full text-left text-sm">
                      <thead>
                        <tr className="border-b hairline text-[12px] font-medium text-zinc-400">
                          <th className="px-2 py-2.5 font-medium">Tool</th>
                          <th className="px-2 py-2.5 font-medium">Verdict</th>
                          <th className="px-2 py-2.5 font-medium">OK</th>
                          <th className="px-2 py-2.5 font-medium">Output</th>
                        </tr>
                      </thead>
                      <tbody>
                        {tools.map((t) => (
                          <tr
                            key={t.id}
                            className="border-b border-white/[0.04] align-top last:border-0 hover:bg-white/[0.02]"
                          >
                            <td className="px-2 py-2.5 font-mono text-zinc-200">{t.tool}</td>
                            <td className="px-2 py-2.5">
                              <Badge value={t.verdict} />
                            </td>
                            <td className="px-2 py-2.5">
                              <Badge value={t.ok ? "ok" : "failed"} />
                            </td>
                            <td className="max-w-md px-2 py-2.5">
                              <span className="line-clamp-2 font-mono text-xs text-zinc-400">
                                {/* v1.420.2: never the shell tool's sandbox
                                    note to the model (lib/stepDetail). */}
                                {withoutRuntimeNotes(t.output ?? "").text.trim() || "—"}
                              </span>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </Card>

              <TracesPanel sessionId={id} />
            </div>
          )}
        </>
      ) : null}
    </PageShell>
  );
}

function Meta({
  label,
  value,
  className = "",
}: {
  label: string;
  value: React.ReactNode;
  className?: string;
}) {
  // min-w-0 lets a long value (the folder path) truncate inside its grid cell.
  return (
    <div className={`min-w-0 ${className}`}>
      <div className="text-[11px] font-medium uppercase tracking-[0.1em] text-zinc-400">
        {label}
      </div>
      <div className="mt-1 text-sm text-zinc-200">{value}</div>
    </div>
  );
}
