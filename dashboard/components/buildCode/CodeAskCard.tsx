"use client";

/**
 * A coding tool's question for the user, in the composer's place (Build's
 * Code view, v1.409.0) — the chat dock's look and its key rules
 * (components/chat/DockAsk, lib/dockAsk): Enter presses the card's main
 * answer, Esc its "no", only from inside the card or with nothing else
 * focused, never in the first moment after the card appears, never from a
 * control that does something with the key itself.
 *
 * TWO KINDS:
 *  - an APPROVAL (Claude Code's "can I use this tool", Codex's "can I run
 *    this command / apply this change"): Allow once · Allow all commands
 *    this session (v1.417.0, a command card that offers it — Iron Jarvis's
 *    own whole-tool rule; the tool's own narrower allow then reads "Allow
 *    similar commands") · Allow for this session (only when the tool offers
 *    a session-wide allow) · Deny · "No, tell it what to do instead"
 *    (v1.417.0, a tool that reads the words). A plan card shows the plan.
 *    Enter allows ONCE on every card except a safety once-only one and any
 *    card while the session runs in Full access
 *    (lib/buildApp.enterAllowsCodeAsk): Allow is a click there, Esc still
 *    denies.
 *  - a QUESTION (the tool asking the user to choose): each question's
 *    choices lettered A, B, C… (a letter key picks, never sends), an optional
 *    "Something else" field, Send · Skip.
 *
 * v1.802.0: bounded 3-zone flex column (`max-h-[min(58vh,460px)]`):
 *  1) `shrink-0` header (`1 of N`, 2-line clamped heading, Stop),
 *  2) `min-h-0 flex-1 overflow-y-auto` scrollable body (`plan`, `command`,
 *     `path`, capped `detail` with command/title dedupe, `diff`, or questions),
 *  3) `shrink-0` sticky action footer (`border-t`) holding Allow/Deny/Send/Skip,
 *     redirect input, error, enterBlocked, and key hints so action buttons are
 *     never pushed off-screen by long multiline commands.
 *
 * The page owns the answer (`onAnswer`): it posts it and says why it failed.
 */

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from "react";
import { Button } from "@/components/ui";
import { DiffBody } from "@/components/chat/DiffView";
import { MemoMarkdown } from "@/components/Markdown";
import { HARNESS_REPLY_PROSE } from "@/components/harness/harnessLook";
import { ALLOW_ONCE, DENY, REDIRECT_WORDS } from "@/lib/approvalWords";
import { DOCK_KEY_ARM_MS } from "@/components/chat/DockAsk";
import { dockKeyAction, ENTER_BLOCKED_MS, ENTER_BLOCKED_NOTE, TAKES_TYPING } from "@/lib/dockAsk";
import { choiceLetter } from "@/lib/letteredChoices";
import {
  approvalHeading,
  codeAskKeyHint,
  enterAllowsCodeAsk,
  planAllowLabels,
  questionAnswers,
  type ApprovalEvent,
  type OpenAsk,
  type QuestionEvent,
} from "@/lib/buildApp";

export type CodeAnswer =
  | {
      decision: "allow" | "allow_session" | "allow_commands" | "deny";
      message?: string;
      answers?: Record<string, string>;
    };

/** v1.417.0 (C1.1): the answer that allows every command for the session
 *  (Iron Jarvis's own rule), beside the tool's own narrower one. */
export const ALLOW_ALL_COMMANDS = "Allow all commands this session";
/** v1.417.0 (C1.1): the tool's own session-wide allow when the one above
 *  is offered too (it covers commands LIKE this one). */
export const ALLOW_SIMILAR = "Allow similar commands";
/** v1.417.0 (C4.1): a "no" that tells the tool what to do instead. v1.448.0:
 *  ONE definition, shared with the chat's card (lib/approvalWords). */
export { REDIRECT_WORDS } from "@/lib/approvalWords";

