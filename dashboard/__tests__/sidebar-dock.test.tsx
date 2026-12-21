/**
 * 2026-12-17 — the owner, on a screenshot of Chat › Code's sidebar: "Other
 * tools, Terminals and Projects should be represented as icons only at the
 * bottom. If the user picks one then they occupy the space for the time the
 * user needs them and then they return to being icons dynamically."
 *
 *  - the three parts are ICONS in one row at the foot of the sidebar; none of
 *    their lists is drawn until one is picked;
 *  - an icon says what its part holds (working, new, needs you) in its name
 *    and with a count, so an icon hides nothing silently;
 *  - picking one fills the panel above the icons; one at a time;
 *  - it goes back to an icon on: the same icon again, its close button, a
 *    press outside the dock, Escape, a row opened from it, another page;
 *  - nothing is remembered: every visit starts with icons;
 *  - with no dock in the window (a pop-out) each part draws its list inline.
 *
 * Replaces sidebar-folds-v1537 and other-tools-fold-v1531 (the folds are gone).
 */
import React from "react";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const nav = vi.hoisted(() => ({ pathname: "/usage", push: vi.fn() }));
vi.mock("next/navigation", () => ({
  usePathname: () => nav.pathname,
  useRouter: () => ({ push: nav.push, replace: vi.fn(), prefetch: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));

const AT = "2026-11-17T10:00:00+00:00";
const CHAT_TOOLS = {
  tools: [
    {
      tool: "claude-chat",
      label: "Claude Chat",
      openable: false,
      folders: [
        {
          folder: "",
          name: "Chats",
          chats: [{ id: "c1", title: "Plan the week", folder: "", started: AT, ended: AT, working: false, quiet_s: 7200, doing: "" }],
        },
      ],
    },
  ],
  apps: [],
};
const CODE_TOOLS = {
  tools: [
    {
      tool: "claude-code",
      label: "Claude Code",
      openable: true,
      folders: [
        {
          folder: "C:\\Work\\Parser",
          name: "Parser",
          chats: [
            { id: "live", title: "Speed up the import", folder: "C:\\Work\\Parser", started: AT, ended: AT, working: true, quiet_s: 12, doing: "Ran: pytest -q" },
          ],
        },
      ],
    },
  ],
  apps: [],
};
const answers = vi.hoisted(() => ({
  otherTools: {} as unknown,
  projects: [{ id: "p1", name: "Q3 Bookkeeping" }] as { id: string; name: string; status?: string }[],
}));
vi.mock("@/lib/api", () => ({
  API_BASE: "",
  ijToken: () => "",
  get: async (path: string) => {
    if (path === "/chat/threads") return { threads: [{ id: "t1", title: "Quarterly numbers", updated_at: new Date().toISOString() }] };
    if (path === "/projects") return { projects: answers.projects };
    if (path === "/work-record/other-tools") return answers.otherTools;
    return {};
  },
  post: async () => ({}),
  put: async () => ({}),
  patch: async () => ({}),
  del: async () => ({}),
}));

import { AppSidebar } from "@/components/AppSidebar";
import { DockPart, SidebarDock } from "@/components/SidebarDock";
import { FolderKanban } from "lucide-react";
import OtherToolChats from "@/components/chat/OtherToolChats";
import { HarnessSidebar, terminalsDock, terminalsNote } from "@/components/harness/HarnessSidebar";
import type { RailPane } from "@/components/terminal/PaneRail";
import { FIRST_READ_MS } from "@/lib/otherTools";
import { __resetChatList } from "@/lib/chatList";
import { resetDock } from "@/lib/sidebarDock";
import { setChatSlot } from "@/lib/sidebarSlot";
import { resetSidebarHidden } from "@/lib/sidebarState";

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

async function afterFirstRead() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(FIRST_READ_MS + 10);
  });
}

