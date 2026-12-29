"use client";

/**
 * The line above a REPORT in a chat (idea 39, 39-a): where it came from
 * (a quiet chip: "Schedule · Friday prices"), how it went (the ledger's word,
 * never the model's), how many it holds today when a record reports more than
 * once a day (the daemon folds those into one line a day), "Open" (the
 * record's page) and **Stop reporting**, with Undo right after it. A goal's
 * report also offers **Tell me less** (leap 08-c: it then tells you only when
 * it finishes or needs you), with Undo right after it.
 *
 * Calm: one small muted line that wraps at 390 px; the main action of the
 * chat (the composer) stays the main action.
 */

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import {
  type ReportFrom,
  REPORTS_STOPPED,
  STOP_REPORTING,
  STOPPABLE_KINDS,
  reportKindLabel,
  setReportTarget,
} from "@/lib/reports";
import { TELL_ME_LESS, TOLD_LESS, setGoalTell, undoGoalTell } from "@/lib/goalWake";

/** `chatId`: the chat this report is in. Stop reporting then stops the
 *  record only while it still reports HERE (review: it may report to another
 *  chat since), and says so in words otherwise. */
export function ReportLine({ from, count, chatId }: { from: ReportFrom; count?: number; chatId?: string }) {
  const entityKey = `${from.kind}:${from.id ?? ""}:${chatId ?? ""}`;
  const [forEntity, setForEntity] = useState(entityKey);
  const [stopped, setStopped] = useState<{ previous: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const kind = from.kind;
  const canStop = STOPPABLE_KINDS.has(kind) && !!from.id;
  // Leap 08-c: a goal's report can be made rarer without stopping it.
  const [less, setLess] = useState<{ actionId: string | null } | null>(null);
  const canTellLess = kind === "goal" && !!from.id;
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevEntityRef = useRef(entityKey);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevEntityRef.current === entityKey) return;
    prevEntityRef.current = entityKey;
    genRef.current += 1;
    busyRef.current = false;
    setForEntity(entityKey);
    setBusy(false);
    setStopped(null);
    setLess(null);
    setError("");
  }, [entityKey]);

  const sameEntity = forEntity === entityKey;
  const shownStopped = sameEntity ? stopped : null;
  const shownLess = sameEntity ? less : null;
  const shownBusy = sameEntity ? busy : false;
  const shownError = sameEntity ? error : "";

  async function tellLess() {
    if (!from.id || busyRef.current || shownBusy) return;
    busyRef.current = true;
    const gen = genRef.current;
    setForEntity(entityKey);
    setBusy(true);
    setError("");
    try {
      const out = await setGoalTell(from.id, "less");
      if (!mountedRef.current || genRef.current !== gen) return;
      setLess({ actionId: out.actionId });
    } catch (e) {
      if (!mountedRef.current || genRef.current !== gen) return;
      setError(e instanceof Error ? e.message : "That could not be changed.");
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  async function undoLess() {
    const actionId = shownLess?.actionId;
    if (!actionId || busyRef.current || shownBusy) return;
    busyRef.current = true;
    const gen = genRef.current;
    setForEntity(entityKey);
    setBusy(true);
    setError("");
    try {
      await undoGoalTell(actionId);
      if (!mountedRef.current || genRef.current !== gen) return;
      setLess(null);
    } catch (e) {
      if (!mountedRef.current || genRef.current !== gen) return;
      setError(e instanceof Error ? e.message : "That could not be changed.");
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  async function stop() {
    if (!from.id || busyRef.current || shownBusy) return;
    busyRef.current = true;
    const gen = genRef.current;
    setForEntity(entityKey);
    setBusy(true);
    setError("");
    try {
      const out = await setReportTarget(kind, from.id, "", chatId || undefined);
      if (!mountedRef.current || genRef.current !== gen) return;
      setStopped({ previous: out.previous });
    } catch (e) {
      if (!mountedRef.current || genRef.current !== gen) return;
      setError(e instanceof Error ? e.message : "That could not be changed.");
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  async function undo() {
    const previous = shownStopped?.previous;
    if (!from.id || !previous || busyRef.current || shownBusy) return;
    busyRef.current = true;
    const gen = genRef.current;
    setForEntity(entityKey);
    setBusy(true);
    setError("");
    try {
      await setReportTarget(kind, from.id, previous);
      if (!mountedRef.current || genRef.current !== gen) return;
      setStopped(null);
    } catch (e) {
      if (!mountedRef.current || genRef.current !== gen) return;
      setError(e instanceof Error ? e.message : "That could not be changed.");
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  return (
    <div
      data-testid="report-line"
      data-report-kind={kind}
      className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-[12px] text-zinc-500"
    >
      <span data-testid="report-chip" className="font-medium text-zinc-400">
        {reportKindLabel(kind)}
      </span>
      {from.name ? (
        <span className="min-w-0 max-w-full truncate text-zinc-400" title={from.name}>
          {from.name}
        </span>
      ) : null}
      {from.outcome ? <span data-testid="report-outcome">· {from.outcome}</span> : null}
      {count && count > 1 ? <span data-testid="report-count">· {count} today</span> : null}
      {from.href ? (
        <Link href={from.href} className="text-accent-soft transition-colors hover:text-accent">
          Open
        </Link>
      ) : null}
      {canStop && !shownStopped ? (
        <button
          type="button"
          data-testid="report-stop"
          disabled={shownBusy}
          onClick={stop}
          className="text-zinc-500 underline-offset-2 transition-colors hover:text-zinc-200 hover:underline disabled:opacity-50"
        >
          {STOP_REPORTING}
        </button>
      ) : null}
      {canTellLess && !shownStopped && !shownLess ? (
        <button
          type="button"
          data-testid="report-tell-less"
          disabled={shownBusy}
          onClick={tellLess}
          className="text-zinc-500 underline-offset-2 transition-colors hover:text-zinc-200 hover:underline disabled:opacity-50"
        >
          {TELL_ME_LESS}
        </button>
      ) : null}
      {shownLess ? (
        <span data-testid="report-told-less" className="inline-flex items-center gap-1.5">
          {TOLD_LESS}
          {shownLess.actionId ? (
            <button
              type="button"
              data-testid="report-tell-less-undo"
              disabled={shownBusy}
              onClick={undoLess}
              className="text-accent-soft transition-colors hover:text-accent disabled:opacity-50"
            >
              Undo
            </button>
          ) : null}
        </span>
      ) : null}
      {shownStopped ? (
        <span data-testid="report-stopped" className="inline-flex items-center gap-1.5">
          {REPORTS_STOPPED}
          {shownStopped.previous ? (
            <button
              type="button"
              data-testid="report-undo"
              disabled={shownBusy}
              onClick={undo}
              className="text-accent-soft transition-colors hover:text-accent disabled:opacity-50"
            >
              Undo
            </button>
          ) : null}
        </span>
      ) : null}
      {shownError ? (
        <span role="alert" className="text-tone-danger">
          {shownError}
        </span>
      ) : null}
    </div>
  );
}

export default ReportLine;
