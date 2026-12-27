"use client";

/**
 * EVERYTHING (calm UI redesign S6, AUDIT §4.2 / Q16).
 *
 * The one directory of every surface that is not one of the sidebar's items:
 * four columns (Work, Automations, Knowledge, System) plus Setup, each entry
 * with one plain line. It replaces the Simple hubs, the Advanced menu, the
 * Overview's tile grid and its admin drawer — and it is why any surface is two
 * clicks from home (sidebar → Everything → the surface), which T2 measures.
 *
 * The list comes from the surface manifest (lib/surfaces.ts), never a copy.
 * A pin (up to three, Q11) puts an entry under the sidebar's items.
 *
 * v1.353.0 (G66): TIERED. Each column lists its everyday entries first; the
 * developer pages (`Surface.advanced`) sit under the column's "More". Folded,
 * "More" is one quiet line that still NAMES them as links (hover says what
 * each is for) — so every surface stays two clicks from home (T2, e2e
 * calm-ui.spec) — and pressing it shows their rows with lines and pins.
 * While the filter has text every match shows as a full row, "More" included.
 */

import Link from "next/link";
import dynamic from "next/dynamic";
import { useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Pin, PinOff, Search } from "lucide-react";
import { PageHeader } from "@/components/PageHeader";
import { PageShell, Reveal } from "@/components/motion";
import { recordOpen } from "@/lib/appTiles";
import { onTabListKeyDown } from "@/lib/tabListKeyDown";
import {
  EVERYTHING_GROUPS,
  MAX_PINS,
  EVERYTHING_TAB_EVENT,
  PINS_EVENT,
  readPins,
  surfacesIn,
  togglePin,
  type Surface,
} from "@/lib/surfaces";

// Everything › Status (redesign S8; the system map since v1.334.0): the
// picture of what is set up, used and in use — the Directory is the list of
// doors, so Status no longer repeats them. Loaded only when the tab is opened.
const StatusOverview = dynamic(() => import("@/components/overview/StatusOverview"), { ssr: false });

type Tab = "directory" | "status";

function matches(s: Surface, q: string): boolean {
  if (!q) return true;
  const hay = [s.label, s.blurb, ...s.aliases].join(" ").toLowerCase();
  return q
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((w) => hay.includes(w));
}

