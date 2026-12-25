"use client";

import { useSyncExternalStore } from "react";

/**
 * Is this document VISIBLE (tab in front, window not minimised)?
 *
 * v1.230.0 (audit FP2): lifted out of `components/project/ProjectSurfaces.tsx`
 * and `app/projects/[id]/page.tsx`, which each carried a private copy, so
 * that `usePolledApi` and `DaemonProvider` can pause on the same fact. Cost
 * should scale with attention, not wall-clock: a minimised dashboard polled
 * at full rate for 6.5 minutes in the audit.
 *
 * FE-P2-3: shares ONE `document` `visibilitychange` listener across every
 * caller via `useSyncExternalStore` and detaches it when subscriber count
 * drops back to 0. SSR-safe: assumes visible until mounted.
 */
const listeners = new Set<() => void>();

function onVisibilityChange(): void {
  for (const cb of [...listeners]) cb();
}

function subscribe(cb: () => void): () => void {
  if (typeof document === "undefined") return () => {};
  const first = listeners.size === 0;
  listeners.add(cb);
  if (first) document.addEventListener("visibilitychange", onVisibilityChange);
  return () => {
    if (!listeners.delete(cb)) return;
    if (listeners.size === 0) {
      document.removeEventListener("visibilitychange", onVisibilityChange);
    }
  };
}

function getSnapshot(): boolean {
  return typeof document === "undefined" ? true : !document.hidden;
}

function getServerSnapshot(): boolean {
  return true;
}

export function useDocumentVisible(): boolean {
  return useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
}
