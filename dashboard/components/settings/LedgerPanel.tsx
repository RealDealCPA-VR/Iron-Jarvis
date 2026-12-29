"use client";

/**
 * "CHANGED HERE OR IN CHAT" (calm UI redesign S10, AUDIT §4.4 Permissions &
 * ledger). Every configuration change — a setting, a schedule or workflow
 * changed from chat, a credential saved on a card — newest first, with where it
 * was made and its Undo while one is still possible. Names and summaries only;
 * a credential's row never carries a value (the daemon never sends one).
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { History, RotateCcw } from "lucide-react";
import { get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { failureOf, type FailureLike } from "@/lib/loadFailed";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { Card } from "@/components/ui";
import { timeAgo } from "@/lib/format";

export interface LedgerRow {
  action_id: string;
  tool: string;
  summary: string;
  where: "here" | "chat";
  at: string | null;
  undoable: boolean;
  undone: boolean;
}

export function LedgerPanel({
  refreshKey = 0,
  onUndone,
}: {
  refreshKey?: number;
  onUndone?: () => void;
}) {
  const epoch = useDaemonEpoch();
  const [rows, setRows] = useState<LedgerRow[] | null>(null);
  const [loadErr, setLoadErr] = useState<FailureLike | null>(null);
  const [busy, setBusy] = useState<ReadonlySet<string>>(() => new Set());
  const busyRef = useRef<Set<string>>(new Set());
  const [error, setError] = useState("");
  const seqRef = useRef(0);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const load = useCallback(() => {
    const seq = ++seqRef.current;
    Promise.resolve(get<{ changes?: LedgerRow[] }>("/config/ledger?limit=30"))
      .then((d) => {
        if (!mountedRef.current || seq !== seqRef.current) return;
        setLoadErr(null);
        setRows(Array.isArray(d?.changes) ? d!.changes! : []);
      })
      .catch((e) => {
        if (!mountedRef.current || seq !== seqRef.current) return;
        setLoadErr(failureOf(e));
      });
  }, []);
  useEffect(() => {
    load();
  }, [load, refreshKey, epoch]);

  async function undo(id: string) {
    if (busyRef.current.has(id)) return;
    busyRef.current.add(id);
    setBusy(new Set(busyRef.current));
    setError("");
    try {
      await post(`/undo/${encodeURIComponent(id)}`, {});
      if (!mountedRef.current) return;
      load();
      onUndone?.();
    } catch (e) {
      if (mountedRef.current) {
        setError((e as { message?: string })?.message || "Couldn't undo that.");
      }
    } finally {
      busyRef.current.delete(id);
      if (mountedRef.current) setBusy(new Set(busyRef.current));
    }
  }

  return (
    <Card title="Changed here or in chat" icon={<History size={15} />}>
      {rows === null ? (
        loadErr ? (
          <LoadFailedLine
            thing="Changes"
            error={loadErr}
            onRetry={load}
            testId="settings-ledger-failed"
          />
        ) : null
      ) : rows.length === 0 ? (
        <p className="text-[12px] text-zinc-500">No changes yet. Settings you change here or in chat are listed with an Undo.</p>
      ) : (
        <ul className="divide-y divide-white/[0.05]" data-testid="settings-ledger">
          {rows.map((r) => (
            <li key={r.action_id} className="flex items-center gap-3 py-2 text-[13px]" data-testid="settings-ledger-row">
              <span className="min-w-0 flex-1">
                <span className={`block truncate ${r.undone ? "text-zinc-500 line-through" : "text-zinc-200"}`}>
                  {r.summary || r.tool}
                </span>
                <span className="text-[11px] text-zinc-500">
                  {r.where === "chat" ? "In chat" : "Here"}
                  {r.at ? ` · ${timeAgo(r.at)}` : ""}
                  {r.undone ? " · undone" : ""}
                </span>
              </span>
              {r.undoable && (
                <button
                  type="button"
                  onClick={() => void undo(r.action_id)}
                  disabled={busy.has(r.action_id)}
                  className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-white/10 px-2 py-1 text-[12px] text-zinc-300 hover:border-white/20 disabled:opacity-50"
                >
                  <RotateCcw size={11} aria-hidden /> Undo
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {error && (
        <p role="alert" className="mt-2 text-[12px] text-tone-danger">
          {error}
        </p>
      )}
    </Card>
  );
}
