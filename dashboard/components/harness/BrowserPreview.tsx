"use client";

/**
 * The IJ harness session's BROWSER pane (v1.369.0, plan Phase 6).
 *
 * The plan's decision: "a preview of a page on this PC or the user's network
 * (a dev server), with an address box; the paired browser stays the agent's
 * tool for real browsing and is named in the pane when it is paired."
 *
 * HONEST BY CONSTRUCTION: nothing is previewed until there is an address —
 * typed by the user, or one the session's own output printed (a dev server's
 * "Local: http://localhost:5173/", read off the transcript, lib/buildSessions
 * `addressesIn`), offered as a press, never opened on its own. Only an
 * address on this PC or the user's own network opens here (isPreviewAddress);
 * a page that refuses to be framed shows blank, so "Open in a new tab" is
 * always beside it. The paired browser is read from GET /browser/status (a
 * route documented never to fail).
 *
 * v1.376.0 review: a Build session NEVER uses the paired browser (its tools
 * are not armed in a harness turn — the agent works in its own invisible
 * Edge, shown above). The old line said a paired browser let "the session
 * browse the web with it", and that an unpaired one meant it could not —
 * both untrue here. A paired browser is still named, with what is true;
 * nothing is said when none is paired (there is nothing to set up for Build).
 */

import { useEffect, useRef, useState, type FormEvent } from "react";
import { ExternalLink, Globe, MousePointerClick, RefreshCw } from "lucide-react";
import { ApiError, get } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { isPreviewAddress } from "@/lib/buildSessions";
import { safeExternalUrl } from "@/lib/safeExternalUrl";
import {
  agentHeadline,
  agentShotSrc,
  closedWords,
  decodeAgentBrowserView,
  viewTime,
  type AgentBrowserView,
} from "@/lib/agentBrowser";

const PREVIEW_PREFIX = "ij.build.preview.";

function normalizePreviewAddress(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return "";
  const safe = safeExternalUrl(trimmed);
  if (!safe || !isPreviewAddress(safe)) return "";
  return safe === `${trimmed}/` ? trimmed : safe;
}

/** The address this window last previewed for the session — re-checked on
 *  read: it loads in a frame with no press, so a saved value that is not a
 *  page on this PC or the user's network (storage is writable by anything
 *  on this origin) never loads on its own (v1.369.0 review). */
function readAddress(threadId: string): string {
  try {
    const saved = window.localStorage.getItem(PREVIEW_PREFIX + threadId) ?? "";
    return saved ? normalizePreviewAddress(saved) : "";
  } catch {
    return "";
  }
}

/** v1.371.0: the address this window's Browser pane shows for a session —
 *  sent with every message (`preview_url`) so the agent knows which page the
 *  user is looking at, and may screenshot that dev server without asking
 *  (harness/page_shot). Re-checked like every read: only a page on this PC
 *  or the user's network ever leaves. */
export function previewAddressFor(threadId: string): string {
  return readAddress(threadId);
}

/** 29-b (review 1): the Session tab's "Open in the Browser pane" for a
 *  sealed room's page door: the pane opens on this address when it is shown
 *  next (re-checked: only a page on this PC or the user's network). False
 *  when the address is not one. */
export function showInBrowserPane(threadId: string, url: string): boolean {
  const safe = normalizePreviewAddress(url);
  if (!safe) return false;
  writeAddress(threadId, safe);
  return true;
}

function writeAddress(threadId: string, url: string): void {
  try {
    if (url) window.localStorage.setItem(PREVIEW_PREFIX + threadId, url);
    else window.localStorage.removeItem(PREVIEW_PREFIX + threadId);
  } catch {
    /* private mode — the address lasts this visit */
  }
}

interface PairedBrowser {
  paired: boolean;
  name: string;
}

/**
 * v1.376.0 (IJ harness part 2, Phase 5): WHAT THE AGENT LAST SAW. The agent
 * drives its own invisible Edge (harness/page_browser); this block says where
 * it is ("The agent is on localhost:5173/cart") and shows the picture taken
 * after its last action. Read when the pane opens, when one of the session's
 * page steps finishes (`pageSteps` grows) and when a turn ends (`refreshKey`)
 * — never on a timer. An older daemon (no such route) shows nothing.
 */
