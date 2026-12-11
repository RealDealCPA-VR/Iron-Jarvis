/**
 * 22-d (R5.13): "Check this folder" on a Build terminal
 * (components/terminal/PaneCheck.tsx; the daemon's terminals/folder_check.py).
 *
 *  - The header's press shows only while the activity row OFFERS it; nothing
 *    is sent until it is pressed (it never runs by itself).
 *  - The press posts `/terminals/{id}/check` with no body; the side line then
 *    shows the daemon's own line: the command first ("Run `…` in this
 *    folder?") with Run and Not now, Run sending EXACTLY the command shown.
 *  - A running check has Stop; a finished line has ×; a refused press says
 *    the daemon's sentence.
 *
 * TerminalPane cannot mount in jsdom (xterm): its call sites are SOURCE-PINNED
 * (CRLF normalised); the press, the line and the hook mount for real.
 */

import React from "react";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const hooks = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    cancelled = false;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    FakeApiError,
    calls: [] as Array<{ path: string; body: unknown }>,
    results: {} as Record<string, unknown>,
    fail: {} as Record<string, { status: number; message: string }>,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: hooks.FakeApiError,
  post: (path: string, body?: unknown) => {
    hooks.calls.push({ path, body });
    const f = hooks.fail[path];
    if (f) return Promise.reject(new hooks.FakeApiError(f.message, f.status));
    return Promise.resolve(hooks.results[path] ?? {});
  },
}));

import {
  CHECK_FOLDER_WORDS,
  CheckFolderButton,
  PaneCheckLine,
  paneCheckOf,
  usePaneCheck,
  type PaneCheck,
} from "@/components/terminal/PaneCheck";

function Harness({ polled }: { polled: PaneCheck | null }) {
  const c = usePaneCheck("t1", polled);
  return (
    <div>
      {c.view?.offer ? <CheckFolderButton paneId="t1" busy={c.busy} onPress={c.press} /> : null}
      <PaneCheckLine
        paneId="t1"
        view={c.view}
        busy={c.busy}
        error={c.error}
        onRun={c.run}
        onStop={c.stop}
        onDismiss={c.dismiss}
      />
    </div>
  );
}

const CMD = "npm test";
const ASK = { check: { state: "ask", command: CMD, line: `Run \`${CMD}\` in this folder?`, detail: "Iron Jarvis runs it once." } };
const CHECKING = { check: { state: "checking", command: CMD, line: `Iron Jarvis is checking this folder: running \`${CMD}\`.` } };

beforeEach(() => {
  hooks.calls.length = 0;
  hooks.results = {};
  hooks.fail = {};
});
afterEach(() => cleanup());

describe("the offer", () => {
  it("shows the press only while the row offers it, and sends nothing by itself", () => {
    const { rerender } = render(<Harness polled={null} />);
    expect(screen.queryByText(CHECK_FOLDER_WORDS)).toBeNull();
    rerender(<Harness polled={{ offer: true }} />);
    expect(screen.getByTestId("pane-check-press-t1").textContent).toContain(CHECK_FOLDER_WORDS);
    rerender(<Harness polled={null} />);
    expect(screen.queryByTestId("pane-check-press-t1")).toBeNull();
    expect(hooks.calls).toEqual([]);
  });

  it("reads only the daemon's shape", () => {
    expect(paneCheckOf({ check: { offer: true } })).toEqual({ offer: true });
    expect(paneCheckOf({ check: { offer: "yes" } })).toBeNull();
    expect(paneCheckOf({ check: { state: "done" } })).toBeNull(); // no line, nothing drawn
    expect(paneCheckOf({})).toBeNull();
    expect(paneCheckOf(null)).toBeNull();
  });
});

describe("the press", () => {
  it("shows the command first, and Run sends exactly that command", async () => {
    hooks.results["/terminals/t1/check"] = ASK;
    render(<Harness polled={{ offer: true }} />);
    fireEvent.click(screen.getByTestId("pane-check-press-t1"));
    await waitFor(() => expect(screen.getByTestId("pane-check-line-t1").textContent).toContain(`Run \`${CMD}\` in this folder?`));
    expect(hooks.calls).toEqual([{ path: "/terminals/t1/check", body: undefined }]);
    hooks.results["/terminals/t1/check"] = CHECKING;
    fireEvent.click(screen.getByTestId("pane-check-run-t1"));
    await waitFor(() => expect(screen.getByTestId("pane-check-stop-t1")).toBeTruthy());
    expect(hooks.calls[1]).toEqual({ path: "/terminals/t1/check", body: { command: CMD } });
    expect(screen.queryByTestId("pane-check-press-t1")).toBeNull();
  });

  it("Not now takes the question away", async () => {
    hooks.results["/terminals/t1/check/dismiss"] = { check: null };
    render(<Harness polled={ASK.check as PaneCheck} />);
    fireEvent.click(screen.getByTestId("pane-check-not-now-t1"));
    await waitFor(() => expect(screen.queryByTestId("pane-check-line-t1")).toBeNull());
    expect(hooks.calls).toEqual([{ path: "/terminals/t1/check/dismiss", body: undefined }]);
  });

  it("Stop stops the running check", async () => {
    hooks.results["/terminals/t1/check/stop"] = { stopped: true, check: CHECKING.check };
    render(<Harness polled={CHECKING.check as PaneCheck} />);
    fireEvent.click(screen.getByTestId("pane-check-stop-t1"));
    await waitFor(() => expect(hooks.calls).toEqual([{ path: "/terminals/t1/check/stop", body: undefined }]));
  });

  it("draws the finished line as the daemon wrote it, with ×", () => {
    const line = "Checked by Iron Jarvis: 1 test ran, 0 passed. 1 new file: `test_new.py`.";
    render(<Harness polled={{ state: "done", line, tests: "failed" }} />);
    expect(screen.getByTestId("pane-check-line-t1").textContent).toContain(line);
    expect(screen.getByTestId("pane-check-close-t1")).toBeTruthy();
    expect(screen.queryByTestId("pane-check-run-t1")).toBeNull();
  });

  it("a refused Run says the daemon's sentence", async () => {
    const said = "This folder now proposes another test command, so that one did not run.";
    hooks.fail["/terminals/t1/check"] = { status: 409, message: said };
    render(<Harness polled={ASK.check as PaneCheck} />);
    fireEvent.click(screen.getByTestId("pane-check-run-t1"));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe(said));
  });
});

describe("the terminal draws it (source-pinned)", () => {
  const read = (p: string) => readFileSync(join(__dirname, "..", p), "utf8").replace(/\r\n/g, "\n");

  it("TerminalPane offers the press in its header and the line under it", () => {
    const src = read("components/terminal/TerminalPane.tsx");
    expect(src).toContain("const folderCheck = usePaneCheck(info.id, paneCheck);");
    expect(src).toMatch(/folderCheck\.view\?\.offer \? \(\n\s*<CheckFolderButton/);
    expect(src).toMatch(/<PaneToolsNote [^\n]*\/>\n\s*<PaneCheckLine\n\s*paneId=\{info\.id\}\n\s*view=\{folderCheck\.view\}/);
  });

  it("the Build page hands each terminal its row's check", () => {
    expect(read("app/terminals/page.tsx")).toContain("paneCheck={paneCheckOf(act)}");
  });
});