const dock = () => screen.getByTestId("sidebar-dock");
const panel = () => screen.getByTestId("sidebar-dock-panel");

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  window.localStorage.clear();
  window.sessionStorage.clear();
  resetSidebarHidden();
  resetDock();
  nav.pathname = "/usage";
  nav.push.mockReset();
  setWide(true);
  setChatSlot(null);
  answers.otherTools = CHAT_TOOLS;
  answers.projects = [{ id: "p1", name: "Q3 Bookkeeping" }];
  __resetChatList();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("Other tools and Projects are icons at the foot of the sidebar", () => {
  it("draws icons only, in one row under the chat list, and no list until one is picked", async () => {
    render(<AppSidebar />);
    await afterFirstRead();
    const other = await screen.findByTestId("sidebar-dock-other-tools");
    const projects = await screen.findByTestId("sidebar-dock-projects");
    expect(other.parentElement).toBe(projects.parentElement);
    expect(other.getAttribute("aria-expanded")).toBe("false");
    expect(projects.getAttribute("aria-label")).toBe("Projects · 1");
    // The dock sits below the list space, not inside it.
    expect(within(screen.getByTestId("sidebar-lists")).queryByTestId("sidebar-dock")).toBeNull();
    expect(screen.queryByTestId("sidebar-projects")).toBeNull();
    expect(screen.queryByTestId("other-tools")).toBeNull();
    expect(screen.queryByRole("link", { name: "Q3 Bookkeeping" })).toBeNull();
    expect(panel().hidden).toBe(true);
  });

  it("a pick fills the panel above the icons; one at a time; the same icon puts it back", async () => {
    render(<AppSidebar />);
    await afterFirstRead();
    const projects = await screen.findByTestId("sidebar-dock-projects");
    fireEvent.click(projects);
    expect(projects.getAttribute("aria-expanded")).toBe("true");
    expect(panel().hidden).toBe(false);
    const link = within(panel()).getByRole("link", { name: "Q3 Bookkeeping" });
    expect(link.getAttribute("href")).toBe("/projects/p1");

    fireEvent.click(screen.getByTestId("sidebar-dock-other-tools"));
    expect(within(panel()).getByTestId("other-tool-claude-chat")).toBeTruthy();
    expect(within(panel()).queryByRole("link", { name: "Q3 Bookkeeping" })).toBeNull();
    expect(projects.getAttribute("aria-expanded")).toBe("false");

    fireEvent.click(screen.getByTestId("sidebar-dock-other-tools"));
    expect(panel().hidden).toBe(true);
    expect(screen.queryByTestId("other-tool-claude-chat")).toBeNull();
  });

  it("goes back to an icon on a press outside, Escape, its close button, a project opened, another page", async () => {
    const { rerender } = render(<AppSidebar />);
    await afterFirstRead();
    const projects = await screen.findByTestId("sidebar-dock-projects");
    const reopen = () => {
      fireEvent.click(projects);
      expect(panel().hidden).toBe(false);
    };

    reopen();
    // A press inside the panel keeps it.
    fireEvent.pointerDown(panel());
    expect(panel().hidden).toBe(false);
    fireEvent.pointerDown(document.body);
    expect(panel().hidden).toBe(true);

    reopen();
    fireEvent.keyDown(within(panel()).getByRole("link", { name: "Q3 Bookkeeping" }), { key: "Escape" });
    expect(panel().hidden).toBe(true);
    expect(document.activeElement).toBe(projects);

    reopen();
    fireEvent.click(screen.getByTestId("sidebar-dock-close"));
    expect(panel().hidden).toBe(true);

    reopen();
    fireEvent.click(within(panel()).getByRole("link", { name: "Q3 Bookkeeping" }));
    expect(panel().hidden).toBe(true);

    reopen();
    nav.pathname = "/settings";
    rerender(<AppSidebar />);
    expect(panel().hidden).toBe(true);
  });

  it("remembers nothing: a new visit starts with icons", async () => {
    render(<AppSidebar />);
    await afterFirstRead();
    fireEvent.click(await screen.findByTestId("sidebar-dock-projects"));
    cleanup();
    render(<AppSidebar />);
    await afterFirstRead();
    expect((await screen.findByTestId("sidebar-dock-projects")).getAttribute("aria-expanded")).toBe("false");
    expect(panel().hidden).toBe(true);
    expect(Object.keys(window.localStorage).filter((k) => /fold|dock/i.test(k))).toEqual([]);
  });

  // 2026-12-18 (the owner: the icon "should be the primary way a user gets to
  // projects"; the sidebar's Projects row is gone). So the icon is there with
  // no projects too, and its panel always ends in the way to the page.
  it("Projects is an icon with no projects too, and its panel leads to the page", async () => {
    answers.projects = [];
    render(<AppSidebar />);
    await afterFirstRead();
    const projects = await screen.findByTestId("sidebar-dock-projects");
    expect(projects.getAttribute("aria-label")).toBe("Projects");
    fireEvent.click(projects);
    const links = within(panel()).getAllByRole("link");
    expect(links.map((a) => [a.textContent, a.getAttribute("href")])).toEqual([["All projects", "/projects"]]);
    fireEvent.click(links[0]);
    expect(panel().hidden).toBe(true);
  });

  it("lists the six newest, counts every active one, and ends in All projects", async () => {
    answers.projects = [
      ...Array.from({ length: 8 }, (_, i) => ({ id: `p${i}`, name: `Work ${i}` })),
      { id: "gone", name: "Gone", status: "archived" },
    ];
    render(<AppSidebar />);
    await afterFirstRead();
    const projects = await screen.findByTestId("sidebar-dock-projects");
    expect(projects.getAttribute("aria-label")).toBe("Projects · 8");
    fireEvent.click(projects);
    const hrefs = within(panel()).getAllByRole("link").map((a) => a.getAttribute("href"));
    expect(hrefs).toEqual(["/projects/p0", "/projects/p1", "/projects/p2", "/projects/p3", "/projects/p4", "/projects/p5", "/projects"]);
  });

  it("on a phone the hidden rail is no dock: the drawer's is", async () => {
    setWide(false);
    render(<AppSidebar />);
    await afterFirstRead();
    expect(screen.queryByTestId("sidebar-dock-projects")).toBeNull();
  });

  // 2026-12-19: the Settings gear is a link after the parts' icons. It is no
  // part: it has no panel, and nothing opens when it is pressed.
  it("the Settings gear comes after the parts' icons and opens no panel", async () => {
    render(<AppSidebar />);
    await afterFirstRead();
    const row = (await screen.findByTestId("sidebar-dock-projects")).parentElement!;
    const ids = Array.from(row.children).map((el) => el.getAttribute("data-testid"));
    expect(ids).toEqual(["sidebar-dock-other-tools", "sidebar-dock-projects", "sidebar-dock-settings"]);
    fireEvent.click(screen.getByTestId("sidebar-dock-settings"));
    expect(panel().hidden).toBe(true);
    expect(screen.getByTestId("sidebar-dock").getAttribute("data-open")).toBeNull();
  });

  it("shows short text labels when expanded and stays icon-only when collapsed", async () => {
    render(<AppSidebar />);
    await afterFirstRead();
    const projects = await screen.findByTestId("sidebar-dock-projects");
    expect(within(projects).getByTestId("sidebar-dock-label-projects").textContent).toBe("Projects");
    expect(projects.getAttribute("aria-label")).toBe("Projects · 1");
    expect(projects.parentElement?.className).toContain("after:content-[attr(aria-label)]");
    cleanup();
    resetDock();
    render(
      <>
        <SidebarDock variant="drawer" collapsed />
        <DockPart
          info={{ key: "projects", label: "Projects", icon: FolderKanban, note: "1", count: 1, tone: "quiet" }}
          inline={(list) => <div>{list}</div>}
        >
          <div />
        </DockPart>
      </>,
    );
    const collapsedProjects = await screen.findByTestId("sidebar-dock-projects");
    expect(collapsedProjects.getAttribute("aria-label")).toBe("Projects · 1");
    expect(within(collapsedProjects).queryByTestId("sidebar-dock-label-projects")).toBeNull();
    expect(collapsedProjects.parentElement?.getAttribute("data-collapsed")).toBe("true");
  });
});

