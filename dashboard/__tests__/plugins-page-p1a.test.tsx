/**
 * Plug-in plan P1a: the Plug-ins row and its page.
 *
 *  1. The left pane's fourth row is Plug-ins, directly under Everything, with
 *     the plug icon; Ctrl K and the page title name it the same.
 *  2. The page lists what `GET /plugins` read, one row each. A row's switch is
 *     drawn ONLY where its kind already has an on/off door, and presses that
 *     door (an extension: PATCH /mcp/servers/{name}; a web service: POST
 *     /integrations/{id}/enable), nothing else. A memory base and a program
 *     say how they are in words and link to their own page.
 *  3. The skills from elsewhere are ONE line linking to Skills.
 *  4. Nothing added: the empty state. A store that could not be read: said by
 *     name, and the empty state is NOT drawn.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => ({
  read: {} as unknown,
  gets: [] as string[],
  patches: [] as { path: string; body: unknown }[],
  posts: [] as { path: string; body: unknown }[],
  getError: null as Error | null,
  /** Fail every read after the first. */
  failLaterGets: false,
  patchError: null as Error | null,
  patchAnswer: { name: "ledger", changed: true, reloaded: false, note: null } as unknown,
  holdPatch: null as null | Promise<void>,
  holdGet: null as null | Promise<void>,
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
    get: vi.fn(async (path: string) => {
      H.gets.push(path);
      if (H.holdGet) await H.holdGet;
      if (H.getError) throw H.getError;
      if (H.failLaterGets && H.gets.length > 1) throw new ApiError("boom", 500);
      return JSON.parse(JSON.stringify(H.read));
    }),
    patch: vi.fn(async (path: string, body: unknown) => {
      H.patches.push({ path, body });
      if (H.holdPatch) await H.holdPatch;
      if (H.patchError) throw H.patchError;
      return H.patchAnswer;
    }),
    post: vi.fn(async (path: string, body: unknown) => {
      H.posts.push({ path, body });
      return { id: "rates", enabled: false };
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
import { Plug } from "lucide-react";
import PluginsPage from "@/app/plugins/page";
import { ApiError } from "@/lib/api";
import { SIDEBAR_HREFS, SURFACES, surfaceFor } from "@/lib/surfaces";
import { labelForPath } from "@/lib/nav";
import {
  EMPTY_TITLE,
  PLUGINS_HREF,
  PLUGINS_LABEL,
  unreadableWords,
} from "@/lib/pluginWords";

const ROWS = [
  { kind: "extension", id: "ledger", name: "ledger", origin: "yours", on: true, switch: true, place: "/tools" },
  { kind: "extension", id: "office", name: "office", origin: "came_with_app", on: true, switch: true, place: "/tools" },
  { kind: "web_service", id: "rates", name: "Rates", origin: "yours", on: true, switch: true, place: "/connections" },
  { kind: "memory_base", id: "customers", name: "customers", origin: "yours", on: true, switch: false, place: "/memory" },
  {
    kind: "program", id: "c:/apps/ledger/ledger.exe", name: "Ledger", origin: "yours", on: true, access: "act",
    switch: false, place: "/settings?section=permissions-programs",
  },
  {
    kind: "program", id: "c:/apps/viewer/viewer.exe", name: "Viewer", origin: "yours", on: true, access: "read",
    switch: false, place: "/settings?section=permissions-programs",
  },
  {
    kind: "program", id: "c:/apps/notes/notes.exe", name: "notes.exe", origin: "yours", on: false, access: "off",
    switch: false, place: "/settings?section=permissions-programs",
  },
];
/** What the page writes as each row's `data-plugin`: a program's name, never its path. */
const SHOWN = ["ledger", "office", "rates", "customers", "Ledger", "Viewer", "notes.exe"];

/** True when `b` comes after `a` in the page. */
function after(a: Element, b: Element): boolean {
  return Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
}

function read(over: Record<string, unknown> = {}) {
  return {
    plugins: ROWS,
    kinds: ["extension", "web_service", "memory_base", "program", "skill"].map((kind) => ({ kind, more: false })),
    skills_elsewhere: 0,
    skills_place: "/skills",
    unreadable: [],
    ...over,
  };
}

beforeEach(() => {
  H.read = read();
  H.gets = [];
  H.patches = [];
  H.posts = [];
  H.getError = null;
  H.failLaterGets = false;
  H.patchError = null;
  H.patchAnswer = { name: "ledger", changed: true, reloaded: false, note: null };
  H.holdPatch = null;
  H.holdGet = null;
});
afterEach(() => cleanup());

describe("the row", () => {
  it("is the fourth row of the left pane, under Everything, with the plug icon", () => {
    expect([...SIDEBAR_HREFS]).toEqual(["/chat", "/terminals", "/everything", PLUGINS_HREF]);
    const s = surfaceFor(PLUGINS_HREF);
    expect(s?.label).toBe("Plug-ins");
    expect(s?.icon).toBe(Plug);
    expect(s?.group).toBe("primary");
    // Ctrl K reads SURFACES; the crumb names the page the same.
    expect(SURFACES.filter((x) => x.href === PLUGINS_HREF)).toHaveLength(1);
    expect(s?.aliases).toContain("plugins");
    expect(labelForPath(PLUGINS_HREF)).toBe(PLUGINS_LABEL);
  });
});

describe("the page", () => {
  it("lists each thing with what it is and where it came from", async () => {
    render(<PluginsPage />);
    const list = await screen.findByTestId("plugins-list");
    expect(H.gets).toEqual(["/plugins"]);
    expect(screen.getByRole("heading", { name: "Plug-ins" })).toBeTruthy();
    const items = within(list).getAllByRole("listitem");
    expect(items.map((li) => li.getAttribute("data-plugin"))).toEqual(SHOWN);
    expect(items[0].textContent).toContain("Extension · You added it");
    expect(items[1].textContent).toContain("Extension · Comes with Iron Jarvis");
    expect(items[2].textContent).toContain("Web service · You added it");
    expect(items[3].textContent).toContain("Memory base");
    expect(items[4].textContent).toContain("Program on this PC");
    // A program's path is never written into the page.
    expect(document.body.innerHTML).not.toContain("c:/apps");
  });

  it("a program says its answer in the Programs page's own words", async () => {
    render(<PluginsPage />);
    const list = await screen.findByTestId("plugins-list");
    const said = within(list)
      .getAllByTestId("plugin-state-program")
      .map((el) => el.textContent);
    expect(said).toEqual(["May read and act", "May read", "Switched off"]);
  });

  it("an answer the Programs page does not know reads off there and here", async () => {
    H.read = read({ plugins: [{ ...ROWS[4], access: "maybe", on: true }] });
    render(<PluginsPage />);
    expect((await screen.findByTestId("plugin-state-program")).textContent).toBe("Switched off");
  });

  it("each place link is named for its row; the words on screen stay short", async () => {
    render(<PluginsPage />);
    const list = await screen.findByTestId("plugins-list");
    const links = within(list).getAllByTestId("plugin-place");
    expect(links[0].getAttribute("aria-label")).toBe("Open Tools for ledger");
    expect(links[0].textContent).toBe("Open Tools");
    expect(within(list).getByRole("link", { name: "Open Connections for Rates" })).toBeTruthy();
  });

  it("draws a switch only where the kind already has one; the others say how they are", async () => {
    render(<PluginsPage />);
    const list = await screen.findByTestId("plugins-list");
    const items = within(list).getAllByRole("listitem");
    const switches = items.map((li) => within(li).queryAllByRole("switch").length);
    expect(switches).toEqual([1, 1, 1, 0, 0, 0, 0]);
    expect(within(items[3]).getByTestId("plugin-state-memory_base").textContent).toBe("Always searched");
    expect(within(items[6]).getByTestId("plugin-state-program").textContent).toBe("Switched off");
    expect(within(items[3]).getByRole("link", { name: "Open Memory for customers" }).getAttribute("href")).toBe(
      "/memory",
    );
    expect(within(items[6]).getByRole("link", { name: "Open Programs for notes.exe" }).getAttribute("href")).toBe(
      "/settings?section=permissions-programs",
    );
    expect(within(items[0]).getByRole("switch").getAttribute("aria-checked")).toBe("true");
  });

  it("an extension's switch presses the extension's own door, then reads again", async () => {
    render(<PluginsPage />);
    const list = await screen.findByTestId("plugins-list");
    const row = within(list).getAllByRole("listitem")[0];
    await act(async () => {
      fireEvent.click(within(row).getByRole("switch", { name: "Use ledger" }));
    });
    await waitFor(() => expect(H.gets).toHaveLength(2));
    expect(H.patches).toEqual([{ path: "/mcp/servers/ledger", body: { enabled: false } }]);
    expect(H.posts).toEqual([]);
    expect(screen.getByTestId("plugins-note").textContent).toContain('"ledger" is off.');
  });

  it("a web service's switch presses the web service's own door", async () => {
    render(<PluginsPage />);
    const list = await screen.findByTestId("plugins-list");
    const row = within(list).getAllByRole("listitem")[2];
    await act(async () => {
      fireEvent.click(within(row).getByRole("switch", { name: "Use Rates" }));
    });
    await waitFor(() => expect(H.gets).toHaveLength(2));
    expect(H.posts).toEqual([{ path: "/integrations/rates/enable", body: { enabled: false } }]);
    expect(H.patches).toEqual([]);
  });

  it("what a door refuses is said in its own words, and the list is read again", async () => {
    H.patchError = new ApiError("This extension is locked.", 409);
    render(<PluginsPage />);
    const list = await screen.findByTestId("plugins-list");
    await act(async () => {
      fireEvent.click(within(within(list).getAllByRole("listitem")[1]).getByRole("switch"));
    });
    await waitFor(() => expect(screen.getByTestId("plugins-note").textContent).toBe("This extension is locked."));
    await waitFor(() => expect(H.gets).toHaveLength(2));
  });

  it("a switch note that needs the extension's own row ends at the Tools page", async () => {
    H.read = read({ plugins: [{ ...ROWS[0], on: false }] });
    H.patchAnswer = { reloaded: false, tools_loaded: 0, sign_in: { needed: true, company: "Notion" } };
    render(<PluginsPage />);
    const sw = await screen.findByRole("switch", { name: "Use ledger" });
    await act(async () => {
      fireEvent.click(sw);
    });
    await waitFor(() =>
      expect(screen.getByTestId("plugins-note").textContent).toBe(
        '"ledger" is on. It signs in on Notion\'s own page: press Sign in with Notion on its row in Tools.',
      ),
    );
  });

  it("a switched-on extension that did not start says to open Tools, not a row this page lacks", async () => {
    H.read = read({ plugins: [{ ...ROWS[0], on: false }] });
    H.patchAnswer = { reloaded: false, tools_loaded: 0, note: "the program was not found" };
    render(<PluginsPage />);
    const sw = await screen.findByRole("switch", { name: "Use ledger" });
    await act(async () => {
      fireEvent.click(sw);
    });
    await waitFor(() =>
      expect(screen.getByTestId("plugins-note").textContent).toBe(
        '"ledger" is on, but it didn\'t start: the program was not found. Open Tools to retry.',
      ),
    );
  });

  it("a press never moves a row: its note comes under the list, above the skills line", async () => {
    H.read = read({ skills_elsewhere: 3, kinds: [{ kind: "web_service", more: true }] });
    render(<PluginsPage />);
    const list = await screen.findByTestId("plugins-list");
    await act(async () => {
      fireEvent.click(within(list).getByRole("switch", { name: "Use Rates" }));
    });
    const note = await screen.findByTestId("plugins-note");
    expect(note.getAttribute("role")).toBe("status");
    expect(after(list, note)).toBe(true);
    expect(after(screen.getByTestId("plugins-more"), note)).toBe(true);
    expect(after(note, screen.getByTestId("plugins-skills-line"))).toBe(true);
  });

  it("a press's line out of the window is brought only as far as needed", async () => {
    const seen: unknown[] = [];
    const had = Object.getOwnPropertyDescriptor(Element.prototype, "scrollIntoView");
    Object.defineProperty(Element.prototype, "scrollIntoView", {
      configurable: true,
      value(this: Element, arg: unknown) {
        seen.push([this.getAttribute("data-testid"), arg]);
      },
    });
    try {
      render(<PluginsPage />);
      const list = await screen.findByTestId("plugins-list");
      await act(async () => {
        fireEvent.click(within(list).getByRole("switch", { name: "Use Rates" }));
      });
      await screen.findByTestId("plugins-note");
      await waitFor(() => expect(seen).toContainEqual(["plugins-said", { block: "nearest" }]));
    } finally {
      if (had) Object.defineProperty(Element.prototype, "scrollIntoView", had);
      else delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
  });

  it("a press on one row never frees another row's switch mid-request", async () => {
    let release: () => void = () => {};
    H.holdPatch = new Promise<void>((r) => {
      release = r;
    });
    render(<PluginsPage />);
    const list = await screen.findByTestId("plugins-list");
    const ledger = within(list).getByRole("switch", { name: "Use ledger" });
    await act(async () => {
      fireEvent.click(ledger);
    });
    expect((ledger as HTMLButtonElement).disabled).toBe(true);
    await act(async () => {
      fireEvent.click(within(list).getByRole("switch", { name: "Use Rates" }));
    });
    await waitFor(() => expect(H.gets.length).toBeGreaterThanOrEqual(2));
    // Rates is done; ledger's press is still on its way.
    expect((within(list).getByRole("switch", { name: "Use ledger" }) as HTMLButtonElement).disabled).toBe(true);
    await act(async () => {
      release();
    });
    await waitFor(() =>
      expect((within(list).getByRole("switch", { name: "Use ledger" }) as HTMLButtonElement).disabled).toBe(false),
    );
  });

  it("a press whose list could not be read again says so, never a note over a stale switch", async () => {
    H.failLaterGets = true;
    render(<PluginsPage />);
    const list = await screen.findByTestId("plugins-list");
    await act(async () => {
      fireEvent.click(within(list).getByRole("switch", { name: "Use Rates" }));
    });
    const line = await screen.findByTestId("plugins-refresh-failed");
    expect(line.textContent).toContain("The updated list couldn't load.");
    // Under the list too: it never moves a row.
    expect(after(within(document.body).getByTestId("plugins-list"), line)).toBe(true);
    expect(screen.queryByTestId("plugins-note")).toBeNull();
    expect(H.posts).toEqual([{ path: "/integrations/rates/enable", body: { enabled: false } }]);
  });

  it("the skills from elsewhere are one line with a link to Skills, never rows", async () => {
    H.read = read({ skills_elsewhere: 3 });
    render(<PluginsPage />);
    const line = await screen.findByTestId("plugins-skills-line");
    expect(line.textContent).toContain("3 skills came from outside Iron Jarvis.");
    expect(within(line).getByRole("link").getAttribute("href")).toBe("/skills");
    expect(within(screen.getByTestId("plugins-list")).getAllByRole("listitem")).toHaveLength(ROWS.length);
  });

  it("nothing added: the empty state", async () => {
    H.read = read({ plugins: [] });
    render(<PluginsPage />);
    const empty = await screen.findByTestId("empty-state");
    expect(empty.textContent).toContain(EMPTY_TITLE);
    expect(empty.textContent).toContain("with its switch where it has one.");
    expect(screen.queryByTestId("plugins-list")).toBeNull();
  });

  it("a store that could not be read is said by name and never shown as empty", async () => {
    H.read = read({
      plugins: [],
      kinds: [{ kind: "web_service", more: false }],
      unreadable: [{ kind: "extension", reason: "RuntimeError" }],
    });
    render(<PluginsPage />);
    const line = await screen.findByTestId("plugins-unreadable-extension");
    expect(line.textContent).toBe(unreadableWords("extension"));
    expect(line.textContent).toContain("Your extensions couldn't be read");
    // No engine word on hover.
    expect(line.getAttribute("title")).toBeNull();
    expect(document.body.innerHTML).not.toContain("RuntimeError");
    expect(screen.queryByTestId("empty-state")).toBeNull();
  });

  it("a read that fails says so and can be tried again", async () => {
    H.getError = new ApiError("boom", 500);
    render(<PluginsPage />);
    const line = await screen.findByTestId("plugins-load-failed");
    expect(line.textContent).toContain("What you plugged in couldn't load.");
  });

  it("shows a loading skeleton while fetching and offers Add plug-in links once loaded", async () => {
    let finish: () => void = () => {};
    H.holdGet = new Promise<void>((r) => {
      finish = r;
    });
    render(<PluginsPage />);
    const loading = screen.getByTestId("plugins-loading");
    expect(loading.getAttribute("aria-busy")).toBe("true");
    expect(loading.querySelectorAll(".skeleton").length).toBeGreaterThanOrEqual(3);
    await act(async () => {
      finish();
    });
    const add = await screen.findByTestId("plugins-add");
    expect(add.textContent).toContain("Add plug-in");
    expect(add.getAttribute("href")).toBe("/marketplace");
    expect(screen.getByTestId("plugins-open-tools").getAttribute("href")).toBe("/tools");
    expect(screen.queryByTestId("plugins-loading")).toBeNull();
  });
});
