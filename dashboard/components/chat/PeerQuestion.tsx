"use client";

/**
 * Next leaps 41-b: under a paired computer's question in the chat that sent
 * it the task ("desk has a question"), the way to answer it:
 *
 *   desk waits for your answer until 14:32, then decides by itself.
 *   [The blue list] [The red list]            (its choices, when it gave some)
 *   [ Your answer .................. ] [Send answer]
 *
 * A choice sends that choice; the box sends your own words (Enter or the one
 * main button). The daemon claims the question, sends it to that computer and
 * settles the line (`POST /peers/{peer}/answer`); the answer is handed to
 * `onSettle` too, so the page stores it ON THE MESSAGE and a reopened chat
 * shows the answer, never the box again. A question that can no longer be
 * answered (410: the task ended or the wait ran out; 404: it is not in this
 * chat) shows its words instead. A press refused because ANOTHER press got
 * there first (409: answered, or being sent, from another window) only says
 * so: it never ends the question here, because the line on the daemon says
 * how it stands and the chat's re-read brings it. Nothing here moves by itself: no
 * timer, no refresh (the time it waits until is a fact, not a countdown).
 *
 * Stacks at 390 px: the choices wrap, the box takes the row's width.
 */

import { useEffect, useRef, useState } from "react";
import { Loader2 } from "lucide-react";
import { post } from "@/lib/api";
import { failureOf, serverSentence } from "@/lib/loadFailed";
import {
  PEER_ANSWERED,
  PEER_ANSWER_CHARS,
  PEER_ANSWER_FAILED,
  PEER_ANSWER_PLACEHOLDER,
  PEER_ANSWER_SEND,
  goneWords,
  peerAnswerPath,
  sentWords,
  waitsWords,
  type ChatPeerQuestion,
} from "@/lib/peerQuestion";

export interface PeerQuestionProps {
  question: ChatPeerQuestion;
  /** This chat's id at the press. */
  chatThreadId: () => string;
  /** The question was answered (or is gone): the page stores it and saves. */
  onSettle?: (next: ChatPeerQuestion) => void;
}

function clock(iso: string): string {
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "";
  return new Date(t).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
}

export function PeerQuestion({ question, chatThreadId, onSettle }: PeerQuestionProps) {
  const [local, setLocal] = useState<ChatPeerQuestion | null>(null);
  const [text, setText] = useState("");
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [said, setSaid] = useState("");
  const [note, setNote] = useState<string | null>(null);
  const inFlightRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevIdRef = useRef(question.id);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
    };
  }, []);

  useEffect(() => {
    if (prevIdRef.current === question.id) return;
    prevIdRef.current = question.id;
    genRef.current += 1;
    inFlightRef.current = false;
    setLocal(null);
    setText("");
    setPending(null);
    setError(null);
    setSaid("");
    setNote(null);
  }, [question.id]);

  const q = local && local.id === question.id ? local : question;

  function settle(next: ChatPeerQuestion) {
    setLocal(next);
    onSettle?.(next);
  }

  async function send(answer: string) {
    const words = answer.trim();
    if (!words || inFlightRef.current || pending) return;
    const snap = q;
    const mine = genRef.current;
    inFlightRef.current = true;
    setPending(words);
    setError(null);
    setNote(null);
    try {
      const res = await post<{ said?: unknown }>(peerAnswerPath(snap.peer), {
        thread_id: chatThreadId(),
        question_id: snap.id,
        text: words,
      });
      if (!mountedRef.current || genRef.current !== mine) return;
      setSaid(typeof res?.said === "string" && res.said ? res.said : sentWords(snap.peer));
      settle({ ...snap, state: "answered", answer: words });
      setText("");
    } catch (e) {
      if (!mountedRef.current || genRef.current !== mine) return;
      const f = failureOf(e);
      const message = (f.message ?? "").trim();
      if (f.status === 410 || f.status === 404) {
        settle({ ...snap, state: "gone", words: message || goneWords(snap.peer) });
        return;
      }
      if (f.status === 409) {
        // Another press got there first: its words, and the line is left as
        // the daemon keeps it (never saved as gone from here).
        setNote(message || PEER_ANSWER_FAILED);
        return;
      }
      // A 4xx says why in the user's words; so does this route's 502 (the
      // answer did not reach that computer: its words, never engine text).
      setError((serverSentence(f) || f.status === 502) && message ? message : PEER_ANSWER_FAILED);
    } finally {
      if (genRef.current === mine) {
        inFlightRef.current = false;
        if (mountedRef.current) setPending(null);
      }
    }
  }

  if (q.state === "answered") {
    return (
      <div data-testid="peer-question" data-state="answered" role="status" className="mt-1 min-w-0 text-[12px] text-zinc-400">
        <p className="min-w-0 break-words">
          <span className="text-zinc-500">{PEER_ANSWERED}</span> <span data-testid="peer-question-answer">{q.answer ?? ""}</span>
        </p>
        {said && <p className="min-w-0 break-words text-[11px] text-zinc-500">{said}</p>}
      </div>
    );
  }
  if (q.state === "gone") {
    return (
      <p data-testid="peer-question" data-state="gone" role="status" className="mt-1 min-w-0 break-words text-[11px] text-zinc-500">
        {q.words || goneWords(q.peer)}
      </p>
    );
  }

  const busy = pending !== null;
  return (
    <div data-testid="peer-question" data-state="open" className="mt-1.5 min-w-0 space-y-1.5 text-[12px]">
      <p className="min-w-0 break-words text-[11px] text-zinc-500" data-testid="peer-question-waits">
        {waitsWords(q.peer, q.until, clock)}
      </p>
      {q.choices.length > 0 && (
        <div className="flex min-w-0 flex-wrap gap-1.5" data-testid="peer-question-choices">
          {q.choices.map((c) => (
            <button
              key={c}
              type="button"
              disabled={busy}
              onClick={() => void send(c)}
              className="max-w-full break-words rounded-md border border-white/10 px-2 py-0.5 text-left text-zinc-300 hover:bg-white/[0.06] disabled:opacity-40"
            >
              {pending === c && <Loader2 size={10} className="mr-1 inline animate-spin" aria-hidden />}
              {c}
            </button>
          ))}
        </div>
      )}
      <form
        className="flex min-w-0 flex-wrap items-center gap-1.5"
        onSubmit={(e) => {
          e.preventDefault();
          void send(text);
        }}
      >
        <input
          type="text"
          value={text}
          maxLength={PEER_ANSWER_CHARS}
          disabled={busy}
          onChange={(e) => setText(e.target.value)}
          placeholder={PEER_ANSWER_PLACEHOLDER}
          aria-label={PEER_ANSWER_PLACEHOLDER}
          data-testid="peer-question-box"
          className="min-w-0 flex-1 basis-40 rounded-md border border-white/10 bg-transparent px-2 py-1 text-zinc-200 placeholder:text-zinc-600"
        />
        <button
          type="submit"
          disabled={busy || !text.trim()}
          data-testid="peer-question-send"
          className="btn-accent shrink-0 px-2 py-1 text-[12px] disabled:opacity-40"
        >
          {busy && pending === text.trim() && <Loader2 size={11} className="mr-1 inline animate-spin" aria-hidden />}
          {PEER_ANSWER_SEND}
        </button>
      </form>
      {note && (
        <p role="status" data-testid="peer-question-note" className="min-w-0 break-words text-[11px] text-zinc-500">
          {note}
        </p>
      )}
      {error && (
        <p role="alert" data-testid="peer-question-error" className="text-[11px] text-tone-danger">
          {error}
        </p>
      )}
    </div>
  );
}
