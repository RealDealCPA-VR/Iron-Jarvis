/**
 * Next leaps 28-c (R5.19): the NIGHTLY TEST on "This folder's record".
 * Under a model's lines, its own second line ("Nightly test: passed 4 of 6"),
 * the daemon's words, apart from the real work. At the panel's foot, the
 * folder's switch "Test models on this folder's past changes at night": off
 * until pressed, a press goes to `POST /build/scoreboard/nightly` (the
 * settings row, journaled) and offers Undo (`POST /undo/{action_id}`); a press
 * that fails says so and claims nothing. Where nothing can be tested at night
 * one quiet line says why instead of the switch (which stays while on); while
 * on, why the newest night tested nothing.
 */
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({
  answer: {} as Record<string, unknown>,
  posts: [] as { path: string; body: unknown }[],
  postFails: false,
}));

vi.mock("@/lib/api", () => ({
  API_BASE: "",
  ijToken: () => "",
  get: async (path: string) => {
    const r = H.answer[path];
    if (r === undefined) throw new Error(`unmocked GET ${path}`);
    return r;
  },
  post: async (path: string, body: unknown) => {
    H.posts.push({ path, body });
    if (H.postFails) throw new Error("refused");
    if (path === "/build/scoreboard/nightly") {
      const on = (body as { on: boolean }).on;
      return { on, label: "Test models on this folder's past changes at night", action_id: "act_1" };
    }
    return { ok: true };
  },
}));

import { CodingRecordPanel, NIGHTLY_FAILED } from "@/components/CodingRecordPanel";
import { decodeRecordPanel } from "@/lib/scoreboard";

const FOLDER = "C:\\code\\shop";
const PANEL_GET = `/build/scoreboard/panel?folder=${encodeURIComponent(FOLDER)}`;
const LABEL = "Test models on this folder's past changes at night";

const PANEL = {
  folder: "c:/code/shop",
  title: "This folder's record",
  rows: [
    { label: "Iron Jarvis · qwen3", words: "In this folder: kept 7 of 9", kinds: [], time: "", cost: [],
      nightly: "Nightly test: passed 4 of 6" },
    { label: "Codex · gpt-x", words: "In this folder: kept 2 of 3 (too few to judge)", kinds: [], time: "",
      cost: [], nightly: "" },
  ],
  sentence: "",
  team: [],
  team_note: "",
  note: "The record only shows the numbers; you choose the model.",
  nightly: { on: false, label: LABEL, note: "Each night while your PC is idle, …", offered: true, why: "", last: "" },
};

const CANNOT = "Nothing here can be tested at night: the nightly test gives past changes to Chat › Code's models, and none worked in this folder.";
const LAST = "No test ran here on the night of 2026-12-10: a chat was used in the last 30 minutes.";

afterEach(() => {
  cleanup();
  H.answer = {};
  H.posts = [];
  H.postFails = false;
});

describe("the nightly test's answer, decoded", () => {
  it("keeps each row's nightly line and the folder's switch; malformed reads as nothing", () => {
    const got = decodeRecordPanel(PANEL);
    expect(got.rows.map((r) => r.nightly)).toEqual(["Nightly test: passed 4 of 6", ""]);
    expect(got.nightly).toEqual({
      on: false, label: LABEL, note: "Each night while your PC is idle, …", offered: true, why: "", last: "",
    });
    // A switch the daemon does not say is offered is not offered.
    expect(decodeRecordPanel({ ...PANEL, nightly: { on: false, label: LABEL } }).nightly?.offered).toBe(false);
    expect(decodeRecordPanel({ ...PANEL, nightly: "yes" }).nightly).toBeNull();
    expect(decodeRecordPanel({ ...PANEL, nightly: { on: true } }).nightly).toBeNull();
  });
});

