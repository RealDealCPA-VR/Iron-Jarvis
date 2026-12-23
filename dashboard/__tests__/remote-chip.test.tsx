/**
 * REMOTE: the coding composers' switch beside the model name (lib/remoteAsks,
 * components/RemoteChip). Off by default; with no destination set up a press
 * opens Settings › Notifications; with one, a press saves `remote_asks`
 * through THE writer (`PUT /settings/values`).
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const api = vi.hoisted(() => ({
  channels: { channels: [] as unknown[], remote_asks: false } as Record<string, unknown>,
  puts: [] as unknown[],
  putFails: false,
}));
vi.mock("@/lib/api", () => ({
  get: vi.fn(async (path: string) => {
    if (path === "/comm/channels") return api.channels;
    throw new Error(`unexpected GET ${path}`);
  }),
  put: vi.fn(async (_path: string, body: unknown) => {
    if (api.putFails) throw new Error("HTTP 400");
    api.puts.push(body);
    // As the daemon does: the next read says what was saved.
    const values = (body as { values?: Record<string, unknown> }).values ?? {};
    if ("remote_asks" in values) api.channels = { ...api.channels, remote_asks: values.remote_asks };
    return {};
  }),
}));

import { RemoteChip } from "@/components/RemoteChip";
import { REMOTE_SETUP_HREF, remoteNav, remotePress, remoteStateOf, remoteTitle, whereWords } from "@/lib/remoteAsks";

const THIS_PC = { name: "this-pc", builtin: true };
const SLACK = { name: "Slack", builtin: false };

// The chip leaves for the setup through the `remoteNav` seam, never the app
// router: no test here mocks next/navigation, so a chip that called
// `useRouter` again would throw "expected app router to be mounted" on render.
let push: MockInstance<(href: string) => void>;
beforeEach(() => {
  push = vi.spyOn(remoteNav, "go").mockImplementation(() => {});
  api.channels = { channels: [THIS_PC], remote_asks: false };
  api.puts = [];
  api.putFails = false;
});
afterEach(() => {
  cleanup();
  push.mockRestore();
});

describe("remoteAsks (pure)", () => {
  it("reads the switch and leaves the built-in destinations out", () => {
    expect(remoteStateOf({ channels: [THIS_PC, SLACK], remote_asks: true })).toEqual({
      on: true,
      destinations: ["Slack"],
    });
    expect(remoteStateOf(null)).toEqual({ on: false, destinations: [] });
  });
  it("names the destinations and says what a press does", () => {
    expect(whereWords(["Slack", "Telegram", "email"])).toBe("Slack, Telegram and email");
    expect(remotePress({ on: false, destinations: [] })).toBe("setup");
    expect(remotePress({ on: false, destinations: ["Slack"] })).toBe("toggle");
    expect(remoteTitle({ on: true, destinations: ["Slack"] })).toContain("also goes to Slack");
  });
});

describe("RemoteChip", () => {
  it("with no destination, a press opens the setup and saves nothing", async () => {
    render(<RemoteChip />);
    const chip = screen.getByTestId("remote-chip");
    await waitFor(() => expect(chip.getAttribute("data-state")).toBe("setup"));
    fireEvent.click(chip);
    expect(push).toHaveBeenCalledWith(REMOTE_SETUP_HREF);
    expect(api.puts).toEqual([]);
  });

  it("the setup press really loads the settings address (the seam itself, not a spy on it)", async () => {
    // H-36 (X-7 validator): every other test spies on remoteNav.go, so the
    // page load it makes was reached by none. Here go runs for real and the
    // browser's own location.assign is the stand-in.
    push.mockRestore();
    const assign = vi.fn();
    const real = window.location;
    Object.defineProperty(window, "location", { configurable: true, value: { ...real, assign } });
    try {
      render(<RemoteChip />);
      const chip = screen.getByTestId("remote-chip");
      await waitFor(() => expect(chip.getAttribute("data-state")).toBe("setup"));
      fireEvent.click(chip);
      await waitFor(() => expect(assign).toHaveBeenCalledWith(REMOTE_SETUP_HREF));
      expect(assign).toHaveBeenCalledTimes(1);
      expect(REMOTE_SETUP_HREF).toBe("/settings?section=connections-notifications");
      expect(api.puts).toEqual([]);
    } finally {
      Object.defineProperty(window, "location", { configurable: true, value: real });
      push = vi.spyOn(remoteNav, "go").mockImplementation(() => {});
    }
  });

  it("starts off and a press turns Remote on through the one writer", async () => {
    api.channels = { channels: [THIS_PC, SLACK], remote_asks: false };
    render(<RemoteChip />);
    const chip = screen.getByTestId("remote-chip");
    await waitFor(() => expect(chip.getAttribute("data-state")).toBe("off"));
    expect(chip.getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(chip);
    await waitFor(() => expect(chip.getAttribute("aria-pressed")).toBe("true"));
    expect(api.puts).toEqual([{ values: { remote_asks: true } }]);
    expect(push).not.toHaveBeenCalled();
  });

  it("a press that cannot save says so and stays off", async () => {
    api.channels = { channels: [SLACK], remote_asks: false };
    api.putFails = true;
    render(<RemoteChip />);
    const chip = screen.getByTestId("remote-chip");
    await waitFor(() => expect(chip.getAttribute("data-state")).toBe("off"));
    fireEvent.click(chip);
    await waitFor(() => expect(chip.getAttribute("title")).toContain("could not be changed"));
    expect(chip.getAttribute("aria-pressed")).toBe("false");
  });
});

describe("the chip sits beside the model name, where coding is done", () => {
  const read = (p: string) => readFileSync(join(__dirname, "..", p), "utf-8");
  it("Build › Code: the session's composer, its waiting card and the new-session box", () => {
    const code = read("components/buildCode/BuildCodeView.tsx");
    const composer = read("components/buildCode/CodeComposer.tsx");
    expect(composer).toContain('<RemoteChip testId="code-remote" />');
    expect(code).toContain('<RemoteChip testId="code-ask-remote" />');
    expect(read("components/buildCode/StartComposer.tsx")).toContain('<RemoteChip testId="code-start-remote" />');
  });
  it("Chat › Code: the session's composer, its waiting card and the new-session box", () => {
    // Drawn and pressed in ij-harness-session-v1369 and ij-harness-start-box-v1437.
    const session = read("components/harness/HarnessSession.tsx");
    expect(session).toContain('<RemoteChip testId="harness-remote" />');
    expect(session).toContain('<RemoteChip testId="harness-ask-remote" />');
    expect(read("components/harness/HarnessStartComposer.tsx")).toContain('<RemoteChip testId="harness-new-remote" />');
  });
  it("the plain chat's composer has none (the owner's call: Remote belongs to coding)", () => {
    expect(read("app/chat/page.tsx")).not.toContain("RemoteChip");
  });
});
