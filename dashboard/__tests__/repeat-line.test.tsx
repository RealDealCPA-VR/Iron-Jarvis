/**
 * Next leaps 19-c (build-out plan R5.10, idea 19): NOTICED AT THE MOMENT.
 *
 *  - the reply's `repeat_line` is decoded by a whitelist (the line's id, how
 *    many times, and once answered here its state and note) in the stream
 *    hook and on the chat page, for BOTH lanes, saved on the message with
 *    its answer, and kept by every later save;
 *  - the line says "This is the third time you've done this. I can draft a
 *    skill for this in tonight's review." (never "will be waiting"), with two
 *    quiet answers, Not for this and Stop noticing repeats, each pressing the
 *    daemon's own route; answered somewhere else, the line's own sentence;
 *  - it wraps at 390 px (no fixed widths, every run of words may break).
 *
 * Driven through the REAL RepeatLine and the stream hook's decode; only
 * lib/api is stubbed.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { readSrc } from "./helpers/dashGuard";

const { postMock } = vi.hoisted(() => ({ postMock: vi.fn() }));

vi.mock("@/lib/api", () => {
  class MockApiError extends Error {
    status: number;
    constructor(message: string, status: number) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    ApiError: MockApiError,
    get: vi.fn(async () => ({})),
    post: postMock,
    put: vi.fn(async () => ({})),
    patch: vi.fn(async () => ({})),
    del: vi.fn(async () => ({})),
    API_BASE: "",
    ijToken: () => "",
  };
});

import { ApiError } from "@/lib/api";
import { RepeatLine } from "@/components/chat/RepeatLine";
import { sseEventFrom } from "@/lib/useChatStream";
import {
  REPEAT_LINE_AFTER_NO,
  REPEAT_LINE_AFTER_STOP,
  REPEAT_LINE_GONE,
  REPEAT_LINE_NOT_FOR_THIS,
  REPEAT_LINE_STOP,
  applySettledRepeatLines,
  decodeRepeatLine,
  repeatLineWords,
} from "@/lib/repeatLine";

const ID = "rpt_0123456789ab";
const LINE = { id: ID, times: 3 };

beforeEach(() => {
  postMock.mockReset();
  postMock.mockResolvedValue({});
});

afterEach(() => cleanup());

describe("the reply's repeat_line (both lanes)", () => {
  it("is decoded by a whitelist", () => {
    expect(decodeRepeatLine(LINE)).toEqual(LINE);
    expect(decodeRepeatLine({ ...LINE, state: "no", note: "OK." })).toEqual({ ...LINE, state: "no", note: "OK." });
    expect(decodeRepeatLine({ ...LINE, state: "maybe", note: "x" })).toEqual(LINE);
    expect(decodeRepeatLine({ ...LINE, extra: "<b>" })).toEqual(LINE);
    for (const bad of [
      null,
      "rpt_0123456789ab",
      [LINE],
      { ...LINE, id: "prop_0123456789ab" },
      { ...LINE, id: "rpt_01234" },
      { ...LINE, times: 2 },
      { ...LINE, times: "3" },
      { ...LINE, times: 3.5 },
      { ...LINE, times: 201 },
    ]) {
      expect(decodeRepeatLine(bad)).toBeNull();
    }
  });

  it("the stream hook keeps it only in its own shape", () => {
    const done = sseEventFrom("done", { reply: "Hi", repeat_line: LINE }) as { repeat_line?: unknown };
    expect(done.repeat_line).toEqual(LINE);
    const junk = sseEventFrom("done", { reply: "Hi", repeat_line: { ...LINE, times: 1 } }) as object;
    expect("repeat_line" in junk).toBe(false);
    expect("repeat_line" in (sseEventFrom("done", { reply: "Hi", repeat_line: null }) as object)).toBe(false);
  });

  it("the chat page decodes it from BOTH lanes, saves it on the message with its answer, and draws it", () => {
    const page = readSrc("app/chat/page.tsx");
    expect(page).toContain("decodeRepeatLine(res.repeat_line)");
    expect(page).toContain("(streamRes as unknown as { repeatLine?: unknown }).repeatLine");
    expect(page).toContain("...(repeatLineStream ? { repeatLine: repeatLineStream } : {})");
    expect(page).toContain("...(repeatLinePost ? { repeatLine: repeatLinePost } : {})");
    expect(page).toContain("const repeatLine = decodeRepeatLine(m.repeatLine);");
    expect(page).toContain("onSettle={(next) => h.settleRepeatLine(i, next)}");
    expect(page).toContain("msgs = applySettledRepeatLines(msgs, settledRepeatLinesRef.current);");
    const hook = readSrc("lib/useChatStream.ts");
    expect(hook).toContain("...(ev.repeat_line ? { repeatLine: ev.repeat_line } : {})");
  });

  it("an answer given in this window is kept by every later save", () => {
    const msgs = [{ role: "assistant", repeatLine: LINE }, { role: "user" }];
    expect(applySettledRepeatLines(msgs, new Map())).toBe(msgs);
    const done = { ...LINE, state: "no" as const, note: REPEAT_LINE_AFTER_NO };
    const out = applySettledRepeatLines(msgs, new Map([[ID, done]]));
    expect(out[0].repeatLine).toEqual(done);
    expect(applySettledRepeatLines(out, new Map([[ID, done]]))).toBe(out);
  });
});

describe("the line under the reply", () => {
  it("says the third time and what tonight's review can do, with two quiet answers, and takes no focus", () => {
    render(<RepeatLine line={LINE} />);
    const line = screen.getByTestId("repeat-line");
    expect(line.getAttribute("data-state")).toBe("open");
    expect(line.className).toContain("text-[11px]");
    expect(screen.getByTestId("repeat-line-words").textContent).toBe(
      "This is the third time you've done this. I can draft a skill for this in tonight's review.",
    );
    expect(screen.getByTestId("repeat-line-no").textContent).toBe(REPEAT_LINE_NOT_FOR_THIS);
    expect(screen.getByTestId("repeat-line-stop").textContent).toBe(REPEAT_LINE_STOP);
    expect(line.textContent?.toLowerCase()).not.toContain("will be waiting");
    expect(document.activeElement).toBe(document.body);
  });

  it("counts on from the fourth time", () => {
    expect(repeatLineWords(4)).toBe("You've done this 4 times now. I can draft a skill for this in tonight's review.");
  });

  it("Not for this presses its own route and keeps the route's note", async () => {
    const note = "OK. Iron Jarvis won't draft a skill for this.";
    postMock.mockResolvedValueOnce({ ok: true, note, dismissed: 0 });
    const settle = vi.fn();
    render(<RepeatLine line={LINE} onSettle={settle} />);
    fireEvent.click(screen.getByTestId("repeat-line-no"));
    await waitFor(() => expect(settle).toHaveBeenCalledWith({ ...LINE, state: "no", note }));
    expect(postMock).toHaveBeenCalledWith(`/repeats/${ID}/not-for-this`, {});
    expect(screen.getByTestId("repeat-line-answered").textContent).toBe(note);
  });

  it("Stop noticing repeats turns the setting off through its route", async () => {
    postMock.mockResolvedValueOnce({ ok: true, note: REPEAT_LINE_AFTER_STOP, action_id: "act_1" });
    const settle = vi.fn();
    render(<RepeatLine line={LINE} onSettle={settle} />);
    fireEvent.click(screen.getByTestId("repeat-line-stop"));
    await waitFor(() => expect(settle).toHaveBeenCalledWith({ ...LINE, state: "stop", note: REPEAT_LINE_AFTER_STOP }));
    expect(postMock).toHaveBeenCalledWith("/repeats/stop", {});
  });

  it.each([
    [409, "That was already answered, so nothing changed."],
    [404, "There is no such line."],
  ])("answered somewhere else (%i): the line's own sentence, stored", async (status, raw) => {
    postMock.mockRejectedValueOnce(new ApiError(raw, status));
    const settle = vi.fn();
    render(<RepeatLine line={LINE} onSettle={settle} />);
    fireEvent.click(screen.getByTestId("repeat-line-no"));
    await waitFor(() => expect(screen.getByTestId("repeat-line").getAttribute("data-state")).toBe("gone"));
    expect(screen.getByTestId("repeat-line-answered").textContent).toBe(REPEAT_LINE_GONE);
    expect(settle).toHaveBeenCalledWith({ ...LINE, state: "gone", note: REPEAT_LINE_GONE });
  });

  it("a refusal keeps the line open with the route's words", async () => {
    postMock.mockRejectedValueOnce(new ApiError("That setting could not be changed.", 400));
    const settle = vi.fn();
    render(<RepeatLine line={LINE} onSettle={settle} />);
    fireEvent.click(screen.getByTestId("repeat-line-stop"));
    await waitFor(() =>
      expect(screen.getByTestId("repeat-line-error").textContent).toBe("That setting could not be changed."),
    );
    expect(settle).not.toHaveBeenCalled();
    expect(screen.getByTestId("repeat-line").getAttribute("data-state")).toBe("open");
  });

  it("a reopened chat shows the answer, never the question", () => {
    render(<RepeatLine line={{ ...LINE, state: "no", note: REPEAT_LINE_AFTER_NO }} />);
    expect(screen.queryByTestId("repeat-line-no")).toBeNull();
    expect(screen.getByTestId("repeat-line-answered").textContent).toBe(REPEAT_LINE_AFTER_NO);
  });

  it("wraps at 390 px: no fixed width, and every run of words may break", () => {
    const src = readSrc("components/chat/RepeatLine.tsx");
    expect(src).not.toMatch(/\bw-\[\d+px\]|\bmin-w-\[\d+px\]|whitespace-nowrap/);
    expect(src).toContain("flex-wrap");
    expect(src).toContain("min-w-0 break-words");
  });
});
