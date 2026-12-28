"use client";

/**
 * The IJ HARNESS view (v1.369.0, plan Phase 6) — the screen for the Phase 4
 * session backend: the left pane (New session, sessions grouped by folder,
 * the live Terminals), the session in the middle (HarnessSession) and its
 * panes on the right (HarnessPanes). v1.406.0 (part 1): it is the chat
 * page's CODE view (components/harness/CodeView, lib/chatSurface); Build
 * keeps only the terminals.
 *
 * The open session lives in the URL (`/chat?view=code&session=<id>` — the
 * stable address the bell, the desktop toast and the Activity rows open,
 * lib/buildLinks) and in this window's memory, so the view comes back to
 * it. The list is polled only while the window is visible (no event fires
 * when a session changes). v1.406.0: the list itself goes into the app
 * sidebar's slot when one is given (`listSlot`) — where the chat page's own
 * list goes in the Chat view — else it is this view's left pane.
 *
 * v1.406.0 part 7: TWO SESSIONS SIDE BY SIDE (lib/codeSplit). A row's "Open
 * beside" (or Shift+Enter, or dragging the row to the right edge) opens a
 * second session in a column beside the first (`&beside=<id>` in the
 * address). Each column is a whole HarnessSession — its own box, cards,
 * Stop, plan and receipts — with a small header (its name, ×). The panes on
 * the right are the FOCUSED column's (one shared column: at 1440 px two
 * sets of panes would leave each conversation ~250 px), and its header says
 * whose they are. Keys belong to the focused column only. Below
 * `SPLIT_MIN_WIDTH` a split shows ONE column with a tab per session; the
 * other stays mounted (hidden + inert) so its reply streams on.
 */

import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent } from "react";
import { createPortal } from "react-dom";
import { Columns2, X } from "lucide-react";
import { HarnessSidebar } from "@/components/harness/HarnessSidebar";
import { HarnessSession, type FirstMessage } from "@/components/harness/HarnessSession";
import {
  HarnessStartComposer,
  startCreateBody,
  type StartAgain,
  type StartRequest,
  type StartSeed,
} from "@/components/harness/HarnessStartComposer";
import { TonightList } from "@/components/harness/TonightList";
import { LastNightList } from "@/components/harness/LastNightList";
import { choosePaneNext, type SessionTerminalApi } from "@/components/harness/HarnessPanes";
import type { RailPane } from "@/components/terminal/PaneRail";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { ApiError } from "@/lib/api";
import { BUILD_SESSION_EVENT, sessionOfEvent } from "@/lib/buildLinks";
import type { BranchDraft } from "@/lib/buildNext";
import { useHarnessKeys } from "@/lib/harnessKeys";
import { clearCodingStart, peekCodingStart } from "@/lib/codingStart";
import { cachedFolders, dropEndedTurns, keepFolders, keepView, viewFor } from "@/lib/turnCache";
// v1.426.0 (Wave 6 lane B, E5): a folder's defaults for new sessions.
import { useModels } from "@/lib/useModels";
import { modelRowName } from "@/lib/onboarding";
import { friendlyModelName } from "@/lib/friendlyModelName";
import { FOLDER_POSTURES, codeDefaultsWords, type CodeDefaults } from "@/lib/folderDefaults";
import type { PermissionMode } from "@/lib/permissionLevels";
import { sealedRefusal, type RoomAsk } from "@/lib/sealedRoom";
import {
  ONE,
  SESSION_DRAG_TYPE,
  SPLIT_COLUMN_ATTR,
  SPLIT_QUERY,
  closeSide,
  dropSession,
  focusSide,
  focusedSession,
  keepSplit,
  openBeside,
  openSession,
  rememberedSplit,
  splitFromSearch,
  writeSplitToAddress,
  type CodeSplit,
  type SplitSide,
} from "@/lib/codeSplit";
import {
  LAST_SESSION_KEY,
  archiveSession,
  createSession,
  deleteSession,
  listArchivedSessions,
  listSessionsWithRoot,
  patchSession,
  renameFolder,
  unarchiveSession,
  type BuildFolder,
  type BuildSessionView,
} from "@/lib/buildSessions";

/** v1.417.0 (C2.1): is the session list the same as the one on screen?
 *  (Plain data read off the daemon: a structural compare.) */
export function sameFolders(a: readonly BuildFolder[] | null, b: readonly BuildFolder[] | null): boolean {
  if (a === b) return true;
  if (!a || !b || a.length !== b.length) return false;
  try {
    return JSON.stringify(a) === JSON.stringify(b);
  } catch {
    return false;
  }
}

/** How often the session list is read while the window is visible. */
export const SESSION_LIST_POLL_MS = 4000;

/** v1.406.0 part 7: the words over the shared pane column. */
export const PANES_FOR_PREFIX = "Views for";

function readLastSession(): string | null {
  try {
    return window.localStorage.getItem(LAST_SESSION_KEY);
  } catch {
    return null;
  }
}

function writeLastSession(id: string | null): void {
  try {
    if (id) window.localStorage.setItem(LAST_SESSION_KEY, id);
    else window.localStorage.removeItem(LAST_SESSION_KEY);
  } catch {
    /* the URL still holds it */
  }
}

