"use client";

/**
 * BUILD › CODE'S RIGHT COLUMN (v1.414.0): Changes, Usage, Files and Session —
 * the same icon tabs Chat › Code's coding sessions have (HarnessPanes,
 * v1.401.2: a 32 px icon, its word a tip shown only on a resting pointer or
 * keyboard focus, and that word is the tab's accessible name). The user:
 * "Within the build module under the </> code section, there should be the
 * icons for changes, remaining usage, files and sessions to right just as in
 * the native harness off to the right."
 *
 * The REAL coding tool writes files itself, so the changes come from git (the
 * folder since the session started) or, with no repository, from the tool's
 * own record of its file edits — the pane says which, with its limits, and
 * offers no Undo. Usage is cached numbers only (Iron-Proxy's snapshot and
 * what the tool itself last reported). Each pane is mounted only while it is
 * shown, so its reads run only then; a read repeats only while the session
 * works and the window is on screen (useVisibleInterval).
 */

import { memo, useCallback, useEffect, useId, useRef, useState } from "react";
import {
  AtSign,
  FileDiff,
  FolderOpen,
  Gauge,
  GitBranch,
  Hexagon,
  Loader2,
  Monitor,
  Network,
  Paperclip,
  Plus,
  RefreshCw,
  ShieldQuestion,
  SquareMenu,
  SquareTerminal,
  type LucideIcon,
} from "lucide-react";
import { get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import { ChangesReview } from "@/components/harness/ChangesReview";
import { BranchView } from "@/components/harness/HarnessBranch";
import { PaneTabBar } from "@/components/harness/PaneTabBar";
import type { SessionTerminalApi } from "@/components/harness/HarnessPanes";
import { BUILD_CODE_GIT, type SessionGit } from "@/lib/buildGit";
import { buildCodeCommentsKey } from "@/lib/codeComments";
import { ConfirmButton } from "@/components/ui";
import { FilesPanel } from "@/components/terminal/FilesPanel";
import { Row, Section } from "@/components/harness/HarnessSessionRail";
import { UsageRefresh } from "@/components/accounts/UsageRefresh";
import { ContextBreakdown } from "@/components/harness/ContextBreakdown";
import { decodeCodeContext, totalReading, type CodeContext } from "@/lib/contextBreakdown";
import { BackgroundWorkList, McpReloadButton, McpRowMenu } from "@/components/buildCode/SessionControls";
import { SwarmPane } from "@/components/buildCode/SwarmPane";
import { isThumbImage, localMediaSrc } from "@/lib/mediaLightbox";
import { baseName, openablePath } from "@/lib/sessionRail";
import {
  accountWords,
  jarvisToolsWords,
  modeLabel,
  toolLabel,
  usageWords,
  type CodeEvent,
  type CodeSession,
  type CodingTool,
} from "@/lib/buildApp";
import {
  agoWords,
  branchLine,
  changesCountWords,
  contextNotKnownWords,
  decodeCodeChanges,
  decodeCodeOverview,
  decodeCodeUsage,
  lastCodeAttachment,
  noWindowsWords,
  REVERT_LABEL,
  REVERT_WAITS,
  revertBody,
  revertConfirmWords,
  SCOPE_WORDS,
  changesQuery,
  whereLine,
  windowLine,
  type ChangesScope,
  type CodeChange,
  type CodeChanges,
  type CodeMcp,
  type CodeOverview,
  type CodeUsage,
  type UsageWindow,
} from "@/lib/codePanes";

export type CodePaneTab = "changes" | "usage" | "files" | "session" | "terminal" | "swarm";

export const CODE_PANE_TABS: readonly { value: Exclude<CodePaneTab, "swarm">; label: string; icon: LucideIcon }[] = [
  { value: "changes", label: "Changes", icon: FileDiff },
  { value: "usage", label: "Usage", icon: Gauge },
  { value: "files", label: "Files", icon: FolderOpen },
  { value: "session", label: "Session", icon: SquareMenu },
  { value: "terminal", label: "Terminal", icon: SquareTerminal },
];

const SWARM_TAB: { value: "swarm"; label: string; icon: LucideIcon } = {
  value: "swarm",
  label: "Swarm",
  icon: Hexagon,
};

const CODE_TERM_KEY = "ij.code.term.";

function readCodeTerminal(sessionId: string): string | null {
  try {
    return window.localStorage.getItem(CODE_TERM_KEY + sessionId) || null;
  } catch {
    return null;
  }
}

function writeCodeTerminal(sessionId: string, termId: string): void {
  try {
    window.localStorage.setItem(CODE_TERM_KEY + sessionId, termId);
  } catch {
    /* lasts this visit */
  }
}

function CodeSessionTerminal({
  session,
  api,
  visible,
}: {
  session: CodeSession;
  api?: SessionTerminalApi;
  visible: boolean;
}) {
  const [termId, setTermId] = useState<string | null>(() => readCodeTerminal(session.id));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [closing, setClosing] = useState(false);
  const openingRef = useRef(false);
  const openGenRef = useRef(0);
  const mountedRef = useRef(true);
  const info = termId && api ? api.find(termId) : null;

  const prevSessionIdRef = useRef(session.id);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      openGenRef.current += 1;
    };
  }, []);

  useEffect(() => {
    if (prevSessionIdRef.current === session.id) return;
    prevSessionIdRef.current = session.id;
    openGenRef.current += 1;
    openingRef.current = false;
    setTermId(readCodeTerminal(session.id));
    setBusy(false);
    setError(null);
    setClosing(false);
  }, [session.id]);

  async function open() {
    if (!api || !session.folder || openingRef.current) return;
    const startSessionId = session.id;
    const gen = ++openGenRef.current;
    openingRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const made = await api.open(session.folder);
      if (made) {
        writeCodeTerminal(startSessionId, made.id);
        if (mountedRef.current && gen === openGenRef.current) {
          setTermId(made.id);
        }
      }
    } catch (e) {
      if (mountedRef.current && gen === openGenRef.current) {
        setError(errText(e));
      }
    } finally {
      if (gen === openGenRef.current) {
        openingRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  if (!api) {
    return (
      <div data-testid="code-pane-terminal-empty" className="space-y-2">
        <p className="text-[13px] text-zinc-400">
          Open this session in Build to run a terminal beside it.
        </p>
      </div>
    );
  }
  if (!info) {
    return (
      <div data-testid="code-pane-terminal-empty" className="space-y-2">
        <p className="text-[13px] text-zinc-400">
          {session.noFolder && !session.folder
            ? "This session's folder is made with your first message; a terminal can open there after that."
            : `A terminal in ${session.noFolder ? "this session's own folder" : baseName(session.folder)}, beside the session. It is a normal Build terminal: it shows in Build too.`}
        </p>
        <button
          type="button"
          data-testid="code-pane-terminal-open"
          onClick={() => void open()}
          disabled={busy || !session.folder}
          className="inline-flex h-8 items-center gap-1.5 rounded-lg px-2.5 text-[13px] text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:opacity-50"
        >
          {busy ? <Loader2 size={14} className="animate-spin" /> : <Plus size={14} />}
          Open a terminal here
        </button>
        {error ? (
          <p role="alert" className="text-[12px] text-tone-danger">
            {error}
          </p>
        ) : null}
      </div>
    );
  }
  return (
    <div data-testid="code-pane-terminal" className="flex h-full min-h-[320px] flex-col gap-2">
      {closing ? (
        <div data-testid="code-pane-terminal-close" className="flex flex-wrap items-center gap-2 px-1 text-[13px] text-zinc-300">
          <span className="min-w-0 flex-1 break-all">Close this terminal? It ends the live shell in {info.cwd}.</span>
          <ConfirmButton
            onConfirm={() => {
              setClosing(false);
              api.close(info.id);
            }}
            label="Close terminal"
            confirmLabel="Confirm close"
            title="End this shell session"
          />
          <button
            type="button"
            onClick={() => setClosing(false)}
            className="rounded-md px-2 py-1 text-[12px] text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
          >
            Cancel
          </button>
        </div>
      ) : null}
      <div className="min-h-0 flex-1">{api.render(info, { parked: !visible, onClose: () => setClosing(true) })}</div>
    </div>
  );
}

const TAB_KEY = "ij.code.pane";
/** How often a pane reads again while the session works. */
export const CODE_PANES_POLL_MS = 5_000;

const QUIET = "text-[12px] text-zinc-500";
const PRESS =
  "shrink-0 rounded-md px-1.5 py-0.5 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-50";

function readTab(hasSwarm: boolean): CodePaneTab {
  try {
    const v = window.localStorage.getItem(TAB_KEY);
    if (v === "swarm") return hasSwarm ? "swarm" : "changes";
    return CODE_PANE_TABS.some((t) => t.value === v) ? (v as CodePaneTab) : "changes";
  } catch {
    return "changes";
  }
}

function errText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/** Slow fallback interval for `/changes` when event-driven tool-completion
 *  refreshes (`changesTick`) are active, avoiding heavy 5s git-diff polls
 *  while the model is only streaming text. */
export const CODE_CHANGES_FALLBACK_POLL_MS = 30_000;

/** One read of `/build/app/sessions/{id}/{part}`, again on `refresh` and every
 *  few seconds while `running` (only while the window is on screen). */
function usePaneRead<T>(
  sessionId: string,
  part: "changes" | "usage" | "overview" | "context",
  decode: (raw: unknown) => T | null,
  refresh: number,
  running: boolean,
  /** v1.420.0: the read's query (the Changes scope), "" for none. */
  query = "",
  /** v1.545.0: whose facts these are (the session's coding tool, for the
   *  panes that say what a TOOL reported). When it changes, what was read for
   *  the old one is dropped at once (never drawn under the new one's name)
   *  and the pane is read again. "" = the facts are no tool's own. */
  owner = "",
  pollMs: number = CODE_PANES_POLL_MS,
): { data: T | null; error: string | null; again: () => void } {
  const daemonEpoch = useDaemonEpoch();
  const url = `/build/app/sessions/${encodeURIComponent(sessionId)}/${part}${query}`;
  const readKey = `${url}\0${owner}`;
  const [got, setGot] = useState<{ key: string; data: T | null; error: string | null }>({ key: readKey, data: null, error: null });
  // (Read for another session, query, or owner: not this one's. Decided while
  // drawing, so not one frame shows a prior session's or tool's numbers.)
  const data = got.key === readKey ? got.data : null;
  const error = got.key === readKey ? got.error : null;
  const seq = useRef(0);
  // v1.414.0 review: the read still out. A TIMED read waits for it (a slow git
  // read of a big repository must not pile reads up on the daemon); a press
  // or a reply's end reads again at once (the newest answer wins).
  const inFlight = useRef(0);
  const decodeRef = useRef(decode);
  decodeRef.current = decode;
  const again = useCallback(() => {
    const n = ++seq.current;
    inFlight.current = n;
    get(url)
      .then((raw) => {
        if (n !== seq.current) return;
        setGot({ key: readKey, data: decodeRef.current(raw), error: null });
      })
      .catch((e) => {
        // (What was read before stays beside the error, as it always did —
        // unless it was another session's, query's, or owner's.)
        if (n === seq.current) setGot((cur) => ({ key: readKey, data: cur.key === readKey ? cur.data : null, error: errText(e) }));
      })
      .finally(() => {
        if (inFlight.current === n) inFlight.current = 0;
      });
    // (`readKey` encodes sessionId, part, query, and owner.)
  }, [url, readKey]);
  useEffect(() => {
    again();
  }, [again, refresh, daemonEpoch]);
  const tick = useCallback(() => {
    if (inFlight.current === 0) again();
  }, [again]);
  useVisibleInterval(tick, pollMs, running && pollMs > 0);
  return { data, error, again };
}

/** v1.472.0: how many times the panes drew (pinned: a streamed word does
 *  not draw them again). */
export const codePanesDraws = { count: 0 };

export const CodePanes = memo(function CodePanes({
  session,
  tools,
  events,
  running,
  changesTick,
  onSend,
  comments = false,
  severalTools = false,
  onArchived,
  terminal,
  active = true,
  hasSwarm = false,
  swarmOpenSeq = 0,
  swarmExpanded,
  onSwarmExpandedChange,
}: {
  /** 22-b: the Branch view's Discard archived the session. */
  onArchived?: () => void;
  session: CodeSession;
  tools: readonly CodingTool[];
  /** The conversation's events (the last attachment is read from them). */
  events: readonly CodeEvent[];
  /** A reply is running. */
  running: boolean;
  /** Event-driven refresh counter incremented when a file-changing or command
   *  tool completes. When supplied, `/changes` refreshes on tool completion
   *  (plus a gentle 30s fallback) instead of hammering git diff every 5s. */
  changesTick?: number;
  /** v1.415.0: send a message as the user would (Claude Code's own
   *  `/compact`, from the Context drop-down). */
  onSend?: (text: string) => void;
  /** v1.544.0: this Iron Jarvis takes comments on changed code with a
   *  message: the Changes view offers "Comment" on each block. */
  comments?: boolean;
  /** v1.545.0: this session has EVER switched its coding tool (the view's
   *  `switched_tools`). The page says so: the events handed here are not the
   *  conversation (at most its last attachment's). */
  severalTools?: boolean;
  /** Phase 3 (v1.791.0): embedded Build terminal host API (from terminals/page). */
  terminal?: SessionTerminalApi;
  /** False when Build › Code is parked hidden behind Terminal view. */
  active?: boolean;
  /** v1.799.0: show the contextual Swarm tab ONLY when true. */
  hasSwarm?: boolean;
  /** Bumped by the session header's Swarm pill to open the Swarm tab in 1 click. */
  swarmOpenSeq?: number;
  /** Optional controlled Expand/Dock state for the Swarm view. */
  swarmExpanded?: boolean;
  onSwarmExpandedChange?: (next: boolean) => void;
}) {
  codePanesDraws.count += 1;
  const [tab, setTab] = useState<CodePaneTab>("changes");
  const [terminalOpened, setTerminalOpened] = useState(false);
  const [changesCount, setChangesCount] = useState(0);
  const baseId = useId();
  useEffect(() => {
    const initial = readTab(hasSwarm);
    setTab(initial);
    if (initial === "terminal") setTerminalOpened(true);
    // Run once on mount to restore persisted tab without clobbering user picks.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const lastSwarmOpenSeq = useRef(swarmOpenSeq);
  useEffect(() => {
    if (swarmOpenSeq > lastSwarmOpenSeq.current && hasSwarm) {
      setTab("swarm");
    }
    lastSwarmOpenSeq.current = swarmOpenSeq;
  }, [swarmOpenSeq, hasSwarm]);
  // A reply that ended may have changed files: read again on its end.
  const [refresh, setRefresh] = useState(0);
  const wasRunning = useRef(running);
  useEffect(() => {
    if (wasRunning.current && !running) setRefresh((n) => n + 1);
    wasRunning.current = running;
  }, [running]);
  const choose = useCallback((t: CodePaneTab) => {
    setTab(t);
    if (t === "terminal") setTerminalOpened(true);
    try {
      window.localStorage.setItem(TAB_KEY, t);
    } catch {
      /* the choice lasts this visit */
    }
  }, []);
  const effectiveTab: CodePaneTab = tab === "swarm" && !hasSwarm ? "changes" : tab;
  const toolName = toolLabel(session.tool, tools);
  // v1.545.0: a session that switched coding tools — the files its tools'
  // own edit steps changed are counted across ALL of them, so the count is
  // never said as the current tool's alone.
  const editedBy = severalTools ? SEVERAL_TOOLS : toolName;
  const liveTermId = readCodeTerminal(session.id);
  const hasLiveTerminal = Boolean(liveTermId && terminal?.find(liveTermId));
  const baseTabItems = CODE_PANE_TABS.map((t) => ({
    ...t,
    badge: t.value === "changes" ? changesCount : 0,
    liveDot: t.value === "terminal" && hasLiveTerminal,
  }));
  const tabItems = hasSwarm
    ? [...baseTabItems, { ...SWARM_TAB, badge: 0, liveDot: false }]
    : baseTabItems;

  return (
    <div data-testid="code-panes" className="flex h-full min-h-0 flex-col gap-2">
      <PaneTabBar
        tabs={tabItems}
        active={effectiveTab}
        baseId={baseId}
        prefix="code-pane"
        layoutPrefix="code-panes"
        onSelect={choose}
      />
      <div
        id={`${baseId}-panel`}
        role="tabpanel"
        aria-labelledby={`${baseId}-tab-${effectiveTab}`}
        className="relative min-h-0 flex-1 overflow-y-auto px-1"
      >
        {effectiveTab === "changes" ? (
          <ChangesPane
            sessionId={session.id}
            toolName={editedBy}
            refresh={refresh}
            changesTick={changesTick}
            running={running && active}
            comments={comments}
            git={session.git ?? null}
            onArchived={onArchived}
            onCountChange={setChangesCount}
          />
        ) : null}
        {effectiveTab === "usage" ? (
          <UsagePane session={session} toolName={toolName} refresh={refresh} running={running && active} />
        ) : null}
        {effectiveTab === "files" ? (
          <FilesPanel
            variant="calm"
            folder={session.folder || null}
            onOpenTerminal={terminal ? () => choose("terminal") : undefined}
            noFolderText={
              session.noFolder
                ? "This session's folder is made with your first message, so it has no files yet."
                : "This session has no folder."
            }
          />
        ) : null}
        {effectiveTab === "session" ? (
          <SessionPaneTab
            session={session}
            tools={tools}
            toolName={toolName}
            editedBy={editedBy}
            events={events}
            refresh={refresh}
            changesTick={changesTick}
            running={running && active}
            onOpenChanges={() => choose("changes")}
            onSend={onSend}
          />
        ) : null}
        {hasSwarm && effectiveTab === "swarm" ? (
          <SwarmPane
            sessionId={session.id}
            visible={active}
            expanded={swarmExpanded}
            onExpandedChange={onSwarmExpandedChange}
          />
        ) : null}
        {/* Phase 3 (v1.791.0): embedded Terminal stays mounted once opened and
            parks via visibility: hidden when inactive (matching HarnessPanes). */}
        {terminalOpened ? (
          <div
            data-testid="code-pane-terminal-layer"
            className={effectiveTab === "terminal" ? "h-full" : "pointer-events-none absolute inset-0"}
            style={{ visibility: effectiveTab === "terminal" ? "visible" : "hidden" }}
            aria-hidden={effectiveTab === "terminal" ? undefined : true}
          >
            <CodeSessionTerminal session={session} api={terminal} visible={active && effectiveTab === "terminal"} />
          </div>
        ) : null}
      </div>
    </div>
  );
});

// ── Changes ─────────────────────────────────────────────────────────────────

/** v1.545.0: who the tools' own edit steps belong to once a session has
 *  switched coding tools (the count is across every tool it used). */
export const SEVERAL_TOOLS = "this session's coding tools";

/** "Claude Code's" / "this session's coding tools'". */
export function possessive(name: string): string {
  return /s$/i.test(name) ? `${name}'` : `${name}'s`;
}

function ChangesPane({
  sessionId,
  toolName,
  refresh,
  changesTick,
  running,
  comments,
  git = null,
  onArchived,
  onCountChange,
}: {
  sessionId: string;
  toolName: string;
  refresh: number;
  changesTick?: number;
  running: boolean;
  comments: boolean;
  /** 22-b: the session works on its own branch (Chat › Code's Branch view,
   *  on Build › Code's routes). */
  git?: SessionGit | null;
  onArchived?: () => void;
  onCountChange?: (n: number) => void;
}) {
  // v1.420.0 (C4.12): "This message" beside "Whole session" (the whole
  // session stays the default — what the pane always listed).
  const [scope, setScope] = useState<ChangesScope>("session");
  // 22-b: a session on its own branch also has the BRANCH: its commits, its
  // pull request, Push, Merge and Discard (the view Chat › Code has).
  const [branchView, setBranchView] = useState(false);
  // Review 7 of 25-c: offered once its copy of the folder was removed too, as
  // Chat › Code does: that view says so and keeps its merge's result and Undo.
  const hasBranch = !!git;
  const { data, error, again } = usePaneRead<CodeChanges>(
    sessionId,
    "changes",
    decodeCodeChanges,
    refresh + (changesTick ?? 0),
    running,
    changesQuery(scope),
    "",
    changesTick !== undefined ? CODE_CHANGES_FALLBACK_POLL_MS : CODE_PANES_POLL_MS,
  );
  const onCountRef = useRef(onCountChange);
  onCountRef.current = onCountChange;
  useEffect(() => {
    if (data) onCountRef.current?.(data.changes.length);
  }, [data]);
  const [revertNote, setRevertNote] = useState<{ ok: boolean; text: string } | null>(null);
  const revertBusyRef = useRef(false);
  const revertGenRef = useRef(0);
  const mountedRef = useRef(true);
  const changeKey = `${scope}\0${sessionId}`;
  const prevKeyRef = useRef(changeKey);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      revertGenRef.current += 1;
    };
  }, []);
  useEffect(() => {
    if (prevKeyRef.current === changeKey) return;
    prevKeyRef.current = changeKey;
    revertGenRef.current += 1;
    revertBusyRef.current = false;
    setRevertNote(null);
  }, [changeKey]);
  async function revert(c: CodeChange) {
    if (!data || revertBusyRef.current) return;
    const startSessionId = sessionId;
    const gen = ++revertGenRef.current;
    revertBusyRef.current = true;
    try {
      const res = (await post(
        `/build/app/sessions/${encodeURIComponent(startSessionId)}/changes/revert`,
        revertBody(c, data),
      )) as { words?: unknown } | null;
      if (!mountedRef.current || gen !== revertGenRef.current) return;
      const words = res && typeof res.words === "string" ? res.words : "";
      setRevertNote({ ok: true, text: words || `${c.name || c.rel || c.path} was put back.` });
      again();
    } catch (e) {
      if (!mountedRef.current || gen !== revertGenRef.current) return;
      setRevertNote({ ok: false, text: errText(e) });
      again();
    } finally {
      if (gen === revertGenRef.current) revertBusyRef.current = false;
    }
  }
  return (
    <div data-testid="code-pane-changes" className="space-y-2 pb-4">
      <div role="group" aria-label="Which changes" className="flex flex-wrap items-center gap-1" data-testid="code-changes-scope">
        {(["session", "turn"] as const).map((s) => (
          <button
            key={s}
            type="button"
            data-testid={`code-changes-scope-${s}`}
            aria-pressed={!branchView && scope === s}
            onClick={() => {
              setBranchView(false);
              setScope(s);
            }}
            className={`h-7 rounded-md px-2 text-[12px] transition-colors ${
              !branchView && scope === s ? "bg-white/[0.08] text-zinc-100" : "text-zinc-500 hover:bg-white/[0.04] hover:text-zinc-200"
            }`}
          >
            {SCOPE_WORDS[s]}
          </button>
        ))}
        {hasBranch ? (
          <button
            type="button"
            data-testid="code-changes-scope-branch"
            aria-pressed={branchView}
            onClick={() => setBranchView(true)}
            className={`h-7 rounded-md px-2 text-[12px] transition-colors ${
              branchView ? "bg-white/[0.08] text-zinc-100" : "text-zinc-500 hover:bg-white/[0.04] hover:text-zinc-200"
            }`}
          >
            {BRANCH_SCOPE_WORDS}
          </button>
        ) : null}
      </div>
      {branchView && git ? (
        <BranchView
          sessionId={sessionId}
          git={git}
          refreshKey={refresh}
          root={BUILD_CODE_GIT}
          watchCi={false}
          comments={comments}
          // The same key the message box reads, as the scopes above use.
          commentsKey={buildCodeCommentsKey(sessionId)}
          onArchived={onArchived}
        />
      ) : null}
      {branchView && git ? null : (
      <>
      <div className="flex items-start gap-2">
        <p data-testid="code-changes-source" className="min-w-0 flex-1 text-[12px] text-zinc-500">
          {data ? data.words : "What this session changed on disk."}
        </p>
        <button
          type="button"
          aria-label="Read the changes again"
          title="Read the changes again"
          onClick={again}
          className="grid h-7 w-7 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
        >
          <RefreshCw size={13} />
        </button>
      </div>
      {error ? (
        <p role="alert" data-testid="code-changes-error" className="text-[12px] text-tone-danger">
          The changes could not be read: {error}
        </p>
      ) : !data ? (
        <p className="flex items-center gap-1.5 text-[12px] text-zinc-500">
          <Loader2 size={12} className="animate-spin" aria-hidden /> Reading the changes…
        </p>
      ) : data.source === "none" ? null : data.changes.length === 0 ? (
        <p data-testid="code-changes-none" className="text-[13px] text-zinc-400">
          No files changed yet.
        </p>
      ) : (
        <>
          {data.source === "git" && data.byTool > 0 ? (
            <p data-testid="code-changes-by-tool" className={QUIET} title={byToolTitle(data)}>
              {data.byTool} of these {data.byTool === 1 ? "was" : "were"} edited by {possessive(toolName)} own file
              tools.
            </p>
          ) : null}
          {/* The v1.405.0 review: every diff inline, Reviewed marks, Open in
              VS Code / Cursor — and no Undo (Iron Jarvis did not write these). */}
          <ChangesReview
            changes={data.changes}
            sessionId={buildCodeCommentsKey(sessionId)}
            more={data.more}
            // v1.544.0: Comment on a block; the comment waits above the
            // message box (the same key the box reads) and rides the next
            // message. Each scope has its own diff of a file.
            comments={comments}
            commentView={scope}
          />
          {data.noUndo ? (
            <p data-testid="code-changes-no-undo" className={QUIET}>
              {data.noUndo}
            </p>
          ) : null}
          {data.canRevert ? (
            running ? (
              <p data-testid="code-changes-revert-waits" className={QUIET}>
                {REVERT_WAITS}
              </p>
            ) : (
              <ul data-testid="code-changes-revert" aria-label="Put a file back" className="space-y-1">
                {data.changes.map((c, i) => (
                  // v1.420.0 review: keyed by the SCOPE too — a press armed
                  // under one scope must never confirm under the other (the
                  // same file goes back to a different base there).
                  <li
                    key={`${data.scope}:${data.turn}:${c.path}`}
                    className="flex min-w-0 items-center gap-2 text-[12px] text-zinc-400"
                  >
                    <span className="min-w-0 flex-1 truncate" title={c.rel || c.path}>
                      {c.rel || c.name || c.path}
                    </span>
                    <span data-testid={`code-revert-${i}`}>
                      <ConfirmButton
                        label={REVERT_LABEL}
                        confirmLabel={revertConfirmWords(c.name || c.rel || c.path)}
                        title={`Put ${c.name || c.rel || c.path} back; every other file stays`}
                        onConfirm={() => revert(c)}
                      />
                    </span>
                  </li>
                ))}
              </ul>
            )
          ) : null}
        </>
      )}
      {revertNote ? (
        <p
          role={revertNote.ok ? "status" : "alert"}
          data-testid="code-changes-revert-note"
          className={revertNote.ok ? QUIET : "text-[12px] text-tone-danger"}
        >
          {revertNote.text}
        </p>
      ) : null}
      </>
      )}
    </div>
  );
}

