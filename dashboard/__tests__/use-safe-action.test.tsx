/**
 * Unit tests for `useSafeAction`, `useMountedRef`, and `useKeyedReset`.
 *
 * Covers React 19 StrictMode double-mount, synchronous same-tick re-entrancy
 * locking, unmount cancellation, keyed reset (skip-on-mount), ABA (s1 -> s2 -> s1)
 * unlock isolation, pre-passive-effect key switches, and tagged busy mode.
 */

import { StrictMode, useLayoutEffect, useRef, useState } from "react";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useMountedRef, useSafeAction } from "@/lib/useSafeAction";
import { useKeyedReset } from "@/lib/useKeyedReset";

afterEach(() => {
  cleanup();
});

function deferred<T = void>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function PrePassiveTrigger({
  triggerKey,
  onTrigger,
  children,
}: {
  triggerKey: string | null;
  onTrigger: () => void;
  children: React.ReactNode;
}) {
  const firedForRef = useRef<string | null>(null);
  useLayoutEffect(() => {
    if (!triggerKey || firedForRef.current === triggerKey) return;
    firedForRef.current = triggerKey;
    onTrigger();
  });
  return <>{children}</>;
}

describe("useSafeAction", () => {
  it("locks same-tick double clicks synchronously and unlocks when settled (StrictMode)", async () => {
    const d = deferred<void>();
    const spy = vi.fn(() => d.promise);
    const doneSpy = vi.fn();

    function Harness() {
      const action = useSafeAction();
      return (
        <button
          type="button"
          data-testid="go"
          disabled={action.busy}
          onClick={() =>
            void action.run(async ({ isCurrent }) => {
              await spy();
              if (isCurrent()) doneSpy();
            })
          }
        >
          {action.busy ? "Working" : "Go"}
        </button>
      );
    }

    render(
      <StrictMode>
        <Harness />
      </StrictMode>,
    );

    const btn = screen.getByTestId("go");
    // Same-tick double click before React re-renders disabled=true
    fireEvent.click(btn);
    fireEvent.click(btn);
    expect(spy).toHaveBeenCalledTimes(1);
    expect(btn.textContent).toBe("Working");

    await act(async () => {
      d.resolve();
      await d.promise;
    });

    expect(doneSpy).toHaveBeenCalledTimes(1);
    expect(btn.textContent).toBe("Go");
  });

  it("drops stale completions on unmount without state updates or side effects", async () => {
    const d = deferred<void>();
    const afterSpy = vi.fn();
    const errSpy = vi.spyOn(console, "error").mockImplementation(() => {});

    function Harness() {
      const [label, setLabel] = useState("idle");
      const action = useSafeAction();
      return (
        <button
          type="button"
          data-testid="go"
          onClick={() =>
            void action.run(async ({ isCurrent }) => {
              await d.promise;
              if (!isCurrent()) return;
              setLabel("done");
              afterSpy();
            })
          }
        >
          {label}
        </button>
      );
    }

    const { unmount } = render(<Harness />);
    fireEvent.click(screen.getByTestId("go"));
    unmount();

    await act(async () => {
      d.resolve();
      await d.promise;
    });

    expect(afterSpy).not.toHaveBeenCalled();
    expect(errSpy).not.toHaveBeenCalled();
    errSpy.mockRestore();
  });

  it("prevents ABA unlock race when resetKey cycles s1 -> s2 -> s1", async () => {
    const d1 = deferred<void>();
    const d2 = deferred<void>();
    let call = 0;
    const settled: string[] = [];
    const onReset = vi.fn();

    function Harness({ id }: { id: string }) {
      const action = useSafeAction({ resetKey: id, onReset });
      return (
        <button
          type="button"
          data-testid="go"
          data-busy={action.busy ? "yes" : "no"}
          onClick={() =>
            void action.run(async ({ isCurrent }) => {
              const mine = ++call;
              const p = mine === 1 ? d1.promise : d2.promise;
              await p;
              if (isCurrent()) settled.push(`${id}#${mine}`);
            })
          }
        >
          {action.busy ? "Busy" : "Idle"}
        </button>
      );
    }

    const { rerender } = render(<Harness id="s1" />);
    // Initial mount must NOT invoke onReset
    expect(onReset).not.toHaveBeenCalled();

    // Start Call #1 on s1
    fireEvent.click(screen.getByTestId("go"));
    expect(screen.getByTestId("go").getAttribute("data-busy")).toBe("yes");

    // Cycle s1 -> s2 -> s1
    rerender(<Harness id="s2" />);
    expect(onReset).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("go").getAttribute("data-busy")).toBe("no");

    rerender(<Harness id="s1" />);
    expect(onReset).toHaveBeenCalledTimes(2);

    // Start Call #2 on s1
    fireEvent.click(screen.getByTestId("go"));
    expect(screen.getByTestId("go").getAttribute("data-busy")).toBe("yes");

    // Call #1 settles: must be ignored AND must NOT unlock Call #2!
    await act(async () => {
      d1.resolve();
      await d1.promise;
    });
    expect(settled).toEqual([]);
    expect(screen.getByTestId("go").getAttribute("data-busy")).toBe("yes");

    // A click while Call #2 is still running must remain blocked
    fireEvent.click(screen.getByTestId("go"));
    expect(call).toBe(2);

    // Call #2 settles: succeeds and unlocks
    await act(async () => {
      d2.resolve();
      await d2.promise;
    });
    expect(settled).toEqual(["s1#2"]);
    expect(screen.getByTestId("go").getAttribute("data-busy")).toBe("no");
  });

  it("supports tagged mode with mutually exclusive actions and exposes busy + tag", async () => {
    const d = deferred<void>();
    const ran: string[] = [];

    function Harness({ id }: { id: string }) {
      const action = useSafeAction<"accept" | "decline">({ resetKey: id });
      return (
        <div>
          <button
            type="button"
            data-testid="accept"
            disabled={action.busy}
            onClick={() =>
              void action.run("accept", async ({ isCurrent }) => {
                ran.push("accept");
                await d.promise;
                if (isCurrent()) ran.push("accept-done");
              })
            }
          >
            {action.tag === "accept" ? "Accepting…" : "Accept"}
          </button>
          <button
            type="button"
            data-testid="decline"
            disabled={action.busy}
            onClick={() =>
              void action.run("decline", async () => {
                ran.push("decline");
              })
            }
          >
            {action.tag === "decline" ? "Declining…" : "Decline"}
          </button>
        </div>
      );
    }

    render(<Harness id="p1" />);
    // Same-tick Accept + Decline -> only Accept runs
    fireEvent.click(screen.getByTestId("accept"));
    fireEvent.click(screen.getByTestId("decline"));

    expect(ran).toEqual(["accept"]);
    expect(screen.getByTestId("accept").textContent).toBe("Accepting…");
    expect(screen.getByTestId("decline").textContent).toBe("Decline");
    expect((screen.getByTestId("decline") as HTMLButtonElement).disabled).toBe(true);

    await act(async () => {
      d.resolve();
      await d.promise;
    });
    expect(ran).toEqual(["accept", "accept-done"]);
    expect(screen.getByTestId("accept").textContent).toBe("Accept");
  });

  it("releases lock cleanly when action throws", async () => {
    function Harness() {
      const action = useSafeAction();
      return (
        <button
          type="button"
          data-testid="go"
          onClick={() => {
            void action
              .run(async () => {
                throw new Error("boom");
              })
              .catch(() => {});
          }}
        >
          {action.busy ? "Busy" : "Idle"}
        </button>
      );
    }

    render(<Harness />);
    await act(async () => {
      fireEvent.click(screen.getByTestId("go"));
      await Promise.resolve();
    });
    expect(screen.getByTestId("go").textContent).toBe("Idle");
  });

  it("preserves genuine pre-passive-effect action firing on initial mount (useLayoutEffect)", async () => {
    const d = deferred<void>();
    const onReset = vi.fn();
    const trace: string[] = [];

    function Harness({ id }: { id: string }) {
      const [msg, setMsg] = useState("init");
      const action = useSafeAction({
        resetKey: id,
        onReset: () => {
          onReset(id);
          trace.push(`reset:${id}`);
          setMsg(`reset:${id}`);
        },
      });
      return (
        <div>
          <span data-testid="msg">{msg}</span>
          <span data-testid="busy">{action.busy ? "yes" : "no"}</span>
          <button
            type="button"
            data-testid="go"
            onClick={() =>
              void action.run(async ({ isCurrent }) => {
                trace.push(`start:${id}`);
                setMsg(`started:${id}`);
                await d.promise;
                if (!isCurrent()) return;
                trace.push(`done:${id}`);
                setMsg(`done:${id}`);
              })
            }
          >
            Run
          </button>
        </div>
      );
    }

    render(
      <PrePassiveTrigger
        triggerKey="mount-a"
        onTrigger={() => {
          const btn = document.querySelector<HTMLButtonElement>('[data-testid="go"]');
          if (btn) fireEvent.click(btn);
        }}
      >
        <Harness id="a" />
      </PrePassiveTrigger>,
    );

    // Passive mount effects have now flushed; initial pre-passive action survived intact
    expect(onReset).not.toHaveBeenCalled();
    expect(trace).toEqual(["start:a"]);
    expect(screen.getByTestId("busy").textContent).toBe("yes");
    expect(screen.getByTestId("msg").textContent).toBe("started:a");

    await act(async () => {
      d.resolve();
      await d.promise;
    });

    expect(trace).toEqual(["start:a", "done:a"]);
    expect(screen.getByTestId("msg").textContent).toBe("done:a");
    expect(screen.getByTestId("busy").textContent).toBe("no");
  });

  it("flushes onReset before fn on genuine pre-passive resetKey switch (useLayoutEffect) without passive clobber", async () => {
    const d1 = deferred<void>();
    const d2 = deferred<void>();
    const trace: string[] = [];

    function Harness({ id }: { id: string }) {
      const [msg, setMsg] = useState("none");
      const action = useSafeAction({
        resetKey: id,
        onReset: () => {
          trace.push(`reset:${id}`);
          setMsg("reset");
        },
      });
      return (
        <div>
          <span data-testid="msg">{msg}</span>
          <span data-testid="busy">{action.busy ? "yes" : "no"}</span>
          <button
            type="button"
            data-testid="go"
            onClick={() =>
              void action.run(async ({ isCurrent }) => {
                const target = id;
                trace.push(`start:${target}`);
                setMsg(`running:${target}`);
                await (target === "a" ? d1.promise : d2.promise);
                if (!isCurrent()) return;
                trace.push(`done:${target}`);
                setMsg(`done:${target}`);
              })
            }
          >
            Run
          </button>
        </div>
      );
    }

    const { rerender } = render(
      <PrePassiveTrigger triggerKey={null} onTrigger={() => {}}>
        <Harness id="a" />
      </PrePassiveTrigger>,
    );
    fireEvent.click(screen.getByTestId("go"));
    expect(screen.getByTestId("busy").textContent).toBe("yes");
    expect(screen.getByTestId("msg").textContent).toBe("running:a");

    // Rerender to "b" and fire inside useLayoutEffect BEFORE passive useEffect flushes
    rerender(
      <PrePassiveTrigger
        triggerKey="switch-b"
        onTrigger={() => {
          const btn = document.querySelector<HTMLButtonElement>('[data-testid="go"]');
          if (btn) fireEvent.click(btn);
        }}
      >
        <Harness id="b" />
      </PrePassiveTrigger>,
    );

    // Proof that lines 140-143 flushed onReset synchronously BEFORE fn ran,
    // and passive useEffect did NOT re-run onReset or cancel/clobber "b".
    expect(trace).toEqual(["start:a", "reset:b", "start:b"]);
    expect(screen.getByTestId("busy").textContent).toBe("yes");
    expect(screen.getByTestId("msg").textContent).toBe("running:b");

    // Stale "a" resolves: dropped and must NOT unlock "b"
    await act(async () => {
      d1.resolve();
      await d1.promise;
    });
    expect(trace).toEqual(["start:a", "reset:b", "start:b"]);
    expect(screen.getByTestId("busy").textContent).toBe("yes");

    // Current "b" resolves cleanly
    await act(async () => {
      d2.resolve();
      await d2.promise;
    });
    expect(trace).toEqual(["start:a", "reset:b", "start:b", "done:b"]);
    expect(screen.getByTestId("msg").textContent).toBe("done:b");
    expect(screen.getByTestId("busy").textContent).toBe("no");
  });

  it("isolates sibling useSafeAction hooks so passive onReset of one never wipes a pre-passive sibling", async () => {
    function Harness({ id }: { id: string }) {
      const [firstErr, setFirstErr] = useState<string | null>(null);
      const [secondErr, setSecondErr] = useState<string | null>(null);
      const first = useSafeAction({ resetKey: id, onReset: () => setFirstErr(null) });
      const second = useSafeAction({ resetKey: id, onReset: () => setSecondErr(null) });
      return (
        <div>
          <span data-testid="first-err">{firstErr ?? ""}</span>
          <span data-testid="second-err">{secondErr ?? ""}</span>
          <button
            type="button"
            data-testid="run-first"
            onClick={() => void first.run(async () => setFirstErr(`err1:${id}`))}
          >
            First
          </button>
          <button
            type="button"
            data-testid="run-second"
            onClick={() => void second.run(async () => setSecondErr(`err2:${id}`))}
          >
            Second
          </button>
        </div>
      );
    }

    const { rerender } = render(
      <PrePassiveTrigger triggerKey={null} onTrigger={() => {}}>
        <Harness id="a" />
      </PrePassiveTrigger>,
    );
    await act(async () => {
      fireEvent.click(screen.getByTestId("run-first"));
      await Promise.resolve();
    });
    expect(screen.getByTestId("first-err").textContent).toBe("err1:a");

    // Switch to "b" and immediately fire `second` in useLayoutEffect before `first`'s passive effect runs
    rerender(
      <PrePassiveTrigger
        triggerKey="switch-b"
        onTrigger={() => {
          const btn = document.querySelector<HTMLButtonElement>('[data-testid="run-second"]');
          if (btn) fireEvent.click(btn);
        }}
      >
        <Harness id="b" />
      </PrePassiveTrigger>,
    );

    // `first`'s stale error cleared by passive onReset, while `second`'s fresh error survived intact
    expect(screen.getByTestId("first-err").textContent).toBe("");
    expect(screen.getByTestId("second-err").textContent).toBe("err2:b");
  });
});

