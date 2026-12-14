/**
 * Next leaps 28-b (R4.32): "This folder's record", the panel a quiet press
 * opens from BOTH model menus of a coding session (Build › Code's
 * ModelPicker, Chat › Code's ModelMenu). It reads
 * `GET /build/scoreboard/panel?folder=` once each time it opens and shows
 * the daemon's own words: the comparison sentence when there is one, each
 * tool and model with its split by kind of work, the usual time and cost of
 * a kept piece, and the model team's members. Every figure on it carries its
 * count. The press is there only when the folder has a record, and never in
 * the chat's own menu.
 */
import React, { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => ({
  gets: [] as string[],
  answer: {} as Record<string, unknown>,
}));

vi.mock("@/lib/api", () => ({
  API_BASE: "",
  ijToken: () => "",
  get: async (path: string) => {
    H.gets.push(path);
    const r = H.answer[path];
    if (r === undefined) throw new Error(`unmocked GET ${path}`);
    return r;
  },
}));

import { ModelPicker, type PickerChoice } from "@/components/buildCode/ModelPicker";
import { ModelMenu, modelTriggerOf } from "@/components/chat/ModelMenu";
import { decodeCodingTools } from "@/lib/buildApp";
import { decodeRecordPanel } from "@/lib/scoreboard";
import type { ModelOption } from "@/lib/types";

const FOLDER = "C:\\code\\shop";
const MENU_GET = `/build/scoreboard?folder=${encodeURIComponent(FOLDER)}`;
const PANEL_GET = `/build/scoreboard/panel?folder=${encodeURIComponent(FOLDER)}`;
const SENTENCE = "Here, Codex's work was kept more often than Claude Code's (9 of 10 against 2 of 10).";

const RECORD = {
  folder: "c:/code/shop",
  min_samples: 5,
  rows: [
    { surface: "tool", tool: "codex", provider: "", model: "gpt-6-astra", kept: 9, thrown: 1, undecided: 0,
      passed: 0, failed: 0, samples: 10, words: "In this folder: kept 9 of 10" },
    { surface: "code", tool: "jarvis", provider: "anthropic", model: "claude-haiku-4-5", kept: 1, thrown: 0,
      undecided: 0, passed: 1, failed: 0, samples: 1,
      words: "In this folder: kept 1 of 1 (too few to judge), passed its checks 1 of 1" },
  ],
};

const PANEL = {
  folder: "c:/code/shop",
  title: "This folder's record",
  rows: [
    {
      label: "Codex · gpt-6-astra",
      words: "In this folder: kept 9 of 10",
      kinds: [
        { kind: "fix", words: "Small fix: kept 6 of 6" },
        { kind: "feature", words: "Feature: kept 3 of 4 (too few to judge)" },
      ],
      time: "Usual time for a kept piece: 4 min (9 pieces)",
      cost: [
        "Pay per use: usually $0.12 a kept piece, estimated (4 pieces)",
        "Your plan: usually 45,000 tokens a kept piece (5 pieces)",
      ],
    },
    { label: "Claude Code · opus", words: "In this folder: kept 2 of 10", kinds: [], time: "", cost: [] },
  ],
  sentence: SENTENCE,
  team: [{ name: "quick", model: "ollama/qwen3", roles: [{ role: "code", label: "Writing code", words: "good (4 of 5 passed)" }] }],
  team_note: "The model team's members, from their work in every folder:",
  note: "The record only shows the numbers; you choose the model.",
};

const TOOLS = decodeCodingTools({
  harnesses: [
    {
      id: "codex", label: "Codex", installed: true, signed_in: true,
      modes: [{ id: "ask", label: "Ask first" }],
      models: [{ id: "gpt-6-astra", label: "GPT-6 Astra" }],
      efforts: [],
    },
  ],
});

function Picker({ folder }: { folder?: string | null }) {
  const [value, setValue] = useState<PickerChoice>({ tool: "codex", model: "gpt-6-astra", effort: "" });
  return (
    <ModelPicker
      tools={TOOLS}
      value={value}
      onChange={(field, next) => setValue((v) => ({ ...v, [field]: next }))}
      testId="p"
      recordFolder={folder}
    />
  );
}

