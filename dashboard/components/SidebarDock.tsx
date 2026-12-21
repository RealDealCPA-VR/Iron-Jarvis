"use client";

/**
 * 2026-12-17 — the sidebar dock: Other tools, Terminals and Projects as one
 * row of icons at the foot of the sidebar (lib/sidebarDock says why and how).
 *
 *  - `SidebarDock` (AppSidebar, the rail and the phone drawer): the icons and,
 *    above them, the panel the picked part fills. The panel takes the room
 *    while it is open and gives it back when it closes: a press outside the
 *    dock, Escape, the same icon again, or another page.
 *    After the parts' icons the row draws `after`: a plain way in that opens
 *    no panel (the Settings gear, 2026-12-19), there with no part too.
 *  - `DockPart` (each part, where its data lives): reports the part's icon
 *    and, while it is open, portals its list into the panel. With no dock in
 *    the window it draws its list inline under a plain heading.
 *
 * An icon says what its part holds without opening it: a count beside the
 * icon when something is new, working or waits on the owner (in words in the
 * hover text and the button's name, never by colour alone).
 */
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { usePathname } from "next/navigation";
import { X } from "lucide-react";

import {
  claimDockHost,
  closeDock,
  toggleDock,
  useDock,
  useDockPart,
  type DockPartInfo,
} from "@/lib/sidebarDock";
import { useChatSurfaceView } from "@/lib/chatSurface";

/** The words an icon is named by: "Terminals · 1 needs you". */
export function dockTitle(p: Pick<DockPartInfo, "label" | "note">): string {
  return p.note ? `${p.label} · ${p.note}` : p.label;
}

