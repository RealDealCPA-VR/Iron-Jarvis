"use client";

/**
 * A model tried on a chat's last five questions (next leaps 43-d, R4.16).
 *
 * Each question, then the answer the chat got and the tried model's answer
 * side by side, each with its time and tokens ("not known" when they are
 * not, never a guess). At 390 px the two answers stack, the chat's first.
 * One line says the model was asked without tools; one says what the try
 * did ("Trying it changed nothing: …", in the past, so it stays true after
 * anything changes later; the daemon's end words only count). A question that
 * was with the model when Stop came says it was asked. While it asks: Stop.
 * Once it has answered: "Use this model",
 * which makes it that chat's model through the chat page's own model pick
 * (on the chat page an event the page marks as taken; "Picked for this chat"
 * while the page says that chat answers with the tried model, which also
 * leaves the try's line out; anywhere else, a link to the chat's address).
 *
 * Read once when shown, then again on each of its own events (one per
 * answer and one at the end), and once when the events socket comes back
 * after a drop while it still asks; nothing is polled. A try that is no longer
 * kept (the daemon restarted, or it fell out of the newest it keeps) says
 * so, and nothing more: no spinner, no Stop, never "Asking".
 */

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { FlaskConical, Loader2 } from "lucide-react";
import { ApiError } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { withFreshGet } from "@/lib/getCoalesce";
import { useEvents } from "@/lib/useEvents";
import {
  TRY_EVENT_TYPES,
  announceModelPick,
  pickModelHref,
  readTry,
  secondsWords,
  stopTry,
  tokensWords,
  tryProgressWords,
  type ModelTry,
  type TryAnswer,
} from "@/lib/modelTry";

/** What the card knows before the try is read (a chat card carries this). */
export interface TryCardStart {
  id: string;
  thread_id: string;
  name: string;
  server: string;
  choice: string;
  total: number;
}

/** A question the tried model has not answered: still waiting, asked and
 *  stopped before its answer (it WAS sent), or never asked. */
function noAnswerWords(asking: boolean, asked: boolean, state: ModelTry["state"]): string {
  if (asking) return "Waiting for its answer…";
  if (!asked) return "Not asked.";
  return state === "stopped" ? "Asked, then stopped before it answered." : "Asked; no answer came.";
}

function Facts({ a }: { a: TryAnswer }) {
  return (
    <p className="text-[11px] text-zinc-500">
      {secondsWords(a.seconds)} · {tokensWords(a.tokens)}
    </p>
  );
}

/** The chat open on the chat page and the model it answers with now
 *  ("provider::model", "" for the default). */
export interface ChatModelNow {
  thread: string | null;
  choice: string;
}

