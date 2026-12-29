"use client";

/**
 * 03-b (build-out plan R3.35, idea 03): ONE quiet line under ONE reply in the
 * chat for a folder, when Iron Jarvis noticed something there in your own
 * record:
 *
 *   "“Tidy the intake folder” failed on 29 November and was not picked up
 *    again. Look at it?"  Yes · No · Stop suggesting this kind
 *     From: the run, Ended: failed …   (the facts it is based on)
 *
 * The client question's family (components/chat/ClientQuestion): the same
 * 11px type, the same accent, no modal, no focus taken. Each answer is one
 * press on the suggestion's OWN route (03-a's, the page's):
 *
 *   Yes  → POST /proposals/{id}/approve: a suggestion that opens a chat
 *          goes there (a new chat in that folder; nothing is sent), one that
 *          starts work names THIS chat, so its result comes back here.
 *          Emergency stop refuses it there, in its own words.
 *   No   → POST /proposals/{id}/reject
 *   Stop → POST /proposals/{id}/reject {stop_kind: true} (its kind's switch
 *          off, with Undo, through the one settings writer)
 *
 * A 404 or 409 (answered somewhere else, or no longer true) shows the line's
 * own sentence instead (WORK_NOTICE_GONE). The answer is handed to `onSettle`, so the page stores
 * it ON THE MESSAGE and a reopened chat shows the answer, never the question.
 * On screen, the line is its bell row read (lib/workNotice).
 *
 * 03-d: the third No in a row to one kind carries "Stop suggesting this
 * kind?" (the reject route's `ask_stop`): the answered line asks it once,
 * with Stop suggesting this kind (that kind's own stop route) and Keep
 * suggesting (presses nothing). It is not stored on the message: the
 * question is asked once, and a reopened chat shows only the answer.
 */

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Lightbulb, Loader2 } from "lucide-react";
import { post } from "@/lib/api";
import { failureOf } from "@/lib/loadFailed";
import { answerNote, askStopOf, doorNav, noticeDoor, type AskStop } from "@/lib/improvements";
import {
  WORK_NOTICE_AFTER_CHAT,
  WORK_NOTICE_AFTER_NO,
  WORK_NOTICE_AFTER_RUN,
  WORK_NOTICE_GONE,
  WORK_NOTICE_NO,
  WORK_NOTICE_STOP,
  WORK_NOTICE_YES,
  noteNoticeSeen,
  workNoticeApprovePath,
  workNoticeRejectPath,
  type ChatWorkNotice,
  type WorkNoticeState,
} from "@/lib/workNotice";

export interface WorkNoticeProps {
  notice: ChatWorkNotice;
  /** This chat's id at the press (a Yes that starts work reports here). */
  chatThreadId?: () => string;
  /** The owner answered: the page stores this on the message and saves. */
  onSettle?: (next: ChatWorkNotice) => void;
}

const DID_NOT_WORK = "That didn't work. Try again, or answer it on Improvements.";

