/**
 * v1.805.0 (Native Swarm): Fleet Max parallel streams input in ModelServerAddForm
 * and ModelServerEditForm.
 *
 * Proves the critical compatibility contract:
 *  - Blank / unchanged Max parallel streams OMITS `max_streams` from POST / PATCH payloads.
 *  - Valid integers (1–128, e.g. 32) send `max_streams: 32`.
 *  - Clearing a previously set value in edit mode sends `max_streams: null`.
 *  - Out-of-range values show a plain validation error without sending a request.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";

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
    posts: [] as { path: string; body: Record<string, unknown> }[],
    patches: [] as { path: string; body: Record<string, unknown> }[],
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "http://127.0.0.1:8787",
  ijToken: () => "",
  wsUrl: (p: string) => p,
  sseUrl: (p: string) => p,
  onUnauthorizedChange: () => () => {},
  onRequestErrorChange: () => () => {},
  get: vi.fn(async () => ({})),
  post: vi.fn(async (path: string, body?: Record<string, unknown>) => {
    H.posts.push({ path, body: body ?? {} });
    if (path === "/fleet/nodes") return { node: { id: "studio", label: "Studio" } };
    if (path.endsWith("/verify")) return { tool_use: true, model: "deepseek-v4" };
    return { ok: true };
  }),
  patch: vi.fn(async (path: string, body?: Record<string, unknown>) => {
    H.patches.push({ path, body: body ?? {} });
    return { node: { id: "studio" } };
  }),
  put: vi.fn(async () => ({ ok: true })),
  del: vi.fn(async () => ({ ok: true })),
}));

import { ModelServerAddForm, ModelServerEditForm } from "@/components/fleet/ModelServersPanel";

beforeEach(() => {
  H.posts = [];
  H.patches = [];
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("Fleet Max parallel streams input (v1.805.0)", () => {
  it("ModelServerAddForm omits max_streams when left blank (Auto)", async () => {
    const onSaved = vi.fn();
    render(<ModelServerAddForm onSaved={onSaved} />);
    const form = screen.getByTestId("model-server-add-form");
    const streamsInput = within(form).getByTestId("model-server-add-max-streams") as HTMLInputElement;
    expect(streamsInput.placeholder).toBe("Auto");
    expect(streamsInput.value).toBe("");

    fireEvent.change(within(form).getByLabelText("Server address"), {
      target: { value: "http://192.168.1.50:8080/v1" },
    });
    await act(async () => {
      fireEvent.submit(form);
    });

    const createCall = H.posts.find((p) => p.path === "/fleet/nodes");
    expect(createCall).toBeTruthy();
    expect("max_streams" in (createCall?.body ?? {})).toBe(false);
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it("ModelServerAddForm sends max_streams: 32 when set to 32 and rejects out-of-range values", async () => {
    const onSaved = vi.fn();
    const onFeedback = vi.fn();
    render(<ModelServerAddForm onSaved={onSaved} onFeedback={onFeedback} />);
    const form = screen.getByTestId("model-server-add-form");

    fireEvent.change(within(form).getByLabelText("Server address"), {
      target: { value: "http://192.168.1.50:8080/v1" },
    });

    // Out-of-range / non-integer values are rejected locally without POSTing.
    for (const bad of ["0", "-1", "1.5", "200", "999"]) {
      fireEvent.change(within(form).getByTestId("model-server-add-max-streams"), {
        target: { value: bad },
      });
      await act(async () => {
        fireEvent.submit(form);
      });
      expect(H.posts, `unexpected POST for bad value ${bad}`).toEqual([]);
      expect(onFeedback).toHaveBeenCalledWith(
        expect.objectContaining({ error: expect.stringMatching(/1 to 128/) }),
      );
    }

    // Valid value (32) sends max_streams: 32.
    fireEvent.change(within(form).getByTestId("model-server-add-max-streams"), {
      target: { value: "32" },
    });
    await act(async () => {
      fireEvent.submit(form);
    });

    const createCall = H.posts.find((p) => p.path === "/fleet/nodes");
    expect(createCall?.body).toMatchObject({
      base_url: "http://192.168.1.50:8080/v1",
      max_streams: 32,
    });
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it("ModelServerEditForm omits max_streams when unchanged, sends 32 when set, and sends null when cleared", async () => {
    const onSaved = vi.fn();
    const onCancel = vi.fn();

    // 1. Blank unchanged -> omitted on label edit.
    const { unmount } = render(
      <ModelServerEditForm
        nodeId="studio"
        initialLabel="Studio"
        initialBaseUrl="http://192.168.1.50:8080/v1"
        onSaved={onSaved}
        onCancel={onCancel}
      />,
    );
    fireEvent.change(screen.getByLabelText("Server name"), { target: { value: "Mac Studio" } });
    await act(async () => {
      fireEvent.click(screen.getByTestId("model-server-edit-save-studio"));
    });
    expect(H.patches).toEqual([{ path: "/fleet/nodes/studio", body: { label: "Mac Studio" } }]);
    unmount();

    // 2. Setting from Auto -> 32 sends { max_streams: 32 }.
    H.patches = [];
    const r2 = render(
      <ModelServerEditForm
        nodeId="studio"
        initialLabel="Mac Studio"
        initialBaseUrl="http://192.168.1.50:8080/v1"
        onSaved={onSaved}
        onCancel={onCancel}
      />,
    );
    fireEvent.change(screen.getByTestId("model-server-edit-max-streams-studio"), {
      target: { value: "32" },
    });
    await act(async () => {
      fireEvent.click(screen.getByTestId("model-server-edit-save-studio"));
    });
    expect(H.patches).toEqual([{ path: "/fleet/nodes/studio", body: { max_streams: 32 } }]);
    r2.unmount();

    // 3. Clearing from 32 -> blank sends { max_streams: null }.
    H.patches = [];
    const r3 = render(
      <ModelServerEditForm
        nodeId="studio"
        initialLabel="Mac Studio"
        initialBaseUrl="http://192.168.1.50:8080/v1"
        initialMaxStreams={32}
        onSaved={onSaved}
        onCancel={onCancel}
      />,
    );
    fireEvent.change(screen.getByTestId("model-server-edit-max-streams-studio"), {
      target: { value: "" },
    });
    await act(async () => {
      fireEvent.click(screen.getByTestId("model-server-edit-save-studio"));
    });
    expect(H.patches).toEqual([{ path: "/fleet/nodes/studio", body: { max_streams: null } }]);
    r3.unmount();

    // 4. Out-of-range / non-integer values show validation alert and do NOT PATCH.
    H.patches = [];
    render(
      <ModelServerEditForm
        nodeId="studio"
        initialLabel="Mac Studio"
        initialBaseUrl="http://192.168.1.50:8080/v1"
        onSaved={onSaved}
        onCancel={onCancel}
      />,
    );
    for (const bad of ["0", "-1", "1.5", "129", "999"]) {
      fireEvent.change(screen.getByTestId("model-server-edit-max-streams-studio"), {
        target: { value: bad },
      });
      await act(async () => {
        fireEvent.click(screen.getByTestId("model-server-edit-save-studio"));
      });
      expect(H.patches, `unexpected PATCH for bad value ${bad}`).toEqual([]);
      expect(screen.getByRole("alert").textContent).toMatch(/1 to 128/);
    }
  });
});
