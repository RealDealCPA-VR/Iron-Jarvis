/**
 * Next leaps 15-c (master plan R5.8): a CODING SESSION's reply carries the
 * chat reply's "From memory: N" line and pop-up.
 *
 * A Chat › Code turn runs through the chat lane, so its done frame already
 * carries `used`; the daemon now keeps it on the session's line
 * (`harness/sessions.LINE_KEYS`, `routes/build._ReplyWatch.lines`). Here:
 *  - the page's line decoder keeps `used` and `usedMore` (lib/buildSessions);
 *  - the reply row draws the line beside its receipt; a press opens the
 *    pop-up ("for this reply"); it never opens by itself;
 *  - That's wrong goes through the one door with the reply's turn and the
 *    session's thread, so the daemon checks THIS reply's saved list;
 *  - an earlier (read-only) line lists it with no fix; a reply given nothing
 *    has no line.
 */
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";

const api = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return { ApiError, posts: [] as { path: string; body: unknown }[], answers: {} as Record<string, unknown> };
});

vi.mock("@/lib/api", () => {
  const answer = (method: string, path: string, body?: unknown) => {
    if (method !== "GET") api.posts.push({ path, body });
    const hit = api.answers[`${method} ${path}`];
    if (hit instanceof Error) return Promise.reject(hit);
    if (hit === undefined && method === "GET") return Promise.reject(new api.ApiError(`unmocked ${path}`, 404));
    return Promise.resolve(hit ?? {});
  };
  return {
    ApiError: api.ApiError,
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
vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({
    online: true,
    checking: false,
    health: { default_provider: "mock", default_model: "mock-1", providers: [] },
    refresh: () => {},
  }),
}));
vi.mock("@/lib/useModels", () => ({ useModels: () => ({ models: [], usable: [], loading: false }) }));
vi.mock("react-markdown", () => ({ default: ({ children }: { children?: string }) => <div>{children}</div> }));
vi.mock("remark-gfm", () => ({ default: () => {} }));

import { HarnessMessageRow } from "@/components/harness/HarnessMessageRow";
import { decodeMessage, type BuildMessage } from "@/lib/buildSessions";
import { SHOW_MS } from "@/lib/memoryUsed";
import { EMPTY_ROSTER } from "@/lib/sessionTeam";

const EARLIER = {
  kind: "chat",
  id: "t_old",
  label: "Spring price list",
  when: "",
  href: "/chat?thread=t_old",
  fix: ["correct", "exclude"],
  shaped: true,
};

function reply(over: Record<string, unknown> = {}): BuildMessage {
  return decodeMessage({
    role: "assistant",
    content: "Done.",
    at: "2026-12-10T10:00:05",
    turnId: "bt_1",
    route: { requested: "", provider: "mock", model: "mock-1", reason: "default" },
    used: [EARLIER],
    usedMore: 2,
    ...over,
  }) as BuildMessage;
}

function row(m: BuildMessage, readOnly = false) {
  const none = () => {};
  return (
    <HarnessMessageRow
      readOnly={readOnly}
      m={m}
      index={1}
      threadId="s1"
      sessionId="build:s1"
      archived={false}
      busy={false}
      isPending={false}
      branching={null}
      newest
      carriedOn={false}
      canRewind={false}
      prevUserAt={undefined}
      teamRoster={EMPTY_ROSTER}
      models={[]}
      health={null as never}
      provider="mock"
      undoFor={() => null}
      onUndo={async () => {}}
      h={{ onRewound: none, onBranch: none, onAttemptKept: none, onKeepGoing: none, onRetry: none,
           onOpenRewind: none, onOpenDocument: none }}
    />
  );
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  api.posts.length = 0;
  for (const k of Object.keys(api.answers)) delete api.answers[k];
});

describe("15-c: a coding reply's From memory line", () => {
  it("the page's line decoder keeps what the reply was given from memory", () => {
    const m = reply() as unknown as Record<string, unknown>;
    expect(m.used).toEqual([EARLIER]);
    expect(m.usedMore).toBe(2);
  });

  it("the reply shows the line, opened by a press only, listing what it was given", () => {
    vi.useFakeTimers();
    render(row(reply()));
    const line = screen.getByTestId("memory-used-line");
    expect(line.textContent).toBe("From memory: 3");
    act(() => {
      vi.advanceTimersByTime(SHOW_MS);
    });
    expect(screen.queryByTestId("memory-used-popup")).toBeNull();
    fireEvent.click(line);
    const pop = screen.getByTestId("memory-used-popup");
    expect(pop.textContent).toContain("What Iron Jarvis was given for this reply.");
    expect(within(pop).getAllByTestId("memory-used-item").map((li) => li.textContent)).toEqual([
      expect.stringContaining("Earlier chat: Spring price list"),
    ]);
  });

  it("That's wrong goes through the one door with the reply's turn and the session's thread", async () => {
    vi.useRealTimers();
    api.answers["POST /memory/used/fix"] = { ok: true, state: "excluded", action_id: "tool_3" };
    render(row(reply()));
    fireEvent.click(screen.getByTestId("memory-used-line"));
    fireEvent.click(screen.getByTestId("memory-used-wrong"));
    fireEvent.click(screen.getByTestId("memory-used-forget"));
    const done = await screen.findByTestId("memory-used-done");
    expect(done.getAttribute("data-state")).toBe("excluded");
    expect(api.posts).toEqual([
      {
        path: "/memory/used/fix",
        body: { turn_id: "bt_1", kind: "chat", item_id: "t_old", action: "exclude", thread_id: "s1" },
      },
    ]);
  });

  it("an earlier line lists it with no fix; a reply given nothing has no line", () => {
    render(row(reply(), true));
    fireEvent.click(screen.getByTestId("memory-used-line"));
    expect(screen.getByTestId("memory-used-popup")).toBeTruthy();
    expect(screen.queryByTestId("memory-used-wrong")).toBeNull();
    cleanup();
    render(row(reply({ used: undefined, usedMore: undefined })));
    expect(screen.queryByTestId("memory-used-line")).toBeNull();
  });
});