export default function EverythingPage() {
  const [q, setQ] = useState("");
  const [pins, setPins] = useState<string[]>([]);
  const [pinNote, setPinNote] = useState("");
  const [tab, setTab] = useState<Tab>("directory");

  useEffect(() => {
    const fromHash = () => setTab(window.location.hash === "#status" ? "status" : "directory");
    fromHash();
    const onTab = (e: Event) => setTab((e as CustomEvent<Tab>).detail === "status" ? "status" : "directory");
    window.addEventListener("hashchange", fromHash);
    window.addEventListener(EVERYTHING_TAB_EVENT, onTab);
    return () => {
      window.removeEventListener("hashchange", fromHash);
      window.removeEventListener(EVERYTHING_TAB_EVENT, onTab);
    };
  }, []);

  function choose(next: Tab) {
    setTab(next);
    try {
      const url = new URL(window.location.href);
      url.hash = next === "status" ? "status" : "";
      window.history.replaceState(window.history.state, "", url.toString());
    } catch {
      /* no history (tests) */
    }
  }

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

  // Columns whose "More" the person opened (this visit only).
  const [moreOpen, setMoreOpen] = useState<ReadonlySet<string>>(new Set());
  const filtering = q.trim().length > 0;

  const columns = useMemo(
    () =>
      EVERYTHING_GROUPS.map((g) => {
        const found = surfacesIn(g.key).filter((s) => matches(s, q.trim()));
        return { ...g, items: found.filter((s) => !s.advanced), more: found.filter((s) => s.advanced) };
      }).filter((g) => g.items.length + g.more.length > 0),
    [q],
  );

  function toggleMore(key: string) {
    setMoreOpen((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  /** One full entry: icon, name, one line, and the pin door. */
  function entryRow(s: Surface) {
    const Icon = s.icon;
    const pinned = pins.includes(s.href);
    return (
      <li key={s.href} className="group/entry flex items-start gap-1">
        <Link
          href={s.href}
          onClick={() => recordOpen(s.href)}
          data-testid={`everything-link-${s.href.slice(1)}`}
          className="flex min-w-0 flex-1 items-start gap-2.5 rounded-lg px-2 py-1.5 hover:bg-white/[0.04]"
        >
          <Icon size={15} className="mt-0.5 shrink-0 text-accent-soft" aria-hidden />
          <span className="min-w-0">
            <span className="flex items-center gap-1.5 text-[13px] text-zinc-100">
              <span className="truncate">{s.label}</span>
              {s.href.startsWith("/help") && (
                <span
                  data-testid="everything-guide-badge"
                  className="shrink-0 rounded-full border border-white/10 bg-white/[0.04] px-1.5 py-px text-[10px] text-zinc-400"
                >
                  Guide
                </span>
              )}
              {s.href === "/marketplace" && (
                <span className="shrink-0 rounded-full border border-white/10 bg-white/[0.04] px-1.5 py-px text-[10px] text-zinc-400">
                  Apps
                </span>
              )}
            </span>
            <span className="block text-[12px] leading-snug text-zinc-500">{s.blurb}</span>
          </span>
        </Link>
        <button
          type="button"
          onClick={() => onPin(s)}
          aria-pressed={pinned}
          aria-label={pinned ? `Unpin ${s.label} from the sidebar` : `Pin ${s.label} to the sidebar`}
          title={pinned ? "Unpin from the sidebar" : "Pin to the sidebar"}
          className={`mt-1 grid h-7 w-7 shrink-0 place-items-center rounded-md text-zinc-500 hover:text-zinc-200 ${
            pinned ? "text-accent-soft" : "[@media(hover:hover)]:opacity-0 group-hover/entry:opacity-100 focus-visible:opacity-100"
          }`}
        >
          {pinned ? <PinOff size={13} /> : <Pin size={13} />}
        </button>
      </li>
    );
  }

  function onPin(s: Surface) {
    if (!togglePin(s.href)) {
      setPinNote(`You can pin ${MAX_PINS}. Unpin one first.`);
      return;
    }
    setPinNote("");
  }

  return (
    <PageShell>
      <PageHeader title="Everything" subtitle="Every part of Iron Jarvis, grouped, each with one line about what it is for." />
      <div role="tablist" aria-label="Everything" className="flex gap-1 border-b border-white/[0.06]">
        {(
          [
            ["directory", "Directory"],
            ["status", "Status"],
          ] as const
        ).map(([key, label]) => (
          <button
            key={key}
            type="button"
            role="tab"
            id={`everything-tab-${key}`}
            aria-selected={tab === key}
            aria-controls={`everything-panel-${key}`}
            tabIndex={tab === key ? 0 : -1}
            onClick={() => choose(key)}
            onKeyDown={(e) => onTabListKeyDown(e, ["directory", "status"] as const, tab, choose)}
            className={`-mb-px border-b-2 px-3 py-2 text-[13px] transition-colors ${
              tab === key ? "border-accent text-zinc-100" : "border-transparent text-zinc-400 hover:text-zinc-200"
            }`}
          >
            {label}
          </button>
        ))}
      </div>
      {tab === "status" ? (
        <section
          id="everything-panel-status"
          role="tabpanel"
          aria-labelledby="everything-tab-status"
          data-testid="everything-status"
        >
          <StatusOverview embedded />
        </section>
      ) : (
      <section
        id="everything-panel-directory"
        role="tabpanel"
        aria-labelledby="everything-tab-directory"
        data-testid="everything-directory"
        className="space-y-6"
      >
      <Reveal>
        <div className="relative isolate max-w-md">
          <Search size={14} className="pointer-events-none absolute left-3 top-1/2 z-[1] -translate-y-1/2 text-zinc-500" aria-hidden />
          <label htmlFor="everything-filter" className="sr-only">
            Filter
          </label>
          <input
            id="everything-filter"
            data-testid="everything-filter"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Filter…"
            className="field w-full pl-8"
          />
        </div>
        {pinNote && (
          <p role="status" className="mt-2 text-[12px] text-tone-warn">
            {pinNote}
          </p>
        )}
      </Reveal>
      <Reveal>
        {columns.length === 0 ? (
          <p className="text-[13px] text-zinc-400">Nothing matches “{q.trim()}”. Try Ctrl K — it also searches settings and chats.</p>
        ) : (
          <div className="grid grid-cols-[minmax(0,1fr)] gap-6 sm:grid-cols-2 xl:grid-cols-5" data-testid="everything-grid">
            {columns.map((g) => (
              <section key={g.key} aria-labelledby={`everything-${g.key}`} data-testid={`everything-group-${g.key}`}>
                <h2 id={`everything-${g.key}`} className="text-[13px] font-semibold text-zinc-300">
                  {g.label}
                </h2>
                <p className="mb-2 text-[12px] text-zinc-500">{g.hint}</p>
                {g.items.length > 0 && <ul className="space-y-1">{g.items.map(entryRow)}</ul>}
                {g.more.length > 0 && (() => {
                  const open = filtering || moreOpen.has(g.key);
                  const regionId = `everything-more-${g.key}`;
                  const Chevron = open ? ChevronDown : ChevronRight;
                  // The fold: quiet grey words, no box. Folded, the developer
                  // pages are still named (and linked) on one line.
                  const toggle = filtering ? (
                    <span className="inline-flex items-center gap-1 px-2 text-[12px] text-zinc-500">More</span>
                  ) : (
                    <button
                      type="button"
                      onClick={() => toggleMore(g.key)}
                      aria-expanded={open}
                      aria-controls={regionId}
                      aria-label={`More ${g.label} pages`}
                      data-testid={`everything-more-toggle-${g.key}`}
                      className="inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[12px] text-zinc-500 hover:text-zinc-200"
                    >
                      <Chevron size={13} aria-hidden />
                      More
                    </button>
                  );
                  // The toggle keeps ONE place in the tree whether open or
                  // folded, so a keyboard press never loses focus.
                  return (
                    <div id={regionId} data-testid={regionId} data-open={open ? "true" : "false"} className="mt-2">
                      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-zinc-500">
                        {toggle}
                        {!open &&
                          g.more.map((s, i) => (
                            <span key={s.href} className="inline-flex items-center gap-2">
                              <Link
                                href={s.href}
                                onClick={() => recordOpen(s.href)}
                                title={s.blurb}
                                data-testid={`everything-link-${s.href.slice(1)}`}
                                className="rounded text-zinc-400 hover:text-zinc-200"
                              >
                                {s.label}
                              </Link>
                              {i < g.more.length - 1 && <span aria-hidden>·</span>}
                            </span>
                          ))}
                      </div>
                      {open && <ul className="mt-1 space-y-1">{g.more.map(entryRow)}</ul>}
                    </div>
                  );
                })()}
              </section>
            ))}
          </div>
        )}
      </Reveal>
      </section>
      )}
    </PageShell>
  );
}
