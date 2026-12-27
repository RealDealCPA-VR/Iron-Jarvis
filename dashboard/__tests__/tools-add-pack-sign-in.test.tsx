/**
 * Next leaps 45-a (idea 45, master plan R3.28): Tools › Add a tool › "Paste
 * its address". An extension that signs in through the browser shows ONE
 * press, "Sign in with <company>": it asks the daemon for the company's page
 * (POST /mcp/servers/{name}/sign-in), opens it in the user's own browser
 * (window.open; the desktop app hands it to the system browser), says
 * "Waiting for your browser" and asks where it stands only while that line
 * is on screen and the page is visible, until the tools are listed. When a
 * sign-in runs out, the extension's row in Tools offers the SAME press (no
 * Retry: a Retry cannot sign in). No token ever reaches the page.
 *
 * The page's data seams are mocked (the tools-add-pack-v1343 harness).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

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
    servers: [] as Record<string, unknown>[],
    addResult: {} as Record<string, unknown>,
    startResult: null as Record<string, unknown> | null,
    startError: null as Error | null,
    where: { state: "waiting" } as Record<string, unknown>,
    whereError: null as Error | null,
    reloadResult: {} as Record<string, unknown>,
    afterReload: null as Record<string, unknown>[] | null,
    sources: [] as Record<string, unknown>[],
    preview: { servers: [], unrecognised: false } as Record<string, unknown>,
    apply: { added: [], skipped: [] } as Record<string, unknown>,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: api.FakeApiError,
  API_BASE: "",
  ijToken: () => "",
  sseUrl: (p: string) => p,
  wsUrl: (p: string) => p,
  onUnauthorizedChange: () => () => {},
  onRequestErrorChange: () => () => {},
  get: async (path: string) => {
    api.gets.push(path);
    if (path === "/mcp/servers") return { servers: api.servers };
    if (path === "/mcp/catalog") return { catalog: [] };
    if (path === "/tools/custom") return { tools: [] };
    if (path === "/mcp/import/sources") return { sources: api.sources };
    if (path.endsWith("/sign-in")) {
      if (api.whereError) throw api.whereError;
      return api.where;
    }
    return {};
  },
  post: async (path: string, body?: unknown) => {
    api.posts.push({ path, body });
    if (path.endsWith("/reload?detail=1")) {
      // The daemon's Retry: what the row reads afterwards is its own.
      if (api.afterReload) api.servers = api.afterReload;
      return api.reloadResult;
    }
    if (path === "/mcp/import/preview") return api.preview;
    if (path === "/mcp/import/apply") return api.apply;
    if (path === "/mcp/servers") return { ...api.addResult, name: (body as { name: string }).name };
    if (path.endsWith("/sign-in")) {
      if (api.startError) throw api.startError;
      return api.startResult;
    }
    return {};
  },
  put: async () => ({}),
  patch: async () => ({}),
  del: async () => ({}),
}));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: true }) }));
vi.mock("@/lib/useDesktopNotifications", () => ({
  useDesktopNotifications: () => ({
    supported: true,
    permission: "granted" as const,
    requestPermission: async () => "granted" as const,
    notify: () => {},
  }),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: () => {}, push: () => {}, refresh: () => {} }),
  useSearchParams: () => new URLSearchParams(""),
  usePathname: () => "/",
}));
vi.mock("@/components/motion", () => ({
  PageShell: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
  Reveal: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));

const { AddPack } = await import("@/components/tools/AddPack");
const ToolsPage = (await import("@/components/settings/pages/ToolsPage")).default;
const words = await import("@/lib/signInWords");
const { DOOR_LABELS } = await import("@/lib/addPackWords");

/** The company's page, as the daemon answers it (a fake address). */
const ADDRESS = "https://sign-in.example.test/authorize?client_id=ij45a-client&state=s1";
const opened: unknown[][] = [];