const EDGE_WARN =
  "shadow-[0_0_0_0.5px_rgb(var(--tone-warn)/0.55),0_6px_24px_rgb(0_0_0/0.35)] [[data-scheme=light]_&]:shadow-[0_0_0_0.5px_rgb(var(--tone-warn)/0.6),0_4px_18px_rgb(var(--white)/0.08)]";
const EDGE_ACCENT =
  "shadow-[0_0_0_0.5px_rgb(var(--accent-rgb)/0.5),0_6px_24px_rgb(0_0_0/0.35)] [[data-scheme=light]_&]:shadow-[0_0_0_0.5px_rgb(var(--accent-rgb)/0.55),0_4px_18px_rgb(var(--white)/0.08)]";

function bodyHasFocus(): boolean {
  const ae = document.activeElement;
  return !ae || ae === document.body || ae === document.documentElement;
}

function normWs(s: string): string {
  return s.replace(/\s+/g, " ").trim().toLowerCase();
}

/** v1.802.0: client-side fallback dedupe — skip rendering `ask.detail` when it
 *  merely repeats `ask.command` (normalized whitespace) or `ask.title`. */
export function shouldShowApprovalDetail(
  ask: Pick<ApprovalEvent, "kind" | "command" | "title" | "detail">,
): boolean {
  const detail = (ask.detail ?? "").trim();
  if (!detail) return false;
  const nd = normWs(detail);
  if (!nd) return false;
  const nt = normWs(ask.title ?? "");
  if (nt && nd === nt) return false;
  if (ask.kind === "command" && ask.command) {
    const nc = normWs(ask.command);
    if (nc) {
      if (nd === nc || nd === `run ${nc}` || (nd.includes(nc) && nd.length <= nc.length + 12)) {
        return false;
      }
      if (nd.endsWith("…") || nd.endsWith("...")) {
        const stripped = nd
          .replace(/^run\s+/, "")
          .replace(/(?:\.\.\.|…)+$/, "")
          .trim();
        if (stripped.length >= 20 && nc.startsWith(stripped)) {
          return false;
        }
      }
    }
  }
  return true;
}

function CardHeader({
  heading,
  total,
  onStop,
}: {
  heading: string;
  total: number;
  onStop?: () => void;
}) {
  return (
    <div data-testid="code-ask-header" className="shrink-0 space-y-1 border-b border-white/[0.06] px-4 py-2.5">
      {(total > 1 || onStop) && (
        <div className="flex items-center gap-3 text-[12px] text-zinc-500">
          {total > 1 && <span data-testid="code-ask-count">1 of {total}</span>}
          {onStop && (
            <button
              type="button"
              data-testid="code-ask-stop"
              onClick={onStop}
              title="Stop this reply"
              className="ml-auto rounded-md px-2 py-0.5 text-[12px] text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
            >
              Stop
            </button>
          )}
        </div>
      )}
      <p className="line-clamp-2 break-words text-[13px] font-medium text-zinc-100" title={heading}>
        {heading}
      </p>
    </div>
  );
}

