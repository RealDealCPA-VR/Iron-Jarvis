"use client";

/**
 * 26-a (R2.16): the line Iron Jarvis writes in a Chat › Code session when
 * review comments arrive on its pull request ("3 review comments from sam
 * arrived."). The session's NEWEST such line (`card`; lib/prComments
 * cardLineIndex) carries the ONE card: every comment of the pull request
 * still to answer, whichever line said it arrived, each with a tick (an
 * owner's, a member's or a collaborator's are ticked; someone from outside
 * the repository and a bot are not, and say so), its place, its words and
 * Set aside. ONE main button for the view, Answer these: one coding turn in
 * the session, which the page follows like any turn. One press answers at
 * most the view's `maxAnswer` (the daemon refuses more): the first ticks stop
 * there, a full card takes no further tick, and it says how many wait for
 * the next press. Set aside's Undo is a folded quiet line under the list
 * ("Set aside (1)"): its rows offer Bring back, and so do a comment's that
 * was answered with no change to its file (to be answered again). A quiet
 * text button, Stop telling me about comments here (the bell row; its Undo,
 * Tell me again). An older line is its sentence alone.
 *
 * The comments are read when the card is drawn, when a reply in the session
 * ends, and after a press (lib/prComments: no GitHub call; nothing is ever
 * sent to GitHub). A card with nothing left to answer is its sentence and
 * the quiet stop. A comment's words are plain text, never Markdown: a person
 * wrote them on GitHub.
 *
 * 26-b (R3.10): Answer these answers each comment in a turn of its own and
 * commits each answer on the session's branch; while it works the card reads
 * again every few seconds (only while it is on screen), and Iron Jarvis's
 * closing line ("Answered 3 review comments: 3 commits…") carries the card
 * from then on. The card then lists each answered comment's commit and its
 * reply, which the user can edit; the model's one-line reason sits under it,
 * marked as the model's, and is sent only while its tick is left on. ONE
 * press, Push and reply, pushes the branch and posts exactly the text shown.
 * Nothing leaves the PC without it. A reply GitHub did not take says so and
 * waits for the next press.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import {
  PR_COMMENTS_ADD_REASON,
  PR_COMMENTS_BRING_BACK,
  PR_COMMENTS_MODEL_REASON,
  PR_COMMENTS_NOTHING_SENT,
  PR_COMMENTS_OPEN,
  PR_COMMENTS_PUSH_AND_REPLY,
  PR_COMMENTS_QUIET_NOTE,
  PR_COMMENTS_REPLIED,
  PR_COMMENTS_LONG_REPLY,
  PR_COMMENTS_SEND_NOTE,
  PR_COMMENTS_SEND_THIS,
  PR_COMMENTS_SET_ASIDE,
  PR_COMMENTS_STOP,
  PR_COMMENTS_TELL_AGAIN,
  answerButtonWords,
  answerPrComments,
  arrivedWords,
  authorLabel,
  capWords,
  commitWords,
  decodePrCommentsLine,
  firstTicks,
  getPrComments,
  notPostedWords,
  openComments,
  putAwayComments,
  putAwayWords,
  pushButtonWords,
  repliesSent,
  repliesToSend,
  REPLY_CHARS,
  replyRoom,
  replyText,
  sendPrReplies,
  setAsidePrComment,
  setPrCommentsQuiet,
  stateWords,
  type PrCommentsView,
} from "@/lib/prComments";

/** 26-b: how often the card reads again while Answer these still works. */
export const ANSWER_RUN_READ_MS = 3_000;

const QUIET =
  "inline-flex h-7 items-center rounded-lg px-2 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:cursor-not-allowed disabled:opacity-40";

function errorText(e: unknown, fallback: string): string {
  return e instanceof Error && e.message ? e.message : fallback;
}