/** 22-b: the Changes tab's third choice on a session with its own branch. */
export const BRANCH_SCOPE_WORDS = "Branch";

function byToolTitle(c: CodeChanges): string {
  return c.changes
    .filter((x) => x.byTool)
    .map((x) => x.rel || x.path)
    .join("\n");
}

// ── Usage ───────────────────────────────────────────────────────────────────

function WindowRows({ windows, testid }: { windows: readonly UsageWindow[]; testid: string }) {
  return (
    <ul data-testid={testid} className="space-y-2">
      {windows.map((w, i) => {
        const warn = w.percent >= 80;
        return (
          <li key={`${w.label}-${i}`} data-testid="code-usage-window" className="space-y-1">
            <div className="flex items-baseline justify-between gap-2 text-[13px]">
              <span className="text-zinc-200">{w.label}</span>
              <span className={warn ? "text-tone-warn" : "text-zinc-400"}>{100 - w.percent}% left</span>
            </div>
            <div className="h-1 overflow-hidden rounded-full bg-white/[0.08]" aria-hidden>
              <div
                className={`h-full rounded-full ${warn ? "bg-tone-warn" : "bg-zinc-400"}`}
                style={{ width: `${w.percent}%` }}
              />
            </div>
            <p className={QUIET}>{windowLine(w)}</p>
          </li>
        );
      })}
    </ul>
  );
}