beforeEach(() => {
  api.gets = [];
  api.posts = [];
  api.servers = [];
  api.addResult = {
    added: true,
    tools_loaded: 0,
    note: "saved — it needs you to sign in with Notion: press Sign in with Notion",
    sign_in: { needed: true, company: "Notion" },
  };
  api.startResult = { name: "notion", state: "waiting", address: ADDRESS, company: "Notion" };
  api.startError = null;
  api.where = { state: "waiting", company: "Notion" };
  api.whereError = null;
  api.reloadResult = {};
  api.afterReload = null;
  api.sources = [];
  api.preview = { servers: [], unrecognised: false };
  api.apply = { added: [], skipped: [] };
  opened.length = 0;
  vi.spyOn(window, "open").mockImplementation((...args: unknown[]) => {
    opened.push(args);
    return null;
  });
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "Date"] });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
});

const signInGets = () => api.gets.filter((p) => p === "/mcp/servers/notion/sign-in");

async function addByAddress() {
  const onAdded = vi.fn();
  render(<AddPack onAdded={onAdded} />);
  const tab = screen.getByTestId("add-pack-door-http");
  expect(tab.textContent).toContain("Paste its address");
  fireEvent.click(tab);
  const door = await screen.findByTestId("add-pack-http-door");
  fireEvent.change(within(door).getByTestId("add-pack-url"), { target: { value: "https://mcp.notion.com/mcp" } });
  fireEvent.change(within(door).getByTestId("add-pack-http-name"), { target: { value: "notion" } });
  fireEvent.click(within(door).getByTestId("add-pack-http-add"));
  const press = await within(door).findByTestId("sign-in-notion");
  return { door, press, onAdded };
}

