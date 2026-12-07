"use client";

// Next leaps 35-a: the thin border on another program's window while Jarvis
// reads it. The daemon publishes `desktop.reading` with `state: "start"`
// (an id, the program's name and where its window is) before the desktop
// child reads, and `state: "end"` with the same id after, however the read
// ended. This bridge, mounted once in the root layout, hands both to the
// desktop app (preload `desktopOverlay`, main.js openDesktopOverlay), which
// draws the border and takes it away. In a plain browser it does nothing.
//
// A start is drawn only once, only while fresh (an old frame replayed after a
// reconnect is never drawn) and never when its end is already in hand; the
// desktop app also closes a border by itself after two minutes.
//
// Next leaps 35-b: the same for `desktop.acting` (Jarvis acting in a program's
// window): the desktop app's `desktopActing` draws the border with a pointer
// where Jarvis acts and the words of what it does, and shows the Stop button.

import { useEffect, useRef } from "react";

import { useEvents } from "@/lib/useEvents";
import type { IJEvent } from "@/lib/types";

interface OverlayBridge {
  desktopOverlay?: {
    show: (p: { id: string; rect: number[] | null; program: string }) => Promise<unknown>;
    hide: (id: string) => Promise<unknown>;
  };
  desktopActing?: {
    show: (p: ActingStep) => Promise<unknown>;
    hide: (id: string) => Promise<unknown>;
  };
}

/** One action to draw: where the window is, where Jarvis acts in it (screen
 *  pixels) and the words of what it does ("Pressing Export"). */
export interface ActingStep {
  id: string;
  rect: number[] | null;
  point: number[] | null;
  program: string;
  words: string;
}

export const DESKTOP_READING_EVENT_TYPES: readonly string[] = ["desktop.reading"];
export const DESKTOP_ACTING_EVENT_TYPES: readonly string[] = ["desktop.acting"];
const BRIDGE_EVENT_TYPES: readonly string[] = [...DESKTOP_READING_EVENT_TYPES, ...DESKTOP_ACTING_EVENT_TYPES];
/** A start older than this is history, never drawn. */
export const READING_FRESH_MS = 60_000;

/** What to do with the frames in hand (oldest first): the ids to draw and the
 *  ids to take away. Pure. */
export function readingSteps(
  events: IJEvent[],
  seen: Set<string>,
  now: number,
): { show: { id: string; rect: number[] | null; program: string }[]; hide: string[] } {
  const ended = new Set<string>();
  for (const ev of events) {
    const p = (ev.payload ?? {}) as { state?: string; id?: string };
    if (ev.type === "desktop.reading" && p.state === "end" && typeof p.id === "string") ended.add(p.id);
  }
  const show: { id: string; rect: number[] | null; program: string }[] = [];
  const hide: string[] = [];
  for (const ev of [...events].reverse()) {
    if (ev.type !== "desktop.reading" || !ev.id || seen.has(ev.id)) continue;
    seen.add(ev.id);
    const p = (ev.payload ?? {}) as { state?: string; id?: string; rect?: unknown; program?: unknown };
    const id = typeof p.id === "string" ? p.id : "";
    if (!id) continue;
    if (p.state === "end") {
      hide.push(id);
      continue;
    }
    if (p.state !== "start" || ended.has(id)) continue;
    const at = Date.parse(ev.ts);
    if (!Number.isFinite(at) || now - at > READING_FRESH_MS) continue;
    const rect = Array.isArray(p.rect) ? p.rect.slice(0, 4).map(Number) : null;
    show.push({ id, rect, program: typeof p.program === "string" ? p.program : "" });
  }
  return { show, hide };
}

/** The same for Jarvis acting in a program's window (`desktop.acting`): each
 *  fresh start drawn once, never one whose end is in hand, every end taken
 *  away. Pure. */
export function actingSteps(
  events: IJEvent[],
  seen: Set<string>,
  now: number,
): { show: ActingStep[]; hide: string[] } {
  const ended = new Set<string>();
  for (const ev of events) {
    const p = (ev.payload ?? {}) as { state?: string; id?: string };
    if (ev.type === "desktop.acting" && p.state === "end" && typeof p.id === "string") ended.add(p.id);
  }
  const show: ActingStep[] = [];
  const hide: string[] = [];
  for (const ev of [...events].reverse()) {
    if (ev.type !== "desktop.acting" || !ev.id || seen.has(ev.id)) continue;
    seen.add(ev.id);
    const p = (ev.payload ?? {}) as {
      state?: string;
      id?: string;
      rect?: unknown;
      point?: unknown;
      program?: unknown;
      words?: unknown;
    };
    const id = typeof p.id === "string" ? p.id : "";
    if (!id) continue;
    if (p.state === "end") {
      hide.push(id);
      continue;
    }
    if (p.state !== "start" || ended.has(id)) continue;
    const at = Date.parse(ev.ts);
    if (!Number.isFinite(at) || now - at > READING_FRESH_MS) continue;
    show.push({
      id,
      rect: Array.isArray(p.rect) ? p.rect.slice(0, 4).map(Number) : null,
      point: Array.isArray(p.point) ? p.point.slice(0, 2).map(Number) : null,
      program: typeof p.program === "string" ? p.program : "",
      words: typeof p.words === "string" ? p.words : "",
    });
  }
  return { show, hide };
}

export function DesktopReadingBridge() {
  const { events } = useEvents(20, { types: BRIDGE_EVENT_TYPES });
  const seenRef = useRef<Set<string>>(new Set());
  const actingSeenRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    const app = (window as unknown as { ironjarvis?: OverlayBridge }).ironjarvis;
    const bridge = app?.desktopOverlay;
    if (bridge) {
      const { show, hide } = readingSteps(events, seenRef.current, Date.now());
      for (const s of show) void bridge.show(s).catch(() => {});
      for (const id of hide) void bridge.hide(id).catch(() => {});
      if (seenRef.current.size > 400) seenRef.current = new Set([...seenRef.current].slice(-100));
    }
    const acting = app?.desktopActing;
    if (acting) {
      const { show, hide } = actingSteps(events, actingSeenRef.current, Date.now());
      for (const s of show) void acting.show(s).catch(() => {});
      for (const id of hide) void acting.hide(id).catch(() => {});
      if (actingSeenRef.current.size > 400) actingSeenRef.current = new Set([...actingSeenRef.current].slice(-100));
    }
  }, [events]);

  return null;
}
