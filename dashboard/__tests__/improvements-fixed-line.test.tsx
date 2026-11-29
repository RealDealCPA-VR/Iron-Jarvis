// @vitest-environment jsdom
/**
 * Problem reports Phase 3: "The problem you sent on 29 November (“read
 * document”) is fixed in v1.618.0." on Improvements.
 *
 *  - the daemon's line is shown as it wrote it;
 *  - the page tells the daemon it was shown (once, with its fingerprint);
 *  - a later read that no longer lists it keeps it on screen for this visit;
 *  - an odd row (no fingerprint, no words) is never drawn.
 *
 * The real ImprovementsInbox; only the network and the event socket are
 * stubbed.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";

const FP = "b685288d274c";
const LINE = "The problem you sent on 29 November (“read document”) is fixed in v1.618.0.";

const H = vi.hoisted(() => ({
  reads: [] as unknown[],
  posts: [] as { path: string; body: unknown }[],
  events: [] as unknown[],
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
      if (path === "/improvements/night") return { offer: null, night: null };
      const next = H.reads.length > 1 ? H.reads.shift() : H.reads[0];
      return JSON.parse(JSON.stringify(next));
    }),
    post: vi.fn(async (path: string, body: unknown) => {
      H.posts.push({ path, body });
      return { told: 1 };
    }),
    put: vi.fn(async () => ({})),
  };
});

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: H.events, connected: true }),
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

const EMPTY = { items: [], groups: [], total: 0, unreadable: [], hidden: [], results: [] };

beforeEach(() => {
  H.reads = [{ ...EMPTY, fixed: [{ fingerprint: FP, words: LINE }] }];
  H.posts = [];
});

afterEach(() => cleanup());

describe("a problem you sent is fixed", () => {
  it("shows the daemon's line and tells it the line was shown, once", async () => {
    render(<ImprovementsInbox />);
    const line = await screen.findByTestId(`improvements-fixed-${FP}`);
    expect(line.textContent).toBe(LINE);
    await waitFor(() =>
      expect(H.posts).toEqual([{ path: "/problem-reports/fixed/seen", body: { fingerprints: [FP] } }]),
    );
  });

  it("keeps the line on screen when a later read no longer lists it", async () => {
    H.reads = [{ ...EMPTY, fixed: [{ fingerprint: FP, words: LINE }] }, { ...EMPTY, fixed: [] }];
    const { rerender } = render(<ImprovementsInbox />);
    await screen.findByTestId(`improvements-fixed-${FP}`);
    rerender(<ImprovementsInbox />);
    expect(screen.getByTestId(`improvements-fixed-${FP}`).textContent).toBe(LINE);
  });

  it("posts nothing when there is nothing fixed", async () => {
    H.reads = [{ ...EMPTY, fixed: [] }];
    render(<ImprovementsInbox />);
    await screen.findByText(/./, { selector: "h1, h2, p" }).catch(() => undefined);
    await waitFor(() => expect(screen.queryByTestId(`improvements-fixed-${FP}`)).toBeNull());
    expect(H.posts).toEqual([]);
  });

  it("never draws an odd row", () => {
    const got = decodeInbox({
      fixed: [
        { fingerprint: FP, words: LINE },
        { fingerprint: "not-a-print", words: "x" },
        { fingerprint: "aaaaaaaaaaaa", words: "" },
        "nonsense",
      ],
    });
    expect(got.fixed).toEqual([{ fingerprint: FP, words: LINE }]);
    expect(decodeInbox({}).fixed).toEqual([]);
  });
});
