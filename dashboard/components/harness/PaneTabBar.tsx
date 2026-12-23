"use client";

/**
 * Shared icon tab bar for BOTH coding session right columns — Chat › Code
 * (`HarnessPanes`) and Build › Code (`CodePanes`) (Phase 3, v1.791.0).
 *
 * Preserves every v1.401.2 contract:
 *  - Each tab is a 32x32 icon button whose visible tooltip (`tip`) IS its
 *    accessible name (no `aria-label` repeating it).
 *  - The tip fades in only on resting pointer (`group-hover:delay-300`) or
 *    keyboard focus (`group-focus-visible:opacity-100`).
 *  - Optional numeric badge (e.g. Changes file count) renders ONLY when
 *    `badge > 0`, keeping empty sessions' `tab.textContent === t.label`.
 *  - Optional `liveDot` (e.g. live Terminal) is `aria-hidden` with no text.
 *  - Optional collapse & wide buttons when `onLayout` is provided.
 */

import type { ReactNode } from "react";
import { PanelRightClose, PanelRightOpen, StretchHorizontal, type LucideIcon } from "lucide-react";

export interface PaneTabItem<T extends string = string> {
  value: T;
  label: string;
  icon: LucideIcon;
  /** Subtle count pill, rendered ONLY when > 0. */
  badge?: number;
  /** Subtle live status dot (aria-hidden, e.g. live terminal). */
  liveDot?: boolean;
  /** Optional custom indicator node (e.g. Plan's "(a new plan)" marker). */
  indicator?: ReactNode;
}

export interface PaneBarLayout {
  collapsed: boolean;
  wide: boolean;
}

export function PaneCollapseButton({
  testId,
  collapsed,
  wide,
  onLayout,
}: {
  testId: string;
  collapsed: boolean;
  wide: boolean;
  onLayout: (next: PaneBarLayout) => void;
}) {
  return (
    <button
      type="button"
      data-testid={testId}
      aria-expanded={!collapsed}
      aria-label={collapsed ? "Show the session views" : "Hide the session views"}
      title={collapsed ? "Show the session views" : "Hide the session views"}
      onClick={() => onLayout({ collapsed: !collapsed, wide })}
      className="grid h-8 w-8 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.04] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
    >
      {collapsed ? <PanelRightOpen size={16} aria-hidden /> : <PanelRightClose size={16} aria-hidden />}
    </button>
  );
}

export function PaneTabBar<T extends string>({
  tabs,
  active,
  baseId,
  prefix,
  layoutPrefix,
  onSelect,
  collapsed = false,
  wide = false,
  onLayout,
}: {
  tabs: readonly PaneTabItem<T>[];
  active: T;
  baseId: string;
  /** Test-id prefix for the tablist/tabs/tips (e.g. "harness-pane" | "code-pane"). */
  prefix: string;
  /** Optional test-id prefix for collapse/width controls (e.g. "harness-panes"). */
  layoutPrefix?: string;
  onSelect: (tab: T) => void;
  collapsed?: boolean;
  wide?: boolean;
  onLayout?: (next: PaneBarLayout) => void;
}) {
  const lp = layoutPrefix ?? `${prefix}s`;
  return (
    <div className="flex shrink-0 items-start gap-1">
      <div
        role="tablist"
        aria-label="Session views"
        data-testid={`${prefix}-tabs`}
        className="flex min-w-0 flex-1 flex-wrap items-center gap-x-1 gap-y-1 px-1"
      >
        {tabs.map((t) => {
          const selected = active === t.value;
          const Icon = t.icon;
          const count = typeof t.badge === "number" && t.badge > 0 ? t.badge : 0;
          return (
            <button
              key={t.value}
              type="button"
              role="tab"
              id={`${baseId}-tab-${t.value}`}
              data-testid={`${prefix}-tab-${t.value}`}
              aria-selected={selected}
              aria-controls={`${baseId}-panel`}
              tabIndex={selected ? 0 : -1}
              onClick={() => onSelect(t.value)}
              onKeyDown={(e) => {
                if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
                e.preventDefault();
                const i = tabs.findIndex((x) => x.value === t.value);
                const next = tabs[(i + (e.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length];
                onSelect(next.value);
                document.getElementById(`${baseId}-tab-${next.value}`)?.focus();
              }}
              className={`group relative inline-grid h-8 w-8 place-items-center rounded-md transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
                selected ? "bg-white/[0.08] text-zinc-100" : "text-zinc-500 hover:bg-white/[0.04] hover:text-zinc-200"
              }`}
            >
              <Icon size={16} aria-hidden strokeWidth={selected ? 2.25 : 1.75} />
              <span
                data-testid={`${prefix}-tip-${t.value}`}
                className="pointer-events-none absolute left-1/2 top-full z-30 mt-1 -translate-x-1/2 whitespace-nowrap rounded-md border border-white/10 bg-ink-900 px-2 py-0.5 text-[12px] text-zinc-200 opacity-0 shadow-lg shadow-black/30 transition-opacity duration-150 group-hover:opacity-100 group-hover:delay-300 group-focus-visible:opacity-100"
              >
                {t.label}
              </span>
              {count > 0 ? (
                <span
                  data-testid={`${prefix}-badge-${t.value}`}
                  aria-hidden
                  className="pointer-events-none absolute -right-0.5 -top-0.5 min-w-[14px] rounded-full bg-accent/90 px-1 text-center text-[9px] font-semibold leading-[14px] tabular-nums text-white"
                >
                  {count > 99 ? "99+" : count}
                </span>
              ) : null}
              {t.liveDot ? (
                <span
                  data-testid={`${prefix}-dot-${t.value}`}
                  aria-hidden
                  className="pointer-events-none absolute right-1 top-1 inline-block h-1.5 w-1.5 rounded-full bg-tone-success"
                />
              ) : null}
              {t.indicator}
            </button>
          );
        })}
      </div>
      {onLayout ? (
        <button
          type="button"
          data-testid={`${lp}-width`}
          aria-pressed={wide}
          aria-label={wide ? "Make the session views narrower" : "Make the session views wider"}
          title={wide ? "Make the session views narrower" : "Make the session views wider"}
          onClick={() => onLayout({ collapsed: false, wide: !wide })}
          className="hidden h-8 w-8 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.04] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 xl:grid"
        >
          <StretchHorizontal size={15} aria-hidden />
        </button>
      ) : null}
      {onLayout ? (
        <PaneCollapseButton testId={`${lp}-toggle`} collapsed={collapsed} wide={wide} onLayout={onLayout} />
      ) : null}
    </div>
  );
}