const opt = (provider: string, model: string): ModelOption =>
  ({ provider, model, kind: "api", available: true, inherited_from: null }) as ModelOption;
const MODELS: ModelOption[] = [opt("anthropic", "claude-haiku-4-5")];

function Menu({ folder }: { folder?: string | null }) {
  const [open, setOpen] = useState(false);
  const [choice, setChoice] = useState("anthropic::claude-haiku-4-5");
  return (
    <ModelMenu
      open={open}
      onOpenChange={setOpen}
      choice={choice}
      models={MODELS}
      trigger={modelTriggerOf(choice, MODELS, "", "")}
      onPick={(v) => setChoice(v)}
      recordFolder={folder}
    />
  );
}

afterEach(() => {
  cleanup();
  H.gets.length = 0;
  for (const k of Object.keys(H.answer)) delete H.answer[k];
});

async function flush() {
  for (let i = 0; i < 3; i++) {
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
  }
}

/** Every figure the panel shows: each line that holds a number holds it as
 *  a count ("N of M", "(N pieces)", "(1 piece)"), never a percentage. */
function everyFigureHasItsCount(dialog: HTMLElement) {
  // (A tool's or a member's name may hold digits: a model's name is not a figure.)
  const names = '[data-testid="record-panel-label"], [data-testid="record-panel-member-name"]';
  const lines = Array.from(dialog.querySelectorAll("p"))
    .filter((p) => !p.matches(names))
    .map((p) => p.textContent ?? "");
  const withNumbers = lines.filter((t) => /\d/.test(t));
  expect(withNumbers.length).toBeGreaterThan(4);
  for (const t of withNumbers) {
    expect(t).not.toMatch(/%/);
    expect(t).not.toMatch(/\bbest\b/i);
    expect(t).toMatch(/\d+ of \d+|\(\d+ pieces?\)/);
  }
}

function expectThePanel(dialog: HTMLElement) {
  expect(within(dialog).getByTestId("record-panel-sentence").textContent).toBe(SENTENCE);
  const rows = within(dialog).getAllByTestId("record-panel-row");
  expect(rows).toHaveLength(2);
  expect(within(rows[0]).getByText("Codex · gpt-6-astra")).toBeTruthy();
  expect(within(rows[0]).getAllByTestId("record-panel-line").map((l) => l.textContent)).toEqual([
    "Small fix: kept 6 of 6",
    "Feature: kept 3 of 4 (too few to judge)",
    "Usual time for a kept piece: 4 min (9 pieces)",
    "Pay per use: usually $0.12 a kept piece, estimated (4 pieces)",
    "Your plan: usually 45,000 tokens a kept piece (5 pieces)",
  ]);
  const member = within(dialog).getByTestId("record-panel-member");
  expect(member.textContent).toContain("quick");
  expect(member.textContent).toContain("Writing code: good (4 of 5 passed)");
  everyFigureHasItsCount(dialog);
}

describe("the panel's answer, decoded", () => {
  it("keeps only what it can show and reads anything malformed as nothing", () => {
    const got = decodeRecordPanel({ ...PANEL, rows: [...PANEL.rows, { label: "x", words: "" }, 7], team: [null, { name: "" }] });
    expect(got.rows).toHaveLength(2);
    expect(got.rows[0].kinds).toEqual(["Small fix: kept 6 of 6", "Feature: kept 3 of 4 (too few to judge)"]);
    expect(got.team).toEqual([]);
    // 28-c (moved on purpose): the answer also carries the nightly test's switch, none here.
    expect(decodeRecordPanel(null)).toEqual({
      folder: "", rows: [], sentence: "", team: [], teamNote: "", note: "", nightly: null,
    });
  });
});

