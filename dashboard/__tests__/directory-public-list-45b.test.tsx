// @vitest-environment jsdom
/**
 * Next leaps 45-b (idea 45 "Any extension with one sign-in", master plan
 * R5.37): the public list of extensions, searched from inside the
 * Directory's own search box. The dashboard half:
 *
 *  - typing filters the Directory's cards and sends NOTHING; once words are
 *    typed, the line "Not here? Search all public extensions" and the
 *    sentence saying only those words are sent, and where, are under the box;
 *  - Enter in the box, or the line, sends the words once (GET
 *    /mcp/public-search?q=); the same words pressed again ask again;
 *  - each result shows its name, what it does (or that its description was
 *    left out), hosted or on this PC, and a key or a sign-in;
 *  - Add opens the paste door's own rows for it (POST /mcp/import/preview
 *    with the result's text, then "Add selected" posts /mcp/import/apply with
 *    the same text), and a hosted extension that wants a sign-in shows 45-a's
 *    "Sign in with <company>";
 *  - More results sends the list's cursor and the names already shown;
 *  - an answer that arrives after a newer press never replaces it;
 *  - what a result needs, and why some were left out, is said only as the
 *    list says it.
 *
 * The page's data seams are mocked; nothing is sent anywhere.
 */
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { StrictMode } from "react";
import type React from "react";

