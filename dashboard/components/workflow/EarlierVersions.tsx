"use client";

// The intelligence plan, release 11: a saved workflow's EARLIER VERSIONS,
// under its row on the Workflows page. A quiet "Earlier versions" press,
// shown only when there are some, opens the list: each version by its date
// and what it held in plain words, with Put back. Putting one back keeps
// what it replaced as an earlier version, so it can be put back the same way.
// The daemon checks the steps first (the one save check) and its refusal is
// shown in its own words.

import { useCallback, useEffect, useRef, useState } from "react";
import { History } from "lucide-react";
import { get, post, ApiError } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { LoaderInline } from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { WF_GHOST_SM } from "./calm";

export interface WorkflowVersion {
  id: string;
  replaced_at?: string;
  words?: string;
  steps?: number;
}

export const EARLIER_VERSIONS = "Earlier versions";
export const PUT_BACK = "Put back";

/** "27 November 2026, 14:05" for a stored time (naive = UTC); "" when unreadable. */
export function versionWhen(iso: string | undefined): string {
  if (typeof iso !== "string" || !iso) return "";
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return "";
  const day = d.toLocaleDateString(undefined, { day: "numeric", month: "long", year: "numeric" });
  const time = d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  return `${day}, ${time}`;
}

/** What the page says after a version was put back. */
export function putBackWords(when: string): string {
  const from = when ? ` from ${when}` : "";
  return `Put back the version${from}. What it replaced is kept as an earlier version, so you can put that back too.`;
}

