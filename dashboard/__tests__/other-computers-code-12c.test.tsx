// @vitest-environment jsdom
/**
 * Next leaps 12-c (build-out plan R5.7): "Start coding work here" is a switch
 * now, and under it the folders that computer may start coding work in.
 *
 * Pinned: the switch is drawn (no longer "Coming in later versions"); while
 * it is on, its folder list shows each folder with its own Remove and a box
 * to add one by its full path; Add and Remove each send the WHOLE list
 * (PATCH /peers/{name}/allows {code_folders}); an empty box cannot be added;
 * the list is not drawn while the switch is off and no folder is kept. The
 * Tonight row of a task a paired computer started says "From laptop".
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => ({
  view: {} as unknown,
  gets: [] as string[],
  calls: [] as { method: string; path: string; body: unknown }[],
  answers: {} as Record<string, unknown>,
  events: [] as { id: string; type: string }[],
  eventTypes: null as string[] | null,
}));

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
    return JSON.parse(JSON.stringify(H.answers[`${method} ${path}`] ?? H.view));
  };
  return {
    ApiError,
    API_BASE: "http://test",
    ijToken: () => "tok-1",
    get: vi.fn(async (path: string) => {
      H.gets.push(path);
      return JSON.parse(JSON.stringify(H.view));
    }),
    post: vi.fn(call("POST")),
    put: vi.fn(call("PUT")),
    patch: vi.fn(call("PATCH")),
    del: vi.fn(call("DELETE")),
  };
});

vi.mock("@/lib/useEvents", () => ({
  useEvents: (_max: number, opts?: { types?: string[] }) => {
    H.eventTypes = opts?.types ?? null;
    return { events: H.events, connected: true };
  },
}));

vi.mock("@/lib/desktopShell", () => ({ requestTidyRestart: vi.fn(async () => "restarting") }));

import { OtherComputers } from "@/components/settings/OtherComputers";
import {
  CODE_FOLDERS_LABEL,
  CODE_HINT,
  NO_CODE_FOLDERS,
  decodePeers,
  removeFolderLabel,
  switchLabel,
} from "@/lib/otherComputers";
import { decodeTask, fromComputerWords } from "@/lib/nightShift";

const SWITCHES = [
  { key: "may_send_tasks", label: "Send me tasks", short: "send tasks", ready: true, folders: "" },
  { key: "may_code", label: "Start coding work here", short: "start coding work", ready: true, folders: "code_folders" },
];

function peer(allows: Record<string, unknown>) {
  return {
    name: "laptop", their_name: "laptop", address: "http://192.168.1.21:8787",
    paired_at: "2026-11-14T10:00:00+00:00", last_ok_at: "2026-11-14T10:00:00+00:00", last_heard_at: null,
    last_error: "", last_error_at: null, heard_from: "",
    allows: { may_send_tasks: false, may_code: false, record_folders: [], code_folders: [], ...allows },
    may_line: "laptop may: start coding work.",
    they_allow: { known: true, allows: [], older: false, at: null }, they_line: "", kept_note: "",
  };
}

function view(allows: Record<string, unknown>) {
  return {
    this_name: "desk", peers: [peer(allows)], code: null,
    network: { saved: true, applied: true, addresses: ["192.168.1.20:8787"] }, switches: SWITCHES,
  };
}

const SHOP = "D:/code/shop";
const SITE = "D:/code/site";

beforeEach(() => {
  H.view = view({ may_code: true, code_folders: [SHOP] });
  H.gets = [];
  H.calls = [];
  H.answers = {};
  H.events = [];
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

async function openBox() {
  render(<OtherComputers />);
  fireEvent.click(await screen.findByTestId("peer-may-laptop"));
  return screen.findByTestId("peer-switches-laptop");
}

function patches() {
  return H.calls.filter((c) => c.method === "PATCH");
}

describe("Start coding work here, and its folders", () => {
  it("is a switch now, with its folder list under it while it is on", async () => {
    const box = await openBox();
    expect(within(box).getByRole("switch", { name: switchLabel("laptop", "Start coding work here") }))
      .toHaveAttribute("aria-checked", "true");
    expect(screen.queryByTestId("peer-later-laptop")).toBeNull();
    const list = screen.getByTestId("peer-code-folders-laptop");
    expect(list).toHaveTextContent(CODE_HINT);
    expect(list).toHaveTextContent(SHOP);
    expect(within(list).getByRole("textbox", { name: CODE_FOLDERS_LABEL })).toBeInTheDocument();
  });

  it("Add sends the whole list with the new folder; an empty box cannot be added", async () => {
    await openBox();
    const list = screen.getByTestId("peer-code-folders-laptop");
    const add = within(list).getByRole("button", { name: "Add" });
    expect(add).toBeDisabled();
    fireEvent.change(within(list).getByRole("textbox", { name: CODE_FOLDERS_LABEL }), { target: { value: `  ${SITE} ` } });
    expect(add).not.toBeDisabled();
    fireEvent.click(add);
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(patches()[0]).toEqual({ method: "PATCH", path: "/peers/laptop/allows", body: { code_folders: [SHOP, SITE] } });
  });

  it("Remove sends the list without that folder", async () => {
    await openBox();
    fireEvent.click(screen.getByRole("button", { name: removeFolderLabel(SHOP) }));
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(patches()[0].body).toEqual({ code_folders: [] });
  });

  it("says when no folder is kept, and is not drawn while the switch is off with none", async () => {
    H.view = view({ may_code: true, code_folders: [] });
    await openBox();
    expect(screen.getByTestId("peer-code-folders-laptop")).toHaveTextContent(NO_CODE_FOLDERS);
    cleanup();
    H.view = view({ may_code: false, code_folders: [] });
    await openBox();
    expect(screen.queryByTestId("peer-code-folders-laptop")).toBeNull();
  });

  it("reads the list defensively", () => {
    const got = decodePeers(view({ may_code: true, code_folders: [SHOP, 7, "", null, SITE] }));
    expect(got.peers[0].codeFolders).toEqual([SHOP, SITE]);
  });

  it("a Tonight row a paired computer started says which one", () => {
    expect(fromComputerWords("laptop")).toBe("From laptop");
    const base = { id: "night_1", folder: SHOP, words: "fix it", state: "queued" };
    expect(decodeTask({ ...base, from_peer: true, from_computer: "laptop" })?.fromComputer).toBe("laptop");
    expect(decodeTask({ ...base, from_peer: false, from_computer: "laptop" })?.fromComputer).toBe("");
  });
});
