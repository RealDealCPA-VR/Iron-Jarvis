"use client";

/**
 * BUILD › CODE (v1.409.0): the REAL Claude Code or Codex, chosen by name and
 * driven from a GUI — Build's answer to the user's "an app like the chat's
 * Code view, but it runs the Claude or the Codex tool itself" (t3code was
 * the reference). The tool runs EVERYTHING itself (its tools, settings,
 * permission rules, its own saved session — `claude --resume` and
 * `codex resume` open the same conversation in a terminal); Iron Jarvis
 * starts it, draws what it does and answers its permission questions with
 * the user's own answer.
 *
 * LEFT: the sessions, grouped by folder; each row names its tool and the
 * account it runs on (a row the daemon found in the tool's own saved
 * sessions says so). v1.412.0: New session (and an empty stage) is the
 * composer at once — components/buildCode/StartComposer: type, and the chips
 * under it choose the folder (none by default; Windows' own picker), the tool,
 * the account (asked only when the tool has more than one login), the mode,
 * the model and the effort. Send makes the session and sends the words.
 *
 * CENTRE: the conversation (components/buildCode/CodeConversation), and the
 * composer — or, while the tool waits on the user, its question in the
 * composer's place (components/buildCode/CodeAskCard; the composer stays
 * mounted, hidden and inert, so a draft survives). Chips: tool · model,
 * effort, mode (Full access takes two presses and is sent with
 * `confirm: true`), account. `/` lists the tool's own commands, `@` the
 * folder's files. Stop interrupts the tool. ⋯ → Open in terminal, Rename,
 * Delete (two presses; v1.420.0, fix plan C4.10), and a search over the
 * list's titles and folders.
 *
 * v1.412.0 (the user: "I cant copy and past images into the build modules
 * </> code … the permission blocker does not allow change to auto-- allow
 * all, should be changeable mid session and the ability to steer work"):
 * PICTURES — paste, drop or the paperclip, through the chat's own upload
 * contract (components/harness/HarnessAttachments: POST /documents/upload,
 * pasted pictures renamed, thumbnails, a send waits for its uploads); a
 * picture alone is a message. THE MODE — the chip stays reachable while the
 * tool waits on a card (it sits beside the card), and the daemon starts every
 * Claude Code able to switch to Full access later. NOTES — Enter while it
 * works sends a NOTE (POST …/steer) through the tool's own way of taking one;
 * the note is drawn in order, and one the tool never read comes back to the
 * box with words.
 *
 * THE TURN IS IRON JARVIS'S (the durable-turn rule): closing the page never
 * stops it; opening a session whose turn still runs follows it again
 * (`GET …/turns/{turn_id}/stream`).
 *
 * Every read and write goes through lib/api's helpers; the streams through
 * lib/useChatStream's `streamSSE` (frames read by its `onFrame` tap).
 */

import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MutableRefObject,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import Link from "next/link";
import { closeChatSlot, useChatSlot } from "@/lib/sidebarSlot";
import { CODING_BOARD_HREF, OPEN_BOARD_LABEL, OPEN_BOARD_TITLE } from "@/lib/codingBoard";
// Next leaps 41-d: "Send to <computer>" for a Build › Code session (41-c's card).
import { SendToComputer } from "@/components/chat/SendToComputer";
import { ASK_THE_COUNCIL, ASK_THE_COUNCIL_RUNNING, CodeCouncilAsk } from "@/components/council/CodeCouncil";
import { codeHint, computersThatTakeChats, sendToLabel } from "@/lib/handOver";
import { decodePeers } from "@/lib/otherComputers";
import type { TerminalInfo } from "@/lib/types";
import {
  AlertTriangle,
  ChevronDown,
  Hexagon,
  History,
  FolderOpen,
  Loader2,
  MoreHorizontal,
  Plus,
  Search,
  Server,
  ShieldAlert,
  X,
} from "lucide-react";
import { ApiError, del, get, patch, post, put } from "@/lib/api";
import { clearDraft, readDraft, writeDraft } from "@/lib/chatDrafts";
import { statusWords } from "@/lib/statusWords";
import { ConfirmButton } from "@/components/ui";
import { streamSSE } from "@/lib/useChatStream";
import { mintTurnId } from "@/lib/turnRejoin";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { StartComposer, lastPick } from "@/components/buildCode/StartComposer";
import { PiConfigModal } from "@/components/buildCode/PiConfigModal";
import { MultiHarnessTeamModal } from "@/components/buildCode/MultiHarnessTeamModal";
import { CliUpdatesModal } from "@/components/buildCode/CliUpdatesModal";
import {
  CliUpdatesMenuItem,
  ConfigurePiMenuItem,
  MultiToolTeamMenuItem,
  PrewarmMenuToggle,
  readPrewarmOnOpen,
  writePrewarmOnOpen,
} from "@/components/buildCode/SessionControls";
import { cliUpdatedBannerWords, fetchCliStatus, formatCliVersion, restartSessionCli } from "@/lib/buildCliUpdates";
import {
  TEAM_POLL_MS,
  decodeTeamStatus,
  teamStageLabel,
  teamStatusPath,
  type TeamRun,
} from "@/lib/buildMultiTeam";
import { SessionEditorProvider } from "@/components/harness/OpenInEditor";
import { scrollToLatest, useRepinOnGrowth } from "@/lib/transcriptRepin";
import { TAKES_TYPING } from "@/lib/dockAsk";
import { HARNESS_COLUMN } from "@/components/harness/harnessLook";
import {
  CodeComposer,
  type CodeComposerHandle,
  type ComposerPayload,
  type SessionDraft,
} from "@/components/buildCode/CodeComposer";
import { CodeConversation, typedShowMeTurn, worksInOwnCopy, type MessageActions } from "@/components/buildCode/CodeConversation";
import { requestShowMe } from "@/lib/replyPictures";
import type { ProofActions } from "@/components/buildCode/ProofLine";
import type { CiActions } from "@/lib/buildCodeCi";
import { checkAnswerPath, proofShape } from "@/lib/buildAppProof";
import { ReplyGit } from "@/components/buildCode/ReplyGit";
import { RewindDialog } from "@/components/buildCode/RewindDialog";
import {
  BRANCH_ROW,
  BRANCH_ROW_TITLE,
  UNDO_REWIND,
  UNDO_REWIND_CONFIRM,
  UNDO_REWIND_TITLE,
  UNDO_REWIND_WORDS,
  decodeBranch,
  decodeBranchAnswer,
  decodeRewindPlan,
  type BranchAnswer,
  type BranchFacts,
  type RewindPlan,
} from "@/lib/buildAppBranch";
import { CodePanes } from "@/components/buildCode/CodePanes";
import { eventsHaveSwarm } from "@/lib/buildSwarm";
import type { SessionTerminalApi } from "@/components/harness/HarnessPanes";
import { createSession } from "@/lib/buildSessions";
import { buildSessionHref } from "@/lib/buildLinks";
import { WorkingSign } from "@/components/buildCode/WorkingSign";
import { ArchiveSummaryCard } from "@/components/buildCode/ArchiveSummary";
import {
  ARCHIVE_FAILED,
  ARCHIVE_ROW,
  ARCHIVE_ROW_TITLE,
  ARCHIVE_RUNNING_TITLE,
  archiveSummaryError,
  archiveSummaryFacts,
  type ArchiveSummaryFacts,
} from "@/lib/buildArchive";
import { CodeAskCard, type CodeAnswer } from "@/components/buildCode/CodeAskCard";
import { MENU_BUTTON_HOVER_FADE, useMenuClose } from "@/components/buildCode/useMenuClose";
import {
  ArchiveDropZone,
  ArchiveGlowButton,
  ArchivedNote,
  LandedIcon,
  LandedRing,
  startRowDrag,
  useArchiveDrag,
  useArchivedNote,
} from "@/components/archive/ArchiveKit";
import {
  BUILD_SESSION_DRAG_TYPE,
  FOLDER_DRAG_TYPE,
  archivePlan,
  archivedNoteWords,
  dropWords,
  folderArchiveWords,
  type ArchiveDrag,
  type ArchiveRow,
} from "@/lib/harnessArchive";
import { type HarnessFile } from "@/components/harness/HarnessAttachments";
import {
  buildCodeCommentsKey,
  clearComments,
  commentsBody,
  getComments,
  isTypedCommand,
  restoreComments,
  takeComments,
  type CodeComment,
  type CommentBody,
} from "@/lib/codeComments";
import {
  OPEN_IN_TERMINAL,
  accountWords,
  appliedNextWords,
  appliedNow,
  compactEvents,
  cutForRejoin,
  decodeDiskSessions,
  diskListPath,
  diskRowLine,
  firstMessageTitle,
  droppedWords,
  folderKey,
  isArchived,
  isFullAccess,
  modeLabel,
  reconcileSettledEvents,
  resolvedAsksCount,
  reuseItems,
  decodeCodeEvent,
  decodeItemText,
  decodeCodeSession,
  decodeCodeSessionView,
  decodeCodeSessions,
  decodeTryChoices,
  decodeCodingTools,
  changeLines,
  foldConversationFrom,
  type FoldMemo,
  groupByFolder,
  keepsLastOf,
  piFolderOf,
  PI_FOLDER_LOAD_LABEL,
  PI_FOLDER_SKIP_LABEL,
  type PiFolder,
  sessionFolderWords,
  sessionRowLine,
  backgroundRereadMs,
  CODE_SEEN_BEAT_MS,
  closeToolWords,
  sessionTitle,
  conversationMarkdown,
  EXPORT_NOTHING,
  EXPORT_NOT_READ,
  EXPORT_READING,
  exportGapWords,
  hasExportableItems,
  exportFileName,
  STEER_RETURNED_WORDS,
  toolChoiceWords,
  toolLabel,
  type CodeEvent,
  type CodeSession,
  type CodeSessionView,
  type CodeHelper,
  type CodingTool,
  type ConvItem,
  type DiskSession,
  type OpenAsk,
  type ToolCommand,
  type TryChoice,
} from "@/lib/buildApp";
import {
  LOAD_EARLIER,
  commandHints,
  collectAllEvents,
  decodeEventsPage,
  EXPORT_PAGE_LIMIT,
  decodeQueue,
  earlierStepsWords,
  effortWhileRunning,
  eventsPagePath,
  modelWhileRunning,
  olderOf,
  prependEvents,
  queuedBackWords,
  queuedLine,
  wordsBack,
  type OlderInfo,
  type QueuedMessage,
} from "@/lib/buildAppHistory";
import { REWINDOW_AT, SHOW_EARLIER, hiddenMessages, hiddenWords, windowStart } from "@/lib/codeWindow";

/** The wire's own paths (the daemon's names; never shown). */
const API = "/build/app";
const SESSIONS = `${API}/sessions`;
const TOOLS = `${API}/harnesses`;
/** v1.429.0: how often (and how many times) the tool list is read again while
 *  a tool's model list is still being read (Pi answers in about a second). */
export const TOOLS_REREAD_MS = 2_000;
/** v1.475.0: opening the model picker reads the tools' lists again, at most
 *  this often (the page's first read counts). */
export const PICKER_REREAD_MS = 60_000;
export const TOOLS_REREAD_TRIES = 5;

/** How often the list is read again while it is on screen. */
export const CODE_LIST_REREAD_MS = 15_000;
/** How often a session whose running turn is not named is read again. */
export const CODE_RUNNING_REREAD_MS = 2_000;
/** While Iron Jarvis is not answering mid-reply: how often to look again
 *  (the reply is followed again once it is back). */
export const CODE_LOST_REREAD_MS = 3_000;
/** v1.422.0 review: while a limit card WAITS by itself (it carries the reply
 *  on at the reset, or on another account of the group, with nobody
 *  pressing anything), how often the open session is read again — so the
 *  carried-on reply shows here as it runs. */
export const CODE_WAIT_REREAD_MS = 15_000;
// v1.412.0: the mode chip lives in its own file (the start composer uses it
// too); its two-press timings are re-exported here, where tests read them.
export { FULL_ARM_GUARD_MS, FULL_DISARM_MS, ModeChip } from "@/components/buildCode/ModeChip";
import { type PickerControl, type PickerField } from "@/components/buildCode/ModelPicker";
import { RemoteChip as RawRemoteChip } from "@/components/RemoteChip";
const RemoteChip = memo(RawRemoteChip);
import { HandoffWaiting, SwitchConfirm } from "@/components/buildCode/ToolSwitch";
import {
  SWITCH_ANSWER_LOST,
  SWITCH_ANSWER_UNREAD,
  SWITCH_CHANGED,
  SWITCH_FAILED,
  SWITCH_PLAN_UNREAD,
  decodeHandoffPending,
  decodeSwitchAnswer,
  isChangedRefusal,
  isSwitchRefusal,
  pendingFromPlan,
  sameHandoffPending,
  sameSwitchChoice,
  switchPreference,
  switchTool,
  type HandoffPending,
  type SwitchAnswer,
  type SwitchChoice,
  type SwitchPlan,
  type SwitchPreference,
} from "@/lib/buildAppSwitch";
import { ModeChip } from "@/components/buildCode/ModeChip";
import { decodeCarry, type CarryFacts } from "@/lib/buildCodeCarry";
import { LOOKING_BEAT_MS, noteLooking, stopLooking } from "@/lib/buildWatching";
import { JarvisToolsChip, ProfileShareOffer } from "@/components/buildCode/JarvisTools";
import { HelperLines } from "@/components/buildCode/HelperLines";
// v1.426.0 (Wave 6 lane B, E5): a folder's defaults for new sessions.
import { FolderDefaultsButton, FolderDefaultsPanel } from "@/components/folders/FolderDefaultsPanel";
import { readFolderDefaults, toolDefaultsWords, type ToolDefaults } from "@/lib/folderDefaults";
import {
  BUILD_CODE_PANE_WIDTH_KEY,
  PANE_WIDTH_CLASS,
  PaneEdge,
  paneWidthStyle,
  usePaneWidth,
} from "@/components/PaneEdge";
/** "At the bottom" for the transcript, in pixels. */
const BOTTOM_SLACK_PX = 48;
/** Once detached by upward scroll, stay detached until within this tight band of bottom. */
const REATTACH_SLACK_PX = 8;
/** Client-side LRU cache cap for decoded `CodeSessionView` entries. */
export const SESSION_CACHE_MAX = 20;

export interface SessionCacheEntry {
  view: CodeSessionView;
  summaryFacts: ArchiveSummaryFacts | null;
  handoffPending: HandoffPending | null;
  branch: BranchFacts | null;
  carryFacts: CarryFacts;
  hints: Record<string, string>;
  queued: QueuedMessage[];
  older: OlderInfo;
}

export function lruGet<K, V>(map: Map<K, V>, key: K): V | undefined {
  const hit = map.get(key);
  if (hit === undefined) return undefined;
  map.delete(key);
  map.set(key, hit);
  return hit;
}

export function lruSet<K, V>(map: Map<K, V>, key: K, val: V, max: number = SESSION_CACHE_MAX): void {
  if (map.has(key)) map.delete(key);
  map.set(key, val);
  while (map.size > max) {
    const oldest = map.keys().next().value;
    if (oldest === undefined) break;
    map.delete(oldest);
  }
}

/** Structural equality check for 15s `readList()` polls so unchanged session
 *  lists keep their reference and skip re-rendering the sidebar. */
export function sameCodeSessions(prev: readonly CodeSession[] | null, next: readonly CodeSession[]): boolean {
  if (!prev || prev.length !== next.length) return false;
  for (let i = 0; i < prev.length; i += 1) {
    const a = prev[i];
    const b = next[i];
    if (
      a.id !== b.id ||
      a.tool !== b.tool ||
      a.folder !== b.folder ||
      a.title !== b.title ||
      a.account !== b.account ||
      a.accountName !== b.accountName ||
      a.model !== b.model ||
      a.effort !== b.effort ||
      a.mode !== b.mode ||
      a.toolSessionId !== b.toolSessionId ||
      a.updatedAt !== b.updatedAt ||
      a.archivedAt !== b.archivedAt ||
      a.lastError !== b.lastError ||
      a.source !== b.source ||
      a.running !== b.running ||
      a.waiting !== b.waiting ||
      a.background !== b.background ||
      a.backgroundHelpers !== b.backgroundHelpers ||
      a.selfReply !== b.selfReply ||
      a.ciWatching !== b.ciWatching ||
      a.ciUnset !== b.ciUnset ||
      a.keepNote !== b.keepNote ||
      a.stoppedNote !== b.stoppedNote ||
      a.noFolder !== b.noFolder ||
      a.handedFrom !== b.handedFrom ||
      a.canBranch !== b.canBranch ||
      a.checking !== b.checking ||
      a.picturing !== b.picturing ||
      a.checkout !== b.checkout ||
      a.pullRequestUrl !== b.pullRequestUrl ||
      a.hasSwarm !== b.hasSwarm ||
      a.cliUpdatedFrom !== b.cliUpdatedFrom ||
      a.cliUpdatedTo !== b.cliUpdatedTo ||
      a.programs.length !== b.programs.length ||
      a.jarvisTools?.memory !== b.jarvisTools?.memory ||
      a.jarvisTools?.browser !== b.jarvisTools?.browser ||
      a.jarvisTools?.handoff !== b.jarvisTools?.handoff ||
      Boolean(a.jarvisTools?.delegate) !== Boolean(b.jarvisTools?.delegate) ||
      a.git?.prUrl !== b.git?.prUrl ||
      a.git?.branch !== b.git?.branch ||
      a.git?.removed !== b.git?.removed
    ) {
      return false;
    }
  }
  return true;
}

/** Mounted inside the transcript scroller so `scrollRef.current` is guaranteed
 *  non-null when `useRepinOnGrowth` attaches its ResizeObserver. */
function TranscriptRepin({
  scrollRef,
  bottomRef,
  following,
}: {
  scrollRef: RefObject<HTMLElement | null>;
  bottomRef: RefObject<HTMLElement | null>;
  following: () => boolean;
}) {
  useRepinOnGrowth(scrollRef, bottomRef, following);
  return null;
}

/** One frame later (or as soon as possible where there are no frames). */
function nextFrame(fn: () => void): () => void {
  if (typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
    const id = window.requestAnimationFrame(fn);
    return () => window.cancelAnimationFrame(id);
  }
  const id = setTimeout(fn, 16);
  return () => clearTimeout(id);
}

/** The bottom of a transcript, if the browser can scroll to it. */
function pinToBottom(sentinel: Element | null): void {
  if (sentinel && typeof (sentinel as HTMLElement).scrollIntoView === "function") scrollToLatest(sentinel);
}

/** Merge events that arrived into the list: the tool's echo of a question
 *  takes the place of the one drawn when it was sent; an ask settled twice
 *  (the stream's line and the page's own) is drawn once. */
export function applyEvents(prev: CodeEvent[], arrived: readonly CodeEvent[], optimistic: { current: CodeEvent | null }): CodeEvent[] {
  // v1.472.0: ONE copy of the list per frame (it was copied once per event
  // that arrived, so a burst of streamed words cost the list's length each).
  // Also coalesce consecutive text/thinking deltas within the newly arrived
  // burst (never mutating `prev`'s slots, so incremental folding stays O(1)).
  if (!arrived.length) return prev;
  const out = prev.slice();
  const baseLen = prev.length;
  for (const ev of arrived) {
    if (ev.type === "resolved" && out.some((e) => e.type === "resolved" && e.requestId === ev.requestId)) continue;
    if (ev.type === "user" && optimistic.current) {
      const i = out.indexOf(optimistic.current);
      optimistic.current = null;
      if (i >= 0) {
        out[i] = ev;
        continue;
      }
    }
    if (out.length > baseLen) {
      const tail = out[out.length - 1];
      if (ev.type === "text" && tail.type === "text" && tail.item === ev.item && (tail.parent ?? "") === (ev.parent ?? "")) {
        out[out.length - 1] = { ...tail, delta: tail.delta + ev.delta, at: ev.at || tail.at };
        continue;
      }
      if (
        ev.type === "thinking" &&
        tail.type === "thinking" &&
        tail.item === ev.item &&
        (tail.parent ?? "") === (ev.parent ?? "")
      ) {
        out[out.length - 1] = { ...tail, delta: tail.delta + ev.delta };
        continue;
      }
    }
    out.push(ev);
  }
  return out;
}

const QUIET_BTN =
  "inline-flex h-7 items-center gap-1.5 rounded-lg px-2 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50";
const CHIP_SELECT =
  "h-7 max-w-[12rem] cursor-pointer truncate rounded-lg border-0 bg-transparent px-1.5 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50";

/** v1.544.0 review: a handed message goes only to the session it was written
 *  in. */
export function sameSession(current: string, onlyFor: string): boolean {
  return current === onlyFor;
}

function errorWords(e: unknown, fallback: string): string {
  if (e instanceof ApiError && e.message) return e.message;
  if (e instanceof Error && e.message) return e.message;
  return fallback;
}

// ── one session ─────────────────────────────────────────────────────────────

/** v1.545.0: the account chip's title in a session that has switched its
 *  coding tool (the account may no longer be the one it was made with). */
export const ACCOUNT_NOW_TITLE = "The account this session runs on now";

/** v1.545.0: a switch to another coding tool being asked about: the session
 *  it is for, what was picked, the daemon's plan (null while it is read) and
 *  whether the second press is out. */
interface SwitchAsk {
  sid: string;
  choice: SwitchChoice;
  /** What the user would start a new session of that tool with here (null
   *  while the folder's defaults are read). The SAME values ride both
   *  presses; they are no part of the choice. */
  prefer: SwitchPreference | null;
  plan: SwitchPlan | null;
  busy: boolean;
  /** The daemon refused the first press: its own sentence, shown where the
   *  plan would be ("" = not refused). */
  refused: string;
  /** The second press was refused because the switch would now do something
   *  else: the daemon's sentence, shown above the plan read again ("" = no). */
  changed: string;
}

/** v1.439.0: the session row's menu item that saves the conversation. */
export const EXPORT_MARKDOWN = "Export as Markdown";

/** v1.439.0: the open session's events, for the export (a getter: always
 *  the newest the pane holds). */
export interface ExportSource {
  id: string;
  events: () => readonly CodeEvent[];
  /** v1.441.0 (review D1): what is older than what the pane holds (the
   *  export reads every page before it) and how many steps the record
   *  trimmed (gone; the file says so). */
  older: () => OlderInfo;
  dropped: () => number;
}

