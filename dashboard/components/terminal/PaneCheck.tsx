"use client";

/**
 * "Check this folder" on a Build terminal (22-d, R5.13).
 *
 * The daemon (`terminals/folder_check.py`) offers it on the terminal's row of
 * `GET /terminals/activity` (`check.offer`) while the coding tool in the
 * terminal sits quiet after the folder changed: it NEVER runs by itself. The
 * press runs the same check as Build › Code (22-a) and the terminal's own side
 * line, under its header, shows the same line ("Checked by Iron Jarvis: 1
 * test ran, 0 passed."). A command the user has not said yes to is shown
 * first, with Run and Not now; Run sends back exactly the command shown.
 *
 * Every word on screen comes from the daemon's record (`line`), except the
 * press names, which are in VOCABULARY.md.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { CheckCircle2, Loader2, X } from "lucide-react";

import { ApiError, post } from "@/lib/api";

/** The one press name (VOCABULARY.md). */
export const CHECK_FOLDER_WORDS = "Check this folder";
export const RUN_WORDS = "Run";
export const NOT_NOW_WORDS = "Not now";
export const STOP_WORDS = "Stop";
/** Said when the daemon could not be reached for a press. */
export const PRESS_FAILED_WORDS = "Iron Jarvis could not be reached, so nothing was checked.";

export interface PaneCheck {
  state?: "checking" | "ask" | "done";
  offer?: boolean;
  line?: string;
  detail?: string;
  command?: string;
  tests?: string;
  at?: string;
}

/** The activity row's `check`, kept only when it is the shape the daemon
 *  writes (anything else draws nothing). */
export function paneCheckOf(row: unknown): PaneCheck | null {
  if (!row || typeof row !== "object") return null;
  const raw = (row as { check?: unknown }).check;
  if (!raw || typeof raw !== "object") return null;
  const c = raw as Record<string, unknown>;
  const state = c.state === "checking" || c.state === "ask" || c.state === "done" ? c.state : undefined;
  const out: PaneCheck = {};
  if (state) out.state = state;
  if (c.offer === true) out.offer = true;
  for (const k of ["line", "detail", "command", "tests", "at"] as const) {
    if (typeof c[k] === "string") out[k] = c[k] as string;
  }
  if (!out.state && !out.offer) return null;
  if (out.state && !out.line) return null;
  return out;
}

/** The terminal's check as this window knows it: the poll's, or the answer
 *  to the last press until the poll brings something new. */
export function usePaneCheck(paneId: string, polled: PaneCheck | null | undefined) {
  const [pressedState, setPressedState] = useState<{ paneId: string; value: PaneCheck | null } | null>(null);
  const [busy, setBusy] = useState(false);
  const [errorState, setErrorState] = useState<{ paneId: string; message: string } | null>(null);
  const busyRef = useRef(false);
  const genRef = useRef(0);
  const mountedRef = useRef(true);
  const prevPaneIdRef = useRef(paneId);
  const polledKey = JSON.stringify(polled ?? null);
  const prevPolledKeyRef = useRef(polledKey);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevPolledKeyRef.current === polledKey) return;
    prevPolledKeyRef.current = polledKey;
    setPressedState(null);
  }, [polledKey]);

  useEffect(() => {
    if (prevPaneIdRef.current === paneId) return;
    prevPaneIdRef.current = paneId;
    genRef.current += 1;
    busyRef.current = false;
    setPressedState(null);
    setBusy(false);
    setErrorState(null);
  }, [paneId]);
  const pressed = pressedState && pressedState.paneId === paneId ? pressedState.value : undefined;
  const error = errorState && errorState.paneId === paneId ? errorState.message : null;
  const view = pressed !== undefined ? pressed : (polled ?? null);
  const send = useCallback(
    async (path: string, body?: unknown) => {
      if (busyRef.current) return;
      busyRef.current = true;
      const mine = genRef.current;
      setBusy(true);
      setErrorState(null);
      try {
        const got = await post<{ check?: unknown }>(path, body);
        if (!mountedRef.current || genRef.current !== mine) return;
        setPressedState({ paneId, value: paneCheckOf(got) });
      } catch (e) {
        if (!mountedRef.current || genRef.current !== mine) return;
        setErrorState({
          paneId,
          message: e instanceof ApiError && e.status > 0 && e.message ? e.message : PRESS_FAILED_WORDS,
        });
      } finally {
        if (genRef.current === mine) {
          busyRef.current = false;
          if (mountedRef.current) setBusy(false);
        }
      }
    },
    [paneId],
  );
  return {
    view,
    busy,
    error,
    press: () => send(`/terminals/${encodeURIComponent(paneId)}/check`),
    run: (command: string) => send(`/terminals/${encodeURIComponent(paneId)}/check`, { command }),
    stop: () => send(`/terminals/${encodeURIComponent(paneId)}/check/stop`),
    dismiss: () => {
      if (busyRef.current) return Promise.resolve();
      setErrorState(null);
      return send(`/terminals/${encodeURIComponent(paneId)}/check/dismiss`);
    },
  };
}

