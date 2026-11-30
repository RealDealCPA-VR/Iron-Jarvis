/**
 * v1.630.0: one of your own model servers that reuses a chat only when the
 * whole request before it is sent again is sent a chat's earlier messages
 * exactly as before, where that can be done. Its card says so in ONE quiet
 * line, last, and only while it is so (the daemon decides from the server's
 * own counts; the page never guesses), and says what it costs.
 */

import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";

const hooks = vi.hoisted(() => ({ responses: {} as Record<string, unknown> }));

vi.mock("@/lib/api", () => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError: FakeApiError,
    get: vi.fn((path: string) => Promise.resolve(hooks.responses[path] ?? {})),
    post: vi.fn(() => Promise.resolve({ started: true })),
  };
});
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: true }) }));

import {
  GUIDED_CARD_LINE,
  KEEPS_NOTES_LINE,
  MeasuredEndpoints,
  envelopeUrl,
  plainModelLines,
  type EnvelopeProfile,
} from "@/components/connections/EnvelopeCard";

afterEach(cleanup);

function profile(over: Partial<EnvelopeProfile> = {}): EnvelopeProfile {
  return {
    model_id: "qwen3:8b",
    provider: "ollama",
    source: "probed",
    probed_at: "2026-11-27T03:00:00+00:00",
    tool_protocols: { native: 1, strict_json: 1 },
    holds_chars: 36000,
    holds_more: 0,
    words_per_second: 24.6,
    measured_fields: [
      "tool_protocols.native",
      "tool_protocols.strict_json",
      "holds_chars",
      "holds_more",
      "words_per_second",
    ],
    ...over,
  };
}

const USUAL = ["Uses tools well.", "Holds about 12 pages at once.", "Writes about 25 words a second."];

describe("plainModelLines", () => {
  it("says the line last, and only while it is so", () => {
    expect(KEEPS_NOTES_LINE).toBe(
      "Where it can, Iron Jarvis sends this model server a chat's earlier messages exactly as it " +
        "sent them before, so the server can reuse them. Long chats on it get full sooner.",
    );
    // True wherever it is shown, and plain about the price.
    expect(KEEPS_NOTES_LINE).not.toMatch(/each chat|every chat|\bnotes?\b/i);
    expect(KEEPS_NOTES_LINE).toContain("Long chats on it get full sooner.");
    expect(plainModelLines(profile())).toEqual(USUAL);
    expect(plainModelLines(profile(), false, false)).toEqual(USUAL);
    expect(plainModelLines(profile(), false, true)).toEqual([...USUAL, KEEPS_NOTES_LINE]);
    expect(plainModelLines(profile(), true, true)).toEqual([
      GUIDED_CARD_LINE,
      ...USUAL.slice(1),
      KEEPS_NOTES_LINE,
    ]);
    // A model with nothing else measured still says it; no profile says nothing.
    expect(plainModelLines(profile({ measured_fields: [] }), false, true)).toEqual([KEEPS_NOTES_LINE]);
    expect(plainModelLines(null, false, true)).toEqual([]);
  });
});

describe("the Model servers card", () => {
  const url = envelopeUrl("ollama", "qwen3:8b");
  const entries = [{ provider: "ollama", model: "qwen3:8b", label: "This PC" }];

  it("shows the one line while chats are sent that way", async () => {
    hooks.responses[url] = {
      trusted: false,
      keeps_notes: true,
      profile: profile(),
      effective_window: { value: 16384, source: "endpoint" },
    };
    render(<MeasuredEndpoints entries={entries} />);
    const line = await waitFor(() => screen.getByTestId("measured-ollama-qwen3:8b-plain"));
    expect(line.textContent).toBe([...USUAL, KEEPS_NOTES_LINE].join(" "));
    expect(line.textContent?.split(KEEPS_NOTES_LINE).length).toBe(2);
  });

  it("says nothing of it for every other model", async () => {
    for (const keeps of [false, undefined, "yes", 1]) {
      cleanup();
      hooks.responses[url] = {
        trusted: false,
        keeps_notes: keeps,
        profile: profile(),
        effective_window: { value: 16384, source: "endpoint" },
      };
      render(<MeasuredEndpoints entries={entries} />);
      const line = await waitFor(() => screen.getByTestId("measured-ollama-qwen3:8b-plain"));
      expect(line.textContent).toBe(USUAL.join(" "));
    }
  });
});
