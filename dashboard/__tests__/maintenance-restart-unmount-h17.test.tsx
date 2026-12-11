/**
 * H-17: Settings › Maintenance's "Restart Iron Jarvis" waits 2.5 s before it
 * reads the health check again. That wait was a bare timer: when the card was
 * gone before it ended (a test finished, the page changed), it still set the
 * card's state, with no page under it — Linux release 48640718371 went red on
 * the unhandled "window is not defined" it raised after a test's page was torn
 * down. Now the wait ends with the card (`useWaitWhileMounted`): unmounting
 * clears the timer, and nothing runs afterwards.
 *
 * Time is fake (vi.useFakeTimers), never a sleep. Only the API and the daemon
 * hook are stood in; the card and its wait are real.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";

const H = vi.hoisted(() => ({
  posts: [] as string[],
  refresh: vi.fn(),
}));

vi.mock("@/lib/api", () => ({
  ApiError: class extends Error {},
  API_BASE: "",
  ijToken: () => "",
  sseUrl: (p: string) => p,
  wsUrl: (p: string) => p,
  onUnauthorizedChange: () => () => {},
  onRequestErrorChange: () => () => {},
  get: async () => ({}),
  post: async (p: string) => {
    H.posts.push(p);
    return {};
  },
  put: async () => ({}),
  patch: async () => ({}),
  del: async () => ({}),
}));
vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({ online: true, checking: false, health: { providers: [] }, refresh: H.refresh }),
}));
vi.mock("@/components/settings/MaintenanceTools", () => ({ MaintenanceTools: () => null }));
vi.mock("@/components/overview/DatabaseSetAsideNote", () => ({ DatabaseSetAsideNote: () => null }));

import { MaintenanceCard, RECONNECT_WAIT_MS } from "@/components/settings/MaintenanceCard";
import { RESTART_WORDS } from "@/lib/restartWords";

async function flush() {
  // Let the press's awaits (the tidy-restart ask, the POST) settle.
  for (let i = 0; i < 5; i++) await act(async () => {});
}

async function pressRestart() {
  fireEvent.click(screen.getByRole("button", { name: "Restart Iron Jarvis" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm restart" }));
  await flush();
  expect(H.posts).toEqual(["/shutdown"]);
}

beforeEach(() => {
  H.posts = [];
  H.refresh.mockReset();
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("H-17: the restart's wait ends with the card", () => {
  it("unmounting while the wait is pending clears its timer, and nothing runs after", async () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    const { unmount } = render(<MaintenanceCard />);
    await pressRestart();
    const pending = vi.getTimerCount();
    expect(pending).toBeGreaterThan(0); // the wait is running
    unmount();
    expect(vi.getTimerCount()).toBe(0); // the card took its timer with it
    await act(async () => {
      vi.advanceTimersByTime(RECONNECT_WAIT_MS * 4);
    });
    await flush();
    expect(H.refresh).not.toHaveBeenCalled(); // nothing ran once the card was gone
    expect(errors).not.toHaveBeenCalled();
    errors.mockRestore();
  });

  it("with the card still there, the wait ends and the health check is read again", async () => {
    render(<MaintenanceCard />);
    await pressRestart();
    expect(H.refresh).not.toHaveBeenCalled();
    await act(async () => {
      vi.advanceTimersByTime(RECONNECT_WAIT_MS);
    });
    await flush();
    expect(H.refresh).toHaveBeenCalledTimes(1);
    expect(screen.getByText(RESTART_WORDS.stoppingNote)).toBeTruthy();
  });
});
