// The service worker: the only place the add-on holds a socket.
//
// Everything the add-on does for Iron Jarvis happens here or is called from here.
// The side panel and the setup page hold no socket of their own and talk to this worker
// through `chrome.runtime.sendMessage`, for one reason: there is exactly one live
// connection per browser (D08), and a second socket opened by a popup would REPLACE
// the worker's, take the session, and then die when the popup closed — leaving the
// daemon's card connected to a page that no longer exists.
//
// MV3 lifetime is the thing to know before changing this file. A service worker is
// evicted when idle, so every piece of state below is rebuilt from
// `chrome.storage.local` on the next wake, and the file's top level does real work:
// `boot()` runs on load, which is also what `onStartup` and `onInstalled` amount to.
// State that only exists in a module-level variable is state that silently resets,
// so the pairing token and the user's suspend choice live in storage and nothing
// else needs to survive.
//
// Ship 3 registers all fourteen methods: Ship 1's three tab-metadata reads, Ship 2's
// `read_page`, `get_elements` and `screenshot`, and the eight that ACT —
// `activate_tab`, `scroll`, `create_tab`, `close_tab`, `click`, `type_text`,
// `press_key` and `navigate`. An unregistered method is still answered with
// EXTENSION_ERROR naming it, so a daemon built ahead of the add-on learns which half
// is missing instead of timing out.
//
// EVERY ACTING METHOD READS THE HOST GRANT FRESH, exactly as the reads do, and for a
// sharper reason: the user can revoke site access from chrome://extensions between
// two calls, and a cached `true` would send a click at a page the add-on may no
// longer touch — surfacing as Chrome's own wording instead of the remedy naming the
// button to press.
//
// Downloads are the third thing that is NOT in this file: `background/downloads.ts`
// owns what a completed download means — completion only, the origin tab across an
// MV3 eviction, and the absolute path Chromium reports — and is handed one emitter
// so it never learns that a socket exists.
//
// The one thing this file DOES do about downloads is plan 10.3's single agent-facing
// capability: the `click` handler below awaits `awaitDownload` and puts what comes
// back on `ClickResult.download`, so the path of a file a click produced rides the
// answer to that click. An event the model never sees is a path it cannot hand to
// `read_document`, which is the whole point of 10.3 — and this call site is the only
// place the capability exists. Nothing else in the add-on calls `awaitDownload`.
//
// Note where the page work is NOT: none of it is in this file. `read_page` and
// `get_elements` go through `tabs.runInPage`, which injects `content/index.ts` on
// demand and speaks to it; the screenshot is `tabs.captureVisible`, which must live in
// the worker because only an extension page may call `captureVisibleTab`. This file
// stays what it was — the socket, the directives, the events and the panel's
// messages — and the reason is MV3 lifetime: a worker that also held the DOM walk
// would be a worker that gets evicted in the middle of one.

import { focusOrOpen, sitePattern } from "./openpage";
import {
  DIRECTIVE_DISCONNECT,
  DIRECTIVE_REQUEST_HOST_PERMISSIONS,
  EVENT_ID_PREFIX,
  EVENT_NAVIGATION_COMPLETED,
  EVENT_TAB_ACTIVATED,
  EVENT_TAB_REMOVED,
  METHOD_ACTIVATE_TAB,
  METHOD_ACTIVE_TAB,
  METHOD_CLICK,
  METHOD_CLOSE_TAB,
  METHOD_CREATE_TAB,
  METHOD_GET_ELEMENTS,
  METHOD_LIST_TABS,
  METHOD_NAVIGATE,
  METHOD_PRESS_KEY,
  METHOD_READ_PAGE,
  METHOD_SCREENSHOT,
  METHOD_SCROLL,
  METHOD_STATUS,
  METHOD_TYPE_TEXT,
} from "../protocol";
import { BridgeError } from "../bridge/errors";
import { Dispatcher } from "../bridge/dispatch";
import { BridgeSocket, toggleAction, type BridgeStatus } from "../bridge/socket";
import { awaitDownload, watchDownloads } from "./downloads";
import { AgentGlow } from "./glow";
import { ActionPointer } from "./pointer";
import {
  hasHostPermission,
  MIC_PAGE,
  onHostPermissionChanged,
  openMicPage,
  openSetupPage,
  SETUP_PAGE,
} from "./hostperms";
import {
  activateTab,
  activeTab,
  captureVisible,
  clickInPage,
  closeTab,
  createTab,
  getElements,
  listTabs,
  navigate,
  pressKeyInPage,
  readPage,
  runInPage,
  scrollInPage,
  tabRow,
  typeTextInPage,
} from "./tabs";
import {
  PICK_CANCEL_OP,
  PICK_CANCELLED_KIND,
  PICK_OP,
  PICKED_KIND,
  RECORD_IDLE_KIND,
  RECORD_START_OP,
  RECORD_STOP_OP,
  RECORDED_STEP_KIND,
} from "../content/channel";
import {
  addPage,
  addStep,
  cleanStep,
  hideSign,
  inOrder,
  newRecording,
  pageUrl,
  readRecording,
  showSign,
  writeRecording,
} from "./recorder";

