/**
 * How hard the model thinks, from the composer bar, for a model server that
 * runs each effort as its own model (lib/effortVariants).
 *
 * The owner's server lists `glm-5.3-flash`, `glm-5.3-flash-think` and
 * `glm-5.3-flash-fast`. The model menu listed all three, and changing how
 * hard the model thinks meant reopening the menu. Now the menu lists the
 * model once and an effort chip beside the model chip switches between them;
 * each turn still names the server's own model, on the same provider.
 * Mocks and helpers: the reasoning-chip harness (reasoning-default-chip-v1330).
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  class FakeStreamError extends FakeApiError {
    committed = false;
    offline = false;
    partial = "";
  }
  return {
    FakeApiError,
    FakeStreamError,
    api: {
      posts: [] as { path: string; body: Record<string, unknown> }[],
      getResponses: {} as Record<string, unknown>,
      postResponses: {} as Record<string, unknown>,
    },
    stream: { bodies: [] as Record<string, unknown>[] },
    sent: 0,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "",
  ijToken: () => "",
  get: async (path: string) => {
    const r = H.api.getResponses[path];
    if (r === undefined) throw new H.FakeApiError(`unmocked GET ${path}`, 404);
    return r;
  },
  post: async (path: string, body: Record<string, unknown>) => {
    H.api.posts.push({ path, body });
    const r = H.api.postResponses[path];
    if (r instanceof Error) throw r;
    if (typeof r === "function") return (r as (b: Record<string, unknown>) => unknown)(body);
    return r ?? {};
  },
  put: async (path: string) => {
    const m = /^\/chat\/threads\/(.+)$/.exec(path);
    return { id: m && m[1] !== "new" ? m[1] : "t1", title: "t" };
  },
  del: async () => ({}),
}));

vi.mock("@/lib/useChatStream", () => ({
  StreamError: H.FakeStreamError,
  useLiveText: (s: { text?: string }) => s?.text ?? "",
  useChatStream: () => ({
    streaming: false,
    text: "",
    tools: [],
    approval: null,
    run: async (body: Record<string, unknown>, onDelta: (d: string, f: string) => void) => {
      H.stream.bodies.push(body);
      await new Promise<void>((r) => setTimeout(r, 0));
      onDelta("done", "done");
      return { reply: "done" };
    },
    abort: () => {},
  }),
}));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: false }) }));
vi.mock("@/lib/useRunStream", () => ({
  useRunStream: () => ({ text: "", tools: [], phase: null, active: false, start: () => {}, stop: () => {} }),
}));
vi.mock("@/lib/useDictation", () => ({
  useDictation: () => ({
    supported: false, reason: null, engine: null, listening: false, processing: false,
    transcript: "", interim: "", error: null, start: () => {}, stop: () => {}, reset: () => {},
  }),
}));
vi.mock("@/lib/useTTS", () => ({
  useTTS: () => ({
    supported: false, enabled: false, speaking: false, enable: () => {}, disable: () => {},
    toggle: () => {}, speak: () => {}, resetStream: () => {}, speakMore: () => {}, cancel: () => {},
  }),
}));
vi.mock("@/lib/useProviderHealth", () => ({
  useProviderHealth: () => ({ byProvider: {}, defaultProvider: "", loading: false, stale: false, refresh: () => {} }),
}));
vi.mock("react-markdown", () => ({ default: ({ children }: { children?: string }) => <div>{children}</div> }));
vi.mock("remark-gfm", () => ({ default: () => {} }));

import ChatPage from "@/app/chat/page";
import {
  effortBase,
  effortOf,
  foldEffortVariants,
  splitEffort,
  withEffort,
} from "@/lib/effortVariants";

const row = (provider: string, model: string) => ({ provider, model, available: true, kind: "local", reasoning: [] });
const CATALOG = {
  models: [
    row("custom", "glm-5.3-flash"),
    row("custom", "glm-5.3-flash-think"),
    row("custom", "glm-5.3-flash-fast"),
    row("custom", "vision"),
    row("custom", "frontier"),
  ],
};

beforeEach(() => {
  H.api.posts.length = 0;
  H.stream.bodies.length = 0;
  H.sent = 0;
  for (const k of Object.keys(H.api.postResponses)) delete H.api.postResponses[k];
  H.api.getResponses = {
    "/models": CATALOG,
    "/chat/personas": { personas: [] },
    "/chat/threads": { threads: [] },
    "/settings": { settings: {} },
    "/projects": { projects: [] },
    "/agents/mentionable": { agents: [] },
    "/skills": { skills: [] },
    "/workflows": { workflows: [] },
    "/tools": { tools: [] },
    "/undo?session_id=chat": { actions: [] },
    "/chat/approvals/pending": { approvals: [] },
  };
  window.history.replaceState({}, "", "/chat");
  window.localStorage.clear();
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

/** Open the menu and the model server's panel; the panel's row names. */
async function openServerPanel() {
  await screen.findByPlaceholderText(/Message Iron Jarvis/);
  fireEvent.click(await screen.findByTitle("Switch model"));
  const providerRow = (await screen.findAllByRole("button"))
    .filter((b) => b.hasAttribute("aria-expanded"))
    // 2026-12-15: the server's models are under the chat's one "Local models" row.
    .find((b) => /local models|model server|custom/i.test(b.textContent ?? "")) as HTMLButtonElement;
  fireEvent.click(providerRow);
  const panel = await screen.findByTestId("model-sub");
  return Array.from(panel.querySelectorAll("button")).map((b) => (b.textContent ?? "").trim());
}

