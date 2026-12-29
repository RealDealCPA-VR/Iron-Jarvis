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
// `chrome.*` and no picker (those are the add-on's).
//
// Next leaps 07-c: and the add-on's own recorder (`content/recorder.ts`), so a
// task can be recorded in the Jarvis browser itself. `record_start` starts it in
// this document (idempotent: the daemon sends it after every load); each step
// the person takes goes to Iron Jarvis AS IT HAPPENS through the binding the
// daemon installs in this world (`RECORD_BINDING`, a CDP `Runtime.addBinding`),
// so a click that leaves the page is not lost with the document. Without the
// binding a step waits in `queued` for `record_take`. `record_stop` stops it.
// What a step says is the recorder's: an element's role and name, never what
// was typed.

import {
  METHOD_CLICK,
  METHOD_GET_ELEMENTS,
  METHOD_PRESS_KEY,
  METHOD_READ_PAGE,
  METHOD_SCROLL,
  METHOD_TYPE_TEXT,
  RECORDING_MAX_STEPS,
} from "../protocol";
import { BridgeError } from "../bridge/errors";
import { click, pressKey, requireSameOrigin, resolveTarget, scroll, typeText } from "./actions";
import { registry } from "./elements";
import {
  isRecording,
  setRecordingSinks,
  startRecording,
  stopRecording,
  whileActing,
  type RecordedStep,
} from "./recorder";
import { isSensitiveField } from "./scrub";
import { getElements, readPage } from "./snapshot";

/** The one global the daemon calls, on the isolated world only. */
const ENTRY = "__ironJarvisManaged";

/** The mark the daemon reads on a refused password or payment field
 *  (`managed_backend.SENSITIVE_FIELD_MARK`). */
const SENSITIVE_FIELD_MARK = "sensitive_field";

/**
 * 07-a review: the Jarvis browser never types into a password or payment field,
 * whatever target named it. A css selector resolves to no row the daemon read, so
 * the daemon cannot always tell; the field itself is looked at here, before
 * anything is typed. Nothing else changes: `typeText` resolves the same target.
 */
function refuseSensitiveField(params: Record<string, unknown>): void {
  requireSameOrigin(params);
  const resolved = resolveTarget(
    params["target"] as Record<string, unknown> | undefined,
    (params["snapshot_id"] as string | undefined) ?? null,
  );
  if (isSensitiveField(resolved.node)) {
    throw new BridgeError("PERMISSION_DENIED", { [SENSITIVE_FIELD_MARK]: true });
  }
}

/** The binding the daemon installs in this world (`managed_backend.RECORD_BINDING`). */
const RECORD_BINDING = "__ironJarvisRecordStep";
/** The page reader's own recording operations (not wire methods). */
const RECORD_START = "record_start";
const RECORD_TAKE = "record_take";
const RECORD_STOP = "record_stop";

/** One step and the page it was taken on (scheme, host and path are all the
 *  daemon keeps of it). */
interface SentStep {
  step: RecordedStep;
  url: string;
}

/** Steps with no binding to go to, until `record_take`. */
const queued: SentStep[] = [];
let idleStopped = false;

/** Strip credentials, query strings, and fragments before transmitting or queueing a step URL (C21-A14). */
function cleanPageUrl(raw: string): string {
  try {
    const parsed = new URL(raw);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return "";
    }
    return `${parsed.origin}${parsed.pathname}`;
  } catch {
    return "";
  }
}

function sendStep(step: RecordedStep): void {
  const sent: SentStep = { step, url: cleanPageUrl(String(location.href)) };
  const binding = (globalThis as unknown as Record<string, unknown>)[RECORD_BINDING];
  if (typeof binding === "function") {
    (binding as (payload: string) => void)(JSON.stringify(sent));
    return;
  }
  if (queued.length < RECORDING_MAX_STEPS) {
    queued.push(sent);
  }
}

function takeQueued(): SentStep[] {
  return queued.splice(0, queued.length);
}

function recordOp(op: string): Record<string, unknown> | null {
  switch (op) {
    case RECORD_START:
      setRecordingSinks(sendStep, () => {
        idleStopped = true;
      });
      return { ...startRecording(), recording: isRecording() };
    case RECORD_TAKE:
      return { steps: takeQueued(), recording: isRecording(), idle: idleStopped };
    case RECORD_STOP: {
      const stopped = stopRecording();
      return { ...stopped, steps: takeQueued() };
    }
    default:
      return null;
  }
}

type Failure = { code: string; fmt: Record<string, unknown> };
type Reply = { ok: true; result: Record<string, unknown> } | { ok: false; failure: Failure };

function run(op: string, raw: unknown): Record<string, unknown> {
  const params = { ...((raw as Record<string, unknown> | null) ?? {}) };
  const recorded = recordOp(op);
  if (recorded !== null) {
    return recorded;
  }
  switch (op) {
    case METHOD_READ_PAGE:
      return { ...readPage(params) };
    case METHOD_GET_ELEMENTS:
      return { ...getElements(params) };
    case METHOD_CLICK:
      return whileActing(() => ({ ...click(params) }));
    case METHOD_TYPE_TEXT:
      refuseSensitiveField(params);
      return whileActing(() => ({ ...typeText(params) }));
    case METHOD_PRESS_KEY:
      return whileActing(() => ({ ...pressKey(params) }));
    case METHOD_SCROLL:
      return whileActing(() => ({ ...scroll(params) }));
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
