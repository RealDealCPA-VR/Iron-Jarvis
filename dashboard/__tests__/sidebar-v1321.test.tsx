/**
 * Calm UI redesign S7 — the persistent sidebar (T1, unit half; e2e/t1 runs it
 * in a browser).
 *
 * Four items (Chat, Build, Everything, Plug-ins since v1.772.0) and nothing else on a fresh profile
 * (Projects and Settings are the icons at the foot); pins (up to three) under them; "New chat" starts one in place
 * on the chat surface and navigates elsewhere; on the chat surface the CHATS
 * space is the chat page's own thread rail (a portal slot, wide screens
 * only); the phone drawer is the same body; Help lives in the footer menu.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const nav = vi.hoisted(() => ({ pathname: "/usage", push: vi.fn() }));
vi.mock("next/navigation", () => ({
  usePathname: () => nav.pathname,
  useRouter: () => ({ push: nav.push, replace: vi.fn(), prefetch: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("@/lib/api", () => ({
  API_BASE: "",
  get: async (path: string) => {
    if (path === "/chat/threads")
      return {
        threads: [
          { id: "t1", title: "Quarterly numbers", updated_at: new Date().toISOString() },
          { id: "t2", title: "Old one", updated_at: "2020-01-01T00:00:00" },
        ],
      };
    if (path === "/projects") return { projects: [{ id: "p1", name: "Q3 Bookkeeping" }, { id: "p2", name: "Gone", status: "archived" }] };
    return {};
  },
}));

import { AppSidebar, SIDEBAR_LIST_GAP, SIDEBAR_TOP_GAP } from "@/components/AppSidebar";
import { NavDrawer } from "@/components/Sidebar";
import { TitleBar } from "@/components/TitleBar";
import { NEW_CHAT_EVENT, setChatSlot, useChatSlot } from "@/lib/sidebarSlot";
import { PIN_KEY } from "@/lib/surfaces";
import { SIDEBAR_W, SIDEBAR_W_MD, resetSidebarHidden } from "@/lib/sidebarState";

function setWide(wide: boolean) {
  window.matchMedia = ((q: string) => ({
    matches: q.includes("min-width") ? wide : false,
    media: q,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    onchange: null,
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
}

function SlotProbe() {
  const slot = useChatSlot();
  return <span data-testid="slot-probe">{slot ? slot.id : "none"}</span>;
}

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  resetSidebarHidden();
  nav.pathname = "/usage";
  nav.push.mockReset();
  setWide(true);
  setChatSlot(null);
});
afterEach(() => cleanup());

describe("the sidebar's items", () => {
  it("a fresh profile shows exactly Chat, Build, Everything and Plug-ins", async () => {
    render(<AppSidebar />);
    const navEl = screen.getByTestId("sidebar-nav");
    const labels = within(navEl)
      .getAllByRole("link")
      .map((a) => a.textContent);
    // v1.406.0 (part 1 + 5, moved on purpose): Chat leads (its Code switch).
    // 2026-12-18 (moved on purpose, the owner): no Projects row; the icon in
    // the dock at the foot is the way in (the next test).
    // 2026-12-19 (moved on purpose, the owner): no Settings row; the gear
    // beside the Projects icon is the way in (the tests after it).
    // 2026-12-19 (moved on purpose, the owner, plug-in plan P1a): Plug-ins is
    // the fourth row, under Everything.
    expect(labels).toEqual(["Chat", "Build", "Everything", "Plug-ins"]);
    expect(within(navEl).queryByTestId("sidebar-pins")).toBeNull();
  });

  it("Projects is reached from the icon at the foot: its panel ends in All projects", async () => {
    render(<AppSidebar />);
    expect(screen.queryByTestId("sidebar-nav-projects")).toBeNull();
    fireEvent.click(await screen.findByTestId("sidebar-dock-projects"));
    const all = within(screen.getByTestId("sidebar-dock-panel")).getByRole("link", { name: "All projects" });
    expect(all.getAttribute("href")).toBe("/projects");
    fireEvent.click(all);
    expect(screen.getByTestId("sidebar-dock-panel").hidden).toBe(true);
  });

  it("Settings is reached from the gear at the foot, beside the Projects icon", async () => {
    render(<AppSidebar />);
    expect(screen.queryByTestId("sidebar-nav-settings")).toBeNull();
    const gear = screen.getByTestId("sidebar-dock-settings");
    // A link (it opens no panel), named in words, last in the icons' row.
    expect(gear.tagName).toBe("A");
    expect(gear.getAttribute("href")).toBe("/settings");
    expect(gear.getAttribute("aria-label")).toBe("Settings");
    expect(gear.getAttribute("aria-current")).toBeNull();
    expect(gear.hasAttribute("aria-expanded")).toBe(false);
    const projects = await screen.findByTestId("sidebar-dock-projects");
    expect(gear.parentElement).toBe(projects.parentElement);
    expect(projects.nextElementSibling).toBe(gear);
    expect(gear.nextElementSibling).toBeNull();
    // In the foot, above the status row; never in the rows or the list space.
    expect(within(screen.getByTestId("sidebar-foot")).getByTestId("sidebar-dock-settings")).toBe(gear);
    expect(within(screen.getByTestId("sidebar-nav")).queryByRole("link", { name: "Settings" })).toBeNull();
    expect(within(screen.getByTestId("sidebar-lists")).queryByTestId("sidebar-dock-settings")).toBeNull();
  });

  it("the gear is drawn before anything else reports to the foot, and says when you are on Settings", () => {
    nav.pathname = "/settings";
    render(<AppSidebar />);
    // Synchronously: no project list has been read yet.
    const gear = screen.getByTestId("sidebar-dock-settings");
    expect(gear.getAttribute("aria-current")).toBe("page");
    cleanup();
    nav.pathname = "/settings/anything";
    render(<AppSidebar />);
    expect(screen.getByTestId("sidebar-dock-settings").getAttribute("aria-current")).toBe("page");
  });

  it("pressing the gear puts an open list away", async () => {
    render(<AppSidebar />);
    fireEvent.click(await screen.findByTestId("sidebar-dock-projects"));
    expect(screen.getByTestId("sidebar-dock-panel").hidden).toBe(false);
    fireEvent.click(screen.getByTestId("sidebar-dock-settings"));
    expect(screen.getByTestId("sidebar-dock-panel").hidden).toBe(true);
  });

  it("Settings can be pinned back under the rows, like any Everything page", async () => {
    window.localStorage.setItem(PIN_KEY, JSON.stringify(["/settings"]));
    render(<AppSidebar />);
    const pins = await screen.findByTestId("sidebar-pins");
    expect(within(pins).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["/settings"]);
  });

  it("Projects can be pinned back under the four, like any Everything page", async () => {
    window.localStorage.setItem(PIN_KEY, JSON.stringify(["/projects"]));
    render(<AppSidebar />);
    const pins = await screen.findByTestId("sidebar-pins");
    expect(within(pins).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["/projects"]);
  });

  it("pins sit under the four, never among them, and at most three", async () => {
    window.localStorage.setItem(PIN_KEY, JSON.stringify(["/usage", "/fleet", "/connections", "/skills"]));
    render(<AppSidebar />);
    const pins = await screen.findByTestId("sidebar-pins");
    expect(within(pins).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["/usage", "/fleet", "/connections"]);
    expect(screen.getByTestId("sidebar-nav-usage").getAttribute("aria-current")).toBe("page");
  });

  // v1.500.0 (one sidebar, moved on purpose): hiding no longer leaves an
  // icon strip; the whole column goes (one-sidebar-v1500 pins the rest).
  // 2026-12-18 (moved on purpose, the owner): "Hide the sidebar" is at the
  // top of the sidebar's column, which is the title bar's lead part.
  it("hides entirely and remembers it", () => {
    render(
      <>
        <TitleBar />
        <AppSidebar />
      </>,
    );
    expect(within(screen.getByTestId("app-sidebar")).queryByLabelText("Hide the sidebar")).toBeNull();
    fireEvent.click(within(screen.getByTestId("titlebar-lead")).getByLabelText("Hide the sidebar"));
    expect(screen.getByTestId("app-sidebar").getAttribute("data-hidden")).toBe("true");
    expect(screen.getByTestId("sidebar-nav-terminals").textContent).toBe("Build");
    expect(window.localStorage.getItem("ij_sidebar_collapsed")).toBe("1");
  });
});

describe("New chat", () => {
  it("away from the chat surface it opens a fresh chat", () => {
    render(<AppSidebar />);
    fireEvent.click(screen.getByTestId("sidebar-new-chat"));
    expect(nav.push).toHaveBeenCalledWith("/chat?new=1");
  });

  it("on the chat surface it starts one in place (the page owns that)", () => {
    nav.pathname = "/chat";
    render(<AppSidebar />);
    const seen = vi.fn();
    window.addEventListener(NEW_CHAT_EVENT, seen);
    fireEvent.click(screen.getByTestId("sidebar-new-chat"));
    window.removeEventListener(NEW_CHAT_EVENT, seen);
    expect(seen).toHaveBeenCalledTimes(1);
    expect(nav.push).not.toHaveBeenCalled();
  });
});

describe("the conversation list", () => {
  // v1.329.0 (calm chat W4 F2): the flat "Today / Previous 7 days" list is
  // gone. Away from chat the sidebar draws the chat page's own grouped list
  // (ThreadGroups: project headings, dots, ages) and a row opens its chat.
  // Pinned in depth by sidebar-chats-v1329.test.tsx.
  it("away from chat: the grouped chat list, each row opening its thread", async () => {
    render(<AppSidebar />);
    const list = await screen.findByTestId("sidebar-recent-chats");
    const row = await within(list).findByTitle("Quarterly numbers");
    expect(list.textContent).not.toContain("Previous 7 days");
    expect(within(list).getByTestId("thread-groups")).toBeTruthy();
    fireEvent.click(row);
    expect(nav.push).toHaveBeenCalledWith("/chat?thread=t1");
  });

  it("on chat, on a wide screen: the slot for Chat's own list is published", async () => {
    nav.pathname = "/chat";
    render(
      <>
        <AppSidebar />
        <SlotProbe />
      </>,
    );
    await waitFor(() => expect(screen.getByTestId("slot-probe").textContent).toBe("ij-sidebar-chat-slot"));
    expect(screen.queryByTestId("sidebar-recent-chats")).toBeNull();
  });

  // v1.329.0: the persistent rail (hidden on a phone) still publishes no
  // slot there; the phone's slot is the nav drawer's (sidebar-chats-v1329).
  it("on chat, on a phone: the hidden rail publishes no slot", async () => {
    nav.pathname = "/chat";
    setWide(false);
    render(
      <>
        <AppSidebar />
        <SlotProbe />
      </>,
    );
    await act(async () => {});
    expect(screen.getByTestId("slot-probe").textContent).toBe("none");
  });

  it("projects are listed (archived ones are not)", async () => {
    render(<AppSidebar />);
    // 2026-12-17 (moved on purpose): Projects is an icon in the sidebar
    // dock; one press fills its panel (sidebar-dock.test pins the dock).
    fireEvent.click(await screen.findByTestId("sidebar-dock-projects"));
    const projects = await screen.findByTestId("sidebar-projects");
    expect(within(projects).getByRole("link", { name: "Q3 Bookkeeping" }).getAttribute("href")).toBe("/projects/p1");
    expect(projects.textContent).not.toContain("Gone");
  });
});

// 2026-12-18 (the owner, on a screenshot): the app's name was on screen twice
// (the title bar and the sidebar's own heading), and the foot was two
// boxed-off strips (the icons, then Ready / version / Help).
describe("one column: no heading of its own, and one foot", () => {
  it("the sidebar draws no name and no heading row: it starts at New chat", () => {
    render(<AppSidebar />);
    const aside = screen.getByTestId("app-sidebar");
    expect(aside.textContent).not.toContain("Iron Jarvis");
    expect(within(aside).queryByRole("link", { name: /Iron Jarvis/ })).toBeNull();
    expect(aside.firstElementChild?.contains(screen.getByTestId("sidebar-new-chat"))).toBe(true);
  });

  it("the title bar's lead part is exactly the sidebar's width, so the column's line runs to the top", () => {
    render(
      <>
        <TitleBar />
        <AppSidebar />
      </>,
    );
    expect(SIDEBAR_W_MD).toBe(`md:${SIDEBAR_W}`);
    const lead = screen.getByTestId("titlebar-lead");
    const aside = screen.getByTestId("app-sidebar");
    expect(aside.className.split(/\s+/)).toEqual(expect.arrayContaining([SIDEBAR_W, "border-r"]));
    expect(lead.className.split(/\s+/)).toEqual(expect.arrayContaining([SIDEBAR_W_MD, "md:border-r", "md:border-b-0"]));
    // The name is in the lead, once, with the place after it.
    expect(within(lead).getByText("Iron Jarvis")).toBeTruthy();
    expect(screen.getAllByText("Iron Jarvis")).toHaveLength(1);
  });

  // 2026-12-18 (the owner, on a screenshot): "New chat and everything below
  // it pushed down slightly and then below Settings pushed down slightly".
  it("has air under the top bar and more under Settings, on every page", () => {
    const pads = (cls: string) => Number(/(?:^|\s)pt-(\d+(?:\.\d+)?)(?:\s|$)/.exec(cls)?.[1] ?? "0");
    // More than the 2 (8 px) and 3 (12 px) they were.
    expect(pads(SIDEBAR_TOP_GAP)).toBeGreaterThan(2);
    expect(pads(SIDEBAR_LIST_GAP)).toBeGreaterThan(3);
    render(<AppSidebar />);
    expect(screen.getByTestId("sidebar-top").className.split(/\s+/)).toContain(SIDEBAR_TOP_GAP);
    expect(screen.getByTestId("sidebar-top").contains(screen.getByTestId("sidebar-new-chat"))).toBe(true);
    expect(screen.getByTestId("sidebar-list-heading").className.split(/\s+/)).toContain(SIDEBAR_LIST_GAP);
    cleanup();
    // Build draws no heading over its list: the same air stands in its place.
    nav.pathname = "/terminals";
    render(<AppSidebar />);
    expect(screen.queryByTestId("sidebar-list-heading")).toBeNull();
    expect(screen.getByTestId("sidebar-list-gap").className.split(/\s+/)).toContain(SIDEBAR_LIST_GAP);
  });

  it("the icons and the status row are ONE area with one line above it and none inside", async () => {
    render(<AppSidebar />);
    const foot = screen.getByTestId("sidebar-foot");
    const dock = within(foot).getByTestId("sidebar-dock");
    const footer = within(foot).getByTestId("sidebar-footer");
    await within(dock).findByTestId("sidebar-dock-projects");
    expect(within(footer).getByTestId("sidebar-status")).toBeTruthy();
    // The dock comes first, the status row last; nothing else is in the foot.
    expect([...foot.children]).toEqual([dock, footer]);
    const lined = (el: Element) => /(^|\s)border(-[tb])?(\s|$)/.test(el.getAttribute("class") ?? "");
    expect(lined(foot)).toBe(true);
    expect(foot.className).toContain("border-t");
    expect([...foot.querySelectorAll("*")].filter(lined)).toEqual([]);
  });

  it("the phone drawer's foot is one area too (its theme row sits inside it)", async () => {
    render(<NavDrawer />);
    await act(async () => {
      window.dispatchEvent(new CustomEvent("ij:toggle-nav"));
    });
    const drawer = await screen.findByRole("dialog", { name: "Navigation" });
    const foot = within(drawer).getByTestId("sidebar-foot");
    expect(within(foot).getByRole("group", { name: /theme/i })).toBeTruthy();
    expect(foot.className).toContain("border-t");
    expect([...foot.children].filter((c) => (c.getAttribute("class") ?? "").includes("border-t"))).toEqual([]);
  });
});

describe("the footer", () => {
  it("the status opens Everything › Status, and Help is a menu, not a fifth item", () => {
    render(<AppSidebar />);
    expect(screen.getByTestId("sidebar-status").getAttribute("href")).toBe("/everything#status");
    fireEvent.click(screen.getByRole("button", { name: "Help" }));
    const menu = screen.getByRole("menu", { name: "Help" });
    const hrefs = within(menu)
      .getAllByRole("menuitem")
      .map((a) => a.getAttribute("href"));
    expect(hrefs).toContain("/help");
    expect(hrefs).toContain("/updates");
    expect(within(screen.getByTestId("sidebar-nav")).queryByText(/Help/)).toBeNull();
  });
});

describe("the phone drawer and the title bar", () => {
  it("the drawer opens on ij:toggle-nav with the same items and the theme row", async () => {
    render(<NavDrawer />);
    await act(async () => {
      window.dispatchEvent(new CustomEvent("ij:toggle-nav"));
    });
    const drawer = await screen.findByRole("dialog", { name: "Navigation" });
    const labels = within(within(drawer).getByTestId("sidebar-nav"))
      .getAllByRole("link")
      .map((a) => a.textContent);
    // v1.406.0 (part 1 + 5, moved on purpose): Chat leads (its Code switch).
    // Plug-in plan P1a (moved on purpose): Plug-ins is the fourth row.
    expect(labels).toEqual(["Chat", "Build", "Everything", "Plug-ins"]);
    expect(within(drawer).getByRole("group", { name: /theme/i })).toBeTruthy();
  });

  // 2026-12-19: a phone's way to Settings is the same gear, in the drawer's
  // foot; pressing it shuts the drawer.
  it("the drawer has the Settings gear, and pressing it shuts the drawer", async () => {
    setWide(false);
    render(<NavDrawer />);
    await act(async () => {
      window.dispatchEvent(new CustomEvent("ij:toggle-nav"));
    });
    const drawer = await screen.findByRole("dialog", { name: "Navigation" });
    const gear = within(drawer).getByTestId("sidebar-dock-settings");
    expect(gear.getAttribute("href")).toBe("/settings");
    await act(async () => {
      fireEvent.click(gear);
    });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Navigation" })).toBeNull());
  });

  it("the ☰ is a phone control (the sidebar is on screen from md up)", () => {
    render(<TitleBar />);
    const cls = screen.getByLabelText("Open navigation").getAttribute("class") ?? "";
    expect(cls.split(/\s+/)).toContain("md:hidden");
  });
});