async function pickServerModel(name: RegExp) {
  const rows = await openServerPanel();
  const panel = screen.getByTestId("model-sub");
  const btn = Array.from(panel.querySelectorAll("button")).find((b) => name.test(b.textContent ?? ""));
  if (!btn) throw new Error(`no row ${name} in ${JSON.stringify(rows)}`);
  fireEvent.click(btn);
}

async function send(text: string) {
  const box = await screen.findByPlaceholderText(/Message Iron Jarvis/);
  fireEvent.change(box, { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() => expect(H.stream.bodies.length).toBeGreaterThan(H.sent));
  H.sent = H.stream.bodies.length;
  return H.stream.bodies[H.stream.bodies.length - 1];
}

describe("the variants, grouped (lib/effortVariants)", () => {
  const models = CATALOG.models;
  it("names the effort a suffix spells, and nothing else", () => {
    expect(splitEffort("glm-5.3-flash-think")).toEqual({ base: "glm-5.3-flash", effort: "think" });
    expect(splitEffort("qwen-thinking")).toEqual({ base: "qwen", effort: "think" });
    expect(splitEffort("glm-5.3-flash-fast")).toEqual({ base: "glm-5.3-flash", effort: "fast" });
    expect(splitEffort("glm-5.3-flash")).toBeNull();
    expect(splitEffort("-fast")).toBeNull();
  });

  it("lists the model once; a lone variant and other providers stay as they are", () => {
    const rows = [...models, row("custom", "solo-think"), row("other", "glm-5.3-flash-think")];
    const fold = foldEffortVariants(rows);
    expect(fold.models.map((m) => `${m.provider}::${m.model}`)).toEqual([
      "custom::glm-5.3-flash",
      "custom::vision",
      "custom::frontier",
      "custom::solo-think",
      "other::glm-5.3-flash-think",
    ]);
    expect(fold.alias).toEqual({
      "custom::glm-5.3-flash-think": "custom::glm-5.3-flash",
      "custom::glm-5.3-flash-fast": "custom::glm-5.3-flash",
    });
  });

  it("an effort resolves to the server's own model, never another model", () => {
    expect(withEffort("custom::glm-5.3-flash", "think", models)).toBe("custom::glm-5.3-flash-think");
    expect(withEffort("custom::glm-5.3-flash-think", "fast", models)).toBe("custom::glm-5.3-flash-fast");
    expect(withEffort("custom::glm-5.3-flash-fast", "", models)).toBe("custom::glm-5.3-flash");
    expect(withEffort("custom::vision", "think", models)).toBe("custom::vision");
    expect(effortOf("custom::glm-5.3-flash-think", models)).toBe("think");
    expect(effortBase("custom::glm-5.3-flash-fast", models)).toBe("custom::glm-5.3-flash");
  });
});

describe("the composer bar switches how hard the model thinks", () => {
  it("the menu lists glm-5.3-flash once; the bar switches its efforts without reopening the menu", async () => {
    render(<ChatPage />);
    const names = await openServerPanel();
    expect(names.filter((n) => /think|fast/i.test(n))).toEqual([]);
    expect(names.some((n) => /glm[- ]5\.3[- ]flash/i.test(n))).toBe(true);
    fireEvent.click(screen.getByTitle("Switch model"));

    await pickServerModel(/glm[- ]5\.3[- ]flash/i);
    const select = (await screen.findByTestId("effort-level")) as HTMLSelectElement;
    expect(Array.from(select.options).map((o) => o.textContent)).toEqual(["Fast", "Normal", "Think"]);
    expect(screen.getByTestId("effort-chip-words").textContent).toBe("Normal");
    let body = await send("one");
    expect([body.provider, body.model]).toEqual(["custom", "glm-5.3-flash"]);

    fireEvent.change(select, { target: { value: "think" } });
    await waitFor(() => expect(screen.getByTestId("effort-chip-words").textContent).toBe("Think"));
    // The model chip still names the model once.
    expect(screen.getByTitle("Switch model").textContent ?? "").not.toMatch(/think/i);
    body = await send("two");
    expect([body.provider, body.model]).toEqual(["custom", "glm-5.3-flash-think"]);

    fireEvent.change(screen.getByTestId("effort-level"), { target: { value: "fast" } });
    await waitFor(() => expect(screen.getByTestId("effort-chip-words").textContent).toBe("Fast"));
    body = await send("three");
    expect([body.provider, body.model]).toEqual(["custom", "glm-5.3-flash-fast"]);
  });

  it("a model with one effort draws no effort chip", async () => {
    render(<ChatPage />);
    await pickServerModel(/vision/i);
    await waitFor(() => expect(screen.getByTitle("Switch model").textContent ?? "").toMatch(/vision/i));
    expect(screen.queryByTestId("effort-level")).toBeNull();
  });
});