/** The dashboard page the side panel's Open Jarvis button goes to. */
// Loopback at run time; a developer BUILD may point this at another loopback port
// (IJ_ADDON_JARVIS_URL, refused by the build script unless loopback).
declare const __IJ_JARVIS_URL__: string;
const JARVIS_URL: string = __IJ_JARVIS_URL__;

/**
 * C2-25: focus an existing Iron Jarvis tab or open `JARVIS_URL` cleanly once
 * via `focusOrOpen`. Never spawns custom-protocol tabs via `chrome.tabs.create`
 * (which always resolves in Chromium even with no OS handler registered,
 * leaking blank tabs and making HTTP fallback dead code).
 */
export async function openJarvis(
  jarvisUrl: string = JARVIS_URL,
): Promise<{ tab_id: number | null; reused: boolean }> {
  return focusOrOpen(jarvisUrl, sitePattern(jarvisUrl));
}

/**
 * C22-A10: Allowlist and sanitize untrusted `PICKED_KIND` payloads from a page
 * content script before broadcasting to the sidebar. Keeps only the 9
 * `PickedElement` keys, enforces `http:`/`https:` on `url` (stripping query
 * and fragment via `pageUrl`), coerces types, and clamps string lengths.
 */
export function cleanPickedElement(raw: unknown): Record<string, unknown> | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return null;
  }
  const r = raw as Record<string, unknown>;
  const s = (k: string, limit: number): string =>
    typeof r[k] === "string" ? (r[k] as string).replace(/\s+/g, " ").trim().slice(0, limit) : "";
  return {
    url: pageUrl(s("url", 300)).slice(0, 300),
    title: s("title", 200),
    role: s("role", 40),
    name: s("name", 200),
    tag: s("tag", 30).toLowerCase(),
    input_type: s("input_type", 30).toLowerCase(),
    text: s("text", 300),
    css: s("css", 300),
    unique_name: r["unique_name"] === true,
  };
}

/** Messages the side panel and the setup page send this worker.
 *
 * `panel_action` is ONE variant rather than seven, and the `action` it carries is a
 * `PANEL_ACTION_*` constant from the generated protocol. A second vocabulary spelled
 * here would be a third place the panel's verbs are written — the drift the
 * generated protocol exists to make impossible.
 *
 * `panel_event` travels the other way: the worker broadcasts it and the panel page
 * listens. It is in this union because the panel's own listener reads the same
 * `kind` discriminant, and a message shape that only one side knows about is the
 * shape that gets renamed on one side.
 */
export type WorkerMessage =
  | { kind: "status" }
  | { kind: "open_jarvis" }
  | { kind: "toggle_connection" }
  | { kind: "request_host_permission" }
  | { kind: "host_permission_result"; granted: boolean }
  // v1.272.0: the panel asks for the microphone page; the page reports the grant;
  // the worker tells the panel.
  | { kind: "request_microphone" }
  | { kind: "mic_permission_result"; granted: boolean }
  | { kind: "mic_permission"; granted: boolean }
  | { kind: "panel_action"; action: string; params?: Record<string, unknown> }
  | { kind: "panel_event"; event: string; payload: Record<string, unknown> }
  | { kind: "panel_status" }
  // v1.400.9: "Point at it". The panel starts and cancels a pick; the page
  // reports the element (or the cancel); the worker tells the panel which tab
  // and which element, as `pointed`/`pick_ended`.
  | { kind: "pick_element"; windowId?: number }
  | { kind: "pick_cancel" }
  | { kind: "element_picked"; element: Record<string, unknown> }
  | { kind: "pick_cancelled"; reason?: string }
  | { kind: "pointed"; tab_id: number; element: Record<string, unknown> }
  | { kind: "pick_ended"; reason: string };

/** The tab a pick is running in, or `null` (v1.400.9). Only THAT tab's answer is
 * passed to the panel: a late answer from a tab whose pick was replaced is not
 * the element the user is pointing at now. */
let pickTab: number | null = null;

const manifest = chrome.runtime.getManifest();
const dispatcher = new Dispatcher();

// v1.273.0: THE GLOW. Every command that worked in a tab paints that tab's page;
// the sidebar's turn frames, a lost socket and a closed tab clear it (glow.ts).
const glow = new AgentGlow();
// v1.454.0: THE POINTER. Before a click or typing it moves to the element; after
// it, a ripple and a highlight where the action landed (pointer.ts).
const pointer = new ActionPointer(runInPage);
dispatcher.onResult = (method, result) => {
  void glow.afterCommand(method, result);
};

/** Monotonic within one worker lifetime, which is all an event id has to be. */
let eventSeq = 0;

