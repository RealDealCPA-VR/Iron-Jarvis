/**
 * Next leaps 07-a: the Jarvis browser card (components/browser/JarvisBrowserCard).
 *
 *  - someone who does nothing sees the card with the browser off and NOTHING
 *    is fetched for the live view;
 *  - the live view is fetched only while the card is on screen (an injected
 *    IntersectionObserver, never a sleep), and only while Edge runs;
 *  - Open is the main action and opens the window; while it is open the card
 *    says Jarvis does nothing in it;
 *  - the choice saves through the one settings writer (its Undo);
 *  - a site's switch and Forget call their routes; the calm note is word for word.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
    }
  }
  return {
    FakeApiError,
    state: {
      available: true,
      access: "off",
      running: false,
      window_open: false,
      tab_count: 0,
      sites: [] as Array<Record<string, unknown>>,
    },
    gets: [] as string[],
    posts: [] as string[],
    puts: [] as unknown[],
    patches: [] as Array<[string, unknown]>,
    dels: [] as string[],
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "",
  get: async (path: string) => {
    H.gets.push(path);
    if (path === "/browser/jarvis") return { ...H.state };
    if (path === "/browser/jarvis/view") {
      return { running: true, window_open: false, site: "https://portal.example", taken_at: 1, picture: "data:image/jpeg;base64,AAAA" };
    }
    throw new H.FakeApiError(`unmocked GET ${path}`, 500);
  },
  post: async (path: string) => {
    H.posts.push(path);
    if (path === "/browser/jarvis/open") H.state.window_open = true;
    return { opened: true, already: false };
  },
  put: async (_path: string, body: unknown) => {
    H.puts.push(body);
    return { updated: ["jarvis_browser_access"], action_id: "act_1" };
  },
  patch: async (path: string, body: unknown) => {
    H.patches.push([path, body]);
    return {};
  },
  del: async (path: string) => {
    H.dels.push(path);
    return {};
  },
}));

import { JARVIS_BROWSER_NOTE, JarvisBrowserCard } from "@/components/browser/JarvisBrowserCard";

/** An IntersectionObserver the test drives: `show(true)` puts the card on screen. */
let observers: Array<(entries: Array<{ isIntersecting: boolean }>) => void> = [];
class FakeObserver {
  cb: (entries: Array<{ isIntersecting: boolean }>) => void;
  constructor(cb: (entries: Array<{ isIntersecting: boolean }>) => void) {
    this.cb = cb;
    observers.push(cb);
  }
  observe() {}
  disconnect() {
    observers = observers.filter((o) => o !== this.cb);
  }
}
function show(on: boolean) {
  act(() => {
    for (const cb of observers) cb([{ isIntersecting: on }]);
  });
}

beforeEach(() => {
  H.state = { available: true, access: "off", running: false, window_open: false, tab_count: 0, sites: [] };
  H.gets = [];
  H.posts = [];
  H.puts = [];
  H.patches = [];
  H.dels = [];
  observers = [];
  vi.stubGlobal("IntersectionObserver", FakeObserver);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Jarvis browser card (07-a)", () => {
  it("someone who does nothing sees it off, and no live view is fetched", async () => {
    render(<JarvisBrowserCard />);
    await screen.findByText("Not running: it starts when a task needs it.");
    show(true);
    expect((screen.getByTestId("jarvis-browser-access") as HTMLSelectElement).value).toBe("off");
    expect(H.gets.filter((p) => p === "/browser/jarvis/view")).toEqual([]);
    expect(screen.getByTestId("jarvis-browser-calm-note").textContent).toBe(JARVIS_BROWSER_NOTE);
    expect(JARVIS_BROWSER_NOTE).toBe(
      "The live view is fetched only while its card is on screen. Edge starts when a task needs it and closes after a few idle minutes.",
    );
  });

  it("fetches the live view only while the card is on screen", async () => {
    H.state.running = true;
    H.state.access = "interactive";
    render(<JarvisBrowserCard />);
    await screen.findByText("Running.");
    show(false);
    expect(H.gets.filter((p) => p === "/browser/jarvis/view")).toEqual([]);
    show(true);
    const img = await screen.findByRole("img");
    expect(img.getAttribute("alt")).toBe("The Jarvis browser on https://portal.example");
    expect(H.gets.filter((p) => p === "/browser/jarvis/view").length).toBe(1);
    expect(screen.getByText("On https://portal.example")).toBeTruthy();
  });

  it("Open opens the window, and the card says Jarvis does nothing in it", async () => {
    render(<JarvisBrowserCard />);
    const open = await screen.findByTestId("jarvis-browser-open");
    fireEvent.click(open);
    await waitFor(() => expect(H.posts).toEqual(["/browser/jarvis/open"]));
    await screen.findByTestId("jarvis-browser-window-note");
    expect(screen.getByTestId("jarvis-browser-window-note").textContent).toContain(
      "You have the Jarvis browser open.",
    );
    fireEvent.click(screen.getByTestId("jarvis-browser-close"));
    await waitFor(() => expect(H.posts).toEqual(["/browser/jarvis/open", "/browser/jarvis/close"]));
  });

  it("the choice saves through the one settings writer", async () => {
    render(<JarvisBrowserCard />);
    const pick = (await screen.findByTestId("jarvis-browser-access")) as HTMLSelectElement;
    fireEvent.change(pick, { target: { value: "interactive" } });
    await waitFor(() => expect(H.puts).toEqual([{ values: { jarvis_browser_access: "interactive" } }]));
  });

  it("a site's switch and Forget call their routes", async () => {
    H.state.sites = [{ host: "portal.example", access: "act", unattended: false, last_used_at: null }];
    render(<JarvisBrowserCard />);
    const box = (await screen.findByLabelText("Let the Jarvis browser open portal.example")) as HTMLInputElement;
    expect(box.checked).toBe(true);
    fireEvent.click(box);
    await waitFor(() => expect(H.patches).toEqual([["/browser/jarvis/sites/portal.example", { access: "off" }]]));
    await screen.findByText("portal.example is switched off.");
    fireEvent.click(screen.getByTestId("jarvis-browser-forget-portal.example"));
    await waitFor(() => expect(H.dels).toEqual(["/browser/jarvis/sites/portal.example"]));
  });
});
