/**
 * Next leaps 38-c (R5.32): point at a thing on the page.
 *
 * In Chat beside, **Point** lets the user click ONE row or card on the page;
 * their next message is about that thing ("why did this one fail?"). What
 * must hold:
 *  - the click goes to Iron Jarvis, never to the page (pointing at "Delete"
 *    deletes nothing), and picks the row or card around it;
 *  - the next message carries the thing as `pointed` (the add-on's shape,
 *    `dashboard: true`): its role, name, tag, a field's TYPE and the visible
 *    text, the page's title and path; NEVER an input's value (a box in the
 *    row, a box pointed at itself, a chosen option, a box being typed in);
 *  - it is for that one message: the chip goes at the send, the next message
 *    carries none, and the model's history holds the user's words only;
 *  - the sent message keeps one line naming what it was about, saved with
 *    the chat;
 *  - a press on a control's icon or a switch's knob (lucide marks every
 *    icon `aria-hidden`; a knob is `aria-hidden`) goes to Iron Jarvis like a
 *    press on the control, and picks its row; a press on the page that the
 *    pick cannot take (a nav inside the page, its empty space) still never
 *    reaches the page, and the pick goes on; a touch's start and end on the
 *    page never reach it either (no drag starts); a press on the scroll root
 *    around the page (its scrollbar) goes to it untouched and the pick goes
 *    on, so the next click still points;
 *  - Esc cancels, a press outside the page (or in a dialog or a box being
 *    typed in) goes through and ends it, a minute ends it, the keyboard can
 *    point (Enter or Space on a focused control, a check box, a list to
 *    choose from; neither the key nor its release reaches the page; keys in
 *    a text box or a text area pass), and going to another page drops what
 *    was pointed at;
 *  - a pick still running ends when the page changes (Ctrl K, a link the
 *    keyboard followed), when a message is sent without a pick (by the
 *    button or by Enter), and when Chat beside is closed: each gives the page
 *    its clicks back, and nothing is pointed at;
 *  - on a phone the sheet steps aside while the user clicks; its bar has
 *    Cancel, and a tap on the bar's words or its icon is the panel's own: it
 *    neither picks nor ends the pick;
 *  - the rest of the gesture that picked never reaches the page (review
 *    round 4): a double or triple click, or a double tap, picks once and the
 *    row's Delete, its Pause switch and a failed run's Run again never act;
 *    a held Enter or Space after a keyboard pick repeats into neither the
 *    control nor the box that took the focus, and a held Esc does not close
 *    Chat beside; what is kept ends at a new click, a press outside the page,
 *    the next pick, stop() or a second with no press; a frame inside the
 *    page takes no click meanwhile.
 */

import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, createEvent, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Trash2 } from "lucide-react";

const routerState = vi.hoisted(() => ({ pathname: "/schedules" }));
vi.mock("next/navigation", () => ({
  usePathname: () => routerState.pathname,
  useRouter: () => ({ push: () => {} }),
}));
vi.mock("next/link", () => ({
  default: ({ children, href, ...rest }: React.ComponentProps<"a">) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

const H = vi.hoisted(() => ({
  puts: [] as { path: string; body: Record<string, unknown> }[],
  threads: {} as Record<string, Record<string, unknown>>,
}));
vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError,
    API_BASE: "",
    ijToken: () => "",
    get: async (path: string) => {
      if (path === "/settings") return { settings: {} };
      const kept = path.startsWith("/chat/threads/") ? H.threads[decodeURIComponent(path.slice(14))] : undefined;
      if (kept) return kept;
      throw new ApiError("not found", 404);
    },
    post: async () => ({}),
    put: async (path: string, body: Record<string, unknown>) => {
      H.puts.push({ path, body });
      return { id: "th_point" };
    },
  };
});

const S = vi.hoisted(() => ({ bodies: [] as Record<string, unknown>[] }));
vi.mock("@/lib/useChatStream", () => ({
  useLiveText: (s: { text?: string }) => s?.text ?? "",
  StreamError: class StreamError extends Error {
    partial = "";
  },
  useChatStream: () => ({
    streaming: false,
    text: "",
    tools: [],
    approval: null,
    run: async (body: Record<string, unknown>) => {
      S.bodies.push(body);
      return { reply: "It could not find the folder." };
    },
    abort: () => {},
  }),
}));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: false }) }));
vi.mock("react-markdown", () => ({ default: ({ children }: { children?: string }) => <div>{children}</div> }));
vi.mock("remark-gfm", () => ({ default: () => {} }));

import { RideAlong } from "@/components/RideAlong";
import { CHAT_BESIDE_OPEN_KEY, POINTING_WORDS, __resetChatBeside, pointedLabel } from "@/lib/chatBeside";
import { POINT_SETTLE_MS, POINT_TIMEOUT_MS, POINTING_ATTR, SETTLING_ATTR, shownRect, startPointing } from "@/lib/besidePoint";
import { meantElement, pointedFrom } from "@/lib/pageContext";

const SECRETS = ["SECRET-TYPED-NOTE", "SECRET-TYPED-ADDRESS", "SECRET-CHOSEN", "SECRET-DRAFT", "SECRET-TEXTAREA"];

const calls = { del: 0, nav: 0, card: 0, pause: 0, trash: 0, notify: 0, tab: 0, dialog: 0, again: 0 };

/** Every handler the page could act on, each counted under `key`: a press,
 *  its release, its click, a double, middle or right click, a key, its
 *  release. */
