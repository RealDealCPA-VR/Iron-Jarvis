/**
 * Next leaps 41-b (build-out plan R4.14): THE OTHER COMPUTER CAN ASK YOU A
 * QUESTION.
 *
 *  - a chat line's `peerQuestion` is decoded by a whitelist (its computer,
 *    ids, state, at most four one-line choices, until when it waits), so a
 *    saved chat holding anything else under the key draws no card;
 *  - the card under the question says until when the other computer waits,
 *    shows its choices and a box; a choice sends THAT choice, the box sends
 *    the person's own words, both to `POST /peers/{computer}/answer` with
 *    this chat's id and the question's id;
 *  - once answered it shows the answer and never the box again; a question
 *    that can no longer be answered (410/404) shows its words; a press that
 *    another press beat (409: answered or being sent already) only says so
 *    and never ends the question here; any other failure says so and keeps
 *    the box;
 *  - a settled answer is kept for every later save of the chat;
 *  - it wraps at 390 px (no fixed widths) and the chat page draws it only
 *    under another computer's line.
 *
 * Driven through the REAL PeerQuestion and lib/peerQuestion; only lib/api is
 * stubbed.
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
import { PeerQuestion } from "@/components/chat/PeerQuestion";
import {
  PEER_ANSWERED,
  PEER_ANSWER_FAILED,
  PEER_ANSWER_PLACEHOLDER,
  PEER_ANSWER_SEND,
  applySettledPeerQuestions,
  decodePeerQuestion,
  goneWords,
  peerAnswerPath,
  sentWords,
  waitsWords,
  type ChatPeerQuestion,
} from "@/lib/peerQuestion";

const Q: ChatPeerQuestion = {
  peer: "desk",
  id: "q0123456789abcdef",
  session: "session_abc123",
  state: "open",
  choices: ["The blue list", "The red list"],
  until: "2026-12-04T14:32:00+00:00",
};

beforeEach(() => {
  postMock.mockReset();
});
afterEach(() => cleanup());

function draw(q: ChatPeerQuestion = Q) {
  const onSettle = vi.fn();
  render(<PeerQuestion question={q} chatThreadId={() => "chat_1"} onSettle={onSettle} />);
  return onSettle;
}

describe("decode", () => {
  it("keeps only its own facts, capped", () => {
    const got = decodePeerQuestion({
      ...Q,
      choices: ["a", "a", "b", "c", "d", "e", 7, ""],
      approve: true,
      command: "run it",
    });
    expect(got).toEqual({ ...Q, choices: ["a", "b", "c", "d"] });
  });

  it("draws nothing for a line without its computer or ids", () => {
    expect(decodePeerQuestion(null)).toBeNull();
    expect(decodePeerQuestion("question")).toBeNull();
    expect(decodePeerQuestion({ ...Q, peer: "" })).toBeNull();
    expect(decodePeerQuestion({ ...Q, id: "not an id!" })).toBeNull();
    expect(decodePeerQuestion({ ...Q, session: undefined })).toBeNull();
  });

  it("reads an unknown state as open and drops a time that is not one", () => {
    const got = decodePeerQuestion({ ...Q, state: "approved", until: "soon" });
    expect(got?.state).toBe("open");
    expect(got?.until).toBeUndefined();
  });
});

describe("the card", () => {
  it("says until when the other computer waits, with its choices and a box", () => {
    draw();
    expect(screen.getByTestId("peer-question")).toHaveAttribute("data-state", "open");
    expect(screen.getByTestId("peer-question-waits").textContent).toMatch(
      /^desk waits for your answer until .+, then decides by itself\.$/,
    );
    expect(screen.getByRole("button", { name: "The blue list" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "The red list" })).toBeEnabled();
    expect(screen.getByLabelText(PEER_ANSWER_PLACEHOLDER)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: PEER_ANSWER_SEND })).toBeDisabled();
  });

  it("a choice sends that choice, then shows the answer and never the box again", async () => {
    postMock.mockResolvedValueOnce({ ok: true, state: "answered", said: sentWords("desk") });
    const onSettle = draw();
    fireEvent.click(screen.getByRole("button", { name: "The red list" }));
    await waitFor(() => expect(screen.getByTestId("peer-question")).toHaveAttribute("data-state", "answered"));
    expect(postMock).toHaveBeenCalledTimes(1);
    expect(postMock).toHaveBeenCalledWith(peerAnswerPath("desk"), {
      thread_id: "chat_1",
      question_id: Q.id,
      text: "The red list",
    });
    expect(screen.getByTestId("peer-question")).toHaveTextContent(`${PEER_ANSWERED} The red list`);
    expect(screen.getByTestId("peer-question")).toHaveTextContent(sentWords("desk"));
    expect(screen.queryByTestId("peer-question-box")).toBeNull();
    expect(onSettle).toHaveBeenCalledWith({ ...Q, state: "answered", answer: "The red list" });
  });

  it("the box sends the person's own words", async () => {
    postMock.mockResolvedValueOnce({ ok: true, state: "answered", said: sentWords("desk") });
    draw();
    fireEvent.change(screen.getByLabelText(PEER_ANSWER_PLACEHOLDER), {
      target: { value: "  Use the blue one from March  " },
    });
    fireEvent.click(screen.getByRole("button", { name: PEER_ANSWER_SEND }));
    await waitFor(() => expect(postMock).toHaveBeenCalledTimes(1));
    expect(postMock.mock.calls[0][1]).toEqual({
      thread_id: "chat_1",
      question_id: Q.id,
      text: "Use the blue one from March",
    });
    await waitFor(() => expect(screen.getByTestId("peer-question-answer")).toHaveTextContent("Use the blue one from March"));
  });

  it.each([
    [410, goneWords("desk")],
    [404, "That question is not in this chat."],
  ])("a question that can no longer be answered (%i) shows its words", async (status, words) => {
    postMock.mockRejectedValueOnce(new ApiError(words, status));
    const onSettle = draw();
    fireEvent.click(screen.getByRole("button", { name: "The blue list" }));
    await waitFor(() => expect(screen.getByTestId("peer-question")).toHaveAttribute("data-state", "gone"));
    expect(screen.getByTestId("peer-question")).toHaveTextContent(words);
    expect(onSettle).toHaveBeenCalledWith({ ...Q, state: "gone", words });
  });

  // The daemon's words for a press another press beat (peers/ask_back).
  it.each([
    ["That question already has an answer."],
    ["That answer is being sent already."],
  ])("a press another press beat (409: %s) says so and never ends the question", async (words) => {
    postMock.mockRejectedValueOnce(new ApiError(words, 409));
    const onSettle = draw();
    fireEvent.click(screen.getByRole("button", { name: "The blue list" }));
    await waitFor(() => expect(screen.getByTestId("peer-question-note")).toHaveTextContent(words));
    expect(screen.getByTestId("peer-question")).toHaveAttribute("data-state", "open");
    expect(onSettle).not.toHaveBeenCalled();
    expect(screen.queryByTestId("peer-question-error")).toBeNull();
  });

  it("any other failure says so and keeps the box", async () => {
    postMock.mockRejectedValueOnce(new ApiError("Traceback (most recent call last)", 500));
    const onSettle = draw();
    fireEvent.click(screen.getByRole("button", { name: "The blue list" }));
    await waitFor(() => expect(screen.getByTestId("peer-question-error")).toHaveTextContent(PEER_ANSWER_FAILED));
    expect(screen.getByTestId("peer-question")).toHaveAttribute("data-state", "open");
    expect(screen.getByTestId("peer-question-box")).toBeEnabled();
    expect(onSettle).not.toHaveBeenCalled();
  });

  it("the route's own words for an answer that did not arrive are shown", async () => {
    const words = "The answer did not reach desk: it could not be reached. Try again.";
    postMock.mockRejectedValueOnce(new ApiError(words, 502));
    draw();
    fireEvent.click(screen.getByRole("button", { name: "The blue list" }));
    await waitFor(() => expect(screen.getByTestId("peer-question-error")).toHaveTextContent(words));
  });

  it("an answered question reopens as its answer", () => {
    draw({ ...Q, state: "answered", answer: "The blue list" });
    expect(screen.getByTestId("peer-question")).toHaveTextContent(`${PEER_ANSWERED} The blue list`);
    expect(screen.queryByTestId("peer-question-box")).toBeNull();
  });

  it("says it waits up to 30 minutes when it gave no time", () => {
    expect(waitsWords("desk", undefined, (s) => s)).toBe(
      "desk waits up to 30 minutes for your answer, then decides by itself.",
    );
  });
});

describe("kept", () => {
  it("an answer given here is kept for every later save of the chat", () => {
    const msgs = [
      { role: "assistant", content: "Which list?", peerQuestion: Q },
      { role: "user", content: "hello" },
    ];
    const done: ChatPeerQuestion = { ...Q, state: "answered", answer: "The blue list" };
    const out = applySettledPeerQuestions(msgs, new Map([[Q.id, done]]));
    expect(out[0].peerQuestion).toEqual(done);
    expect(out[1]).toBe(msgs[1]);
    expect(applySettledPeerQuestions(msgs, new Map())).toBe(msgs);
  });
});

describe("the page and the width", () => {
  it("the card has no fixed width, so it wraps at 390 px", () => {
    const src = readSrc("components/chat/PeerQuestion.tsx");
    expect(src).not.toMatch(/\bw-\[\d+px\]|\bmin-w-\[\d+px\]|width:\s*\d+/);
    expect(src).toMatch(/flex-wrap/);
  });

  it("the chat page draws it only under another computer's line, and keeps its answer", () => {
    const page = readSrc("app/chat/page.tsx");
    // The one guard: an assistant line from another computer, nothing else.
    expect(page).toMatch(
      /const peerQuestion = m\.role === "assistant" && m\.panelWho \? decodePeerQuestion\(m\.peerQuestion\) : null;/,
    );
    expect(page.match(/decodePeerQuestion\(m\.peerQuestion\)/g)).toHaveLength(1);
    // Another computer's line RETURNS in its own branch (`if (m.panelWho)`),
    // so the card is drawn inside that branch, or it is never drawn at all:
    // once, between the branch's start and the next branch.
    // (readSrc normalizes line endings, so "\n" holds on CRLF checkouts.)
    const start = page.indexOf("  if (m.panelWho)\n    return (");
    expect(start).toBeGreaterThan(-1);
    const end = page.indexOf("\n  if (", start + 10);
    expect(end).toBeGreaterThan(start);
    const card = page.indexOf("<PeerQuestion");
    expect(card).toBeGreaterThan(start);
    expect(card).toBeLessThan(end);
    expect(page.match(/<PeerQuestion\b/g)).toHaveLength(1);
    expect(page).toMatch(/applySettledPeerQuestions\(/);
    expect(page).toMatch(/<PeerQuestion\b/);
  });
});
