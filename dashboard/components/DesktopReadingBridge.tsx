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

import { useEffect, useRef } from "react";

import { useEvents } from "@/lib/useEvents";
import type { IJEvent } from "@/lib/types";

interface OverlayBridge {
  desktopOverlay?: {
    show: (p: { id: string; rect: number[] | null; program: string }) => Promise<unknown>;
    hide: (id: string) => Promise<unknown>;
  };
}

export const DESKTOP_READING_EVENT_TYPES: readonly string[] = ["desktop.reading"];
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

export function DesktopReadingBridge() {
  const { events } = useEvents(20, { types: DESKTOP_READING_EVENT_TYPES });
  const seenRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    const bridge = (window as unknown as { ironjarvis?: OverlayBridge }).ironjarvis?.desktopOverlay;
    if (!bridge) return;
    const { show, hide } = readingSteps(events, seenRef.current, Date.now());
    for (const s of show) void bridge.show(s).catch(() => {});
    for (const id of hide) void bridge.hide(id).catch(() => {});
    if (seenRef.current.size > 400) seenRef.current = new Set([...seenRef.current].slice(-100));
  }, [events]);

  return null;
}
