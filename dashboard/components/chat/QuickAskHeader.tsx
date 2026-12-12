"use client";

/**
 * The slim header of Quick Ask's answer window (next leaps 36-a, R2.2). The
 * chat page drawn compact (lib/quickAnswer) has no chat list, no Chat | Code
 * switch and no top bar; this one quiet line names the window and offers its
 * one way onward: "Continue in the main window" opens the same saved chat
 * there. It waits until there is a saved chat to continue (the first message
 * names it, at send).
 *
 * 36-c (R4.42): the hotkey now shows the last answer again, not an empty box,
 * until a new one starts, so the header also offers "New question" (in the
 * desktop app, once there is a saved chat): the desktop lets this answer go
 * and opens the Quick Ask box empty. Both are quiet text buttons.
 */

import { AppWindow, SquarePen } from "lucide-react";

export const QUICK_ASK_NAME = "Quick Ask";
export const CONTINUE_IN_MAIN_WORDS = "Continue in the main window";
export const NEW_QUESTION_WORDS = "New question";

const QUIET_BUTTON =
  "inline-flex h-7 min-w-0 shrink items-center gap-1.5 rounded-lg px-2 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent disabled:hover:text-zinc-400";

export function QuickAskHeader({
  canContinue,
  onContinue,
  canNewQuestion = false,
  onNewQuestion,
}: {
  canContinue: boolean;
  onContinue: () => void;
  canNewQuestion?: boolean;
  onNewQuestion?: () => void;
}) {
  return (
    <div
      data-testid="quick-ask-header"
      className="flex h-9 min-w-0 shrink-0 items-center justify-between gap-2 px-1"
    >
      <span className="min-w-0 shrink-[2] truncate text-[13px] font-medium text-zinc-300">{QUICK_ASK_NAME}</span>
      <div className="flex min-w-0 items-center gap-0.5">
        {canNewQuestion && onNewQuestion && (
          <button
            type="button"
            data-testid="quick-ask-new"
            onClick={() => onNewQuestion()}
            aria-label={NEW_QUESTION_WORDS}
            title="Ask something new in the Quick Ask box"
            className={QUIET_BUTTON}
          >
            <SquarePen size={13} className="shrink-0" aria-hidden />
            {/* Under 420 px (the window can be narrowed to 380) the press is
                its icon, so "Continue in the main window" keeps its words
                (e2e/quick-ask-window.spec.ts measures both widths). */}
            <span className="min-w-0 truncate max-[419px]:sr-only">{NEW_QUESTION_WORDS}</span>
          </button>
        )}
        <button
          type="button"
          data-testid="quick-ask-continue"
          disabled={!canContinue}
          onClick={() => {
            if (canContinue) onContinue();
          }}
          title={canContinue ? "Open this chat in the main window" : "Ask something first"}
          className={QUIET_BUTTON}
        >
          <AppWindow size={13} className="shrink-0" aria-hidden />
          <span className="min-w-0 truncate">{CONTINUE_IN_MAIN_WORDS}</span>
        </button>
      </div>
    </div>
  );
}