/**
 * The last status this worker computed, so the side panel renders immediately.
 *
 * A panel that had to wait for a round trip would paint an empty header first and
 * then fill in, which reads as a broken add-on for the ~100ms it lasts.
 */
let lastStatus: BridgeStatus | null = null;

const socket = new BridgeSocket({
  dispatcher,
  hostPermission: hasHostPermission,
  onDirective: handleDirective,
  extensionId: chrome.runtime.id,
  extensionVersion: manifest.version,
  onStatusChange: (status) => {
    lastStatus = status;
    // The panel's header is the only connection readout there is now that the popup
    // is retired (D32), and it is a page that may be open while this changes.
    broadcast({ kind: "panel_status" });
    if (status.state !== "connected") {
      // An agent that lost its socket is operating nothing (v1.273.0).
      void glow.hideAll();
    }
  },
  onPanelEvent: (event, payload) => {
    broadcast({ kind: "panel_event", event, payload });
    // v1.273.0: the turn's own frames say when the glow may go.
    glow.notePanelEvent(event, payload);
  },
});

/**
 * Send one message to whatever add-on page is open, and ignore the common failure.
 *
 * `chrome.runtime.sendMessage` REJECTS when nothing is listening, which is the
 * normal case: the side panel is usually closed. An unhandled rejection in a service
 * worker is noise in the one console a reviewer reads, so it is swallowed here — and
 * only here, where the absence genuinely means nothing.
 */
/**
 * v1.400.9: the pick in `tabId` is over without a click (the tab closed or
 * started loading another page): forget it and tell the panel, so it does not
 * sit on "picking" for a page that is gone.
 */
function endPickIn(tabId: number, reason: string): void {
  if (pickTab === null || pickTab !== tabId) {
    return;
  }
  pickTab = null;
  broadcast({ kind: "pick_ended", reason });
}

// --- recording a task (v1.458.0) ---------------------------------------------

/** The recording tab moved to `href`: keep the page as a step. */
async function recordingPageChanged(tabId: number, href: string | undefined): Promise<void> {
  await inOrder(async () => {
    const rec = await readRecording();
    if (!rec || rec.tabId !== tabId || rec.ended) {
      return;
    }
    const next = addPage(rec, href, Date.now());
    if (next !== rec) {
      await writeRecording(next);
      broadcast({ kind: "record_progress", count: next.steps.length });
    }
  });
}

/** A new page loaded in the recording tab: its page reader records too, and shows the sign. */
async function resumeRecordingIn(tabId: number): Promise<void> {
  const rec = await readRecording();
  if (!rec || rec.tabId !== tabId || rec.ended) {
    return;
  }
  try {
    await runInPage(RECORD_START_OP, { tab_id: tabId }, await hasHostPermission());
  } catch {
    // A page closed to add-ons (a browser page): nothing is recorded there.
  }
  await showSign(tabId);
}

/** The recording ended by itself (the tab closed, nothing happened for a while). */
async function endRecording(tabId: number, reason: string): Promise<void> {
  await inOrder(async () => {
    const rec = await readRecording();
    if (!rec || rec.tabId !== tabId || rec.ended) {
      return;
    }
    await writeRecording({ ...rec, ended: reason });
    broadcast({ kind: "record_ended", reason, count: rec.steps.length });
  });
}

function broadcast(message: Record<string, unknown>): void {
  try {
    void chrome.runtime.sendMessage(message).catch(() => {});
  } catch {
    // Chrome throws synchronously during shutdown. There is nothing to report to.
  }
}

// The action click opens the SIDE PANEL. Chrome ignores this call while
// `action.default_popup` is set in the manifest, which is why the popup was retired
// rather than kept alongside (D32). Guarded because `chrome.sidePanel` does not
// exist before Chrome 114: the manifest floor is 120, but a worker that threw here
// would take the whole bridge down over a panel, so an older browser loses the panel
// and keeps everything else.
try {
  void chrome.sidePanel?.setPanelBehavior({ openPanelOnActionClick: true })?.catch(() => {});
} catch {
  // No side panel API in this browser. The bridge below is unaffected.
}

// v1.277.0: A KEY OPENS THE PANEL. The toolbar icon is the only way to open a
// side panel by hand, and a freshly loaded add-on is not even on the toolbar
// (it sits behind the puzzle-piece menu until pinned). The manifest's
// `commands` block suggests Alt+J; the browser's own shortcuts page
// (chrome://extensions/shortcuts, edge://extensions/shortcuts) lets the user
// change it or notice that another add-on already took it. A command IS a user
// gesture, which is what `sidePanel.open` requires. The panel opens in the
// window the key was pressed in; the command's `tab` names it, and the last
// focused window stands in when it does not.
const PANEL_COMMAND = "open-panel";

