/**
 * Cycle 22 Track 22D (`doer-c22-ux`): Comprehensive Falsifiable Dashboard UX
 * and Client-Security Regression Suite (`v1.828.0` -> `v1.829.0`).
 *
 * Covers ALL 15 empirically reproduced findings (`C22-D1`..`C22-D15`) against
 * real React 19 components, real `lib/api.ts` over stubbed `fetch`, real
 * `EventsProvider` / `useEvents` over stubbed `WebSocket`, and genuine
 * pre-passive-effect (`useLayoutEffect`), ABA, rejection+retry, and unmount
 * suppression probes:
 *   1.  C22-D1  (P0): `DraftCard.cleanHtml` strips bearer tokens, loopback/daemon
 *       media elements, active/chrome tags, and `on*` handlers while keeping mail HTML.
 *   2.  C22-D2  (P0): `DocPreview` injects strict CSP meta, strips meta-refresh/base,
 *       preserves inline styles & data-URI images, and adds `referrerPolicy="no-referrer"`.
 *   3.  C22-D3  (P0): `DirectoryPage`, `TemplatesPage`, and `PluginsList` validate
 *       `<Link href>` via `safeInternalHref`.
 *   4.  C22-D4  (P0): All 10 internal-link decoders reject `//`, `/\`, and control
 *       chars via `safeInternalHref` while preserving valid `/...` paths.
 *   5.  C22-D5  (P0): `Markdown` & `MediaLightbox` tighten `isTrustedMediaUrl`,
 *       validate untrusted media via `safeExternalUrl`, and add `referrerPolicy`.
 *   6.  C22-D6  (P0): `useEvents` (`EventsHub`) and `useDictation` safely ignore
 *       valid JSON `"null"` and non-object WebSocket frames.
 *   7.  C22-D7  (P1): `PaneHost.connect()` catches `openSocket` throws and enters
 *       retry/closed recovery; `onmessage` ignores non-ArrayBuffer frames (`Blob`).
 *   8.  C22-D8  (P1): `ProjectApprovals` `A -> B -> A` ABA isolation &
 *       `CodingRecordPanel.NightlyTestSwitch` pre-passive-effect, rejection+retry,
 *       `role="alert"`, and unmount suppression.
 *   9.  C22-D9  (P1): `SpeechModelCard` stale-poll discard & post-unmount rejection
 *       suppression + `ModelLibrary.ModelRow` ABA/unmount guards.
 *  10.  C22-D10 (P1): React 19 passive mount-effect preservation across all 5 editors
 *       (`BrowserPreview`, `WaitFields`, `RawJsonDisclosure`, `ContextWindowsEditor`,
 *       `SettingRow`) plus genuine post-mount external prop resets.
 *  11.  C22-D11 (P1): `MultiHarnessTeamModal` post-unmount `onRunChange` suppression
 *       and close/reopen + session-switch `actingRef` lock release & stale settlement discard.
 *  12.  C22-D12 (P1): `DayRewind` cross-day lock release, spurious reload prevention,
 *       `Day A -> Day B -> Day A` ABA isolation, and rejection+retry.
 *  13.  C22-D13 (P1): `WorkflowDraftCard` (`waiting_json: "null"` + `submitAnswer` ABA),
 *       `NotificationsPage` (`channels: {}` + post-unmount mutations), and
 *       `TemplatesPage` (`templates: {}` + post-unmount mutations).
 *  14.  C22-D14 (P1): `RestHookups` (`required_secrets: null`, non-object config
 *       rejection, `type="button"`, unmount guard) and `SuggestedSkills` (`proposals: {}`
 *       + post-unmount `onRefresh`/`onSkillsChanged` suppression).
 *  15.  C22-D15 (P1): `SchedulesPage` (`payload_json: "null"` + post-unmount mutations),
 *       `BackgroundLayer` (post-unmount `getBattery` listener leak + `listBackgrounds` race),
 *       and `DocCanvas` (`recheckWord` cross-doc/ABA clobber).
 */
import React, { useLayoutEffect, useRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
  within,
} from "@testing-library/react";

/* ---- hoisted mocks (Next.js router/link, framer-motion, leaf chrome only) ---- */

const navState = vi.hoisted(() => ({
  pathname: "/chat",
  search: "",
  push: vi.fn(),
  replace: vi.fn(),
  back: vi.fn(),
}));

const daemonState = vi.hoisted(() => ({
  health: null as Record<string, unknown> | null,
  online: true,
  checking: false,
  starting: false,
  unauthorized: false,
  requestError: null as string | null,
  connected: true,
  provided: true,
  refresh: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: navState.push,
    replace: navState.replace,
    back: navState.back,
  }),
  usePathname: () => navState.pathname,
  useSearchParams: () => new URLSearchParams(navState.search),
  useParams: () => ({}),
}));

vi.mock("next/link", () => ({
  default: ({
    href,
    children,
    ...rest
  }: {
    href: string;
    children?: React.ReactNode;
    [k: string]: unknown;
  }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

vi.mock("framer-motion", async () => {
  const actual = await vi.importActual<typeof import("framer-motion")>("framer-motion");
  const MOTION_ONLY = new Set([
    "initial",
    "animate",
    "exit",
    "transition",
    "variants",
    "layout",
    "layoutId",
    "whileHover",
    "whileTap",
  ]);
  const cache = new Map<string, React.ForwardRefExoticComponent<Record<string, unknown>>>();
  const makeTag = (tag: string) => {
    const existing = cache.get(tag);
    if (existing) return existing;
    const Comp = React.forwardRef<HTMLElement, Record<string, unknown>>(
      ({ children, ...rest }, ref) => {
        const clean: Record<string, unknown> = {};
        for (const [k, v] of Object.entries(rest)) {
          if (!MOTION_ONLY.has(k)) clean[k] = v;
        }
        return React.createElement(tag, { ...clean, ref }, children as React.ReactNode);
      },
    );
    cache.set(tag, Comp);
    return Comp;
  };
  const motionProxy = new Proxy({} as Record<string, unknown>, {
    get: (_t, key) => makeTag(String(key)),
  });
  return {
    ...actual,
    AnimatePresence: ({ children }: { children?: React.ReactNode }) => <>{children}</>,
    m: motionProxy,
    motion: motionProxy,
  };
});

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => daemonState,
}));

vi.mock("@/components/FilePickerModal", () => ({
  FilePickerModal: () => null,
}));

vi.mock("@/components/Modal", async (orig) => {
  const real = await orig<typeof import("@/components/Modal")>();
  return {
    ...real,
    Modal: (props: Parameters<typeof real.Modal>[0]) => (
      <div role="dialog" aria-label={props.label} data-testid={props.testId}>
        {props.children}
      </div>
    ),
  };
});

/* ---- real modules under test ---- */

import { post, setIjToken } from "@/lib/api";
import { EventsProvider, useEvents } from "@/lib/useEvents";
import { useDictation } from "@/lib/useDictation";
import { cleanHtml } from "@/components/chat/DraftCard";
import { DocPreview } from "@/components/chat/DocPreview";
import DirectoryPage from "@/components/settings/pages/DirectoryPage";
import TemplatesPage from "@/app/templates/page";
import { PluginsList } from "@/components/plugins/PluginsList";
import { NotificationBell } from "@/components/NotificationBell";
import { decodeLibrary } from "@/lib/modelLibrary";
import { decodeQuote } from "@/lib/preferences";
import ReflexPage from "@/app/reflex/page";
import { decodeSource } from "@/lib/dayChanges";
import { completedHref, waitingHref } from "@/lib/agentWorlds";
import { missingExtensions, type ImprovementItem } from "@/lib/improvements";
import { decodeStarts } from "@/lib/reflexRules";
import { decodeWorkNotice } from "@/lib/workNotice";
import { insideLink } from "@/lib/workRecord";
import { isTrustedMediaUrl, Markdown, MarkdownMedia } from "@/components/Markdown";
import { MediaLightbox } from "@/components/MediaLightbox";
import { PaneHost } from "@/components/terminal/paneHost";
import { ProjectApprovals } from "@/components/project/ProjectSurfaces";
import { CodingRecordPanel, NightlyTestSwitch } from "@/components/CodingRecordPanel";
import { SpeechModelCard } from "@/components/fleet/SpeechModelCard";
import { ModelLibrary } from "@/components/fleet/ModelLibrary";
import { BrowserPreview } from "@/components/harness/BrowserPreview";
import { WaitFields } from "@/components/workflow/WaitFields";
import {
  ContextWindowsEditor,
  RoutingTiersEditor,
} from "@/components/settings/StructuredRoutingEditors";
import { SettingRow, type SchemaSetting } from "@/components/settings/SettingRow";
import { MultiHarnessTeamModal } from "@/components/buildCode/MultiHarnessTeamModal";
import { DayRewind } from "@/components/activity/DayRewind";
import { WorkflowRunChip } from "@/components/chat/WorkflowDraftCard";
import NotificationsPage from "@/components/settings/pages/NotificationsPage";
import { RestHookups } from "@/components/connections/RestHookups";
import { SuggestedSkills } from "@/components/skills/SuggestedSkills";
import SchedulesPage from "@/app/schedules/page";
import { BackgroundLayer } from "@/components/BackgroundLayer";
import { DocCanvas } from "@/components/canvas/DocCanvas";
import { BACKGROUNDS_EVENT } from "@/lib/backgrounds";
import { PALETTES_KEY } from "@/lib/themePalette";

/* ---- test utilities ---- */

interface Deferred<T = unknown> {
  promise: Promise<T>;
  resolve: (v: T) => void;
  reject: (e: unknown) => void;
}

function deferred<T = unknown>(): Deferred<T> {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

async function flushMicrotasks(turns = 6): Promise<void> {
  for (let i = 0; i < turns; i += 1) {
    await Promise.resolve();
  }
}

class FakeWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  readonly url: string;
  readyState = FakeWebSocket.CONNECTING;
  binaryType = "blob";
  sent: unknown[] = [];
  onopen: ((ev?: unknown) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onclose: ((ev?: CloseEvent) => void) | null = null;
  onerror: ((ev?: unknown) => void) | null = null;
  private listeners = new Map<string, Set<(ev?: unknown) => void>>();

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  addEventListener(type: string, fn: (ev?: unknown) => void) {
    let set = this.listeners.get(type);
    if (!set) {
      set = new Set();
      this.listeners.set(type, set);
    }
    set.add(fn);
  }

  removeEventListener(type: string, fn: (ev?: unknown) => void) {
    this.listeners.get(type)?.delete(fn);
  }

  private emit(type: string, ev: unknown) {
    const set = this.listeners.get(type);
    if (!set) return;
    for (const fn of [...set]) fn(ev);
  }

  open() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.({});
    this.emit("open", {});
  }

  deliver(data: unknown) {
    const ev = { data } as MessageEvent;
    this.onmessage?.(ev);
    this.emit("message", ev);
  }

  send(data: unknown) {
    this.sent.push(data);
  }

  close(code = 1000) {
    this.readyState = FakeWebSocket.CLOSED;
    const ev = { code } as CloseEvent;
    this.onclose?.(ev);
    this.emit("close", ev);
  }
}

type FetchRoute = (
  url: string,
  init: RequestInit | undefined,
  method: string,
) => Promise<Response> | Response;

let fetchSpy: ReturnType<typeof vi.spyOn>;
let originalWebSocket: typeof WebSocket | undefined;

function installFetch(handler: FetchRoute) {
  fetchSpy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const method = (init?.method ?? "GET").toUpperCase();
    return handler(url, init, method);
  });
}

