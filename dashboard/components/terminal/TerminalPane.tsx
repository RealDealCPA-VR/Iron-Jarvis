"use client";

// A single live terminal pane: an xterm.js terminal attached over a WebSocket
// to one daemon shell session. xterm itself is imported dynamically inside the
// effect so it never runs during SSR / `next build`.

import { Fragment, createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import "@xterm/xterm/css/xterm.css";
import {
  Check,
  ChevronDown,
  ClipboardCopy,
  Code2,
  CornerDownLeft,
  ExternalLink,
  Image as ImageIcon,
  Layers,
  Loader2,
  Paperclip,
  Play,
  Eraser,
  Plug,
  PlugZap,
  Rocket,
  Sparkles,
  Terminal as TerminalIcon,
  Workflow,
  X,
} from "lucide-react";
import { ApiError, get, patch, post } from "@/lib/api";
import { Modal, hasOpenModal } from "@/components/Modal";
import { waitForStableSize } from "@/lib/layout";
import {
  CLI_IMAGE_BUDGET_BYTES,
  fileToBase64,
  imageFilesFromDrop,
  imageItemsFromPaste,
  shrinkToFit,
} from "@/lib/snippet";
import { VoiceInput, appendDictation } from "@/components/VoiceInput";
import { outputNotifyAt } from "@/components/terminal/paneStatusCore";
import {
  acquirePaneHost,
  flowWanted,
  type ConnState,
  type PaneHost,
} from "@/components/terminal/paneHost";
import { resizeAllowed } from "@/components/terminal/resizeGate";
import { PANE_TOGGLE_SLOT } from "@/components/terminal/paneViewToggle";
import { useDaemon } from "@/lib/daemon";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { safeExternalUrl } from "@/lib/safeExternalUrl";
import type { AiCli, BrowserStatus, ModelOption, Skill, TerminalInfo } from "@/lib/types";
import { PANE_CAPABILITIES, capabilityStatus } from "@/components/terminal/PaneRail";
import { PaneStateChip, type PaneState } from "@/components/terminal/PaneState";
import {
  CheckFolderButton,
  PaneCheckLine,
  usePaneCheck,
  type PaneCheck,
} from "@/components/terminal/PaneCheck";
import { usePolledApi } from "@/lib/useApi";
import { terminalsHref } from "@/lib/ironProxy";
import {
  LAUNCH_ACCOUNTS_POLL_MS,
  accountTitle,
  cliAccountProvider,
  launchOffer,
  paneAccountsOf,
  type PaneAccount,
  type PaneAccounts,
  type PaneLimit,
  type ResumeFailed,
  type SignInNeeded,
  continuedFromOf,
} from "@/lib/paneAccounts";
import {
  ContinuedFromLine,
  PaneContinue,
  ResumeFailedStrip,
  SignedInStrip,
} from "@/components/terminal/ContinueStrip";
import {
  LaunchAccountRows,
  PaneAccountChip,
  type OpenedPane,
} from "@/components/terminal/PaneAccountChip";
import { paneFrameClass } from "@/components/terminal/paneFrame";
import { modelPickTitle, modelPickWords } from "@/lib/onboarding";
import {
  DETECTING_WORDS,
  DETECT_FAILED_WORDS,
  NONE_FOUND_WORDS,
  TRY_AGAIN_WORDS,
  type DetectState,
} from "@/lib/buildStuck";

type AIResult = {
  reply: string;
  command: string;
  provider: string;
  model: string;
  /** Skill playbooks injected into this answer (names). */
  skills?: string[];
};

/** What "Type it in" may type for a suggested command (third north-star fix
 *  plan, TM14, decision G21): the ONE non-empty line, with no line break, or
 *  null when the suggestion has more than one non-empty line. A line break
 *  typed into a bash-family shell runs that line at once, so a block of
 *  several lines would run before the user's own Enter; such a block is
 *  offered for Copy only. Blank lines around a single command do not count. */
export function oneLineCommand(command: string | null | undefined): string | null {
  const lines = (command ?? "").split(/\r\n|\r|\n/).filter((l) => l.trim() !== "");
  return lines.length === 1 ? lines[0] : null;
}

/** Said beside Copy when a suggestion is more than one line (TM14). */
export const MULTI_LINE_WORDS = "This is more than one line: copy it and run it a line at a time.";

// --- Launch recipes (v1.238.0, D18) ---------------------------------------
// Before this ship a launch was one string typed into a live shell, and the
// menu had nothing to say about what the CLI would be able to DO once it
// started. D18 makes that a recipe: detect the version, verify a method,
// configure it, hand it a pane token — and, when any of that cannot be done,
// "surface incompatibility clearly". A harness that cannot be isolated has to
// say so WHERE THE USER IS STANDING, which is this menu, not a log.
//
// The fields are declared here rather than imported: `lib/types` is another
// lane's file, and every field is optional, so an older daemon (or a type that
// has not caught up) renders the honest "no recipe" case instead of failing to
// compile.

/** `detect_ai_clis()`'s per-CLI recipe row. */
export interface CliRecipe {
  /** "mcp_http" | "mcp_stdio" | "none" — whatever the recipe verified. */
  method?: string;
  ok?: boolean;
  /** Third plan TM5 (G16): the daemon's word on whether the tool reaches
   *  Jarvis's tools from the moment it starts. `false` for a recipe that is
   *  set up but needs a step by hand (Pi's adapter). Absent: an older daemon. */
  ready?: boolean;
  /** User-facing sentences. Never empty when `ok` is false. */
  limitations?: string[];
}

/** Third plan TM5: the boxes a "With Iron Jarvis's tools" launch ticks. */
export interface LaunchTools {
  memory: boolean;
  browser: boolean;
}

/** An AI CLI as the Launch menu sees it once recipes exist. */
export type LaunchCli = AiCli & { version?: string; recipe?: CliRecipe | null };

/** How a verified method reads to a person. Unknown methods print verbatim
 *  rather than being swallowed — a recipe naming a method this build has never
 *  heard of is information, not a reason to say nothing. */
export function recipeMethodWord(method: string): string {
  if (method === "mcp_http") return "over HTTP";
  if (method === "mcp_stdio") return "over stdio";
  return method;
}

/** v1.356.0 (G74): what a working recipe's row says. The method ("over
 *  HTTP", "over stdio") is how it is wired, not what the user gets, so it
 *  rides the row's title (`recipeNote(...).title`). */
export const RECIPE_READY_HEADLINE = "Jarvis tools ready";

/** Third plan TM5: a plain Launch row types the command into THIS terminal,
 *  which can never be given the tools — so it never says "ready". */
export const RECIPE_HERE_HEADLINE = "Starts without Iron Jarvis's tools in this terminal";

/** Third plan TM5: set up, but the tool does not reach the tools on its own. */
export const RECIPE_ONE_MORE_STEP_HEADLINE = "Iron Jarvis's tools need one more step";

/** Can a "With Iron Jarvis's tools" row be pressed at all (the recipe can be
 *  set up on this PC)? Not the same as "ready": Pi's adapter is set up but
 *  needs a step by hand. */
export function recipeCanSetUp(cli: LaunchCli): boolean {
  const r = cli.recipe;
  if (!r || r.ok === false) return false;
  const method = String(r.method ?? "").trim();
  return Boolean(method) && method !== "none";
}

/** The one sentence the CLI I am about to launch has coming to it.
 *  `place` (third plan TM5): "new" = the "With Iron Jarvis's tools" row (a
 *  new terminal, set up); "here" = a plain row that types into this one. */
export function recipeNote(cli: LaunchCli, place: "new" | "here" = "new"): {
  headline: string;
  ready: boolean;
  limitations: string[];
  /** v1.356.0 (G74): how a ready recipe is wired, for the row's title. */
  title?: string;
} {
  const recipe = cli.recipe;
  // No recipe at all: an older daemon, or a catalog entry nobody wrote one for.
  // That CLI is not broken by this work — it simply launches the way it always
  // has, with no Jarvis capabilities, and saying so is cheaper than a mystery.
  if (!recipe) {
    return { headline: "Starts without Iron Jarvis's memory and browser", ready: false, limitations: [] };
  }
  const limitations = (recipe.limitations ?? []).filter((l) => typeof l === "string" && l.trim());
  if (recipe.ok === false) {
    return {
      headline: "Starts without Iron Jarvis's tools on this version",
      ready: false,
      // ok:false with nothing to show would render an empty warning, which
      // reads as "fine". Name the gap instead of implying there is none.
      limitations: limitations.length
        ? limitations
        : ["This version could not be prepared for Jarvis, and it did not say why."],
    };
  }
  const method = String(recipe.method ?? "").trim();
  if (!method || method === "none") {
    return { headline: "Starts without Iron Jarvis's memory and browser", ready: false, limitations };
  }
  if (place === "here") {
    // The caveats of the set-up belong to the row that sets it up.
    return { headline: RECIPE_HERE_HEADLINE, ready: false, limitations: [] };
  }
  if (recipe.ready === false) {
    return {
      headline: RECIPE_ONE_MORE_STEP_HEADLINE,
      ready: false,
      limitations: limitations.length
        ? limitations
        : ["This tool needs a step by hand before it can use Iron Jarvis's tools."],
    };
  }
  return {
    headline: RECIPE_READY_HEADLINE,
    ready: true,
    limitations,
    title: `Iron Jarvis's tools, connected ${recipeMethodWord(method)}`,
  };
}

/** Third plan TM5: which kind of Launch row a `LaunchRecipeNote` sits in —
 *  "here" around the plain rows (typed into this terminal), "new" (the
 *  default) for the "With Iron Jarvis's tools" rows. */
export const RecipePlace = createContext<"new" | "here">("new");

/**
 * The recipe state, rendered INSIDE the Launch row, before the click.
 *
 * Lifted out of the dropdown so it can be mounted on its own: jsdom cannot
 * render an xterm pane, so the house idiom is to unit-test the seam and
 * source-pin the call site (v1.163.0, v1.190.0, v1.194.0).
 */
export function LaunchRecipeNote({ cli, place }: { cli: LaunchCli; place?: "new" | "here" }) {
  const fromMenu = useContext(RecipePlace);
  const note = recipeNote(cli, place ?? fromMenu);
  const tone = note.ready
    ? "text-tone-success/80"
    : note.limitations.length
      ? "text-tone-warn"
      : "text-zinc-500";
  return (
    <span data-testid={`launch-recipe-${cli.id}`} className="block">
      <span className={`block text-[10px] leading-relaxed ${tone}`} title={note.title}>
        {note.headline}
      </span>
      {note.limitations.map((line) => (
        <span key={line} className="block text-[10px] leading-relaxed text-tone-warn">
          {line}
        </span>
      ))}
    </span>
  );
}

/** Third plan TM5: said under the boxes while none is ticked. */
export function toolsNoneTickedWords(label: string): string {
  return `Tick at least one: with none, ${label} would start without Iron Jarvis's tools.`;
}

/** Fourth plan C-TM-2: the account a "With Iron Jarvis's tools" terminal
 *  opens on — the one THIS terminal is on for that tool's provider — and the
 *  value `POST /terminals/launch-with-tools` takes for it (a profile id, or
 *  "default" for this PC's own login, as `/terminals/launch` takes it).
 *  Null when this terminal names no account for that provider (the daemon
 *  picks, as before), so the dialog never names an account it will not send. */
export function toolsAccountOf(
  accounts: PaneAccounts | null | undefined,
  cliId: string,
): { account: PaneAccount; choice: string } | null {
  const provider = cliAccountProvider(cliId);
  const account = provider ? accounts?.[provider] : undefined;
  if (!account) return null;
  const choice = account.id === null || account.source === "default" ? "default" : account.id;
  return { account, choice };
}

/** Fourth plan C-TM-2: the dialog's line naming that account. */
export function opensOnWords(account: PaneAccount): string {
  return `Opens on ${accountTitle(account)}.`;
}

/** Fourth plan TM3: what a terminal opened with Iron Jarvis's tools says
 *  under its header — the row's `tools` (`{note, leftovers, limitations}`):
 *  that nothing was written in its folder, each file an older Iron Jarvis
 *  left there, and the tool's own limitation (Pi's step by hand). Each
 *  sentence once, in that order; [] for a plain terminal (no `tools`). */
export function paneToolsLines(info: unknown): string[] {
  if (!info || typeof info !== "object") return [];
  const raw = (info as { tools?: unknown }).tools;
  if (!raw || typeof raw !== "object") return [];
  const t = raw as { note?: unknown; leftovers?: unknown; limitations?: unknown };
  const out: string[] = [];
  const add = (v: unknown) => {
    if (typeof v !== "string") return;
    const line = v.trim();
    if (line && !out.includes(line)) out.push(line);
  };
  add(t.note);
  if (Array.isArray(t.leftovers)) t.leftovers.forEach(add);
  if (Array.isArray(t.limitations)) t.limitations.forEach(add);
  return out;
}

// The terminals whose tools line was closed with ×, for this window (the
// pane's state does not outlive a return to Build; its terminal does).
const toolsLineDismissed = new Set<string>();

/** Test seam: forget which tools lines were closed. */
export function resetPaneToolsNote() {
  toolsLineDismissed.clear();
}

/** Fourth plan TM3: ONE quiet line under the header of a terminal opened
 *  with Iron Jarvis's tools (the only place these sentences show). Above the
 *  terminal, never over it; × hides it for this window. */
export function PaneToolsNote({ paneId, lines }: { paneId: string; lines: string[] }) {
  const [, setClosed] = useState(0);
  if (lines.length === 0 || toolsLineDismissed.has(paneId)) return null;
  return (
    <div
      role="note"
      data-testid={`pane-tools-note-${paneId}`}
      className="flex shrink-0 items-start gap-2 border-b border-white/[0.06] bg-ink-900/40 px-3 py-1 text-[11px] text-zinc-400"
    >
      <Plug size={12} className="mt-0.5 shrink-0 text-zinc-500" />
      <span className="min-w-0 flex-1">
        {lines.map((line) => (
          <span key={line} className="block">
            {line}
          </span>
        ))}
      </span>
      <button
        type="button"
        aria-label="Dismiss"
        data-testid={`pane-tools-note-close-${paneId}`}
        onClick={() => {
          toolsLineDismissed.add(paneId);
          setClosed((n) => n + 1);
        }}
        className="grid h-5 w-5 shrink-0 place-items-center rounded-md text-zinc-500 hover:bg-white/[0.06]"
      >
        <X size={12} />
      </button>
    </div>
  );
}

/**
 * THE BOXES FIRST (third plan TM5, decision G16). Pressing a "With Iron
 * Jarvis's tools" row shows this, inside the terminal it was pressed in:
 * Memory and Browser (the two a coding tool is really given through Jarvis),
 * all off. Ticking one is the consent; with none ticked Open is off and says
 * why. Open asks the page to make the NEW terminal with those boxes; the
 * daemon sets the tool up and starts it, or answers a sentence, which is
 * shown here (no terminal is left that looks set up).
 */
export function LaunchToolsDialog({
  cli,
  account,
  onOpen,
  onCancel,
}: {
  cli: LaunchCli;
  /** Fourth plan C-TM-2: the account of the terminal it was opened from
   *  (`toolsAccountOf`); the dialog names it and Open sends it. */
  account?: { account: PaneAccount; choice: string } | null;
  /** Resolves to null when the new terminal opened, else the plain sentence.
   *  `account` is the value to send (absent: the daemon picks). */
  onOpen: (tools: LaunchTools, account?: string) => Promise<string | null>;
  onCancel: () => void;
}) {
  const daemonEpoch = useDaemonEpoch();
  const [tools, setTools] = useState<LaunchTools>({ memory: false, browser: false });
  const [access, setAccess] = useState("");
  const [accessFailed, setAccessFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const openBusyRef = useRef(false);
  const statusLoadedRef = useRef(false);
  const cancelRef = useRef(onCancel);
  cancelRef.current = onCancel;
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      openBusyRef.current = false;
    };
  }, []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.isComposing) return;
      if (hasOpenModal() || openBusyRef.current) return;
      e.preventDefault();
      e.stopPropagation();
      cancelRef.current();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);
  // The install's browser setting, read when the boxes are shown (the
  // Capabilities popover's rule): an unknown setting is not a live box;
  // retry on daemon reconnect after a cold-start failure.
  useEffect(() => {
    if (statusLoadedRef.current) return;
    let live = true;
    setAccessFailed(false);
    get<BrowserStatus>("/browser/status")
      .then((s) => {
        if (!live || !mountedRef.current) return;
        statusLoadedRef.current = true;
        setAccess(String(s?.access || "off"));
        setAccessFailed(false);
      })
      .catch(() => {
        if (live && mountedRef.current) setAccessFailed(true);
      });
    return () => {
      live = false;
    };
  }, [daemonEpoch]);
  const boxes = PANE_CAPABILITIES.filter((c) => c.key === "memory" || c.key === "browser");
  const anyTicked = tools.memory || tools.browser;

  async function open() {
    if (!anyTicked || openBusyRef.current || busy) return;
    openBusyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const why = account ? await onOpen(tools, account.choice) : await onOpen(tools);
      if (mountedRef.current && why) setError(why);
    } finally {
      openBusyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  return (
    <div
      role="dialog"
      aria-label={`Open ${cli.label} with Iron Jarvis's tools`}
      data-testid={`launch-tools-${cli.id}`}
      className="absolute right-2 top-11 z-40 w-72 rounded-xl border border-white/10 bg-ink-900/95 p-3 shadow-card backdrop-blur"
    >
      <p className="mb-2 text-[12px] text-zinc-300">
        Open {cli.label} in a new terminal with Iron Jarvis&apos;s tools. Tick what it may use:
      </p>
      {account ? (
        <p data-testid={`launch-tools-account-${cli.id}`} className="-mt-1 mb-2 text-[11px] text-zinc-500">
          {opensOnWords(account.account)}
        </p>
      ) : null}
      <ul className="space-y-1.5">
        {boxes.map((cap) => {
          const on = tools[cap.key as keyof LaunchTools];
          const status = capabilityStatus(cap.key, access, accessFailed, on);
          return (
            <li key={cap.key}>
              <label className="flex cursor-pointer items-start gap-2 text-[12px] text-zinc-200">
                <input
                  type="checkbox"
                  data-testid={`launch-tools-${cli.id}-${cap.key}`}
                  checked={on}
                  disabled={busy || (!status.available && !on)}
                  onChange={() => setTools((t) => ({ ...t, [cap.key]: !t[cap.key as keyof LaunchTools] }))}
                  className="mt-0.5"
                />
                <span>
                  <span className="block">{cap.label}</span>
                  <span className="block text-[11px] text-zinc-500">
                    {status.available ? cap.hint : status.word}
                  </span>
                </span>
              </label>
            </li>
          );
        })}
      </ul>
      {!anyTicked ? (
        <p data-testid={`launch-tools-none-${cli.id}`} className="mt-2 text-[11px] text-zinc-500">
          {toolsNoneTickedWords(cli.label)}
        </p>
      ) : null}
      {error ? (
        <p role="alert" data-testid={`launch-tools-error-${cli.id}`} className="mt-2 text-[11px] text-tone-danger">
          {error}
        </p>
      ) : null}
      <div className="mt-3 flex justify-end gap-2">
        <button
          type="button"
          disabled={busy}
          onClick={onCancel}
          className="rounded-md px-2 py-1 text-[12px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200 disabled:opacity-50"
        >
          Cancel
        </button>
        <button
          type="button"
          data-testid={`launch-tools-open-${cli.id}`}
          disabled={!anyTicked || busy}
          onClick={() => void open()}
          className="rounded-md border border-accent/40 px-2 py-1 text-[12px] font-medium text-accent-soft hover:bg-accent/10 disabled:opacity-50"
        >
          {busy ? "Opening…" : "Open"}
        </button>
      </div>
    </div>
  );
}