export function AgentBrowserView({
  threadId,
  refreshKey = 0,
  pageSteps = 0,
}: {
  threadId: string;
  refreshKey?: number;
  pageSteps?: number;
}) {
  const epoch = useDaemonEpoch();
  // Keyed by threadId so switching sessions never flashes the prior session's screenshot.
  const [loaded, setLoaded] = useState<{ threadId: string; view: AgentBrowserView | null } | null>(null);
  const [goneFor, setGoneFor] = useState<string | null>(null);

  useEffect(() => {
    setGoneFor((cur) => (cur === threadId ? cur : null));
    setLoaded((cur) => (cur && cur.threadId === threadId ? cur : null));
  }, [threadId]);

  useEffect(() => {
    let live = true;
    get<unknown>(`/build/sessions/${encodeURIComponent(threadId)}/browser`)
      .then((raw) => {
        if (!live) return;
        setGoneFor(null);
        setLoaded({ threadId, view: decodeAgentBrowserView(raw) });
      })
      .catch((err) => {
        if (!live) return;
        // Permanently suppress only for 404 (older daemon or deleted session);
        // transient 500/offline recovers automatically on the next daemon epoch.
        if (err instanceof ApiError && err.status === 404) {
          setGoneFor(threadId);
        }
      });
    return () => {
      live = false;
    };
  }, [threadId, refreshKey, pageSteps, epoch]);

  const gone = goneFor === threadId;
  const view = loaded && loaded.threadId === threadId ? loaded.view : undefined;

  if (gone || view === undefined) return null;
  if (view === null) {
    return (
      <p data-testid="agent-browser-empty" className="flex items-center gap-1.5 text-[12px] text-zinc-500">
        <MousePointerClick size={12} aria-hidden className="shrink-0" />
        The agent has not opened a page in its own browser in this session.
      </p>
    );
  }
  const head = agentHeadline(view);
  const closed = closedWords(view);
  const time = viewTime(view.at);
  return (
    <section
      data-testid="agent-browser"
      data-open={view.open ? "true" : "false"}
      aria-label="The agent's browser"
      className="min-w-0 space-y-1.5 border-b hairline pb-3"
    >
      <p data-testid="agent-browser-where" className="flex min-w-0 items-center gap-1.5 text-[13px] text-zinc-300">
        <MousePointerClick size={13} aria-hidden className="shrink-0 text-zinc-500" />
        <span className="min-w-0 truncate">
          {head.lead}{" "}
          <span className={view.where ? "font-mono text-zinc-100" : "text-zinc-100"}>{head.place}</span>
        </span>
      </p>
      {view.note ? (
        <p data-testid="agent-browser-note" className="text-[12px] text-tone-warn">
          {view.note}
        </p>
      ) : null}
      {view.shot ? (
        // eslint-disable-next-line @next/next/no-img-element -- a picture the daemon serves, never optimised
        <img
          data-testid="agent-browser-shot"
          src={agentShotSrc(threadId, view.shotAt)}
          alt={`What the agent's browser showed${view.where ? ` on ${view.where}` : ""}`}
          className="h-auto w-full rounded-lg border hairline"
        />
      ) : null}
      <p data-testid="agent-browser-when" className="text-[12px] text-zinc-500">
        {closed || (time ? `Updated at ${time}.` : "")}
      </p>
    </section>
  );
}