function counted(key: keyof typeof calls) {
  const n = () => {
    calls[key] += 1;
  };
  return {
    onClick: n,
    onPointerDown: n,
    onPointerUp: n,
    onMouseDown: n,
    onMouseUp: n,
    onDoubleClick: n,
    onAuxClick: n,
    onContextMenu: n,
    onKeyDown: n,
    onKeyUp: n,
    // A touch (dnd-kit's TouchSensor starts a drag on touchstart).
    onTouchStart: n,
    onTouchEnd: n,
  };
}

/** Every press event but the click, on `el` (a touch's start and end too). */
function pressEveryWayButClick(el: Element) {
  fireEvent.touchStart(el);
  fireEvent.touchEnd(el);
  fireEvent.pointerDown(el);
  fireEvent.mouseDown(el);
  fireEvent.pointerUp(el);
  fireEvent.mouseUp(el);
  fireEvent.doubleClick(el);
  fireEvent(el, new MouseEvent("auxclick", { bubbles: true, cancelable: true, button: 1 }));
  fireEvent.contextMenu(el);
}

/** One click as a browser sends it, counted `n` (the `detail` it gives the
 *  mouse events): a press, its release, the click; the second click of a
 *  double click ends with `dblclick`. A tap starts with a touch. */
function realClick(el: Element, n: number, tap = false) {
  if (tap) {
    fireEvent.touchStart(el);
    fireEvent.touchEnd(el);
  }
  fireEvent.pointerDown(el);
  fireEvent.mouseDown(el, { detail: n });
  fireEvent.pointerUp(el);
  fireEvent.mouseUp(el, { detail: n });
  fireEvent.click(el, { detail: n });
  if (n === 2) fireEvent.doubleClick(el, { detail: 2 });
}

const outlineBox = () => document.querySelector("[data-testid='beside-point-box']") as HTMLElement | null;

function Page() {
  return (
    <>
      <nav>
        <button type="button" data-testid="nav-watchers" onClick={() => (calls.nav += 1)}>
          Watchers
        </button>
      </nav>
      <main>
        <div id="main-content">
          <h1>Schedules</h1>
          {/* A nav inside the page and a terminal's screen: the pick cannot
              take them, the page acts on them. */}
          <nav aria-label="Schedule views">
            <button type="button" data-testid="page-tab" {...counted("tab")}>
              Paused
            </button>
          </nav>
          <div className="xterm" data-testid="terminal-screen" tabIndex={0} {...counted("tab")}>
            build ok
          </div>
          <section className="card-surface" data-testid="card-schedules">
            <header>
              <h2>Schedules · 2</h2>
            </header>
            <table>
              <thead>
                <tr data-testid="head-row">
                  <th data-testid="head-name">Name</th>
                  <th>Last result</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                <tr data-testid="row-monday">
                  <td>
                    <span data-testid="monday-name">Monday backup</span>
                    <span>Back up the shared folder</span>
                  </td>
                  <td>Failed: the folder was not found</td>
                  <td>
                    <input aria-label="Note" defaultValue="SECRET-TYPED-NOTE" />
                    <select aria-label="Repeat" defaultValue="b">
                      <option value="a">Daily</option>
                      <option value="b">SECRET-CHOSEN</option>
                    </select>
                    <textarea aria-label="Why" defaultValue="SECRET-TEXTAREA" />
                    <button type="button" data-testid="monday-delete" {...counted("del")}>
                      Delete
                    </button>
                    {/* As the Schedules page draws its Pause switch: a knob
                        marked aria-hidden, a dot inside it. */}
                    <button
                      type="button"
                      role="switch"
                      aria-checked
                      aria-label="Run Monday backup on schedule"
                      data-testid="monday-pause"
                      {...counted("pause")}
                    >
                      <span aria-hidden="true" data-testid="monday-knob">
                        <span data-testid="monday-knob-dot" />
                      </span>
                    </button>
                    {/* An icon-only button: lucide draws the icon aria-hidden. */}
                    <button type="button" aria-label="Remove Monday backup" data-testid="monday-trash" {...counted("trash")}>
                      <Trash2 size={14} />
                    </button>
                    <input
                      type="checkbox"
                      aria-label="Tell me when it fails"
                      data-testid="monday-notify"
                      onChange={() => (calls.notify += 1)}
                      {...counted("notify")}
                    />
                  </td>
                </tr>
                <tr data-testid="row-friday">
                  <td>Friday prices</td>
                  <td>Ran fine</td>
                  <td />
                </tr>
                {/* As the Workflows page draws a failed run: its Run again
                    acts on one click. */}
                <tr data-testid="row-nightly">
                  <td>Nightly import</td>
                  <td>Failed: the file was locked</td>
                  <td>
                    <button type="button" data-testid="nightly-again" {...counted("again")}>
                      Run again
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
          </section>
          <section className="card-surface" data-testid="card-plain" onMouseDown={() => (calls.card += 1)}>
            <header>
              <h2>Add schedule</h2>
            </header>
            <p>Pick a time.</p>
          </section>
          <label htmlFor="who">Send to</label>
          <input id="who" type="email" data-testid="who" defaultValue="SECRET-TYPED-ADDRESS" />
          <div contentEditable suppressContentEditableWarning data-testid="draft">
            SECRET-DRAFT
          </div>
          <div role="dialog" data-testid="a-dialog">
            <button type="button" data-testid="dialog-ok" onClick={() => (calls.dialog += 1)}>
              In a dialog
            </button>
          </div>
        </div>
      </main>
    </>
  );
}

function openPanel() {
  window.localStorage.setItem(CHAT_BESIDE_OPEN_KEY, "1");
  return render(
    <>
      <Page />
      <RideAlong />
    </>,
  );
}

