"use client";

/**
 * Thread micro-app lifecycle hook for the chat side canvas:
 * - Loads `GET /microapps/thread/{threadId}` once when a thread is opened or
 *   switched (abortable, React 19 mounted/seq guarded, zero polling) so the
 *   "Open interactive view" button persists across reloads and restarts.
 * - Watches live `microapp.opened` / `microapp.updated` events for the active
 *   thread and opens `ScreenCanvas` automatically.
 * - Extracts `microapp://<id>` from settled reply / tool-result metadata as a
 *   fallback when a WebSocket event arrives out of order or is missed.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { get } from "@/lib/api";

export type ThreadMicroAppRef = {
  path: string;
  tid: string | null;
  title?: string;
};

type ThreadMicroAppRow = {
  id?: unknown;
  thread_id?: unknown;
  title?: unknown;
  version?: unknown;
  updated_at?: unknown;
};

type FeedEvent = {
  id: string;
  type: string;
  payload?: Record<string, unknown> | null;
};

export type ReplyMicroAppSource = {
  content?: string;
  documents?: string[];
  toolsUsed?: unknown;
  steps?: unknown;
  raw?: unknown;
};

export interface UseThreadMicroAppsOptions {
  threadId: string | null;
  activeThreadId?: string | null;
  events: readonly FeedEvent[];
  activeTurn: boolean;
  compact: boolean;
  onOpen: (path: string) => void;
}

const MICROAPP_URI_RE = /\bmicroapp:\/\/(ma_[0-9a-f]{12}|[A-Za-z0-9_-]{4,64})\b/gi;
const MICROAPP_ID_RE = /\b(ma_[0-9a-f]{12})\b/g;

function normalizeMicroappPath(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (trimmed.startsWith("microapp://")) {
    const id = trimmed.slice("microapp://".length).trim();
    if (!id || id.includes("/") || id.includes("\\") || id.includes("..")) return null;
    return `microapp://${id}`;
  }
  if (/^ma_[0-9a-f]{12}$/.test(trimmed)) return `microapp://${trimmed}`;
  return null;
}

/**
 * Extract the most recent `microapp://<id>` from a reply, tool result,
 * document list, or event payload (bounded depth, never throws).
 */
export function extractMicroappPath(source: unknown, depth = 0): string | null {
  if (source == null || depth > 4) return null;
  if (typeof source === "string") {
    const direct = normalizeMicroappPath(source);
    if (direct) return direct;
    let found: string | null = null;
    for (const m of source.matchAll(MICROAPP_URI_RE)) {
      const p = normalizeMicroappPath(`microapp://${m[1]}`);
      if (p) found = p;
    }
    if (found) return found;
    for (const m of source.matchAll(MICROAPP_ID_RE)) {
      const p = normalizeMicroappPath(m[1]);
      if (p) found = p;
    }
    return found;
  }
  if (Array.isArray(source)) {
    for (let i = source.length - 1; i >= 0; i -= 1) {
      const hit = extractMicroappPath(source[i], depth + 1);
      if (hit) return hit;
    }
    return null;
  }
  if (typeof source === "object") {
    const obj = source as Record<string, unknown>;
    const direct =
      normalizeMicroappPath(obj.canvas_path) ??
      normalizeMicroappPath(obj.canvasPath) ??
      normalizeMicroappPath(obj.microapp_id) ??
      normalizeMicroappPath(obj.microappId);
    if (direct) return direct;
    for (const key of ["documents", "steps", "toolsUsed", "tools_used", "raw", "data", "output", "content"]) {
      if (key in obj) {
        const hit = extractMicroappPath(obj[key], depth + 1);
        if (hit) return hit;
      }
    }
  }
  return null;
}

/** True when a settled reply invoked `microapp_render` or `microapp_update`. */
export function replyUsedMicroappTool(source: ReplyMicroAppSource | null | undefined): boolean {
  if (!source) return false;
  const check = (list: unknown): boolean => {
    if (!Array.isArray(list)) return false;
    return list.some((item) => {
      if (typeof item === "string") {
        return item === "microapp_render" || item === "microapp_update";
      }
      if (item && typeof item === "object") {
        const rec = item as Record<string, unknown>;
        const name = String(rec.tool ?? rec.name ?? "");
        return name === "microapp_render" || name === "microapp_update";
      }
      return false;
    });
  };
  return check(source.toolsUsed) || check(source.steps);
}