/** v1.439.0: hand the browser a text file to save. */
function downloadText(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/markdown;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

/** v1.441.0: the same branch facts keep their object (the user's messages do
 *  not draw again on every re-read). */
function keepSameBranch(prev: BranchFacts | null, next: BranchFacts | null): BranchFacts | null {
  if (!prev || !next) return next;
  if (prev.fork !== next.fork || prev.forkAt !== next.forkAt || prev.rewind !== next.rewind) return next;
  if (prev.note !== next.note || prev.at.size !== next.at.size) return next;
  for (const a of next.at) if (!prev.at.has(a)) return next;
  // v1.543.0: the folder's file checkpoints.
  if (prev.undoRewind !== next.undoRewind || prev.filesAt.size !== next.filesAt.size) return next;
  for (const a of next.filesAt) if (!prev.filesAt.has(a)) return next;
  return prev;
}

/** Estimate terminal cols/rows from a rendered stage element's bounding box.
 *  Returns null when headless / unmeasured (0px) so callers omit cols/rows
 *  and let Iron Jarvis fall back to its safe defaults. */
export function estimateTerminalSize(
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

function measureOpenTerminalSize(): { cols: number; rows: number } | null {
  if (typeof document === "undefined") return null;
  return estimateTerminalSize(
    document.querySelector('[data-testid="build-stage"]') ??
      document.querySelector('[data-testid="code-stage"]'),
  );
}

function parseSseCursor(raw: string | undefined): [number, number] | null {
  if (!raw) return null;
  const s = raw.trim();
  if (!s) return null;
  const colon = s.indexOf(":");
  if (colon >= 0) {
    const a = Number(s.slice(0, colon));
    const b = Number(s.slice(colon + 1));
    if (Number.isInteger(a) && a >= 0 && Number.isInteger(b) && b >= 0) return [a, b];
    return null;
  }
  const n = Number(s);
  return Number.isInteger(n) && n >= 0 ? [n, 0] : null;
}

/** Detect when an incremental `?after=<cursor>` rejoin fell back to a full-turn
 *  replay on the daemon (e.g. seam redaction shrank a delta or cursor out of
 *  range): either the first frame re-emits `user`, or its SSE `id` is `<= cursor`. */
export function isFallbackReplayFrame(
  resumeCursor: string,
  frameId: string | undefined,
  decoded: CodeEvent,
): boolean {
  if (decoded.type === "user") return true;
  const cur = parseSseCursor(resumeCursor);
  const fid = parseSseCursor(frameId);
  if (!cur || !fid) return false;
  return fid[0] < cur[0] || (fid[0] === cur[0] && fid[1] <= cur[1]);
}

function SessionPane({
  sessionId,
  tools,
  active = true,
  cachedView = null,
  onCacheView,
  initialSessionDraft = null,
  onDraftChange,
  onChanged,
  onOpenedTerminal,
  onArchived,
  onUnarchive,
  firstMessage = null,
  firstFiles = null,
  onFirstSent,
  exportSource,
  onBranched,
  initialDraft = null,
  onOpenSession,
  onPickerOpen,
  onConfigSaved,
  onOpenCliUpdates,
  listCliUpdatedFrom,
  listCliUpdatedTo,
  terminal,
}: {
  terminal?: SessionTerminalApi;
  sessionId: string;
  tools: readonly CodingTool[];
  /** False when Build › Code is parked hidden behind Terminal view. */
  active?: boolean;
  cachedView?: SessionCacheEntry | null;
  onCacheView?: (id: string, entry: SessionCacheEntry) => void;
  initialSessionDraft?: SessionDraft | null;
  onDraftChange?: (id: string, draft: SessionDraft | null) => void;
  onChanged: (s: CodeSession) => void;
  onOpenedTerminal: (terminalId: string, pane?: TerminalInfo) => void;
  /** v1.453.0: with the daemon's words when the summary was not written. */
  onArchived: (id: string, note?: string) => void;
  /** v1.453.0: "Bring back" on an archived session's summary card. */
  onUnarchive?: (id: string) => Promise<void> | void;
  /** v1.412.0: the start composer's words — sent as this session's first
   *  message as soon as it is read (one press: make + send). */
  firstMessage?: string | null;
  /** v1.412.0: the start composer's files (pictures already uploaded). */
  firstFiles?: string[] | null;
  onFirstSent?: () => void;
  /** v1.439.0: where this pane leaves the events it holds, so the session
   *  row's "Export as Markdown" builds the file from them (no new read). */
  exportSource?: MutableRefObject<ExportSource | null>;
  /** v1.441.0: a branch was made from this session (the page opens it). */
  onBranched?: (a: BranchAnswer) => void;
  /** v1.441.0: a branch just made from another session — its message's words
   *  go in this box and the daemon's line says what was done. */
  initialDraft?: { text: string; note: string } | null;
  /** v1.474.0: open another Code session (a helper, or the one that started
   *  this helper). */
  onOpenSession?: (id: string) => void;
  /** v1.475.0: the model picker opened (the page may read the lists again). */
  onPickerOpen?: () => void;
  /** v1.798.0: called after Pi configuration is saved or synced to refresh tools/models. */
  onConfigSaved?: () => void;
  /** v1.801.0: opens the on-demand Coding tool updates modal. */
  onOpenCliUpdates?: () => void;
  /** v1.801.0: latest on-disk CLI update fields from the sessions list poll. */
  listCliUpdatedFrom?: string;
  listCliUpdatedTo?: string;
}) {
  const initialCache = cachedView && cachedView.view.session.id === sessionId ? cachedView : null;
  const [session, setSession] = useState<CodeSession | null>(() => initialCache?.view.session ?? null);
  const sessionRef = useRef<CodeSession | null>(session);
  sessionRef.current = session;
  // v1.500.2: the right-hand panel's width, dragged on its left edge
  // (components/PaneEdge); null: the standard width.
  const [paneWidth, setPaneWidth] = usePaneWidth(BUILD_CODE_PANE_WIDTH_KEY);
  /** v1.474.0 (Hand off): this session's helpers, and the session a helper
   *  belongs to. */
  const [helpers, setHelpers] = useState<CodeHelper[]>(() => initialCache?.view.helpers ?? []);
  const [handedFrom, setHandedFrom] = useState<CodeSessionView["handedFrom"]>(() => initialCache?.view.handedFrom ?? null);
  const [events, setEvents] = useState<CodeEvent[]>(() => initialCache?.view.events ?? []);
  // v1.483.1: what is drawn, read by a change when it is pressed.
  const eventsNowRef = useRef<CodeEvent[]>(events);
  eventsNowRef.current = events;
  const [extra, setExtra] = useState<CodeEvent[]>(() => initialCache?.view.pending ?? []);
  const [running, setRunning] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [following, setFollowing] = useState(false);
  const followingRef = useRef(following);
  followingRef.current = following;
  const openAsksCountRef = useRef(0);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [askError, setAskError] = useState<string | null>(null);
  const [moreOpen, setMoreOpen] = useState(false);
  const [piConfigOpen, setPiConfigOpen] = useState(false);
  const [teamModalOpen, setTeamModalOpen] = useState(false);
  const [teamRun, setTeamRun] = useState<TeamRun | null>(null);
  const [restartingCli, setRestartingCli] = useState(false);
  const prevListCliUpdatedToRef = useRef<string | undefined>(undefined);

  // v1.801.0: sync newly detected (or cleared) on-disk CLI updates from the
  // sessions list poll/refresh into an open idle SessionPane immediately.
  useEffect(() => {
    const prevTo = prevListCliUpdatedToRef.current;
    prevListCliUpdatedToRef.current = listCliUpdatedTo;
    if (listCliUpdatedTo) {
      setSession((cur) => {
        if (!cur || cur.id !== sessionId) return cur;
        if (cur.cliUpdatedTo === listCliUpdatedTo && cur.cliUpdatedFrom === listCliUpdatedFrom) return cur;
        return {
          ...cur,
          cliUpdatedFrom: listCliUpdatedFrom,
          cliUpdatedTo: listCliUpdatedTo,
        };
      });
    } else if (prevTo) {
      setSession((cur) => {
        if (!cur || cur.id !== sessionId) return cur;
        if (!cur.cliUpdatedTo && !cur.cliUpdatedFrom) return cur;
        const next = { ...cur };
        delete next.cliUpdatedFrom;
        delete next.cliUpdatedTo;
        return next;
      });
    }
  }, [sessionId, listCliUpdatedFrom, listCliUpdatedTo]);
  const teamPollSeqRef = useRef(0);
  const teamHydratedRef = useRef<string | null>(null);
  const [prewarmOnOpen, setPrewarmOnOpen] = useState<boolean>(() => readPrewarmOnOpen());
  const prewarmedSessionRef = useRef<string | null>(null);
  const lastEventIdRef = useRef<{ turnId: string | null; eventId: string | null }>({
    turnId: null,
    eventId: null,
  });
  const moreBoxRef = useRef<HTMLDivElement | null>(null);
  const moreBtnRef = useRef<HTMLButtonElement | null>(null);
  const closeMore = useCallback(() => setMoreOpen(false), []);
  useMenuClose(moreOpen, moreBoxRef, closeMore, moreBtnRef);
  // Next leaps 41-d: the paired computers whose own card lets this one hand
  // them work (read when the ⋯ menu opens), and the card open for one of
  // them, kept WITH the session it was opened in (41-c's rule: a send that
  // lands after the user moved on never speaks in the next session).
  const [handOverPeers, setHandOverPeers] = useState<string[]>([]);
  const [sendTo, setSendTo] = useState<{ peer: string; sessionId: string } | null>(null);
  /** Next leaps 23-c: the session whose "Ask the council…" box is open. */
  const [councilAsk, setCouncilAsk] = useState<string | null>(null);
  const [sentWords, setSentWords] = useState<{ sessionId: string; words: string } | null>(null);
  useEffect(() => {
    if (!moreOpen) return;
    let live = true;
    get<unknown>("/peers")
      .then((raw) => {
        if (live) setHandOverPeers(computersThatTakeChats(decodePeers(raw).peers).map((p) => p.name));
      })
      .catch(() => {
        if (live) setHandOverPeers([]);
      });
    return () => {
      live = false;
    };
  }, [moreOpen]);
  const [viewCommands, setViewCommands] = useState<ToolCommand[] | null>(() => initialCache?.view.commands ?? null);
  /** v1.411.0: the conversation keeps its last model and effort (Pi). */
  const [keepsLast, setKeepsLast] = useState(() => initialCache?.view.keepsLast ?? false);
  /** v1.544.0: this Iron Jarvis takes comments on changed code with a
   *  message (the view's `takes_comments`). False until it says so: an older
   *  one would drop them, so no Comment button and no chips are offered. */
  const [takesComments, setTakesComments] = useState(() => initialCache?.view.takesComments ?? false);
  const takesCommentsRef = useRef(takesComments);
  takesCommentsRef.current = takesComments;
  /** v1.545.0: this session can go on with another coding tool (the view's
   *  `switches_tool`). False until it says so: an older Iron Jarvis, or a
   *  helper session, keeps the tool fixed as before. */
  const [switchesTool, setSwitchesTool] = useState(() => initialCache?.view.switchesTool ?? false);
  /** v1.545.0: this session has EVER switched its coding tool (the view's
   *  `switched_tools`; true at once after a switch made here). The panes and
   *  each reply's line then say whose work it was, whatever part of the
   *  conversation this window holds. */
  const [switchedTools, setSwitchedTools] = useState(() => initialCache?.view.switchedTools ?? false);
  /** v1.545.0: a summary waits for the tool's next message (the view's
   *  `handoff_pending`). */
  const [handoffPending, setHandoffPending] = useState<HandoffPending | null>(() => initialCache?.handoffPending ?? null);
  /** v1.545.0: the switch being asked about — what was picked, the daemon's
   *  plan once it answered, and whether the second press is out. The ref is
   *  the truth (two picks can arrive in one tick); the state draws it. */
  const [switchAsk, setSwitchAskState] = useState<SwitchAsk | null>(null);
  const switchAskRef = useRef<SwitchAsk | null>(null);
  const setSwitchAsk = useCallback((next: SwitchAsk | null) => {
    switchAskRef.current = next;
    setSwitchAskState(next);
  }, []);
  /** Bumped by every ask and every cancel: an answer to an older ask is dropped. */
  const switchSeqRef = useRef(0);
  const pickerControl = useRef<PickerControl | null>(null);
  /** v1.431.0: a Pi folder's own extensions Pi skips here (one press loads
   *  them for this session), or the session already loads them. */
  const [piFolder, setPiFolder] = useState<PiFolder | null>(() => initialCache?.view.piFolder ?? null);
  const [dropped, setDropped] = useState(() => initialCache?.view.dropped ?? 0);
  /** v1.453.0: the summary kept from an archive (where it is), or null. */
  const [summaryFacts, setSummaryFacts] = useState<ArchiveSummaryFacts | null>(() => initialCache?.summaryFacts ?? null);
  /** v1.418.0 (C4.6): steps loaded with "Load earlier" (oldest first), the
   *  cursor of the page before them, and how many are older still. */
  const [earlierEvents, setEarlierEvents] = useState<CodeEvent[]>([]);
  const [older, setOlder] = useState<OlderInfo>(() => initialCache?.older ?? { cursor: null, earlier: 0 });
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  /** v1.418.0 (C4.8): messages waiting behind the running reply. */
  const [queued, setQueued] = useState<QueuedMessage[]>(() => initialCache?.queued ?? []);
  const takingBackRef = useRef(false);
  const takeBackRef = useRef<(() => Promise<void>) | null>(null);
  const earlierCountRef = useRef(0);
  /** v1.418.0 (C4.8): the turns this window followed (a waiting message the
   *  daemon sent is a NEW turn: followed once, when the reply before it ends). */
  const followedTurnsRef = useRef<Set<string>>(new Set());
  earlierCountRef.current = earlierEvents.length;
  /** v1.418.0 (C4.8): each `/` command's argument hint. */
  const [hints, setHints] = useState<Record<string, string>>(() => initialCache?.hints ?? {});
  /** A quiet word that is not an error ("applies from your next message"). */
  const [info, setInfo] = useState<string | null>(null);
  /** v1.512.0 (second review H1): the tool was told to stop the running
   *  reply and has not stopped yet — the daemon's own words, shown as sent,
   *  with "Close" beside them. It belongs to that reply: cleared when the
   *  reply ends, the session changes, or a Stop answers without it. */
  const [stopPending, setStopPending] = useState<string | null>(null);
  /** Bumped when a reply ends (a session change ends it here too): a Stop's answer that
   *  comes back after that is for a reply no longer on screen. */
  const stopSeqRef = useRef(0);
  const stoppingRef = useRef(false);
  const runningNowRef = useRef(false);
  const [continuing, setContinuing] = useState(false);
  const [tryChoices, setTryChoices] = useState<TryChoice[]>([]);
  /** v1.422.0 (B3, B5): a reply a restart cut off (Continue) and a limit's
   *  wait that carries on by itself (until when; Cancel). */
  const [carryFacts, setCarryFacts] = useState<CarryFacts>(
    () => initialCache?.carryFacts ?? { cut: null, wait: null, limitNote: "" },
  );
  const [continuingCut, setContinuingCut] = useState(false);
  /** Iron Jarvis stopped answering while a reply ran: looked for again. */
  const [lost, setLost] = useState(false);
  const lostRef = useRef(false);
  const markLost = useCallback((next: boolean) => {
    lostRef.current = next;
    setLost(next);
  }, []);
  /** v1.441.0: what this tool can branch or rewind from (null = an older
   *  Iron Jarvis: nothing offered). */
  const [branch, setBranch] = useState<BranchFacts | null>(() => initialCache?.branch ?? null);
  const [branching, setBranching] = useState(false);
  const branchingRef = useRef(false);
  const continuingRef = useRef(false);
  const closeToolRef = useRef(false);
  const restartingCliRef = useRef(false);
  const continuingCutRef = useRef(false);
  const cancelWaitRef = useRef(false);
  const openTerminalRef = useRef(false);
  const archivingRef = useRef(false);
  const rewindPreviewSeqRef = useRef(0);
  const prevSessionIdRef = useRef(sessionId);
  const sessionIdRef = useRef(sessionId);
  sessionIdRef.current = sessionId;
  const sessionEpoch = useDaemonEpoch();
  const prevSessionEpochRef = useRef(sessionEpoch);
  const loadErrorRef = useRef<string | null>(loadError);
  loadErrorRef.current = loadError;
  /** The reader scrolled up while something new arrived. */
  const [jump, setJump] = useState(false);
  /** The reader is away from the end of the conversation (the "working"
   *  sign floats over the text then, and gets a pill behind it). */
  const [away, setAway] = useState(false);
  const atBottomRef = useRef(true);
  const lastScrollTopRef = useRef(0);
  const touchStartYRef = useRef<number | null>(null);
  const sentinelRef = useRef<HTMLDivElement | null>(null);
  /** Events that arrived and are not drawn yet (flushed once a frame). */
  const pendingRef = useRef<CodeEvent[]>([]);
  const cancelFrameRef = useRef<(() => void) | null>(null);
  /** Bumped by each send: a read started before it never undoes it. */
  const sendSeqRef = useRef(0);
  /** v1.417.0 review: bumped by each answer to a card. A read that was out
   *  when the user answered still holds the card as open (a helper asks while
   *  the view reads every few seconds): it never puts it back — the session
   *  is read again instead. */
  const answerSeqRef = useRef(0);
  const prevItemsRef = useRef<ConvItem[] | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const genRef = useRef(0);
  const optimisticRef = useRef<CodeEvent | null>(null);
  const answeredRef = useRef<Set<string>>(new Set());
  const composerRef = useRef<CodeComposerHandle | null>(null);
  const pendingRestoresRef = useRef<Parameters<CodeComposerHandle["restore"]>[0][]>([]);
  const restoreComposer = useCallback((patch: Parameters<CodeComposerHandle["restore"]>[0]) => {
    if (composerRef.current) {
      composerRef.current.restore(patch);
    } else {
      pendingRestoresRef.current.push(patch);
    }
  }, []);
  const setComposerRef = useCallback((handle: CodeComposerHandle | null) => {
    composerRef.current = handle;
    if (handle && pendingRestoresRef.current.length) {
      const queuedRestores = pendingRestoresRef.current;
      pendingRestoresRef.current = [];
      for (const patch of queuedRestores) handle.restore(patch);
    }
  }, []);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const runningRef = useRef(running);
  runningRef.current = running;
  /** The notes THIS window sent (only those come back to its box), and the
   *  ones already put back (never twice). */
  const notesMineRef = useRef<Map<string, { text: string; files: string[]; uploads: HarnessFile[] }>>(new Map());
  const notesBackRef = useRef<Set<string>>(new Set());
  /** v1.412.0 review: notes the stream said were RETURNED before this
   *  window had the note's own answer (the reply ended right after it went
   *  out) — put back as soon as the answer names them. */
  const returnedEarlyRef = useRef<Set<string>>(new Set());
  const [steering, setSteering] = useState(false);
  const steeringRef = useRef(false);
  const folderTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const sessionMountedRef = useRef(true);
  useEffect(() => {
    sessionMountedRef.current = true;
    return () => {
      sessionMountedRef.current = false;
      stopSeqRef.current += 1;
      stoppingRef.current = false;
      if (folderTimerRef.current !== null) {
        clearTimeout(folderTimerRef.current);
        folderTimerRef.current = null;
      }
    };
  }, []);
  const sessionToolRef = useRef("");
  const toolsRef = useRef(tools);
  toolsRef.current = tools;
  const cacheSnapshotRef = useRef<SessionCacheEntry | null>(initialCache);
  const onCacheViewRef = useRef(onCacheView);
  onCacheViewRef.current = onCacheView;

  const tool = useMemo(() => tools.find((t) => t.id === session?.tool) ?? null, [tools, session?.tool]);
  sessionToolRef.current = session?.tool ?? "";
  const toolName = toolLabel(session?.tool ?? "", tools);
  // Rows whose item did not change keep their object (they do not draw
  // again; the v1.250.0 rule).
  // v1.418.0 (C4.6): the steps loaded earlier come first.
  const allEvents = useMemo(() => (earlierEvents.length ? [...earlierEvents, ...events] : events), [earlierEvents, events]);
  const allEventsRef = useRef(allEvents);
  allEventsRef.current = allEvents;
  const olderRef = useRef(older);
  olderRef.current = older;
  const droppedRef = useRef(dropped);
  droppedRef.current = dropped;
  // v1.441.0 (review D2): offered only once THIS session was read (before the
  // first read, or after a failed one, the pane holds nothing to export).
  const exportReady = session?.id === sessionId;
  useEffect(() => {
    if (!exportSource || !exportReady) return;
    const src: ExportSource = {
      id: sessionId,
      events: () => allEventsRef.current,
      older: () => olderRef.current,
      dropped: () => droppedRef.current,
    };
    exportSource.current = src;
    return () => {
      if (exportSource.current === src) exportSource.current = null;
    };
  }, [exportSource, sessionId, exportReady]);
  // v1.472.0: only the events that arrived since the last frame are folded
  // (lib/buildApp foldConversationFrom); a list that is not the old one plus
  // more folds whole.
  const foldMemoRef = useRef<FoldMemo | null>(null);
  const conv = useMemo(() => {
    const folded = foldConversationFrom(foldMemoRef.current, allEvents, extra);
    foldMemoRef.current = folded.memo;
    const c = folded.conversation;
    const items = reuseItems(prevItemsRef.current, c.items);
    prevItemsRef.current = items;
    return { ...c, items };
  }, [allEvents, extra]);
  openAsksCountRef.current = conv.asks.length;
  // Full access by the session's own mode id, whatever the tool list says.
  const dangerous = isFullAccess(session?.mode ?? "", tool);

  /** Draw what arrived, now (a stream's end, before reading the record). */
  const flushNow = useCallback(() => {
    cancelFrameRef.current?.();
    cancelFrameRef.current = null;
    const arrived = pendingRef.current;
    if (!arrived.length) return;
    pendingRef.current = [];
    setEvents((prev) => applyEvents(prev, arrived, optimisticRef));
  }, []);

  /** v1.412.0: a note this window sent that the tool never read: its words
   *  and files go back in the box (beside anything typed since), said once. */
  const giveNoteBack = useCallback((id: string) => {
    const note = notesMineRef.current.get(id);
    if (!note) {
      returnedEarlyRef.current.add(id);
      return;
    }
    if (notesBackRef.current.has(id)) return;
    notesBackRef.current.add(id);
    restoreComposer({
      text: note.text,
      mode: "append",
      files: note.files,
      uploads: note.uploads,
    });
    setInfo(STEER_RETURNED_WORDS(toolLabel(sessionToolRef.current, toolsRef.current)));
  }, []);

  /** An event arrived: drawn with the others of this frame (at most one
   *  redraw a frame, however fast the words stream). */
  const append = useCallback(
    (gen: number, ev: CodeEvent) => {
      if (gen !== genRef.current) return;
      if (ev.type === "resolved" && answeredRef.current.has(ev.requestId)) return;
      if (ev.type === "steer" && ev.state === "returned") giveNoteBack(ev.id);
      // v1.545.0: the summary that waited for this tool was just given to it:
      // nothing waits any more (not even if the read after the reply is slow
      // or fails).
      if (ev.type === "handoff" && ev.to === sessionToolRef.current) setHandoffPending(null);
      pendingRef.current.push(ev);
      if (!cancelFrameRef.current) {
        cancelFrameRef.current = nextFrame(() => {
          cancelFrameRef.current = null;
          flushNow();
        });
      }
    },
    [flushNow],
  );

  /** v1.545.0: the session's coding tool CHANGED (a switch made here, or one
   *  a read found: made in another window). Everything this pane holds that
   *  was the old tool's own is dropped in this ONE place, before the new
   *  tool's facts are applied: its limit card's wait and note, the reply a
   *  restart cut off, the messages it could branch or rewind from, its
   *  "keeps its last model" rule, its `/` commands and their hints, the
   *  accounts to try, a Pi folder's line. (Called by the code that changes
   *  the tool, not from an effect on it: an effect runs after a read has
   *  already applied the NEW tool's facts, and would wipe those.) */
  const forgetOldTool = useCallback(() => {
    setCarryFacts({ cut: null, wait: null, limitNote: "" });
    setBranch(null);
    setKeepsLast(false);
    setHints({});
    setViewCommands(null);
    setTryChoices([]);
    setPiFolder(null);
  }, []);

  /** Read the session from the daemon; follow its running turn. */
  const load = useCallback(
    async (opts: { follow: boolean }) => {
      const gen = genRef.current;
      const seq = sendSeqRef.current;
      const aseq = answerSeqRef.current;
      try {
        const raw = await get<unknown>(`${SESSIONS}/${encodeURIComponent(sessionId)}`);
        if (gen !== genRef.current) return;
        // A message sent while this read was out: the read is older than
        // what is on screen, so it decides nothing about the reply.
        if (seq !== sendSeqRef.current) return;
        // A card answered while it was out: read again (this one would put
        // the answered card back).
        if (aseq !== answerSeqRef.current) {
          void load(opts);
          return;
        }
        markLost(false);
        const view = decodeCodeSessionView(raw);
        if (!view) {
          setLoadError("This session could not be read.");
          return;
        }
        setLoadError(null);
        // v1.545.0: another tool than the one on screen (switched from
        // another window): the old tool's own facts go first.
        if (sessionToolRef.current && view.session.tool !== sessionToolRef.current) forgetOldTool();
        setSession(view.session);
        onChanged(view.session);
        setExtra(view.pending);
        setDropped(view.dropped);
        const summaryNext = archiveSummaryFacts(raw);
        setSummaryFacts(summaryNext);
        if (view.commands) setViewCommands(view.commands);
        setKeepsLast(view.keepsLast);
        // (The ref at once: a send right after this read must not wait for
        // the next draw to know.)
        takesCommentsRef.current = view.takesComments;
        setTakesComments(view.takesComments);
        // v1.545.0: may this session switch its coding tool, and does a
        // summary wait for the next message.
        setSwitchesTool(view.switchesTool);
        // (Never taken back by a read: a switch made here is known at once.)
        if (view.switchedTools) setSwitchedTools(true);
        const waits = decodeHandoffPending(raw);
        setHandoffPending((prev) => (sameHandoffPending(prev, waits) ? prev : waits));
        setPiFolder(view.piFolder);
        setHelpers(view.helpers);
        setHandedFrom(view.handedFrom);
        const decodedBranch = decodeBranch(raw);
        setBranch((prev) => keepSameBranch(prev, decodedBranch));
        // v1.422.0 (B3, B5): what carries on by itself, and what is offered.
        const decodedCarry = decodeCarry(raw);
        setCarryFacts(decodedCarry);
        // v1.418.0 (C4.8): argument hints, and the messages waiting behind
        // the reply (held ones go back to the box).
        const decodedHints = commandHints((raw as { commands?: unknown } | null)?.commands);
        setHints(decodedHints);
        const q = decodeQueue(raw);
        if (q) {
          setQueued(q.queued);
          if (q.held && q.queued.length) void takeBackRef.current?.();
        }
        // v1.418.0 (C4.6): what is older than this read ("Load earlier").
        const nextOlder = olderOf(raw, view.events.length);
        if (opts.follow) {
          setEarlierEvents([]);
          setOlder(nextOlder);
        } else if (!earlierCountRef.current) {
          setOlder(nextOlder);
        }
        // Cache decoded session view for instant stale-while-revalidate switching.
        const cacheEntry: SessionCacheEntry = {
          view,
          summaryFacts: summaryNext,
          handoffPending: waits,
          branch: decodedBranch,
          carryFacts: decodedCarry,
          hints: decodedHints,
          queued: q ? q.queued : [],
          older: nextOlder,
        };
        cacheSnapshotRef.current = cacheEntry;
        onCacheViewRef.current?.(sessionId, cacheEntry);
        // v1.418.0 (C4.8): a reply that ended and a WAITING message the
        // daemon sent as the next one: that one is followed too.
        // Only a turn this window has not followed yet (a record that still
        // names the turn that just ended is left to the re-read below —
        // never a follow loop).
        const nextQueued =
          !opts.follow &&
          !abortRef.current &&
          view.running &&
          !!view.runningTurn &&
          !followedTurnsRef.current.has(view.runningTurn);
        if (view.running && view.runningTurn && (opts.follow || nextQueued)) {
          followedTurnsRef.current.add(view.runningTurn);
          const cut = cutForRejoin(view.events, view.runningTurn);
          const resumeCursor =
            lastEventIdRef.current.turnId === view.runningTurn && lastEventIdRef.current.eventId
              ? lastEventIdRef.current.eventId
              : null;
          if (!resumeCursor) {
            lastEventIdRef.current = { turnId: view.runningTurn, eventId: null };
            setEvents((prev) => (nextQueued && prev.length > cut.base.length ? prev : cut.base));
          }
          setRunning(true);
          const basePath = `${SESSIONS}/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(view.runningTurn)}/stream`;
          const streamPath = resumeCursor
            ? `${basePath}?after=${encodeURIComponent(resumeCursor)}`
            : basePath;
          void follow(
            gen,
            streamPath,
            undefined,
            resumeCursor ? null : cut.carry,
            undefined,
            view.runningTurn,
            resumeCursor ? { cursor: resumeCursor, fallbackBase: cut.base, fallbackCarry: cut.carry } : null,
          );
        } else if (opts.follow) {
          if (!view.running) lastEventIdRef.current = { turnId: null, eventId: null };
          setEvents(view.events);
          setRunning(view.running);
        } else {
          // Always clear the resume cursor when reconciling from view.events so
          // a subsequent rejoin after a non-offline drop never sends a stale ?after=.
          lastEventIdRef.current = { turnId: null, eventId: null };
          // After a turn ends: compact raw streaming deltas and replace with
          // the saved record once it has caught up (never blanking an
          // unwritten turn, and still carrying newer notices forward).
          setEvents((prev) => reconcileSettledEvents(prev, view.events));
          setRunning(view.running);
        }
      } catch (e) {
        if (gen !== genRef.current) return;
        // Still not answering: keep looking (the lost-reply re-read).
        if (lostRef.current) return;
        setLoadError(errorWords(e, "This session could not be read."));
      }
    },
    // `follow` is stable (declared below with useCallback and no deps).
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [sessionId, onChanged, markLost, forgetOldTool],
  );

  const loadRef = useRef(load);
  loadRef.current = load;

  /** Follow one turn's events (a new turn: `body`; a rejoin: none).
   *  `onRefused`: a new turn the daemon refused before any frame (409, any
   *  status of 400 or more) — the caller puts the message back. v1.544.0
   *  review: it is told even when this pane has MOVED ON (another session was
   *  opened, the view was left) — `here` is false then: what belongs to the
   *  SESSION (its comments, kept under its own key) still goes back; what
   *  belongs to the box on screen does not. */
  const follow = useCallback(
    async (
      gen: number,
      path: string,
      body: unknown,
      carry: CodeEvent | null = null,
      onRefused?: (words: string, here: boolean) => void,
      trackTurnId: string | null = null,
      resume: { cursor: string; fallbackBase: CodeEvent[]; fallbackCarry: CodeEvent | null } | null = null,
    ) => {
      abortRef.current?.abort();
      const ctl = new AbortController();
      abortRef.current = ctl;
      setFollowing(true);
      let first = true;
      let refused = false;
      let wentOffline = false;
      let stalledOut = false;
      // A frame named "error" is also yielded by the generator (decoded for
      // the chat); only an error with no frame before it is the TRANSPORT's.
      let tappedError = false;
      try {
        for await (const ev of streamSSE(path, body, ctl.signal, {
          onStall: () => {
            if (abortRef.current !== ctl || gen !== genRef.current) return;
            stalledOut = true;
          },
          onFrame: (name, data, frameId) => {
            if (abortRef.current !== ctl || gen !== genRef.current) return;
            tappedError = name === "error";
            const decoded = decodeCodeEvent(data, name);
            if (!decoded) return;
            if (first) {
              if (resume && isFallbackReplayFrame(resume.cursor, frameId, decoded)) {
                cancelFrameRef.current?.();
                cancelFrameRef.current = null;
                pendingRef.current = [];
                setEvents(resume.fallbackBase);
                if (resume.fallbackCarry && decoded.type !== "user") append(gen, resume.fallbackCarry);
              } else if (carry && decoded.type !== "user") {
                append(gen, carry);
              }
            }
            first = false;
            append(gen, decoded);
          },
          onEventId: (id) => {
            if (abortRef.current === ctl && gen === genRef.current && trackTurnId && id) {
              lastEventIdRef.current = { turnId: trackTurnId, eventId: id };
            }
          },
        })) {
          if (ev.type !== "error") {
            if (abortRef.current !== ctl || gen !== genRef.current) break;
            continue;
          }
          if (tappedError) {
            tappedError = false;
            continue;
          }
          const here = abortRef.current === ctl && gen === genRef.current;
          const status = typeof ev.status === "number" ? ev.status : 0;
          if (first && status >= 400 && onRefused) {
            // (BEFORE the moved-on check: a refused message's comments must
            // never be lost because the user opened another session.)
            onRefused(ev.title || ev.detail || "That message was not sent.", here);
            refused = true;
            continue;
          }
          if (!here) break;
          if (ev.offline || stalledOut) {
            // Iron Jarvis went away or stream stalled mid-reply: the reply may
            // still run server-side; rejoin incrementally via ?after= once it
            // answers instead of showing a false "stopped" error.
            wentOffline = true;
            markLost(true);
            continue;
          }
          {
            append(gen, {
              type: "error",
              at: "",
              title: ev.title || ev.detail || "The reply could not be followed.",
              fix: ev.fix ?? "",
              technical: ev.technical ?? "",
              fixKind: ev.fix_kind ?? "",
              account: "",
            });
          }
        }
      } finally {
        const isCurrent = abortRef.current === ctl;
        if (isCurrent) abortRef.current = null;
        if (isCurrent && gen === genRef.current) {
          flushNow();
          setFollowing(false);
          setRunning(false);
          // The saved record is the truth (titles, trimmed frames): read it
          // again once the turn is over, unless the user left this session,
          // the message never went, or the transport went offline/stalled (the
          // lost re-read will rejoin with ?after=).
          if (!ctl.signal.aborted && !refused && !wentOffline) void load({ follow: false });
        }
      }
    },
    [append, load, flushNow, markLost],
  );

  // A new session id: revalidate in the background (preserving any LRU-cached
  // view already initialized for this sessionId so there is no blank spinner flash).
  useEffect(() => {
    abortRef.current?.abort();
    if (folderTimerRef.current !== null) {
      clearTimeout(folderTimerRef.current);
      folderTimerRef.current = null;
    }
    markLost(false);
    optimisticRef.current = null;
    answeredRef.current = new Set();
    if (prevSessionIdRef.current !== sessionId) {
      prevSessionIdRef.current = sessionId;
      genRef.current += 1;
      branchingRef.current = false;
      setBranching(false);
      continuingRef.current = false;
      setContinuing(false);
      steeringRef.current = false;
      setSteering(false);
      closeToolRef.current = false;
      restartingCliRef.current = false;
      setRestartingCli(false);
      continuingCutRef.current = false;
      setContinuingCut(false);
      cancelWaitRef.current = false;
      openTerminalRef.current = false;
      archivingRef.current = false;
      rewindPreviewSeqRef.current += 1;
      setRewindAsk(null);
    }
    if (sessionRef.current?.id !== sessionId) {
      setSession(null);
      setEvents([]);
      setExtra([]);
      setViewCommands(null);
      setKeepsLast(false);
      setTakesComments(false);
      setSwitchesTool(false);
      setSwitchedTools(false);
      setHandoffPending(null);
      setDropped(0);
      setEarlierEvents([]);
      setOlder({ cursor: null, earlier: 0 });
      setQueued([]);
      setHints({});
      setCarryFacts({ cut: null, wait: null, limitNote: "" });
    }
    setRunning(false);
    setStopping(false);
    setNote(null);
    setAskError(null);
    switchSeqRef.current += 1;
    setSwitchAsk(null);
    setInfo(null);
    setPiConfigOpen(false);
    followedTurnsRef.current = new Set();
    lastEventIdRef.current = { turnId: null, eventId: null };
    prewarmedSessionRef.current = null;
    void load({ follow: true });
    return () => {
      // Snapshot latest compacted session events into LRU cache on unmount.
      const snap = cacheSnapshotRef.current;
      const curSession = sessionRef.current;
      if (snap && curSession && curSession.id === sessionId) {
        onCacheViewRef.current?.(sessionId, {
          ...snap,
          view: {
            ...snap.view,
            session: curSession,
            events: compactEvents(eventsNowRef.current),
          },
        });
      }
      genRef.current += 1;
      rewindPreviewSeqRef.current += 1;
      branchingRef.current = false;
      continuingRef.current = false;
      steeringRef.current = false;
      closeToolRef.current = false;
      restartingCliRef.current = false;
      continuingCutRef.current = false;
      cancelWaitRef.current = false;
      openTerminalRef.current = false;
      archivingRef.current = false;
      if (folderTimerRef.current !== null) {
        clearTimeout(folderTimerRef.current);
        folderTimerRef.current = null;
      }
      abortRef.current?.abort();
      cancelFrameRef.current?.();
      cancelFrameRef.current = null;
      pendingRef.current = [];
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId]);

  useEffect(() => {
    if (sessionEpoch === prevSessionEpochRef.current) return;
    prevSessionEpochRef.current = sessionEpoch;
    if (sessionEpoch <= 0) return;
    if (loadErrorRef.current || sessionRef.current?.id !== sessionId) {
      void loadRef.current({ follow: true });
    }
  }, [sessionEpoch, sessionId]);

  // A turn that runs but was not named (an older daemon): read again.
  useVisibleInterval(() => void load({ follow: true }), CODE_RUNNING_REREAD_MS, running && !following && !lost);
  // Iron Jarvis stopped answering mid-reply: look again until it is back,
  // then follow the reply again (the read rejoins a running turn).
  useVisibleInterval(() => void load({ follow: true }), CODE_LOST_REREAD_MS, lost && !following);
  // OS sleep/wake or network return: abort a half-open active stream on wake
  // and immediately probe/rejoin via ?after= instead of waiting on silence.
  useEffect(() => {
    if (typeof window === "undefined") return;
    const probeWake = (forceReopen: boolean) => {
      const ctl = abortRef.current;
      if (forceReopen && ctl) {
        abortRef.current = null;
        ctl.abort();
        cancelFrameRef.current?.();
        cancelFrameRef.current = null;
        pendingRef.current = [];
        setFollowing(false);
        markLost(true);
        void loadRef.current({ follow: true });
        return;
      }
      if (!ctl && (lostRef.current || runningRef.current)) {
        void loadRef.current({ follow: true });
      }
    };
    const onPowerResume = () => probeWake(true);
    const onReady = (ev?: Event) => {
      const reason = (ev as CustomEvent<{ reason?: unknown }> | undefined)?.detail?.reason;
      probeWake(reason === "resume");
    };
    const onOnline = () => probeWake(false);
    window.addEventListener("ij-power-resume", onPowerResume);
    window.addEventListener("ij-service-ready", onReady);
    window.addEventListener("online", onOnline);
    return () => {
      window.removeEventListener("ij-power-resume", onPowerResume);
      window.removeEventListener("ij-service-ready", onReady);
      window.removeEventListener("online", onOnline);
    };
  }, [markLost]);
  // v1.422.0 review: a limit card that waits by itself carries the reply on
  // with nobody pressing anything — read the session again while it waits
  // (one read at a time), so the carried-on reply is followed here.
  const waitReadOutRef = useRef(false);
  useVisibleInterval(
    () => {
      if (waitReadOutRef.current) return;
      waitReadOutRef.current = true;
      void load({ follow: true }).finally(() => {
        waitReadOutRef.current = false;
      });
    },
    CODE_WAIT_REREAD_MS,
    carryFacts.wait !== null && !running && !following && !lost,
  );
  // v1.417.0 (a USER BUG: "it seems to be getting stuck"): the reply ended
  // while helpers work on in the background; when they finish, the tool
  // writes a report of its own that no message owns. Read the session again
  // meanwhile (only while the window is seen) so that report appears as it
  // is written — and stop once nothing is happening.
  const bgRereadMs = backgroundRereadMs(session, running);
  // v1.417.0 review: one such read at a time — a slow answer is never
  // stacked under the next tick (nor overtaken by it, which would draw an
  // older record over a newer one).
  const bgReadOutRef = useRef(false);
  useVisibleInterval(
    () => {
      if (bgReadOutRef.current) return;
      bgReadOutRef.current = true;
      void load({ follow: true }).finally(() => {
        bgReadOutRef.current = false;
      });
    },
    bgRereadMs,
    bgRereadMs > 0 && !lost,
  );
  // The read that said "nothing is happening" any more: one more read, so
  // the end of the report is on screen (never on a send, a switch or a lost
  // daemon — those read for themselves).
  const bgWatchRef = useRef<{ sid: string; on: boolean }>({ sid: "", on: false });
  const bgOn = bgRereadMs > 0;
  useEffect(() => {
    const prev = bgWatchRef.current;
    bgWatchRef.current = { sid: sessionId, on: bgOn };
    if (prev.on && !bgOn && prev.sid === sessionId && session && !runningRef.current && !lost) {
      void load({ follow: true });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bgOn, sessionId]);

  // v1.798.0: opt-in pre-warm on open (default OFF). When enabled by the user,
  // quietly pre-warms an idle session's coding tool once per session open.
  useEffect(() => {
    if (!active || !prewarmOnOpen || running || !session || session.id !== sessionId) return;
    if (isArchived(session) || session.source === "disk") return;
    if (prewarmedSessionRef.current === sessionId) return;
    prewarmedSessionRef.current = sessionId;
    post(`${SESSIONS}/${encodeURIComponent(sessionId)}/prewarm`, {}).catch(() => undefined);
  }, [active, prewarmOnOpen, running, session, sessionId]);

  const togglePrewarm = useCallback((next: boolean) => {
    setPrewarmOnOpen(next);
    writePrewarmOnOpen(next);
  }, []);

  // v1.422.0 (C4.7): while this session is on screen (the window seen), say
  // so to Iron Jarvis once a minute: the session in front is closed after 60
  // minutes with nothing to do instead of 15. Never on mount (the first read
  // already says it); a hidden window stops beating, and within minutes the
  // session is back on the 15-minute rule. Errors change nothing.
  useVisibleInterval(() => {
    post(`${SESSIONS}/${encodeURIComponent(sessionId)}/seen`).catch(() => undefined);
  }, CODE_SEEN_BEAT_MS);

  // The newest stays in view only for a reader who is AT the bottom (the
  // chat's rule); upward wheel/touch/scrollbar intent detaches immediately so
  // gentle trackpad scrolls never fight 60fps streaming.
  const detachFollow = useCallback(() => {
    atBottomRef.current = false;
    setAway(true);
  }, []);
  const isFollowing = useCallback(() => atBottomRef.current, []);
  const onScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    const top = el.scrollTop;
    const dist = el.scrollHeight - top - el.clientHeight;
    const movedUp = top < lastScrollTopRef.current - 1;
    lastScrollTopRef.current = top;
    const at = atBottomRef.current ? !movedUp && dist <= BOTTOM_SLACK_PX : !movedUp && dist <= REATTACH_SLACK_PX;
    atBottomRef.current = at;
    setAway(!at);
    if (at) setJump(false);
  }, []);
  useEffect(() => {
    if (atBottomRef.current) pinToBottom(sentinelRef.current);
    else setJump(true);
  }, [conv.items]);
  const jumpToLatest = useCallback(() => {
    atBottomRef.current = true;
    setAway(false);
    setJump(false);
    pinToBottom(sentinelRef.current);
  }, []);

  // v1.473.0: only the newest rows are drawn (lib/codeWindow); a long
  // session's earlier rows wait behind "Show earlier". The first row drawn is
  // decided once a session's rows are there, kept while the reader reads
  // (rows that stream in are added below it), and cut back to one window when
  // the drawn part has grown long and the reader is at the bottom.
  const [drawn, setDrawn] = useState<{ session: string; from: number } | null>(null);
  const convItemsRef = useRef(conv.items);
  convItemsRef.current = conv.items;
  const drawFrom = drawn && drawn.session === sessionId
    ? Math.min(drawn.from, conv.items.length)
    : windowStart(conv.items);
  const drawnRef = useRef(drawn);
  drawnRef.current = drawn;
  const rowsSeenRef = useRef(0);
  useEffect(() => {
    if (!conv.items.length) return;
    if (!drawn || drawn.session !== sessionId) setDrawn({ session: sessionId, from: windowStart(conv.items) });
  }, [conv.items, sessionId, drawn]);
  useEffect(() => {
    // Only rows that ARRIVED cut the drawn part back (never a "Show
    // earlier" press), and only for a reader at the bottom.
    const grew = conv.items.length > rowsSeenRef.current;
    rowsSeenRef.current = conv.items.length;
    const d = drawnRef.current;
    if (!grew || !d || d.session !== sessionId || !atBottomRef.current) return;
    if (conv.items.length - d.from > REWINDOW_AT) {
      setDrawn({ session: sessionId, from: windowStart(conv.items) });
      nextFrame(() => pinToBottom(sentinelRef.current));
    }
  }, [conv.items, sessionId]);
  const foldedMessages = useMemo(() => hiddenMessages(conv.items, drawFrom), [conv.items, drawFrom]);
  /** Draw the window before the first row drawn; the reader stays where
   *  they were (the rows grow above them). */
  const showEarlier = useCallback(() => {
    const el = scrollRef.current;
    const fromBottom = el ? el.scrollHeight - el.scrollTop : 0;
    setDrawn((d) => ({
      session: sessionId,
      from: windowStart(convItemsRef.current, d && d.session === sessionId ? d.from : 0),
    }));
    nextFrame(() => {
      const box = scrollRef.current;
      if (box) box.scrollTop = Math.max(0, box.scrollHeight - fromBottom);
    });
  }, [sessionId]);

  /** v1.412.0: a note for the reply that is running (Ctrl+Enter while it
   *  works): optimistic echo in transcript, rolled back on error. No reply
   *  running after all (409 `not_working`) → it goes as a message. */
  const steer = useCallback(async (payload: ComposerPayload) => {
    const cur = sessionRef.current;
    if (!cur || steeringRef.current) return;
    const startedSessionId = cur.id;
    const startedGen = genRef.current;
    const words = payload.text.trim();
    const uploads = payload.uploads;
    const picks = payload.picks;
    const all = [...uploads.map((f) => f.path), ...picks];
    if (!words && !all.length) return;
    const tempId = `__opt_s_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`;
    const optSteer: CodeEvent = {
      type: "steer",
      at: new Date().toISOString(),
      id: tempId,
      text: words,
      files: all,
      state: "sent",
      how: "",
    };
    steeringRef.current = true;
    setSteering(true);
    setNote(null);
    setEvents((prev) => [...prev, optSteer]);
    try {
      const res = await post<{ id?: string; state?: string }>(`${SESSIONS}/${encodeURIComponent(startedSessionId)}/steer`, {
        text: words,
        ...(all.length ? { files: all } : {}),
      });
      if (!sessionMountedRef.current || genRef.current !== startedGen || sessionRef.current?.id !== startedSessionId) return;
      const id = typeof res?.id === "string" ? res.id : "";
      if (id) {
        notesMineRef.current.set(id, { text: words, files: picks, uploads });
        setEvents((prev) => {
          const alreadyHasReal = prev.some((e) => e.type === "steer" && e.id === id);
          if (alreadyHasReal) return prev.filter((e) => !(e.type === "steer" && e.id === tempId));
          return prev.map((e) => (e.type === "steer" && e.id === tempId ? { ...e, id } : e));
        });
        // It ended while the note went out: nothing reached the tool.
        if (res?.state === "returned" || returnedEarlyRef.current.has(id)) giveNoteBack(id);
      } else {
        setEvents((prev) => prev.filter((e) => !(e.type === "steer" && e.id === tempId)));
      }
    } catch (e) {
      if (!sessionMountedRef.current || genRef.current !== startedGen || sessionRef.current?.id !== startedSessionId) return;
      setEvents((prev) => prev.filter((e) => !(e.type === "steer" && e.id === tempId)));
      const body = e instanceof ApiError ? (e as ApiError & { body?: unknown }).body : null;
      const code = body && typeof body === "object" ? (body as { code?: unknown }).code : undefined;
      if (code === "not_working") {
        // The reply had ended: the words (and files) go as a message now —
        // a refused message puts them back in the box itself.
        setRunning(false);
        runningRef.current = false;
        void sendRef.current?.(words, all);
        return;
      }
      restoreComposer({ text: words, mode: "ifEmpty", files: picks, uploads });
      setNote(errorWords(e, "Your note did not reach the coding tool."));
    } finally {
      if (genRef.current === startedGen && sessionRef.current?.id === startedSessionId) {
        steeringRef.current = false;
        if (sessionMountedRef.current) setSteering(false);
      }
    }
  }, [giveNoteBack]);

  /** v1.418.0 (C4.8): the waiting messages taken back into the box (the
   *  reply ended with Stop, a failure or an account's limit card — nothing
   *  is sent behind the user's back). Once at a time. */
  const takeBack = useCallback(async () => {
    if (takingBackRef.current) return;
    takingBackRef.current = true;
    try {
      const raw = await post<{ taken?: unknown }>(`${SESSIONS}/${encodeURIComponent(sessionId)}/queue/take`);
      const items = decodeQueue({ queued: raw?.taken })?.queued ?? [];
      setQueued([]);
      if (!items.length) return;
      const joined = wordsBack("", items);
      // v1.544.0: their comments go back above the box with their words
      // (a daemon that hands comments back is one that takes them).
      restoreComments(buildCodeCommentsKey(sessionId), items.flatMap((i) => i.comments ?? []));
      const back = items.flatMap((i) => i.files);
      restoreComposer({
        text: joined,
        mode: "append",
        files: back,
      });
      setInfo(queuedBackWords(toolLabel(sessionToolRef.current, toolsRef.current), items.length));
    } catch (e) {
      setNote(errorWords(e, "Your waiting messages could not be read back."));
    } finally {
      takingBackRef.current = false;
    }
  }, [sessionId]);
  takeBackRef.current = takeBack;
  const steerRef = useRef(steer);
  steerRef.current = steer;

  /** v1.418.0 (C4.8): Enter while it works QUEUES the message optimistically:
   *  it appears under the box immediately and rolls back cleanly on error.
   *  No reply running after all (409 `not_working`) → it goes as a message now. */
  const queueIt = useCallback(async (payload: ComposerPayload) => {
    if (!session) return;
    const words = payload.text.trim();
    const uploads = payload.uploads;
    const picks = payload.picks;
    const all = [...uploads.map((f) => f.path), ...picks];
    // v1.544.0: the comments above the box wait with this message (a message
    // may be comments alone). They leave the box with its words.
    // v1.544.0 review: a typed command ("/compact") takes none — they stay
    // as chips for the next message.
    const sid = session.id;
    const key = buildCodeCommentsKey(sid);
    const has = takesCommentsRef.current && !isTypedCommand(words) && getComments(key).length > 0;
    if (!words && !all.length && !has) return;
    setNote(null);
    const noted: CodeComment[] = has ? takeComments(key) : [];
    const notedBody = noted.length ? commentsBody(noted) : [];
    const tempId = `__opt_q_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`;
    const optItem: QueuedMessage = {
      id: tempId,
      text: words,
      files: all,
      ...(notedBody.length ? { comments: notedBody } : {}),
    };
    setQueued((cur) => [...cur, optItem]);
    try {
      const raw = await post<unknown>(`${SESSIONS}/${encodeURIComponent(session.id)}/queue`, {
        text: words,
        ...(all.length ? { files: all } : {}),
        ...(notedBody.length ? { comments: notedBody } : {}),
      });
      const q = decodeQueue(raw);
      if (q) {
        setQueued(q.queued);
        if (q.held && q.queued.length) void takeBackRef.current?.();
      }
    } catch (e) {
      setQueued((cur) => cur.filter((x) => x.id !== tempId));
      const body = e instanceof ApiError ? (e as ApiError & { body?: unknown }).body : null;
      const code = body && typeof body === "object" ? (body as { code?: unknown }).code : undefined;
      if (code === "not_working") {
        setRunning(false);
        runningRef.current = false;
        // (Its comments go with it: they left the box with its words. Only
        // to THIS session: a send that would go anywhere else puts them back
        // under this session's key instead.)
        void sendRef.current?.(words, all, noted, sid);
        return;
      }
      restoreComposer({ text: words, mode: "ifEmpty", files: picks, uploads });
      restoreComments(key, noted);
      setNote(errorWords(e, "Your message could not wait for the reply. Send it again once it ends."));
    }
  }, [session]);

  /** v1.418.0 (C4.8): a waiting message taken off the queue (its ×). */
  const removeQueued = useCallback(
    async (id: string) => {
      if (!session) return;
      setQueued((cur) => cur.filter((q) => q.id !== id));
      try {
        const raw = await post<unknown>(`${SESSIONS}/${encodeURIComponent(session.id)}/queue/${encodeURIComponent(id)}/remove`);
        const q = decodeQueue(raw);
        if (q) setQueued(q.queued);
      } catch (e) {
        if (!(e instanceof ApiError && e.status === 404)) setNote(errorWords(e, "That waiting message was not removed."));
      }
    },
    [session],
  );

  /** v1.418.0 (C4.4, wired here): the whole text the record keeps for one
   *  step (`GET …/events/{item}`); null when it cannot be read. */
  const expandStep = useCallback(
    async (item: string) => {
      try {
        return decodeItemText(await get<unknown>(`${SESSIONS}/${encodeURIComponent(sessionId)}/events/${encodeURIComponent(item)}`));
      } catch {
        return null;
      }
    },
    [sessionId],
  );

  /** v1.418.0 (C4.6): the page of steps before the oldest one shown. The
   *  reader stays where they were (the new rows grow above them). */
  const loadEarlier = useCallback(async () => {
    if (!session || !older.cursor || loadingEarlier) return;
    setLoadingEarlier(true);
    const gen = genRef.current;
    const el = scrollRef.current;
    const fromBottom = el ? el.scrollHeight - el.scrollTop : 0;
    try {
      const raw = await get<unknown>(eventsPagePath(SESSIONS, session.id, older.cursor));
      if (gen !== genRef.current) return;
      const page = decodeEventsPage(raw);
      setEarlierEvents((prev) => prependEvents(page.events, prev));
      setOlder({ cursor: page.older, earlier: page.earlier });
      nextFrame(() => {
        const box = scrollRef.current;
        if (box) box.scrollTop = Math.max(0, box.scrollHeight - fromBottom);
      });
    } catch (e) {
      if (gen === genRef.current) setNote(errorWords(e, "The earlier steps could not be loaded."));
    } finally {
      if (gen === genRef.current) setLoadingEarlier(false);
    }
  }, [session, older.cursor, loadingEarlier]);

  /** `handed`: a message that skips the box (the first message, Retry, a
   *  pane's press, a note or waiting message whose reply had ended). `boxPayload`
   *  carries text/picks/uploads from CodeComposer. */
  const send = useCallback(async (
    handed?: string,
    handedFiles?: string[],
    handedComments?: readonly CommentBody[],
    /** v1.544.0 review: the session this handed message was written in — it
     *  is never sent to another one. */
    onlyFor?: string,
    boxPayload?: ComposerPayload,
  ) => {
    if (!session) return;
    if (onlyFor !== undefined && !sameSession(session.id, onlyFor)) {
      restoreComments(buildCodeCommentsKey(onlyFor), handedComments ?? []);
      return;
    }
    const fromBox = handed === undefined && boxPayload !== undefined;
    if (fromBox && runningRef.current) {
      void queueIt(boxPayload);
      return;
    }
    const typedNow = handed ?? boxPayload?.text ?? "";
    const words = typedNow.trim();
    const uploads: HarnessFile[] = fromBox ? boxPayload.uploads : [];
    const picks = fromBox ? boxPayload.picks : [];
    // 27-c (R5.18): "show me it works" typed ALONE presses Show me under the
    // newest reply's pictures (one press path: that row's own), as in Chat ›
    // Code. With anything else in the box it is an ordinary message.
    const showMeTurn = typedShowMeTurn(words, {
      handed: !fromBox,
      files: uploads.length + picks.length,
      comments: fromBox ? getComments(buildCodeCommentsKey(session.id)).length : 0,
      ownCopy: worksInOwnCopy(session),
    }, convItemsRef.current);
    if (showMeTurn && requestShowMe(session.id, showMeTurn)) {
      return;
    }
    const sent = fromBox ? [...uploads.map((f) => f.path), ...picks] : (handedFiles ?? []);
    const commentsKeyNow = buildCodeCommentsKey(session.id);
    // v1.544.0 review: a typed command of the tool's own ("/compact",
    // "/model opus") takes no comments: they stay as chips, unspent.
    const fromBoxComments =
      fromBox &&
      takesCommentsRef.current &&
      !isTypedCommand(words) &&
      getComments(commentsKeyNow).length > 0;
    if ((!words && !sent.length && !fromBoxComments && !handedComments?.length) || runningRef.current) return;
    // The comments this message carries: taken out of the store with the
    // box's words (a refusal puts them back), or the ones handed with it.
    const noted: readonly CommentBody[] =
      fromBox ? (fromBoxComments ? takeComments(commentsKeyNow) : []) : (handedComments ?? []);
    const notedBody = commentsBody(noted);
    const gen = genRef.current;
    const turnId = mintTurnId();
    followedTurnsRef.current.add(turnId); // v1.418.0 (C4.8)
    sendSeqRef.current += 1;
    const mine: CodeEvent = {
      type: "user",
      at: new Date().toISOString(),
      text: words,
      files: sent,
      ...(notedBody.length ? { comments: notedBody } : {}),
    };
    optimisticRef.current = mine;
    setEvents((prev) => [...prev, mine]);
    const typed = typedNow;
    // The daemon titles an untitled session by its first message (the
    // chat's rule); the list says so at once, before its next read.
    if (!session.title.trim()) {
      const echo = firstMessageTitle(words);
      if (echo) onChanged({ ...session, title: echo });
    }
    setNote(null);
    setRunning(true);
    runningRef.current = true;
    // v1.412.0: a session with no folder gets its own folder with this first
    // message — its header names it as soon as the daemon has made it.
    if (session.noFolder && !session.folder) {
      const sid = session.id;
      if (folderTimerRef.current !== null) {
        clearTimeout(folderTimerRef.current);
      }
      folderTimerRef.current = setTimeout(() => {
        folderTimerRef.current = null;
        if (!sessionMountedRef.current || genRef.current !== gen || sessionRef.current?.id !== sid) return;
        get<unknown>(`${SESSIONS}/${encodeURIComponent(sid)}?limit=1`)
          .then((raw) => {
            if (!sessionMountedRef.current || genRef.current !== gen || sessionRef.current?.id !== sid) return;
            const v = decodeCodeSessionView(raw);
            if (v && v.session.folder) {
              setSession((cur) => (cur && cur.id === sid ? { ...cur, folder: v.session.folder } : cur));
            }
          })
          .catch(() => undefined);
      }, 800);
    }
    // Sending shows the newest again.
    atBottomRef.current = true;
    setJump(false);
    lastEventIdRef.current = { turnId, eventId: null };
    await follow(
      gen,
      `${SESSIONS}/${encodeURIComponent(session.id)}/turn`,
      {
        text: words,
        turn_id: turnId,
        ...(sent.length ? { files: sent } : {}),
        ...(notedBody.length ? { comments: notedBody } : {}),
      },
      null,
      (words2, here) => {
        // v1.544.0: its comments go back above the box — under THIS
        // session's key, so also when the user has opened another session
        // meanwhile (they are there when this one is opened again).
        restoreComments(commentsKeyNow, noted);
        if (!here) return;
        // Refused before anything ran: no bubble for a message that never
        // went; the words and files go back in the box, with the reason.
        optimisticRef.current = null;
        setEvents((prev) => prev.filter((e) => e !== mine));
        restoreComposer({
          text: typed,
          mode: "ifEmpty",
          files: fromBox ? picks : (handedFiles ?? []),
          uploads,
        });
        setNote(words2);
      },
      turnId,
    );
  }, [session, follow, onChanged, queueIt]);
  const sendRef = useRef<typeof send | null>(null);
  sendRef.current = send;

  const onSendBox = useCallback(
    (payload: ComposerPayload): boolean => {
      if (!sessionRef.current) return false;
      const words = payload.text.trim();
      const hasFiles = payload.uploads.length > 0 || payload.picks.length > 0;
      const commentsKeyNow = buildCodeCommentsKey(sessionRef.current.id);
      const hasComments =
        takesCommentsRef.current && !isTypedCommand(words) && getComments(commentsKeyNow).length > 0;
      if (!words && !hasFiles && !hasComments) return false;
      if (runningRef.current) {
        void queueIt(payload);
        return true;
      }
      void sendRef.current?.(undefined, undefined, undefined, undefined, payload);
      return true;
    },
    [queueIt],
  );

  const onSteerBox = useCallback((payload: ComposerPayload): boolean => {
    if (!sessionRef.current || steeringRef.current) return false;
    if (!payload.text.trim() && !payload.uploads.length && !payload.picks.length) return false;
    void steerRef.current(payload);
    return true;
  }, []);

  // v1.472.0: the panes read only the newest message with files from the
  // conversation, so they are handed that one event (the same list while it
  // does not change) and a send that never changes: a streamed word no
  // longer draws the panes again.
  const sendFromPanes = useCallback((t: string) => void sendRef.current?.(t), []);
  // 22-b: the Branch view's Discard, the same function frame after frame
  // (a new one per render drew the panes again on every streamed word).
  // The session is still being read on the first frames (null then).
  const paneSessionId = session?.id ?? "";
  const archivedFromPanes = useCallback(() => onArchived(paneSessionId), [onArchived, paneSessionId]);
  const paneEventsRef = useRef<readonly CodeEvent[]>([]);
  const paneEvents = useMemo(() => {
    let found: CodeEvent | null = null;
    for (let i = allEvents.length - 1; i >= 0; i -= 1) {
      const e = allEvents[i];
      if ((e.type === "user" || (e.type === "steer" && e.state === "sent")) && e.files.length) {
        found = e;
        break;
      }
    }
    const prev = paneEventsRef.current;
    const next: readonly CodeEvent[] = found ? (prev[0] === found ? prev : [found]) : prev.length ? [] : prev;
    paneEventsRef.current = next;
    return next;
  }, [allEvents]);
  /** Event-driven refresh trigger for CodePanes `/changes`: increments only
   *  when a file-modifying or command tool finishes (stays constant across
   *  60fps text/thinking streaming frames so CodePanes draws 0 times). */
  const changesTick = useMemo(() => {
    const doneTools = new Set<string>();
    for (const e of allEvents) {
      if (e.type === "tool" && e.status === "done" && (e.kind === "edit" || e.kind === "write" || e.kind === "command")) {
        doneTools.add(e.item);
      }
    }
    return doneTools.size;
  }, [allEvents]);
  /** v1.799.0 + v1.800.0: contextual Swarm visibility — strictly false for normal sessions. */
  const hasSwarm = useMemo(
    () => Boolean(session?.hasSwarm) || Boolean(teamRun) || eventsHaveSwarm(allEvents),
    [session?.hasSwarm, teamRun, allEvents],
  );
  const [swarmOpenSeq, setSwarmOpenSeq] = useState(0);
  const [swarmExpanded, setSwarmExpanded] = useState(false);
  const prevTeamSessionIdRef = useRef(sessionId);
  useEffect(() => {
    if (prevTeamSessionIdRef.current === sessionId) return;
    prevTeamSessionIdRef.current = sessionId;
    setSwarmExpanded(false);
    setTeamModalOpen(false);
    teamPollSeqRef.current += 1;
    teamHydratedRef.current = null;
    setTeamRun(null);
    stopSeqRef.current += 1;
    stoppingRef.current = false;
    setStopPending(null);
    setStopping(false);
  }, [sessionId]);
  useEffect(() => {
    if (!active) {
      setSwarmExpanded(false);
      setTeamModalOpen(false);
    }
  }, [active]);
  const openSwarmTab = useCallback(() => setSwarmOpenSeq((n) => n + 1), []);

  // v1.800.0: hydrate active team state ONCE when returning to a session that
  // already has swarm activity (`hasSwarm === true`). Regular idle sessions
  // (`!hasSwarm`) still make zero `/team` requests.
  const sessionHasSwarm = session?.id === sessionId && session.hasSwarm === true;
  useEffect(() => {
    if (!active || !sessionHasSwarm) return;
    if (teamHydratedRef.current === sessionId) return;
    let live = true;
    const ac = new AbortController();
    const targetSessionId = sessionId;
    const seq = ++teamPollSeqRef.current;
    get<unknown>(teamStatusPath(targetSessionId), { signal: ac.signal })
      .then((raw) => {
        if (!live || !sessionMountedRef.current || seq !== teamPollSeqRef.current || sessionIdRef.current !== targetSessionId) return;
        teamHydratedRef.current = targetSessionId;
        const st = decodeTeamStatus(raw);
        if (st.run) setTeamRun(st.run);
      })
      .catch(() => {
        // Clear hydration mark on failure so a daemon reconnect (sessionEpoch tick) retries cleanly.
        if (live && seq === teamPollSeqRef.current && teamHydratedRef.current === targetSessionId) {
          teamHydratedRef.current = null;
        }
      });
    return () => {
      live = false;
      ac.abort();
    };
  }, [active, sessionHasSwarm, sessionId, sessionEpoch]);

  // v1.800.0: poll active team run ONLY while a run is actively running and
  // Build › Code is visible — zero requests for idle sessions.
  const teamRunActive = teamRun?.status === "running";
  const pollTeamRun = useCallback(() => {
    if (!active || !teamRunActive) return;
    const seq = ++teamPollSeqRef.current;
    get<unknown>(teamStatusPath(sessionId))
      .then((raw) => {
        if (seq !== teamPollSeqRef.current) return;
        const st = decodeTeamStatus(raw);
        setTeamRun(st.run);
      })
      .catch(() => {
        /* keep last known run state on transient failure */
      });
  }, [active, teamRunActive, sessionId]);
  useVisibleInterval(pollTeamRun, TEAM_POLL_MS, active && teamRunActive);

  // v1.412.0: the start composer's words go as the first message, once.
  const firstRef = useRef<string | null>(firstMessage);
  const firstFilesRef = useRef<string[]>(firstFiles ?? []);
  useEffect(() => {
    const words = firstRef.current;
    const withFiles = firstFilesRef.current;
    if ((words === null || (!words && !withFiles.length)) || !session || running) return;
    firstRef.current = null;
    firstFilesRef.current = [];
    onFirstSent?.();
    void send(words, withFiles);
  }, [session, running, send, onFirstSent]);

  // v1.512.0 (second review H1): a reply that ended takes its pending Stop
  // with it (an answer still on its way is for that reply: dropped). A new
  // session starts with `running` false, so it is cleared there too.
  runningNowRef.current = running;
  const prevRunningRef = useRef(running);
  useEffect(() => {
    if (prevRunningRef.current === running) return;
    prevRunningRef.current = running;
    if (running) return;
    stopSeqRef.current += 1;
    stoppingRef.current = false;
    setStopPending(null);
    setStopping(false);
  }, [running]);

  const stop = useCallback(() => {
    if (!session || stoppingRef.current) return;
    stoppingRef.current = true;
    const startedId = session.id;
    const seq = ++stopSeqRef.current;
    setStopping(true);
    post<{ stop_pending?: unknown; words?: unknown } | null>(
      `${SESSIONS}/${encodeURIComponent(startedId)}/interrupt`,
    )
      .then(
        (r) => {
          if (
            !sessionMountedRef.current ||
            seq !== stopSeqRef.current ||
            sessionIdRef.current !== startedId ||
            !runningNowRef.current
          ) {
            return;
          }
          // v1.512.0 (H1): told, and still running — the daemon's own words,
          // as sent. Any other answer (stopped, closed) clears the line.
          const words = r && r.stop_pending === true && typeof r.words === "string" ? r.words : "";
          setStopPending(words || null);
        },
        (e) => {
          if (
            !sessionMountedRef.current ||
            seq !== stopSeqRef.current ||
            sessionIdRef.current !== startedId
          ) {
            return;
          }
          setNote(errorWords(e, "Stop did not reach the coding tool."));
        },
      )
      .finally(() => {
        if (seq === stopSeqRef.current && sessionIdRef.current === startedId) {
          stoppingRef.current = false;
          if (sessionMountedRef.current) setStopping(false);
        }
      });
  }, [session]);

  // v1.422.0 (B4): the user's own "Close it now" for a session kept open
  // because its tool runs a program (two presses: the program stops too).
  // v1.512.0 (H1): also offered beside a Stop the tool has not acted on.
  const closeTool = useCallback(async () => {
    if (!session || closeToolRef.current) return;
    closeToolRef.current = true;
    const gen = genRef.current;
    const sid = session.id;
    try {
      await post(`${SESSIONS}/${encodeURIComponent(sid)}/close`);
      if (!sessionMountedRef.current || gen !== genRef.current || sessionIdRef.current !== sid) return;
      setNote(null);
      setStopPending(null);
      void load({ follow: false });
    } catch (e) {
      if (sessionMountedRef.current && gen === genRef.current && sessionIdRef.current === sid) {
        setNote(errorWords(e, `${toolName} could not be closed.`));
      }
    } finally {
      if (gen === genRef.current && sessionIdRef.current === sid) {
        closeToolRef.current = false;
      }
    }
  }, [session, toolName, load]);

  // v1.801.0: restart a session's coding tool process after an on-disk CLI update.
  const restartCli = useCallback(async () => {
    if (!session || restartingCliRef.current || restartingCli || runningRef.current) return;
    restartingCliRef.current = true;
    const gen = genRef.current;
    const sid = session.id;
    const targetVer = session.cliUpdatedTo;
    setRestartingCli(true);
    setNote(null);
    setInfo(null);
    try {
      const res = await restartSessionCli(sid);
      if (!sessionMountedRef.current || gen !== genRef.current || sessionIdRef.current !== sid) return;
      if (res.restarted) {
        setInfo(
          targetVer
            ? `${toolName} restarted on ${formatCliVersion(targetVer)}.`
            : `${toolName} restarted.`,
        );
      }
      await load({ follow: false });
      if (!sessionMountedRef.current || gen !== genRef.current || sessionIdRef.current !== sid) return;
      onConfigSaved?.();
    } catch (e) {
      if (sessionMountedRef.current && gen === genRef.current && sessionIdRef.current === sid) {
        setNote(errorWords(e, `${toolName} could not be restarted.`));
      }
    } finally {
      if (gen === genRef.current && sessionIdRef.current === sid) {
        restartingCliRef.current = false;
        if (sessionMountedRef.current) setRestartingCli(false);
      }
    }
  }, [session, restartingCli, toolName, load, onConfigSaved]);

  /** v1.802.0: reconcile drained/cleared asks immediately after a live mode
   *  upgrade (`applied.mode === "now"` or `resolved_asks > 0`) or multi-card
   *  `allow_commands` without disrupting an active SSE stream or flickering. */
  const syncResolvedAsks = useCallback(async () => {
    const gen = genRef.current;
    answerSeqRef.current += 1;
    if (!followingRef.current) {
      await load({ follow: false });
      return;
    }
    try {
      const raw = await get<unknown>(`${SESSIONS}/${encodeURIComponent(sessionId)}`);
      if (gen !== genRef.current) return;
      const view = decodeCodeSessionView(raw);
      if (!view) return;
      setExtra(view.pending);
      const resolvedEvs = view.events.filter((e) => e.type === "resolved");
      if (resolvedEvs.length) {
        setEvents((prev) => applyEvents(prev, resolvedEvs, optimisticRef));
      }
    } catch {
      /* live SSE stream continues delivering resolved frames */
    }
  }, [sessionId, load]);

  const answer = useCallback(
    async (ask: OpenAsk, a: CodeAnswer) => {
      if (!session) return;
      setAskError(null);
      const hadMoreAsks = openAsksCountRef.current > 1;
      const optResolved: CodeEvent = {
        type: "resolved",
        at: new Date().toISOString(),
        requestId: ask.requestId,
        decision: ask.type === "question" ? (a.decision === "deny" ? "deny" : "answered") : a.decision,
      };
      // Optimistically resolve so the card dismisses immediately; roll back on error.
      answeredRef.current.add(ask.requestId);
      answerSeqRef.current += 1;
      setEvents((prev) =>
        prev.some((e) => e.type === "resolved" && e.requestId === ask.requestId) ? prev : [...prev, optResolved],
      );
      try {
        const res = await post<unknown>(`${SESSIONS}/${encodeURIComponent(session.id)}/answer`, {
          request_id: ask.requestId,
          decision: a.decision,
          ...(a.message ? { message: a.message } : {}),
          ...(a.answers ? { answers: a.answers } : {}),
        });
        if (a.decision === "allow_commands" && (resolvedAsksCount(res) > 0 || hadMoreAsks)) {
          void syncResolvedAsks();
        }
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) {
          // Answered elsewhere, or the tool stopped asking.
          setEvents((prev) =>
            prev.map((ev) =>
              ev === optResolved ? { type: "resolved", at: "", requestId: ask.requestId, decision: "cancelled" } : ev,
            ),
          );
          return;
        }
        answeredRef.current.delete(ask.requestId);
        setEvents((prev) => prev.filter((ev) => ev !== optResolved));
        setAskError(errorWords(e, "The answer did not reach the coding tool. Try again."));
      }
    },
    [session, syncResolvedAsks],
  );

  /** v1.414.0: a session the daemon answered with (the Iron Jarvis tools
   *  chip's change). */
  const adoptSession = useCallback(
    (next: CodeSession) => {
      setSession(next);
      onChanged(next);
    },
    [onChanged],
  );

  // v1.483.1: a change made while a reply runs keeps the page's short note
  // only until the change's own line is drawn (it comes with the reply's
  // stream): said once, and never lost when the line does not come.
  // Only THAT note is ever taken away (by its text), and the watch ends as
  // soon as anything else is shown in its place.
  const [noteUntilLine, setNoteUntilLine] = useState<{ lines: number; text: string } | null>(null);
  useEffect(() => {
    if (noteUntilLine === null) return;
    if (info !== noteUntilLine.text) {
      setNoteUntilLine(null);
      return;
    }
    if (changeLines(events) > noteUntilLine.lines) {
      setInfo(null);
      setNoteUntilLine(null);
    }
  }, [events, info, noteUntilLine]);

  const change = useCallback(
    async (patchIn: Record<string, unknown>) => {
      if (!session) return;
      setNote(null);
      setInfo(null);
      setNoteUntilLine(null);
      // What is drawn AND what waits for the next frame: an earlier change's
      // line still waiting must not stand in for this one's.
      const linesBefore = changeLines([...eventsNowRef.current, ...pendingRef.current]);
      try {
        const raw = await patch<unknown>(`${SESSIONS}/${encodeURIComponent(session.id)}`, patchIn);
        // v1.475.0: a model or effort change in a conversation is said by the
        // daemon's own line in it (read again below), so no second note here.
        // v1.483.1: while a reply runs the note shows until the line the
        // reply's stream brings is drawn (`noteUntilLine`).
        const onlyModel = Object.keys(patchIn).every((k) => k === "model" || k === "effort");
        const saidInConversation = onlyModel && !!session.toolSessionId && !running;
        const later = appliedNextWords(raw);
        // The line already arrived (drawn, or waiting for the next frame):
        // nothing more to say.
        const lineCame =
          onlyModel && running && changeLines([...eventsNowRef.current, ...pendingRef.current]) > linesBefore;
        if (later && !saidInConversation && !lineCame) {
          setInfo(later);
          if (onlyModel && running) setNoteUntilLine({ lines: linesBefore, text: later });
        }
        const keeps = keepsLastOf(raw);
        if (keeps !== null) setKeepsLast(keeps);
        const folder = piFolderOf(raw);
        if (folder !== undefined) setPiFolder(folder);
        const next = decodeCodeSession(raw);
        const drainedAsks = resolvedAsksCount(raw);
        const modeAppliedNow = "mode" in patchIn && appliedNow(raw, "mode");
        const shouldSyncAsks = drainedAsks > 0 || (modeAppliedNow && openAsksCountRef.current > 0);
        if (next) {
          setSession(next);
          onChanged(next);
          if (shouldSyncAsks) {
            void syncResolvedAsks();
          } else if (("model" in patchIn || "effort" in patchIn) && next.toolSessionId && !running) {
            // v1.475.0: a model or effort change in a conversation leaves a
            // line in it (the daemon writes it): read the conversation again to
            // show it. While a reply runs the line comes with its stream.
            void load({ follow: false });
          }
        } else {
          void load({ follow: false });
        }
      } catch (e) {
        setNote(errorWords(e, "That change did not save."));
      }
    },
    [session, onChanged, load, running, syncResolvedAsks],
  );

  /** The account hit its limit: carry on with the same conversation on the
   *  next account of the same tool (Iron-Proxy picks it). A refusal (no
   *  other account) is said in its words. */
  /** v1.417.0 (C4.9): Retry on the newest failed reply — the same message
   *  again, its files by path (they went up already).
   *  v1.422.0 review: a carry-on Iron Jarvis sent (its `carry`) is run again
   *  by the daemon, hidden (POST …/continue) — its words are Iron Jarvis's to
   *  the tool and must never be sent as the user's own message. */
  const continueCutRef = useRef<(() => Promise<void>) | null>(null);
  // v1.441.0: a branch just made lands with its message in the box.
  const draftTakenRef = useRef(false);
  useEffect(() => {
    if (!initialDraft || draftTakenRef.current || !session) return;
    draftTakenRef.current = true;
    if (initialDraft.text) restoreComposer({ text: initialDraft.text, mode: "ifEmpty" });
    if (initialDraft.note) setInfo(initialDraft.note);
  }, [initialDraft, session]);

  /** v1.441.0: Branch from here — a NEW session (the page opens it). */
  const sessionIdNow = session?.id ?? "";
  const sessionFolder = session?.folder ?? "";
  const sessionSource = session?.source ?? "";
  const branchFrom = useCallback(
    async (at: string) => {
      if (!sessionIdNow || branchingRef.current) return;
      branchingRef.current = true;
      const gen = genRef.current;
      setBranching(true);
      setNote(null);
      try {
        const raw = await post<unknown>(`${SESSIONS}/${encodeURIComponent(sessionIdNow)}/fork`, { at });
        if (gen !== genRef.current) return;
        const a = decodeBranchAnswer(raw);
        if (!a) throw new Error("The branch could not be made.");
        onBranched?.(a);
      } catch (e) {
        if (gen !== genRef.current) return;
        setNote(errorWords(e, "The branch could not be made."));
      } finally {
        if (gen === genRef.current) {
          branchingRef.current = false;
          setBranching(false);
        }
      }
    },
    [sessionIdNow, onBranched],
  );

  /** v1.441.0: Rewind to here — the conversation drops that message and
   *  everything after it; its words come back to the box. v1.543.0:
   *  `expect` (the preview's id) means "and put the folder's files back". */
  const rewindTo = useCallback(
    async (at: string, expect?: string) => {
      if (!sessionIdNow || branchingRef.current) return;
      branchingRef.current = true;
      const gen = genRef.current;
      setBranching(true);
      setNote(null);
      setInfo(null);
      try {
        const body = expect === undefined ? { to: at } : { to: at, files: true, expect };
        const raw = await post<unknown>(`${SESSIONS}/${encodeURIComponent(sessionIdNow)}/rewind`, body);
        if (gen !== genRef.current) return;
        const a = decodeBranchAnswer(raw);
        if (!a) throw new Error("The conversation could not be rewound.");
        if (a.text) restoreComposer({ text: a.text, mode: "ifEmpty" });
        // v1.544.0: the message's comments go back above the box too.
        restoreComments(buildCodeCommentsKey(sessionIdNow), a.comments);
        setInfo(a.note);
        await load({ follow: true });
      } catch (e) {
        if (gen !== genRef.current) return;
        setNote(errorWords(e, "The conversation could not be rewound."));
        if (expect !== undefined) await load({ follow: true }).catch(() => {});
      } finally {
        if (gen === genRef.current) {
          branchingRef.current = false;
          setBranching(false);
        }
      }
    },
    [sessionIdNow, load],
  );

  /** v1.543.0: the rewind preview for one message (what its files would do). */
  const [rewindAsk, setRewindAsk] = useState<{ at: string; plan: RewindPlan | null; error: string | null } | null>(
    null,
  );
  const closeRewindAsk = useCallback(() => {
    rewindPreviewSeqRef.current += 1;
    setRewindAsk(null);
  }, []);
  const askRewind = useCallback(
    async (at: string) => {
      if (!sessionIdNow) return;
      const gen = genRef.current;
      const seq = ++rewindPreviewSeqRef.current;
      setRewindAsk({ at, plan: null, error: null });
      try {
        const raw = await get<unknown>(
          `${SESSIONS}/${encodeURIComponent(sessionIdNow)}/rewind/preview?to=${encodeURIComponent(at)}`,
        );
        if (gen !== genRef.current || seq !== rewindPreviewSeqRef.current) return;
        const plan = decodeRewindPlan(raw);
        if (!plan) throw new Error("The folder could not be read.");
        setRewindAsk({ at, plan, error: null });
      } catch (e) {
        if (gen !== genRef.current || seq !== rewindPreviewSeqRef.current) return;
        const words = errorWords(e, "The folder could not be read.");
        setRewindAsk({ at, plan: null, error: words });
      }
    },
    [sessionIdNow],
  );

  /** v1.543.0: the folder's files only (the conversation stays), or the undo
   *  of the newest rewind's file changes. */
  const filesPress = useCallback(
    async (url: string, body: Record<string, unknown>, fallback: string) => {
      if (!sessionIdNow || branchingRef.current) return;
      branchingRef.current = true;
      const gen = genRef.current;
      setBranching(true);
      setNote(null);
      setInfo(null);
      try {
        const raw = await post<{ note?: unknown }>(url, body);
        if (gen !== genRef.current) return;
        const said = raw && typeof raw.note === "string" ? raw.note.slice(0, 1000) : "";
        if (said) setInfo(said);
      } catch (e) {
        if (gen !== genRef.current) return;
        setNote(errorWords(e, fallback));
      } finally {
        if (gen === genRef.current) {
          await load({ follow: true }).catch(() => {});
          if (gen === genRef.current) {
            branchingRef.current = false;
            setBranching(false);
          }
        }
      }
    },
    [sessionIdNow, load],
  );
  const undoRewind = useCallback(
    () =>
      filesPress(
        `${SESSIONS}/${encodeURIComponent(sessionIdNow)}/rewind/undo`,
        {},
        "The rewind could not be undone.",
      ),
    [filesPress, sessionIdNow],
  );

  const messageActions = useMemo<MessageActions | null>(
    () =>
      branch && sessionIdNow && sessionSource !== "disk"
        ? {
            facts: branch,
            busy: running || branching,
            onBranch: (at) => void branchFrom(at),
            onRewind: (at) => rewindTo(at),
            onRewindAsk: (at) => void askRewind(at),
          }
        : null,
    [branch, sessionIdNow, sessionSource, running, branching, branchFrom, rewindTo, askRewind],
  );

  // 22-a (R1.9): Iron Jarvis's check of a reply — the first-time card's
  // answer (it posts the exact command the card showed), Stop while the
  // check runs, and Rewind to before the message when its tests still fail
  // (the rewind preview, as the message's own menu opens it).
  const proofActions = useMemo<ProofActions | null>(
    () =>
      sessionIdNow && sessionSource !== "disk"
        ? {
            onAnswer: async (command, run, turn) => {
              try {
                await post(checkAnswerPath(sessionIdNow), { command, run, turn });
                void load({ follow: true });
                return null;
              } catch (e) {
                return errorWords(e, "Iron Jarvis could not keep that answer.");
              }
            },
            onStop: () => {
              void post(`${SESSIONS}/${encodeURIComponent(sessionIdNow)}/interrupt`).then(
                () => void load({ follow: true }),
                (e) => setNote(errorWords(e, "Stop did not reach Iron Jarvis's check.")),
              );
            },
            ...(messageActions?.onRewindAsk && branch ? { onRewindAsk: messageActions.onRewindAsk, rewindAt: branch.filesAt } : {}),
          }
        : null,
    [sessionIdNow, sessionSource, load, messageActions, branch],
  );

  // 22-c (R4.10): the pull request's failed-checks line — Fix it sends the
  // failure as the user's own ordinary message; the ask-once card keeps the
  // answer as a setting (with its Undo, like every Settings change).
  const ciUnset = session?.ciUnset === true;
  const ciActions = useMemo<CiActions | null>(
    () =>
      sessionIdNow && sessionSource !== "disk"
        ? {
            onFixIt: (text) => void sendRef.current?.(text, [], undefined, sessionIdNow),
            onAnswer: async (yes) => {
              try {
                await put("/settings/values", { values: { ci_autofix_build_code: yes } });
                void load({ follow: true });
                return null;
              } catch (e) {
                return errorWords(e, "Iron Jarvis could not keep that answer.");
              }
            },
            unset: ciUnset,
            running,
          }
        : null,
    [sessionIdNow, sessionSource, load, ciUnset, running],
  );

  const retryFailed = useCallback(() => {
    if (runningRef.current) return;
    for (let i = conv.items.length - 1; i >= 0; i--) {
      const it = conv.items[i];
      if (it.kind === "user") {
        if (it.carry) void continueCutRef.current?.();
        // (The same message again: its words, its files and its comments.)
        else void sendRef.current?.(it.text, it.files, takesCommentsRef.current ? it.comments : undefined);
        return;
      }
    }
  }, [conv.items]);

  /** v1.427.3: `account` + `force` = the user's "Try X anyway" (an account
   *  Iron-Proxy has parked for a limit); none = the daemon picks. */
  const moveAccount = useCallback(async (account = "", force = false) => {
    if (!session || continuingRef.current) return;
    continuingRef.current = true;
    const gen = genRef.current;
    setContinuing(true);
    setNote(null);
    setInfo(null);
    try {
      const raw = await post<unknown>(
        `${SESSIONS}/${encodeURIComponent(session.id)}/continue-on`,
        account ? { account, force } : {},
      );
      if (gen !== genRef.current) return;
      setTryChoices([]);
      const next = decodeCodeSession(raw);
      if (next) {
        setSession(next);
        onChanged(next);
      }
      const o = (raw && typeof raw === "object" ? raw : {}) as { account_name?: unknown; note?: unknown };
      const name = typeof o.account_name === "string" && o.account_name ? o.account_name : next ? accountWords(next, tools) : "";
      const extraWords = typeof o.note === "string" && o.note.trim() ? ` ${o.note.trim()}` : "";
      setInfo(`${name ? `Now on ${name}.` : "Moved to another account."}${extraWords} Send your message again to carry on.`);
    } catch (e) {
      if (gen !== genRef.current) return;
      setNote(errorWords(e, "The session could not move to another account."));
      // Kept when a "Try X anyway" itself was refused: the others stay offered.
      if (!account) setTryChoices(decodeTryChoices(e instanceof ApiError ? e.body : null));
    } finally {
      if (gen === genRef.current) {
        continuingRef.current = false;
        setContinuing(false);
      }
    }
  }, [session, onChanged, tools]);
  const continueOn = useCallback(() => moveAccount(), [moveAccount]);
  const tryAccount = useCallback((id: string) => moveAccount(id, true), [moveAccount]);

  /** v1.545.0: take an open switch question back (nothing was changed). An
   *  answer still on its way is for a question that is gone. */
  const cancelSwitch = useCallback(() => {
    const ask = switchAskRef.current;
    // (The second press is out: its answer decides, not this.)
    if (!ask || ask.busy) return;
    switchSeqRef.current += 1;
    setSwitchAsk(null);
  }, [setSwitchAsk]);

  /** v1.545.0: an answer that says the session SWITCHED. Its own row is the
   *  session now; the old tool's facts are dropped; the line the switch wrote
   *  is in the conversation at once (the answer carries the very event); the
   *  summary waits for the next message; and the view is read again. Reads
   *  already out are older than the switch: they decide nothing (the send's
   *  own sequence). False when the row could not be read (the session is read
   *  again all the same, so the screen shows how it stands). */
  const adoptSwitch = useCallback(
    (answer: SwitchAnswer | null, sid: string): boolean => {
      const next = answer?.session ?? null;
      const ok = !!answer && !!next && next.id === sid;
      sendSeqRef.current += 1;
      if (answer && next && ok) {
        forgetOldTool();
        setSession(next);
        onChanged(next);
        setSwitchedTools(true);
        // (The read that follows replaces what is drawn with the record,
        // which holds this same event: it is never there twice.)
        const line = answer.notice;
        if (line) setEvents((prev) => [...prev, line]);
        setHandoffPending(pendingFromPlan(answer.plan));
      }
      void load({ follow: false });
      return ok;
    },
    [forgetOldTool, onChanged, load],
  );

  /** v1.545.0: read the daemon's plan for a choice (`confirm: false`: it
   *  changes nothing) and show it under the picker's lists. `known`: the
   *  preference already worked out for this tool (null = work it out).
   *  `changed`: the sentence of a second press refused because the plan no
   *  longer held, kept above the plan read again. A refusal is an ordinary
   *  answer here (the mode must change first, the tool is signed out): it is
   *  said in the daemon's own words in the SAME place, and the lists stay
   *  open for another pick. */
  const readSwitchPlan = useCallback(
    async (sid: string, choice: SwitchChoice, known: SwitchPreference | null, changed: string) => {
      const gen = genRef.current;
      const seq = (switchSeqRef.current += 1);
      let prefer = known;
      // (A plan read for another model or effort is not this choice's plan.)
      setSwitchAsk({ sid, choice, prefer, plan: null, busy: false, refused: "", changed });
      try {
        if (!prefer) {
          // The start composer's own rule: the folder's defaults for this
          // tool, else its last pick on this PC. (Never throws; kept once read.)
          const defaults = await readFolderDefaults(sessionFolder);
          if (gen !== genRef.current || seq !== switchSeqRef.current) return;
          const asked = toolsRef.current.find((t) => t.id === choice.tool) ?? null;
          prefer = switchPreference(asked, defaults.tool, lastPick(asked));
          setSwitchAsk({ sid, choice, prefer, plan: null, busy: false, refused: "", changed });
        }
        const answer = decodeSwitchAnswer(await switchTool(sid, choice, false, prefer));
        if (gen !== genRef.current) return;
        if (answer?.switched) {
          // An answer that says it SWITCHED (to a press that only asked): it
          // is never said as "nothing was changed". The session is read again
          // and shows how it stands.
          setSwitchAsk(null);
          pickerControl.current?.close();
          if (!adoptSwitch(answer, sid)) setNote(SWITCH_ANSWER_UNREAD);
          return;
        }
        if (seq !== switchSeqRef.current) return;
        if (!answer || !answer.plan || answer.plan.tool !== choice.tool) {
          throw new Error(SWITCH_PLAN_UNREAD);
        }
        setSwitchAsk({ sid, choice, prefer, plan: answer.plan, busy: false, refused: "", changed });
      } catch (e) {
        if (gen !== genRef.current || seq !== switchSeqRef.current) return;
        setSwitchAsk({ sid, choice, prefer, plan: null, busy: false, refused: errorWords(e, SWITCH_FAILED), changed: "" });
      }
    },
    [sessionFolder, setSwitchAsk, adoptSwitch],
  );

  /** v1.545.0: the FIRST press — ask what switching this session to another
   *  coding tool would do. */
  const askSwitch = useCallback(
    async (choice: SwitchChoice) => {
      const sid = sessionIdNow;
      const prev = switchAskRef.current;
      if (!sid || prev?.busy) return;
      // (The same choice again asks nothing — unless it was refused: what
      // refused it may be gone, so pressing the tool again asks again.)
      if (prev && !prev.refused && sameSwitchChoice(prev.choice, choice)) return;
      setNote(null);
      // What the user would start this tool with here: worked out once for a
      // tool, then the same values with every press about it.
      await readSwitchPlan(sid, choice, prev && prev.choice.tool === choice.tool ? prev.prefer : null, "");
    },
    [sessionIdNow, readSwitchPlan],
  );

  /** v1.545.0: the SECOND press — the same tool, model and effort, with
   *  `confirm: true`. On success the session IS the new tool's (the answer's
   *  own row), the view is read again, and the conversation's own new line
   *  is all that is said. A REFUSAL (a 4xx the daemon wrote) changes nothing:
   *  the panel closes and its sentence is said where this view says every
   *  refused press. Anything else that ends the press — no answer, a dropped
   *  connection, a problem inside Iron Jarvis — says nothing about whether
   *  the switch went through (it stops a process first, so it can finish
   *  after the answer is lost): nothing is claimed, the session is read
   *  again, and the screen follows what the daemon holds. An answer that
   *  comes back after this pane moved on is dropped.
   *  The press carries the shown plan's token (`expect`): when the switch
   *  would now do something else the daemon refuses (`code: "changed"`) and
   *  the plan is read again BY ITSELF, with that sentence above the new
   *  lines; switching then takes a fresh press, with the new token. */
  const confirmSwitch = useCallback(async () => {
    const ask = switchAskRef.current;
    if (!ask || !ask.plan || ask.busy) return;
    const gen = genRef.current;
    switchSeqRef.current += 1;
    setSwitchAsk({ ...ask, busy: true });
    setNote(null);
    setInfo(null);
    let failed: string | null = null;
    try {
      const answer = decodeSwitchAnswer(
        await switchTool(ask.sid, ask.choice, true, ask.prefer ?? {}, ask.plan.token),
      );
      if (gen !== genRef.current) return;
      // (The decoder gives a row only for an answer that says it switched.
      // Not a row this screen can read: the session is read again, so what is
      // shown is how it stands.)
      if (!adoptSwitch(answer, ask.sid)) failed = SWITCH_ANSWER_UNREAD;
    } catch (e) {
      if (gen !== genRef.current) return;
      if (isSwitchRefusal(e)) {
        // (Only while the confirmation is still on screen to show the new
        // lines; a panel closed meanwhile gets the sentence as any refusal.)
        if (isChangedRefusal(e) && pickerControl.current?.isOpen()) {
          void readSwitchPlan(ask.sid, ask.choice, ask.prefer, errorWords(e, SWITCH_CHANGED));
          return;
        }
        failed = errorWords(e, SWITCH_FAILED);
      } else {
        // No answer the daemon wrote: the switch may have gone through.
        failed = SWITCH_ANSWER_LOST;
        adoptSwitch(null, ask.sid);
      }
    }
    setSwitchAsk(null);
    pickerControl.current?.close();
    if (failed) setNote(failed);
  }, [setSwitchAsk, adoptSwitch, readSwitchPlan]);

  /** v1.545.0: the limit card's "Continue on another tool" — the session's
   *  picker opens on its tool list. Nothing is switched by this press. */
  const openToolList = useCallback(() => pickerControl.current?.openTools(), []);

  /** v1.422.0 (B3): Continue on a reply a restart cut off — the same hidden
   *  carry-on the app sends by itself, started by this press; the running
   *  turn is then followed as on any read. */
  const continueCut = useCallback(async () => {
    if (!session || continuingCutRef.current || continuingCut) return;
    continuingCutRef.current = true;
    const gen = genRef.current;
    const sid = session.id;
    setContinuingCut(true);
    setNote(null);
    setInfo(null);
    try {
      await post<unknown>(`${SESSIONS}/${encodeURIComponent(sid)}/continue`, {});
      if (!sessionMountedRef.current || gen !== genRef.current || sessionIdRef.current !== sid) return;
      setCarryFacts((c) => ({ ...c, cut: null }));
      await load({ follow: true });
    } catch (e) {
      if (sessionMountedRef.current && gen === genRef.current && sessionIdRef.current === sid) {
        setNote(errorWords(e, "The reply could not be carried on."));
      }
    } finally {
      if (gen === genRef.current && sessionIdRef.current === sid) {
        continuingCutRef.current = false;
        if (sessionMountedRef.current) setContinuingCut(false);
      }
    }
  }, [session, continuingCut, load]);
  continueCutRef.current = continueCut;

  /** v1.422.0 (B5): Cancel on a limit card that waits by itself — nothing
   *  carries on by itself after it; the card and its press stay. */
  const cancelWait = useCallback(async () => {
    if (!session || cancelWaitRef.current) return;
    cancelWaitRef.current = true;
    const gen = genRef.current;
    const sid = session.id;
    setNote(null);
    try {
      await post<unknown>(`${SESSIONS}/${encodeURIComponent(sid)}/wait/cancel`, {});
      if (!sessionMountedRef.current || gen !== genRef.current || sessionIdRef.current !== sid) return;
      setCarryFacts((c) => ({ ...c, wait: null }));
    } catch (e) {
      if (!sessionMountedRef.current || gen !== genRef.current || sessionIdRef.current !== sid) return;
      setNote(errorWords(e, "The wait could not be cancelled."));
      void load({ follow: false });
    } finally {
      if (gen === genRef.current && sessionIdRef.current === sid) {
        cancelWaitRef.current = false;
      }
    }
  }, [session, load]);

  const openInTerminal = useCallback(async () => {
    if (!session || openTerminalRef.current) return;
    openTerminalRef.current = true;
    const gen = genRef.current;
    const sid = session.id;
    setMoreOpen(false);
    setNote(null);
    try {
      const size = measureOpenTerminalSize();
      const path = `${SESSIONS}/${encodeURIComponent(sid)}/open-terminal`;
      const res = await (size
        ? post<{ terminal_id?: string; pane?: TerminalInfo }>(path, size)
        : post<{ terminal_id?: string; pane?: TerminalInfo }>(path));
      if (!sessionMountedRef.current || gen !== genRef.current || sessionIdRef.current !== sid) return;
      const id = typeof res?.terminal_id === "string" ? res.terminal_id : "";
      if (id) {
        if (res?.pane && typeof res.pane === "object" && res.pane.id === id) onOpenedTerminal(id, res.pane);
        else onOpenedTerminal(id);
      } else setNote("The terminal did not open.");
    } catch (e) {
      if (sessionMountedRef.current && gen === genRef.current && sessionIdRef.current === sid) {
        setNote(errorWords(e, "The terminal did not open."));
      }
    } finally {
      if (gen === genRef.current && sessionIdRef.current === sid) {
        openTerminalRef.current = false;
      }
    }
  }, [session, onOpenedTerminal]);

  const archive = useCallback(async () => {
    if (!session || archivingRef.current) return;
    archivingRef.current = true;
    const gen = genRef.current;
    const sid = session.id;
    setMoreOpen(false);
    try {
      const raw = await post<unknown>(`${SESSIONS}/${encodeURIComponent(sid)}/archive`);
      if (!sessionMountedRef.current || gen !== genRef.current || sessionIdRef.current !== sid) return;
      onArchived(sid, archiveSummaryError(raw));
    } catch (e) {
      if (sessionMountedRef.current && gen === genRef.current && sessionIdRef.current === sid) {
        setNote(errorWords(e, ARCHIVE_FAILED));
      }
    } finally {
      if (gen === genRef.current && sessionIdRef.current === sid) {
        archivingRef.current = false;
      }
    }
  }, [session, onArchived]);

  // v1.545.0: the session's tool list is offered only when the daemon says
  // this session can switch (`switches_tool`) and while no reply runs.
  const canSwitch = switchesTool && !running && !!session && session.id === sessionId;
  const canSwitchRef = useRef(canSwitch);
  canSwitchRef.current = canSwitch;
  // A reply started (or the session can no longer switch) under an open
  // question: the question goes.
  useEffect(() => {
    if (!canSwitch) cancelSwitch();
  }, [canSwitch, cancelSwitch]);
  /** The session's picker. Its own tool's model and effort are saved as
   *  always (a PATCH). ANOTHER tool, or a model or effort picked under it, is
   *  never saved: it is the first press of a switch (`askSwitch`). */
  const onPick = useCallback(
    (field: PickerField, next: string) => {
      if (field === "tool") {
        if (!canSwitchRef.current) return;
        if (next === sessionToolRef.current) cancelSwitch();
        else if (switchAskRef.current?.choice.tool !== next || switchAskRef.current.refused) {
          void askSwitch({ tool: next });
        }
        return;
      }
      const ask = switchAskRef.current;
      if (ask) {
        // A model or effort of the tool being asked about (a new model takes
        // the effort picked for the old one with it).
        if (field === "model") void askSwitch({ tool: ask.choice.tool, model: next });
        else void askSwitch({ ...ask.choice, effort: next });
        return;
      }
      if (field === "model") void change({ model: next });
      else void change({ effort: next });
    },
    [askSwitch, cancelSwitch, change],
  );

  // The last question answered: the caret goes back to the message box (the
  // card held it, and it is gone).
  const askingNow = conv.asks.length > 0;
  const wasAsking = useRef(false);
  useEffect(() => {
    if (wasAsking.current && !askingNow) {
      const ae = document.activeElement;
      if (!ae || ae === document.body || ae === document.documentElement) composerRef.current?.focus();
    }
    wasAsking.current = askingNow;
  }, [askingNow]);

  // Global Esc interrupt: stops a running reply even when focus left the
  // composer (never fires while an approval card, modal, dialog, menu, or
  // another typing field is open, or while hidden/inert).
  useEffect(() => {
    if (!running || askingNow || !active) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.key !== "Escape" || e.repeat || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
      if (scrollRef.current?.closest("[inert]")) return;
      if (
        moreOpen ||
        piConfigOpen ||
        teamModalOpen ||
        swarmExpanded ||
        rewindAsk !== null ||
        councilAsk !== null ||
        sendTo !== null ||
        composerRef.current?.isMenuOpen()
      ) {
        return;
      }
      if (document.querySelector('[aria-modal="true"], [role="menu"], [role="listbox"], [role="dialog"]')) return;
      const target = e.target instanceof Element ? e.target : null;
      const box = composerRef.current?.getBoxEl();
      if (target && target !== box && target.closest(TAKES_TYPING)) return;
      e.preventDefault();
      stop();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [running, askingNow, active, moreOpen, piConfigOpen, teamModalOpen, swarmExpanded, rewindAsk, councilAsk, sendTo, stop]);

  // v1.414.0: while this session is on screen and its window has focus, the
  // bell knows the user is LOOKING at it (lib/buildWatching — the same note
  // Chat › Code writes): a long reply that ends here says nothing, they
  // watched it end. When parked hidden behind Terminal view (`!active`), stop
  // reporting looking so the bell still announces completions.
  const lookSession = useCallback(() => {
    if (active && document.visibilityState === "visible" && document.hasFocus()) noteLooking(sessionId);
    else stopLooking(sessionId);
  }, [sessionId, active]);
  useVisibleInterval(lookSession, LOOKING_BEAT_MS, active);
  useEffect(() => {
    lookSession();
    window.addEventListener("focus", lookSession);
    window.addEventListener("blur", lookSession);
    document.addEventListener("visibilitychange", lookSession);
    return () => {
      window.removeEventListener("focus", lookSession);
      window.removeEventListener("blur", lookSession);
      document.removeEventListener("visibilitychange", lookSession);
      stopLooking(sessionId);
    };
  }, [sessionId, lookSession]);

  // Stabilized props for memoized CodeComposer / ModelPicker / ModeChip / ReplyGit
  // (declared above early returns to satisfy Rules of Hooks and prevent 60Hz
  // listener/re-render churn during token streaming).
  const sessionToolId = session?.tool ?? "";
  const sessionModelId = session?.model ?? "";
  const sessionEffortId = session?.effort ?? "";
  const ownTools = useMemo(
    () =>
      tool
        ? [tool]
        : sessionToolId
          ? decodeCodingTools({ harnesses: [{ id: sessionToolId, label: toolName, installed: true, signed_in: true, models: [] }] })
          : [],
    [tool, sessionToolId, toolName],
  );
  const pickerTools = useMemo(
    () => (!canSwitch ? ownTools : tool ? tools : [...ownTools, ...tools]),
    [canSwitch, ownTools, tool, tools],
  );
  const pickerValue = useMemo(
    () => ({ tool: sessionToolId, model: sessionModelId, effort: sessionEffortId }),
    [sessionToolId, sessionModelId, sessionEffortId],
  );
  const modelLive = useMemo(
    () => modelWhileRunning(sessionToolId, toolName, running),
    [sessionToolId, toolName, running],
  );
  const effortLive = useMemo(
    () => effortWhileRunning(sessionToolId, toolName, running, tool?.effortLive === true),
    [sessionToolId, toolName, running, tool?.effortLive],
  );
  const askedTool = useMemo(
    () => (switchAsk ? (tools.find((t) => t.id === switchAsk.choice.tool) ?? null) : null),
    [switchAsk, tools],
  );
  const switchDraft = useMemo(
    () =>
      switchAsk
        ? {
            tool: switchAsk.choice.tool,
            model: switchAsk.choice.model ?? switchAsk.plan?.model ?? "",
            effort: switchAsk.choice.effort ?? switchAsk.plan?.effort ?? "",
          }
        : null,
    [switchAsk],
  );
  const switchFooter = useMemo(
    () =>
      switchAsk ? (
        <SwitchConfirm
          key={switchAsk.choice.tool}
          label={switchAsk.plan?.label || toolLabel(switchAsk.choice.tool, askedTool ? [askedTool] : null)}
          plan={switchAsk.plan}
          refused={switchAsk.refused}
          changed={switchAsk.changed}
          busy={switchAsk.busy}
          onConfirm={() => void confirmSwitch()}
          onCancel={() => {
            cancelSwitch();
            pickerControl.current?.close();
          }}
          onLeave={() => pickerControl.current?.focusList()}
        />
      ) : undefined,
    [switchAsk, askedTool, confirmSwitch, cancelSwitch],
  );
  const onModeChange = useCallback(
    (mode: string, confirm: boolean) => void change(confirm ? { mode, confirm: true } : { mode }),
    [change],
  );
  const onCycleMode = useCallback((mode: string) => void change({ mode }), [change]);
  const onReplyGitChanged = useCallback(() => void load({ follow: false }), [load]);

  if (loadError && !session) {
    return (
      <div className="grid h-full place-items-center px-4">
        <p role="alert" data-testid="code-load-error" className="text-[13px] text-tone-danger">
          {loadError}
        </p>
      </div>
    );
  }
  if (!session) {
    return (
      <div className="grid h-full place-items-center text-zinc-600">
        <Loader2 size={18} className="animate-spin" aria-label="Opening the session" />
      </div>
    );
  }

  const asking = conv.asks.length > 0;
  const accountName = accountWords(session, tools);
  const recordFolder = session.noFolder ? null : session.checkout || session.git?.checkout || session.folder;
  // 22-b (R3.4): Commit and Open a pull request under the newest SETTLED
  // reply: not while it runs, a card waits, Iron Jarvis checks it, or the
  // check's first-time card asks (one main action at a time). Read once per
  // settled reply (its newest row's key).
  let newestProof: (typeof conv.items)[number] | null = null;
  for (const it of conv.items) if (it.kind === "proof") newestProof = it;
  const checkAsks =
    !!newestProof && newestProof.kind === "proof" && proofShape(newestProof.proof, true, session.checking === true) === "card";
  // (A message whose reply has not begun yet is not a settled reply.)
  const lastItem = conv.items.length ? conv.items[conv.items.length - 1] : null;
  const gitKey =
    !running && !asking && session.checking !== true && !checkAsks && session.folder && lastItem && lastItem.kind !== "user"
      ? lastItem.key
      : "";
  return (
    <SessionEditorProvider folder={session.folder}>
      {/* v1.414.0: the conversation and, to its right, the panes (Changes,
          Usage, Files, Session) — side by side from xl, the panes BELOW it
          under xl (the row scrolls; the conversation keeps the stage's whole
          height, so its box works at 390 px). Chat › Code's own rule. */}
      <div
        data-testid="code-session-row"
        className="flex h-full min-h-0 flex-col gap-3 overflow-y-auto xl:flex-row xl:gap-0 xl:overflow-hidden"
      >
      <div
        data-testid="code-session"
        data-session={session.id}
        className="flex h-full min-h-0 flex-none flex-col xl:min-w-0 xl:flex-1"
      >
        <div className="flex shrink-0 items-center gap-2 border-b border-white/[0.06] px-4 py-2">
          <div className="min-w-0 flex-1">
            <p className="truncate text-[14px] text-zinc-100" data-testid="code-session-title">
              {sessionTitle(session, tools)}
            </p>
            <p className="truncate text-[12px] text-zinc-500" title={session.folder}>
              {sessionRowLine(session, tools)} · {sessionFolderWords(session)}
            </p>
          </div>
          {teamRun?.status === "running" ? (
            <button
              type="button"
              data-testid="code-session-team-pill"
              onClick={() => setTeamModalOpen(true)}
              title={`Multi-tool team is ${teamStageLabel(teamRun.stage).toLowerCase()} (Round ${teamRun.round} of ${teamRun.maxRounds}).`}
              className="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full border border-accent/30 bg-accent/[0.1] px-2.5 text-[12px] font-medium text-accent-soft transition-colors hover:bg-accent/[0.16] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
            >
              <Loader2 size={11} className="animate-spin" aria-hidden />
              <span>Team: {teamStageLabel(teamRun.stage)}</span>
            </button>
          ) : null}
          {hasSwarm ? (
            <button
              type="button"
              data-testid="code-session-swarm-pill"
              onClick={openSwarmTab}
              title="Open Swarm view"
              className="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full border border-accent/25 bg-accent/[0.08] px-2.5 text-[12px] font-medium text-accent-soft transition-colors hover:bg-accent/[0.15] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
            >
              <Hexagon size={12} aria-hidden />
              <span>Swarm</span>
            </button>
          ) : null}
          {/* v1.414.0: Iron Jarvis's own tools for this session (all off
              until ticked) — the same two boxes a Build terminal has. */}
          {/* v1.441.0 (review A5): never for a tool that takes none. */}
          {session.jarvisToolsTaken === false ? null : (
            <JarvisToolsChip
              session={session}
              toolName={toolName}
              onChanged={adoptSession}
              onInfo={setInfo}
            />
          )}
          <div ref={moreBoxRef} className="relative">
            <button
              ref={moreBtnRef}
              type="button"
              aria-label="More for this session"
              aria-haspopup="menu"
              aria-expanded={moreOpen}
              data-testid="code-session-more"
              onClick={() => setMoreOpen((v) => !v)}
              className="grid h-7 w-7 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
            >
              <MoreHorizontal size={15} />
            </button>
            {moreOpen ? (
              <div role="menu" className="absolute right-0 top-full z-20 mt-1 w-52 rounded-xl bg-ink-800 p-1 shadow-card">
                <button
                  type="button"
                  role="menuitem"
                  data-testid="code-open-terminal"
                  disabled={running}
                  title={running ? "Wait for the reply to finish, or press Stop first." : undefined}
                  onClick={() => void openInTerminal()}
                  className="flex w-full items-center rounded-lg px-2.5 py-1.5 text-left text-[13px] text-zinc-300 hover:bg-white/[0.06] disabled:opacity-50"
                >
                  {OPEN_IN_TERMINAL}
                </button>
                <button
                  type="button"
                  role="menuitem"
                  data-testid="code-continue-jarvis"
                  disabled={running}
                  title="Start a Chat › Code session with Jarvis in this folder"
                  onClick={() => {
                    setMoreOpen(false);
                    void (async () => {
                      try {
                        const handoffDir = session.git?.removed
                          ? session.checkout || session.git.checkout || ""
                          : session.folder || "";
                        const made = await createSession(handoffDir, {
                          ...(session.title ? { title: session.title } : {}),
                        });
                        if (made) window.location.assign(buildSessionHref(made.id));
                        else setNote("Could not open a coding session with Jarvis.");
                      } catch (e) {
                        setNote(errorWords(e, "Could not open a coding session with Jarvis."));
                      }
                    })();
                  }}
                  className="flex w-full items-center rounded-lg px-2.5 py-1.5 text-left text-[13px] text-zinc-300 hover:bg-white/[0.06] disabled:opacity-50"
                >
                  Continue with Jarvis
                </button>
                {/* 24-a (R3.6): the Board's Coding view, through this menu
                    (never a new header button). */}
                <Link
                  href={CODING_BOARD_HREF}
                  role="menuitem"
                  data-testid="code-open-board"
                  title={OPEN_BOARD_TITLE}
                  onClick={() => setMoreOpen(false)}
                  className="flex w-full items-center rounded-lg px-2.5 py-1.5 text-left text-[13px] text-zinc-300 hover:bg-white/[0.06]"
                >
                  {OPEN_BOARD_LABEL}
                </Link>
                {/* Next leaps 23-c: the council, asked from this session —
                    the same start card and result card as Chat › Code's,
                    drawn in this conversation. Not while a reply runs (every
                    attempt starts from the folder as it is). */}
                <button
                  type="button"
                  role="menuitem"
                  data-testid="code-ask-council"
                  disabled={running || isArchived(session)}
                  title={running ? ASK_THE_COUNCIL_RUNNING : undefined}
                  onClick={() => {
                    setMoreOpen(false);
                    setCouncilAsk(session.id);
                  }}
                  className="flex w-full items-center rounded-lg px-2.5 py-1.5 text-left text-[13px] text-zinc-300 hover:bg-white/[0.06] disabled:opacity-50"
                >
                  {ASK_THE_COUNCIL}
                </button>
                {/* Next leaps 41-d: one row per paired computer whose own
                    card lets this one hand it work. Not while a reply runs
                    (the work would go half-done). */}
                {handOverPeers.map((name) => (
                  <button
                    key={`send-to-${name}`}
                    type="button"
                    role="menuitem"
                    data-testid={`code-send-to-${name}`}
                    title={codeHint(name)}
                    disabled={running}
                    onClick={() => {
                      setMoreOpen(false);
                      setSentWords(null);
                      setSendTo({ peer: name, sessionId: session.id });
                    }}
                    className="flex w-full items-center rounded-lg px-2.5 py-1.5 text-left text-[13px] text-zinc-300 hover:bg-white/[0.06] disabled:opacity-50"
                  >
                    {sendToLabel(name)}
                  </button>
                ))}
                <MultiToolTeamMenuItem
                  disabled={isArchived(session) && teamRun?.status !== "running"}
                  activeStage={teamRun?.status === "running" ? teamStageLabel(teamRun.stage) : null}
                  onOpenTeam={() => {
                    setMoreOpen(false);
                    setTeamModalOpen(true);
                  }}
                />
                {session.tool === "pi" ? (
                  <ConfigurePiMenuItem
                    onOpen={() => {
                      setMoreOpen(false);
                      setPiConfigOpen(true);
                    }}
                  />
                ) : null}
                <CliUpdatesMenuItem
                  onOpenCliUpdates={
                    onOpenCliUpdates
                      ? () => {
                          setMoreOpen(false);
                          onOpenCliUpdates();
                        }
                      : undefined
                  }
                />
                <PrewarmMenuToggle enabled={prewarmOnOpen} onToggle={togglePrewarm} />
                <button
                  type="button"
                  role="menuitem"
                  data-testid="code-archive"
                  disabled={running || isArchived(session)}
                  title={running ? ARCHIVE_RUNNING_TITLE : ARCHIVE_ROW_TITLE}
                  onClick={() => void archive()}
                  className="flex w-full items-center rounded-lg px-2.5 py-1.5 text-left text-[13px] text-zinc-300 hover:bg-white/[0.06] disabled:opacity-50"
                >
                  {ARCHIVE_ROW}
                </button>
              </div>
            ) : null}
          </div>
        </div>

        {councilAsk === session.id ? (
          // Next leaps 23-c: the task, the seats, then the start card.
          <div className={`px-4 pt-2 ${HARNESS_COLUMN}`}>
            <CodeCouncilAsk
              sessionId={session.id}
              onClose={() => setCouncilAsk(null)}
              onStarted={(c) => {
                setCouncilAsk(null);
                // Its line is in the session's log too (read back with it).
                const line: CodeEvent = { type: "council", at: new Date().toISOString(), ...c };
                setEvents((prev) => [...prev, line]);
              }}
            />
          </div>
        ) : null}
        {sendTo && sendTo.sessionId === session.id ? (
          // Next leaps 41-d: what goes, then Send (41-c's card).
          <div className={`px-4 pt-2 ${HARNESS_COLUMN}`}>
            <SendToComputer
              kind="code"
              inline
              peer={sendTo.peer}
              threadId={sendTo.sessionId}
              onClose={() => setSendTo(null)}
              onSent={(words) => setSentWords({ sessionId: sendTo.sessionId, words })}
            />
          </div>
        ) : null}
        {sentWords && sentWords.sessionId === session.id && sentWords.words ? (
          <p data-testid="code-sent-to" role="status" className={`px-4 pt-2 text-[12px] text-zinc-400 ${HARNESS_COLUMN}`}>
            {sentWords.words}
          </p>
        ) : null}
        <div
          ref={scrollRef}
          onScroll={onScroll}
          onWheel={(e) => {
            if (e.deltaY < 0) detachFollow();
          }}
          onTouchStart={(e) => {
            touchStartYRef.current = e.touches[0]?.clientY ?? null;
          }}
          onTouchMove={(e) => {
            const y = e.touches[0]?.clientY;
            if (y !== undefined && touchStartYRef.current !== null && y > touchStartYRef.current + 4) {
              detachFollow();
            }
          }}
          onPointerDown={(e) => {
            if (e.target === scrollRef.current) detachFollow();
          }}
          data-testid="code-transcript"
          // v1.420.2: `relative` — the transcript positions (and so clips)
          // what it holds; see HarnessSession's transcript, the same bug.
          className="relative min-h-0 flex-1 overflow-y-auto px-4 py-4"
        >
          <TranscriptRepin scrollRef={scrollRef} bottomRef={sentinelRef} following={isFollowing} />
          <div className={HARNESS_COLUMN}>
            {/* v1.453.0: the summary written when it was archived (open from
                "Archived sessions"); folded once it is brought back. */}
            <ArchiveSummaryCard
              sessionId={session.id}
              facts={summaryFacts}
              archived={isArchived(session)}
              onBringBack={
                onUnarchive
                  ? () => {
                      void (async () => {
                        await onUnarchive(session.id);
                        void load({ follow: false });
                      })();
                    }
                  : undefined
              }
            />
            {/* v1.418.0 (C4.6): what is older than this read, said — and one
                press loads the page before it. */}
            {drawFrom > 0 ? (
              <div data-testid="code-folded" className="mb-3 flex items-center justify-center gap-2 text-[12px] text-zinc-500">
                <span data-testid="code-folded-count">{hiddenWords(foldedMessages)}</span>
                <button
                  type="button"
                  data-testid="code-show-earlier"
                  onClick={showEarlier}
                  className="rounded-lg px-2 py-0.5 text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100"
                >
                  {SHOW_EARLIER}
                </button>
              </div>
            ) : older.earlier > 0 ? (
              <div data-testid="code-earlier" className="mb-3 flex items-center justify-center gap-2 text-[12px] text-zinc-500">
                <span data-testid="code-earlier-count">{earlierStepsWords(older.earlier)}</span>
                {older.cursor ? (
                  <button
                    type="button"
                    data-testid="code-load-earlier"
                    disabled={loadingEarlier}
                    onClick={() => void loadEarlier()}
                    className="rounded-lg px-2 py-0.5 text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 disabled:opacity-50"
                  >
                    {loadingEarlier ? "Loading…" : LOAD_EARLIER}
                  </button>
                ) : null}
              </div>
            ) : null}
            {dropped > 0 ? (
              <p data-testid="code-dropped" className="mb-3 text-center text-[11px] text-zinc-600">
                {droppedWords(dropped)}
              </p>
            ) : null}
            {conv.items.length === 0 && session.source !== "disk" ? (
              <ProfileShareOffer tool={session.tool} toolName={toolName} />
            ) : null}
            {conv.items.length === 0 ? (
              <p data-testid="code-empty" className="py-10 text-center text-[13px] text-zinc-500">
                {session.source === "disk"
                  ? `This conversation was saved by ${toolName}. Send a message to carry it on here.`
                  : session.noFolder && !session.folder
                    ? `Ask ${toolName} to do something. Its files go in a folder of its own, made with your first message.`
                    : `Ask ${toolName} to do something in ${session.folder || "this folder"}.`}
              </p>
            ) : (
              <CodeConversation
                items={conv.items}
                from={drawFrom}
                folder={session.folder}
                tool={session.tool}
                onContinueOn={continueOn}
                continuing={continuing}
                tryChoices={tryChoices}
                onTryAccount={tryAccount}
                onRetry={running ? undefined : retryFailed}
                cut={running ? null : carryFacts.cut}
                onContinueCut={continueCut}
                continuingCut={continuingCut}
                wait={running ? null : carryFacts.wait}
                onCancelWait={cancelWait}
                limitNote={carryFacts.limitNote}
                model={session.model}
                account={session.account ? accountName : ""}
                onExpand={expandStep}
                messageActions={messageActions}
                onAnotherTool={canSwitch ? openToolList : undefined}
                severalTools={switchedTools}
                proofActions={proofActions}
                checkingNow={session.checking === true}
                ciActions={ciActions}
                sessionId={session.id}
                running={running}
                archived={isArchived(session)}
                ownCopy={worksInOwnCopy(session)}
              />
            )}
            {gitKey ? (
              <ReplyGit
                sessionId={session.id}
                readKey={gitKey}
                prUrl={session.git?.prUrl || ""}
                onChanged={onReplyGitChanged}
              />
            ) : null}
            {/* The "working" sign: a reply being written, helpers still at
                work after it (v1.417.0), or the tool's own reply. Its slot is
                always here, so nothing moves when the sign comes or goes; it
                stays in view (sticky) for a reader who scrolled up. */}
            <WorkingSign
              session={session}
              toolName={toolName}
              running={running}
              asking={asking}
              stopping={stopping}
              floating={away}
              compact={jump}
            />
            {/* v1.422.0 (B4): kept open past its idle stop because the tool
                runs a program it started that serves (a dev server) — said,
                with the way to close it now; and what the last stop ENDED. */}
            {!running && session.keepNote ? (
              <div data-testid="code-keeping" className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1">
                <p role="status" className="min-w-0 text-[12px] text-zinc-500">
                  {session.keepNote}
                </p>
                <span data-testid="code-close-tool" className="shrink-0">
                  <ConfirmButton
                    label={closeToolWords(toolName).idle}
                    confirmLabel={closeToolWords(toolName).armed}
                    title={closeToolWords(toolName).title}
                    onConfirm={closeTool}
                  />
                </span>
              </div>
            ) : null}
            {!running && !session.keepNote && session.stoppedNote ? (
              <p role="status" data-testid="code-stopped-programs" className="mt-3 whitespace-pre-line text-[12px] text-zinc-500">
                {session.stoppedNote}
              </p>
            ) : null}
            {lost ? (
              <p role="status" data-testid="code-lost" className="mt-3 text-[12px] text-zinc-500">
                Iron Jarvis isn&apos;t answering right now. The reply keeps going there and shows here again once
                it&apos;s back.
              </p>
            ) : null}
            {/* The bottom: every "show the newest" scroll aims here. */}
            <div ref={sentinelRef} aria-hidden="true" className="h-px scroll-mb-4" />
          </div>
        </div>

        <div
          data-testid="code-dock"
          data-asking={asking ? "true" : undefined}
          className={`relative shrink-0 px-4 pb-4 ${HARNESS_COLUMN} ${asking ? "flex max-h-[75%] min-h-0 flex-col" : ""}`}
        >
          {jump ? (
            <button
              type="button"
              data-testid="code-jump-to-latest"
              onClick={jumpToLatest}
              title="Scroll to the latest step"
              className="absolute bottom-full left-1/2 z-10 mb-2 flex -translate-x-1/2 items-center gap-1.5 whitespace-nowrap rounded-full border border-white/[0.1] bg-ink-850/95 px-3 py-1 text-[12px] text-zinc-300 backdrop-blur transition-colors hover:border-white/[0.16] hover:bg-ink-800 hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
            >
              <ChevronDown size={13} aria-hidden="true" /> Jump to latest
            </button>
          ) : null}
          {note ? (
            <p role="alert" data-testid="code-note" className="mb-2 text-[12px] text-tone-danger">
              {note}
            </p>
          ) : null}
          {info ? (
            <p role="status" data-testid="code-info" className="mb-2 text-[12px] text-zinc-500">
              {info}
            </p>
          ) : null}
          {/* v1.543.0: the newest rewind changed files — one way back, until
              the next message. */}
          {branch?.undoRewind && !running ? (
            <div data-testid="code-undo-rewind-row" className="mb-2 flex flex-wrap items-center gap-x-3 gap-y-1 px-1">
              <p className="min-w-0 text-[12px] text-zinc-500">{UNDO_REWIND_WORDS}</p>
              <span data-testid="code-undo-rewind" className="shrink-0">
                <ConfirmButton
                  label={UNDO_REWIND}
                  confirmLabel={UNDO_REWIND_CONFIRM}
                  title={UNDO_REWIND_TITLE}
                  disabled={branching}
                  onConfirm={undoRewind}
                />
              </span>
            </div>
          ) : null}
          {rewindAsk ? (
            <RewindDialog
              plan={rewindAsk.plan}
              error={rewindAsk.error}
              busy={branching}
              conversation={Boolean(branch?.rewind && branch.at.has(rewindAsk.at))}
              onClose={closeRewindAsk}
              onReadAgain={() => void askRewind(rewindAsk.at)}
              onBoth={(expect) => {
                const at = rewindAsk.at;
                closeRewindAsk();
                void rewindTo(at, expect);
              }}
              onConversation={() => {
                const at = rewindAsk.at;
                closeRewindAsk();
                void rewindTo(at);
              }}
              onFiles={(expect) => {
                const at = rewindAsk.at;
                closeRewindAsk();
                void filesPress(
                  `${SESSIONS}/${encodeURIComponent(sessionIdNow)}/rewind/files`,
                  { to: at, expect },
                  "The files could not be put back.",
                );
              }}
            />
          ) : null}
          {/* v1.512.0 (second review H1): told to stop, still running — the
              daemon's words as sent, and the kept-open line's own Close
              (Stop again closes it too). Only while that reply runs. */}
          {running && stopPending ? (
            <div data-testid="code-stop-pending" className="mb-2 flex flex-wrap items-center gap-x-3 gap-y-1 px-1">
              <p role="status" className="min-w-0 text-[12px] text-zinc-500">
                {stopPending}
              </p>
              <span data-testid="code-stop-pending-close" className="shrink-0">
                <ConfirmButton
                  label={closeToolWords(toolName).idle}
                  confirmLabel={closeToolWords(toolName).armed}
                  title={closeToolWords(toolName).title}
                  onConfirm={closeTool}
                />
              </span>
            </div>
          ) : null}
          {/* v1.474.0 (Hand off): the helpers this session's tool started,
              or, in a helper, the session that started it. */}
          <HelperLines helpers={helpers} handedFrom={handedFrom} onOpen={onOpenSession} />
          {/* v1.431.0: the folder's own Pi extensions, skills or settings —
              Pi skips them here (it asks only in its terminal); nothing
              loads without this press, and it is for this session only. */}
          {piFolder && (piFolder.offer || piFolder.loaded) ? (
            <div data-testid="code-pi-folder" className="mb-2 flex flex-wrap items-center gap-x-3 gap-y-1 px-1">
              <p role="status" className="min-w-0 text-[12px] text-zinc-500" title={piFolder.title || undefined}>
                {piFolder.line}
              </p>
              <button
                type="button"
                data-testid={piFolder.offer ? "code-pi-folder-load" : "code-pi-folder-skip"}
                title={piFolder.title || undefined}
                onClick={() => void change({ load_folder_resources: piFolder.offer })}
                className="shrink-0 rounded-full px-2.5 py-0.5 text-[12px] text-zinc-300 shadow-[0_0_0_0.5px_rgb(var(--white)/0.16)] transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
              >
                {piFolder.offer ? PI_FOLDER_LOAD_LABEL : PI_FOLDER_SKIP_LABEL}
              </button>
            </div>
          ) : null}
          {/* v1.801.0: quiet contextual notice ONLY when this session's coding tool
              updated on disk (zero footprint when cliUpdatedTo is absent/empty). */}
          {session.cliUpdatedTo ? (
            <div
              data-testid="code-cli-updated-banner"
              role="status"
              className="mb-2 flex flex-wrap items-center gap-x-3 gap-y-1 px-1"
            >
              <p className="min-w-0 text-[12px] text-zinc-400">
                {cliUpdatedBannerWords(toolName, session.cliUpdatedFrom, session.cliUpdatedTo)}
              </p>
              <button
                type="button"
                data-testid="code-cli-restart"
                disabled={restartingCli || running}
                title={
                  running
                    ? "Wait for the reply to finish before restarting."
                    : `Restart ${toolName} to use the updated version`
                }
                onClick={() => void restartCli()}
                className="shrink-0 rounded-full px-2.5 py-0.5 text-[12px] text-zinc-200 shadow-[0_0_0_0.5px_rgb(var(--white)/0.16)] transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {restartingCli ? "Restarting…" : "Restart to use"}
              </button>
            </div>
          ) : null}
          {/* v1.545.0: a summary of the conversation waits for the tool this
              session switched to; it rides the next message. (Not while a
              reply runs: the message that carries it may be that reply's.) */}
          <HandoffWaiting pending={running ? null : handoffPending} />
          {asking ? (
            <>
              <CodeAskCard
                asks={conv.asks}
                toolName={toolName}
                dangerousMode={dangerous}
                onAnswer={answer}
                onStop={running ? stop : undefined}
                error={askError}
                takesWords={session.tool === "claude-code"}
              />
              {/* v1.412.0 + v1.802.0: the mode can change while a card waits
                  (the composer, and its chip, are hidden under the card).
                  shrink-0 keeps ModeChip always visible inside the bounded asking dock. */}
              <div data-testid="code-ask-mode-row" className="mt-1 flex shrink-0 items-center gap-1 px-1">
                <ModeChip
                  tool={tool}
                  value={session.mode}
                  active={active}
                  testId="code-ask-mode"
                  onChange={onModeChange}
                />
                {/* Remote, while the card waits: turn it on to answer from your phone. */}
                <RemoteChip testId="code-ask-remote" />
              </div>
            </>
          ) : null}
          <CodeComposer
            ref={setComposerRef}
            sessionId={session.id}
            sessionTool={session.tool}
            sessionFolder={session.folder}
            sessionMode={session.mode}
            sessionModel={session.model}
            sessionEffort={session.effort}
            sessionNoFolder={session.noFolder}
            recordFolder={recordFolder}
            tools={tools}
            tool={tool}
            toolName={toolName}
            pickerTools={pickerTools}
            pickerValue={pickerValue}
            pickerControl={pickerControl}
            canSwitch={canSwitch}
            switchedTools={switchedTools}
            accountName={accountName}
            accountNowTitle={ACCOUNT_NOW_TITLE}
            active={active}
            asking={asking}
            running={running}
            stopping={stopping}
            steering={steering}
            keepsLast={keepsLast}
            takesComments={takesComments}
            viewCommands={viewCommands}
            hints={hints}
            modelLive={modelLive}
            effortLive={effortLive}
            switchDraft={switchDraft}
            switchFooter={switchFooter}
            initialDraft={initialSessionDraft}
            onDraftChange={onDraftChange}
            onSendBox={onSendBox}
            onSteerBox={onSteerBox}
            onStop={stop}
            onPick={onPick}
            onCancelSwitch={cancelSwitch}
            onModeChange={onModeChange}
            onCycleMode={onCycleMode}
            onPickerOpen={onPickerOpen}
            onNote={setNote}
          />
          {/* v1.418.0 (C4.8): messages waiting for the reply to end (sent
              one by one when it ends cleanly; back in the box otherwise). */}
          {queued.length ? (
            <ul data-testid="code-queued" aria-label={`Waiting for ${toolName} to finish`} className="mt-2 space-y-1 px-1">
              {queued.map((q) => (
                <li
                  key={q.id}
                  data-testid="code-queued-item"
                  className="flex items-center gap-2 rounded-lg bg-white/[0.04] px-2.5 py-1 text-[12px] text-zinc-400"
                >
                  <span className="shrink-0 text-zinc-500">Waiting</span>
                  <span className="min-w-0 flex-1 truncate" title={q.text}>
                    {queuedLine(q)}
                  </span>
                  <button
                    type="button"
                    data-testid={`code-queued-remove-${q.id}`}
                    aria-label={`Remove the waiting message: ${queuedLine(q)}`}
                    title="Remove this waiting message"
                    onClick={() => void removeQueued(q.id)}
                    className="grid h-5 w-5 shrink-0 place-items-center rounded text-zinc-500 hover:bg-white/[0.08] hover:text-zinc-200"
                  >
                    <X size={12} aria-hidden="true" />
                  </button>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      </div>
      <aside
        aria-label="Changes, usage, files and session"
        data-testid="code-panes-aside"
        data-pane-width={paneWidth ?? undefined}
        style={paneWidthStyle(paneWidth)}
        className={`relative flex h-[70vh] w-full shrink-0 flex-col border-t border-white/[0.06] p-2 xl:h-auto xl:min-h-0 xl:border-l xl:border-t-0 ${
          paneWidth !== null ? PANE_WIDTH_CLASS : "xl:w-[320px] 2xl:w-[400px]"
        }`}
      >
        <PaneEdge width={paneWidth} fallback={320} onCommit={setPaneWidth} testId="code-panes-edge" />
        <CodePanes
          session={session}
          tools={tools}
          events={paneEvents}
          running={running}
          changesTick={changesTick}
          onSend={sendFromPanes}
          comments={takesComments}
          severalTools={switchedTools}
          onArchived={archivedFromPanes}
          terminal={terminal}
          active={active}
          hasSwarm={hasSwarm}
          swarmOpenSeq={swarmOpenSeq}
          swarmExpanded={swarmExpanded}
          onSwarmExpandedChange={setSwarmExpanded}
        />
      </aside>
      </div>
      <PiConfigModal
        open={piConfigOpen}
        onClose={() => setPiConfigOpen(false)}
        onSaved={() => onConfigSaved?.()}
      />
      <MultiHarnessTeamModal
        open={teamModalOpen}
        sessionId={session.id}
        folder={session.folder}
        tools={tools}
        activeRun={teamRun}
        managedPolling
        onClose={() => setTeamModalOpen(false)}
        onRunChange={(next) => {
          teamPollSeqRef.current += 1;
          teamHydratedRef.current = session.id;
          setTeamRun(next);
        }}
        onStarted={(started) => {
          teamPollSeqRef.current += 1;
          teamHydratedRef.current = session.id;
          setTeamRun(started);
          openSwarmTab();
        }}
        onViewHive={() => {
          setTeamModalOpen(false);
          openSwarmTab();
        }}
      />
    </SessionEditorProvider>
  );
}

// ── the view ────────────────────────────────────────────────────────────────

/** What one folder's saved conversations are, while they are read. */
type DiskState = { state: "loading" } | { state: "error"; words: string } | { state: "ok"; rows: DiskSession[] };

export function BuildCodeView({
  active = true,
  initialSession,
  linkSeq = 0,
  startFolder = null,
  handoffFolder = null,
  handoffSeq = 0,
  onSessionChange,
  onOpenedTerminal,
  terminal,
}: {
  /** False when Build › Code is parked hidden behind Terminal view. */
  active?: boolean;
  /** Phase 3 (v1.791.0): embedded Build terminal API for CodePanes' Terminal tab. */
  terminal?: SessionTerminalApi;
  /** The session the address (or a link) names. */
  initialSession: string | null;
  /** Bumped when a link names a session again (the page stays mounted). */
  linkSeq?: number;
  /** Where New session's folder tree starts (Build's last folder). */
  startFolder?: string | null;
  /** Phase 3 (v1.791.0): folder handed off from Chat › Code (?folder=...) —
   *  when `handoffSeq` advances, opens StartComposer pre-bound to this folder. */
  handoffFolder?: string | null;
  handoffSeq?: number;
  /** The open session changed (the page puts it in the address). */
  onSessionChange?: (id: string | null) => void;
  /** Open in terminal landed: the page shows that terminal (with optional pane row to skip GET /terminals). */
  onOpenedTerminal: (terminalId: string, pane?: TerminalInfo) => void;
}) {
  const [sessions, setSessions] = useState<CodeSession[] | null>(null);
  // Client-side LRU cache of decoded session views + per-session composer drafts,
  // scoped to this mounted BuildCodeView instance (survives Code <-> Terminal
  // parking without leaking across unit tests).
  const sessionCacheRef = useRef<Map<string, SessionCacheEntry>>(new Map());
  const draftsRef = useRef<Map<string, SessionDraft>>(new Map());
  // FE-P2-1: debounced localStorage persistence ("code:" + sessionId) so
  // Build › Code drafts survive reload/navigation; timers are cancelled on
  // clear/send/delete and flushed on pagehide/unmount.
  const draftTimersRef = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());
  const draftPendingTextRef = useRef<Map<string, string>>(new Map());
  const cacheSessionView = useCallback((id: string, entry: SessionCacheEntry) => {
    lruSet(sessionCacheRef.current, id, entry);
  }, []);
  const cancelCodeDraftTimer = useCallback((id: string) => {
    const t = draftTimersRef.current.get(id);
    if (t !== undefined) {
      clearTimeout(t);
      draftTimersRef.current.delete(id);
    }
    draftPendingTextRef.current.delete(id);
  }, []);
  const saveSessionDraft = useCallback(
    (id: string, draft: SessionDraft | null) => {
      cancelCodeDraftTimer(id);
      if (draft) {
        draftsRef.current.set(id, draft);
        if (draft.text.trim()) {
          draftPendingTextRef.current.set(id, draft.text);
          const timer = setTimeout(() => {
            draftTimersRef.current.delete(id);
            draftPendingTextRef.current.delete(id);
            writeDraft(`code:${id}`, draft.text);
          }, 500);
          draftTimersRef.current.set(id, timer);
        } else {
          clearDraft(`code:${id}`);
        }
      } else {
        draftsRef.current.delete(id);
        clearDraft(`code:${id}`);
      }
    },
    [cancelCodeDraftTimer],
  );
  useEffect(() => {
    const flushAll = () => {
      for (const [id, timer] of draftTimersRef.current) {
        clearTimeout(timer);
        const text = draftPendingTextRef.current.get(id);
        if (text !== undefined) writeDraft(`code:${id}`, text);
      }
      draftTimersRef.current.clear();
      draftPendingTextRef.current.clear();
    };
    window.addEventListener("pagehide", flushAll);
    return () => {
      window.removeEventListener("pagehide", flushAll);
      flushAll();
    };
  }, []);
  // v1.500.0 (ONE sidebar): the session list lives in the app sidebar
  // (lib/sidebarSlot, the slot Chat's list uses), never in a second column
  // here. With no slot (a pop-out window, or a phone while the ☰ drawer is
  // shut) it stays in the page as before. A row (or a New session) shuts the
  // phone drawer; the wide sidebar has no close.
  const listSlot = useChatSlot();
  const leaveList = useCallback(() => {
    if (listSlot) closeChatSlot();
  }, [listSlot]);
  const [listError, setListError] = useState<string | null>(null);
  const [tools, setTools] = useState<CodingTool[] | null>(null);
  const [toolsError, setToolsError] = useState<string | null>(null);
  const [openId, setOpenId] = useState<string | null>(initialSession);
  const [creating, setCreating] = useState(false);
  const [cliUpdatesOpen, setCliUpdatesOpen] = useState(false);
  const cliUpdateLaunchedRef = useRef(false);
  const wasActiveRef = useRef(active);
  const openCliUpdates = useCallback(() => setCliUpdatesOpen(true), []);
  const [rowMenu, setRowMenu] = useState<string | null>(null);
  // v1.441.0 (integration I6): the open row's ⋯ (its button and its list)
  // closes on Escape and on a press outside, like every other small menu.
  const rowMenuBox = useRef<HTMLDivElement | null>(null);
  const rowMenuButton = useRef<HTMLButtonElement | null>(null);
  const closeRowMenu = useCallback(() => setRowMenu(null), []);
  useMenuClose(rowMenu !== null, rowMenuBox, closeRowMenu, rowMenuButton);
  /** v1.439.0: the open session's loaded events (its pane fills it). */
  const exportRef = useRef<ExportSource | null>(null);
  // v1.441.0 review: the export reads up to 200 pages one after another, so
  // it SAYS it is reading, takes one press at a time, and stops (no more
  // pages, no file) when the view goes away.
  const exportingRef = useRef(false);
  const [exporting, setExporting] = useState(false);
  const viewAliveRef = useRef(true);
  useEffect(() => {
    viewAliveRef.current = true;
    return () => {
      viewAliveRef.current = false;
    };
  }, []);
  const exportMarkdown = async (s: CodeSession) => {
    setRowMenu(null);
    if (exportingRef.current) return;
    const src = exportRef.current;
    if (!src || src.id !== s.id) {
      setRowNote(EXPORT_NOT_READ);
      return;
    }
    exportingRef.current = true;
    setExporting(true);
    setRowNote(null);
    try {
      // v1.441.0 (review D1): the WHOLE conversation — every page before what
      // the pane holds, read through the same route "Load earlier" reads.
      const got = await collectAllEvents(src.events(), src.older().cursor, async (cursor) => {
        if (!viewAliveRef.current) throw new Error("left");
        return decodeEventsPage(await get<unknown>(eventsPagePath(SESSIONS, s.id, cursor, EXPORT_PAGE_LIMIT)));
      });
      if (!viewAliveRef.current) return;
      if (!hasExportableItems(got.events)) {
        setRowNote(EXPORT_NOTHING);
        return;
      }
      const title = sessionTitle(s, tools);
      downloadText(
        exportFileName(title),
        // v1.545.0: each reply under the tool that wrote it (a session can
        // switch its coding tool).
        conversationMarkdown(title, got.events, toolLabel(s.tool, tools), exportGapWords(src.dropped(), got.unread), (id) =>
          toolLabel(id, tools),
        ),
      );
    } finally {
      exportingRef.current = false;
      if (viewAliveRef.current) setExporting(false);
    }
  };
  // v1.426.0 (E5): the folder whose defaults panel is open under its heading.
  const [defaultsFor, setDefaultsFor] = useState<string | null>(null);
  const [rowNote, setRowNote] = useState<string | null>(null);
  // v1.420.0 (fix plan C4.10): rename a session in its row, and search the
  // list by title and folder (the list the view holds; no new read).
  const [renaming, setRenaming] = useState<{ id: string; text: string } | null>(null);
  // The row being renamed, read synchronously: Enter saves and the input's
  // blur (its removal) must not save a second time.
  const renameOpenRef = useRef<string | null>(null);
  const [query, setQuery] = useState("");
  // The archived list (read only while it is shown).
  const [showArchived, setShowArchived] = useState(false);
  const [archivedRows, setArchivedRows] = useState<CodeSession[] | null>(null);
  // The tool's own saved conversations, per folder: read ONLY for a folder
  // the user opens ("Saved by the tool") or the folder in front — never on
  // a timer.
  const [disk, setDisk] = useState<Record<string, DiskState>>({});
  const [diskOpen, setDiskOpen] = useState<Set<string>>(() => new Set());
  const diskAsked = useRef<Set<string>>(new Set());
  const diskInFlightRef = useRef<Set<string>>(new Set());
  const diskSeqRef = useRef<Map<string, number>>(new Map());
  const listSeqRef = useRef(0);
  const toolsSeqRef = useRef(0);
  const archivedSeqRef = useRef(0);
  const archivingIdsRef = useRef<Set<string>>(new Set());
  const openingTerminalIdsRef = useRef<Set<string>>(new Set());
  const unarchivingIdsRef = useRef<Set<string>>(new Set());
  const openingSavedIdsRef = useRef<Set<string>>(new Set());
  const deletingIdsRef = useRef<Set<string>>(new Set());
  const branchingIdsRef = useRef<Set<string>>(new Set());
  const viewEpoch = useDaemonEpoch();
  const prevViewEpochRef = useRef(viewEpoch);
  const [openSessionFolder, setOpenSessionFolder] = useState<string | null>(null);
  const openSessionFolderRef = useRef<string | null>(openSessionFolder);
  openSessionFolderRef.current = openSessionFolder;
  const showArchivedRef = useRef(showArchived);
  showArchivedRef.current = showArchived;
  /** v1.412.0: the folder a start is on — a folder heading's "+"; New session
   *  starts with NO folder (the user's choice, "Choose…" on the composer). */
  const [newOn, setNewOn] = useState<{ folder: string | null; n: number }>({ folder: null, n: 0 });
  const startNew = useCallback((folder: string | null) => {
    setNewOn((cur) => ({ folder, n: cur.n + 1 }));
    setCreating(true);
    setRowMenu(null);
  }, []);
  /** v1.412.0: the words a just-made session sends as its first message. */
  const [firstFor, setFirstFor] = useState<{ id: string; text: string; files: string[] } | null>(null);
  const clearFirst = useCallback(() => setFirstFor(null), []);
  // v1.412.0 review: words parked for a just-made session are for THAT open
  // only — the user opening a different session drops them (they used to be
  // sent later, when the user came back to the made session).
  useEffect(() => {
    setFirstFor((cur) => (cur && cur.id !== openId ? null : cur));
  }, [openId]);
  /** Where a session with no folder keeps its files (the list's answer). */
  const [workRoot, setWorkRoot] = useState("");

  useEffect(() => {
    if (initialSession) {
      setOpenId(initialSession);
      setCreating(false);
    }
  }, [initialSession, linkSeq]);

  // Phase 3 (v1.791.0): Chat › Code -> Build › Code folder handoff enters the
  // start screen pre-bound to the exact handed-off folder even when sessions exist.
  useEffect(() => {
    if (!handoffSeq || !handoffFolder) return;
    setOpenId(null);
    setNewOn((cur) => ({ folder: handoffFolder, n: cur.n + 1 }));
    setCreating(true);
    setRowMenu(null);
    onSessionChange?.(null);
  }, [handoffFolder, handoffSeq, onSessionChange]);

  const readList = useCallback(() => {
    const seq = ++listSeqRef.current;
    get<unknown>(SESSIONS)
      .then((raw) => {
        if (!viewAliveRef.current || seq !== listSeqRef.current) return;
        const decoded = decodeCodeSessions(raw);
        setSessions((prev) => (sameCodeSessions(prev, decoded) ? prev : decoded));
        const root = (raw as { work_root?: unknown } | null)?.work_root;
        if (typeof root === "string") setWorkRoot(root);
        setListError(null);
      })
      .catch((e) => {
        if (!viewAliveRef.current || seq !== listSeqRef.current) return;
        setListError(errorWords(e, "The sessions could not be read."));
      });
  }, []);
  // v1.429.0: a tool whose model list is still being read (Pi, the first
  // time) is looked at again a few times, a moment apart — never polled.
  // v1.450.0 (Wave D, item 40): when those re-reads run out and a list is
  // STILL being read, the start box says it couldn't read it, with Try again
  // (`rereadModels`), which arms the same few re-reads once more.
  const [modelsGaveUp, setModelsGaveUp] = useState(false);
  const toolsReadRef = useRef<{
    tries: number;
    timer: ReturnType<typeof setTimeout> | null;
    gone: boolean;
    waitingVisible: boolean;
  }>({
    tries: 0,
    timer: null,
    gone: false,
    waitingVisible: false,
  });
  const readTools = useCallback(() => {
    const st = toolsReadRef.current;
    if (st.timer) {
      clearTimeout(st.timer);
      st.timer = null;
    }
    st.waitingVisible = false;
    const seq = ++toolsSeqRef.current;
    get<unknown>(TOOLS)
      .then((raw) => {
        if (st.gone || !viewAliveRef.current || seq !== toolsSeqRef.current) return;
        const got = decodeCodingTools(raw);
        setTools(got);
        setToolsError(null);
        const reading = got.some((t) => t.modelsReading);
        if (reading && st.tries < TOOLS_REREAD_TRIES) {
          st.tries += 1;
          if (typeof document !== "undefined" && document.hidden) {
            st.waitingVisible = true;
          } else {
            if (st.timer) clearTimeout(st.timer);
            st.timer = setTimeout(() => {
              st.timer = null;
              if (!st.gone && viewAliveRef.current) readTools();
            }, TOOLS_REREAD_MS);
          }
        } else {
          setModelsGaveUp(reading);
        }
      })
      .catch((e) => {
        if (!st.gone && viewAliveRef.current && seq === toolsSeqRef.current) {
          setToolsError(errorWords(e, "The coding tools could not be looked for."));
        }
      });
  }, []);
  const pickerReadAt = useRef(Date.now());
  const refreshTools = useCallback(() => {
    if (Date.now() - pickerReadAt.current < PICKER_REREAD_MS) return;
    pickerReadAt.current = Date.now();
    readTools();
  }, [readTools]);
  const rereadModels = useCallback(() => {
    const st = toolsReadRef.current;
    if (st.timer) {
      clearTimeout(st.timer);
      st.timer = null;
    }
    st.tries = 0;
    st.waitingVisible = false;
    setModelsGaveUp(false);
    readTools();
  }, [readTools]);
  const handleCliRefreshed = useCallback(() => {
    rereadModels();
    readList();
  }, [rereadModels, readList]);
  const handleOpenedUpdateTerminal = useCallback(
    (terminalId: string, pane?: TerminalInfo) => {
      cliUpdateLaunchedRef.current = true;
      if (pane) onOpenedTerminal(terminalId, pane);
      else onOpenedTerminal(terminalId);
    },
    [onOpenedTerminal],
  );
  useEffect(() => {
    const wasActive = wasActiveRef.current;
    wasActiveRef.current = active;
    if (!active) {
      setCliUpdatesOpen(false);
      return;
    }
    if (!wasActive && cliUpdateLaunchedRef.current) {
      cliUpdateLaunchedRef.current = false;
      void fetchCliStatus(false)
        .catch(() => undefined)
        .finally(() => handleCliRefreshed());
    }
  }, [active, handleCliRefreshed]);
  useEffect(() => {
    readList();
    const st = toolsReadRef.current;
    st.gone = false;
    st.tries = 0;
    st.waitingVisible = false;
    readTools();
    const onVisibilityChange = () => {
      if (st.gone || !viewAliveRef.current) return;
      if (typeof document !== "undefined" && document.hidden) {
        if (st.timer) {
          clearTimeout(st.timer);
          st.timer = null;
          st.waitingVisible = true;
        }
      } else if (st.waitingVisible) {
        st.waitingVisible = false;
        readTools();
      }
    };
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", onVisibilityChange);
    }
    return () => {
      st.gone = true;
      st.waitingVisible = false;
      if (st.timer) {
        clearTimeout(st.timer);
        st.timer = null;
      }
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVisibilityChange);
      }
    };
  }, [readList, readTools]);
  useVisibleInterval(readList, CODE_LIST_REREAD_MS, active);

  const readArchived = useCallback(() => {
    const seq = ++archivedSeqRef.current;
    get<unknown>(`${SESSIONS}?archived=1`)
      .then((raw) => {
        if (!viewAliveRef.current || seq !== archivedSeqRef.current) return;
        setArchivedRows(decodeCodeSessions(raw).filter((s) => isArchived(s)));
      })
      .catch((e) => {
        if (!viewAliveRef.current || seq !== archivedSeqRef.current) return;
        setArchivedRows([]);
        setRowNote(errorWords(e, "The archived sessions could not be read."));
      });
  }, []);
  useEffect(() => {
    if (showArchived) readArchived();
  }, [showArchived, readArchived]);

  /** Read one folder's saved conversations (once, unless `again`). */
  const readDisk = useCallback((folder: string, again = false) => {
    const k = folderKey(folder);
    if (!folder || (!again && (diskAsked.current.has(k) || diskInFlightRef.current.has(k)))) return;
    diskInFlightRef.current.add(k);
    const seq = (diskSeqRef.current.get(k) ?? 0) + 1;
    diskSeqRef.current.set(k, seq);
    setDisk((prev) => ({ ...prev, [k]: { state: "loading" } }));
    get<unknown>(diskListPath(folder))
      .then((raw) => {
        if (diskSeqRef.current.get(k) === seq) diskInFlightRef.current.delete(k);
        if (!viewAliveRef.current || diskSeqRef.current.get(k) !== seq) return;
        diskAsked.current.add(k);
        setDisk((prev) => ({ ...prev, [k]: { state: "ok", rows: decodeDiskSessions(raw) } }));
      })
      .catch((e) => {
        if (diskSeqRef.current.get(k) === seq) diskInFlightRef.current.delete(k);
        if (!viewAliveRef.current || diskSeqRef.current.get(k) !== seq) return;
        diskAsked.current.delete(k);
        setDisk((prev) => ({ ...prev, [k]: { state: "error", words: errorWords(e, "The saved conversations could not be read.") } }));
      });
  }, []);
  // Cold-start / daemon-reconnect recovery: re-read list, tools, archived (if shown) and open folder disk sessions.
  useEffect(() => {
    if (viewEpoch === prevViewEpochRef.current) return;
    prevViewEpochRef.current = viewEpoch;
    if (viewEpoch <= 0) return;
    readList();
    const st = toolsReadRef.current;
    if (st.timer) {
      clearTimeout(st.timer);
      st.timer = null;
    }
    st.tries = 0;
    st.waitingVisible = false;
    setModelsGaveUp(false);
    setToolsError(null);
    readTools();
    if (showArchivedRef.current) readArchived();
    if (openSessionFolderRef.current) readDisk(openSessionFolderRef.current, true);
  }, [viewEpoch, readList, readTools, readArchived, readDisk]);
  // The folder in front: its saved conversations are listed without a press.
  useEffect(() => {
    if (openSessionFolder) readDisk(openSessionFolder);
  }, [openSessionFolder, readDisk]);

  const open = useCallback(
    (id: string | null) => {
      setOpenId(id);
      setCreating(false);
      setRowMenu(null);
      onSessionChange?.(id);
    },
    [onSessionChange],
  );

  const noteChanged = useCallback((s: CodeSession) => {
    setSessions((prev) => {
      if (!prev) return [s];
      const i = prev.findIndex((x) => x.id === s.id);
      if (i < 0) return [s, ...prev];
      const next = [...prev];
      next[i] = {
        ...prev[i],
        ...s,
        cliUpdatedFrom: s.cliUpdatedFrom,
        cliUpdatedTo: s.cliUpdatedTo,
      };
      return next;
    });
  }, []);
  /** The open session read itself: also the folder in front. */
  const noteOpen = useCallback(
    (s: CodeSession) => {
      noteChanged(s);
      setOpenSessionFolder((cur) => (cur !== null && folderKey(cur) === folderKey(s.folder) ? cur : s.folder));
    },
    [noteChanged],
  );

  const archived = useCallback(
    (id: string, note?: string) => {
      sessionCacheRef.current.delete(id);
      setSessions((prev) => (prev ? prev.filter((s) => s.id !== id) : prev));
      if (openId === id) open(null);
      if (showArchived) readArchived();
      // v1.453.0: archived, but its summary could not be written: said.
      if (note) setRowNote(note);
    },
    [openId, open, showArchived, readArchived],
  );

  // v1.760.0 (the owner, 2026-12-17: archiving "dead simple and
  // understood"): after an archive a short note says what moved and where it
  // is (Archived sessions, at the foot of this list), with Show and Bring
  // back, and that link glows once (`landed`).
  const archNote = useArchivedNote<ArchiveRow>();
  const showArchNote = archNote.show;
  const [landed, setLanded] = useState(0);
  const sessionsRef = useRef<CodeSession[] | null>(null);
  sessionsRef.current = sessions;
  /** The session view's own Archive: archived, then the same note. */
  const archivedFromView = useCallback(
    (id: string, note?: string) => {
      const s = sessionsRef.current?.find((x) => x.id === id);
      archived(id, note);
      setLanded((k) => k + 1);
      showArchNote([{ id, title: s ? sessionTitle(s, tools) : "This session", running: false }]);
    },
    [archived, showArchNote, tools],
  );

  /** v1.453.0: Archive from the row — the daemon writes the session's
   *  summary and refuses (in words, said here) while a reply or background
   *  work runs; nothing leaves the list then. v1.760.0: one path for a row's
   *  button or ⋯ menu, a folder's button and a drop; a folder's refusals are
   *  named, each with its own words. */
  const archiveRows = useCallback(
    async (rows: ArchiveRow[], bulk: boolean) => {
      setRowMenu(null);
      setRowNote(null);
      const todo = rows.filter((r) => !archivingIdsRef.current.has(r.id));
      if (!todo.length) return;
      for (const r of todo) archivingIdsRef.current.add(r.id);
      const done: ArchiveRow[] = [];
      const refused: string[] = [];
      const summaryNotes: string[] = [];
      try {
        for (const r of todo) {
          try {
            const raw = await post<unknown>(`${SESSIONS}/${encodeURIComponent(r.id)}/archive`);
            if (!viewAliveRef.current) return;
            archived(r.id);
            const said = archiveSummaryError(raw);
            if (said) summaryNotes.push(said);
            done.push(r);
          } catch (e) {
            if (!viewAliveRef.current) return;
            const words = errorWords(e, ARCHIVE_FAILED);
            refused.push(bulk ? `${r.title}: ${words}` : words);
          }
        }
        if (!viewAliveRef.current) return;
        if (done.length) {
          setLanded((k) => k + 1);
          showArchNote(done);
        }
        const said: string[] = [];
        if (refused.length) {
          said.push(bulk ? `Archived ${done.length} of ${todo.length}. Not archived: ${refused.join(" ")}` : refused[0]);
        }
        said.push(...summaryNotes);
        if (said.length) setRowNote(said.join(" "));
      } finally {
        for (const r of todo) archivingIdsRef.current.delete(r.id);
      }
    },
    [archived, showArchNote],
  );

  const rowOpenTerminal = useCallback(
    async (id: string) => {
      setRowMenu(null);
      if (openingTerminalIdsRef.current.has(id)) return;
      openingTerminalIdsRef.current.add(id);
      setRowNote(null);
      try {
        const size = measureOpenTerminalSize();
        const path = `${SESSIONS}/${encodeURIComponent(id)}/open-terminal`;
        const res = await (size
          ? post<{ terminal_id?: string; pane?: TerminalInfo }>(path, size)
          : post<{ terminal_id?: string; pane?: TerminalInfo }>(path));
        if (!viewAliveRef.current) return;
        const tid = typeof res?.terminal_id === "string" ? res.terminal_id : "";
        const pane = res?.pane && typeof res.pane === "object" && res.pane.id === tid ? res.pane : undefined;
        if (tid) {
          if (pane) onOpenedTerminal(tid, pane);
          else onOpenedTerminal(tid);
        } else {
          setRowNote("The terminal did not open.");
        }
      } catch (e) {
        if (!viewAliveRef.current) return;
        setRowNote(errorWords(e, "The terminal did not open."));
      } finally {
        openingTerminalIdsRef.current.delete(id);
      }
    },
    [onOpenedTerminal],
  );

  const unarchive = useCallback(
    async (id: string) => {
      setRowMenu(null);
      if (unarchivingIdsRef.current.has(id)) return;
      unarchivingIdsRef.current.add(id);
      setRowNote(null);
      try {
        const raw = await post<unknown>(`${SESSIONS}/${encodeURIComponent(id)}/unarchive`);
        if (!viewAliveRef.current) return;
        setArchivedRows((prev) => (prev ? prev.filter((s) => s.id !== id) : prev));
        const back = decodeCodeSession(raw);
        if (back) noteChanged({ ...back, archivedAt: "" });
        readList();
      } catch (e) {
        if (!viewAliveRef.current) return;
        setRowNote(errorWords(e, "The session was not brought back."));
      } finally {
        unarchivingIdsRef.current.delete(id);
      }
    },
    [noteChanged, readList],
  );

  /** Open a conversation the tool saved by itself: a new session on it. */
  const openSaved = useCallback(
    async (d: DiskSession) => {
      const lockKey = `${d.tool}:${folderKey(d.folder)}:${d.toolSessionId}`;
      if (openingSavedIdsRef.current.has(lockKey)) return;
      openingSavedIdsRef.current.add(lockKey);
      setRowNote(null);
      try {
        const raw = await post<unknown>(SESSIONS, {
          harness: d.tool,
          folder: d.folder,
          harness_session_id: d.toolSessionId,
        });
        if (!viewAliveRef.current) return;
        const made = decodeCodeSession(raw);
        if (!made) throw new Error("The saved conversation could not be opened.");
        const k = folderKey(d.folder);
        setDisk((prev) => {
          const cur = prev[k];
          if (!cur || cur.state !== "ok") return prev;
          return { ...prev, [k]: { state: "ok", rows: cur.rows.filter((x) => x.toolSessionId !== d.toolSessionId) } };
        });
        noteChanged(made);
        open(made.id);
      } catch (e) {
        if (!viewAliveRef.current) return;
        setRowNote(errorWords(e, "The saved conversation could not be opened."));
      } finally {
        openingSavedIdsRef.current.delete(lockKey);
      }
    },
    [noteChanged, open],
  );

  /** v1.420.0 (C4.10): Rename — PATCH the title; the daemon's answer is the
   *  row. An empty or unchanged name saves nothing. */
  const saveRename = useCallback(
    async (id: string, text: string, was: string) => {
      if (renameOpenRef.current !== id) return;
      renameOpenRef.current = null;
      setRenaming(null);
      const title = text.trim();
      if (!title || title === was.trim()) return;
      setRowNote(null);
      try {
        const raw = await patch<unknown>(`${SESSIONS}/${encodeURIComponent(id)}`, { title });
        if (!viewAliveRef.current) return;
        const next = decodeCodeSession(raw);
        if (next) {
          noteChanged(next);
          setArchivedRows((prev) => (prev ? prev.map((x) => (x.id === id ? { ...x, ...next } : x)) : prev));
        } else readList();
      } catch (e) {
        if (!viewAliveRef.current) return;
        setRowNote(errorWords(e, "The new name did not save."));
      }
    },
    [noteChanged, readList],
  );

  /** v1.420.0 (C4.10): Delete — two presses (ConfirmButton), the existing
   *  DELETE route. A session whose reply is running is refused by the daemon
   *  (409) and its words are said here; nothing leaves the list then. */
  const deleteSession = useCallback(
    async (id: string) => {
      if (deletingIdsRef.current.has(id)) return;
      deletingIdsRef.current.add(id);
      setRowNote(null);
      try {
        await del<unknown>(`${SESSIONS}/${encodeURIComponent(id)}`);
        // v1.544.0 review: its waiting comments go with it (an archive keeps
        // them; only a delete ends them).
        clearComments(buildCodeCommentsKey(id));
        sessionCacheRef.current.delete(id);
        draftsRef.current.delete(id);
        cancelCodeDraftTimer(id);
        clearDraft(`code:${id}`);
        if (!viewAliveRef.current) return;
        setRowMenu(null);
        setSessions((prev) => (prev ? prev.filter((x) => x.id !== id) : prev));
        setArchivedRows((prev) => (prev ? prev.filter((x) => x.id !== id) : prev));
        if (openId === id) open(null);
      } catch (e) {
        if (!viewAliveRef.current) return;
        setRowMenu(null);
        setRowNote(errorWords(e, "The session was not deleted."));
      } finally {
        deletingIdsRef.current.delete(id);
      }
    },
    [openId, open],
  );

  /** v1.441.0: a branch was made (from a message, or the row's "Branch"):
   *  the list reads it and the page opens it, its message in the box. */
  const [draftFor, setDraftFor] = useState<{ id: string; text: string; note: string } | null>(null);
  useEffect(() => {
    // Words parked for a branch are for opening THAT branch only.
    setDraftFor((cur) => (cur && cur.id !== openId ? null : cur));
  }, [openId]);
  const branched = useCallback(
    (a: BranchAnswer) => {
      setDraftFor({ id: a.sessionId, text: a.text, note: a.note });
      readList();
      open(a.sessionId);
    },
    [readList, open],
  );
  const rowBranch = useCallback(
    async (id: string) => {
      setRowMenu(null);
      if (branchingIdsRef.current.has(id)) return;
      branchingIdsRef.current.add(id);
      setRowNote(null);
      try {
        const a = decodeBranchAnswer(await post<unknown>(`${SESSIONS}/${encodeURIComponent(id)}/fork`, {}));
        if (!viewAliveRef.current) return;
        if (!a) throw new Error("The branch could not be made.");
        branched(a);
      } catch (e) {
        if (!viewAliveRef.current) return;
        setRowNote(errorWords(e, "The branch could not be made."));
      } finally {
        branchingIdsRef.current.delete(id);
      }
    },
    [branched],
  );

  /** v1.420.0 (C4.10): the search — a title or a folder (its path or its
   *  last part) holding every typed word, case ignored. Blank: everything. */
  const matches = useCallback(
    (s: CodeSession) => {
      const words = query.toLowerCase().split(/\s+/).filter(Boolean);
      if (!words.length) return true;
      const hay = `${sessionTitle(s, tools)} ${s.folder}`.toLowerCase();
      return words.every((w) => hay.includes(w));
    },
    [query, tools],
  );
  const groups = useMemo(() => groupByFolder((sessions ?? []).filter(matches)), [sessions, matches]);
  // v1.426.0 (E5): the settings of the session open in front, when it is one
  // of `folder`'s — what "Use for new sessions in this folder" saves (Full
  // access never: a folder does not keep it).
  const frontDefaults = (folder: string): ToolDefaults | null => {
    const s = sessions?.find((x) => x.id === openId) ?? null;
    if (!s || !s.tool || folderKey(s.folder) !== folderKey(folder)) return null;
    const t = tools?.find((x) => x.id === s.tool) ?? null;
    const dangerous = !!t?.modes.some((m) => m.id === s.mode && m.dangerous);
    return {
      harness: s.tool,
      ...(s.model ? { model: s.model } : {}),
      ...(s.effort ? { effort: s.effort } : {}),
      ...(s.mode && !dangerous ? { mode: s.mode } : {}),
    };
  };
  const archivedGroups = useMemo(
    () => groupByFolder((archivedRows ?? []).filter(matches), { archived: true }),
    [archivedRows, matches],
  );

  const archivable = (s: CodeSession, archivedRow: boolean) => !archivedRow && s.source !== "disk";
  const asArchiveRow = (s: CodeSession): ArchiveRow => ({ id: s.id, title: sessionTitle(s, tools), running: !!s.running });
  const row = (s: CodeSession, archivedRow: boolean) => (
    <li key={s.id} className="group relative">
      {renaming?.id === s.id ? (
        <input
          autoFocus
          aria-label="Session name"
          data-testid={`code-row-rename-input-${s.id}`}
          value={renaming.text}
          maxLength={120}
          onChange={(e) => setRenaming({ id: s.id, text: e.target.value })}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
            if (e.key === "Enter") {
              e.preventDefault();
              void saveRename(s.id, renaming.text, s.title);
            } else if (e.key === "Escape") {
              e.preventDefault();
              e.stopPropagation();
              renameOpenRef.current = null;
              setRenaming(null);
            }
          }}
          onBlur={() => void saveRename(s.id, renaming.text, s.title)}
          className="field w-full py-1 text-[13px]"
        />
      ) : (
      <button
        type="button"
        data-testid={`code-row-${s.id}`}
        data-source={s.source || undefined}
        data-archived={archivedRow ? "true" : undefined}
        aria-current={openId === s.id ? "true" : undefined}
        onClick={() => {
          open(s.id);
          leaveList();
        }}
        // v1.760.0: drag a row to the foot of the list to archive it.
        draggable={archivable(s, archivedRow) || undefined}
        onDragStart={
          archivable(s, archivedRow)
            ? (e) => {
                startRowDrag(e, BUILD_SESSION_DRAG_TYPE, s.id);
                archDrag.begin({ kind: "session", row: asArchiveRow(s) });
              }
            : undefined
        }
        className={`flex w-full flex-col rounded-lg py-1.5 pl-2 ${archivable(s, archivedRow) ? "pr-14" : "pr-8"} text-left transition-colors ${
          openId === s.id ? "bg-white/[0.07]" : "hover:bg-white/[0.04]"
        }`}
      >
        <span className="flex min-w-0 items-center gap-1.5 text-[13px] text-zinc-200">
          {s.running ? (
            <Loader2 size={11} className="shrink-0 animate-spin text-zinc-400 motion-reduce:animate-none" aria-label={statusWords("working").word} />
          ) : null}
          {s.waiting ? <ShieldAlert size={11} className="shrink-0 text-tone-warn" aria-label={statusWords("waiting").word} /> : null}
          {s.lastError ? <AlertTriangle size={11} className="shrink-0 text-tone-warn" aria-label="Last reply failed" /> : null}
          {/* v1.422.0 (B4): kept open because its tool runs a program it
              started (a dev server); the session's own line says how to stop it. */}
          {(s.programs?.length ?? 0) > 0 ? (
            <span data-testid={`code-row-keeping-${s.id}`} title={s.keepNote || undefined} className="inline-flex shrink-0">
              <Server size={11} className="text-zinc-400" aria-label="Kept open: it runs a program" />
            </span>
          ) : null}
          <span className="truncate">{sessionTitle(s, tools)}</span>
        </span>
        <span data-testid={`code-row-line-${s.id}`} className="truncate text-[11px] text-zinc-500">
          {sessionRowLine(s, tools)}
          {s.source === "disk" ? ` · saved by ${toolLabel(s.tool, tools)}` : ""}
        </span>
      </button>
      )}
      {/* v1.760.0 (the owner: "a simple archive button that glows when you
          hover over it"): beside the ⋯, shown with it. */}
      {archivable(s, archivedRow) ? (
        <ArchiveGlowButton
          testId={`code-row-archive-button-${s.id}`}
          label={`Archive ${sessionTitle(s, tools)}`}
          title={s.running ? ARCHIVE_RUNNING_TITLE : `${ARCHIVE_ROW_TITLE} You can also drag it to the foot of the list.`}
          disabled={!!s.running}
          onPress={() => void archiveRows([asArchiveRow(s)], false)}
          className={`absolute right-7 top-1.5 ${
            rowMenu === s.id ? "" : `${MENU_BUTTON_HOVER_FADE} [@media(hover:hover)]:group-hover:opacity-100`
          } focus-visible:opacity-100`}
        />
      ) : null}
      <div ref={rowMenu === s.id ? rowMenuBox : undefined} className="contents">
      <button
        ref={rowMenu === s.id ? rowMenuButton : undefined}
        type="button"
        aria-label={`More for ${sessionTitle(s, tools)}`}
        aria-haspopup="menu"
        aria-expanded={rowMenu === s.id}
        data-testid={`code-row-more-${s.id}`}
        onClick={() => setRowMenu((cur) => (cur === s.id ? null : s.id))}
        className={`absolute right-1 top-1.5 grid h-6 w-6 place-items-center rounded-md text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-200 ${
          rowMenu === s.id ? "" : `${MENU_BUTTON_HOVER_FADE} [@media(hover:hover)]:group-hover:opacity-100`
        } focus-visible:opacity-100`}
      >
        <MoreHorizontal size={13} />
      </button>
      {rowMenu === s.id ? (
        <div role="menu" className="absolute right-1 top-full z-20 w-48 rounded-xl bg-ink-800 p-1 shadow-card">
          {archivedRow ? (
            <button
              type="button"
              role="menuitem"
              data-testid={`code-row-unarchive-${s.id}`}
              onClick={() => void unarchive(s.id)}
              className="flex w-full rounded-lg px-2.5 py-1.5 text-left text-[13px] text-zinc-300 hover:bg-white/[0.06]"
            >
              Bring back
            </button>
          ) : null}
          <button
            type="button"
            role="menuitem"
            data-testid={`code-row-open-terminal-${s.id}`}
            onClick={() => void rowOpenTerminal(s.id)}
            className="flex w-full rounded-lg px-2.5 py-1.5 text-left text-[13px] text-zinc-300 hover:bg-white/[0.06]"
          >
            {OPEN_IN_TERMINAL}
          </button>
          {/* v1.441.0: a new session with this whole conversation (only where
              the tool can branch one; absent from an older Iron Jarvis). */}
          {s.canBranch && !archivedRow ? (
            <button
              type="button"
              role="menuitem"
              data-testid={`code-row-branch-${s.id}`}
              title={BRANCH_ROW_TITLE}
              onClick={() => void rowBranch(s.id)}
              className="flex w-full rounded-lg px-2.5 py-1.5 text-left text-[13px] text-zinc-300 hover:bg-white/[0.06]"
            >
              {BRANCH_ROW}
            </button>
          ) : null}
          {/* v1.439.0: the session open in front (its events are loaded) can be
              saved as Markdown: messages, replies and step titles. */}
          {exportRef.current?.id === s.id ? (
            <button
              type="button"
              role="menuitem"
              data-testid={`code-row-export-${s.id}`}
              onClick={() => void exportMarkdown(s)}
              className="flex w-full rounded-lg px-2.5 py-1.5 text-left text-[13px] text-zinc-300 hover:bg-white/[0.06]"
            >
              {EXPORT_MARKDOWN}
            </button>
          ) : null}
          {/* v1.453.0: Archive writes the session's summary and keeps it. */}
          {!archivedRow && s.source !== "disk" ? (
            <button
              type="button"
              role="menuitem"
              data-testid={`code-row-archive-${s.id}`}
              disabled={s.running}
              title={s.running ? ARCHIVE_RUNNING_TITLE : ARCHIVE_ROW_TITLE}
              onClick={() => void archiveRows([asArchiveRow(s)], false)}
              className="flex w-full rounded-lg px-2.5 py-1.5 text-left text-[13px] text-zinc-300 hover:bg-white/[0.06] disabled:opacity-50"
            >
              {ARCHIVE_ROW}
            </button>
          ) : null}
          {/* v1.420.0 (fix plan C4.10): Rename in the row; Delete takes two
              presses. */}
          <button
            type="button"
            role="menuitem"
            data-testid={`code-row-rename-${s.id}`}
            onClick={() => {
              setRowMenu(null);
              renameOpenRef.current = s.id;
              setRenaming({ id: s.id, text: s.title });
            }}
            className="flex w-full rounded-lg px-2.5 py-1.5 text-left text-[13px] text-zinc-300 hover:bg-white/[0.06]"
          >
            Rename
          </button>
          <div role="menuitem" data-testid={`code-row-delete-${s.id}`}>
            <ConfirmButton
              label="Delete"
              confirmLabel="Delete for good?"
              title={
                s.running
                  ? "A reply is running: stop it first (Iron Jarvis refuses to delete a working session)"
                  : "Delete this session from the list (press twice). The tool's own saved conversation stays."
              }
              className="w-full justify-start"
              onConfirm={() => deleteSession(s.id)}
            />
          </div>
        </div>
      ) : null}
      </div>
    </li>
  );

  /** One folder's saved conversations, under its sessions. */
  const savedFor = (folder: string) => {
    const k = folderKey(folder);
    const shown = diskOpen.has(k) || (openSessionFolder !== null && folderKey(openSessionFolder) === k);
    const st = disk[k];
    return (
      <div data-testid="code-saved" className="mt-0.5">
        <button
          type="button"
          aria-expanded={shown}
          data-testid={`code-saved-toggle-${k}`}
          onClick={() => {
            setDiskOpen((prev) => {
              const next = new Set(prev);
              if (next.has(k)) next.delete(k);
              else next.add(k);
              return next;
            });
            if (!diskOpen.has(k)) readDisk(folder);
          }}
          className="flex w-full items-center gap-1 rounded-md px-2 py-0.5 text-left text-[11px] text-zinc-600 hover:text-zinc-300"
        >
          <History size={11} aria-hidden="true" />
          {shown ? "Saved by the tool" : "Show the tool's saved conversations"}
        </button>
        {shown && st ? (
          st.state === "loading" ? (
            <p className="px-2 text-[11px] text-zinc-600">Reading…</p>
          ) : st.state === "error" ? (
            <p role="alert" className="px-2 text-[11px] text-tone-danger">
              {st.words}
            </p>
          ) : st.rows.length === 0 ? (
            <p data-testid="code-saved-none" className="px-2 text-[11px] text-zinc-600">
              No other saved conversations here.
            </p>
          ) : (
            <ul>
              {st.rows.map((d) => (
                <li key={`${d.tool}:${d.toolSessionId}`}>
                  <button
                    type="button"
                    data-testid={`code-disk-${d.toolSessionId}`}
                    onClick={() => {
                      void openSaved(d);
                      leaveList();
                    }}
                    title={`Open this conversation here (${toolLabel(d.tool, tools)} keeps it in its own saved sessions)`}
                    className="flex w-full flex-col rounded-lg py-1 pl-2 pr-2 text-left hover:bg-white/[0.04]"
                  >
                    <span className="truncate text-[12px] text-zinc-300">{d.title || "Untitled conversation"}</span>
                    <span data-testid={`code-disk-line-${d.toolSessionId}`} className="truncate text-[11px] text-zinc-600">
                      {diskRowLine(d, tools)}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )
        ) : null}
      </div>
    );
  };

  const archDrag = useArchiveDrag<ArchiveDrag>((d) => {
    const plan = archivePlan(d, { canStop: false });
    void archiveRows(plan.rows, d.kind === "folder");
  });
  const archNoteWords = archNote.note
    ? archivedNoteWords(
        archNote.note.rows.map((r) => r.title),
        { place: "Archived sessions" },
      )
    : null;

  const sessionList = (
      <nav
        aria-label="Sessions"
        data-testid="code-session-list"
        data-in-sidebar={listSlot ? "true" : undefined}
        className={
          listSlot
            ? "flex min-h-0 flex-1 flex-col"
            : "flex w-full max-h-64 shrink-0 flex-col rounded-2xl bg-ink-900/40 lg:w-64 lg:max-h-none lg:h-[calc(100vh-12rem-var(--ij-strip-h,0px))] lg:min-h-[480px]"
        }
      >
        <div className="flex shrink-0 items-center gap-2 px-3 pb-1 pt-3">
          <span className="flex-1 text-[13px] text-zinc-400">{showArchived ? "Archived" : "Sessions"}</span>
          {!showArchived ? (
            <button
              type="button"
              data-testid="code-new"
              onClick={() => {
                startNew(null);
                leaveList();
              }}
              className={QUIET_BTN}
            >
              <Plus size={13} aria-hidden="true" />
              New session
            </button>
          ) : null}
        </div>
        {(sessions?.length ?? 0) > 0 || (archivedRows?.length ?? 0) > 0 || query ? (
          // v1.420.0 (fix plan C4.10): search by title or folder. `isolate`
          // + `z-[1]` (the v1.313.0 rule): the icon paints over the field.
          <div className="relative isolate shrink-0 px-3 pb-1">
            <Search
              size={12}
              aria-hidden="true"
              className="pointer-events-none absolute left-5 top-1/2 z-[1] -translate-y-1/2 text-zinc-500"
            />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                if (e.key === "Escape" && query) {
                  e.preventDefault();
                  e.stopPropagation();
                  setQuery("");
                }
              }}
              placeholder="Search sessions…"
              aria-label="Search sessions"
              data-testid="code-session-search"
              className="field w-full py-1.5 pl-7 text-[12px]"
            />
          </div>
        ) : null}
        <div className="min-h-0 flex-1 overflow-y-auto px-1.5 pb-2">
          {query.trim() && !(showArchived ? archivedGroups : groups).length && (showArchived ? archivedRows : sessions)?.length ? (
            <p data-testid="code-search-none" className="px-2 py-2 text-[12px] text-zinc-500">
              No sessions match “{query.trim()}”.
            </p>
          ) : null}
          {showArchived ? (
            !archivedRows ? (
              <p className="px-2 py-2 text-[12px] text-zinc-500">Reading the archived sessions…</p>
            ) : archivedGroups.length === 0 ? (
              <p data-testid="code-archived-empty" className="px-2 py-2 text-[12px] text-zinc-500">
                Nothing is archived.
              </p>
            ) : (
              archivedGroups.map((g) => (
                <section key={g.folder} data-testid="code-folder-group" className="mt-2">
                  <h3 className="flex items-center gap-1.5 px-2 text-[12px] text-zinc-500" title={g.folder}>
                    <FolderOpen size={12} aria-hidden="true" />
                    <span className="truncate">{g.name}</span>
                  </h3>
                  <ul className="mt-0.5">{g.sessions.map((s) => row(s, true))}</ul>
                </section>
              ))
            )
          ) : listError && !sessions ? (
            <p role="alert" className="px-2 py-2 text-[12px] text-tone-danger">
              {listError}
            </p>
          ) : !sessions ? (
            <p className="px-2 py-2 text-[12px] text-zinc-500">Reading your sessions…</p>
          ) : groups.length === 0 ? (
            <p data-testid="code-list-empty" className="px-2 py-2 text-[12px] text-zinc-500">
              No sessions yet. Type a task to start {toolChoiceWords(tools)}.
            </p>
          ) : (
            groups.map((g) => {
              const folderRows = g.sessions.filter((s) => archivable(s, false)).map(asArchiveRow);
              const folderWords = folderArchiveWords(g.name, folderRows);
              return (
              <section key={g.folder} data-testid="code-folder-group" className="mt-2">
                <h3
                  className="group/head flex items-center gap-1.5 px-2 text-[12px] text-zinc-500"
                  title={g.folder}
                  data-testid={`code-folder-head-${folderKey(g.folder)}`}
                  // v1.760.0: drag a folder to the foot of the list to archive
                  // its sessions (working ones stay).
                  draggable={folderRows.length > 0 || undefined}
                  onDragStart={
                    folderRows.length > 0
                      ? (e) => {
                          startRowDrag(e, FOLDER_DRAG_TYPE, g.folder);
                          archDrag.begin({ kind: "folder", name: g.name, rows: folderRows });
                        }
                      : undefined
                  }
                >
                  <FolderOpen size={12} aria-hidden="true" />
                  <span className="min-w-0 flex-1 truncate">{g.name}</span>
                  {folderRows.length > 0 ? (
                    <ArchiveGlowButton
                      small
                      testId={`code-folder-archive-${folderKey(g.folder)}`}
                      label={folderWords.label}
                      title={folderWords.title}
                      disabled={folderRows.every((r) => r.running)}
                      onPress={() => void archiveRows(archivePlan({ kind: "folder", name: g.name, rows: folderRows }).rows, true)}
                      className="[@media(hover:hover)]:opacity-0 [@media(hover:hover)]:group-hover/head:opacity-100 focus-visible:opacity-100"
                    />
                  ) : null}
                  {/* New session on THIS folder (the v1.378.0 rule); the
                      "No folder" group's starts with none (v1.412.0). */}
                  <button
                    type="button"
                    aria-label={g.noFolder ? "New session with no folder" : `New session in ${g.name}`}
                    title={g.noFolder ? "New session with no folder" : `New session in ${g.folder}`}
                    data-testid={g.noFolder ? "code-new-in-no-folder" : `code-new-in-${folderKey(g.folder)}`}
                    onClick={() => {
                      startNew(g.noFolder ? null : g.folder);
                      leaveList();
                    }}
                    className="grid h-5 w-5 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
                  >
                    <Plus size={12} aria-hidden="true" />
                  </button>
                  {g.noFolder ? null : (
                    <FolderDefaultsButton
                      name={g.name}
                      open={defaultsFor === g.folder}
                      onToggle={() => setDefaultsFor((cur) => (cur === g.folder ? null : g.folder))}
                      testId={`code-folder-defaults-${folderKey(g.folder)}`}
                    />
                  )}
                </h3>
                {!g.noFolder && defaultsFor === g.folder ? (
                  <FolderDefaultsPanel
                    folder={g.folder}
                    view="tool"
                    describe={(d: ToolDefaults) =>
                      toolDefaultsWords(d, {
                        tool: (id) => tools?.find((t) => t.id === id)?.label ?? id,
                        model: (tid, id) => tools?.find((t) => t.id === tid)?.models.find((m) => m.id === id)?.label ?? id,
                        mode: (tid, id) => modeLabel(id, tools?.find((t) => t.id === tid) ?? null),
                      })
                    }
                    current={frontDefaults(g.folder)}
                    testId="code-folder-defaults-panel"
                  />
                ) : null}
                <ul className="mt-0.5">{g.sessions.map((s) => row(s, false))}</ul>
                {g.noFolder ? null : savedFor(g.folder)}
              </section>
              );
            })
          )}
          {exporting ? (
            <p role="status" data-testid="code-export-status" className="px-2 pt-2 text-[12px] text-zinc-500">
              {EXPORT_READING}
            </p>
          ) : null}
          {rowNote ? (
            <p role="alert" data-testid="code-row-note" className="px-2 pt-2 text-[12px] text-tone-danger">
              {rowNote}
            </p>
          ) : null}
        </div>
        {/* v1.760.0: while a row or folder is dragged, the one place to drop
            it; after an archive, the note that says where it went. */}
        {archDrag.drag && archDrag.dropProps ? (
          <div className="shrink-0 px-1.5 pb-1">
            <ArchiveDropZone
              testId="code-archive-drop"
              words={dropWords(archDrag.drag, { noun: "session", canStop: false })}
              over={archDrag.over}
              dropProps={archDrag.dropProps}
            />
          </div>
        ) : archNote.note && archNoteWords ? (
          <div className="shrink-0 px-1.5 pb-1">
            <ArchivedNote
              key={archNote.note.at}
              testId="code-archived-note"
              said={archNoteWords.said}
              where={archNoteWords.where}
              onShow={() => {
                archNote.clear();
                setShowArchived(true);
                setRowMenu(null);
                setLanded((k) => k + 1);
              }}
              onBringBack={() => {
                const rows = archNote.note?.rows ?? [];
                archNote.clear();
                void (async () => {
                  for (const r of rows) await unarchive(r.id);
                })();
              }}
              onClose={archNote.clear}
            />
          </div>
        ) : null}
        <div className="shrink-0 px-3 pb-2">
          <button
            type="button"
            data-testid="code-archived-toggle"
            aria-pressed={showArchived}
            onClick={() => {
              setShowArchived((v) => !v);
              setRowMenu(null);
            }}
            {...(archDrag.dropProps && !showArchived ? archDrag.dropProps : {})}
            data-over={archDrag.dropProps && !showArchived && archDrag.over ? "true" : undefined}
            className={`relative flex items-center gap-1 rounded-md text-[11px] hover:text-zinc-300 ${
              archDrag.dropProps && !showArchived ? "archive-drop text-zinc-300" : "text-zinc-600"
            }`}
          >
            <LandedIcon landed={landed} size={11} />
            {showArchived ? "Back to your sessions" : "Archived sessions"}
            <LandedRing landed={landed} testId="code-archived-glow" />
          </button>
        </div>
      </nav>
  );

  const cachedOpenView = useMemo(
    () => (openId ? lruGet(sessionCacheRef.current, openId) ?? null : null),
    [openId],
  );
  const initialOpenDraft = useMemo(() => {
    if (!openId) return null;
    const mem = draftsRef.current.get(openId);
    if (mem) return mem;
    const persisted = readDraft(`code:${openId}`);
    return persisted ? { text: persisted, files: [], attFiles: [] } : null;
  }, [openId]);
  const openListRow = useMemo(
    () => (openId ? sessions?.find((s) => s.id === openId) ?? null : null),
    [openId, sessions],
  );

  return (
    <div data-testid="build-code-view" className="flex flex-col gap-4 lg:flex-row">
      {listSlot ? (active ? createPortal(sessionList, listSlot) : null) : sessionList}

      <section
        aria-label="Session"
        data-testid="code-stage"
        data-code-fit=""
        // v1.769.0: no card around the stage (no border, no fill, no rounded
        // corner), the way Chat › Code's middle has none. The session's own
        // header line and the panes' edge still divide an open session.
        className="min-w-0 flex-1 overflow-hidden"
        style={{ height: "calc(100vh - 12rem - var(--ij-strip-h, 0px))", minHeight: 480 }}
      >
        {creating || !openId ? (
          // v1.412.0: the composer at once — no form first. A folder
          // heading's "+" starts on that folder; New session on none.
          <StartComposer
            key={creating ? `new-${newOn.n}` : "empty"}
            tools={tools}
            toolsError={toolsError}
            modelsGaveUp={modelsGaveUp}
            onRereadModels={rereadModels}
            onPickerOpen={refreshTools}
            onConfigSaved={rereadModels}
            onOpenCliUpdates={openCliUpdates}
            active={active}
            startFolder={creating ? newOn.folder : null}
            workRoot={workRoot}
            startAt={openSessionFolder ?? startFolder}
            onStarted={(s, words, files) => {
              noteChanged(s);
              setFirstFor({ id: s.id, text: words, files: files ?? [] });
              open(s.id);
            }}
          />
        ) : (
          <SessionPane
            key={openId}
            sessionId={openId}
            tools={tools ?? []}
            active={active}
            cachedView={cachedOpenView}
            onCacheView={cacheSessionView}
            initialSessionDraft={initialOpenDraft}
            onDraftChange={saveSessionDraft}
            onPickerOpen={refreshTools}
            onConfigSaved={rereadModels}
            onOpenCliUpdates={openCliUpdates}
            listCliUpdatedFrom={openListRow?.cliUpdatedFrom}
            listCliUpdatedTo={openListRow?.cliUpdatedTo}
            onChanged={noteOpen}
            onOpenedTerminal={onOpenedTerminal}
            onArchived={archivedFromView}
            onUnarchive={unarchive}
            firstMessage={firstFor && firstFor.id === openId ? firstFor.text : null}
            firstFiles={firstFor && firstFor.id === openId ? firstFor.files : null}
            onFirstSent={clearFirst}
            exportSource={exportRef}
            onBranched={branched}
            onOpenSession={open}
            initialDraft={draftFor && draftFor.id === openId ? draftFor : null}
            terminal={terminal}
          />
        )}
      </section>
      <CliUpdatesModal
        open={cliUpdatesOpen}
        onClose={() => setCliUpdatesOpen(false)}
        onOpenedTerminal={handleOpenedUpdateTerminal}
        onRefreshed={handleCliRefreshed}
      />
    </div>
  );
}

export default BuildCodeView;