// RideAlong loads the panel with next/dynamic: loaded once here, so no test's
// one-second wait is spent on the first import (a busy machine took longer).
beforeAll(async () => {
  await import("@/components/ChatBesidePanel");
}, 60_000);

async function pressPoint() {
  fireEvent.click(await screen.findByTestId("chat-beside-point", {}, { timeout: 5_000 }));
  await waitFor(() => expect(screen.getByTestId("chat-beside-pointing")).toBeInTheDocument());
}

async function send(words: string) {
  const before = S.bodies.length;
  fireEvent.change(screen.getByTestId("chat-beside-box"), { target: { value: words } });
  fireEvent.click(screen.getByTestId("chat-beside-send"));
  await waitFor(() => expect(S.bodies.length).toBe(before + 1));
  return S.bodies[before] as Record<string, unknown> & { pointed?: Record<string, unknown> };
}

beforeEach(() => {
  window.localStorage.clear();
  __resetChatBeside();
  H.puts = [];
  H.threads = {};
  S.bodies = [];
  for (const key of Object.keys(calls) as (keyof typeof calls)[]) calls[key] = 0;
  routerState.pathname = "/schedules";
  window.history.pushState({}, "", "/schedules");
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  window.history.pushState({}, "", "/");
});

describe("Point, then a click on a row", () => {
  it("the click goes to Iron Jarvis, and the next message carries that row as data", async () => {
    openPanel();
    await pressPoint();
    expect(document.documentElement.hasAttribute(POINTING_ATTR)).toBe(true);
    // Every press on the row's own Delete goes to Iron Jarvis: the page sees
    // none of them (a double click, a middle click, a right click included),
    // and the click picks the row.
    const del = screen.getByTestId("monday-delete");
    pressEveryWayButClick(del);
    expect(calls.del).toBe(0);
    expect(screen.getByTestId("chat-beside-pointing")).toBeInTheDocument();
    fireEvent.click(del);
    expect(calls.del).toBe(0);
    await waitFor(() => expect(screen.getByTestId("chat-beside-pointed")).toHaveTextContent("Pointing at “Monday backup”"));
    expect(screen.queryByTestId("chat-beside-pointing")).toBeNull();
    expect(document.documentElement.hasAttribute(POINTING_ATTR)).toBe(false);
    // The pick is over: the page has its clicks back.
    fireEvent.click(screen.getByTestId("monday-delete"));
    expect(calls.del).toBe(1);

    const body = await send("why did this one fail?");
    expect(body.pointed).toEqual({
      title: "Schedules",
      url: "/schedules",
      role: "row",
      name: "Monday backup",
      tag: "tr",
      input_type: "",
      // The row is named by its first words, not by its whole first cell;
      // its text is the page walk's (cells " | ", every box left out).
      text: expect.stringMatching(/^Monday backup.*Back up the shared folder \| Failed: the folder was not found \| Delete$/),
      dashboard: true,
    });
    // An input's value is never sent: not the row's box, its choice, its text box.
    const wire = JSON.stringify(body);
    for (const secret of SECRETS) expect(wire).not.toContain(secret);
    // The model's history holds the user's words only.
    expect(body.messages).toEqual([{ role: "user", content: "why did this one fail?" }]);
    // The chip is gone; the sent message names what it was about, and is saved so.
    expect(screen.queryByTestId("chat-beside-pointed")).toBeNull();
    expect(screen.getByTestId("chat-beside-pointed-at")).toHaveTextContent("Pointed at “Monday backup”");
    await waitFor(() => expect(H.puts.length).toBeGreaterThan(0));
    const saved = H.puts[H.puts.length - 1].body.messages as Record<string, unknown>[];
    expect(saved[0]).toMatchObject({ role: "user", content: "why did this one fail?", pointedAt: "Monday backup" });

    // For one message only.
    await waitFor(() => expect(screen.getByText("It could not find the folder.")).toBeInTheDocument());
    const next = await send("and the Friday one?");
    expect("pointed" in next).toBe(false);
  });

  it("an input's value is never sent: a box pointed at itself gives its label and its type", async () => {
    openPanel();
    await pressPoint();
    fireEvent.click(screen.getByTestId("who"));
    await waitFor(() => expect(screen.getByTestId("chat-beside-pointed")).toHaveTextContent("Pointing at “Send to”"));
    const body = await send("who gets this?");
    expect(body.pointed).toMatchObject({ role: "textbox", name: "Send to", tag: "input", input_type: "email", text: "" });
    const wire = JSON.stringify(body);
    for (const secret of SECRETS) expect(wire).not.toContain(secret);
  });

  it("a card is named by its heading; a header row means the card it is in", () => {
    openPanel();
    const card = screen.getByTestId("card-plain");
    expect(meantElement(card.querySelector("p"))).toBe(card);
    expect(pointedFrom(card)).toMatchObject({ role: "card", name: "Add schedule", tag: "section" });
    expect(meantElement(screen.getByTestId("head-name"))).toBe(screen.getByTestId("card-schedules"));
    expect(meantElement(screen.getByTestId("monday-name").firstChild)).toBe(screen.getByTestId("row-monday"));
  });

  it("a part the page capture never reads cannot be pointed at", async () => {
    openPanel();
    const panel = await screen.findByTestId("chat-beside");
    for (const el of [
      panel,
      screen.getByTestId("draft"),
      screen.getByTestId("a-dialog").querySelector("button"),
      screen.getByTestId("nav-watchers"),
      screen.getByTestId("page-tab"),
      screen.getByTestId("terminal-screen"),
      document.getElementById("main-content"),
    ]) {
      expect(meantElement(el)).toBeNull();
      expect(pointedFrom(el)).toBeNull();
    }
  });
});