async function openPanelFromCommand(tab: chrome.tabs.Tab | undefined): Promise<void> {
  let windowId = tab?.windowId;
  if (windowId === undefined) {
    windowId = (await chrome.windows.getLastFocused()).id;
  }
  if (windowId === undefined) {
    return;
  }
  await chrome.sidePanel.open({ windowId });
}

try {
  chrome.commands?.onCommand.addListener((command, tab) => {
    if (command !== PANEL_COMMAND) {
      return;
    }
    void openPanelFromCommand(tab).catch(() => {
      // A window that closed between the press and the open. Nothing to report to.
    });
  });
} catch {
  // No commands API in this browser (or a manifest without the block). The
  // toolbar icon still opens the panel.
}

// --- the three tab-metadata read methods ------------------------------------

dispatcher.register(METHOD_STATUS, async () => {
  const hostPermission = await hasHostPermission();
  const focused = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  const all = await chrome.tabs.query({});
  const active = focused[0];
  return {
    connected: true,
    host_permission: hostPermission,
    extension_id: chrome.runtime.id,
    extension_version: manifest.version,
    tab_count: all.length,
    active_tab: active ? tabRow(active, hostPermission) : null,
  };
});

dispatcher.register(METHOD_LIST_TABS, async () => {
  // Tab metadata survives a missing grant on purpose (plan section 6): the ids and
  // window ids are real, and each row says `needs_host_permission` so the model
  // asks for the grant rather than reporting that the user has no tabs open.
  return listTabs(await hasHostPermission());
});

dispatcher.register(METHOD_ACTIVE_TAB, async () => {
  // Spread rather than returned directly: a `TabRow` is a named interface and so
  // carries no index signature, which the response frame's `result` needs. The
  // spread keeps every key and its type while making the shape assignable.
  return { ...(await activeTab(await hasHostPermission())) };
});

// --- the three page read methods --------------------------------------------

// The host grant is read fresh on every call, never cached in a module variable: the
// user can revoke it from chrome://extensions between two calls, and a cached `true`
// would send the page reader at a tab it may no longer read — which surfaces as
// Chrome's own wording instead of the remedy naming the button to press.

dispatcher.register(METHOD_READ_PAGE, async (params) => {
  return readPage(params, await hasHostPermission());
});

dispatcher.register(METHOD_GET_ELEMENTS, async (params) => {
  return getElements(params, await hasHostPermission());
});

dispatcher.register(METHOD_SCREENSHOT, async (params) => {
  return captureVisible(params, await hasHostPermission());
});

// --- the eight acting methods (Ship 3) --------------------------------------

// The four that change the BROWSER. Three of them report a title and a URL, so they
// refuse without the site grant rather than name a page they cannot read;
// `close_tab` reports neither and so needs no grant. That line is drawn in tabs.ts,
// beside the code it governs.

dispatcher.register(METHOD_ACTIVATE_TAB, async (params) => {
  return activateTab(params, await hasHostPermission());
});

dispatcher.register(METHOD_CREATE_TAB, async (params) => {
  return createTab(params, await hasHostPermission());
});

dispatcher.register(METHOD_CLOSE_TAB, async (params) => {
  return closeTab(params);
});

dispatcher.register(METHOD_NAVIGATE, async (params) => {
  return navigate(params, await hasHostPermission());
});

// The four that change a PAGE. Each is one line because `runInPage` already holds
// the gate, the unsupported-page refusal and the injection; the work itself is in
// `content/actions.ts`, inside the page, where the live node is.

dispatcher.register(METHOD_CLICK, async (params) => {
  const host = await hasHostPermission();
  // v1.454.0: the pointer moves to the element FIRST, and the click waits for it.
  // It never refuses and never changes the click: a target it cannot see is
  // drawn nothing for, and the click below answers exactly as before.
  await pointer.before(METHOD_CLICK, params, host);
  // BEFORE the click, not after: `awaitDownload` will only accept a completion
  // recorded at or after this moment, which is what stops a click that downloaded
  // nothing from claiming a file the user downloaded themselves earlier.
  const startedAt = Date.now();
  const result = await clickInPage(params, host);
  // The ripple where it landed — not awaited: the answer never waits for a drawing.
  void pointer.after(METHOD_CLICK, result, host);
  // Plan 10.3. `clickInPage` has already resolved the real tab, so the result's
  // `tab_id` attributes the download better than the caller's params could — a
  // click with no `tab_id` acts on the active tab, and `params` would say `null`.
  const tabId = typeof result["tab_id"] === "number" ? (result["tab_id"] as number) : null;
  const download = await awaitDownload(tabId, startedAt);
  if (download === null) {
    // By far the common case: the click pressed a button. The result is returned
    // unchanged, WITHOUT a `download` key — an absent key reads downstream as "no
    // file", where a null one would have to be special-cased in three places.
    return result;
  }
  return { ...result, download: download as unknown as Record<string, unknown> };
});

