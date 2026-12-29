"use client";

/**
 * Next leaps 07-a: the Jarvis browser's card, on Settings › Connections ›
 * Your browser, under the browsing preferences.
 *
 * The Jarvis browser is Iron Jarvis's own Edge on this PC, with the sign-ins
 * the user makes in it themselves (Open). Off by default: someone who does
 * nothing sees this card and nothing runs.
 *
 *  - What Jarvis may do in it is the `jarvis_browser_access` setting, saved
 *    through the one settings writer (PUT /settings/values), so a change here
 *    has its Undo beside one made in chat.
 *  - Open shows it in a normal Edge window for the user (POST
 *    /browser/jarvis/open); while it is open Jarvis does nothing in it.
 *  - Each site it may open has a switch, and Forget (which clears the site's
 *    cookies and saved data in the Jarvis browser, its parent domain too).
 *    Forget has no Undo: it takes two presses, and both the press and the
 *    line after it say it cannot be undone (07-a review: the route is on the
 *    no-journal allow list with that reason).
 *  - The live view is fetched only while this card is on screen, and only
 *    while Edge runs or Jarvis may use it. Each fetch also says whether Edge
 *    runs and whether its window is open, so the card reads itself again
 *    when either changes (07-a review: Edge starts when a task needs it and
 *    the user closes the window in Edge, neither of which the card did).
 *    Edge itself starts when a task needs it and closes after a few idle
 *    minutes.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { AppWindow } from "lucide-react";
import { ApiError, del, get, patch, post, put } from "@/lib/api";
import { safeRasterDataUrl } from "@/lib/safeExternalUrl";
import { useApi } from "@/lib/useApi";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import { Button, Card, ConfirmButton } from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { JarvisRecorder } from "@/components/browser/JarvisRecorder";

/** The setting's key; pinned equal to settings/schema.py. */
export const JARVIS_BROWSER_KEY = "jarvis_browser_access";

/** The calm note, word for word (the master plan's background row). */
export const JARVIS_BROWSER_NOTE =
  "The live view is fetched only while its card is on screen. Edge starts when a task needs it and closes after a few idle minutes.";

/** How often the live view is fetched while the card is on screen and Edge
 *  runs or Jarvis may use it. */
export const VIEW_EVERY_MS = 5000;

/** Forget's words: the press's tip and the line after it (no Undo). */
export function forgetTip(host: string): string {
  return `Forget ${host}: its cookies and saved data in the Jarvis browser are cleared. This can't be undone.`;
}
export function forgotten(host: string): string {
  return `${host} is forgotten: its cookies and saved data in the Jarvis browser are cleared. This can't be undone; sign in to it again in the Jarvis browser if you need it.`;
}

export const ACCESS_CHOICES: ReadonlyArray<readonly [string, string]> = [
  ["off", "Off"],
  ["read_only", "Read pages only"],
  ["interactive", "Read and act (each action asks)"],
];

export interface JarvisSite {
  host: string;
  access: string;
  unattended: boolean;
  last_used_at: string | null;
}

export interface JarvisState {
  available: boolean;
  access: string;
  running: boolean;
  window_open: boolean;
  tab_count: number;
  sites: JarvisSite[];
  /** 07-b: the folder its downloads are saved in (absolute). */
  downloads?: string;
  /** 07-c: a task being recorded in it, its steps so far, and why a
   *  recording ended by itself ("" when it did not). */
  recording?: boolean;
  recorded_steps?: number;
  recording_ended?: string;
}

interface JarvisView {
  running: boolean;
  window_open: boolean;
  site: string;
  taken_at: number | null;
  picture: string;
}

function problemOf(err: unknown, fallback: string): string {
  return err instanceof ApiError && err.message ? err.message : fallback;
}

/** Whether the element given to the returned ref is on screen (an
 *  IntersectionObserver; true where there is none). A callback ref, so an
 *  element mounted later (after a first load that failed) is watched too. */
function useOnScreen(): [(node: HTMLElement | null) => void, boolean] {
  const [node, setNode] = useState<HTMLElement | null>(null);
  const [on, setOn] = useState(false);
  useEffect(() => {
    if (!node) {
      setOn(false);
      return;
    }
    if (typeof IntersectionObserver === "undefined") {
      setOn(true);
      return;
    }
    const watch = new IntersectionObserver((entries) => {
      setOn(entries.some((e) => e.isIntersecting));
    });
    watch.observe(node);
    return () => watch.disconnect();
  }, [node]);
  return [setNode, on];
}