describe("a press on a control's icon or a switch's knob", () => {
  it("goes to Iron Jarvis like a press on the control: outlined, picked, and the control never acts", async () => {
    openPanel();
    const icon = screen.getByTestId("monday-trash").querySelector("svg") as SVGSVGElement;
    const knob = screen.getByTestId("monday-knob");
    // The premise, as the dashboard draws them: both are aria-hidden.
    expect(icon.getAttribute("aria-hidden")).toBe("true");
    expect(knob.getAttribute("aria-hidden")).toBe("true");
    const parts: Element[] = [knob, screen.getByTestId("monday-knob-dot"), icon, icon.querySelector("path") as Element];
    for (const part of parts) {
      expect(meantElement(part)).toBe(screen.getByTestId("row-monday"));
      await pressPoint();
      // The row is outlined while the pointer is over the icon.
      fireEvent.mouseOver(part);
      expect(outlineBox()?.style.display).toBe("block");
      pressEveryWayButClick(part);
      expect(screen.getByTestId("chat-beside-pointing")).toBeInTheDocument();
      fireEvent.click(part);
      expect({ pause: calls.pause, trash: calls.trash }).toEqual({ pause: 0, trash: 0 });
      await waitFor(() => expect(screen.getByTestId("chat-beside-pointed")).toHaveTextContent("Pointing at “Monday backup”"));
      fireEvent.click(screen.getByTestId("chat-beside-pointed-remove"));
    }
    // The pick is over: the switch has its clicks back.
    fireEvent.click(knob);
    expect(calls.pause).toBe(1);
  });

  it("a press on the page that it cannot take never reaches the page, and the pick goes on", async () => {
    openPanel();
    await pressPoint();
    const tab = screen.getByTestId("page-tab");
    const terminal = screen.getByTestId("terminal-screen");
    // A nav inside the page, a terminal's screen, and the content's own padding.
    for (const el of [tab, terminal, document.getElementById("main-content") as HTMLElement]) {
      pressEveryWayButClick(el);
      fireEvent.click(el);
    }
    // Enter or Space on a focused one: neither the key nor its release reaches it.
    for (const [el, key] of [
      [tab, "Enter"],
      [terminal, " "],
    ] as const) {
      el.focus();
      const down = createEvent.keyDown(el, { key });
      fireEvent(el, down);
      expect(down.defaultPrevented).toBe(true);
      const up = createEvent.keyUp(el, { key });
      fireEvent(el, up);
      expect(up.defaultPrevented).toBe(true);
    }
    expect(calls.tab).toBe(0);
    expect(screen.getByTestId("chat-beside-pointing")).toBeInTheDocument();
    expect(screen.queryByTestId("chat-beside-pointed")).toBeNull();
    // The scroll root around the page (`<main>`: a press on its scrollbar
    // lands on it, outside #main-content) is neither a pick nor a way out:
    // the press goes to the scrollbar untouched, and the pick goes on.
    const scroller = document.querySelector("main") as HTMLElement;
    for (const make of [createEvent.pointerDown, createEvent.mouseDown, createEvent.pointerUp, createEvent.mouseUp]) {
      const press = make(scroller);
      fireEvent(scroller, press);
      expect(press.defaultPrevented).toBe(false);
    }
    expect(screen.getByTestId("chat-beside-pointing")).toBeInTheDocument();
    expect(document.documentElement.hasAttribute(POINTING_ATTR)).toBe(true);
    // A dialog over the page is not the page: its press goes through and ends the pick.
    const ok = screen.getByTestId("dialog-ok");
    fireEvent.pointerDown(ok);
    fireEvent.mouseDown(ok);
    fireEvent.click(ok);
    expect(calls.dialog).toBe(1);
    await waitFor(() => expect(screen.queryByTestId("chat-beside-pointing")).toBeNull());
    expect(screen.queryByTestId("chat-beside-pointed")).toBeNull();
  });

  it("after a drag on the page's scrollbar, the next click on a row's Delete points at the row and deletes nothing", async () => {
    openPanel();
    await pressPoint();
    // The user drags the scrollbar to reach a row lower down.
    const scroller = document.querySelector("main") as HTMLElement;
    fireEvent.pointerDown(scroller);
    fireEvent.mouseDown(scroller);
    fireEvent.pointerUp(scroller);
    fireEvent.mouseUp(scroller);
    const del = screen.getByTestId("monday-delete");
    pressEveryWayButClick(del);
    fireEvent.click(del);
    expect(calls.del).toBe(0);
    await waitFor(() => expect(screen.getByTestId("chat-beside-pointed")).toHaveTextContent("Pointing at “Monday backup”"));
  });
});