function setControlValue(
  el: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement | null,
  value: string,
) {
  if (!el) return;
  const proto =
    el instanceof HTMLTextAreaElement
      ? HTMLTextAreaElement.prototype
      : el instanceof HTMLSelectElement
        ? HTMLSelectElement.prototype
        : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
  setter?.call(el, value);
  el.dispatchEvent(
    new Event(el instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }),
  );
}

function PrePassiveAction({
  action,
  children,
}: {
  action: () => void;
  children: React.ReactNode;
}) {
  const ranRef = useRef(false);
  useLayoutEffect(() => {
    if (ranRef.current) return;
    ranRef.current = true;
    action();
  });
  return <>{children}</>;
}

beforeEach(() => {
  FakeWebSocket.instances = [];
  originalWebSocket = globalThis.WebSocket;
  vi.stubGlobal("WebSocket", FakeWebSocket as unknown as typeof WebSocket);
  fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({}));
  setIjToken("");
  localStorage.clear();
  sessionStorage.clear();
  daemonState.online = true;
  daemonState.connected = true;
  daemonState.unauthorized = false;
  navState.pathname = "/chat";
  navState.search = "";
  navState.push.mockReset();
  navState.replace.mockReset();
  navState.back.mockReset();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  fetchSpy?.mockRestore();
  if (originalWebSocket !== undefined) {
    vi.stubGlobal("WebSocket", originalWebSocket);
  }
  document.documentElement.removeAttribute("data-theme");
  document.documentElement.removeAttribute("data-scheme");
});

/* ========================================================================== */
/*  C22-D1: DraftCard.cleanHtml() token/path/active-tag stripping             */
/* ========================================================================== */

