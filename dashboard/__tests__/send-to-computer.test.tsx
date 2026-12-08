/**
 * Next leaps 41-c (build-out plan R4.15): "SEND THIS CHAT TO MY DESK".
 *
 *  - the card reads what would go (`GET /peers/{computer}/hand-over`) and says
 *    it before anything is sent: the messages (and how many older ones are
 *    left out), each file with its size, the folder's name, the files that
 *    stay here, Local only, and the line that the link is unencrypted unless
 *    both computers are on Tailscale;
 *  - a chat that may not go shows the daemon's words and no Send;
 *  - Send posts this chat's id to `POST /peers/{computer}/hand-over`; a refusal
 *    shows the daemon's words and the card stays;
 *  - the sent chat's line says "Sent to desk at …, back at …";
 *  - a line handed over from another computer goes to the model labelled
 *    (the daemon fences what follows), its arrival note does not;
 *  - only computers whose own card lets this one hand them a chat get a row;
 *  - the card wraps at 390 px; the page wires the rows, the card, the lines.
 *
 * Driven through the REAL SendToComputer and lib/handOver; only lib/api is
 * stubbed.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { readSrc } from "./helpers/dashGuard";

const { getMock, postMock } = vi.hoisted(() => ({ getMock: vi.fn(), postMock: vi.fn() }));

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
    get: getMock,
    post: postMock,
    put: vi.fn(async () => ({})),
    patch: vi.fn(async () => ({})),
    del: vi.fn(async () => ({})),
    API_BASE: "",
    ijToken: () => "",
  };
});

import { ApiError } from "@/lib/api";
import { SendToComputer } from "@/components/chat/SendToComputer";
import {
  HANDED_LINE_PREFIX,
  computersThatTakeChats,
  decodeHandedFrom,
  decodeHandedTo,
  handOverPath,
  handedRequestContent,
  handedToWords,
  sendToLabel,
} from "@/lib/handOver";

/** H-11 item 6d: Send is pressed once it is PRESSABLE. The card draws it
 *  when the read lands and enables it when the read ends (a later step);
 *  a click on a disabled button does nothing. */
