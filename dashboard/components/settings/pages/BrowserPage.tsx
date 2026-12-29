"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  ShieldAlert,
  Bot,
  ShieldCheck,
  Power,
  PowerOff,
  Plus,
  X,
  Check,
  Globe,
  Eye,
  MousePointerClick,
  Keyboard,
  Camera,
  Navigation,
  ScanEye,
  Footprints,
  Lock,
  UserCheck,
  Inbox,
  RefreshCw,
  MonitorPlay,
  History,
  ChevronDown,
  ChevronRight,
  type LucideIcon,
} from "lucide-react";
import { post, ApiError } from "@/lib/api";
import { useApi, usePolledApi } from "@/lib/useApi";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { useEvents } from "@/lib/useEvents";
import type { ComputerUseStatus, Approval } from "@/lib/types";
import {
  Card,
  OfflineHint,
  SkeletonRows,
  ErrorNote,
  DataError,
  Empty,
  LoaderInline,
  Dot,
} from "@/components/ui";
import { timeAgo } from "@/lib/format";
import { PageHeader } from "@/components/PageHeader";
import { PageShell, Reveal } from "@/components/motion";
import { YourBrowserCard } from "@/components/browser/YourBrowserCard";
import { BrowsingPreferencesCard } from "@/components/browser/BrowsingPreferencesCard";
import { JarvisBrowserCard } from "@/components/browser/JarvisBrowserCard";
import { PageGrid } from "@/components/PageGrid";
// v1.353.0 (G54): the app's one "Denied" sentence (dependency-free), and
// (integrate) the app's one pair of answer words — the queue card says
// "Allow once" / "Deny" like every other ask (an approval here lets the
// agent's next identical step run ONCE, so "once" is literally true).
import { ALLOW_ONCE, DENY, answeredLine } from "@/lib/approvalWords";
import { queueRunWords, targetWords, typedValueWords } from "@/lib/browserQueueWords";

/* -------------------------------------------------------------------------- */
/*  Local contracts (daemon additions not yet in lib/types)                    */
/* -------------------------------------------------------------------------- */

/** Approvals now carry the page screenshot taken when approval was requested
 *  ("" when absent). Optional so older daemons without the field still type. */
type ApprovalWithScreenshot = Approval & { screenshot_b64?: string };

/** GET /computeruse/screen — the browser's most recent screenshot, refreshed
 *  after every page-changing agent action. */
interface LiveScreen {
  image_b64: string;
  url: string;
  at: string;
}

interface LiveScreenState {
  screen: LiveScreen | null;
  enabled: boolean;
}

/** GET /computeruse/runs?limit=20 — recent run history, newest first. */
interface RunSummary {
  id: string;
  task: string;
  status: string;
  ok: boolean | null;
  started_at: string | null;
  finished_at: string | null;
}

/** GET /computeruse/runs/{id} — the full run row incl. its recorded trace. */
interface RunDetail {
  id: string;
  task: string;
  status: string;
  steps: number;
  trace_json: string;
  created_at?: string | null;
  finished_at?: string | null;
}

/** One TraceRecorder entry (computeruse/trace.py): monotonic seq + kind, with
 *  kind-specific fields (action/result/screenshot/error/artifact/note/approval). */
interface TraceEntry {
  seq?: number;
  ts?: string;
  kind?: string;
  [key: string]: unknown;
}

/* -------------------------------------------------------------------------- */
/*  Action vocabulary (mirrors the daemon's ActionKind / READ_ONLY_KINDS)      */
/* -------------------------------------------------------------------------- */

interface ActionMeta {
  kind: string;
  label: string;
  icon: LucideIcon;
  /** Read-only actions only observe remote state — the safe default. */
  readonly: boolean;
  hint: string;
}

// v1.314.0: each row LEADS with a plain label; the kind id (what the policy
// and the API speak) stays in the row's title + data-kind, and every toggle
// still calls toggleAction(kind) with the original id.
const ACTIONS: ActionMeta[] = [
  { kind: "navigate", label: "Open a page", icon: Navigation, readonly: true, hint: "Only sites on your list" },
  { kind: "read", label: "Read the page", icon: Eye, readonly: true, hint: "Reads the page's text and buttons" },
  { kind: "extract", label: "Pull out data", icon: ScanEye, readonly: true, hint: "Copies details like a table or a price from the page" },
  { kind: "screenshot", label: "Take a screenshot", icon: Camera, readonly: true, hint: "Saves a picture of the page" },
  { kind: "wait", label: "Wait", icon: Footprints, readonly: true, hint: "Pauses between steps" },
  { kind: "click", label: "Click", icon: MousePointerClick, readonly: false, hint: "Can change things on the site" },
  { kind: "type", label: "Type", icon: Keyboard, readonly: false, hint: "Passwords and personal details ask you first" },
  { kind: "screenshot_click", label: "Click by picture (last resort)", icon: Camera, readonly: false, hint: "Clicks a spot on a screenshot — higher risk" },
];

/** v1.314.0: the isolation chip is built from the REAL config value. A known
 *  value gets plain words (the raw value stays in the chip's title); an
 *  unknown one is shown as itself — never dressed up as something safer. The
 *  agent browser launches an isolated, incognito context (computeruse/
 *  browser.py), which is what "isolated" means here. */
const ISOLATION_LABEL: Record<string, string> = {
  isolated: "A private, throwaway browser",
};

