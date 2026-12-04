/**
 * R4.31 (phase 27-b, idea 27 "Show me it works"): THE CLICK-THROUGH under a
 * coding reply.
 *
 *  - the line's `evidence.steps` is whitelisted (lib/replySteps), on the
 *    pictures record or alone (`kind: "steps"`, a reply that changed no
 *    screen file: never offered Show me);
 *  - ONE quiet line under the reply, "Checked in the browser: 3 steps"; its
 *    press opens the chat's own pictures view at the first step, which pages
 *    through the steps, each named "Step 2 of 3 · Clicked “Save”" with where
 *    and when, and no Open (the address carries the token);
 *  - a step with no picture is counted, not shown; the daemon's sentence
 *    says why; a branched copy (no pictures) is a line, not a press;
 *  - at 390 px the line wraps (no sideways pan).
 *
 * Drawn through the REAL HarnessMessageRow.
 */
import React from "react";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";

const api = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError,
    calls: [] as { method: string; path: string; body?: unknown }[],
    answer: {} as unknown,
  };
});

vi.mock("@/lib/api", () => {
  const answer = (method: string, path: string, body?: unknown) => {
    api.calls.push({ method, path, body });
    const value = method === "POST" ? api.answer : {};
    if (value instanceof Error) return Promise.reject(value);
    return Promise.resolve(value ?? {});
  };
  return {
    ApiError: api.ApiError,
    API_BASE: "http://d",
    ijToken: () => "tok",
    flattenDetail: (d: unknown) => String(d),
    get: (p: string) => answer("GET", p),
    post: (p: string, b?: unknown) => answer("POST", p, b),
    put: (p: string, b?: unknown) => answer("PUT", p, b),
    patch: (p: string, b?: unknown) => answer("PATCH", p, b),
    del: (p: string) => answer("DELETE", p),
  };
});

import { HarnessMessageRow, type HarnessRowHandlers } from "@/components/harness/HarnessMessageRow";
import type { BuildMessage } from "@/lib/buildSessions";
import { decodeMessage } from "@/lib/buildSessions";
import { decodePictures, showMeReply } from "@/lib/replyPictures";
import { decodeSteps, stepName, stepSrc, stepsHead } from "@/lib/replySteps";

const STEP = (n: number, words: string, sha = "a".repeat(16), where = "localhost:5173") => ({
  n,
  words,
  where,
  at: "2026-12-04T10:0" + n + ":00+00:00",
  sha,
});
const THREE = {
  count: 3,
  dropped: 0,
  note: "",
  items: [
    STEP(1, "Opened localhost:5173/signup", "1111111111111111", "localhost:5173/signup"),
    STEP(2, "Typed into \u201cEmail\u201d", "2222222222222222", "localhost:5173/signup"),
    STEP(3, "Clicked \u201cSave\u201d", "3333333333333333", "localhost:5173/welcome"),
  ],
};
const ONLY = { kind: "steps", screen: false, items: [], note: "", steps: THREE };
const BRANCHED = "This reply's pictures stay with the session it was branched from.";

const h: HarnessRowHandlers = {
  onRewound: () => {},
  onBranch: () => {},
  onAttemptKept: () => {},
  onKeepGoing: () => {},
  onRetry: () => {},
  onOpenRewind: () => {},
  onOpenDocument: () => {},
};

function reply(evidence: unknown, turnId = "t1"): BuildMessage {
  return {
    role: "assistant",
    content: "Moved the button.",
    turnId,
    at: "2026-11-20T10:03:00",
    route: { provider: "mock", model: "mock-1", reason: "mock" },
    evidence,
  } as BuildMessage;
}