export function SidebarDock({
  variant,
  after,
  collapsed = false,
}: {
  variant: "rail" | "drawer";
  /** Drawn after the parts' icons, in the same row, ALWAYS (with no part
   *  reporting too): a plain way in that opens no panel. AppSidebar passes
   *  the Settings gear. */
  after?: ReactNode;
  /** Icon-only mode when a caller renders a collapsed rail; expanded by default. */
  collapsed?: boolean;
}) {
  const dock = useDock();
  const pathname = usePathname() ?? "";
  const view = useChatSurfaceView();
  const rootRef = useRef<HTMLDivElement | null>(null);
  const [panel, setPanel] = useState<HTMLDivElement | null>(null);
  const [myId, setMyId] = useState<number | null>(null);
  const panelId = useId();

  // The rail offers its panel only while it is on screen (md and up), the
  // way it claims the chat list's slot (lib/sidebarSlot): on a phone the
  // rail is drawn but hidden, and a part must not portal into it.
  useEffect(() => {
    if (!panel) return;
    if (variant === "drawer") {
      const claim = claimDockHost(panel);
      setMyId(claim.id);
      return claim.release;
    }
    const mq = typeof window.matchMedia === "function" ? window.matchMedia("(min-width: 768px)") : null;
    let claim: ReturnType<typeof claimDockHost> | null = null;
    const sync = () => {
      const wide = !mq || mq.matches;
      if (wide && !claim) {
        claim = claimDockHost(panel);
        setMyId(claim.id);
      } else if (!wide && claim) {
        claim.release();
        claim = null;
        setMyId(null);
      }
    };
    sync();
    mq?.addEventListener?.("change", sync);
    return () => {
      mq?.removeEventListener?.("change", sync);
      claim?.release();
    };
  }, [panel, variant]);

  // Another page, or Chat's other view: the part goes back to its icon.
  useEffect(() => {
    closeDock();
  }, [pathname, view]);

  const showing = myId !== null && dock.hostId === myId;
  const openPart = showing ? dock.parts.find((p) => p.key === dock.open) ?? null : null;

  // Open: a press anywhere outside the dock (its panel and its icons) puts
  // the part back. Escape inside the dock does too, and hands focus back to
  // the part's icon.
  // (Native listeners: a part's list is portaled in, so React's own events
  // from it travel up the PART's tree, never the dock's.)
  const openKey = openPart?.key ?? null;
  useEffect(() => {
    const root = rootRef.current;
    if (!openKey || !root) return;
    const away = (e: PointerEvent) => {
      const t = e.target as Node | null;
      if (t && root.contains(t)) return;
      closeDock();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.stopPropagation();
      closeDock();
      root.querySelector<HTMLElement>(`[data-testid="sidebar-dock-${openKey}"]`)?.focus();
    };
    document.addEventListener("pointerdown", away);
    root.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", away);
      root.removeEventListener("keydown", onKey);
    };
  }, [openKey]);

  const parts = showing ? dock.parts : [];
  return (
    <div
      ref={rootRef}
      data-testid="sidebar-dock"
      data-open={openPart?.key ?? undefined}
      // No line of its own: the sidebar's foot (AppSidebar) draws the ONE
      // line above the dock and the status row under it.
      className={`flex flex-col ${variant === "drawer" ? "" : "min-h-0 shrink-0"}`}
    >
      <section
        id={panelId}
        aria-label={openPart?.label}
        hidden={!openPart}
        data-testid="sidebar-dock-panel"
        className={`flex min-h-0 flex-col px-2 pt-2 ${variant === "drawer" ? "" : "max-h-[55vh]"}`}
      >
        {openPart ? (
          <div className="flex shrink-0 items-center gap-1.5 px-2.5 pb-1 text-[12px] font-medium text-zinc-400">
            <openPart.icon size={12} aria-hidden className="shrink-0" />
            <span className="min-w-0 flex-1 truncate">{openPart.label}</span>
            {openPart.note ? <span className="shrink-0 text-[11px] font-normal text-zinc-500">{openPart.note}</span> : null}
            <button
              type="button"
              data-testid="sidebar-dock-close"
              aria-label={`Put ${openPart.label} away`}
              title="Put away"
              onClick={() => closeDock()}
              className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
            >
              <X size={12} aria-hidden />
            </button>
          </div>
        ) : null}
        <div ref={setPanel} data-testid="sidebar-dock-body" className="min-h-0 flex-1 overflow-y-auto pb-1" />
      </section>
      {parts.length > 0 || after ? (
        <div
          role="toolbar"
          aria-label="More in the sidebar"
          data-collapsed={collapsed ? "true" : undefined}
          className={`flex shrink-0 flex-wrap items-center gap-1 px-2 pt-1.5 ${
            collapsed
              ? ""
              : "[&>[data-testid=sidebar-dock-settings]]:inline-flex [&>[data-testid=sidebar-dock-settings]]:w-auto [&>[data-testid=sidebar-dock-settings]]:items-center [&>[data-testid=sidebar-dock-settings]]:gap-1.5 [&>[data-testid=sidebar-dock-settings]]:px-2 [&>[data-testid=sidebar-dock-settings]]:after:text-[11px] [&>[data-testid=sidebar-dock-settings]]:after:font-medium [&>[data-testid=sidebar-dock-settings]]:after:leading-none [&>[data-testid=sidebar-dock-settings]]:after:content-[attr(aria-label)]"
          }`}
        >
          {parts.map((p) => {
            const on = openPart?.key === p.key;
            const loud = p.tone !== "quiet" && p.count > 0;
            return (
              <button
                key={p.key}
                type="button"
                data-testid={`sidebar-dock-${p.key}`}
                data-tone={loud ? p.tone : undefined}
                aria-expanded={on}
                aria-controls={on ? panelId : undefined}
                aria-label={dockTitle(p)}
                title={dockTitle(p)}
                onClick={() => toggleDock(p.key)}
                className={`relative rounded-lg transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
                  collapsed
                    ? "grid h-8 w-8 place-items-center"
                    : "inline-flex h-8 max-w-full items-center gap-1.5 px-2 text-[11px] font-medium"
                } ${
                  on ? "bg-white/[0.08] text-zinc-100" : "text-zinc-500 hover:bg-white/[0.05] hover:text-zinc-200"
                }`}
              >
                <p.icon size={collapsed ? 15 : 14} aria-hidden className="shrink-0" />
                {!collapsed ? (
                  <span data-testid={`sidebar-dock-label-${p.key}`} aria-hidden className="truncate leading-none">
                    {p.label}
                  </span>
                ) : null}
                {loud ? (
                  <span
                    data-testid={`sidebar-dock-count-${p.key}`}
                    aria-hidden
                    className={`absolute -right-0.5 -top-0.5 min-w-[15px] rounded-full px-1 text-center text-[9px] font-semibold leading-[15px] ${
                      p.tone === "needs" ? "bg-tone-warn/25 text-tone-warn" : "bg-accent/25 text-accent-soft"
                    }`}
                  >
                    {/* "Needs you" carries a mark of its own, not only a colour. */}
                    {p.count > 99 ? "99+" : p.count}
                    {p.tone === "needs" ? "!" : ""}
                  </span>
                ) : null}
              </button>
            );
          })}
          {after}
        </div>
      ) : null}
    </div>
  );
}

/** One part of the dock. `empty`: nothing to show, so no icon (inline, the
 *  list still says so). `inline` frames the list when there is no dock. */
export function DockPart({
  info,
  empty = false,
  inline,
  children,
}: {
  info: DockPartInfo;
  empty?: boolean;
  inline: (list: ReactNode) => ReactNode;
  children: ReactNode;
}) {
  const { host, open } = useDockPart(empty ? null : info);
  if (host) return open ? createPortal(children, host) : null;
  return <>{inline(children)}</>;
}
