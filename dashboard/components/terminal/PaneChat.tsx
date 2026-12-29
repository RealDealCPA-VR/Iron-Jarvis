"use client";

// PaneChat (v1.206.0) — the Build-chat room's ENGINE: one lean chat surface
// bound to a working directory, mounted inside a Build/terminals pane.
//
// This deliberately does NOT fork the 7k-line chat page. It reuses the same
// wire contracts (see paneChatCore.ts for the copied contracts) and the same
// exported honesty components (TurnReceipt, DoorsStrip), and keeps exactly one
// thread per pane:
//
//  - thread id persists in localStorage `ij.pane.thread.<paneId>`; on mount
//    the thread is loaded (GET /chat/threads/{id}) if it exists;
//  - every completed turn autosaves the full bubble array through ONE
//    serialized promise chain (the first save's "new" resolves to a real id
//    before the second save reads it — the chat page's saveChain contract);
//  - saves carry a `setup` snapshot {workspace_dir: cwd, provider, model} that
//    MERGES over the stored setup, never clobbers keys the pane doesn't own;
//  - a thread that FAILED to load blocks sending: a save would PUT this
//    pane's two bubbles over the stored transcript, and silently destroying a
//    conversation is worse than a disabled composer.
//
// HONESTY: stream errors render as errors (a streamed partial is kept, marked
// interrupted — never presented as a complete answer); the daemon-down state
// is the app's OfflineHint; the receipt and doors under each reply are the
// server's own disclosure, rendered by the shared components verbatim.

import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ClipboardEvent as ReactClipboardEvent,
  type DragEvent as ReactDragEvent,
} from "react";
import {
  ArrowUp,
  ChevronDown,
  ChevronRight,
  CircleAlert,
  FolderKanban,
  Loader2,
  Paperclip,
  Play,
  RefreshCw,
  X,
} from "lucide-react";
import { get, post, put, ApiError } from "@/lib/api";
import { couldntLoad } from "@/lib/loadFailed";
import { useDaemon } from "@/lib/daemon";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
// v1.353.0 (G51): the reply's "answered by <model>" uses the chat page's
// names — the catalog's label, else the name the id spells (one reader).
import { useModels } from "@/lib/useModels";
import { answeredModelName } from "@/lib/answeredModel";
import { useChatStream, useLiveText, StreamError, type UseChatStream } from "@/lib/useChatStream";
import { answeringTurn, mintTurnId, stampQuestion } from "@/lib/turnRejoin";
import { getDeviceId } from "@/lib/device";
import { turnErrorTechnical, turnErrorText } from "@/lib/failureLine";
import { DETAILS_WORDS, failureFacts, isRefusal } from "@/lib/failureActions";
import { TurnClock } from "@/components/chat/TurnClock";
import { ErrorNote, OfflineHint } from "@/components/ui";
// v1.329.0: the ONE markdown renderer (CLAUDE.md, v1.230.0) — remote images
// wait for a press (RemoteMediaGate, v1.322.0), a ```chart fence draws a
// chart, a draft fence is the draft card. The pane used to run its own
// ReactMarkdown, which loaded a model-written image URL with no press.
import { Markdown, MemoMarkdown } from "@/components/Markdown";
import { MediaGroup } from "@/components/MediaLightbox";
import { settledSplit } from "@/lib/streamSplit";
import { composerChipClass } from "@/lib/composerChips";
import { PaneAsk, onScreen } from "@/components/terminal/PaneAsk";
// v1.450.0 (Wave D, item 37): the Undo's question is the pane's own line,
// never the browser's confirm().
import { PageQuestion, usePageQuestion } from "@/components/PageQuestion";
import {
  PANE_COMPOSER_BOX,
  PANE_COMPOSER_CARD,
  PANE_COMPOSER_NARROW_PX,
  PANE_GHOST_BUTTON,
  PANE_PERMISSION_COMPACT,
  PANE_QUIET_ROW,
  PANE_REPLY_PROSE,
  PANE_USER_BUBBLE,
  paneSendClass,
} from "@/components/terminal/paneChatLook";
import { TurnReceipt } from "@/components/chat/TurnReceipt";
import { receiptFacts } from "@/lib/receiptFacts";
import { DoorsStrip } from "@/components/chat/DoorsStrip";
// v1.329.0 (calm chat wave 5): the chat page's own work line, changes line
// and permission chip, fed from the pane's messages by a small adapter
// (paneWork.ts), never forked.
import { WorkLine } from "@/components/chat/WorkLine";
import { LiveActivity } from "@/components/chat/LiveActivity";
import { ReplyChanges } from "@/components/chat/ReplyChanges";
import type { ChangeUndoState } from "@/components/chat/ChangedFiles";
import { PermissionChip } from "@/components/chat/PermissionChip";
import { asPermissionMode, type PermissionMode } from "@/lib/permissionLevels";
import {
  paneReplyWork,
  paneTurnWindow,
  paneWorkInput,
  type PaneMessage,
} from "@/components/terminal/paneWork";
import { usePaneNarrow } from "@/components/terminal/usePaneNarrow";
import {
  joinUndoByPath,
  normalizeFsPath,
  type UndoRowLike,
} from "@/components/chat/ArtifactsRail";
import type { UseExtension } from "@/components/chat/ApprovalCard";
import {
  buildTurnBody,
  engineLabel,
  notePaneTurn,
  engineOptions,
  mergeSetup,
  paneBasename,
  paneThreadKey,
  paneTitle,
  projectForCwd,
  readAsBase64,
  runnableBlocks,
  unionConnectors,
  unionTools,
  PANE_MAX_ATTACHMENTS,
  PANE_MAX_FILE_BYTES,
  type PaneMsg,
  type PaneProjectOption,
  type PaneThreadSetup,
} from "@/components/terminal/paneChatCore";
import {
  CHAT_TAIL_CHARS,
  TAIL_REPORT_MS,
  textTail,
  type PaneChatStatus,
} from "@/components/terminal/paneStatusCore";

export interface PaneChatProps {
  /** Stable pane identity — keys the pane's thread in localStorage. */
  paneId: string;
  /** ABSOLUTE working directory this chat is bound to (workspace_dir). */
  cwd: string;
  /** Type `cmd` into this pane's REAL terminal (the page flips the pane to
   *  terminal view and writes cmd+Enter into the PTY). Returns whether the
   *  write landed — false renders an honest "terminal not connected" note.
   *  ABSENT = no terminal behind this chat: no Run buttons render at all. */
  onRunCommand?: (cmd: string) => boolean;
  /** v1.212.0: report this chat's live status whenever it CHANGES — the page
   *  keeps this component mounted-but-hidden behind the terminal view, so a
   *  streaming turn or (worse) an ApprovalCard the daemon holds for up to
   *  180s is invisible without it. The page paints toggle-button badges and
   *  (v1.213.0) the live peek strip from these reports. Transitions of
   *  streaming/approval/tool report immediately; the every-token textTail is
   *  paced to one report per TAIL_REPORT_MS. */
  onStatus?: (s: PaneChatStatus) => void;
}

/** Next leaps 20-b: how long a turn waits to read the thread's saved setup
 *  (its extension switches) before it starts; after that the last known
 *  setup stands. */
const TURN_SETUP_READ_MS = 4000;

/** GET /chat/threads/{id} — the slice this pane reads. */
interface PaneThreadDetail {
  id: string;
  title?: string;
  messages?: PaneMessage[];
  setup?: PaneThreadSetup | null;
}

/** One uploaded, ready-to-ride attachment chip. */
interface PaneAttachment {
  name: string;
  path: string;
}

/**
 * The undo confirm, in the pane's HONEST wording (BC2 reviewer, defect 3).
 * The join is newest-row-per-path over the shared session-"chat" journal —
 * the same journal the big chat page and every other pane write to — so the
 * write being reverted may be MORE RECENT than the message whose card was
 * clicked, and the since-changed hash guard cannot catch a same-content
 * cross-thread write. The confirm says so instead of implying "this
 * message's write". The file_delete case keeps the rail's created→removed
 * honesty: confirming a "restore" there would confirm the user into a
 * deletion.
 */
function paneUndoPrompt(
  kind: string | undefined,
  base: string,
  newerInThread = false,
): string {
  // v1.353.0 (G51): the changed-file cards are gone (the reply now lists its
  // files once, in the changes line and the receipt, like /chat), so the
  // detectable "a later reply wrote it again" note rides the confirm the
  // user reads before anything is undone.
  const later = newerInThread
    ? `A later reply in this conversation wrote ${base} again, so this undoes ` +
      `THAT newer write. `
    : "";
  return kind === "file_delete" || kind === "files_delete"
    ? `${later}Undo the newest write? ${base} was created by a chat write and will be ` +
        `removed — that write may be more recent than this message (terminals and ` +
        `Chat share one journal).`
    : `${later}This restores ${base} to its content from before the NEWEST write to ` +
        `it — which may be more recent than this message (terminals and Chat ` +
        `share one journal). Continue?`;
}

/**
 * The detectable HALF of "is the newest journal row newer than this
 * message?": a LATER assistant message in THIS thread listing the same path
 * proves it (that later turn wrote the file after this one). The
 * CROSS-SURFACE half is NOT detectable with the current row shape — rows
 * carry created_at but no thread/message attribution, and wire messages
 * carry no timestamps to compare against — which is exactly why the confirm
 * says "Undo newest write" rather than pretending to know.
 */
