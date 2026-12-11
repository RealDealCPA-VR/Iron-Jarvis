/**
 * Next leaps 23-e (R5.15) — the council at night, on Coding sessions › Tonight
 * (components/harness/TonightList, lib/nightShift).
 *
 *  - "Try it on several models" is "Ask the council" (D-23.1), with the
 *    user's coding tools (the daemon's night list) above the models; a tool
 *    the night's rules refuse is shown unpickable with the daemon's reason;
 *  - a tool pick goes to the daemon as `{tool}`, a model as `{provider, model}`;
 *    at most three in all;
 *  - what a coding tool may do at night is said where it is picked;
 *  - a queued council task reads "Ask the council: Claude Code, Codex", and a
 *    saved tool pick comes back as a tool.
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const api = vi.hoisted(() => ({
  list: null as unknown,
  calls: [] as [string, string, unknown][],
  tools: [] as unknown[],
}));
vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status = 404;
  }
  return {
    ApiError,
    API_BASE: "http://d",
    ijToken: () => "",
    get: (p: string) => {
      api.calls.push(["GET", p, undefined]);
      if (p === "/build/night") return Promise.resolve(api.list);
      if (p === "/build/night/council-tools") return Promise.resolve({ tools: api.tools });
      return Promise.reject(new ApiError(`unmocked ${p}`));
    },
    post: (p: string, b?: unknown) => {
      api.calls.push(["POST", p, b]);
      if (p === "/build/night") return Promise.resolve({ id: "new", state: "queued", words: (b as { words: string }).words });
      return Promise.resolve({});
    },
    patch: () => Promise.resolve({}),
    put: () => Promise.resolve({}),
    del: () => Promise.resolve({ ok: true }),
  };
});
vi.mock("@/lib/useModels", () => {
  const usable = [
    { provider: "ollama", model: "qwen3", label: "Qwen 3", available: true, on_this_network: true },
    { provider: "custom", model: "glm-5.3", label: "GLM 5.3", available: true },
  ];
  return { useModels: () => ({ models: usable, usable, data: { models: usable }, loading: false, error: null, reload: () => {} }) };
});
vi.mock("@/components/terminal/DirectoryTree", () => ({ DirectoryTree: () => null }));

import { COUNCIL_LEGEND, COUNCIL_NIGHT_LINE, TonightList } from "@/components/harness/TonightList";
import { decodeList, decodeNightCouncilTools, howItRunsWords } from "@/lib/nightShift";

function listOf(tasks: unknown[]) {
  return {
    tasks,
    window: { start: "23:00", end: "07:00", open: false, words: "Starts at 11:00 PM tonight.", next_start: null },
    limits: { at_once: 2, task_minutes: 90, card_wait_minutes: 15 },
    emergency_stop: false,
  };
}

const GROK_WHY =
  "Grok has no mode that changes files in its own copy without asking and asks before anything else, so it cannot work for the council at night.";
const TOOLS = [
  { id: "claude-code", label: "Claude Code", night: true, why: "" },
  { id: "codex", label: "Codex", night: true, why: "" },
  { id: "grok", label: "Grok", night: false, why: GROK_WHY },
];

beforeEach(() => {
  api.calls = [];
  api.list = listOf([]);
  api.tools = TOOLS;
});
afterEach(() => cleanup());

async function councilForm() {
  render(<TonightList folders={["C:\\work\\shop"]} onOpenSession={vi.fn()} />);
  await screen.findByTestId("tonight-window");
  fireEvent.click(screen.getByTestId("tonight-add"));
  fireEvent.change(screen.getByTestId("tonight-folder"), { target: { value: "C:\\work\\shop" } });
  fireEvent.change(screen.getByTestId("tonight-words"), { target: { value: "Fix the parser" } });
  const how = screen.getByTestId("tonight-how") as HTMLSelectElement;
  const option = Array.from(how.options).find((o) => o.value === "try")!;
  expect(option.textContent).toBe("Ask the council");
  expect(Array.from(how.options).some((o) => /several models/.test(o.textContent ?? ""))).toBe(false);
  fireEvent.change(how, { target: { value: "try" } });
  const box = screen.getByTestId("tonight-try-on");
  await waitFor(() => expect(within(box).getAllByTestId("tonight-council-tool")).toHaveLength(3));
  return box;
}

describe("Tonight's council", () => {
  it("lists the coding tools above the models and sends a tool as {tool}", async () => {
    const box = await councilForm();
    // The daemon's night list; models below them.
    expect(within(box).getAllByTestId("tonight-council-tool").map((t) => t.dataset.tool)).toEqual(["claude-code", "codex", "grok"]);
    expect(within(box).getByText(COUNCIL_LEGEND)).toBeTruthy();
    expect(within(box).getByTestId("tonight-council-night").textContent).toBe(COUNCIL_NIGHT_LINE);
    const tick = (id: string) =>
      fireEvent.click(
        within(box)
          .getAllByTestId("tonight-council-tool")
          .find((t) => t.dataset.tool === id)!
          .querySelector("input")!,
      );
    tick("claude-code");
    tick("codex");
    // A model beside the tools: three in all.
    const group = within(box).getAllByTestId("harness-try-on-group").find((g) => g.dataset.group === "ollama")!;
    fireEvent.click(group);
    const qwen = (within(box).getAllByTestId("harness-try-on-row") as HTMLInputElement[]).find((c) => c.dataset.model === "qwen3")!;
    fireEvent.click(qwen);
    // A fourth is not offered.
    fireEvent.click(within(box).getAllByTestId("harness-try-on-group").find((g) => g.dataset.group === "custom")!);
    const glm = (within(box).getAllByTestId("harness-try-on-row") as HTMLInputElement[]).find((c) => c.dataset.model === "glm-5.3")!;
    expect(glm.disabled).toBe(true);
    fireEvent.click(screen.getByTestId("tonight-submit"));
    await waitFor(() => expect(api.calls.some(([m, p]) => m === "POST" && p === "/build/night")).toBe(true));
    const body = api.calls.find(([m, p]) => m === "POST" && p === "/build/night")![2] as { try_on: unknown[] };
    expect(body.try_on).toEqual([{ tool: "claude-code" }, { tool: "codex" }, { provider: "ollama", model: "qwen3" }]);
  });

  it("a tool the night's rules refuse cannot be picked, and says why", async () => {
    const box = await councilForm();
    const row = (id: string) => within(box).getAllByTestId("tonight-council-tool").find((t) => t.dataset.tool === id)!;
    const grok = row("grok");
    expect(grok.dataset.night).toBe("no");
    expect((grok.querySelector("input") as HTMLInputElement).disabled).toBe(true);
    expect(within(grok).getByTestId("tonight-council-tool-why").textContent).toBe(GROK_WHY);
    // The tools that may work at night are pickable and carry no reason.
    for (const id of ["claude-code", "codex"]) {
      expect((row(id).querySelector("input") as HTMLInputElement).disabled).toBe(false);
      expect(within(row(id)).queryByTestId("tonight-council-tool-why")).toBeNull();
    }
    // The list is the daemon's, never the plain installed list.
    expect(api.calls.some(([m, p]) => m === "GET" && p === "/build/night/council-tools")).toBe(true);
    expect(api.calls.some(([m, p]) => m === "GET" && p === "/build/app/harnesses")).toBe(false);
    // A row that does not say night: true is not offered as one.
    expect(decodeNightCouncilTools({ tools: [{ id: "codex", label: "Codex", night: "yes", why: "x" }, { label: "?" }] }))
      .toEqual([{ id: "codex", label: "Codex", night: false, why: "x" }]);
  });

  it("unticking a tool takes it out of the council", async () => {
    const box = await councilForm();
    const input = (id: string) =>
      within(box).getAllByTestId("tonight-council-tool").find((t) => t.dataset.tool === id)!.querySelector("input")!;
    fireEvent.click(input("claude-code"));
    fireEvent.click(input("codex"));
    fireEvent.click(input("claude-code"));
    expect((input("claude-code") as HTMLInputElement).checked).toBe(false);
    expect((input("codex") as HTMLInputElement).checked).toBe(true);
  });

  it("a queued council task says who is asked, tools by name", async () => {
    api.list = listOf([
      {
        id: "t1", folder: "C:\\work\\shop", words: "Fix the parser", provider: "", model: "", team: false,
        try_on: [{ tool: "claude-code" }, { tool: "codex" }], position: 1, state: "queued", thread_id: "",
        turn_id: "", branch: "", notes: [], created_at: null, updated_at: null, started_at: null, ended_at: null,
      },
    ]);
    render(<TonightList folders={["C:\\work\\shop"]} onOpenSession={vi.fn()} />);
    await screen.findByTestId("tonight-window");
    expect(within(screen.getByTestId("tonight-task-t1")).getByText(/Ask the council: Claude Code, Codex/)).toBeTruthy();
    const decoded = decodeList(api.list)!;
    expect(decoded.tasks[0].tryOn).toEqual([
      { provider: "", model: "", tool: "claude-code" },
      { provider: "", model: "", tool: "codex" },
    ]);
    expect(howItRunsWords({ provider: "", model: "", team: false, tryOn: [{ provider: "ollama", model: "qwen3" }] }, () => "Qwen 3"))
      .toBe("Ask the council: Qwen 3");
  });
});
