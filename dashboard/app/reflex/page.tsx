"use client";

import { RehearseFirstLine } from "@/components/RehearseFirstLine";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import Link from "next/link";
import {
  Zap,
  Plus,
  X,
  Eye,
  Webhook as WebhookIcon,
  MessageSquare,
  Mail,
  CalendarClock,
  Hash,
  Antenna,
  ArrowRight,
  Workflow as WorkflowIcon,
  Bot,
  TerminalSquare,
  Pencil,
  FolderInput,
  Download as DownloadIcon,
  PauseCircle,
  TriangleAlert,
  Clock,
  type LucideIcon,
} from "lucide-react";
import { get, post, patch, del, ApiError } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { usePolledApi, useApi } from "@/lib/useApi";
import { useRecordChanged, RECORD_KEY_PREFIXES } from "@/lib/recordChanged";
import type { Webhook } from "@/lib/types";
import {
  Card,
  Badge,
  OfflineHint,
  Empty,
  SkeletonRows,
  ErrorNote,
  SuccessNote,
  LoaderInline,
  ConfirmButton,
  SectionLabel,
  type Tone,
} from "@/components/ui";
import { PageHeader } from "@/components/PageHeader";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { PageShell, Reveal } from "@/components/motion";
import { ViewSwitch } from "@/components/ViewSwitch";
import { WatchersPanel } from "@/components/reflex/WatchersPanel";
import { WebhooksPanel } from "@/components/reflex/WebhooksPanel";
import { LOCATION_CHANGE_EVENT } from "@/lib/relocated";
import { RehearsalReport, decodeRehearsal, type RehearsalView } from "@/components/RehearsalReport";
import { HeldOks } from "@/components/workflow/HeldOks";
import { RowMenu } from "@/components/RowMenu";
import { ReportsTo } from "@/components/ReportsTo";
import { JarvisBrowserUse } from "@/components/browser/JarvisBrowserUse";
import { RuleLines } from "@/components/RuleLines";
import type { ReportsTo as ReportsToRow } from "@/lib/reports";
import {
  EVERYDAY_ACTION,
  EVERYDAY_SOURCES,
  KEEP_PAUSED,
  KEEP_PAUSED_WORDS,
  PAUSED_FILES_WAIT,
  RESUME,
  isEveryday,
  pausedWords,
  sourceActive,
  sourceOffHref,
  sourceOffWords,
  triggersOf,
  AT_A_TIME,
  AT_A_TIME_WORDS,
  ENDED_OUTCOME_CHOICES,
  ENDED_WHAT_CHOICES,
  decodeStarts,
  type EndedOutcome,
  canRunOnceMore,
  ONCE_MORE_LABEL,
  ONCE_MORE_WORDS,
  type EndedWhat,
  type ReflexAction,
  type ReflexSource,
  type TriggersStatus,
} from "@/lib/reflexRules";
import { SEND_FILES_HELP, SEND_FILES_LABEL, SENDS_FILES_WORDS } from "@/lib/phoneFiles";

/* -------------------------------------------------------------------------- */
/*  Types (mirror src/iron_jarvis/reflex/models.py::ReflexRule)                */
/* -------------------------------------------------------------------------- */

interface ReflexRule {
  id: string;
  /** Next leaps 07-c: "jarvis" when its runs use the Jarvis browser. */
  browser?: string;
  name: string;
  source: ReflexSource;
  match: string;
  action: ReflexAction;
  target: string;
  task_template: string;
  /** Context spine (v1.200.0): the project the fired work is grounded in. */
  project_id: string | null;
  enabled: boolean;
  created_at: string;
  last_fired_at: string | null;
  fire_count: number;
  /** v1.231.0 (audit AE6): why the last matched signal could not start
   *  (null once a later fire succeeds) / what the last fire started. */
  last_error?: string | null;
  last_result?: string | null;
  /** Readiness 0j.5 item 15: where the last successful start can be seen;
   *  with it, `last_result` is the start in plain words ("Started an agent
   *  run."). Absent on an older daemon's row (nothing is shown then). */
  last_href?: string | null;
  /** Leap 06-a: when Keep it was pressed on a rehearsal of this rule. */
  rehearsed_at?: string | null;
  /** Leap 06-c: what it waits for, and "Changed since rehearsal". */
  rehearse?: unknown;
  /** Leap 05-a: what a file rule watches / a download rule hears; 05-b:
   *  which task a "when another task fails" rule listens for. */
  start?: {
    path?: string;
    glob?: string;
    match_site?: string;
    per_file?: boolean;
    what?: EndedWhat;
    name?: string;
    outcome?: EndedOutcome;
    again?: boolean;
  };
  agent_name?: string;
  workspace_root?: string;
  max_fires_per_hour?: number;
  /** Set while the rule is paused (it started too often in an hour). */
  paused_at?: string | null;
  paused_reason?: string | null;
  /** The four lines of its card (the daemon's words). */
  when_words?: string;
  does_words?: string;
  where_words?: string;
  limits_words?: string;
  /** 10-c: "Send its files to my phone" (off unless ticked). */
  send_files?: boolean;
  /** Idea 39: the chat its runs report to. */
  reports_to?: ReportsToRow | null;
  /** A file rule's watcher of its folder. */
  watcher?: { name: string; last_error?: string | null } | null;
  /** Leap 05-c: the Limits kept after its rehearsal (the folders it may
   *  write in; its card's Limits line says the rest), the last run that
   *  stopped at them, and every OK kept on it (each with Remove). */
  limits?: { folders: string[]; kept_at?: string } | null;
  limits_stop?: { words: string; href?: string; at?: string } | null;
  standing_grants?: unknown;
}

/** POST /reflex/rules/{id}/test result. */
interface TestResult {
  rule_id: string;
  ok: boolean;
  kind: string;
  run_id?: string;
  session_id?: string;
  agent?: string;
  error?: string;
  /** Readiness 0j.5 item 15: what started, in plain words, and where to see
   *  it (an older daemon sends neither: the old line is kept). */
  words?: string;
  href?: string;
}

/** Leap 05-c: a stopped run's words without their lead ("Stopped at its
 *  limits: it would have written …" reads "It would have written …" after
 *  the row's "Needs you:"). */
function limitsStopWords(words: string): string {
  const lead = "Stopped at its limits:";
  const rest = words.startsWith(lead) ? words.slice(lead.length).trim() : words.trim();
  return rest ? rest[0].toUpperCase() + rest.slice(1) : rest;
}

/** An address the Rules page may link to: one of the app's own pages only. */
function ownPage(href: unknown): string {
  return typeof href === "string" && href.startsWith("/") && !href.startsWith("//") ? href : "";
}

const ACTION_LABEL: Record<ReflexAction, string> = {
  workflow: "workflow",
  remote_agent: "remote agent",
  session: "session",
};

/* -------------------------------------------------------------------------- */
/*  Signal-source metadata — one place drives the selector, hints, list        */
/*  grouping, and per-rule badge. Mirrors reflex/models.py::REFLEX_SOURCES.     */
/* -------------------------------------------------------------------------- */

const SOURCE_ORDER: ReflexSource[] = ["file", "download", "run_ended", "webhook", "comm", "email", "calendar", "slack"];

interface SourceMeta {
  option: string; // dropdown label
  section: string; // list section heading
  badge: string; // per-rule badge label
  tone: Tone;
  icon: LucideIcon;
  iconClass: string; // accent colour for the section icon
  matchLabel: string; // label above the match input
  matchHint: string; // helper line (keyword sources)
  matchPlaceholder: string;
}

const SOURCE_META: Record<ReflexSource, SourceMeta> = {
  webhook: {
    option: "Webhook fires",
    section: "Webhook rules",
    badge: "webhook",
    tone: "cyan",
    icon: WebhookIcon,
    iconClass: "text-accent-soft",
    matchLabel: "Webhook slug",
    matchHint: "",
    matchPlaceholder: "github-push",
  },
  comm: {
    option: "Message arrives",
    section: "Message rules",
    badge: "message",
    tone: "violet",
    icon: MessageSquare,
    iconClass: "text-violet-300",
    matchLabel: "Keyword",
    matchHint: "Matched as a whole word, case-insensitive. Blank = every message.",
    matchPlaceholder: "deploy",
  },
  email: {
    option: "Email arrives",
    section: "Email rules",
    badge: "email",
    tone: "green",
    icon: Mail,
    iconClass: "text-emerald-300",
    matchLabel: "Keyword",
    matchHint: "Keyword in the subject or body (whole word). Blank = every allowed email.",
    matchPlaceholder: "invoice",
  },
  calendar: {
    option: "Calendar event",
    section: "Calendar rules",
    badge: "calendar",
    tone: "amber",
    icon: CalendarClock,
    iconClass: "text-amber-300",
    matchLabel: "Keyword",
    matchHint: "Keyword in the event title (whole word). Empty = every event.",
    matchPlaceholder: "standup",
  },
  slack: {
    option: "Slack message",
    section: "Slack rules",
    badge: "slack",
    tone: "violet",
    icon: Hash,
    iconClass: "text-violet-300",
    matchLabel: "Keyword",
    matchHint: "Keyword in the message (whole word). Blank = every message.",
    matchPlaceholder: "deploy",
  },
  // Leap 05-a: a folder or a download can start a rule.
  file: {
    option: "A new file lands in a folder",
    section: "Folder rules",
    badge: "folder",
    tone: "cyan",
    icon: FolderInput,
    iconClass: "text-accent-soft",
    matchLabel: "Folder",
    matchHint: "",
    matchPlaceholder: "C:\\Users\\you\\Documents\\Intake",
  },
  download: {
    option: "A download finishes",
    section: "Download rules",
    badge: "download",
    tone: "amber",
    icon: DownloadIcon,
    iconClass: "text-amber-300",
    matchLabel: "A word in the file's name (optional)",
    matchHint: "Blank = every download (from the site below, if you name one).",
    matchPlaceholder: "invoice",
  },
  // Leap 05-b: another task that fails can start a rule.
  run_ended: {
    option: "Another task fails",
    section: "When another task fails",
    badge: "another task",
    tone: "amber",
    icon: TriangleAlert,
    iconClass: "text-amber-300",
    matchLabel: "Which task",
    matchHint: "",
    matchPlaceholder: "Nightly report",
  },
};

