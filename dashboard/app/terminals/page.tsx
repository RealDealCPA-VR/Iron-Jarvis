"use client";

// Build — THE TERMINALS (v1.406.0 part 1, the user's decision 2026-10-29:
// "the build will only be for terminal sessions using other harnesses"): the
// rail of live xterm.js terminals (every terminal with its state, one in
// focus) and the folder / files panel on the right.
// The coding sessions (what was Build's second view, v1.369.0) moved to the
// chat page's Chat | Code switch (components/chat/ChatCodeSurface). There is
// no view switch here any more: a saved `ij.build.shape` of "harness" or
// "canvas" opens the terminals, and an old link to a session or to Last
// night (`/terminals?session=<id>`, `?night=<date>`) is sent on to
// `/chat?view=code&…` (lib/buildLinks codeHrefForOldBuildSearch). A link to
// a terminal (`?focus=<id>`) stays here. xterm is dynamically imported (no
// SSR).

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import dynamic from "next/dynamic";
import {
  Code2,
  Loader2,
  MessageSquare,
  PanelLeftOpen,
  PanelRightClose,
  Plus,
  SquareTerminal,
  X,
} from "lucide-react";
import { ApiError, del, get, patch, post } from "@/lib/api";
import { DETECT_BOUND_MS, TERMINALS_THING, type DetectState } from "@/lib/buildStuck";
import { couldnt, failureOf, serverSentence, type FailureLike } from "@/lib/loadFailed";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { paneTurn } from "@/components/terminal/paneChatCore";
import type { AiCli, ModelOption, Skill, TerminalInfo } from "@/lib/types";
import type { LaunchTools } from "@/components/terminal/TerminalPane";
import {
  NotReopenedList,
  decodeNotReopened,
  type NotReopenedPane,
} from "@/components/terminal/NotReopenedList";
import { STORE_SHELL_TITLE, defaultShellName, shellLabel, type ShellOption } from "@/lib/shells";
import { Card, OfflineHint, Spinner, ConfirmButton, Empty } from "@/components/ui";
import { usePolledApi } from "@/lib/useApi";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useModels } from "@/lib/useModels";
import { PageHeader } from "@/components/PageHeader";
import { PageShell, Reveal } from "@/components/motion";
import { DirectoryTree } from "@/components/terminal/DirectoryTree";
import { FilesPanel } from "@/components/terminal/FilesPanel";
import {
  TERM_LINE_CHARS,
  TERM_PEEK_QUIET_MS,
  lastLine,
  type PaneChatStatus,
} from "@/components/terminal/paneStatusCore";
import { PaneRail, RAIL_FOOTER_BUTTON, type RailPane } from "@/components/terminal/PaneRail";
import {
  livePaneAccounts,
  paneAccountBadge,
  paneLimitOf,
  resumeFailedOf,
  signInNeededOf,
  signedInOf,
} from "@/lib/paneAccounts";
import { PANE_VIEW_PREFIX, prunePaneStorage } from "@/components/terminal/paneKeys";
import { disposePaneHost, retainPaneHosts } from "@/components/terminal/paneHost";
import { PANE_TOGGLE_PLACE, PANE_TOGGLE_SLOT } from "@/components/terminal/paneViewToggle";
import { paneFrameClass } from "@/components/terminal/paneFrame";
import {
  displayState,
  resolveState,
  type PaneActivity,
  type PaneState,
} from "@/components/terminal/PaneState";
import { paneCheckOf } from "@/components/terminal/PaneCheck";
import { BUILD_TERMINAL_EVENT, CODE_VIEW_LINK, addressMove, codeHrefForOldBuildSearch, sessionOfEvent } from "@/lib/buildLinks";
import { CODING_SESSION, CODING_SESSIONS_LIST, CODING_SESSIONS_PLACE } from "@/lib/buildWords";
// v1.409.0: Build's Code | Terminal switch (the chat page's own switch,
// shared) and its Code view — the real Claude Code / Codex in a window.
import { ViewSwitch } from "@/components/ViewSwitch";
import {
  BUILD_CODE_EVENT,
  BUILD_CODE_VIEW_NAME,
  BUILD_TERMINAL_VIEW_NAME,
  OPEN_IN_CODE_VIEW,
  TO_CHAT_CODE_LEAD,
  cachedBuildView,
  codeSessionFromSearch,
  decodeCodeSession,
  keepBuildView,
  rememberedBuildView,
  buildViewFromSearch,
  writeBuildViewToAddress,
  type BuildView,
} from "@/lib/buildApp";
import { codeViewOfferFor, codeViewOfferWords } from "@/lib/buildCodeOffer";
import { decodeRestoreFailed, restoreFailedWords, type RestoreFailed } from "@/lib/restoreFailed";
import { closeChatSlot, useChatSlot } from "@/lib/sidebarSlot";

// xterm only runs in the browser — never during SSR / `next build`.
const TerminalPane = dynamic(
  () => import("@/components/terminal/TerminalPane").then((m) => m.TerminalPane),
  {
    ssr: false,
    loading: () => (
      <div className="grid h-full place-items-center text-zinc-600">
        <Loader2 size={18} className="animate-spin" />
      </div>
    ),
  },
);

// Chat view for a pane (v1.206.0): the same box, flipped from a live shell to
// a chat thread grounded in that pane's folder. Self-contained by contract —
// own thread, composer, drag-drop, stream. Loaded like TerminalPane: browser
// only, never during SSR / `next build`.
const PaneChat = dynamic(
  () => import("@/components/terminal/PaneChat").then((m) => m.PaneChat),
  {
    ssr: false,
    loading: () => (
      <div className="grid h-full place-items-center text-zinc-600">
        <Loader2 size={18} className="animate-spin" />
      </div>
    ),
  },
);

// v1.409.0: the Code view (browser only; loaded when it is first shown, so
// the terminals never pay for it).
import type { SessionTerminalApi } from "@/components/harness/HarnessPanes";

const BuildCodeView = dynamic(
  () => import("@/components/buildCode/BuildCodeView").then((m) => m.BuildCodeView),
  {
    ssr: false,
    loading: () => (
      <div className="grid h-48 place-items-center text-zinc-600">
        <Loader2 size={18} className="animate-spin" />
      </div>
    ),
  },
);

/** v1.409.0: the switch in Build's header centre — Code first, then the
 *  terminals (the user's order: "</> Code | Terminal"). */
const BUILD_VIEWS: { value: BuildView; label: string; icon: ReactNode }[] = [
  { value: "code", label: BUILD_CODE_VIEW_NAME, icon: <Code2 size={13} aria-hidden /> },
  { value: "terminal", label: BUILD_TERMINAL_VIEW_NAME, icon: <SquareTerminal size={13} aria-hidden /> },
];

// What a pane is SHOWING: the live terminal (default) or the pane chat.
// Persisted per pane id under `ij.pane.view.<paneId>` — only ever written on
// an explicit toggle, so existing users' storage is byte-for-byte untouched.
type PaneView = "terminal" | "chat";

const paneViewKey = (id: string) => `${PANE_VIEW_PREFIX}${id}`;



/** The folder this window last worked in (v1.337.2): the last folder picked
 *  or the pane in front's (a new terminal is put in front). "New terminal" opens
 *  there when nothing is picked, so a restart or an update does not send the
 *  user back through the folder tree to the project they were just in. */
const BUILD_FOLDER_KEY = "ij.build.folder";

/** v1.406.0 (part 6): how often, and how many times, Build re-reads the pane
 *  list while the daemon is still reopening a pane after a restart. */
const RESTORING_REREAD_MS = 3000;
const RESTORING_REREADS = 20;
/** v1.406.0 (part 6 follow-up): after those first reads, keep looking, more
 *  slowly, for as long as a pane is still reopening — and only while this
 *  window is visible — so a late pane appears without a reload. */
const RESTORING_SLOW_REREAD_MS = 15_000;

/** "Reopening 2 terminals…" — said where Build would otherwise say it has
 *  none, while the daemon is still reopening the user's panes. */
function reopeningWords(n: number): string {
  return `Reopening ${n} ${n === 1 ? "terminal" : "terminals"}…`;
}

/** The Build side panel's two tabs (v1.329.0: plain text tabs). */
const BUILD_PANEL_TABS = [
  { value: "folders", label: "Folders" },
  { value: "files", label: "Files" },
] as const;

/** Estimate terminal cols/rows from the live stage box (returns null when
 *  headless / unmeasured so POST /terminals lets Iron Jarvis use its defaults). */
function estimateStageTerminalSize(
  el: Pick<Element, "getBoundingClientRect"> | null | undefined,
): { cols: number; rows: number } | null {
  if (!el || typeof el.getBoundingClientRect !== "function") return null;
  const rect = el.getBoundingClientRect();
  if (!Number.isFinite(rect.width) || !Number.isFinite(rect.height)) return null;
  if (rect.width < 120 || rect.height < 80) return null;
  const usableW = Math.max(0, rect.width - 28);
  const usableH = Math.max(0, rect.height - 56);
  const cols = Math.max(40, Math.min(300, Math.floor(usableW / 7.6)));
  const rows = Math.max(12, Math.min(120, Math.floor(usableH / 15.2)));
  return { cols, rows };
}

/** True when a keyboard event targets a non-terminal input/editor where
 *  terminal rail shortcuts must not hijack typing. Xterm's own helper textarea
 *  is allowed through so shortcuts still work inside a focused shell. */
function isNonTerminalTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) return false;
  if (target.closest("[inert]")) return true;
  if (target.classList.contains("xterm-helper-textarea") || target.closest(".xterm")) return false;
  if (target instanceof HTMLElement && target.isContentEditable) return true;
  const field = target.closest("input, textarea, select, [contenteditable]");
  if (!field) return false;
  if (field.getAttribute("contenteditable") === "false") return false;
  return true;
}