export function JarvisBrowserCard() {
  const { data, error, reload } = useApi<JarvisState>("/browser/jarvis");
  const [busy, setBusy] = useState("");
  const busyRef = useRef(false);
  const viewInFlightRef = useRef(false);
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState("");
  const [view, setView] = useState<JarvisView | null>(null);
  const [viewRef, onScreen] = useOnScreen();

  // The window is closed by the user in Edge, not here: read the card again
  // when they come back to this window (no polling, no new event).
  useEffect(() => {
    const again = () => reload();
    window.addEventListener("focus", again);
    return () => window.removeEventListener("focus", again);
  }, [reload]);

  const running = Boolean(data?.running);
  const access = data?.access ?? "off";
  const windowOpen = Boolean(data?.window_open);
  // What the card last read, for the view's comparison (no restart per read).
  const held = useRef({ running, windowOpen });
  useEffect(() => {
    held.current = { running, windowOpen };
  }, [running, windowOpen]);
  // The live view: only while the card is on screen, and only while Edge runs
  // or Jarvis may use it (so a task that starts Edge shows here). Someone who
  // does nothing (Jarvis may not use it, Edge not running) fetches nothing.
  const watching = onScreen && (running || access !== "off");
  const watchingRef = useRef(watching);
  watchingRef.current = watching;
  const aliveRef = useRef(true);
  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);
  const fetchView = useCallback(async () => {
    if (viewInFlightRef.current) return;
    viewInFlightRef.current = true;
    try {
      const got = await get<JarvisView>("/browser/jarvis/view");
      if (!aliveRef.current || !watchingRef.current) return;
      if (!got || typeof got !== "object") return;
      setView(got);
      // Edge started or stopped, or the user closed the window in Edge:
      // read the whole card again (its sites and tab count too).
      if (Boolean(got.running) !== held.current.running || Boolean(got.window_open) !== held.current.windowOpen) {
        reload();
      }
    } catch {
      /* the card's own line says what is wrong */
    } finally {
      viewInFlightRef.current = false;
    }
  }, [reload]);
  useEffect(() => {
    if (!watching) return;
    void fetchView();
  }, [watching, fetchView]);
  useVisibleInterval(() => void fetchView(), VIEW_EVERY_MS, watching);

  async function act(what: string, fn: () => Promise<unknown>, done: string, fallback: string) {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    setBusy(what);
    setNote("");
    setProblem("");
    try {
      await fn();
      if (!aliveRef.current) return;
      setNote(done);
      reload();
    } catch (err) {
      if (!aliveRef.current) return;
      setProblem(problemOf(err, fallback));
    } finally {
      busyRef.current = false;
      if (aliveRef.current) setBusy("");
    }
  }

  const sites = Array.isArray(data?.sites) ? data.sites : [];
  const safePicture = running ? safeRasterDataUrl(view?.picture) : "";

  return (
    <Card title="Jarvis browser" icon={<AppWindow className="h-4 w-4" />}>
      <div className="space-y-3" data-testid="jarvis-browser">
        <p className="text-[13px] leading-relaxed text-zinc-400">
          Iron Jarvis&apos;s own Microsoft Edge on this PC. Open it and sign in to the sites you
          want yourself; Jarvis uses those sign-ins when you ask for the Jarvis browser in chat.
          It never types a password. Your sign-ins stay on this PC and are never in a backup.
        </p>
        {error && !data ? (
          <LoadFailedLine thing="The Jarvis browser" error={error} onRetry={reload} />
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="primary"
                size="sm"
                data-testid="jarvis-browser-open"
                disabled={Boolean(busy) || windowOpen || Boolean(data?.recording)}
                onClick={() =>
                  void act(
                    "open",
                    () => post("/browser/jarvis/open"),
                    "Open in its own window. Close it when you have finished signing in.",
                    "Couldn't open the Jarvis browser. Try again.",
                  )
                }
              >
                {windowOpen ? "Open in its window" : "Open"}
              </Button>
              {windowOpen && (
                <Button
                  size="sm"
                  data-testid="jarvis-browser-close"
                  disabled={Boolean(busy)}
                  onClick={() =>
                    void act(
                      "close",
                      () => post("/browser/jarvis/close"),
                      "Closed.",
                      "Couldn't close the Jarvis browser's window. Close it in Edge.",
                    )
                  }
                >
                  Close the window
                </Button>
              )}
              <label className="flex flex-wrap items-center gap-2 text-[13px] text-zinc-300">
                <span>Jarvis may</span>
                <select
                  data-testid="jarvis-browser-access"
                  className="field text-[13px]"
                  value={access}
                  disabled={Boolean(busy)}
                  onChange={(e) => {
                    const value = e.target.value;
                    void act(
                      "access",
                      () => put("/settings/values", { values: { [JARVIS_BROWSER_KEY]: value } }),
                      "Saved.",
                      "Couldn't change what Jarvis may do in the Jarvis browser. Try again.",
                    );
                  }}
                >
                  {ACCESS_CHOICES.map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            {/* Next leaps 07-c: record a task in the Jarvis browser itself. */}
            <JarvisRecorder
              access={access}
              windowOpen={windowOpen}
              recording={Boolean(data?.recording)}
              recordedSteps={Number(data?.recorded_steps || 0)}
              recordingEnded={String(data?.recording_ended || "")}
              onChanged={reload}
            />
            {windowOpen && (
              <p className="text-[12px] text-zinc-400" data-testid="jarvis-browser-window-note">
                You have the Jarvis browser open. Jarvis does nothing in it until you close it.
              </p>
            )}
            <div data-testid="jarvis-browser-sites" className="space-y-1">
              {sites.length === 0 ? (
                <p className="text-[12px] text-zinc-500">
                  No sites yet. The first time a task opens a site, Jarvis asks you once, by name.
                </p>
              ) : (
                sites.map((site) => {
                  const on = site.access === "act" || site.access === "read";
                  return (
                    <div
                      key={site.host}
                      className="flex flex-wrap items-center justify-between gap-2 text-[13px]"
                      data-testid={`jarvis-browser-site-${site.host}`}
                    >
                      <span className="min-w-0 break-all text-zinc-200">{site.host}</span>
                      <span className="flex flex-wrap items-center gap-2">
                        {/* 07-b: a schedule's Allow gave this site its "nobody
                            there" yes; here it can be taken back, never given. */}
                        {site.unattended && (
                          <ConfirmButton
                            label="May run with nobody there"
                            confirmLabel="Stop that?"
                            title={`Recorded tasks may run on ${site.host} with nobody there. Press twice to stop; a schedule's Allow asks again.`}
                            disabled={Boolean(busy)}
                            testId={`jarvis-browser-unattended-${site.host}`}
                            onConfirm={() =>
                              act(
                                `unattended:${site.host}`,
                                () =>
                                  patch(`/browser/jarvis/sites/${encodeURIComponent(site.host)}`, {
                                    access: site.access,
                                    unattended: false,
                                  }),
                                `Recorded tasks no longer run on ${site.host} with nobody there.`,
                                "Couldn't change that site. Try again.",
                              )
                            }
                          />
                        )}
                        <label className="flex items-center gap-1 text-[12px] text-zinc-400">
                          <input
                            type="checkbox"
                            checked={on}
                            disabled={Boolean(busy)}
                            aria-label={`Let the Jarvis browser open ${site.host}`}
                            onChange={() =>
                              void act(
                                `site:${site.host}`,
                                () =>
                                  patch(`/browser/jarvis/sites/${encodeURIComponent(site.host)}`, {
                                    access: on ? "off" : "act",
                                  }),
                                on ? `${site.host} is switched off.` : `${site.host} is switched on.`,
                                "Couldn't change that site. Try again.",
                              )
                            }
                          />
                          {on ? "On" : "Off"}
                        </label>
                        <ConfirmButton
                          label="Forget"
                          confirmLabel="Forget? This can't be undone"
                          title={forgetTip(site.host)}
                          disabled={Boolean(busy)}
                          testId={`jarvis-browser-forget-${site.host}`}
                          onConfirm={() =>
                            act(
                              `forget:${site.host}`,
                              () => del(`/browser/jarvis/sites/${encodeURIComponent(site.host)}`),
                              forgotten(site.host),
                              "Couldn't forget that site. Try again.",
                            )
                          }
                        />
                      </span>
                    </div>
                  );
                })
              )}
            </div>
            <div ref={viewRef} data-testid="jarvis-browser-view" className="space-y-1">
              {safePicture ? (
                <>
                  <img
                    src={safePicture}
                    alt={view?.site ? `The Jarvis browser on ${view.site}` : "The Jarvis browser"}
                    className="w-full max-w-full rounded border border-white/10"
                  />
                  {view?.site && <p className="text-[12px] text-zinc-500">On {view.site}</p>}
                </>
              ) : (
                <p className="text-[12px] text-zinc-500">
                  {running ? "Running." : "Not running: it starts when a task needs it."}
                </p>
              )}
            </div>
            <p className="text-[12px] text-zinc-500" data-testid="jarvis-browser-calm-note">
              {JARVIS_BROWSER_NOTE}
            </p>
            {data?.downloads ? (
              <p className="break-all text-[12px] text-zinc-500" data-testid="jarvis-browser-downloads">
                Its downloads are saved in {data.downloads}
              </p>
            ) : null}
            {note && <p className="text-[12px] text-zinc-300" role="status">{note}</p>}
            {problem && <p className="text-[12px] text-tone-danger" role="alert">{problem}</p>}
          </>
        )}
      </div>
    </Card>
  );
}