describe("Paste its address, sign in, done", () => {
  it("the door is named Paste its address", () => {
    expect(DOOR_LABELS.http).toBe("Paste its address");
  });

  it("an extension that signs in shows Sign in with <company>; the press opens its page in the browser, waits, and lists the tools", async () => {
    const { door, press, onAdded } = await addByAddress();
    expect(press.textContent).toContain("Sign in with Notion");
    expect(within(door).getByTestId("add-pack-http-sign-in").textContent).toContain("Allow there");
    // No warn note for it: it is not a failure.
    expect(within(door).queryByTestId("add-pack-http-warn")).toBeNull();

    fireEvent.click(press);
    await within(door).findByTestId("sign-in-waiting-notion");
    expect(within(door).getByTestId("sign-in-waiting-notion").textContent).toContain("Waiting for your browser");
    expect(api.posts.filter((p) => p.path === "/mcp/servers/notion/sign-in")).toEqual([
      { path: "/mcp/servers/notion/sign-in", body: undefined },
    ]);
    expect(opened).toEqual([[ADDRESS, "_blank", "noopener,noreferrer"]]);
    // A blocked pop-up has a way: the page again, as a link (never shown as text).
    const again = within(door).getByTestId("sign-in-open-again-notion") as HTMLAnchorElement;
    expect(again.getAttribute("href")).toBe(ADDRESS);
    expect(again.textContent).toBe("Open Notion's page again");
    expect(document.body.textContent).not.toContain("ij45a-client");

    // It asks where it stands on the poll, and stops at signed in.
    api.where = { state: "signed_in", company: "Notion", tools_loaded: 3 };
    await act(async () => {
      await vi.advanceTimersByTimeAsync(words.SIGN_IN_POLL_MS);
    });
    const done = await within(door).findByTestId("sign-in-done-notion");
    expect(done.textContent).toBe("Signed in to Notion. 3 tools ready.");
    expect(onAdded).toHaveBeenCalled();
    const asked = signInGets().length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(words.SIGN_IN_POLL_MS * 3);
    });
    expect(signInGets().length).toBe(asked);
  });

  it("asks only while the page is visible, and at once when the window gets the focus back", async () => {
    const { door, press } = await addByAddress();
    fireEvent.click(press);
    await within(door).findByTestId("sign-in-waiting-notion");
    Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(words.SIGN_IN_POLL_MS * 3);
    });
    expect(signInGets()).toEqual([]);
    Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
    api.where = { state: "signed_in", company: "Notion", tools_loaded: 1 };
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
    });
    expect((await within(door).findByTestId("sign-in-done-notion")).textContent).toBe(
      "Signed in to Notion. 1 tool ready.",
    );
    expect(signInGets().length).toBe(1);
  });

  it("a sign-in that did not finish says why in the daemon's words and offers the press again", async () => {
    const { door, press } = await addByAddress();
    fireEvent.click(press);
    await within(door).findByTestId("sign-in-waiting-notion");
    api.where = {
      state: "failed",
      company: "Notion",
      words: "You did not allow it on Notion's page, so nothing was signed in. Press Sign in with Notion to try again.",
    };
    await act(async () => {
      await vi.advanceTimersByTimeAsync(words.SIGN_IN_POLL_MS);
    });
    const failed = await within(door).findByTestId("sign-in-failed-notion");
    expect(failed.textContent).toContain("You did not allow it on Notion's page");
    expect((within(door).getByTestId("sign-in-notion") as HTMLButtonElement).disabled).toBe(false);
  });

  it("stops waiting by itself after the wait limit when the daemon never answers, and offers the press again", async () => {
    const { door, press } = await addByAddress();
    fireEvent.click(press);
    await within(door).findByTestId("sign-in-waiting-notion");
    api.whereError = new api.FakeApiError("the daemon did not answer", 0);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(words.SIGN_IN_WAIT_LIMIT_MS - words.SIGN_IN_POLL_MS);
    });
    // Still waiting just short of the limit: a missed read is asked again.
    expect(within(door).getByTestId("sign-in-waiting-notion")).toBeTruthy();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(words.SIGN_IN_POLL_MS * 2);
    });
    const failed = await within(door).findByTestId("sign-in-failed-notion");
    expect(failed.textContent).toBe(words.notFinishedWords("Notion"));
    expect((within(door).getByTestId("sign-in-notion") as HTMLButtonElement).disabled).toBe(false);
    // ...and it has stopped asking.
    const asked = signInGets().length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(words.SIGN_IN_POLL_MS * 5);
    });
    expect(signInGets().length).toBe(asked);
  });

  it("a press the daemon refuses says its words (an extension with no browser sign-in)", async () => {
    api.startError = new api.FakeApiError(
      "Notion's sign-in asks for Iron Jarvis's public description, which is not published yet.",
      409,
    );
    const { door, press } = await addByAddress();
    fireEvent.click(press);
    expect((await within(door).findByTestId("sign-in-failed-notion")).textContent).toContain("not published yet");
    expect(opened).toEqual([]);
  });
});

/** An extension reached by its address, as the paste and import doors list it. */
function notionRow(source: string) {
  return {
    name: "notion",
    transport: "http",
    command: null,
    args: [],
    url: "https://mcp.notion.com/mcp",
    header_names: [],
    env_keys: [],
    secret_keys: [],
    exists: false,
    runtime_ready: true,
    launcher_note: null,
    source,
    origin: source,
  };
}

