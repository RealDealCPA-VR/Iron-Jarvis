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
 * was added. Reads once when shown and after each press. Never on a clock.
 */

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Plug } from "lucide-react";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { Empty } from "@/components/ui";
import { PackSwitch } from "@/components/tools/PackSwitch";
import { ApiError, get, patch, post } from "@/lib/api";
import { failureOf, type FailureLike } from "@/lib/loadFailed";
import { packSwitchLabel, packSwitchTitle, switchedNote, type SwitchAnswer } from "@/lib/extensionWords";
import {
  EMPTY_BODY,
  EMPTY_TITLE,
  KIND_WORDS,
  LOAD_THING,
  MORE_WORDS,
  PLACE_WORDS,
  PLUGIN_KINDS,
  PLUGINS_PATH,
  SKILLS_LINK,
  originWords,
  skillsLine,
  stateWords,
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
  const [busy, setBusy] = useState<string | null>(null);
  const [note, setNote] = useState<{ text: string; warn: boolean } | null>(null);

  const load = useCallback(async () => {
    try {
      const got = await get<PluginsRead>(PLUGINS_PATH);
      setData(got);
      setError(null);
    } catch (err) {
      setError(failureOf(err));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  /** The kind's OWN door, nothing else. */
  async function flip(row: PluginRow, next: boolean) {
    setBusy(rowKey(row));
    setNote(null);
    try {
      if (row.kind === "extension") {
        const res = await patch<SwitchAnswer>(`/mcp/servers/${encodeURIComponent(row.id)}`, { enabled: next });
        setNote(switchedNote(row.name, next, res));
      } else if (row.kind === "web_service") {
        await post(`/integrations/${encodeURIComponent(row.id)}/enable`, { enabled: next });
        setNote({ text: webServiceSwitchedWords(row.name, next), warn: false });
      }
      await load();
    } catch (err) {
      setNote({ text: err instanceof ApiError ? err.message : String(err), warn: true });
    } finally {
      setBusy(null);
    }
  }

  if (!data) {
    return error ? (
      <LoadFailedLine thing={LOAD_THING} error={error} onRetry={() => void load()} testId="plugins-load-failed" />
    ) : null;
  }

  const unreadable = data.unreadable;
  const cut = new Set(data.kinds.filter((k) => k.more).map((k) => k.kind));
  const rows = [...data.plugins].sort((a, b) => PLUGIN_KINDS.indexOf(a.kind) - PLUGIN_KINDS.indexOf(b.kind));
  const nothing = rows.length === 0 && unreadable.length === 0;

  return (
    <div className="space-y-4" data-testid="plugins-page">
      {unreadable.map((u) => (
        <p key={u.kind} className="text-sm text-amber-300/90" data-testid={`plugins-unreadable-${u.kind}`} title={u.reason}>
          {unreadableWords(u.kind)}
        </p>
      ))}
      {note && (
        <p
          role="status"
          className={note.warn ? "text-sm text-amber-300/90" : "text-sm text-zinc-400"}
          data-testid="plugins-note"
        >
          {note.text}
        </p>
      )}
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
              data-plugin={r.id}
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
                    busy={busy === rowKey(r)}
                    onChange={(next) => void flip(r, next)}
                    testId={`plugin-switch-${r.kind}`}
                  />
                ) : (
                  <span className="text-xs text-zinc-400" data-testid={`plugin-state-${r.kind}`}>
                    {stateWords(r.kind, r.on)}
                  </span>
                )}
                <Link href={r.place} className="text-xs text-accent-soft hover:underline" data-testid="plugin-place">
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
