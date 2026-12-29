"use client";

import dynamic from "next/dynamic";
import { useEffect, useId, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  AppWindow,
  ChevronRight,
  Code2,
  FolderKanban,
  HelpCircle,
  LayoutGrid,
  MessageSquare,
  Plus,
} from "lucide-react";
import { recordOpen } from "@/lib/appTiles";
import { hotkeysOf, isDesktopShell, popoutBridge, shellBridge, type PopoutBridge } from "@/lib/desktopShell";
import { onPhoneDoor } from "@/lib/phoneDoor";
import { useDaemon } from "@/lib/daemon";
import { useChatProjects } from "@/lib/chatList";
import { NEW_CHAT_EVENT, claimChatSlot, releaseChatSlot } from "@/lib/sidebarSlot";
import { EVERYTHING_TAB_EVENT, PINS_EVENT, SIDEBAR_HREFS, readPins, surfaceFor, type Surface } from "@/lib/surfaces";
import { LOCATION_CHANGE_EVENT, RELOCATED, matchesRelocated, relocatedHref } from "@/lib/relocated";
import { announceSettingsLink } from "@/lib/settingsOpen";
import { ThemeSwitcher } from "@/components/ThemeSwitcher";
import { UpdatePill } from "@/components/UpdatePill";
import { Button } from "@/components/ui";
import { hasOpenModal } from "@/components/Modal";
import { MoodOrb } from "@/components/MoodOrb";
import SidebarChats from "@/components/chat/SidebarChats";
import OtherToolChats from "@/components/chat/OtherToolChats";

const RunningNow = dynamic(
  () => import("@/components/RunningNow").then((m) => ({ default: m.RunningNow })),
  { ssr: false },
);
import { DockPart, SidebarDock } from "@/components/SidebarDock";
import { closeDock } from "@/lib/sidebarDock";
import { announceChatView, useChatSurfaceView } from "@/lib/chatSurface";
import { CODING_SESSIONS_LIST } from "@/lib/buildWords";
import { SIDEBAR_W, useSidebarHidden } from "@/lib/sidebarState";

/**
 * THE CALM SIDEBAR (calm UI redesign S7, AUDIT §4.2, wireframe sidebar.md).
 *
 * One persistent column on a desktop, the same body in the ☰ drawer on a
 * phone. The column has NO heading row of its own: the title bar's lead part
 * is its top ("Iron Jarvis / Chat", then "Hide the sidebar"), exactly as wide
 * as the column, so the app's name is on screen once and the column's line
 * runs to the window's top edge (components/TitleBar, 2026-12-18):
 *
 *   ( + New chat )                     the sidebar's one primary action
 *   Chat · Build · Everything · Plug-ins   four items (the cap; never a fifth)
 *   (your pins, up to three)           added on Everything; none by default
 *   THE MODULE'S LIST                  on the chat surface: Chat's own thread
 *                                      list (portaled in, the drawer too);
 *                                      CODING SESSIONS in its Code view;
 *                                      on Build: the terminals (Terminal
 *                                      view) or the sessions (Code view),
 *                                      the page's own list portaled in;
 *                                      elsewhere the same grouped chat list
 *                                      (SidebarChats: projects, dots, ages)
 *   ─────────────────────────────────  ONE line, then the foot: one area
 *   [Other tools] [Terminals] [Projects] [Settings]   the dock: icons; one
 *                                      picked fills the room above them until
 *                                      put away. Projects is ALWAYS there: it
 *                                      is the sidebar's way to Projects (no
 *                                      row above). The Settings gear is ALWAYS
 *                                      there too, last: a link to Settings,
 *                                      which has no row above either
 *   ● Ready · v1.x  (orb)  Help ▾       status, version, Running now, Help (Q17)
 *                                      (no line between the icons and this row)
 *
 * It replaces v1.318.0's Simple hubs and the Advanced menu (Q2): with these
 * items, Everything and the palette, nothing needs hiding. They come from the
 * surface manifest (lib/surfaces.ts), never a copy here. v1.406.0 (part 1 +
 * 5): Chat is a row (its Code switch holds the coding sessions), Build is the
 * terminals; every automation and admin page is on Everything and in Ctrl K.
 *
 * v1.500.0 (ONE sidebar, the owner's request): this is the app's only left
 * column. A module's own list (Chat's chats, Chat › Code's sessions, Build's
 * terminals or sessions) lives HERE, never in a second column inside the
 * page. Hiding the sidebar takes it off the screen entirely (no icon strip);
 * it stays mounted, display:none, so the list keeps its state and the page
 * never draws its own copy. The title bar's "Show the sidebar" brings it back
 * (lib/sidebarState: per window).
 */