/** How long a pane's size must hold still before it is fitted and sent to
 *  the shell (v1.245.0): a dragged edge fires the ResizeObserver dozens of
 *  times a second, and every resize made a running TUI repaint. */
export const RESIZE_SETTLE_MS = 100;

/**
 * THE WAY BACK INTO THE CONVERSATION A RESTART ENDED (v1.245.0).
 *
 * A pane's shell is a child of the daemon, so an app update or a crash ends
 * the Claude/Codex running in it; the pane comes back as a fresh shell in the
 * same folder, and the daemon remembers which CLI was there (`resume_cli`).
 * One click types that CLI's own continue command (`claude --continue`,
 * `codex resume --last`) and presses Enter — the click IS the consent, the
 * command is shown on the button's tooltip, and Dismiss clears the offer.
 * A CLI with no known continue command gets no strip at all, rather than a
 * guess. Exported on its own so it can be tested without xterm.
 */
export function ResumeStrip({
  cliLabel,
  command,
  onResume,
  onDismiss,
}: {
  cliLabel: string;
  command: string;
  onResume: () => void;
  onDismiss: () => void;
}) {
  return (
    <div
      data-testid="resume-strip"
      className="flex shrink-0 items-center gap-2 border-b border-accent/20 bg-accent/[0.06] px-3 py-1 text-[11px] text-accent-soft"
    >
      <Play size={12} className="shrink-0" />
      <span className="min-w-0 flex-1 truncate">
        {cliLabel} was running here before Iron Jarvis restarted.
      </span>
      <button
        type="button"
        onClick={onResume}
        title={`Types “${command}” and presses Enter`}
        className="shrink-0 rounded-md border border-accent/40 px-2 py-0.5 font-medium text-accent-soft transition-colors hover:bg-accent/15"
      >
        Resume
      </button>
      <button
        type="button"
        onClick={onDismiss}
        aria-label="Dismiss the resume offer"
        className="shrink-0 text-zinc-500 transition-colors hover:text-zinc-300"
      >
        <X size={12} />
      </button>
    </div>
  );
}

// --- Screen snippets (v1.194.0) -------------------------------------------
// A ConPTY pane is a BYTE STREAM: there is no image channel to paste into. But
// every AI CLI we launch reads images OFF DISK from a path in the prompt, and
// the daemon runs on this same machine as the CLI child — so a path is genuinely
// shared. Capture → shrink to fit (lib/snippet) → POST the bytes → type the
// returned REFERENCE into the shell. No synthesized paste keystroke: Ctrl+V
// after Win+Shift+S is documented to do nothing in Claude Code on Windows.

/** One image waiting on the pane. It is ALWAYS visible as a chip — including
 *  when it failed, so a refusal can never read as "attached". */
type PendingSnip = {
  id: string;
  name: string;
  /** Byte size of what would actually be sent (post-shrink when ready). */
  bytes: number;
  /** Object URL for the thumbnail; "" until the shrink pipeline finishes. */
  url: string;
  /** True when the shrink pipeline re-encoded the image to fit the budget —
   *  surfaced on the chip, because quietly shrinking a screenshot is a lie. */
  recompressed: boolean;
  status: "preparing" | "ready" | "sending" | "failed";
  error?: string;
  /** The exact bytes that will be POSTed (post-shrink), once ready. */
  file?: File;
};

/** Compact human size for a chip. */
/** H-39: the daemon's own words when it refused a coding tool in this pane
 *  (a sealed room's copy: `PATCH /terminals/{id}` answers 409), else null —
 *  any other failure is not a refusal, and the press goes on as before. */
export function sealedCopyRefusal(err: unknown): string | null {
  return err instanceof ApiError && err.status === 409 && err.message ? err.message : null;
}