describe("the rest of the gesture that picked (review round 4)", () => {
  it("a double or triple click picks once, and the row's Delete, a switch's knob or a Run again never acts", async () => {
    openPanel();
    for (const [id, key, name, tap] of [
      ["monday-delete", "del", "Monday backup", false],
      ["monday-knob", "pause", "Monday backup", false],
      ["nightly-again", "again", "Nightly import", false],
      // A double tap on a phone: the second tap is kept the same way.
      ["nightly-again", "again", "Nightly import", true],
    ] as const) {
      calls[key] = 0;
      await pressPoint();
      const el = screen.getByTestId(id);
      // The browser's own order: the first click picks; the second (counted
      // 2, then `dblclick`) and a third come after the pick has ended.
      realClick(el, 1, tap);
      realClick(el, 2, tap);
      realClick(el, 3, tap);
      expect(calls[key]).toBe(0);
      expect(document.documentElement.hasAttribute(POINTING_ATTR)).toBe(false);
      expect(document.documentElement.hasAttribute(SETTLING_ATTR)).toBe(true);
      await waitFor(() => expect(screen.getByTestId("chat-beside-pointed")).toHaveTextContent(`Pointing at “${name}”`));
      // A new click (counted once): the page has it.
      fireEvent.click(el, { detail: 1 });
      expect(calls[key]).toBe(1);
      expect(document.documentElement.hasAttribute(SETTLING_ATTR)).toBe(false);
      fireEvent.click(screen.getByTestId("chat-beside-pointed-remove"));
    }
  });

  it("a held Enter after a keyboard pick repeats into neither the control nor the box, and its release reaches neither", async () => {
    openPanel();
    const box = (await screen.findByTestId("chat-beside-box")) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "why did this one fail?" } });
    await pressPoint();
    const del = screen.getByTestId("monday-delete");
    del.focus();
    fireEvent.keyDown(del, { key: "Enter" });
    await waitFor(() => expect(screen.getByTestId("chat-beside-pointed")).toHaveTextContent("Pointing at “Monday backup”"));
    await waitFor(() => expect(document.activeElement).toBe(box));
    // Another key pressed and let go meanwhile does not let Enter's release through.
    fireEvent.keyDown(box, { key: "Shift" });
    fireEvent.keyUp(box, { key: "Shift" });
    // Still held, the browser repeats it: on the box that took the focus, or
    // on the control it was on.
    for (const el of [box, del]) {
      const again = createEvent.keyDown(el, { key: "Enter", repeat: true });
      fireEvent(el, again);
      expect(again.defaultPrevented).toBe(true);
    }
    const up = createEvent.keyUp(box, { key: "Enter" });
    fireEvent(box, up);
    expect(up.defaultPrevented).toBe(true);
    expect(calls.del).toBe(0);
    expect(S.bodies).toHaveLength(0);
    // Let go: the next Enter in the box sends, about the row.
    fireEvent.keyDown(box, { key: "Enter" });
    await waitFor(() => expect(S.bodies).toHaveLength(1));
    expect(S.bodies[0].pointed).toMatchObject({ name: "Monday backup", role: "row" });
  });

  it("a held Space on a focused switch points once; its repeats and release never switch it", async () => {
    openPanel();
    await pressPoint();
    const pause = screen.getByTestId("monday-pause");
    pause.focus();
    fireEvent.keyDown(pause, { key: " " });
    await waitFor(() => expect(screen.getByTestId("chat-beside-pointed")).toHaveTextContent("Pointing at “Monday backup”"));
    for (let i = 0; i < 3; i += 1) {
      const again = createEvent.keyDown(pause, { key: " ", repeat: true });
      fireEvent(pause, again);
      expect(again.defaultPrevented).toBe(true);
    }
    const up = createEvent.keyUp(pause, { key: " " });
    fireEvent(pause, up);
    expect(up.defaultPrevented).toBe(true);
    expect(calls.pause).toBe(0);
    // Let go: the next Space is the page's.
    fireEvent.keyDown(pause, { key: " " });
    expect(calls.pause).toBe(1);
    fireEvent.keyUp(pause, { key: " " });
    // A release that never came (the window lost the focus, or the key is
    // pressed afresh) does not keep the key from the page afterwards.
    for (const lost of ["blur", "fresh press"] as const) {
      fireEvent.click(screen.getByTestId("chat-beside-pointed-remove"));
      await pressPoint();
      pause.focus();
      fireEvent.keyDown(pause, { key: " " });
      await waitFor(() => expect(screen.getByTestId("chat-beside-pointed")).toBeInTheDocument());
      const before = calls.pause;
      if (lost === "blur") {
        fireEvent.blur(window);
        const late = createEvent.keyUp(pause, { key: " " });
        fireEvent(pause, late);
        expect(late.defaultPrevented).toBe(false);
      } else {
        fireEvent.keyDown(pause, { key: " " });
        fireEvent.keyUp(pause, { key: " " });
      }
      expect(calls.pause).toBe(before + (lost === "blur" ? 1 : 2));
    }
  });

  it("a held Esc ends the pick once; its repeats do not close Chat beside", async () => {
    openPanel();
    await pressPoint();
    const box = screen.getByTestId("chat-beside-box");
    fireEvent.keyDown(box, { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("chat-beside-pointing")).toBeNull());
    const again = createEvent.keyDown(box, { key: "Escape", repeat: true });
    fireEvent(box, again);
    expect(again.defaultPrevented).toBe(true);
    expect(screen.getByTestId("chat-beside")).toBeInTheDocument();
    fireEvent.keyUp(box, { key: "Escape" });
    // Let go: Esc closes Chat beside as it always does.
    fireEvent.keyDown(box, { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("chat-beside")).toBeNull());
  });

  it("what is kept ends at a second with no press, a press outside the page, stop() or the next pick, never at the scrollbar", () => {
    vi.useFakeTimers();
    window.history.pushState({}, "", "/schedules");
    render(<Page />);
    const html = document.documentElement;
    const del = screen.getByTestId("monday-delete");
    const start = () => startPointing({ own: () => [], onPick: () => {}, onEnd: () => {} });
    // A second with no press on the page; each press kept starts it again.
    start();
    realClick(del, 1);
    expect(html.hasAttribute(SETTLING_ATTR)).toBe(true);
    vi.advanceTimersByTime(POINT_SETTLE_MS - 1);
    fireEvent.pointerDown(del);
    vi.advanceTimersByTime(POINT_SETTLE_MS - 1);
    fireEvent.pointerDown(del);
    expect(calls.del).toBe(0);
    vi.advanceTimersByTime(POINT_SETTLE_MS);
    expect(html.hasAttribute(SETTLING_ATTR)).toBe(false);
    fireEvent.pointerDown(del);
    expect(calls.del).toBe(1);
    // A press on the scrollbar around the page does not end it; a press
    // outside the page (the sidebar) does, and goes where it was going.
    start();
    realClick(del, 1);
    fireEvent.pointerDown(document.querySelector("main") as HTMLElement);
    fireEvent.pointerDown(del);
    expect(calls.del).toBe(1);
    fireEvent.pointerDown(screen.getByTestId("nav-watchers"));
    expect(html.hasAttribute(SETTLING_ATTR)).toBe(false);
    fireEvent.pointerDown(del);
    expect(calls.del).toBe(2);
    // stop(), as a test or the panel calls it.
    const stop = start();
    realClick(del, 1);
    stop();
    expect(html.hasAttribute(SETTLING_ATTR)).toBe(false);
    fireEvent.pointerDown(del);
    expect(calls.del).toBe(3);
    // The next pick takes over: when it ends, nothing is kept.
    start();
    realClick(del, 1);
    const next = start();
    expect(html.hasAttribute(SETTLING_ATTR)).toBe(false);
    next();
    fireEvent.pointerDown(del);
    expect(calls.del).toBe(4);
  });

  it("a frame inside the page takes no click while a pick runs or settles", async () => {
    const { readFileSync } = await import("node:fs");
    const css = readFileSync("app/globals.css", "utf8").replace(/\r\n/g, "\n");
    expect(css).toContain(
      `html[${POINTING_ATTR}] #main-content iframe,\nhtml[${SETTLING_ATTR}] #main-content iframe {\n  pointer-events: none !important;\n}`,
    );
  });
});

