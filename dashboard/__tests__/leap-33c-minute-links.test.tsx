/**
 * Idea 33-c: a later chat's reply links a meeting's minute.
 *
 * - The reply's `used` list says which recording each time told under a
 *   meeting's title was said in (`minutes`, built by the daemon from the
 *   notes on record). A "[01:10]" in the reply that is one of those, in ONE
 *   recording, is drawn as a press; any other time stays words, and so does
 *   anything in code.
 * - The model never makes one: a "#minute/" link it wrote loses its address.
 * - Pressing it asks the recording's record where the recording is and
 *   opens it beside the chat at that second (33-b's open request); where no
 *   panel answers, it says where it plays.
 * - The saved words are not changed (the same string when nothing links).
 *
 * Driven through the real Markdown, MinuteLink and decoders; only the
 * transport is a stand-in.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status: number) {
      super(message);
      this.status = status;
    }
  }
  return { API_BASE: "http://api.test", get: H.get, post: H.post, ApiError, ijToken: () => "tok" };
});

import { Markdown } from "@/components/Markdown";
import { decodeMemoryUsed } from "@/lib/memoryUsed";
import { decodeMinutes, linkMinutes, minutesOf, parseMinuteHref } from "@/lib/meetingMinutes";
import { OPEN_PLACE_EVENT } from "@/lib/sourceLink";

const REC = "rec_0123456789abcdef";
const OTHER = "rec_fedcba9876543210";
const SOURCE = "C:\\Work\\Team meetings\\meeting.m4a";

const USED = [
  {
    kind: "recap",
    id: "chat:abc",
    label: "Call with the design team",
    when: "",
    href: "",
    fix: [],
    shaped: true,
    lines: ["Decided: The launch moves to March [01:10] (meeting)"],
    minutes: [
      { recording: REC, seconds: 70 },
      { recording: REC, seconds: 95 },
      { recording: "not-an-id", seconds: 5 },
      { recording: REC, seconds: -3 },
    ],
  },
];

function card() {
  return {
    kind: "recording",
    recording_id: REC,
    source_name: "meeting.m4a",
    source: SOURCE,
    status: "done",
    heard_s: 420,
    total_s: 420,
    media: "audio",
  };
}

beforeEach(() => {
  H.get.mockReset();
});

afterEach(() => {
  cleanup();
});

describe("which times link", () => {
  it("keeps only a recap's well-formed minutes", () => {
    const items = decodeMemoryUsed(USED);
    expect(items[0].minutes).toEqual([
      { recording: REC, seconds: 70 },
      { recording: REC, seconds: 95 },
    ]);
    expect(decodeMinutes("x")).toEqual([]);
    const notRecap = decodeMemoryUsed([{ ...USED[0], kind: "work" }]);
    expect(notRecap[0].minutes).toBeUndefined();
  });

  it("a time two recordings give links to neither", () => {
    const items = decodeMemoryUsed([
      USED[0],
      { ...USED[0], id: "chat:def", minutes: [{ recording: OTHER, seconds: 70 }] },
    ]);
    const map = minutesOf(items);
    expect(map.get(70)).toBeUndefined();
    expect(map.get(95)).toBe(REC);
  });

  it("links a known time and leaves every other time and all code alone", () => {
    const map = minutesOf(decodeMemoryUsed(USED));
    const reply = [
      "You agreed to move the launch to March [01:10], and to check the numbers [02:00].",
      "",
      "Inline `[01:10]` stays.",
      "",
      "```",
      "[01:10]",
      "```",
    ].join("\n");
    const out = linkMinutes(reply, map);
    expect(out).toContain(`March [[01:10]](#minute/${REC}/70)`);
    expect(out).toContain("numbers [02:00].");
    expect(out).toContain("Inline `[01:10]` stays.");
    expect(out).toContain("```\n[01:10]\n```");
  });

  it("a link the model wrote loses its address, and nothing to link is the same string", () => {
    const map = minutesOf(decodeMemoryUsed(USED));
    expect(linkMinutes(`See [here](#minute/${REC}/9).`, map)).toBe("See here.");
    const plain = "Nothing timed here.";
    expect(linkMinutes(plain, map)).toBe(plain);
    expect(linkMinutes("At [01:10].", new Map())).toBe("At [01:10].");
    expect(parseMinuteHref(`#minute/${REC}/70`)).toEqual({ recording: REC, seconds: 70 });
    expect(parseMinuteHref("#minute/rec_x/70")).toBeNull();
  });
});

describe("pressing a minute", () => {
  it("opens the recording beside the chat at that second", async () => {
    H.get.mockResolvedValue(card());
    const asked: { path: string; at: Record<string, unknown> }[] = [];
    const answer = (e: Event) => {
      asked.push((e as CustomEvent).detail);
      e.preventDefault();
    };
    window.addEventListener(OPEN_PLACE_EVENT, answer);
    try {
      const map = minutesOf(decodeMemoryUsed(USED));
      render(<Markdown content={linkMinutes("Moved to March [01:10].", map)} />);
      const press = screen.getByTestId("minute-link");
      expect(press.textContent).toBe("[01:10]");
      fireEvent.click(press);
      await waitFor(() => expect(asked).toHaveLength(1));
      expect(H.get).toHaveBeenCalledWith(`/documents/recording/${REC}`);
      expect(asked[0]).toEqual({ path: SOURCE, at: { time: 70, recording: REC } });
    } finally {
      window.removeEventListener(OPEN_PLACE_EVENT, answer);
    }
  });

  it("says where it plays when no panel answers, and when the recording is gone", async () => {
    H.get.mockResolvedValueOnce(card());
    const map = minutesOf(decodeMemoryUsed(USED));
    render(<Markdown content={linkMinutes("Moved [01:10].", map)} />);
    fireEvent.click(screen.getByTestId("minute-link"));
    await waitFor(() => expect(screen.getByText("meeting.m4a plays beside the chat in the main window.")).toBeTruthy());
    cleanup();
    H.get.mockRejectedValueOnce(new Error("That recording is no longer kept."));
    render(<Markdown content={linkMinutes("Moved [01:10].", map)} />);
    fireEvent.click(screen.getByTestId("minute-link"));
    await waitFor(() => expect(screen.getByText("That recording is no longer kept.")).toBeTruthy());
  });
});

describe("the chat page", () => {
  it("draws each reply with its minutes linked, from the reply's own used list", async () => {
    const { readFileSync } = await import("node:fs");
    const { join } = await import("node:path");
    const page = readFileSync(join(__dirname, "..", "app", "chat", "page.tsx"), "utf-8").replace(/\r\n/g, "\n");
    expect(page).toContain("const withMinutes = linkMinutes(m.content, minutesOf(memoryUsed));");
    expect(page).toContain("<MemoMarkdown content={withMinutes} />");
  });
});