export function formatSnipBytes(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return "0 KB";
  if (n < 1024) return `${Math.round(n)} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

/** What the desktop clipboard bridge is telling us about the clipboard's image
 *  flavour. `unreadable` is a REPORTABLE outcome, not an absence — see
 *  `clipImageOutcome`. */
export type ClipImage =
  | { kind: "image"; file: File }
  | { kind: "unreadable" }
  | { kind: "none" };

/**
 * THE Ctrl+V DECISION, as a testable seam.
 *
 * TEXT WINS WHENEVER THE CLIPBOARD CARRIES TEXT. This ordering is the whole
 * point and it is NOT the obvious one: copying a range in Excel (or Word, or an
 * Outlook body) puts a BITMAP on the Windows clipboard ALONGSIDE the text —
 * that is exactly why Paste Special offers "Bitmap"/"Picture". Probing the
 * image side first would turn every "copy some cells, paste into the terminal"
 * into an image chip and the text would never arrive, which is a regression in
 * the thing people do all day. It would also force a synchronous multi-megapixel
 * `toPNG()` on the Electron MAIN process before any text could paste.
 *
 * A Win+Shift+S snip has NO text flavour, so the feature loses nothing: an
 * empty text read falls straight through to the image probe.
 *
 * A failure ANYWHERE (either probe throwing) must still leave the other path
 * working — a broken bridge that swallowed ordinary pasting would be far worse
 * than the missing feature.
 */
export async function resolvePaste(
  readText: () => Promise<string>,
  readImage: () => Promise<ClipImage>,
  onText: (text: string) => void,
  onImage: (file: File) => void,
  onUnreadable: () => void,
): Promise<"image" | "text" | "unreadable" | "nothing"> {
  let text = "";
  try {
    text = await readText();
  } catch {
    text = ""; // clipboard blocked — still worth probing the image side
  }
  if (text) {
    onText(text);
    return "text";
  }
  let image: ClipImage = { kind: "none" };
  try {
    image = await readImage();
  } catch {
    image = { kind: "none" }; // no image path available — nothing to paste
  }
  if (image.kind === "image") {
    onImage(image.file);
    return "image";
  }
  if (image.kind === "unreadable") {
    // The bridge told us there WAS an image and it could not encode it. Doing
    // nothing here is the silent failure this codebase refuses: the user pressed
    // Ctrl+V on a snip and would see no chip, no message, and no keystroke.
    onUnreadable();
    return "unreadable";
  }
  return "nothing";
}

/**
 * Decide whether a NATIVE paste event belongs to the snippet feature.
 *
 * Same rule as `resolvePaste`, enforced on the browser path: Chromium exposes an
 * Excel/Word copy as `text/plain` + `text/html` + the bitmap as a FILE item, so
 * claiming every paste that carries an image file would eat that text paste.
 * Only a paste with NO text flavour is ours.
 */
export function snipFilesFromPaste(e: ClipboardEvent): File[] {
  let text = "";
  try {
    text = e.clipboardData?.getData?.("text/plain") ?? "";
  } catch {
    text = ""; // hostile/absent clipboardData — fall through to the image check
  }
  if (text) return []; // TEXT WINS — xterm pastes it exactly as before
  return imageItemsFromPaste(e);
}

/** True when a drag carries files. ONE predicate shared by dragover and drop:
 *  the pane must never advertise a drop (ring + preventDefault) that it then
 *  hands back to the browser default — in the packaged app that reaches
 *  `will-navigate` → `shell.openExternal(file://…)` and the OS OPENS the file. */
export function dragCarriesFiles(dt: DataTransfer | null | undefined): boolean {
  return Array.from(dt?.types ?? []).includes("Files");
}

/**
 * Normalize whatever the desktop clipboard bridge hands back for an image into
 * a File, or null when the clipboard holds no image.
 *
 * Deliberately shape-tolerant: this crosses the Electron preload boundary
 * (`window.ironjarvis.clipboardReadImage`), which is untyped, and a mismatch
 * here must degrade to "no image, paste text as usual" rather than throw
 * inside a keydown handler and break ordinary pasting.
 */
export function snipFromClipboardImage(value: unknown, name?: string): File | null {
  if (!value) return null;
  const raw =
    typeof value === "string"
      ? value
      : ((value as Record<string, unknown>).png_b64 ??
        (value as Record<string, unknown>).base64 ??
        (value as Record<string, unknown>).b64 ??
        (value as Record<string, unknown>).data);
  if (typeof raw !== "string" || !raw) return null;
  // Tolerate a data: URL as well as bare base64.
  const b64 = raw.includes(",") ? raw.slice(raw.indexOf(",") + 1) : raw;
  try {
    const bin = atob(b64);
    if (!bin.length) return null;
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
    return new File([bytes], name || `snip-${Date.now()}.png`, { type: "image/png" });
  } catch {
    return null; // not base64 — treat as "no image"
  }
}

/**
 * The bridge's answer, classified into the three things it can actually mean.
 *
 * `desktop/main.js` deliberately returns `{error:"unreadable"}` when the
 * clipboard HELD an image that would not encode, with a comment saying it must
 * never be reported as "nothing copied". Collapsing that to `null` (which is
 * what a bare `snipFromClipboardImage` does) throws away the only signal that
 * distinguishes "you copied nothing" from "I couldn't read what you copied".
 */
export function clipImageOutcome(value: unknown, name?: string): ClipImage {
  if (!value) return { kind: "none" };
  const file = snipFromClipboardImage(value, name);
  if (file) return { kind: "image", file };
  const err = typeof value === "object" ? (value as Record<string, unknown>).error : undefined;
  if (typeof err === "string" && err) return { kind: "unreadable" };
  return { kind: "none" };
}

// The terminal itself — its options and theme, its socket, and the filter that
// keeps xterm's answers to REPLAYED queries out of the shell — lives in
// components/terminal/paneHost.ts (v1.243.0), because it now outlives this
// component. That file's header says why.

const frameDecoder = typeof TextDecoder !== "undefined" ? new TextDecoder("utf-8") : null;
const PEEK_DECODE_MAX_BYTES = 4096;

/** Best-effort utf-8 decode of the tail of ONE PTY frame for the page's peek
 *  strip (v1.213.0). Reuses a single TextDecoder and slices at most the last
 *  4 KB so large 128 KB bursts do not stall the main thread. */
function decodeFrame(data: unknown): string {
  if (typeof data === "string") {
    return data.length > PEEK_DECODE_MAX_BYTES ? data.slice(-PEEK_DECODE_MAX_BYTES) : data;
  }
  if (typeof ArrayBuffer !== "undefined" && data instanceof ArrayBuffer) {
    if (!frameDecoder) return "";
    try {
      const view =
        data.byteLength > PEEK_DECODE_MAX_BYTES
          ? new Uint8Array(data, data.byteLength - PEEK_DECODE_MAX_BYTES)
          : new Uint8Array(data);
      return frameDecoder.decode(view);
    } catch {
      return "";
    }
  }
  return "";
}

/** Mint a UUID v4 for launching Claude Code in an existing pane with
 *  `--session-id <uuid>` (matching `POST /terminals/launch`). */
export function newClaudeSessionId(): string {
  const c = typeof crypto !== "undefined" ? crypto : null;
  if (c && typeof c.randomUUID === "function") return c.randomUUID();
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (ch) => {
    const r = (Math.random() * 16) | 0;
    return (ch === "x" ? r : (r & 0x3) | 0x8).toString(16);
  });
}

/** Quote a dropped local file/folder path for safe insertion into a live shell
 *  without control characters (never submits a newline). */
export function quoteTerminalPath(raw: string): string {
  const clean = String(raw ?? "").replace(/[\x00-\x1f\x7f]/g, "").trim();
  if (!clean) return "";
  if (!/[\s"'&|;<>()$*?]/.test(clean)) return clean;
  if (!clean.includes('"')) return `"${clean}"`;
  if (!clean.includes("'")) return `'${clean}'`;
  return `"${clean.replace(/"/g, '\\"')}"`;
}

/** Resolve local filesystem paths for dropped non-image files using Electron's
 *  `window.ironjarvis.pathForFile` bridge (empty list when unavailable). */
export function droppedFilePaths(
  files: File[],
  pathForFile?: (file: File) => string,
): string[] {
  if (!pathForFile || !files.length) return [];
  const out: string[] = [];
  for (const f of files) {
    try {
      const p = quoteTerminalPath(pathForFile(f));
      if (p) out.push(p);
    } catch {
      /* skip unreadable drop item */
    }
  }
  return out;
}

/** Should Shift+Enter emit `ESC CR` (`\x1b\r`) for multiline prompt input?
 *  Only when a coding CLI is active in this pane — leaves plain shells untouched. */
export function isShiftEnterMultiline(
  e: Pick<KeyboardEvent, "key" | "shiftKey" | "ctrlKey" | "metaKey" | "altKey">,
  activeCli: string | null | undefined,
): boolean {
  return Boolean(activeCli) && e.key === "Enter" && e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey;
}

/** Reconcile local `paneCli` when the daemon's `agentCli` prop changes:
 *  seed from a truthy `agentCli`, clear on truthy->falsy exit transitions,
 *  and preserve local `cur` when `agentCli` was never provided (`undefined`). */
export function nextPaneCli(
  cur: string,
  prevAgentCli: string | null | undefined,
  agentCli: string | null | undefined,
): string {
  if (agentCli) return cur || agentCli;
  if (prevAgentCli) return "";
  return cur;
}

const ADOPTABLE_CLIS = new Set([
  "claude",
  "claude-code",
  "codex",
  "pi",
  "opencode",
  "grok",
  "agy",
  "antigravity",
]);

/** Whether a terminal CLI id is one of Build › Code's six supported coding tools. */
export function isAdoptableCli(cli: string | null | undefined): boolean {
  const clean = typeof cli === "string" ? cli.trim().toLowerCase() : "";
  return Boolean(clean && ADOPTABLE_CLIS.has(clean));
}

export function TerminalPane({
  info,
  focused,
  paneName,
  onRenamed,
  onLaunched,
  onLaunchWithCapabilities,
  onOpenedPane,
  onAdoptToCode,
  liveAccounts,
  paneLimit,
  paneResumeFailed,
  paneSignInNeeded,
  paneSignedIn,
  paneState,
  agentCli,
  paneStateLine,
  paneCheck,
  onFocus,
  onClose,
  onWriterReady,
  onOutput,
  parked = false,
  reserveViewToggle = false,
  models = [],
  aiClis = [],
  aiClisState = "ready",
  onRetryAiClis,
  skills = [],
  otherTerminals = [],
}: {
  info: TerminalInfo;
  focused: boolean;
  /** The pane's human handle, when it has one — agents address panes by
   *  it, and it reads better in the header than the shell's name. */
  paneName?: string | null;
  /** Told when the user renames this pane, so the page can update its own
   *  copy without waiting for the next activity poll. */
  onRenamed?: (name: string) => void;
  /** Told which CLI was just launched here, for the same reason. */
  onLaunched?: (cli: string) => void;
  /** Open a NEW pane already prepared for this harness (v1.238.0).
   *  A recipe puts the MCP address and a pane-scoped token into the
   *  harness's ENVIRONMENT, which the daemon merges before the shell is
   *  spawned — so it can only be asked for at pane creation. Launching in
   *  THIS pane types a command into a shell that is already running and
   *  can never receive them, and the token must never be typed, because a
   *  shell keeps history and scrollback.
   *  Third plan TM5 (G16): called with the boxes the user ticked; resolves
   *  to null once the new terminal is open, else the plain sentence shown
   *  beside the boxes. */
  onLaunchWithCapabilities?: (cli: string, tools: LaunchTools, account?: string) => Promise<string | null>;
  /** v1.302.0: Launch → "as <another account>" started a NEW pane on that
   *  account (a running CLI cannot change accounts) — add it and focus it.
   *  Without it the page is reloaded on `/terminals?focus=<id>`. */
  onOpenedPane?: (pane: OpenedPane) => void;
  /** v1.798.0: one-click handoff of a supported running CLI into Build › Code
   *  (`POST /build/app/terminals/{tid}/adopt`). Returns null on success or an
   *  inline error string on failure. */
  onAdoptToCode?: () => Promise<string | null>;
  /** v1.302.0: this pane's accounts with their LIVE state, from the page's
   *  activity poll (`livePaneAccounts`). Absent → the pane row's own. */
  liveAccounts?: PaneAccounts | null;
  /** v1.303.0: the activity row's `limit` — this Claude pane's account ran
   *  out. With an Iron-Proxy account the pane offers "Continue on …". */
  paneLimit?: PaneLimit | null;
  /** v1.303.2: the activity row's `resume_failed` — the account this pane
   *  was continued on refused the carried conversation. */
  paneResumeFailed?: ResumeFailed | null;
  /** v1.303.2: the activity row's `sign_in_needed` — that account's login expired. */
  paneSignInNeeded?: SignInNeeded | null;
  /** v1.303.3: this sign-in pane's login finished (`signedInOf` of its activity row). */
  paneSignedIn?: { title: string } | null;
  /** v1.217.0: what the agent occupying this pane is doing. */
  paneState?: PaneState | null;
  /** Which coding CLI Build believes occupies this pane. */
  agentCli?: string | null;
  paneStateLine?: string | null;
  /** 22-d: the activity row's `check` — "Check this folder" offered, the
   *  check running, its question, or its line (`components/terminal/PaneCheck`). */
  paneCheck?: PaneCheck | null;
  onFocus: () => void;
  onClose: () => void;
  /** v1.207.0: receives this pane's "type into the live shell" writer on
   *  attach, and null on dispose. The writer is the SAME mechanism the
   *  v1.194 snippet path types with (raw text over the attach WebSocket) and
   *  is HONEST when down: writing to a closed/absent socket is a no-op that
   *  returns false, so the caller can tell whether the text landed. */
  onWriterReady?: (write: ((text: string) => boolean) | null) => void;
  /** v1.212.0: fired when this pane's PTY produced NEW output, throttled to
   *  at most one call per ~300ms — the page badges the view toggle so output
   *  isn't missed while the pane shows its chat layer. Not fired during the
   *  post-(re)connect replay window (the scrollback catch-up is old news).
   *  v1.213.0: carries the notifying frame's text (utf-8 best-effort decode)
   *  so the page can peek the last output line; frames suppressed by the
   *  throttle are simply not delivered — the peek is a glimpse, not a log. */
  onOutput?: (chunk: string) => void;
  /** v1.248.0: mounted but not on screen — a rail pane behind the focused
   *  one. Its terminal PARKS in the lot (paneHost.park): the socket, the
   *  buffer and the output badges keep going; nothing renders, nothing holds
   *  a GPU context, and nothing resizes the PTY. */
  parked?: boolean;
  /** v1.329.0: keep an empty slot right before the close button for the
   *  page's Terminal ⇄ Chat toggle, which sits over it IN the header row
   *  (components/terminal/paneViewToggle.ts) instead of over the content. */
  reserveViewToggle?: boolean;
  /** Model catalog for the PER-PANE AI assist picker (from /models). */
  models?: ModelOption[];
  /** AI CLIs detected on this machine, for the "Launch" dropdown. */
  aiClis?: AiCli[];
  /** v1.450.0 (Wave D, item 40): where that read is — still reading, done,
   *  or failed / past its bound (the menu then says it could not check). */
  aiClisState?: DetectState;
  /** Ask for the list again (the failed menu's Try again). */
  onRetryAiClis?: () => void;
  /** The discovered skill library — usable by ANY provider via the AI assist. */
  skills?: Skill[];
  /** All live terminals (self included; filtered here) — lets THIS pane's AI
   *  see what's happening in other panes when the user opts in. */
  otherTerminals?: { id: string; shell: string; cwd: string }[];
}) {
  const router = useRouter();
  const folderCheck = usePaneCheck(info.id, paneCheck);
  const holderRef = useRef<HTMLDivElement | null>(null);
  // The live xterm instance, so we can refocus it after typing a launch command.
  const termRef = useRef<{ focus: () => void } | null>(null);
  // v1.232.0 (audit U13): "Clear scrollback" — wipes this pane's on-screen
  // history and repaints. Client-side only: the shell keeps running and the
  // daemon's own scrollback is untouched. Set once the xterm instance exists.
  const clearRef = useRef<(() => void) | null>(null);
  const [state, setState] = useState<ConnState>("connecting");
  // v1.226.0 (F-D-4): why the pane is "closed" — the shell EXITED (code 4000,
  // nothing to reconnect to) or the link was LOST (retries exhausted). Only
  // the latter offers a Reconnect action.
  const [lostLink, setLostLink] = useState(false);
  // The daemon's reachability per the shared /health poll. The host's
  // reconnect schedule reads it (keep retrying while the daemon is down), and
  // the host outlives this component, so the value is handed over to it.
  const { online: daemonOnline, health } = useDaemon();
  const daemonOnlineRef = useRef(daemonOnline);
  daemonOnlineRef.current = daemonOnline;
  // v1.248.0: flow frames go only to a daemon that understands them — an
  // older one TYPES them into the shell (see paneHost.FLOW_MIN_DAEMON).
  const flowOn = flowWanted(health?.version);
  const flowOnRef = useRef(flowOn);
  flowOnRef.current = flowOn;
  const parkedRef = useRef(parked);
  parkedRef.current = parked;
  const paneFocusedRef = useRef(focused);
  paneFocusedRef.current = focused;
  // Set by the attach effect: this mount's owner token, and "fit, then
  // claim the size" — what an unpark needs once the pane is on screen.
  const ownerRef = useRef<object | null>(null);
  const claimSizeRef = useRef<(() => void) | null>(null);
  // Set by the attach effect: the host's Reconnect (a clean attempt counter on
  // the SAME terminal — the replay lands on it). Null while none is adopted.
  const reconnectRef = useRef<(() => void) | null>(null);
  // This pane's terminal host (v1.243.0, components/terminal/paneHost): the
  // xterm and socket that OUTLIVE this component. Everything that types into
  // the shell — the AI bar's Run, Launch, snippets, the pane chat's writer —
  // goes through its send(), which refuses (false) on a socket that is down.
  const hostRef = useRef<PaneHost | null>(null);
  useEffect(() => {
    if (hostRef.current) hostRef.current.flowEnabled = flowOn;
  }, [flowOn]);
  useEffect(() => {
    if (hostRef.current) hostRef.current.daemonOnline = daemonOnline;
  }, [daemonOnline]);

  // v1.212.0: output notifications for the page's view-toggle badge. The
  // socket effect below runs once per session id while the page hands a
  // fresh onOutput closure each render — read it through a ref at
  // ws.onmessage time so the callback never goes stale. The timestamp ref
  // is the ~300ms throttle's memory (see paneStatusCore.outputNotifyAt).
  const onOutputRef = useRef(onOutput);
  onOutputRef.current = onOutput;
  const lastOutputNotifyRef = useRef(0);

  const mountedRef = useRef(true);
  const paneGenRef = useRef(0);
  const adoptGenRef = useRef(0);
  const aiBusyRef = useRef(false);
  const wfBusyRef = useRef(false);
  const adoptBusyRef = useRef(false);
  const cliLaunchBusyRef = useRef(false);
  const snipSendingRef = useRef(false);
  const ctxCopiedTimerRef = useRef<number | null>(null);
  const launchHintTimerRef = useRef<number | null>(null);
  const snipNoteTimerRef = useRef<number | null>(null);
  const cmdCopiedTimerRef = useRef<number | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      paneGenRef.current += 1;
      adoptGenRef.current += 1;
      if (ctxCopiedTimerRef.current !== null) {
        window.clearTimeout(ctxCopiedTimerRef.current);
        ctxCopiedTimerRef.current = null;
      }
      if (launchHintTimerRef.current !== null) {
        window.clearTimeout(launchHintTimerRef.current);
        launchHintTimerRef.current = null;
      }
      if (snipNoteTimerRef.current !== null) {
        window.clearTimeout(snipNoteTimerRef.current);
        snipNoteTimerRef.current = null;
      }
      if (cmdCopiedTimerRef.current !== null) {
        window.clearTimeout(cmdCopiedTimerRef.current);
        cmdCopiedTimerRef.current = null;
      }
    };
  }, []);

  const prevPaneIdRef = useRef(info.id);
  useEffect(() => {
    if (prevPaneIdRef.current === info.id) return;
    prevPaneIdRef.current = info.id;
    paneGenRef.current += 1;
    adoptGenRef.current += 1;
    aiBusyRef.current = false;
    wfBusyRef.current = false;
    adoptBusyRef.current = false;
    cliLaunchBusyRef.current = false;
    snipSendingRef.current = false;
    setAiBusy(false);
    setWfBusy(false);
    setSnipSending(false);
  }, [info.id]);

  // --- Per-pane AI assist (suggest-only; Run is an explicit click) ---------
  const [aiOpen, setAiOpen] = useState(false);
  const [aiPrompt, setAiPrompt] = useState("");
  const [aiBusy, setAiBusy] = useState(false);
  const [aiError, setAiError] = useState<string | null>(null);
  const [aiResult, setAiResult] = useState<AIResult | null>(null);
  const [choice, setChoice] = useState(""); // "" = the app's default model
  // Skill for the assist: "" = Auto (search the library), "none" = off,
  // anything else = that exact skill. Works with EVERY provider (prompt-side).
  const [skillChoice, setSkillChoice] = useState("");
  // Cross-terminal sharing: other pane ids whose output THIS ask should see.
  const [ctxIds, setCtxIds] = useState<string[]>([]);
  const [ctxOpen, setCtxOpen] = useState(false);
  const [ctxCopied, setCtxCopied] = useState(false);
  const peers = otherTerminals.filter((t) => t.id !== info.id);

  function toggleCtx(id: string) {
    setCtxIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id].slice(-3),
    );
  }

  // Copy this pane's CLEAN context (ANSI-stripped) for pasting into any other
  // AI — a claude/codex CLI in another pane, or anything else.
  async function copyContext(e: React.MouseEvent) {
    e.stopPropagation();
    const gen = paneGenRef.current;
    const encId = encodeURIComponent(info.id);
    try {
      const res = await get<{ text: string }>(`/terminals/${encId}/context`);
      if (!mountedRef.current || gen !== paneGenRef.current) return;
      const bridge = (
        window as unknown as {
          ironjarvis?: { clipboardWriteText?: (t: string) => Promise<unknown> };
        }
      ).ironjarvis;
      if (bridge?.clipboardWriteText) await bridge.clipboardWriteText(res.text);
      else await navigator.clipboard?.writeText?.(res.text);
      if (!mountedRef.current || gen !== paneGenRef.current) return;
      setCtxCopied(true);
      if (ctxCopiedTimerRef.current !== null) window.clearTimeout(ctxCopiedTimerRef.current);
      ctxCopiedTimerRef.current = window.setTimeout(() => {
        ctxCopiedTimerRef.current = null;
        if (mountedRef.current) setCtxCopied(false);
      }, 2500);
    } catch (err) {
      if (!mountedRef.current || gen !== paneGenRef.current) return;
      setAiError(err instanceof ApiError ? err.message : String(err));
      setAiOpen(true);
    }
  }

  async function askAI(e: React.FormEvent) {
    e.preventDefault();
    if (!aiPrompt.trim() || aiBusyRef.current) return;
    aiBusyRef.current = true;
    const gen = paneGenRef.current;
    const encId = encodeURIComponent(info.id);
    setAiBusy(true);
    setAiError(null);
    setAiResult(null);
    try {
      const [provider, model] = choice ? choice.split("::") : ["", ""];
      const res = await post<AIResult>(`/terminals/${encId}/ai`, {
        prompt: aiPrompt.trim(),
        provider,
        model,
        skill: skillChoice,
        include_terminals: ctxIds,
      });
      if (!mountedRef.current || gen !== paneGenRef.current) return;
      setAiResult(res);
    } catch (err) {
      if (!mountedRef.current || gen !== paneGenRef.current) return;
      setAiError(err instanceof ApiError ? err.message : String(err));
    } finally {
      if (gen === paneGenRef.current) {
        aiBusyRef.current = false;
        if (mountedRef.current) setAiBusy(false);
      }
    }
  }

  // Turn THIS session's transcript into a repeatable workflow: the agent builds
  // it server-side, we stash it, then hop to the Workflows editor which loads it.
  const [wfBusy, setWfBusy] = useState(false);
  async function makeWorkflow(e: React.MouseEvent) {
    e.stopPropagation();
    if (wfBusyRef.current) return;
    wfBusyRef.current = true;
    const gen = paneGenRef.current;
    const encId = encodeURIComponent(info.id);
    setWfBusy(true);
    setAiError(null);
    try {
      const [provider, model] = choice ? choice.split("::") : ["", ""];
      const def = await post<{ name: string; description: string; steps: unknown[] }>(
        `/terminals/${encId}/workflow`,
        { provider, model },
      );
      if (!mountedRef.current || gen !== paneGenRef.current) return;
      try {
        sessionStorage.setItem("ij_pending_workflow", JSON.stringify(def));
      } catch {
        /* private mode — the editor just won't auto-load */
      }
      router.push("/workflows");
    } catch (err) {
      if (!mountedRef.current || gen !== paneGenRef.current) return;
      // Surface the reason in the assist bar (e.g. "no output yet").
      setAiError(err instanceof ApiError ? err.message : String(err));
      setAiOpen(true);
    } finally {
      if (gen === paneGenRef.current) {
        wfBusyRef.current = false;
        if (mountedRef.current) setWfBusy(false);
      }
    }
  }

  // --- Launch an installed AI CLI (claude / codex / …) in THIS shell --------
  const [launchOpen, setLaunchOpen] = useState(false);
  const [modelMenuOpen, setModelMenuOpen] = useState(false);
  const modelTriggerRef = useRef<HTMLButtonElement | null>(null);
  const modelMenuRef = useRef<HTMLDivElement | null>(null);
  const closeModelMenu = useCallback((restoreFocus = false) => {
    setModelMenuOpen(false);
    if (restoreFocus) {
      queueMicrotask(() => modelTriggerRef.current?.focus());
    }
  }, []);
  useEffect(() => {
    if (!modelMenuOpen) return;
    const menuEl = modelMenuRef.current;
    const initial =
      menuEl?.querySelector<HTMLButtonElement>('[role="option"][aria-selected="true"]') ??
      menuEl?.querySelector<HTMLButtonElement>('[role="option"]');
    initial?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Escape") {
        if (hasOpenModal()) return;
        e.preventDefault();
        e.stopPropagation();
        closeModelMenu(true);
        return;
      }
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        const opts = Array.from(modelMenuRef.current?.querySelectorAll<HTMLButtonElement>('[role="option"]') ?? []);
        if (!opts.length) return;
        e.preventDefault();
        e.stopPropagation();
        const cur = opts.indexOf(document.activeElement as HTMLButtonElement);
        const next =
          e.key === "ArrowDown"
            ? cur >= 0
              ? (cur + 1) % opts.length
              : 0
            : cur > 0
              ? cur - 1
              : opts.length - 1;
        opts[next]?.focus();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [modelMenuOpen, closeModelMenu]);
  const [launchHint, setLaunchHint] = useState<string | null>(null);
  // H-39: the daemon's words when it refused a coding tool here (a sealed
  // room's copy). Cleared by the next press.
  const [launchRefused, setLaunchRefused] = useState<string | null>(null);
  // v1.798.0: inline busy/error state for one-click "Open in Code view".
  const [adoptBusy, setAdoptBusy] = useState(false);
  const [adoptError, setAdoptError] = useState<string | null>(null);
  const adoptKey = `${info.id}\0${agentCli ?? ""}`;
  const prevAdoptKeyRef = useRef(adoptKey);
  useEffect(() => {
    if (prevAdoptKeyRef.current === adoptKey) return;
    prevAdoptKeyRef.current = adoptKey;
    adoptGenRef.current += 1;
    adoptBusyRef.current = false;
    setAdoptBusy(false);
    setAdoptError(null);
  }, [adoptKey]);
  // WHICH CLI THIS PANE IS RUNNING. launchCli has always known it and threw it
  // away after a 5s toast; the snippet route needs it to format the image
  // reference the way that CLI wants to be handed a path (mirrors Creative
  // Studio's `_studio_cli`). "" = a plain shell — the server falls back to a
  // bare quoted path.
  const [paneCli, setPaneCli] = useState("");
  const [liveCwd, setLiveCwd] = useState<string | null>(null);
  useEffect(() => {
    setLiveCwd(null);
  }, [info.id]);
  const activeCliRef = useRef("");
  activeCliRef.current = agentCli || paneCli;
  const canAdoptToCode = Boolean(onAdoptToCode && isAdoptableCli(agentCli || paneCli));

  async function runAdoptToCode() {
    if (!onAdoptToCode || adoptBusyRef.current) return;
    adoptBusyRef.current = true;
    const gen = adoptGenRef.current;
    setAdoptBusy(true);
    setAdoptError(null);
    try {
      const err = await onAdoptToCode();
      if (!mountedRef.current || gen !== adoptGenRef.current) return;
      if (err) setAdoptError(err);
    } catch (e) {
      if (!mountedRef.current || gen !== adoptGenRef.current) return;
      setAdoptError(e instanceof ApiError && e.message ? e.message : e instanceof Error ? e.message : "Could not open in Code view.");
    } finally {
      if (gen === adoptGenRef.current) {
        adoptBusyRef.current = false;
        if (mountedRef.current) setAdoptBusy(false);
      }
    }
  }
  // The pane's terminal outlives this component (v1.243.0) but this state
  // does not: seed it from what the daemon recorded at launch, and clear it
  // when `agentCli` transitions from truthy back to empty/null (CLI exited)
  // so Shift+Enter does not keep emitting ESC CR into a plain shell.
  const prevAgentCliRef = useRef<string | null | undefined>(agentCli);
  useEffect(() => {
    const prev = prevAgentCliRef.current;
    prevAgentCliRef.current = agentCli;
    setPaneCli((cur) => nextPaneCli(cur, prev, agentCli));
  }, [agentCli]);

  // --- naming this pane (v1.217.0) -----------------------------------------
  const [renaming, setRenaming] = useState(false);
  const [draftName, setDraftName] = useState("");
  const commitRename = useCallback(() => {
    setRenaming(false);
    const next = draftName.trim();
    if (next === (paneName || "")) return;
    // Optimistic: the header shows the new name immediately and the daemon is
    // told after. A rename that waits on a round-trip feels broken on a field
    // the user is still looking at, and the failure mode is cosmetic — the
    // next list refresh restores the truth.
    onRenamed?.(next);
    patch(`/terminals/${encodeURIComponent(info.id)}`, { name: next }).catch(() => {
      /* offline / pane gone — the list poll is the source of truth */
    });
  }, [draftName, paneName, info.id, onRenamed]);
  const installedClis: LaunchCli[] = aiClis.filter((c) => c.installed);
  // Third plan TM5: the CLI whose "With Iron Jarvis's tools" row was pressed —
  // its boxes are shown first (LaunchToolsDialog).
  const [toolsFor, setToolsFor] = useState<LaunchCli | null>(null);

  // --- Accounts (v1.302.0) — see components/terminal/PaneAccountChip ---------
  // Iron-Proxy's accounts are read ONLY while the Launch menu is open (no
  // poller per pane, S-05), and only the LIGHT view (`?discover=0`: no vendor
  // CLI status runs — review F3); off / 404 / no account → today's menu.
  const { data: ironProxySnap } = usePolledApi<unknown>(
    launchOpen ? "/iron-proxy?discover=0" : null,
    LAUNCH_ACCOUNTS_POLL_MS,
  );
  const paneAccounts = liveAccounts !== undefined ? liveAccounts : paneAccountsOf(info);
  function openedPane(pane: OpenedPane) {
    setLaunchOpen(false);
    if (onOpenedPane) onOpenedPane(pane);
    else window.location.assign(terminalsHref(pane.id));
  }
  const notInstalledClis = aiClis.filter((c) => !c.installed);

  function launchCli(cli: AiCli) {
    // Type the launch command WITHOUT a newline — the user presses Enter to
    // actually start it (a last look, same as the AI "Run" suggestion). A
    // shell that is not connected takes nothing, and nothing is recorded.
    if (!hostRef.current?.isOpen || cliLaunchBusyRef.current) return;
    cliLaunchBusyRef.current = true;
    const gen = paneGenRef.current;
    const encId = encodeURIComponent(info.id);
    setLaunchRefused(null);
    // TELL THE DAEMON (v1.217.0) what is about to start: the launch is typed
    // into an already running shell, so the server never learns otherwise.
    // For Claude Code, mint and record `--session-id <uuid>` just like
    // `POST /terminals/launch` so handoff / Continue / Open in Code work.
    // H-39: told FIRST — in a sealed room's copy the daemon says no (409, in
    // its own words) and nothing is typed. Any other failure types as before
    // (the classifier falls back to sniffing — a worse answer, not a wrong one).
    const claudeSessionId = cli.id === "claude" ? newClaudeSessionId() : null;
    const req = claudeSessionId
      ? patch(`/terminals/${encId}`, { agent_cli: cli.id, claude_session_id: claudeSessionId })
      : patch(`/terminals/${encId}`, { agent_cli: cli.id });
    req
      .then(
        () => {
          if (!mountedRef.current || gen !== paneGenRef.current) return;
          typeLaunch(cli, true, claudeSessionId, encId);
        },
        (err: unknown) => {
          if (!mountedRef.current || gen !== paneGenRef.current) return;
          const refused = sealedCopyRefusal(err);
          if (refused) setLaunchRefused(refused);
          else typeLaunch(cli, false, claudeSessionId, encId);
        },
      )
      .finally(() => {
        if (gen === paneGenRef.current) cliLaunchBusyRef.current = false;
      });
  }

  function typeLaunch(
    cli: AiCli,
    recorded: boolean,
    claudeSessionId: string | null = null,
    encId: string = encodeURIComponent(info.id),
  ) {
    const command = claudeSessionId ? `${cli.command} --session-id ${claudeSessionId}` : cli.command;
    if (!hostRef.current?.send(command)) {
      if (recorded) patch(`/terminals/${encId}`, claudeSessionId ? { agent_cli: "", claude_session_id: "" } : { agent_cli: "" }).catch(() => {});
      return;
    }
    setPaneCli(cli.id); // remember it for snippet delivery
    onLaunched?.(cli.id);
    termRef.current?.focus();
    setLaunchHint(cli.label);
    if (launchHintTimerRef.current !== null) window.clearTimeout(launchHintTimerRef.current);
    launchHintTimerRef.current = window.setTimeout(() => {
      launchHintTimerRef.current = null;
      if (mountedRef.current) setLaunchHint(null);
    }, 5000);
  }

  // --- Resume after a restart (v1.245.0) — see ResumeStrip -----------------
  const [resumeGone, setResumeGone] = useState(false);
  const resumeLabel =
    aiClis.find((c) => c.id === info.resume_cli)?.label ?? info.resume_cli ?? "";
  const showResume = Boolean(info.resume_cli && info.resume_command) && !resumeGone;

  function resumeCli() {
    const cli = info.resume_cli;
    const command = info.resume_command;
    // The click IS the consent, so this one presses Enter (Launch leaves that
    // to the user). A shell that is not connected takes nothing; the strip
    // stays up so the click can be made again.
    if (!cli || !command || !hostRef.current?.isOpen || cliLaunchBusyRef.current) return;
    cliLaunchBusyRef.current = true;
    const gen = paneGenRef.current;
    const encId = encodeURIComponent(info.id);
    setLaunchRefused(null);
    // H-39: the daemon is told first; in a sealed room's copy it says no and
    // nothing is typed. Offline or any other failure types as before (the
    // classifier sniffs the CLI back from the scrollback).
    patch(`/terminals/${encId}`, { agent_cli: cli, resume_cli: "" })
      .then(
        () => {
          if (!mountedRef.current || gen !== paneGenRef.current) return;
          typeResume(cli, command);
        },
        (err: unknown) => {
          if (!mountedRef.current || gen !== paneGenRef.current) return;
          const refused = sealedCopyRefusal(err);
          if (refused) setLaunchRefused(refused);
          else typeResume(cli, command);
        },
      )
      .finally(() => {
        if (gen === paneGenRef.current) cliLaunchBusyRef.current = false;
      });
  }

  function typeResume(cli: string, command: string) {
    if (!hostRef.current?.send(`${command}\r`)) return;
    setResumeGone(true);
    setPaneCli(cli);
    onLaunched?.(cli);
    termRef.current?.focus();
  }

  function dismissResume() {
    setResumeGone(true);
    patch(`/terminals/${encodeURIComponent(info.id)}`, { resume_cli: "" }).catch(() => {
      /* offline — the offer returns on the next load, which is harmless */
    });
  }

  // --- Pending screen snippets ---------------------------------------------
  const [snips, setSnips] = useState<PendingSnip[]>([]);
  const [expandedSnip, setExpandedSnip] = useState<string | null>(null);
  const [snipSending, setSnipSending] = useState(false);
  const [snipNote, setSnipNote] = useState<string | null>(null);
  const [dragOver, setDragOver] = useState(false);
  // Every object URL we minted, so unmount can revoke them all.
  const snipUrls = useRef<Set<string>>(new Set());
  useEffect(
    () => () => {
      snipUrls.current.forEach((u) => URL.revokeObjectURL(u));
      snipUrls.current.clear();
    },
    [],
  );

  const dropSnipUrl = (url: string) => {
    if (!url) return;
    snipUrls.current.delete(url);
    try {
      URL.revokeObjectURL(url);
    } catch {
      /* already gone */
    }
  };

  /** Put a FAILED chip on the strip for something that never became a snippet
   *  at all (a clipboard image the app could not read, a non-image drop). The
   *  chip is the honest half of the feature: an attempt that produced nothing
   *  must still be visible and dismissable, not silence. */
  const pushFailedSnip = useCallback((name: string, error: string) => {
    const id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
    setSnips((prev) => [
      ...prev,
      { id, name, bytes: 0, url: "", recompressed: false, status: "failed", error },
    ]);
  }, []);

  /** Take images the user pasted or dropped: chip them immediately (so nothing
   *  happens invisibly), then shrink each to fit the CLI budget. A refusal
   *  stays on screen as a FAILED chip — never a silent disappearance. */
  const acceptSnips = useCallback((files: File[]) => {
    if (!files.length) return;
    for (const file of files) {
      const id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
      const name = file.name || `snip-${Date.now()}.png`;
      setSnips((prev) => [
        ...prev,
        { id, name, bytes: file.size, url: "", recompressed: false, status: "preparing" },
      ]);
      void (async () => {
        try {
          const res = await shrinkToFit(file, CLI_IMAGE_BUDGET_BYTES);
          if (!mountedRef.current) return;
          if (!res.ok) {
            // The two outcomes are different facts and are reported differently:
            // a budget refusal names the limit, a decode failure says it could
            // not READ the image. Either way nothing was attached, and we say so.
            const why =
              res.reason === "too-large"
                ? `Too big to attach — ${res.detail} Nothing was attached.`
                : `Couldn't read this image — ${res.detail} Nothing was attached.`;
            setSnips((prev) =>
              prev.map((s) => (s.id === id ? { ...s, status: "failed", error: why } : s)),
            );
            return;
          }
          const url = URL.createObjectURL(res.file);
          if (!mountedRef.current) {
            try {
              URL.revokeObjectURL(url);
            } catch {
              /* ignore */
            }
            return;
          }
          snipUrls.current.add(url);
          setSnips((prev) =>
            prev.map((s) =>
              s.id === id
                ? {
                    ...s,
                    status: "ready",
                    file: res.file,
                    name: res.file.name || s.name,
                    url,
                    bytes: res.bytes,
                    recompressed: res.recompressed,
                  }
                : s,
            ),
          );
        } catch (err) {
          if (!mountedRef.current) return;
          setSnips((prev) =>
            prev.map((s) =>
              s.id === id
                ? { ...s, status: "failed", error: `Couldn't prepare this image: ${String(err)}` }
                : s,
            ),
          );
        }
      })();
    }
  }, []);

  function removeSnip(id: string) {
    setSnips((prev) => {
      const hit = prev.find((s) => s.id === id);
      if (hit) dropSnipUrl(hit.url);
      return prev.filter((s) => s.id !== id);
    });
    setExpandedSnip((cur) => (cur === id ? null : cur));
  }

  /** Send the ready snippets: POST the bytes to the daemon (which writes them
   *  next to this pane's work and formats a per-CLI reference), then TYPE that
   *  reference into the shell over the pane's own WebSocket. Deliberately NO
   *  trailing "\r" — the user types their sentence around the path. */
  async function sendSnips() {
    if (snipSendingRef.current) return;
    const ready = snips.filter((s) => s.status === "ready" && s.file);
    if (!ready.length) return;
    if (!hostRef.current?.isOpen) {
      setSnips((prev) =>
        prev.map((s) =>
          s.status === "ready"
            ? { ...s, status: "failed", error: "Terminal isn't connected — nothing was attached." }
            : s,
        ),
      );
      return;
    }
    snipSendingRef.current = true;
    const gen = paneGenRef.current;
    const encId = encodeURIComponent(info.id);
    setSnipSending(true);
    try {
      for (const snip of ready) {
        if (!mountedRef.current || gen !== paneGenRef.current) break;
        setSnips((prev) =>
          prev.map((s) => (s.id === snip.id ? { ...s, status: "sending", error: undefined } : s)),
        );
        try {
          const content_b64 = await fileToBase64(snip.file as File);
          if (!mountedRef.current || gen !== paneGenRef.current) break;
          const res = await post<{
            path: string;
            name: string;
            bytes: number;
            reference: string;
            location?: string;
            note?: string;
          }>(`/terminals/${encId}/snippet`, {
            filename: snip.name,
            content_b64,
            cli: paneCli,
          });
          if (!mountedRef.current || gen !== paneGenRef.current) break;
          const live = hostRef.current;
          if (!live || !live.isOpen) {
            setSnips((prev) =>
              prev.map((s) =>
                s.id === snip.id
                  ? {
                      ...s,
                      status: "failed",
                      error: `Saved to ${res.path}, but the terminal dropped — the path was NOT typed in.`,
                    }
                  : s,
              ),
            );
            continue;
          }
          const reference = res.reference || res.path;
          // NO trailing carriage return: typed in, not submitted.
          live.send(reference.endsWith(" ") ? reference : `${reference} `);
          // The daemon prefers the pane's own folder and SAYS SO when it had to
          // fall back to the uploads dir — a CLI confined to its workspace may
          // not be able to read that file, so the user has to know.
          if (res.note) {
            setSnipNote(res.note);
            if (snipNoteTimerRef.current !== null) window.clearTimeout(snipNoteTimerRef.current);
            snipNoteTimerRef.current = window.setTimeout(() => {
              snipNoteTimerRef.current = null;
              if (mountedRef.current) setSnipNote(null);
            }, 10000);
          }
          dropSnipUrl(snip.url);
          setSnips((prev) => prev.filter((s) => s.id !== snip.id));
          termRef.current?.focus();
        } catch (err) {
          if (!mountedRef.current || gen !== paneGenRef.current) break;
          setSnips((prev) =>
            prev.map((s) =>
              s.id === snip.id
                ? {
                    ...s,
                    status: "failed",
                    error: err instanceof ApiError ? err.message : String(err),
                  }
                : s,
            ),
          );
        }
      }
    } finally {
      if (gen === paneGenRef.current) {
        snipSendingRef.current = false;
        if (mountedRef.current) setSnipSending(false);
      }
    }
  }

  function runSuggested() {
    // Type the command into the shell WITHOUT submitting it — the user presses
    // Enter themselves (a last look before anything executes). A shell that is
    // not connected takes nothing, and the suggestion stays on screen.
    // ONE line only, typed with no line break (TM14): a line break would be
    // the Enter this promises to leave to the user.
    const line = oneLineCommand(aiResult?.command);
    if (line === null || !hostRef.current?.send(line)) return;
    setAiResult(null);
    setAiPrompt("");
  }

  // A suggestion of several lines is copied, never typed in (TM14).
  const [cmdCopied, setCmdCopied] = useState(false);
  async function copySuggested() {
    const text = aiResult?.command ?? "";
    if (!text) return;
    try {
      const bridge = (
        window as unknown as {
          ironjarvis?: { clipboardWriteText?: (t: string) => Promise<unknown> };
        }
      ).ironjarvis;
      if (bridge?.clipboardWriteText) await bridge.clipboardWriteText(text);
      else await navigator.clipboard?.writeText?.(text);
      if (!mountedRef.current) return;
      setCmdCopied(true);
      if (cmdCopiedTimerRef.current !== null) window.clearTimeout(cmdCopiedTimerRef.current);
      cmdCopiedTimerRef.current = window.setTimeout(() => {
        cmdCopiedTimerRef.current = null;
        if (mountedRef.current) setCmdCopied(false);
      }, 2500);
    } catch (err) {
      if (!mountedRef.current) return;
      setAiError(err instanceof ApiError ? err.message : String(err));
    }
  }

  useEffect(() => {
    const holder = holderRef.current;
    if (!holder || typeof window === "undefined") return;

    let disposed = false;
    // This mount's claim on the host. A later mount (a Rail ⇄ Canvas flip, a
    // return visit) adopts with its own, and this one's release is then
    // ignored — see PaneHost.adopt.
    const owner = {};
    ownerRef.current = owner;
    let host: PaneHost | null = null;
    let term: import("@xterm/xterm").Terminal | null = null;
    let ro: ResizeObserver | null = null;
    let focusedOnce = false; // steal focus once per mount — a reconnect
    // mid-interaction would close an open dropdown/popup out from under the user

    // v1.207.0: hand the page this pane's "type into the live shell" writer —
    // the SAME mechanism the v1.194 snippet path uses (raw text over the
    // attach WebSocket; the daemon feeds it to the PTY as keystrokes, exactly
    // like term.onData). Registered once per mount and read through hostRef
    // at call time, so it survives reconnects without churning the registry;
    // unregistered (null) in the cleanup below. HONEST when down: the host's
    // send() writes nothing and returns false on a closed/absent socket, so
    // the caller can refuse instead of pretending the command ran.
    const writeToShell = (text: string): boolean => {
      const live = hostRef.current;
      return live ? live.send(text) : false;
    };
    onWriterReady?.(writeToShell);

    // Paste support. A terminal treats Ctrl+V as a control char (0x16), NOT
    // paste — so pasting looks broken. Wire it explicitly. term.paste() respects
    // bracketed-paste mode, so a multi-line prompt inserts as ONE block instead
    // of running line-by-line.
    // Prefer the desktop app's NATIVE clipboard (via the preload IPC bridge) —
    // it's never permission-gated; fall back to the Web Clipboard API in a plain
    // browser.
    const ijBridge = (
      window as unknown as {
        ironjarvis?: {
          clipboardReadText?: () => Promise<string>;
          clipboardWriteText?: (t: string) => Promise<unknown>;
          /** PNG bytes of a clipboard IMAGE, or null (desktop app only). */
          clipboardReadImage?: () => Promise<unknown>;
        };
      }
    ).ironjarvis;
    const readClip = (): Promise<string> =>
      ijBridge?.clipboardReadText
        ? ijBridge.clipboardReadText()
        : navigator.clipboard?.readText?.() ?? Promise.resolve("");
    const writeClip = (t: string): Promise<unknown> =>
      ijBridge?.clipboardWriteText
        ? ijBridge.clipboardWriteText(t)
        : navigator.clipboard?.writeText?.(t) ?? Promise.resolve();
    // Image side of the same bridge. Absent in a plain browser tab (there the
    // native paste EVENT carries the bytes, with no permission prompt), and it
    // must never reject — a throw here would take ordinary text paste with it.
    // Only reached when the clipboard has NO text (see `resolvePaste`), so an
    // Excel copy never pays for a multi-megapixel toPNG() on the main process.
    const readClipImage = (): Promise<ClipImage> =>
      ijBridge?.clipboardReadImage
        ? ijBridge
            .clipboardReadImage()
            .then((v) => clipImageOutcome(v))
            // A REJECTED probe is not an empty clipboard. Mapping it to "none"
            // would make a broken bridge (handler unregistered, or the main
            // process refusing an untrusted sender) look exactly like "you
            // didn't copy an image" — the user presses Ctrl+V, nothing happens,
            // and nothing says why. "unreadable" routes it to the same honest
            // chip a corrupt image gets. Text paste is unaffected either way:
            // this probe only runs on a text-LESS clipboard.
            .catch(() => ({ kind: "unreadable" }) as ClipImage)
        : Promise.resolve({ kind: "none" } as ClipImage);

    const pasteFromClipboard = () => {
      // TEXT FIRST, image only on a TEXT-LESS clipboard (v1.194.0) — see
      // `resolvePaste`. Ordinary pasting is byte-for-byte what it always was.
      void resolvePaste(
        readClip,
        readClipImage,
        (t) => {
          if (term) term.paste(t);
        },
        (img) => acceptSnips([img]),
        () =>
          pushFailedSnip(
            "clipboard image",
            "There was an image on the clipboard but it couldn't be read — nothing was attached.",
          ),
      );
    };
    // A native paste that DOES carry image data (plain browser, right-click
    // paste, Shift+Insert). Capture phase on the holder so we run before
    // xterm's own textarea handler; a paste carrying ANY text is left completely
    // alone — `snipFilesFromPaste` enforces that.
    const onPaste = (e: ClipboardEvent) => {
      const imgs = snipFilesFromPaste(e);
      if (!imgs.length) return; // text (or no image) — xterm handles it as before
      e.preventDefault();
      e.stopPropagation();
      acceptSnips(imgs);
    };
    const onContextMenu = (e: MouseEvent) => {
      // Right-click copies a selection if you have one, else pastes — the
      // familiar Windows-terminal gesture (no browser context menu here).
      e.preventDefault();
      const sel = term?.getSelection();
      if (sel) {
        writeClip(sel).catch(() => {});
        term?.clearSelection();
      } else {
        pasteFromClipboard();
      }
    };
    const onWheel = (e: WheelEvent) => {
      // Guarantee scrollback scrolling on the mouse wheel — capture it here so
      // it can't be swallowed by the container. Only in the NORMAL
      // buffer; full-screen TUI apps (alt-screen) own the wheel themselves.
      if (!term || term.buffer.active.type !== "normal") return;
      e.preventDefault();
      e.stopPropagation();
      const amount = e.deltaMode === 1 ? e.deltaY : e.deltaY / 40; // lines vs px
      const n = Math.trunc(amount);
      term.scrollLines(n !== 0 ? n : e.deltaY > 0 ? 1 : -1);
    };

    const doFit = () => {
      // A parked terminal sits in the lot: fitting it there would size it to
      // the lot, not to its pane (v1.248.0).
      if (host?.isParked) return;
      try {
        host?.fit.fit();
      } catch {
        /* container not measurable yet */
      }
    };

    const sendResize = (force = false) => {
      // v1.232.0: only the PRIMARY attach (visible pane, focused document)
      // may resize the PTY — see resizeGate.ts. A phone or a second tab
      // attaching to the same session must never reflow the desktop's
      // running session; the daemon keeps last-writer semantics.
      if (!resizeAllowed(holder)) return;
      // v1.248.0: a parked pane never resizes the PTY. Its holder is hidden
      // too, but the rule must not rest on that coincidence.
      if (host?.isParked) return;
      if (host && term) {
        // v1.245.0: an unchanged size sends nothing — ConPTY reflows and a
        // running TUI repaints its whole screen on EVERY resize, same-size
        // included. Forced on open (a new attach must claim its size) and on
        // window focus (a phone may have resized the PTY in the meantime).
        const size = `${term.cols}x${term.rows}`;
        if (!force && host.sentSize === size) return;
        const sendCtrl =
          typeof host.sendControl === "function"
            ? (s: string) => host!.sendControl(s)
            : (s: string) => host!.send(s);
        if (sendCtrl(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }))) {
          host.sentSize = size;
        }
      }
    };

    // v1.245.0: a dragged pane or window edge fires the ResizeObserver dozens
    // of times a second, and each fit+resize made the TUI repaint. Fit and
    // resize ONCE, when the size has settled.
    let resizeTimer: ReturnType<typeof setTimeout> | null = null;
    const scheduleFit = () => {
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        resizeTimer = null;
        doFit();
        sendResize();
      }, RESIZE_SETTLE_MS);
    };

    const onWinResize = () => scheduleFit();
    // Becoming the focused window makes this attach the primary one: claim
    // the size then, so a pane opened while the window was in the background
    // (the gate refused its open-time resize) gets its real size on return.
    const onWinFocus = () => {
      doFit();
      sendResize(true);
    };

    // Clipboard shortcuts: Ctrl/Cmd+V and Ctrl+Shift+V paste; Ctrl+Shift+C
    // copies a selection (plain Ctrl+C stays as the interrupt signal). The
    // host runs this through xterm's custom key handler while this pane holds
    // it, and drops it when the pane parks.
    const keyHandler = (e: KeyboardEvent): boolean => {
      if (e.type !== "keydown") return true;
      const mod = e.ctrlKey || e.metaKey;
      if (mod && (e.key === "v" || e.key === "V")) {
        // THE IMAGE CASE HAS TO BE REACHABLE AT ALL (v1.194.0). This handler
        // used to preventDefault() unconditionally, which suppresses the
        // browser's native `paste` event entirely — so image bytes never
        // reached the pane no matter what else we wired up. (Which flavour
        // WINS is decided in `resolvePaste`/`snipFilesFromPaste`: text does.)
        if (ijBridge?.clipboardReadImage) {
          // Desktop app: the native clipboard is only reachable over IPC
          // (navigator.clipboard is permission-gated here). Text first, image
          // only when there is no text — see `resolvePaste`.
          e.preventDefault();
          pasteFromClipboard();
          return false; // don't also send the literal control char
        }
        // Plain browser: let the default paste proceed so `onPaste` above
        // sees the image bytes; a text-only paste falls through to xterm's
        // own paste handling (same term.paste, same bracketed-paste mode).
        return false; // xterm must still not emit the literal ^V
      }
      // v1.245.0: Ctrl+C WITH a selection copies it (the Windows Terminal
      // habit) instead of interrupting the CLI; with nothing selected it is
      // still ^C. Ctrl+Shift+C below keeps copying either way.
      if (mod && !e.shiftKey && (e.key === "c" || e.key === "C") && term?.hasSelection()) {
        e.preventDefault();
        writeClip(term?.getSelection() ?? "").catch(() => {});
        term?.clearSelection();
        return false;
      }
      if (mod && e.shiftKey && (e.key === "c" || e.key === "C")) {
        const sel = term?.getSelection();
        if (sel) {
          e.preventDefault();
          writeClip(sel).catch(() => {});
          return false;
        }
      }
      // Keyboard scrollback — Shift+PageUp / Shift+PageDown.
      if (e.shiftKey && e.key === "PageUp") {
        e.preventDefault();
        term?.scrollPages(-1);
        return false;
      }
      if (e.shiftKey && e.key === "PageDown") {
        e.preventDefault();
        term?.scrollPages(1);
        return false;
      }
      // Shift+Enter inserts a multiline newline (`ESC CR`) inside coding CLIs
      // without altering normal shell Enter behavior.
      if (isShiftEnterMultiline(e, activeCliRef.current)) {
        e.preventDefault();
        host?.send("\x1b\r");
        return false;
      }
      // Classic terminal clipboard bindings: Ctrl+Insert copies, Shift+Insert pastes.
      if (e.ctrlKey && !e.shiftKey && !e.altKey && !e.metaKey && e.key === "Insert") {
        if (term?.hasSelection()) {
          e.preventDefault();
          writeClip(term.getSelection()).catch(() => {});
          term.clearSelection();
          return false;
        }
      }
      if (e.shiftKey && !e.ctrlKey && !e.altKey && !e.metaKey && e.key === "Insert") {
        if (ijBridge?.clipboardReadImage) {
          e.preventDefault();
          pasteFromClipboard();
          return false;
        }
        return false;
      }
      return true;
    };

    (async () => {
      let h: PaneHost;
      try {
        // THE TERMINAL OUTLIVES THIS COMPONENT (v1.243.0). A return visit — or
        // a Rail ⇄ Canvas flip — gets back the SAME xterm on the SAME socket:
        // nothing to replay, nothing to redraw, and the program in the pane
        // never noticed anyone left. Only a first visit builds one.
        h = await acquirePaneHost(info.id);
      } catch {
        return; // the pane was closed while its terminal was being built
      }
      if (disposed) return; // never adopted — it stays parked for the next mount
      host = h;
      term = h.term;
      hostRef.current = h;
      termRef.current = h.term; // expose for launch-command refocus
      const live = h.term; // narrowed here; the closure runs later
      clearRef.current = () => {
        try {
          live.clear();
          live.refresh(0, Math.max(0, live.rows - 1));
        } catch {
          /* disposed */
        }
      };
      h.daemonOnline = daemonOnlineRef.current;
      h.flowEnabled = flowOnRef.current;
      h.keyHandler = keyHandler;
      reconnectRef.current = () => h.reconnectNow();
      h.adopt(holder, owner, {
          onConn: (s, lost) => {
            setState(s);
            setLostLink(lost);
          },
          // The socket (re)opened: claim the size. The daemon's repaint wiggle
          // keys off an attach's first resize.
          onOpen: () => {
            doFit();
            sendResize(true); // a new attach claims its size even when unchanged
          },
          onOutput: (data, replaying) => {
            // Skip throttling and UTF-8 decoding entirely when no callback is listening.
            if (!onOutputRef.current) return;
            // v1.212.0: tell the page NEW output landed (throttled) so a pane
            // showing its chat layer can badge the terminal toggle. Every server
            // frame on this socket IS PTY output — the daemon only sends PTY
            // reads, the scrollback replay, the end-of-replay marker (which the
            // host consumes) and the exit note. The (re)attach replay is skipped
            // EXACTLY (v1.243.0): the daemon ends it with an empty frame and the
            // host says which frames came before it, so `replayGuardUntil` is no
            // longer a guess on the clock — "forever" while replaying, "never"
            // after. The ~300ms throttle and the page's view gate still apply.
            const replayGuardUntil = replaying ? Number.POSITIVE_INFINITY : 0;
            const at = outputNotifyAt(
              data,
              Date.now(),
              lastOutputNotifyRef.current,
              replayGuardUntil,
            );
            if (at !== null) {
              lastOutputNotifyRef.current = at;
              // Decode ONLY the notifying frame (v1.213.0) — the throttle already
              // decided the page wants a glimpse; suppressed frames cost nothing.
              onOutputRef.current?.(decodeFrame(data));
            }
          },
          onCwd: (cwd) => {
            setLiveCwd(cwd);
          },
        }, { parked: parkedRef.current });
      holder.addEventListener("contextmenu", onContextMenu);
      holder.addEventListener("wheel", onWheel, { passive: false, capture: true });
      holder.addEventListener("paste", onPaste, true);

      // FIT BEFORE CONNECT (v1.190.0). The daemon replays the session's whole
      // scrollback the moment a NEW socket opens, at whatever size this
      // terminal has right then — history wrapped into a default 80×24 buffer
      // never recovers, and no later fit can re-wrap it. Waiting for a stable
      // size removes the ordering from luck. A returning host is already
      // connected; the same wait keeps its first fit off a transitional size,
      // which would resize the PTY and make a running TUI redraw for nothing.
      // Capped wait: a hidden pane proceeds rather than hangs.
      await waitForStableSize(holder);
      if (disposed) return;
      doFit();
      h.settle();
      h.start(); // first visit: connect now; a live host: a no-op
      // v1.248.0: fitted and connected at the TRUE size first — the replay
      // must wrap at the pane's width (v1.190.0) — and only then does a pane
      // that is not on screen park its terminal.
      claimSizeRef.current = () => {
        doFit();
        sendResize();
      };
      if (parkedRef.current) h.park(owner);
      else if (h.isOnScreen === false) {
        h.reveal?.(holder, owner);
        sendResize();
      }

      ro = new ResizeObserver(() => scheduleFit());
      ro.observe(holder);
      window.addEventListener("resize", onWinResize);
      window.addEventListener("focus", onWinFocus);

      if (!focusedOnce) {
        // One-shot either way: the shot is CONSUMED even when skipped, so a
        // later reconnect can never steal focus mid-interaction (the
        // original point of focusedOnce). Skipped when the holder isn't
        // actually visible (v1.206.0): a pane restored straight into chat
        // view keeps its terminal mounted under visibility:hidden, and an
        // invisible PTY grabbing keystrokes is a keylogger-shaped bug in
        // the desktop app. offsetParent misses visibility:hidden, so use
        // checkVisibility with the visibility option (both spellings — the
        // dictionary member was renamed checkVisibilityCSS →
        // visibilityProperty); default to visible where the API is absent.
        focusedOnce = true;
        const check = (
          holder as HTMLElement & {
            checkVisibility?: (opts?: Record<string, boolean>) => boolean;
          }
        ).checkVisibility;
        const holderVisible =
          typeof check === "function"
            ? check.call(holder, { checkVisibilityCSS: true, visibilityProperty: true })
            : true;
        if (!parkedRef.current) {
          if (holderVisible) term?.focus();
        }
      }
    })();

    return () => {
      disposed = true;
      onWriterReady?.(null); // this mount is going away — no writer to offer
      reconnectRef.current = null;
      if (ownerRef.current === owner) ownerRef.current = null;
      claimSizeRef.current = null;
      hostRef.current = null;
      termRef.current = null;
      clearRef.current = null;
      window.removeEventListener("resize", onWinResize);
      window.removeEventListener("focus", onWinFocus);
      holder.removeEventListener("contextmenu", onContextMenu);
      holder.removeEventListener("wheel", onWheel, { capture: true } as EventListenerOptions);
      holder.removeEventListener("paste", onPaste, true);
      if (resizeTimer) clearTimeout(resizeTimer);
      ro?.disconnect();
      // PARK, never dispose (v1.243.0): the shell, its socket and every line
      // it prints stay alive for the next visit. Closing the pane is the one
      // thing that ends them (the page's closeTerminal → disposePaneHost).
      host?.release(owner);
    };
    // Re-wire only when the session id changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [info.id]);

  // v1.248.0: a rail pane PARKS while another pane is focused and comes back
  // when it is focused — the SAME terminal on the SAME socket, moved back into
  // its holder, fitted and settled: no replay, no reconnect. Until the attach
  // effect has connected a host there is nothing to move; that effect parks
  // the host itself once it has fitted and started it.
  useEffect(() => {
    const h = hostRef.current;
    const holder = holderRef.current;
    const owner = ownerRef.current;
    if (!h || !holder || !owner || !claimSizeRef.current) return;
    if (parked) {
      h.park(owner);
      return;
    }
    if (!h.isParked) return;
    h.unpark(holder, owner);
    // Focus synchronously on unpark — do NOT wait 2 rAFs (~33ms) for
    // waitForStableSize or initial keystrokes after clicking a rail tab or
    // flipping back from Chat -> Terminal are dropped.
    if (paneFocusedRef.current) h.term.focus();
    let cancelled = false;
    void (async () => {
      await waitForStableSize(holder);
      if (cancelled || hostRef.current !== h || h.isParked) return;
      claimSizeRef.current?.();
      h.settle();
      if (paneFocusedRef.current) h.term.focus();
    })();
    return () => {
      cancelled = true;
    };
  }, [parked]);

  const prevFocusedRef = useRef(focused);
  useEffect(() => {
    const wasFocused = prevFocusedRef.current;
    prevFocusedRef.current = focused;
    if (!wasFocused && focused && !parkedRef.current) {
      const h = hostRef.current;
      if (h && !h.isParked) h.term.focus();
    }
  }, [focused]);

  return (
    <div
      onMouseDown={onFocus}
      // Drop a screenshot anywhere on the pane. A drag carrying no FILES is left
      // entirely alone (no preventDefault), so nothing else changes.
      onDragOver={(e) => {
        if (!dragCarriesFiles(e.dataTransfer)) return;
        e.preventDefault();
        e.stopPropagation();
        setDragOver(true);
      }}
      onDragLeave={(e) => {
        // Only when the pointer actually LEAVES the pane. Keying on target-vs-
        // currentTarget identity left the accept ring stuck on forever whenever
        // the drag exited over a CHILD — and the terminal fills the pane, so
        // that is the normal case, not the edge one.
        const to = e.relatedTarget as Node | null;
        if (!to || !e.currentTarget.contains(to)) setDragOver(false);
      }}
      onDrop={(e) => {
        setDragOver(false);
        // WE ADVERTISED THIS DROP, SO WE CONSUME IT. Same predicate as
        // onDragOver above: it preventDefaulted and rang the pane for any drag
        // carrying files, and handing such a drop back to the browser default
        // reaches Electron's `will-navigate` → `shell.openExternal(file://…)`,
        // i.e. a dropped PDF/exe gets OPENED by the OS. preventDefault comes
        // BEFORE the non-image bail-out for exactly that reason.
        if (!dragCarriesFiles(e.dataTransfer)) return;
        e.preventDefault();
        e.stopPropagation();
        const files = imageFilesFromDrop(e.nativeEvent);
        if (!files.length) {
          const dropped = Array.from(e.dataTransfer?.files ?? []);
          const pathForFile = (
            window as unknown as { ironjarvis?: { pathForFile?: (file: File) => string } }
          ).ironjarvis?.pathForFile;
          const paths = droppedFilePaths(dropped, pathForFile);
          if (paths.length > 0 && hostRef.current?.send(`${paths.join(" ")} `)) {
            termRef.current?.focus();
            return;
          }
          pushFailedSnip(
            dropped[0]?.name || "dropped file",
            dropped.length > 1
              ? "Those aren't images — nothing was attached."
              : "That isn't an image — nothing was attached.",
          );
          return;
        }
        acceptSnips(files);
      }}
      className={`group relative flex h-full flex-col overflow-hidden rounded-2xl border bg-ink-900 transition-colors ${paneFrameClass(Boolean(focused), dragOver)}`}
    >
      {/* Pane header: shell · cwd · connection state · close. v1.369.0: the
          free-form canvas (and its drag handle) is gone; a pane fills its box
          in the rail and in a Build session's terminal tab. */}
      <header
        className={`flex shrink-0 items-center gap-2 border-b border-white/[0.06] bg-ink-900/60 px-3 py-2`}
        data-testid="terminal-pane-header"
      >
        <TerminalIcon
          size={13}
          className={focused ? "text-accent" : "text-zinc-500"}
        />
        {/* THE PANE'S NAME, EDITABLE IN PLACE (v1.217.0). Agents address panes
            by name and the state summary lists them by name, so a name the
            user cannot set is a feature only an API caller has. Editing here
            rather than in a dialog because the name IS the header — a modal to
            change one word would be heavier than the thing it changes. */}
        {renaming ? (
          <input
            autoFocus
            aria-label="Terminal name"
            value={draftName}
            onChange={(e) => setDraftName(e.target.value)}
            onMouseDown={(e) => e.stopPropagation()}
            onBlur={commitRename}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (e.key === "Enter") commitRename();
              // Escape ABANDONS — a rename you cannot back out of makes the
              // field something people avoid clicking.
              if (e.key === "Escape") {
                setDraftName(paneName || "");
                setRenaming(false);
              }
            }}
            placeholder={info.shell}
            className="field w-28 shrink-0 py-0.5 font-mono text-[11px]"
          />
        ) : (
          <button
            type="button"
            data-testid="pane-name"
            onMouseDown={(e) => e.stopPropagation()}
            onClick={() => {
              setDraftName(paneName || "");
              setRenaming(true);
            }}
            title={paneName ? "Rename this terminal" : "Name this terminal"}
            className="shrink-0 cursor-text rounded px-1 font-mono text-[11px] font-semibold text-zinc-200 hover:bg-white/[0.06]"
          >
            {paneName || info.shell}
          </button>
        )}
        {/* WHAT THE AGENT IN HERE IS DOING (v1.217.0). Next to the pane's own
            name, because it is a fact about this pane rather than about the
            connection — the ws state below still answers "is it attached".
            Renders nothing for `unknown`, so a plain shell keeps the header it
            has always had. */}
        {paneState && (
          <PaneStateChip state={paneState} cli={agentCli} line={paneStateLine} />
        )}
        {/* 22-d: offered while the coding tool sits quiet after changing the
            folder; never runs by itself. */}
        {folderCheck.view?.offer ? (
          <CheckFolderButton paneId={info.id} busy={folderCheck.busy} onPress={folderCheck.press} />
        ) : null}
        <PaneAccountChip paneId={info.id} accounts={paneAccounts} agentCli={agentCli || paneCli} />
        <span
          className="min-w-0 flex-1 truncate font-mono text-[11px] text-zinc-500"
          title={liveCwd || info.cwd}
        >
          {liveCwd || info.cwd}
        </span>
        {/* v1.329.0: the pane's tools, as ONE group that gives way first when
            the header is narrow (a phone, a small canvas pane): the model
            picker shrinks, then the group is clipped, so the close button and
            the view toggle's slot after it always stay in the row. */}
        <div className="flex min-w-0 shrink items-center gap-2 overflow-hidden">
        {/* Per-pane AI model — THIS terminal's assist uses THIS model (Phase 3 ghost chip popover). */}
        <button
          ref={modelTriggerRef}
          type="button"
          data-testid="terminal-model-trigger"
          aria-label="AI model for this terminal"
          aria-haspopup="listbox"
          aria-expanded={modelMenuOpen}
          onMouseDown={(e) => e.stopPropagation()}
          onClick={(e) => {
            e.stopPropagation();
            setModelMenuOpen((v) => !v);
          }}
          title={
            choice
              ? (() => {
                  const found = models.find((m) => `${m.provider}::${m.model}` === choice);
                  return found ? modelPickTitle(found) : choice;
                })()
              : "Default model"
          }
          className={`inline-flex h-7 max-w-[10.5rem] shrink items-center gap-1 rounded-md px-1.5 text-[11px] transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
            modelMenuOpen
              ? "bg-white/[0.08] text-zinc-100"
              : "text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200"
          }`}
        >
          <span className="min-w-0 truncate">
            {choice
              ? (() => {
                  const found = models.find((m) => `${m.provider}::${m.model}` === choice);
                  return found ? modelPickWords(found, models) : choice;
                })()
              : "Default model"}
          </span>
          <ChevronDown size={11} aria-hidden className="shrink-0 opacity-70" />
        </button>
        <button
          onClick={(e) => {
            e.stopPropagation();
            setAiOpen((v) => !v);
          }}
          title="Ask AI about this terminal"
          className={`grid h-7 w-7 shrink-0 place-items-center rounded-md transition-colors ${
            aiOpen
              ? "bg-accent/15 text-accent"
              : "text-zinc-500 hover:bg-accent/15 hover:text-accent-soft"
          }`}
        >
          <Sparkles size={13} />
        </button>
        {/* v1.232.0 (audit U13): a visible way out of a garbled replay (the
            one-word-per-line rehydrate) — clear the on-screen history and
            repaint. The shell and the daemon's scrollback are untouched. */}
        <button
          onClick={(e) => {
            e.stopPropagation();
            clearRef.current?.();
            termRef.current?.focus();
          }}
          aria-label="Clear scrollback"
          title="Clear scrollback — wipes this terminal's on-screen history and repaints (the shell keeps running)"
          className="grid h-7 w-7 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-accent/15 hover:text-accent-soft"
        >
          <Eraser size={13} />
        </button>
        <button
          onClick={makeWorkflow}
          disabled={wfBusy}
          title="Turn this session into a repeatable workflow"
          className="grid h-7 w-7 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-accent/15 hover:text-accent-soft disabled:opacity-50"
        >
          {wfBusy ? <Loader2 size={13} className="animate-spin" /> : <Workflow size={13} />}
        </button>
        {canAdoptToCode ? (
          <button
            type="button"
            data-testid={`pane-adopt-code-${info.id}`}
            disabled={adoptBusy}
            onClick={(e) => {
              e.stopPropagation();
              void runAdoptToCode();
            }}
            aria-label="Open in Code view"
            title={
              adoptBusy
                ? "Opening in Code view…"
                : "Open in Code view — continue this session with buttons and cards"
            }
            className="grid h-7 w-7 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-accent/15 hover:text-accent-soft focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-50"
          >
            {adoptBusy ? <Loader2 size={13} className="animate-spin" /> : <Code2 size={13} />}
          </button>
        ) : null}
        <button
          onClick={(e) => {
            e.stopPropagation();
            setLaunchOpen((v) => !v);
          }}
          title="Start a coding tool in this terminal (Claude Code, Codex, …)"
          className={`grid h-7 w-7 shrink-0 place-items-center rounded-md transition-colors ${
            launchOpen
              ? "bg-accent/15 text-accent"
              : "text-zinc-500 hover:bg-accent/15 hover:text-accent-soft"
          }`}
        >
          <Rocket size={13} />
        </button>
        {info.degraded && (
          <span
            title="Basic shell (no full TTY) — commands run, but interactive TUI apps may not render. The full terminal returns after the next app update."
            className="inline-flex shrink-0 items-center rounded-full border border-tone-warn/25 bg-tone-warn/10 px-1.5 py-0.5 text-[9px] font-medium text-tone-warn"
          >
            basic
          </span>
        )}
        <ConnPill state={state} />
        </div>
        {reserveViewToggle ? (
          <span aria-hidden="true" data-testid="pane-toggle-slot" className={PANE_TOGGLE_SLOT} />
        ) : null}
        <button
          onClick={(e) => {
            e.stopPropagation();
            onClose();
          }}
          title="Close terminal"
          className="grid h-7 w-7 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-tone-danger/15 hover:text-tone-danger"
        >
          <X size={13} />
        </button>
      </header>

      {/* Per-pane AI model popover (Phase 3 — replaces native <select>) */}
      {modelMenuOpen && (
        <>
          <button
            type="button"
            aria-hidden
            tabIndex={-1}
            onClick={() => closeModelMenu(true)}
            className="fixed inset-0 z-30 cursor-default"
          />
          <div
            ref={modelMenuRef}
            role="listbox"
            aria-label="AI model for this terminal"
            data-testid="terminal-model-menu"
            className="absolute right-8 top-9 z-40 max-h-72 w-64 overflow-y-auto rounded-xl border border-white/10 bg-ink-900 p-1 shadow-xl shadow-black/40"
          >
            <button
              type="button"
              role="option"
              aria-selected={choice === ""}
              onClick={() => {
                setChoice("");
                closeModelMenu(true);
              }}
              className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-[12px] transition-colors hover:bg-white/[0.06] ${
                choice === "" ? "text-accent-soft" : "text-zinc-300"
              }`}
            >
              <span className="min-w-0 flex-1 truncate">Default model</span>
              {choice === "" ? <Check size={12} aria-hidden className="shrink-0" /> : null}
            </button>
            {models.map((m) => {
              const val = `${m.provider}::${m.model}`;
              const active = choice === val;
              return (
                <button
                  key={val}
                  type="button"
                  role="option"
                  aria-selected={active}
                  title={modelPickTitle(m)}
                  onClick={() => {
                    setChoice(val);
                    closeModelMenu(true);
                  }}
                  className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-[12px] transition-colors hover:bg-white/[0.06] ${
                    active ? "text-accent-soft" : "text-zinc-300"
                  }`}
                >
                  <span className="min-w-0 flex-1 truncate">{modelPickWords(m, models)}</span>
                  {active ? <Check size={12} aria-hidden className="shrink-0" /> : null}
                </button>
              );
            })}
          </div>
        </>
      )}

      {/* Launch dropdown — the AI CLIs actually installed on this machine.
          Picking one TYPES its command into the shell; the user presses Enter. */}
      {launchOpen && (
        <>
          <button
            aria-hidden
            tabIndex={-1}
            onClick={() => setLaunchOpen(false)}
            className="fixed inset-0 z-30 cursor-default"
          />
          <div className="absolute right-2 top-11 z-40 max-h-[70%] w-60 overflow-auto rounded-xl border border-white/10 bg-ink-900/95 p-1 shadow-card backdrop-blur">
            {installedClis.length === 0 && notInstalledClis.length === 0 && (
              // v1.450.0 (Wave D, item 40): "Detecting…" has an end.
              <div data-testid="launch-detect" data-state={aiClisState} className="px-2 py-2 text-[11px] text-zinc-500">
                {aiClisState === "failed" ? (
                  <>
                    {DETECT_FAILED_WORDS}{" "}
                    {onRetryAiClis ? (
                      <button
                        type="button"
                        data-testid="launch-detect-retry"
                        onClick={(e) => {
                          e.stopPropagation();
                          onRetryAiClis();
                        }}
                        className="rounded-sm text-accent-soft underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
                      >
                        {TRY_AGAIN_WORDS}
                      </button>
                    ) : null}
                  </>
                ) : aiClisState === "ready" ? (
                  NONE_FOUND_WORDS
                ) : (
                  DETECTING_WORDS
                )}
              </div>
            )}
            {installedClis.length > 0 && (
              <div className="px-2 pb-0.5 pt-1 text-[10px] font-semibold uppercase tracking-wide text-zinc-500">
                Installed — click to type, then Enter
              </div>
            )}
            {/* Third plan TM5: these rows type into THIS terminal, which can
                never be given the tools — their notes never say "ready". */}
            <RecipePlace.Provider value="here">
            {installedClis.map((c) => {
              const offer = launchOffer(c.id, ironProxySnap);
              return (
                <Fragment key={c.id}>
                  <button
                    onClick={() => {
                      launchCli(c);
                      setLaunchOpen(false);
                    }}
                    className="flex w-full flex-col gap-0.5 rounded-lg px-2 py-1.5 text-left text-[12px] text-zinc-200 transition-colors hover:bg-accent/10 hover:text-accent-soft"
                  >
                    <span className="flex w-full items-center justify-between gap-2">
                      <span className="flex items-center gap-2">
                        <Rocket size={12} className="text-accent-soft/80" />
                        <span className="font-medium">{c.label}</span>
                        {c.version ? (
                          <span
                            data-testid={`launch-version-${c.id}`}
                            className="font-mono text-[10px] text-zinc-600"
                          >
                            {c.version}
                          </span>
                        ) : null}
                      </span>
                      <span className="font-mono text-[10px] text-zinc-500">{c.command.trim()}</span>
                    </span>
                    <LaunchRecipeNote cli={c} />
                  </button>
                  {offer && (
                    <LaunchAccountRows
                      cliId={c.id}
                      cliLabel={c.label}
                      paneId={info.id}
                      paneAccount={paneAccounts?.[offer.provider]}
                      accounts={offer.accounts}
                      onTypeHere={() => {
                        launchCli(c);
                        setLaunchOpen(false);
                      }}
                      onOpened={openedPane}
                    />
                  )}
                </Fragment>
              );
            })}
            </RecipePlace.Provider>
            {/* THE SECOND DOOR (v1.238.0). A recipe hands the harness the MCP
                address and a pane-scoped token through the child ENVIRONMENT,
                which the daemon merges before the shell is spawned. Launching
                above types a command into a shell that is ALREADY RUNNING, so
                it can never receive them — and the token must never be typed,
                because a shell keeps history and scrollback. So the capable
                launch is a NEW pane, and the menu says so rather than quietly
                doing something different from what the row above it does. */}
            {/* Third plan TM5 (G16): every installed CLI that HAS a recipe is
                listed; one whose recipe cannot be set up on this PC is shown
                off, with the daemon's reason instead of "ready". Pressing a
                row shows its boxes first (LaunchToolsDialog). */}
            {onLaunchWithCapabilities && installedClis.filter((c) => c.recipe).length > 0 && (
                <>
                  <div className="px-2 pb-0.5 pt-2 text-[10px] font-semibold uppercase tracking-wide text-zinc-600">
                    With Iron Jarvis's tools (opens a new terminal)
                  </div>
                  {installedClis
                    .filter((c) => c.recipe)
                    .map((c) => (
                      <button
                        key={`cap-${c.id}`}
                        data-testid={`launch-capable-${c.id}`}
                        disabled={!recipeCanSetUp(c)}
                        onClick={() => {
                          setToolsFor(c);
                          setLaunchOpen(false);
                        }}
                        className="flex w-full flex-col gap-0.5 rounded-lg px-2 py-1.5 text-left text-[12px] text-zinc-200 transition-colors hover:bg-accent/10 hover:text-accent-soft disabled:cursor-not-allowed disabled:opacity-70 disabled:hover:bg-transparent disabled:hover:text-zinc-200"
                      >
                        <span className="flex w-full items-center justify-between gap-2">
                          <span className="flex items-center gap-2">
                            <Rocket size={12} className="text-accent-soft/80" />
                            <span className="font-medium">{c.label}</span>
                          </span>
                          <span className="font-mono text-[10px] text-zinc-500">new terminal</span>
                        </span>
                        <LaunchRecipeNote cli={c} />
                      </button>
                    ))}
                </>
              )}
            {notInstalledClis.length > 0 && (
              <div className="px-2 pb-0.5 pt-2 text-[10px] font-semibold uppercase tracking-wide text-zinc-600">
                Not installed
              </div>
            )}
            {notInstalledClis.map((c) => {
              const safeUrl = safeExternalUrl(c.url);
              const trimmedUrl = typeof c.url === "string" ? c.url.trim() : "";
              const installHref = safeUrl && safeUrl === `${trimmedUrl}/` ? trimmedUrl : safeUrl;
              if (!installHref) {
                return (
                  <div
                    key={c.id}
                    title={`${c.label} isn't installed where this PC can find it.`}
                    className="flex w-full items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-left text-[12px] text-zinc-500"
                  >
                    <span>{c.label}</span>
                  </div>
                );
              }
              return (
                <a
                  key={c.id}
                  href={installHref}
                  target="_blank"
                  rel="noopener noreferrer"
                  title={`${c.label} isn't installed where this PC can find it. Get it here.`}
                  className="flex w-full items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-left text-[12px] text-zinc-500 transition-colors hover:bg-white/[0.04]"
                >
                  <span>{c.label}</span>
                  <ExternalLink size={11} />
                </a>
              );
            })}
          </div>
        </>
      )}
      {toolsFor && onLaunchWithCapabilities && (
        <LaunchToolsDialog
          cli={toolsFor}
          account={toolsAccountOf(paneAccounts, toolsFor.id)}
          onCancel={() => setToolsFor(null)}
          onOpen={async (tools, account) => {
            const why = await onLaunchWithCapabilities(toolsFor.id, tools, account);
            if (!why) setToolsFor(null);
            return why;
          }}
        />
      )}
      <PaneToolsNote paneId={info.id} lines={paneToolsLines(info)} />
      <PaneCheckLine
        paneId={info.id}
        view={folderCheck.view}
        busy={folderCheck.busy}
        error={folderCheck.error}
        onRun={folderCheck.run}
        onStop={folderCheck.stop}
        onDismiss={folderCheck.dismiss}
      />
      {showResume && (
        <ResumeStrip
          cliLabel={resumeLabel}
          command={info.resume_command ?? ""}
          onResume={resumeCli}
          onDismiss={dismissResume}
        />
      )}
      <PaneContinue paneId={info.id} accounts={paneAccounts} limit={paneLimit} onOpened={openedPane} />
      <ResumeFailedStrip
        paneId={info.id}
        failed={paneResumeFailed}
        signIn={paneSignInNeeded}
        accounts={paneAccounts}
        continuedFrom={continuedFromOf(info)}
        onOpened={openedPane}
      />
      <ContinuedFromLine paneId={info.id} />
      <SignedInStrip paneId={info.id} signedIn={paneSignedIn} />
      {adoptError && (
        <div
          role="alert"
          data-testid={`pane-adopt-error-${info.id}`}
          className="flex min-w-0 shrink-0 items-start gap-2 border-b border-tone-danger/25 bg-tone-danger/[0.06] px-3 py-1 text-[11px] text-tone-danger"
        >
          <span className="min-w-0 flex-1 break-words">{adoptError}</span>
          <button
            type="button"
            onClick={() => setAdoptError(null)}
            className="shrink-0 underline-offset-2 hover:underline"
          >
            Dismiss
          </button>
        </div>
      )}
      {launchRefused && (
        <div
          role="status"
          data-testid="pane-launch-refused"
          className="flex min-w-0 shrink-0 items-start gap-2 border-b border-tone-warn/20 bg-tone-warn/[0.06] px-3 py-1 text-[11px] text-tone-warn"
        >
          <span className="min-w-0 flex-1 break-words">{launchRefused}</span>
          <button
            type="button"
            onClick={() => setLaunchRefused(null)}
            className="shrink-0 underline-offset-2 hover:underline"
          >
            Dismiss
          </button>
        </div>
      )}
      {launchHint && (
        <div className="flex shrink-0 items-center gap-2 border-b border-accent/20 bg-accent/[0.06] px-3 py-1 text-[11px] text-accent-soft">
          <CornerDownLeft size={12} /> Press <span className="font-semibold">Enter</span> in the
          terminal to start {launchHint}.
        </div>
      )}

      {snipNote && (
        <div
          role="status"
          className="flex shrink-0 items-center gap-2 border-b border-tone-warn/20 bg-tone-warn/[0.06] px-3 py-1 text-[11px] text-tone-warn"
        >
          <ImageIcon size={12} /> Saved outside this folder — {snipNote}
        </div>
      )}

      {/* Pending snippets. Renders ONLY when something is pending — a pane with
          no snippet looks exactly as it did before this feature existed. */}
      {snips.length > 0 && (
        <div
          data-testid="snip-strip"
          className="flex shrink-0 flex-wrap items-center gap-1.5 border-b border-white/[0.06] bg-ink-900/40 px-3 py-1.5"
        >
          {snips.map((s) => (
            <div
              key={s.id}
              className={`flex items-center gap-1.5 rounded-lg border px-1.5 py-1 ${
                s.status === "failed"
                  ? "border-tone-danger/30 bg-tone-danger/[0.07]"
                  : "border-white/10 bg-white/[0.03]"
              }`}
            >
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  if (s.url) setExpandedSnip(s.id);
                }}
                title={s.url ? "See it full size before you send it" : s.name}
                aria-label={`Preview ${s.name}`}
                className="shrink-0 overflow-hidden rounded border border-white/10"
              >
                {s.url ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={s.url} alt={s.name} className="h-8 w-12 object-cover" />
                ) : (
                  <span className="grid h-8 w-12 place-items-center bg-black/40">
                    <ImageIcon size={12} className="text-zinc-600" />
                  </span>
                )}
              </button>
              <span className="flex min-w-0 flex-col leading-tight">
                <span className="max-w-[12rem] truncate font-mono text-[10px] text-zinc-300">
                  {s.name}
                </span>
                <span className="text-[9px] text-zinc-500">
                  {s.status === "preparing"
                    ? "preparing…"
                    : s.status === "sending"
                      ? "attaching…"
                      : formatSnipBytes(s.bytes)}
                  {s.status === "ready" && s.recompressed && (
                    <span
                      title={`Re-encoded to fit under ${formatSnipBytes(CLI_IMAGE_BUDGET_BYTES)} — the CLI would reject the original.`}
                      className="ml-1 text-tone-warn"
                    >
                      · recompressed to fit
                    </span>
                  )}
                </span>
                {s.error && (
                  <span role="alert" className="max-w-[16rem] text-[9px] text-tone-danger">
                    {s.error}
                  </span>
                )}
              </span>
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  removeSnip(s.id);
                }}
                title="Remove this snippet"
                aria-label={`Remove ${s.name}`}
                className="grid h-5 w-5 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-tone-danger/15 hover:text-tone-danger"
              >
                <X size={11} />
              </button>
            </div>
          ))}
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              void sendSnips();
            }}
            disabled={snipSending || state !== "open" || !snips.some((s) => s.status === "ready")}
            title="Saves the image next to this terminal's work and TYPES its path in — press Enter yourself"
            className="btn-accent shrink-0 px-2 py-1 text-[11px]"
          >
            {snipSending ? (
              <Loader2 size={11} className="animate-spin" />
            ) : (
              <Paperclip size={11} />
            )}
            {snipSending ? "Attaching…" : "Insert path"}
          </button>
          {paneCli && (
            <span className="text-[9px] text-zinc-600">for {paneCli}</span>
          )}
        </div>
      )}

      {/* AI assist bar — asks about THIS terminal's recent output; the answer's
          command is only ever TYPED into the shell (never auto-submitted). */}
      {aiOpen && (
        <div className="shrink-0 border-b border-white/[0.06] bg-ink-900/40 px-3 py-2">
          <form onSubmit={askAI} className="flex items-center gap-2">
            <Sparkles size={12} className="shrink-0 text-accent-soft" />
            <input
              type="text"
              value={aiPrompt}
              onChange={(e) => setAiPrompt(e.target.value)}
              placeholder="Ask about this terminal — e.g. “why did that fail?” or “command to list the 5 biggest files”"
              aria-label="Ask AI about this terminal"
              className="field flex-1 py-1 text-[12px]"
            />
            {/* Dictate the request (offline Vosk in the desktop app, Web Speech in
                a browser). Speaking a plain-English ask beats typing shell syntax;
                the AI turns it into a command you still review + Run. */}
            <VoiceInput
              size="sm"
              onTranscript={(chunk) => setAiPrompt((p) => appendDictation(p, chunk))}
            />
            {/* Skill for this ask: Auto searches the whole discovered library
                (Claude + Codex + yours) — works with ANY provider. */}
            {skills.length > 0 && (
              <select
                aria-label="Skill for this ask"
                title="Apply a skill playbook from your library (Auto picks the best match)"
                value={skillChoice}
                onChange={(e) => setSkillChoice(e.target.value)}
                onMouseDown={(e) => e.stopPropagation()}
                className="field w-auto max-w-[9rem] shrink-0 py-1 text-[10px]"
              >
                <option value="">skill: auto</option>
                <option value="none">skill: none</option>
                {skills.map((s) => (
                  <option key={s.name} value={s.name} title={s.description}>
                    {s.name}
                  </option>
                ))}
              </select>
            )}
            {/* Share ANOTHER terminal's work into this ask (cross-pane context). */}
            {peers.length > 0 && (
              <div className="relative shrink-0">
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    setCtxOpen((v) => !v);
                  }}
                  title="Include another terminal's recent output in this ask"
                  className={`flex items-center gap-1 rounded-md border px-1.5 py-1 text-[10px] transition-colors ${
                    ctxIds.length
                      ? "border-accent/40 bg-accent/10 text-accent-soft"
                      : "border-white/10 text-zinc-400 hover:border-accent/30"
                  }`}
                >
                  <Layers size={11} />
                  {ctxIds.length ? `+${ctxIds.length} ctx` : "+ctx"}
                </button>
                {ctxOpen && (
                  <div className="absolute right-0 top-7 z-40 w-56 rounded-xl border border-white/10 bg-ink-900/95 p-1 shadow-card backdrop-blur">
                    <div className="px-2 pb-1 pt-1.5 text-[10px] font-semibold uppercase tracking-wide text-zinc-500">
                      Share context from…
                    </div>
                    {peers.map((t) => (
                      <button
                        key={t.id}
                        type="button"
                        onClick={() => toggleCtx(t.id)}
                        className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-[11px] text-zinc-300 transition-colors hover:bg-accent/10"
                      >
                        <span
                          className={`grid h-3.5 w-3.5 shrink-0 place-items-center rounded border ${
                            ctxIds.includes(t.id)
                              ? "border-accent bg-accent/20 text-accent"
                              : "border-white/20 text-transparent"
                          }`}
                        >
                          <Check size={10} />
                        </span>
                        <span className="min-w-0">
                          <span className="block font-mono text-[10px] text-zinc-200">
                            {t.shell}
                          </span>
                          <span className="block truncate text-[10px] text-zinc-500">
                            {t.cwd}
                          </span>
                        </span>
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}
            {/* Copy this pane's clean context — paste it into claude/codex/anything. */}
            <button
              type="button"
              onClick={copyContext}
              title="Copy this terminal's context — paste it into another terminal's coding tool (Claude Code, Codex…) or anywhere else"
              className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-accent/15 hover:text-accent-soft"
            >
              {ctxCopied ? <Check size={12} className="text-tone-success" /> : <ClipboardCopy size={12} />}
            </button>
            <button
              type="submit"
              disabled={aiBusy || !aiPrompt.trim()}
              className="btn-accent shrink-0 px-2 py-1 text-[11px]"
            >
              {aiBusy ? <Loader2 size={12} className="animate-spin" /> : <CornerDownLeft size={12} />}
              Ask
            </button>
          </form>
          {aiError && (
            <p role="alert" className="mt-1.5 text-[11px] leading-relaxed text-tone-danger">
              {aiError}
            </p>
          )}
          {aiResult && (
            <div className="mt-1.5 space-y-1.5">
              <p className="max-h-24 overflow-y-auto whitespace-pre-wrap text-[11px] leading-relaxed text-zinc-300">
                {aiResult.reply}
              </p>
              <div className="flex items-center gap-2">
                {aiResult.command && oneLineCommand(aiResult.command) !== null && (
                  <button
                    onClick={runSuggested}
                    disabled={state !== "open"}
                    className="btn-accent px-2 py-1 text-[11px]"
                    title="Types the command into the shell — press Enter yourself to run it"
                  >
                    <Play size={11} /> Type it in
                  </button>
                )}
                {aiResult.command && oneLineCommand(aiResult.command) === null && (
                  <>
                    <button
                      type="button"
                      onClick={copySuggested}
                      className="btn-accent px-2 py-1 text-[11px]"
                      title="Copies the commands, so you can run them a line at a time"
                    >
                      {cmdCopied ? <Check size={11} /> : <ClipboardCopy size={11} />}{" "}
                      {cmdCopied ? "Copied" : "Copy"}
                    </button>
                    <span className="text-[10px] text-zinc-400">{MULTI_LINE_WORDS}</span>
                  </>
                )}
                {/* v1.359.0 re-review: the model in words, raw pair as title. */}
                <span className="text-[10px] text-zinc-600" title={modelPickTitle(aiResult)}>
                  {modelPickWords(aiResult, models)}
                </span>
                {(aiResult.skills ?? []).map((s) => (
                  <span
                    key={s}
                    title="Skill playbook applied to this answer"
                    className="inline-flex items-center rounded-full border border-accent/25 bg-accent/[0.08] px-1.5 py-0.5 text-[9px] font-medium text-accent-soft"
                  >
                    skill: {s}
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Terminal surface. It stays dark in every theme (xterm draws with its
          own dark palette); the frame around it and the strips above it use
          theme tokens, so they read in Daylight too (v1.329.0). */}
      <div className="relative flex-1 overflow-hidden bg-[#0a0c11] px-2 py-1.5">
        <div ref={holderRef} className="h-full w-full" />
        {(state === "reconnecting" || state === "closed") && (
          <div className="pointer-events-none absolute inset-0 grid place-items-center bg-[#0a0c11]/70 backdrop-blur-[1px]">
            <div
              // v1.329.0: an opaque theme surface (ink-850) under the tone
              // ink. This chip sits ON the terminal canvas, which stays dark
              // in every theme, so a see-through tint read dark-on-dark in
              // Daylight; a solid surface reads in every theme.
              className={`flex items-center gap-2 rounded-lg border bg-ink-850 px-3 py-1.5 text-xs font-medium shadow-card ${
                state === "reconnecting"
                  ? "border-tone-warn/40 text-tone-warn"
                  : "border-tone-danger/40 text-tone-danger"
              }`}
            >
              {state === "reconnecting" ? (
                <>
                  <Loader2 size={13} className="animate-spin" /> Reconnecting…
                </>
              ) : (
                <>
                  <Plug size={13} /> {lostLink ? "Connection lost" : "Session closed"}
                  {/* v1.226.0: a lost link (not an exited shell) gets a visible
                      lever instead of a dead end. */}
                  {lostLink && (
                    <button
                      type="button"
                      onClick={() => reconnectRef.current?.()}
                      className="pointer-events-auto ml-1 rounded-md border border-tone-danger/40 px-2 py-0.5 text-[11px] font-medium text-tone-danger transition-colors hover:bg-tone-danger/20"
                    >
                      Reconnect
                    </button>
                  )}
                </>
              )}
            </div>
          </div>
        )}
        {/* Full-size look before you send it. */}
        {(() => {
          const shown = snips.find((s) => s.id === expandedSnip && s.url);
          if (!shown) return null;
          return (
            <Modal
              label={`Snippet ${shown.name}`}
              onClose={() => setExpandedSnip(null)}
              className="w-auto max-w-[90vw]"
              z={70}
              testId="terminal-snippet-preview"
            >
              <header className="flex shrink-0 items-center justify-between gap-3 border-b hairline px-4 py-2.5">
                <span className="truncate text-[13px] font-medium text-zinc-200">{shown.name}</span>
                <button
                  type="button"
                  onClick={() => setExpandedSnip(null)}
                  aria-label="Close"
                  title="Close"
                  className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100"
                >
                  <X size={14} />
                </button>
              </header>
              <div className="grid place-items-center overflow-auto bg-black/40 p-3">
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img
                  src={shown.url}
                  alt={shown.name}
                  className="max-h-[75vh] max-w-full rounded-lg border border-white/10 object-contain"
                />
              </div>
            </Modal>
          );
        })()}
      </div>
    </div>
  );
}

function ConnPill({ state }: { state: ConnState }) {
  if (state === "open") {
    return (
      <span title="Connected" className="inline-flex shrink-0 items-center gap-1 rounded-full border border-tone-success/25 bg-tone-success/10 px-1.5 py-0.5 text-[9px] font-medium text-tone-success">
        <PlugZap size={9} /><span className="max-sm:hidden">live</span>
      </span>
    );
  }
  if (state === "closed") {
    return (
      <span title="Connection closed" className="inline-flex shrink-0 items-center gap-1 rounded-full border border-tone-danger/25 bg-tone-danger/10 px-1.5 py-0.5 text-[9px] font-medium text-tone-danger">
        <Plug size={9} /><span className="max-sm:hidden">closed</span>
      </span>
    );
  }
  return (
    <span
      title={state === "reconnecting" ? "Reconnecting" : "Connecting"}
      className="inline-flex shrink-0 items-center gap-1 rounded-full border border-tone-warn/25 bg-tone-warn/10 px-1.5 py-0.5 text-[9px] font-medium text-tone-warn"
    >
      <Loader2 size={9} className="animate-spin" />
      <span className="max-sm:hidden">{state === "reconnecting" ? "reconnecting" : "connecting"}</span>
    </span>
  );
}
