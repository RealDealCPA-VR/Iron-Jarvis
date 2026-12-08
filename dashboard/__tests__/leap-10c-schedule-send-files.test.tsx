/**
 * 10-c (R4.35): "Send its files to my phone" on a schedule.
 *
 * Pinned against the WIRE (routes/system.py PATCH + scheduling/knobs.py):
 *  - the box is off unless ticked; ticked, create posts `payload.send_files: true`;
 *  - ANTI-VACUITY: untouched, the POST body is exactly today's (no `send_files`);
 *  - Edit reads the row's `send_files`, sends `payload_set.send_files` when it
 *    is ticked and `payload_unset: ["send_files"]` when it is cleared, and
 *    nothing when it is left alone.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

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
    posts: [] as { path: string; body: unknown }[],
    patches: [] as { path: string; body: unknown }[],
    responses: {} as Record<string, unknown>,
    FakeApiError,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: api.FakeApiError,
  API_BASE: "http://api.test",
  ijToken: () => "tok",
  get: (path: string) => {
    const r = api.responses[path];
    if (r === undefined) return Promise.reject(new api.FakeApiError(`unmocked GET ${path}`, 0));
    return Promise.resolve(r);
  },
  post: (path: string, body?: unknown) => {
    api.posts.push({ path, body });
    return Promise.resolve({});
  },
  patch: (path: string, body?: unknown) => {
    api.patches.push({ path, body });
    return Promise.resolve({});
  },
  put: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
}));

vi.mock("next/link", async () => {
  const { createElement } = await import("react");
  return {
    default: ({ href, children, ...rest }: { href: string; children?: React.ReactNode }) =>
      createElement("a", { href, ...rest }, children),
  };
});
vi.mock("@/components/motion", () => ({
  PageShell: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
  Reveal: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));
vi.mock("@/components/PageHeader", () => ({
  PageHeader: ({ title }: { title: string }) => <h1>{title}</h1>,
}));

import SchedulesPage from "@/app/schedules/page";
import { SEND_FILES_HELP, SEND_FILES_LABEL, SEND_FILES_SILENT_WORDS, SENDS_FILES_WORDS } from "@/lib/phoneFiles";
import type { Schedule } from "@/lib/types";

afterEach(() => {
  cleanup();
  api.posts = [];
  api.patches = [];
  api.responses = {};
});

function row(over: Partial<Schedule> = {}): Schedule {
  return {
    name: "nightly",
    cron: "0 2 * * *",
    kind: "task",
    enabled: true,
    next_run: null,
    last_run: null,
    trigger_type: "cron",
    payload_json: JSON.stringify({ task: "Make the March spreadsheet." }),
    skills: [],
    workspace_root: "",
    context_from: "",
    script: null,
    skip_memory: false,
    send_files: false,
    ...over,
  } as Schedule;
}

function mountPage(schedules: Schedule[] = []) {
  api.responses["/schedules"] = { schedules };
  api.responses["/workflows"] = { workflows: [] };
  api.responses["/projects"] = { projects: [] };
  api.responses["/comm/channels"] = { channels: [] };
  api.responses["/agents"] = { builtin: ["builder", "researcher"], dynamic: [] };
  return render(<SchedulesPage />);
}

async function fillBasics(name: string, task: string) {
  fireEvent.change(await screen.findByPlaceholderText("morning-briefing"), { target: { value: name } });
  fireEvent.change(screen.getByLabelText("Task text"), { target: { value: task } });
}

describe("Send its files to my phone (10-c)", () => {
  it("is off unless ticked, and ticked it posts payload.send_files", async () => {
    mountPage([row()]);
    await screen.findByTestId("schedule-edit-nightly");
    await fillBasics("march-sheet", "Make the March spreadsheet.");
    const box = screen.getByLabelText(SEND_FILES_LABEL);
    expect(box).not.toBeChecked();
    expect(SEND_FILES_LABEL).toBe("Send its files to my phone");

    fireEvent.click(box);
    fireEvent.click(screen.getByRole("button", { name: /add schedule/i }));
    await waitFor(() => expect(api.posts).toHaveLength(1));
    expect(api.posts[0]).toEqual({
      path: "/schedules",
      body: {
        name: "march-sheet",
        kind: "task",
        cron: "0 9 * * *",
        payload: { task: "Make the March spreadsheet.", send_files: true },
      },
    });
    // The form reset: the next schedule starts off again.
    await screen.findByText(/Schedule "march-sheet" added/);
    expect(screen.getByLabelText(SEND_FILES_LABEL)).not.toBeChecked();
  });

  it("a schedule that sends its files says so on its row, one that does not says nothing", async () => {
    mountPage([
      row(),
      row({ name: "weekly", send_files: true }),
      // Read off the payload too (an older row carries only payload_json).
      row({
        name: "monthly",
        send_files: undefined as unknown as boolean,
        payload_json: JSON.stringify({ task: "Make the sheet.", send_files: true }),
      }),
    ]);
    expect(await screen.findByTestId("schedule-sends-files-weekly")).toHaveTextContent(SENDS_FILES_WORDS);
    expect(screen.getByTestId("schedule-sends-files-monthly")).toHaveTextContent("Its files go to your phone.");
    expect(screen.queryByTestId("schedule-sends-files-nightly")).toBeNull();
    // The help says a destination that takes files is needed.
    expect(SEND_FILES_HELP).toMatch(/through Telegram, Slack or email/);
  });

  it("ANTI-VACUITY: left alone, the body is exactly today's", async () => {
    mountPage([]);
    await fillBasics("morning", "Say good morning.");
    fireEvent.click(screen.getByRole("button", { name: /add schedule/i }));
    await waitFor(() => expect(api.posts).toHaveLength(1));
    expect(api.posts[0].body).toEqual({
      name: "morning",
      kind: "task",
      cron: "0 9 * * *",
      payload: { task: "Say good morning." },
    });
    expect(JSON.stringify(api.posts[0].body)).not.toMatch(/send_files/);
  });

  it("Edit turns it on with payload_set and off with payload_unset, and sends nothing untouched", async () => {
    mountPage([row(), row({ name: "weekly", send_files: true })]);

    fireEvent.click(await screen.findByTestId("schedule-edit-nightly"));
    let editor = await screen.findByTestId("schedule-editor");
    expect(within(editor).getByLabelText(SEND_FILES_LABEL)).not.toBeChecked();
    fireEvent.click(within(editor).getByLabelText(SEND_FILES_LABEL));
    fireEvent.click(within(editor).getByTestId("schedule-editor-save"));
    await waitFor(() => expect(api.patches).toHaveLength(1));
    expect(api.patches[0]).toEqual({ path: "/schedules/nightly", body: { payload_set: { send_files: true } } });
    await waitFor(() => expect(screen.queryByTestId("schedule-editor")).toBeNull());

    fireEvent.click(screen.getByTestId("schedule-edit-weekly"));
    editor = await screen.findByTestId("schedule-editor");
    expect(within(editor).getByLabelText(SEND_FILES_LABEL)).toBeChecked();
    fireEvent.click(within(editor).getByLabelText(SEND_FILES_LABEL));
    fireEvent.click(within(editor).getByTestId("schedule-editor-save"));
    await waitFor(() => expect(api.patches).toHaveLength(2));
    expect(api.patches[1]).toEqual({ path: "/schedules/weekly", body: { payload_unset: ["send_files"] } });
    await waitFor(() => expect(screen.queryByTestId("schedule-editor")).toBeNull());

    fireEvent.click(screen.getByTestId("schedule-edit-weekly"));
    editor = await screen.findByTestId("schedule-editor");
    fireEvent.click(within(editor).getByTestId("schedule-editor-save"));
    await waitFor(() => expect(screen.queryByTestId("schedule-editor")).toBeNull());
    expect(api.patches).toHaveLength(2);
  });

  // Review 3: a schedule set to "Don't notify" tells no one, so it sends no
  // files either (the daemon refuses the two together: knobs.SEND_FILES_SILENT).
  it("\"Don't notify\" clears the box, greys it out with the reason, and posts no send_files", async () => {
    mountPage([row()]);
    await screen.findByTestId("schedule-edit-nightly");
    await fillBasics("quiet-sheet", "Make the March spreadsheet.");
    const box = screen.getByLabelText(SEND_FILES_LABEL);
    fireEvent.click(box);
    expect(box).toBeChecked();
    expect(screen.queryByTestId("schedule-send-files-off")).toBeNull();

    fireEvent.change(screen.getByLabelText("Send the result to"), { target: { value: "none" } });
    await waitFor(() => expect(screen.getByLabelText(SEND_FILES_LABEL)).toBeDisabled());
    expect(screen.getByLabelText(SEND_FILES_LABEL)).not.toBeChecked();
    expect(screen.getByTestId("schedule-send-files-off")).toHaveTextContent(SEND_FILES_SILENT_WORDS);
    expect(SEND_FILES_SILENT_WORDS).toBe("A schedule set to “Don't notify” sends no files to your phone.");

    // The tick was cleared, not hidden: back on a destination, it is off.
    fireEvent.change(screen.getByLabelText("Send the result to"), { target: { value: "all" } });
    await waitFor(() => expect(screen.getByLabelText(SEND_FILES_LABEL)).toBeEnabled());
    expect(screen.getByLabelText(SEND_FILES_LABEL)).not.toBeChecked();
    expect(screen.queryByTestId("schedule-send-files-off")).toBeNull();
    fireEvent.click(screen.getByLabelText(SEND_FILES_LABEL));
    fireEvent.change(screen.getByLabelText("Send the result to"), { target: { value: "none" } });
    await waitFor(() => expect(screen.getByLabelText(SEND_FILES_LABEL)).toBeDisabled());

    fireEvent.click(screen.getByRole("button", { name: /add schedule/i }));
    await waitFor(() => expect(api.posts).toHaveLength(1));
    expect(api.posts[0].body).toEqual({
      name: "quiet-sheet",
      kind: "task",
      cron: "0 9 * * *",
      payload: { task: "Make the March spreadsheet.", notify: false },
    });
  });

  it("a schedule set to \"Don't notify\" never says its files go to your phone, and its Edit box is off", async () => {
    mountPage([
      // A row that carries the switch beside "Don't notify" (never made by a door).
      row({
        name: "quiet",
        send_files: true,
        payload_json: JSON.stringify({ task: "Make the sheet.", notify: false, send_files: true }),
      }),
      row({ name: "weekly", send_files: true }),
    ]);
    expect(await screen.findByTestId("schedule-sends-files-weekly")).toHaveTextContent(SENDS_FILES_WORDS);
    expect(screen.queryByTestId("schedule-sends-files-quiet")).toBeNull();

    fireEvent.click(screen.getByTestId("schedule-edit-quiet"));
    const editor = await screen.findByTestId("schedule-editor");
    const box = within(editor).getByLabelText(SEND_FILES_LABEL);
    expect(box).toBeDisabled();
    expect(box).not.toBeChecked();
    expect(within(editor).getByTestId("schedule-send-files-off")).toHaveTextContent(SEND_FILES_SILENT_WORDS);
  });
});
