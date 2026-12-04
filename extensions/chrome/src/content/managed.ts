// The Jarvis browser's page reader (idea 07, phase 07-a): the add-on's OWN page
// code, built from the same files as `content.js`, for the browser Iron Jarvis
// keeps for itself (`browser/managed_backend.py`).
//
// That browser has no add-on in it (a second add-on connection would replace the
// user's own pairing, and branded Edge may not accept one on the command line), so
// the daemon evaluates THIS bundle in an isolated world of the page (a CDP
// `Page.createIsolatedWorld`): the page's own scripts share the DOM with it but not
// its globals, so a page cannot reach in and change what it reports, and a field's
// value is never read (scrub.ts, as in the add-on).
//
// It installs ONE function on the isolated world's global object and answers the
// six page operations exactly as `content/index.ts` does, synchronously, with the
// same `{ ok, result }` / `{ ok: false, failure }` shape. Nothing else: no
// `chrome.*`, no recorder, no picker (those are the add-on's).

import {
  METHOD_CLICK,
  METHOD_GET_ELEMENTS,
  METHOD_PRESS_KEY,
  METHOD_READ_PAGE,
  METHOD_SCROLL,
  METHOD_TYPE_TEXT,
} from "../protocol";
import { BridgeError } from "../bridge/errors";
import { click, pressKey, scroll, typeText } from "./actions";
import { registry } from "./elements";
import { getElements, readPage } from "./snapshot";

/** The one global the daemon calls, on the isolated world only. */
const ENTRY = "__ironJarvisManaged";

type Failure = { code: string; fmt: Record<string, unknown> };
type Reply = { ok: true; result: Record<string, unknown> } | { ok: false; failure: Failure };

function run(op: string, raw: unknown): Record<string, unknown> {
  const params = { ...((raw as Record<string, unknown> | null) ?? {}) };
  switch (op) {
    case METHOD_READ_PAGE:
      return { ...readPage(params) };
    case METHOD_GET_ELEMENTS:
      return { ...getElements(params) };
    case METHOD_CLICK:
      return { ...click(params) };
    case METHOD_TYPE_TEXT:
      return { ...typeText(params) };
    case METHOD_PRESS_KEY:
      return { ...pressKey(params) };
    case METHOD_SCROLL:
      return { ...scroll(params) };
    default:
      throw new BridgeError("EXTENSION_ERROR", {
        detail: `the Jarvis browser's page reader does not implement ${op || "(no operation)"}`,
      });
  }
}

function failureOf(err: unknown): Failure {
  if (err instanceof BridgeError) {
    return { code: err.code, fmt: { ...err.fmt } };
  }
  const detail = err instanceof Error ? err.message : String(err);
  return { code: "EXTENSION_ERROR", fmt: { detail: detail || "the page reader failed without saying why" } };
}

function install(): void {
  const world = globalThis as unknown as Record<string, unknown>;
  if (typeof world[ENTRY] === "function") {
    return;
  }
  // Watch the document from the first install, as the add-on does: a page that
  // mutates before the first read has already moved, and page_version says so.
  registry.observe();
  world[ENTRY] = (op: string, params: unknown): Reply => {
    try {
      return { ok: true, result: run(String(op || ""), params) };
    } catch (err) {
      return { ok: false, failure: failureOf(err) };
    }
  };
}

install();