function ApprovalBody({
  ask,
  toolName,
  total,
  onStop,
  busy,
  onAnswer,
  takesWords = false,
  footerMeta,
}: {
  ask: ApprovalEvent;
  toolName: string;
  total: number;
  onStop?: () => void;
  busy: boolean;
  onAnswer: (a: CodeAnswer) => void;
  /** v1.417.0 (C4.1): the tool reads a "no" with the user's own words. */
  takesWords?: boolean;
  footerMeta: ReactNode;
}) {
  const [redirect, setRedirect] = useState<string | null>(null);
  const redirectRef = useRef<HTMLInputElement | null>(null);
  useEffect(() => {
    if (redirect !== null) redirectRef.current?.focus({ preventScroll: true });
  }, [redirect !== null]); // eslint-disable-line react-hooks/exhaustive-deps
  const sendRedirect = () => {
    if (busy) return;
    const words = (redirect ?? "").trim();
    if (words) onAnswer({ decision: "deny", message: words });
  };
  // v1.439.0: Claude Code's plan card names each allow by the mode it leaves
  // the session in (the answers sent are the same as ever).
  const planLabels = planAllowLabels(ask);
  const showDetail = shouldShowApprovalDetail(ask);
  const hasBody = Boolean(ask.plan || ask.command || ask.path || showDetail || ask.diff);
  const heading = approvalHeading(ask, toolName);
  return (
    <div
      data-testid="code-ask-approval"
      data-kind={ask.kind}
      className="flex min-h-0 flex-1 flex-col overflow-hidden"
    >
      <CardHeader heading={heading} total={total} onStop={onStop} />
      {hasBody ? (
        <div
          data-testid="code-ask-body"
          className="min-h-0 flex-1 space-y-2.5 overflow-y-auto px-4 py-2.5"
        >
          {ask.plan ? (
            <div
              data-testid="code-ask-plan"
              className={`max-h-72 overflow-auto rounded-lg bg-white/[0.03] px-3 py-2 ${HARNESS_REPLY_PROSE}`}
            >
              <MemoMarkdown content={ask.plan} />
            </div>
          ) : null}
          {ask.command ? (
            <pre
              data-testid="code-ask-command"
              className="max-h-40 overflow-auto whitespace-pre-wrap break-words font-mono text-[12px] leading-5 text-zinc-300"
            >
              <span aria-hidden="true" className="select-none text-zinc-500">
                ${" "}
              </span>
              {ask.command}
            </pre>
          ) : null}
          {ask.path ? (
            <p className="truncate font-mono text-[12px] text-zinc-400" title={ask.path}>
              {ask.path}
            </p>
          ) : null}
          {showDetail ? (
            <p
              data-testid="code-ask-detail"
              className="max-h-36 overflow-auto whitespace-pre-wrap break-words text-[13px] text-zinc-400"
            >
              {ask.detail}
            </p>
          ) : null}
          {ask.diff ? (
            <div data-testid="code-ask-diff" className="max-h-60 overflow-auto rounded-md">
              <DiffBody
                change={{ path: ask.path || "file", status: "modified", added: null, removed: null, diff: ask.diff }}
              />
            </div>
          ) : null}
        </div>
      ) : null}
      <div
        data-testid="code-ask-footer"
        className={`shrink-0 space-y-2 px-4 py-3 ${hasBody ? "border-t border-white/[0.06]" : ""}`}
      >
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="primary"
            size="sm"
            data-testid="code-ask-allow"
            disabled={busy}
            onClick={() => onAnswer({ decision: "allow" })}
            data-dock-primary=""
          >
            {planLabels.once || ALLOW_ONCE}
          </Button>
          {ask.canAllCommands ? (
            <Button
              variant="secondary"
              size="sm"
              data-testid="code-ask-allow-commands"
              disabled={busy}
              onClick={() => onAnswer({ decision: "allow_commands" })}
            >
              {ALLOW_ALL_COMMANDS}
            </Button>
          ) : null}
          {ask.canSession ? (
            <Button
              variant="secondary"
              size="sm"
              data-testid="code-ask-allow-session"
              disabled={busy}
              onClick={() => onAnswer({ decision: "allow_session" })}
            >
              {planLabels.session || (ask.canAllCommands ? ALLOW_SIMILAR : "Allow for this session")}
            </Button>
          ) : null}
          <Button
            variant="secondary"
            size="sm"
            data-testid="code-ask-deny"
            disabled={busy}
            onClick={() => onAnswer({ decision: "deny" })}
            data-dock-decline=""
          >
            {DENY}
          </Button>
          {takesWords && redirect === null ? (
            <button
              type="button"
              data-testid="code-ask-redirect"
              disabled={busy}
              onClick={() => setRedirect("")}
              className="rounded-md px-2 py-1 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 disabled:opacity-50"
            >
              {REDIRECT_WORDS}
            </button>
          ) : null}
        </div>
        {takesWords && redirect !== null ? (
          <div className="flex items-center gap-2">
            <input
              ref={redirectRef}
              type="text"
              data-testid="code-ask-redirect-input"
              aria-label={`What ${toolName} should do instead`}
              placeholder={`Tell ${toolName} what to do instead…`}
              value={redirect}
              maxLength={2000}
              disabled={busy}
              onChange={(e) => setRedirect(e.target.value)}
              onKeyDown={(e) => {
                if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                if (e.key === "Enter") {
                  e.preventDefault();
                  e.stopPropagation();
                  sendRedirect();
                } else if (e.key === "Escape") {
                  e.preventDefault();
                  e.stopPropagation();
                  setRedirect(null);
                }
              }}
              className="field h-8 min-w-0 flex-1 text-[13px]"
            />
            <Button
              variant="primary"
              size="sm"
              data-testid="code-ask-redirect-send"
              disabled={busy || !(redirect ?? "").trim()}
              onClick={sendRedirect}
            >
              Send
            </Button>
          </div>
        ) : null}
        {footerMeta}
      </div>
    </div>
  );
}

