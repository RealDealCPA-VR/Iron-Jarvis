"use client";

/**
 * "Reports to <chat>" on a Schedules, Watchers, Goals or Workflows row (idea 39, 39-a):
 * the chat this was set up from, where each result is written, and **Stop
 * reporting** with Undo right after it. Nothing is drawn for a record that
 * reports nowhere (made on a page, or stopped), so a row stays as it was.
 * 39-c: a schedule that runs a task (``when`` given) also says when it
 * reports (every time, only when something changed, a short line when nothing
 * did), changed in place with Undo.
 */

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import {
  type ReportsTo as ReportsToRow,
  REPORT_WHEN_LABEL,
  REPORT_WHEN_WORDS,
  REPORTS_STOPPED,
  REPORTS_TO,
  STOP_REPORTING,
  setReportTarget,
  setReportWhen,
} from "@/lib/reports";

export function ReportsTo({
  kind,
  id,
  to,
  when,
  onChanged,
}: {
  kind: string;
  id: string;
  to: ReportsToRow | null | undefined;
  /** 39-c: when it reports (a schedule that runs a task); absent: not shown. */
  when?: string;
  onChanged?: () => void;
}) {
  const [stopped, setStopped] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // 39-c: the value just chosen here and the one before it (the Undo).
  const [chosen, setChosen] = useState<{ now: string; was: string } | null>(null);
  const busyRef = useRef(false);
  const genRef = useRef(0);
  const mountedRef = useRef(true);
  const key = `${kind}\0${id}`;
  const prevKeyRef = useRef(key);
  const activeKeyRef = useRef(key);
  activeKeyRef.current = key;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevKeyRef.current === key) return;
    prevKeyRef.current = key;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(false);
    setStopped("");
    setError("");
    setChosen(null);
  }, [key]);

  if (!to && !stopped) return null;

  async function changeWhen(value: string, undo = false) {
    if (busyRef.current || busy) return;
    const startedKey = activeKeyRef.current;
    const mine = genRef.current;
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      const out = await setReportWhen(kind, id, value);
      if (!mountedRef.current || genRef.current !== mine || activeKeyRef.current !== startedKey) return;
      setChosen(undo ? null : { now: out.when, was: out.previous || "always" });
      onChanged?.();
    } catch (e) {
      if (!mountedRef.current || genRef.current !== mine || activeKeyRef.current !== startedKey) return;
      setError(e instanceof Error ? e.message : "That could not be changed.");
    } finally {
      if (genRef.current === mine && activeKeyRef.current === startedKey) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }
  const whenNow = chosen?.now ?? (when && when in REPORT_WHEN_WORDS ? when : "always");

  async function change(threadId: string) {
    if (busyRef.current || busy) return;
    const startedKey = activeKeyRef.current;
    const mine = genRef.current;
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      const out = await setReportTarget(kind, id, threadId);
      if (!mountedRef.current || genRef.current !== mine || activeKeyRef.current !== startedKey) return;
      setStopped(threadId ? "" : out.previous);
      onChanged?.();
    } catch (e) {
      if (!mountedRef.current || genRef.current !== mine || activeKeyRef.current !== startedKey) return;
      setError(e instanceof Error ? e.message : "That could not be changed.");
    } finally {
      if (genRef.current === mine && activeKeyRef.current === startedKey) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  return (
    <span
      data-testid={`reports-to-${kind}`}
      className="mt-0.5 flex min-w-0 flex-wrap items-center gap-x-1.5 text-[11px] text-zinc-500"
    >
      {to && !stopped ? (
        <>
          <span>{REPORTS_TO}</span>
          <Link
            href={`/chat?thread=${encodeURIComponent(to.thread_id)}`}
            className="min-w-0 max-w-[200px] truncate text-accent-soft transition-colors hover:text-accent"
            title={to.title}
          >
            {to.title}
          </Link>
          <button
            type="button"
            data-testid="reports-to-stop"
            disabled={busy}
            onClick={(e) => {
              // A row that opens on a click (Workflows) stays as it is.
              e.stopPropagation();
              void change("");
            }}
            className="text-zinc-500 underline-offset-2 transition-colors hover:text-zinc-200 hover:underline disabled:opacity-50"
          >
            {STOP_REPORTING}
          </button>
          {when !== undefined ? (
            <>
              <select
                data-testid="reports-when"
                aria-label={REPORT_WHEN_LABEL}
                title={REPORT_WHEN_LABEL}
                value={whenNow}
                disabled={busy}
                onClick={(e) => e.stopPropagation()}
                onChange={(e) => void changeWhen(e.target.value)}
                className="max-w-full rounded border border-zinc-800 bg-transparent px-1 py-0 text-[11px] text-zinc-400 disabled:opacity-50"
              >
                {Object.entries(REPORT_WHEN_WORDS).map(([value, words]) => (
                  <option key={value} value={value}>
                    {words}
                  </option>
                ))}
              </select>
              {chosen ? (
                <button
                  type="button"
                  data-testid="reports-when-undo"
                  disabled={busy}
                  onClick={(e) => {
                    e.stopPropagation();
                    void changeWhen(chosen.was, true);
                  }}
                  className="text-accent-soft transition-colors hover:text-accent disabled:opacity-50"
                >
                  Undo
                </button>
              ) : null}
            </>
          ) : null}
        </>
      ) : (
        <>
          <span>{REPORTS_STOPPED}</span>
          <button
            type="button"
            data-testid="reports-to-undo"
            disabled={busy}
            onClick={(e) => {
              e.stopPropagation();
              void change(stopped);
            }}
            className="text-accent-soft transition-colors hover:text-accent disabled:opacity-50"
          >
            Undo
          </button>
        </>
      )}
      {error ? (
        <span role="alert" className="text-tone-danger">
          {error}
        </span>
      ) : null}
    </span>
  );
}

export default ReportsTo;