describe("an extension that signs in, added by pasting or from another app", () => {
  it.each(["paste", "sources"])(
    "the %s door's press, once signed in, has the page re-read its Tools list",
    async (door) => {
      api.preview = { servers: [notionRow("paste")], unrecognised: false };
      api.sources = [
        {
          source: "claude-desktop",
          label: "Claude Desktop",
          origin: "C:\\AppData\\Claude\\claude_desktop_config.json",
          readable: true,
          note: "",
          servers: [notionRow("claude-desktop")],
        },
      ];
      api.apply = {
        added: [
          {
            name: "notion",
            tools_loaded: 0,
            note: "saved — it needs you to sign in with Notion: press Sign in with Notion",
            state: "failed",
            sign_in: { needed: true, company: "Notion" },
          },
        ],
        skipped: [],
      };
      const onAdded = vi.fn();
      render(<AddPack onAdded={onAdded} />);
      if (door === "paste") {
        fireEvent.click(screen.getByTestId("add-pack-door-paste"));
        const box = await screen.findByTestId("add-pack-paste");
        fireEvent.change(box, { target: { value: "https://mcp.notion.com/mcp" } });
        fireEvent.blur(box);
        await screen.findByTestId("import-row-notion");
        fireEvent.click(screen.getByTestId("add-pack-apply"));
      } else {
        await screen.findByTestId("import-row-notion");
        fireEvent.click(screen.getByTestId("import-source-apply-claude-desktop"));
      }
      const outcome = await screen.findByTestId("import-result-notion");
      expect(outcome.getAttribute("data-outcome")).toBe("sign-in");
      // The add itself re-read the list once.
      expect(onAdded).toHaveBeenCalledTimes(1);

      fireEvent.click(within(outcome).getByTestId("sign-in-notion"));
      await within(outcome).findByTestId("sign-in-waiting-notion");
      api.where = { state: "signed_in", company: "Notion", tools_loaded: 2 };
      await act(async () => {
        await vi.advanceTimersByTimeAsync(words.SIGN_IN_POLL_MS);
      });
      expect((await within(outcome).findByTestId("sign-in-done-notion")).textContent).toBe(
        "Signed in to Notion. 2 tools ready.",
      );
      // ...and the sign-in has it re-read again, so the row below lists the tools.
      expect(onAdded).toHaveBeenCalledTimes(2);
    },
  );
});

