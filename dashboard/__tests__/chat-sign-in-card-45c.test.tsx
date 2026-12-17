/**
 * Next leaps 45-c (idea 45, master plan R5.38): "add Notion" from chat.
 *
 * After the chat's card for an extension its company hosts is allowed, the
 * reply carries a sign-in card: it opens the company's own page (the address
 * the chat's tool started) ONCE by itself, says "Waiting for your browser",
 * and once the daemon answers "signed_in" it says which tools are ready, by
 * name. A card read again (a reload) never opens the page again: it asks
 * where the sign-in stands and says "signed in", or offers the press. A card
 * whose sign-in could not start offers the same press (it asks the daemon
 * for a fresh page). No token ever reaches the page.
 */

import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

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
    FakeApiError,
    gets: [] as string[],
    posts: [] as { path: string; body: unknown }[],
    where: { state: "waiting" } as Record<string, unknown>,
    start: { address: "https://auth.example.test/authorize?fresh=1", company: "Notion" } as Record<string, unknown>,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: api.FakeApiError,
  API_BASE: "http://api.test",
  ijToken: () => "tok",
  get: async (path: string) => {
    api.gets.push(path);
    if (path.endsWith("/sign-in")) return api.where;
    throw new api.FakeApiError(`unmocked GET ${path}`, 0);
  },
  post: async (path: string, body?: unknown) => {
    api.posts.push({ path, body });
    if (path.endsWith("/sign-in")) return api.start;
    return {};
  },
  patch: () => Promise.resolve({}),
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

import { ConfigCards } from "@/components/chat/ConfigCards";
import { decodeConfigCards, signInPage, type ConfigCard } from "@/lib/configCards";
import { toolsReadyWords } from "@/lib/signInWords";

const PAGE = "https://auth.example.test/authorize?client_id=c&state=s";

function card(extra: Record<string, unknown> = {}): ConfigCard[] {
  return decodeConfigCards([{ kind: "sign_in", name: "notion", company: "Notion", address: PAGE, ...extra }]);
}

let opens: string[] = [];

beforeEach(() => {
  api.gets.length = 0;
  api.posts.length = 0;
  api.where = { state: "waiting" };
  opens = [];
  vi.spyOn(window, "open").mockImplementation(((url?: string | URL) => {
    opens.push(String(url));
    return null;
  }) as typeof window.open);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("the chat's sign-in card (45-c)", () => {
  it("keeps only an https page with no name or password, and a plain extension name", () => {
    expect(card()[0]).toEqual({ kind: "sign_in", name: "notion", company: "Notion", address: PAGE });
    expect(signInPage("http://auth.example.test/authorize")).toBe("");
    expect(signInPage("https://me:pw@auth.example.test/authorize")).toBe("");
    expect(signInPage("https://:pw@auth.example.test/authorize")).toBe("");
    expect(signInPage("https://me@auth.example.test/authorize")).toBe("");
    expect(signInPage("javascript:alert(1)")).toBe("");
    expect(signInPage("http://127.0.0.1:5555/authorize")).toBe("http://127.0.0.1:5555/authorize");
    expect(decodeConfigCards([{ kind: "sign_in", name: "<b>x</b>", company: "N", address: PAGE }])).toEqual([]);
    expect(card({ opened: true })[0]).toMatchObject({ opened: true });
  });

  it("opens the company's page once by itself, waits, then says which tools are ready", async () => {
    const settled: ConfigCard[] = [];
    render(
      <StrictMode>
        <ConfigCards cards={card()} onSettle={(_i, next) => settled.push(next)} />
      </StrictMode>,
    );
    expect(opens).toEqual([PAGE]);
    expect(settled.at(-1)).toMatchObject({ kind: "sign_in", opened: true });
    expect(screen.getByText("notion: sign in on Notion's own page")).toBeTruthy();
    expect(screen.getByTestId("sign-in-waiting-notion").textContent).toContain("Waiting for your browser");
    expect((screen.getByTestId("sign-in-open-again-notion") as HTMLAnchorElement).href).toBe(PAGE);
    // The user comes back from the browser: the window gets the focus.
    api.where = { state: "signed_in", tools_ready: 11, tool_names: ["notion-fetch", "notion-search", "create-pages"] };
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
    });
    await waitFor(() =>
      expect(screen.getByTestId("sign-in-done-notion").textContent).toBe(
        "Signed in to Notion. Its 11 tools are ready: notion-fetch, notion-search, create-pages, and 8 more.",
      ),
    );
    expect(opens).toEqual([PAGE]);
    expect(api.posts).toEqual([]); // the tool's page was used; no second start
  });

  it("a card read again never opens the page again: signed in says so, else the press is offered", async () => {
    api.where = { state: "signed_in", tools_ready: 1, tool_names: ["echo"] };
    render(<ConfigCards cards={card({ opened: true })} onSettle={() => {}} />);
    await waitFor(() =>
      expect(screen.getByTestId("sign-in-done-notion").textContent).toBe("Signed in to Notion. Its tool is ready: echo."),
    );
    expect(opens).toEqual([]);
    cleanup();
    api.where = { state: "needed", words: "Not signed in yet." };
    render(<ConfigCards cards={card({ opened: true })} onSettle={() => {}} />);
    await waitFor(() => expect(api.gets.filter((g) => g === "/mcp/servers/notion/sign-in").length).toBe(2));
    expect(screen.getByTestId("sign-in-notion").textContent).toContain("Sign in with Notion");
    expect(opens).toEqual([]);
  });

  it("a sign-in that could not start offers the press, which asks for a fresh page", async () => {
    render(<ConfigCards cards={card({ address: "" })} onSettle={() => {}} />);
    expect(opens).toEqual([]);
    fireEvent.click(screen.getByTestId("sign-in-notion"));
    await waitFor(() => expect(opens).toEqual(["https://auth.example.test/authorize?fresh=1"]));
    expect(api.posts.map((p) => p.path)).toEqual(["/mcp/servers/notion/sign-in"]);
  });

  it("names a few tools and counts the rest, or falls back to the count alone", () => {
    expect(toolsReadyWords("Linear", 2, ["a", "b"])).toBe("Signed in to Linear. Its 2 tools are ready: a, b.");
    expect(toolsReadyWords("Linear", 3, [])).toBe("Signed in to Linear. 3 tools ready.");
    expect(toolsReadyWords("Linear", 0, ["a"])).toBe("Signed in to Linear. Its tools did not load yet: see its row below.");
  });
});
