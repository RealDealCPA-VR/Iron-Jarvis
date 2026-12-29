"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Menu, PanelLeftClose, PanelLeftOpen, PanelRight, Search, AppWindow } from "lucide-react";
import { labelForPath } from "@/lib/nav";
import { popoutBridge, type PopoutBridge } from "@/lib/desktopShell";
import { QUICK_ASK_WINDOW_TITLE, isAnswerWindow } from "@/lib/quickAnswer";
import { SIDEBAR_W_MD, toggleSidebarFromButton, useSidebarHidden } from "@/lib/sidebarState";
import { CHAT_BESIDE_WORDS, besideShownOn, toggleChatBeside, useChatBesideOpen } from "@/lib/chatBeside";
import { UpdatePill } from "@/components/UpdatePill";

/** The desktop bridge surface this component uses (preload.js exposes it). */
interface DesktopBridge {
  setTitleBarOverlay?: (color: string, symbolColor: string) => Promise<boolean>;
}

/**
 * `"7 8 9"` → `"#070809"`. The theme palette stores colors as bare RGB
 * triplets (see globals.css `--ink-950: 7 8 9;`) so Tailwind can apply alpha;
 * Electron's setTitleBarOverlay wants hex. Exported for tests.
 */
export function tripletToHex(triplet: string): string | null {
  const parts = triplet.trim().split(/\s+/).map((n) => Number(n));
  if (parts.length !== 3 || parts.some((n) => !Number.isInteger(n) || n < 0 || n > 255))
    return null;
  return `#${parts.map((n) => n.toString(16).padStart(2, "0")).join("")}`;
}

/**
 * v1.313.0 — every control in the bar is ONE height. A phone gets 36px tap
 * targets (h-9), a pointer 32px (sm:h-8); the bar itself stays h-10. The
 * MoodOrb and the NotificationBell trigger carry the same pair, so the row
 * reads as one calm line instead of several sizes.
 */
export const BAR_CONTROL_H = "h-9 sm:h-8";

/**
 * The app's own top strip (v1.111.0 frontier chrome).
 *
 * In the desktop app the Electron window is created with
 * `titleBarStyle: "hidden"` + `titleBarOverlay: { height: 40 }` (see
 * desktop/main.js), so the OS draws ONLY close/max/min — everything else in the
 * title bar is ours. In a plain browser at :8788 there is no overlay and this
 * same component degrades to an ordinary sticky-less header. One component, two
 * runtimes: every Electron-specific bit below is written so it collapses to a
 * no-op outside Electron (see the drag region and the clearance calc).
 *
 * The bar is 40px tall (`h-10`) ON PURPOSE: it must equal the
 * `titleBarOverlay.height` in desktop/main.js. If the two ever disagree the
 * native buttons sit above or below our row — a visibly broken window frame
 * that no amount of CSS on our side can fix. Change one, change the other.
 */