dispatcher.register(METHOD_TYPE_TEXT, async (params) => {
  const host = await hasHostPermission();
  // v1.454.0: as for a click — the pointer goes to the field, then the typing.
  await pointer.before(METHOD_TYPE_TEXT, params, host);
  const result = await typeTextInPage(params, host);
  void pointer.after(METHOD_TYPE_TEXT, result, host);
  return result;
});

dispatcher.register(METHOD_PRESS_KEY, async (params) => {
  return pressKeyInPage(params, await hasHostPermission());
});

dispatcher.register(METHOD_SCROLL, async (params) => {
  return scrollInPage(params, await hasHostPermission());
});

// --- directives -------------------------------------------------------------

/**
 * Handle one `browser.directive` from the daemon.
 *
 * `request_host_permissions` cannot grant anything by itself: the API needs a user
 * gesture (plan section 6, DEVIATION 1). So the honest result is `opened: true`
 * plus the grant's CURRENT state, never `granted: true` — a directive that claimed
 * a grant it merely asked for would make the card go green while every page read
 * still refused.
 */
async function handleDirective(
  action: string,
  _params: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  if (action === DIRECTIVE_REQUEST_HOST_PERMISSIONS) {
    const already = await hasHostPermission();
    if (already) {
      return { opened: false, granted: true };
    }
    const opened = await openSetupPage();
    return { opened: true, granted: false, tab_id: opened.tab_id };
  }
  if (action === DIRECTIVE_DISCONNECT) {
    // Suspend, not just close: the daemon asked this browser to stop, and a socket
    // that reconnected two seconds later through normal backoff would undo the
    // user's action with no trace of why.
    await socket.suspend();
    return { disconnecting: true };
  }
  throw new BridgeError("EXTENSION_ERROR", { detail: `unknown directive ${action || "(none)"}` });
}

// --- browser events ---------------------------------------------------------

chrome.tabs.onActivated.addListener((info) => {
  void (async () => {
    const hostPermission = await hasHostPermission();
    let title: string | null = null;
    let url: string | null = null;
    if (hostPermission) {
      try {
        const tab = await chrome.tabs.get(info.tabId);
        title = tab.title ?? "";
        url = tab.url ?? "";
      } catch {
        // The tab closed between the event and the lookup. Emitting the id alone is
        // still true and still useful; inventing a title would not be.
      }
    }
    eventSeq += 1;
    socket.emitEvent(`${EVENT_ID_PREFIX}${eventSeq}`, EVENT_TAB_ACTIVATED, {
      tab_id: info.tabId,
      title,
      url,
    });
  })();
});

chrome.tabs.onRemoved.addListener((tabId) => {
  glow.forget(tabId); // v1.273.0
  endPickIn(tabId, "tab closed"); // v1.400.9
  void endRecording(tabId, "tab closed"); // v1.458.0
  // THE TAB CLOSED (v1.266.0). The daemon ends that tab's approval grant — "one
  // approval per tab, for as long as the tab is open" is only true if the close
  // is reported — and drops its cached snapshot. No lookup: the tab is gone, and
  // the id is the whole fact.
  eventSeq += 1;
  socket.emitEvent(`${EVENT_ID_PREFIX}${eventSeq}`, EVENT_TAB_REMOVED, { tab_id: tabId });
});

chrome.tabs.onUpdated.addListener((tabId, change, tab) => {
  // v1.400.9: a page that starts loading took its picker with it.
  if (change.status === "loading") {
    endPickIn(tabId, "page changed");
  }
  // v1.458.0: the tab being recorded moved to another page (a step), and a
  // page that finished loading there records too.
  if (change.url !== undefined) {
    void recordingPageChanged(tabId, change.url);
  }
  if (change.status === "complete") {
    void recordingPageChanged(tabId, tab.url).then(() => resumeRecordingIn(tabId));
  }
  // SAME-TAB NAVIGATION. Without this the daemon only ever hears onActivated,
  // which fires when the user SWITCHES tabs — so following a link in the tab you
  // are already in left Jarvis asserting the previous page's title and URL in the
  // ambient block, and left a snapshot of the old document cached as current.
  // Both are wrong in the most confident possible way: specific, plausible, and
  // about the one page the user is actually looking at.
  //
  // `status === "complete"` is the settle signal: onUpdated also fires for
  // "loading", for favicon changes and for title changes, and emitting on those
  // would report a document that is still moving. A title-only update (a
  // single-page app rewriting document.title after the URL changed) still
  // arrives, because it lands after the load completed and carries the new title.
  if (change.status !== "complete" && change.title === undefined) {
    return;
  }
  void (async () => {
    // Only the tab the user is looking at. A background tab finishing its load is
    // true but not what the ambient block is about, and the daemon merges this
    // onto its active-tab cache — so reporting a background tab here would
    // overwrite the active one with a page the user cannot see.
    let active = false;
    try {
      const [current] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
      active = current?.id === tabId;
    } catch {
      // Query failed (no focused window). Say nothing rather than guess.
      return;
    }
    if (!active) {
      return;
    }
    const hostPermission = await hasHostPermission();
    eventSeq += 1;
    socket.emitEvent(`${EVENT_ID_PREFIX}${eventSeq}`, EVENT_NAVIGATION_COMPLETED, {
      tab_id: tabId,
      // Without the site grant Chrome hands back empty strings, and an empty
      // title reads to a model as "this page has no title" — a lie it repeats to
      // the user. null says "not known", which is the truth.
      title: hostPermission ? (change.title ?? tab.title ?? "") : null,
      url: hostPermission ? (tab.url ?? "") : null,
    });
  })();
});