/** Does the window have room for two columns? (No `matchMedia`: assume so.) */
function wideNow(): boolean {
  try {
    return typeof window === "undefined" || !window.matchMedia ? true : window.matchMedia(SPLIT_QUERY).matches;
  } catch {
    return true;
  }
}

/** v1.406.0 part 7: is the window wide enough for two columns? */
function useSplitRoom(): boolean {
  const [wide, setWide] = useState(wideNow);
  useEffect(() => {
    let mq: MediaQueryList | null = null;
    try {
      mq = window.matchMedia ? window.matchMedia(SPLIT_QUERY) : null;
    } catch {
      mq = null;
    }
    if (!mq) return;
    const on = () => setWide(mq!.matches);
    on();
    mq.addEventListener?.("change", on);
    return () => mq!.removeEventListener?.("change", on);
  }, []);
  return wide;
}

/** The split a first frame starts from: the address (its `beside` only with
 *  the session the page was opened with), else this window's split, else
 *  the session this window had open. */
function startingSplit(initialSession: string | null): CodeSplit {
  if (initialSession) {
    let fromAddress: CodeSplit | null = null;
    try {
      fromAddress = splitFromSearch(window.location.search);
    } catch {
      fromAddress = null;
    }
    const right = fromAddress && fromAddress.left === initialSession ? fromAddress.right : null;
    return right && right !== initialSession
      ? { left: initialSession, right, focus: "left" }
      : { left: initialSession, right: null, focus: "left" };
  }
  return rememberedSplit() ?? { left: readLastSession(), right: null, focus: "left" };
}

