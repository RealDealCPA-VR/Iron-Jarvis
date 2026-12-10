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
 *    that it carries on in Chat › Code there;
 *  - H-11 (the owner: "Yes, name them"): the card names the uncommitted
 *    changes (the first 8, "new" / "deleted", "and N more", "Show all"), a
 *    long path shortened in the middle, the submodules that stay, and Send
 *    posts the card's mark; the chat's ask card shows the same names, read
 *    by its id. H-11 item 6a: the card's fixed lines are asserted as their
 *    literal words, never as the constant the card itself renders.
 *
 * Driven through the REAL SendToComputer and lib/handOver; only lib/api is
 * stubbed.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { readSrc } from "./helpers/dashGuard";

const { getMock, postMock } = vi.hoisted(() => ({ getMock: vi.fn(), postMock: vi.fn() }));

vi.mock("@/lib/api", async (orig) => {
  // The real module under the stubs: the chat's ApprovalCard (rendered
  // below) reaches more of it than the Send card does.
  const real = await orig<typeof import("@/lib/api")>();
  class MockApiError extends Error {
    status: number;
    constructor(message: string, status: number) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    ...real,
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
import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { AskCodeNames, SendToComputer } from "@/components/chat/SendToComputer";
import { useChatStream } from "@/lib/useChatStream";
import {
  CODE_CARRIES_ON,
  CODE_HANDOFF_LINE,
  LOCAL_ONLY_LINE,
  askNamesPath,
  codeCardTitle,
  codeLine,
  decodeView,
  handOverPath,
  shortPath,
} from "@/lib/handOver";

// H-11 item 6a: the card's fixed lines, word for word. Asserting the
// constant the card renders would pass with any words in it.
const LOCAL_ONLY_WORDS = "This chat is Local only: it stays on computers on your own network.";
const HANDOFF_WORDS = "A note of what was done so far, written from Iron Jarvis's own record.";
const CARRIES_ON_WORDS =
  "It carries on there by itself, as a coding session on its own branch with your uncommitted changes in place. The result comes back into this session.";
const NO_CODE_NAMES = { files: [], more: 0, submoduleNote: "", seen: "" };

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
    expect(screen.getByText(CARRIES_ON_WORDS)).toBeTruthy();
    expect(screen.getByText(HANDOFF_WORDS)).toBeTruthy();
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
    // H-11 item 6d: wait for Send to be PRESSABLE (the read's end clears
    // `reading` after the view is drawn), never only for it to be there.
    await waitFor(() => expect((screen.getByTestId("send-to-send") as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByTestId("send-to-send"));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(postMock).toHaveBeenCalledWith(handOverPath("desk"), { thread_id: "chat_s1" }, expect.anything());
    expect(onSent).toHaveBeenCalledWith(words);
  });

  it("the words follow the counts", () => {
    expect(codeLine({ branch: "", commits: 1, changes: 0, handoff: false, toolNote: "", filterNote: "", repoNote: "", ...NO_CODE_NAMES })).toBe(
      "The branch with 1 commit, and no uncommitted changes.",
    );
    expect(codeLine({ branch: "fix", commits: 2, changes: 1, handoff: false, toolNote: "", filterNote: "", repoNote: "", ...NO_CODE_NAMES })).toBe(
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
      ...NO_CODE_NAMES,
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
    await waitFor(() => expect(screen.getByTestId("send-to-local-only").textContent).toBe(LOCAL_ONLY_WORDS));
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
      HANDOFF_WORDS,
      repo,
      filter,
      tool,
      "2.5 MB in all.",
      LOCAL_ONLY_WORDS,
      CARRIES_ON_WORDS,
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

describe("H-11: the card names the uncommitted changes", () => {
  const files = [
    { path: "home.html", how: "" },
    { path: "NOTES.md", how: "new" },
    { path: "old.txt", how: "deleted" },
    ...Array.from({ length: 7 }, (_, i) => ({ path: `src/part${i}.ts`, how: "" })),
  ];

  it("keeps the fixed lines' words", () => {
    expect(LOCAL_ONLY_LINE).toBe(LOCAL_ONLY_WORDS);
    expect(CODE_HANDOFF_LINE).toBe(HANDOFF_WORDS);
    expect(CODE_CARRIES_ON).toBe(CARRIES_ON_WORDS);
  });

  it("names the first 8, marks new and deleted, counts the rest, and Show all shows them", async () => {
    getMock.mockResolvedValueOnce(view({ code: { branch: "main", commits: 3, changes: 10, handoff: false, files, more: 0 } }));
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={() => {}} />);
    const list = await screen.findByTestId("send-to-code-files");
    const rows = () => Array.from(screen.getByTestId("send-to-code-files").querySelectorAll("li")).map((li) => li.textContent);
    expect(rows()).toEqual([
      "home.html",
      "NOTES.mdnew",
      "old.txtdeleted",
      "src/part0.ts",
      "src/part1.ts",
      "src/part2.ts",
      "src/part3.ts",
      "src/part4.ts",
    ]);
    expect(list.className).toContain("min-w-0");
    expect(screen.getByTestId("send-to-code-more").textContent).toBe("and 2 moreShow all");
    fireEvent.click(screen.getByTestId("send-to-code-show-all"));
    await waitFor(() => expect(rows()).toHaveLength(10));
    expect(rows()[9]).toBe("src/part6.ts");
    expect(screen.getByTestId("send-to-code-more").textContent).toBe("Show fewer");
    expect(postMock).not.toHaveBeenCalled();
  });

  it("counts what the daemon did not list", async () => {
    getMock.mockResolvedValueOnce(
      view({ code: { branch: "main", commits: 1, changes: 503, handoff: false, files: files.slice(0, 3), more: 500 } }),
    );
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("send-to-code-more").textContent).toBe("and 500 more"));
    expect(screen.queryByTestId("send-to-code-show-all")).toBeNull();
  });

  // jsdom lays nothing out: this holds the shortening, the title and the
  // class that lets a name break anywhere, never a measured width at 390 px.
  it("shortens a long path in the middle, keeps it whole in its title, and lets it break anywhere", async () => {
    const long = "packages/website/src/components/marketing/landing/sections/HeroBannerWithNewsletter.tsx";
    getMock.mockResolvedValueOnce(view({ code: { branch: "main", commits: 1, changes: 1, handoff: false, files: [{ path: long, how: "new" }] } }));
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={() => {}} />);
    const list = await screen.findByTestId("send-to-code-files");
    const li = list.querySelector("li") as HTMLLIElement;
    expect(li.getAttribute("title")).toBe(long);
    const shown = li.querySelector("span")?.textContent ?? "";
    expect(shown).toBe(shortPath(long));
    expect(shown.length).toBe(48);
    expect(shown).toContain("…");
    expect(shown.endsWith("HeroBannerWithNewsletter.tsx")).toBe(true);
    expect(shown.startsWith("packages/website/")).toBe(true);
    expect(li.querySelector("span")?.className).toContain("break-all");
    expect(shortPath("a/b.txt")).toBe("a/b.txt");
  });

  it("names the submodules that stay on this computer", async () => {
    const note =
      "The repository inside this session's folder at lib (a submodule) does not go: its files and their changes stay on this computer.";
    getMock.mockResolvedValueOnce(view({ code: { branch: "main", commits: 1, changes: 0, handoff: false, submodule_note: note } }));
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("send-to-code-submodule").textContent).toBe(note));
  });

  it("Send posts the card's mark, so only what it named goes", async () => {
    getMock.mockResolvedValueOnce(view({ code: { branch: "main", commits: 1, changes: 1, handoff: false, files: files.slice(0, 1), seen: "a1b2c3" } }));
    postMock.mockResolvedValueOnce({ ok: true, words: "Sent." });
    const onClose = vi.fn();
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={onClose} />);
    await waitFor(() => expect((screen.getByTestId("send-to-send") as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByTestId("send-to-send"));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(postMock).toHaveBeenCalledWith(handOverPath("desk"), { thread_id: "chat_s1", seen: "a1b2c3" }, expect.anything());
  });

  // H-11 review: the refusal said "Look at the card again", but the card kept
  // its old list and its old mark, so every press was refused the same way.
  it("a Send refused because the session changed reads it again: the new file is named and the next Send goes", async () => {
    const changed =
      "This coding session's branch or its list of uncommitted changes changed after the card was read, so nothing was sent. Look at the card again, then send it.";
    getMock.mockResolvedValueOnce(
      view({ code: { branch: "main", commits: 1, changes: 1, handoff: false, files: [{ path: "home.html", how: "" }], seen: "mark-1" } }),
    );
    getMock.mockResolvedValueOnce(
      view({
        code: {
          branch: "main",
          commits: 1,
          changes: 2,
          handoff: false,
          files: [
            { path: "home.html", how: "" },
            { path: "later.txt", how: "new" },
          ],
          seen: "mark-2",
        },
      }),
    );
    postMock.mockRejectedValueOnce(new ApiError(changed, 409));
    postMock.mockResolvedValueOnce({ ok: true, words: "Sent." });
    const onClose = vi.fn();
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={onClose} />);
    const pressable = () => (screen.getByTestId("send-to-send") as HTMLButtonElement).disabled === false;
    await waitFor(() => expect(pressable()).toBe(true));
    fireEvent.click(screen.getByTestId("send-to-send"));
    const rows = () => Array.from(screen.getByTestId("send-to-code-files").querySelectorAll("li")).map((li) => li.textContent);
    // The new list (read again), under the daemon's own words.
    await waitFor(() => expect(rows()).toEqual(["home.html", "later.txtnew"]));
    expect(getMock).toHaveBeenCalledTimes(2);
    expect(getMock).toHaveBeenLastCalledWith(`${handOverPath("desk")}?thread_id=chat_s1`);
    expect(screen.getByTestId("send-to-refusal").textContent).toBe(changed);
    expect(screen.getByTestId("send-to-code-branch").textContent).toBe("The branch main with 1 commit, and 2 uncommitted changes.");
    expect(onClose).not.toHaveBeenCalled();
    await waitFor(() => expect(pressable()).toBe(true));
    fireEvent.click(screen.getByTestId("send-to-send"));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(postMock).toHaveBeenCalledTimes(2);
    expect(postMock).toHaveBeenLastCalledWith(handOverPath("desk"), { thread_id: "chat_s1", seen: "mark-2" }, expect.anything());
  });

  // H-11 review round 2: the session read again may carry a refusal of its
  // own (a new file's filter now fails). Send is gone then, and the card
  // still said "Look at the card again, then send it." over the real reason.
  it("a Send refused, then read again with a refusal of its own, shows that refusal, never the Send's", async () => {
    const changed =
      "This coding session's branch or its list of uncommitted changes changed after the card was read, so nothing was sent. Look at the card again, then send it.";
    const filterFails =
      "The git filter of keys.vault could not turn it into what git stores, so nothing was sent: it would have gone as it is in your folder. Check that filter, then send it again.";
    getMock.mockResolvedValueOnce(
      view({ code: { branch: "main", commits: 1, changes: 1, handoff: false, files: [{ path: "home.html", how: "" }], seen: "mark-1" } }),
    );
    getMock.mockResolvedValueOnce(view({ refusal: filterFails, code: { branch: "main", commits: 1, changes: 0, handoff: false } }));
    postMock.mockRejectedValueOnce(new ApiError(changed, 409));
    render(<SendToComputer kind="code" peer="desk" threadId="chat_s1" onClose={() => {}} />);
    await waitFor(() => expect((screen.getByTestId("send-to-send") as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByTestId("send-to-send"));
    await waitFor(() => expect(screen.getByTestId("send-to-refusal").textContent).toBe(filterFails));
    expect(getMock).toHaveBeenCalledTimes(2);
    expect(screen.queryByTestId("send-to-send")).toBeNull();
  });

  it("the chat's ask card shows the same names, read by its id, and nothing when it names none", async () => {
    getMock.mockResolvedValueOnce({ files: files.slice(0, 2), more: 0, submodule_note: "" });
    render(<AskCodeNames askId="ap_1" />);
    const names = await screen.findByTestId("approval-code-names");
    expect(getMock).toHaveBeenCalledWith(askNamesPath("ap_1"));
    expect(askNamesPath("ap_1")).toBe("/peers/asks/ap_1/names");
    expect(Array.from(names.querySelectorAll("li")).map((li) => li.textContent)).toEqual(["home.html", "NOTES.mdnew"]);
    cleanup();
    // The phone's door refuses the path: the card shows no names and no error.
    const refused = Promise.reject(new Error("refused"));
    getMock.mockReturnValueOnce(refused);
    render(<AskCodeNames askId="ap_2" />);
    expect(getMock).toHaveBeenCalledWith(askNamesPath("ap_2"));
    await refused.catch(() => {});
    await act(async () => {});
    expect(screen.queryByTestId("approval-code-names")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  // H-11 review: the chat card's words say "named on this card on your PC";
  // only a test of the REAL card holds that it shows them.
  it("the chat's real ask card for send_to_computer shows the names inside it; another tool's card asks for none", async () => {
    getMock.mockResolvedValueOnce({ files: files.slice(0, 3), more: 4, submodule_note: "" });
    render(
      <ApprovalCard
        approval={{ id: "ap_1", callId: "c1", tool: "send_to_computer", args: { computer: "desk" }, timeoutS: 0, reversible: false }}
        scope="chat"
      />,
    );
    const card = screen.getByTestId("chat-approval-card");
    const names = await within(card).findByTestId("approval-code-names");
    expect(getMock).toHaveBeenCalledWith(askNamesPath("ap_1"));
    expect(Array.from(names.querySelectorAll("li")).map((li) => li.textContent)).toEqual([
      "home.html",
      "NOTES.mdnew",
      "old.txtdeleted",
    ]);
    expect(within(card).getByTestId("send-to-code-more").textContent).toBe("and 4 more");
    cleanup();
    getMock.mockReset();
    render(
      <ApprovalCard
        approval={{ id: "ap_2", callId: "c2", tool: "write_file", args: { path: "notes/plan.md", content: "x" }, timeoutS: 0, reversible: true }}
        scope="chat"
      />,
    );
    await act(async () => {});
    expect(getMock).not.toHaveBeenCalled();
    expect(screen.queryByTestId("approval-code-names")).toBeNull();
  });
});

// H-16: the chat's ask card whose names are no longer kept on this PC (a
// newer card pushed them out, or Iron Jarvis restarted). Its words still say
// the changes "are named on this card on your PC", so it says they are not,
// and that allowing it sends nothing (the daemon drops the card's mark with
// its names). The literal words: the vocabulary rule applies.
const NAMES_GONE_WORDS =
  "This card's list of changes is no longer kept on this PC, so allowing it sends nothing. Ask again for a new card that names them.";

describe("H-16: a card whose names are no longer kept says so", () => {
  it("says the list is no longer kept when the card names changes and the daemon answers 404", async () => {
    getMock.mockRejectedValueOnce(new ApiError("This card names no files.", 404));
    render(<AskCodeNames askId="ap_gone" namesOnPc />);
    const gone = await screen.findByTestId("approval-code-names-gone");
    expect(gone.textContent).toBe(NAMES_GONE_WORDS);
    expect(getMock).toHaveBeenCalledWith(askNamesPath("ap_gone"));
    expect(screen.queryByTestId("approval-code-names")).toBeNull();
  });

  it("says nothing for a card that names no change, or when the read failed another way", async () => {
    for (const [namesOnPc, error] of [
      [false, new ApiError("This card names no files.", 404)],
      [true, new ApiError("refused", 403)],
      [true, new Error("offline")],
    ] as const) {
      const refused = Promise.reject(error);
      getMock.mockReturnValueOnce(refused);
      render(<AskCodeNames askId="ap_x" namesOnPc={namesOnPc} />);
      await refused.catch(() => {});
      await act(async () => {});
      expect(screen.queryByTestId("approval-code-names-gone")).toBeNull();
      expect(screen.queryByTestId("approval-code-names")).toBeNull();
      cleanup();
    }
  });

  it("the real ask card says it inside the card", async () => {
    getMock.mockRejectedValueOnce(new ApiError("This card names no files.", 404));
    render(
      <ApprovalCard
        approval={{ id: "ap_3", callId: "c3", tool: "send_to_computer", args: { computer: "desk" }, timeoutS: 0, reversible: false, namesOnPc: true }}
        scope="chat"
      />,
    );
    const card = screen.getByTestId("chat-approval-card");
    expect((await within(card).findByTestId("approval-code-names-gone")).textContent).toBe(NAMES_GONE_WORDS);
  });

  it("the stream hook puts the frame's names_on_pc on the pending card, a real true only", async () => {
    const frame = { id: "apr_s1", call_id: "c0", tool: "send_to_computer", args: { computer: "desk" }, once_only: true };
    async function approvalAfter(f: Record<string, unknown>) {
      let close: () => void = () => {};
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(new TextEncoder().encode(`event: approval\ndata: ${JSON.stringify(f)}\n\n`));
          close = () => controller.close();
        },
      });
      vi.stubGlobal("fetch", vi.fn(async () => new Response(stream, { status: 200 })));
      const { result } = renderHook(() => useChatStream());
      let run: Promise<unknown> = Promise.resolve();
      act(() => {
        run = result.current.run({ messages: [] }).catch(() => null);
      });
      await vi.waitFor(() => expect(result.current.approval?.id).toBe("apr_s1"));
      const seen = result.current.approval;
      await act(async () => {
        close();
        await run;
      });
      vi.unstubAllGlobals();
      return seen!;
    }
    expect((await approvalAfter({ ...frame, names_on_pc: true })).namesOnPc).toBe(true);
    expect("namesOnPc" in (await approvalAfter(frame))).toBe(false);
    expect("namesOnPc" in (await approvalAfter({ ...frame, names_on_pc: "yes" }))).toBe(false);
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
