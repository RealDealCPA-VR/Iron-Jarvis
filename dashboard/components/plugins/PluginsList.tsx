"use client";

/**
 * The Plug-ins page's list (plug-in plan P1a, docs/PACKS-PLAN-2026-12-19.md): the left
 * pane's fourth row. Everything the user added from OUTSIDE Iron Jarvis, one
 * row each — extensions, web services, memory bases, programs on this PC —
 * from ONE read (`GET /plugins`, daemon/routes/plugins.py over
 * kits/inventory.collect). The skills from another tool's folder are one
 * quiet line with a link to Skills, never a row each. What the user made here
 * (agents, workflows, custom tools, their own skills) is not listed.
 *
 * IT DECIDES NOTHING. A row's switch is the switch its kind ALREADY has, and
 * presses that kind's own door: an extension's `PATCH /mcp/servers/{name}`
 * (the Tools page's switch, with its words) and a web service's `POST
 * /integrations/{id}/enable` (the Connections page's). A memory base (always
 * searched) and a program (No, Read only, Read and act) have no on/off door,
 * so their rows say how they are in words and link to the page where they
 * are managed: never a control that does nothing. Whatever a door refuses
 * (a locked extension's, for one) is said in its own words.
 *
 * A store that could not be read is said so by name and never shown as
 * empty; the empty state shows only when every store was read and nothing
 * was added. Reads once when shown and after each press, a refused press
 * too (the door may have applied it). A press's note shows only once the
 * list after it was read; a re-read that fails says so, with Try again,
 * instead of a note over switches that may be out of date. Never on a clock.
 *
 * A PRESS NEVER MOVES A ROW. The note after a press and the failed-re-read
 * line are drawn BELOW the list (after the "more" line, before the skills
 * line), so switching several things off in a row lands each press on the
 * switch that was there; a line above the list pushed every row down by one
 * or two lines after the first press. A note out of the window is brought
 * into view only as far as needed (`scrollIntoView({ block: "nearest" })`:
 * a visible one moves nothing). The could-not-be-read sentences stay above
 * the list: they are there from the first paint, never added by a press.
 *
 * A program's row says its answer in the Programs page's own words
 * (`accessWords`); a program's path (its `id`, what its door takes) is never
 * written into the page.
 */

import dynamic from "next/dynamic";
import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { AlertTriangle, FolderKanban, Lock, Monitor, Plug, Plus, RotateCcw, Shield, Trash2, Undo2 } from "lucide-react";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { Empty, SkeletonRows } from "@/components/ui";
import { PackSwitch } from "@/components/tools/PackSwitch";
import { PopularPlugins, type PopularPluginItem } from "@/components/plugins/PopularPlugins";
import { PluginAddBox } from "@/components/plugins/PluginAddBox";
import type { PluginScreenInfo } from "@/components/plugins/PluginScreenFrame";
import { ApiError, get, patch, post } from "@/lib/api";
import { failureOf, type FailureLike } from "@/lib/loadFailed";
import { packSwitchLabel, packSwitchTitle, switchedNote, type SwitchAnswer } from "@/lib/extensionWords";
import { accessWords } from "@/lib/programWords";

const PluginScreenFrame = dynamic(
  () => import("@/components/plugins/PluginScreenFrame").then((m) => ({ default: m.PluginScreenFrame })),
  { ssr: false },
);
import {
  EMPTY_BODY,
  EMPTY_TITLE,
  EXTENSION_PAGE,
  KIND_WORDS,
  LOAD_THING,
  MEMORY_BASE_STATE,
  MORE_WORDS,
  OPEN_SCREEN_BUTTON,
  PLACE_WORDS,
  PLUGIN_KINDS,
  PLUGINS_PATH,
  REACH_LABELS,
  REFRESH_THING,
  REMOVE_BUTTON,
  ROLLBACK_BUTTON,
  SCOPE_ALL_PROJECTS,
  SCOPE_PROJECT_LABEL,
  SKILLS_LINK,
  UNDO_REMOVE_BUTTON,
  originWords,
  placeLinkName,
  skillsLine,
  unreadableWords,
  webServiceSwitchTitle,
  webServiceSwitchedWords,
  type PluginKind,
} from "@/lib/pluginWords";