export function IjHarnessView({
  initialSession,
  nightLink = null,
  terminals,
  onOpenTerminal,
  defaultFolder,
  terminal,
  listSlot = null,
  onListNavigate,
}: {
  /** `?session=<id>` the page was opened with. */
  initialSession: string | null;
  /** v1.399.0 (night shift N2): a link to Last night (`?night=<date>`, the
   *  bell's row, the tray notice) — `n` counts the presses, so a second press
   *  of the same link opens it again. */
  nightLink?: { night: string; n: number } | null;
  terminals: RailPane[];
  /** Open a terminal in the Terminals view (the page's own focus path). */
  onOpenTerminal: (id: string) => void;
  /** Where a new session starts when nothing else is picked. */
  defaultFolder: string | null;
  terminal: SessionTerminalApi;
  /** v1.406.0: the app sidebar's slot (lib/sidebarSlot) — the session list
   *  is portaled there while one is given, else drawn in the view. */
  listSlot?: HTMLElement | null;
  /** A row in the slotted list was followed (the phone drawer closes). */
  onListNavigate?: () => void;
}) {
  // v1.384.0: a RETURN to Build paints the list and the session this window
  // had open at once (lib/turnCache — this window's own memory of them),
  // then reads both again. A first visit waits for the list, as before.
  const [initial] = useState(() => {
    const kept = cachedFolders<{ folders: BuildFolder[]; workRoot: string }>();
    const start = startingSplit(initialSession);
    const wanted = start.left;
    const isKnown = (id: string | null) =>
      !!id && (viewFor(id) !== null || !!kept?.folders.some((f) => f.sessions.some((s) => s.id === id)));
    const known = isKnown(wanted);
    // v1.406.0 part 7: the column beside comes back with the first one (from
    // the address always; from this window's memory while it is known).
    const right = known && start.right && (initialSession || isKnown(start.right)) ? start.right : null;
    const split: CodeSplit = known ? { left: wanted, right, focus: right ? start.focus : "left" } : ONE;
    return { kept, split, start };
  });
  const [folders, setFolders] = useState<BuildFolder[] | null>(initial.kept?.folders ?? null);
  // v1.379.0: where a session with no folder keeps its files (the list says).
  const [workRoot, setWorkRoot] = useState(initial.kept?.workRoot ?? "");
  // 29-b (R4.33): a sealed start's folder card (its room not set up yet).
  const [startRoomAsk, setStartRoomAsk] = useState<RoomAsk | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  // v1.406.0 part 7: the open session(s) — one column, or two side by side.
  const [split, setSplit] = useState<CodeSplit>(initial.split);
  const selected = split.left;
  const front = focusedSession(split);
  const two = !!split.right;
  const wide = useSplitRoom();
  // The first pick (the address, else the session this window had open) is
  // made when the list answers. Until then `selected` is only "not picked
  // yet" and must not be written back: the write ran BEFORE the pick and
  // erased the remembered session, so Build came back to the newest session
  // instead of the one it had open (v1.369.0 review). v1.384.0: a session
  // this window already knows is the pick at once.
  const pickedRef = useRef(initial.split.left !== null);
  const open = useCallback((id: string) => {
    pickedRef.current = true;
    setSplit((s) => openSession(s, id));
  }, []);
  // v1.398.0 (night shift N1): Tonight in the middle instead of a session
  // (this window's memory only; picking a session leaves it). v1.399.0 (N2):
  // or Last night — opened by its row, or by a link to it.
  // v1.418.0 (fix plan C2.6): or "new" — the start composer (New session,
  // a folder's "+", "/clear"): nothing is made on the daemon until Send.
  // v1.426.0 (Wave 6, E2): a request the chat's coding offer carried here
  // (lib/codingStart — this tab's sessionStorage, never an address): the
  // start composer opens with it in the box and the chat's project folder
  // chosen. Nothing is made or sent until the user presses Send. Read once,
  // here; removed once shown (the effect below), so it never fills a later
  // composer. A Last night link wins (it names what the user asked to see).
  const [handed] = useState(() => (nightLink ? null : peekCodingStart()));
  const [middle, setMiddle] = useState<"session" | "tonight" | "night" | "new">(
    nightLink ? "night" : handed ? "new" : "session",
  );
  const [newFolder, setNewFolder] = useState<string | null>(handed?.folder ?? null);
  const [newKey, setNewKey] = useState(0);
  // The session Send just made, its create answer and its first message —
  // handed to that session ONCE (it sends the words; no second read).
  const [first, setFirst] = useState<{ id: string; view: BuildSessionView; message: FirstMessage } | null>(null);
  // v1.418.0 review: New session pressed again while the composer is open
  // (it keeps its words), and what a refused first message hands back to it.
  const [newAgain, setNewAgain] = useState<StartAgain | null>(null);
  const [newSeed, setNewSeed] = useState<StartSeed | null>(
    // v1.426.0 review: a Local only chat's request starts Local only.
    handed
      ? {
          request: { folder: handed.folder ?? "", text: handed.text, files: [], ...(handed.localOnly ? { local_only: true } : {}) },
          problem: "",
        }
      : null,
  );
  useEffect(() => {
    if (handed) clearCodingStart();
  }, [handed]);
  // The request each session the start made was made with (until its first
  // message's turn started or was refused): handed back on a refusal.
  const startedRef = useRef<Map<string, StartRequest>>(new Map());
  const tonight = middle === "tonight";
  const lastNight = middle === "night";
  // v1.418.0 (C2.6): the start composer is in front (New session, or no
  // session to show).
  const composerShown = middle === "new" || (middle === "session" && !selected);
  // v1.418.0 review: what was handed to ONE composer (a refused message's
  // words, a press while it was open) is never handed to a later one — the
  // view showing anything else forgets it.
  useEffect(() => {
    if (composerShown) return;
    setNewSeed(null);
    setNewAgain(null);
  }, [composerShown]);
  const nightPress = nightLink?.n ?? 0;
  useEffect(() => {
    if (nightPress > 0) setMiddle("night");
  }, [nightPress]);
  function openFromNight(id: string, opts?: { changes?: boolean }) {
    // "Changes" opens the task's session on its Changes pane (a live
    // branch's Branch view: the branch's whole diff).
    if (opts?.changes) choosePaneNext("changes");
    setMiddle("session");
    open(id);
    void refresh();
  }

  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  const mountedRef = useRef(true);
  const refreshSeqRef = useRef(0);
  const archivedSeqRef = useRef(0);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      refreshSeqRef.current += 1;
      archivedSeqRef.current += 1;
    };
  }, []);

  const applyInitialPick = useCallback(
    (list: BuildFolder[]) => {
      // A session started before the list answered is already the pick.
      if (pickedRef.current) return;
      const { start } = initial;
      const wanted = start.left;
      const listed = (id: string | null) => !!id && list.some((f) => f.sessions.some((s) => s.id === id));
      // A session from the URL is opened even when the list does not have it
      // yet (it may be archived); a remembered one only while it is listed.
      const pick = initialSession ?? (listed(wanted) ? wanted : null) ?? list[0]?.sessions[0]?.id ?? null;
      const right =
        pick && start.left === pick && start.right && (initialSession || listed(start.right)) ? start.right : null;
      pickedRef.current = true;
      setSplit(pick ? { left: pick, right, focus: right ? start.focus : "left" } : ONE);
    },
    [initial, initialSession],
  );

  const refresh = useCallback(async () => {
    const seq = ++refreshSeqRef.current;
    try {
      const { folders: list, workRoot: root } = await listSessionsWithRoot();
      if (!mountedRef.current || seq !== refreshSeqRef.current) return null;
      // v1.417.0 (C2.1): an answer equal to the list on screen changes
      // nothing — the poll every 4 s used to redraw the whole view (and the
      // session in it) for an unchanged list.
      setFolders((prev) => (sameFolders(prev, list) ? prev : list));
      setWorkRoot(root);
      setListError(null);
      keepFolders({ folders: list, workRoot: root });
      // v1.384.0 review: a kept reply of a session that no longer answers is
      // dropped now, not only when that session is opened again.
      dropEndedTurns(new Set(list.flatMap((f) => f.sessions.filter((s) => s.running).map((s) => s.id))));
      applyInitialPick(list);
      return list;
    } catch (e) {
      if (!mountedRef.current || seq !== refreshSeqRef.current) return null;
      setListError(
        e && typeof e === "object" && "status" in e && (e as { status?: number }).status === 404
          ? "This version of Iron Jarvis has no coding sessions yet."
          : e instanceof Error
            ? e.message
            : String(e),
      );
      return null;
    }
  }, [applyInitialPick]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useVisibleInterval(() => void refresh(), SESSION_LIST_POLL_MS);

  // v1.418.0 (fix plan C2.8): the ARCHIVED sessions — read at mount and
  // after anything that can archive or bring one back (never on the poll).
  // An Iron Jarvis that cannot list them (or any failure) shows no fold.
  const [archived, setArchived] = useState<BuildFolder[] | null>(null);
  const refreshArchived = useCallback(async () => {
    const seq = ++archivedSeqRef.current;
    try {
      const list = await listArchivedSessions();
      if (!mountedRef.current || seq !== archivedSeqRef.current) return;
      setArchived((prev) => (sameFolders(prev, list) ? prev : list));
    } catch {
      if (!mountedRef.current || seq !== archivedSeqRef.current) return;
      setArchived(null);
    }
  }, []);
  useEffect(() => {
    void refreshArchived();
  }, [refreshArchived]);

  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    void refresh();
    void refreshArchived();
  }, [epoch, refresh, refreshArchived]);
  const changed = useCallback(() => {
    void refresh();
    void refreshArchived();
  }, [refresh, refreshArchived]);
  // A session brought back while it is open reads itself again (its
  // archived banner goes).
  const [reread, setReread] = useState<{ id: string; n: number }>({ id: "", n: 0 });
  const bringBack = useCallback(
    async (id: string): Promise<string | null> => {
      try {
        await unarchiveSession(id);
      } catch (e) {
        return e instanceof Error ? e.message : String(e);
      }
      setReread((r) => ({ id, n: r.n + 1 }));
      changed();
      return null;
    },
    [changed],
  );

  // A link to a session pressed while this view is showing (the bell): the
  // page keeps its state on that navigation, so the link announces the
  // session and this view opens it (lib/buildLinks, v1.369.0 review). A
  // session already in one of the two columns is FOCUSED (part 7).
  useEffect(() => {
    const onLink = (e: Event) => {
      const id = sessionOfEvent(e);
      if (!id) return;
      // v1.399.0: the session comes to the front (Tonight / Last night step aside).
      setMiddle("session");
      open(id);
      void refresh();
    };
    window.addEventListener(BUILD_SESSION_EVENT, onLink);
    return () => window.removeEventListener(BUILD_SESSION_EVENT, onLink);
  }, [refresh, open]);

  useEffect(() => {
    if (!pickedRef.current) return;
    writeLastSession(selected);
    keepSplit(split);
    // v1.399.0: Last night in front keeps its own address (a reload opens it).
    if (middle === "night") return;
    writeSplitToAddress(split);
  }, [split, selected, middle]);

  const runningIds = useMemo(
    () => new Set((folders ?? []).flatMap((f) => f.sessions.filter((s) => s.running).map((s) => s.id))),
    [folders],
  );
  // v1.406.0 part 7: a session waiting on the user (its tab or header says
  // so, even while it is the hidden tab of a narrow window).
  const waitingIds = useMemo(
    () => new Set((folders ?? []).flatMap((f) => f.sessions.filter((s) => s.waiting).map((s) => s.id))),
    [folders],
  );
  const titleOf = useCallback(
    (id: string) => {
      for (const f of folders ?? []) {
        const s = f.sessions.find((x) => x.id === id);
        if (s) return s.title || "Session";
      }
      return "Session";
    },
    [folders],
  );
  // v1.412.0: New session starts with NO folder (the user's choice); the
  // folder of the session in front (v1.378.0) — else Build's last folder — is
  // only where "Choose…" opens the folder picker. "In front" is the FOCUSED
  // column's session (v1.406.0 part 7).
  const frontGroup = useMemo(
    () => folders?.find((f) => f.sessions.some((s) => s.id === front)) ?? null,
    [folders, front],
  );
  const frontFolder = frontGroup && !frontGroup.noFolder ? frontGroup.path : null;
  // The last folder a session in front worked in: a New session (no folder)
  // in front still opens the picker where the user just was.
  const [lastFront, setLastFront] = useState<string | null>(null);
  useEffect(() => {
    if (frontFolder) setLastFront(frontFolder);
  }, [frontFolder]);
  const pickFrom = frontFolder ?? lastFront ?? defaultFolder;

  // v1.377.0 (part 2, Phase 6): a session just BRANCHED from a question opens
  // with that question in its box (handed over once, for that session only).
  const [draftFor, setDraftFor] = useState<{ id: string; draft: BranchDraft } | null>(null);
  function openBranched(side: SplitSide, id: string, draft: BranchDraft | null) {
    pickedRef.current = true;
    setDraftFor(draft ? { id, draft } : null);
    // The branch opens in the column it was made from.
    setSplit((s) => openSession(focusSide(s, side), id));
    void refresh();
  }
  // Ctrl+N (lib/harnessKeys): New session in the left pane.
  const [newRequest, setNewRequest] = useState(0);
  // v1.379.0: "/resume" — the caret in the session search.
  const [searchRequest, setSearchRequest] = useState(0);
  useHarnessKeys({ onNew: () => setNewRequest((n) => n + 1) }, () => ({ busy: false, asking: false }));

  // v1.418.0 (fix plan C2.6): the v1.412.0 clean-up of ABANDONED New
  // sessions is gone with its cause — New session no longer makes a server
  // row (the start composer makes one only on Send, with a message in it),
  // so leaving it leaves nothing behind.

  /** v1.418.0 (C2.6): New session, a folder's "+" and "/clear" open the
   *  START COMPOSER (the folder chosen, or none) — nothing is made until the
   *  user sends. */
  function openNew(folder: string): Promise<string | null> {
    // v1.418.0 review: the composer already open keeps what was typed in it
    // (opening it afresh dropped the words and the chosen folder).
    if (composerShown) {
      setNewAgain((a) => ({ n: (a?.n ?? 0) + 1, folder: folder || null }));
      if (middle !== "new") setMiddle("new");
      return Promise.resolve(null);
    }
    setNewFolder(folder || null);
    setNewSeed(null);
    setNewAgain(null);
    setNewKey((k) => k + 1);
    setMiddle("new");
    return Promise.resolve(null);
  }

  /** v1.418.0 review: the first message of a session the start just made was
   *  refused BEFORE its turn started. That session holds nothing, so it is
   *  removed (the daemon's `only_if_empty` guard: anything in it keeps it)
   *  and the user is back at the composer with the words, the chips and the
   *  refusal, as if nothing had been made. */
  function firstRefused(id: string, problem: string) {
    const req = startedRef.current.get(id);
    startedRef.current.delete(id);
    if (!req) return;
    void deleteSession(id, { onlyIfEmpty: true }).then(
      () => void refresh(),
      () => void refresh(), // it holds something (or is gone): it stays as it is
    );
    setFirst((f) => (f && f.id === id ? null : f));
    setSplit((s) => dropSession(s, id));
    setNewFolder(req.folder || null);
    setNewSeed({ request: req, problem });
    setNewAgain(null);
    setNewKey((k) => k + 1);
    setMiddle("new");
  }

  /** v1.418.0 (C2.6): Send in the start composer — ONE create carrying the
   *  folder, branch, model, posture and Local only (v1.437.0: and the
   *  account, the effort, Plan and the team); the create's own answer
   *  is the session's first view (no second read) and the words go to it as
   *  its first message. */
  async function startFromComposer(req: StartRequest): Promise<string | null> {
    let made: BuildSessionView | null;
    setStartRoomAsk(null);
    try {
      made = await createSession(req.folder, startCreateBody(req));
    } catch (e) {
      // 29-b: a sealed start in a folder whose room is not set up shows the
      // folder's card in the box.
      const refused = req.sealed ? sealedRefusal(e) : null;
      if (refused?.ask) setStartRoomAsk(refused.ask);
      return refused?.words ?? (e instanceof Error ? e.message : String(e));
    }
    if (!made) return "The session could not be started.";
    keepView(made.id, made);
    startedRef.current.set(made.id, req);
    // v1.437.0: the box's "Try on…" picks ride the first message; Phase 3 "@" files too.
    setFirst({
      id: made.id,
      view: made,
      message: {
        text: req.text,
        files: req.files,
        ...(req.atFiles?.length ? { atFiles: req.atFiles } : {}),
        ...(req.tryOn?.length ? { tryOn: req.tryOn } : {}),
      },
    });
    setMiddle("session");
    open(made.id);
    void refresh();
    return null;
  }

  async function rename(path: string, name: string): Promise<string | null> {
    try {
      await renameFolder(path, name);
      void refresh();
      return null;
    } catch (e) {
      return e instanceof Error ? e.message : String(e);
    }
  }

  // v1.500.1 (the owner: "no way to archive, or delete a session" from the
  // list): a row's ⋯ menu, through the routes the open session's own menu
  // uses. The session leaves the columns it is open in, as its own
  // Archive/Delete does (onGone), and both lists are read again.
  async function archiveRow(id: string, stopFirst: boolean): Promise<string | null> {
    try {
      await archiveSession(id, stopFirst);
    } catch (e) {
      return e instanceof ApiError && e.status === 409
        ? "This session is still running something. Stop it first, or archive it again to stop it."
        : e instanceof Error
          ? e.message
          : String(e);
    }
    setSplit((s) => dropSession(s, id));
    changed();
    return null;
  }

  // 2026-12-16 (the owner: "easy to manage previous sessions"): rename a
  // session from its row (the PATCH its own title uses); an open one reads
  // itself again so its heading takes the new name.
  async function renameRow(id: string, title: string): Promise<string | null> {
    try {
      await patchSession(id, { title });
    } catch (e) {
      return e instanceof Error ? e.message : String(e);
    }
    setReread((r) => ({ id, n: r.n + 1 }));
    changed();
    return null;
  }

  async function deleteRow(id: string): Promise<string | null> {
    try {
      await deleteSession(id);
    } catch (e) {
      return e instanceof Error ? e.message : String(e);
    }
    setSplit((s) => dropSession(s, id));
    changed();
    return null;
  }

  const beside = useCallback((id: string) => {
    pickedRef.current = true;
    setMiddle("session");
    setSplit((s) => openBeside(s, id));
  }, []);

  // ---- drag a session row to the right edge (v1.406.0 part 7) ----
  const [dragging, setDragging] = useState(false);
  useEffect(() => {
    const carries = (e: globalThis.DragEvent) => {
      try {
        return !!e.dataTransfer && Array.from(e.dataTransfer.types ?? []).includes(SESSION_DRAG_TYPE);
      } catch {
        return false;
      }
    };
    const onStart = (e: globalThis.DragEvent) => {
      if (carries(e)) setDragging(true);
    };
    const onEnd = () => setDragging(false);
    document.addEventListener("dragstart", onStart);
    document.addEventListener("dragend", onEnd);
    document.addEventListener("drop", onEnd);
    return () => {
      document.removeEventListener("dragstart", onStart);
      document.removeEventListener("dragend", onEnd);
      document.removeEventListener("drop", onEnd);
    };
  }, []);
  function onDropBeside(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    setDragging(false);
    let id = "";
    try {
      id = e.dataTransfer.getData(SESSION_DRAG_TYPE).trim();
    } catch {
      id = "";
    }
    if (id) beside(id);
  }

  // ---- the shared pane column of a split ----
  const [paneSlot, setPaneSlot] = useState<HTMLDivElement | null>(null);

  // v1.426.0 (E5): the open session's settings as a folder's defaults (read
  // at the press from the view this window keeps), and the words for them.
  const settingsOf = useCallback((id: string): CodeDefaults | null => {
    const v = viewFor<BuildSessionView>(id);
    if (!v) return null;
    const posture = v.setup.approvalMode as PermissionMode;
    const out: CodeDefaults = {
      ...(v.setup.provider ? { provider: v.setup.provider, ...(v.setup.model ? { model: v.setup.model } : {}) } : {}),
      ...(v.setup.provider && v.setup.reasoning ? { reasoning: v.setup.reasoning } : {}),
      ...(FOLDER_POSTURES.includes(posture) ? { approval_mode: posture } : {}),
    };
    return Object.keys(out).length ? out : null;
  }, []);
  const catalog = useModels();
  const describeDefaults = useCallback(
    (d: CodeDefaults) =>
      codeDefaultsWords(d, (provider, model) => {
        const row = catalog.models.find((m) => m.provider === provider && m.model === model);
        return row ? modelRowName(row, catalog.models) : friendlyModelName(model || provider);
      }),
    [catalog.models],
  );

  const sidebar = (
    <HarnessSidebar
      folders={folders}
      listError={listError}
      selectedId={middle === "session" ? front : null}
      newOpen={composerShown}
      besideId={middle === "session" && two ? (front === split.left ? split.right : split.left) : null}
      onSelect={(id) => {
        setMiddle("session");
        open(id);
        if (listSlot) onListNavigate?.();
      }}
      onOpenBeside={(id) => {
        beside(id);
        if (listSlot) onListNavigate?.();
      }}
      tonightOpen={tonight}
      onTonight={() => {
        setMiddle("tonight");
        if (listSlot) onListNavigate?.();
      }}
      lastNightOpen={lastNight}
      onLastNight={() => {
        setMiddle("night");
        if (listSlot) onListNavigate?.();
      }}
      onStart={(folder) => openNew(folder)}
      onRename={rename}
      settingsOf={settingsOf}
      describeDefaults={describeDefaults}
      archived={archived}
      onBringBack={bringBack}
      onArchive={archiveRow}
      onDelete={deleteRow}
      onRenameSession={renameRow}
      terminals={terminals}
      onOpenTerminal={onOpenTerminal}
      newRequest={newRequest}
      searchRequest={searchRequest}
    />
  );

  const columns: { side: SplitSide; id: string }[] = [];
  if (split.left) columns.push({ side: "left", id: split.left });
  if (split.right) columns.push({ side: "right", id: split.right });
  const tabs = two && !wide;

  return (
    <div
      data-testid="ij-harness-view"
      className="relative flex flex-col gap-4 xl:h-[calc(100vh-4.5rem-var(--ij-strip-h,0px)-var(--ij-switch-h,0px))] xl:min-h-[480px] xl:flex-row"
    >
      {/* v1.379.0: below xl the left pane is capped, and it SCROLLS — New
          session with its folder list open is taller than the cap and was
          drawn over the session below it at phone width (measured, 390 px). */}
      {listSlot ? (
        createPortal(sidebar, listSlot)
      ) : (
        <aside
          data-testid="harness-list-aside"
          className="flex max-h-[22rem] w-full shrink-0 flex-col overflow-y-auto xl:max-h-none xl:w-56 xl:overflow-visible 2xl:w-64"
        >
          {sidebar}
        </aside>
      )}
      <div className="min-w-0 flex-1 xl:min-h-0">
        {composerShown ? (
          // v1.418.0 (C2.6): the empty view and New session ARE the box.
          // v1.420.2: every scroll box here is `relative`, so what it holds
          // is positioned (and clipped) by it, never by this view — the
          // view-wide rule e2e/code-page-height.spec.ts checks.
          <div data-testid="harness-no-session" className="relative h-full min-h-0 overflow-y-auto">
            <HarnessStartComposer
              key={newKey}
              initialFolder={middle === "new" ? newFolder : null}
              seed={newSeed}
              again={newAgain}
              pickFrom={pickFrom}
              workRoot={workRoot}
              onStart={startFromComposer}
              roomAsk={startRoomAsk}
              onRoomAnswered={() => setStartRoomAsk(null)}
            />
          </div>
        ) : tonight ? (
          <div className="relative h-full overflow-y-auto">
            <TonightList
              folders={(folders ?? []).filter((f) => !f.noFolder && f.path).map((f) => f.path)}
              onOpenSession={(id) => {
                setMiddle("session");
                open(id);
                void refresh();
              }}
            />
          </div>
        ) : lastNight ? (
          <div className="relative h-full overflow-y-auto">
            <LastNightList onOpenSession={openFromNight} focusNight={nightLink?.night ?? null} />
          </div>
        ) : selected ? (
          <div
            data-testid="harness-columns"
            data-split={two ? (tabs ? "tabs" : "columns") : "one"}
            className={two && !tabs ? "flex h-full min-h-0 min-w-0 gap-3" : "flex h-full min-h-0 min-w-0 flex-col gap-2"}
          >
            {tabs ? (
              <SplitTabs
                split={split}
                titleOf={titleOf}
                dotOf={(id) => (waitingIds.has(id) ? "waiting" : runningIds.has(id) ? "running" : "quiet")}
                onFocus={(side) => setSplit((s) => focusSide(s, side))}
                onClose={(side) => setSplit((s) => closeSide(s, side))}
              />
            ) : null}
            {columns.map(({ side, id }) => {
              const focused = split.focus === side;
              const hiddenTab = tabs && !focused;
              const colProps = two
                ? { [SPLIT_COLUMN_ATTR]: side, "data-focused": focused ? "true" : "false" }
                : {};
              // v1.406.0 part 7 review: a narrow window's columns are the
              // tab strip's panels (each tab names the panel it shows).
              const panelProps = tabs
                ? { id: `harness-split-panel-${side}`, role: "tabpanel", "aria-labelledby": `harness-split-tab-${side}` }
                : {};
              return (
                <div
                  key={id}
                  {...colProps}
                  {...panelProps}
                  data-testid={two ? `harness-column-${side}` : "harness-column"}
                  data-session-id={id}
                  hidden={hiddenTab}
                  inert={hiddenTab}
                  onPointerDownCapture={two ? () => setSplit((s) => focusSide(s, side)) : undefined}
                  onFocusCapture={two ? () => setSplit((s) => focusSide(s, side)) : undefined}
                  className={
                    two && !tabs
                      ? `flex min-h-0 min-w-0 flex-1 flex-col border-t-2 pt-1.5 ${focused ? "border-accent/60" : "border-transparent"}`
                      : "h-full min-h-0 min-w-0"
                  }
                >
                  {two && !tabs ? (
                    <ColumnHead
                      side={side}
                      title={titleOf(id)}
                      running={runningIds.has(id)}
                      waiting={waitingIds.has(id)}
                      focused={focused}
                      onFocus={() => setSplit((s) => focusSide(s, side))}
                      onClose={() => setSplit((s) => closeSide(s, side))}
                    />
                  ) : null}
                  <div className={two && !tabs ? "min-h-0 flex-1" : "h-full min-h-0"}>
                    <HarnessSession
                      threadId={id}
                      terminal={terminal}
                      listRunning={runningIds.has(id)}
                      onChanged={changed}
                      onGone={() => {
                        setSplit((s) => dropSession(s, id));
                        changed();
                      }}
                      onBranched={(next, draft) => openBranched(side, next, draft)}
                      onMoved={(next, draft) => openBranched(side, next, draft)}
                      initialDraft={draftFor && draftFor.id === id ? draftFor.draft : null}
                      freshView={first && first.id === id ? first.view : null}
                      firstMessage={first && first.id === id ? first.message : null}
                      onFirstTaken={() => setFirst((f) => (f && f.id === id ? null : f))}
                      onFirstStarted={() => startedRef.current.delete(id)}
                      onFirstRefused={(problem) => firstRefused(id, problem)}
                      rereadRequest={reread.id === id ? reread.n : 0}
                      onOpenSession={(next) => {
                        pickedRef.current = true;
                        setSplit((s) => openSession(focusSide(s, side), next));
                      }}
                      // v1.379.0: "/clear" starts a new session on the same folder (or
                      // with no folder), "/resume" puts the caret in the search.
                      onNewSession={(folder) => openNew(folder)}
                      onFindSessions={() => setSearchRequest((n) => n + 1)}
                      folderPickFrom={pickFrom}
                      onScreen={!hiddenTab}
                      panesInto={two && !tabs ? (focused ? paneSlot : null) : hiddenTab ? null : undefined}
                    />
                  </div>
                </div>
              );
            })}
            {two && !tabs ? (
              <aside
                data-testid="harness-split-panes"
                className="flex min-h-0 w-[300px] shrink-0 flex-col gap-1.5 2xl:w-[360px]"
              >
                <p
                  data-testid="harness-split-panes-for"
                  className="flex min-w-0 items-center gap-1.5 px-1 text-[12px] text-zinc-500"
                  title="The plan, changes and terminal on the right belong to the session with the focus. Click the other column to see its own."
                >
                  <Columns2 size={12} aria-hidden className="shrink-0 text-accent-soft" />
                  <span className="shrink-0">{PANES_FOR_PREFIX}</span>{" "}
                  <span className="min-w-0 truncate text-zinc-300">{titleOf(front ?? "")}</span>
                </p>
                <div ref={setPaneSlot} className="flex min-h-0 flex-1 flex-col" />
              </aside>
            ) : null}
          </div>
        ) : null}
      </div>
      {dragging && selected && middle === "session" && wide ? (
        <div
          data-testid="harness-drop-beside"
          onDragOver={(e) => {
            e.preventDefault();
            try {
              e.dataTransfer.dropEffect = "move";
            } catch {
              /* the drop still lands */
            }
          }}
          onDrop={onDropBeside}
          className="absolute inset-y-0 right-0 z-20 grid w-40 place-items-center rounded-2xl border-2 border-dashed border-accent/50 bg-accent/[0.06] text-center text-[12px] text-accent-soft"
        >
          Drop to open beside
        </div>
      ) : null}
    </div>
  );
}

