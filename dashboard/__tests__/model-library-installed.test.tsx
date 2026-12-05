/**
 * Next leaps 43-b (R3.29): Model servers › Models › Installed — Load,
 * Unload and Remove.
 *
 *  - Each installed model says whether it is loaded, with the room the
 *    server gave it, and offers Load or Unload, and Remove.
 *  - Load says what happened in the daemon's words (the room chat now plans
 *    for, and when memory was short, what would fit).
 *  - Remove first shows its card ("This cannot be undone. You can download it
 *    again (5.2 GB)."); ONLY that card's Remove sends the removal, with
 *    `confirm: true`. Not now sends nothing.
 *  - A server whose kind cannot (vLLM) shows no press and says why.
 *  - A model loaded, unloaded or removed elsewhere (chat) reads the list again.
 *
 * The REAL ModelLibrary; only the transport is mocked.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const hooks = vi.hoisted(() => ({
  gets: [] as string[],
  posts: [] as { path: string; body: unknown }[],
  library: {} as Record<string, unknown>,
  events: [] as { id: string; type: string; payload: Record<string, unknown>; session_id: null; ts: string }[],
}));

vi.mock("@/lib/api", () => ({
  ApiError: class extends Error {},
  API_BASE: "http://127.0.0.1:8787",
  ijToken: () => null,
  sseUrl: (p: string) => p,
  wsUrl: (p: string) => p,
  onUnauthorizedChange: () => () => {},
  onRequestErrorChange: () => () => {},
  get: vi.fn((path: string) => {
    hooks.gets.push(path);
    if (path.startsWith("/fleet/library")) return Promise.resolve(hooks.library);
    if (path === "/fleet/downloads") return Promise.resolve({ downloads: [] });
    return Promise.resolve({});
  }),
  post: vi.fn((path: string, body?: unknown) => {
    hooks.posts.push({ path, body });
    if (path.endsWith("/models/load")) {
      return Promise.resolve({
        words: "Loaded Qwen3 8B on Ollama on this PC. Holds about 39 pages at once (32k), the room Ollama on this PC gave it; chat now plans for that.",
        advice: "",
      });
    }
    if (path.endsWith("/models/unload")) {
      return Promise.resolve({ words: "Unloaded Llama 3.2 3B from Ollama on this PC; 6.5 GB of memory is free again." });
    }
    if (path.endsWith("/models/remove/card")) {
      return Promise.resolve({
        model: "qwen3:8b",
        name: "Qwen3 8B",
        words: "Removes Qwen3 8B (qwen3:8b) from Ollama on this PC. This cannot be undone. You can download it again (5.2 GB).",
      });
    }
    if (path.endsWith("/models/remove")) {
      return Promise.resolve({ words: "Removed Qwen3 8B from Ollama on this PC; 5.2 GB of the drive is free again." });
    }
    return Promise.resolve({ ok: true });
  }),
  put: vi.fn(() => Promise.resolve({})),
  patch: vi.fn(() => Promise.resolve({})),
  del: vi.fn(() => Promise.resolve({})),
}));
// Filters by `types` as the real hook does (it subscribes to those types
// only), so a tab that stops listening for model.loaded misses it here too.
vi.mock("@/lib/useEvents", () => ({
  useEvents: (_limit?: number, opts?: { types?: readonly string[] }) => ({
    events: opts?.types ? hooks.events.filter((e) => opts.types!.includes(e.type)) : hooks.events,
    connected: true,
  }),
}));

import { ModelLibrary } from "@/components/fleet/ModelLibrary";

const ACTS = { load: true, unload: true, remove: true, why: "" };
const SERVER = { id: "box", label: "Ollama on this PC", kind: "ollama", this_pc: true, downloads: true, download_why: "", actions: ACTS };

function installed(id: string, over: Record<string, unknown> = {}) {
  return {
    id,
    name: id,
    size_bytes: 5_200_000_000,
    size_words: "5.2 GB",
    loaded: false,
    context: null,
    room_words: "",
    memory_words: "",
    can_load: true,
    can_unload: false,
    can_remove: true,
    ...over,
  };
}

beforeEach(() => {
  hooks.gets.length = 0;
  hooks.posts.length = 0;
  hooks.events = [];
  hooks.library = {
    servers: [SERVER],
    server: SERVER,
    summary: "This PC has 64 GB of memory.",
    models: [],
    search: { words: "", models: [], why: "" },
    checked: "2026-11-22",
    installed_why: "",
    installed_models: [
      installed("qwen3:8b", { name: "Qwen3 8B" }),
      installed("llama3.2:latest", {
        name: "Llama 3.2 3B",
        loaded: true,
        context: 32768,
        room_words: "Holds about 39 pages at once",
        memory_words: "6.5 GB",
        can_load: false,
        can_unload: true,
      }),
    ],
  };
});
afterEach(() => cleanup());

const libraryReads = () => hooks.gets.filter((g) => g.startsWith("/fleet/library")).length;

describe("Model servers › Models › Installed", () => {
  it("each installed model says whether it is loaded, with its room, and offers Load or Unload, and Remove", async () => {
    render(<ModelLibrary />);
    await screen.findByTestId("installed-list");
    expect(screen.getByTestId("installed-state-qwen3:8b").textContent).toBe("Not loaded");
    expect(screen.getByTestId("installed-state-llama3.2:latest").textContent).toBe(
      "Loaded · Holds about 39 pages at once · uses 6.5 GB",
    );
    expect(screen.getByTestId("installed-load-qwen3:8b")).toBeTruthy();
    expect(screen.queryByTestId("installed-unload-qwen3:8b")).toBeNull();
    expect(screen.getByTestId("installed-unload-llama3.2:latest")).toBeTruthy();
    expect(screen.queryByTestId("installed-load-llama3.2:latest")).toBeNull();
    expect(screen.getByTestId("installed-remove-qwen3:8b")).toBeTruthy();
    expect(screen.queryByTestId("installed-why")).toBeNull();
  });

  it("Load says the room chat now plans for, and the list is read again", async () => {
    render(<ModelLibrary />);
    fireEvent.click(await screen.findByTestId("installed-load-qwen3:8b"));
    const said = await screen.findByTestId("installed-said-qwen3:8b");
    expect(said.textContent).toMatch(/Holds about 39 pages at once \(32k\).*chat now plans for that\./);
    expect(hooks.posts).toEqual([{ path: "/fleet/nodes/box/models/load", body: { model: "qwen3:8b" } }]);
    await waitFor(() => expect(libraryReads()).toBe(2));
  });

  it("Unload sends the unload for that model", async () => {
    render(<ModelLibrary />);
    fireEvent.click(await screen.findByTestId("installed-unload-llama3.2:latest"));
    expect((await screen.findByTestId("installed-said-llama3.2:latest")).textContent).toMatch(/^Unloaded Llama 3\.2 3B/);
    expect(hooks.posts).toEqual([{ path: "/fleet/nodes/box/models/unload", body: { model: "llama3.2:latest" } }]);
  });

  it("Remove shows its card first; only the card's Remove removes, with confirm", async () => {
    render(<ModelLibrary />);
    fireEvent.click(await screen.findByTestId("installed-remove-qwen3:8b"));
    const card = await screen.findByTestId("installed-remove-card-qwen3:8b");
    expect(card.textContent).toMatch(/This cannot be undone\. You can download it again \(5\.2 GB\)\./);
    expect(hooks.posts).toEqual([{ path: "/fleet/nodes/box/models/remove/card", body: { model: "qwen3:8b" } }]);
    // The row's own Remove is gone while the card is open: one way to remove.
    expect(screen.queryByTestId("installed-remove-qwen3:8b")).toBeNull();
    fireEvent.click(within(card).getByTestId("installed-remove-confirm-qwen3:8b"));
    await waitFor(() =>
      expect(hooks.posts).toContainEqual({
        path: "/fleet/nodes/box/models/remove",
        body: { model: "qwen3:8b", confirm: true },
      }),
    );
    expect((await screen.findByTestId("installed-removed")).textContent).toMatch(/^Removed Qwen3 8B/);
  });

  it("what Remove said stays once the list read again no longer has the model", async () => {
    render(<ModelLibrary />);
    fireEvent.click(await screen.findByTestId("installed-remove-qwen3:8b"));
    const card = await screen.findByTestId("installed-remove-card-qwen3:8b");
    // The server no longer lists it: the next read of the library drops it.
    hooks.library = {
      ...hooks.library,
      installed_models: (hooks.library.installed_models as { id: string }[]).filter((m) => m.id !== "qwen3:8b"),
    };
    fireEvent.click(within(card).getByTestId("installed-remove-confirm-qwen3:8b"));
    await waitFor(() => expect(screen.queryByTestId("installed-row-qwen3:8b")).toBeNull());
    expect(libraryReads()).toBe(2);
    expect(screen.getByTestId("installed-removed").textContent).toBe(
      "Removed Qwen3 8B from Ollama on this PC; 5.2 GB of the drive is free again.",
    );
  });

  it("Not now on Remove's card sends nothing", async () => {
    render(<ModelLibrary />);
    fireEvent.click(await screen.findByTestId("installed-remove-qwen3:8b"));
    const card = await screen.findByTestId("installed-remove-card-qwen3:8b");
    fireEvent.click(within(card).getByTestId("installed-remove-not-now-qwen3:8b"));
    await waitFor(() => expect(screen.queryByTestId("installed-remove-card-qwen3:8b")).toBeNull());
    expect(hooks.posts.filter((p) => p.path.endsWith("/models/remove"))).toEqual([]);
    expect(screen.getByTestId("installed-remove-qwen3:8b")).toBeTruthy();
  });

  it("a server whose kind cannot shows no press and says why", async () => {
    const why =
      "vLLM serves the one model it was started with: which model, and how much it holds, are set when vLLM starts, so Iron Jarvis cannot load, unload or remove its models.";
    const vllm = { ...SERVER, kind: "vllm", downloads: false, actions: { load: false, unload: false, remove: false, why } };
    hooks.library = {
      ...hooks.library,
      servers: [vllm],
      server: vllm,
      installed_models: [installed("served", { loaded: null, can_load: false, can_remove: false })],
    };
    render(<ModelLibrary />);
    expect((await screen.findByTestId("installed-why")).textContent).toBe(why);
    expect(screen.queryByTestId("installed-load-served")).toBeNull();
    expect(screen.queryByTestId("installed-unload-served")).toBeNull();
    expect(screen.queryByTestId("installed-remove-served")).toBeNull();
    expect(screen.queryByTestId("installed-state-served")).toBeNull();
  });

  it("a press the daemon says is not allowed is not drawn, whatever can_* says", async () => {
    hooks.library = {
      ...hooks.library,
      installed_models: [installed("qwen3:8b", { loaded: true, can_load: true, can_unload: true })],
    };
    render(<ModelLibrary />);
    await screen.findByTestId("installed-list");
    // Loaded: Load is not offered even if the row says it may be.
    expect(screen.queryByTestId("installed-load-qwen3:8b")).toBeNull();
    expect(screen.getByTestId("installed-unload-qwen3:8b")).toBeTruthy();
  });

  it.each(["model.loaded", "model.unloaded", "model.removed"])(
    "a %s event from elsewhere (chat) reads the list again",
    async (type) => {
      const { rerender } = render(<ModelLibrary />);
      await screen.findByTestId("installed-list");
      expect(libraryReads()).toBe(1);
      hooks.events = [
        { id: "e1", type, payload: { node_id: "box", model: "qwen3:8b", by: "chat" }, session_id: null, ts: "" },
      ];
      rerender(<ModelLibrary />);
      await waitFor(() => expect(libraryReads()).toBe(2));
    },
  );
});
