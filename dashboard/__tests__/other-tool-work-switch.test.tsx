import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

/**
 * Next leaps 44-a — "Let <app> hand Jarvis tasks" (D-44.2).
 *
 *  - a connected app's row carries the switch, OFF until the owner turns it
 *    on; an older daemon that sends nothing reads off;
 *  - turning it ON says what it means first (G10: it uses the model when the
 *    app asks) and sends nothing until the second press; OFF is one press;
 *  - the daemon's own words come back as the row's note;
 *  - a run from another app reads "From Claude desktop" on its chip and "A
 *    task from Claude desktop" in the bell, whose card carries "Stop
 *    requests from Claude desktop", which turns that app's switch off.
 */

const calls: { get: string[]; post: { path: string; body: unknown }[] } = { get: [], post: [] };
let answer: unknown = {};
let postAnswer: (path: string, body: unknown) => unknown = () => ({});

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(status: number, message: string) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError,
    get: async (path: string) => {
      calls.get.push(path);
      return typeof answer === "function" ? (answer as () => unknown)() : answer;
    },
    post: async (path: string, body?: unknown) => {
      calls.post.push({ path, body });
      return postAnswer(path, body);
    },
  };
});

import OtherToolChats from "@/components/chat/OtherToolChats";
import { originLabel } from "@/components/sessions/OriginChip";
import { askSentence, runSubject } from "@/lib/approvalWords";
import {
  appOfOrigin,
  appTasksPath,
  stopRequestsWords,
  tasksOnWords,
  tasksSwitchWords,
} from "@/lib/appTasks";
import { FIRST_READ_MS, FOLDED_KEY, decodeOtherApps } from "@/lib/otherTools";

function app(over: Record<string, unknown>) {
  return {
    app: "claude-desktop", label: "Claude desktop", installed: true, connected: true, entry_missing: false,
    entry_left: false, entry_stale: false, waiting_for_app: false, work: false, count: 0, last: "", ...over,
  };
}

async function shown() {
  render(<OtherToolChats go={() => {}} />);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(FIRST_READ_MS + 10);
  });
  fireEvent.click(screen.getByTestId("other-tool-claude-chat"));
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  calls.get = [];
  calls.post = [];
  postAnswer = () => ({});
  window.localStorage.clear();
  window.localStorage.setItem(FOLDED_KEY, JSON.stringify({ chat: false }));
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("the switch on a connected app's row", () => {
  it("reads off until the daemon says exactly true", () => {
    expect(decodeOtherApps({ apps: [app({})] })[0]?.work).toBe(false);
    expect(decodeOtherApps({ apps: [app({ work: "true" })] })[0]?.work).toBe(false);
    const older = { ...app({}) } as Record<string, unknown>;
    delete older.work;
    expect(decodeOtherApps({ apps: [older] })[0]?.work).toBe(false);
    expect(decodeOtherApps({ apps: [app({ work: true })] })[0]?.work).toBe(true);
  });

  it("is off, and turning it on says what it means before the second press sends it", async () => {
    answer = { tools: [], apps: [app({})] };
    await shown();
    const sw = screen.getByTestId("other-app-tasks-claude-desktop");
    expect(sw).toHaveAttribute("role", "switch");
    expect(sw).toHaveAttribute("aria-checked", "false");
    expect(sw).toHaveAccessibleName(tasksSwitchWords("Claude desktop"));
    fireEvent.click(sw);
    expect(calls.post).toEqual([]);
    expect(screen.getByTestId("other-app-tasks-confirm-claude-desktop")).toHaveTextContent(
      tasksOnWords("Claude desktop"),
    );
    fireEvent.click(screen.getByTestId("other-app-tasks-cancel-claude-desktop"));
    expect(screen.queryByTestId("other-app-tasks-confirm-claude-desktop")).toBeNull();
    expect(calls.post).toEqual([]);

    postAnswer = () => ({ ...app({ work: true }), words: "Claude desktop can now hand Jarvis tasks." });
    answer = { tools: [], apps: [app({ work: true })] };
    fireEvent.click(sw);
    fireEvent.click(screen.getByTestId("other-app-tasks-yes-claude-desktop"));
    await waitFor(() =>
      expect(screen.getByTestId("other-app-note-claude-desktop")).toHaveTextContent(
        "Claude desktop can now hand Jarvis tasks.",
      ),
    );
    expect(calls.post).toEqual([{ path: appTasksPath("claude-desktop"), body: { on: true } }]);
    expect(screen.getByTestId("other-app-tasks-claude-desktop")).toHaveAttribute("aria-checked", "true");
  });

  it("turns off with one press", async () => {
    answer = { tools: [], apps: [app({ work: true })] };
    postAnswer = () => ({ ...app({}), words: "Claude desktop can no longer hand Jarvis tasks." });
    await shown();
    const sw = screen.getByTestId("other-app-tasks-claude-desktop");
    expect(sw).toHaveAttribute("aria-checked", "true");
    answer = { tools: [], apps: [app({})] };
    fireEvent.click(sw);
    await waitFor(() => expect(calls.post).toEqual([{ path: appTasksPath("claude-desktop"), body: { on: false } }]));
    expect(screen.queryByTestId("other-app-tasks-confirm-claude-desktop")).toBeNull();
    await waitFor(() =>
      expect(screen.getByTestId("other-app-note-claude-desktop")).toHaveTextContent(
        "Claude desktop can no longer hand Jarvis tasks.",
      ),
    );
  });

  it("says the daemon's refusal in its own words", async () => {
    answer = { tools: [], apps: [app({})] };
    postAnswer = () => {
      throw new Error("Claude desktop is not connected, so it cannot hand Jarvis tasks. Connect it first.");
    };
    await shown();
    fireEvent.click(screen.getByTestId("other-app-tasks-claude-desktop"));
    fireEvent.click(screen.getByTestId("other-app-tasks-yes-claude-desktop"));
    await waitFor(() =>
      expect(screen.getByTestId("other-app-note-claude-desktop")).toHaveTextContent("Connect it first."),
    );
  });

  it("is not drawn for an app that is not connected", async () => {
    answer = { tools: [], apps: [app({ connected: false })] };
    render(<OtherToolChats go={() => {}} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(FIRST_READ_MS + 10);
    });
    expect(screen.queryByTestId("other-app-tasks-claude-desktop")).toBeNull();
  });
});

describe("a task from another app, in the words every surface uses", () => {
  it("reads From <app> on its chip and A task from <app> in the bell", () => {
    expect(appOfOrigin("app:claude-desktop")).toBe("claude-desktop");
    expect(appOfOrigin("app:someone-else")).toBe("");
    expect(appOfOrigin("remote:desk")).toBe("");
    expect(originLabel("app:claude-desktop")).toBe("From Claude desktop");
    expect(originLabel("app:codex")).toBe("From Codex");
    expect(originLabel("app:claude-code")).toBe("From Claude Code");
    // The Sessions page's origin filter names the bare kind.
    expect(originLabel("app")).toBe("From another app");
    expect(runSubject("app:claude-desktop")).toBe("A task from Claude desktop");
    expect(askSentence("app:codex", "write_file")).toBe("A task from Codex wants to save a file");
    // An app this version does not know keeps today's plain words.
    expect(runSubject("app:someone-else")).toBe("An agent run");
    expect(stopRequestsWords("Claude desktop")).toBe("Stop requests from Claude desktop");
  });
});
