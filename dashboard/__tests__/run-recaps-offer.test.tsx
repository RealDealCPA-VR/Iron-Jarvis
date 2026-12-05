// @vitest-environment jsdom
/**
 * Next leaps 14-b (build-out plan R3.19, idea 14, D-14.1): recaps of agent
 * runs are OFFERED ONCE on Improvements before the Work recaps switch covers
 * them.
 *
 *  - the group "Recaps of agent runs" with its one suggestion, what it costs
 *    in plain words, and Turn it on / Not now;
 *  - Turn it on presses the offer's own route (`/work-record/run-recaps/on`)
 *    and the page says what the route said; Not now presses `/decline`;
 *  - an address that is not one of those two routes is no decision at all.
 *
 * The real ImprovementsInbox; only the network and the event socket are
 * stubbed.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const ON_NOTE =
  "Agent runs that finish from now on get a recap. Settings › Memory & you can turn it off again, with Undo.";

const H = vi.hoisted(() => ({
  inbox: { items: [], groups: [], total: 0, unreadable: [], results: [] } as unknown,
  posts: [] as string[],
  answer: {} as Record<string, unknown>,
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
      return H.answer;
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
import { acceptedWords, decodeInbox, isDecisionPath } from "@/lib/improvements";
import { RECAP_ABOUT } from "@/lib/workRecord";

const WHY =
  "Chats already leave a short recap. When an agent run in a folder finishes, Iron Jarvis can write one too: " +
  "what was done, what was decided and what is still open, so later chats and runs in that folder start knowing. " +
  "Each recap sends one request to the model the run used, on the run's own account, so on a Claude Code or Codex " +
  "plan it counts toward that plan's limits. A model that bills per use writes none.";

function offer(extra: Record<string, unknown> = {}) {
  return {
    id: "run_recaps:offer",
    kind: "run_recaps",
    ref: "offer",
    title: "Write a recap when an agent run finishes?",
    about: "",
    why: WHY,
    evidence: ["Agent runs in your folders so far: 3."],
    created_at: "",
    detail: null,
    accept: { label: "Turn it on", method: "POST", path: "/work-record/run-recaps/on", body: {}, note: ON_NOTE },
    decline: {
      label: "Not now",
      method: "POST",
      path: "/work-record/run-recaps/decline",
      body: {},
      note: "Iron Jarvis won't offer it again.",
    },
    home: { href: "/settings?focus=work_recaps_runs", label: "Open" },
    extra: {},
    ...extra,
  };
}

function inbox(items: unknown[]) {
  return {
    items,
    groups: items.length ? [{ kind: "run_recaps", label: "Recaps of agent runs", count: 1, shown: 1 }] : [],
    total: items.length,
    unreadable: [],
    results: [],
  };
}

beforeEach(() => {
  H.posts = [];
  H.answer = {};
});

afterEach(() => {
  cleanup();
});

describe("recaps of agent runs, offered once", () => {
  it("shows the question, what it costs, and two answers", async () => {
    H.inbox = inbox([offer()]);
    render(<ImprovementsInbox />);
    const group = await screen.findByTestId("improvements-group-run_recaps");
    expect(group.textContent).toContain("Recaps of agent runs");
    expect(within(group).getByText("Write a recap when an agent run finishes?")).toBeTruthy();
    expect(group.textContent).toContain("counts toward that plan's limits");
    expect(group.textContent).toContain("A model that bills per use writes none.");
    expect(within(group).getByTestId("improvement-accept").textContent).toBe("Turn it on");
    expect(within(group).getByTestId("improvement-decline").textContent).toBe("Not now");
  });

  it("Turn it on presses its own route and says what the route said", async () => {
    H.inbox = inbox([offer()]);
    H.answer = { ok: true, note: ON_NOTE, action_id: "cfg_1" };
    render(<ImprovementsInbox />);
    const on = await screen.findByTestId("improvement-accept");
    H.inbox = inbox([]);
    fireEvent.click(on);
    await waitFor(() => expect(H.posts).toEqual(["/work-record/run-recaps/on"]));
    await waitFor(() => expect(screen.getByTestId("improvements-note").textContent).toContain("get a recap"));
    expect(acceptedWords("run_recaps")).toBe("Agent runs that finish from now on get a recap.");
  });

  it("Not now presses its decline and takes it off the list", async () => {
    H.inbox = inbox([offer()]);
    render(<ImprovementsInbox />);
    const no = await screen.findByTestId("improvement-decline");
    H.inbox = inbox([]);
    fireEvent.click(no);
    await waitFor(() => expect(H.posts).toEqual(["/work-record/run-recaps/decline"]));
    await waitFor(() => expect(screen.queryByTestId("improvements-group-run_recaps")).toBeNull());
  });
});

describe("the Memory page's words about recaps", () => {
  it("name agent runs too, after the yes", () => {
    expect(RECAP_ABOUT).toContain("Once you say yes to recaps of agent runs, an agent run here gets one too");
  });
  it("say coding tools have their own switch, off until it is turned on (14-c)", () => {
    expect(RECAP_ABOUT).toContain(
      "Recaps from your own coding tools have their own switch, off until you turn it on.",
    );
  });
});

describe("its decisions are its own two routes only", () => {
  it("accepts on and decline, nothing else", () => {
    expect(isDecisionPath("/work-record/run-recaps/on")).toBe(true);
    expect(isDecisionPath("/work-record/run-recaps/decline")).toBe(true);
    expect(isDecisionPath("/work-record/run-recaps/off")).toBe(false);
    expect(isDecisionPath("/work-record/run-recaps/on/../../forget")).toBe(false);
    expect(isDecisionPath("/work-record/forget")).toBe(false);
  });

  it("an offer whose address is some other route is shown with no button", () => {
    const got = decodeInbox(inbox([offer({ accept: { label: "Turn it on", method: "POST", path: "/settings", body: {} } })]));
    expect(got.items).toHaveLength(1);
    expect(got.items[0].accept).toBeNull();
    expect(got.items[0].decline?.path).toBe("/work-record/run-recaps/decline");
  });
});