describe("Chat › Code's Other tools and Terminals report to the same dock", () => {
  const panes: RailPane[] = [
    { id: "t1", label: "Sign in: VR2", state: "shell", cwd: "C:\\work" },
    { id: "t2", label: "Sign in: TSI", state: "working", cwd: "C:\\work" },
  ];

  function harness(terminals: RailPane[] = panes) {
    const onOpenTerminal = vi.fn();
    return {
      onOpenTerminal,
      el: (
        <HarnessSidebar
          folders={[]}
          listError={null}
          selectedId={null}
          onSelect={vi.fn()}
          onStart={vi.fn(async () => null)}
          onRename={vi.fn(async () => null)}
          terminals={terminals}
          onOpenTerminal={onOpenTerminal}
        />
      ),
    };
  }

  it("Terminals is an icon that says what works; picked, its rows fill the panel; a row opens and puts it back", async () => {
    nav.pathname = "/terminals";
    answers.otherTools = {};
    const h = harness();
    render(
      <>
        <AppSidebar />
        {h.el}
      </>,
    );
    const icon = await screen.findByTestId("sidebar-dock-terminals");
    expect(icon.getAttribute("aria-label")).toBe("Terminals · 1 working");
    expect(screen.getByTestId("sidebar-dock-count-terminals").textContent).toBe("1");
    expect(screen.queryByTestId("harness-terminal-row-t1")).toBeNull();

    fireEvent.click(icon);
    const row = within(panel()).getByTestId("harness-terminal-row-t1");
    expect(within(screen.getByTestId("harness-sidebar")).queryByTestId("harness-terminals")).toBeNull();
    fireEvent.click(row);
    expect(h.onOpenTerminal).toHaveBeenCalledWith("t1");
    expect(panel().hidden).toBe(true);
  });

  it("a terminal that needs the owner is marked by more than colour; no terminals, no icon", async () => {
    nav.pathname = "/terminals";
    answers.otherTools = {};
    const h = harness([{ id: "t3", label: "Deploy", state: "blocked", cwd: "C:\\work" }]);
    const { rerender } = render(
      <>
        <AppSidebar />
        {h.el}
      </>,
    );
    const icon = await screen.findByTestId("sidebar-dock-terminals");
    expect(icon.getAttribute("data-tone")).toBe("needs");
    expect(icon.getAttribute("aria-label")).toBe("Terminals · 1 needs you");
    expect(screen.getByTestId("sidebar-dock-count-terminals").textContent).toBe("1!");

    rerender(
      <>
        <AppSidebar />
        {harness([]).el}
      </>,
    );
    expect(screen.queryByTestId("sidebar-dock-terminals")).toBeNull();
  });

  it("the code list's Other tools says what is working on its icon", async () => {
    nav.pathname = "/terminals";
    answers.otherTools = CODE_TOOLS;
    render(
      <>
        <AppSidebar />
        <OtherToolChats mode="code" go={() => {}} />
      </>,
    );
    await afterFirstRead();
    const icon = await screen.findByTestId("sidebar-dock-other-tools");
    expect(icon.getAttribute("aria-label")).toBe("Other tools · 1 working");
    expect(screen.getByTestId("sidebar-dock-count-other-tools").textContent).toBe("1");
    fireEvent.click(icon);
    expect(within(panel()).getByTestId("other-tools-code")).toBeTruthy();
    expect(within(panel()).getByTestId("other-tool-claude-code")).toBeTruthy();
  });

  it("with no dock in the window (a pop-out) each part draws its list inline, open", async () => {
    answers.otherTools = CODE_TOOLS;
    const h = harness();
    render(h.el);
    expect(screen.getByTestId("harness-terminal-row-t1")).toBeTruthy();
    await afterFirstRead();
    expect(await screen.findByTestId("other-tool-claude-code")).toBeTruthy();
    expect(screen.queryByTestId("sidebar-dock")).toBeNull();
  });

  it("the words: needs you first, then working, then how many are open", () => {
    expect(terminalsNote([{ state: "blocked" }, { state: "working" }])).toBe("1 needs you");
    expect(terminalsNote([{ state: "working" }, { state: "working" }, { state: "shell" }])).toBe("2 working");
    expect(terminalsNote([{ state: "shell" }, { state: "unclear" }])).toBe("2 open");
    expect(terminalsNote([])).toBe("");
    expect(terminalsDock([{ state: "blocked" }, { state: "working" }])).toEqual({ note: "1 needs you", count: 1, tone: "needs" });
    expect(terminalsDock([{ state: "shell" }])).toEqual({ note: "1 open", count: 1, tone: "quiet" });
  });
});