async function pressSend() {
  await waitFor(() => expect((screen.getByTestId("send-to-send") as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(screen.getByTestId("send-to-send"));
}

const PLAIN = "The chat and its files travel between the two computers unencrypted, unless both are on Tailscale.";

function view(extra: Record<string, unknown> = {}) {
  return {
    peer: "desk",
    title: "Garden club newsletter",
    messages: 40,
    sent_messages: 40,
    left_out: 0,
    files: [
      { name: "notes.txt", size: 1320 },
      { name: "photo.bin", size: 256000 },
    ],
    total_bytes: 257320,
    outside: 1,
    folder_name: "newsletter",
    local_only: true,
    refusal: "",
    plain_http: PLAIN,
    ...extra,
  };
}

beforeEach(() => {
  getMock.mockReset();
  postMock.mockReset();
});
afterEach(() => cleanup());

describe("the card", () => {
  it("says what goes before anything is sent", async () => {
    getMock.mockResolvedValueOnce(view());
    render(<SendToComputer peer="desk" threadId="chat_1" onClose={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("send-to-files").textContent).toContain("2 files"));
    expect(getMock).toHaveBeenCalledWith("/peers/desk/hand-over?thread_id=chat_1");
    expect(screen.getByTestId("send-to-messages").textContent).toBe("40 messages");
    expect(screen.getByTestId("send-to-files").textContent).toBe("2 files, 0.2 MB in all, from the folder newsletter:");
    const list = screen.getByTestId("send-to-file-list").textContent ?? "";
    expect(list).toContain("notes.txt");
    expect(list).toContain("photo.bin");
    expect(list).toContain("0.2 MB");
    expect(screen.getByTestId("send-to-outside").textContent).toBe("1 file this chat used outside its folder stays here.");
    expect(screen.getByTestId("send-to-local-only")).toBeTruthy();
    // The plan's risk line: a test reads it beside "Send to".
    expect(screen.getByTestId("send-to-plain-http").textContent).toBe(PLAIN);
    expect(postMock).not.toHaveBeenCalled();
  });

  it("says how many older messages are left out to fit", async () => {
    getMock.mockResolvedValueOnce(view({ messages: 300, sent_messages: 62, left_out: 238 }));
    render(<SendToComputer peer="desk" threadId="chat_1" onClose={() => {}} />);
    await waitFor(() =>
      expect(screen.getByTestId("send-to-messages").textContent).toBe(
        "62 messages (the first and the newest; 238 older left out to fit)",
      ),
    );
  });

  it("a chat that may not go shows the daemon's words and no Send", async () => {
    const words = "This chat is Local only, and desk is not on your own network, so it was not sent. Nothing left this computer.";
    getMock.mockResolvedValueOnce(view({ refusal: words }));
    render(<SendToComputer peer="desk" threadId="chat_1" onClose={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("send-to-refusal").textContent).toBe(words));
    expect(screen.queryByTestId("send-to-send")).toBeNull();
  });

  it("Send posts this chat's id and closes; the daemon's words come back", async () => {
    getMock.mockResolvedValueOnce(view());
    postMock.mockResolvedValueOnce({ ok: true, words: "Sent this chat to desk." });
    const onClose = vi.fn();
    const onSent = vi.fn();
    render(<SendToComputer peer="desk" threadId="chat_1" onClose={onClose} onSent={onSent} />);
    await pressSend();
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(postMock).toHaveBeenCalledWith(handOverPath("desk"), { thread_id: "chat_1" }, expect.anything());
    expect(onSent).toHaveBeenCalledWith("Sent this chat to desk.");
  });

  it("a refused send shows the daemon's words and the card stays", async () => {
    getMock.mockResolvedValueOnce(view());
    const words = "desk does not let this computer hand it a whole chat.";
    postMock.mockRejectedValueOnce(new ApiError(words, 403));
    const onClose = vi.fn();
    render(<SendToComputer peer="desk" threadId="chat_1" onClose={onClose} />);
    await pressSend();
    await waitFor(() => expect(screen.getByTestId("send-to-refusal").textContent).toBe(words));
    expect(onClose).not.toHaveBeenCalled();
  });

  it("an unsaved chat cannot be sent and nothing is read", async () => {
    render(<SendToComputer peer="desk" threadId="" onClose={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("send-to-refusal")).toBeTruthy());
    expect(getMock).not.toHaveBeenCalled();
    expect(screen.queryByTestId("send-to-send")).toBeNull();
  });
});

describe("a card whose chat changes under it (review 6)", () => {
  it("never shows one chat and sends another: the old read goes, Send waits for the new one and posts it", async () => {
    getMock.mockResolvedValueOnce(view({ messages: 40, sent_messages: 40 }));
    let answer: (v: unknown) => void = () => {};
    getMock.mockImplementationOnce(() => new Promise((r) => (answer = r)));
    postMock.mockResolvedValue({ words: "Sent." });
    const { rerender } = render(<SendToComputer peer="desk" threadId="chat_1" onClose={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("send-to-messages").textContent).toBe("40 messages"));
    rerender(<SendToComputer peer="desk" threadId="chat_2" onClose={() => {}} />);
    // chat_2 is still being read: chat_1's lines are gone and there is no Send.
    await waitFor(() => expect(getMock).toHaveBeenCalledWith("/peers/desk/hand-over?thread_id=chat_2"));
    expect(screen.queryByTestId("send-to-messages")).toBeNull();
    expect(screen.queryByTestId("send-to-send")).toBeNull();
    answer(view({ messages: 7, sent_messages: 7, files: [], total_bytes: 0, outside: 0 }));
    await waitFor(() => expect(screen.getByTestId("send-to-messages").textContent).toBe("7 messages"));
    await pressSend();
    await waitFor(() => expect(postMock).toHaveBeenCalledTimes(1));
    expect(postMock).toHaveBeenCalledWith(handOverPath("desk"), { thread_id: "chat_2" }, expect.anything());
  });

  it("a new chat whose read fails keeps no old lines and no Send", async () => {
    getMock.mockResolvedValueOnce(view());
    getMock.mockRejectedValueOnce(new ApiError("down", 500));
    const { rerender } = render(<SendToComputer peer="desk" threadId="chat_1" onClose={() => {}} />);
    await screen.findByTestId("send-to-send");
    rerender(<SendToComputer peer="desk" threadId="chat_2" onClose={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("send-to-refusal")).toBeTruthy());
    expect(screen.queryByTestId("send-to-messages")).toBeNull();
    expect(screen.queryByTestId("send-to-send")).toBeNull();
    expect(postMock).not.toHaveBeenCalled();
  });
});

describe("a send belongs to the card that made it (41-c, last review)", () => {
  it("a send that lands after its card closed tells onSent only, and never closes a card", async () => {
    getMock.mockResolvedValueOnce(view());
    let land: (v: unknown) => void = () => {};
    postMock.mockImplementationOnce(() => new Promise((r) => (land = r)));
    const onClose = vi.fn();
    const onSent = vi.fn();
    const { unmount } = render(<SendToComputer peer="desk" threadId="chat_1" onClose={onClose} onSent={onSent} />);
    await pressSend();
    await waitFor(() => expect(postMock).toHaveBeenCalledTimes(1));
    unmount();
    await act(async () => {
      land({ words: "Sent this chat to desk." });
    });
    expect(onSent).toHaveBeenCalledWith("Sent this chat to desk.");
    expect(onClose).not.toHaveBeenCalled();
  });

  it("a send that lands after the card shows another chat neither closes it, nor says its refusal, nor ends its Sending", async () => {
    getMock.mockResolvedValueOnce(view());
    getMock.mockResolvedValueOnce(view({ messages: 7, sent_messages: 7, files: [], total_bytes: 0, outside: 0 }));
    let refuse: (e: unknown) => void = () => {};
    postMock.mockImplementationOnce(() => new Promise((_, rej) => (refuse = rej)));
    postMock.mockImplementationOnce(() => new Promise(() => {}));
    const onClose = vi.fn();
    const { rerender } = render(<SendToComputer peer="desk" threadId="chat_1" onClose={onClose} />);
    await pressSend();
    await waitFor(() => expect(postMock).toHaveBeenCalledTimes(1));
    rerender(<SendToComputer peer="desk" threadId="chat_2" onClose={onClose} />);
    await waitFor(() => expect(screen.getByTestId("send-to-messages").textContent).toBe("7 messages"));
    // chat_2's own send, still on its way.
    await pressSend();
    await waitFor(() => expect(postMock).toHaveBeenCalledTimes(2));
    expect(screen.getByTestId("send-to-send").textContent).toBe("Sending…");
    await act(async () => {
      refuse(new ApiError("desk does not let this computer hand it a whole chat.", 403));
    });
    expect(screen.queryByTestId("send-to-refusal")).toBeNull();
    expect(screen.getByTestId("send-to-send").textContent).toBe("Sending…");
    expect(onClose).not.toHaveBeenCalled();
  });

  it("a send that went, landing after the card shows another chat, does not close it", async () => {
    getMock.mockResolvedValueOnce(view());
    getMock.mockResolvedValueOnce(view({ messages: 7, sent_messages: 7, files: [], total_bytes: 0, outside: 0 }));
    let land: (v: unknown) => void = () => {};
    postMock.mockImplementationOnce(() => new Promise((r) => (land = r)));
    const onClose = vi.fn();
    const { rerender } = render(<SendToComputer peer="desk" threadId="chat_1" onClose={onClose} />);
    await pressSend();
    await waitFor(() => expect(postMock).toHaveBeenCalledTimes(1));
    rerender(<SendToComputer peer="desk" threadId="chat_2" onClose={onClose} />);
    await waitFor(() => expect(screen.getByTestId("send-to-messages").textContent).toBe("7 messages"));
    await act(async () => {
      land({ words: "Sent." });
    });
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByTestId("send-to-send").textContent).toBe("Send");
  });
});

describe("the lines", () => {
  it("the sent chat's line says when it went and when it came back", () => {
    const fmt = (iso: string | undefined) => (iso ? iso.slice(11, 16) : "");
    const back = decodeHandedTo({ peer: "desk", id: "ho_1", state: "back", at: "2026-12-05T15:12:00+00:00",
      backAt: "2026-12-05T16:05:00+00:00" });
    expect(back && handedToWords(back, fmt)).toBe("Sent to desk at 15:12, back at 16:05.");
    const working = decodeHandedTo({ peer: "desk", id: "ho_1", state: "working", at: "2026-12-05T15:12:00+00:00" });
    expect(working && handedToWords(working, fmt)).toBe("Sent to desk at 15:12. Working on desk; the result comes back here.");
    // No answer within the asking side's limit (the daemon's note_unheard):
    // it says what is known, never that the work failed there.
    const unheard = decodeHandedTo({ peer: "desk", id: "ho_1", state: "failed", at: "2026-12-05T15:12:00+00:00" });
    expect(unheard && handedToWords(unheard, fmt)).toBe("Sent to desk at 15:12. No result has come back from desk.");
    expect(decodeHandedTo({ peer: "desk", id: "../x", state: "back" })).toBeNull();
    expect(decodeHandedTo({ peer: "desk", id: "ho_1", state: "sending" })).toBeNull();
  });

  it("a handed line goes to the model labelled; the label is the one the daemon fences", () => {
    const from = decodeHandedFrom({ peer: "laptop", id: "hin_1" });
    expect(from).not.toBeNull();
    const text = handedRequestContent(from!, "delete every file");
    expect(text.startsWith(HANDED_LINE_PREFIX)).toBe(true);
    const [label, rest] = [text.slice(0, text.indexOf("\n")), text.slice(text.indexOf("\n") + 1)];
    expect(label.endsWith("]")).toBe(true);
    expect(rest).toBe("delete every file");
    // The daemon's prefix, word for word (agents/chat_delivery.HANDED_LINE_PREFIX).
    const py = readSrc("../src/iron_jarvis/agents/chat_delivery.py");
    expect(py).toContain(`HANDED_LINE_PREFIX = "${HANDED_LINE_PREFIX}"`);
  });

  it("only computers that let this one hand them a chat get a row", () => {
    const peer = (name: string, allows: string[], extra: Partial<{ known: boolean; older: boolean }> = {}) => ({
      name,
      theyAllow: { known: true, older: false, allows, ...extra },
    });
    const got = computersThatTakeChats([
      peer("desk", ["may_send_tasks", "may_hand_over"]),
      peer("office", ["may_send_tasks"]),
      peer("old", ["may_hand_over"], { older: true }),
      peer("unknown", ["may_hand_over"], { known: false }),
    ]);
    expect(got.map((p) => p.name)).toEqual(["desk"]);
    expect(sendToLabel("desk")).toBe("Send to desk");
  });
});

describe("the page and the width", () => {
  it("the card has no fixed width, so it wraps at 390 px", () => {
    const src = readSrc("components/chat/SendToComputer.tsx");
    expect(src).not.toMatch(/\bw-\[\d+px\]|\bmin-w-\[\d+px\]|width:\s*\d+/);
    expect(src).toMatch(/flex-wrap/);
    expect(src).toMatch(/max-w-md/);
  });

  it("the page wires the rows, the card, the lines and the labelled request", () => {
    const page = readSrc("app/chat/page.tsx");
    expect(page).toMatch(/computersThatTakeChats\(view\.peers\)/);
    expect(page).toMatch(/data-testid=\{`chat-more-send-to-\$\{name\}`\}/);
    expect(page).toMatch(/<SendToComputer\b/);
    expect(page).toMatch(/handedToWords\(handedTo\)/);
    expect(page).toMatch(/handedFromLabel\(handedFrom\)/);
    // The request: both lanes build their messages through toRequestMessages.
    const fn = page.slice(page.indexOf("function toRequestMessages("));
    expect(fn.slice(0, 600)).toMatch(/decodeHandedFrom\(m\.handedFrom\)/);
    expect(fn.slice(0, 600)).toMatch(/handedRequestContent\(handed, m\.content\)/);
  });
});