describe("the panel", () => {
  it("shows the nightly line apart, under its own model only", async () => {
    H.answer[PANEL_GET] = PANEL;
    render(<CodingRecordPanel folder={FOLDER} open onClose={() => {}} />);
    const lines = await screen.findAllByTestId("record-panel-nightly");
    expect(lines.map((l) => l.textContent)).toEqual(["Nightly test: passed 4 of 6"]);
    const rows = screen.getAllByTestId("record-panel-row");
    expect(rows[0].textContent).toContain("Nightly test: passed 4 of 6");
    expect(rows[1].textContent).not.toContain("Nightly test");
  });

  it("turns the nightly test on for this folder, then Undo puts it back", async () => {
    H.answer[PANEL_GET] = PANEL;
    render(<CodingRecordPanel folder={FOLDER} open onClose={() => {}} />);
    const toggle = (await screen.findByTestId("record-panel-nightly-toggle")) as HTMLInputElement;
    expect(screen.getByTestId("record-panel-nightly-switch").textContent).toContain(LABEL);
    expect(toggle.checked).toBe(false);
    fireEvent.click(toggle);
    const undo = await screen.findByTestId("record-panel-nightly-undo");
    expect(H.posts).toEqual([{ path: "/build/scoreboard/nightly", body: { folder: FOLDER, on: true } }]);
    expect((screen.getByTestId("record-panel-nightly-toggle") as HTMLInputElement).checked).toBe(true);
    fireEvent.click(undo);
    await waitFor(() => expect(screen.queryByTestId("record-panel-nightly-undo")).toBeNull());
    expect(H.posts[1]).toEqual({ path: "/undo/act_1", body: {} });
    expect((screen.getByTestId("record-panel-nightly-toggle") as HTMLInputElement).checked).toBe(false);
  });

  it("a press that fails says so and leaves the switch as it was", async () => {
    H.answer[PANEL_GET] = PANEL;
    H.postFails = true;
    render(<CodingRecordPanel folder={FOLDER} open onClose={() => {}} />);
    fireEvent.click(await screen.findByTestId("record-panel-nightly-toggle"));
    expect((await screen.findByTestId("record-panel-nightly-failed")).textContent).toBe(NIGHTLY_FAILED);
    expect((screen.getByTestId("record-panel-nightly-toggle") as HTMLInputElement).checked).toBe(false);
    expect(screen.queryByTestId("record-panel-nightly-undo")).toBeNull();
  });

  it("where nothing can be tested at night, one quiet line says why instead of the switch", async () => {
    H.answer[PANEL_GET] = { ...PANEL, nightly: { ...PANEL.nightly, offered: false, note: "", why: CANNOT } };
    render(<CodingRecordPanel folder={FOLDER} open onClose={() => {}} />);
    expect((await screen.findByTestId("record-panel-nightly-why")).textContent).toBe(CANNOT);
    expect(screen.queryByTestId("record-panel-nightly-switch")).toBeNull();
    expect(screen.queryByTestId("record-panel-nightly-toggle")).toBeNull();
  });

  it("while it is on, why the newest night tested nothing shows under the switch", async () => {
    H.answer[PANEL_GET] = { ...PANEL, nightly: { ...PANEL.nightly, on: true, last: LAST } };
    render(<CodingRecordPanel folder={FOLDER} open onClose={() => {}} />);
    expect((await screen.findByTestId("record-panel-nightly-last")).textContent).toBe(LAST);
    expect(screen.getByTestId("record-panel-nightly-switch").textContent).toContain(LAST);
    expect(screen.queryByTestId("record-panel-nightly-why")).toBeNull();
  });

  it("on where nothing can be tested any more: the switch stays, to turn it off, and says why", async () => {
    H.answer[PANEL_GET] = { ...PANEL, nightly: { ...PANEL.nightly, on: true, offered: false, note: "", why: CANNOT } };
    render(<CodingRecordPanel folder={FOLDER} open onClose={() => {}} />);
    const toggle = (await screen.findByTestId("record-panel-nightly-toggle")) as HTMLInputElement;
    expect(toggle.checked).toBe(true);
    expect(screen.getByTestId("record-panel-nightly-why").textContent).toBe(CANNOT);
    fireEvent.click(toggle);
    await screen.findByTestId("record-panel-nightly-undo");
    expect(H.posts).toEqual([{ path: "/build/scoreboard/nightly", body: { folder: FOLDER, on: false } }]);
  });

  it("has no switch when the folder has nothing on record", async () => {
    H.answer[PANEL_GET] = { ...PANEL, rows: [] };
    render(<CodingRecordPanel folder={FOLDER} open onClose={() => {}} />);
    await screen.findByTestId("record-panel-empty");
    expect(screen.queryByTestId("record-panel-nightly-switch")).toBeNull();
    expect(screen.queryByTestId("record-panel-nightly-why")).toBeNull();
  });
});
