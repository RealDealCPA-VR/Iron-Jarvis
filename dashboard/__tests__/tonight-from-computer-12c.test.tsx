/**
 * Next leaps 12-c (build-out plan R5.7): coding work another of your
 * computers started here is on Coding sessions › Tonight like any night task,
 * and its row says "From laptop" (the computer that asked). A row queued on
 * this PC says nothing of the kind; the computer's name is only the one the
 * daemon read from its pairing (an older Iron Jarvis sends no field); where
 * the ending goes is never on the page.
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, within } from "@testing-library/react";

const api = vi.hoisted(() => ({ list: null as unknown }));
vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status = 0;
  }
  return {
    ApiError,
    API_BASE: "http://d",
    ijToken: () => "",
    get: (p: string) => (p === "/build/night" ? Promise.resolve(api.list) : Promise.reject(new ApiError(`unmocked ${p}`))),
    post: () => Promise.resolve({}),
    patch: () => Promise.resolve({}),
    put: () => Promise.resolve({}),
    del: () => Promise.resolve({ ok: true }),
  };
});
vi.mock("@/lib/useModels", () => ({
  useModels: () => ({ models: [], usable: [], data: { models: [] }, loading: false, error: null, reload: () => {} }),
}));

import { TonightList } from "@/components/harness/TonightList";
import { decodeTask } from "@/lib/nightShift";

function task(id: string, over: Record<string, unknown> = {}) {
  return {
    id,
    folder: "C:\\code\\website",
    words: `Task ${id}`,
    provider: "",
    model: "",
    team: false,
    try_on: [],
    position: 1,
    state: "queued",
    thread_id: "",
    turn_id: "",
    branch: "",
    notes: [],
    created_at: "2026-11-25T15:00:00Z",
    updated_at: "2026-11-25T15:00:00Z",
    started_at: null,
    ended_at: null,
    ...over,
  };
}

function listOf(tasks: unknown[]) {
  return {
    tasks,
    window: { start: "23:00", end: "07:00", open: false, words: "Starts at 11:00 PM tonight.", next_start: null },
    limits: { at_once: 2, task_minutes: 90, card_wait_minutes: 15 },
    emergency_stop: false,
  };
}

beforeEach(() => {
  api.list = listOf([]);
});
afterEach(() => cleanup());

describe("Tonight: coding work another of your computers started", () => {
  it("says From laptop on its row, and nothing on the others", async () => {
    api.list = listOf([
      task("c1", {
        state: "running", thread_id: "s1", branch: "ij/fix-the-contact-form-1a2b",
        asked_from: "peer:pr_1", from_peer: true, from_computer: "laptop", start_now: true,
        // A field the page must never show, even if a daemon sent it.
        report_json: "{\"caller\":\"laptop\",\"reply\":{\"url\":\"http://10.0.0.1:8787/agents/remote/inbound\"}}",
      }),
      task("t1"),
    ]);
    render(<TonightList folders={["C:\\code\\website"]} onOpenSession={vi.fn()} />);
    await screen.findByTestId("tonight-window");
    const row = screen.getByTestId("tonight-task-c1");
    expect(within(row).getByTestId("tonight-from-computer-c1").textContent).toBe(" · From laptop");
    expect(screen.queryByTestId("tonight-from-phone-c1")).toBeNull();
    expect(screen.queryByTestId("tonight-from-computer-t1")).toBeNull();
    expect(screen.getByTestId("tonight-task-t1").textContent).not.toContain("From laptop");
    expect(document.body.textContent).not.toContain("inbound");
    expect(document.body.textContent).not.toContain("10.0.0.1");
  });

  it("decodes only a real from_peer with a name", () => {
    expect(decodeTask(task("c1", { from_peer: true, from_computer: "laptop" }))?.fromComputer).toBe("laptop");
    expect(decodeTask(task("o1"))?.fromComputer).toBe("");
    expect(decodeTask(task("x", { from_peer: "yes", from_computer: "laptop" }))?.fromComputer).toBe("");
    expect(decodeTask(task("y", { from_peer: true }))?.fromComputer).toBe("");
  });
});
