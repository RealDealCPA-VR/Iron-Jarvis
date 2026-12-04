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
 *  - The live view is fetched only while this card is on screen; Edge
 *    itself starts when a task needs it and closes after a few idle minutes.
 */
import { useEffect, useRef, useState } from "react";
import { AppWindow } from "lucide-react";
import { ApiError, del, get, patch, post, put } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import { Button, Card } from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";

/** The setting's key; pinned equal to settings/schema.py. */
export const JARVIS_BROWSER_KEY = "jarvis_browser_access";

/** The calm note, word for word (the master plan's background row). */
export const JARVIS_BROWSER_NOTE =
  "The live view is fetched only while its card is on screen. Edge starts when a task needs it and closes after a few idle minutes.";

/** How often the live view is fetched while the card is on screen and Edge runs. */
export const VIEW_EVERY_MS = 5000;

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

/** Whether `el` is on screen (an IntersectionObserver; true where there is none). */
function useOnScreen(el: React.RefObject<HTMLElement | null>): boolean {
  const [on, setOn] = useState(false);
  useEffect(() => {
    const node = el.current;
    if (!node) return;
    if (typeof IntersectionObserver === "undefined") {
      setOn(true);
      return;
    }
    const watch = new IntersectionObserver((entries) => {
      setOn(entries.some((e) => e.isIntersecting));
    });
    watch.observe(node);
    return () => watch.disconnect();
  }, [el]);
  return on;
}

export function JarvisBrowserCard() {
  const { data, error, reload } = useApi<JarvisState>("/browser/jarvis");
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState("");
  const [view, setView] = useState<JarvisView | null>(null);
  const viewRef = useRef<HTMLDivElement | null>(null);
  const onScreen = useOnScreen(viewRef);

  // The window is closed by the user in Edge, not here: read the card again
  // when they come back to this window (no polling, no new event).
  useEffect(() => {
    const again = () => reload();
    window.addEventListener("focus", again);
    return () => window.removeEventListener("focus", again);
  }, [reload]);

  const running = Boolean(data?.running);
  // The live view: only while the card is on screen, and only while Edge runs.
  useEffect(() => {
    if (!onScreen || !running) return;
    let stop = false;
    const fetchView = async () => {
      try {
        const got = await get<JarvisView>("/browser/jarvis/view");
        if (!stop) setView(got);
      } catch {
        /* the card's own line says what is wrong */
      }
    };
    void fetchView();
    const every = window.setInterval(() => {
      if (document.visibilityState === "visible") void fetchView();
    }, VIEW_EVERY_MS);
    return () => {
      stop = true;
      window.clearInterval(every);
    };
  }, [onScreen, running]);

  async function act(what: string, fn: () => Promise<unknown>, done: string, fallback: string) {
    if (busy) return;
    setBusy(what);
    setNote("");
    setProblem("");
    try {
      await fn();
      setNote(done);
      reload();
    } catch (err) {
      setProblem(problemOf(err, fallback));
    } finally {
      setBusy("");
    }
  }

  const access = data?.access ?? "off";
  const sites = data?.sites ?? [];
  const windowOpen = Boolean(data?.window_open);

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
                disabled={Boolean(busy) || windowOpen}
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
                      <span className="flex items-center gap-2">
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
                        <Button
                          size="sm"
                          disabled={Boolean(busy)}
                          data-testid={`jarvis-browser-forget-${site.host}`}
                          onClick={() =>
                            void act(
                              `forget:${site.host}`,
                              () => del(`/browser/jarvis/sites/${encodeURIComponent(site.host)}`),
                              `${site.host} is forgotten, and its cookies and saved data in the Jarvis browser are cleared.`,
                              "Couldn't forget that site. Try again.",
                            )
                          }
                        >
                          Forget
                        </Button>
                      </span>
                    </div>
                  );
                })
              )}
            </div>
            <div ref={viewRef} data-testid="jarvis-browser-view" className="space-y-1">
              {running && view?.picture ? (
                <>
                  <img
                    src={view.picture}
                    alt={view.site ? `The Jarvis browser on ${view.site}` : "The Jarvis browser"}
                    className="w-full max-w-full rounded border border-white/10"
                  />
                  {view.site && <p className="text-[12px] text-zinc-500">On {view.site}</p>}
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
            {note && <p className="text-[12px] text-zinc-300" role="status">{note}</p>}
            {problem && <p className="text-[12px] text-tone-danger" role="alert">{problem}</p>}
          </>
        )}
      </div>
    </Card>
  );
}