function QuestionBody({
  ask,
  toolName,
  total,
  onStop,
  busy,
  onAnswer,
  footerMeta,
}: {
  ask: QuestionEvent;
  toolName: string;
  total: number;
  onStop?: () => void;
  busy: boolean;
  onAnswer: (a: CodeAnswer) => void;
  footerMeta: ReactNode;
}) {
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const [picked, setPicked] = useState<Record<number, string[]>>({});
  const [other, setOther] = useState<Record<number, string>>({});
  const answers = useMemo(() => questionAnswers(ask, picked, other), [ask, picked, other]);
  const ready = Object.keys(answers).length > 0;
  const pick = (qi: number, label: string, multi: boolean) => {
    const wasSelected = (picked[qi] ?? []).includes(label);
    setPicked((prev) => {
      const cur = prev[qi] ?? [];
      const has = cur.includes(label);
      const next = multi ? (has ? cur.filter((x) => x !== label) : [...cur, label]) : has ? [] : [label];
      return { ...prev, [qi]: next };
    });
    // Auto-advance focus to the next question on single-choice selection.
    if (!multi && !wasSelected && qi + 1 < ask.questions.length) {
      const nextGroup = bodyRef.current?.querySelectorAll<HTMLElement>("[data-choice-group]")[qi + 1];
      const nextTarget =
        nextGroup?.querySelector<HTMLElement>('[data-choice-letter="A"], button, input') ?? null;
      if (nextTarget) {
        nextTarget.focus({ preventScroll: true });
        nextTarget.scrollIntoView?.({ block: "nearest" });
      }
    }
  };
  return (
    <div
      ref={bodyRef}
      data-testid="code-ask-question"
      className="flex min-h-0 flex-1 flex-col overflow-hidden"
    >
      <CardHeader heading={`${toolName} has a question for you`} total={total} onStop={onStop} />
      <div data-testid="code-ask-body" className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-3">
        {ask.questions.map((q, qi) => (
          <fieldset key={qi} className="space-y-1.5" data-choice-group="">
            <legend className="text-[13px] text-zinc-200">
              {q.header ? <span className="mr-1.5 text-zinc-500">{q.header}:</span> : null}
              {q.question}
            </legend>
            {q.options.map((o, oi) => {
              const on = (picked[qi] ?? []).includes(o.label);
              return (
                <button
                  key={o.label}
                  type="button"
                  role={q.multi ? "checkbox" : "radio"}
                  aria-checked={on}
                  data-testid={`code-ask-option-${qi}-${oi}`}
                  data-choice-letter={choiceLetter(oi)}
                  onClick={() => pick(qi, o.label, q.multi)}
                  className={`flex w-full items-start gap-2 rounded-lg px-2 py-1.5 text-left text-[13px] transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
                    on ? "bg-accent/[0.12] text-zinc-100" : "text-zinc-300 hover:bg-white/[0.05]"
                  }`}
                >
                  <span aria-hidden="true" className="mt-px w-4 shrink-0 font-mono text-[12px] text-zinc-500">
                    {choiceLetter(oi)}
                  </span>
                  <span className="min-w-0">
                    <span className="block">{o.label}</span>
                    {o.description ? <span className="block text-[12px] text-zinc-500">{o.description}</span> : null}
                  </span>
                </button>
              );
            })}
            {q.freeText ? (
              <input
                type="text"
                aria-label={`Something else for: ${q.question}`}
                placeholder="Something else…"
                data-testid={`code-ask-other-${qi}`}
                value={other[qi] ?? ""}
                onChange={(e) => setOther((prev) => ({ ...prev, [qi]: e.target.value }))}
                className="field h-8 w-full text-[13px]"
              />
            ) : null}
          </fieldset>
        ))}
      </div>
      <div
        data-testid="code-ask-footer"
        className="shrink-0 space-y-2 border-t border-white/[0.06] px-4 py-3"
      >
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="primary"
            size="sm"
            data-testid="code-ask-send"
            disabled={busy || !ready}
            onClick={() => onAnswer({ decision: "allow", answers })}
            data-dock-primary=""
          >
            Send
          </Button>
          <Button
            variant="secondary"
            size="sm"
            data-testid="code-ask-skip"
            disabled={busy}
            onClick={() => onAnswer({ decision: "deny" })}
            data-dock-decline=""
          >
            Skip
          </Button>
        </div>
        {footerMeta}
      </div>
    </div>
  );
}

