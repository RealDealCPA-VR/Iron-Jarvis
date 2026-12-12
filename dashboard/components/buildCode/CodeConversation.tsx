"use client";

/**
 * The conversation of one Build Code view session (v1.409.0), drawn from the
 * folded events (lib/buildApp.foldConversation) with the chat's own pieces:
 * Markdown for the replies, the work rows (components/chat/WorkLine) that
 * open to a step's input and output, the inline diff (DiffView's body) for a
 * change, Open in VS Code / Cursor beside a file step, the plan checklist,
 * and the thinking disclosure. Nothing here talks to Iron Jarvis.
 */

import { memo, useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import {
  Bot,
  Check,
  Copy,
  RotateCcw,
  CheckSquare,
  FileText,
  FilePen,
  FilePlus,
  Globe,
  ListTodo,
  MoreHorizontal,
  Plug,
  Search,
  SquareTerminal,
  TriangleAlert,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import { Markdown, MemoMarkdown } from "@/components/Markdown";
import { MediaGroup } from "@/components/MediaLightbox";
import { settledSplit } from "@/lib/streamSplit";
import { StepDetailPanel, WorkRow } from "@/components/chat/WorkLine";
import { ThinkingDisclosure } from "@/components/chat/ThinkingDisclosure";
import { PlanChecklist } from "@/components/chat/PlanChecklist";
import { DiffBody } from "@/components/chat/DiffView";
import { StepOpenInEditor } from "@/components/harness/OpenInEditor";
import { resolveInFolder } from "@/lib/codeEditor";
import { friendlyModelName } from "@/lib/friendlyModelName";
import { CliSignInPress } from "@/components/connections/CliSignInPress";
import { HARNESS_REPLY_PROSE, HARNESS_USER_BUBBLE } from "@/components/harness/harnessLook";
import { SentAttachments } from "@/components/harness/HarnessAttachments";
import { SentComments } from "@/components/harness/CommentChips";
import { REPLY_ACTION_BTN } from "@/components/chat/replyActions";
import { ConfirmButton } from "@/components/ui";
import { MENU_BUTTON_HOVER_FADE, useMenuClose } from "@/components/buildCode/useMenuClose";
import { HandoffRow } from "@/components/buildCode/ToolSwitch";
import { ProofLine, type ProofActions } from "@/components/buildCode/ProofLine";
import { ReplyPictures } from "@/components/harness/ReplyPictures";
import { isShowMeOnly } from "@/lib/replyPictures";
import { CiLine } from "@/components/buildCode/CiLine";
import { CodeCouncilCard } from "@/components/council/CodeCouncil";
import { ciOfferLive, type CiActions } from "@/lib/buildCodeCi";
import {
  CONTINUE_ON_ANOTHER_TOOL,
  CONTINUE_ON_ANOTHER_TOOL_TITLE,
  rowToolOf,
  severalToolsWrote,
} from "@/lib/buildAppSwitch";
import {
  BRANCH_FROM_HERE,
  BRANCH_FROM_HERE_TITLE,
  MESSAGE_MENU_LABEL,
  FILES_BACK_TITLE,
  FILES_BACK_TO_HERE,
  REWIND_ASK_TITLE,
  REWIND_CONFIRM,
  REWIND_TO_HERE,
  REWIND_TO_HERE_ASK,
  REWIND_TO_HERE_TITLE,
  type BranchFacts,
} from "@/lib/buildAppBranch";
import {
  CANCEL_WAIT,
  CANCEL_WAIT_TITLE,
  CONTINUE_CUT,
  CONTINUE_CUT_TITLE,
  canMoveAccounts,
  carryLineWords,
  cutWords,
  waitWords,
  type CutFacts,
  type WaitFacts,
} from "@/lib/buildCodeCarry";
import {
  CONTINUE_ON_ANOTHER,
  TRY_ACCOUNTS_LEAD,
  tryAccountWords,
  type TryChoice,
  doneWords,
  signInProvider,
  planChecklistSteps,
  receiptLine,
  receiptOutcome,
  RECEIPT_OUTCOME_WORDS,
  codeReceiptWhere,
  resolvedWords,
  steerWords,
  toolLabel,
  usageWords,
  helperStepsWords,
  helperSummary,
  showAllWords,
  STEP_STOPPED_WORDS,
  toolStepWords,
  type ItemText,
  type ConvItem,
  type ToolKind,
  type ToolEvent,
} from "@/lib/buildApp";

const TOOL_ICON: Record<ToolKind, LucideIcon> = {
  read: FileText,
  edit: FilePen,
  write: FilePlus,
  command: SquareTerminal,
  search: Search,
  web: Globe,
  mcp: Plug,
  task: Bot,
  todo: ListTodo,
  other: Wrench,
};

/** v1.439.0: the copy icon's own name (its tooltip and accessible name). */
export const COPY_REPLY_LABEL = "Copy reply";
/** v1.439.0: said for a moment after the reply went to the clipboard. */
export const COPIED_WORDS = "Copied";
/** v1.439.0: said when nothing could take the text. */
export const COPY_FAILED_WORDS = "Couldn't copy";
/** v1.439.0: how long "Copied" stays. */
export const COPIED_MS = 1500;

/** v1.441.0 (review D4): what "Copy reply" copies — the WHOLE reply, every
 *  finished text of the turn from the user's message to the next one (a
 *  reply with tool steps between its words used to copy one piece), keyed by
 *  the LAST finished text of that turn: the one row that shows the button.
 *  A message Iron Jarvis sent by itself to carry the reply on is not a new
 *  turn. Steps' own words, thinking and notes are not the reply. Only the
 *  conversation's top-level rows are read (a helper's text is its own). */
export function replyCopyTexts(items: readonly ConvItem[]): Map<string, string> {
  const out = new Map<string, string>();
  let parts: string[] = [];
  let lastKey = "";
  const close = () => {
    if (lastKey && parts.length) out.set(lastKey, parts.join("\n\n"));
    parts = [];
    lastKey = "";
  };
  for (const it of items) {
    if (it.kind === "user" && !it.carry) {
      close();
      continue;
    }
    if (it.kind === "text" && it.done && it.text.trim()) {
      parts.push(it.text.trim());
      lastKey = it.key;
    }
  }
  close();
  return out;
}

/** v1.473.0: the rows that end a reply and so carry its Copy press — the
 *  same walk as `replyCopyTexts`, without joining any text (that ran over
 *  every past reply on every streamed frame; the text is now joined only
 *  when Copy is pressed). */
export function replyEndKeys(items: readonly ConvItem[]): Set<string> {
  const out = new Set<string>();
  let lastKey = "";
  for (const it of items) {
    if (it.kind === "user" && !it.carry) {
      if (lastKey) out.add(lastKey);
      lastKey = "";
      continue;
    }
    if (it.kind === "text" && it.done && it.text.trim()) lastKey = it.key;
  }
  if (lastKey) out.add(lastKey);
  return out;
}

/** v1.439.0: a quiet copy icon under a finished reply — shown on hover and
 *  keyboard focus, always on a touch screen. It copies the reply's text as
 *  plain text through the app's own copy path (copyPlain: the desktop
 *  bridge first, then the browser's clipboard) and says "Copied". */
function ReplyCopy({ getText }: { getText: () => string }) {
  const [said, setSaid] = useState<"" | "copied" | "failed">("");
  const timer = useRef<number | null>(null);
  useEffect(
    () => () => {
      if (timer.current !== null) window.clearTimeout(timer.current);
    },
    [],
  );
  const copy = async () => {
    let outcome: "copied" | "unavailable" = "unavailable";
    try {
      const { copyPlain } = await import("@/components/settings/MaintenanceTools");
      outcome = await copyPlain(getText());
    } catch {
      outcome = "unavailable";
    }
    setSaid(outcome === "copied" ? "copied" : "failed");
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setSaid(""), COPIED_MS);
  };
  return (
    <div
      data-testid="code-reply-actions"
      className={`-ml-1.5 mt-1 flex items-center gap-1 text-zinc-500 ${
        said
          ? ""
          : "opacity-0 transition-opacity focus-within:opacity-100 group-hover/reply:opacity-100 [@media(hover:none)]:opacity-100"
      }`}
    >
      <button
        type="button"
        data-testid="code-reply-copy"
        title={COPY_REPLY_LABEL}
        aria-label={COPY_REPLY_LABEL}
        onClick={() => void copy()}
        className={REPLY_ACTION_BTN}
      >
        {said === "copied" ? <Check size={13} className="text-tone-success" /> : <Copy size={13} />}
      </button>
      <span role="status" data-testid="code-reply-copied" className="text-[11px] text-zinc-500">
        {said === "copied" ? COPIED_WORDS : said === "failed" ? COPY_FAILED_WORDS : ""}
      </span>
    </div>
  );
}

/** How many times a row drew (tests count these; never read by the app). */
export const codeRowDraws = { items: 0, tools: 0 };

/** v1.418.0 (C4.4): read one step's whole text back from the session's
 *  record (BuildCodeView supplies it: `GET …/events/{item}`). */
export type ExpandStep = (item: string) => Promise<ItemText | null>;

/** v1.441.0: what the user's own messages offer (BuildCodeView supplies it
 *  from the view's `branch`; absent = an older Iron Jarvis, nothing shown). */
export interface MessageActions {
  facts: BranchFacts;
  /** A reply runs (or a press is out): the menu's actions are refused. */
  busy: boolean;
  onBranch: (at: string) => void;
  onRewind: (at: string) => void | Promise<void>;
  /** v1.543.0: open the rewind preview for a message whose checkpoint of the
   *  folder is kept (absent = an older caller: the two-press rewind only). */
  onRewindAsk?: (at: string) => void;
}

/** The message menu's width (`w-48`) and a small margin, in pixels. */
const MESSAGE_MENU_ROOM = 200;

/** v1.543.0: is there room for the message menu to open LEFTWARD from its
 *  button (its right edge on the button's right edge) inside the message's own
 *  row? No measurement (no layout yet) answers no: rightward is never cut by
 *  the conversation's left edge. */
export function menuFitsLeftward(button: HTMLElement | null): boolean {
  if (!button) return false;
  const row = button.closest('[data-testid="code-user"]');
  if (!row) return false;
  return button.getBoundingClientRect().right - row.getBoundingClientRect().left >= MESSAGE_MENU_ROOM;
}

/** v1.441.0: the ⋯ beside one of the user's own messages — Branch from here,
 *  Rewind to here (two presses). Only what the tool can do is listed. */
function MessageMenu({ at, actions }: { at: string; actions: MessageActions }) {
  const [open, setOpen] = useState(false);
  // v1.543.0: the menu opens toward the room it has. Beside a WIDE message the
  // ⋯ sits at the conversation's left edge, and a menu opening leftward was
  // cut there ("…rom here"); it then opens rightward, over the message.
  const [leftward, setLeftward] = useState(false);
  const box = useRef<HTMLDivElement | null>(null);
  const button = useRef<HTMLButtonElement | null>(null);
  const close = useCallback(() => setOpen(false), []);
  // v1.441.0 (integration I6): Escape and a press outside close it.
  useMenuClose(open, box, close, button);
  const toggle = () => {
    if (!open) setLeftward(menuFitsLeftward(button.current));
    setOpen((v) => !v);
  };
  const { facts, busy } = actions;
  // v1.543.0: a message can offer the conversation's actions (`at`), its
  // files' (`filesAt`), or both.
  const conv = facts.at.has(at);
  const files = facts.filesAt.has(at) && Boolean(actions.onRewindAsk);
  const canBranch = facts.forkAt && conv;
  const canRewind = facts.rewind && conv;
  if (!canBranch && !canRewind && !files) return null;
  return (
    <div ref={box} className="relative">
      <button
        ref={button}
        type="button"
        aria-label={MESSAGE_MENU_LABEL}
        aria-haspopup="menu"
        aria-expanded={open}
        data-testid="code-user-more"
        onClick={toggle}
        className={`grid h-6 w-6 place-items-center rounded-md text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-200 ${
          open ? "" : `${MENU_BUTTON_HOVER_FADE} [@media(hover:hover)]:group-hover/user:opacity-100`
        } focus-visible:opacity-100`}
      >
        <MoreHorizontal size={13} />
      </button>
      {open ? (
        <div
          role="menu"
          data-testid="code-user-menu"
          data-opens={leftward ? "left" : "right"}
          className={`absolute top-full z-20 w-48 rounded-xl bg-ink-800 p-1 shadow-card ${
            leftward ? "right-0" : "left-0"
          }`}
        >
          {canBranch ? (
            <button
              type="button"
              role="menuitem"
              data-testid="code-user-branch"
              disabled={busy}
              title={busy ? "A reply is running: wait until it ends" : BRANCH_FROM_HERE_TITLE}
              onClick={() => {
                setOpen(false);
                actions.onBranch(at);
              }}
              className="flex w-full rounded-lg px-2.5 py-1.5 text-left text-[13px] text-zinc-300 hover:bg-white/[0.06] disabled:opacity-50"
            >
              {BRANCH_FROM_HERE}
            </button>
          ) : null}
          {files ? (
            // v1.543.0: the preview is this action's second press.
            <button
              type="button"
              role="menuitem"
              data-testid="code-user-rewind-ask"
              disabled={busy}
              title={busy ? "A reply is running: wait until it ends" : canRewind ? REWIND_ASK_TITLE : FILES_BACK_TITLE}
              onClick={() => {
                setOpen(false);
                actions.onRewindAsk?.(at);
              }}
              className="flex w-full rounded-lg px-2.5 py-1.5 text-left text-[13px] text-zinc-300 hover:bg-white/[0.06] disabled:opacity-50"
            >
              {canRewind ? REWIND_TO_HERE_ASK : FILES_BACK_TO_HERE}
            </button>
          ) : canRewind ? (
            <div role="menuitem" data-testid="code-user-rewind">
              <ConfirmButton
                label={REWIND_TO_HERE}
                confirmLabel={REWIND_CONFIRM}
                title={busy ? "A reply is running: wait until it ends" : REWIND_TO_HERE_TITLE}
                className="w-full justify-start"
                onConfirm={async () => {
                  if (busy) return;
                  setOpen(false);
                  await actions.onRewind(at);
                }}
              />
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

const ToolStep = memo(function ToolStep({
  tool,
  folder,
  kids,
  onExpand,
  toolName = "",
}: {
  tool: ToolEvent;
  folder: string;
  /** v1.418.0 (C4.2): what ran inside a helper step. */
  kids?: readonly ConvItem[];
  onExpand?: ExpandStep;
  toolName?: string;
}) {
  codeRowDraws.tools += 1;
  const [open, setOpen] = useState(false);
  const [full, setFull] = useState<ItemText | null>(null);
  const [reading, setReading] = useState(false);
  const [readFailed, setReadFailed] = useState(false);
  const panelId = useId();
  const hasKids = !!kids && kids.length > 0;
  const hasDetail = !!(tool.input || tool.output) || hasKids;
  // Inside the session's folder only (never a share, never `..` out of it).
  const path = tool.path && folder ? resolveInFolder(folder, tool.path, { confine: true }) : null;
  const helper = hasKids ? helperSummary(kids) : null;
  const words = toolStepWords(tool);
  // v1.418.0 (C4.4): a title the tool's own description had to cut says so.
  const cut = words.endsWith("…");
  const meta: ReactNode[] = [];
  if (helper && helper.steps > 0) {
    meta.push(
      <span key="steps" data-testid="code-helper-count" className="shrink-0 text-zinc-600">
        · {helperStepsWords(helper.steps)}
      </span>,
    );
  }
  if (tool.status === "stopped") {
    // v1.427.2: the tool stopped before this step finished (never a spinner).
    meta.push(
      <span key="stopped" data-testid="code-tool-stopped" className="shrink-0 text-zinc-600">
        · {STEP_STOPPED_WORDS}
      </span>,
    );
  }
  if (tool.partial && tool.status === "running" && tool.inputChars) {
    meta.push(
      <span key="partial" data-testid="code-tool-partial" className="shrink-0 text-zinc-600">
        · {tool.inputChars.toLocaleString("en-US")} characters so far
      </span>,
    );
  }
  const expand = async () => {
    if (!onExpand || reading) return;
    setReading(true);
    setReadFailed(false);
    try {
      const got = await onExpand(tool.item);
      if (got) setFull(got);
      else setReadFailed(true);
    } catch {
      setReadFailed(true);
    } finally {
      setReading(false);
    }
  };
  return (
    <div
      data-testid="code-tool"
      data-kind={tool.kind}
      data-status={tool.status}
      data-partial={tool.partial ? "true" : undefined}
      className="group/step min-w-0"
    >
      <div className="flex min-w-0 items-center gap-1">
        <div className="min-w-0 flex-1">
          <WorkRow
            icon={TOOL_ICON[tool.kind]}
            title={words}
            running={tool.status === "running"}
            failed={tool.status === "failed"}
            titleTitle={cut ? `${tool.name || "The tool"}'s own description, cut short` : tool.name || undefined}
            meta={meta.length ? meta : undefined}
            expand={hasDetail ? { open, onToggle: () => setOpen((v) => !v), controls: panelId } : null}
          />
        </div>
        {path && tool.status !== "running" && (tool.kind === "edit" || tool.kind === "write" || tool.kind === "read") ? (
          <StepOpenInEditor path={path} line={tool.line} />
        ) : null}
      </div>
      {tool.subtitle ? (
        // v1.418.0 (C4.4): the command itself, under the tool's description.
        <p
          data-testid="code-tool-subtitle"
          title={tool.subtitle}
          className="ml-[22px] min-w-0 truncate font-mono text-[12px] leading-5 text-zinc-600"
        >
          {tool.subtitle}
        </p>
      ) : null}
      {helper && !open && helper.finalText ? (
        // v1.418.0 (C4.2): a folded helper says what it answered.
        <p data-testid="code-helper-final" className="ml-[22px] line-clamp-2 min-w-0 text-[12px] leading-5 text-zinc-500">
          {helper.finalText}
        </p>
      ) : null}
      {open && hasKids ? (
        <div
          data-testid="code-helper-children"
          className="ml-[7px] mt-1 grid min-w-0 gap-2 border-l border-white/[0.08] pl-3"
        >
          {/* A helper's rows have no Copy reply (v1.441.0, review D4): its words
              are the helper's, not the reply. */}
          {kids!.map((child) => (
            <Item key={child.key} item={child} folder={folder} press={null} toolName={toolName} onExpand={onExpand} />
          ))}
        </div>
      ) : null}
      {open && (tool.input || tool.output) ? (
        <StepDetailPanel
          id={panelId}
          name={tool.kind === "command" ? "shell" : tool.name}
          detail={{ input: full?.input || tool.input, output: full?.output || tool.output }}
        />
      ) : null}
      {open && tool.more && onExpand && !full ? (
        // v1.418.0 (C4.4): the screen got the first part; the record keeps more.
        <div className="ml-[22px] flex items-center gap-2 text-[12px] text-zinc-500">
          <button
            type="button"
            data-testid="code-tool-show-all"
            disabled={reading}
            onClick={() => void expand()}
            className="rounded-sm underline-offset-2 transition-colors hover:text-zinc-300 hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:opacity-60 motion-reduce:transition-none"
          >
            {reading ? "Reading…" : showAllWords(tool)}
          </button>
          {readFailed ? (
            <span data-testid="code-tool-show-all-failed" role="status">
              The rest could not be read.
            </span>
          ) : null}
        </div>
      ) : null}
      {tool.diff ? (
        <div data-testid="code-tool-diff" className="ml-[22px] mt-1 max-h-80 overflow-auto rounded-md">
          <DiffBody change={{ path: tool.path || "file", status: "modified", added: null, removed: null, diff: tool.diff }} />
        </div>
      ) : null}
    </div>
  );
});

/** What the newest failure can offer (only the newest: older ones are
 *  history). */
interface FailurePresses {
  tool: string;
  onContinueOn?: () => void;
  continuing?: boolean;
  /** v1.427.3: after Continue on another account found none free, the
   *  accounts the user may still try (Iron-Proxy parked them for a limit). */
  tryChoices?: readonly TryChoice[];
  onTryAccount?: (id: string) => void;
  /** v1.417.0 (C4.9): send the reply's message again (same words, same
   *  files) — the failure's own words say "Press Retry". */
  onRetry?: () => void;
  /** v1.422.0 (B3): the reply was cut off by a restart and not carried on
   *  by itself — Continue sends the hidden carry-on (in place of Retry). */
  cut?: CutFacts | null;
  onContinueCut?: () => void;
  continuingCut?: boolean;
  /** v1.422.0 (B5): the limit card waits for its account by itself (until
   *  when, with Cancel), and its own note. */
  wait?: WaitFacts | null;
  onCancelWait?: () => void;
  limitNote?: string;
  /** v1.545.0: open the session's list of coding tools (absent = this
   *  session cannot switch its tool: no press). It switches nothing itself. */
  onAnotherTool?: () => void;
}

/** v1.417.0 (C4.9): who answered, for the receipt (the session row's own
 *  model and account name when a turn's events named no model).
 *  v1.545.0: the facts of the TOOL that wrote the turn. For a turn another
 *  tool wrote, the session's model and account are not its own: left out. */
interface ReceiptFacts {
  model: string;
  account: string;
  /** v1.455.0 (Wave F, item 18): where it ran ("cloud"), "" = not known. */
  where?: string;
  /** v1.545.0: the tool's name, said on the line only in a conversation more
   *  than one coding tool wrote ("" = not said). */
  toolName?: string;
}

/** v1.472.0: a reply still being written. Everything before its last blank
 *  line outside a code fence is settled and parsed once (MemoMarkdown); only
 *  the tail is parsed again as words arrive — the whole reply used to be
 *  parsed again on every frame. The chat's StreamingText and the mission
 *  report's LiveMarkdown split the same way (lib/streamSplit). One picture
 *  group for both parts, so the lightbox walks the whole reply. */
function LiveReplyText({ content }: { content: string }) {
  const cut = settledSplit(content);
  return (
    <MediaGroup>
      {cut > 0 && <MemoMarkdown content={content.slice(0, cut)} />}
      <Markdown content={cut > 0 ? content.slice(cut) : content} />
    </MediaGroup>
  );
}

// A row draws again only when ITS item changed (the fold keeps unchanged
// items' objects — lib/buildApp reuseItems) or its press did.
const Item = memo(function Item({
  item,
  folder,
  press,
  toolName,
  facts,
  onExpand,
  copy,
  actions,
  proofActions,
  newestAsk = false,
  checkingNow = true,
  ciActions,
  ciLive = false,
  councilSession = "",
  councilBusy = false,
  picturesSession = "",
  picturesBusy = false,
  picturesArchived = false,
  picturesNewest = false,
}: {
  item: ConvItem;
  folder: string;
  press: FailurePresses | null;
  toolName: string;
  facts?: ReceiptFacts;
  onExpand?: ExpandStep;
  /** v1.441.0 (review D4): the whole reply this row ends (absent = no Copy
   *  here). v1.473.0: joined only when Copy is pressed. */
  copy?: (key: string) => string;
  /** v1.441.0: only on a user message the tool can branch or rewind from. */
  actions?: MessageActions;
  /** 22-a: on a check's row — what it may press, and whether its card is the
   *  newest one asked. */
  proofActions?: ProofActions | null;
  newestAsk?: boolean;
  checkingNow?: boolean;
  /** 22-c: on a pull-request watch line — Fix it and the ask-once card, and
   *  whether this line's offer is still worth a press. */
  ciActions?: CiActions | null;
  ciLive?: boolean;
  /** Next leaps 23-c: on a council's row — the session it was asked from
   *  (its Keep goes there), and whether that session's tool works now. */
  councilSession?: string;
  councilBusy?: boolean;
  /** 27-c (R5.18): on a reply's pictures row — the session ("" = none
   *  drawn), whether a reply runs, whether it is archived, and whether this
   *  is the NEWEST reply's row (Show me is offered only there). Scalars, so
   *  an unchanged row is not drawn again. */
  picturesSession?: string;
  picturesBusy?: boolean;
  picturesArchived?: boolean;
  picturesNewest?: boolean;
}) {
  codeRowDraws.items += 1;
  switch (item.kind) {
    case "user":
      if (item.carry) {
        // v1.422.0: a message Iron Jarvis sent BY ITSELF to carry the reply
        // on — one quiet line, never the user's bubble (its words are the
        // app's, written for the tool).
        return (
          <p data-testid="code-carry" data-why={item.carry.why} className="flex items-center gap-2 text-[12px] text-zinc-500">
            <RotateCcw size={13} aria-hidden="true" className="shrink-0" />
            <span className="min-w-0">{carryLineWords(item.carry)}</span>
          </p>
        );
      }
      // v1.412.0: the pictures a message carried, as thumbnails (the chat's
      // own SentAttachments); other files by name. A picture alone is a
      // message (no empty bubble).
      return (
        <div data-testid="code-user" className="group/user flex flex-col items-end gap-1.5">
          <div className="flex max-w-full items-start justify-end gap-1">
            {actions && item.at ? <MessageMenu at={item.at} actions={actions} /> : null}
            {item.text.trim() ? <div className={HARNESS_USER_BUBBLE}>{item.text}</div> : null}
          </div>
          {item.files.length ? <SentAttachments paths={item.files} /> : null}
          {/* v1.544.0: the comments on changed code it carried (read only). */}
          <SentComments comments={item.comments} />
        </div>
      );
    case "steer":
      // v1.412.0: a note typed while the tool worked, where it was sent.
      return (
        <div data-testid="code-steer" data-state={item.state} className="flex flex-col items-end gap-1">
          <div className={`${HARNESS_USER_BUBBLE} opacity-90`}>
            <span className="mr-1.5 text-[11px] uppercase tracking-wide text-zinc-400">Note</span>
            {item.text}
          </div>
          {item.files.length ? <SentAttachments paths={item.files} /> : null}
          <p data-testid="code-steer-state" className={`text-[11px] ${item.state === "returned" ? "text-tone-warn" : "text-zinc-500"}`}>
            {steerWords(item.state, item.how, toolName)}
          </p>
        </div>
      );
    case "text":
      return (
        <div className="group/reply">
          <div data-testid="code-text" data-done={item.done ? "true" : "false"} className={HARNESS_REPLY_PROSE}>
            {item.done ? <MemoMarkdown content={item.text} /> : <LiveReplyText content={item.text} />}
          </div>
          {item.done && copy ? <ReplyCopy getText={() => copy(item.key)} /> : null}
        </div>
      );
    case "thinking":
      return (
        <div data-testid="code-thinking">
          <ThinkingDisclosure text={item.text} live={item.live} seconds={item.seconds} />
        </div>
      );
    case "tool":
      return <ToolStep tool={item.tool} folder={folder} kids={item.children} onExpand={onExpand} toolName={toolName} />;
    case "plan":
      return (
        <div data-testid="code-plan">
          <PlanChecklist plan={{ steps: planChecklistSteps(item.steps), total: item.steps.length }} />
        </div>
      );
    case "resolved":
      return (
        <p data-testid="code-resolved" data-decision={item.decision} className="flex items-center gap-2 text-[12px] text-zinc-500">
          <CheckSquare size={13} aria-hidden="true" className="shrink-0" />
          <span className="min-w-0 truncate">
            {resolvedWords(item.decision, item.question)}
            {item.about ? `: ${item.about}` : ""}
          </span>
        </p>
      );
    case "notice":
      // 22-c (R4.10): a line of Iron Jarvis's watch of the pull request.
      if (item.ci) return <CiLine text={item.text} mark={item.ci} live={ciLive} actions={ciActions} />;
      return (
        <p data-testid="code-notice" data-switch={item.switch ? "true" : undefined} className="text-[12px] text-zinc-500">
          {item.text}
        </p>
      );
    case "pictures":
      // 27-c (R5.18): Iron Jarvis's own before and after pictures of the
      // folder's page around the reply above (the same row as Chat › Code's).
      return picturesSession ? (
        <ReplyPictures
          app
          raw={item.evidence}
          threadId={picturesSession}
          turnId={item.forTurn}
          busy={picturesBusy}
          archived={picturesArchived}
          newest={picturesNewest}
        />
      ) : null;
    case "proof":
      // 22-a (R1.9): Iron Jarvis's own check of the reply above.
      return <ProofLine proof={item.proof} newestAsk={newestAsk} checkingNow={checkingNow} actions={proofActions} />;
    case "council":
      // Next leaps 23-c: the council asked from this session's ⋯ menu — the
      // same card as Chat › Code's.
      return councilSession ? (
        <CodeCouncilCard
          sessionId={councilSession}
          thread={item.thread}
          turn={item.turn}
          task={item.task}
          sessionBusy={councilBusy}
        />
      ) : null;
    case "handoff":
      // v1.545.0: the summary the tool was given with this message (folded).
      return <HandoffRow toLabel={toolLabel(item.to)} resumes={item.resumes} text={item.text} note={item.note} />;
    case "error":
      return (
        <div data-testid="code-error" data-fix-kind={item.fixKind} role="alert" className="text-[13px]" title={item.technical || undefined}>
          <p className="text-tone-danger">{item.title}</p>
          {item.fix ? <p className="text-zinc-400">{item.fix}</p> : null}
          {press && item.fixKind === "account_limit" && press.wait ? (
            // v1.422.0 (B5): it waits (or looks for another account of the
            // group) and carries on BY ITSELF — said, with until when.
            <p data-testid="code-limit-waiting" role="status" className="mt-1 flex flex-wrap items-center gap-x-2 text-zinc-300">
              <span>{waitWords(press.wait)}</span>
              {press.onCancelWait ? (
                <button
                  type="button"
                  data-testid="code-wait-cancel"
                  onClick={press.onCancelWait}
                  title={CANCEL_WAIT_TITLE}
                  className="inline-flex h-7 items-center rounded-lg px-2 text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.06]"
                >
                  {CANCEL_WAIT}
                </button>
              ) : null}
            </p>
          ) : null}
          {press && item.fixKind === "account_limit" && press.limitNote ? (
            <p data-testid="code-limit-note" className="mt-1 text-zinc-400">
              {press.limitNote}
            </p>
          ) : null}
          {press && item.fixKind === "account_limit" && press.onContinueOn && canMoveAccounts(press.tool) ? (
            <button
              type="button"
              data-testid="code-continue-on"
              disabled={press.continuing}
              onClick={press.onContinueOn}
              className="mt-1 inline-flex h-7 items-center rounded-lg px-2 text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.06] disabled:opacity-50"
            >
              {CONTINUE_ON_ANOTHER}
            </button>
          ) : null}
          {press && item.fixKind === "account_limit" && press.onAnotherTool ? (
            // v1.545.0: the same conversation on another coding tool — the
            // press opens the session's tool list; the switch is confirmed there.
            <button
              type="button"
              data-testid="code-continue-other-tool"
              onClick={press.onAnotherTool}
              title={CONTINUE_ON_ANOTHER_TOOL_TITLE}
              className="mt-1 inline-flex h-7 items-center rounded-lg px-2 text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.06]"
            >
              {CONTINUE_ON_ANOTHER_TOOL}
            </button>
          ) : null}
          {press && item.fixKind === "account_limit" && press.onTryAccount && press.tryChoices?.length
            && canMoveAccounts(press.tool) ? (
            <div data-testid="code-try-accounts" className="mt-1 text-zinc-400">
              <p>{TRY_ACCOUNTS_LEAD}</p>
              <div className="mt-1 flex flex-wrap gap-1">
                {press.tryChoices.map((c) => (
                  <button
                    key={c.id}
                    type="button"
                    data-testid={`code-try-account-${c.id}`}
                    disabled={press.continuing}
                    title={c.why || undefined}
                    onClick={() => press.onTryAccount?.(c.id)}
                    className="inline-flex h-7 items-center rounded-lg px-2 text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.06] disabled:opacity-50"
                  >
                    {tryAccountWords(c.title)}
                  </button>
                ))}
              </div>
            </div>
          ) : null}
          {press && item.fixKind === "sign_in" && signInProvider(press.tool) ? (
            <CliSignInPress provider={signInProvider(press.tool)} testIdPrefix="code" />
          ) : null}
          {press && press.cut && item.fixKind !== "account_limit" ? (
            // v1.422.0 (B3): a reply a restart cut off that did not carry on
            // by itself says why, and Continue carries it on (the tool's own
            // resume, told to check what was already done).
            <p data-testid="code-cut-why" className="mt-1 text-zinc-400">
              {cutWords(press.cut)}
            </p>
          ) : null}
          {press && press.cut && press.cut.resumable && press.onContinueCut && item.fixKind !== "account_limit" ? (
            <button
              type="button"
              data-testid="code-continue-cut"
              disabled={press.continuingCut}
              onClick={press.onContinueCut}
              title={CONTINUE_CUT_TITLE}
              className="mt-1 inline-flex h-7 items-center gap-1.5 rounded-lg px-2 text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.06] disabled:opacity-50"
            >
              <RotateCcw size={13} aria-hidden="true" /> {CONTINUE_CUT}
            </button>
          ) : null}
          {press && press.onRetry && item.fixKind !== "account_limit" && !(press.cut && press.cut.resumable) ? (
            <button
              type="button"
              data-testid="code-retry"
              onClick={press.onRetry}
              title="Send the same message again"
              className="mt-1 inline-flex h-7 items-center gap-1.5 rounded-lg px-2 text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.06]"
            >
              <RotateCcw size={13} aria-hidden="true" /> Retry
            </button>
          ) : null}
          {item.technical ? (
            <details className="mt-0.5 text-[12px] text-zinc-500">
              <summary className="cursor-pointer">Details</summary>
              <pre className="mt-1 whitespace-pre-wrap break-words font-mono text-[12px]">{item.technical}</pre>
            </details>
          ) : null}
        </div>
      );
    case "usage":
      // v1.417.0 (C4.9): a turn that ended says it inside its receipt.
      if (item.folded) return null;
      return (
        <p data-testid="code-usage" className="text-[11px] text-zinc-600">
          {usageWords(item)}
        </p>
      );
    case "done": {
      const words = doneWords(item.stop);
      const said = words ? (
        <p data-testid="code-done" data-stop={item.stop} className="text-[12px] text-zinc-500">
          {words}
        </p>
      ) : (
        <span data-testid="code-done" data-stop={item.stop} hidden />
      );
      const r = item.receipt;
      if (!r) return said;
      // v1.417.0 (C4.9): the reply line, folded like Chat › Code's receipt:
      // who answered, how long, what it did; the usage line inside.
      const line = receiptLine(
        { ...r, model: friendlyModelName(r.model || facts?.model || "") },
        facts?.account ?? "",
        facts?.toolName ?? "",
      );
      // v1.449.0 (plan 0h.5 item 10): the collapsed line LEADS with the
      // outcome's glyph in its tone — a ✓ for a reply that ran to its end
      // with no failed step, a ⚠ for one stopped, failed, cut off or with a
      // step that failed — the way WorkLine marks a chat reply's steps.
      const outcome = receiptOutcome(item.stop, r);
      return (
        <div className="grid gap-1">
          {said}
          {line || r.usage ? (
            <details
              data-testid="code-receipt"
              data-outcome={outcome}
              data-tool={r.tool || undefined}
              className="text-[11px] text-zinc-600"
            >
              <summary className="flex cursor-pointer select-none items-center gap-1.5 hover:text-zinc-400">
                {outcome === "warn" ? (
                  <TriangleAlert size={12} aria-hidden data-testid="code-receipt-warn" className="shrink-0 text-tone-warn" />
                ) : (
                  <Check size={12} aria-hidden data-testid="code-receipt-check" className="shrink-0 text-tone-success" />
                )}
                {/* v1.455.0 (Wave F, item 18): the glyph is for the eye; a
                    screen reader hears the outcome in a word. */}
                <span data-testid="code-receipt-outcome" className="sr-only">
                  {`${RECEIPT_OUTCOME_WORDS[outcome]}: `}
                </span>
                <span data-testid="code-receipt-line">{line || "Details"}</span>
                {facts?.where ? (
                  <span data-testid="code-receipt-where" className="text-zinc-600">
                    {`· ${facts.where}`}
                  </span>
                ) : null}
              </summary>
              {r.usage ? (
                <p data-testid="code-usage" className="mt-0.5 pl-3">
                  {usageWords(r.usage)}
                </p>
              ) : null}
            </details>
          ) : null}
        </div>
      );
    }
  }
});

export const CodeConversation = memo(function CodeConversation({
  items,
  from = 0,
  folder,
  tool = "",
  onContinueOn,
  continuing = false,
  tryChoices,
  onTryAccount,
  onRetry,
  cut = null,
  onContinueCut,
  continuingCut = false,
  wait = null,
  onCancelWait,
  limitNote = "",
  model = "",
  account = "",
  onExpand,
  messageActions,
  onAnotherTool,
  severalTools = false,
  proofActions = null,
  checkingNow = true,
  ciActions = null,
  sessionId = "",
  running = false,
  archived = false,
  ownCopy = false,
}: {
  items: readonly ConvItem[];
  /** v1.473.0: the first row drawn (earlier rows wait behind "Show
   *  earlier"). Copy and the newest failure are still read off every row. */
  from?: number;
  folder: string;
  /** The session's coding tool (the Sign in press names it). */
  tool?: string;
  onContinueOn?: () => void;
  continuing?: boolean;
  /** v1.427.3: accounts to try anyway after none was free. */
  tryChoices?: readonly TryChoice[];
  onTryAccount?: (id: string) => void;
  /** v1.417.0 (C4.9): send the failed reply's message again (absent while
   *  a reply runs). */
  onRetry?: () => void;
  /** v1.422.0 (B3): the newest reply was cut off by a restart (Continue). */
  cut?: CutFacts | null;
  onContinueCut?: () => void;
  continuingCut?: boolean;
  /** v1.422.0 (B5): the limit card waits by itself (until when; Cancel). */
  wait?: WaitFacts | null;
  onCancelWait?: () => void;
  limitNote?: string;
  /** v1.417.0 (C4.9): the session's model and account, for the receipt. */
  model?: string;
  account?: string;
  /** v1.418.0 (C4.4): read a step's whole text back (`GET …/events/{item}`); absent = no "Show all" press. */
  onExpand?: ExpandStep;
  /** v1.441.0: Branch from here / Rewind to here (absent = none offered). */
  messageActions?: MessageActions | null;
  /** v1.545.0: the limit card's "Continue on another tool" (absent = this
   *  session cannot switch its coding tool). */
  onAnotherTool?: () => void;
  /** v1.545.0: this session has EVER switched its coding tool (the view's
   *  `switched_tools`): each reply names its tool even when the switch line
   *  itself is behind "Load earlier". */
  severalTools?: boolean;
  /** 22-a (R1.9): the check card's answer, Stop and Rewind (absent = the
   *  lines are drawn with nothing to press). */
  proofActions?: ProofActions | null;
  /** 22-a: the session says Iron Jarvis is checking a reply now (absent =
   *  trust the record). */
  checkingNow?: boolean;
  /** 22-c (R4.10): Fix it and the ask-once card on the pull request's
   *  failed-checks line (absent = the lines are drawn with nothing to press). */
  ciActions?: CiActions | null;
  /** Next leaps 23-c: the session (a council's card keeps into it; "" = no
   *  council card is drawn) and whether its tool works now. */
  sessionId?: string;
  running?: boolean;
  /** 27-c: the session is archived (Show me is not offered). */
  archived?: boolean;
  /** 27-c (22-b): the session works in its own copy of the folder — the
   *  folder's page shows the folder itself, so Show me is not offered. */
  ownCopy?: boolean;
}) {
  // v1.545.0: a session can switch its coding tool, so each row is named for
  // the tool that wrote ITS turn (the fold reads it off the record;
  // "" = the session's). Only a conversation more than one tool wrote names
  // the tool on each reply's line.
  const several = useMemo(() => severalTools || severalToolsWrote(items, tool), [severalTools, items, tool]);
  const factsFor = useMemo(() => {
    const made = new Map<string, ReceiptFacts>();
    return (rowTool: string): ReceiptFacts => {
      const id = rowTool || tool;
      let f = made.get(id);
      if (!f) {
        // (The session's model and account are its CURRENT tool's.)
        const own = id === tool;
        f = {
          model: own ? model : "",
          account: own ? account : "",
          where: codeReceiptWhere(id),
          toolName: several ? toolLabel(id) : "",
        };
        made.set(id, f);
      }
      return f;
    };
  }, [model, account, tool, several]);
  const ends = useMemo(() => replyEndKeys(items), [items]);
  const itemsRef = useRef(items);
  itemsRef.current = items;
  const copyFor = useCallback((key: string) => replyCopyTexts(itemsRef.current).get(key) ?? "", []);
  const start = Math.max(0, Math.min(from, items.length));
  // 22-a: only the NEWEST check row may show the first-time card (an older
  // card is answered by the newest one, or by a check that ran since).
  let lastProof = -1;
  items.forEach((it, i) => {
    if (it.kind === "proof") lastProof = i;
  });
  let lastError = -1;
  items.forEach((it, i) => {
    if (it.kind === "error") lastError = i;
  });
  const newestPictures = newestPicturesRow(items);
  // 22-c: only the newest pull-request line with an offer, while no reply
  // runs and nothing was sent after it, offers Fix it.
  let liveCi = -1;
  if (ciActions) {
    for (let i = items.length - 1; i >= 0; i -= 1) {
      const it = items[i];
      if (it.kind === "notice" && it.ci) {
        if (ciOfferLive(items, i, ciActions.running)) liveCi = i;
        break;
      }
    }
  }
  // A failure is worth a press only while it is the newest thing said.
  // v1.545.0: a switch to another coding tool after it ends its presses too
  // (they act on the tool that failed, and the session is no longer on it).
  // The presses act on the session's tool NOW: they are offered only when the
  // turn that failed was that tool's (its message's own tool; one the record
  // does not name is the session's).
  let failedTool = "";
  for (let i = lastError; i >= 0; i -= 1) {
    const it = items[i];
    if (it.kind === "user") {
      failedTool = rowToolOf(it);
      break;
    }
  }
  const newest =
    lastError >= 0 &&
    (!failedTool || failedTool === tool) &&
    !items
      .slice(lastError + 1)
      .some((it) => it.kind === "user" || it.kind === "text" || (it.kind === "notice" && !!it.switch));
  return (
    <div data-testid="code-conversation" className="grid gap-3">
      {items.slice(start).map((item, j) => {
        const i = start + j;
        const rowTool = rowToolOf(item);
        return (
        <Item
          key={item.key}
          item={item}
          folder={folder}
          press={
            newest && i === lastError
              ? { tool, onContinueOn, continuing, tryChoices, onTryAccount, onRetry, cut, onContinueCut,
                  continuingCut, wait, onCancelWait, limitNote, onAnotherTool }
              : null
          }
          toolName={toolLabel(rowTool || tool)}
          facts={factsFor(rowTool)}
          onExpand={onExpand}
          copy={ends.has(item.key) ? copyFor : undefined}
          proofActions={item.kind === "proof" ? proofActions : undefined}
          newestAsk={item.kind === "proof" && i === lastProof}
          checkingNow={checkingNow}
          ciActions={item.kind === "notice" && item.ci ? ciActions : undefined}
          ciLive={i === liveCi}
          councilSession={item.kind === "council" ? sessionId : undefined}
          councilBusy={item.kind === "council" ? running : undefined}
          picturesSession={item.kind === "pictures" ? sessionId : undefined}
          picturesBusy={item.kind === "pictures" ? running : undefined}
          picturesArchived={item.kind === "pictures" ? archived : undefined}
          picturesNewest={item.kind === "pictures" ? i === newestPictures && !ownCopy : undefined}
          actions={
            messageActions && item.kind === "user" && !item.carry && item.at &&
            (messageActions.facts.at.has(item.at) || messageActions.facts.filesAt.has(item.at))
              ? messageActions
              : undefined
          }
        />
        );
      })}
    </div>
  );
});

export default CodeConversation;

/** 27-c (22-b): does the session work in its OWN copy of the folder it was
 *  picked for (a session on its own branch)? The folder's page then shows
 *  the picked folder, never the session's changes (the daemon's twin is
 *  `evidence_tools.own_copy`). */
export function worksInOwnCopy(s: { folder?: string; checkout?: string; git?: { checkout?: string } | null }): boolean {
  const flat = (p: string) => p.replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase();
  const picked = s.checkout || s.git?.checkout || "";
  return !!picked && !!s.folder && flat(picked) !== flat(s.folder);
}

/** 27-c (R5.18): the reply that "show me it works" typed ALONE presses Show
 *  me for (the newest reply's pictures row, `newestPicturesRow`), or null:
 *  the words are then an ordinary message. Only the words — never a handed
 *  message, never with files, pictures or comments beside them — and never
 *  in a session on its own copy (no Show me there). Build › Code's send
 *  asks this before anything is sent. */
export function typedShowMeTurn(
  words: string,
  beside: { handed: boolean; files: number; comments: number; ownCopy: boolean },
  items: readonly ConvItem[],
): string | null {
  if (beside.handed || beside.files > 0 || beside.comments > 0 || beside.ownCopy || !isShowMeOnly(words)) return null;
  const at = newestPicturesRow(items);
  const row = at >= 0 ? items[at] : null;
  return row && row.kind === "pictures" ? row.forTurn : null;
}

/** 27-c (R5.18): the index of the NEWEST reply's pictures row (-1 = none):
 *  after the last message, and with that message's reply ENDED before it (a
 *  row of the reply before, written once the next message had started, is
 *  not the newest reply's). The daemon refuses the same
 *  (`routes/build_app_evidence.not_offered`). */
export function newestPicturesRow(items: readonly ConvItem[]): number {
  let lastUser = -1;
  items.forEach((it, i) => {
    if (it.kind === "user") lastUser = i;
  });
  let ended = -1;
  for (let i = lastUser + 1; i < items.length; i += 1) {
    if (items[i].kind === "done") {
      ended = i;
      break;
    }
  }
  if (ended < 0) return -1;
  for (let i = items.length - 1; i > ended; i -= 1) {
    if (items[i].kind === "pictures") return i;
  }
  return -1;
}