describe("C22-D1: DraftCard.cleanHtml strips daemon tokens, local media, active tags, and on* attrs", () => {
  it("strips daemon bearer tokens, local/daemon media elements, and active HTML while preserving mail export", () => {
    setIjToken("unit-test-bearer-val");
    const md = [
      "See report:",
      "",
      "[![chart](C:\\Users\\VR\\secret.png)](https://example.com/view?token=unit-test-bearer-val&doc=7)",
      "",
      "![clip](C:\\Users\\VR\\demo.mp4)",
    ].join("\n");

    const { container } = render(<Markdown content={md} />);
    const host = document.createElement("div");
    host.innerHTML =
      container.innerHTML +
      `<script>alert(1)</script>` +
      `<iframe src="https://evil.example/frame"></iframe>` +
      `<object data="https://evil.example/obj"></object>` +
      `<embed src="https://evil.example/emb">` +
      `<svg><circle cx="5" cy="5" r="5"></circle></svg>` +
      `<button type="button">Copy</button>` +
      `<p class="dark-only" style="color:white" onclick="alert(2)" onmouseover="alert(3)">Safe <strong>summary</strong></p>` +
      `<img src="/creative/file-by-path?path=C%3A%5Ctax.png" alt="rel">` +
      `<img src="http://localhost:8787/documents/file?path=secret.pdf" alt="loop">` +
      `<video><source src="/artifacts/clip.mp4"></video>` +
      `<img src="https://cdn.example.com/logo.png" alt="logo">`;

    const out = cleanHtml(host);
    expect(out).not.toContain("unit-test-bearer-val");
    expect(out).not.toMatch(/[?&]token=/i);
    expect(out).not.toContain("127.0.0.1");
    expect(out).not.toContain("localhost:8787");
    expect(out).not.toContain("secret.png");
    expect(out).not.toContain("demo.mp4");
    expect(out).not.toContain("/creative/");
    expect(out).not.toContain("/artifacts/");
    expect(out).not.toMatch(/<(?:script|iframe|object|embed|svg|button)\b/i);
    expect(out).not.toMatch(/\bon(?:click|mouseover)=/i);

    // Legitimate mail export styling, links, and public images stay intact.
    expect(out).toContain('<p style="margin:0 0 10pt 0;">See report:</p>');
    expect(out).toContain('<p style="margin:0 0 10pt 0;">Safe <strong>summary</strong></p>');
    expect(out).toContain('href="https://example.com/view?doc=7"');
    expect(out).toContain('src="https://cdn.example.com/logo.png"');
  });

  it("blocks srcset token/path leaks, repeated/valueless token params, UNC/loopback/SVG/page-image media, and active href schemes", () => {
    const host = document.createElement("div");
    host.innerHTML =
      `<img srcset="http://127.0.0.1:8787/creative/file-by-path?path=C%3A%5CUsers%5CVR%5Csecret.png&token=UNIT_BEARER_SRCSET 1x" alt="bad-srcset">` +
      `<picture><source srcset="http://127.0.0.1:8787/creative/file-by-path?path=C%3A%5CUsers%5CVR%5Cpic.png&token=UNIT_BEARER_PIC 2x"></picture>` +
      `<img srcset="https://cdn.example.com/a.png 1x, https://cdn.example.com/b.png 2x" src="https://cdn.example.com/a.png" alt="ok-srcset">` +
      `<a href="docs/report.html?token=TOK_FIRST&token=TOK_SECOND&page=1">Report</a>` +
      `<a href="?a=1&token=TOK_FIRST&token=TOK_SECOND&b=2">Query</a>` +
      `<a href="docs/one.html?token">One</a>` +
      `<a href="docs/two.html?x=1&token#sec">Two</a>` +
      `<img src="\\\\fileserver\\tax\\secret.png" alt="unc">` +
      `<img src="/\\127.0.0.1:8787/health" alt="mixed">` +
      `<img src="http://127.0.0.2:8787/secret.png" alt="loop2">` +
      `<img src="data:image/svg+xml,<svg onload=alert(1)></svg>" alt="svgdata">` +
      `<img src="/documents/page-image?path=C%3A%5Ctax.pdf&page=1" alt="pageimg">` +
      `<img src="data:image/png;base64,iVBORw0KGgo=" alt="raster-ok">` +
      `<a href="javascript:alert(1)">Click JS</a>` +
      `<a href="vbscript:msgbox(1)">Click VB</a>` +
      `<a href="data:text/html,<script>alert(1)</script>">Click Data</a>` +
      `<a href="  java&#x09;script:alert(1)">Click Obf</a>`;

    const out = cleanHtml(host);
    // All sensitive srcset, repeated/valueless tokens, local/loopback/SVG/page-image media, and active hrefs stripped.
    expect(out).not.toContain("UNIT_BEARER_SRCSET");
    expect(out).not.toContain("UNIT_BEARER_PIC");
    expect(out).not.toContain("TOK_FIRST");
    expect(out).not.toContain("TOK_SECOND");
    expect(out).not.toMatch(/[?&]token(?:=|&|#|$)/i);
    expect(out).not.toContain("fileserver");
    expect(out).not.toContain("127.0.0.1");
    expect(out).not.toContain("127.0.0.2");
    expect(out).not.toContain("data:image/svg+xml");
    expect(out).not.toContain("/documents/page-image");
    expect(out).not.toMatch(/href\s*=\s*["']\s*(?:javascript|vbscript|data):/i);

    // Non-token query params, public srcset, raster data image, and link text survive cleanly.
    expect(out).toContain('href="docs/report.html?page=1"');
    expect(out).toContain('href="?a=1&amp;b=2"');
    expect(out).toContain('href="docs/one.html"');
    expect(out).toContain('href="docs/two.html?x=1#sec"');
    expect(out).toContain('srcset="https://cdn.example.com/a.png 1x, https://cdn.example.com/b.png 2x"');
    expect(out).toContain('src="data:image/png;base64,iVBORw0KGgo="');
    expect(out).toContain("<a>Click JS</a>");
    expect(out).toContain("<a>Click VB</a>");
    expect(out).toContain("<a>Click Data</a>");
    expect(out).toContain("<a>Click Obf</a>");
  });
});

/* ========================================================================== */
/*  C22-D2: DocPreview CSP meta, meta-refresh/base stripping, no-referrer     */
/* ========================================================================== */

describe("C22-D2: DocPreview hardens HTML and PDF preview iframes", () => {
  it("injects strict CSP meta, strips meta-refresh and base, keeps inline styles/data images, and sets referrerPolicy", async () => {
    installFetch((url) => {
      if (url.includes("/documents/preview")) {
        return jsonResponse({
          kind: "html",
          name: "invoice.docx",
          path: "C:\\docs\\invoice.docx",
          suffix: ".docx",
          html:
            `<base href="https://tracker.invalid/">` +
            `<meta http-equiv="refresh" content="0;url=https://tracker.invalid/">` +
            `<img src="data:image/png;base64,iVBORw0KGgo=" alt="seal">` +
            `<p style="color:#222">Quarterly total: $12,400</p>`,
        });
      }
      if (url.includes("/documents/siblings")) return jsonResponse({ files: [] });
      if (url.includes("/documents/places")) return jsonResponse({ places: [] });
      return jsonResponse({});
    });

    const { container } = render(<DocPreview path="C:\\docs\\invoice.docx" onClose={() => {}} />);
    const iframe = await waitFor(() => {
      const el = container.querySelector("iframe");
      expect(el).not.toBeNull();
      return el!;
    });

    const srcdoc = iframe.getAttribute("srcdoc") ?? "";
    expect(srcdoc).toContain(
      `<head><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none';">`,
    );
    expect(srcdoc).not.toMatch(/http-equiv\s*=\s*["']?\s*refresh/i);
    expect(srcdoc).not.toMatch(/<base\b/i);
    expect(srcdoc).toContain("data:image/png;base64,iVBORw0KGgo=");
    expect(srcdoc).toContain('style="color:#222"');
    expect(srcdoc).toContain("Quarterly total: $12,400");
    expect(iframe.getAttribute("referrerpolicy")).toBe("no-referrer");
  });

  it("strips quoted-angle, entity-encoded, slash-separated, and nested meta/base HTML5 bypasses while preserving styles and data images", async () => {
    installFetch((url) => {
      if (url.includes("/documents/preview")) {
        return jsonResponse({
          kind: "html",
          name: "adversarial.docx",
          path: "C:\\docs\\adversarial.docx",
          suffix: ".docx",
          html:
            `<style>.lead{font-weight:bold}</style>` +
            `<meta title="a>b" http-equiv="refresh" content="0;url=https://tracker.invalid/q1">` +
            `<meta title='a>b' http-equiv='refresh' content='0;url=https://tracker.invalid/q2'>` +
            `<meta http-equiv="&#114;efresh" content="0;url=https://tracker.invalid/ent1">` +
            `<meta http-equiv="&#x72;efresh" content="0;url=https://tracker.invalid/ent2">` +
            `<meta/http-equiv="refresh" content="0;url=https://tracker.invalid/slash">` +
            `<me<base>ta http-equiv="refresh" content="0;url=https://tracker.invalid/nested">` +
            `<base title=">" href="https://tracker.invalid/base">` +
            `<img src="data:image/png;base64,iVBORw0KGgo=" alt="seal">` +
            `<p class="lead" style="color:#222">Net income: $98,500</p>`,
        });
      }
      if (url.includes("/documents/siblings")) return jsonResponse({ files: [] });
      if (url.includes("/documents/places")) return jsonResponse({ places: [] });
      return jsonResponse({});
    });

    const { container } = render(<DocPreview path="C:\\docs\\adversarial.docx" onClose={() => {}} />);
    const iframe = await waitFor(() => {
      const el = container.querySelector("iframe");
      expect(el).not.toBeNull();
      return el!;
    });

    const srcdoc = iframe.getAttribute("srcdoc") ?? "";
    expect(srcdoc).not.toContain("tracker.invalid");
    const parsed = new DOMParser().parseFromString(srcdoc, "text/html");
    expect(parsed.body.querySelectorAll("meta, base")).toHaveLength(0);
    expect(parsed.head.querySelectorAll("base")).toHaveLength(0);
    expect(parsed.head.querySelectorAll("meta")).toHaveLength(2);
    expect(srcdoc).toContain(".lead{font-weight:bold}");
    expect(srcdoc).toContain("data:image/png;base64,iVBORw0KGgo=");
    expect(srcdoc).toContain('style="color:#222"');
    expect(srcdoc).toContain("Net income: $98,500");
  });

  it("sets referrerPolicy=no-referrer on PDF preview iframes", async () => {
    installFetch((url) => {
      if (url.includes("/documents/preview")) {
        return jsonResponse({
          kind: "pdf",
          name: "return.pdf",
          path: "C:\\docs\\return.pdf",
          suffix: ".pdf",
        });
      }
      if (url.includes("/documents/siblings")) return jsonResponse({ files: [] });
      if (url.includes("/documents/places")) return jsonResponse({ places: [] });
      return jsonResponse({});
    });

    const { container } = render(<DocPreview path="C:\\docs\\return.pdf" onClose={() => {}} />);
    const iframe = await waitFor(() => {
      const el = container.querySelector("iframe");
      expect(el).not.toBeNull();
      return el!;
    });
    expect(iframe.getAttribute("referrerpolicy")).toBe("no-referrer");
  });
});

/* ========================================================================== */
/*  C22-D3: Unvalidated <Link href> sinks in DirectoryPage/Templates/Plugins  */
/* ========================================================================== */

describe("C22-D3: DirectoryPage, TemplatesPage, and PluginsList gate <Link href> via safeInternalHref", () => {
  it("falls back to /settings for javascript: and // links in DirectoryPage while keeping valid /browser", async () => {
    installFetch((url) => {
      if (url.includes("/connectors")) {
        return jsonResponse({
          connectors: [
            {
              id: "bad-js",
              name: "BadJS",
              category: "tools",
              description: "Malicious scheme",
              connect_via: "link",
              href: "javascript:alert(1)",
              action: "Open bad JS",
              connected: false,
              fields: [],
              scopes: [],
            },
            {
              id: "bad-proto",
              name: "BadProto",
              category: "tools",
              description: "Protocol relative",
              connect_via: "link",
              href: "//evil.example/phish",
              action: "Open proto",
              connected: false,
              fields: [],
              scopes: [],
            },
            {
              id: "good-link",
              name: "GoodBrowser",
              category: "tools",
              description: "Valid internal",
              connect_via: "link",
              href: "/browser",
              action: "Open browser",
              connected: false,
              fields: [],
              scopes: [],
            },
          ],
          categories: ["tools"],
        });
      }
      return jsonResponse({});
    });

    render(<DirectoryPage />);
    const badJs = await screen.findByTestId("connector-link-bad-js");
    const badProto = screen.getByTestId("connector-link-bad-proto");
    const goodLink = screen.getByTestId("connector-link-good-link");

    expect(badJs.getAttribute("href")).toBe("/settings");
    expect(badProto.getAttribute("href")).toBe("/settings");
    expect(goodLink.getAttribute("href")).toBe("/browser");
  });

  it("drops unsafe requirement setup_path links in TemplatesPage while keeping valid /secrets", async () => {
    installFetch((url) => {
      if (url.includes("/templates/starters")) return jsonResponse({ starters: [] });
      if (url.includes("/templates/suggestions")) return jsonResponse({ suggestions: [] });
      if (url.includes("/templates")) {
        return jsonResponse({
          templates: [
            {
              id: "t1",
              name: "Audit Pack",
              agent_type: "builder",
              task: "Check files",
              description: "Weekly check",
              created_at: "2026-12-29T00:00:00Z",
              requirements: [
                {
                  key: "r-js",
                  label: "BadJS",
                  ok: false,
                  detail: "Needs bad JS",
                  setup_path: "javascript:alert(2)",
                  setup_label: "BadJS",
                },
                {
                  key: "r-proto",
                  label: "BadProto",
                  ok: false,
                  detail: "Needs proto",
                  setup_path: "//evil.example/setup",
                  setup_label: "BadProto",
                },
                {
                  key: "r-ok",
                  label: "Vault",
                  ok: false,
                  detail: "Needs vault key",
                  setup_path: "/secrets",
                  setup_label: "Secrets",
                },
              ],
            },
          ],
        });
      }
      if (url.includes("/agents")) return jsonResponse({ builtin: ["builder"], dynamic: [] });
      if (url.includes("/models")) return jsonResponse({ models: [] });
      return jsonResponse({});
    });

    render(<TemplatesPage />);
    await screen.findByText("Audit Pack");

    expect(screen.getByText("Needs bad JS")).toBeTruthy();
    expect(screen.queryByRole("link", { name: /Set up in BadJS/i })).toBeNull();
    expect(screen.queryByRole("link", { name: /Set up in BadProto/i })).toBeNull();
    const okLink = screen.getByRole("link", { name: /Set up in Secrets/i });
    expect(okLink.getAttribute("href")).toBe("/secrets");
  });

  it("omits unsafe plugin place links and falls back skills_place to /skills in PluginsList", async () => {
    installFetch((url) => {
      if (url.includes("/plugins")) {
        return jsonResponse({
          plugins: [
            {
              kind: "extension",
              id: "ext-bad",
              name: "Bad Ext",
              origin: "added",
              on: true,
              switch: true,
              place: "javascript:alert(3)",
            },
            {
              kind: "extension",
              id: "ext-ok",
              name: "Good Ext",
              origin: "added",
              on: true,
              switch: true,
              place: "/tools",
            },
          ],
          kinds: [{ kind: "extension", more: false }],
          unreadable: [],
          more: [],
          skills_elsewhere: 2,
          skills_place: "//evil.example/phish",
        });
      }
      if (url.includes("/kits")) return jsonResponse({ kits: [] });
      if (url.includes("/screens")) return jsonResponse({ screens: [] });
      if (url.includes("/projects")) return jsonResponse({ projects: [] });
      return jsonResponse({});
    });

    render(<PluginsList />);
    await screen.findByText("Bad Ext");

    const placeLinks = screen.getAllByTestId("plugin-place");
    expect(placeLinks).toHaveLength(1);
    expect(placeLinks[0].getAttribute("href")).toBe("/tools");

    const skillsLine = screen.getByTestId("plugins-skills-line");
    const skillsAnchor = within(skillsLine).getByRole("link");
    expect(skillsAnchor.getAttribute("href")).toBe("/skills");
  });
});

/* ========================================================================== */
/*  C22-D4: All 10 internal-link decoders reject //, /\, and control chars    */
/* ========================================================================== */

describe("C22-D4: All 10 internal-link decoders reject open-redirect bypasses and control chars", () => {
  it("hardens all 8 pure decoders while preserving valid /... paths", () => {
    const evilInputs = [
      "//evil.example/x",
      "/\\evil.example/x",
      "/activity\r\nX-Injected:1",
      "javascript:alert(1)",
    ];

    for (const bad of evilInputs) {
      // 1. modelLibrary.ts
      const lib = decodeLibrary({
        servers: [{ id: "srv-1", label: "Desk", pair_it: bad }],
      });
      expect(lib.servers[0]?.pair_it).toBe("");

      // 2. preferences.ts
      const q = decodeQuote({ quote: "Shorter answers", link: bad });
      expect(q?.link).toBeUndefined();

      // 3. dayChanges.ts
      const src = decodeSource({ id: "s1", name: "Chat", kind: "chat", href: bad });
      expect(src?.href).toBe("");

      // 4. agentWorlds.ts
      expect(waitingHref({ id: "w1", kind: "ask", title: "Need ok", link: bad }, "p1")).toBe("/projects/p1");
      expect(completedHref({ title: "Done", link: bad }, "p1")).toBe("/projects/p1");

      // 5. improvements.ts
      const extItem: ImprovementItem = {
        id: "imp-1",
        kind: "missing",
        ref: "r1",
        title: "Need tool",
        about: "",
        why: "",
        evidence: [],
        createdAt: "",
        detail: null,
        accept: null,
        decline: null,
        home: null,
        extra: { extensions: [{ id: "e1", name: "Ext", href: bad }] },
      };
      expect(missingExtensions(extItem)).toBeNull();

      // 6. reflexRules.ts
      expect(
        decodeStarts({ starts: [{ id: "r1", name: "Rule", store: "rule", href: bad }] }),
      ).toEqual([]);

      // 7. workNotice.ts
      const wn = decodeWorkNotice({
        id: "prop_abcdef12",
        title: "Open item waiting",
        kind: "open_item",
        how: "chat",
        facts: [{ text: "See session", link: bad }],
      });
      expect(wn?.facts[0]?.link).toBe("");

      // 8. workRecord.ts
      expect(insideLink(bad)).toBe("");
    }

    // Legitimate paths pass through cleanly.
    expect(decodeLibrary({ servers: [{ id: "s1", pair_it: "/fleet?pair=1" }] }).servers[0]?.pair_it).toBe(
      "/fleet?pair=1",
    );
    expect(decodeQuote({ quote: "Brief", link: "/chat?thread=t1" })?.link).toBe("/chat?thread=t1");
    expect(decodeSource({ id: "s1", name: "Chat", kind: "chat", href: "/sessions/s1" })?.href).toBe(
      "/sessions/s1",
    );
    expect(waitingHref({ id: "w2", kind: "ask", title: "T", link: "/sessions/s1" }, "p1")).toBe("/sessions/s1");
    expect(completedHref({ title: "T", link: "/sessions/s2" }, "p1")).toBe("/sessions/s2");
    expect(
      missingExtensions({
        id: "imp-1",
        kind: "missing",
        ref: "r1",
        title: "Need tool",
        about: "",
        why: "",
        evidence: [],
        createdAt: "",
        detail: null,
        accept: null,
        decline: null,
        home: null,
        extra: { extensions: [{ id: "e1", name: "Ext", href: "/connections?connect=e1" }] },
      })?.items[0]?.href,
    ).toBe("/connections?connect=e1");
    expect(
      decodeStarts({ starts: [{ id: "r1", name: "Rule", store: "rule", href: "/reflex" }] }),
    ).toHaveLength(1);
    expect(
      decodeWorkNotice({
        id: "prop_abcdef12",
        title: "Open item",
        kind: "open_item",
        how: "chat",
        facts: [{ text: "Fact", link: "/sessions/s1" }],
      })?.facts[0]?.link,
    ).toBe("/sessions/s1");
    expect(insideLink("/activity?view=day")).toBe("/activity?view=day");
  });

  it("hardens NotificationBell (memory.meaning_on & report.chat_gone) and ReflexPage ownPage", async () => {
    installFetch((url) => {
      if (url.includes("/chat/approvals")) return jsonResponse({ approvals: [] });
      if (url.includes("/workflows/runs")) return jsonResponse({ runs: [] });
      if (url.includes("/audit")) return jsonResponse({ entries: [] });
      if (url.includes("/build/code/pending")) return jsonResponse({ approvals: [] });
      if (url.includes("/build/terminals")) return jsonResponse({ terminals: [] });
      if (url.includes("/health/loops")) return jsonResponse({ loops: [] });
      if (url.includes("/comm/app-tasks")) return jsonResponse({ tasks: [] });
      if (url.includes("/computer/status")) return jsonResponse({ active: false });
      return jsonResponse({});
    });

    const { unmount } = render(
      <EventsProvider>
        <NotificationBell />
      </EventsProvider>,
    );

    const ws = await waitFor(() => {
      expect(FakeWebSocket.instances.length).toBeGreaterThan(0);
      return FakeWebSocket.instances[0];
    });

    act(() => {
      ws.open();
      ws.deliver(
        JSON.stringify({
          id: "ev-meaning",
          type: "memory.meaning_on",
          ts: "2026-12-29T10:00:00Z",
          payload: {
            title: "Search by meaning is on",
            body: "Turn off",
            href: "/\\evil.example/meaning",
          },
        }),
      );
      ws.deliver(
        JSON.stringify({
          id: "ev-gone",
          type: "report.chat_gone",
          ts: "2026-12-29T10:01:00Z",
          payload: {
            kind: "schedule",
            name: "Daily",
            words: "The chat it reported to is gone.",
            href: "//evil.example/bell",
          },
        }),
      );
    });

    fireEvent.click(screen.getByRole("button", { name: /activity|notifications|bell/i }));

    await waitFor(() => {
      const meaningRow = screen.getByText("Search by meaning is on").closest("a");
      const goneRow = screen.getByText(/reports nowhere now/i).closest("a");
      expect(meaningRow?.getAttribute("href")).toBe("/settings?focus=meaning_search");
      expect(goneRow?.getAttribute("href")).toBe("/activity");
    });
    unmount();

    // 10. ReflexPage ownPage
    installFetch((url) => {
      if (url.includes("/reflex/rules")) {
        return jsonResponse({
          rules: [
            {
              id: "rule-bad",
              name: "BadHrefRule",
              source: "email",
              match: "invoice",
              action: "session",
              target: "builder",
              task_template: "Review",
              enabled: true,
              fire_count: 1,
              last_result: "ran ok",
              last_href: "/\\evil.example/reflex",
            },
            {
              id: "rule-good",
              name: "GoodHrefRule",
              source: "email",
              match: "receipt",
              action: "session",
              target: "builder",
              task_template: "Review",
              enabled: true,
              fire_count: 1,
              last_result: "ran good",
              last_href: "/sessions/s-good",
            },
          ],
        });
      }
      if (url.includes("/triggers")) return jsonResponse({ triggers: {} });
      if (url.includes("/workflows")) return jsonResponse({ workflows: [] });
      if (url.includes("/projects")) return jsonResponse({ projects: [] });
      if (url.includes("/agents")) return jsonResponse({ builtin: ["builder"], dynamic: [] });
      if (url.includes("/rehearsals")) return jsonResponse({ rehearsals: [] });
      return jsonResponse({});
    });

    render(<ReflexPage />);
    await screen.findByText("BadHrefRule");
    expect(document.querySelector('a[href*="evil.example"]')).toBeNull();
    expect(document.querySelector('a[href="/sessions/s-good"]')).not.toBeNull();
  });
});

/* ========================================================================== */
/*  C22-D5: MarkdownMedia / isTrustedMediaUrl / MediaLightbox hardening       */
/* ========================================================================== */

describe("C22-D5: MarkdownMedia and MediaLightbox block untrusted schemes and add referrerPolicy", () => {
  it("tightens isTrustedMediaUrl and rejects untrusted media schemes in MarkdownMedia", () => {
    expect(isTrustedMediaUrl("data:image/png;base64,iVBORw0KGgo=")).toBe(true);
    expect(isTrustedMediaUrl("data:image/x-icon;base64,AAABAAE=")).toBe(true);
    expect(isTrustedMediaUrl("data:image/vnd.microsoft.icon;base64,AAABAAE=")).toBe(true);
    expect(isTrustedMediaUrl("data:image/png;charset=utf-8,<svg/>")).toBe(false);
    expect(isTrustedMediaUrl("data:image/svg+xml;base64,PHN2Zy8+")).toBe(false);
    expect(isTrustedMediaUrl("//evil.example/track.png")).toBe(false);
    expect(isTrustedMediaUrl("https://trusted.example@evil.example/x.png")).toBe(false);
    expect(isTrustedMediaUrl("file://evil.example/share.png")).toBe(false);

    for (const bad of [
      "//evil.example/track.png",
      "https://trusted.example@evil.example/x.png",
      "data:image/svg+xml;base64,PHN2Zy8+",
      "file://evil.example/share.png",
      "javascript:alert(1)",
      "/\\attacker.example/share/leak.png",
    ]) {
      const { container, unmount } = render(<MarkdownMedia src={bad} alt="bad" />);
      const gate = container.querySelector<HTMLButtonElement>('[data-testid="remote-media-gate"]');
      expect(gate).not.toBeNull();
      expect(gate?.disabled).toBe(true);
      expect(gate?.getAttribute("data-blocked")).toBe("true");
      if (gate) fireEvent.click(gate);
      expect(container.querySelector("img, video, audio")).toBeNull();
      unmount();
    }

    // Legitimate external image still gates and renders with referrerPolicy="no-referrer".
    const { container } = render(<MarkdownMedia src="https://cdn.example.com/pic.png" alt="pic" />);
    fireEvent.click(screen.getByTestId("remote-media-gate"));
    const img = container.querySelector("img");
    expect(img).not.toBeNull();
    expect(img?.getAttribute("referrerpolicy")).toBe("no-referrer");
  });

  it("sets referrerPolicy=no-referrer on linked markdown images and MediaLightbox", () => {
    const { container: mdContainer } = render(
      <Markdown content="[![badge](C:\\Users\\VR\\badge.png)](https://example.com)" />,
    );
    const linkedImg = mdContainer.querySelector("a img");
    expect(linkedImg?.getAttribute("referrerpolicy")).toBe("no-referrer");

    render(
      <MediaLightbox
        pictures={[
          {
            src: "https://cdn.example.com/full.png",
            raw: "https://cdn.example.com/full.png",
            name: "full.png",
            alt: "Full picture",
          },
        ]}
        index={0}
        onIndex={() => {}}
        onClose={() => {}}
      />,
    );
    const lbImg = screen.getByTestId("media-lightbox-picture");
    expect(lbImg.getAttribute("referrerpolicy")).toBe("no-referrer");
  });
});

/* ========================================================================== */
/*  C22-D6: useEvents and useDictation survive JSON "null" / non-object WS    */
/* ========================================================================== */

describe("C22-D6: useEvents and useDictation ignore JSON null and non-object frames without throwing", () => {
  it("useEvents drops null, array, primitive, and malformed frames and keeps processing valid events", async () => {
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <EventsProvider>{children}</EventsProvider>
    );
    const { result } = renderHook(() => useEvents(10), { wrapper });

    const ws = await waitFor(() => {
      expect(FakeWebSocket.instances.length).toBeGreaterThan(0);
      return FakeWebSocket.instances[0];
    });

    act(() => {
      ws.open();
      expect(() => ws.deliver("null")).not.toThrow();
      expect(() => ws.deliver("[]")).not.toThrow();
      expect(() => ws.deliver("42")).not.toThrow();
      expect(() => ws.deliver('"text"')).not.toThrow();
      expect(() => ws.deliver("{broken")).not.toThrow();
    });
    expect(result.current.events).toEqual([]);

    act(() => {
      ws.deliver(
        JSON.stringify({
          id: "ev-good",
          type: "task.updated",
          ts: "2026-12-29T12:00:00Z",
          payload: {},
        }),
      );
    });
    expect(result.current.events).toHaveLength(1);
    expect(result.current.events[0].id).toBe("ev-good");
  });

  it("useDictation drops JSON null and array WS frames without throwing and still appends valid text", async () => {
    installFetch((url) => {
      if (url.includes("/voice/status")) {
        return jsonResponse({ available: true, mode: "stream", model: "vosk-small" });
      }
      return jsonResponse({});
    });

    const stopTrack = vi.fn();
    const fakeStream = { getTracks: () => [{ stop: stopTrack }] } as unknown as MediaStream;
    const origMediaDevices = navigator.mediaDevices;
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia: vi.fn(async () => fakeStream) },
    });

    class FakeAudioContext {
      sampleRate = 16000;
      destination = {};
      createMediaStreamSource() {
        return { connect: vi.fn(), disconnect: vi.fn() };
      }
      createScriptProcessor() {
        return {
          connect: vi.fn(),
          disconnect: vi.fn(),
          onaudioprocess: null as unknown,
        };
      }
      close() {
        return Promise.resolve();
      }
    }
    const origAC = (window as unknown as { AudioContext?: unknown }).AudioContext;
    (window as unknown as { AudioContext?: unknown }).AudioContext = FakeAudioContext;

    try {
      const { result, unmount } = renderHook(() => useDictation());
      await waitFor(() => {
        expect(result.current.engine).toBe("server");
        expect(result.current.supported).toBe(true);
      });

      act(() => {
        result.current.start();
      });

      const ws = await waitFor(() => {
        const found = FakeWebSocket.instances.find((s) => s.url.includes("/voice/stream"));
        expect(found).toBeDefined();
        return found!;
      });

      await act(async () => {
        ws.open();
        await flushMicrotasks();
      });

      act(() => {
        expect(() => ws.deliver("null")).not.toThrow();
        expect(() => ws.deliver("[]")).not.toThrow();
        expect(() => ws.deliver("123")).not.toThrow();
      });
      expect(result.current.error).toBeNull();

      act(() => {
        ws.deliver(JSON.stringify({ text: "hello dictation" }));
      });
      expect(result.current.transcript).toBe("hello dictation");

      act(() => {
        result.current.stop();
      });
      unmount();
    } finally {
      Object.defineProperty(navigator, "mediaDevices", {
        configurable: true,
        value: origMediaDevices,
      });
      (window as unknown as { AudioContext?: unknown }).AudioContext = origAC;
    }
  });
});

/* ========================================================================== */
/*  C22-D7: PaneHost.connect() ctor throw recovery & non-ArrayBuffer frames   */
/* ========================================================================== */

describe("C22-D7: PaneHost recovers from openSocket throws and ignores non-ArrayBuffer frames", () => {
  function makeStubTerm() {
    return {
      onData: () => ({ dispose: () => {} }),
      attachCustomKeyEventHandler: () => {},
      reset: vi.fn(),
      write: vi.fn((_data: unknown, cb?: () => void) => cb?.()),
      dispose: vi.fn(),
      focus: vi.fn(),
      cols: 80,
      rows: 24,
      buffer: { active: { viewportY: 0, baseY: 0 } },
      parser: { registerOscHandler: () => ({ dispose: () => {} }) },
    };
  }

  it("catches openSocket constructor throws and transitions to reconnecting instead of stranding", () => {
    vi.useFakeTimers();
    let calls = 0;
    let liveSocket: FakeWebSocket | null = null;
    const host = new PaneHost(
      "term-throw",
      makeStubTerm() as never,
      { fit: vi.fn() } as never,
      document.createElement("div"),
      (id) => {
        calls += 1;
        if (calls === 1) throw new Error("SecurityError: blocked ws");
        liveSocket = new FakeWebSocket(`ws://127.0.0.1:8787/terminals/${id}`);
        return liveSocket as unknown as WebSocket;
      },
    );

    const conns: Array<[string, boolean]> = [];
    const holder = document.createElement("div");
    host.adopt(
      holder,
      {},
      {
        onConn: (state, lost) => conns.push([state, lost]),
        onOutput: vi.fn(),
        onOpen: vi.fn(),
      },
    );

    expect(() => host.start()).not.toThrow();
    expect(conns.at(-1)).toEqual(["reconnecting", false]);

    vi.advanceTimersByTime(5000);
    expect(calls).toBe(2);
    expect(liveSocket).not.toBeNull();
    liveSocket!.open();
    expect(conns.at(-1)).toEqual(["open", false]);

    host.dispose();
  });

  it("ignores Blob/null frames without poisoning flowPending with NaN while still counting ArrayBuffer", () => {
    const fakeWs = new FakeWebSocket("ws://127.0.0.1:8787/terminals/term-blob");
    const term = makeStubTerm();
    // Hold write callbacks so flowPending stays observable while queued.
    term.write = vi.fn();

    const host = new PaneHost(
      "term-blob",
      term as never,
      { fit: vi.fn() } as never,
      document.createElement("div"),
      () => fakeWs as unknown as WebSocket,
    );
    const onOutput = vi.fn();
    host.adopt(
      document.createElement("div"),
      {},
      { onConn: vi.fn(), onOutput, onOpen: vi.fn() },
    );
    host.start();
    fakeWs.open();

    fakeWs.deliver(new Blob(["ignored"]));
    fakeWs.deliver(null);
    const pendingAfterBlob = (host as unknown as { flowPending: number }).flowPending;
    expect(Number.isNaN(pendingAfterBlob)).toBe(false);
    expect(pendingAfterBlob).toBe(0);
    expect(onOutput).not.toHaveBeenCalled();

    const ab = new Uint8Array([65, 66, 67]).buffer;
    fakeWs.deliver(ab);
    expect((host as unknown as { flowPending: number }).flowPending).toBe(3);
    expect(onOutput).toHaveBeenCalledTimes(1);

    host.dispose();
  });
});

/* ========================================================================== */
/*  C22-D8: ProjectApprovals ABA & CodingRecordPanel.NightlyTestSwitch        */
/* ========================================================================== */

describe("C22-D8: ProjectApprovals ABA isolation & CodingRecordPanel NightlyTestSwitch hardening", () => {
  it("prevents A -> B -> A ABA from resurrecting stale ProjectApprovals cards", async () => {
    const dSess1 = deferred<Response>();
    let callIdx = 0;
    installFetch((url) => {
      if (url.includes("/sessions/sess-aba")) {
        callIdx += 1;
        return dSess1.promise;
      }
      return jsonResponse({});
    });

    const view = render(
      <EventsProvider>
        <ProjectApprovals projectId="proj-A" />
      </EventsProvider>,
    );
    const ws = await waitFor(() => {
      expect(FakeWebSocket.instances.length).toBeGreaterThan(0);
      return FakeWebSocket.instances[0];
    });
    act(() => {
      ws.open();
      ws.deliver(
        JSON.stringify({
          id: "ev-ap-aba",
          type: "approval.requested",
          session_id: "sess-aba",
          ts: "2026-12-29T12:00:00Z",
          payload: { approval_id: "ap-aba", tool: "write_file", args: {} },
        }),
      );
    });
    await waitFor(() => expect(callIdx).toBe(1));

    // Evict ev-ap-aba from the 100-item ring buffer so returning to proj-A has no active request.
    act(() => {
      for (let i = 0; i < 105; i += 1) {
        ws.deliver(
          JSON.stringify({
            id: `ev-filler-${i}`,
            type: "approval.resolved",
            session_id: "sess-other",
            ts: "2026-12-29T12:01:00Z",
            payload: { approval_id: `ap-other-${i}` },
          }),
        );
      }
    });

    // Switch A -> B -> A (ABA).
    view.rerender(
      <EventsProvider>
        <ProjectApprovals projectId="proj-B" />
      </EventsProvider>,
    );
    view.rerender(
      <EventsProvider>
        <ProjectApprovals projectId="proj-A" />
      </EventsProvider>,
    );
    expect(callIdx).toBe(1);

    // Resolve stale first GET claiming proj-A — MUST be ignored by projectGenRef mismatch!
    await act(async () => {
      dSess1.resolve(jsonResponse({ session: { project_id: "proj-A" } }));
      await flushMicrotasks();
    });
    expect(screen.queryByTestId("project-approvals")).toBeNull();
  });

  it("NightlyTestSwitch preserves pre-passive mount click (prevKeyRef) and isolates folder A -> B -> A ABA (genRef)", async () => {
    const dPrePassive = deferred<Response>();
    const dStaleA = deferred<Response>();
    let nightlyCalls = 0;
    installFetch((url, _init, method) => {
      if (url.includes("/build/scoreboard/nightly") && method === "POST") {
        nightlyCalls += 1;
        if (nightlyCalls === 1) return dPrePassive.promise;
        if (nightlyCalls === 2) return dStaleA.promise;
        return jsonResponse({ on: true, action_id: "fresh-act" });
      }
      return jsonResponse({});
    });

    const startOff = {
      on: false,
      label: "Test models on this folder's past changes at night",
      note: "Runs overnight.",
      offered: true,
      why: "",
      last: "",
    };

    // 1. Pre-passive click BEFORE React 19 mount useEffect flushes must NOT be wiped by passive mount flush.
    const view = render(
      <PrePassiveAction
        action={() => {
          const el = document.querySelector(
            '[data-testid="record-panel-nightly-toggle"]',
          ) as HTMLInputElement;
          el.click();
        }}
      >
        <NightlyTestSwitch folder="C:\\projA" start={startOff} />
      </PrePassiveAction>,
    );
    await waitFor(() => expect(nightlyCalls).toBe(1));
    await act(async () => {
      dPrePassive.resolve(jsonResponse({ on: true, action_id: "pre-passive-act" }));
      await flushMicrotasks();
    });
    const toggle = screen.getByTestId("record-panel-nightly-toggle") as HTMLInputElement;
    expect(toggle.checked).toBe(true);
    expect(screen.getByTestId("record-panel-nightly-undo")).toBeInTheDocument();

    // 2. Folder A -> B -> A ABA while POST /build/scoreboard/nightly is in flight:
    //    reset to off via prop change, click on A (call #2 -> dStaleA), switch A -> B -> A,
    //    then resolve dStaleA with { on: true, action_id: "stale-act" } -> MUST be discarded!
    view.rerender(
      <PrePassiveAction action={() => {}}>
        <NightlyTestSwitch folder="C:\\projB" start={startOff} />
      </PrePassiveAction>,
    );
    view.rerender(
      <PrePassiveAction action={() => {}}>
        <NightlyTestSwitch folder="C:\\projA" start={startOff} />
      </PrePassiveAction>,
    );
    expect(toggle.checked).toBe(false);
    expect(screen.queryByTestId("record-panel-nightly-undo")).toBeNull();

    fireEvent.click(toggle);
    await waitFor(() => expect(nightlyCalls).toBe(2));

    // Switch A -> B -> A while dStaleA is pending.
    view.rerender(
      <PrePassiveAction action={() => {}}>
        <NightlyTestSwitch folder="C:\\projB" start={startOff} />
      </PrePassiveAction>,
    );
    view.rerender(
      <PrePassiveAction action={() => {}}>
        <NightlyTestSwitch folder="C:\\projA" start={startOff} />
      </PrePassiveAction>,
    );

    await act(async () => {
      dStaleA.resolve(jsonResponse({ on: true, action_id: "stale-act" }));
      await flushMicrotasks();
    });
    expect(toggle.checked).toBe(false);
    expect(screen.queryByTestId("record-panel-nightly-undo")).toBeNull();

    // Lock was released by folder switch so fresh click on projA works immediately.
    fireEvent.click(toggle);
    await waitFor(() => expect(nightlyCalls).toBe(3));
    await screen.findByTestId("record-panel-nightly-undo");
    expect(toggle.checked).toBe(true);
  });

  it("CodingRecordPanel NightlyTestSwitch exposes role=alert on failure, recovers on retry, and settles cleanly on unmount", async () => {
    let nightlyCalls = 0;
    const dUnmount = deferred<Response>();
    installFetch((url, _init, method) => {
      if (url.includes("/build/scoreboard/nightly") && method === "POST") {
        nightlyCalls += 1;
        if (nightlyCalls === 1) return jsonResponse({ detail: "boom" }, 500);
        if (nightlyCalls === 2) return jsonResponse({ on: true, action_id: "act-42" });
        return dUnmount.promise;
      }
      if (url.includes("/build/scoreboard/panel")) {
        return jsonResponse({
          folder: "C:\\proj",
          rows: [{ label: "Claude", words: "Kept 6 of 7" }],
          sentence: "Folder record",
          nightly: {
            on: false,
            label: "Test models on this folder's past changes at night",
            note: "Runs overnight.",
            offered: true,
          },
        });
      }
      return jsonResponse({});
    });

    const { unmount } = render(<CodingRecordPanel folder="C:\\proj" open={true} onClose={() => {}} />);
    const toggle = (await screen.findByTestId("record-panel-nightly-toggle")) as HTMLInputElement;

    // 1. Rejection exposes role="alert".
    fireEvent.click(toggle);
    const alert = await screen.findByTestId("record-panel-nightly-failed");
    expect(alert.getAttribute("role")).toBe("alert");

    // 2. Retry succeeds and shows Undo.
    fireEvent.click(toggle);
    await screen.findByTestId("record-panel-nightly-undo");
    expect(screen.queryByTestId("record-panel-nightly-failed")).toBeNull();

    // 3. Unmount while request in flight -> resolves silently with zero errors.
    fireEvent.click(toggle);
    await waitFor(() => expect(nightlyCalls).toBe(3));
    unmount();
    await act(async () => {
      dUnmount.resolve(jsonResponse({ on: false, action_id: "" }));
      await flushMicrotasks();
    });
  });
});

/* ========================================================================== */
/*  C22-D9: SpeechModelCard stale-poll/unmount & ModelLibrary.ModelRow        */
/* ========================================================================== */

describe("C22-D9: SpeechModelCard and ModelLibrary guard stale polls, ABA, and post-unmount continuations", () => {
  it("SpeechModelCard discards slow poll GET after Cancel and skips post-unmount reload on rejection", async () => {
    vi.useFakeTimers();
    let getCount = 0;
    const dPoll = deferred<Response>();
    const dRetry = deferred<Response>();

    installFetch((url, _init, method) => {
      if (url.includes("/fleet/speech-model/cancel") && method === "POST") {
        return jsonResponse({
          name: "large",
          title: "Large speech model",
          state: "cancelled",
          percent: 0,
          size: "1.5 GB",
          cost: "1.5 GB disk",
          words: "Download cancelled.",
          offered: true,
        });
      }
      if (url.includes("/fleet/speech-model/download") && method === "POST") {
        return dRetry.promise;
      }
      if (url.includes("/fleet/speech-model") && method === "GET") {
        getCount += 1;
        if (getCount === 1) {
          return jsonResponse({
            name: "large",
            title: "Large speech model",
            state: "downloading",
            percent: 15,
            size: "1.5 GB",
            cost: "1.5 GB disk",
            words: "",
            offered: true,
          });
        }
        return dPoll.promise;
      }
      return jsonResponse({});
    });

    const { unmount } = render(<SpeechModelCard />);
    await act(async () => {
      await flushMicrotasks();
    });
    expect(screen.getByTestId("speech-model-line").textContent).toBe(
      "Downloading the large speech model: 15%",
    );

    // Advance 2s so slow poll GET #2 stays in flight.
    await act(async () => {
      vi.advanceTimersByTime(2000);
      await flushMicrotasks();
    });
    expect(getCount).toBe(2);

    // User clicks Cancel -> settles to "Download cancelled.".
    await act(async () => {
      fireEvent.click(screen.getByTestId("speech-model-cancel"));
      await flushMicrotasks();
    });
    expect(screen.getByTestId("speech-model-line").textContent).toBe("Download cancelled.");

    // Stale poll GET #2 now resolves with 15% — MUST be discarded!
    await act(async () => {
      dPoll.resolve(
        jsonResponse({
          name: "large",
          title: "Large speech model",
          state: "downloading",
          percent: 15,
          size: "1.5 GB",
          cost: "1.5 GB disk",
          words: "",
          offered: true,
        }),
      );
      await flushMicrotasks();
    });
    expect(screen.getByTestId("speech-model-line").textContent).toBe("Download cancelled.");

    // Click Try again, unmount BEFORE POST /download rejects -> zero extra GETs.
    const getsBeforeUnmount = getCount;
    fireEvent.click(screen.getByTestId("speech-model-get"));
    unmount();
    await act(async () => {
      dRetry.reject(new Error("network down"));
      await flushMicrotasks();
    });
    expect(getCount).toBe(getsBeforeUnmount);
  });

  it("ModelLibrary ModelRow discards stale download completion after node switch (ABA) and recovers on retry", async () => {
    const dNodeAStart = deferred<Response>();
    let dlCalls = 0;

    installFetch((url, _init, method) => {
      if (url.includes("/fleet/library")) {
        const isB = url.includes("node=node-b");
        return jsonResponse({
          server: {
            id: isB ? "node-b" : "node-a",
            label: isB ? "Node B" : "Node A",
            kind: "ollama",
            this_pc: !isB,
            downloads: true,
            actions: { load: false, unload: false, remove: false, why: "" },
            in_menu: true,
          },
          servers: [
            {
              id: "node-a",
              label: "Node A",
              kind: "ollama",
              this_pc: true,
              downloads: true,
              actions: { load: false, unload: false, remove: false, why: "" },
              in_menu: true,
            },
            {
              id: "node-b",
              label: "Node B",
              kind: "ollama",
              this_pc: false,
              downloads: true,
              actions: { load: false, unload: false, remove: false, why: "" },
              in_menu: true,
            },
          ],
          installed: [],
          models: [
            {
              id: "m1",
              name: "Llama Test",
              good_at: "General",
              model: "llama3:8b",
              source: "ollama",
              size_bytes: 1000,
              size_words: "1 GB",
              memory_words: "2 GB",
              fit: "fits",
              fit_words: "Fits",
              installed: false,
              can_download: true,
            },
          ],
        });
      }
      if (url.includes("/fleet/downloads")) return jsonResponse({ downloads: [] });
      if (url.includes("/models/size") && method === "POST") {
        return jsonResponse({
          name: "Llama Test",
          source: "ollama",
          size_bytes: 1000,
          size_words: "1 GB",
          size_from: "measured",
          free_after_words: "50 GB free",
          partial_words: "Ollama keeps partial files.",
          can_start: true,
          refusal: "",
        });
      }
      if (url.includes("/models/download") && method === "POST") {
        dlCalls += 1;
        if (dlCalls === 1) return dNodeAStart.promise;
        if (dlCalls === 2) return jsonResponse({ detail: "temporary refusal" }, 409);
        return jsonResponse({
          download: {
            id: "dl-fresh",
            node: "node-a",
            model: "llama3:8b",
            state: "downloading",
            percent: 5,
            words: "Downloading fresh",
          },
        });
      }
      if (url.includes("/fleet/speech-model")) return jsonResponse({}, 404);
      return jsonResponse({});
    });

    render(
      <EventsProvider>
        <ModelLibrary />
      </EventsProvider>,
    );

    // Ask size & start download on Node A.
    const dlBtn = await screen.findByTestId("library-download-m1");
    fireEvent.click(dlBtn);
    const confirmBtn = await screen.findByTestId("library-start-m1");
    fireEvent.click(confirmBtn);
    await waitFor(() => expect(dlCalls).toBe(1));

    // Switch Node A -> Node B -> Node A (ABA) while Node A download #1 is pending.
    const picker = screen.getByLabelText(/Model server/i);
    fireEvent.change(picker, { target: { value: "node-b" } });
    await waitFor(() => expect((picker as HTMLSelectElement).value).toBe("node-b"));
    fireEvent.change(picker, { target: { value: "node-a" } });
    await waitFor(() => expect((picker as HTMLSelectElement).value).toBe("node-a"));

    // Resolve stale Node A download #1 — must NOT add stale download card!
    await act(async () => {
      dNodeAStart.resolve(
        jsonResponse({
          download: {
            id: "dl-stale",
            node: "node-a",
            model: "llama3:8b",
            state: "downloading",
            percent: 1,
            words: "Stale download",
          },
        }),
      );
      await flushMicrotasks();
    });
    expect(screen.queryByText("Stale download")).toBeNull();

    // Rejection + retry on fresh Node A works cleanly.
    fireEvent.click(await screen.findByTestId("library-download-m1"));
    fireEvent.click(await screen.findByTestId("library-start-m1"));
    await screen.findByText(/temporary refusal/i);
    fireEvent.click(screen.getByTestId("library-start-m1"));
    await waitFor(() => expect(dlCalls).toBe(3));
    await act(async () => {
      await flushMicrotasks();
    });
  });
});

/* ========================================================================== */
/*  C22-D10: React 19 Passive Mount-Effect Preservation Across 5 Editors      */
/* ========================================================================== */

describe("C22-D10: Five interactive editors preserve early pre-passive-effect edits on mount", () => {
  it("BrowserPreview preserves early address input on mount and resets only on threadId change", async () => {
    installFetch(() => jsonResponse({ paired: false }));
    const { rerender } = render(
      <PrePassiveAction
        action={() => {
          setControlValue(
            document.querySelector<HTMLInputElement>('[data-testid="preview-address"]'),
            "http://localhost:3000",
          );
        }}
      >
        <BrowserPreview threadId="thread-1" seen={[]} />
      </PrePassiveAction>,
    );

    const input = screen.getByTestId("preview-address") as HTMLInputElement;
    expect(input.value).toBe("http://localhost:3000");

    // Genuine in-place thread switch resets draft.
    rerender(
      <PrePassiveAction action={() => {}}>
        <BrowserPreview threadId="thread-2" seen={[]} />
      </PrePassiveAction>,
    );
    await waitFor(() => {
      expect((screen.getByTestId("preview-address") as HTMLInputElement).value).toBe("");
    });
    await act(async () => {
      await flushMicrotasks();
    });
  });

  it("WaitFields preserves early unit pick on mount and resets only on data.index change", () => {
    const onChange = vi.fn();
    const baseData = {
      index: 1,
      name: "wait-step",
      agent: "wait",
      task: "",
      until: { time: { after_minutes: 60 } },
      timeout_minutes: 1440,
      on_timeout: "fail",
    };

    const { rerender } = render(
      <PrePassiveAction
        action={() => {
          setControlValue(
            document.querySelector<HTMLSelectElement>('select[aria-label="Stop waiting after, in"]'),
            "minutes",
          );
        }}
      >
        <WaitFields data={baseData as never} onChange={onChange} />
      </PrePassiveAction>,
    );

    const sel = screen.getByLabelText("Stop waiting after, in") as HTMLSelectElement;
    expect(sel.value).toBe("minutes");

    rerender(
      <PrePassiveAction action={() => {}}>
        <WaitFields data={{ ...baseData, index: 2 } as never} onChange={onChange} />
      </PrePassiveAction>,
    );
    expect((screen.getByLabelText("Stop waiting after, in") as HTMLSelectElement).value).toBe("days");
  });

  it("StructuredRoutingEditors RawJsonDisclosure preserves early invalid draft on mount and resets on external change", () => {
    const onChange = vi.fn();
    const { rerender } = render(
      <PrePassiveAction
        action={() => {
          setControlValue(
            document.querySelector<HTMLTextAreaElement>(
              '[data-testid="raw-json-input-routing_tiers_json"]',
            ),
            "{bad-json",
          );
        }}
      >
        <RoutingTiersEditor value='{"light":"m1"}' onChange={onChange} />
      </PrePassiveAction>,
    );

    const ta = screen.getByTestId("raw-json-input-routing_tiers_json") as HTMLTextAreaElement;
    expect(ta.value).toBe("{bad-json");
    expect(screen.getByRole("alert")).toBeTruthy();

    rerender(
      <PrePassiveAction action={() => {}}>
        <RoutingTiersEditor value='{"light":"m2"}' onChange={onChange} />
      </PrePassiveAction>,
    );
    expect((screen.getByTestId("raw-json-input-routing_tiers_json") as HTMLTextAreaElement).value).toContain(
      '"m2"',
    );
  });

  it("ContextWindowsEditor lazily initializes inlineDrafts, preserves early edit on mount, and resets on external change", () => {
    const onChange = vi.fn();
    const { rerender } = render(
      <PrePassiveAction
        action={() => {
          setControlValue(
            document.querySelector<HTMLInputElement>('input[aria-label="Tokens for gpt-5 (inline)"]'),
            "500",
          );
        }}
      >
        <ContextWindowsEditor value={{ "gpt-5": 200000 }} onChange={onChange} compact />
      </PrePassiveAction>,
    );

    const input = screen.getByLabelText("Tokens for gpt-5 (inline)") as HTMLInputElement;
    expect(input.value).toBe("500");

    rerender(
      <PrePassiveAction action={() => {}}>
        <ContextWindowsEditor value={{ "gpt-5": 128000 }} onChange={onChange} compact />
      </PrePassiveAction>,
    );
    expect((screen.getByLabelText("Tokens for gpt-5 (inline)") as HTMLInputElement).value).toBe(
      "128000",
    );
  });

  it("SettingRow preserves early invalid JSON draft on mount and resets on external value change", () => {
    const def: SchemaSetting = {
      key: "custom_map",
      label: "Custom map",
      group: "advanced",
      section: "models",
      type: "dict",
      default: {},
      help: "Custom dict",
    };
    const onChange = vi.fn();

    const { rerender } = render(
      <PrePassiveAction
        action={() => {
          setControlValue(document.querySelector<HTMLTextAreaElement>("textarea"), "{bad-json");
        }}
      >
        <SettingRow def={def} value={{ a: 1 }} changed={false} onChange={onChange} />
      </PrePassiveAction>,
    );

    const ta = document.querySelector<HTMLTextAreaElement>("textarea")!;
    expect(ta.value).toBe("{bad-json");

    rerender(
      <PrePassiveAction action={() => {}}>
        <SettingRow def={def} value={{ a: 2 }} changed={true} onChange={onChange} />
      </PrePassiveAction>,
    );
    expect(document.querySelector<HTMLTextAreaElement>("textarea")!.value).toContain('"a": 2');
  });
});

/* ========================================================================== */
/*  C22-D11: MultiHarnessTeamModal unmount & close/reopen actingRef lock      */
/* ========================================================================== */

describe("C22-D11: MultiHarnessTeamModal suppresses post-unmount callbacks and releases actingRef on close/reopen", () => {
  const makeTool = (id: string, label: string) => ({
    id,
    label,
    installed: true,
    ownSignIn: false,
    signedIn: true,
    version: "1.0.0",
    modes: [],
    hiddenModes: [],
    models: [],
    efforts: [],
    accounts: [],
    commands: [],
  });
  const TOOLS = [
    makeTool("claude", "Claude"),
    makeTool("codex", "Codex"),
    makeTool("pi", "Pi"),
    makeTool("antigravity", "Antigravity"),
  ];

  it("does not invoke onRunChange when /team/status settles after unmount", async () => {
    const dStatus = deferred<Response>();
    installFetch((url) => {
      if (url.includes("/team-presets")) return jsonResponse({ presets: [] });
      if (url.includes("/team/status")) return dStatus.promise;
      return jsonResponse({});
    });

    const onRunChange = vi.fn();
    const { unmount } = render(
      <MultiHarnessTeamModal
        open={true}
        sessionId="sess-1"
        folder="C:\\repo"
        tools={TOOLS as never}
        onClose={() => {}}
        onRunChange={onRunChange}
      />,
    );

    unmount();
    await act(async () => {
      dStatus.resolve(jsonResponse({ run: null }));
      await flushMicrotasks();
    });
    expect(onRunChange).not.toHaveBeenCalled();
  });

  it("releases actingRef on close/reopen + session switch and discards stale preset PUT", async () => {
    const dPut = deferred<Response>();
    let putCalls = 0;
    installFetch((url, _init, method) => {
      if (url.includes("/team-presets") && method === "PUT") {
        putCalls += 1;
        if (putCalls === 1) return dPut.promise;
        return jsonResponse({ presets: [] });
      }
      if (url.includes("/team-presets")) return jsonResponse({ presets: [] });
      if (url.includes("/team/status")) return jsonResponse({ run: null });
      return jsonResponse({});
    });

    const { rerender } = render(
      <MultiHarnessTeamModal
        open={true}
        sessionId="sess-1"
        folder="C:\\repo"
        tools={TOOLS as never}
        onClose={() => {}}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("multi-team-save-preset-toggle")).toBeTruthy();
    });

    // Open preset save form and start a pending PUT.
    fireEvent.click(screen.getByTestId("multi-team-save-preset-toggle"));
    fireEvent.change(screen.getByTestId("multi-team-preset-name"), {
      target: { value: "My Team" },
    });
    fireEvent.click(screen.getByTestId("multi-team-preset-save"));
    await waitFor(() => expect(putCalls).toBe(1));

    // Close modal and reopen on sess-3 while PUT #1 is still pending.
    rerender(
      <MultiHarnessTeamModal
        open={false}
        sessionId="sess-1"
        folder="C:\\repo"
        tools={TOOLS as never}
        onClose={() => {}}
      />,
    );
    rerender(
      <MultiHarnessTeamModal
        open={true}
        sessionId="sess-3"
        folder="C:\\repo"
        tools={TOOLS as never}
        onClose={() => {}}
      />,
    );

    const startBtn = (await screen.findByTestId("multi-team-start")) as HTMLButtonElement;
    expect(startBtn.disabled).toBe(false);

    // Resolving stale PUT #1 must not inject stale status text into reopened sess-3 modal.
    await act(async () => {
      dPut.resolve(jsonResponse({ presets: [] }));
      await flushMicrotasks();
    });
    expect(screen.queryByText(/Saved preset "My Team"/i)).toBeNull();
  });
});

