"use client";

/**
 * BUILD › CODE: THE START (v1.412.0). The user: "to start a new session it
 * requires that i first select a folder and a harness choice. Id prefer if it
 * instead started automatically with a no folder chosen in the chat bar with a
 * simple choose selector for folder as well as a choose selector for the
 * harness."
 *
 * So the composer is there at once (no session open, or New session), ready
 * to type, and under it ONE quiet row of chips:
 *
 *   Folder   "No folder" until chosen; Choose… opens Windows' own folder
 *            picker in the desktop app (the in-app tree in a browser) —
 *            components/folders/FolderChip.
 *   Tool     Claude Code / Codex / Pi: the last one used, else the first one
 *            installed (and signed in, as far as is known).
 *   Account  only when the tool has MORE THAN ONE login (Iron-Proxy's
 *            accounts for Claude Code / Codex) — picking such a tool ASKS
 *            which account at once; the last one used for that tool is the
 *            default. One login, or Pi's own sign-in, never asks.
 *   Mode     the tool's modes (Full access still takes two presses).
 *   Model    and Effort — effort only when the tool lists levels.
 *
 * Send makes the session with those choices (POST /build/app/sessions — the
 * one create path) and hands the words to the session, which sends them as its
 * first message (BuildCodeView → SessionPane `firstMessage`): one press. With
 * no folder, the daemon makes the session a folder of its own with that first
 * message (`<chat files>/<date> <first words>`, the v1.379.0 rule) and takes it
 * back when the message never starts. A folder the daemon refuses is said on
 * the folder chip and nothing is started.
 *
 * v1.412.0: pictures and files go with the first message — paste, drop or
 * the paperclip (components/harness/HarnessAttachments, the chat's own
 * upload contract); Send waits for an upload still going up, and a picture
 * alone is a first message.
 */