export function WorkNotice({ notice, chatThreadId, onSettle }: WorkNoticeProps) {
  const [local, setLocal] = useState<ChatWorkNotice | null>(null);
  const [pending, setPending] = useState<"yes" | "no" | "stop" | null>(null);
  const [error, setError] = useState<string | null>(null);
  // 03-d: the question the third No in a row carried (until answered).
  const [ask, setAsk] = useState<AskStop | null>(null);
  const [asking, setAsking] = useState(false);
  const pendingRef = useRef(false);
  const askingRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const idRef = useRef(notice.id);
  idRef.current = notice.id;
  const n = local && local.id === notice.id ? local : notice;
  const id = notice.id;
  const prevIdRef = useRef(id);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      pendingRef.current = false;
      askingRef.current = false;
    };
  }, []);

  // "A suggestion shown in chat marks its bell row read" (lib/workNotice).
  useEffect(() => {
    noteNoticeSeen(id);
    if (prevIdRef.current === id) return;
    prevIdRef.current = id;
    genRef.current += 1;
    pendingRef.current = false;
    askingRef.current = false;
    setLocal(null);
    setPending(null);
    setError(null);
    setAsk(null);
    setAsking(false);
  }, [id]);

  function settle(base: ChatWorkNotice, state: WorkNoticeState, note: string) {
    const next: ChatWorkNotice = { ...base, state, ...(note ? { note } : {}) };
    setLocal(next);
    onSettle?.(next);
  }

  async function answer(kind: "yes" | "no" | "stop") {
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
      if (kind === "yes") {
        const chat = base.how === "run" ? (chatThreadId?.() ?? "").trim() : "";
        const res = await post<unknown>(workNoticeApprovePath(startId), chat ? { chat_thread_id: chat } : {});
        if (!isCurrent()) return;
        const door = noticeDoor(res);
        settle(base, "yes", answerNote(res) || (base.how === "run" ? WORK_NOTICE_AFTER_RUN : WORK_NOTICE_AFTER_CHAT));
        if (door) doorNav.go(door);
      } else if (kind === "no") {
        const res = await post<unknown>(workNoticeRejectPath(startId), {});
        if (!isCurrent()) return;
        settle(base, "no", WORK_NOTICE_AFTER_NO);
        setAsk(askStopOf(res));
      } else {
        const res = await post<unknown>(workNoticeRejectPath(startId), { stop_kind: true });
        if (!isCurrent()) return;
        settle(base, "stop", answerNote(res) || WORK_NOTICE_AFTER_NO);
      }
    } catch (e) {
      if (!isCurrent()) return;
      const f = failureOf(e);
      if (f.status === 404 || f.status === 409) {
        // Answered somewhere else, or no longer true: the line's own words
        // (the route's say "proposal is already …").
        settle(base, "gone", WORK_NOTICE_GONE);
        return;
      }
      // Refused (Emergency stop, a run that could not start): the route's
      // own sentence ("Emergency stop is on, so nothing starts. …").
      setError((f.message ?? "").trim() || DID_NOT_WORK);
    } finally {
      if (isCurrent()) {
        pendingRef.current = false;
        setPending(null);
      }
    }
  }

  async function stopKind(q: AskStop) {
    if (askingRef.current) return;
    const base = n;
    const startId = base.id;
    const gen = ++genRef.current;
    const isCurrent = () =>
      mountedRef.current && genRef.current === gen && idRef.current === startId;
    askingRef.current = true;
    setAsking(true);
    setError(null);
    try {
      const res = await post<unknown>(q.stop.path, q.stop.body);
      if (!isCurrent()) return;
      setAsk(null);
      settle(base, "stop", answerNote(res) || q.stop.note || WORK_NOTICE_AFTER_NO);
    } catch (e) {
      if (!isCurrent()) return;
      setError((failureOf(e).message ?? "").trim() || DID_NOT_WORK);
    } finally {
      if (isCurrent()) {
        askingRef.current = false;
        setAsking(false);
      }
    }
  }

  if (n.state) {
    if (n.state === "gone" && !n.note) return null;
    const quiet =
      "rounded px-1 py-px text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-accent-soft disabled:opacity-40";
    return (
      <div
        data-testid="work-notice"
        data-state={n.state}
        role="status"
        className="mt-1 min-w-0 break-words text-[11px] text-zinc-500"
      >
        <span data-testid="work-notice-answered">{n.note ?? ""}</span>
        {ask && n.state === "no" ? (
          <span data-testid="work-notice-ask" className="ml-1 inline-flex min-w-0 flex-wrap items-center gap-x-1.5">
            <span className="min-w-0 break-words">{ask.why ? ask.why + " " + ask.question : ask.question}</span>
            <button
              type="button"
              data-testid="work-notice-ask-stop"
              disabled={asking}
              title={ask.stop.note || undefined}
              onClick={() => void stopKind(ask)}
              className={quiet}
            >
              {asking && <Loader2 size={10} className="mr-0.5 inline animate-spin" />}
              {ask.stop.label}
            </button>
            <span aria-hidden="true">·</span>
            <button
              type="button"
              data-testid="work-notice-ask-keep"
              disabled={asking}
              onClick={() => setAsk(null)}
              className={quiet}
            >
              {ask.keepLabel}
            </button>
          </span>
        ) : null}
        {error && (
          <p data-testid="work-notice-error" role="alert" className="mt-1 text-[11px] text-tone-danger">
            {error}
          </p>
        )}
      </div>
    );
  }

  const busy = pending !== null;
  const action =
    "rounded px-1 py-px text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-accent-soft disabled:opacity-40";
  return (
    <div data-testid="work-notice" data-state="open" className="mt-1 min-w-0 text-[11px] text-zinc-500">
      <div className="flex min-w-0 max-w-full flex-wrap items-center gap-x-1.5 gap-y-1">
        <Lightbulb size={10} className="shrink-0 text-accent-soft/70" aria-hidden="true" />
        <span className="min-w-0 break-words" data-testid="work-notice-title">
          {n.title}
        </span>
        <span className="inline-flex flex-wrap items-center gap-0.5">
          <button
            type="button"
            data-testid="work-notice-yes"
            disabled={busy}
            onClick={() => void answer("yes")}
            className={action}
          >
            {pending === "yes" && <Loader2 size={10} className="mr-0.5 inline animate-spin" />}
            {WORK_NOTICE_YES}
          </button>
          <span aria-hidden="true">·</span>
          <button
            type="button"
            data-testid="work-notice-no"
            disabled={busy}
            onClick={() => void answer("no")}
            className={action}
          >
            {pending === "no" && <Loader2 size={10} className="mr-0.5 inline animate-spin" />}
            {WORK_NOTICE_NO}
          </button>
          <span aria-hidden="true">·</span>
          <button
            type="button"
            data-testid="work-notice-stop"
            disabled={busy}
            onClick={() => void answer("stop")}
            className={action}
          >
            {pending === "stop" && <Loader2 size={10} className="mr-0.5 inline animate-spin" />}
            {WORK_NOTICE_STOP}
          </button>
        </span>
      </div>
      {n.facts.length > 0 && (
        <ul data-testid="work-notice-facts" className="mt-0.5 space-y-0.5 pl-4 text-zinc-600">
          {n.facts.map((f, k) => (
            <li key={k} className="min-w-0 break-words">
              {f.link ? (
                <Link href={f.link} className="underline decoration-dotted underline-offset-2 hover:text-zinc-300">
                  {f.text}
                </Link>
              ) : (
                f.text
              )}
            </li>
          ))}
        </ul>
      )}
      {error && (
        <p data-testid="work-notice-error" role="alert" className="mt-1 text-[11px] text-tone-danger">
          {error}
        </p>
      )}
    </div>
  );
}
