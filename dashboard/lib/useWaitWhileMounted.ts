"use client";

/**
 * H-17: a wait that ends with the component. `wait(ms)` resolves `true` after
 * `ms`, or `false` at once when the component unmounts first (its timer is
 * cleared then). A caller that awaits it updates its state only on `true`, so
 * nothing runs after the component (or a test's page) is gone.
 *
 * Settings › Maintenance's restart waited 2.5 s on a bare timer and then set
 * its state: when the card was gone by then (a test ended, the page changed),
 * the update ran with no page under it (a Linux release went red on the
 * "window is not defined" it raised).
 */

import { useCallback, useEffect, useRef } from "react";

export function useWaitWhileMounted(): (ms: number) => Promise<boolean> {
  const alive = useRef(true);
  const pending = useRef(new Map<ReturnType<typeof setTimeout>, (still: boolean) => void>());
  useEffect(() => {
    alive.current = true;
    const waits = pending.current;
    return () => {
      alive.current = false;
      for (const [timer, done] of waits) {
        clearTimeout(timer);
        done(false);
      }
      waits.clear();
    };
  }, []);
  return useCallback(
    (ms: number) =>
      new Promise<boolean>((resolve) => {
        if (!alive.current) {
          resolve(false);
          return;
        }
        const timer = setTimeout(() => {
          pending.current.delete(timer);
          resolve(alive.current);
        }, ms);
        pending.current.set(timer, resolve);
      }),
    [],
  );
}
