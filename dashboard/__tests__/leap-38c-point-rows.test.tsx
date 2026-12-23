/**
 * Next leaps 38-c review: a record row can be pointed at on every page Chat
 * beside acts on (settings/page_tools.PAGE_RECORD_TOOLS), as the REAL page
 * draws it, not a copy of its shape.
 *
 * A table row (Schedules, Watchers) and a list item were rows from the
 * start. A row drawn as a plain block (a rule on Rules, a schedule in its "At
 * a time" card, a setting on Settings) is marked `data-ij-row`, and the part
 * holding its name `data-ij-row-name`: without them a click on a rule's name
 * meant the whole "Your rules" card, and the model read the first rules,
 * not the one pointed at.
 *
 * For each: a click on the row's name, or on a control in it, means THAT
 * row; it is named by its own name (a setting by its label, never the tags
 * beside it); a click there while pointing never reaches the page; and a
 * box's value in it is never read.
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
    dels: [] as string[],
    patches: [] as string[],
    responses: {} as Record<string, unknown>,
    FakeApiError,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: api.FakeApiError,
  API_BASE: "http://api.test",
  ijToken: () => "tok",
  get: (path: string) => {
    const key = Object.keys(api.responses).find((k) => k === path || (k.endsWith("*") && path.startsWith(k.slice(0, -1))));
    const r = key === undefined ? undefined : api.responses[key];
    if (r === undefined) return Promise.reject(new api.FakeApiError(`unmocked GET ${path}`, 0));
    return Promise.resolve(r);
  },
  post: (path: string, body?: unknown) => {
    api.posts.push({ path, body });
    return Promise.resolve({ ok: true });
  },
  patch: (path: string) => {
    api.patches.push(path);
    return Promise.resolve({});
  },
  put: () => Promise.resolve({}),
  del: (path: string) => {
    api.dels.push(path);
    return Promise.resolve({});
  },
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
import SchedulesPage from "@/app/schedules/page";
import SentinelsPage from "@/components/reflex/WatchersPanel";
import { Card } from "@/components/ui";
import { SettingRow, type SchemaSetting } from "@/components/settings/SettingRow";
import { meantElement, pointedFrom, type PointedThing } from "@/lib/pageContext";
import { startPointing } from "@/lib/besidePoint";

const SECRET = "SECRET-TYPED-VALUE";

afterEach(() => {
  cleanup();
  api.posts = [];
  api.dels = [];
  api.patches = [];
  api.responses = {};
  window.history.pushState({}, "", "/");
});

/** The page as the shell draws it: the scroll root, then the content. */
function inShell(ui: React.ReactNode, path: string) {
  window.history.pushState({}, "", path);
  return render(
    <main>
      <div id="main-content">{ui}</div>
    </main>,
  );
}

/** A pick, as Chat beside starts it, and the click that ends it. */
function pickWith(el: Element): PointedThing[] {
  const picked: PointedThing[] = [];
  const stop = startPointing({ own: () => [], onPick: (t) => picked.push(t), onEnd: () => {} });
  try {
    fireEvent.pointerDown(el);
    fireEvent.mouseDown(el);
    fireEvent.pointerUp(el);
    fireEvent.mouseUp(el);
    fireEvent.click(el);
  } finally {
    stop();
  }
  return picked;
}

function rule(id: string, name: string, does: string) {
  return {
    id,
    name,
    source: "file",
    match: "",
    action: "session",
    target: "",
    task_template: does,
    project_id: null,
    enabled: true,
    created_at: "2026-11-20T10:00:00Z",
    last_fired_at: null,
    fire_count: 0,
    start: { path: "/home/me/Intake", glob: "*" },
    workspace_root: "/home/me/Intake",
    max_fires_per_hour: 12,
    paused_at: null,
    paused_reason: null,
    when_words: "When a new file lands in Intake.",
    does_words: `Jarvis does: ${does}.`,
    where_words: "In Intake.",
    limits_words: "Starts at most 12 times an hour.",
    reports_to: null,
    watcher: { name: `Rule: ${name}`, last_error: null },
  };
}