type SessionDotState = "waiting" | "running" | "quiet";

/** A session's dot in a split: waiting on you (warn, with words for a screen
 *  reader), working (accent), quiet — the list's own colours. */
function SplitDot({ state }: { state: SessionDotState }) {
  const cls =
    state === "waiting" ? "animate-pulse bg-tone-warn" : state === "running" ? "animate-pulse bg-accent" : "bg-zinc-600";
  return (
    <>
      <span aria-hidden data-dot={state} className={`h-1.5 w-1.5 shrink-0 rounded-full ${cls}`} />
      {state === "waiting" ? <span className="sr-only">(needs you)</span> : null}
    </>
  );
}

/** A column's own header in a split: its name, whose panes, ×. */
function ColumnHead({
  side,
  title,
  running,
  waiting,
  focused,
  onFocus,
  onClose,
}: {
  side: SplitSide;
  title: string;
  running: boolean;
  waiting: boolean;
  focused: boolean;
  onFocus: () => void;
  onClose: () => void;
}) {
  return (
    <div data-testid={`harness-column-head-${side}`} className="mb-1.5 flex min-w-0 items-center gap-1.5 px-1">
      <button
        type="button"
        data-testid={`harness-column-name-${side}`}
        onClick={onFocus}
        aria-pressed={focused}
        title={focused ? "This session's plan, changes and terminal are on the right" : "Show this session's plan, changes and terminal on the right"}
        className={`flex min-w-0 flex-1 items-center gap-1.5 rounded-md px-1 py-0.5 text-left text-[12px] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
          focused ? "font-medium text-zinc-100" : "text-zinc-400 hover:text-zinc-200"
        }`}
      >
        <SplitDot state={waiting ? "waiting" : running ? "running" : "quiet"} />
        <span className="min-w-0 truncate">{title}</span>
        {focused ? (
          <span data-testid={`harness-column-focused-${side}`} className="shrink-0 text-[11px] font-normal text-accent-soft">
            · on the right
          </span>
        ) : null}
      </button>
      <button
        type="button"
        data-testid={`harness-column-close-${side}`}
        aria-label={`Close ${title}`}
        title="Close this column (the session keeps going)"
        onClick={onClose}
        className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
      >
        <X size={13} aria-hidden />
      </button>
    </div>
  );
}

