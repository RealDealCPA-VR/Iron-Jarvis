/**
 * P0-7: Paired phone (Tailscale door) sidebar navigation.
 *
 * When `onPhoneDoor()` is true, the sidebar shows phone-ready destinations
 * (`/chat`) cleanly at the top and groups PC-only pages under a collapsible
 * "On your PC" section (no dead-end links to pages that answer "Open this on
 * your PC"). When `onPhoneDoor()` is false (desktop), the sidebar is 100%
 * unchanged.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";

const state = vi.hoisted(() => ({ pathname: "/chat", phoneDoor: false }));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => state.pathname,
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("@/lib/phoneDoor", () => ({
  onPhoneDoor: () => state.phoneDoor,
  apiBase: () => "http://100.64.0.1:8789/api",
}));
vi.mock("@/lib/api", () => ({
  API_BASE: "",
  get: async (path: string) => {
    if (path.startsWith("/chat/threads")) return { threads: [] };
    if (path.startsWith("/projects")) return { projects: [{ id: "p1", name: "Acme" }] };
    return {};
  },
  post: async () => ({}),
}));
vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({ online: true, checking: false, health: { version: "1.775.0", providers: [] }, refresh: () => {} }),
}));

import { AppSidebar } from "@/components/AppSidebar";
import { NavDrawer } from "@/components/Sidebar";
import { PIN_KEY } from "@/lib/surfaces";

beforeEach(() => {
  state.pathname = "/chat";
  state.phoneDoor = false;
  window.localStorage.clear();
  window.sessionStorage.clear();
});
afterEach(() => cleanup());

describe("AppSidebar on the phone door", () => {
  it("keeps desktop rendering 100% unchanged when onPhoneDoor() is false", async () => {
    state.phoneDoor = false;
    render(<AppSidebar />);
    const navEl = screen.getByTestId("sidebar-nav");
    const hrefs = within(navEl)
      .getAllByRole("link")
      .map((a) => a.getAttribute("href"));
    expect(hrefs).toEqual(["/chat", "/terminals", "/everything", "/plugins"]);
    expect(screen.queryByTestId("sidebar-pc-only")).toBeNull();
    expect(screen.getByTestId("sidebar-dock-settings").getAttribute("href")).toBe("/settings");
    expect(screen.getByTestId("sidebar-status").tagName).toBe("A");
    expect(screen.getByTestId("sidebar-status").getAttribute("href")).toBe("/everything#status");
  });

  it("shows only phone-ready links and groups PC-only pages under a collapsible 'On your PC' section when onPhoneDoor() is true", async () => {
    state.phoneDoor = true;
    window.localStorage.setItem(PIN_KEY, JSON.stringify(["/usage"]));
    render(<NavDrawer />);
    await act(async () => {
      window.dispatchEvent(new CustomEvent("ij:toggle-nav"));
    });
    const drawer = await screen.findByRole("dialog", { name: "Navigation" });
    const navEl = within(drawer).getByTestId("sidebar-nav");

    // Only phone-ready Chat is an active link in the main nav.
    const links = within(navEl).getAllByRole("link");
    expect(links.map((a) => a.getAttribute("href"))).toEqual(["/chat"]);

    // Collapsible "On your PC" section starts collapsed.
    const toggle = within(navEl).getByTestId("sidebar-pc-only-toggle");
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(within(navEl).queryByTestId("sidebar-pc-only-list")).toBeNull();

    // Expanding lists PC-only destinations as muted non-links (no broken dead ends).
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    const pcList = within(navEl).getByTestId("sidebar-pc-only-list");
    expect(within(pcList).queryAllByRole("link")).toEqual([]);
    expect(within(pcList).getByTestId("sidebar-pc-item-terminals").textContent).toBe("Build");
    expect(within(pcList).getByTestId("sidebar-pc-item-everything").textContent).toBe("Everything");
    expect(within(pcList).getByTestId("sidebar-pc-item-plugins").textContent).toBe("Plug-ins");
    expect(within(pcList).getByTestId("sidebar-pc-item-usage").textContent).toBe("Usage");
    expect(within(pcList).getByTestId("sidebar-pc-item-projects").textContent).toBe("Projects");
    expect(within(pcList).getByTestId("sidebar-pc-item-settings").textContent).toBe("Settings");

    // PC-only Settings gear and Projects dock icon are omitted on the phone door.
    expect(within(drawer).queryByTestId("sidebar-dock-settings")).toBeNull();
    expect(within(drawer).queryByTestId("sidebar-dock-projects")).toBeNull();

    // Status pill is not a dead link to /everything#status.
    const status = within(drawer).getByTestId("sidebar-status");
    expect(status.tagName).toBe("DIV");
    expect(status.getAttribute("href")).toBeNull();

    // Help menu keeps Ask the Guide (/chat?ask=...) and omits dead /help and /updates links.
    fireEvent.click(within(drawer).getByRole("button", { name: "Help" }));
    const menu = screen.getByRole("menu", { name: "Help" });
    const helpHrefs = within(menu)
      .getAllByRole("menuitem")
      .map((a) => a.getAttribute("href"));
    expect(helpHrefs.some((h) => h?.startsWith("/chat?ask="))).toBe(true);
    expect(helpHrefs).not.toContain("/help");
    expect(helpHrefs).not.toContain("/updates");
  });
});
