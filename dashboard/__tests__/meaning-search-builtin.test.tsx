/**
 * Next leaps 16-b (build-out plan R3.21, idea 16): the search model that comes
 * with Iron Jarvis, on screen.
 *
 * Pinned here:
 *  - lib/meaningSearch decodes the daemon's `builtin` mark (only `true` is one);
 *  - the card offers it by its name ("The search model that comes with Iron
 *    Jarvis is already on this PC.") with the daemon's measured cost;
 *  - the list names it without a place after its name, and beside it offers
 *    "Get a bigger model" (the model library, 43-a): a bigger one reads more
 *    languages. A list without it offers no such link;
 *  - the bell's ONE line when the negligible rule (D-16.1) turned search by
 *    meaning on: `memory.meaning_on`, a QUIET row in the daemon's own words,
 *    opening the setting (where Turn off is); never an outside link.
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";

const H = vi.hoisted(() => ({
  api: { getResponses: {} as Record<string, unknown>, posts: [] as { path: string; body: unknown }[] },
}));

vi.mock("@/lib/api", () => ({
  ApiError: class extends Error {},
  API_BASE: "",
  ijToken: () => "",
  flattenDetail: (d: unknown) => String(d),
  get: async (path: string) => {
    const key = path.startsWith("/memory/meaning") ? "/memory/meaning" : path;
    const r = H.api.getResponses[key];
    if (r === undefined) throw new Error(`unmocked GET ${path}`);
    return r;
  },
  post: async (path: string, body: unknown) => {
    H.api.posts.push({ path, body });
    return {};
  },
  put: async () => ({}),
  patch: async () => ({}),
  del: async () => ({}),
}));

import { MeaningSearchOffer, MeaningSearchRow } from "@/components/memory/MeaningSearch";
import { BELL_ACTIVITY_TYPES, toActivity } from "@/components/NotificationBell";
import { BIGGER_WHY, GET_BIGGER, LIBRARY_HREF, OFF_WORDS, decodeMeaning } from "@/lib/meaningSearch";
import type { IJEvent } from "@/lib/types";

const OWN = "builtin:all-MiniLM-L6-v2 @ this-pc";
const NAME = "The search model that comes with Iron Jarvis";
const COST = "Uses about 58 MB of memory while it works. It came with Iron Jarvis (23 MB on your disk), so nothing is downloaded.";

function own(over: Record<string, unknown> = {}) {
  return {
    choice: OWN, model: NAME, server: "the search model that comes with Iron Jarvis", where_words: "on this PC",
    this_pc: true, builtin: true, cost_words: COST, works: true, ...over,
  };
}

function wire(over: Record<string, unknown> = {}) {
  return {
    state: "off", value: null, on: false, words: OFF_WORDS, offer: true, best: own(), candidates: [own()],
    looking: false, none_found: "No search model was found on this PC or your network.",
    terminal_line: "ollama pull nomic-embed-text", ...over,
  };
}

beforeEach(() => {
  H.api.posts.length = 0;
  H.api.getResponses = { "/memory/meaning": wire() };
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("the search model that comes with Iron Jarvis", () => {
  it("is decoded as the app's own only when the daemon says so", () => {
    const v = decodeMeaning(wire())!;
    expect(v.best?.builtin).toBe(true);
    expect(v.best?.model).toBe(NAME);
    expect(decodeMeaning(wire({ best: own({ builtin: "yes" }) }))!.best?.builtin).toBe(false);
  });

  it("the card offers it by its name, with what it costs here", async () => {
    render(<MeaningSearchOffer />);
    const card = await screen.findByTestId("meaning-offer");
    expect(within(card).getByTestId("meaning-offer-model")).toHaveTextContent(`${NAME} is already on this PC.`);
    expect(within(card).getByTestId("meaning-offer-cost")).toHaveTextContent(COST);
    expect(card.textContent?.toLowerCase()).not.toContain("built-in");
  });

  it("the list names it without a place, and offers a bigger model from the library", async () => {
    render(<MeaningSearchRow />);
    fireEvent.click(await screen.findByTestId("meaning-choose"));
    const row = await screen.findByTestId("meaning-model");
    expect(row.querySelector("p")?.textContent).toBe(NAME);
    const bigger = screen.getByTestId("meaning-bigger");
    expect(bigger).toHaveTextContent(BIGGER_WHY);
    const link = within(bigger).getByTestId("meaning-get-bigger");
    expect(link).toHaveTextContent(GET_BIGGER);
    expect(link.getAttribute("href")).toBe(LIBRARY_HREF);
  });

  it("a list without it offers no bigger model", async () => {
    H.api.getResponses["/memory/meaning"] = wire({
      best: own({ choice: "ollama:nomic @ http://127.0.0.1:11434", model: "nomic", builtin: false }),
      candidates: [own({ choice: "ollama:nomic @ http://127.0.0.1:11434", model: "nomic", builtin: false })],
    });
    render(<MeaningSearchRow />);
    fireEvent.click(await screen.findByTestId("meaning-choose"));
    expect((await screen.findByTestId("meaning-model")).textContent).toContain("nomic on this PC");
    expect(screen.queryByTestId("meaning-bigger")).toBeNull();
  });
});

describe("the bell's one line when the negligible rule turned it on", () => {
  function ev(payload: Record<string, unknown>): IJEvent {
    return { id: "e1", type: "memory.meaning_on", ts: "2026-12-01T10:00:00Z", payload } as unknown as IJEvent;
  }

  it("is a quiet row in the daemon's own words that opens the setting", () => {
    expect(BELL_ACTIVITY_TYPES).toContain("memory.meaning_on");
    const row = toActivity(ev({
      title: "Search by meaning is on. About 58 MB while it works.", body: "Turn off",
      href: "/settings?focus=meaning_search",
    }))!;
    expect(row.title).toBe("Search by meaning is on. About 58 MB while it works.");
    expect(row.body).toBe("Turn off");
    expect(row.href).toBe("/settings?focus=meaning_search");
    expect(row.quiet).toBe(true);
    expect(row.attention).toBeFalsy();
  });

  it("never links outside the app", () => {
    for (const href of ["//evil.example/x", "https://evil.example", "javascript:alert(1)", 7]) {
      expect(toActivity(ev({ title: "Search by meaning is on.", href }))!.href).toBe("/settings?focus=meaning_search");
    }
  });
});