function UsagePane({
  session,
  toolName,
  refresh,
  running,
}: {
  session: CodeSession;
  toolName: string;
  refresh: number;
  running: boolean;
}) {
  // (v1.545.0: the tool's own usage: read again when the session's tool changes.)
  const { data, error, again } = usePaneRead<CodeUsage>(
    session.id, "usage", decodeCodeUsage, refresh, running, "", session.tool,
  );
  if (error) {
    return (
      <p role="alert" data-testid="code-usage-error" className="text-[12px] text-tone-danger">
        The usage could not be read: {error}
      </p>
    );
  }
  if (!data) {
    return (
      <p className="flex items-center gap-1.5 text-[12px] text-zinc-500">
        <Loader2 size={12} className="animate-spin" aria-hidden /> Reading…
      </p>
    );
  }
  const acc = data.account;
  const t = data.totals;
  return (
    <div data-testid="code-pane-usage" className="space-y-5 pb-4">
      <Section id="usage-account" title="Remaining usage">
        <p data-testid="code-usage-who" className="text-[13px] text-zinc-300">
          {toolName} · {acc ? acc.name : accountWords(session)}
          {acc?.planLabel ? <span className="text-zinc-500"> · {acc.planLabel}</span> : null}
          {!acc && data.seen?.plan ? <span className="text-zinc-500"> · {data.seen.plan}</span> : null}
        </p>
        {/* v1.439.0: read this account's usage from its own CLI now (no
            model call); the tab reads the fresh number after. */}
        {acc && acc.canRefresh ? (
          <UsageRefresh
            accountId={acc.id}
            accountName={acc.name}
            readAt={acc.usageReadAt || null}
            onRead={() => again()}
          />
        ) : null}
        {acc && acc.windows.length ? (
          <>
            {/* v1.414.0 review: with its age — Iron-Proxy sees a number only
                when the account makes a call, which can be hours ago. */}
            <p data-testid="code-usage-proxy-when" className={QUIET}>
              From the account manager&apos;s last look at this account{acc.at && agoWords(acc.at) ? `, ${agoWords(acc.at)}` : ""}.
            </p>
            <WindowRows windows={acc.windows} testid="code-usage-proxy" />
          </>
        ) : null}
        {data.seen ? (
          <>
            <p data-testid="code-usage-seen-when" className={QUIET}>
              As {toolName} reported it{data.seen.at ? `, ${agoWords(data.seen.at)}` : ""}.
            </p>
            <WindowRows windows={data.seen.windows} testid="code-usage-seen" />
          </>
        ) : null}
        {!data.seen && !(acc && acc.windows.length) ? (
          <p data-testid="code-usage-not-known" className="text-[13px] text-zinc-400">
            {noWindowsWords(session.tool, toolName)}
          </p>
        ) : null}
      </Section>
      <Section id="usage-session" title="This session">
        {t.replies === 0 ? (
          <p data-testid="code-usage-totals" className={QUIET}>
            Nothing used yet.
          </p>
        ) : (
          <p data-testid="code-usage-totals" className="text-[13px] text-zinc-300">
            {t.replies} repl{t.replies === 1 ? "y" : "ies"} · {usageWords(t)}
          </p>
        )}
        {t.listPrice && t.costUsd ? (
          <p className={QUIET}>A plan&apos;s use is shown at list price: it is what it would cost, not what you paid.</p>
        ) : null}
      </Section>
    </div>
  );
}

