// @vitest-environment jsdom
/**
 * Intent-first release 6: Iron Jarvis learns from what it missed.
 *
 *  - "Requests that went wrong": one item per kind of miss, "Went wrong 3
 *    times: …", your words for each time and what would fix it; its two
 *    answers press its own routes;
 *  - "How you ask for things": the ways you asked that did the job. They wait
 *    for nothing, so the page never counts them as suggestions waiting;
 *    Forget this presses its own route, Forget all asks twice;
 *  - an address that is not one of these routes is no decision at all.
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
      return { note: "Forgotten. Undo is in Activity › Your day." };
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
import { ImprovementsInbox } from "@/components/improvements/ImprovementsInbox";
import { decodeInbox, groupsToShow, isDecisionPath } from "@/lib/improvements";

const GID = "wronggroup_0a1b2c3d4e5f";
const EID = "asked_0a1b2c3d4e5f";

function wrong() {
  return {
    id: `went_wrong:${GID}`,
    kind: "went_wrong",
    ref: GID,
    title: "Went wrong 3 times: Merge PDF files",
    about: "",
    why: "The model answering could take on only a few things at once. What would fix it: a larger model.",
    evidence: ["3 December: “combine the two invoices into one PDF”"],
    created_at: "2026-12-03T10:00:00",
    detail: null,
    accept: { label: "Keep as a note for the next version", method: "POST", path: `/capability/went-wrong/${GID}/note`, body: {} },
    decline: { label: "Not needed", method: "POST", path: `/capability/went-wrong/${GID}/decline`, body: {} },
    home: null,
    extra: { count: 3 },
  };
}

function asked(id: string, all = false) {
  return {
    id: `asked:${id}`,
    kind: "asked",
    ref: id,
    title: all ? "Forget every way of asking kept here (1)" : "“rename these files” was done with: Rename a file",
    about: "",
    why: all ? "" : "Kept on this PC from a reply that did the job.",
    evidence: [],
    created_at: "2026-12-03T10:00:00",
    detail: null,
    accept: null,
    decline: all
      ? { label: "Forget all", method: "POST", path: "/capability/examples/forget-all", body: {}, confirm: true }
      : {
          label: "Forget this",
          method: "POST",
          path: `/capability/examples/${id}/forget`,
          body: {},
          note: "Iron Jarvis stops using this way of asking. Undo is in Activity › Your day.",
        },
    home: null,
    extra: all ? { all: true } : {},
  };
}

function inbox(withWrong: boolean, withAsked: boolean) {
  const items = [...(withWrong ? [wrong()] : []), ...(withAsked ? [asked("all", true), asked(EID)] : [])];
  const groups = [
    ...(withWrong ? [{ kind: "went_wrong", label: "Requests that went wrong", count: 1, shown: 1 }] : []),
    ...(withAsked ? [{ kind: "asked", label: "How you ask for things", count: 1, shown: 2, quiet: true }] : []),
  ];
  return { items, groups, total: withWrong ? 1 : 0, unreadable: [], results: [] };
}

beforeEach(() => {
  H.posts = [];
});

afterEach(() => {
  cleanup();
});

describe("requests that went wrong, and how you ask for things", () => {
  it("a request that went wrong shows its count, your words and what would fix it", async () => {
    H.inbox = inbox(true, false);
    render(<ImprovementsInbox />);
    const group = await screen.findByTestId("improvements-group-went_wrong");
    expect(group.textContent).toContain("Requests that went wrong");
    expect(within(group).getByText("Went wrong 3 times: Merge PDF files")).toBeTruthy();
    expect(group.textContent).toContain("What would fix it");
    fireEvent.click(within(group).getByTestId("improvement-decline"));
    await waitFor(() => expect(H.posts).toEqual([`/capability/went-wrong/${GID}/decline`]));
  });

  it("the ways you ask are listed but never counted as waiting", async () => {
    H.inbox = inbox(false, true);
    render(<ImprovementsInbox />);
    const group = await screen.findByTestId("improvements-group-asked");
    expect(group.textContent).toContain("How you ask for things · 1");
    expect(screen.queryByTestId("improvements-count")).toBeNull();
    const decoded = decodeInbox(inbox(true, true));
    const shown = groupsToShow(decoded, new Set());
    expect(shown.map((g) => [g.kind, g.quiet])).toEqual([
      ["went_wrong", false],
      ["asked", true],
    ]);
    expect(shown.find((g) => g.kind === "asked")?.more).toBe(0);
  });

  it("forget this presses its own route; forget all asks twice", async () => {
    H.inbox = inbox(false, true);
    render(<ImprovementsInbox />);
    const one = await screen.findByTestId(`improvement-asked:${EID}`);
    expect(within(one).getByTestId("improvement-does").textContent).toContain("Undo is in Activity");
    fireEvent.click(within(one).getByTestId("improvement-decline"));
    await waitFor(() => expect(H.posts).toEqual([`/capability/examples/${EID}/forget`]));
    await waitFor(() => expect(screen.getByTestId("improvements-note").textContent).toBe("Forgotten. Undo is in Activity › Your day."));
  });

  it("forget all is not pressed by one click", async () => {
    H.inbox = inbox(false, true);
    render(<ImprovementsInbox />);
    const all = await screen.findByTestId("improvement-asked:all");
    fireEvent.click(within(all).getByTestId("improvement-decline"));
    await new Promise((r) => setTimeout(r, 50));
    expect(H.posts).toEqual([]);
  });

  it("only these routes are decisions", () => {
    expect(isDecisionPath(`/capability/went-wrong/${GID}/note`)).toBe(true);
    expect(isDecisionPath(`/capability/went-wrong/${GID}/decline`)).toBe(true);
    expect(isDecisionPath(`/capability/examples/${EID}/forget`)).toBe(true);
    expect(isDecisionPath("/capability/examples/forget-all")).toBe(true);
    expect(isDecisionPath(`/capability/examples/${EID}/delete`)).toBe(false);
    expect(isDecisionPath(`/capability/went-wrong/..%2Fx/note`)).toBe(false);
    expect(isDecisionPath("/capability/examples/forget-all/x")).toBe(false);
  });
});
