"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { ArrowRight, BadgeCheck, Check, Plus } from "lucide-react";
import { BrandBadge } from "@/components/BrandGlyph";
import { onTabListKeyDown } from "@/lib/tabListKeyDown";
import {
  ConnectorSetupModal,
  type ConnectorSetupField,
  type ConnectorSetupFieldOption,
  type ConnectorSetupItem,
} from "@/components/plugins/ConnectorSetupModal";
import {
  POPULAR_ADD_LABEL,
  POPULAR_ADDED_BADGE,
  POPULAR_HEADING,
  POPULAR_SHOW_ALL,
  POPULAR_TAB_POPULAR,
  POPULAR_TAB_PRACTICE,
} from "@/lib/pluginWords";

export type PopularFieldOption = ConnectorSetupFieldOption;
export type PopularField = ConnectorSetupField;
export type PopularPluginItem = ConnectorSetupItem;

interface PopularPluginsProps {
  items: readonly PopularPluginItem[];
  onConnected: () => Promise<void> | void;
  openCatalogId?: string | null;
  onOpenedCatalog?: () => void;
}

type TabKey = "popular" | "practice";
const POPULAR_TABS: readonly TabKey[] = ["popular", "practice"];

export function PopularPlugins({ items, onConnected, openCatalogId, onOpenedCatalog }: PopularPluginsProps) {
  const [tab, setTab] = useState<TabKey>("popular");
  const [selected, setSelected] = useState<PopularPluginItem | null>(null);
  const [doneMsg, setDoneMsg] = useState<string | null>(null);

  const popularCount = useMemo(() => items.filter((i) => i.group === "popular").length, [items]);
  const practiceCount = useMemo(() => items.filter((i) => i.group === "practice").length, [items]);
  const visible = useMemo(() => items.filter((i) => i.group === tab), [items, tab]);

  useEffect(() => {
    if (!openCatalogId) return;
    const found = items.find((i) => i.id === openCatalogId);
    if (!found) return;
    if (found.group === "practice") setTab("practice");
    else setTab("popular");
    setDoneMsg(null);
    setSelected(found);
    onOpenedCatalog?.();
  }, [openCatalogId, items, onOpenedCatalog]);

  if (items.length === 0) return null;

  return (
    <section
      aria-labelledby="popular-plugins-heading"
      className="pt-6 border-t border-white/[0.08] space-y-4"
      data-testid="popular-plugins-section"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <h2
            id="popular-plugins-heading"
            className="text-base font-semibold tracking-tight text-zinc-100"
          >
            {POPULAR_HEADING}
          </h2>
          {practiceCount > 0 && popularCount > 0 && (
            <div
              role="tablist"
              aria-label="Popular plug-in categories"
              className="inline-flex items-center rounded-lg border border-white/[0.08] bg-white/[0.03] p-0.5 text-xs"
            >
              <button
                type="button"
                role="tab"
                id="popular-tab-popular"
                aria-selected={tab === "popular"}
                aria-controls="popular-panel-popular"
                tabIndex={tab === "popular" ? 0 : -1}
                onClick={() => setTab("popular")}
                onKeyDown={(e) => onTabListKeyDown(e, POPULAR_TABS, tab, setTab)}
                data-testid="popular-tab-popular"
                className={`rounded-md px-2.5 py-1 font-medium transition-colors ${
                  tab === "popular"
                    ? "bg-white/[0.1] text-zinc-100 shadow-sm"
                    : "text-zinc-400 hover:text-zinc-200"
                }`}
              >
                {POPULAR_TAB_POPULAR}
              </button>
              <button
                type="button"
                role="tab"
                id="popular-tab-practice"
                aria-selected={tab === "practice"}
                aria-controls="popular-panel-practice"
                tabIndex={tab === "practice" ? 0 : -1}
                onClick={() => setTab("practice")}
                onKeyDown={(e) => onTabListKeyDown(e, POPULAR_TABS, tab, setTab)}
                data-testid="popular-tab-practice"
                className={`rounded-md px-2.5 py-1 font-medium transition-colors ${
                  tab === "practice"
                    ? "bg-white/[0.1] text-zinc-100 shadow-sm"
                    : "text-zinc-400 hover:text-zinc-200"
                }`}
              >
                {POPULAR_TAB_PRACTICE}
              </button>
            </div>
          )}
        </div>

        <Link
          href="/settings?section=connections-apps"
          data-testid="popular-show-all"
          className="inline-flex items-center gap-1.5 text-sm font-medium text-zinc-400 transition-colors hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 rounded-md px-1.5 py-0.5"
        >
          <span>{POPULAR_SHOW_ALL}</span>
          <ArrowRight size={15} aria-hidden />
        </Link>
      </div>

      {doneMsg && !selected && (
        <p role="status" className="text-xs text-emerald-400" data-testid="popular-connect-note">
          {doneMsg}
        </p>
      )}

      <div
        id={practiceCount > 0 && popularCount > 0 ? `popular-panel-${tab}` : undefined}
        role={practiceCount > 0 && popularCount > 0 ? "tabpanel" : undefined}
        aria-labelledby={practiceCount > 0 && popularCount > 0 ? `popular-tab-${tab}` : undefined}
        className="grid grid-cols-1 md:grid-cols-2 gap-x-8"
        data-testid="popular-plugins-grid"
      >
        {visible.map((item) => (
          <div
            key={item.id}
            data-testid={`popular-card-${item.id}`}
            className="group relative flex items-center gap-3.5 border-b border-white/[0.07] px-3 py-3.5 -mx-3 rounded-xl transition-colors hover:bg-white/[0.04] focus-within:bg-white/[0.04]"
          >
            <BrandBadge id={item.id} name={item.name} />

            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-1.5 min-w-0">
                <span className="truncate text-sm font-semibold text-zinc-100">
                  {item.name}
                </span>
                {item.verified && (
                  <span
                    title={item.verified_note || undefined}
                    aria-label={item.verified_note || "Official"}
                    className="inline-flex shrink-0 text-zinc-400"
                    data-testid={`popular-verified-${item.id}`}
                  >
                    <BadgeCheck size={14} aria-hidden />
                  </span>
                )}
              </div>
              <p className="mt-0.5 truncate text-xs text-zinc-400">{item.blurb}</p>
              <div className="mt-1 flex items-center gap-1.5 text-[11px] text-zinc-500">
                <span>{item.kind_label}</span>
                {item.maker && (
                  <>
                    <span aria-hidden>·</span>
                    <span>By {item.maker}</span>
                  </>
                )}
              </div>
            </div>

            <div className="shrink-0 pl-2">
              {item.connected ? (
                <span
                  data-testid={`popular-added-${item.id}`}
                  className="inline-flex items-center gap-1 rounded-md border border-emerald-400/25 bg-emerald-500/10 px-2 py-1 text-[11px] font-medium text-emerald-300"
                >
                  <Check size={12} aria-hidden />
                  {POPULAR_ADDED_BADGE}
                </span>
              ) : (
                <button
                  type="button"
                  onClick={() => {
                    setDoneMsg(null);
                    setSelected(item);
                  }}
                  aria-label={POPULAR_ADD_LABEL(item.name)}
                  data-testid={`popular-add-${item.id}`}
                  className="grid h-8 w-8 place-items-center rounded-lg border border-white/[0.1] bg-white/[0.04] text-zinc-300 transition-all hover:border-white/25 hover:bg-white/[0.12] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
                >
                  <Plus size={15} aria-hidden />
                </button>
              )}
            </div>
          </div>
        ))}
      </div>

      {selected && (
        <ConnectorSetupModal
          item={selected}
          onClose={() => setSelected(null)}
          onConnected={async (msg) => {
            if (msg) setDoneMsg(msg);
            await onConnected();
          }}
        />
      )}
    </section>
  );
}