// ── Session ─────────────────────────────────────────────────────────────────

function SessionPaneTab({
  session,
  tools,
  toolName,
  editedBy,
  events,
  refresh,
  changesTick,
  running,
  onOpenChanges,
  onSend,
}: {
  session: CodeSession;
  tools: readonly CodingTool[];
  toolName: string;
  /** v1.545.0: whose the tools' own edits are said to be (every tool's, once
   *  the session has switched). */
  editedBy: string;
  events: readonly CodeEvent[];
  refresh: number;
  changesTick?: number;
  running: boolean;
  onOpenChanges: () => void;
  onSend?: (text: string) => void;
}) {
  // v1.545.0: what a TOOL reported (what runs under it, its extensions, its
  // usage, its context) is the session's tool's: read again when it changes.
  const over = usePaneRead<CodeOverview>(session.id, "overview", decodeCodeOverview, refresh, running, "", session.tool);
  const changes = usePaneRead<CodeChanges>(
    session.id,
    "changes",
    decodeCodeChanges,
    refresh + (changesTick ?? 0),
    running,
    "",
    "",
    changesTick !== undefined ? CODE_CHANGES_FALLBACK_POLL_MS : CODE_PANES_POLL_MS,
  );
  const usage = usePaneRead<CodeUsage>(session.id, "usage", decodeCodeUsage, refresh, false, "", session.tool);
  // v1.415.0: the tool's own breakdown (read again when a reply ends).
  const cctx = usePaneRead<CodeContext>(session.id, "context", decodeCodeContext, refresh, false, "", session.tool);
  const [opening, setOpening] = useState<string | null>(null);
  const [openError, setOpenError] = useState<string | null>(null);
  const openPathBusyRef = useRef(false);
  const openPathGenRef = useRef(0);
  const mountedRef = useRef(true);
  const prevSessionIdRef = useRef(session.id);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      openPathGenRef.current += 1;
    };
  }, []);
  useEffect(() => {
    if (prevSessionIdRef.current === session.id) return;
    prevSessionIdRef.current = session.id;
    openPathGenRef.current += 1;
    openPathBusyRef.current = false;
    setOpening(null);
    setOpenError(null);
  }, [session.id]);
  const tool = tools.find((x) => x.id === session.tool) ?? null;
  const o = over.data;

  async function openPath(path: string) {
    if (openPathBusyRef.current) return;
    const gen = ++openPathGenRef.current;
    openPathBusyRef.current = true;
    setOpening(path);
    setOpenError(null);
    try {
      await post("/documents/open", { path });
    } catch (e) {
      if (mountedRef.current && gen === openPathGenRef.current) setOpenError(errText(e));
    } finally {
      if (gen === openPathGenRef.current) {
        openPathBusyRef.current = false;
        if (mountedRef.current) setOpening(null);
      }
    }
  }

  const mode = tool?.modes.find((m) => m.id === session.mode);
  const acc = usage.data?.account ?? null;
  const peak = [...(acc?.windows ?? []), ...(usage.data?.seen?.windows ?? [])].sort((a, b) => b.percent - a.percent)[0];
  const ctx = o?.context ?? null;
  const last = lastCodeAttachment(events);

  return (
    <div data-testid="code-pane-session" className="space-y-5 pb-4">
      <Section id="where" title="Where it works">
        <Row icon={<Monitor size={14} aria-hidden />}>This computer</Row>
        <Row icon={<FolderOpen size={14} aria-hidden />} title={session.folder || undefined}>
          {session.folder ? (
            <span className="flex min-w-0 items-start gap-2">
              <span data-testid="code-session-folder" className="min-w-0 flex-1 break-words">
                {session.noFolder ? "Its own folder" : baseName(session.folder)}
              </span>
              <button
                type="button"
                data-testid="code-session-open-folder"
                disabled={opening === session.folder || !o?.folderExists}
                onClick={() => void openPath(session.folder)}
                className={PRESS}
              >
                Open
              </button>
            </span>
          ) : (
            <span data-testid="code-session-folder">Its own folder is made with your first message.</span>
          )}
        </Row>
        {o && session.folder ? (
          <Row icon={<GitBranch size={14} aria-hidden />}>
            <span data-testid="code-session-branch">{branchLine(o)}</span>
          </Row>
        ) : null}
        {o?.rules.length ? (
          <p data-testid="code-session-rules" className={QUIET}>
            Instruction files here: {o.rules.join(", ")}
          </p>
        ) : null}
        {/* v1.448.0 (Wave A, A3): where the model answers, like a chat
            receipt's "· cloud" / "· local". Drawn only when the daemon knows. */}
        {whereLine(o) ? (
          <Row icon={<Network size={14} aria-hidden />}>
            <span data-testid="code-session-where" data-on-this-network={String(o?.where.onThisNetwork)}>
              {whereLine(o)}
            </span>
          </Row>
        ) : null}
        {/* 29-e (R5.22): what the tool itself reported about its own
            protection (never guessed), and why the sealed room is not
            offered for it yet. Drawn only when the daemon says. */}
        {o?.protection ? (
          <Row icon={<ShieldQuestion size={14} aria-hidden />} title={o.protection.source || undefined}>
            <span className="block min-w-0 space-y-1">
              <span data-testid="code-session-protection" data-known={String(o.protection.known)} className="block break-words">
                {o.protection.line}
              </span>
              {o.protection.sealedRoom ? (
                <span data-testid="code-session-room" className={`block break-words ${QUIET}`}>
                  {o.protection.sealedRoom}
                </span>
              ) : null}
            </span>
          </Row>
        ) : null}
      </Section>

      <Section id="answers" title="What answers">
        <Row>
          <span data-testid="code-session-model">
            {toolName} · {session.model || "its default model"}
            {session.effort ? <span className="text-zinc-500"> · effort {session.effort}</span> : null}
          </span>
        </Row>
        <p data-testid="code-session-account" className={QUIET}>
          Account {acc ? acc.name : accountWords(session, tools)}
          {acc?.planLabel ? ` · ${acc.planLabel}` : ""}
          {peak ? ` · ${peak.percent}% of its ${peak.label} used` : ""}
        </p>
        <p data-testid="code-session-mode" className={QUIET} title={mode?.about || undefined}>
          {modeLabel(session.mode, tool)}
          {mode?.about ? ` — ${mode.about}` : ""}
        </p>
        {session.jarvisTools ? (
          <p data-testid="code-session-jarvis-tools" className={QUIET}>
            {jarvisToolsWords(session.jarvisTools)}
          </p>
        ) : null}
      </Section>

      {o?.mcp ? (
        <ToolMcpSection mcp={o.mcp} toolName={toolName} sessionId={session.id} tool={session.tool} onChanged={over.again} />
      ) : null}

      <CodeContextSection
        cctx={cctx.data}
        seen={ctx}
        toolName={toolName}
        tool={session.tool}
        running={running}
        onSend={onSend}
      />

      <Section id="attachment" title="Last attachment">
        {last ? (
          <>
            <div data-testid="code-session-attachment" className="flex flex-wrap gap-2">
              {last.files.map((p, i) => {
                const name = baseName(p);
                const openable = openablePath(p);
                return isThumbImage(name) ? (
                  <button
                    key={`${p}-${i}`}
                    type="button"
                    title={openable ? `Open ${name}` : name}
                    disabled={!openable || opening === p}
                    onClick={() => openable && void openPath(openable)}
                    className="rounded-lg focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-default"
                  >
                    {/* eslint-disable-next-line @next/next/no-img-element */}
                    <img src={localMediaSrc(p)} alt={name} className="h-24 max-w-full rounded-lg object-cover" />
                  </button>
                ) : (
                  <span
                    key={`${p}-${i}`}
                    title={p}
                    className="flex min-w-0 max-w-full items-center gap-1.5 rounded-lg bg-white/[0.06] py-1 pl-2 pr-1 text-[12px] text-zinc-300"
                  >
                    {p.startsWith("@") ? <AtSign size={12} aria-hidden /> : <Paperclip size={12} aria-hidden className="shrink-0" />}
                    <span className="truncate">{name}</span>
                    {openable ? (
                      <button type="button" disabled={opening === p} onClick={() => void openPath(openable)} className={PRESS}>
                        Open
                      </button>
                    ) : null}
                  </span>
                );
              })}
            </div>
            <p className={QUIET}>
              {[agoWords(last.at) && `Sent ${agoWords(last.at)}`, last.words ? `with “${last.words}”` : "with no words"]
                .filter(Boolean)
                .join(" ")}
            </p>
          </>
        ) : (
          <p data-testid="code-session-attachment-none" className={QUIET}>
            Nothing attached yet. Pictures and files you send show here.
          </p>
        )}
      </Section>
      {openError ? (
        <p role="alert" className="text-[12px] text-tone-danger">
          {openError}
        </p>
      ) : null}

      <Section id="changes" title="Changes">
        <div className="flex items-center gap-2">
          <p data-testid="code-session-changes-count" className="min-w-0 flex-1 text-[13px] text-zinc-300">
            {changes.error ? "The changes could not be read." : changesCountWords(changes.data, editedBy)}
          </p>
          <button type="button" data-testid="code-session-open-changes" onClick={onOpenChanges} className={PRESS}>
            See changes
          </button>
        </div>
      </Section>

      <Section id="background" title="Background">
        {over.error ? (
          <p role="alert" className="text-[12px] text-tone-danger">
            What runs under {toolName} could not be read: {over.error}
          </p>
        ) : !o ? (
          <p className={`${QUIET} flex items-center gap-1.5`}>
            <Loader2 size={12} className="animate-spin" aria-hidden /> Reading…
          </p>
        ) : !o.toolRunning ? (
          <p data-testid="code-session-tool-stopped" className={QUIET}>
            {toolName} is not running right now; it starts again with your next message.
          </p>
        ) : !o.programsKnown ? (
          <p data-testid="code-session-programs-unknown" className={QUIET}>
            What runs under {toolName} could not be read right now.
          </p>
        ) : o.programs.length === 0 ? (
          <p data-testid="code-session-programs-none" className={QUIET}>
            Nothing is running under {toolName} right now.
          </p>
        ) : (
          <>
            <p className={QUIET}>Running under {toolName} right now (its own helpers included):</p>
            <ul data-testid="code-session-programs" className="space-y-1.5">
              {o.programs.map((p) => (
                <li key={p.pid} className="min-w-0">
                  <p className="truncate text-[13px] text-zinc-300">{p.name}</p>
                  {p.command ? (
                    <p className="truncate font-mono text-[11px] text-zinc-500" title={p.command}>
                      {p.command}
                    </p>
                  ) : null}
                </li>
              ))}
            </ul>
            {o.programsMore ? (
              <p data-testid="code-session-programs-more" className={QUIET}>
                More run than are listed here (the first {o.programs.length} are shown).
              </p>
            ) : null}
          </>
        )}
        {/* v1.441.0 (g1): the tool's OWN background work, each with Stop. */}
        {o?.toolRunning && o.backgroundWork?.length ? (
          <BackgroundWorkList sessionId={session.id} work={o.backgroundWork} toolName={toolName} onChanged={over.again} />
        ) : null}
      </Section>
    </div>
  );
}