/** One row of the read. */
export interface PluginRow {
  kind: PluginKind;
  id: string;
  name: string;
  origin: string;
  on: boolean;
  global_on?: boolean;
  scoped?: boolean;
  /** A program's answer ("off" | "read" | "act"); null for every other kind. */
  access?: string | null;
  /** True only where the kind already has an on/off door. */
  switch: boolean;
  /** The page where it is managed. */
  place: string;
  reach?: string | null;
  reach_hosts?: string[];
}

export interface InstalledKitRow {
  id: string;
  name: string;
  version: string;
  description: string;
  enabled: boolean;
  units: { kind: string; name: string; path: string }[];
  reach: string;
  reach_hosts?: string[];
  has_previous_version?: boolean;
}

export interface PluginNoticeRow {
  kind: string;
  id: string;
  message: string;
  created_at: string;
}

export interface PluginSuggestionRow {
  id: string;
  catalog_id: string;
  name: string;
  maker?: string;
  blurb?: string;
  topic?: string;
}

/** `GET /plugins`. */
export interface PluginsRead {
  plugins: PluginRow[];
  kinds: { kind: string; more: boolean }[];
  skills_elsewhere: number;
  skills_place: string;
  unreadable: { kind: string; reason: string }[];
  popular?: PopularPluginItem[];
  projects?: { id: string; name: string }[];
  project?: string;
  kits?: InstalledKitRow[];
  screens?: PluginScreenInfo[];
  notices?: PluginNoticeRow[];
  suggestions?: PluginSuggestionRow[];
}

const rowKey = (r: PluginRow) => `${r.kind}:${r.id}`;

