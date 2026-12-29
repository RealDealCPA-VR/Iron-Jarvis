"use client";

/**
 * Next leaps 23-c: THE COUNCIL FROM A BUILD › CODE SESSION (lib/council, the
 * daemon's routes/build_app_council).
 *
 *   CodeCouncilAsk   what the ⋯ menu's "Ask the council…" opens: the task
 *                    (empty = the session's last message), the seats (the
 *                    same Council… list as Chat › Code: your coding tools
 *                    above the models), then THE SAME start card
 *                    (CouncilStartCard) — Start starts only what it showed.
 *   CodeCouncilCard  drawn in the session's conversation where the council
 *                    was asked: each attempt's row while it works (Stop ends
 *                    them all), then THE SAME card as Chat › Code's
 *                    (components/council/CouncilCard), whose Keep and Discard
 *                    all go through this session's own routes. Read again
 *                    only while it works and the page is in front.
 *
 * One column at every width, so it reads the same at 390 px. Every button is
 * `type="button"`.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2 } from "lucide-react";
import { CouncilStartCard } from "@/components/council/CouncilStartCard";
import { AttemptsCardView, LiveAttemptRows } from "@/components/council/CouncilCard";
import { TryOnControl } from "@/components/harness/HarnessTryOn";
import type { TryOnPick } from "@/lib/buildAttempts";
import { get } from "@/lib/api";
import { decodeCodingTools } from "@/lib/buildApp";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import {
  councilReadingWords,
  discardCodeCouncil,
  keepCodeCouncil,
  undoKeepCodeCouncil,
  planCodeCouncil,
  readCodeCouncil,
  startCodeCouncil,
  stopCodeCouncil,
  type CodeCouncilView,
  type CouncilPlan,
  type CouncilTool,
} from "@/lib/council";
import { useModels } from "@/lib/useModels";
import { useVisibleInterval } from "@/lib/useVisibleInterval";

/** The ⋯ menu's row. */
export const ASK_THE_COUNCIL = "Ask the council…";
/** Its tooltip while the session's tool works. */
export const ASK_THE_COUNCIL_RUNNING = "Wait for the reply to finish, or press Stop first.";
const TASK_HINT = "What should the council do? Leave it empty to use your last message.";
/** How often a working council's card is read again (while on screen). */
export const COUNCIL_READ_MS = 2500;

