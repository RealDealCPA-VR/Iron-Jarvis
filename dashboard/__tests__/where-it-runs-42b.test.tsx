// @vitest-environment jsdom
/**
 * Next leaps 42-b (build-out plan R4.17): queued work goes to whichever
 * computer is free.
 *
 * Pinned:
 *  - the composer offers "Where it may run" only once a computer is paired
 *    (This PC, This PC or <name>, Any of my computers); This PC sends no
 *    `where`; a pick sends the name or "any";
 *  - a queued row that may run elsewhere says so, and its hold reads
 *    "waiting: this PC is busy, desk is busy too";
 *  - a row that ran on another computer says where, with its answer and files;
 *  - the card's own switch "Send it my queued tasks when it is free" is shown
 *    once the computer takes this PC's tasks (or while on), drawn from
 *    `send_queued`, and a press sends PATCH /peers/{name}/send-queued {on}.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => ({
  api: {} as Record<string, unknown>,
  view: {} as unknown,
  posts: [] as Array<{ path: string; body: unknown }>,
  calls: [] as Array<{ method: string; path: string; body: unknown }>,
}));

vi.mock("@/lib/useApi", () => ({
  useApi: (path: string | null) => ({
    data: path ? (H.api[path] ?? null) : null,
    error: null,
    loading: false,
    reload: () => undefined,
  }),
  usePolledApi: (path: string | null) => ({
    data: path ? (H.api[path] ?? null) : null,
    error: null,
    loading: false,
    reload: () => undefined,
  }),
}));

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

vi.mock("@/lib/desktopShell", () => ({ requestTidyRestart: vi.fn(async () => "restarting") }));

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  const call = (method: string) => async (path: string, body?: unknown) => {
    H.calls.push({ method, path, body });
    if (method === "POST") H.posts.push({ path, body });
    return JSON.parse(JSON.stringify(H.view));
  };
  return {
    ApiError,
    API_BASE: "",
    ijToken: () => "",
    get: vi.fn(async () => JSON.parse(JSON.stringify(H.view))),
    post: vi.fn(call("POST")),
    put: vi.fn(call("PUT")),
    patch: vi.fn(call("PATCH")),
    del: vi.fn(call("DELETE")),
  };
});

vi.mock("@/components/VoiceInput", () => ({
  VoiceInput: () => null,
  appendDictation: (prev: string, chunk: string) => prev + chunk,
}));

vi.mock("next/link", () => ({
  default: ({ children, href, ...rest }: React.ComponentProps<"a">) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

import { AgentInbox, AssignmentRow } from "@/components/agents/AgentInbox";
import { OtherComputers } from "@/components/settings/OtherComputers";
import { switchLabel } from "@/lib/otherComputers";
import { SEND_QUEUED_LABEL, WHERE_LABEL, cancelledHereWords, whereOptions } from "@/lib/whereItRuns";
import type { Assignment } from "@/lib/types";

function row(over: Partial<Assignment>): Assignment {
  return {
    id: "a0",
    project_id: null,
    assignee: "builder",
    task: "Sort the March photos into folders by place",
    title: "Sort the March photos",
    priority: 0,
    status: "queued",
    source: "user",
    reason: "",
    payload: {},
    idempotency_key: null,
    coalesced_count: 0,
    attempts: 0,
    failure_count: 0,
    blocked_reason: null,
    held_reason: null,
    depth: 0,
    session_id: null,
    last_error: null,
    created_at: null,
    claimed_at: null,
    started_at: null,
    finished_at: null,
    updated_at: null,
    ...over,
  };
}

const INBOX = "/agents/builder/inbox";
const EMPTY_INBOX = {
  assignee: "builder",
  inbox: { queued: [], claimed: [], running: [], blocked: [], recent: [] },
  health: null,
};

beforeEach(() => {
  for (const k of Object.keys(H.api)) delete H.api[k];
  H.posts.length = 0;
  H.calls.length = 0;
  H.view = {};
});
afterEach(() => cleanup());

describe("Where it may run, on the composer", () => {
  it("is not offered while no computer is paired", () => {
    H.api[INBOX] = EMPTY_INBOX;
    H.api["/peers"] = { peers: [] };
    render(<AgentInbox name="builder" />);
    const form = screen.getByTestId("inbox-assign-builder");
    expect(within(form).queryByLabelText(WHERE_LABEL)).toBeNull();
  });

  it("offers this PC, this PC or each computer, and any; this PC sends no where", async () => {
    H.api[INBOX] = EMPTY_INBOX;
    H.api["/peers"] = { peers: [{ name: "desk" }] };
    render(<AgentInbox name="builder" />);
    const form = screen.getByTestId("inbox-assign-builder");
    const pick = within(form).getByLabelText(WHERE_LABEL) as HTMLSelectElement;
    expect(Array.from(pick.options).map((o) => o.textContent)).toEqual([
      "This PC",
      "This PC or desk",
      "Any of my computers",
    ]);
    fireEvent.change(within(form).getByLabelText("Assign work"), { target: { value: "First task" } });
    fireEvent.click(within(form).getByRole("button", { name: /Queue for builder/ }));
    await waitFor(() => expect(H.posts.filter((p) => p.path === "/assignments")).toHaveLength(1));
    expect(H.posts[0].body).not.toHaveProperty("where");

    fireEvent.change(pick, { target: { value: "any" } });
    fireEvent.change(within(form).getByLabelText("Assign work"), { target: { value: "Second task" } });
    fireEvent.click(within(form).getByRole("button", { name: /Queue for builder/ }));
    await waitFor(() => expect(H.posts.filter((p) => p.path === "/assignments")).toHaveLength(2));
    expect(H.posts[1].body).toMatchObject({ task: "Second task", where: "any" });

    fireEvent.change(pick, { target: { value: "desk" } });
    fireEvent.change(within(form).getByLabelText("Assign work"), { target: { value: "Third task" } });
    fireEvent.click(within(form).getByRole("button", { name: /Queue for builder/ }));
    await waitFor(() => expect(H.posts.filter((p) => p.path === "/assignments")).toHaveLength(3));
    expect(H.posts[2].body).toMatchObject({ task: "Third task", where: "desk" });
  });

  it("whereOptions offers nothing without a name", () => {
    expect(whereOptions([])).toEqual([]);
    expect(whereOptions(["", " "])).toEqual([]);
  });
});

describe("the row says where it may run and where it ran", () => {
  it("a held task that may run elsewhere is waiting, in the daemon's words", () => {
    render(
      <ul>
        <AssignmentRow
          assignment={row({ id: "q1", where: "any", held_reason: "this PC is busy, desk is busy too" })}
          onChanged={() => undefined}
        />
      </ul>,
    );
    expect(screen.getByTestId("inbox-held-q1")).toHaveTextContent("waiting: this PC is busy, desk is busy too");
    expect(screen.getByTestId("inbox-where-q1")).toHaveTextContent("May run on any of your computers.");
  });

  it("a task that may run elsewhere but is held for a reason that never travels reads held", () => {
    render(
      <ul>
        <AssignmentRow
          assignment={row({ id: "q3", where: "any", held_reason: "Emergency stop is on. Turn it off to run tasks." })}
          onChanged={() => undefined}
        />
      </ul>,
    );
    expect(screen.getByTestId("inbox-held-q3")).toHaveTextContent("held: Emergency stop is on.");
    expect(screen.getByTestId("inbox-held-q3")).not.toHaveTextContent("waiting");
  });

  it("a task for this PC only keeps its held line and says nothing about where", () => {
    render(
      <ul>
        <AssignmentRow assignment={row({ id: "q2", held_reason: "builder is busy" })} onChanged={() => undefined} />
      </ul>,
    );
    expect(screen.getByTestId("inbox-held-q2")).toHaveTextContent("held: builder is busy");
    expect(screen.queryByTestId("inbox-where-q2")).toBeNull();
    expect(screen.queryByTestId("inbox-ran-on-q2")).toBeNull();
  });

  it("a task that ran on the desk says so, with its answer and files", () => {
    render(
      <ul>
        <AssignmentRow
          assignment={row({
            id: "d1",
            status: "done",
            where: "any",
            ran_on: "desk",
            result: "Done on the desk: the list has five points.",
            files: ["D:\\work\\notes.txt"],
          })}
          onChanged={() => undefined}
        />
        <AssignmentRow
          assignment={row({ id: "r1", status: "running", where: "peer:p1", where_name: "desk", ran_on: "desk" })}
          onChanged={() => undefined}
        />
      </ul>,
    );
    expect(screen.getByTestId("inbox-ran-on-d1")).toHaveTextContent("Ran on desk, as a task from this PC.");
    expect(screen.getByTestId("inbox-result-d1")).toHaveTextContent("Done on the desk: the list has five points.");
    expect(screen.getByTestId("inbox-files-d1")).toHaveTextContent("D:\\work\\notes.txt");
    expect(screen.getByTestId("inbox-ran-on-r1")).toHaveTextContent("Running on desk, as a task from this PC.");
  });

  it("a task cancelled here while it ran on the desk says the desk may still finish it", () => {
    const said = "Cancelled here. desk may still finish it; its answer will not change this row.";
    expect(cancelledHereWords("desk")).toBe(said);
    render(
      <ul>
        <AssignmentRow
          assignment={row({ id: "c1", status: "cancelled", where: "any", ran_on: "desk", last_error: said })}
          onChanged={() => undefined}
        />
        <AssignmentRow
          assignment={row({ id: "c2", status: "cancelled", where: "any", ran_on: "desk", last_error: "Stopped on desk." })}
          onChanged={() => undefined}
        />
      </ul>,
    );
    // Never "Ran on desk" over a task the desk may still be working on.
    expect(screen.getByTestId("inbox-ran-on-c1")).toHaveTextContent(said);
    expect(screen.getByTestId("inbox-ran-on-c1")).not.toHaveTextContent("Ran on desk");
    // Stopped THERE (its answer said so): it ran there and ended.
    expect(screen.getByTestId("inbox-ran-on-c2")).toHaveTextContent("Ran on desk, as a task from this PC.");
  });
});

const SWITCHES = [{ key: "may_send_tasks", label: "Send me tasks", short: "send tasks", ready: true, folders: "" }];

function peer(over: Record<string, unknown> = {}) {
  return {
    name: "desk",
    their_name: "desk",
    address: "http://192.168.1.22:8787",
    paired_at: "2026-11-14T10:00:00+00:00",
    last_ok_at: "2026-11-14T10:00:00+00:00",
    last_heard_at: null,
    last_error: "",
    last_error_at: null,
    heard_from: "",
    allows: { may_send_tasks: false, record_folders: [], code_folders: [] },
    may_line: "desk may do nothing here yet.",
    they_allow: { known: true, allows: ["may_send_tasks"], older: false, at: "2026-11-14T10:00:00+00:00" },
    they_line: "desk lets this computer: send tasks.",
    kept_note: "",
    send_queued: false,
    ...over,
  };
}

function view(peers: unknown[]) {
  return {
    this_name: "laptop",
    peers,
    code: null,
    network: { saved: true, applied: true, addresses: ["192.168.1.21:8787"] },
    switches: SWITCHES,
  };
}

describe("the card's own switch", () => {
  it("is drawn off at first, and a press sends only {on} to its own door", async () => {
    H.view = view([peer()]);
    render(<OtherComputers />);
    fireEvent.click(await screen.findByTestId("peer-may-desk"));
    const box = await screen.findByTestId("peer-send-queued-desk");
    const sw = within(box).getByRole("switch", { name: switchLabel("desk", SEND_QUEUED_LABEL) });
    expect(sw).toHaveAttribute("aria-checked", "false");
    expect(box).toHaveTextContent("at most every few minutes");
    fireEvent.click(sw);
    await waitFor(() => expect(H.calls.filter((c) => c.method === "PATCH")).toHaveLength(1));
    expect(H.calls.find((c) => c.method === "PATCH")).toEqual({
      method: "PATCH",
      path: "/peers/desk/send-queued",
      body: { on: true },
    });
  });

  it("reads on from send_queued", async () => {
    H.view = view([peer({ send_queued: true })]);
    render(<OtherComputers />);
    fireEvent.click(await screen.findByTestId("peer-may-desk"));
    const box = await screen.findByTestId("peer-send-queued-desk");
    expect(within(box).getByRole("switch")).toHaveAttribute("aria-checked", "true");
  });

  it("is not drawn for a computer that does not take this PC's tasks while it is off", async () => {
    H.view = view([peer({ they_allow: { known: true, allows: [], older: false, at: null } })]);
    render(<OtherComputers />);
    fireEvent.click(await screen.findByTestId("peer-may-desk"));
    await screen.findByTestId("peer-switches-desk");
    expect(screen.queryByTestId("peer-send-queued-desk")).toBeNull();
  });
});
