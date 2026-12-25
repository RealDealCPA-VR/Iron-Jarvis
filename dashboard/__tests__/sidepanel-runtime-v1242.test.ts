/**
 * The browser sidebar, EXECUTED (v1.242.0, Ship 3 — reachability finding R4).
 *
 * `tests/test_browser_sidepanel_v1242.py` pins the panel's SOURCE, and says so in
 * its own docstring. Nothing in this repository ever ran `dist/sidepanel.js`. That
 * is the repo's named failure mode written into the one file that can least afford
 * it: the panel's whole job is to render frames, its script is the only script the
 * surface has, and a runtime break in it — a null element read at load, a rename
 * between the HTML and the bundle, a listener that never registers — ships GREEN
 * past every source pin there is. The user then clicks the toolbar icon and gets a
 * blank panel with the error in a console nobody is watching.
 *
 * So this file loads the BUILT add-on — `extensions/chrome/dist/sidepanel.html` and
 * the `dist/sidepanel.js` beside it — executes the real bundle in jsdom against
 * that real HTML with a stubbed `chrome`, drives the states the daemon actually
 * produces, and asserts what RENDERS.
 *
 * WHY THE BUILT FILES AND NOT THE SOURCES. `dist/` is what Chrome loads and what
 * the installer bundles. A test that transpiled `src/sidepanel/sidepanel.ts` itself
 * would prove the TypeScript is fine while the folder the user points Chrome at
 * carries a stale or missing bundle — which is exactly the failure
 * `scripts/build.mjs` exists to catch, from the other end.
 *
 * IT MUST NOT SKIP. `dist/` is gitignored, so it can be absent — and a test that
 * quietly skips when its subject is missing is a test that cannot fail. Absent
 * files are a FAILURE naming the one command that fixes it. CI builds the add-on
 * before this suite runs (`.github/workflows/tests.yml`, job `dashboard`;
 * `release.yml`, job `suite`), which is an ordering this file depends on.
 *
 * There is no JS test runner in `extensions/chrome` and there must not be one
 * (that add-on ships to a browser and is built by esbuild alone), so the harness
 * is the dashboard's: vitest, jsdom, already here.
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { waitFor } from "@testing-library/dom";
import { existsSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";

/** The BUILT add-on, relative to the dashboard package vitest runs in. */
const ADDON = resolve(process.cwd(), "..", "extensions", "chrome");
const PANEL_HTML = join(ADDON, "dist", "sidepanel.html");
const PANEL_JS = join(ADDON, "dist", "sidepanel.js");

/** The remedy, spelled out once: the runner must be told what to type. */
const BUILD_HINT =
  "the built browser add-on is missing. Run `node scripts/build.mjs` in " +
  "extensions/chrome (CI does this before the dashboard suite) — this test executes " +
  "dist/sidepanel.js and cannot be skipped, because a panel that no test ever ran is " +
  "a panel whose runtime breaks ship green.";

const absent = [PANEL_HTML, PANEL_JS].filter((p) => !existsSync(p));

/* -------------------------------------------------------------------------- */
/*  The chrome the panel talks to                                              */
/* -------------------------------------------------------------------------- */

type Message = Record<string, unknown>;

interface Harness {
  /** Every `chrome.runtime.sendMessage` the panel made, in order. */
  sent: Message[];
  /** What the worker answers a `{kind: "status"}` with. Mutate between drives. */
  status: Record<string, unknown>;
  /** What a `panel_action` gets back — `false` is "it never left the browser". */
  delivered: boolean;
  /** Push one `browser.panel_event` at the panel, the way the worker does. */
  emit: (event: string, payload?: Record<string, unknown>) => void;
  /** Tell the panel the status changed, the way `onStatusChange` does. */
  restatus: () => Promise<void>;
  /** v1.400.9: what the worker answers any other message kind (a pick). */
  answer?: (message: Message) => unknown;
}

/** A status frame with every field the panel reads, so no test invents a shape. */
function bridgeStatus(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    state: "offline",
    paired: false,
    hostPermission: false,
    access: "",
    lastError: "",
    pendingCommands: 0,
    ...over,
  };
}

function el(id: string): HTMLElement {
  const node = document.getElementById(id);
  if (!node) throw new Error(`the built panel has no #${id} — the HTML and the bundle disagree`);
  return node;
}

function transcript(): string {
  return el("transcript").textContent ?? "";
}

function turns(): HTMLElement[] {
  return Array.from(el("transcript").querySelectorAll<HTMLElement>("p.turn"));
}

/** Wait one animation frame so rAF-batched streaming delta writes flush (FE-P1-9). */
function nextFrame(): Promise<void> {
  return new Promise((resolve) => {
    if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => resolve());
    else setTimeout(resolve, 0);
  });
}

/**
 * Load the real HTML into this document, then EXECUTE the real bundle over it.
 *
 * The `<script src>` in the page is inert here (jsdom never runs a script inserted
 * through innerHTML), which is what makes the order controllable: the DOM is
 * complete before the bundle runs, exactly as it is in Chrome, and the bundle's
 * module-level `document.getElementById` calls find real nodes.
 */
/** `chrome.storage.local` as a test sees it: seed it before mounting, read it after. */
let seedStorage: Record<string, unknown> = {};

function mountPanel(over: Record<string, unknown> = {}): Harness {
  const html = readFileSync(PANEL_HTML, "utf8").replace(/\r\n/g, "\n");

  const head = /<head>([\s\S]*?)<\/head>/.exec(html);
  const bodyOpen = /<body([^>]*)>/.exec(html);
  if (!head || !bodyOpen) {
    throw new Error("dist/sidepanel.html is not the page this test knows how to mount");
  }
  const bodyInner = html.slice(
    (bodyOpen.index ?? 0) + bodyOpen[0].length,
    html.lastIndexOf("</body>"),
  );

  document.head.innerHTML = head[1];
  document.body.innerHTML = bodyInner;
  // The <body> ATTRIBUTES carry the panel's whole display state machine
  // (`data-turn`, `data-access`), and innerHTML cannot bring them, so they are
  // applied from the real page rather than assumed.
  for (const [, name, value] of bodyOpen[1].matchAll(/([\w-]+)="([^"]*)"/g)) {
    document.body.setAttribute(name, value);
  }

  const harness: Harness = {
    sent: [],
    status: bridgeStatus(over),
    delivered: true,
    emit: () => {},
    restatus: async () => {},
  };

  let listener: ((message: unknown) => void) | null = null;

  const chromeStub = {
    runtime: {
      id: "lgihfomaieifpnemakmpadmggjnoojmm",
      getManifest: () => JSON.parse(readFileSync(join(ADDON, "manifest.json"), "utf8")),
      sendMessage: async (message: Message) => {
        harness.sent.push(message);
        if (message["kind"] === "status") return harness.status;
        if (message["kind"] === "panel_action") return { sent: harness.delivered };
        const answered = harness.answer?.(message);
        return answered === undefined ? {} : answered;
      },
      onMessage: {
        addListener: (fn: (message: unknown) => void) => {
          listener = fn;
          // v1.272.0: reachable by a case that drives a non-panel message kind.
          (globalThis as unknown as { __ijListener?: (m: unknown) => void }).__ijListener = fn;
        },
      },
    },
    // v1.270.0: the switch and the model pick are remembered per browser.
    storage: {
      local: {
        get: async (key: string) => ({ [key]: seedStorage[key] }),
        set: async (items: Record<string, unknown>) => {
          Object.assign(seedStorage, items);
        },
        remove: async (key: string) => {
          delete seedStorage[key];
        },
      },
    },
  };
  (globalThis as unknown as { chrome: unknown }).chrome = chromeStub;

  // THE ONE THING jsdom DOES NOT HAVE that the panel uses. `Element.scrollTo` is
  // real in every browser the manifest supports (the floor is Chrome 120) and
  // unimplemented in jsdom, so it is filled in rather than worked around — the
  // panel keeps the transcript pinned to the newest line and that call is not a
  // defect to be edited out of the product for a test's convenience.
  const proto = Element.prototype as unknown as { scrollTo?: () => void };
  if (typeof proto.scrollTo !== "function") {
    proto.scrollTo = () => {};
  }

  // THE REAL BUNDLE, run as Chrome runs it: one IIFE against the globals above.
  const source = readFileSync(PANEL_JS, "utf8");
  new Function(source)();

  if (!listener) {
    throw new Error(
      "the panel registered no chrome.runtime.onMessage listener, so every frame the " +
        "daemon sends would be dropped and the panel would sit on 'Checking…' forever",
    );
  }
  harness.emit = (event, payload = {}) => {
    listener?.({ kind: "panel_event", event, payload });
  };
  harness.restatus = async () => {
    listener?.({ kind: "panel_status" });
    // The refresh is a round trip through the stub; wait for the paint it causes.
    await waitFor(() => expect(el("state-word").textContent).not.toBe(""));
  };
  return harness;
}

/** Mount, and wait for the first `refresh()` to have painted the header. */
async function panelReady(over: Record<string, unknown> = {}): Promise<Harness> {
  const h = mountPanel(over);
  await waitFor(() => expect(el("state-word").textContent).not.toBe("Checking…"));
  return h;
}

/** Drive one running turn, the only way the panel can be put in one: a frame. */
function startTurn(h: Harness, text = "Working on it"): void {
  h.emit("delta", { text });
}

/* -------------------------------------------------------------------------- */

