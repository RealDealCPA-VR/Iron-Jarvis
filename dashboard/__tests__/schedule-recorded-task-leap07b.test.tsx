/**
 * Next leaps 07-b: a schedule that runs a recorded task in the Jarvis browser
 * shows its proof on its row.
 *
 * Pinned here:
 *  - the last run's words and a Picture link to where it finished (the
 *    daemon's file route with the token, because a link cannot carry the
 *    header); a run with no picture shows no link;
 *  - Allow names every site first, and its second press sends exactly those
 *    sites to `POST /browser/jarvis/replays/{name}/allow`;
 *  - once allowed, no Allow press, the sites are named instead;
 *  - Check it posts the pre-check for the row's recording and shows its words;
 *  - a row that is not a recorded task (or names Your browser) shows nothing;
 *  - the bell: `browser.replay_finished` is read, Done is a quiet row, any
 *    other outcome is counted (nobody watched), and each carries a Picture
 *    link beside the row, never a link outside the daemon's file route.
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
    responses: {} as Record<string, unknown>,
    postAnswers: {} as Record<string, unknown>,
    FakeApiError,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: api.FakeApiError,
  API_BASE: "http://api.test",
  ijToken: () => "tok",
  get: (path: string) => {
    api.gets.push(path);
    const r = api.responses[path];
    if (r === undefined) return Promise.reject(new api.FakeApiError(`unmocked GET ${path}`, 0));
    return Promise.resolve(r);
  },
  post: (path: string, body?: unknown) => {
    api.posts.push({ path, body });
    return Promise.resolve(api.postAnswers[path] ?? {});
  },
  put: () => Promise.resolve({}),
  patch: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
  flattenDetail: (d: unknown) => String(d),
}));

import { RecordedTaskRow, pictureHref } from "@/components/schedules/RecordedTaskRow";
import { ActivityRow, BELL_ACTIVITY_TYPES, toActivity } from "@/components/NotificationBell";
import type { IJEvent } from "@/lib/types";

const STATE = "/browser/jarvis/replays/weekly-export";

afterEach(() => {
  cleanup();
  api.gets.length = 0;
  api.posts.length = 0;
  for (const k of Object.keys(api.responses)) delete api.responses[k];
  for (const k of Object.keys(api.postAnswers)) delete api.postAnswers[k];
});

const proof = {
  status: "not_proved",
  words: "Could not prove it finished: the page does not say “Report sent”.",
  picture_url: "/creative/file/browser/weekly.png",
  picture_path: "C:/home/artifacts/browser/weekly.png",
};

describe("a recorded task on a schedule's row", () => {
  it("shows the last run's words and a Picture link to where it finished", async () => {
    api.responses[STATE] = { sites: [{ host: "reports.example", allowed: true }], allowed: true };
    render(<RecordedTaskRow name="weekly-export" skill="Export my weekly report" browser="jarvis" proof={proof} />);
    expect(screen.getByTestId("recorded-task-proof-weekly-export").textContent).toContain("Could not prove it finished");
    const link = screen.getByTestId("recorded-task-picture-weekly-export") as HTMLAnchorElement;
    expect(link.getAttribute("href")).toBe("http://api.test/creative/file/browser/weekly.png?token=tok");
    await waitFor(() => expect(screen.getByTestId("recorded-task-allowed-weekly-export").textContent).toContain("reports.example"));
    // The master plan's word for this yes (G8: one word for each thing).
    expect(screen.getByTestId("recorded-task-allowed-weekly-export").textContent).toBe(
      "May run with nobody there on reports.example",
    );
    expect(screen.queryByTestId("recorded-task-allow-weekly-export")).toBeNull();
  });

  it("no picture, no link; a path that is not the file route is never linked", () => {
    expect(pictureHref("")).toBe("");
    expect(pictureHref("https://elsewhere.example/x.png")).toBe("");
    api.responses[STATE] = { sites: [], allowed: false };
    render(
      <RecordedTaskRow name="weekly-export" skill="Export my weekly report" browser="jarvis" proof={{ ...proof, picture_url: "" }} />,
    );
    expect(screen.queryByTestId("recorded-task-picture-weekly-export")).toBeNull();
  });

  it("Allow names every site, and its second press sends exactly those", async () => {
    api.responses[STATE] = {
      sites: [{ host: "reports.example", allowed: false }, { host: "files.example", allowed: true }],
      allowed: false,
    };
    render(<RecordedTaskRow name="weekly-export" skill="Export my weekly report" browser="jarvis" proof={null} />);
    const allow = await screen.findByTestId("recorded-task-allow-weekly-export");
    fireEvent.click(allow);
    await waitFor(() => expect(allow.textContent).toBe("Allow on reports.example, files.example?"));
    expect(api.posts).toEqual([]);
    fireEvent.click(allow);
    await waitFor(() => expect(api.posts.length).toBe(1));
    expect(api.posts[0]).toEqual({
      path: "/browser/jarvis/replays/weekly-export/allow",
      body: { sites: ["reports.example", "files.example"] },
    });
  });

  it("Check it posts the pre-check for the row's recording and shows its words", async () => {
    api.responses[STATE] = { sites: [{ host: "reports.example", allowed: true }], allowed: true };
    api.postAnswers["/browser/jarvis/precheck"] = { ok: false, words: "Needs you: sign in to reports.example" };
    render(<RecordedTaskRow name="weekly-export" skill="Export my weekly report" browser="jarvis" proof={null} />);
    fireEvent.click(screen.getByTestId("recorded-task-check-weekly-export"));
    await waitFor(() =>
      expect(screen.getByTestId("recorded-task-note-weekly-export").textContent).toBe("Needs you: sign in to reports.example"),
    );
    expect(api.posts).toEqual([{ path: "/browser/jarvis/precheck", body: { skill: "Export my weekly report" } }]);
  });

  it("a row that is not a recorded task shows nothing and asks nothing", () => {
    const { container } = render(
      <>
        <RecordedTaskRow name="a" skill="" browser="jarvis" proof={proof} />
        <RecordedTaskRow name="b" skill="Export my weekly report" browser="yours" proof={proof} />
        <RecordedTaskRow name="c" skill="Export my weekly report" browser="" proof={proof} />
      </>,
    );
    expect(container.textContent).toBe("");
    expect(api.gets).toEqual([]);
  });
});

describe("the bell's row for a recorded task's run", () => {
  function ev(payload: Record<string, unknown>): IJEvent {
    return { id: "e1", type: "browser.replay_finished", ts: "2026-12-04T10:00:00Z", payload } as unknown as IJEvent;
  }

  it("Done is quiet; anything else is counted; each carries its picture", () => {
    expect(BELL_ACTIVITY_TYPES).toContain("browser.replay_finished");
    const done = toActivity(ev({
      schedule: "weekly-export", status: "done", words: "Done: every check passed.",
      picture_url: "/creative/file/browser/weekly.png",
    }))!;
    expect(done.title).toBe("Recorded task done: weekly-export");
    expect(done.quiet).toBe(true);
    expect(done.attention).toBeFalsy();
    expect(done.picture).toBe("/creative/file/browser/weekly.png");
    expect(done.href).toBe("/schedules");
    for (const status of ["needs_you", "not_proved", "failed"]) {
      const row = toActivity(ev({ schedule: "weekly-export", status, words: "Step 2 did not match", picture_url: "" }))!;
      expect(row.attention).toBe(true);
      expect(row.quiet).toBeFalsy();
      expect(row.title).toBe("Recorded task needs a look: weekly-export");
      expect(row.body).toBe("Step 2 did not match");
      expect(row.picture).toBeUndefined();
    }
  });

  it("the bell's row shows Picture, linked to the daemon's file route with the token", () => {
    const item = toActivity(ev({
      schedule: "weekly-export", status: "not_proved", words: "Could not prove it finished",
      picture_url: "/creative/file/browser/weekly.png",
    }))!;
    render(<ul><ActivityRow item={item} onOpen={() => {}} testId="bell-replay" /></ul>);
    const link = screen.getByTestId("bell-replay-picture") as HTMLAnchorElement;
    expect(link.textContent).toBe("Picture");
    expect(link.getAttribute("href")).toBe("http://api.test/creative/file/browser/weekly.png?token=tok");
    cleanup();
    const none = toActivity(ev({ schedule: "weekly-export", status: "failed", words: "", picture_url: "" }))!;
    render(<ul><ActivityRow item={none} onOpen={() => {}} testId="bell-replay" /></ul>);
    expect(screen.queryByTestId("bell-replay-picture")).toBeNull();
  });

  it("never links a picture outside the daemon's file route", () => {
    const row = toActivity(ev({ schedule: "x", status: "failed", words: "", picture_url: "https://evil.example/x.png" }))!;
    expect(row.picture).toBeUndefined();
    expect(row.href).toBe("/schedules");
  });
});