export function PluginsList() {
  const [data, setData] = useState<PluginsRead | null>(null);
  const [error, setError] = useState<FailureLike | null>(null);
  /** Selected project id for per-project switches ("" = Everywhere). */
  const [project, setProject] = useState<string>("");
  /** The rows whose press is still on its way: a press on another row never
   *  frees one of these. */
  const [busy, setBusy] = useState<ReadonlySet<string>>(() => new Set());
  const [note, setNote] = useState<{ text: string; warn: boolean } | null>(null);
  const [undoBanner, setUndoBanner] = useState<{ undoId: string; name: string } | null>(null);
  const [openScreen, setOpenScreen] = useState<PluginScreenInfo | null>(null);
  /** The lines a press adds, under the list. */
  const saidRef = useRef<HTMLDivElement | null>(null);

  // A press's line out of the window comes into view as far as needed; one
  // already visible moves nothing (and a row never moves: it is under them).
  useEffect(() => {
    const el = saidRef.current;
    if (el && typeof el.scrollIntoView === "function") el.scrollIntoView({ block: "nearest" });
  }, [note, error]);

  /** True when the list was read. */
  const load = useCallback(async (proj?: string): Promise<boolean> => {
    const targetProject = proj !== undefined ? proj : project;
    const url = targetProject
      ? `${PLUGINS_PATH}?project=${encodeURIComponent(targetProject)}`
      : PLUGINS_PATH;
    try {
      const got = await get<PluginsRead>(url);
      setData(got);
      setError(null);
      return true;
    } catch (err) {
      setError(failureOf(err));
      return false;
    }
  }, [project]);

  useEffect(() => {
    void load();
  }, [load]);

  /** The kind's OWN door (or per-project scope when a project is selected). */
  async function flip(row: PluginRow, next: boolean) {
    const key = rowKey(row);
    setBusy((prev) => new Set(prev).add(key));
    setNote(null);
    let said: { text: string; warn: boolean } | null = null;
    try {
      if (project) {
        await patch("/plugins/scope", {
          kind: row.kind,
          id: row.id,
          scope: project,
          enabled: next,
        });
        said = {
          text: `"${row.name}" is ${next ? "on" : "off"} for this project.`,
          warn: false,
        };
      } else if (row.kind === "extension") {
        const res = await patch<SwitchAnswer>(`/mcp/servers/${encodeURIComponent(row.id)}`, { enabled: next });
        said = switchedNote(row.name, next, res, EXTENSION_PAGE);
      } else if (row.kind === "web_service") {
        await post(`/integrations/${encodeURIComponent(row.id)}/enable`, { enabled: next });
        said = { text: webServiceSwitchedWords(row.name, next), warn: false };
      }
    } catch (err) {
      // A refusal is said in the door's own words; the list is still read
      // again below (the door may have applied it).
      setNote({ text: err instanceof ApiError ? err.message : String(err), warn: true });
    }
    try {
      // Only a list read after the press may carry its note: a failed
      // re-read is said by the refresh line instead.
      if ((await load()) && said) setNote(said);
    } finally {
      setBusy((prev) => {
        const out = new Set(prev);
        out.delete(key);
        return out;
      });
    }
  }

  async function removeInstalledKit(kit: InstalledKitRow) {
    setNote(null);
    try {
      const res = await post<{ undo_id?: string }>(`/plugins/${encodeURIComponent(kit.id)}/remove`, {});
      if (res?.undo_id) {
        setUndoBanner({ undoId: res.undo_id, name: kit.name });
      }
      await load();
    } catch (err) {
      setNote({ text: err instanceof ApiError ? err.message : "Could not remove plug-in.", warn: true });
    }
  }

  async function undoRemovedKit() {
    if (!undoBanner) return;
    try {
      await post(`/plugins/undo/${encodeURIComponent(undoBanner.undoId)}`, {});
      setUndoBanner(null);
      await load();
      setNote({ text: `Put "${undoBanner.name}" back.`, warn: false });
    } catch (err) {
      setNote({ text: err instanceof ApiError ? err.message : "Could not undo removal.", warn: true });
    }
  }

  async function rollbackInstalledKit(kit: InstalledKitRow) {
    try {
      const res = await post<{ version?: string }>(`/plugins/${encodeURIComponent(kit.id)}/rollback`, {});
      await load();
      setNote({ text: `Put "${kit.name}" back to version ${res?.version || "before"}.`, warn: false });
    } catch (err) {
      setNote({ text: err instanceof ApiError ? err.message : "Could not restore previous version.", warn: true });
    }
  }

  async function dismissNotice(n: PluginNoticeRow) {
    try {
      await post("/plugins/notices/dismiss", { kind: n.kind, id: n.id });
      await load();
    } catch {
      // ignore dismiss errors
    }
  }

  async function dismissSuggestion(s: PluginSuggestionRow) {
    try {
      await post("/plugins/suggestions/dismiss", { id: s.id });
      await load();
    } catch {
      // ignore dismiss errors
    }
  }

  async function resetRowScope(row: PluginRow) {
    if (!project) return;
    const key = rowKey(row);
    setBusy((prev) => new Set(prev).add(key));
    setNote(null);
    try {
      await patch("/plugins/scope", { kind: row.kind, id: row.id, scope: project, enabled: null });
      if (await load()) {
        setNote({ text: `"${row.name}" now follows your global setting in this project.`, warn: false });
      }
    } catch (err) {
      setNote({ text: err instanceof ApiError ? err.message : String(err), warn: true });
    } finally {
      setBusy((prev) => {
        const out = new Set(prev);
        out.delete(key);
        return out;
      });
    }
  }

  async function changeKitReach(kit: InstalledKitRow, level: string) {
    setNote(null);
    try {
      await patch(`/plugins/kit/${encodeURIComponent(kit.id)}/reach`, {
        level,
        hosts: kit.reach_hosts ?? [],
        approved: true,
      });
      if (await load()) {
        setNote({ text: `"${kit.name}" reach updated to ${REACH_LABELS[level] ?? level}.`, warn: false });
      }
    } catch (err) {
      setNote({ text: err instanceof ApiError ? err.message : "Could not change reach.", warn: true });
    }
  }

  if (!data) {
    return error ? (
      <LoadFailedLine thing={LOAD_THING} error={error} onRetry={() => void load()} testId="plugins-load-failed" />
    ) : (
      <div data-testid="plugins-loading" aria-busy="true" aria-label="Loading plug-ins">
        <SkeletonRows rows={4} />
      </div>
    );
  }

  const unreadable = data.unreadable;
  const cut = new Set(data.kinds.filter((k) => k.more).map((k) => k.kind));
  const rows = [...data.plugins].sort((a, b) => PLUGIN_KINDS.indexOf(a.kind) - PLUGIN_KINDS.indexOf(b.kind));
  const nothing = rows.length === 0 && unreadable.length === 0;

  const projects = data.projects ?? [];
  const kits = data.kits ?? [];
  const screens = data.screens ?? [];
  const notices = data.notices ?? [];
  const suggestions = data.suggestions ?? [];

  return (
    <div className="space-y-5" data-testid="plugins-page">
      <div className="flex flex-wrap items-center justify-between gap-2" data-testid="plugins-actions">
        <div className="flex items-center gap-2">
          {projects.length > 0 && (
            <label className="inline-flex items-center gap-2 rounded-lg border border-white/[0.1] bg-white/[0.03] px-2.5 py-1 text-xs text-zinc-300">
              <FolderKanban size={13} className="text-zinc-400" aria-hidden />
              <span>{SCOPE_PROJECT_LABEL}</span>
              <select
                value={project}
                onChange={(e) => {
                  // setProject updates `load`'s dep and triggers the effect once —
                  // calling load(nextProj) here too issued a duplicate GET.
                  setProject(e.target.value);
                }}
                aria-label="Project scope"
                data-testid="plugins-project-select"
                className="bg-transparent text-zinc-100 focus:outline-none"
              >
                <option value="" className="bg-zinc-900 text-zinc-100">
                  {SCOPE_ALL_PROJECTS}
                </option>
                {projects.map((p) => (
                  <option key={p.id} value={p.id} className="bg-zinc-900 text-zinc-100">
                    {p.name}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
        <div className="flex flex-wrap items-center justify-end gap-2">
          <Link
            href="/tools"
            data-testid="plugins-open-tools"
            className="btn-ghost btn-sm inline-flex items-center gap-1.5 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
          >
            Tools
          </Link>
          <Link
            href="/marketplace"
            data-testid="plugins-add"
            className="btn-accent btn-sm inline-flex items-center gap-1.5 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
          >
            <Plus size={14} aria-hidden />
            Add plug-in
          </Link>
        </div>
      </div>

      <PluginAddBox onAdded={() => void load()} />

      {notices.length > 0 && (
        <div className="space-y-2" data-testid="plugins-notices">
          {notices.map((n, idx) => (
            <div
              key={`${n.kind}:${n.id}:${idx}`}
              className="flex items-center justify-between gap-3 rounded-xl border border-amber-400/20 bg-amber-400/10 px-3.5 py-2.5 text-xs text-amber-200"
            >
              <span className="flex items-center gap-2">
                <AlertTriangle size={14} className="shrink-0" aria-hidden />
                <span>{n.message}</span>
              </span>
              <button
                type="button"
                onClick={() => void dismissNotice(n)}
                className="shrink-0 text-amber-300/80 hover:text-amber-100 hover:underline"
              >
                Dismiss
              </button>
            </div>
          ))}
        </div>
      )}

      {suggestions.length > 0 && (
        <div className="space-y-2" data-testid="plugins-suggestions">
          {suggestions.map((s) => (
            <div
              key={s.id}
              className="flex items-center justify-between gap-3 rounded-xl border border-white/[0.1] bg-white/[0.03] px-3.5 py-2.5 text-xs text-zinc-300"
            >
              <span className="min-w-0 truncate">
                <span className="font-medium text-zinc-100">{s.name}</span>
                {s.blurb ? ` — ${s.blurb}` : ""}
              </span>
              <button
                type="button"
                onClick={() => void dismissSuggestion(s)}
                data-testid={`plugin-suggestion-dismiss-${s.id}`}
                className="shrink-0 text-zinc-400 hover:text-zinc-100 hover:underline"
              >
                Dismiss
              </button>
            </div>
          ))}
        </div>
      )}

      {undoBanner && (
        <div
          role="status"
          data-testid="plugins-undo-banner"
          className="flex items-center justify-between gap-3 rounded-xl border border-white/[0.12] bg-white/[0.04] px-3.5 py-2.5 text-xs text-zinc-200"
        >
          <span>Removed &ldquo;{undoBanner.name}&rdquo;.</span>
          <button
            type="button"
            onClick={() => void undoRemovedKit()}
            data-testid="plugins-undo-btn"
            className="inline-flex items-center gap-1 font-medium text-accent-soft hover:underline"
          >
            <Undo2 size={13} aria-hidden />
            {UNDO_REMOVE_BUTTON}
          </button>
        </div>
      )}
      {unreadable.map((u) => (
        <p key={u.kind} className="text-sm text-amber-300/90" data-testid={`plugins-unreadable-${u.kind}`}>
          {unreadableWords(u.kind)}
        </p>
      ))}
      {nothing && data.skills_elsewhere === 0 ? (
        <Empty icon={<Plug size={22} />} title={EMPTY_TITLE}>
          {EMPTY_BODY}
        </Empty>
      ) : null}
      {nothing && data.skills_elsewhere > 0 ? (
        <p className="text-sm text-zinc-400" data-testid="plugins-empty-line">
          {EMPTY_TITLE}. {EMPTY_BODY}
        </p>
      ) : null}
      {rows.length > 0 && (
        <ul className="divide-y divide-white/5 rounded-lg border border-white/10" data-testid="plugins-list">
          {rows.map((r) => (
            <li
              key={rowKey(r)}
              className="flex items-center justify-between gap-4 px-4 py-3"
              data-testid={`plugin-row-${r.kind}`}
              data-plugin={r.kind === "program" ? r.name : r.id}
            >
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <span className="truncate text-sm font-medium text-zinc-100">{r.name}</span>
                  {project && r.scoped && (
                    <span
                      data-testid={`plugin-scoped-badge-${r.id}`}
                      className="inline-flex items-center gap-1 rounded-md border border-white/[0.1] bg-white/[0.04] px-1.5 py-0.5 text-[10px] text-zinc-300"
                    >
                      Overridden
                      <button
                        type="button"
                        onClick={() => void resetRowScope(r)}
                        disabled={busy.has(rowKey(r))}
                        data-testid={`plugin-scope-reset-${r.id}`}
                        className="ml-1 text-accent-soft hover:underline"
                      >
                        Reset
                      </button>
                    </span>
                  )}
                </div>
                <div className="text-xs text-zinc-500">
                  {KIND_WORDS[r.kind]} · {originWords(r.origin)}
                </div>
              </div>
              <div className="flex shrink-0 items-center gap-3">
                {r.switch ? (
                  <PackSwitch
                    on={r.on}
                    label={packSwitchLabel(r.name)}
                    title={r.kind === "extension" ? packSwitchTitle(r.on) : webServiceSwitchTitle(r.on)}
                    busy={busy.has(rowKey(r))}
                    onChange={(next) => void flip(r, next)}
                    testId={`plugin-switch-${r.kind}`}
                  />
                ) : (
                  <span className="text-xs text-zinc-400" data-testid={`plugin-state-${r.kind}`}>
                    {r.kind === "program" ? accessWords(r.access ?? "off") : MEMORY_BASE_STATE}
                  </span>
                )}
                <Link
                  href={r.place}
                  aria-label={placeLinkName(r.kind, r.name)}
                  className="text-xs text-accent-soft hover:underline"
                  data-testid="plugin-place"
                >
                  {PLACE_WORDS[r.kind]}
                </Link>
              </div>
            </li>
          ))}
        </ul>
      )}
      {PLUGIN_KINDS.filter((k) => cut.has(k)).length > 0 && (
        <p className="text-xs text-zinc-500" data-testid="plugins-more">
          {MORE_WORDS}
        </p>
      )}
      {(error || note) && (
        <div ref={saidRef} className="space-y-2" data-testid="plugins-said">
          {error && (
            <LoadFailedLine
              thing={REFRESH_THING}
              error={error}
              onRetry={() => void load()}
              testId="plugins-refresh-failed"
            />
          )}
          {note && (
            <p
              role="status"
              className={note.warn ? "text-sm text-amber-300/90" : "text-sm text-zinc-400"}
              data-testid="plugins-note"
            >
              {note.text}
            </p>
          )}
        </div>
      )}
      {data.skills_elsewhere > 0 && (
        <p className="text-sm text-zinc-400" data-testid="plugins-skills-line">
          {skillsLine(data.skills_elsewhere)}{" "}
          <Link href={data.skills_place} className="text-accent-soft hover:underline">
            {SKILLS_LINK}
          </Link>
        </p>
      )}
      {kits.length > 0 && (
        <section className="space-y-2.5 pt-2" data-testid="plugins-kits-section">
          <h2 className="text-sm font-semibold text-zinc-200">Installed bundles &amp; screens</h2>
          <ul className="divide-y divide-white/5 rounded-xl border border-white/10">
            {kits.map((kit) => {
              const kitScreen = screens.find((s) => s.kit_id === kit.id);
              return (
                <li
                  key={kit.id}
                  data-testid={`plugin-kit-${kit.id}`}
                  className="flex flex-wrap items-center justify-between gap-3 px-4 py-3"
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="truncate text-sm font-medium text-zinc-100">{kit.name}</span>
                      <span className="text-[11px] text-zinc-500">v{kit.version}</span>
                      <label className="inline-flex items-center gap-1 rounded-md border border-white/[0.08] bg-white/[0.03] px-1.5 py-0.5 text-[10px] text-zinc-400">
                        {kit.reach === "sealed" ? <Lock size={10} aria-hidden /> : <Shield size={10} aria-hidden />}
                        <select
                          value={kit.reach}
                          aria-label={`Reach for ${kit.name}`}
                          data-testid={`plugin-reach-select-${kit.id}`}
                          onChange={(e) => void changeKitReach(kit, e.target.value)}
                          className="bg-transparent text-zinc-300 focus:outline-none"
                        >
                          <option value="sealed" className="bg-zinc-900 text-zinc-100">
                            {REACH_LABELS.sealed}
                          </option>
                          <option value="folder" className="bg-zinc-900 text-zinc-100">
                            {REACH_LABELS.folder}
                          </option>
                          <option value="may_reach" className="bg-zinc-900 text-zinc-100">
                            {REACH_LABELS.may_reach}
                          </option>
                        </select>
                      </label>
                    </div>
                    <p className="mt-0.5 truncate text-xs text-zinc-400">{kit.description}</p>
                  </div>
                  <div className="flex shrink-0 items-center gap-2">
                    {kitScreen && (
                      <button
                        type="button"
                        onClick={() => setOpenScreen(kitScreen)}
                        data-testid={`plugin-open-screen-${kit.id}`}
                        className="btn-ghost btn-sm inline-flex items-center gap-1 text-xs"
                      >
                        <Monitor size={13} aria-hidden />
                        {OPEN_SCREEN_BUTTON}
                      </button>
                    )}
                    {kit.has_previous_version && (
                      <button
                        type="button"
                        onClick={() => void rollbackInstalledKit(kit)}
                        className="btn-ghost btn-sm inline-flex items-center gap-1 text-xs"
                      >
                        <RotateCcw size={12} aria-hidden />
                        {ROLLBACK_BUTTON}
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => void removeInstalledKit(kit)}
                      data-testid={`plugin-remove-${kit.id}`}
                      className="btn-ghost btn-sm inline-flex items-center gap-1 text-xs text-zinc-400 hover:text-rose-400"
                    >
                      <Trash2 size={12} aria-hidden />
                      {REMOVE_BUTTON}
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>
        </section>
      )}
      {data.popular && data.popular.length > 0 && (
        <PopularPlugins items={data.popular} onConnected={() => void load()} />
      )}
      {openScreen && (
        <PluginScreenFrame screen={openScreen} onClose={() => setOpenScreen(null)} />
      )}
    </div>
  );
}
