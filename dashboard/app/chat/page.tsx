"use client";

// The friendly front door under "Work". Two modes, one thread:
//
// CHAT (default): a DIRECT completion via POST /chat — the full local bubble
// history is sent on every turn and the reply comes back in seconds. Personas
// and file attachments ride along (text is extracted server-side; images go to
// vision). No session machinery at all — multi-turn is just the local array.
// Chat-mode extras: a "+" menu arms up to 6 registry tools (sent as `tools`;
// the reply may report `tools_used`) and typing "/" picks a skill (sent as
// `skill`) — both persist across turns and clear on New chat / thread switch.
//
// AGENT: the original session-based flow, preserved verbatim. The message opens
// (or continues) a real Iron Jarvis session that can use tools. Sending is
// NON-BLOCKING: we POST with wait:false (the agent runs in the background) and
// then show a live "working" bubble that narrates the agent's steps from the
// /events stream. We finalize when the session's `agent.completed` event
// arrives (or, as a fallback when the socket is down, by polling the session
// until its status flips to completed/failed).
//
// PERSISTENCE: every completed turn autosaves the whole bubble array to
// PUT /chat/threads/{id} ("new" creates and returns the real id). A threads
// sidebar lists saved conversations; clicking one loads it back into chat mode.
// Saves are queued through a single promise chain so turns can never race two
// PUTs (the first turn's "new" must resolve to a real id before the second
// save starts, or we'd mint duplicate threads). Threads also carry a `setup`
// snapshot (armed tools/skill/workspace/model) that restores on open — sent
// only once restored or user-changed, so a plain reply never clobbers a stored
// setup with empties. FAILED turns save too (the typed message + any streamed
// partial, marked interrupted) so nothing is lost to navigation, and the
// message returns to the composer for an edit/resend.
//
// Assistant bubbles render MARKDOWN (react-markdown + GFM) with styled code
// blocks (per-block copy button), tables, lists, and links; user bubbles stay
// plain pre-wrapped text.

import dynamic from "next/dynamic";
import {
  memo,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ComponentProps,
  type CSSProperties,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, m } from "framer-motion"; // v1.250.0 (S-08)
import Link from "next/link";
import {
  Archive,
  ArchiveRestore,
  ArrowLeft,
  ArrowUp,
  AudioLines,
  BookmarkPlus,
  Bot,
  Brain,
  Check,
  ChevronDown,
  ChevronRight,
  Blocks,
  Code2,
  Download,
  FileText,
  ExternalLink,
  Folder,
  FolderKanban,
  FolderOpen,
  FolderPen,
  Gauge,
  GitBranch,
  GraduationCap,
  Globe,
  House,
  Loader2,
  MessageSquare,
  Mic,
  MicOff,
  MoreHorizontal,
  PanelRight,
  PanelRightClose,
  PanelRightOpen,
  Paperclip,
  Pencil,
  Pin,
  PinOff,
  PlugZap,
  Plus,
  RefreshCw,
  RotateCcw,
  Save,
  Search,
  Share2,
  ListTree,
  LogIn,
  Sparkles,
  Square,
  SquareTerminal,
  Store,
  Trash2,
  Volume2,
  VolumeX,
  Wrench,
  X,
  MonitorUp,
} from "lucide-react";
import { get, post, put, del, ApiError, API_BASE, ijToken } from "@/lib/api";
import { onPhoneDoor } from "@/lib/phoneDoor";
import { Modal, hasOpenModal } from "@/components/Modal";
import {
  CUSTOM_TOOLS_RELOADED_EVENT,
  decodeOfficeAudit,
  getPhoneSessionDeliverables,
  officeAuditToCheckedMark,
  phoneDeliverableDownloadUrl,
  type PhoneSessionDeliverablesResponse,
} from "@/lib/v1806Client";
import {
  TOOL_LIST_CAP,
  groupChatTools,
  type ToolCategory,
  type ToolOption,
} from "@/lib/chatToolGroups";
import { deleteArmedWords } from "@/lib/deleteWords";
import {
  ARCHIVED_THREADS_PATH,
  archiveChat,
  stillRunningNote,
  unarchiveChat,
} from "@/lib/archiveChat";
import { cacheDrop, cachedGet, cacheSet } from "@/lib/apiCache";
import { CommThreadBanner, SIDEBAR_CHAT_WORDS, isSidebarChat } from "@/components/chat/CommThreadBanner";
import {
  CompactionCard,
  CompactionChip,
  type CompactionInfo,
} from "@/components/chat/CompactionCard";
import {
  WorkflowDraftCard,
  WorkflowRunChip,
} from "@/components/chat/WorkflowDraftCard";
import { ReportLine } from "@/components/chat/ReportLine";
import { type ReportFrom, reportRequestLabel } from "@/lib/reports";
// The chat as the @-agent panel route reads it (a report labelled, 39-a).
import { panelHistoryOf } from "@/lib/panelHistory";
import type { RunResult } from "@/components/chat/RunResultCard";
import { CopyIconButton, Markdown, MemoMarkdown } from "@/components/Markdown";
import {
  OPEN_PLACE_EVENT,
  OPEN_WORKING_EVENT,
  placeKey,
  withoutPlaceLinks,
  type SourceAt,
  type SourceMark,
} from "@/lib/sourceLink";
import { HowWorkedOut } from "@/components/chat/HowWorkedOut";
import { AttachmentThumb, MediaGroup } from "@/components/MediaLightbox";
import { isThumbImage } from "@/lib/mediaLightbox";
import {
  TurnReceipt,
  receiptWantsAttention,
  type TurnAdapted,
  type TurnRoute,
} from "@/components/chat/TurnReceipt";
// v1.355.0 (G55, G64): what happened around the answer — older messages left
// out to fit, the cards the user allowed (whitelisted, both lanes).
import {
  decodeApproved,
  decodeRefit,
  type ApprovedCall,
  type TurnRefit,
} from "@/lib/turnRecovery";
// v1.355.0 (G62): an agent's line in the chat gets a receipt and, while a
// remote is still working, its age.
import { isNoReplyBack, lineAt, panelAskedAt, panelWaiting } from "@/lib/panelReceipt";
import { PANEL_ERROR_LABEL, PANEL_STOPPED_LINE, panelKindWords, panelRoundEnded } from "@/lib/panelWords";
import { PanelReplyLine, PanelWaiting } from "@/components/chat/PanelReceipt";
// v1.355.0 (G29): the press beside a failed turn.
import {
  DETAILS_WORDS,
  DRAFT_BACK_WORDS,
  KEY_LINK_HREF,
  KEY_LINK_WORDS,
  NEW_CHAT_WORDS,
  failureAction,
  failureFacts,
  isRefusal,
  signInLabel,
} from "@/lib/failureActions";
import { codeParts, paneHref, useCliSignIn } from "@/lib/cliSignIn";
import { WorkLine, WorkRow } from "@/components/chat/WorkLine";
import { LiveActivity } from "@/components/chat/LiveActivity";
import { ReplyChanges } from "@/components/chat/ReplyChanges";
import { cardsRevision, replyTurnAsk, turnWindow } from "@/lib/turnChanges";
import { FollowupChips } from "@/components/chat/FollowupChips";
const DockAsk = dynamic(
  () => import("@/components/chat/DockAsk").then((m) => ({ default: m.DockAsk })),
  { ssr: false },
);
import type { UseExtension } from "@/components/chat/ApprovalCard";
import { collectDockAsks, dockAskKeyHint, escAnswersCard } from "@/lib/dockAsk";
import { askWhyOf } from "@/lib/askWhy";
const PackPromptForm = dynamic(
  () => import("@/components/chat/PackPromptForm").then((m) => ({ default: m.PackPromptForm })),
  { ssr: false },
);
import {
  answerElicitation,
  decideSampling,
  decodeResourceReceipts,
  fetchPackPrompts,
  fetchPackResources,
  outcomeWords,
  type PackPrompt,
  type PackResource,
  type ResourceReceipt,
} from "@/lib/mcpInteract";
import { decodeFolderRules, decodeThreadRefs, type ThreadRefReceipt } from "@/lib/turnReads";
import { decodeBrainReceipt, type BrainReceipt } from "@/lib/brainProfiles";
import { ChatBrainLine } from "@/components/chat/ChatBrainLine";
import {
  CHAT_REFS_FULL_NOTE,
  CHAT_REFS_MAX,
  addChatRef,
  chatRefIds,
  useChatRefSearch,
  visibleChatRefRows,
  type ChatRefPick,
} from "@/lib/chatRefs";
import {
  AT_FILES_ROWS_MAX,
  entryWhere,
  matchProjectEntries,
  sameFolderPath,
  useProjectFiles,
  type ProjectEntry,
} from "@/lib/atMenuFiles";
import { atAgentName } from "@/lib/atMenuRows";
import { chatRefRowParts } from "@/lib/chatRefsRows";
import { fetchFollowups } from "@/lib/followups";
import { useLiveThinking } from "@/lib/liveThinking";
import { DoorsStrip, decodeDoors, type Door } from "@/components/chat/DoorsStrip";
import {
  CODING_OFFER_HREF,
  isCodingOffer,
  requestBefore,
  stageCodingStart,
  startCodingFromDoor,
} from "@/lib/codingStart";
import { announceChatViewLink } from "@/lib/chatSurface";
import { startMissionFromDoor } from "@/lib/missionStart";
// Idea 39 (39-b): "Start it here" and the live card it leaves in the chat.
const LiveRunCard = dynamic(
  () => import("@/components/chat/LiveRunCard").then((m) => ({ default: m.LiveRunCard })),
  { ssr: false },
);
import {
  codingStartBody,
  decodeLiveRun,
  liveResultBelow,
  objectiveStartBody,
  reportKeysOf,
} from "@/lib/liveRun";
import { LocalOnlyOffer } from "@/components/chat/LocalOnlyOffer";
const InFrontStrip = dynamic(
  () => import("@/components/chat/InFrontStrip").then((m) => ({ default: m.InFrontStrip })),
  { ssr: false },
);
import { excelNowForSend } from "@/lib/excelNow";
import { officeNowForSend } from "@/lib/officeNow";
import { canvasForSend, isCanvasFile } from "@/lib/canvasSelection";
const PreferenceSuggestion = dynamic(
  () => import("@/components/chat/PreferenceSuggestion").then((m) => ({ default: m.PreferenceSuggestion })),
  { ssr: false },
);
// Next leaps 15-a: "From memory" — what the reply was given from memory.
import { MemoryUsed, MemoryUsedHidden } from "@/components/chat/MemoryUsed";
import { linkMinutes, minutesOf } from "@/lib/meetingMinutes";
import { CheckedWithDoubleCheck } from "@/components/chat/DoubleCheck";
import { checkedForSave, decodeChecked, RESULT_WORDS, type CheckedResult } from "@/lib/checked";
import { decodeDoubleCheck, doubleCheckForSave } from "@/lib/doubleCheck";
import {
  decodeMemoryUsed,
  decodePopupMode,
  decodeUsedMore,
  itemKey,
  opensByItself,
  type MemoryUsedItem,
  type PopupMode,
} from "@/lib/memoryUsed";
// v1.499.0 (leap 3, Phase 3): "Is Hartleys a client?" under one reply.
import { ClientQuestion } from "@/components/chat/ClientQuestion";
import { ReviewLine } from "@/components/chat/ReviewLine";
import { decodeReviewLine } from "@/lib/reviewLine";
// 03-b: a suggestion Iron Jarvis noticed in this folder's work, under one reply.
const WorkNotice = dynamic(
  () => import("@/components/chat/WorkNotice").then((m) => ({ default: m.WorkNotice })),
  { ssr: false },
);
import { RepeatLine } from "@/components/chat/RepeatLine";
import { PeerQuestion } from "@/components/chat/PeerQuestion";
import {
  applySettledPeerQuestions,
  decodePeerQuestion,
  type ChatPeerQuestion,
  type SettledPeerQuestions,
} from "@/lib/peerQuestion";
import {
  applySettledNotices,
  decodeWorkNotice,
  type ChatWorkNotice,
  type SettledWorkNotices,
} from "@/lib/workNotice";
import {
  applySettledRepeatLines,
  decodeRepeatLine,
  type ChatRepeatLine,
  type SettledRepeatLines,
} from "@/lib/repeatLine";
import {
  applySettledQuestions,
  decodeClientQuestion,
  rememberClientAnswer,
  type ChatClientQuestion,
  type SettledClientQuestions,
} from "@/lib/clients";
import { ReplyRating, type ReplyRatingValue } from "@/components/chat/ReplyRating";
const ConfigCards = dynamic(
  () => import("@/components/chat/ConfigCards").then((m) => ({ default: m.ConfigCards })),
  { ssr: false },
);
import { SecretPasteNotice } from "@/components/chat/SecretPasteNotice";
import {
  applySettledCards,
  cardId,
  decodeConfigCards,
  looksLikeSecret,
  type ConfigCard,
} from "@/lib/configCards";
import type { StackScope } from "@/lib/stackPlan";
import { desktopPathOf, isRecordingName } from "@/lib/recording";
import {
  appConnectIds,
  connectedOf,
  connectorIdOf,
  continueText,
  taskBefore,
  withAppConnected,
  withConnectors,
  type AppSecretCard,
} from "@/lib/appConnect";
// Readiness 12B (G05): a chat page that leaves the screen says so.
import { leaveTurn, newViewerId, noteNotShowing, noteShowing, windowShown } from "@/lib/chatAway";
// Readiness 12B (G15): an app connected SOMEWHERE ELSE lets the work go on.
import { connectOffer, nowConnected, type ConnectedNow } from "@/lib/connectedElsewhere";
import { ConnectedElsewhere } from "@/components/chat/ConnectedElsewhere";
import { ChatNextStepBox } from "@/components/chat/NextStepBox";
import { chatNextStep, chatReplyFacts } from "@/lib/nextStep";
import { getDeviceId } from "@/lib/device";
import { NEW_CHAT_EVENT, closeChatSlot, useChatSlot } from "@/lib/sidebarSlot";
import { ChatCodeSurface } from "@/components/chat/ChatCodeSurface";
import {
  applySettled,
  decodeSuggestion,
  type ChatSuggestion,
} from "@/lib/preferences";
import { NewChatSuggestions, NEW_CHAT_SUGGESTIONS } from "@/components/chat/NewChatSuggestions";
import {
  ArtifactsRail,
  confirmUndoPrompt,
  joinUndoByPath,
  normalizeFsPath,
  revertedActionIds,
  type UndoRowLike,
} from "@/components/chat/ArtifactsRail";
import { PreflightNote } from "@/components/chat/PreflightNote";
// v1.450.0 (Wave D, item 37): the Undo's question is the page's own, never
// the browser's confirm().
import { PageQuestion, usePageQuestion } from "@/components/PageQuestion";
import { SEND_NEEDS_WORDS, whyDisabled } from "@/lib/whyDisabled";
import {
  FOLDED_BOX_PX,
  SHOWN_BOX_SHARE,
  SHOW_LESS_WORDS,
  STEER_PLACEHOLDER_NARROW,
  STEER_PLACEHOLDER_WIDE,
  foldWords,
  foldsAt,
  lineCount,
  showAllWords,
} from "@/lib/composerFold";
import { HomeLine } from "@/components/chat/HomeLine";
import { ChatMoreMenu } from "@/components/chat/ChatMoreMenu";
const SendToComputer = dynamic(
  () => import("@/components/chat/SendToComputer").then((m) => ({ default: m.SendToComputer })),
  { ssr: false },
);
import {
  cardTitle,
  computersThatTakeChats,
  decodeHandedFrom,
  decodeHandedTo,
  handedFromLabel,
  handedRequestContent,
  handedToWords,
  hint as handOverHint,
  CANCEL as HAND_OVER_CANCEL,
  SEND_HERE,
  sendToLabel,
  splitAskWords,
  workingHandOver,
} from "@/lib/handOver";
import { decodePeers } from "@/lib/otherComputers";
import { ChatUsageLine } from "@/components/chat/ChatUsageLine";
import { ChatFilling } from "@/components/chat/ChatFilling";
import { FILLING_TITLE, fillingMeterLabel, overWords } from "@/lib/chatFilling";
const ProjectDrawer = dynamic(
  () => import("@/components/chat/ProjectDrawer").then((m) => ({ default: m.ProjectDrawer })),
  { ssr: false },
);
import { ChatFolderChip } from "@/components/chat/ChatFolderChip";
import { FolderChip, useFolderPicker } from "@/components/folders/FolderChip";
// Next leaps 04-a (build-out plan R2.1): the card when a new chat's folder is picked.
const ChatPickUpCard = dynamic(
  () => import("@/components/work/PickUpCard").then((m) => ({ default: m.ChatPickUpCard })),
  { ssr: false },
);
import {
  COMPARE_SENTENCE,
  CONTINUE_ASK_MS,
  CONTINUE_SENTENCE,
  PICK_ITEM_SENTENCE,
  PICK_UP_IN_PROJECT,
  continuedItemTitle,
  continuedTitle,
  folderNoteKey,
  takeContinueAsk,
  type ContinueAsk,
} from "@/lib/pickUp";
import {
  CHAT_NO_FOLDER_TITLE,
  CLEAR_CHAT_FOLDER_TITLE,
  chatFolderTitle,
  checkChatFolder,
  insideFolder,
  pickLeavesProject,
} from "@/lib/chatFolder";
import {
  PANEL_GHOST,
  PANEL_SELECT,
  PanelSection,
  PanelTabs,
  useOpenTerminal,
} from "@/components/chat/ProjectPanelParts";
// v1.443.0 (ease-of-use review item 2): the way out of the demo after the
// first message (ModelSuggestChip rides inside it), and the new chat's doors
// answering the strip's / model menu's "Connect a model".
import { DemoConnectChoice, HeroConnectAnchor } from "@/components/chat/DemoConnectChoice";
import { openConnect } from "@/lib/demoExit";
import {
  AppsLine,
  ChosenLine,
  MachineLine,
  NextStepLine,
  decodeHomeReadiness,
  type HomeReadiness,
} from "@/components/chat/HomeReadiness";
import { PermissionChip } from "@/components/chat/PermissionChip";
import { asPermissionMode, type PermissionMode } from "@/lib/permissionLevels";
import { readDeviceApproval, writeDeviceApproval } from "@/lib/approvalDefault";
// v1.433.0 (D1): the persona and Auto tools rows of this device, both ways.
import {
  AUTO_TOOLS_STORAGE_KEY,
  DEVICE_AUTO_TOOLS_KEY,
  DEVICE_PERSONA_KEY,
  PERSONA_STORAGE_KEY,
  onDeviceSetting,
  writeDeviceSetting,
} from "@/lib/deviceSettings";
import {
  COMPOSER_CARD_EDGE,
  COMPOSER_ICON_BUTTON,
  composerChipClass,
  composerKeyHint,
  fitIconChip,
  fitShows,
  fitWords,
  iconOnlyTitle,
  toolsChipWords,
} from "@/lib/composerChips";
import { CHAT_FIT_ORDER, fitStepOn, useToolbarFit, type FitStep } from "@/lib/toolbarFit";
import { scrollToLatest, useRepinOnGrowth } from "@/lib/transcriptRepin";
import type { BatchPreview } from "@/components/chat/BatchSuggestCard";
import { CHAT_EXAMPLES, pickExamples } from "@/components/chat/examples";
import { stepLabel } from "@/components/chat/stepLabel";
import { useProviderHealth } from "@/lib/useProviderHealth";
import { useDaemon } from "@/lib/daemon";
import { needsConnect } from "@/lib/onboarding";
import type { WorkflowDraft, WorkflowRun } from "@/lib/types";
import type { IJEvent, ModelOption, SessionView, TurnUsage } from "@/lib/types";
import { turnUsageFrom } from "@/lib/types";
import { slashTokenAt, tokenAt, spliceToken } from "@/lib/slash";
import { anyComposerMenuOpen, atMenuOpen, slashMenuOpen } from "@/lib/composerMenus";
import { JumpToLatest } from "@/components/chat/JumpToLatest";

/** An agent reachable with "@" from chat (GET /agents/mentionable). */
interface MentionableAgent {
  mention: string;
  name: string;
  kind: "builtin" | "dynamic" | "remote" | string;
  source: string;
  description: string;
  healthy: boolean;
  delegable: boolean;
}

/** One agent's turn in a panel round (POST /chat/panel). */
interface PanelEntry {
  who: string;
  role?: string;
  source?: string;
  content: string;
  /** The daemon's own record of the failure (raw; the Agents page keeps it). */
  error?: boolean | string;
  /** v1.420.0 (C6.4): WHY the seat could not answer, in plain words
   *  (agents/threads.seat_error_words): the line's content when it failed. */
  error_words?: string;
  at?: string;
  /** v1.285.0: a remote that TOOK the task to answer later (202). */
  pending?: boolean;
}
/** What POST /chat/panel answers (v1.284.0): a ROUND (`mode: "panel"`), or a
 *  HAND-OFF (`mode: "session"`) when one local agent was asked for work a
 *  panel seat cannot do — the page then opens the same tooled session a chat
 *  escalation opens, naming `target`. An older daemon answers with no `mode`,
 *  which reads as a round. */
interface PanelResponse {
  mode?: "panel" | "session";
  thread_id?: string;
  entries?: PanelEntry[];
  spoke?: string[];
  skipped?: string[];
  unknown_mentions?: string[];
  /** Session mode: the roster target ("builder", "custom:<slug>") and the
   *  participant key the reply bubble is attributed to. */
  target?: string;
  who?: string;
  reason?: string;
  tools?: string[];
  /** Panel mode: how much of the chat the speakers were shown (honesty). */
  context?: { chat_messages?: number; chat_dropped?: number };
  /** v1.345.0: the daemon APPENDED the round's replies to the saved chat
   *  named by `thread_id` before answering, and this is the chat's new
   *  version stamp. The page then re-reads the chat instead of saving its
   *  own copy of the round. An older daemon answers neither. */
  appended?: boolean;
  updated_at?: string | null;
  /** v1.420.0 (C6.4): Stop ended the round before it answered. */
  stopped?: boolean;
}
import { useEvents } from "@/lib/useEvents";
import { CHAT_EVENT_TYPES } from "@/components/chat/chatEventTypes";
import { fillWords, trimmedWords, windowKnownOf } from "@/lib/contextWords";
import { useDictation } from "@/lib/useDictation";
import { useTTS } from "@/lib/useTTS";
import { useTalkOver } from "@/lib/useTalkOver";
import {
  useChatStream,
  StreamError,
  type ToolCard,
  type ContextUsage,
  useLiveText,
  type UseChatStream,
  type PrepStep,
  type PriorToolResult,
} from "@/lib/useChatStream";
import {
  answeringTurn,
  hasReplyFor,
  lookupTurn,
  mergeByTurn,
  mintTurnId,
  stampQuestion,
} from "@/lib/turnRejoin";
import { postFailureFields, turnErrorTechnical, turnErrorText } from "@/lib/failureLine";
import { couldnt, failureOf, type FailureLike } from "@/lib/loadFailed";
import { isFailedMediaLine, MEDIA_RETRY_GONE, MEDIA_TRY_AGAIN, mediaRetryText } from "@/lib/mediaRetry";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { replyLiveWords } from "@/lib/replyLive";
import { adoptDaemonLines, daemonLineFor, panelWorkingLabel, threadIsNewer } from "@/lib/chatReread";
// 48-a: scroll back in a chat — its earlier messages, never part of `messages`.
import { OlderMessages } from "@/components/chat/OlderMessages";
import {
  OLDER_WORDS,
  decodeOlderPage,
  gapRetry,
  gapToFill,
  hasEarlier,
  holdsAt,
  landAt,
  landingFor,
  landingSpan,
  laterLoading,
  laterSpan,
  olderCount,
  olderFailed,
  olderLoading,
  olderPagePath,
  olderStart,
  withEarlierPage,
  withLanding,
  withLaterPage,
  withRowsBetween,
  withTotal,
  type OlderPage,
  type OlderState,
} from "@/lib/olderMessages";
import { settledSplit } from "@/lib/streamSplit";
import { useModels } from "@/lib/useModels";
import {
  createComposerStore,
  useComposer,
  type ComposerStore,
} from "@/lib/composerStore";
import { clearDraft, readDraft, writeDraft } from "@/lib/chatDrafts";
import { CHAT_THREAD_EVENT, atOfEvent, threadOfEvent } from "@/lib/chatThreadLink";
import { USE_MODEL_EVENT, USE_MODEL_PARAM, takeModelPick } from "@/lib/modelTry";
import { CONTINUE_PROMPT, mergeContinuation } from "@/lib/continueReply";
import { canRetryWithDefault, providerTrouble } from "@/lib/providerFallback";
import {
  LOCAL_ONLY_MENU_ROW,
  LOCAL_ONLY_MODEL_MENU_LINE,
  LOCAL_ONLY_TITLE_OFF,
  localOnlyOnTitle,
  localOnlyHeldTitle,
  localOnlyHolds,
  cloudAskFor,
  cloudModelName,
  firstModelFor,
  localOnlyRefusalFrom,
  readLocalOnlyDefault,
  turnModel,
  writeLocalOnlyDefault,
  type CloudAsk,
  type LocalOnlyRefusal,
} from "@/lib/localOnly";
import { localOnlyAfterUndo, localOnlyFromCards, localOnlyFromTools, newChatLocalOnly } from "@/lib/localOnlyChat";
import { CALM_GHOST_BTN, RetryTurnButton } from "@/components/chat/RetryTurnButton";
import { readRecentModels } from "@/lib/recentModels";
import { reasoningDefaultOf } from "@/lib/reasoningChip";
import {
  EffortChip,
  ModelMenu,
  REASONING_LEVELS,
  ReasoningChip,
  modelTriggerOf,
  splitChoice,
} from "@/components/chat/ModelMenu";
import { effortBase, effortGroupOf, effortOf, withEffort } from "@/lib/effortVariants";
import {
  accountAfterPick,
  accountForTurn,
  chatAccountsFor,
  readChatAccounts,
  type ChatAccountPick,
} from "@/lib/chatAccount";
import type { AccountsView } from "@/lib/buildAccounts";
// v1.356.0 (G75): the chat's controls in plain words, one place.
import {
  ARMED_TOOLS_RUN_UNASKED,
  COMPACTION_NOT_NOW_TITLE,
  COMPACTION_OFFER_BUTTON,
  COMPACTION_OFFER_WORDS,
  armedToolWords,
  turnOffToolLabel,
  webSwitchTitle,
  workingFolderTitle,
} from "@/lib/chatControlWords";
import { answeredModelName as answeredModelNameFor } from "@/lib/answeredModel";
import { QuietNote, TurnClock } from "@/components/chat/TurnClock";
// v1.349.0 (lane B2): the helper-agent row (live + settled) and its facts.
import { AgentRunLive, AgentRunSettled, HandOffLine } from "@/components/chat/AgentRunRow";
// v1.352.0 (G19): what a settled run did, inside that row's opened body.
import { AgentRunReceipt } from "@/components/chat/AgentRunReceipt";
// v1.358.0 (lane 8C): one receipt per helper-agent run (the settled row
// carries it; the reply under it draws no second copy).
import { pairRunReceipts } from "@/lib/runReceipt";
import {
  agentPhrase,
  handOffFor,
  handOffSentence,
  readAgentRun,
  remoteName,
  KEEP_GOING_MESSAGE,
  settleHandOff,
  settledRunName,
  stampMs,
  stopHandOff,
  stoppedAtStepLimit,
  type AgentRunStamp,
} from "@/lib/agentRun";
// v1.350.0 (lane C1): the live plan checklist in that row.
import { readSessionPlan, useLivePlan } from "@/components/chat/PlanChecklist";
import { settlePlan, type PlanView } from "@/lib/planChecklist";
// v1.350.0 (integrate): the plan approval's tool name (lane C2's ask).
import { PLAN_TOOL } from "@/lib/toolWords";
import type { StepDetail } from "@/lib/stepDetail";
import { branchInfo, forkTail, switchBranch, type BranchSet } from "@/lib/branches";
import { BranchPicker } from "@/components/chat/BranchPicker";
import { REPLY_ACTION_BTN, REPLY_ACTION_SQUARE } from "@/components/chat/replyActions";
import { ReplyFixRequest } from "@/components/chat/ReplyFixRequest";
import { SaveAsSkillButton } from "@/components/chat/SaveAsSkillButton";
import { QuoteSelection } from "@/components/chat/QuoteSelection";
import { RegenerateMenu } from "@/components/chat/RegenerateMenu";
import { insertQuote, quoteBlock } from "@/lib/quote";
import { takePageContext, type PageContext } from "@/lib/pageContext";
import { useRunStream, type UseRunStream } from "@/lib/useRunStream";
import { useVisibleInterval } from "@/lib/useVisibleInterval";

const ConversationMap = dynamic(
  () => import("@/components/chat/ConversationMap").then((m) => ({ default: m.ConversationMap })),
  { ssr: false },
);
import ThreadGroups, { GROUP_LIMIT, ShowOlderChats, ThreadSnippet } from "@/components/chat/ThreadGroups";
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
  CHAT_ARCHIVE_TITLE,
  CHAT_DRAG_TYPE,
  archivedNoteWords,
  dropWords,
  type ArchiveDrag,
  type ArchiveRow,
} from "@/lib/harnessArchive";
import {
  CHAT_SEARCH_FALLBACK_WORDS,
  fetchOlderThreads,
  filterTitles,
  mayShowOlder,
  noOlderPages,
  olderCursor,
  refreshChatProjects,
  useChatProjects,
  useChatSearch,
  withFreshFirstPage,
  withOlderPage,
  type ChatSearchRow,
  type OlderPages,
} from "@/lib/chatList";
import ThreadRailFilter from "@/components/chat/ThreadRailFilter";
import { formatAge, markViewed, readLastViewed, threadStatuses } from "@/lib/threadStatus";
import { AT_MENU_ROOMY_PX, squeezedLeadRows, useAtMenuFit } from "@/lib/chatRefsMenuFit";
import { useThreadListPoll } from "@/lib/threadListPoll";
import { appendDictation } from "@/components/VoiceInput";
import { ErrorNote, LoaderInline, OfflineHint } from "@/components/ui";
// v1.354.0 (G20): the run phase words, shared with the run's own page.
import { phaseLabel } from "@/lib/stepWords";
// v1.354.0 (G30/G31): the app's own words for an outage, and the reconnect
// edge alone (lib/daemonEpoch, never the whole /health context).
import { OFFLINE_WORDS } from "@/lib/offlineWords";
import { PACK_OFF_IN_CHAT_LINE, PACK_OFF_WORD } from "@/lib/extensionWords";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { QUICK_ASK_PARAM, takeQuickAskTurn, type QuickAskTurn } from "@/lib/chatAsk";
import {
  canStartNewQuestion,
  CompactChatContext,
  doorToMainWindow,
  isAnswerWindow,
  startNewQuestion,
  takeMainWindowFile,
  toMainWindow,
  useAnswerWindow,
  useQuickTurnReport,
} from "@/lib/quickAnswer";
import { isSpokenTurn, QUICK_LISTEN_PARAM, useQuickListen, wantsListen, type SpokenTurn } from "@/lib/quickListen";
import { TalkKeyOffer } from "@/components/chat/TalkKeyOffer";
import { QuickAskHeader } from "@/components/chat/QuickAskHeader";
import { ModuleTitle } from "@/components/PageHeader";
import { PageShell, Reveal } from "@/components/motion";

/** What the module is, said once (v1.215.0). Shown behind the title in the
 *  thread rail — see `ModuleTitle`. It absorbs the standing blurb that used to
 *  sit under the page header ("Answers come back in seconds… Attach files or
 *  drop them anywhere on the page"): that sentence earned its line on a user's
 *  first visit and cost one on every visit after, which is the whole reason
 *  this module's chrome is being taken down. The drop affordance it named is
 *  not lost — the card draws a dashed drop target the moment a file is over
 *  it, which says the same thing at the moment it matters. */
const CHAT_HINT =
  "Talk to Iron Jarvis. Ask anything. Quick answers come straight back, and " +
  "work that needs files, tools or several steps just gets done. Attach files, " +
  "or drop them anywhere on the page.";
import type { ProjectSurfaceView } from "@/components/project/ProjectSurfaces";
import {
  SourcesRow,
  WEB_TOOLS,
  extractWebSources,
  type ChatSource,
} from "@/components/chat/SourcesRow";
import { WorkHistoryRow } from "@/components/chat/WorkHistoryRow";
import { decodeWorkRows, extractWorkRows, type WorkHistoryRowData } from "@/lib/workHistory";
const MeaningSearchOffer = dynamic(
  () => import("@/components/memory/MeaningSearch").then((m) => ({ default: m.MeaningSearchOffer })),
  { ssr: false },
);
import { extractMeaningOffer } from "@/lib/meaningSearch";

/* v1.258.0 (S-03): six panels the chat route used to download before first
 * paint. Every one renders only behind a state gate that is false on open —
 * a project board, a folder-batch card, the knowledge rail, the share dialog,
 * a run-result card and the goal offer — so deferring them changes nothing a
 * user sees. ProjectSurfaces is the big one: it statically imports KanbanBoard,
 * the only path pulling dnd-kit (43.6 KiB) onto this route.
 *
 * NOT deferred, deliberately: CompactionCard and WorkflowDraftCard. Each shares
 * a module with a chip the page renders anyway (CompactionChip, WorkflowRunChip),
 * and bundling is per-module — the code would ship regardless and the change
 * would look like progress while moving nothing.
 *
 * `{ ssr: false }` with no `loading`, matching components/Overlays.tsx: there is
 * nothing to show until the gate opens.
 */
const KnowledgePanel = dynamic(
  () =>
    import("@/components/project/KnowledgePanel").then((m) => ({
      default: m.KnowledgePanel,
    })),
  { ssr: false },
);
const ShareChatDialog = dynamic(
  () =>
    import("@/components/chat/ShareChatDialog").then((m) => ({
      default: m.ShareChatDialog,
    })),
  { ssr: false },
);
// v1.328.0 (calm chat W3-3): shown only when an archive finds the chat still
// working, so its code arrives with it.
const ArchiveChatDialog = dynamic(
  () =>
    import("@/components/chat/ArchiveChatDialog").then((m) => ({
      default: m.ArchiveChatDialog,
    })),
  { ssr: false },
);
// The heaviest single win on this route: ProjectSurfaces statically imports
// KanbanBoard, which is the only thing pulling dnd-kit (chunk 6284, 43.6 KiB
// measured) onto /chat. Nothing else on the page reaches either.
const ProjectSurface = dynamic(
  () =>
    import("@/components/project/ProjectSurfaces").then((m) => ({
      default: m.ProjectSurface,
    })),
  { ssr: false },
);
const BatchSuggestCard = dynamic(
  () =>
    import("@/components/chat/BatchSuggestCard").then((m) => ({
      default: m.BatchSuggestCard,
    })),
  { ssr: false },
);
const RunResultCard = dynamic(
  () =>
    import("@/components/chat/RunResultCard").then((m) => ({
      default: m.RunResultCard,
    })),
  { ssr: false },
);
const GoalBirth = dynamic(
  () =>
    import("@/components/chat/GoalContractCard").then((m) => ({
      default: m.GoalBirth,
    })),
  { ssr: false },
);
/* v1.311.0: three more panels that render only after a click — the file
 * preview (a file chip or a generated document), the workspace's files list,
 * and the folder tree that picks it (the workspace panel is closed by
 * default). With the e-mail composer (deferred inside DraftCard) the finding
 * measured ~62 kB of raw JS every chat visit parsed for nothing. Checked
 * against the v1.258.0 rule first: the page imports ONLY the component from
 * each module, and no other module on this route value-imports any of the
 * three (DocPreview's helpers have no importers outside the file), so the
 * modules really leave the route. The fourth, the e-mail composer, is
 * deferred inside DraftCard. */
const DocPreview = dynamic(
  () =>
    import("@/components/chat/DocPreview").then((m) => ({
      default: m.DocPreview,
    })),
  { ssr: false },
);
/* Next leaps 34-a: the canvas, a .docx or .md beside the chat that the user
 * selects in (only after a file is opened, like the preview above). */
const DocCanvas = dynamic(
  () =>
    import("@/components/canvas/DocCanvas").then((m) => ({
      default: m.DocCanvas,
    })),
  { ssr: false },
);
const FilesPanel = dynamic(
  () =>
    import("@/components/terminal/FilesPanel").then((m) => ({
      default: m.FilesPanel,
    })),
  { ssr: false },
);
const DirectoryTree = dynamic(
  () =>
    import("@/components/terminal/DirectoryTree").then((m) => ({
      default: m.DirectoryTree,
    })),
  { ssr: false },
);
/* v1.310.0 (wave 2, demo-mode-chat-nonsense): the shared connect doors, shown
 * in the EMPTY state only while no real model answers (or the default is still
 * the offline demo). Deferred like the panels above: once a model is chosen the
 * gate is false on every open, so the route need not carry the doors. */
const ConnectDoors = dynamic(
  () =>
    import("@/components/onboarding/ConnectDoors").then((m) => ({
      default: m.ConnectDoors,
    })),
  { ssr: false },
);

/** One pending ask of an escalated run (v1.227.0) — folded from
 *  approval.requested/approval.resolved events, one ApprovalCard each. */
interface SessionAsk {
  id: string;
  tool: string;
  args?: Record<string, unknown>;
  /** v1.247.0: a batched ask (count > 1) and the daemon's wait (0 = until
   *  answered) — read off the approval.requested payload or the listing. */
  count?: number;
  examples?: Record<string, unknown>[];
  timeoutS?: number;
  /** v1.350.0: an ask answered once or declined, nothing wider (the plan
   *  approval's `once_only`), so its card offers no conversation answer. */
  onceOnly?: boolean;
  /** v1.352.0 (G25): can the action be undone (the ask's own verdict, off
   *  the event or the listing)? Absent when the daemon did not say. */
  reversible?: boolean;
  /** v1.455.0 (Wave F, item 13): why it asks and who, when the daemon says. */
  why?: string;
  asker?: "model" | "iron_jarvis";
}

interface ChatMessage {
  role: "user" | "assistant";
  content: string;
  /** v1.402.0 (the autonomy metrics): on a reply, how many Continue presses
   *  it took to finish (lib/continueReply `mergeContinuation` counts them). */
  continuedPresses?: number;
  /** v1.324.0: what the user attached from their apps ("@"), and — on the
   *  reply — whether each one could be read. */
  appResources?: ResourceReceipt[];
  /** v1.278.0: a note the user sent MID-TURN that the turn read at a round
   *  boundary — kept as a user message because the model saw it as one. */
  steer?: boolean;
  /** v1.282.0: the preference sentences this turn kept (the receipt says them). */
  remembered?: string[];
  /** v1.320.0: the user's 👍 / 👎 on this reply (and what to change), so a
   *  reopened chat shows the answer instead of asking again. */
  rating?: ReplyRatingValue;
  /** v1.305.0: a repeated correction the daemon proposes keeping — the quiet
   *  line under the receipt. `state` records the user's answer, so a reload
   *  renders "Remembered: …" (or "won't suggest again"), never the ask. */
  suggestion?: ChatSuggestion;
  /** v1.499.0 (leap 3, Phase 3): a name Iron Jarvis keeps seeing in this
   *  chat's folders, asked under the reply ("Is Hartleys a client?", the
   *  daemon's `client_question`). `state` records the owner's answer, so a
   *  reopened chat shows the answer, never the question again. */
  clientQuestion?: ChatClientQuestion;
  /** 17-b: "3 suggestions from last night. Open Improvements" (the daemon's
   *  `review_line`, claimed once for this reply; lib/reviewLine decodes it).
   *  Saved on the message, so a reopened chat shows it again. */
  reviewLine?: unknown;
  /** 03-b: a suggestion Iron Jarvis noticed in this folder's work (the
   *  daemon's `work_notice`, claimed once for this reply; lib/workNotice
   *  decodes it). `state` records the owner's answer, so a reopened chat
   *  shows the answer, never the question again. */
  workNotice?: unknown;
  /** Next leaps 19-c: "This is the third time you've done this" (the
   *  daemon's `repeat_line`, claimed once for this kind of task;
   *  lib/repeatLine decodes it). `state` records the owner's answer. */
  repeatLine?: unknown;
  /** Next leaps 41-b: a paired computer's question about a task this one
   *  sent it ({peer, id, session, state, choices, until?, answer?, words?};
   *  lib/peerQuestion decodes it). The daemon writes it and settles it;
   *  `state` records the answer, so a reopened chat shows the answer, never
   *  the box again. */
  peerQuestion?: unknown;
  /** Next leaps 41-c: this chat was sent to another computer
   *  ({peer, id, state, at?, backAt?}; lib/handOver decodes it). The daemon
   *  writes it and settles it when the result comes back. */
  handedTo?: unknown;
  /** Next leaps 41-c: a line of a chat handed over FROM another computer
   *  ({peer, id, at?, note?}). Its words go to the model labelled and
   *  fenced: the person there is not the person here. */
  handedFrom?: unknown;
  /** Next leaps 15-a: what the reply was given from memory (the daemon's
   *  `used`, lib/memoryUsed) — the "From memory: N" line and its pop-up. */
  used?: MemoryUsedItem[];
  /** Next leaps 15-a: this reply's pop-up was shown (by itself or by a
   *  press), so its items never bring the pop-up back by itself in this chat. */
  usedShown?: boolean;
  /** Next leaps 15-a: how many more it was given than `used` names (the
   *  daemon's `used_more`, past the cap of 24); absent when none. */
  usedMore?: number;
  /** The intelligence plan, release 5: what Iron Jarvis itself checked on
   *  the files this reply made (the daemon's `checked`, lib/checked): the
   *  one line under the reply and the list a press opens. Saved as the
   *  daemon sent it, so a reopened chat still shows it; absent on a reply
   *  that made no file. */
  checked?: unknown;
  /** Structured Office deliverable audit (`done_frame.office_audit`). */
  officeAudit?: unknown;
  /** The intelligence plan, 5b: the daemon's `double_check` (lib/doubleCheck):
   *  the once-only offer of a second model's double-check, or the one started
   *  after this reply (its line is read again while it runs). Absent on a
   *  reply that made no file, and when there is nothing to offer. */
  doubleCheck?: unknown;
  /** Calm UI redesign S3/S4: "Setting changed … [Undo]" and secure credential
   *  cards from this turn. A card's state (undone, saved) is stored here, so a
   *  reopened chat shows what happened, never the ask again. */
  configCards?: ConfigCard[];
  /** v1.298.0: the turn's trust posture ("low" when it ran under low trust),
   *  the daemon's reason and its note — the receipt's quiet line. Absent on
   *  full-trust turns and on messages from before the field existed. */
  trust?: string;
  trustReason?: string;
  trustNote?: string;
  /** v1.300.0: the turn's token accounting (cache reads, list-price cost) —
   *  the receipt's quiet "cached N% · ~$x list" line. Absent → nothing. */
  usage?: TurnUsage;
  /** Set when a chat turn handed itself to the full agent (v1.108.0): the
   *  reason, shown in place of the reply while the agent works. There are no
   *  modes to pick, so the hand-off has to be visible or it reads as a stall. */
  escalated?: string;
  /** Who the turn handed itself to, as a human phrase ("the researcher",
   *  "your invoice-chaser agent") — only set when a NON-default roster target
   *  was actually chosen (v1.139.0), so the bubble names the specialist. */
  escalatedTo?: string;
  /** v1.352.0 (G19): the REMOTE agent the chat picked for this hand-off,
   *  when the pick could not be honoured (a remote has no session here): the
   *  line says the work runs on this PC and names the @ that reaches it. */
  droppedRemote?: string;
  /** Fourth review C-DT-3: `"not started"` on the line Iron Jarvis writes
   *  when a reply's hand-off to an agent run could not start (refused, or
   *  Iron Jarvis closed first). The line shows its own words and one press,
   *  "Start it now", that starts the run under the turn's name. */
  handOff?: string;
  /** v1.349.0: how the hand-off's run went (lib/agentRun AgentRunStamp),
   *  stamped by finalize and read back only through `readAgentRun`. */
  agentRun?: AgentRunStamp;
  /** Display names of files attached to this (user) message — footer chips. */
  attachmentNames?: string[];
  /** Uploaded paths of those attachments, so a Regenerate can re-ground on them
   *  (the reply is otherwise silently ungrounded while the chip still shows). */
  attachmentPaths?: string[];
  /** The agent session this (last) bubble is still waiting on (v1.226.0).
   *  Set by sendAgent once POST /sessions answers and stripped by finalize/
   *  Stop with the reply — so a thread reopened mid-run resumes the wait
   *  instead of losing the answer. Lives on the MESSAGE, not `setup`: the
   *  daemon whitelists setup keys (routes/chat.py _clean_setup) but stores
   *  bubbles verbatim. */
  awaitingSession?: string;
  /** Registry tools the reply actually ran (assistant messages) — footer line. */
  toolsUsed?: string[];
  /** Web sources the reply's web tool calls actually surfaced (assistant
   *  messages) — rendered as a compact domain-chip row under the bubble. */
  sources?: ChatSource[];
  /** Next leaps 13-b: the pieces of earlier work the reply's work_history
   *  step found (its own result, lib/workHistory), drawn as rows under the
   *  bubble. Decoded again on every read (saved with the chat). */
  workRows?: WorkHistoryRowData[];
  /** Next leaps 16-a: this reply's by-meaning search matched words and
   *  carried the search-by-meaning offer (its step's own result, once
   *  ever): the card under it shows while the offer is unanswered. */
  meaningOffer?: boolean;
  /** The provider that ACTUALLY answered when it differs from the one the
   *  user explicitly picked (capability reroute / failover) — an honesty chip
   *  so a local-model turn silently served by a CLI is never invisible.
   *  LEGACY (pre-v1.165.0): kept for messages persisted before `route`
   *  existed; when `route` is present the TurnReceipt supersedes this chip. */
  viaProvider?: string;
  /** SERVER-side route disclosure (v1.165.0): who was asked (""=default
   *  route), who actually answered, and why. The old viaProvider chip compared
   *  against the EXPLICIT pick only, so a downgraded default-route turn — the
   *  mock's "Done. Wrote RESULT.md" incident — surfaced nothing. */
  route?: TurnRoute;
  /** The capability envelope bent this turn to fit a measured-weak model
   *  (v1.202.0) — the receipt's quiet "adapted to <model>: …" line. Persists
   *  with the thread like route; absent on unbent turns (the daemon sends
   *  null there, which never lands on the message). */
  adapted?: TurnAdapted;
  /** Armed tools the engine refused this turn (assistant messages) — a silent
   *  denial reads as the model ignoring the user, so the receipt shows it. */
  deniedTools?: string[];
  /** ABSOLUTE paths of files this turn created/edited — per-message so the
   *  receipt can say which TURN made which file (threadDocs is the rollup). */
  documents?: string[];
  /** DOORS into the surfaces this turn actually touched (v1.199.0) —
   *  SERVER-derived from tools that executed ok (deduped, capped at 4; files
   *  excluded — the ArtifactsRail owns files). Persists with the thread like
   *  every other field; pre-v1.199.0 messages simply carry none. */
  doors?: Door[];
  /** This assistant reply was cut off mid-stream (Stop, or a committed failure)
   *  — shown with a subtle marker so a partial answer never looks complete. */
  interrupted?: boolean;
  /** v1.378.0 review: the cut-off reply's rest was DECLINED by the provider's
   *  safety check (`fix_kind` "refusal"). Continue and "Regenerate reply"
   *  would send the same conversation to the same model, which declines it
   *  again — neither is offered, and the note says the rest was declined.
   *  Saved with the thread, so a reopened chat knows. */
  refused?: boolean;
  /** The turn proposed a reusable workflow — rendered as a draft card
   *  (v1.120.0). Persists with the thread like every other field. */
  workflowDraft?: WorkflowDraft;
  /** The turn RAN a saved workflow via the workflow_run tool (v1.170.0,
   *  contract 2) — or the user started one from the "+" menu. Rendered as a
   *  live WorkflowRunChip under the message; persists with the thread, and on
   *  reload the chip's run-record poll settles the final truth. */
  workflowRun?: { runId: string; name: string };
  /** The agent session that produced this reply — the "Keep this as a
   *  workflow?" chip's hook (v1.120.0). */
  fromSession?: string;
  /** v1.345.0: the same fact as the DAEMON writes it when it appends an
   *  agent session's final line to the chat it was asked in (chat_append's
   *  key). Read through lib/chatReread.adoptDaemonLines, which stands it in
   *  for `fromSession` so the reply renders exactly as a page-composed one. */
  sessionId?: string;
  /** What that session ACTUALLY did, from the tool ledger (v1.149.0) — files
   *  created/changed, tools run, errors, and what can still be reverted.
   *  Distinct from `content`, which is the model's own account of the work. */
  runResult?: RunResult;
  /** This reply came from an @-mentioned AGENT in a panel round (v1.150.0):
   *  the participant key ("builtin:builder", "remote:hermes"). Rendered with
   *  the agent's name so a three-way conversation is readable. */
  panelWho?: string;
  /** The agent room the panel round ran in — sent back as `panel_thread_id`
   *  so the next round stays in the same room (v1.284.0). Not a link: the
   *  conversation lives in chat (v1.309.0). */
  panelThreadId?: string;
  /** That agent failed this round; its content is an honest error, not a reply. */
  panelError?: boolean;
  /** Idea 39 (39-a): a REPORT: something set up from this chat (a schedule,
   *  a watcher, a goal, a workflow run, a night task) wrote this when it ran
   *  (`agents/chat_delivery.report_to_chat`). Drawn with `ReportLine` above
   *  it, and labelled as outside words when the chat goes back to a model. */
  reportFrom?: ReportFrom;
  /** Idea 39 (39-b): the live card of a big task started from this chat
   *  ("Start it here"), written by the daemon (`daemon/start_here`):
   *  {kind, id, turn?, fromTurn?}. Decoded again on every read
   *  (lib/liveRun `decodeLiveRun`). */
  liveRun?: unknown;
  /** Its repeat key, the daemon's (one line per report). */
  reportKey?: string;
  /** How many reports this one line holds today (one line a day per record). */
  reportCount?: number;
  /** v1.284.0: what the speakers were NOT shown — since v1.357.0 "Left out 3
   *  older messages to fit the agent's model" — on the round's first reply. Never
   *  silent: a forgotten turn the user can see is a limit, an invisible one
   *  reads as a broken feature. */
  panelNote?: string;
  /** v1.285.0: a REMOTE agent's line that came through its inbound door —
   *  `progress` renders as a quiet line, `question`/`done` as a reply;
   *  `pending` = the remote took the task and will report back. */
  panelKind?: string;
  /** v1.455.0 (Wave F, item 16): on a media line the daemon appended
   *  (`panelKind: "media"`), the media job it reports on. */
  mediaJob?: string;
  /** v1.285.0: the room entry's timestamp the line was mirrored from — the
   *  dedupe key, so a live event and a reopen never show one line twice. */
  panelAt?: string;
  /** v1.323.0: when this message was sent (user) or settled (assistant), ISO.
   *  Shown quietly on hover; older messages simply carry none. */
  at?: string;
  /** v1.323.0: the model's own reasoning, shown folded above the reply.
   *  Display-only — `toRequestMessages` never sends it back to a model. */
  thinking?: string;
  /** v1.323.0: seconds the turn thought before its first word (the
   *  disclosure's "Thought for N s"). */
  thinkingSeconds?: number;
  /** v1.323.0: the answer stopped because the model ran out of output room —
   *  the reply offers Continue. */
  truncated?: boolean;
  /** v1.323.0: the turn's tool steps with how long each took (receipt).
   *  v1.329.0: each may carry a short safe `target` (lib/workTarget), last.
   *  v1.349.0: then the daemon's masked `detail` (lib/stepDetail), which the
   *  step's work row opens to. */
  steps?: { name: string; ok: boolean | null; ms: number | null; target?: string; detail?: StepDetail }[];
  /** v1.323.0: when the turn started, said its first word, and finished (ms
   *  epoch) — the receipt's speed line. */
  timing?: { startedAt: number; firstTokenAt: number | null; endedAt: number };
  /** v1.323.0: the hidden "please continue" turn of a Continue press — never
   *  rendered; replaced by the merged reply once the continuation lands. */
  continuation?: boolean;
  /** v1.325.0: other versions of the conversation from this message on — an
   *  edit (on the user message) or a Try again (on the reply). Display-only:
   *  `toRequestMessages` sends role + content, never this. */
  branch?: BranchSet<ChatMessage>;
  /** v1.325.0: the dashboard page this question was asked about ("Ask Jarvis
   *  about this page") — sent with this turn, and again on a Try again. */
  pageContext?: PageContext;
  /** Next leaps 04-b: the open item this user message's Continue picked (the
   *  pick-up card) — sent as `pick_up_item` with this turn, and again on a
   *  Try again. The message's words are the fixed PICK_ITEM_SENTENCE. */
  pickUpItem?: string;
  /** Next leaps 04-d: the earlier piece of work this user message's Compare
   *  named (the pick-up card) — sent as `compare_with` with this turn, and
   *  again on a Try again. The message's words are the fixed
   *  COMPARE_SENTENCE. */
  compareWith?: string;
  /** v1.328.0 (calm chat W3-1): the saved chats this user message pointed at
   *  with "@" ({id, title}) — sent as `thread_refs` with this turn, and again
   *  on a Try again. */
  chatRefs?: ChatRefPick[];
  /** v1.327.0 (calm chat W2-3): the project folder's instruction files this
   *  turn followed ("AGENTS.md", "CLAUDE.md") — the receipt says them. Absent
   *  when none were read and on older messages. */
  folderRules?: string[];
  /** v1.327.0: the saved chats this message pointed to with "@", read or
   *  left out (`{id, title, chars, ok, note}`) — the receipt says them. */
  threadRefs?: ThreadRefReceipt[];
  /** v1.355.0 (G55): the model refused the chat as too long and this many
   *  older messages were left out to retry — the receipt says it. Absent
   *  when nothing was left out and on older messages. */
  refit?: TurnRefit;
  /** v1.355.0 (G64): the cards the user allowed in this turn
   *  ([{tool, decision, count?}]) — the expanded receipt lists them. */
  approved?: ApprovedCall[];
  /** v1.406.0: what the brain profile did this turn (searched first, the
   *  guide, notes saved or not) — the receipt says it. Absent when no
   *  profile applied and on older messages. */
  brain?: BrainReceipt;
  /** Third plan, group 18: the name of the turn this message belongs to (the
   *  one `mintTurnId` gave it, sent as `turn_id`) — on the question and on
   *  the reply built from that turn, a stopped or cut one included. A reply
   *  is in a chat ONCE per turn (lib/turnRejoin `mergeByTurn`), and a
   *  question is answered only by its own turn. Absent on older messages. */
  turnId?: string;
  /** Next leaps 40-b: a CONTINUED reply's earlier turns (the cut reply's,
   *  lib/continueReply), so the line under it lists what every part of it
   *  changed. Absent on a reply that was never continued. */
  earlierTurnIds?: string[];
  /** "daemon": the daemon wrote this reply into the chat itself (nobody was
   *  following it when it ended). The page's own message for the same turn
   *  replaces it. */
  savedBy?: string;
}

/** v1.325.0: a message written while a reply was running — sent after it. */
interface QueuedMessage {
  id: string;
  text: string;
  files: UploadedFile[];
  appRes: PackResource[];
  page: PageContext | null;
  /** v1.328.0: the saved chats picked with "@" when it was queued. */
  refs: ChatRefPick[];
}
/** v1.325.0: at most this many messages wait for the running reply. */
const MAX_QUEUED = 3;
/** Third plan CS1: an opened chat's reply is still being written while this
 *  page follows another one; it is followed here as soon as the page is free. */
/** 48-c: how long the message a search result landed on stays marked. */
const LAND_MARK_MS = 4000;
const STILL_ANSWERING_WORDS =
  "Jarvis is still answering in this chat. The reply will show here in a moment.";
/** Third plan CS3 (decision G8): nothing came back for a minute, but Iron
 *  Jarvis says it is still working on the reply — so it is followed again. */
const LOST_CONTACT_WORDS =
  "Lost contact with Iron Jarvis for a minute. It is still working on this reply, which will show here.";
/** Third plan CS3: after the silence, Iron Jarvis says the reply is no longer
 *  running (SILENCE_GONE_WORDS: a turn it does not know; since the fourth
 *  review DT2 a failed or cut-off one is followed once more instead). */
const STILL_WORKING_AWAY_WORDS =
  "Iron Jarvis is still working on this reply, but this page keeps losing contact with it. The reply will be saved in this chat when it is done.";
const SILENCE_GONE_WORDS =
  "Nothing came back from Iron Jarvis for a minute, and this reply is no longer running. What it already wrote is kept. Press Retry to ask again.";
/** Fourth review DT2: contact was lost twice over a reply that has ENDED
 *  (finished, stopped, failed or cut off) — it is not "still working", and
 *  Iron Jarvis writes it into this chat itself. */
const ENDED_AWAY_WORDS =
  "This page keeps losing contact with Iron Jarvis. The reply has ended, and Iron Jarvis will save it in this chat.";
/** Fourth review C-DT-3: the `handOff` value on the line Iron Jarvis writes
 *  when a reply's hand-off could not start (daemon `chat_append.LINE_KEYS`). */
const HAND_OFF_NOT_STARTED = "not started";
// v1.336.0's rejoin rule and the turn's name live in lib/turnRejoin.ts since
// v1.339.0, so the Build pane's chat follows its turns the same way.

/** v1.323.0: how much of a reply's reasoning is kept on the message (the
 *  daemon caps the POST lane's at the same size). */
const THINKING_CAP = 20_000;

/** v1.323.0: a message's time in the user's own words — "10:42", or with the
 *  day when it is not today. Empty for a missing or unreadable stamp. */
function messageTime(at: string | undefined): { short: string; full: string } {
  if (!at) return { short: "", full: "" };
  const d = new Date(at);
  if (Number.isNaN(d.getTime())) return { short: "", full: "" };
  const time = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const today = new Date().toDateString() === d.toDateString();
  return {
    short: today ? time : `${d.toLocaleDateString([], { month: "short", day: "numeric" })}, ${time}`,
    full: d.toLocaleString(),
  };
}

/** What POST /chat expects. */
interface ChatRequestMessage {
  role: "user" | "assistant";
  content: string;
}
// A type alias (not an interface) so it carries an implicit string index
// signature and stays assignable to the streaming hook's generic `run(body)`.
type ChatRequestBody = {
  messages: ChatRequestMessage[];
  turn_id?: string; // v1.278.0: names the turn so /chat/turns/{id}/steer can reach it
  thread_id?: string; // v1.327.0 (W2-1): the open SAVED chat, so the list can light it
  // as running / waiting; a new unsaved chat sends none
  device_id?: string; // redesign S3: a per-device setting changed in chat lands on THIS device
  granted_tools?: string[]; // v1.312.0 (W4-2): "Allow for this conversation" grants
  provider?: string;
  model?: string;
  persona?: string;
  attachments?: string[]; // uploaded document paths
  skill?: string; // playbook for the reply (omitted / "" = none)
  tools?: string[]; // armed registry tools (max 6) — the chat runs a tool loop
  workspace_dir?: string; // absolute folder armed file tools operate in
  project_id?: string; // context spine: grounds the reply in the project
  auto_tools?: boolean; // let the daemon arm safe tools from the request
  connectors?: string[]; // toggled-on connectors: MCP tool groups + memory
  resources?: { pack: string; uri: string; name?: string }[]; // v1.324.0: "@" → from your apps
  mcp_cards?: boolean; // v1.324.0: this page draws the apps' question/model-request cards
  page_context?: { title: string; path: string; text: string }; // v1.325.0: "Ask Jarvis about this page"
  pick_up_item?: string; // next leaps 04-b: the open item a per-item Continue picked
  compare_with?: string; // next leaps 04-d: the earlier piece of work the card's Compare named
  excel_now?: { workbook: string; sheet: string; selection: string }; // v1.468.0: "Use Excel in this chat"
  // idea 32-a: the document open in Word; idea 32-c: the deck open in PowerPoint, same switch
  office_now?: { word?: { document: string; selection: string }; powerpoint?: { document: string; selection: string } };
  canvas?: { path: string; block_ids: string[]; text: string; sha256: string; sheet?: string; range?: string; chart?: boolean }; // next leaps 34-a: the part selected on the canvas (34-c: cells of a workbook, or a chart)
  thread_refs?: string[]; // v1.328.0: "@" → saved chats read as reference material (≤ 3 ids)
  local_only?: boolean; // v1.332.0: this chat is "local only" (sent every turn)
  account?: string; // v1.424.0 (D6): the Iron-Proxy account this chat runs on
  allow_cloud_once?: string; // v1.332.0: the ONE provider the user let this turn reach
};
interface ChatResponse {
  reply: string;
  provider?: string;
  model?: string;
  /** Server-side route disclosure (v1.165.0) — see ChatMessage.route. */
  route?: TurnRoute;
  /** Armed tools the engine refused this turn. */
  denied_tools?: string[];
  /** v1.282.0: the preference sentences this turn kept. */
  remembered?: string[];
  /** v1.305.0: null or {id, text, count, quotes, since} — decoded through
   *  decodeSuggestion (the stream lane's whitelist), never trusted raw. */
  suggestion?: unknown;
  /** v1.499.0: null or {id, name, folders, work} — decoded through
   *  decodeClientQuestion, never trusted raw. */
  client_question?: unknown;
  /** 17-b: null or {night, made, href} — decoded through decodeReviewLine. */
  review_line?: unknown;
  /** 03-b: null or {id, title, facts, kind, how} — decoded through decodeWorkNotice. */
  work_notice?: unknown;
  /** 19-c: null or {id, times} — decoded through decodeRepeatLine. */
  repeat_line?: unknown;
  /** Redesign S3/S4: settings cards — decoded through decodeConfigCards. */
  config_cards?: unknown;
  /** v1.298.0: trust posture of the turn (optional on the wire). */
  trust?: string;
  trust_reason?: string;
  trust_note?: string;
  /** v1.300.0: token accounting — decoded through turnUsageFrom (numbers only). */
  usage?: unknown;
  images?: string[];
  skill?: string;
  tools_used?: string[];
  /** ABSOLUTE paths of documents this turn created/edited (preview panel). */
  documents?: string[];
  /** Doors into the surfaces this turn touched (v1.199.0) — see
   *  ChatMessage.doors. Server-derived; the client never invents these. */
  doors?: Door[];
  /** The envelope's adaptation disclosure (v1.202.0) — null on every unbent
   *  turn (always present on the wire; see ChatMessage.adapted). */
  adapted?: TurnAdapted | null;
  /** The turn asked to be re-run as a full agent session (v1.108.0). */
  escalate?: boolean;
  escalate_reason?: string;
  /** Validated roster name for the hand-off (v1.139.0): "researcher",
   *  "custom:<slug>", "remote:<name>" — null/absent keeps the builder default. */
  escalate_agent?: string | null;
  /** The turn proposed a reusable workflow instead of prose (v1.120.0). */
  workflow_draft?: WorkflowDraft | null;
  /** The turn's tool loop executed workflow_run successfully (v1.170.0,
   *  contract 2): {run_id, name}. Absent otherwise (failed tool → absent). */
  workflow_run?: { run_id?: string; name?: string } | null;
  /** What the turn cost against the answering model's context window
   *  (v1.146.0) — drives the composer's headroom meter. */
  context?: ContextUsage | null;
}

/** A participant key ("builtin:builder", "remote:hermes-mac-mini") as the name
 *  the user typed after "@" — the source prefix is plumbing, not identity. */
function agentDisplayName(key: string): string {
  return key.includes(":") ? key.slice(key.indexOf(":") + 1) : key;
}

/** Who a saved conversation is TALKING TO (v1.284.0): the agents of the
 *  trailing panel round (a round may hold several), else nobody — Iron
 *  Jarvis. Trailing user messages (a follow-up not yet answered, a failed
 *  send) keep the addressee: the follow-up is theirs. Read on thread open and
 *  after every round, so a reload keeps the conversation where it was. */
function addresseeOf(msgs: ChatMessage[]): string[] {
  let i = msgs.length - 1;
  while (i >= 0 && msgs[i].role === "user") i--;
  const keys: string[] = [];
  for (; i >= 0 && msgs[i].role === "assistant"; i--) {
    const who = msgs[i].panelWho;
    if (!who) break;
    // Wave F review: a REMOTE's line with no room of this chat's is a job's
    // report that came home (readiness 0j.5 item 10) — an agent run handed
    // it the task, the user never addressed it here. The chat stays with
    // Jarvis: a plain next message must not go to the other machine.
    if (who.startsWith("remote:") && !msgs[i].panelThreadId) break;
    if (!keys.includes(who)) keys.unshift(who);
  }
  return keys;
}

/** A participant key → the target `sendAgent` can open a session on
 *  ("builtin:builder" → "builder", "dynamic:remy" → "custom:remy"). A remote
 *  has no session-shaped run on this machine → null (the panel keeps it). */
function sessionTargetOf(key: string | undefined): string | null {
  if (!key) return null;
  const at = key.indexOf(":");
  const source = at >= 0 ? key.slice(0, at) : "builtin";
  const name = (at >= 0 ? key.slice(at + 1) : key).trim();
  if (!name) return null;
  if (source === "builtin") return name;
  if (source === "dynamic") return `custom:${name}`;
  return null;
}

/** The message without its addresses — the task a hand-off session gets.
 *  Same token rule as the daemon's `_MENTION_RE`; the user's bubble keeps the
 *  original words. Falls back to the original when nothing else is left. */
function stripMentions(text: string): string {
  const out = text
    .replace(/(?<![A-Za-z0-9._-])@(?:"[^"]+"|[A-Za-z0-9][A-Za-z0-9._-]*)\s*/g, "")
    .replace(/^[\s,:;\-—]+/, "")
    .trim();
  return out || text.trim();
}

/** The room this conversation's @-rounds live in — the last panel reply's
 *  room id — or "" (v1.285.0). */
function roomOf(msgs: ChatMessage[]): string {
  for (let i = msgs.length - 1; i >= 0; i--) {
    const r = msgs[i].panelThreadId;
    if (r) return r;
  }
  return "";
}

/** One entry of GET /agents/threads/{id} as this page reads it (v1.285.0). */
interface RoomEntry {
  who?: string;
  content?: string;
  at?: string;
  inbound?: boolean;
  kind?: string;
  documents?: string[];
}

/** The conversation as the Iron Jarvis lanes send it (v1.284.0). A panel
 *  agent's reply is LABELLED, so Jarvis reads it as what builder said — not as
 *  its own earlier words. Before this, a plain message after an @-round made
 *  Jarvis answer as if it had made the agent's claims. Both Jarvis-lane
 *  request builders (the turn and compaction) go through here. */
function toRequestMessages(msgs: ChatMessage[]): ChatRequestMessage[] {
  return msgs.map((m) => {
    // Next leaps 41-c: a line of a chat handed over from another computer
    // (not its arrival note, which is Iron Jarvis's own words here).
    const handed = decodeHandedFrom(m.handedFrom);
    if (handed && !handed.note) return { role: m.role, content: handedRequestContent(handed, m.content) };
    return {
    role: m.role,
    content:
      // Idea 39 (39-a): a report is outside words (a run's summary, a
      // watcher's file names), never Iron Jarvis's own turn: labelled first,
      // and the daemon fences what follows (chat_refs.REPORT_LINE_PREFIX).
      m.role === "assistant" && m.reportFrom
        ? `${reportRequestLabel(m.reportFrom)}\n${m.content}`
        : m.role === "assistant" && m.panelWho
        ? `[Reply from the agent ${agentDisplayName(m.panelWho)}, on the agent panel — not Iron Jarvis]\n${m.content}`
        : m.content,
    };
  });
}

/** Validate a wire `workflow_run` payload (v1.170.0, contract 2) into the
 *  message field, or null. A payload without a run id renders NOTHING — a chip
 *  that can never reconcile against a run record would spin forever, which is
 *  worse than no chip. Shared by BOTH chat lanes so they cannot drift. */
function workflowRunFrom(raw: unknown): { runId: string; name: string } | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as { run_id?: unknown; name?: unknown };
  const runId = typeof r.run_id === "string" ? r.run_id.trim() : "";
  if (!runId) return null;
  const name =
    typeof r.name === "string" && r.name.trim() ? r.name.trim() : "workflow";
  return { runId, name };
}

/** Decode the daemon's `doors` array (v1.199.0) — server truth carried onto
 *  the message verbatim. Entries are shape-checked only (the payload crosses
 *  a JSON boundary), never re-derived, sliced, or reordered: which doors a
 *  turn earned is the DAEMON's call (executed-ok tools, deduped, capped). */
function doorsFrom(raw: unknown): Door[] | null {
  // v1.436.0: the ONE decoder (components/chat/DoorsStrip) — it also keeps a
  // page-step door's sign-in `press` when this dashboard has that press.
  return decodeDoors(raw);
}

/** Decode the daemon's `adapted` object (v1.202.0) — the envelope's own
 *  disclosure that this turn was bent to fit a measured-weak model, carried
 *  onto the message verbatim (shape-checked only; the daemon sends null on
 *  every unbent turn, and null decodes to null so nothing lands on the
 *  message). Shared by BOTH chat lanes so they cannot drift. */
function adaptedFrom(raw: unknown): TurnAdapted | null {
  if (!raw || typeof raw !== "object") return null;
  const a = raw as { model?: unknown; changes?: unknown };
  if (!Array.isArray(a.changes)) return null;
  const changes = a.changes.filter(
    (c): c is string => typeof c === "string" && c.trim().length > 0,
  );
  if (changes.length === 0) return null;
  return {
    ...(typeof a.model === "string" && a.model.trim()
      ? { model: a.model }
      : {}),
    changes,
  };
}

/**
 * Composer context gauge (v1.146.0).
 *
 * Shows nothing below HALF the window — a gauge that is always on is chrome,
 * and the number only becomes actionable as it approaches the edge. Turns amber
 * at 75% and rose once the daemon actually had to drop earlier turns, which is
 * the moment the user would otherwise conclude the assistant "forgot".
 */
function ContextMeter({
  usage,
  fillingOpen,
  onPress,
}: {
  usage: ContextUsage | null;
  /** "What is filling this chat" is open (the page owns it: the chat's "⋯"
   *  menu opens the same list). */
  fillingOpen: boolean;
  onPress: () => void;
}) {
  // The intelligence plan, release 6: pressing the gauge opens "What is
  // filling this chat" (components/chat/ChatFilling: the coding session's
  // own drop-down, read from the newest reply's record). The gauge shows when
  // it always did (from half full); it is now a press, and shown at phone
  // width too. In a shorter chat the "⋯" menu's row opens the same list.
  if (!usage || !usage.window) return null;
  // v1.153.0: prefer the daemon's RAW fill (what the conversation would need
  // untrimmed) over `used`, which is <= the window by construction and so
  // always reads comfortable at exactly the moment it stops being comfortable.
  const raw = usage.percent ?? Math.round((usage.used / usage.window) * 100);
  const pct = Math.min(100, raw);
  const trimmed = usage.dropped > 0 || usage.clipped;
  if (pct < 50 && !trimmed && !usage.compacted) return null;
  // v1.329.0: the tone tokens, which every theme (Daylight included) re-inks.
  const tone = trimmed
    ? "text-tone-danger"
    : pct >= 75
      ? "text-tone-warn"
      : "text-zinc-500";
  return (
    <button
      type="button"
      data-testid="chat-fullness-meter"
      // The daemon's own figure, not the capped one: a chat that holds more
      // than its room is named in the list's first words (lib/chatFilling),
      // never as "about 100% full".
      aria-label={fillingMeterLabel(raw, windowKnownOf(usage))}
      aria-haspopup="dialog"
      aria-expanded={fillingOpen}
      onClick={onPress}
      className={`inline-flex h-6 items-center gap-1 rounded-md px-1 text-[11px] transition-colors hover:bg-white/[0.04] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${tone}`}
      // v1.356.0 (G75): the hover says how full the chat is in words a new
      // user knows, never "context window" or "token". v1.377.0: a window no
      // pin, measurement or catalog knows is the app's SAFE SIZE, never "what
      // this model can read" — the IJ harness meter's words (lib/contextWords).
      title={
        trimmed
          ? trimmedWords(usage.dropped, windowKnownOf(usage))
          : raw > 100
            ? overWords(windowKnownOf(usage))
            : fillWords("chat", pct, windowKnownOf(usage))
      }
    >
      <span className="relative inline-block h-1 w-8 overflow-hidden rounded-full bg-white/10">
        <span
          className="absolute inset-y-0 left-0 rounded-full bg-current"
          style={{ width: `${pct}%` }}
        />
      </span>
      {pct}%
    </button>
  );
}

/**
 * The compaction offer (v1.153.0).
 *
 * Appears in the SUGGEST band — the daemon has noticed the window filling up
 * and has deliberately done nothing about it yet. The user gets first refusal;
 * only past the auto threshold does the daemon compact on its own, because by
 * then there is no headroom left in which to ask.
 *
 * Dismissal is per-band, not permanent: saying "not now" at 72% should not
 * silence the offer at 88%.
 */
function CompactionOffer({
  usage,
  busy,
  onCompact,
  onDismiss,
}: {
  usage: ContextUsage | null;
  busy: boolean;
  onCompact: () => void;
  onDismiss: () => void;
}) {
  // `disabled` means the user turned compaction off: the gauge still reports
  // the true fill level, but there is no offer to make.
  if (!usage || usage.level !== "suggest" || usage.disabled) return null;
  const pct = usage.percent ?? 0;
  return (
    // v1.329.0 (calm chat wave 5, G4): a calm notice in the warning TONE (a
    // hairline edge, a faint tint, ghost buttons), so Daylight re-inks it.
    // v1.356.0 (G75): the offer in plain words (no "context window", no
    // "Compact now"); the fill level stays on the hover for the curious.
    <div
      data-testid="compaction-offer"
      title={fillWords("chat", pct, windowKnownOf(usage))}
      className="mb-2 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border border-tone-warn/25 bg-tone-warn/[0.05] px-3 py-2 text-[12px] text-tone-warn"
    >
      <span data-testid="compaction-offer-words">{COMPACTION_OFFER_WORDS}</span>
      <span className="ml-auto flex items-center gap-1">
        <button
          type="button"
          onClick={onCompact}
          disabled={busy}
          className="rounded-lg px-2 py-1 font-medium text-tone-warn transition-colors hover:bg-tone-warn/10 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {busy ? "Summarizing…" : COMPACTION_OFFER_BUTTON}
        </button>
        <button
          type="button"
          onClick={onDismiss}
          disabled={busy}
          className="rounded-lg px-2 py-1 text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
          title={COMPACTION_NOT_NOW_TITLE}
        >
          Not now
        </button>
      </span>
    </div>
  );
}

// Human phrase for a roster agent name (v1.139.0), used by the hand-off
// bubble: "researcher" → "the researcher"; "custom:invoice-chaser" → "your
// invoice-chaser agent"; "remote:hermes-mac-mini" → "the hermes-mac-mini
// remote agent" — `agentPhrase`, lib/agentRun since v1.352.0 (the settled
// row names the agent the receipt says ran with the same words).

interface PersonaOption {
  /** Slug id used as the `persona` value on the /chat POST. */
  name: string;
  /** Human label for the picker (falls back to a capitalized name). */
  title: string;
  description: string;
  /** The system prompt the server resolves for this persona. */
  prompt: string;
  builtin: boolean;
  /** A built-in with a saved user override applied on top. */
  overridden: boolean;
}

/** PUT/POST /chat/personas body + response. */
interface PersonaSaveBody {
  title: string;
  description?: string;
  prompt: string;
}
interface PersonaSaveResult {
  persona: PersonaOption;
}
interface PersonaDeleteResult {
  deleted: boolean;
  reverted_to_builtin: boolean;
}

/** One row from GET /skills. */
interface SkillOption {
  name: string;
  description: string;
  source?: string;
  /** v1.417.0: false = `user-invocable: false` — never offered by "/". */
  user_invocable?: boolean;
}

/** v1.417.0 (skill parity): the skills "/" may offer — a skill whose
 *  SKILL.md says `user-invocable: false` is left out (Claude Code's rule). */
function slashSkills(list: SkillOption[] | undefined): SkillOption[] {
  return (list ?? []).filter((s) => s.user_invocable !== false);
}

/** One row from GET /projects — the fields the chat's project panel needs. */
interface ProjectOption {
  id: string;
  name: string;
  root?: string | null;
  /** False = the folder is confirmed missing (file tools stay off). */
  root_exists?: boolean;
  status?: string;
  default_provider?: string | null;
  default_model?: string | null;
}

/** One row from GET /chat/threads (newest first). `messages` is a count, but
 * tolerate a daemon that inlines the array. */
interface ThreadSummary {
  id: string;
  title: string;
  persona?: string;
  /** Context spine: the project this thread was tagged into (or null). */
  project_id?: string | null;
  messages: number | ChatMessage[];
  updated_at: string;
  /** "user" (default) or "daemon" — daemon-owned rows are MESSAGING threads
   *  the server writes; the page must never PUT their messages (409). */
  owner?: string;
  /** Messaging origin id (e.g. "telegram") when daemon-owned. */
  comm_channel?: string;
  /** Human sender label (e.g. "Val") when daemon-owned. */
  comm_display?: string;
  /** v1.327.0 (calm chat W2-1): a turn is in flight for this chat right now
   *  (the daemon's live registry; an older daemon sends neither flag). */
  running?: boolean;
  /** v1.327.0: that turn is parked on the user (a card or an app's question). */
  waiting?: boolean;
}

/** Per-thread setup the daemon stores alongside the transcript: what was armed
 *  when the conversation last saved. Returned as `setup` by GET
 *  /chat/threads/{id}; accepted on PUT (all five keys sent, empties meaning
 *  deliberately cleared). */
interface ThreadSetup {
  tools?: string[];
  /** Connectors toggled ON for this conversation (MCP servers / memory). */
  connectors?: string[];
  /** Documents this conversation generated — the preview chips persist with
   *  the thread (and across restarts) until deliberately dismissed. */
  documents?: string[];
  skill?: string;
  workspace_dir?: string;
  provider?: string;
  model?: string;
  /** v1.263.0: the reasoning level ("low" | "medium" | "high"); "" or absent
   *  = the model's own default. */
  reasoning?: string;
  /** Permission posture for the mid-turn ask (v1.188.0). Absent = the
   *  default ("approve_for_me") — the daemon stores nothing for the default
   *  so a stray string never reloads as a posture nobody picked. */
  approval_mode?: string;
  /** v1.312.0 (W4-2): tools the user said "Allow for this conversation" to.
   *  A GRANT, not an arming: sent as `granted_tools` on every turn, and the
   *  daemon honours a name only when that turn armed it by some other path.
   *  Uncapped — it holds no arming slot. */
  granted_tools?: string[];
  /** v1.332.0: "Local only": nothing in this chat leaves this PC without the
   *  user's OK for that one message. The daemon stores `true` only (absent =
   *  off) and enforces it for every later turn of a saved chat. */
  local_only?: boolean;
  /** H-18: the daemon could not read this chat's saved setup and serves it
   *  Local only (read only; never saved). */
  local_only_unread?: boolean;
  /** H-18: sent when the person turned Local only off on this page, so a
   *  save over a setup the daemon could not read may make the chat ordinary
   *  (without it the daemon keeps Local only on). Never stored. */
  local_only_turned_off?: boolean;
  /** v1.424.0 (D6): the Iron-Proxy account this chat runs on (absent = none:
   *  Iron-Proxy's normal pick) and its name for the chip. */
  account?: string;
  account_name?: string;
}

/** The three approval postures (v1.188.0). Since v1.327.0 the words and the
 *  values live in ONE place, `lib/permissionLevels.ts` (the composer's
 *  permission chip reads the same table): the VALUE strings are the wire
 *  vocabulary the daemon validates, and an unknown value falls back to the
 *  default ("approve_for_me"), never to the no-ask level. */
type ApprovalMode = PermissionMode;

const APPROVAL_MODE_KEY = "ij_chat_approval_mode";

const asApprovalMode: (raw: unknown) => ApprovalMode = asPermissionMode;

/** GET /chat/threads/{id}. */
interface ThreadDetail {
  id: string;
  title: string;
  persona?: string;
  /** Context spine: the project this thread was tagged into (or null). */
  project_id?: string | null;
  messages: ChatMessage[];
  /** The armed tools/skill/workspace/model to restore (older daemons omit it). */
  setup?: ThreadSetup | null;
  /** Transcript-derived document paths for threads saved before v1.91.0
   *  recorded them — existence-checked server-side, so chips are real. */
  derived_documents?: string[];
  /** "user" (default) or "daemon" — daemon-owned = a MESSAGING thread: the
   *  server appends both sides; the page renders it live and replies through
   *  POST /comm/threads/{id}/send, never PUT. */
  owner?: string;
  /** Messaging origin id (e.g. "telegram") when daemon-owned. */
  comm_channel?: string;
  /** Human sender label (e.g. "Val") when daemon-owned. */
  comm_display?: string;
  /** Version stamp (CL3, v1.232.0): handed back as `if_updated_at` so a save
   *  from a stale window is refused (409) instead of clobbering. */
  updated_at?: string | null;
  /** v1.336.0: the messages waiting for this chat's reply (kept by the
   *  daemon across a reload). Decoded with `decodeQueued` before use. */
  queued?: unknown;
  /** v1.499.3: how many OLDER messages the chat keeps before `messages`
   *  (48-a: the page reads them back, a page at a time, as the reader
   *  scrolls up). Read through `lib/olderMessages.olderCount`. */
  older?: unknown;
}

/** v1.336.0: the waiting messages as the daemon kept them — anything that
 *  is not the shape the page wrote is dropped, never guessed at. */
function decodeQueued(raw: unknown): QueuedMessage[] {
  if (!Array.isArray(raw)) return [];
  const out: QueuedMessage[] = [];
  for (const x of raw.slice(0, MAX_QUEUED)) {
    if (!x || typeof x !== "object") continue;
    const q = x as Record<string, unknown>;
    if (typeof q.id !== "string" || typeof q.text !== "string") continue;
    out.push({
      id: q.id,
      text: q.text,
      files: Array.isArray(q.files) ? (q.files as UploadedFile[]) : [],
      appRes: Array.isArray(q.appRes) ? (q.appRes as PackResource[]) : [],
      page: q.page && typeof q.page === "object" ? (q.page as PageContext) : null,
      refs: Array.isArray(q.refs) ? (q.refs as ChatRefPick[]) : [],
    });
  }
  return out;
}

/** PUT /chat/threads/{id} body + response. */
interface ThreadSaveBody {
  /** Omitted for title/project-only updates on daemon-owned (messaging)
   *  threads — writing `messages` there is a 409. */
  messages?: ChatMessage[];
  title?: string;
  persona?: string;
  setup?: ThreadSetup;
  /** The project tag (context spine). Explicit null deliberately clears it. */
  project_id?: string | null;
  /** The `updated_at` this window loaded/last saved (CL3): the daemon answers
   *  409 when the row is newer, and the save is rebased onto the server copy. */
  if_updated_at?: string;
}
interface ThreadSaveResult {
  id: string;
  title: string;
  updated_at?: string | null;
}

/** The mutable SAVE BOX for one conversation (see `saveTargetRef`). */
interface SaveTarget {
  id: string | null;
  /** A MESSAGING thread: the server owns its messages, saves no-op. */
  daemon?: boolean;
  /** The row's `updated_at` as this window last saw it (CL3). */
  updatedAt?: string;
  /** Length of the local array when it last matched the server — the
   *  bubbles after it are THIS window's own, appended on a 409 rebase. */
  syncedLen?: number;
  /** A 409 rebase: local messages `local` (by reference) stand for the
   *  server's `server` array in every later save from the same turn. */
  rebase?: { local: ChatMessage[]; server: ChatMessage[] };
  /** Sequence of the newest save queued for this box (CL2): the chip only
   *  retires when the LATEST save landed, not an older one. */
  seq?: number;
  /** Third plan CS6: turns asked before this NEW chat had an id; each is
   *  linked to the chat (`POST /chat/turns/{id}/thread`) by the first save
   *  that names it, however late (the reply may have finished first). */
  unlinked?: string[];
  /** Next leaps 04-a: the name a NEW chat's FIRST save gives it (the pick-up
   *  card's Continue names its chat after the work it continues, never after
   *  the fixed sentence). Sent only while the box has no id: a later save
   *  never undoes a rename. */
  title?: string;
}

/** One /connectors gallery entry, as the "+" Connectors flyout consumes it. */
interface ConnectorEntry {
  id: string;
  name: string;
  glyph?: string;
  connected?: boolean;
  /** "mcp" | "oauth" | "api_key" | "memory" — memory = an LTM source/brain. */
  connect_via?: string;
  tools_loaded?: number;
  /** v1.356.0 (G78): saved, but the user switched it off — neither offered as
   *  connected nor as one to connect (it is turned on in Settings › Tools). */
  off?: boolean;
}

/** POST /documents/upload response (same contract NewSessionForm uses). */
interface UploadResult {
  path: string;
  name: string;
  bytes?: number;
}

/** One uploaded, ready-to-send attachment chip. */
interface UploadedFile {
  name: string;
  path: string;
  bytes: number;
}

/** POST /documents/workfolder response (v1.244.0): the conversation's own
 *  folder, and where each attached upload was copied inside it. */
interface WorkfolderResult {
  path: string;
  created: boolean;
  files: { name: string; path: string; bytes: number; source: string }[];
  skipped?: { source: string; reason: string }[];
  note?: string;
}

// Attachment limits: keep uploads snappy and the /chat context sane.
/** v1.275.0: how many attachment uploads run at once (order is kept). */
const UPLOAD_CONCURRENCY = 3;
const MAX_ATTACHMENTS = 4;
const MAX_FILE_BYTES = 20 * 1024 * 1024; // 20 MB

// Tool-loop limits: /chat accepts at most 6 armed tools; the registry is big,
// so the "+" menu renders at most this many rows (search narrows the rest).
const MAX_TOOLS = 6;
// Connector toggles: /chat accepts at most this many toggled-on connectors
// (an MCP connector arms its whole tool group server-side, additive to the
// 6-tool cap above; a memory connector grounds the turn with its top hits).
const MAX_CONNECTORS = 6;
// Document paths remembered per thread (the Artifacts rail: files this
// conversation made or was given) — newest survive the cap, matching the
// daemon's setup validation (_MAX_THREAD_DOCS, raised 8 → 30 in v1.166.0).
const MAX_THREAD_DOCS = 30;
/** How many of the conversation's EARLIER files ride each turn (v1.251.0,
 *  C-01). The thread may hold 30; naming all of them in every prompt would
 *  spend the turn's budget on file paths, and the point is only that "it" and
 *  "that return" resolve — so the NEWEST few, which is what a follow-up
 *  almost always means. The daemon bounds this again on its side. */
const MAX_CARRIED_FILES = 8;
/** How many documents a folder needs before the app OFFERS to summarise the
 *  whole thing (v1.251.0, C-04). One or two files are quicker to attach and
 *  ask about — the batch pipeline earns its cost (about a model call per
 *  document) only once reading them by hand is the slow part. */
const BATCH_SUGGEST_MIN = 6;
// Resizable side rail (preview/workspace column): width bounds + persistence.
const RAIL_W_KEY = "ij_chat_rail_w";
const RAIL_MIN_W = 280;
const RAIL_DEFAULT_W = 320;

/** Clamp a rail width: never below the usable minimum, never past ~70% of the
 *  viewport (the conversation must stay readable beside it). */
function clampRailW(w: number): number {
  const max = Math.min(920, Math.round(window.innerWidth * 0.7));
  return Math.max(RAIL_MIN_W, Math.min(max, w));
}

/** Below Tailwind's `md` (768px): where the project drawer covers the whole
 *  chat. False when the browser cannot say (no matchMedia). */
function isPhoneWidth(): boolean {
  try {
    return typeof window !== "undefined" && !!window.matchMedia?.("(max-width: 767.98px)").matches;
  } catch {
    return false;
  }
}

// Agent-mode handoff: escalating a chat conversation to a NEW agent session
// otherwise starts the agent blind (a fresh session carries no chat history),
// so we prepend a compact recap of the last few turns to the task.
const HANDOFF_TURNS = 6; // last N messages carried into the recap
const HANDOFF_CLIP = 600; // chars kept per message

// "+" tool menu grouping: bucket the flat registry into a few friendly
// categories by name/description. Heuristic — "other" catches the rest.
const TOOL_CATEGORY_LABEL: Record<ToolCategory, string> = {
  custom: "Custom tools",
  integrations: "Extensions (MCP)",
  files: "Files",
  web: "Web",
  media: "Media",
  documents: "Documents",
  other: "Other",
};

/** Compact "Conversation so far:" recap prepended to a new agent session. */
function conversationRecap(msgs: ChatMessage[]): string {
  // Fourth review C-DT-3: a hand-off line that did not start is not part of
  // the conversation ("Start it now" replaces it with the run).
  msgs = msgs.filter((m) => m.handOff !== HAND_OFF_NOT_STARTED);
  if (msgs.length === 0) return "";
  const lines = msgs.slice(-HANDOFF_TURNS).map((m) => {
    const who = m.role === "user" ? "User" : "Assistant";
    const text = m.content.trim();
    const clipped =
      text.length > HANDOFF_CLIP ? `${text.slice(0, HANDOFF_CLIP)}…` : text;
    return `${who}: ${clipped}`;
  });
  return `Conversation so far:\n${lines.join("\n")}`;
}

// Persona persistence (chat mode only). v1.433.0: the same value is this
// device's "Chat persona" row (lib/deviceSettings keeps the two in step).
const PERSONA_KEY = PERSONA_STORAGE_KEY;
// Sentinel select value for the "+ New persona" entry (opens a blank editor).
const NEW_PERSONA = "__new__";

// Workspace panel persistence (chat mode): the chosen folder. Since v1.326.0
// the panel is a drawer opened on demand, so its open state is not restored
// (the old "ij_chat_workspace_open" key is no longer read or written).
const WORKSPACE_KEY = "ij_chat_workspace";
// The right-panel project selection persists across visits (like the folder).
const PROJECT_KEY = "ij_chat_project";
// v1.311.0: the conversation THIS WINDOW had open, so Chat → Overview → Chat
// reopens it instead of a blank new chat. sessionStorage on purpose: per
// window (two windows each keep their own place) and gone with the window, so
// a fresh launch still opens on a new conversation. Value: JSON
// {id, project} — the project lets a restore stay inside the scope the page
// is opening on (a ?project= link to another project never pulls a foreign
// conversation in).
const OPEN_THREAD_KEY = "ij_chat_open_thread";
// v1.311.0: the event filter, built ONCE so useEvents sees the same list on
// every render (see components/chat/chatEventTypes.ts).
const CHAT_EVENTS_OPTS = { types: CHAT_EVENT_TYPES };

/** The thread-list path for a scope — also the payload-cache key, so each
 *  project's list is remembered separately and one scope's list can never be
 *  painted for another. */
function threadsPath(scope: string | null): string {
  return scope ? `/chat/threads?project_id=${encodeURIComponent(scope)}` : "/chat/threads";
}

/** The project this visit opens on: a ?project= deep link, else the last-used
 *  choice. Read after mount only (never in a state initializer — the server
 *  render has no window). */
function wantedProjectId(): string | null {
  try {
    return (
      new URLSearchParams(window.location.search).get("project") ||
      window.localStorage.getItem(PROJECT_KEY) ||
      null
    );
  } catch {
    return null;
  }
}

function readOpenThread(): { id: string; project: string | null } | null {
  try {
    const raw = window.sessionStorage.getItem(OPEN_THREAD_KEY);
    if (!raw) return null;
    const v = JSON.parse(raw) as { id?: unknown; project?: unknown };
    if (typeof v?.id !== "string" || !v.id) return null;
    return { id: v.id, project: typeof v.project === "string" && v.project ? v.project : null };
  } catch {
    return null;
  }
}

function rememberOpenThread(id: string, project: string | null): void {
  try {
    window.sessionStorage.setItem(OPEN_THREAD_KEY, JSON.stringify({ id, project }));
  } catch {
    /* a blocked or full storage only costs the restore */
  }
}

function forgetOpenThread(): void {
  try {
    window.sessionStorage.removeItem(OPEN_THREAD_KEY);
  } catch {
    /* ignore */
  }
}
// Auto tools: "0" = the user turned the seamless arming off (default on).
// v1.433.0: also this device's "Auto tools in chat" row (lib/deviceSettings).
const AUTO_TOOLS_KEY = AUTO_TOOLS_STORAGE_KEY;
// Selecting a project with a live folder auto-arms the file essentials (find,
// extract, create) — 4 of the 6 tool slots, so the Web chip still fits beside
// them (the server truncates body.tools at six; nothing may be silently
// dropped off the end).
const PROJECT_FILE_TOOLS = [
  "file_search",
  "read_document",
  "write_document",
  "write_file",
];

// Fallback until GET /chat/personas answers (or if it never does).
const DEFAULT_PERSONAS: PersonaOption[] = [
  {
    name: "assistant",
    title: "Assistant",
    description: "Helpful general-purpose assistant",
    prompt: "",
    builtin: true,
    overridden: false,
  },
];

// stepLabel (the event -> progress-line renderer) lives in
// components/chat/stepLabel.ts since v1.202.0: an App Router page may not
// carry extra named exports (the .next/types check rejects them), and the
// function needed unit tests for the plan.* / envelope.adapted narration.

// The model choice is `${provider}::${model}` (empty => let the server pick
// its default); splitChoice and the reasoning levels live with the model menu
// (components/chat/ModelMenu, v1.369.0).

/** Read a File as raw base64 (FileReader gives a data: URL — strip the prefix). */
function readAsBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("could not read file"));
    reader.onload = () => {
      const res = String(reader.result);
      const comma = res.indexOf(",");
      resolve(comma >= 0 ? res.slice(comma + 1) : res);
    };
    reader.readAsDataURL(file);
  });
}

function fmtSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${bytes} B`;
}

function capitalize(s: string): string {
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : s;
}

// ------------------------------------------------------------------ markdown
// The renderer itself lives in components/Markdown.tsx (v1.230.0, U2) so the
// session summary and project rows render the same way chat does.

/** Hover action "Add to project knowledge" (v1.168.0): promotes an assistant
 *  reply into the bound project's knowledge through the EXISTING knowledge
 *  path. Disabled with the honest reason when no project is bound (never a
 *  silent no-op); success flashes a quiet check like the copy button; a
 *  failure surfaces the server's error right next to the button. */
function PromoteKnowledgeButton({
  disabledReason,
  onPromote,
}: {
  disabledReason?: string | null;
  onPromote: () => Promise<void>;
}) {
  const [state, setState] = useState<"idle" | "busy" | "done">("idle");
  const [err, setErr] = useState<string | null>(null);
  const timerRef = useRef<number | null>(null);
  useEffect(
    () => () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    },
    [],
  );
  async function run() {
    if (state === "busy") return;
    setState("busy");
    setErr(null);
    try {
      await onPromote();
      setState("done");
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
      timerRef.current = window.setTimeout(() => setState("idle"), 1800);
    } catch (e) {
      setState("idle");
      setErr(e instanceof Error ? e.message : String(e));
    }
  }
  const label = disabledReason
    ? `Add to project knowledge. ${disabledReason}`
    : "Add to project knowledge";
  return (
    <span className="inline-flex min-w-0 items-center gap-1">
      <button
        type="button"
        disabled={!!disabledReason || state === "busy"}
        onClick={() => void run()}
        title={label}
        aria-label={label}
        className={`${REPLY_ACTION_SQUARE} hover:text-accent-soft`}
      >
        {state === "busy" ? (
          <Loader2 size={12} className="animate-spin" />
        ) : state === "done" ? (
          <Check size={12} className="text-tone-success" />
        ) : (
          <BookmarkPlus size={12} />
        )}
      </button>
      {err && (
        <span role="alert" className="truncate text-[12px] text-tone-danger">{err}</span>
      )}
    </span>
  );
}


// ------------------------------------------------------------------- bubbles

/** Calm chat W1-4: a reply is PROSE on the page. Tables inside it (markdown
 *  tables, a chart's "Show as table") read as part of the text: hairline rules
 *  under each row, no grid, no filled header. Scoped here so the same
 *  markdown keeps its grid everywhere else in the app. */
const REPLY_PROSE =
  "min-w-0 text-sm leading-relaxed text-zinc-200 " +
  "[&_table]:text-[13px] " +
  "[&_th]:border-x-0 [&_th]:border-t-0 [&_th]:border-white/[0.16] [&_th]:bg-transparent [&_th]:py-1.5 [&_th]:pl-0 [&_th]:pr-3 [&_th]:font-medium [&_th]:text-zinc-400 " +
  "[&_td]:border-x-0 [&_td]:border-t-0 [&_td]:border-white/[0.08] [&_td]:py-1.5 [&_td]:pl-0 [&_td]:pr-3";

function Bubble({ role, children }: { role: ChatMessage["role"]; children: ReactNode }) {
  // Calm chat W1-4 (v1.326.0): no avatars and no box around a reply. Your own
  // message is a soft tinted bubble on the right; the reply is prose in the
  // same centred column. Side and fill already say who is speaking.
  if (role === "user")
    return (
      <div className="flex justify-end">
        <div
          data-testid="user-bubble"
          className="min-w-0 max-w-[85%] whitespace-pre-wrap break-words rounded-[20px] bg-accent/[0.1] px-4 py-2.5 text-sm leading-relaxed text-zinc-100 ring-1 ring-inset ring-accent/20 shadow-sm [overflow-wrap:anywhere] sm:max-w-[72%]"
        >
          {children}
        </div>
      </div>
    );
  return (
    <div data-testid="reply-prose" className={REPLY_PROSE}>
      {children}
    </div>
  );
}

/** v1.315.0 (project-tabs-shift-and-not-tabs): the project's views as a REAL
 *  tablist: role=tab, aria-selected, aria-controls, roving tabindex. It used
 *  to be a row of chip buttons ABOVE the chat card that pushed the card ~52px
 *  down whenever the open chat belonged to a project. Since v1.326.0 it is
 *  plain text tabs in the chat TOP BAR, which every view shares, so there is
 *  one tablist on screen whatever is showing and nothing shifts. Arrow keys move focus only (wrapping); a click, Enter or Space selects —
 *  manual activation, because selecting mounts a whole surface. */
/** The project drawer's own tabs (v1.329.0): only what the top bar does NOT
 *  hold. Tasks / Board / Media live in ProjectViewTabs below. */
const PROJECT_PANEL_TABS = [
  { value: "files", label: "Files" },
  { value: "knowledge", label: "Knowledge" },
] as const;
const PROJECT_VIEWS = ["chat", "tasks", "board", "media"] as const;
const PROJECT_VIEW_CHAT_ID = "project-view-chat";
const PROJECT_VIEW_SURFACE_ID = "project-view-surface";
function ProjectViewTabs({
  view,
  onSelect,
}: {
  view: "chat" | ProjectSurfaceView;
  onSelect: (v: "chat" | ProjectSurfaceView) => void;
}) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  function onKeyDown(e: React.KeyboardEvent<HTMLButtonElement>, i: number) {
    let next = -1;
    if (e.key === "ArrowRight") next = (i + 1) % PROJECT_VIEWS.length;
    else if (e.key === "ArrowLeft") next = (i - 1 + PROJECT_VIEWS.length) % PROJECT_VIEWS.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = PROJECT_VIEWS.length - 1;
    if (next < 0) return;
    e.preventDefault();
    refs.current[next]?.focus();
  }
  return (
    <div role="tablist" aria-label="Project views" className="flex items-center gap-2">
      {PROJECT_VIEWS.map((v, i) => {
        const selected = view === v;
        return (
          <button
            key={v}
            ref={(el) => {
              refs.current[i] = el;
            }}
            type="button"
            role="tab"
            aria-selected={selected}
            aria-controls={v === "chat" ? PROJECT_VIEW_CHAT_ID : PROJECT_VIEW_SURFACE_ID}
            tabIndex={selected ? 0 : -1}
            onClick={() => onSelect(v)}
            onKeyDown={(e) => onKeyDown(e, i)}
            // v1.326.0 (calm chat): plain text tabs in the top bar, the open
            // one in ink and the rest muted; no underline, no chip.
            className={`rounded-md px-1.5 py-1 text-[13px] capitalize transition-colors ${
              selected
                ? "font-medium text-zinc-100"
                : "text-zinc-500 hover:text-zinc-200"
            }`}
          >
            {v}
          </button>
        );
      })}
    </div>
  );
}

/** The small "attached files" footer under a user bubble. */
function AttachmentFooter({ names }: { names: string[] }) {
  if (names.length === 0) return null;
  return (
    <div className="mt-1.5 space-y-0.5 border-t border-white/10 pt-1.5">
      {names.map((n, i) => (
        <div key={`${n}-${i}`} className="flex items-center gap-1.5 text-[11px] text-zinc-400">
          <Paperclip size={10} className="shrink-0 text-accent-soft/70" />
          {n}
        </div>
      ))}
    </div>
  );
}

// --------------------------------------------------------------- streaming UI

// Calm chat W1-5 (v1.326.0): the live tool calls are grey one-line rows now
// (LiveToolRows in components/chat/WorkLine.tsx, memoized there for the same
// per-frame reason this list was: v1.257.0 S-02), never a stack of boxes.

/** Drop the agent-lane wait mark (v1.226.0) — every path that ENDS a turn
 *  (finalize, Stop, a hard finalize failure) saves through this, so the mark
 *  never outlives the wait it describes. */
function stripAwaiting(msgs: ChatMessage[]): ChatMessage[] {
  if (!msgs.some((m) => m.awaitingSession)) return msgs;
  return msgs.map((m) => {
    if (!m.awaitingSession) return m;
    const { awaitingSession: _drop, ...rest } = m;
    return rest;
  });
}

/** The session a stored thread was still waiting on when it was last saved
 *  (v1.226.0) — only the LAST bubble counts: a reply after it means the wait
 *  already ended. */
function pendingSessionOf(msgs: ChatMessage[]): string | null {
  const last = msgs[msgs.length - 1];
  return last && typeof last.awaitingSession === "string" && last.awaitingSession
    ? last.awaitingSession
    : null;
}

/** The agent run's live text, subscribed HERE instead of on the page.
 *
 *  v1.257.0 (S-02): the agent lane's counterpart to <LiveReply>. Every token
 *  used to re-render this 8,177-line page and fire its scroll effect, because
 *  `runStream.text` was page state and a dependency of that effect. The text
 *  now lives in the run's store, this component is its only subscriber, and the
 *  growth reports itself for the scroll exactly as the chat lane does.
 *
 *  Renders precisely what the inline expression rendered before: StreamingText
 *  when there is text, nothing when there is not.
 */
function AgentLiveText({ stream, onGrow }: { stream: UseRunStream; onGrow: () => void }) {
  const text = useLiveText(stream);
  useEffect(() => {
    if (text) onGrow();
  }, [text, onGrow]);
  return text ? <StreamingText content={text} /> : null;
}

/** Streamed assistant markdown with a blinking caret pinned after the last line
 *  (a `::after` on the final block, so it sits inline with the running text). */
function StreamingText({ content }: { content: string }) {
  // v1.250.0 (S-03): re-parse only what is still GROWING. Everything before
  // the last blank line that sits outside a code fence is finished markdown —
  // it goes through MemoMarkdown, so a frame's flush re-parses the tail alone
  // instead of the whole reply (cost was O(reply) per update).
  //
  // The split is skipped unless the tail is non-empty: the caret is an
  // `::after` on the LAST child of this wrapper, so an empty tail would hang
  // it on a blank line. Blocks that continue across the boundary (a list, a
  // table) keep their own paragraph, because the cut is always a blank line.
  //
  // v1.348.0: ONE picture group for both parts (MediaGroup draws no element,
  // so the caret's last-child selector is untouched): the lightbox's arrows
  // walk the whole reply, not the settled head and the tail separately.
  const cut = settledSplit(content);
  return (
    <div className="[&>*:last-child]:after:ml-0.5 [&>*:last-child]:after:inline-block [&>*:last-child]:after:h-[0.95em] [&>*:last-child]:after:w-[2px] [&>*:last-child]:after:translate-y-[1px] [&>*:last-child]:after:animate-caret [&>*:last-child]:after:rounded-full [&>*:last-child]:after:bg-accent-soft [&>*:last-child]:after:align-baseline [&>*:last-child]:after:content-['']">
      <MediaGroup>
        {cut > 0 && <MemoMarkdown content={content.slice(0, cut)} />}
        <Markdown content={cut > 0 ? content.slice(cut) : content} />
      </MediaGroup>
    </div>
  );
}

/* ===================================================================== *
 * THE COMPOSER (v1.250.0, S-05)
 *
 * Five values — text, caret, the two dismissals, the highlighted skill row —
 * live in a store instead of the page (lib/composerStore.ts), and the four
 * subtrees that actually read them subscribe here. The page keeps the chrome
 * it always had: the "+" menu, the project control, the mic. Nothing about
 * the markup changes; what changes is who re-renders when a key goes down.
 * ===================================================================== */

/**
 * The TEXT half of picking a skill, in ONE place (v1.250.0, S-05).
 *
 * Both the "/" dropdown's click and the textarea's Enter land here, because
 * they must do the same thing: splice out ONLY the "/token" being typed and
 * keep the rest of the message (v1.105.0 — clearing would eat a prompt the
 * user had already written), then put the caret where the token was. The
 * page's half (arm the chip, persist it with the thread) is its own callback.
 */
function applySkillPick(
  store: ComposerStore,
  tok: ReturnType<typeof slashTokenAt>,
  inputRef: React.RefObject<HTMLTextAreaElement | null>,
): void {
  const next = spliceToken(store.get().text, tok);
  const pos = tok ? tok.start : 0;
  store.setText(next, pos);
  store.setSlashDismissed(false);
  inputRef.current?.focus();
  // The DOM selection has to be fixed after React commits the new value, or
  // the caret lands at the end of the spliced text and the next thing typed
  // goes to the wrong place.
  requestAnimationFrame(() => {
    const el = inputRef.current;
    if (el) el.selectionStart = el.selectionEnd = pos;
  });
}

/** The textarea. The four caret handlers are the ones v1.105.0 measured as
 *  necessary (onSelect alone never fires for a collapsed caret), and the
 *  auto-grow lives here too — it keys off the text, so it belongs with it. */
/** v1.315.0 (phone-composer-cramped): true at Tailwind's `sm` (640px) and up.
 *  Read INSIDE the memoized composer, never on the page (v1.250.0: the page
 *  must not re-render for the composer). It starts true — the server render
 *  and a browser without matchMedia (jsdom) keep the full keyboard hints — and
 *  follows the media query after mount. */
const WIDE_QUERY = "(min-width: 640px)";
function useWideScreen(): boolean {
  const [wide, setWide] = useState(true);
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia(WIDE_QUERY);
    const sync = () => setWide(mq.matches);
    sync();
    if (typeof mq.addEventListener === "function") {
      mq.addEventListener("change", sync);
      return () => mq.removeEventListener("change", sync);
    }
    mq.addListener?.(sync);
    return () => mq.removeListener?.(sync);
  }, []);
  return wide;
}

const ComposerInput = memo(function ComposerInput({
  store,
  inputRef,
  busy,
  skills,
  onSend,
  onStop,
  onSteer,
  onQueue,
  onCycleMode,
  onOpened,
  onPickSkill,
  onTyped,
  onPasteFiles,
  talkingTo = "",
  atKeys,
  escStops = true,
}: {
  store: ComposerStore;
  inputRef: React.RefObject<HTMLTextAreaElement | null>;
  busy: boolean;
  skills: SkillOption[] | null;
  /** v1.328.0: while the "@" menu is open it owns ↑↓, Enter and Esc. The
   *  picker puts its handler here (null while closed); true = handled. */
  atKeys?: React.RefObject<AtKeyHandler | null>;
  onSend: (text: string) => void;
  onStop: () => void;
  /** v1.284.0: the agent(s) the conversation is with — the placeholder says
   *  so, because a box that still reads "Message Iron Jarvis" while the reply
   *  will come from builder is the confusion the strip above it exists to end. */
  talkingTo?: string;
  /** v1.791.0: Ctrl/⌘+Enter while a turn runs sends the box as a STEER note — the
   *  turn reads it at its next step. */
  onSteer?: (text: string) => void;
  /** v1.791.0: Enter while a turn runs holds the box (words and files)
   *  and sends it after the reply finishes. */
  onQueue?: (text: string) => void;
  /** v1.791.0: Shift+Tab cycles ordinary safe approval modes (never into Don't ask). */
  onCycleMode?: () => void;
  /** Called when a "/" token opens — the page fetches the skill catalog once
   *  (v1.250.0, S-05: it used to be an effect on a page-level `slashActive`,
   *  and the page no longer watches the text). Idempotent on its own side. */
  onOpened: () => void;
  /** The page's half of picking a skill: arm the chip, persist it with the
   *  thread. The TEXT half (splice the "/token", place the caret) is the
   *  store's and stays here. */
  onPickSkill: (name: string) => void;
  /** A real keystroke — the page uses it to retire the voice auto-send, which
   *  must never fire for something the user typed by hand. */
  onTyped: () => void;
  /** v1.275.0: files on the clipboard (a screenshot, a copied file) become
   *  attachments exactly as a drop does; text pastes fall through untouched. */
  onPasteFiles: (files: File[]) => void;
  /** 36-a: Esc while a turn runs stops it (the keyboard Stop). False in
   *  Quick Ask's answer window, where Esc hides the window instead. */
  escStops?: boolean;
}) {
  const composerState = useComposer(store);
  const { text, caret } = composerState;
  // v1.315.0: a touch screen has no Enter/Shift/Esc keys to hint at, and on a
  // 390px phone the hints wrapped the placeholder onto three lines.
  const wide = useWideScreen();

  // v1.450.0 (Wave D, item 38): a long pasted message FOLDS. The box keeps
  // its normal height and one line under it says how long the message is,
  // with "Show all N lines"; the text in the store (what is sent) is never
  // cut. The press resets when the message is short again (sent, cleared).
  const lines = useMemo(() => lineCount(text), [text]);
  const long = foldsAt(lines);
  const [showAll, setShowAll] = useState(false);
  useEffect(() => {
    if (!long) setShowAll(false);
  }, [long]);
  const capPx =
    long && showAll && typeof window !== "undefined"
      ? Math.max(FOLDED_BOX_PX, Math.round(window.innerHeight * SHOWN_BOX_SHARE))
      : FOLDED_BOX_PX;

  // Auto-grow to fit multi-line text (up to the cap) and shrink back
  // when it is cleared on send, so a Shift+Enter draft is never trapped in
  // one row. Runs on every text change, including the programmatic reset.
  useLayoutEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.maxHeight = `${capPx}px`;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, capPx)}px`;
  }, [text, inputRef, capPx]);

  // The "/" menu's one open rule (lib/composerMenus), as the picker reads it.
  const slashToken = slashMenuOpen(composerState, busy) ? slashTokenAt(text, caret) : null;
  const slashActive = slashToken !== null;
  const slashQuery = slashToken?.query ?? "";
  // Ask the page for the catalog the first time a "/" token opens.
  const openedRef = useRef(onOpened);
  openedRef.current = onOpened;
  useEffect(() => {
    if (slashActive) openedRef.current();
  }, [slashActive]);
  const skillMatches = useMemo(() => {
    if (!slashActive) return [] as SkillOption[];
    const list = skills ?? [];
    return slashQuery
      ? list.filter(
          (s) =>
            s.name.toLowerCase().includes(slashQuery) ||
            (s.description || "").toLowerCase().includes(slashQuery),
        )
      : list;
  }, [slashActive, slashQuery, skills]);

  /** Select a skill: chip on, the "/token" being typed consumed — ONLY that
   *  token, so a prompt already written is never eaten (v1.105.0). */
  function pickSkill(name: string) {
    const tok = slashToken;
    const next = spliceToken(text, tok);
    const pos = tok ? tok.start : 0;
    store.setText(next, pos);
    store.setSlashDismissed(false);
    onPickSkill(name);
    inputRef.current?.focus();
    // The DOM selection has to be fixed after React commits the new value, or
    // the caret lands at the end and the next thing typed goes elsewhere.
    requestAnimationFrame(() => {
      const el = inputRef.current;
      if (el) el.selectionStart = el.selectionEnd = pos;
    });
  }

  function onKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    // Ignore keystrokes mid-IME-composition (CJK / accented input): Enter is
    // confirming a candidate, not sending a half-finished message.
    // v1.322.0: Safari reports an IME commit as keyCode 229 with
    // isComposing already false (borrowed from assistant-ui's isCompositionKey).
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    // While the "/" skill dropdown is open it owns the navigation keys.
    if (slashActive) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        store.setSkillIndex((i) => Math.min(i + 1, Math.max(skillMatches.length - 1, 0)));
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        store.setSkillIndex((i) => Math.max(i - 1, 0));
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        store.setSlashDismissed(true);
        return;
      }
      // Enter picks the highlighted skill; with no match it falls through and
      // sends the literal "/…" text like any other message.
      if (e.key === "Enter" && !e.shiftKey && skillMatches.length > 0) {
        e.preventDefault();
        const idx = Math.min(store.get().skillIndex, skillMatches.length - 1);
        pickSkill(skillMatches[idx].name);
        return;
      }
    }
    // v1.328.0: the "@" menu (agents, chats, app files) — it yields to the
    // "/" menu, so it is only asked when that one is closed.
    if (!slashActive && atKeys?.current?.(e)) return;
    // Escape cancels an in-flight turn (keyboard "Stop") without leaving the composer.
    // 36-a: not in Quick Ask's answer window, where Esc hides the window and
    // the reply carries on (lib/quickAnswer); Stop is still its button.
    if (e.key === "Escape" && busy && escStops) {
      e.preventDefault();
      onStop();
      return;
    }
    // v1.791.0: Shift+Tab cycles ordinary safe approval modes (never into Don't
    // ask, never hijacking Ctrl/⌘/Alt+Shift+Tab or an open "/" / "@" menu).
    if (
      e.key === "Tab" &&
      e.shiftKey &&
      !e.ctrlKey &&
      !e.metaKey &&
      !e.altKey &&
      !slashActive &&
      !atKeys?.current &&
      onCycleMode
    ) {
      e.preventDefault();
      onCycleMode();
      return;
    }
    // v1.791.0 unified keys: Enter sends (or queues while busy); Ctrl/⌘+Enter
    // steers the running reply now; Shift+Enter always inserts a newline.
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      if (busy && onSteer && (e.ctrlKey || e.metaKey)) {
        onSteer(store.get().text);
        return;
      }
      if (busy && onQueue) {
        onQueue(store.get().text);
        return;
      }
      if (busy && onSteer) {
        onSteer(store.get().text);
        return;
      }
      onSend(store.get().text);
    }
  }

  return (
    <>
    <textarea
      ref={inputRef}
      value={text}
      onChange={(e) => {
        onTyped(); // typed — never auto-send
        store.type(e.target.value, e.target.selectionStart ?? e.target.value.length);
      }}
      // Caret moves that onChange never sees: arrow keys, clicking into the
      // middle of the text, Home/End, drag-select. All four are wired because
      // React's onSelect ALONE does not fire for a collapsed caret — measured
      // in a real browser, the DOM selectionStart went 21 -> 8 on ArrowLeft
      // while the tracked value stayed at 21, so the picker refused to reopen
      // when you moved back into an earlier "/word". keyup and click are the
      // ones that actually fire for that; onSelect is kept for drag-selection
      // and onFocus for tabbing back in.
      onKeyUp={(e) => store.setCaret(e.currentTarget.selectionStart ?? 0)}
      onClick={(e) => store.setCaret(e.currentTarget.selectionStart ?? 0)}
      onFocus={(e) => store.setCaret(e.currentTarget.selectionStart ?? 0)}
      onSelect={(e) => store.setCaret(e.currentTarget.selectionStart ?? 0)}
      onKeyDown={onKeyDown}
      onPaste={(e) => {
        // v1.275.0: Ctrl+V of a screenshot or a copied file. There was no
        // paste handler at all — the most-used attach path in every other
        // chat app meant "save to disk, then + → Attach" here.
        const files = Array.from(e.clipboardData?.files ?? []);
        if (files.length === 0) return; // plain text: the browser's own paste
        e.preventDefault();
        onPasteFiles(files);
      }}
      autoFocus
      rows={1}
      aria-label="Message"
      // v1.326.0 (calm chat): the keys moved to the quiet line under the
      // card (from sm up), so the box only says who it talks to.
      // v1.450.0 (Wave D, item 38): while a reply runs the box says what
      // Enter does now — a note to the reply, Ctrl+Enter waits for its end.
      placeholder={
        busy && onSteer
          ? wide && onQueue
            ? STEER_PLACEHOLDER_WIDE
            : STEER_PLACEHOLDER_NARROW
          : talkingTo
            ? wide
              ? `Message ${talkingTo}…  (@ to bring in someone else · Back to Jarvis above)`
              : `Message ${talkingTo}…`
            : "Message Iron Jarvis…"
      }
      // v1.326.0 (calm chat W1-2): the box is the top of the composer card,
      // not a field of its own: no border, no fill, quiet on mouse click,
      // with a subtle keyboard focus-visible cue for Tab navigation.
      className="block max-h-40 min-h-[2.75rem] w-full resize-none rounded-t-[24px] bg-transparent px-[18px] pb-1 pt-3 text-sm leading-6 text-zinc-100 caret-accent outline-none placeholder:text-zinc-500 focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-accent/40"
    />
    {long && (
      <div
        data-testid="composer-fold"
        className="flex flex-wrap items-center gap-x-2 px-[18px] pb-1 text-[12px] text-zinc-500"
      >
        <span>{foldWords(lines)}</span>
        <button
          type="button"
          data-testid="composer-fold-toggle"
          aria-expanded={showAll}
          onClick={() => {
            setShowAll((v) => !v);
            inputRef.current?.focus({ preventScroll: true });
          }}
          className="rounded-sm text-accent-soft underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
        >
          {showAll ? SHOW_LESS_WORDS : showAllWords(lines)}
        </button>
      </div>
    )}
    </>
  );
});

/** The "/" skill picker — floats above the composer. Renders from the same
 *  token rule as the textarea's own; both read the store, so they cannot
 *  disagree about which "/word" the caret is in. */
const SlashPicker = memo(function SlashPicker({
  store,
  busy,
  skills,
  inputRef,
  onOpened,
  onPick,
  prompts,
  onPickPrompt,
}: {
  store: ComposerStore;
  busy: boolean;
  skills: SkillOption[] | null;
  inputRef: React.RefObject<HTMLTextAreaElement | null>;
  /** Same one-shot catalog load the textarea asks for — whichever notices the
   *  open token first wins, and the page's ref makes the other a no-op. */
  onOpened: () => void;
  onPick: (name: string) => void;
  /** v1.324.0: the prompts the user's apps offer (null = not loaded yet). */
  prompts: PackPrompt[] | null;
  /** Picking one consumes the "/token" and opens its little form. */
  onPickPrompt: (p: PackPrompt) => void;
}) {
  const composerState = useComposer(store);
  const { text, caret, skillIndex } = composerState;
  // One open rule (lib/composerMenus) shared with the "@" menu and the Jump
  // to latest pill, so a change to it cannot leave the pill out of step.
  const slashToken = slashMenuOpen(composerState, busy) ? slashTokenAt(text, caret) : null;
  const slashQuery = slashToken?.query ?? "";
  const openedRef = useRef(onOpened);
  openedRef.current = onOpened;
  useEffect(() => {
    if (slashToken !== null) openedRef.current();
  }, [slashToken !== null]); // eslint-disable-line react-hooks/exhaustive-deps
  // Keep the highlighted row pinned to the top as the query changes — moved
  // here with the query it watches (v1.250.0, S-05).
  useEffect(() => {
    store.setSkillIndex(0);
  }, [slashQuery, slashToken !== null, store]); // eslint-disable-line react-hooks/exhaustive-deps
  if (slashToken === null) return null;
  const list = skills ?? [];
  // ALL matches — the dropdown scrolls. (An 8-row cap made the picker look
  // like it wasn't loading the whole skill library.)
  const skillMatches = slashQuery
    ? list.filter(
        (s) =>
          s.name.toLowerCase().includes(slashQuery) ||
          (s.description || "").toLowerCase().includes(slashQuery),
      )
    : list;
  const promptMatches = (prompts ?? []).filter(
    (p) =>
      !slashQuery ||
      p.name.toLowerCase().includes(slashQuery) ||
      (p.title || "").toLowerCase().includes(slashQuery) ||
      (p.description || "").toLowerCase().includes(slashQuery),
  );
  function pickPrompt(p: PackPrompt) {
    const cur = store.get();
    store.setText(spliceToken(cur.text, slashToken), slashToken ? slashToken.start : 0);
    store.setSlashDismissed(false);
    onPickPrompt(p);
  }

  return (
    <div className="absolute bottom-full left-3 right-3 z-20 mb-2 overflow-hidden rounded-xl border border-white/10 bg-ink-900 shadow-lg shadow-black/40">
      {promptMatches.length > 0 && (
        <div role="listbox" aria-label="Prompts from your apps" className="max-h-40 overflow-y-auto border-b border-white/[0.06] p-1">
          <div className="px-2.5 pb-1 pt-1.5 text-[10px] font-semibold uppercase tracking-wide text-zinc-500">
            From your apps
          </div>
          {promptMatches.map((p) => (
            <button
              key={`${p.pack}/${p.name}`}
              type="button"
              role="option"
              aria-selected={false}
              data-testid="pack-prompt-option"
              onClick={() => pickPrompt(p)}
              title={p.description}
              className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-zinc-300 transition-colors hover:bg-accent/[0.12] hover:text-accent-soft"
            >
              <Blocks size={12} className="shrink-0 text-accent-soft/70" />
              <span className="shrink-0 text-[12px]">{p.title || p.name}</span>
              <span className="shrink-0 text-[10px] text-zinc-600">{p.pack}</span>
              <span className="truncate text-[11px] text-zinc-500">{p.description}</span>
            </button>
          ))}
        </div>
      )}
      {skills === null ? (
        <p className="px-3 py-2.5 text-xs text-zinc-500">Loading skills…</p>
      ) : skillMatches.length === 0 ? (
        <p className="px-3 py-2.5 text-xs text-zinc-500">no matching skill</p>
      ) : (
        <div role="listbox" aria-label="Skills" className="max-h-72 overflow-y-auto p-1">
          <div className="px-2.5 pb-1 pt-1.5 text-[10px] font-semibold uppercase tracking-wide text-zinc-500">
            {skillMatches.length} skill{skillMatches.length === 1 ? "" : "s"}
            {slashQuery ? " matching" : ""}. ↑↓ + Enter, or keep typing
          </div>
          {skillMatches.map((s, i) => (
            <button
              key={s.name}
              type="button"
              role="option"
              aria-selected={i === skillIndex}
              ref={(el) => {
                if (i === skillIndex) el?.scrollIntoView({ block: "nearest" });
              }}
              onClick={() => onPick(s.name)}
              onMouseEnter={() => store.setSkillIndex(i)}
              title={s.description}
              className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors ${
                i === skillIndex ? "bg-accent/[0.12] text-accent-soft" : "text-zinc-300"
              }`}
            >
              <Sparkles size={12} className="shrink-0 text-accent-soft/70" />
              <span className="shrink-0 font-mono text-[12px]">{s.name}</span>
              <span className="truncate text-[11px] text-zinc-500">{s.description}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
});

/** v1.329.0: one heading for every "@" menu section, calm and in sentence
 *  case ("Agents", "Files", "Chats"), with a quiet plain hint beside it. */
function AtSectionHead({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="flex items-baseline gap-2 px-2.5 pb-1 pt-1.5">
      <span className="shrink-0 text-[11px] font-medium text-zinc-400">{title}</span>
      {hint && <span className="min-w-0 truncate text-[11px] text-zinc-600">{hint}</span>}
    </div>
  );
}

/** v1.328.0: the "@" menu's key handler. The picker owns it (it knows the
 *  rows); the textarea's keydown asks it first while the menu is open.
 *  Returns true when the key was handled. */
type AtKeyHandler = (e: React.KeyboardEvent<HTMLTextAreaElement>) => boolean;

/** The "@" picker: agents (v1.150.0), app files (v1.324.0) and saved chats
 *  (v1.328.0). Same shape as the "/" picker — one affordance grammar for
 *  both — and it yields to it when both could open. ↑↓ move across every
 *  section in the order drawn, Enter picks, Esc closes. */
const AtPicker = memo(function AtPicker({
  store,
  busy,
  mentionable,
  resources,
  onOpened,
  onPickResource,
  inputRef,
  openChatId,
  chatRefs,
  onPickChat,
  keysRef,
  filesRoot,
  attachedPaths,
  onPickEntry,
  chatProjectName,
}: {
  store: ComposerStore;
  busy: boolean;
  mentionable: MentionableAgent[] | null;
  /** v1.324.0: files and records the user's apps offer (null = not loaded). */
  resources: PackResource[] | null;
  /** The "@" token opened — the page loads the apps' list (cached). */
  onOpened: () => void;
  /** Picking one consumes the "@token" and attaches it to the next message. */
  onPickResource: (r: PackResource) => void;
  inputRef: React.RefObject<HTMLTextAreaElement | null>;
  /** v1.328.0: the saved chat this page has open — never offered. */
  openChatId: string | null;
  /** v1.328.0: the chats already picked (not offered again). */
  chatRefs: ChatRefPick[];
  /** v1.328.0: picking a chat adds a chip; the message text is untouched
   *  apart from the "@token" being consumed. */
  onPickChat: (c: ChatRefPick) => void;
  /** v1.328.0: where this picker puts its key handler for the textarea. */
  keysRef: React.RefObject<AtKeyHandler | null>;
  /** v1.329.0: the active project's folder (null = no project, or its folder
   *  is missing): its files and folders are offered under "Files". */
  filesRoot: string | null;
  /** v1.329.0: paths already attached to the next message (not offered). */
  attachedPaths: readonly string[];
  /** v1.329.0: a file is attached like "+ Attach"; a folder becomes the
   *  working folder like "+ Choose a working folder". */
  onPickEntry: (e: ProjectEntry) => void;
  /** v1.329.0: the project a saved chat belongs to, by name, when known. */
  chatProjectName: (c: ChatRefPick) => string | null;
}) {
  const composerState = useComposer(store);
  const { text, caret, atDismissed } = composerState;
  const atToken = busy || atDismissed ? null : tokenAt(text, caret, "@");
  // v1.329.0: one definition with the "Jump to latest" pill, which hides
  // while this menu (or the "/" one) is open (lib/composerMenus).
  const slashOpen = slashMenuOpen(composerState, busy);
  const open = atMenuOpen(composerState, busy);
  const openedRef = useRef(onOpened);
  openedRef.current = onOpened;
  useEffect(() => {
    if (open) openedRef.current();
  }, [open]);
  const typed = open ? (atToken?.query ?? "") : "";
  // Asked at once each time the menu opens, then again as the query changes.
  const chatRows = useChatRefSearch(open, typed, openChatId);
  // v1.329.0: the project folder's files, listed once each time the menu
  // opens (typing narrows that list).
  const projectListing = useProjectFiles(open, filesRoot);
  // The highlighted row, across every section; back to the top as the query
  // changes or the menu reopens.
  const [active, setActive] = useState(0);
  const activeRef = useRef(0);
  activeRef.current = active;
  useEffect(() => {
    setActive(0);
  }, [typed, open]);
  // v1.328.0 fix round: the menu opens where it has room. On a NEW chat the
  // card is centred and the section that clips the menu starts just above it,
  // so a tall menu opening upward lost its first rows off the top. The fit
  // measures the card against that edge (before paint) and picks the side and
  // a height that keep every row reachable by scrolling inside the menu.
  const menuRef = useRef<HTMLDivElement | null>(null);
  const fit = useAtMenuFit(menuRef, open, `${chatRefs.length}|${text.length}`);
  if (atToken === null || slashOpen) {
    keysRef.current = null;
    return null;
  }
  const atQuery = atToken.query ?? "";
  const list = mentionable ?? [];
  const agentMatches = atQuery
    ? list.filter(
        (a) =>
          a.mention.toLowerCase().includes(atQuery) ||
          (a.description || "").toLowerCase().includes(atQuery),
      )
    : list;
  const resourceMatches = (resources ?? [])
    .filter(
      (r) =>
        !atQuery ||
        (r.name || "").toLowerCase().includes(atQuery) ||
        (r.title || "").toLowerCase().includes(atQuery) ||
        r.uri.toLowerCase().includes(atQuery),
    )
    .slice(0, 50);
  const chatMatches = visibleChatRefRows(chatRows, chatRefs, openChatId, atQuery);
  // v1.329.0: the project's files and folders matching what is typed.
  const fileMatches = filesRoot
    ? matchProjectEntries(projectListing, atQuery, attachedPaths, Infinity)
    : [];
  // With full room each section keeps its own short scroll, so agents and
  // chats are both in view at once. When the fit squeezed the menu, those
  // inner scrolls would nest inside a small one: the sections drop their caps
  // and the menu scrolls as one list.
  const roomy = !fit || fit.maxHeight >= AT_MENU_ROOMY_PX;
  // ... and then the agents alone would fill it (a new chat, where pointing at
  // an earlier chat is most likely), with the Chats section below the fold.
  // So while a section further down matches (Files, Chats), the sections
  // above it keep only their first rows and say how many more there are;
  // typing narrows them as before.
  const squeezed = !roomy && fit ? squeezedLeadRows(fit.maxHeight) : Infinity;
  const lead = chatMatches.length > 0 || fileMatches.length > 0 ? squeezed : Infinity;
  const fileLead = Math.min(chatMatches.length > 0 ? squeezed : Infinity, AT_FILES_ROWS_MAX);
  const resourceShown = resourceMatches.slice(0, lead);
  const agentShown = mentionable === null ? [] : agentMatches.slice(0, lead);
  const fileShown = fileMatches.slice(0, fileLead);
  const resourceMore = resourceMatches.length - resourceShown.length;
  const agentMore = mentionable === null ? 0 : agentMatches.length - agentShown.length;
  const fileMore = fileMatches.length - fileShown.length;
  const tok = atToken;

  function pickResource(r: PackResource) {
    const cur = store.get();
    store.setText(spliceToken(cur.text, tok), tok.start);
    store.setAtDismissed(false);
    onPickResource(r);
  }
  function pickAgent(a: MentionableAgent) {
    const cur = store.get();
    store.setText(spliceToken(cur.text, tok) + `@${a.mention} `);
    store.setAtDismissed(false);
  }
  /** A chat becomes a chip, never words in the message: only the "@token"
   *  is consumed, the caret goes back where it was, the box keeps focus. */
  function pickChat(c: ChatRefPick) {
    const cur = store.get();
    const pos = tok.start;
    store.setText(spliceToken(cur.text, tok), pos);
    store.setAtDismissed(false);
    onPickChat(c);
    inputRef.current?.focus();
    requestAnimationFrame(() => {
      const el = inputRef.current;
      if (el) el.selectionStart = el.selectionEnd = pos;
    });
  }
  /** v1.329.0: a file or folder, like a chat, is never words in the message:
   *  only the "@token" is consumed and the caret goes back where it was. */
  function pickEntry(e: ProjectEntry) {
    const cur = store.get();
    const pos = tok.start;
    store.setText(spliceToken(cur.text, tok), pos);
    store.setAtDismissed(false);
    onPickEntry(e);
    inputRef.current?.focus();
    requestAnimationFrame(() => {
      const el = inputRef.current;
      if (el) el.selectionStart = el.selectionEnd = pos;
    });
  }

  // Every row in the order it is drawn — the keys walk this one list.
  const rows: { key: string; pick: () => void }[] = [
    ...resourceShown.map((r) => ({ key: `res:${r.pack}/${r.uri}`, pick: () => pickResource(r) })),
    ...agentShown.map((a) => ({
      key: `agent:${a.name}`,
      pick: () => pickAgent(a),
    })),
    ...fileShown.map((f) => ({ key: `${f.kind}:${f.path}`, pick: () => pickEntry(f) })),
    ...chatMatches.map((c) => ({ key: `chat:${c.id}`, pick: () => pickChat(c) })),
  ];
  const activeIdx = rows.length ? Math.min(active, rows.length - 1) : -1;
  const rowIndex = new Map(rows.map((r, i) => [r.key, i]));
  const rowProps = (key: string) => {
    const i = rowIndex.get(key) ?? -1;
    const on = i === activeIdx;
    return {
      "aria-selected": on,
      "data-active": on ? "true" : undefined,
      ref: (el: HTMLButtonElement | null) => {
        if (on) el?.scrollIntoView({ block: "nearest" });
      },
      onMouseEnter: () => setActive(i),
      className: `flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-accent/[0.12] hover:text-accent-soft ${
        on ? "bg-accent/[0.12] text-accent-soft" : "text-zinc-300"
      }`,
    };
  };
  keysRef.current = (e) => {
    const n = rows.length;
    if (e.key === "Escape") {
      e.preventDefault();
      store.setAtDismissed(true);
      return true;
    }
    if (n === 0) return false; // nothing to move over or pick: Enter sends
    const cur = Math.min(activeRef.current, n - 1);
    if (e.key === "ArrowDown") {
      e.preventDefault();
      const next = Math.min(cur + 1, n - 1);
      activeRef.current = next;
      setActive(next);
      return true;
    }
    if (e.key === "ArrowUp") {
      e.preventDefault();
      const next = Math.max(cur - 1, 0);
      activeRef.current = next;
      setActive(next);
      return true;
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      rows[cur].pick();
      return true;
    }
    return false;
  };
  const chatsFull = chatRefs.length >= CHAT_REFS_MAX;
  const below = fit?.side === "below";
  const sectionCap = (cls: string) => (roomy ? `${cls} overflow-y-auto` : "");
  // v1.329.0 (W8 J2): each chat row's ONE quiet part, the chat lists' rule
  // (lib/chatRefsRows): the age, or for a title another row shares, one
  // short time or day in its place.
  const chatParts = chatRefRowParts(chatMatches, Date.now());

  return (
    <div
      ref={menuRef}
      data-testid="at-menu"
      data-side={below ? "below" : "above"}
      style={fit ? { maxHeight: fit.maxHeight } : undefined}
      className={`absolute left-3 right-3 z-20 ${
        below ? "top-full mt-2" : "bottom-full mb-2"
      } max-h-[min(28rem,60vh)] overflow-y-auto rounded-xl border border-white/10 bg-ink-900 shadow-lg shadow-black/40`}
    >
      {resourceMatches.length > 0 && (
        <div role="listbox" aria-label="From your apps" className={`${sectionCap("max-h-40")} border-b border-white/[0.06] p-1`}>
          <AtSectionHead title="From your apps" hint="Attach to your next message" />
          {resourceShown.map((r) => (
            <button
              key={`${r.pack}/${r.uri}`}
              type="button"
              role="option"
              data-testid="pack-resource-option"
              {...rowProps(`res:${r.pack}/${r.uri}`)}
              onClick={() => pickResource(r)}
              title={r.description || r.uri}
            >
              <FileText size={12} className="shrink-0 text-accent-soft/70" />
              <span className="shrink-0 text-[12px]">{r.title || r.name || r.uri}</span>
              <span className="shrink-0 text-[10px] text-zinc-600">{r.pack}</span>
              <span className="truncate text-[11px] text-zinc-500">{r.description}</span>
            </button>
          ))}
          {resourceMore > 0 && (
            <p data-testid="at-menu-more-resources" className="px-2.5 py-1 text-[11px] text-zinc-500">
              {resourceMore} more from your apps, type to narrow
            </p>
          )}
        </div>
      )}
      {mentionable === null ? (
        <p className="px-3 py-2.5 text-xs text-zinc-500">Loading agents…</p>
      ) : agentMatches.length === 0 ? (
        // v1.328.0: when chats (v1.329.0: or files) match, the empty agents
        // line is noise.
        chatMatches.length === 0 &&
        fileMatches.length === 0 && (
          <p className="px-3 py-2.5 text-xs text-zinc-500">
            No agent by that name. Add one on the Agents page.
          </p>
        )
      ) : (
        <div
          role="listbox"
          aria-label="Agents"
          className={`${sectionCap(chatMatches.length > 0 || fileMatches.length > 0 ? "max-h-40" : "max-h-72")} p-1`}
        >
          {/* v1.329.0: a calm heading in sentence case, like Chats. */}
          <AtSectionHead title="Agents" hint="Answer in place of Iron Jarvis" />
          {agentShown.map((a) => (
            <button
              key={a.name}
              type="button"
              role="option"
              {...rowProps(`agent:${a.name}`)}
              onClick={() => pickAgent(a)}
              title={a.description}
            >
              <Bot size={12} className="shrink-0 text-accent-soft/70" />
              {/* v1.329.0: the agent's name in words, in the normal font;
                  the "@name" you type stays as a muted hint. */}
              <span data-testid="at-agent-name" className="max-w-[12rem] shrink-0 truncate text-[12px]">
                {atAgentName(a)}
              </span>
              <span data-testid="at-agent-mention" className="shrink-0 text-[11px] text-zinc-500">
                @{a.mention}
              </span>
              {/* Where it runs + whether it can actually take work. An offline
                  remote is LISTED, not hidden — "my agent isn't in the list"
                  is the worse failure. */}
              <span className="hidden shrink-0 text-[10px] text-zinc-600 sm:inline">
                {a.kind === "remote" ? "remote" : a.kind === "dynamic" ? "custom" : "built-in"}
              </span>
              {!a.healthy && (
                <span className="shrink-0 text-[10px] text-tone-warn">offline</span>
              )}
              <span className="truncate text-[11px] text-zinc-500">{a.description}</span>
            </button>
          ))}
          {agentMore > 0 && (
            <p data-testid="at-menu-more-agents" className="px-2.5 py-1 text-[11px] text-zinc-500">
              {agentMore} more agent{agentMore === 1 ? "" : "s"}, type to narrow
            </p>
          )}
        </div>
      )}
      {/* v1.329.0: FILES in the active project's folder (GET /fs/files, the
          Files tab's own query). A file is attached like "+ Attach"; a folder
          becomes the working folder like "+ Choose a working folder". No
          project, or nothing matching, draws nothing. */}
      {fileMatches.length > 0 && (
        <div
          role="listbox"
          aria-label="Files"
          data-testid="at-menu-files"
          className={`${sectionCap("max-h-48")} border-t border-white/[0.06] p-1`}
        >
          <AtSectionHead title="Files" hint="A file is attached, a folder becomes the working folder" />
          {fileShown.map((f) => {
            const where = entryWhere(f);
            return (
              <button
                key={`${f.kind}:${f.path}`}
                type="button"
                role="option"
                data-testid="at-file-option"
                data-kind={f.kind}
                {...rowProps(`${f.kind}:${f.path}`)}
                onClick={() => pickEntry(f)}
                title={f.kind === "folder" ? `Work in ${f.path}` : `Attach ${f.path}`}
              >
                {f.kind === "folder" ? (
                  <Folder size={12} className="shrink-0 text-accent-soft/70" />
                ) : (
                  <FileText size={12} className="shrink-0 text-accent-soft/70" />
                )}
                <span data-testid="at-file-name" className="min-w-0 truncate text-[12px]">
                  {f.name}
                </span>
                {where && (
                  <span className="ml-auto min-w-0 shrink truncate pl-2 text-[11px] text-zinc-500">
                    {where}
                  </span>
                )}
              </button>
            );
          })}
          {fileMore > 0 && (
            <p data-testid="at-menu-more-files" className="px-2.5 py-1 text-[11px] text-zinc-500">
              {fileMore} more in this project, type to narrow
            </p>
          )}
        </div>
      )}
      {/* v1.328.0: SAVED CHATS (GET /chat/threads/search-refs). A pick is a
          chip in the composer card, read with the next message. Nothing is
          drawn while the first answer is on its way or when none match. */}
      {chatMatches.length > 0 && (
        <div
          role="listbox"
          aria-label="Chats"
          data-testid="at-menu-chats"
          className={`${sectionCap("max-h-48")} border-t border-white/[0.06] p-1`}
        >
          <AtSectionHead
            title="Chats"
            hint={
              chatsFull
                ? `${CHAT_REFS_FULL_NOTE}. Remove one to add another.`
                : "Read with your next message"
            }
          />
          {chatMatches.map((c) => {
            const part = chatParts.get(c.id);
            // The project, when known, stays on the row's tooltip; the row
            // itself draws one quiet part, like the chat lists.
            const project = (chatProjectName(c) ?? "").trim();
            return (
              <button
                key={c.id}
                type="button"
                role="option"
                data-testid="chat-ref-option"
                {...rowProps(`chat:${c.id}`)}
                onClick={() => pickChat(c)}
                title={project ? `${c.title} (${project})` : c.title}
              >
                <MessageSquare size={12} className="shrink-0 text-accent-soft/70" />
                <span data-testid="chat-ref-title" className="min-w-0 flex-1 truncate text-[12px]">
                  {c.title}
                </span>
                {/* v1.329.0 (W8 J2): a title of its own shows its age (the
                    list's "12m / 3h"); a shared title shows one short time
                    or day in its place, the exact time on hover. Never
                    both. */}
                {part ? (
                  <time
                    dateTime={c.updatedAt || undefined}
                    data-testid={part.kind === "twin" ? "chat-ref-twin" : "chat-ref-age"}
                    title={part.tooltip || undefined}
                    className="shrink-0 pl-2 text-[11px] tabular-nums text-zinc-500"
                  >
                    {part.text}
                  </time>
                ) : null}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
});

/** The send ARROW: a round button at the right end of the composer's toolbar.
 *  v1.326.0 (calm chat): always in its place, quiet and disabled until there
 *  is something to send (text or an attachment), then the accent. Subscribed
 *  because its look is a function of the text. */
const SendArrow = memo(function SendArrow({
  store,
  busy,
  hasAttachments,
  onSend,
}: {
  store: ComposerStore;
  busy: boolean;
  hasAttachments: boolean;
  onSend: (text: string) => void;
}) {
  const { text } = useComposer(store);
  // v1.275.0: a file alone is a message.
  const ready = !busy && Boolean(text.trim() || hasAttachments);
  // v1.450.0 (Wave D, item 38): a greyed Send says what it waits for.
  const why = ready ? null : whyDisabled(busy && "Wait for this reply to finish, or press Stop.", SEND_NEEDS_WORDS);
  return (
    <button
      type="button"
      onClick={() => onSend(store.get().text)}
      disabled={!ready}
      aria-label="Send"
      title={why ?? "Send (Enter)"}
      // ml-auto pins Send to the right end of the toolbar whatever wraps.
      // Only a message ready to go wears the accent (one primary per view).
      className={`ml-auto grid h-[34px] w-[34px] shrink-0 place-items-center rounded-full p-0 ${
        ready ? "btn-accent" : "cursor-not-allowed bg-white/[0.06] text-zinc-500"
      }`}
    >
      {busy ? <LoaderInline /> : <ArrowUp size={16} strokeWidth={2.4} />}
    </button>
  );
});

/** Voice Chat auto-send (headless). Once dictated text settles — no interim
 *  words, nothing being transcribed — send it. Web Speech finalizes eagerly,
 *  so give the speaker a moment; the server engine already waited out 1.4s of
 *  silence before finalizing, so send almost immediately.
 *
 *  It lives in its own component purely so that watching the TEXT does not
 *  re-render the page: the effect needs every keystroke, the page does not. */
const VoiceAutoSend = memo(function VoiceAutoSend({
  store,
  armed,
  delayMs,
  onSend,
}: {
  store: ComposerStore;
  /** Every condition the page owns, already ANDed: voice mode on, not busy,
   *  not speaking, nothing interim/processing/errored — and the last text
   *  came from the microphone rather than the keyboard. */
  armed: boolean;
  /** The dictation engine's settle delay, in ms — 350 for the server engine
   *  (it already waited out 1.4s of silence), 1500 for Web Speech. */
  delayMs: number;
  onSend: (text: string) => void;
}) {
  const { text } = useComposer(store);
  const onSendRef = useRef(onSend);
  onSendRef.current = onSend;
  useEffect(() => {
    if (!armed) return;
    const t = text.trim();
    if (!t) return;
    const timer = setTimeout(() => onSendRef.current(store.get().text), delayMs);
    return () => clearTimeout(timer);
  }, [armed, text, delayMs, store]);
  return null;
});

/** What a message row may ask the page to do. ONE object, built once with
 *  stable callbacks, so a row's props only change when its own message does
 *  (v1.250.0, S-05). */
export interface RowHandlers {
  retryTask: (task: string) => void;
  /** v1.402.0: "Keep going" under a run that stopped for real at its step
   *  limit — continue THAT run's session with its conversation kept
   *  (POST /sessions/{id}/continue with `resume`), followed here like any
   *  hand-off. */
  keepGoing: (session: string) => void;
  /** v1.325.0: `choice` = "Try again with…" another model, for this turn. */
  regenerate: (choice?: string) => void;
  /** v1.325.0: show version `to` of the conversation from message `index`. */
  switchVersion: (index: number, to: number) => void;
  /** v1.323.0: carry on the newest reply where it was cut off. */
  continueReply: () => void;
  /** v1.323.0: read reply `index` aloud (a second press stops it). */
  readAloud: (index: number) => void;
  /** v1.278.0: put a sent message back in the box (with its files) and drop
   *  everything after it — the resend is a fresh turn over what preceded it. */
  editMessage: (index: number) => void;
  /** v1.284.0: "Have builder do this" — the panel seat proposed; a REAL
   *  session of that agent carries it out, with the conversation as recap. */
  handOff: (index: number) => void;
  /** Fourth review C-DT-3: "Start it now" under line `index`, a hand-off
   *  that did not start — the run for the same question, under the turn's
   *  name (the one-run-per-hand-off guard reuses a run already made). */
  startHandOff: (index: number) => void;
  /** v1.305.0: the user answered the suggestion under reply `index` — store
   *  the answer on that message and save it. */
  settleSuggestion: (index: number, next: ChatSuggestion) => void;
  /** v1.499.0: the owner answered "Is Hartleys a client?" under reply
   *  `index` — store the answer on that message and save it. */
  settleClientQuestion: (index: number, next: ChatClientQuestion) => void;
  /** 03-b: the owner answered the suggestion line under reply `index` —
   *  store the answer on that message and save it. */
  settleWorkNotice: (index: number, next: ChatWorkNotice) => void;
  /** 19-c: the owner answered the repeat line under reply `index` — store
   *  the answer on that message and save it. */
  settleRepeatLine: (index: number, next: ChatRepeatLine) => void;
  /** Next leaps 41-b: the owner answered a paired computer's question on
   *  line `index` (or it can no longer be answered) — store it on that
   *  message and save it. */
  settlePeerQuestion: (index: number, next: ChatPeerQuestion) => void;
  /** Next leaps 15-a: reply `index`'s "From memory" pop-up was shown — mark
   *  it on the message (saved) so its items never bring it back by itself. */
  memoryShown: (index: number) => void;
  /** Next leaps 15-a: the pop-up that opened by itself went away. */
  memoryPopDone: () => void;
  /** Redesign S3/S4: a settings card under reply `index` changed (Undo
   *  pressed, credential saved) — store it on the message and save. */
  settleConfigCard: (index: number, cardIndex: number, next: ConfigCard) => void;
  /** v1.351.0 (G15): Continue on an app's card under reply `index` — the app
   *  is on for this chat; send the user's task on. */
  continueConnected: (index: number, cardIndex: number) => void;
  /** Readiness 12B (G15): Continue under reply `index` after the app it
   *  offered to connect was connected somewhere else. */
  continueElsewhere: (index: number) => void;
  /** v1.564.0 (idea 31-a): this chat's id and Local only, read at a sorting
   *  plan card's press (a new chat's first reply is named after its save). */
  chatScope: () => StackScope;
  /** v1.426.0 (Wave 6, E2): a door under reply `index` was pressed — the
   *  coding offer carries the user's request (and the chat's project folder)
   *  into Chat › Code's start composer (lib/codingStart). True = handled. */
  openDoor: (index: number, door: Door) => boolean;
  /** Idea 39 (39-b): "Start it here" on a door under reply `index` — the
   *  request that reply answers (the user's own words) starts the work in
   *  this chat; the daemon writes its live card here. Answers the press in
   *  flight, so the button waits until it settles (39-b review). */
  startHere: (index: number, door: Door) => Promise<void> | void;
  /** v1.320.0: the user rated reply `index` — store it on the message, save. */
  rateReply: (index: number, rating: ReplyRatingValue) => void;
  /** v1.455.0 (Wave F, item 16): Try again under a failed media line —
   *  the job's own request, sent as the next message. */
  retryMedia: (jobId: string) => void;
  crystallize: (threadId: string) => void;
  promote: (content: string) => Promise<void>;
  /** The receipt's own prop types, not a second description of them: these
   *  three are handed straight to TurnReceipt, and a hand-written shape here
   *  would be one more thing that can drift from the component it feeds. */
  openDocument: NonNullable<ComponentProps<typeof TurnReceipt>["onOpenDocument"]>;
  undoFor: NonNullable<ComponentProps<typeof TurnReceipt>["undoFor"]>;
  undoWrite: NonNullable<ComponentProps<typeof TurnReceipt>["onUndo"]>;
}

/** v1.402.0: "Keep going" is offered under the NEWEST reply only, when its
 *  run stopped for real at its step limit and nothing is running — the press
 *  continues that run's own session (its conversation kept). */
function keepGoingFor(
  m: ChatMessage,
  isLast: boolean,
  busy: boolean,
  h: RowHandlers,
): (() => void) | undefined {
  const r = m.runResult;
  if (!isLast || busy || !r || !r.session_id) return undefined;
  if (!stoppedAtStepLimit(r)) return undefined;
  // H-3: never under a goal's own report: its try goes on only through the
  // goal (its budget checked first, its list read as it is now), and the
  // daemon refuses a Continue of it.
  if (m.reportFrom?.kind === "goal") return undefined;
  const session = r.session_id;
  return () => h.keepGoing(session);
}

/**
 * ONE message in the conversation (v1.250.0, S-05).
 *
 * Memoized on purpose: every keystroke in the composer, and every daemon
 * event, used to re-render all 50 bubbles of a long thread (measured: 105
 * bubble renders per keystroke, 173 per streamed token). The branches, the
 * markup and the order are exactly what the inline map rendered; only the
 * closures became props — and the live workflow cards subscribe to events
 * themselves, so an event no longer reaches this row at all.
 */
const MessageRow = memo(function MessageRow({
  m,
  i,
  isLast,
  prevUser,
  prevUserAt,
  canRegen,
  busy,
  threadId,
  projectId,
  crystallizingId,
  reading = false,
  regen,
  answeredName,
  panelAsked,
  panelWaits = false,
  underRow = false,
  rowActivity,
  connectedNow = null,
  readOnly = false,
  memoryPop = false,
  startedHere = false,
  resultBelow = false,
  modelChoice = "",
  h,
}: {
  m: ChatMessage;
  i: number;
  isLast: boolean;
  /** Next leaps 43-d review (round 4): the model the open chat answers with
   *  now ("provider::model", "" for the default). A try's card under this
   *  row says "Picked for this chat" from it, also when it mounts again (a
   *  chat opened again, a reload). A string, so the memo holds. */
  modelChoice?: string;
  /** Next leaps 15-a: this (newest) reply's "From memory" pop-up appears by
   *  itself now — the page decided (lib/memoryUsed `opensByItself`). */
  memoryPop?: boolean;
  /** Idea 39 (39-b): this reply's request was already started here (its
   *  live card is in the chat): the doors row draws no "Start it here". */
  startedHere?: boolean;
  /** 39-b review: this row is a live card whose report already came home
   *  in the chat, so its words may say the reply is below. */
  resultBelow?: boolean;
  prevUser: string;
  /** v1.328.0 (W3-2): when the question before this reply was sent (ISO) —
   *  the start of the turn's window when the reply carries no `timing`. */
  prevUserAt?: string;
  canRegen: boolean;
  busy: boolean;
  threadId: string | null;
  /** Nullable, exactly as the page holds it: GoalBirth takes it as-is and the
   *  promote button turns a missing project into its own disabled reason. */
  projectId: string | null;
  crystallizingId: string | null;
  /** v1.323.0: this reply is being read aloud right now. */
  reading?: boolean;
  /** v1.325.0: what "Try again with…" offers — given to the newest reply only. */
  regen?: { models: ModelOption[]; recent: string[]; current: string };
  /** v1.326.0: the name of the model that answered (the catalog's label, else
   *  its id) for the receipt's "answered by …" words. A string, so the memo
   *  holds while the catalog is unchanged. */
  answeredName?: string;
  /** v1.355.0 (G62): for an agent's line, when the question it answers was
   *  sent (ISO) — the receipt line's "from hermes · 6 min 12 s". */
  panelAsked?: string;
  /** v1.355.0 (G62): a remote's "still working" line nothing has followed
   *  yet — it shows "· waiting 3 min" until the answer arrives. */
  panelWaits?: boolean;
  /** v1.358.0 (lane 8C): this reply's run has a settled hand-off row above
   *  it that already carries the receipt (lib/runReceipt pairRunReceipts):
   *  the run card draws only what the row does not say, and no second
   *  "from <agent> · <time>" line. */
  underRow?: boolean;
  /** v1.358.0 (lane 8C): for a settled hand-off row, the paired reply's
   *  step-by-step log (its saved receipt `activity`, by reference). */
  rowActivity?: unknown;
  /** Readiness 12B (G15): the app this (newest) reply offered to connect,
   *  now connected somewhere else — null for every other row. */
  connectedNow?: ConnectedNow | null;
  /** 48-a: an EARLIER message, drawn above the live ones and never part of
   *  `messages` (components/chat/OlderMessages). It can be read, copied and
   *  quoted; nothing on it edits, rates, answers, undoes or runs anything —
   *  its `i` is its place in the chat, not an index into `messages`, so
   *  every press that takes `i` is left out, not merely disabled. */
  readOnly?: boolean;
  h: RowHandlers;
}) {
  // v1.323.0: the hidden "please continue" turn of a Continue press.
  if (m.continuation) return null;
  // Idea 39 (39-b): a big task started here is followed on its live card
  // (components/chat/LiveRunCard); its result comes home as its own line.
  const liveRun = m.role === "assistant" ? decodeLiveRun(m.liveRun) : null;
  if (liveRun)
    return (
      <div className="group/msg">
        <LiveRunCard run={liveRun} readOnly={readOnly} resultBelow={resultBelow} />
      </div>
    );
  const when = messageTime(m.at);
  const versions = branchInfo(m);
  // Next leaps 41-c: a line of a chat handed over from another computer says
  // whose it was there ("From laptop"); its arrival note says it in words.
  const handedFrom = decodeHandedFrom(m.handedFrom);
  const handedLabel =
    handedFrom && !handedFrom.note ? (
      <p data-testid="handed-from" className="mb-0.5 text-[11px] text-zinc-500">
        {handedFromLabel(handedFrom)}
      </p>
    ) : null;
  if (m.role === "user") {
    return (
      <div className="group/msg">
        {handedLabel && <div className="flex justify-end">{handedLabel}</div>}
        <Bubble role="user">
          {/* v1.278.0: a mid-turn note is a user message the model read; the
              label says why it sits between a question and its answer. */}
          {m.steer && (
            <span
              data-testid="steer-label"
              className="mr-1.5 inline-block rounded-full border border-white/15 px-1.5 py-px align-middle text-[10px] uppercase tracking-wide text-zinc-400"
            >
              steer
            </span>
          )}
          {m.content}
          {m.attachmentNames && m.attachmentNames.length > 0 && (
            <AttachmentFooter names={m.attachmentNames} />
          )}
          {m.appResources && m.appResources.length > 0 && (
            <AttachmentFooter
              names={m.appResources.map((r) => r.note || r.uri.split(/[\\/]/).pop() || r.uri)}
            />
          )}
          {m.pageContext && (
            <AttachmentFooter names={[`About: ${m.pageContext.title || m.pageContext.path}`]} />
          )}
          {m.chatRefs && m.chatRefs.length > 0 && (
            <AttachmentFooter names={m.chatRefs.map((c) => `Chat: ${c.title}`)} />
          )}
        </Bubble>
        {/* v1.325.0: the versions an edit kept — always on screen. */}
        {versions && !readOnly && (
          <div className="mt-0.5 flex justify-end">
            <BranchPicker
              pos={versions.pos}
              count={versions.count}
              disabled={busy}
              onSwitch={(to) => h.switchVersion(i, to)}
            />
          </div>
        )}
        {/* v1.278.0: EDIT AND RESEND — never mid-turn, never on a steer note
            (it was read inside a turn; there is no "after it" to cut), never
            on an earlier message (48-a). */}
        {((!busy && !m.steer && !readOnly) || when.short) && (
          <div className="mt-0.5 flex items-center justify-end gap-1 opacity-0 transition-opacity focus-within:opacity-100 group-hover/msg:opacity-100 [@media(hover:none)]:opacity-100">
            {when.short && (
              <time dateTime={m.at} title={when.full} data-testid="message-time" className="px-1 text-[12px] text-zinc-500">
                {when.short}
              </time>
            )}
            {!busy && !m.steer && !readOnly && (
              <button
                type="button"
                onClick={() => h.editMessage(i)}
                title="Edit and resend. What follows is kept as an earlier version."
                aria-label="Edit and resend"
                className={REPLY_ACTION_BTN}
              >
                <Pencil size={12} />
              </button>
            )}
          </div>
        )}
      </div>
    );
  }
  // The hand-off (v1.108.0). A turn that grew into a full agent run has no
  // reply of its own — say WHY out loud, or the wait reads as a stall.
  if (m.workflowDraft)
    return (
      <div className="group/msg space-y-2">
        {m.content && (
          <Bubble role="assistant">
            <MemoMarkdown content={m.content} />
          </Bubble>
        )}
        {/* 48-a: an earlier message's draft is not saved or run from here. */}
        {!readOnly && <WorkflowDraftCard draft={m.workflowDraft} />}
        {m.workflowRun && (
          <WorkflowRunChip runId={m.workflowRun.runId} name={m.workflowRun.name} />
        )}
      </div>
    );
  // v1.285.0: a remote's PROGRESS line is a quiet one-liner, not a reply —
  // unless it delivered files, which deserve the full bubble and the rail.
  // v1.355.0 (G62): while nothing later has come from that remote, the line
  // says how long the chat has been waiting; a remote with message-back OFF
  // says its answer will not come back, so it wraps (never cut off) and
  // never shows a wait.
  if (m.panelWho && m.panelKind === "progress" && !m.documents?.length)
    return (
      <div
        data-testid="panel-progress"
        className="flex min-w-0 items-center gap-2 text-[12px] text-zinc-500"
      >
        <span className="shrink-0 font-medium text-zinc-400">{agentDisplayName(m.panelWho)}</span>
        <span className={isNoReplyBack(m) ? "min-w-0 break-words" : "truncate"} title={m.content}>
          {m.content}
        </span>
        {panelWaits && <PanelWaiting since={lineAt(m)} />}
      </div>
    );
  // v1.150.0: a panel reply is attributed. Without a name on it, a three-way
  // conversation is an unreadable wall of anonymous assistant bubbles.
  // Calm chat W1-4: the name is a small muted line above the prose, no pill
  // and no icon; the reply itself has no box, like Jarvis's own.
  // Next leaps 41-b: decoded again (a reopened thread hands back whatever the
  // disk held). Only on another computer's line, which returns in the branch
  // below: the card is drawn there.
  const peerQuestion = m.role === "assistant" && m.panelWho ? decodePeerQuestion(m.peerQuestion) : null;
  // Next leaps 41-c: this chat was sent to another computer; the line says
  // when, and when the result came back (the daemon settles it).
  const handedTo = m.role === "assistant" ? decodeHandedTo(m.handedTo) : null;
  if (handedTo)
    return (
      <p data-testid="handed-to" data-state={handedTo.state} role="status" className="text-[12px] text-zinc-500">
        {handedToWords(handedTo)}
      </p>
    );
  if (m.panelWho)
    return (
      <div className="group/msg space-y-1">
        <div className="flex items-center gap-2 text-[12px]">
          <span
            data-testid="panel-who"
            className={`font-medium ${m.panelError ? "text-tone-danger" : "text-zinc-400"}`}
          >
            {agentDisplayName(m.panelWho)}
          </span>
          {m.panelError && (
            <span role="alert" data-testid="panel-error-label" className="text-tone-danger">
              {PANEL_ERROR_LABEL}
            </span>
          )}
          {/* v1.285.0: what KIND of line a remote sent back, when it is not
              a plain reply. v1.420.0 (C6.4): said through lib/panelWords
              ("working…", "has a question"), never the raw kind word; a
              finished ("done") or plain reply shows no label at all. */}
          {!m.panelError && panelKindWords(m.panelKind) && (
            <span data-testid="panel-kind" className="text-zinc-500">
              {panelKindWords(m.panelKind)}
            </span>
          )}
          {/* v1.355.0 (G62): still waiting on this remote's answer. */}
          {panelWaits && <PanelWaiting since={lineAt(m)} />}
          {/* v1.309.0: the "open in Agents →" link is GONE. It sent a live
              conversation to `/agents?thread=`, which since v1.308.0 is a
              READ-ONLY transcript of "the old round table" — the user left
              the chat they were in for a page they could not reply on. The
              conversation is already here; keep it here. (No prefilled
              "give this to the team" door exists to offer instead.) */}
        </div>
        {(m.content || !m.runResult) && (
          <Bubble role="assistant">
            <MemoMarkdown content={m.content} />
          </Bubble>
        )}
        {/* A hand-off's reply is the AGENT's AND a run (v1.284.0): the ledger
            card — files, tools, revert — renders here exactly as it does for
            an unnamed escalation. This branch returns before the `runResult`
            one below, so without this line the files would vanish from the
            very replies that make them. */}
        {/* v1.358.0 (lane 8C): under a settled hand-off row that already
            carries the run's receipt, the card draws only the rest (files,
            a note, errors, Try again) as quiet lines: ONE receipt. */}
        {m.runResult && (
          <RunResultCard
            result={m.runResult}
            withRow={underRow}
            onRetry={readOnly ? undefined : () => h.retryTask(m.runResult?.task || "")}
            onKeepGoing={readOnly ? undefined : keepGoingFor(m, isLast, busy, h)}
            readOnly={readOnly}
          />
        )}
        {/* v1.355.0 (G62): the agent reply's receipt line, in the voice of
            Jarvis's own "answered by …": who, and how long since the
            question. Not on a failed seat (its line already says so) nor on
            a "still working" line (that one waits instead). v1.358.0 (lane
            8C): nor under a settled row, which already says who worked and
            for how long. */}
        {!underRow && !m.panelError && m.panelKind !== "pending" && m.panelKind !== "progress" && (
          <PanelReplyLine
            name={agentDisplayName(m.panelWho)}
            replyAt={lineAt(m)}
            askedAt={panelAsked}
          />
        )}
        {/* What the speakers were NOT shown (v1.284.0) — said, never silent. */}
        {m.panelNote && (
          <div data-testid="panel-note" className="text-[12px] text-zinc-500">
            {m.panelNote}
          </div>
        )}
        {/* A PAIRED COMPUTER'S QUESTION (next leaps 41-b): the box to answer
            it, under its line, in the chat that sent the task
            (components/chat/PeerQuestion). Its answer is stored on the
            message; the daemon settles the line too. */}
        {peerQuestion && !readOnly && (
          <PeerQuestion
            question={peerQuestion}
            chatThreadId={() => h.chatScope().threadId}
            onSettle={(next) => h.settlePeerQuestion(i, next)}
          />
        )}
        {/* HANDS (v1.284.0): a panel seat only advises. When the newest reply
            is from a LOCAL agent, one press has that agent DO it — a real
            session with tools, the conversation as its recap, and the files
            it makes back here in chat. A remote agent has no local session
            shape, so it gets no chip rather than a chip that lies; a reply
            that already IS a run gets none either. */}
        {isLast && !busy && !m.panelError && !m.fromSession && sessionTargetOf(m.panelWho) && (
          <button
            type="button"
            data-testid="panel-hand-off"
            onClick={() => h.handOff(i)}
            className="-ml-2 inline-flex h-7 items-center gap-1.5 rounded-lg px-2 text-[12px] text-accent-soft transition-colors hover:bg-accent/[0.08]"
          >
            <Wrench size={12} />
            Have {agentDisplayName(m.panelWho)} do this
          </button>
        )}
      </div>
    );
  // v1.149.0: an agent turn shows the LEDGER's account under the model's own —
  // files it really wrote, tools that really ran, errors, what can be reverted.
  if (m.runResult)
    return (
      <div className="group/msg space-y-2">
        {m.content && (
          <Bubble role="assistant">
            <MemoMarkdown content={m.content} />
          </Bubble>
        )}
        <RunResultCard
          result={m.runResult}
          withRow={underRow}
          onRetry={readOnly ? undefined : () => h.retryTask(m.runResult?.task || "")}
          onKeepGoing={readOnly ? undefined : keepGoingFor(m, isLast, busy, h)}
          // 48-a: and no Revert or Stop under an earlier message.
          readOnly={readOnly}
        />
      </div>
    );
  // Fourth review C-DT-3: a hand-off that did not start says so in its own
  // words (never "Taking this on properly", which promises a run), and the
  // newest such line offers one press that starts it, instead of retyping.
  if (m.role === "assistant" && m.handOff === HAND_OFF_NOT_STARTED)
    return (
      <div className="group/msg space-y-1">
        <div className="flex items-start gap-2 text-[13px] text-zinc-400">
          <Bot size={13} aria-hidden="true" className="mt-[3px] shrink-0 text-accent-soft" />
          <span>{m.content}</span>
        </div>
        {isLast && !busy && (
          <button
            type="button"
            data-testid="start-hand-off"
            onClick={() => h.startHandOff(i)}
            className="-ml-2 inline-flex h-7 items-center gap-1.5 rounded-lg px-2 text-[12px] text-accent-soft transition-colors hover:bg-accent/[0.08]"
          >
            <Bot size={12} aria-hidden="true" />
            Start it now
          </button>
        )}
      </div>
    );
  if (m.escalated) {
    // v1.349.0 (lane B2): the hand-off and its run are ONE row
    // (components/chat/AgentRunRow). Once finalize has stamped how the run
    // went (`agentRun`, lib/agentRun), the line settles into "The researcher
    // worked for 2 min 5 s · 6 steps · Open run". While the run is live on
    // this page, the live row at the foot of the transcript stands in for
    // the line (HandOffLine steps aside). A message from before v1.349.0, or
    // a run another window is watching, keeps the line exactly as it was.
    const said = handOffSentence(m.escalated, m.escalatedTo, m.droppedRemote);
    const run = readAgentRun(m);
    // v1.352.0 (G16, G19): the settled row says how the run ended ("· part
    // failed", "· stopped") and opens onto what it did, in words
    // (AgentRunReceipt: "Searched your chats 83 times", the route note, the
    // model, "in <folder> · Open folder"), all read off the saved stamp.
    if (run)
      return (
        <div className="group/msg">
          <AgentRunSettled name={settledRunName(m.escalatedTo, run)} run={run} why={said}>
            {/* v1.358.0 (lane 8C): the run's ONE receipt, with its
                step-by-step log (the reply's saved `activity`). */}
            <AgentRunReceipt run={run} activity={rowActivity} />
          </AgentRunSettled>
        </div>
      );
    return (
      <div className="group/msg">
        <HandOffLine session={m.awaitingSession}>
          <div className="flex items-start gap-2 text-[13px] text-zinc-400">
            {/* v1.356.0 (G75): a helper agent wears the Bot, never Reflexes' Zap. */}
            <Bot size={13} aria-hidden="true" className="mt-[3px] shrink-0 text-accent-soft" />
            <span>{said}</span>
          </div>
        </HandOffLine>
      </div>
    );
  }
  const suggestion = decodeSuggestion(m.suggestion);
  // Next leaps 15-a: what the reply was given from memory — decoded again
  // (a reopened thread hands back whatever the disk held).
  const memoryUsed = decodeMemoryUsed(m.used);
  const memoryMore = memoryUsed.length ? decodeUsedMore(m.usedMore) : 0;
  // Idea 33-c: a time in brackets the reply repeats from a meeting's notes
  // it was told plays that recording (the same string when there is none).
  const withMinutes = linkMinutes(m.content, minutesOf(memoryUsed));
  // The intelligence plan, release 5: what Iron Jarvis checked on the files
  // this reply made, decoded again (a reopened thread hands back whatever
  // the disk held); null draws nothing.
  const officeAuditDecoded =
    typeof decodeOfficeAudit === "function"
      ? decodeOfficeAudit(m.officeAudit ?? (m as { office_audit?: unknown }).office_audit)
      : null;
  const checkedMark =
    decodeChecked(m.checked) ??
    (officeAuditDecoded && typeof officeAuditToCheckedMark === "function"
      ? officeAuditToCheckedMark(officeAuditDecoded)
      : null);
  // v1.499.0: decoded again, like the suggestion (a reopened thread hands
  // back whatever the disk held). One question line at most: a preference
  // suggestion goes first, so a reply carrying one shows no client line.
  const clientQuestion = suggestion ? null : decodeClientQuestion(m.clientQuestion);
  // 17-b: decoded again (a reopened thread hands back whatever the disk held).
  const reviewLine = decodeReviewLine(m.reviewLine);
  // 03-b: decoded again too. The daemon never puts it beside another line.
  const workNotice = decodeWorkNotice(m.workNotice);
  // 19-c: decoded again too. The daemon never puts it beside another line.
  const repeatLine = decodeRepeatLine(m.repeatLine);
  // v1.351.0 (G15): an app card's `connected` (what its save did) rides
  // beside the whitelist decoder, which does not know it.
  const configCards = withAppConnected(decodeConfigCards(m.configCards), m.configCards);
  // Calm chat W1-5 (v1.326.0): the receipt lives in the action row below, and
  // that row shows on hover only for an older reply. A warning (mock answer,
  // failover, blocked tools, low trust, "Remembered: …") must never wait for
  // a hover, so a reply whose receipt carries one keeps its row on screen.
  const receiptLoud =
    !!m.route &&
    receiptWantsAttention({
      route: m.route,
      adapted: m.adapted,
      deniedTools: m.deniedTools,
      remembered: m.remembered,
      trust: m.trust,
      threadRefs: m.threadRefs,
      refit: m.refit,
      brain: m.brain,
    });
  return (
    <div className="group/msg" data-testid="reply">
      {handedLabel}
      {/* Calm chat W1-5 (v1.326.0): the work behind the answer — tools, steps,
          the model's reasoning — folded into ONE quiet line above it ("Worked
          for 3.2 s · read 2 files"). Nothing at all for a reply with none. */}
      <WorkLine
        steps={m.steps}
        toolsUsed={m.toolsUsed}
        timing={m.timing}
        thinking={m.thinking}
        thinkingSeconds={m.thinkingSeconds}
        // v1.358.0 (lane 8C): a reply that was cut off never wears the
        // check mark of "Answered in …" above "The reply was cut off.".
        cutOff={m.truncated ? "truncated" : m.interrupted ? "interrupted" : null}
      />
      <Bubble role="assistant">
        {/* v1.325.0: a selection in here offers "Quote". */}
        <div data-quote-source>
          <MemoMarkdown content={withMinutes} />
        </div>
      </Bubble>
      {/* v1.324.0: an app resource the user attached that could not be read
          says so here — the answer above was written without it. */}
      {(m.appResources ?? []).some((r) => !r.ok) && (
        <div data-testid="app-resource-failed" className="mt-1 text-[12px] text-tone-warn">
          {(m.appResources ?? [])
            .filter((r) => !r.ok)
            .map((r) => `Couldn't read ${r.uri} from ${r.pack}${r.note ? `: ${r.note}` : ""}`)
            .join(" · ")}
        </div>
      )}
      {(m.interrupted || m.truncated) && (
        <div className="mt-1 flex flex-wrap items-center gap-2 text-[12px] italic text-tone-warn">
          <span data-testid="reply-cut-note">
            {m.refused
              ? "The rest of this reply was declined."
              : m.truncated
              ? "The reply ran out of room and stopped."
              : "The reply was cut off."}
          </span>
          {/* v1.323.0: CONTINUE — only the newest plain chat reply, never mid-turn.
              v1.378.0 review: never on a reply whose rest was DECLINED (it
              would send the same conversation to be declined again). */}
          {isLast && !busy && !m.refused && !m.panelWho && !m.fromSession && !m.runResult && m.content.trim() && (
            <button
              type="button"
              data-testid="continue-reply"
              onClick={h.continueReply}
              className="not-italic inline-flex h-7 items-center rounded-lg px-2 text-[12px] text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100"
            >
              Continue
            </button>
          )}
        </div>
      )}
      {/* v1.455.0 (Wave F, item 16): a media job that could not be made
          offers Try again (its own request, sent as the next message). */}
      {isFailedMediaLine(m) && !readOnly && (
        <div className="mt-1">
          <button
            type="button"
            data-testid="media-try-again"
            disabled={busy}
            onClick={() => h.retryMedia(String(m.mediaJob))}
            className="inline-flex h-7 items-center rounded-lg px-2 text-[12px] text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 disabled:opacity-50"
          >
            {MEDIA_TRY_AGAIN}
          </button>
        </div>
      )}
      {/* v1.170.0: the turn RAN a workflow (the model via the workflow_run
          tool, or the user from the "+" menu) — the live chip renders where
          the user is standing, INSIDE the generic branch so the reply keeps
          every standard affordance: hover actions, sources, receipt,
          regenerate. A forked branch here once silently dropped all of them. */}
      {m.workflowRun && (
        <div className="mt-2">
          <WorkflowRunChip runId={m.workflowRun.runId} name={m.workflowRun.name} />
        </div>
      )}
      {/* Calm chat W3-2 (v1.328.0): WHAT THE REPLY CHANGED — "2 files changed
          +14 −3", each file opening its diff, Undo through the receipt's own
          handler. Only a reply whose turn reported files has a window; the
          daemon is asked once, when the reply is on screen, by the turn's
          stored start and end (so a reopened chat shows it too). */}
      {/* 48-a: not under an earlier message (its Undo would act from a
          message the chat has long moved past). Next leaps 40-b: a reply
          with its turn is asked BY ITS TURN — every setting, record, memory
          note and file its own calls changed, one line with See them and
          Undo all; an older reply keeps the window. Not while the reply is
          still being written (it is not done changing things). */}
      {!readOnly && (
        <ReplyChanges
          turn={turnWindow(m, prevUserAt)}
          ask={replyTurnAsk(m, threadId, isLast && busy)}
          undoFor={h.undoFor}
          onUndo={h.undoWrite}
          // 40-b: a key saved on this reply's card (or a card's Undo) is read
          // again into the line.
          revision={cardsRevision(configCards)}
        />
      )}
      {/* Calm chat W1-4 (v1.326.0): ONE quiet row of 28px ghost buttons right
          under the reply: Copy, Try again, 👍 / 👎, read aloud, save to the
          project, the versions a Try again kept ("‹ 1 / 2 ›") and the time.
          The newest reply keeps it on screen; an older one shows it on hover
          or focus, and always on a touch screen (no hover there). A 👎 that
          is asking "what should be different?" keeps the row open.
          W1-5: the receipt ends the row ("answered by …"); an open receipt
          or menu keeps the row open, and a receipt with a warning keeps it on
          screen without a hover (receiptLoud above). */}
      <div
        data-testid="reply-actions"
        className={`-ml-1.5 mt-1.5 flex flex-wrap items-center gap-0.5 text-zinc-500 ${
          isLast || receiptLoud
            ? ""
            : "opacity-0 transition-opacity focus-within:opacity-100 has-[form]:opacity-100 has-[[aria-expanded=true]]:opacity-100 group-hover/msg:opacity-100 [@media(hover:none)]:opacity-100"
        }`}
      >
        {/* v1.549.0: the words, never a figure's link to where it was read. */}
        <CopyIconButton text={withoutPlaceLinks(m.content)} title="Copy message" className={REPLY_ACTION_BTN} />
        {canRegen && regen && (
          // v1.325.0: Try again — the same model, or "with…" another one for
          // this turn only (the conversation's own pick is untouched).
          <RegenerateMenu
            models={regen.models}
            recent={regen.recent}
            current={regen.current}
            answeredBy={m.route?.provider ? { provider: m.route.provider } : undefined}
            onRegenerate={(c) => h.regenerate(c)}
            disabled={busy}
            quickLabel="Regenerate reply"
          />
        )}
        {canRegen && !regen && (
          <button
            type="button"
            onClick={() => h.regenerate()}
            title="Regenerate reply"
            aria-label="Regenerate reply"
            className={REPLY_ACTION_BTN}
          >
            <RefreshCw size={12} />
          </button>
        )}
        {/* v1.320.0: 👍 / 👎 — a reply can be rated where it was read. Not on
            a reply still being worked on by an agent (nothing to judge yet). */}
        {m.content.trim() && !m.awaitingSession && !readOnly && (
          <ReplyRating
            rating={m.rating}
            threadId={threadId}
            prominent={isLast}
            disabled={busy}
            onRated={(r) => h.rateReply(i, r)}
          />
        )}
        {/* v1.323.0: READ ALOUD — this one reply, on a press, whether or
            not spoken replies are on; a second press stops it. */}
        {m.content.trim() && !readOnly && (
          <button
            type="button"
            data-testid="read-aloud"
            onClick={() => h.readAloud(i)}
            aria-pressed={reading}
            title={reading ? "Stop reading" : "Read aloud"}
            aria-label={reading ? "Stop reading" : "Read aloud"}
            className={`${REPLY_ACTION_BTN} ${reading ? "!text-accent-soft opacity-100" : "opacity-60 hover:opacity-100 focus-visible:opacity-100"}`}
          >
            {reading ? <VolumeX size={12} /> : <Volume2 size={12} />}
          </button>
        )}
        {!readOnly && (
          <span className={projectId ? "" : "opacity-55 hover:opacity-100 focus-within:opacity-100 transition-opacity"}>
            <PromoteKnowledgeButton
              disabledReason={projectId ? null : "Bind this chat to a project first."}
              onPromote={() => h.promote(m.content)}
            />
          </span>
        )}
        {/* v1.656.0: COPY AS A FIX REQUEST — this one reply, from Iron
            Jarvis's own records, for the coding agent that fixes Iron Jarvis.
            A reply of a saved chat that names its turn only; not while the
            newest reply is still being written (its records are not in yet),
            and never on an earlier message drawn read-only. */}
        {m.turnId && threadId && !readOnly && !(isLast && busy) && (
          <ReplyFixRequest threadId={threadId} turnId={m.turnId} />
        )}
        {(m.turnId || isLast) && threadId && m.content.trim() && !readOnly && !(isLast && busy) && (
          <SaveAsSkillButton
            threadId={threadId}
            turnId={m.turnId}
            hasToolSteps={(m.toolsUsed?.length ?? 0) > 0 || (m.steps?.length ?? 0) > 0}
          />
        )}
        {/* v1.325.0: the answers a Try again kept, "‹ 1 / 2 ›". */}
        {versions && !readOnly && (
          <BranchPicker
            pos={versions.pos}
            count={versions.count}
            disabled={busy}
            onSwitch={(to) => h.switchVersion(i, to)}
          />
        )}
        {when.short && (
          <time dateTime={m.at} title={when.full} data-testid="message-time" className="px-1.5 text-[12px] text-zinc-500">
            {when.short}
          </time>
        )}
        {/* TURN RECEIPT (v1.165.0): server-side accountability — who answered
            and why, tools run/denied, files. Supersedes the legacy viaProvider
            chip below whenever the message carries a route. Calm chat W1-5
            (v1.326.0): it is the END of this row, "answered by <model> ·
            2 files", and opens onto the full receipt on its own line; every
            warning keeps its amber (or accent) tone on the row. */}
        {/* FROM MEMORY (next leaps 15-a): "From memory: 3", quiet, beside the
            receipt; it opens the small pop-up of what the reply was given
            from memory (by itself only when the page says so). */}
        {memoryUsed.length > 0 && (
          <MemoryUsed
            items={memoryUsed}
            more={memoryMore}
            autoOpen={memoryPop && isLast && !readOnly}
            busy={busy}
            readOnly={readOnly}
            // 15-b: the reply's turn and chat, so That's wrong on any kind is
            // checked against what this reply was given.
            turnId={m.turnId}
            threadId={threadId ?? undefined}
            onShown={readOnly ? undefined : () => h.memoryShown(i)}
            onClosed={memoryPop ? h.memoryPopDone : undefined}
          />
        )}
        {m.route && (
          <TurnReceipt
            inline
            memoryUsed={memoryUsed}
            memoryMore={memoryMore}
            modelName={answeredName}
            route={m.route}
            adapted={m.adapted}
            toolsUsed={m.toolsUsed}
            deniedTools={m.deniedTools}
            remembered={m.remembered}
            trust={m.trust}
            trustReason={m.trustReason}
            trustNote={m.trustNote}
            usage={m.usage}
            steps={m.steps}
            timing={m.timing}
            documents={m.documents}
            onOpenDocument={h.openDocument}
            undoFor={readOnly ? undefined : h.undoFor}
            onUndo={readOnly ? undefined : h.undoWrite}
            folderRules={m.folderRules}
            threadRefs={m.threadRefs}
            refit={m.refit}
            approved={m.approved}
            brain={m.brain}
          />
        )}
      </div>
      {/* WHAT IRON JARVIS CHECKED (the intelligence plan, release 5): one
          quiet line under a reply that made or changed a file, in the
          daemon's own words from its record of checks; pressing it lists
          the checks. Nothing under a reply that made no file. */}
      <CheckedWithDoubleCheck mark={checkedMark} doubleCheck={m.doubleCheck} />
      {/* PREFERENCE SUGGESTION (v1.305.0): a repeated correction, offered as
          a standing preference in the receipt's own quiet voice — directly
          under it, with Keep · Edit · Not this. Decoded again here because a
          reopened thread hands back whatever the disk held. */}
      {suggestion && suggestion.state !== "gone" && !readOnly && (
        <PreferenceSuggestion
          suggestion={suggestion}
          onSettle={(next) => h.settleSuggestion(i, next)}
        />
      )}
      {/* CLIENT QUESTION (v1.499.0): "Is Hartleys a client?" in the same
          quiet voice, asked once under one reply (components/chat/
          ClientQuestion). Its answer is stored on the message. A "gone" one
          stays mounted: the line shows the route's "already answered"
          sentence in this chat and nothing once the chat is reopened. */}
      {clientQuestion && !readOnly && (
        <ClientQuestion
          question={clientQuestion}
          onSettle={(next) => h.settleClientQuestion(i, next)}
        />
      )}
      {/* THE MORNING LINE (17-b): "3 suggestions from last night. Open
          Improvements", once, under the first reply after last night's
          review rang its bell row (components/chat/ReviewLine). A link only;
          on screen it is the bell row read too. */}
      <ReviewLine line={reviewLine} />
      {/* NOTICED AT THE MOMENT (19-c): "This is the third time you've done
          this. I can draft a skill for this in tonight's review." with Not
          for this and Stop noticing repeats (components/chat/RepeatLine),
          once per kind of task, under one reply. Its answer is stored on
          the message. */}
      {repeatLine && !readOnly && (
        <RepeatLine line={repeatLine} onSettle={(next) => h.settleRepeatLine(i, next)} />
      )}
      {/* THE SUGGESTION LINE (03-b): a suggestion Iron Jarvis noticed in
          this folder's work, with Yes, No and Stop suggesting this kind
          (components/chat/WorkNotice), once, under one reply. Its answer is
          stored on the message; on screen it is its bell row read. */}
      {workNotice && !readOnly && (
        <WorkNotice
          notice={workNotice}
          chatThreadId={() => h.chatScope().threadId}
          onSettle={(next) => h.settleWorkNotice(i, next)}
        />
      )}
      {/* SETTINGS CARDS (redesign S3/S4): a change made in chat, with its
          Undo, and the secure card a credential is pasted into. Decoded again
          here because a reopened thread hands back whatever the disk held.
          48-a: none under an earlier message (each press acts on `i`). */}
      {!readOnly && (
        <ConfigCards
          cards={configCards}
          // Next leaps 43-d: a model try's "Use this model" picks it on THIS
          // page (its listener below); every other place links here.
          pickModelHere
          // Review (round 4): the card's "Picked" follows the chat's model.
          chatModel={{ thread: threadId, choice: modelChoice }}
          onSettle={(ci, next) => h.settleConfigCard(i, ci, next)}
          // v1.351.0 (G15): Continue only on the newest reply and between
          // turns — an older card's task has already moved on.
          onContinue={isLast && !busy ? (ci) => h.continueConnected(i, ci) : undefined}
          stackScope={h.chatScope}
          // Next leaps 40-b: a key saved on a card here is THIS reply's
          // change (its line lists it, its Undo all puts it back).
          reply={m.turnId ? { turnId: m.turnId, threadId } : null}
        />
      )}
      {/* DOORS (v1.199.0): links into the surfaces this turn actually touched —
          SERVER-derived from the tools that executed ok (files excluded; the
          ArtifactsRail owns files). Rides the message, so live and persisted
          turns render alike; a pre-v1.199.0 message has none. 48-a: not
          under an earlier message (an install or sign-in door is a press). */}
      {!readOnly && (
        <DoorsStrip
          doors={m.doors}
          onOpen={(d) => h.openDoor(i, d)}
          onStart={startedHere ? undefined : (d) => h.startHere(i, d)}
        />
      )}
      {/* Readiness 12B (G15): the app this reply offered to connect was
          connected somewhere else — the key card's own words and Continue.
          v1.406.0 part 4: drawn INSIDE the next-step box under the newest
          reply (the page renders it after the transcript), so the press is
          in one place. */}
      {!m.route && m.viaProvider && (
        <div
          className="mt-1 text-[12px] text-tone-warn"
          title={`Your selected model couldn't take this turn (it may not support tools, or it errored), so the router used ${m.viaProvider} instead. Check that model server's tool support in Connections to keep turns local.`}
        >
          answered by {m.viaProvider}
        </div>
      )}
      {/* Tools the reply's tool loop actually ran — LEGACY line for
          pre-v1.165.0 messages; the TurnReceipt carries the same fact (plus
          denials) when a route is present, so both would say it twice. */}
      {!m.route && m.toolsUsed && m.toolsUsed.length > 0 && (
        <div className="mt-1 flex min-w-0 items-center gap-1.5 text-[12px] text-zinc-500">
          <Wrench size={11} className="shrink-0" />
          <span className="truncate">used: {m.toolsUsed.join(", ")}</span>
        </div>
      )}
      {/* URLs the turn's web tools actually returned */}
      {m.sources && m.sources.length > 0 && <SourcesRow sources={m.sources} />}
      {/* Next leaps 13-b: the pieces of earlier work the turn's work_history
          step found, from its own result. Pressing a row opens it; Files
          and Decisions are quiet links. */}
      <WorkHistoryRow rows={decodeWorkRows(m.workRows)} onOpenFile={h.openDocument} />
      {/* Next leaps 16-a: the ONE card offering search by meaning, under
          the reply whose by-meaning search matched words; it draws
          nothing once the offer was answered anywhere. */}
      {m.meaningOffer === true ? <MeaningSearchOffer /> : null}

      {/* Crystallize nudge (v1.120.0): agent turns are by definition
          multi-step — offer to keep the process. */}
      {m.fromSession && isLast && !busy && threadId && (
        <button
          type="button"
          disabled={crystallizingId !== null}
          onClick={() => h.crystallize(threadId)}
          className="-ml-2 mt-1 inline-flex h-7 items-center gap-1.5 rounded-lg px-2 text-[12px] text-accent-soft transition-colors hover:bg-accent/[0.08] disabled:opacity-50"
        >
          {crystallizingId ? (
            <Loader2 size={12} className="animate-spin" />
          ) : (
            <GitBranch size={12} />
          )}
          Keep this as a workflow?
        </button>
      )}
      {/* Goal birth (v1.208.0): only on the newest settled reply; GoalBirth
          applies the deliberately-high bar and renders nothing otherwise,
          because a false chip trains the user to ignore every chip. */}
      {isLast && !busy && (
        <GoalBirth userText={prevUser} toolsUsed={m.toolsUsed} projectId={projectId} chatThreadId={threadId} />
      )}
    </div>
  );
});

/** What the bubble says while the daemon prepares a turn (v1.312.0, W4-3) —
 *  one per stage of the daemon's `phase` frame, in the user's terms. */
const PREP_WORDS: Record<PrepStep, string> = {
  recalling: "Recalling what’s relevant…",
  reading_files: "Reading your files…",
  summarizing: "Summarizing earlier conversation…",
  choosing_tools: "Choosing tools…",
};

/**
 * The live reply bubble (v1.250.0, S-03).
 *
 * THE ONLY component that watches the streamed text: it subscribes to the
 * stream's text store, so a token re-renders THIS and nothing else. The chat
 * page used to hold that text in state, which meant every word redrew the
 * whole conversation — 173 bubble renders per token on a 50-message thread.
 *
 * Everything it renders is what the bubble always rendered, in the same order:
 * the streamed markdown (or the waiting row with its clock), the live tool
 * cards and the quiet note. Calm chat W1-6 (v1.326.0): a question for the
 * user (the mid-turn approval, an app's question) is no longer here. It
 * takes the composer's place in the dock (<DockAsk>); only the record of
 * an app's question that ENDED stays, as one quiet line.
 */
/** v1.345.0: the live bubble while an @-ROUND runs — WHO is working and for
 *  how long since the send, the same grey row and clock the chat lane shows
 *  (contract 5c). A six-minute remote round used to show "Thinking…" with no
 *  clock at all (no stream runs for a round), which is what a hang looks like.
 *  The clock ticks itself (TurnClock), so the page never re-renders for it. */
function PanelWorking({ names, since }: { names: string[]; since: number }) {
  return (
    <Bubble role="assistant">
      <div data-testid="panel-working" className="grid gap-1">
        <WorkRow
          icon={Loader2}
          running
          title={panelWorkingLabel(names)}
          meta={<TurnClock since={since} after={1000} />}
        />
      </div>
    </Bubble>
  );
}

const NOOP_SUBSCRIBE = () => () => {};

/** FE-P0-1: subscribe QuietNote directly to stream.lastEventStore via
 *  useSyncExternalStore (falling back to stream.lastEventAt for test mocks) so
 *  ChatConversation can pass `clockInState: false` and avoid re-rendering the
 *  entire page on every streamed token. */
const LiveQuietNote = memo(function LiveQuietNote({ stream }: { stream: UseChatStream }) {
  const store = stream.lastEventStore;
  const since = useSyncExternalStore(
    store ? store.subscribe : NOOP_SUBSCRIBE,
    store ? store.get : () => stream.lastEventAt ?? null,
    () => null,
  );
  return <QuietNote since={since} />;
});

function LiveReply({
  stream,
  onGrow,
}: {
  stream: UseChatStream;
  onGrow: () => void;
}) {
  const text = useLiveText(stream);
  // v1.323.0: the model's reasoning, folded — read HERE, never on the page.
  const thinking = useLiveThinking(stream);
  // Keep the newest line in view as the reply grows — the page's scroll effect
  // can no longer see this text, so the growth reports itself.
  useEffect(() => {
    if (text) onGrow();
  }, [text, onGrow]);
  return (
    <Bubble role="assistant">
      {/* Calm chat W1-5 (v1.326.0): the work in progress sits ABOVE the
          answer in quiet grey. v1.700.0: as ONE line that says what Jarvis is
          doing right now ("Thinking…", "Reading harbor.xlsx…") and opens, on
          a press, onto the rows that used to be listed as they happened: the
          model's thinking and each tool call (components/chat/LiveActivity).
          When the answer lands it folds into the reply's "Worked for …"
          line. Empty (no thinking, no tools, words flowing) = hidden. */}
      <div data-testid="live-work" className="mb-2 grid gap-1 empty:hidden">
        <LiveActivity
          cards={stream.tools}
          // v1.348.0: counted from the TURN's start, so the live line reads
          // the same number the folded "Worked for …" line will.
          since={stream.startedAt ?? null}
          thinking={thinking}
          // v1.246.0: WHAT it is waiting on, and for how long: a working
          // turn and a stuck one used to show the same pulsing word.
          // v1.312.0 (W4-3): a current daemon NAMES each preparation stage
          // (a `phase` frame): that wins. An older one sends nothing until
          // it has prepared, so the v1.246.0 inference stays for it.
          waiting={
            text
              ? null
              : // Next leaps 42-a: a paired computer's own work goes first,
                // and the bubble says so in the daemon's words.
                stream.waitWords
                ? stream.waitWords
                : stream.prepStep
                  ? PREP_WORDS[stream.prepStep]
                  : stream.phase === "preparing" && stream.withFiles
                    ? "Reading your files…"
                    : "Thinking…"
          }
        />
      </div>
      {text && <StreamingText content={text} />}
      {text && <LiveQuietNote stream={stream} />}
      {/* v1.324.0: an app's question (or its request to use the model) is
          answered in the dock while its tool waits (W1-6). Once it ENDS, how
          it ended stays here as one quiet grey line, so the reply's record
          says what happened to it. */}
      {(stream.mcpAsks ?? [])
        .filter((a) => a.outcome)
        .map((a) => (
          <p key={a.id} data-testid="mcp-ask-settled" className="mt-1 text-[12px] text-zinc-500">
            {outcomeWords(a.outcome!, a.pack)}
          </p>
        ))}
    </Bubble>
  );
}


/** The chat itself (everything above is its parts). v1.406.0 (part 1): the
 *  page's default export wraps it in the Chat | Code switch
 *  (components/chat/ChatCodeSurface); `surfaceHidden` is true while the Code
 *  view is in front — the chat stays mounted (its draft, its running reply)
 *  but gives the sidebar's list slot to the coding sessions. */
function ChatConversation({ surfaceHidden = false }: { surfaceHidden?: boolean }) {
  /** 36-a: Quick Ask's answer window (lib/quickAnswer; the surface around
   *  this chat provides it). The same chat, drawn small: the messages, the
   *  composer at the bottom and a slim header with "Continue in the main
   *  window"; no chat list, no top bar, no project drawer. The turn, the
   *  save, the cards and Undo are unchanged. */
  const compact = useContext(CompactChatContext);
  // Read by listeners subscribed once (the figure's open request).
  const compactRef = useRef(compact);
  compactRef.current = compact;
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [sessionId, setSessionId] = useState<string | null>(null);
  // WHO that session runs on (v1.284.0): the roster target it was OPENED with
  // ("builder", "reviewer", "custom:<slug>"). A named hand-off to a different
  // agent opens a new session instead of continuing this one under a false
  // name. "" = no session / the builder default.
  const sessionTargetRef = useRef<string>("");
  // AGENT MODE: the session id of the turn currently in flight (null when idle).
  // Drives the live "working" bubble, the completion watcher, and the polling
  // fallback.
  const [awaitingId, setAwaitingId] = useState<string | null>(null);
  // CHAT MODE: a direct /chat call is in flight (drives the shimmer bubble).
  const [chatBusy, setChatBusy] = useState(false);
  // CHAT MODE: the last turn that FAILED (kept intact so Retry can re-send the
  // exact same history + attachments). Cleared the moment a turn succeeds.
  const [failedTurn, setFailedTurn] = useState<{
    history: ChatMessage[];
    atts: UploadedFile[];
  } | null>(null);
  // AUTOSAVE FAILED (v1.226.0): the chip by the composer. `retry` re-queues
  // the exact save that failed; cleared by a later successful save, Dismiss,
  // or leaving the conversation (the retry targets THIS conversation's box).
  const [saveFailure, setSaveFailure] = useState<{
    detail: string;
    retry: () => void;
    /** Retry was clicked; the chip stays until that save lands (CL2). */
    retrying?: boolean;
  } | null>(null);
  const [models, setModels] = useState<ModelOption[]>([]);
  /** v1.263.0: the reasoning levels the PICKED model offers, from the daemon's
   *  catalog row — [] for a model with no knob and for an older daemon that
   *  sends none. v1.329.0: with no pick ("") it reads the DEFAULT model's row
   *  (/health names it), so the chip shows there too; the daemon still applies
   *  a level only where the serving model offers it. "auto" and an unknown
   *  default match no row and draw nothing. */
  function reasoningRowFor(c: string): ModelOption | undefined {
    const { provider, model } = c
      ? splitChoice(c)
      : { provider: defaultProviderId, model: defaultModelName };
    if (!provider || !model) return undefined;
    return models.find((m) => m.provider === provider && m.model === model);
  }
  function reasoningLevelsFor(c: string): string[] {
    return (reasoningRowFor(c)?.reasoning ?? []).filter((l) => REASONING_LEVELS.includes(l));
  }
  /** v1.330.0: the level the same row runs at when nothing is sent ("" =
   *  unknown), so the chip can say it. Words only: nothing extra is sent. */
  function reasoningDefaultFor(c: string): string {
    return reasoningDefaultOf(reasoningRowFor(c));
  }
  const [choice, setChoice] = useState(""); // "" => server default model
  /** The `provider::model` a pick runs on ("" = the default model's). */
  function effortValue(c: string): string {
    return c || (defaultProviderId && defaultModelName ? `${defaultProviderId}::${defaultModelName}` : "");
  }
  // v1.263.0: the reasoning level for this conversation — "" = the model's own
  // default. Sent on every turn; the daemon applies it only where the serving
  // model offers one, and the receipt says what was applied. Persists with the
  // thread setup like the model pick.
  const [reasoning, setReasoning] = useState("");
  // Live per-provider availability (v1.165.0) — drives the preflight note
  // above the composer. 5s default keeps it in step with the topbar switcher.
  const health = useProviderHealth();
  // v1.312.0: what the failed-turn row needs to know about the provider the
  // turn ran on (the pick, else the default) — known down, or cooling down.
  // Facts only; which model to use instead is the user's call.
  const trouble = providerTrouble(choice, health);
  // The app's shared /health poll names the DEFAULT model (v1.232.0, audit
  // U8): the footer used to say "default model" while the title bar said
  // "brain (RTX)" — two words for one thing. Read, never polled here.
  const defaultModelName = useDaemon().health?.default_model ?? "";
  // v1.355.0 (G29): the /health rows the failure line's Sign in press reads
  // (the same shared poll; never a second one).
  const daemonHealthForFix = useDaemon().health;
  const daemonRefreshForFix = useDaemon().refresh;
  // v1.314.0: which provider the default runs on, so the footer can name the
  // default by its catalog label ("Claude Opus 4.8"), the same as a pick.
  const defaultProviderId = useDaemon().health?.default_provider ?? "";
  // v1.310.0: the empty state leads with the connect doors while no real
  // model answers (or the default is still the offline demo) — read off the
  // same /health, never a second poll.
  const showConnectDoors = needsConnect(useDaemon().health);
  // v1.353.0 (G35): the words of the "Use … for answers" press the user made
  // in the doors, kept for the rest of the visit — the doors unmount as soon
  // as /health follows the new default, and the home keeps saying it.
  const [chosenLabel, setChosenLabel] = useState("");
  // v1.353.0 (G36): "a real model answers" needs a KNOWN /health —
  // needsConnect is false while it loads, which is not the same thing.
  const healthKnown = useDaemon().health != null;
  // Redesign S9: "Make this my default" re-reads /health so every reader follows.
  const daemonRefresh = useDaemon().refresh;
  const [personas, setPersonas] = useState<PersonaOption[]>(DEFAULT_PERSONAS);
  const [persona, setPersona] = useState("assistant");
  // PERSONA EDITOR: a collapsible panel that edits the SELECTED persona (or a
  // brand-new one). Every persona is now savable — built-in edits write an
  // override, custom personas POST. The draft rides along verbatim as free text
  // if the user sends before saving, so unsaved tweaks still apply that turn.
  const [personaEditorOpen, setPersonaEditorOpen] = useState(false);
  const [isNewPersona, setIsNewPersona] = useState(false);
  const [draftTitle, setDraftTitle] = useState("");
  const [draftDescription, setDraftDescription] = useState("");
  const [draftPrompt, setDraftPrompt] = useState("");
  const [personaSaving, setPersonaSaving] = useState(false);
  const [personaSaved, setPersonaSaved] = useState(false); // brief success flash
  const [personaError, setPersonaError] = useState<string | null>(null);
  // WORKSPACE PANEL: a Build-like folder + live Files panel on the right. When a
  // folder is chosen it rides along as `workspace_dir` so the chat's armed file
  // tools write there (and their output surfaces live in the panel).
  const [workspaceDir, setWorkspaceDir] = useState<string | null>(null);
  const [workspaceOpen, setWorkspaceOpen] = useState(false);
  // v1.326.0: whether the open drawer was opened by a PRESS (it takes focus
  // and gives it back) or by the app (a reply made a file: no focus steal).
  const [drawerTakeFocus, setDrawerTakeFocus] = useState(false);
  // v1.326.0: where focus goes when the drawer closes and its opener is gone
  // (the "⋯" row unmounts in the press that opens it): the "⋯" button when
  // the menu opened it, else the top bar's Project button.
  const drawerReturnRef = useRef<HTMLElement | null>(null);
  const projectButtonRef = useRef<HTMLButtonElement>(null);
  // v1.326.0: the title of the thread this window opened, for the top bar's
  // breadcrumb when the thread is not in the loaded list (an older one).
  const [openedTitle, setOpenedTitle] = useState<{ id: string; title: string } | null>(null);
  // DOCUMENT PREVIEW (right rail): set when a turn creates/edits a document —
  // the chat column shifts over and the file renders beside the conversation.
  const [previewPath, setPreviewPath] = useState<string | null>(null);
  // v1.549.0 (idea 30-a): the place a pressed figure was read from, for the
  // file it belongs to (the preview opens there; any other open clears it).
  const [previewAt, setPreviewAt] = useState<{ path: string; at: SourceAt } | null>(null);
  // v1.710.0 (idea 30-b): a worked-out figure that was pressed: the panel
  // shows "How this was worked out" until a file opens or it is closed.
  const [working, setWorking] = useState<SourceMark | null>(null);
  // The conversation's generated documents — persisted in the thread setup so
  // the preview chips survive leaving the page and restarts until dismissed.
  const [threadDocs, setThreadDocs] = useState<string[]>([]);
  // UNDO WHERE YOU LOOK (v1.168.0): chat's undo-journal rows (GET
  // /undo?session_id=chat — every chat tool call runs as session id "chat"),
  // joined to rail items / receipt file chips by ABSOLUTE path so "Undo this
  // write" lives next to the file it reverts. Refetched whenever the thread's
  // document list changes (every file-writing turn changes it) and after an
  // undo.
  const [undoRows, setUndoRows] = useState<UndoRowLike[]>([]);
  // Rows undone THIS visit: the refetched list drops them (the route only
  // lists live candidates), but the affordance must GREY to "already undone"
  // rather than vanish — vanishing reads as "this was never undoable". So the
  // undone row is stashed (undoneRows) and its id marked (undoneIds).
  const [undoneIds, setUndoneIds] = useState<Set<string>>(new Set());
  const [undoneRows, setUndoneRows] = useState<UndoRowLike[]>([]);
  // Bumped after an undo: it keys the DocPreview, so an open preview of the
  // reverted file remounts and refetches instead of showing stale content.
  const [previewNonce, setPreviewNonce] = useState(0);
  // Side-rail width (px, desktop only): draggable via the rail's left-edge
  // grip, clamped, persisted per device. Default keeps today's layout.
  const [railW, setRailW] = useState(RAIL_DEFAULT_W);
  useEffect(() => {
    try {
      const saved = parseInt(window.localStorage.getItem(RAIL_W_KEY) || "", 10);
      if (Number.isFinite(saved)) setRailW(clampRailW(saved));
    } catch {
      /* keep the default */
    }
  }, []);
  // v1.443.0: what the daemon said about the folder picked last (its path, so
  // the words never outlive the folder they are about), and the pick's turn
  // (a later pick, a clear or leaving the conversation drops an older answer).
  const [folderProblem, setFolderProblem] = useState<{ path: string; problem: string } | null>(null);
  const folderCheckSeqRef = useRef(0);
  // v1.443.0: Build › Code's own folder picker (Windows' picker in the desktop
  // app, the app's folder tree in a browser), ONE for the whole page: the
  // folder chips, "+ Choose a working folder" and the drawer's Change all
  // open it, and every pick lands in pickChatFolder.
  const chatFolderPicker = useFolderPicker({
    folder: workspaceDir,
    onPick: (path) => pickChatFolder(path),
    testId: "chat-folder",
  });
  // v1.329.0 (calm chat W4 F6): the drawer's Terminal button. A new Build
  // terminal in the folder, then Build focused on it.
  const folderTerminal = useOpenTerminal(workspaceDir);
  const [attachments, setAttachments] = useState<UploadedFile[]>([]);
  // v1.278.0: the running turn's name (so a steer can reach it) and the notes
  // sent to it so far — shown under the live reply until the turn ends.
  const turnIdRef = useRef("");
  // C6-D1: active in-flight chat turn metadata (for OS sleep/wake abort + rejoin)
  // and last unreachable turn (when lookupTurn could not reach Iron Jarvis so
  // online / ij-service-ready retries lookup without losing or duplicating the turn).
  const activeTurnRef = useRef<{
    turnId: string;
    history: ChatMessage[];
    atts: UploadedFile[];
    opts: {
      choice?: string;
      cloudOnce?: string;
      rejoin?: string;
      afterSilence?: boolean;
      quietly?: ChatMessage[];
    };
  } | null>(null);
  const unreachableTurnRef = useRef<{
    conv: number;
    turnId: string;
    history: ChatMessage[];
    atts: UploadedFile[];
    opts: {
      choice?: string;
      cloudOnce?: string;
      rejoin?: string;
      afterSilence?: boolean;
      quietly?: ChatMessage[];
    };
  } | null>(null);
  const wakeProbeRef = useRef(false);
  const wakeMountedRef = useRef(true);
  const queueSaveWakeRef = useRef<(msgs: ChatMessage[]) => void>(() => {});
  const restoreDraftWakeRef = useRef<(history: ChatMessage[]) => boolean>(() => false);
  const completeChatRef = useRef<
    | ((
        history: ChatMessage[],
        atts: UploadedFile[],
        opts?: {
          choice?: string;
          cloudOnce?: string;
          rejoin?: string;
          afterSilence?: boolean;
          quietly?: ChatMessage[];
        },
      ) => Promise<void>)
    | null
  >(null);
  // 36-c: the turn this page named last, for Quick Ask's answer window to
  // tell the desktop (lib/quickAnswer.useQuickTurnReport). Set before the
  // reply starts (completeChat), so the first word already names it.
  const quickTurnRef = useRef("");
  // Readiness 12B (G05): this mounted page's name on its stream (lib/chatAway).
  // When the page leaves the screen (another page of the same window) with a
  // turn still running, it tells the daemon — the fetch keeps reading, so the
  // reply still lands — and a turn parked on the user's OK is then listed
  // where the user is: the bell. A new mount is a new viewer.
  const viewerRef = useRef("");
  if (!viewerRef.current) viewerRef.current = newViewerId();
  useEffect(
    () => () => {
      // Readiness 12B review: this page no longer has a chat open here.
      noteNotShowing(viewerRef.current);
      const live = turnIdRef.current;
      if (live) void leaveTurn(live, viewerRef.current, (p, b) => post(p, b));
    },
    [],
  );
  // v1.455.0 review: a hidden window (minimised, covered, the screen locked)
  // is nobody looking — the daemon must not keep a failed turn's phone line
  // back "because the chat shows it". Said again when the window shows it.
  useEffect(() => {
    const onVisibility = () => {
      const live = turnIdRef.current;
      if (!live) return;
      void windowShown(
        live,
        viewerRef.current,
        document.visibilityState === "hidden",
        (p, b) => post(p, b),
      );
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => document.removeEventListener("visibilitychange", onVisibility);
  }, []);
  const [pendingSteers, setPendingSteers] = useState<string[]>([]);
  // v1.287.0: set when the turn finished before reading a steer note — the
  // note is back in the box and this line says why. Cleared by the next turn.
  // v1.499.3: "failed" when the turn FAILED before reading it (the line must
  // not say it finished).
  const [steerBack, setSteerBack] = useState<false | "finished" | "failed">(false);
  // v1.325.0: "Try again with…" — the model ONE turn runs on ("provider::model");
  // null = the conversation's own choice. Set by completeChat, cleared after.
  const turnChoiceRef = useRef<string | null>(null);
  // v1.325.0: messages written while a reply runs, sent one by one after it
  // finishes cleanly (Ctrl+Enter). They carry the files that were in the box.
  const [queued, setQueued] = useState<QueuedMessage[]>([]);
  const queuedRef = useRef<QueuedMessage[]>([]);
  queuedRef.current = queued;
  // v1.325.0: a Try again in flight — the reply it replaces, filed as another
  // version once the new reply lands. `conv` is the conversation it belongs to
  // (convGenRef: Stop does not move it, leaving the conversation does).
  const pendingForkRef = useRef<{ conv: number; index: number; oldTail: ChatMessage[] } | null>(null);
  // v1.325.0: the user pressed Stop on the running turn — its queued messages
  // wait for a press, and a Try again stopped before its first word puts the
  // earlier reply back. Reset when the next turn starts.
  const stoppedRef = useRef(false);
  // v1.325.0: the conversation map (a list of the questions to jump between).
  const [mapOpen, setMapOpen] = useState(false);
  // The folder THIS conversation was given for its files (v1.244.0 — see
  // placeInWorkfolder): shown as a chip, and later attachments join it. The
  // ref is what the next attach reads; the state is what the chip renders.
  const convFolderRef = useRef<string | null>(null);
  const [workfolder, setWorkfolder] = useState<string | null>(null);
  // Why the chat's previous folder was not used, when it was replaced.
  const [workfolderNote, setWorkfolderNote] = useState("");
  // A FOLDER OF DOCUMENTS COULD BE ONE SUMMARY SHEET (v1.251.0, C-04).
  // `batch_documents` has existed since v1.133.0 and is deliberately NOT
  // auto-armed (cost: about one model call per document), so it has always sat
  // behind a "+" menu click nobody knew to make. When this chat is pointed at a
  // folder, ask the daemon what a batch would REALLY process and offer it with
  // that number and the spend attached. Dismissable, per folder.
  const [batchPreview, setBatchPreview] = useState<BatchPreview | null>(null);
  const [batchDismissed, setBatchDismissed] = useState("");
  useEffect(() => {
    const folder = (workspaceDir || "").trim();
    setBatchPreview(null); // the offer belongs to the folder that earned it
    if (!folder) return;
    let live = true;
    void (async () => {
      try {
        const pv = await post<BatchPreview>("/documents/batch/preview", { folder });
        if (live && pv && pv.count >= BATCH_SUGGEST_MIN) setBatchPreview(pv);
      } catch {
        /* an unreadable or missing folder simply gets no offer */
      }
    })();
    return () => {
      live = false;
    };
  }, [workspaceDir]);
  const [uploading, setUploading] = useState(false);
  // v1.275.0: `uploading` is React state (lags a frame); the ref is the truth a
  // send checks synchronously. A send pressed while files are still uploading
  // used to go WITHOUT the files and nothing said so; now it waits for them.
  const uploadingRef = useRef(false);
  // C7-D3: conversation-scoped count of in-flight upload batches so concurrent
  // uploads wait for ALL files before clearing `uploading`, and a late finish
  // from a previous conversation never clears the active conversation's upload.
  const uploadCountRef = useRef(0);
  const queuedSendRef = useRef(false);
  // v1.322.0 (borrowed from assistant-ui's thread-switch fixes): which
  // CONVERSATION this window is on. It moves only when a chat is opened or
  // started — never on Stop — so an upload that finishes after the user left
  // never lands in the conversation they moved to.
  const convGenRef = useRef(0);
  useEffect(
    () => () => {
      convGenRef.current += 1;
    },
    [],
  );
  // v1.323.0: FOLLOW-UP QUESTIONS (setting chat_followups, off by default) —
  // fetched after a finished reply, shown only while that reply is the newest.
  const followupsOnRef = useRef(false);
  // Next leaps 15-a: the turn whose "From memory" pop-up appears by itself
  // (the newest reply only; null = none), and the items each chat has shown
  // in a pop-up this visit (by chat; the saved `usedShown` marks keep it
  // across a reload), so the same items never bring it back by itself.
  const [memoryPopTurn, setMemoryPopTurn] = useState<string | null>(null);
  const memoryShownRef = useRef<Map<string, Set<string>>>(new Map());
  // v1.435.0 (D3): "Start new chats local only" (setting chat_new_local_only),
  // read with the follow-ups setting; `localOnlyTouchedRef` = the user pressed
  // the switch in this chat, so a late read never overrides their choice.
  const newChatsLocalRef = useRef(false);
  const localOnlyTouchedRef = useRef(false);
  const [followups, setFollowups] = useState<{ forLen: number; items: string[] } | null>(null);
  const [dragging, setDragging] = useState(false);
  // v1.250.0 (S-05): the composer's text/caret/dismissals/highlight live in a
  // store, not in this component — a keystroke re-renders the textarea, the
  // pickers and the send arrow, and nothing else. `composer.get().text` is the
  // synchronous read every send path uses; `setText` is the ref API that
  // prefill, dictation, retry and ?ask= write through.
  const composerRef = useRef<ComposerStore | null>(null);
  if (composerRef.current === null) composerRef.current = createComposerStore();
  const composer = composerRef.current;
  // Empty-state example chips (v1.198.0). The initializer must be
  // DETERMINISTIC: this page is prerendered, so a random initial render would
  // bake one trio into the build's HTML and hydration-mismatch nearly every
  // live visit. We render the stable first three (anchor-led, same first chip
  // as any pick), then rotate in an effect AFTER hydration. Calm chat W1-3:
  // three quiet pills under the card, not four.
  const [examples, setExamples] = useState<string[]>(() =>
    CHAT_EXAMPLES.slice(0, NEW_CHAT_SUGGESTIONS),
  );
  useEffect(() => {
    // Rotate only after hydration (the roster-fold idiom, like approvalMode
    // below): server HTML and first client render must agree, and both lead
    // with the CHAT_EXAMPLES[0] anchor so no visible first-chip swap.
    setExamples(pickExamples(NEW_CHAT_SUGGESTIONS));
  }, []);
  // "+" TOOLS MENU (chat mode): armed registry tool names — sent as `tools` on
  // every /chat turn and kept across turns until "New chat" / a thread switch.
  const [selectedTools, setSelectedTools] = useState<string[]>([]);
  // "+" CONNECTOR TOGGLES (chat mode): connector ids toggled ON — sent as
  // `connectors` on every /chat turn. An MCP connector arms its whole tool
  // group server-side; a memory connector grounds the turn with its store.
  const [selectedConnectors, setSelectedConnectors] = useState<string[]>([]);
  // APPROVAL POSTURE (v1.188.0): how the mid-turn ask behaves. Hydrated from
  // the localStorage DEFAULT after mount (SSR parity — the roster-fold idiom);
  // a thread's saved setup overrides it on open; New chat returns to the
  // default. Changing it in an open thread persists with that thread.
  const [approvalMode, setApprovalMode] = useState<ApprovalMode>("approve_for_me");
  // v1.353.0: true once THIS conversation's posture was decided here (a
  // thread's saved setup restored it, or the user pressed the chip), so the
  // device default read below never overrides it. A new chat clears it.
  const approvalPinnedRef = useRef(false);
  useEffect(() => {
    try {
      setApprovalMode(asApprovalMode(localStorage.getItem(APPROVAL_MODE_KEY)));
    } catch {
      /* storage unavailable — the default stands */
    }
    // v1.353.0: Settings › Permissions "Approvals in chat" (also set by
    // chat's settings tools) IS the default — read once per visit
    // (lib/approvalDefault). Not set = the chip's own default stands.
    let alive = true;
    void readDeviceApproval().then((mode) => {
      if (!alive || !mode) return;
      try {
        localStorage.setItem(APPROVAL_MODE_KEY, mode);
      } catch {
        /* storage unavailable — this visit still starts from it */
      }
      if (!approvalPinnedRef.current) setApprovalMode(mode);
    });
    return () => {
      alive = false;
    };
  }, []);
  // v1.332.0: "LOCAL ONLY". Wired like the posture above: hydrated from the
  // user's last choice after mount, a thread's saved setup overrides it on
  // open, New chat returns to the last choice, and a change persists with the
  // thread. The ref is what sends and saves read (they fire from stale
  // closures); `setLocalOnlyNow` writes both.
  const [localOnly, setLocalOnly] = useState(false);
  const localOnlyRef = useRef(false);
  // H-18: the saved setup could not be read (the daemon serves it Local
  // only), and whether the person turned Local only off in this chat.
  const [localOnlyUnread, setLocalOnlyUnread] = useState(false);
  const localOnlyOffPressedRef = useRef(false);
  function setLocalOnlyNow(on: boolean) {
    localOnlyRef.current = on;
    setLocalOnly(on);
  }
  // v1.428.0: the apps that hold THIS chat Local only (it used Microsoft 365,
  // whose data stays on the user's own models): the switch stays on, and says
  // why. Read from the saved setup on open, and again when the user tries to
  // turn the switch off (the daemon writes the hold during a turn).
  const [localOnlyHeld, setLocalOnlyHeldState] = useState<string[]>([]);
  const localOnlyHeldRef = useRef<string[]>([]);
  function setLocalOnlyHeld(holds: string[]) {
    localOnlyHeldRef.current = holds;
    setLocalOnlyHeldState(holds);
  }
  useEffect(() => {
    setLocalOnlyNow(readLocalOnlyDefault());
    setLocalOnlyHeld([]);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, after mount
  }, []);
  // v1.332.0: the send waiting on the ask-first card (drawn in the dock), and
  // the daemon's refusal of the last turn (shown with its two actions).
  const [cloudAsk, setCloudAsk] = useState<
    (CloudAsk & { id: string; proceed: () => void; keep: () => void }) | null
  >(null);
  const cloudAskRef = useRef(cloudAsk);
  cloudAskRef.current = cloudAsk;
  const [localRefusal, setLocalRefusal] = useState<LocalOnlyRefusal | null>(null);
  // Bumped on every USER edit to the thread setup (tools/skill/workspace/model)
  // — drives the persist-on-change effect below. Restores never bump it, so
  // merely opening a thread can't churn its updated_at with an echo save.
  const [setupVersion, setSetupVersion] = useState(0);
  const [toolsOpen, setToolsOpen] = useState(false);
  const [toolQuery, setToolQuery] = useState("");
  // "+" menu: category groups the user has collapsed (selection is unaffected).
  const [collapsedCats, setCollapsedCats] = useState<Set<string>>(new Set());
  const [toolCatalog, setToolCatalog] = useState<ToolOption[] | null>(null);
  const [toolsError, setToolsError] = useState<string | null>(null);
  // "/" SKILL PICKER (both modes): the chosen skill rides along as `skill` on
  // every turn until its chip is cleared. `slashDismissed` = Esc closed the
  // dropdown for the current "/…" text (any edit reopens it).
  const [skills, setSkills] = useState<SkillOption[] | null>(null);
  const [activeSkill, setActiveSkill] = useState("");
  // skillIndex / slashDismissed / atDismissed / caret: see `composer` above
  // (v1.250.0, S-05) — they are the composer's, and the composer re-renders
  // alone when they change.
  // "@" agent picker (v1.150.0): the catalog + whether Esc closed the dropdown.
  const [mentionable, setMentionable] = useState<MentionableAgent[] | null>(null);
  // v1.324.0: what the user's apps offer under "/" (prompts) and "@"
  // (resources), the resources picked for the NEXT message, and the prompt
  // whose little form is open.
  const [packPrompts, setPackPrompts] = useState<PackPrompt[] | null>(null);
  const [packResources, setPackResources] = useState<PackResource[] | null>(null);
  const [appResources, setAppResources] = useState<PackResource[]>([]);
  // v1.325.0: "Ask Jarvis about this page" — the page the next message asks
  // about (a chip above the box; consumed by the send).
  const [pageCtx, setPageCtx] = useState<PageContext | null>(null);
  // v1.328.0 (calm chat W3-1): saved chats picked with "@" for the NEXT
  // message (chips in the card; consumed by the send like attachments). The
  // ref is what a send reads (sends fire from stale closures); the note is
  // the quiet "Up to 3 chats" a pick past the cap leaves beside the chips.
  const [chatRefs, setChatRefsState] = useState<ChatRefPick[]>([]);
  const chatRefsRef = useRef<ChatRefPick[]>([]);
  const setChatRefs = useCallback((next: ChatRefPick[]) => {
    chatRefsRef.current = next;
    setChatRefsState(next);
  }, []);
  const [chatRefNote, setChatRefNote] = useState("");
  const atKeysRef = useRef<AtKeyHandler | null>(null);
  const [promptForm, setPromptForm] = useState<PackPrompt | null>(null);
  const packListsAtRef = useRef<{ prompts: number; resources: number }>({ prompts: 0, resources: 0 });
  // TALKING TO AN AGENT (v1.284.0): after "@builder …" the follow-ups keep
  // going to builder — participant keys ("builtin:builder"); [] = Iron Jarvis.
  // Set after every round, restored from the saved conversation on open,
  // cleared by "Back to Jarvis", a new chat, or a different @ in the text.
  const [addressee, setAddressee] = useState<string[]>([]);
  const addresseeRef = useRef<string[]>([]);
  addresseeRef.current = addressee;
  // The agent a running hand-off session belongs to (v1.284.0), so its reply
  // bubble is attributed to it when the run lands; null = a plain escalation.
  const awaitingWhoRef = useRef<string | null>(null);
  // v1.345.0: an @-ROUND in flight — who was asked (the names typed after
  // "@") and when it was sent, for the live bubble's "builder is working ·
  // 2:13". The ref is read by the thread_updated effect: while the round's
  // POST is airborne, the daemon's append for THIS chat is announced on the
  // bus before the POST answers, and the POST's own re-read lands it.
  const [panelLive, setPanelLive] = useState<{ names: string[]; since: number } | null>(null);
  // The conversation generation (convGenRef) whose round is airborne, or
  // null — keyed on the generation so a round of a LEFT conversation can
  // never clear (or be mistaken for) the open one's.
  const panelLiveRef = useRef<number | null>(null);
  // v1.420.0 (C6.4): the @-round in flight, by the name the daemon knows it
  // by (`round_id`), so Stop can end it: the daemon's round is told to stop
  // (POST /chat/panel/{id}/stop) and this page's wait is aborted. Keyed on
  // the conversation generation like panelLiveRef.
  const panelRoundRef = useRef<{ id: string; gen: number; controller: AbortController } | null>(
    null,
  );
  // Caret offset in the composer. The picker keys off the "/" token AT THE
  // CARET (v1.105.0), not the start of the message, so it needs to know where
  // the cursor is — mid-sentence "/" is the whole point of that change.
  const [error, setError] = useState<string | null>(null);
  // v1.449.0 (Wave B, item 16): a SMALL action's failure — a file that
  // would not upload, a chat that would not commit to memory, a saved
  // workflow that would not start, a queue or steer refusal — has its own
  // dismissible line (`chat-notice`, role=status, an ×). It used to share
  // `error` with the turn, so a failed upload read as a failed reply: the
  // danger tone, an alert, and no way to clear it short of the next turn.
  const [notice, setNotice] = useState<string | null>(null);
  // v1.449.0 (Wave B, item 16): the ONE always-mounted announcer a screen
  // reader hears when a turn ends (lib/replyLive): empty while a turn runs,
  // set ONCE at its end ("Reply ready." / the failure line's words /
  // "Stopped."), cleared when the next turn starts. The live bubble's own
  // region exists only while it streams, so nothing used to say the reply
  // had landed.
  const [replyLive, setReplyLive] = useState("");
  const wasChatBusyRef = useRef(false);
  const stoppedBeforeRef = useRef(false);
  // AN review (v1.449.0): the conversation the running turn belongs to
  // (`convGenRef` at its start). Leaving it mid-turn (New chat, another chat)
  // ends the wait by `setChatBusy(false)` / `setAwaitingId(null)` with NO
  // reply — the announcer must say nothing then, not "Reply ready.".
  const liveConvGenRef = useRef(0);
  // AN review (v1.449.0): a hand-off to an agent is under way — `sendAgent`
  // has been called and has not yet named its session (or failed). Between
  // the chat lane's `setChatBusy(false)` and `setAwaitingId(id)` nothing is
  // busy for a moment, and that gap is not a reply landing.
  const handOffRef = useRef(false);
  // AN review (v1.449.0): the small-action notice's sr-only announcer. The
  // visible `chat-notice` line is mounted WITH its words, which a screen
  // reader often never reads (the bell's v1.352.0 lesson), so the words are
  // ALSO put into this always-mounted status region.
  const noticeLive = notice ?? "";
  // The failure line's VISIBLE words, as rendered this pass, for the
  // announcer to read at the moment a turn ends (a ref: no extra effect dep).
  const errorLineRef = useRef<string | null>(null);
  // v1.354.0 (G28): the technical text behind the CURRENT failure line, kept
  // with the line it belongs to so a later error from another path never
  // wears a stale hover (read only when `text === error`). A ref, not state:
  // the line re-renders with setError anyway.
  // v1.355.0 (G29): it also keeps the line's headline, the press that fixes
  // it (`fix_kind` / `fix_provider`, lib/failureActions) and whether the
  // failed turn put the typed message back in the box — all keyed to the
  // same line, read only when `text === error`.
  const errorTechRef = useRef<{
    text: string;
    technical: string;
    title?: string;
    fixKind?: string;
    fixProvider?: string;
    draftBack?: boolean;
    /** v1.510.0 (L4): what the failed turn already did and kept, in the
     *  daemon's words ("Before it failed, this reply made notes.md. …"). */
    kept?: string;
  }>({ text: "", technical: "" });
  // v1.355.0 (G29): the failure line's Details fold is open for THIS line
  // (keyed to its text, so a new failure always starts folded).
  const [errorDetailsFor, setErrorDetailsFor] = useState<string | null>(null);
  // v1.355.0 (G29): the failure line's own facts — only for the line the ref
  // was written for — and the ONE press that fixes it (lib/failureActions):
  // the daemon's typed `fix_kind`, else the turn's provider row on /health
  // (or the CLI it is served through) saying installed and signed out.
  const errFacts =
    error && errorTechRef.current.text === error ? errorTechRef.current : null;
  const errorDetailsOpen = !!error && errorDetailsFor === error;
  const turnFix =
    errFacts && !localRefusal
      ? failureAction(errFacts, daemonHealthForFix, trouble.provider)
      : null;
  // v1.449.0 (Wave B, item 16): the words the failure line SHOWS this pass
  // (the same expression the line renders), kept for the announcer below.
  errorLineRef.current = error
    ? turnFix && turnFix.kind !== "refusal" && errFacts?.title
      ? errFacts.title
      : error
    : null;
  // v1.449.0 (Wave B, item 16): the announcer follows the turn's edge. A
  // turn starting empties it (so the next end is a CHANGE a screen reader
  // reads); a turn ending fills it once — nothing when the failure line
  // (an alert of its own) carries the sentence, "Reply stopped." for a Stop
  // (the `stoppedRef` the queue effects read), else "Reply ready.". `error`
  // and the busy flag land in the same commit on every end path (both chat
  // lanes set the line, then the flag, in one continuation), so the ref
  // already holds the line here.
  // AN review (v1.449.0): the edge is `busy` (a chat turn OR an agent's
  // run), not the chat lane's flag alone — an escalated turn ends the chat
  // lane and hands the question to an agent, and its reply is ready when the
  // AGENT's reply lands, not when the chat lane let go. Two silences: a
  // hand-off in flight (`handOffRef`: the lane's flag is down, the session
  // not yet named), and a conversation that was LEFT mid-turn (`convGenRef`
  // moved: the wait ended with no reply).
  const anyBusy = awaitingId !== null || chatBusy;
  useEffect(() => {
    if (anyBusy) {
      // Captured on EVERY rise (a hand-off's agent run rises in the same
      // conversation with the same flags, so re-reading them changes
      // nothing; a turn after a failed hand-off and a New chat must read the
      // NEW conversation, or its end would be silenced as "left").
      liveConvGenRef.current = convGenRef.current;
      // A Stop flag left by an EARLIER turn is not this turn's (sendChat
      // resets it; the messaging lane does not).
      stoppedBeforeRef.current = stoppedRef.current;
      wasChatBusyRef.current = true;
      setReplyLive("");
      return;
    }
    if (!wasChatBusyRef.current) return;
    // A hand-off in flight: the agent's run is about to be busy; wait for it.
    if (handOffRef.current) return;
    wasChatBusyRef.current = false;
    // Left mid-turn: no reply landed here, so nothing to announce.
    if (liveConvGenRef.current !== convGenRef.current) return;
    const stopped = stoppedRef.current && !stoppedBeforeRef.current;
    setReplyLive(replyLiveWords({ stopped, errorLine: errorLineRef.current }));
  }, [anyBusy]);
  // v1.355.0 (G29): the Sign in press — the same hook the Accounts row and
  // the connect doors use; a pane that opened refreshes /health so the
  // provider turns green by itself once the user finishes there.
  const { signIn: cliSignIns, start: startCliSignIn } = useCliSignIn(() => daemonRefreshForFix());
  // v1.355.0 review (G29): the pane hint and a launch error belong to the
  // FAILURE the press was made for. Each failure writes a NEW
  // `errorTechRef` object, so its identity is that failure's: a later one (a
  // Retry that failed again, a sign-in that expired again hours later)
  // offers Sign in afresh instead of pointing at a pane that may be gone.
  const [signInFor, setSignInFor] = useState<object | null>(null);
  const signInHere = !!errFacts && signInFor === errFacts;
  const [offline, setOffline] = useState(false);
  // v1.354.0 (G31): the chat's own offline hint clears BY ITSELF when Iron
  // Jarvis answers again. It used to stay until the user sent, retried or
  // switched chats, because nothing here read the reconnect edge. The edge
  // alone (lib/daemonEpoch — never the whole /health context, so the page
  // re-renders on a reconnect and on nothing else); the first value is not
  // an edge, and a page that was never offline does nothing.
  const daemonEpoch = useDaemonEpoch();
  const epochSeenRef = useRef(daemonEpoch);
  useEffect(() => {
    if (epochSeenRef.current === daemonEpoch) return;
    epochSeenRef.current = daemonEpoch;
    if (!offline) return;
    setOffline(false);
    // The list the outage left empty (or stale) is read again now.
    void refreshThreads();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [daemonEpoch]);
  // Threads sidebar: the saved-conversation list + which one is loaded.
  const [threads, setThreads] = useState<ThreadSummary[]>([]);
  const [threadId, setThreadId] = useState<string | null>(null);
  // Next leaps 04-a: a chat is being OPENED (openThread's read has not
  // answered yet). Until it does the pane has no thread id and, with no copy
  // in this window, no messages, yet it is no new chat: the pick-up card
  // waits. `openingGenRef` is the open it belongs to (a newer open, or New
  // chat, owns the pane after it).
  const [openingChat, setOpeningChat] = useState(false);
  const openingGenRef = useRef<number | null>(null);
  const openingTargetIdRef = useRef<string | null>(null);
  // Readiness 12B review: the chat this page has open, for this window's bell
  // (lib/chatAway.shownHere) — a waiting chat whose card is here is not pinged.
  useEffect(() => {
    noteShowing(viewerRef.current, threadId ?? "");
  }, [threadId]);
  // Open MESSAGING thread (owner === "daemon", v1.136.0): the daemon writes it
  // (phone conversation mirrored here live); the composer replies through
  // POST /comm/threads/{id}/send and the page NEVER autosaves it.
  const [commMeta, setCommMeta] = useState<{
    channel: string;
    display: string;
  } | null>(null);
  // Mirror for send()/watchers that fire from keydown handlers and timers.
  const commMetaRef = useRef<{ channel: string; display: string } | null>(null);
  commMetaRef.current = commMeta;
  // Share dialog for the OPEN thread (full transcript / compacted digest).
  const [shareOpen, setShareOpen] = useState(false);
  // Paired-phone mode: quiet Deliverables drawer & PC-only control gating.
  const [phoneDoor, setPhoneDoor] = useState(false);
  useEffect(() => {
    setPhoneDoor(onPhoneDoor());
  }, []);
  const [deliverablesOpen, setDeliverablesOpen] = useState(false);
  const [deliverablesBusy, setDeliverablesBusy] = useState(false);
  const [deliverablesErr, setDeliverablesErr] = useState<string | null>(null);
  const [deliverablesData, setDeliverablesData] = useState<PhoneSessionDeliverablesResponse | null>(null);
  useEffect(() => {
    if (!deliverablesOpen || !threadId) return;
    let alive = true;
    setDeliverablesBusy(true);
    setDeliverablesErr(null);
    getPhoneSessionDeliverables(threadId)
      .then((res) => {
        if (!alive) return;
        setDeliverablesData(res);
      })
      .catch((e: unknown) => {
        if (!alive) return;
        const bodyCode = (e as { body?: { code?: unknown } } | null)?.body?.code;
        if (bodyCode === "phone_refused") {
          setDeliverablesErr("Open this on your PC.");
        } else {
          setDeliverablesErr(e instanceof Error && e.message ? e.message : "Could not load deliverables.");
        }
      })
      .finally(() => {
        if (alive) setDeliverablesBusy(false);
      });
    return () => {
      alive = false;
    };
  }, [deliverablesOpen, threadId]);
  // v1.322.0: what an "Edit and resend" cut away, until the next send, so a
  // stray press can be undone (borrowed idea: assistant-ui's edit composer,
  // which changes nothing until Send — here the cut stays immediate, as
  // v1.278.0 defined it, and gains an Undo).
  const [editUndo, setEditUndo] = useState<{ before: ChatMessage[]; text: string; files: UploadedFile[] } | null>(null);
  // v1.322.0: the chat whose delete item was pressed once (armed).
  const [deleteArmedId, setDeleteArmedId] = useState<string | null>(null);
  // v1.328.0 (calm chat W3-3): ARCHIVE. A chat still working is not archived
  // until the user says to stop it (`archiveAsk` = the dialog, with the
  // daemon's own words for what is running). `archivedThreads` is GET
  // /chat/threads?archived=only (every project); `archivedView` swaps the
  // rail's list for it. `archiveNote` is the one sentence said when work
  // kept going after an archive (it could not be stopped from here).
  const [archiveAsk, setArchiveAsk] = useState<{
    id: string;
    title: string;
    running: string[];
  } | null>(null);
  const [archiveBusy, setArchiveBusy] = useState(false);
  const [archiveError, setArchiveError] = useState<string | null>(null);
  const [archiveNote, setArchiveNote] = useState<string | null>(null);
  const [archivedThreads, setArchivedThreads] = useState<ThreadSummary[]>([]);
  const [archivedView, setArchivedView] = useState(false);
  // v1.760.0 (the owner, 2026-12-17: archiving "dead simple and
  // understood"): after an archive, a short note says what moved and where
  // (Archived, at the foot of the list) with Show and Bring back, and the
  // Archived link glows once (`archiveLanded`). Every archive on this page
  // (a row's button or ⋯, a drop, the "Stop and archive" question) comes
  // through archiveThread, so each one says so.
  const chatArchNote = useArchivedNote<ArchiveRow>();
  const [archiveLanded, setArchiveLanded] = useState(0);
  // Calm UI redesign S7 (AUDIT Q5): on a wide screen the app sidebar holds
  // the conversation list — this page's own thread rail, portaled in (layout
  // only: same state, same rename / pin / move / delete). No slot (a phone, a
  // test, a pop-out) keeps the rail where it always was.
  // v1.406.0 (part 1): while the page shows its CODE view this chat is kept
  // behind it (components/chat/ChatCodeSurface) and gives the slot up — the
  // sidebar then holds the coding sessions, never a hidden chat list.
  const chatSlotLive = useChatSlot();
  const chatSlot = surfaceHidden ? null : chatSlotLive;
  // v1.406.0 review + part 7 review: read by the page's WINDOW listeners
  // (a file dropped anywhere, "Switch model" from Ctrl K or the demo strip,
  // the microphone and Voice Chat): they belong to the view on screen —
  // behind the Code view they must not act on this hidden chat (a file
  // dropped on a coding session's box was ALSO attached here, and "Switch
  // model" opened this hidden chat's menu over the Code view).
  const surfaceHiddenRef = useRef(surfaceHidden);
  surfaceHiddenRef.current = surfaceHidden;
  const [threadQuery, setThreadQuery] = useState(""); // sidebar title filter
  // v1.446.0 (review item 10): the rail's OLDER pages ("Show older chats"),
  // for the chat list and the Archived view. The refs hold what the list
  // has read (a fresh page 1 keeps them: lib/chatList.withFreshFirstPage);
  // the state is what the button draws.
  const olderPagesRef = useRef<OlderPages<ThreadSummary>>(noOlderPages());
  const archivedPagesRef = useRef<OlderPages<ThreadSummary>>(noOlderPages());
  const [olderUi, setOlderUi] = useState({ may: false, busy: false, failed: false });
  const [archivedOlderUi, setArchivedOlderUi] = useState({ may: false, busy: false, failed: false });
  // v1.446.0: "Search chats" asks the daemon (titles AND the words said in
  // every chat, archived ones in the Archived view). Until it answers, and
  // when it cannot be reached, the box filters the titles already listed.
  const chatSearch = useChatSearch(threadQuery, archivedView);
  const searchRows = chatSearch.results as (ThreadSummary & ChatSearchRow)[] | null;
  // Pinned threads (per-device view preference) + inline rename state.
  const [pinnedIds, setPinnedIds] = useState<string[]>([]);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  // Commit-to-memory (per-thread): in-flight id + transient success id.
  const [rememberingId, setRememberingId] = useState<string | null>(null);
  const [rememberedId, setRememberedId] = useState<string | null>(null);
  const [threadsLoading, setThreadsLoading] = useState(true); // first threads fetch
  // v1.449.0 (Wave B, item 16): why the rail's LAST list read failed, null
  // once one lands. Shown only while the rail has nothing to show: a failed
  // first read used to be a quiet catch and an empty rail ("my chats are
  // gone"); now it is "Your chats couldn't load. Try again." (lib/loadFailed).
  const [threadsFailed, setThreadsFailed] = useState<FailureLike | null>(null);
  // v1.311.0: the scope the sidebar's list was last ASKED for (undefined =
  // never). A list answer applies only while its scope is still this one, so a
  // slow answer for an old scope can never repaint the rail; and a request for
  // the scope already asked for is not sent again.
  const listScopeRef = useRef<string | null | undefined>(undefined);
  // v1.315.0 (thread-rail-scope-silent): the rail's scope switch changes the
  // RAIL only. The open chat, its project, the composer's project and every
  // save stay exactly as they are (the verifier caught that wiring it to
  // chooseProject("") would re-save the open chat as "no project").
  // v1.329.0 (calm chat W5 G3): inside a project chat the rail is the SAME
  // grouped list as everywhere else: that project's group first and open,
  // every other group folded to a heading that still shows its dot. The
  // project's own chats still come from the scoped read (complete; the
  // unscoped list is the newest 100), the rest from one unscoped read
  // (`otherThreads`). The switch is now a FILTER: `railOnly` shows just this
  // project's chats as one plain list ("Only <project>"), nothing re-read.
  const [railOnly, setRailOnly] = useState(false);
  // The project the rail is showing (the render's copy of listScopeRef).
  const [railScope, setRailScope] = useState<string | null>(null);
  const [otherThreads, setOtherThreads] = useState<ThreadSummary[]>([]);
  // True once the page KNOWS its project: /projects answered (or failed), or
  // the user picked/cleared one. Before that a null projectId is "not known
  // yet", not "no project".
  const projectsSettledRef = useRef(false);
  const mountedRef = useRef(false);
  // The reader scrolled up: show a "Jump to latest" pill and STOP auto-scrolling
  // so streamed tokens don't yank them back down while they re-read.
  const [showJump, setShowJump] = useState(false);
  // PROJECT PANEL: the chat's context spine. Selecting a project scopes the
  // thread list, tags every turn/save/session with project_id (the daemon
  // grounds replies in the project's instructions + knowledge), points the
  // workspace at the project folder, and arms the file essentials. Selection
  // is only ever explicit (picker, ?project= deep link, or the last-used
  // choice) — the daemon's "active project" never auto-applies here.
  // FE-P1-7: read from the shared `useChatProjects()` store directly (no extra
  // render lag and no duplicate GET /projects alongside AppSidebar).
  const sharedProjects = useChatProjects();
  const [localAddedProjects, setLocalAddedProjects] = useState<ProjectOption[]>([]);
  const projects = useMemo<ProjectOption[]>(() => {
    const base = (sharedProjects ?? []) as ProjectOption[];
    if (localAddedProjects.length === 0) return base;
    const seen = new Set(base.map((p) => p.id));
    const extras = localAddedProjects.filter((p) => !seen.has(p.id));
    return extras.length ? [...extras, ...base] : base;
  }, [sharedProjects, localAddedProjects]);
  const [projectId, setProjectId] = useState<string | null>(null);
  const [promoting, setPromoting] = useState(false); // folder → project POST in flight
  // AUTO TOOLS (chat mode): the daemon reads each request and arms matching
  // safe tools (files/documents/web/vision) in the free "+" slots — explicit
  // picks always ride first, and replies still list exactly what RAN. Default
  // ON (the seamless path); the composer chip toggles it, persisted.
  const [autoTools, setAutoTools] = useState(true);
  // Mirrors projectId for saves/sends that fire from timers + event watchers.
  const projectIdRef = useRef<string | null>(null);
  // True while the armed tools are exactly what THIS panel auto-armed —
  // deselecting the project then clears only that set, never a user's own.
  const autoArmedRef = useRef(false);

  // v1.311.0: only the event types this page reads reach it — a browser tab
  // switch or the router's provider.routed no longer re-runs the whole page
  // (see chatEventTypes.ts). Module-level options: one stable list.
  const { events } = useEvents(150, CHAT_EVENTS_OPTS);
  // Threads are scoped to the selected project (the daemon filters by
  // project_id); with no project every saved conversation shows. The sidebar's
  // title filter narrows client-side on top. v1.327.0: pinned chats are drawn
  // first by ThreadGroups (its "Pinned" group), so no sort here.
  const visibleThreads = useMemo(() => {
    // v1.446.0: the daemon's search answer, once it has one (this project's
    // rows when the rail is in a project); the loaded titles until then.
    if (searchRows && !archivedView) {
      return railScope ? searchRows.filter((t) => t.project_id === railScope) : searchRows;
    }
    return filterTitles(threads, threadQuery);
  }, [threads, threadQuery, searchRows, archivedView, railScope]);
  // v1.329.0 (G3): the chats OUTSIDE the rail's project (other projects and
  // No project), from the unscoped read. A row of the rail's own project is
  // the scoped list's to show (it may be newer), so it is left out here.
  const railOthers = useMemo(() => {
    if (!railScope) return [] as ThreadSummary[];
    const own = new Set(threads.map((t) => t.id));
    return otherThreads.filter((t) => t.project_id !== railScope && !own.has(t.id));
  }, [otherThreads, threads, railScope]);
  // Every row the rail can show, for the row ⋯ menu and the actions behind it.
  // v1.446.0: a search result the loaded list does not hold (an older chat)
  // is listed too, so its ⋯ menu, its dot and its rename work.
  const listedThreads = useMemo(() => {
    const base = railOthers.length ? [...threads, ...railOthers] : threads;
    if (!searchRows || archivedView) return base;
    const have = new Set(base.map((t) => t.id));
    const extra = searchRows.filter((t) => !have.has(t.id));
    return extra.length ? [...base, ...extra] : base;
  }, [threads, railOthers, searchRows, archivedView]);
  const visibleOthers = useMemo(() => {
    if (searchRows && !archivedView) {
      return railScope ? searchRows.filter((t) => t.project_id !== railScope) : [];
    }
    return filterTitles(railOthers, threadQuery);
  }, [railOthers, threadQuery, searchRows, archivedView, railScope]);
  // v1.328.0: the same title filter over the archived list.
  const visibleArchived = useMemo(() => {
    if (searchRows && archivedView) return searchRows;
    return filterTitles(archivedThreads, threadQuery);
  }, [archivedThreads, threadQuery, searchRows, archivedView]);

  // Hydrate pins once (per-device preference, like the workspace defaults).
  useEffect(() => {
    try {
      const raw = window.localStorage.getItem("ij_chat_pinned");
      const arr = raw ? (JSON.parse(raw) as unknown) : [];
      if (Array.isArray(arr)) setPinnedIds(arr.filter((x) => typeof x === "string"));
    } catch {
      /* no pins */
    }
  }, []);

  function togglePin(id: string) {
    setPinnedIds((prev) => {
      const next = prev.includes(id) ? prev.filter((x) => x !== id) : [id, ...prev];
      try {
        window.localStorage.setItem("ij_chat_pinned", JSON.stringify(next));
      } catch {
        /* pins just don't persist */
      }
      return next;
    });
  }

  /** Rename any listed thread: fetch its messages, PUT them back with the new
   *  title (the save route treats omitted fields as untouched). */
  // ⋯ THREAD MENU (v1.114.0). The four per-row hover icons (memory / pin /
  // rename / delete) compressed into one kebab whose popout also gained "Add
  // to project". Rendered through a PORTAL with position:fixed — the sidebar
  // Card is overflow-hidden with an inner scroll area, and under Mark 8 the
  // card surface carries backdrop-blur, which hijacks fixed positioning for
  // descendants — a portal to <body> escapes both.
  const [threadMenu, setThreadMenu] = useState<{
    id: string;
    x: number;
    y: number;
    up: boolean;
  } | null>(null);
  const [threadMenuProjects, setThreadMenuProjects] = useState(false);
  // v1.329.0 (calm chat W5 G1): the top bar ⋯'s own "Add to project" list,
  // folded each time that menu opens.
  const [moreProjectsOpen, setMoreProjectsOpen] = useState(false);
  const [assigningThread, setAssigningThread] = useState(false);
  const threadMenuRef = useRef<HTMLDivElement | null>(null);

  function openThreadMenu(e: React.MouseEvent, id: string) {
    const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
    // Open upward when the row sits near the viewport bottom — a fixed menu
    // can't rely on a scroll container to make room for it.
    const up = window.innerHeight - r.bottom < 340;
    setThreadMenuProjects(false);
    setDeleteArmedId(null); // a fresh menu never opens already armed
    setThreadMenu({ id, x: r.right, y: up ? r.top - 4 : r.bottom + 4, up });
  }

  useEffect(() => {
    if (!threadMenu) return;
    const close = () => setThreadMenu(null);
    const onDown = (e: MouseEvent) => {
      if (!threadMenuRef.current?.contains(e.target as Node)) close();
    };
    // v1.329.0: caught first (capture) and kept there, so Escape closes the
    // menu ONLY. On a phone the list sits in the nav drawer, which closes on
    // its own Escape listener.
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      if (hasOpenModal()) return;
      e.stopPropagation();
      close();
    };
    // Any scroll OUTSIDE the menu strands a fixed popout at stale coordinates
    // — close instead of drifting. Scrolls INSIDE it (the project list) are
    // the menu working as intended.
    const onScroll = (e: Event) => {
      if (threadMenuRef.current?.contains(e.target as Node)) return;
      close();
    };
    document.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey, true);
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", close);
    return () => {
      document.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey, true);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", close);
    };
  }, [threadMenu]);

  /** Tag a thread to a project (or null to untag) — the same read-then-PUT
   *  shape renameThread uses; the daemon treats an explicit project_id key as
   *  assign-or-clear and never infers one on update. */
  async function assignThreadProject(id: string, pid: string | null): Promise<boolean> {
    setAssigningThread(true);
    try {
      // Daemon-owned (messaging) threads reject `messages` writes with 409 —
      // tag them with a project_id-only body (the route's carve-out).
      if (listedThreads.find((x) => x.id === id)?.owner === "daemon") {
        await put(`/chat/threads/${encodeURIComponent(id)}`, { project_id: pid });
      } else {
        const t = await get<ThreadDetail>(
          `/chat/threads/${encodeURIComponent(id)}`,
        );
        await put(`/chat/threads/${encodeURIComponent(id)}`, {
          messages: t.messages ?? [],
          project_id: pid,
        });
      }
      // v1.329.0 (calm chat W5 G1): moving the OPEN chat (its top-bar ⋯, or
      // its own row) moves the page with it. Every autosave sends the page's
      // project (`projectIdRef`), so without this the next save put the chat
      // straight back where it was. The thread's own setup still owns the
      // folder, as when it is opened: keepFolder stops "Remove from project"
      // from resetting it to the user's default, which the next save would
      // then write over the chat's saved folder.
      if (saveTargetRef.current.id === id) {
        followThreadProject({ project_id: pid } as ThreadDetail, false, { keepFolder: true });
      }
      void refreshThreads();
      setThreadMenu(null);
      return true;
    } catch (e) {
      if (e instanceof ApiError && e.status === 0) setOffline(true);
      else setNotice(e instanceof ApiError ? e.message : String(e));
      return false;
    } finally {
      setAssigningThread(false);
    }
  }

  /** Resolves true when the new title was saved (v1.329.0: the top bar's
   *  rename reads it to undo its at-once title on a failure). */
  async function renameThread(id: string, title: string): Promise<boolean> {
    const clean = title.trim();
    setRenamingId(null);
    if (!clean) return false;
    try {
      // Same 409 carve-out as assignThreadProject: rename a messaging thread
      // with a title-only body — its messages belong to the daemon.
      if (listedThreads.find((x) => x.id === id)?.owner === "daemon") {
        await put(`/chat/threads/${encodeURIComponent(id)}`, { title: clean });
      } else {
        const t = await get<ThreadDetail>(
          `/chat/threads/${encodeURIComponent(id)}`,
        );
        await put(`/chat/threads/${encodeURIComponent(id)}`, {
          messages: t.messages ?? [],
          title: clean,
        });
      }
      void refreshThreads();
      return true;
    } catch (e) {
      if (e instanceof ApiError && e.status === 0) setOffline(true);
      else setNotice(e instanceof ApiError ? e.message : String(e));
      return false;
    }
  }

  // v1.329.0 (calm chat W4 F8): RENAME THE OPEN CHAT from the top bar's ⋯.
  // The title in the top bar turns into a box in place (the list row's
  // rename does the same in its row). It is its OWN state, not renamingId:
  // with one shared id the list row of the same chat would open a second
  // box, and two boxes would each save on blur. `id` is the chat being
  // renamed, captured at the press, so a save always lands on that chat.
  const [titleRename, setTitleRename] = useState<{ id: string; draft: string } | null>(null);
  // One save per rename: Enter, Escape and the blur that follows the box
  // leaving the page all come through here, and only the first counts.
  const titleRenameOpenRef = useRef(false);
  // Where focus goes back after Enter or Escape: the ⋯ button.
  const titleRenameReturnRef = useRef<HTMLElement | null>(null);

  function startTitleRename(id: string, current: string, returnTo: HTMLElement | null) {
    titleRenameOpenRef.current = true;
    titleRenameReturnRef.current = returnTo;
    setTitleRename({ id, draft: current });
  }

  /** `save` false = Escape (nothing changes). `refocus` = a key ended it, so
   *  focus goes back to the ⋯ button; a blur leaves focus where the user put it. */
  async function endTitleRename(save: boolean, refocus: boolean) {
    if (!titleRenameOpenRef.current) return;
    titleRenameOpenRef.current = false;
    const r = titleRename;
    setTitleRename(null);
    if (refocus) titleRenameReturnRef.current?.focus();
    if (!save || !r) return;
    const clean = r.draft.trim();
    const before = threads.find((t) => t.id === r.id)?.title ?? "";
    if (!clean || clean === before.trim()) return;
    // Shown at once, so the bar never flashes the old title between the
    // box closing and the list coming back. A failed save puts it back.
    setThreads((prev) => prev.map((t) => (t.id === r.id ? { ...t, title: clean } : t)));
    setOpenedTitle((o) => (o && o.id === r.id ? { ...o, title: clean } : o));
    const saved = await renameThread(r.id, clean);
    if (!saved && mountedRef.current) {
      setThreads((prev) => prev.map((t) => (t.id === r.id ? { ...t, title: before } : t)));
      void refreshThreads();
    }
  }

  // A rename box belongs to the chat it was opened on: opening another chat
  // (or a new one) closes it without saving.
  useEffect(() => {
    if (titleRename && titleRename.id !== threadId) {
      titleRenameOpenRef.current = false;
      setTitleRename(null);
    }
  }, [threadId, titleRename]);

  const activeProject = useMemo(
    () => (projectId ? (projects.find((p) => p.id === projectId) ?? null) : null),
    [projects, projectId],
  );
  // v1.315.0: the rail is showing ONLY one project's chats, as one plain list.
  // v1.329.0 (G3): that is now the "Only <project>" filter; a project chat
  // opens on the grouped list with the project's group first.
  const railScoped = Boolean(projectId) && railOnly;
  // The project whose group leads the grouped rail (none on the plain list).
  const railLead = useMemo(() => {
    if (!railScope || railScoped) return null;
    const name =
      projects.find((p) => p.id === railScope)?.name?.trim() || "This project";
    return { projectId: railScope, name };
  }, [railScope, railScoped, projects]);

  // ---- Voice. ONE dictation engine for both the composer mic and hands-free
  // Voice Chat (two instances would fight over the mic / recognition service).
  // Replies are spoken through the shared TTS preference (same toggle as the
  // session page). Voice Chat = listen → auto-send on pause → speak the reply
  // (mic held while speaking, so it never hears itself) → listen again.
  // v1.502.0: dictation is the chat's words, so it carries the chat's Local
  // only switch (a speech service off this network is then refused by name).
  const dictation = useDictation("en-US", { localOnly, threadId });
  // 37-d: reading aloud carries the chat's Local only switch too: OpenAI's
  // voice (only when chosen) never reads a Local only chat; this PC's does,
  // and says why. A switch the page could not read counts as on.
  const tts = useTTS({ threadId, localOnly: localOnly || localOnlyUnread });
  // Token streaming: `stream` drives the live CHAT bubble (deltas + tool cards);
  // `runStream` drives the AGENT working bubble. Both are additive — the
  // non-streaming /chat POST and the session finalize path remain the fallback.
  // v1.250.0 (S-03) / FE-P0-1: the live reply is rendered by <LiveReply> below,
  // which subscribes to textStore + lastEventStore — so streamed tokens never
  // re-render this entire page.
  const stream = useChatStream({ textInState: false, clockInState: false });
  // v1.257.0 (S-02): same treatment the chat lane got in v1.250.0 — the agent
  // text is rendered by <AgentLiveText>, which subscribes to the store, so a
  // token no longer re-renders this page.
  const runStream = useRunStream({ textInState: false });
  // Whether the current streaming turn has fed TTS yet (drives the once-per-turn
  // resetStream in feedTTS).
  const ttsStreamStartedRef = useRef(false);
  const [voiceMode, setVoiceMode] = useState(false);
  // Chars of dictation.transcript already flushed into the composer.
  const dictEmittedRef = useRef(0);
  // Voice Chat only auto-sends text that CAME from dictation — typing while
  // voice chat is on must never fire a surprise send.
  const inputFromVoiceRef = useRef(false);
  // 37-b: the pause send's `armed` is worked out while the page draws, and
  // the ref above turns true AFTER the draw that brought the words (the
  // engine sets the words and clears the live words in one go, so nothing
  // draws again). One extra draw when it turns true arms it: the first words
  // heard are sent on a pause, not only the second lot.
  const [, setVoiceArmTick] = useState(0);
  // Next leaps 37-b: the words the talk key sent (lib/quickListen), and
  // whether the turn running now is that one: its reply is read aloud, that
  // turn only, even with "Read replies aloud" off (the press is the consent).
  const spokenTurnRef = useRef<SpokenTurn | null>(null);
  const speakTurnRef = useRef(false);
  // That turn handed to an agent run: the run whose final reply is read
  // aloud the same way (its session id; null: none).
  const spokenSessionRef = useRef<string | null>(null);
  // The answer window was hidden since the last press: nothing the key sent
  // is read aloud any more (lib/quickListen `onHidden`).
  const quickHiddenRef = useRef(false);

  const bottomRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null); // the message scroll container
  // True while the reader is pinned to (near) the bottom. Only then do streamed
  // tokens auto-scroll; scrolling up releases the pin until they return.
  const pinnedRef = useRef(true);
  // v1.326.0 (calm chat W1-2): true until the transcript is first filled after
  // the page opens or a conversation is left (leaveConversation). That first
  // fill lands at the bottom AT ONCE: a smooth glide from the top of a long
  // chat fired scroll events far from the bottom (each one releasing the pin)
  // while it was still aimed at a bottom a late chart had already moved.
  const openingRef = useRef(true);
  // 48-a (scroll back): the open chat's EARLIER messages, drawn above the
  // live ones. NEVER part of `messages`: the save sends `messages` whole and
  // the daemon works out what leaves the live window from it, so an older
  // row in there would be saved again as a live message (and the two-window
  // merge would see rows it never sent). Read through lib/olderMessages; the
  // ref is the same state, current between renders.
  const [older, setOlderState] = useState<OlderState<ChatMessage>>(() =>
    olderStart<ChatMessage>("", 0),
  );
  const olderRef = useRef(older);
  // Bumped whenever the state starts over for another chat (or New chat):
  // a read still on its way for the chat that was left is dropped.
  const olderGenRef = useRef(0);
  // One fill of the rows in between at a time (see fillOlderGap).
  const olderFillingRef = useRef(false);
  // Where the reader's row was on screen just before an earlier page went in
  // above it; the layout effect puts it back there (holdReadersPlace).
  const olderPlaceRef = useRef<{ el: Element | null; top: number; height: number } | null>(null);
  // Whether the "Earlier messages" line is in view, as its observer last
  // said (see onThreadScroll).
  const olderInViewRef = useRef(false);
  // 48-c: the message a search result opened the chat AT (its position in
  // the chat), marked for a moment; and the scroll to it, made once its row
  // is drawn (the layout effect beside the place hold).
  const [landed, setLanded] = useState<{ threadId: string; at: number } | null>(null);
  const landScrollRef = useRef<{ threadId: string; at: number } | null>(null);
  const landTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  // Synchronous send guard: `busy` is React state and lags a frame, so two
  // Enter keydowns in the same tick both saw busy===false and double-sent. This
  // ref flips instantly and is the real gate; cleared when the turn settles.
  const sendingRef = useRef(false);
  // "+" popover container — outside-click detection needs the DOM node.
  const toolsPopRef = useRef<HTMLDivElement>(null);
  // The "+" button itself: where focus goes back when the project drawer it
  // opened ("Choose a working folder") closes (v1.326.0).
  const plusBtnRef = useRef<HTMLButtonElement>(null);
  // Composer project quick-toggle popover (the cowork switch).
  const projPopRef = useRef<HTMLDivElement>(null);
  const [projMenuOpen, setProjMenuOpen] = useState(false);
  // v1.326.0 (calm chat W1-2): the composer's tools chip and its menu (Auto
  // tools, web, the tools armed by hand, connections).
  const toolMenuRef = useRef<HTMLDivElement>(null);
  const [toolMenuOpen, setToolMenuOpen] = useState(false);
  // v1.329.0 (calm chat W5 G1): the permission chip's menu is open (the chip
  // owns it; the "Jump to latest" pill steps aside while it is).
  const [permissionMenuOpen, setPermissionMenuOpen] = useState(false);
  // The rail IS the project workspace now (Projects left the nav): Files or
  // Knowledge inline; the wide surfaces (tasks/board/media) open from here.
  const [railTab, setRailTab] = useState<"files" | "knowledge">("files");
  // The conversation column can flip to a full project surface (tasks/board/
  // media) IN PLACE — the old project screen, inside the chat module.
  const [projectView, setProjectView] = useState<"chat" | ProjectSurfaceView>(
    "chat",
  );
  // Which "+" submenu flyout is open (skills / connectors / project /
  // workflows).
  const [plusSub, setPlusSub] = useState<
    "skills" | "connectors" | "project" | "workflows" | null
  >(null);
  // Saved workflow defs for the "+" menu's "Run a workflow…" flyout
  // (v1.170.0). null = not fetched yet (the flyout shows a loader);
  // "error" = the daemon didn't answer — a DISTINCT state, because rendering
  // the genuine-empty copy on a failed fetch would claim "you have none"
  // when the truth is "I couldn't ask".
  const [savedWorkflows, setSavedWorkflows] = useState<
    { name: string; description?: string }[] | "error" | null
  >(null);
  const workflowsFetchedRef = useRef(false);
  // Context-window accounting from the LAST turn (v1.146.0). Server-computed;
  // the composer only renders it, so the meter can never disagree with what the
  // planner actually budgeted. Cleared with the conversation.
  const [contextUsage, setContextUsage] = useState<ContextUsage | null>(null);
  // The intelligence plan, release 6: "What is filling this chat" is open
  // (the fullness gauge and the "⋯" menu's row both open the one list).
  const [fillingOpen, setFillingOpen] = useState(false);
  const closeFilling = useCallback(() => setFillingOpen(false), []);
  // Where focus goes back when what opened the list is gone: the "⋯" button
  // (its row unmounts as the list opens). The gauge is its own way back.
  const fillingReturnRef = useRef<HTMLElement | null>(null);
  const fillingReturnTarget = useCallback(() => fillingReturnRef.current, []);
  // Behind the Code view the list goes away with the chat: its Escape is a
  // window key, and the chat kept there never answers one (v1.450.0, AN).
  useEffect(() => {
    if (surfaceHidden) setFillingOpen(false);
  }, [surfaceHidden]);
  // Compaction (v1.153.0). `compactDismissedAt` remembers the fill level the
  // user waved away, so "not now" at 72% stays quiet until the conversation
  // grows meaningfully — and does NOT silence the offer again at 88%.
  const [compactBusy, setCompactBusy] = useState(false);
  const [compactNote, setCompactNote] = useState<string | null>(null);
  const [compactDismissedAt, setCompactDismissedAt] = useState<number | null>(null);
  // Compaction inspect (v1.169.0): the summary STANDING over this thread —
  // SERVER truth (GET /chat/threads/{id}/compaction), fetched on thread load
  // and after a compact, never guessed from the gauge. The chip and card
  // render only while this is a found record.
  const [compaction, setCompaction] = useState<CompactionInfo | null>(null);
  const [compactionOpen, setCompactionOpen] = useState(false);
  // Monotonic fetch id so a slow response for the PREVIOUS thread can never
  // land on the one now open (same shape as chatGenRef for turns).
  const compactionGenRef = useRef(0);
  const [modelMenuOpen, setModelMenuOpen] = useState(false);
  // v1.450.0 (Wave D, item 37): the Undo's "are you sure" is a question line
  // above the composer (chat-undo-confirm), answered with Undo it / Keep.
  const undoQuestion = usePageQuestion();
  // Next leaps 41-c: a press that would start a reply HERE while this chat is
  // working on another computer asks first (askBeforeSplit). The hand-overs
  // whose question was answered "Send here" ask no more.
  const splitQuestion = usePageQuestion();
  const splitAnsweredRef = useRef<Set<string>>(new Set());
  // v1.400.0: the composer's toolbar is ONE ROW whatever model is picked
  // (lib/toolbarFit): it gives up space one chip at a time, least needed
  // first (CHAT_FIT_ORDER: the project's name, Web, Auto tools, "Local only"
  // to "Local", then the model's name truncates, then the permission level,
  // the reasoning words) — all decided by measuring, outside React. The page
  // hears only the settled level (it changes rarely: never per keystroke),
  // for the tooltips of the chips that lost their words.
  const [toolbarFitRef, toolbarFit] = useToolbarFit(CHAT_FIT_ORDER);
  const fitOn = (step: FitStep) => fitStepOn(CHAT_FIT_ORDER, toolbarFit, step);
  // Calm UI redesign S9 (AUDIT Q3): the composer's menu IS the model
  // selector — the title-bar chip is retired, so the app-wide door
  // ("Switch model" in Ctrl K, "Choose a model" on the demo strip) opens it.
  useEffect(() => {
    const onOpen = () => {
      // The Code view on screen opens its own session's menu.
      if (surfaceHiddenRef.current) return;
      setModelMenuOpen(true);
    };
    window.addEventListener("ij:open-switcher", onOpen);
    return () => window.removeEventListener("ij:open-switcher", onOpen);
  }, []);
  // "Make this my default": the conversation's pick becomes the saved default
  // through the one settings writer (ledger + Undo, like any setting).
  const [defaultNote, setDefaultNote] = useState("");
  async function makeDefault() {
    const { provider, model } = splitChoice(choice);
    if (!provider) return;
    try {
      await put("/settings", { values: { default_provider: provider, default_model: model || "" } });
      setDefaultNote("Saved as your default.");
      try {
        daemonRefresh();
      } catch {
        /* the next poll catches up */
      }
    } catch (err) {
      setDefaultNote((err as { message?: string })?.message || "Couldn't save the default.");
    }
  }
  // v1.424.0 (D6): the Iron-Proxy ACCOUNT this chat runs on (null = none:
  // Iron-Proxy's normal pick, exactly as before) — chosen in the model menu
  // under Claude Code / Codex / Grok (lib/chatAccount), kept in the setup,
  // sent on every turn for the provider it serves. The ref: sends fire from
  // stale closures. The list is read when the menu OPENS (never polled).
  const [chatAccount, setChatAccount] = useState<ChatAccountPick | null>(null);
  const chatAccountRef = useRef<ChatAccountPick | null>(null);
  const setChatAccountNow = (pick: ChatAccountPick | null) => {
    chatAccountRef.current = pick;
    setChatAccount(pick);
  };
  const [accountsView, setAccountsView] = useState<AccountsView | null>(null);
  useEffect(() => {
    if (!modelMenuOpen) return;
    let live = true;
    void readChatAccounts().then((view) => {
      if (live) setAccountsView(view);
    });
    return () => {
      live = false;
    };
  }, [modelMenuOpen]);
  // Phase 3 (v1.791.0): Ctrl+Shift+M opens the Model picker app-wide.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (surfaceHiddenRef.current) return;
      if (e.isComposing || e.keyCode === 229 || e.altKey) return;
      if ((e.ctrlKey || e.metaKey) && e.shiftKey && (e.key ?? "").toLowerCase() === "m") {
        e.preventDefault();
        setModelMenuOpen((v) => !v);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  const chatAccounts = useMemo(() => chatAccountsFor(accountsView, chatAccount), [accountsView, chatAccount]);
  /** The ONE way a menu row picks: the choice and the thread setup (the
   *  menu closes itself and remembers the pick — components/chat/ModelMenu).
   *  v1.424.0: and the account it was picked under (lib/chatAccount). */
  function pickModel(v: string, account?: string) {
    setDefaultNote("");
    // The menu lists a model server's `x-fast` / `x-think` once, as `x`
    // (lib/effortVariants): picking it keeps the effort the bar is on, when
    // the server offers that effort for it.
    v = withEffort(v, effortOf(effortValue(choice), models), models);
    setChoice(v);
    setChatAccountNow(accountAfterPick(chatAccountRef.current, v, account, accountsView));
    markSetupChanged();
  }
  // Next leaps 43-d: "Use this model" on a model try's card reaches the
  // latest pick (an event or the address, read outside a render).
  const pickModelRef = useRef(pickModel);
  pickModelRef.current = pickModel;
  // The chip's words: the picker's label, the default named as itself, the
  // raw id in the inner title (components/chat/ModelMenu modelTriggerOf).
  // v1.424.0: and the chat's account after the model ("Opus 4.8 · Work").
  const modelTrigger = useMemo(() => {
    // The chip names the model once; the effort chip beside it says how hard
    // it thinks (lib/effortVariants). The inner title keeps the exact id.
    const defaultBase = defaultModelName
      ? (splitChoice(effortBase(`${defaultProviderId}::${defaultModelName}`, models)).model ?? defaultModelName)
      : defaultModelName;
    const named = modelTriggerOf(effortBase(choice, models), models, defaultProviderId, defaultBase);
    const t = { ...named, raw: modelTriggerOf(choice, models, defaultProviderId, defaultModelName).raw };
    const acct = chatAccount && accountForTurn(chatAccount, choice) ? chatAccount : null;
    return acct ? { ...t, account: acct.name || acct.id } : t;
  }, [choice, models, defaultProviderId, defaultModelName, chatAccount]);
  // One-shot fetch guards for the /tools and /skills catalogs (cached in state;
  // reset on failure so reopening the affordance retries).
  const toolsFetchedRef = useRef(false);
  const skillsFetchedRef = useRef(false);
  // Latest events, readable synchronously inside send() without re-subscribing.
  const eventsRef = useRef<IJEvent[]>(events);
  eventsRef.current = events;
  // Latest attachments, readable from the window-level drop handler (which is
  // registered once and would otherwise close over a stale array).
  const attachmentsRef = useRef<UploadedFile[]>(attachments);
  attachmentsRef.current = attachments;
  // Latest messages, readable inside finalize()/stop() (both fire from timers
  // and event watchers, where `messages` from the closure could be stale).
  const messagesRef = useRef<ChatMessage[]>(messages);
  messagesRef.current = messages;
  // v1.305.0: every suggestion answered in this window, by id. queueSave runs
  // each save through it, so a turn that began BEFORE the press (its history
  // still holds the open ask) can never put the question back on disk.
  const settledSuggestionsRef = useRef<Map<string, ChatSuggestion>>(new Map());
  // v1.499.0: every client question answered in this window (same reason:
  // a turn that began before the press must not put it back). v1.499.1:
  // keyed by the question object it answered, never the client id, so an
  // old answer never lands on a newer question for the same client.
  const settledClientQuestionsRef = useRef<SettledClientQuestions>(new Map());
  // 03-b: every suggestion line answered in this window (same reason).
  const settledWorkNoticesRef = useRef<SettledWorkNotices>(new Map());
  // 19-c: every repeat line answered in this window (same reason).
  const settledRepeatLinesRef = useRef<SettledRepeatLines>(new Map());
  // Next leaps 41-b: a paired computer's question answered here, for every
  // later save of this chat (lib/peerQuestion).
  const settledPeerQuestionsRef = useRef<SettledPeerQuestions>(new Map());
  // Redesign S3/S4: settings cards settled in this window (same reason).
  const settledCardsRef = useRef<Map<string, ConfigCard>>(new Map());
  // Redesign S4 (AUDIT Q9): a message held because it looks like a key or
  // token; `secretSendOkRef` lets "Send anyway" through the guard once.
  const [heldSecret, setHeldSecret] = useState<string | null>(null);
  const secretSendOkRef = useRef(false);
  // Latest thread-doc list (v1.166.0). A turn's async closure spans awaits, so
  // by completion its captured `threadDocs` is stale — a second merge in the
  // same turn (attachments up front, made-docs at the end) would silently drop
  // the first. Every merge below reads AND writes this ref synchronously; the
  // render assignment keeps it in step with every other setThreadDocs site.
  const threadDocsRef = useRef<string[]>(threadDocs);
  threadDocsRef.current = threadDocs;
  // Latest stream tool cards, readable after `stream.run` settles (the closure's
  // `stream.tools` is frozen at send time; this ref tracks re-renders) — source
  // extraction reads it once per turn.
  const streamToolsRef = useRef<readonly ToolCard[]>(stream.tools);
  streamToolsRef.current = stream.tools;
  // Latest ARMED TOOL SET. A mid-turn approval card's "Allow for this
  // conversation" arms a tool DURING a turn, while the escalation body and the
  // turn's own queueSave both run inside the send's pre-turn closure — reading
  // the `selectedTools` binding there silently drops the grant the user just
  // made (the threadDocsRef lesson, v1.166.0). Anything that reads the armed
  // set AFTER a turn has begun reads it here; `armFromApproval` also writes it
  // synchronously so a grant is visible before React re-renders.
  const selectedToolsRef = useRef<string[]>(selectedTools);
  selectedToolsRef.current = selectedTools;
  // v1.312.0 (W4-2): the conversation's GRANTS ("Allow for this
  // conversation"), kept apart from the armed set. Arming alone could not
  // hold one at the 6-tool cap, so the card's "stops asking here" silently
  // failed on a busy thread. A ref, not state: nothing renders the list, and
  // a grant made mid-turn must ride that turn's own save (the
  // selectedToolsRef lesson). Lives exactly as long as the armed set does.
  const grantedToolsRef = useRef<string[]>([]);
  // The plain-words note when a grant could not ALSO be armed (the cap):
  // the tool name, or null. Cleared by the next send, a dismiss, or leaving
  // the conversation.
  const [grantCapNote, setGrantCapNote] = useState<string | null>(null);
  // Next leaps 20-b: the extension's name when "Allow for this chat" on the
  // card that asked to use it could not turn it on (every switch of the chat
  // is on), or null. Cleared like the note above.
  const [extensionCapNote, setExtensionCapNote] = useState<string | null>(null);
  // THREAD SETUP persistence guard: saves include a `setup` snapshot only once
  // it was restored from the open thread or the user actually armed/changed
  // something — a plain reply on a thread whose setup wasn't restored (older
  // daemon, or nothing armed) must never PUT empties over a stored setup.
  const sendSetupRef = useRef(false);
  // v1.311.0: how many USER setup edits this page has seen (markSetupChanged).
  // openThread snapshots it at a cached paint: an edit made before the
  // thread's GET answers is the user acting on the painted conversation, and
  // that GET must then not lay the stored setup back over it.
  const setupEditsRef = useRef(0);
  // Event-id boundary captured at the start of each agent turn: we only treat
  // events NEWER than this as belonging to the current turn. This stops a stale
  // `agent.completed` from the previous turn (same session id, still in the
  // buffer) from instantly "completing" the next turn.
  const sinceRef = useRef<string | null>(null);
  // Guards against overlapping finalize attempts (events + polling can both fire).
  const finalizingRef = useRef(false);
  // Mirrors awaitingId so an in-flight finalize() can tell the turn was torn
  // down (Stop / New chat / thread switch) while its fetch was airborne.
  const awaitingIdRef = useRef<string | null>(null);
  // The session a thread-open RESUMED waiting on (v1.226.0) — finalize treats
  // "no such session" for it as a pruned record (strip the mark quietly),
  // not as an error the user caused by opening a conversation. Compared to
  // the finalize id, so a stale value can never misfile a live turn.
  const resumedSessionRef = useRef<string | null>(null);
  // Bumped by "New chat" so an in-flight /chat reply from the OLD thread can't
  // land in the fresh one.
  const chatGenRef = useRef(0);
  // AUTOSAVE machinery. `saveChainRef` serializes every PUT: a turn's save only
  // starts after the previous one resolved, so the first save's "new" has
  // already been swapped for the real id before the second save reads it —
  // rapid turns can never mint two threads (and there is exactly ONE queueSave
  // call per completed turn, so no turn double-PUTs either). `saveTargetRef`
  // holds the id for the CURRENT conversation as a mutable box: saves queued
  // for an old conversation keep writing to the old box even if the user
  // switches threads before the chain drains.
  const saveChainRef = useRef<Promise<void>>(Promise.resolve());
  // `daemon: true` marks the box as a MESSAGING thread: the server owns its
  // messages, so every queued save against that box is a deliberate no-op.
  const saveTargetRef = useRef<SaveTarget>({ id: null });
  // The persona selected before "+ New persona" — restored if the new-persona
  // editor is closed without saving.
  const prevPersonaRef = useRef("assistant");
  // True once ANY persona selection happened (explicit pick, saved restore, or
  // an opened thread's own persona) — the async server-default seed below must
  // never clobber a choice that landed while its fetch was in flight.
  const personaTouchedRef = useRef(false);
  // Clears the "Saved" flash; held in a ref so it can be cancelled on unmount.
  const personaSavedTimerRef = useRef<number | null>(null);
  const personaBusyRef = useRef(false);
  const personaGenRef = useRef(0);
  useEffect(
    () => () => {
      personaGenRef.current += 1;
      personaBusyRef.current = false;
      if (personaSavedTimerRef.current !== null)
        window.clearTimeout(personaSavedTimerRef.current);
    },
    [],
  );

  const awaiting = awaitingId !== null;
  const busy = awaiting || chatBusy;

  // v1.327.0 (calm chat W2-1): the chat list's status dots. Running and
  // waiting are the daemon's (each GET /chat/threads row); unread is this
  // browser's last-viewed stamps (lib/threadStatus), so a stamp written by
  // noteViewed bumps `viewedTick` to re-read them. The open chat is never
  // unread, and while THIS page is answering in it, it reads running at once
  // (the list it holds was fetched before the turn reached the daemon).
  const [viewedTick, setViewedTick] = useState(0);
  const threadStatusMap = useMemo(() => {
    const map = threadStatuses(listedThreads, readLastViewed(), threadId);
    if (busy && threadId && map[threadId] !== "waiting") map[threadId] = "running";
    return map;
    // eslint-disable-next-line react-hooks/exhaustive-deps -- viewedTick re-reads the stamps
  }, [listedThreads, threadId, busy, viewedTick]);
  /** Stamp a chat as seen now (opened, or left). Never throws. */
  function noteViewed(id: string | null | undefined, updatedAt?: string | null) {
    if (!id) return;
    markViewed(id, updatedAt);
    setViewedTick((n) => n + 1);
  }
  // While a row is running or waiting, re-read the list every few seconds:
  // those flags are live in the daemon and nothing pushes their change. Stops
  // when no row is live, while the window is hidden, and on unmount.
  // v1.329.0 (G3): the other groups' rows count too while they are shown
  // (their folded headings carry the dot); the filtered rail polls its own.
  useThreadListPoll(railOnly ? threads : listedThreads, () => void refreshThreads());
  // v1.328.0: how many chats are archived, for the rail's quiet
  // "Archived (N)" link. Once on mount; archive/unarchive re-read it.
  useEffect(() => {
    void refreshArchived();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, on mount
  }, []);

  // The model catalog for the header picker. v1.250.0 (S-02): through the
  // SHARED hook, so this page renders the catalog the title bar's switcher has
  // usually already loaded instead of re-fetching it on every mount (a raw
  // `get` also bypassed the payload cache entirely, so it could never be
  // seeded). Best-effort as before: no catalog, and the picker stays on
  // "default".
  //
  // v1.148.0 still holds: the ones that AREN'T connected are KEPT. They used to
  // be filtered out entirely, which answered "why isn't my model in the list?"
  // with silence; they now sort last, are badged "offline", and are not
  // selectable — labelled beats hidden, and a dead option the user can't click
  // is not the "silently fails" trap the filter existed to prevent.
  const catalog = useModels();
  useEffect(() => {
    if (catalog.models.length > 0) setModels(catalog.models);
  }, [catalog.models]);

  // Load the persona catalog (best-effort — falls back to "assistant" + Custom).
  // FE-P1-7: seed immediately from apiCache on repeat visits, then revalidate.
  useEffect(() => {
    let cancelled = false;
    const cached = cachedGet<{ personas: PersonaOption[] }>("/chat/personas");
    if (cached?.personas?.length) setPersonas(cached.personas);
    get<{ personas: PersonaOption[] }>("/chat/personas")
      .then((d) => {
        cacheSet("/chat/personas", d);
        if (!cancelled && d.personas?.length) setPersonas(d.personas);
      })
      .catch(() => {
        /* keep the fallback list */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Load the saved-thread list, re-scoped whenever the project selection
  // changes (best-effort — the sidebar just stays empty).
  //
  // v1.311.0 (chat-entry-waterfall): opening Chat used to fetch the list
  // TWICE — unscoped on mount (projectId starts null), then again scoped once
  // /projects confirmed the remembered project — and could paint the unscoped
  // list in between. Until /projects settles, a null projectId now means "the
  // project this visit is opening on" (wantedProjectId), so the FIRST request
  // is already scoped and the confirmation finds that scope asked for and
  // fetches nothing. A layout effect so a cached list (showThreadsFor seeds
  // from lib/apiCache) is in the first frame, not a skeleton frame later.
  useLayoutEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  useLayoutEffect(() => {
    const scope =
      projectId === null && !projectsSettledRef.current ? wantedProjectId() : projectId;
    // v1.315.0: picking (or leaving) a project shows the rail as it opens on
    // a project again: the filter was a look around, not a new selection.
    setRailOnly(false);
    void showThreadsFor(scope);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  /** v1.311.0: remember the open conversation for THIS window, so leaving
   *  Chat and coming back reopens it (the restore lives with the landing
   *  params below). Called where a thread BECOMES the open one — opened,
   *  deep-linked, minted by its first save — and where its project changes;
   *  New chat forgets it. Imperative on purpose: an effect keyed on threadId
   *  ran AFTER a New chat pressed in the same tick and wrote the old id back. */
  function noteOpenThread() {
    const id = saveTargetRef.current.id;
    if (id) rememberOpenThread(id, projectIdRef.current);
  }

  // Next leaps 04-c: the new chat is SETTLED once /settings (its Local only
  // switch, chat_new_local_only) and /projects (a remembered project) have
  // answered or failed. Until then a Continue asked from a client's page
  // waits (the card's `settling`), so it is never sent with a switch or a
  // project about to change.
  const [settingsSettled, setSettingsSettled] = useState(false);
  const [projectsSettled, setProjectsSettled] = useState(false);
  // The Continue a client's page asked this new chat for (its folder, what
  // the page showed, and when it arrived); offered to the card once, then gone.
  const continueAskRef = useRef<{ folder: string; shown: ContinueAsk; at: number } | null>(null);

  // Restore the saved persona choice + workspace (after mount, so SSR markup
  // matches the first client render). When NO persona has ever been saved
  // here, seed the state from the server's default_persona setting instead of
  // the hardcoded "assistant" — the browser used to send that hardcoded value
  // with every turn (persona is sent whenever non-empty), which MASKED any
  // configured server default. Best-effort: on any failure "assistant" stands.
  useEffect(() => {
    let cancelled = false;
    let saved: string | null = null;
    try {
      saved = window.localStorage.getItem(PERSONA_KEY);
      if (saved) {
        setPersona(saved);
        prevPersonaRef.current = saved;
        personaTouchedRef.current = true;
      }
      const wd = window.localStorage.getItem(WORKSPACE_KEY);
      if (wd) setWorkspaceDir(wd);
      if (window.localStorage.getItem(AUTO_TOOLS_KEY) === "0") setAutoTools(false);
    } catch {
      /* ignore */
    }
    const applySettings = (d: {
      settings?: { default_persona?: string; chat_followups?: boolean; chat_new_local_only?: boolean };
    }) => {
      // v1.323.0: follow-up questions only when the user switched them on.
      followupsOnRef.current = d.settings?.chat_followups === true;
      // v1.435.0 (D3): a new chat (nothing saved, nothing sent, the switch
      // untouched) starts Local only when the setting says so.
      newChatsLocalRef.current = d.settings?.chat_new_local_only === true;
      if (
        !cancelled &&
        newChatsLocalRef.current &&
        !saveTargetRef.current.id &&
        messagesRef.current.length === 0 &&
        !localOnlyTouchedRef.current
      )
        setLocalOnlyNow(true);
      if (saved) return;
      const dp = (d.settings?.default_persona || "").trim();
      // Seed only — never over an explicit pick / restored thread persona
      // that landed while this fetch was in flight, and never persisted to
      // localStorage (only the user's own choices are, via choosePersona).
      if (!cancelled && dp && !personaTouchedRef.current) {
        setPersona(dp);
        prevPersonaRef.current = dp;
      }
    };
    // FE-P1-7: seed from apiCache on repeat visits, then revalidate live.
    const cachedSettings = cachedGet<{
      settings: { default_persona?: string; chat_followups?: boolean; chat_new_local_only?: boolean };
    }>("/settings");
    if (cachedSettings) applySettings(cachedSettings);
    get<{ settings: { default_persona?: string; chat_followups?: boolean; chat_new_local_only?: boolean } }>(
      "/settings",
    )
      .then((d) => {
        cacheSet("/settings", d);
        applySettings(d);
        if (!cancelled) setSettingsSettled(true);
      })
      .catch(() => {
        /* keep "assistant"; no follow-ups */
        if (!cancelled) setSettingsSettled(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Restore project selection once the shared `useChatProjects()` list lands:
  // a /chat?project= deep link wins over the last-used choice. If a wanted
  // project isn't in a warm cached list, force one fresh check before falling
  // back to unscoped chats (covers a project created moments ago).
  const doorFolderRef = useRef<string | null>(null);
  const wantedProjectOnMountRef = useRef<string | null | undefined>(undefined);
  const projectsRestoredRef = useRef(false);
  const forcedProjectsRefreshRef = useRef(false);
  const [projectsRefreshNonce, setProjectsRefreshNonce] = useState(0);
  useEffect(() => {
    // 03-a's new-chat door (`?new=1&folder=`, no thread) and `?project=`:
    // read once on mount BEFORE the landing effect below strips the address.
    if (doorFolderRef.current === null) {
      let df = "";
      let wanted: string | null = null;
      try {
        const params = new URLSearchParams(window.location.search);
        if (!(params.get("thread") || "").trim()) df = (params.get("folder") || "").trim().slice(0, 1000);
        wanted = params.get("project") || window.localStorage.getItem(PROJECT_KEY);
      } catch {
        /* ignore */
      }
      doorFolderRef.current = df;
      wantedProjectOnMountRef.current = wanted;
    }
    if (sharedProjects === null || projectsRestoredRef.current) return;
    const list = sharedProjects as ProjectOption[];
    const doorFolder = doorFolderRef.current;
    const wanted = wantedProjectOnMountRef.current ?? null;
    const found = wanted ? list.find((p) => p.id === wanted) : undefined;
    if (wanted && !found && !forcedProjectsRefreshRef.current) {
      forcedProjectsRefreshRef.current = true;
      void refreshChatProjects(0).then(() => setProjectsRefreshNonce((n) => n + 1));
      return;
    }
    projectsRestoredRef.current = true;
    projectsSettledRef.current = true;
    setProjectsSettled(true);
    if (found && doorFolder && !insideFolder(doorFolder, found.root ?? "")) {
      // Next leaps 04-c: the door opens a new chat in THAT folder. A
      // remembered project whose folder does not hold it (or that has no
      // folder) is not restored over it, and is forgotten, as picking a
      // folder outside a project takes the chat out of it.
      try {
        window.localStorage.removeItem(PROJECT_KEY);
      } catch {
        /* ignore */
      }
      syncProjectUrl(null);
      if (projectIdRef.current === null) void showThreadsFor(null);
    } else if (found) {
      // v1.311.0: a conversation restored before /projects answered may
      // already have scoped the page to this project — confirm it without
      // arming the project's defaults over that thread's own setup.
      applyProject(found, { armDefaults: projectIdRef.current !== found.id });
      if (doorFolder) {
        // The door's folder is inside this project: the chat stays in the
        // project, working in the door's folder (as picking it would).
        setWorkspaceDir(doorFolder);
        // 04-c: a new chat in a project mounts no card, so a Continue
        // asked from a client's page cannot be sent here: said in words.
        if (continueAskRef.current) {
          continueAskRef.current = null;
          setNotice(PICK_UP_IN_PROJECT);
        }
      }
    } else if (projectIdRef.current === null) {
      // The remembered project is gone (or none was wanted): the rail was
      // possibly asked for its list — fall back to every conversation.
      void showThreadsFor(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sharedProjects, projectsRefreshNonce]);

  // Global-search landing params (v1.111.0), all one-shot and all PREFILL/OPEN
  // only — never auto-send. The consent rule is that side effects wait for the
  // user's Enter, and a search box that fires agent work on its own breaks it.
  // Same window.location pattern as ?project= above (static route — no
  // useSearchParams).
  //   ?ask=<text>    the "Ask Iron Jarvis: …" fallback row — prefill the composer
  //   ?skill=<name>  a skill picked in search — arm it (chip shows; nothing runs)
  //   ?thread=<id>   a saved conversation picked in search — open it
  //   ?persona=<n>   (v1.223.0) select a persona for THIS conversation — the
  //                  Help page's "Ask the Guide" lands here with persona=guide.
  //                  Local to the conversation on purpose: it must not become
  //                  the saved default just because someone asked the Guide.
  useEffect(() => {
    try {
      const params = new URLSearchParams(window.location.search);
      const ask = (params.get("ask") || "").trim();
      const skill = (params.get("skill") || "").trim();
      const thread = (params.get("thread") || "").trim();
      // 48-c: a search result's link names the message too (its position).
      const landing = landAt(params.get("at"));
      const wantPersona = (params.get("persona") || "").trim();
      // Redesign S7: the sidebar's "New chat" from another page lands here —
      // a fresh conversation, so the last one is not reopened.
      const fresh = params.get("new") === "1";
      // Redesign S9: "Switch model" from another page lands here, menu open.
      const openModels = params.get("model") === "1";
      // v1.325.0: "Ask Jarvis about this page" — the palette stashed the page
      // it was opened on; it becomes a chip on the next message (one-shot).
      const about = params.get("about") === "page";
      // v1.500.0: the sidebar's "Archived chats" (on every page but Chat)
      // lands here with the list showing the Archived view.
      const archived = params.get("archived") === "1";
      // Next leaps 03-a: a suggestion's Yes ("Pick it up?") lands here as
      // `?new=1&folder=<path>`: a fresh chat in that folder, set through the
      // folder chip's own pick (its check and its file tools). It NEVER sends:
      // the folder's card and Continue wait for the owner's own press.
      const folderParam = (params.get("folder") || "").trim().slice(0, 1000);
      // Next leaps 43-d: "Use this model" on a model try's card shown on
      // another page lands here as `?thread=<id>&use_model=<provider::model>`:
      // that chat opens, then the model menu's own pick makes it its model.
      const useModel = (params.get(USE_MODEL_PARAM) || "").trim().slice(0, 300);
      if (archived) {
        setArchivedView(true);
        void refreshArchived();
      }
      if (about) {
        const ctx = takePageContext();
        if (ctx) setPageCtx(ctx);
        inputRef.current?.focus();
      }
      if (openModels) setModelMenuOpen(true);
      if (wantPersona) selectPersonaLocal(wantPersona);
      if (ask) {
        composer.setText(ask);
        inputRef.current?.focus();
      }
      if (folderParam && !thread) {
        pickChatFolder(folderParam);
        // Next leaps 04-c: Continue pressed for this folder on a client's
        // page, moments ago in this window (never from the address): the
        // card presses its own Continue once it is read (continueOnRead).
        const shown = takeContinueAsk(folderParam);
        continueAskRef.current = shown ? { folder: folderParam, shown, at: Date.now() } : null;
      }
      // v1.506.0 (north-star 6.5, D11): the desktop's hotkey quick window
      // lands here as `?new=1&quick=1`. Its words wait in the desktop's main
      // process, never in the URL; taken once and sent through the latest
      // `send` (sendRef), exactly as the composer's Enter sends them — the
      // Enter the user pressed in the quick window. lib/chatAsk says why.
      const quick = params.get(QUICK_ASK_PARAM) === "1";
      if (quick) {
        // 36-b: with the files the box added ("What I copied", "My screen",
        // "Add a file"), sent as this turn's attachments (sendQuickTurn).
        void takeQuickAskTurn(params.toString()).then((turn) => sendQuickTurnRef.current(turn));
      }
      // Next leaps 37-b: the talk key opened this answer window LISTENING.
      // Only the desktop's own answer window listens from its address; a
      // `?listen=1` anywhere else never opens the microphone.
      const listenParam = params.get(QUICK_LISTEN_PARAM) !== null;
      if (wantsListen(window.location.search, isAnswerWindow())) quickListen.start();
      if (skill) {
        // Arm, don't validate: an unknown name just yields a chip the user can
        // clear, which beats silently dropping their pick. markSetupChanged so
        // the armed skill persists with the thread like a "/"-picked one.
        setActiveSkill(skill);
        markSetupChanged();
        inputRef.current?.focus();
      }
      if (thread) {
        // 36-a review: a file pressed in Quick Ask's window came with this
        // chat (lib/quickAnswer.takeMainWindowFile): open it once the chat is.
        void openThread(thread, landing === null ? {} : { at: landing }).then(() => {
          const file = takeMainWindowFile(thread);
          if (file) openPlaceRef.current(file);
          if (useModel.includes("::")) pickModelRef.current(useModel);
        });
      } else if (!ask && !skill && !wantPersona && !fresh && !about && !quick && !folderParam) {
        // v1.311.0: no landing params — reopen the conversation this window
        // had open (a ?thread= link wins and becomes the remembered one; an
        // ask/skill/persona landing is the start of something new). Only
        // inside the scope this visit opens on.
        const open = readOpenThread();
        if (open && open.project === wantedProjectId()) void openThread(open.id, { restore: true });
      }
      if (ask || skill || thread || wantPersona || fresh || openModels || about || archived || quick || folderParam || listenParam || useModel) {
        // Strip the params so a refresh doesn't resurrect stale state over
        // whatever the user has done since (37-b: a reload never listens).
        const url = new URL(window.location.href);
        url.searchParams.delete("ask");
        url.searchParams.delete("skill");
        url.searchParams.delete("thread");
        url.searchParams.delete("at");
        url.searchParams.delete("persona");
        url.searchParams.delete("new");
        url.searchParams.delete("model");
        url.searchParams.delete("about");
        url.searchParams.delete("archived");
        url.searchParams.delete("folder");
        url.searchParams.delete(QUICK_ASK_PARAM);
        url.searchParams.delete(QUICK_LISTEN_PARAM);
        url.searchParams.delete(USE_MODEL_PARAM);
        window.history.replaceState(null, "", url.toString());
      }
    } catch {
      /* a malformed URL must never break the page */
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // v1.477.1 (a USER BUG): a `/chat?thread=<id>` link pressed while this page
  // is ALREADY open (the bell, Ctrl K's chat rows) only changed the address —
  // the effect above reads it once, at mount. Follow the bell's announcement,
  // a back/forward step and the browser's own "address changed" signal, then
  // strip the param as the mount read does (lib/chatThreadLink).
  const openThreadRef = useRef(openThread);
  openThreadRef.current = openThread;
  useEffect(() => {
    // One press can arrive twice (the bell's announcement, then the address
    // change of the same link): the second is the same chat, moments later.
    // 48-c: a search result's link names the message as well (`at`): two
    // results in one chat are two different presses.
    let last = { id: "", at: 0 };
    const open = (id: string, landing: number | null = null) => {
      if (!id) return;
      const now = Date.now();
      const key = `${id}|${landing ?? ""}`;
      if (last.id === key && now - last.at < 3000) return;
      last = { id: key, at: now };
      void openThreadRef.current(id, landing === null ? {} : { at: landing });
    };
    const fromAddress = () => {
      try {
        const url = new URL(window.location.href);
        const thread = (url.searchParams.get("thread") || "").trim();
        if (!thread) return;
        const landing = landAt(url.searchParams.get("at"));
        url.searchParams.delete("thread");
        url.searchParams.delete("at");
        window.history.replaceState(window.history.state, "", url.toString());
        open(thread, landing);
      } catch {
        /* a malformed URL must never break the page */
      }
    };
    const fromEvent = (e: Event) => open(threadOfEvent(e), atOfEvent(e));
    window.addEventListener(CHAT_THREAD_EVENT, fromEvent);
    window.addEventListener("popstate", fromAddress);
    const nav = (window as unknown as { navigation?: EventTarget }).navigation;
    nav?.addEventListener?.("currententrychange", fromAddress);
    return () => {
      window.removeEventListener(CHAT_THREAD_EVENT, fromEvent);
      window.removeEventListener("popstate", fromAddress);
      nav?.removeEventListener?.("currententrychange", fromAddress);
    };
  }, []);

  // Next leaps 43-d: "Use this model" on a model try's card under a reply:
  // the tried model becomes that chat's model through the model menu's own
  // pick (the page owns the chat's setup and saves it). Another chat than
  // the one open is opened first. The pick is marked as taken, so the card
  // says "Picked for this chat" only when this page made it.
  useEffect(() => {
    const onPick = (e: Event) => {
      const want = takeModelPick(e);
      if (!want) return;
      if (saveTargetRef.current.id === want.thread) pickModelRef.current(want.choice);
      else void openThreadRef.current(want.thread).then(() => pickModelRef.current(want.choice));
    };
    window.addEventListener(USE_MODEL_EVENT, onPick);
    return () => window.removeEventListener(USE_MODEL_EVENT, onPick);
  }, []);

  function resetPersonaOp() {
    personaGenRef.current += 1;
    personaBusyRef.current = false;
    setPersonaSaving(false);
  }

  function choosePersona(value: string, opts?: { keepOp?: boolean }) {
    if (!opts?.keepOp) resetPersonaOp();
    setPersona(value);
    prevPersonaRef.current = value;
    personaTouchedRef.current = true;
    try {
      window.localStorage.setItem(PERSONA_KEY, value);
    } catch {
      /* ignore */
    }
    // v1.433.0: the stored default is this device's "Chat persona" row too,
    // so chat's settings tools report the persona the screen starts with.
    if (value.trim()) void writeDeviceSetting(DEVICE_PERSONA_KEY, value);
  }

  /** Select a persona for THIS conversation without touching the stored
   *  default. Threads round-trip their persona verbatim — including free-text
   *  unsaved-draft prompts — so applying a loaded thread's persona through
   *  choosePersona would silently hijack the global default. Only an explicit
   *  pick or a saved persona goes through choosePersona. */
  function selectPersonaLocal(value: string) {
    resetPersonaOp();
    setPersona(value);
    prevPersonaRef.current = value;
    personaTouchedRef.current = true;
  }

  // v1.433.0 (D1): this device's "Chat persona" and "Auto tools in chat"
  // rows changed (from chat's settings tools, the Settings rows or another
  // window). lib/deviceSettings has already saved them where this page reads
  // them; here they reach the open page. A listener hears a REAL change only,
  // so no event re-renders the page by itself. The persona is the DEFAULT
  // for new chats: a new, empty chat starts with it now, and an open
  // conversation keeps the persona it has (the next new chat reads it).
  useEffect(() => {
    const offPersona = onDeviceSetting(DEVICE_PERSONA_KEY, (value) => {
      if (messagesRef.current.length === 0 && !saveTargetRef.current.id) selectPersonaLocal(value);
    });
    const offAutoTools = onDeviceSetting(DEVICE_AUTO_TOOLS_KEY, (on) => setAutoTools(on));
    return () => {
      offPersona();
      offAutoTools();
    };
  }, []);

  // ------------------------------------------------------------------ personas

  /** Refetch the persona catalog (after any save/revert/delete). */
  async function refetchPersonas(): Promise<PersonaOption[]> {
    try {
      const d = await get<{ personas: PersonaOption[] }>("/chat/personas");
      const list = d.personas?.length ? d.personas : DEFAULT_PERSONAS;
      if (mountedRef.current) setPersonas(list);
      return list;
    } catch {
      return personas;
    }
  }

  /** Human label for a persona name (title, else capitalized/clipped name). */
  function personaTitle(name: string): string {
    const p = personas.find((x) => x.name === name);
    if (p) return p.title || capitalize(p.name);
    // A free-text persona (round-tripped from a saved thread) — clip it.
    return name.length > 32 ? `${name.slice(0, 32)}…` : capitalize(name);
  }

  /**
   * The `persona` value to send this turn. Normally the selected NAME (the
   * server resolves its prompt). But if the editor has UNSAVED prompt edits,
   * send the live edited prompt as free text so the tweak still applies —
   * saving is still preferred.
   */
  function personaForSend(): string {
    if (personaEditorOpen) {
      const p = draftPrompt.trim();
      if (isNewPersona) {
        if (p) return p; // an unsaved new persona is pure free text
      } else {
        const saved = (personas.find((x) => x.name === persona)?.prompt ?? "").trim();
        if (p && p !== saved) return p; // unsaved edits to a known persona
      }
    }
    if (persona === NEW_PERSONA) return ""; // "+ New persona", nothing typed yet
    return persona;
  }

  /** Open the editor prefilled from the CURRENTLY selected persona. */
  function openPersonaEditor() {
    resetPersonaOp();
    const p = personas.find((x) => x.name === persona);
    setIsNewPersona(false);
    setDraftTitle(p?.title ?? capitalize(persona));
    setDraftDescription(p?.description ?? "");
    setDraftPrompt(p?.prompt ?? "");
    setPersonaError(null);
    setPersonaSaved(false);
    setPersonaEditorOpen(true);
  }

  /** "+ New persona" — remember the current choice, open a blank editor. */
  function startNewPersona() {
    resetPersonaOp();
    prevPersonaRef.current = persona === NEW_PERSONA ? prevPersonaRef.current : persona;
    setIsNewPersona(true);
    setDraftTitle("");
    setDraftDescription("");
    setDraftPrompt("");
    setPersonaError(null);
    setPersonaSaved(false);
    setPersonaEditorOpen(true);
    setPersona(NEW_PERSONA); // not persisted — becomes real only on save
  }

  /** Collapse the editor WITHOUT saving (reverting a throwaway new-persona pick). */
  function closePersonaEditor() {
    resetPersonaOp();
    setPersonaEditorOpen(false);
    setPersonaError(null);
    setPersonaSaved(false);
    if (persona === NEW_PERSONA) {
      // Local restore only: the previous value may be a thread's free-text
      // persona, which must not be (re)written as the stored default.
      selectPersonaLocal(prevPersonaRef.current || personas[0]?.name || "assistant");
    }
    setIsNewPersona(false);
  }

  function flashSaved() {
    setPersonaSaved(true);
    if (personaSavedTimerRef.current !== null)
      window.clearTimeout(personaSavedTimerRef.current);
    personaSavedTimerRef.current = window.setTimeout(
      () => setPersonaSaved(false),
      2200,
    );
  }

  /** Save the draft: PUT an existing/built-in name (override), POST a new one. */
  async function savePersona() {
    if (personaBusyRef.current || personaSaving) return;
    const title = draftTitle.trim();
    const prompt = draftPrompt.trim();
    const description = draftDescription.trim();
    if (!prompt) {
      setPersonaError("A prompt is required.");
      return;
    }
    const targetPersona = persona;
    const creating = isNewPersona;
    const mine = ++personaGenRef.current;
    personaBusyRef.current = true;
    setPersonaSaving(true);
    setPersonaError(null);
    try {
      const body: PersonaSaveBody = { title, prompt, ...(description ? { description } : {}) };
      const res = creating
        ? await post<PersonaSaveResult>("/chat/personas", body)
        : await put<PersonaSaveResult>(
            `/chat/personas/${encodeURIComponent(targetPersona)}`,
            body,
          );
      if (!mountedRef.current || personaGenRef.current !== mine) return;
      const savedName = res.persona?.name ?? targetPersona;
      await refetchPersonas();
      if (!mountedRef.current || personaGenRef.current !== mine) return;
      choosePersona(savedName, { keepOp: true }); // keep the saved persona selected
      setIsNewPersona(false); // it's a real persona now — later saves PUT
      flashSaved();
    } catch (e) {
      if (!mountedRef.current || personaGenRef.current !== mine) return;
      if (e instanceof ApiError && e.status === 0) setOffline(true);
      setPersonaError(e instanceof ApiError ? e.message : String(e));
    } finally {
      if (personaGenRef.current === mine) {
        personaBusyRef.current = false;
        if (mountedRef.current) setPersonaSaving(false);
      }
    }
  }

  /** Revert a built-in override / delete a custom persona, then refetch. */
  async function deletePersona() {
    if (personaBusyRef.current || personaSaving) return;
    const targetPersona = persona;
    const mine = ++personaGenRef.current;
    personaBusyRef.current = true;
    setPersonaSaving(true);
    setPersonaError(null);
    try {
      await del<PersonaDeleteResult>(`/chat/personas/${encodeURIComponent(targetPersona)}`);
      if (!mountedRef.current || personaGenRef.current !== mine) return;
      const list = await refetchPersonas();
      if (!mountedRef.current || personaGenRef.current !== mine) return;
      // Built-in revert keeps the name (now the pristine default); a deleted
      // custom persona is gone — fall back to the first available persona.
      if (!list.some((p) => p.name === targetPersona)) {
        choosePersona(list[0]?.name ?? "assistant", { keepOp: true });
      }
      setPersonaEditorOpen(false); // reopen with Modify to see the reverted default
      setIsNewPersona(false);
    } catch (e) {
      if (!mountedRef.current || personaGenRef.current !== mine) return;
      if (e instanceof ApiError && e.status === 0) setOffline(true);
      setPersonaError(e instanceof ApiError ? e.message : String(e));
    } finally {
      if (personaGenRef.current === mine) {
        personaBusyRef.current = false;
        if (mountedRef.current) setPersonaSaving(false);
      }
    }
  }

  // ----------------------------------------------------------------- workspace

  /** Pick the workspace folder (from the tree) — persists + returns to Files. */
  function chooseWorkspace(path: string) {
    setWorkspaceDir(path);
    markSetupChanged();
    try {
      window.localStorage.setItem(WORKSPACE_KEY, path);
    } catch {
      /* ignore */
    }
  }

  /**
   * THE CHAT'S FOLDER, PICKED (v1.443.0). The user: "what if i dont want it to
   * be a specific project - rather just work in a specific folder and that
   * selection process should be exactly as the folder is selected in build >
   * code." Every way in (the new chat's folder chip, the toolbar chip, "+
   * Choose a working folder", the drawer's Change) opens Build › Code's own
   * picker (`chatFolderPicker` below) and lands here:
   *
   * - a folder OUTSIDE the active project takes the chat out of it (a folder
   *   inside it, the v1.329.0 case, keeps the project);
   * - the file essentials are armed over an empty tool set, as a project and a
   *   conversation's own folder (placeInWorkfolder) do;
   * - a conversation's own folder made for an earlier attachment is let go,
   *   so later attachments go to the picked folder;
   * - the daemon is asked whether the chat can work there, and a refusal is
   *   said under the chip. The pick stands either way.
   */
  // Next leaps 04-c: the card's side of the Continue a client's page asked
  // for (`continueAskRef`): what the page showed, once, while it is fresh.
  function continueAskedFor(folder: string): ContinueAsk | null {
    const asked = continueAskRef.current;
    if (!asked || folderNoteKey(asked.folder) !== folderNoteKey(folder)) return null;
    continueAskRef.current = null;
    return Date.now() - asked.at <= CONTINUE_ASK_MS ? asked.shown : null;
  }
  function pickChatFolder(path: string) {
    const p = path.trim();
    if (!p) return;
    const proj = projectIdRef.current ? projects.find((x) => x.id === projectIdRef.current) : undefined;
    // Read before clearProject releases what it auto-armed.
    const armed = selectedToolsRef.current;
    const onlyAuto = autoArmedRef.current && armed.every((t) => PROJECT_FILE_TOOLS.includes(t));
    if (proj && pickLeavesProject(p, proj.root ?? "")) clearProject({ keepFolder: true });
    convFolderRef.current = null;
    setWorkfolder(null);
    setWorkfolderNote("");
    if (armed.length === 0 || onlyAuto) {
      setSelectedTools(PROJECT_FILE_TOOLS);
      autoArmedRef.current = true;
    }
    chooseWorkspace(p);
    const seq = ++folderCheckSeqRef.current;
    setFolderProblem(null);
    void checkChatFolder(p, post).then((problem) => {
      if (seq === folderCheckSeqRef.current) setFolderProblem(problem ? { path: p, problem } : null);
    });
  }

  /** Back to "No folder" for this chat (v1.443.0): the folder goes, the file
   *  tools it armed go with it, and the sticky default is forgotten, so the
   *  next new chat starts with no folder too. */
  function clearChatFolder() {
    folderCheckSeqRef.current++;
    setFolderProblem(null);
    convFolderRef.current = null;
    setWorkfolder(null);
    setWorkfolderNote("");
    if (autoArmedRef.current) {
      autoArmedRef.current = false;
      setSelectedTools((prev) => (prev.every((t) => PROJECT_FILE_TOOLS.includes(t)) ? [] : prev));
    }
    setWorkspaceDir(null);
    markSetupChanged();
    try {
      window.localStorage.removeItem(WORKSPACE_KEY);
    } catch {
      /* ignore */
    }
  }

  /** v1.326.0: the project panel is a DRAWER opened on demand. A press
   *  ("user") opens it with focus, and the drawer gives focus back on close.
   *  The app opening it ("app": a reply or a batch made a file, so its
   *  preview shows) never takes the caret from the composer, and does
   *  nothing on a phone, where the drawer would cover the reply it is
   *  about: the file's chip in that reply is one tap away. `returnTo` is
   *  where focus goes back on close if the opener is gone by then. */
  function showProjectPanel(by: "user" | "app", returnTo: HTMLElement | null = null) {
    if (workspaceOpen) return;
    if (by === "app" && isPhoneWidth()) return;
    drawerReturnRef.current = returnTo;
    setDrawerTakeFocus(by === "user");
    setWorkspaceOpen(true);
  }

  /** The drawer's return target, read when it closes. */
  function drawerReturnTarget(): HTMLElement | null {
    const named = drawerReturnRef.current;
    if (named && named.isConnected) return named;
    return projectButtonRef.current;
  }

  function hideProjectPanel() {
    setWorkspaceOpen(false);
  }

  // ------------------------------------------------------------------ project

  /** Keep ?project= in the URL in sync so the scoped view stays linkable
   *  (plain history API — /chat is a static route; no useSearchParams). */
  function syncProjectUrl(id: string | null) {
    try {
      const url = new URL(window.location.href);
      if (id) url.searchParams.set("project", id);
      else url.searchParams.delete("project");
      window.history.replaceState(null, "", url.toString());
    } catch {
      /* ignore */
    }
  }

  /** Point the chat at *p*: scope threads, tag turns, and (with `armDefaults`)
   *  aim the workspace at the project folder, arm the file essentials over an
   *  empty tool set, and adopt the project's default model when none is
   *  chosen. `armDefaults` stays off when a thread restore drives the switch —
   *  the thread's own saved setup wins. */
  function applyProject(p: ProjectOption, opts: { armDefaults: boolean }) {
    projectsSettledRef.current = true;
    setProjectId(p.id);
    projectIdRef.current = p.id;
    noteOpenThread(); // the remembered conversation's scope follows
    try {
      window.localStorage.setItem(PROJECT_KEY, p.id);
    } catch {
      /* ignore */
    }
    syncProjectUrl(p.id);
    if (opts.armDefaults) {
      const folderLive = Boolean(p.root) && p.root_exists !== false;
      if (folderLive) setWorkspaceDir(p.root as string);
      if (folderLive && selectedTools.length === 0) {
        setSelectedTools(PROJECT_FILE_TOOLS);
        autoArmedRef.current = true;
      }
      if (choice === "" && p.default_provider && p.default_model) {
        setChoice(`${p.default_provider}::${p.default_model}`);
        setChatAccountNow(null); // v1.424.0: an account rides only its own pick
      }
    }
  }

  /** Back to plain chat: unscope the list, stop tagging, release anything the
   *  panel auto-armed, and return the workspace to the user's own default.
   *  `keepFolder` leaves the working folder alone: the open chat was taken
   *  out of its project, and its own saved folder must ride the next save. */
  function clearProject({ keepFolder = false }: { keepFolder?: boolean } = {}) {
    setProjectView("chat"); // a plain chat has no project surfaces
    projectsSettledRef.current = true;
    setProjectId(null);
    projectIdRef.current = null;
    noteOpenThread(); // the remembered conversation's scope follows
    // Already null (cleared before /projects confirmed a remembered project):
    // no state change re-runs the list effect, so unscope the rail here.
    // showThreadsFor skips the request when the rail is already unscoped.
    void showThreadsFor(null);
    try {
      window.localStorage.removeItem(PROJECT_KEY);
    } catch {
      /* ignore */
    }
    syncProjectUrl(null);
    if (autoArmedRef.current) {
      autoArmedRef.current = false;
      setSelectedTools((prev) =>
        prev.every((t) => PROJECT_FILE_TOOLS.includes(t)) ? [] : prev,
      );
    }
    if (keepFolder) return;
    try {
      setWorkspaceDir(window.localStorage.getItem(WORKSPACE_KEY) || null);
    } catch {
      setWorkspaceDir(null);
    }
  }

  /** Promote the ad-hoc workspace folder into a real project (named after the
   *  folder) and select it — the one-click "this folder IS my project" path. */
  async function promoteFolderToProject() {
    const dir = workspaceDir;
    if (!dir || projectIdRef.current || promoting) return;
    setPromoting(true);
    try {
      const name = dir.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || dir;
      const p = await post<ProjectOption>("/projects", { name, root: dir });
      setLocalAddedProjects((prev) => [p, ...prev]);
      void refreshChatProjects(0);
      applyProject(p, { armDefaults: true });
      markSetupChanged();
    } catch (e) {
      if (e instanceof ApiError && e.status === 0) setOffline(true);
      else setNotice(e instanceof ApiError ? e.message : String(e));
    } finally {
      setPromoting(false);
    }
  }

  /** The rail select's onChange — an explicit pick also persists to the open
   *  thread's setup (arming/workspace changes count as setup edits). */
  function chooseProject(id: string) {
    if (id) {
      const p = projects.find((x) => x.id === id);
      if (!p) return;
      applyProject(p, { armDefaults: true });
    } else {
      clearProject();
    }
    markSetupChanged();
  }

  // ------------------------------------------------------------------ threads

  /** Silent sidebar refresh — autosaves and deletes call this; failures are
   *  moot. Scoped to the selected project (read via ref: refreshes fire from
   *  the autosave chain, where closures go stale). */
  async function refreshThreads() {
    // The scope the rail is SHOWING (v1.311.0) — before /projects confirms a
    // remembered project that is the remembered one, not the still-null
    // projectId, so a refresh never swaps in another scope's list.
    // v1.329.0: a project's rail re-reads its other groups as well.
    const scope =
      listScopeRef.current === undefined ? projectIdRef.current : listScopeRef.current;
    await showThreadsFor(scope, true);
  }

  /** Point the sidebar at `scope`'s conversations (v1.311.0). A scope already
   *  asked for is not asked again unless `force` (a refresh); a NEW scope
   *  paints its cached list at once (the last answer this window saw for that
   *  exact path) and revalidates behind it. Quiet on failure, like before —
   *  the list just goes stale until the next refresh. */
  async function showThreadsFor(scope: string | null, force = false): Promise<void> {
    if (!force && listScopeRef.current === scope) return;
    const path = threadsPath(scope);
    if (listScopeRef.current !== scope) {
      // v1.446.0: another scope's older pages are not this one's.
      olderPagesRef.current = noOlderPages();
      setOlderUi({ may: false, busy: false, failed: false });
      setThreadsFailed(null); // another scope's failure is not this one's
      const cached = cachedGet<{ threads?: ThreadSummary[] }>(path);
      if (cached) {
        const first = cached.threads ?? [];
        olderPagesRef.current = noOlderPages(first.length);
        setOlderUi({ may: mayShowOlder(olderPagesRef.current), busy: false, failed: false });
        setThreads(first);
        setThreadsLoading(false);
      }
    }
    listScopeRef.current = scope;
    setRailScope(scope);
    // The rail's OWN list is asked for first; a project's rail then reads the
    // other chats (its folded groups), never painted as this project's list.
    const own = get<{ threads: ThreadSummary[] }>(path);
    if (scope) void showOtherThreads(scope, force);
    else setOtherThreads([]);
    try {
      const d = await own;
      cacheSet(path, d);
      if (mountedRef.current && listScopeRef.current === scope) {
        // v1.446.0: page 1 only; the older pages already read are kept.
        const fresh = d.threads ?? [];
        setThreads((shown) => {
          const merged = withFreshFirstPage(fresh, shown, olderPagesRef.current);
          olderPagesRef.current = merged.pages;
          return merged.threads;
        });
        setOlderUi((u) => ({ ...u, may: mayShowOlder(olderPagesRef.current) }));
        setThreadsFailed(null);
      }
    } catch (e) {
      // v1.449.0 (Wave B, item 16): the sidebar keeps what it shows — and
      // when it shows nothing, it says the read failed (the rail reads
      // `threadsFailed` only beside an empty list), never the empty words.
      if (mountedRef.current && listScopeRef.current === scope) setThreadsFailed(failureOf(e));
    } finally {
      if (mountedRef.current && listScopeRef.current === scope) setThreadsLoading(false);
    }
  }

  /** v1.329.0 (calm chat W5 G3): the chats outside the rail's project, for
   *  its other (folded) groups and their dots. The unscoped list, painted from
   *  the cache when the rail moves to a project, and dropped if the rail has
   *  left that project before the answer lands. Quiet on failure. */
  async function showOtherThreads(scope: string, force: boolean): Promise<void> {
    const path = threadsPath(null);
    if (!force) {
      const cached = cachedGet<{ threads?: ThreadSummary[] }>(path);
      if (cached) setOtherThreads(cached.threads ?? []);
    }
    try {
      const d = await get<{ threads: ThreadSummary[] }>(path);
      cacheSet(path, d);
      if (mountedRef.current && listScopeRef.current === scope) setOtherThreads(d.threads ?? []);
    } catch {
      /* quiet — the folded groups keep what they show */
    }
  }

  /** Re-pull the OPEN messaging thread after a daemon-side append
   *  (chat.thread_updated). Replace-only: the server owns comm threads, so its
   *  array is truth — never merged, never PUT back. Scroll behaves sanely for
   *  free: the messages effect follows only while the reader is pinned near
   *  the bottom, and an un-pinned reader keeps their place because content
   *  only grows below the fold. */
  async function refetchCommThread() {
    const id = saveTargetRef.current.id;
    if (!id) return;
    const gen = chatGenRef.current;
    try {
      const t = await get<ThreadDetail>(`/chat/threads/${encodeURIComponent(id)}`);
      // The user may have switched conversations while the fetch was airborne.
      if (chatGenRef.current !== gen || saveTargetRef.current.id !== id) return;
      setMessages(t.messages ?? []);
      takeOlderTotal(id, t.older); // 48-a: where its live list now starts
      // The server's array is the truth for this thread; a Retry offered
      // against an older copy of it (CL5) is retired along with that copy.
      setFailedTurn(null);
      if (t.owner === "daemon") {
        setCommMeta({
          channel: t.comm_channel ?? "",
          display: t.comm_display ?? "",
        });
        saveTargetRef.current.daemon = true;
      }
    } catch {
      /* quiet — the next thread_updated event retries */
    }
  }

  // LIVE COMM UPDATES (v1.136.0): the daemon appends to messaging threads
  // server-side (phone messages + its own replies) and announces every write
  // as a chat.thread_updated event on the /events socket. New frames refetch
  // the open thread when it's the one that changed, and opportunistically
  // refresh the sidebar list either way. The seen-boundary is an event id so
  // a re-render never re-processes old frames into refetch loops.
  const commEventSeenRef = useRef<string | null>(null);
  useEffect(() => {
    const newest = events[0];
    if (!newest) return;
    const boundary = commEventSeenRef.current;
    commEventSeenRef.current = newest.id;
    let listStale = false;
    let openStale = false;
    for (const e of events) {
      if (e.id === boundary) break; // frames already processed
      if (e.type !== "chat.thread_updated") continue;
      listStale = true;
      const tid = (e.payload as { thread_id?: unknown } | null)?.thread_id;
      if (typeof tid === "string" && tid === saveTargetRef.current.id)
        openStale = true;
    }
    if (listStale) void refreshThreads();
    if (openStale) {
      if (saveTargetRef.current.daemon) void refetchCommThread();
      // v1.345.0: a USER-owned chat is announced too now — the daemon
      // appends an @-round's reply, a remote's later report and an agent
      // session's final line to the chat they were asked in. This page's
      // own PUT announces nothing, so every such frame is ANOTHER writer:
      // re-read and adopt (the stamp decides; never overwrite). Not while
      // this page's own @-round is airborne — its POST re-reads itself.
      else if (panelLiveRef.current !== convGenRef.current) void rereadOpenThread();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [events]);

  /** v1.345.0: re-read the OPEN user-owned chat after the daemon appended
   *  to it, and ADOPT the server's array when its stamp is one this window
   *  does not hold. While an agent session this page waits on turns out to
   *  have landed (its line is in the array), finalize is asked to settle the
   *  wait through its own re-read — the live bubble must not sit under a
   *  reply that already arrived. Best-effort: a failed read changes nothing;
   *  the next frame (or the poll) tries again. */
  async function rereadOpenThread() {
    const target = saveTargetRef.current;
    const id = target.id;
    if (!id || target.daemon) return;
    const gen = chatGenRef.current;
    let t: ThreadDetail;
    try {
      t = await get<ThreadDetail>(`/chat/threads/${encodeURIComponent(id)}`);
    } catch {
      return;
    }
    if (chatGenRef.current !== gen || saveTargetRef.current !== target) return;
    if (!t || !Array.isArray(t.messages)) return; // not a thread this window can adopt
    // Third plan CS5: the daemon wrote home the reply THIS page is still
    // following (a grace ran out, or the page lost contact for a while).
    // Showing it would put the same reply on screen twice, beside the one
    // being written; this page's own save replaces it (the 409 merge matches
    // by turn), so it is left for that save.
    const following = turnIdRef.current;
    if (following && hasReplyFor(t.messages, following)) return;
    const waited = awaitingIdRef.current;
    if (waited && daemonLineFor(t.messages, waited)) {
      void finalize(waited);
      return;
    }
    adoptThread(t, target);
  }

  /** v1.345.0: lay the server's copy of the open chat over this window's —
   *  the two-window merge rule, adopt and never overwrite. The save box
   *  takes the server's stamp and length; the array this window held is
   *  recorded as the REBASE base, so a save still being built by an in-flight
   *  turn (its closure holds the old array by reference) is rewritten onto
   *  the server's array by `rebased()` instead of clobbering what the daemon
   *  appended. `messages` (when given) is the array to show in place of the
   *  server's raw one — the daemon's agent lines read as the page's own.
   *  Returns false when this window already holds that version. */
  function adoptThread(
    t: ThreadDetail,
    target: SaveTarget,
    opts: { force?: boolean; messages?: ChatMessage[] } = {},
  ): boolean {
    const stamp = t.updated_at ?? undefined;
    if (!opts.force && !threadIsNewer(stamp, target.updatedAt)) return false;
    const server = opts.messages ?? adoptDaemonLines(t.messages ?? []);
    const local = messagesRef.current;
    target.updatedAt = stamp;
    target.syncedLen = server.length;
    target.rebase = local.length ? { local, server } : undefined;
    const path = `/chat/threads/${encodeURIComponent(t.id)}`;
    const had = cachedGet<ThreadDetail>(path);
    cacheSet(path, { ...(had ?? { title: "" }), ...t, messages: server } satisfies ThreadDetail);
    messagesRef.current = server;
    setMessages(server);
    // 48-a: the live list now starts where the daemon's count says; rows
    // that left it meanwhile are fetched into the earlier messages.
    takeOlderTotal(t.id, t.older);
    // The server's array is the truth for this chat; a Retry offered against
    // an older copy of it (CL5) is retired along with that copy.
    setFailedTurn(null);
    setAddressee(addresseeOf(server)); // still talking to whoever answered last
    return true;
  }

  /** 48-a: the older state, in the ref at once and on screen next render. */
  function setOlder(next: OlderState<ChatMessage>) {
    olderRef.current = next;
    setOlderState(next);
  }

  /** 48-a: start over, for chat `threadId` whose live messages start at
   *  `total` (nothing held), or for no chat (""). A read still on its way
   *  is dropped. */
  function resetOlder(threadId = "", total: unknown = 0) {
    olderGenRef.current += 1;
    olderFillingRef.current = false;
    olderPlaceRef.current = null;
    setOlder(olderStart<ChatMessage>(threadId, total));
    // 48-c: a landing belongs to the rows it was made in.
    landScrollRef.current = null;
    setLanded(null);
  }

  /** 48-a: the page just took a live list from the daemon whose `older`
   *  count is `total` (an adopt, a 409 merge, a messaging chat's re-read).
   *  When the count grew, the messages that left the live list were on
   *  screen a moment ago: just those rows are fetched and go under the held
   *  ones, so no gap opens and nothing shows twice. An answer with no count
   *  (an older Iron Jarvis) changes nothing. */
  function takeOlderTotal(threadId: string | null | undefined, total: unknown) {
    const n = olderCount(total);
    if (!threadId || n === null) return;
    const cur = olderRef.current;
    // A new chat's live list starts at its first message.
    const base = cur.threadId ? cur : olderStart<ChatMessage>(threadId, 0);
    if (base.threadId !== threadId || n < base.total) {
      resetOlder(threadId, n);
      return;
    }
    const next = withTotal(base, threadId, n);
    if (next !== cur) setOlder(next);
    fillOlderGap();
  }

  /** 48-a: fetch the rows between the held ones and the live list, one read
   *  at a time; a count that grew again meanwhile is filled after it. A
   *  failed read keeps the rows held and marks the gap with "Could not load
   *  earlier messages." and Try again (`onOlderRetryGap`); it is not asked
   *  again by itself until then, or until a newer count. With nothing held,
   *  the "Earlier messages" line covers everything above the live list. */
  function fillOlderGap() {
    const s = olderRef.current;
    const gap = gapToFill(s);
    if (!gap || olderFillingRef.current || s.gapFailed) return;
    olderFillingRef.current = true;
    const gen = olderGenRef.current;
    const id = s.threadId;
    void (async () => {
      let page: OlderPage<ChatMessage> | null = null;
      try {
        page = decodeOlderPage<ChatMessage>(
          await get<unknown>(olderPagePath(id, gap.to, gap.to - gap.from)),
        );
      } catch {
        page = null;
      }
      if (olderGenRef.current !== gen) return; // another chat now (reset cleared the flag)
      olderFillingRef.current = false;
      setOlder(withRowsBetween(olderRef.current, gap.from, gap.to, page));
      fillOlderGap();
    })();
  }

  /** 48-a: read the page of earlier messages just above the rows held. */
  async function loadEarlier() {
    const s = olderRef.current;
    const id = s.threadId;
    if (!id || s.loading || !hasEarlier(s)) return;
    const gen = olderGenRef.current;
    const before = s.loadedFrom;
    setOlder(olderLoading(s));
    let page: OlderPage<ChatMessage> | null = null;
    try {
      page = decodeOlderPage<ChatMessage>(await get<unknown>(olderPagePath(id, before)));
    } catch {
      page = null;
    }
    if (olderGenRef.current !== gen) return; // the chat was left meanwhile
    const cur = olderRef.current;
    if (!page) {
      setOlder(olderFailed(cur));
      return;
    }
    const next = withEarlierPage(cur, before, page);
    if (next.loadedFrom !== cur.loadedFrom) holdReadersPlace();
    setOlder(next);
  }

  /** 48-a: the "Earlier messages" line came into view. Only a reader who
   *  has scrolled up gets a read: a chat that just opened (following its
   *  newest message) reads nothing older, and a failed read waits for Try
   *  again instead of asking again on every scroll. */
  function onOlderReach() {
    const s = olderRef.current;
    if (pinnedRef.current || s.loading || s.failed) return;
    void loadEarlier();
  }

  /** 48-a: the line, or Try again, was pressed: the reader is reading back
   *  (the rows going in above must not pull them to the newest message). */
  function onOlderPress() {
    pinnedRef.current = false;
    void loadEarlier();
  }

  /** 48-a: Try again on the line between the held rows and the live ones:
   *  read the rows in between once more. */
  function onOlderRetryGap() {
    setOlder(gapRetry(olderRef.current));
    fillOlderGap();
  }

  /** 48-c: open the chat AT the message at position `at` (where a search
   *  result found it; 0 = the chat's first message), in a chat whose live
   *  messages number `liveLength`. A live row is scrolled to; an earlier one
   *  is read with the rows around it (ONE read: nothing else older is read
   *  until the reader scrolls), then scrolled to and marked. A position the
   *  chat no longer holds says so in words, never a silent open at the
   *  bottom; a read that fails says that. */
  async function landOn(threadId: string, at: number, liveLength: number) {
    const s = olderRef.current;
    if (!threadId || s.threadId !== threadId) return;
    const where = landingFor(at, s.total, liveLength);
    if (where.kind === "gone") {
      setNotice(OLDER_WORDS.gone);
      return;
    }
    // The reader is reading back: nothing pulls them to the newest message.
    pinnedRef.current = false;
    if (where.kind === "live" || holdsAt(s, at)) {
      showLanded(threadId, at);
      return;
    }
    const gen = olderGenRef.current;
    const span = landingSpan(at, s.total);
    let page: OlderPage<ChatMessage> | null = null;
    try {
      page = decodeOlderPage<ChatMessage>(
        await get<unknown>(olderPagePath(threadId, span.to, span.to - span.from)),
      );
    } catch {
      page = null;
    }
    if (olderGenRef.current !== gen) return; // the chat was left (or started over) meanwhile
    const next = withLanding(olderRef.current, threadId, span, page, at);
    if (!next) {
      setNotice(page ? OLDER_WORDS.gone : OLDER_WORDS.failed);
      return;
    }
    // A read still on its way was for the rows this replaces.
    olderGenRef.current += 1;
    olderFillingRef.current = false;
    olderPlaceRef.current = null;
    setOlder(next);
    showLanded(threadId, at);
  }

  /** 48-c: scroll to the landed message once its row is drawn, and mark it
   *  for a moment. */
  function showLanded(threadId: string, at: number) {
    landScrollRef.current = { threadId, at };
    setLanded({ threadId, at });
    setShowJump(true);
    if (landTimerRef.current) clearTimeout(landTimerRef.current);
    landTimerRef.current = setTimeout(() => {
      landTimerRef.current = null;
      setLanded((cur) => (cur && cur.threadId === threadId && cur.at === at ? null : cur));
    }, LAND_MARK_MS);
  }

  /** 48-c: the "Later messages" line under rows a search landed on came
   *  into view, or was pressed (Try again too): read the next page down. */
  async function onOlderLater() {
    const s = olderRef.current;
    const span = laterSpan(s);
    if (!span || s.laterLoading) return;
    const gen = olderGenRef.current;
    const id = s.threadId;
    setOlder(laterLoading(s));
    let page: OlderPage<ChatMessage> | null = null;
    try {
      page = decodeOlderPage<ChatMessage>(
        await get<unknown>(olderPagePath(id, span.to, span.to - span.from)),
      );
    } catch {
      page = null;
    }
    if (olderGenRef.current !== gen) return; // the chat was left meanwhile
    setOlder(withLaterPage(olderRef.current, span.from, page));
  }

  /** 48-a: note where the reader's row is on screen before a page goes in
   *  above it (the first row that has a box: every row below the new ones
   *  moves by the same amount). The layout effect below puts it back. */
  function holdReadersPlace() {
    const box = scrollRef.current;
    if (!box) return;
    let el: Element | null = null;
    for (const row of Array.from(box.querySelectorAll("[data-older-seq], [data-msg-index]"))) {
      if (row.getBoundingClientRect().height > 0) {
        el = row;
        break;
      }
    }
    olderPlaceRef.current = {
      el,
      top: el ? el.getBoundingClientRect().top : 0,
      height: box.scrollHeight,
    };
  }

  const [lastMicroapp, setLastMicroapp] = useState<{ path: string; tid: string | null } | null>(null);
  const microappSeenRef = useRef<string | null>(null);
  useEffect(() => {
    if (!events[0]) return;
    const boundary = microappSeenRef.current; microappSeenRef.current = events[0].id;
    for (const e of events) {
      if (e.id === boundary) break;
      if (e.type !== "microapp.opened" && e.type !== "microapp.updated") continue;
      const p = (e.payload ?? {}) as { microapp_id?: string; thread_id?: string; canvas_path?: string };
      const activeTid = saveTargetRef.current.id ?? threadId;
      if (p.thread_id && (activeTid ? p.thread_id !== activeTid : !sendingRef.current && !awaitingId)) continue;
      const path = p.canvas_path?.startsWith("microapp://") ? p.canvas_path : p.microapp_id ? `microapp://${p.microapp_id}` : "";
      if (!path || compactRef.current) continue;
      setLastMicroapp({ path, tid: p.thread_id || activeTid }); setWorking(null); setPreviewAt(null); setPreviewPath(path); showProjectPanel("app"); break;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [events]);

  // A REMOTE AGENT MESSAGED BACK (v1.285.0). Its line lands in the ROOM this
  // conversation's @-rounds live in (the daemon owns the room; the browser
  // owns this thread), and the room announces it as agent_thread.updated
  // with who = "remote:<name>". When that room is ours, pull the room and
  // mirror every inbound entry we have not shown — then the thread's own
  // save keeps it. Same seen-boundary idiom as the comm effect above.
  const roomEventSeenRef = useRef<string | null>(null);
  const mirrorInFlightRef = useRef<Set<string>>(new Set());
  useEffect(() => {
    const newest = events[0];
    if (!newest) return;
    const boundary = roomEventSeenRef.current;
    roomEventSeenRef.current = newest.id;
    const room = roomOf(messagesRef.current);
    if (!room) return;
    let stale = false;
    for (const e of events) {
      if (e.id === boundary) break;
      if (e.type !== "agent_thread.updated" && e.type !== "remote.message") continue;
      const p = e.payload as { thread_id?: unknown; who?: unknown; agent?: unknown } | null;
      if (p?.thread_id !== room) continue;
      if (e.type === "remote.message" || String(p?.who ?? "").startsWith("remote:")) stale = true;
    }
    if (stale) void mirrorRoomInbound(room);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [events]);

  /** Pull the room and append every inbound remote line not shown yet
   *  (v1.285.0). `base` is the message list to build on when the caller
   *  holds a fresher one than the ref (a thread just opened). Best-effort:
   *  a room the daemon cannot show leaves the conversation as it is. */
  async function mirrorRoomInbound(room: string, base?: ChatMessage[]) {
    // ONE mirror per room at a time, and only into the conversation it was
    // started for: two in-flight fetches would both append against the same
    // pre-append list, and a thread switch during the fetch would land the
    // line — and SAVE it — into whatever the user opened next.
    if (mirrorInFlightRef.current.has(room)) return;
    mirrorInFlightRef.current.add(room);
    const gen = chatGenRef.current;
    let detail: { messages?: RoomEntry[] } | null = null;
    try {
      detail = await get<{ messages?: RoomEntry[] }>(`/agents/threads/${encodeURIComponent(room)}`);
    } catch {
      return;
    } finally {
      mirrorInFlightRef.current.delete(room);
    }
    if (chatGenRef.current !== gen) return; // the conversation changed under us
    const current = base ?? messagesRef.current;
    if (roomOf(current) !== room) return; // not this conversation's room any more
    const seen = new Set(current.map((m) => m.panelAt).filter(Boolean));
    const fresh: ChatMessage[] = [];
    for (const e of detail?.messages ?? []) {
      if (!e || !e.inbound || !e.who?.startsWith("remote:")) continue;
      if (!e.at || seen.has(e.at)) continue;
      const content = (e.content || "").trim();
      if (!content) continue;
      fresh.push({
        role: "assistant",
        content,
        panelWho: e.who,
        panelThreadId: room,
        panelKind: e.kind || "message",
        panelAt: e.at,
        ...(e.documents?.length ? { documents: e.documents } : {}),
      });
    }
    if (fresh.length === 0) return;
    if (base && messagesRef.current !== base && messagesRef.current.length > base.length) return; // the user moved on
    const full = [...current, ...fresh];
    messagesRef.current = full;
    setMessages(full);
    queueSave(full);
    const docs = fresh.flatMap((m) => m.documents ?? []);
    if (docs.length) showDocPreview(docs);
  }

  /** The thread-setup snapshot for saves: exactly what's armed right now. All
   *  five keys always ride along so a cleared skill/model reads as deliberately
   *  cleared, not merely omitted. */
  function currentSetup(): ThreadSetup {
    const { provider, model } = splitChoice(choice);
    return {
      // Via the ref for the same reason the documents are (below): a tool
      // granted mid-turn on an approval card must ride the very save that
      // turn queues, or the grant lives only in live state and is gone when
      // the thread is reopened.
      tools: selectedToolsRef.current.slice(0, MAX_TOOLS),
      // v1.312.0 (W4-2): via the ref for the same reason — a grant made on a
      // card mid-turn must ride the save that turn queues. Uncapped.
      granted_tools: [...grantedToolsRef.current],
      connectors: selectedConnectors.slice(0, MAX_CONNECTORS),
      // Via the ref, not the closure: queueSave runs at turn COMPLETION inside
      // the send's stale closure, and the docs merged during the turn
      // (attachments, made files) must ride that save (v1.166.0).
      documents: threadDocsRef.current.slice(-MAX_THREAD_DOCS),
      skill: activeSkill,
      workspace_dir: workspaceDir ?? "",
      provider: provider ?? "",
      model: model ?? "",
      // v1.332.0: "Local only", via the ref (a turn's end save runs in its
      // start closure). The daemon stores true only; false reads as absent.
      local_only: localOnlyRef.current,
      // H-18: only the person's own press turns off a chat whose saved setup
      // the daemon could not read.
      ...(!localOnlyRef.current && localOnlyOffPressedRef.current ? { local_only_turned_off: true } : {}),
      approval_mode: approvalMode,
      reasoning,
      // v1.424.0 (D6): the chat's account (absent = none), via the ref.
      ...(chatAccountRef.current
        ? { account: chatAccountRef.current.id, account_name: chatAccountRef.current.name }
        : {}),
    };
  }

  /** Mark the thread setup as USER-changed: saves start carrying it, and the
   *  effect below persists the change to an already-saved thread right away
   *  (arming a tool then navigating off must not lose it). */
  function markSetupChanged() {
    sendSetupRef.current = true;
    setupEditsRef.current += 1;
    setSetupVersion((v) => v + 1);
  }

  /** v1.332.0: flip "Local only" for this chat. Like the posture: it is this
   *  conversation's setting (saved with its setup) AND the user's choice for
   *  new chats. Turning it off closes a waiting ask-first card ("Keep it
   *  local" semantics: nothing is sent, the words stay in the box). */
  function toggleLocalOnly() {
    const on = !localOnlyRef.current;
    // v1.428.0: a chat that used an app kept on the user's own models stays
    // Local only (the daemon keeps it on whatever is saved).
    if (!on && localOnlyHeldRef.current.length > 0) return;
    localOnlyTouchedRef.current = true; // v1.435.0: a late setting read never overrides it
    localOnlyOffPressedRef.current = !on; // H-18: the person's own press
    setLocalOnlyUnread(false);
    setLocalOnlyNow(on);
    writeLocalOnlyDefault(on);
    if (!on) {
      cloudAskRef.current = null;
      setCloudAsk(null);
    }
    markSetupChanged();
    if (!on) void recheckLocalOnlyHeld();
  }

  /** v1.435.0 (D3): Local only changed FROM CHAT (`chat_local_only`'s card,
   *  lib/localOnlyChat). The daemon wrote the chat's saved setup; the page's
   *  switch follows so its saves carry the same value — without this, the
   *  next save would put the old value back. A held chat never turns off.
   *  The user's default for new chats is not touched (that is a setting). */
  function followLocalOnlyCards(cards: ConfigCard[] | undefined) {
    followLocalOnly(localOnlyFromCards(cards));
  }

  /** v1.435.0 review: the same, from what the daemon said the switch became
   *  (a card, or — a turn that failed or was stopped after the step ran — the
   *  step itself, lib/localOnlyChat `localOnlyFromTools`). */
  function followLocalOnly(next: boolean | null) {
    if (next === null || next === localOnlyRef.current) return;
    if (!next && localOnlyHeldRef.current.length > 0) return;
    setLocalOnlyNow(next);
    if (!next) {
      cloudAskRef.current = null;
      setCloudAsk(null);
    }
    markSetupChanged();
  }

  /** v1.428.0: the daemon may have held this chat Local only during a turn
   *  the page has not re-read: ask once, and put the switch back when so. */
  async function recheckLocalOnlyHeld() {
    const id = saveTargetRef.current.id;
    if (!id) return;
    try {
      const t = (await get(`/chat/threads/${encodeURIComponent(id)}`)) as { setup?: unknown } | null;
      const holds = localOnlyHolds(t?.setup);
      if (holds.length > 0 && saveTargetRef.current.id === id) {
        setLocalOnlyHeld(holds);
        setLocalOnlyNow(true);
      }
    } catch {
      /* the daemon keeps a held chat local anyway */
    }
  }

  /** "Allow for this conversation" on an approval card (chat's mid-turn ask and
   *  an escalated run's mid-run ask both land here): arm the tool for the rest
   *  of this conversation, exactly as the "+"-menu does.
   *
   *  Two things beyond `setSelectedTools`, both load-bearing:
   *  (1) the REF is written synchronously, because the state update is visible
   *      only to LATER renders while the same turn may escalate before then —
   *      the grant would then be missing from the escalation's `allow_tools`
   *      and the run would re-ask for what the user just approved;
   *  (2) `markSetupChanged`, because a card grant is user consent like any
   *      other arming path — without it a never-otherwise-marked thread saves
   *      `setup: null` forever and the grant is gone on reopen, breaking the
   *      card's own "stops asking here" promise. */
  function armFromApproval(tool: string, extension?: UseExtension) {
    // v1.350.0: a plan is approved or declined, never armed — `approve_plan`
    // is the daemon's own ask, not a tool, and must not take a slot in the
    // "+" set or ride `tools` on later turns. (Its card is once-only, so this
    // is reached only by a card that lost the flag.)
    if (tool === PLAN_TOOL) return;
    if (extension) {
      // Next leaps 20-b: "Allow for this chat" on the card that asked to use
      // an extension in this chat is the same as switching it on in the
      // Tools menu › Connections: the extension is turned on for the chat
      // (saved with it), and its tools ride every later message from there.
      // The switches this page sends are the daemon's truth, so at the cap
      // (every switch on) the yes holds for this reply only: say so.
      if (!selectedConnectors.includes(extension.id) && selectedConnectors.length >= MAX_CONNECTORS) {
        setExtensionCapNote(extension.name);
        return;
      }
      turnOnConnectors([extension.id]);
      return;
    }
    // v1.312.0 (W4-2): the GRANT is recorded first and always — uncapped,
    // sent on every turn, persisted with the setup. It never arms anything
    // by itself (the daemon honours it only for a tool armed some other way),
    // so arming below is still what keeps the tool AVAILABLE next turn.
    const granted = !grantedToolsRef.current.includes(tool);
    if (granted) grantedToolsRef.current = [...grantedToolsRef.current, tool];
    const prev = selectedToolsRef.current;
    if (prev.includes(tool) || prev.length >= MAX_TOOLS) {
      // Already armed, or the cap: the grant stands either way. At the cap
      // the tool cannot also be armed — that used to be a silent no-op, so
      // the next turn asked again right after the user said yes. Say what
      // happened and what to do instead.
      if (!prev.includes(tool)) setGrantCapNote(tool);
      if (granted) markSetupChanged();
      return;
    }
    selectedToolsRef.current = [...prev, tool];
    setSelectedTools(selectedToolsRef.current);
    markSetupChanged();
  }

  // Persist USER setup edits to the open thread even without a new turn. Runs
  // only on real edits (setupVersion never bumps on a thread-open restore) and
  // only once the conversation is already saved — an unsaved chat's first turn
  // carries the setup itself.
  useEffect(() => {
    if (setupVersion === 0) return;
    if (!saveTargetRef.current.id || messagesRef.current.length === 0) return;
    // Daemon-owned (messaging) threads are server-authoritative — a setup
    // tweak must never PUT their messages (the route 409s it anyway).
    if (saveTargetRef.current.daemon) return;
    queueSave(messagesRef.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [setupVersion]);

  /** Autosave failure handling (v1.226.0). A 404 means the thread is gone
   *  (deleted from another surface): reset the box so the NEXT save re-creates
   *  it via /chat/threads/new, and drop the stale id from the page when it is
   *  the open conversation — before this, every later PUT 404'd silently
   *  forever. Status 0 stays silent (the offline banner covers it); anything
   *  else raises the chip by the composer with a Retry, but only for the
   *  conversation on screen (a retry must never write into another box). */
  function noteSaveFailure(
    e: unknown,
    target: { id: string | null },
    retry: () => void,
  ) {
    const status = e instanceof ApiError ? e.status : -1;
    if (status === 404) {
      const hadId = target.id !== null;
      target.id = null;
      if (saveTargetRef.current === target) setThreadId(null);
      void refreshThreads(); // the sidebar drops the thread that is gone
      // Re-queue the SAME save once into the reset box: /chat/threads/new
      // cannot 404 (hadId guards the impossible repeat, so no loop), and the
      // turn whose save just failed is on disk NOW, not at the next turn.
      if (hadId) retry();
      return;
    }
    if (status === 0 || saveTargetRef.current !== target) return;
    setSaveFailure({
      detail: e instanceof Error ? e.message : String(e),
      retry,
    });
  }

  /**
   * Queue ONE autosave of the full bubble array — never from render. Called
   * at turn START (the typed message is durable before the model is asked,
   * v1.226.0) and once at turn END (chat success, regenerate success, agent
   * finalize, Stop); the chain serializes, so the end save reuses the id the
   * start save minted and a turn can never mint two threads.
   */
  function queueSave(
    msgs: ChatMessage[],
    // The conversation this save belongs to — passed explicitly when the
    // caller's conversation may no longer be the open one (a 404 re-queue,
    // sendAgent's hand-off mark after a torn-down POST; v1.226.0).
    target: SaveTarget = saveTargetRef.current,
  ) {
    if (msgs.length === 0) return;
    msgs = applySettled(msgs, settledSuggestionsRef.current);
    msgs = applySettledQuestions(msgs, settledClientQuestionsRef.current);
    msgs = applySettledNotices(msgs, settledWorkNoticesRef.current);
    msgs = applySettledRepeatLines(msgs, settledRepeatLinesRef.current);
    msgs = applySettledPeerQuestions(msgs, settledPeerQuestionsRef.current);
    msgs = applySettledCards(msgs, settledCardsRef.current);
    // MESSAGING threads (owner === "daemon") are the server's to write: the
    // daemon has already persisted every message, and PUT would 409. The next
    // chat.thread_updated refetch reconciles the view instead.
    if (target.daemon) return;
    const personaValue = personaForSend();
    // Setup rides along only once it was restored from this thread or the user
    // actually changed something (see sendSetupRef) — never clobber a stored
    // setup with empties just because nothing was re-armed this visit.
    const setup = sendSetupRef.current ? currentSetup() : null;
    const seq = (target.seq = (target.seq ?? 0) + 1);
    saveChainRef.current = saveChainRef.current.then(async () => {
      try {
        const body: ThreadSaveBody = {
          messages: msgs,
          // The project tag follows the CURRENT selection — the spine survives
          // thread switches, and an explicit null untags deliberately.
          project_id: projectIdRef.current,
          ...(personaValue ? { persona: personaValue } : {}),
          ...(setup ? { setup } : {}),
          // 04-a: the first save names a chat Continue started (read here,
          // inside the chain: an earlier save in it has given the box an id).
          ...(target.id === null && target.title ? { title: target.title } : {}),
        };
        const res = await putThread(target, body, msgs);
        if (saveTargetRef.current === target) {
          setThreadId(res.id);
          noteOpenThread(); // a new conversation's first save names it
          // On disk again — but only the LATEST queued save may retire the
          // chip (CL2): an older save landing while a newer one is still in
          // the chain says nothing about what is on screen now.
          if (target.seq === seq) setSaveFailure(null);
        }
        await refreshThreads();
      } catch (e) {
        // Best-effort for the CONVERSATION (the bubbles stay), never silent
        // (v1.226.0): a swallowed failure was data loss the user never saw.
        // Retry sends the TRUTH (CL2): the array on screen now, not the one
        // captured when this save failed — that snapshot could predate a
        // reply that a later save already put on disk, and re-sending it
        // rolled the thread back silently. A box that is no longer the open
        // conversation keeps its own array (messagesRef is another thread's).
        noteSaveFailure(e, target, () =>
          queueSave(
            saveTargetRef.current === target ? messagesRef.current : msgs,
            target,
          ),
        );
      }
    });
  }

  /** Third plan CS6: link every turn asked before this NEW chat had an id to
   *  the chat, now that a save has named it (the reply may have finished
   *  before that save: its usage then still counts on this chat). Best-effort
   *  and silent, once per turn. */
  function linkTurnsToChat(target: SaveTarget) {
    if (!target.id || target.daemon || !target.unlinked?.length) return;
    const threadId = target.id;
    const turns = target.unlinked;
    target.unlinked = [];
    for (const turnId of turns)
      post(`/chat/turns/${encodeURIComponent(turnId)}/thread`, { thread_id: threadId }).catch(() => {});
  }

  /** Rebase a save onto a 409 merge from earlier in the same turn: the
   *  closures of an in-flight turn keep building on the array they captured
   *  (by reference), so a later save whose head IS that captured base is
   *  rewritten onto the server's array the merge established. Third plan
   *  CS2: matched by turn — a reply the server array already holds for the
   *  same turn (the daemon's line) is replaced, never joined. */
  function rebased(target: SaveTarget, msgs: ChatMessage[]): ChatMessage[] {
    const rb = target.rebase;
    if (!rb) return msgs;
    const k = rb.local.length;
    if (msgs.length < k) return msgs;
    for (let i = 0; i < k; i++) if (msgs[i] !== rb.local[i]) return msgs;
    return mergeByTurn(rb.server, msgs.slice(k));
  }

  /** The ONE thread PUT (CL3, v1.232.0). Carries the version stamp this
   *  window holds; on 409 (the row is newer — another window saved) it
   *  refetches, appends THIS window's new bubbles (everything after
   *  `syncedLen`) onto the server's array, saves that, and shows it — the
   *  other window's turns survive instead of being clobbered. Records the
   *  stamp and sync point on success so the next save is conditional too. */
  async function putThread(
    target: SaveTarget,
    body: ThreadSaveBody,
    msgs: ChatMessage[],
  ): Promise<ThreadSaveResult> {
    let sent = rebased(target, msgs);
    const conditional = (m: ChatMessage[]): ThreadSaveBody => ({
      ...body,
      messages: m,
      ...(target.updatedAt ? { if_updated_at: target.updatedAt } : {}),
    });
    let res: ThreadSaveResult;
    // v1.345.0: the synced prefix AS OF THIS SEND. A re-read that adopts the
    // daemon's append (adoptThread) moves `syncedLen` to the server's length
    // while this PUT is airborne; the 409 merge below must cut `sent` where
    // IT matched the server, or the bubble this save carries is dropped.
    const syncedAtSend = target.syncedLen ?? 0;
    // The stamp this PUT goes out under. An adopt that lands while it is
    // airborne moves `target.updatedAt`; when the PUT then SUCCEEDS anyway, it
    // committed BEFORE the write the adopt read (a stale stamp is refused),
    // so the adopted stamp and length are the newer truth and the answer's
    // must not be written over them — the next save would go out under the
    // older stamp, be refused, and the merge would double the appended line.
    let stampAtSend = target.updatedAt;
    // 48-a: the count of the copy a 409 merge built on (where its live list
    // starts); undefined when no merge happened.
    let mergedOlder: unknown = undefined;
    try {
      res = await put<ThreadSaveResult>(
        `/chat/threads/${target.id ? encodeURIComponent(target.id) : "new"}`,
        conditional(sent),
      );
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 409 && target.id)) throw e;
      const encTargetId = encodeURIComponent(target.id);
      const fresh = await get<ThreadDetail>(`/chat/threads/${encTargetId}`);
      mergedOlder = fresh.older;
      const server = Array.isArray(fresh.messages) ? fresh.messages : [];
      const k = Math.min(syncedAtSend, sent.length);
      target.rebase = { local: sent.slice(0, k), server };
      target.updatedAt = fresh.updated_at ?? undefined;
      stampAtSend = target.updatedAt;
      // Third plan CS2: matched by turn first. A reply already stored for a
      // turn (another window's, or the daemon's line) is not added again;
      // the daemon's line is REPLACED by this window's own message.
      sent = mergeByTurn(server, sent.slice(k));
      res = await put<ThreadSaveResult>(
        `/chat/threads/${encTargetId}`,
        conditional(sent),
      );
    }
    target.id = res.id; // "new" → real id; later saves in this convo reuse it
    linkTurnsToChat(target); // third plan CS6: the chat has an id now
    if (target.updatedAt === stampAtSend) {
      // nothing adopted a newer version meanwhile: the answer is the newest
      if (res.updated_at) target.updatedAt = res.updated_at;
      target.syncedLen = sent.length;
      // v1.311.0: keep this window's copy of the thread as current as the
      // disk, so reopening it (or coming back to Chat) paints what was last
      // saved, not what it held when it was first opened. The setup and
      // persona this save carried ride the copy too (the daemon stores them
      // wholesale), so a paint never restores a setup older than the one on
      // disk. (An adopt that landed meanwhile already wrote the newer copy.)
      const cachePath = `/chat/threads/${encodeURIComponent(res.id)}`;
      const had = cachedGet<ThreadDetail>(cachePath);
      cacheSet(cachePath, {
        ...(had ?? { title: "" }),
        id: res.id,
        messages: sent,
        updated_at: target.updatedAt ?? null,
        project_id: body.project_id ?? null,
        ...(body.setup ? { setup: body.setup } : {}),
        ...(body.persona ? { persona: body.persona } : {}),
        // 48-a: a merged `sent` starts where the copy it built on starts;
        // the copy's count rides with it, so a paint from this cache puts
        // the earlier messages' join in the right place.
        ...(mergedOlder !== undefined ? { older: mergedOlder } : {}),
      } satisfies ThreadDetail);
    }
    if (sent !== msgs && saveTargetRef.current === target) {
      // The merged array is what is on disk: show it (the other window's
      // bubbles included) instead of the stale copy this window built.
      messagesRef.current = sent;
      setMessages(sent);
      // 48-a: the merge starts at the server's live list.
      if (mergedOlder !== undefined) takeOlderTotal(res.id, mergedOlder);
    }
    return res;
  }

  /** Point the chat's project scope at an opened thread's tag (the
   *  context-follows-the-conversation step of openThread). `folder` lets the
   *  project folder become the workspace when the thread saved none; it is
   *  off while a turn sent on a cached paint is running (v1.311.0), whose
   *  folder was already chosen when it was sent. `keepFolder` (a chat moved
   *  while open) leaves the working folder as it is when the chat leaves its
   *  project: nothing re-applies the thread's setup after a move, so a reset
   *  here would be saved over the chat's own folder. */
  function followThreadProject(
    t: ThreadDetail,
    folder: boolean,
    { keepFolder = false }: { keepFolder?: boolean } = {},
  ) {
    const tpid = t.project_id ?? null;
    if (tpid === projectIdRef.current) return;
    const proj = tpid ? projects.find((x) => x.id === tpid) : undefined;
    if (tpid && proj) {
      applyProject(proj, { armDefaults: false });
    } else if (tpid) {
      // Unknown project (list still loading / deleted) — keep the tag.
      setProjectId(tpid);
      projectIdRef.current = tpid;
      syncProjectUrl(tpid);
    } else {
      clearProject({ keepFolder });
    }
    if (folder && proj?.root && proj.root_exists !== false && !t.setup?.workspace_dir) {
      setWorkspaceDir(proj.root);
    }
  }

  /** The per-conversation setup a fresh open starts from: nothing armed, the
   *  user's DEFAULT posture, no document chips, and nothing to persist until
   *  a thread's own setup restores (or the user changes something). */
  function resetThreadSetup() {
    selectedToolsRef.current = [];
    setSelectedTools([]); // armed tools are per-conversation
    grantedToolsRef.current = []; // so are "this conversation" grants (v1.312.0)
    setGrantCapNote(null);
    setExtensionCapNote(null);
    setSelectedConnectors([]); // so are connector toggles
    setActiveSkill("");
    // New chat returns to the user's DEFAULT posture (the localStorage one),
    // not the previous thread's — a YOLO grant is per-conversation consent
    // and must never leak into a conversation that never made it.
    try {
      setApprovalMode(asApprovalMode(localStorage.getItem(APPROVAL_MODE_KEY)));
    } catch {
      setApprovalMode("approve_for_me");
    }
    approvalPinnedRef.current = false; // v1.353.0: the device default may land
    // v1.332.0: so does "Local only": the user's last choice — or on, when
    // new chats start local only (v1.435.0, setting chat_new_local_only).
    setLocalOnlyNow(newChatLocalOnly(readLocalOnlyDefault(), newChatsLocalRef.current));
    localOnlyTouchedRef.current = false;
    localOnlyOffPressedRef.current = false;
    setLocalOnlyUnread(false);
    setLocalOnlyHeld([]);
    threadDocsRef.current = [];
    setThreadDocs([]);
    sendSetupRef.current = false;
  }

  /** Restore an opened thread's persona, saved setup and document chips.
   *  v1.311.0: lifted out of openThread's success path so the CACHED paint
   *  applies it too. The paint moves the save box onto the real thread, and
   *  the daemon replaces a stored setup wholesale on PUT — so a setup edit (or
   *  a send) made on a paint still sitting on the reset defaults PUT empties
   *  over the conversation's tools, folder, documents, model and posture.
   *  The refs are written now, not at the next render, because a save queued
   *  before React re-renders reads them. `hadSetup`: a setup applied earlier
   *  (the paint's) that this copy no longer carries goes back to the reset. */
  function applyThreadSetup(t: ThreadDetail, hadSetup = false) {
    setPersonaEditorOpen(false); // never carry a stale draft into another thread
    localOnlyOffPressedRef.current = false; // H-18: a press is this chat's only
    setLocalOnlyUnread(false);
    // A known name selects normally; an unlisted name / free-text instructions
    // are tolerated by the select (and sent verbatim, which the server treats
    // as free text). LOCAL selection only — a round-tripped persona (possibly
    // an unsaved free-text draft) must never overwrite the stored default.
    if (t.persona) selectPersonaLocal(t.persona);
    // Restore the thread's saved setup so reopening a conversation comes back
    // armed the way it was left. sendSetupRef stays false when the thread has
    // none — a plain reply then never PUTs empties over a stored setup.
    const setup = t.setup;
    if (setup && typeof setup === "object") {
      const tools = Array.isArray(setup.tools)
        ? setup.tools.filter((x) => typeof x === "string").slice(0, MAX_TOOLS)
        : [];
      selectedToolsRef.current = tools;
      setSelectedTools(tools);
      // v1.312.0 (W4-2): the conversation's grants come back with it — a
      // reopened thread must not re-ask what the user allowed here.
      grantedToolsRef.current = Array.isArray(setup.granted_tools)
        ? [...new Set(setup.granted_tools.filter((x) => typeof x === "string" && x))]
        : [];
      setSelectedConnectors(
        Array.isArray(setup.connectors)
          ? setup.connectors
              .filter((x) => typeof x === "string")
              .slice(0, MAX_CONNECTORS)
          : [],
      );
      setActiveSkill(typeof setup.skill === "string" ? setup.skill : "");
      // Thread-local posture restore (v1.188.0): absent = the stored
      // default IS "approve_for_me" (the daemon never stores the default),
      // and a reopened thread must come back with the posture it was left
      // on — a YOLO thread reopening as ask-everything would re-card work
      // the user already waved through.
      setApprovalMode(asApprovalMode(setup.approval_mode));
      approvalPinnedRef.current = true; // v1.353.0: the thread's own posture wins
      // v1.332.0: the chat comes back local only exactly when it was saved so
      // (the daemon stores true only; absent = off).
      setLocalOnlyNow(setup.local_only === true);
      setLocalOnlyUnread(setup.local_only_unread === true);
      setLocalOnlyHeld(localOnlyHolds(setup));
      // Thread-local restore: the panel points at this conversation's folder
      // without touching the localStorage default (New chat returns to it).
      setWorkspaceDir(setup.workspace_dir ? setup.workspace_dir : null);
      setChoice(
        setup.provider && setup.model ? `${setup.provider}::${setup.model}` : "",
      );
      // v1.424.0 (D6): the chat comes back on the account it was left on.
      setChatAccountNow(
        typeof setup.account === "string" && setup.account && setup.provider
          ? { id: setup.account, name: typeof setup.account_name === "string" ? setup.account_name : "", provider: setup.provider }
          : null,
      );
      setReasoning(REASONING_LEVELS.includes(setup.reasoning ?? "") ? (setup.reasoning as string) : "");
      sendSetupRef.current = true;
    } else if (hadSetup) {
      resetThreadSetup();
    }
    // Document chips: recorded ones win; otherwise the server's transcript-
    // derived recovery fills in for threads saved before v1.91.0 recorded
    // them. No auto-open — the chips offer the preview until dismissed.
    const recorded =
      setup && typeof setup === "object" && Array.isArray(setup.documents)
        ? setup.documents.filter((x) => typeof x === "string")
        : [];
    const derived = Array.isArray(t.derived_documents)
      ? t.derived_documents.filter((x) => typeof x === "string")
      : [];
    const docs = (recorded.length ? recorded : derived).slice(-MAX_THREAD_DOCS);
    threadDocsRef.current = docs;
    setThreadDocs(docs);
  }

  /** Load a saved thread into the pane (chat-mode concern; resets agent state).
   *  `restore` (v1.311.0): this is the window reopening the conversation it
   *  had open — a thread that has since gone is forgotten quietly, because a
   *  vanished thread is not an error the user made. */
  /** v1.336.0: the chat ends on a question with no reply. If the daemon ran
   *  (or is running) the turn that answers it, follow that turn — its frames
   *  build the reply exactly as a live turn's do. Otherwise it is the failed
   *  turn it always was, with Retry. Third plan CS10: a question that carries
   *  its turn's name is answered only by that turn; one saved before names
   *  were kept falls back to the newest turn, when it started after the
   *  question was asked.
   *
   *  Third plan CS1: "is this page busy?" is read NOW, through the refs —
   *  never from this render's `busy`, which is the chat being LEFT (another
   *  chat's reply on screen when the click happened). A turn that answers the
   *  question is never offered as Retry (that asks again and runs its steps
   *  twice): when the page is still busy, it says Jarvis is still answering
   *  and follows the reply as soon as it is free. */
  async function rejoinOrRetry(id: string, msgs: ChatMessage[], openGen: number) {
    const last = msgs[msgs.length - 1];
    const retry = () => setFailedTurn({ history: msgs, atts: attachmentsOf(last) });
    // An older daemon, or no turn that answers it: the Retry it always offered.
    const turn = await answeringTurn(get, id, last?.at, last?.turnId);
    if (chatGenRef.current !== openGen) return;
    if (!turn) {
      retry();
      return;
    }
    if (busyRef.current || sendingRef.current) {
      heldRejoinRef.current = { gen: openGen, threadId: id, msgs, turnId: turn.turn_id };
      setNotice(STILL_ANSWERING_WORDS);
      return;
    }
    sendingRef.current = true;
    void completeChat(msgs, attachmentsOf(last), { rejoin: turn.turn_id });
  }

  /** Third plan point 3: the newest reply of an opened chat was written by the
   *  DAEMON (its words only: nobody followed it when it ended). While the
   *  daemon still has that turn's record, follow it again once — a replay runs
   *  no step and no model call — to rebuild the page's full message (steps,
   *  receipts, files) and save it in the plain line's place. A record that is
   *  gone (or any failure) leaves the plain reply as it is, with no word. */
  async function upgradeDaemonReply(id: string, msgs: ChatMessage[], openGen: number) {
    const last = msgs[msgs.length - 1];
    const asked = msgs[msgs.length - 2];
    const turnId = last?.turnId;
    if (!turnId || last.role !== "assistant" || last.savedBy !== "daemon" || asked?.role !== "user") return;
    const found = await lookupTurn(get, turnId);
    if (!found.known || chatGenRef.current !== openGen) return;
    if (busyRef.current || sendingRef.current) return;
    const target = saveTargetRef.current;
    if (target.id !== id) return;
    // The rebuilt reply takes the plain line's PLACE: a save that meets a
    // newer chat (409) then matches it by turn and replaces it there too.
    target.syncedLen = msgs.length - 1;
    sendingRef.current = true;
    void completeChat(msgs.slice(0, -1), attachmentsOf(asked), {
      rejoin: turnId,
      quietly: msgs,
    });
  }

  async function openThread(id: string, opts: { restore?: boolean; at?: number | null } = {}) {
    // 48-c: `at` (a search result's message, by its place in the chat)
    // opens the chat AT that message instead of at its newest one.
    const landing = typeof opts.at === "number" ? opts.at : null;
    if (id === threadId) {
      closeChatSlot(); // the phone drawer, when it holds the list
      if (landing !== null) void landOn(id, landing, messagesRef.current.length);
      return;
    }
    leaveConversation();
    // Readiness 12B review: claimed AT ONCE (before the read answers), so a
    // page mounting again on a chat parked on its card (a reload, `/` ⇄
    // `/chat`) holds this window's bell quiet before the bell's own read lands.
    noteShowing(viewerRef.current, id);
    // v1.327.0 (W2-1): opening a chat is looking at it — its unread dot goes.
    noteViewed(id, listedThreads.find((t) => t.id === id)?.updated_at);
    // Orphan anything in flight from the previous conversation.
    chatGenRef.current += 1;
    const openGen = chatGenRef.current;
    // 04-a: held until this open's read answers (the `finally` below).
    openingGenRef.current = openGen;
    openingTargetIdRef.current = id;
    setOpeningChat(true);
    stream.abort(); // tear down a live streaming turn (its throw won't fall back)
    tts.cancel(); // stop reading the previous thread's reply
    awaitingIdRef.current = null;
    awaitingWhoRef.current = null;
    setAwaitingId(null);
    setChatBusy(false);
    // Third plan CS1: the chat being left no longer makes this page busy —
    // said NOW, not at the next render, so this open's own "is the page
    // free?" (rejoinOrRetry) never reads the other chat's reply.
    busyRef.current = false;
    heldRejoinRef.current = null;
    setFailedTurn(null);
    setSaveFailure(null); // its Retry belonged to the conversation being left
    setSessionId(null);
    sessionTargetRef.current = "";
    setAttachments([]);
    // The conversation folder chip belongs to the conversation that made it;
    // a reopened thread still works in its saved folder (setup.workspace_dir).
    convFolderRef.current = null;
    setWorkfolder(null);
    setWorkfolderNote("");
    folderCheckSeqRef.current++; // v1.443.0: an answer still on its way is about the chat being left
    setFolderProblem(null);
    resetThreadSetup(); // until this thread's setup (if any) restores its own
    setPreviewPath(null); // the preview belongs to the previous conversation
    setWorking(null); // and so does a worked-out figure's panel (30-b)
    // Clear the chip AND orphan any in-flight compaction fetch: a bare state
    // clear leaves compactionGenRef untouched, so a GET started for the
    // PREVIOUS thread would still pass the gen guard when it resolves after
    // this reset and repaint the old thread's summary here. (The gen is
    // bumped again after the thread GET below — but that await can throw, and
    // this reset must stand on its own.)
    void refreshCompaction(null); // bumps the gen, then clears
    setCompactionOpen(false);
    sendSetupRef.current = false; // until this thread's setup (if any) restores
    setToolsOpen(false);
    setToolQuery("");
    setActiveSkill(""); // so is the active skill
    withoutDraftSync(() => {
      composer.reset(); // and so is anything half-typed for the old thread
      // v1.323.0: ...and what was half-typed for THIS one comes back.
      const draft = readDraft(id);
      if (draft) {
        inputFromVoiceRef.current = false; // a restore is never voice input
        composer.setText(draft);
      }
    });
    setSteerBack(false); // a returned steer note went with the box
    setError(null);
    setNotice(null);
    setOffline(false);
    sinceRef.current = null;
    finalizingRef.current = false;
    sendingRef.current = false;
    pinnedRef.current = true; // a loaded thread scrolls to its latest message
    setShowJump(false);
    // v1.311.0: paint the copy this window last saw at once and revalidate
    // behind it — reopening a conversation (or coming back to Chat) no longer
    // waits on the GET to show anything. The SAVE BOX moves with the paint:
    // a turn sent before the GET answers saves into THIS thread under the
    // cached version stamp, and the CL3 409 merge re-bases it onto whatever
    // is newer on disk, so a stale copy can never clobber the thread.
    const path = `/chat/threads/${encodeURIComponent(id)}`;
    const cached = cachedGet<ThreadDetail>(path);
    const seeded = Boolean(cached && Array.isArray(cached.messages));
    let seedTarget: SaveTarget | null = null;
    const seedSetupEdits = setupEditsRef.current;
    if (cached && seeded) {
      const daemon = cached.owner === "daemon";
      setMessages(cached.messages);
      // The ref now, not at the next render: "has the user acted since the
      // paint?" below compares against exactly this array, and a GET that
      // answers before React re-renders must not read the LEFT thread's.
      messagesRef.current = cached.messages;
      // 48-a: the copy's earlier messages start where its count says;
      // nothing older is read until the reader reaches the top.
      resetOlder(cached.id, cached.older);
      setCommMeta(
        daemon ? { channel: cached.comm_channel ?? "", display: cached.comm_display ?? "" } : null,
      );
      seedTarget = {
        id: cached.id,
        daemon,
        updatedAt: cached.updated_at ?? undefined,
        syncedLen: cached.messages.length,
      };
      saveTargetRef.current = seedTarget;
      // The setup is painted WITH the messages: the save box above already
      // points at the real thread, so an edit or a send on the paint must sit
      // on this conversation's setup, never on the reset defaults (a PUT
      // replaces the stored setup wholesale).
      applyThreadSetup(cached);
      // ...and its PROJECT (v1.311.0 review): the save and the send read
      // `projectIdRef`, and a paint that left it null sent `project_id: null`
      // — which the daemon reads as "untag" — and an ungrounded turn, while
      // /projects or the thread GET were still on their way.
      followThreadProject(cached, false);
    }
    // Has the user acted on the paint since it was drawn? (See the guard after
    // the GET.) A send leaves `sendingRef` up while it runs and a new array in
    // `messagesRef` once it lands; a setup edit bumps `setupEditsRef`.
    const actedOnPaint = () =>
      seedTarget !== null &&
      cached !== undefined &&
      (sendingRef.current ||
        messagesRef.current !== cached.messages ||
        setupEditsRef.current !== seedSetupEdits);
    try {
      const t = await get<ThreadDetail>(path);
      // Only over the copy this open started from: a save that landed while
      // this GET was out cached a NEWER copy (its own messages, setup and
      // stamp), and the answer to a GET sent before that save is older.
      if (cachedGet<ThreadDetail>(path) === cached) cacheSet(path, t);
      // v1.311.0: New chat or another open while this GET was out owns the
      // pane now. With the cached paint a user can act before the answer
      // lands, so a late answer must not pull the conversation they left
      // back onto the screen (and back into this window's memory).
      if (chatGenRef.current !== openGen) return;
      const msgs = t.messages ?? [];
      // v1.311.0: the cached paint looks loaded, so the user can send (or
      // arm a tool) before this GET answers, and a send does not bump
      // chatGenRef, so the guard above passes. Laying the server copy over
      // that wiped the just-sent bubble mid-stream, swapped the save box out
      // from under the in-flight queueSave (its `=== target` checks then
      // skipped setThreadId / noteOpenThread), re-applied the stored setup
      // over the live turn and, when the durable-at-send PUT landed first,
      // offered Retry on a turn still streaming. So once the user has acted,
      // the screen, the turn state and the save box stay theirs; only the
      // conversation's identity (id, origin banner, compaction chip, project)
      // is taken from the answer.
      if (seedTarget && cached && actedOnPaint()) {
        const isDaemon = t.owner === "daemon";
        seedTarget.daemon = isDaemon; // a messaging thread's saves must no-op
        // Fold the server's stamp in ONLY while it still describes what this
        // window holds: no save has landed since the paint (that recorded
        // its own, newer stamp) and the disk has exactly the painted bubbles.
        // A newer disk copy keeps the paint's stamp, so the next save 409s
        // and the CL3 merge re-bases this window's bubbles onto it; folding
        // its stamp here would let that save clobber the other window's turns.
        if (
          seedTarget.updatedAt === (cached.updated_at ?? undefined) &&
          msgs.length === cached.messages.length
        ) {
          seedTarget.updatedAt = t.updated_at ?? undefined;
        }
        setThreadId(t.id);
        setOpenedTitle({ id: t.id, title: t.title ?? "" });
        setCommMeta(
          isDaemon ? { channel: t.comm_channel ?? "", display: t.comm_display ?? "" } : null,
        );
        void refreshCompaction(t.id);
        followThreadProject(t, false);
        noteOpenThread();
        closeChatSlot(); // the phone drawer, when it holds the list
        return;
      }
      setMessages(msgs);
      // 48-a: the live list starts at the daemon's count. Opening reads
      // nothing older (only reaching the top does); rows already read on
      // the paint stay while the count is the same.
      const heldOlder = olderRef.current;
      if (!(heldOlder.threadId === t.id && heldOlder.total === olderCount(t.older)))
        resetOlder(t.id, t.older);
      setThreadId(t.id);
      setOpenedTitle({ id: t.id, title: t.title ?? "" });
      setAddressee(addresseeOf(msgs)); // still talking to whoever answered last
      // v1.336.0: messages that were waiting for this chat's reply when the
      // page went away wait again (they go out after a clean finish, or by
      // a press, exactly as before the reload).
      const waiting = decodeQueued(t.queued);
      if (waiting.length) {
        queuedRef.current = waiting;
        setQueued(waiting);
      }
      // A remote may have messaged back while this was closed (v1.285.0).
      const room = roomOf(msgs);
      if (room) void mirrorRoomInbound(room, msgs);
      // Does a compaction summary stand over this thread? Server-checked on
      // every open (v1.169.0) — the chip must reflect the store, not memory.
      void refreshCompaction(t.id);
      // MESSAGING thread? The server owns it: mark the save box daemon so
      // every queued autosave no-ops, and surface the origin banner.
      const isDaemon = t.owner === "daemon";
      setCommMeta(
        isDaemon
          ? { channel: t.comm_channel ?? "", display: t.comm_display ?? "" }
          : null,
      );
      saveTargetRef.current = {
        id: t.id,
        daemon: isDaemon,
        // The version this window holds (CL3): every save hands it back, so
        // a copy another window has since outrun is refused, not written.
        updatedAt: t.updated_at ?? undefined,
        syncedLen: msgs.length,
      };
      // A TURN LEFT IN FLIGHT (v1.226.0): the last bubble names the session
      // the agent lane was waiting on when the page went away (see sendAgent).
      // Resume exactly the wait the page would have kept: the 1.5s poll +
      // event watcher below terminate because the daemon reconciles
      // interrupted sessions at boot, and a session that already finished
      // appends its reply right now, through the same finalize.
      const pending = pendingSessionOf(msgs);
      if (pending) {
        messagesRef.current = msgs; // finalize may read the ref before React re-renders
        resumedSessionRef.current = pending;
        awaitingIdRef.current = pending;
        setAwaitingId(pending);
        void finalize(pending);
      } else {
        // UNANSWERED (CL5, v1.232.0): the question was saved before the
        // model was asked (v1.226.0) and the daemon restarted mid-turn, so
        // the thread ends on a user bubble with no reply and no wait to
        // resume. That is a failed turn in every way but the React state
        // the failure path sets — set it, so the same Retry the live
        // failure offers is here too instead of a silent dead end.
        // NOT on a MESSAGING thread: the daemon appends the phone's message
        // BEFORE it asks the model (comm/inbound), so a comm thread ends on
        // a user bubble for as long as the daemon is composing — and the
        // chat-lane Retry could not help there anyway (the save box is
        // daemon-owned and no-ops, so its reply would reach neither disk
        // nor the phone). Those threads reconcile via chat.thread_updated.
        const last = msgs[msgs.length - 1];
        // v1.336.0: ...unless the DAEMON is still answering it, or answered
        // it while nobody was watching (a reload, a closed window, leaving
        // the chat) — then the answer is followed and saved like any other.
        if (!isDaemon && last && last.role === "user")
          void rejoinOrRetry(t.id, msgs, openGen);
        // Third plan point 3: the newest reply is the daemon's plain line —
        // rebuilt once from its turn while the daemon still has it.
        else if (!isDaemon && last && last.role === "assistant" && last.savedBy === "daemon")
          void upgradeDaemonReply(t.id, msgs, openGen);
      }
      // Context follows the conversation: a project-tagged thread scopes the
      // chat to its project; an untagged one unscopes it. armDefaults stays
      // off — the thread's own saved setup (restored below) wins; without a
      // setup, the project folder still becomes the workspace.
      followThreadProject(t, true);
      noteOpenThread(); // after the project followed the conversation
      // The paint already applied the cached copy's setup; the answer is the
      // truth, so it is applied again (a copy that had a setup the disk no
      // longer has goes back to the defaults the open started from).
      applyThreadSetup(t, seeded && Boolean(cached?.setup));
      closeChatSlot(); // the phone drawer, when it holds the list
      inputRef.current?.focus();
      // 48-c: a search result's message, now that the chat is open.
      if (landing !== null) void landOn(t.id, landing, msgs.length);
    } catch (e) {
      const offlineNow = e instanceof ApiError && e.status === 0;
      if (e instanceof ApiError && e.status === 404) cacheDrop(path);
      if (chatGenRef.current !== openGen) return; // the pane moved on
      // v1.311.0: a turn the user already sent on the paint keeps its screen
      // and its save box — the same rule as the success path. A thread that
      // is gone is re-created by that turn's own save (the 404 path in
      // noteSaveFailure), so wiping the pane here would only lose the turn.
      if (actedOnPaint()) {
        if (offlineNow) setOffline(true);
        return;
      }
      // Readiness 12B review: the chat did not open (offline keeps the copy
      // on screen), so this page shows none of it — the bell may list it.
      if (!offlineNow) noteShowing(viewerRef.current, "");
      // The cached paint was a promise the GET could not keep (the thread is
      // gone or unreadable): take it back to a fresh conversation rather than
      // leave a dead thread on screen with the save box aimed at it. Offline,
      // the copy stays — it is still the last thing this window saw.
      if (seeded && !offlineNow) {
        setMessages([]);
        setCommMeta(null);
        setThreadId(null);
        saveTargetRef.current = { id: null };
        resetThreadSetup(); // the gone thread's painted setup must not arm the fresh one
        forgetOpenThread();
      }
      if (opts.restore && !offlineNow) {
        forgetOpenThread();
        return;
      }
      if (offlineNow) setOffline(true);
      // 48-c: a search result whose chat is gone says so in plain words.
      else if (landing !== null && e instanceof ApiError && e.status === 404) setNotice(OLDER_WORDS.gone);
      else setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      // 04-a: this open is over (opened, gone, or failed in words); a newer
      // open or New chat already holds or cleared it.
      if (openingGenRef.current === openGen) {
        openingGenRef.current = null;
        openingTargetIdRef.current = null;
        setOpeningChat(false);
      }
    }
  }

  /** v1.322.0: the thread menu's delete — the first press arms, the second deletes. */
  function pressDelete(id: string) {
    if (deleteArmedId !== id) {
      setDeleteArmedId(id);
      return;
    }
    setDeleteArmedId(null);
    void removeThread(id);
    setThreadMenu(null);
  }

  async function removeThread(id: string) {
    try {
      await del<void>(`/chat/threads/${encodeURIComponent(id)}`);
      setThreads((prev) => prev.filter((t) => t.id !== id));
      // v1.328.0: a chat deleted from the Archived view leaves that list too.
      setArchivedThreads((prev) => prev.filter((t) => t.id !== id));
      if (id === threadId) newChat(); // the open conversation is gone — clear the pane
      void refreshThreads();
    } catch (e) {
      if (e instanceof ApiError && e.status === 0) setOffline(true);
      else setNotice(e instanceof ApiError ? e.message : String(e));
    }
  }

  /** v1.328.0: re-read the archived chats (every project). Quiet on failure,
   *  like the chat list: the count just stays what it was. */
  async function refreshArchived() {
    try {
      const d = await get<{ threads?: ThreadSummary[] }>(ARCHIVED_THREADS_PATH);
      if (mountedRef.current) {
        const fresh = Array.isArray(d?.threads) ? d.threads : [];
        // v1.446.0: page 1 only; the older archived pages read are kept.
        setArchivedThreads((shown) => {
          const merged = withFreshFirstPage(fresh, shown, archivedPagesRef.current);
          archivedPagesRef.current = merged.pages;
          return merged.threads;
        });
        setArchivedOlderUi((u) => ({ ...u, may: mayShowOlder(archivedPagesRef.current) }));
      }
    } catch {
      /* quiet */
    }
  }

  /** v1.446.0 (review item 10): "Show older chats" at the end of the rail's
   *  list: the next page of the scope it shows, appended. Dropped when the
   *  rail has moved to another scope before it answers; a failure says so
   *  under the button (pressing again retries). */
  async function loadOlderThreads(): Promise<void> {
    const scope = listScopeRef.current === undefined ? null : listScopeRef.current;
    const cursor = olderCursor(threads, olderPagesRef.current);
    if (!cursor) return;
    setOlderUi((u) => ({ ...u, busy: true, failed: false }));
    try {
      const page = await fetchOlderThreads<ThreadSummary>(threadsPath(scope), cursor);
      if (!mountedRef.current || (listScopeRef.current ?? null) !== scope) return;
      setThreads((shown) => {
        const merged = withOlderPage(shown, olderPagesRef.current, page);
        olderPagesRef.current = merged.pages;
        return merged.threads;
      });
      setOlderUi({ may: page.next !== null, busy: false, failed: false });
    } catch {
      if (mountedRef.current) setOlderUi((u) => ({ ...u, busy: false, failed: true }));
    }
  }

  /** v1.446.0: the same for the Archived view. */
  async function loadOlderArchived(): Promise<void> {
    const cursor = olderCursor(archivedThreads, archivedPagesRef.current);
    if (!cursor) return;
    setArchivedOlderUi((u) => ({ ...u, busy: true, failed: false }));
    try {
      const page = await fetchOlderThreads<ThreadSummary>(ARCHIVED_THREADS_PATH, cursor);
      if (!mountedRef.current) return;
      setArchivedThreads((shown) => {
        const merged = withOlderPage(shown, archivedPagesRef.current, page);
        archivedPagesRef.current = merged.pages;
        return merged.threads;
      });
      setArchivedOlderUi({ may: page.next !== null, busy: false, failed: false });
    } catch {
      if (mountedRef.current) setArchivedOlderUi((u) => ({ ...u, busy: false, failed: true }));
    }
  }

  /** v1.328.0 (calm chat W3-3): the ⋯ menu's Archive, and the dialog's
   *  confirm (`stop` = "Stop and archive"). Nothing running → archived at
   *  once (it is undone from the Archived view). Still working → the daemon
   *  says 409 with what is running and nothing changes until the user
   *  confirms in ArchiveChatDialog. Archiving the OPEN chat leaves it for a
   *  new chat, as Delete does. */
  async function archiveThread(id: string, stop = false) {
    const title =
      listedThreads.find((x) => x.id === id)?.title ??
      (archiveAsk?.id === id ? archiveAsk.title : "");
    setThreadMenu(null);
    setDeleteArmedId(null);
    setArchiveNote(null);
    if (archiveAsk) {
      setArchiveBusy(true);
      setArchiveError(null);
    }
    try {
      const out = await archiveChat(id, stop);
      if (out.kind === "busy") {
        setArchiveAsk({ id, title, running: out.running });
        return;
      }
      setArchiveAsk(null);
      setArchiveNote(stillRunningNote(out.stillRunning, out.note));
      chatArchNote.show([{ id, title: title.trim() || "Untitled chat", running: false }]);
      setArchiveLanded((k) => k + 1);
      setThreads((prev) => prev.filter((t) => t.id !== id));
      if (id === threadId) newChat(); // archived chats leave the pane, like a delete
      void refreshThreads();
      void refreshArchived();
    } catch (e) {
      const offlineNow = e instanceof ApiError && e.status === 0;
      if (archiveAsk) {
        // The dialog is open: say it there, where the user is looking.
        setArchiveError(
          offlineNow
            ? "Could not reach Iron Jarvis. Try again."
            : `Could not archive this chat. ${e instanceof Error ? e.message : String(e)}`,
        );
      } else if (offlineNow) setOffline(true);
      else setNotice(e instanceof ApiError ? e.message : String(e));
    } finally {
      setArchiveBusy(false);
    }
  }

  /** v1.328.0: bring an archived chat back into the chat list; `open` also
   *  opens it (pressing an archived row = bring it back and read it). */
  async function unarchiveThread(id: string, open = false) {
    setThreadMenu(null);
    setDeleteArmedId(null);
    try {
      await unarchiveChat(id);
      setArchivedThreads((prev) => prev.filter((t) => t.id !== id));
      void refreshThreads();
      void refreshArchived();
      if (open) {
        setArchivedView(false);
        await openThread(id);
      }
    } catch (e) {
      if (e instanceof ApiError && e.status === 0) setOffline(true);
      else setNotice(e instanceof ApiError ? e.message : String(e));
    }
  }

  /** Commit a thread to LONG-TERM MEMORY (the sidebar Brain action): the
   *  daemon distills it through a real model (or stores an honest verbatim
   *  excerpt offline) into the default brain. The button shows a transient
   *  check on success; the note lands on the Memory page. */
  // "Turn into workflow" (v1.120.0): the thread's work, generalized into a
  // reusable draft by the daemon, appended to the conversation as a card.
  const [crystallizingId, setCrystallizingId] = useState<string | null>(null);
  async function crystallizeThread(id: string) {
    if (crystallizingId) return;
    setCrystallizingId(id);
    try {
      if (threadId !== id) await openThread(id);
      // Flush pending autosaves FIRST: the daemon distills the STORED
      // transcript, and the chip can render before the final agent turn's PUT
      // has landed — crystallizing then would omit the newest work.
      await saveChainRef.current.catch(() => {});
      // The crystallize POST is a multi-second model call. If the user opens
      // another thread or starts a new chat meanwhile, appending via the refs
      // would write this draft into the WRONG thread — the same teardown class
      // completeChat guards with chatGenRef.
      const gen = chatGenRef.current;
      const draft = await post<WorkflowDraft>(
        `/chat/threads/${encodeURIComponent(id)}/crystallize`,
        {},
      );
      setThreadMenu(null);
      if (chatGenRef.current !== gen) return; // conversation moved on — drop
      const full: ChatMessage[] = [
        ...messagesRef.current,
        {
          role: "assistant",
          content: "Here's this conversation as a reusable workflow:",
          workflowDraft: draft,
        },
      ];
      setMessages(full);
      queueSave(full);
    } catch (e) {
      setThreadMenu(null);
      // The honest offline 400 ("connect a model…") lands here too.
      setNotice(e instanceof ApiError ? e.message : String(e));
    } finally {
      setCrystallizingId(null);
    }
  }

  // The skill tryouts plan, release D1: "Teach this to Iron Jarvis". The
  // night review writes a skill from this chat and tries it on a copy of the
  // files; the daemon's own words say so.
  const [teachingId, setTeachingId] = useState<string | null>(null);
  // Next leaps 41-c: "Send to <computer>" — the paired computers whose own
  // card lets this one hand them a chat, read when the More menu opens, and
  // the card open for one of them.
  const [handOverPeers, setHandOverPeers] = useState<string[]>([]);
  // The card open now: its computer and the chat it was opened in
  // (convGenRef when it opened), kept WITH the card, never in a shared ref:
  // a card opened in the next chat must not make an older card's send
  // count as this chat's (41-c, last review).
  const [sendTo, setSendTo] = useState<{ peer: string; gen: number } | null>(null);
  const [sentWords, setSentWords] = useState<string | null>(null);
  async function readHandOverPeers() {
    try {
      const view = decodePeers(await get<unknown>("/peers"));
      setHandOverPeers(computersThatTakeChats(view.peers).map((p) => p.name));
    } catch {
      setHandOverPeers([]);
    }
  }
  async function teachThread(id: string) {
    if (teachingId) return;
    setTeachingId(id);
    try {
      await saveChainRef.current.catch(() => {});
      const answer = await post<{ note?: string }>("/skills/teach", { tool: "chat", id });
      setThreadMenu(null);
      setNotice(typeof answer?.note === "string" && answer.note ? answer.note : "Kept.");
    } catch (e) {
      setThreadMenu(null);
      setNotice(e instanceof ApiError ? e.message : String(e));
    } finally {
      setTeachingId(null);
    }
  }

  async function rememberThread(id: string) {
    if (rememberingId) return; // one commit at a time
    setRememberingId(id);
    setRememberedId(null);
    try {
      await post<{ ok: boolean; ref: string; source: string; distilled: boolean }>(
        `/chat/threads/${encodeURIComponent(id)}/remember`,
        {},
      );
      setRememberedId(id);
      window.setTimeout(
        () => setRememberedId((cur) => (cur === id ? null : cur)),
        2500,
      );
    } catch (e) {
      if (e instanceof ApiError && e.status === 0) setOffline(true);
      else setNotice(e instanceof ApiError ? e.message : String(e));
    } finally {
      setRememberingId(null);
    }
  }

  // ---------------------------------------------------------------- attachments

  async function addFiles(files: File[]) {
    setNotice(null);
    const room = MAX_ATTACHMENTS - attachmentsRef.current.length;
    if (room <= 0) {
      setNotice(`Up to ${MAX_ATTACHMENTS} files per message.`);
      return;
    }
    const accepted: File[] = [];
    // Idea 33-a: a recording too large to upload is read WHERE IT IS on this
    // PC (the desktop app knows its path), never copied.
    const inPlace: UploadedFile[] = [];
    for (const f of files) {
      if (f.size > MAX_FILE_BYTES) {
        const where = isRecordingName(f.name) ? desktopPathOf(f) : "";
        if (!where) {
          setNotice(`${f.name} is too large (max 20 MB).`);
          continue;
        }
        if (accepted.length + inPlace.length >= room) {
          setNotice(`Up to ${MAX_ATTACHMENTS} files per message.`);
          break;
        }
        inPlace.push({ name: f.name, path: where, bytes: f.size });
        continue;
      }
      if (accepted.length + inPlace.length >= room) {
        setNotice(`Up to ${MAX_ATTACHMENTS} files per message.`);
        break;
      }
      accepted.push(f);
    }
    if (accepted.length === 0 && inPlace.length === 0) return;
    const convGen = convGenRef.current;
    uploadCountRef.current += 1;
    setUploading(true);
    uploadingRef.current = true;
    try {
      // v1.275.0: uploads run a few at a time, results kept in the user's
      // order. Four files used to be five sequential round trips (each with
      // a main-thread base64 read) before the first chip appeared.
      const uploaded: (UploadedFile | undefined)[] = new Array(accepted.length);
      // v1.322.0: one file that fails never costs the others — each upload
      // settles on its own and the ones that made it are attached.
      const failed: { name: string; why: string }[] = [];
      let wentOffline = false;
      let next = 0;
      const worker = async () => {
        while (next < accepted.length) {
          const i = next++;
          const f = accepted[i];
          try {
            const content_b64 = await readAsBase64(f);
            const res = await post<UploadResult>("/documents/upload", {
              filename: f.name,
              content_b64,
            });
            uploaded[i] = { name: res.name, path: res.path, bytes: f.size };
          } catch (e) {
            if (e instanceof ApiError && e.status === 0) wentOffline = true;
            failed.push({ name: f.name, why: e instanceof ApiError ? e.message : String(e) });
          }
        }
      };
      await Promise.all(
        Array.from({ length: Math.min(UPLOAD_CONCURRENCY, accepted.length) }, worker),
      );
      // The user left this conversation while the files went up: they are not
      // this new conversation's files (and a send queued behind them is gone).
      if (convGen !== convGenRef.current) return;
      // A recording read in place rides with the uploads: the chat gets its
      // folder for the transcript, and the recording itself stays put.
      const ok = [...uploaded.filter((u): u is UploadedFile => !!u), ...inPlace];
      if (ok.length) {
        const placed = await placeInWorkfolder(ok);
        if (convGen !== convGenRef.current) return;
        setAttachments((prev) => [...prev, ...placed].slice(0, MAX_ATTACHMENTS));
      }
      if (wentOffline) setOffline(true);
      if (failed.length) {
        setNotice(
          failed.length === 1
            ? `Couldn't attach ${failed[0].name}: ${failed[0].why}`
            : `Couldn't attach ${failed.length} files (${failed.map((f) => f.name).join(", ")}).${ok.length > 0 ? " The others are attached." : ""}`,
        );
        // A send queued behind the uploads waits for the user to look.
        if (!ok.length) queuedSendRef.current = false;
      }
    } catch (e) {
      if (convGen !== convGenRef.current) return;
      if (e instanceof ApiError && e.status === 0) setOffline(true);
      else setNotice(e instanceof ApiError ? e.message : String(e));
    } finally {
      if (convGen === convGenRef.current) {
        uploadCountRef.current = Math.max(0, uploadCountRef.current - 1);
        if (uploadCountRef.current === 0) {
          uploadingRef.current = false;
          setUploading(false);
        }
      }
      // A send the user pressed while this ran fires from the effect below,
      // AFTER the render that commits the new attachments — firing here would
      // build the body from `attachmentsRef` before it mirrored them.
    }
  }

  // v1.275.0: the queued send goes the moment the uploads settle, with whatever
  // the box holds at that moment (anything typed since counts).
  useEffect(() => {
    if (uploading || !queuedSendRef.current) return;
    queuedSendRef.current = false;
    send(composer.get().text);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `send` is the component's own hoisted function
  }, [uploading]);

  /**
   * THE CONVERSATION GETS A FOLDER (v1.244.0).
   *
   * Reported: "attach a document and ask for work — a lagging delay, a request
   * for information, then a completed screen with absolutely no output; it
   * works inside a project." Replayed on the live model: with no project the
   * chat had no folder and no file tools, so it could not make the workbook it
   * was asked for, handed the job to an agent in a hidden AppData scratch
   * folder, and that agent built the file, stopped twice for approval, ran out
   * of steps and said "Task failed" beside a file nobody could find.
   *
   * Selecting a project avoids all of it by binding a REAL folder and arming
   * the file essentials, so this does the same for a plain chat the moment it
   * is handed a file: the daemon makes a dated folder under Documents\Iron
   * Jarvis (or keeps the folder the chat already points at, when the app can
   * work in it), copies the uploads in, and the chat binds it and arms
   * PROJECT_FILE_TOOLS over an empty set. Everything the project path already
   * does — the folder grounding, the tools, a hand-off carrying the folder —
   * then applies unchanged. The folder is PER CONVERSATION: it rides the
   * thread's setup and is never written to the sticky WORKSPACE_KEY default.
   *
   * Never loses the file: if the folder cannot be made, the upload attaches
   * exactly as it always did and the user is told why.
   */
  async function placeInWorkfolder(files: UploadedFile[]): Promise<UploadedFile[]> {
    if (projectIdRef.current || files.length === 0) return files;
    const own = convFolderRef.current;
    let res: WorkfolderResult;
    try {
      res = await post<WorkfolderResult>("/documents/workfolder", {
        files: files.map((f) => f.path),
        ...(own ? { into: own } : { title: files[0].name, prefer: workspaceDir ?? "" }),
      });
    } catch (e) {
      if (e instanceof ApiError && e.status === 0) throw e; // offline — the caller says so
      setNotice(
        `Attached, but this chat has no folder to save its work in: ${
          e instanceof ApiError ? e.message : String(e)
        }`,
      );
      return files;
    }
    if (res.created) {
      convFolderRef.current = res.path;
      setWorkfolder(res.path);
    }
    setWorkfolderNote(res.note ?? "");
    if (res.path && res.path !== workspaceDir) setWorkspaceDir(res.path);
    if (selectedToolsRef.current.length === 0) {
      setSelectedTools(PROJECT_FILE_TOOLS);
      autoArmedRef.current = true;
    }
    markSetupChanged(); // the folder + the tools ride this conversation's setup
    const copies = new Map(res.files.map((c) => [c.source, c]));
    return files.map((f) => {
      const c = copies.get(f.path);
      return c ? { name: c.name, path: c.path, bytes: f.bytes } : f;
    });
  }

  // Stable handle for the once-registered window drag listeners below.
  const addFilesRef = useRef(addFiles);
  addFilesRef.current = addFiles;

  /**
   * Next leaps 36-b: A QUICK ASK'S FILES GO WITH ITS WORDS. The desktop's main
   * process read and uploaded what the box's presses added (desktop/main.js
   * quickAttach) and hands over the paths with the words, once
   * (lib/chatAsk.takeQuickAskTurn). They are attached exactly as a file added
   * here is: placed in the chat's folder (placeInWorkfolder), then the send
   * is queued behind them, so it fires from the effect above with the
   * attachments committed, and the turn carries them as `attachments`
   * (files, data, read as any attachment is; never inside the words). Words
   * alone send at once, as before. Offline, the words and the chips stay in
   * the box: nothing the user chose is lost.
   */
  async function sendQuickTurn(turn: QuickAskTurn) {
    if (!turn.text) return;
    if (!turn.attachments.length) {
      sendRef.current(turn.text);
      return;
    }
    const convGen = convGenRef.current;
    composer.setText(turn.text);
    queuedSendRef.current = true;
    uploadCountRef.current += 1;
    setUploading(true);
    uploadingRef.current = true;
    try {
      const files: UploadedFile[] = turn.attachments.slice(0, MAX_ATTACHMENTS);
      let placed: UploadedFile[];
      try {
        placed = await placeInWorkfolder(files);
      } catch (e) {
        // Offline (placeInWorkfolder's one throw): the chips wait in the box
        // with the words; the send waits for the user.
        if (convGen === convGenRef.current) {
          queuedSendRef.current = false;
          if (e instanceof ApiError && e.status === 0) setOffline(true);
        }
        placed = files;
      }
      if (convGen !== convGenRef.current) {
        return;
      }
      setAttachments((prev) => [...prev, ...placed].slice(0, MAX_ATTACHMENTS));
    } finally {
      if (convGen === convGenRef.current) {
        uploadCountRef.current = Math.max(0, uploadCountRef.current - 1);
        if (uploadCountRef.current === 0) {
          uploadingRef.current = false;
          setUploading(false);
        }
      }
    }
  }
  const sendQuickTurnRef = useRef(sendQuickTurn);
  sendQuickTurnRef.current = sendQuickTurn;

  function onPickFiles(e: React.ChangeEvent<HTMLInputElement>) {
    const files = e.target.files ? Array.from(e.target.files) : [];
    e.target.value = ""; // allow re-selecting the same file
    if (files.length) void addFiles(files);
  }

  function removeAttachment(index: number) {
    setAttachments((prev) => prev.filter((_, i) => i !== index));
  }

  // Full-page drag-and-drop: dragging files anywhere over the page lights up the
  // chat card with an accent ring; dropping uploads them. Registered on window so
  // the browser never navigates away to the dropped file.
  useEffect(() => {
    let depth = 0; // dragenter/dragleave fire per element — track nesting
    // v1.406.0 part 7 review: never attached while the Code view is on
    // screen — the guards below (dragenter, drop) return before this chat
    // acts, but only AFTER preventDefault (v1.406.0 part 1 review), so a file
    // dropped anywhere on the Code view never makes the browser open it.
    const hasFiles = (e: DragEvent) => Array.from(e.dataTransfer?.types ?? []).includes("Files");
    const onDragEnter = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      // v1.406.0 review: behind the Code view the chat is hidden — a file
      // dropped on a coding session (or anywhere on that view) is not an
      // attachment of this chat. Still prevented, so the browser never
      // navigates away to the dropped file.
      if (surfaceHiddenRef.current) return;
      depth += 1;
      setDragging(true);
    };
    const onDragOver = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
    };
    const onDragLeave = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      depth = Math.max(0, depth - 1);
      if (depth === 0) setDragging(false);
    };
    const onDrop = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth = 0;
      setDragging(false);
      if (surfaceHiddenRef.current) return;
      const files = e.dataTransfer?.files;
      if (files && files.length) void addFilesRef.current(Array.from(files));
    };
    window.addEventListener("dragenter", onDragEnter);
    window.addEventListener("dragover", onDragOver);
    window.addEventListener("dragleave", onDragLeave);
    window.addEventListener("drop", onDrop);
    return () => {
      window.removeEventListener("dragenter", onDragEnter);
      window.removeEventListener("dragover", onDragOver);
      window.removeEventListener("dragleave", onDragLeave);
      window.removeEventListener("drop", onDrop);
    };
  }, []);

  // ------------------------------------------------- skills & tools (chat mode)

  // The "/" token the caret is sitting in, or null. Until v1.105.0 this was
  // `input.startsWith("/")`, so a skill could only be invoked when "/" was the
  // FIRST character of an empty composer — you could not write the prompt you
  // wanted and then reach for a skill part-way through it.
  //
  // The "/" must open a word: preceded by start-of-text or whitespace, and the
  // token itself carries no further "/". That is what keeps ordinary typing
  // from flickering a dropdown — `http://x`, `C:/Users`, `and/or` and `24/7`
  // are all rejected because their "/" follows a non-space character.
  //
  // Available in BOTH modes since v1.104.0 (it was gated to chat, so in Agent
  // mode "/" silently did nothing). The modes APPLY the skill differently, see
  // sendAgent: chat injects the playbook server-side, an agent has skill_load.
  // The "/" and "@" token rules, the skill/agent match lists and the caret
  // they key off all moved into the composer components (v1.250.0, S-05):
  // ComposerInput, SlashPicker and AtPicker each derive them from the store, so
  // deriving them HERE would re-render the whole page on every keystroke for
  // values only those three subtrees ever read. The rule itself is unchanged —
  // "/" must open a word, which is what keeps `http://x`, `C:/Users`, `and/or`
  // and `24/7` from flickering a dropdown (v1.105.0).

  /** Mentions in the composer that resolve to a REAL agent — the send path
   *  routes to the panel only when at least one does, so "@ 9am" or an email
   *  address never diverts a normal message. Called with the text being sent
   *  (a function, not a memo: watching the text is what we just stopped). */
  const liveMentionsIn = useCallback(
    (text: string) => {
      const known = new Set((mentionable ?? []).map((a) => a.mention.toLowerCase()));
      const found = text.match(/(?<![A-Za-z0-9._-])@([A-Za-z0-9][A-Za-z0-9._-]*)/g) ?? [];
      return found
        .map((t) => t.slice(1).replace(/[._-]+$/, "").toLowerCase())
        .filter((t) => known.has(t));
    },
    [mentionable],
  );

  const toolMatches = useMemo(() => {
    const list = toolCatalog ?? [];
    const q = toolQuery.trim().toLowerCase();
    if (!q) return list;
    return list.filter(
      (t) =>
        t.name.toLowerCase().includes(q) ||
        (t.description || "").toLowerCase().includes(q),
    );
  }, [toolCatalog, toolQuery]);

  // The capped, visible matches bucketed into ordered categories for the "+"
  // menu's collapsible groups (empty categories are dropped). Custom script
  // tools are placed ahead of TOOL_LIST_CAP so they never get hidden behind
  // the 100-tool cap.
  const toolGroups = useMemo(() => groupChatTools(toolMatches, TOOL_LIST_CAP), [toolMatches]);
  const customScriptTools = useMemo(
    () => toolGroups.find((g) => g.cat === "custom")?.tools ?? [],
    [toolGroups],
  );

  function toggleCat(cat: string) {
    setCollapsedCats((prev) => {
      const next = new Set(prev);
      if (next.has(cat)) next.delete(cat);
      else next.add(cat);
      return next;
    });
  }

  // The mentionable-agent catalog. Fetched ONCE up front rather than lazily on
  // the first "@", because `liveMentions` needs it to decide whether a typed
  // mention is real — a message sent before the catalog arrived would silently
  // route to normal chat instead of the panel.
  // FE-P1-7: seed from apiCache on repeat visits, then revalidate live.
  useEffect(() => {
    let cancelled = false;
    const cached = cachedGet<{ agents: MentionableAgent[] }>("/agents/mentionable");
    if (cached?.agents) setMentionable(cached.agents);
    get<{ agents: MentionableAgent[] }>("/agents/mentionable")
      .then((d) => {
        cacheSet("/agents/mentionable", d);
        if (!cancelled) setMentionable(d.agents ?? []);
      })
      .catch(() => {
        if (!cancelled && !cached?.agents) setMentionable([]); // "@" just types a literal "@"
      });
    return () => {
      cancelled = true;
    };
  }, []);

  /** Lazily fetch the skill catalog (the "+" Skills flyout + the "/" picker). */
  function ensureSkills() {
    if (skillsFetchedRef.current) return;
    skillsFetchedRef.current = true;
    get<{ skills: SkillOption[] }>("/skills")
      .then((d) => setSkills(slashSkills(d.skills)))
      .catch(() => {
        skillsFetchedRef.current = false; // a later open retries
        setSkills([]);
      });
  }

  /** Lazily fetch the saved workflow defs (the "+" Run-a-workflow flyout,
   *  v1.170.0). Fetch once, retry on the next open. A FAILED fetch sets the
   *  "error" sentinel, never [] — the empty state is a positive factual claim
   *  ("you have none") the daemon never made. */
  function ensureWorkflows() {
    if (workflowsFetchedRef.current) return;
    workflowsFetchedRef.current = true;
    get<{ workflows: { name: string; description?: string }[] }>("/workflows")
      .then((d) => setSavedWorkflows(d.workflows ?? []))
      .catch(() => {
        workflowsFetchedRef.current = false; // a later open retries
        setSavedWorkflows("error");
      });
  }

  /** Start a SAVED workflow from the "+" menu (v1.170.0). NAME-ONLY body
   *  (contract 1): the daemon resolves the stored steps AND the project pin
   *  server-side — sending steps here would silently strip the pin. The run
   *  lands in the thread as a local card row carrying the live chip, and on a
   *  USER-owned thread it persists like any other message so the chip survives
   *  navigation (its run-record poll settles the final truth on reload). On a
   *  daemon-owned MESSAGING thread it could NOT persist (queueSave no-ops and
   *  refetchCommThread is replace-only), so the entry point is disabled there
   *  and this refuses defensively rather than launch a run nothing watches. */
  async function runSavedWorkflow(name: string) {
    setToolsOpen(false);
    setPlusSub(null);
    setNotice(null);
    if (commMetaRef.current) {
      setNotice(
        "A run card can't be kept in a messaging conversation. Run it from the Workflows page instead.",
      );
      return;
    }
    try {
      const rec = await post<WorkflowRun>("/workflows/run", { name });
      const runId = String(rec.id ?? "");
      if (!runId) throw new Error("the run record came back without an id");
      const next: ChatMessage[] = [
        ...messagesRef.current,
        {
          role: "assistant",
          content: `Started the “${name}” workflow. It runs here.`,
          workflowRun: { runId, name },
        },
      ];
      pinnedRef.current = true; // the new row scrolls into view
      setMessages(next);
      queueSave(next);
    } catch (e) {
      if (e instanceof ApiError && e.status === 0) setOffline(true);
      else setNotice(e instanceof ApiError ? e.message : String(e));
    }
  }

  // The "+" Connectors flyout: every ESTABLISHED connector (catalog + the
  // user's own MCP servers + memory sources/brains) gets an on/off toggle for
  // this conversation, plus a few not-yet-connected marketplace teasers so the
  // flyout always shows something connectable, never a dead end.
  const [connCatalog, setConnCatalog] = useState<ConnectorEntry[] | null>(null);
  const connCatalogFetchedRef = useRef(false);
  function ensureConnectorCatalog() {
    if (connCatalogFetchedRef.current) return;
    connCatalogFetchedRef.current = true;
    get<{
      connectors: {
        id: string;
        name: string;
        glyph?: string;
        connected?: boolean;
        status?: string;
        connect_via?: string;
        tools_loaded?: number;
        /** v1.356.0 (G78): a saved pack the user switched off (absent = on). */
        enabled?: boolean;
      }[];
    }>("/connectors")
      .then((d) =>
        setConnCatalog(
          (d.connectors ?? []).map((c) => ({
            id: c.id,
            name: c.name,
            glyph: c.glyph,
            // v1.356.0 integrate (G78): a switched-off app is not offered as
            // connected — turning it on for a chat would arm nothing.
            connected: (Boolean(c.connected) || c.status === "connected") && c.enabled !== false,
            connect_via: c.connect_via,
            tools_loaded: c.tools_loaded,
            off: c.enabled === false,
          })),
        ),
      )
      .catch(() => {
        connCatalogFetchedRef.current = false; // a later open retries
        setConnCatalog([]);
      });
  }
  const connectedConnectors = useMemo(
    () => (connCatalog ?? []).filter((c) => c.connected),
    [connCatalog],
  );
  const marketplaceTeasers = useMemo(
    () => (connCatalog ?? []).filter((c) => !c.connected && !c.off).slice(0, 3),
    [connCatalog],
  );
  /** v1.357.0 integrate (wave-6 follow-up): an app THIS chat has on that the
   *  user has since switched off. It stays in the list as an Off row that
   *  says why (it arms nothing: the daemon skips an id with no loaded
   *  tools), never silently dropped; it stays in the chat's saved set, so
   *  turning the app back on brings it back here too. */
  const savedOffConnectors = useMemo(
    () => (connCatalog ?? []).filter((c) => c.off && selectedConnectors.includes(c.id)),
    [connCatalog, selectedConnectors],
  );

  /** Lazily fetch + cache the skill catalog the first time "/" opens the
   *  picker. v1.250.0 (S-05): a CALLBACK rather than an effect on
   *  `slashActive`, because the page no longer watches the composer's text —
   *  the textarea and the picker both call it when the token opens, and the
   *  ref makes the second call a no-op. */
  /** v1.324.0: the apps' prompts / resources, re-read at most once a minute
   *  (the daemon caches each app's list for as long). A failure lists none. */
  const loadPackPrompts = useCallback(() => {
    const now = Date.now();
    if (now - packListsAtRef.current.prompts < 60_000) return;
    packListsAtRef.current.prompts = now;
    fetchPackPrompts()
      .then((d) => setPackPrompts(d.prompts))
      .catch(() => setPackPrompts([]));
  }, []);
  const loadPackResources = useCallback(() => {
    const now = Date.now();
    if (now - packListsAtRef.current.resources < 60_000) return;
    packListsAtRef.current.resources = now;
    fetchPackResources()
      .then((d) => setPackResources(d.resources))
      .catch(() => setPackResources([]));
  }, []);
  const onSlashOpened = useCallback(() => {
    loadSkillsOnce();
    loadPackPrompts();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loadPackPrompts]);
  const pickAppResource = useCallback((r: PackResource) => {
    setAppResources((cur) =>
      cur.some((x) => x.pack === r.pack && x.uri === r.uri) || cur.length >= 8
        ? cur
        : [...cur, r],
    );
  }, []);
  // v1.328.0: "@" → a saved chat. At most CHAT_REFS_MAX; a pick past that is
  // refused with the quiet note, the chips unchanged.
  const pickChatRef = useCallback(
    (c: ChatRefPick) => {
      const { next, full } = addChatRef(chatRefsRef.current, c);
      if (full) {
        setChatRefNote(CHAT_REFS_FULL_NOTE);
        return;
      }
      setChatRefNote("");
      if (next !== chatRefsRef.current) setChatRefs(next);
    },
    [setChatRefs],
  );
  // v1.329.0: "@" → a file or folder in the project. A FILE joins the
  // attachments exactly as "+ Attach" leaves an upload (same chip, same
  // `attachments` request field; the daemon reads the absolute path through
  // its file policy). A FOLDER becomes the working folder exactly as
  // "+ Choose a working folder" does (`workspace_dir`).
  const pickFolderRef = useRef<(path: string) => void>(() => {});
  const pickProjectEntry = useCallback((e: ProjectEntry) => {
    if (e.kind === "folder") {
      pickFolderRef.current(e.path);
      return;
    }
    const cur = attachmentsRef.current;
    if (cur.some((a) => a.path === e.path)) return;
    if (cur.length >= MAX_ATTACHMENTS) {
      setNotice(`Up to ${MAX_ATTACHMENTS} files per message.`);
      return;
    }
    setNotice(null);
    setAttachments((prev) =>
      prev.some((a) => a.path === e.path) || prev.length >= MAX_ATTACHMENTS
        ? prev
        : [...prev, { name: e.name, path: e.path, bytes: e.size ?? 0 }],
    );
  }, []);
  pickFolderRef.current = chooseWorkspace;
  // v1.329.0: the "@" menu's Files section searches the ACTIVE project's
  // folder; no project (or its folder missing) = no section.
  const atFilesRoot =
    activeProject && activeProject.root && activeProject.root_exists !== false
      ? activeProject.root
      : null;
  const attachedPaths = useMemo(() => attachments.map((a) => a.path), [attachments]);
  // v1.329.0: the working folder is a folder INSIDE the project (not its own
  // folder): the composer card says so (`working-folder-chip`).
  const projectSubfolder =
    atFilesRoot && workspaceDir && workfolder === null && !sameFolderPath(workspaceDir, atFilesRoot)
      ? workspaceDir
      : null;
  // v1.443.0: the folder chip. Its × goes to "No folder" only outside a
  // project (inside one the project's folder is the folder; the working-folder
  // chip's × goes back to it). The daemon's words are shown only while they
  // are about the folder on screen.
  const folderClearable = Boolean(workspaceDir) && !activeProject;
  const shownFolderProblem =
    folderProblem && workspaceDir && sameFolderPath(folderProblem.path, workspaceDir)
      ? folderProblem.problem
      : null;
  const folderChipTitle = chatFolderTitle(workspaceDir, activeProject?.name ?? null);
  // v1.329.0: which project a saved chat belongs to, for the "@" row's quiet
  // second part: what the daemon said on the row, else what the chat list
  // here knows; the name from the project list. Unknown = null (the row then
  // shows the day instead).
  const chatProjectName = useCallback(
    (c: ChatRefPick): string | null => {
      let pid: string | null | undefined = c.projectId;
      if (pid === undefined) {
        const t = threads.find((x) => x.id === c.id) ?? archivedThreads.find((x) => x.id === c.id);
        pid = t ? (t.project_id ?? null) : undefined;
      }
      if (!pid) return null;
      return projects.find((p) => p.id === pid)?.name ?? null;
    },
    [threads, archivedThreads, projects],
  );

  const loadSkillsOnce = useCallback(() => {
    if (skillsFetchedRef.current) return;
    skillsFetchedRef.current = true;
    get<{ skills: SkillOption[] }>("/skills")
      .then((d) => setSkills(slashSkills(d.skills)))
      .catch(() => {
        skillsFetchedRef.current = false; // a later "/" retries
        setSkills([]);
      });
  }, []);

  // Lazily fetch + cache the tool registry the first time the "+" menu opens,
  // and refresh whenever custom tools are reloaded on Plug-ins.
  const [toolsReloadSeq, setToolsReloadSeq] = useState(0);
  useEffect(() => {
    if (typeof window === "undefined") return;
    const onReloaded = () => {
      toolsFetchedRef.current = false;
      setToolsReloadSeq((n) => n + 1);
    };
    window.addEventListener(CUSTOM_TOOLS_RELOADED_EVENT, onReloaded);
    return () => window.removeEventListener(CUSTOM_TOOLS_RELOADED_EVENT, onReloaded);
  }, []);
  useEffect(() => {
    if ((!toolsOpen && !toolMenuOpen) || toolsFetchedRef.current) return;
    toolsFetchedRef.current = true;
    setToolsError(null);
    get<{ tools: ToolOption[] }>("/tools")
      .then((d) => setToolCatalog(d.tools ?? []))
      .catch((e) => {
        toolsFetchedRef.current = false; // reopening retries
        setToolsError(e instanceof ApiError ? e.message : String(e));
      });
  }, [toolsOpen, toolMenuOpen, toolsReloadSeq]);

  // Keeping the highlighted skill row pinned to the top as the query changes
  // moved into SlashPicker (v1.250.0, S-05) — it is the only thing that reads
  // the query, and watching it here re-rendered the page on every keystroke.

  // Close the "+" popover on any outside click.
  useEffect(() => {
    if (!toolsOpen) return;
    const onDown = (e: MouseEvent) => {
      if (!toolsPopRef.current?.contains(e.target as Node)) setToolsOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [toolsOpen]);

  // Close the composer project quick-toggle on any outside click.
  useEffect(() => {
    if (!projMenuOpen) return;
    const onDown = (e: MouseEvent) => {
      if (!projPopRef.current?.contains(e.target as Node)) setProjMenuOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [projMenuOpen]);

  // Close the composer's tools menu on any outside click (v1.326.0).
  useEffect(() => {
    if (!toolMenuOpen) return;
    const onDown = (e: MouseEvent) => {
      if (!toolMenuRef.current?.contains(e.target as Node)) setToolMenuOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [toolMenuOpen]);

  // v1.450.0 (Wave D, item 38): Escape closes the composer's own menus — the
  // "+" menu, the tools chip's menu and the project menu (the "@", "/", model
  // and permission menus close on Escape themselves). Caught first (capture)
  // and kept there, so the same Escape never also stops a running reply.
  // AN review: two Escapes this must never take. The chat kept behind the
  // Code view (surfaceHidden) never answers a window key — its open menu
  // swallowed the Escape that stops a coding session's reply. And while a
  // question has taken the composer's place (askInDock) the menus are hidden
  // with it: they close, but the Escape goes on to decline the card.
  const askInDockRef = useRef(false);
  useEffect(() => {
    if (!toolsOpen && !toolMenuOpen && !projMenuOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.isComposing) return;
      if (hasOpenModal()) return;
      if (surfaceHiddenRef.current) return;
      const active = document.activeElement;
      const inPlus = Boolean(toolsOpen && active && toolsPopRef.current?.contains(active));
      const inTools = Boolean(toolMenuOpen && active && toolMenuRef.current?.contains(active));
      setToolsOpen(false);
      setToolMenuOpen(false);
      setProjMenuOpen(false);
      if (askInDockRef.current) return;
      e.preventDefault();
      e.stopPropagation();
      if (inPlus) plusBtnRef.current?.focus();
      else if (inTools) toolMenuRef.current?.querySelector<HTMLButtonElement>('[data-testid="composer-tools"]')?.focus();
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [toolsOpen, toolMenuOpen, projMenuOpen]);

  /** Arrow / Home / End focus movement inside composer popover menus. */
  function onComposerMenuKeyDown(e: React.KeyboardEvent<HTMLDivElement>) {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Home" && e.key !== "End") return;
    const items = Array.from(
      e.currentTarget.querySelectorAll<HTMLElement>("button:not(:disabled), a[href]"),
    );
    if (items.length === 0) return;
    e.preventDefault();
    const idx = items.indexOf(document.activeElement as HTMLElement);
    const next =
      e.key === "Home"
        ? 0
        : e.key === "End"
          ? items.length - 1
          : e.key === "ArrowDown"
            ? idx < 0
              ? 0
              : (idx + 1) % items.length
            : idx <= 0
              ? items.length - 1
              : idx - 1;
    items[next]?.focus();
  }

  function toggleTool(name: string) {
    setSelectedTools((prev) =>
      prev.includes(name)
        ? prev.filter((n) => n !== name)
        : prev.length >= MAX_TOOLS
          ? prev // at the cap — the row is disabled anyway
          : [...prev, name],
    );
    markSetupChanged();
  }

  function disarmTool(name: string) {
    setSelectedTools((prev) => prev.filter((n) => n !== name));
    markSetupChanged();
  }

  // WEB QUICK-TOGGLE: one click arms/disarms the web_search + web_fetch pair
  // (they ride the same `tools` mechanism as the "+" menu). Pressed only when
  // BOTH are armed; arming needs room for the pair inside the MAX_TOOLS cap.
  const webArmed = WEB_TOOLS.every((n) => selectedTools.includes(n));
  const webRoom =
    selectedTools.filter((n) => !WEB_TOOLS.includes(n)).length + WEB_TOOLS.length <=
    MAX_TOOLS;
  // v1.326.0: the tools armed by hand, web research apart (it has its own
  // chip), and the composer's tools chip words.
  const armedTools = selectedTools.filter((n) => !WEB_TOOLS.includes(n));
  const toolsChip = toolsChipWords(autoTools, armedTools.length);

  function toggleWeb() {
    setSelectedTools((prev) => {
      const others = prev.filter((n) => !WEB_TOOLS.includes(n));
      if (WEB_TOOLS.every((n) => prev.includes(n))) return others; // disarm both
      if (others.length + WEB_TOOLS.length > MAX_TOOLS) return prev; // no room
      return [...others, ...WEB_TOOLS];
    });
    markSetupChanged();
  }

  /** Toggle a connector for this conversation (the "+" Connectors flyout).
   *  Counts as a thread-setup edit so the choice persists with the thread. */
  function toggleConnector(id: string) {
    setSelectedConnectors((prev) => {
      if (prev.includes(id)) return prev.filter((c) => c !== id);
      if (prev.length >= MAX_CONNECTORS) return prev; // at the cap
      return [...prev, id];
    });
    markSetupChanged();
  }

  /** v1.351.0 (G15): an app connected FROM this chat is ON in this chat —
   *  the same Tools › Connections switch, only ever turned on (never off),
   *  saved with the thread setup like a toggle. Called when an app's card is
   *  saved and when a turn's `app_connect` succeeded (an app that was
   *  already connected: the tool says "It is on for this chat now"). */
  function turnOnConnectors(ids: string[]) {
    const want = ids.filter(Boolean);
    if (want.length === 0) return;
    setSelectedConnectors((prev) => withConnectors(prev, want, MAX_CONNECTORS));
    markSetupChanged();
  }

  /** AUTO TOOLS toggle — a persisted preference, not thread setup. */
  function toggleAutoTools() {
    // v1.433.0: read the value this render shows (never inside the state
    // updater — the press also saves this device's row, a side effect).
    const next = !autoTools;
    setAutoTools(next);
    try {
      window.localStorage.setItem(AUTO_TOOLS_KEY, next ? "1" : "0");
    } catch {
      /* ignore */
    }
    void writeDeviceSetting(DEVICE_AUTO_TOOLS_KEY, next);
  }

  /** The page's half of picking a skill: arm the chip and persist it with the
   *  thread. The TEXT half — splice out ONLY the "/token" being typed, keep the
   *  rest of the message, place the caret — is `applySkillPick`, which both
   *  the dropdown's click and the textarea's Enter call (v1.250.0, S-05). */
  function pickSkill(name: string) {
    setActiveSkill(name);
    markSetupChanged();
  }

  // ---------------------------------------------------------- agent-mode machinery

  // Human-readable steps for the current agent turn, newest-first. Only events
  // after the turn boundary and tagged with this session's id count; consecutive
  // duplicates are collapsed so "Working…, Working…" reads as one line.
  const progress = useMemo(() => {
    if (!awaitingId) return [] as string[];
    const boundary = sinceRef.current;
    const out: string[] = [];
    for (const e of events) {
      if (e.id === boundary) break; // reached events from before this turn
      if (e.session_id !== awaitingId) continue;
      const label = stepLabel(e);
      if (!label) continue;
      if (out.length && out[out.length - 1] === label) continue;
      out.push(label);
    }
    return out;
  }, [events, awaitingId]);

  // v1.350.0 (lane C1): the run's PLAN, when it makes one (the decomposed
  // lane), as a checklist that ticks off in the helper-agent row. Folded
  // from the same events after the same turn boundary, on top of what was
  // already known (so a plan.created that left the 150-event window stays);
  // a reopened chat waiting on a run reads the daemon's copy once (eager),
  // and so does a step or phase speaking of a plan the events never showed.
  // It changes only when a step starts or ends, never per token (S-03).
  // finalize reads it through the ref to save the plan as it ended.
  // (`resumedSessionRef` names only a wait openThread resumed: opening a
  // thread clears `sessionId`, so no later turn here continues that session.)
  const livePlan = useLivePlan({
    session: awaitingId,
    events,
    boundary: sinceRef.current,
    eager: awaitingId !== null && resumedSessionRef.current === awaitingId,
    hint: runStream.phase?.detail ?? null,
  });
  const livePlanRef = useRef<{ session: string | null; plan: PlanView | null }>({ session: null, plan: null });
  livePlanRef.current = { session: awaitingId, plan: livePlan };

  // Keep the newest message (or the live working bubble) in view — but ONLY when
  // the reader is pinned near the bottom, so scrolling up to re-read isn't yanked
  // back down on the next token. During a live stream scroll INSTANTLY (a smooth
  // animation queued per token never settles and reads as jitter).
  useEffect(() => {
    // v1.315.0 (jump-pill-on-empty-state): the empty state has no latest
    // message. It opens at its TOP — the lead line and the "Connect a model"
    // card first — instead of being scrolled to its bottom, and the reader is
    // re-pinned so the first message of the conversation still follows.
    if (messages.length === 0 && !busy) {
      pinnedRef.current = true;
      setShowJump(false);
      const el = scrollRef.current;
      if (el) el.scrollTop = 0;
      return;
    }
    if (!pinnedRef.current) return;
    const opening = openingRef.current;
    openingRef.current = false;
    scrollToLatest(bottomRef.current, busy || opening ? "auto" : "smooth");
    // v1.257.0 (S-02): `runStream.text` is deliberately NOT a dependency any
    // more. It used to be, and because scrollIntoView walks every scrollable
    // ancestor, each agent token cost a whole page render plus a synchronous
    // layout. <AgentLiveText> reports its growth through scrollLiveIntoView
    // instead; listing the text here again would restore both costs.
  }, [messages, awaitingId, chatBusy, progress.length, busy]);

  // v1.250.0 (S-03): the streamed reply no longer re-renders this page, so its
  // growth cannot be an effect dependency — <LiveReply> calls this after each
  // frame's flush instead, which is the same "scroll once the text grew" rule
  // in the same pinned-only, instant-while-streaming shape.
  const busyRef = useRef(busy);
  busyRef.current = busy;
  // Third plan CS1: an opened chat's reply the daemon is still running, met
  // while this page was busy (it follows one reply at a time). It is followed
  // as soon as the page is free — never offered as Retry.
  const heldRejoinRef = useRef<{ gen: number; threadId: string; msgs: ChatMessage[]; turnId: string } | null>(null);
  useEffect(() => {
    const held = heldRejoinRef.current;
    if (!held || busy) return;
    heldRejoinRef.current = null;
    if (chatGenRef.current !== held.gen || saveTargetRef.current.id !== held.threadId) return;
    // Still the same unanswered question (nothing was sent meanwhile).
    if (messagesRef.current[messagesRef.current.length - 1] !== held.msgs[held.msgs.length - 1]) return;
    if (sendingRef.current) return;
    setNotice((n) => (n === STILL_ANSWERING_WORDS ? null : n));
    sendingRef.current = true;
    void completeChat(held.msgs, attachmentsOf(held.msgs[held.msgs.length - 1]), { rejoin: held.turnId });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [busy]);
  // A3 review (v1.448.0): the LATEST `send`. A handler a card captured at
  // its last render (an approval card is drawn only while a turn runs)
  // closes over that render's `busy` — true — so calling its `send` once the
  // turn has ended returned silently and the words were LOST. Anything that
  // may run after the render that made it sends through this ref.
  const sendRef = useRef<(text: string) => void>(() => {});
  sendRef.current = send;
  const scrollLiveIntoView = useCallback(() => {
    if (!pinnedRef.current) return;
    scrollToLatest(bottomRef.current, busyRef.current ? "auto" : "smooth");
  }, []);

  // Track the reader's pin state; releasing the pin surfaces a "Jump to latest"
  // pill instead of fighting them for the scroll position.
  const lastScrollRef = useRef({ top: 0, height: 0 });
  function onThreadScroll() {
    const el = scrollRef.current;
    if (!el) return;
    const top = el.scrollTop;
    const height = el.scrollHeight;
    const last = lastScrollRef.current;
    const movedDown = top > last.top;
    const grew = height > last.height;
    lastScrollRef.current = { top, height };
    // v1.315.0: scrolling the empty state is reading it, not leaving a
    // conversation behind — there is nothing below to jump to.
    if (messages.length === 0 && !busy) return;
    const nearBottom = height - top - el.clientHeight < 80;
    const wasPinned = pinnedRef.current;
    // 15-a review 4: rows going in under a reader who follows the newest
    // message never unpin them. Looked at in a browser (headless Edge, a
    // production build, a model streaming word by word): when a reply ended
    // in a chat taller than the window, the finished reply's rows went in and
    // the scroll moved DOWN with them but landed 116-139 px short of the new
    // bottom, so this handler read "the reader left", showed "Jump to latest"
    // over a reply nobody scrolled away from and stopped following: the
    // reply's end (and its "From memory" line) sat under the message box. A
    // reader leaves the bottom UPWARD, and a scroll with no new rows (the
    // pill's own glide) is read as before. So finish the move instead.
    if (wasPinned && !nearBottom && movedDown && grew) {
      scrollToLatest(bottomRef.current, "auto");
      return;
    }
    pinnedRef.current = nearBottom;
    setShowJump((prev) => (prev === !nearBottom ? prev : !nearBottom));
    // 48-a: the "Earlier messages" line was already in view while the reader
    // followed the newest message (a chat only a little taller than the
    // window): its observer reported then, and was rightly ignored, and
    // scrolling up does not report again. Leaving the bottom is the reach.
    if (wasPinned && !nearBottom && olderInViewRef.current) onOlderReach();
  }

  // A chart or table that finishes laying out after the scroll grows the
  // transcript under a reader who is following it: keep them at the bottom
  // (never one who scrolled up, and never over the empty state). It scrolls to
  // the same sentinel as every other bottom scroll here (`scrollToLatest`):
  // two different bottoms made a streaming reply bounce on every line.
  useRepinOnGrowth(
    scrollRef,
    bottomRef,
    () => pinnedRef.current && !(messagesRef.current.length === 0 && !busyRef.current),
  );

  // 48-a: an earlier page went in above the reader. Before the browser
  // paints, move the scroll by exactly what their row moved, so the row they
  // were reading stays where it was on screen (zero when the browser's own
  // scroll anchoring already kept it there). The reader stays unpinned: the
  // page must not pull them to the newest message.
  useLayoutEffect(() => {
    const place = olderPlaceRef.current;
    olderPlaceRef.current = null;
    const box = scrollRef.current;
    if (!place || !box) return;
    pinnedRef.current = false;
    const moved =
      place.el && place.el.isConnected
        ? place.el.getBoundingClientRect().top - place.top
        : box.scrollHeight - place.height;
    if (moved) box.scrollTop += moved;
  }, [older.loadedFrom]);

  // 48-c: a search result opened the chat AT a message: once its row is
  // drawn (an earlier one by its position, a live one by its index), bring
  // it to the middle of the view. The reader stays unpinned.
  useLayoutEffect(() => {
    const want = landScrollRef.current;
    const box = scrollRef.current;
    if (!want || !box) return;
    const s = olderRef.current;
    if (want.threadId !== s.threadId) {
      landScrollRef.current = null;
      return;
    }
    const anchor = box.querySelector(
      want.at < s.total ? `[data-older-seq="${want.at}"]` : `[data-msg-index="${want.at - s.total}"]`,
    );
    if (!anchor) return; // not drawn yet: the next render tries again
    landScrollRef.current = null;
    pinnedRef.current = false;
    // A row drawn as `contents` has no box of its own: its first child does.
    const el = anchor.getClientRects().length > 0 ? anchor : (anchor.firstElementChild ?? anchor);
    if (typeof el.scrollIntoView === "function") el.scrollIntoView({ block: "center" });
  }, [landed, older, messages]);

  function jumpToLatest() {
    pinnedRef.current = true;
    setShowJump(false);
    scrollToLatest(bottomRef.current, "smooth");
  }

  // The composer's auto-grow moved into ComposerInput with the text it keys
  // off (v1.250.0, S-05).

  // v1.349.0 (lane B2): when the run being waited on STARTED, by the session's
  // own clock (its `created_at`, read by finalize's poll below), so the
  // helper-agent row's clock counts the whole run, a resumed one included.
  // Written once per run (the setter hands back the same object on every
  // later poll, so no re-render), never per second: the row's clock ticks
  // itself. Keyed by the session, so a value never applies to another run.
  const [runSince, setRunSince] = useState<{ id: string; at: number } | null>(null);
  function noteRunStart(id: string, createdAt: unknown) {
    const at = stampMs(createdAt);
    if (at === null) return;
    setRunSince((prev) => (prev && prev.id === id && prev.at === at ? prev : { id, at }));
  }
  // v1.349.0 (lane B2): when the run ends, finalize SETTLES its hand-off
  // line into the helper-agent row (lib/agentRun settleHandOff): the
  // session's own start and end, and the ledger's step count (the run card's
  // own number), stamped on the hand-off message and saved with the thread.
  // On the daemon's path (its line already appended) the adopted array is
  // saved when a hand-off settled: that is not the race finalize avoids
  // there, because the daemon's line is already IN the array (nothing is
  // composed) and the save goes out under the stamp just adopted, so a later
  // write is refused and merged (CL3), never overwritten. A turn with no
  // hand-off message comes back as it was, and nothing extra is saved.

  // Fetch the finished session and turn it into the assistant's reply. Only acts
  // once the session has actually reached a terminal status (the `agent.completed`
  // event can land a beat before the session row flips), so a not-yet-done fetch
  // simply returns and lets the next event/poll retry.
  async function finalize(id: string) {
    if (finalizingRef.current) return;
    finalizingRef.current = true;
    try {
      // GET /sessions/{id} returns { session, transcript } — the session is
      // NESTED (unlike POST /sessions, which returns it flat). Read from the
      // wrapper, tolerating both shapes, so completion is actually detected
      // (reading a top-level `status` here always returned undefined => the
      // chat spun forever even though the session had finished).
      // v1.333.0: the SLIM read (`?transcript=0`, still nested, transcript
      // null) — this poll runs every 1.5 s and reads only the session row, so
      // the whole transcript no longer comes along on every tick.
      const res = await get<{ session?: SessionView } & Partial<SessionView>>(
        `/sessions/${encodeURIComponent(id)}?transcript=0`,
      );
      // The turn may have been torn down (Stop / New chat / thread switch)
      // while the fetch was airborne — never append into another conversation.
      if (awaitingIdRef.current !== id) return;
      const session = (res.session ?? (res as SessionView)) || ({} as SessionView);
      setOffline(false); // the daemon answered — clear any transient-blip banner
      const status = (session.status || "").toLowerCase();
      if (status !== "completed" && status !== "failed" && status !== "cancelled") {
        noteRunStart(id, session.created_at); // v1.349.0: the live row's clock
        return; // still running — leave the working bubble up; retry later
      }
      // v1.350.0 (lane C1): the plan the run worked through, as it ENDED,
      // saved on the hand-off with the rest of the stamp (settleHandOff on
      // both paths below), so a reopened chat shows it settled. The live
      // checklist when this window followed the run. The daemon's copy is
      // read (404 = no plan) when that cannot be trusted to be the end: a
      // reopened chat whose run finished while it was closed, or a checklist
      // with a step still open (this poll can see the run done a beat before
      // the last plan.step_completed event lands). Like every read here, the
      // user may leave while it is out.
      let plan = livePlanRef.current.session === id ? livePlanRef.current.plan : null;
      const planOpen = plan
        ? plan.steps.some((s) => s.state === "waiting" || s.state === "running")
        : resumedSessionRef.current === id;
      if (planOpen) {
        const fresh = await readSessionPlan(id); // never throws
        if (awaitingIdRef.current !== id) return; // left while the read was out
        if (fresh) plan = fresh;
      }
      const endedPlan = settlePlan(plan, status);
      // THE DAEMON MAY HAVE APPENDED THE REPLY ALREADY (v1.345.0): every
      // session door this page opens from chat carries `chat_thread_id`,
      // and the daemon's terminal path appends ONE line (the reply, its
      // files, its receipt) to that chat. So re-read the chat first: when
      // the session's line is there, show the server's array and skip the
      // compose + PUT below — a PUT would race the append (409 at best, a
      // doubled reply at worst). An older daemon that appended nothing, a
      // chat not yet saved, a messaging thread, or a failed read keeps the
      // composing path exactly as it was.
      const box = saveTargetRef.current;
      if (box.id && !box.daemon) {
        let t: ThreadDetail | null = null;
        try {
          t = await get<ThreadDetail>(`/chat/threads/${encodeURIComponent(box.id)}`);
        } catch {
          t = null; // compose as before
        }
        if (awaitingIdRef.current !== id) return; // left while the read was out
        if (t && !Array.isArray(t.messages)) t = null; // not a readable thread: compose
        const server = t ? adoptDaemonLines(t.messages) : [];
        const line = daemonLineFor(server, id);
        if (t && line) {
          // The wait is over: the mark on the question goes (as the compose
          // path strips it), and the server's array is what this window holds.
          // v1.349.0: its hand-off settles, saved (see above finalize).
          // v1.352.0 (G19): with how the run ended and what it did, read off
          // the daemon line's own receipt (the result it already carries).
          const settled = settleHandOff(server, id, session, line.runResult?.steps, endedPlan, line.runResult);
          const adopted = stripAwaiting(settled);
          adoptThread(t, box, { force: true, messages: adopted });
          if (settled !== server) queueSave(adopted, box);
          awaitingWhoRef.current = null;
          if (line.documents?.length) showDocPreview(line.documents);
          tts.speak(line.content, takeSpokenSession(id)); // no-op unless voice replies are on (37-b: or the talk key's run)
          awaitingIdRef.current = null;
          setAwaitingId(null);
          inputRef.current?.focus(); // type-ready for the next turn
          return;
        }
      }
      const summary = (session.summary || "").trim();
      // v1.352.0 (G16): a run the user STOPPED is not a failure, and the
      // words say which it was (agents/chat_delivery STOPPED_SENTENCE /
      // FAILED_SENTENCE are the same two sentences, pinned).
      const content =
        status === "completed"
          ? summary || "(no response)"
          : summary ||
            (status === "cancelled"
              ? "The agent was stopped before it finished."
              : "The agent could not finish this. Try again or open the run.");
      // WHAT ACTUALLY HAPPENED (v1.149.0). The message above is the model's own
      // account of the work; this is the LEDGER's. Fetched best-effort — a
      // result card is never worth losing the reply over — and attached to the
      // message so it survives a reload with the thread.
      let runResult: RunResult | undefined;
      try {
        const r = await get<RunResult>(`/sessions/${encodeURIComponent(id)}/result`);
        if (r?.found) runResult = r;
      } catch {
        /* no card; the reply still lands */
      }
      // v1.349.0 re-review: the user may have left (New chat, another chat,
      // Stop) while the LEDGER read was out, like the two reads above. The
      // compose below writes messagesRef — the conversation open NOW — so it
      // must not run: the reply would be minted into a chat it was never
      // asked in (or, after Stop, land a second ending under "Stopped.").
      // A chat that was LEFT still waits on the session (its saved last
      // bubble names it), so reopening that chat lands the reply there.
      if (awaitingIdRef.current !== id) return;
      // A hand-off's reply is the AGENT's, and says so (v1.284.0) — the same
      // chip a panel reply wears, so "who said this" reads the same either way.
      const who = awaitingWhoRef.current;
      awaitingWhoRef.current = null;
      // v1.349.0: the hand-off settles into its row (see above finalize).
      // v1.352.0 (G19): with how the run ended and what it did.
      const settled = settleHandOff(messagesRef.current, id, session, runResult?.steps, endedPlan, runResult);
      // Idea 30-c: the run's own words with their figures linked, as the line
      // Iron Jarvis delivers carries them (never a fixed sentence), and only
      // when they are the same words.
      const linked =
        summary &&
        runResult?.summary_linked &&
        withoutPlaceLinks(runResult.summary_linked) === withoutPlaceLinks(summary)
          ? runResult.summary_linked
          : content;
      const full: ChatMessage[] = [
        ...stripAwaiting(settled), // the wait is over (v1.226.0)
        {
          role: "assistant",
          content: linked,
          fromSession: id,
          ...(runResult ? { runResult } : {}),
          ...(who ? { panelWho: who } : {}),
        },
      ];
      setMessages(full);
      // A file an AGENT made deserves the same right-rail preview a chat turn's
      // file gets (v1.155.0). It never appeared before: `documents` was only
      // ever collected in the chat lane, so an escalated run — which is how
      // redaction and most real file work actually happens — produced a file
      // the user was told about in prose and had nowhere to click. The preview
      // also WINS the rail over the project panel, which is the point: a file
      // just created should not be hidden behind whatever the project shows.
      if (runResult?.documents?.length) showDocPreview(runResult.documents);
      tts.speak(content, takeSpokenSession(id)); // no-op unless voice replies are on (37-b: or the talk key's run)
      queueSave(full); // agent turns are conversations worth keeping too
      awaitingIdRef.current = null;
      setAwaitingId(null);
      inputRef.current?.focus(); // type-ready for the next turn
    } catch (e) {
      // v1.349.0 re-review: a read that failed after the user left belongs
      // to a wait that is already over. Its cleanup below (an error banner,
      // stripping and SAVING messagesRef, clearing the wait) would land on
      // the conversation open now and end ITS wait, not this one's.
      if (awaitingIdRef.current !== id) return;
      if (e instanceof ApiError && e.status === 0) {
        // Transient network blip — keep the turn alive and let the 1.5s poll
        // retry, so a reply that already completed server-side isn't dropped.
        setOffline(true);
        return;
      }
      if (
        e instanceof ApiError &&
        e.status === 404 &&
        resumedSessionRef.current === id
      ) {
        // A RESUMED wait whose session record is gone (pruned since the
        // thread was saved; v1.226.0): merely opening the thread must not
        // shout "no such session". Strip the mark quietly and save it so the
        // next open doesn't ask again.
        const kept = stripAwaiting(messagesRef.current);
        setMessages(kept);
        queueSave(kept);
        awaitingIdRef.current = null;
        setAwaitingId(null);
        return;
      }
      // Hard failure: surface it and stop waiting so the turn doesn't hang forever.
      setError(e instanceof ApiError ? e.message : String(e));
      awaitingWhoRef.current = null;
      // The typed message still survives navigation — minus the wait mark
      // (v1.226.0), or a reopen would resume a wait that already failed.
      const kept = stripAwaiting(messagesRef.current);
      setMessages(kept);
      queueSave(kept);
      awaitingIdRef.current = null;
      setAwaitingId(null);
    } finally {
      finalizingRef.current = false;
    }
  }

  // PRIMARY completion signal: watch the live event stream for this session's
  // `agent.completed`. Scan only events newer than the turn boundary.
  useEffect(() => {
    if (!awaitingId) return;
    const boundary = sinceRef.current;
    for (const e of events) {
      if (e.id === boundary) break;
      if (e.session_id === awaitingId && e.type === "agent.completed") {
        void finalize(awaitingId);
        break;
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [events, awaitingId]);

  // MID-RUN APPROVALS (v1.189.0): a PAUSED escalated run's ask renders HERE —
  // under the turn the user is actually watching — via approval.requested/
  // approval.resolved events tagged with this session's id. The measured
  // failure: the run's shell asks died on the headless resolver and the only
  // visible artifact was a capability proposal on the Tools page. Same card,
  // same POST /chat/approvals/{id} route as chat's own mid-turn ask — the
  // registry is shared platform-side, so one answer path serves both pauses.
  //
  // ONE CARD PER PENDING ASK (v1.227.0, A1). The runtime asks in PARALLEL
  // batches — the measured job published 4-5 `approval.requested` in the same
  // microsecond — and the old single-slot state kept only the newest: the
  // user answered one card, the rest stayed pending invisibly, and 300 s
  // later each expired as "denied by the clock". The pending set is FOLDED
  // from the events (newest-first, so a resolve is always seen before the
  // request it closes): every request for this session whose id has no
  // later resolve is a card, oldest first, and answering one leaves the
  // others exactly where they were.
  const askFold = useMemo(() => {
    const resolved = new Set<string>();
    const asks = new Map<string, SessionAsk>();
    if (!awaitingId) return { asks: [] as SessionAsk[], resolved };
    const boundary = sinceRef.current;
    for (const e of events) {
      if (e.id === boundary) break;
      if (e.session_id !== awaitingId) continue;
      if (e.type === "approval.resolved") {
        resolved.add(String(e.payload?.approval_id ?? ""));
        continue;
      }
      if (e.type === "approval.requested") {
        const id = String(e.payload?.approval_id ?? "");
        if (!id || resolved.has(id) || asks.has(id)) continue;
        const p = (e.payload ?? {}) as Record<string, unknown>;
        asks.set(id, {
          id,
          tool: String(e.payload?.tool ?? ""),
          args: (e.payload?.args ?? undefined) as
            | Record<string, unknown>
            | undefined,
          ...(typeof p.count === "number" && p.count > 1 ? { count: p.count } : {}),
          ...(Array.isArray(p.examples)
            ? { examples: p.examples as Record<string, unknown>[] }
            : {}),
          ...(typeof p.timeout_s === "number" ? { timeoutS: p.timeout_s } : {}),
          // v1.350.0: the plan approval says `once_only` (approve or
          // decline, nothing wider): its card must not offer "Allow for
          // this conversation", which would arm a tool name that is not a
          // tool.
          ...(p.once_only === true ? { onceOnly: true } : {}),
          // v1.352.0 (G25): the undo line the chat's own card shows.
          ...(typeof p.reversible === "boolean" ? { reversible: p.reversible } : {}),
          // v1.455.0 (Wave F, item 13): why it asks and who (lib/askWhy).
          ...askWhyOf(p),
        });
      }
    }
    return { asks: Array.from(asks.values()).reverse(), resolved }; // oldest first
  }, [events, awaitingId]);

  // WITHOUT A LIVE EVENT (A10, v1.232.0): a reloaded page resumes the wait
  // but has no event replay, so a run already paused on an ask showed no
  // card until the bell caught it (<=15 s). The finalize poll below also
  // reads /chat/approvals/pending for the awaited session; that route lists
  // the tool only (never args — its posture), so the card shows the tool.
  // An ask the events already resolved is never resurrected from the poll.
  const [polledAsks, setPolledAsks] = useState<SessionAsk[]>([]);
  async function pollPendingAsks(id: string) {
    try {
      const r = await get<{
        approvals?: {
          id?: unknown;
          tool?: unknown;
          session_id?: unknown;
          count?: unknown;
          timeout_s?: unknown;
          once_only?: unknown;
          reversible?: unknown;
          why?: unknown;
          asker?: unknown;
        }[];
      }>("/chat/approvals/pending");
      if (awaitingIdRef.current !== id) return;
      const mine = (r.approvals ?? [])
        .filter((a) => a.session_id === id && typeof a.id === "string")
        .map((a) => ({
          id: String(a.id),
          tool: String(a.tool ?? ""),
          ...(typeof a.count === "number" && a.count > 1 ? { count: a.count } : {}),
          ...(typeof a.timeout_s === "number" ? { timeoutS: a.timeout_s } : {}),
          ...(a.once_only === true ? { onceOnly: true } : {}),
          ...(typeof a.reversible === "boolean" ? { reversible: a.reversible } : {}),
          ...askWhyOf(a),
        }));
      setPolledAsks(mine);
    } catch {
      /* best-effort — the event fold and the bell still cover it */
    }
  }
  // v1.350.0 (integrate): the listing never carries arguments, so a plan ask
  // a reload found has no steps of its own. The run's plan is already known
  // here (useLivePlan read the daemon's copy for a reopened chat; every step
  // reads "waiting" while the plan awaits Approve), so the card shows those
  // goals: approving a plan you cannot read is not a decision. It changes
  // only when a step does, never per token.
  const planGoals = useMemo(
    () => (livePlan ? livePlan.steps.map((s) => s.goal).filter(Boolean) : []),
    [livePlan],
  );
  const sessionAsks = useMemo(() => {
    const seen = new Set(askFold.asks.map((a) => a.id));
    const extra = polledAsks
      .filter((a) => !seen.has(a.id) && !askFold.resolved.has(a.id))
      .map((a) =>
        a.tool === PLAN_TOOL && !a.args && planGoals.length > 0
          ? { ...a, args: { steps: planGoals } }
          : a,
      );
    return extra.length ? [...askFold.asks, ...extra] : askFold.asks;
  }, [askFold, polledAsks, planGoals]);

  // CALM CHAT W1-6 (v1.326.0): every question waiting on the user, in one
  // list, drawn in the composer's place (<DockAsk>): this chat turn's
  // approval and its apps' open questions, then an escalated run's asks.
  // Gated exactly as the bubbles that used to carry them were (chatBusy /
  // awaiting), so nothing shows that the transcript would not have shown.
  const dockAsks = useMemo(
    () =>
      collectDockAsks({
        // v1.332.0: the page's own ask-first card ("local only").
        cloud: cloudAsk,
        approval: chatBusy ? stream.approval : null,
        mcpAsks: chatBusy ? stream.mcpAsks : null,
        sessionApprovals: awaiting
          ? sessionAsks.map((ask) => ({
              id: ask.id,
              callId: "",
              tool: ask.tool,
              args: ask.args,
              count: ask.count,
              examples: ask.examples,
              timeoutS: ask.timeoutS,
              ...(ask.onceOnly ? { onceOnly: true } : {}),
              ...(typeof ask.reversible === "boolean" ? { reversible: ask.reversible } : {}),
              ...(ask.why ? { why: ask.why } : {}),
              ...(ask.asker ? { asker: ask.asker } : {}),
            }))
          : null,
      }),
    [cloudAsk, chatBusy, stream.approval, stream.mcpAsks, awaiting, sessionAsks],
  );
  const askInDock = dockAsks.length > 0;
  askInDockRef.current = askInDock;
  // The question answered and the card gone: the caret goes back to the box.
  const focusComposerAfterAsk = useCallback(() => inputRef.current?.focus(), []);

  // FALLBACK: if the /events socket is down, poll the session until it finishes.
  // The interval is torn down whenever the turn ends or the component unmounts.
  useEffect(() => {
    if (!awaitingId) return;
    void pollPendingAsks(awaitingId); // a reload's first look, at once (A10)
    return () => {
      setPolledAsks([]);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [awaitingId]);
  // v1.257.0 (S-02): the 1.5 s REPEAT runs through useVisibleInterval. Two
  // fetches every 1.5 s kept firing while the window was minimised — this page
  // was the last polling surface still on a bare setInterval after v1.250.0
  // (S-09) moved nine others. Same cadence, torn down while hidden, and one
  // catch-up run on the hidden -> visible edge. The callback reads the REF, not
  // the closed-over id, so a recreated closure never restarts the timer.
  useVisibleInterval(
    () => {
      const id = awaitingIdRef.current;
      if (!id) return;
      void finalize(id);
      void pollPendingAsks(id);
    },
    1500,
    !!awaitingId,
  );

  // AGENT MODE streaming: subscribe to this session's live run frames so the
  // working bubble narrates tokens + tool calls. Purely a live view — the reply
  // is still finalized from the session on `agent.completed` above.
  useEffect(() => {
    if (!awaitingId) return;
    runStream.start(awaitingId);
    return () => runStream.stop();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [awaitingId]);

  // ------------------------------------------------------------------- voice

  // Voice Chat's mic while a reply is read aloud, talking over the natural
  // voice, and Esc (next leaps 37-a: lib/useTalkOver). It also holds the mic
  // while a reply is being written or this computer's own voice reads, and
  // (re)starts it on entering voice chat, as this page did before.
  const talkOver = useTalkOver({
    voiceMode,
    busy,
    tts,
    dictation,
    onHeardReset: () => {
      dictEmittedRef.current = 0;
    },
  });

  // Flush each newly-FINALIZED dictation chunk into the composer.
  useEffect(() => {
    // 37-a: what the mic heard while the natural voice read, with nobody
    // talking over it, is the voice itself: never put in the box.
    if (talkOver.dropHeard()) {
      dictEmittedRef.current = dictation.transcript.length;
      return;
    }
    if (dictation.transcript.length > dictEmittedRef.current) {
      const delta = dictation.transcript.slice(dictEmittedRef.current);
      dictEmittedRef.current = dictation.transcript.length;
      if (!inputFromVoiceRef.current) setVoiceArmTick((t) => t + 1); // 37-b: arm the pause send now
      inputFromVoiceRef.current = true;
      composer.setText(appendDictation(composer.get().text, delta));
    }
  }, [dictation.transcript]);

  // Next leaps 37-b: Quick Ask LISTENING, the talk key's page half
  // (lib/quickListen). The same ONE dictation engine; VoiceAutoSend sends on
  // a pause (the Voice Chat rule) and the second press sends at once. The
  // microphone stops on the send, on Esc and when the window is hidden.
  const quickListen = useQuickListen({
    compact,
    dictation,
    hush: () => tts.cancel(),
    onStart: () => {
      dictEmittedRef.current = 0;
      quickHiddenRef.current = false;
    },
    keepWords: (words) => {
      inputFromVoiceRef.current = true;
      composer.setText(appendDictation(composer.get().text, words));
    },
    sendHeard: () => {
      const text = composer.get().text;
      if (text.trim()) sendSpoken(text);
    },
    // The window was closed or hidden: the talk key's reading stops, and a
    // send already asked for goes on unread. With "Read replies aloud" on,
    // replies are read as everywhere else.
    onHidden: () => {
      quickHiddenRef.current = true;
      spokenTurnRef.current = null;
      if (speakTurnRef.current || spokenSessionRef.current) {
        speakTurnRef.current = false;
        spokenSessionRef.current = null;
        if (!tts.enabled) tts.cancel();
      }
    },
  });

  /** Send what the talk key heard: that turn's reply is read aloud, unless
   *  the window was hidden since the press. */
  function sendSpoken(text: string) {
    if (!quickHiddenRef.current) spokenTurnRef.current = { text: text.trim(), at: Date.now() };
    send(text);
  }

  /** Whether the agent run `id` is the one the talk key's turn handed off:
   *  its final reply is then read aloud, once (the ref is spent). */
  function takeSpokenSession(id: string): boolean {
    if (!id || spokenSessionRef.current !== id) return false;
    spokenSessionRef.current = null;
    return true;
  }

  /** The send on a pause: Voice Chat's, or the talk key's (whose microphone
   *  then stops: it listens for one turn). */
  function sendOnPause(text: string) {
    if (quickListen.active) {
      quickListen.sent();
      sendSpoken(text);
      return;
    }
    send(text);
  }

  /** Composer mic: plain dictation into the input (works in any mode). */
  function micToggle() {
    if (!dictation.supported) return;
    if (dictation.listening) {
      dictation.stop();
      if (voiceMode) setVoiceMode(false); // the mic is the master off-switch
    } else {
      dictation.reset();
      dictEmittedRef.current = 0;
      dictation.start();
    }
  }

  // v1.406.0 review: behind the Code view the chat's microphone stops — the
  // dictation and hands-free Voice Chat (which SENDS what it hears on a
  // pause). Kept listening, words said about the code went into this hidden
  // box, and Voice Chat sent them to the chat unseen.
  useEffect(() => {
    if (!surfaceHidden) return;
    if (voiceMode) setVoiceMode(false);
    if (dictation.listening) dictation.stop();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- on the hide edge only
  }, [surfaceHidden]);

  /** Hands-free Voice Chat on/off. Entering turns spoken replies on (that's
   *  the point); leaving stops the mic but keeps the TTS preference. */
  function toggleVoiceMode() {
    if (voiceMode) {
      setVoiceMode(false);
      dictation.stop();
      return;
    }
    if (!dictation.supported) return;
    tts.enable();
    setVoiceMode(true); // the hold/resume effect below starts the mic
  }

  // Voice Chat auto-send moved into <VoiceAutoSend> (v1.250.0, S-05): the
  // effect needs every dictated character, the page does not. Everything the
  // page owns is ANDed into `armed` below, where it re-renders nothing.

  // ---------------------------------------------------------------- compaction

  /** Re-ask the server which summary stands over the saved thread (v1.169.0).
   *
   *  The chip must never render off the context gauge alone: `compacted` there
   *  is a per-turn report, and the summary's text + stripped claims live only
   *  server-side. `found: false` (or any failure) clears the chip — an
   *  inspect surface that guesses is worse than none.
   */
  async function refreshCompaction(id: string | null) {
    const gen = ++compactionGenRef.current;
    if (!id) {
      setCompaction(null);
      return;
    }
    try {
      const info = await get<CompactionInfo>(`/chat/threads/${encodeURIComponent(id)}/compaction`);
      if (compactionGenRef.current === gen) setCompaction(info.found ? info : null);
    } catch {
      if (compactionGenRef.current === gen) setCompaction(null);
    }
  }

  // A turn that arrived compacted (the auto lane past the ceiling) refreshes
  // the standing summary — by then the record exists server-side, keyed over a
  // prefix of what this thread already stored, so the fetch finds it even
  // before the autosave lands.
  useEffect(() => {
    if (contextUsage?.compacted && threadId) void refreshCompaction(threadId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [contextUsage?.compacted, contextUsage?.covers, threadId]);

  /** Compact this conversation because the USER chose to (the suggest band).
   *
   *  Nothing about the thread changes here: the daemon stores the verified
   *  summary against a hash of exactly the messages it covers, and the NEXT
   *  ordinary turn picks it up with no further model call. So there is nothing
   *  to merge into local state — only the gauge to refresh.
   */
  async function compactNow() {
    if (compactBusy) return;
    setCompactBusy(true);
    try {
      const res = await post<{
        covers: number;
        stripped: number;
        stripped_claims?: string[];
        summary?: string;
        provider?: string;
        model?: string;
        trigger?: string;
      }>("/chat/compact", {
        messages: toRequestMessages(messages),
        ...(splitChoice(choice).provider
          ? { provider: splitChoice(choice).provider }
          : {}),
        ...(splitChoice(choice).model ? { model: splitChoice(choice).model } : {}),
        // v1.332.0: a "local only" chat is summarized on a local model, or
        // the daemon refuses (409) and the sentence shows below.
        ...(localOnlyRef.current ? { local_only: true } : {}),
        ...(saveTargetRef.current.id ? { thread_id: saveTargetRef.current.id } : {}),
        // v1.424.0 review: a chat kept on one account is summarized on THAT
        // account (the turn's rule: only while the chat's model is on the
        // CLI it serves) — never on Iron-Proxy's first free one.
        ...(accountForTurn(chatAccountRef.current, choice)
          ? { account: accountForTurn(chatAccountRef.current, choice) }
          : {}),
      });
      setContextUsage((u) =>
        u ? { ...u, level: "ok", compacted: true, covers: res.covers } : u,
      );
      // Report the STRIPPED count out loud when there is one. It is the honest
      // half of a model-written summary: those are things the model asserted
      // that the transcript and the execution ledger would not corroborate.
      setCompactNote(
        res.stripped > 0
          ? `Summarized ${res.covers} earlier messages. ${res.stripped} unverifiable claim${
              res.stripped === 1 ? "" : "s"
            } dropped.`
          : `Summarized ${res.covers} earlier messages.`,
      );
      // The inspect chip (v1.169.0): re-read the standing summary from the
      // saved thread; a conversation long enough to compact has autosaved by
      // now, but if this one somehow has no id yet, the POST response itself
      // is the same record — use it rather than showing nothing.
      if (threadId) {
        void refreshCompaction(threadId);
      } else {
        setCompaction({
          found: true,
          summary: res.summary,
          covers: res.covers,
          stripped: res.stripped,
          stripped_claims: res.stripped_claims ?? [],
          provider: res.provider,
          model: res.model,
          trigger: res.trigger,
        });
      }
    } catch (e) {
      setNotice(
        e instanceof ApiError && e.message
          ? e.message
          : "Could not summarize this conversation.",
      );
    } finally {
      setCompactBusy(false);
    }
  }

  // ------------------------------------------------------------------- sending

  /** Build the /chat request body for `history` (shared by the streaming attempt
   *  and the non-streaming POST fallback so the two can never drift). */
  function buildChatBody(history: ChatMessage[], atts: UploadedFile[]): ChatRequestBody {
    // v1.325.0: "Try again with…" names a model for ONE turn; the
    // conversation's own choice is untouched.
    const turnChoice = turnChoiceRef.current ?? choice;
    const { provider, model } = splitChoice(turnChoice);
    const personaValue = personaForSend();
    return {
      // Full conversation every turn — the backend is stateless here.
      messages: toRequestMessages(history),
      // v1.327.0 (calm chat W2-1): which saved chat this turn belongs to, so
      // the daemon can show it as running / waiting in the chat list. Read
      // from the save box (sends fire from stale closures); a new chat has
      // no id until its first save lands, and sends none.
      ...(saveTargetRef.current.id ? { thread_id: saveTargetRef.current.id } : {}),
      // Redesign S3: which device asked, so a per-device setting changed in
      // chat (the theme) lands here and not on every screen.
      device_id: getDeviceId(),
      ...(provider ? { provider } : {}),
      ...(model ? { model } : {}),
      ...(personaValue ? { persona: personaValue } : {}),
      ...(atts.length ? { attachments: atts.map((a) => a.path) } : {}),
      // THE CONVERSATION'S FILES (v1.251.0, C-01). History goes over as
      // {role, content} text, so a follow-up ("now turn that into a memo")
      // used to carry no file at all and the chat asked for it again. This is
      // the SAME list the Files rail shows — via the ref, like `documents` in
      // the setup save, because a send can fire from a stale closure — minus
      // the files this message is already attaching, and capped so a long
      // conversation cannot crowd out the turn's own prompt.
      ...(() => {
        const here = new Set(atts.map((a) => a.path));
        const carried = threadDocsRef.current
          .filter((p) => !here.has(p))
          .slice(-MAX_CARRIED_FILES);
        return carried.length ? { thread_files: carried } : {};
      })(),
      // The reply's playbook + armed tool loop (both sticky across turns).
      ...(activeSkill ? { skill: activeSkill } : {}),
      ...(selectedTools.length ? { tools: selectedTools.slice(0, MAX_TOOLS) } : {}),
      // v1.312.0 (W4-2): this conversation's grants, uncapped, every turn.
      // Via the ref (sends fire from stale closures). A grant only lifts the
      // ask for a tool this turn arms some other way — it never arms one.
      ...(grantedToolsRef.current.length
        ? { granted_tools: [...grantedToolsRef.current] }
        : {}),
      // Connector toggles: MCP tool groups armed server-side + memory grounding.
      ...(selectedConnectors.length
        ? { connectors: selectedConnectors.slice(0, MAX_CONNECTORS) }
        : {}),
      // The workspace folder armed file tools operate in (when chosen).
      ...(workspaceDir ? { workspace_dir: workspaceDir } : {}),
      // Context spine: the daemon grounds the reply in this project's
      // instructions + brief + knowledge (ref — sends can fire from timers).
      ...(projectIdRef.current ? { project_id: projectIdRef.current } : {}),
      // Seamless arming: the daemon reads the request and fills the free tool
      // slots from its curated safe set (explicit picks above always first).
      ...(autoTools ? { auto_tools: true } : {}),
      // The approval posture (v1.188.0) — only the non-default rides, so a
      // pre-v1.188.0 daemon sees a body it already understands.
      ...(approvalMode !== "approve_for_me"
        ? { approval_mode: approvalMode }
        : {}),
      // v1.263.0: the reasoning level — only when the picked model offers it,
      // so a level chosen for one model never rides a request to another and
      // a pre-v1.263.0 daemon sees a body it already understands.
      ...(reasoning && reasoningLevelsFor(turnChoice).includes(reasoning) ? { reasoning } : {}),
      // v1.332.0: "Local only", every turn (via the ref: sends fire from
      // stale closures). The daemon enforces it; it also reads the saved
      // chat's own setup, so a stale window cannot turn it off.
      local_only: localOnlyRef.current,
      // v1.424.0 (D6): the chat's account, only for a turn on the provider it
      // serves (lib/chatAccount accountForTurn). Absent otherwise — a body an
      // older daemon already understands.
      ...(accountForTurn(chatAccountRef.current, turnChoice)
        ? { account: accountForTurn(chatAccountRef.current, turnChoice) }
        : {}),
    };
  }

  /** The provider that ACTUALLY answered, when the user explicitly picked a
   *  DIFFERENT one (capability reroute / failover) — "" when there is nothing
   *  to disclose (default routing, same provider, or no info). Powers the
   *  honesty chip: a local-model turn silently served by a subscription CLI
   *  must never be invisible. */
  function servedByOther(served?: string): string {
    const requested = splitChoice(turnChoiceRef.current ?? choice).provider ?? "";
    if (!served || !requested || served === requested) return "";
    return served;
  }

  /** v1.332.0: what the ask-first gate would ask about for a send on
   *  `turnChoice` (null = the chat's own choice), or null when the message
   *  may go as it is: the chat is not local only, or its model is local. The
   *  model is the one-turn choice, else the chat's pick, else the project's
   *  default, else the app's (/health), the order the daemon resolves.
   *  `chatChoice` stands in for the chat's pick when the caller has just
   *  changed it in this same press ("Retry with the default model" clears
   *  it, and this closure still holds the old one). */
  function needsCloudAsk(turnChoice: string | null, chatChoice: string = choice): CloudAsk | null {
    if (!localOnlyRef.current) return null;
    const proj = projectIdRef.current
      ? projects.find((x) => x.id === projectIdRef.current)
      : undefined;
    const { provider, model } = turnModel({
      turnChoice,
      choice: chatChoice,
      projectProvider: proj?.default_provider,
      projectModel: proj?.default_model,
      defaultProvider: defaultProviderId,
      defaultModel: defaultModelName,
    });
    return cloudAskFor(provider, model, models);
  }

  /** v1.332.0: THE ASK-FIRST GATE of a "local only" chat. When the model this
   *  message would use is not a local one, nothing is sent: the card takes
   *  the composer's place and waits. "Send once" runs `proceed` with that
   *  provider (sent as `allow_cloud_once`, never remembered); "Keep it local"
   *  runs `keep` and the words stay in the box. Returns true when the send is
   *  waiting on the card. The daemon enforces the same rule on every model
   *  call; this is only the polite front door. */
  function askBeforeCloud(
    turnChoice: string | null,
    proceed: (provider: string) => void,
    keep: () => void = () => {},
    chatChoice: string = choice,
  ): boolean {
    const ask = needsCloudAsk(turnChoice, chatChoice);
    if (!ask) return false;
    // v1.428.0: a chat held Local only (it read Microsoft 365) is asked with
    // no "Send once": the daemon refuses any message off this network there.
    const held = localOnlyHeldRef.current;
    const nextAsk = {
      ...ask,
      ...(held.length > 0 ? { held } : {}),
      id: mintTurnId(),
      proceed: () => proceed(ask.provider),
      keep,
    };
    cloudAskRef.current = nextAsk;
    setCloudAsk(nextAsk);
    return true;
  }

  /** v1.332.0: the ask-first card's answer. */
  function answerCloudAsk(send: boolean) {
    const ask = cloudAskRef.current;
    if (!ask) return;
    cloudAskRef.current = null;
    setCloudAsk(null);
    if (send) ask.proceed();
    else ask.keep();
  }

  /** Next leaps 41-c: the hand-over this chat is still working on elsewhere
   *  whose question was not answered yet (null: nothing to ask). */
  function splitAskDue() {
    return workingHandOver(messagesRef.current, splitAnsweredRef.current);
  }

  /** Next leaps 41-c (the plan's risk: a chat that runs on in two places can
   *  split): EVERY press that would start a reply HERE while this chat is
   *  working on another computer asks first, above the box ("Send here" /
   *  "Cancel"). "Send here" runs `proceed` and asks no more for that
   *  hand-over; "Cancel" runs `keep`, and nothing was consumed. Returns true
   *  when the press waits on the question. The doors: send, sendQueued (puts
   *  it back in the box), regenerate, continueReply, retryTurn,
   *  sendRefusedOnce, keepGoing, handOffPanelReply, startHandOffAgain
   *  (send-to-computer-split.test.tsx reads each one). */
  function askBeforeSplit(proceed: () => void, keep: () => void = () => {}): boolean {
    const working = splitAskDue();
    if (!working) return false;
    // Review (41-c): the question belongs to the chat it was asked in.
    // Leaving it (New chat, another chat) answers it "no" (leaveConversation)
    // and moves convGenRef, so neither answer runs here: "Send here" would
    // start a reply in the next chat with this chat's history, and Cancel
    // would put this chat's words in the next chat's box (they are already
    // in this chat's draft). convGenRef, not chatGenRef: Stop moves
    // chatGenRef inside the same chat, and must not make "Send here" dead.
    const conv = convGenRef.current;
    void splitQuestion.ask(splitAskWords(working.peer), { yes: SEND_HERE, no: HAND_OVER_CANCEL }).then((yes) => {
      if (convGenRef.current !== conv) return;
      if (!yes) {
        keep();
        return;
      }
      splitAnsweredRef.current.add(working.id);
      proceed();
    });
    return true;
  }

  /** Feed streamed text into incremental TTS: reset the per-turn counter on the
   *  first call, then speak only the newly-complete sentences. No-op if muted. */
  function feedTTS(full: string, flush: boolean) {
    // 37-b: the talk key's turn is read aloud even with voice off.
    const force = speakTurnRef.current;
    if (!tts.enabled && !force) return;
    if (!ttsStreamStartedRef.current) {
      tts.resetStream();
      ttsStreamStartedRef.current = true;
    }
    tts.speakMore(full, flush, force);
  }

  /** v1.311.0 (W3-1): the stream sent `reset` and a rewrite follows. The
   *  consumed counter still points into the discarded text, so the rewrite
   *  would be voiced from that offset (or not at all until it outgrew it).
   *  An explicit signal from the stream, not an inference from a shorter
   *  `full`: a rewrite whose first token is longer than the discarded text
   *  never looks shorter. Before the first token there is nothing to undo. */
  function resetTTSFeed() {
    if ((!tts.enabled && !speakTurnRef.current) || !ttsStreamStartedRef.current) return;
    // v1.480.0: the words being taken back are still queued to be read out.
    // Stop them first, or the user hears the withdrawn reply and then the
    // new one (the look-first check takes a whole reply back).
    tts.cancel();
    tts.resetStream();
  }

  /** Persist the thread setup with an EXPLICIT documents list. State updates
   *  are async, so the doc-chip saves can't rely on currentSetup() seeing the
   *  new list — and the setupVersion effect skips a not-yet-saved thread,
   *  which would lose chips generated on a conversation's FIRST turn. Riding
   *  the serialized save chain means the turn's own save has already resolved
   *  the thread id (the chain mutates the shared target) by the time this
   *  PUT runs. */
  function queueSaveDocs(
    docs: string[],
    target: SaveTarget = saveTargetRef.current, // see queueSave
  ) {
    if (target.daemon) return; // messaging threads: server-owned, never PUT
    const personaValue = personaForSend();
    const setup = { ...currentSetup(), documents: docs.slice(-MAX_THREAD_DOCS) };
    sendSetupRef.current = true; // future saves keep carrying the setup
    saveChainRef.current = saveChainRef.current.then(async () => {
      const msgs = messagesRef.current; // read INSIDE the chain — post-turn state
      if (msgs.length === 0) return;
      try {
        const body: ThreadSaveBody = {
          messages: msgs,
          project_id: projectIdRef.current,
          ...(personaValue ? { persona: personaValue } : {}),
          setup,
          ...(target.id === null && target.title ? { title: target.title } : {}),
        };
        const res = await putThread(target, body, msgs);
        if (saveTargetRef.current === target) {
          setThreadId(res.id);
          noteOpenThread(); // a new conversation's first save names it
          setSaveFailure(null);
        }
      } catch (e) {
        // Same contract as queueSave (v1.226.0): 404 resets, 0 is silent,
        // the rest raise the chip — Retry re-queues THIS doc save.
        noteSaveFailure(e, target, () => queueSaveDocs(docs, target));
      }
    });
  }

  /** Merge files into the thread's remembered list WITHOUT opening a preview
   *  (v1.166.0). The rail lists what the conversation "made or was given" —
   *  an uploaded attachment is "given" and deserves a row the same as a
   *  generated file. Reads/writes threadDocsRef so two merges inside one
   *  turn's stale closure can never drop each other's paths. */
  function rememberThreadDocs(paths: string[]) {
    const docs = paths.filter(Boolean);
    if (docs.length === 0) return;
    const merged = [
      ...threadDocsRef.current.filter((p) => !docs.includes(p)),
      ...docs,
    ].slice(-MAX_THREAD_DOCS);
    threadDocsRef.current = merged;
    setThreadDocs(merged);
    queueSaveDocs(merged);
  }

  /** A turn created/edited documents: REMEMBER them on the thread (the rail
   *  persists and survives restarts until deliberately dismissed) and open the
   *  right rail. ONE file auto-opens its preview, as this panel always has;
   *  SEVERAL open the rail's file list instead (v1.166.0) — auto-opening the
   *  last write would bury the other N−1 behind it. "Don't auto-OPEN" must
   *  not become "tear DOWN": a preview the user already has on screen (e.g.
   *  the file they're watching gets edited alongside a log write) stays put. */
  function showDocPreview(paths?: string[]) {
    const docs = (paths ?? []).filter(Boolean);
    const last = docs.at(-1);
    if (!last) return;
    rememberThreadDocs(docs);
    setPreviewPath((cur) => (docs.length > 1 ? cur : last));
    if (docs.length <= 1) setPreviewAt(null); // a file just made opens at its top
    showProjectPanel("app");
  }

  /** Reopen a remembered document's preview (the chip's click). v1.549.0:
   *  `at` opens it at the place a figure was read from (idea 30-a). */
  function openDocPreview(path: string, at?: SourceAt) {
    setWorking(null); // a file opened (an input's place, a chip) replaces it
    setPreviewAt(at ? { path, at } : null);
    setPreviewPath(path);
    showProjectPanel("user");
  }
  // v1.549.0 (idea 30-a): a figure pressed in a reply asks for its file at
  // its place (lib/sourceLink OPEN_PLACE_EVENT); answering it says "opened".
  // On a phone the panel opens over the chat (ProjectDrawer, full width).
  // 36-a review: never answered in Quick Ask's window, which draws no file
  // panel: the figure then says the place in words beside itself.
  const openPlaceRef = useRef(openDocPreview);
  openPlaceRef.current = openDocPreview;
  useEffect(() => {
    function onPlace(e: Event) {
      const detail = (e as CustomEvent<{ path?: string; at?: SourceAt }>).detail;
      if (!detail?.path || compactRef.current) return;
      e.preventDefault();
      openPlaceRef.current(detail.path, detail.at);
    }
    window.addEventListener(OPEN_PLACE_EVENT, onPlace);
    return () => window.removeEventListener(OPEN_PLACE_EVENT, onPlace);
  }, []);
  // v1.710.0 (idea 30-b): a worked-out figure pressed in a reply opens "How
  // this was worked out" in the same panel (over the chat on a phone).
  // Never in Quick Ask's window: the figure then says it in words.
  const openWorkingRef = useRef<(mark: SourceMark) => void>(() => {});
  openWorkingRef.current = (mark: SourceMark) => {
    setWorking(mark);
    showProjectPanel("user");
  };
  useEffect(() => {
    function onWorking(e: Event) {
      const detail = (e as CustomEvent<{ mark?: SourceMark }>).detail;
      if (!detail?.mark?.id || compactRef.current) return;
      e.preventDefault();
      openWorkingRef.current(detail.mark);
    }
    window.addEventListener(OPEN_WORKING_EVENT, onWorking);
    return () => window.removeEventListener(OPEN_WORKING_EVENT, onWorking);
  }, []);

  /** Drag the rail's left edge: wider preview when wanted, default when not.
   *  Pointer-captured so the drag survives leaving the grip; the chosen width
   *  persists per device on release. */
  function startRailDrag(e: React.PointerEvent<HTMLDivElement>) {
    e.preventDefault();
    const startX = e.clientX;
    const startW = railW;
    const el = e.currentTarget;
    el.setPointerCapture(e.pointerId);
    const move = (ev: PointerEvent) =>
      setRailW(clampRailW(startW + (startX - ev.clientX)));
    const up = () => {
      el.removeEventListener("pointermove", move);
      el.removeEventListener("pointerup", up);
      setRailW((w) => {
        try {
          window.localStorage.setItem(RAIL_W_KEY, String(w));
        } catch {
          /* private mode — the width still applies this session */
        }
        return w;
      });
    };
    el.addEventListener("pointermove", move);
    el.addEventListener("pointerup", up);
  }

  function resetRailW() {
    setRailW(RAIL_DEFAULT_W);
    try {
      window.localStorage.setItem(RAIL_W_KEY, String(RAIL_DEFAULT_W));
    } catch {
      /* ignore */
    }
  }

  /** Deliberately dismiss a remembered document (the chip's ×): forget it on
   *  the thread and close its panel if it is the one showing. */
  function dismissThreadDoc(path: string) {
    const next = threadDocsRef.current.filter((p) => p !== path);
    threadDocsRef.current = next;
    setThreadDocs(next);
    setPreviewPath((cur) => (cur === path ? null : cur));
    queueSaveDocs(next);
  }

  // ---- UNDO WHERE YOU LOOK (v1.168.0) --------------------------------------

  /** Refresh chat's live undo candidates. Failure is a quiet degrade — the
   *  rail simply offers no undo; chat itself must never block on this. */
  async function refreshUndoRows() {
    try {
      const res = await get<{ actions: UndoRowLike[] }>("/undo?session_id=chat");
      setUndoRows(res.actions ?? []);
    } catch {
      /* offline / older daemon — no undo affordances, nothing broken */
    }
  }

  // Fetch on mount and again whenever the thread's document list changes —
  // every file-writing turn merges into threadDocs, so this is exactly "a new
  // journal row may exist".
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const res = await get<{ actions: UndoRowLike[] }>(
          "/undo?session_id=chat",
        );
        if (!cancelled) setUndoRows(res.actions ?? []);
      } catch {
        /* offline / older daemon — no undo affordances, nothing broken */
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [threadDocs]);

  // UNDO PERFORMED ELSEWHERE (v1.168.0 fix): an undo run on another surface
  // (Timeline page, a second window) publishes action.reverted on /events —
  // without reacting, this page keeps offering a live "Undo this write" whose
  // POST can only 409. New frames grey the affected row immediately (the same
  // "already undone" state a local undo leaves — vanishing would read as
  // "never undoable") and refetch the candidate list, which also re-joins a
  // since-re-edited file to its NEWEST journal row. Seen-boundary is an event
  // id (the commEventSeenRef pattern) so re-renders never re-process frames.
  const undoEventSeenRef = useRef<string | null>(null);
  useEffect(() => {
    const newest = events[0];
    if (!newest) return;
    const boundary = undoEventSeenRef.current;
    undoEventSeenRef.current = newest.id;
    const ids = revertedActionIds(events, boundary);
    if (ids.length === 0) return;
    const hit = new Set(ids);
    setUndoneIds((prev) => {
      const next = new Set(prev);
      for (const id of ids) next.add(id);
      return next;
    });
    // Stash the greyed rows BEFORE the refetch drops them from the live list
    // (the route only lists not-yet-undone candidates).
    setUndoneRows((prev) => [
      ...prev,
      ...undoRows.filter(
        (r) =>
          hit.has(r.action_id) &&
          !prev.some((p) => p.action_id === r.action_id),
      ),
    ]);
    void refreshUndoRows();
    // On a rerun from the undoRows dep, boundary === newest.id, so the scan
    // stops immediately — no double processing.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [events, undoRows]);

  // Live rows first (newest write per path wins), stashed undone rows behind
  // them so an undone file keeps its greyed affordance until a NEWER write to
  // the same path takes the slot back.
  const undoByPath = useMemo(
    () => joinUndoByPath([...undoRows, ...undoneRows]),
    [undoRows, undoneRows],
  );

  /** Journal match for one absolute path — the rail's/receipt's `undoFor`.
   *  null = no row could be matched by path, so NO affordance is offered. */
  function undoForPath(path: string) {
    const row = undoByPath.get(normalizeFsPath(path));
    if (!row) return null;
    if (undoneIds.has(row.action_id))
      return {
        actionId: row.action_id,
        undoable: false,
        reason: "already undone",
        kind: row.kind,
      };
    return {
      actionId: row.action_id,
      undoable: row.undoable !== false,
      reason:
        row.undoable === false
          ? "it can't be undone"
          : undefined,
      kind: row.kind,
    };
  }

  /** The one undo implementation both call sites share (rail row + receipt
   *  file chip): the page's own question (v1.450.0: a `PageQuestion` line
   *  above the composer, "Undo it" / "Keep" — it was the browser's
   *  window.confirm), POST /undo/{id}, mark the row undone, refresh an open
   *  preview and the candidate list. THROWS on failure so each call site
   *  surfaces the server's error where the user clicked. */
  async function undoWrite(actionId: string, path: string) {
    const row = undoByPath.get(normalizeFsPath(path));
    const base = path.split(/[\\/]/).filter(Boolean).pop() ?? path;
    if (!(await undoQuestion.ask(confirmUndoPrompt(row?.kind, base), { yes: "Undo it" }))) return;
    await post(`/undo/${encodeURIComponent(actionId)}`, {});
    setUndoneIds((prev) => {
      const next = new Set(prev);
      next.add(actionId);
      return next;
    });
    if (row)
      setUndoneRows((prev) =>
        prev.some((r) => r.action_id === actionId) ? prev : [...prev, row],
      );
    // An open preview of the reverted file must show the reverted truth — the
    // nonce keys the DocPreview, so bumping it remounts + refetches. (A
    // preview of an unrelated file just refetches its own unchanged data.)
    setPreviewNonce((n) => n + 1);
    void refreshUndoRows();
  }

  // ---- PROMOTE TO KNOWLEDGE (v1.168.0) -------------------------------------

  /** Add an assistant reply to the bound project's knowledge as a note —
   *  the EXISTING knowledge path (the server names it from the first line).
   *  Throws when no project is bound / on server error; the button surfaces
   *  it. */
  async function promoteNoteToKnowledge(content: string) {
    const pid = projectIdRef.current;
    if (!pid) throw new Error("bind this chat to a project first");
    await post(`/projects/${encodeURIComponent(pid)}/knowledge`, {
      text: content,
    });
  }

  /** Add a produced FILE to the bound project's knowledge: fetch its bytes
   *  off the daemon (the same /documents/file the preview/download use) and
   *  post them through the existing knowledge upload path, which extracts the
   *  text server-side by filename. */
  async function promoteFileToKnowledge(path: string) {
    const pid = projectIdRef.current;
    if (!pid) throw new Error("bind this chat to a project first");
    const tok = ijToken();
    const url = `${API_BASE}/documents/file?path=${encodeURIComponent(path)}`;
    const res = await fetch(url, {
      headers: tok ? { Authorization: `Bearer ${tok}` } : {},
    });
    if (!res.ok) throw new Error(`could not read the file (HTTP ${res.status})`);
    const bytes = new Uint8Array(await res.arrayBuffer());
    let bin = "";
    const CHUNK = 0x8000; // spread in chunks — one call per byte is quadratic,
    for (let i = 0; i < bytes.length; i += CHUNK)
      bin += String.fromCharCode(...bytes.subarray(i, i + CHUNK));
    const base = path.split(/[\\/]/).filter(Boolean).pop() ?? path;
    await post(`/projects/${encodeURIComponent(pid)}/knowledge`, {
      content_b64: btoa(bin),
      filename: base,
      name: base,
    });
  }

  /** v1.323.0: ask the model that wrote the reply for up to three follow-up
   *  questions — only when the user switched them on. Shown while that reply
   *  is still the newest; a newer turn, Stop or a switch drops them. */
  function askFollowups(list: ChatMessage[], route?: TurnRoute | null) {
    if (!followupsOnRef.current) return;
    const gen = chatGenRef.current;
    const len = list.length;
    void fetchFollowups(
      toRequestMessages(list.filter((x) => !x.continuation)),
      route?.provider || undefined,
      route?.model || undefined,
      // v1.332.0: a "local only" chat gets no suggestions from a cloud reply.
      // v1.424.0 review: and they are asked of the account the reply RAN on
      // (the daemon's route.account), never Iron-Proxy's first free one.
      {
        localOnly: localOnlyRef.current,
        threadId: saveTargetRef.current.id ?? undefined,
        account: typeof route?.account?.id === "string" && route.account.id ? route.account.id : undefined,
      },
    ).then((items) => {
      if (chatGenRef.current !== gen || !items.length) return;
      setFollowups({ forLen: len, items });
    });
  }

  /** Next leaps 15-a (decision D-15.1): open the newest reply's "From
   *  memory" pop-up by itself — only when memory shaped that reply with an
   *  item this chat has not shown yet, only while this chat is on screen
   *  with the reader following its newest message, and only when Settings
   *  does not say "Only when I press" (read when it might pop; a setting
   *  that cannot be read keeps it quiet). */
  function maybePopMemory(list: ChatMessage[], gen: number, turnId: string) {
    const chat = saveTargetRef.current.id ?? "";
    if (!opensByItself(list, "auto", memoryShownRef.current.get(chat))) return;
    // On screen: the window is shown (a chat behind the Code view is kept
    // quiet by the line itself: MemoryUsedHidden), and the reader follows
    // the newest message. One who scrolled up to earlier messages ("Jump to
    // latest" shows) has the reply's line out of view: a box opening by
    // itself there would sit nowhere near its reply. The line still opens it.
    const onScreen = () =>
      pinnedRef.current && (typeof document === "undefined" || document.visibilityState !== "hidden");
    if (!onScreen()) return;
    void get<{ settings?: { memory_used_popup?: unknown } }>("/settings")
      .then((d): PopupMode => decodePopupMode(d?.settings?.memory_used_popup))
      .catch((): PopupMode => "press")
      .then((mode) => {
        // The row draws it only while this turn's reply is the NEWEST
        // message (a turn started since resets it and names another turn).
        if (chatGenRef.current !== gen || !onScreen()) return;
        if (!opensByItself(list, mode, memoryShownRef.current.get(saveTargetRef.current.id ?? ""))) return;
        setMemoryPopTurn(turnId);
      });
  }

  /** Put a failed turn's typed message back in the composer — but only when
   *  it's empty (never clobber text typed while the turn was in flight). The
   *  restore is programmatic, so it must never count as voice input: Voice
   *  Chat's auto-send would otherwise re-fire the failed turn in a loop. */
  function restoreComposerDraft(history: ChatMessage[]): boolean {
    const lastUser = [...history].reverse().find((m) => m.role === "user");
    if (!lastUser) return false;
    inputFromVoiceRef.current = false;
    // v1.355.0 (G29): says whether the words went back, so the failure line
    // can tell the user where their message is.
    if (composer.get().text.trim()) return false;
    composer.setText(lastUser.content);
    return true;
  }

  /**
   * CHAT MODE core: one /chat completion over `history` (which must end with a
   * user message). Shared by sendChat and regenerate. Tries token streaming
   * first (live bubble + incremental voice); on ANY streaming failure it falls
   * back to the direct /chat POST verbatim. On success the reply is appended and
   * the turn autosaved (the ONLY chat-mode save site).
   */
  async function completeChat(
    history: ChatMessage[],
    atts: UploadedFile[],
    // v1.332.0: `cloudOnce` = the provider the user let THIS turn reach from
    // a "local only" chat ("Send once"); sent as allow_cloud_once, never kept.
    // v1.336.0: `rejoin` = the id of a turn the DAEMON is (or was) running
    // for this chat — follow it instead of asking again (a reload, a closed
    // window, leaving the chat or a restart no longer loses the answer).
    // Third plan CS3: `afterSilence` = this follow is the ONE follow-again
    // after a silence (a second silence is not followed again).
    // Third plan point 3: `quietly` = rebuilding a reply the daemon saved as
    // plain words; on any failure the chat goes back to exactly this array,
    // with no word on screen, no save, and no hand-off started again.
    opts: {
      choice?: string;
      cloudOnce?: string;
      rejoin?: string;
      afterSilence?: boolean;
      quietly?: ChatMessage[];
    } = {},
  ): Promise<void> {
    const gen = chatGenRef.current;
    // v1.278.0: the turn is NAMED so a steer note can reach it while it runs.
    // v1.336.0: and so the daemon runs it as its own — see `rejoin` above.
    // Third plan point 1: the name rides the question it answers (and, below,
    // the reply built from it): a Retry, a Try again or a Continue mints a
    // NEW name for the new question/answer pair.
    const turnId = opts.rejoin ?? mintTurnId();
    history = stampQuestion(history, turnId);
    // v1.325.0: "Try again with…" — this turn only; read by buildChatBody and
    // servedByOther, cleared in the finally below.
    turnChoiceRef.current = opts.choice ?? null;
    stoppedRef.current = false;
    setFollowups(null); // they answered the reply this turn replaces or follows
    setMemoryPopTurn(null); // 15-a: a pop-up belongs to the newest reply only
    setMessages(history);
    // Third plan CS6: a NEW chat's first question goes out before its first
    // save has named the chat; the save that names it (the one below, or any
    // later one when that fails) links this turn to it.
    const saveBox = saveTargetRef.current;
    if (!opts.rejoin && !saveBox.id && !saveBox.daemon)
      saveBox.unlinked = [...(saveBox.unlinked ?? []), turnId];
    // DURABLE AT SEND (v1.226.0): the typed message is on disk BEFORE the
    // model is asked — a reload or route change mid-stream aborted the fetch
    // and lost the question with the partial. The end-of-turn save below
    // still runs; the chain serializes, so it reuses the id this one mints.
    // v1.325.0: a Try again keeps the reply it replaces on disk until the
    // new one lands (the question is already saved).
    const tryFork = pendingForkRef.current;
    // (A rejoin's question is already on disk — nothing to save yet.)
    if (!opts.rejoin)
      queueSave(tryFork && tryFork.index === history.length ? [...history, ...tryFork.oldTail] : history);
    pinnedRef.current = true; // a fresh turn always scrolls into view
    setShowJump(false);
    setFailedTurn(null); // a fresh attempt — retire any prior failure
    setLocalRefusal(null); // v1.332.0: and its "local only" refusal
    setGrantCapNote(null); // read by now; this turn carries the grant regardless
    setExtensionCapNote(null); // 20-b: read by now; this turn asks again
    quickTurnRef.current = turnId; // 36-c: named before the reply starts
    setChatBusy(true);
    busyRef.current = true; // third plan CS1: read through the ref, said now
    ttsStreamStartedRef.current = false; // new turn — feedTTS will reset the counter
    // 37-b: the turn the talk key sent is read aloud, THIS turn only (its
    // words, lately); every other turn follows "Read replies aloud".
    speakTurnRef.current =
      !opts.quietly && !opts.rejoin && isSpokenTurn(spokenTurnRef.current, history[history.length - 1], Date.now());
    if (speakTurnRef.current) spokenTurnRef.current = null;
    // Files the user GAVE this turn join the rail up front (v1.166.0): "made
    // or was given" — an upload the user has to re-find on disk defeats the
    // rail, and the file is uploaded and in the committed bubble even if the
    // completion later fails. Persists via the same setup save made-docs use.
    if (atts.length) rememberThreadDocs(atts.map((a) => a.path));
    const body = buildChatBody(history, atts);
    if (opts.cloudOnce) body.allow_cloud_once = opts.cloudOnce;
    // v1.324.0: this page draws the apps' cards, and carries what the user
    // attached from their apps to the message being answered — read from that
    // message, so a Regenerate reads them again (as attachments re-ground).
    body.mcp_cards = true;
    const asked = history[history.length - 1];
    const turnRes = asked?.role === "user" ? (asked.appResources ?? []) : [];
    if (turnRes.length) {
      body.resources = turnRes.map((r) => ({
        pack: r.pack,
        uri: r.uri,
        ...(r.note ? { name: r.note } : {}),
      }));
    }
    // v1.325.0: the page this question was asked about rides the same way —
    // read from the message, so a Try again sends it again.
    const turnPage = asked?.role === "user" ? asked.pageContext : undefined;
    if (turnPage?.text.trim()) body.page_context = turnPage;
    // Next leaps 04-b: the open item the card's per-item Continue picked —
    // read from the message, so a Try again sends it again.
    const turnItem = asked?.role === "user" ? asked.pickUpItem : undefined;
    if (turnItem) body.pick_up_item = turnItem;
    // Next leaps 04-d: the earlier piece the card's Compare named — read from
    // the message, so a Try again sends it again.
    const turnCompare = asked?.role === "user" ? asked.compareWith : undefined;
    if (turnCompare) body.compare_with = turnCompare;
    // v1.468.0: what is in front in Excel, only while the user switched
    // "Use it in this chat" on (read from the strip's store at send time).
    const excelNow = excelNowForSend();
    if (excelNow) body.excel_now = excelNow;
    // Idea 32-a: and the document open in Word (32-c: and the deck open in
    // PowerPoint), under the same switch.
    const officeNow = officeNowForSend();
    if (officeNow) body.office_now = officeNow;
    // Next leaps 34-a: the part the user selected on the canvas beside the
    // chat (read from its store at send time); the daemon reads it from the file.
    const canvas = canvasForSend();
    if (canvas) body.canvas = canvas;
    // v1.328.0: the saved chats this question pointed at with "@" — read
    // from the message too, and the same body goes to both lanes.
    const turnRefs = chatRefIds(asked?.role === "user" ? asked.chatRefs : undefined);
    if (turnRefs.length) body.thread_refs = turnRefs;
    body.turn_id = turnId; // named above (v1.278.0, v1.336.0)
    turnIdRef.current = turnId;
    unreachableTurnRef.current = null;
    activeTurnRef.current = { turnId, history, atts, opts };
    setPendingSteers([]);
    setSteerBack(false);
    // A quiet rebuild reads out nothing: the reply was already there.
    const speak = !opts.quietly;
    try {
      // --- Attempt token streaming (live deltas + tool cards + voice) ---
      try {
        const streamRes = await stream.run(
          body,
          speak ? (_delta, full) => feedTTS(full, false) : undefined,
          speak ? resetTTSFeed : undefined,
          // Readiness 12B (G05): the page's viewer id rides every follow.
          {
            ...(opts.rejoin ? { rejoin: opts.rejoin } : {}),
            viewer: viewerRef.current,
          },
        );
        turnIdRef.current = "";
        // The notes the turn READ join the conversation as the user's own
        // messages, in order, before the reply — the model saw them so, and
        // the next turn resends this history.
        const steerBubbles: ChatMessage[] = (streamRes.steered ?? []).map((t) => ({
          role: "user",
          content: t,
          steer: true,
        }));
        const {
          reply,
          tools_used,
          deniedTools,
          remembered,
          suggestion,
          configCards,
          trust,
          trustReason,
          trustNote,
          usage: turnUsage,
          route,
          provider: servedBy,
          documents: madeDocs,
          escalate,
          escalateReason,
          escalateAgent,
          priorToolResults,
          workflowDraft,
          context: ctxUsage,
        } = streamRes;
        if (chatGenRef.current !== gen) return; // torn down mid-stream
        followLocalOnlyCards(configCards); // v1.435.0 (D3), before this turn's save
        if (ctxUsage) setContextUsage(ctxUsage);
        // v1.287.0: notes the turn ACCEPTED but finished before reading go
        // back in the box — ahead of anything typed since — so Enter sends
        // them. "Steer sent" was a promise; this keeps it or says it didn't.
        const unread = streamRes.unreadSteers ?? [];
        if (unread.length) {
          const typed = composer.get().text.trim();
          composer.setText([...unread, ...(typed ? [typed] : [])].join("\n"));
          setSteerBack("finished");
        }
        // One tick so the final tool_call frame's state flush lands before the
        // cards are read for source extraction (this resolve microtask can
        // outrun React's batched setTools render).
        await new Promise<void>((r) => window.setTimeout(r, 0));
        if (chatGenRef.current !== gen) return;
        if (speak) feedTTS(reply, true); // flush any trailing fragment
        const toolsUsed = (tools_used ?? []).filter((t) => Boolean(t));
        // v1.351.0 (G15): an app this turn connected (or found already
        // connected) is turned ON for this chat — its tools ride the next
        // message without a trip to the "+" menu.
        turnOnConnectors(appConnectIds(streamToolsRef.current));
        // Sources the turn's web tools ACTUALLY returned (never prose links).
        const sources = extractWebSources(streamToolsRef.current);
        // Next leaps 13-b: the earlier work its work_history steps found.
        const workRows = extractWorkRows(streamToolsRef.current);
        // Next leaps 16-a: a file_search step carried the meaning offer.
        const meaningOffer = extractMeaningOffer(streamToolsRef.current);
        const finalReply = (reply ?? "").trim() || "(no response)";
        const via = servedByOther(servedBy);
        // Accountability fields (v1.165.0): stored PER MESSAGE so the receipt
        // under each reply keeps telling the truth after restarts, not just on
        // the turn it streamed in.
        // Contract 2 (v1.170.0): the turn's tool loop ran workflow_run — the
        // chip under this reply lets the user watch the run where they stand.
        // useChatStream now decodes the done frame's `workflow_run` into the
        // typed `workflowRun` result field (coordinator integration); the raw
        // fallback stays for one release of belt-and-braces.
        const wfRun = workflowRunFrom(
          streamRes.workflowRun ??
            (streamRes as unknown as { workflow_run?: unknown }).workflow_run,
        );
        // Doors (v1.199.0): read off the stream result defensively — the
        // done-frame decode in useChatStream whitelists fields, so this cast
        // starts carrying data the moment the hook copies `doors` through.
        const doors = doorsFrom(
          (streamRes as unknown as { doors?: unknown }).doors,
        );
        // v1.499.0 (leap 3, Phase 3): "Is Hartleys a client?" — read off the
        // stream result defensively like doors (the hook whitelists the done
        // frame's fields; it hands `client_question` on as `clientQuestion`).
        // MIRROR NOTE: the POST lane's receiptPost below decodes the same key.
        const clientQuestion = decodeClientQuestion(
          (streamRes as unknown as { clientQuestion?: unknown }).clientQuestion,
        );
        // 17-b: the morning line (the hook hands `review_line` on as
        // `reviewLine`). MIRROR NOTE: receiptPost below decodes the same key.
        const reviewLineStream = decodeReviewLine(
          (streamRes as unknown as { reviewLine?: unknown }).reviewLine,
        );
        // 03-b: the suggestion line (the hook hands `work_notice` on as
        // `workNotice`). MIRROR NOTE: receiptPost below decodes the same key.
        const workNoticeStream = decodeWorkNotice(
          (streamRes as unknown as { workNotice?: unknown }).workNotice,
        );
        // 19-c: the repeat line (the hook hands `repeat_line` on as
        // `repeatLine`). MIRROR NOTE: receiptPost below decodes the same key.
        const repeatLineStream = decodeRepeatLine(
          (streamRes as unknown as { repeatLine?: unknown }).repeatLine,
        );
        // Next leaps 15-a: what the reply was given from memory (the done
        // frame's `used`, whitelisted). MIRROR NOTE: the POST lane's
        // receiptPost below decodes the same key.
        const memoryUsed = decodeMemoryUsed((streamRes as unknown as { used?: unknown }).used);
        const memoryMore = memoryUsed.length
          ? decodeUsedMore((streamRes as unknown as { usedMore?: unknown }).usedMore)
          : 0;
        // The intelligence plan, release 5: what Iron Jarvis checked on the
        // files this reply made (the done frame's `checked`, whitelisted).
        // MIRROR NOTE: the POST lane's receiptPost below decodes the same key.
        const officeAuditStream =
          typeof decodeOfficeAudit === "function"
            ? decodeOfficeAudit((streamRes as unknown as { officeAudit?: unknown }).officeAudit)
            : null;
        const checkedStream =
          decodeChecked((streamRes as unknown as { checked?: unknown }).checked) ??
          (officeAuditStream && typeof officeAuditToCheckedMark === "function"
            ? officeAuditToCheckedMark(officeAuditStream)
            : null);
        // 5b: the once-only offer, or the second model's double-check that
        // started after this reply (the done frame's `double_check`). MIRROR
        // NOTE: the POST lane's receiptPost below decodes the same key.
        const doubleCheckStream = checkedStream
          ? decodeDoubleCheck((streamRes as unknown as { doubleCheck?: unknown }).doubleCheck)
          : null;
        // Adapted (v1.202.0) — the envelope's disclosure rides the message
        // like route/doors. MIRROR NOTE: keep in step with the POST lane's
        // receiptPost below — this exact merge line is where done-frame
        // fields have died silently before (denied_tools, doors — measured).
        const adapted = adaptedFrom(streamRes.adapted);
        // v1.323.0: the reply's own details — guarded, because a test double
        // (or an older hook) may resolve with the reply alone.
        const thinkingText = (streamRes.thinking ?? "").slice(0, THINKING_CAP);
        const turnSteps = streamRes.steps ?? [];
        // v1.327.0: what the turn read besides the conversation (folder
        // rules, @-referenced chats) — decoded again because a test double
        // or an older hook may hand back anything. MIRROR NOTE: the POST
        // lane's receiptPost below carries the same two fields, last.
        const folderRules = decodeFolderRules(streamRes.folderRules);
        const threadRefs = decodeThreadRefs(streamRes.threadRefs);
        // v1.355.0 (G55, G64): what happened around the answer — decoded
        // again for the same reason. MIRROR NOTE: receiptPost carries both.
        const refit = decodeRefit(streamRes.refit);
        const approved = decodeApproved(streamRes.approved);
        // v1.406.0: the brain profile's receipt. MIRROR NOTE: receiptPost
        // carries it too, last.
        const brain = decodeBrainReceipt(streamRes.brain);
        const receipt = {
          at: new Date().toISOString(), // v1.323.0 — the settle time, both lanes
          ...(route ? { route } : {}),
          ...(adapted ? { adapted } : {}),
          ...(deniedTools?.length ? { deniedTools } : {}),
          ...(remembered?.length ? { remembered } : {}),
          // Suggestion (v1.305.0): already whitelisted by the done-frame decode.
          ...(suggestion ? { suggestion } : {}),
          // Settings cards (redesign S3/S4): whitelisted by the same decode.
          ...(configCards?.length ? { configCards } : {}),
          // Trust (v1.298.0): only a LOW posture lands on the message — a
          // "full" would be noise on every reply, and absent is today's look.
          ...(trust === "low"
            ? {
                trust,
                ...(trustReason ? { trustReason } : {}),
                ...(trustNote ? { trustNote } : {}),
              }
            : {}),
          // Usage (v1.300.0): already whitelisted by the done-frame decode.
          ...(turnUsage ? { usage: turnUsage } : {}),
          ...(madeDocs?.length ? { documents: madeDocs } : {}),
          ...(wfRun ? { workflowRun: wfRun } : {}),
          ...(doors ? { doors } : {}),
          // v1.499.0: the client question (decoded above). MIRROR NOTE.
          ...(clientQuestion ? { clientQuestion } : {}),
          // 17-b: the morning line (decoded above). MIRROR NOTE.
          ...(reviewLineStream ? { reviewLine: reviewLineStream } : {}),
          // 03-b: the suggestion line (decoded above). MIRROR NOTE.
          ...(workNoticeStream ? { workNotice: workNoticeStream } : {}),
          // 19-c: the repeat line (decoded above). MIRROR NOTE.
          ...(repeatLineStream ? { repeatLine: repeatLineStream } : {}),
          // Next leaps 15-a: what the reply was given from memory. MIRROR NOTE.
          ...(memoryUsed.length ? { used: memoryUsed } : {}),
          ...(memoryMore ? { usedMore: memoryMore } : {}),
          // Release 5 of the intelligence plan: what was checked. MIRROR NOTE.
          ...(checkedStream ? { checked: checkedForSave(checkedStream) } : {}),
          ...(officeAuditStream ? { officeAudit: officeAuditStream } : {}),
          ...(doubleCheckStream ? { doubleCheck: doubleCheckForSave(doubleCheckStream) } : {}),
          // v1.323.0: the reply's own details (kept last: the trust pin reads
          // the head of this object).
          ...(thinkingText ? { thinking: thinkingText } : {}),
          ...(thinkingText && streamRes.thinkingMs
            ? { thinkingSeconds: Math.max(1, Math.round(streamRes.thinkingMs / 1000)) }
            : {}),
          ...(streamRes.truncated ? { truncated: true } : {}),
          // v1.378.0 review: a declined nudge's sentence — no Regenerate.
          ...(streamRes.refused ? { refused: true } : {}),
          ...(turnSteps.length ? { steps: turnSteps } : {}),
          ...(streamRes.timing ? { timing: streamRes.timing } : {}),
          ...(streamRes.resources?.length ? { appResources: streamRes.resources } : {}),
          // v1.327.0 (kept last, the receipt rule): folder rules + chats read.
          ...(folderRules.length ? { folderRules } : {}),
          ...(threadRefs.length ? { threadRefs } : {}),
          // v1.355.0 (after those two, the receipt rule): left out to fit,
          // and the approvals given.
          ...(refit ? { refit } : {}),
          ...(approved.length ? { approved } : {}),
          // v1.406.0 (kept last, the receipt rule): the brain profile.
          ...(brain ? { brain } : {}),
        };
        const full: ChatMessage[] = [
          ...history,
          ...steerBubbles,
          {
            role: "assistant",
            content: finalReply,
            // Third plan point 1: the reply carries its turn's name (before
            // the receipt, whose fields are kept last).
            turnId,
            ...(toolsUsed.length ? { toolsUsed } : {}),
            ...(sources.length ? { sources } : {}),
            ...(workRows.length ? { workRows } : {}),
            ...(meaningOffer ? { meaningOffer: true } : {}),
            ...(via ? { viaProvider: via } : {}),
            ...receipt,
          },
        ];
        // The turn crystallized into a workflow proposal (v1.120.0): commit
        // the card instead of prose. Checked before escalate — a validated
        // draft must not be discarded by a stray escalate in the same reply.
        if (workflowDraft) {
          const done: ChatMessage[] = [
            ...history,
            ...steerBubbles,
            {
              role: "assistant",
              content:
                (reply ?? "").trim() || "Here's that as a reusable workflow:",
              turnId,
              workflowDraft,
              // Earlier rounds of THIS turn may have run tools — their
              // provenance must survive the draft exit like any other turn.
              ...(toolsUsed.length ? { toolsUsed } : {}),
              ...(sources.length ? { sources } : {}),
              ...(workRows.length ? { workRows } : {}),
              ...(meaningOffer ? { meaningOffer: true } : {}),
              ...(via ? { viaProvider: via } : {}),
              ...receipt,
            },
          ];
          setMessages(done);
          queueSave(done);
          if (!opts.quietly) showDocPreview(madeDocs); // docs written before the exit still count
          return;
        }
        // Third plan point 3: a quiet rebuild never hands off again (the
        // agent run started when the reply first ended); the chat goes back
        // to the line it had.
        if (escalate && opts.quietly) {
          setMessages(opts.quietly);
          return;
        }
        // ONE SURFACE (v1.108.0): the turn decided it needs the full agent, so
        // re-run the SAME message as a session instead of handing the user a
        // reply that tells them to go flip a switch. The user's bubble and the
        // attachment chips are already committed, hence escalatedFrom.
        if (escalate) {
          const lastUser = [...history].reverse().find((m) => m.role === "user");
          setMessages(history);
          void sendAgent(lastUser?.content ?? "", {
            escalatedFrom: {
              atts,
              reason: escalateReason || "this one needs the full agent",
              turnId, // third plan point 1: the hand-off line is this turn's reply
            },
            // The turn's own validated roster pick (v1.139.0); null/absent
            // keeps the builder default.
            ...(escalateAgent ? { agentType: escalateAgent } : {}),
            // v1.344.0: what this turn already ran rides into the session.
            ...(priorToolResults?.length ? { priorToolResults } : {}),
            // 37-b: the talk key's turn: the run's reply is read aloud too.
            ...(speakTurnRef.current ? { spoken: true } : {}),
          });
          return;
        }
        const settled = mergeContinuation(full);
        setMessages(settled);
        queueSave(settled); // the turn is complete — persist it
        if (!opts.quietly) {
          askFollowups(settled, route);
          showDocPreview(madeDocs); // a generated doc appears beside the chat
          maybePopMemory(settled, gen, turnId); // 15-a: MIRROR NOTE — the POST lane below
        }
        return; // streamed successfully
      } catch (e) {
        turnIdRef.current = ""; // v1.278.0: nothing to steer any more
        activeTurnRef.current = null;
        if (chatGenRef.current !== gen) return; // torn down — no fallback
        // Third plan point 3: a quiet rebuild that failed changes nothing —
        // the daemon's plain reply stays, and nothing is said.
        if (opts.quietly) {
          setMessages(opts.quietly);
          return;
        }
        // Third plan CS3 (decision G8) + C6-D1: silence (60s stall) OR a
        // mid-turn transport drop (`StreamError.offline`) does not mean the
        // turn stopped — the daemon owns the turn and may still be running or
        // may have just finished, so ask Iron Jarvis before declaring failure.
        let silenceGone = false; // the daemon says the reply is not running
        let silenceUnanswered = false; // ...or could not be asked at all
        if (e instanceof StreamError && (e.stalled || e.offline)) {
          const found = await lookupTurn(get, turnId);
          if (chatGenRef.current !== gen) return;
          const st = found.known ? (found.turn.status ?? "") : "";
          const running = found.known && (found.turn.running === true || st === "running");
          // Fourth review DT2: a reply that FAILED or was cut off ended too —
          // its replay ends in its own error, so the whole text is kept and
          // the failure line says the reply's own reason, with Retry.
          const ended =
            found.known &&
            !running &&
            (st === "done" || st === "stopped" || st === "error" || st === "interrupted");
          if ((running || ended) && !opts.afterSilence) {
            // Follow it again, ONCE: the replay rebuilds the reply so far and
            // carries on live; a finished one is shown whole. The cut text is
            // never saved as this reply.
            if (running) setNotice(LOST_CONTACT_WORDS);
            await completeChat(history, atts, { ...opts, rejoin: turnId, afterSilence: true });
            setNotice((n) => (n === LOST_CONTACT_WORDS ? null : n));
            return;
          }
          if (running || ended) {
            // Contact was lost twice: still no Retry over a reply that runs
            // (or ran) — Iron Jarvis writes it into this chat itself. "Still
            // working" only for a reply that is still running (DT2).
            setMessages(history);
            setNotice(running ? STILL_WORKING_AWAY_WORDS : ENDED_AWAY_WORDS);
            return;
          }
          if (found.known || found.reachable) {
            if (e.stalled) silenceGone = true;
          } else {
            silenceUnanswered = true;
            unreachableTurnRef.current = {
              conv: convGenRef.current,
              turnId,
              history,
              atts,
              opts: { ...opts, afterSilence: false },
            };
          }
        }

        // A non-streaming re-POST re-runs the WHOLE turn from round 0. When the
        // stream already committed server-side work (streamed a token or ran a
        // tool), that would DOUBLE-execute the turn's tools (double credit spend,
        // duplicate writes/sends). So only fall back when the streaming endpoint
        // is genuinely ABSENT (an old daemon → 404/405) AND nothing was committed
        // — i.e. the server did zero work. Every other failure (committed work,
        // or an honest in-band provider error) is surfaced, never silently rerun;
        // the user-initiated Retry button remains the explicit way to re-send.
        const se = e instanceof StreamError ? e : null;
        const committed = se?.committed ?? false;
        const status = se?.status ?? (e instanceof ApiError ? e.status : 0);
        // v1.336.0: a REJOIN never falls back to asking again — a turn the
        // daemon no longer knows (404) is a failed turn, offered as Retry.
        const endpointMissing = !opts.rejoin && (status === 404 || status === 405);
        if (committed || !endpointMissing) {
          // Preserve what the user already watched stream in — dropping it reads
          // like a crash. Keep it as an interrupted bubble (Retry re-runs from the
          // clean `history`, which doesn't include this partial).
          await new Promise<void>((r) => window.setTimeout(r, 0)); // tool flush
          if (chatGenRef.current !== gen) return;
          // v1.435.0 review: Local only changed from chat before the turn
          // failed or was stopped — the daemon already wrote the chat, so the
          // switch follows it BEFORE the save below (no done frame, no card).
          followLocalOnly(localOnlyFromTools(streamToolsRef.current));
          const partial = (se?.partial ?? "").trim();
          const sources = extractWebSources(streamToolsRef.current);
          const workRows = extractWorkRows(streamToolsRef.current); // 13-b
          const meaningOffer = extractMeaningOffer(streamToolsRef.current); // 16-a
          // v1.510.0 (second review, L4): a turn that failed AFTER its steps
          // ran keeps them — the failed reply carries its step cards, the
          // steps that ran and the files they made or changed (the files
          // list beside the chat shows them, with their Undo), and the
          // daemon's sentence of what it kept stands in for words the turn
          // never wrote. Nothing changes for a failure before any step.
          const keptNote = (se?.keptNote ?? "").trim();
          const keptDocs = (se?.documents ?? []).filter(Boolean);
          const keptTools = (se?.toolsUsed ?? []).filter(Boolean);
          const keptSteps = se?.steps ?? [];
          const keptWork = keptNote
            ? {
                ...(keptTools.length ? { toolsUsed: keptTools } : {}),
                ...(keptSteps.length ? { steps: keptSteps } : {}),
                ...(keptDocs.length ? { documents: keptDocs } : {}),
              }
            : null;
          const withPartial: ChatMessage[] =
            partial || keptWork
              ? [
                  ...history,
                  {
                    role: "assistant",
                    content: partial || keptNote,
                    ...(partial ? { interrupted: true } : {}),
                    ...(sources.length ? { sources } : {}),
                    ...(workRows.length ? { workRows } : {}),
                    ...(meaningOffer ? { meaningOffer: true } : {}),
                    // v1.378.0 review: the rest was declined (typed fix_kind).
                    ...(isRefusal(failureFacts(e)) ? { refused: true } : {}),
                    ...(keptWork ?? {}),
                    turnId, // third plan point 1: the cut reply is this turn's
                  },
                ]
              : history;
          if (partial || keptWork) setMessages(withPartial);
          if (keptDocs.length) showDocPreview(keptDocs);
          if (se?.offline || (e instanceof ApiError && e.status === 0 && !se) || silenceUnanswered)
            setOffline(true);
          else {
            // v1.354.0 (G28): the daemon's plain sentence ("OpenRouter
            // refused your key. Update it in Settings › Connections.") — the
            // words a failed run's summary ends with — with its masked
            // technical text on the line's hover only (lib/failureLine). A
            // failure without a title keeps its message, as before.
            // Third plan CS3: after a silence, what the daemon said about it.
            const line = silenceGone ? SILENCE_GONE_WORDS : turnErrorText(e);
            // v1.355.0 (G29): the headline and the press ride with the line.
            errorTechRef.current = {
              text: line,
              technical: turnErrorTechnical(e),
              ...failureFacts(e),
              // v1.510.0 (L4): the daemon's sentence of what the turn kept.
              ...(keptNote ? { kept: keptNote } : {}),
            };
            setError(line);
          }
          // v1.332.0: a "local only" refusal names the provider it did not
          // send to, so the row can offer to send it there once.
          setLocalRefusal(localOnlyRefusalFrom(e));
          setFailedTurn({ history, atts });
          // The failed turn must survive navigation: persist the typed message
          // (+ the interrupted partial) through the same autosave path a
          // completed turn uses, and put the message back in the composer.
          queueSave(withPartial);
          // v1.355.0 (G29): the line says the message is back in the box.
          if (restoreComposerDraft(history)) {
            errorTechRef.current = { ...errorTechRef.current, draftBack: true };
          }
          // v1.499.3: a steer note the FAILED turn never read goes back in the
          // box too (after the restored message), as it does after a finished
          // turn. A failure used to drop it.
          const unreadOnFail = se?.unreadSteers ?? [];
          if (unreadOnFail.length) {
            const inBox = composer.get().text.trim();
            composer.setText([...(inBox ? [inBox] : []), ...unreadOnFail].join("\n"));
            setSteerBack("failed");
          }
          return;
        }
        // else: /chat/stream is absent on a reachable daemon → safe to fall back.
      }

      // --- Fallback: the direct /chat POST (only when /chat/stream is absent) ---
      const res = await post<ChatResponse>("/chat", body);
      if (chatGenRef.current !== gen) return; // "New chat" happened mid-flight
      if (res.context) setContextUsage(res.context);
      const toolsUsed = (res.tools_used ?? []).filter((t) => Boolean(t));
      const reply = (res.reply ?? "").trim() || "(no response)";
      const viaPost = servedByOther(res.provider);
      // Accountability fields (v1.165.0) — the POST lane's copy of the stream
      // lane's `receipt`. MIRROR NOTE: keep in step with the stream path above.
      const deniedPost = (res.denied_tools ?? []).filter(Boolean);
      // Contract 2 (v1.170.0) — the POST lane's copy of the stream lane's
      // workflow_run handling. MIRROR NOTE: keep in step with the stream path.
      const wfRunPost = workflowRunFrom(res.workflow_run);
      // Doors (v1.199.0) — the POST lane's copy of the stream lane's doors
      // handling. MIRROR NOTE: keep in step with the stream path above.
      const doorsPost = doorsFrom(res.doors);
      // Adapted (v1.202.0) — the POST lane's copy of the stream lane's
      // adapted handling. MIRROR NOTE: keep in step with the stream path.
      const adaptedPost = adaptedFrom(res.adapted);
      // Usage (v1.300.0) — the POST lane's copy of the stream lane's decode.
      const usagePost = turnUsageFrom(res.usage);
      // Suggestion (v1.305.0) — the POST lane's copy of the stream lane's
      // whitelist decode. MIRROR NOTE: keep in step with the stream path.
      const suggestionPost = decodeSuggestion(res.suggestion);
      // Settings cards (redesign S3/S4) — MIRROR NOTE: keep in step.
      const configCardsPost = decodeConfigCards(res.config_cards);
      followLocalOnlyCards(configCardsPost); // v1.435.0 (D3) — MIRROR NOTE: the stream lane above
      // v1.323.0: the POST lane's copy of the stream lane's reply details.
      const thinkingPost =
        typeof (res as { thinking?: unknown }).thinking === "string"
          ? ((res as { thinking?: string }).thinking ?? "").slice(0, THINKING_CAP)
          : "";
      // v1.327.0: the POST lane's copy of the stream lane's folder rules and
      // chats read. MIRROR NOTE: keep in step with the stream path above.
      const folderRulesPost = decodeFolderRules((res as { folder_rules?: unknown }).folder_rules);
      const threadRefsPost = decodeThreadRefs((res as { thread_refs?: unknown }).thread_refs);
      // v1.355.0 (G55, G64): MIRROR NOTE — the stream lane's receipt above.
      // This lane never asks, so `approved` is [] here today; decoded anyway.
      const refitPost = decodeRefit((res as { refit?: unknown }).refit);
      const approvedPost = decodeApproved((res as { approved?: unknown }).approved);
      // v1.406.0: MIRROR NOTE — the stream lane's `brain` above.
      const brainPost = decodeBrainReceipt((res as { brain?: unknown }).brain);
      // v1.499.0: the POST lane's copy of the stream lane's client question
      // (`client_question`, always present, null when nothing is asked).
      // MIRROR NOTE: keep in step with the stream path above.
      const clientQuestionPost = decodeClientQuestion(res.client_question);
      // 17-b: the POST lane's copy of the stream lane's morning line
      // (`review_line`, always present, null when there is nothing to say).
      // MIRROR NOTE: keep in step with the stream path above.
      const reviewLinePost = decodeReviewLine(res.review_line);
      // 03-b: the POST lane's copy of the stream lane's suggestion line
      // (`work_notice`, always present, null when there is nothing to say).
      // MIRROR NOTE: keep in step with the stream path above.
      const workNoticePost = decodeWorkNotice(res.work_notice);
      // 19-c: the POST lane's copy of the stream lane's repeat line
      // (`repeat_line`, always present, null when there is nothing to say).
      // MIRROR NOTE: keep in step with the stream path above.
      const repeatLinePost = decodeRepeatLine(res.repeat_line);
      // Next leaps 15-a: the POST lane's copy of the stream lane's `used`
      // (always present, [] when nothing). MIRROR NOTE: keep in step.
      const usedPost = decodeMemoryUsed((res as { used?: unknown }).used);
      const usedMorePost = usedPost.length ? decodeUsedMore((res as { used_more?: unknown }).used_more) : 0;
      // The intelligence plan, release 5: the POST lane's copy of the stream
      // lane's `checked` (present only for a reply that made a file).
      // MIRROR NOTE: keep in step.
      const officeAuditPost =
        typeof decodeOfficeAudit === "function"
          ? decodeOfficeAudit((res as { office_audit?: unknown }).office_audit)
          : null;
      const checkedPost =
        decodeChecked((res as { checked?: unknown }).checked) ??
        (officeAuditPost && typeof officeAuditToCheckedMark === "function"
          ? officeAuditToCheckedMark(officeAuditPost)
          : null);
      // 5b: MIRROR NOTE — the stream lane's `double_check` above.
      const doubleCheckPost = checkedPost ? decodeDoubleCheck((res as { double_check?: unknown }).double_check) : null;
      const receiptPost = {
        at: new Date().toISOString(), // v1.323.0 — the settle time, both lanes
        ...(thinkingPost ? { thinking: thinkingPost } : {}),
        ...((res as { truncated?: unknown }).truncated === true ? { truncated: true } : {}),
        // v1.378.0 review: MIRROR NOTE — the stream lane's `refused` above.
        ...((res as { refused?: unknown }).refused === true ? { refused: true } : {}),
        ...(res.route ? { route: res.route } : {}),
        ...(adaptedPost ? { adapted: adaptedPost } : {}),
        ...(deniedPost.length ? { deniedTools: deniedPost } : {}),
        ...(res.remembered?.length ? { remembered: res.remembered } : {}),
        ...(suggestionPost ? { suggestion: suggestionPost } : {}),
        ...(configCardsPost.length ? { configCards: configCardsPost } : {}),
        // Trust (v1.298.0) — the POST lane's copy of the stream lane's rule.
        ...(res.trust === "low"
            ? {
                trust: res.trust,
                ...(typeof res.trust_reason === "string" && res.trust_reason
                  ? { trustReason: res.trust_reason }
                  : {}),
                ...(typeof res.trust_note === "string" && res.trust_note
                  ? { trustNote: res.trust_note }
                  : {}),
              }
            : {}),
        ...(usagePost ? { usage: usagePost } : {}),
        ...(res.documents?.length ? { documents: res.documents } : {}),
        ...(wfRunPost ? { workflowRun: wfRunPost } : {}),
        ...(doorsPost ? { doors: doorsPost } : {}),
        // v1.499.0: the client question. MIRROR NOTE: the stream lane's.
        ...(clientQuestionPost ? { clientQuestion: clientQuestionPost } : {}),
        // 17-b: the morning line. MIRROR NOTE: the stream lane's.
        ...(reviewLinePost ? { reviewLine: reviewLinePost } : {}),
        // 03-b: the suggestion line. MIRROR NOTE: the stream lane's.
        ...(workNoticePost ? { workNotice: workNoticePost } : {}),
        // 19-c: the repeat line. MIRROR NOTE: the stream lane's.
        ...(repeatLinePost ? { repeatLine: repeatLinePost } : {}),
        // Next leaps 15-a: what the reply was given from memory. MIRROR NOTE.
        ...(usedPost.length ? { used: usedPost } : {}),
        ...(usedMorePost ? { usedMore: usedMorePost } : {}),
        // Release 5 of the intelligence plan: what was checked. MIRROR NOTE.
        ...(checkedPost ? { checked: checkedForSave(checkedPost) } : {}),
        ...(officeAuditPost ? { officeAudit: officeAuditPost } : {}),
        ...(doubleCheckPost ? { doubleCheck: doubleCheckForSave(doubleCheckPost) } : {}),
        // v1.324.0: the apps' resources this turn read (whitelisted).
        ...(decodeResourceReceipts((res as { resources?: unknown }).resources).length
          ? { appResources: decodeResourceReceipts((res as { resources?: unknown }).resources) }
          : {}),
        // v1.327.0 — the POST lane's copy of the stream lane's folder rules
        // and chats read (whitelisted, kept last). MIRROR NOTE: keep in step.
        ...(folderRulesPost.length ? { folderRules: folderRulesPost } : {}),
        ...(threadRefsPost.length ? { threadRefs: threadRefsPost } : {}),
        ...(refitPost ? { refit: refitPost } : {}),
        ...(approvedPost.length ? { approved: approvedPost } : {}),
        ...(brainPost ? { brain: brainPost } : {}),
      };
      const full: ChatMessage[] = [
        ...history,
        {
          role: "assistant",
          content: reply,
          turnId, // third plan point 1 — MIRROR NOTE: the stream lane stamps it too
          ...(toolsUsed.length ? { toolsUsed } : {}),
          ...(viaPost ? { viaProvider: viaPost } : {}),
          ...receiptPost,
        },
      ];
      if (res.workflow_draft) {
        // NOT the pre-defaulted `reply` ("(no response)" is truthy) — the raw
        // wire value decides whether the caption fallback fires.
        const caption =
          (res.reply ?? "").trim() || "Here's that as a reusable workflow:";
        const done: ChatMessage[] = [
          ...history,
          {
            role: "assistant",
            content: caption,
            turnId,
            workflowDraft: res.workflow_draft,
            // Earlier rounds of THIS turn may have run tools — their
            // provenance must survive the draft exit like any other turn.
            // MIRROR NOTE: the stream lane's draft exit spreads its full
            // `...receipt`; this spread must stay in step, or a turn that
            // earned a door/route/document in round 0 and crystallized a
            // draft in round 1 silently loses them on the fallback lane
            // (v1.199.0 — this exact drop shipped for route/documents/doors).
            // receiptPost already carries workflowRun, so no separate spread.
            ...(toolsUsed.length ? { toolsUsed } : {}),
            ...(viaPost ? { viaProvider: viaPost } : {}),
            ...receiptPost,
          },
        ];
        setMessages(done);
        queueSave(done);
        if (!ttsStreamStartedRef.current) tts.speak(caption, speakTurnRef.current);
        showDocPreview(res.documents);
        return;
      }
      if (res.escalate) {
        const lastUser = [...history].reverse().find((m) => m.role === "user");
        setMessages(history);
        void sendAgent(lastUser?.content ?? "", {
          escalatedFrom: {
            atts,
            reason: res.escalate_reason || "this one needs the full agent",
            turnId, // MIRROR NOTE: the stream lane's hand-off names it too
          },
          // The turn's own validated roster pick (v1.139.0); null/absent
          // keeps the builder default.
          ...(res.escalate_agent ? { agentType: res.escalate_agent } : {}),
          // 37-b: MIRROR NOTE, the stream lane carries it the same way.
          ...(speakTurnRef.current ? { spoken: true } : {}),
        });
        return;
      }
      setMessages(mergeContinuation(full));
      // Nothing streamed on this path (endpoint absent), so this is the first and
      // only speak — no risk of re-voicing sentences speakMore already spoke.
      if (!ttsStreamStartedRef.current) tts.speak(reply, speakTurnRef.current); // 37-b: the talk key's turn
      queueSave(mergeContinuation(full)); // the turn is complete — persist it
      showDocPreview(res.documents); // a generated doc appears beside the chat
      if (!opts.quietly) maybePopMemory(mergeContinuation(full), gen, turnId); // 15-a: MIRROR NOTE — the stream lane
    } catch (e) {
      if (chatGenRef.current !== gen) return;
      // Keep the typed thread intact — only surface the failure (a 502 carries
      // the provider's own message, e.g. a rate limit, in `detail`). Remember
      // the exact turn (history + attachments) so Retry can re-send it — the
      // attachments are NOT consumed on failure.
      // v1.355.0 integrate (G29 + G28 on this lane): the 502 body carries the
      // SAME title / fix / technical / fix_kind the stream's error frame
      // does; read them so this lane's line is the stream lane's headline,
      // folded details and press (it showed `detail` alone). MIRROR NOTE.
      const postFail = postFailureFields(e);
      const postLine = turnErrorText(postFail);
      if (e instanceof ApiError && e.status === 0) setOffline(true);
      else setError(postLine);
      setLocalRefusal(localOnlyRefusalFrom(e)); // v1.332.0: the POST lane's 409
      setFailedTurn({ history, atts });
      // Persist the typed message so navigating away doesn't lose it, and
      // restore it to the composer for an immediate edit/resend.
      queueSave(history);
      // v1.355.0 (G29): and say so on this path's own line; the 502's
      // technical text rides the hover / Details exactly as on the stream.
      errorTechRef.current = {
        text: postLine,
        technical: turnErrorTechnical(postFail),
        ...failureFacts(postFail),
        ...(restoreComposerDraft(history) ? { draftBack: true } : {}),
      };
    } finally {
      if (chatGenRef.current === gen) {
        sendingRef.current = false;
        turnChoiceRef.current = null;
        activeTurnRef.current = null;
        busyRef.current = false;
        setChatBusy(false);
        // Return focus so the next message is type-ready without a click.
        inputRef.current?.focus();
      }
    }
  }
  const streamWakeRef = useRef(stream);
  streamWakeRef.current = stream;
  completeChatRef.current = completeChat;
  queueSaveWakeRef.current = queueSave;
  restoreDraftWakeRef.current = restoreComposerDraft;

  // C6-D1: OS sleep/wake and network-return recovery for Main Chat.
  // On sleep/wake (`ij-power-resume` or `ij-service-ready` with `reason:"resume"`),
  // abort a half-open live stream immediately and probe `lookupTurn` to rejoin
  // `turnIdRef.current` instead of hanging up to 60s on STREAM_STALL_MS.
  // On `online` / `ij-service-ready`, retry `lookupTurn` for any previously
  // unreachable turn so a turn that finished or kept running while offline
  // rejoins automatically instead of forcing a duplicate Retry.
  useEffect(() => {
    if (typeof window === "undefined") return;
    wakeMountedRef.current = true;
    const recover = (forceReopen: boolean) => {
      if (!wakeMountedRef.current) return;
      const liveId = turnIdRef.current;
      const active = activeTurnRef.current;
      if (forceReopen && liveId && active && active.turnId === liveId && !active.opts.quietly) {
        const conv = convGenRef.current;
        chatGenRef.current += 1;
        const wakeGen = chatGenRef.current;
        turnIdRef.current = "";
        activeTurnRef.current = null;
        const liveStream = streamWakeRef.current;
        const partial = (liveStream.textStore?.get() ?? liveStream.text).trim();
        liveStream.abort();
        void lookupTurn(get, liveId).then((found) => {
          if (!wakeMountedRef.current || chatGenRef.current !== wakeGen || convGenRef.current !== conv) return;
          const st = found.known ? (found.turn.status ?? "") : "";
          const running = found.known && (found.turn.running === true || st === "running");
          const ended =
            found.known &&
            !running &&
            (st === "done" || st === "stopped" || st === "error" || st === "interrupted");
          if (running || ended) {
            setOffline(false);
            setError(null);
            setFailedTurn(null);
            if (running) setNotice(LOST_CONTACT_WORDS);
            sendingRef.current = true;
            void completeChatRef.current?.(active.history, active.atts, {
              ...active.opts,
              rejoin: liveId,
              afterSilence: true,
            })?.finally(() => {
              if (wakeMountedRef.current) {
                setNotice((n) => (n === LOST_CONTACT_WORDS ? null : n));
              }
            });
            return;
          }
          if (!found.known && !found.reachable) {
            unreachableTurnRef.current = {
              conv,
              turnId: liveId,
              history: active.history,
              atts: active.atts,
              opts: { ...active.opts, afterSilence: false },
            };
            sendingRef.current = false;
            busyRef.current = false;
            setChatBusy(false);
            setOffline(true);
            setFailedTurn({ history: active.history, atts: active.atts });
            return;
          }
          const withPartial: ChatMessage[] = partial
            ? [
                ...active.history,
                { role: "assistant", content: partial, interrupted: true, turnId: liveId },
              ]
            : active.history;
          if (partial) setMessages(withPartial);
          queueSaveWakeRef.current(withPartial);
          const draftBack = restoreDraftWakeRef.current(active.history);
          errorTechRef.current = {
            text: SILENCE_GONE_WORDS,
            technical: "",
            ...(draftBack ? { draftBack: true } : {}),
          };
          sendingRef.current = false;
          busyRef.current = false;
          setChatBusy(false);
          setFailedTurn({ history: active.history, atts: active.atts });
          setError(SILENCE_GONE_WORDS);
        });
        return;
      }
      const pending = unreachableTurnRef.current;
      if (!pending || turnIdRef.current || busyRef.current || sendingRef.current || wakeProbeRef.current) {
        return;
      }
      if (pending.conv !== convGenRef.current) {
        unreachableTurnRef.current = null;
        return;
      }
      const probeGen = chatGenRef.current;
      wakeProbeRef.current = true;
      void lookupTurn(get, pending.turnId)
        .then((found) => {
          if (
            !wakeMountedRef.current ||
            unreachableTurnRef.current !== pending ||
            chatGenRef.current !== probeGen ||
            convGenRef.current !== pending.conv ||
            busyRef.current ||
            sendingRef.current
          ) {
            return;
          }
          if (!found.known && !found.reachable) return;
          unreachableTurnRef.current = null;
          const st = found.known ? (found.turn.status ?? "") : "";
          const running = found.known && (found.turn.running === true || st === "running");
          const ended =
            found.known &&
            !running &&
            (st === "done" || st === "stopped" || st === "error" || st === "interrupted");
          if (running || ended) {
            setOffline(false);
            setError(null);
            setFailedTurn(null);
            if (running) setNotice(LOST_CONTACT_WORDS);
            sendingRef.current = true;
            void completeChatRef.current?.(pending.history, pending.atts, {
              ...pending.opts,
              rejoin: pending.turnId,
              afterSilence: true,
            })?.finally(() => {
              if (wakeMountedRef.current) {
                setNotice((n) => (n === LOST_CONTACT_WORDS ? null : n));
              }
            });
            return;
          }
          setOffline(false);
        })
        .finally(() => {
          wakeProbeRef.current = false;
        });
    };
    const onPowerResume = () => recover(true);
    const onServiceReady = (ev?: Event) => {
      const reason = (ev as CustomEvent<{ reason?: unknown }> | undefined)?.detail?.reason;
      recover(reason === "resume");
    };
    const onOnline = () => recover(false);
    window.addEventListener("ij-power-resume", onPowerResume);
    window.addEventListener("ij-service-ready", onServiceReady);
    window.addEventListener("online", onOnline);
    return () => {
      wakeMountedRef.current = false;
      window.removeEventListener("ij-power-resume", onPowerResume);
      window.removeEventListener("ij-service-ready", onServiceReady);
      window.removeEventListener("online", onOnline);
    };
  }, []);

  /** MESSAGING (daemon-owned) thread reply: the desktop composer posts through
   *  POST /comm/threads/{id}/send — the daemon persists BOTH sides itself and
   *  also delivers the reply out to the phone, so this path never queueSaves.
   *  The optimistic render is reconciled against the server's stored truth
   *  (an immediate refetch, plus every chat.thread_updated event). */
  async function sendComm(message: string) {
    const gen = chatGenRef.current;
    const id = saveTargetRef.current.id;
    if (!id) {
      sendingRef.current = false;
      return;
    }
    const before = messagesRef.current;
    const history: ChatMessage[] = [
      ...before,
      { role: "user", content: message },
    ];
    setMessages(history); // optimistic — the daemon persists it server-side
    pinnedRef.current = true;
    setShowJump(false);
    setFailedTurn(null);
    setChatBusy(true);
    try {
      const res = await post<ChatResponse & { sent?: boolean }>(
        `/comm/threads/${encodeURIComponent(id)}/send`,
        { text: message },
      );
      if (chatGenRef.current !== gen) return; // conversation moved on
      // The turn ran and persisted, but the outbound copy never reached the
      // phone — say so instead of letting the banner's promise quietly break.
      if (res.sent === false)
        setError(
          "Saved to the conversation, but delivery to your phone failed. Check the destination on the Notifications page.",
        );
      const toolsUsed = (res.tools_used ?? []).filter((t) => Boolean(t));
      const reply = (res.reply ?? "").trim() || "(no response)";
      if (res.escalate) {
        // The daemon runs the escalated session SERVER-SIDE (it has to reply
        // to the phone too) — never spawn the browser's own agent path here.
        // The finished answer lands via chat.thread_updated; until then the
        // hand-off note keeps the wait honest.
        setMessages([
          ...history,
          {
            role: "assistant",
            content: "",
            escalated:
              res.escalate_reason ||
              "the full reply will land here and on your phone",
            // NO escalatedTo here: POST /comm/threads/{id}/send spawns its
            // long-standing supervisor default (routes/comm.py) and does NOT
            // read escalate_agent — naming the turn's pick would put a
            // specialist's name on a session the supervisor actually runs.
          },
        ]);
        return;
      }
      setMessages([
        ...history,
        {
          role: "assistant",
          content: reply,
          ...(toolsUsed.length ? { toolsUsed } : {}),
        },
      ]);
      tts.speak(reply); // no-op unless spoken replies are on
      // Reconcile with the daemon's stored truth right away (it has already
      // persisted both sides) — via GET, never a PUT.
      void refetchCommThread();
    } catch (e) {
      if (chatGenRef.current !== gen) return;
      // The send never reached the phone lane: roll the optimistic bubble back
      // (the daemon stored nothing) and hand the text back to the composer.
      setMessages(before);
      if (e instanceof ApiError && e.status === 0) setOffline(true);
      else setError(e instanceof ApiError ? e.message : String(e));
      inputFromVoiceRef.current = false; // programmatic restore, never voice
      if (!composer.get().text.trim()) composer.setText(message);
    } finally {
      sendingRef.current = false;
      if (chatGenRef.current === gen) {
        setChatBusy(false);
        inputRef.current?.focus();
      }
    }
  }

  /** CHAT MODE: append the user's message and run one completion. */
  async function sendChat(
    message: string,
    opts: {
      queued?: QueuedMessage;
      editBefore?: ChatMessage[] | null;
      cloudOnce?: string;
      pickUpItem?: string;
      compareWith?: string;
    } = {},
  ) {
    // v1.323.0 / FE-P2-1: the draft's words are now a message — cancel any
    // pending debounced write and clear the draft so it is never restored.
    if (!opts.queued && saveTargetRef.current.id) {
      cancelDraftTimer();
      clearDraft(saveTargetRef.current.id);
    }
    // v1.325.0: a QUEUED message carries what was in the box when it was
    // queued; the box now holds whatever the user has typed since.
    const q = opts.queued;
    const atts = q ? q.files : attachments;
    if (!q) setAttachments([]); // chips are consumed by this message
    // v1.324.0: so are the apps' resources — read by the daemon for THIS turn.
    const appRes = q ? q.appRes : appResources;
    if (!q) setAppResources([]);
    const page = q ? q.page : pageCtx;
    if (!q) setPageCtx(null);
    // v1.328.0: and so are the chats picked with "@" (a queued message keeps
    // its own). They ride the user message so a Try again sends them again.
    const refs = q ? q.refs : chatRefsRef.current;
    if (!q) {
      setChatRefs([]);
      setChatRefNote("");
    }
    const userMsg: ChatMessage = {
      role: "user",
      content: message,
      at: new Date().toISOString(),
      ...(page ? { pageContext: page } : {}),
      // 04-b: the open item a per-item Continue picked (never from the box).
      ...(opts.pickUpItem ? { pickUpItem: opts.pickUpItem } : {}),
      // 04-d: the earlier piece the card's Compare named (never from the box).
      ...(opts.compareWith ? { compareWith: opts.compareWith } : {}),
      // Saved as id + title only: the age shown in the menu and on the chip is
      // for telling chats apart at pick time, not part of the conversation.
      ...(refs.length ? { chatRefs: refs.map((r) => ({ id: r.id, title: r.title })) } : {}),
      ...(appRes.length
        ? { appResources: appRes.map((r) => ({ pack: r.pack, uri: r.uri, ok: true, note: r.title || r.name || "" })) }
        : {}),
      ...(atts.length
        ? {
            attachmentNames: atts.map((a) => a.name),
            attachmentPaths: atts.map((a) => a.path),
          }
        : {}),
    };
    // v1.325.0: an EDITED message keeps what it replaced as another version
    // (‹ 1/2 ›) — only when the thread is still exactly the cut the edit made.
    const before = opts.editBefore;
    const history =
      before && before.length > messages.length && messages.every((m, k) => m === before[k])
        ? forkTail(before, messages.length, [userMsg]).messages
        : [...messages, userMsg];
    await completeChat(history, atts, opts.cloudOnce ? { cloudOnce: opts.cloudOnce } : {});
  }

  // v1.325.0: FILE A TRY AGAIN once its turn is over. The new reply (or the
  // partial a Stop kept) becomes the live version and the one it replaced is
  // kept beside it; a try that failed with nothing to show puts the old reply
  // back. A turn that handed itself to an agent keeps today's behaviour.
  useEffect(() => {
    const f = pendingForkRef.current;
    if (!f || chatBusy) return;
    pendingForkRef.current = null;
    if (convGenRef.current !== f.conv) return;
    const cur = messages;
    const tail = cur.slice(f.index);
    let next: ChatMessage[] | null = null;
    const lastOfTail = tail[tail.length - 1];
    if (tail.length > 0 && lastOfTail.role === "assistant" && stoppedRef.current && !lastOfTail.interrupted) {
      // Stopped before the first word ("Stopped."): nothing new to keep.
      next = [...cur.slice(0, f.index), ...f.oldTail];
    } else if (tail.length > 0 && lastOfTail.role === "assistant") {
      next = forkTail([...cur.slice(0, f.index), ...f.oldTail], f.index, tail).messages;
    } else if (tail.length === 0 && failedTurn) {
      next = [...cur, ...f.oldTail];
      setFailedTurn(null); // the earlier reply is back; Try again is the way to retry
    }
    if (!next) return;
    messagesRef.current = next;
    setMessages(next);
    queueSave(next);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chatBusy, messages, failedTurn]);

  // v1.325.0: SEND THE NEXT QUEUED MESSAGE when a reply finishes cleanly — not
  // after a Stop (an interrupted reply), a failure or an offline daemon: then
  // the queue waits for a press ("Send now").
  const wasBusyRef = useRef(false);
  useEffect(() => {
    const was = wasBusyRef.current;
    wasBusyRef.current = busy;
    if (!was || busy) return;
    const next = queuedRef.current[0];
    if (!next) return;
    const last = messages[messages.length - 1];
    if (stoppedRef.current || failedTurn || error || offline || !last || last.role !== "assistant" || last.interrupted)
      return;
    const rest = queuedRef.current.slice(1);
    queuedRef.current = rest;
    setQueued(rest);
    persistQueue(rest);
    sendQueued(next);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [busy]);

  /**
   * Drop the LAST assistant reply and re-run the completion over the history
   * ending at the preceding user message (chat mode only). The re-run saves
   * through the same single completeChat site, overwriting the thread with the
   * regenerated reply.
   */
  function regenerate(choice?: string, cloudOnce?: string) {
    if (busy) return;
    const msgs = messages;
    const last = msgs[msgs.length - 1];
    if (!last || last.role !== "assistant") return;
    const history = msgs.slice(0, -1);
    const lastUser = history[history.length - 1];
    if (history.length === 0 || lastUser.role !== "user") return;
    // 41-c: a chat working on another computer asks before a reply starts here.
    if (askBeforeSplit(() => regenerate(choice, cloudOnce))) return;
    // v1.332.0: a "local only" chat asks before a Try again leaves this PC.
    if (!cloudOnce && askBeforeCloud(choice ?? null, (p) => regenerate(choice, p))) return;
    setError(null);
    setOffline(false);
    // v1.325.0: the reply being replaced is KEPT as another version — the
    // effect below files it once the new one lands (or puts it back when the
    // new one fails with nothing to show).
    pendingForkRef.current = { conv: convGenRef.current, index: history.length, oldTail: [last] };
    // Re-ground on the SAME attachments the turn carried — otherwise the re-run
    // answers blind while the user bubble still shows the file chip.
    // v1.325.0: `choice` = "Try again with…" another model, for this turn only.
    void completeChat(history, attachmentsOf(lastUser), {
      ...(choice ? { choice } : {}),
      ...(cloudOnce ? { cloudOnce } : {}),
    });
  }

  /** v1.325.0: a selection quoted from a reply joins the box (never sent). */
  function quoteIntoBox(text: string) {
    composer.setText(insertQuote(composer.get().text, quoteBlock(text)));
    inputRef.current?.focus();
  }

  /** v1.325.0: the map's jump — bring message `index` into view. */
  function jumpToMessage(index: number) {
    setMapOpen(false);
    pinnedRef.current = false; // reading back — don't snap to the bottom
    const anchor = document.querySelector(`[data-msg-index="${index}"]`);
    const el = anchor?.firstElementChild ?? null;
    el?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  /** v1.325.0: switch message `index` to another version of the conversation. */
  function switchVersion(index: number, to: number) {
    if (busy) return;
    const next = switchBranch(messagesRef.current, index, to);
    if (next === messagesRef.current) return;
    setFollowups(null); // they answered the version being put away
    messagesRef.current = next;
    setMessages(next);
    queueSave(next);
  }

  /** v1.336.0: keep the waiting messages with the chat on the daemon, so a
   *  reload does not lose them. Best-effort and silent; a chat not saved yet
   *  (or a messaging thread) has nowhere to keep them. */
  function persistQueue(items: QueuedMessage[], target: SaveTarget = saveTargetRef.current) {
    const id = target.id;
    if (!id || target.daemon) return;
    void Promise.resolve()
      .then(() => put(`/chat/threads/${encodeURIComponent(id)}/queue`, { items }))
      .catch(() => {});
  }

  /** v1.325.0: Ctrl+Enter mid-turn — hold the box (words, files, the app and
   *  page chips) and send it after this reply finishes cleanly. */
  function queueFollowup(text: string) {
    const words = text.trim();
    if (!words && attachmentsRef.current.length === 0) return;
    if (uploadingRef.current) {
      setNotice("Wait for the files to finish uploading, then queue the message.");
      return;
    }
    if (queuedRef.current.length >= MAX_QUEUED) {
      setNotice(`Up to ${MAX_QUEUED} messages can wait for this reply. Send or remove one first.`);
      return;
    }
    const item: QueuedMessage = {
      id: mintTurnId(),
      text: words,
      files: attachmentsRef.current,
      appRes: appResources,
      page: pageCtx,
      refs: chatRefsRef.current,
    };
    const next = [...queuedRef.current, item];
    queuedRef.current = next;
    setQueued(next);
    persistQueue(next);
    setAttachments([]);
    setAppResources([]);
    setPageCtx(null);
    setChatRefs([]);
    setChatRefNote("");
    composer.reset();
  }

  /** v1.325.0: take a queued message out — back into the box ("Edit") or gone. */
  function unqueue(id: string, toBox: boolean) {
    const item = queuedRef.current.find((x) => x.id === id);
    if (!item) return;
    const next = queuedRef.current.filter((x) => x.id !== id);
    queuedRef.current = next;
    setQueued(next);
    persistQueue(next);
    if (toBox) putBackInBox([item]);
  }

  /** Queued messages that cannot go out on their own return to the box, ahead
   *  of anything typed since — nothing the user wrote is dropped silently. */
  function putBackInBox(items: QueuedMessage[]) {
    if (!items.length) return;
    const cur = composer.get().text.trim();
    const words = items.map((x) => x.text).filter(Boolean);
    composer.setText([...words, ...(cur ? [cur] : [])].join("\n\n"));
    const files = items.flatMap((x) => x.files);
    if (files.length) setAttachments((prev) => [...files, ...prev]);
    const res = items.flatMap((x) => x.appRes);
    if (res.length) setAppResources((prev) => [...res, ...prev]);
    const page = items.find((x) => x.page)?.page;
    if (page) setPageCtx(page);
    // v1.328.0: their chats come back as chips too, ahead of any picked
    // since (no duplicates, at most CHAT_REFS_MAX).
    const back = items.flatMap((x) => x.refs ?? []);
    if (back.length) {
      let refs: ChatRefPick[] = [];
      for (const r of [...back, ...chatRefsRef.current]) refs = addChatRef(refs, r).next;
      setChatRefs(refs);
    }
  }

  /** v1.325.0: send one queued message — the chat lane only. A messaging
   *  thread, an agent conversation, an @-mention or a pasted key go back to
   *  the box instead: those doors read the box, and the key guard asks first. */
  function sendQueued(item: QueuedMessage) {
    const text = item.text;
    if (
      commMetaRef.current ||
      addresseeRef.current.length > 0 ||
      liveMentionsIn(text).length > 0 ||
      (text && looksLikeSecret(text)) ||
      (!text && item.files.length === 0) ||
      // v1.332.0: a "local only" chat whose model would leave this PC asks
      // first, and nobody is there to answer for a queued message: it goes
      // back to the box, where Enter asks.
      needsCloudAsk(null) !== null ||
      // 41-c: so does one for a chat working on another computer.
      splitAskDue() !== null
    ) {
      putBackInBox([item]);
      inputRef.current?.focus();
      return;
    }
    if (busy || sendingRef.current) {
      const next = [item, ...queuedRef.current];
      queuedRef.current = next;
      setQueued(next);
      persistQueue(next);
      return;
    }
    sendingRef.current = true;
    pinnedRef.current = true;
    setShowJump(false);
    setError(null);
    setOffline(false);
    void sendChat(text, { queued: item });
  }

  /** v1.323.0: CONTINUE the newest reply, cut off by the model's output
   *  limit or by Stop — a hidden "carry on" turn whose answer is merged into
   *  it (lib/continueReply). Plain chat replies only. */
  function continueReply(cloudOnce?: string) {
    if (busy) return;
    const msgs = messages;
    const last = msgs[msgs.length - 1];
    if (!last || last.role !== "assistant" || !(last.truncated || last.interrupted)) return;
    // 41-c: a chat working on another computer asks before a reply starts here.
    if (askBeforeSplit(() => continueReply(cloudOnce))) return;
    // v1.332.0: a "local only" chat asks before the rest leaves this PC.
    if (!cloudOnce && askBeforeCloud(null, (p) => continueReply(p))) return;
    setError(null);
    setOffline(false);
    const ask: ChatMessage = {
      role: "user",
      content: CONTINUE_PROMPT,
      continuation: true,
      at: new Date().toISOString(),
    };
    void completeChat([...msgs, ask], [], cloudOnce ? { cloudOnce } : {});
  }

  /** The attachments a saved user bubble carried, as a re-run needs them. */
  function attachmentsOf(m: ChatMessage): UploadedFile[] {
    return (m.attachmentPaths ?? []).map((path, i) => ({
      path,
      name: m.attachmentNames?.[i] ?? path.split(/[\\/]/).pop() ?? path,
      bytes: 0,
    }));
  }

  /** v1.278.0: STEER the running turn — a note it reads at its next step.
   *  Posted to the turn BY NAME (the same registry Stop uses), so the daemon
   *  answers 404 when nothing is running to read it, and the words stay in
   *  the box for a plain send. */
  async function steerTurn(text: string): Promise<void> {
    const note = text.trim();
    if (!note) return;
    const id = turnIdRef.current;
    if (!id) {
      setNotice("Nothing is running to steer. Send it as a message.");
      return;
    }
    try {
      await post(`/chat/turns/${encodeURIComponent(id)}/steer`, { text: note });
    } catch (e) {
      const status = e instanceof ApiError ? e.status : 0;
      setNotice(
        status === 404
          ? "That turn has already finished. Send it as a new message."
          : `Couldn't send the steer note: ${e instanceof Error ? e.message : String(e)}`,
      );
      return;
    }
    composer.reset();
    setPendingSteers((prev) => [...prev, note]);
  }

  /** v1.448.0 (Wave A, A3): an approval card's "No, tell it what to do
   *  instead". The card has ALREADY denied the call when this runs (the
   *  daemon told the model the user declined); the words then reach the
   *  reply the way the page's own box would send them right now — a STEER
   *  NOTE to the running turn (read at its next step, right after the
   *  refusal), or a plain message when nothing runs any more. A note the
   *  turn could not take (it ended first) goes out as a message; words that
   *  could not go at all stay in the box, said. */
  const redirectConvGen = convGenRef.current;
  async function redirectAfterDeny(words: string): Promise<void> {
    const note = words.trim();
    if (!note || convGenRef.current !== redirectConvGen) return;
    const id = turnIdRef.current;
    if (id && busyRef.current) {
      try {
        await post(`/chat/turns/${encodeURIComponent(id)}/steer`, { text: note });
        if (convGenRef.current !== redirectConvGen) return;
        setPendingSteers((prev) => [...prev, note]);
        return;
      } catch (e) {
        if (convGenRef.current !== redirectConvGen) return;
        const status = e instanceof ApiError ? e.status : 0;
        if (status !== 404) {
          composer.setText(note);
          setNotice(`Couldn't send that: ${e instanceof Error ? e.message : String(e)}`);
          return;
        }
        // The turn ended before the note: send it as the next message.
      }
    }
    if (convGenRef.current !== redirectConvGen) return;
    if (busyRef.current) {
      composer.setText(note);
      return;
    }
    // Through the ref: this closure was made while the turn ran, and its
    // own `send` would still read `busy` as true and drop the words.
    sendRef.current(note);
  }

  /** Re-send the last failed chat turn — same history + attachments, verbatim.
   *  v1.332.0: `onDefault` is "Retry with the default model": the press also
   *  clears the chat's pick, but this closure still holds the old one, so the
   *  turn says "no pick" itself (an empty one-turn choice) and the ask-first
   *  gate judges the default, not the model that just failed. */
  function retryTurn(cloudOnce?: string, opts: { onDefault?: boolean } = {}) {
    if (!failedTurn || busy) return;
    const { history, atts } = failedTurn;
    // 41-c: a chat working on another computer asks before a reply starts here.
    if (askBeforeSplit(() => retryTurn(cloudOnce, opts))) return;
    // v1.332.0: a "local only" chat asks before a Retry leaves this PC.
    if (
      !cloudOnce &&
      askBeforeCloud(null, (p) => retryTurn(p, opts), undefined, opts.onDefault ? "" : choice)
    )
      return;
    setError(null);
    setOffline(false);
    // Retire the auto-restored composer draft (it duplicates the message Retry
    // is about to re-send); anything the user typed themselves is kept.
    const lastUser = [...history].reverse().find((m) => m.role === "user");
    if (lastUser)
      if (composer.get().text.trim() === lastUser.content.trim()) composer.reset();
    void completeChat(history, atts, {
      ...(opts.onDefault ? { choice: "" } : {}),
      ...(cloudOnce ? { cloudOnce } : {}),
    });
  }

  /** v1.332.0: the refusal's "Send to {name} once": the refused turn again,
   *  on the model the daemon would not send to, with the user's OK for this
   *  one message (the press is the consent, so no card). A refusal that named
   *  no model takes that provider's first connected model. */
  function sendRefusedOnce() {
    const r = localRefusal;
    if (!r || !failedTurn || busy) return;
    // 41-c: a chat working on another computer asks before a reply starts here.
    if (askBeforeSplit(() => sendRefusedOnce())) return;
    const { history, atts } = failedTurn;
    const model = r.model || firstModelFor(r.provider, models);
    setError(null);
    setOffline(false);
    const lastUser = [...history].reverse().find((m) => m.role === "user");
    if (lastUser)
      if (composer.get().text.trim() === lastUser.content.trim()) composer.reset();
    void completeChat(history, atts, {
      ...(model ? { choice: `${r.provider}::${model}` } : {}),
      cloudOnce: r.provider,
    });
  }

  /** AGENT MODE: the original session flow (wait:false + live steps + finalize). */
  async function sendAgent(
    message: string,
    opts: {
      /** Third plan point 1: `turnId` names the chat turn that handed off, so
       *  the hand-off line is that turn's reply (the daemon never writes a
       *  second one for it). */
      escalatedFrom?: { atts: UploadedFile[]; reason: string; turnId?: string };
      /** Roster target the escalating turn chose (v1.139.0): a builtin name
       *  rides as the opening session's agent_type, "custom:<slug>" opens via
       *  POST /agents/{slug}/spawn, "remote:<name>" degrades to the default
       *  (no session-shaped run exists for remotes). Absent → "builder",
       *  exactly today's behavior. */
      agentType?: string;
      /** v1.344.0: what the escalating chat turn already ran (the done
       *  frame's `prior_tool_results`, decoded by the hook). Rides every
       *  session body this hand-off posts, so the agent does not redo the
       *  reads the chat already made. Absent = the body is exactly today's. */
      priorToolResults?: PriorToolResult[];
      /** v1.402.0: "Keep going" on a run that stopped at its step limit —
       *  continue THIS session (its id) with `resume: true`, so the run picks
       *  up its own conversation instead of starting over. */
      keepGoing?: string;
      /** 37-b: the turn handing off is the one the talk key sent, so this
       *  run's final reply is read aloud too (`spokenSessionRef`). */
      spoken?: boolean;
    } = {},
  ) {
    // AN review (v1.449.0): a hand-off is under way until this run is named
    // (or fails) — read by the reply announcer, which must not call the
    // chat lane letting go "Reply ready.". Set BEFORE any await: the
    // escalating lane's `finally` drops its busy flag right after this call.
    handOffRef.current = true;
    // ESCALATION (v1.108.0): chat already appended the user's bubble and
    // already consumed the attachment chips, so re-doing either would show the
    // message twice and drop the files. The turn is being RE-RUN, not restarted.
    const esc = opts.escalatedFrom;
    // v1.402.0 review: "Keep going" is a press on the run card, not a
    // message from the box — the files waiting in the composer belong to the
    // user's NEXT message, so they neither ride the continuation nor leave
    // the box (they used to: attached as "Attached file:" lines and cleared).
    const atts = esc ? esc.atts : opts.keepGoing ? [] : attachments;
    // THE CHAT'S WORK RIDES THE ESCALATION (v1.344.0): only when there is
    // some — a turn that ran nothing sends the key not at all.
    const carried = opts.priorToolResults?.length
      ? { prior_tool_results: opts.priorToolResults }
      : {};
    // ONE RUN PER HAND-OFF (v1.529.0): the hand-off names the chat turn that
    // handed off, so two windows on this chat start ONE run — the daemon
    // answers the second window with the first run. Only a hand-off has one.
    const handedFrom = esc?.turnId ? { handed_from_turn: esc.turnId } : {};
    if (!esc && !opts.keepGoing) setAttachments([]); // chips are consumed by this message
    // A recap of the chat so far — prepended ONLY when opening a fresh session
    // below (switching to Agent mode drops all context otherwise). Captured
    // before the new user bubble is appended.
    const recap = conversationRecap(messages);
    // Match the kanban precedent: point the agent at the uploaded files in-text.
    const attachLines = atts.map((a) => `\n\nAttached file: ${a.path}`).join("");
    // A "/"-picked skill (v1.104.0). Chat mode sends `skill` on the body and
    // the daemon injects the playbook; SessionCreate has no such field, so an
    // agent is NAMED the skill and loads it with the skill_load tool it
    // already carries — the split CLAUDE.md describes ("skills inject into
    // prompts, the agent-facing tools are just search/load"). Directing rather
    // than inlining also keeps the opening task short when the playbook is long.
    const skillLine = activeSkill
      ? `Use the "${activeSkill}" skill for this — load it with skill_load first.\n\n`
      : "";
    const task = skillLine + message + attachLines;
    // A NON-default roster pick only applies when this turn OPENS the session
    // — `continue` stays on the existing session's agent, so naming a
    // specialist there would be a lie the transcript can't cash. And the pick
    // must be one this page can actually honor: POST /sessions understands
    // builtin types ONLY (an unknown agent_type SILENTLY coerces to builder —
    // daemon/app.py _agent_type), a dynamic "custom:<slug>" runs through
    // POST /agents/{slug}/spawn (the same stored-definition + runtime path
    // the daemon itself uses for its own escalations), and a "remote:<name>"
    // has no session-shaped run at all — it stays on the unnamed builder
    // default, the same call the daemon's comm escalation makes for remotes.
    // A NAMED hand-off to a DIFFERENT agent than this conversation's session
    // runs on OPENS A NEW SESSION (v1.284.0): continuing builder's session
    // while the bubble and the "Talking to" strip say taxpro would be three
    // lies in one turn. The same agent (or no name at all) continues as
    // before, keeping its workspace and the files it already made.
    const wanted = opts.agentType || "";
    const wouldRun = wanted.startsWith("custom:")
      ? wanted
      : wanted && !wanted.includes(":")
        ? wanted
        : "builder";
    const reopen =
      Boolean(sessionId) && Boolean(wanted) && wouldRun !== (sessionTargetRef.current || "builder");
    const opensSession = (!sessionId || reopen) && !opts.keepGoing;
    const picked = (opensSession && opts.agentType) || "";
    // Slug stripped from the CANONICAL name (roster.py's NAME CONTRACT: the
    // remainder after ":" is the registry key, original casing preserved).
    const customSlug = picked.startsWith("custom:")
      ? picked.slice("custom:".length)
      : "";
    const builtinPick =
      picked && !picked.includes(":") && picked !== "builder" ? picked : "";
    // The hand-off bubble names ONLY what will truly run.
    const target = customSlug ? picked : builtinPick || null;
    // v1.352.0 (G19): a REMOTE pick has no run here, so the work goes to the
    // default agent on this PC. That used to happen silently; the hand-off
    // line now says so, and how to reach the remote ("@hermes").
    const droppedRemote = wanted.toLowerCase().startsWith("remote:") ? remoteName(wanted) : "";
    const withBubble: ChatMessage[] = [
      ...messagesRef.current,
      esc
        ? // The bubble is already there — mark WHY the turn grew instead, so the
          // hand-off is visible rather than an unexplained pause. When a
          // specialist was chosen, name it (v1.139.0).
          {
            role: "assistant" as const,
            content: "",
            escalated: esc.reason,
            ...(esc.turnId ? { turnId: esc.turnId } : {}),
            ...(target ? { escalatedTo: agentPhrase(target) } : {}),
            ...(droppedRemote ? { droppedRemote } : {}),
          }
        : {
            role: "user" as const,
            content: message,
            ...(atts.length ? { attachmentNames: atts.map((a) => a.name) } : {}),
          },
    ];
    setMessages(withBubble);
    // The ref is written NOW (v1.226.0): the saves below and a finalize that
    // beats React's re-render must both see the bubble.
    messagesRef.current = withBubble;
    // DURABLE BEFORE THE DAEMON IS ASKED (v1.226.0): an agent turn runs for
    // minutes and the page used to save nothing until finalize — leave for
    // the Sessions page and the question was gone with the answer. The gen
    // and the box are captured HERE: everything after the POST's await must
    // prove it still belongs to this conversation (New chat / a thread switch
    // is clickable while the POST is airborne — chatBusy is already false).
    const gen = chatGenRef.current;
    const box = saveTargetRef.current;
    queueSave(withBubble, box);
    // The POST goes out only once that PUT has settled (a local round trip;
    // the chain never rejects) — "on disk before the daemon is asked" is then
    // a fact, not a microtask race the session could win.
    await saveChainRef.current;
    // Files given to an AGENT turn land on the rail too (v1.166.0) — same
    // "made or was given" rule as chat mode. Escalations skip it: their
    // attachments were already merged by the chat lane that escalated.
    if (!esc && atts.length) rememberThreadDocs(atts.map((a) => a.path));
    // Mark where "this turn" begins in the event stream BEFORE kicking off work.
    sinceRef.current = eventsRef.current[0]?.id ?? null;
    try {
      let session: SessionView;
      // The armed set as of NOW, via the ref: this function belongs to the
      // render where the turn STARTED, so a tool granted mid-turn on the
      // approval card (setSelectedTools → a later render) is invisible to
      // the `selectedTools` binding here — the escalation would then have to
      // re-ask for the grant the user made seconds earlier. Read ABOVE the
      // branch (v1.232.0, A6): the continue sends it too.
      const armedNow = selectedToolsRef.current;
      // v1.312.0 (W4-2): "Allow for this conversation" grants made at the
      // arming cap live only in grantedToolsRef — they ride the escalation
      // too, or the run re-asks for what the user already allowed. Same
      // consent, same effect: a session grant only lifts an ask, it never
      // gives the run a tool its own tool set lacks.
      const extraGrants = grantedToolsRef.current.filter((t) => !armedNow.includes(t));
      // THE POSTURE RIDES THE ESCALATION (v1.232.0, A7) — the same idiom as
      // the chat body: only the non-default is sent. The daemon never
      // inherits "yolo" (it lands as approve-for-me), so a yolo chat's
      // escalated run still asks once per ask-tier tool.
      const posture =
        approvalMode !== "approve_for_me" ? { approval_mode: approvalMode } : {};
      if ((sessionId && !reopen) || opts.keepGoing) {
        // Continue the same chat — runs in the background (wait:false).
        // v1.402.0: Keep going continues the stopped run's OWN session and
        // resumes its conversation (`resume`).
        const continueOf = opts.keepGoing || sessionId;
        session = await post<SessionView>(`/sessions/${encodeURIComponent(continueOf ?? "")}/continue`, {
          message: task,
          wait: false,
          ...(opts.keepGoing ? { resume: true } : {}),
          // GRANTS RIDE THE CONTINUE (v1.232.0, A6): a tool granted on a card
          // AFTER the opener reached no later turn — the daemon unions this
          // with the session's stored grant, so a continue can widen but
          // never narrow what the earlier run was allowed.
          ...(armedNow.length || extraGrants.length
            ? { allow_tools: armedNow.slice(0, MAX_TOOLS).concat(extraGrants) }
            : {}),
          ...posture,
          ...carried,
          // THE CHAT RIDES EVERY DOOR (v1.345.0): the daemon appends the
          // session's final line to this chat itself, so a reply that lands
          // after the user left still comes home. `box.id` is set by the
          // at-send save above (a new chat is named before the daemon is
          // asked); a messaging thread's box has none and sends nothing.
          ...(box.id ? { chat_thread_id: box.id } : {}),
          ...handedFrom, // v1.529.0: one follow-up per hand-off
        });
      } else {
        // First message opens a session — carry the chat recap into the task so
        // the agent inherits the conversation instead of starting cold.
        const { provider, model } = splitChoice(choice);
        const openingTask = recap ? `${recap}\n\n---\n\n${task}` : task;
        session = customSlug
          ? // The escalating turn picked one of YOUR agents (v1.139.0): spawn
            // its stored definition — prompt, tool allowlist, and its OWN
            // pinned provider/model, which is why the model picker and the
            // project tag deliberately don't ride along here. Returns a flat
            // SessionView (wait:false parity with POST /sessions), so the
            // chaining below is identical.
            await post<SessionView>(
              `/agents/${encodeURIComponent(customSlug)}/spawn`,
              {
                task: openingTask,
                // Intent-first release 5: the words the user typed, for the
                // run's understanding step (the task also holds the recap).
                own_words: message,
                wait: false,
                // GRANTS RIDE THE ESCALATION (v1.187.0) — see the POST
                // /sessions branch below for why this is the same consent.
                ...(armedNow.length || extraGrants.length
                  ? { allow_tools: armedNow.slice(0, MAX_TOOLS).concat(extraGrants) }
                  : {}),
                ...posture,
                // THE FOLDER RIDES TOO (v1.189.0) — see below.
                ...(workspaceDir ? { workspace_root: workspaceDir } : {}),
                // v1.332.0: a "local only" chat's run stays local too.
                ...(localOnlyRef.current ? { local_only: true } : {}),
                // Presence asserted — see the POST /sessions branch below.
                origin: "chat",
                ...carried,
                // v1.345.0 — see the continue branch above.
                ...(box.id ? { chat_thread_id: box.id } : {}),
                ...handedFrom, // v1.529.0: one run per hand-off
              },
            )
          : await post<SessionView>("/sessions", {
              task: openingTask,
              // Intent-first release 5 — see the spawn branch above.
              own_words: message,
              // The escalating turn's builtin pick (already roster-validated
              // by the daemon); absent keeps the builder default (v1.139.0).
              agent_type: builtinPick || "builder",
              wait: false,
              ...(provider ? { provider } : {}),
              ...(model ? { model } : {}),
              // v1.424.0 review: THE CHAT'S ACCOUNT RIDES THE HAND-OFF — the
              // agent continues this chat's work on the account the chat runs
              // on (the daemon checks it, keeps it for a continue, and pins
              // every lease of the run), never Iron-Proxy's first free one.
              // Only while the chat's model is on the CLI it serves.
              ...(accountForTurn(chatAccountRef.current, choice)
                ? { account: accountForTurn(chatAccountRef.current, choice) }
                : {}),
              // Context spine: the run lands in the selected project (continues
              // inherit it server-side, so only the opener needs the tag).
              ...(projectIdRef.current
                ? { project_id: projectIdRef.current }
                : {}),
              // GRANTS RIDE THE ESCALATION (v1.187.0). The composer's armed
              // set is explicit user consent — the "+"-menu, or an approval
              // card's "Allow for this conversation" — and the chat lane
              // already honours it as an allow override. An escalated run is
              // the SAME conversation continuing in the agent lane; without
              // this, granting shell in chat and then asking for anything
              // multi-step got it silently re-denied by the headless
              // resolver, and the user had no idea their grant had lapsed.
              // A base `deny` still holds — session grants never lift it.
              // Read from the ref (`armedNow`) so a grant made on THIS turn's
              // approval card rides too, not just ones armed before it began.
              ...(armedNow.length || extraGrants.length
                ? { allow_tools: armedNow.slice(0, MAX_TOOLS).concat(extraGrants) }
                : {}),
              ...posture,
              // THE FOLDER RIDES THE ESCALATION (v1.189.0). Chat's own tools
              // operate in this folder; the session the turn escalates into
              // used to lose it and work in a scratch dir instead — measured:
              // rename_file refusing all 27 tax documents as outside a
              // workspace the user never chose, and the agent filing a
              // capability request for a tool it already had.
              ...(workspaceDir ? { workspace_root: workspaceDir } : {}),
              // v1.332.0: a "local only" chat's run stays local too (the
              // daemon refuses a cloud model with a 409 sentence, shown here).
              ...(localOnlyRef.current ? { local_only: true } : {}),
              // PRESENCE IS ASSERTED, never assumed (v1.189.0): "chat" is what
              // lets the run PAUSE on an ask-tier tool and render its card
              // here — an unattributed session keeps the instant denial,
              // because "somebody is watching" is a fact only the watching
              // surface can state.
              origin: "chat",
              ...carried,
              // v1.345.0 — see the continue branch above.
              ...(box.id ? { chat_thread_id: box.id } : {}),
              ...handedFrom, // v1.529.0: one run per hand-off
            });
      }
      // ALWAYS chain forward to the returned session id: `continue` spawns a NEW
      // session (recapping the old one), so the next turn must continue from it —
      // sticking with the first id would silently drop the intermediate turns.
      // THE HAND-OFF IS ON DISK (v1.226.0): the last bubble names the session
      // this turn now waits on, so openThread can resume the wait after a
      // reload or route change (see ChatMessage.awaitingSession for why it is
      // a message field, not `setup`). finalize/Stop strip it with the reply.
      // Built from withBubble, never from messagesRef — the ref is whatever
      // conversation is open NOW.
      const marked: ChatMessage[] = [
        ...withBubble.slice(0, -1),
        { ...withBubble[withBubble.length - 1], awaitingSession: session.id },
      ];
      if (chatGenRef.current !== gen) {
        // TORN DOWN while the POST was airborne (New chat / thread switch):
        // nothing here may touch the open conversation. The session still
        // runs, so the mark goes into the ORIGINAL box — reopening that
        // thread resumes the wait and lands the reply where it belongs.
        queueSave(marked, box);
        return;
      }
      setSessionId(session.id);
      // Remember who it runs on ONLY when this turn opened it — a continue
      // carries no name and must not relabel the running session.
      if (opensSession) sessionTargetRef.current = customSlug ? picked : builtinPick || "builder";
      setMessages(marked);
      messagesRef.current = marked;
      queueSave(marked, box);
      // Hand off to the event watcher + polling fallback to surface the reply.
      awaitingIdRef.current = session.id;
      // 37-b: the run the talk key's turn handed off is read aloud when it
      // ends (unless the window was hidden since); any other run is not.
      spokenSessionRef.current = opts.spoken && !quickHiddenRef.current ? session.id : null;
      setAwaitingId(session.id);
    } catch (e) {
      // Torn down mid-POST (v1.226.0): the bubble was saved into its own box
      // before the POST; the open conversation is somebody else's now.
      if (chatGenRef.current !== gen) return;
      // Keep the typed thread intact and RESTORE the optimistically-cleared
      // attachments so a failed send never silently eats the user's files.
      if (atts.length) setAttachments(atts);
      if (e instanceof ApiError && e.status === 0) setOffline(true);
      else setError(e instanceof ApiError ? e.message : String(e));
      if (opts.keepGoing) {
        // v1.402.0 review: a Keep going that did not start takes its own
        // bubble back — the stopped run's card is the newest reply again, so
        // its Keep going is offered again — and puts nothing in the box (the
        // words were the press's; sent from the box they would be an
        // ordinary message, never a resume).
        const back = withBubble.slice(0, -1);
        setMessages(back);
        messagesRef.current = back;
        queueSave(back, box);
        return;
      }
      // Match the chat-mode failure path: the typed message survives navigation
      // (messagesRef already holds the appended user bubble by now) and returns
      // to the composer for an immediate edit/resend.
      queueSave(messagesRef.current);
      restoreComposerDraft(messagesRef.current);
    } finally {
      sendingRef.current = false;
      // AN review (v1.449.0): named (awaitingId set in the same continuation
      // above), failed (the error line speaks) or torn down — no longer in
      // flight either way.
      handOffRef.current = false;
    }
  }

  /** `opts.title` (next leaps 04-a): the name a NEW chat this send starts is
   *  saved under (the pick-up card's Continue); ignored once the chat has
   *  messages or an id. `opts.pickUpItem` (04-b): the open item an item's
   *  own Continue picked, sent with this turn as `pick_up_item`.
   *  `opts.compareWith` (04-d): the earlier piece of work the card's Compare
   *  named, sent with this turn as `compare_with`. */
  function send(text: string, opts: { cloudOnce?: string; title?: string; pickUpItem?: string; compareWith?: string } = {}) {
    const message = text.trim();
    // v1.275.0: a message can be a file alone ("here" + a PDF), and a send
    // pressed mid-upload is QUEUED — it fires with the box's text the moment
    // the uploads settle — instead of going out without the files.
    const hasFiles = attachmentsRef.current.length > 0;
    if (uploadingRef.current) {
      queuedSendRef.current = true;
      return;
    }
    // `busy` is React state (lags a frame); `sendingRef` flips synchronously so
    // two Enter keydowns in the same tick can't both start a turn.
    if ((!message && !hasFiles) || busy || sendingRef.current) return;
    // A KEY PASTED INTO THE BOX IS HELD (redesign S4, AUDIT Q9): sent, it
    // would sit in the transcript and every later turn's context. The notice
    // offers the vault instead; "Send anyway" passes this guard once.
    if (message && looksLikeSecret(message) && !secretSendOkRef.current) {
      setHeldSecret(message);
      return;
    }
    secretSendOkRef.current = false;
    setHeldSecret(null);
    // Next leaps 41-c: A CHAT WORKING ON ANOTHER COMPUTER ASKS FIRST, before
    // anything is consumed, so "Cancel" leaves the box as it was ("Send here"
    // comes back past the key guard the user already answered).
    if (
      askBeforeSplit(
        () => {
          // Only a pasted key the user already let go passes its guard again.
          if (message && looksLikeSecret(message)) secretSendOkRef.current = true;
          send(text, opts);
        },
        () => {
          if (!opts.pickUpItem && !opts.compareWith && !composer.get().text.trim()) composer.setText(text);
        },
      )
    )
      return;
    // v1.332.0: A "LOCAL ONLY" CHAT ASKS FIRST, before anything is consumed
    // (the box, the files, an edit's Undo), so "Keep it local" leaves all of
    // it where it was. Only the chat lane: a messaging thread, an @-mention
    // and a conversation with an agent go their own way, and the daemon
    // guards those. "Send once" comes back here with the provider, past the
    // key guard the user already answered.
    if (
      !opts.cloudOnce &&
      !commMetaRef.current &&
      liveMentionsIn(message).length === 0 &&
      addresseeRef.current.length === 0 &&
      askBeforeCloud(
        null,
        (p) => {
          secretSendOkRef.current = true;
          send(text, { ...opts, cloudOnce: p });
        },
        () => {
          // A send that did not come from the box (a suggestion) keeps its
          // words there instead, so nothing the user chose is lost. An open
          // item's own Continue (04-b, review 5) leaves the box empty: its
          // sentence alone would lose WHICH item was picked, and an empty
          // box keeps the card, whose Continue sends that item again. So
          // does Compare (04-d): its sentence alone would lose WHICH earlier
          // work was named.
          if (!opts.pickUpItem && !opts.compareWith && !composer.get().text.trim()) composer.setText(text);
        },
      )
    )
      return;
    // v1.325.0: an edit being sent keeps what it replaced as another version.
    const editBefore = editUndo?.before ?? null;
    setEditUndo(null);
    // A chat FROM THE BROWSER SIDEBAR (third plan SB3, decision G7) is written
    // by the sidebar's own conversation; it has no phone to send to, so a
    // message typed here would only meet "no longer linked". Said plainly,
    // before the box is cleared, so the words typed are kept.
    if (commMetaRef.current && isSidebarChat(commMetaRef.current.channel)) {
      setNotice(SIDEBAR_CHAT_WORDS);
      return;
    }
    // MESSAGING threads take plain text only — refuse honestly instead of
    // silently dropping the files (the composer keeps both text and chips).
    if (commMetaRef.current && attachmentsRef.current.length > 0) {
      setNotice(
        "Attachments can't be sent to a messaging thread yet. Remove them, or start a new chat.",
      );
      return;
    }
    sendingRef.current = true;
    // 04-a: a chat Continue starts is named after the work it continues —
    // set only now (every guard above has let the turn go) and only on a box
    // that is still a new, empty chat.
    if (opts.title && saveTargetRef.current.id === null && messagesRef.current.length === 0)
      saveTargetRef.current.title = opts.title;
    // A new turn always follows: re-pin so the user's own message + the reply
    // scroll into view even if they'd scrolled up to re-read earlier context.
    pinnedRef.current = true;
    setShowJump(false);
    setError(null);
    setOffline(false);
    composer.reset();
    // MESSAGING thread (owner === "daemon"): the reply goes out the comm lane
    // — the daemon runs the turn, stores it, and mirrors it to the phone.
    if (commMetaRef.current) {
      void sendComm(message);
      return;
    }
    // @MENTION (v1.150.0): naming agents routes the turn to THEM, not to Iron
    // Jarvis — "@builder @critic draft this" asks those two, in order, each
    // seeing the previous one's answer. Only fires when a mention resolves to a
    // real agent, so "@ 9am" or an email address is an ordinary message.
    const live = liveMentionsIn(message);
    if (live.length > 0) {
      void sendPanel(message, live);
      return;
    }
    // STILL TALKING TO AN AGENT (v1.284.0): no "@" in the text, but the
    // conversation is with builder — the follow-up goes to builder, the words
    // verbatim and the addressees on the side. "Back to Jarvis" (the strip
    // above the composer) is the way out; another @ in the text switches.
    if (addresseeRef.current.length > 0) {
      // A file alone is a message (v1.275.0) — here it is work for the agent,
      // and the route wants words: name the files.
      const text =
        message ||
        `Attached: ${attachmentsRef.current.map((a) => a.name).join(", ")}`;
      void sendPanel(text, addresseeRef.current.map(agentDisplayName));
      return;
    }
    // One entry point (v1.108.0). Every message starts as fast chat; the turn
    // escalates itself when it needs the full agent (see completeChat), so the
    // user never routes their own request.
    void sendChat(message, {
      editBefore,
      ...(opts.cloudOnce ? { cloudOnce: opts.cloudOnce } : {}),
      ...(opts.pickUpItem ? { pickUpItem: opts.pickUpItem } : {}),
      ...(opts.compareWith ? { compareWith: opts.compareWith } : {}),
    });
  }

  /**
   * Send an @-mentioned message to the agent panel (v1.150.0).
   *
   * The panel is an ordinary agent thread bound to this chat thread, so the
   * inter-agent conversation shows up on the Agents page for free — and turn 3
   * can mention someone new who then sees what was already said.
   *
   * v1.284.0 — THE AGENT REMEMBERS, STAYS ADDRESSED, AND CAN ACT. The body
   * carries the chat so far (`history`, the speaker's transcript — budgeted by
   * the daemon), the room an earlier round answered with (`panel_thread_id`,
   * adopted when this chat has no thread id yet — a new chat's first two
   * rounds used to land in two rooms), and the addressees (`mentions`, so a
   * follow-up without "@" keeps talking to the same agent with its words
   * verbatim). A `mode: "session"` verdict means the ask is WORK a panel seat
   * cannot do: it opens the same tooled session a chat escalation opens, and
   * the reply comes back with the files. Attachments make it work by
   * definition (`hands: true`) — a panel seat cannot read a file.
   */
  async function sendPanel(message: string, mentions: string[]) {
    setChatBusy(true);
    const before = messagesRef.current;
    const atts = attachmentsRef.current;
    const history: ChatMessage[] = [
      ...before,
      {
        role: "user",
        content: message,
        at: new Date().toISOString(),
        ...(atts.length ? { attachmentNames: atts.map((a) => a.name) } : {}),
      },
    ];
    setMessages(history);
    messagesRef.current = history; // the at-send save and a re-read read the ref
    // THE ROUND COMES HOME (v1.345.0). The user's report: in a NEW chat,
    // "@hermes-mac-mini do some tax research…" ran for six minutes; they
    // opened another saved chat meanwhile; when the round answered, this
    // continuation did setMessages([@, reply]) + queueSave over WHATEVER
    // CHAT WAS OPEN — the other chat's messages were overwritten on disk and
    // the reply never appeared in the chat it was asked in. Three things,
    // each pinned: (1) the generation of THIS conversation is captured at
    // send (convGenRef: leaving the conversation moves it, Stop does not),
    // and once it moved nothing below touches the screen or the save box;
    // (2) the question is SAVED AT SEND — the same at-send save sendChat
    // and sendAgent make — so the chat has an id BEFORE the daemon is asked
    // and the round always carries `thread_id`; the daemon then APPENDS the
    // replies to that chat itself (`appended: true`); (3) while the user is
    // still here, the page RE-READS the chat and shows what the daemon
    // appended instead of saving its own copy of the round.
    const gen = convGenRef.current;
    const box = saveTargetRef.current;
    const stillHere = () => convGenRef.current === gen && saveTargetRef.current === box;
    // The live bubble names who is working, with a clock since the send
    // (contract 5c) — a six-minute round used to look exactly like a hang.
    // Armed BEFORE the at-send save is awaited: a leave during that await
    // runs leaveConversation's setPanelLive(null), which must come AFTER this
    // arm — armed after the await, the bubble landed in the conversation
    // opened next, where nothing cleared it (every clear below is gated on
    // stillHere()), and it stood in place of that conversation's next live
    // reply. The ref stays keyed on `gen`, so a left conversation's round can
    // never be mistaken for the open one's.
    setPanelLive({ names: mentions, since: Date.now() });
    panelLiveRef.current = gen;
    // v1.420.0 (C6.4): the round's name and its abort, so Stop can end it.
    const roundId = `pr_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
    const roundAbort = new AbortController();
    panelRoundRef.current = { id: roundId, gen, controller: roundAbort };
    const roundOver = () => {
      if (panelLiveRef.current === gen) panelLiveRef.current = null;
      if (panelRoundRef.current?.id === roundId) panelRoundRef.current = null;
    };
    // Stop pressed: the question stays (saved at send), a "Stopped." line is
    // the record — the chat's own Stop does the same (v1.322.0).
    const stoppedHere = () => {
      if (!stillHere()) return;
      setPanelLive(null);
      const full: ChatMessage[] = [
        ...messagesRef.current,
        { role: "assistant", content: PANEL_STOPPED_LINE, at: new Date().toISOString() },
      ];
      messagesRef.current = full;
      setMessages(full);
      queueSave(full, box);
    };
    queueSave(history, box);
    await saveChainRef.current; // on disk (and named) before the daemon is asked
    const priorRoom = [...before].reverse().find((m) => m.panelThreadId)?.panelThreadId;
    // The files ride the wire by PATH (the kanban/agent precedent), so a round
    // that cannot open them at least knows they exist; a session gets them
    // through sendAgent's own attach lines instead (never both).
    const wire = atts.length
      ? message + atts.map((a) => `\n\nAttached file: ${a.path}`).join("")
      : message;
    try {
      const res = await post<PanelResponse>("/chat/panel", {
        round_id: roundId,
        message: wire,
        mentions,
        // The chat this round belongs to — the box's id, which the at-send
        // save just minted for a new chat (the `threadId` state lags it).
        ...(box.id ? { chat_thread_id: box.id } : {}),
        ...(priorRoom ? { panel_thread_id: priorRoom } : {}),
        history: panelHistoryOf(before),
        ...(atts.length ? { hands: true } : {}),
        // v1.332.0: a "local only" chat's agents speak only on local models
        // (the daemon reads the saved chat's setup too).
        ...(localOnlyRef.current ? { local_only: true } : {}),
        ...(box.id ? { thread_id: box.id } : {}),
      }, { signal: roundAbort.signal });
      roundOver();
      if (res.stopped) {
        stoppedHere();
        return;
      }
      if (!stillHere()) {
        // THE USER LEFT while the round ran. The daemon appended the replies
        // to the chat they were asked in (`appended`) — the rail's unread dot
        // lights it through chat.thread_updated, and reopening it shows them.
        // Nothing here may touch the conversation that is open now. An older
        // daemon that appended nothing gets the round saved into the
        // ORIGINAL box (sendAgent's torn-down idiom): the reply still comes
        // home, and never to another chat.
        if (res.mode === "session" || res.appended) return;
        queueSave(roundMessages(history, res), box);
        return;
      }
      setPanelLive(null);
      if (atts.length) setAttachments([]); // consumed — the daemon has them now
      if (res.mode === "session" && res.target) {
        // WORK, NOT A QUESTION: the same lane a chat escalation takes. The
        // user's bubble is already on screen (hence escalatedFrom), the reply
        // is attributed to the agent when it lands (awaitingWhoRef), and the
        // conversation stays with that agent.
        const who = res.who || `builtin:${res.target}`;
        setAddressee([who]);
        awaitingWhoRef.current = who;
        setChatBusy(false);
        await sendAgent(stripMentions(message), {
          escalatedFrom: {
            atts,
            reason:
              res.reason ||
              `${agentDisplayName(who)} is doing this in a real session, with tools`,
          },
          agentType: res.target,
        });
        return;
      }
      // The daemon's `spoke` is the truth of who answered — the conversation
      // is WITH these agents now, and the next plain message goes to them.
      const spoke = (res.spoke ?? []).filter(Boolean);
      if (res.appended && box.id) {
        // THE DAEMON WROTE THE ROUND: re-read the chat and show its array —
        // never queueSave the page's own copy (that PUT would carry a stale
        // stamp and race the append). A read that fails shows the round from
        // the answer and adopts the answer's stamp, so the next save carries
        // the version the daemon made.
        let t: ThreadDetail | null = null;
        try {
          t = await get<ThreadDetail>(`/chat/threads/${encodeURIComponent(box.id)}`);
        } catch {
          t = null;
        }
        if (!stillHere()) return;
        if (t && !Array.isArray(t.messages)) t = null; // not a readable thread
        if (t) adoptThread(t, box, { force: true });
        else {
          box.updatedAt = res.updated_at ?? box.updatedAt;
          const full = roundMessages(history, res);
          messagesRef.current = full;
          setMessages(full);
        }
        if (spoke.length) setAddressee(spoke);
      } else {
        // An older daemon appended nothing: the page's own copy, saved.
        const full = roundMessages(history, res);
        setMessages(full);
        setAddressee(spoke.length ? spoke : addresseeOf(full));
        queueSave(full, box);
      }
      if (res.unknown_mentions?.length) {
        setNotice(
          `No agent matched ${res.unknown_mentions
            .map((u) => "@" + u)
            .join(", ")}. Check the Agents page.`,
        );
      }
    } catch (e) {
      roundOver();
      // v1.420.0 (C6.4): Stop aborted the wait — not a failure, no error line.
      if (roundAbort.signal.aborted) {
        stoppedHere();
        return;
      }
      if (!stillHere()) return; // the open conversation is somebody else's now
      setPanelLive(null);
      const err = e instanceof ApiError ? e : new ApiError(String(e), 0);
      setError(err.status === 0 ? `${OFFLINE_WORDS}. The panel didn't run.` : err.message);
      composer.setText(message); // never lose the typed message
      if (atts.length) setAttachments(atts); // ...nor the files (never cleared before the POST landed)
      setMessages(before);
    } finally {
      roundOver();
      // The conversation that was left owns none of this state any more
      // (leaveConversation reset it; a turn there may be running now).
      if (stillHere()) {
        setPanelLive(null);
        setChatBusy(false);
        // The synchronous double-send guard too: openThread and newChat
        // already dropped it for the conversation they opened, and a turn
        // there may hold it up right now (an agent send sits with `busy`
        // false until its session is named) — a round of a LEFT conversation
        // landing in that window must not hand Enter a second turn.
        sendingRef.current = false;
      }
    }
  }

  /** The round as the page composes it (v1.150.0 shape, unchanged): the
   *  question, then each agent's line attributed to its participant key and
   *  bound to the room, the context note on the first. The daemon's
   *  chat_append writes the SAME shape — this stays for an older daemon and
   *  for a read that failed. */
  function roundMessages(history: ChatMessage[], res: PanelResponse): ChatMessage[] {
    // The user's own turn is already in `history`; keep only the agents'.
    const replies = (res.entries ?? []).filter((e) => e.who && e.who !== "user");
    const dropped = res.context?.chat_dropped ?? 0;
    // v1.357.0 integrate (G75 words): the refit receipt's own sentence shape
    // (lib/turnRecovery.refitTitle), never the engine-room name for a model's
    // limit; the daemon's routes/agents.panel_reply_lines says it byte for
    // byte (pinned).
    const note =
      dropped > 0
        ? `Left out ${dropped} older message${dropped === 1 ? "" : "s"} to fit the agent's model`
        : "";
    return [
      ...history,
      ...replies.map((e, idx) => ({
        role: "assistant" as const,
        content: e.content || e.error_words || "(no reply)",
        panelWho: e.who,
        panelThreadId: res.thread_id,
        ...(e.error ? { panelError: true } : {}),
        ...(idx === 0 && note ? { panelNote: note } : {}),
        // v1.355.0 (G62): the daemon's own line shape for a remote that took
        // the task (routes/agents.panel_reply_lines: a quiet "progress"
        // line), so this fallback copy also shows the wait; and the entry's
        // time, so the reply's receipt line can say how long it took.
        ...(e.pending ? { panelKind: "progress" } : {}),
        ...(e.at ? { at: e.at } : {}),
      })),
    ];
  }

  /**
   * "Have builder do this" (v1.284.0). The panel seat answered in words; a
   * REAL session of that agent now carries it out — the ask it answered as
   * the task, the conversation (its own proposal included) as the recap
   * `sendAgent` prepends, the files back in chat through the run result.
   * Explicitly the user's press, so the daemon is not asked to judge it.
   */
  async function handOffPanelReply(index: number) {
    if (busy || sendingRef.current) return;
    // 41-c: a chat working on another computer asks before a reply starts here.
    if (askBeforeSplit(() => void handOffPanelReply(index))) return;
    const reply = messagesRef.current[index];
    const who = reply?.panelWho;
    const target = sessionTargetOf(who);
    if (!who || !target) return;
    let ask = "";
    for (let j = index - 1; j >= 0; j--) {
      const m = messagesRef.current[j];
      if (m.role === "user" && !m.steer) {
        ask = m.content;
        break;
      }
    }
    const task =
      `${stripMentions(ask) || "Carry out what you proposed."}\n\n` +
      "You already answered this on the agent panel (see the conversation " +
      "above) — now DO it with your tools, and report the files you made.";
    sendingRef.current = true;
    setAddressee([who]);
    awaitingWhoRef.current = who;
    await sendAgent(task, {
      escalatedFrom: { atts: [], reason: `you asked ${agentDisplayName(who)} to do it` },
      agentType: target,
    });
  }

  /**
   * Fourth review C-DT-3: "Start it now" under a hand-off that did not start
   * (Iron Jarvis wrote it with `handOff: "not started"`: refused, or it
   * closed first). The question it answered is handed off as the reply would
   * have: same words and files, under the TURN'S name, so the daemon's
   * one-run-per-hand-off guard gives back a run already made. The line is
   * replaced by the hand-off line (one reply per turn). A refusal shows its
   * own words again, as any hand-off's does.
   */
  function startHandOffAgain(index: number) {
    if (busy || sendingRef.current) return;
    // 41-c: a chat working on another computer asks before a reply starts here.
    if (askBeforeSplit(() => startHandOffAgain(index))) return;
    const line = messagesRef.current[index];
    if (!line || line.role !== "assistant" || line.handOff !== HAND_OFF_NOT_STARTED) return;
    // Offered under the newest line only: the hand-off line takes its place.
    if (index !== messagesRef.current.length - 1) return;
    let asked: ChatMessage | undefined;
    for (let j = index - 1; j >= 0; j--) {
      const m = messagesRef.current[j];
      if (m.role === "user" && !m.steer) {
        asked = m;
        break;
      }
    }
    const turnId = line.turnId || asked?.turnId;
    if (!asked || !turnId) return;
    const before = messagesRef.current.slice(0, index);
    messagesRef.current = before;
    setMessages(before);
    // The same start a send makes (`send`, Keep going).
    sendingRef.current = true;
    pinnedRef.current = true;
    setShowJump(false);
    setError(null);
    setOffline(false);
    void sendAgent(asked.content, {
      escalatedFrom: {
        atts: attachmentsOf(asked),
        reason: line.escalated || "this one needs the full agent",
        turnId,
      },
    });
  }

  // Stop the in-flight turn and keep whatever streamed so far as the answer.
  // Best-effort — even if the server-side cancel fails we stop waiting locally.
  function stop() {
    stoppedRef.current = true; // v1.325.0: see the queue and Try again effects
    // v1.420.0 (C6.4): an @-ROUND in flight. Tell the daemon to end it by
    // name, then stop waiting here; sendPanel's catch writes the "Stopped."
    // line. The review: the wait is aborted only once the daemon has
    // answered — a 404 in its own words means the round had ALREADY ended
    // (its replies are on their way, and appended to the chat), so the
    // answer is let land; aborting then dropped the reply and wrote
    // "Stopped." beside the line the daemon had saved. Any other failure
    // (no such route, no answer) still stops waiting here.
    const round = panelRoundRef.current;
    if (round && round.gen === convGenRef.current) {
      post(`/chat/panel/${encodeURIComponent(round.id)}/stop`).then(
        () => round.controller.abort(),
        (e: unknown) => {
          if (!panelRoundEnded(e)) round.controller.abort();
        },
      );
      return;
    }
    // CHAT: abort the stream. Bump the generation FIRST so the aborted
    // stream.run()'s throw lands in a torn-down completeChat (no POST fallback).
    if (chatBusy && stream.streaming) {
      chatGenRef.current += 1;
      const stopGen = chatGenRef.current;
      // v1.312.0 (W4-3): tell the daemon too, by the turn's name. The daemon
      // now prepares a turn INSIDE the open stream (recall, reading files, a
      // summary) and checks Stop between steps — dropping the fetch alone
      // left that work running for nobody.
      const stopId = turnIdRef.current;
      turnIdRef.current = "";
      activeTurnRef.current = null;
      unreachableTurnRef.current = null;
      const toolsAtStop = stream.tools;
      stream.abort();
      tts.cancel(); // stop reading a reply the user just cut off
      // v1.250.0 (S-03): the live text lives in the stream's store now, and
      // the store is always current — including between frames, which is
      // exactly when Stop lands.
      const partial = (stream.textStore?.get() ?? stream.text).trim();
      const sources = extractWebSources(toolsAtStop);
      const workRows = extractWorkRows(toolsAtStop); // 13-b
      const meaningOffer = extractMeaningOffer(toolsAtStop); // 16-a
      // Third plan G19 (CS4): the line is written once the daemon has said
      // what became of the reply. It stopped it (or keeps the Stop for a
      // reply it had not started yet: `pending`) → "Stopped." as before. It
      // answers that the reply had ALREADY FINISHED → no "Stopped." over a
      // finished reply: the page follows that turn once (a replay — no step
      // runs again) and shows and saves the finished reply. No answer in a
      // few seconds, a dead daemon or an older one → stopped here, as before.
      let settled = false;
      const stoppedHere = () => {
        if (settled) return;
        settled = true;
        if (chatGenRef.current !== stopGen) return; // the user has moved on
        // v1.322.0 (borrowed idea: assistant-ui's cancel-restores-the-draft):
        // stopped before the first word — usually "oops, wrong question" — so
        // the question goes back into the box, ready to fix (only into an
        // empty box; the "Stopped." line stays as the record).
        if (!partial) restoreComposerDraft(messagesRef.current);
        // v1.435.0 review: Local only changed from chat before Stop — the
        // switch follows the daemon's write BEFORE the save below.
        followLocalOnly(localOnlyFromTools(toolsAtStop));
        const full: ChatMessage[] = [
          ...messagesRef.current,
          {
            role: "assistant",
            content: partial || "Stopped.",
            ...(partial ? { interrupted: true } : {}),
            ...(partial && sources.length ? { sources } : {}),
            ...(partial && workRows.length ? { workRows } : {}),
            ...(meaningOffer ? { meaningOffer: true } : {}),
            // Third plan point 1: the stopped reply is this turn's — the daemon
            // writes no second one for it.
            ...(stopId ? { turnId: stopId } : {}),
          },
        ];
        setMessages(full);
        queueSave(full); // the (aborted) turn still completed a visible exchange
        setChatBusy(false);
        sendingRef.current = false;
      };
      if (!stopId) {
        stoppedHere();
        return;
      }
      const noAnswer = setTimeout(stoppedHere, 5000);
      post(`/chat/turns/${encodeURIComponent(stopId)}/stop`).then(
        () => {
          clearTimeout(noAnswer);
          stoppedHere();
        },
        (e: unknown) => {
          clearTimeout(noAnswer);
          const err = e as { status?: unknown; body?: unknown } | null;
          const finished =
            !!err && err.status === 404 && (err.body as { finished?: unknown } | undefined)?.finished === true;
          if (!finished || settled) {
            stoppedHere();
            return;
          }
          settled = true;
          if (chatGenRef.current !== stopGen) return;
          const msgs = messagesRef.current;
          sendingRef.current = true;
          void completeChat(msgs, attachmentsOf(msgs[msgs.length - 1]), { rejoin: stopId });
        },
      );
      return;
    }
    // AGENT: ask the daemon to cancel the session.
    if (!awaitingId) return;
    tts.cancel();
    post(`/sessions/${encodeURIComponent(awaitingId)}/cancel`).catch(() => {});
    // The STORE is the truth. With `textInState: false` the `text` field stays
    // empty, so reading it here would save "Stopped." over whatever the agent
    // had already written — losing the user's partial answer to a speed change.
    const partial = (runStream.textStore?.get() ?? runStream.text).trim();
    // v1.352.0 (G16): the hand-off settles as STOPPED, from the run's own
    // start (the clock the live row counted from) to now, so it reads "The
    // researcher worked for 45 s · stopped" instead of still "Handing this
    // to …". A run whose start was never read says "was stopped".
    const stopped = stopHandOff(
      messagesRef.current,
      awaitingId,
      runSince && runSince.id === awaitingId ? runSince.at : null,
    );
    const full: ChatMessage[] = [
      ...stripAwaiting(stopped), // the wait is over (v1.226.0)
      {
        role: "assistant",
        content: partial || "Stopped.",
        ...(partial ? { interrupted: true } : {}),
      },
    ];
    setMessages(full);
    queueSave(full); // the (aborted) turn still completed a visible exchange
    awaitingIdRef.current = null;
    awaitingWhoRef.current = null; // a stopped hand-off names nobody later
    setAwaitingId(null); // also tears down the event watcher + polling interval
  }

  /**
   * v1.322.0: leaving this conversation (New chat, or opening another one).
   * An upload still running, a send queued behind it, the dictation mic and
   * an Edit's Undo all belong to the conversation being left, not the next.
   * Both doors call this one function so neither can forget a step.
   */
  function leaveConversation() {
    // Readiness 12B review: the chat being left is no longer shown here (an
    // open that is still out would otherwise keep its claim after New chat);
    // openThread claims the next one right after this.
    noteShowing(viewerRef.current, "");
    // v1.327.0 (W2-1): the chat being left was seen up to now — its own
    // messages moved its `updated_at` while it was open, and that must not
    // read as "new since you last looked" once it is back in the list.
    noteViewed(saveTargetRef.current.id, saveTargetRef.current.updatedAt);
    // v1.325.0: messages waiting for a reply belong to THIS conversation —
    // their words join the box first, so the draft below keeps them.
    if (queuedRef.current.length) {
      const words = queuedRef.current.map((x) => x.text).filter(Boolean);
      const cur = composer.get().text.trim();
      if (words.length) composer.setText([...words, ...(cur ? [cur] : [])].join("\n\n"));
      queuedRef.current = [];
      setQueued([]);
      // v1.336.0: they are in the box (and its draft) now, not waiting.
      persistQueue([]);
    }
    pendingForkRef.current = null;
    setPageCtx(null);
    // v1.332.0: the ask-first card and a refusal belong to this conversation.
    cloudAskRef.current = null;
    setCloudAsk(null);
    setLocalRefusal(null);
    // v1.323.0: what is half-typed for a SAVED conversation is kept for it
    // (an empty box removes the old draft); an unsaved chat has nowhere to
    // come back to, so New chat still starts empty.
    saveDraftNow();
    setFollowups(null);
    convGenRef.current += 1;
    uploadCountRef.current = 0;
    uploadingRef.current = false;
    setUploading(false);
    activeTurnRef.current = null;
    unreachableTurnRef.current = null;
    // 48-a: the earlier messages belong to the conversation being left.
    resetOlder();
    // v1.345.0: an @-round still airborne belongs to the conversation being
    // left — its bubble goes with it; its reply comes home through the
    // daemon's append (see sendPanel), never through this page's state.
    setPanelLive(null);
    // The next conversation opens at its bottom at once (see openingRef).
    openingRef.current = true;
    queuedSendRef.current = false;
    if (dictation.listening) dictation.stop();
    setEditUndo(null);
    // AN review: an Undo question asked in the conversation being left is
    // answered "no" — its file belongs to that conversation, and a "yes"
    // pressed in the next one would undo a change the user is not looking at.
    undoQuestion.answer(false);
    // Review (41-c): so is the question before a reply that would split a
    // chat working on another computer (askBeforeSplit: its answers check
    // convGenRef, moved above, so neither runs in the next chat), and a key
    // held back from sending ("Send anyway" would send it from the next chat,
    // "Save it securely" would put the rest in the next chat's box; the
    // words stay in this chat's box and its draft).
    splitQuestion.answer(false);
    setHeldSecret(null);
    // Review 6 (41-c): so is the "Send to <computer>" card (it read THIS
    // chat; left open, Send would post the next chat's id under this one's
    // preview), its last words, the Share card (its cached preview is this
    // chat's) and the in-app folder tree (a pick would land in the next chat).
    setSendTo(null);
    setSentWords(null);
    setShareOpen(false);
    setDeliverablesOpen(false);
    setDeliverablesData(null);
    setDeliverablesErr(null);
    chatFolderPicker.close();
    // v1.324.0: an app resource picked for one conversation is not sent in
    // another.
    setAppResources([]);
    // v1.328.0: nor a chat picked with "@" (it may be the one opened next).
    setChatRefs([]);
    setChatRefNote("");
    setPromptForm(null);
  }

  // FE-P2-1: debounced (500ms) draft persistence on composer text edits so an
  // unexpected crash/reload preserves half-typed text; cancelled immediately on
  // send, leave, clear, or unmount. Programmatic thread transitions wrap their
  // composer reset/restore in `withoutDraftSync` so the left thread's saved
  // draft is never cleared or overwritten while `saveTargetRef` still names it.
  const draftTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const suppressDraftSyncRef = useRef(false);
  function cancelDraftTimer() {
    if (draftTimerRef.current !== null) {
      clearTimeout(draftTimerRef.current);
      draftTimerRef.current = null;
    }
  }
  function withoutDraftSync<T>(fn: () => T): T {
    const prev = suppressDraftSyncRef.current;
    suppressDraftSyncRef.current = true;
    try {
      return fn();
    } finally {
      suppressDraftSyncRef.current = prev;
    }
  }

  /** v1.323.0: keep the box's text as the open saved conversation's draft. */
  function saveDraftNow() {
    cancelDraftTimer();
    const id = saveTargetRef.current.id;
    if (!id) return;
    if (openingGenRef.current !== null && openingTargetIdRef.current !== id) return;
    writeDraft(id, composer.get().text);
  }

  useEffect(() => {
    let prevText = composer.get().text;
    const unsub = composer.subscribe(() => {
      const nextText = composer.get().text;
      if (nextText === prevText) return;
      prevText = nextText;
      cancelDraftTimer();
      if (suppressDraftSyncRef.current) return;
      const id = saveTargetRef.current.id;
      if (!id) return;
      if (openingGenRef.current !== null && openingTargetIdRef.current !== id) return;
      if (!nextText.trim()) {
        clearDraft(id);
        return;
      }
      draftTimerRef.current = setTimeout(() => {
        draftTimerRef.current = null;
        const curId = saveTargetRef.current.id;
        if (curId === id) writeDraft(id, composer.get().text);
      }, 500);
    });
    return () => {
      unsub();
      cancelDraftTimer();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- composer store is stable
  }, [composer]);

  // Leaving the chat page (another module, a reload) keeps the draft too —
  // and (v1.327.0) stamps the open chat as seen, like leaving it in place.
  useEffect(() => {
    const seen = () => markViewed(saveTargetRef.current.id ?? "", saveTargetRef.current.updatedAt);
    const onHide = () => {
      saveDraftNow();
      seen();
    };
    window.addEventListener("pagehide", onHide);
    return () => {
      window.removeEventListener("pagehide", onHide);
      saveDraftNow();
      seen();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reads refs only
  }, []);

  // Redesign S7: the sidebar's "New chat" while this page is open.
  const newChatRef = useRef<() => void>(() => {});
  useEffect(() => {
    const onNew = () => newChatRef.current();
    window.addEventListener(NEW_CHAT_EVENT, onNew);
    return () => window.removeEventListener(NEW_CHAT_EVENT, onNew);
  }, []);

  function newChat() {
    leaveConversation();
    forgetOpenThread(); // v1.311.0: the next visit starts fresh too
    chatGenRef.current += 1; // orphan any in-flight /chat reply
    // 04-a: a chat still being opened is left: this is a new chat.
    openingGenRef.current = null;
    openingTargetIdRef.current = null;
    setOpeningChat(false);
    stream.abort(); // tear down a live streaming turn (its throw won't fall back)
    tts.cancel(); // stop reading the old thread's reply
    setMessages([]);
    setSessionId(null);
    sessionTargetRef.current = "";
    awaitingIdRef.current = null;
    setAwaitingId(null); // also tears down any polling interval
    setChatBusy(false);
    setFailedTurn(null);
    setSaveFailure(null); // its Retry belonged to the conversation being left
    setAttachments([]);
    // A fresh conversation has no folder of its own until it is handed a file.
    convFolderRef.current = null;
    setWorkfolder(null);
    setWorkfolderNote("");
    folderCheckSeqRef.current++; // v1.443.0: an answer still on its way is about the chat being left
    setFolderProblem(null);
    // A selected project keeps its file essentials armed on a fresh
    // conversation (its folder stays live); otherwise nothing is armed.
    const proj = projectIdRef.current
      ? projects.find((p) => p.id === projectIdRef.current)
      : undefined;
    const projFolderLive = Boolean(proj?.root) && proj?.root_exists !== false;
    if (projFolderLive) {
      setSelectedTools(PROJECT_FILE_TOOLS);
      autoArmedRef.current = true;
    } else {
      setSelectedTools([]);
    }
    grantedToolsRef.current = []; // grants are per-conversation (v1.312.0)
    setGrantCapNote(null);
    setExtensionCapNote(null);
    setSelectedConnectors([]); // connector toggles are per-conversation
    // New chat returns to the user's DEFAULT posture (the localStorage one),
    // not the previous thread's — a YOLO grant is per-conversation consent and
    // must never leak into a conversation that never made it. The thread-open
    // reset does exactly this; without the same line here, opening a saved
    // YOLO thread and then clicking New chat left the fresh pane silently
    // auto-approving the whole ask tier (and a restored always_ask left it
    // over-carding). Deleting the open thread routes through here too.
    try {
      setApprovalMode(asApprovalMode(localStorage.getItem(APPROVAL_MODE_KEY)));
    } catch {
      setApprovalMode("approve_for_me");
    }
    approvalPinnedRef.current = false; // v1.353.0: the device default may land
    // v1.332.0: a new chat starts local only when the user's last choice was
    // — or when new chats start local only (v1.435.0, chat_new_local_only).
    setLocalOnlyNow(newChatLocalOnly(readLocalOnlyDefault(), newChatsLocalRef.current));
    localOnlyTouchedRef.current = false;
    localOnlyOffPressedRef.current = false;
    setLocalOnlyUnread(false);
    setLocalOnlyHeld([]);
    setLocalRefusal(null);
    setPreviewPath(null); // a fresh conversation starts without a preview
    setWorking(null);
    setThreadDocs([]); // document chips belong to their conversation
    // The standing summary belongs to its thread — and clearing it must ALSO
    // invalidate any in-flight fetch (refreshCompaction bumps the gen before
    // clearing), or a GET racing this New Chat resolves late, passes the gen
    // guard, and pins the OLD thread's summary onto a fresh conversation.
    void refreshCompaction(null);
    setCompactionOpen(false);
    sendSetupRef.current = false; // fresh conversation — nothing armed to persist
    setToolsOpen(false);
    setToolQuery("");
    setActiveSkill("");
    withoutDraftSync(() => composer.reset());
    setError(null);
    setNotice(null);
    setOffline(false);
    setThreadId(null);
    setAddressee([]); // a fresh conversation is with Iron Jarvis
    awaitingWhoRef.current = null;
    setCommMeta(null); // a fresh conversation is browser-owned again
    // Back to the defaults — the project folder while a project is selected,
    // else the user's own saved workspace/persona choices.
    try {
      setWorkspaceDir(
        projFolderLive
          ? (proj?.root as string)
          : window.localStorage.getItem(WORKSPACE_KEY) || null,
      );
      const savedPersona = window.localStorage.getItem(PERSONA_KEY);
      if (savedPersona) selectPersonaLocal(savedPersona);
    } catch {
      /* keep the current values */
    }
    saveTargetRef.current = { id: null }; // next completed turn creates a fresh thread
    sinceRef.current = null;
    finalizingRef.current = false;
    sendingRef.current = false;
    pinnedRef.current = true; // fresh pane follows new messages; retire any jump pill
    setShowJump(false);
    inputRef.current?.focus();
  }

  function prefill(text: string) {
    composer.setText(text);
    inputRef.current?.focus();
  }

  // onKeyDown moved into ComposerInput (v1.250.0, S-05) — it reads the "/"
  // match list and the highlighted row, which now live with the text.

  const started = messages.length > 0 || sessionId !== null || threadId !== null;
  const shareTitle =
    threads.find((t) => t.id === threadId)?.title?.trim() || "Chat";
  const personaNames = personas.map((p) => p.name);
  const curPersona = personas.find((p) => p.name === persona);
  const selectedPersonaDesc = curPersona?.description ?? "";
  // Show a Revert/Delete action for custom personas and overridden built-ins
  // (a pristine built-in has nothing to revert).
  const showRevertDelete =
    !isNewPersona &&
    !!curPersona &&
    (!curPersona.builtin || curPersona.overridden);

  /** v1.326.0 (calm chat): the breadcrumb's last part is the SAVED thread's
   *  title. An empty new chat shows no crumb, and neither does a first turn
   *  before its save lands (a moment): echoing the question there would put
   *  the same words on screen twice, right above the bubble that holds them. */
  const crumbTitle =
    threads.find((t) => t.id === threadId)?.title?.trim() ||
    (threadId && openedTitle?.id === threadId ? openedTitle.title.trim() : "");

  /**
   * THE CHAT TOP BAR (v1.326.0, calm chat W1-1). It replaces the chat card's
   * header row of buttons (v1.215.0: Voice, read aloud, Persona, edit,
   * Project) and the vertical project strip on the right.
   *
   * LEFT: where you are. "<project> / <thread title>", just the title with
   * no project, nothing on an empty new chat; then, in a project, its
   * Chat / Tasks / Board / Media views as plain text tabs (the same
   * ProjectViewTabs, so the tab roles and ids are unchanged).
   * RIGHT: a quiet Project button (opens the project panel drawer), Share
   * (moved here from under the composer) and "⋯", which holds hands-free
   * Voice chat, Read replies aloud, the Persona choice + its editor, and the
   * project panel toggle. Every control the old header had is one press (or
   * one press and the menu) away.
   *
   * It sits OUTSIDE the chat card, above both the conversation and a
   * project's Tasks/Board/Media surface, so one bar (and one tablist) serves
   * every view and nothing moves when the view changes. `shrink-0` in a flex
   * column whose only scrolling child is the transcript: never scrolled away,
   * and not `sticky` (v1.215.0's reason still holds). No border: the calm
   * look is hairlines at most, and the bar needs none.
   *
   * 36-a: none in Quick Ask's answer window. Its chat list, project, Share
   * and "⋯" are the main window's; the window's slim QuickAskHeader stands
   * in its place.
   */
  const menuRow =
    "flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.06] disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:bg-transparent";
  const chatTopBar = compact ? null : (
    <div
      data-testid="chat-topbar"
      className="flex min-h-12 shrink-0 flex-wrap items-center gap-x-3 gap-y-1 py-1 sm:h-12 sm:flex-nowrap sm:py-0"
    >
      {/* v1.329.0 (calm chat W4 F2): on a phone the chat list lives in the
          nav drawer (the same list the sidebar holds on a wide screen), and
          this quiet ghost opens it. Its name says which chats it opens on
          (the v1.315.0 rule). Not drawn while a sidebar holds the list. */}
      {!chatSlot && (
        <button
          type="button"
          data-testid="chat-open-chats"
          onClick={() => window.dispatchEvent(new CustomEvent("ij:toggle-nav"))}
          aria-label={`Chats${activeProject ? ` in ${activeProject.name}` : ""}${
            threads.length ? ` (${threads.length})` : ""
          }`}
          title="Your chats"
          className="-ml-1.5 inline-flex h-7 shrink-0 items-center gap-1.5 rounded-lg px-1.5 text-[13px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 md:hidden"
        >
          <MessageSquare size={14} aria-hidden />
          Chats
        </button>
      )}
      {/* v1.449.0 (readiness Wave C, item 27): on a phone the only New chat
          sat two taps deep, behind "Chats" in the drawer. One tap here, only
          where no sidebar holds the list (below md). */}
      {!chatSlot && (
        <button
          type="button"
          data-testid="chat-new-chat-phone"
          onClick={newChat}
          aria-label="Start a new chat"
          title="Start a new chat"
          className="inline-flex h-7 shrink-0 items-center gap-1 rounded-lg px-1.5 text-[13px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 md:hidden"
        >
          <Plus size={14} aria-hidden />
          New
        </button>
      )}
      {titleRename && titleRename.id === threadId ? (
        // v1.329.0 (calm chat W4 F8): the ⋯ menu's Rename. The title turns
        // into a box right where it is read; Enter saves, Escape leaves it as
        // it was, and clicking away saves (the list row's rename does too).
        <div
          data-testid="chat-title-rename"
          className="flex min-w-0 flex-1 items-center gap-1.5 text-[13px] text-zinc-500 sm:max-w-[28rem]"
        >
          {activeProject && (
            // On a phone the box needs the room more than the project name
            // does (the Project button still names it).
            <span className="hidden min-w-0 items-center gap-1.5 sm:flex">
              <span className="min-w-0 max-w-[10rem] shrink truncate" title={activeProject.name}>
                {activeProject.name}
              </span>
              <span aria-hidden className="shrink-0 text-zinc-600">
                /
              </span>
            </span>
          )}
          <input
            autoFocus
            value={titleRename.draft}
            onChange={(e) => {
              const v = e.target.value;
              setTitleRename((r) => (r ? { ...r, draft: v } : r));
            }}
            onFocus={(e) => e.currentTarget.select()}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (e.key === "Enter") {
                e.preventDefault();
                void endTitleRename(true, true);
              } else if (e.key === "Escape") {
                // Only the rename: never the composer's Stop or a drawer.
                e.preventDefault();
                e.stopPropagation();
                void endTitleRename(false, true);
              }
            }}
            onBlur={() => void endTitleRename(true, false)}
            aria-label="Rename this chat"
            placeholder="Chat name"
            className="field h-8 min-w-0 flex-1 py-1 text-[13px] text-zinc-100"
          />
        </div>
      ) : crumbTitle ? (
        <nav
          aria-label="Breadcrumb"
          data-testid="chat-breadcrumb"
          className="flex min-w-0 flex-1 items-center gap-1.5 text-[13px] text-zinc-500 sm:flex-initial"
        >
          {activeProject && (
            <>
              <span className="min-w-0 max-w-[14rem] shrink truncate" title={activeProject.name}>
                {activeProject.name}
              </span>
              <span aria-hidden className="shrink-0 text-zinc-600">
                /
              </span>
            </>
          )}
          <span
            aria-current="page"
            className="min-w-0 truncate font-medium text-zinc-100"
            title={crumbTitle}
          >
            {crumbTitle}
          </span>
        </nav>
      ) : (
        // Keeps the right-hand controls at the right on an empty new chat.
        <span aria-hidden className="flex-1 sm:hidden" />
      )}
      {activeProject && (
        // On a phone the tabs take their own line under the crumb; from sm
        // they sit beside it.
        <div className="order-last w-full sm:order-none sm:w-auto">
          <ProjectViewTabs view={projectView} onSelect={setProjectView} />
        </div>
      )}
      <div className="ml-auto flex shrink-0 items-center gap-1">
        {voiceMode && (
          // Hands-free voice is ON: say so where the user is looking and keep
          // its off switch one press away (the old header's red button).
          <button
            type="button"
            onClick={toggleVoiceMode}
            aria-label="End voice chat"
            title="End voice chat"
            className="inline-flex h-7 items-center gap-1.5 rounded-lg px-2 text-[12px] font-medium text-tone-danger transition-colors hover:bg-white/[0.06]"
          >
            <AudioLines size={14} />
            <span className="hidden sm:inline">Voice on</span>
          </button>
        )}
        {lastMicroapp && lastMicroapp.tid === threadId && (!workspaceOpen || previewPath !== lastMicroapp.path) && <button type="button" data-testid="chat-open-microapp" onClick={() => openDocPreview(lastMicroapp.path)} className="inline-flex h-7 items-center rounded-lg border border-emerald-400/20 bg-emerald-500/10 px-2 text-[12px] text-emerald-300 hover:bg-emerald-500/20">Open interactive view</button>}
        {/* v1.315.0's rule kept: icon-only below sm and NAMED with the
            project, so on a phone the button still says which one. */}
        <button
          ref={projectButtonRef}
          type="button"
          data-testid="chat-project-button"
          onClick={() => (workspaceOpen ? hideProjectPanel() : showProjectPanel("user"))}
          aria-expanded={workspaceOpen}
          aria-haspopup="dialog"
          aria-label={activeProject ? `Project: ${activeProject.name}` : "Project"}
          title={
            activeProject
              ? `Project: ${activeProject.name}. Its folder, files and knowledge`
              : // v1.356.0 re-review (G75): the folder hovers' own words.
                "Pick a project (or just a folder). Jarvis works on files in that folder."
          }
          className={`inline-flex h-7 items-center gap-1.5 rounded-lg px-2 text-[13px] transition-colors hover:bg-white/[0.06] hover:text-zinc-100 ${
            workspaceOpen ? "bg-white/[0.06] text-zinc-100" : "text-zinc-400"
          }`}
        >
          {activeProject ? <FolderKanban size={14} /> : <PanelRight size={14} />}
          <span className="hidden sm:inline">Project</span>
        </button>
        {phoneDoor && threadId && (
          <button
            type="button"
            data-testid="chat-phone-deliverables-btn"
            onClick={() => setDeliverablesOpen(true)}
            aria-label="Deliverables"
            title="View checked Office files and workspace deliverables"
            className="inline-flex h-7 items-center gap-1.5 rounded-lg px-2 text-[13px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100"
          >
            <FileText size={14} aria-hidden />
            <span>Deliverables</span>
          </button>
        )}
        <button
          type="button"
          onClick={() => setShareOpen(true)}
          disabled={!threadId}
          aria-label="Share this chat"
          title={
            threadId
              ? "Share this chat: the full transcript or a compacted digest"
              : "A chat can be shared after its first reply (it saves automatically)"
          }
          className="inline-flex h-7 items-center gap-1.5 rounded-lg px-2 text-[13px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent"
        >
          <Share2 size={14} />
          <span className="hidden sm:inline">Share</span>
        </button>
        <ChatMoreMenu
          // A fresh visit never opens with Delete already half-pressed, and
          // leaving the menu disarms it (the list row's menu does the same).
          onOpenChange={(open) => {
            setDeleteArmedId(null);
            // v1.329.0 (W5 G1): every visit opens with the project list folded.
            setMoreProjectsOpen(false);
            if (open) void readHandOverPeers();
          }}
        >
          {(closeMenu, menuTrigger) => (
            <>
              {/* v1.329.0 (calm chat W4 F8): THE OPEN CHAT'S OWN ACTIONS.
                  Only for a saved chat (a new chat has nothing to rename,
                  pin, archive or delete yet), and the very handlers the
                  chat list's row menu calls: renameThread, togglePin,
                  archiveThread (409 → ArchiveChatDialog) and the two-press
                  pressDelete. Each one that closes the menu hands focus to
                  the ⋯ button first, so a dialog that opens next (Archive's)
                  gives it back there, never to the page body. */}
              {threadId && (
                <>
                  <button
                    type="button"
                    data-testid="chat-more-rename"
                    onClick={() => {
                      const trigger = menuTrigger();
                      closeMenu();
                      startTitleRename(threadId, crumbTitle, trigger);
                    }}
                    className={menuRow}
                  >
                    <Pencil size={15} className="shrink-0 text-zinc-400" />
                    <span className="min-w-0 flex-1">Rename</span>
                  </button>
                  <button
                    type="button"
                    data-testid="chat-more-pin"
                    aria-pressed={pinnedIds.includes(threadId)}
                    onClick={() => {
                      menuTrigger()?.focus();
                      closeMenu();
                      togglePin(threadId);
                    }}
                    className={menuRow}
                  >
                    {pinnedIds.includes(threadId) ? (
                      <PinOff size={15} className="shrink-0 text-zinc-400" />
                    ) : (
                      <Pin size={15} className="shrink-0 text-zinc-400" />
                    )}
                    <span className="min-w-0 flex-1">
                      {pinnedIds.includes(threadId) ? "Unpin" : "Pin to top"}
                    </span>
                  </button>
                  {/* v1.329.0 (calm chat W5 G1): the rest of the row ⋯'s
                      actions, the same handlers: rememberThread,
                      crystallizeThread and assignThreadProject. A busy row
                      says so with aria-disabled rather than `disabled`, so
                      focus stays on it while it works (a disabled button
                      drops focus to the page). Memory keeps the menu open
                      (its spinner and check are the only feedback, as on the
                      row); the workflow card and a project move close it. */}
                  <button
                    type="button"
                    data-testid="chat-more-remember"
                    aria-disabled={rememberingId !== null || undefined}
                    onClick={() => void rememberThread(threadId)}
                    className={`${menuRow} aria-disabled:cursor-default aria-disabled:opacity-60`}
                  >
                    {rememberingId === threadId ? (
                      <Loader2 size={15} className="shrink-0 animate-spin text-accent-soft" />
                    ) : rememberedId === threadId ? (
                      <Check size={15} className="shrink-0 text-tone-success" />
                    ) : (
                      <Brain size={15} className="shrink-0 text-zinc-400" />
                    )}
                    <span className="min-w-0 flex-1">
                      {rememberedId === threadId ? "Saved to memory" : "Commit to memory"}
                    </span>
                  </button>
                  <button
                    type="button"
                    data-testid="chat-more-workflow"
                    aria-disabled={crystallizingId !== null || undefined}
                    onClick={async () => {
                      if (crystallizingId) return;
                      const trigger = menuTrigger();
                      await crystallizeThread(threadId);
                      // Focus goes back to ⋯ only if it is still in this menu
                      // (the call takes seconds; the user may have moved on).
                      if (trigger?.parentElement?.contains(document.activeElement)) {
                        trigger.focus();
                      }
                      closeMenu();
                    }}
                    className={`${menuRow} aria-disabled:cursor-default aria-disabled:opacity-60`}
                  >
                    {crystallizingId === threadId ? (
                      <Loader2 size={15} className="shrink-0 animate-spin text-accent-soft" />
                    ) : (
                      <GitBranch size={15} className="shrink-0 text-zinc-400" />
                    )}
                    <span className="min-w-0 flex-1">Turn into workflow</span>
                  </button>
                  <button
                    type="button"
                    data-testid="chat-more-teach"
                    aria-disabled={teachingId !== null || undefined}
                    onClick={async () => {
                      if (teachingId) return;
                      await teachThread(threadId);
                      closeMenu();
                    }}
                    className={`${menuRow} aria-disabled:cursor-default aria-disabled:opacity-60`}
                  >
                    {teachingId === threadId ? (
                      <Loader2 size={15} className="shrink-0 animate-spin text-accent-soft" />
                    ) : (
                      <GraduationCap size={15} className="shrink-0 text-zinc-400" />
                    )}
                    <span className="min-w-0 flex-1">Teach this to Iron Jarvis</span>
                  </button>
                  {/* Next leaps 41-c: one row per paired computer whose own
                      card lets this one hand it a whole chat. Not while a
                      reply is on its way (the chat would go half-told). */}
                  {handOverPeers.map((name) => (
                    <button
                      key={`send-to-${name}`}
                      type="button"
                      data-testid={`chat-more-send-to-${name}`}
                      title={handOverHint(name)}
                      disabled={busy}
                      onClick={() => {
                        menuTrigger()?.focus();
                        closeMenu();
                        setSentWords(null);
                        setSendTo({ peer: name, gen: convGenRef.current });
                      }}
                      className={menuRow}
                    >
                      <MonitorUp size={15} className="shrink-0 text-zinc-400" />
                      <span className="min-w-0 flex-1">{sendToLabel(name)}</span>
                    </button>
                  ))}
                  <button
                    type="button"
                    data-testid="chat-more-project"
                    aria-expanded={moreProjectsOpen}
                    onClick={() => setMoreProjectsOpen((v) => !v)}
                    className={menuRow}
                  >
                    <FolderKanban size={15} className="shrink-0 text-zinc-400" />
                    <span className="min-w-0 flex-1">Add to project</span>
                    <ChevronRight
                      size={13}
                      className={`shrink-0 text-zinc-500 transition-transform ${
                        moreProjectsOpen ? "rotate-90" : ""
                      }`}
                    />
                  </button>
                  {moreProjectsOpen && (
                    <div
                      data-testid="chat-more-project-list"
                      role="group"
                      aria-label="Add to project"
                      className="max-h-44 overflow-y-auto pl-4"
                    >
                      {projects.length === 0 ? (
                        <p className="px-2.5 py-2 text-[12px] text-zinc-500">
                          No projects yet. Make one with the Project button
                          above the chat.
                        </p>
                      ) : (
                        <>
                          {projects.map((pr) => (
                            <button
                              key={pr.id}
                              type="button"
                              aria-pressed={projectId === pr.id}
                              aria-disabled={assigningThread || undefined}
                              onClick={async () => {
                                if (assigningThread) return;
                                const trigger = menuTrigger();
                                if (await assignThreadProject(threadId, pr.id)) {
                                  trigger?.focus();
                                  closeMenu();
                                }
                              }}
                              className={`${menuRow} aria-disabled:cursor-default aria-disabled:opacity-60`}
                            >
                              <span className="min-w-0 flex-1 truncate">{pr.name}</span>
                              {projectId === pr.id && (
                                <Check size={13} className="shrink-0 text-accent-soft" />
                              )}
                            </button>
                          ))}
                          {projectId && (
                            <button
                              type="button"
                              data-testid="chat-more-project-remove"
                              aria-disabled={assigningThread || undefined}
                              onClick={async () => {
                                if (assigningThread) return;
                                const trigger = menuTrigger();
                                if (await assignThreadProject(threadId, null)) {
                                  trigger?.focus();
                                  closeMenu();
                                }
                              }}
                              className={`${menuRow} text-zinc-400 aria-disabled:cursor-default aria-disabled:opacity-60`}
                            >
                              <X size={13} className="shrink-0" />
                              <span className="min-w-0 flex-1">Remove from project</span>
                            </button>
                          )}
                        </>
                      )}
                    </div>
                  )}
                  <button
                    type="button"
                    data-testid="chat-more-archive"
                    onClick={() => {
                      menuTrigger()?.focus();
                      closeMenu();
                      void archiveThread(threadId);
                    }}
                    title="Hide it from the chat list. It is kept, and comes back from Archived"
                    className={menuRow}
                  >
                    <Archive size={15} className="shrink-0 text-zinc-400" />
                    <span className="min-w-0 flex-1">Archive</span>
                  </button>
                  <div className="my-1 h-px bg-white/[0.06]" />
                </>
              )}
              <button
                type="button"
                onClick={() => {
                  closeMenu();
                  toggleVoiceMode();
                }}
                disabled={!dictation.supported}
                aria-pressed={voiceMode}
                // The visible words are the name, so the accessible name holds
                // what a sighted user reads.
                aria-label={voiceMode ? "Voice on" : "Voice chat"}
                title={
                  voiceMode
                    ? "End voice chat"
                    : dictation.supported
                      ? "Speak, hear the replies, hands-free"
                      : dictation.reason || "Voice isn't available here yet"
                }
                className={menuRow}
              >
                <AudioLines
                  size={15}
                  className={`shrink-0 ${voiceMode ? "text-tone-danger" : "text-zinc-400"}`}
                />
                <span className="min-w-0 flex-1">{voiceMode ? "Voice on" : "Voice chat"}</span>
                {voiceMode && <span className="text-[12px] text-tone-danger">On</span>}
              </button>
              {tts.supported && (
                <button
                  type="button"
                  onClick={tts.toggle}
                  aria-pressed={tts.enabled}
                  title={tts.enabled ? "Spoken replies are on. Press to mute" : "Read replies aloud"}
                  className={menuRow}
                >
                  {tts.enabled ? (
                    <Volume2 size={15} className="shrink-0 text-accent-soft" />
                  ) : (
                    <VolumeX size={15} className="shrink-0 text-zinc-400" />
                  )}
                  <span className="min-w-0 flex-1">Read replies aloud</span>
                  <span className="text-[12px] text-zinc-500">{tts.enabled ? "On" : "Off"}</span>
                </button>
              )}
              {/* v1.332.0: the same "Local only" switch as the composer chip. */}
              <button
                type="button"
                data-testid="chat-more-local-only"
                aria-pressed={localOnly}
                onClick={() => toggleLocalOnly()}
                title={localOnly ? localOnlyOnTitle(localOnlyUnread) : LOCAL_ONLY_TITLE_OFF}
                className={menuRow}
              >
                <House
                  size={15}
                  className={`shrink-0 ${localOnly ? "text-tone-success" : "text-zinc-400"}`}
                />
                <span className="min-w-0 flex-1">{LOCAL_ONLY_MENU_ROW}</span>
                {localOnly && <Check size={13} className="shrink-0 text-tone-success" />}
              </button>
              <div className="my-1 h-px bg-white/[0.06]" />
              <div className="px-2.5 pb-1 pt-1.5">
                <label
                  htmlFor="chat-persona-select"
                  className="mb-1 block text-[12px] text-zinc-500"
                >
                  Persona
                </label>
                <div className="flex items-center gap-1.5">
                  <select
                    id="chat-persona-select"
                    aria-label="Persona"
                    value={persona}
                    onChange={(e) => {
                      const v = e.target.value;
                      setPersonaEditorOpen(false);
                      if (v === NEW_PERSONA) {
                        // The editor opens below the bar; get out of its way.
                        closeMenu();
                        startNewPersona();
                      } else choosePersona(v);
                    }}
                    disabled={busy}
                    title={
                      persona === NEW_PERSONA
                        ? "Create a new persona"
                        : selectedPersonaDesc || "Persona for replies"
                    }
                    className="field min-w-0 flex-1 py-1.5 text-[13px]"
                  >
                    {/* Tolerate a saved persona the daemon no longer lists. */}
                    {!personaNames.includes(persona) && persona !== NEW_PERSONA && (
                      <option value={persona}>{personaTitle(persona)}</option>
                    )}
                    {personas.map((p) => (
                      <option key={p.name} value={p.name} title={p.description}>
                        {p.title || capitalize(p.name)}
                        {p.overridden ? " ·" : ""}
                      </option>
                    ))}
                    <option value={NEW_PERSONA}>+ New persona…</option>
                  </select>
                  <button
                    type="button"
                    onClick={() => {
                      closeMenu();
                      if (personaEditorOpen) closePersonaEditor();
                      else openPersonaEditor();
                    }}
                    disabled={busy || persona === NEW_PERSONA}
                    aria-pressed={personaEditorOpen}
                    title="Modify this persona"
                    aria-label="Modify persona"
                    className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg transition-colors hover:bg-white/[0.06] disabled:cursor-not-allowed disabled:opacity-50 ${
                      personaEditorOpen ? "text-accent-soft" : "text-zinc-400"
                    }`}
                  >
                    <Pencil size={14} />
                  </button>
                </div>
              </div>
              <div className="my-1 h-px bg-white/[0.06]" />
              <button
                type="button"
                onClick={() => {
                  closeMenu();
                  if (workspaceOpen) hideProjectPanel();
                  // This row unmounts with the menu, so name the "⋯"
                  // button as where focus comes back on close.
                  else showProjectPanel("user", menuTrigger());
                }}
                aria-pressed={workspaceOpen}
                className={menuRow}
              >
                {workspaceOpen ? (
                  <PanelRightClose size={15} className="shrink-0 text-zinc-400" />
                ) : (
                  <PanelRightOpen size={15} className="shrink-0 text-zinc-400" />
                )}
                <span className="min-w-0 flex-1">
                  {workspaceOpen ? "Hide project panel" : "Show project panel"}
                </span>
              </button>
              {/* Phase 3 (v1.791.0): Chat -> Chat › Code workspace handoff. */}
              <button
                type="button"
                data-testid="chat-more-continue-code"
                onClick={() => {
                  closeMenu();
                  const folder = workspaceDir || atFilesRoot || null;
                  const latest = requestBefore(messagesRef.current, messagesRef.current.length);
                  stageCodingStart({
                    text: latest || "",
                    folder,
                    localOnly: localOnlyRef.current,
                  });
                  if (!announceChatViewLink(CODING_OFFER_HREF)) {
                    window.location.assign(CODING_OFFER_HREF);
                  }
                }}
                className={menuRow}
              >
                <Code2 size={15} className="shrink-0 text-zinc-400" />
                <span className="min-w-0 flex-1">Continue in Code</span>
              </button>
              {/* The intelligence plan, release 6: the list behind the
                  fullness gauge, reachable in ANY saved chat (the gauge
                  itself stays quiet until a chat is half full). */}
              {threadId && (
                <button
                  type="button"
                  data-testid="chat-more-filling"
                  onClick={() => {
                    fillingReturnRef.current = menuTrigger();
                    closeMenu();
                    // One small panel in that corner at a time: the list
                    // and the conversation map share it.
                    setMapOpen(false);
                    setFillingOpen(true);
                  }}
                  className={menuRow}
                >
                  <Gauge size={15} className="shrink-0 text-zinc-400" />
                  <span className="min-w-0 flex-1">{FILLING_TITLE}</span>
                </button>
              )}
              {threadId && (
                <>
                  <div className="my-1 h-px bg-white/[0.06]" />
                  {/* Deleting is permanent: the first press arms it and says
                      so (the menu stays open), the second deletes. The same
                      pressDelete as the list row, so the open chat is left
                      for a new one, as there. */}
                  <button
                    type="button"
                    data-testid="chat-more-delete"
                    data-armed={deleteArmedId === threadId ? "true" : undefined}
                    onClick={() => {
                      if (deleteArmedId === threadId) {
                        menuTrigger()?.focus();
                        closeMenu();
                      }
                      pressDelete(threadId);
                    }}
                    className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-[13px] text-tone-danger transition-colors hover:bg-tone-danger/10"
                  >
                    <Trash2 size={15} className="shrink-0" />
                    <span className="min-w-0 flex-1">
                      {deleteArmedId === threadId ? deleteArmedWords(busy) : "Delete chat"}
                    </span>
                  </button>
                  {/* v1.335.0: what this chat has used (read when the
                      panel opens; nothing when there is nothing to say). */}
                  <ChatUsageLine threadId={threadId} />
                </>
              )}
            </>
          )}
        </ChatMoreMenu>
        {/* NO "New chat" HERE on a wide screen (v1.215.0). The thread rail's
            header already carries one; two buttons doing one thing is the
            duplication the user called out in the Agents module. The one
            exception is the phone's `md:hidden` button at the bar's start
            (v1.449.0), where the rail — and its New chat — is in a drawer. */}
      </div>
    </div>
  );

  // v1.250.0 (S-05): ONE handlers object for every MessageRow, identity-stable
  // for the life of the page. Each method calls through a ref refreshed on
  // every render, so a memoized row's props change only when its own message
  // does — a keystroke or a streamed token no longer invalidates 50 bubbles.
  // The implementations below are the SAME functions the inline map called;
  // all of them are hoisted `function` declarations, so reading them here is
  // safe wherever this sits in the body.
  const rowImpl: RowHandlers = {
    retryTask: (task) => {
      if (task) composer.setText(task);
      inputRef.current?.focus();
    },
    // v1.402.0: Keep going — the stopped run's own session carries on, its
    // conversation kept; the hand-off is followed here like any other.
    keepGoing: (session) => {
      if (busy || sendingRef.current) return;
      // 41-c: a chat working on another computer asks before a reply starts here.
      if (askBeforeSplit(() => rowImplRef.current.keepGoing(session))) return;
      // The same start a send makes (`send`): one turn at a time, re-pinned
      // to the bottom, no stale error above it.
      sendingRef.current = true;
      pinnedRef.current = true;
      setShowJump(false);
      setError(null);
      setOffline(false);
      void sendAgent(KEEP_GOING_MESSAGE, { keepGoing: session });
    },
    regenerate: (choice) => regenerate(choice),
    switchVersion: (index, to) => switchVersion(index, to),
    continueReply: () => continueReply(),
    readAloud: (index) => {
      const msg = messagesRef.current[index];
      if (msg?.content) tts.readAloud(msg.content, `reply-${index}`);
    },
    editMessage: (index) => {
      // v1.278.0: the message goes back into the box with its files and the
      // conversation is cut BEFORE it. The cut is saved at once when anything
      // precedes it; an emptied thread is re-saved by the resend itself.
      if (busy) return;
      const target = messagesRef.current[index];
      if (!target || target.role !== "user") return;
      const kept = messagesRef.current.slice(0, index);
      setEditUndo({ before: messagesRef.current, text: composer.get().text, files: attachmentsRef.current });
      setMessages(kept);
      if (kept.length) queueSave(kept);
      composer.setText(target.content);
      setAttachments(attachmentsOf(target));
      // v1.328.0: the chats it pointed at come back as chips with it.
      setChatRefs(target.chatRefs ?? []);
      setChatRefNote("");
      inputRef.current?.focus();
    },
    crystallize: (id) => void crystallizeThread(id),
    handOff: (index) => void handOffPanelReply(index),
    startHandOff: (index) => startHandOffAgain(index),
    rateReply: (index, rating) => {
      const cur = messagesRef.current;
      if (!cur[index] || cur[index].role !== "assistant") return;
      const updated = cur.map((m, j) => (j === index ? { ...m, rating } : m));
      messagesRef.current = updated;
      setMessages(updated);
      // The buttons are disabled mid-turn, so this never races a turn's save.
      queueSave(updated);
    },
    settleSuggestion: (index, next) => {
      // v1.305.0: the answer is remembered for every LATER save too — a turn
      // that started before the press ends with a history still holding the
      // open ask, and queueSave runs every save through this map.
      settledSuggestionsRef.current.set(next.id, next);
      const cur = messagesRef.current;
      const target = cur[index];
      if (!target || target.suggestion?.id !== next.id) return;
      const updated = cur.map((m, j) => (j === index ? { ...m, suggestion: next } : m));
      messagesRef.current = updated;
      setMessages(updated);
      // Mid-turn the turn's own end save carries it (through the map); a
      // save now would race that turn's start save for the same thread.
      if (!busy) queueSave(updated);
    },
    settleClientQuestion: (index, next) => {
      // v1.499.0: exactly like settleSuggestion — remembered for every later
      // save, stored on its message, saved now unless a turn is running.
      // Remembered against the message's own question object (v1.499.1).
      const cur = messagesRef.current;
      const target = cur[index];
      if (!target?.clientQuestion || decodeClientQuestion(target.clientQuestion)?.id !== next.id) return;
      rememberClientAnswer(settledClientQuestionsRef.current, target.clientQuestion, next);
      const updated = cur.map((m, j) => (j === index ? { ...m, clientQuestion: next } : m));
      messagesRef.current = updated;
      setMessages(updated);
      if (!busy) queueSave(updated);
    },
    settleWorkNotice: (index, next) => {
      // 03-b: exactly like settleClientQuestion — remembered for every later
      // save (by the suggestion's id: it rides one reply, ever), stored on
      // its message, saved now unless a turn is running.
      const cur = messagesRef.current;
      const target = cur[index];
      if (decodeWorkNotice(target?.workNotice)?.id !== next.id) return;
      settledWorkNoticesRef.current.set(next.id, next);
      const updated = cur.map((m, j) => (j === index ? { ...m, workNotice: next } : m));
      messagesRef.current = updated;
      setMessages(updated);
      if (!busy) queueSave(updated);
    },
    settleRepeatLine: (index, next) => {
      // 19-c: exactly like settleWorkNotice — remembered for every later
      // save (by the line's id: it rides one reply), stored on its message,
      // saved now unless a turn is running.
      const cur = messagesRef.current;
      const target = cur[index];
      if (decodeRepeatLine(target?.repeatLine)?.id !== next.id) return;
      settledRepeatLinesRef.current.set(next.id, next);
      const updated = cur.map((m, j) => (j === index ? { ...m, repeatLine: next } : m));
      messagesRef.current = updated;
      setMessages(updated);
      if (!busy) queueSave(updated);
    },
    settlePeerQuestion: (index, next) => {
      // Next leaps 41-b: exactly like settleWorkNotice — remembered for every
      // later save (by the question's id), stored on its message, saved now
      // unless a turn is running. The daemon wrote the same state already.
      const cur = messagesRef.current;
      const target = cur[index];
      if (decodePeerQuestion(target?.peerQuestion)?.id !== next.id) return;
      settledPeerQuestionsRef.current.set(next.id, next);
      const updated = cur.map((m, j) => (j === index ? { ...m, peerQuestion: next } : m));
      messagesRef.current = updated;
      setMessages(updated);
      if (!busy) queueSave(updated);
    },
    memoryShown: (index) => {
      // Next leaps 15-a: "never twice for the same items in one chat". The
      // items are remembered for this chat at once (a turn that began before
      // the press saves its own history, without the mark), and the mark is
      // stored on the message so a reopened chat keeps it.
      const cur = messagesRef.current;
      const target = cur[index];
      if (!target || target.role !== "assistant") return;
      const chat = saveTargetRef.current.id ?? "";
      const seen = memoryShownRef.current.get(chat) ?? new Set<string>();
      for (const it of decodeMemoryUsed(target.used)) seen.add(itemKey(it));
      memoryShownRef.current.set(chat, seen);
      if (target.usedShown) return;
      const updated = cur.map((m, j) => (j === index ? { ...m, usedShown: true } : m));
      messagesRef.current = updated;
      setMessages(updated);
      if (!busy) queueSave(updated);
    },
    memoryPopDone: () => setMemoryPopTurn(null),
    settleConfigCard: (index, cardIndex, next) => {
      // Like settleSuggestion: remembered for every later save, so a turn
      // that began before the press cannot write the unsettled card back.
      settledCardsRef.current.set(cardId(next), next);
      const cur = messagesRef.current;
      const target = cur[index];
      if (!target?.configCards?.[cardIndex]) return;
      const cards = target.configCards.map((c, k) => (k === cardIndex ? next : c));
      const updated = cur.map((m, j) => (j === index ? { ...m, configCards: cards } : m));
      messagesRef.current = updated;
      setMessages(updated);
      if (!busy) queueSave(updated);
      // v1.351.0 (G15): an app's token saved here turns that app ON for this
      // chat, so the next message has its tools without the "+" menu. An
      // Undo settles the same card again: that never turns the app back on.
      // A2 review (v1.448.0): a tool server the chat added is a pack like an
      // app's — its toggle goes on the same way (lib/appConnect.connectorIdOf).
      const app = next.kind === "secret" && next.saved && !next.undone ? connectorIdOf(next.name) : "";
      if (app) turnOnConnectors([app]);
      // v1.435.0 (D3): an Undo of a "Local only changed" card puts this
      // chat's switch back (the daemon already did), so later saves agree.
      const lo = localOnlyAfterUndo(next);
      if (lo !== null && lo !== localOnlyRef.current && (lo || localOnlyHeldRef.current.length === 0)) {
        setLocalOnlyNow(lo);
        markSetupChanged();
      }
    },
    continueConnected: (index, cardIndex) => {
      // v1.351.0 (G15): "GitHub connected · 26 tools" → Continue. The card
      // remembers it was pressed (every later save, like any settled card),
      // the app is on for this chat, and the task goes on as an ordinary
      // message the user can read: "<App> is connected. Please carry on
      // with: <the question it was asked for>".
      const cur = messagesRef.current;
      const card = cur[index]?.configCards?.[cardIndex];
      const connected = connectedOf(card);
      // A send that would not go out now (a file still uploading queues the
      // BOX's text, a turn is starting) leaves the card un-pressed, so its
      // Continue is still there instead of the task being lost.
      if (
        !card ||
        card.kind !== "secret" ||
        !connected ||
        connected.continued ||
        connected.tools <= 0 ||
        busy ||
        uploadingRef.current ||
        sendingRef.current
      )
        return;
      const next: ConfigCard = { ...card, connected: { ...connected, continued: true } } as AppSecretCard;
      settledCardsRef.current.set(cardId(next), next);
      const cards = (cur[index].configCards ?? []).map((c, k) => (k === cardIndex ? next : c));
      const updated = cur.map((m, j) => (j === index ? { ...m, configCards: cards } : m));
      messagesRef.current = updated;
      setMessages(updated);
      turnOnConnectors([connected.app]);
      // No save here: the turn send() starts saves the conversation, and the
      // settled-card map carries the pressed card into that save. The card's
      // app is named so "add a task in Todoist" stays the task, not a request.
      send(continueText(connected.name, taskBefore(updated, index, { id: connected.app, name: connected.name })));
    },
    chatScope: () => ({ threadId: saveTargetRef.current.id ?? "", localOnly: localOnlyRef.current }),
    continueElsewhere: (index) => {
      // Readiness 12B (G15): the same Continue as the key card's, for an app
      // connected somewhere else. A send that would not go out now (a file
      // still uploading, a turn starting) leaves the line, so the task is not
      // lost. An extension is turned on for this chat, as the card does.
      const now = connectedNow;
      if (!now || now.index !== index || busy || uploadingRef.current || sendingRef.current) return;
      const text = continueText(now.name, taskBefore(messagesRef.current, index, { id: now.app, name: now.name }));
      setConnectedNow(null);
      // The switch is state, read when the message is built: an extension
      // turned on here goes out with THIS message — sent once the switch has
      // landed (the effect below). Already on, or no room left: send now.
      if (now.mcp && withConnectors(selectedConnectors, [now.app], MAX_CONNECTORS) !== selectedConnectors) {
        continueAfterSwitchRef.current = text;
        turnOnConnectors([now.app]);
        return;
      }
      send(text);
    },
    // v1.426.0 (Wave 6, E2): "Work on this in a coding session" — the
    // request the reply answers goes into the Code view's box (and the
    // project's folder is chosen), never retyped; nothing is sent until the
    // user presses Send there. Any other door is a plain link.
    // v1.426.0 review: a Local only chat's request starts its coding session
    // Local only too (the door must not carry the words out of that promise).
    openDoor: (index, door) => {
      if (onPhoneDoor()) {
        const pathOnly = (door.href.split(/[?#]/, 1)[0] || "/").replace(/\/+$/, "") || "/";
        if (pathOnly !== "/" && pathOnly !== "/chat") {
          setNotice("Open this on your PC.");
          return true;
        }
      }
      // 36-a review: in Quick Ask's window a door's page opens in the MAIN
      // window with the request it carries (lib/quickAnswer.doorToMainWindow):
      // staged here, then handed over with the page, Local only kept. Never
      // the Code view in place: this window shows the chat alone.
      if (
        compact &&
        doorToMainWindow(door.href, () => {
          const local = localOnlyRef.current;
          if (isCodingOffer(door.href)) {
            stageCodingStart({ text: requestBefore(messagesRef.current, index), folder: atFilesRoot, localOnly: local });
          } else {
            startMissionFromDoor(messagesRef.current, index, door.href, local);
          }
        })
      ) {
        return true;
      }
      return (
        startCodingFromDoor(messagesRef.current, index, door.href, atFilesRoot, localOnlyRef.current) ||
        // v1.455.0 (Wave G item 26): the team door carries the request into the
        // objective composer (lib/missionStart); its link then opens the page.
        startMissionFromDoor(messagesRef.current, index, door.href, localOnlyRef.current)
      );
    },
    // Idea 39 (39-b): "Start it here" — the request the reply answers (the
    // user's OWN words, never the model's) starts the work in THIS chat:
    // POST /missions for an objective, POST /build/sessions for a coding
    // session (its first turn starts with those words). The daemon writes
    // the live card into the chat, announced like any of its lines; it is
    // read here at once too. A second press for the same request gets the
    // first one back (the daemon's guard). Refusals are said in its words.
    startHere: (index, door) => {
      const start = door.start;
      const chatId = saveTargetRef.current.id;
      if (!start || !chatId || saveTargetRef.current.daemon) return;
      const request = requestBefore(messagesRef.current, index);
      if (!request.trim()) {
        setNotice("The request this answers could not be found, so nothing was started.");
        return;
      }
      const folder = workspaceDir || atFilesRoot || "";
      const coding = start.kind === "coding";
      const body = coding
        ? codingStartBody({
            request,
            chatId,
            requestTurn: start.requestTurn,
            folder,
            localOnly: localOnlyRef.current,
          })
        : objectiveStartBody({
            request,
            chatId,
            requestTurn: start.requestTurn,
            folder: workspaceDir,
            projectId: projectIdRef.current,
          });
      return post(coding ? "/build/sessions" : "/missions", body)
        .then(() => rereadOpenThread())
        .catch((e) => {
          const bodyCode = (e as { body?: { code?: unknown } } | null)?.body?.code;
          setNotice(
            bodyCode === "phone_refused"
              ? "Open this on your PC."
              : e instanceof ApiError
                ? e.message
                : "That could not start.",
          );
        });
    },
    // v1.455.0 (Wave F, item 16): the failed media job's own request, made
    // again as the next message (every card and spend check applies to it).
    retryMedia: (jobId) => {
      if (busy || uploadingRef.current || sendingRef.current) return;
      get<{ kind?: unknown; prompt?: unknown }>(`/media/jobs/${encodeURIComponent(jobId)}`)
        .then((job) => {
          const text = mediaRetryText(job?.kind, job?.prompt);
          if (text) sendRef.current(text);
          else setNotice(MEDIA_RETRY_GONE);
        })
        .catch((e) => {
          const f = failureOf(e);
          setNotice(f.status === 404 ? MEDIA_RETRY_GONE : couldnt("make it again", f));
        });
    },
    promote: (content) => promoteNoteToKnowledge(content),
    // 36-a review: a file pressed in Quick Ask's window (which draws no file
    // panel) continues the chat in the main window with that file open.
    openDocument: (path) => (compact ? openFileInMainWindow(path) : openDocPreview(path)),
    undoFor: (path) => undoForPath(path),
    undoWrite: (actionId, path) => undoWrite(actionId, path),
  };
  // v1.325.0: what the newest reply's "Try again with…" offers. Recent picks
  // are read when the catalog or the pick changes, never per keystroke.
  const regenOptions = useMemo(
    () => ({ models, recent: readRecentModels(), current: choice }),
    [models, choice],
  );
  // v1.355.0 (G62): per row, when an agent's line was asked for and whether
  // a remote is still being waited on — worked out once per messages change
  // (never per keystroke or token), handed to each row as a string and a
  // boolean so the memoized rows hold.
  const panelFacts = useMemo(
    () => ({ asked: panelAskedAt(messages), waiting: panelWaiting(messages) }),
    [messages],
  );
  // v1.358.0 (lane 8C): each agent reply paired with the settled hand-off
  // row above it that already carries its run's receipt (lib/runReceipt):
  // the row keeps the facts, the reply draws no second copy.
  const runPairs = useMemo(() => pairRunReceipts(messages), [messages]);
  // Idea 39 (39-b): the replies whose request was already started here (a
  // live card names the turn it came from): their "Start it here" is gone.
  const startedTurns = useMemo(() => {
    const out = new Set<string>();
    for (const x of messages) {
      const live = x.role === "assistant" ? decodeLiveRun(x.liveRun) : null;
      if (live?.fromTurn) out.add(live.fromTurn);
    }
    return out;
  }, [messages]);
  // 39-b review: the reports that came home in this chat, so a coding card
  // says its reply is "below" only when it is.
  const reportKeys = useMemo(() => reportKeysOf(messages), [messages]);
  // Readiness 12B (G15): the app the NEWEST reply offered to connect (its
  // Connect door, or an app's key card not saved here) — and, once the
  // Directory's own list reads it "connected" (connected on the Directory,
  // an OAuth sign-in, a key saved in Settings › Connections), that reply
  // offers the card's Continue. The list is read when the offer appears and
  // when this window comes back into view — never on a timer, never while a
  // turn runs. Nothing is sent by itself: a press continues.
  const connectOfferNow = useMemo(() => (busy ? null : connectOffer(messages)), [messages, busy]);
  const connectOfferKey = connectOfferNow?.key ?? "";
  const [connectedNow, setConnectedNow] = useState<(ConnectedNow & { index: number }) | null>(null);
  useEffect(() => {
    setConnectedNow(null);
    const offer = connectOfferNow;
    if (!offer) return;
    let alive = true;
    const read = () => {
      get<{ connectors?: unknown }>("/connectors")
        .then((d) => {
          if (!alive) return;
          const hit = nowConnected(offer.apps, d?.connectors);
          setConnectedNow(hit ? { ...hit, index: offer.index } : null);
        })
        .catch(() => {}); // an unread list offers nothing — the door still works
    };
    read();
    const onFocus = () => read();
    const onVisible = () => {
      if (document.visibilityState === "visible") read();
    };
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      alive = false;
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onVisible);
    };
    // The offer's key holds its index and apps: one read per offer.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [connectOfferKey]);
  // A Continue that turned an extension on for this chat sends once the
  // switch has landed, so the message carries it (`continueElsewhere`).
  const continueAfterSwitchRef = useRef<string | null>(null);
  useEffect(() => {
    const text = continueAfterSwitchRef.current;
    if (!text) return;
    continueAfterSwitchRef.current = null;
    send(text);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedConnectors]);
  // Calm chat W1-5 (v1.326.0): what the receipt's "answered by …" calls the
  // model. v1.329.0 (G2): the SAME name the composer's model chip uses (the
  // catalog's label, else friendlyModelName: "Opus 4.8", never
  // "claude-opus-4-8"); lib/answeredModel holds the rule. No model on the
  // route: undefined, and the receipt names the provider instead. Returns a
  // STRING so each memoized row re-renders only when its own name changes.
  const answeredModelName = useCallback(
    (route: TurnRoute | undefined): string | undefined => answeredModelNameFor(route, models),
    [models],
  );
  const rowImplRef = useRef(rowImpl);
  rowImplRef.current = rowImpl;
  const rowHandlers = useMemo<RowHandlers>(
    () => ({
      retryTask: (task) => rowImplRef.current.retryTask(task),
      keepGoing: (session) => rowImplRef.current.keepGoing(session),
      regenerate: (choice) => rowImplRef.current.regenerate(choice),
      switchVersion: (index, to) => rowImplRef.current.switchVersion(index, to),
      continueReply: () => rowImplRef.current.continueReply(),
      readAloud: (index) => rowImplRef.current.readAloud(index),
      editMessage: (index) => rowImplRef.current.editMessage(index),
      crystallize: (id) => rowImplRef.current.crystallize(id),
      handOff: (index) => rowImplRef.current.handOff(index),
      startHandOff: (index) => rowImplRef.current.startHandOff(index),
      settleSuggestion: (index, next) =>
        rowImplRef.current.settleSuggestion(index, next),
      settleClientQuestion: (index, next) =>
        rowImplRef.current.settleClientQuestion(index, next),
      settleWorkNotice: (index, next) => rowImplRef.current.settleWorkNotice(index, next),
      settleRepeatLine: (index, next) => rowImplRef.current.settleRepeatLine(index, next),
      settlePeerQuestion: (index, next) => rowImplRef.current.settlePeerQuestion(index, next),
      memoryShown: (index) => rowImplRef.current.memoryShown(index),
      memoryPopDone: () => rowImplRef.current.memoryPopDone(),
      rateReply: (index, rating) => rowImplRef.current.rateReply(index, rating),
      retryMedia: (jobId) => rowImplRef.current.retryMedia(jobId),
      settleConfigCard: (index, cardIndex, next) =>
        rowImplRef.current.settleConfigCard(index, cardIndex, next),
      continueConnected: (index, cardIndex) =>
        rowImplRef.current.continueConnected(index, cardIndex),
      continueElsewhere: (index) => rowImplRef.current.continueElsewhere(index),
      chatScope: () => rowImplRef.current.chatScope(),
      openDoor: (index, door) => rowImplRef.current.openDoor(index, door),
      startHere: (index, door) => rowImplRef.current.startHere(index, door),
      promote: (content) => rowImplRef.current.promote(content),
      openDocument: (path) => rowImplRef.current.openDocument(path),
      undoFor: (path) => rowImplRef.current.undoFor(path),
      undoWrite: (actionId, path) => rowImplRef.current.undoWrite(actionId, path),
    }),
    [],
  );
  // 48-a: an EARLIER message's row (MessageRow `readOnly`) draws no press
  // that takes its index; should one ever reach it, it does nothing, since
  // that index is the message's place in the chat, not one in `messages`.
  // Opening a file it names is reading, so that one stays.
  const olderRowHandlers = useMemo<RowHandlers>(() => {
    const none = () => {};
    return {
      retryTask: none,
      keepGoing: none,
      regenerate: none,
      switchVersion: none,
      continueReply: none,
      readAloud: none,
      editMessage: none,
      crystallize: none,
      handOff: none,
      startHandOff: none,
      settleSuggestion: none,
      settleClientQuestion: none,
      settleWorkNotice: none,
      settleRepeatLine: none,
      // 41-b: the daemon settles the question's line itself.
      settlePeerQuestion: none,
      memoryShown: none,
      memoryPopDone: none,
      rateReply: none,
      retryMedia: none,
      settleConfigCard: none,
      continueConnected: none,
      continueElsewhere: none,
      chatScope: () => rowImplRef.current.chatScope(),
      openDoor: () => false,
      startHere: none,
      promote: async () => {},
      openDocument: (path) => rowImplRef.current.openDocument(path),
      undoFor: () => null,
      undoWrite: none,
    };
  }, []);
  // 48-a: stable props for the memoized OlderMessages, so a page render
  // that changes nothing there does not walk every row held.
  const olderImplRef = useRef({
    reach: onOlderReach,
    press: onOlderPress,
    retryGap: onOlderRetryGap,
    later: onOlderLater,
  });
  olderImplRef.current = {
    reach: onOlderReach,
    press: onOlderPress,
    retryGap: onOlderRetryGap,
    later: onOlderLater,
  };
  const olderReach = useCallback(() => olderImplRef.current.reach(), []);
  const olderPress = useCallback(() => olderImplRef.current.press(), []);
  const olderRetryGap = useCallback(() => olderImplRef.current.retryGap(), []);
  const olderLater = useCallback(() => void olderImplRef.current.later(), []);
  const olderInView = useCallback((inView: boolean) => {
    olderInViewRef.current = inView;
  }, []);
  const renderOlderRow = useCallback(
    (m: ChatMessage, seq: number) => (
      <MessageRow
        m={m}
        i={seq}
        isLast={false}
        prevUser=""
        canRegen={false}
        busy={false}
        threadId={threadId}
        projectId={projectId}
        crystallizingId={null}
        answeredName={answeredModelName(m.route)}
        readOnly
        h={olderRowHandlers}
      />
    ),
    [threadId, projectId, answeredModelName, olderRowHandlers],
  );

  // The ⋯ beside every row, in the chat list AND (v1.328.0) the Archived
  // view; its menu knows which list it was opened from.
  // 48-c: a search result found by the words said in a chat opens it AT
  // that message (a title match opens it as before).
  const searchLandAt = (id: string): number | null => {
    const row = searchRows?.find((t) => t.id === id);
    return row && row.match === "text" ? landAt(row.position) : null;
  };
  // v1.446.0: a search result's matched words, under its title.
  const threadRowDetail = (t: ThreadSummary) => {
    const snippet = searchRows ? (t as ChatSearchRow).snippet : "";
    return snippet ? <ThreadSnippet snippet={snippet} /> : null;
  };
  // v1.760.0: drag a chat to the foot of the list (or onto Archived) to
  // archive it; a chat still working asks first, as its ⋯ Archive does.
  const chatDrag = useArchiveDrag<ArchiveDrag>((d) => {
    if (d.kind === "session") void archiveThread(d.row.id);
  });
  const threadRowAction = (t: ThreadSummary) => (
    /* v1.315.0: visible by default — a touch screen has no
       hover, so the old opacity-0 left an invisible target.
       Only a hover-capable pointer hides it until the row is
       hovered or focused (where it takes the age's place). */
    <span
      className={`absolute right-1 top-1/2 flex -translate-y-1/2 items-center gap-0.5 transition-opacity focus-within:opacity-100 [@media(hover:hover)]:group-hover/thread:opacity-100 ${
        threadMenu?.id === t.id
          ? "opacity-100"
          : "[@media(hover:hover)]:opacity-0"
      }`}
    >
      {/* v1.760.0 (the owner: "a simple archive button that glows when you
          hover over it"): beside the ⋯; not in the Archived view. */}
      {archivedView ? null : (
        <ArchiveGlowButton
          testId={`thread-archive-button-${t.id}`}
          label={`Archive ${t.title || "this chat"}`}
          title={CHAT_ARCHIVE_TITLE}
          onPress={() => void archiveThread(t.id)}
          className="h-7 w-7 md:h-6 md:w-6"
        />
      )}
      <button
        type="button"
        onClick={(e) => openThreadMenu(e, t.id)}
        aria-label={`Options for ${t.title || "chat"}`}
        aria-haspopup="menu"
        aria-expanded={threadMenu?.id === t.id}
        title="Chat options"
        className={`grid h-7 w-7 place-items-center rounded-md transition-colors hover:bg-white/[0.06] md:h-6 md:w-6 ${
          threadMenu?.id === t.id
            ? "bg-white/[0.06] text-zinc-200"
            : "text-zinc-500 hover:text-zinc-200"
        }`}
      >
        <MoreHorizontal size={14} />
      </button>
    </span>
  );

  // The sidebar's New chat always reaches this render's newChat.
  newChatRef.current = newChat;
  // Redesign S7: the thread rail, lifted into a value so it can render in the
  // app sidebar (portal) or in place — one element, one behaviour.
  // v1.329.0 (calm chat W5 G3): a slot that scrolls as ONE column (the phone
  // nav drawer, `data-flow="column"`) takes the rail at its full height, so
  // the list is never a short scroll box inside the drawer's own scroll.
  const slotFlows = chatSlot?.getAttribute("data-flow") === "column";
  const threadRail = (
            <section
              data-testid="chat-thread-rail"
              data-in-sidebar={chatSlot ? "true" : undefined}
              className={
                // v1.329.0: no card around it beside the chat either (a
                // pop-out window, the only place it still sits in the page
                // since v1.500.0): one hairline divides it.
                slotFlows
                  ? "flex flex-col"
                  : chatSlot
                    ? "flex min-h-0 flex-1 flex-col"
                    : "flex h-full min-h-0 flex-col overflow-hidden border-r hairline pr-2"
              }
            >
              {/* THE MODULE'S NAME, TOP LEFT, INSIDE THIS CARD (v1.215.0) —
                  "We can also put the chat title in the card on the left just
                  like in agents". `ModuleTitle` is the SAME component the other
                  pages use, at a smaller size: the hover/focus/tap popover and
                  its a11y wiring have one implementation, not two. */}
              <div className={chatSlot ? "hidden" : "shrink-0 px-3 pt-2.5"}>
                <ModuleTitle
                  title="Chat"
                  hint={CHAT_HINT}
                  className="text-[15px] font-semibold tracking-tight text-zinc-50"
                  iconSize={11}
                />
              </div>
              {/* v1.329.0 (calm chat W6 H1): the list's top is the SAME as
                  off /chat (SidebarChats): one quiet search, at the same
                  place in the sidebar. In a project chat the filter is a
                  quiet pair of ghosts just below it ("All chats" / "Only
                  <project>", the one in effect filled), never a second
                  uppercase heading or an underlined link. Beside the chat
                  (no sidebar) the rail keeps its own "Threads" label and
                  New chat, as before. */}
              <div className={chatSlot ? "shrink-0 px-1 pb-1.5 pt-0.5" : "shrink-0 px-3 pb-2 pt-1.5"}>
                {chatSlot ? null : (
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[11px] font-medium uppercase tracking-wide text-zinc-500">
                      Threads
                    </span>
                    <button
                      type="button"
                      onClick={newChat}
                      className="inline-flex h-7 shrink-0 items-center gap-1 whitespace-nowrap rounded-[10px] px-2 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
                      title="Start a new conversation"
                    >
                      <Plus size={13} /> New chat
                    </button>
                  </div>
                )}
                {listedThreads.length > 0 && (
                  // `isolate` + `z-[1]` (the v1.313.0 rule): the icon must
                  // paint OVER the field, not under its fill.
                  <div className={`relative isolate ${chatSlot ? "" : "mt-2"}`}>
                    <Search
                      size={12}
                      aria-hidden="true"
                      className="pointer-events-none absolute left-2.5 top-1/2 z-[1] -translate-y-1/2 text-zinc-500"
                    />
                    <input
                      value={threadQuery}
                      onChange={(e) => setThreadQuery(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                        // As off /chat: Escape clears the box first; the
                        // phone drawer around it closes only when there is
                        // nothing left to clear.
                        if (e.key === "Escape" && threadQuery) {
                          e.stopPropagation();
                          setThreadQuery("");
                        }
                      }}
                      placeholder="Search chats…"
                      aria-label="Search chats"
                      className="field w-full py-1.5 pl-8 text-[12px]"
                    />
                  </div>
                )}
                {/* v1.446.0: the search inside chats could not be reached;
                    the box is filtering the names it already has. */}
                {chatSearch.failed ? (
                  <p
                    role="status"
                    data-testid="thread-search-fallback"
                    className="px-1 pt-1.5 text-[12px] leading-relaxed text-zinc-500"
                  >
                    {CHAT_SEARCH_FALLBACK_WORDS}
                  </p>
                ) : null}
                {/* v1.315.0 (thread-rail-scope-silent): the list says which
                    chats it shows, and the other chats are one press away;
                    the switch changes the LIST only. */}
                {activeProject && (
                  <ThreadRailFilter
                    projectName={activeProject.name}
                    only={railScoped}
                    onChange={setRailOnly}
                  />
                )}
              </div>
              {/* THE ONLY SCROLLING PART of the rail. `min-h-0` is load-bearing:
                  a flex child's default `min-height:auto` refuses to shrink
                  below its content, so without it the list grows the card past
                  the bottom of the window. (v1.329.0: no `max-h` floor any
                  more; below md the rail is only ever in the phone drawer.)
                  v1.329.0 (G3): in a one-column slot (the phone drawer) it does
                  not scroll at all; the drawer scrolls, once. */}
              <div
                data-testid="thread-rail-scroll"
                className={slotFlows ? "p-0.5" : chatSlot ? "min-h-0 flex-1 overflow-y-auto p-0.5" : "min-h-0 flex-1 overflow-y-auto p-1.5"}
              >
                {archivedView ? (
                  /* v1.328.0 (calm chat W3-3): the ARCHIVED view, in the
                     list's place. Every project's archived chats, one plain
                     list; a row's ⋯ offers Unarchive and Delete, and pressing
                     a row brings the chat back and opens it. */
                  <div data-testid="thread-archived-view" className="min-w-0">
                    <div className="flex items-center gap-2 px-1 pb-1">
                      <button
                        type="button"
                        onClick={() => setArchivedView(false)}
                        data-testid="thread-archived-back"
                        className="inline-flex h-7 items-center gap-1 rounded-[10px] px-1.5 text-[12px] text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
                      >
                        <ArrowLeft size={13} aria-hidden="true" />
                        Chats
                      </button>
                      <h3 className="ml-auto pr-1.5 text-[11px] font-medium uppercase tracking-[0.06em] text-zinc-500">
                        Archived
                      </h3>
                    </div>
                    {archivedThreads.length === 0 ? (
                      <p className="px-2.5 py-3 text-xs leading-relaxed text-zinc-500">
                        No archived chats.
                      </p>
                    ) : visibleArchived.length === 0 ? (
                      <p className="px-2.5 py-3 text-xs leading-relaxed text-zinc-500">
                        No archived chats match “{threadQuery.trim()}”.
                      </p>
                    ) : (
                      <>
                        <p className="px-2.5 pb-1.5 text-[12px] leading-relaxed text-zinc-500">
                          Opening one brings it back to your chats.
                        </p>
                        <ThreadGroups
                          threads={visibleArchived}
                          projects={projects}
                          activeId={null}
                          onOpen={(id) => void unarchiveThread(id, true)}
                          headings={false}
                          limit={Infinity}
                          rowAction={threadRowAction}
                          rowDetail={threadRowDetail}
                        />
                        {!threadQuery.trim() && archivedOlderUi.may ? (
                          <ShowOlderChats
                            testId="thread-archived-show-older"
                            busy={archivedOlderUi.busy}
                            failed={archivedOlderUi.failed}
                            onPress={() => void loadOlderArchived()}
                          />
                        ) : null}
                      </>
                    )}
                  </div>
                ) : threadsLoading && threads.length === 0 ? (
                  <div className="space-y-1 p-1">
                    {[0, 1, 2, 3].map((i) => (
                      <div key={i} className="skeleton h-9 w-full" />
                    ))}
                  </div>
                ) : threadsFailed && threads.length === 0 ? (
                  /* v1.449.0 (Wave B, item 16): a failed read with nothing
                     to show says so — lib/loadFailed's words, Try again
                     re-reading the rail's own scope — never "No saved
                     chats yet", which a user with chats reads as a loss. */
                  <LoadFailedLine
                    thing="Your chats"
                    error={threadsFailed}
                    onRetry={() => void refreshThreads()}
                    testId="thread-rail-failed"
                    className="px-2.5 py-3 text-xs leading-relaxed text-zinc-500"
                  />
                ) : (railLead ? listedThreads.length : threads.length) === 0 ? (
                  <p className="px-2.5 py-3 text-xs leading-relaxed text-zinc-500">
                    {(railScoped && activeProject) || railLead
                      ? "No chats in this project yet."
                      : "No saved chats yet. Conversations appear here after the first reply."}
                  </p>
                ) : (railLead ? visibleThreads.length + visibleOthers.length : visibleThreads.length) === 0 ? (
                  <p className="px-2.5 py-3 text-xs leading-relaxed text-zinc-500">
                    No chats match “{threadQuery.trim()}”.
                  </p>
                ) : (
                  /* v1.327.0 (calm chat W2-1): grouped under projects, each
                     row a status dot (running / waiting / unread), the title
                     and a short age. The "Only <project>" filter makes it one
                     plain list (its header already names the project) and a
                     search shows every match; otherwise five per group, then
                     "Show more". Rename, pin and the ⋯ menu ride the rows'
                     slots exactly as before.
                     v1.329.0 (G3): in a project chat the same grouped list,
                     that project's group first and open (`lead`), the other
                     groups folded to a heading with its dot (`foldOthers`); a
                     search opens them all. */
                  <>
                  {railLead && threads.length === 0 && !threadQuery.trim() ? (
                    <p
                      data-testid="thread-rail-project-empty"
                      className="px-2.5 pb-1 pt-2 text-[12px] leading-relaxed text-zinc-500"
                    >
                      No chats in this project yet.
                    </p>
                  ) : null}
                  <ThreadGroups
                    threads={railLead ? [...visibleThreads, ...visibleOthers] : visibleThreads}
                    projects={projects}
                    activeId={threadId}
                    onOpen={(id) => void openThread(id, { at: searchLandAt(id) })}
                    statuses={threadStatusMap}
                    pinnedIds={pinnedIds}
                    lead={railLead}
                    foldOthers={Boolean(railLead)}
                    forceOpen={Boolean(threadQuery.trim())}
                    headings={!(railScoped && activeProject)}
                    limit={(railScoped && activeProject) || threadQuery.trim() ? Infinity : GROUP_LIMIT}
                    rowEditor={(t) =>
                      renamingId === t.id ? (
                        <input
                          autoFocus
                          value={renameDraft}
                          onChange={(e) => setRenameDraft(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                            if (e.key === "Enter") {
                              e.preventDefault();
                              void renameThread(t.id, renameDraft);
                            } else if (e.key === "Escape") {
                              // Only the rename: never the phone drawer the
                              // list may be sitting in (it closes on Escape).
                              e.stopPropagation();
                              setRenamingId(null);
                            }
                          }}
                          onBlur={() => void renameThread(t.id, renameDraft)}
                          aria-label="Rename chat"
                          className="field my-0.5 w-full py-1 text-[13px]"
                        />
                      ) : null
                    }
                    rowBadge={(t) =>
                      // A MESSAGING thread names where it comes from (the
                      // v1.315.0 cue, now beside the title).
                      t.owner === "daemon" ? (
                        <span
                          className="shrink-0 text-[11px] text-accent-soft/80"
                          title={
                            isSidebarChat(t.comm_channel)
                              ? "From the browser sidebar"
                              : "Messaging thread"
                          }
                        >
                          {capitalize(t.comm_channel || "linked")}
                        </span>
                      ) : null
                    }
                    rowAction={threadRowAction}
                    rowActionWide
                    onRowDragStart={(t, e) => {
                      startRowDrag(e, CHAT_DRAG_TYPE, t.id);
                      chatDrag.begin({
                        kind: "session",
                        row: { id: t.id, title: (t.title || "").trim() || "Untitled chat", running: false },
                      });
                    }}
                    rowDetail={threadRowDetail}
                  />
                  {!threadQuery.trim() && olderUi.may ? (
                    <ShowOlderChats
                      busy={olderUi.busy}
                      failed={olderUi.failed}
                      onPress={() => void loadOlderThreads()}
                    />
                  ) : null}
                  </>
                )}
                {/* v1.328.0: work an archive could not stop from here is
                    named, never called stopped. */}
                {archiveNote ? (
                  <p
                    role="status"
                    data-testid="thread-archive-note"
                    className="mx-1 mt-2 flex items-start gap-2 rounded-[10px] border hairline px-2.5 py-2 text-[12px] leading-relaxed text-zinc-400"
                  >
                    <span className="min-w-0 flex-1">{archiveNote}</span>
                    <button
                      type="button"
                      onClick={() => setArchiveNote(null)}
                      aria-label="Dismiss"
                      className="shrink-0 text-zinc-500 transition-colors hover:text-zinc-200"
                    >
                      <X size={12} />
                    </button>
                  </p>
                ) : null}
              </div>
              {/* v1.760.0: while a chat is dragged, the one place to drop it;
                  after an archive, the note that says where it went. Under
                  the scrolling list, so neither is ever scrolled away. */}
              {chatDrag.drag && chatDrag.dropProps ? (
                <div className="shrink-0 px-1.5 pb-1.5">
                  <ArchiveDropZone
                    testId="thread-archive-drop"
                    words={dropWords(chatDrag.drag, { noun: "chat" })}
                    over={chatDrag.over}
                    dropProps={chatDrag.dropProps}
                  />
                </div>
              ) : chatArchNote.note && !archivedView ? (
                <div className="shrink-0 px-1.5 pb-1.5">
                  <ArchivedNote
                    key={chatArchNote.note.at}
                    testId="thread-archived-note"
                    {...archivedNoteWords(
                      chatArchNote.note.rows.map((r) => r.title),
                      { noun: "chat" },
                    )}
                    onShow={() => {
                      chatArchNote.clear();
                      setArchivedView(true);
                      setArchiveLanded((k) => k + 1);
                      void refreshArchived();
                    }}
                    onBringBack={() => {
                      const rows = chatArchNote.note?.rows ?? [];
                      chatArchNote.clear();
                      void (async () => {
                        for (const r of rows) await unarchiveThread(r.id);
                      })();
                    }}
                    onClose={chatArchNote.clear}
                  />
                </div>
              ) : null}
              {/* v1.328.0: the way into the Archived view, quiet at the foot
                  of the list, only while something is archived.
                  2026-12-18 (the owner: "pin Archived above the line where
                  the icons are"): PINNED under the scrolling list, last, so
                  it stays at the foot of the list's room however few chats
                  there are (it sat right under the last chat). */}
              {!archivedView && archivedThreads.length > 0 ? (
                <div className={`shrink-0 pt-1 ${chatSlot ? "px-0.5" : "px-1.5 pb-1"}`} data-testid="thread-archived-foot">
                  <button
                    type="button"
                    onClick={() => {
                      setArchivedView(true);
                      void refreshArchived();
                    }}
                    data-testid="thread-archived-link"
                    {...(chatDrag.dropProps ?? {})}
                    data-over={chatDrag.dropProps && chatDrag.over ? "true" : undefined}
                    className={`relative flex h-7 w-full items-center gap-1.5 rounded-[10px] pl-[22px] pr-2.5 text-left text-[12px] transition-colors hover:bg-white/[0.06] hover:text-zinc-300 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
                      chatDrag.dropProps ? "archive-drop text-zinc-300" : "text-zinc-500"
                    }`}
                  >
                    <LandedIcon landed={archiveLanded} />
                    Archived ({archivedThreads.length})
                    <LandedRing landed={archiveLanded} testId="thread-archived-glow" />
                  </button>
                </div>
              ) : null}
            </section>
  );

  // Calm chat W1-3 (v1.326.0): a NEW chat (nothing said, nothing running) puts
  // the composer in the middle of the screen. The SAME composer element moves
  // to the bottom dock after the first message: only its containers change
  // layout, so the typed text and the focus survive the move.
  // 36-a: never in Quick Ask's answer window. A quick question is already on
  // its way, so the composer sits at the bottom from the first frame.
  const emptyHero = !compact && messages.length === 0 && !busy;

  // 36-a: Quick Ask's answer window. Esc hides it (after the page's own
  // menus had their turn), the hotkey pressed while it is open puts the
  // cursor back in the box, and a door to another page opens in the main
  // window (lib/quickAnswer.useAnswerWindow). Nothing at all outside it.
  const focusComposer = useCallback(() => inputRef.current?.focus(), []);
  useAnswerWindow(compact, focusComposer);
  // 36-c: and it tells the desktop which turn it is writing, in which chat,
  // and whether it still runs, so a closed window's answer shows a dot when
  // it ends and the hotkey shows it again (nothing at all outside it).
  useQuickTurnReport(compact, threadId, chatBusy, quickTurnRef);
  const continueInMainWindow = () => {
    // The save that named the chat may be newer than the `threadId` state.
    const id = saveTargetRef.current.id || threadId;
    if (id) void toMainWindow({ thread: id });
  };
  // 36-a review: "Continue in the main window" with a file of this chat open
  // beside it there (the main window's chat takes it: takeMainWindowFile).
  function openFileInMainWindow(path: string) {
    const id = saveTargetRef.current.id || threadId;
    if (id) void toMainWindow({ thread: id, file: path });
  }

  // v1.353.0 (G36): the empty chat's machine check and connect-your-apps
  // line, from ONE read of GET /onboarding the first time the empty chat
  // shows this visit. Never polled, never part of the status-line poll; a
  // failed read (an older daemon) shows nothing rather than a guess.
  const [homeReadiness, setHomeReadiness] = useState<HomeReadiness | null>(null);
  const homeReadinessAskedRef = useRef(false);
  useEffect(() => {
    // v1.455.0 (Wave F, item 12): asked once per EMPTY CHAT, not once per
    // visit. The "Next:" line keys off a real model having answered, which
    // happens in the chat this read was made for; a read kept from before the
    // first answer never showed it. Leaving the empty chat (the first message
    // went) lets the next new empty chat ask again. Still never polled.
    if (!emptyHero) {
      homeReadinessAskedRef.current = false;
      return;
    }
    if (homeReadinessAskedRef.current) return;
    homeReadinessAskedRef.current = true;
    let alive = true;
    let settled = false;
    get<unknown>("/onboarding")
      .then((raw) => {
        settled = true;
        if (alive) setHomeReadiness(decodeHomeReadiness(raw));
      })
      .catch(() => {
        // Nothing to say, so the lines stay away; a later new chat or reconnect asks again.
        settled = true;
        if (alive) homeReadinessAskedRef.current = false;
      });
    return () => {
      alive = false;
      if (!settled) homeReadinessAskedRef.current = false;
    };
  }, [emptyHero, daemonEpoch]);

  // The project chip and its menu. ONE definition, drawn in one of two places:
  // in the card's toolbar once the conversation has a message, and just above
  // the card on a new chat (where it names the project, so a phone shows the
  // name too, and the menu opens downward because the top of the screen is
  // the greeting). Same label, same title, same menu either way.
  const projectSwitch = (where: "toolbar" | "above") => {
    const above = where === "above";
    return (
      <div ref={projPopRef} className={above ? "relative" : "sm:relative"}>
        <button
          type="button"
          onClick={() => {
            setProjMenuOpen((v) => !v);
            setToolMenuOpen(false);
          }}
          aria-expanded={projMenuOpen}
          aria-haspopup="true"
          aria-label="Switch project"
          title={
            activeProject
              ? `Working in "${activeProject.name}". Click to switch projects or go plain chat.`
              : "Work inside a project. Replies draw on its files and knowledge."
          }
          className={
            above
              ? `inline-flex h-8 max-w-full items-center gap-1.5 rounded-full px-3 text-[13px] transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 hover:bg-white/[0.06] ${
                  activeProject ? "text-accent-soft" : "text-zinc-500 hover:text-zinc-200"
                }`
              : `${composerChipClass(Boolean(activeProject))} ${fitIconChip("project")}`
          }
        >
          <FolderKanban size={14} className="shrink-0" />
          {above ? (
            <>
              <span className="min-w-0 truncate">
                {activeProject ? activeProject.name : "No project"}
              </span>
              <ChevronDown size={13} className="shrink-0 opacity-70" aria-hidden />
            </>
          ) : (
            /* v1.315.0: icon-only on a phone (the title above and the top
               bar's breadcrumb still name the project). v1.400.0: and in a
               desktop toolbar out of room (lib/toolbarFit's `project`
               step, the first it takes). */
            activeProject && (
              <span className={`hidden max-w-[9rem] truncate sm:inline ${fitWords("project")}`}>
                {activeProject.name}
              </span>
            )
          )}
        </button>
        {projMenuOpen && (
          <div
            data-fit-ignore=""
            className={`absolute left-0 z-20 max-h-64 w-60 overflow-y-auto rounded-xl border border-white/10 bg-ink-900 p-1 shadow-lg shadow-black/40 ${
              above ? "top-full mt-2" : "bottom-full mb-2"
            }`}
          >
            <button
              type="button"
              onClick={() => {
                chooseProject("");
                setProjMenuOpen(false);
              }}
              className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13px] transition-colors hover:bg-white/[0.06] ${
                !projectId ? "text-accent-soft" : "text-zinc-300"
              }`}
            >
              <MessageSquare size={13} className="shrink-0" />
              Plain chat, no project
            </button>
            {projects.map((p) => (
              <button
                key={p.id}
                type="button"
                onClick={() => {
                  chooseProject(p.id);
                  setProjMenuOpen(false);
                }}
                className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13px] transition-colors hover:bg-white/[0.06] ${
                  projectId === p.id ? "text-accent-soft" : "text-zinc-300"
                }`}
              >
                <FolderKanban size={13} className="shrink-0" />
                <span className="min-w-0 truncate">{p.name}</span>
              </button>
            ))}
            <Link
              href="/projects"
              onClick={() => setProjMenuOpen(false)}
              className="flex w-full items-center gap-2 rounded-lg border-t hairline px-2.5 py-2 text-left text-[12px] text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-accent-soft"
            >
              <Plus size={13} className="shrink-0" />
              New project / manage all ↗
            </Link>
          </div>
        )}
      </div>
    );
  };

  // The PreflightNote, built once: on a new chat it sits quietly UNDER the
  // card (W1-3), in a conversation it stays in the notices tray above it.
  const preflightNote = (
    <PreflightNote
      provider={splitChoice(choice).provider || health.defaultProvider}
      available={
        health.byProvider[
          splitChoice(choice).provider || health.defaultProvider
        ]
      }
      stale={health.stale}
      cooldownS={
        // Optional-chained on purpose (v1.232.0): this map is newer
        // than the hook's other fields, and a caller holding an
        // older shape must not take the whole composer down.
        health.cooldownByProvider?.[
          splitChoice(choice).provider || health.defaultProvider
        ]
      }
      signedOut={
        // v1.234.0: same optional-chain rule as cooldownS.
        health.signedOutByProvider?.[
          splitChoice(choice).provider || health.defaultProvider
        ]
      }
      // Readiness 12A (G33): the machine's own name, never "fleet-custom".
      catalog={models}
    />
  );

  return (
    // Next leaps 15-a: behind the Code view the chat is hidden, so a "From
    // memory" pop-up (drawn over the page) closes and never opens by itself.
    <MemoryUsedHidden.Provider value={surfaceHidden}>
    <PageShell className="space-y-0">
      {/* NOTHING STANDS ABOVE THE WORK (v1.215.0). The page header and the
          standing blurb that followed it are both gone: the title moved into
          the thread rail, its explanation moved behind that title, and the
          controls moved into the chat card's own header. What is left starts
          at the top of the module. */}
      <Reveal>
        {/* THE MODULE FILLS THE APP (v1.215.0), the same frame the Agents room
            uses: `md:h-[calc(100vh-4.5rem)]` is the title bar (2.5rem) plus
            MainContent's own `py-4` (2rem) — minus the demo strip's height
            (`--ij-strip-h`, published by SimulatedBanner, v1.314.0), so the row ends exactly where the
            window does and only the panes inside it scroll. `items-stretch`
            (was `items-start`) is what lets all three columns take that
            height. Below md it is a plain stack — three columns on a phone is
            three unusable columns — and each pane carries its own capped
            height there instead. */}
        <div
          data-testid="chat-room"
          className={
            compact
              ? // 36-a: Quick Ask's answer window is ONE column that fills the
                // small window at every width (the title bar and
                // MainContent's py-4, as below; there is no switch row), so
                // the transcript scrolls and the composer stays at the bottom.
                "flex h-[calc(100vh-4.5rem-var(--ij-strip-h,0px))] min-h-[16rem] flex-col gap-2"
              : "flex flex-col gap-4 md:h-[calc(100vh-4.5rem-var(--ij-strip-h,0px)-var(--ij-switch-h,0px))] md:min-h-[28rem] md:flex-row md:items-stretch"
          }
        >
          {/* Threads: in the app sidebar on a wide screen (redesign S7) and
              in the phone nav drawer while it is open (v1.329.0, calm chat W4
              F2), portaled. v1.500.0 (ONE sidebar): a HIDDEN sidebar keeps
              its slot (it stays mounted, display:none), so the list never
              drops back here as a second column. With no slot at all (a
              pop-out window, which has no sidebar) the
              rail sits beside the chat from md up; on a phone it never sits
              in the page: the top bar's Chats opens the drawer, which holds
              this same list (one list, not two). 36-a: Quick Ask's answer
              window has no chat list at all (the chat is in the main
              window's list like any other). */}
          {compact ? null : chatSlot ? (
            createPortal(threadRail, chatSlot)
          ) : (
          <aside
            data-testid="chat-rail-aside"
            className="hidden shrink-0 md:block md:h-full md:w-60"
          >
            {threadRail}
          </aside>
          )}

          {/* ⋯ thread menu popout (v1.114.0) — portaled to <body> so neither
              the Card's overflow-hidden nor a themed backdrop-filter can clip
              or reposition it. One menu at a time; every action either closes
              it or (memory) shows its progress inline. */}
          {typeof document !== "undefined" &&
            createPortal(
              <AnimatePresence>
                {threadMenu &&
                  (() => {
                    // v1.328.0: a menu opened in the Archived view is about
                    // an archived chat: Unarchive and Delete only.
                    // v1.446.0: an archived search result the Archived list
                    // has not read yet is found too.
                    const mt = (archivedView
                      ? [...archivedThreads, ...(searchRows ?? [])]
                      : listedThreads
                    ).find((x) => x.id === threadMenu.id);
                    if (!mt) return null;
                    const pinned = pinnedIds.includes(mt.id);
                    const item =
                      "flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.06]";
                    return (
                      <m.div
                        ref={threadMenuRef}
                        role="menu"
                        aria-label={`Options for ${mt.title || "chat"}`}
                        initial={{ opacity: 0, scale: 0.96, y: threadMenu.up ? 4 : -4 }}
                        animate={{ opacity: 1, scale: 1, y: 0 }}
                        exit={{ opacity: 0, scale: 0.98 }}
                        transition={{ duration: 0.12, ease: "easeOut" }}
                        style={{
                          position: "fixed",
                          left: Math.max(8, threadMenu.x - 224),
                          ...(threadMenu.up
                            ? { bottom: window.innerHeight - threadMenu.y }
                            : { top: threadMenu.y }),
                          transformOrigin: threadMenu.up ? "bottom right" : "top right",
                        }}
                        className="z-50 w-56 rounded-xl border border-white/10 bg-ink-900 p-1 shadow-lg shadow-black/40"
                      >
                        {archivedView ? (
                          <button
                            type="button"
                            role="menuitem"
                            className={item}
                            data-testid="thread-menu-unarchive"
                            onClick={() => void unarchiveThread(mt.id)}
                          >
                            <ArchiveRestore size={14} className="shrink-0 text-zinc-400" />
                            Unarchive
                          </button>
                        ) : (
                          <>
                          <button
                            type="button"
                            role="menuitem"
                            className={item}
                            onClick={() => {
                              setRenameDraft(mt.title || "");
                              setRenamingId(mt.id);
                              setThreadMenu(null);
                            }}
                          >
                            <Pencil size={14} className="shrink-0 text-zinc-400" />
                            Rename
                          </button>
                          <button
                            type="button"
                            role="menuitem"
                            className={item}
                            onClick={() => {
                              togglePin(mt.id);
                              setThreadMenu(null);
                            }}
                          >
                            {pinned ? (
                              <PinOff size={14} className="shrink-0 text-zinc-400" />
                            ) : (
                              <Pin size={14} className="shrink-0 text-zinc-400" />
                            )}
                            {pinned ? "Unpin" : "Pin to top"}
                          </button>
                          {/* Memory keeps the menu OPEN: the spinner→check that
                              used to live on the row icon now lives here, and
                              closing instantly would hide the only feedback. */}
                          <button
                            type="button"
                            role="menuitem"
                            className={item}
                            disabled={rememberingId !== null}
                            onClick={() => void rememberThread(mt.id)}
                          >
                            {rememberingId === mt.id ? (
                              <Loader2 size={14} className="shrink-0 animate-spin text-accent-soft" />
                            ) : rememberedId === mt.id ? (
                              <Check size={14} className="shrink-0 text-tone-success" />
                            ) : (
                              <Brain size={14} className="shrink-0 text-zinc-400" />
                            )}
                            {rememberedId === mt.id ? "Saved to memory" : "Commit to memory"}
                          </button>
                          <button
                            type="button"
                            role="menuitem"
                            className={item}
                            disabled={crystallizingId !== null}
                            onClick={() => void crystallizeThread(mt.id)}
                          >
                            {crystallizingId === mt.id ? (
                              <Loader2 size={14} className="shrink-0 animate-spin text-accent-soft" />
                            ) : (
                              <GitBranch size={14} className="shrink-0 text-zinc-400" />
                            )}
                            Turn into workflow
                          </button>
                          <button
                            type="button"
                            role="menuitem"
                            data-testid="thread-menu-teach"
                            className={item}
                            disabled={teachingId !== null}
                            onClick={() => void teachThread(mt.id)}
                          >
                            {teachingId === mt.id ? (
                              <Loader2 size={14} className="shrink-0 animate-spin text-accent-soft" />
                            ) : (
                              <GraduationCap size={14} className="shrink-0 text-zinc-400" />
                            )}
                            Teach this to Iron Jarvis
                          </button>
                          <button
                            type="button"
                            role="menuitem"
                            aria-expanded={threadMenuProjects}
                            className={item}
                            onClick={() => setThreadMenuProjects((v) => !v)}
                          >
                            <FolderKanban size={14} className="shrink-0 text-zinc-400" />
                            Add to project
                            <ChevronRight
                              size={13}
                              className={`ml-auto shrink-0 text-zinc-500 transition-transform ${
                                threadMenuProjects ? "rotate-90" : ""
                              }`}
                            />
                          </button>
                          <AnimatePresence initial={false}>
                            {threadMenuProjects && (
                              <m.div
                                initial={{ height: 0, opacity: 0 }}
                                animate={{ height: "auto", opacity: 1 }}
                                exit={{ height: 0, opacity: 0 }}
                                transition={{ duration: 0.14, ease: "easeOut" }}
                                className="overflow-hidden"
                              >
                                <div className="max-h-44 overflow-y-auto pl-4">
                                  {projects.length === 0 ? (
                                    <p className="px-2.5 py-2 text-[12px] text-zinc-500">
                                      No projects yet. Make one with the Project
                                      button above the chat.
                                    </p>
                                  ) : (
                                    <>
                                      {projects.map((pr) => (
                                        <button
                                          key={pr.id}
                                          type="button"
                                          role="menuitem"
                                          className={item}
                                          disabled={assigningThread}
                                          onClick={() =>
                                            void assignThreadProject(mt.id, pr.id)
                                          }
                                        >
                                          <span className="min-w-0 flex-1 truncate">
                                            {pr.name}
                                          </span>
                                          {mt.project_id === pr.id && (
                                            <Check
                                              size={13}
                                              className="shrink-0 text-accent-soft"
                                            />
                                          )}
                                        </button>
                                      ))}
                                      {mt.project_id && (
                                        <button
                                          type="button"
                                          role="menuitem"
                                          className={`${item} text-zinc-400`}
                                          disabled={assigningThread}
                                          onClick={() =>
                                            void assignThreadProject(mt.id, null)
                                          }
                                        >
                                          <X size={13} className="shrink-0" />
                                          Remove from project
                                        </button>
                                      )}
                                    </>
                                  )}
                                </div>
                              </m.div>
                            )}
                          </AnimatePresence>
                          <button
                            type="button"
                            role="menuitem"
                            className={item}
                            data-testid="thread-menu-archive"
                            onClick={() => void archiveThread(mt.id)}
                          >
                            <Archive size={14} className="shrink-0 text-zinc-400" />
                            Archive
                          </button>
                          </>
                        )}
                        <div className="my-1 h-px bg-white/[0.06]" />
                        {/* v1.322.0 (borrowed idea: assistant-ui's separate
                            archive/delete): deleting is permanent, so the
                            first press arms it and says so; the second
                            deletes. A client conversation is never one
                            misclick away from gone. */}
                        <button
                          type="button"
                          role="menuitem"
                          className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-[13px] text-tone-danger transition-colors hover:bg-tone-danger/10"
                          data-armed={deleteArmedId === mt.id ? "true" : undefined}
                          onClick={() => pressDelete(mt.id)}
                        >
                          <Trash2 size={14} className="shrink-0" />
                          {deleteArmedId === mt.id ? deleteArmedWords(mt.running === true) : "Delete chat"}
                        </button>
                      </m.div>
                    );
                  })()}
              </AnimatePresence>,
              document.body,
            )}

          {/* Conversation pane. A flex COLUMN that fills the row's height, so
              the card inside it can put a fixed header above a scrolling
              transcript above a fixed composer — "the cards can be pushed up
              making the chat seem more minimalistic". */}
          <div
            className={`flex min-w-0 flex-1 flex-col gap-3 md:min-h-0 ${
              // 36-a: the answer window's column has a height to share at
              // every width, not only from md up.
              compact ? "min-h-0" : ""
            } ${
              // v1.326.0: on a wide screen an open project drawer takes its
              // own room instead of covering the end of the conversation.
              workspaceOpen && !compact ? "xl:pr-[var(--rail-w)]" : ""
            }`}
            style={{ "--rail-w": `${railW}px` } as CSSProperties}
          >
            {/* 36-a: the answer window's slim header (its one way onward) in
                place of the top bar, whose chat list, project, Share and
                "⋯" belong to the main window. */}
            {compact && (
              <QuickAskHeader
                canContinue={threadId !== null}
                onContinue={continueInMainWindow}
                canNewQuestion={threadId !== null && canStartNewQuestion()}
                onNewQuestion={startNewQuestion}
              />
            )}
            {chatTopBar}
            {/* Both of these are CONDITIONAL and both moved in here
                (v1.215.0). Left in the page flow above the row, either one
                appearing would push a `100vh`-tall layout off the bottom of
                the window. Inside the column they simply take room from the
                card, which is what a flex column is for. */}
            {offline && (
              <OfflineHint detail="Chat needs it running to reach your agent." />
            )}
            {personaEditorOpen && (
              <Reveal>
                <div className="rounded-2xl border border-accent/20 bg-accent/[0.03] p-4">
                  <div className="mb-3 flex items-center justify-between gap-2">
                    <div className="flex min-w-0 items-center gap-2 text-[13px] font-medium text-zinc-200">
                      <Pencil size={13} className="shrink-0 text-accent-soft" />
                      <span className="truncate">
                        {isNewPersona ? "New persona" : `Editing ${personaTitle(persona)}`}
                      </span>
                      {!isNewPersona && curPersona?.builtin && (
                        <span className="shrink-0 rounded-full border border-white/10 px-2 py-0.5 text-[10px] text-zinc-400">
                          {curPersona.overridden ? "customized built-in" : "built-in"}
                        </span>
                      )}
                    </div>
                    <button
                      type="button"
                      onClick={closePersonaEditor}
                      aria-label="Close persona editor"
                      title="Close without saving"
                      className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
                    >
                      <X size={15} />
                    </button>
                  </div>
                  <div className="grid gap-3">
                    <div>
                      <label className="mb-1 block text-[10px] uppercase tracking-[0.12em] text-zinc-400">
                        Title
                      </label>
                      <input
                        value={draftTitle}
                        onChange={(e) => {
                          setDraftTitle(e.target.value);
                          setPersonaSaved(false);
                        }}
                        placeholder="e.g. Tax Accountant"
                        aria-label="Persona title"
                        className="field w-full py-1.5 text-[13px]"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-[10px] uppercase tracking-[0.12em] text-zinc-400">
                        Description <span className="text-zinc-600">(optional)</span>
                      </label>
                      <input
                        value={draftDescription}
                        onChange={(e) => {
                          setDraftDescription(e.target.value);
                          setPersonaSaved(false);
                        }}
                        placeholder="A short line shown in the picker tooltip"
                        aria-label="Persona description"
                        className="field w-full py-1.5 text-[13px]"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-[10px] uppercase tracking-[0.12em] text-zinc-400">
                        Prompt
                      </label>
                      <textarea
                        value={draftPrompt}
                        onChange={(e) => {
                          setDraftPrompt(e.target.value);
                          setPersonaSaved(false);
                        }}
                        rows={5}
                        aria-label="Persona prompt"
                        placeholder="You are a sharp tax accountant. Be concise and cite the code section."
                        className="field w-full resize-y text-[13px]"
                      />
                    </div>
                  </div>
                  {personaError && (
                    <div className="mt-3">
                      <ErrorNote>{personaError}</ErrorNote>
                    </div>
                  )}
                  <div className="mt-3 flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={savePersona}
                      disabled={personaSaving || !draftPrompt.trim()}
                      className="btn-accent py-1.5 text-[13px]"
                    >
                      {personaSaving ? (
                        <LoaderInline />
                      ) : (
                        <>
                          <Save size={14} /> Save
                        </>
                      )}
                    </button>
                    {personaSaved && (
                      <span className="inline-flex items-center gap-1 text-[12px] text-tone-success">
                        <Check size={13} /> Saved
                      </span>
                    )}
                    {showRevertDelete && (
                      <button
                        type="button"
                        onClick={deletePersona}
                        disabled={personaSaving}
                        title={
                          curPersona?.builtin
                            ? "Discard your changes to this built-in persona"
                            : "Delete this custom persona"
                        }
                        className="btn-ghost ml-auto py-1.5 text-[13px] text-tone-danger hover:bg-tone-danger/10"
                      >
                        {curPersona?.builtin ? (
                          <>
                            <RotateCcw size={14} /> Revert to default
                          </>
                        ) : (
                          <>
                            <Trash2 size={14} /> Delete
                          </>
                        )}
                      </button>
                    )}
                  </div>
                  <p className="mt-2 text-[11px] text-zinc-500">
                    Unsaved prompt edits still apply to your next message. Save to keep
                    this persona for next time.
                  </p>
                </div>
              </Reveal>
            )}
            {/* Project surfaces — the old project screen's views, inside the
                chat module. Chat stays mounted (hidden) so the thread and
                composer state survive a Tasks/Board detour untouched.
                v1.326.0: the one tablist lives in the top bar above, which
                every view shares, so coming back from Tasks needs no second
                copy here. */}
            {activeProject && (
              <div
                id={PROJECT_VIEW_SURFACE_ID}
                role="tabpanel"
                aria-label={`Project ${projectView}`}
                hidden={projectView === "chat"}
              >
                {projectView !== "chat" && (
                  <ProjectSurface
                    projectId={activeProject.id}
                    hasRoot={Boolean(activeProject.root) && activeProject.root_exists !== false}
                    view={projectView}
                  />
                )}
              </div>
            )}
            {/* A plain section, not <Card> (v1.215.0). Card wraps its
                children in an unstyled `<div>` (`ui.tsx`: `{pad ? "p-4" : ""}`),
                so a flex column declared on the Card had exactly ONE flex child
                — that wrapper — which sized to its content and left the rest of
                the column empty. Measured: the card was 828px tall and its
                content stopped at 740, with 144px of dead space under the
                composer. The transcript and the composer have to be DIRECT
                children of the flex column for `flex-1` to divide the height
                between them.
                v1.326.0 (calm chat): NO CARD. No border, fill or shadow
                (`card-surface` is gone): the conversation sits on the page
                background and the composer is the one card on the screen.
                The testid keeps its old name; tests and tools find it by it. */}
            <section
              data-testid="chat-card"
              id={PROJECT_VIEW_CHAT_ID}
              role={activeProject ? "tabpanel" : undefined}
              aria-label={activeProject ? "Project chat" : undefined}
              // Calm chat W1-3: a new chat may be taller than a short window
              // (the connect doors, the ideas), so it scrolls as a whole; a
              // conversation scrolls only its transcript, as before.
              // v1.328.0: from md only. Below md the column has no set height,
              // so the section is as tall as its content and never scrolled:
              // the class only CLIPPED, and it held the composer's "@" menu to
              // the strip under the card while the rest of the phone screen
              // sat empty. The page itself scrolls there.
              className={`relative flex h-full min-h-0 flex-col ${
                emptyHero ? "md:overflow-y-auto" : "overflow-hidden"
              } ${activeProject && projectView !== "chat" ? "hidden" : ""}`}
            >
              {/* Drop affordance (v1.104.0). A 2px accent ring on the card edge
                  was the whole signal before, which read as "this card is
                  focused" rather than "let go and I'll take that file". The
                  dashed inset border is the convention every file-drop surface
                  uses, and stating what happens on release removes the guess.
                  pointer-events-none is load-bearing: the drop itself is
                  handled by window listeners, so an overlay that swallowed
                  pointer events would break the very gesture it advertises. */}
              {dragging && (
                <div
                  aria-hidden
                  className="pointer-events-none absolute inset-0 z-30 rounded-[inherit] bg-zinc-950/90 p-2 backdrop-blur-[3px]"
                >
                  <div className="flex h-full w-full flex-col items-center justify-center gap-1.5 rounded-xl border-2 border-dashed border-accent/70 bg-accent/[0.06]">
                    <Paperclip size={20} className="text-accent-soft" />
                    <p className="text-sm font-medium text-accent-soft">
                      Drop to attach
                    </p>
                    <p className="text-xs text-zinc-400">
                      Files are added to this chat for Jarvis to read
                    </p>
                  </div>
                </div>
              )}
              {/* MESSAGING thread banner: an open daemon-owned conversation
                  says where it also lives and what a reply here does. */}
              {commMeta && (
                <CommThreadBanner
                  channel={commMeta.channel}
                  display={commMeta.display}
                />
              )}
              {/* Compaction inspect (v1.169.0): a summary is standing in for
                  this thread's older messages — say so where the messages are,
                  and let the user read it (and what was stripped from it as
                  uncorroborated) instead of taking it on faith. Renders only
                  off the server's answer, never the gauge. */}
              <CompactionChip
                info={compaction}
                onView={() => setCompactionOpen(true)}
              />
              {compactionOpen && compaction?.found && (
                <CompactionCard
                  info={compaction}
                  onClose={() => setCompactionOpen(false)}
                />
              )}
              {/* Calm chat W1-3: the room ABOVE the new-chat group. With the
                  matching spacer under the dock (grown a little more, so the
                  card sits slightly above true centre) it centres greeting,
                  project chip, card and suggestions in the screen. In a
                  conversation both spacers shrink to nothing; flex-grow
                  eases, so the card glides to the bottom (not under
                  prefers-reduced-motion). Always mounted: the dock must keep
                  its place among its siblings so the composer never remounts. */}
              <div
                aria-hidden
                data-testid="chat-hero-spacer-top"
                className="min-h-0 shrink-0 basis-0 transition-[flex-grow] duration-300 ease-out motion-reduce:transition-none"
                style={{ flexGrow: emptyHero ? 1 : 0 }}
              />
              {/* Message thread — THE ONLY SCROLLING PART of the card.
                  `min-h-0 flex-1` replaces `max-h-[60vh] min-h-[24rem]`: the
                  transcript now takes exactly the room the header and composer
                  leave it, instead of a guessed fraction of the viewport that
                  left dead space under short conversations and a second
                  scrollbar under long ones. The `max-h` is the narrow-width
                  floor, where the column has no height to divide up. */}
              <div
                ref={scrollRef}
                data-testid="chat-scroll"
                onScroll={onThreadScroll}
                // Redesign S11 (AUDIT §8): the conversation reads in a 760 px
                // column, centred — each row is held to it, no new wrapper.
                // v1.326.0 (calm chat W1-2): no divider above the composer;
                // the last 28px of the transcript FADE into it (a mask, so it
                // fades into whatever the theme's page is), and the bottom
                // padding keeps the newest line clear of the fade.
                // Calm chat W1-3: on a new chat it holds only the greeting and
                // takes its own height (`flex-none`), so the group can centre;
                // there is nothing to fade there, so no mask and no fade room
                // (the greeting would be faded, and sit far above the card).
                // 36-a: in Quick Ask's answer window the column has a set
                // height at every width, so the phone-width 60vh cap is lifted.
                className={`flex flex-col gap-4 overflow-y-auto [&>*]:mx-auto [&>*]:w-full [&>*]:max-w-[760px] ${
                  compact ? "!max-h-none" : ""
                } ${
                  emptyHero
                    ? "flex-none px-4 pb-4 pt-4 sm:px-5"
                    : "max-h-[60vh] min-h-0 flex-1 p-4 pb-8 sm:p-5 sm:pb-8 md:max-h-none [-webkit-mask-image:linear-gradient(to_bottom,black_calc(100%-28px),transparent)] [mask-image:linear-gradient(to_bottom,black_calc(100%-28px),transparent)]"
                }`}
              >
                {emptyHero ? (
                  // Redesign S11 (AUDIT §8, wireframe home.md): a calm greeting
                  // in the display step. Calm chat W1-3: one line; the
                  // project chip, the card, the doors and the suggestions sit
                  // in the dock below, so the composer is the same element
                  // before and after the first message.
                  <div data-testid="chat-greeting" className="flex flex-col items-center pt-2 text-center">
                    <p className="text-display font-medium tracking-tight text-zinc-100">
                      What can I help with?
                    </p>
                  </div>
                ) : (
                  <>
                    {/* v1.250.0 (S-05): one memoized row per message. The
                        branches moved into MessageRow unchanged; what the page
                        keeps is the per-row FACTS (is it last, what came
                        before it, may it be regenerated) and one stable
                        handlers object, so typing or streaming no longer
                        re-renders every bubble in the thread. */}
                    <QuoteSelection onQuote={quoteIntoBox} className="contents">
                    {/* 48-a: the chat's EARLIER messages, above the live
                        rows: "Earlier messages" at the top, read a page at a
                        time once the reader scrolls up to it, through the
                        same row, read-only. Their own state (`older`), never
                        `messages`; keyed `older-<position>`, so the live
                        rows' keys never move. */}
                    <OlderMessages
                      state={older}
                      firstLiveAt={messages[0]?.at}
                      rootRef={scrollRef}
                      onReach={olderReach}
                      onInView={olderInView}
                      onLoad={olderPress}
                      onRetryGap={olderRetryGap}
                      renderRow={renderOlderRow}
                      onLater={olderLater}
                      mark={landed && landed.threadId === older.threadId ? landed.at : null}
                    />
                    {messages.map((m, i) => {
                      // No regenerate on MESSAGING threads: the daemon owns the
                      // transcript, so a browser-side re-run could never be
                      // saved (and would silently diverge from the phone).
                      const canRegen =
                        !commMeta &&
                        i === messages.length - 1 &&
                        i > 0 &&
                        messages[i - 1].role === "user" &&
                        // v1.378.0 review: a DECLINED reply is not regenerated
                        // (the same conversation is declined again).
                        !m.refused &&
                        // Idea 39 (39-a): a report is not Jarvis's reply.
                        !m.reportFrom &&
                        // Idea 39 (39-b): nor is a live card.
                        !m.liveRun &&
                        !busy;
                      return (
                        // Calm chat W1-4: each message holds itself to the
                        // reading column. The scroller's `[&>*]` rule cannot
                        // reach it — it sits inside QuoteSelection, which has
                        // no box (`contents`) — so without this the replies
                        // and your bubble spread across the whole window. A
                        // hidden Continue turn renders nothing, so it keeps
                        // no box (an empty one would add a gap). v1.349.0: so
                        // does a hand-off whose saved line stepped aside for
                        // the live helper-agent row (HandOffLine leaves only
                        // its hidden `data-handoff-hidden` marker).
                        <div
                          key={i}
                          data-msg-index={i}
                          data-landed={
                            landed && landed.threadId === older.threadId && older.total + i === landed.at
                              ? "true"
                              : undefined
                          }
                          className={
                            m.continuation
                              ? "contents"
                              : `mx-auto w-full max-w-[760px] has-[[data-handoff-hidden]]:hidden ${
                                  landed && landed.threadId === older.threadId && older.total + i === landed.at
                                    ? "rounded-xl bg-accent/[0.06] ring-1 ring-accent/50"
                                    : ""
                                }`
                          }
                        >
                        {m.reportFrom && m.role === "assistant" ? (
                          <ReportLine from={m.reportFrom} count={m.reportCount} chatId={threadId ?? undefined} />
                        ) : null}
                        <MessageRow
                          m={m}
                          i={i}
                          isLast={i === messages.length - 1}
                          prevUser={
                            i > 0 && messages[i - 1].role === "user"
                              ? messages[i - 1].content
                              : ""
                          }
                          prevUserAt={
                            i > 0 && messages[i - 1].role === "user"
                              ? messages[i - 1].at
                              : undefined
                          }
                          canRegen={canRegen}
                          busy={busy}
                          threadId={threadId}
                          projectId={projectId}
                          crystallizingId={crystallizingId}
                          reading={tts.readingKey === `reply-${i}`}
                          regen={canRegen ? regenOptions : undefined}
                          answeredName={answeredModelName(m.route)}
                          panelAsked={m.panelWho ? panelFacts.asked[i] : undefined}
                          panelWaits={m.panelWho ? panelFacts.waiting[i] : false}
                          underRow={runPairs.underRow[i] === true}
                          startedHere={!!m.turnId && startedTurns.has(m.turnId)}
                          resultBelow={liveResultBelow(m.liveRun, reportKeys)}
                          rowActivity={m.escalated ? runPairs.activityFor[i] : undefined}
                          connectedNow={connectedNow?.index === i ? connectedNow : null}
                          modelChoice={choice}
                          memoryPop={
                            memoryPopTurn !== null &&
                            i === messages.length - 1 &&
                            m.turnId === memoryPopTurn
                          }
                          h={rowHandlers}
                        />
                        </div>
                      );
                    })}
                    </QuoteSelection>
                    {/* v1.406.0 part 4: THE NEXT-STEP BOX under the newest
                        settled reply — where things stand and one press for
                        the obvious next move (lib/nextStep, read off the
                        reply's own record; nothing saved). In a chat: the
                        reply's closing offer ("Yes, do it"; an offer that is
                        the user's call only fills the box), and Continue
                        once the app it offered to connect was connected
                        elsewhere. A failed turn's own line (Retry) is the
                        next step there, never drawn twice. v1.323.0's
                        FOLLOW-UP QUESTIONS render inside it: a press puts
                        the question in the box, never sends it. Hidden while
                        the user types (ChatNextStepBox subscribes; the page
                        never does) and while a turn runs. */}
                    {(() => {
                      const lastIndex = messages.length - 1;
                      const last = messages[lastIndex];
                      if (busy || failedTurn || !last || last.role !== "assistant" || last.continuation) return null;
                      const connected = connectedNow?.index === lastIndex ? connectedNow : null;
                      const plain =
                        !last.runResult &&
                        !last.awaitingSession &&
                        !last.panelWho &&
                        !last.fromSession &&
                        !last.panelError &&
                        !commMetaRef.current;
                      const step = !connected && plain ? chatNextStep(chatReplyFacts(last)) : null;
                      const chips =
                        followups && followups.forLen === messages.length ? (
                          <FollowupChips
                            suggestions={followups.items}
                            onPick={(q) => {
                              inputFromVoiceRef.current = false;
                              composer.setText(q);
                              setFollowups(null);
                              inputRef.current?.focus();
                            }}
                          />
                        ) : null;
                      if (!step && !connected && !chips) return null;
                      return (
                        <ChatNextStepBox
                          store={composer}
                          step={step}
                          className="mx-auto w-full max-w-[760px]"
                          onAction={(a) => {
                            if (!a.text) return;
                            if (a.how === "send") {
                              // Exactly the same as typing it and pressing
                              // Send: the page's own send (its guards, its
                              // cards and the lane's rules all apply).
                              // Review: a send pressed mid-upload is queued
                              // and fires with the BOX's words (v1.275.0),
                              // so the words go in the box first — else the
                              // file went out alone.
                              if (uploadingRef.current) composer.setText(a.text);
                              send(a.text);
                            } else {
                              inputFromVoiceRef.current = false;
                              composer.setText(a.text);
                              inputRef.current?.focus();
                            }
                          }}
                        >
                          {connected ? (
                            <ConnectedElsewhere
                              connected={connected}
                              onContinue={() => rowHandlers.continueElsewhere(lastIndex)}
                            />
                          ) : null}
                          {chips}
                        </ChatNextStepBox>
                      );
                    })()}
                    {/* CHAT MODE: the live streaming bubble. Streamed markdown +
                        a blinking caret once the first token lands (a Thinking
                        shimmer until then), with any live tool calls below. */}
                    {chatBusy && (
                      <div aria-live="polite" aria-busy="true">
                        {/* v1.250.0 (S-03): the live bubble is its own
                            component so a streamed token re-renders IT, not
                            this page. Same bubble, same order, same clock. */}
                        {/* v1.345.0: an @-round names who is working, with a
                            clock since the send — no stream runs for a round. */}
                        {panelLive ? (
                          <PanelWorking names={panelLive.names} since={panelLive.since} />
                        ) : (
                          <LiveReply stream={stream} onGrow={scrollLiveIntoView} />
                        )}
                        {/* v1.278.0: the steer notes sent to this turn. Honest
                            wording — a note lands at the next step, never
                            inside a sentence already being written. */}
                        {pendingSteers.length > 0 && (
                          <div data-testid="steer-notes" className="mt-1 space-y-0.5">
                            {pendingSteers.map((note, k) => (
                              <p key={k} className="text-[12px] text-zinc-500">
                                <span className="text-accent-soft">Steer sent:</span> {note}
                                <span className="text-zinc-600">
                                  {/[.!?]$/.test(note.trim()) ? " " : ". "}
                                  Jarvis reads it at its next step.
                                </span>
                              </p>
                            ))}
                          </div>
                        )}
                      </div>
                    )}
                    {/* AGENT MODE: the live working bubble. Narrates the current
                        step, streams the agent's tokens + tool calls as they
                        arrive, and keeps the step feed underneath. */}
                    {awaiting && awaitingId !== null && (
                      <Bubble role="assistant">
                        <div className="flex flex-col gap-1.5" aria-live="polite" aria-busy="true">
                          {/* v1.349.0 (lane B2): ONE helper-agent row
                              (components/chat/AgentRunRow): "The researcher is
                              working · Step 2 of 4: … · 1:24" with a chevron,
                              standing in for the saved "Handing this to" line
                              while the run lasts. Open (as it starts), it
                              holds the step rows that sat here before (calm
                              chat W1-5: the last few finished steps, the tool
                              calls, then the step it is on now). The run's
                              OWN phase comes straight from the daemon
                              (v1.149.0), so a planning run says so. The row
                              reads the run's tools and phase only; its words
                              stay in AgentLiveText below (S-02). */}
                          <AgentRunLive
                            session={awaitingId}
                            handOff={handOffFor(messages, awaitingId)}
                            since={runSince && runSince.id === awaitingId ? runSince.at : null}
                            progress={progress}
                            tools={runStream.tools}
                            phaseTitle={runStream.phase ? phaseLabel(runStream.phase.phase) : null}
                            phaseDetail={runStream.phase?.detail || null}
                            plan={livePlan}
                          />
                          <AgentLiveText stream={runStream} onGrow={scrollLiveIntoView} />
                          {/* MID-RUN APPROVAL (v1.189.0): the run's asks are
                              answered in the dock, in the composer's place
                              (calm chat W1-6, `dockAsks` below). */}
                        </div>
                      </Bubble>
                    )}
                  </>
                )}
                {/* The "Jump to latest" pill is NOT here: it lives in the dock
                    below, out of this scroller's flow (see there).
                    The sentinel's scroll margin EQUALS the scroller's bottom
                    padding (pb-8), so scrolling it into view lands at the true
                    bottom: the newest line stays clear of the fade, and every
                    bottom scroll (scrollToLatest) agrees on one target. */}
                <div ref={bottomRef} data-testid="chat-bottom" className="scroll-mb-8" />
              </div>

              {/* v1.326.0 (calm chat W1-2): THE DOCK. Everything under the transcript
                  lives here: the notices tray, the ONE composer card (every control
                  inside it) and a quiet line of text under it. The column is the
                  transcript's reading column plus 16px a side, so the text typed in the
                  card lines up with the replies above it. The transcript fades into
                  this area (a mask on the scroller) instead of a divider line. */}
              <div data-testid="chat-dock" className="relative shrink-0 px-3 pb-2 pt-1 sm:px-5 sm:pb-3">
                {/* "Jump to latest" floats just above the dock, over the
                    transcript's faded foot. It must stay OUT of the scroller's
                    flow: in there its own height (plus the gap) was added to
                    the very distance onThreadScroll compares with 80, so once a
                    scroll during a chat's opening showed it, it kept itself on
                    for good over a chat resting at its bottom; and the
                    scroller's `[&>*]:w-full` stretched it to the column.
                    v1.315.0: never over the empty state (the same condition as
                    that branch) — a pill pointing at messages that do not exist
                    covered the "I have an API key" door on a phone. A first
                    reply still streaming is not the empty state.
                    v1.329.0 (calm chat W5 G1): it also steps aside while any
                    composer menu is open, which opens upward into this same
                    space (on a phone it covered the "@" menu's Chats rows).
                    The typed "@" and "/" menus are read from the composer
                    store inside JumpToLatest, never here. */}
                <JumpToLatest
                  store={composer}
                  busy={busy}
                  show={showJump && !(messages.length === 0 && !busy)}
                  menuOpen={anyComposerMenuOpen({
                    plus: toolsOpen,
                    tools: toolMenuOpen,
                    model: modelMenuOpen,
                    project: projMenuOpen,
                    permission: permissionMenuOpen,
                    promptForm: promptForm !== null,
                  })}
                  onJump={jumpToLatest}
                />
                <div className="mx-auto w-full max-w-[792px]">
                  {/* Calm chat W1-3: on a new chat the project chip sits just above
                      the card (in a conversation it is in the card's toolbar). */}
                  {emptyHero && (
                    <div
                      data-testid="chat-hero-project"
                      className="mb-1.5 flex min-w-0 flex-wrap items-start gap-x-1 gap-y-0.5 px-2"
                    >
                      {projectSwitch("above")}
                      {/* v1.443.0: Build › Code's folder chip, beside the project:
                          a chat can work in a folder without being a project. */}
                      <FolderChip
                        folder={workspaceDir}
                        onPick={pickChatFolder}
                        onClear={folderClearable ? clearChatFolder : undefined}
                        problem={shownFolderProblem}
                        picker={chatFolderPicker}
                        testId="chat-hero-folder"
                        noFolderTitle={CHAT_NO_FOLDER_TITLE}
                        clearTitle={CLEAR_CHAT_FOLDER_TITLE}
                        chooseTitle={folderChipTitle}
                      />
                    </div>
                  )}
                  {/* Next leaps 04-a (build-out plan R2.1): PICK UP WHERE YOU LEFT
                      OFF. Only on a NEW chat (no thread yet: an opened chat never
                      reads it) with a folder and no project (inside a project the
                      folder's earlier work is the project's own recent activity,
                      which tells no recap, so Continue would not be told what the
                      card shows). Continue sends ONE fixed sentence through the
                      page's own send; the card's lines reach the model through
                      the work block, as a record. It steps aside while the box
                      holds words or files, a file still going up included (a
                      send pressed mid-upload is queued and later sends the
                      box's own words, so Continue there would be lost).
                      `projectId`, not `activeProject`:
                      the id is what the turn is sent, even before the
                      projects list has loaded. `openingChat`: a chat being
                      opened (the restore at start, a ?thread= link, a row)
                      has no id and no messages until its read answers, and
                      is not a new chat. The chat Continue starts is named
                      after the work it continues (`continuedTitle`; an open
                      item's own Continue, after the piece that item came
                      from: `continuedItemTitle`). */}
                  {emptyHero && !threadId && !openingChat && workspaceDir && !projectId ? (
                    <div data-testid="chat-hero-pick-up" className="mb-1.5 px-2 empty:hidden">
                      <ChatPickUpCard
                        store={composer}
                        hasFiles={attachments.length > 0 || uploading}
                        folder={workspaceDir}
                        local={localOnly}
                        disabled={busy}
                        onContinue={(card) => send(CONTINUE_SENTENCE, { title: continuedTitle(card) })}
                        onContinueItem={(card, item) =>
                          send(PICK_ITEM_SENTENCE, { title: continuedItemTitle(card, item), pickUpItem: item.id })
                        }
                        onCompare={(card, earlier) =>
                          send(COMPARE_SENTENCE, { title: continuedTitle(card), compareWith: earlier.id })
                        }
                        continueOnRead={continueAskedFor}
                        settling={!settingsSettled || !projectsSettled}
                      />
                    </div>
                  ) : null}
                  {/* THE NOTICES TRAY: what is about the next message (a failed save,
                      an error and its Retry, the preflight warning, the compaction
                      offer, queued messages, the edit Undo, a held key, who the chat
                      is talking to) sits ABOVE the card and attached to it: narrower,
                      tucked under its top edge. Empty, it takes no room at all. */}
                  {/* v1.449.0 (Wave B, item 16): THE ANNOUNCER. Mounted with the
                      page and empty until a turn ends (the bell's v1.352.0 rule:
                      a region that mounts with its words is often never read);
                      then "Reply ready." / the failure line's words / "Stopped."
                      exactly once, cleared when the next turn starts. Outside
                      the tray on purpose: the tray hides itself when EMPTY, and
                      this element is never empty of its node. */}
                  <p role="status" data-testid="chat-reply-live" className="sr-only">
                    {replyLive}
                  </p>
                  {/* AN review (v1.449.0): the small-action notice's announcer —
                      always mounted and empty, filled with the notice's words
                      when one is set, so a screen reader hears "Couldn't attach
                      b.pdf: …" (the visible line below mounts WITH its words,
                      which is often not read at all). Cleared with the notice. */}
                  <p role="status" data-testid="chat-notice-live" className="sr-only">
                    {noticeLive}
                  </p>
                  <div
                    data-testid="composer-notices"
                    className="relative mx-4 -mb-4 flex flex-col rounded-t-2xl bg-ink-875 px-1 pb-4 pt-0.5 shadow-[0_0_0_0.5px_rgb(var(--white)/0.08)] empty:hidden sm:mx-7 [&>*+*]:border-t [&>*+*]:border-white/[0.06]"
                  >
                    {/* AUTOSAVE FAILED (v1.226.0): persistent + dismissible. What
                        is on screen is NOT on disk until Retry succeeds; a silent
                        catch was the bug. Offline (status 0) never lands here —
                        the OfflineHint above already says it. */}
                    {saveFailure && (
                      <div
                        role="status"
                        className="flex flex-wrap items-center gap-2 px-3 py-2 text-[12px]"
                      >
                        <span className="min-w-0 flex-1 text-tone-warn">
                          Couldn&apos;t save this conversation: {saveFailure.detail}
                        </span>
                        <button
                          type="button"
                          disabled={saveFailure.retrying}
                          onClick={() => {
                            // The chip stays until the retry LANDS (CL2): clearing
                            // it here claimed a save that had not happened yet.
                            setSaveFailure({ ...saveFailure, retrying: true });
                            saveFailure.retry();
                          }}
                          title="Save this conversation again"
                          className="btn-ghost shrink-0 py-1 text-[12px]"
                        >
                          <RefreshCw size={12} />{" "}
                          {saveFailure.retrying ? "Retrying…" : "Retry"}
                        </button>
                        <button
                          type="button"
                          aria-label="Dismiss save warning"
                          onClick={() => setSaveFailure(null)}
                          className="btn-ghost shrink-0 py-1 text-[12px]"
                        >
                          <X size={12} />
                        </button>
                      </div>
                    )}
                    {/* v1.312.0 (W4-2): "Allow for this conversation" at the
                        6-tool cap. The grant is kept and sent every turn, but the
                        tool could not also be armed — say so, and say how to keep
                        it on hand, instead of the old silent no-op. At the cap the
                        + picker's rows are disabled, so the way forward names the
                        real path (free a slot first), and "won't ask again" is
                        scoped to when the tool is in use: a grant never arms. */}
                    {grantCapNote && (
                      <div
                        data-testid="grant-cap-note"
                        className="flex items-center gap-2 px-3 py-2 text-[12px] text-zinc-400"
                      >
                        <span className="min-w-0 flex-1">
                          Allowed for this chat. {grantCapNote} won&apos;t ask
                          again here when it&apos;s in use. All {MAX_TOOLS} tool slots
                          are in use, so remove one, then add it from + to keep it
                          available.
                        </span>
                        <button
                          type="button"
                          aria-label="Dismiss"
                          onClick={() => setGrantCapNote(null)}
                          className="btn-ghost shrink-0 py-1 text-[12px]"
                        >
                          <X size={12} />
                        </button>
                      </div>
                    )}
                    {/* Next leaps 20-b: "Allow for this chat" on the card that
                        asked to use an extension, with every switch of the
                        chat already on. The switches this page sends are what
                        the daemon reads, so the yes holds for this reply only
                        and the next request asks again: say so, and the way to
                        keep it on. */}
                    {extensionCapNote && (
                      <div
                        data-testid="extension-cap-note"
                        className="flex items-center gap-2 px-3 py-2 text-[12px] text-zinc-400"
                      >
                        <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">
                          Allowed for this reply only. {extensionCapNote} could not be
                          turned on for this chat: all {MAX_CONNECTORS} of its
                          connections are on. Turn one off in the Tools menu ›
                          Connections, then turn {extensionCapNote} on there.
                        </span>
                        <button
                          type="button"
                          aria-label="Dismiss"
                          onClick={() => setExtensionCapNote(null)}
                          className="btn-ghost shrink-0 py-1 text-[12px]"
                        >
                          <X size={12} />
                        </button>
                      </div>
                    )}
                    {/* v1.449.0 (Wave B, item 16): A SMALL ACTION'S FAILURE — a
                        file that would not upload, a chat that would not commit
                        to memory, a saved workflow that would not start, a
                        queue or steer refusal. One calm line in the warn tone,
                        a status (not an alert), an × that clears it: it never
                        shares the turn's error line below, so a failed upload
                        never reads as a failed reply (and never offers the
                        reply's Retry). AN review: no live role here — this line
                        mounts WITH its words, so the always-mounted
                        `chat-notice-live` region above speaks for it; a second
                        live region would say it twice to the readers that do
                        read a freshly mounted one. */}
                    {notice && (
                      <div
                        data-testid="chat-notice"
                        className="flex items-center gap-2 px-3 py-2 text-[12px]"
                      >
                        <span className="min-w-0 flex-1 break-words text-tone-warn">{notice}</span>
                        <button
                          type="button"
                          aria-label="Dismiss"
                          data-testid="chat-notice-dismiss"
                          onClick={() => setNotice(null)}
                          className="btn-ghost shrink-0 py-1 text-[12px]"
                        >
                          <X size={12} />
                        </button>
                      </div>
                    )}
                    {(error || steerBack || (failedTurn && !busy)) && (
                      <div className="flex flex-wrap items-center gap-2 px-3 py-2">
                        {steerBack && (
                          <div
                            data-testid="steer-unread"
                            className="min-w-0 flex-1 text-[12px] text-zinc-400"
                          >
                            {steerBack === "failed"
                              ? "Jarvis stopped before reading this. Press Enter to send it."
                              : "Jarvis finished before reading this. Press Enter to send it."}
                          </div>
                        )}
                        {/* v1.329.0 (calm chat J1): the turn's error is ONE calm
                            line in the danger tone, like every other notice in this
                            tray (no bordered box, no second card). Still an alert,
                            and the Retry / model actions beside it are unchanged. */}
                        {error && (
                          <p
                            role="alert"
                            data-testid="chat-turn-error"
                            title={
                              errorTechRef.current.text === error && errorTechRef.current.technical
                                ? errorTechRef.current.technical
                                : undefined
                            }
                            className="min-w-0 flex-1 break-words text-[13px] leading-5 text-tone-danger"
                          >
                            {/* v1.355.0 (G29): with a press beside it, the
                                line is the headline alone — the press does
                                what the fix sentence sent the user to do.
                                v1.378.0: a safety refusal keeps the WHOLE
                                sentence — its fix says why every new message
                                here is declined too, and the edit way back. */}
                            {turnFix && turnFix.kind !== "refusal" && errFacts?.title ? errFacts.title : error}
                            {/* v1.510.0 (second review, L4): a turn that
                                failed after its steps ran says what it made
                                or changed and that it is kept — the daemon's
                                sentence, read from the journal. */}
                            {errFacts?.kept && (
                              <span data-testid="chat-turn-kept" className="text-zinc-300">
                                {" "}
                                {errFacts.kept}
                              </span>
                            )}
                          </p>
                        )}
                        {compactNote && (
                          <div className="min-w-0 flex-1 text-[12px] text-zinc-400">
                            {compactNote}
                          </div>
                        )}
                        {/* A reopened thread ending on a question (CL5): no error
                            text belongs to it, so say what happened. */}
                        {!error && failedTurn && !busy && (
                          <div className="min-w-0 flex-1 text-[12px] text-tone-warn">
                            This didn&apos;t get a reply.
                          </div>
                        )}
                        {/* v1.312.0: while the provider this turn ran on is cooling
                            down, a press could only be refused with the same words —
                            so Retry says when it will work and counts down. When that
                            provider (the pick, else the default) is known down or
                            cooling, the button also offers "Choose another model…",
                            which opens the model menu and nothing else: the page
                            names no model and switches nothing (v1.162.0). */}
                        {/* v1.332.0: A "LOCAL ONLY" REFUSAL. The daemon's sentence
                            is the error line above; the two quiet actions are the
                            ways forward: send this one message to the model it
                            named (the press is the OK), or pick a local model.
                            Retry would only be refused again, so it waits. */}
                        {failedTurn && !busy && localRefusal && (
                          <>
                            {/* v1.428.0: never offered in a chat held Local only. */}
                            {localOnlyHeld.length === 0 && (
                            <button
                              type="button"
                              data-testid="local-refusal-send-once"
                              onClick={sendRefusedOnce}
                              title="Send only this message there. The chat stays local only."
                              className={CALM_GHOST_BTN}
                            >
                              Send to {cloudModelName(localRefusal.provider, localRefusal.model, models)} once
                            </button>
                            )}
                            <button
                              type="button"
                              data-testid="local-refusal-choose-local"
                              onClick={() => {
                                setModelMenuOpen(true);
                              }}
                              className={CALM_GHOST_BTN}
                            >
                              Choose a local model
                            </button>
                          </>
                        )}
                        {/* v1.355.0 (G29): THE PRESS THAT FIXES IT, before
                            Retry. A signed-out Claude Code / Codex: the same
                            Sign in the Accounts row has (lib/cliSignIn — a
                            Build pane on this PC's own login; the click is the
                            consent). A refused key: a link to where keys
                            live. Retry stays beside it, unchanged. */}
                        {failedTurn && !busy && turnFix?.kind === "sign_in" &&
                          !(signInHere && cliSignIns[turnFix.cli.cli]?.paneId !== undefined) && (
                          <button
                            type="button"
                            data-testid="chat-turn-sign-in"
                            onClick={() => {
                              setSignInFor(errFacts);
                              void startCliSignIn(turnFix.cli);
                            }}
                            disabled={signInHere && !!cliSignIns[turnFix.cli.cli]?.busy}
                            className={CALM_GHOST_BTN}
                          >
                            {signInHere && cliSignIns[turnFix.cli.cli]?.busy ? (
                              <Loader2 size={13} className="animate-spin motion-reduce:animate-none" aria-hidden />
                            ) : (
                              <LogIn size={13} aria-hidden />
                            )}
                            {signInLabel(turnFix.cli)}
                          </button>
                        )}
                        {failedTurn && !busy && turnFix?.kind === "key" && (
                          <Link
                            href={KEY_LINK_HREF}
                            data-testid="chat-turn-key-link"
                            className={CALM_GHOST_BTN}
                          >
                            {KEY_LINK_WORDS}
                          </Link>
                        )}
                        {/* v1.378.0: A SAFETY REFUSAL. The provider's check
                            judges the whole conversation, so Retry (and
                            "Retry with the default model", which would send
                            it elsewhere to get past the check) can never be
                            the answer: the press starts a new chat with the
                            message moved into its box. Editing an earlier
                            message (the sentence says so) is the other way. */}
                        {failedTurn && !busy && turnFix?.kind === "refusal" && (
                          <button
                            type="button"
                            data-testid="chat-turn-new-chat"
                            onClick={() => {
                              const words = composer.get().text;
                              const left = saveTargetRef.current.id;
                              newChat();
                              if (words.trim()) {
                                composer.setText(words);
                                // Moved, not copied: the declined chat keeps
                                // no draft of it.
                                if (left) {
                                  cancelDraftTimer();
                                  clearDraft(left);
                                }
                              }
                            }}
                            className={CALM_GHOST_BTN}
                          >
                            <Plus size={13} aria-hidden />
                            {NEW_CHAT_WORDS}
                          </button>
                        )}
                        {failedTurn && !busy && !localRefusal && turnFix?.kind !== "refusal" && (
                          <RetryTurnButton
                            cooldownS={trouble.cooldownS}
                            onRetry={() => retryTurn()}
                            provider={trouble.provider}
                            down={trouble.down}
                            onChooseModel={() => {
                              setModelMenuOpen(true);
                            }}
                          />
                        )}
                        {/* v1.275.0: the page already knows the explicit pick's
                            provider is down and the default is up — one press,
                            instead of the model menu after a typed request. Only
                            that case: a different provider is the user's choice,
                            never a fallback the page makes (the v1.162.0 rule). */}
                        {failedTurn &&
                          !busy &&
                          turnFix?.kind !== "refusal" &&
                          canRetryWithDefault(choice, health) &&
                          // v1.332.0: never offered when the default would
                          // leave this PC from a "local only" chat.
                          !(localOnly && cloudAskFor(health.defaultProvider, defaultModelName, models)) && (
                          <button
                            type="button"
                            onClick={() => {
                              setChoice("");
                              retryTurn(undefined, { onDefault: true });
                            }}
                            title={`${splitChoice(choice).provider} is not reachable; ${health.defaultProvider} is. Re-send with the default model.`}
                            className={CALM_GHOST_BTN}
                          >
                            Retry with the default model
                          </button>
                        )}
                        {/* v1.355.0 (G29): the server's own words, FOLDED —
                            a quiet toggle, never a box. Same text as the
                            line's hover (masked by the daemon). */}
                        {errFacts?.technical && (
                          <button
                            type="button"
                            data-testid="chat-turn-error-details-toggle"
                            aria-expanded={errorDetailsOpen}
                            aria-controls={errorDetailsOpen ? "chat-turn-error-details" : undefined}
                            onClick={() => setErrorDetailsFor(errorDetailsOpen ? null : error)}
                            className="inline-flex shrink-0 items-center gap-1 rounded-md px-1.5 py-1 text-[12px] text-zinc-500 transition-colors hover:text-zinc-300 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
                          >
                            <ChevronRight
                              size={12}
                              aria-hidden
                              className={`transition-transform motion-reduce:transition-none ${errorDetailsOpen ? "rotate-90" : ""}`}
                            />
                            {DETAILS_WORDS}
                          </button>
                        )}
                        {errFacts?.technical && errorDetailsOpen && (
                          <pre
                            id="chat-turn-error-details"
                            data-testid="chat-turn-error-details"
                            className="max-h-48 basis-full overflow-y-auto whitespace-pre-wrap break-all font-mono text-[11px] leading-4 text-zinc-500"
                          >
                            {errFacts.technical}
                          </pre>
                        )}
                        {/* v1.355.0 (G29): after the Sign in press, what to do
                            in the pane it opened (per CLI), and the way to it. */}
                        {failedTurn && !busy && turnFix?.kind === "sign_in" && signInHere &&
                          cliSignIns[turnFix.cli.cli]?.paneId !== undefined && (
                          <div data-testid="chat-turn-sign-in-hint" className="basis-full text-[12px] leading-5 text-zinc-400">
                            A terminal opened in Build with {turnFix.cli.name} running.{" "}
                            {codeParts(turnFix.cli.paneHint).map((part, k) =>
                              part.code ? (
                                <code key={k} className="font-mono text-zinc-300">
                                  {part.text}
                                </code>
                              ) : (
                                part.text
                              ),
                            )}{" "}
                            Then press Retry.{" "}
                            {phoneDoor ? (
                              <span className="text-zinc-400">Open this on your PC.</span>
                            ) : (
                              <Link
                                href={paneHref(cliSignIns[turnFix.cli.cli]?.paneId)}
                                className="text-accent-soft underline decoration-accent/40 underline-offset-2 transition-colors hover:text-accent"
                              >
                                Open the Build terminal
                              </Link>
                            )}
                          </div>
                        )}
                        {failedTurn && !busy && turnFix?.kind === "sign_in" && signInHere &&
                          cliSignIns[turnFix.cli.cli]?.error && (
                          <div role="alert" className="basis-full text-[12px] leading-5 text-tone-danger">
                            {cliSignIns[turnFix.cli.cli]?.error}
                          </div>
                        )}
                        {errFacts?.draftBack && (
                          <div data-testid="chat-turn-draft-back" className="basis-full text-[12px] text-zinc-500">
                            {DRAFT_BACK_WORDS}
                          </div>
                        )}
                      </div>
                    )}
                    {/* A FOLDER BECOMES ONE SUMMARY SHEET (v1.251.0, C-04). Sits with
                        the other pre-send notes above the composer, because it is
                        about the folder this conversation is already pointed at. The
                        card states the document count and the spend BEFORE the click:
                        one press runs the batch, so the number has to be honest. */}
                    {batchPreview && batchDismissed !== batchPreview.folder && !askInDock && (
                      <BatchSuggestCard
                        preview={batchPreview}
                        events={events}
                        // Whatever the user has typed is what the sheet should cover
                        // — read AT THE PRESS, not at render (v1.255.0). This arrived
                        // from a branch cut before v1.250.0 (S-05) moved the composer
                        // into its own store, and `input` no longer exists here: the
                        // page deliberately does not re-render per keystroke, which is
                        // exactly why a render-time read would hand the card stale
                        // text. `get()` is the store's own non-reactive read — the
                        // same one this page already uses on send.
                        getInstructions={() => composer.get().text}
                        // The sheet lands in this conversation's own folder when it
                        // has one (v1.244.0), else beside the documents themselves.
                        workspaceDir={workfolder ?? workspaceDir}
                        // v1.332.0: a local-only chat's batch stays on this network.
                        localOnly={localOnly}
                        getThreadId={() => saveTargetRef.current.id ?? ""}
                        onDone={(made) => {
                          // The Files rail is how a made file is ever found again.
                          if (made.length) {
                            rememberThreadDocs(made);
                            showProjectPanel("app");
                          }
                        }}
                        onDismiss={() => setBatchDismissed(batchPreview.folder)}
                      />
                    )}
                    {/* THE ONE CONDITIONAL LINE (redesign S8, AUDIT R2): restart-cut
                        jobs, failing background work, or running / waiting work —
                        the most urgent only, Open → Everything › Status. */}
                    <HomeLine />
                    {/* PREFLIGHT (v1.165.0): the active model is known-unreachable
                        BEFORE the user types a paragraph into it. The app always had
                        this fact (/health) and used to reveal it only after the turn
                        failed. Watches the EXPLICIT pick when there is one, else the
                        DEFAULT provider — the default is exactly where the mock
                        incident happened. "auto" resolves per-turn, so it is never
                        warned about (absent from the map → undefined → silent). */}
                    {/* Calm chat W1-3: on a new chat the note sits under the card
                        instead (the same element, `preflightNote`). */}
                    {!emptyHero && preflightNote}
                    {/* The compaction offer (v1.153.0). Sits directly above the
                        composer because it is about the message the user is about to
                        send. Suppressed once dismissed until the conversation grows
                        another ~8 points — the daemon keeps reporting `suggest`
                        every turn, and re-asking on each one would train the user to
                        ignore it well before the automatic threshold arrives. */}
                    {(compactDismissedAt === null ||
                      (contextUsage?.percent ?? 0) >= compactDismissedAt + 8) && (
                      <CompactionOffer
                        usage={contextUsage}
                        busy={compactBusy}
                        onCompact={compactNow}
                        onDismiss={() => setCompactDismissedAt(contextUsage?.percent ?? 0)}
                      />
                    )}
                    {/* v1.325.0: messages waiting for the running reply (Ctrl+Enter).
                        Sent one by one when a reply finishes cleanly; after a Stop
                        or a failure they wait for "Send now". */}
                    {queued.length > 0 && (
                      <div data-testid="queued-messages" className="space-y-1 px-3 py-1.5">
                        {queued.map((q, k) => (
                          <div
                            key={q.id}
                            data-testid="queued-message"
                            className="flex items-center gap-2 text-[12px] text-zinc-400"
                          >
                            <span className="shrink-0 text-zinc-500">
                              {busy ? (k === 0 ? "Sends after this reply:" : "Then:") : "Waiting to send:"}
                            </span>
                            <span className="min-w-0 flex-1 truncate text-zinc-300" title={q.text}>
                              {q.text || q.files.map((f) => f.name).join(", ")}
                              {q.text && q.files.length > 0 ? ` (+${q.files.length} file${q.files.length === 1 ? "" : "s"})` : ""}
                            </span>
                            {!busy && k === 0 && (
                              <button
                                type="button"
                                onClick={() => {
                                  unqueue(q.id, false);
                                  sendQueued(q);
                                }}
                                className="rounded-md px-2 py-0.5 text-zinc-200 hover:bg-white/[0.06]"
                              >
                                Send now
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => unqueue(q.id, true)}
                              className="rounded-md px-2 py-0.5 text-zinc-300 hover:bg-white/[0.06]"
                            >
                              Edit
                            </button>
                            <button
                              type="button"
                              onClick={() => unqueue(q.id, false)}
                              aria-label="Don't send this message"
                              title="Don't send this message"
                              className="grid h-6 w-6 place-items-center rounded-md text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-200"
                            >
                              <X size={12} />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                    {editUndo && (
                      <div
                        data-testid="edit-undo"
                        role="status"
                        className="flex items-center gap-2 px-3 py-1.5 text-[12px] text-zinc-400"
                      >
                        <span className="min-w-0 flex-1">
                          Editing a sent message. The {editUndo.before.length - messages.length === 1 ? "message" : "messages"} after it{" "}
                          {editUndo.before.length - messages.length === 1 ? "was" : "were"} removed. Send keeps the earlier
                          version one click away (‹ ›).
                        </span>
                        <button
                          type="button"
                          onClick={() => {
                            const back = editUndo;
                            setEditUndo(null);
                            messagesRef.current = back.before;
                            setMessages(back.before);
                            queueSave(back.before);
                            composer.setText(back.text);
                            setAttachments(back.files);
                          }}
                          className="rounded-md px-2 py-0.5 text-zinc-200 hover:bg-white/[0.06]"
                        >
                          Undo
                        </button>
                      </div>
                    )}
                    {heldSecret !== null && (
                      <SecretPasteNotice
                        message={heldSecret}
                        onSaved={(rest) => {
                          setHeldSecret(null);
                          composer.setText(rest);
                          inputRef.current?.focus();
                        }}
                        onSendAnyway={() => {
                          const text = heldSecret;
                          secretSendOkRef.current = true;
                          setHeldSecret(null);
                          send(text);
                        }}
                        onCancel={() => setHeldSecret(null)}
                      />
                    )}
                    {/* TALKING TO AN AGENT (v1.284.0). After "@builder …" the
                        conversation stays with builder: plain follow-ups go to the
                        panel, and this strip says so — with the way back. */}
                    {addressee.length > 0 && !commMeta && (
                      <div
                        data-testid="addressee-strip"
                        className="flex items-center gap-2 px-3 py-1.5 text-[12px]"
                      >
                        <Bot size={12} className="shrink-0 text-accent-soft" />
                        <span className="min-w-0 truncate text-zinc-300">
                          Talking to{" "}
                          <span className="font-medium text-accent-soft">
                            {addressee.map(agentDisplayName).join(", ")}
                          </span>
                          <span className="text-zinc-500">
                            . Replies come from {addressee.length > 1 ? "them" : "it"}, not Iron
                            Jarvis. Use @ to bring in someone else.
                          </span>
                        </span>
                        <button
                          type="button"
                          onClick={() => setAddressee([])}
                          className="ml-auto shrink-0 rounded-md px-2 py-0.5 text-[12px] text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100"
                        >
                          Back to Jarvis
                        </button>
                      </div>
                    )}
                  </div>
                  {/* THE COMPOSER: the one card on the chat screen. The box on top,
                      then ONE toolbar row. Left: "+", the project, approvals, tools and
                      web. Right: reasoning, the model, the mic and Send (Stop while a
                      turn runs). Chips are ghosts that fill only on hover; the card has
                      a hairline edge and no focus ring (the caret is the cue). */}
                  {/* CALM CHAT W1-6 (v1.326.0): A QUESTION FOR YOU TAKES THE
                      COMPOSER'S PLACE. While a turn waits on the user (an
                      approval, an app's question, an app asking to use the
                      model), that card is drawn here instead of in the
                      transcript, and the composer below is hidden but stays
                      mounted, so the draft, attachments and pickers are all
                      exactly as they were when the question is answered.
                      "Allow for this conversation" routes to the page's ONE
                      grant handler for both lanes (chat-consent-v1192). */}
                  <DockAsk
                    asks={dockAsks}
                    onConversation={armFromApproval}
                    onAnswerElicitation={answerElicitation}
                    onDecideSampling={decideSampling}
                    onCloudAnswer={answerCloudAsk}
                    onStop={stop}
                    returnFocus={focusComposerAfterAsk}
                    onRedirect={redirectAfterDeny}
                  />
                  {/* v1.450.0 (Wave D, item 37): the Undo's question, in the
                      page's own voice, right above the box (Undo it / Keep). */}
                  <PageQuestion
                    state={undoQuestion.state}
                    onAnswer={undoQuestion.answer}
                    testId="chat-undo-confirm"
                    className="mb-1.5"
                  />
                  {/* Next leaps 41-c: this chat is working on another
                      computer; a reply started here asks first (Send here /
                      Cancel). */}
                  <PageQuestion
                    state={splitQuestion.state}
                    onAnswer={splitQuestion.answer}
                    testId="chat-split-ask"
                    className="mb-1.5"
                  />
                  <div
                    data-testid="chat-composer"
                    inert={askInDock}
                    aria-hidden={askInDock || undefined}
                    className={`relative z-[1] ${askInDock ? "hidden" : "flex"} flex-col rounded-[24px] bg-ink-800 ${COMPOSER_CARD_EDGE}`}
                  >
                    {/* "/" skill picker — floats above the composer */}
                    {/* "@" AGENT PICKER (v1.150.0). Same shape as the "/" picker
                        below — one affordance grammar for both. */}
                    <AtPicker
                      store={composer}
                      busy={busy}
                      mentionable={mentionable}
                      resources={packResources}
                      onOpened={loadPackResources}
                      onPickResource={pickAppResource}
                      inputRef={inputRef}
                      openChatId={threadId}
                      chatRefs={chatRefs}
                      onPickChat={pickChatRef}
                      keysRef={atKeysRef}
                      filesRoot={atFilesRoot}
                      attachedPaths={attachedPaths}
                      onPickEntry={pickProjectEntry}
                      chatProjectName={chatProjectName}
                    />
                    <SlashPicker
                      store={composer}
                      busy={busy}
                      skills={skills}
                      inputRef={inputRef}
                      onOpened={onSlashOpened}
                      onPick={pickSkill}
                      prompts={packPrompts}
                      onPickPrompt={setPromptForm}
                    />
                    {/* v1.324.0: an app's prompt — fill its blanks, and its text
                        lands in the box (never sent by itself). */}
                    {promptForm && (
                      <div className="absolute bottom-full left-3 right-3 z-30 mb-2 rounded-xl border border-white/10 bg-ink-900 p-3 shadow-lg shadow-black/40">
                        <div className="mb-2 flex items-center gap-2">
                          <span className="text-[12px] text-zinc-300">
                            {promptForm.title || promptForm.name}
                          </span>
                          <span className="text-[11px] text-zinc-500">from {promptForm.pack}</span>
                          <button
                            type="button"
                            onClick={() => setPromptForm(null)}
                            aria-label="Close"
                            className="ml-auto text-zinc-500 transition-colors hover:text-zinc-300"
                          >
                            <X size={12} />
                          </button>
                        </div>
                        <PackPromptForm
                          prompt={promptForm}
                          onInsert={(t) => {
                            const cur = composer.get().text.trimEnd();
                            composer.setText(cur ? `${cur}\n\n${t}` : t);
                            setPromptForm(null);
                            inputRef.current?.focus();
                          }}
                        />
                      </div>
                    )}
                    {/* What goes with the next message, INSIDE the card above the
                        box (v1.326.0): this chat's folder, the skill, connections,
                        the page and app files it asks about, and attachments. The
                        skill chip is NOT mode-gated (v1.104.0): a picker whose
                        selection leaves no trace on screen is indistinguishable
                        from one that failed. Tools armed by hand are counted on the
                        toolbar's tools chip and listed (with Turn off) in its menu. */}
                    {(attachments.length > 0 ||
                      appResources.length > 0 ||
                      chatRefs.length > 0 ||
                      chatRefNote !== "" ||
                      pageCtx !== null ||
                      workfolder !== null ||
                      projectSubfolder !== null ||
                      (shownFolderProblem !== null && !emptyHero) ||
                      activeSkill !== "" ||
                      selectedConnectors.length > 0) && (
                      <div className="flex flex-wrap items-center gap-1.5 px-3 pt-3">
                        {/* v1.329.0: the working folder is a folder INSIDE the
                            project (picked with "@" or "+ Choose a working
                            folder"). Said on the card, with a way back to the
                            project's own folder, because a choice that leaves no
                            trace reads as one that failed. */}
                        {projectSubfolder !== null && atFilesRoot && (
                          <span
                            data-testid="working-folder-chip"
                            title={workingFolderTitle(projectSubfolder)}
                            className="max-w-full inline-flex items-center gap-1.5 rounded-lg bg-white/[0.05] px-2 py-1 text-[12px] text-zinc-300"
                          >
                            <FolderOpen size={11} className="shrink-0 text-accent-soft" />
                            <span className="max-w-[14rem] truncate">
                              Working in {projectSubfolder.split(/[\\/]/).filter(Boolean).pop() ?? projectSubfolder}
                            </span>
                            <button
                              type="button"
                              onClick={() => chooseWorkspace(atFilesRoot)}
                              aria-label="Work in the project folder again"
                              title="Work in the project folder again"
                              className="text-zinc-500 transition-colors hover:text-tone-danger"
                            >
                              <X size={11} />
                            </button>
                          </span>
                        )}
                        {/* THIS CONVERSATION'S FOLDER (v1.244.0, placeInWorkfolder) —
                            where the files it was handed were copied and where what
                            it makes is saved. On screen because an output nobody can
                            find is exactly the defect this exists to fix. */}
                        {workfolder !== null && (
                          <span
                            data-testid="workfolder-chip"
                            title={`This chat saves its work in ${workfolder}`}
                            className="max-w-full inline-flex items-center gap-1.5 rounded-lg bg-white/[0.05] px-2 py-1 text-[12px] text-zinc-300"
                          >
                            <FolderOpen size={11} className="shrink-0 text-accent-soft" />
                            <span className="max-w-[18rem] truncate">
                              {workfolder.split(/[\\/]/).filter(Boolean).pop() ?? workfolder}
                            </span>
                            <button
                              type="button"
                              onClick={() => {
                                void post("/documents/open", { path: workfolder }).catch((e) =>
                                  setNotice(e instanceof ApiError ? e.message : String(e)),
                                );
                              }}
                              aria-label="Open this chat's folder"
                              title="Open this folder"
                              className="text-accent-soft/80 transition-colors hover:text-accent"
                            >
                              Open
                            </button>
                          </span>
                        )}
                        {/* v1.443.0: the picked folder the chat cannot work in, said
                            where the next message is written (on a new chat the
                            folder chip above the card says it). */}
                        {shownFolderProblem !== null && !emptyHero && (
                          <span
                            role="alert"
                            data-testid="chat-folder-problem"
                            className="max-w-full text-[12px] text-tone-danger"
                          >
                            {shownFolderProblem}
                          </span>
                        )}
                        {workfolderNote && (
                          <span
                            data-testid="workfolder-note"
                            className="max-w-full truncate text-[11px] text-tone-warn"
                            title={workfolderNote}
                          >
                            {workfolderNote}
                          </span>
                        )}
                        {activeSkill !== "" && (
                          <span className="inline-flex items-center gap-1.5 rounded-lg bg-white/[0.05] px-2 py-1 text-[12px] text-zinc-300">
                            <Sparkles size={11} className="shrink-0 text-accent-soft" />
                            <span className="max-w-[14rem] truncate font-mono">
                              {activeSkill}
                            </span>
                            <button
                              type="button"
                              onClick={() => {
                                setActiveSkill("");
                                markSetupChanged();
                              }}
                              aria-label={`Clear skill ${activeSkill}`}
                              title="Clear skill"
                              className="text-zinc-500 transition-colors hover:text-tone-danger"
                            >
                              <X size={11} />
                            </button>
                          </span>
                        )}
                        {selectedConnectors.map((id) => (
                            <span
                              key={`conn-${id}`}
                              className="inline-flex items-center gap-1.5 rounded-lg bg-white/[0.05] px-2 py-1 text-[12px] text-zinc-300"
                            >
                              <PlugZap size={11} className="shrink-0 text-accent-soft" />
                              <span className="max-w-[14rem] truncate">{id}</span>
                              <button
                                type="button"
                                onClick={() => toggleConnector(id)}
                                aria-label={`Turn off connection ${id}`}
                                title="Turn off for this chat"
                                className="text-zinc-500 transition-colors hover:text-tone-danger"
                              >
                                <X size={11} />
                              </button>
                            </span>
                          ))}
                        {/* Thread documents used to render duplicate chips here too
                            (v1.91.0) — gone in v1.166.0: the ArtifactsRail and each
                            turn's receipt are THE lists, and saying it twice made
                            the composer row crowd out the send box at the new
                            30-doc cap. */}
                        {/* v1.325.0: the page this message asks about. */}
                        {pageCtx && (
                          <span
                            data-testid="page-context-chip"
                            title={`${pageCtx.path}. What that page showed goes with your next message.`}
                            className="inline-flex items-center gap-1.5 rounded-lg bg-white/[0.05] px-2 py-1 text-[12px] text-zinc-300"
                          >
                            <FileText size={11} className="shrink-0 text-accent-soft" />
                            <span className="max-w-[16rem] truncate">About: {pageCtx.title || pageCtx.path}</span>
                            <button
                              type="button"
                              onClick={() => setPageCtx(null)}
                              aria-label="Don't send the page"
                              title="Don't send the page"
                              className="text-zinc-500 transition-colors hover:text-tone-danger"
                            >
                              <X size={11} />
                            </button>
                          </span>
                        )}
                        {appResources.map((r) => (
                          <span
                            key={`${r.pack}/${r.uri}`}
                            data-testid="app-resource-chip"
                            className="inline-flex items-center gap-1.5 rounded-lg bg-white/[0.05] px-2 py-1 text-[12px] text-zinc-300"
                          >
                            <FileText size={11} className="shrink-0 text-accent-soft" />
                            <span className="max-w-[14rem] truncate">{r.title || r.name || r.uri}</span>
                            <span className="text-zinc-500">{r.pack}</span>
                            <button
                              type="button"
                              onClick={() =>
                                setAppResources((cur) =>
                                  cur.filter((x) => !(x.pack === r.pack && x.uri === r.uri)),
                                )
                              }
                              aria-label={`Remove ${r.title || r.name || r.uri}`}
                              className="text-zinc-500 transition-colors hover:text-tone-danger"
                            >
                              <X size={11} />
                            </button>
                          </span>
                        ))}
                        {/* v1.328.0: saved chats picked with "@" — read with the
                            next message as reference material (≤ 3). */}
                        {chatRefs.map((c) => (
                          <span
                            key={`chat-ref-${c.id}`}
                            data-testid="chat-ref-chip"
                            title={`${c.title}: this chat is read with your next message`}
                            className="inline-flex max-w-full items-center gap-1.5 rounded-lg bg-white/[0.05] px-2 py-1 text-[12px] text-zinc-300"
                          >
                            <MessageSquare size={11} className="shrink-0 text-accent-soft" />
                            <span data-testid="chat-ref-chip-title" className="max-w-[14rem] truncate">{c.title}</span>
                            {formatAge(c.updatedAt) && (
                              <span data-testid="chat-ref-chip-age" className="shrink-0 text-[11px] text-zinc-500">
                                {formatAge(c.updatedAt)}
                              </span>
                            )}
                            <button
                              type="button"
                              onClick={() => {
                                setChatRefs(chatRefsRef.current.filter((x) => x.id !== c.id));
                                setChatRefNote("");
                              }}
                              aria-label={`Remove chat ${c.title}`}
                              title="Don't send this chat"
                              className="text-zinc-500 transition-colors hover:text-tone-danger"
                            >
                              <X size={11} />
                            </button>
                          </span>
                        ))}
                        {chatRefNote && (
                          <span
                            data-testid="chat-ref-limit"
                            role="status"
                            className="text-[11px] text-zinc-500"
                          >
                            {chatRefNote}
                          </span>
                        )}
                        {/* v1.348.0: an attached picture shows a small square
                            thumbnail in its chip (it opens full screen; Left/
                            Right walk the attached pictures); any other file
                            keeps the paperclip. */}
                        <MediaGroup>
                        {attachments.map((a, i) => (
                          <span
                            key={`${a.path}-${i}`}
                            data-testid="attachment-chip"
                            className="inline-flex items-center gap-1.5 rounded-lg bg-white/[0.05] px-2 py-1 text-[12px] text-zinc-300"
                          >
                            {isThumbImage(a.path) ? (
                              <AttachmentThumb path={a.path} name={a.name} />
                            ) : (
                              <Paperclip size={11} className="shrink-0 text-accent-soft" />
                            )}
                            <span className="max-w-[14rem] truncate">{a.name}</span>
                            <span className="text-zinc-500">{fmtSize(a.bytes)}</span>
                            <button
                              type="button"
                              onClick={() => removeAttachment(i)}
                              aria-label={`Remove ${a.name}`}
                              className="text-zinc-500 transition-colors hover:text-tone-danger"
                            >
                              <X size={11} />
                            </button>
                          </span>
                        ))}
                        </MediaGroup>
                      </div>
                    )}
                    {/* v1.455.0 (readiness Wave G, item 25): a file attached to a
                        chat that is not Local only, with a model on this PC or the
                        user's network connected — ONE quiet offer, once
                        (lib/localOnlyOffer). Its press is the chip's own toggle. */}
                    {/* v1.468.0: what is in front in Excel, and the switch that
                        lets this chat use it. Nothing while Excel is not open. */}
                    <InFrontStrip />
                    <LocalOnlyOffer
                      attachedCount={attachments.length}
                      localOnly={localOnly}
                      models={models}
                      onKeep={() => {
                        if (!localOnlyRef.current) toggleLocalOnly();
                      }}
                    />
                    {/* 37-b (D-37.2): the talk key, offered once in the desktop
                        app, the first time you talk here or open Quick Ask;
                        it waits while the talk key's strip is up (one row
                        above the box at a time in Quick Ask's small window). */}
                    <TalkKeyOffer
                      trigger={compact || dictation.listening}
                      hold={quickListen.active || quickListen.finishing}
                    />
                    {/* Voice status strip — live mic/speech feedback for both the
                        composer mic and hands-free Voice Chat. */}
                    {(voiceMode ||
                      quickListen.active ||
                      quickListen.finishing ||
                      dictation.listening ||
                      dictation.processing ||
                      dictation.error) && (
                      <div
                        className="flex items-center gap-2 px-4 pt-2.5 text-xs"
                        data-testid={quickListen.active || quickListen.finishing ? "quick-listen-strip" : undefined}
                      >
                        <span
                          className={`h-2 w-2 shrink-0 rounded-full ${
                            dictation.listening
                              ? "animate-pulse bg-tone-danger"
                              : "bg-zinc-600"
                          }`}
                        />
                        {/* 37-b: the talk key's listening is told by an icon
                            and words too, never by the dot's colour alone. */}
                        {quickListen.active && dictation.listening ? (
                          <Mic size={12} className="shrink-0 text-tone-danger" aria-hidden />
                        ) : null}
                        {dictation.error ? (
                          <span role="alert" className="truncate text-tone-danger">{dictation.error}</span>
                        ) : tts.speaking ? (
                          <span className="text-accent-soft/80">
                            speaking, the mic resumes when done
                          </span>
                        ) : dictation.processing ? (
                          <span className="text-accent-soft/80">transcribing…</span>
                        ) : dictation.interim ? (
                          <span className="truncate italic text-zinc-400">
                            {dictation.interim}
                          </span>
                        ) : dictation.listening ? (
                          <span className="text-zinc-400">
                            listening…
                            {quickListen.active && quickListen.held
                              ? " let go to send"
                              : quickListen.active
                              ? " pause or press again to send"
                              : voiceMode
                                ? " pause to send"
                                : ""}
                          </span>
                        ) : quickListen.finishing ? (
                          <span className="text-accent-soft/80">sending what you said…</span>
                        ) : quickListen.active ? (
                          <span className="text-zinc-400">opening the microphone…</span>
                        ) : busy ? (
                          <span className="text-zinc-500">thinking…</span>
                        ) : (
                          <span className="text-zinc-500">voice chat on</span>
                        )}
                        {(quickListen.active || quickListen.finishing) && (
                          <button
                            type="button"
                            onClick={quickListen.cancel}
                            className="ml-auto shrink-0 text-zinc-500 transition-colors hover:text-zinc-300"
                          >
                            stop listening
                          </button>
                        )}
                        {voiceMode && (
                          <button
                            type="button"
                            onClick={toggleVoiceMode}
                            className="ml-auto shrink-0 text-zinc-500 transition-colors hover:text-zinc-300"
                          >
                            end voice chat
                          </button>
                        )}
                      </div>
                    )}
                    {/* 37-b: the talk key's microphone closed by itself (nothing
                        heard) or could not open: one line, until it is closed
                        or the key is pressed again. */}
                    {quickListen.note && (
                      <div className="flex items-start gap-2 px-4 pt-2.5 text-xs text-zinc-400" role="status" data-testid="quick-listen-note">
                        <MicOff size={12} className="mt-0.5 shrink-0" aria-hidden />
                        <span className="min-w-0 flex-1">{quickListen.note}</span>
                        <button
                          type="button"
                          onClick={quickListen.clearNote}
                          className="shrink-0 text-zinc-500 transition-colors hover:text-zinc-300"
                        >
                          Close
                        </button>
                      </div>
                    )}
                    {/* Next leaps 37-a (D-37.4): the natural voice could not
                        read a reply, so this computer's own voice read it: one
                        line saying why, until it is closed. */}
                    {tts.note && (
                      <div className="flex items-start gap-2 px-4 pt-2.5 text-xs text-zinc-400" role="status">
                        <span className="min-w-0 flex-1">{tts.note}</span>
                        <button
                          type="button"
                          onClick={tts.clearNote}
                          className="shrink-0 text-zinc-500 transition-colors hover:text-zinc-300"
                        >
                          Close
                        </button>
                      </div>
                    )}
                    <input
                      ref={fileRef}
                      type="file"
                      multiple
                      className="hidden"
                      onChange={onPickFiles}
                    />
                    <ComposerInput
                      store={composer}
                      inputRef={inputRef}
                      busy={busy}
                      skills={skills}
                      onSend={send}
                      onStop={stop}
                      onSteer={(text) => void steerTurn(text)}
                      onQueue={queueFollowup}
                      onCycleMode={() => {
                        const safe = ["always_ask", "approve_for_me", "accept_edits", "auto"] as const;
                        const idx = (safe as readonly string[]).indexOf(approvalMode);
                        const next = asApprovalMode(safe[(idx + 1) % safe.length]);
                        setApprovalMode(next);
                        try {
                          localStorage.setItem(APPROVAL_MODE_KEY, next);
                        } catch {
                          /* best-effort */
                        }
                        markSetupChanged();
                        approvalPinnedRef.current = true;
                        void writeDeviceApproval(next);
                      }}
                      onOpened={onSlashOpened}
                      onPickSkill={pickSkill}
                      onTyped={() => {
                        inputFromVoiceRef.current = false; // typed — never auto-send
                      }}
                      onPasteFiles={(files) => void addFilesRef.current(files)}
                      talkingTo={addressee.map(agentDisplayName).join(", ")}
                      atKeys={atKeysRef}
                      escStops={!compact}
                    />
                    {/* v1.400.0: ONE ROW whatever model is picked (lib/toolbarFit).
                        From sm up the toolbar measures itself and sets its own
                        level as attributes: `data-fit-row` keeps it one line (the
                        left chips no longer wrap or shrink; the right group gives
                        way through the model chip's name), and one
                        `data-fit-<step>` per step taken, in CHAT_FIT_ORDER: a chip
                        reads its own step (fitIconChip / fitWords / fitShows), and
                        `data-fit-short` cuts the reasoning chip's words. No
                        `data-fit-row` (a phone, or a box too narrow even for that)
                        is the old wrapping row. Menus drawn inside the toolbar carry
                        `data-fit-ignore`: opening one never changes the row. */}
                    <div
                      ref={toolbarFitRef}
                      data-testid="composer-toolbar"
                      className="group/fit flex flex-wrap items-center gap-x-1 gap-y-1 px-2 pb-2 pt-1 data-[fit-row]:flex-nowrap"
                    >
                      <div className="flex min-w-0 flex-wrap items-center gap-1 group-data-[fit-row]/fit:shrink-0 group-data-[fit-row]/fit:flex-nowrap">
                        {/* The "+" menu (v1.326.0): what you ADD to a message. Attach, a
                            working folder for the files the chat makes, a skill (the same list
                            "/" opens) and a saved workflow. Persona lives in the top bar's "⋯";
                            tools, web and connections in the tools chip. Its lists open in
                            place (no side flyouts) so a phone never loses them off the edge.
                            `sm:relative`: on a phone the menu hangs off the card, not the chip. */}
                        <div ref={toolsPopRef} className="sm:relative">
                          <button
                            ref={plusBtnRef}
                            type="button"
                            onClick={() => {
                              setToolsOpen((v) => !v);
                              setPlusSub(null);
                              setToolMenuOpen(false);
                            }}
                            aria-expanded={toolsOpen}
                            aria-haspopup="menu"
                            aria-label="Open the chat menu"
                            title="Attach files, a working folder, skills and workflows"
                            className={`grid h-[30px] w-[30px] shrink-0 place-items-center rounded-full bg-white/[0.07] transition-colors hover:bg-white/[0.12] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 ${
                              toolsOpen || activeSkill ? "text-accent-soft" : "text-zinc-400 hover:text-zinc-200"
                            }`}
                          >
                            {uploading ? <LoaderInline /> : <Plus size={16} />}
                          </button>
                          {toolsOpen && (
                            <div
                              role="menu"
                              aria-label="Chat menu"
                              data-testid="composer-plus-menu"
                              data-fit-ignore=""
                              onKeyDown={onComposerMenuKeyDown}
                              className="absolute bottom-full left-0 z-20 mb-2 w-64 max-w-[calc(100vw-2rem)] rounded-xl border border-white/10 bg-ink-900 p-1 shadow-lg shadow-black/40"
                            >
                              <button
                                type="button"
                                onClick={() => {
                                  setToolsOpen(false);
                                  fileRef.current?.click();
                                }}
                                disabled={uploading || attachments.length >= MAX_ATTACHMENTS}
                                className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:opacity-40"
                              >
                                <Paperclip size={14} className="shrink-0 text-zinc-400" />
                                Attach files or photos
                              </button>
                              <button
                                type="button"
                                onClick={() => {
                                  setToolsOpen(false);
                                  // v1.443.0: Build › Code's own picker, never the drawer's tree.
                                  void chatFolderPicker.choose();
                                }}
                                // v1.356.0 (G75): what the folder is FOR, in plain words.
                                title={workingFolderTitle(workspaceDir)}
                                className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
                              >
                                <FolderOpen size={14} className="shrink-0 text-zinc-400" />
                                {workspaceDir ? "Change the working folder" : "Choose a working folder"}
                              </button>
                              {/* v1.443.0: the way to "No folder" that the toolbar's ×
                                  gives up on a phone and in a tight toolbar. */}
                              {folderClearable && (
                                <button
                                  type="button"
                                  data-testid="chat-folder-clear-menu"
                                  onClick={() => {
                                    setToolsOpen(false);
                                    clearChatFolder();
                                  }}
                                  title={CLEAR_CHAT_FOLDER_TITLE}
                                  className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
                                >
                                  <X size={14} className="shrink-0 text-zinc-400" />
                                  No folder for this chat
                                </button>
                              )}
                              {/* Skills sit OUTSIDE the chat-only group (v1.104.0):
                                  Agent mode can invoke one now, so hiding the menu
                                  route would leave "/" as the only way in — findable
                                  only by someone who already knew. Armed tools and
                                  connectors stay chat-only; an agent already holds the
                                  whole registry, so arming a subset means nothing. */}
                              <div className="relative">
                                <button
                                  type="button"
                                  onClick={() => {
                                    setPlusSub(plusSub === "skills" ? null : "skills");
                                    ensureSkills();
                                  }}
                                  aria-expanded={plusSub === "skills"}
                                  className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
                                >
                                  <Sparkles size={14} className="shrink-0 text-zinc-400" />
                                  Skills
                                  {activeSkill && (
                                    <span className="max-w-[6rem] truncate rounded-full bg-accent/[0.12] px-1.5 text-[10px] text-accent-soft">
                                      {activeSkill}
                                    </span>
                                  )}
                                  <ChevronDown size={13} className="ml-auto shrink-0 text-zinc-500" />
                                </button>
                                {plusSub === "skills" && (
                                  <div className="mb-1 ml-4 max-h-56 overflow-y-auto border-l hairline pl-1">
                                    {activeSkill && (
                                      <button
                                        type="button"
                                        onClick={() => {
                                          setActiveSkill("");
                                          markSetupChanged();
                                        }}
                                        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[12px] text-tone-danger/90 transition-colors hover:bg-white/[0.06]"
                                      >
                                        <X size={12} /> Clear “{activeSkill}”
                                      </button>
                                    )}
                                    {skills === null ? (
                                      <div className="px-2.5 py-2">
                                        <LoaderInline />
                                      </div>
                                    ) : skills.length === 0 ? (
                                      <p className="px-2.5 py-2 text-[11px] text-zinc-500">
                                        No skills installed.
                                      </p>
                                    ) : (
                                      skills.map((s) => (
                                        <button
                                          key={s.name}
                                          type="button"
                                          onClick={() => {
                                            pickSkill(s.name);
                                            setToolsOpen(false);
                                            setPlusSub(null);
                                          }}
                                          title={s.description}
                                          className={`flex w-full flex-col rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-white/[0.06] ${
                                            activeSkill === s.name ? "text-accent-soft" : "text-zinc-200"
                                          }`}
                                        >
                                          <span className="truncate text-[13px]">{s.name}</span>
                                          <span className="truncate text-[11px] text-zinc-500">
                                            {s.description}
                                          </span>
                                        </button>
                                      ))
                                    )}
                                  </div>
                                )}
                              </div>
                              {/* Run a SAVED workflow from where the user is standing
                                  (v1.170.0): one click starts it name-only (contract 1
                                  — the daemon resolves stored steps + project pin) and
                                  the live chip lands in the thread as a card row.
                                  DISABLED on MESSAGING threads: the daemon owns those
                                  transcripts (queueSave no-ops and every
                                  chat.thread_updated refetch is replace-only), so the
                                  card row would be silently deleted mid-run — same
                                  guard regenerate uses. */}
                              <div className="relative">
                                <button
                                  type="button"
                                  onClick={() => {
                                    setPlusSub(
                                      plusSub === "workflows" ? null : "workflows",
                                    );
                                    ensureWorkflows();
                                  }}
                                  aria-expanded={plusSub === "workflows"}
                                  disabled={Boolean(commMeta)}
                                  title={commMeta ? "A run card can't be kept in a messaging conversation. Run it from the Workflows page instead." : undefined}
                                  className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent"
                                >
                                  <GitBranch size={14} className="shrink-0 text-zinc-400" />
                                  Run a workflow…
                                  <ChevronDown size={13} className="ml-auto shrink-0 text-zinc-500" />
                                </button>
                                {plusSub === "workflows" && (
                                  <div className="mb-1 ml-4 max-h-56 overflow-y-auto border-l hairline pl-1">
                                    {savedWorkflows === null ? (
                                      <div className="px-2.5 py-2">
                                        <LoaderInline />
                                      </div>
                                    ) : savedWorkflows === "error" ? (
                                      <p className="px-2.5 py-2 text-[11px] leading-relaxed text-tone-warn/90">
                                        Couldn&apos;t load workflows. Reopen to retry.
                                      </p>
                                    ) : savedWorkflows.length === 0 ? (
                                      <p className="px-2.5 py-2 text-[11px] leading-relaxed text-zinc-500">
                                        No saved workflows yet. Draft one by asking,
                                        or open the editor.
                                      </p>
                                    ) : (
                                      savedWorkflows.map((w) => (
                                        <button
                                          key={w.name}
                                          type="button"
                                          onClick={() => void runSavedWorkflow(w.name)}
                                          title={w.description || `Run “${w.name}” now`}
                                          className="flex w-full flex-col rounded-lg px-2.5 py-1.5 text-left text-zinc-200 transition-colors hover:bg-white/[0.06]"
                                        >
                                          <span className="truncate text-[13px]">
                                            {w.name}
                                          </span>
                                          {w.description && (
                                            <span className="truncate text-[11px] text-zinc-500">
                                              {w.description}
                                            </span>
                                          )}
                                        </button>
                                      ))
                                    )}
                                    <Link
                                      href="/workflows"
                                      onClick={() => setToolsOpen(false)}
                                      className="mt-0.5 flex w-full items-center gap-2 rounded-lg border-t hairline px-2.5 py-2 text-left text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-accent-soft"
                                    >
                                      <ExternalLink size={13} className="shrink-0" />
                                      Open the editor ↗
                                    </Link>
                                  </div>
                                )}
                              </div>
                            </div>
                          )}
                        </div>
                        {/* The project chip. On a NEW chat it sits just above the card
                            (calm chat W1-3, `projectSwitch("above")`); once the conversation
                            has a message it lives here, in the toolbar. One chip at a time. */}
                        {!emptyHero && projectSwitch("toolbar")}
                        {/* v1.443.0: the chat's folder, beside its project. */}
                        {!emptyHero && (
                          <ChatFolderChip
                            folder={workspaceDir}
                            picker={chatFolderPicker}
                            title={folderChipTitle}
                            problem={shownFolderProblem}
                            onClear={folderClearable ? clearChatFolder : undefined}
                          />
                        )}
                        {/* APPROVAL POSTURE (v1.188.0): how the mid-turn ask behaves for this
                            conversation. v1.327.0: ONE permission chip (a shield, the level's
                            plain name, a chevron) whose small menu lists the levels with a line
                            each; it replaced the native select and keeps its id. The values and
                            words live in lib/permissionLevels.ts; the no-ask level reads amber,
                            so a conversation running without asks looks like one. On a phone
                            only the shield shows. */}
                        <PermissionChip
                          id="chat-approval-mode"
                          iconOnlyOnPhone
                          iconOnly={fitOn("ask")}
                          value={approvalMode}
                          onChange={(picked) => {
                            const mode = asApprovalMode(picked);
                            setApprovalMode(mode);
                            // The pick is BOTH this conversation's posture (persists
                            // with the thread via the setup snapshot) and the user's
                            // new default for future chats: one dial, not two.
                            try {
                              localStorage.setItem(APPROVAL_MODE_KEY, mode);
                            } catch {
                              /* best-effort */
                            }
                            markSetupChanged();
                            // v1.353.0: the same dial as Settings › Permissions
                            // "Approvals in chat" — save it there too.
                            approvalPinnedRef.current = true;
                            void writeDeviceApproval(mode);
                          }}
                          onOpenChange={setPermissionMenuOpen}
                        />
                        {/* v1.332.0: "LOCAL ONLY". On, nothing from this chat reaches
                            a model off this PC unless the user says yes for that one
                            message (the ask-first card); the daemon enforces it. Quiet
                            like the other chips when off; the success tone with its
                            house when on. A phone shows the house alone when off and
                            "Local" when on. Also the user's choice for new chats. */}
                        <button
                          type="button"
                          data-testid="local-only-chip"
                          aria-pressed={localOnly}
                          aria-label="Local only"
                          aria-disabled={localOnlyHeld.length > 0 || undefined}
                          data-held={localOnlyHeld.length > 0 ? "true" : undefined}
                          title={
                            localOnlyHeld.length > 0
                              ? localOnlyHeldTitle(localOnlyHeld)
                              : fitOn("local")
                                ? iconOnlyTitle("Local only", localOnly ? localOnlyOnTitle(localOnlyUnread) : LOCAL_ONLY_TITLE_OFF)
                                : localOnly
                                  ? localOnlyOnTitle(localOnlyUnread)
                                  : LOCAL_ONLY_TITLE_OFF
                          }
                          onClick={() => toggleLocalOnly()}
                          className={composerChipClass(localOnly, "success")}
                        >
                          <House size={14} className="shrink-0" aria-hidden="true" />
                          {/* v1.356.0 (G75): a phone shows its word on and off; a
                              house alone said nothing until it was pressed.
                              v1.400.0: so does a desktop toolbar out of room (its
                              `local` step): "Local", the phone's word, never the
                              house alone; on, the glow stays too. */}
                          <span className={`sm:hidden ${fitShows("local")}`}>Local</span>
                          <span className={`hidden sm:inline ${fitWords("local")}`}>Local only</span>
                        </button>
                        {/* THE TOOLS CHIP (v1.326.0): Auto tools, and the tools armed by hand
                            for this chat, counted so a pick leaves a trace. Its menu holds the
                            web and Auto tools switches with their plain lines, the armed tools
                            (each with Turn off) and the chat's connections. */}
                        <div ref={toolMenuRef} className="sm:relative">
                          <button
                            type="button"
                            data-testid="composer-tools"
                            onClick={() => {
                              setToolMenuOpen((v) => !v);
                              setPlusSub(null);
                              setToolsOpen(false);
                              setProjMenuOpen(false);
                            }}
                            aria-expanded={toolMenuOpen}
                            aria-haspopup="menu"
                            aria-label={`Tools: ${toolsChip.text}`}
                            title={fitOn("tools") ? iconOnlyTitle(toolsChip.text, toolsChip.title) : toolsChip.title}
                            className={`${composerChipClass(toolsChip.on)}${
                              toolsChip.armed > 0 || !autoTools ? "" : ` ${fitIconChip("tools")}`
                            }`}
                          >
                            <Wrench size={14} className="shrink-0" />
                            <span className={`hidden sm:inline ${fitWords("tools")}`}>{toolsChip.text}</span>
                            {/* Icon-only (a phone, or a desktop toolbar out of room —
                                its `tools` step): the count of tools armed by hand
                                stays, so with a count the chip keeps its padding
                                instead of the 30px square. */}
                            {toolsChip.armed > 0 && (
                              <span className={`sm:hidden ${fitShows("tools")}`}>{toolsChip.armed}</span>
                            )}
                            {/* v1.400.0 (review): "Tools off" is not the everyday
                                state, and a wrench alone reads exactly like Auto
                                tools: on a desktop toolbar out of room it keeps a
                                short "Off". */}
                            {toolsChip.armed === 0 && !autoTools && (
                              <span className={`hidden ${fitShows("tools")}`}>Off</span>
                            )}
                          </button>
                          {toolMenuOpen && (
                            <div
                              role="menu"
                              aria-label="Tools menu"
                              data-fit-ignore=""
                              data-testid="composer-tools-menu"
                              onKeyDown={onComposerMenuKeyDown}
                              className="absolute bottom-full left-0 z-20 mb-2 w-72 max-w-[calc(100vw-2rem)] rounded-xl border border-white/10 bg-ink-900 p-1 shadow-lg shadow-black/40"
                            >
                              <button
                                type="button"
                                onClick={toggleWeb}
                                disabled={!webArmed && !webRoom}
                                role="switch"
                                aria-checked={webArmed}
                                // v1.356.0 (G75): Turn on / Turn off, never arm / disarm.
                                title={webSwitchTitle(webArmed, webRoom, MAX_TOOLS)}
                                className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:opacity-40"
                              >
                                <Globe size={14} className="shrink-0 text-zinc-400" />
                                Web &amp; research
                                <span
                                  className={`ml-auto flex h-4 w-7 items-center rounded-full border px-0.5 ${
                                    webArmed
                                      ? "justify-end border-accent/40 bg-accent/20"
                                      : "justify-start border-white/10 bg-white/[0.03]"
                                  }`}
                                >
                                  <span
                                    className={`h-2.5 w-2.5 rounded-full ${
                                      webArmed ? "bg-accent" : "bg-zinc-600"
                                    }`}
                                  />
                                </span>
                              </button>
                              {/* v1.232.0 (audit U8): one plain line under each
                                  switch — the title attribute only shows on hover,
                                  and a switch named "Auto tools" says nothing about
                                  what it does until then. */}
                              <p className="-mt-1 px-2.5 pb-1.5 text-[11px] leading-snug text-zinc-500">
                                Lets this chat search the web and read pages.
                              </p>
                              <button
                                type="button"
                                onClick={toggleAutoTools}
                                role="switch"
                                aria-checked={autoTools}
                                title="Each request turns on the safe tools it needs (files, documents, web, images)"
                                className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
                              >
                                <Sparkles size={14} className="shrink-0 text-zinc-400" />
                                Auto tools
                                <span
                                  className={`ml-auto flex h-4 w-7 items-center rounded-full border px-0.5 ${
                                    autoTools
                                      ? "justify-end border-accent/40 bg-accent/20"
                                      : "justify-start border-white/10 bg-white/[0.03]"
                                  }`}
                                >
                                  <span
                                    className={`h-2.5 w-2.5 rounded-full ${
                                      autoTools ? "bg-accent" : "bg-zinc-600"
                                    }`}
                                  />
                                </span>
                              </button>
                              <p className="-mt-1 px-2.5 pb-1.5 text-[11px] leading-snug text-zinc-500">
                                Each request picks the safe tools it needs (files, documents, web, images).
                              </p>
                              {armedTools.length > 0 && (
                                <div className="mt-1 border-t hairline pt-1">
                                  <p className="px-2.5 pb-0.5 pt-1 text-[10px] uppercase tracking-wide text-zinc-500">
                                    Turned on for this chat
                                  </p>
                                  {/* v1.452.0 (readiness item 9, the owner's
                                      decision): turning a tool on IS the OK —
                                      it runs with no card for the rest of this
                                      chat — and the menu says so. */}
                                  <p
                                    data-testid="armed-tools-unasked"
                                    className="px-2.5 pb-1 text-[11px] leading-snug text-zinc-500"
                                  >
                                    {ARMED_TOOLS_RUN_UNASKED}
                                  </p>
                                  {/* v1.356.0 (G75): each tool by what it does ("Read
                                      files", "gmail: search messages"); the exact id is
                                      the row's title, and an id the app cannot describe
                                      shows as itself. */}
                                  {armedTools.map((name) => {
                                    const words = armedToolWords(name);
                                    return (
                                      <div
                                        key={name}
                                        data-testid="armed-tool-row"
                                        title={name}
                                        className="flex items-center gap-2 rounded-lg px-2.5 py-1 text-[12px] text-zinc-300"
                                      >
                                        <Wrench size={12} className="shrink-0 text-accent-soft" />
                                        <span className={`min-w-0 flex-1 truncate ${words ? "" : "font-mono"}`}>
                                          {words ?? name}
                                        </span>
                                        <button
                                          type="button"
                                          onClick={() => disarmTool(name)}
                                          aria-label={turnOffToolLabel(name)}
                                          title="Turn off for this chat"
                                          className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-tone-danger"
                                        >
                                          <X size={12} />
                                        </button>
                                      </div>
                                    );
                                  })}
                                </div>
                              )}
                              {customScriptTools.length > 0 && (
                                <div className="mt-1 border-t hairline pt-1" data-testid="composer-custom-tools">
                                  <p className="px-2.5 pb-0.5 pt-1 text-[10px] uppercase tracking-wide text-zinc-500">
                                    {TOOL_CATEGORY_LABEL.custom}
                                  </p>
                                  <div className="max-h-40 overflow-y-auto">
                                    {customScriptTools.map((t) => {
                                      const on = selectedTools.includes(t.name);
                                      const atCap = !on && selectedTools.length >= MAX_TOOLS;
                                      return (
                                        <button
                                          key={t.name}
                                          type="button"
                                          role="switch"
                                          aria-checked={on}
                                          disabled={atCap}
                                          onClick={() => toggleTool(t.name)}
                                          title={t.description || t.name}
                                          data-testid={`composer-custom-tool-${t.name}`}
                                          className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors ${
                                            atCap ? "opacity-40" : "hover:bg-white/[0.06]"
                                          }`}
                                        >
                                          <Wrench size={12} className="shrink-0 text-zinc-400" />
                                          <span
                                            className={`min-w-0 flex-1 truncate text-[12px] ${
                                              on ? "text-accent-soft" : "text-zinc-200"
                                            }`}
                                          >
                                            {t.name}
                                          </span>
                                          <span
                                            aria-hidden
                                            className={`flex h-3.5 w-6 shrink-0 items-center rounded-full border px-0.5 transition-colors ${
                                              on
                                                ? "justify-end border-accent/60 bg-accent/25"
                                                : "justify-start border-white/20 bg-white/[0.04]"
                                            }`}
                                          >
                                            <span
                                              className={`h-2 w-2 rounded-full ${
                                                on ? "bg-accent-soft" : "bg-zinc-500"
                                              }`}
                                            />
                                          </span>
                                        </button>
                                      );
                                    })}
                                  </div>
                                </div>
                              )}
                              <div className="my-1 border-t hairline" />
                              <div className="relative">
                                <button
                                  type="button"
                                  onClick={() => {
                                    setPlusSub(
                                      plusSub === "connectors" ? null : "connectors",
                                    );
                                    ensureConnectorCatalog();
                                  }}
                                  aria-expanded={plusSub === "connectors"}
                                  className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
                                >
                                  <PlugZap size={14} className="shrink-0 text-zinc-400" />
                                  Connections
                                  <ChevronDown size={13} className="ml-auto shrink-0 text-zinc-500" />
                                </button>
                                {plusSub === "connectors" && (
                                  <div className="mb-1 ml-4 max-h-56 overflow-y-auto border-l hairline pl-1">
                                    {connCatalog === null ? (
                                      <div className="px-2.5 py-2">
                                        <LoaderInline />
                                      </div>
                                    ) : connectedConnectors.length === 0 ? (
                                      savedOffConnectors.length > 0 ? null : (
                                        <p className="px-2.5 py-2 text-[11px] leading-relaxed text-zinc-500">
                                          Nothing connected yet. Pick one below.
                                        </p>
                                      )
                                    ) : (
                                      connectedConnectors.map((c) => {
                                        const on = selectedConnectors.includes(c.id);
                                        const atCap =
                                          !on &&
                                          selectedConnectors.length >= MAX_CONNECTORS;
                                        const isMemory = c.connect_via === "memory";
                                        return (
                                          <button
                                            key={c.id}
                                            type="button"
                                            role="switch"
                                            aria-checked={on}
                                            disabled={atCap}
                                            onClick={() => toggleConnector(c.id)}
                                            title={
                                              isMemory
                                                ? `${c.name}: replies draw on this memory`
                                                : `${c.name}: turns on its tools for this chat`
                                            }
                                            className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors ${
                                              atCap ? "opacity-40" : "hover:bg-white/[0.06]"
                                            }`}
                                          >
                                            <span className="w-4 shrink-0 text-center text-[13px]">
                                              {c.glyph || (isMemory ? "🧠" : "🔌")}
                                            </span>
                                            <span
                                              className={`min-w-0 truncate text-[12px] ${
                                                on ? "text-accent-soft" : "text-zinc-200"
                                              }`}
                                            >
                                              {c.name}
                                            </span>
                                            <span className="ml-auto shrink-0 text-[10px] uppercase tracking-wide text-zinc-600">
                                              {isMemory
                                                ? "memory"
                                                : `${c.tools_loaded ?? 0} tools`}
                                            </span>
                                            <span
                                              aria-hidden
                                              className={`flex h-3.5 w-6 shrink-0 items-center rounded-full border px-0.5 transition-colors ${
                                                on
                                                  ? "justify-end border-accent/60 bg-accent/25"
                                                  : "justify-start border-white/20 bg-white/[0.04]"
                                              }`}
                                            >
                                              <span
                                                className={`h-2 w-2 rounded-full ${
                                                  on ? "bg-accent-soft" : "bg-zinc-500"
                                                }`}
                                              />
                                            </span>
                                          </button>
                                        );
                                      })
                                    )}
                                    {connCatalog !== null && savedOffConnectors.length > 0 && (
                                      <div data-testid="connectors-saved-off">
                                        {savedOffConnectors.map((c) => (
                                          <div
                                            key={c.id}
                                            role="group"
                                            data-testid={`connector-off-${c.id}`}
                                            aria-label={`${c.name}: ${PACK_OFF_WORD}`}
                                            aria-describedby="connectors-off-why"
                                            className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5"
                                          >
                                            <span aria-hidden className="w-4 shrink-0 text-center text-[13px] opacity-60">
                                              {c.glyph || (c.connect_via === "memory" ? "🧠" : "🔌")}
                                            </span>
                                            <span className="min-w-0 truncate text-[12px] text-zinc-500">
                                              {c.name}
                                            </span>
                                            <span className="ml-auto shrink-0 text-[10px] uppercase tracking-wide text-zinc-600">
                                              {PACK_OFF_WORD}
                                            </span>
                                            <button
                                              type="button"
                                              onClick={() => toggleConnector(c.id)}
                                              aria-label={`Remove ${c.name} from this chat`}
                                              title="Remove from this chat"
                                              className="grid h-5 w-5 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-tone-danger"
                                            >
                                              <X size={11} />
                                            </button>
                                          </div>
                                        ))}
                                        <p
                                          id="connectors-off-why"
                                          className="px-2.5 pb-1 text-[11px] leading-relaxed text-zinc-500"
                                        >
                                          {PACK_OFF_IN_CHAT_LINE}
                                        </p>
                                      </div>
                                    )}
                                    {marketplaceTeasers.length > 0 && (
                                      <div className="mt-0.5 border-t hairline pt-1">
                                        <p className="px-2.5 pb-0.5 text-[10px] font-semibold uppercase tracking-wide text-zinc-600">
                                          From the Directory
                                        </p>
                                        {marketplaceTeasers.map((c) => (
                                          <Link
                                            key={c.id}
                                            href="/marketplace"
                                            onClick={() => setToolMenuOpen(false)}
                                            title={`Connect ${c.name} in the Directory`}
                                            className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-accent-soft"
                                          >
                                            <span className="w-4 shrink-0 text-center text-[13px]">
                                              {c.glyph || "🔌"}
                                            </span>
                                            <span className="min-w-0 truncate">{c.name}</span>
                                            <span className="ml-auto shrink-0 text-[10px] text-zinc-600">
                                              connect ↗
                                            </span>
                                          </Link>
                                        ))}
                                      </div>
                                    )}
                                    <div className="mt-0.5 flex items-center gap-1 border-t hairline pt-0.5">
                                      <Link
                                        href="/plugins"
                                        onClick={() => setToolMenuOpen(false)}
                                        className="flex flex-1 items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[12px] text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-accent-soft"
                                      >
                                        <Wrench size={13} className="shrink-0" />
                                        Manage extensions ↗
                                      </Link>
                                      <Link
                                        href="/marketplace"
                                        onClick={() => setToolMenuOpen(false)}
                                        className="flex items-center gap-1.5 rounded-lg px-2.5 py-2 text-left text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-accent-soft"
                                      >
                                        <Store size={13} className="shrink-0" />
                                        Directory ↗
                                      </Link>
                                    </div>
                                  </div>
                                )}
                              </div>
                            </div>
                          )}
                        </div>
                        {/* Web research, one press (v1.326.0). The same switch, with its
                            plain line, is in the tools menu. */}
                        <button
                          type="button"
                          data-testid="composer-web"
                          onClick={toggleWeb}
                          disabled={!webArmed && !webRoom}
                          role="switch"
                          aria-checked={webArmed}
                          aria-label="Web research"
                          title={(() => {
                            const t = webArmed
                              ? "Web research is on for this chat. Press to turn it off."
                              : webRoom
                                ? "Let this chat search the web and read pages"
                                : `All ${MAX_TOOLS} tool slots are in use. Turn one off first.`;
                            return fitOn("web") ? iconOnlyTitle("Web", t) : t;
                          })()}
                          className={`${composerChipClass(webArmed)} ${fitIconChip("web")}`}
                        >
                          <Globe size={14} className="shrink-0" />
                          <span className={`hidden sm:inline ${fitWords("web")}`}>Web</span>
                        </button>
                      </div>
                      {/* v1.400.0: the right group gives way instead of wrapping
                          whole (it was `shrink-0`): the model chip inside it is the
                          one item that shrinks, its name truncating. On one row it
                          keeps 12px more between itself and the chips on the left,
                          so the two groups still read as two when space is tight. */}
                      <div className="ml-auto flex min-w-0 items-center gap-1 group-data-[fit-row]/fit:pl-3">
                        {/* v1.263.0: the reasoning level, ONLY for a model that offers
                            one (the daemon's catalog says which). A control that does
                            nothing for the picked model is not drawn at all. v1.369.0:
                            the chip and the model menu live in components/chat/ModelMenu,
                            so Build's IJ harness composer draws the same two. */}
                        {reasoningLevelsFor(choice).length > 0 && (
                          <ReasoningChip
                            levels={reasoningLevelsFor(choice)}
                            value={reasoning}
                            def={reasoningDefaultFor(choice)}
                            short={fitOn("short")}
                            disabled={awaiting && sessionId !== null}
                            onChange={(level) => {
                              setReasoning(level);
                              markSetupChanged();
                            }}
                          />
                        )}
                        {/* How hard the model thinks, for a model server that runs
                            each effort as its own model (lib/effortVariants): ONLY
                            when the picked model has more than one, and only where
                            the Reasoning chip above is not drawn. */}
                        {reasoningLevelsFor(choice).length === 0 &&
                          (() => {
                            const g = effortGroupOf(effortValue(choice), models);
                            if (!g || g.variants.length < 2) return null;
                            return (
                              <EffortChip
                                efforts={g.variants.map((x) => x.effort)}
                                value={effortOf(effortValue(choice), models)}
                                disabled={awaiting && sessionId !== null}
                                onChange={(effort) => {
                                  setChoice(withEffort(effortValue(choice), effort, models));
                                  markSetupChanged();
                                }}
                              />
                            );
                          })()}
                        <ModelMenu
                          open={modelMenuOpen}
                          onOpenChange={setModelMenuOpen}
                          choice={choice}
                          models={models}
                          trigger={modelTrigger}
                          onPick={pickModel}
                          foldEfforts
                          oneLocalGroup
                          disabled={awaiting && sessionId !== null}
                          localOnlyLine={localOnly ? LOCAL_ONLY_MODEL_MENU_LINE : null}
                          onMakeDefault={() => void makeDefault()}
                          defaultNote={defaultNote}
                          chatAccounts={chatAccounts}
                          onConnect={openConnect}
                        />
                        {/* Mic — dictate into the composer (daemon-transcribed in the
                            desktop app, Web Speech in a browser). */}
                        <button
                          type="button"
                          onClick={micToggle}
                          disabled={!dictation.supported}
                          aria-pressed={dictation.listening}
                          aria-label={
                            dictation.listening ? "Stop dictation" : "Start dictation"
                          }
                          title={
                            dictation.supported
                              ? dictation.listening
                                ? "Stop dictation"
                                : "Dictate your message"
                              : dictation.reason || "Voice input isn't available here yet"
                          }
                          className={`${COMPOSER_ICON_BUTTON} ${
                            dictation.listening
                              ? "text-tone-danger hover:bg-white/[0.06]"
                              : "text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200"
                          }`}
                        >
                          {dictation.listening && (
                            <span className="pointer-events-none absolute right-1 top-1 h-2 w-2 animate-pulse rounded-full bg-tone-danger" />
                          )}
                          {dictation.supported ? <Mic size={16} /> : <MicOff size={16} />}
                        </button>
                        {/* Send, round and in the accent; while a reply streams the same
                            spot is Stop (v1.326.0). SendArrow subscribes to the box's text
                            (v1.250.0, S-05) so the page never re-renders per keystroke. */}
                        {/* v1.420.0 (C6.4): an @-round in flight shows Stop too. */}
                        {awaiting || (chatBusy && (stream.streaming || panelLive !== null)) ? (
                          <button
                            type="button"
                            onClick={stop}
                            aria-label="Stop"
                            title="Stop this turn"
                            className="ml-auto grid h-[34px] w-[34px] shrink-0 place-items-center rounded-full bg-accent text-ink-950 transition-colors hover:bg-accent-soft focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/50"
                          >
                            <Square size={12} fill="currentColor" aria-hidden />
                          </button>
                        ) : (
                          <SendArrow
                            store={composer}
                            busy={busy}
                            hasAttachments={attachments.length > 0}
                            onSend={send}
                          />
                        )}
                      </div>
                    </div>
                    {/* v1.250.0 (S-05): headless — Voice Chat's auto-send watches
                        the dictated text without the page watching it. */}
                    {/* 37-b: the talk key's listening sends on a pause by the
                        same rule, then its microphone stops (sendOnPause).
                        37-c: never while the talk key is held down (Hold to
                        talk): letting go of it is the send. */}
                    <VoiceAutoSend
                      store={composer}
                      armed={
                        (voiceMode || quickListen.active) &&
                        !quickListen.held &&
                        !busy &&
                        !tts.speaking &&
                        inputFromVoiceRef.current &&
                        !dictation.interim &&
                        !dictation.processing &&
                        !dictation.error
                      }
                      delayMs={dictation.engine === "server" ? 350 : 1500}
                      onSend={sendOnPause}
                    />
                  </div>
                  {/* Under the card, small and muted (v1.326.0): the conversation
                      map, the context gauge, a detected-model offer and the keys. The
                      old footer row (Share, Map, Approvals, Default model) is gone:
                      Share is in the top bar, the rest is in the card. */}
                  {/* 36-a review: in Quick Ask's 480 by 560 window the messages
                      need this row's room (measured by
                      e2e/quick-ask-window.spec.ts): no map there, and the row
                      takes no room at all when nothing is left in it. The
                      demo offer stays: the demo reply's note points at "the
                      button just below the message box" (chat_turn
                      DEMO_NOTE_FIX_CHAT). */}
                  <div
                    data-testid="composer-meta"
                    className={`flex min-h-7 flex-wrap items-center justify-center gap-x-4 gap-y-1 px-3 pt-1.5 text-[12px] text-zinc-500 ${compact ? "empty:hidden" : ""}`}
                  >
                    {/* v1.325.0: the conversation map — every question, one press away.
                        Calm chat W1-3: not on a new chat, where it could only be
                        a disabled button pointing at questions nobody asked. */}
                    {!emptyHero && !compact && (
                    <button
                      type="button"
                      data-testid="open-conversation-map"
                      onClick={() => {
                        // The map and "What is filling this chat" share
                        // one corner: opening one closes the other.
                        setFillingOpen(false);
                        setMapOpen((v) => !v);
                      }}
                      disabled={messages.filter((x) => x.role === "user" && !x.continuation).length < 2}
                      aria-expanded={mapOpen}
                      aria-label="Conversation map"
                      title="Jump to any question in this conversation"
                      className="inline-flex h-6 items-center gap-1.5 rounded-md px-1.5 text-[12px] text-zinc-500 transition-colors hover:bg-white/[0.04] hover:text-zinc-300 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent"
                    >
                      <ListTree size={13} />
                      <span>Map</span>
                    </button>
                    )}
                    {mapOpen && (
                      <div
                        className="fixed bottom-24 right-4 z-50 w-[min(26rem,calc(100vw-2rem))]"
                        style={workspaceOpen && !compact ? { right: `${railW + 16}px` } : undefined}
                      >
                        <ConversationMap
                          messages={messages}
                          onJump={jumpToMessage}
                          onClose={() => setMapOpen(false)}
                        />
                      </div>
                    )}
                    {/* Context headroom (v1.146.0). Deliberately quiet until it
                        matters: nobody needs a gauge at 12% of a 200k window, and
                        a permanent meter is the kind of chrome that gets ignored
                        exactly when it starts mattering. */}
                    <ContextMeter
                      usage={contextUsage}
                      fillingOpen={fillingOpen}
                      onPress={() => {
                        fillingReturnRef.current = null;
                        setMapOpen(false);
                        setFillingOpen((v) => !v);
                      }}
                    />
                    {/* The one list both doors open (the gauge, and the "⋯"
                        menu's row): a fixed panel in the map's corner, so
                        only one of the two is ever open. Read again when a
                        reply ends while it is open. */}
                    {fillingOpen && !surfaceHidden ? (
                      <ChatFilling
                        threadId={threadId}
                        onClose={closeFilling}
                        replyRunning={busy}
                        returnFocusTo={fillingReturnTarget}
                        rightOffsetPx={workspaceOpen && !compact ? railW : undefined}
                      />
                    ) : null}
                    {/* Redesign S9 (Q7): a detected model, one tap — never picked
                        silently. Silent once a real model answers, and absent
                        while the empty state's connect doors make the same offer
                        (one offer on screen at a time). v1.443.0: with "Connect
                        a model" beside it for as long as the demo model is the
                        default, opening the same doors here (the demo reply's
                        note points at it). Reads /health only, never the box. */}
                    {messages.length > 0 && (
                      <DemoConnectChoice
                        onOther={() => {
                          setModelMenuOpen(true);
                        }}
                      />
                    )}
                    {/* 36-a: in Quick Ask's answer window Esc hides the
                        window: it never stops the reply (so no composer
                        line) and never answers a card but the Local only
                        question (lib/dockAsk.escAnswersCard; the others'
                        line names Enter only). */}
                    {(!compact || askInDock) && (
                    <span data-testid="composer-key-hint" className="hidden text-[11px] text-zinc-500/70 sm:inline">
                      {askInDock
                        ? dockAskKeyHint(dockAsks[0].kind, dockAsks[0], {
                            escAnswers: escAnswersCard(dockAsks[0], compact),
                          })
                        : composerKeyHint(busy, !commMeta, atFilesRoot !== null)}
                    </span>
                    )}
                  </div>
                  {/* Calm chat W1-3: under the card on a NEW chat, quietly. The
                      preflight warning, then (v1.310.0: the way forward comes
                      BEFORE the demo prompts, because every chip the offline demo
                      answers gets the same scripted sentence) the connect doors
                      while replies are a demo, then three suggestions and the
                      folded whole-job ideas. Each press only fills the box. */}
                  {emptyHero && (
                    <div data-testid="chat-hero-foot" className="flex flex-col items-center gap-4 px-1 sm:mt-3">
                      {preflightNote}
                      {showConnectDoors && (
                        // v1.314.0: the doors side by side from sm. No box of its
                        // own any more: the composer is the one card on screen.
                        // v1.443.0: the strip's and the model menu's "Connect a
                        // model" bring these into view (HeroConnectAnchor).
                        <HeroConnectAnchor>
                          <p className="mb-2 text-center text-[13px] text-zinc-400">
                            Connect a model for real answers
                          </p>
                          <ConnectDoors layout="row" onChosen={setChosenLabel} />
                        </HeroConnectAnchor>
                      )}
                      {/* v1.353.0 (G35): the press's own words, kept on the
                          home after the doors are gone. One quiet line. */}
                      <ChosenLine label={chosenLabel} />
                      <NewChatSuggestions examples={examples} onPick={prefill} />
                      {/* v1.353.0 (G36): quiet lines, no cards — the machine
                          check while setting up (or a required helper is
                          missing), and once a real model answers, the
                          optional way to connect the apps the user has. */}
                      <MachineLine h={homeReadiness} />
                      {/* v1.449.0 (item 26): once a real model answers and the
                          checklist is still open, ONE quiet line says what to
                          try next (the step the checklist names). */}
                      {healthKnown && !showConnectDoors && <NextStepLine h={homeReadiness} />}
                      {healthKnown && !showConnectDoors && homeReadiness?.appsOpen && homeReadiness.settingUp && (
                        <AppsLine names={marketplaceTeasers.map((c) => c.name)} importOffer />
                      )}
                    </div>
                  )}
                </div>
              </div>
              {/* Calm chat W1-3: the room UNDER the new-chat group (see the top
                  spacer). A little more than above, so the card sits slightly
                  above true centre. */}
              <div
                aria-hidden
                data-testid="chat-hero-spacer-bottom"
                className="min-h-0 shrink-0 basis-0 transition-[flex-grow] duration-300 ease-out motion-reduce:transition-none"
                style={{ flexGrow: emptyHero ? 1.4 : 0 }}
              />
            </section>
          </div>

          {/* Project panel (right): the context spine. Pick a project to scope
              threads, ground replies in its knowledge, and aim the workspace at
              its folder — or just browse to any folder for an ad-hoc workspace.
              The chosen folder rides along as workspace_dir so the chat's
              armed file tools write here and their output surfaces live below. */}
          {/* v1.326.0 (calm chat): a DRAWER opened from the top bar's
              Project button or its "⋯" menu, no longer a permanent column.
              Its contents are unchanged; ProjectDrawer owns the shell (the
              portal, Escape, focus in and back, the phone scrim, the resize
              grip). 36-a: never in Quick Ask's answer window (the drawer
              is the main window's). */}
          {workspaceOpen && !compact && (
            <ProjectDrawer
              width={railW}
              takeFocus={drawerTakeFocus}
              returnFocusTo={drawerReturnTarget}
              onClose={hideProjectPanel}
              onResizeStart={startRailDrag}
              onResizeReset={resetRailW}
            >
              {/* v1.329.0 (calm chat W4 F6): plain sections, not stacked
                  cards. A quiet label and a hairline per section, ghost
                  controls, Files / Knowledge as plain text tabs. Tasks /
                  Board / Media are not repeated here: the top bar holds them
                  (ProjectViewTabs). Parts in components/chat/ProjectPanelParts. */}
              <div data-testid="project-panel-body" className="flex min-h-0 flex-1 flex-col">
                {(working || previewPath) ? (
                  <div className="mb-2 flex shrink-0 items-center justify-between gap-2 border-b hairline pb-2">
                    <button
                      type="button"
                      data-testid="project-panel-back-to-files"
                      onClick={() => {
                        setWorking(null);
                        setPreviewPath(null);
                      }}
                      className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100"
                    >
                      ← Back to {activeProject ? activeProject.name : "files"}
                    </button>
                  </div>
                ) : (
                  <>
                <PanelSection
                  label="Project"
                  testId="project-panel-project"
                  right={
                    activeProject ? (
                      <Link
                        href={`/projects/${encodeURIComponent(activeProject.id)}`}
                        title="Open this project's own page: tasks, board, media and knowledge"
                        className={PANEL_GHOST}
                      >
                        Project page <ExternalLink size={12} />
                      </Link>
                    ) : null
                  }
                >
                  <select
                    aria-label="Project"
                    value={projectId ?? ""}
                    onChange={(e) => chooseProject(e.target.value)}
                    className={PANEL_SELECT}
                  >
                    <option value="">No project (plain chat)</option>
                    {/* Tolerate an open thread's project the list doesn't know. */}
                    {projectId && !projects.some((p) => p.id === projectId) && (
                      <option value={projectId}>(unknown project)</option>
                    )}
                    {projects.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
                  </select>
                  {activeProject &&
                    (activeProject.root_exists === false ? (
                      <p className="mt-1 text-[12px] leading-relaxed text-tone-warn">
                        The project folder is missing, so file tools stay off
                        until it is back. Fix it on the project page.
                      </p>
                    ) : (
                      <p className="mt-1 text-[12px] leading-relaxed text-zinc-500">
                        Replies use this project&apos;s instructions and
                        knowledge. Its chats and runs stay tagged to it.
                      </p>
                    ))}
                  {/* v1.406.0: the memory base this project's chats search
                      first and save to, when a brain profile applies. */}
                  {activeProject && <ChatBrainLine projectId={activeProject.id} />}
                </PanelSection>
                {activeProject && (
                  <PanelTabs
                    label="Project panel views"
                    idPrefix="project-panel-tab"
                    panelId="project-panel-tabpanel"
                    tabs={PROJECT_PANEL_TABS}
                    value={railTab}
                    onSelect={setRailTab}
                  />
                )}
                  </>
                )}
                <div
                  id="project-panel-tabpanel"
                  role={activeProject ? "tabpanel" : undefined}
                  aria-labelledby={activeProject ? `project-panel-tab-${railTab}` : undefined}
                  className="flex min-h-0 flex-1 flex-col pt-3"
                >
                {working ? (
                  <div className="min-h-0 flex-1">
                    <HowWorkedOut key={working.id} mark={working} onClose={() => setWorking(null)} />
                  </div>
                ) : previewPath?.startsWith("microapp://") ? (
                  <div className="min-h-0 flex-1"><DocCanvas key={`${previewNonce}:${previewPath}`} path={previewPath} onClose={() => setPreviewPath(null)} onSendToChat={prefill} /></div>
                ) : previewPath && isCanvasFile(previewPath) && previewAt?.path !== previewPath ? (
                  // Next leaps 34-a: a Word document or a markdown file opens
                  // on the canvas, where a selected part can be changed; a
                  // figure's place (30-a), PDFs and pictures keep the preview.
                  <div className="min-h-0 flex-1">
                    <DocCanvas
                      key={`${previewNonce}:${previewPath}`}
                      path={previewPath}
                      onClose={() => setPreviewPath(null)}
                    />
                  </div>
                ) : previewPath ? (
                  <div className="min-h-0 flex-1">
                    <DocPreview
                      // The nonce remounts the preview after an undo so it
                      // refetches and shows the reverted file (v1.168.0).
                      // v1.549.0: and a new place in the same file opens
                      // there (idea 30-a).
                      key={`${previewNonce}:${previewPath}:${
                        previewAt?.path === previewPath ? placeKey(previewAt.at) : ""
                      }`}
                      path={previewPath}
                      at={previewAt?.path === previewPath ? previewAt.at : undefined}
                      onClose={() => setPreviewPath(null)}
                    />
                  </div>
                ) : activeProject && railTab === "knowledge" ? (
                  <div className="min-h-0 flex-1 overflow-y-auto">
                    <KnowledgePanel key={activeProject.id} projectId={activeProject.id} bare />
                  </div>
                ) : (
                <>
                {/* FILES IN THIS CHAT (v1.153.2 → ArtifactsRail v1.165.0).
                    Every file this conversation made or was given, reachable
                    without a project. Reported problem: a redacted document was
                    announced and the user had nowhere in the app to look. Now a
                    shared component with file-type icons, copy-path, download
                    AND per-item dismiss (the inline block had no dismiss here);
                    since v1.165.0 the backend also reports created_paths from
                    EVERY tool, so repl-made files land here too, not only the
                    document tools' output. */}
                {threadDocs.length > 0 && (
                  <div className="mb-3 shrink-0 border-b hairline pb-3">
                    <ArtifactsRail
                      bare
                      items={threadDocs.map((p) => ({ path: p }))}
                      onPreview={openDocPreview}
                      onDismiss={dismissThreadDoc}
                      cap={MAX_THREAD_DOCS}
                      undoFor={undoForPath}
                      onUndo={undoWrite}
                      onPromote={promoteFileToKnowledge}
                      promoteDisabledReason={
                        projectId ? null : "bind this chat to a project first"
                      }
                      downloadHref={(p) => {
                        const tok = ijToken();
                        // &download=1 forces Content-Disposition: attachment
                        // (v1.166.0) — pdf/images serve INLINE by default now,
                        // and the anchor's own `download` attribute is ignored
                        // cross-origin (:8788 → :8787), so the server flag is
                        // the only thing that makes this a real download.
                        return `${API_BASE}/documents/file?path=${encodeURIComponent(
                          p,
                        )}${tok ? `&token=${encodeURIComponent(tok)}` : ""}&download=1`;
                      }}
                    />
                  </div>
                )}
                <div className="flex min-h-0 flex-1 flex-col">
                {workspaceDir ? (
                  <>
                    {/* The folder, as a plain section. Its actions are ghost
                        buttons; the drawer's own Close replaces the old
                        "Collapse workspace" button. */}
                    <PanelSection
                      label="Folder"
                      testId="project-panel-folder"
                      className="border-b-0 pt-0"
                      right={
                        <>
                          {!projectId && (
                            <button
                              type="button"
                              onClick={() => void promoteFolderToProject()}
                              disabled={promoting}
                              title="Turn this folder into a project: chats here get tagged, grounded and gathered in one place"
                              aria-label="Make this folder a project"
                              className={PANEL_GHOST}
                            >
                              {promoting ? (
                                <Loader2 size={13} className="animate-spin" />
                              ) : (
                                <FolderKanban size={13} />
                              )}
                              Make project
                            </button>
                          )}
                          <button
                            type="button"
                            // v1.443.0: Build › Code's own picker, like the chat's folder chip.
                            onClick={() => void chatFolderPicker.choose()}
                            title="Change folder"
                            aria-label="Change workspace folder"
                            className={PANEL_GHOST}
                          >
                            <FolderPen size={13} /> Change
                          </button>
                          {!phoneDoor && (
                            <button
                              type="button"
                              data-testid="project-panel-terminal"
                              onClick={() => void folderTerminal.open()}
                              disabled={folderTerminal.busy}
                              title="Open a new Build terminal in this folder"
                              aria-label="Open a terminal in this folder"
                              className={PANEL_GHOST}
                            >
                              {folderTerminal.busy ? (
                                <Loader2 size={13} className="animate-spin" />
                              ) : (
                                <SquareTerminal size={13} />
                              )}
                              Terminal
                            </button>
                          )}
                        </>
                      }
                    >
                      <p className="text-[12px] text-zinc-500">
                        Files the chat&apos;s tools create land here.
                      </p>
                      {phoneDoor && (
                        <p data-testid="project-panel-pc-only" className="mt-1 text-[12px] text-zinc-400">
                          Open this on your PC to launch a terminal.
                        </p>
                      )}
                      {folderTerminal.error && (
                        <p role="alert" className="mt-1 text-[12px] text-tone-danger">
                          No terminal opened. {folderTerminal.error}
                        </p>
                      )}
                    </PanelSection>
                    {/* v1.329.0 (calm chat wave 5, G4): the CALM file list,
                        no card, file names in the normal font. Build uses
                        the calm variant too since wave 6 (H2). */}
                    <div className="min-h-0 flex-1">
                      <FilesPanel
                        variant="calm"
                        folder={workspaceDir}
                        onPreview={openDocPreview}
                      />
                    </div>
                  </>
                ) : (
                  // The folder picker is shared with Build (which keeps its
                  // "Open terminal here"); here it is the CALM
                  // picker (v1.329.0: no card, no accent header, quiet
                  // sentence-case labels, hairline inputs, a ghost Go) and
                  // without that action, which never did anything from chat.
                  // Once a folder is picked the Folder section above offers
                  // the working Terminal button. With no folder yet, the
                  // drawer's own Close is the way out. v1.443.0: CHANGING a
                  // folder opens Build › Code's own picker (Change above), and
                  // a pick here goes through the same pickChatFolder.
                  <div className="min-h-0 flex-1">
                    <DirectoryTree
                      variant="calm"
                      selectedPath={workspaceDir}
                      onSelect={pickChatFolder}
                      hideAction
                    />
                  </div>
                )}
                </div>
                </>
                )}
                </div>
              </div>
            </ProjectDrawer>
          )}
        </div>
      </Reveal>

      {/* v1.443.0: the folder picker's in-app tree (a browser, or Windows'
          picker could not open); null while closed. */}
      {chatFolderPicker.dialog}
      {shareOpen && threadId && (
        <ShareChatDialog
          threadId={threadId}
          title={shareTitle}
          onClose={() => setShareOpen(false)}
        />
      )}
      {deliverablesOpen && threadId && (
        <Modal
          label="Deliverables"
          onClose={() => setDeliverablesOpen(false)}
          testId="chat-phone-deliverables-modal"
          className="w-full max-w-lg"
        >
          <div className="flex items-center justify-between border-b border-white/[0.08] px-4 py-3">
            <h2 className="text-sm font-semibold text-zinc-100">Deliverables</h2>
            <button
              type="button"
              onClick={() => setDeliverablesOpen(false)}
              aria-label="Close deliverables"
              className="rounded-lg p-1 text-zinc-400 hover:bg-white/[0.08] hover:text-zinc-100"
            >
              <X size={15} aria-hidden />
            </button>
          </div>
          <div className="space-y-4 overflow-y-auto p-4 text-xs">
            {deliverablesBusy ? (
              <p className="text-zinc-400">Loading deliverables…</p>
            ) : deliverablesErr ? (
              <p role="alert" data-testid="phone-deliverables-error" className="text-tone-danger">
                {deliverablesErr}
              </p>
            ) : deliverablesData ? (
              <>
                {deliverablesData.local_only && (
                  <p
                    role="status"
                    data-testid="phone-deliverables-local-only"
                    className="rounded-lg border border-tone-warn/30 bg-tone-warn/10 px-3 py-2 text-tone-warn"
                  >
                    Local only chat. Files stay on your PC and can&apos;t be downloaded from your phone.
                  </p>
                )}

                {deliverablesData.summary_line && (
                  <p
                    data-testid="phone-deliverables-summary"
                    className={`rounded-lg border px-3 py-2 ${
                      deliverablesData.summary_tone === "warn"
                        ? "border-tone-warn/30 bg-tone-warn/10 text-tone-warn"
                        : "border-white/[0.08] bg-white/[0.03] text-zinc-200"
                    }`}
                  >
                    {deliverablesData.summary_line}
                  </p>
                )}

                {deliverablesData.checks.length > 0 && (
                  <section className="space-y-1.5" data-testid="phone-deliverables-checks">
                    <h3 className="text-[11px] font-medium uppercase tracking-wide text-zinc-400">
                      Checks
                    </h3>
                    <ul className="divide-y divide-white/[0.06] rounded-lg border border-white/[0.08]">
                      {deliverablesData.checks.map((c, idx) => (
                        <li key={c.id || `${c.file}-${idx}`} className="px-3 py-2">
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-medium text-zinc-200">{c.file || c.check || "Check"}</span>
                            <span
                              className={
                                c.result === "failed" || c.result === "look"
                                  ? "text-tone-warn"
                                  : c.result === "passed"
                                    ? "text-tone-success"
                                    : "text-zinc-500"
                              }
                            >
                              {c.result ? (RESULT_WORDS[c.result as CheckedResult] ?? c.result) : ""}
                            </span>
                          </div>
                          {c.detail && <p className="mt-0.5 text-zinc-400">{c.detail}</p>}
                        </li>
                      ))}
                    </ul>
                  </section>
                )}

                {deliverablesData.deliverables.length > 0 && (
                  <section className="space-y-1.5" data-testid="phone-deliverables-items">
                    <h3 className="text-[11px] font-medium uppercase tracking-wide text-zinc-400">
                      Deliverables
                    </h3>
                    <ul className="divide-y divide-white/[0.06] rounded-lg border border-white/[0.08]">
                      {deliverablesData.deliverables.map((d, idx) => (
                        <li
                          key={`${d.name}-${idx}`}
                          className="flex items-center justify-between gap-2 px-3 py-2"
                        >
                          <div className="min-w-0">
                            <p className="truncate font-medium text-zinc-200">{d.name}</p>
                            {(d.kind || d.result) && (
                              <p className="text-[11px] text-zinc-500">
                                {[d.kind, d.result ? (RESULT_WORDS[d.result as CheckedResult] ?? d.result) : ""].filter(Boolean).join(" · ")}
                              </p>
                            )}
                          </div>
                          {d.rel_path && !deliverablesData.local_only && (
                            <a
                              href={phoneDeliverableDownloadUrl(threadId, d.rel_path, true)}
                              download
                              data-testid={`phone-deliverable-download-${idx}`}
                              className="btn-ghost btn-sm inline-flex shrink-0 items-center gap-1"
                            >
                              <Download size={12} aria-hidden />
                              Download
                            </a>
                          )}
                        </li>
                      ))}
                    </ul>
                  </section>
                )}

                {deliverablesData.workspace_files.length > 0 && (
                  <section className="space-y-1.5" data-testid="phone-deliverables-files">
                    <h3 className="text-[11px] font-medium uppercase tracking-wide text-zinc-400">
                      Workspace files
                    </h3>
                    <ul className="divide-y divide-white/[0.06] rounded-lg border border-white/[0.08]">
                      {deliverablesData.workspace_files.map((f, idx) => {
                        const rawBytes = f.size_bytes ?? f.size;
                        const sizeLabel =
                          typeof rawBytes === "number" && Number.isFinite(rawBytes)
                            ? rawBytes >= 1024 * 1024
                              ? `${(rawBytes / (1024 * 1024)).toFixed(1)} MB`
                              : rawBytes >= 1024
                                ? `${(rawBytes / 1024).toFixed(1)} KB`
                                : `${rawBytes} B`
                            : "";
                        return (
                          <li
                            key={f.rel_path || `${f.name}-${idx}`}
                            className="flex items-center justify-between gap-2 px-3 py-2"
                          >
                            <div className="min-w-0">
                              <span className="block truncate text-zinc-200" title={f.rel_path}>
                                {f.rel_path || f.name}
                              </span>
                              {sizeLabel && (
                                <span
                                  data-testid={`phone-workspace-file-size-${idx}`}
                                  className="text-[11px] text-zinc-500"
                                >
                                  {sizeLabel}
                                </span>
                              )}
                            </div>
                            {f.rel_path && !deliverablesData.local_only && (
                              <a
                                href={phoneDeliverableDownloadUrl(threadId, f.rel_path, true)}
                                download
                                data-testid={`phone-workspace-file-download-${idx}`}
                                className="btn-ghost btn-sm inline-flex shrink-0 items-center gap-1"
                              >
                                <Download size={12} aria-hidden />
                                Download
                              </a>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  </section>
                )}

                {deliverablesData.truncated && (
                  <p
                    data-testid="phone-deliverables-truncated"
                    className="text-[11px] text-zinc-500"
                  >
                    Showing the newest files only. Open this chat on your PC to see every file.
                  </p>
                )}

                {!deliverablesData.summary_line &&
                  deliverablesData.checks.length === 0 &&
                  deliverablesData.deliverables.length === 0 &&
                  deliverablesData.workspace_files.length === 0 && (
                    <p data-testid="phone-deliverables-empty" className="text-zinc-500">
                      No deliverables or checked files recorded for this chat yet.
                    </p>
                  )}
              </>
            ) : null}
          </div>
        </Modal>
      )}
      {/* v1.328.0 (calm chat W3-3): the chat is still working. The dialog
          lists what would stop; confirming re-sends the archive with
          {stop: true}, the same stop the Stop button sends. */}
      {/* Next leaps 41-c: what "Send to <computer>" sends, before it goes. */}
      {sendTo && (
        <Modal
          label={cardTitle(sendTo.peer)}
          onClose={() => setSendTo(null)}
          className="w-full max-w-md"
          z={50}
        >
          <SendToComputer
            inModal
            peer={sendTo.peer}
            threadId={threadId ?? ""}
            onClose={() => setSendTo(null)}
            onSent={(words) => {
              // Words of a send that lands after the chat was left belong to
              // that chat, not the one shown now. `sendTo` is THIS card's,
              // from the render the Send was pressed in (SendToComputer's
              // send runs that render's onSent), never a card opened since.
              if (sendTo.gen === convGenRef.current) setSentWords(words);
            }}
          />
        </Modal>
      )}
      {sentWords && !sendTo && (
        <p role="status" data-testid="send-to-sent" className="sr-only">
          {sentWords}
        </p>
      )}
      {archiveAsk && (
        <ArchiveChatDialog
          title={archiveAsk.title}
          running={archiveAsk.running}
          busy={archiveBusy}
          error={archiveError}
          onConfirm={(stop) => void archiveThread(archiveAsk.id, stop)}
          onClose={() => {
            setArchiveAsk(null);
            setArchiveError(null);
          }}
        />
      )}
    </PageShell>
    </MemoryUsedHidden.Provider>
  );
}

/**
 * THE CHAT PAGE (`/` and `/chat`). v1.406.0 (part 1): one switch at its top
 * reads Chat | Code — the chat (above, unchanged) and the coding sessions
 * (components/harness/CodeView, what was Build's second view). The address
 * carries the view (`/chat?view=code&session=<id>`, lib/chatSurface).
 */
export default function ChatPage() {
  return <ChatCodeSurface renderChat={(hidden) => <ChatConversation surfaceHidden={hidden} />} />;
}