export function CodeCouncilAsk({
  sessionId,
  onClose,
  onStarted,
}: {
  sessionId: string;
  onClose: () => void;
  /** Start went through: the conversation draws the council's card. */
  onStarted: (council: { thread: string; turn: string; task: string }) => void;
}) {
  const catalog = useModels();
  const [task, setTask] = useState("");
  const [picks, setPicks] = useState<TryOnPick[]>([]);
  const [tools, setTools] = useState<CouncilTool[]>([]);
  const toolsRead = useRef(false);
  const toolsLoading = useRef(false);
  const aliveAsk = useRef(true);
  const busyRef = useRef(false);
  const genRef = useRef(0);
  const prevSessionIdRef = useRef(sessionId);
  const [plan, setPlan] = useState<CouncilPlan | null>(null);
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState("");

  useEffect(() => {
    aliveAsk.current = true;
    return () => {
      aliveAsk.current = false;
      genRef.current += 1;
    };
  }, []);

  useEffect(() => {
    if (prevSessionIdRef.current === sessionId) return;
    prevSessionIdRef.current = sessionId;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(false);
    setPlan(null);
    setRefused("");
  }, [sessionId]);

  const loadTools = useCallback(() => {
    if (toolsRead.current || toolsLoading.current) return;
    toolsLoading.current = true;
    void Promise.resolve()
      .then(() => get<unknown>("/build/app/harnesses"))
      .then((raw) => {
        if (!aliveAsk.current) return;
        toolsRead.current = true;
        setTools(
          decodeCodingTools(raw)
            .filter((t) => t.installed && t.signedIn !== false)
            .map((t) => ({ id: t.id, label: t.label })),
        );
      })
      .catch(() => {
        /* leave toolsRead false so reopening Council… retries */
      })
      .finally(() => {
        toolsLoading.current = false;
      });
  }, []);

  async function showCard() {
    if (busyRef.current || busy || !picks.length) return;
    const mine = genRef.current;
    busyRef.current = true;
    setBusy(true);
    setRefused("");
    try {
      const got = await planCodeCouncil(sessionId, task.trim(), picks);
      if (!aliveAsk.current || genRef.current !== mine) return;
      if (got.plan) setPlan(got.plan);
      else setRefused(got.refused);
    } catch (e) {
      if (!aliveAsk.current || genRef.current !== mine) return;
      setRefused(e instanceof Error && e.message ? e.message : "The council could not be planned.");
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (aliveAsk.current) setBusy(false);
      }
    }
  }

  async function start(planId: string) {
    if (busyRef.current || busy || !plan) return;
    const mine = genRef.current;
    const startedTask = plan.task;
    busyRef.current = true;
    setBusy(true);
    setRefused("");
    try {
      const got = await startCodeCouncil(sessionId, planId);
      if (!aliveAsk.current || genRef.current !== mine) return;
      if (!got.refused) {
        onStarted({ thread: got.thread, turn: got.turn, task: startedTask });
        return;
      }
      setPlan(null);
      setRefused(got.refused);
    } catch (e) {
      if (!aliveAsk.current || genRef.current !== mine) return;
      setPlan(null);
      setRefused(e instanceof Error && e.message ? e.message : "The council could not be started.");
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (aliveAsk.current) setBusy(false);
      }
    }
  }

  return (
    <section
      data-testid="code-council-ask"
      aria-label="Ask the council"
      className="min-w-0 rounded-xl bg-white/[0.03] px-3 py-2 ring-1 ring-white/10"
    >
      {plan ? (
        <CouncilStartCard
          plan={plan}
          busy={busy}
          onStart={(id) => void start(id)}
          onCancel={() => setPlan(null)}
          onRepoMade={() => void showCard()}
        />
      ) : (
        <>
          <h3 className="text-[13px] font-medium text-zinc-100">The council</h3>
          <p className="mt-0.5 text-[12px] leading-5 text-zinc-400">
            Your coding tools and models each do the task in their own copy of this folder; then you keep one.
          </p>
          <textarea
            data-testid="code-council-task"
            aria-label="The council's task"
            value={task}
            onChange={(e) => setTask(e.target.value)}
            placeholder={TASK_HINT}
            rows={2}
            className="mt-2 w-full min-w-0 resize-y rounded-lg bg-black/20 px-2 py-1.5 text-[13px] text-zinc-200 placeholder:text-zinc-500 focus:outline-none focus:ring-1 focus:ring-accent/50"
          />
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <TryOnControl
              models={catalog.models}
              localOnly={false}
              picks={picks}
              onChange={setPicks}
              tools={tools}
              onOpen={loadTools}
              disabled={busy}
            />
            <button
              type="button"
              data-testid="code-council-show"
              disabled={busy || !picks.length}
              title={picks.length ? undefined : "Pick the coding tools and models first (Council…)."}
              onClick={() => void showCard()}
              className="inline-flex items-center gap-1.5 rounded-full bg-accent/15 px-3 py-1 text-[12px] font-medium text-accent transition-colors hover:bg-accent/25 disabled:opacity-50"
            >
              {busy ? <Loader2 size={12} className="animate-spin motion-reduce:animate-none" aria-hidden /> : null}
              Show the card
            </button>
            <button
              type="button"
              data-testid="code-council-close"
              onClick={onClose}
              className="rounded-full px-3 py-1 text-[12px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200"
            >
              Cancel
            </button>
          </div>
        </>
      )}
      {refused ? (
        <p data-testid="code-council-refused" role="alert" className="mt-1.5 break-words text-[12px] leading-5 text-tone-danger">
          {refused}
        </p>
      ) : null}
    </section>
  );
}