export function CodeAskCard({
  asks,
  toolName,
  dangerousMode,
  onAnswer,
  onStop,
  error,
  armDelayMs = DOCK_KEY_ARM_MS,
  takesWords = false,
}: {
  /** v1.417.0 (C4.1): the tool reads a "no" with the user's own words
   *  (Claude Code): the card offers "No, tell it what to do instead". */
  takesWords?: boolean;
  /** The open asks in asking order; the first is shown. */
  asks: readonly OpenAsk[];
  toolName: string;
  /** The session runs in a dangerous mode (Full access). */
  dangerousMode: boolean;
  /** Post the answer; resolves when it landed (the card then goes). */
  onAnswer: (ask: OpenAsk, answer: CodeAnswer) => Promise<void>;
  onStop?: () => void;
  /** Why the last answer did not land, in words. */
  error?: string | null;
  armDelayMs?: number;
}) {
  const head = asks[0] ?? null;
  const headId = head?.requestId ?? null;
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const shownAtRef = useRef(0);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const answerSeqRef = useRef(0);
  const mountedRef = useRef(true);
  const [enterBlocked, setEnterBlocked] = useState(false);
  const blockedTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const enterOkRef = useRef(true);
  enterOkRef.current = enterAllowsCodeAsk(head, dangerousMode);
  const headTypeRef = useRef<OpenAsk["type"] | null>(null);
  headTypeRef.current = head?.type ?? null;

  const flashEnterBlocked = useCallback(() => {
    setEnterBlocked(true);
    if (blockedTimerRef.current) clearTimeout(blockedTimerRef.current);
    blockedTimerRef.current = setTimeout(() => {
      blockedTimerRef.current = null;
      setEnterBlocked(false);
    }, ENTER_BLOCKED_MS);
  }, []);

  const prevHeadIdRef = useRef(headId);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      answerSeqRef.current += 1;
      busyRef.current = false;
      if (blockedTimerRef.current) clearTimeout(blockedTimerRef.current);
    };
  }, []);

  useEffect(() => {
    if (prevHeadIdRef.current !== headId) {
      prevHeadIdRef.current = headId;
      answerSeqRef.current += 1;
      busyRef.current = false;
      setBusy(false);
    }
    if (!headId) return;
    shownAtRef.current = Date.now();
    setEnterBlocked(false);
    if (blockedTimerRef.current) {
      clearTimeout(blockedTimerRef.current);
      blockedTimerRef.current = null;
    }
    const ae = document.activeElement;
    const composerHadIt = !!ae && !!ae.closest?.("[data-code-composer]");
    if (bodyHasFocus() || composerHadIt) wrapRef.current?.focus({ preventScroll: true });
  }, [headId]);

  const answer = useCallback(
    (a: CodeAnswer) => {
      if (!head || busyRef.current || busy) return;
      busyRef.current = true;
      const seq = ++answerSeqRef.current;
      setBusy(true);
      let pending: Promise<void>;
      try {
        pending = Promise.resolve(onAnswer(head, a));
      } catch {
        if (mountedRef.current && seq === answerSeqRef.current) {
          busyRef.current = false;
          setBusy(false);
        }
        return;
      }
      pending
        .catch(() => undefined)
        .finally(() => {
          if (!mountedRef.current || seq !== answerSeqRef.current) return;
          busyRef.current = false;
          setBusy(false);
        });
    },
    [head, busy, onAnswer],
  );

  const press = useCallback(
    (which: "primary" | "decline"): boolean => {
      if (Date.now() - shownAtRef.current < armDelayMs) return false;
      if (which === "primary" && !enterOkRef.current) {
        flashEnterBlocked();
        return false;
      }
      const btn = wrapRef.current?.querySelector<HTMLButtonElement>(`[data-dock-${which}]`);
      if (!btn || btn.disabled) return false;
      btn.click();
      return true;
    },
    [armDelayMs, flashEnterBlocked],
  );

  /** Single-key shortcuts for approval and question cards. Never fires during
   *  armDelayMs, with modifiers, on key repeat, or from typing fields; allow
   *  shortcuts respect `enterOkRef` so safety/Full-access cards stay click-only. */
  const handleShortcut = useCallback(
    (
      e: Pick<KeyboardEvent, "key" | "ctrlKey" | "altKey" | "metaKey" | "shiftKey" | "repeat">,
      target: Element | null,
    ): boolean => {
      if (e.repeat || e.ctrlKey || e.altKey || e.metaKey) return false;
      if (target instanceof Element && target.closest(TAKES_TYPING)) return false;
      if (Date.now() - shownAtRef.current < armDelayMs) return false;
      const k = e.key.toLowerCase();
      if (headTypeRef.current === "approval") {
        if (k === "1" || k === "y") {
          if (!enterOkRef.current) {
            flashEnterBlocked();
            return true;
          }
          const btn = wrapRef.current?.querySelector<HTMLButtonElement>('[data-testid="code-ask-allow"]');
          if (btn && !btn.disabled) {
            btn.click();
            return true;
          }
          return false;
        }
        if (k === "2" || k === "s") {
          if (!enterOkRef.current) {
            flashEnterBlocked();
            return true;
          }
          const btn = wrapRef.current?.querySelector<HTMLButtonElement>('[data-testid="code-ask-allow-session"]');
          if (btn && !btn.disabled) {
            btn.click();
            return true;
          }
          return false;
        }
        if (k === "3" || k === "a") {
          if (!enterOkRef.current) {
            flashEnterBlocked();
            return true;
          }
          const btn = wrapRef.current?.querySelector<HTMLButtonElement>('[data-testid="code-ask-allow-commands"]');
          if (btn && !btn.disabled) {
            btn.click();
            return true;
          }
          return false;
        }
        if (k === "4" || k === "n") {
          const btn = wrapRef.current?.querySelector<HTMLButtonElement>('[data-testid="code-ask-deny"]');
          if (btn && !btn.disabled) {
            btn.click();
            return true;
          }
          return false;
        }
        if (k === "r") {
          const btn = wrapRef.current?.querySelector<HTMLButtonElement>('[data-testid="code-ask-redirect"]');
          if (btn && !btn.disabled) {
            btn.click();
            return true;
          }
          return false;
        }
        return false;
      }
      if (headTypeRef.current === "question") {
        let letter: string | null = null;
        if (e.key.length === 1 && /^[1-9]$/.test(e.key)) {
          letter = choiceLetter(Number(e.key) - 1);
        } else if (e.key.length === 1 && /^[a-z]$/i.test(e.key)) {
          letter = e.key.toUpperCase();
        }
        if (letter) {
          const group = target?.closest("[data-choice-group]") ?? wrapRef.current?.querySelector("[data-choice-group]");
          const row = group?.querySelector<HTMLElement>(`[data-choice-letter="${letter}"]`);
          if (row) {
            row.click();
            // Focus stays on the picked row unless auto-advance moved focus to the next group.
            if (document.activeElement === target || bodyHasFocus()) row.focus({ preventScroll: true });
            return true;
          }
        }
      }
      return false;
    },
    [armDelayMs, flashEnterBlocked],
  );

  // Nothing focused: the keys still answer (unless a dialog is open, or the
  // card is in a view that is not on screen).
  useEffect(() => {
    if (!headId) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.defaultPrevented || !bodyHasFocus()) return;
      if (document.querySelector('[aria-modal="true"], [role="menu"], [role="listbox"], [role="dialog"]')) return;
      if (wrapRef.current?.closest("[inert]")) return;
      if (handleShortcut(e, null)) {
        e.preventDefault();
        return;
      }
      const action = dockKeyAction(e, null, false);
      if (action && press(action)) e.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [headId, press, handleShortcut]);

  function onKeyDownCapture(e: ReactKeyboardEvent<HTMLDivElement>) {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    const target = e.target as Element;
    if (handleShortcut(e, target)) {
      e.preventDefault();
      e.stopPropagation();
      return;
    }
    const action = dockKeyAction(
      {
        key: e.key,
        shiftKey: e.shiftKey,
        ctrlKey: e.ctrlKey,
        altKey: e.altKey,
        metaKey: e.metaKey,
        repeat: e.repeat,
        isComposing: false,
      },
      target,
      true,
    );
    if (action && press(action)) {
      e.preventDefault();
      e.stopPropagation();
    }
  }

  if (!head) return null;
  const total = asks.length;
  const footerMeta = (
    <>
      {error ? (
        <p role="alert" data-testid="code-ask-error" className="text-[12px] text-tone-danger">
          {error}
        </p>
      ) : null}
      {enterBlocked ? (
        <p role="status" data-testid="code-ask-enter-blocked" className="text-[12px] text-tone-warn">
          {ENTER_BLOCKED_NOTE}
        </p>
      ) : null}
      <p data-testid="code-ask-keys" className="text-[11px] text-zinc-600">
        {codeAskKeyHint(head, dangerousMode)}
      </p>
    </>
  );

  return (
    <div
      ref={wrapRef}
      data-testid="code-ask"
      data-kind={head.type}
      data-sending={busy ? "true" : undefined}
      aria-busy={busy ? "true" : undefined}
      role="region"
      aria-label={total > 1 ? `A question for you, 1 of ${total}` : "A question for you"}
      tabIndex={-1}
      onKeyDownCapture={onKeyDownCapture}
      className={`relative z-[1] flex max-h-[min(58vh,460px)] min-h-0 shrink flex-col overflow-hidden rounded-[20px] bg-ink-800 transition-opacity focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40 ${busy ? "opacity-75" : ""} ${head.type === "approval" ? EDGE_WARN : EDGE_ACCENT}`}
    >
      {head.type === "approval" ? (
        <ApprovalBody
          key={head.requestId}
          ask={head}
          toolName={toolName}
          total={total}
          onStop={onStop}
          busy={busy}
          onAnswer={answer}
          takesWords={takesWords}
          footerMeta={footerMeta}
        />
      ) : (
        <QuestionBody
          key={head.requestId}
          ask={head}
          toolName={toolName}
          total={total}
          onStop={onStop}
          busy={busy}
          onAnswer={answer}
          footerMeta={footerMeta}
        />
      )}
    </div>
  );
}

export default CodeAskCard;
