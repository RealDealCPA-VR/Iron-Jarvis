/**
 * 10-c (R4.35): "Send its files to my phone" on a rule (the same box as a
 * schedule's, lib/phoneFiles), against the wire (routes/reflex.py):
 *  - off unless ticked; ticked, the add posts `send_files: true`; untouched,
 *    the body carries no `send_files` at all (today's body);
 *  - Edit reads the row's `send_files`, PATCHes it only when it changed;
 *  - a rule with it on says so on its row.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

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
    posts: [] as { path: string; body: unknown }[],
    patches: [] as { path: string; body: unknown }[],
    responses: {} as Record<string, unknown>,
    FakeApiError,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: api.FakeApiError,
  API_BASE: "http://api.test",
  ijToken: () => "tok",
  get: (path: string) => {
    const r = api.responses[path];
    if (r === undefined) return Promise.reject(new api.FakeApiError(`unmocked GET ${path}`, 0));
    return Promise.resolve(r);
  },
  post: (path: string, body?: unknown) => {
    api.posts.push({ path, body });
    return Promise.resolve({ ok: true });
  },
  patch: (path: string, body?: unknown) => {
    api.patches.push({ path, body });
    return Promise.resolve({});
  },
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
vi.mock("@/components/motion", () => ({
  PageShell: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
  Reveal: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));
vi.mock("@/components/PageHeader", () => ({
  PageHeader: ({ title, actions }: { title: string; actions?: React.ReactNode }) => (
    <div>
      <h1>{title}</h1>
      {actions}
    </div>
  ),
}));

import ReflexPage from "@/app/reflex/page";
import { SEND_FILES_LABEL, SENDS_FILES_WORDS } from "@/lib/phoneFiles";

afterEach(() => {
  cleanup();
  api.posts = [];
  api.patches = [];
  api.responses = {};
});

function ruleRow(over: Record<string, unknown> = {}) {
  return {
    id: "reflex_1",
    name: "new-sheet",
    source: "comm",
    match: "sheet",
    action: "session",
    target: "",
    task_template: "Make the sheet: {text}",
    project_id: null,
    enabled: true,
    created_at: "2026-12-01T10:00:00Z",
    last_fired_at: null,
    fire_count: 0,
    when_words: "When a message from your phone says “sheet”",
    does_words: "An agent does the task.",
    where_words: "",
    limits_words: "",
    send_files: false,
    ...over,
  };
}

function mountRules(rules: unknown[] = []) {
  api.responses["/reflex/rules"] = { rules };
  api.responses["/workflows"] = { workflows: [] };
  api.responses["/agents/remote"] = { agents: [] };
  api.responses["/webhooks"] = { webhooks: [] };
  api.responses["/projects"] = { projects: [] };
  api.responses["/triggers"] = { triggers: {} };
  render(<ReflexPage />);
}

describe("Send its files to my phone on a rule (10-c)", () => {
  it("is off unless ticked; ticked, the add posts send_files; untouched, no send_files at all", async () => {
    mountRules();
    fireEvent.click(await screen.findByText("Add rule"));
    const box = (await screen.findByLabelText(SEND_FILES_LABEL)) as HTMLInputElement;
    expect(box.checked).toBe(false);
    fireEvent.submit(box.closest("form")!);
    await waitFor(() => expect(api.posts).toHaveLength(1));
    expect(JSON.stringify(api.posts[0].body)).not.toMatch(/send_files/);

    // The form stays open after an add, reset: the box is off again.
    await waitFor(() => expect((screen.getByLabelText(SEND_FILES_LABEL) as HTMLInputElement).checked).toBe(false));
    const again = screen.getByLabelText(SEND_FILES_LABEL) as HTMLInputElement;
    fireEvent.click(again);
    fireEvent.submit(again.closest("form")!);
    await waitFor(() => expect(api.posts).toHaveLength(2));
    expect(api.posts[1].body).toMatchObject({ action: "session", send_files: true });
  });

  it("Edit sends it only when it changed, and the row says it is on", async () => {
    mountRules([ruleRow({ send_files: true })]);
    expect(await screen.findByText(new RegExp(SENDS_FILES_WORDS.replace(".", "\\.")))).toBeTruthy();

    fireEvent.click(await screen.findByTestId("reflex-edit-reflex_1"));
    let box = screen.getByLabelText(SEND_FILES_LABEL) as HTMLInputElement;
    expect(box.checked).toBe(true);
    fireEvent.submit(box.closest("form")!);
    await waitFor(() => expect(api.patches).toHaveLength(1));
    expect(JSON.stringify(api.patches[0].body)).not.toMatch(/send_files/);

    fireEvent.click(await screen.findByTestId("reflex-edit-reflex_1"));
    box = screen.getByLabelText(SEND_FILES_LABEL) as HTMLInputElement;
    fireEvent.click(box);
    fireEvent.submit(box.closest("form")!);
    await waitFor(() => expect(api.patches).toHaveLength(2));
    expect(api.patches[1]).toMatchObject({ path: "/reflex/rules/reflex_1", body: { send_files: false } });
  });

  it("a rule that runs a workflow never says its files go to the phone (review 2)", async () => {
    mountRules([
      ruleRow({ id: "reflex_wf", name: "wf-rule", action: "workflow", target: "monthly", send_files: true }),
      ruleRow({ id: "reflex_ag", name: "agent-rule", send_files: true }),
    ]);
    // Wait for the workflow rule's own row: that row is what is asserted on.
    const wfRow = (await screen.findByTestId("reflex-edit-reflex_wf")).closest("[id^='rule-']") as HTMLElement;
    expect(wfRow?.id).toBe("rule-reflex_wf");
    expect(wfRow.textContent).not.toContain(SENDS_FILES_WORDS);
    const agentRow = screen.getByTestId("reflex-edit-reflex_ag").closest("[id^='rule-']") as HTMLElement;
    expect(agentRow.textContent).toContain(SENDS_FILES_WORDS);
  });
});