import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type RefObject,
} from "react";
import Link from "next/link";
import { ArrowUp, Check, ChevronDown, Code2, GitBranch, Loader2, UserRound } from "lucide-react";
import { ApiError, get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { CliSignInPress } from "@/components/connections/CliSignInPress";
import { subscriptionCliFor } from "@/lib/cliSignIn";
import { CODE_VIEW_LINK } from "@/lib/buildLinks";
import { announceChatViewLink } from "@/lib/chatSurface";
import { CODING_SESSIONS_PLACE } from "@/lib/buildWords";
import { FolderChip } from "@/components/folders/FolderChip";
import { PickUpCard } from "@/components/work/PickUpCard";
import { CONTINUE_SENTENCE, continuedTitle } from "@/lib/pickUp";
import { HARNESS_COLUMN, HARNESS_COMPOSER_BOX } from "@/components/harness/harnessLook";
import { ModeChip } from "@/components/buildCode/ModeChip";
import { ModelPicker } from "@/components/buildCode/ModelPicker";
import { PiConfigModal } from "@/components/buildCode/PiConfigModal";
import { useMenuClose } from "@/components/buildCode/useMenuClose";
import { RemoteChip } from "@/components/RemoteChip";
import { CommandRowBody } from "@/components/buildCode/CommandRowBody";
import { AtMenu, PickedChips } from "@/components/harness/HarnessComposerMenus";
import { useProjectFilesState } from "@/lib/atMenuFiles";
import { atMenuRows, expandAtPick, READ_LIMIT_WORDS, READ_PER_MESSAGE, type AtFile } from "@/lib/buildComposer";
import { spliceToken, tokenAt } from "@/lib/slash";
import {
  mergeCommandsAndSkills,
  slashPoolForTrigger,
  slashStatusWords,
  useToolCommands,
} from "@/components/buildCode/useToolCommands";
import { SLASH_ROWS, nextMode, pickCommand, slashAt } from "@/lib/buildAppHistory";
import { useFolderDefaultsState } from "@/components/folders/FolderDefaultsPanel";
import { toolStartWants } from "@/lib/buildAppSwitch";
import {
  SAVE_DEFAULTS_LABEL,
  folderBaseName,
  saveFolderDefaults,
  sameToolDefaults,
  toolDefaultsWords,
  usingDefaultsLine,
  type ToolDefaults,
} from "@/lib/folderDefaults";
import { DisabledNote } from "@/components/DisabledNote";
import { branchSwitchWords, fetchFolderGit, type FolderGit } from "@/lib/buildGit";
import {
  BRANCH_OFFER,
  BRANCH_OFFER_NO,
  BRANCH_OFFER_YES,
  BRANCH_SWITCH,
  branchOfferWords,
} from "@/lib/buildAppGit";
import { TRY_AGAIN_WORDS, modelsReadingWords, modelsUnreadWords } from "@/lib/buildStuck";
import { START_NEEDS_ACCOUNT, START_NEEDS_WORDS, whyDisabled } from "@/lib/whyDisabled";
import {
  AttachButton,
  AttachmentChips,
  pastedFiles,
  useHarnessAttachments,
} from "@/components/harness/HarnessAttachments";
import {
  ownSignInTitle,
  accountStatusWords,
  decodeCodeSession,
  effortsFor,
  modeLabel,
  ownSignInWords,
  slashMenuRows,
  toolChoiceWords,
  toolLabel,
  toolUnavailable,
  toolSignedOut,
  toolSignInProvider,
  noToolCanStart,
  noToolInstalled,
  getToolLinks,
  NO_TOOL_ON_PC,
  LET_JARVIS_CODE_LEAD,
  TO_CHAT_CODE_LEAD,
  type CodeSession,
  type CodingTool,
  type ToolCommand,
} from "@/lib/buildApp";

/** v1.445.0: a quiet in-line link, as the start box's other quiet words. */
const QUIET_LINK =
  "text-zinc-400 underline decoration-white/20 underline-offset-2 transition-colors hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 rounded-sm";

/** v1.445.0: a link to Chat › Code (Jarvis writes the code itself). Pressed
 *  on the chat page it is announced (the page switches views); from Build it
 *  is a plain navigation. */
export function ChatCodeLink() {
  return (
    <Link
      href={CODE_VIEW_LINK}
      onClick={() => {
        announceChatViewLink(CODE_VIEW_LINK);
      }}
      className={QUIET_LINK}
    >
      {CODING_SESSIONS_PLACE}
    </Link>
  );
}

/** v1.445.0 (ease-of-use review, item 11): the two "Code" views point at each
 *  other. One quiet line under Build › Code's start box (and on Build's
 *  Terminal view): "Want Jarvis to write the code itself? Use Chat › Code." */
export function ToChatCodeLine({ testId = "code-to-chat-code", className = "px-2" }: { testId?: string; className?: string }) {
  return (
    <p data-testid={testId} className={`${className} text-[12px] text-zinc-500`}>
      {TO_CHAT_CODE_LEAD} <ChatCodeLink />.
    </p>
  );
}

/** One row of the Launch catalog (`GET /terminals/ai-clis`): its install page. */
type CatalogRow = { id: string; url?: string };

/** v1.445.0: when no coding tool can start, the start box says why and the
 *  way forward — the one-press Sign in beside a signed-out tool, Get links
 *  when none is on this PC, and Chat › Code (Jarvis writes the code). */
function NoToolHelp({ tools }: { tools: readonly CodingTool[] }) {
  const none = noToolInstalled(tools);
  const epoch = useDaemonEpoch();
  const [catalog, setCatalog] = useState<CatalogRow[] | null>(null);
  useEffect(() => {
    if (!none) return;
    let cancelled = false;
    // The daemon's own install pages (the Launch catalog). Read only here:
    // the catalog looks for every CLI on this PC, which takes a moment.
    get<{ clis?: CatalogRow[] }>("/terminals/ai-clis")
      .then((r) => {
        if (!cancelled && Array.isArray(r?.clis)) setCatalog(r.clis);
      })
      .catch(() => {
        /* the dashboard's own install pages stand in */
      });
    return () => {
      cancelled = true;
    };
  }, [none, epoch]);
  const links = none
    ? getToolLinks(catalog, (cli) => subscriptionCliFor(`${cli}-cli`)?.installUrl)
    : [];
  const signedOut = none ? [] : tools.filter(toolSignedOut);
  return (
    <div data-testid="code-start-no-tool" className="space-y-1 px-2 text-[12px] text-zinc-500">
      {none ? (
        <p data-testid="code-start-no-tool-line">
          {NO_TOOL_ON_PC}
          {links.map((l) => (
            <span key={l.harness}>
              {" "}
              <a
                href={l.url}
                target="_blank"
                rel="noopener noreferrer"
                data-testid={`code-start-get-${l.harness}`}
                className={QUIET_LINK}
              >
                {l.label}
              </a>
            </span>
          ))}
        </p>
      ) : signedOut.length ? (
        signedOut.map((t) => {
          const provider = toolSignInProvider(t.id);
          return (
            <p key={t.id} data-testid={`code-start-signed-out-${t.id}`}>
              {toolUnavailable(t)}
              {provider ? (
                <>
                  {" "}
                  <CliSignInPress provider={provider} variant="inline" testIdPrefix="code-start" />
                </>
              ) : null}
            </p>
          );
        })
      ) : (
        <p data-testid="code-start-no-tool-line">No coding tool here can start a session right now.</p>
      )}
      <p data-testid="code-start-let-jarvis">
        {LET_JARVIS_CODE_LEAD} <ChatCodeLink />.
      </p>
    </div>
  );
}

/** Remembered on this PC: the tool last started, and per tool its account. */
export const LAST_TOOL_KEY = "ij.code.lastTool";
export const LAST_ACCOUNT_KEY = "ij.code.lastAccount.";
/** v1.475.0: per tool, the model and effort last started with (JSON). */
export const LAST_PICK_KEY = "ij.code.lastPick.";

/** The model and effort a tool last started with, while the tool still
 *  offers them ("" for what it no longer offers). */
export function lastPick(tool: CodingTool | null): { model: string; effort: string } {
  if (!tool) return { model: "", effort: "" };
  let raw: unknown = null;
  try {
    raw = JSON.parse(readKept(LAST_PICK_KEY + tool.id) || "null");
  } catch {
    raw = null;
  }
  const o = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const saved = typeof o.model === "string" ? o.model : "";
  // A model the tool no longer offers takes its effort with it (the level
  // was chosen for that model).
  if (saved && !tool.models.some((x) => x.id === saved)) return { model: "", effort: "" };
  const e = typeof o.effort === "string" && effortsFor(tool, saved).includes(o.effort) ? o.effort : "";
  const m = saved;
  return { model: m, effort: e };
}

function readKept(key: string): string {
  try {
    return window.localStorage.getItem(key) ?? "";
  } catch {
    return "";
  }
}
function keep(key: string, value: string): void {
  try {
    if (value) window.localStorage.setItem(key, value);
  } catch {
    /* a private window: nothing is remembered */
  }
}

/** The tool a new session starts on: the last one used while it can start,
 *  else the first that can. "" while nothing can. */
export function defaultTool(tools: readonly CodingTool[] | null, last: string): string {
  if (!tools) return "";
  const can = tools.filter((t) => !toolUnavailable(t));
  if (last && can.some((t) => t.id === last)) return last;
  return can[0]?.id ?? "";
}

/** The accounts a tool can be asked about: its Iron-Proxy logins. Pi signs in
 *  by itself (none). */
export function accountChoices(tool: CodingTool | null): CodingTool["accounts"] {
  if (!tool || tool.ownSignIn) return [];
  return tool.accounts;
}

/** Does choosing this tool ASK which account? Only with more than one login. */
export function asksForAccount(tool: CodingTool | null): boolean {
  return accountChoices(tool).length > 1;
}

/** The account a new session on `tool` starts on: the last one used for it
 *  while it is listed and usable. "" = not chosen yet — with more than one
 *  login the composer ASKS (v1.412.0 review: the default tool never asked,
 *  and a session silently went out on the first account); with one login (or
 *  none) the daemon decides. */
export function defaultAccount(tool: CodingTool | null, last: string): string {
  const list = accountChoices(tool);
  if (list.length <= 1) return "";
  const usable = list.filter((a) => accountStatusWords(a.status).usable);
  if (last && usable.some((a) => a.id === last)) return last;
  return "";
}

/** v1.412.0 review: why none of the tool's logins can start a session (all
 *  signed out, at their limit or turned off), in words; null when one can. */
export function noUsableAccount(tool: CodingTool | null): string | null {
  const list = accountChoices(tool);
  if (list.length <= 1 || list.some((a) => accountStatusWords(a.status).usable)) return null;
  const why = Array.from(new Set(list.map((a) => accountStatusWords(a.status).words).filter(Boolean)));
  return `No ${tool?.label ?? ""} account can start a session now: ${why.join(", ") || "none is usable"}.`;
}

const CHIP_BTN =
  "inline-flex h-7 max-w-[14rem] items-center gap-1.5 rounded-lg px-2 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50";
const MENU = "absolute left-0 top-full z-30 mt-1 w-72 max-w-[calc(100vw-2rem)] rounded-xl bg-ink-800 p-1 shadow-card";
const MENU_ROW =
  "flex w-full items-start gap-2 rounded-lg px-2.5 py-1.5 text-left text-[13px] transition-colors enabled:hover:bg-white/[0.06] disabled:cursor-not-allowed disabled:opacity-50";

/** A menu that opens under its chip stays inside the window (a 390 px phone:
 *  the chip may sit at the row's right end) — moved left or right by however
 *  much it would stick out, measured once per opening. */
function useInsideWindow(ref: RefObject<HTMLDivElement | null>, open: boolean): number {
  const [shift, setShift] = useState(0);
  useLayoutEffect(() => {
    if (!open) {
      setShift(0);
      return;
    }
    const el = ref.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const right = window.innerWidth - 8;
    let next = 0;
    if (r.right > right) next = right - r.right;
    if (r.left + next < 8) next = 8 - r.left;
    setShift(next);
  }, [open, ref]);
  return shift;
}

/** The chips a refusal can be said on (besides the folder chip). */
const CHIP_FIELDS = new Set(["tool", "account", "mode", "model", "effort"]);

/** v1.412.0 review: which choice the daemon's refusal is about (`field` in
 *  its JSON answer), "" when none. */
export function refusalField(e: unknown): string {
  if (!(e instanceof ApiError)) return "";
  const body = e.body as { field?: unknown } | undefined;
  return body && typeof body.field === "string" ? body.field : "";
}

function ChipProblem({ field, problem }: { field: string; problem: { field: string; words: string } | null }) {
  if (!problem || problem.field !== field) return null;
  return (
    <span role="alert" data-testid={`code-start-${field}-problem`} className="basis-full px-2 text-[12px] text-tone-danger">
      {problem.words}
    </span>
  );
}

function errorWords(e: unknown, fallback: string): string {
  if (e instanceof ApiError && e.message) return e.message;
  if (e instanceof Error && e.message) return e.message;
  return fallback;
}

export function StartComposer({
  tools,
  toolsError,
  modelsGaveUp = false,
  onRereadModels,
  onPickerOpen,
  onConfigSaved,
  onOpenCliUpdates,
  active = true,
  startFolder = null,
  startAt = null,
  workRoot = "",
  onStarted,
}: {
  /** GET /build/app/harnesses (null while it is read). */
  tools: readonly CodingTool[] | null;
  toolsError: string | null;
  /** v1.450.0 (Wave D, item 40): the re-reads of a tool's model list ran
   *  out and it is still being read — say "couldn't read", with Try again. */
  modelsGaveUp?: boolean;
  onRereadModels?: () => void;
  /** v1.475.0: the model picker opened (the page may read the lists again). */
  onPickerOpen?: () => void;
  /** v1.798.0: called when Pi configuration is saved or synced so Build refreshes tools/models. */
  onConfigSaved?: () => void;
  /** v1.801.0: opens the on-demand Coding tool updates modal. */
  onOpenCliUpdates?: () => void;
  /** False when Build › Code is parked behind Terminal view. */
  active?: boolean;
  /** The folder this start is on (a folder heading's "+"); null = none. */
  startFolder?: string | null;
  /** Where Choose… opens when no folder is chosen (the folder in front, else
   *  Build's last folder). */
  startAt?: string | null;
  /** Where a session with no folder keeps its files (the chat files folder). */
  workRoot?: string;
  /** The session was made: open it and send `text` (and `files`, the
   *  uploaded pictures' paths) as its first message. */
  onStarted: (session: CodeSession, text: string, files?: string[]) => void;
}) {
  const [text, setText] = useState("");
  const [folder, setFolder] = useState<string | null>(startFolder);
  const [folderProblem, setFolderProblem] = useState<string | null>(null);
  const [toolId, setToolId] = useState("");
  const [account, setAccount] = useState("");
  const [accountOpen, setAccountOpen] = useState(false);
  const [mode, setMode] = useState<{ id: string; confirm: boolean }>({ id: "", confirm: false });
  const [model, setModel] = useState("");
  const [effort, setEffort] = useState("");
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  const [error, setError] = useState<string | null>(null);
  const [piConfigOpen, setPiConfigOpen] = useState(false);
  // v1.412.0 review: a refusal about one choice is said on THAT chip (the
  // daemon's `field`), never on the folder chip by default.
  const [chipProblem, setChipProblem] = useState<{ field: string; words: string } | null>(null);
  const boxRef = useRef<HTMLTextAreaElement | null>(null);
  /** v1.557.0: the `/` menu — where the caret is, the row in front, the
   *  `/word` Esc closed it on, and the one line a terminal-only command says. */
  const [caret, setCaret] = useState(0);
  const [menuIndex, setMenuIndex] = useState(0);
  const [menuShut, setMenuShut] = useState<number | null>(null);
  const [slashNote, setSlashNote] = useState<string | null>(null);
  const caretAfterPick = useRef<number | null>(null);
  /** v1.412.0: pictures and files for the first message (uploaded). */
  const att = useHarnessAttachments();
  // A start held for an upload runs this render's `start` when it settles.
  const startRef = useRef<(override?: string, title?: string) => Promise<void>>(async () => undefined);
  const accountBoxRef = useRef<HTMLDivElement | null>(null);
  const accountBtnRef = useRef<HTMLButtonElement | null>(null);
  const accountMenuRef = useRef<HTMLDivElement | null>(null);
  const accountShift = useInsideWindow(accountMenuRef, accountOpen);
  const closeAccount = useCallback(() => setAccountOpen(false), []);
  useMenuClose(accountOpen, accountBoxRef, closeAccount, accountBtnRef);
  // v1.426.0 (E5): the folder's defaults for new sessions — a chip the user
  // touched wins; an untouched one shows the folder's value.
  const { defaults: folderDefaults, failed: folderDefaultsFailed } = useFolderDefaultsState(folder);
  const [defaultsNote, setDefaultsNote] = useState<string | null>(null);
  // v1.426.0 review: the hook's value only — it hears every save in this
  // window (the folder heading's panel too).
  const toolDefaults = folderDefaults?.tool ?? null;
  const touched = useRef({ tool: false, mode: false, model: false, effort: false });
  useEffect(() => {
    setDefaultsNote(null);
  }, [folder]);
  // 22-b (R3.4, D-22.1): Build › Code keeps working in the folder; its own
  // branch is OFFERED once per folder ("Work on a new branch in this
  // folder?"), only for a repository that can start one. The answer is the
  // folder's (Settings-free: chat can change it, with Undo); after it, a
  // quiet switch changes this session only.
  const [folderGit, setFolderGit] = useState<{ folder: string; info: FolderGit | null } | null>(null);
  useEffect(() => {
    let live = true;
    setFolderGit(null);
    if (!folder) return;
    void fetchFolderGit(folder).then((info) => {
      if (live) setFolderGit({ folder, info });
    });
    return () => {
      live = false;
    };
  }, [folder]);
  const canBranch = !!folder && folderGit?.folder === folder && folderGit.info?.canBranch === true;
  const branchAnswer = folderDefaults?.branch?.work ?? null;
  const [onBranch, setOnBranch] = useState(false);
  const branchTouched = useRef(false);
  useEffect(() => {
    branchTouched.current = false;
  }, [folder]);
  useEffect(() => {
    if (!branchTouched.current) setOnBranch(branchAnswer === "branch");
  }, [branchAnswer, folder]);
  const [branchNote, setBranchNote] = useState<string | null>(null);
  async function answerBranch(work: "branch" | "folder") {
    if (!folder) return;
    setBranchNote(null);
    try {
      await saveFolderDefaults(folder, "branch", { work });
      branchTouched.current = false;
      setOnBranch(work === "branch");
    } catch (e) {
      setBranchNote(errorWords(e, "The answer was not saved."));
    }
  }
  // The folder's tool, when the user has not picked one and it can start.
  useEffect(() => {
    const want = toolDefaults?.harness;
    if (!want || touched.current.tool || !tools || want === toolId) return;
    const t = tools.find((x) => x.id === want);
    if (t && !toolUnavailable(t)) setToolId(want);
  }, [toolDefaults?.harness, tools, toolId]);

  // The tool: the last one used, else the first that can start (once read).
  useEffect(() => {
    if (toolId || !tools) return;
    const first = defaultTool(tools, readKept(LAST_TOOL_KEY));
    if (first) setToolId(first);
  }, [tools, toolId]);
  const tool = useMemo(() => tools?.find((t) => t.id === toolId) ?? null, [tools, toolId]);
  // A tool's own defaults whenever the tool changes. v1.412.0 review: a tool
  // with several logins and no account remembered for it ASKS at once — the
  // default tool too (only a tool the user picked used to ask).
  useEffect(() => {
    const kept = defaultAccount(tool, tool ? readKept(LAST_ACCOUNT_KEY + tool.id) : "");
    setAccount(kept);
    if (asksForAccount(tool) && !kept && !noUsableAccount(tool)) setAccountOpen(true);
    setMode({ id: tool?.modes[0]?.id ?? "", confirm: false });
    setModel("");
    setEffort("");
    setChipProblem(null);
    touched.current = { ...touched.current, mode: false, model: false, effort: false };
    // v1.475.0 review: keyed on the tool's ID — reading the list again (the
    // picker re-reads it when opened) makes new objects for the same tool,
    // and must never wipe the account, mode and model chosen so far.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tool?.id]);
  // v1.426.0 (E5): then the folder's own mode, model and effort for THAT tool
  // (declared after the reset above, so it wins in the same commit) — each
  // only while untouched and only when the tool offers it (Full access never
  // comes from a folder: the daemon refuses to keep it).
  useEffect(() => {
    if (!tool) return;
    const d = toolDefaults && toolDefaults.harness === tool.id ? toolDefaults : null;
    if (!touched.current.mode) {
      const m = d?.mode ? tool.modes.find((x) => x.id === d.mode && !x.dangerous) : null;
      setMode({ id: m ? m.id : (tool.modes[0]?.id ?? ""), confirm: false });
    }
    // v1.475.0: the folder's own choice for this tool, else what this tool
    // last started with on this PC, else the tool's own default.
    // v1.545.0: the ONE rule (lib/buildAppSwitch `toolStartWants`), shared
    // with a session's switch to another tool.
    const wants = toolStartWants(tool, toolDefaults, lastPick(tool));
    const m2 = wants.model;
    if (!touched.current.model) setModel(m2);
    if (!touched.current.effort) {
      const want = wants.effort;
      setEffort(want && effortsFor(tool, touched.current.model ? model : m2).includes(want) ? want : "");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tool, toolDefaults]);
  // v1.412.0 review: the effort levels are the chosen MODEL's; an effort the
  // model does not take is dropped (the chip hides when it takes none).
  const efforts = useMemo(() => effortsFor(tool, model), [tool, model]);
  useEffect(() => {
    if (effort && !efforts.includes(effort)) setEffort("");
  }, [efforts, effort]);

  useEffect(() => {
    boxRef.current?.focus({ preventScroll: true });
  }, []);

  // ── v1.557.0 + v1.801.0: the `/` list (commands + all skills), before a session exists ──
  // The chosen tool's own commands and discovered skills for the chosen folder
  // (or for none), read when the menu opens: `/word` mid-sentence or at the
  // start of a line, or `$word` for Codex skills, as in a session's box.
  const toolCommands = tool?.commands;
  const allowDollar = tool?.id === "codex" || (toolCommands?.some((c) => c.prefix === "$") ?? false);
  const slash = busy ? null : slashAt(text, caret, { dollar: allowDollar });
  const slashKey = slash ? `${slash.trigger ?? "/"}:${slash.start}:${slash.query}` : null;
  const slashStart = slash ? slash.start : null;
  const commandsPath = tool
    ? `/build/app/commands?harness=${encodeURIComponent(tool.id)}${folder ? `&folder=${encodeURIComponent(folder)}` : ""}`
    : null;
  const listed = useToolCommands(slashKey !== null, commandsPath, tool?.id ?? "", {
    harness: tool?.id,
    folder,
  });
  const commands: readonly ToolCommand[] = useMemo(() => {
    const base =
      listed.nativeCommands && listed.nativeCommands.length
        ? listed.nativeCommands
        : (toolCommands ?? []);
    return mergeCommandsAndSkills(base, listed.skills);
  }, [listed.nativeCommands, listed.skills, toolCommands]);
  const slashQuery = slash ? slash.query : null;
  const slashTrigger = slash?.trigger;
  const menuRows = useMemo(() => {
    if (slashQuery === null) return [];
    const pool = slashPoolForTrigger(commands, slashTrigger);
    return slashMenuRows(pool, slashQuery, SLASH_ROWS);
  }, [commands, slashQuery, slashTrigger]);
  useEffect(() => {
    if (slashStart === null || (menuShut !== null && menuShut !== slashStart)) setMenuShut(null);
  }, [slashStart, menuShut]);
  const menuOpen = slashKey !== null && menuShut !== slashStart;
  const showSlashStatus =
    menuOpen && !!tool && !!slash && slashTrigger !== "$" && (slash.start === 0 || slash.query === "" || listed.reading);
  const menuWords = showSlashStatus ? slashStatusWords(tool.label, listed.reading, commands.length) : null;
  useEffect(() => {
    setMenuIndex(0);
  }, [slashKey]);
  // The caret goes right after a picked command (after the box has its text).
  // Keyed on [text, caret] so even an exact-name mid-sentence pick where
  // done.text === text still moves the DOM caret past the existing space and
  // never leaks caretAfterPick.current onto a later edit.
  useLayoutEffect(() => {
    const at = caretAfterPick.current;
    if (at === null) return;
    caretAfterPick.current = null;
    boxRef.current?.setSelectionRange?.(at, at);
    setCaret(at);
  }, [text, caret]);
  // Smooth auto-grow: identical 3-row resting height, expands up to 200px as
  // the user writes multiple lines.
  useLayoutEffect(() => {
    const el = boxRef.current;
    if (!el) return;
    if (!text) {
      el.style.height = "";
      el.style.overflowY = "";
      return;
    }
    el.style.height = "auto";
    const sh = el.scrollHeight;
    if (sh > 0) {
      const cap = 200;
      const next = Math.min(sh, cap);
      el.style.height = `${next}px`;
      el.style.overflowY = sh > cap ? "auto" : "hidden";
    } else {
      el.style.height = "";
      el.style.overflowY = "";
    }
  }, [text]);

  function pickSlash(cmd: ToolCommand) {
    boxRef.current?.focus({ preventScroll: true });
    if (cmd.note) {
      // A command only the tool's own terminal has: the one line says why,
      // and nothing is typed.
      setSlashNote(`/${cmd.name}: ${cmd.note}`);
      setMenuShut(slashStart);
      return;
    }
    if (!slash) return;
    const done = pickCommand(text, slash, cmd.name, cmd.prefix ?? "/");
    caretAfterPick.current = done.caret;
    setText(done.text);
    setCaret(done.caret);
  }

  const [atDismissed, setAtDismissed] = useState(false);
  const [atActive, setAtActive] = useState(0);
  const [atFiles, setAtFiles] = useState<AtFile[]>([]);
  const atFilesRef = useRef<AtFile[]>([]);
  atFilesRef.current = atFiles;
  const atListId = useId();
  const prevFolderAt = useRef<string | null>(folder);
  useEffect(() => {
    if (prevFolderAt.current !== folder) {
      prevFolderAt.current = folder;
      atFilesRef.current = [];
      setAtFiles([]);
    }
  }, [folder]);
  const atToken = !busy && !menuOpen && !atDismissed && !!folder ? tokenAt(text, caret, "@") : null;
  const folderFiles = useProjectFilesState(!!atToken, folder || null);
  const atList = atToken
    ? atMenuRows(folderFiles.listing, atToken.query, atFiles.map((f) => f.path), undefined, { includeFolders: true })
    : { rows: [] as AtFile[], more: 0 };
  const atLoading = !!atToken && !!folder && folderFiles.listing === null && !folderFiles.failed;
  const atWord = atToken ? `@${atToken.query}` : "";
  useEffect(() => {
    setAtActive(0);
  }, [atWord]);
  const activeAtRow = Math.min(atActive, Math.max(atList.rows.length - 1, 0));

  function pickAt(f: AtFile) {
    const tok = tokenAt(text, caret, "@");
    if (!tok) return;
    setAtDismissed(false);
    const nextText = spliceToken(text, tok);
    caretAfterPick.current = tok.start;
    setText(nextText);
    setCaret(tok.start);
    const expanded = expandAtPick(f, folderFiles.listing, []);
    const fresh = expanded.filter((item) => !atFilesRef.current.some((x) => x.path === item.path));
    if (!fresh.length) return;
    const room = READ_PER_MESSAGE - (att.held() + atFilesRef.current.length);
    if (room <= 0) {
      setError(READ_LIMIT_WORDS);
      return;
    }
    const toAdd = fresh.slice(0, room);
    if (fresh.length > room) setError(READ_LIMIT_WORDS);
    setAtFiles((cur) => [...cur, ...toAdd]);
  }

  const choices = accountChoices(tool);
  const showAccount = asksForAccount(tool);
  const noAccount = noUsableAccount(tool);
  // v1.412.0 review: a tool with several logins never starts with none
  // chosen (the daemon would pick one the user did not choose).
  const accountMissing = showAccount && !account;
  const unavailable = tool ? toolUnavailable(tool) : null;
  // v1.445.0: nothing in the list can start a session (none installed, or
  // every installed tool signed out) — the box says why and the way forward.
  const stuck = noToolCanStart(tools);
  const stuckWords = stuck
    ? noToolInstalled(tools)
      ? NO_TOOL_ON_PC
      : "No coding tool here can start a session right now: sign in first."
    : null;
  const ready =
    !!tool && !unavailable && !accountMissing && (!!text.trim() || att.files.length > 0 || atFiles.length > 0) && !busy;
  // v1.450.0 (Wave D, item 38): the one reason Start waits, in order.
  const startWhy = ready || busy
    ? null
    : whyDisabled(
        unavailable,
        stuckWords,
        noAccount,
        accountMissing && START_NEEDS_ACCOUNT,
        !text.trim() && att.files.length === 0 && atFiles.length === 0 && START_NEEDS_WORDS,
      );

  function chooseTool(id: string) {
    touched.current.tool = true;
    if (id === toolId) return;
    setToolId(id);
    const next = tools?.find((t) => t.id === id) ?? null;
    // A tool with more than one login asks which one, at once.
    setAccountOpen(asksForAccount(next));
  }

  /** `override`: the words to start with instead of the box's, and `title`
   *  the session's name (the pick-up card's Continue sends its one fixed
   *  sentence and names the session after the work it continues, next
   *  leaps 04-a; a session with a name is not named by its first message). */
  async function start(override?: string, title?: string) {
    // v1.412.0: a picture still going up holds the start (it goes WITH it).
    if (att.busyRef.current) {
      att.whenSettled(() => void startRef.current(override, title));
      return;
    }
    const words = (override ?? boxRef.current?.value ?? text).trim();
    const files = Array.from(
      new Set([
        ...att.filesRef.current.map((f) => f.path),
        ...atFilesRef.current.map((f) => f.path),
      ]),
    );
    if (!tool || unavailable || (!words && !files.length) || busy || busyRef.current) return;
    if (accountMissing) {
      if (!noAccount) setAccountOpen(true);
      return;
    }
    busyRef.current = true;
    setBusy(true);
    setError(null);
    setFolderProblem(null);
    setChipProblem(null);
    try {
      const raw = await post<unknown>("/build/app/sessions", {
        harness: tool.id,
        ...(folder ? { folder } : {}),
        ...(account ? { account } : {}),
        ...(mode.id ? { mode: mode.id } : {}),
        ...(mode.confirm ? { confirm: true } : {}),
        ...(model ? { model } : {}),
        ...(effort && efforts.includes(effort) ? { effort } : {}),
        ...(title ? { title } : {}),
        ...(canBranch && onBranch ? { branch: true } : {}),
      });
      if (!mountedRef.current) return;
      const made = decodeCodeSession(raw);
      if (!made) throw new Error("The session could not be made.");
      keep(LAST_TOOL_KEY, tool.id);
      keep(LAST_PICK_KEY + tool.id, JSON.stringify({ model, effort: effort && efforts.includes(effort) ? effort : "" }));
      if (account) keep(LAST_ACCOUNT_KEY + tool.id, account);
      // D-22.1: the new branch is OFFERED ONCE per folder. A session started
      // without an answer is the folder's "No, in the folder" (it worked
      // there); chat can change it, with Undo.
      if (canBranch && folderDefaults !== null && !folderDefaultsFailed && !branchAnswer && folder) {
        void saveFolderDefaults(folder, "branch", { work: "folder" }).catch(() => {});
      }
      onStarted(made, words, files);
    } catch (e) {
      busyRef.current = false;
      if (!mountedRef.current) return;
      const words2 = errorWords(e, "The session could not be made.");
      // v1.412.0 review: each refusal on the chip it is about — the daemon
      // names it (`field`); one it does not name is said under the composer.
      const field = refusalField(e);
      if (field === "folder") setFolderProblem(words2);
      else if (field && CHIP_FIELDS.has(field)) setChipProblem({ field, words: words2 });
      else setError(words2);
      setBusy(false);
    }
  }

  startRef.current = start;

  const onKey = (e: ReactKeyboardEvent<HTMLTextAreaElement>) => {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    // v1.557.0: the `/` menu takes the arrows, Enter, Tab and Esc first.
    const showing = menuOpen && menuRows.length > 0;
    if (showing && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      e.preventDefault();
      setMenuIndex((i) => (i + (e.key === "ArrowDown" ? 1 : -1) + menuRows.length) % menuRows.length);
      return;
    }
    if (showing && (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey))) {
      e.preventDefault();
      pickSlash(menuRows[Math.min(menuIndex, menuRows.length - 1)]);
      return;
    }
    if (e.key === "Escape" && menuOpen) {
      e.preventDefault();
      setMenuShut(slashStart);
      return;
    }
    if (atToken) {
      if (e.key === "Escape") {
        e.preventDefault();
        setAtDismissed(true);
        return;
      }
      const n = atList.rows.length;
      if ((e.key === "ArrowDown" || e.key === "ArrowUp") && n > 0) {
        e.preventDefault();
        setAtActive((activeAtRow + (e.key === "ArrowDown" ? 1 : n - 1)) % n);
        return;
      }
      if ((e.key === "Tab" || (e.key === "Enter" && !e.shiftKey)) && n > 0) {
        e.preventDefault();
        pickAt(atList.rows[activeAtRow]);
        return;
      }
      if (e.key === "Enter" && !e.shiftKey && atLoading) {
        e.preventDefault();
        return;
      }
    }
    // Shift+Tab cycles ordinary modes (never into Full access or agent:*).
    if (e.key === "Tab" && e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey && tool) {
      const m = nextMode(tool, mode.id);
      if (m) {
        e.preventDefault();
        touched.current.mode = true;
        setMode({ id: m, confirm: false });
      }
      return;
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void start();
    }
  };

  // v1.426.0 (E5): the folder's defaults in words, and what the chips say now.
  const defaultsWords = toolDefaultsWords(toolDefaults, {
    tool: (id) => toolLabel(id, tools),
    model: (tid, id) => tools?.find((t) => t.id === tid)?.models.find((m) => m.id === id)?.label ?? id,
    mode: (tid, id) => modeLabel(id, tools?.find((t) => t.id === tid) ?? null),
  });
  const chosenDefaults: ToolDefaults | null = tool
    ? {
        harness: tool.id,
        ...(model ? { model } : {}),
        ...(effort && efforts.includes(effort) ? { effort } : {}),
        ...(mode.id ? { mode: mode.id } : {}),
      }
    : null;
  const dangerousMode = !!tool && tool.modes.some((m) => m.id === mode.id && m.dangerous);
  // v1.426.0 review (lane B): the words never claim what the chips do not do.
  // A folder's tool that cannot start here (signed out, not installed, not
  // listed) is NOT used — Chat › Code's twin says so for a model that cannot
  // answer; this one said "start with: Codex" over a Claude Code chip. Same
  // for a model the tool no longer offers. A chip the user picked is theirs
  // (nothing to say: the save press beside the words offers to change them).
  const defaultsNotUsed = (() => {
    if (!toolDefaults || !tools || !tool) return "";
    const want = tools.find((x) => x.id === toolDefaults.harness) ?? null;
    if (tool.id !== toolDefaults.harness) {
      if (touched.current.tool) return "";
      if (want && !toolUnavailable(want)) return "";
      return ` ${toolLabel(toolDefaults.harness, tools)} cannot start right now, so ${tool.label} does.`;
    }
    if (toolDefaults.model && !touched.current.model && !tool.models.some((m) => m.id === toolDefaults.model))
      return ` ${toolDefaults.model} is not offered by ${tool.label} right now, so its default model does.`;
    return "";
  })();
  const offerSave = !!folder && !!chosenDefaults && !dangerousMode && !sameToolDefaults(chosenDefaults, toolDefaults);

  async function saveDefaults() {
    if (!folder || !chosenDefaults) return;
    setDefaultsNote(null);
    try {
      await saveFolderDefaults(folder, "tool", chosenDefaults);
    } catch (e) {
      setDefaultsNote(errorWords(e, "The defaults were not saved."));
    }
  }

  const toolWords = !tools
    ? toolsError
      ? "No coding tools"
      : "Looking for coding tools…"
    : tool
      ? tool.label
      : noToolInstalled(tools)
        ? "No coding tool on this PC"
        : "No coding tool ready";
  const accountName = noAccount
    ? "No account can start it"
    : (choices.find((a) => a.id === account)?.name ?? "Choose an account");

  return (
    <div data-testid="code-start" className="flex h-full flex-col justify-center overflow-y-auto px-4 py-6">
      <div className={`${HARNESS_COLUMN} w-full space-y-2`}>
        <p className="flex items-center gap-2 px-1 text-[14px] text-zinc-300">
          <Code2 size={16} aria-hidden="true" className="text-zinc-500" />
          Start a session with {toolChoiceWords(tools)}
        </p>
        <div
          data-testid="code-start-composer"
          className="relative rounded-[20px] bg-ink-800 shadow-card shadow-[0_0_0_0.5px_rgb(var(--white)/0.12)]"
          onDragOver={(e) => {
            if (e.dataTransfer?.types?.includes("Files")) e.preventDefault();
          }}
          onDrop={(e) => {
            const dropped = Array.from(e.dataTransfer?.files ?? []);
            if (!dropped.length) return;
            e.preventDefault();
            void att.add(dropped);
          }}
        >
          {/* v1.557.0: the tool's own `/` commands and skills, above the box. */}
          {menuOpen && menuRows.length > 0 ? (
            <ul
              role="listbox"
              aria-label={`${tool?.label ?? "The coding tool"}'s commands`}
              data-testid="code-start-slash-menu"
              className="absolute bottom-full left-0 z-20 mb-2 max-h-64 w-full overflow-auto rounded-xl bg-ink-800 p-1 shadow-card"
            >
              {menuRows.map((cmd, i) => (
                <li key={cmd.name}>
                  <button
                    type="button"
                    role="option"
                    aria-selected={i === menuIndex}
                    data-testid={`code-start-command-${cmd.name}`}
                    ref={(el) => {
                      if (i === menuIndex) el?.scrollIntoView?.({ block: "nearest" });
                    }}
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => pickSlash(cmd)}
                    className={`flex w-full items-baseline gap-2 rounded-lg px-2.5 py-1.5 text-left text-[13px] ${
                      i === menuIndex ? "bg-white/[0.06] text-zinc-100" : "text-zinc-300"
                    }`}
                  >
                    <CommandRowBody cmd={cmd} hint={listed.hints[cmd.name]} />
                  </button>
                </li>
              ))}
            </ul>
          ) : menuWords ? (
            <p
              data-testid="code-start-slash-status"
              role="status"
              className="absolute bottom-full left-0 mb-2 rounded-xl bg-ink-800 px-3 py-2 text-[12px] text-zinc-500 shadow-card"
            >
              {menuWords}
            </p>
          ) : atToken ? (
            <AtMenu
              listId={atListId}
              rows={atList.rows}
              more={atList.more}
              active={activeAtRow}
              loading={atLoading}
              failed={folderFiles.failed}
              onPick={pickAt}
              onHover={setAtActive}
            />
          ) : null}
          <PickedChips
            skill={null}
            files={atFiles}
            onRemoveSkill={() => {}}
            onRemoveFile={(i) => setAtFiles((cur) => cur.filter((_, k) => k !== i))}
          />
          <AttachmentChips files={att.files} uploading={att.uploading} onRemove={att.remove} />
          {att.problem ? (
            <p data-testid="code-start-attach-problem" role="alert" className="px-3 pt-1 text-[12px] text-tone-warn">
              {att.problem}
            </p>
          ) : null}
          <textarea
            ref={boxRef}
            data-testid="code-start-box"
            aria-label="Describe a task or ask a question"
            placeholder="Describe a task or ask a question"
            rows={3}
            value={text}
            disabled={busy}
            onChange={(e) => {
              setText(e.target.value);
              setCaret(e.target.selectionStart ?? e.target.value.length);
              setSlashNote(null);
              setAtDismissed(false);
            }}
            onSelect={(e) => setCaret(e.currentTarget.selectionStart ?? e.currentTarget.value.length)}
            onKeyDown={onKey}
            onPaste={(e) => {
              // A pasted picture is attached; pasted text is typed.
              const pasted = pastedFiles(e.clipboardData);
              if (!pasted.length) return;
              e.preventDefault();
              void att.add(pasted, { pasted: true });
            }}
            className={HARNESS_COMPOSER_BOX}
          />
          {/* v1.457.0: the choices sit INSIDE the card, on the box's own bottom
              row, as Chat › Code's start box does: the tool and its mode on the
              left, the model, effort and Send on the right. Only the folder and
              quiet notes stay under the card. */}
          <div data-testid="code-start-row" className="flex min-w-0 flex-wrap items-center gap-1 px-2 pb-2">
              <AttachButton onPick={(picked) => void att.add(picked)} disabled={busy} />

            <div>
              <ModelPicker
                tools={tools}
                value={{ tool: toolId, model, effort }}
                recordFolder={folder}
                onChange={(field, next) => {
                  if (field === "tool") chooseTool(next);
                  else if (field === "model") {
                    touched.current.model = true;
                    setModel(next);
                  } else {
                    touched.current.effort = true;
                    setEffort(next);
                  }
                }}
                closeAfterTool={(t) => asksForAccount(t)}
                disabled={busy}
                testId="code-start"
                emptyLabel={toolWords}
                defaultEffortLabel="Default effort"
                invalid={["tool", "model", "effort"].includes(chipProblem?.field ?? "")}
                onOpen={() => {
                  setAccountOpen(false);
                  onPickerOpen?.();
                }}
                shortcut
                toolConfigAction={(t) =>
                  t.id === "pi"
                    ? { label: "Configure Pi", testId: "code-start-configure-pi", onOpen: () => setPiConfigOpen(true) }
                    : null
                }
                toolExtra={(t) => {
                  // v1.445.0: a signed-out tool with the app's one-press Sign
                  // in offers it right under its row.
                  const press = toolSignedOut(t) ? toolSignInProvider(t.id) : "";
                  return press ? (
                    <div data-testid={`code-start-tool-signin-${t.id}`} className="px-1.5 pb-1.5 text-center text-[12px] text-zinc-500">
                      <CliSignInPress provider={press} variant="inline" testIdPrefix="code-start-menu" />
                    </div>
                  ) : null;
                }}
              />
              <ChipProblem field="tool" problem={chipProblem} />
            </div>
            {/* Remote: asks for your OK also go to your phone (lib/remoteAsks). */}
            <RemoteChip testId="code-start-remote" />

            {showAccount ? (
              <div ref={accountBoxRef} className="relative">
                <button
                  ref={accountBtnRef}
                  type="button"
                  data-testid="code-start-account"
                  aria-haspopup="menu"
                  aria-expanded={accountOpen}
                  disabled={busy || !!noAccount}
                  onClick={() => {
                    setAccountOpen((v) => !v);
                  }}
                  title={noAccount ?? `The ${tool?.label ?? ""} account this session runs on`}
                  className={CHIP_BTN}
                >
                  <UserRound size={13} aria-hidden="true" className="shrink-0" />
                  <span className="truncate">{accountName}</span>
                  <ChevronDown size={12} aria-hidden="true" className="shrink-0" />
                </button>
                <ChipProblem field="account" problem={chipProblem} />
                {accountOpen ? (
                  <div
                    ref={accountMenuRef}
                    role="menu"
                    aria-label={`Which ${tool?.label ?? ""} account?`}
                    data-testid="code-start-account-menu"
                    style={accountShift ? { transform: `translateX(${accountShift}px)` } : undefined}
                    className={MENU}
                    onKeyDown={(e) => {
                      if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                      if (e.key === "Escape") {
                        e.preventDefault();
                        setAccountOpen(false);
                        accountBtnRef.current?.focus();
                      }
                    }}
                  >
                    <p className="px-2.5 pb-1 pt-1.5 text-[12px] text-zinc-500">Which {tool?.label} account?</p>
                    {choices.map((a) => {
                      const st = accountStatusWords(a.status);
                      return (
                        <button
                          key={a.id}
                          type="button"
                          role="menuitemradio"
                          aria-checked={a.id === account}
                          data-testid={`code-start-account-${a.id}`}
                          disabled={!st.usable}
                          onClick={() => {
                            setAccount(a.id);
                            setAccountOpen(false);
                            boxRef.current?.focus({ preventScroll: true });
                          }}
                          className={`${MENU_ROW} ${a.id === account ? "text-zinc-100" : "text-zinc-300"}`}
                        >
                          <span className="mt-0.5 w-3.5 shrink-0">{a.id === account ? <Check size={13} aria-hidden="true" /> : null}</span>
                          <span className="min-w-0">
                            <span className="block truncate">{a.name}</span>
                            {st.words ? <span className="block text-[12px] text-zinc-500">{st.words}</span> : null}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                ) : null}
              </div>
            ) : null}

            {tool ? (
              <ModeChip
                tool={tool}
                value={mode.id}
                onChange={(id, confirm) => {
                  touched.current.mode = true;
                  setMode({ id, confirm });
                }}
                disabled={busy}
                active={active}
                testId="code-start-mode"
              />
            ) : null}
            <ChipProblem field="mode" problem={chipProblem} />


            <div className="ml-auto flex min-w-0 flex-wrap items-center justify-end gap-1">
              <button
                type="button"
                data-testid="code-start-send"
                disabled={!ready}
                onClick={() => void start()}
                aria-label="Start the session and send"
                title={startWhy ?? "Send (Enter)"}
                className="grid h-8 w-8 place-items-center rounded-full bg-accent text-ink-950 transition-opacity disabled:opacity-40"
              >
                {busy ? <Loader2 size={14} className="animate-spin" /> : <ArrowUp size={15} aria-hidden="true" />}
              </button>
            </div>
            <ChipProblem field="model" problem={chipProblem} />
            <ChipProblem field="effort" problem={chipProblem} />
          </div>
        </div>

        <div data-testid="code-start-chips" className="flex min-w-0 flex-wrap items-center gap-x-1 gap-y-1 px-1">
          <FolderChip
            folder={folder}
            onPick={(p) => {
              setFolder(p);
              setFolderProblem(null);
            }}
            onClear={() => {
              setFolder(null);
              setFolderProblem(null);
            }}
            problem={folderProblem}
            disabled={busy}
            startAt={startFolder ?? startAt}
            noFolderTitle={
              workRoot
                ? `No folder: the session gets a folder of its own in ${workRoot} with your first message.`
                : "No folder: the session gets a folder of its own with your first message."
            }
            testId="code-start-folder"
          />

          {tool && tool.ownSignIn ? (
            <span
              data-testid="code-start-account-own"
              title={ownSignInTitle(tool.id, tools)}
              className="inline-flex h-7 items-center gap-1.5 px-2 text-[12px] text-zinc-500"
            >
              <UserRound size={13} aria-hidden="true" />
              {ownSignInWords(tool.id, tools)}
            </span>
          ) : null}
          {tool && (tool.modelsReading || tool.modelsNote) ? (
            <span
              data-testid="code-start-models-note"
              data-state={!tool.modelsNote && modelsGaveUp ? "gave-up" : undefined}
              role="status"
              className={`px-1 text-[12px] ${tool.modelsNote || modelsGaveUp ? "text-tone-warn" : "text-zinc-500"}`}
            >
              {tool.modelsNote ? (
                tool.modelsNote
              ) : modelsGaveUp ? (
                <>
                  {modelsUnreadWords(tool.label)}{" "}
                  {onRereadModels ? (
                    <button
                      type="button"
                      data-testid="code-start-models-retry"
                      onClick={onRereadModels}
                      className="rounded-sm text-accent-soft underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
                    >
                      {TRY_AGAIN_WORDS}
                    </button>
                  ) : null}
                </>
              ) : (
                modelsReadingWords(tool.label)
              )}
            </span>
          ) : null}
        </div>

        {/* Next leaps 04-a (build-out plan R2.1): what was done in this
            folder last time, with Continue (the session starts with one
            fixed sentence, named after the work it continues). The user's
            own coding tool is told only that sentence, never what the card
            lists, and the card says so under Continue. Steps aside while the
            box holds words or files, a file still going up included (a
            Continue held for an upload would go WITH that file). */}
        <div data-testid="code-start-pick-up" className="px-1 empty:hidden">
          <PickUpCard
            folder={folder}
            tool
            hidden={!!text.trim() || att.files.length > 0 || att.uploading}
            disabled={busy || !tool || !!unavailable}
            onContinue={(card) => start(CONTINUE_SENTENCE, continuedTitle(card))}
          />
        </div>

        {canBranch && folderDefaults !== null && !folderDefaultsFailed && !branchAnswer ? (
          <div
            data-testid="code-start-branch-offer"
            role="group"
            aria-label={BRANCH_OFFER}
            className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 px-2 text-[12px] text-zinc-400"
          >
            <span className="min-w-0 break-words text-zinc-300">{BRANCH_OFFER}</span>
            <button
              type="button"
              data-testid="code-start-branch-yes"
              disabled={busy}
              onClick={() => void answerBranch("branch")}
              title={branchOfferWords(folderGit?.info?.branch ?? "")}
              className="rounded-md px-1.5 py-0.5 text-zinc-200 hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
            >
              {BRANCH_OFFER_YES}
            </button>
            <button
              type="button"
              data-testid="code-start-branch-no"
              disabled={busy}
              onClick={() => void answerBranch("folder")}
              className="rounded-md px-1.5 py-0.5 text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
            >
              {BRANCH_OFFER_NO}
            </button>
            <span className="basis-full text-[11px] text-zinc-500">{branchOfferWords(folderGit?.info?.branch ?? "")}</span>
          </div>
        ) : canBranch && branchAnswer ? (
          <label
            data-testid="code-start-branch"
            className={`group flex min-w-0 cursor-pointer items-start gap-2 rounded-2xl border px-3 py-1.5 text-[12px] transition-colors focus-within:ring-1 focus-within:ring-accent/60 ${
              onBranch
                ? "border-accent/40 bg-accent/[0.1] text-zinc-100"
                : "border-white/[0.08] bg-white/[0.03] text-zinc-300 hover:bg-white/[0.06]"
            } ${busy ? "opacity-75" : ""}`}
          >
            <input
              type="checkbox"
              data-testid="code-start-branch-switch"
              checked={onBranch}
              disabled={busy}
              onChange={(e) => {
                branchTouched.current = true;
                setOnBranch(e.target.checked);
              }}
              className="sr-only"
            />
            <GitBranch
              size={13}
              aria-hidden
              className={`mt-0.5 shrink-0 ${onBranch ? "text-accent-soft" : "text-zinc-500"}`}
            />
            <span className="min-w-0">
              {BRANCH_SWITCH}
              <span className="block text-[11px] text-zinc-500">
                {branchSwitchWords(onBranch, folderGit?.info?.branch ?? "")}
              </span>
            </span>
          </label>
        ) : null}
        {branchNote ? (
          <p role="alert" data-testid="code-start-branch-problem" className="px-2 text-[12px] text-tone-danger">
            {branchNote}
          </p>
        ) : null}
        {folder && (defaultsWords || offerSave || defaultsNote) ? (
          <p data-testid="code-start-folder-defaults" className="flex flex-wrap items-center gap-x-2 px-2 text-[12px] text-zinc-500">
            {defaultsWords ? (
              <span data-testid="code-start-folder-defaults-words">
                {usingDefaultsLine(folderBaseName(folder), defaultsWords)}
                {defaultsNotUsed}
              </span>
            ) : null}
            {offerSave ? (
              <button
                type="button"
                data-testid="code-start-save-defaults"
                disabled={busy}
                onClick={() => void saveDefaults()}
                className="rounded-md px-1 text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
              >
                {SAVE_DEFAULTS_LABEL}
              </button>
            ) : null}
            {defaultsNote ? (
              <span role="alert" className="text-tone-danger">
                {defaultsNote}
              </span>
            ) : null}
          </p>
        ) : null}
        {toolsError ? (
          <p role="alert" data-testid="code-start-tools-error" className="px-2 text-[12px] text-tone-danger">
            {toolsError}
          </p>
        ) : stuck && tools ? (
          <NoToolHelp tools={tools} />
        ) : unavailable ? (
          <p data-testid="code-start-unavailable" className="px-2 text-[12px] text-zinc-500">
            {unavailable}
          </p>
        ) : noAccount ? (
          <p data-testid="code-start-no-account" className="px-2 text-[12px] text-zinc-500">
            {noAccount}
          </p>
        ) : startWhy === START_NEEDS_ACCOUNT ? (
          // v1.450.0 (Wave D, item 38): the one reason not drawn elsewhere.
          <DisabledNote why={startWhy} testId="code-start-why" className="px-2" />
        ) : null}
        {slashNote ? (
          <p data-testid="code-start-slash-note" role="status" className="px-2 text-[12px] text-zinc-500">
            {slashNote}
          </p>
        ) : null}
        {error ? (
          <p role="alert" data-testid="code-start-error" className="px-2 text-[12px] text-tone-danger">
            {error}
          </p>
        ) : null}
        {/* v1.445.0: the two Code views point at each other (said once: the
            no-tool help above already offers Chat › Code). v1.801.0: quiet
            "Coding tool updates…" trigger sits on the same muted footer line. */}
        {stuck ? (
          onOpenCliUpdates ? (
            <div className="px-2">
              <button
                type="button"
                data-testid="code-start-cli-updates"
                onClick={onOpenCliUpdates}
                className="rounded-sm text-[12px] text-zinc-500 transition-colors hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
              >
                Coding tool updates…
              </button>
            </div>
          ) : null
        ) : (
          <div className="flex flex-wrap items-center justify-between gap-2 px-2">
            <ToChatCodeLine className="" />
            {onOpenCliUpdates ? (
              <button
                type="button"
                data-testid="code-start-cli-updates"
                onClick={onOpenCliUpdates}
                className="rounded-sm text-[12px] text-zinc-500 transition-colors hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
              >
                Coding tool updates…
              </button>
            ) : null}
          </div>
        )}
      </div>
      <PiConfigModal
        open={piConfigOpen}
        onClose={() => setPiConfigOpen(false)}
        onSaved={() => onConfigSaved?.()}
      />
    </div>
  );
}

export default StartComposer;
