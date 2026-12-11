/**
 * Next leaps 07-c (review 5): a card that gives a site a yes for the Jarvis
 * browser carries the kind "jarvis_site" (src/iron_jarvis/phone/allowed.py
 * JARVIS_SITE_CARD), which a paired phone's Allow never answers.
 *
 *  - The card reads the kind (lib/onceReason) as a SAFETY reason: Enter never
 *    allows it, and it never falls back to the Local only line.
 *  - Its line says it asks every time and is given on the PC only; its
 *    buttons are Allow once and Deny.
 *
 * Only the network (lib/api) and the event socket are doubles.
 */

import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";

vi.mock("@/lib/api", () => {
  class ApiError extends Error {}
  return {
    ApiError,
    API_BASE: "http://api.test",
    ijToken: () => "tok",
    wsUrl: (p: string) => `ws://api.test${p}`,
    api: () => Promise.resolve({}),
    get: () => Promise.resolve({}),
    post: () => Promise.resolve({}),
    patch: () => Promise.resolve({}),
    put: () => Promise.resolve({}),
    del: () => Promise.resolve({}),
  };
});

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { isSafetyOnceReason, onceReasonOf } from "@/lib/onceReason";

afterEach(() => cleanup());

describe("a site's yes for the Jarvis browser", () => {
  it("is a safety reason the card knows", () => {
    expect(onceReasonOf("jarvis_site")).toBe("jarvis_site");
    expect(isSafetyOnceReason("jarvis_site")).toBe(true);
  });

  it("says it is given on the PC only, with Allow once and Deny", () => {
    render(
      <ApprovalCard
        approval={{
          id: "apr_s",
          callId: "c1",
          tool: "jarvis_browser_site",
          args: { site: "mail.example", may: "act", nobody_there: true },
          onceOnly: true,
          onceReason: "jarvis_site",
        }}
      />,
    );
    expect(screen.getByTestId("approval-jarvis-site-once").textContent).toContain("on your PC only");
    expect(screen.queryByTestId("approval-local-only")).toBeNull();
    expect(screen.queryByTestId("approval-page-once")).toBeNull();
    const names = screen.getAllByRole("button").map((b) => (b.textContent || "").toLowerCase());
    expect(names).toEqual(["allow once", "deny"]);
  });
});