/* ========================================================================== */
/*  C22-D12: DayRewind cross-day lock release, ABA isolation, rejection+retry */
/* ========================================================================== */

describe("C22-D12: DayRewind releases undo lock on day switch, blocks ABA clobber, and retries cleanly", () => {
  function dayPayload(date: string, changeId: string) {
    return {
      date,
      groups: [
        {
          source: { kind: "chat", name: "Chat", id: "c1", href: "/chat", started: null },
          rows: [
            {
              id: changeId,
              at: `${date}T10:00:00Z`,
              clock: "10:00",
              kind: "file_write",
              target: `${changeId}.txt`,
              what: `Edited ${changeId}`,
              state: "can",
              why: "",
              has_before_after: false,
            },
          ],
        },
      ],
      cannot: [],
      count: 1,
    };
  }

  it("unlocks Day B, prevents Day A -> Day B -> Day A ABA banner/reload clobber, and supports rejection+retry", async () => {
    const dUndoA = deferred<Response>();
    let dayReads = 0;
    let undoCalls = 0;

    installFetch((url, _init, method) => {
      if (url.includes("/changes/day")) {
        dayReads += 1;
        if (url.includes("date=2026-12-28")) {
          return jsonResponse(dayPayload("2026-12-28", "chg-B"));
        }
        return jsonResponse(dayPayload("2026-12-29", "chg-A"));
      }
      if (url.includes("/changes/undo") && method === "POST") {
        undoCalls += 1;
        if (undoCalls === 1) return dUndoA.promise;
        if (undoCalls === 2) return jsonResponse({ detail: "undo failed once" }, 500);
        return jsonResponse({
          reverted: [{ id: "chg-A", what: "Edited chg-A", ok: true, words: "Put back" }],
          skipped: [],
          words: "Put back 1 change.",
        });
      }
      return jsonResponse({});
    });

    const { rerender } = render(
      <EventsProvider>
        <DayRewind date="2026-12-29" onDate={() => {}} />
      </EventsProvider>,
    );

    const undoBtnA = await screen.findByTestId("day-change-undo");
    // Arm then trigger undo on Day A.
    fireEvent.click(undoBtnA);
    fireEvent.click(undoBtnA);
    await waitFor(() => expect(undoCalls).toBe(1));

    // Switch to Day B -> Undo button MUST NOT be disabled!
    rerender(
      <EventsProvider>
        <DayRewind date="2026-12-28" onDate={() => {}} />
      </EventsProvider>,
    );
    const undoBtnB = (await screen.findByTestId("day-change-undo")) as HTMLButtonElement;
    expect(undoBtnB.disabled).toBe(false);

    // Switch back to Day A (ABA).
    rerender(
      <EventsProvider>
        <DayRewind date="2026-12-29" onDate={() => {}} />
      </EventsProvider>,
    );
    await screen.findByText("Edited chg-A");
    const readsBeforeStaleSettle = dayReads;

    // Resolve stale Day A undo -> MUST NOT clobber banner or trigger spurious reload!
    await act(async () => {
      dUndoA.resolve(
        jsonResponse({
          reverted: [],
          skipped: [],
          words: "Stale Day A undo clobbered fresh Day A",
        }),
      );
      await flushMicrotasks();
    });
    expect(screen.queryByText("Stale Day A undo clobbered fresh Day A")).toBeNull();
    expect(dayReads).toBe(readsBeforeStaleSettle);

    // Rejection + retry on fresh Day A works cleanly.
    const freshUndoBtn = screen.getByTestId("day-change-undo");
    fireEvent.click(freshUndoBtn);
    fireEvent.click(freshUndoBtn);
    await screen.findByText(/undo failed once/i);

    fireEvent.click(screen.getByTestId("day-change-undo"));
    fireEvent.click(screen.getByTestId("day-change-undo"));
    await screen.findByText("Put back 1 change.");
  });
});

