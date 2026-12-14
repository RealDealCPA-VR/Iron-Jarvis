/**
 * 25-c (R5.17) — MERGE FROM ANYWHERE, on the screen:
 *
 *  - chat's merge card: the stream's approval frame carries the merge preview
 *    (`start_card` with `kind: "merge"`), decoded by its own decoder (a
 *    council card is not a merge card, and a merge card is not a council
 *    card); the approval card shows the preview IN FULL — each branch, its
 *    files, a clash — with no button of its own ("Allow once" is the press),
 *    and says why it asks in one line;
 *  - a Build › Code session's Branch view merges by its own card
 *    (`tool:<id>`), a Chat › Code session's by `code:<id>`, through the same
 *    preview route (`GET /build/merge`).
 */
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const api = vi.hoisted(() => ({
  gets: {} as Record<string, unknown>,
  posts: {} as Record<string, unknown>,
  calls: [] as { method: string; path: string; body?: unknown }[],
}));

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status = 0;
    body?: unknown;
  }
  const answer = (method: string, path: string, body?: unknown) => {
    api.calls.push({ method, path, body });
    const hit = method === "GET" ? api.gets[path] : api.posts[`${method} ${path}`];
    if (hit === undefined && method === "GET") return Promise.reject(new ApiError(`unmocked ${path}`));
    return Promise.resolve(hit ?? {});
  };
  return {
    ApiError,
    API_BASE: "http://d",
    ijToken: () => "",
    flattenDetail: (d: unknown) => String(d),
    get: (p: string) => answer("GET", p),
    post: (p: string, b?: unknown) => answer("POST", p, b),
    put: (p: string, b?: unknown) => answer("PUT", p, b),
    patch: (p: string, b?: unknown) => answer("PATCH", p, b),
    del: (p: string) => answer("DELETE", p),
  };
});

import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { BranchMerge } from "@/components/harness/BranchMerge";
import { decodeCouncilPlan } from "@/lib/council";
import { BUILD_CODE_GIT, CHAT_CODE_GIT } from "@/lib/buildGit";
import { MERGE_CARD_WHY, decodeMergeAsk, sessionCard } from "@/lib/mergeAny";
import { decodeSSE } from "@/lib/useChatStream";

afterEach(() => {
  cleanup();
  api.gets = {};
  api.posts = {};
  api.calls = [];
});

const LANDING = {
  id: "prev-1",
  folder: "C:\\work\\shop",
  folder_key: "c:\\work\\shop",
  folder_name: "shop",
  base: "main",
  into: "main in C:\\work\\shop",
  command_words: "Tests run after each: `pytest -q`",
  steps: [
    {
      task_id: "night_1", thread_id: "chat_a", title: "Add CSV export", branch: "ij/a-1", ready: true,
      commits: [{ sha: "1a2b3c4", subject: "Add CSV export" }], commit_count: 1,
      files: [{ path: "export.py", status: "created", added: 12, removed: 0 }], file_count: 1, added: 12, removed: 0,
      clash: [], clash_words: "",
    },
    {
      task_id: "tool:app_1", thread_id: "app:app_1", title: "Fix the login", branch: "ij/b-2", ready: false,
      commits: [], files: [], clash: ["login.py"], clash_words: "Merging would clash in login.py.",
    },
  ],
  left: [{ task_id: "night_2", title: "Tidy the docs", why: "Its tests failed." }],
  merged: [],
  ready: 1,
  green: 1,
  total: 3,
  blocked: "",
  words: "1 of 3 passed their tests.",
  button: "Merge all 1",
};
const CARD = {
  kind: "merge",
  night: "2026-11-21",
  night_label: "Saturday, November 21",
  landings: [LANDING],
  refused: [{ card: "pr:x", why: "Only a coding session's own branch is merged by its card, and pr:x is not one." }],
  push_line: "Nothing is pushed. Undo puts it back.",
};

