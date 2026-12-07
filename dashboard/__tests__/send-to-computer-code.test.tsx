/**
 * Next leaps 41-d (build-out plan R5.34): SEND A CODING SESSION.
 *
 *  - the card (41-c's SendToComputer, `kind="code"`) says what goes before
 *    anything is sent: the branch with its commits, the uncommitted changes,
 *    the hand-off note, the size, Local only and the unencrypted-link line;
 *    never the chat's message and file lines;
 *  - a session that may not go (not a git repository) shows the daemon's
 *    words and no Send;
 *  - Send posts the session's id;
 *  - Chat › Code's and Build › Code's ⋯ menus have one row per computer
 *    that takes hand-overs, not pressable while a reply runs, and the card
 *    is kept with the session it was opened in;
 *  - a session of an outside coding tool says on the card, before Send,
 *    that it carries on in Chat › Code there.
 *
 * Driven through the REAL SendToComputer and lib/handOver; only lib/api is
 * stubbed.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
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

import { SendToComputer } from "@/components/chat/SendToComputer";
import {
  CODE_CARRIES_ON,
  CODE_HANDOFF_LINE,
  LOCAL_ONLY_LINE,
  codeCardTitle,
  codeLine,
  decodeView,
  handOverPath,
} from "@/lib/handOver";

const PLAIN = "The chat and its files travel between the two computers unencrypted, unless both are on Tailscale.";
const NOT_A_REPO =
  "This coding session's folder is not in a git repository, so its work cannot be sent as a branch. Nothing was sent.";

function view(extra: Record<string, unknown> = {}) {
  return {
    peer: "desk",
    title: "Seed swap signup page",
    messages: 2,
    sent_messages: 2,
    left_out: 0,
    files: [
      { name: "session.bundle", size: 4000 },
      { name: "changes.patch", size: 900 },
    ],
    total_bytes: 4900,
    outside: 0,
    folder_name: "seed-swap",
    local_only: false,
    refusal: "",
    plain_http: PLAIN,
    code: { branch: "main", commits: 3, changes: 4, handoff: true },
    ...extra,
  };
}

beforeEach(() => {
  getMock.mockReset();
  postMock.mockReset();
});
afterEach(() => cleanup());

describe("the card for a coding session", () => {
  it("says the branch, the changes and the note before anything is sent", async () => {
    getMock.mockResolvedValueOnce(view());
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={() => {}} />);
    await waitFor(() =>
      expect(screen.getByTestId("send-to-code-branch").textContent).toBe(
        "The branch main with 3 commits, and 4 uncommitted changes.",
      ),
    );
    expect(screen.getByRole("dialog").getAttribute("aria-label")).toBe(codeCardTitle("desk"));
    expect(screen.getByText(codeCardTitle("desk"))).toBeTruthy();
    expect(screen.getByTestId("send-to-code").textContent).toContain("A note of what was done so far");
    expect(screen.getByTestId("send-to-code-size").textContent).toBe("under 0.1 MB in all.");
    expect(screen.getByText(CODE_CARRIES_ON)).toBeTruthy();
    expect(screen.getByTestId("send-to-plain-http").textContent).toBe(PLAIN);
    // Never the chat's lines, never the engine's file names.
    expect(screen.queryByTestId("send-to-messages")).toBeNull();
    expect(screen.queryByTestId("send-to-file-list")).toBeNull();
    expect(screen.getByRole("dialog").textContent).not.toContain("bundle");
    expect(postMock).not.toHaveBeenCalled();
  });

  it("a session that is not in a git repository shows the daemon's words and no Send", async () => {
    getMock.mockResolvedValueOnce(view({ refusal: NOT_A_REPO, code: null, files: [], total_bytes: 0 }));
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("send-to-refusal").textContent).toBe(NOT_A_REPO));
    expect(screen.queryByTestId("send-to-send")).toBeNull();
    expect(screen.getByRole("dialog").getAttribute("aria-label")).toBe(codeCardTitle("desk"));
  });

  it("Send posts the session's id and the daemon's words come back", async () => {
    getMock.mockResolvedValueOnce(view());
    const words = "Sent this coding session to desk. It carries on there by itself, on its own branch, and the result comes back here.";
    postMock.mockResolvedValueOnce({ ok: true, words });
    const onSent = vi.fn();
    const onClose = vi.fn();
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={onClose} onSent={onSent} />);
    fireEvent.click(await screen.findByTestId("send-to-send"));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(postMock).toHaveBeenCalledWith(handOverPath("desk"), { thread_id: "chat_s1" }, expect.anything());
    expect(onSent).toHaveBeenCalledWith(words);
  });

  it("the words follow the counts", () => {
    expect(codeLine({ branch: "", commits: 1, changes: 0, handoff: false, toolNote: "", filterNote: "", repoNote: "" })).toBe(
      "The branch with 1 commit, and no uncommitted changes.",
    );
    expect(codeLine({ branch: "fix", commits: 2, changes: 1, handoff: false, toolNote: "", filterNote: "", repoNote: "" })).toBe(
      "The branch fix with 2 commits, and 1 uncommitted change.",
    );
    expect(decodeView(view({ code: { branch: 7, commits: -1, changes: "x" } }), "desk")?.code).toEqual({
      branch: "",
      commits: 0,
      changes: 0,
      handoff: false,
      toolNote: "",
      filterNote: "",
      repoNote: "",
    });
    expect(decodeView(view({ code: undefined }), "desk")?.code).toBeNull();
  });

  it("a session of an outside coding tool says where it carries on, before Send", async () => {
    const note =
      "There it carries on in Chat › Code with Iron Jarvis itself, not in Codex, because a task from another computer may only use what Iron Jarvis lets it use.";
    getMock.mockResolvedValueOnce(
      view({ code: { branch: "main", commits: 3, changes: 4, handoff: true, tool_note: note } }),
    );
    render(<SendToComputer kind="code" peer="desk" threadId="app_s1" onClose={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("send-to-code-tool").textContent).toBe(note));
    expect(postMock).not.toHaveBeenCalled();
  });

  it("Iron Jarvis's own session has no tool line", async () => {
    getMock.mockResolvedValueOnce(view());
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={() => {}} />);
    await screen.findByTestId("send-to-code-branch");
    expect(screen.queryByTestId("send-to-code-tool")).toBeNull();
    expect(screen.queryByTestId("send-to-code-filter")).toBeNull();
  });

  it("files git keeps through a filter are named, before Send", async () => {
    const note =
      "2 files in this session's folder are kept outside git by large file storage. Only git's small stand-ins for them travel, not the files. 1 file in this session's folder goes through a git filter. It travels as git stores it, which can be the whole file.";
    getMock.mockResolvedValueOnce(
      view({ code: { branch: "main", commits: 1, changes: 1, handoff: false, tool_note: "", filter_note: note } }),
    );
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("send-to-code-filter").textContent).toBe(note));
    expect(postMock).not.toHaveBeenCalled();
  });

  it("a session in a subfolder says the whole repository goes, before Send", async () => {
    const note =
      "The whole of the repository shop goes with it, every file committed in it in every folder and their history, not only this session's folder site. Only the uncommitted changes are limited to site.";
    getMock.mockResolvedValueOnce(
      view({ code: { branch: "main", commits: 2, changes: 1, handoff: false, tool_note: "", filter_note: "", repo_note: note } }),
    );
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("send-to-code-repo").textContent).toBe(note));
    expect(postMock).not.toHaveBeenCalled();
  });

  it("a session at the repository's top has no whole-repository line", async () => {
    getMock.mockResolvedValueOnce(view());
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={() => {}} />);
    await screen.findByTestId("send-to-code-branch");
    expect(screen.queryByTestId("send-to-code-repo")).toBeNull();
  });

  // H-10: the Local only line had no test (63 passed with it cut).
  it("a Local only session says so, before Send", async () => {
    getMock.mockResolvedValueOnce(view({ local_only: true }));
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("send-to-local-only").textContent).toBe(LOCAL_ONLY_LINE));
    expect(postMock).not.toHaveBeenCalled();
  });

  it("a session that is not Local only has no Local only line", async () => {
    getMock.mockResolvedValueOnce(view());
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={() => {}} />);
    await screen.findByTestId("send-to-code-branch");
    expect(screen.queryByTestId("send-to-local-only")).toBeNull();
  });

  // H-10: every line the card can show, in its order, word for word: a line
  // cut from the card is a red test.
  it("shows every line a coding session's card can show, in order", async () => {
    const repo =
      "The whole of the repository shop goes with it, every file committed in it in every folder and their history, not only this session's folder site. Only the uncommitted changes are limited to site.";
    const filter =
      "1 file in this session's folder is kept outside git by large file storage. Only git's small stand-in for it travels, not the file. 2 files in this session's folder go through a git filter. They travel as git stores them, which can be the whole files.";
    const tool =
      "There it carries on in Chat › Code with Iron Jarvis itself, not in Codex, because a task from another computer may only use what Iron Jarvis lets it use.";
    getMock.mockResolvedValueOnce(
      view({
        local_only: true,
        total_bytes: (5 * 1024 * 1024) / 2,
        code: { branch: "fix-dates", commits: 3, changes: 2, handoff: true, repo_note: repo, filter_note: filter, tool_note: tool },
      }),
    );
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={() => {}} />);
    const card = await screen.findByTestId("send-to-code");
    const lines = Array.from(card.querySelectorAll("p")).map((p) => p.textContent);
    expect(lines).toEqual([
      "The branch fix-dates with 3 commits, and 2 uncommitted changes.",
      CODE_HANDOFF_LINE,
      repo,
      filter,
      tool,
      "2.5 MB in all.",
      LOCAL_ONLY_LINE,
      CODE_CARRIES_ON,
      PLAIN,
    ]);
    expect(postMock).not.toHaveBeenCalled();
  });

  it("wraps at 390 px (no fixed width)", async () => {
    getMock.mockResolvedValueOnce(view());
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={() => {}} />);
    const card = await screen.findByTestId("send-to-computer");
    expect(card.className).toContain("w-full");
    expect(card.className).toContain("min-w-0");
    expect(card.className).not.toMatch(/\bw-\[\d+px\]/);
    expect(screen.getByTestId("send-to-code-branch").className).toContain("break-words");
  });
});

describe("Chat › Code's ⋯ menu", () => {
  it("has one row per computer that takes hand-overs, not while a reply runs, and keeps the card with its session", () => {
    const src = readSrc("components/harness/HarnessSession.tsx").replace(/\r\n/g, "\n");
    expect(src).toContain("computersThatTakeChats(decodePeers(raw).peers)");
    expect(src).toMatch(/data-testid=\{`harness-send-to-\$\{name\}`\}[\s\S]{0,200}disabled=\{view\.running\}/);
    expect(src).toContain("setSendTo({ peer: name, threadId })");
    expect(src).toContain("sendTo && sendTo.threadId === threadId ?");
    expect(src).toMatch(/<SendToComputer\s+kind="code"/);
    expect(src).toContain("sentWords.threadId === threadId");
  });
});

describe("Build › Code's ⋯ menu", () => {
  it("has one row per computer that takes hand-overs, not while a reply runs, and keeps the card with its session", () => {
    const src = readSrc("components/buildCode/BuildCodeView.tsx").replace(/\r\n/g, "\n");
    expect(src).toContain("computersThatTakeChats(decodePeers(raw).peers)");
    expect(src).toMatch(/data-testid=\{`code-send-to-\$\{name\}`\}[\s\S]{0,200}disabled=\{running\}/);
    expect(src).toContain("setSendTo({ peer: name, sessionId: session.id })");
    expect(src).toContain("sendTo && sendTo.sessionId === session.id ?");
    expect(src).toMatch(/<SendToComputer\s+kind="code"/);
    expect(src).toContain("sentWords.sessionId === session.id");
  });
});
