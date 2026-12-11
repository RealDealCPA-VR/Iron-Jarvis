/**
 * Next leaps 07-c (review): a schedule's, a rule's or a goal's row says when
 * its work uses the Jarvis browser with nobody there, and a rule or a goal
 * can turn it off there, with Undo.
 *
 *  - The line shows only for `browser: "jarvis"` (never for a schedule that
 *    runs a recorded task: it has its own row), and nothing otherwise.
 *  - Turn off calls the rule's or the goal's route with "", then the row says
 *    so with Undo, which calls it with "jarvis". A schedule has no press.
 *  - A refusal is shown in the daemon's own words.
 *  - The three pages draw it.
 *
 * Only the network (lib/api) is a double.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({
  posts: [] as { path: string; body: unknown }[],
  refuse: "" as string,
}));

vi.mock("@/lib/api", () => {
  class ApiError extends Error {}
  return {
    ApiError,
    post: vi.fn(async (path: string, body: unknown) => {
      H.posts.push({ path, body });
      if (H.refuse) throw new ApiError(H.refuse);
      return { ok: true };
    }),
  };
});

import {
  JarvisBrowserUse,
  TURN_OFF_JARVIS_BROWSER,
  TURNED_OFF_JARVIS_BROWSER,
  USES_JARVIS_BROWSER,
  usesJarvisBrowser,
} from "@/components/browser/JarvisBrowserUse";

const DASH = join(__dirname, "..");
const read = (p: string) => readFileSync(join(DASH, p), "utf-8").replace(/\r\n/g, "\n");

beforeEach(() => {
  H.posts.length = 0;
  H.refuse = "";
});
afterEach(() => cleanup());

describe("JarvisBrowserUse", () => {
  it("shows only for the Jarvis browser, and not for a recorded task", () => {
    expect(usesJarvisBrowser("jarvis")).toBe(true);
    expect(usesJarvisBrowser("jarvis", "Export my weekly report")).toBe(false);
    expect(usesJarvisBrowser("")).toBe(false);
    expect(usesJarvisBrowser(undefined)).toBe(false);
    const { container } = render(<JarvisBrowserUse kind="rule" id="r1" browser="" />);
    expect(container.textContent).toBe("");
  });

  it("a schedule's row says it, with no press", () => {
    render(<JarvisBrowserUse kind="schedule" id="morning-mail" browser="jarvis" />);
    expect(screen.getByTestId("jarvis-browser-use-schedule-morning-mail").textContent).toContain(
      USES_JARVIS_BROWSER,
    );
    expect(screen.queryByText(TURN_OFF_JARVIS_BROWSER)).toBeNull();
  });

  it.each([
    ["rule", "/reflex/rules/r1/browser"],
    ["goal", "/goals/r1/browser"],
  ] as const)("a %s turns it off, then Undo turns it back on", async (kind, path) => {
    const changed = vi.fn();
    render(<JarvisBrowserUse kind={kind} id="r1" browser="jarvis" onChanged={changed} />);
    fireEvent.click(screen.getByText(TURN_OFF_JARVIS_BROWSER));
    await waitFor(() => expect(screen.getByTestId(`jarvis-browser-off-${kind}-r1`)).toBeTruthy());
    expect(screen.getByTestId(`jarvis-browser-off-${kind}-r1`).textContent).toContain(TURNED_OFF_JARVIS_BROWSER);
    expect(H.posts).toEqual([{ path, body: { browser: "" } }]);
    fireEvent.click(screen.getByText("Undo"));
    await waitFor(() => expect(H.posts.length).toBe(2));
    expect(H.posts[1]).toEqual({ path, body: { browser: "jarvis" } });
    await waitFor(() => expect(screen.queryByTestId(`jarvis-browser-off-${kind}-r1`)).toBeNull());
    expect(changed).toHaveBeenCalledTimes(2);
  });

  it("shows a refusal in the daemon's own words", async () => {
    render(<JarvisBrowserUse kind="goal" id="g1" browser="jarvis" />);
    fireEvent.click(screen.getByText(TURN_OFF_JARVIS_BROWSER));
    await waitFor(() => expect(screen.getByTestId("jarvis-browser-off-goal-g1")).toBeTruthy());
    H.refuse = "The Jarvis browser is off, so this cannot use it.";
    fireEvent.click(screen.getByText("Undo"));
    await waitFor(() => expect(screen.getByText(H.refuse)).toBeTruthy());
  });

  it("is drawn on the schedule, rule and goal rows", () => {
    expect(read("app/schedules/page.tsx")).toContain(
      '<JarvisBrowserUse kind="schedule" id={s.name} browser={s.browser} replay={s.replay} />',
    );
    expect(read("app/reflex/page.tsx")).toContain(
      '<JarvisBrowserUse kind="rule" id={r.id} browser={r.browser} onChanged={reload} />',
    );
    expect(read("app/autonomy/page.tsx")).toContain(
      '<JarvisBrowserUse kind="goal" id={g.id} browser={g.browser} onChanged={goals.reload} />',
    );
  });
});