/* -------------------------------------------------------------------------- */
/*  Domain normalisation                                                       */
/* -------------------------------------------------------------------------- */

function normalizeDomain(raw: string): string {
  return raw
    .trim()
    .toLowerCase()
    .replace(/^https?:\/\//, "")
    .replace(/\/.*$/, "")
    .replace(/^\.+/, "");
}

function sameSet(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false;
  const sb = new Set(b);
  return a.every((x) => sb.has(x));
}

/* -------------------------------------------------------------------------- */
/*  Read-only chip                                                             */
/* -------------------------------------------------------------------------- */

function Chip({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    // v1.447.0 (calm sweep): a quiet "label value" pair, not a boxed,
    // capitalised pill (it sat inside a card already).
    <div className="flex items-center gap-1.5 py-1">
      <span className="text-[12px] text-zinc-500">{label}</span>
      <span className="text-sm font-medium tabular-nums text-zinc-200">{value}</span>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/*  Approval card                                                              */
/* -------------------------------------------------------------------------- */

function prettyAction(actionJson: string): { kind: string; detail: string } {
  try {
    const a = JSON.parse(actionJson) as Record<string, unknown>;
    const kind = String(a.kind ?? "action");
    const sel = (a.selector ?? {}) as Record<string, unknown>;
    const parts: string[] = [];
    if (sel.role) parts.push(`role=${String(sel.role)}`);
    if (sel.name) parts.push(`"${String(sel.name)}"`);
    if (sel.text) parts.push(`text="${String(sel.text)}"`);
    if (sel.css) parts.push(`css=${String(sel.css)}`);
    // v1.516.0: typed text is stored as a stand-in; it reads "typed text: hidden".
    const typed = typedValueWords(a.value);
    if (typed) parts.push(typed);
    return { kind, detail: parts.join("  ") || "—" };
  } catch {
    return { kind: "action", detail: actionJson };
  }
}

function ApprovalCard({
  approval,
  onResolved,
  runTask = "",
}: {
  approval: ApprovalWithScreenshot;
  /** v1.455.0 (Wave F, item 18): the run's own task words, when the Recent
   *  runs list holds it ("" = not known). */
  runTask?: string;
  /** v1.353.0 (G54): which answer landed, so the queue can say what to do
   *  next after this card leaves. */
  onResolved: (verdict: "approve" | "deny") => void;
}) {
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevApprovalIdRef = useRef(approval.id);
  const [busy, setBusy] = useState<"approve" | "deny" | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [expanded, setExpanded] = useState(false);
  const { kind, detail } = prettyAction(approval.action_json);
  const screenshot = approval.screenshot_b64 ?? "";

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
    };
  }, []);

  useEffect(() => {
    if (prevApprovalIdRef.current === approval.id) return;
    prevApprovalIdRef.current = approval.id;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(null);
    setErr(null);
    setExpanded(false);
  }, [approval.id]);

  async function resolve(verdict: "approve" | "deny") {
    if (busyRef.current) return;
    const startId = approval.id;
    const mine = genRef.current;
    busyRef.current = true;
    setBusy(verdict);
    setErr(null);
    try {
      await post(`/computeruse/approvals/${encodeURIComponent(startId)}/${verdict}`);
      if (!mountedRef.current || genRef.current !== mine) return;
      onResolved(verdict);
    } catch (e) {
      if (!mountedRef.current || genRef.current !== mine) return;
      setErr(e instanceof ApiError ? e.message : String(e));
      busyRef.current = false;
      setBusy(null);
    }
  }

  return (
    <div className="card-surface flex flex-col gap-3 p-4">
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <span className="grid h-9 w-9 place-items-center rounded-xl border border-amber-500/25 bg-amber-500/[0.08]">
            <ShieldAlert size={17} className="text-amber-300" />
          </span>
          <div>
            <div className="flex items-center gap-2">
              <span
                className="rounded-md border border-violet-500/25 bg-violet-500/10 px-2 py-0.5 text-xs font-medium text-violet-200"
                title={kind}
              >
                {ACTIONS.find((x) => x.kind === kind)?.label ?? kind}
              </span>
              {/* v1.455.0 (Wave F, item 18): what the step acts on, in words. */}
              {targetWords(approval.action_json) && (
                <span data-testid="cu-queue-target" className="text-[12px] text-zinc-300">
                  {targetWords(approval.action_json)}
                </span>
              )}
            </div>
            {/* The task it belongs to; the run's id stays on hover only. */}
            <div data-testid="cu-queue-run" className="mt-0.5 text-[11px] text-zinc-500" title={`Run ${approval.run_id}`}>
              {queueRunWords(runTask)}
            </div>
            <div className="mt-1 text-sm text-amber-100/90">{approval.reason}</div>
          </div>
        </div>
      </div>

      {screenshot !== "" && (
        <figure className="space-y-1.5">
          <button
            type="button"
            onClick={() => setExpanded((x) => !x)}
            title={expanded ? "Click to shrink" : "Click to expand"}
            className="block w-full overflow-hidden rounded-lg border border-white/[0.08] bg-black/30 transition-colors hover:border-accent/30"
          >
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={`data:image/png;base64,${screenshot}`}
              alt="Screenshot of the page when this approval was requested"
              className={`w-full object-contain ${expanded ? "" : "max-h-56"}`}
            />
          </button>
          <figcaption className="flex items-center justify-between text-[11px] text-zinc-500">
            <span>The page at request time</span>
            <span className="text-zinc-600">
              {expanded ? "click to shrink" : "click to expand"}
            </span>
          </figcaption>
        </figure>
      )}

      <pre className="overflow-x-auto rounded-lg border border-white/[0.06] bg-black/30 px-3 py-2 font-mono text-[11px] leading-relaxed text-zinc-300">
        {detail}
      </pre>

      {err && <ErrorNote>{err}</ErrorNote>}

      <div className="flex items-center gap-2">
        <button
          type="button"
          onClick={() => void resolve("approve")}
          disabled={busy !== null}
          className="btn-accent flex-1 py-1.5 text-xs"
        >
          {busy === "approve" ? <LoaderInline label="Allowing…" /> : (<><Check size={14} /> {ALLOW_ONCE}</>)}
        </button>
        <button
          type="button"
          onClick={() => void resolve("deny")}
          disabled={busy !== null}
          className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-xl border border-white/10 px-3 py-1.5 text-xs font-medium text-zinc-300 transition-colors hover:border-rose-500/40 hover:text-rose-300 disabled:opacity-40"
        >
          {busy === "deny" ? <LoaderInline label="Denying…" /> : (<><X size={14} /> {DENY}</>)}
        </button>
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/*  Run history                                                                */
/* -------------------------------------------------------------------------- */

/** Badge colors for a run's terminal state: completed = good, failed/blocked =
 *  bad, anything still in flight (running / awaiting_approval) = amber. */
function runBadgeClass(status: string, ok: boolean | null): string {
  if (ok === true || status === "completed")
    return "border-emerald-500/25 bg-emerald-500/10 text-emerald-300";
  if (ok === false || status === "failed" || status === "blocked")
    return "border-rose-500/25 bg-rose-500/10 text-rose-300";
  return "border-amber-500/25 bg-amber-500/10 text-amber-300";
}

function runBadgeLabel(status: string, ok: boolean | null): string {
  if (status === "running" || status === "awaiting_approval") return status;
  if (ok === true || status === "completed") return `${status} · ok`;
  if (ok === false || status === "failed" || status === "blocked")
    return `${status} · failed`;
  return status;
}

const TRACE_KIND_COLOR: Record<string, string> = {
  action: "text-accent-soft",
  result: "text-zinc-300",
  screenshot: "text-violet-300",
  error: "text-rose-300",
  artifact: "text-amber-300",
  note: "text-zinc-400",
  approval: "text-amber-300",
};

/** Selector/value summary shared by action + result entries (both embed the
 *  serialized Action — kind, selector {role,name,text,css}, value). */
function describeTraceAction(a: unknown): string {
  if (!a || typeof a !== "object") return "";
  const action = a as Record<string, unknown>;
  const parts: string[] = [String(action.kind ?? "action")];
  const sel = action.selector;
  if (sel && typeof sel === "object") {
    const s = sel as Record<string, unknown>;
    if (s.role) parts.push(`role=${String(s.role)}`);
    if (s.name) parts.push(`"${String(s.name)}"`);
    if (s.text) parts.push(`text="${String(s.text)}"`);
    if (s.css) parts.push(`css=${String(s.css)}`);
  }
  const typed = typedValueWords(action.value);
  if (typed) parts.push(typed);
  return parts.join(" ");
}

/** One-line summary for a trace entry, keyed on its kind. */
function traceSummary(e: TraceEntry): string {
  switch (e.kind) {
    case "action": {
      const bits = [describeTraceAction(e.action)];
      if (e.checkpoint) bits.push(`→ ${String(e.checkpoint)}`);
      return bits.filter(Boolean).join(" ");
    }
    case "result": {
      const bits = [describeTraceAction(e.action)];
      if (e.ok === true) bits.push("ok");
      if (e.ok === false) bits.push("FAILED");
      if (e.error) bits.push(String(e.error));
      else if (e.output) bits.push(String(e.output).slice(0, 160));
      if (e.url) bits.push(String(e.url));
      return bits.filter(Boolean).join(" · ");
    }
    case "screenshot":
      return `${String(e.label ?? "screenshot")} → ${String(e.path ?? "")}`;
    case "error":
      return `${String(e.message ?? "")}${e.where ? ` (${String(e.where)})` : ""}`;
    case "artifact":
      return `${String(e.name ?? "")} → ${String(e.path ?? "")}`;
    case "note":
      return String(e.message ?? "");
    case "approval":
      return `${String(e.status ?? "")} — ${String(e.reason ?? "")}`;
    default:
      return "";
  }
}

/** Inline detail for one expanded run: fetches the EXISTING per-run endpoint
 *  and renders the recorded trace compactly (seq · kind · summary). */
function RunDetailView({ runId }: { runId: string }) {
  const { data, error, loading, reload } = useApi<RunDetail>(
    `/computeruse/runs/${encodeURIComponent(runId)}`,
  );
  const trace = useMemo<TraceEntry[]>(() => {
    if (!data?.trace_json) return [];
    try {
      const parsed: unknown = JSON.parse(data.trace_json);
      return Array.isArray(parsed) ? (parsed as TraceEntry[]) : [];
    } catch {
      return [];
    }
  }, [data]);

  if (loading && !data) return <SkeletonRows rows={2} />;
  if (error)
    return (
      <LoadFailedLine thing="The trace" error={error} onRetry={reload} className="py-1 text-xs text-zinc-500" />
    );
  if (trace.length === 0)
    return <div className="py-1 text-xs text-zinc-500">No trace recorded for this run.</div>;

  return (
    <ol className="max-h-64 space-y-0.5 overflow-y-auto pr-1 font-mono text-[11px]">
      {trace.map((t, i) => {
        const summary = traceSummary(t);
        return (
          <li
            key={i}
            className="flex items-baseline gap-2.5 rounded-md px-2 py-1 hover:bg-white/[0.03]"
          >
            <span className="w-7 shrink-0 text-right tabular-nums text-zinc-600">
              {t.seq ?? i + 1}
            </span>
            <span
              className={`w-20 shrink-0 font-medium ${
                TRACE_KIND_COLOR[String(t.kind)] ?? "text-zinc-300"
              }`}
            >
              {String(t.kind ?? "?")}
            </span>
            <span className="min-w-0 flex-1 truncate text-zinc-400" title={summary}>
              {summary}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

/* -------------------------------------------------------------------------- */
/*  Best-practices list                                                        */
/* -------------------------------------------------------------------------- */

const BEST_PRACTICES: { icon: LucideIcon; text: string }[] = [
  { icon: Eye, text: "Finds buttons and fields by their names and labels — the way a screen reader does — never by guessing where to click." },
  { icon: Camera, text: "Clicking by picture is a labelled last resort, used only when a button can't be found by name." },
  { icon: ShieldAlert, text: "All page content is treated as untrusted; the model never decides what's safe — the policy does." },
  { icon: Check, text: "Every step is verified programmatically against an expected checkpoint, not by asking a model." },
  { icon: ScanEye, text: "Full action/result/screenshot tracing is recorded for every run for audit and replay." },
  { icon: Footprints, text: "Hard step + retry budgets stop runaway loops before they can wander off-task." },
];

/* -------------------------------------------------------------------------- */
/*  Page                                                                       */
/* -------------------------------------------------------------------------- */

const RUN_FINISHED_EVENTS = { types: ["computeruse.run_finished"] };

/** v1.353.0 (G54): what the queue really does. A sensitive website action
 *  ends the agent's step (as a failed step) and files a request here; an
 *  approval lets the agent's NEXT identical call run once, within 15 minutes —
 *  nothing is resumed. The old words ("it pauses here and waits for you")
 *  promised a resume that never happened. */
export const WEBSITE_QUEUE_SENTENCE =
  "When the agent wants to do something sensitive or destructive on a website, its step stops here. " +
  `Press ${ALLOW_ONCE}, then ask the agent to do that step again within 15 minutes; it will run once.`;
/** Said for a few seconds after an Approve lands. */
export const WEBSITE_APPROVED_SENTENCE = "Approved. Ask the agent to try that step again.";
/** How long the answered line stays. */
export const WEBSITE_ANSWER_LINGER_MS = 8000;
/** Recent runs, empty: the agent's website steps are listed where they were
 *  asked for, not in this list. */
export const RUNS_EMPTY_SENTENCE =
  "No runs recorded yet. The agent's website steps are listed in the chat or run that asked for them.";

export default function ComputerUsePage() {
  const { data, error, loading, reload } = useApi<ComputerUseStatus>("/computeruse");
  const approvalsState = usePolledApi<{ approvals: ApprovalWithScreenshot[] }>(
    "/computeruse/approvals",
    4000,
  );

  const offline = (error && error.status === 0) || (approvalsState.error?.status === 0);

  // Local draft of the allowlists, seeded from (and re-seeded after) each load.
  const [domains, setDomains] = useState<string[]>([]);
  const [actions, setActions] = useState<string[]>([]);
  const [domainInput, setDomainInput] = useState("");
  const [saving, setSaving] = useState<"toggle" | "save" | null>(null);
  const [saveErr, setSaveErr] = useState<string | null>(null);

  // Seed the draft from each load DURING render (v1.314.0), not in an effect:
  // an effect left one committed frame where the new load sat beside the old
  // draft — "Unsaved changes" flashed, and a tick pressed in that frame was
  // overwritten when the effect landed. React re-renders before committing.
  const [seededFrom, setSeededFrom] = useState<ComputerUseStatus | null>(null);
  if (data && data !== seededFrom) {
    setSeededFrom(data);
    setDomains(data.domain_allowlist ?? []);
    setActions(data.action_allowlist ?? []);
  }

  const enabled = data?.enabled ?? false;

  // Live view: poll the latest browser screenshot every 2s, but ONLY while
  // computer use is enabled — a null path disables both the fetch and the
  // interval inside usePolledApi, so a disabled install makes zero requests.
  const screenState = usePolledApi<LiveScreenState>(
    enabled ? "/computeruse/screen" : null,
    2000,
  );
  const screen = enabled ? (screenState.data?.screen ?? null) : null;

  const dirty = useMemo(
    () =>
      !!data &&
      seededFrom === data &&
      (!sameSet(domains, data.domain_allowlist ?? []) ||
        !sameSet(actions, data.action_allowlist ?? [])),
    [data, seededFrom, domains, actions],
  );

  const applyBusyRef = useRef(false);
  async function apply(nextEnabled: boolean, which: "toggle" | "save") {
    if (applyBusyRef.current) return;
    applyBusyRef.current = true;
    setSaving(which);
    setSaveErr(null);
    try {
      await post("/computeruse/enable", {
        enabled: nextEnabled,
        domain_allowlist: domains,
        action_allowlist: actions,
      });
      reload();
    } catch (e) {
      setSaveErr(e instanceof ApiError ? e.message : String(e));
    } finally {
      applyBusyRef.current = false;
      setSaving(null);
    }
  }

  function addDomain() {
    const d = normalizeDomain(domainInput);
    if (!d) return;
    if (!domains.includes(d)) setDomains((xs) => [...xs, d]);
    setDomainInput("");
  }

  function toggleAction(kind: string) {
    setActions((xs) =>
      xs.includes(kind) ? xs.filter((k) => k !== kind) : [...xs, kind],
    );
  }

  const approvals = approvalsState.data?.approvals ?? [];

  // v1.353.0 (G54): approving a queued website action does NOT resume the
  // agent's step — the step already ended, and only the agent's next
  // identical call (within 15 minutes) runs, once. So after an answer the
  // queue says what happens next, for a few seconds, through ONE live region
  // that is on the page before its words change (a screen reader hears it).
  const [answered, setAnswered] = useState<"approve" | "deny" | null>(null);
  const answeredTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (answeredTimer.current) clearTimeout(answeredTimer.current);
    },
    [],
  );
  const reloadApprovals = approvalsState.reload;
  function onApprovalResolved(verdict: "approve" | "deny") {
    setAnswered(verdict);
    if (answeredTimer.current) clearTimeout(answeredTimer.current);
    answeredTimer.current = setTimeout(() => setAnswered(null), WEBSITE_ANSWER_LINGER_MS);
    reloadApprovals();
  }

  // Run history. A 404 just means the daemon predates GET /computeruse/runs
  // (not restarted since the update) — useApi captures it, data stays null,
  // and the section renders its quiet empty state instead of crashing.
  const runsState = useApi<{ runs: RunSummary[] }>("/computeruse/runs?limit=20");
  const runs = runsState.data?.runs ?? [];
  // v1.455.0 (Wave F, item 18): a queued step names its run by the run's
  // own task (from this same list), never by its id.
  const runTaskOf = (runId: string): string => runs.find((r) => r.id === runId)?.task ?? "";
  const [expandedRun, setExpandedRun] = useState<string | null>(null);

  // Auto-refresh the list when a run reaches a terminal state. The buffer is
  // newest-first, so the first computeruse.run_finished id changes on each new
  // finish — a stable key that re-triggers exactly one reload per event.
  // v1.333.0: only run_finished frames reach this window.
  const { events } = useEvents(30, RUN_FINISHED_EVENTS);
  const lastFinishedEventId = useMemo(
    () => events.find((e) => e.type === "computeruse.run_finished")?.id ?? null,
    [events],
  );
  const reloadRuns = runsState.reload;
  useEffect(() => {
    if (lastFinishedEventId) reloadRuns();
  }, [lastFinishedEventId, reloadRuns]);

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="Browser"
          subtitle="Two browsers live here. Your browser — your own Chrome or Edge, paired with Iron Jarvis so it can see your open tabs and read the page you are looking at. And the agent browser — a separate, disposable browser an agent drives on its own, gated behind allowlists and your explicit approval, with a live view so you can watch it work."
        />
      </Reveal>

      {offline && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}

      {/* Your browser — the user's OWN Chrome, paired here (v1.235.0, D03).
          It sits above the agent-browser explainer deliberately: this is the
          browser surface a daily-driver user wants, and the disposable-VM
          Playwright browser below it is the specialist one. Every existing
          section stays exactly where it was, once. */}
      <Reveal>
        <YourBrowserCard />
      </Reveal>

      {/* v1.454.0: how Jarvis works on web pages — the user's standing
          instructions for the browser (the `browsing_preferences` setting). */}
      <Reveal>
        <BrowsingPreferencesCard />
      </Reveal>

      {/* Next leaps 07-a: the Jarvis browser, Iron Jarvis's own Edge with the
          sign-ins the user makes in it. Off by default; one card, nothing runs. */}
      <Reveal>
        <JarvisBrowserCard />
      </Reveal>

      {/* v1.315.0: the page holds TWO products and nothing said where the
          second one starts — the "Agent browser off" pill sat in the page
          header above Your browser (which has its own "Off"), and the amber
          VM warning below read as a warning about the user's own browser. A
          heading now opens the agent-browser half, and its on/off pill lives
          in that heading. One name throughout this half: "agent browser"
          (the daemon routes stay /computeruse/*). */}
      <Reveal>
        <div className="flex flex-wrap items-end justify-between gap-3 border-t hairline pt-5">
          <div className="min-w-0">
            <h2 className="flex items-center gap-2 text-base font-semibold text-zinc-100">
              <Bot size={17} className="shrink-0 text-accent-soft" />
              Agent browser
            </h2>
            <p className="mt-0.5 text-xs text-zinc-500">
              A separate, disposable browser an agent drives on its own — not
              your Chrome or Edge.
            </p>
          </div>
          {data ? (
            <span
              className={`inline-flex items-center gap-2 rounded-lg border px-3 py-1.5 text-xs font-medium ${
                enabled
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                  : "border-zinc-500/25 bg-zinc-500/10 text-zinc-400"
              }`}
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  enabled
                    ? "bg-emerald-400 shadow-[0_0_8px_2px_rgba(52,211,153,0.5)] animate-pulse-glow"
                    : "bg-zinc-500"
                }`}
              />
              {enabled ? "Agent browser on" : "Agent browser off"}
            </span>
          ) : null}
        </div>
      </Reveal>

      {/* Safety explainer — lead, slightly cautionary. */}
      <Reveal>
        <div className="flex items-start gap-3.5 rounded-2xl border border-amber-500/25 bg-amber-500/[0.06] px-5 py-4">
          <ShieldAlert size={22} className="mt-0.5 shrink-0 text-amber-300" />
          <div className="space-y-1.5 text-sm">
            <div className="font-semibold text-amber-200">
              Read this before you turn it on.
            </div>
            <p className="leading-relaxed text-amber-100/80">
              The agent browser lets an agent control a disposable browser on your behalf.
              Jarvis can run commands with your OK; it does not click around other desktop
              apps. It is{" "}
              <span className="font-semibold text-amber-100">off by default</span>. Only enable it
              on an <span className="font-semibold text-amber-100">isolated, disposable VM</span> —
              never on a machine with logged-in accounts or files you can&apos;t afford to lose.
              The agent can only open the sites and do the things you allow in the two lists below,
              and anything sensitive — typing credentials, payments, or destructive/transactional
              clicks — <span className="font-semibold text-amber-100">needs your explicit
              approval first</span>.
            </p>
          </div>
        </div>
      </Reveal>

      {/* Live view — only exists while the agent browser is on */}
      {enabled && (
        <Reveal>
          <Card
            title="Live view — what the agent sees"
            icon={<MonitorPlay size={15} />}
            right={
              <span className="flex items-center gap-2 text-[11px] text-zinc-500">
                <RefreshCw size={12} className="text-accent-soft/70" /> refreshes every 2s
              </span>
            }
          >
            {screen ? (
              <div className="space-y-2.5">
                <div className="overflow-hidden rounded-xl border border-accent/30 shadow-[0_0_28px_-6px_rgb(var(--accent-rgb)/0.35)]">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img
                    src={`data:image/png;base64,${screen.image_b64}`}
                    alt={`Live browser view — ${screen.url}`}
                    className="w-full"
                  />
                </div>
                <div className="flex items-center gap-2.5 text-[11px] text-zinc-500">
                  <Dot on />
                  <span
                    className="min-w-0 flex-1 truncate font-mono text-xs text-zinc-300"
                    title={screen.url}
                  >
                    {screen.url}
                  </span>
                  <span className="shrink-0">updated {timeAgo(screen.at)}</span>
                </div>
              </div>
            ) : (
              <Empty icon={<MonitorPlay size={28} />}>
                No activity yet — the view appears the moment an agent touches the browser.
              </Empty>
            )}
          </Card>
        </Reveal>
      )}

      {/* Status + enable toggle */}
      <Reveal>
        <Card title="Status & enablement" icon={<Power size={15} />}>
          {loading && !data ? (
            <SkeletonRows rows={3} />
          ) : (
            <div className="space-y-5">
              {/* The prominent toggle */}
              <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
                <div className="flex items-center gap-3">
                  <span
                    className={`grid h-11 w-11 place-items-center rounded-xl border ${
                      enabled
                        ? "border-emerald-500/30 bg-emerald-500/10"
                        : "border-white/[0.08] bg-white/[0.03]"
                    }`}
                  >
                    {enabled ? (
                      <ShieldCheck size={21} className="text-emerald-300" />
                    ) : (
                      <PowerOff size={21} className="text-zinc-500" />
                    )}
                  </span>
                  <div>
                    <div className="text-sm font-semibold text-zinc-100">
                      The agent browser is {enabled ? "on" : "off"}
                    </div>
                    <div className="text-xs text-zinc-500">
                      {enabled
                        ? "Agents may drive the browser within the limits below."
                        : "Agents cannot drive the agent browser."}
                    </div>
                  </div>
                </div>
                <button
                  onClick={() => apply(!enabled, "toggle")}
                  disabled={saving !== null || !data}
                  className={
                    enabled
                      ? "inline-flex items-center justify-center gap-2 rounded-xl border border-rose-500/30 bg-rose-500/[0.08] px-4 py-2 text-sm font-semibold text-rose-200 transition-colors hover:bg-rose-500/[0.16] disabled:opacity-40"
                      : "btn-accent px-4 py-2 text-sm"
                  }
                >
                  {saving === "toggle" ? (
                    <LoaderInline label={enabled ? "Turning off…" : "Turning on…"} />
                  ) : enabled ? (
                    <><PowerOff size={15} /> Turn off the agent browser</>
                  ) : (
                    <><Power size={15} /> Turn on the agent browser</>
                  )}
                </button>
              </div>

              {/* Read-only operational chips */}
              <div className="flex flex-wrap gap-2.5">
                <Chip
                  label="Runs in"
                  value={
                    <span
                      className="inline-flex items-center gap-1.5 font-sans"
                      title={data?.isolation ? `isolation: ${data.isolation}` : undefined}
                    >
                      <Lock size={12} className="text-accent-soft" />
                      {data?.isolation ? (ISOLATION_LABEL[data.isolation] ?? data.isolation) : "—"}
                    </span>
                  }
                />
                <Chip label="Step limit" value={data?.max_steps ?? "—"} />
                <Chip label="Retries" value={data?.max_retries ?? "—"} />
                <Chip
                  label="Waiting for you"
                  value={
                    <span className={data && data.pending_approvals > 0 ? "text-amber-300" : ""}>
                      {data?.pending_approvals ?? 0}
                    </span>
                  }
                />
              </div>

              {saveErr && <ErrorNote>{saveErr}</ErrorNote>}
            </div>
          )}
        </Card>
      </Reveal>

      {/* Allowlist editors */}
      <Reveal>
        {/* v1.314.0: PageGrid (wave-1 carry-over) — 2 columns at lg as before. */}
        <PageGrid cols={2}>
          {/* Domain allowlist */}
          <Card title="Sites it may open" icon={<Globe size={15} />}>
            <p className="mb-3 text-xs leading-relaxed text-zinc-500">
              The agent may only navigate to these hosts (and their subdomains). Any domain not on
              the list is <span className="font-medium text-zinc-300">denied outright</span>. An
              empty list blocks all navigation.
            </p>
            <div className="flex items-center gap-2">
              <input
                value={domainInput}
                onChange={(e) => setDomainInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                  if (e.key === "Enter") {
                    e.preventDefault();
                    addDomain();
                  }
                }}
                placeholder="github.com"
                spellCheck={false}
                className="field font-mono text-xs"
              />
              <button
                onClick={addDomain}
                disabled={!normalizeDomain(domainInput)}
                className="btn-ghost shrink-0 px-3 py-2 text-xs"
              >
                <Plus size={14} /> Add
              </button>
            </div>

            <div className="mt-3 flex flex-wrap gap-2">
              {domains.length === 0 ? (
                <span className="text-xs text-zinc-500">No domains allowed yet.</span>
              ) : (
                domains.map((d) => (
                  <span
                    key={d}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-accent/25 bg-accent/[0.08] py-1 pl-2.5 pr-1.5 font-mono text-xs text-accent-soft"
                  >
                    {d}
                    <button
                      onClick={() => setDomains((xs) => xs.filter((x) => x !== d))}
                      className="rounded p-0.5 text-accent-soft/70 transition-colors hover:bg-rose-500/20 hover:text-rose-300"
                      aria-label={`Remove ${d}`}
                    >
                      <X size={12} />
                    </button>
                  </span>
                ))
              )}
            </div>
          </Card>

          {/* Action allowlist */}
          <Card title="What it may do" icon={<MousePointerClick size={15} />}>
            <p className="mb-3 text-xs leading-relaxed text-zinc-500">
              Pick what the agent may do. Looking is the safe default;{" "}
              <span className="font-medium text-amber-200/90">Click, Type and Click by picture</span>{" "}
              can change things, and anything sensitive asks you first. Anything unticked is refused.
            </p>
            {/* Until the first load the real allowlist is unknown — show
                nothing ticked-or-not rather than a list that looks "all off". */}
            {loading && !data ? (
              <SkeletonRows rows={4} />
            ) : (
            <div className="space-y-1.5">
              {ACTIONS.map((a) => {
                const on = actions.includes(a.kind);
                const Icon = a.icon;
                return (
                  <button
                    key={a.kind}
                    type="button"
                    data-kind={a.kind}
                    title={`${a.label} (${a.kind})`}
                    aria-pressed={on}
                    onClick={() => toggleAction(a.kind)}
                    className={`flex w-full items-center gap-3 rounded-xl border px-3 py-2 text-left transition-colors ${
                      on
                        ? "border-accent/30 bg-accent/[0.06]"
                        : "border-white/[0.06] bg-white/[0.02] hover:border-white/15"
                    }`}
                  >
                    <span
                      className={`grid h-5 w-5 shrink-0 place-items-center rounded-md border ${
                        on
                          ? "border-accent/50 bg-accent text-ink-950"
                          : "border-white/15 bg-transparent text-transparent"
                      }`}
                    >
                      <Check size={13} strokeWidth={3} />
                    </span>
                    <Icon
                      size={15}
                      className={on ? "text-accent-soft" : "text-zinc-500"}
                    />
                    <span className="flex-1">
                      <span className="text-xs font-medium text-zinc-200">{a.label}</span>
                      <span className="ml-2 text-[11px] text-zinc-500">{a.hint}</span>
                    </span>
                    {a.readonly ? (
                      <span className="rounded-full border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 text-[10px] font-medium text-emerald-300">
                        read-only
                      </span>
                    ) : (
                      <span className="rounded-full border border-amber-500/25 bg-amber-500/10 px-2 py-0.5 text-[10px] font-medium text-amber-300">
                        higher-risk
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
            )}
          </Card>
        </PageGrid>
      </Reveal>

      {/* Save bar for allowlist edits */}
      {data && (
        <Reveal>
          <div className="flex items-center justify-between gap-3 rounded-2xl border border-white/[0.06] bg-ink-850/60 px-4 py-3">
            <div className="flex items-center gap-2 text-xs text-zinc-500">
              {dirty ? (
                <>
                  <span className="h-1.5 w-1.5 rounded-full bg-amber-400" />
                  Unsaved changes — press Apply to keep them
                </>
              ) : (
                <>
                  <Check size={14} className="text-emerald-400" />
                  Saved
                </>
              )}
            </div>
            <button
              onClick={() => apply(enabled, "save")}
              disabled={!dirty || saving !== null}
              className="btn-accent px-4 py-1.5 text-xs"
            >
              {saving === "save" ? <LoaderInline label="Saving…" /> : (<><Check size={14} /> Apply changes</>)}
            </button>
          </div>
        </Reveal>
      )}

      {/* Approval queue — the person-in-the-loop gate */}
      <Reveal>
        <Card
          title="Approval queue"
          icon={<UserCheck size={15} />}
          right={
            <span className="flex items-center gap-2 text-[11px] text-zinc-500">
              <RefreshCw size={12} className="text-accent-soft/70" /> live
              {approvals.length > 0 && (
                <span className="rounded-full border border-amber-500/25 bg-amber-500/10 px-2 py-0.5 font-medium text-amber-300">
                  {approvals.length} pending
                </span>
              )}
            </span>
          }
        >
          <p className="mb-4 text-xs leading-relaxed text-zinc-500">
            {WEBSITE_QUEUE_SENTENCE}
          </p>
          <p
            role="status"
            data-testid="cu-answered-note"
            className={`text-xs leading-relaxed text-zinc-300 ${answered ? "mb-3" : "sr-only"}`}
          >
            {answered === "approve"
              ? WEBSITE_APPROVED_SENTENCE
              : answered === "deny"
                ? answeredLine("denied")
                : ""}
          </p>
          {approvalsState.loading && !approvalsState.data ? (
            <SkeletonRows rows={2} />
          ) : approvalsState.error && !approvalsState.data ? (
            <LoadFailedLine thing="Pending approvals" error={approvalsState.error} onRetry={approvalsState.reload} />
          ) : approvals.length === 0 ? (
            <Empty icon={<Inbox size={28} />}>No actions awaiting your approval.</Empty>
          ) : (
            <div className="grid gap-3 md:grid-cols-2">
              {approvals.map((a) => (
                <ApprovalCard
                  key={a.id}
                  approval={a}
                  onResolved={onApprovalResolved}
                  runTask={runTaskOf(a.run_id)}
                />
              ))}
            </div>
          )}
        </Card>
      </Reveal>

      {/* Run history — every run, expandable to its full audit trace */}
      <Reveal>
        <Card
          title="Recent runs"
          icon={<History size={15} />}
          right={
            <span className="flex items-center gap-2 text-[11px] text-zinc-500">
              <RefreshCw size={12} className="text-accent-soft/70" /> updates when a run
              finishes
            </span>
          }
        >
          {runs.length > 0 ? (
            <p className="mb-4 text-xs leading-relaxed text-zinc-500">
              The last 20 runs, newest first. Click a run to inspect its recorded trace —
              every action, result, screenshot reference, and error, in order.
            </p>
          ) : null}
          {runsState.error && runsState.error.status !== 0 && runsState.error.status !== 404 ? (
            // v1.226.0: a real error (e.g. 500) is not "no runs yet". 404 stays the
            // quiet empty state on purpose — see the runsState comment above.
            <DataError error={runsState.error} what="run history" />
          ) : runsState.loading && !runsState.data ? (
            <SkeletonRows rows={3} />
          ) : runs.length === 0 ? (
            // v1.353.0 (G54): this list is not where an agent's website steps
            // are kept, so it promises nothing it will not fill.
            <Empty icon={<History size={28} />}>{RUNS_EMPTY_SENTENCE}</Empty>
          ) : (
            <ul className="space-y-2">
              {runs.map((r) => {
                const isOpen = expandedRun === r.id;
                const Chevron = isOpen ? ChevronDown : ChevronRight;
                return (
                  <li
                    key={r.id}
                    className="rounded-xl border border-white/[0.06] bg-white/[0.02]"
                  >
                    <button
                      type="button"
                      onClick={() => setExpandedRun(isOpen ? null : r.id)}
                      className="flex w-full items-center gap-3 px-3 py-2.5 text-left transition-colors hover:bg-white/[0.03]"
                    >
                      <Chevron size={14} className="shrink-0 text-zinc-500" />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-sm text-zinc-200" title={r.task}>
                          {r.task || "(no task)"}
                        </span>
                        <span className="mt-0.5 block truncate font-mono text-[10px] text-zinc-600">
                          {r.id} · started {timeAgo(r.started_at)}
                          {r.finished_at ? ` · finished ${timeAgo(r.finished_at)}` : ""}
                        </span>
                      </span>
                      <span
                        className={`shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-medium ${runBadgeClass(r.status, r.ok)}`}
                      >
                        {runBadgeLabel(r.status, r.ok)}
                      </span>
                    </button>
                    {isOpen && (
                      <div className="border-t border-white/[0.06] px-3 py-2.5">
                        <RunDetailView runId={r.id} />
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </Card>
      </Reveal>

      {/* Best practices — why you can trust it */}
      <Reveal>
        <Card title="How Iron Jarvis keeps this safe" icon={<ShieldCheck size={15} />}>
          <ul className="grid gap-3 sm:grid-cols-2">
            {BEST_PRACTICES.map(({ icon: Icon, text }, i) => (
              <li key={i} className="flex items-start gap-2.5 text-sm text-zinc-400">
                <Icon size={16} className="mt-0.5 shrink-0 text-accent-soft/80" />
                <span className="leading-relaxed">{text}</span>
              </li>
            ))}
          </ul>
        </Card>
      </Reveal>
    </PageShell>
  );
}
