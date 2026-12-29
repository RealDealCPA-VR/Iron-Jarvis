"use client";

// Calm chat W1-6 (v1.326.0): a question for you takes the composer's place.
//
// When a turn is paused on an approval, an app's question (MCP elicitation)
// or an app's request to use the turn's model (MCP sampling), the card is
// drawn HERE, in the dock, where the composer card sits — not in the
// transcript. The page keeps the composer mounted and hidden underneath, so
// the user's draft is exactly as they left it when the question is answered.
//
// KEYS: Enter presses the card's main answer (Allow once / Send) and Esc
// presses its "no" (Deny / Decline). Only while focus is inside this card,
// or nothing else on the page has focus. Enter never fires from a control
// that already does something with it (a button, a field, a <summary>), and
// Esc never fires from a field that takes typing. A key in the first moment
// after a question appears is ignored: an Enter typed for the composer must
// not allow a command the user has not seen yet. Keys press the card's OWN
// buttons, so a key runs exactly what a click runs (checks included).
// v1.381.0 review: Enter NEVER allows a once-only SAFETY card — a project's
// or a plugin's command's shell step, a commit or push on a session's branch,
// a risky click in the agent's browser (lib/dockAsk.enterAllows): an Enter
// typed twice for the composer allowed one in the live check. Esc still
// declines; "Allow once" is a click there (the keys line says so).
// v1.417.0 (C1.7): that Enter is no longer SILENT: it puts one brief line in
// the warn tone under the card ("Click Allow once to run it", role=status)
// and still allows nothing. The once-per-program card (35-a) names its own
// buttons there instead (lib/dockAsk.enterBlockedNote).
//
// LETTERS (v1.348.0): an app's question with one fixed set of choices draws
// them as rows lettered A, B, C… (components/chat/ElicitationCard), and the
// matching letter key picks one: only from INSIDE this card (never from the
// page body), never from a field that takes typing, never in the first moment
// after the question appears (the same arm delay as Enter). It clicks the row
// itself (lib/letteredChoices.findChoice), so it does what a click does, and
// it never sends: Enter (or Send) does that, through the card's checks.
//
// ORDER: several open questions show the first with "1 of N"; the one on
// screen stays first while it is still open (lib/dockAsk.withHeadFirst).
//
// v1.332.0: the page's OWN question joins them (kind `cloud`): a "local only"
// chat about to send a message to a model that would leave this PC asks
// first. Enter is "Send once", Esc is "Keep it local", like the others.
//
// 36-a review: in Quick Ask's answer window (lib/quickAnswer
// CompactChatContext) Esc HIDES THE WINDOW and never answers a card: the key
// the user presses to put the window away must not record a "no" they never
// gave. The card stays, its buttons answer it, and Enter keeps its meaning.
// Except the Local only question (lib/dockAsk.escAnswersCard, second review):
// nothing is sent or saved while it is up, so hiding the window over it lost
// the words. There Esc is still "Keep it local" and the window stays in that
// press: the card marks itself `data-esc-answers`, which
// lib/quickAnswer.escapeHidesWindow treats as something in front.

