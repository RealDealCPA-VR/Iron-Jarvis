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
 *  - a site's switch and Forget call their routes; Forget takes two presses
 *    and says, before and after, that it cannot be undone; the calm note is
 *    word for word;
 *  - 07-a review: a card whose first load failed still watches its live view
 *    once it loads (a callback ref), and while it is on screen with Jarvis
 *    allowed to use the browser it notices Edge start and the window close
 *    (an injected interval, never a sleep).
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
    failLoads: 0,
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
    if (path === "/browser/jarvis") {
      if (H.failLoads > 0) {
        H.failLoads -= 1;
        throw new H.FakeApiError("Iron Jarvis answered with a problem.", 500);
      }
      return { ...H.state };
    }
    if (path === "/browser/jarvis/view") {
      const on = H.state.running;
      return {
        running: on,
        window_open: H.state.window_open,
        site: on ? "https://portal.example" : "",
        taken_at: on ? 1 : null,
        picture: on ? "data:image/jpeg;base64,AAAA" : "",
      };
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

import {
  JARVIS_BROWSER_NOTE,
  JarvisBrowserCard,
  VIEW_EVERY_MS,
  forgetTip,
  forgotten,
} from "@/components/browser/JarvisBrowserCard";
import { __resetApiCache } from "@/lib/apiCache";
import { TRY_AGAIN_PRESS } from "@/lib/loadFailed";

/** An IntersectionObserver the test drives: `show(true)` puts on screen the
 *  elements it observes that are still in the page (a browser reports nothing
 *  for an element that was taken out). */
type Cb = (entries: Array<{ isIntersecting: boolean }>) => void;
let observers: FakeObserver[] = [];
class FakeObserver {
  cb: Cb;
  nodes: Element[] = [];
  constructor(cb: Cb) {
    this.cb = cb;
    observers.push(this);
  }
  observe(node: Element) {
    this.nodes.push(node);
  }
  disconnect() {
    this.nodes = [];
    observers = observers.filter((o) => o !== this);
  }
}
function show(on: boolean) {
  act(() => {
    for (const o of observers) {
      if (o.nodes.some((n) => n.isConnected)) o.cb([{ isIntersecting: on }]);
    }
  });
}
function viewGets(): number {
  return H.gets.filter((p) => p === "/browser/jarvis/view").length;
}

/** The live view's interval, captured (every other interval runs as usual). */
let viewTicks: Array<() => void> = [];
const realSetInterval = window.setInterval.bind(window);
const realClearInterval = window.clearInterval.bind(window);
const VIEW_TIMER = 424242;

beforeEach(() => {
  H.state = { available: true, access: "off", running: false, window_open: false, tab_count: 0, sites: [] };
  H.failLoads = 0;
  H.gets = [];
  H.posts = [];
  H.puts = [];
  H.patches = [];
  H.dels = [];
  observers = [];
  viewTicks = [];
  __resetApiCache();
  vi.stubGlobal("IntersectionObserver", FakeObserver);
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  vi.spyOn(window, "setInterval").mockImplementation(((fn: () => void, ms?: number) => {
    if (ms === VIEW_EVERY_MS) {
      viewTicks.push(fn);
      return VIEW_TIMER;
    }
    return realSetInterval(fn, ms);
  }) as typeof window.setInterval);
  vi.spyOn(window, "clearInterval").mockImplementation(((id?: number) => {
    if (id === VIEW_TIMER) {
      viewTicks = [];
      return;
    }
    realClearInterval(id);
  }) as typeof window.clearInterval);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});
async function tick() {
  await act(async () => {
    for (const fn of viewTicks) fn();
  });
}

describe("Jarvis browser card (07-a)", () => {
  it("someone who does nothing sees it off, and no live view is fetched", async () => {
    render(<JarvisBrowserCard />);
    await screen.findByText("Not running: it starts when a task needs it.");
    show(true);
    expect((screen.getByTestId("jarvis-browser-access") as HTMLSelectElement).value).toBe("off");
    expect(H.gets.filter((p) => p === "/browser/jarvis/view")).toEqual([]);
    expect(viewTicks).toEqual([]);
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
    const forget = screen.getByTestId("jarvis-browser-forget-portal.example");
    expect(forget.getAttribute("title")).toBe(forgetTip("portal.example"));
    expect(forgetTip("portal.example")).toContain("This can't be undone.");
    // One press arms it and says so; nothing is forgotten yet.
    fireEvent.click(forget);
    await screen.findByText("Forget? This can't be undone");
    expect(H.dels).toEqual([]);
    fireEvent.click(screen.getByTestId("jarvis-browser-forget-portal.example"));
    await waitFor(() => expect(H.dels).toEqual(["/browser/jarvis/sites/portal.example"]));
    await screen.findByText(forgotten("portal.example"));
    expect(forgotten("portal.example")).toBe(
      "portal.example is forgotten: its cookies and saved data in the Jarvis browser are cleared. This can't be undone; sign in to it again in the Jarvis browser if you need it.",
    );
  });

  it("07-b: a site's nobody-there yes can be stopped here, and the downloads folder is named", async () => {
    H.state.sites = [
      { host: "reports.example", access: "act", unattended: true, last_used_at: null },
      { host: "portal.example", access: "act", unattended: false, last_used_at: null },
    ];
    (H.state as Record<string, unknown>).downloads = "C:/Users/someone/Downloads/Jarvis browser";
    render(<JarvisBrowserCard />);
    expect((await screen.findByTestId("jarvis-browser-downloads")).textContent).toBe(
      "Its downloads are saved in C:/Users/someone/Downloads/Jarvis browser",
    );
    // Only a site that has the yes shows it; there is no press that gives it.
    expect(screen.queryByTestId("jarvis-browser-unattended-portal.example")).toBeNull();
    const stop = screen.getByTestId("jarvis-browser-unattended-reports.example");
    // The master plan's word for this yes (G8).
    expect(stop.textContent).toBe("May run with nobody there");
    fireEvent.click(stop);
    await screen.findByText("Stop that?");
    expect(H.patches).toEqual([]);
    fireEvent.click(screen.getByTestId("jarvis-browser-unattended-reports.example"));
    await waitFor(() =>
      expect(H.patches).toEqual([["/browser/jarvis/sites/reports.example", { access: "act", unattended: false }]]),
    );
    await screen.findByText("Recorded tasks no longer run on reports.example with nobody there.");
  });

  it("a card whose first load failed watches its live view once it loads", async () => {
    H.failLoads = 1;
    H.state.running = true;
    H.state.access = "interactive";
    render(<JarvisBrowserCard />);
    fireEvent.click(await screen.findByRole("button", { name: TRY_AGAIN_PRESS }));
    await screen.findByText("Running.");
    expect(viewGets()).toBe(0);
    show(true);
    const img = await screen.findByRole("img");
    expect(img.getAttribute("alt")).toBe("The Jarvis browser on https://portal.example");
    expect(viewGets()).toBe(1);
  });

  it("on screen with Jarvis allowed to use it, the card sees Edge start and the window close", async () => {
    H.state.access = "interactive";
    H.state.window_open = true;
    render(<JarvisBrowserCard />);
    await screen.findByText("Not running: it starts when a task needs it.");
    await screen.findByTestId("jarvis-browser-window-note");
    show(true);
    await waitFor(() => expect(viewGets()).toBe(1));
    expect(viewTicks.length).toBe(1);
    // The user closes the window in Edge, then a task starts Edge.
    H.state.window_open = false;
    H.state.running = true;
    await tick();
    const img = await screen.findByRole("img");
    expect(img.getAttribute("alt")).toBe("The Jarvis browser on https://portal.example");
    await waitFor(() => expect(screen.queryByTestId("jarvis-browser-window-note")).toBeNull());
    expect(screen.getByText("On https://portal.example")).toBeTruthy();
    // Edge closes after its idle minutes: the card says so without a reload by hand.
    H.state.running = false;
    await tick();
    await screen.findByText("Not running: it starts when a task needs it.");
    expect(screen.queryByRole("img")).toBeNull();
    // Off screen: the view is not fetched.
    show(false);
    await waitFor(() => expect(viewTicks).toEqual([]));
  });
});