/** The quiet press in the terminal's header (only while offered). */
export function CheckFolderButton({ paneId, busy, onPress }: { paneId: string; busy: boolean; onPress: () => void }) {
  return (
    <button
      type="button"
      data-testid={`pane-check-press-${paneId}`}
      disabled={busy}
      onMouseDown={(e) => e.stopPropagation()}
      onClick={(e) => {
        e.stopPropagation();
        onPress();
      }}
      title={CHECK_FOLDER_WORDS}
      // At 390 px the header's tools give way first; this press keeps its
      // check mark and gives way last (its words are cut, never wrapped).
      className="inline-flex min-w-[1.5rem] shrink-[0.25] items-center gap-1 whitespace-nowrap rounded-md px-1.5 py-0.5 text-[11px] text-accent-soft transition-colors hover:bg-accent/10 disabled:opacity-60"
    >
      <CheckCircle2 size={12} className="shrink-0" />
      <span className="min-w-0 truncate">{CHECK_FOLDER_WORDS}</span>
    </button>
  );
}

/** The terminal's own side line: the check running, its question, or its
 *  result (with ×). Above the terminal, never over it; wraps at 390 px. */
export function PaneCheckLine({
  paneId,
  view,
  busy,
  error,
  onRun,
  onStop,
  onDismiss,
}: {
  paneId: string;
  view: PaneCheck | null;
  busy: boolean;
  error: string | null;
  onRun: (command: string) => void;
  onStop: () => void;
  onDismiss: () => void;
}) {
  if (!error && (!view || !view.state || !view.line)) return null;
  const quiet = "rounded-md px-1.5 py-0.5 text-[11px] transition-colors disabled:opacity-60";
  return (
    <div
      role="status"
      data-testid={`pane-check-line-${paneId}`}
      className="flex shrink-0 flex-wrap items-start gap-2 border-b border-white/[0.06] bg-ink-900/40 px-3 py-1 text-[11px] text-zinc-300"
    >
      {view?.state === "checking" ? (
        <Loader2 size={12} className="mt-0.5 shrink-0 animate-spin text-zinc-500" />
      ) : (
        <CheckCircle2 size={12} className="mt-0.5 shrink-0 text-zinc-500" />
      )}
      <span className="min-w-0 flex-1 break-words">
        {view?.line ? <span className="block">{view.line}</span> : null}
        {view?.state === "ask" && view.detail ? (
          <span className="block text-zinc-500">{view.detail}</span>
        ) : null}
        {error ? (
          <span role="alert" className="block text-tone-warn">
            {error}
          </span>
        ) : null}
      </span>
      {view?.state === "ask" && view.command ? (
        <span className="flex shrink-0 items-center gap-1">
          <button
            type="button"
            data-testid={`pane-check-run-${paneId}`}
            disabled={busy}
            onClick={() => onRun(view.command as string)}
            className={`${quiet} bg-accent/15 font-medium text-accent hover:bg-accent/25`}
          >
            {RUN_WORDS}
          </button>
          <button
            type="button"
            data-testid={`pane-check-not-now-${paneId}`}
            disabled={busy}
            onClick={onDismiss}
            className={`${quiet} text-zinc-400 hover:bg-white/[0.06]`}
          >
            {NOT_NOW_WORDS}
          </button>
        </span>
      ) : null}
      {view?.state === "checking" ? (
        <button
          type="button"
          data-testid={`pane-check-stop-${paneId}`}
          disabled={busy}
          onClick={onStop}
          className={`${quiet} shrink-0 text-zinc-400 hover:bg-white/[0.06]`}
        >
          {STOP_WORDS}
        </button>
      ) : null}
      {view?.state === "done" || (error && view?.state !== "checking" && view?.state !== "ask") ? (
        <button
          type="button"
          aria-label="Dismiss"
          data-testid={`pane-check-close-${paneId}`}
          disabled={busy}
          onClick={onDismiss}
          className="grid h-5 w-5 shrink-0 place-items-center rounded-md text-zinc-500 hover:bg-white/[0.06]"
        >
          <X size={12} />
        </button>
      ) : null}
    </div>
  );
}
