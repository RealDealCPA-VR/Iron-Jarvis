"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { ArrowRight, BadgeCheck, Check, ExternalLink, FolderOpen, Plus, ShieldCheck, X } from "lucide-react";
import { BrandBadge } from "@/components/BrandGlyph";
import { ApiError, post } from "@/lib/api";
import {
  POPULAR_ADD_LABEL,
  POPULAR_ADDED_BADGE,
  POPULAR_CONNECT_BTN,
  POPULAR_HEADING,
  POPULAR_OPEN_DIRECTORY,
  POPULAR_SHOW_ALL,
  POPULAR_SIGNIN_BTN,
  POPULAR_TAB_POPULAR,
  POPULAR_TAB_PRACTICE,
} from "@/lib/pluginWords";

export interface PopularFieldOption {
  value: string;
  label: string;
  help?: string;
}

export interface PopularField {
  name: string;
  label: string;
  help?: string;
  kind: "secret" | "env" | "arg";
  optional?: boolean;
  options?: PopularFieldOption[];
}

export interface PopularPluginItem {
  id: string;
  name: string;
  category: string;
  group: "popular" | "practice" | string;
  glyph: string;
  blurb: string;
  unlocks: string;
  maker: string;
  kind_label: string;
  verified: boolean;
  verified_note: string;
  connect_via: string;
  hosted: boolean;
  hosted_url: string;
  connected: boolean;
  fields: PopularField[];
  needs: string;
  scopes: string[];
  provider: string;
  docs_url: string;
  locked?: boolean;
  has_signin?: boolean;
  synced_folders?: { label: string; path: string }[];
}

interface PopularPluginsProps {
  items: readonly PopularPluginItem[];
  onConnected: () => Promise<void> | void;
  openCatalogId?: string | null;
  onOpenedCatalog?: () => void;
}

type TabKey = "popular" | "practice";

