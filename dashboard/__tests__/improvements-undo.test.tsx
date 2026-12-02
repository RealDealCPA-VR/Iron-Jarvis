// @vitest-environment jsdom
/**
 * 18-b (build-out plan R3.24, idea 18 "Proof that a change helped"): worse
 * says so, and offers to undo.
 *
 *  - a result that may be making things worse shows the daemon's own words
 *    with ONE main button, "Undo this change", and a quiet "Keep it"; each
 *    posts to the result's OWN route, and what the route said is the page's
 *    note (then the list is read again);
 *  - a working habit's Undo takes two presses (as on its own screen), and a
 *    double click is one press;
 *  - a kind with no way back here says "This one can't be undone here." and
 *    keeps its own page's link, with no Undo;
 *  - a refusal is said in the route's own words;
 *  - an answer whose address is not this result's own is dropped (never
 *    pressed), and a result with no warning shows no answer at all.
 *
 * The real ImprovementsInbox; only the network and the event socket are
 * stubbed.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => ({
  inbox: { items: [], groups: [], total: 0, unreadable: [], results: [] } as unknown,
  posts: [] as string[],
  gets: 0,
  answer: { ok: true, words: "" } as unknown,
  refuse: null as null | { status: number; message: string },
}));

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError,
    get: vi.fn(async (path: string) => {
      if (path === "/improvements") H.gets += 1;
      return JSON.parse(JSON.stringify(path === "/improvements/night" ? { offer: null, night: null } : H.inbox));
    }),
    post: vi.fn(async (path: string) => {
      H.posts.push(path);
      if (H.refuse) throw new ApiError(H.refuse.message, H.refuse.status);
      return JSON.parse(JSON.stringify(H.answer));
    }),
    put: vi.fn(async () => ({})),
  };
});

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

import type React from "react";
import { ImprovementsInbox, PRESS_AGAIN, SECOND_PRESS_AFTER_MS } from "@/components/improvements/ImprovementsInbox";
import { RESULT_ANSWERED, decodeResults, isDecisionPath } from "@/lib/improvements";

const WORSE = "This change may be making things worse: 4 of 10 without help since, 7 of 10 before.";
const UNDONE =
  "Put back the instructions research had before you accepted this on 12 March. Activity › Your day lists it, with Undo.";

function press(id: string, verb: "undo" | "keep", extra: Record<string, unknown> = {}) {
  return {
    label: verb === "undo" ? "Undo this change" : "Keep it",
    method: "POST",
    path: `/changes/results/${id}/${verb}`,
    body: {},
    note: "",
    confirm: false,
    blocked: "",
    ...extra,
  };
}

function worse(id: string, extra: Record<string, unknown> = {}) {
  return {
    id,
    kind: id.split(":")[0],
    ref: id.split(":")[1],
    target: "custom:research",
    title: "New instructions for research",
    words: WORSE,
    state: "ready",
    verdict: "worse",
    warning: true,
    kept: false,
    undone: false,
    accepted_at: "2026-03-12T12:00:00",
    checked_at: "2026-03-30T12:00:00",
    before: { n: 10, good: 7, words: "" },
    after: { n: 10, good: 4, words: "" },
    home: { href: "/agents?view=team&agent=custom%3Aresearch", label: "Open where it lives" },
    undo: press(id, "undo"),
    keep: press(id, "keep"),
    cannot: null,
    ...extra,
  };
}

function inbox(results: unknown[]) {
  return { items: [], groups: [], total: 0, unreadable: [], results };
}

beforeEach(() => {
  H.posts = [];
  H.gets = 0;
  H.answer = { ok: true, words: "" };
  H.refuse = null;
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("a result that may be making things worse", () => {
  it("says so, with Undo this change as the main button and Keep it beside it", async () => {
    H.inbox = inbox([worse("coach:c1")]);
    render(<ImprovementsInbox />);
    const card = await screen.findByTestId("improvement-result-coach:c1");
    expect(card.getAttribute("data-warning")).toBe("true");
    expect(within(card).getByTestId("improvement-result-words").textContent).toBe(WORSE);
    const undo = within(card).getByTestId("improvement-result-undo");
    const keep = within(card).getByTestId("improvement-result-keep");
    expect(undo.textContent).toBe("Undo this change");
    expect(keep.textContent).toBe("Keep it");
    // One main button: Undo carries the accent; Keep is a quiet text button.
    expect(undo.className).toContain("btn-accent");
    expect(keep.className).not.toContain("btn-accent");
    expect(within(card).getByTestId("improvement-result-home").getAttribute("href")).toBe(
      "/agents?view=team&agent=custom%3Aresearch",
    );
  });

  it("Undo posts to the result's own route and says what the route did", async () => {
    H.inbox = inbox([worse("coach:c1")]);
    H.answer = { ok: true, id: "coach:c1", words: UNDONE, journal: "tool_x" };
    render(<ImprovementsInbox />);
    fireEvent.click(await screen.findByTestId("improvement-result-undo"));
    await waitFor(() => expect(screen.getByTestId("improvements-note").textContent).toBe(UNDONE));
    expect(H.posts).toEqual(["/changes/results/coach:c1/undo"]);
    await waitFor(() => expect(H.gets).toBe(2)); // the list is read again
  });

  it("Keep it posts to its own route", async () => {
    H.inbox = inbox([worse("coach:c1")]);
    H.answer = { ok: true, id: "coach:c1", words: "Kept. The warning is gone, and Iron Jarvis goes on counting." };
    render(<ImprovementsInbox />);
    fireEvent.click(await screen.findByTestId("improvement-result-keep"));
    await waitFor(() =>
      expect(screen.getByTestId("improvements-note").textContent).toBe(
        "Kept. The warning is gone, and Iron Jarvis goes on counting.",
      ),
    );
    expect(H.posts).toEqual(["/changes/results/coach:c1/keep"]);
  });

  it("a route that says nothing of its own still says it was done", async () => {
    H.inbox = inbox([worse("coach:c1")]);
    H.answer = { ok: true };
    render(<ImprovementsInbox />);
    fireEvent.click(await screen.findByTestId("improvement-result-undo"));
    await waitFor(() => expect(screen.getByTestId("improvements-note").textContent).toBe(RESULT_ANSWERED));
  });

  it("a working habit's Undo takes two presses, and a double click is one press", async () => {
    let now = 1_000_000;
    vi.spyOn(Date, "now").mockImplementation(() => now);
    H.inbox = inbox([
      worse("habit:h1", {
        kind: "habit",
        title: "Working habit for builder-one: Run the tests first",
        undo: press("habit:h1", "undo", { confirm: true }),
      }),
    ]);
    render(<ImprovementsInbox />);
    const undo = await screen.findByTestId("improvement-result-undo");
    fireEvent.click(undo);
    expect(undo.textContent).toBe(PRESS_AGAIN);
    expect(H.posts).toEqual([]);
    fireEvent.click(undo); // a double click: the second press is too soon
    expect(H.posts).toEqual([]);
    now += SECOND_PRESS_AFTER_MS + 1;
    fireEvent.click(undo);
    await waitFor(() => expect(H.posts).toEqual(["/changes/results/habit:h1/undo"]));
  });

  it("a kind with no way back here says so, keeps its own page, and offers no Undo", async () => {
    H.inbox = inbox([
      worse("skill_refine:r1", {
        kind: "skill_refine",
        title: "Updated skill: sort-reports",
        undo: null,
        home: { href: "/skills", label: "Open where it lives" },
        cannot: { words: "This one can't be undone here.", home: { href: "/skills", label: "Open where it lives" } },
      }),
    ]);
    render(<ImprovementsInbox />);
    const card = await screen.findByTestId("improvement-result-skill_refine:r1");
    expect(within(card).getByTestId("improvement-result-cannot").textContent).toBe("This one can't be undone here.");
    expect(within(card).queryByTestId("improvement-result-undo")).toBeNull();
    expect(within(card).getByTestId("improvement-result-keep")).toBeTruthy();
    expect(within(card).getByTestId("improvement-result-home").getAttribute("href")).toBe("/skills");
  });

  it("a refusal is said in the route's own words, and the list is read again", async () => {
    H.inbox = inbox([worse("coach:c1")]);
    const words =
      "research's instructions were changed after you accepted this, so Undo would take those changes with them.";
    H.refuse = { status: 409, message: words };
    render(<ImprovementsInbox />);
    fireEvent.click(await screen.findByTestId("improvement-result-undo"));
    await waitFor(() => expect(screen.getByTestId("improvement-result-refused").textContent).toBe(words));
    await waitFor(() => expect(H.gets).toBe(2));
  });
});

describe("decodeResults keeps an answer only where it belongs", () => {
  it("drops an answer to another result's address, or to no route at all", () => {
    const [r] = decodeResults([
      worse("coach:c1", {
        undo: press("coach:c2", "undo"),
        keep: { ...press("coach:c1", "keep"), path: "/agents/research/files/instructions" },
      }),
    ]);
    expect(r.undo).toBeNull();
    expect(r.keep).toBeNull();
    expect(isDecisionPath("/changes/results/coach:c1/undo")).toBe(true);
    expect(isDecisionPath("/changes/results/coach:c1/../undo")).toBe(false);
    expect(isDecisionPath("/changes/results/other:c1/undo")).toBe(false);
  });

  it("shows no answer on a result with no warning, whatever the wire says", async () => {
    const [r] = decodeResults([worse("coach:c1", { warning: false, words: "Since you accepted this on 12 March …" })]);
    expect(r.undo).toBeNull();
    expect(r.keep).toBeNull();
    expect(r.cannot).toBeNull();
    H.inbox = inbox([worse("coach:c1", { warning: false, words: "Since you accepted this on 12 March …" })]);
    render(<ImprovementsInbox />);
    const part = await screen.findByTestId("improvements-results");
    expect(within(part).queryAllByRole("button")).toEqual([]);
  });

  it("an undone result says what the undo did", () => {
    const [r] = decodeResults([
      worse("coach:c1", { warning: false, undone: true, words: `Undone on 2 April. ${UNDONE}`, undo: null, keep: null }),
    ]);
    expect(r.undone).toBe(true);
    expect(r.words).toBe(`Undone on 2 April. ${UNDONE}`);
  });
});
