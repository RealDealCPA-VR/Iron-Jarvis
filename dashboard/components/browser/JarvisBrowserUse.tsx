"use client";

/**
 * Next leaps 07-c (review): one calm line on a schedule's, a rule's or a
 * goal's row when its work uses the Jarvis browser with nobody there
 * (`browser: "jarvis"`), so it never looks the same as one that cannot.
 *
 * A rule or a goal has **Turn off** beside it (`POST /reflex/rules/{id}/browser`
 * or `POST /goals/{id}/browser` with `""`); after the press the row says so,
 * with **Undo** (the same route with `"jarvis"`, refused while the Jarvis
 * browser is off, in the daemon's words). A schedule is changed from its own
 * edit, as every other knob of it is. A schedule that runs a recorded task
 * shows its own row instead (`RecordedTaskRow`).
 */

import { useEffect, useRef, useState } from "react";
import { Globe, Loader2, Undo2 } from "lucide-react";

import { ApiError, post } from "@/lib/api";

export const USES_JARVIS_BROWSER = "Uses the Jarvis browser with nobody there";
export const TURN_OFF_JARVIS_BROWSER = "Turn off";
export const TURNED_OFF_JARVIS_BROWSER = "It no longer uses the Jarvis browser.";

export type JarvisBrowserUseKind = "schedule" | "rule" | "goal";

/** Whether a row's `browser` value names the Jarvis browser (and it does not
 *  run a recorded task, which has its own row). */
export function usesJarvisBrowser(browser: unknown, replay?: unknown): boolean {
  const recorded = typeof replay === "string" && replay.trim() !== "";
  return typeof browser === "string" && browser.trim().toLowerCase() === "jarvis" && !recorded;
}

/** The route a rule's or a goal's Turn off (and its Undo) calls. */
export function jarvisBrowserUsePath(kind: JarvisBrowserUseKind, id: string): string | null {
  if (kind === "rule") return `/reflex/rules/${encodeURIComponent(id)}/browser`;
  if (kind === "goal") return `/goals/${encodeURIComponent(id)}/browser`;
  return null;
}

export function JarvisBrowserUse({
  kind,
  id,
  browser,
  replay,
  onChanged,
}: {
  kind: JarvisBrowserUseKind;
  id: string;
  browser: unknown;
  replay?: unknown;
  onChanged?: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [turnedOff, setTurnedOff] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);
  const genRef = useRef(0);
  const mountedRef = useRef(true);
  const key = `${kind}:${id}`;
  const prevKeyRef = useRef(key);
  const path = id ? jarvisBrowserUsePath(kind, id) : null;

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
    setTurnedOff(false);
    setError(null);
  }, [key]);

  async function send(value: "" | "jarvis") {
    if (busyRef.current || busy || !path) return;
    busyRef.current = true;
    const mine = genRef.current;
    setBusy(true);
    setError(null);
    try {
      await post<unknown>(path, { browser: value });
      if (!mountedRef.current || genRef.current !== mine) return;
      setTurnedOff(value === "");
      onChanged?.();
    } catch (e) {
      if (!mountedRef.current || genRef.current !== mine) return;
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  if (turnedOff) {
    return (
      <span
        data-testid={`jarvis-browser-off-${kind}-${id}`}
        className="mt-1 inline-flex flex-wrap items-center gap-1.5 text-[12px] text-zinc-400"
      >
        {TURNED_OFF_JARVIS_BROWSER}
        <button
          type="button"
          onClick={() => void send("jarvis")}
          disabled={busy}
          className="btn-ghost inline-flex items-center gap-1 px-2 py-1 text-[12px] disabled:opacity-50"
        >
          {busy ? <Loader2 size={12} className="animate-spin" /> : <Undo2 size={12} />}
          Undo
        </button>
        {error ? <span role="alert" className="basis-full text-tone-danger">{error}</span> : null}
      </span>
    );
  }
  if (!usesJarvisBrowser(browser, replay)) return null;
  return (
    <span
      data-testid={`jarvis-browser-use-${kind}-${id}`}
      className="mt-1 inline-flex flex-wrap items-center gap-1.5 text-[12px] text-zinc-400"
    >
      <Globe size={12} className="shrink-0 text-zinc-500" />
      {USES_JARVIS_BROWSER}
      {path ? (
        <button
          type="button"
          onClick={() => void send("")}
          disabled={busy}
          className="btn-ghost inline-flex items-center gap-1 px-2 py-1 text-[12px] disabled:opacity-50"
        >
          {busy ? <Loader2 size={12} className="animate-spin" /> : null}
          {TURN_OFF_JARVIS_BROWSER}
        </button>
      ) : null}
      {error ? <span role="alert" className="basis-full text-tone-danger">{error}</span> : null}
    </span>
  );
}
