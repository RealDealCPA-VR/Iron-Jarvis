"use client";

/**
 * THE ANIMATED BACKGROUND BEHIND THE APP (v1.410.0, Phase 2 idle RAM v1.837.0).
 *
 * When the theme in use is one of the user's palettes with a background
 * (lib/themePalette `background`), this draws that background, the file Iron
 * Jarvis downloaded and verified, fixed behind everything in every window
 * (pop-outs render the same layout).
 *
 * SEALED OFF. The iframe is `sandbox="allow-scripts"` and NEVER
 * `allow-same-origin`: the page runs in an opaque origin, so it cannot read
 * this window's storage (where the sign-in token lives), its cookies or its
 * DOM. The server serves it under a CSP with `default-src 'none'`, so it
 * cannot reach the network either. It takes no pointer events, no focus and
 * is hidden from screen readers.
 *
 * READABLE. The iframe is drawn at BACKGROUND_PEAK opacity and a scrim of the
 * page colour (SCRIM_ALPHA) lies over it, the exact figures the theme maker's
 * readability check measures text against.
 *
 * LIGHT ON THE PC (v1.333.0 + v1.837.0). The animation stops while the window
 * is hidden, blurred, or after 20s of zero pointer/keyboard/wheel activity
 * (keeping the rendered frame visible and resuming immediately on focus or
 * input), and draws one still frame when the user chose Still, when the OS
 * asks for less motion, or on battery power. If the window stays hidden for
 * more than 15s, the iframe unmounts so Chromium reclaims the second renderer
 * process, and remounts seamlessly when the window returns.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { useDaemon } from "@/lib/daemon";
import {
  BACKGROUNDS_EVENT,
  backgroundHash,
  backgroundViewUrl,
  downloadBackground,
  listBackgrounds,
  type BackgroundState,
} from "@/lib/backgrounds";
import { isCustomTheme } from "@/lib/theme";
import {
  BACKGROUND_PEAK,
  PALETTES_EVENT,
  PALETTES_KEY,
  SCRIM_ALPHA,
  loadPalettes,
  type CustomPalette,
} from "@/lib/themePalette";

/** Pause background motion after 20s of zero user input (keeps frame visible). */
export const BACKGROUND_IDLE_MS = 20_000;

/** Unmount the hidden background iframe after 15s to release its 2nd renderer. */
export const BACKGROUND_HIDDEN_UNMOUNT_MS = 15_000;

/** What the page is told (it is in an opaque origin, so the messages carry
 *  nothing but these two booleans). */
export function backgroundMessages(still: boolean, run: boolean): { type: "ij-bg"; still?: boolean; run?: boolean }[] {
  return [
    { type: "ij-bg", still },
    { type: "ij-bg", run },
  ];
}

/** The iframe's attributes (pinned by test: no allow-same-origin, ever). */
export const BACKGROUND_SANDBOX = "allow-scripts";

function useThemeAttrs(): { theme: string; scheme: "dark" | "light" } {
  const [attrs, setAttrs] = useState<{ theme: string; scheme: "dark" | "light" }>({
    theme: "",
    scheme: "dark",
  });
  useEffect(() => {
    const html = document.documentElement;
    const sync = () =>
      setAttrs((prev) => {
        const theme = html.dataset.theme ?? "";
        const scheme = html.dataset.scheme === "light" ? "light" : "dark";
        return prev.theme === theme && prev.scheme === scheme ? prev : { theme, scheme };
      });
    sync();
    const mo = new MutationObserver(sync);
    mo.observe(html, { attributes: true, attributeFilter: ["data-theme", "data-scheme"] });
    return () => mo.disconnect();
  }, []);
  return attrs;
}

function usePalette(id: string): CustomPalette | null {
  const [palette, setPalette] = useState<CustomPalette | null>(null);
  useEffect(() => {
    if (!isCustomTheme(id)) {
      setPalette(null);
      return;
    }
    const sync = () => setPalette(loadPalettes().find((p) => p.id === id) ?? null);
    sync();
    const onStorage = (e: StorageEvent) => {
      if (e.key === null || e.key === PALETTES_KEY) sync();
    };
    window.addEventListener(PALETTES_EVENT, sync);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener(PALETTES_EVENT, sync);
      window.removeEventListener("storage", onStorage);
    };
  }, [id]);
  return palette;
}

