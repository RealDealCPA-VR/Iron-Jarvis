"use client";

import { useCallback, useEffect, useRef, useState } from "react";

/**
 * React 19 StrictMode-safe mount guard ref for loaders, timers, and polling
 * loops that do not need a re-entrancy lock.
 */
export function useMountedRef(): React.RefObject<boolean> {
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  return mountedRef;
}

export interface SafeActionContext {
  /** Monotonic generation assigned to this invocation. */
  readonly gen: number;
  /** True only while still mounted, un-invalidated, and on the same `resetKey`. */
  readonly isCurrent: () => boolean;
}

export interface UseSafeActionOptions {
  /** Optional entity/session/row key. Transitions after mount invalidate any
   *  in-flight action, clear busy state, and invoke `onReset`. */
  resetKey?: unknown;
  /** Invoked on real post-mount `resetKey` transitions (never on initial mount). */
  onReset?: () => void;
}

export interface SafeBoolAction {
  readonly busy: boolean;
  readonly tag: null;
  readonly isBusy: () => boolean;
  readonly run: <R>(fn: (ctx: SafeActionContext) => Promise<R> | R) => Promise<R | undefined>;
  readonly invalidate: () => void;
  readonly mountedRef: React.RefObject<boolean>;
  readonly genRef: React.MutableRefObject<number>;
}

export interface SafeTaggedAction<K extends string> {
  readonly busy: boolean;
  readonly tag: K | null;
  readonly isBusy: () => boolean;
  readonly run: <R>(tag: K, fn: (ctx: SafeActionContext) => Promise<R> | R) => Promise<R | undefined>;
  readonly invalidate: () => void;
  readonly mountedRef: React.RefObject<boolean>;
  readonly genRef: React.MutableRefObject<number>;
}

interface ActiveLock<K extends string> {
  gen: number;
  key: unknown;
  tag: K | null;
}

/**
 * Consolidates the four React 19 async action safety guards (`mountedRef`,
 * `busyRef`, monotonic `genRef`, and post-mount `resetKey` invalidation) into
 * one StrictMode-safe, ABA-safe, pre-passive-effect-safe hook.
 *
 * - Boolean mode: `useSafeAction(opts?)` -> `action.run(async ({ isCurrent }) => ...)`
 * - Tagged mode: `useSafeAction<"accept" | "decline">(opts?)` -> `action.run("accept", async ({ isCurrent }) => ...)`
 */
export function useSafeAction(opts?: UseSafeActionOptions): SafeBoolAction;
export function useSafeAction<K extends string>(opts?: UseSafeActionOptions): SafeTaggedAction<K>;
export function useSafeAction<K extends string = never>(
  opts?: UseSafeActionOptions,
): SafeBoolAction | SafeTaggedAction<K> {
  const hasResetKey = opts !== undefined && "resetKey" in opts;
  const resetKey = opts?.resetKey;

  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const lockRef = useRef<ActiveLock<K> | null>(null);
  const hasResetKeyRef = useRef(hasResetKey);
  hasResetKeyRef.current = hasResetKey;
  const keyRef = useRef<unknown>(resetKey);
  keyRef.current = resetKey;
  const prevKeyRef = useRef<unknown>(resetKey);
  const onResetRef = useRef(opts?.onReset);
  onResetRef.current = opts?.onReset;

  const [active, setActive] = useState<ActiveLock<K> | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      lockRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (!hasResetKey) return;
    if (Object.is(prevKeyRef.current, resetKey)) return;
    prevKeyRef.current = resetKey;
    genRef.current += 1;
    lockRef.current = null;
    setActive(null);
    onResetRef.current?.();
  }, [hasResetKey, resetKey]);

  const isBusy = useCallback((): boolean => {
    const lock = lockRef.current;
    if (!lock) return false;
    return !hasResetKeyRef.current || Object.is(lock.key, keyRef.current);
  }, []);

  const invalidate = useCallback((): void => {
    genRef.current += 1;
    lockRef.current = null;
    if (mountedRef.current) setActive(null);
  }, []);

  const run = useCallback(
    async <R>(
      tagOrFn: K | ((ctx: SafeActionContext) => Promise<R> | R),
      maybeFn?: (ctx: SafeActionContext) => Promise<R> | R,
    ): Promise<R | undefined> => {
      if (isBusy()) return undefined;
      const tag = typeof tagOrFn === "function" ? null : tagOrFn;
      const fn = typeof tagOrFn === "function" ? tagOrFn : maybeFn!;
      const startedKey = keyRef.current;
      // If a user triggers an action on a newly rendered resetKey before the
      // passive reset effect has flushed, flush the key transition right now so
      // stale state from the previous key is cleared BEFORE fn runs and the
      // subsequent passive effect will not clobber or cancel this new action.
      if (hasResetKeyRef.current && !Object.is(prevKeyRef.current, startedKey)) {
        prevKeyRef.current = startedKey;
        onResetRef.current?.();
      }
      const gen = ++genRef.current;
      const entry: ActiveLock<K> = { gen, key: startedKey, tag };
      lockRef.current = entry;
      if (mountedRef.current) setActive(entry);

      const isCurrent = () =>
        mountedRef.current &&
        genRef.current === gen &&
        (!hasResetKeyRef.current || Object.is(keyRef.current, startedKey));

      try {
        return await fn({ gen, isCurrent });
      } finally {
        if (lockRef.current?.gen === gen) {
          lockRef.current = null;
          if (mountedRef.current) {
            setActive((cur) => (cur?.gen === gen ? null : cur));
          }
        }
      }
    },
    [isBusy],
  );

  // Derive busy/tag against current resetKey so switching keys clears busy on
  // the very first render frame, even before passive effects run.
  const currentActive =
    active !== null && (!hasResetKey || Object.is(active.key, resetKey)) ? active : null;

  return {
    busy: currentActive !== null,
    tag: currentActive ? currentActive.tag : null,
    isBusy,
    run: run as SafeBoolAction["run"] & SafeTaggedAction<K>["run"],
    invalidate,
    mountedRef,
    genRef,
  } as SafeBoolAction | SafeTaggedAction<K>;
}