if (absent.length) {
  describe("the built browser add-on", () => {
    it("must be built before this suite runs", () => {
      throw new Error(`${BUILD_HINT}\nmissing: ${absent.join(", ")}`);
    });
  });
} else {
  afterEach(() => {
    seedStorage = {};
    document.head.innerHTML = "";
    document.body.innerHTML = "";
    for (const name of Array.from(document.body.attributes).map((a) => a.name)) {
      document.body.removeAttribute(name);
    }
    delete (globalThis as unknown as { chrome?: unknown }).chrome;
  });

  /* ------------------------------------------------------------------------ */
  /*  It runs at all                                                          */
  /* ------------------------------------------------------------------------ */

  describe("the built panel runs (v1.242.0)", () => {
    it("executes, finds its own elements, and announces itself to the worker", async () => {
      const h = await panelReady();
      // `open` is posted at the end of the bundle. If any statement above it threw
      // — a null element, a missing import, a renamed id — this never arrives, and
      // that is the exact break no source pin in this repository can see.
      await waitFor(() =>
        expect(h.sent.some((m) => m["kind"] === "panel_action" && m["action"] === "open")).toBe(
          true,
        ),
      );
      expect(h.sent.some((m) => m["kind"] === "status")).toBe(true);
    });

    it("prints the version of the add-on the browser is actually running", async () => {
      await panelReady();
      const manifest = JSON.parse(readFileSync(join(ADDON, "manifest.json"), "utf8"));
      // R2. chrome://extensions showed 1.235.0 before and after an app update
      // because Chrome keeps the copy it loaded; this line is the only thing that
      // tells a user WHICH build answered them.
      expect(el("version").textContent).toBe(manifest.version);
      expect(el("version").textContent).not.toBe("");
    });
  });

  /* ------------------------------------------------------------------------ */
  /*  Not paired                                                              */
  /* ------------------------------------------------------------------------ */

  describe("a browser that is not paired", () => {
    it("says it is not connected and names no access mode it was not told", async () => {
      await panelReady();
      expect(el("state-word").textContent).toBe("Not connected");
      expect(el("note").textContent).toContain("Open Jarvis");
      expect(el("state").dataset.tone).toBe("off");
      // ABSENCE, NAMED. A blank where a mode belongs reads AS the mode.
      expect(el("access").textContent).toBe("Unknown — set in Jarvis");
      // v1.264.0: offline offers Connect. The bridge retries on its own, but its
      // backoff reaches 30 s and the user has usually just started the app; the
      // press runs `resume`, which resets the backoff and connects at once.
      expect((el("toggle") as HTMLButtonElement).hidden).toBe(false);
      expect(el("toggle").textContent).toBe("Connect");
    });

    it("shows the pairing wait, with the button that ends it", async () => {
      const h = await panelReady();
      h.status = bridgeStatus({ state: "pairing" });
      await h.restatus();
      await waitFor(() => expect(el("state-word").textContent).toBe("Waiting for Iron Jarvis"));
      const toggle = el("toggle") as HTMLButtonElement;
      expect(toggle.hidden).toBe(false);
      expect(toggle.textContent).toBe("Disconnect");
    });
  });

  /* ------------------------------------------------------------------------ */
  /*  Access                                                                  */
  /* ------------------------------------------------------------------------ */

  describe("browser access decides what the panel offers", () => {
    it("off: says it can run nothing, and offers no composer", async () => {
      await panelReady({ state: "connected", paired: true, hostPermission: true, access: "off" });
      await waitFor(() => expect(document.body.dataset.access).toBe("off"));
      expect(el("access").textContent).toBe("Off");
      const empty = el("empty").textContent ?? "";
      expect(empty).toContain("Browser access is off");
      expect(empty).toContain("can run nothing");
      // The composer is hidden by the page's own stylesheet, keyed on the SAME
      // attribute the header printed from — so the panel cannot offer a box whose
      // every message the daemon would refuse.
      expect(getComputedStyle(document.querySelector("footer") as Element).display).toBe("none");
    });

    it("read_only: names the mode and puts the composer back", async () => {
      await panelReady({
        state: "connected",
        paired: true,
        hostPermission: true,
        access: "read_only",
      });
      await waitFor(() => expect(el("access").textContent).toBe("Read only"));
      expect(document.body.dataset.access).toBe("read_only");
      expect(el("state-word").textContent).toBe("Connected");
      expect(getComputedStyle(document.querySelector("footer") as Element).display).not.toBe(
        "none",
      );
      // And the access-off explainer is gone, rather than sitting under a live
      // composer contradicting it.
      expect(getComputedStyle(el("empty")).display).toBe("none");
    });
  });

  /* ------------------------------------------------------------------------ */
  /*  A turn                                                                  */
  /* ------------------------------------------------------------------------ */

  describe("a turn, as the daemon narrates it", () => {
    it("streams one answer into one turn and switches the controls", async () => {
      const h = await panelReady({
        state: "connected",
        paired: true,
        hostPermission: true,
        access: "read_only",
      });
      h.emit("delta", { text: "Reading " });
      h.emit("delta", { text: "the page" });
      await nextFrame();
      expect(document.body.dataset.turn).toBe("running");
      // ONE node, appended to — not two turns for two deltas.
      const answers = turns().filter((t) => t.dataset["who"] === "jarvis");
      expect(answers).toHaveLength(1);
      expect(answers[0].textContent).toBe("Reading the page");
      // Send is out, Stop and Steer are in, and all three come off one attribute.
      expect(getComputedStyle(el("send")).display).toBe("none");
      expect(getComputedStyle(el("stop")).display).not.toBe("none");

      h.emit("done", {});
      expect(document.body.dataset.turn).toBe("idle");
      expect(getComputedStyle(el("stop")).display).toBe("none");
    });

    it("a tool step folds behind the Working line, and the next delta starts a new answer", async () => {
      const h = await panelReady({ state: "connected", access: "read_only", paired: true });
      h.emit("delta", { text: "First" });
      h.emit("tool", { name: "read_page", text: "Reading the page" });
      h.emit("delta", { text: "Second" });
      await nextFrame();
      const said = turns().map((t) => `${t.dataset["who"]}:${t.textContent}`);
      // v1.270.0: the step is not a bubble; it sits inside the folded block.
      expect(said).toEqual(["jarvis:First", "jarvis:Second"]);
      const block = el("transcript").querySelector("details.work") as HTMLDetailsElement | null;
      expect(block).not.toBeNull();
      expect(block?.open).toBe(false);
      expect(block?.querySelector("summary")?.textContent).toBe("Working · Reading the page");
      expect(block?.querySelectorAll(".step").length).toBe(1);
      // In DOM order: the first answer, the work, the second answer.
      const order = Array.from(el("transcript").children).map((n) => n.className);
      expect(order.indexOf("work")).toBeGreaterThan(order.indexOf("turn"));
      expect(order.lastIndexOf("turn")).toBeGreaterThan(order.indexOf("work"));
    });

    it("Stop promises only what a stop can do", async () => {
      const h = await panelReady({ state: "connected", access: "read_only", paired: true });
      startTurn(h);
      (el("stop") as HTMLButtonElement).click();
      // NOT flipped to idle on the press: a tool already running finishes, and the
      // daemon's `done` is what ends the turn.
      expect(document.body.dataset.turn).toBe("running");
      // Third fix plan (SB5): said only once the press has reached the
      // worker, never on the click alone.
      await waitFor(() =>
        expect(transcript()).toContain("The step already running will finish"),
      );
      await waitFor(() =>
        expect(h.sent.some((m) => m["action"] === "stop")).toBe(true),
      );
    });

    it("an error frame ends the turn and says so in the panel", async () => {
      const h = await panelReady({ state: "connected", access: "read_only", paired: true });
      startTurn(h);
      h.emit("error", { text: "Iron Jarvis could not reach that page." });
      expect(document.body.dataset.turn).toBe("idle");
      expect(transcript()).toContain("could not reach that page");
      // No technical text sent: nothing folded under it.
      expect(el("transcript").querySelector('details[data-kind="technical"]')).toBeNull();
    });

    it("v1.433.0: a reset takes back the answer being written; the next words start again", async () => {
      const h = await panelReady({ state: "connected", access: "read_only", paired: true });
      h.emit("delta", { text: "Bonjour, voici " });
      h.emit("delta", { text: "<tool_call>" });
      h.emit("reset", { reason: "language" });
      h.emit("delta", { text: "Hello, here it is." });
      await nextFrame();
      const said = turns().map((t) => `${t.dataset["who"]}:${t.textContent}`);
      expect(said).toEqual(["jarvis:Hello, here it is."]);
      expect(transcript()).not.toContain("Bonjour");
      expect(transcript()).not.toContain("does not understand");
      // A reset with nothing being written changes nothing — and is no error.
      h.emit("tool", { name: "browser_read_page", text: "Reading the page" });
      h.emit("reset", { reason: "failover" });
      h.emit("delta", { text: "Second." });
      await nextFrame();
      expect(turns().map((t) => t.textContent)).toEqual(["Hello, here it is.", "Second."]);
      expect(transcript()).not.toContain("does not understand");
    });

    it("v1.433.0: an error says it in plain words and folds the exact message under Details", async () => {
      const h = await panelReady({ state: "connected", access: "read_only", paired: true });
      startTurn(h);
      h.emit("error", {
        text: "Claude Code hit its usage limit. Try again after it resets.",
        technical: "ProviderError: 429 rate_limit_error",
      });
      expect(document.body.dataset.turn).toBe("idle");
      const lines = turns().filter((t) => t.dataset["who"] === "error").map((t) => t.textContent);
      expect(lines).toEqual(["Claude Code hit its usage limit. Try again after it resets."]);
      const fold = el("transcript").querySelector<HTMLDetailsElement>('details[data-kind="technical"]');
      expect(fold).not.toBeNull();
      expect(fold?.open).toBe(false);
      expect(fold?.querySelector("summary")?.textContent).toBe("Details");
      expect(fold?.querySelector(".technical")?.textContent).toBe("ProviderError: 429 rate_limit_error");
      // A new conversation empties it with the rest.
      (el("reset") as HTMLButtonElement).click();
      expect(el("transcript").querySelector('details[data-kind="technical"]')).toBeNull();
    });

    it("third plan SB8: an error that is not the reply's end is a line; the reply stays running", async () => {
      const h = await panelReady({ state: "connected", access: "read_only", paired: true });
      startTurn(h, "Looking at the page");
      // An answer that came too late, and a second Send refused while this
      // reply runs: the daemon marks both `ends: false`.
      h.emit("error", { text: "That request was already answered or has expired.", ends: false });
      h.emit("error", { text: "Iron Jarvis is still working on the last message. Stop it first.", ends: false });
      expect(document.body.dataset.turn).toBe("running");
      expect(getComputedStyle(el("stop")).display).not.toBe("none");
      const lines = turns().filter((t) => t.dataset["who"] === "error").map((t) => t.textContent);
      expect(lines).toEqual([
        "That request was already answered or has expired.",
        "Iron Jarvis is still working on the last message. Stop it first.",
      ]);
      // The reply's next words start a new answer under the line, not glued above it.
      h.emit("delta", { text: "Found it." });
      await nextFrame();
      const said = turns().map((t) => `${t.dataset["who"]}:${t.textContent}`);
      expect(said.at(-1)).toBe("jarvis:Found it.");
      expect(said.filter((s) => s.startsWith("jarvis:"))).toEqual([
        "jarvis:Looking at the page",
        "jarvis:Found it.",
      ]);
      // Only the reply's own end ends it.
      h.emit("done", {});
      expect(document.body.dataset.turn).toBe("idle");
    });

    it("third plan: a reply that ended on its error and then `done{failed}` is never called stopped", async () => {
      const h = await panelReady({ state: "connected", access: "read_only", paired: true });
      startTurn(h);
      h.emit("error", { text: "Iron Jarvis could not reach that page." });
      // The daemon's trailing end frame for a reply that ended on its error.
      h.emit("done", { reason: "failed", text: "" });
      expect(document.body.dataset.turn).toBe("idle");
      expect(transcript()).toContain("could not reach that page");
      expect(transcript()).not.toContain("Stopped.");
      // A reply that WAS stopped still says so.
      startTurn(h);
      h.emit("done", { reason: "stopped", text: "" });
      expect(transcript()).toContain("Stopped.");
    });

    it("third plan SB8: the reply's own error (unmarked) still ends the turn, and so does an older daemon's", async () => {
      const h = await panelReady({ state: "connected", access: "read_only", paired: true });
      startTurn(h);
      h.emit("error", { text: "Iron Jarvis could not reach that page." });
      expect(document.body.dataset.turn).toBe("idle");
      // A refused Send (the daemon sends it unmarked: that Send never started).
      startTurn(h);
      h.emit("error", { text: "Too many messages in a minute.", reason: "rate_limited" });
      expect(document.body.dataset.turn).toBe("idle");
      // An older daemon's withdrawn answer marks nothing and keeps the turn, as before.
      startTurn(h);
      h.emit("error", { text: "That card was withdrawn.", reason: "withdrawn" });
      expect(document.body.dataset.turn).toBe("running");
    });
  });

  /* ------------------------------------------------------------------------ */
  /*  An approval                                                             */
  /* ------------------------------------------------------------------------ */

  describe("an approval is rendered here and answered in the daemon", () => {
    it("appears only when asked, carries the daemon's words, and clears on the answer", async () => {
      const h = await panelReady({ state: "connected", access: "interactive", paired: true });
      // Nothing pending: the card is not sitting there with placeholder words.
      expect((el("approval") as HTMLElement).hidden).toBe(true);

      h.emit("approval", { id: "ask_7", text: "Jarvis wants to click Pay now." });
      expect((el("approval") as HTMLElement).hidden).toBe(false);
      expect(el("approval-text").textContent).toBe("Jarvis wants to click Pay now.");

      (el("approve") as HTMLButtonElement).click();
      // Third fix plan (SB5): hidden once the answer went out, not on the click.
      await waitFor(() => expect((el("approval") as HTMLElement).hidden).toBe(true));
      await waitFor(() => {
        const answer = h.sent.find((m) => m["action"] === "approve");
        expect(answer).toBeTruthy();
        expect((answer?.["params"] as Record<string, unknown>)["id"]).toBe("ask_7");
      });
    });

    it("a finished turn takes the card with it", async () => {
      const h = await panelReady({ state: "connected", access: "interactive", paired: true });
      h.emit("approval", { id: "ask_8", text: "Jarvis wants to submit this form." });
      expect((el("approval") as HTMLElement).hidden).toBe(false);
      h.emit("done", {});
      expect((el("approval") as HTMLElement).hidden).toBe(true);
    });
  });

  /* ------------------------------------------------------------------------ */
  /*  A steer                                                                 */
  /* ------------------------------------------------------------------------ */

  describe("one approval per tab (v1.266.0)", () => {
    it("Allow all page actions is ONE answer; the daemon turns the switch on (third plan SB6)", async () => {
      const h = await panelReady({ state: "connected", access: "interactive", paired: true });
      h.emit("approval", { id: "ask_9", text: "Jarvis wants to click Next." });
      expect((el("approval") as HTMLElement).hidden).toBe(false);

      (el("approve-always") as HTMLButtonElement).click();
      await waitFor(() => expect((el("approval") as HTMLElement).hidden).toBe(true));
      const answer = h.sent.find((m) => m["action"] === "approve");
      expect(answer).toBeTruthy();
      const params = (answer?.["params"] ?? {}) as Record<string, unknown>;
      expect(params["id"]).toBe("ask_9");
      // One answer that says "all": the daemon allows this call and turns the
      // switch on (and refuses it on a risk card). The panel no longer sends
      // the switch itself, so a refused answer cannot leave it on.
      expect(params["scope"]).toBe("all");
      expect(h.sent.some((m) => m["action"] === "auto_allow")).toBe(false);
    });

    it("a risk card offers Allow once and Deny only (third plan SB6, decision G18)", async () => {
      const h = await panelReady({ state: "connected", access: "interactive", paired: true });
      h.emit("approval", { id: "ask_r", text: "Jarvis wants to click Pay now.", floor: true });
      expect((el("approval") as HTMLElement).hidden).toBe(false);
      expect((el("approve-always") as HTMLElement).hidden).toBe(true);
      expect((el("approve") as HTMLElement).hidden).toBe(false);
      // An ordinary card after it shows all three again.
      h.emit("approval", { id: "ask_o", text: "Jarvis wants to click Next." });
      expect((el("approve-always") as HTMLElement).hidden).toBe(false);
    });

    it("a press that did not reach Iron Jarvis says so and keeps the card (third plan SB5)", async () => {
      const h = await panelReady({ state: "connected", access: "interactive", paired: true });
      h.emit("approval", { id: "ask_n", text: "Jarvis wants to click Next." });
      h.delivered = false; // the add-on's connection is down
      (el("approve") as HTMLButtonElement).click();
      await waitFor(() => expect(transcript()).toContain("did not reach Iron Jarvis"));
      // Not answered, so it stays to be answered once the browser is connected.
      expect((el("approval") as HTMLElement).hidden).toBe(false);
      h.delivered = true;
      (el("approve") as HTMLButtonElement).click();
      await waitFor(() => expect((el("approval") as HTMLElement).hidden).toBe(true));
    });

    it("Stop that did not reach Iron Jarvis never says it was requested (third plan SB5)", async () => {
      const h = await panelReady({ state: "connected", access: "read_only", paired: true });
      startTurn(h);
      h.delivered = false;
      (el("stop") as HTMLButtonElement).click();
      await waitFor(() => expect(transcript()).toContain("did not reach Iron Jarvis"));
      expect(transcript()).not.toContain("The step already running will finish");
    });

    it("the header says this tab is allowed only when the daemon says so", async () => {
      const h = await panelReady({ state: "connected", access: "interactive", paired: true });
      const line = el("tab-allowed") as HTMLElement;
      // Nothing claimed before the daemon has spoken.
      expect(line.hidden).toBe(true);
      h.emit("state", { running: false, tab_allowed: true });
      await waitFor(() => expect(line.hidden).toBe(false));
      // v1.267.0: a pill, with the sentence in its tooltip.
      expect(line.textContent).toContain("Tab allowed");
      expect(line.title).toContain("until it closes");
      // An older daemon sends no such key: that reads as NOT allowed, never as a
      // stale "allowed" left on screen.
      h.emit("state", { running: false });
      await waitFor(() => expect(line.hidden).toBe(true));
    });

    it("the mode explanation names the switch — in the pill's tooltip (v1.267.0, v1.270.0)", async () => {
      await panelReady({ state: "connected", access: "interactive", paired: true });
      await waitFor(() => expect(el("access").title).toContain("Auto-allow"));
      // And NOT as a paragraph: the minimal panel prints no instruction text.
      expect(document.getElementById("mode-hint")).toBeNull();
    });
  });

  describe("it remembers, it has one switch, the work is folded (v1.270.0)", () => {
    const READY = { state: "connected", access: "interactive", paired: true, hostPermission: true };

    it("a history frame paints the conversation into an empty transcript, once", async () => {
      const h = await panelReady(READY);
      h.emit("history", {
        turns: [
          { role: "user", text: "remember 41" },
          { role: "assistant", text: "Noted: 41." },
        ],
      });
      let said = turns().map((t) => `${t.dataset["who"]}:${t.textContent}`);
      expect(said).toEqual(["you:remember 41", "jarvis:Noted: 41."]);
      // The same frame again (a tab switch re-opens): nothing is painted twice.
      h.emit("history", {
        turns: [
          { role: "user", text: "remember 41" },
          { role: "assistant", text: "Noted: 41." },
        ],
      });
      said = turns().map((t) => `${t.dataset["who"]}:${t.textContent}`);
      expect(said).toEqual(["you:remember 41", "jarvis:Noted: 41."]);
    });

    it("v1.339.0: reopened mid-answer, the question and the answer so far come back and keep growing", async () => {
      const h = await panelReady(READY);
      h.emit("state", { running: true });
      h.emit("history", {
        turns: [
          { role: "user", text: "remember 41" },
          { role: "assistant", text: "Noted: 41." },
        ],
        live: { question: "what was the number?", answer: "It was " },
      });
      h.emit("delta", { text: "41." });
      await nextFrame();
      const said = turns().map((t) => `${t.dataset["who"]}:${t.textContent}`);
      // ONE answer bubble, under its question — not a bare "41." with no question.
      expect(said).toEqual([
        "you:remember 41",
        "jarvis:Noted: 41.",
        "you:what was the number?",
        "jarvis:It was 41.",
      ]);
    });

    it("v1.339.0: reopened before the first word, the question shows and the answer starts fresh", async () => {
      const h = await panelReady(READY);
      h.emit("history", { turns: [], live: { question: "summarise this page", answer: "" } });
      h.emit("delta", { text: "This page is about tax forms." });
      await nextFrame();
      const said = turns().map((t) => `${t.dataset["who"]}:${t.textContent}`);
      expect(said).toEqual(["you:summarise this page", "jarvis:This page is about tax forms."]);
    });

    it("the new-conversation button empties the transcript and posts reset", async () => {
      const h = await panelReady(READY);
      h.emit("history", { turns: [{ role: "user", text: "old" }, { role: "assistant", text: "older" }] });
      h.emit("tool", { name: "browser_click", text: "Clicking 'Go'…" });
      h.emit("done", {});
      expect(turns().length).toBe(2);
      (el("reset") as HTMLButtonElement).click();
      expect(turns().length).toBe(0);
      expect(el("transcript").querySelector("details.work")).toBeNull();
      await waitFor(() => expect(h.sent.some((m) => m["action"] === "reset")).toBe(true));
      // The daemon's answer to a reset is an empty history: still nothing painted.
      h.emit("history", { turns: [] });
      expect(turns().length).toBe(0);
    });

    it("the switch posts the opposite of what the header shows, and paints only from the daemon", async () => {
      const h = await panelReady(READY);
      const auto = el("auto");
      expect(auto.getAttribute("aria-checked")).toBe("false");
      auto.click();
      await waitFor(() => {
        const flip = h.sent.find((m) => m["action"] === "auto_allow");
        expect(flip).toBeTruthy();
        expect(((flip?.["params"] ?? {}) as Record<string, unknown>)["on"]).toBe(true);
      });
      // Not painted on the press: the daemon's `state` frame is the fact.
      expect(auto.getAttribute("aria-checked")).toBe("false");
      h.emit("state", { running: false, auto_allow: true, tab_allowed: true });
      expect(auto.getAttribute("aria-checked")).toBe("true");
      expect(document.body.dataset.auto).toBe("on");
      // A second press asks for off.
      auto.click();
      await waitFor(() => {
        const flips = h.sent.filter((m) => m["action"] === "auto_allow");
        expect(flips.length).toBe(2);
        expect(((flips[1]?.["params"] ?? {}) as Record<string, unknown>)["on"]).toBe(false);
      });
      // An older daemon sends no key: that reads as off, never as a stale on.
      h.emit("state", { running: false });
      expect(auto.getAttribute("aria-checked")).toBe("false");
    });

    it("the remembered setting rides the open", async () => {
      seedStorage = { "ij.panel.auto_allow": true };
      const h = await panelReady(READY);
      await waitFor(() => {
        const open = h.sent.find((m) => m["action"] === "open");
        expect(open).toBeTruthy();
        expect(((open?.["params"] ?? {}) as Record<string, unknown>)["auto_allow"]).toBe(true);
      });
      // The daemon confirms it; the next press asks for OFF and writes that back.
      h.emit("state", { running: false, auto_allow: true });
      expect(el("auto").getAttribute("aria-checked")).toBe("true");
      el("auto").click();
      await waitFor(() => expect(seedStorage["ij.panel.auto_allow"]).toBe(false));
    });

    it("a step's finish rewrites its own line, and the finished block shows the count", async () => {
      const h = await panelReady(READY);
      h.emit("tool", { name: "browser_click", text: "Clicking 'Next'…", status: "started", ok: null });
      h.emit("tool", { name: "browser_click", text: "Clicking 'Next' — done.", status: "finished", ok: true });
      h.emit("tool", { name: "browser_type", text: "Typing into 'Search'…", status: "started", ok: null });
      h.emit("tool", { name: "browser_type", text: "Could not type into 'Search'.", status: "finished", ok: false });
      const block = el("transcript").querySelector("details.work") as HTMLDetailsElement;
      const steps = Array.from(block.querySelectorAll<HTMLElement>(".step"));
      expect(steps.map((s) => s.textContent)).toEqual(["Clicking 'Next' — done.", "Could not type into 'Search'."]);
      expect(steps[1]?.dataset["ok"]).toBe("false");
      expect(block.dataset["live"]).toBe("true");
      h.emit("done", {});
      expect(block.dataset["live"]).toBe("false");
      // v1.353.0 (G53): the folded line counts the failure too (no time: this
      // panel did not send the turn, so it does not know when it started).
      expect(block.querySelector("summary")?.textContent).toBe("2 steps · 1 failed");
      expect(block.dataset["failed"]).toBe("1");
      // The next turn gets its own block.
      h.emit("tool", { name: "browser_scroll", text: "Scrolling…" });
      expect(el("transcript").querySelectorAll("details.work").length).toBe(2);
    });

    it("a route notice stays a visible line, never folded", async () => {
      const h = await panelReady(READY);
      h.emit("tool", { name: "route", text: "A different model answered this (failover)." });
      expect(turns().map((t) => t.dataset["who"])).toEqual(["tool"]);
      expect(transcript()).toContain("A different model answered");
      expect(el("transcript").querySelector("details.work")).toBeNull();
    });
  });

  describe("the model is the user's to pick (v1.267.0)", () => {
    const MODELS = {
      models: [
        { provider: "anthropic", model: "claude-sonnet-4-6", available: true },
        { provider: "ollama", model: "qwen3", name: "Qwen 3", available: false },
      ],
      default: { provider: "anthropic", model: "claude-sonnet-4-6" },
    };

    it("fills the select from the daemon's list, names the default, greys the unconnected", async () => {
      const h = await panelReady({ state: "connected", access: "interactive", paired: true, hostPermission: true });
      const select = el("model") as HTMLSelectElement;
      expect(select.options.length).toBe(1);
      h.emit("models", MODELS);
      await waitFor(() => expect(select.options.length).toBe(3));
      expect(select.options[0].value).toBe("");
      expect(select.options[0].textContent).toContain("Default");
      expect(select.options[0].textContent).toContain("claude-sonnet-4-6");
      expect(select.options[1].textContent).toBe("claude-sonnet-4-6 · anthropic");
      expect(select.options[2].textContent).toBe("Qwen 3 · ollama");
      expect(select.options[2].disabled).toBe(true);
      expect(select.value).toBe("");
    });

    it("a pick rides the next Send; Default sends no pick", async () => {
      const h = await panelReady({ state: "connected", access: "interactive", paired: true, hostPermission: true });
      const select = el("model") as HTMLSelectElement;
      h.emit("models", MODELS);
      await waitFor(() => expect(select.options.length).toBe(3));
      select.value = select.options[1].value;
      select.dispatchEvent(new Event("change"));

      (el("ask") as HTMLTextAreaElement).value = "hello";
      (el("send") as HTMLButtonElement).click();
      await waitFor(() => {
        const sent = h.sent.find((m) => m["action"] === "send");
        expect(sent).toBeTruthy();
        const params = (sent?.["params"] ?? {}) as Record<string, unknown>;
        expect(params["text"]).toBe("hello");
        expect(params["provider"]).toBe("anthropic");
        expect(params["model"]).toBe("claude-sonnet-4-6");
      });

      h.emit("done", {});
      select.value = "";
      select.dispatchEvent(new Event("change"));
      (el("ask") as HTMLTextAreaElement).value = "again";
      (el("send") as HTMLButtonElement).click();
      await waitFor(() => {
        const sends = h.sent.filter((m) => m["action"] === "send");
        expect(sends.length).toBe(2);
        const params = (sends[1]?.["params"] ?? {}) as Record<string, unknown>;
        expect(params["text"]).toBe("again");
        expect(params["provider"]).toBeUndefined();
        expect(params["model"]).toBeUndefined();
      });
    });
  });

  describe("the panel is quiet when opened (v1.267.0)", () => {
    it("prints no instruction paragraphs; the explanations are tooltips", async () => {
      await panelReady({ state: "connected", access: "interactive", paired: true, hostPermission: true });
      for (const gone of ["mode-hint", "running-hint", "keys-hint"]) {
        expect(document.getElementById(gone)).toBeNull();
      }
      expect(document.querySelector("h1")).toBeNull();
      expect((el("stop") as HTMLButtonElement).title).toContain("finishes");
      expect((el("ask") as HTMLTextAreaElement).title).toContain("Enter sends");
      await waitFor(() => expect(el("access").title).toContain("Interactive"));
      // The connected, idle header carries no note and no visible action.
      expect(el("note").textContent).toBe("");
      expect((el("toggle") as HTMLButtonElement).hidden).toBe(false); // Disconnect is real here
      expect(el("state-word").textContent).toBe("Connected");
    });
  });

  describe("one button, two jobs; dictation through the app (v1.269.0)", () => {
    const READY = { state: "connected", access: "interactive", paired: true, hostPermission: true };
    const MODELS_WITH_VOICE = {
      models: [{ provider: "anthropic", model: "claude-sonnet-4-6", available: true }],
      default: { provider: "anthropic", model: "claude-sonnet-4-6" },
      voice: { available: true, backend: "local", hint: "" },
    };

    it("is the microphone with nothing typed and the arrow once there are words", async () => {
      const h = await panelReady(READY);
      h.emit("models", MODELS_WITH_VOICE);
      const button = el("send") as HTMLButtonElement;
      await waitFor(() => expect(button.dataset.mode).toBe("mic"));
      expect(button.disabled).toBe(false);
      const ask = el("ask") as HTMLTextAreaElement;
      ask.value = "hello";
      ask.dispatchEvent(new Event("input"));
      await waitFor(() => expect(button.dataset.mode).toBe("send"));
      expect(button.title).toContain("Send");
      ask.value = "";
      ask.dispatchEvent(new Event("input"));
      await waitFor(() => expect(button.dataset.mode).toBe("mic"));
    });

    it("greys the microphone, with the app's hint, when no speech engine is set up", async () => {
      const h = await panelReady(READY);
      h.emit("models", { ...MODELS_WITH_VOICE, voice: { available: false, backend: null, hint: "Connect an OpenAI API key." } });
      const button = el("send") as HTMLButtonElement;
      await waitFor(() => expect(button.dataset.voiceOff).toBe("true"));
      expect(button.title).toContain("Connect an OpenAI API key");
      // Greyed, never disabled: a press still answers with the sentence.
      expect(button.disabled).toBe(false);
      // Words still turn it into a working arrow.
      const ask = el("ask") as HTMLTextAreaElement;
      ask.value = "typed anyway";
      ask.dispatchEvent(new Event("input"));
      await waitFor(() => expect(button.dataset.mode).toBe("send"));
      expect(button.dataset.voiceOff).toBe("false");
    });

    it("a press with words sends; a press with none asks for the microphone and names a refusal", async () => {
      const h = await panelReady(READY);
      h.emit("models", MODELS_WITH_VOICE);
      const ask = el("ask") as HTMLTextAreaElement;
      ask.value = "send this";
      (el("send") as HTMLButtonElement).click();
      await waitFor(() => expect(h.sent.some((m) => m["action"] === "send")).toBe(true));
      h.emit("done", {});
      // The microphone, refused by the browser: one sentence, no voice frame.
      Object.defineProperty(navigator, "mediaDevices", {
        configurable: true,
        value: { getUserMedia: () => Promise.reject(new DOMException("denied", "NotAllowedError")) },
      });
      ask.value = "";
      ask.dispatchEvent(new Event("input"));
      (el("send") as HTMLButtonElement).click();
      // v1.272.0: a side panel cannot show the prompt, so the panel asks the worker
      // for the microphone page and says so — never "blocked" with nowhere to allow.
      await waitFor(() => expect(transcript()).toContain("cannot ask inside this sidebar"));
      await waitFor(() => expect(h.sent.some((m) => m["kind"] === "request_microphone")).toBe(true));
      expect(h.sent.some((m) => m["action"] === "voice")).toBe(false);
      expect(transcript()).not.toContain("Microphone blocked");
    });

    it("says so when the microphone page reports the grant (v1.272.0)", async () => {
      const h = await panelReady(READY);
      h.emit("models", MODELS_WITH_VOICE);
      // The worker's broadcast after the page's button: the panel speaks where the
      // user will look next.
      const listener = (globalThis as unknown as { __ijListener?: (m: unknown) => void }).__ijListener;
      expect(typeof listener).toBe("function");
      listener?.({ kind: "mic_permission", granted: true });
      await waitFor(() => expect(transcript()).toContain("Microphone allowed"));
      listener?.({ kind: "mic_permission", granted: false });
      await waitFor(() => expect(transcript()).toContain("was not allowed"));
    });

    it("transcript frames write into the box and the final one hands it back as words", async () => {
      const h = await panelReady(READY);
      h.emit("models", MODELS_WITH_VOICE);
      const ask = el("ask") as HTMLTextAreaElement;
      const button = el("send") as HTMLButtonElement;
      // A dictation the daemon is streaming (the panel's own start is elsewhere).
      h.emit("transcript", { text: "", partial: "hello wor", final: false });
      await waitFor(() => expect(ask.value).toBe("hello wor"));
      h.emit("transcript", { text: "hello world", partial: "", final: false });
      await waitFor(() => expect(ask.value).toBe("hello world"));
      h.emit("transcript", { text: "hello world again", partial: "", final: true });
      await waitFor(() => expect(ask.value).toBe("hello world again"));
      await waitFor(() => expect(button.dataset.mode).toBe("send"));
      expect(document.body.dataset.voice).toBe("idle");
    });

    it("a voice error says what to do and does NOT end a turn that is running", async () => {
      const h = await panelReady(READY);
      const ask = el("ask") as HTMLTextAreaElement;
      ask.value = "kept";
      // A turn is streaming; a failed dictation beside it is not the turn's error.
      h.emit("delta", { text: "Working" });
      await waitFor(() => expect(document.body.dataset.turn).toBe("running"));
      h.emit("error", { text: "Voice is not set up in Iron Jarvis yet.", reason: "voice_unavailable" });
      await waitFor(() => expect(transcript()).toContain("Voice is not set up"));
      expect(ask.value).toBe("kept");
      expect(document.body.dataset.turn).toBe("running");
      expect(document.body.dataset.voice).toBe("idle");
    });

    it("the top is the mark; the model icon sits in the composer and names the pick", async () => {
      const h = await panelReady(READY);
      expect(document.querySelector("header select")).toBeNull();
      expect(document.querySelector("header .mark")).not.toBeNull();
      expect(el("state").querySelector(".dot")).not.toBeNull();
      const select = el("model") as HTMLSelectElement;
      expect(select.closest(".composer")).not.toBeNull();
      h.emit("models", MODELS_WITH_VOICE);
      await waitFor(() => expect(select.options.length).toBe(2));
      select.value = select.options[1].value;
      select.dispatchEvent(new Event("change"));
      await waitFor(() => expect(select.title).toContain("claude-sonnet-4-6"));
    });
  });

  describe("the site grant is one press away (v1.274.0)", () => {
    it("shows Grant site access only while connected without the grant, and it asks the worker", async () => {
      const h = await panelReady({ state: "connected", paired: true, hostPermission: false, access: "read_only" });
      const grant = el("grant") as HTMLButtonElement;
      await waitFor(() => expect(grant.hidden).toBe(false));
      expect(transcript()).not.toContain("Open Jarvis and press");
      grant.click();
      await waitFor(() => expect(h.sent.some((m) => m["kind"] === "request_host_permission")).toBe(true));
      // Granted: the button goes away.
      h.status = { ...h.status, hostPermission: true };
      await h.restatus();
      await waitFor(() => expect(grant.hidden).toBe(true));
    });

    it("is hidden while not connected", async () => {
      await panelReady({ state: "offline", paired: false, hostPermission: false });
      expect((el("grant") as HTMLButtonElement).hidden).toBe(true);
    });
  });

  describe("a steer note is pending until the daemon says it landed", () => {
    async function steering(): Promise<Harness> {
      const h = await panelReady({ state: "connected", access: "read_only", paired: true });
      startTurn(h);
      (el("ask") as HTMLTextAreaElement).value = "check the second tab instead";
      (el("steer") as HTMLButtonElement).click();
      return h;
    }

    it("says PENDING while it is pending", async () => {
      await steering();
      const note = turns().find((t) => t.dataset["who"] === "steer");
      expect(note?.textContent).toBe("Steer (pending): check the second tab instead");
      expect(note?.dataset["pending"]).toBe("true");
    });

    it("becomes a plain note once the turn takes it", async () => {
      const h = await steering();
      h.emit("steered", { id: "steer_1", text: "check the second tab instead" });
      const note = turns().find((t) => t.dataset["who"] === "steer");
      expect(note?.textContent).toBe("Steer: check the second tab instead");
      expect(note?.dataset["pending"]).toBe("false");
    });

    it("a turn that ended without taking it SAYS SO", async () => {
      // The whole reason the note was marked pending. A steer the turn never
      // consumed, left reading as delivered, is the panel claiming an effect the
      // daemon never had.
      const h = await steering();
      h.emit("done", {});
      const note = turns().find((t) => t.dataset["who"] === "steer");
      expect(note?.textContent).toBe(
        "Steer: check the second tab instead — not taken; the turn ended first",
      );
      expect(note?.dataset["pending"]).toBe("false");
      expect(document.body.dataset.turn).toBe("idle");
    });
  });

  /* ------------------------------------------------------------------------ */
  /*  Nothing left the browser                                                */
  /* ------------------------------------------------------------------------ */

  describe("a press that never left the browser is reported as such", () => {
    it("a question that did not reach the daemon does not sit there thinking", async () => {
      const h = await panelReady({ state: "connected", access: "read_only", paired: true });
      h.delivered = false;
      (el("ask") as HTMLTextAreaElement).value = "what is on this page?";
      (el("send") as HTMLButtonElement).click();
      await waitFor(() => expect(transcript()).toContain("did not reach Iron Jarvis"));
      // And the composer came back, rather than leaving the panel stuck mid-turn.
      expect(document.body.dataset.turn).toBe("idle");
    });

    it("a steer that did not reach the daemon is not left reading as pending", async () => {
      const h = await panelReady({ state: "connected", access: "read_only", paired: true });
      startTurn(h);
      h.delivered = false;
      (el("ask") as HTMLTextAreaElement).value = "stop at the summary";
      (el("steer") as HTMLButtonElement).click();
      await waitFor(() => {
        const note = turns().find((t) => t.dataset["who"] === "steer");
        expect(note?.dataset["pending"]).toBe("false");
        expect(note?.textContent).toContain("not sent; this browser is not connected");
      });
    });
  });

  /* ------------------------------------------------------------------------ */
  /*  Point at it (v1.400.9)                                                  */
  /* ------------------------------------------------------------------------ */

  describe("Point at it: the element the user clicked rides the next Send (v1.400.9)", () => {
    const PICKED = {
      role: "button",
      name: "Apply coupon",
      tag: "button",
      text: "Apply coupon",
      css: "#coupon-apply",
      unique_name: true,
      url: "https://shop.example/cart",
      title: "Your cart",
    };
    /** The worker's message, from the worker (no `sender.tab`) unless told otherwise. */
    const deliver = (message: Record<string, unknown>, sender: Record<string, unknown> = {}) =>
      (globalThis as unknown as { __ijListener: (m: unknown, s?: unknown) => void }).__ijListener(
        message,
        sender,
      );
    const sends = (h: Harness) =>
      h.sent.filter((m) => m["kind"] === "panel_action" && m["action"] === "send");

    async function pointing(): Promise<Harness> {
      const h = await panelReady({
        state: "connected",
        access: "interactive",
        paired: true,
        hostPermission: true,
      });
      h.answer = (m) => (m["kind"] === "pick_element" ? { started: true, tab_id: 42 } : undefined);
      return h;
    }

    it("the button starts a pick through the worker and the panel says it is picking", async () => {
      const h = await pointing();
      (el("point") as HTMLButtonElement).click();
      await waitFor(() => expect(document.body.dataset["picking"]).toBe("on"));
      expect(h.sent.some((m) => m["kind"] === "pick_element")).toBe(true);
      // A second press while picking stops the pick.
      (el("point") as HTMLButtonElement).click();
      await waitFor(() => expect(h.sent.some((m) => m["kind"] === "pick_cancel")).toBe(true));
      expect(document.body.dataset["picking"]).toBe("off");
    });

    it("the picked element shows as a chip, rides the next Send once, and is said on the bubble", async () => {
      const h = await pointing();
      (el("point") as HTMLButtonElement).click();
      await waitFor(() => expect(document.body.dataset["picking"]).toBe("on"));
      deliver({ kind: "pointed", tab_id: 42, element: PICKED });
      await waitFor(() => expect((el("pointed") as HTMLElement).hidden).toBe(false));
      expect(document.body.dataset["picking"]).toBe("off");
      expect(el("pointed-text").textContent).toBe("Pointing at button 'Apply coupon'");

      (el("ask") as HTMLTextAreaElement).value = "what does this do?";
      (el("send") as HTMLButtonElement).click();
      await waitFor(() => expect(sends(h)).toHaveLength(1));
      const params = sends(h)[0]["params"] as Record<string, unknown>;
      expect(params["text"]).toBe("what does this do?");
      expect(params["pointed"]).toEqual({ ...PICKED, tab_id: 42 });
      // The chip clears; the user's bubble keeps what was pointed at.
      expect((el("pointed") as HTMLElement).hidden).toBe(true);
      const you = turns().find((t) => t.dataset["who"] === "you");
      expect(you?.querySelector(".pointed-note")?.textContent).toBe(
        "Pointing at button 'Apply coupon'",
      );

      // The NEXT Send carries no pointer.
      h.emit("done", {});
      await waitFor(() => expect(document.body.dataset.turn).toBe("idle"));
      (el("ask") as HTMLTextAreaElement).value = "and now?";
      (el("send") as HTMLButtonElement).click();
      await waitFor(() => expect(sends(h)).toHaveLength(2));
      expect((sends(h)[1]["params"] as Record<string, unknown>)["pointed"]).toBeUndefined();
    });

    it("the close button forgets the point before it is sent", async () => {
      const h = await pointing();
      deliver({ kind: "pointed", tab_id: 42, element: PICKED });
      await waitFor(() => expect((el("pointed") as HTMLElement).hidden).toBe(false));
      (el("unpoint") as HTMLButtonElement).click();
      expect((el("pointed") as HTMLElement).hidden).toBe(true);
      (el("ask") as HTMLTextAreaElement).value = "hello";
      (el("send") as HTMLButtonElement).click();
      await waitFor(() => expect(sends(h)).toHaveLength(1));
      expect((sends(h)[0]["params"] as Record<string, unknown>)["pointed"]).toBeUndefined();
    });

    it("a pointed message a page's content script sent is ignored", async () => {
      await pointing();
      deliver({ kind: "pointed", tab_id: 42, element: PICKED }, { tab: { id: 42 } });
      await new Promise((r) => setTimeout(r, 30));
      expect((el("pointed") as HTMLElement).hidden).toBe(true);
    });

    it("a pick that cannot start says why, in words", async () => {
      const h = await pointing();
      h.answer = (m) =>
        m["kind"] === "pick_element" ? { started: false, code: "PERMISSION_DENIED" } : undefined;
      (el("point") as HTMLButtonElement).click();
      await waitFor(() => expect(transcript()).toContain("Pointing needs site access in this browser"));
      expect(document.body.dataset["picking"]).toBe("off");
    });

    it("a pick a page pop-up refused says so", async () => {
      const h = await pointing();
      h.answer = (m) =>
        m["kind"] === "pick_element" ? { started: false, code: "", reason: "popup" } : undefined;
      (el("point") as HTMLButtonElement).click();
      await waitFor(() => expect(transcript()).toContain("A pop-up on the page is in the way"));
      expect(document.body.dataset["picking"]).toBe("off");
    });

    it("Send ends a pick still running, so the page gets its clicks back", async () => {
      const h = await pointing();
      (el("point") as HTMLButtonElement).click();
      await waitFor(() => expect(document.body.dataset["picking"]).toBe("on"));
      (el("ask") as HTMLTextAreaElement).value = "go on";
      (el("send") as HTMLButtonElement).click();
      await waitFor(() => expect(h.sent.some((m) => m["kind"] === "pick_cancel")).toBe(true));
      expect(document.body.dataset["picking"]).toBe("off");
    });

    it("a Send that never left the browser keeps the element it pointed at", async () => {
      const h = await pointing();
      deliver({ kind: "pointed", tab_id: 42, element: PICKED });
      await waitFor(() => expect((el("pointed") as HTMLElement).hidden).toBe(false));
      h.delivered = false;
      (el("ask") as HTMLTextAreaElement).value = "what does this do?";
      (el("send") as HTMLButtonElement).click();
      await waitFor(() => expect(transcript()).toContain("did not reach Iron Jarvis"));
      expect((el("pointed") as HTMLElement).hidden).toBe(false);
      expect(el("pointed-text").textContent).toBe("Pointing at button 'Apply coupon'");
    });

    it("an ended pick (Esc, time out) turns the picking state off", async () => {
      await pointing();
      (el("point") as HTMLButtonElement).click();
      await waitFor(() => expect(document.body.dataset["picking"]).toBe("on"));
      deliver({ kind: "pick_ended", reason: "escape" });
      await waitFor(() => expect(document.body.dataset["picking"]).toBe("off"));
      expect((el("pointed") as HTMLElement).hidden).toBe(true);
    });
  });

  /* ------------------------------------------------------------------------ */
  /*  Skills (v1.454.0)                                                       */
  /* ------------------------------------------------------------------------ */

  describe("Skills: the / list picks one and it rides the next Send (v1.454.0)", () => {
    const SKILLS = [
      { name: "pii-redaction", description: "Find and black out personal details.", argument_hint: "" },
      { name: "primary-sources", description: "Trace every claim to where it came from.", argument_hint: "[topic]" },
      { name: "summary", description: "A short summary.", argument_hint: "" },
    ];
    const sends = (h: Harness) =>
      h.sent.filter((m) => m["kind"] === "panel_action" && m["action"] === "send");
    const ask = () => el("ask") as HTMLTextAreaElement;
    function type(text: string): void {
      ask().value = text;
      ask().dispatchEvent(new Event("input", { bubbles: true }));
    }
    function key(name: string): void {
      ask().dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true }));
    }
    const rows = () => Array.from(el("skills").querySelectorAll<HTMLElement>("li"));

    async function withSkills(): Promise<Harness> {
      const h = await panelReady({
        state: "connected",
        access: "interactive",
        paired: true,
        hostPermission: true,
      });
      h.emit("skills", { skills: SKILLS });
      return h;
    }

    it("typing / opens the list of the daemon's skills, filtered as you type", async () => {
      await withSkills();
      expect((el("skills") as HTMLElement).hidden).toBe(true);
      type("/");
      await waitFor(() => expect((el("skills") as HTMLElement).hidden).toBe(false));
      expect(rows().map((r) => r.dataset["skill"])).toEqual(["pii-redaction", "primary-sources", "summary"]);
      type("/pr");
      await waitFor(() => expect(rows().map((r) => r.dataset["skill"])).toEqual(["primary-sources"]));
      // The argument hint shows beside the name; the description under it.
      expect(rows()[0]?.textContent).toContain("/primary-sources [topic]");
      expect(rows()[0]?.textContent).toContain("Trace every claim");
      // A word with a space after it is not a skill query any more.
      type("/pr and more");
      await waitFor(() => expect((el("skills") as HTMLElement).hidden).toBe(true));
    });

    it("Enter picks the highlighted skill (never sends), and Send carries it once", async () => {
      const h = await withSkills();
      type("/pii");
      await waitFor(() => expect(rows()).toHaveLength(1));
      key("Enter");
      await waitFor(() => expect((el("skill") as HTMLElement).hidden).toBe(false));
      expect(el("skill-text").textContent).toBe("Skill: pii-redaction");
      expect(ask().value).toBe("");
      expect(sends(h)).toHaveLength(0);
      // A picked skill is something to send with the box empty: the arrow, not the mic.
      expect(el("send").dataset["mode"]).toBe("send");

      type("the form on this page");
      (el("send") as HTMLButtonElement).click();
      await waitFor(() => expect(sends(h)).toHaveLength(1));
      const params = sends(h)[0]["params"] as Record<string, unknown>;
      expect(params["text"]).toBe("the form on this page");
      expect(params["skill"]).toBe("pii-redaction");
      expect((el("skill") as HTMLElement).hidden).toBe(true);
      const you = turns().find((t) => t.dataset["who"] === "you");
      expect(you?.querySelector(".pointed-note")?.textContent).toBe("Skill: pii-redaction");

      // The NEXT Send carries no skill.
      h.emit("done", {});
      await waitFor(() => expect(document.body.dataset.turn).toBe("idle"));
      type("and now?");
      (el("send") as HTMLButtonElement).click();
      await waitFor(() => expect(sends(h)).toHaveLength(2));
      expect((sends(h)[1]["params"] as Record<string, unknown>)["skill"]).toBeUndefined();
    });

    it("arrows move in the list and Esc closes it without stopping anything", async () => {
      const h = await withSkills();
      type("/");
      await waitFor(() => expect(rows()).toHaveLength(3));
      key("ArrowDown");
      await waitFor(() => expect(rows()[1]?.getAttribute("aria-selected")).toBe("true"));
      key("Escape");
      await waitFor(() => expect((el("skills") as HTMLElement).hidden).toBe(true));
      expect(h.sent.some((m) => m["action"] === "stop")).toBe(false);
    });

    it("/<an exact skill name> words, then Enter, runs that skill on those words", async () => {
      const h = await withSkills();
      type("/summary this article");
      key("Enter");
      await waitFor(() => expect(sends(h)).toHaveLength(1));
      const params = sends(h)[0]["params"] as Record<string, unknown>;
      expect(params["skill"]).toBe("summary");
      expect(params["text"]).toBe("this article");
    });

    it("a /word that names no skill is plain text (a path, a typo)", async () => {
      const h = await withSkills();
      type("/etc/hosts what is this file");
      key("Enter");
      await waitFor(() => expect(sends(h)).toHaveLength(1));
      const params = sends(h)[0]["params"] as Record<string, unknown>;
      expect(params["skill"]).toBeUndefined();
      expect(params["text"]).toBe("/etc/hosts what is this file");
    });

    it("× forgets the picked skill", async () => {
      await withSkills();
      type("/sum");
      await waitFor(() => expect(rows()).toHaveLength(1));
      key("Tab");
      await waitFor(() => expect((el("skill") as HTMLElement).hidden).toBe(false));
      (el("unskill") as HTMLButtonElement).click();
      expect((el("skill") as HTMLElement).hidden).toBe(true);
      expect(el("send").dataset["mode"]).toBe("mic");
    });

    it("a skills frame of junk shows nothing and breaks nothing", async () => {
      const h = await panelReady({ state: "connected", access: "interactive", paired: true });
      h.emit("skills", { skills: [null, 3, { name: "" }, { description: "no name" }] });
      type("/");
      expect((el("skills") as HTMLElement).hidden).toBe(true);
      expect(transcript()).not.toContain("does not understand");
    });
  });
  describe("Record a task: Stop opens a review, Save sends it to the daemon (v1.458.0)", () => {
    const STEPS = [
      { kind: "navigate", url: "https://books.example.com/invoices", at: 1 },
      { kind: "click", at: 2, target: { role: "button", name: "New invoice", tag: "button", text: "", input_type: "", css: "", unique_name: true } },
      { kind: "type", at: 3, target: { role: "textbox", name: "Customer name", tag: "input", text: "", input_type: "text", css: "", unique_name: true } },
      { kind: "type", at: 4, sensitive: true, target: { role: "textbox", name: "Password", tag: "input", text: "", input_type: "password", css: "", unique_name: true } },
      { kind: "select", at: 5, target: { role: "combobox", name: "Terms", tag: "select", text: "", input_type: "select", css: "", unique_name: true } },
    ];
    const deliver = (message: Record<string, unknown>, sender: Record<string, unknown> = {}) =>
      (globalThis as unknown as { __ijListener: (m: unknown, s?: unknown) => void }).__ijListener(
        message,
        sender,
      );

    async function recordingPanel(stopAnswer: Record<string, unknown> = { found: true, steps: STEPS }): Promise<Harness> {
      const h = await panelReady({ state: "connected", access: "interactive", paired: true, hostPermission: true });
      h.answer = (m) => {
        if (m["kind"] === "record_start") return { started: true, tab_id: 7, count: 1 };
        if (m["kind"] === "record_stop") return stopAnswer;
        if (m["kind"] === "record_status") return { recording: false, ended: "", count: 0 };
        return undefined;
      };
      return h;
    }

    it("Record starts through the worker, the strip counts the steps, and Stop opens the review", async () => {
      const h = await recordingPanel();
      (el("record") as HTMLButtonElement).click();
      await waitFor(() => expect(document.body.dataset["recording"]).toBe("on"));
      expect(h.sent.some((m) => m["kind"] === "record_start")).toBe(true);
      expect((el("recording") as HTMLElement).hidden).toBe(false);
      // Progress counts only from the WORKER (no sender.tab), never a page.
      deliver({ kind: "record_progress", count: 4 }, { tab: { id: 7 } });
      expect(el("recording-text").textContent).not.toContain("4 steps");
      deliver({ kind: "record_progress", count: 4 });
      expect(el("recording-text").textContent).toContain("4 steps");
      (el("record-stop") as HTMLButtonElement).click();
      await waitFor(() => expect((el("review") as HTMLElement).hidden).toBe(false));
      expect(document.body.dataset["recording"]).toBe("off");
      const rows = Array.from(el("review-steps").querySelectorAll("li"));
      expect(rows.map((r) => r.querySelector(".review-words")?.textContent)).toEqual([
        "Go to books.example.com/invoices",
        "Click button 'New invoice'",
        "Type into textbox 'Customer name'",
        "You type into textbox 'Password' yourself",
        "Choose in combobox 'Terms'",
      ]);
      // A password row has no value to keep; the others ask each time by default.
      expect(rows[3]?.querySelector(".review-fixed")).toBeNull();
      expect((rows[2]?.querySelector(".review-ask input") as HTMLInputElement).value).toBe("customer_name");
    });

    it("Save sends the reviewed steps once; a deleted step is gone; a fixed text rides only its step", async () => {
      const h = await recordingPanel();
      (el("record") as HTMLButtonElement).click();
      await waitFor(() => expect(document.body.dataset["recording"]).toBe("on"));
      (el("record-stop") as HTMLButtonElement).click();
      await waitFor(() => expect((el("review") as HTMLElement).hidden).toBe(false));
      // Delete the click step.
      (el("review-steps").querySelectorAll(".review-remove")[1] as HTMLButtonElement).click();
      const terms = Array.from(el("review-steps").querySelectorAll("li"))[3] as HTMLElement;
      const fixed = terms.querySelector(".review-fixed") as HTMLInputElement;
      fixed.value = "Net 30";
      fixed.dispatchEvent(new Event("input"));
      (el("review-name") as HTMLInputElement).value = "Enter an invoice";
      (el("review-save") as HTMLButtonElement).click();
      await waitFor(() => expect(h.sent.some((m) => m["action"] === "record_save")).toBe(true));
      const save = h.sent.find((m) => m["action"] === "record_save") as Record<string, unknown>;
      const params = save["params"] as Record<string, unknown>;
      expect(params["name"]).toBe("Enter an invoice");
      const steps = params["steps"] as Record<string, unknown>[];
      expect(steps.map((s) => s["kind"])).toEqual(["navigate", "type", "type", "select"]);
      expect(steps[1]).toMatchObject({ placeholder: "customer_name" });
      expect(steps[1]).not.toHaveProperty("fixed");
      expect(steps[2]).toMatchObject({ sensitive: true });
      expect(steps[2]).not.toHaveProperty("placeholder");
      expect(steps[3]).toMatchObject({ placeholder: "terms", fixed: "Net 30" });
      // The daemon's answer closes the review and is said.
      h.emit("recorded", { ok: true, name: "Enter an invoice", text: "Saved the skill “Enter an invoice” (4 steps)." });
      await waitFor(() => expect((el("review") as HTMLElement).hidden).toBe(true));
      expect(transcript()).toContain("Saved the skill");
      expect(transcript()).not.toContain("does not understand");
    });

    it("a refused save keeps the review open and says why", async () => {
      const h = await recordingPanel();
      (el("record") as HTMLButtonElement).click();
      await waitFor(() => expect(document.body.dataset["recording"]).toBe("on"));
      (el("record-stop") as HTMLButtonElement).click();
      await waitFor(() => expect((el("review") as HTMLElement).hidden).toBe(false));
      (el("review-name") as HTMLInputElement).value = "Bad";
      (el("review-save") as HTMLButtonElement).click();
      await waitFor(() => expect(h.sent.some((m) => m["action"] === "record_save")).toBe(true));
      h.emit("recorded", { ok: false, text: "Step 2's words on the page look like instructions to an AI." });
      await waitFor(() => expect(el("review-note").textContent).toContain("Step 2"));
      expect((el("review") as HTMLElement).hidden).toBe(false);
    });

    it("a recording with no steps of its own opens no review", async () => {
      await recordingPanel({ found: true, steps: [STEPS[0]] });
      (el("record") as HTMLButtonElement).click();
      await waitFor(() => expect(document.body.dataset["recording"]).toBe("on"));
      (el("record-stop") as HTMLButtonElement).click();
      await waitFor(() => expect(transcript()).toContain("Nothing was recorded"));
      expect((el("review") as HTMLElement).hidden).toBe(true);
    });

    it("a refused start says why in the add-on's own words", async () => {
      const h = await recordingPanel();
      h.answer = (m) => (m["kind"] === "record_start" ? { started: false, code: "PERMISSION_DENIED" } : undefined);
      (el("record") as HTMLButtonElement).click();
      await waitFor(() => expect(transcript()).toContain("Recording needs site access"));
      expect(document.body.dataset["recording"]).toBe("off");
    });
  });

  /* ------------------------------------------------------------------------ */
  /*  Third plan, group 22: the sidebar's link (SB1, SB10, SB14, SB12)         */
  /* ------------------------------------------------------------------------ */

  describe("third plan group 22: a dropped link, a refused Send, the microphone (SB1, SB10, SB14, SB12)", () => {
    const READY = { state: "connected", access: "interactive", paired: true, hostPermission: true };

    function sendParams(h: Harness): Record<string, unknown> {
      const send = [...h.sent].reverse().find((m) => m["action"] === "send");
      return (send?.["params"] ?? {}) as Record<string, unknown>;
    }

    function said(): string[] {
      return turns().map((t) => `${t.dataset["who"]}:${t.textContent}`);
    }

    it("SB10: a Send Iron Jarvis refuses gives the words back and leaves no sent bubble", async () => {
      const h = await panelReady(READY);
      const ask = el("ask") as HTMLTextAreaElement;
      ask.value = "summarise this page";
      (el("send") as HTMLButtonElement).click();
      await waitFor(() => expect(h.sent.some((m) => m["action"] === "send")).toBe(true));
      expect(ask.value).toBe("");
      const window = sendParams(h)["window"];
      expect(typeof window).toBe("string");
      h.emit("error", {
        text: "Too many messages in a minute.",
        reason: "rate_limited",
        send_refused: true,
        window,
      });
      await waitFor(() => expect(ask.value).toBe("summarise this page"));
      expect(said().filter((s) => s.startsWith("you:"))).toEqual([]);
      expect(said()).toContain("error:Too many messages in a minute.");
      expect(document.body.dataset.turn).toBe("idle");
    });

    it("SB10: refused while another reply runs: words back, that reply keeps running", async () => {
      const h = await panelReady(READY);
      startTurn(h, "Reading the page");
      const ask = el("ask") as HTMLTextAreaElement;
      ask.value = "and the next one";
      (el("send") as HTMLButtonElement).click();
      await waitFor(() => expect(h.sent.some((m) => m["action"] === "send")).toBe(true));
      // Typed meanwhile: kept, after the words that come back.
      ask.value = "typed meanwhile";
      h.emit("error", {
        text: "Iron Jarvis is still working on the last message. Stop it first.",
        ends: false,
        send_refused: true,
        window: sendParams(h)["window"],
      });
      await waitFor(() => expect(ask.value).toBe("and the next one\ntyped meanwhile"));
      expect(said().filter((s) => s.startsWith("you:"))).toEqual([]);
      expect(document.body.dataset.turn).toBe("running");
    });

    it("SB10: another window's refused Send leaves this panel's bubble alone", async () => {
      const h = await panelReady(READY);
      const ask = el("ask") as HTMLTextAreaElement;
      ask.value = "mine";
      (el("send") as HTMLButtonElement).click();
      await waitFor(() => expect(h.sent.some((m) => m["action"] === "send")).toBe(true));
      h.emit("error", { text: "Too many messages in a minute.", send_refused: true, window: "w_other" });
      await waitFor(() => expect(transcript()).toContain("Too many messages"));
      expect(said()).toContain("you:mine");
      expect(ask.value).toBe("");
    });

    it("SB10: a Send that never left the browser keeps its words too", async () => {
      const h = await panelReady(READY);
      h.delivered = false;
      const ask = el("ask") as HTMLTextAreaElement;
      ask.value = "this one";
      (el("send") as HTMLButtonElement).click();
      await waitFor(() => expect(transcript()).toContain("did not reach Iron Jarvis"));
      expect(ask.value).toBe("this one");
      expect(said().filter((s) => s.startsWith("you:"))).toEqual([]);
    });

    it("SB14: a dictation Iron Jarvis ended releases the microphone and keeps what was typed", async () => {
      const h = await panelReady(READY);
      h.emit("models", {
        models: [],
        default: { provider: "", model: "" },
        voice: { available: true, backend: "local", hint: "" },
      });
      let stopped = 0;
      const track = { stop: () => { stopped += 1; } };
      Object.defineProperty(navigator, "mediaDevices", {
        configurable: true,
        value: { getUserMedia: () => Promise.resolve({ getTracks: () => [track] }) },
      });
      const g = globalThis as unknown as { AudioContext?: unknown };
      const had = g.AudioContext;
      g.AudioContext = class {
        sampleRate = 16000;
        destination = {};
        createMediaStreamSource() {
          return { connect: () => {} };
        }
        createScriptProcessor() {
          return { connect: () => {}, disconnect: () => {}, onaudioprocess: null };
        }
        close() {
          return Promise.resolve();
        }
      };
      try {
        const ask = el("ask") as HTMLTextAreaElement;
        ask.value = "";
        ask.dispatchEvent(new Event("input"));
        (el("send") as HTMLButtonElement).click();
        await waitFor(() => expect(document.body.dataset.voice).toBe("listening"));
        await waitFor(() =>
          expect(h.sent.some((m) => m["action"] === "voice" && (m["params"] as Record<string, unknown>)["op"] === "start")).toBe(true),
        );
        h.emit("transcript", { text: "", partial: "", final: false, listening: true });
        h.emit("transcript", { text: "", partial: "hello", final: false });
        await waitFor(() => expect(ask.value).toBe("hello"));
        // Typed while the microphone is still open.
        ask.value = "hello, and typed by hand";
        // Iron Jarvis ends it at its size limit.
        h.emit("transcript", { text: "hello world", partial: "", final: true, limit: true });
        await waitFor(() => expect(document.body.dataset.voice).toBe("idle"));
        expect(stopped).toBe(1);
        expect(ask.value).toBe("hello world, and typed by hand");
        expect(transcript()).toContain("longest a dictation can be");
      } finally {
        g.AudioContext = had;
      }
    });

    it("SB14: a final transcript never wipes text typed while it ran", async () => {
      const h = await panelReady(READY);
      const ask = el("ask") as HTMLTextAreaElement;
      h.emit("transcript", { text: "", partial: "first words", final: false });
      await waitFor(() => expect(ask.value).toBe("first words"));
      // Edited in place (not only typed after): kept as the person left it.
      ask.value = "Note: first words";
      h.emit("transcript", { text: "first words then more", partial: "", final: true });
      await waitFor(() => expect(ask.value).toBe("Note: first words then more"));
    });

    it("SB1: a panel opened while a reply waits on a card shows the reply, its words and the card", async () => {
      const h = await panelReady(READY);
      h.emit("state", { running: true, auto_allow: false });
      h.emit("history", {
        turns: [{ role: "user", text: "earlier" }, { role: "assistant", text: "Earlier answer." }],
        live: { question: "go to the next page", answer: "Part one." },
      });
      h.emit("approval", { id: "ask_live", text: "Iron Jarvis wants to click Next. Allow it?" });
      expect(document.body.dataset.turn).toBe("running");
      expect(said()).toEqual([
        "you:earlier",
        "jarvis:Earlier answer.",
        "you:go to the next page",
        "jarvis:Part one.",
      ]);
      expect((el("approval") as HTMLElement).hidden).toBe(false);
      // The rest of the answer extends the live one.
      h.emit("delta", { text: " Part two." });
      await nextFrame();
      expect(said().at(-1)).toBe("jarvis:Part one. Part two.");
    });

    it("SB1: when the add-on's connection comes back, the panel opens again to hear the truth", async () => {
      const h = await panelReady({ ...READY, state: "offline" });
      const opens = () => h.sent.filter((m) => m["action"] === "open").length;
      await waitFor(() => expect(el("state-word").textContent).toBe("Not connected"));
      await waitFor(() => expect(opens()).toBe(1));
      // The connection comes back (the worker's status change).
      h.status = bridgeStatus(READY);
      await h.restatus();
      await waitFor(() => expect(el("state-word").textContent).toBe("Connected"));
      await waitFor(() => expect(opens()).toBe(2));
    });

    it("SB12: the header says Local only when Iron Jarvis keeps new chats local", async () => {
      const h = await panelReady(READY);
      h.emit("state", { running: false, local_only: true });
      const pill = document.getElementById("local-only") as HTMLElement | null;
      expect(pill).not.toBeNull();
      expect(pill?.hidden).toBe(false);
      expect(pill?.textContent).toBe("Local only");
      expect(pill?.title).toContain("this PC or your own network");
      h.emit("state", { running: false });
      expect(pill?.hidden).toBe(true);
    });
  });
}