describe("the outline", () => {
  it("is cut to what the page shows: a row wider than its scrolling card stops at the card", async () => {
    openPanel();
    const card = screen.getByTestId("card-schedules");
    const row = screen.getByTestId("row-monday");
    card.style.overflowX = "auto";
    card.style.overflowY = "auto";
    // jsdom lays nothing out (its window is 1024 x 768): the boxes are given.
    let rowBox = [550, 280, 1270, 410];
    const spy = vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
      const [left, top, right, bottom] = this === card ? [540, 160, 1000, 520] : this === row ? rowBox : [0, 0, 0, 0];
      return { left, top, right, bottom, width: right - left, height: bottom - top, x: left, y: top, toJSON: () => ({}) } as DOMRect;
    });
    try {
      expect(shownRect(row)).toEqual({ left: 550, top: 280, right: 1000, bottom: 410 });
      await pressPoint();
      const box = () => document.querySelector("[data-testid='beside-point-box']") as HTMLElement;
      fireEvent.mouseOver(screen.getByTestId("monday-name"));
      expect(box().style.display).toBe("block");
      expect([box().style.left, box().style.top, box().style.width, box().style.height]).toEqual([
        "547px",
        "277px",
        "456px",
        "136px",
      ]);
      // Scrolled out of its card: none of it shows, so no outline.
      rowBox = [550, 600, 1270, 700];
      expect(shownRect(row)).toBeNull();
      fireEvent.mouseOver(screen.getByTestId("monday-name"));
      expect(box().style.display).toBe("none");
    } finally {
      spy.mockRestore();
      card.style.overflowX = "";
      card.style.overflowY = "";
    }
  });
});