export function BrowserPreview({
  threadId,
  seen,
  refreshKey = 0,
  pageSteps = 0,
}: {
  threadId: string;
  seen: readonly string[];
  refreshKey?: number;
  pageSteps?: number;
}) {
  const [address, setAddress] = useState(() => readAddress(threadId));
  const [draft, setDraft] = useState(() => readAddress(threadId));
  const [problem, setProblem] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [browser, setBrowser] = useState<PairedBrowser | null>(null);
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  const statusLoadedRef = useRef(false);
  const [statusRetrySeq, setStatusRetrySeq] = useState(0);
  const prevThreadIdRef = useRef(threadId);

  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (!statusLoadedRef.current) setStatusRetrySeq((n) => n + 1);
  }, [epoch]);

  useEffect(() => {
    if (prevThreadIdRef.current === threadId) return;
    prevThreadIdRef.current = threadId;
    const saved = readAddress(threadId);
    setAddress(saved);
    setDraft(saved);
    setProblem(null);
  }, [threadId]);

  useEffect(() => {
    let live = true;
    const ac = statusRetrySeq > 0 && typeof AbortController !== "undefined" ? new AbortController() : null;
    const req = ac
      ? get<{ paired?: unknown; connected?: unknown; browser_name?: unknown; browser_version?: unknown }>(
          "/browser/status",
          { signal: ac.signal },
        )
      : get<{ paired?: unknown; connected?: unknown; browser_name?: unknown; browser_version?: unknown }>(
          "/browser/status",
        );
    req
      .then((s) => {
        if (!live) return;
        statusLoadedRef.current = true;
        const name = [s.browser_name, s.browser_version].filter((x) => typeof x === "string" && x).join(" ");
        setBrowser({ paired: s.paired === true, name });
      })
      .catch(() => {
        if (!live) return;
        statusLoadedRef.current = false;
        setBrowser(null); // unknown: say nothing rather than guess
      });
    return () => {
      live = false;
      ac?.abort();
    };
  }, [statusRetrySeq]);

  function open(url: string) {
    const clean = url.trim();
    if (!clean) {
      setAddress("");
      writeAddress(threadId, "");
      setProblem(null);
      return;
    }
    const safe = normalizePreviewAddress(clean);
    if (!safe) {
      setProblem("Only a page on this PC or your own network opens here, such as http://localhost:3000.");
      return;
    }
    setProblem(null);
    setAddress(safe);
    setDraft(safe);
    writeAddress(threadId, safe);
    setReload((n) => n + 1);
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    open(draft);
  }

  return (
    <div data-testid="browser-preview" className="flex h-full min-h-0 flex-col gap-2">
      <AgentBrowserView threadId={threadId} refreshKey={refreshKey} pageSteps={pageSteps} />
      <form onSubmit={onSubmit} className="flex min-w-0 items-center gap-1.5">
        <label htmlFor={`preview-address-${threadId}`} className="sr-only">
          Address to preview
        </label>
        <input
          id={`preview-address-${threadId}`}
          data-testid="preview-address"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="http://localhost:3000"
          inputMode="url"
          className="min-w-0 flex-1 rounded-lg border hairline bg-transparent px-2.5 py-1.5 font-mono text-[12px] text-zinc-200 outline-none placeholder:text-zinc-600 focus:border-accent/50"
        />
        <button
          type="submit"
          data-testid="preview-open"
          className="inline-flex h-8 shrink-0 items-center rounded-lg px-2.5 text-[12px] text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
        >
          Open
        </button>
        {address ? (
          <button
            type="button"
            aria-label="Reload the preview"
            title="Reload the preview"
            onClick={() => setReload((n) => n + 1)}
            className="grid h-8 w-8 shrink-0 place-items-center rounded-lg text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
          >
            <RefreshCw size={13} />
          </button>
        ) : null}
      </form>
      {problem ? (
        <p role="alert" className="text-[12px] text-tone-warn">
          {problem}
        </p>
      ) : null}
      {address ? (
        <>
          <a
            href={address}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex w-fit items-center gap-1 text-[12px] text-zinc-500 hover:text-accent-soft"
          >
            <ExternalLink size={12} aria-hidden /> Open in a new tab
          </a>
          <iframe
            key={`${address}#${reload}`}
            data-testid="preview-frame"
            title={`Preview of ${address}`}
            src={address}
            referrerPolicy="no-referrer"
            sandbox="allow-scripts allow-same-origin allow-forms allow-popups"
            className="min-h-[240px] w-full flex-1 rounded-lg border hairline"
          />
        </>
      ) : (
        <div data-testid="preview-empty" className="space-y-2 py-2">
          <p className="text-[13px] text-zinc-400">
            Nothing to preview yet. When a dev server runs for this folder, open its address here.
          </p>
          {seen.length ? (
            <div className="space-y-1">
              <p className="text-[12px] text-zinc-500">Seen in this session:</p>
              {seen.map((url) => (
                <button
                  key={url}
                  type="button"
                  data-testid="preview-seen"
                  onClick={() => open(url)}
                  className="block max-w-full truncate rounded-md px-1.5 py-0.5 text-left font-mono text-[12px] text-accent-soft hover:bg-white/[0.06]"
                >
                  {url}
                </button>
              ))}
            </div>
          ) : null}
        </div>
      )}
      {browser?.paired ? (
        <p data-testid="preview-browser" className="flex items-center gap-1.5 border-t hairline pt-2 text-[12px] text-zinc-500">
          <Globe size={12} aria-hidden className="shrink-0" />
          <span className="min-w-0">
            Your browser{browser.name ? ` (${browser.name})` : ""} is paired with Iron Jarvis. A coding session does
            not use it: the agent opens your dev server in its own browser.
          </span>
        </p>
      ) : null}
    </div>
  );
}