/** v1.426.0 (E4): the tool's OWN MCP servers, as it reported them when it
 *  last started (Claude Code's init frame, Codex's startup statuses): each
 *  one's state in words, and for one waiting for a sign-in, the tool's own
 *  way to sign in. A tool that never said (or never reports) says so. */
function ToolMcpSection({
  mcp,
  toolName,
  sessionId,
  tool,
  onChanged,
}: {
  mcp: CodeMcp;
  toolName: string;
  sessionId: string;
  tool: string;
  onChanged: () => void;
}) {
  const at = mcp.at ? agoWords(mcp.at) : "";
  return (
    <Section id="mcp" title="Its own extensions">
      {!mcp.known || mcp.servers.length === 0 ? (
        <p data-testid="code-session-mcp-note" className={QUIET}>
          {mcp.note}
        </p>
      ) : (
        <>
          <ul data-testid="code-session-mcp" className="space-y-1.5">
            {mcp.servers.map((s) => (
              <li key={s.name} data-testid={`code-session-mcp-${s.name}`} data-state={s.state} className="min-w-0">
                <div className="flex min-w-0 flex-wrap items-center gap-x-2 text-[13px] text-zinc-300">
                  <span className="min-w-0 truncate">{s.name}</span>
                  <span
                    className={`shrink-0 text-[12px] ${
                      s.state === "connected"
                        ? "text-tone-success"
                        : s.state === "failed" || s.state === "needs_sign_in"
                          ? "text-tone-warn"
                          : "text-zinc-500"
                    }`}
                  >
                    {s.words}
                  </span>
                  {s.actions?.length ? (
                    <McpRowMenu sessionId={sessionId} server={s} tool={tool} toolName={toolName} onChanged={onChanged} />
                  ) : null}
                </div>
                {s.error ? (
                  <p className="truncate font-mono text-[11px] text-zinc-500" title={s.error}>
                    {s.error}
                  </p>
                ) : null}
                {s.signIn ? (
                  <p data-testid={`code-session-mcp-sign-in-${s.name}`} className={QUIET}>
                    {s.signIn}
                  </p>
                ) : null}
              </li>
            ))}
          </ul>
          <p className={QUIET}>
            As {toolName} reported them{at ? ` ${at}` : ""}, when it started.
          </p>
        </>
      )}
      {mcp.reload ? <McpReloadButton sessionId={sessionId} toolName={toolName} onChanged={onChanged} /> : null}
    </Section>
  );
}

