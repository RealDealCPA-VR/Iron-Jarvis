"use client";

/**
 * THE CHART CANVAS (next leaps 34-c): a chart saved as a `.chart.json` file,
 * beside the chat.
 *
 * - Drawn from GET /documents/chart with the chat's own ChartCard (JSON in,
 *   checked by lib/chartSpec's strict reader; nothing in the file runs).
 * - Select the chart (press it, or "Select this chart"): the selection goes to
 *   lib/canvasSelection as `{path, chart: true}` and Jarvis changes that
 *   chart's file (write_document with base_sha256), keeping a version first.
 * - Put it into a document: the line under the chart says how (ask in the
 *   chat; a document holds it as a picture or its numbers).
 * - Versions: the same line, list, Compare and "Restore this version" as the
 *   other canvases (CanvasVersionBar).
 * - Light on the PC: no timer; it reads when it opens, on a new version of
 *   this file, and after an Undo.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { BarChart3, X } from "lucide-react";
import { get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useEvents } from "@/lib/useEvents";
import { parseChartSpec, type ChartSpec } from "@/lib/chartSpec";
import { clearCanvasSelection, samePath, setCanvasSelection } from "@/lib/canvasSelection";
import { ChartCard } from "@/components/chat/ChartCard";
import { ErrorNote, LoaderInline } from "@/components/ui";
import { VersionCompare } from "./CanvasVersions";
import { VersionBar, useVersionCompare } from "./CanvasVersionBar";
import { errorWords, type CanvasListing, type CanvasVersion } from "./DocCanvas";

export type ChartFile = { path: string; name: string; sha256: string; chart: unknown; version?: number };

export const SELECT_CHART = "Select this chart";
export const CHART_SELECTED = "Chart selected. Ask in the chat to change it, or to put it into a document.";
export const NOT_A_CHART = "This file is not a chart the canvas can draw.";

export function ChartCanvas({ path, onClose }: { path: string; onClose: () => void }) {
  const [file, setFile] = useState<ChartFile | null>(null);
  const [listing, setListing] = useState<CanvasListing | null>(null);
  const [viewing, setViewing] = useState<CanvasVersion | null>(null);
  const [viewFile, setViewFile] = useState<ChartFile | null>(null);
  const [error, setError] = useState("");
  const [picked, setPicked] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const mountedRef = useRef(true);
  const pathGenRef = useRef(0);
  const prevPathRef = useRef(path);
  const loadSeqRef = useRef(0);
  const versionSeqRef = useRef(0);
  const restoringRef = useRef(false);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      pathGenRef.current += 1;
      loadSeqRef.current += 1;
      versionSeqRef.current += 1;
    };
  }, []);
  useEffect(() => {
    if (prevPathRef.current === path) return;
    prevPathRef.current = path;
    pathGenRef.current += 1;
    loadSeqRef.current += 1;
    versionSeqRef.current += 1;
    restoringRef.current = false;
    setFile(null);
    setListing(null);
    setViewing(null);
    setViewFile(null);
    setError("");
    setPicked(false);
    setRestoring(false);
  }, [path]);
  const name = path.split(/[\\/]/).filter(Boolean).pop() ?? path;
  const { compare, setCompare, comparing, compareAt } = useVersionCompare(path, listing, setError);

  const load = useCallback(async () => {
    const seq = ++loadSeqRef.current;
    versionSeqRef.current += 1;
    setError("");
    try {
      const q = encodeURIComponent(path);
      const [f, l] = await Promise.all([
        get<ChartFile>(`/documents/chart?path=${q}`),
        get<CanvasListing>(`/documents/versions?path=${q}`).catch(() => null),
      ]);
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      setFile(f);
      setListing(l);
      setViewing(null);
      setViewFile(null);
    } catch (e) {
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      setError(errorWords(e));
    }
  }, [path]);

  useEffect(() => {
    void load();
  }, [load]);

  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  const hasFileRef = useRef(false);
  hasFileRef.current = file !== null;
  const errorRef = useRef("");
  errorRef.current = error;
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (!hasFileRef.current && errorRef.current) void load();
  }, [epoch, load]);

  const shaRef = useRef("");
  shaRef.current = file?.sha256 ?? "";
  const { events } = useEvents(5, { types: ["document.version", "action.reverted"] });
  const newest = events[0];
  const seenRef = useRef<string | null>(null);
  useEffect(() => {
    if (!newest || newest.id === seenRef.current) return;
    seenRef.current = newest.id;
    let cancelled = false;
    const mine = pathGenRef.current;
    if (newest.type === "document.version" && samePath(String(newest.payload?.path ?? ""), path)) {
      void load();
    } else if (newest.type === "action.reverted") {
      void get<ChartFile>(`/documents/chart?path=${encodeURIComponent(path)}`)
        .then((f) => {
          if (cancelled || !mountedRef.current || pathGenRef.current !== mine) return;
          if (f.sha256 !== shaRef.current) void load();
        })
        .catch(() => undefined);
    }
    return () => {
      cancelled = true;
    };
  }, [newest, path, load]);

  useEffect(() => {
    setCanvasSelection(
      file && picked && !viewing ? { path, block_ids: [], text: "", sha256: file.sha256, chart: true } : null,
    );
  }, [file, picked, viewing, path]);
  useEffect(() => () => clearCanvasSelection(path), [path]);

  async function showVersion(i: number) {
    const seq = ++versionSeqRef.current;
    const versions = Array.isArray(listing?.versions) ? listing.versions : [];
    const v = versions[i];
    if (!v || (listing && v.n === listing.current_n)) {
      setViewing(null);
      setViewFile(null);
      return;
    }
    try {
      const nextFile = await get<ChartFile>(`/documents/versions/${encodeURIComponent(v.id)}/chart`);
      if (!mountedRef.current || seq !== versionSeqRef.current) return;
      setViewFile(nextFile);
      setViewing(v);
    } catch (e) {
      if (!mountedRef.current || seq !== versionSeqRef.current) return;
      setError(errorWords(e));
    }
  }

  async function restore(v: CanvasVersion | null) {
    if (!v || restoringRef.current) return;
    const mine = pathGenRef.current;
    restoringRef.current = true;
    setRestoring(true);
    try {
      await post(`/documents/versions/${encodeURIComponent(v.id)}/restore`, {});
      if (!mountedRef.current || pathGenRef.current !== mine) return;
      await load();
    } catch (e) {
      if (mountedRef.current && pathGenRef.current === mine) setError(errorWords(e));
    } finally {
      if (pathGenRef.current === mine) {
        restoringRef.current = false;
        if (mountedRef.current) setRestoring(false);
      }
    }
  }

  const shown = viewing ? viewFile : file;
  const spec: ChartSpec | null =
    shown && shown.chart && typeof shown.chart === "object" ? parseChartSpec(JSON.stringify(shown.chart)) : null;

  return (
    <div className="flex h-full min-h-0 flex-col gap-2" data-testid="chart-canvas">
      <div className="flex shrink-0 items-center gap-2 rounded-xl border border-white/[0.06] bg-ink-850/60 px-3 py-2">
        <BarChart3 size={13} className="shrink-0 text-accent-soft/80" aria-hidden="true" />
        <span className="min-w-0 flex-1 truncate text-[12px] text-zinc-200" title={path}>
          {name}
        </span>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close"
          title="Close"
          className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-200"
        >
          <X size={14} />
        </button>
      </div>

      <VersionBar
        listing={listing}
        viewing={viewing}
        busy={restoring || comparing}
        restoring={restoring}
        onShow={(i) => void showVersion(i)}
        onCompare={(i) => void compareAt(i)}
        onRestore={(v) => void restore(v)}
      />
      {error && (
        <ErrorNote>
          {!file ? (
            <span className="flex flex-wrap items-center gap-2">
              <span>{error}</span>
              <button
                type="button"
                onClick={() => void load()}
                className="underline underline-offset-2 hover:text-zinc-100"
              >
                Try again
              </button>
            </span>
          ) : (
            error
          )}
        </ErrorNote>
      )}

      {compare ? (
        <VersionCompare
          title={compare.title}
          lines={compare.lines}
          cut={compare.cut}
          otherChanged={compare.other}
          onBack={() => setCompare(null)}
        />
      ) : !shown ? (
        !error && <LoaderInline label="Reading the chart…" />
      ) : !spec ? (
        <p className="px-1 text-[12px] text-zinc-400">{NOT_A_CHART}</p>
      ) : (
        <div
          className={`min-h-0 flex-1 overflow-auto rounded-xl ${picked && !viewing ? "outline outline-1 outline-accent" : ""}`}
          data-testid="chart-canvas-chart"
          onPointerDown={() => !viewing && setPicked(true)}
        >
          <ChartCard spec={spec} />
        </div>
      )}

      {spec && !viewing && !compare && (
        <div className="flex shrink-0 flex-wrap items-center gap-2 px-1 text-[12px] text-zinc-400">
          {picked ? (
            <>
              <span data-testid="chart-selected">{CHART_SELECTED}</span>
              <button
                type="button"
                onClick={() => setPicked(false)}
                className="rounded-md px-1.5 py-0.5 text-[12px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200"
              >
                Clear
              </button>
            </>
          ) : (
            <button
              type="button"
              onClick={() => setPicked(true)}
              className="rounded-md px-1.5 py-0.5 text-[12px] text-accent-soft hover:bg-white/[0.06]"
            >
              {SELECT_CHART}
            </button>
          )}
        </div>
      )}
    </div>
  );
}