function docReappearsLater(
  messages: readonly PaneMsg[],
  index: number,
  normPath: string,
): boolean {
  for (let j = index + 1; j < messages.length; j += 1) {
    const m = messages[j];
    if (m.role !== "assistant") continue;
    if (m.documents?.some((d) => normalizeFsPath(d) === normPath)) return true;
  }
  return false;
}

/** v1.353.0 (G51): the newest question in a history. */
function lastUserOf(history: readonly PaneMessage[]): PaneMessage | undefined {
  for (let j = history.length - 1; j >= 0; j -= 1) {
    if (history[j]?.role === "user") return history[j];
  }
  return undefined;
}

/** v1.353.0 (G51): a question's files as attachments (a followed turn's own
 *  files, so its Retry re-sends them too). Name and path pair by position;
 *  a path with no name keeps its base name. */
function attachmentsOf(m: PaneMessage | undefined): PaneAttachment[] {
  const paths = Array.isArray(m?.attachmentPaths) ? m.attachmentPaths : [];
  const names = Array.isArray(m?.attachmentNames) ? m.attachmentNames : [];
  return paths
    .filter((p): p is string => typeof p === "string" && !!p)
    .map((path, k) => ({
      path,
      name: typeof names[k] === "string" && names[k] ? names[k] : paneBasename(path),
    }));
}

function storedThreadId(paneId: string): string | null {
  try {
    return window.localStorage.getItem(paneThreadKey(paneId));
  } catch {
    return null;
  }
}

/** A reply: prose with no box, through the app's ONE markdown renderer (the
 *  chat page's). A settled reply is memoized on its text; the live one splits
 *  settled paragraphs through MemoMarkdown inside ONE MediaGroup (FE-P1-6). */
function PaneMarkdown({ text, live = false }: { text: string; live?: boolean }) {
  if (!live) {
    return (
      <div data-testid="pane-reply" className={PANE_REPLY_PROSE}>
        <MemoMarkdown content={text} />
      </div>
    );
  }
  const cut = settledSplit(text);
  const tail = cut > 0 ? text.slice(cut) : text;
  return (
    <div data-testid="pane-reply" className={PANE_REPLY_PROSE}>
      <MediaGroup>
        {cut > 0 && <MemoMarkdown content={text.slice(0, cut)} />}
        {tail && <Markdown content={tail} />}
      </MediaGroup>
    </div>
  );
}

/** FE-P1-6: leaf-subscribed live bubble so streamed tokens never redraw PaneChat. */
const PaneLiveReply = memo(function PaneLiveReply({
  stream,
  onGrow,
}: {
  stream: UseChatStream;
  onGrow: () => void;
}) {
  const text = useLiveText(stream);
  // Follow-scroll runs AFTER React commits the new markdown height to the DOM.
  useEffect(() => {
    if (text) onGrow();
  }, [text, onGrow]);
  return (
    <div className="min-w-0" data-testid="pane-chat-live">
      <div className="mb-2 empty:hidden">
        <LiveActivity
          cards={stream.tools}
          since={stream.startedAt ?? null}
          waiting={text ? null : "Thinking…"}
        />
      </div>
      {text ? <PaneMarkdown text={text} live /> : null}
    </div>
  );
});