/** v1.415.0: the Session tab's Context drop-down (the shared
 *  ContextBreakdown): the tool's OWN numbers from `GET /context` — Claude
 *  Code's `/context`, Pi's stats — else the total it said after its last
 *  reply (the overview's). Compact is the tool's own `/compact`, sent as a
 *  message, and only when no reply runs; a tool with none says why. */
function CodeContextSection({
  cctx,
  seen,
  toolName,
  tool,
  running,
  onSend,
}: {
  cctx: CodeContext | null;
  seen: CodeOverview["context"] | null;
  toolName: string;
  tool: string;
  running: boolean;
  onSend?: (text: string) => void;
}) {
  const reading = cctx?.reading ?? (seen ? totalReading(seen.window, seen.used, seen.percent, seen.at) : null);
  const fromTool = !!cctx?.reading && cctx.reading.parts.length > 0;
  const at = reading?.at ? agoWords(reading.at) : "";
  const sourceLine = !reading
    ? undefined
    : fromTool
      ? `As ${toolName} counted it${at ? ` ${at}` : ""}.`
      : `As ${toolName} said${at ? ` ${at}` : ""}, after its last reply.`;
  const compactText = cctx?.compactHow === "message" ? cctx.compactText || "/compact" : "";
  return (
    <ContextBreakdown
      prefix="code-session"
      reading={reading}
      emptyWords={contextNotKnownWords(tool, toolName)}
      sourceLine={sourceLine}
      note={[cctx?.note, cctx?.waiting ? cctx.waitingNote : ""].filter(Boolean).join(" ") || undefined}
      compact={
        compactText && onSend
          ? {
              onPress: () => onSend(compactText),
              blocked: running ? "Wait for the reply to finish, then compact." : "",
            }
          : null
      }
      compactAbsent={cctx?.compactWhy || undefined}
    />
  );
}