function useMedia(query: string): boolean {
  const [on, setOn] = useState(false);
  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return;
    let mq: MediaQueryList;
    try {
      mq = window.matchMedia(query);
    } catch {
      return;
    }
    const sync = () => setOn(!!mq.matches);
    sync();
    mq.addEventListener?.("change", sync);
    return () => mq.removeEventListener?.("change", sync);
  }, [query]);
  return on;
}

interface BatteryLike {
  charging: boolean;
  addEventListener?: (t: string, f: () => void) => void;
  removeEventListener?: (t: string, f: () => void) => void;
}

/** True while running on battery power (a desktop PC: never). */
function useOnBattery(): boolean {
  const [on, setOn] = useState(false);
  useEffect(() => {
    const nav = navigator as Navigator & { getBattery?: () => Promise<BatteryLike> };
    if (typeof nav.getBattery !== "function") return;
    let battery: BatteryLike | null = null;
    let alive = true;
    const sync = () => battery && alive && setOn(!battery.charging);
    nav
      .getBattery()
      .then((b) => {
        if (!alive) return;
        battery = b;
        sync();
        b.addEventListener?.("chargingchange", sync);
      })
      .catch(() => {});
    return () => {
      alive = false;
      battery?.removeEventListener?.("chargingchange", sync);
    };
  }, []);
  return on;
}

function useHidden(): boolean {
  const [hidden, setHidden] = useState(false);
  useEffect(() => {
    const sync = () => setHidden(document.visibilityState === "hidden");
    sync();
    document.addEventListener("visibilitychange", sync);
    return () => document.removeEventListener("visibilitychange", sync);
  }, []);
  return hidden;
}