export function PrCommentsLine({
  threadId,
  raw,
  content,
  archived,
  busy,
  card = false,
  onAnswered,
  onRunRead,
}: {
  threadId: string;
  /** The line's `prComments` field ({ids, n, authors, stopped}). */
  raw: unknown;
  /** The line's own words (said as they are for a line that stopped). */
  content: string;
  archived: boolean;
  /** A reply runs in the session: nothing new can start. */
  busy: boolean;
  /** The session's newest line of arrived comments: it carries the card. */
  card?: boolean;
  /** Answer these started this turn: the page follows it. */
  onAnswered?: (turnId: string) => void;
  /** 26-b: the card read the comments while Answer these works, or saw it
   *  end: the page reads the session again (its hidden turns are followed as
   *  they start, and its closing line shows without a reload). */
  onRunRead?: () => void;
}) {
  const line = decodePrCommentsLine(raw);
  const daemonEpoch = useDaemonEpoch();
  const [view, setView] = useState<PrCommentsView | null>(null);
  const [ticks, setTicks] = useState<Set<string> | null>(null);
  const [working, setWorking] = useState("");
  const [error, setError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [showAway, setShowAway] = useState(false);
  // 26-b: the card's own text for each reply (absent = the draft), which
  // replies are left unticked, and which drop the model's reason.
  const [texts, setTexts] = useState<Record<string, string>>({});
  const [unsent, setUnsent] = useState<Set<string>>(() => new Set());
  const [noReason, setNoReason] = useState<Set<string>>(() => new Set());
  const seq = useRef(0);
  const genRef = useRef(0);
  const workingRef = useRef(false);
  const mountedRef = useRef(true);
  const prevThreadIdRef = useRef(threadId);
  const wasRunning = useRef(false);
  const stopped = !line || line.stopped || line.ids.length === 0;
  const drawn = card && !stopped;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      seq.current += 1;
      genRef.current += 1;
    };
  }, []);

  useEffect(() => {
    if (prevThreadIdRef.current === threadId) return;
    prevThreadIdRef.current = threadId;
    genRef.current += 1;
    seq.current += 1;
    workingRef.current = false;
    wasRunning.current = false;
    setView(null);
    setTicks(null);
    setWorking("");
    setError("");
    setLoadError("");
    setShowAway(false);
    setTexts({});
    setUnsent(new Set());
    setNoReason(new Set());
  }, [threadId]);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    const myGen = genRef.current;
    try {
      const got = await getPrComments(threadId);
      if (!mountedRef.current || mine !== seq.current || myGen !== genRef.current) return;
      setView(got);
      setLoadError("");
    } catch (e) {
      if (!mountedRef.current || mine !== seq.current || myGen !== genRef.current) return;
      setLoadError(errorText(e, "The review comments could not be loaded."));
    }
  }, [threadId]);

  // The card is read when it is drawn, and again each time a reply in the
  // session ends (an Answer these reply settles its comments then). Never on
  // a clock; an older line reads nothing.
  useEffect(() => {
    if (drawn && !busy) void load();
  }, [drawn, busy, load, daemonEpoch]);

  // 26-b: while Answer these still works through its comments (one turn and
  // one commit each), read again every few seconds — only while the card is
  // on screen — so its commits and replies appear as they are made.
  const running = !!view?.answeringRun;
  useVisibleInterval(
    () => {
      if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
      void load();
    },
    ANSWER_RUN_READ_MS,
    drawn && running,
  );

  // 26-b: each read while the run works, and the first read after it ended,
  // tell the page (never on a read of a card that saw no run).
  const runRead = useRef(onRunRead);
  runRead.current = onRunRead;
  useEffect(() => {
    if (!view) return;
    if (view.answeringRun || wasRunning.current) runRead.current?.();
    wasRunning.current = view.answeringRun;
  }, [view]);

  if (!line) return null;
  if (stopped) {
    return (
      <p data-testid="pr-comments-line" data-stopped="true" className="text-[13px] text-zinc-400">
        {content}
      </p>
    );
  }
  // 26-b: Iron Jarvis's closing line of an Answer these run is its own words.
  const heading = line.answered ? content : arrivedWords(line.n, line.authors);
  if (!drawn) {
    return (
      <p data-testid="pr-comments-line" className="text-[13px] text-zinc-400">
        {heading}
      </p>
    );
  }
  const open = openComments(view);
  const away = putAwayComments(view);
  // One press answers at most `max` (the daemon refuses more): the first
  // ticks stop there, and a full card takes no further tick.
  const max = view?.maxAnswer ?? 20;
  const picked = ticks ?? firstTicks(open, max);
  const chosen = open.filter((c) => picked.has(c.id) && c.state === "new").map((c) => c.id);
  const full = chosen.length >= max;
  const fresh = open.filter((c) => c.state === "new").length;
  const locked = archived || busy || working !== "";
  // 26-b: Push and reply.
  const toSend = repliesToSend(view);
  const sent = repliesSent(view);
  const sending = toSend.filter((c) => !unsent.has(c.id));
  const cardText = (id: string, draft: string) => texts[id] ?? draft;
  const finalText = (c: (typeof toSend)[number]) =>
    replyText(cardText(c.id, c.replyDraft), c.reason, !noReason.has(c.id));
  const emptyReply = sending.some((c) => !cardText(c.id, c.replyDraft).trim());
  // The daemon refuses a reply longer than REPLY_CHARS (the model's reason
  // included): said here, and nothing is sent.
  const longReply = sending.some((c) => finalText(c).length > REPLY_CHARS);

  function flip(set: Set<string>, id: string, on: boolean): Set<string> {
    const next = new Set(set);
    if (on) next.add(id);
    else next.delete(id);
    return next;
  }

  function toggle(id: string, on: boolean) {
    // A full card takes no further tick (the box is disabled too).
    if (on && full) return;
    const next = new Set(picked);
    if (on) next.add(id);
    else next.delete(id);
    setTicks(next);
  }

  async function act(name: string, fn: (stillCurrent: () => boolean) => Promise<void>, fallback: string) {
    if (workingRef.current) return;
    const myGen = genRef.current;
    const stillCurrent = () => mountedRef.current && genRef.current === myGen;
    workingRef.current = true;
    setWorking(name);
    setError("");
    try {
      await fn(stillCurrent);
    } catch (e) {
      if (stillCurrent()) setError(errorText(e, fallback));
    } finally {
      if (stillCurrent()) await load();
      if (genRef.current === myGen) {
        workingRef.current = false;
        if (mountedRef.current) setWorking("");
      }
    }
  }

  return (
    <div data-testid="pr-comments-line" className="min-w-0 space-y-2 text-[13px]">
      <p className="text-zinc-300">{heading}</p>
      {open.length > 0 ? (
        <ul data-testid="pr-comments-list" className="min-w-0 space-y-1.5">
          {open.map((c) => {
            const state = stateWords(c);
            return (
              <li
                key={c.id}
                data-testid="pr-comment"
                data-id={c.id}
                className="flex min-w-0 gap-2 rounded-lg border border-white/[0.06] px-2 py-1.5"
              >
                <input
                  type="checkbox"
                  data-testid="pr-comment-tick"
                  className="mt-1 h-3.5 w-3.5 shrink-0 accent-accent"
                  checked={picked.has(c.id) && c.state === "new"}
                  disabled={locked || c.state !== "new" || (full && !picked.has(c.id))}
                  onChange={(e) => toggle(c.id, e.target.checked)}
                  aria-label={`Answer the comment from ${c.author}`}
                />
                <div className="min-w-0 flex-1 space-y-0.5">
                  <p className="flex min-w-0 flex-wrap items-baseline gap-x-2 text-[12px] text-zinc-500">
                    <span className="text-zinc-300">{c.author}</span>
                    <span data-testid="pr-comment-who">{authorLabel(c.authorKind)}</span>
                    <span className="min-w-0 break-all font-mono">{c.place}</span>
                    {state ? <span data-testid="pr-comment-state">{state}</span> : null}
                  </p>
                  <p data-testid="pr-comment-words" className="line-clamp-4 whitespace-pre-wrap break-words text-zinc-300">
                    {c.body}
                  </p>
                  <div className="flex flex-wrap items-center gap-1">
                    <button
                      type="button"
                      data-testid="pr-comment-aside"
                      className={QUIET}
                      disabled={locked || c.state !== "new"}
                      onClick={() =>
                        void act("aside", () => setAsidePrComment(threadId, c.id, true), "It could not be set aside.")
                      }
                    >
                      {PR_COMMENTS_SET_ASIDE}
                    </button>
                    {c.url ? (
                      <a
                        href={c.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="text-[12px] text-accent underline-offset-2 hover:underline"
                      >
                        {PR_COMMENTS_OPEN}
                      </a>
                    ) : null}
                  </div>
                </div>
              </li>
            );
          })}
        </ul>
      ) : null}
      {full && fresh > chosen.length ? (
        <p data-testid="pr-comments-cap" className="text-[12px] text-zinc-500">
          {capWords(max, fresh - chosen.length)}
        </p>
      ) : null}
      {away.length > 0 ? (
        <div data-testid="pr-comments-away" className="min-w-0 space-y-1.5">
          <button
            type="button"
            data-testid="pr-comments-away-toggle"
            className={QUIET}
            aria-expanded={showAway}
            onClick={() => setShowAway((v) => !v)}
          >
            {putAwayWords(away)}
          </button>
          {showAway ? (
            <ul className="min-w-0 space-y-1.5">
              {away.map((c) => (
                <li
                  key={c.id}
                  data-testid="pr-comment-away"
                  data-id={c.id}
                  className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-0.5 rounded-lg border border-white/[0.06] px-2 py-1.5 text-[12px] text-zinc-500"
                >
                  <span className="text-zinc-300">{c.author}</span>
                  <span className="min-w-0 break-all font-mono">{c.place}</span>
                  <span>{stateWords(c)}</span>
                  <p className="line-clamp-2 w-full whitespace-pre-wrap break-words text-zinc-400">{c.body}</p>
                  <button
                    type="button"
                    data-testid="pr-comment-back"
                    className={QUIET}
                    disabled={locked}
                    onClick={() =>
                      void act("back", () => setAsidePrComment(threadId, c.id, false), "It could not be brought back.")
                    }
                  >
                    {PR_COMMENTS_BRING_BACK}
                  </button>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
      {toSend.length > 0 ? (
        <div data-testid="pr-replies" className="min-w-0 space-y-1.5">
          <ul className="min-w-0 space-y-1.5">
            {toSend.map((c) => {
              const on = !unsent.has(c.id);
              const withReason = !noReason.has(c.id);
              return (
                <li
                  key={c.id}
                  data-testid="pr-reply"
                  data-id={c.id}
                  className="min-w-0 space-y-1 rounded-lg border border-white/[0.06] px-2 py-1.5"
                >
                  <p className="flex min-w-0 flex-wrap items-baseline gap-x-2 text-[12px] text-zinc-500">
                    <input
                      type="checkbox"
                      data-testid="pr-reply-tick"
                      className="h-3.5 w-3.5 shrink-0 self-center accent-accent"
                      checked={on}
                      disabled={locked || running}
                      onChange={(e) => setUnsent(flip(unsent, c.id, !e.target.checked))}
                      aria-label={`${PR_COMMENTS_SEND_THIS} to ${c.author}`}
                    />
                    <span className="text-zinc-300">{c.author}</span>
                    <span className="min-w-0 break-all font-mono">{c.place}</span>
                    <span data-testid="pr-reply-commit" className="font-mono">
                      {commitWords(c)}
                    </span>
                  </p>
                  <textarea
                    data-testid="pr-reply-text"
                    aria-label={`The reply to ${c.author}`}
                    className="block min-h-[2.5rem] w-full min-w-0 resize-y rounded-md border border-white/[0.08] bg-transparent px-2 py-1 text-[13px] text-zinc-200 focus:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:opacity-50"
                    value={cardText(c.id, c.replyDraft)}
                    disabled={locked || running || !on}
                    maxLength={replyRoom(c.reason, withReason)}
                    onChange={(e) => setTexts({ ...texts, [c.id]: e.target.value })}
                  />
                  {c.reason ? (
                    <label className="flex min-w-0 items-start gap-2 text-[12px] text-zinc-500">
                      <input
                        type="checkbox"
                        data-testid="pr-reply-reason-tick"
                        className="mt-0.5 h-3.5 w-3.5 shrink-0 accent-accent"
                        checked={withReason}
                        disabled={locked || running || !on}
                        onChange={(e) => setNoReason(flip(noReason, c.id, !e.target.checked))}
                        aria-label={PR_COMMENTS_ADD_REASON}
                      />
                      <span className="min-w-0">
                        {PR_COMMENTS_MODEL_REASON}{" "}
                        <span
                          data-testid="pr-reply-reason"
                          className="whitespace-pre-wrap break-words italic text-zinc-400"
                        >
                          {c.reason}
                        </span>
                      </span>
                    </label>
                  ) : null}
                  {c.replyError ? (
                    <p data-testid="pr-reply-error" className="text-[12px] text-tone-warn">
                      {notPostedWords(c.replyError)}
                    </p>
                  ) : null}
                </li>
              );
            })}
          </ul>
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <Button
              variant={open.length > 0 ? "secondary" : "primary"}
              size="sm"
              data-testid="pr-replies-send"
              disabled={locked || running || sending.length === 0 || emptyReply || longReply}
              onClick={() =>
                void act(
                  "send",
                  async (stillCurrent) => {
                    const sentIds = new Set(sending.map((c) => c.id));
                    const got = await sendPrReplies(
                      threadId,
                      sending.map((c) => ({ id: c.id, body: finalText(c) })),
                    );
                    if (!stillCurrent()) return;
                    if (got.failed.length > 0) {
                      const postedSet = new Set(got.posted);
                      const failedIds = new Set(got.failed.map((f) => f.id));
                      setTexts((prev) => {
                        const next: Record<string, string> = {};
                        for (const [k, v] of Object.entries(prev)) {
                          if (failedIds.has(k) || !postedSet.has(k)) next[k] = v;
                        }
                        return next;
                      });
                      const n = got.failed.length;
                      throw new Error(
                        `The branch was pushed, but ${n} ${n === 1 ? "reply was" : "replies were"} not posted. ` +
                          `Each says why; press ${PR_COMMENTS_PUSH_AND_REPLY} again to send ${n === 1 ? "it" : "them"}.`,
                      );
                    }
                    setTexts((prev) => {
                      const next: Record<string, string> = {};
                      for (const [k, v] of Object.entries(prev)) {
                        if (!sentIds.has(k)) next[k] = v;
                      }
                      return next;
                    });
                  },
                  "Nothing was pushed or posted.",
                )
              }
            >
              {pushButtonWords(sending.length)}
            </Button>
            <span className="text-[12px] text-zinc-500">{PR_COMMENTS_SEND_NOTE}</span>
          </div>
          {longReply ? (
            <p data-testid="pr-reply-too-long" className="text-[12px] text-tone-warn">
              {PR_COMMENTS_LONG_REPLY}
            </p>
          ) : null}
        </div>
      ) : null}
      {sent.length > 0 ? (
        <p data-testid="pr-replies-sent" className="text-[12px] text-zinc-500">
          {PR_COMMENTS_REPLIED} ({sent.length})
        </p>
      ) : null}
      {view?.quiet ? (
        <p data-testid="pr-comments-quiet-note" className="text-[12px] text-zinc-500">
          {PR_COMMENTS_QUIET_NOTE}
        </p>
      ) : null}
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        {open.length > 0 ? (
          <Button
            variant="primary"
            size="sm"
            data-testid="pr-comments-answer"
            disabled={locked || chosen.length === 0}
            onClick={() =>
              void act(
                "answer",
                async (stillCurrent) => {
                  const turn = await answerPrComments(threadId, chosen);
                  if (!stillCurrent()) return;
                  setTicks(null);
                  if (turn) onAnswered?.(turn);
                },
                "Iron Jarvis could not start the answer.",
              )
            }
          >
            {answerButtonWords(chosen.length)}
          </Button>
        ) : null}
        {view ? (
          <button
            type="button"
            data-testid="pr-comments-stop"
            className={QUIET}
            disabled={working !== ""}
            onClick={() =>
              void act(
                "quiet",
                async () => {
                  await setPrCommentsQuiet(threadId, !view.quiet);
                },
                "That did not change.",
              )
            }
          >
            {view.quiet ? PR_COMMENTS_TELL_AGAIN : PR_COMMENTS_STOP}
          </button>
        ) : null}
        {open.length > 0 ? <span className="text-[12px] text-zinc-500">{PR_COMMENTS_NOTHING_SENT}</span> : null}
      </div>
      {loadError ? (
        <p data-testid="pr-comments-load-error" role="alert" className="flex flex-wrap items-center gap-2 text-[12px] text-tone-warn">
          <span>{loadError}</span>
          <button
            type="button"
            data-testid="pr-comments-retry"
            onClick={() => void load()}
            className="rounded text-accent-soft underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
          >
            Try again
          </button>
        </p>
      ) : null}
      {error ? (
        <p data-testid="pr-comments-error" role="alert" className="text-[12px] text-tone-warn">
          {error}
        </p>
      ) : null}
    </div>
  );
}