/** A narrow window's split: one column shown, a tab per session. */
function SplitTabs({
  split,
  titleOf,
  dotOf,
  onFocus,
  onClose,
}: {
  split: CodeSplit;
  titleOf: (id: string) => string;
  dotOf: (id: string) => SessionDotState;
  onFocus: (side: SplitSide) => void;
  onClose: (side: SplitSide) => void;
}) {
  const sides: SplitSide[] = ["left", "right"];
  return (
    <div
      role="tablist"
      aria-label="Two coding sessions"
      data-testid="harness-split-tabs"
      className="flex min-w-0 shrink-0 items-center gap-1 rounded-lg bg-white/[0.04] p-0.5"
    >
      {sides.map((side) => {
        const id = side === "left" ? split.left : split.right;
        if (!id) return null;
        const selected = split.focus === side;
        const title = titleOf(id);
        return (
          <div key={side} className="flex min-w-0 flex-1 items-center">
            <button
              type="button"
              role="tab"
              id={`harness-split-tab-${side}`}
              aria-selected={selected}
              aria-controls={`harness-split-panel-${side}`}
              tabIndex={selected ? 0 : -1}
              data-testid={`harness-split-tab-${side}`}
              onClick={() => onFocus(side)}
              onKeyDown={(e) => {
                if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
                e.preventDefault();
                const next: SplitSide = side === "left" ? "right" : "left";
                onFocus(next);
                document.querySelector<HTMLButtonElement>(`[data-testid="harness-split-tab-${next}"]`)?.focus();
              }}
              className={`flex min-w-0 flex-1 items-center gap-1.5 rounded-md px-2 py-1 text-left text-[13px] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
                selected ? "bg-white/[0.08] font-medium text-zinc-100" : "text-zinc-500 hover:text-zinc-200"
              }`}
            >
              <SplitDot state={dotOf(id)} />
              <span className="min-w-0 truncate">{title}</span>
            </button>
            <button
              type="button"
              data-testid={`harness-split-tab-close-${side}`}
              aria-label={`Close ${title}`}
              onClick={() => onClose(side)}
              className="grid h-7 w-7 shrink-0 place-items-center rounded-md text-zinc-500 hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
            >
              <X size={13} aria-hidden />
            </button>
          </div>
        );
      })}
    </div>
  );
}