/** Routes that render the chat surface (S8: home is a chat). */
export const CHAT_PATHS = ["/", "/chat"];
/** v1.500.0: Build's route. Its own list (terminals or sessions) fills the
 *  sidebar's list space; it never falls back to the recent chats. */
export const BUILD_PATHS = ["/terminals"];

/** The air above New chat (under the title bar's lead part), and above the
 *  module's list (under the last row, or under the pins). Written out in full:
 *  Tailwind reads class names as text. */
export const SIDEBAR_TOP_GAP = "pt-3.5";
export const SIDEBAR_LIST_GAP = "pt-5";

/** The Projects page, and the words of the row that opens it from the dock's
 *  Projects panel (the sidebar has no Projects row of its own). */
const PROJECTS_HREF = "/projects";
export const ALL_PROJECTS = "All projects";

/** The Settings page: the gear at the foot (the sidebar has no Settings row). */
const SETTINGS_HREF = "/settings";

/** Pages served by the paired phone's door (`phone/allowed.PHONE_PAGES`). */
const PHONE_READY_PATHS = new Set(["/", "/chat"]);

function isPhoneReadyHref(href: string): boolean {
  const path = (href.split(/[?#]/, 1)[0] || "/").replace(/\/+$/, "") || "/";
  return PHONE_READY_PATHS.has(path);
}

function useOnPhoneDoor(): boolean {
  const [phone, setPhone] = useState(false);
  useEffect(() => {
    setPhone(onPhoneDoor());
  }, []);
  return phone;
}

/** The arc-reactor brand mark. */
export function ArcMark({ size = "h-8 w-8" }: { size?: string }) {
  return (
    <span className={`relative grid ${size} place-items-center`}>
      <span className="absolute inset-0 rounded-xl bg-accent/15 blur-[6px]" />
      <svg
        viewBox="0 0 24 24"
        className={`relative ${size} drop-shadow-[0_0_6px_rgb(var(--accent-rgb)/0.55)]`}
        fill="none"
        stroke="currentColor"
      >
        <circle cx="12" cy="12" r="9.2" className="stroke-accent/30" strokeWidth="1.2" />
        <g className="stroke-accent">
          {Array.from({ length: 8 }).map((_, i) => {
            const a = (i * Math.PI) / 4;
            return (
              <line
                key={i}
                x1={12 + Math.cos(a) * 4.4}
                y1={12 + Math.sin(a) * 4.4}
                x2={12 + Math.cos(a) * 7.6}
                y2={12 + Math.sin(a) * 7.6}
                strokeWidth="1.1"
                strokeLinecap="round"
                opacity={0.7}
              />
            );
          })}
        </g>
        <circle cx="12" cy="12" r="3.4" className="fill-accent/20 stroke-accent" strokeWidth="1.3" />
        <circle cx="12" cy="12" r="1.2" className="fill-accent-soft" stroke="none" />
      </svg>
    </span>
  );
}

function usePopout(): PopoutBridge | null {
  const [popout, setPopout] = useState<PopoutBridge | null>(null);
  useEffect(() => {
    const b = popoutBridge();
    setPopout(b && !b.isPopout ? b : null);
  }, []);
  return popout;
}

function usePins(): string[] {
  const [pins, setPins] = useState<string[]>([]);
  useEffect(() => {
    const sync = () => setPins(readPins());
    sync();
    window.addEventListener(PINS_EVENT, sync);
    window.addEventListener("storage", sync);
    return () => {
      window.removeEventListener(PINS_EVENT, sync);
      window.removeEventListener("storage", sync);
    };
  }, []);
  return pins;
}

/** One nav row: icon + words, with the desktop
 *  shell's "open in its own window" door (v1.283.0). */
function NavRow({
  s,
  active,
  popout,
  onNavigate,
  pinned = false,
}: {
  s: Surface;
  active: boolean;
  popout: PopoutBridge | null;
  onNavigate?: () => void;
  pinned?: boolean;
}) {
  const Icon = s.icon;
  return (
    <div className="group/row relative">
      <Link
        href={s.href}
        aria-current={active ? "page" : undefined}
        data-testid={`sidebar-nav-${s.href.slice(1)}`}
        data-pinned={pinned ? "true" : undefined}
        onClick={() => {
          recordOpen(s.href);
          // v1.406.0 review: the Chat row while the chat page shows its Code
          // view switches to Chat (the navigation alone changed only the
          // address — Next keeps the page).
          if (s.href === "/chat") announceChatView("chat");
          const reloc = RELOCATED[s.href];
          if (reloc && typeof window !== "undefined") {
            const targetHref = relocatedHref(reloc.base, {}, reloc.extra);
            if (reloc.base === "/settings" && window.location.pathname.startsWith("/settings")) {
              announceSettingsLink(targetHref);
            }
            queueMicrotask(() => window.dispatchEvent(new Event(LOCATION_CHANGE_EVENT)));
            requestAnimationFrame(() => window.dispatchEvent(new Event(LOCATION_CHANGE_EVENT)));
          }
          onNavigate?.();
        }}
        // v1.353.0 (G66): hovering a row says what the place is for (its
        // one line from lib/nav) — "Build" alone told a new user nothing.
        title={s.blurb}
        className={`relative flex items-center gap-3 rounded-lg px-2.5 py-2 text-sm transition-colors ${active ? "bg-accent/[0.08] text-accent-soft" : "text-zinc-300 hover:bg-white/[0.04] hover:text-zinc-100"}`}
      >
        <Icon size={16} strokeWidth={2} className={active ? "text-accent" : "text-zinc-500"} aria-hidden />
        <span className="font-medium">{s.label}</span>
      </Link>
      {popout && (
        <button
          type="button"
          data-testid={`popout-row-${s.href.slice(1)}`}
          onClick={(e) => {
            e.preventDefault();
            e.stopPropagation();
            void popout.open(s.href);
            onNavigate?.();
          }}
          aria-label={`Open ${s.label} in a new window`}
          title={`Open ${s.label} in a new window`}
          className="absolute right-1.5 top-1/2 z-20 grid h-6 w-6 -translate-y-1/2 place-items-center rounded-md text-zinc-500 opacity-0 transition-opacity hover:bg-white/[0.08] hover:text-zinc-100 focus:opacity-100 group-hover/row:opacity-100"
        >
          <AppWindow size={13} strokeWidth={2} />
        </button>
      )}
    </div>
  );
}

/** The projects: the active ones, newest first as the daemon lists them, at
 *  most six, then "All projects" (the Projects page). The list comes from the
 *  same store as the chats (lib/chatList), so the sidebar reads /projects
 *  once, and it reads NO chats (on the chat surface the page's rail holds
 *  them).
 *
 *  2026-12-17 (the owner: "icons only at the bottom"): an icon in the sidebar
 *  dock (components/SidebarDock); picked, the list fills the dock's panel and
 *  a project opened from it puts it back. It replaces v1.537.0's fold.
 *
 *  2026-12-18 (the owner: the icon "should be the primary way a user gets to
 *  projects"; the Projects row above was taken out of the sidebar's items):
 *  the icon is drawn with NO projects too, and its panel always ends in "All
 *  projects", or a person with none (or with more than six) would have no way
 *  from the sidebar to the page. The list says nothing about being empty: a
 *  failed read is an empty list here, and the page is where that is told. */
function SidebarProjects({ onNavigate }: { onNavigate?: () => void }) {
  const pathname = usePathname() ?? "";
  const all = useChatProjects();
  const active = (all ?? []).filter((p) => p.status !== "archived");
  const projects = active.slice(0, 6);
  const onPage = pathname === PROJECTS_HREF;
  return (
    <DockPart
      info={{
        key: "projects",
        label: "Projects",
        icon: FolderKanban,
        note: active.length > 0 ? `${active.length}` : "",
        count: active.length,
        tone: "quiet",
      }}
      inline={(list) => (
        <div>
          <p className="px-2.5 pb-1 pt-3 text-[12px] font-medium text-zinc-500">Projects</p>
          {list}
        </div>
      )}
    >
      <div data-testid="sidebar-projects">
        {projects.map((p) => {
          const href = `/projects/${p.id}`;
          const on = pathname === href;
          return (
            <Link
              key={p.id}
              href={href}
              onClick={() => {
                closeDock();
                onNavigate?.();
              }}
              aria-current={on ? "page" : undefined}
              title={p.name}
              className={`flex items-center gap-2 truncate rounded-lg px-2.5 py-1.5 text-[13px] ${
                on ? "text-accent-soft" : "text-zinc-300 hover:bg-white/[0.04] hover:text-zinc-100"
              }`}
            >
              <FolderKanban size={13} className="shrink-0 text-zinc-500" aria-hidden />
              <span className="truncate">{p.name}</span>
            </Link>
          );
        })}
        <Link
          href={PROJECTS_HREF}
          data-testid="sidebar-projects-all"
          onClick={() => {
            recordOpen(PROJECTS_HREF);
            closeDock();
            onNavigate?.();
          }}
          aria-current={onPage ? "page" : undefined}
          title={surfaceFor(PROJECTS_HREF)?.blurb}
          className={`flex items-center gap-2 truncate rounded-lg px-2.5 py-1.5 text-[13px] ${
            onPage ? "text-accent-soft" : "text-zinc-400 hover:bg-white/[0.04] hover:text-zinc-100"
          }`}
        >
          <LayoutGrid size={13} className="shrink-0 text-zinc-500" aria-hidden />
          <span className="truncate">{ALL_PROJECTS}</span>
        </Link>
      </div>
    </DockPart>
  );
}

/** Settings: the gear at the foot of the sidebar, after the dock's icons
 *  (2026-12-19, the owner: Settings "no longer appears at the top column on
 *  the left and only shows the gear icon on the bottom next to projects").
 *
 *  A LINK, not a dock part: it opens no panel, it goes to Settings. It is
 *  drawn whatever the dock holds (SidebarDock's `after`), in the rail and in
 *  the phone drawer, because the sidebar has no other way to Settings. Its
 *  name and icon come from the one catalogue (lib/nav through lib/surfaces);
 *  on Settings it says so (`aria-current`) and is lit, like a row was. */
function SidebarSettings({ onNavigate }: { onNavigate?: () => void }) {
  const pathname = usePathname() ?? "";
  const s = surfaceFor(SETTINGS_HREF);
  if (!s) return null;
  const Icon = s.icon;
  const on = pathname === SETTINGS_HREF || pathname.startsWith(`${SETTINGS_HREF}/`);
  return (
    <Link
      href={SETTINGS_HREF}
      data-testid="sidebar-dock-settings"
      aria-label={s.label}
      aria-current={on ? "page" : undefined}
      title={s.label}
      onClick={() => {
        recordOpen(SETTINGS_HREF);
        closeDock();
        onNavigate?.();
      }}
      className={`grid h-8 w-8 place-items-center rounded-lg transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
        on ? "bg-accent/[0.08] text-accent" : "text-zinc-500 hover:bg-white/[0.05] hover:text-zinc-200"
      }`}
    >
      <Icon size={15} aria-hidden />
    </Link>
  );
}

/** Status + version + Running now + the Help menu (AUDIT Q17: Help lives
 *  here, not as a fifth nav item). The dot opens Everything › Status.
 *
 *  v1.352.0 (G26): the word beside the dot is "Ready" — it says the APP is
 *  up (it read "Running", which a new user took for "something is running").
 *  What IS running is one press away: the orb opens "Running now"
 *  (components/RunningNow.tsx) on the Help menu's surface. One popover at a
 *  time; Escape or a press outside closes it (Escape gives focus back to the
 *  orb); following a row closes it (and the phone drawer). */
function SidebarFooter({ onNavigate, phoneDoor = false }: { onNavigate?: () => void; phoneDoor?: boolean }) {
  const { online, health } = useDaemon();
  const version = health?.version;
  const [helpOpen, setHelpOpen] = useState(false);
  const [quickAskKey, setQuickAskKey] = useState<string | null>(null);
  const [runningOpen, setRunningOpen] = useState(false);
  const runningId = useId();
  const runningHeadingId = `${runningId}-heading`;
  const footerRef = useRef<HTMLDivElement | null>(null);
  const runningRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!helpOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented || e.isComposing || e.keyCode === 229) return;
      if (hasOpenModal()) return;
      setHelpOpen(false);
    };
    const onDown = (e: PointerEvent) => {
      const t = e.target as Node | null;
      if (t && footerRef.current?.contains(t)) return;
      setHelpOpen(false);
    };
    window.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onDown);
    return () => {
      window.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onDown);
    };
  }, [helpOpen]);
  // Lazy-read the desktop app's live Quick Ask shortcut only when Help opens.
  useEffect(() => {
    if (!helpOpen || phoneDoor || !isDesktopShell()) return;
    const getState = shellBridge()?.getState;
    if (typeof getState !== "function") return;
    let alive = true;
    Promise.resolve(getState())
      .then((raw) => {
        if (!alive) return;
        const hk = hotkeysOf(raw);
        setQuickAskKey(hk?.spotlight ?? hk?.preferred.spotlight ?? null);
      })
      .catch(() => {
        if (alive) setQuickAskKey(null);
      });
    return () => {
      alive = false;
    };
  }, [helpOpen, phoneDoor]);
  // Running now: focus moves in on open; Escape / a press outside the footer
  // closes it, Escape also puts focus back on the orb.
  useEffect(() => {
    if (!runningOpen) return;
    runningRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented || e.isComposing || e.keyCode === 229) return;
      if (hasOpenModal()) return;
      setRunningOpen(false);
      footerRef.current?.querySelector<HTMLElement>('[data-testid="mood-orb"]')?.focus();
    };
    const onDown = (e: PointerEvent) => {
      const t = e.target as Node | null;
      if (t && footerRef.current?.contains(t)) return;
      setRunningOpen(false);
    };
    window.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onDown);
    return () => {
      window.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onDown);
    };
  }, [runningOpen]);
  const help = [
    { href: "/help", label: "Help and guides" },
    { href: `/chat?ask=${encodeURIComponent("@guide ")}`, label: "Ask the Guide" },
    { href: "/updates", label: "What's new and updates" },
  ];
  const visibleHelp = phoneDoor ? help.filter((h) => isPhoneReadyHref(h.href)) : help;
  const statusContent = (
    <>
      <span
        className={`h-2 w-2 shrink-0 rounded-full ${
          online ? "bg-tone-success shadow-[0_0_8px_2px_rgb(var(--tone-success)/0.45)]" : "bg-zinc-600"
        }`}
        aria-hidden
      />
      <span className="truncate">
        <span className={online ? "text-zinc-300" : "text-zinc-500"}>{online ? "Ready" : "Not running"}</span>
        <span className="font-mono text-zinc-600">{version ? ` · v${version}` : ""}</span>
      </span>
    </>
  );
  return (
    <div ref={footerRef} data-testid="sidebar-footer" className="relative px-2 pb-1.5 pt-0.5">
      {!phoneDoor && <UpdatePill variant="sidebar" />}
      <div className="flex items-center gap-2">
        {phoneDoor ? (
          <div
            data-testid="sidebar-status"
            title={online ? "Iron Jarvis is up" : "Not running. Reopen Iron Jarvis on your PC"}
            className="flex min-w-0 flex-1 items-center gap-2 rounded-lg px-2 py-1.5 text-[12px]"
          >
            {statusContent}
          </div>
        ) : (
          <Link
            href="/everything#status"
            onClick={() => {
              // Same-page hash links change no route: tell the page too.
              window.dispatchEvent(new CustomEvent(EVERYTHING_TAB_EVENT, { detail: "status" }));
              onNavigate?.();
            }}
            data-testid="sidebar-status"
            title={online ? "Iron Jarvis is up. Open Status" : "Not running. Reopen Iron Jarvis"}
            // px-2: the dot stands under the dock's first icon (one left edge).
            className="flex min-w-0 flex-1 items-center gap-2 rounded-lg px-2 py-1.5 text-[12px] hover:bg-white/[0.04]"
          >
            {statusContent}
          </Link>
        )}
        <MoodOrb
          onPress={() => {
            setHelpOpen(false);
            setRunningOpen((o) => !o);
          }}
          expanded={runningOpen}
          controls={runningOpen ? runningId : undefined}
        />
        <button
          type="button"
          onClick={() => {
            setRunningOpen(false);
            setHelpOpen((o) => !o);
          }}
          aria-haspopup="menu"
          aria-expanded={helpOpen}
          aria-label="Help"
          title="Help"
          className="grid h-8 w-8 shrink-0 place-items-center rounded-lg text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-100"
        >
          <HelpCircle size={15} />
        </button>
      </div>
      {runningOpen && (
        <div
          id={runningId}
          ref={runningRef}
          role="dialog"
          aria-labelledby={runningHeadingId}
          tabIndex={-1}
          data-testid="running-now-popover"
          className="absolute bottom-12 left-2 right-2 z-50 max-h-[60vh] overflow-y-auto rounded-xl border border-white/10 bg-ink-900/95 p-1 shadow-xl outline-none backdrop-blur-xl"
        >
          <RunningNow
            headingId={runningHeadingId}
            onNavigate={() => {
              setRunningOpen(false);
              onNavigate?.();
            }}
          />
        </div>
      )}
      {helpOpen && (
        <div
          role="menu"
          aria-label="Help"
          className="absolute bottom-12 left-2 right-2 z-50 rounded-xl border border-white/10 bg-ink-900/95 p-1 shadow-xl backdrop-blur-xl"
        >
          {visibleHelp.map((h) => (
            <Link
              key={h.href}
              role="menuitem"
              href={h.href}
              onClick={() => {
                setHelpOpen(false);
                onNavigate?.();
              }}
              className="block rounded-lg px-3 py-2 text-[13px] text-zinc-200 hover:bg-white/[0.06]"
            >
              {h.label}
            </Link>
          ))}
          {phoneDoor ? (
            <div className="px-3 py-1.5 text-[11px] text-zinc-500">
              Help and guides, and Updates, open on your PC.
            </div>
          ) : (
            <div className="space-y-1 px-3 py-1.5 text-[11px] text-zinc-500">
              <div>
                <kbd className="rounded border border-white/10 px-1 font-sans">Ctrl K</kbd> searches everything
              </div>
              {quickAskKey && (
                <div data-testid="sidebar-help-quick-ask">
                  <kbd className="rounded border border-white/10 px-1 font-sans">{quickAskKey}</kbd> opens Quick Ask
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

/** Everything the rail and the drawer share. */
export function SidebarBody({
  variant,
  onNavigate,
}: {
  variant: "rail" | "drawer";
  onNavigate?: () => void;
}) {
  const pathname = usePathname() ?? "";
  const router = useRouter();
  const popout = usePopout();
  const pins = usePins();
  const phoneDoor = useOnPhoneDoor();
  const [pcOpen, setPcOpen] = useState(false);
  const onChat = CHAT_PATHS.includes(pathname);
  // v1.500.0: Build's list (terminals or sessions) is the page's own, portaled
  // into the same slot as Chat's; the sidebar draws no heading over it (the
  // list names itself and carries its own New button and count).
  const onBuild = BUILD_PATHS.includes(pathname);
  const pageList = onChat || onBuild;
  const [loc, setLoc] = useState({ search: "", hash: "" });
  useEffect(() => {
    const sync = () => {
      if (typeof window === "undefined") return;
      const nextSearch = window.location.search ?? "";
      const nextHash = window.location.hash ?? "";
      setLoc((prev) => (prev.search === nextSearch && prev.hash === nextHash ? prev : { search: nextSearch, hash: nextHash }));
    };
    sync();
    window.addEventListener("popstate", sync);
    window.addEventListener("hashchange", sync);
    window.addEventListener(LOCATION_CHANGE_EVENT, sync);
    const nav = (window as unknown as { navigation?: EventTarget }).navigation;
    nav?.addEventListener?.("currententrychange", sync);
    return () => {
      window.removeEventListener("popstate", sync);
      window.removeEventListener("hashchange", sync);
      window.removeEventListener(LOCATION_CHANGE_EVENT, sync);
      nav?.removeEventListener?.("currententrychange", sync);
    };
  }, [pathname]);
  const isActive = (href: string) =>
    pathname === href || pathname.startsWith(`${href}/`) || matchesRelocated(href, pathname, loc.search, loc.hash);
  // v1.406.0 (part 1): the Chat row is lit on the chat page (home is a chat),
  // in either of its views.
  const rowActive = (href: string) => (href === "/chat" ? onChat : isActive(href));
  // v1.406.0: on the chat page's Code view the list space holds the CODING
  // SESSIONS (components/harness/CodeView portals its list into the same
  // slot), so its heading says so — never "Chats" over sessions.
  const surfaceView = useChatSurfaceView();
  const codeList = onChat && surfaceView === "code";

  // On the chat surface the CHATS space is the chat page's OWN thread rail
  // (search, the row options, the project scope, the archive), portaled in:
  // in the persistent rail while the screen is wide, and (v1.329.0, calm chat
  // W4 F2) in the phone drawer while it is open, so a phone has ONE chat list
  // too. The drawer's slot carries its close, so opening a chat shuts it.
  // v1.500.0: on Build the same slot takes Build's list (the terminals, or
  // Build › Code's sessions). Elsewhere the space is SidebarChats: the same
  // grouped chat list, read-only, with the way to the archived chats.
  const [slotEl, setSlotEl] = useState<HTMLDivElement | null>(null);
  const navigateRef = useRef(onNavigate);
  navigateRef.current = onNavigate;
  useEffect(() => {
    if (!slotEl) return;
    if (variant === "drawer") {
      claimChatSlot(slotEl, () => navigateRef.current?.());
      return () => releaseChatSlot(slotEl);
    }
    const mq = typeof window.matchMedia === "function" ? window.matchMedia("(min-width: 768px)") : null;
    const sync = () => (!mq || mq.matches ? claimChatSlot(slotEl) : releaseChatSlot(slotEl));
    sync();
    mq?.addEventListener?.("change", sync);
    return () => {
      mq?.removeEventListener?.("change", sync);
      releaseChatSlot(slotEl);
    };
  }, [slotEl, variant]);

  function newChat() {
    onNavigate?.();
    if (onChat) {
      window.dispatchEvent(new Event(NEW_CHAT_EVENT));
      return;
    }
    router.push("/chat?new=1");
  }

  const rows = SIDEBAR_HREFS.map((h) => surfaceFor(h)).filter((s): s is Surface => !!s);
  const pinned = pins.map((h) => surfaceFor(h)).filter((s): s is Surface => !!s && !SIDEBAR_HREFS.includes(s.href as never));
  const phoneRows = phoneDoor ? rows.filter((s) => isPhoneReadyHref(s.href)) : rows;
  const phonePins = phoneDoor ? pinned.filter((s) => isPhoneReadyHref(s.href)) : pinned;
  const pcOnlyRows = phoneDoor
    ? [...rows, ...pinned, surfaceFor(PROJECTS_HREF), surfaceFor(SETTINGS_HREF)].filter(
        (s, idx, arr): s is Surface =>
          !!s && !isPhoneReadyHref(s.href) && arr.findIndex((x) => x?.href === s.href) === idx,
      )
    : [];

  return (
    <>
      {/* 2026-12-18 (the owner: "New chat and everything below it pushed
          down slightly"): a little air under the top bar's lead part
          (SIDEBAR_TOP_GAP), and more under the last row before the list
          starts (SIDEBAR_LIST_GAP). */}
      <div className={`shrink-0 space-y-1.5 px-2 ${SIDEBAR_TOP_GAP}`} data-testid="sidebar-top">
        {/* AUDIT §8: the sidebar's ONE solid primary action. */}
        <Button
          variant="primary"
          onClick={newChat}
          data-testid="sidebar-new-chat"
          title="New chat"
          className="w-full justify-start"
        >
          <Plus size={15} aria-hidden />
          New chat
        </Button>
      </div>
      <nav aria-label="Main" className="shrink-0 space-y-0.5 px-2 pt-2" data-testid="sidebar-nav">
        {phoneRows.map((s) => (
          <NavRow key={s.href} s={s} active={rowActive(s.href)} popout={popout} onNavigate={onNavigate} />
        ))}
        {phonePins.length > 0 && (
          <div className="mt-1 space-y-0.5 border-t border-white/[0.05] pt-1" data-testid="sidebar-pins">
            {phonePins.map((s) => (
              <NavRow key={s.href} s={s} active={rowActive(s.href)} popout={popout} onNavigate={onNavigate} pinned />
            ))}
          </div>
        )}
        {phoneDoor && pcOnlyRows.length > 0 && (
          <div className="mt-1 border-t border-white/[0.05] pt-1" data-testid="sidebar-pc-only">
            <button
              type="button"
              data-testid="sidebar-pc-only-toggle"
              aria-expanded={pcOpen}
              onClick={() => setPcOpen((o) => !o)}
              className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-[12px] font-medium text-zinc-500 transition-colors hover:bg-white/[0.04] hover:text-zinc-300"
            >
              <ChevronRight
                size={13}
                aria-hidden
                className={`shrink-0 transition-transform ${pcOpen ? "rotate-90" : ""}`}
              />
              <span>On your PC</span>
            </button>
            {pcOpen && (
              <div className="mt-0.5 space-y-0.5 pb-1" data-testid="sidebar-pc-only-list">
                <p className="px-2.5 py-1 text-[11px] text-zinc-500">These pages open on your PC.</p>
                {pcOnlyRows.map((s) => {
                  const Icon = s.icon;
                  return (
                    <div
                      key={s.href}
                      data-testid={`sidebar-pc-item-${s.href.slice(1)}`}
                      title={`${s.label}: Open this on your PC`}
                      className="flex items-center gap-3 rounded-lg px-2.5 py-1.5 text-[13px] text-zinc-500"
                    >
                      <Icon size={15} strokeWidth={2} className="shrink-0 text-zinc-600" aria-hidden />
                      <span className="truncate">{s.label}</span>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </nav>
      <div
        className="flex min-h-0 flex-1 flex-col overflow-y-auto overflow-x-hidden px-2 pb-2"
        data-testid="sidebar-lists"
        data-list={onBuild ? "build" : onChat ? (codeList ? "code" : "chat") : "chats"}
      >
          {onBuild ? (
            <div className={SIDEBAR_LIST_GAP} data-testid="sidebar-list-gap" />
          ) : (
          <div
            data-testid="sidebar-list-heading"
            className={`flex items-center gap-1.5 px-2.5 pb-1 ${SIDEBAR_LIST_GAP} text-[12px] font-medium text-zinc-500`}
          >
            {codeList ? (
              <>
                <Code2 size={11} aria-hidden /> {CODING_SESSIONS_LIST}
              </>
            ) : (
              <>
                <MessageSquare size={11} aria-hidden /> Chats
              </>
            )}
          </div>
          )}
          {pageList ? (
            // v1.329.0 (calm chat W5 G3): the phone drawer scrolls as ONE
            // column. Its slot takes the chat list at full height
            // (`data-flow="column"` tells the chat page not to make the list
            // a scroll box of its own); a short box inside the drawer's
            // scroll showed one row above Projects and Theme. The wide
            // rail keeps the list filling the space above Projects.
            <div
              id={variant === "rail" ? "ij-sidebar-chat-slot" : "ij-drawer-chat-slot"}
              ref={setSlotEl}
              data-flow={variant === "drawer" ? "column" : undefined}
              className={variant === "drawer" ? "flex shrink-0 flex-col" : "flex min-h-[12rem] flex-1 flex-col"}
            />
          ) : (
            <SidebarChats onNavigate={onNavigate} />
          )}
          {/* 2026-12-17 (the owner: "icons only at the bottom"): Other
              tools and Projects draw nothing here: each reports an icon to
              the dock below and fills its panel when picked. Chat › Code and
              Build report their own Other tools and Terminals
              (HarnessSidebar). */}
          {onBuild || codeList ? null : (
            <OtherToolChats onNavigate={onNavigate} go={(href) => router.push(href)} />
          )}
          {phoneDoor ? null : <SidebarProjects onNavigate={onNavigate} />}
      </div>
      {/* THE FOOT (the owner, 2026-12-18: the icons and the Ready row were
          two boxed-off strips; "a singular outlined area so there is only one
          break"). ONE line above it, none inside: the dock's icons (and the
          list a picked one opens above them), the drawer's theme row, then
          status, version, Running now and Help. */}
      <div
        data-testid="sidebar-foot"
        className={`flex flex-col border-t border-white/[0.06] ${variant === "drawer" ? "shrink-0" : "min-h-0 shrink-0"}`}
      >
        <SidebarDock variant={variant} after={phoneDoor ? null : <SidebarSettings onNavigate={onNavigate} />} />
        {variant === "drawer" && (
          // v1.313.0: the theme row lives in the drawer too — a phone has no
          // other quick way to change the look.
          <div className="shrink-0 px-4 py-2">
            <ThemeSwitcher variant="drawer" />
          </div>
        )}
        <SidebarFooter onNavigate={onNavigate} phoneDoor={phoneDoor} />
      </div>
    </>
  );
}

/** The persistent sidebar on a wide screen (md and up). Hidden, it leaves
 *  the screen entirely (v1.500.0): no icon strip, the content takes the room,
 *  and the title bar's "Show the sidebar" brings it back. Its top is the
 *  title bar's lead part (the name, the page, "Hide the sidebar"), so it has
 *  no heading row and starts at New chat. It stays MOUNTED
 *  while hidden (display:none), so a module's list portaled into it keeps its
 *  state and never drops back into the page as a second column. */
export function AppSidebar() {
  const hidden = useSidebarHidden();
  // A pop-out window is one module, not the whole app: no sidebar there.
  const [isPopout, setIsPopout] = useState(false);
  useEffect(() => {
    setIsPopout(popoutBridge()?.isPopout === true);
  }, []);
  if (isPopout) return null;
  return (
    <aside
      data-testid="app-sidebar"
      data-hidden={hidden ? "true" : undefined}
      aria-label="Sidebar"
      className={`${SIDEBAR_W} shrink-0 flex-col border-r border-white/[0.06] bg-ink-950/40 ${hidden ? "hidden" : "hidden md:flex"}`}
    >
      <SidebarBody variant="rail" />
    </aside>
  );
}