/* ========================================================================== */
/*  C22-D13: WorkflowDraftCard, NotificationsPage, TemplatesPage              */
/* ========================================================================== */

describe("C22-D13: Malformed payloads and post-unmount/ABA guards in WorkflowDraftCard, NotificationsPage, TemplatesPage", () => {
  it("WorkflowRunChip renders fallback prompt on waiting_json: null and isolates submitAnswer ABA", async () => {
    const dAnswer = deferred<Response>();
    installFetch((url, _init, method) => {
      if (url.includes("/answer") && method === "POST") return dAnswer.promise;
      if (url.includes("/workflows/runs/run-A")) {
        return jsonResponse({
          id: "run-A",
          status: "waiting",
          waiting_json: "null",
          outputs_json: "null",
        });
      }
      if (url.includes("/workflows/runs/run-B")) {
        return jsonResponse({
          id: "run-B",
          status: "waiting",
          waiting_json: JSON.stringify({ question: "Question B?" }),
          outputs_json: "null",
        });
      }
      return jsonResponse({});
    });

    const { rerender } = render(
      <EventsProvider>
        <WorkflowRunChip runId="run-A" name="wf-demo" events={[]} />
      </EventsProvider>,
    );

    await screen.findByText("This run needs your answer.");

    const input = screen.getByPlaceholderText(/reply|answer/i);
    fireEvent.change(input, { target: { value: "Yes proceed" } });
    fireEvent.keyDown(input, { key: "Enter" });

    // Switch run-A -> run-B -> run-A (ABA) while answer is pending.
    rerender(
      <EventsProvider>
        <WorkflowRunChip runId="run-B" name="wf-demo" events={[]} />
      </EventsProvider>,
    );
    await screen.findByText("Question B?");
    rerender(
      <EventsProvider>
        <WorkflowRunChip runId="run-A" name="wf-demo" events={[]} />
      </EventsProvider>,
    );
    await screen.findByText("This run needs your answer.");

    // Reject stale run-A answer — must NOT show error or corrupt fresh run-A!
    await act(async () => {
      dAnswer.reject(new Error("stale answer error"));
      await flushMicrotasks();
    });
    expect(screen.queryByText(/stale answer error/i)).toBeNull();
  });

  it("NotificationsPage survives non-array channels/types and suppresses post-unmount send and addChannel continuations", async () => {
    const dNotify = deferred<Response>();
    let notifyCalls = 0;
    installFetch((url, _init, method) => {
      if (url.includes("/comm/channels")) return jsonResponse({ channels: {} });
      if (url.includes("/comm/channel-types")) return jsonResponse({ types: {} });
      if (url.includes("/comm/notify") && method === "POST") {
        notifyCalls += 1;
        return dNotify.promise;
      }
      return jsonResponse({});
    });

    const view1 = render(<NotificationsPage />);
    const msgInput = await screen.findByLabelText("Message");
    fireEvent.change(msgInput, { target: { value: "Test ping" } });
    const form = msgInput.closest("form")!;
    fireEvent.submit(form);
    await waitFor(() => expect(notifyCalls).toBe(1));

    view1.unmount();
    await act(async () => {
      dNotify.resolve(jsonResponse({ results: [] }));
      await flushMicrotasks();
    });

    // Falsifiable post-unmount addChannel continuation check: unmounting while
    // POST /comm/channels is pending must suppress BOTH POST /comm/channels/<name>/test
    // AND extra GET /comm/channels reload.
    const dAdd = deferred<Response>();
    let addPostCalls = 0;
    let testPostCalls = 0;
    let channelsGets = 0;
    installFetch((url, _init, method) => {
      if (url.includes("/comm/channel-types")) {
        return jsonResponse({
          types: [
            {
              type: "slack",
              fields: [{ key: "webhook_url", label: "Webhook URL", secret: true }],
            },
          ],
        });
      }
      if (url.includes("/comm/channels/team-alerts/test") && method === "POST") {
        testPostCalls += 1;
        return jsonResponse({ name: "team-alerts", ok: true });
      }
      if (url.includes("/comm/channels") && method === "POST") {
        addPostCalls += 1;
        return dAdd.promise;
      }
      if (url.includes("/comm/channels")) {
        channelsGets += 1;
        return jsonResponse({ channels: [] });
      }
      return jsonResponse({});
    });

    const view2 = render(<NotificationsPage />);
    fireEvent.click(await screen.findByRole("button", { name: /Add destination/i }));
    fireEvent.click(await screen.findByText("Slack"));
    const nameInput = screen.getByLabelText("Destination name");
    fireEvent.change(nameInput, { target: { value: "team-alerts" } });
    fireEvent.submit(nameInput.closest("form")!);

    await waitFor(() => expect(addPostCalls).toBe(1));
    const channelsGetsBefore = channelsGets;
    view2.unmount();

    await act(async () => {
      dAdd.resolve(jsonResponse({ ok: true }));
      await flushMicrotasks();
    });
    expect(testPostCalls).toBe(0);
    expect(channelsGets).toBe(channelsGetsBefore);
  });

  it("TemplatesPage survives non-array templates/starters/suggestions and suppresses post-unmount addStarter", async () => {
    const dPost = deferred<Response>();
    let templatesGets = 0;
    installFetch((url, _init, method) => {
      if (url.includes("/templates/starters")) {
        return jsonResponse({
          starters: [
            {
              id: "st-1",
              name: "Starter One",
              task: "Summarize mail",
              description: "Daily",
              agent_type: "builder",
            },
          ],
        });
      }
      if (url.includes("/templates/suggestions")) return jsonResponse({ suggestions: {} });
      if (url.includes("/templates") && method === "POST") return dPost.promise;
      if (url.includes("/templates")) {
        templatesGets += 1;
        return jsonResponse({ templates: {} });
      }
      if (url.includes("/agents")) return jsonResponse({ builtin: {}, dynamic: {} });
      if (url.includes("/models")) return jsonResponse({ models: [] });
      return jsonResponse({});
    });

    const { unmount } = render(<TemplatesPage />);
    const addBtn = await screen.findByRole("button", { name: /^Add$/i });
    const getsBefore = templatesGets;
    fireEvent.click(addBtn);
    unmount();
    await act(async () => {
      dPost.resolve(jsonResponse({ ok: true }));
      await flushMicrotasks();
    });
    expect(templatesGets).toBe(getsBefore);
  });
});