export function PaneChat({ paneId, cwd, onRunCommand, onStatus }: PaneChatProps) {
  const daemon = useDaemon();
  const stream = useChatStream({ textInState: false, clockInState: false });
  const streamRef = useRef(stream);
  streamRef.current = stream;
  // v1.353.0 (G51): the shared model catalog (one reader per window), for
  // the receipt's "answered by <model>".
  const catalog = useModels();

  const [messages, setMessages] = useState<PaneMessage[]>([]);
  const messagesRef = useRef<PaneMessage[]>(messages);
  messagesRef.current = messages;
  const [loading, setLoading] = useState(true);
  // A stored thread that could not be LOADED (non-404): sending is blocked —
  // an autosave would PUT two bubbles over the stored transcript.
  const [loadError, setLoadError] = useState<string | null>(null);
  const [threadId, setThreadId] = useState<string | null>(null);
  // AUTOSAVE FAILED (v1.226.0): the chip by the composer; `msgs` is the exact
  // array whose save failed, so Retry re-queues it through the CURRENT
  // queueSave (cwd/project-fresh). Cleared by a later successful save,
  // Dismiss, or a pane identity change.
  const [saveFailure, setSaveFailure] = useState<{
    detail: string;
    msgs: PaneMessage[];
  } | null>(null);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // v1.358.0 (wave 8, lane 8C): the technical text behind the CURRENT
  // failure line (lib/failureLine turnErrorTechnical, masked by the daemon),
  // keyed to that line's words so another error (an upload, a save) never
  // wears it, and folded under "Details" as on the chat page.
  const [errorTech, setErrorTech] = useState<{ text: string; technical: string } | null>(null);
  const [errorDetailsOpen, setErrorDetailsOpen] = useState(false);
  // v1.353.0 (G51): the turn that just FAILED — its exact history and
  // attachments — so Retry re-sends the same message (the chat page's
  // failedTurn rule). Cleared by Retry, a new send, or a pane change.
  const [failedTurn, setFailedTurn] = useState<{
    history: PaneMessage[];
    atts: PaneAttachment[];
    /** v1.378.0: the provider's SAFETY CHECK declined it (`fix_kind`
     *  "refusal") — no Retry: the same conversation is declined again. */
    refused?: boolean;
  } | null>(null);
  const [attachments, setAttachments] = useState<PaneAttachment[]>([]);
  const [uploading, setUploading] = useState(false);
  const [dragging, setDragging] = useState(false);
  // "" = Default (omit provider — the daemon routes as configured).
  const [provider, setProvider] = useState("");
  const providerRef = useRef(provider);
  providerRef.current = provider;
  // The thread's pinned MODEL (BC1 D5): restored from setup, rides every turn
  // beside the provider, cleared when the user switches provider. No picker —
  // the pane manages providers only; the pin comes from /chat.
  const modelRef = useRef("");
  // Did THIS pane's user touch the engine picker? While untouched, the
  // save-time setup refresh (BC1 D3) may adopt a provider/model changed from
  // /chat instead of resurrecting the mount-time value over it.
  const providerTouchedRef = useRef(false);
  // Tools granted via THIS pane's approval card ("Allow for this
  // conversation", BC1 D1). Only the pane's own grants — never the mount-time
  // stored set — so a save can union them into a FRESH base without
  // resurrecting a tool the user disarmed in /chat meanwhile.
  const paneGrantsRef = useRef<string[]>([]);
  // Next leaps 20-b: extensions "Allow for this chat" turned on from THIS
  // pane's card that asked to use one (never the carded tool by name). They
  // ride the next turns beside the thread's saved switches UNTIL a save has
  // carried them into those switches (as the chat page's Tools menu ›
  // Connections does); from then on the thread's saved switches are the
  // truth, so one turned off on the chat page stays off here.
  const paneExtensionsRef = useRef<string[]>([]);
  // 20-b: bumped whenever a save writes the base, so a turn's own read of
  // the thread's setup that started earlier never overwrites a newer one.
  const baseStampRef = useRef(0);
  // v1.329.0: the conversation's permission level (the chat page's three
  // postures, lib/permissionLevels). It starts as the thread's stored
  // posture and rides every turn's body (the stream lane gates on it for a
  // pane turn exactly as for a /chat turn). A pick HERE persists into the
  // thread's setup; while untouched, the save-time refresh adopts a change
  // made from /chat (the engine picker's rule, BC1 D3).
  const [approvalMode, setApprovalMode] = useState<PermissionMode>("approve_for_me");
  const approvalRef = useRef<PermissionMode>("approve_for_me");
  const approvalTouchedRef = useRef(false);
  // Bumped by the Retry affordance on a failed thread load.
  const [loadNonce, setLoadNonce] = useState(0);
  const [project, setProject] = useState<PaneProjectOption | null>(null);

  // ---- changed-file cards + undo-where-you-look (BC2) --------------------
  // Live undo candidates from GET /undo?session_id=chat — pane turns run
  // through /chat/stream, whose file writes all land as session id "chat",
  // so the pane reads the SAME journal lane the big chat page does. Failure
  // is a quiet degrade: no undo affordance, nothing broken.
  const [undoRows, setUndoRows] = useState<UndoRowLike[]>([]);
  // Actions undone FROM THIS PANE — keeps the button disabled after success
  // even after the refetch drops the row from the live candidate list.
  const [undoneActions, setUndoneActions] = useState<Set<string>>(new Set());
  // One undo in flight at a time (keyed by normalized path).
  const [undoBusyPath, setUndoBusyPath] = useState<string | null>(null);
  // v1.450.0 (Wave D, item 37): the Undo's "are you sure", the pane's own.
  const undoQuestion = usePageQuestion();
  // Per-run-button notes ("terminal not connected"), keyed "<msg>:<block>".
  const [runNotes, setRunNotes] = useState<Record<string, string>>({});

  // The setup snapshot the open thread STORED — carried forward on every save
  // so the pane never clobbers keys it does not manage (see mergeSetup).
  const baseSetupRef = useRef<PaneThreadSetup | null>(null);
  // AUTOSAVE machinery (the chat page's contract): one serialized PUT chain;
  // the target box holds the id so "new" → real-id happens exactly once.
  const saveChainRef = useRef<Promise<void>>(Promise.resolve());
  const saveTargetRef = useRef<{ id: string | null }>({ id: null });
  const endRef = useRef<HTMLDivElement | null>(null);
  // The pane chat's root and its box: an approval takes the composer's place
  // and gives the caret back when it is answered (PaneAsk).
  const rootRef = useRef<HTMLDivElement | null>(null);
  const boxRef = useRef<HTMLTextAreaElement | null>(null);
  // The composer card: in a narrow pane the permission chip shows only its
  // shield (the pane's width, not the window's, decides; v1.329.0).
  const composerRef = useRef<HTMLDivElement | null>(null);
  const composerNarrow = usePaneNarrow(composerRef, PANE_COMPOSER_NARROW_PX);
  const epoch = useDaemonEpoch();
  const prevEpochRef = useRef(epoch);
  const sendingRef = useRef(false);
  const turnGenRef = useRef(0);
  const makingProjectRef = useRef(false);
  const projectGenRef = useRef(0);
  const undoBusyRef = useRef(false);
  const undoGenRef = useRef(0);
  const undoSeqRef = useRef(0);
  const paneGenRef = useRef(0);
  const prevPaneIdRef = useRef(paneId);
  const uploadCountRef = useRef(0);

  // ------------------------------------------------------------- thread load
  useEffect(() => {
    let cancelled = false;
    const wasSending = sendingRef.current;
    turnGenRef.current += 1;
    sendingRef.current = false;
    setSending(false);
    if (wasSending || streamRef.current.streaming) {
      streamRef.current.abort();
    }
    undoGenRef.current += 1;
    undoBusyRef.current = false;
    undoSeqRef.current += 1;
    if (prevPaneIdRef.current !== paneId) {
      prevPaneIdRef.current = paneId;
      paneGenRef.current += 1;
      uploadCountRef.current = 0;
      setUploading(false);
    }
    // Fresh room per pane identity — the old pane's saves keep writing to the
    // old target box; this pane gets its own box and chain.
    setMessages([]);
    setThreadId(null);
    setLoadError(null);
    setSaveFailure(null);
    setError(null);
    setFailedTurn(null);
    setAttachments([]);
    setInput("");
    setProvider("");
    providerRef.current = "";
    modelRef.current = "";
    providerTouchedRef.current = false;
    paneGrantsRef.current = [];
    paneExtensionsRef.current = [];
    setApprovalMode("approve_for_me");
    approvalRef.current = "approve_for_me";
    approvalTouchedRef.current = false;
    baseSetupRef.current = null;
    saveChainRef.current = Promise.resolve();
    setUndoRows([]);
    setUndoneActions(new Set());
    setUndoBusyPath(null);
    setRunNotes({});
    const stored = storedThreadId(paneId);
    saveTargetRef.current = { id: stored };
    if (!stored) {
      setLoading(false);
      return;
    }
    setLoading(true);
    get<PaneThreadDetail>(`/chat/threads/${encodeURIComponent(stored)}`)
      .then((t) => {
        if (cancelled) return;
        const loaded = Array.isArray(t.messages) ? t.messages : [];
        setMessages(loaded);
        setThreadId(t.id);
        // v1.339.0: the pane was reloaded (or left) while a turn ran. The
        // daemon kept running it; follow it, so its answer lands here.
        if (loaded.length && loaded[loaded.length - 1]?.role === "user") {
          // Third plan CS10: a question that carries its turn's name is
          // answered only by that turn.
          const asked = loaded[loaded.length - 1];
          void answeringTurn(get, t.id, asked?.at, asked?.turnId).then((turn) => {
            if (cancelled || !turn || sendingRef.current) return;
            const myGen = ++turnGenRef.current;
            sendingRef.current = true;
            setSending(true);
            void completeTurn(loaded, [], turn.turn_id, undefined, myGen);
          });
        }
        baseSetupRef.current = t.setup ?? null;
        const p = t.setup?.provider;
        if (typeof p === "string" && p) {
          setProvider(p);
          providerRef.current = p;
        }
        // The pinned model rides with its provider (BC1 D5).
        const mo = t.setup?.model;
        if (typeof mo === "string") modelRef.current = mo;
        // The conversation's permission level (v1.329.0).
        const level = asPermissionMode(t.setup?.approval_mode);
        approvalRef.current = level;
        setApprovalMode(level);
      })
      .catch((e) => {
        if (cancelled) return;
        if (e instanceof ApiError && e.status === 404) {
          // The thread is gone (deleted from the chat page) — start fresh.
          try {
            window.localStorage.removeItem(paneThreadKey(paneId));
          } catch {
            /* ignore */
          }
          saveTargetRef.current = { id: null };
        } else {
          setLoadError(
            e instanceof ApiError && e.status === 0
              ? couldntLoad("This terminal's conversation", e)
              : `Couldn't load this terminal's conversation: ${
                  e instanceof Error ? e.message : String(e)
                }`,
          );
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [paneId, loadNonce]);

  useEffect(() => {
    if (epoch === prevEpochRef.current) return;
    prevEpochRef.current = epoch;
    if (loadError && !loading) {
      setLoadNonce((n) => n + 1);
    }
  }, [epoch, loadError, loading]);

  // ------------------------------------------------------ project grounding
  const prevCwdRef = useRef(cwd);
  useEffect(() => {
    if (prevCwdRef.current === cwd) return;
    prevCwdRef.current = cwd;
    projectGenRef.current += 1;
    makingProjectRef.current = false;
    setMakingProject(false);
  }, [cwd]);

  useEffect(() => {
    let cancelled = false;
    get<{ projects: PaneProjectOption[] }>("/projects")
      .then((d) => {
        if (!cancelled) setProject(projectForCwd(cwd, d.projects ?? []));
      })
      .catch(() => {
        // No list, no chip — folder grounding via workspace_dir still stands.
        if (!cancelled) setProject(null);
      });
    return () => {
      cancelled = true;
    };
  }, [cwd, epoch]);

  // v1.281.0: MAKE THIS FOLDER A PROJECT, from the pane. The chip above says
  // which project grounds this pane; when none does, the folder is just a
  // folder — the daemon's assist, this chat and every agent handed work here
  // know nothing about it. One press creates a project rooted at the pane's
  // folder (the same POST the chat page's "Make this folder a project" makes)
  // and the chip appears; the next turn carries `project_id`, and the assist
  // bar finds the project by path on its own.
  const [makingProject, setMakingProject] = useState(false);
  async function makeProject(): Promise<void> {
    if (!cwd || project || makingProjectRef.current || makingProject) return;
    const mine = projectGenRef.current;
    makingProjectRef.current = true;
    setMakingProject(true);
    setError(null);
    try {
      const made = await post<PaneProjectOption>("/projects", { name: folder, root: cwd });
      if (!mountedRef.current || projectGenRef.current !== mine) return;
      if (made && typeof made.id === "string") {
        setProject({ id: made.id, name: made.name || folder, root: made.root ?? cwd });
      }
    } catch (e) {
      if (!mountedRef.current || projectGenRef.current !== mine) return;
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      if (projectGenRef.current === mine) {
        makingProjectRef.current = false;
        if (mountedRef.current) setMakingProject(false);
      }
    }
  }

  // ------------------------------------------------ file cards: open + undo
  const refreshUndoRows = useCallback(async () => {
    const seq = ++undoSeqRef.current;
    const mine = paneGenRef.current;
    try {
      const res = await get<{ actions: UndoRowLike[] }>(
        "/undo?session_id=chat",
      );
      if (!mountedRef.current || seq !== undoSeqRef.current || paneGenRef.current !== mine) return;
      setUndoRows(res.actions ?? []);
    } catch {
      /* offline / older daemon — no undo affordances, nothing broken */
    }
  }, []);

  // Fetch when any message carries documents (thread load or a file-writing
  // turn completing) — exactly "a new journal row may exist".
  useEffect(() => {
    if (messages.some((m) => m.documents?.length)) void refreshUndoRows();
  }, [messages, refreshUndoRows, epoch]);

  // Newest journal row per absolute path (GET /undo is newest-first and
  // joinUndoByPath keeps the first) — the shared join, not a reimplementation.
  const undoByPath = useMemo(() => joinUndoByPath(undoRows), [undoRows]);

  /** "Open" (the receipt's file row): POST /documents/open — the
   *  OS-associated app, the ArtifactsRail's own Open mechanism, the lightest
   *  honest open from a narrow pane. A failure is said in the pane's error
   *  line, verbatim — never silent. */
  async function openDoc(path: string) {
    try {
      await post<{ ok: boolean; app?: string }>("/documents/open", { path });
    } catch (e) {
      setError(
        `Couldn't open ${paneBasename(path)}: ${e instanceof Error ? e.message : String(e)}`,
      );
    }
  }

  /** The ONE undo both places use — the "files changed" line (v1.329.0) and
   *  the receipt's file rows (v1.353.0, which replaced the pane's own file
   *  cards): the pane's honest confirm (it undoes the NEWEST write, and says
   *  so when a later reply here wrote the file again), POST /undo/{id}, the
   *  refetch. THROWS on a refusal, so each caller shows the daemon guard's
   *  words where the user pressed. A declined confirm (or an undo already
   *  running) does nothing. `index` = the reply the press came from. */
  async function undoNewestWrite(actionId: string, path: string, index?: number) {
    const norm = normalizeFsPath(path);
    if (undoBusyRef.current || undoBusyPath) return;
    undoBusyRef.current = true;
    const mine = undoGenRef.current;
    try {
      const row = undoByPath.get(norm);
      const newer =
        typeof index === "number" && !!row && docReappearsLater(messagesRef.current, index, norm);
      // v1.450.0 (Wave D, item 37): the pane's own question line (pane-undo-
      // confirm: Undo it / Keep) — it was the browser's window.confirm.
      if (!(await undoQuestion.ask(paneUndoPrompt(row?.kind, paneBasename(path), newer), { yes: "Undo it" })))
        return;
      if (undoGenRef.current !== mine) return;
      setUndoBusyPath(norm);
      try {
        await post(`/undo/${encodeURIComponent(actionId)}`, {});
        if (undoGenRef.current !== mine) return;
        setUndoneActions((prev) => new Set(prev).add(actionId));
        void refreshUndoRows();
      } finally {
        if (undoGenRef.current === mine) setUndoBusyPath(null);
      }
    } finally {
      if (undoGenRef.current === mine) undoBusyRef.current = false;
    }
  }

  /** The changes list's journal match for a file: the same newest-row join
   *  the file card reads, so the two never disagree about what Undo does. */
  function undoStateFor(path: string): ChangeUndoState | null {
    const row = undoByPath.get(normalizeFsPath(path));
    if (!row) return null;
    if (undoneActions.has(row.action_id))
      return { actionId: row.action_id, undoable: false, reason: "already undone" };
    return {
      actionId: row.action_id,
      undoable: row.undoable !== false,
      ...(row.undoable === false ? { reason: "it can't be undone" } : {}),
    };
  }

  /** "Run in terminal" (BC2): hand the fence's code VERBATIM to the page's
   *  PTY writer. A false return is the page saying the write did not land —
   *  render the honest note instead of pretending the command ran. */
  function runBlock(key: string, code: string) {
    if (!onRunCommand) return;
    const landed = onRunCommand(code);
    setRunNotes((prev) => {
      const next = { ...prev };
      if (landed) delete next[key];
      else next[key] = "terminal not connected";
      return next;
    });
  }

  // ------------------------------------------------------------------ saving
  /** Queue ONE autosave of the full bubble array (turn completion, failed
   *  turn, engine change). Serialized; the id is read INSIDE the chain step so
   *  the first save's "new"→real-id lands before the second save runs. */
  const queueSave = useCallback(
    (msgs: PaneMessage[]) => {
      if (msgs.length === 0) return;
      const target = saveTargetRef.current;
      // Snapshot this pane's inputs at queue time so switching panes mid-save
      // never leaks Pane B's refs onto Pane A's PUT or clobbers Pane B's UI.
      const snapCwd = cwd;
      const snapPaneId = paneId;
      const snapProject = project;
      const snapBaseSetup = baseSetupRef.current;
      const snapProvider = providerRef.current;
      const snapProviderTouched = providerTouchedRef.current;
      const snapApproval = approvalRef.current;
      const snapApprovalTouched = approvalTouchedRef.current;
      const snapGrants = [...paneGrantsRef.current];
      const snapExtensions = [...paneExtensionsRef.current];
      saveChainRef.current = saveChainRef.current.then(async () => {
        try {
          const isCurrentPane = () => saveTargetRef.current === target && mountedRef.current;
          const creating = target.id === null;
          let localBaseSetup = isCurrentPane() ? baseSetupRef.current : snapBaseSetup;
          let localProvider = isCurrentPane() ? providerRef.current : snapProvider;
          const localProviderTouched = isCurrentPane() ? providerTouchedRef.current : snapProviderTouched;
          let localApproval = isCurrentPane() ? approvalRef.current : snapApproval;
          const localApprovalTouched = isCurrentPane() ? approvalTouchedRef.current : snapApprovalTouched;
          const localGrants = isCurrentPane() ? [...paneGrantsRef.current] : snapGrants;
          const localExtensions = isCurrentPane() ? [...paneExtensionsRef.current] : snapExtensions;
          // BC1 D3 — refresh the base BEFORE merging: the mount-time setup
          // goes stale the moment the user touches this thread in /chat (a
          // grant, a skill, a posture change), and merging onto the stale
          // copy would resurrect the old values over the foreign change.
          // Cost: one extra GET per save — a save is a completed turn or an
          // engine pick, both human-paced, and silently clobbering consent
          // state is the expensive alternative. On a failed refresh the last
          // known base stands (best-effort autosave, same as the PUT).
          if (!creating && target.id) {
            try {
              const t = await get<PaneThreadDetail>(
                `/chat/threads/${encodeURIComponent(target.id)}`,
              );
              localBaseSetup = t.setup ?? null;
              if (!localProviderTouched) {
                localProvider = t.setup?.provider ?? "";
              }
              if (!localApprovalTouched) {
                localApproval = asPermissionMode(t.setup?.approval_mode);
              }
              if (isCurrentPane()) {
                baseSetupRef.current = t.setup ?? null;
                baseStampRef.current += 1;
                if (!providerTouchedRef.current) {
                  // Nobody picked an engine HERE — adopt the thread's current
                  // pick rather than resurrecting the mount-time one.
                  providerRef.current = t.setup?.provider ?? "";
                  modelRef.current = t.setup?.model ?? "";
                  setProvider(providerRef.current);
                }
                if (!approvalTouchedRef.current) {
                  // Same rule for the permission level (v1.329.0).
                  approvalRef.current = asPermissionMode(t.setup?.approval_mode);
                  setApprovalMode(approvalRef.current);
                }
              }
            } catch {
              /* refresh is best-effort — the save still runs */
            }
          }
          const useProvider = isCurrentPane() ? providerRef.current : localProvider;
          const useGrants = isCurrentPane() ? paneGrantsRef.current : localGrants;
          const useExtensions = isCurrentPane() ? paneExtensionsRef.current : localExtensions;
          const useApprovalTouched = isCurrentPane() ? approvalTouchedRef.current : localApprovalTouched;
          const useApproval = isCurrentPane() ? approvalRef.current : localApproval;
          const useBaseSetup = isCurrentPane() ? baseSetupRef.current : localBaseSetup;
          const setup = mergeSetup(
            useBaseSetup,
            snapCwd,
            useProvider,
          );
          // This pane's own approval-card grants join the armed set — the
          // persistence half of "Allow for this conversation".
          if (useGrants.length) {
            setup.tools = unionTools(setup.tools, useGrants);
          }
          // 20-b: and an extension turned on from this pane's card is on in
          // the chat's switches (the chat page shows it on).
          if (useExtensions.length) {
            setup.connectors = unionConnectors(setup.connectors, useExtensions);
          }
          const carried = useExtensions.filter(
            (id) => setup.connectors?.includes(id) ?? false,
          );
          // A level picked HERE is this conversation's posture from now on.
          if (useApprovalTouched) setup.approval_mode = useApproval;
          const body: {
            messages: PaneMessage[];
            setup: PaneThreadSetup;
            title?: string;
            project_id?: string;
          } = {
            messages: msgs, // verbatim — the wire stores bubbles as-is
            setup,
            // Title only on CREATE: a later user rename must survive saves.
            ...(creating ? { title: paneTitle(snapCwd) } : {}),
            // Tag into the project when detected; OMITTED otherwise (an
            // explicit null would deliberately untag — not this pane's call).
            ...(snapProject ? { project_id: snapProject.id } : {}),
          };
          const res = await put<{ id: string }>(
            `/chat/threads/${target.id ? encodeURIComponent(target.id) : "new"}`,
            body,
          );
          target.id = res.id;
          try {
            window.localStorage.setItem(paneThreadKey(snapPaneId), res.id);
          } catch {
            /* ignore */
          }
          if (isCurrentPane()) {
            setThreadId(res.id);
            setSaveFailure(null); // on disk again — retire the chip
            if (carried.length) {
              // 20-b: saved into the chat's switches: the thread's saved
              // switches are the truth from here (read before each turn and
              // each save), so this pane never turns one back on after the
              // chat page turned it off.
              paneExtensionsRef.current = paneExtensionsRef.current.filter(
                (id) => !carried.includes(id),
              );
              baseSetupRef.current = {
                ...(baseSetupRef.current ?? {}),
                connectors: setup.connectors,
              };
              baseStampRef.current += 1;
            }
          }
        } catch (e) {
          // Best-effort for the CONVERSATION (the bubbles stay), never silent
          // (v1.226.0): a swallowed failure was data loss nobody saw.
          if (e instanceof ApiError && e.status === 404) {
            // The thread is gone (deleted from the chat page) — the same
            // reset the load path makes: the next save re-creates it.
            target.id = null;
            try {
              window.localStorage.removeItem(paneThreadKey(snapPaneId));
            } catch {
              /* ignore */
            }
            if (saveTargetRef.current === target && mountedRef.current) setThreadId(null);
          } else if (
            !(e instanceof ApiError && e.status === 0) && // offline: the hint covers it
            saveTargetRef.current === target &&
            mountedRef.current // never a Retry into another box or unmounted pane
          ) {
            setSaveFailure({
              detail: e instanceof Error ? e.message : String(e),
              msgs,
            });
          }
        }
      });
    },
    [cwd, paneId, project],
  );

  // ------------------------------------------------------------- attachments
  // Latest attachments, readable from send()/drop handlers whose closures may
  // be stale (the chat page's attachmentsRef pattern).
  const attachmentsRef = useRef<PaneAttachment[]>(attachments);
  attachmentsRef.current = attachments;

  const addFiles = useCallback(async (files: File[]) => {
    setError(null);
    const room = PANE_MAX_ATTACHMENTS - attachmentsRef.current.length;
    if (room <= 0) {
      setError(`Up to ${PANE_MAX_ATTACHMENTS} files per message.`);
      return;
    }
    const accepted: File[] = [];
    for (const f of files) {
      if (f.size > PANE_MAX_FILE_BYTES) {
        setError(`${f.name} is too large (max 20 MB).`);
        continue;
      }
      if (accepted.length >= room) {
        setError(`Up to ${PANE_MAX_ATTACHMENTS} files per message.`);
        break;
      }
      accepted.push(f);
    }
    if (accepted.length === 0) return;
    const mine = paneGenRef.current;
    uploadCountRef.current += 1;
    setUploading(true);
    try {
      for (const f of accepted) {
        const content_b64 = await readAsBase64(f);
        if (!mountedRef.current || paneGenRef.current !== mine) return;
        const res = await post<{ path: string; name: string }>(
          "/documents/upload",
          { filename: f.name, content_b64 },
        );
        if (!mountedRef.current || paneGenRef.current !== mine) return;
        setAttachments((prev) =>
          prev.length >= PANE_MAX_ATTACHMENTS
            ? prev
            : [...prev, { name: res.name, path: res.path }],
        );
      }
    } catch (e) {
      if (!mountedRef.current || paneGenRef.current !== mine) return;
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      if (paneGenRef.current === mine) {
        uploadCountRef.current = Math.max(0, uploadCountRef.current - 1);
        if (mountedRef.current) setUploading(uploadCountRef.current > 0);
      }
    }
  }, []);

  function onDrop(e: ReactDragEvent<HTMLDivElement>) {
    if (!Array.from(e.dataTransfer?.types ?? []).includes("Files")) return;
    e.preventDefault();
    setDragging(false);
    const files = e.dataTransfer?.files;
    if (files && files.length) void addFiles(Array.from(files));
  }

  function onPaste(e: ReactClipboardEvent<HTMLDivElement>) {
    const files = Array.from(e.clipboardData?.files ?? []);
    const text = e.clipboardData?.getData("text/plain") ?? "";
    // TEXT WINS (the Excel rule, v1.194.0): claim the paste only when the
    // clipboard carries files and NO text flavour — a spreadsheet copy
    // exposes a bitmap alongside its text and must stay a text paste.
    if (files.length === 0 || text) return;
    e.preventDefault();
    void addFiles(files);
  }

  // ---------------------------------------------------------------- sending
  const canCompose =
    !loading && !loadError && (daemon.online || daemon.checking);
  const busy = sending || stream.streaming;

  // ---- status reporting (v1.212.0, peek fields v1.213.0) ------------------
  // Streaming is reported as `busy` (sending || stream.streaming) — the same
  // derivation the composer's spinner uses — so the pre-stream POST window
  // counts as working and the badge never flickers off between the POST
  // landing and the first streamed token. Read `onStatus` through a ref so
  // the page may hand a fresh closure each render without re-firing the
  // effect.
  //
  // The v1.213.0 peek fields are SERVER truth only: `tool` is the last
  // still-RUNNING card of the live stream, `textTail` the tail of the text
  // that actually streamed — both "" while idle, so a finished turn's stale
  // card list can never read as current activity. textTail changes EVERY
  // TOKEN, and one page re-render per token across the whole Build canvas is
  // a render storm — so reports are split in two: transitions (busy /
  // approval / tool) fire immediately, while tail-only changes are paced
  // through a ref-timestamped scheduler to one report per TAIL_REPORT_MS
  // (every report carries the freshest tail; a scheduled trailing report
  // flushes the last tokens of a burst).
  const onStatusRef = useRef(onStatus);
  onStatusRef.current = onStatus;
  const approvalPending = !!stream.approval;
  const runningTool = busy
    ? ([...stream.tools].reverse().find((t) => t.status === "running")?.name ?? "")
    : "";
  // FE-P1-6: read live text through textStore (falling back to stream.text for
  // mocked tests) so token frames update the peek pacer and follow-scroll
  // without re-rendering PaneChat.
  const liveTextNow = stream.textStore ? stream.textStore.get() : stream.text;
  const tail = busy ? textTail(liveTextNow, CHAT_TAIL_CHARS) : "";
  const latestStatusRef = useRef<PaneChatStatus>({
    streaming: busy,
    approval: approvalPending,
    tool: runningTool,
    textTail: tail,
  });
  latestStatusRef.current = {
    streaming: busy,
    approval: approvalPending,
    tool: runningTool,
    textTail: tail,
  };
  const lastTailReportRef = useRef(0);
  const tailTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const reportStatusNow = useCallback(() => {
    if (tailTimerRef.current !== null) {
      clearTimeout(tailTimerRef.current);
      tailTimerRef.current = null;
    }
    // Every report counts as a tail report too — it carries the freshest
    // tail, so the pacer's clock restarts here as well.
    lastTailReportRef.current = Date.now();
    onStatusRef.current?.(latestStatusRef.current);
  }, []);
  const paceTailReport = useCallback(() => {
    const wait = TAIL_REPORT_MS - (Date.now() - lastTailReportRef.current);
    if (wait <= 0) {
      reportStatusNow();
      return;
    }
    if (tailTimerRef.current !== null) return;
    tailTimerRef.current = setTimeout(() => {
      tailTimerRef.current = null;
      reportStatusNow();
    }, wait);
  }, [reportStatusNow]);
  // Transitions report IMMEDIATELY — an approval pause or a tool starting
  // must never wait out the tail pacer.
  useEffect(() => {
    reportStatusNow();
  }, [busy, approvalPending, runningTool, reportStatusNow]);
  // Subscribe to textStore when present: pace peek updates on each flushed
  // frame without triggering a PaneChat render (follow-scroll runs post-commit
  // inside PaneLiveReply via scrollLiveIntoView).
  const scrollLiveIntoView = useCallback(() => {
    endRef.current?.scrollIntoView?.({ behavior: "smooth", block: "end" });
  }, []);
  const textStore = stream.textStore;
  useEffect(() => {
    if (!busy || !textStore) return;
    return textStore.subscribe(() => {
      latestStatusRef.current = {
        ...latestStatusRef.current,
        textTail: textTail(textStore.get(), CHAT_TAIL_CHARS),
      };
      paceTailReport();
    });
  }, [busy, textStore, paceTailReport]);
  // Fallback tail pacer when textStore is absent (mocked useChatStream in tests).
  useEffect(() => {
    if (!busy || textStore) return;
    paceTailReport();
  }, [tail, busy, textStore, paceTailReport]);
  // Hygiene: an unmounted chat is not working on anything — abort any live
  // stream so HTTP reader & 60s stall timer tear down immediately, and never
  // leave a stale "working"/"approval" badge (or peek line) behind.
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      streamRef.current.abort();
      if (tailTimerRef.current !== null) clearTimeout(tailTimerRef.current);
      onStatusRef.current?.({
        streaming: false,
        approval: false,
        tool: "",
        textTail: "",
      });
    };
  }, []);

  async function send() {
    const text = input.trim();
    if (!text || sendingRef.current || busy || !canCompose || uploading) return;
    const myGen = ++turnGenRef.current;
    sendingRef.current = true;
    const atts = attachmentsRef.current;
    setError(null);
    setFailedTurn(null);
    const userMsg: PaneMessage = {
      role: "user",
      content: text,
      ...(atts.length
        ? {
            attachmentNames: atts.map((a) => a.name),
            attachmentPaths: atts.map((a) => a.path),
          }
        : {}),
      // v1.329.0: when it was sent (the changes line's window falls back to
      // it for a reply with no timing).
      at: new Date().toISOString(),
      // Third plan point 1: the question carries the name of the turn that
      // answers it, from its first save.
      turnId: mintTurnId(),
    };
    const history = [...messagesRef.current, userMsg];
    setMessages(history);
    setInput("");
    setAttachments([]);
    setSending(true);
    // v1.339.0: the question is saved as it is sent, so a reload mid-turn
    // still has it — and can follow the turn that answers it.
    queueSave(history);
    await completeTurn(history, atts, undefined, userMsg.turnId, myGen);
  }

  /** Run (or, with `rejoin`, follow) the turn that answers `history`'s last
   *  question, then save the conversation with its reply. */
  async function completeTurn(
    history: PaneMessage[],
    atts: typeof attachmentsRef.current,
    rejoin?: string,
    // Third plan point 1: the name the question was sent with (a Retry
    // passes none and mints a NEW one for the new question/answer pair).
    named?: string,
    gen?: number,
  ) {
    const turnId = rejoin ?? named ?? mintTurnId();
    history = stampQuestion(history, turnId);
    const saveBox = saveTargetRef.current;
    if (!rejoin && !saveBox.id) {
      // A NEW conversation: its first save (queued above) names it; link the
      // turn to it once that lands, in the background.
      void saveChainRef.current
        .then(() =>
          saveBox.id
            ? post(`/chat/turns/${encodeURIComponent(turnId)}/thread`, { thread_id: saveBox.id })
            : undefined,
        )
        .catch(() => {});
    }
    const isStale = () =>
      !mountedRef.current || (gen !== undefined && turnGenRef.current !== gen);
    notePaneTurn(paneId, turnId);
    try {
      if (!rejoin && saveBox.id) {
        // Next leaps 20-b: the chat's extension switches are the truth for
        // THIS turn. Read the thread's saved setup first, so a switch turned
        // off on the chat page since this pane last saved is off here too
        // (the question's save reads it too, but only after this body is
        // built). Bounded and best-effort: on a failure the last known
        // setup stands; a read that a save overtook is dropped.
        const stamp = baseStampRef.current;
        try {
          const t = await get<PaneThreadDetail>(
            `/chat/threads/${encodeURIComponent(saveBox.id)}`,
            { timeoutMs: TURN_SETUP_READ_MS },
          );
          if (baseStampRef.current === stamp && saveTargetRef.current === saveBox) {
            baseSetupRef.current = t.setup ?? null;
          }
        } catch {
          /* the last known setup stands */
        }
        if (isStale()) return;
      }
      const res = await stream.run(
        buildTurnBody({
          history,
          cwd,
          // WHICH pane asked (v1.236.0) — the daemon's ChatBody.pane_id. Without
          // this one line the field exists on both sides and nothing ever sends
          // it, which is the "green suite over an unreachable feature" shape.
          paneId,
          provider: providerRef.current,
          // The thread's pinned model rides with the provider (BC1 D5).
          model: modelRef.current,
          attachments: atts.map((a) => a.path),
          // Stored armed set + this pane's card grants — a granted tool must
          // actually ride later turns or the grant was a lie (BC1 D1).
          tools: unionTools(baseSetupRef.current?.tools, paneGrantsRef.current),
          // Next leaps 20-b: the chat's extension switches (saved, and the
          // ones this pane's cards turned on). The daemon reads them as the
          // truth: an extension that is off asks again before it is used.
          connectors: unionConnectors(baseSetupRef.current?.connectors, paneExtensionsRef.current),
          projectId: project?.id ?? null,
          // The thread's consent posture — an always_ask thread must not run
          // pane turns at the default, nor a yolo one re-ask (BC1 D4).
          // v1.329.0: the permission chip's level (the stored posture until
          // the user picks one here).
          approvalMode: approvalRef.current,
          turnId,
          threadId: saveBox.id,
          // v1.434.0 (Wave 2, F): which screen asked — the chat page's
          // field, so a per-device setting changed here lands on THIS screen.
          deviceId: getDeviceId(),
        }),
        undefined,
        undefined,
        rejoin ? { rejoin } : undefined,
      );
      if (isStale()) return;
      const reply: PaneMessage = {
        role: "assistant",
        content: res.reply,
        turnId, // third plan point 1: the reply carries its turn's name
        ...(res.route ? { route: res.route } : {}),
        ...(res.adapted ? { adapted: res.adapted } : {}),
        ...(res.tools_used?.length ? { toolsUsed: res.tools_used } : {}),
        ...(res.deniedTools?.length ? { deniedTools: res.deniedTools } : {}),
        // Trust (v1.298.0): the chat page's rule — only a LOW posture lands.
        ...(res.trust === "low"
          ? {
              trust: res.trust,
              ...(res.trustReason ? { trustReason: res.trustReason } : {}),
              ...(res.trustNote ? { trustNote: res.trustNote } : {}),
            }
          : {}),
        // Usage (v1.300.0): whitelisted by the done-frame decode.
        ...(res.usage ? { usage: res.usage } : {}),
        ...(res.documents?.length ? { documents: res.documents } : {}),
        ...(res.doors?.length ? { doors: res.doors } : {}),
        // Harness gaps (fix 3): the rest of the chat page's receipt — the
        // approvals given, the older messages left out to fit, a kept
        // preference, the folder's rules and the earlier chats read —
        // decoded the chat page's way and saved under its names, so they
        // show live AND after the pane is reopened.
        ...receiptFacts({
          approved: res.approved,
          refit: res.refit,
          remembered: res.remembered,
          folderRules: res.folderRules,
          threadRefs: res.threadRefs,
        }),
        // v1.329.0 (kept LAST, the receipt rule): the settle time and the
        // turn's steps, timing and thinking, for the work line and the
        // changes line.
        ...paneReplyWork(res, new Date().toISOString()),
      };
      const full = [...history, reply];
      setMessages(full);
      queueSave(full);
    } catch (e) {
      if (isStale()) return;
      // HONEST failure: the error renders as an error; a streamed partial is
      // kept and marked interrupted (never presented as a complete answer);
      // the failed turn still saves so nothing is lost to a pane close.
      const partial = e instanceof StreamError ? e.partial : "";
      const full: PaneMessage[] = partial
        ? [...history, { role: "assistant", content: partial, interrupted: true, turnId }]
        : history;
      setMessages(full);
      queueSave(full);
      // v1.354.0 re-review (G28): the chat page's one sentence for a failed
      // answer (`title. fix`, lib/failureLine), never the server's raw text;
      // a failure that carries no title keeps its message, as before.
      const line = turnErrorText(e);
      setError(line);
      // v1.358.0 (lane 8C): the server's own words, kept for the fold.
      setErrorTech({ text: line, technical: turnErrorTechnical(e) });
      setErrorDetailsOpen(false);
      // v1.353.0 (G51): Retry re-sends THIS turn — the same question and the
      // same files (a followed turn's files are read off its question) — and
      // the question goes back in an empty box for an edit (the chat page's
      // restoreComposerDraft rule; anything typed meanwhile is kept).
      const asked = lastUserOf(history);
      setFailedTurn({
        history,
        atts: atts.length ? atts : attachmentsOf(asked),
        // v1.378.0: read from the typed fix_kind only (lib/failureActions).
        refused: isRefusal(failureFacts(e)),
      });
      if (asked) setInput((cur) => (cur.trim() ? cur : asked.content));
    } finally {
      notePaneTurn(paneId, null);
      if (gen === undefined || turnGenRef.current === gen) {
        sendingRef.current = false;
        if (mountedRef.current) setSending(false);
      }
    }
  }

  /** v1.353.0 (G51): Retry the failed turn — the chat page's retryTurn at
   *  pane scale. The restored draft is retired when it is still exactly the
   *  question being re-sent (anything the user typed is kept); the history
   *  and files are the failed turn's own, so the daemon gets the same
   *  message again. The interrupted partial leaves the screen as the retry
   *  starts (the chat page's completeChat sets the history first), so the
   *  new answer never streams under the old cut-off one; the saved copy
   *  keeps the partial until the new reply is saved over it. */
  function retryTurn() {
    const failed = failedTurn;
    if (!failed || sendingRef.current || busy || !canCompose) return;
    const myGen = ++turnGenRef.current;
    sendingRef.current = true;
    const asked = lastUserOf(failed.history);
    if (asked && input.trim() === asked.content.trim()) setInput("");
    setError(null);
    setFailedTurn(null);
    setMessages(failed.history);
    setSending(true);
    void completeTurn(failed.history, failed.atts, undefined, undefined, myGen);
  }

  /** Engine pick: rides the next turn's body AND persists to the thread setup
   *  right away when a conversation already exists (arming then closing the
   *  pane must not lose the pick). A fresh pane's pick rides the first save.
   *  The stored MODEL pin survives only while the provider stays the same —
   *  a stale model id against a new provider is a routing error waiting to
   *  happen (mirrors mergeSetup's rule exactly). */
  function pickEngine(value: string) {
    providerTouchedRef.current = true;
    setProvider(value);
    providerRef.current = value;
    modelRef.current =
      value === (baseSetupRef.current?.provider ?? "")
        ? (baseSetupRef.current?.model ?? "")
        : "";
    if (messagesRef.current.length > 0 && !loadError) {
      queueSave(messagesRef.current);
    }
  }

  /** "Allow for this conversation" on the mid-turn approval card: remember
   *  the grant so LATER turns arm the tool (body.tools) and the next save
   *  persists it into setup.tools — the card's "stops asking here" promise.
   *  (The daemon already grants the REST OF THIS TURN server-side.) */
  function armFromApproval(tool: string, extension?: UseExtension) {
    if (extension) {
      // Next leaps 20-b: the card asked to use an extension in this chat.
      // "Allow for this chat" turns THE EXTENSION on, as the chat page's
      // Tools menu › Connections does; the carded tool is never armed by
      // name (a changer a lookup found keeps its card each call).
      if (!paneExtensionsRef.current.includes(extension.id)) {
        paneExtensionsRef.current = [...paneExtensionsRef.current, extension.id];
      }
    } else if (!paneGrantsRef.current.includes(tool)) {
      paneGrantsRef.current = [...paneGrantsRef.current, tool];
    }
    // Persist right away on an existing conversation — granting then closing
    // the pane must not lose the grant.
    if (messagesRef.current.length > 0 && !loadError) {
      queueSave(messagesRef.current);
    }
  }

  /** The permission chip (v1.329.0): rides the next turn's body AND persists
   *  to the thread's setup right away when a conversation exists (picking a
   *  level then closing the pane must not lose it); a fresh pane's pick rides
   *  the first save. This pane's conversation only: the chat page's default
   *  for new chats is left as it is. */
  function pickPermission(mode: PermissionMode) {
    approvalTouchedRef.current = true;
    approvalRef.current = mode;
    setApprovalMode(mode);
    if (messagesRef.current.length > 0 && !loadError) {
      queueSave(messagesRef.current);
    }
  }

  // Keep the newest bubble in view (guarded — jsdom has no scrollIntoView).
  // Live streaming scroll runs post-commit in PaneLiveReply via scrollLiveIntoView.
  useEffect(() => {
    endRef.current?.scrollIntoView?.({ behavior: "smooth", block: "end" });
  }, [messages, stream.text]);

  // v1.329.0: the approval sits in the composer's place. When it is
  // answered, the composer comes back; give it the caret when the card took
  // the focus with it (focus fell to the page) and this pane is on screen.
  // A pane hidden behind its terminal never takes the focus.
  const hadAskRef = useRef(false);
  useEffect(() => {
    const had = hadAskRef.current;
    hadAskRef.current = approvalPending;
    if (!had || approvalPending) return;
    const ae = document.activeElement;
    const pageHasIt = !ae || ae === document.body || ae === document.documentElement;
    if (pageHasIt && onScreen(rootRef.current)) boxRef.current?.focus({ preventScroll: true });
  }, [approvalPending]);

  const engines = engineOptions(daemon.health?.providers);
  // A restored pick whose provider is currently offline still shows as ITSELF
  // (labelled), never silently swapped to Default — the no-auto-switch rule.
  const pickedUnavailable =
    provider !== "" && !engines.some((e) => e.id === provider);
  const folder = paneBasename(cwd) || cwd;
  const offline = !daemon.checking && !daemon.online;
  const sendReady = canCompose && !busy && !uploading && !!input.trim();
  const engineName =
    provider === ""
      ? "Default"
      : (engines.find((e) => e.id === provider)?.label ??
        `${engineLabel(provider)} (offline)`);

  return (
    <div
      ref={rootRef}
      data-testid="pane-chat"
      className={`relative flex h-full min-h-0 flex-col ${
        dragging ? "ring-1 ring-accent/50" : ""
      }`}
      onDragEnter={(e) => {
        if (Array.from(e.dataTransfer?.types ?? []).includes("Files")) {
          e.preventDefault();
          setDragging(true);
        }
      }}
      onDragOver={(e) => {
        if (Array.from(e.dataTransfer?.types ?? []).includes("Files"))
          e.preventDefault();
      }}
      onDragLeave={(e) => {
        const to = e.relatedTarget as Node | null;
        if (!to || !e.currentTarget.contains(to)) setDragging(false);
      }}
      onDrop={onDrop}
      onPaste={onPaste}
    >
      {/* ------------------------------------------------------- transcript */}
      <div
        data-testid="pane-chat-transcript"
        className="min-h-0 flex-1 space-y-4 overflow-y-auto px-3 py-3"
      >
        {offline ? <OfflineHint /> : null}
        {loadError ? (
          <div className="space-y-2">
            <ErrorNote>{loadError}</ErrorNote>
            <button
              type="button"
              onClick={() => setLoadNonce((n) => n + 1)}
              className={PANE_GHOST_BUTTON}
            >
              Retry loading
            </button>
          </div>
        ) : null}
        {loading ? (
          <div className="flex items-center gap-2 text-xs text-zinc-500">
            <Loader2 size={12} className="animate-spin" /> Loading conversation…
          </div>
        ) : null}
        {messages.map((m, i) =>
          m.role === "user" ? (
            <div key={i} className="flex justify-end">
              {/* Calm chat (v1.329.0): your message is a tinted bubble with
                  no border, the chat page's look at pane scale. */}
              <div data-testid="pane-user-bubble" className={PANE_USER_BUBBLE}>
                {m.content}
                {m.attachmentNames?.length ? (
                  <div className="mt-1.5 flex flex-wrap gap-1">
                    {m.attachmentNames.map((n) => (
                      <span
                        key={n}
                        className="inline-flex items-center gap-1 rounded-full bg-white/[0.06] px-2 py-0.5 text-[11px] text-zinc-400"
                      >
                        <Paperclip size={9} /> {n}
                      </span>
                    ))}
                  </div>
                ) : null}
              </div>
            </div>
          ) : (
            <div key={i} className="min-w-0">
              {/* v1.329.0: the work behind the answer, folded into the chat
                  page's ONE quiet line ("Worked for 3.2 s · read 2 files");
                  nothing for a reply with none. */}
              <WorkLine {...paneWorkInput(m)} />
              <PaneMarkdown text={m.content} />
              {m.interrupted ? (
                <div className="mt-1 flex items-center gap-1.5 text-[11px] text-tone-warn">
                  <CircleAlert size={11} /> interrupted — this answer is
                  incomplete
                </div>
              ) : null}
              {/* RUN-IN-TERMINAL (BC2): one action row per language-tagged
                  shell fence, rendered UNDER the markdown rather than inside
                  it — one renderer for the block text (the mocked-markdown
                  test idiom, and no fragile children-extraction from
                  react-markdown's tree). No onRunCommand prop = no terminal
                  behind this chat = no buttons at all. */}
              {onRunCommand
                ? runnableBlocks(m.content).map((b, bi) => {
                    const key = `${i}:${bi}`;
                    const first = b.code.split("\n")[0];
                    const more = b.code.includes("\n");
                    return (
                      <div key={key} className="mt-1.5">
                        <div
                          data-testid="pane-run-block"
                          className={`flex items-center gap-2 ${PANE_QUIET_ROW}`}
                        >
                          <code className="min-w-0 flex-1 truncate font-mono text-[11px] text-zinc-400">
                            {first}
                            {more ? " …" : ""}
                          </code>
                          <button
                            type="button"
                            onClick={() => runBlock(key, b.code)}
                            className={`${PANE_GHOST_BUTTON} text-accent-soft hover:bg-accent/10 hover:text-accent-soft`}
                          >
                            <Play size={10} /> Run in terminal
                          </button>
                        </div>
                        {runNotes[key] ? (
                          <div className="mt-1 flex items-center gap-1.5 text-[11px] text-tone-warn">
                            <CircleAlert size={11} /> {runNotes[key]}
                          </div>
                        ) : null}
                      </div>
                    );
                  })
                : null}
              {/* v1.329.0: WHAT THE REPLY CHANGED, the chat page's line
                  ("2 files changed +14 −3", each file opening its diff).
                  Only a reply whose documents list paths has a window; it is
                  asked once, when the reply is on screen. Undo is the pane's
                  own (the same confirm and journal row as the receipt's
                  file rows below). */}
              <ReplyChanges
                turn={paneTurnWindow(messages, i)}
                undoFor={undoStateFor}
                onUndo={(actionId, path) => undoNewestWrite(actionId, path, i)}
              />
              {/* Server-truth receipt + doors — the shared components, verbatim.
                  v1.353.0 (G51): the chat page's receipt, word for word —
                  "answered by <model> · 2 files", opening onto the steps,
                  the timing and each file with Open + Undo. It replaced the
                  pane's own changed-file cards, so a file is listed once at
                  rest (the changes line above names what changed; the
                  receipt counts it). The row wraps, so the detail opens on
                  its own line under it, as on /chat. */}
              <div data-testid="pane-reply-receipt" className="mt-1 flex min-w-0 flex-wrap items-center empty:hidden">
                <TurnReceipt
                  inline
                  modelName={answeredModelName(m.route, catalog.models)}
                  route={m.route}
                  adapted={m.adapted}
                  toolsUsed={m.toolsUsed}
                  deniedTools={m.deniedTools}
                  trust={m.trust}
                  trustReason={m.trustReason}
                  trustNote={m.trustNote}
                  usage={m.usage}
                  steps={m.steps}
                  timing={m.timing}
                  documents={m.documents}
                  onOpenDocument={(path) => void openDoc(path)}
                  undoFor={undoStateFor}
                  onUndo={(actionId, path) => undoNewestWrite(actionId, path, i)}
                  // Harness gaps (fix 3): every receipt fact the chat page
                  // passes, read off the saved reply (decoded again: the
                  // thread crossed a JSON boundary).
                  {...receiptFacts(m)}
                />
              </div>
              <DoorsStrip doors={m.doors} />
            </div>
          ),
        )}
        {stream.streaming ? <PaneLiveReply stream={stream} onGrow={scrollLiveIntoView} /> : null}
        {error ? <ErrorNote>{error}</ErrorNote> : null}
        {/* v1.358.0 (wave 8, lane 8C): the failure's technical detail,
            FOLDED under a quiet "Details" toggle (the chat page's fold, the
            same words), never forced on the reader. Only for THIS line. */}
        {error && errorTech && errorTech.text === error && errorTech.technical ? (
          <div data-testid="pane-chat-error-details" className="grid gap-1">
            <button
              type="button"
              data-testid="pane-chat-error-details-toggle"
              aria-expanded={errorDetailsOpen}
              aria-controls={errorDetailsOpen ? `pane-chat-error-details-${paneId}` : undefined}
              onClick={() => setErrorDetailsOpen((v) => !v)}
              className="inline-flex w-fit items-center gap-1 rounded-md px-1.5 py-1 text-[11px] text-zinc-500 transition-colors hover:text-zinc-300 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 motion-reduce:transition-none"
            >
              <ChevronRight
                size={11}
                aria-hidden="true"
                className={`transition-transform motion-reduce:transition-none ${errorDetailsOpen ? "rotate-90" : ""}`}
              />
              {DETAILS_WORDS}
            </button>
            {errorDetailsOpen ? (
              <pre
                id={`pane-chat-error-details-${paneId}`}
                data-testid="pane-chat-error-details-text"
                className="max-h-40 overflow-y-auto whitespace-pre-wrap break-all font-mono text-[11px] leading-4 text-zinc-500"
              >
                {errorTech.technical}
              </pre>
            ) : null}
          </div>
        ) : null}
        {/* v1.353.0 (G51): a failed turn can be re-sent where it failed —
            the chat page's Retry, at pane scale (a quiet ghost press).
            v1.378.0: never after a SAFETY REFUSAL — the provider judges the
            whole conversation, so a re-send is declined again; the line's
            sentence says the way out. */}
        {failedTurn && !busy && !failedTurn.refused ? (
          <div className="flex">
            <button
              type="button"
              data-testid="pane-chat-retry"
              onClick={retryTurn}
              disabled={!canCompose}
              title="Re-send the last message"
              className={PANE_GHOST_BUTTON}
            >
              <RefreshCw size={10} aria-hidden="true" /> Retry
            </button>
          </div>
        ) : null}
        <div ref={endRef} />
      </div>

      {/* --------------------------------------------------------- composer
          v1.329.0 (calm chat): ONE card holds the box, the Engine chip, the
          folder / project chip and a round send button. No border line above
          it. A mid-turn approval takes the card's place (below). */}
      <div className="flex max-h-[75%] min-h-0 shrink-0 flex-col px-3 pb-3 pt-1">
        {/* AUTOSAVE FAILED (v1.226.0): persistent + dismissible — what is on
            screen is NOT on disk until Retry succeeds. */}
        {saveFailure ? (
          <div
            role="status"
            className="mb-1.5 flex items-center gap-2 px-1 text-[11px] text-tone-warn"
          >
            <span className="min-w-0 flex-1">
              Couldn&apos;t save this conversation: {saveFailure.detail}
            </span>
            <button
              type="button"
              onClick={() => {
                const { msgs } = saveFailure;
                setSaveFailure(null);
                queueSave(msgs);
              }}
              className={PANE_GHOST_BUTTON}
            >
              Retry
            </button>
            <button
              type="button"
              aria-label="Dismiss save warning"
              onClick={() => setSaveFailure(null)}
              className="shrink-0 text-zinc-500 hover:text-zinc-200"
            >
              <X size={10} />
            </button>
          </div>
        ) : null}
        {/* MID-TURN APPROVAL (BC1 D1): the daemon paused this turn on an
            ask-tier tool — npm/git/docker asks are EXACTLY Build-pane
            language, and auto_tools arms them. Without this card the pause
            is invisible for up to 180s and the model answers around a
            refusal the user never saw. Same component, same POST, same
            grant store as the big page; the hook clears it on the
            approval_resolved frame (or when the stream ends).
            v1.329.0: drawn in the composer's place, like the chat page's
            dock. The composer stays mounted (hidden + inert), so the draft
            is exactly as it was when the question is answered. */}
        {stream.approval ? (
          <PaneAsk
            approval={stream.approval}
            onConversation={armFromApproval}
            paneRoot={rootRef}
          />
        ) : null}
        <PageQuestion
          state={undoQuestion.state}
          onAnswer={undoQuestion.answer}
          testId="pane-undo-confirm"
          className="mb-1.5"
        />
        <div
          ref={composerRef}
          data-testid="pane-chat-composer"
          inert={approvalPending}
          aria-hidden={approvalPending || undefined}
          className={`${approvalPending ? "hidden" : "flex"} ${PANE_COMPOSER_CARD}`}
        >
          {attachments.length > 0 ? (
            <div className="flex flex-wrap gap-1.5 px-3 pt-2.5">
              {attachments.map((a, i) => (
                <span
                  key={a.path}
                  className="inline-flex items-center gap-1.5 rounded-full bg-white/[0.06] px-2.5 py-1 text-[11px] text-zinc-300"
                >
                  <Paperclip size={10} className="text-accent-soft" />
                  <span className="max-w-[160px] truncate">{a.name}</span>
                  <button
                    type="button"
                    aria-label={`Remove ${a.name}`}
                    className="text-zinc-500 hover:text-zinc-200"
                    onClick={() =>
                      setAttachments((prev) => prev.filter((_, j) => j !== i))
                    }
                  >
                    <X size={10} />
                  </button>
                </span>
              ))}
            </div>
          ) : null}
          {uploading ? (
            <div className="flex items-center gap-1.5 px-3.5 pt-2 text-[11px] text-zinc-500">
              <Loader2 size={10} className="animate-spin" /> Uploading…
            </div>
          ) : null}
          <textarea
            ref={boxRef}
            aria-label="Message"
            placeholder={`Build in ${folder}…`}
            value={input}
            disabled={!canCompose}
            rows={2}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void send();
              }
            }}
            className={PANE_COMPOSER_BOX}
          />
          <div className="flex min-w-0 items-center gap-1 px-2 pb-2">
            {/* The Engine choice: a quiet chip, transparent at rest, that
                hugs its words. The native select stays (keyboard, screen
                reader, the same value the tests and the save path read),
                laid invisibly over the chip so a press opens it. */}
            <span
              data-testid="pane-chat-engine"
              className={`${composerChipClass(provider !== "")} relative min-w-0 max-w-[45%] pr-1.5 text-[12px] focus-within:ring-1 focus-within:ring-accent/50`}
            >
              <span className="min-w-0 truncate">{engineName}</span>
              <ChevronDown size={12} aria-hidden className="shrink-0 text-zinc-500" />
              <select
                aria-label="Engine"
                value={provider}
                onChange={(e) => pickEngine(e.target.value)}
                title={`Which model answers here: ${engineName}`}
                className="absolute inset-0 h-full w-full cursor-pointer appearance-none opacity-0"
              >
                <option value="">Default</option>
                {engines.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.label}
                  </option>
                ))}
                {pickedUnavailable ? (
                  <option value={provider}>{engineLabel(provider)} (offline)</option>
                ) : null}
              </select>
            </span>
            {/* v1.329.0: the chat page's ONE permission chip, for this pane's
                conversation. The level rides every pane turn (the stream lane
                gates a pane turn on it exactly as a /chat turn) and is saved
                with the thread. A narrow pane shows only the shield. */}
            <span
              data-testid="pane-chat-permission"
              data-compact={composerNarrow ? "true" : undefined}
              className={`inline-flex shrink-0 ${composerNarrow ? PANE_PERMISSION_COMPACT : ""}`}
            >
              <PermissionChip
                value={approvalMode}
                onChange={pickPermission}
                disabled={!canCompose}
                iconOnlyOnPhone
              />
            </span>
            <div className="flex min-w-0 flex-1 items-center gap-0.5 overflow-hidden">
              {project ? (
                <span
                  data-testid="pane-chat-project"
                  className="inline-flex h-[30px] min-w-0 items-center gap-1 rounded-lg px-2 text-[12px] text-accent-soft"
                  title={`Grounded in project ${project.name}`}
                >
                  <FolderKanban size={12} className="shrink-0" />
                  <span className="truncate">{project.name}</span>
                </span>
              ) : (
                <>
                  <span
                    className="min-w-0 shrink-[4] truncate px-1 text-[12px] text-zinc-500"
                    title={cwd}
                  >
                    {folder}
                  </span>
                  {cwd ? (
                    // v1.329.0: a narrow pane shows only the icon, so the
                    // folder name keeps its room beside the permission
                    // shield (it read "H…" at 390px). The name is still
                    // said to a screen reader and on hover.
                    <button
                      type="button"
                      data-testid="pane-chat-make-project"
                      data-compact={composerNarrow ? "true" : undefined}
                      aria-label={composerNarrow ? "Make this a project" : undefined}
                      onClick={() => void makeProject()}
                      disabled={makingProject}
                      title="Creates a project rooted in this folder, so this chat, the assist bar and any agent handed work here are grounded in it"
                      className={`inline-flex h-[30px] min-w-[30px] items-center gap-1.5 overflow-hidden rounded-lg px-2 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:cursor-not-allowed disabled:opacity-40 ${composerNarrow ? "shrink-0 justify-center" : "shrink"}`}
                    >
                      <FolderKanban size={12} className="shrink-0" />
                      {composerNarrow ? null : (
                        <span data-testid="pane-chat-make-project-words" className="min-w-0 truncate">
                          {makingProject ? "Making…" : "Make this a project"}
                        </span>
                      )}
                    </button>
                  ) : null}
                </>
              )}
              {threadId ? (
                <span className="shrink-0 px-1 text-[11px] text-zinc-600">saved</span>
              ) : null}
            </div>
            <button
              type="button"
              aria-label="Send"
              title="Send (Enter)"
              disabled={!canCompose || busy || uploading || !input.trim()}
              onClick={() => void send()}
              className={paneSendClass(sendReady)}
            >
              {busy ? (
                <Loader2 size={14} className="animate-spin" />
              ) : (
                <ArrowUp size={15} strokeWidth={2.4} />
              )}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
