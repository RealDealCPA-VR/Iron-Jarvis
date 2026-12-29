"use client";

/**
 * Memory › "Not brought up again" (next leaps 15-b, R3.20).
 *
 * What the owner said not to bring up again from a reply's "From memory" box
 * (That's wrong › Don't bring this up again): an earlier chat, a note, an
 * agent run, a file, earlier work, project knowledge. Iron Jarvis stopped
 * USING each one; none was changed where it is kept (a note is never edited
 * for the owner: D-15.2). The list says how many there are and lists every
 * one, so it never grows silently; Use again brings one back, with Undo.
 *
 * Hidden when the list is empty, and on an older Iron Jarvis (no list).
 */

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { EyeOff, Loader2 } from "lucide-react";
import { get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { Card } from "@/components/ui";
import { KIND_WORDS, NO_UNDO, whenWords, type MemoryKind } from "@/lib/memoryUsed";
import { safeExternalUrl } from "@/lib/safeExternalUrl";

const EXCLUDED_CTRL_RE = /[\u0000-\u001f\u007f]/;

function safeExcludedHref(raw: unknown): string {
  if (typeof raw !== "string" || EXCLUDED_CTRL_RE.test(raw)) return "";
  if (raw.startsWith("/")) {
    return !raw.startsWith("//") && !raw.includes("\\") ? raw : "";
  }
  const safe = safeExternalUrl(raw);
  return safe && safe.startsWith("https://") ? safe : "";
}

export const TITLE = "Not brought up again";
export const NOTE =
  "You said these were wrong. Iron Jarvis no longer uses them; none was changed where it is kept.";
export const USE_AGAIN = "Use again";
export const BACK = "It will be used again.";
export const UNDO = "Undo";
export const OPEN = "Open";

export interface ExcludedRow {
  id: string;
  kind: MemoryKind;
  label: string;
  href: string;
  created_at: string;
}

const KINDS = new Set<string>(Object.keys(KIND_WORDS));

/** The list as the daemon answers it, whitelisted. Never throws. */
export function decodeExcluded(raw: unknown): { count: number; items: ExcludedRow[] } | null {
  if (!raw || typeof raw !== "object") return null;
  const o = raw as { count?: unknown; items?: unknown };
  if (!Array.isArray(o.items)) return null;
  const items: ExcludedRow[] = [];
  for (const r of o.items) {
    if (!r || typeof r !== "object") continue;
    const x = r as Record<string, unknown>;
    const id = typeof x.id === "string" ? x.id : "";
    const kind = typeof x.kind === "string" && KINDS.has(x.kind) ? (x.kind as MemoryKind) : null;
    const label = typeof x.label === "string" ? x.label.slice(0, 80) : "";
    if (!id || !kind || !label) continue;
    items.push({
      id,
      kind,
      label,
      href: safeExcludedHref(x.href),
      created_at: typeof x.created_at === "string" ? x.created_at : "",
    });
  }
  const count = typeof o.count === "number" && Number.isInteger(o.count) && o.count >= items.length ? o.count : items.length;
  return { count, items };
}

export function NotBroughtUp() {
  const daemonEpoch = useDaemonEpoch();
  const [list, setList] = useState<{ count: number; items: ExcludedRow[] } | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const loadSeqRef = useRef(0);
  const [busy, setBusy] = useState<string | null>(null);
  const [back, setBack] = useState<Record<string, string>>({});
  const [error, setError] = useState<Record<string, string>>({});

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      loadSeqRef.current += 1;
    };
  }, []);

  const load = useCallback(async () => {
    const seq = ++loadSeqRef.current;
    try {
      const next = decodeExcluded(await get<unknown>("/memory/excluded"));
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      setList(next);
    } catch {
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      setList(null); // no answer is not a list
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load, daemonEpoch]);

  async function useAgain(row: ExcludedRow) {
    if (busy || busyRef.current) return;
    busyRef.current = true;
    setBusy(row.id);
    setError((m) => ({ ...m, [row.id]: "" }));
    try {
      const res = await post<{ action_id?: unknown }>(`/memory/excluded/${encodeURIComponent(row.id)}/use-again`, {});
      if (!mountedRef.current) return;
      setBack((m) => ({ ...m, [row.id]: typeof res?.action_id === "string" ? res.action_id : "" }));
    } catch (e) {
      if (!mountedRef.current) return;
      setError((m) => ({ ...m, [row.id]: (e as { message?: string })?.message || "That did not go through." }));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(null);
    }
  }

  async function undo(row: ExcludedRow) {
    const actionId = back[row.id];
    if (!actionId || busy || busyRef.current) return;
    busyRef.current = true;
    setBusy(row.id);
    try {
      await post<unknown>(`/undo/${encodeURIComponent(actionId)}`, {});
      if (!mountedRef.current) return;
      setBack((m) => {
        const next = { ...m };
        delete next[row.id];
        return next;
      });
      await load();
    } catch (e) {
      if (!mountedRef.current) return;
      setError((m) => ({ ...m, [row.id]: (e as { message?: string })?.message || "That did not go through." }));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(null);
    }
  }

  if (!list || list.items.length === 0) return null;
  const left = list.count - Object.keys(back).length;

  return (
    <Card
      title={TITLE}
      icon={<EyeOff size={14} />}
      right={
        <span data-testid="not-brought-up-count" className="text-[11px] text-zinc-500">
          {left}
        </span>
      }
    >
      <p className="mb-2 text-[12px] text-zinc-500">{NOTE}</p>
      <ul className="space-y-1.5" data-testid="not-brought-up-list">
        {list.items.map((row) => {
          const when = whenWords(row.created_at);
          const isBack = row.id in back;
          return (
            <li key={row.id} data-testid="not-brought-up-item" className="min-w-0 text-[12px] leading-5 text-zinc-300">
              <div className="flex min-w-0 flex-wrap items-baseline gap-x-1.5">
                <span className={`min-w-0 break-words ${isBack ? "text-zinc-500" : ""}`}>
                  {KIND_WORDS[row.kind]}: {row.label}
                  {when ? <span className="text-zinc-500"> · {when}</span> : null}
                </span>
                {row.href &&
                  (row.href.startsWith("https://") ? (
                    <a href={row.href} target="_blank" rel="noreferrer noopener" className="text-zinc-400 underline">
                      {OPEN}
                    </a>
                  ) : (
                    <Link href={row.href} className="text-zinc-400 underline">
                      {OPEN}
                    </Link>
                  ))}
                {isBack ? (
                  <>
                    <span className="text-accent-soft">{BACK}</span>
                    {back[row.id] ? (
                      <button
                        type="button"
                        data-testid="not-brought-up-undo"
                        disabled={busy !== null}
                        onClick={() => void undo(row)}
                        className="text-zinc-400 underline disabled:opacity-50"
                      >
                        {UNDO}
                      </button>
                    ) : (
                      // Nothing could be recorded: said plainly (as the From memory box does).
                      <span data-testid="not-brought-up-no-undo" className="text-zinc-500">
                        {NO_UNDO}
                      </span>
                    )}
                  </>
                ) : (
                  <button
                    type="button"
                    data-testid="not-brought-up-use-again"
                    disabled={busy !== null}
                    onClick={() => void useAgain(row)}
                    className="text-zinc-400 underline disabled:opacity-50"
                  >
                    {USE_AGAIN}
                  </button>
                )}
                {busy === row.id && <Loader2 size={11} aria-hidden="true" className="animate-spin text-zinc-500" />}
              </div>
              {error[row.id] && <p role="alert" className="text-[12px] text-tone-warn">{error[row.id]}</p>}
            </li>
          );
        })}
      </ul>
    </Card>
  );
}
