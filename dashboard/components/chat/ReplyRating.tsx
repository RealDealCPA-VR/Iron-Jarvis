"use client";

/**
 * 👍 / 👎 under a chat reply (v1.320.0).
 *
 * The user's report: the setup checklist said "rate a finished session", the
 * rating lived only on an agent run's own page, and Chat — where the
 * checklist sent them — had nothing to press. Now every settled reply can be
 * rated where it was read:
 *
 *   - 👍 is recorded at once ("Thanks — noted").
 *   - 👎 asks one question, "What should be different next time?". The answer
 *     waits in Improvements as a suggestion (v1.507.0; it was a lesson every
 *     later prompt carried at once) and the line says what became of it in
 *     the daemon's words; Skip records the rating without one (a bare
 *     thumbs-down does not say what to change).
 *
 * The rating is stored by the daemon (POST /chat/feedback — it counts as
 * "Teach it your style") and on the message, so a reopened chat shows what
 * was said instead of asking again. The newest reply shows the buttons; an
 * older one shows them on hover, like its other actions.
 *
 * Calm chat W1-4 (v1.326.0): it lives INSIDE the quiet action row under the
 * reply (the chat page decides when that row shows), as two 28px ghost
 * buttons. The question "Was this helpful?" is read to screen readers; the
 * thumbs say it on screen. The 👎 question wraps onto its own line below the
 * row, and the row stays visible while it is open.
 */

import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { ThumbsDown, ThumbsUp } from "lucide-react";
import { post } from "@/lib/api";
import { REPLY_ACTION_SQUARE } from "@/components/chat/replyActions";

export interface ReplyRatingValue {
  value: "up" | "down";
  /** What the user said should be different (👎 only). */
  note?: string;
  /** v1.507.0 (north-star plan 7.1): what became of the note, in the
   *  daemon's own words ("Noted. Your note waits in Improvements as a
   *  suggestion; …"). Absent on a rating saved before v1.507.0, when a note
   *  was kept as a lesson at once. */
  said?: string;
}

const NOTE_MAX = 500;

export function ReplyRating({
  rating,
  threadId,
  prominent,
  disabled,
  onRated,
}: {
  rating?: ReplyRatingValue;
  threadId: string | null;
  /** The newest reply: its row is always on screen, so the question is
   *  asked (to screen readers). Visibility itself is the row's job. */
  prominent: boolean;
  /** A turn is running — answer when it is done. */
  disabled: boolean;
  onRated: (r: ReplyRatingValue) => void;
}) {
  const noteId = useId();
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevThreadIdRef = useRef(threadId);
  const [asking, setAsking] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevThreadIdRef.current === threadId) return;
    prevThreadIdRef.current = threadId;
    genRef.current += 1;
    busyRef.current = false;
    setAsking(false);
    setNote("");
    setBusy(false);
    setError("");
  }, [threadId]);

  async function send(r: ReplyRatingValue) {
    if (busyRef.current) return;
    const gen = ++genRef.current;
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      const res = await post<{ words?: unknown } | null>("/chat/feedback", {
        rating: r.value,
        comment: r.note ?? "",
        thread_id: threadId ?? "",
      });
      if (!mountedRef.current || genRef.current !== gen) return;
      setAsking(false);
      const said = typeof res?.words === "string" ? res.words.trim().slice(0, 300) : "";
      onRated(r.note && said ? { ...r, said } : r);
    } catch {
      if (!mountedRef.current || genRef.current !== gen) return;
      setError("Couldn't save that — try again.");
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  if (rating) {
    return (
      <span data-testid="reply-rated" className="inline-flex min-w-0 items-center px-1.5 text-[12px] text-zinc-500">
        {rating.value === "up" ? (
          <>
            <ThumbsUp size={11} className="mr-1 inline align-[-1px]" aria-hidden />
            Thanks — noted.
          </>
        ) : rating.note && rating.said ? (
          <>
            <ThumbsDown size={11} className="mr-1 inline align-[-1px]" aria-hidden />
            {rating.said} “{rating.note}”
          </>
        ) : rating.note ? (
          <>
            <ThumbsDown size={11} className="mr-1 inline align-[-1px]" aria-hidden />
            Noted — Jarvis will remember: “{rating.note}”
          </>
        ) : (
          <>
            <ThumbsDown size={11} className="mr-1 inline align-[-1px]" aria-hidden />
            Noted.
          </>
        )}
      </span>
    );
  }

  if (asking) {
    const submit = (e: FormEvent) => {
      e.preventDefault();
      void send({ value: "down", note: note.trim() || undefined });
    };
    return (
      <form data-testid="reply-rating-ask" onSubmit={submit} className="mt-1 max-w-xl basis-full space-y-1.5">
        <label htmlFor={noteId} className="block text-[12px] text-zinc-300">
          What should be different next time?
        </label>
        <div className="flex flex-wrap items-center gap-1.5">
          <input
            id={noteId}
            autoFocus
            value={note}
            maxLength={NOTE_MAX}
            onChange={(e) => setNote(e.target.value)}
            onKeyDown={(e) => {
              // Never bubbles to the composer (Enter submits THIS form).
              e.stopPropagation();
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (e.key === "Escape") setAsking(false);
            }}
            placeholder="e.g. shorter, with bullet points"
            className="field min-w-0 flex-1 text-[13px]"
          />
          <button type="submit" disabled={busy} className="btn-soft px-2.5 py-1 text-[12px]">
            Save
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => void send({ value: "down" })}
            className="rounded-lg px-2 py-1 text-[12px] text-zinc-500 hover:text-zinc-300"
          >
            Skip
          </button>
        </div>
        <p className="text-[11px] text-zinc-500">
          Your answer waits in Improvements as a suggestion, and is used once you keep it.
        </p>
        {error && (
          <p role="alert" className="text-[12px] text-tone-danger">
            {error}
          </p>
        )}
      </form>
    );
  }

  return (
    <span data-testid="reply-rating" className="inline-flex items-center text-[12px] text-zinc-500">
      {prominent && <span className="sr-only">Was this helpful?</span>}
      <button
        type="button"
        disabled={disabled || busy}
        onClick={() => void send({ value: "up" })}
        aria-label="Good reply"
        title="Good reply"
        className={`${REPLY_ACTION_SQUARE} hover:text-tone-success`}
      >
        <ThumbsUp size={13} />
      </button>
      <button
        type="button"
        disabled={disabled || busy}
        onClick={() => setAsking(true)}
        aria-label="Not quite right"
        title="Not quite right — say what to change"
        className={`${REPLY_ACTION_SQUARE} hover:text-tone-danger`}
      >
        <ThumbsDown size={13} />
      </button>
      {error && (
        <span role="alert" className="ml-1 text-tone-danger">
          {error}
        </span>
      )}
    </span>
  );
}