watchDownloads((event, payload) => {
  // Downloads are reported through the SAME event frame as everything else (D22:
  // no second bus, and no second transport either). `downloads.ts` owns what a
  // completion means and never touches the socket; this closure owns the event id,
  // because `eventSeq` is this worker's counter and two owners would mint the same
  // id for two different events.
  //
  // The site grant is NOT consulted here, and that is deliberate rather than an
  // omission. A download is a fact about the user's own filesystem reported by
  // `chrome.downloads`, which the "downloads" permission alone covers; gating it on
  // host permissions would silence the one event that works without them, on a page
  // Iron Jarvis was never allowed to read in the first place.
  eventSeq += 1;
  socket.emitEvent(`${EVENT_ID_PREFIX}${eventSeq}`, event, payload);
});

onHostPermissionChanged(() => {
  // Tell the daemon at once. Without this the card keeps saying "no site access"
  // until some other frame happens to be sent, and the user who just pressed the
  // button concludes it failed and presses it again.
  void socket.announce();
});

// --- messages from the side panel and the setup page ------------------------

/** The side panel page, as manifest.json's `side_panel.default_path` names it. */
const SIDEPANEL_PAGE = "dist/sidepanel.html";

/**
 * Third review SB11: the kinds only one of the add-on's OWN pages sends, and which.
 *
 * This listener also hears the content script, which runs inside a web page beside
 * code the add-on cannot trust. Each kind here is answered only when it came from the
 * page named (`fromOwnPage`); anything else gets `{ refused: true }` and nothing runs.
 * The content script's own four kinds (`PICKED_KIND`, `PICK_CANCELLED_KIND`,
 * `RECORDED_STEP_KIND`, `RECORD_IDLE_KIND`) are not here: they come from a tab, and
 * each case below answers them only for the tab they belong to.
 */
const OWN_PAGE_FOR_KIND: ReadonlyMap<string, string> = new Map<string, string>([
  ["status", SIDEPANEL_PAGE],
  ["open_jarvis", SIDEPANEL_PAGE],
  ["toggle_connection", SIDEPANEL_PAGE],
  ["request_host_permission", SIDEPANEL_PAGE],
  ["request_microphone", SIDEPANEL_PAGE],
  ["panel_action", SIDEPANEL_PAGE],
  ["pick_element", SIDEPANEL_PAGE],
  ["pick_cancel", SIDEPANEL_PAGE],
  ["record_start", SIDEPANEL_PAGE],
  ["record_stop", SIDEPANEL_PAGE],
  ["record_status", SIDEPANEL_PAGE],
  ["mic_permission_result", MIC_PAGE],
  ["host_permission_result", SETUP_PAGE],
]);

/**
 * Whether `sender` is the add-on's own `page`. Every field read here is filled in by
 * the browser, not by the script that sent the message: a content script's message
 * carries the web page's address and its tab, whatever the page does.
 */
function fromOwnPage(sender: chrome.runtime.MessageSender, page: string): boolean {
  if (sender.id !== chrome.runtime.id) {
    return false;
  }
  // The ADDRESS decides. A content script's message carries the web page's address,
  // never a chrome-extension:// one, so this alone keeps a page script out. Whether
  // `sender.tab` is set is not read: the side panel is not a tab in Chrome, and a
  // browser that set it would otherwise have every press in the sidebar refused.
  const url = typeof sender.url === "string" ? sender.url : "";
  const want = chrome.runtime.getURL(page);
  return url === want || url.startsWith(`${want}?`) || url.startsWith(`${want}#`);
}