function row(m: BuildMessage, extra: { busy?: boolean; archived?: boolean; newest?: boolean } = {}) {
  return render(
    <HarnessMessageRow
      m={m}
      index={1}
      threadId="s1"
      sessionId="build:s1"
      archived={!!extra.archived}
      busy={!!extra.busy}
      isPending={false}
      branching={null}
      newest={extra.newest ?? true}
      carriedOn={false}
      canRewind
      prevUserAt="2026-11-20T10:00:00"
      teamRoster={{ lead: "", workers: [], reviewer: "" } as never}
      models={[]}
      health={null as never}
      provider="mock"
      undoFor={() => null}
      onUndo={async () => {}}
      h={h}
    />,
  );
}

beforeEach(() => {
  api.calls = [];
  api.answer = {};
});
afterEach(() => {
  cleanup();
  window.localStorage.clear();
});

describe("the line's steps, whitelisted", () => {
  it("keeps each numbered step once, in order, and drops everything else", () => {
    const got = decodeSteps({
      kind: "steps",
      screen: false,
      items: [],
      steps: {
        count: 2,
        dropped: 0,
        note: "n",
        items: [
          STEP(2, "Read the page", "<script>bb"),
          STEP(1, "Clicked \u201cSave\u201d"),
          STEP(1, "a second step one"),
          STEP(31, "past the cap"),
          { n: 1.5, words: "half" },
          "junk",
        ],
      },
    });
    expect(got).toEqual({
      count: 2,
      dropped: 0,
      note: "n",
      items: [STEP(1, "Clicked \u201cSave\u201d"), { ...STEP(2, "Read the page"), sha: "cbb" }],
    });
    // The count never says fewer than the steps kept plus those past them.
    expect(decodeSteps({ kind: "pictures", steps: { count: 1, dropped: 4, items: [STEP(1, "x")] } })?.count).toBe(5);
    expect(decodeSteps({ kind: "steps", steps: { count: 0, items: [] } })).toBeNull();
    expect(decodeSteps({ kind: "other", steps: THREE })).toBeNull();
    expect(decodeSteps({ kind: "pictures", screen: true, items: [] })).toBeNull();
    expect(decodeSteps(null)).toBeNull();
    // The session's own line decoder keeps the key, steps included.
    expect(decodeMessage({ role: "assistant", content: "x", evidence: ONLY })?.evidence).toEqual(ONLY);
    // A steps record is never a changed screen: no Show me, typed or pressed.
    expect(decodePictures(ONLY)).toBeNull();
    expect(showMeReply([{ role: "assistant", turnId: "t1", evidence: ONLY }])).toBeNull();
  });

  it("names a step and loads its picture from its own reply, with the token and the hash", () => {
    expect(stepsHead(1)).toBe("Checked in the browser: 1 step");
    expect(stepsHead(6)).toBe("Checked in the browser: 6 steps");
    expect(stepName(THREE.items[2], 3)).toBe("Step 3 of 3 \u00b7 Clicked \u201cSave\u201d");
    expect(stepSrc("s 1", "t1", THREE.items[1])).toBe(
      "http://d/build/sessions/s%201/evidence/t1/step-02?v=2222222222222222&token=tok",
    );
  });
});