// GET /triggers is read through lib/reflexRules (v1.449.0): the Triggers card
// and each rule's "isn't listening" line read the SAME reading.

/* -------------------------------------------------------------------------- */
/*  Small inline toggle switch (arc-reactor cyan when on)                      */
/* -------------------------------------------------------------------------- */

function Toggle({
  enabled,
  busy,
  onChange,
}: {
  enabled: boolean;
  busy?: boolean;
  onChange: () => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={enabled}
      disabled={busy}
      onClick={onChange}
      title={enabled ? "Enabled. Click to disable" : "Disabled. Click to enable"}
      className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors disabled:opacity-50 ${
        enabled ? "bg-accent/70 shadow-[0_0_8px_1px_rgb(var(--accent-rgb)/0.35)]" : "bg-zinc-700"
      }`}
    >
      <span
        className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white transition-transform ${
          enabled ? "translate-x-4" : "translate-x-1"
        }`}
      />
    </button>
  );
}

/* -------------------------------------------------------------------------- */
/*  Readable "When … → …" sentence for a rule                                  */
/* -------------------------------------------------------------------------- */

function chip(t: string) {
  return (
    <code className="rounded bg-ink-900/80 px-1.5 py-0.5 font-mono text-[12px] text-accent-soft">
      {t}
    </code>
  );
}

function RuleSentence({ r }: { r: ReflexRule }) {
  const kw = r.match.trim();
  let trigger: React.ReactNode;
  if (r.source === "webhook") {
    trigger = <>When webhook {chip(r.match || "?")} fires</>;
  } else if (r.source === "email") {
    trigger = kw ? <>When an email mentions {chip(kw)}</> : <>When any email arrives</>;
  } else if (r.source === "calendar") {
    trigger = kw ? <>When an event titled {chip(kw)} nears</> : <>When any event nears</>;
  } else if (r.source === "slack") {
    trigger = kw ? (
      <>When a Slack message mentions {chip(kw)}</>
    ) : (
      <>When any Slack message arrives</>
    );
  } else if (r.source === "file") {
    trigger = <>When a new file lands in {chip(r.start?.path || "?")}</>;
  } else if (r.source === "download") {
    trigger = <>When a download finishes{r.start?.match_site ? <> from {chip(r.start.match_site)}</> : null}</>;
  } else if (r.source === "run_ended") {
    trigger = r.start?.name ? <>When {chip(r.start.name)} fails</> : <>When another task fails</>;
  } else {
    trigger = kw ? <>When a message contains {chip(kw)}</> : <>When any message arrives</>;
  }
  const action =
    r.action === "workflow" ? (
      <>run workflow {chip(r.target || "?")}</>
    ) : r.action === "remote_agent" ? (
      <>delegate to agent {chip(r.target || "?")}</>
    ) : (
      <>run an agent</>
    );
  return (
    <span className="text-sm text-zinc-300">
      {trigger} <ArrowRight size={13} className="inline align-middle text-zinc-600" /> {action}
    </span>
  );
}

/* -------------------------------------------------------------------------- */
/*  Page                                                                       */
/* -------------------------------------------------------------------------- */

type ReflexView = "rules" | "watchers" | "webhooks";

const REFLEX_VIEWS = [
  { value: "rules" as const, label: "Rules", icon: <Zap size={13} aria-hidden /> },
  { value: "watchers" as const, label: "Watchers", icon: <Eye size={13} aria-hidden /> },
  { value: "webhooks" as const, label: "Webhooks", icon: <WebhookIcon size={13} aria-hidden /> },
] as const;

function reflexViewFromSearch(search: string): ReflexView | null {
  const v = new URLSearchParams(search).get("view");
  if (v === "rules" || v === "watchers" || v === "webhooks") return v;
  return null;
}