const AT_A_TIME_ROW = {
  id: "sched_1",
  kind: "schedule",
  name: "Nightly report",
  when_words: "Every day at 2:00 AM.",
  does_words: "Does: Write the report.",
  enabled: true,
  last_words: "Last run: Failed.",
  href: "/schedules",
  store: "schedule",
};

describe("Rules: a rule is a row", () => {
  async function mountRules() {
    api.responses["/reflex/rules"] = {
      rules: [
        rule("reflex_1", "Save photos by date", "Move each photo into a folder named for its month"),
        rule("reflex_2", "Forward replies to Sam", "Forward it to Sam"),
        rule("reflex_3", "Tell me when a parcel ships", "Tell me in chat"),
      ],
    };
    api.responses["/starts"] = { starts: [AT_A_TIME_ROW] };
    api.responses["/workflows"] = { workflows: [] };
    api.responses["/agents/remote"] = { agents: [] };
    api.responses["/webhooks"] = { webhooks: [] };
    api.responses["/projects"] = { projects: [] };
    api.responses["/triggers"] = { triggers: {} };
    api.responses["/rehearsals?kind=rule"] = { rehearsals: [] };
    inShell(<ReflexPage />, "/reflex");
    await screen.findByTestId("reflex-row-reflex_3");
  }

  it("a click on the third rule's name means the third rule, not the card of every rule", async () => {
    await mountRules();
    const row = screen.getByTestId("reflex-row-reflex_3");
    const name = screen.getByText("Tell me when a parcel ships");
    expect(meantElement(name.firstChild)).toBe(row);
    const thing = pointedFrom(row);
    expect(thing).toMatchObject({ title: "Rules", url: "/reflex", role: "row", name: "Tell me when a parcel ships", tag: "div" });
    // Its text is that rule's, not the first rules of the card.
    expect(thing?.text).toContain("Tell me in chat");
    expect(thing?.text).not.toContain("Save photos by date");
    expect(thing?.text).not.toContain("Forward replies to Sam");
    // The card around the rules is still named by its heading, never by the
    // name of a rule inside it.
    expect(pointedFrom(row.closest(".card-surface"))).toMatchObject({ role: "card", name: "Your rules · 3" });
  });

  it("a click on a rule's Rehearse while pointing picks that rule, and nothing is rehearsed", async () => {
    await mountRules();
    const rehearse = screen.getByTestId("reflex-rehearse-reflex_2");
    expect(meantElement(rehearse)).toBe(screen.getByTestId("reflex-row-reflex_2"));
    const picked = pickWith(rehearse);
    expect(picked.map((t) => t.name)).toEqual(["Forward replies to Sam"]);
    await new Promise((r) => setTimeout(r, 0));
    expect(api.posts.filter((p) => p.path.includes("rehears"))).toEqual([]);
  });

  it("a schedule in the At a time card is a row of its own", async () => {
    await mountRules();
    const link = screen.getByTestId("reflex-schedule-sched_1");
    expect(meantElement(screen.getByText("Nightly report").firstChild)).toBe(link);
    expect(pointedFrom(link)).toMatchObject({ role: "row", name: "Nightly report", tag: "a" });
  });
});