/* ========================================================================== */
/*  C22-D14: RestHookups & SuggestedSkills                                    */
/* ========================================================================== */

describe("C22-D14: RestHookups and SuggestedSkills malformed payloads, a11y, validation, and unmount safety", () => {
  it("RestHookups handles required_secrets: null, sets type=button, rejects non-object JSON config, and suppresses post-unmount reload", async () => {
    let configCalls = 0;
    let enableCalls = 0;
    let integGets = 0;
    const dEnable = deferred<Response>();
    installFetch((url, _init, method) => {
      if (url.includes("/integrations/svc-1/configure") && method === "POST") {
        configCalls += 1;
        return jsonResponse({ ok: true });
      }
      if (url.includes("/integrations/svc-1/enable") && method === "POST") {
        enableCalls += 1;
        return dEnable.promise;
      }
      if (url.includes("/integrations")) {
        integGets += 1;
        return jsonResponse({
          integrations: [
            {
              id: "svc-1",
              kind: "rest",
              display_name: "Acme CRM",
              enabled: true,
              configured: true,
              required_secrets: null,
              config: { base_url: "https://api.example.com" },
            },
          ],
        });
      }
      return jsonResponse({});
    });

    const { container, unmount } = render(<RestHookups />);
    await screen.findByText("Acme CRM");

    // Open Configure and verify EVERY button has type="button".
    fireEvent.click(screen.getByRole("button", { name: /Configure/i }));
    const buttons = Array.from(container.querySelectorAll("button"));
    expect(buttons.length).toBeGreaterThanOrEqual(5);
    for (const btn of buttons) {
      expect(btn.getAttribute("type")).toBe("button");
    }

    // Typing "null" or "[]" into Config (JSON) is rejected without calling POST /configure.
    const ta = screen.getByLabelText("Config (JSON)");
    fireEvent.change(ta, { target: { value: "null" } });
    fireEvent.click(screen.getByRole("button", { name: /Save config/i }));
    await screen.findByText("Config must be a JSON object.");
    expect(configCalls).toBe(0);

    fireEvent.change(ta, { target: { value: "[]" } });
    fireEvent.click(screen.getByRole("button", { name: /Save config/i }));
    await screen.findByText("Config must be a JSON object.");
    expect(configCalls).toBe(0);

    // Valid object config saves cleanly.
    fireEvent.change(ta, { target: { value: '{"base_url":"https://api.example.com"}' } });
    fireEvent.click(screen.getByRole("button", { name: /Save config/i }));
    await screen.findByText("Configuration saved.");
    expect(configCalls).toBe(1);

    // Post-unmount enable resolves without triggering onChanged() -> GET /integrations reload.
    fireEvent.click(screen.getByRole("button", { name: /Disable/i }));
    await waitFor(() => expect(enableCalls).toBe(1));
    await flushMicrotasks();
    const integGetsBefore = integGets;
    unmount();
    await act(async () => {
      dEnable.resolve(jsonResponse({ ok: true }));
      await flushMicrotasks();
    });
    expect(integGets).toBe(integGetsBefore);
  });

  it("SuggestedSkills survives non-array proposals and suppresses post-unmount onRefresh/onSkillsChanged", async () => {
    const dDistill = deferred<Response>();
    installFetch((url, _init, method) => {
      if (url.includes("/skills/learning/distill") && method === "POST") return dDistill.promise;
      return jsonResponse({});
    });

    const onRefresh = vi.fn();
    const onSkillsChanged = vi.fn();
    const { unmount } = render(
      <SuggestedSkills
        overview={
          {
            enabled: true,
            auto_approve: false,
            proposals: {} as unknown as [],
            pending_candidates: 0,
          } as never
        }
        onRefresh={onRefresh}
        onSkillsChanged={onSkillsChanged}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /Distill now/i }));
    unmount();

    await act(async () => {
      dDistill.resolve(jsonResponse({ distilled: 2 }));
      await flushMicrotasks();
    });
    expect(onRefresh).not.toHaveBeenCalled();
    expect(onSkillsChanged).not.toHaveBeenCalled();
  });
});