chrome.runtime.onMessage.addListener((message: WorkerMessage, sender, respond) => {
  // Read the discriminant into a plain string first. A message arrives from a page,
  // so it is untrusted input rather than a value TypeScript has already narrowed:
  // switching on the union directly leaves the default branch typed `never` and
  // there would be no way to report an unrecognised kind at all.
  const kind: string = (message as { kind?: string } | null)?.kind ?? "";
  const page = OWN_PAGE_FOR_KIND.get(kind);
  if (page !== undefined && !fromOwnPage(sender, page)) {
    // Answered at once so the sender's promise ends; nothing from it is logged.
    respond({ refused: true });
    return false;
  }
  void (async () => {
    switch (kind) {
      case "status":
        await ready;
        respond(lastStatus ?? socket.status());
        return;
      case "open_jarvis": {
        // C2-25: focus an existing Iron Jarvis tab or open the loopback
        // dashboard page once (v1.277.0) without leaking blank custom-scheme tabs.
        const opened = await focusOrOpen(JARVIS_URL, sitePattern(JARVIS_URL));
        respond({ opened: true, reused: opened.reused });
        return;
      }
      case "toggle_connection": {
        await ready;
        // One button, both directions, and the DIRECTION comes from the same
        // function that writes the button's word (`toggleAction`), so the press can
        // never do the opposite of what the label said. It used to switch on
        // `state === "suspended"` alone, which meant the "Reconnect" offered after
        // another browser took over actually SUSPENDED this one, and a press in the
        // merely-offline state persisted a suspend flag nobody asked for.
        const action = toggleAction(socket.status().state);
        if (action === "connect") {
          await socket.resume();
        } else if (action === "disconnect") {
          await socket.suspend();
        }
        // `"none"`: the bridge is offline and already retrying. Doing nothing is the
        // honest answer, and the panel shows no button in that state anyway.
        respond(socket.status());
        return;
      }
      case "request_host_permission":
        await openSetupPage();
        respond({ opened: true });
        return;
      case "request_microphone":
        // v1.272.0: A SIDE PANEL CANNOT SHOW THE MICROPHONE PROMPT. Chromium shows
        // it for a page in a tab and answers a side panel with NotAllowedError and
        // no prompt. So the panel asks here, this opens the add-on's microphone
        // page, and its one button asks inside a click — the site-access shape.
        await openMicPage();
        respond({ opened: true });
        return;
      case "mic_permission_result": {
        const granted = (message as { granted?: unknown }).granted === true;
        broadcast({ kind: "mic_permission", granted });
        respond({ noted: true });
        return;
      }
      case "panel_action": {
        await ready;
        // The panel asks; the DAEMON decides. Nothing here inspects the action, gates
        // it, or answers it locally: access mode, risk tier and the approval registry
        // all live on the other end of this socket, and a check written here would be
        // a second policy that can disagree with the real one.
        const body = message as { action?: string; params?: Record<string, unknown> };
        const sent = socket.sendPanel(String(body.action ?? ""), body.params ?? {});
        respond({ sent });
        return;
      }
      case "pick_element": {
        // v1.400.9: "Point at it" — in the tab the user is looking at in the
        // panel's own window. The page reader starts the picker and answers at
        // once; the element arrives later as `element_picked`.
        const windowId = (message as { windowId?: unknown }).windowId;
        try {
          const [tab] = await chrome.tabs.query(
            typeof windowId === "number"
              ? { active: true, windowId }
              : { active: true, lastFocusedWindow: true },
          );
          if (!tab || typeof tab.id !== "number") {
            throw new BridgeError("TAB_NOT_FOUND", { tab_id: "active" });
          }
          // One pick at a time across the browser: a pick still running in
          // another tab would keep catching that page's clicks for a minute,
          // and its result would be dropped (review fix).
          if (pickTab !== null && pickTab !== tab.id) {
            const old = pickTab;
            pickTab = null;
            try {
              await runInPage(PICK_CANCEL_OP, { tab_id: old }, await hasHostPermission());
            } catch {
              // That tab navigated or closed: its picker went with it.
            }
          }
          const answer = (await runInPage(PICK_OP, { tab_id: tab.id }, await hasHostPermission())) as
            | { started?: boolean; reason?: string }
            | null;
          if (answer && answer.started === false) {
            // The page refused, in its own words (a pop-up is in the way).
            respond({ started: false, code: "", reason: String(answer.reason ?? "") });
            return;
          }
          pickTab = tab.id;
          respond({ started: true, tab_id: tab.id });
        } catch (err) {
          respond({ started: false, code: err instanceof BridgeError ? err.code : "EXTENSION_ERROR" });
        }
        return;
      }
      case "pick_cancel": {
        const tabId = pickTab;
        pickTab = null;
        if (tabId !== null) {
          try {
            await runInPage(PICK_CANCEL_OP, { tab_id: tabId }, await hasHostPermission());
          } catch {
            // The tab navigated or closed: the picker went with it.
          }
        }
        respond({ cancelled: tabId !== null });
        return;
      }
      case PICKED_KIND: {
        // Only from the page a pick was started in, and only once.
        const from = sender.tab?.id;
        if (typeof from === "number" && from === pickTab) {
          pickTab = null;
          const cleaned = cleanPickedElement((message as { element?: unknown }).element);
          if (cleaned !== null) {
            broadcast({ kind: "pointed", tab_id: from, element: cleaned });
          }
        }
        respond({ noted: true });
        return;
      }
      case PICK_CANCELLED_KIND: {
        const from = sender.tab?.id;
        if (typeof from === "number" && from === pickTab) {
          pickTab = null;
          broadcast({ kind: "pick_ended", reason: String((message as { reason?: unknown }).reason ?? "") });
        }
        respond({ noted: true });
        return;
      }
      case "record_start": {
        // v1.458.0: record what the user does in the tab they are looking at.
        const windowId = (message as { windowId?: unknown }).windowId;
        try {
          const [tab] = await chrome.tabs.query(
            typeof windowId === "number"
              ? { active: true, windowId }
              : { active: true, lastFocusedWindow: true },
          );
          if (!tab || typeof tab.id !== "number") {
            throw new BridgeError("TAB_NOT_FOUND", { tab_id: "active" });
          }
          const running = await readRecording();
          if (running && !running.ended && running.tabId !== tab.id) {
            respond({ started: false, code: "BUSY" });
            return;
          }
          if (running && !running.ended && running.tabId === tab.id) {
            respond({ started: true, tab_id: tab.id, count: running.steps.length });
            return;
          }
          // A pick still running would swallow the first click.
          if (pickTab !== null) {
            const old = pickTab;
            pickTab = null;
            try {
              await runInPage(PICK_CANCEL_OP, { tab_id: old }, await hasHostPermission());
            } catch {
              // That tab navigated or closed.
            }
          }
          await runInPage(RECORD_START_OP, { tab_id: tab.id }, await hasHostPermission());
          const rec = newRecording(tab.id, tab.url, Date.now());
          await inOrder(() => writeRecording(rec));
          await showSign(tab.id);
          respond({ started: true, tab_id: tab.id, count: rec.steps.length });
        } catch (err) {
          respond({ started: false, code: err instanceof BridgeError ? err.code : "EXTENSION_ERROR" });
        }
        return;
      }
      case "record_stop": {
        const rec = await readRecording();
        if (!rec) {
          respond({ found: false, steps: [] });
          return;
        }
        if (!rec.ended) {
          try {
            // Typing not yet left is sent as a step first (the page reader's own flush).
            await runInPage(RECORD_STOP_OP, { tab_id: rec.tabId }, await hasHostPermission());
          } catch {
            // The tab navigated or closed: its page reader went with it.
          }
          // Let the steps that flush just sent reach the queue.
          await new Promise((resolve) => setTimeout(resolve, 200));
        }
        const final = await inOrder(async () => {
          const last = (await readRecording()) ?? rec;
          await writeRecording(null);
          return last;
        });
        await hideSign(final.tabId);
        respond({ found: true, steps: final.steps, dropped: final.dropped, ended: final.ended });
        return;
      }
      case "record_status": {
        const rec = await readRecording();
        respond({
          recording: Boolean(rec && !rec.ended),
          ended: rec?.ended ?? "",
          tab_id: rec?.tabId ?? null,
          count: rec?.steps.length ?? 0,
        });
        return;
      }
      case RECORDED_STEP_KIND: {
        // Only from the tab being recorded.
        const from = sender.tab?.id;
        const step = cleanStep((message as { step?: unknown }).step, Date.now());
        if (typeof from === "number" && step) {
          await inOrder(async () => {
            const rec = await readRecording();
            if (!rec || rec.tabId !== from || rec.ended) {
              return;
            }
            const next = addStep(rec, step);
            await writeRecording(next);
            broadcast({ kind: "record_progress", count: next.steps.length, dropped: next.dropped });
          });
        }
        respond({ noted: true });
        return;
      }
      case RECORD_IDLE_KIND: {
        const from = sender.tab?.id;
        if (typeof from === "number") {
          await endRecording(from, "idle");
        }
        respond({ noted: true });
        return;
      }
      case "host_permission_result":
        // The setup page reports the outcome of its own click. `announce()` re-reads
        // the grant from Chrome rather than trusting the message, because the page
        // and the browser can disagree — the user may revoke it from
        // chrome://extensions a second later.
        await socket.announce();
        respond(socket.status());
        return;
      default:
        respond({ error: `unknown message ${kind || "(none)"}` });
        return;
    }
  })();
  // `true` keeps the message channel open for the async `respond` above. Returning
  // nothing here makes every reply arrive after the port closed, and the panel then
  // renders its "could not reach the add-on" state forever.
  return true;
});

// --- boot -------------------------------------------------------------------

function boot(): Promise<void> {
  return socket.start().catch(() => {
    // Best effort: message handlers still answer if storage reads fail.
  });
}

// C7-C8: single shared startup promise awaited by `status`, `toggle_connection`,
// and `panel_action` so early MV3 wake messages never observe uninitialized
// offline/unpaired defaults before storage is loaded.
export const ready: Promise<void> = boot();

chrome.runtime.onStartup.addListener(() => {
  void boot();
});
chrome.runtime.onInstalled.addListener(() => {
  void boot();
});
