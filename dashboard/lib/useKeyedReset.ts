"use client";

import { useEffect, useRef } from "react";

/**
 * React 19 StrictMode-safe keyed transition hook.
 *
 * Skips the initial mount and invokes the latest `onReset(prev, next)` closure
 * whenever `key` changes (`!Object.is(prev, next)`). Useful for resetting view
 * state or triggering recovery on prop/epoch changes without re-firing when
 * `onReset`'s function identity changes.
 */
export function useKeyedReset<T>(
  key: T,
  onReset: (prev: T, next: T) => void,
): void {
  const prevRef = useRef<T>(key);
  const onResetRef = useRef(onReset);
  onResetRef.current = onReset;

  useEffect(() => {
    const prev = prevRef.current;
    if (Object.is(prev, key)) return;
    prevRef.current = key;
    onResetRef.current(prev, key);
  }, [key]);
}