export function ModelTryCard({
  start,
  inChat = false,
  chatModel,
  testId = "model-try-card",
}: {
  start: TryCardStart;
  /** Shown on the chat page: "Use this model" asks the page to pick it (and
   *  says "Picked" only when the page took it); elsewhere it opens that chat
   *  with the model picked. */
  inChat?: boolean;
  /** Review (43-d, round 4): on the chat page, the open chat and its model
   *  as the page holds it. "Picked for this chat" then follows THAT (a card
   *  mounted again after the pick, after a reload, or after another model
   *  was picked), never only this card's own press. */
  chatModel?: ChatModelNow;
  testId?: string;
}) {
  const [t, setT] = useState<ModelTry | null>(null);
  const [err, setErr] = useState("");
  const [stopping, setStopping] = useState(false);
  const [picked, setPicked] = useState(false);
  // The chat page did not take the pick (nothing there listens): the press
  // becomes the link to that chat, and nothing says "Picked".
  const [notTaken, setNotTaken] = useState(false);
  // The daemon no longer keeps this try (404): its words, and nothing more.
  const [gone, setGone] = useState("");
  const epoch = useDaemonEpoch();
  const mountedRef = useRef(true);
  const readSeqRef = useRef(0);
  const tRef = useRef<ModelTry | null>(t);
  tRef.current = t;
  const errRef = useRef(err);
  errRef.current = err;
  const goneRef = useRef(gone);
  goneRef.current = gone;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      readSeqRef.current += 1;
    };
  }, []);

  const failed = useCallback((e: unknown) => {
    if (e instanceof ApiError && e.status === 404) {
      setGone(e.message || "That try is no longer kept. Try it again.");
      setErr("");
      return;
    }
    setErr(e instanceof Error ? e.message : String(e));
  }, []);

  const read = useCallback(async () => {
    const seq = ++readSeqRef.current;
    const path = `/chat/try-model/${encodeURIComponent(start.id)}`;
    try {
      const got = await withFreshGet(path, () => readTry(start.id));
      if (!mountedRef.current || seq !== readSeqRef.current) return;
      if (got) setT(got);
      setErr("");
    } catch (e) {
      if (!mountedRef.current || seq !== readSeqRef.current) return;
      failed(e);
    }
  }, [start.id, failed]);

  useEffect(() => {
    void read();
  }, [read]);

  // C7-D6: auto-recover when the daemon comes back or token updates.
  const seenEpochRef = useRef(epoch);
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (!goneRef.current && (errRef.current || !tRef.current || tRef.current.state === "asking")) {
      void read();
    }
  }, [epoch, read]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onTokenChanged = () => {
      if (!goneRef.current && (errRef.current || !tRef.current || tRef.current.state === "asking")) {
        void read();
      }
    };
    window.addEventListener("ij-token-changed", onTokenChanged);
    return () => window.removeEventListener("ij-token-changed", onTokenChanged);
  }, [read]);

  const { events, connected } = useEvents(20, { types: TRY_EVENT_TYPES });
  const latest = events.find((e) => (e.payload as { id?: unknown } | undefined)?.id === start.id);
  const latestKey = latest ? `${latest.id ?? ""}|${(latest.payload as { done?: unknown }).done ?? ""}|${latest.type}` : "";
  useEffect(() => {
    if (latestKey) void read();
  }, [latestKey, read]);

  async function stop() {
    setStopping(true);
    const seq = ++readSeqRef.current;
    try {
      const got = await stopTry(start.id);
      if (!mountedRef.current || seq !== readSeqRef.current) return;
      if (got) setT(got);
    } catch (e) {
      if (!mountedRef.current || seq !== readSeqRef.current) return;
      failed(e);
    } finally {
      if (mountedRef.current) setStopping(false);
    }
  }

  const name = t?.name || start.name;
  const choice = t?.choice || start.choice;
  const threadId = t?.thread_id || start.thread_id;
  const total = t?.total ?? start.total;
  // Never "asking" from a guess: only what the try said, or the first read
  // still on its way (no failure yet). Gone or unreadable: not asking.
  const asking = !gone && (t ? t.state === "asking" : !err);
  const shown = gone ? null : t;

  // The events socket came back after a drop (the daemon restarted, or the
  // line did) while the card still says it asks: no event for this try may
  // ever come again, so it is read once (a try the daemon no longer keeps
  // turns to its "no longer kept" words). Never on the first connection
  // (the mount's read covers that), and only on a change of the socket.
  const lastUp = useRef<boolean | null>(null);
  const everUp = useRef(false);
  useEffect(() => {
    const prev = lastUp.current;
    if (prev === connected) return;
    lastUp.current = connected;
    if (!connected) return;
    const back = everUp.current && prev === false;
    everUp.current = true;
    if (back && !gone && (asking || !!err)) void read();
  }, [connected, asking, err, gone, read]);
  const answered = (shown?.items ?? []).some((it) => it.new && !it.new.error);
  // "Picked for this chat": where the page says which model the open chat
  // answers with, that alone decides (this try's chat, on this model), so a
  // card mounted again says it too and a later pick of another model takes
  // it back. Without the page's word (a card on its own), only a press here
  // that the page took.
  const pickedNow =
    inChat && chatModel ? !!chatModel.thread && chatModel.thread === threadId && chatModel.choice === choice : picked;

  return (
    <div
      data-testid={testId}
      className="space-y-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3 text-xs text-zinc-300"
    >
      <div className="space-y-1">
        <p className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1">
          <FlaskConical size={13} className="shrink-0 text-zinc-500" aria-hidden />
          <span className="min-w-0 break-words font-medium text-zinc-200">
            {name}
            {start.server || t?.server ? ` on ${t?.server || start.server}` : ""}, on your last {total} question
            {total === 1 ? "" : "s"}
          </span>
        </p>
        <p data-testid={`${testId}-progress`} role="status" className="break-words text-zinc-400">
          {asking && <Loader2 size={11} className="mr-1 inline animate-spin align-[-1px]" aria-hidden />}
          {gone || (shown ? tryProgressWords(shown) : asking ? `Asking ${name}…` : "")}
        </p>
        {shown?.tools_off_words && (
          <p data-testid={`${testId}-tools-off`} className="break-words text-[11px] text-zinc-500">
            {shown.tools_off_words}
          </p>
        )}
      </div>

      {(shown?.items ?? []).length > 0 && (
        <ol className="space-y-3">
          {shown!.items.map((it, i) => (
            <li key={i} data-testid={`${testId}-item-${i}`} className="space-y-2 border-t hairline pt-3 first:border-t-0 first:pt-0">
              <p className="whitespace-pre-wrap break-words text-[13px] text-zinc-100">{it.question}</p>
              {it.attached && (
                <p data-testid={`${testId}-attached-${i}`} className="break-words text-[11px] text-zinc-500">
                  Files attached to this question were not sent to {name}: it got the words only.
                </p>
              )}
              {/* Side by side from md up; stacked (the chat's answer first) at 390 px. */}
              <div data-testid={`${testId}-pair-${i}`} className="grid grid-cols-1 gap-2 md:grid-cols-2">
                <div data-testid={`${testId}-old-${i}`} className="min-w-0 space-y-1 rounded-lg bg-white/[0.02] p-2">
                  <p className="text-[11px] font-medium text-zinc-500">
                    The answer you got{it.old.by ? ` (${it.old.by})` : ""}
                  </p>
                  <p className="max-h-64 overflow-y-auto whitespace-pre-wrap break-words">{it.old.text}</p>
                  <Facts a={it.old} />
                </div>
                <div data-testid={`${testId}-new-${i}`} className="min-w-0 space-y-1 rounded-lg bg-white/[0.02] p-2">
                  <p className="text-[11px] font-medium text-zinc-500">{name}</p>
                  {it.new === null ? (
                    <p className="text-zinc-500">{noAnswerWords(asking, it.asked, shown!.state)}</p>
                  ) : it.new.error ? (
                    <p role="alert" className="break-words text-tone-danger">
                      {it.new.error}
                    </p>
                  ) : (
                    <>
                      <p className="max-h-64 overflow-y-auto whitespace-pre-wrap break-words">{it.new.text}</p>
                      <Facts a={it.new} />
                    </>
                  )}
                </div>
              </div>
            </li>
          ))}
        </ol>
      )}

      {err && (
        <p role="alert" className="break-words text-tone-danger">
          {err}
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2">
        {err && !gone && (
          <button
            type="button"
            data-testid={`${testId}-retry`}
            onClick={() => void read()}
            className="inline-flex items-center gap-1 rounded-md border border-white/15 px-2 py-1 text-xs text-zinc-200 transition-colors hover:bg-white/[0.06]"
          >
            Try again
          </button>
        )}
        {asking && (
          <button
            type="button"
            data-testid={`${testId}-stop`}
            onClick={() => void stop()}
            disabled={stopping}
            className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 disabled:opacity-50"
          >
            {stopping && <Loader2 size={12} className="animate-spin" aria-hidden />}
            Stop
          </button>
        )}
        {!asking && answered && choice.includes("::") && (
          inChat && !notTaken ? (
            <button
              type="button"
              data-testid={`${testId}-use`}
              onClick={() => {
                // "Picked" only when the chat page took the pick.
                if (announceModelPick(threadId, choice)) setPicked(true);
                else setNotTaken(true);
              }}
              disabled={pickedNow}
              className="btn-accent btn-sm"
            >
              {pickedNow ? "Picked for this chat" : "Use this model"}
            </button>
          ) : (
            <Link data-testid={`${testId}-use`} href={pickModelHref(threadId, choice)} className="btn-accent btn-sm">
              Use this model
            </Link>
          )
        )}
      </div>
      {/* The daemon's line says what the TRY did ("Trying it changed
          nothing: …"), true on any card, mounted again or not. Once the chat
          answers with this model, "Picked for this chat" says what matters
          and the line is left out. */}
      {shown?.nothing_changed_words && !asking && !pickedNow && (
        <p data-testid={`${testId}-nothing-changed`} className="break-words text-[11px] text-zinc-500">
          {shown.nothing_changed_words}
        </p>
      )}
    </div>
  );
}