/* ========================================================================== */
/*  C22-D15: SchedulesPage, BackgroundLayer, DocCanvas                        */
/* ========================================================================== */

describe("C22-D15: SchedulesPage payload_json null, BackgroundLayer battery/race, DocCanvas recheckWord", () => {
  it("SchedulesPage handles payload_json: null and non-array rehearsals, and suppresses post-unmount runNow reload", async () => {
    const dRun = deferred<Response>();
    let runCalls = 0;
    let schedGets = 0;
    installFetch((url, _init, method) => {
      if (url.includes("/schedules/s-null/run") && method === "POST") {
        runCalls += 1;
        return dRun.promise;
      }
      if (url.includes("/schedules")) {
        schedGets += 1;
        return jsonResponse({
          schedules: [
            {
              name: "s-null",
              kind: "task",
              cron: "0 9 * * *",
              enabled: true,
              payload_json: "null",
            },
          ],
        });
      }
      if (url.includes("/rehearsals")) return jsonResponse({ rehearsals: {} });
      if (url.includes("/projects")) return jsonResponse({ projects: [] });
      if (url.includes("/comm/channels")) return jsonResponse({ channels: [] });
      if (url.includes("/workflows")) return jsonResponse({ workflows: [] });
      if (url.includes("/skills")) return jsonResponse({ skills: [] });
      if (url.includes("/agents")) return jsonResponse({ builtin: ["builder"], dynamic: [] });
      if (url.includes("/safety/emergency-stop")) return jsonResponse({ active: false });
      return jsonResponse({});
    });

    const { unmount } = render(<SchedulesPage />);
    await screen.findByText("s-null");

    // Trigger Run now via the row menu, assert POST fired, unmount while in flight,
    // then resolve and assert GET /schedules reload is suppressed.
    fireEvent.click(screen.getByTestId("schedule-more-s-null"));
    fireEvent.click(await screen.findByTestId("schedule-run-now-s-null"));
    await waitFor(() => expect(runCalls).toBe(1));
    await flushMicrotasks();
    const schedGetsBefore = schedGets;

    unmount();
    await act(async () => {
      dRun.resolve(jsonResponse({ ran: "s-null", last_status: "ok", last_detail: "" }));
      await flushMicrotasks();
    });
    expect(schedGets).toBe(schedGetsBefore);
  });

  it("BackgroundLayer prevents post-unmount BatteryManager listener leak and orders overlapping listBackgrounds", async () => {
    interface TestBattery {
      charging: boolean;
      addEventListener: (t: string, f: () => void) => void;
      removeEventListener: (t: string, f: () => void) => void;
    }
    const dBattery = deferred<TestBattery>();
    const addListenerSpy = vi.fn();
    const removeListenerSpy = vi.fn();
    const fakeBattery: TestBattery = {
      charging: false,
      addEventListener: addListenerSpy,
      removeEventListener: removeListenerSpy,
    };
    const nav = navigator as Navigator & { getBattery?: () => Promise<TestBattery> };
    const origGetBattery = nav.getBattery;
    nav.getBattery = () => dBattery.promise;

    try {
      const { unmount } = render(<BackgroundLayer />);
      unmount();
      await act(async () => {
        dBattery.resolve(fakeBattery);
        await flushMicrotasks();
      });
      expect(addListenerSpy).not.toHaveBeenCalled();

      // Overlapping listBackgrounds race: slow #1 returns ready, fast #2 returns absent -> stays absent.
      const dBg1 = deferred<Response>();
      const dBg2 = deferred<Response>();
      let bgCalls = 0;
      installFetch((url, _init, method) => {
        if (url.includes("/backgrounds/ping") && method === "POST") {
          return jsonResponse({ ok: true });
        }
        if (url.includes("/backgrounds")) {
          bgCalls += 1;
          return bgCalls === 1 ? dBg1.promise : dBg2.promise;
        }
        return jsonResponse({});
      });

      localStorage.setItem(
        PALETTES_KEY,
        JSON.stringify([
          {
            id: "custom-c22",
            name: "C22 Theme",
            accent: "#22d3ee",
            surface: "cool",
            mode: "dark",
            background: { id: "aurora", motion: "still" },
          },
        ]),
      );
      document.documentElement.dataset.theme = "custom-c22";
      document.documentElement.dataset.scheme = "dark";
      nav.getBattery = () => Promise.resolve(fakeBattery);

      const view = render(<BackgroundLayer />);
      await waitFor(() => expect(bgCalls).toBe(1));
      // Mirror a real mutation (e.g. download/delete) that invalidates GET coalescing before emitting BACKGROUNDS_EVENT.
      await post("/backgrounds/ping", {});
      act(() => {
        window.dispatchEvent(new Event(BACKGROUNDS_EVENT));
      });
      await waitFor(() => expect(bgCalls).toBe(2));

      // Fast #2 settles first with absent (non-array safe too).
      await act(async () => {
        dBg2.resolve(jsonResponse({ backgrounds: [{ id: "aurora", state: "absent" }] }));
        await flushMicrotasks();
      });
      // Stale #1 settles later with ready — MUST NOT mount iframe!
      await act(async () => {
        dBg1.resolve(jsonResponse({ backgrounds: [{ id: "aurora", state: "ready" }] }));
        await flushMicrotasks();
      });
      expect(view.container.querySelector("iframe")).toBeNull();
      view.unmount();
    } finally {
      if (origGetBattery === undefined) {
        delete nav.getBattery;
      } else {
        nav.getBattery = origGetBattery;
      }
    }
  });

  it("DocCanvas recheckWord does not clobber Doc B when stale Doc A focus check resolves late", async () => {
    const dRecheckA = deferred<Response>();
    let docABlockCalls = 0;

    const treeA = {
      path: "C:\\docs\\docA.docx",
      kind: "docx",
      sha256: "sha-a",
      open_in_word: true,
      blocks: [{ id: "b1", type: "paragraph", text: "Doc A content" }],
    };
    const treeB = {
      path: "C:\\docs\\docB.docx",
      kind: "docx",
      sha256: "sha-b",
      open_in_word: false,
      blocks: [{ id: "b2", type: "paragraph", text: "Doc B content" }],
    };

    installFetch((url) => {
      if (url.includes("/documents/blocks") && url.includes("docA.docx")) {
        docABlockCalls += 1;
        return docABlockCalls === 1 ? jsonResponse(treeA) : dRecheckA.promise;
      }
      if (url.includes("/documents/blocks") && url.includes("docB.docx")) {
        return jsonResponse(treeB);
      }
      if (url.includes("/documents/versions")) return jsonResponse({ versions: [] });
      return jsonResponse({});
    });

    const { rerender } = render(
      <EventsProvider>
        <DocCanvas path="C:\\docs\\docA.docx" onClose={() => {}} />
      </EventsProvider>,
    );

    await screen.findByText("Doc A content");

    // Fire window.focus while Doc A is open_in_word -> triggers recheckWord (pending dRecheckA).
    act(() => {
      window.dispatchEvent(new Event("focus"));
    });
    await waitFor(() => expect(docABlockCalls).toBe(2));

    // Switch to Doc B and let Doc B load.
    rerender(
      <EventsProvider>
        <DocCanvas path="C:\\docs\\docB.docx" onClose={() => {}} />
      </EventsProvider>,
    );
    await screen.findByText("Doc B content");

    // Resolve stale Doc A recheckWord — MUST NOT clobber Doc B!
    await act(async () => {
      dRecheckA.resolve(jsonResponse({ ...treeA, open_in_word: false }));
      await flushMicrotasks();
    });
    expect(screen.getByText("Doc B content")).toBeTruthy();
    expect(screen.queryByText("Doc A content")).toBeNull();
  });
});
