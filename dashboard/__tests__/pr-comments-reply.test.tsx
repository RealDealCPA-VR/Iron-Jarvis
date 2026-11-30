/**
 * 26-b (R3.10) — one small commit per review comment, then ONE card to push
 * and reply (daemon: daemon/routes/ci_watch.py answer_each / send_replies,
 * harness/pr_comments.py).
 *
 *   - lib/prComments: the reply fields pass the whitelist (a commit that is
 *     not a sha dies), the closing line's `answered` flag, which comments
 *     Push and reply offers (answered by a run, not posted yet), and EXACTLY
 *     the text a reply posts — the model's reason only while its tick is on;
 *   - the card: Iron Jarvis's closing line is its own words; each reply shows
 *     its commit, its editable text and the model's reason marked as the
 *     model's; editing, unticking and the reason's tick send nothing; the ONE
 *     press sends exactly the card's text for the ticked replies only; while
 *     Answer these still works the press waits and the card reads again; a
 *     reply GitHub did not take says why.
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

configure({ asyncUtilTimeout: 6_000 });

const H = vi.hoisted(() => ({
  view: {} as Record<string, unknown>,
  reads: 0,
  sent: [] as { path: string; body: unknown }[],
  reply: {} as Record<string, unknown>,
}));

vi.mock("@/lib/api", () => ({
  ApiError: class extends Error {},
  get: vi.fn(async () => {
    H.reads += 1;
    return H.view;
  }),
  post: vi.fn(async (path: string, body: unknown) => {
    H.sent.push({ path, body });
    for (const [tail, answer] of Object.entries(H.reply)) if (path.endsWith(tail)) return answer;
    return {};
  }),
  put: vi.fn(async () => ({})),
  patch: vi.fn(async () => ({})),
  del: vi.fn(async () => ({})),
  API_BASE: "",
  ijToken: () => "",
  sseUrl: (p: string) => p,
}));

import { ANSWER_RUN_READ_MS, PrCommentsLine } from "@/components/harness/PrCommentsLine";
import {
  PR_COMMENTS_LONG_REPLY,
  PR_COMMENTS_MODEL_REASON,
  PR_COMMENTS_SEND_NOTE,
  REPLY_CHARS,
  cardLineIndex,
  commitWords,
  decodeComment,
  decodePrCommentsLine,
  decodePrCommentsView,
  repliesToSend,
  replyRoom,
  replyText,
} from "@/lib/prComments";

const SID = "chat_pr2";
const SHA1 = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678";

function raw(id: string, over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: `${SID}:${id}`, kind: "line", author: "sam", author_kind: "member", ticked: true, path: "app.py",
    abs: "", line: 2, start_line: 0, side: "new", outdated: false, body: "Rename y.", quote: "+y = 3",
    url: "", state: "answered", answer_files: ["app.py"], place: "app.py, line 2",
    github_created_at: "2026-11-20T10:00:00Z", commit_sha: SHA1, reply_draft: "Changed in a1b2c3d.",
    reason: "Renamed y because the comment was right.", reply_sent: "", reply_posted_at: null, reply_error: "",
    ...over,
  };
}

const CLOSING = "Answered 2 review comments: 1 commit on ij/fix, not pushed. Nothing leaves this PC until you press Push and reply.";
const answeredLine = (ids: string[]) => ({ ids: ids.map((i) => `${SID}:${i}`), n: ids.length, authors: [], answered: true });

beforeEach(() => {
  H.reads = 0;
  H.sent = [];
  H.reply = {};
  H.view = {
    pr_url: "https://github.com/acme/proj/pull/7", comments: [], quiet: false, done: "", max_answer: 20,
    answering_run: false, branch: "ij/fix",
  };
});
afterEach(cleanup);

describe("lib/prComments (26-b)", () => {
  it("decodes the reply fields by a whitelist", () => {
    const c = decodeComment(raw("c1", { commit_sha: "not a sha; rm -rf", reply_posted_at: "2026-11-21T10:00:00" }))!;
    expect(c.commitSha).toBe("");
    expect(c.replyPosted).toBe(true);
    expect(commitWords(c)).toBe("No change made");
    expect(commitWords(decodeComment(raw("c2"))!)).toBe("Commit a1b2c3d");
    const v = decodePrCommentsView({ ...H.view, answering_run: true });
    expect(v.answeringRun).toBe(true);
    expect(v.branch).toBe("ij/fix");
    expect(decodePrCommentsLine(answeredLine(["c1"]))?.answered).toBe(true);
    expect(cardLineIndex([{ role: "assistant", prComments: answeredLine(["c1"]) }])).toBe(0);
  });

  it("offers only replies a run drafted and nobody posted yet", () => {
    const v = decodePrCommentsView({
      ...H.view,
      comments: [
        raw("c1"),
        raw("c2", { reply_posted_at: "2026-11-21T10:00:00" }),
        raw("c3", { reply_draft: "" }),
        raw("c4", { state: "new", reply_draft: "" }),
        raw("c5", { state: "unchanged", commit_sha: "", reply_draft: "No change made." }),
      ],
    });
    expect(repliesToSend(v).map((c) => c.id)).toEqual([`${SID}:c1`, `${SID}:c5`]);
  });

  it("a reply is exactly the card's text, with the model's reason only while its tick is on", () => {
    expect(replyText("Changed in a1b2c3d.", "Because.", true)).toBe("Changed in a1b2c3d.\n\nBecause.");
    expect(replyText("Changed in a1b2c3d.", "Because.", false)).toBe("Changed in a1b2c3d.");
    expect(replyText("Edited!", "", true)).toBe("Edited!");
  });
});

describe("the card's Push and reply", () => {
  it("shows Iron Jarvis's closing line, each commit, its reply and the model's reason marked as the model's", async () => {
    H.view = { ...H.view, comments: [raw("c1"), raw("c2", { state: "unchanged", commit_sha: "", reply_draft: "No change made.", reason: "" })] };
    render(<PrCommentsLine card threadId={SID} raw={answeredLine(["c1", "c2"])} content={CLOSING} archived={false} busy={false} />);
    expect(screen.getByTestId("pr-comments-line").textContent).toContain(CLOSING);
    const rows = await screen.findAllByTestId("pr-reply");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByTestId("pr-reply-commit").textContent).toBe("Commit a1b2c3d");
    expect((within(rows[0]).getByTestId("pr-reply-text") as HTMLTextAreaElement).value).toBe("Changed in a1b2c3d.");
    expect(rows[0].textContent).toContain(PR_COMMENTS_MODEL_REASON);
    expect(within(rows[0]).getByTestId("pr-reply-reason").textContent).toBe("Renamed y because the comment was right.");
    expect(within(rows[1]).getByTestId("pr-reply-commit").textContent).toBe("No change made");
    expect(within(rows[1]).queryByTestId("pr-reply-reason")).toBeNull();
    expect(screen.getByTestId("pr-replies").textContent).toContain(PR_COMMENTS_SEND_NOTE);
    // No open comment on the card: Push and reply is the view's main press.
    expect(screen.getByTestId("pr-replies-send").textContent).toBe("Push and reply (2)");
    expect(H.sent).toEqual([]);
  });

  it("sends EXACTLY the card's text for the ticked replies, and nothing before the press", async () => {
    H.view = {
      ...H.view,
      comments: [raw("c1"), raw("c2", { reason: "Kept it: the name is used elsewhere." }), raw("c3", { reason: "Third." })],
    };
    H.reply = { "/send": { pushed: true, posted: [`${SID}:c1`, `${SID}:c2`], failed: [] } };
    render(<PrCommentsLine card threadId={SID} raw={answeredLine(["c1", "c2", "c3"])} content={CLOSING} archived={false} busy={false} />);
    const rows = await screen.findAllByTestId("pr-reply");
    const edited = 'Thanks! 100% "done" ^ & | < > — ok\nsecond line';
    fireEvent.change(within(rows[0]).getByTestId("pr-reply-text"), { target: { value: edited } });
    fireEvent.click(within(rows[1]).getByTestId("pr-reply-reason-tick")); // drop the model's reason
    fireEvent.click(within(rows[2]).getByTestId("pr-reply-tick")); // not this reply
    expect(H.sent).toEqual([]); // editing and ticking send nothing
    const send = screen.getByTestId("pr-replies-send") as HTMLButtonElement;
    expect(send.textContent).toBe("Push and reply (2)");
    fireEvent.click(send);
    await waitFor(() => expect(H.sent).toHaveLength(1));
    expect(H.sent[0]).toEqual({
      path: `/build/sessions/${SID}/pr-comments/send`,
      body: {
        replies: [
          { id: `${SID}:c1`, body: `${edited}\n\nRenamed y because the comment was right.` },
          { id: `${SID}:c2`, body: "Changed in a1b2c3d." },
        ],
      },
    });
  });

  it("an empty reply cannot be sent, and nothing is sent while Answer these still works", async () => {
    H.view = { ...H.view, answering_run: true, comments: [raw("c1")] };
    render(<PrCommentsLine card threadId={SID} raw={answeredLine(["c1"])} content={CLOSING} archived={false} busy={false} />);
    const send = (await screen.findByTestId("pr-replies-send")) as HTMLButtonElement;
    expect(send.disabled).toBe(true);
    // The card reads again while the run works (on screen only).
    const before = H.reads;
    await waitFor(() => expect(H.reads).toBeGreaterThan(before), { timeout: ANSWER_RUN_READ_MS + 3_000 });
    H.view = { ...H.view, answering_run: false };
    await waitFor(() => expect((screen.getByTestId("pr-replies-send") as HTMLButtonElement).disabled).toBe(false), {
      timeout: ANSWER_RUN_READ_MS + 3_000,
    });
    fireEvent.change(screen.getByTestId("pr-reply-text"), { target: { value: "   " } });
    expect((screen.getByTestId("pr-replies-send") as HTMLButtonElement).disabled).toBe(true);
    expect(H.sent).toEqual([]);
  }, 15_000);

  it("a hidden tab skips a read but the card keeps reading while Answer these works", async () => {
    let vis: DocumentVisibilityState = "hidden";
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => vis });
    try {
      H.view = { ...H.view, answering_run: true, comments: [raw("c1")] };
      render(<PrCommentsLine card threadId={SID} raw={answeredLine(["c1"])} content={CLOSING} archived={false} busy={false} />);
      await screen.findByTestId("pr-replies-send");
      const first = H.reads;
      // A tick lands while the tab is hidden: nothing is read...
      await new Promise((r) => setTimeout(r, ANSWER_RUN_READ_MS + 500));
      expect(H.reads).toBe(first);
      // ...and once it is shown again a later tick reads (the reads did not stop).
      vis = "visible";
      await waitFor(() => expect(H.reads).toBeGreaterThan(first), { timeout: ANSWER_RUN_READ_MS + 3_000 });
    } finally {
      delete (document as unknown as Record<string, unknown>).visibilityState;
    }
  }, 20_000);

  it("each read while Answer these works, and the read that sees it end, tell the page", async () => {
    // The page reads the session again on each: it follows a turn the run
    // started and shows the closing line without a reload.
    const told = vi.fn();
    H.view = { ...H.view, answering_run: true, comments: [raw("c1")] };
    render(
      <PrCommentsLine card threadId={SID} raw={answeredLine(["c1"])} content={CLOSING} archived={false} busy={false}
        onRunRead={told} />,
    );
    await waitFor(() => expect(told).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(told).toHaveBeenCalledTimes(2), { timeout: ANSWER_RUN_READ_MS + 3_000 });
    H.view = { ...H.view, answering_run: false };
    await waitFor(() => expect(told).toHaveBeenCalledTimes(3), { timeout: ANSWER_RUN_READ_MS + 3_000 });
    const reads = H.reads;
    await new Promise((r) => setTimeout(r, ANSWER_RUN_READ_MS + 500));
    expect(H.reads).toBe(reads);
    expect(told).toHaveBeenCalledTimes(3);
  }, 20_000);

  it("a card that saw no run never tells the page", async () => {
    const told = vi.fn();
    H.view = { ...H.view, comments: [raw("c1")] };
    render(
      <PrCommentsLine card threadId={SID} raw={answeredLine(["c1"])} content={CLOSING} archived={false} busy={false}
        onRunRead={told} />,
    );
    await screen.findByTestId("pr-replies-send");
    await waitFor(() => expect(H.reads).toBe(1));
    expect(told).not.toHaveBeenCalled();
  });

  it("a reply too long with the model's reason is capped and never sent", async () => {
    const reason = "Renamed y because the comment was right.";
    expect(replyRoom(reason, true)).toBe(REPLY_CHARS - reason.length - 2);
    expect(replyRoom(reason, false)).toBe(REPLY_CHARS);
    H.view = { ...H.view, comments: [raw("c1")] };
    render(<PrCommentsLine card threadId={SID} raw={answeredLine(["c1"])} content={CLOSING} archived={false} busy={false} />);
    const row = await screen.findByTestId("pr-reply");
    expect((within(row).getByTestId("pr-reply-text") as HTMLTextAreaElement).maxLength).toBe(
      REPLY_CHARS - reason.length - 2,
    );
    // Written with the reason off, then the reason ticked on again: too long.
    fireEvent.click(within(row).getByTestId("pr-reply-reason-tick"));
    expect((within(row).getByTestId("pr-reply-text") as HTMLTextAreaElement).maxLength).toBe(REPLY_CHARS);
    fireEvent.change(within(row).getByTestId("pr-reply-text"), { target: { value: "x".repeat(REPLY_CHARS) } });
    expect((screen.getByTestId("pr-replies-send") as HTMLButtonElement).disabled).toBe(false);
    expect(screen.queryByTestId("pr-reply-too-long")).toBeNull();
    fireEvent.click(within(row).getByTestId("pr-reply-reason-tick"));
    expect((screen.getByTestId("pr-replies-send") as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByTestId("pr-reply-too-long").textContent).toBe(PR_COMMENTS_LONG_REPLY);
    fireEvent.click(screen.getByTestId("pr-replies-send"));
    expect(H.sent).toEqual([]);
  });

  it("a reply GitHub did not take says why and waits for the next press", async () => {
    H.view = { ...H.view, comments: [raw("c1", { reply_error: "GitHub did not take the reply." })] };
    H.reply = { "/send": { pushed: true, posted: [], failed: [{ id: `${SID}:c1`, words: "GitHub did not take the reply." }] } };
    render(<PrCommentsLine card threadId={SID} raw={answeredLine(["c1"])} content={CLOSING} archived={false} busy={false} />);
    const row = await screen.findByTestId("pr-reply");
    expect(within(row).getByTestId("pr-reply-error").textContent).toBe("Not posted: GitHub did not take the reply.");
    fireEvent.click(screen.getByTestId("pr-replies-send"));
    await waitFor(() => expect(screen.getByTestId("pr-comments-error").textContent).toContain("not posted"));
    expect(H.sent).toHaveLength(1);
  });

  it("nothing is offered to send in an archived session or while a reply runs", async () => {
    H.view = { ...H.view, comments: [raw("c1")] };
    render(<PrCommentsLine card threadId={SID} raw={answeredLine(["c1"])} content={CLOSING} archived busy={false} />);
    const send = (await screen.findByTestId("pr-replies-send")) as HTMLButtonElement;
    expect(send.disabled).toBe(true);
  });
});