describe("its row in Tools when the sign-in runs out", () => {
  it("says it needs you to sign in again and offers the same press, never Retry", async () => {
    api.servers = [
      {
        name: "notion",
        command: "",
        transport: "http",
        url: "https://mcp.notion.com/mcp",
        tools_loaded: 0,
        tool_names: [],
        state: "failed",
        last_error: "SignInNeeded: extension 'notion' needs you to sign in again",
        reason: "it needs you to sign in again with Notion",
        fix: "Press Sign in with Notion on its row; Notion's own page opens in your browser.",
        enabled: true,
        auth: { company: "Notion", value_set: false },
        sign_in: { company: "Notion", signed_in: false, needed: true },
      },
    ];
    render(<ToolsPage />);
    const line = await screen.findByTestId("mcp-sign-in-notion");
    expect(line.textContent).toContain("notion: needs you to sign in again with Notion.");
    expect(within(line).getByTestId("sign-in-notion").textContent).toContain("Sign in with Notion");
    expect(screen.queryByTestId("mcp-retry-notion")).toBeNull();
    expect(screen.queryByTestId("mcp-last-error-notion")).toBeNull();
    // The line sits in a column that keeps a real width on a phone (the
    // row's buttons wrap under it at 390 px, never squeeze it).
    const row = document.querySelector('[data-pack-row="notion"]') as HTMLElement;
    const words = row.firstElementChild?.firstElementChild as HTMLElement;
    expect(words.contains(line)).toBe(true);
    expect(words.className.split(" ")).toEqual(expect.arrayContaining(["min-w-[12rem]", "flex-1"]));
    expect(words.className.split(" ")).not.toContain("min-w-0");
    fireEvent.click(within(line).getByTestId("sign-in-notion"));
    await waitFor(() => expect(opened).toEqual([[ADDRESS, "_blank", "noopener,noreferrer"]]));
  });

  it("a row that needs the sign-in and holds no tools shows the press, never No tools loaded with Retry", async () => {
    // No load record yet (the daemon just started): no error, no state, zero
    // tools. The press is the way back; a Retry cannot sign in.
    api.servers = [
      {
        name: "notion",
        command: "",
        transport: "http",
        url: "https://mcp.notion.com/mcp",
        tools_loaded: 0,
        tool_names: [],
        enabled: true,
        sign_in: { company: "Notion", signed_in: false, needed: true },
      },
    ];
    render(<ToolsPage />);
    const line = await screen.findByTestId("mcp-sign-in-notion");
    expect(line.textContent).toContain("notion needs you to sign in.");
    expect(within(line).getByTestId("sign-in-notion").textContent).toContain("Sign in with Notion");
    expect(screen.queryByTestId("mcp-no-tools-notion")).toBeNull();
    expect(screen.queryByTestId("mcp-retry-notion")).toBeNull();
    expect(screen.queryByTestId("mcp-last-error-notion")).toBeNull();
  });

  it("a Retry of an extension that answered 401 and turns out to sign in shows the press, not the failure", async () => {
    // Saved before the sign-in was found (an add whose check failed for a
    // passing reason, a row saved by an older version): today's refusal.
    api.servers = [
      {
        name: "notion",
        command: "",
        transport: "http",
        url: "https://mcp.notion.com/mcp",
        tools_loaded: 0,
        tool_names: [],
        state: "failed",
        last_error: "SignInNeeded: extension 'notion' answered HTTP 401 Unauthorized: it wants a sign-in or a key",
        reason: "the extension refused our credentials",
        fix: "Change its key or token, then press Retry.",
        enabled: true,
      },
    ];
    // The daemon's Retry asks it whether it signs in through the browser; it
    // does, so the row now names its sign-in.
    api.reloadResult = {
      ok: false,
      tools_loaded: 0,
      last_error: "PackLoadFailed: extension 'notion' needs you to sign in",
    };
    api.afterReload = [
      {
        ...api.servers[0],
        last_error: "PackLoadFailed: extension 'notion' needs you to sign in",
        reason: "it needs you to sign in with Notion",
        fix: "Press Sign in with Notion on its row; Notion's own page opens in your browser.",
        auth: { company: "Notion", value_set: false },
        sign_in: { company: "Notion", signed_in: false, needed: true },
      },
    ];
    render(<ToolsPage />);
    fireEvent.click(await screen.findByTestId("mcp-retry-notion"));
    const line = await screen.findByTestId("mcp-sign-in-notion");
    expect(within(line).getByTestId("sign-in-notion").textContent).toContain("Sign in with Notion");
    expect(api.posts.map((p) => p.path)).toContain("/mcp/servers/notion/reload?detail=1");
    await waitFor(() => expect(screen.queryByTestId("mcp-retry-notion")).toBeNull());
    // The Retry's own failure is not repeated under the line that says it.
    expect(screen.queryByTestId("mcp-test-fail-notion")).toBeNull();
    expect(screen.queryByTestId("mcp-last-error-notion")).toBeNull();
  });

  it("switching on an extension that signs in says to press Sign in, never retry", async () => {
    const { switchedNote } = await import("@/lib/extensionWords");
    const note = switchedNote("notion", true, {
      enabled: true,
      reloaded: false,
      tools_loaded: 0,
      note: "switched on — it needs you to sign in with Notion: press Sign in with Notion",
      sign_in: { company: "Notion", needed: true },
    });
    expect(note).toEqual({
      text: '"notion" is on. It signs in on Notion\'s own page: press Sign in with Notion on its row.',
      warn: false,
    });
    // Any other extension that did not start reads as before.
    expect(
      switchedNote("other", true, {
        reloaded: false,
        tools_loaded: 0,
        note: "switched on, but it did not start: the extension refused our credentials; see its row for the fix",
      }),
    ).toEqual({
      text: '"other" is on, but it didn\'t start: the extension refused our credentials. Open its row to retry.',
      warn: true,
    });
  });

  it("a row that signs in and is signed in reads as any other", async () => {
    api.servers = [
      {
        name: "notion",
        command: "",
        transport: "http",
        url: "https://mcp.notion.com/mcp",
        tools_loaded: 2,
        tool_names: ["search", "fetch"],
        state: "ok",
        enabled: true,
        sign_in: { company: "Notion", signed_in: true, needed: false },
      },
    ];
    render(<ToolsPage />);
    expect((await screen.findByTestId("mcp-state-notion")).textContent).toContain("2 tools");
    expect(screen.queryByTestId("mcp-sign-in-notion")).toBeNull();
  });
});
