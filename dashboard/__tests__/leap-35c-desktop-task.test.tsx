/**
 * Next leaps 35-c: a recorded task in a program's window, on a schedule's row,
 * and "May run with nobody there" in Settings › Programs.
 *
 * The daemon's half (both yeses every run, the steps re-found by role and
 * name, the risk door, the picture) is pinned by tests/test_leap35c_*.py.
 * Here:
 *  - the row shows the last run's words and a Picture link to where it
 *    finished (the daemon's file route with the token); no picture, no link;
 *  - Allow names every program first, and its second press sends exactly
 *    those programs to `POST /desktop/replays/{name}/allow`, with the version
 *    of the task the row showed; refused (the task changed since), the row
 *    reads the task again and says why;
 *  - once allowed, no Allow press, the programs are named instead;
 *  - until it is allowed, each typing step is said with the text it types
 *    every time (from the daemon's own read of the saved task), so it is
 *    read before Allow; once allowed, that line is gone;
 *  - Check it posts the pre-check for the row's task and shows its words;
 *  - a row that runs no desktop task shows nothing and asks nothing;
 *  - Settings shows "May run with nobody there" with Turn off (two presses),
 *    which sends `{unattended: false}`; nothing there turns it on.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const api = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    gets: [] as string[],
    posts: [] as { path: string; body: unknown }[],
    patches: [] as { path: string; body: unknown }[],
    responses: {} as Record<string, unknown>,
    postAnswers: {} as Record<string, unknown>,
    postErrors: {} as Record<string, string>,
    FakeApiError,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: api.FakeApiError,
  API_BASE: "http://api.test",
  ijToken: () => "tok",
  wsUrl: (p: string) => `ws://api.test${p}`,
  api: () => Promise.resolve({}),
  get: (path: string) => {
    api.gets.push(path);
    const r = api.responses[path];
    if (r === undefined) return Promise.reject(new api.FakeApiError(`unmocked GET ${path}`, 0));
    return Promise.resolve(r);
  },
  post: (path: string, body?: unknown) => {
    api.posts.push({ path, body });
    const refused = api.postErrors[path];
    if (refused !== undefined) return Promise.reject(new api.FakeApiError(refused, 409));
    return Promise.resolve(api.postAnswers[path] ?? {});
  },
  patch: (path: string, body?: unknown) => {
    api.patches.push({ path, body });
    return Promise.resolve({});
  },
  put: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
  flattenDetail: (d: unknown) => String(d),
}));

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

import { DesktopTaskRow } from "@/components/schedules/DesktopTaskRow";
import { DesktopPrograms } from "@/components/settings/DesktopPrograms";

const STATE = "/desktop/replays/weekly-note";
const NOTEPAD = "c:\\programs\\notepad\\notepad.exe";

afterEach(() => {
  cleanup();
  api.gets.length = 0;
  api.posts.length = 0;
  api.patches.length = 0;
  for (const k of Object.keys(api.responses)) delete api.responses[k];
  for (const k of Object.keys(api.postAnswers)) delete api.postAnswers[k];
  for (const k of Object.keys(api.postErrors)) delete api.postErrors[k];
});

const proof = {
  status: "done",
  words: "Done: the window shows “note for the team”; the window's title contains “Notepad”.",
  picture_url: "/creative/file/desktop/dreplay-1/proof",
  picture_path: "C:/home/artifacts/desktop/proof.png",
};

describe("a recorded task in a program's window on a schedule's row", () => {
  it("shows the last run's words and a Picture link to where it finished", async () => {
    api.responses[STATE] = { programs: [{ path: NOTEPAD, name: "Notepad", may_act: true, allowed: true }], allowed: true };
    render(<DesktopTaskRow name="weekly-note" task="Weekly note" proof={proof} />);
    expect(screen.getByTestId("desktop-task-proof-weekly-note").textContent).toContain("Done: the window shows");
    const link = screen.getByTestId("desktop-task-picture-weekly-note") as HTMLAnchorElement;
    expect(link.getAttribute("href")).toBe("http://api.test/creative/file/desktop/dreplay-1/proof?token=tok");
    await waitFor(() =>
      expect(screen.getByTestId("desktop-task-allowed-weekly-note").textContent).toBe(
        "May run with nobody there in Notepad",
      ),
    );
    expect(screen.queryByTestId("desktop-task-allow-weekly-note")).toBeNull();
    expect(screen.getByTestId("desktop-task-weekly-note").textContent).toContain(
      "Runs the recorded task “Weekly note” in Notepad.",
    );
  });

  it("no picture, no link", () => {
    api.responses[STATE] = { programs: [], allowed: false };
    render(<DesktopTaskRow name="weekly-note" task="Weekly note" proof={{ ...proof, picture_url: "" }} />);
    expect(screen.queryByTestId("desktop-task-picture-weekly-note")).toBeNull();
  });

  it("Allow names every program, and its second press sends exactly those", async () => {
    api.responses[STATE] = {
      programs: [
        { path: NOTEPAD, name: "Notepad", may_act: true, allowed: false },
        { path: "c:\\programs\\sheets\\sheets.exe", name: "Sheets", may_act: true, allowed: true },
      ],
      steps_hash: "a1b2c3",
      allowed: false,
    };
    render(<DesktopTaskRow name="weekly-note" task="Weekly note" proof={null} />);
    const allow = await screen.findByTestId("desktop-task-allow-weekly-note");
    fireEvent.click(allow);
    await waitFor(() => expect(allow.textContent).toBe("Allow in Notepad, Sheets?"));
    expect(api.posts).toEqual([]);
    fireEvent.click(allow);
    await waitFor(() => expect(api.posts.length).toBe(1));
    expect(api.posts[0]).toEqual({
      path: "/desktop/replays/weekly-note/allow",
      body: { programs: [NOTEPAD, "c:\\programs\\sheets\\sheets.exe"], steps_hash: "a1b2c3" },
    });
  });

  it("Allow refused because the task changed reads the task again and says why", async () => {
    const shown = {
      programs: [{ path: NOTEPAD, name: "Notepad", may_act: true, allowed: false }],
      steps: [{ n: 1, kind: "type", words: "type “Weekly note for the team” in the document “Text editor” in Notepad" }],
      steps_hash: "version-one",
      allowed: false,
    };
    api.responses[STATE] = shown;
    const changed = "The task changed since its row showed it, so this yes was not kept. Read its steps again on the row, then Allow. Nothing was changed.";
    api.postErrors["/desktop/replays/weekly-note/allow"] = changed;
    render(<DesktopTaskRow name="weekly-note" task="Weekly note" proof={null} />);
    const allow = await screen.findByTestId("desktop-task-allow-weekly-note");
    // The task is replaced meanwhile: the daemon now holds another version.
    api.responses[STATE] = {
      ...shown,
      steps: [{ n: 1, kind: "type", words: "type “Another text” in the document “Text editor” in Notepad" }],
      steps_hash: "version-two",
    };
    fireEvent.click(allow);
    await waitFor(() => expect(allow.textContent).toBe("Allow in Notepad?"));
    fireEvent.click(allow);
    await waitFor(() => expect(screen.getByTestId("desktop-task-note-weekly-note").textContent).toBe(changed));
    expect(api.posts[0].body).toEqual({ programs: [NOTEPAD], steps_hash: "version-one" });
    await waitFor(() =>
      expect(screen.getByTestId("desktop-task-typing-weekly-note").textContent).toBe(
        "Step 1: type “Another text” in the document “Text editor” in Notepad.",
      ),
    );
    expect(api.gets.filter((g) => g === STATE).length).toBe(2);
  });

  it("says each typing step with its text before Allow, and not once allowed", async () => {
    const steps = [
      { n: 1, kind: "type", words: "type “Weekly note for the team” in the document “Text editor” in Notepad" },
      { n: 2, kind: "press", words: "press the menu item “Word wrap” in Notepad" },
    ];
    api.responses[STATE] = {
      programs: [{ path: NOTEPAD, name: "Notepad", may_act: true, allowed: false }],
      steps,
      allowed: false,
    };
    render(<DesktopTaskRow name="weekly-note" task="Weekly note" proof={null} />);
    const typing = await screen.findByTestId("desktop-task-typing-weekly-note");
    expect(typing.textContent).toBe(
      "Step 1: type “Weekly note for the team” in the document “Text editor” in Notepad.",
    );
    expect(screen.getByTestId("desktop-task-allow-weekly-note")).toBeTruthy();
    expect(api.posts).toEqual([]);
    cleanup();
    api.responses[STATE] = {
      programs: [{ path: NOTEPAD, name: "Notepad", may_act: true, allowed: true }],
      steps,
      allowed: true,
    };
    render(<DesktopTaskRow name="weekly-note" task="Weekly note" proof={null} />);
    await screen.findByTestId("desktop-task-allowed-weekly-note");
    expect(screen.queryByTestId("desktop-task-typing-weekly-note")).toBeNull();
  });

  it("Check it posts the pre-check for the row's task and shows its words", async () => {
    api.responses[STATE] = { programs: [{ path: NOTEPAD, name: "Notepad", allowed: true }], allowed: true };
    api.postAnswers["/desktop/precheck"] = { ok: false, words: "Notepad has no window open. Open it, then check again." };
    render(<DesktopTaskRow name="weekly-note" task="Weekly note" proof={null} />);
    fireEvent.click(screen.getByTestId("desktop-task-check-weekly-note"));
    await waitFor(() =>
      expect(screen.getByTestId("desktop-task-note-weekly-note").textContent).toBe(
        "Notepad has no window open. Open it, then check again.",
      ),
    );
    expect(api.posts).toEqual([{ path: "/desktop/precheck", body: { task: "Weekly note" } }]);
  });

  it("a row that runs no desktop task shows nothing and asks nothing", () => {
    const { container } = render(
      <>
        <DesktopTaskRow name="a" task="" proof={proof} />
        <DesktopTaskRow name="b" task={undefined} proof={proof} />
        <DesktopTaskRow name="c" task={42} proof={proof} />
      </>,
    );
    expect(container.textContent).toBe("");
    expect(api.gets).toEqual([]);
  });
});

describe("May run with nobody there, in Settings › Programs", () => {
  function programs(unattended: boolean, access = "act") {
    api.responses["/desktop/programs"] = {
      available: true,
      programs: [{
        program_path: NOTEPAD, publisher: "Example Software", name: "Notepad", access,
        last_used_at: null, unattended,
      }],
      never: [],
      never_yours: [],
    };
  }

  it("is shown with Turn off, which takes two presses and sends unattended false only", async () => {
    programs(true);
    render(<DesktopPrograms />);
    const line = await screen.findByTestId("desktop-program-nobody-notepad.exe");
    expect(line.textContent).toContain("May run with nobody there");
    const off = screen.getByTestId("desktop-program-nobody-off-notepad.exe");
    fireEvent.click(off);
    await waitFor(() => expect(off.textContent).toBe("Stop that?"));
    expect(api.patches).toEqual([]);
    fireEvent.click(off);
    await waitFor(() => expect(api.patches.length).toBe(1));
    expect(api.patches[0]).toEqual({ path: "/desktop/programs", body: { path: NOTEPAD, unattended: false } });
  });

  it("is not shown, and nothing turns it on, when the program does not have it", async () => {
    programs(false);
    render(<DesktopPrograms />);
    await screen.findByTestId("desktop-program-notepad.exe");
    expect(screen.queryByTestId("desktop-program-nobody-notepad.exe")).toBeNull();
    expect(document.body.textContent).not.toContain("nobody there");
  });
});
