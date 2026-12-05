// @vitest-environment jsdom
/**
 * 18-c (build-out plan R4.39, idea 18 "Proof that a change helped"): every
 * other kind gets a before and after.
 *
 *  - a lesson's and a preference's Undo are their own results' routes (the
 *    daemon's way back for each), and a lesson's takes two presses: a
 *    forgotten lesson can't be put back;
 *  - a kind with nothing honest to count (a memory tidy-up) shows its one
 *    sentence and no button.
 *
 * The real ImprovementsInbox; only the network and the event socket are
 * stubbed.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => ({
  inbox: { items: [], groups: [], total: 0, unreadable: [], results: [] } as unknown,
  posts: [] as string[],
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
    get: vi.fn(async (path: string) =>
      JSON.parse(JSON.stringify(path === "/improvements/night" ? { offer: null, night: null } : H.inbox)),
    ),
    post: vi.fn(async (path: string) => {
      H.posts.push(path);
      return { ok: true, words: "Done here." };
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
import { decodeResults, isDecisionPath } from "@/lib/improvements";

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

function result(id: string, extra: Record<string, unknown> = {}) {
  return {
    id,
    kind: id.split(":")[0],
    title: "Preference: Answer without bullet points.",
    words: "This change may be making things worse: you corrected this 3 times since, 0 times in the two weeks before.",
    state: "ready",
    verdict: "worse",
    warning: true,
    undone: false,
    accepted_at: "2026-03-12T12:00:00",
    home: { href: "/memory#prefs-kept", label: "Open where it lives" },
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
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("18-c: the other kinds", () => {
  it("a lesson's and a preference's answers are their own routes", () => {
    for (const id of ["lesson:lib_1", "preference:lesson_1"]) {
      expect(isDecisionPath(`/changes/results/${id}/undo`)).toBe(true);
      expect(isDecisionPath(`/changes/results/${id}/keep`)).toBe(true);
      const [r] = decodeResults([result(id)]);
      expect(r.undo?.path).toBe(`/changes/results/${id}/undo`);
    }
    // A kind with no way back offers no route of its own.
    expect(isDecisionPath("/changes/results/tidy_up:mprop_1/undo")).toBe(false);
    expect(isDecisionPath("/changes/results/extension:missgroup_1/undo")).toBe(false);
  });

  it("a preference's Undo is one press", async () => {
    H.inbox = inbox([result("preference:lesson_1")]);
    render(<ImprovementsInbox />);
    fireEvent.click(await screen.findByTestId("improvement-result-undo"));
    await waitFor(() => expect(H.posts).toEqual(["/changes/results/preference:lesson_1/undo"]));
  });

  it("a lesson's Undo takes two presses", async () => {
    let now = 1_000_000;
    vi.spyOn(Date, "now").mockImplementation(() => now);
    H.inbox = inbox([
      result("lesson:lib_1", {
        title: "Lesson for coding in site: Run the page tests before saying done.",
        words: "This change may be making things worse: 4 of 10 coding tasks without help since, 8 of 10 before.",
        undo: press("lesson:lib_1", "undo", { confirm: true }),
      }),
    ]);
    render(<ImprovementsInbox />);
    const undo = await screen.findByTestId("improvement-result-undo");
    fireEvent.click(undo);
    expect(undo.textContent).toBe(PRESS_AGAIN);
    expect(H.posts).toEqual([]);
    now += SECOND_PRESS_AFTER_MS + 1;
    fireEvent.click(undo);
    await waitFor(() => expect(H.posts).toEqual(["/changes/results/lesson:lib_1/undo"]));
  });

  it("a kind with nothing honest to count shows its sentence and no button", async () => {
    const words = "Not measured: a tidy-up changes notes, not how work goes.";
    H.inbox = inbox([
      result("tidy_up:mprop_1", {
        title: "Memory tidy-up: Merge the two notes",
        words,
        state: "not_measured",
        verdict: "",
        warning: false,
        undo: null,
        keep: null,
        home: { href: "/memory", label: "Open where it lives" },
      }),
    ]);
    render(<ImprovementsInbox />);
    const card = await screen.findByTestId("improvement-result-tidy_up:mprop_1");
    expect(card.textContent).toContain(words);
    expect(within(card).queryAllByRole("button")).toEqual([]);
  });
});
