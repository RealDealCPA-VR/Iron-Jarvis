"use client";

/**
 * A model tried on a chat's last five questions (next leaps 43-d, R4.16).
 *
 * Each question, then the answer the chat got and the tried model's answer
 * side by side, each with its time and tokens ("not known" when they are
 * not, never a guess). At 390 px the two answers stack, the chat's first.
 * One line says the model was asked without tools; one says nothing was
 * changed. While it asks: Stop. Once it has answered: "Use this model",
 * which makes it that chat's model through the chat page's own model pick
 * (in the chat itself an event; from another page, the chat's address).
 *
 * Read once when shown, then again on each of its own events (one per
 * answer and one at the end); nothing is polled.
 */

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { FlaskConical, Loader2 } from "lucide-react";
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

function Facts({ a }: { a: TryAnswer }) {
  return (
    <p className="text-[11px] text-zinc-500">
      {secondsWords(a.seconds)} · {tokensWords(a.tokens)}
    </p>
  );
}

export function ModelTryCard({
  start,
  inChat = false,
  testId = "model-try-card",
}: {
  start: TryCardStart;
  /** Shown in the chat whose questions were asked: "Use this model" picks
   *  it there; elsewhere it opens that chat with the model picked. */
  inChat?: boolean;
  testId?: string;
}) {
  const [t, setT] = useState<ModelTry | null>(null);
  const [err, setErr] = useState("");
  const [stopping, setStopping] = useState(false);
  const [picked, setPicked] = useState(false);

  const read = useCallback(async () => {
    try {
      const got = await readTry(start.id);
      if (got) setT(got);
      setErr("");
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }, [start.id]);

  useEffect(() => {
    void read();
  }, [read]);

  const { events } = useEvents(20, { types: TRY_EVENT_TYPES });
  const latest = events.find((e) => (e.payload as { id?: unknown } | undefined)?.id === start.id);
  const latestKey = latest ? `${latest.id ?? ""}|${(latest.payload as { done?: unknown }).done ?? ""}|${latest.type}` : "";
  useEffect(() => {
    if (latestKey) void read();
  }, [latestKey, read]);

  async function stop() {
    setStopping(true);
    try {
      const got = await stopTry(start.id);
      if (got) setT(got);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setStopping(false);
    }
  }

  const name = t?.name || start.name;
  const choice = t?.choice || start.choice;
  const threadId = t?.thread_id || start.thread_id;
  const total = t?.total ?? start.total;
  const state = t?.state ?? "asking";
  const answered = (t?.items ?? []).some((it) => it.new && !it.new.error);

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
          {state === "asking" && <Loader2 size={11} className="mr-1 inline animate-spin align-[-1px]" aria-hidden />}
          {t ? tryProgressWords(t) : `Asking ${name}…`}
        </p>
        {t?.tools_off_words && (
          <p data-testid={`${testId}-tools-off`} className="break-words text-[11px] text-zinc-500">
            {t.tools_off_words}
          </p>
        )}
      </div>

      {(t?.items ?? []).length > 0 && (
        <ol className="space-y-3">
          {t!.items.map((it, i) => (
            <li key={i} data-testid={`${testId}-item-${i}`} className="space-y-2 border-t hairline pt-3 first:border-t-0 first:pt-0">
              <p className="whitespace-pre-wrap break-words text-[13px] text-zinc-100">{it.question}</p>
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
                    <p className="text-zinc-500">{state === "asking" ? "Waiting for its answer…" : "Not asked."}</p>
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
        {state === "asking" && (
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
        {state !== "asking" && answered && choice.includes("::") && (
          inChat ? (
            <button
              type="button"
              data-testid={`${testId}-use`}
              onClick={() => {
                announceModelPick(threadId, choice);
                setPicked(true);
              }}
              disabled={picked}
              className="btn-accent btn-sm"
            >
              {picked ? "Picked for this chat" : "Use this model"}
            </button>
          ) : (
            <Link data-testid={`${testId}-use`} href={pickModelHref(threadId, choice)} className="btn-accent btn-sm">
              Use this model
            </Link>
          )
        )}
      </div>
      {t?.nothing_changed_words && state !== "asking" && (
        <p className="break-words text-[11px] text-zinc-500">{t.nothing_changed_words}</p>
      )}
    </div>
  );
}
