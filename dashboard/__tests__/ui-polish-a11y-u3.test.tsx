/**
 * Audit-fixes U3 — UI polish & accessibility pins:
 *  - NotificationBell aria-expanded, aria-haspopup, role="dialog", Escape focus
 *    return to the trigger button, and mobile-safe responsive width
 *  - Plain-language copy fixes (self-dev, autonomy, sentinels, sessions,
 *    ConnectionsPage, IronProxyCard)
 *  - Touch-device visibility ([@media(hover:none)]:opacity-100) on hover-only
 *    actions and keyboard focus rings (focus-visible:ring-2) on inputs
 */

import React from "react";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const H = vi.hoisted(() => ({
  pathname: "/chat",
}));

vi.mock("next/navigation", () => ({
  usePathname: () => H.pathname,
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), refresh: vi.fn() }),
  useSearchParams: () => new URLSearchParams(""),
}));

vi.mock("@/lib/api", () => {
  class MockApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    ApiError: MockApiError,
    get: vi.fn(async () => ({})),
    post: vi.fn(async () => ({})),
    put: vi.fn(async () => ({})),
    patch: vi.fn(async () => ({})),
    del: vi.fn(async () => ({})),
    API_BASE: "",
    ijToken: () => "",
  };
});

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

vi.mock("@/lib/useDesktopNotifications", () => ({
  useDesktopNotifications: () => ({
    supported: false,
    permission: "default" as const,
    requestPermission: async () => "default" as const,
    notify: vi.fn(),
  }),
}));

import { NotificationBell } from "@/components/NotificationBell";

const DASH = join(__dirname, "..");
const read = (p: string) => readFileSync(join(DASH, p), "utf-8");

beforeEach(() => {
  H.pathname = "/chat";
});

afterEach(() => {
  cleanup();
});

describe("U3 NotificationBell accessibility & mobile-safe width", () => {
  it("exposes aria-expanded + aria-haspopup='dialog', returns focus on Escape, and clamps width on mobile", async () => {
    render(<NotificationBell />);
    await act(async () => {
      await Promise.resolve();
    });
    const trigger = screen.getByRole("button", { name: "Notifications" });
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(trigger).toHaveAttribute("aria-haspopup", "dialog");

    // Open dropdown
    fireEvent.click(trigger);
    await act(async () => {
      await Promise.resolve();
    });
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    const dropdown = screen.getByTestId("bell-dropdown");
    expect(dropdown).toHaveAttribute("role", "dialog");
    expect(dropdown).toHaveAttribute("aria-label", "Notifications");
    expect(dropdown.className).toContain("max-w-[calc(100vw-1rem)]");
    expect(dropdown.className).toContain("sm:w-80");

    // Move focus elsewhere, then press Escape -> closes and restores focus to trigger
    trigger.blur();
    expect(document.activeElement).not.toBe(trigger);
    fireEvent.keyDown(document, { key: "Escape" });

    expect(screen.queryByTestId("bell-dropdown")).toBeNull();
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(document.activeElement).toBe(trigger);
  });
});

describe("U3 jargon cleanup, touch visibility, and keyboard focus rings", () => {
  it("removes leftover tech jargon across target pages and cards", () => {
    const selfDev = read("components/improvements/SelfDevPanel.tsx");
    expect(selfDev).not.toMatch(/git worktree|isolated worktree|Repo it works on|Repo it would edit/);
    expect(selfDev).toContain("working copy");
    expect(selfDev).toContain("Project folder it works on");

    const autonomy = read("app/autonomy/page.tsx");
    expect(autonomy).toContain("· test run");
    expect(autonomy).toContain("Self-initiated action limit");
    expect(autonomy).toContain("Self-initiated token limit");
    expect(autonomy).not.toContain("· dry-run");
    expect(autonomy).not.toContain("Self-initiated action budget");
    expect(autonomy).not.toContain("Self-initiated token budget");

    const sentinels = read("components/reflex/WatchersPanel.tsx");
    expect(sentinels).toContain("Files & folders");
    expect(sentinels).not.toContain("(filesystem)");
    expect(sentinels).not.toContain("Filesystem is the only watcher kind");

    const sessions = read("app/sessions/page.tsx");
    expect(sessions).toContain("This run's project no longer exists");
    expect(sessions).toContain("Copy run id");
    expect(sessions).toContain("Stop this run");
    expect(sessions).toContain("Untitled run");

    const connections = read("components/settings/pages/ConnectionsPage.tsx");
    expect(connections).toContain("Account sign-in");
    expect(connections).not.toContain("OAuth 2.0");

    const ironProxy = read("components/connections/IronProxyCard.tsx");
    expect(ironProxy).toContain('aria-label="Use several accounts"');
    expect(ironProxy).not.toContain('aria-label="Use Iron-Proxy accounts"');
  });

  it("exposes hover-only actions on touch devices via [@media(hover:none)]:opacity-100", () => {
    for (const file of [
      "components/project/KnowledgePanel.tsx",
      "components/fleet/ModelServersPanel.tsx",
      "components/harness/HarnessSession.tsx",
      "components/kanban/SessionCard.tsx",
      "app/sessions/page.tsx",
    ]) {
      expect(read(file), file).toContain("[@media(hover:none)]:opacity-100");
    }
  });

  it("restores visible keyboard focus rings on silent outline-none inputs", () => {
    for (const file of [
      "components/CommandPalette.tsx",
      "components/buildCode/ModelPicker.tsx",
      "components/buildCode/CodeAskCard.tsx",
      "components/agents/AgentInbox.tsx",
      "components/canvas/DocCanvas.tsx",
    ]) {
      expect(read(file), file).toContain("focus-visible:ring-2");
      expect(read(file), file).toContain("focus-visible:ring-accent/40");
    }
  });
});