function useWindowFocused(): boolean {
  // Starts true so initial visible render runs cleanly without requiring a
  // synthetic focus event in tests or fresh desktop launches.
  const [focused, setFocused] = useState(true);
  useEffect(() => {
    const onFocus = () => setFocused(true);
    const onBlur = () => setFocused(false);
    const onVis = () => {
      if (document.visibilityState === "visible" && document.hasFocus?.()) {
        setFocused(true);
      }
    };
    window.addEventListener("focus", onFocus);
    window.addEventListener("blur", onBlur);
    document.addEventListener("visibilitychange", onVis);
    return () => {
      window.removeEventListener("focus", onFocus);
      window.removeEventListener("blur", onBlur);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, []);
  return focused;
}

const IDLE_EVENTS = ["pointerdown", "pointermove", "keydown", "wheel"] as const;

function useUserIdle(active: boolean, idleMs = BACKGROUND_IDLE_MS): boolean {
  const [idle, setIdle] = useState(false);
  const idleRef = useRef(false);
  idleRef.current = idle;

  useEffect(() => {
    if (!active) {
      setIdle(false);
      return;
    }
    let timer: ReturnType<typeof setTimeout> | null = null;
    let lastReset = Date.now();

    const arm = () => {
      if (timer !== null) clearTimeout(timer);
      timer = setTimeout(() => {
        timer = null;
        setIdle(true);
      }, idleMs);
    };

    const onActivity = () => {
      const now = Date.now();
      if (idleRef.current) {
        lastReset = now;
        setIdle(false);
        arm();
        return;
      }
      if (now - lastReset >= 250) {
        lastReset = now;
        arm();
      }
    };

    arm();
    const opts: AddEventListenerOptions = { passive: true };
    for (const ev of IDLE_EVENTS) window.addEventListener(ev, onActivity, opts);
    return () => {
      if (timer !== null) clearTimeout(timer);
      for (const ev of IDLE_EVENTS) window.removeEventListener(ev, onActivity, opts);
    };
  }, [active, idleMs]);

  return idle;
}

export function BackgroundLayer() {
  const { theme, scheme } = useThemeAttrs();
  const palette = usePalette(theme);
  const choice = palette?.background ?? null;
  const id = choice?.id ?? "";
  const { online } = useDaemon();

  const [state, setState] = useState<BackgroundState | "unknown">("unknown");
  const refreshed = useRef<Set<string>>(new Set());
  const reqSeqRef = useRef(0);

  // What Iron Jarvis has on this PC for this background.
  useEffect(() => {
    if (!id) {
      reqSeqRef.current += 1;
      setState("unknown");
      return;
    }
    let alive = true;
    const read = () => {
      const seq = ++reqSeqRef.current;
      listBackgrounds()
        .then((list) => {
          if (!alive || seq !== reqSeqRef.current) return;
          const rows = Array.isArray(list?.backgrounds) ? list.backgrounds : [];
          const row = rows.find((b) => b && b.id === id);
          const next = row?.state ?? "absent";
          setState(next);
          // Updated after an app update: fetch the new file once, on use.
          if (next === "outdated" && !refreshed.current.has(id)) {
            refreshed.current.add(id);
            downloadBackground(id).catch(() => {});
          }
        })
        .catch(() => {
          if (alive && seq === reqSeqRef.current) setState("unknown");
        });
    };
    read();
    window.addEventListener(BACKGROUNDS_EVENT, read);
    return () => {
      alive = false;
      reqSeqRef.current += 1;
      window.removeEventListener(BACKGROUNDS_EVENT, read);
    };
  }, [id, online]);

  const hidden = useHidden();
  const focused = useWindowFocused();
  const reduced = useMedia("(prefers-reduced-motion: reduce)");
  const onBattery = useOnBattery();
  const still = choice?.motion === "still" || reduced || onBattery;

  const hash = palette ? backgroundHash(palette.vars[scheme], scheme) : "";
  const src = id && state === "ready" ? backgroundViewUrl(id, hash) : null;
  const hasSrc = src !== null;

  const userIdle = useUserIdle(hasSrc && !hidden && focused && !still, BACKGROUND_IDLE_MS);
  const run = !hidden && focused && !userIdle;

  const frame = useRef<HTMLIFrameElement | null>(null);
  const [drawn, setDrawn] = useState(false);
  const [released, setReleased] = useState(false);
  useEffect(() => setDrawn(false), [id, hasSrc]);

  // Reclaim the 2nd renderer process if the window remains hidden/minimized >15s.
  useEffect(() => {
    if (!hasSrc || !hidden) {
      setReleased(false);
      return;
    }
    const timer = setTimeout(() => {
      setReleased(true);
      setDrawn(false);
    }, BACKGROUND_HIDDEN_UNMOUNT_MS);
    return () => clearTimeout(timer);
  }, [hasSrc, hidden]);

  // The page says when it has drawn; until then nothing (no scrim) shows.
  useEffect(() => {
    if (!src || released) return;
    const onMessage = (e: MessageEvent) => {
      if (!frame.current || e.source !== frame.current.contentWindow) return;
      const m = e.data as { type?: unknown } | null;
      if (m && m.type === "ij-bg-ready") setDrawn(true);
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [src, released]);

  // While a background shows, stop body::before and enable backdrop blur via
  // data-has-bg="1". Clearing data-has-bg when absent avoids GPU blur textures
  // over flat solid themes.
  useEffect(() => {
    if (!drawn || !src || released) return;
    const html = document.documentElement;
    html.dataset.background = "on";
    html.dataset.hasBg = "1";
    return () => {
      delete html.dataset.background;
      delete html.dataset.hasBg;
    };
  }, [drawn, src, released]);

  const tell = useMemo(
    () => () => {
      const w = frame.current?.contentWindow;
      if (!w) return;
      // The page is in an opaque origin, so "*" is the only target.
      for (const m of backgroundMessages(still, run)) w.postMessage(m, "*");
    },
    [still, run],
  );
  useEffect(() => {
    tell();
  }, [tell, drawn, released]);

  if (!src || released) return null;
  return (
    <div
      aria-hidden="true"
      data-testid="app-background"
      data-background={id}
      data-shown={drawn ? "yes" : "no"}
      data-motion={still ? "still" : "animated"}
      data-running={run ? "yes" : "no"}
      className="pointer-events-none fixed inset-0 -z-[1] overflow-hidden"
    >
      <iframe
        key={id}
        ref={frame}
        data-testid="app-background-frame"
        src={src}
        sandbox={BACKGROUND_SANDBOX}
        referrerPolicy="no-referrer"
        title="Background"
        tabIndex={-1}
        aria-hidden="true"
        onLoad={tell}
        className="absolute inset-0 h-full w-full border-0"
        style={{
          opacity: drawn ? BACKGROUND_PEAK : 0,
          transition: "opacity 600ms ease",
          pointerEvents: "none",
          colorScheme: "normal",
        }}
      />
      {drawn && (
        <div
          data-testid="app-background-scrim"
          className="absolute inset-0"
          style={{ background: `rgb(var(--ink-950) / ${SCRIM_ALPHA[scheme]})` }}
        />
      )}
    </div>
  );
}