export default function TerminalsPage() {
  const [terminals, setTerminals] = useState<TerminalInfo[]>([]);
  // v1.500.0 (ONE sidebar): the terminals list lives in the app sidebar
  // (lib/sidebarSlot, the slot Chat's list uses), never in a second column
  // here. With no slot (a pop-out window, or a phone while the ☰ drawer is
  // shut) it stays in the page as before.
  const listSlot = useChatSlot();
  // v1.406.0 (part 6 follow-up): panes the daemon is still reopening after a
  // restart (`GET /terminals` → `restoring`), kept current by the re-reads.
  const [restoringIds, setRestoringIds] = useState<string[]>([]);
  // v1.418.1 (a USER BUG: "Reopening 3 terminals…" for four hours): panes the
  // daemon GAVE UP reopening (`GET /terminals` → `restore_failed`). Said in
  // one quiet line beside the normal New terminal door, never "Reopening…".
  const [restoreFailed, setRestoreFailed] = useState<RestoreFailed | null>(null);
  // Third plan TM3 + TM19: the same terminals ONE ROW EACH, with the
  // daemon's plain reason, "Try again" and "Close" (`restore_failed_panes`).
  const [notReopened, setNotReopened] = useState<NotReopenedPane[]>([]);

  // v1.406.0 (part 1): Build is the terminals only. An OLD link to a
  // coding session or to Last night (`/terminals?session=<id>`,
  // `?night=<date>` — saved before the move, in a toast, in a bookmark) is
  // sent on to the chat page's Code view on that session
  // (lib/buildLinks codeHrefForOldBuildSearch), replacing this address so
  // Back does not bounce. Nothing else here reads those parameters. (A plain
  // location replace, not the router: this page never needed the router,
  // and a rare old link may cost one full load.)
  const [movedTo, setMovedTo] = useState<string | null>(null);
  useEffect(() => {
    let to: string | null = null;
    try {
      to = codeHrefForOldBuildSearch(window.location.search);
    } catch {
      to = null;
    }
    if (!to) return;
    setMovedTo(to);
    addressMove.replace(to);
  }, []);

  // ---- v1.409.0: Code | Terminal ------------------------------------------
  // The first frame: what this window last showed (module state — null on a
  // fresh load, exactly as the server renders it), else Terminal. Right
  // after: the address (`?view=code`, `&code=<id>`; a `?focus=` link is a
  // terminal link), else the saved choice (`ij.build.view`).
  // A terminal link (`?focus=`) is Terminal from the very FIRST frame, even
  // when this window last showed Code (the v1.388.1 lesson: never a flash
  // of the other view). On the server there is no address and no memory:
  // Terminal, so the first client frame of a fresh load matches it.
  const [buildView, setBuildView] = useState<BuildView>(() => {
    if (typeof window !== "undefined") {
      try {
        if (buildViewFromSearch(window.location.search) === "terminal") return "terminal";
      } catch {
        /* no address */
      }
    }
    return cachedBuildView() ?? "terminal";
  });

  // ---- what each pane's agent is doing (v1.217.0) --------------------------
  // A SMALL, SEPARATE poll. The terminal list is loaded once and then mutated
  // locally on add/close, so re-polling it would fight those edits; this asks
  // only for the volatile part, exactly as `chatStatus` already does for the
  // hidden chat layer. 2.5s is a human-noticing cadence for "that pane stopped
  // and needs me", not a progress bar.
  // v1.415.0 (idle cost): ONLY while the Terminal view is shown. Everything
  // its answer draws (the rail's dots, names and accounts, the "Open in Code
  // view" offer) is in that view; in the Code view it was 24 requests a
  // minute for nothing on screen. A null path keeps the held answer, and
  // coming back asks at once (useApiCore's path change), so the dots are
  // never staler than before. Pin: __tests__/build-activity-poll-v1415-0.
  const { data: activityData } = usePolledApi<{ panes: PaneActivity[] }>(
    buildView === "terminal" ? "/terminals/activity" : null,
    2500,
  );
  const [codeMounted, setCodeMounted] = useState<boolean>(() => buildView === "code");
  const buildViewRef = useRef<BuildView>(buildView);
  buildViewRef.current = buildView;
  const openCodeIdRef = useRef<string | null>(null);
  const terminalsRef = useRef<TerminalInfo[]>(terminals);
  terminalsRef.current = terminals;
  const [codeLink, setCodeLink] = useState<{ id: string | null; seq: number }>({ id: null, seq: 0 });
  const [handoff, setHandoff] = useState<{ folder: string; seq: number } | null>(null);
  const [offerNote, setOfferNote] = useState<string | null>(null);
  const chooseView = useCallback((next: BuildView) => {
    buildViewRef.current = next;
    setBuildView(next);
    if (next === "code") setCodeMounted(true);
    keepBuildView(next);
    writeBuildViewToAddress(next, next === "code" ? openCodeIdRef.current : undefined);
  }, []);
  useEffect(() => {
    let fromAddress: BuildView | null = null;
    let linked: string | null = null;
    let folderParam: string | null = null;
    try {
      fromAddress = buildViewFromSearch(window.location.search);
      linked = codeSessionFromSearch(window.location.search);
      const qf = new URLSearchParams(window.location.search).get("folder");
      if (qf && qf.trim()) folderParam = qf.trim();
    } catch {
      /* no address: the remembered choice */
    }
    const next = fromAddress ?? rememberedBuildView() ?? "terminal";
    buildViewRef.current = next;
    setBuildView(next);
    if (next === "code") setCodeMounted(true);
    keepBuildView(next);
    if (linked) {
      openCodeIdRef.current = linked;
      setCodeLink({ id: linked, seq: 1 });
    }
    if (folderParam) {
      setHandoff((cur) => ({ folder: folderParam!, seq: (cur?.seq ?? 0) + 1 }));
      try {
        const url = new URL(window.location.href);
        url.searchParams.delete("folder");
        window.history.replaceState(window.history.state, "", url.toString());
      } catch {
        /* ignore history unavailability */
      }
    }
    // A remembered Code view puts itself in the address (a reload keeps it).
    if (next === "code" && fromAddress !== "code") writeBuildViewToAddress("code", linked);
  }, []);
  // A link to a Code view session pressed while Build is open (the bell):
  // Next keeps this page, so the link announces itself (lib/buildApp).
  useEffect(() => {
    const onCode = (e: Event) => {
      const id = sessionOfEvent(e);
      if (!id) return;
      openCodeIdRef.current = id;
      setCodeLink((cur) => ({ id, seq: cur.seq + 1 }));
      chooseView("code");
    };
    window.addEventListener(BUILD_CODE_EVENT, onCode);
    return () => {
      window.removeEventListener(BUILD_CODE_EVENT, onCode);
    };
  }, [chooseView]);
  /** Open in terminal landed (the Code view's menu): show that terminal —
   *  passing any returned pane row avoids a wrong-pane flash and extra GET. */
  const showOpenedTerminal = useCallback((terminalId: string, pane?: TerminalInfo) => {
    window.dispatchEvent(
      new CustomEvent(BUILD_TERMINAL_EVENT, {
        detail: pane ? { id: terminalId, pane } : { id: terminalId },
      }),
    );
  }, []);
  const noteCodeSession = useCallback((id: string | null) => {
    openCodeIdRef.current = id;
    setCodeLink((cur) => (cur.id === id ? cur : { ...cur, id }));
    if (buildViewRef.current === "code") {
      writeBuildViewToAddress("code", id);
    }
  }, []);

  // A RENAME MUST LAND ON THE FIRST FRAME. The activity poll is the source of
  // truth for a pane's name, but it runs every 2.5s — long enough that typing
  // a name and watching the header snap back to the shell reads as a failed
  // save. These are the local echo, and the poll overwrites them as soon as
  // the daemon agrees.
  const [paneOverrides, setPaneOverrides] = useState<
    Record<string, { name?: string; cli?: string }>
  >({});
  const notePaneOverride = useCallback(
    (id: string, patchIn: { name?: string; cli?: string }) =>
      setPaneOverrides((prev) => ({ ...prev, [id]: { ...prev[id], ...patchIn } })),
    [],
  );

  const paneActivity = useMemo(() => {
    const m = new Map<string, PaneActivity>();
    for (const p of activityData?.panes ?? []) m.set(p.id, p);
    return m;
  }, [activityData]);

  const [shells, setShells] = useState<ShellOption[]>([]);
  // Per-pane AI picker. v1.250.0 (S-02): the SHARED catalog, not a fetch of
  // this page's own — the title bar's switcher has usually loaded it already,
  // and `/models` measured 2.1–3.4 s on the live install (see the note below).
  // `usable` is the same filter this page applied by hand: only models a turn
  // could actually reach, with an older daemon's unrated ones still offered.
  const catalog = useModels();
  const models = catalog.usable;
  const [aiClis, setAiClis] = useState<AiCli[]>([]); // per-pane "Launch CLI" menu
  // v1.450.0 (Wave D, item 40): the Launch menu's read has an end — it
  // answered (ready), or it failed / passed DETECT_BOUND_MS (failed: the
  // menu says it could not check, with Try again).
  const [aiClisState, setAiClisState] = useState<DetectState>("detecting");
  const aiClisSeq = useRef(0);
  // AN review: ONE read at a time and ONE bound timer. A read the bound gave
  // up on may still answer: Try again then waits for that same read (and
  // re-arms the bound) instead of starting a second one, and the timer is
  // cleared when the page goes away.
  const aiClisRead = useRef<Promise<{ clis: AiCli[] }> | null>(null);
  const aiClisBound = useRef<ReturnType<typeof setTimeout> | null>(null);
  const readAiClis = useCallback(() => {
    const seq = ++aiClisSeq.current;
    setAiClisState("detecting");
    if (aiClisBound.current) clearTimeout(aiClisBound.current);
    aiClisBound.current = setTimeout(() => {
      aiClisBound.current = null;
      if (seq === aiClisSeq.current) setAiClisState((s) => (s === "detecting" ? "failed" : s));
    }, DETECT_BOUND_MS);
    let read = aiClisRead.current;
    if (!read) {
      const fresh = get<{ clis: AiCli[] }>("/terminals/ai-clis");
      read = fresh;
      aiClisRead.current = fresh;
      fresh.then(
        () => {
          if (aiClisRead.current === fresh) aiClisRead.current = null;
        },
        () => {
          if (aiClisRead.current === fresh) aiClisRead.current = null;
        },
      );
    }
    read
      .then((clis) => {
        if (seq !== aiClisSeq.current) return;
        setAiClis(Array.isArray(clis?.clis) ? clis.clis : []);
        setAiClisState("ready");
      })
      .catch(() => {
        if (seq === aiClisSeq.current) setAiClisState("failed");
      })
      .finally(() => {
        if (seq === aiClisSeq.current && aiClisBound.current) {
          clearTimeout(aiClisBound.current);
          aiClisBound.current = null;
        }
      });
  }, []);
  useEffect(
    () => () => {
      aiClisSeq.current += 1;
      if (aiClisBound.current) clearTimeout(aiClisBound.current);
      aiClisBound.current = null;
    },
    [],
  );
  // v1.450.0 (Wave D, item 40): the list of terminals could not be read —
  // said through the one load-failed line with Try again (it printed the raw
  // error beside "No terminals yet"). `loadKey` re-runs the load.
  const [loadFailure, setLoadFailure] = useState<FailureLike | null>(null);
  const [loadKey, setLoadKey] = useState(0);
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  const [skills, setSkills] = useState<Skill[]>([]); // per-pane AI skill picker
  const [shell, setShell] = useState<string>("");
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const [focusedId, setFocusedId] = useState<string | null>(null);
  // v1.337.2: the folder this window last worked in (BUILD_FOLDER_KEY).
  const [lastFolder, setLastFolder] = useState<string | null>(null);
  useEffect(() => {
    try {
      const saved = window.localStorage.getItem(BUILD_FOLDER_KEY);
      if (saved) setLastFolder(saved);
    } catch {
      /* private mode / blocked storage — no remembered folder */
    }
  }, []);
  const rememberFolder = useCallback((path: string | null | undefined) => {
    if (!path) return;
    setLastFolder(path);
    try {
      window.localStorage.setItem(BUILD_FOLDER_KEY, path);
    } catch {
      /* still remembered for this session */
    }
  }, []);
  const pickFolder = useCallback(
    (path: string) => {
      setSelectedPath(path);
      rememberFolder(path);
    },
    [rememberFolder],
  );
  // A terminal whose close was requested (from the pane's X) and is awaiting a
  // confirm — killing a live shell is irreversible, so we gate it.
  const [pendingClose, setPendingClose] = useState<string | null>(null);

  const [loading, setLoading] = useState(true);
  const [offline, setOffline] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const offlineRef = useRef(offline);
  offlineRef.current = offline;
  const loadFailureRef = useRef(loadFailure);
  loadFailureRef.current = loadFailure;
  const shellsRef = useRef(shells);
  shellsRef.current = shells;

  // C8-D2: recover automatically when the daemon reconnects (epoch advances)
  // or when the user updates the daemon token while Build failed or shells
  // stayed empty.
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (offlineRef.current || loadFailureRef.current !== null || shellsRef.current.length === 0) {
      setLoadKey((k) => k + 1);
    }
  }, [epoch]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onTokenChanged = () => {
      if (offlineRef.current || loadFailureRef.current !== null || shellsRef.current.length === 0) {
        setLoadKey((k) => k + 1);
      }
    };
    window.addEventListener("ij-token-changed", onTokenChanged);
    return () => window.removeEventListener("ij-token-changed", onTokenChanged);
  }, []);

  const [treeCollapsed, setTreeCollapsed] = useState(false);
  // Right-column tab: "folders" (the picker) or "files" (live folder contents).
  const [treeTab, setTreeTab] = useState<"folders" | "files">("folders");
  // Once the user manually picks a tab, stop auto-defaulting it (session-sticky).
  const tabTouched = useRef(false);

  // Per-pane Terminal ⇄ Chat view, keyed by pane id. Seeded from localStorage
  // as panes appear (see the fill effect below); missing = "terminal".
  const [views, setViews] = useState<Record<string, PaneView>>({});
  // Panes whose chat has EVER been opened this session. Once open, PaneChat
  // STAYS MOUNTED for the pane's lifetime — the flip only changes which layer
  // is visible. PaneChat owns an in-flight turn (stream + thread saves), and
  // unmounting it mid-turn leaves that turn streaming in a dead closure whose
  // late last-write-wins save can erase a newer turn, or strands the first
  // exchange in an orphaned thread if the remount races the CREATE save.
  // Mounting is still LAZY (first flip) so never-toggled panes pay nothing.
  const [chatOpened, setChatOpened] = useState<Record<string, boolean>>({});

  // ---- pane progress visibility (v1.212.0, peek strip v1.213.0) -----------
  // The view toggle must not be blind: from terminal view the user needs to
  // SEE that the hidden chat is streaming — or worse, PAUSED on an approval
  // the daemon holds for up to 180s — and from chat view that the hidden
  // terminal printed new output. PaneChat reports {streaming, approval,
  // tool, textTail} via onStatus; TerminalPane fires onOutput (throttled) on
  // real PTY frames, carrying the frame's decoded text. Both feed the small
  // badges on the toggle buttons AND the one-line peek strip at the pane's
  // bottom edge (v1.213.0) — badges say THAT something is happening, the
  // strip shows WHAT, and clicking it flips to the hidden view.
  const [chatStatus, setChatStatus] = useState<Record<string, PaneChatStatus>>({});
  // Panes whose terminal printed output the user has NOT seen (it arrived
  // while the pane showed its chat layer). Cleared on the flip back.
  const [unseenTermOutput, setUnseenTermOutput] = useState<Record<string, boolean>>({});
  // The last output line the hidden terminal printed (ANSI-stripped, capped)
  // + when it landed. SERVER truth only: every entry came from a real PTY
  // frame. `at` powers the quiet-window hide below — timestamp state, no
  // polling loop.
  const [termPeek, setTermPeek] = useState<
    Record<string, { lastLine: string; at: number }>
  >({});
  // Re-render trigger for the quiet window: ONE timeout scheduled from the
  // LAST output frame (per pane) bumps this so the render re-evaluates the
  // recency check. New frames reschedule it — no interval ever runs.
  const [, bumpPeekEval] = useState(0);
  const termPeekTimers = useRef<Record<string, ReturnType<typeof setTimeout>>>({});
  // When each pane's newest output frame landed (v1.333.0) — the quiet
  // window is measured from HERE, so a frame that changes nothing on screen
  // needs no state update.
  const termPeekAt = useRef<Record<string, number>>({});
  useEffect(() => {
    const timers = termPeekTimers.current;
    return () => {
      Object.values(timers).forEach((t) => clearTimeout(t));
    };
  }, []);
  // The views map, readable from onOutput callbacks: TerminalPane wires
  // ws.onmessage once per session id, so a closure over `views` would pin
  // the map from that render forever — the ref always holds the latest.
  /** The RAIL's rows (v1.218.0) — every live pane, in a stable order.
   *
   *  Built from the same `resolveState` the panes themselves use, so a row can
   *  never disagree with the chip inside the pane it selects, and NOT filtered:
   *  unlike the summary strip, a list that drops the quiet panes is not a list
   *  of panes. `displayState` is what turns the classifier's silence into a
   *  row that says something honest — "shell" for a pane with no agent in it,
   *  "can't tell" for one we cannot read.
   */
  /** The CLI's own name, by its id. Read off the SAME catalog the Launch menu
   *  renders, so the rail says exactly what the user clicked ("Grok CLI", not
   *  "grok"). Falls back to the id for a CLI sniffed out of scrollback that the
   *  catalog has never heard of — a name we half-know beats none. */
  const cliLabel = useCallback(
    (id: string | null | undefined) => {
      if (!id) return null;
      return aiClis.find((c) => c.id === id)?.label ?? id;
    },
    [aiClis],
  );

  const railPanes: RailPane[] = useMemo(
    () =>
      terminals
        .filter((t) => t.alive)
        .map((t) => {
          const a = paneActivity.get(t.id);
          const cli = paneOverrides[t.id]?.cli ?? a?.agent_cli ?? null;
          return {
            id: t.id,
            // `||`, not `??` (v1.329.0): a pane whose name was cleared reads
            // as "" from the daemon, and a row with no name at all is a dot
            // over nothing; it falls back to the shell's name like the header.
            label:
              paneOverrides[t.id]?.name || a?.name || t.shell || t.id,
            state: displayState(
              resolveState(a?.state, Boolean(unseenTermOutput[t.id])),
              cli,
            ),
            cli: cliLabel(cli),
            cwd: t.cwd,
            unseen: Boolean(unseenTermOutput[t.id]),
            chatApproval: Boolean(chatStatus[t.id]?.approval),
            // v1.238.0: what this pane's harness may reach. Straight off
            // GET /terminals (session.info()), never a client-side guess — the
            // server is the only authority, and the rail's checkbox writes back
            // through PATCH rather than deciding anything itself.
            capabilities: t.capabilities ?? null,
            // v1.302.0: the account this pane started on (the header chip's label).
            // Live: the activity poll's accounts win over the row read at load.
            account: paneAccountBadge(livePaneAccounts(t, a), cli),
            // v1.329.0: the row's quiet age.
            since: t.created_at ?? null,
          };
        }),
    [terminals, paneActivity, unseenTermOutput, paneOverrides, chatStatus, cliLabel],
  );

  const viewsRef = useRef<Record<string, PaneView>>({});
  viewsRef.current = views;

  /** PaneChat's onStatus sink — stored per pane, no-op when nothing changed
   *  (the reporter already reports only on change; this keeps a duplicate
   *  report from re-rendering the whole canvas anyway). */
  const reportChatStatus = useCallback((id: string, s: PaneChatStatus) => {
    setChatStatus((prev) => {
      const cur = prev[id];
      if (
        cur &&
        cur.streaming === s.streaming &&
        cur.approval === s.approval &&
        cur.tool === s.tool &&
        cur.textTail === s.textTail
      ) {
        return prev;
      }
      return { ...prev, [id]: s };
    });
  }, []);

  /** TerminalPane's onOutput sink. Output counts as UNSEEN only while the
   *  pane is showing its chat layer — output the user is already watching
   *  needs no badge or peek — and the check reads viewsRef so the
   *  once-per-session ws closure never judges against a stale views map.
   *  v1.213.0: also keeps the peek line. A chunk whose stripped last line is
   *  empty (pure escape traffic) refreshes `at` on an EXISTING entry (frames
   *  are landing — keep the line up) but never creates one: an empty husk is
   *  not a peek. */
  const noteTermOutput = useCallback((id: string, chunk: string) => {
    if (viewsRef.current[id] !== "chat") return;
    setUnseenTermOutput((prev) => (prev[id] ? prev : { ...prev, [id]: true }));
    const line = lastLine(chunk, TERM_LINE_CHARS);
    // v1.333.0: the newest frame's time lives in a ref, so a frame that
    // leaves the peek exactly as it is (same line, still inside the quiet
    // window) changes no state and re-renders nothing. A TUI repainting its
    // status line made a new object ~3 times a second per pane. A frame
    // that brings a line back after the quiet window still renders.
    const now = Date.now();
    const lastAt = termPeekAt.current[id];
    setTermPeek((prev) => {
      const cur = prev[id];
      if (!line && !cur) return prev; // nothing to show — no empty husk
      termPeekAt.current[id] = now;
      const next = line || (cur?.lastLine ?? "");
      if (
        cur &&
        cur.lastLine === next &&
        lastAt !== undefined &&
        now - lastAt < TERM_PEEK_QUIET_MS
      ) {
        return prev;
      }
      return {
        ...prev,
        [id]: { lastLine: next, at: now },
      };
    });
    const timers = termPeekTimers.current;
    if (timers[id]) clearTimeout(timers[id]);
    timers[id] = setTimeout(() => {
      delete timers[id];
      bumpPeekEval((n) => n + 1);
    }, TERM_PEEK_QUIET_MS);
  }, []);

  // Seed persisted UI state on mount (client-only — no localStorage during SSR).
  useEffect(() => {
    try {
      setTreeCollapsed(localStorage.getItem("ij_term_tree_collapsed") === "1");
    } catch {
      /* private mode — default stands */
    }
  }, []);

  // Seed each pane's persisted view as it appears (never during render,
  // localStorage is client-only). Only a stored
  // "chat" flips anything; everything else stays the terminal default, and a
  // pane never toggled writes NOTHING back.
  useEffect(() => {
    setViews((prev) => {
      let changed = false;
      const next = { ...prev };
      terminals.forEach((t) => {
        if (next[t.id] !== undefined) return;
        let v: PaneView = "terminal";
        try {
          if (localStorage.getItem(paneViewKey(t.id)) === "chat") v = "chat";
        } catch {
          /* private mode — default stands */
        }
        next[t.id] = v;
        changed = true;
      });
      return changed ? next : prev;
    });
    // A pane restored INTO chat view counts as opened — its PaneChat mounts
    // now and stays mounted (a cwd-less pane can't ground a chat, so never).
    setChatOpened((prev) => {
      let changed = false;
      const next = { ...prev };
      terminals.forEach((t) => {
        if (next[t.id] || !t.cwd) return;
        try {
          if (localStorage.getItem(paneViewKey(t.id)) === "chat") {
            next[t.id] = true;
            changed = true;
          }
        } catch {
          /* private mode */
        }
      });
      return changed ? next : prev;
    });
  }, [terminals]);

  // Flip one pane's view and persist it under its own key. Opening chat marks
  // the pane so its PaneChat stays mounted across every later flip.
  const setPaneView = useCallback((id: string, v: PaneView) => {
    setViews((prev) => ({ ...prev, [id]: v }));
    if (v === "chat") {
      setChatOpened((prev) => (prev[id] ? prev : { ...prev, [id]: true }));
    } else {
      // Back on the terminal: focus this pane so TerminalPane's unpark
      // restores keyboard focus synchronously, and clear the unseen badge.
      setFocusedId(id);
      setUnseenTermOutput((prev) => {
        if (!prev[id]) return prev;
        const next = { ...prev };
        delete next[id];
        return next;
      });
    }
    try {
      localStorage.setItem(paneViewKey(id), v);
    } catch {
      /* private mode */
    }
  }, []);

  // Per-pane "type into this session" writers (v1.207.0). Each TerminalPane
  // registers the same mechanism the v1.194 snippet path types with — raw
  // text over its attach WebSocket, fed to the PTY as keystrokes — and
  // unregisters with null on dispose. A ref, not state: writers arrive from
  // inside pane effects and must never re-render the whole canvas.
  const paneWriters = useRef<Record<string, (text: string) => boolean>>({});
  const registerWriter = useCallback(
    (id: string, write: ((text: string) => boolean) | null) => {
      if (write) paneWriters.current[id] = write;
      else delete paneWriters.current[id];
    },
    [],
  );

  // "Run in terminal" from a pane's chat. USER-CLICKED ONLY — PaneChat renders
  // a per-code-block button; the model never triggers this (suggest-don't-act,
  // same stance as the AI bar's "Type it in"). WRITE FIRST, FLIP ONLY ON
  // SUCCESS: a pane whose shell isn't connected refuses (false) and stays in
  // chat view, so the button can say so instead of dumping the user onto a
  // dead terminal. On success the pane flips to terminal view — the flip is
  // the point: the user WATCHES their command run in their own visible shell.
  //
  // The hand-over is normalized to PER-LINE writes: split the block on
  // newlines, drop trailing blank lines, terminate EVERY line with "\r" (the
  // byte xterm emits for the Enter key), delivered as ONE write so a dying
  // socket can never hand over half a block. Empirically pinned against live
  // ConPTY by the BC2 review — this is the only shape that keeps the promise:
  //  (a) "\n" is NOT Enter in ConPTY. A fence ending in a blank line used to
  //      skip the "\r" and leave the command typed-but-unexecuted (cmd.exe)
  //      or stuck in a ">>" continuation (PS 5.1) while we still returned
  //      true and flipped "so the user watches it run" — and nothing ran.
  //  (b) In cmd.exe, conhost drops mid-block LFs, so a trailing "\r" executed
  //      one unreviewed WELD ("echo AAA111echo BBB222", live repro). Per-line
  //      "\r" makes each line execute exactly as the user reviewed it.
  //  (c) In PowerShell, per-line + Enter is what a human typing produces —
  //      PSReadLine's continuation buffers an incomplete construct, so a
  //      multi-line block with an open brace still runs as one unit.
  // So "verbatim" means verbatim PER LINE: every line's characters reach the
  // shell untouched; only the line TERMINATORS are normalized to Enter (the
  // bytes-as-one-blob promise was empirically the wrong promise). A block of
  // nothing but blank lines refuses (false) — nothing to run, no flip.
  const runInPane = useCallback(
    (id: string, cmd: string): boolean => {
      const write = paneWriters.current[id];
      if (!write) return false; // pane never attached / already disposed
      const lines = cmd.split(/\r\n|\r|\n/);
      while (lines.length > 0 && lines[lines.length - 1].trim() === "") lines.pop();
      if (lines.length === 0) return false; // all blank — nothing to run, no flip
      const ok = write(lines.map((line) => `${line}\r`).join(""));
      if (!ok) return false;
      setPaneView(id, "terminal");
      return true;
    },
    [setPaneView],
  );

  function changeTreeCollapsed(v: boolean) {
    setTreeCollapsed(v);
    try {
      localStorage.setItem("ij_term_tree_collapsed", v ? "1" : "0");
    } catch {
      /* private mode */
    }
  }

  // The folder the Files tab watches: the focused terminal's cwd, else the
  // folder picked in the tree.
  const focusedFolder =
    terminals.find((t) => t.id === focusedId)?.cwd ?? selectedPath ?? null;

  // Default to Files when working in a folder, Folders otherwise — until the
  // user manually chooses a tab, after which their choice sticks for the session.
  useEffect(() => {
    if (tabTouched.current) return;
    setTreeTab(focusedFolder ? "files" : "folders");
  }, [focusedFolder]);

  function chooseTab(tab: "folders" | "files") {
    tabTouched.current = true;
    setTreeTab(tab);
  }

  /** The pane the rail is showing (v1.218.0).
   *
   *  In the rail, focus decides what is VISIBLE, so a null would render an
   *  empty workspace. That is not hypothetical — it is
   *  every page load (focus starts null) and every close of the focused pane
   *  (it resets to null). Falling back to the first live pane means the rail
   *  always has something in it, and the fallback is derived rather than
   *  written into state so it cannot go stale against the list.
   */
  const activeId = useMemo(() => {
    const live = terminals.filter((t) => t.alive);
    if (focusedId && live.some((t) => t.id === focusedId)) return focusedId;
    // v1.406.0 (part 6 follow-up): a `?focus=` link to a pane the daemon is
    // still reopening WAITS for that pane (the stage says it is reopening)
    // instead of showing the first one; once it is no longer restoring the
    // usual fallback applies.
    if (focusedId && restoringIds.includes(focusedId)) return null;
    return live[0]?.id ?? null;
  }, [terminals, focusedId, restoringIds]);
  const waitingForFocus =
    !!focusedId && activeId === null && restoringIds.includes(focusedId);

  // v1.337.2: where "New terminal" opens — the folder picked in the tree,
  // else the pane in front's folder, else the folder this window last worked
  // in. The pane in front is remembered too, so closing it (a restored pane
  // that misbehaves, say) still leaves its project as the next pane's folder.
  const activeCwd = terminals.find((t) => t.id === activeId)?.cwd ?? null;
  useEffect(() => {
    rememberFolder(activeCwd);
  }, [activeCwd, rememberFolder]);
  const newFolder = selectedPath ?? activeCwd ?? lastFolder;

  // v1.409.0: the terminal in front ran Claude Code or Codex, which has
  // exited: offer to carry the conversation on in the Code view.
  const codeOffer = useMemo(() => {
    if (!activeId) return null;
    return codeViewOfferFor(
      terminals.find((t) => t.id === activeId),
      paneActivity.get(activeId),
      paneOverrides[activeId]?.cli,
    );
  }, [activeId, terminals, paneActivity, paneOverrides]);
  useEffect(() => setOfferNote(null), [activeId]);
  const openingCodeRef = useRef(false);
  const addingRef = useRef(false);
  const notReopenedBusyRef = useRef<Set<string>>(new Set());
  const launchToolsBusyRef = useRef(false);
  const openInCodeView = useCallback(
    async (paneId: string) => {
      if (openingCodeRef.current) return;
      openingCodeRef.current = true;
      setOfferNote(null);
      try {
        const raw = await post<unknown>(`/build/app/from-terminal/${encodeURIComponent(paneId)}`);
        const made = decodeCodeSession(raw);
        if (!made) {
          setOfferNote("The conversation could not be opened in Build's Code view.");
          return;
        }
        openCodeIdRef.current = made.id;
        setCodeLink((cur) => ({ id: made.id, seq: cur.seq + 1 }));
        chooseView("code");
      } catch (e) {
        setOfferNote(e instanceof Error && e.message ? e.message : "The conversation could not be opened in Build's Code view.");
      } finally {
        openingCodeRef.current = false;
      }
    },
    [chooseView],
  );

  /** v1.798.0: one-click adopt of a running coding CLI terminal into Build › Code. */
  const adoptTerminalToCode = useCallback(
    async (paneId: string): Promise<string | null> => {
      if (openingCodeRef.current) return null;
      openingCodeRef.current = true;
      try {
        const raw = await post<{ session?: unknown; handed_off?: unknown }>(
          `/build/app/terminals/${encodeURIComponent(paneId)}/adopt`,
          {},
        );
        const made = decodeCodeSession(raw?.session ?? raw);
        if (!made) return "The conversation could not be opened in Build's Code view.";
        openCodeIdRef.current = made.id;
        setCodeLink((cur) => ({ id: made.id, seq: cur.seq + 1 }));
        chooseView("code");
        return null;
      } catch (e) {
        return e instanceof Error && e.message
          ? e.message
          : "The conversation could not be opened in Build's Code view.";
      } finally {
        openingCodeRef.current = false;
      }
    },
    [chooseView],
  );

  /** Rename a pane from the rail (v1.219.0).
   *
   *  The same two steps the pane header already does, in the same order and for
   *  the same reason: the local echo lands on this frame so the row does not
   *  snap back to the old name while a 2.5s poll catches up, and the PATCH is
   *  fire-and-forget because the poll is the source of truth and a failed
   *  rename is cosmetic. It is PARTIAL — `name` only — so renaming a pane
   *  cannot drop the `agent_cli` a launch recorded on it.
   */
  const renamePane = useCallback(
    (id: string, name: string) => {
      notePaneOverride(id, { name: name || undefined });
      patch(`/terminals/${encodeURIComponent(id)}`, { name }).catch(() => {
        /* offline / pane gone — the activity poll restores the truth */
      });
    },
    [notePaneOverride],
  );

  // Focus a terminal (the rail shows the focused one).
  const bringToFront = useCallback((id: string) => {
    setFocusedId(id);
  }, []);

  // Harness gaps (fix 2): a link to a terminal pressed while Build is open
  // (or Open in terminal from Code view). When the event already carries the
  // created pane row (or the terminal is already loaded locally), add/focus
  // and flip to Terminal in ONE synchronous batch — zero wrong-pane flash and
  // zero extra GET /terminals round-trip. Legacy callers without a pane row
  // still fetch /terminals before switching view so the new pane lands focused.
  useEffect(() => {
    let alive = true;
    const onLink = (e: Event) => {
      const id = sessionOfEvent(e);
      if (!id) {
        chooseView("terminal");
        return;
      }
      const rawPane = (e as CustomEvent<{ pane?: unknown }>).detail?.pane;
      const pane =
        rawPane && typeof rawPane === "object" && (rawPane as { id?: unknown }).id === id
          ? ({ ...(rawPane as TerminalInfo), alive: (rawPane as TerminalInfo).alive ?? true } as TerminalInfo)
          : null;
      if (pane) {
        setTerminals((prev) => (prev.some((t) => t.id === id) ? prev : [...prev, pane]));
        setFocusedId(id);
        chooseView("terminal");
        return;
      }
      if (terminalsRef.current.some((t) => t.id === id && t.alive)) {
        setFocusedId(id);
        chooseView("terminal");
        return;
      }
      get<{ terminals: TerminalInfo[] }>("/terminals")
        .then((res) => {
          if (!alive) return;
          const found = (res?.terminals ?? []).find((t) => t.id === id && t.alive);
          if (found) setTerminals((prev) => (prev.some((t) => t.id === id) ? prev : [...prev, found]));
          setFocusedId(id);
          chooseView("terminal");
        })
        .catch(() => {
          if (!alive) return;
          setFocusedId(id);
          chooseView("terminal");
        });
    };
    window.addEventListener(BUILD_TERMINAL_EVENT, onLink);
    return () => {
      alive = false;
      window.removeEventListener(BUILD_TERMINAL_EVENT, onLink);
    };
  }, [chooseView]);

  // Re-attach to existing sessions + load the shell list on mount.
  useEffect(() => {
    let cancelled = false;
    let restoreTimer: number | null = null;
    let onVis: (() => void) | null = null;
    let restoreResolve: (() => void) | null = null;
    // Track real hidden state (initial hidden mount or visibilitychange->hidden)
    // so timers pause cleanly in background tabs without breaking tests that
    // toggle `document.visibilityState` without firing `visibilitychange`.
    let pausedByVis =
      typeof document !== "undefined" && document.visibilityState === "hidden";

    const clearRestoreWait = () => {
      if (restoreTimer !== null) {
        window.clearTimeout(restoreTimer);
        restoreTimer = null;
      }
      if (onVis && typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVis);
        onVis = null;
      }
    };

    const waitRestoreStep = (ms: number) =>
      new Promise<void>((resolve) => {
        const finish = () => {
          clearRestoreWait();
          restoreResolve = null;
          resolve();
        };
        restoreResolve = finish;
        const arm = () => {
          if (cancelled) {
            finish();
            return;
          }
          if (pausedByVis && typeof document !== "undefined" && document.visibilityState === "hidden") {
            if (restoreTimer !== null) {
              window.clearTimeout(restoreTimer);
              restoreTimer = null;
            }
            return;
          }
          if (restoreTimer === null) {
            restoreTimer = window.setTimeout(finish, ms);
          }
        };
        if (typeof document !== "undefined") {
          onVis = () => {
            if (document.visibilityState === "hidden") {
              pausedByVis = true;
              if (restoreTimer !== null) {
                window.clearTimeout(restoreTimer);
                restoreTimer = null;
              }
            } else {
              pausedByVis = false;
              // Tab returned to foreground: catch up right away.
              finish();
            }
          };
          document.addEventListener("visibilitychange", onVis);
        }
        arm();
      });

    (async () => {
      if (terminalsRef.current.length === 0) setLoading(true);
      try {
        setLoadFailure(null);
        // THE PANES FIRST (v1.243.0). This used to await five requests together,
        // and the page showed nothing but "Attaching to sessions…" until the
        // slowest answered. Measured on the live install: `/terminals` in 5 ms,
        // `/models` in 2.1–3.4 s, a cold `/terminals/ai-clis` in 3.1 s — so
        // every return to Build waited seconds for catalogs that only fill the
        // per-pane pickers and the Launch menu. The panes render the moment
        // the list is in; the catalogs (below) arrive when they arrive.
        const terms = await get<{
          terminals: TerminalInfo[];
          restoring?: string[];
          restore_failed?: unknown;
          restore_failed_panes?: unknown;
        }>("/terminals");
        if (cancelled) return;
        const alive = terms.terminals.filter((t) => t.alive);
        // v1.406.0 (part 6): panes the daemon is still reopening after a
        // restart (it stops waiting for a slow shell after a few seconds and
        // opens it the moment it starts). They are the user's panes: their
        // saved keys and hosts are kept, never pruned.
        const restoring = Array.isArray(terms.restoring)
          ? terms.restoring.filter((id): id is string => typeof id === "string")
          : [];
        // v1.418.1: panes the daemon gave up reopening are still saved — the
        // next start tries them again — so their keys are kept too.
        const failed = decodeRestoreFailed(terms.restore_failed);
        const keep = [...alive.map((t) => t.id), ...restoring, ...(failed?.ids ?? [])];
        // Terminals outlive this page (v1.243.0, components/terminal/paneHost):
        // a pane's xterm and socket stay open while you are elsewhere, so a
        // return is instant. This is where that ends for a pane the daemon no
        // longer offers — closed by an agent or another window, or a shell
        // that exited — so no socket stays open for a pane nobody can see.
        retainPaneHosts(keep);
        // v1.280.0: the per-pane keys (view, thread, rect) of panes the daemon
        // no longer offers are removed — they were never removed before, and
        // grew for the life of the install. Only after a SUCCESSFUL answer.
        prunePaneStorage(keep);
        setTerminals(alive);
        setRestoringIds(restoring);
        setRestoreFailed(failed);
        setNotReopened(decodeNotReopened(terms.restore_failed_panes));
        // Deep-link from "Open in Build →" (Creative Studio): ?focus=<id>
        // brings that terminal to the front + centers it so the user lands
        // right on the pane they came to watch. Read window.location to avoid a
        // useSearchParams Suspense boundary under static export.
        let focusId: string | null = null;
        try {
          focusId = new URLSearchParams(window.location.search).get("focus");
        } catch {
          /* ignore */
        }
        const target = focusId ? alive.find((t) => t.id === focusId) : undefined;
        if (target) {
          setFocusedId(target.id);
        } else if (focusId && restoring.includes(focusId)) {
          // v1.406.0 (part 6 follow-up): the linked pane is still reopening —
          // keep the link's target; `activeId` waits for it.
          setFocusedId(focusId);
        } else {
          setFocusedId(alive[0]?.id ?? null);
        }
        setOffline(false);
        setLoadFailure(null);
        setLoading(false); // the rail is drawn; a late pane below only joins it
        // v1.406.0 (part 6): a pane still being reopened joins the rail when
        // its shell starts. Re-read, adding only panes this page does not
        // hold (local adds and closes are never overwritten): every 3 s for
        // the first minute, then every 15 s for as long as one is still
        // reopening, pausing timers while the window is hidden.
        // v1.418.1: also while a pane the daemon gave up on could still open
        // (a shell that starts late joins the list, and the note goes away).
        let waitingFor = [...restoring, ...(failed?.ids ?? [])];
        for (let i = 0; waitingFor.length > 0; i += 1) {
          await waitRestoreStep(i < RESTORING_REREADS ? RESTORING_REREAD_MS : RESTORING_SLOW_REREAD_MS);
          if (cancelled) return;
          if (typeof document !== "undefined" && document.visibilityState === "hidden") continue;
          let again: {
            terminals: TerminalInfo[];
            restoring?: string[];
            restore_failed?: unknown;
            restore_failed_panes?: unknown;
          };
          try {
            again = await get<{
              terminals: TerminalInfo[];
              restoring?: string[];
              restore_failed?: unknown;
              restore_failed_panes?: unknown;
            }>("/terminals");
          } catch {
            continue;
          }
          if (cancelled) return;
          const opened = again.terminals.filter((t) => t.alive && waitingFor.includes(t.id));
          if (opened.length) {
            setTerminals((prev) => [
              ...prev,
              ...opened.filter((t) => !prev.some((p) => p.id === t.id)),
            ]);
          }
          const stillRestoring = Array.isArray(again.restoring)
            ? again.restoring.filter((id): id is string => typeof id === "string")
            : [];
          const nowFailed = decodeRestoreFailed(again.restore_failed);
          setRestoringIds(stillRestoring);
          setRestoreFailed(nowFailed);
          setNotReopened(decodeNotReopened(again.restore_failed_panes));
          waitingFor = [...stillRestoring, ...(nowFailed?.ids ?? [])];
        }
      } catch (e) {
        if (cancelled) return;
        if (e instanceof ApiError && e.status === 0) setOffline(true);
        else setLoadFailure(failureOf(e));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    // The catalogs, in the background (see above) — each on its own, so a slow
    // model list never holds up the Launch menu or the other way round, and
    // each degrades to empty on its own failure exactly as before.
    get<{ shells: ShellOption[]; default?: string }>("/terminals/shells")
      .then((sh) => {
        if (cancelled) return;
        setShells(sh.shells);
        // v1.422.0 (B6): the daemon's default (listed first): never the
        // Microsoft Store copy of PowerShell, whose start hung in the
        // restore freezes. Kept as the menu's first entry for an older one.
        setShell((cur) => cur || defaultShellName(sh.shells, sh.default));
      })
      .catch(() => {
        /* no list — the selector says "default" and the daemon picks */
      });
    // The model catalog comes from the shared hook (v1.250.0, S-02) — see
    // `catalog` above — so it is no longer one of the slow catalogs this
    // effect waits on.
    // v1.450.0: bounded, with its own Try again (readAiClis).
    readAiClis();
    get<{ skills: Skill[] }>("/skills")
      .then((sks) => {
        if (!cancelled) setSkills(sks.skills);
      })
      .catch(() => {
        /* no skill picker in the assist bar */
      });
    return () => {
      cancelled = true;
      clearRestoreWait();
      if (restoreResolve) {
        const r = restoreResolve;
        restoreResolve = null;
        r();
      }
    };
  }, [loadKey, readAiClis]);

  const addTerminal = useCallback(
    async (
      cwd?: string | null,
      recipe?: string | null,
      throwOnError = false,
    ): Promise<TerminalInfo | null> => {
      if (addingRef.current) return null;
      addingRef.current = true;
      setBusy(true);
      setError(null);
      try {
        // No explicit folder pick → the daemon falls back to the OS home dir.
        // No client-side path checks — if the daemon can't spawn there, its own
        // error surfaces below.
        //
        // `recipe` (v1.238.0) MUST be asked for HERE, at creation, and can never
        // be added to a pane that already exists. A recipe's whole job is to put
        // IRONJARVIS_MCP_URL and a pane-scoped token into the harness's
        // ENVIRONMENT, and the daemon merges that env before the shell is
        // spawned. The Launch menu types a command into an already-running
        // shell, so a pane launched the ordinary way can never be given those —
        // and the token must never be TYPED, because a shell keeps history and
        // scrollback. So "launch a harness with Jarvis capabilities" is a new
        // pane, not a command in this one.
        const size = estimateStageTerminalSize(stageRef.current);
        const info = await post<TerminalInfo>("/terminals", {
          cwd: cwd ?? undefined,
          shell: shell || undefined,
          recipe: recipe ?? undefined,
          ...(size ?? {}),
        });
        setTerminals((prev) => [...prev, info]);
        setFocusedId(info.id);
        setOffline(false);
        return info;
      } catch (e) {
        let msg = "Couldn't open a terminal. Try again.";
        if (e instanceof ApiError && e.status === 0) {
          setOffline(true);
          msg = "Iron Jarvis isn't reachable right now.";
        } else {
          // v1.450.0 (Wave D, item 40): a 4xx keeps Iron Jarvis's own sentence
          // (a refused folder names it); a 5xx reads "Couldn't open a terminal.
          // Try again." — never engine text.
          const f = failureOf(e);
          msg = serverSentence(f) ? f.message ?? "" : couldnt("open a terminal", f);
          setError(msg);
        }
        if (throwOnError) throw new Error(msg);
        return null;
      } finally {
        addingRef.current = false;
        setBusy(false);
      }
    },
    [shell],
  );

  /** v1.302.0: a pane the daemon started for this page (Launch → "as <another
   *  account>") — added and focused like one made with the + button. */
  const adoptPane = useCallback(
    (pane: { id: string }) => {
      const info = { alive: true, ...pane } as unknown as TerminalInfo;
      setTerminals((prev) => (prev.some((t) => t.id === info.id) ? prev : [...prev, info]));
      bringToFront(info.id);
    },
    [bringToFront],
  );

  /** Third plan TM3 + TM19: a terminal from before the restart leaves the
   *  "couldn't be reopened" list (it reopened, or was closed). */
  const dropNotReopened = useCallback((id: string) => {
    setNotReopened((prev) => prev.filter((p) => p.id !== id));
    setRestoreFailed((prev) => {
      if (!prev || !prev.ids.includes(id)) return prev;
      const ids = prev.ids.filter((x) => x !== id);
      const count = prev.count - 1;
      if (count <= 0) return null;
      return { count, ids, reason: count === 1 ? "its shell didn't start" : prev.reason };
    });
  }, []);

  /** "Try again": the daemon reopens it under its id, with its history
   *  (`POST /terminals/not-reopened/{id}/retry`). Null once it is open, else
   *  the plain sentence the row shows. Fourth plan C-TM-1: `shell: "default"`
   *  is "Open with {usual shell}" — the same terminal on the user's usual
   *  shell, answered and refused exactly as "Try again" is. */
  const retryNotReopened = useCallback(
    async (id: string, shell?: "default"): Promise<string | null> => {
      if (notReopenedBusyRef.current.has(id)) return null;
      notReopenedBusyRef.current.add(id);
      try {
        const path = `/terminals/not-reopened/${encodeURIComponent(id)}/retry`;
        const row = await (shell ? post<TerminalInfo>(path, { shell }) : post<TerminalInfo>(path));
        setOffline(false);
        dropNotReopened(id);
        if (row?.id) adoptPane(row);
        return null;
      } catch (e) {
        if (e instanceof ApiError && e.status === 0) setOffline(true);
        if (e instanceof ApiError && e.status === 404) {
          dropNotReopened(id);
          return null;
        }
        const f = failureOf(e);
        return serverSentence(f) ? f.message ?? "" : couldnt("reopen this terminal", f);
      } finally {
        notReopenedBusyRef.current.delete(id);
      }
    },
    [adoptPane, dropNotReopened],
  );

  /** "Close" (the row asked first): the daemon forgets it and the history
   *  kept for it, so the next start does not try it again
   *  (`DELETE /terminals/not-reopened/{id}`). */
  const forgetNotReopened = useCallback(
    async (id: string): Promise<string | null> => {
      if (notReopenedBusyRef.current.has(id)) return null;
      notReopenedBusyRef.current.add(id);
      try {
        await del(`/terminals/not-reopened/${encodeURIComponent(id)}`);
        setOffline(false);
        dropNotReopened(id);
        return null;
      } catch (e) {
        if (e instanceof ApiError && e.status === 0) setOffline(true);
        if (e instanceof ApiError && e.status === 404) {
          dropNotReopened(id);
          return null;
        }
        const f = failureOf(e);
        return serverSentence(f) ? f.message ?? "" : couldnt("close this terminal", f);
      } finally {
        notReopenedBusyRef.current.delete(id);
      }
    },
    [dropNotReopened],
  );

  const notReopenedList =
    notReopened.length > 0 ? (
      <NotReopenedList panes={notReopened} onRetry={retryNotReopened} onClose={forgetNotReopened} />
    ) : undefined;

  /** Third plan TM5 (G16): a Launch menu "With Iron Jarvis's tools" row,
   *  after its boxes were ticked: the daemon makes the NEW terminal with
   *  them, sets the tool up and starts it (`POST /terminals/launch-with-tools`).
   *  Resolves to null once it is open (added and focused), else the plain
   *  sentence the pane shows beside the boxes.
   *  Fourth plan C-TM-2: `account` is the account of the terminal it was
   *  opened from (the dialog's "Opens on …"), sent as `/terminals/launch`
   *  takes it; absent when that terminal names none (the daemon picks).
   *  TM3: the answer's `tools` (the note, leftovers, limitations) rides the
   *  new row, so the line under the new terminal shows it. */
  const launchWithTools = useCallback(
    async (near: TerminalInfo, cli: string, tools: LaunchTools, account?: string): Promise<string | null> => {
      if (launchToolsBusyRef.current) return null;
      launchToolsBusyRef.current = true;
      try {
        const size = estimateStageTerminalSize(stageRef.current);
        const res = await post<{ pane?: TerminalInfo; tools?: unknown }>("/terminals/launch-with-tools", {
          cli,
          near: near.id,
          capabilities: { memory: tools.memory, browser: tools.browser },
          ...(account ? { account } : {}),
          ...(size ?? {}),
        });
        if (!res?.pane?.id) return "Iron Jarvis did not open a new terminal.";
        setOffline(false);
        const row = res.pane as TerminalInfo & { tools?: unknown };
        adoptPane(row.tools === undefined && res.tools !== undefined ? { ...row, tools: res.tools } : row);
        return null;
      } catch (e) {
        if (e instanceof ApiError && e.status === 0) setOffline(true);
        const f = failureOf(e);
        return serverSentence(f) ? f.message ?? "" : couldnt("open a terminal", f);
      } finally {
        launchToolsBusyRef.current = false;
      }
    },
    [adoptPane],
  );

  const closeTerminal = useCallback((id: string) => {
    // v1.339.0: closing a terminal ends its chat's running turn too — the
    // daemon keeps a NAMED turn running when its pane merely goes away.
    const turn = paneTurn(id);
    if (turn) post(`/chat/turns/${encodeURIComponent(turn)}/stop`).catch(() => {});
    // Optimistically remove the pane, then kill server-side. Its terminal
    // and socket OUTLIVE an unmount (v1.243.0 — that is how a return to
    // Build is instant), so closing is the one place they are ended for good.
    disposePaneHost(id);
    setTerminals((prev) => prev.filter((t) => t.id !== id));
    setFocusedId((cur) => (cur === id ? null : cur));
    del(`/terminals/${encodeURIComponent(id)}`).catch(() => {
      /* already gone / offline — the pane is removed regardless */
    });
  }, []);

  // v1.798.0: Build › Terminal keyboard shortcuts — Alt+1..9 jump rail tabs,
  // Ctrl+Tab / Ctrl+Shift+Tab cycle rail tabs, Ctrl+Shift+T opens a new terminal.
  // Guarded so they never fire in Code view, over open modals/menus, or inside
  // non-terminal inputs (while still working when focused inside xterm).
  const shortcutStateRef = useRef({
    railPanes,
    activeId,
    busy,
    pendingClose,
    newFolder,
    bringToFront,
    addTerminal,
  });
  shortcutStateRef.current = {
    railPanes,
    activeId,
    busy,
    pendingClose,
    newFolder,
    bringToFront,
    addTerminal,
  };
  useEffect(() => {
    if (buildView !== "terminal") return;
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing) return;
      const st = shortcutStateRef.current;
      if (st.pendingClose !== null) return;
      if (document.querySelector('[aria-modal="true"], [role="dialog"], [role="menu"], [role="listbox"]')) return;
      if (isNonTerminalTypingTarget(e.target)) return;

      // Alt+1..9: jump straight to the Nth live terminal in the rail.
      if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey) {
        const digit = /^[1-9]$/.test(e.key)
          ? Number(e.key)
          : /^Digit[1-9]$/.test(e.code)
            ? Number(e.code.slice(5))
            : 0;
        if (digit >= 1 && digit <= 9) {
          const target = st.railPanes[digit - 1];
          if (target) {
            e.preventDefault();
            e.stopPropagation();
            if (!e.repeat) st.bringToFront(target.id);
          }
        }
        return;
      }

      // Ctrl+Tab / Ctrl+Shift+Tab: cycle terminals in rail order.
      if (e.ctrlKey && !e.metaKey && !e.altKey && e.key === "Tab") {
        if (st.railPanes.length > 1) {
          e.preventDefault();
          e.stopPropagation();
          const cur = st.railPanes.findIndex((p) => p.id === st.activeId);
          const step = e.shiftKey ? -1 : 1;
          const nextIdx = cur < 0 ? 0 : (cur + step + st.railPanes.length) % st.railPanes.length;
          st.bringToFront(st.railPanes[nextIdx].id);
        }
        return;
      }

      // Ctrl/Cmd+Shift+T: open a new terminal in the current folder.
      if ((e.ctrlKey || e.metaKey) && e.shiftKey && !e.altKey && e.key.toLowerCase() === "t") {
        e.preventDefault();
        e.stopPropagation();
        if (!e.repeat && !addingRef.current && !st.busy) void st.addTerminal(st.newFolder);
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [buildView]);

  /** ONE terminal body, drawn by the rail AND by a Build session's terminal
   *  tab (the IJ harness view): the page's own TerminalPane with the page's
   *  own state (names, launches, activity, accounts, writers, output). The
   *  pane host keeps its xterm and socket whichever of the two shows it. */
  const renderTerminalPane = (
    t: TerminalInfo,
    o: { focused: boolean; parked: boolean; reserveViewToggle: boolean; onClose: () => void },
  ) => {
    const act = paneActivity.get(t.id);
    const paneState: PaneState = resolveState(act?.state, Boolean(unseenTermOutput[t.id]));
    return (
      <TerminalPane
        info={t}
        focused={o.focused}
        parked={o.parked}
        reserveViewToggle={o.reserveViewToggle}
        paneName={paneOverrides[t.id]?.name ?? act?.name}
        paneState={paneState}
        agentCli={paneOverrides[t.id]?.cli ?? act?.agent_cli}
        paneStateLine={act?.state_line}
        paneCheck={paneCheckOf(act)}
        onRenamed={(name) => notePaneOverride(t.id, { name: name || undefined })}
        onLaunched={(cli) => notePaneOverride(t.id, { cli })}
        onLaunchWithCapabilities={(cli, tools, account) => launchWithTools(t, cli, tools, account)}
        onOpenedPane={adoptPane}
        onAdoptToCode={o.reserveViewToggle ? () => adoptTerminalToCode(t.id) : undefined}
        liveAccounts={livePaneAccounts(t, act)}
        paneLimit={paneLimitOf(act)}
        paneResumeFailed={resumeFailedOf(act)}
        paneSignInNeeded={signInNeededOf(act)}
        paneSignedIn={signedInOf(act)}
        onFocus={() => bringToFront(t.id)}
        onClose={o.onClose}
        onWriterReady={(w) => registerWriter(t.id, w)}
        onOutput={views[t.id] === "chat" ? (chunk) => noteTermOutput(t.id, chunk) : undefined}
        models={models}
        aiClis={aiClis}
        aiClisState={aiClisState}
        onRetryAiClis={readAiClis}
        skills={skills}
        otherTerminals={terminals.map((x) => ({
          id: x.id,
          shell: x.shell,
          cwd: x.cwd,
        }))}
      />
    );
  };

  const renderPaneRef = useRef(renderTerminalPane);
  renderPaneRef.current = renderTerminalPane;
  const codeTerminalApi: SessionTerminalApi = useMemo(
    () => ({
      find: (id) => terminals.find((t) => t.id === id && t.alive !== false) ?? null,
      open: (cwd) => addTerminal(cwd, undefined, true),
      render: (info, { parked, onClose }) =>
        renderPaneRef.current(info, {
          focused: !parked && buildView === "code",
          parked: parked || buildView !== "code",
          reserveViewToggle: false,
          onClose,
        }),
      close: (id) => closeTerminal(id),
    }),
    [terminals, addTerminal, closeTerminal, buildView],
  );

  if (movedTo) {
    // An old session link on its way to Chat › Code: say so for the one
    // frame it takes, never the terminals it did not ask for.
    return (
      <PageShell>
        <p data-testid="build-moved" className="text-[13px] text-zinc-500">
          Opening the {CODING_SESSION} in {CODING_SESSIONS_PLACE}…
        </p>
      </PageShell>
    );
  }

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="Build"
          // v1.409.0: the switch in the header's empty centre — Code (the
          // real Claude Code / Codex in a window) | Terminal (today's page).
          center={
            <ViewSwitch
              views={BUILD_VIEWS}
              value={buildView}
              onChange={chooseView}
              label="Code or terminal"
              prefix="build-view"
            />
          }
          // v1.406.0 (part 1): the terminals; the coding sessions are
          // behind the chat page's Chat | Code switch.
          subtitle={
            buildView === "code"
              ? "Claude Code, Codex, Pi or OpenCode, running for real with their own tools, settings and saved conversations. Iron Jarvis shows what they do and asks you whenever they ask."
              : `Live terminals on this PC. Press New terminal to open one, or pick a project folder and open a terminal in it. ${CODING_SESSIONS_LIST}, where Jarvis writes the code, are in ${CODING_SESSIONS_PLACE}.`
          }
          actions={
                buildView === "code" ? undefined : <>
                  {/* v1.329.0 (calm chat wave 8): a quiet sentence-case label and a
                      borderless select that fills on hover, like the rail's own
                      footer, not a boxed field under an uppercase caption.
                      v1.370.2: below xl the WORD hides (a screen reader still
                      reads it) so the controls fit beside the centred switch
                      at 1024 px instead of wrapping onto a second line. */}
                  <label className="flex items-center gap-1.5 text-[13px] text-zinc-500">
                    <SquareTerminal size={14} className="text-zinc-500" />
                    <span className="sr-only xl:not-sr-only">Shell</span>
                  </label>
                  <select
                    aria-label="Shell"
                    data-testid="header-shell"
                    value={shell}
                    onChange={(e) => setShell(e.target.value)}
                    disabled={shells.length === 0}
                    className="h-8 w-auto cursor-pointer rounded-lg border-0 bg-transparent pl-2 pr-1 text-[13px] text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    {shells.length === 0 && <option value="">default</option>}
                    {shells.map((s) => (
                      <option key={s.name} value={s.name} title={s.store ? STORE_SHELL_TITLE : undefined}>
                        {shellLabel(s)}
                      </option>
                    ))}
                  </select>
                  {/* v1.329.0 (calm chat): a quiet ghost, not a glowing accent
                      slab; wave 8 dropped its hairline box too, so it reads like
                      the rail's own "New terminal" and fills only on hover. */}
                  <button
                    type="button"
                    data-testid="header-new-terminal"
                    onClick={() => addTerminal(newFolder)}
                    disabled={busy}
                    className="inline-flex h-8 items-center gap-1.5 rounded-lg px-2.5 text-[13px] text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    {busy ? (
                      <Loader2 size={14} className="animate-spin" />
                    ) : (
                      <Plus size={14} />
                    )}
                    New terminal
                  </button>
                </>
          }
        />
      </Reveal>

      {/* Keep both BuildCodeView (mounted lazily on first visit) and the
          Terminal stage (TerminalPane + PaneChat) mounted across Code <->
          Terminal toggles. Hidden panel uses opacity:0 + clip-path:inset(100%)
          + -z-10 + visibility:hidden + inert so NO descendant (such as a
          terminal layer with explicit visibility:visible) can ever bleed over
          the active view, while preserving real layout boxes for xterm fit. */}
      <div className="relative isolate">
      {codeMounted ? (
        <div
          id="build-view-panel-code"
          role="tabpanel"
          aria-labelledby="build-view-tab-code"
          aria-hidden={buildView !== "code" || undefined}
          inert={buildView !== "code"}
          style={
            buildView === "code"
              ? undefined
              : { visibility: "hidden", opacity: 0, clipPath: "inset(100%)" }
          }
          className={
            buildView === "code"
              ? "relative z-[1]"
              : "pointer-events-none absolute inset-0 -z-10 overflow-hidden opacity-0"
          }
        >
          <BuildCodeView
            active={buildView === "code"}
            initialSession={codeLink.id}
            linkSeq={codeLink.seq}
            startFolder={handoff?.folder ?? newFolder}
            handoffFolder={handoff?.folder ?? null}
            handoffSeq={handoff?.seq ?? 0}
            onSessionChange={noteCodeSession}
            onOpenedTerminal={showOpenedTerminal}
            terminal={codeTerminalApi}
          />
        </div>
      ) : null}

      <div
        data-testid="build-view-panel-terminal"
        aria-hidden={buildView !== "terminal" || undefined}
        inert={buildView !== "terminal"}
        style={
          buildView === "terminal"
            ? undefined
            : { visibility: "hidden", opacity: 0, clipPath: "inset(100%)" }
        }
        className={
          buildView === "terminal"
            ? "relative z-[1] space-y-6"
            : "pointer-events-none absolute inset-0 -z-10 space-y-6 overflow-hidden opacity-0"
        }
      >

      {/* v1.445.0 (ease-of-use review, item 11): the subtitle (behind the
          title, a hover popover that cannot hold a link) names Chat › Code;
          this is that mention as a real link, one quiet line. */}
      {buildView === "terminal" ? (
      <p data-testid="build-to-chat-code" className="-mt-2 text-[12px] text-zinc-500">
        {TO_CHAT_CODE_LEAD}{" "}
        <Link
          href={CODE_VIEW_LINK}
          className="rounded-sm text-zinc-400 underline decoration-white/20 underline-offset-2 transition-colors hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
        >
          {CODING_SESSIONS_PLACE}
        </Link>
        .
      </p>
      ) : null}

      {buildView === "terminal" && offline && (
        <Reveal>
          <OfflineHint detail="Terminals and the directory tree both need it running." />
        </Reveal>
      )}
      {/* v1.329.0 (calm chat): one plain line in the danger tone, never a
          red bordered card. The daemon's own words carry the path. */}
      {buildView === "terminal" && loadFailure && (
        <Reveal>
          <LoadFailedLine
            thing={TERMINALS_THING}
            error={loadFailure}
            testId="build-load-failed"
            className="text-[13px] text-zinc-400"
            onRetry={() => {
              if (terminalsRef.current.length === 0) setLoading(true);
              setLoadFailure(null);
              setLoadKey((k) => k + 1);
            }}
          />
        </Reveal>
      )}
      {buildView === "terminal" && error && (
        <Reveal>
          <p
            role="alert"
            data-testid="build-error"
            className="break-words text-[13px] text-tone-danger"
          >
            {error}
          </p>
        </Reveal>
      )}

      {buildView === "terminal" && codeOffer && (
        <Reveal>
          <div data-testid="build-code-offer" className="flex flex-wrap items-center gap-2 text-[13px] text-zinc-400">
            <span>{codeViewOfferWords(codeOffer)}</span>
            <button
              type="button"
              data-testid="build-open-in-code"
              onClick={() => void openInCodeView(codeOffer.paneId)}
              className="inline-flex h-7 items-center gap-1.5 rounded-lg px-2 text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
            >
              <Code2 size={13} aria-hidden="true" />
              {OPEN_IN_CODE_VIEW}
            </button>
            {offerNote ? (
              <span role="alert" data-testid="build-code-offer-note" className="text-tone-danger">
                {offerNote}
              </span>
            ) : null}
          </div>
        </Reveal>
      )}

      <div>
        <div className="flex flex-col gap-5 lg:flex-row">
          {/* THE RAIL (v1.218.0) — Build's spine. Every pane in one column with
              its live state; clicking one brings it into focus in the workspace
              beside it. */}
          {/* v1.315.0 (phone): the rail's full height applied at EVERY width,
              so at 390 px the first screen was an empty PANES column and the
              stage sat a screen below. Below lg the rail is now capped
              (max-h-56; PaneRail's own list scrolls inside it); the full
              height — minus the demo strip, like every full-height module —
              is lg-only. Layout only: no terminal behaviour changes. */}
          {buildView === "terminal" && !loading && (() => {
            const rail = (
              <PaneRail
                panes={railPanes}
                focusedId={activeId}
                onFocus={(id) => {
                  bringToFront(id);
                  // The phone drawer gets out of the way (the wide sidebar
                  // has no close; nothing happens there).
                  if (listSlot) closeChatSlot();
                }}
                onClose={(id) => setPendingClose(id)}
                onRename={renamePane}
                onNew={() => addTerminal(newFolder)}
                busy={busy}
                reopening={restoringIds.length}
                restoreFailed={restoreFailed ? restoreFailedWords(restoreFailed) : undefined}
                notReopened={notReopenedList}
              />
            );
            return listSlot ? (
              createPortal(
                <div data-testid="build-rail-in-sidebar" className="flex min-h-0 flex-1 flex-col">
                  {rail}
                </div>,
                listSlot,
              )
            ) : (
              <div
                data-testid="build-rail-in-page"
                className="flex w-full max-h-56 shrink-0 flex-col lg:w-56 lg:max-h-none lg:h-[calc(100vh-12rem-var(--ij-strip-h,0px))] lg:min-h-[480px] xl:w-64"
              >
                {rail}
              </div>
            );
          })()}

          {/* The workspace: one box that every pane fills, with the focused
              one visible. */}
          <div className="min-w-0 flex-1">
            {loading ? (
              <Card>
                <Spinner label="Opening your terminals…" />
              </Card>
            ) : (
              <div
                ref={stageRef}
                data-testid="build-stage"
                className="relative w-full overflow-hidden rounded-2xl border border-white/[0.06] bg-ink-900/40"
                // v1.315.0: subtracts the demo strip like the rail beside it
                // (they must end on the same line at lg); 480 px floor kept
                // at every width.
                style={{ height: "calc(100vh - 12rem - var(--ij-strip-h, 0px))", minHeight: 480 }}
              >
                {/* v1.313.0: the stage is a recessed THEME panel (ink-900), not
                    bg-black — black is the one neutral the themes do not remap,
                    so on Daylight it was a grey slab. The panes' own terminal
                    colours are untouched. */}
                {/* v1.406.0 (part 6 follow-up): the panes are still being
                    reopened after a restart (all of them, or the one a
                    `?focus=` link asked for) — one quiet line, never the
                    "No terminals yet" door. */}
                {(waitingForFocus || (terminals.length === 0 && restoringIds.length > 0)) && (
                  <div
                    role="status"
                    aria-live="polite"
                    data-testid="build-reopening"
                    className="absolute inset-0 z-[3] grid place-items-center px-4 text-sm text-zinc-400"
                  >
                    {reopeningWords(waitingForFocus ? 1 : restoringIds.length)}
                  </div>
                )}
                {terminals.length === 0 ? (
                  restoringIds.length > 0 ? null : (
                  // v1.314.0 (UX wave 2): the biggest thing on a fresh Build
                  // page was this stage holding one grey line and no button.
                  // It now teaches and offers the SAME door as the header —
                  // addTerminal(newFolder), the one code path. The phrase
                  // "No terminals yet" is kept (a review test matches it).
                  <div className="grid h-full place-items-center px-4">
                    <div className="flex flex-col items-center gap-3">
                    {restoreFailed && (
                      // v1.418.1: the daemon gave up reopening the panes from
                      // before the restart — one quiet line, then the door.
                      // (Third plan TM3: each one's Try again / Close is in
                      // the list of terminals beside it.)
                      <p
                        role="status"
                        data-testid="build-restore-failed"
                        className="max-w-md text-center text-meta text-zinc-500"
                      >
                        {restoreFailedWords(restoreFailed)}
                      </p>
                    )}
                    <Empty
                      icon={<SquareTerminal size={26} />}
                      title="No terminals yet"
                      action={{ label: "New terminal", onClick: () => void addTerminal(newFolder), disabled: busy }}
                    >
                      {newFolder
                        ? `A terminal is a command line on this PC. A new one opens in ${newFolder}.`
                        : "A terminal is a command line on this PC. Open one here, or pick a project folder first to start in it."}
                    </Empty>
                    </div>
                  </div>
                  )
                ) : (
                  terminals.map((t) => {
                    // A pane with no cwd can't ground a chat — force terminal
                    // view even if a stale "chat" key survives in storage.
                    const view: PaneView = t.cwd ? (views[t.id] ?? "terminal") : "terminal";
                    // Toggle badges (v1.212.0): the HIDDEN layer's progress,
                    // painted on the button that would reveal it. Chat side
                    // only while the chat is hidden — an approval waiting
                    // OUTRANKS mere streaming (it blocks the turn for up to
                    // 180s and needs the user). Terminal side only while the
                    // chat is showing and unseen output arrived.
                    const status = chatStatus[t.id];
                    const chatBadge =
                      view !== "chat" && status
                        ? status.approval
                          ? ("approval" as const)
                          : status.streaming
                            ? ("streaming" as const)
                            : null
                        : null;
                    const chatBadgeText =
                      chatBadge === "approval"
                        ? "Approval waiting in chat"
                        : chatBadge === "streaming"
                          ? "Chat is working"
                          : null;
                    const termBadge = view === "chat" && !!unseenTermOutput[t.id];
                    // Peek strip (v1.213.0): ONE slim line at the pane's
                    // bottom edge showing the HIDDEN view's live activity,
                    // clickable to flip. Renders only when it has something
                    // TRUE to say (server truth: a status the chat actually
                    // reported, bytes the terminal actually printed) — never
                    // an empty husk, never a synthesized "probably working".
                    // Suppressed under the pendingClose confirm (z-30 — the
                    // strip is z-20 anyway, but a clickable flip under a
                    // modal asking "close this pane?" is noise).
                    const chatPeek =
                      view !== "chat" &&
                      pendingClose !== t.id &&
                      status &&
                      (status.approval || status.streaming)
                        ? status.approval
                          ? {
                              amber: true,
                              text: "Approval needed — click to answer",
                            }
                          : {
                              amber: false,
                              // Precedence mirrors what the chat itself shows:
                              // a running tool row beats the token text.
                              text: status.tool
                                ? `Chat: ${status.tool}…`
                                : status.textTail
                                  ? `Chat: ${status.textTail}`
                                  : "Chat: working…",
                            }
                        : null;
                    const peek = termPeek[t.id];
                    const termPeekLine =
                      view === "chat" &&
                      pendingClose !== t.id &&
                      peek &&
                      peek.lastLine &&
                      (unseenTermOutput[t.id] ||
                        Date.now() - (termPeekAt.current[t.id] ?? peek.at) <
                          TERM_PEEK_QUIET_MS)
                        ? peek.lastLine
                        : null;
                    // RAIL: every pane fills the SAME box and only the focused
                    // one is visible. Not `display:none` and not an unmount —
                    // both are forbidden here for the reason v1.190.0 records:
                    // a terminal whose holder has no size wraps its replay into
                    // a default-sized buffer that no later fit can re-wrap, so
                    // a hidden pane must keep a real box. `visibility` also
                    // takes the hidden panes out of hit-testing and focus, so
                    // they cannot sit invisibly over the live one.
                    // v1.248.0: the hidden panes' TERMINALS also park in the
                    // paneHost lot (TerminalPane `parked`), so only the focused
                    // one renders or holds a GPU context; this box keeps its
                    // size, so an unpark fits to the real width.
                    return (
                      <div
                        key={t.id}
                        data-testid={`rail-pane-${t.id}`}
                        className="absolute inset-0"
                        style={{
                          visibility: buildView === "terminal" && activeId === t.id ? "visible" : "hidden",
                          zIndex: buildView === "terminal" && activeId === t.id ? 2 : 1,
                        }}
                      >
                        <div className="relative h-full w-full">
                          {/* Terminal layer — ALWAYS mounted. Flipping to chat
                              hides it with visibility (NEVER display:none and
                              never an unmount): the PTY, its WebSocket, and the
                              scrollback all live inside TerminalPane, and
                              visibility keeps the holder's real box so the
                              v1.190.0 fit-before-connect + ResizeObserver
                              machinery measures true dimensions even while
                              hidden. display:none would zero the holder — a
                              (re)connect replay then wraps into a default-sized
                              buffer that no later fit can re-wrap. */}
                          <div
                            data-testid={`term-layer-${t.id}`}
                            className="h-full w-full"
                            style={{ visibility: view === "chat" ? "hidden" : "visible" }}
                          >
                            {renderTerminalPane(t, {
                              focused: buildView === "terminal" && focusedId === t.id && view !== "chat",
                              parked: buildView !== "terminal" || activeId !== t.id || view === "chat",
                              reserveViewToggle: true,
                              onClose: () => setPendingClose(t.id),
                            })}
                          </div>

                          {/* Chat layer — same box, chat grounded in this
                              pane's folder. The pane (not the view) stays the
                              unit of focus, so the Files tab keeps following
                              this cwd. SYMMETRIC with the terminal layer:
                              mounted LAZILY on the first flip to chat, then
                              NEVER unmounted — only hidden via visibility
                              (never display:none, never an unmount). PaneChat
                              owns an in-flight turn's stream and saves;
                              unmounting it mid-turn leaves the turn finishing
                              in a dead closure whose late last-write-wins save
                              can erase a newer turn, or orphans the first
                              exchange if a remount races the CREATE save.
                              visibility:hidden also drops the hidden layer out
                              of hit-testing, focus, and scrolling, so it can't
                              sit invisibly over the terminal and steal input. */}
                          {(view === "chat" || chatOpened[t.id]) && (
                            <div
                              data-testid={`chat-layer-${t.id}`}
                              style={{ visibility: view === "chat" ? "visible" : "hidden" }}
                              className={`absolute inset-0 z-10 flex flex-col overflow-hidden rounded-2xl border bg-ink-900 transition-colors ${paneFrameClass(focusedId === t.id)}`}
                            >
                              <header
                                className={`flex shrink-0 items-center gap-2 border-b border-white/[0.06] bg-ink-900/60 px-3 py-2`}
                              >
                                <MessageSquare
                                  size={13}
                                  className={focusedId === t.id ? "text-accent" : "text-zinc-500"}
                                />
                                <span className="shrink-0 font-mono text-[11px] font-semibold text-zinc-200">
                                  chat
                                </span>
                                <span
                                  className="min-w-0 flex-1 truncate font-mono text-[11px] text-zinc-500"
                                  title={t.cwd}
                                >
                                  {t.cwd}
                                </span>
                                {/* The Terminal ⇄ Chat toggle sits over this
                                    slot, in the header row (v1.329.0), never
                                    over the conversation below. */}
                                <span
                                  aria-hidden="true"
                                  data-testid="pane-toggle-slot"
                                  className={PANE_TOGGLE_SLOT}
                                />
                                <button
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    setPendingClose(t.id);
                                  }}
                                  title="Close terminal"
                                  className="grid h-5 w-5 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-tone-danger/15 hover:text-tone-danger"
                                >
                                  <X size={13} />
                                </button>
                              </header>
                              <div className="min-h-0 flex-1">
                                <PaneChat
                                  paneId={t.id}
                                  cwd={t.cwd}
                                  onRunCommand={(cmd) => runInPane(t.id, cmd)}
                                  onStatus={(s) => reportChatStatus(t.id, s)}
                                />
                              </div>
                            </div>
                          )}

                          {/* Terminal ⇄ Chat toggle. v1.329.0: it sits IN the
                              header row, over the empty slot both headers keep
                              just left of their close button
                              (components/terminal/paneViewToggle.ts). Below the
                              header it covered the side chat's right-aligned
                              bubble. ONE element of buttons, so the focus stays
                              on it when the view flips. */}
                          <div
                            data-testid={`pane-view-toggle-${t.id}`}
                            className={`${PANE_TOGGLE_PLACE} z-20 flex items-center gap-0.5 rounded-lg p-0.5`}
                          >
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                setPaneView(t.id, "terminal");
                              }}
                              title={
                                termBadge
                                  ? "Terminal view — New terminal output"
                                  : "Terminal view"
                              }
                              aria-label={
                                termBadge
                                  ? `Terminal view for ${t.id} — New terminal output`
                                  : `Terminal view for ${t.id}`
                              }
                              aria-pressed={view === "terminal"}
                              className={`relative grid h-5 w-5 place-items-center rounded-md transition-colors ${
                                view === "terminal"
                                  ? "bg-accent/15 text-accent"
                                  : "text-zinc-500 hover:bg-accent/15 hover:text-accent-soft"
                              }`}
                            >
                              <SquareTerminal size={12} />
                              {termBadge ? (
                                <span
                                  data-testid={`pane-term-badge-${t.id}`}
                                  aria-hidden
                                  className="absolute -right-0.5 -top-0.5 h-1.5 w-1.5 rounded-full bg-accent shadow-glow-sm"
                                />
                              ) : null}
                            </button>
                            <button
                              type="button"
                              disabled={!t.cwd}
                              onClick={(e) => {
                                e.stopPropagation();
                                if (t.cwd) setPaneView(t.id, "chat");
                              }}
                              title={
                                !t.cwd
                                  ? "Chat needs a working folder — this terminal has no cwd"
                                  : chatBadgeText
                                    ? `Chat view — ${chatBadgeText}`
                                    : "Chat view — talk to an agent grounded in this terminal's folder"
                              }
                              aria-label={
                                chatBadgeText
                                  ? `Chat view for ${t.id} — ${chatBadgeText}`
                                  : `Chat view for ${t.id}`
                              }
                              aria-pressed={view === "chat"}
                              className={`relative grid h-5 w-5 place-items-center rounded-md transition-colors disabled:cursor-not-allowed disabled:opacity-40 ${
                                view === "chat"
                                  ? "bg-accent/15 text-accent"
                                  : "text-zinc-500 hover:bg-accent/15 hover:text-accent-soft"
                              }`}
                            >
                              <MessageSquare size={12} />
                              {/* Amber pulse = an approval is WAITING; accent
                                  pulse = the chat is streaming a turn. */}
                              {chatBadge ? (
                                <span
                                  data-testid={`pane-chat-badge-${t.id}`}
                                  aria-hidden
                                  className={`absolute -right-0.5 -top-0.5 h-1.5 w-1.5 animate-pulse rounded-full ${
                                    chatBadge === "approval"
                                      ? "bg-tone-warn"
                                      : "bg-accent"
                                  }`}
                                />
                              ) : null}
                            </button>
                          </div>

                          {/* LIVE PEEK STRIP (v1.213.0) — the hidden view's
                              activity as one slim line at the bottom edge,
                              above both layers (z-20; the visibility-hidden
                              layer is out of hit-testing anyway) and BELOW
                              the pendingClose confirm (z-30 — also gated out
                              above). Renders ONLY with something true to say;
                              clicking flips to the view doing the talking. */}
                          {chatPeek ? (
                            <button
                              type="button"
                              data-testid={`pane-peek-${t.id}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                setPaneView(t.id, "chat");
                              }}
                              title="Open the chat"
                              className={`absolute inset-x-0 bottom-0 z-20 truncate rounded-b-2xl border-t px-3 py-1 text-left text-[11px] backdrop-blur transition-colors ${
                                chatPeek.amber
                                  ? // v1.329.0: an opaque theme surface with the
                                    // warn ink, not a see-through tint. The strip
                                    // lies over the terminal canvas, which stays
                                    // dark in every theme; a tint over it read
                                    // dark-on-dark in Daylight.
                                    "border-tone-warn/40 bg-ink-900/85 text-tone-warn hover:bg-tone-warn/[0.12]"
                                  : "border-white/10 bg-ink-900/85 text-zinc-300 hover:bg-accent/15 hover:text-accent-soft"
                              }`}
                            >
                              {chatPeek.text}
                            </button>
                          ) : termPeekLine ? (
                            <button
                              type="button"
                              data-testid={`pane-peek-${t.id}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                setPaneView(t.id, "terminal");
                              }}
                              title="Open the terminal"
                              className="absolute inset-x-0 bottom-0 z-20 truncate rounded-b-2xl border-t border-white/10 bg-ink-900/85 px-3 py-1 text-left font-mono text-[11px] text-zinc-300 backdrop-blur transition-colors hover:bg-accent/15 hover:text-accent-soft"
                            >
                              {termPeekLine}
                            </button>
                          ) : null}

                          {pendingClose === t.id && (
                            <div className="absolute inset-0 z-30 grid place-items-center rounded-2xl bg-black/70 backdrop-blur-sm">
                              <div className="w-[min(20rem,90%)] rounded-2xl border border-white/10 bg-ink-850/95 p-5 text-center shadow-card">
                                <div className="text-sm font-semibold text-zinc-100">
                                  Close this terminal?
                                </div>
                                <p className="mt-1 break-all text-[12px] text-zinc-500">
                                  Ends the live shell session in {t.cwd}.
                                </p>
                                <div className="mt-4 flex items-center justify-center gap-2">
                                  {/* v1.356.0 (G80): the bordered look, on
                                      purpose — this confirm card is a
                                      deliberately boxed dialog beside a
                                      bordered Cancel (calm is the default). */}
                                  <ConfirmButton
                                    variant="bordered"
                                    onConfirm={() => {
                                      closeTerminal(t.id);
                                      setPendingClose(null);
                                    }}
                                    label="Close terminal"
                                    confirmLabel="Confirm close"
                                    title="End this shell session"
                                  />
                                  <button
                                    type="button"
                                    onClick={() => setPendingClose(null)}
                                    className="btn-ghost py-1 text-xs"
                                  >
                                    Cancel
                                  </button>
                                </div>
                              </div>
                            </div>
                          )}
                        </div>
                      </div>
                    );
                  })
                )}
              </div>
            )}
          </div>

          {/* Directory tree (right). Collapsing it shrinks the WHOLE column so
              the terminals workspace gets the freed horizontal space. */}
          <div
            className={`w-full shrink-0 transition-[width] duration-200 ${
              treeCollapsed ? "lg:w-11" : "lg:w-80 xl:w-96"
            }`}
          >
            <div className="lg:sticky lg:top-0 lg:h-[calc(100vh-9rem-var(--ij-strip-h,0px))]">
              {treeCollapsed ? (
                <button
                  type="button"
                  onClick={() => changeTreeCollapsed(false)}
                  title="Show panel"
                  aria-label="Show panel"
                  className="flex w-full items-center justify-center gap-2 rounded-[10px] py-2 text-[12px] text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 lg:h-full lg:flex-col lg:justify-start lg:py-3"
                >
                  <PanelLeftOpen size={16} />
                  <span className="lg:hidden">Show panel</span>
                </button>
              ) : (
                <div className="flex h-full flex-col gap-2">
                  {/* Folders (picker) / Files (live folder contents).
                      v1.329.0 (calm chat): plain text tabs like the chat top
                      bar's, the open one in ink and the other muted; no box,
                      no accent chip. Arrow keys move between them. */}
                  <div className="flex shrink-0 items-center gap-2 px-1">
                    <div
                      role="tablist"
                      aria-label="Folders and files"
                      data-testid="build-panel-tabs"
                      className="flex min-w-0 flex-1 items-center gap-2"
                    >
                      {BUILD_PANEL_TABS.map((tab) => {
                        const selected = treeTab === tab.value;
                        return (
                          <button
                            key={tab.value}
                            type="button"
                            role="tab"
                            id={`build-tab-${tab.value}`}
                            aria-selected={selected}
                            aria-controls="build-panel-body"
                            tabIndex={selected ? 0 : -1}
                            onClick={() => chooseTab(tab.value)}
                            onKeyDown={(e) => {
                              if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
                              e.preventDefault();
                              const tabs = Array.from(
                                e.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>(
                                  '[role="tab"]',
                                ) ?? [],
                              );
                              const i = tabs.indexOf(e.currentTarget);
                              const step = e.key === "ArrowRight" ? 1 : -1;
                              tabs[(i + step + tabs.length) % tabs.length]?.focus();
                            }}
                            className={`rounded-md px-1.5 py-1 text-[13px] transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
                              selected
                                ? "font-medium text-zinc-100"
                                : "text-zinc-500 hover:text-zinc-200"
                            }`}
                          >
                            {tab.label}
                          </button>
                        );
                      })}
                    </div>
                    <button
                      type="button"
                      onClick={() => changeTreeCollapsed(true)}
                      title="Collapse panel"
                      aria-label="Collapse panel"
                      className="ml-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
                    >
                      <PanelRightClose size={14} />
                    </button>
                  </div>

                  <div
                    id="build-panel-body"
                    role="tabpanel"
                    aria-labelledby={`build-tab-${treeTab}`}
                    className="min-h-0 flex-1 px-2"
                  >
                    {/* v1.329.0 (calm chat wave 6): the CALM picker and file
                        list, the same look the chat's project drawer draws,
                        so one file browser has one look across the app. No
                        card; the terminal stage beside it stays dark. */}
                    {treeTab === "folders" ? (
                      <DirectoryTree
                        variant="calm"
                        selectedPath={selectedPath}
                        onSelect={pickFolder}
                        onOpenTerminal={(p) => addTerminal(p)}
                        onCollapse={() => changeTreeCollapsed(true)}
                        // v1.315.0: the tab bar above already has THE collapse
                        // button, and Build opens on the user's projects.
                        hideHeaderCollapse
                        showProjects
                      />
                    ) : (
                      <FilesPanel
                        variant="calm"
                        folder={focusedFolder}
                        onOpenTerminal={(p) => addTerminal(p)}
                        noFolderText="Focus a terminal to see the files in its folder, or pick a folder in the Folders tab."
                      />
                    )}
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
      </div>
      </div>
    </PageShell>
  );
}