import { useCallback, useContext, useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { House } from "lucide-react";
import { ApprovalCard, type ApprovalScope, type UseExtension } from "@/components/chat/ApprovalCard";
import { Button } from "@/components/ui";
import { ElicitationCard } from "@/components/chat/ElicitationCard";
import { AskUserCard, type AskAnswer } from "@/components/chat/AskUserCard";
import { SamplingCard } from "@/components/chat/SamplingCard";
import {
  BOX_COMES_BACK_NOTE,
  dockKeyAction,
  ENTER_BLOCKED_MS,
  enterBlockedNote,
  enterAllows,
  escAnswersCard,
  withHeadFirst,
  type DockAskItem,
} from "@/lib/dockAsk";
import { choiceKey, findChoice } from "@/lib/letteredChoices";
import { columnOf, ownsKeys } from "@/lib/codeSplit";
import {
  CLOUD_ASK_KEEP,
  CLOUD_ASK_SEND,
  CLOUD_ASK_TITLE,
  cloudAskBody,
  cloudHeldBody,
  type CloudAsk,
} from "@/lib/localOnly";
import type { AnswerResult } from "@/lib/mcpInteract";
import { CompactChatContext, escapeHidesWindow, hideAnswerWindow } from "@/lib/quickAnswer";

/** How long after a question appears before Enter / Esc answer it. */
export const DOCK_KEY_ARM_MS = 400;

/** The card's edge: a hairline like the composer's, amber for an approval or
 *  a request to use the model, the accent for an app's question. Theme
 *  tokens only, so the light Marks and the user's own palettes follow. */
const EDGE: Record<DockAskItem["kind"], string> = {
  approval:
    "shadow-[0_0_0_0.5px_rgb(var(--tone-warn)/0.55),0_6px_24px_rgb(0_0_0/0.35)] [[data-scheme=light]_&]:shadow-[0_0_0_0.5px_rgb(var(--tone-warn)/0.6),0_4px_18px_rgb(var(--white)/0.08)]",
  sampling:
    "shadow-[0_0_0_0.5px_rgb(var(--tone-warn)/0.55),0_6px_24px_rgb(0_0_0/0.35)] [[data-scheme=light]_&]:shadow-[0_0_0_0.5px_rgb(var(--tone-warn)/0.6),0_4px_18px_rgb(var(--white)/0.08)]",
  elicitation:
    "shadow-[0_0_0_0.5px_rgb(var(--accent-rgb)/0.5),0_6px_24px_rgb(0_0_0/0.35)] [[data-scheme=light]_&]:shadow-[0_0_0_0.5px_rgb(var(--accent-rgb)/0.55),0_4px_18px_rgb(var(--white)/0.08)]",
  cloud:
    "shadow-[0_0_0_0.5px_rgb(var(--tone-warn)/0.55),0_6px_24px_rgb(0_0_0/0.35)] [[data-scheme=light]_&]:shadow-[0_0_0_0.5px_rgb(var(--tone-warn)/0.6),0_4px_18px_rgb(var(--white)/0.08)]",
  // v1.369.0: the model's own question reads like an app's (the accent).
  question:
    "shadow-[0_0_0_0.5px_rgb(var(--accent-rgb)/0.5),0_6px_24px_rgb(0_0_0/0.35)] [[data-scheme=light]_&]:shadow-[0_0_0_0.5px_rgb(var(--accent-rgb)/0.55),0_4px_18px_rgb(var(--white)/0.08)]",
};

/** v1.332.0: a "local only" chat asks before a message leaves this PC. The
 *  page owns what each answer does (`onAnswer(true)` sends this one message
 *  with the user's OK, `onAnswer(false)` closes and leaves the words in the
 *  box). Drawn inside the dock's card, so no border or tint of its own. */
function CloudAskCard({ ask, onAnswer }: { ask: CloudAsk; onAnswer: (send: boolean) => void }) {
  const held = (ask.held?.length ?? 0) > 0;
  const [answered, setAnswered] = useState(false);
  const answeredRef = useRef(false);
  const prevAskRef = useRef(ask);
  useEffect(() => {
    if (prevAskRef.current === ask) return;
    prevAskRef.current = ask;
    answeredRef.current = false;
    setAnswered(false);
  }, [ask]);

  function choose(send: boolean) {
    if (answeredRef.current) return;
    answeredRef.current = true;
    setAnswered(true);
    onAnswer(send);
  }

  return (
    <div
      role="alertdialog"
      aria-label={CLOUD_ASK_TITLE}
      data-testid="cloud-ask-card"
      data-provider={ask.provider}
      className="space-y-2.5 px-4 pb-4 pt-3"
    >
      <div className="flex items-center gap-2">
        <House size={15} className="shrink-0 text-tone-success" aria-hidden="true" />
        <p className="text-[13px] font-medium text-zinc-100">{CLOUD_ASK_TITLE}</p>
      </div>
      <p data-testid="cloud-ask-body" className="text-[13px] leading-relaxed text-zinc-300">
        {held ? cloudHeldBody(ask.held ?? [], ask.name) : cloudAskBody(ask.name)}
      </p>
      <div className="flex flex-wrap items-center gap-2">
        {/* The dock's Enter / Esc press these buttons (lib/dockAsk). A chat
            held Local only (v1.428.0) offers no "Send once": the daemon would
            refuse it, so only the way that keeps it local is there. */}
        {!held && (
          <Button
            variant="primary"
            size="sm"
            data-testid="cloud-ask-send"
            disabled={answered}
            onClick={() => choose(true)}
            data-dock-primary=""
          >
            {CLOUD_ASK_SEND}
          </Button>
        )}
        <Button
          variant="secondary"
          size="sm"
          data-testid="cloud-ask-keep"
          disabled={answered}
          onClick={() => choose(false)}
          data-dock-decline=""
        >
          {CLOUD_ASK_KEEP}
        </Button>
      </div>
    </div>
  );
}

function bodyHasFocus(): boolean {
  const ae = document.activeElement;
  return !ae || ae === document.body || ae === document.documentElement;
}

export function DockAsk({
  asks,
  onConversation,
  onAnswerElicitation,
  onDecideSampling,
  onCloudAnswer,
  onAnswerQuestion,
  planText,
  scope,
  onStop,
  returnFocus,
  onRedirect,
  armDelayMs = DOCK_KEY_ARM_MS,
}: {
  /** Every open question, in answer order (lib/dockAsk.collectDockAsks). */
  asks: readonly DockAskItem[];
  /** "Allow for this conversation" on an approval: the page's one grant path
   *  (20-b: with the extension a card asked to use in this chat). */
  onConversation?: (tool: string, extension?: UseExtension) => void;
  onAnswerElicitation: (
    id: string,
    action: "accept" | "decline" | "cancel",
    content?: Record<string, unknown>,
  ) => Promise<AnswerResult>;
  onDecideSampling: (id: string, decision: "approve" | "deny") => Promise<boolean>;
  /** v1.332.0: the answer to a `cloud` question: true = "Send once". */
  onCloudAnswer?: (send: boolean) => void;
  /** v1.369.0: the answer to the model's own question (null = Skip);
   *  resolves to an error sentence, or null. */
  onAnswerQuestion?: (id: string, answer: AskAnswer | null) => Promise<string | null>;
  /** v1.369.0: the reply above a Build session's plan door (its plan, when
   *  the call carries none). */
  planText?: string;
  /** v1.369.0: where an approval's wider answer applies (a Build session's
   *  card says "Allow for this session"); unset = the chat's. */
  scope?: ApprovalScope;
  /** Stop the running reply. The composer (and its Stop) is hidden while a
   *  question is up, so the dock offers it too. */
  onStop?: () => void;
  /** Called when the last question goes away while nothing has focus, so the
   *  composer gets the caret back. */
  returnFocus?: () => void;
  /** v1.448.0 (Wave A, A3): an approval's "No, tell it what to do instead" —
   *  the card denies, then the page sends these words (a steer note to the
   *  running reply, a message once it ended). Absent = the card offers none. */
  onRedirect?: (words: string) => void | Promise<void>;
  armDelayMs?: number;
}) {
  const headRef = useRef<string | null>(null);
  const shownAtRef = useRef(0);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  // v1.406.0 part 7 review: the split column (lib/codeSplit) the card was
  // drawn in, kept for after it goes.
  const columnRef = useRef<Element | null>(null);
  const ordered = withHeadFirst(asks, headRef.current);
  const head = ordered[0] ?? null;
  const headId = head?.id ?? null;
  // v1.381.0 review: read by `press` (a callback the key listeners keep).
  const enterAllowsRef = useRef(true);
  enterAllowsRef.current = enterAllows(head);
  // 36-a review: Quick Ask's answer window keeps Esc for hiding itself, except
  // on the Local only question (lib/dockAsk.escAnswersCard).
  const escDeclinesRef = useRef(true);
  const escAnswers = escAnswersCard(head, useContext(CompactChatContext));
  escDeclinesRef.current = escAnswers;
  // v1.417.0 (C1.7): the question an Enter was just refused on (the note
  // under the card); a new question, or the timer, clears it.
  const [enterBlockedOn, setEnterBlockedOn] = useState<string | null>(null);
  const enterBlockedTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (enterBlockedTimer.current) clearTimeout(enterBlockedTimer.current);
    },
    [],
  );

  // A new question on screen: remember it (it stays first), start the key
  // guard, and take the focus when the composer had it (it is hidden now) or
  // nothing did. Focus in another field elsewhere on the page is left alone.
  useEffect(() => {
    if (headId === headRef.current) return;
    headRef.current = headId;
    if (bodyRef.current) bodyRef.current.scrollTop = 0;
    if (!headId) return;
    shownAtRef.current = Date.now();
    const ae = document.activeElement;
    // v1.369.0: Build's IJ harness composer marks itself `data-dock-composer`.
    const composerHadIt = !!ae && !!ae.closest?.('[data-testid="chat-composer"], [data-dock-composer]');
    // v1.406.0 part 7 review: with two coding sessions side by side the card
    // takes the caret only from ITS OWN column (lib/codeSplit) — a card in
    // the other column must never pull the caret out of the box the user is
    // typing in, or their next letter picks its choice and Enter its Allow.
    columnRef.current = columnOf(wrapRef.current);
    if (!ownsKeys(wrapRef.current, ae)) return;
    if (bodyHasFocus() || composerHadIt) wrapRef.current?.focus({ preventScroll: true });
  }, [headId]);

  // The last question answered: the composer comes back; give it the caret
  // when the card took it with it (focus fell to the page).
  const hadAsk = useRef(false);
  const hasAsk = headId !== null;
  useEffect(() => {
    // v1.406.0 part 7 review: only the column with the focus takes the caret
    // back (the card is gone by now, so its column is the one kept above).
    if (hadAsk.current && !hasAsk && bodyHasFocus() && ownsKeys(columnRef.current, null)) returnFocus?.();
    hadAsk.current = hasAsk;
  }, [hasAsk, returnFocus]);

  /** Press the card's own button for this answer. False = nothing happened. */
  const press = useCallback(
    (which: "primary" | "decline"): boolean => {
      if (Date.now() - shownAtRef.current < armDelayMs) return false;
      // 36-a review: in the answer window Esc is the window's, never a "no"
      // (the Local only question aside: escAnswersCard). False = nothing
      // happened, so the key goes on to hide the window.
      if (which === "decline" && !escDeclinesRef.current) return false;
      // v1.381.0 review: a once-only safety card is allowed by a click only.
      // v1.417.0 (C1.7): and the key says so, briefly, instead of nothing.
      if (which === "primary" && !enterAllowsRef.current) {
        const id = headRef.current;
        setEnterBlockedOn(id);
        if (enterBlockedTimer.current) clearTimeout(enterBlockedTimer.current);
        enterBlockedTimer.current = setTimeout(() => setEnterBlockedOn(null), ENTER_BLOCKED_MS);
        return false;
      }
      const btn = wrapRef.current?.querySelector<HTMLButtonElement>(`[data-dock-${which}]`);
      if (!btn || btn.disabled) return false;
      btn.click();
      return true;
    },
    [armDelayMs],
  );

  // Nothing focused (the page itself): the keys still answer, unless a dialog
  // is open over the page.
  useEffect(() => {
    if (!hasAsk) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || !bodyHasFocus()) return;
      if (document.querySelector('[aria-modal="true"]')) return;
      // v1.406.0 (part 1): a card in a view that is NOT on screen (the chat
      // kept behind the Code view, `inert`) never answers a key — Enter in
      // the Code view must not press a hidden chat's Allow.
      if (wrapRef.current?.closest("[inert]")) return;
      // v1.406.0 part 7: two coding sessions side by side — a key answers the
      // card of the column that has the focus only (lib/codeSplit); Enter
      // must never press the OTHER column's Allow.
      if (!ownsKeys(wrapRef.current, e.target)) return;
      const action = dockKeyAction(e, null, false);
      if (action && press(action)) e.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [hasAsk, press]);

  // Inside the card: CAPTURE, because the app cards stop their own keys from
  // bubbling (so typing in their fields never reaches the page).
  function onKeyDownCapture(e: ReactKeyboardEvent<HTMLDivElement>) {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    // v1.348.0: a letter picks the matching lettered row (never sends).
    const letter = choiceKey(
      {
        key: e.key,
        ctrlKey: e.ctrlKey,
        altKey: e.altKey,
        metaKey: e.metaKey,
        repeat: e.repeat,
        isComposing: false,
      },
      e.target as Element,
    );
    if (letter) {
      if (Date.now() - shownAtRef.current < armDelayMs) return;
      const row = findChoice(wrapRef.current, e.target as Element, letter);
      if (row) {
        row.click();
        row.focus({ preventScroll: true });
        e.preventDefault();
        e.stopPropagation();
      }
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
      e.target as Element,
      true,
    );
    // 36-a review: Esc from inside the card in the answer window hides the
    // window here, because an app's card stops its keys from bubbling and the
    // window's own listener would never hear it. It never declines. An open
    // menu or dialog keeps its Esc (lib/quickAnswer.escapeHidesWindow).
    if (action === "decline" && !escDeclinesRef.current) {
      if (escapeHidesWindow(e.nativeEvent, document) && hideAnswerWindow()) {
        e.preventDefault();
        e.stopPropagation();
      }
      return;
    }
    if (action && press(action)) {
      e.preventDefault();
      e.stopPropagation();
    }
  }

  if (!head) return null;
  const total = ordered.length;
  // Nothing is running behind the page's own question (v1.332.0): no Stop.
  const stopHere = head.kind === "cloud" ? undefined : onStop;
  return (
    <div
      ref={wrapRef}
      data-testid="dock-ask"
      data-kind={head.kind}
      data-esc-answers={escAnswers ? "" : undefined}
      role="region"
      aria-label={total > 1 ? `A question for you, 1 of ${total}` : "A question for you"}
      tabIndex={-1}
      onKeyDownCapture={onKeyDownCapture}
      className={`relative z-[1] flex max-h-[min(55vh,520px)] flex-col overflow-hidden rounded-[20px] bg-ink-800 outline-none ${EDGE[head.kind]}`}
    >
      {(total > 1 || stopHere) && (
        <div className="-mb-1 flex shrink-0 items-center gap-3 px-4 pt-2.5 text-[12px] text-zinc-500">
          {total > 1 && <span data-testid="dock-ask-count">1 of {total}</span>}
          {stopHere && (
            <button
              type="button"
              data-testid="dock-ask-stop"
              onClick={stopHere}
              title="Stop this reply"
              className="ml-auto rounded-md px-2 py-0.5 text-[12px] text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
            >
              Stop
            </button>
          )}
        </div>
      )}
      <div
        ref={bodyRef}
        data-testid="dock-ask-body"
        tabIndex={0}
        className="min-h-0 flex-1 overflow-y-auto focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-accent/50"
      >
        {head.kind === "cloud" ? (
          <CloudAskCard key={head.id} ask={head.ask} onAnswer={(send) => onCloudAnswer?.(send)} />
        ) : head.kind === "question" ? (
          <AskUserCard
            key={head.id}
            ask={head.ask}
            onAnswer={(answer) =>
              onAnswerQuestion
                ? onAnswerQuestion(head.id, answer)
                : Promise.resolve("This question cannot be answered here.")
            }
            docked
          />
        ) : head.kind === "approval" ? (
          <ApprovalCard
            key={head.id}
            approval={head.approval}
            onConversation={onConversation}
            docked
            planText={planText}
            scope={scope}
            onRedirect={onRedirect}
          />
        ) : head.kind === "elicitation" ? (
          <ElicitationCard
            key={head.id}
            ask={head.ask}
            onAnswer={(act, content) => onAnswerElicitation(head.id, act, content)}
            docked
          />
        ) : (
          <SamplingCard
            key={head.id}
            ask={head.ask}
            onDecide={(dec) => onDecideSampling(head.id, dec)}
            docked
          />
        )}
      </div>
      {/* v1.448.0 (Wave A, A3): ONE quiet line saying where the composer went
          — it is hidden under this card while a question is up. */}
      <p data-testid="dock-ask-box-note" className="-mt-1 shrink-0 px-4 pb-3 text-[11px] text-zinc-500">
        {BOX_COMES_BACK_NOTE}
      </p>
      {/* Review: the live region is mounted with the card and the note is
          put INTO it — a status region mounted together with its words is
          often not announced (the v1.352.0 bell lesson). Empty, it takes no
          space. */}
      <div role="status" data-testid="dock-ask-enter-live" className="shrink-0">
        {enterBlockedOn !== null && enterBlockedOn === head.id && (
          <p
            data-testid="dock-ask-enter-blocked"
            className="-mt-2 px-4 pb-3 text-[12px] font-medium text-tone-warn"
          >
            {enterBlockedNote(head)}
          </p>
        )}
      </div>
    </div>
  );
}