describe("Build › Code's model picker", () => {
  it("opens the panel from the menu, reads it once, and shows every figure with its count", async () => {
    H.answer[MENU_GET] = RECORD;
    H.answer[PANEL_GET] = PANEL;
    render(<Picker folder={FOLDER} />);
    fireEvent.click(screen.getByTestId("p-tool"));
    const door = await screen.findByTestId("p-record-open");
    expect(door.textContent).toBe("This folder's record");
    expect(H.gets).toEqual([MENU_GET]); // the panel is read only when opened
    fireEvent.click(door);
    expect(screen.queryByTestId("p-tool-menu")).toBeNull(); // the menu gives way to it
    const dialog = await screen.findByRole("dialog", { name: "This folder's record" });
    await waitFor(() => expect(within(dialog).queryByTestId("record-panel-loading")).toBeNull());
    expectThePanel(dialog);
    expect(H.gets).toEqual([MENU_GET, PANEL_GET]);
    fireEvent.click(within(dialog).getByTestId("record-panel-close"));
    expect(screen.queryByRole("dialog", { name: "This folder's record" })).toBeNull();
    expect(document.activeElement).toBe(screen.getByTestId("p-tool"));
    await flush();
    expect(H.gets).toEqual([MENU_GET, PANEL_GET]); // nothing read while closed
  });

  it("has no press when the folder has no record, or no folder", async () => {
    H.answer[MENU_GET] = { ...RECORD, rows: [] };
    render(<Picker folder={FOLDER} />);
    fireEvent.click(screen.getByTestId("p-tool"));
    await waitFor(() => expect(H.gets).toEqual([MENU_GET]));
    await flush();
    expect(screen.queryByTestId("p-record-open")).toBeNull();
    cleanup();
    render(<Picker folder={null} />);
    fireEvent.click(screen.getByTestId("p-tool"));
    await flush();
    expect(screen.queryByTestId("p-record-open")).toBeNull();
  });

  it("a panel read that fails says so, and claims nothing", async () => {
    H.answer[MENU_GET] = RECORD;
    render(<Picker folder={FOLDER} />);
    fireEvent.click(screen.getByTestId("p-tool"));
    fireEvent.click(await screen.findByTestId("p-record-open"));
    const dialog = await screen.findByRole("dialog", { name: "This folder's record" });
    expect((await within(dialog).findByTestId("record-panel-failed")).textContent).toBe(
      "The record could not be read just now.",
    );
    expect(within(dialog).queryByTestId("record-panel-row")).toBeNull();
  });
});

function openMenu() {
  fireEvent.click(screen.getByTitle("Switch model"));
  return screen.getByTestId("model-menu");
}

describe("Chat › Code's model menu", () => {
  it("opens the same panel from its own press", async () => {
    H.answer[MENU_GET] = RECORD;
    H.answer[PANEL_GET] = PANEL;
    render(<Menu folder={FOLDER} />);
    const menu = openMenu();
    const door = await within(menu).findByTestId("model-record-open");
    expect(door.textContent).toBe("This folder's record");
    fireEvent.click(door);
    expect(screen.queryByTestId("model-menu")).toBeNull();
    const dialog = await screen.findByRole("dialog", { name: "This folder's record" });
    await waitFor(() => expect(within(dialog).queryByTestId("record-panel-loading")).toBeNull());
    expectThePanel(dialog);
    expect(H.gets).toEqual([MENU_GET, PANEL_GET]);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "This folder's record" })).toBeNull();
  });

  it("has no press when the folder has no record yet", async () => {
    H.answer[MENU_GET] = { ...RECORD, rows: [] };
    render(<Menu folder={FOLDER} />);
    openMenu();
    await waitFor(() => expect(H.gets).toEqual([MENU_GET]));
    await flush();
    expect(screen.queryByTestId("model-record-open")).toBeNull();
  });

  it("the chat's own menu has no press and reads nothing", async () => {
    H.answer[MENU_GET] = RECORD;
    render(<Menu />);
    openMenu();
    await flush();
    expect(screen.queryByTestId("model-record-open")).toBeNull();
    expect(H.gets).toEqual([]);
  });
});
