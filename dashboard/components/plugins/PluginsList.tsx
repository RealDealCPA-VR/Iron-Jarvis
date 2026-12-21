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

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Plug, Plus } from "lucide-react";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { Empty, SkeletonRows } from "@/components/ui";
import { PackSwitch } from "@/components/tools/PackSwitch";
import { ApiError, get, patch, post } from "@/lib/api";
import { failureOf, type FailureLike } from "@/lib/loadFailed";
import { packSwitchLabel, packSwitchTitle, switchedNote, type SwitchAnswer } from "@/lib/extensionWords";
import { accessWords } from "@/components/settings/DesktopPrograms";
import {
  EMPTY_BODY,
  EMPTY_TITLE,
  EXTENSION_PAGE,
  KIND_WORDS,
  LOAD_THING,
  MEMORY_BASE_STATE,
  MORE_WORDS,
  PLACE_WORDS,
  PLUGIN_KINDS,
  PLUGINS_PATH,
  REFRESH_THING,
  SKILLS_LINK,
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
  /** A program's answer ("off" | "read" | "act"); null for every other kind. */
  access?: string | null;
  /** True only where the kind already has an on/off door. */
  switch: boolean;
  /** The page where it is managed. */
  place: string;
}

/** `GET /plugins`. */
export interface PluginsRead {
  plugins: PluginRow[];
  kinds: { kind: string; more: boolean }[];
  skills_elsewhere: number;
  skills_place: string;
  unreadable: { kind: string; reason: string }[];
}

const rowKey = (r: PluginRow) => `${r.kind}:${r.id}`;

export function PluginsList() {
  const [data, setData] = useState<PluginsRead | null>(null);
  const [error, setError] = useState<FailureLike | null>(null);
  /** The rows whose press is still on its way: a press on another row never
   *  frees one of these. */
  const [busy, setBusy] = useState<ReadonlySet<string>>(() => new Set());
  const [note, setNote] = useState<{ text: string; warn: boolean } | null>(null);
  /** The lines a press adds, under the list. */
  const saidRef = useRef<HTMLDivElement | null>(null);

  // A press's line out of the window comes into view as far as needed; one
  // already visible moves nothing (and a row never moves: it is under them).
  useEffect(() => {
    const el = saidRef.current;
    if (el && typeof el.scrollIntoView === "function") el.scrollIntoView({ block: "nearest" });
  }, [note, error]);

  /** True when the list was read. */
  const load = useCallback(async (): Promise<boolean> => {
    try {
      const got = await get<PluginsRead>(PLUGINS_PATH);
      setData(got);
      setError(null);
      return true;
    } catch (err) {
      setError(failureOf(err));
      return false;
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  /** The kind's OWN door, nothing else. */
  async function flip(row: PluginRow, next: boolean) {
    const key = rowKey(row);
    setBusy((prev) => new Set(prev).add(key));
    setNote(null);
    let said: { text: string; warn: boolean } | null = null;
    try {
      if (row.kind === "extension") {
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

  return (
    <div className="space-y-4" data-testid="plugins-page">
      <div className="flex flex-wrap items-center justify-end gap-2" data-testid="plugins-actions">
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
                <div className="truncate text-sm font-medium text-zinc-100">{r.name}</div>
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
    </div>
  );
}