const H = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    FakeApiError,
    gets: [] as string[],
    posts: [] as { path: string; body: unknown }[],
    connectors: [] as Record<string, unknown>[],
    answers: [] as unknown[],
    searchError: null as Error | null,
    preview: { servers: [], unrecognised: false } as Record<string, unknown>,
    apply: { added: [], skipped: [] } as Record<string, unknown>,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "",
  ijToken: () => "",
  sseUrl: (p: string) => p,
  wsUrl: (p: string) => p,
  onUnauthorizedChange: () => () => {},
  onRequestErrorChange: () => () => {},
  get: vi.fn(async (path: string) => {
    H.gets.push(path);
    if (path === "/connectors") return { connectors: H.connectors, categories: ["Productivity"] };
    if (path === "/mcp/import/sources") return { sources: [] };
    if (path.startsWith("/mcp/public-search")) {
      if (H.searchError) throw H.searchError;
      // An answer may be a promise the test settles later (an answer that
      // arrives late).
      const next = H.answers.shift() ?? { results: [] };
      const value = next instanceof Promise ? await next : next;
      return JSON.parse(JSON.stringify(value));
    }
    if (path.endsWith("/sign-in")) return { state: "waiting", company: "Example" };
    return {};
  }),
  post: vi.fn(async (path: string, body?: unknown) => {
    H.posts.push({ path, body });
    if (path === "/mcp/import/preview") return H.preview;
    if (path === "/mcp/import/apply") return H.apply;
    return { ok: true };
  }),
  put: vi.fn(async () => ({})),
  patch: vi.fn(async () => ({})),
  del: vi.fn(async () => ({})),
}));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: true }) }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: () => {}, push: () => {}, refresh: () => {} }),
  useSearchParams: () => new URLSearchParams(""),
  usePathname: () => "/",
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));
vi.mock("@/components/motion", () => ({
  PageShell: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
  Reveal: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));

const { __resetApiCache } = await import("@/lib/apiCache");
const DirectoryPage = (await import("@/components/settings/pages/DirectoryPage")).default;
const W = await import("@/lib/publicListWords");

const HOSTED_TEXT = JSON.stringify(
  { mcpServers: { "example-notes": { type: "http", url: "https://mcp.example-notes.test/mcp" } } },
  null,
  2,
);
const LOCAL_TEXT = JSON.stringify(
  {
    mcpServers: {
      "notes-local": { command: "npx", args: ["-y", "@someone/notes-mcp@0.1.4"], env: { NOTES_DIR: "${NOTES_DIR}" } },
    },
  },
  null,
  2,
);

function hosted(over: Record<string, unknown> = {}) {
  return {
    id: "test.example-notes/notes",
    name: "Example Notes",
    about: "Search, read and write your notes.",
    about_left_out: false,
    version: "1.0.0",
    runs: "hosted",
    host: "mcp.example-notes.test",
    company: "Example",
    program: "",
    needs: [],
    secret_needs: [],
    add_name: "example-notes",
    add_text: HOSTED_TEXT,
    ...over,
  };
}

function local(over: Record<string, unknown> = {}) {
  return {
    id: "io.github.someone/notes-local",
    name: "Notes on this PC",
    about: "",
    about_left_out: true,
    version: "0.1.4",
    runs: "this_pc",
    host: "",
    company: "",
    program: "@someone/notes-mcp",
    needs: ["NOTES_DIR", "NOTES_KEY"],
    secret_needs: ["NOTES_KEY"],
    add_name: "notes-local",
    add_text: LOCAL_TEXT,
    ...over,
  };
}

function answer(results: unknown[], over: Record<string, unknown> = {}) {
  return { words: "notes", results, next: "", left_out: 0, sent_to: "registry.modelcontextprotocol.io", ...over };
}

const searches = () => H.gets.filter((p) => p.startsWith("/mcp/public-search"));

beforeEach(() => {
  __resetApiCache();
  H.gets = [];
  H.posts = [];
  H.connectors = [];
  H.answers = [];
  H.searchError = null;
  H.preview = { servers: [], unrecognised: false };
  H.apply = { added: [], skipped: [] };
});
afterEach(() => {
  cleanup();
});

async function openPage() {
  render(<DirectoryPage />);
  await waitFor(() => expect(H.gets).toContain("/connectors"));
  return screen.getByLabelText("Search connections") as HTMLInputElement;
}

describe("the Directory's search reaches the public list of extensions", () => {
  it("typing sends nothing; the line and what it sends are under the box", async () => {
    const box = await openPage();
    expect(screen.queryByTestId("public-search-line")).toBeNull();
    for (const text of ["n", "no", "not", "note", "notes"]) {
      fireEvent.change(box, { target: { value: text } });
    }
    const line = await screen.findByTestId("public-search-line");
    expect(within(line).getByTestId("public-search-press").textContent).toBe(W.SEARCH_PUBLIC_LABEL);
    expect(within(line).getByTestId("public-search-sends").textContent).toBe(
      "Pressing it, or Enter, sends only the words you typed to the public list of extensions at registry.modelcontextprotocol.io.",
    );
    // Another key is not Enter.
    fireEvent.keyDown(box, { key: "s" });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(searches()).toEqual([]);
    expect(screen.queryByTestId("public-results")).toBeNull();
  });

  it("Enter sends the typed words once, and the results say what each is", async () => {
    const unchecked = local({
      id: "io.github.someone/plain",
      name: "Plain notes",
      about_why: "unchecked",
      needs: [],
      secret_needs: [],
      add_name: "plain-notes",
    });
    H.answers = [answer([hosted(), local(), unchecked], { left_out: 3, left_out_withdrawn: 1 })];
    const box = await openPage();
    fireEvent.change(box, { target: { value: "  notes " } });
    fireEvent.keyDown(box, { key: "Enter" });
    const list = await screen.findByTestId("public-result-list");
    expect(searches()).toEqual(["/mcp/public-search?q=notes"]);

    const one = within(list).getByTestId("public-result-example-notes");
    expect(one.textContent).toContain("Example Notes");
    expect(within(one).getByTestId("public-runs-example-notes").textContent).toBe("Hosted at mcp.example-notes.test");
    expect(within(one).getByTestId("public-about-example-notes").textContent).toBe(
      "Search, read and write your notes.",
    );
    expect(within(one).getByTestId("public-access-example-notes").textContent).toBe(
      "If it asks you to sign in, you do it on Example's own page.",
    );

    const two = within(list).getByTestId("public-result-notes-local");
    expect(within(two).getByTestId("public-runs-notes-local").textContent).toContain("Runs on this PC");
    expect(within(two).getByTestId("public-about-left-out-notes-local").textContent).toBe(W.ABOUT_LEFT_OUT);
    expect(within(two).getByTestId("public-access-notes-local").textContent).toBe(
      "Needs a key: NOTES_KEY. Asks for: NOTES_DIR.",
    );
    // A description the guard could not check is said so, never as instructions;
    // a program that names nothing is said as the list says it.
    const three = within(list).getByTestId("public-result-plain-notes");
    expect(within(three).getByTestId("public-about-left-out-plain-notes").textContent).toBe(
      "Its description was left out: Iron Jarvis could not check it.",
    );
    expect(within(three).getByTestId("public-access-plain-notes").textContent).toBe(
      "The list names no key or sign-in for it.",
    );
    // Each kind left out is said as it is.
    expect(screen.getByTestId("public-left-out").textContent).toBe(
      "2 more were left out: Iron Jarvis cannot add them safely as the list describes them. " +
        "1 more was left out: the list marks it as removed or no longer recommended.",
    );
    expect(H.posts).toEqual([]);
  });

  it("one press is one request, even when React runs the page's effects twice", async () => {
    // Development runs every effect twice (StrictMode); the words are still
    // sent once per press.
    H.answers = [answer([hosted()]), answer([hosted()])];
    render(
      <StrictMode>
        <DirectoryPage />
      </StrictMode>,
    );
    await waitFor(() => expect(H.gets).toContain("/connectors"));
    const box = screen.getByLabelText("Search connections") as HTMLInputElement;
    fireEvent.change(box, { target: { value: "notes" } });
    fireEvent.keyDown(box, { key: "Enter" });
    await screen.findByTestId("public-result-example-notes");
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(searches()).toEqual(["/mcp/public-search?q=notes"]);
    fireEvent.keyDown(box, { key: "Enter" });
    await waitFor(() => expect(searches()).toHaveLength(2));
    await screen.findByTestId("public-result-example-notes");
  });

  it("the line sends too, and the same words pressed again ask again", async () => {
    H.searchError = new H.FakeApiError("The public list of extensions could not be reached. Try again in a moment.", 502);
    const box = await openPage();
    fireEvent.change(box, { target: { value: "notes" } });
    fireEvent.click(await screen.findByTestId("public-search-press"));
    await screen.findByText("The public list of extensions could not be reached. Try again in a moment.");
    expect(searches()).toHaveLength(1);
    H.searchError = null;
    H.answers = [answer([hosted()])];
    fireEvent.click(screen.getByTestId("public-search-press"));
    await screen.findByTestId("public-result-example-notes");
    expect(searches()).toEqual(["/mcp/public-search?q=notes", "/mcp/public-search?q=notes"]);
    // Hide puts it away; nothing more is sent.
    fireEvent.click(screen.getByTestId("public-results-hide"));
    expect(screen.queryByTestId("public-results")).toBeNull();
    expect(searches()).toHaveLength(2);
  });

  it("nothing matching is said, and nothing typed sends nothing", async () => {
    H.answers = [answer([], { words: "zzz" })];
    const box = await openPage();
    fireEvent.change(box, { target: { value: "   " } });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(screen.queryByTestId("public-search-line")).toBeNull();
    fireEvent.change(box, { target: { value: "zzz" } });
    fireEvent.keyDown(box, { key: "Enter" });
    expect((await screen.findByTestId("public-nothing")).textContent).toBe(
      "Nothing in the public list of extensions matches “zzz”.",
    );
    expect(searches()).toEqual(["/mcp/public-search?q=zzz"]);
  });

  it("Add goes through the paste door and offers the sign-in", async () => {
    H.answers = [answer([hosted()])];
    H.preview = {
      servers: [
        {
          name: "example-notes",
          transport: "http",
          command: null,
          args: [],
          url: "https://mcp.example-notes.test/mcp",
          header_names: [],
          env_keys: [],
          secret_keys: [],
          exists: false,
          runtime_ready: true,
          launcher_note: null,
          source: "paste",
          origin: "paste",
        },
      ],
      unrecognised: false,
    };
    H.apply = {
      added: [
        {
          name: "example-notes",
          tools_loaded: 0,
          note: "saved — it needs you to sign in with Example: press Sign in with Example",
          state: "failed",
          sign_in: { needed: true, company: "Example" },
        },
      ],
      skipped: [],
    };
    const box = await openPage();
    fireEvent.change(box, { target: { value: "example notes" } });
    fireEvent.keyDown(box, { key: "Enter" });
    const row = await screen.findByTestId("public-result-example-notes");
    expect(H.posts).toEqual([]);

    fireEvent.click(within(row).getByTestId("public-add-example-notes"));
    await within(row).findByTestId("import-row-example-notes");
    expect(H.posts).toEqual([{ path: "/mcp/import/preview", body: { text: HOSTED_TEXT } }]);

    fireEvent.click(within(row).getByTestId("add-pack-apply"));
    const outcome = await within(row).findByTestId("import-result-example-notes");
    expect(H.posts[1]).toEqual({
      path: "/mcp/import/apply",
      body: { text: HOSTED_TEXT, names: ["example-notes"], overrides: {}, auto_approve: false, replace: false },
    });
    expect(outcome.getAttribute("data-outcome")).toBe("sign-in");
    expect(within(outcome).getByTestId("sign-in-example-notes").textContent).toContain("Sign in with Example");
  });

  it("a key the list marks secret is typed into a password box and kept in the vault, whatever it is called", async () => {
    // None of these names reads as a secret by the door's name rule: the
    // preview's `secret_asks` (the list's own mark) is what makes them keys.
    H.answers = [
      answer([local({ needs: ["SMTP_PASS", "MAIL_DIR", "access_code"], secret_needs: ["SMTP_PASS", "access_code"] })]),
    ];
    H.preview = {
      servers: [
        {
          name: "notes-local",
          transport: "stdio",
          command: "npx",
          args: ["-y", "@someone/notes-mcp@0.1.4", "${access_code}"],
          url: "",
          header_names: [],
          env_keys: ["MAIL_DIR", "SMTP_PASS"],
          secret_keys: [],
          asks: ["SMTP_PASS", "MAIL_DIR", "access_code"],
          secret_asks: ["SMTP_PASS", "access_code"],
          exists: false,
          runtime_ready: true,
          launcher_note: null,
          source: "claude-code",
          origin: "paste",
        },
      ],
      unrecognised: false,
    };
    const box = await openPage();
    fireEvent.change(box, { target: { value: "notes" } });
    fireEvent.keyDown(box, { key: "Enter" });
    const row = await screen.findByTestId("public-result-notes-local");
    expect(within(row).getByTestId("public-access-notes-local").textContent).toBe(
      "Needs a key: SMTP_PASS, access_code. Asks for: MAIL_DIR.",
    );
    fireEvent.click(within(row).getByTestId("public-add-notes-local"));
    const pass = (await within(row).findByTestId("override-notes-local-SMTP_PASS")) as HTMLInputElement;
    expect(pass.type).toBe("password");
    expect((within(row).getByTestId("override-notes-local-access_code") as HTMLInputElement).type).toBe("password");
    expect((within(row).getByTestId("override-notes-local-MAIL_DIR") as HTMLInputElement).type).toBe("text");
    expect(within(row).getByText("Kept in the encrypted vault, never in the config file.")).toBeTruthy();
    expect(within(row).getByText("2 in vault")).toBeTruthy();
  });

  it("More results sends the list's cursor and the names already shown", async () => {
    H.answers = [
      answer([hosted()], { next: "io.example/next:1.0.0", left_out: 1, left_out_withdrawn: 1 }),
      answer([local(), hosted()], { next: "", left_out: 2, left_out_withdrawn: 0 }),
    ];
    const box = await openPage();
    fireEvent.change(box, { target: { value: "notes" } });
    fireEvent.keyDown(box, { key: "Enter" });
    fireEvent.click(await screen.findByTestId("public-more"));
    await screen.findByTestId("public-result-notes-local");
    expect(searches()[1]).toBe(
      "/mcp/public-search?q=notes&cursor=io.example%2Fnext%3A1.0.0&shown=example-notes",
    );
    // A result the page already shows is not shown twice; no next page, no press.
    expect(screen.getAllByTestId("public-result-example-notes")).toHaveLength(1);
    expect(screen.queryByTestId("public-more")).toBeNull();
    // What was left out is added up page by page, each kind apart.
    expect(screen.getByTestId("public-left-out").textContent).toBe(
      "2 more were left out: Iron Jarvis cannot add them safely as the list describes them. " +
        "1 more was left out: the list marks it as removed or no longer recommended.",
    );
  });

  it("an answer to an earlier press that arrives late never replaces the newest one", async () => {
    let release: (v: unknown) => void = () => {};
    const late = new Promise<unknown>((r) => {
      release = r;
    });
    H.answers = [late, answer([local()], { words: "notion" })];
    const box = await openPage();
    fireEvent.change(box, { target: { value: "notes" } });
    fireEvent.keyDown(box, { key: "Enter" });
    await waitFor(() => expect(searches()).toEqual(["/mcp/public-search?q=notes"]));
    fireEvent.change(box, { target: { value: "notion" } });
    fireEvent.keyDown(box, { key: "Enter" });
    await screen.findByTestId("public-result-notes-local");
    // Now the first press's answer arrives.
    await act(async () => {
      release(answer([hosted()]));
      await late;
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(screen.queryByTestId("public-result-example-notes")).toBeNull();
    expect(screen.getByTestId("public-result-notes-local")).toBeTruthy();
    expect(searches()).toEqual(["/mcp/public-search?q=notes", "/mcp/public-search?q=notion"]);
  });

  it("a press while More results is on its way wins: the old next page is never joined to it", async () => {
    let release: (v: unknown) => void = () => {};
    const lateMore = new Promise<unknown>((r) => {
      release = r;
    });
    H.answers = [
      answer([hosted()], { next: "io.example/next:1.0.0" }),
      lateMore,
      answer([hosted({ id: "test.example/fresh", name: "Fresh Notes", add_name: "fresh-notes" })]),
    ];
    const box = await openPage();
    fireEvent.change(box, { target: { value: "notes" } });
    fireEvent.keyDown(box, { key: "Enter" });
    fireEvent.click(await screen.findByTestId("public-more"));
    await waitFor(() => expect(searches()).toHaveLength(2));
    // A new press while the next page is still on its way.
    fireEvent.keyDown(box, { key: "Enter" });
    await screen.findByTestId("public-result-fresh-notes");
    await act(async () => {
      release(answer([local()], { next: "" }));
      await lateMore;
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(screen.queryByTestId("public-result-notes-local")).toBeNull();
    expect(screen.queryByTestId("public-result-example-notes")).toBeNull();
    expect(screen.getByTestId("public-result-fresh-notes")).toBeTruthy();
  });
});

describe("the public list's answer is read defensively", () => {
  it("a result without its add text, or of no known kind, is never drawn", () => {
    const read = W.readAnswer({
      results: [hosted(), { ...hosted(), add_text: "" }, { ...hosted(), runs: "elsewhere" }, "x", null],
      left_out: -3,
      next: 7,
    });
    expect(read.results.map((r) => r.add_name)).toEqual(["example-notes"]);
    expect(read.left_out).toBe(0);
    expect(read.next).toBe("");
  });

  it("says a key, a sign-in or nothing in one line, only as the list says it", () => {
    expect(W.accessWords({ runs: "hosted", company: "", needs: [], secret_needs: [] })).toBe(
      "If it asks you to sign in, you do it on its own page.",
    );
    // A program on this PC that names nothing: the list names nothing (it may
    // still want a sign-in of its own, which the list cannot say).
    expect(W.accessWords({ runs: "this_pc", company: "", needs: [], secret_needs: [], optional_needs: [] })).toBe(
      "The list names no key or sign-in for it.",
    );
    expect(W.accessWords({ runs: "hosted", company: "X", needs: ["hub_key"], secret_needs: ["hub_key"] })).toBe(
      "Needs a key: hub_key.",
    );
    // A key the list marks optional is never said as needed.
    expect(
      W.accessWords({ runs: "this_pc", company: "", needs: ["GH_KEY"], secret_needs: ["GH_KEY"], optional_needs: ["GH_KEY"] }),
    ).toBe("Can take a key: GH_KEY (optional).");
    // A hosted one whose key is optional may still ask for a sign-in.
    expect(
      W.accessWords({
        runs: "hosted",
        company: "Example",
        needs: ["Authorization"],
        secret_needs: ["Authorization"],
        optional_needs: ["Authorization"],
      }),
    ).toBe("Can take a key: Authorization (optional). If it asks you to sign in, you do it on Example's own page.");
    // Required and optional, keys and values: each said as it is.
    expect(
      W.accessWords({
        runs: "this_pc",
        company: "",
        needs: ["DIR", "KEY", "THEME", "TOKEN"],
        secret_needs: ["KEY", "TOKEN"],
        optional_needs: ["THEME", "TOKEN"],
      }),
    ).toBe("Needs a key: KEY. Can take a key: TOKEN (optional). Asks for: DIR. Can take a value: THEME (optional).");
  });

  it("says each kind left out as it is", () => {
    expect(W.leftOutWords(1)).toBe("1 more was left out: Iron Jarvis cannot add it safely as the list describes it.");
    expect(W.leftOutWords(0)).toBe("");
    expect(W.leftOutWords(0, 2)).toBe("");
    expect(W.leftOutWords(2, 2)).toBe("2 more were left out: the list marks them as removed or no longer recommended.");
    expect(W.leftOutWords(1, 5)).toBe("1 more was left out: the list marks it as removed or no longer recommended.");
    expect(W.leftOutWords(3, 1)).toBe(
      "2 more were left out: Iron Jarvis cannot add them safely as the list describes them. " +
        "1 more was left out: the list marks it as removed or no longer recommended.",
    );
    const read = W.readAnswer({ results: [], left_out: 2, left_out_withdrawn: 9 });
    expect([read.left_out, read.left_out_withdrawn]).toEqual([2, 2]);
    expect(W.aboutLeftOutWords("unchecked")).toBe("Its description was left out: Iron Jarvis could not check it.");
    expect(W.aboutLeftOutWords("instructions")).toBe(W.ABOUT_LEFT_OUT);
    // A row the daemon says has its description left out never shows one.
    const row = W.readResult({ ...hosted(), about: "shown?", about_left_out: true });
    expect([row?.about, row?.about_why]).toEqual(["", "instructions"]);
  });
});