describe("chat's merge card", () => {
  it("the approval frame's merge card is decoded by its own decoder, never as a council card", () => {
    const frame = { id: "apr_1", call_id: "c0", tool: "night_land", args: {}, why: "w", start_card: CARD };
    const ev = decodeSSE("approval", JSON.stringify(frame)) as { merge_card?: unknown; start_card?: unknown };
    expect(ev.start_card).toBeUndefined();
    expect(ev.merge_card).toEqual(decodeMergeAsk(CARD));
    expect(decodeCouncilPlan(CARD)).toBeNull();
    // Junk, a council's card, or a merge card with nothing in it: no merge card.
    for (const raw of [{ kind: "council" }, { ...CARD, kind: "council" }, { ...CARD, kind: undefined }, "a card", null,
                       { kind: "merge", landings: [] }]) {
      expect(decodeMergeAsk(raw)).toBeNull();
    }
  });

  it("the approval card IS the preview: each branch, its files, the clash, with no button of its own", () => {
    const approval = {
      id: "apr_1",
      callId: "c0",
      tool: "night_land",
      args: { night: "last" },
      onceOnly: true,
      onceReason: "once" as const,
      costNote: "Into main in C:\\work\\shop: 1 of 3 passed their tests. (the whole card in words)",
      why: "the card on one line",
      mergeCard: decodeMergeAsk(CARD)!,
    };
    render(<ApprovalCard approval={approval} scope="chat" />);
    const card = screen.getByTestId("approval-merge-card");
    // Which night "last night" is, said first (the newest night with a summary, however old).
    expect(within(card).getByTestId("approval-merge-night")).toHaveTextContent(
      "From the night of Saturday, November 21.",
    );
    expect(within(card).getByTestId("merge-step-night_1")).toHaveTextContent("Add CSV export");
    expect(within(card).getByTestId("merge-files-night_1")).toHaveTextContent("export.py");
    expect(within(card).getByTestId("merge-clash-tool:app_1")).toHaveTextContent("Merging would clash in login.py.");
    expect(within(card).getByTestId("merge-left")).toHaveTextContent("Tidy the docs: Its tests failed.");
    expect(within(card).getByTestId("merge-command")).toHaveTextContent("pytest -q");
    expect(within(card).getByTestId("approval-merge-refused")).toHaveTextContent("pr:x is not one");
    expect(within(card).getByTestId("approval-merge-push")).toHaveTextContent("Nothing is pushed.");
    // "Allow once" on the approval card is the press: the preview has none.
    expect(within(card).queryByTestId("merge-confirm")).toBeNull();
    expect(screen.getByTestId("approval-why")).toHaveTextContent(MERGE_CARD_WHY);
    // The words are not said twice (the card holds them).
    expect(screen.queryByTestId("approval-cost")).toBeNull();
  });

  it("a merge of sessions' own branches only names no night", () => {
    const ask = decodeMergeAsk({ ...CARD, night: "", night_label: "" })!;
    expect(ask.nightLabel).toBe("");
    render(
      <ApprovalCard
        approval={{ id: "apr_2", callId: "c1", tool: "night_land", args: { cards: ["code:chat_a"] }, onceOnly: true,
                    onceReason: "once" as const, costNote: "", why: "w", mergeCard: ask }}
        scope="chat"
      />,
    );
    expect(screen.getByTestId("approval-merge-card")).toBeInTheDocument();
    expect(screen.queryByTestId("approval-merge-night")).toBeNull();
  });
});

describe("the Branch view merges by the session's own card", () => {
  it("Chat › Code is code:<id>, Build › Code is tool:<id>", () => {
    expect(sessionCard("chat_a", CHAT_CODE_GIT)).toBe("code:chat_a");
    expect(sessionCard("chat_a")).toBe("code:chat_a");
    expect(sessionCard("app_1", BUILD_CODE_GIT)).toBe("tool:app_1");
  });

  it("a Build › Code session's preview is read by its tool card, and Merge it sends exactly its id", async () => {
    const one = { ...LANDING, steps: [{ ...LANDING.steps[0], task_id: "tool:app_1", thread_id: "app:app_1" }], left: [],
                  button: "Merge it" };
    api.gets["/build/merge?card=tool%3Aapp_1"] = { night: "", landings: [one], refused: [], merges: [] };
    api.posts["POST /build/merge"] = {
      merge: { id: "land_1", state: "merged", base: "main", words: "Merged 1 branch into main.", steps: [] },
    };
    const onMerged = vi.fn();
    render(
      <BranchMerge card={sessionCard("app_1", BUILD_CODE_GIT)} base="main" onClose={() => {}} onMerged={onMerged}
                   onChanged={() => {}} />,
    );
    const card = await screen.findByTestId("branch-merge-card");
    expect(within(card).getByRole("heading")).toHaveTextContent("Merge into main?");
    fireEvent.click(await within(card).findByRole("button", { name: "Merge it" }));
    await waitFor(() => expect(api.calls.filter((c) => c.method === "POST")).toHaveLength(1));
    expect(api.calls.find((c) => c.method === "POST")?.body).toEqual({
      cards: ["tool:app_1"], night: "", preview_id: "prev-1",
    });
    expect(await within(card).findByTestId("merge-result")).toHaveTextContent("Merged 1 branch into main.");
  });
});