export default function ReflexPage() {
  const [view, setView] = useState<ReflexView>("rules");
  useEffect(() => {
    const sync = () => {
      try {
        setView(reflexViewFromSearch(window.location.search) ?? "rules");
      } catch {
        /* ignore */
      }
    };
    sync();
    window.addEventListener("popstate", sync);
    window.addEventListener(LOCATION_CHANGE_EVENT, sync);
    return () => {
      window.removeEventListener("popstate", sync);
      window.removeEventListener(LOCATION_CHANGE_EVENT, sync);
    };
  }, []);
  const chooseView = useCallback((next: ReflexView) => {
    setView(next);
    try {
      const url = new URL(window.location.href);
      if (next === "rules") url.searchParams.delete("view");
      else url.searchParams.set("view", next);
      window.history.replaceState(window.history.state, "", url.pathname + url.search + url.hash);
      window.dispatchEvent(new Event(LOCATION_CHANGE_EVENT));
    } catch {
      /* tab still switches */
    }
  }, []);

  // v1.316.0 (form-labels-not-associated): useId ties each label to its
  // field, so a screen reader names it and a click on the label focuses it.
  const fid = useId();
  const epoch = useDaemonEpoch();
  const { data, error, loading, reload } = usePolledApi<{ rules: ReflexRule[] }>(
    view === "rules" ? "/reflex/rules" : null,
    15000,
  );
  // Next leaps 38-a: a change from Chat beside reads the rules again at once.
  useRecordChanged(RECORD_KEY_PREFIXES.rules, reload);
  const offline = error && error.status === 0;
  const rules = data?.rules ?? [];

  // Picker sources for the add form.
  const workflows = useApi<{ workflows: { name: string; description?: string }[] }>("/workflows");
  const remoteAgents = useApi<{ agents: { name: string }[] }>("/agents/remote");
  const webhooks = useApi<{ webhooks: Webhook[] }>("/webhooks");
  // Context spine: projects a rule's fired work can be grounded in.
  const projectsApi = useApi<{ projects: { id: string; name: string }[] }>("/projects");
  const projects = projectsApi.data?.projects ?? [];
  const projectName = (id: string) => projects.find((p) => p.id === id)?.name ?? id;
  const workflowNames = workflows.data?.workflows?.map((w) => w.name) ?? [];
  const agentNames = remoteAgents.data?.agents?.map((a) => a.name) ?? [];
  const inboundSlugs =
    webhooks.data?.webhooks
      ?.filter((w) => (w.direction ?? "").toLowerCase() === "inbound")
      .map((w) => w.slug) ?? [];

  // Add form
  const [open, setOpen] = useState(false);
  // v1.316.0 (carry-empty-add-scrolls-to-form): the empty state's Add opens
  // THIS form, which sits ABOVE the list — on a phone a scrolled-down user saw
  // nothing happen. Every press bumps the counter, the effect scrolls the form
  // into view and focuses its first field (Schedules' taskFieldRef pattern),
  // also when the header already opened it. The header Add still toggles.
  const formStartRef = useRef<HTMLSelectElement | null>(null);
  const [focusForm, setFocusForm] = useState(0);
  useEffect(() => {
    if (!focusForm) return;
    const el = formStartRef.current;
    if (!el) return;
    el.scrollIntoView?.({ behavior: "smooth", block: "center" });
    el.focus();
  }, [focusForm]);
  const openFromEmpty = () => {
    resetForm();
    setOpen(true);
    setFocusForm((n) => n + 1);
  };
  const [name, setName] = useState("");
  // v1.449.0 (Wave D item 34): the form opens on the everyday rule — a
  // message arrives, an agent does a task — and the other shapes (a webhook,
  // a calendar event; a workflow, a remote agent) sit behind "Another kind".
  const [everyday, setEveryday] = useState(true);
  const [source, setSource] = useState<ReflexSource>("comm");
  const [match, setMatch] = useState("");
  const [action, setAction] = useState<ReflexAction>(EVERYDAY_ACTION);
  // The rule being edited (null = adding). Edit opens THIS form prefilled
  // and saves with PATCH /reflex/rules/{id} (partial, the daemon re-checks).
  const [editingId, setEditingId] = useState<string | null>(null);
  // Is each message source listening (GET /triggers, read through
  // lib/reflexRules — the same reading as the Triggers card below).
  const triggersApi = useApi<TriggersStatus>("/triggers");
  const [target, setTarget] = useState("");
  const [taskTemplate, setTaskTemplate] = useState("");
  const [projectId, setProjectId] = useState("");
  const [enabled, setEnabled] = useState(true);
  // Leap 05-a: a file rule's folder and pattern, a download rule's site, the
  // folder the work runs in, and how often it may start in an hour.
  const [folderPath, setFolderPath] = useState("");
  const [glob, setGlob] = useState("");
  const [site, setSite] = useState("");
  const [worksIn, setWorksIn] = useState("");
  const [perHour, setPerHour] = useState("");
  // Leap 05-b: which task a "when another task fails" rule listens for.
  const [endedWhat, setEndedWhat] = useState<EndedWhat>("schedule");
  const [endedName, setEndedName] = useState("");
  const [endedOutcome, setEndedOutcome] = useState<EndedOutcome>("failed");
  // Review: "try once more" (a schedule or a workflow only).
  const [endedAgain, setEndedAgain] = useState(false);
  // 10-c: "Send its files to my phone" (a session rule's runs), and what the
  // rule being edited had, so an untouched edit sends nothing new.
  const [sendFiles, setSendFiles] = useState(false);
  const [sendFilesWas, setSendFilesWas] = useState(false);
  const againShown = canRunOnceMore(endedWhat);
  // Leap 05-b: every start in one place — your schedules, listed under the
  // rules (one read when the page opens; Schedules is where they change).
  const startsApi = useApi<unknown>("/starts");
  const schedules = decodeStarts(startsApi.data).filter((row) => row.store === "schedule");
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [formOk, setFormOk] = useState<string | null>(null);

  // Deep link from the workflow editor's trigger node (v1.122.0):
  // ?workflow=<name> opens the add form prefilled to fire THAT workflow.
  useEffect(() => {
    try {
      const wf = new URLSearchParams(window.location.search).get("workflow");
      if (wf) {
        setOpen(true);
        setEveryday(false);
        setAction("workflow");
        setTarget(wf);
        setName(`run-${wf}`);
      }
    } catch {
      /* malformed URL — ignore */
    }
  }, []);

  // Leap 05-a: ?rule=<id> (the bell's "paused itself" row) opens on that rule.
  const [focusRule, setFocusRule] = useState("");
  useEffect(() => {
    try {
      setFocusRule(new URLSearchParams(window.location.search).get("rule") || "");
    } catch {
      /* malformed URL — ignore */
    }
  }, []);
  // Once: a later poll never pulls the page back to it.
  const focused = useRef(false);
  useEffect(() => {
    if (view !== "rules" || focused.current || !focusRule || !rules.some((r) => r.id === focusRule)) return;
    focused.current = true;
    document.getElementById(`rule-${focusRule}`)?.scrollIntoView?.({ behavior: "smooth", block: "center" });
  }, [view, focusRule, rules]);

  // Per-row state
  const [acting, setActing] = useState<string | null>(null); // "toggle:id" | "test:id" | "rehearse:id" | "pause:id"
  const actingRef = useRef<Set<string>>(new Set());
  const [testResults, setTestResults] = useState<Record<string, TestResult>>({});
  // Leap 06-a: each row's latest rehearsal report (one at a time per rule).
  const [rehearsals, setRehearsals] = useState<Record<string, RehearsalView>>({});
  // …and a report still running, or finished and not kept, comes back after
  // a reload (GET /rehearsals?kind=rule). One read when the page opens, and
  // again when the daemon reconnects.
  useEffect(() => {
    let alive = true;
    get<{ rehearsals?: unknown[] }>("/rehearsals?kind=rule")
      .then((r) => {
        if (!alive) return;
        const back: Record<string, RehearsalView> = {};
        for (const raw of r.rehearsals ?? []) {
          const view = decodeRehearsal(raw);
          if (view && view.subject.id && !back[view.subject.id]) back[view.subject.id] = view;
        }
        setRehearsals((prev) => ({ ...back, ...prev }));
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [epoch]);
  const [rowError, setRowError] = useState<string | null>(null);

  const targetNeeded = action === "workflow" || action === "remote_agent";
  // A deep-linked target that isn't a saved workflow would create a rule that
  // only errors at fire time — warn and hold the Add button instead.
  const targetUnknown =
    action === "workflow" &&
    !!target.trim() &&
    workflowNames.length > 0 &&
    !workflowNames.includes(target.trim());
  const templateShown = action === "session" || action === "remote_agent";
  // A remote agent runs on someone else's endpoint — no grounding seam there,
  // so the picker (and the submitted project) applies to session/workflow only.
  const projectShown = action !== "remote_agent";
  const matchReady = (source !== "webhook" || !!match.trim()) && (source !== "file" || !!folderPath.trim());
  const targetReady = !targetNeeded || !!target.trim();
  const canSubmit = matchReady && targetReady && !targetUnknown && !busy;

  function pickSource(v: ReflexSource) {
    setSource(v);
    setMatch(""); // slug vs. keyword don't transfer between sources
    if (v === "file" || v === "download" || v === "run_ended") setAction("session");
  }
  function pickAction(v: ReflexAction) {
    setAction(v);
    setTarget(""); // a workflow name isn't a remote-agent name
  }
  function pickShape(next: boolean) {
    setEveryday(next);
    if (next) {
      if (!(EVERYDAY_SOURCES as readonly string[]).includes(source)) pickSource("comm");
      if (action !== EVERYDAY_ACTION) pickAction(EVERYDAY_ACTION);
    }
  }
  function resetForm() {
    setName("");
    setMatch("");
    setTarget("");
    setTaskTemplate("");
    setProjectId("");
    setEnabled(true);
    setFolderPath("");
    setGlob("");
    setSite("");
    setWorksIn("");
    setPerHour("");
    setEndedWhat("schedule");
    setEndedName("");
    setEndedOutcome("failed");
    setEndedAgain(false);
    setSendFiles(false);
    setSendFilesWas(false);
    setEveryday(true);
    setSource("comm");
    setAction(EVERYDAY_ACTION);
    setEditingId(null);
  }
  /** v1.449.0: Edit opens the add form prefilled with the rule. */
  function startEdit(r: ReflexRule) {
    setEditingId(r.id);
    setEveryday(isEveryday(r));
    setName(r.name);
    setSource(r.source);
    setMatch(r.match);
    setAction(r.action);
    setTarget(r.target);
    setTaskTemplate(r.task_template);
    setProjectId(r.project_id ?? "");
    setEnabled(r.enabled);
    setFolderPath(r.start?.path ?? "");
    setGlob(r.start?.glob ?? "");
    setSite(r.start?.match_site ?? "");
    setWorksIn(r.workspace_root ?? "");
    setPerHour(r.max_fires_per_hour ? String(r.max_fires_per_hour) : "");
    setEndedWhat(r.start?.what ?? "schedule");
    setEndedName(r.start?.name ?? "");
    setEndedOutcome(r.start?.outcome ?? "failed");
    setEndedAgain(r.start?.again === true);
    setSendFiles(r.send_files === true);
    setSendFilesWas(r.send_files === true);
    setFormError(null);
    setFormOk(null);
    setOpen(true);
    setFocusForm((n) => n + 1);
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busyRef.current || busy) return;
    // Client-side mirror of the backend's 400s — surface early, still trust the server.
    if (source === "webhook" && !match.trim()) {
      setFormError("A webhook rule needs a webhook slug.");
      return;
    }
    if (source === "file" && !folderPath.trim()) {
      setFormError("A rule that starts when a file lands needs the folder to watch.");
      return;
    }
    if (targetNeeded && !target.trim()) {
      setFormError(`A '${ACTION_LABEL[action]}' action needs a target.`);
      return;
    }
    busyRef.current = true;
    setBusy(true);
    setFormError(null);
    setFormOk(null);
    try {
      const limit = parseInt(perHour, 10);
      const wantFiles = action === "session" && sendFiles;
      const fields = {
        name: name.trim(),
        source,
        match: source === "file" || source === "run_ended" ? "" : match.trim(),
        action,
        target: targetNeeded ? target.trim() : "",
        task_template: templateShown ? taskTemplate : "",
        // Leap 05-a: where it starts, where it works, how often.
        ...(source === "file" ? { path: folderPath.trim(), glob: glob.trim() } : {}),
        ...(source === "download" ? { match_site: site.trim() } : {}),
        // Leap 05-b: which task, and how it must have ended.
        ...(source === "run_ended"
          ? { what: endedWhat, what_name: endedName.trim(), outcome: endedOutcome, again: againShown && endedAgain }
          : {}),
        ...(action === "session" ? { workspace_root: worksIn.trim() } : {}),
        ...(Number.isFinite(limit) && limit > 0 ? { max_fires_per_hour: limit } : {}),
        // 10-c: sent only when ticked (an add) or changed (an edit).
        ...(editingId
          ? wantFiles !== sendFilesWas
            ? { send_files: wantFiles }
            : {}
          : wantFiles
            ? { send_files: true }
            : {}),
      };
      if (editingId) {
        // PARTIAL on the daemon, but the form holds every field, so all ride;
        // "" clears the grounding (a remote agent has none).
        await patch(`/reflex/rules/${encodeURIComponent(editingId)}`, {
          ...fields,
          project_id: projectShown && projectId ? projectId : "",
          enabled,
        });
        setFormOk("Rule saved. The change applies to the next signal.");
        resetForm();
        setOpen(false);
      } else {
        await post("/reflex/rules", {
          ...fields,
          project_id: projectShown && projectId ? projectId : null,
          enabled,
        });
        setFormOk("Rule added — it's live now and survives restarts.");
        setName("");
        setMatch("");
        setTarget("");
        setTaskTemplate("");
        setProjectId("");
        setEnabled(true);
        setFolderPath("");
        setGlob("");
        setSite("");
        setWorksIn("");
        setPerHour("");
        setEndedName("");
        setEndedAgain(false);
        setSendFiles(false);
      }
      reload();
    } catch (err) {
      // The daemon's 400 detail is already specific — show it verbatim.
      setFormError(err instanceof ApiError ? err.message : String(err));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  async function toggle(r: ReflexRule) {
    if (actingRef.current.has(r.id)) return;
    const key = `toggle:${r.id}`;
    actingRef.current.add(r.id);
    setActing(key);
    setRowError(null);
    try {
      await patch(`/reflex/rules/${encodeURIComponent(r.id)}`, { enabled: !r.enabled });
      reload();
    } catch (err) {
      setRowError(err instanceof ApiError ? err.message : String(err));
    } finally {
      actingRef.current.delete(r.id);
      setActing((cur) => (cur === key ? null : cur));
    }
  }

  // Leap 05-a (D-05.3): the two answers to a rule that paused itself.
  async function answerPause(r: ReflexRule, how: "resume" | "keep-paused") {
    if (actingRef.current.has(r.id)) return;
    const key = `pause:${r.id}`;
    actingRef.current.add(r.id);
    setActing(key);
    setRowError(null);
    try {
      await post(`/reflex/rules/${encodeURIComponent(r.id)}/${how}`);
      reload();
    } catch (err) {
      setRowError(err instanceof ApiError ? err.message : String(err));
    } finally {
      actingRef.current.delete(r.id);
      setActing((cur) => (cur === key ? null : cur));
    }
  }

  async function test(r: ReflexRule) {
    if (actingRef.current.has(r.id)) return;
    const key = `test:${r.id}`;
    actingRef.current.add(r.id);
    setActing(key);
    setRowError(null);
    try {
      const res = await post<TestResult>(`/reflex/rules/${encodeURIComponent(r.id)}/test`);
      setTestResults((prev) => ({ ...prev, [r.id]: res }));
      reload(); // fire_count / last_fired_at just changed
    } catch (err) {
      setTestResults((prev) => ({
        ...prev,
        [r.id]: {
          rule_id: r.id,
          ok: false,
          kind: r.action,
          error: err instanceof ApiError ? err.message : String(err),
        },
      }));
    } finally {
      actingRef.current.delete(r.id);
      setActing((cur) => (cur === key ? null : cur));
    }
  }

  // Leap 06-a: Rehearse runs the rule once on a sample and changes nothing;
  // its report shows under the row. (Run now, in the row's menu, fires it
  // for real.)
  async function rehearse(r: ReflexRule) {
    if (actingRef.current.has(r.id)) return;
    const key = `rehearse:${r.id}`;
    actingRef.current.add(r.id);
    setActing(key);
    setRowError(null);
    try {
      const view = decodeRehearsal(await post<unknown>("/rehearsals", { kind: "rule", id: r.id }));
      if (view) setRehearsals((prev) => ({ ...prev, [r.id]: view }));
    } catch (err) {
      setRowError(err instanceof ApiError ? err.message : String(err));
    } finally {
      actingRef.current.delete(r.id);
      setActing((cur) => (cur === key ? null : cur));
    }
  }

  async function remove(r: ReflexRule) {
    if (actingRef.current.has(r.id)) return;
    actingRef.current.add(r.id);
    setRowError(null);
    try {
      await del(`/reflex/rules/${encodeURIComponent(r.id)}`);
      setTestResults((prev) => {
        const next = { ...prev };
        delete next[r.id];
        return next;
      });
      reload();
    } catch (err) {
      setRowError(err instanceof ApiError ? err.message : String(err));
    } finally {
      actingRef.current.delete(r.id);
    }
  }

  function testDetail(res: TestResult): string {
    if (res.run_id) return `run ${res.run_id}`;
    if (res.session_id) return `session ${res.session_id}`;
    if (res.agent) return `agent ${res.agent}`;
    return "";
  }

  function renderRule(r: ReflexRule) {
    const res = testResults[r.id];
    // v1.449.0 (Wave D item 34): a rule whose source cannot hear anything
    // right now says so on its row (only when /triggers answered — a guess
    // never reads as "off"; a switched-off rule says nothing more).
    const offWords = r.enabled ? sourceOffWords(r.source, triggersApi.data) : "";
    const paused = r.enabled ? pausedWords(r) : "";
    const meta = SOURCE_META[r.source] ?? SOURCE_META.comm;
    const lines = r.when_words
      ? {
          when: r.when_words,
          // 10-c review 2: only a rule that runs an agent sends its files.
          does: [r.does_words ?? "", r.action === "session" && r.send_files === true ? SENDS_FILES_WORDS : ""]
            .filter(Boolean)
            .join(" "),
          where: r.where_words ?? "",
          limits: r.limits_words ?? "",
        }
      : null;
    return (
      <div
        key={r.id}
        id={`rule-${r.id}`}
        data-testid={`reflex-row-${r.id}`}
        // Next leaps 38-c: a row Chat beside's Point can point at.
        data-ij-row=""
        className={`rounded-xl border bg-white/[0.02] p-4 transition-colors hover:bg-white/[0.03] ${
          focusRule === r.id ? "border-accent/40" : "border-white/[0.06]"
        }`}
      >
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <Badge value={meta.badge} tone={meta.tone} />
              {r.name ? (
                <span data-ij-row-name="" className="truncate font-medium text-zinc-100">
                  {r.name}
                </span>
              ) : (
                <span data-ij-row-name="" className="text-zinc-600">
                  unnamed
                </span>
              )}
              {r.project_id && (
                <span
                  title={`Grounded in project ${projectName(r.project_id)}`}
                  className="inline-flex min-w-0 items-center"
                >
                  <Badge value={projectName(r.project_id)} tone="cyan" />
                </span>
              )}
            </div>
            <div className="mt-1.5">
              {/* Leap 05-a: the same four lines as its card in chat. */}
              {lines ? <RuleLines lines={lines} testId={`reflex-lines-${r.id}`} /> : <RuleSentence r={r} />}
            </div>
            <ReportsTo kind="rule" id={r.id} to={r.reports_to} onChanged={reload} />
            {/* Next leaps 07-c: its runs use the Jarvis browser with nobody
                there; Turn off, with Undo. */}
            <JarvisBrowserUse kind="rule" id={r.id} browser={r.browser} onChanged={reload} />
            {/* Leap 05-c: what it may do without asking (kept after its
                rehearsal, or "Always for this rule"), each with Remove. */}
            <HeldOks grants={r.standing_grants} place="rule" name={r.name || r.id} onRemoved={reload} />
            {r.limits_stop?.words && (
              <p
                data-testid={`reflex-limits-stop-${r.id}`}
                className="mt-1.5 min-w-0 break-words text-[12px] text-amber-300"
              >
                <span className="font-medium">Needs you:</span>{" "}
                {ownPage(r.limits_stop.href) ? (
                  <Link href={ownPage(r.limits_stop.href)} className="underline-offset-2 hover:underline">
                    {limitsStopWords(r.limits_stop.words)}
                  </Link>
                ) : (
                  limitsStopWords(r.limits_stop.words)
                )}
              </p>
            )}
            {/* Leap 06-c: made in chat, it waits to be kept. */}
            <RehearseFirstLine kind="rule" id={r.id} raw={r.rehearse} onChanged={reload} />
            <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-zinc-600">
              <span>
                Fired <span className="text-zinc-400">{r.fire_count}×</span>
              </span>
              {r.last_fired_at && (
                <span>last {new Date(r.last_fired_at).toLocaleString()}</span>
              )}
              {r.rehearsed_at && (
                <span data-testid={`reflex-rehearsed-${r.id}`}>
                  Rehearsed {new Date(r.rehearsed_at).toLocaleDateString(undefined, { day: "numeric", month: "short" })}
                </span>
              )}
              {r.last_result && ownPage(r.last_href) && (
                <span data-testid={`reflex-last-result-${r.id}`} className="text-zinc-400">
                  <Link href={ownPage(r.last_href)} className="underline-offset-2 hover:underline">
                    {r.last_result}
                  </Link>
                </span>
              )}
              {r.last_error && (
                <span
                  data-testid={`reflex-last-error-${r.id}`}
                  className="max-w-[24rem] truncate text-amber-300"
                  title={`Last signal matched but the rule could not start: ${r.last_error}`}
                >
                  could not start: {r.last_error}
                </span>
              )}
              {offWords && (
                <span data-testid={`reflex-source-off-${r.id}`} className="text-tone-warn">
                  {sourceOffHref(r.source).startsWith("/") ? (
                    <Link href={sourceOffHref(r.source)} className="underline-offset-2 hover:underline">
                      {offWords}
                    </Link>
                  ) : (
                    <a href={sourceOffHref(r.source)} className="underline-offset-2 hover:underline">
                      {offWords}
                    </a>
                  )}
                </span>
              )}
              {!lines && templateShownFor(r) && r.task_template.trim() && (
                <span className="max-w-[18rem] truncate" title={r.task_template}>
                  task: {r.task_template.trim()}
                </span>
              )}
              {r.watcher?.last_error && (
                <span data-testid={`reflex-watcher-error-${r.id}`} className="text-tone-warn">
                  {r.watcher.last_error.startsWith("root unreachable")
                    ? "The folder it watches can't be reached right now."
                    : "The folder it watches could not be read."}
                </span>
              )}
              {/* Review (05-a): a file rule whose folder is not watched says
                  so (its watcher is missing: nothing will start it). */}
              {r.source === "file" && r.watcher === null && (
                <span data-testid={`reflex-watcher-missing-${r.id}`} className="text-tone-warn">
                  Its folder is not being watched, so no file can start it. Save the rule again to watch it.
                </span>
              )}
            </div>
          </div>
          {/* Leap 06-a: the row's presses wrap at 390 px (never pan). */}
          <div className="flex min-w-0 max-w-full flex-wrap items-center gap-2">
            <Toggle
              enabled={r.enabled}
              busy={acting === `toggle:${r.id}`}
              onChange={() => toggle(r)}
            />
            {/* Leap 06-a: Rehearse replaces Test (one word): it runs the rule
                once on a sample and changes nothing. Run now — a real fire —
                waits in the row's menu. A rule that starts a workflow cannot
                be rehearsed yet (06-b), so it offers none (as Schedules). */}
            {r.action !== "workflow" && (
              <button
                type="button"
                onClick={() => rehearse(r)}
                disabled={acting === `rehearse:${r.id}` || rehearsals[r.id]?.status === "running"}
                title="Run this rule once on a sample and see what it would do, changing nothing"
                data-testid={`reflex-rehearse-${r.id}`}
                className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-2.5 py-1 text-xs font-medium text-zinc-400 transition-colors hover:border-accent/40 hover:text-accent-soft disabled:opacity-40"
              >
                {acting === `rehearse:${r.id}` ? (
                  <LoaderInline label="Starting…" />
                ) : (
                  <>
                    <Eye size={13} aria-hidden="true" /> Rehearse
                  </>
                )}
              </button>
            )}
            <button
              type="button"
              onClick={() => startEdit(r)}
              data-testid={`reflex-edit-${r.id}`}
              title={`Edit rule "${r.name || r.id}"`}
              aria-label={`Edit rule ${r.name || r.id}`}
              className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-2.5 py-1 text-xs font-medium text-zinc-400 transition-colors hover:border-accent/40 hover:text-accent-soft"
            >
              <Pencil size={13} /> Edit
            </button>
            <ConfirmButton
              onConfirm={() => remove(r)}
              label="Delete"
              title={`Delete rule "${r.name || r.id}"`}
            />
            <RowMenu
              label={`More for rule ${r.name || r.id}`}
              testId={`reflex-more-${r.id}`}
              items={[
                {
                  label: acting === `test:${r.id}` ? "Running…" : "Run now",
                  title: "Run this rule now, for real, with a test signal",
                  onSelect: () => void test(r),
                  disabled: acting === `test:${r.id}`,
                  testId: `reflex-run-now-${r.id}`,
                },
              ]}
            />
          </div>
        </div>

        {paused && (
          <div
            data-testid={`reflex-paused-${r.id}`}
            className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-amber-500/25 bg-amber-500/[0.06] px-3 py-2 text-[12px] text-amber-200/90"
          >
            <span className="inline-flex min-w-0 items-center gap-1.5">
              <PauseCircle size={13} aria-hidden="true" className="shrink-0" />
              <span className="min-w-0 break-words">
                {paused} {r.source === "file" ? PAUSED_FILES_WAIT : ""}
              </span>
            </span>
            <span className="inline-flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={() => void answerPause(r, "resume")}
                disabled={acting === `pause:${r.id}`}
                data-testid={`reflex-resume-${r.id}`}
                className="rounded-lg border border-white/15 px-2.5 py-1 text-xs font-medium text-zinc-100 hover:border-white/30 disabled:opacity-50"
              >
                {RESUME}
              </button>
              <button
                type="button"
                onClick={() => void answerPause(r, "keep-paused")}
                disabled={acting === `pause:${r.id}`}
                data-testid={`reflex-keep-paused-${r.id}`}
                title={KEEP_PAUSED_WORDS}
                className="text-xs text-zinc-400 underline-offset-2 hover:text-zinc-200 hover:underline disabled:opacity-50"
              >
                {KEEP_PAUSED}
              </button>
            </span>
          </div>
        )}

        {rehearsals[r.id] && (
          <div className="mt-3">
            <RehearsalReport
              key={rehearsals[r.id].id}
              id={rehearsals[r.id].id}
              initial={rehearsals[r.id]}
              onClose={() =>
                setRehearsals((prev) => {
                  const next = { ...prev };
                  delete next[r.id];
                  return next;
                })
              }
              onKept={() => reload()}
              onChange={(v) => setRehearsals((prev) => (prev[r.id] ? { ...prev, [r.id]: v } : prev))}
            />
          </div>
        )}

        {res && (
          <div className="mt-3">
            {res.ok && typeof res.words === "string" && res.words.trim() ? (
              <SuccessNote>
                <span data-testid={`reflex-test-result-${r.id}`}>
                  {res.words.trim()}
                  {ownPage(res.href) ? (
                    <>
                      {" "}
                      <Link href={ownPage(res.href)} className="underline underline-offset-2">
                        Open it
                      </Link>
                    </>
                  ) : null}
                </span>
              </SuccessNote>
            ) : res.ok ? (
              <SuccessNote>
                Fired {res.kind}
                {testDetail(res) ? ` · ${testDetail(res)}` : ""}.
              </SuccessNote>
            ) : (
              <ErrorNote>{res.error || `Test failed (${res.kind}).`}</ErrorNote>
            )}
          </div>
        )}
      </div>
    );
  }

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="Rules"
          subtitle={
            view === "watchers"
              ? "Each watcher keeps an eye on a folder and suggests a next step in Autonomy → Suggestions when files change."
              : view === "webhooks"
                ? "Let other apps tell Iron Jarvis something happened (a rule decides what to do), or let Iron Jarvis tell other apps when work finishes."
                : "When a file lands in a folder, a download finishes, a message arrives, a webhook fires or another task fails, run a workflow, a remote agent, or Jarvis on this PC, automatically. Your schedules are listed here too."
          }
          center={
            <ViewSwitch
              views={REFLEX_VIEWS}
              value={view}
              onChange={chooseView}
              label="Rules, watchers or webhooks"
              prefix="reflex-view"
            />
          }
          actions={
            view === "rules" ? (
              <button
                type="button"
                onClick={() => {
                  // An open Edit becomes a fresh Add (never an edit left half done).
                  if (editingId) {
                    resetForm();
                    setOpen(true);
                  } else setOpen((v) => !v);
                }}
                className="btn-accent"
              >
                <Plus size={14} /> Add rule
              </button>
            ) : undefined
          }
        />
      </Reveal>
      {view === "watchers" ? (
        <div role="tabpanel" id="reflex-view-panel-watchers" aria-labelledby="reflex-view-tab-watchers">
          <WatchersPanel
            embedded
            onOpenRules={(ruleId) => {
              chooseView("rules");
              if (ruleId) {
                focused.current = false;
                setFocusRule(ruleId);
              }
            }}
          />
        </div>
      ) : view === "webhooks" ? (
        <div role="tabpanel" id="reflex-view-panel-webhooks" aria-labelledby="reflex-view-tab-webhooks">
          <WebhooksPanel embedded onOpenRules={() => chooseView("rules")} />
        </div>
      ) : (
        <div role="tabpanel" id="reflex-view-panel-rules" aria-labelledby="reflex-view-tab-rules" className="space-y-6">
      {offline && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}

      {open && (
        <Reveal>
          <Card title={editingId ? "Edit rule" : "Add rule"} icon={editingId ? <Pencil size={15} /> : <Plus size={15} />}>
            <form onSubmit={submit} className="space-y-3.5">
              {/* v1.449.0 (Wave D item 34): the everyday shape first; the
                  other shapes behind one choice. */}
              <div role="radiogroup" aria-label="Kind of rule" className="flex flex-wrap gap-1.5">
                <button
                  type="button"
                  role="radio"
                  aria-checked={everyday}
                  onClick={() => pickShape(true)}
                  data-testid="reflex-shape-everyday"
                  className={`rounded-lg px-2.5 py-1 text-xs transition-colors ${
                    everyday ? "bg-accent/15 text-zinc-100" : "text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200"
                  }`}
                >
                  A message arrives → an agent does a task
                </button>
                <button
                  type="button"
                  role="radio"
                  aria-checked={!everyday}
                  onClick={() => pickShape(false)}
                  data-testid="reflex-shape-other"
                  className={`rounded-lg px-2.5 py-1 text-xs transition-colors ${
                    !everyday ? "bg-accent/15 text-zinc-100" : "text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200"
                  }`}
                >
                  Another kind of rule
                </button>
              </div>
              {/* Signal: source + match */}
              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label htmlFor={`${fid}-source`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Signal source
                  </label>
                  <select
                    id={`${fid}-source`}
                    ref={formStartRef}
                    aria-label="Signal source"
                    value={source}
                    onChange={(e) => pickSource(e.target.value as ReflexSource)}
                    className="field"
                  >
                    {(everyday ? EVERYDAY_SOURCES : SOURCE_ORDER).map((s) => (
                      <option key={s} value={s}>
                        {SOURCE_META[s].option}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label htmlFor={`${fid}-match`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    {SOURCE_META[source].matchLabel}
                  </label>
                  {source === "run_ended" ? (
                    <select
                      id={`${fid}-match`}
                      aria-label="Which task"
                      value={endedWhat}
                      onChange={(e) => setEndedWhat(e.target.value as EndedWhat)}
                      className="field"
                      data-testid="reflex-ended-what"
                    >
                      {ENDED_WHAT_CHOICES.map((c) => (
                        <option key={c.value} value={c.value}>
                          {c.label}
                        </option>
                      ))}
                    </select>
                  ) : source === "file" ? (
                    <>
                      <input
                        id={`${fid}-match`}
                        value={folderPath}
                        onChange={(e) => setFolderPath(e.target.value)}
                        placeholder={SOURCE_META.file.matchPlaceholder}
                        className="field font-mono"
                        data-testid="reflex-folder"
                      />
                      <div className="mt-1 text-[11px] text-zinc-600">
                        Its full location on this PC. Files already there are left alone; it looks every few minutes.
                      </div>
                    </>
                  ) : source === "webhook" ? (
                    inboundSlugs.length > 0 ? (
                      <select
                        id={`${fid}-match`}
                        aria-label="Webhook slug"
                        value={match}
                        onChange={(e) => setMatch(e.target.value)}
                        className="field"
                      >
                        <option value="">Select a webhook…</option>
                        {inboundSlugs.map((s) => (
                          <option key={s} value={s}>
                            {s}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <>
                        <input
                          id={`${fid}-match`}
                          value={match}
                          onChange={(e) => setMatch(e.target.value)}
                          placeholder="github-push"
                          className="field font-mono"
                        />
                        <div className="mt-1 text-[11px] text-zinc-600">
                          No inbound webhooks yet — type a slug, or register one in the{" "}
                          <button
                            type="button"
                            onClick={() => chooseView("webhooks")}
                            className="text-accent-soft underline-offset-2 hover:underline"
                          >
                            Webhooks
                          </button>{" "}
                          tab.
                        </div>
                      </>
                    )
                  ) : (
                    <>
                      <input
                        id={`${fid}-match`}
                        value={match}
                        onChange={(e) => setMatch(e.target.value)}
                        placeholder={SOURCE_META[source].matchPlaceholder}
                        className="field font-mono"
                      />
                      <div className="mt-1 text-[11px] text-zinc-600">
                        {SOURCE_META[source].matchHint}
                      </div>
                    </>
                  )}
                </div>
              </div>

              {/* Leap 05-a: a file rule's pattern, a download rule's site. */}
              {source === "file" && (
                <div>
                  <label htmlFor={`${fid}-glob`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Only files like (optional)
                  </label>
                  <input
                    id={`${fid}-glob`}
                    value={glob}
                    onChange={(e) => setGlob(e.target.value)}
                    placeholder="*.pdf"
                    className="field font-mono"
                  />
                </div>
              )}
              {/* Leap 05-b: which one, by name, and how it must have ended. */}
              {source === "run_ended" && (
                <div className="grid gap-3 sm:grid-cols-2">
                  <div>
                    <label htmlFor={`${fid}-ended-name`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                      Its name (optional)
                    </label>
                    <input
                      id={`${fid}-ended-name`}
                      value={endedName}
                      onChange={(e) => setEndedName(e.target.value)}
                      placeholder={SOURCE_META.run_ended.matchPlaceholder}
                      className="field"
                      data-testid="reflex-ended-name"
                    />
                    <div className="mt-1 text-[11px] text-zinc-600">Blank = any of that kind.</div>
                  </div>
                  <div>
                    <label htmlFor={`${fid}-ended-outcome`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                      When it
                    </label>
                    <select
                      id={`${fid}-ended-outcome`}
                      value={endedOutcome}
                      onChange={(e) => setEndedOutcome(e.target.value as EndedOutcome)}
                      className="field"
                      data-testid="reflex-ended-outcome"
                    >
                      {ENDED_OUTCOME_CHOICES.map((c) => (
                        <option key={c.value} value={c.value}>
                          {c.label}
                        </option>
                      ))}
                    </select>
                    <div className="mt-1 text-[11px] text-zinc-600">
                      The work this rule does never starts it, or a rule like it, again.
                    </div>
                  </div>
                  {againShown && (
                    <label className="flex cursor-pointer items-start gap-2 text-sm text-zinc-300 sm:col-span-2">
                      <input
                        type="checkbox"
                        checked={endedAgain}
                        onChange={(e) => setEndedAgain(e.target.checked)}
                        className="mt-0.5 h-4 w-4 shrink-0 rounded border-white/20 bg-transparent accent-cyan-500"
                        data-testid="reflex-ended-again"
                      />
                      <span className="min-w-0 break-words">
                        {ONCE_MORE_LABEL}
                        <span className="block text-[11px] text-zinc-600">{ONCE_MORE_WORDS}</span>
                      </span>
                    </label>
                  )}
                </div>
              )}
              {source === "download" && (
                <div>
                  <label htmlFor={`${fid}-site`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    From the site (optional)
                  </label>
                  <input
                    id={`${fid}-site`}
                    value={site}
                    onChange={(e) => setSite(e.target.value)}
                    placeholder="irs.gov"
                    className="field font-mono"
                  />
                  <div className="mt-1 text-[11px] text-zinc-600">
                    A download starts its work carefully: the file came from a website.
                  </div>
                </div>
              )}

              {/* Action: action + target (the everyday shape is always "an
                  agent does the task below", so it shows no picker). */}
              {everyday ? (
                <p data-testid="reflex-everyday-action" className="text-[12px] text-zinc-400">
                  Then an agent does the task below, and reports back.
                </p>
              ) : (
              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label htmlFor={`${fid}-action`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Action
                  </label>
                  <select
                    id={`${fid}-action`}
                    aria-label="Action"
                    value={action}
                    onChange={(e) => pickAction(e.target.value as ReflexAction)}
                    className="field"
                  >
                    <option value="workflow">Run a workflow</option>
                    <option value="remote_agent">Delegate to a remote agent</option>
                    <option value="session">Run an agent</option>
                  </select>
                </div>
                {targetNeeded && (
                  <div>
                    {/* v1.316.0: a <label> only when there IS a picker to
                        name — with none saved yet it is a plain heading over
                        the "create one first" note. */}
                    {(action === "workflow" ? workflowNames.length > 0 : agentNames.length > 0) ? (
                      <label htmlFor={`${fid}-target`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                        {action === "workflow" ? "Workflow" : "Remote agent"}
                      </label>
                    ) : (
                      <p className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                        {action === "workflow" ? "Workflow" : "Remote agent"}
                      </p>
                    )}
                    {action === "workflow" ? (
                      workflowNames.length > 0 ? (
                        <select
                          id={`${fid}-target`}
                          aria-label="Workflow"
                          value={target}
                          onChange={(e) => setTarget(e.target.value)}
                          className="field"
                        >
                          <option value="">Select a workflow…</option>
                          {workflowNames.map((w) => (
                            <option key={w} value={w}>
                              {w}
                            </option>
                          ))}
                          {targetUnknown && (
                            <option value={target}>{target} (not saved yet)</option>
                          )}
                        </select>
                      ) : (
                        <div className="rounded-xl border border-amber-500/25 bg-amber-500/[0.06] px-3 py-2 text-[11px] text-amber-300/90">
                          No saved workflows yet — create one on the{" "}
                          <Link href="/workflows" className="underline-offset-2 hover:underline">
                            Workflows
                          </Link>{" "}
                          page first.
                        </div>
                      )
                    ) : agentNames.length > 0 ? (
                      <select
                        id={`${fid}-target`}
                        aria-label="Remote agent"
                        value={target}
                        onChange={(e) => setTarget(e.target.value)}
                        className="field"
                      >
                        <option value="">Select a remote agent…</option>
                        {agentNames.map((a) => (
                          <option key={a} value={a}>
                            {a}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <div className="rounded-xl border border-amber-500/25 bg-amber-500/[0.06] px-3 py-2 text-[11px] text-amber-300/90">
                        No remote agents yet. Add one on the{" "}
                        <Link href="/agents" className="underline-offset-2 hover:underline">
                          Agents
                        </Link>{" "}
                        page first.
                      </div>
                    )}
                    {targetUnknown && (
                      <p className="mt-1.5 text-[11px] text-amber-300/90">
                        “{target}” isn&apos;t a saved workflow yet — save it on
                        the Workflows page, then add this rule.
                      </p>
                    )}
                  </div>
                )}
              </div>
              )}

              {/* The task it hands over (session / remote_agent only).
                  v1.316.0: shown as "Task" — "template" is the saved prompt
                  on /templates; the wire field stays task_template. */}
              {templateShown && (
                <div>
                  <label htmlFor={`${fid}-task`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Task
                  </label>
                  <textarea
                    id={`${fid}-task`}
                    value={taskTemplate}
                    onChange={(e) => setTaskTemplate(e.target.value)}
                    rows={3}
                    placeholder="Triage this: {body}"
                    className="field font-mono"
                  />
                  <div className="mt-1 text-[11px] text-zinc-600">
                    {source === "run_ended" ? (
                      <>
                        Placeholders <code className="font-mono text-accent-soft">{"{what}"}</code> /{" "}
                        <code className="font-mono text-accent-soft">{"{outcome}"}</code> /{" "}
                        <code className="font-mono text-accent-soft">{"{reason}"}</code> /{" "}
                        <code className="font-mono text-accent-soft">{"{detail}"}</code> are filled from the
                        task that ended (what it said comes in as data). Blank = find out why and say so.
                      </>
                    ) : source === "file" || source === "download" ? (
                      <>
                        Placeholders <code className="font-mono text-accent-soft">{"{file}"}</code> /{" "}
                        <code className="font-mono text-accent-soft">{"{path}"}</code> /{" "}
                        <code className="font-mono text-accent-soft">{"{folder}"}</code>
                        {source === "download" ? (
                          <>
                            {" "}/ <code className="font-mono text-accent-soft">{"{site}"}</code>
                          </>
                        ) : null}{" "}
                        are filled from the file. Blank = a sensible default.
                      </>
                    ) : (
                      <>
                        Placeholders <code className="font-mono text-accent-soft">{"{body}"}</code> /{" "}
                        <code className="font-mono text-accent-soft">{"{text}"}</code> /{" "}
                        <code className="font-mono text-accent-soft">{"{slug}"}</code> are filled from
                        the triggering signal. Blank = a sensible default.
                      </>
                    )}
                  </div>
                </div>
              )}

              {/* Leap 05-a: where the work runs, and how often it may start. */}
              {action === "session" && (
                <div className="grid gap-3 sm:grid-cols-[1fr_auto]">
                  <div>
                    <label htmlFor={`${fid}-works-in`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                      Where it works (optional)
                    </label>
                    <input
                      id={`${fid}-works-in`}
                      value={worksIn}
                      onChange={(e) => setWorksIn(e.target.value)}
                      placeholder={source === "file" ? "The folder it watches" : "A folder of its own"}
                      className="field font-mono"
                    />
                  </div>
                  <div>
                    <label htmlFor={`${fid}-per-hour`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                      Starts an hour, at most
                    </label>
                    <input
                      id={`${fid}-per-hour`}
                      type="number"
                      min={1}
                      max={120}
                      value={perHour}
                      onChange={(e) => setPerHour(e.target.value)}
                      placeholder="12"
                      className="field w-24 font-mono"
                    />
                  </div>
                  {/* 10-c: off unless ticked; the files go after a run finishes. */}
                  <label className="flex cursor-pointer items-start gap-2 text-sm text-zinc-300 sm:col-span-2">
                    <input
                      type="checkbox"
                      checked={sendFiles}
                      onChange={(e) => setSendFiles(e.target.checked)}
                      className="mt-0.5 h-4 w-4 shrink-0 rounded border-white/20 bg-transparent accent-cyan-500"
                      aria-label={SEND_FILES_LABEL}
                      data-testid="reflex-send-files"
                    />
                    <span className="min-w-0 break-words">
                      {SEND_FILES_LABEL}
                      <span className="block text-[11px] text-zinc-600">{SEND_FILES_HELP}</span>
                    </span>
                  </label>
                </div>
              )}

              {/* Project grounding (context spine) — session/workflow actions */}
              {projectShown && (
                <div>
                  <label htmlFor={`${fid}-project`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Run inside a project (optional)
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
                    {action === "workflow"
                      ? "Grounds the run in that project's context. A workflow that carries its own project pin keeps it."
                      : "The session runs with that project's brief, instructions, and files."}
                  </div>
                </div>
              )}

              {/* Name + enabled */}
              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label htmlFor={`${fid}-name`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Name (optional)
                  </label>
                  <input
                    id={`${fid}-name`}
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="deploy → nightly"
                    className="field"
                  />
                </div>
                <div className="flex items-end">
                  <label className="flex cursor-pointer items-center gap-2 pb-2.5 text-sm text-zinc-300">
                    <input
                      type="checkbox"
                      checked={enabled}
                      onChange={(e) => setEnabled(e.target.checked)}
                      className="h-4 w-4 rounded border-white/20 bg-transparent accent-cyan-500"
                    />
                    Enabled
                  </label>
                </div>
              </div>

              <div className="flex items-center gap-2">
                <button type="submit" disabled={!canSubmit} className="btn-accent">
                  {busy ? (
                    <LoaderInline label={editingId ? "Saving…" : "Adding…"} />
                  ) : editingId ? (
                    "Save changes"
                  ) : (
                    <>
                      <Plus size={14} /> Add rule
                    </>
                  )}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setOpen(false);
                    if (editingId) resetForm();
                  }}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-white/10 px-3 py-2 text-sm text-zinc-400 transition-colors hover:border-white/20 hover:text-zinc-200"
                >
                  <X size={14} /> Cancel
                </button>
              </div>
              <div className="text-[11px] text-zinc-600">
                Every fired rule still runs through the normal permission engine. Nothing acts
                unreviewed.
              </div>
              {formOk && <SuccessNote>{formOk}</SuccessNote>}
              {formError && <ErrorNote>{formError}</ErrorNote>}
            </form>
          </Card>
        </Reveal>
      )}

      <Reveal>
        <Card title={`Your rules${rules.length ? ` · ${rules.length}` : ""}`} icon={<Zap size={15} />}>
          {rowError && (
            <div className="mb-3">
              <ErrorNote>{rowError}</ErrorNote>
            </div>
          )}
          {loading && !data ? (
            <SkeletonRows rows={4} />
          ) : error && !data ? (
            <LoadFailedLine thing="Rules" error={error} onRetry={reload} />
          ) : rules.length === 0 ? (
            // v1.314.0: on a fresh install the page explanation lives in the (i)
            // popover (v1.214.1), so this empty state is the one place a new
            // user learns what a reflex IS. The button opens the SAME form the
            // header button opens (it opens, never toggles) and, since
            // v1.316.0, scrolls to it and focuses its first field.
            // Every example below maps to a real source + action in the form.
            <Empty
              icon={<Zap size={24} />}
              title="Start work when something happens"
              examples={[
                "When a PDF lands in your Intake folder, file it by sender",
                "When an email about “invoice” arrives, start a task to file it",
                "When a calendar event called “standup” is coming up, run a workflow",
                "When another app calls your webhook, start a session",
              ]}
              action={{ label: "Add your first rule", onClick: openFromEmpty }}
            >
              A rule works like if-this-then-that: a signal comes in, and Iron Jarvis starts the
              work you picked. Anything risky still asks you first.
            </Empty>
          ) : (
            <div className="space-y-6">
              {SOURCE_ORDER.map((s) => {
                const group = rules.filter((r) => r.source === s);
                if (group.length === 0) return null;
                const meta = SOURCE_META[s];
                const Icon = meta.icon;
                return (
                  <div key={s} className="space-y-2.5">
                    <div className="flex items-center gap-2">
                      <Icon size={13} className={meta.iconClass} />
                      <SectionLabel>
                        {meta.section} · {group.length}
                      </SectionLabel>
                    </div>
                    {group.map(renderRule)}
                  </div>
                );
              })}
            </div>
          )}
        </Card>
      </Reveal>

      {/* Leap 05-b: every start in one place — your schedules start at a
          time; each row opens Schedules, where it is changed. */}
      {schedules.length > 0 && (
        <Reveal>
          <Card title={`${AT_A_TIME} · ${schedules.length}`} icon={<Clock size={15} />}>
            <p className="mb-3 text-[12px] text-zinc-500">{AT_A_TIME_WORDS}</p>
            <div className="space-y-2" data-testid="reflex-at-a-time">
              {schedules.map((row) => (
                <Link
                  key={row.id}
                  href={row.href}
                  data-testid={`reflex-schedule-${row.id}`}
                  // Next leaps 38-c: a row Chat beside's Point can point at.
                  data-ij-row=""
                  className="block min-w-0 rounded-xl border border-white/[0.06] bg-white/[0.02] px-4 py-3 transition-colors hover:bg-white/[0.04]"
                >
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <span className="min-w-0 break-words font-medium text-zinc-100">{row.name}</span>
                    {!row.enabled && <Badge value="off" tone="slate" />}
                  </div>
                  <div className="mt-1 min-w-0 break-words text-[12px] text-zinc-300">
                    {row.when_words} {row.does_words}
                  </div>
                  {row.last_words && (
                    <div className="mt-1 min-w-0 break-words text-[11px] text-zinc-500">{row.last_words}</div>
                  )}
                </Link>
              ))}
            </div>
          </Card>
        </Reveal>
      )}

      <Reveal>
        <div id="reflex-triggers">
          <TriggersCard />
        </div>
      </Reveal>

      {/* Legend of what the three actions do (quiet reference). */}
      {rules.length > 0 && (
        <Reveal>
          <Card>
            <div className="flex flex-wrap gap-x-6 gap-y-2 text-[11px] text-zinc-500">
              <span className="inline-flex items-center gap-1.5">
                <WorkflowIcon size={13} className="text-accent-soft" /> workflow: runs a saved
                multi-step process
              </span>
              <span className="inline-flex items-center gap-1.5">
                <Bot size={13} className="text-violet-300" /> remote agent — hands the task to
                an agent on another machine
              </span>
              <span className="inline-flex items-center gap-1.5">
                <TerminalSquare size={13} className="text-emerald-300" /> agent — Jarvis takes the task
                on this PC
              </span>
            </div>
          </Card>
        </Reveal>
      )}
        </div>
      )}
    </PageShell>
  );
}

/** Whether a rule's action carries a task template (mirrors `templateShown`). */
function templateShownFor(r: ReflexRule): boolean {
  return r.action === "session" || r.action === "remote_agent";
}

/* -------------------------------------------------------------------------- */
/*  Triggers card — makes the "the world starts work" story legible.           */
/*  Calendar polling is configured here; email + Slack point at Channels.      */
/* -------------------------------------------------------------------------- */

function TriggersCard() {
  const fid = useId(); // v1.316.0: ties the calendar labels
  const { data, reload } = useApi<TriggersStatus>("/triggers");
  const parts = triggersOf(data);
  const cal = parts.calendar;
  const emailActive = sourceActive(parts.email);
  const slackActive = sourceActive(parts.slack);

  // Calendar form (POST is one Save; ICS URL is write-only — never shown back).
  const [enabled, setEnabled] = useState(false);
  const [icsUrl, setIcsUrl] = useState("");
  const [lead, setLead] = useState("");
  const [busy, setBusy] = useState(false);
  const [removingCal, setRemovingCal] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);
  const seeded = useRef(false);
  const mountedRef = useRef(true);
  const calSaveRef = useRef(false);
  const calRemoveRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      calSaveRef.current = false;
      calRemoveRef.current = false;
    };
  }, []);

  // Seed the form from the server ONCE — later polls/reloads must not clobber edits.
  useEffect(() => {
    if (data && !seeded.current) {
      seeded.current = true;
      const seed = triggersOf(data).calendar;
      setEnabled(!!seed?.enabled);
      if (seed?.lead_minutes != null) setLead(String(seed.lead_minutes));
    }
  }, [data]);

  async function saveCalendar() {
    if (calSaveRef.current || busy) return;
    calSaveRef.current = true;
    setBusy(true);
    setErr(null);
    setOk(null);
    try {
      const body: { enabled: boolean; ics_url?: string; lead_minutes?: number } = { enabled };
      if (icsUrl.trim()) body.ics_url = icsUrl.trim();
      const n = parseInt(lead, 10);
      if (!Number.isNaN(n)) body.lead_minutes = n;
      await post("/triggers/calendar", body);
      if (!mountedRef.current) return;
      setIcsUrl(""); // clear — the URL is a secret, never re-displayed
      setOk(
        enabled
          ? "Calendar polling on. Upcoming events will fire matching rules."
          : "Calendar polling off.",
      );
      reload();
    } catch (e) {
      if (!mountedRef.current) return;
      setErr(e instanceof ApiError ? e.message : String(e));
    } finally {
      calSaveRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  /** v1.439.0: DELETE /triggers/calendar/url — the daemon says whether a
   *  saved link was really there (`removed`). */
  async function removeCalendarUrl() {
    if (calRemoveRef.current || removingCal) return;
    calRemoveRef.current = true;
    setRemovingCal(true);
    setErr(null);
    setOk(null);
    try {
      const res = await del<{ removed?: boolean }>("/triggers/calendar/url");
      if (!mountedRef.current) return;
      setOk(
        res?.removed
          ? "The saved calendar link was removed. Calendar events no longer start rules until you paste a new link."
          : "There was no saved calendar link to remove.",
      );
      reload();
    } catch (e) {
      if (!mountedRef.current) return;
      setErr(e instanceof ApiError ? e.message : String(e));
    } finally {
      calRemoveRef.current = false;
      if (mountedRef.current) setRemovingCal(false);
    }
  }

  return (
    <Card title="Triggers" icon={<Antenna size={15} />}>
      <p className="mb-4 text-[12px] text-zinc-500">
        Let the world start the work. These sources fire the same rules above; each still runs
        through the normal permission engine, and each is off until you turn it on.
      </p>
      <div className="space-y-3">
        {/* Calendar — the one trigger configured entirely here. */}
        <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <CalendarClock size={15} className="text-amber-300" />
              <span className="text-sm font-medium text-zinc-100">Calendar</span>
              <Badge value={cal?.enabled ? "on" : "off"} tone={cal?.enabled ? "green" : "slate"} />
              {cal?.has_url && (
                <>
                  <span className="text-[11px] text-zinc-500">URL saved</span>
                  {/* v1.439.0 (chat-first Wave 6): DELETE /triggers/calendar/url
                      had no door. Two presses, calm; the switch is left alone. */}
                  <span data-testid="calendar-url-remove">
                    <ConfirmButton
                      variant="calm"
                      onConfirm={removeCalendarUrl}
                      disabled={removingCal}
                      label="Remove"
                      confirmLabel="Remove the link?"
                      title="Forget the saved calendar link (press twice). Calendar events stop starting rules until you paste a new one."
                    />
                  </span>
                </>
              )}
            </div>
            <Toggle enabled={enabled} busy={busy} onChange={() => setEnabled((v) => !v)} />
          </div>
          <div className="mt-3 grid gap-3 sm:grid-cols-[1fr_auto]">
            <div>
              <label htmlFor={`${fid}-ical`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                iCal URL
              </label>
              <input
                id={`${fid}-ical`}
                type="url"
                value={icsUrl}
                onChange={(e) => setIcsUrl(e.target.value)}
                placeholder={
                  cal?.has_url
                    ? "•••••• saved. Paste a new URL to replace"
                    : "https://calendar.google.com/…/basic.ics"
                }
                className="field font-mono"
              />
            </div>
            <div>
              <label htmlFor={`${fid}-lead`} className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                Lead (min)
              </label>
              <input
                id={`${fid}-lead`}
                type="number"
                min={0}
                value={lead}
                onChange={(e) => setLead(e.target.value)}
                placeholder="15"
                className="field w-24 font-mono"
              />
            </div>
          </div>
          <div className="mt-1.5 text-[11px] text-zinc-600">
            Paste your calendar&apos;s secret iCal address (Google/Outlook/iCloud all provide one).
            Fires this many minutes before each event.
          </div>
          <div className="mt-3">
            <button type="button" onClick={saveCalendar} disabled={busy} className="btn-accent">
              {busy ? <LoaderInline label="Saving…" /> : "Save calendar trigger"}
            </button>
          </div>
          {ok && (
            <div className="mt-2">
              <SuccessNote>{ok}</SuccessNote>
            </div>
          )}
          {err && (
            <div className="mt-2">
              <ErrorNote>{err}</ErrorNote>
            </div>
          )}
        </div>

        {/* Email — configured as an inbound channel elsewhere. */}
        <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <Mail size={15} className="text-emerald-300" />
              <span className="text-sm font-medium text-zinc-100">Email</span>
              <Badge
                value={emailActive ? "active" : "not set up"}
                tone={emailActive ? "green" : "slate"}
              />
            </div>
            <Link
              href="/channels"
              className="inline-flex items-center gap-1 text-[12px] text-accent-soft underline-offset-2 hover:underline"
            >
              Notifications <ArrowRight size={12} />
            </Link>
          </div>
          {/* v1.314.0: the page is Notifications and a row is a destination
              (VOCABULARY.md) — "Channels" was the retired word. Route unchanged. */}
          <div className="mt-2 text-[11px] text-zinc-600">
            Email triggers fire when a message lands in an email destination that listens for
            incoming mail. Add one on the{" "}
            <Link href="/channels" className="text-accent-soft underline-offset-2 hover:underline">
              Notifications
            </Link>{" "}
            page, then add an <span className="text-zinc-400">Email arrives</span> rule above.
          </div>
        </div>

        {/* Slack — inbound Slack channel elsewhere. */}
        <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <Hash size={15} className="text-violet-300" />
              <span className="text-sm font-medium text-zinc-100">Slack</span>
              <Badge
                value={slackActive ? "active" : "not set up"}
                tone={slackActive ? "green" : "slate"}
              />
            </div>
            <Link
              href="/channels"
              className="inline-flex items-center gap-1 text-[12px] text-accent-soft underline-offset-2 hover:underline"
            >
              Notifications <ArrowRight size={12} />
            </Link>
          </div>
          <div className="mt-2 text-[11px] text-zinc-600">
            Slack triggers fire on incoming Slack messages. Set up a Slack destination that listens
            for incoming messages on the{" "}
            <Link href="/channels" className="text-accent-soft underline-offset-2 hover:underline">
              Notifications
            </Link>{" "}
            page, then add a <span className="text-zinc-400">Slack message</span> rule above.
          </div>
        </div>
      </div>
    </Card>
  );
}
