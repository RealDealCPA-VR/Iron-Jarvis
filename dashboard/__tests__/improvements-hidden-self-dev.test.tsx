// @vitest-environment jsdom
/**
 * Problem reports, Phase 1: on an installed app (Self-development off, or no
 * checkout) the waiting "fix Iron Jarvis's own code" suggestions are left out
 * of Improvements and named in ONE quiet line, the daemon's own words. They
 * are not counted, so with nothing else waiting the page says nothing waits.
 *
 * The real ImprovementsInbox; only the network and the event socket are
 * stubbed.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";

const LINE = "7 older suggestions to change Iron Jarvis's own code are hidden because Self-development is off.";

const H = vi.hoisted(() => ({
  inbox: {} as unknown,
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
    post: vi.fn(async () => ({ status: "ok" })),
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
import { decodeInbox } from "@/lib/improvements";

afterEach(() => cleanup());

describe("hidden suggestions that cannot run here", () => {
  it("shows the daemon's one line and still says nothing waits", async () => {
    H.inbox = {
      items: [], groups: [], total: 0, unreadable: [], results: [],
      hidden: [{ kind: "wants", count: 7, words: LINE }],
    };
    render(<ImprovementsInbox />);
    const line = await screen.findByTestId("improvements-hidden-wants");
    expect(line.textContent).toBe(LINE);
    // Not counted: the empty state still shows.
    await waitFor(() => expect(screen.queryByTestId("improvements-count")).toBeNull());
  });

  it("decodes only well-formed rows with a count", () => {
    const got = decodeInbox({
      hidden: [
        { kind: "wants", count: 2, words: "two hidden" },
        { kind: "wants", count: 0, words: "none" },
        { kind: "", count: 1, words: "no kind" },
        { kind: "wants", count: 1 },
        "nonsense",
      ],
    });
    expect(got.hidden).toEqual([{ kind: "wants", count: 2, words: "two hidden" }]);
  });

  it("draws nothing when the daemon sends no hidden list (an older Iron Jarvis)", async () => {
    H.inbox = { items: [], groups: [], total: 0, unreadable: [], results: [] };
    render(<ImprovementsInbox />);
    await waitFor(() => expect(screen.queryByTestId("improvements-hidden-wants")).toBeNull());
    expect(decodeInbox(H.inbox).hidden).toEqual([]);
  });
});