describe("the steps under the reply", () => {
  it("one quiet line; its press pages through the steps with their words, where and when", () => {
    row(reply(ONLY));
    expect(screen.queryByTestId("reply-pictures")).toBeNull(); // no before and after, no Show me
    const open = screen.getByTestId("reply-steps-open");
    expect(open.textContent).toBe("Checked in the browser: 3 steps");
    fireEvent.click(open);
    const box = screen.getByTestId("media-lightbox");
    expect(within(box).getByTestId("media-lightbox-count").textContent).toBe("1 of 3");
    expect(within(box).getByTestId("media-lightbox-name").textContent).toBe(
      "Step 1 of 3 \u00b7 Opened localhost:5173/signup",
    );
    expect(within(box).getByTestId("media-lightbox-alt").textContent).toMatch(/^localhost:5173\/signup \u00b7 \d/);
    expect(within(box).getByTestId("media-lightbox-picture").getAttribute("src")).toBe(
      "http://d/build/sessions/s1/evidence/t1/step-01?v=1111111111111111&token=tok",
    );
    expect(within(box).queryByTestId("media-lightbox-open")).toBeNull(); // no address with the token leaves
    fireEvent.click(within(box).getByLabelText("Next picture"));
    fireEvent.click(within(box).getByLabelText("Next picture"));
    expect(within(box).getByTestId("media-lightbox-name").textContent).toBe(
      "Step 3 of 3 \u00b7 Clicked \u201cSave\u201d",
    );
    expect(within(box).getByTestId("media-lightbox-picture").getAttribute("src")).toContain("/t1/step-03?v=3333333333333333");
    expect(api.calls).toEqual([]); // nothing asked of Iron Jarvis but the pictures
  });

  it("sits beside the before and after pictures and keeps Show me under the newest reply", () => {
    row(reply({ kind: "pictures", screen: true, items: [], note: "", steps: THREE }));
    expect(screen.getByTestId("reply-pictures-show-me")).toBeTruthy();
    expect(screen.getByTestId("reply-steps-open").textContent).toBe("Checked in the browser: 3 steps");
  });

  it("a step with no picture is counted, not shown, and the daemon's sentence says why", () => {
    const steps = {
      count: 33,
      dropped: 30,
      note: "Pictures are kept for the first 30 steps; the 30 steps after them have none. 1 step has no picture: the browser gave none.",
      items: [STEP(1, "Opened localhost:5173"), STEP(2, "Read the page", ""), STEP(3, "Read the page")],
    };
    row(reply({ kind: "steps", screen: false, items: [], note: "", steps }));
    expect(screen.getByTestId("reply-steps-open").textContent).toBe("Checked in the browser: 33 steps");
    expect(screen.getByTestId("reply-steps-note").textContent).toBe(steps.note);
    fireEvent.click(screen.getByTestId("reply-steps-open"));
    const box = screen.getByTestId("media-lightbox");
    expect(within(box).getByTestId("media-lightbox-count").textContent).toBe("1 of 2");
    fireEvent.click(within(box).getByLabelText("Next picture"));
    expect(within(box).getByTestId("media-lightbox-name").textContent).toBe("Step 3 of 33 \u00b7 Read the page");
  });

  it("a branched copy keeps the count as a line, never a press, and says where the pictures are", () => {
    row(reply({ kind: "steps", screen: false, items: [], note: "",
                steps: { count: 3, dropped: 0, items: [], note: BRANCHED } }));
    expect(screen.queryByTestId("reply-steps-open")).toBeNull();
    expect(screen.getByTestId("reply-steps-head").textContent).toBe("Checked in the browser: 3 steps");
    expect(screen.getByTestId("reply-steps-note").textContent).toBe(BRANCHED);
  });

  it("a reply with no steps shows no line", () => {
    row(reply({ kind: "pictures", screen: true, items: [], note: "" }));
    expect(screen.queryByTestId("reply-steps")).toBeNull();
  });

  it("wraps at 390 px instead of panning sideways", () => {
    row(reply(ONLY));
    const open = screen.getByTestId("reply-steps-open");
    expect(open.className).toContain("max-w-full");
    expect(open.querySelector("span")?.className).toContain("break-words");
    expect(screen.getByTestId("reply-steps").className).toContain("min-w-0");
  });
});

describe("calm", () => {
  it("the new words are in VOCABULARY.md and in the Handbook", () => {
    const vocab = readFileSync(join(__dirname, "..", "..", "VOCABULARY.md"), "utf-8");
    expect(vocab).toContain("**Checked in the browser: 6 steps**");
    const book = readFileSync(join(__dirname, "..", "..", "docs", "HANDBOOK.md"), "utf-8").replace(/\s+/g, " ");
    expect(book).toContain("**Checked in the browser: 6 steps**");
  });
});