// NOTE: the return type is `React.JSX.Element`, not the bare `JSX.Element` —
// @types/react 19 (this repo's version) dropped the GLOBAL JSX namespace, so
// the unqualified name no longer resolves. Same type, current spelling.
export function TitleBar({ right }: { right?: React.ReactNode }): React.JSX.Element {
  const pathname = usePathname();

  // NATIVE-OVERLAY THEMING (v1.112.0). Windows paints the min/max/close strip
  // from titleBarOverlay colors frozen at window creation — it cannot see CSS,
  // so switching to the light Mark left black buttons on a white bar. Resolve
  // the bar's OWN palette (--ink-950 is exactly what this header renders on,
  // --zinc-300 is its readable foreground in every Mark) and push it through
  // the desktop bridge on mount and on every data-theme flip. In a browser the
  // bridge is absent and this effect is a no-op.
  useEffect(() => {
    const bridge = (window as unknown as { ironjarvis?: DesktopBridge }).ironjarvis;
    if (!bridge?.setTitleBarOverlay) return;
    const push = () => {
      const cs = getComputedStyle(document.documentElement);
      const bg = tripletToHex(cs.getPropertyValue("--ink-950"));
      const fg = tripletToHex(cs.getPropertyValue("--zinc-300"));
      if (bg && fg) {
        try {
          void Promise.resolve(bridge.setTitleBarOverlay!(bg, fg)).catch(() => {});
        } catch {
          /* ignore bridge sync throw */
        }
      }
    };
    push();
    // The ThemeSwitcher flips data-theme on <html>; observing the attribute
    // (rather than subscribing to the switcher) keeps the coupling one-way and
    // also catches the boot-time restore script in layout.tsx.
    const mo = new MutationObserver(push);
    mo.observe(document.documentElement, {
      attributes: true,
      // v1.317.0: a palette of the user's own changes the inline variables
      // (`style`) and the scheme; re-saving the active one keeps its id.
      attributeFilter: ["data-theme", "data-scheme", "style"],
    });
    return () => mo.disconnect();
  }, []);

  // WHERE AM I? With the whole nav hidden behind the hamburger, the rail is no
  // longer on screen to highlight the active page, so this label is the user's
  // only orientation cue. Longest-prefix match so nested routes (e.g.
  // /sessions/abc123) still resolve to their parent entry; "/" and unknown
  // paths deliberately render nothing rather than guessing.
  const pageLabel = useMemo(() => labelForPath(pathname), [pathname]);
  // The owner (2026-12-18): the bar reads "Iron Jarvis / Chat", the second
  // word following the place the app is in. Home IS a chat (it has no name of
  // its own), so it reads Chat, by the Chat page's own label. A pop-out's
  // window title keeps `pageLabel` (home never pops out).
  const crumb = useMemo(() => pageLabel ?? (pathname === "/" ? labelForPath("/chat") : null), [pageLabel, pathname]);

  // POP-OUT WINDOWS (v1.283.0). The bridge exists only in the desktop shell;
  // read in an effect so the server render and the first client render agree.
  const [popout, setPopout] = useState<PopoutBridge | null>(null);
  useEffect(() => {
    setPopout(popoutBridge());
  }, []);
  const isPopout = popout?.isPopout === true;
  // A popped-out window is titled by its module — the OS taskbar and Alt+Tab
  // are how the user tells two Iron Jarvis windows apart. The NotificationBell
  // prefixes its count onto whatever base title this leaves behind.
  useEffect(() => {
    if (!isPopout) return;
    // 36-a review: Quick Ask's answer window shows the chat page but is Quick
    // Ask (desktop/main.js titles it so), never "Chat" in Alt+Tab.
    const title = isAnswerWindow() ? QUICK_ASK_WINDOW_TITLE : `${pageLabel ?? "Iron Jarvis"} — Iron Jarvis`;
    document.documentElement.dataset.ijTitle = title;
    document.title = title;
  }, [isPopout, pageLabel]);

  // The nav drawer owns its own open/closed state and listens for this event.
  // The bar deliberately does NOT hold nav state: it renders above the drawer,
  // is mounted once, and would otherwise become a second source of truth that
  // drifts from the drawer's own Escape/route-change closes.
  const openNav = () => window.dispatchEvent(new CustomEvent("ij:toggle-nav"));
  // v1.500.0: the one way back to a hidden sidebar (md and up; a pop-out
  // window has no sidebar). Shown only while it is hidden.
  const sidebarHidden = useSidebarHidden();
  // The owner (2026-12-18): "the column line should run all the way to top",
  // with the app's name there ONCE. While the sidebar is shown (md and up; a
  // pop-out has none) the bar's LEAD part is exactly the sidebar's width and
  // carries the sidebar's own right line and tint, with no line under it, so
  // the sidebar and this part read as one column from the window's top edge.
  // The sidebar draws no heading row of its own: its name is the brand here,
  // and "Hide the sidebar" sits at this part's right end.
  // (The bar itself still spans the window: the drag region and the native
  // buttons' clearance below need its full width.)
  const column = !sidebarHidden && !isPopout;

  // Same shape for search: the command palette owns the query, the results, and
  // the open state. We only knock on its door.
  const openPalette = () => window.dispatchEvent(new CustomEvent("ij:open-palette"));

  // Next leaps 38-a: Chat beside, one quiet icon among the bar's actions
  // (never on the chat itself, a pop-out or Quick Ask's window).
  // Quick Ask's answer window is a pop-out (`isPopout`), so this hides there
  // too. (No state of its own: a second mount-time state here made the
  // page's own ids disagree with the server's on hydration, in the dev build.)
  const besideOpen = useChatBesideOpen();
  const besideHere = !!pathname && besideShownOn(pathname, { popout: isPopout });

  return (
    <header
      // The strip a menu on the page's top layer must not cover (the drag
      // region swallows clicks; the native buttons sit over it):
      // lib/modelMenuPlacement.appTopLimit reads its bottom.
      data-ij-titlebar=""
      // DRAG REGION. `-webkit-app-region` is the ONLY way to tell a frameless
      // window which pixels move it; Tailwind cannot express it and TS does not
      // know the non-standard property, hence the inline style + cast. Outside
      // Electron the declaration is simply ignored.
      //
      // WINDOW-CONTROLS CLEARANCE. Under `titleBarOverlay` the renderer gets
      // env(titlebar-area-x / -width): the rectangle NOT covered by the native
      // buttons. `-x` is that rectangle's LEFT edge, `-width` its width, so the
      // OS owns `x` pixels on the left and `100% - x - width` on the right. We
      // reserve exactly those two gutters — hardcoding a pixel width would break
      // on different DPI/scale factors and on non-Windows overlays.
      //
      // On WINDOWS (the only platform we package) the buttons sit on the right,
      // so x = 0: the left padding is 0 and the right one reduces to
      // `100% - width` = precisely the close/max/min strip. Nothing is reserved
      // twice — the two terms are disjoint by construction. The left term is
      // kept because on macOS the traffic lights are on the LEFT (x ≈ 78px) and
      // a right-only formula would put our hamburger underneath them.
      //
      // In a normal browser neither env() exists, so the fallbacks kick in:
      // left = 0px, right = `calc(100% - 0px - 100%)` = 0. No reserved space, no
      // wasted margin, one component for both runtimes.
      //
      // The `100%` resolves against this header's containing block, so mount the
      // bar full-width (it is the window's top strip); nesting it inside a
      // narrower column would under-reserve the gutter.
      style={
        {
          WebkitAppRegion: "drag",
          // Wrapped in calc() on purpose: a BARE env() in a length slot is
          // dropped by stricter/older CSS parsers (jsdom's included), and the
          // wrapper costs nothing.
          paddingLeft: "calc(env(titlebar-area-x, 0px))",
          paddingRight:
            "calc(100% - env(titlebar-area-x, 0px) - env(titlebar-area-width, 100%))",
        } as React.CSSProperties
      }
      // `relative z-40` is LOAD-BEARING, not styling. backdrop-blur makes this
      // header a stacking context, and it is the FIRST child of the app column
      // — so at z:auto everything rendered after it (the whole page) paints on
      // top, and any dropdown inside the bar (model switcher, bell, theme
      // menu) is trapped underneath the content no matter what z-index the
      // dropdown itself claims. The old in-page header carried z-30 for the
      // same reason; 40 keeps the bar's flyouts above all page content while
      // staying under the drawer/palette overlays at z-50.
      // The line under the bar, its tint and its blur are on its two PARTS
      // (lead, and the rest), so the lead can drop them while it is the top
      // of the sidebar's column.
      className="relative z-40 flex h-10 shrink-0 select-none items-center"
    >
      <div className="flex h-full w-full items-stretch">
        {/* Lead: nav trigger · brand · you-are-here (· hide the sidebar).
            `min-w-0` and no `shrink-0`: when room runs out the crumb in here
            truncates, never the search box (see SEARCH below). */}
        <div
          data-testid="titlebar-lead"
          data-column={column ? "true" : undefined}
          className={`flex h-full min-w-0 items-center gap-2 border-b border-white/[0.06] bg-ink-950/70 pl-2 backdrop-blur-xl ${
            column
              ? `${SIDEBAR_W_MD} md:shrink-0 md:border-b-0 md:border-r md:bg-ink-950/40 md:pr-2 md:backdrop-blur-none`
              : ""
          }`}
        >
        {sidebarHidden && !isPopout && (
          <button
            type="button"
            onClick={() => toggleSidebarFromButton(false)}
            aria-label="Show the sidebar"
            title="Show the sidebar"
            data-testid="titlebar-show-sidebar"
            style={{ WebkitAppRegion: "no-drag" } as React.CSSProperties}
            className={`hidden ${BAR_CONTROL_H} min-w-8 shrink-0 items-center justify-center rounded-lg text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 md:flex`}
          >
            <PanelLeftOpen size={16} strokeWidth={2} aria-hidden />
          </button>
        )}
        <button
          type="button"
          onClick={openNav}
          aria-label="Open navigation"
          title="Open navigation"
          // NO-DRAG on every interactive child. This is the classic frameless
          // bug in both directions: forget `drag` on the root and the window
          // becomes immovable; forget `no-drag` here and the button is DEAD —
          // clicks are swallowed by the drag region before React sees them.
          style={{ WebkitAppRegion: "no-drag" } as React.CSSProperties}
          // v1.313.0: an unlabelled 28px icon was the ONLY visible way to ~38
          // pages on a desktop. From md up it says "Menu" in words; on a
          // phone it stays a square icon (the bar has no room for the word).
          // Calm UI redesign S7: from md up the sidebar is always on screen,
          // so the ☰ is a phone control.
          className={`flex ${BAR_CONTROL_H} min-w-9 shrink-0 items-center justify-center gap-1.5 rounded-lg text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 sm:min-w-8 md:hidden md:px-2`}
        >
          <Menu size={16} strokeWidth={2} />
          <span className="hidden text-[12px] font-medium md:inline">Menu</span>
        </button>

        {/* Brand. Intentionally self-contained (a dot, not Sidebar's private
            ArcMark): the rail's mark is a 36px reactor tuned for a 64px header
            and would dominate a 40px strip — and importing it would couple this
            component to the rail's internals. */}
        <Link
          href="/"
          title="Iron Jarvis: Home"
          // v1.313.0: below sm the words hide (the 390px bar had them printed
          // under the search box) and only the dot remains — CSS `hidden`
          // drops them from the accessible name too, so the link names itself.
          aria-label="Iron Jarvis: Home"
          style={{ WebkitAppRegion: "no-drag" } as React.CSSProperties}
          className="flex h-9 shrink-0 items-center gap-2 rounded-lg px-1.5 transition-colors hover:bg-white/[0.04] sm:h-8 sm:px-1"
        >
          <span className="relative grid h-3.5 w-3.5 place-items-center">
            <span className="absolute inset-0 rounded-full bg-accent/25 blur-[3px]" />
            <span className="relative h-2 w-2 rounded-full bg-accent shadow-[0_0_6px_rgb(var(--accent-rgb)/0.7)]" />
          </span>
          <span className="hidden text-[13px] font-medium tracking-tight text-zinc-100 sm:inline">
            Iron Jarvis
          </span>
        </Link>

        {crumb && (
          // v1.313.0: the crumb hides below sm — on a phone the page's own h1
          // names the page one line down, and the crumb was being painted over
          // the search box. Still in the DOM (a pop-out's title reads it too).
          <span className="hidden min-w-0 items-center gap-2 sm:flex" data-testid="titlebar-crumb">
            <span aria-hidden className="text-zinc-700">
              /
            </span>
            <span className="truncate text-[13px] text-zinc-500">{crumb}</span>
          </span>
        )}
        {isPopout && (
          // v1.283.0: this module lives in its own window. Said on the strip so
          // two Iron Jarvis windows never read as one app opened twice.
          <span
            data-testid="popout-badge"
            title="This module is open in its own window. Close the window to put it away."
            className="ml-1 shrink-0 rounded-full border border-accent/25 bg-accent/[0.06] px-1.5 py-px text-[10px] uppercase tracking-wide text-accent-soft"
          >
            own window
          </span>
        )}
        {column && (
          // The one way to hide the sidebar (md and up), at the right end of
          // its column's top. It was the sidebar's own heading row's button;
          // the test id is kept, lib/sidebarState puts the focus back on it.
          <button
            type="button"
            onClick={() => toggleSidebarFromButton(true)}
            aria-label="Hide the sidebar"
            title="Hide the sidebar"
            data-testid="sidebar-hide"
            style={{ WebkitAppRegion: "no-drag" } as React.CSSProperties}
            className="ml-auto hidden h-8 w-8 shrink-0 place-items-center rounded-lg text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 md:grid"
          >
            <PanelLeftClose size={15} aria-hidden />
          </button>
        )}
        </div>

        {/* The rest of the bar: search and the actions. No `min-w-0`: its
            floor is the search box's floor. */}
        <div className="flex h-full flex-1 items-center gap-2 border-b border-white/[0.06] bg-ink-950/70 px-2 backdrop-blur-xl">
        {/* SEARCH — the front door. */}
        {/* v1.313.0: on a phone the box collapses to its magnifier — still
            visible, still the same button (one door, one name), but with no
            200px floor to push it over the brand and the right-hand chrome.
            No `min-w-0` here on purpose: the slot's floor IS the button's
            floor, so when space runs out the crumb truncates instead of the
            box sliding under its neighbours. */}
        <div className="flex flex-1 justify-end px-1 sm:justify-center sm:px-2">
          <button
            type="button"
            onClick={openPalette}
            aria-label="Search Iron Jarvis (Ctrl K)"
            title="Search — Ctrl K"
            // It LOOKS like a field but is a BUTTON on purpose: the command
            // palette already owns the query, the debounce, and the results.
            // A live input here would fork that state into two places (type in
            // the bar, palette opens empty — or worse, both filter separately).
            // One results surface, one input.
            //
            // And it is VISIBLE on purpose: this month proved that a shortcut
            // with no on-screen affordance reads as "the feature does not
            // exist". The box is the discoverable front door; the chip TEACHES
            // the shortcut so the box eventually stops being needed.
            style={{ WebkitAppRegion: "no-drag" } as React.CSSProperties}
            className={`flex ${BAR_CONTROL_H} w-9 max-w-sm shrink-0 items-center justify-center gap-2 rounded-lg border border-white/10 bg-white/[0.03] text-left text-zinc-500 transition-colors hover:border-white/20 hover:bg-white/[0.06] hover:text-zinc-300 sm:w-full sm:min-w-[8rem] sm:justify-start sm:px-2.5 lg:min-w-[200px]`}
          >
            <Search size={14} strokeWidth={2} className="shrink-0" />
            <span className="hidden truncate text-[12px] sm:inline">Search</span>
            <kbd className="ml-auto hidden shrink-0 rounded border border-white/10 bg-white/[0.03] px-1.5 py-0.5 font-sans text-[10px] text-zinc-500 sm:inline">
              Ctrl K
            </kbd>
          </button>
        </div>

        {/* POP OUT (v1.283.0): this page in its own window — on the other
            screen when the desk has one — so two modules can be worked at
            once. Desktop only, never inside a pop-out, never for the Overview
            (that is the main window's job). */}
        {popout && !isPopout && pathname && pathname !== "/" && (
          <button
            type="button"
            data-testid="popout-open"
            onClick={() => {
              try {
                void Promise.resolve(popout.open(pathname)).catch(() => {});
              } catch {
                /* ignore bridge sync throw */
              }
            }}
            aria-label={`Open ${pageLabel ?? "this page"} in a new window`}
            title={`Open ${pageLabel ?? "this page"} in a new window — work in two modules at once`}
            style={{ WebkitAppRegion: "no-drag" } as React.CSSProperties}
            className={`grid ${BAR_CONTROL_H} w-9 shrink-0 place-items-center rounded-lg text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 sm:w-8`}
          >
            <AppWindow size={14} strokeWidth={2} />
          </button>
        )}

        {/* CHAT BESIDE (next leaps 38-a): a small chat on the right of this
            page, that knows the page. An icon among the bar's actions, not
            a labelled button; its name is its title and aria-label. */}
        {besideHere && (
          <button
            type="button"
            data-testid="chat-beside-toggle"
            onClick={toggleChatBeside}
            aria-label={CHAT_BESIDE_WORDS}
            aria-pressed={besideOpen}
            title={`${CHAT_BESIDE_WORDS}: ask about this page`}
            style={{ WebkitAppRegion: "no-drag" } as React.CSSProperties}
            className={`grid ${BAR_CONTROL_H} w-9 shrink-0 place-items-center rounded-lg transition-colors hover:bg-white/[0.06] hover:text-zinc-100 sm:w-8 ${
              besideOpen ? "text-accent-soft" : "text-zinc-400"
            }`}
          >
            <PanelRight size={14} strokeWidth={2} />
          </button>
        )}

        {/* Quiet in-app Update pill: shown in the title bar when the sidebar
            is hidden or on narrow screens (when the sidebar is visible on md+,
            SidebarFooter hosts the single pill so it is never duplicated). */}
        {!isPopout && <UpdatePill variant="bar" className={sidebarHidden ? "" : "md:hidden"} />}

        {/* Right slot: status/notification chrome supplied by the layout. Also
            no-drag — whatever the caller puts here is interactive by nature. */}
        {right && (
          <div
            style={{ WebkitAppRegion: "no-drag" } as React.CSSProperties}
            className="flex shrink-0 items-center gap-1.5 sm:gap-2"
          >
            {right}
          </div>
        )}
        </div>
      </div>
    </header>
  );
}