describe("the ways a pick ends", () => {
  it("Esc cancels it and leaves the panel open", async () => {
    openPanel();
    await pressPoint();
    fireEvent.keyDown(screen.getByTestId("chat-beside-box"), { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("chat-beside-pointing")).toBeNull());
    expect(screen.getByTestId("chat-beside")).toBeInTheDocument();
    expect(screen.queryByTestId("chat-beside-pointed")).toBeNull();
    expect(document.documentElement.hasAttribute(POINTING_ATTR)).toBe(false);
    expect(document.querySelector("[data-testid='beside-point-box']")).toBeNull();
    // The line's own Cancel ends it the same way.
    await pressPoint();
    fireEvent.click(screen.getByTestId("chat-beside-point-cancel"));
    await waitFor(() => expect(screen.queryByTestId("chat-beside-pointing")).toBeNull());
    expect(document.documentElement.hasAttribute(POINTING_ATTR)).toBe(false);
  });

  it("a press it cannot take goes through and ends it", async () => {
    openPanel();
    await pressPoint();
    const nav = screen.getByTestId("nav-watchers");
    fireEvent.pointerDown(nav);
    fireEvent.mouseDown(nav);
    fireEvent.click(nav);
    expect(calls.nav).toBe(1);
    await waitFor(() => expect(screen.queryByTestId("chat-beside-pointing")).toBeNull());
    // A box being typed in is not taken either: the press goes to it.
    await pressPoint();
    fireEvent.pointerDown(screen.getByTestId("draft"));
    await waitFor(() => expect(screen.queryByTestId("chat-beside-pointing")).toBeNull());
    expect(screen.queryByTestId("chat-beside-pointed")).toBeNull();
  });

  it("the panel's own presses are its own: Point again stops, and the box takes typing", async () => {
    openPanel();
    await pressPoint();
    // A press into the panel's own box neither picks nor ends the pick.
    fireEvent.pointerDown(screen.getByTestId("chat-beside-box"));
    fireEvent.mouseDown(screen.getByTestId("chat-beside-box"));
    fireEvent.click(screen.getByTestId("chat-beside-box"));
    fireEvent.change(screen.getByTestId("chat-beside-box"), { target: { value: "typed while pointing" } });
    expect((screen.getByTestId("chat-beside-box") as HTMLTextAreaElement).value).toBe("typed while pointing");
    expect(screen.getByTestId("chat-beside-pointing")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("chat-beside-point"));
    await waitFor(() => expect(screen.queryByTestId("chat-beside-pointing")).toBeNull());
  });

  it("Enter on a focused control of a row points at the row, and the control does not run", async () => {
    openPanel();
    await pressPoint();
    const del = screen.getByTestId("monday-delete");
    del.focus();
    // Neither the key nor its release reaches the page (a browser presses a
    // focused button on Enter's keydown and on Space's keyup): both are
    // cancelled, and the Delete's own key handlers never run.
    const down = createEvent.keyDown(del, { key: "Enter" });
    fireEvent(del, down);
    expect(down.defaultPrevented).toBe(true);
    const up = createEvent.keyUp(del, { key: "Enter" });
    fireEvent(del, up);
    expect(up.defaultPrevented).toBe(true);
    expect(calls.del).toBe(0);
    await waitFor(() => expect(screen.getByTestId("chat-beside-pointed")).toHaveTextContent("Pointing at “Monday backup”"));
    // The question is next: the box has the focus.
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId("chat-beside-box")));
  });

  it("Space on a focused check box or list of a row points at the row; in a text box, keys pass", async () => {
    openPanel();
    await pressPoint();
    // A text box and a text area are typed in: their Space and Enter are the
    // user's, and the pick goes on.
    for (const box of [screen.getByLabelText("Note"), screen.getByLabelText("Why")]) {
      box.focus();
      for (const key of [" ", "Enter"]) {
        const typed = createEvent.keyDown(box, { key });
        fireEvent(box, typed);
        expect(typed.defaultPrevented).toBe(false);
        expect(screen.getByTestId("chat-beside-pointing")).toBeInTheDocument();
        expect(screen.queryByTestId("chat-beside-pointed")).toBeNull();
      }
    }
    // A check box and a list to choose from are pressed, not typed in.
    for (const el of [screen.getByTestId("monday-notify"), screen.getByLabelText("Repeat")]) {
      if (!screen.queryByTestId("chat-beside-pointing")) await pressPoint();
      el.focus();
      const down = createEvent.keyDown(el, { key: " " });
      fireEvent(el, down);
      expect(down.defaultPrevented).toBe(true);
      const up = createEvent.keyUp(el, { key: " " });
      fireEvent(el, up);
      expect(up.defaultPrevented).toBe(true);
      expect(calls.notify).toBe(0);
      await waitFor(() => expect(screen.getByTestId("chat-beside-pointed")).toHaveTextContent("Pointing at “Monday backup”"));
      fireEvent.click(screen.getByTestId("chat-beside-pointed-remove"));
    }
  });

  it("going to another page ends a pick still running, and drops what was pointed at", async () => {
    const view = openPanel();
    const goTo = (path: string) => {
      routerState.pathname = path;
      view.rerender(
        <>
          <Page />
          <RideAlong />
        </>,
      );
    };
    // A pick still running when the page changes (Ctrl K, or a link the
    // keyboard followed): it ends, and the new page has its clicks back.
    await pressPoint();
    goTo("/watchers");
    await waitFor(() => expect(screen.queryByTestId("chat-beside-pointing")).toBeNull());
    expect(document.documentElement.hasAttribute(POINTING_ATTR)).toBe(false);
    expect(outlineBox()).toBeNull();
    fireEvent.click(screen.getByTestId("monday-delete"));
    expect(calls.del).toBe(1);
    expect(screen.queryByTestId("chat-beside-pointed")).toBeNull();
    // What was pointed at on one page is dropped on the next.
    await pressPoint();
    fireEvent.click(screen.getByTestId("row-friday"));
    await waitFor(() => expect(screen.getByTestId("chat-beside-pointed")).toHaveTextContent("Friday prices"));
    goTo("/schedules");
    await waitFor(() => expect(screen.queryByTestId("chat-beside-pointed")).toBeNull());
    const body = await send("and this?");
    expect("pointed" in body).toBe(false);
  });

  it("sending a message ends a pick that picked nothing, by the button or by Enter", async () => {
    openPanel();
    for (const [words, bySend] of [
      ["what is on this page?", "button"],
      ["and the next one?", "Enter"],
    ] as const) {
      await pressPoint();
      const before = S.bodies.length;
      const box = screen.getByTestId("chat-beside-box");
      fireEvent.change(box, { target: { value: words } });
      // The send is the panel's own press: it goes through while pointing.
      if (bySend === "button") fireEvent.click(screen.getByTestId("chat-beside-send"));
      else fireEvent.keyDown(box, { key: "Enter" });
      await waitFor(() => expect(S.bodies.length).toBe(before + 1));
      expect("pointed" in S.bodies[before]).toBe(false);
      await waitFor(() => expect(screen.queryByTestId("chat-beside-pointing")).toBeNull());
      expect(document.documentElement.hasAttribute(POINTING_ATTR)).toBe(false);
      expect(outlineBox()).toBeNull();
      // The page has its clicks back: the row's Delete runs and picks nothing.
      const deleted = calls.del;
      fireEvent.click(screen.getByTestId("monday-delete"));
      expect(calls.del).toBe(deleted + 1);
      expect(screen.queryByTestId("chat-beside-pointed")).toBeNull();
      await waitFor(() => expect(screen.getAllByText("It could not find the folder.")).toHaveLength(S.bodies.length));
    }
    // Neither sent message names a thing it was about.
    expect(screen.queryByTestId("chat-beside-pointed-at")).toBeNull();
  });

  it("closing Chat beside ends a pick: the page has its clicks back", async () => {
    openPanel();
    await pressPoint();
    // The panel's own Close goes through while pointing.
    fireEvent.click(screen.getByTestId("chat-beside-close"));
    await waitFor(() => expect(screen.queryByTestId("chat-beside")).toBeNull());
    expect(screen.queryByTestId("chat-beside-point-bar")).toBeNull();
    expect(document.documentElement.hasAttribute(POINTING_ATTR)).toBe(false);
    expect(outlineBox()).toBeNull();
    fireEvent.click(screen.getByTestId("monday-delete"));
    expect(calls.del).toBe(1);
  });

  it("the chip's Remove drops it before the send", async () => {
    openPanel();
    await pressPoint();
    fireEvent.click(screen.getByTestId("row-friday"));
    fireEvent.click(await screen.findByTestId("chat-beside-pointed-remove"));
    expect(screen.queryByTestId("chat-beside-pointed")).toBeNull();
    const body = await send("what is on this page?");
    expect("pointed" in body).toBe(false);
  });

  it("a minute with no click gives the page its clicks back", () => {
    vi.useFakeTimers();
    window.history.pushState({}, "", "/schedules");
    render(<Page />);
    const ends: string[] = [];
    startPointing({ own: () => [], onPick: () => {}, onEnd: (why) => ends.push(why) });
    vi.advanceTimersByTime(POINT_TIMEOUT_MS - 1);
    expect(ends).toEqual([]);
    // Still picking: a press on the card goes to Iron Jarvis.
    fireEvent.mouseDown(screen.getByTestId("card-plain"));
    expect(calls.card).toBe(0);
    vi.advanceTimersByTime(1);
    expect(ends).toEqual(["timeout"]);
    expect(document.documentElement.hasAttribute(POINTING_ATTR)).toBe(false);
    fireEvent.mouseDown(screen.getByTestId("card-plain"));
    expect(calls.card).toBe(1);
  });
});