export function CodeCouncilCard({
  sessionId,
  thread,
  turn,
  task,
  sessionBusy = false,
  readEveryMs = COUNCIL_READ_MS,
}: {
  sessionId: string;
  thread: string;
  turn: string;
  task: string;
  /** The session's own tool works now: Keep waits (the daemon says so too). */
  sessionBusy?: boolean;
  readEveryMs?: number;
}) {
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  const [view, setView] = useState<CodeCouncilView | null>(null);
  const [unread, setUnread] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [stopError, setStopError] = useState("");
  const alive = useRef(true);
  const readSeqRef = useRef(0);
  const stopBusyRef = useRef(false);
  const genRef = useRef(0);
  const cardKey = `${sessionId}\0${thread}\0${turn}`;
  const prevKeyRef = useRef(cardKey);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      readSeqRef.current += 1;
      genRef.current += 1;
    };
  }, []);

  useEffect(() => {
    if (prevKeyRef.current === cardKey) return;
    prevKeyRef.current = cardKey;
    genRef.current += 1;
    readSeqRef.current += 1;
    stopBusyRef.current = false;
    setView(null);
    setUnread(false);
    setStopping(false);
    setStopError("");
  }, [cardKey]);

  const read = useCallback(async () => {
    const seq = ++readSeqRef.current;
    const myGen = genRef.current;
    const got = await readCodeCouncil(sessionId, thread, turn);
    if (!alive.current || seq !== readSeqRef.current || myGen !== genRef.current) return;
    if (got) {
      setView(got);
      setUnread(false);
    } else {
      setUnread(true);
    }
  }, [sessionId, thread, turn]);

  useEffect(() => {
    void read();
  }, [read]);

  // While it works: read again now and then, only while the page is in front.
  const working = view === null ? !unread : view.card === null && view.running;
  // (A council whose turn is gone with no card: a restart cut it off before
  // its line was written. Said, never read again forever.)
  const lost = view !== null && view.card === null && !view.running;
  useVisibleInterval(() => void read(), readEveryMs, working);

  // C8-D9: recover automatically on daemon reconnect if the first read failed
  // or the council is still in flight.
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (unread || view === null || (view.card === null && view.running)) {
      void read();
    }
  }, [epoch, unread, view, read]);

  async function stop() {
    if (stopBusyRef.current || stopping) return;
    const myGen = genRef.current;
    stopBusyRef.current = true;
    setStopping(true);
    setStopError("");
    try {
      const ok = await stopCodeCouncil(turn);
      if (!alive.current || myGen !== genRef.current) return;
      if (!ok) {
        setStopError("The council could not be stopped just now. Try again.");
      }
    } catch (e) {
      if (!alive.current || myGen !== genRef.current) return;
      setStopError(
        e instanceof Error && e.message
          ? e.message
          : "The council could not be stopped just now. Try again.",
      );
    } finally {
      if (myGen === genRef.current) {
        stopBusyRef.current = false;
        if (alive.current) setStopping(false);
      }
    }
    if (alive.current && myGen === genRef.current) void read();
  }

  return (
    <section data-testid="code-council" data-turn={turn} aria-label="The council" className="min-w-0">
      {view?.card ? (
        <AttemptsCardView
          raw={view.card}
          threadId={thread}
          turnId={turn}
          canKeep={!view.archived && !sessionBusy}
          onKept={() => void read()}
          keepPress={(attempt) => keepCodeCouncil(sessionId, thread, turn, attempt)}
          discardPress={() => discardCodeCouncil(sessionId, thread, turn)}
          undoPress={() => undoKeepCodeCouncil(sessionId, thread, turn)}
        />
      ) : (
        <div className="grid min-w-0 gap-2">
          <p data-testid="code-council-working" role="status" className="flex items-center gap-2 text-[12px] text-zinc-400">
            {unread || lost ? null : <Loader2 size={12} className="shrink-0 animate-spin motion-reduce:animate-none" aria-hidden />}
            <span className="min-w-0 break-words">
              {unread
                ? "The council's card could not be read just now."
                : lost
                  ? "The council stopped before its card was written. Nothing was kept."
                  : `The council is working on: ${task || "your task"}`}
            </span>
            {view?.running ? (
              <button
                type="button"
                data-testid="code-council-stop"
                disabled={stopping}
                onClick={() => void stop()}
                className="ml-auto shrink-0 rounded-full px-2.5 py-0.5 text-[12px] text-zinc-300 hover:bg-white/[0.06] disabled:opacity-50"
              >
                Stop
              </button>
            ) : unread ? (
              <button
                type="button"
                data-testid="code-council-retry"
                onClick={() => void read()}
                className="ml-auto shrink-0 rounded-full px-2.5 py-0.5 text-[12px] text-zinc-300 hover:bg-white/[0.06]"
              >
                Try again
              </button>
            ) : null}
          </p>
          {view ? <LiveAttemptRows attempts={view.attempts} /> : null}
          {view?.reviewing ? (
            <p data-testid="council-reviewing" role="status" className="text-[12px] text-zinc-400">
              {councilReadingWords(view.reviewing)}
            </p>
          ) : null}
          {stopError ? (
            <p data-testid="code-council-stop-error" role="alert" className="text-[12px] text-tone-danger">
              {stopError}
            </p>
          ) : null}
        </div>
      )}
    </section>
  );
}