describe("Settings: a setting is a row", () => {
  const SOUND: SchemaSetting = {
    key: "play_sound",
    label: "Play a sound",
    group: "general",
    section: "Notices",
    type: "bool",
    help: "A short sound when a reply is ready.",
    tier: "ask-floor",
    restart: true,
    store: "device",
  };
  const NAME: SchemaSetting = { key: "display_name", label: "Your name", group: "general", section: "You", type: "string" };
  const FOLDERS: SchemaSetting = { key: "search_roots", label: "Folders to search", group: "general", section: "You", type: "list" };

  function mountSettings(onChange: (v: unknown) => void) {
    inShell(
      <>
        <h1>Settings</h1>
        <Card title="General">
          <SettingRow def={SOUND} value={true} changed={false} onChange={onChange} onOpenMaintenance={() => onChange("maintenance")} />
          <SettingRow def={NAME} value={SECRET} changed={false} onChange={onChange} />
          <SettingRow def={FOLDERS} value={[SECRET]} changed={false} onChange={onChange} />
        </Card>
      </>,
      "/settings",
    );
  }

  it("a click on a setting's switch, or on its knob, means that setting, named by its label alone", () => {
    const onChange = vi.fn();
    mountSettings(onChange);
    const row = screen.getByTestId("setting-play_sound");
    const toggle = screen.getByRole("switch");
    for (const part of [toggle, toggle.firstElementChild as Element, screen.getByText("A short sound when a reply is ready.")]) {
      expect(meantElement(part)).toBe(row);
    }
    // Named by its label: never by the tags beside it ("protected", "after a restart").
    expect(pointedFrom(row)).toMatchObject({ title: "Settings", url: "/settings", role: "row", name: "Play a sound", tag: "div" });
    // While pointing, the switch is not switched, and the tag opens nothing.
    const picked = [...pickWith(toggle.firstElementChild as Element), ...pickWith(screen.getByTestId("setting-play_sound-restart"))];
    expect(picked.map((t) => t.name)).toEqual(["Play a sound", "Play a sound"]);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("a setting's box is named by the label; what is typed in it is never read", () => {
    mountSettings(() => {});
    for (const [key, label] of [
      ["display_name", "Your name"],
      ["search_roots", "Folders to search"],
    ] as const) {
      const row = screen.getByTestId(`setting-${key}`);
      expect(meantElement(row.querySelector("input, textarea"))).toBe(row);
      const thing = pointedFrom(row);
      expect(thing).toMatchObject({ role: "row", name: label });
      expect(JSON.stringify(thing)).not.toContain(SECRET);
    }
  });
});

describe("Schedules and Watchers: a table row, as the page draws it", () => {
  it("a schedule's row is named by the schedule", async () => {
    api.responses["/schedules"] = {
      schedules: [
        {
          name: "nightly",
          cron: "0 2 * * *",
          kind: "task",
          enabled: true,
          next_run: null,
          last_run: null,
          trigger_type: "cron",
          payload_json: JSON.stringify({ task: "Write the report." }),
          skills: [],
          workspace_root: "",
          context_from: "",
          script: null,
          skip_memory: false,
          send_files: false,
        },
      ],
    };
    api.responses["/workflows"] = { workflows: [] };
    api.responses["/projects"] = { projects: [] };
    api.responses["/comm/channels"] = { channels: [] };
    api.responses["/agents"] = { builtin: ["builder", "researcher"], dynamic: [] };
    inShell(<SchedulesPage />, "/schedules");
    const name = (await screen.findAllByText("nightly")).find((el) => el.closest("tbody"));
    const row = name?.closest("tr") ?? null;
    expect(row).not.toBeNull();
    expect(meantElement(name!.firstChild)).toBe(row);
    expect(pointedFrom(row)).toMatchObject({ role: "row", name: "nightly", tag: "tr" });
  });

  it("a watcher's row is named by the watcher", async () => {
    api.responses["/sentinels"] = {
      enabled: true,
      sentinels: [
        {
          id: "sentinel_1", name: "Scans", kind: "file", config: { path: "/home/me/Scans" },
          task: "Sort it", agent_type: "builder", risk: "low", enabled: true, last_checked_at: null,
          created_at: "2026-11-20T10:00:00Z", mode: "suggest",
        },
      ],
    };
    api.responses["/agents"] = { agents: [] };
    api.responses["/agents/definitions*"] = { agents: [] };
    inShell(<SentinelsPage />, "/sentinels");
    const name = (await screen.findAllByText("Scans")).find((el) => el.closest("tbody"));
    const row = name?.closest("tr") ?? null;
    expect(row).not.toBeNull();
    expect(meantElement(name!.firstChild)).toBe(row);
    expect(pointedFrom(row)).toMatchObject({ role: "row", name: "Scans", tag: "tr" });
    await waitFor(() => expect(api.dels).toEqual([]));
  });
});