describe("on a phone", () => {
  it("the sheet steps aside while the user clicks; its bar has Cancel", async () => {
    openPanel();
    const aside = await screen.findByTestId("chat-beside");
    expect(aside.className).toMatch(/(^| )fixed inset-0 z-50 flex /);
    await pressPoint();
    expect(aside.className).toContain("hidden md:flex");
    expect(aside.className).not.toMatch(/(^| )flex /);
    const bar = screen.getByTestId("chat-beside-point-bar");
    expect(bar.className).toContain("md:hidden");
    expect(bar.className).toContain("fixed");
    expect(bar.hasAttribute("data-no-page-context")).toBe(true);
    // A tap on the bar's words, its icon or the bar itself is the panel's
    // own (a tap is a touch, a press, its release and a click): it goes
    // through untouched, picks nothing and does not end the pick.
    const parts = [bar.querySelector("span"), bar.querySelector("svg"), bar] as Element[];
    expect(parts[0]?.textContent).toBe(POINTING_WORDS);
    for (const part of parts) {
      fireEvent.touchStart(part);
      fireEvent.touchEnd(part);
      for (const make of [createEvent.pointerDown, createEvent.mouseDown, createEvent.pointerUp, createEvent.mouseUp]) {
        const press = make(part);
        fireEvent(part, press);
        expect(press.defaultPrevented).toBe(false);
      }
      fireEvent.click(part);
    }
    expect(screen.getByTestId("chat-beside-pointing")).toBeInTheDocument();
    expect(screen.getByTestId("chat-beside-point-bar")).toBe(bar);
    expect(document.documentElement.hasAttribute(POINTING_ATTR)).toBe(true);
    expect(screen.queryByTestId("chat-beside-pointed")).toBeNull();
    expect(aside.className).toContain("hidden md:flex");
    // The bar's Cancel is the panel's too: it is not swallowed as a pick.
    fireEvent.click(screen.getByTestId("chat-beside-point-bar-cancel"));
    await waitFor(() => expect(screen.queryByTestId("chat-beside-point-bar")).toBeNull());
    expect(aside.className).toMatch(/(^| )fixed inset-0 z-50 flex /);
  });
});

describe("the words", () => {
  it("a chip names the thing by its name, else its first words, cut", () => {
    expect(pointedLabel({ name: "Monday backup", text: "x", role: "row", tag: "tr" })).toBe("Monday backup");
    expect(pointedLabel({ name: "", text: "  Nightly   run failed ", role: "", tag: "p" })).toBe("Nightly run failed");
    const long = pointedLabel({ name: "n".repeat(200), text: "", role: "", tag: "" });
    expect(long.length).toBe(60);
    expect(long.endsWith("…")).toBe(true);
  });

  it("a kept chat shows what a message was about", async () => {
    window.localStorage.setItem("ij.beside.thread", "th_kept");
    H.threads.th_kept = {
      messages: [
        { role: "user", content: "why did this one fail?", pointedAt: "Monday backup" },
        { role: "assistant", content: "The folder was gone." },
      ],
    };
    openPanel();
    expect(await screen.findByTestId("chat-beside-pointed-at")).toHaveTextContent("Pointed at “Monday backup”");
  });
});

