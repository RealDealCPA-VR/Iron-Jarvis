/**
 * Plug-in plan P1a.5: Popular plug-ins two-column discovery grid below the installed list.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";

const H = vi.hoisted(() => ({
  posts: [] as { path: string; body: unknown }[],
  read: {} as unknown,
}));

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError,
    get: vi.fn(async () => JSON.parse(JSON.stringify(H.read))),
    patch: vi.fn(async () => ({})),
    post: vi.fn(async (path: string, body: unknown) => {
      H.posts.push({ path, body });
      return { ok: true };
    }),
  };
});

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

import type React from "react";
import PluginsPage from "@/app/plugins/page";

const POPULAR = [
  {
    id: "notion",
    name: "Notion",
    category: "Productivity",
    group: "popular",
    glyph: "N",
    blurb: "Search and edit your Notion, hosted by Notion.",
    unlocks: "Search, read, create, and update Notion pages.",
    maker: "Notion",
    kind_label: "Hosted extension",
    verified: true,
    verified_note: "Official server by Notion · Checked 2026-12-17",
    connect_via: "mcp",
    hosted: true,
    hosted_url: "https://mcp.notion.com/mcp",
    connected: false,
    fields: [],
    needs: "",
    scopes: ["Read pages"],
    provider: "",
    docs_url: "https://developers.notion.com/docs/mcp",
  },
  {
    id: "github",
    name: "GitHub",
    category: "Developer",
    group: "popular",
    glyph: "G",
    blurb: "Repos, issues, and pull requests.",
    unlocks: "Inspect repos and pull requests.",
    maker: "GitHub",
    kind_label: "Extension",
    verified: true,
    verified_note: "Official server by GitHub",
    connect_via: "mcp",
    hosted: false,
    hosted_url: "",
    connected: true,
    fields: [{ name: "GITHUB_PERSONAL_ACCESS_TOKEN", label: "GitHub token", kind: "secret" }],
    needs: "",
    scopes: ["Repositories"],
    provider: "",
    docs_url: "",
  },
  {
    id: "quickbooks_online",
    name: "QuickBooks Online",
    category: "Practice & Accounting",
    group: "practice",
    glyph: "Q",
    blurb: "Client books, invoices, and financial reports.",
    unlocks: "Look up client accounts and financial reports.",
    maker: "Intuit",
    kind_label: "Connection",
    verified: false,
    verified_note: "",
    connect_via: "oauth",
    hosted: false,
    hosted_url: "",
    connected: false,
    fields: [],
    needs: "Needs a one-time Intuit developer app",
    scopes: ["Accounting"],
    provider: "quickbooks_online",
    docs_url: "",
  },
];

beforeEach(() => {
  H.posts = [];
  H.read = {
    plugins: [],
    kinds: [{ kind: "extension", more: false }],
    skills_elsewhere: 0,
    skills_place: "/skills",
    unreadable: [],
    popular: POPULAR,
  };
});
afterEach(() => cleanup());

describe("Popular plug-ins discovery section (P1a.5)", () => {
  it("renders below the installed list with Show all link, verified badges, and Practice tab", async () => {
    render(<PluginsPage />);
    const section = await screen.findByTestId("popular-plugins-section");
    expect(section.textContent).toContain("Popular plug-ins");
    expect(screen.getByTestId("popular-show-all").getAttribute("href")).toBe(
      "/settings?section=connections-apps",
    );

    const grid = screen.getByTestId("popular-plugins-grid");
    expect(within(grid).getByTestId("popular-card-notion").textContent).toContain("Hosted extension");
    expect(within(grid).getByTestId("popular-card-notion").textContent).toContain("By Notion");
    expect(within(grid).getByTestId("popular-verified-notion").getAttribute("title")).toContain("Checked 2026-12-17");
    expect(within(grid).getByTestId("popular-added-github").textContent).toContain("Added");

    // Switch to Practice & Accounting tab
    fireEvent.click(screen.getByTestId("popular-tab-practice"));
    expect(screen.getByTestId("popular-card-quickbooks_online").textContent).toContain("By Intuit");
    expect(screen.queryByTestId("popular-verified-quickbooks_online")).toBeNull();
  });

  it("opens inline connect dialog when pressing + and connects hosted server in place", async () => {
    render(<PluginsPage />);
    const addBtn = await screen.findByTestId("popular-add-notion");
    fireEvent.click(addBtn);
    const dialog = screen.getByTestId("popular-connect-dialog");
    expect(dialog.textContent).toContain("Notion");

    await act(async () => {
      fireEvent.click(screen.getByTestId("popular-connect-submit"));
    });

    expect(H.posts[0]).toEqual({
      path: "/mcp/servers",
      body: { name: "notion", transport: "http", url: "https://mcp.notion.com/mcp" },
    });
  });
});