describe("useMountedRef & useKeyedReset", () => {
  it("useMountedRef stays true after StrictMode double-mount and flips false on unmount", () => {
    let refValue: React.RefObject<boolean> | null = null;
    function Harness() {
      refValue = useMountedRef();
      return <span>ok</span>;
    }

    const { unmount } = render(
      <StrictMode>
        <Harness />
      </StrictMode>,
    );
    expect(refValue!.current).toBe(true);
    unmount();
    expect(refValue!.current).toBe(false);
  });

  it("useKeyedReset skips initial mount (even under StrictMode) and fires latest callback on key transitions", () => {
    const calls: Array<[string, string, number]> = [];

    function Harness({ k, version }: { k: string; version: number }) {
      useKeyedReset(k, (prev, next) => {
        calls.push([prev, next, version]);
      });
      return <span>{k}</span>;
    }

    const { rerender } = render(
      <StrictMode>
        <Harness k="a" version={1} />
      </StrictMode>,
    );
    expect(calls).toEqual([]);

    // Same key with new version: must not trigger reset
    rerender(
      <StrictMode>
        <Harness k="a" version={2} />
      </StrictMode>,
    );
    expect(calls).toEqual([]);

    // Real key transition: invokes latest closure (version 3)
    rerender(
      <StrictMode>
        <Harness k="b" version={3} />
      </StrictMode>,
    );
    expect(calls).toEqual([["a", "b", 3]]);
  });
});