function newestRowPath(rows: unknown): { path: string; title?: string } | null {
  if (!Array.isArray(rows) || rows.length === 0) return null;
  for (const row of rows as ThreadMicroAppRow[]) {
    if (!row || typeof row !== "object") continue;
    const path = normalizeMicroappPath(row.id);
    if (path) {
      const title = typeof row.title === "string" && row.title.trim() ? row.title.trim() : undefined;
      return { path, title };
    }
  }
  return null;
}

export function useThreadMicroApps({
  threadId,
  activeThreadId,
  events,
  activeTurn,
  compact,
  onOpen,
}: UseThreadMicroAppsOptions) {
  const [latest, setLatest] = useState<ThreadMicroAppRef | null>(null);
  const mountedRef = useRef(true);
  const seqRef = useRef(0);
  const seenEventRef = useRef<string | null>(null);
  const onOpenRef = useRef(onOpen);
  onOpenRef.current = onOpen;
  const activeTidRef = useRef<string | null>(activeThreadId ?? threadId);
  activeTidRef.current = activeThreadId ?? threadId;
  const activeTurnRef = useRef(activeTurn);
  activeTurnRef.current = activeTurn;
  const compactRef = useRef(compact);
  compactRef.current = compact;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      seqRef.current += 1;
    };
  }, []);

  const fetchThreadLatest = useCallback(
    async (tid: string, openOnFind: boolean, signal?: AbortSignal) => {
      const seq = ++seqRef.current;
      try {
        const res = await get<{ microapps?: ThreadMicroAppRow[] }>(
          `/microapps/thread/${encodeURIComponent(tid)}`,
          signal ? { signal } : undefined,
        );
        if (!mountedRef.current || seq !== seqRef.current) return;
        const found = newestRowPath(res?.microapps);
        if (found) {
          setLatest({ path: found.path, tid, title: found.title });
          if (openOnFind && !compactRef.current) onOpenRef.current(found.path);
        } else {
          setLatest((cur) => (cur && cur.tid === tid ? null : cur));
        }
      } catch {
        /* best-effort restore: never surface an error banner */
      }
    },
    [],
  );

  // Load persisted interactive views when a saved thread is opened or switched.
  useEffect(() => {
    if (compact) return;
    if (!threadId) {
      seqRef.current += 1;
      setLatest((cur) => (cur && cur.tid !== null ? null : cur));
      return;
    }
    const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    void fetchThreadLatest(threadId, false, controller?.signal);
    return () => {
      controller?.abort();
    };
  }, [threadId, compact, fetchThreadLatest]);

  // Open immediately when a live microapp.opened / microapp.updated event arrives.
  useEffect(() => {
    if (!events[0]) return;
    const boundary = seenEventRef.current;
    seenEventRef.current = events[0].id;
    for (const e of events) {
      if (e.id === boundary) break;
      if (e.type !== "microapp.opened" && e.type !== "microapp.updated") continue;
      const p = (e.payload ?? {}) as {
        microapp_id?: string;
        thread_id?: string;
        canvas_path?: string;
        title?: string;
      };
      const activeTid = activeTidRef.current;
      if (p.thread_id && (activeTid ? p.thread_id !== activeTid : !activeTurnRef.current)) continue;
      const path = extractMicroappPath(p);
      if (!path || compactRef.current) continue;
      const title = typeof p.title === "string" && p.title.trim() ? p.title.trim() : undefined;
      setLatest({ path, tid: p.thread_id || activeTid, title });
      onOpenRef.current(path);
      break;
    }
  }, [events]);

  // Fallback on settled reply / tool-result metadata if the WS frame was missed or delayed.
  const inspectReply = useCallback(
    (source: ReplyMicroAppSource | null | undefined, tidOverride?: string | null) => {
      if (!source || compactRef.current) return;
      const tid = tidOverride ?? activeTidRef.current;
      const found = extractMicroappPath(source);
      if (found) {
        setLatest((cur) => ({ path: found, tid: tid ?? cur?.tid ?? null, title: cur?.title }));
        onOpenRef.current(found);
        return;
      }
      if (replyUsedMicroappTool(source) && tid) {
        void fetchThreadLatest(tid, true);
      }
    },
    [fetchThreadLatest],
  );

  return { latest, inspectReply };
}
