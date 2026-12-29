"use client";

/**
 * Next leaps 19-c (build-out plan R5.10, idea 19): ONE quiet line under the
 * reply that finished a kind of task for the third time, on three different
 * days:
 *
 *   "This is the third time you've done this. I can draft a skill for this
 *    in tonight's review."  Not for this · Stop noticing repeats
 *
 * The suggestion line's family (components/chat/WorkNotice): the same 11px
 * type, the same accent, no modal, no focus taken. The daemon claimed it
 * once for this kind of task (both lanes' `repeat_line`). Each answer is one
 * press on the daemon's own route:
 *
 *   Not for this          → POST /repeats/{id}/not-for-this (final for that
 *                           kind of task: tonight's review skips it)
 *   Stop noticing repeats → POST /repeats/stop (the setting off, with Undo,
 *                           through the one settings writer)
 *
 * Saying nothing is an answer too: tonight's review drafts the skill, and it
 * waits in Improvements. A 404 or 409 shows the line's own sentence. The
 * answer is handed to `onSettle`, so the page stores it ON THE MESSAGE and a
 * reopened chat shows the answer, never the question.
 */

import { useEffect, useRef, useState } from "react";
import { Lightbulb, Loader2 } from "lucide-react";
import { post } from "@/lib/api";
import { failureOf } from "@/lib/loadFailed";
import { answerNote } from "@/lib/improvements";
import {
  REPEAT_LINE_AFTER_NO,
  REPEAT_LINE_AFTER_STOP,
  REPEAT_LINE_GONE,
  REPEAT_LINE_NOT_FOR_THIS,
  REPEAT_LINE_STOP,
  REPEAT_LINE_STOP_PATH,
  repeatLineNotForThisPath,
  repeatLineWords,
  type ChatRepeatLine,
  type RepeatLineState,
} from "@/lib/repeatLine";

export interface RepeatLineProps {
  line: ChatRepeatLine;
  /** The owner answered: the page stores this on the message and saves. */
  onSettle?: (next: ChatRepeatLine) => void;
}

const DID_NOT_WORK = "That didn't work. Try again.";

export function RepeatLine({ line, onSettle }: RepeatLineProps) {
  const [local, setLocal] = useState<ChatRepeatLine | null>(null);
  const [pending, setPending] = useState<"no" | "stop" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const pendingRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const idRef = useRef(line.id);
  idRef.current = line.id;
  const prevIdRef = useRef(line.id);
  const n = local && local.id === line.id ? local : line;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      pendingRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevIdRef.current === line.id) return;
    prevIdRef.current = line.id;
    genRef.current += 1;
    pendingRef.current = false;
    setLocal(null);
    setPending(null);
    setError(null);
  }, [line.id]);

  function settle(base: ChatRepeatLine, state: RepeatLineState, note: string) {
    const next: ChatRepeatLine = { ...base, state, ...(note ? { note } : {}) };
    setLocal(next);
    onSettle?.(next);
  }

  async function answer(kind: "no" | "stop") {
    if (pendingRef.current) return;
    const base = n;
    const startId = base.id;
    const gen = ++genRef.current;
    const isCurrent = () =>
      mountedRef.current && genRef.current === gen && idRef.current === startId;
    pendingRef.current = true;
    setPending(kind);
    setError(null);
    try {
      if (kind === "no") {
        const res = await post<unknown>(repeatLineNotForThisPath(startId), {});
        if (!isCurrent()) return;
        settle(base, "no", answerNote(res) || REPEAT_LINE_AFTER_NO);
      } else {
        const res = await post<unknown>(REPEAT_LINE_STOP_PATH, {});
        if (!isCurrent()) return;
        settle(base, "stop", answerNote(res) || REPEAT_LINE_AFTER_STOP);
      }
    } catch (e) {
      if (!isCurrent()) return;
      const f = failureOf(e);
      if (f.status === 404 || f.status === 409) {
        settle(base, "gone", REPEAT_LINE_GONE);
        return;
      }
      setError((f.message ?? "").trim() || DID_NOT_WORK);
    } finally {
      if (isCurrent()) {
        pendingRef.current = false;
        setPending(null);
      }
    }
  }

  if (n.state) {
    if (n.state === "gone" && !n.note) return null;
    return (
      <div
        data-testid="repeat-line"
        data-state={n.state}
        role="status"
        className="mt-1 min-w-0 break-words text-[11px] text-zinc-500"
      >
        <span data-testid="repeat-line-answered">{n.note ?? ""}</span>
      </div>
    );
  }

  const busy = pending !== null;
  const action =
    "rounded px-1 py-px text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-accent-soft disabled:opacity-40";
  return (
    <div data-testid="repeat-line" data-state="open" className="mt-1 min-w-0 text-[11px] text-zinc-500">
      <div className="flex min-w-0 max-w-full flex-wrap items-center gap-x-1.5 gap-y-1">
        <Lightbulb size={10} className="shrink-0 text-accent-soft/70" aria-hidden="true" />
        <span className="min-w-0 break-words" data-testid="repeat-line-words">
          {repeatLineWords(n.times)}
        </span>
        <span className="inline-flex flex-wrap items-center gap-0.5">
          <button
            type="button"
            data-testid="repeat-line-no"
            disabled={busy}
            onClick={() => void answer("no")}
            className={action}
          >
            {pending === "no" && <Loader2 size={10} className="mr-0.5 inline animate-spin" />}
            {REPEAT_LINE_NOT_FOR_THIS}
          </button>
          <span aria-hidden="true">·</span>
          <button
            type="button"
            data-testid="repeat-line-stop"
            disabled={busy}
            onClick={() => void answer("stop")}
            className={action}
          >
            {pending === "stop" && <Loader2 size={10} className="mr-0.5 inline animate-spin" />}
            {REPEAT_LINE_STOP}
          </button>
        </span>
      </div>
      {error && (
        <p data-testid="repeat-line-error" role="alert" className="mt-1 text-[11px] text-tone-danger">
          {error}
        </p>
      )}
    </div>
  );
}