export function PopularPlugins({ items, onConnected, openCatalogId, onOpenedCatalog }: PopularPluginsProps) {
  const [tab, setTab] = useState<TabKey>("popular");
  const [selected, setSelected] = useState<PopularPluginItem | null>(null);
  const [values, setValues] = useState<Record<string, string>>({});
  const [submitting, setSubmitting] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [doneMsg, setDoneMsg] = useState<string | null>(null);

  const popularCount = useMemo(() => items.filter((i) => i.group === "popular").length, [items]);
  const practiceCount = useMemo(() => items.filter((i) => i.group === "practice").length, [items]);
  const visible = useMemo(() => items.filter((i) => i.group === tab), [items, tab]);

  if (items.length === 0) return null;

  function openCard(item: PopularPluginItem) {
    const initial: Record<string, string> = {};
    for (const f of item.fields ?? []) {
      if (f.options && f.options.length > 0) {
        initial[f.name] = f.options[0].value;
      } else {
        initial[f.name] = "";
      }
    }
    setValues(initial);
    setErr(null);
    setDoneMsg(null);
    setSelected(item);
  }

  function closeCard() {
    if (submitting) return;
    setSelected(null);
    setErr(null);
    setDoneMsg(null);
  }

  useEffect(() => {
    if (!openCatalogId) return;
    const found = items.find((i) => i.id === openCatalogId);
    if (!found) return;
    if (found.group === "practice") setTab("practice");
    else setTab("popular");
    const initial: Record<string, string> = {};
    for (const f of found.fields ?? []) {
      initial[f.name] = f.options && f.options.length > 0 ? f.options[0].value : "";
    }
    setValues(initial);
    setErr(null);
    setDoneMsg(null);
    setSelected(found);
    onOpenedCatalog?.();
  }, [openCatalogId, items, onOpenedCatalog]);

  useEffect(() => {
    if (!selected) return;
    function onKeyDown(ev: KeyboardEvent) {
      if (ev.key === "Escape" && !submitting) {
        setSelected(null);
        setErr(null);
        setDoneMsg(null);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selected, submitting]);

  async function connectSyncedFolder(folder: { label: string; path: string }) {
    if (!selected || submitting) return;
    setSubmitting(true);
    setErr(null);
    setDoneMsg(null);
    try {
      const slug = folder.label
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "_")
        .replace(/^_+|_+$/g, "") || selected.id;
      await post("/ltm/sources", {
        name: slug,
        kind: "markdown",
        path: folder.path,
      });
      setDoneMsg(`Added local folder "${folder.label}" as a private memory base (no sign-in needed).`);
      await onConnected();
      setSelected(null);
    } catch (caught) {
      const msg =
        caught instanceof ApiError
          ? caught.message
          : caught instanceof Error
            ? caught.message
            : "Could not add that local folder just now.";
      setErr(msg);
    } finally {
      setSubmitting(false);
    }
  }

  async function submitConnect(e: React.FormEvent) {
    e.preventDefault();
    if (!selected || submitting) return;
    setSubmitting(true);
    setErr(null);
    setDoneMsg(null);
    try {
      if (selected.hosted && selected.hosted_url) {
        await post("/mcp/servers", {
          name: selected.id,
          transport: "http",
          url: selected.hosted_url,
        });
        try {
          const sign = await post<{ address?: string; company?: string }>(
            `/mcp/servers/${encodeURIComponent(selected.id)}/sign-in`,
            {},
          );
          if (sign?.address && typeof window !== "undefined") {
            window.open(sign.address, "_blank", "noopener,noreferrer");
          }
          setDoneMsg(`Added ${selected.name}. Complete sign-in in the browser window that opened.`);
        } catch {
          setDoneMsg(`Added ${selected.name}. Open Tools to finish signing in.`);
        }
      } else {
        const res = await post<{
          auth_url?: string;
          url?: string;
          detail?: string;
          test?: { ok?: boolean; detail?: string };
        }>(
          `/connectors/${encodeURIComponent(selected.id)}/connect`,
          { values },
        );
        const authUrl = res?.auth_url || res?.url;
        if (authUrl && typeof window !== "undefined") {
          window.open(authUrl, "_blank", "noopener,noreferrer");
          setDoneMsg(`Started sign-in for ${selected.name} in your browser.`);
        } else if (res?.test?.ok === false && res.test.detail) {
          setDoneMsg(res.test.detail);
        } else {
          setDoneMsg(`${selected.name} is connected.`);
        }
      }
      await onConnected();
      setSelected(null);
    } catch (caught) {
      const msg =
        caught instanceof ApiError
          ? caught.message
          : caught instanceof Error
            ? caught.message
            : "Could not add this plug-in just now.";
      setErr(msg);
    } finally {
      setSubmitting(false);
    }
  }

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
                aria-selected={tab === "popular"}
                onClick={() => setTab("popular")}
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
                aria-selected={tab === "practice"}
                onClick={() => setTab("practice")}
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
                  onClick={() => openCard(item)}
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
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="popular-connect-title"
          data-testid="popular-connect-dialog"
          onClick={(ev) => {
            if (ev.target === ev.currentTarget) closeCard();
          }}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4"
        >
          <div className="w-full max-w-md rounded-2xl border border-white/[0.12] bg-zinc-950/95 p-5 shadow-2xl space-y-4">
            <div className="flex items-start justify-between gap-3">
              <div className="flex items-center gap-3 min-w-0">
                <BrandBadge id={selected.id} name={selected.name} />
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5">
                    <h3
                      id="popular-connect-title"
                      className="truncate text-base font-semibold text-zinc-100"
                    >
                      {selected.name}
                    </h3>
                    {selected.verified && (
                      <BadgeCheck
                        size={15}
                        className="shrink-0 text-emerald-400"
                        aria-hidden
                      />
                    )}
                  </div>
                  <p className="text-xs text-zinc-400">
                    {selected.kind_label}
                    {selected.maker ? ` · By ${selected.maker}` : ""}
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={closeCard}
                aria-label="Close"
                className="rounded-lg p-1 text-zinc-400 hover:bg-white/[0.08] hover:text-zinc-100"
              >
                <X size={16} aria-hidden />
              </button>
            </div>

            <p className="text-sm text-zinc-300 leading-relaxed">{selected.unlocks || selected.blurb}</p>

            {selected.verified && selected.verified_note && (
              <div className="flex items-center gap-2 rounded-lg border border-emerald-400/25 bg-emerald-400/[0.06] px-3 py-2 text-xs text-emerald-300">
                <ShieldCheck size={14} className="shrink-0" aria-hidden />
                <span>{selected.verified_note}</span>
              </div>
            )}

            {selected.scopes.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {selected.scopes.map((s) => (
                  <span
                    key={s}
                    className="rounded-md border border-white/[0.08] bg-white/[0.03] px-2 py-0.5 text-[11px] text-zinc-400"
                  >
                    {s}
                  </span>
                ))}
              </div>
            )}

            {selected.synced_folders && selected.synced_folders.length > 0 && (
              <div
                data-testid="popular-synced-folders"
                className="rounded-xl border border-emerald-400/25 bg-emerald-500/10 p-3 space-y-2"
              >
                <div className="flex items-center gap-1.5 text-xs font-medium text-emerald-300">
                  <FolderOpen size={14} className="shrink-0" aria-hidden />
                  <span>Local synced folder found on this PC (zero sign-in, 100% local)</span>
                </div>
                <div className="space-y-1.5">
                  {selected.synced_folders.slice(0, 2).map((folder) => (
                    <div
                      key={folder.path}
                      className="flex items-center justify-between gap-2 rounded-lg border border-white/[0.08] bg-white/[0.03] px-2.5 py-1.5"
                    >
                      <div className="min-w-0">
                        <div className="truncate text-xs font-medium text-zinc-100">{folder.label}</div>
                        <div className="truncate text-[11px] text-zinc-400">{folder.path}</div>
                      </div>
                      <button
                        type="button"
                        disabled={submitting}
                        onClick={() => void connectSyncedFolder(folder)}
                        data-testid={`popular-use-local-${selected.id}`}
                        className="btn-ghost btn-sm shrink-0 text-xs text-emerald-300"
                      >
                        Use local folder
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {selected.needs && (
              <p className="rounded-lg border border-amber-400/20 bg-amber-400/10 px-3 py-2 text-xs text-amber-200/90">
                {selected.needs}
              </p>
            )}

            <form onSubmit={(e) => void submitConnect(e)} className="space-y-3">
              {selected.fields.map((f) => (
                <div key={f.name} className="space-y-1">
                  <label
                    htmlFor={`popular-field-${f.name}`}
                    className="block text-xs font-medium text-zinc-200"
                  >
                    {f.label}
                    {f.optional ? <span className="ml-1 text-zinc-500">(optional)</span> : null}
                  </label>
                  {f.options && f.options.length > 0 ? (
                    <div className="space-y-1.5">
                      {f.options.map((opt) => (
                        <label
                          key={opt.value}
                          className={`flex cursor-pointer items-start gap-2 rounded-lg border px-3 py-2 text-xs transition-colors ${
                            values[f.name] === opt.value
                              ? "border-accent/50 bg-accent/10 text-zinc-100"
                              : "border-white/[0.08] bg-white/[0.02] text-zinc-300 hover:bg-white/[0.04]"
                          }`}
                        >
                          <input
                            type="radio"
                            name={f.name}
                            value={opt.value}
                            checked={values[f.name] === opt.value}
                            onChange={() => setValues((prev) => ({ ...prev, [f.name]: opt.value }))}
                            className="mt-0.5"
                          />
                          <span>
                            <span className="font-medium">{opt.label}</span>
                            {opt.help ? <span className="block text-zinc-400 mt-0.5">{opt.help}</span> : null}
                          </span>
                        </label>
                      ))}
                    </div>
                  ) : (
                    <input
                      id={`popular-field-${f.name}`}
                      type={f.kind === "secret" ? "password" : "text"}
                      autoComplete="off"
                      required={!f.optional}
                      value={values[f.name] ?? ""}
                      onChange={(e) => setValues((prev) => ({ ...prev, [f.name]: e.target.value }))}
                      placeholder={f.help || f.label}
                      className="w-full rounded-lg border border-white/[0.12] bg-white/[0.04] px-3 py-2 text-sm text-zinc-100 placeholder:text-zinc-500 focus:border-accent/60 focus:outline-none"
                    />
                  )}
                  {f.help && !(f.options && f.options.length > 0) && (
                    <p className="text-[11px] text-zinc-500">{f.help}</p>
                  )}
                </div>
              ))}

              {err && (
                <p role="alert" className="text-xs text-rose-400" data-testid="popular-connect-error">
                  {err}
                </p>
              )}

              <div className="flex items-center justify-between gap-2 pt-2">
                {selected.docs_url ? (
                  <a
                    href={selected.docs_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 text-xs text-zinc-400 hover:text-zinc-200"
                  >
                    <span>Docs</span>
                    <ExternalLink size={12} aria-hidden />
                  </a>
                ) : (
                  <span />
                )}

                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={closeCard}
                    className="btn-ghost btn-sm"
                    disabled={submitting}
                  >
                    Cancel
                  </button>
                  {selected.connect_via === "oauth" && selected.needs ? (
                    <Link
                      href={`/settings?section=connections-apps&connect=${encodeURIComponent(selected.id)}`}
                      className="btn-accent btn-sm"
                    >
                      {POPULAR_OPEN_DIRECTORY}
                    </Link>
                  ) : (
                    <button
                      type="submit"
                      disabled={submitting}
                      data-testid="popular-connect-submit"
                      className="btn-accent btn-sm"
                    >
                      {submitting
                        ? "Adding…"
                        : selected.hosted
                          ? POPULAR_SIGNIN_BTN
                          : POPULAR_CONNECT_BTN}
                    </button>
                  )}
                </div>
              </div>
            </form>
          </div>
        </div>
      )}
    </section>
  );
}