export function EarlierVersions({
  name,
  count,
  onPutBack,
}: {
  name: string;
  count: number;
  /** After a version was put back: the page reads its list again. */
  onPutBack: () => void;
}) {
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  const [forName, setForName] = useState(name);
  const [open, setOpen] = useState(false);
  const [list, setList] = useState<WorkflowVersion[] | null>(null);
  const [loadError, setLoadError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState<string>("");
  const [said, setSaid] = useState<string>("");
  const [refused, setRefused] = useState<string>("");
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const loadSeqRef = useRef(0);
  const busyRef = useRef(false);

  const sameWorkflow = forName === name;
  const activeOpen = sameWorkflow ? open : false;
  const activeList = sameWorkflow ? list : null;
  const activeLoadError = sameWorkflow ? loadError : null;
  const activeBusy = sameWorkflow ? busy : "";
  const activeSaid = sameWorkflow ? said : "";
  const activeRefused = sameWorkflow ? refused : "";
  const listRef = useRef<WorkflowVersion[] | null>(null);
  listRef.current = activeList;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      loadSeqRef.current += 1;
    };
  }, []);

  const prevNameRef = useRef(name);
  useEffect(() => {
    if (prevNameRef.current === name) return;
    prevNameRef.current = name;
    genRef.current += 1;
    loadSeqRef.current += 1;
    busyRef.current = false;
    setForName(name);
    setOpen(false);
    setList(null);
    setLoadError(null);
    setBusy("");
    setSaid("");
    setRefused("");
  }, [name]);

  const load = useCallback(async () => {
    const mine = genRef.current;
    const seq = ++loadSeqRef.current;
    setForName(name);
    setLoadError(null);
    setRefused("");
    try {
      const r = await get<{ versions?: WorkflowVersion[] }>(`/workflows/${encodeURIComponent(name)}/versions`);
      if (!mountedRef.current || genRef.current !== mine || seq !== loadSeqRef.current) return;
      setList(Array.isArray(r.versions) ? r.versions : []);
    } catch (e) {
      if (!mountedRef.current || genRef.current !== mine || seq !== loadSeqRef.current) return;
      const err = e instanceof ApiError ? e : new ApiError(e instanceof Error ? e.message : String(e), 0);
      setLoadError(err);
      if (listRef.current !== null) setRefused(err.message);
    }
  }, [name]);

  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (activeOpen && activeLoadError && activeList === null) {
      void load();
    }
  }, [epoch, activeOpen, activeLoadError, activeList, load]);

  const toggle = useCallback(() => {
    const next = !activeOpen;
    setForName(name);
    setOpen(next);
    setSaid("");
    setRefused("");
    setLoadError(null);
    if (next) void load();
  }, [activeOpen, name, load]);

  const putBack = useCallback(
    async (v: WorkflowVersion) => {
      if (busyRef.current) return;
      const mine = genRef.current;
      busyRef.current = true;
      setForName(name);
      setBusy(v.id);
      setSaid("");
      setRefused("");
      try {
        const r = await post<{ unchanged?: boolean; note?: string }>(
          `/workflows/${encodeURIComponent(name)}/versions/${encodeURIComponent(v.id)}/restore`,
          {},
        );
        if (!mountedRef.current || genRef.current !== mine) return;
        // Final check: a version the same as the workflow now changes nothing
        // and keeps no version, so the daemon's own sentence says so.
        setSaid(
          r && r.unchanged === true && typeof r.note === "string" && r.note
            ? r.note
            : putBackWords(versionWhen(v.replaced_at)),
        );
        await load();
        if (mountedRef.current && genRef.current === mine) onPutBack();
      } catch (e) {
        // The daemon's own sentence (the save check's words, or "no such version").
        if (mountedRef.current && genRef.current === mine) {
          setRefused(e instanceof ApiError ? e.message : String(e));
        }
      } finally {
        if (genRef.current === mine) {
          busyRef.current = false;
          if (mountedRef.current) setBusy("");
        }
      }
    },
    [name, load, onPutBack],
  );

  if (count <= 0 && !activeOpen) return null;
  return (
    <div className="mt-1" data-testid={`workflow-versions-${name}`}>
      <button
        type="button"
        onClick={toggle}
        aria-expanded={activeOpen}
        data-testid={`workflow-versions-toggle-${name}`}
        className={WF_GHOST_SM}
      >
        <History size={13} aria-hidden /> {EARLIER_VERSIONS}
        {count > 0 ? ` · ${count}` : ""}
      </button>
      {activeOpen ? (
        <div className="mt-1 space-y-1 pl-1">
          {activeLoadError && activeList === null ? (
            <LoadFailedLine
              thing="Earlier versions"
              error={activeLoadError}
              onRetry={() => void load()}
              className="text-[12px] text-zinc-500"
            />
          ) : activeList === null ? (
            <LoaderInline label="Reading…" />
          ) : activeList.length === 0 ? (
            <p className="text-[12px] text-zinc-500">It has no earlier version.</p>
          ) : (
            <ul className="space-y-1">
              {activeList.map((v) => (
                <li
                  key={v.id}
                  data-testid={`workflow-version-${v.id}`}
                  className="flex items-center gap-2 text-[12px] text-zinc-400 [overflow-wrap:anywhere]"
                >
                  <span className="min-w-0 flex-1">
                    {versionWhen(v.replaced_at) || "Earlier"}
                    {v.words ? ` · ${v.words}` : ""}
                  </span>
                  <button
                    type="button"
                    onClick={() => void putBack(v)}
                    disabled={activeBusy !== ""}
                    data-testid={`workflow-version-put-back-${v.id}`}
                    className={WF_GHOST_SM}
                  >
                    {activeBusy === v.id ? <LoaderInline label="Putting back…" /> : PUT_BACK}
                  </button>
                </li>
              ))}
            </ul>
          )}
          {activeSaid ? (
            <p role="status" data-testid={`workflow-version-said-${name}`} className="text-[12px] text-zinc-300">
              {activeSaid}
            </p>
          ) : null}
          {activeRefused && !(activeLoadError && activeList === null) ? (
            <p role="alert" data-testid={`workflow-version-refused-${name}`} className="text-[12px] text-tone-danger">
              {activeRefused}
            </p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
