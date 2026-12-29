"use client";

/**
 * v1.426.0 (Wave 6 lane B, E5): a folder's defaults for NEW coding sessions,
 * from the folder's heading in Chat › Code and Build › Code
 * (lib/folderDefaults; the daemon's harness/folder_defaults).
 *
 * The heading's sliders button opens this small panel under the heading: the
 * defaults in words (or that there are none), "Use for new sessions in this
 * folder" — the settings of the session open in front, when it is one of this
 * folder's — and Clear. The start composers apply what is saved here.
 *
 * `useFolderDefaults` is the composers' one read (lib/folderDefaults' cache:
 * a folder is read once) — and every reader on screen hears a save made
 * anywhere in this window (v1.426.0 review: the panel and a start composer are
 * on screen together; a Clear here left the composer starting the next
 * session with the defaults just cleared).
 */

import { useEffect, useRef, useState } from "react";
import { Loader2, SlidersHorizontal } from "lucide-react";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import {
  NO_FOLDER_DEFAULTS_LINE,
  SAVE_DEFAULTS_LABEL,
  cachedFolderDefaults,
  folderBaseName,
  folderDefaultsKey,
  onFolderDefaultsSaved,
  readFolderDefaultsOrNull,
  saveFolderDefaults,
  usingDefaultsLine,
  type CodeDefaults,
  type FolderDefaults,
  type ToolDefaults,
} from "@/lib/folderDefaults";

export interface FolderDefaultsState {
  defaults: FolderDefaults | null;
  loading: boolean;
  failed: boolean;
}

/** Read a folder's defaults with loading/failure distinction and daemon-reconnect
 *  recovery (`useDaemonEpoch()`). Transient read errors stay `defaults: null` +
 *  `failed: true` so callers never mistake a cold-start failure for "no defaults". */
export function useFolderDefaultsState(folder: string | null): FolderDefaultsState {
  const epoch = useDaemonEpoch();
  const [state, setState] = useState<{
    forFolder: string | null;
    defaults: FolderDefaults | null;
    loading: boolean;
    failed: boolean;
  }>(() => {
    if (!folder) return { forFolder: null, defaults: null, loading: false, failed: false };
    const cached = cachedFolderDefaults(folder) ?? null;
    return { forFolder: folder, defaults: cached, loading: !cached, failed: false };
  });

  useEffect(() => {
    let live = true;
    if (!folder) {
      setState({ forFolder: null, defaults: null, loading: false, failed: false });
      return;
    }
    const cached = cachedFolderDefaults(folder) ?? null;
    setState({ forFolder: folder, defaults: cached, loading: !cached, failed: false });
    void readFolderDefaultsOrNull(folder).then((d) => {
      if (!live) return;
      if (d === null) {
        setState({ forFolder: folder, defaults: null, loading: false, failed: true });
      } else {
        setState({ forFolder: folder, defaults: d, loading: false, failed: false });
      }
    });
    const key = folderDefaultsKey(folder);
    const off = onFolderDefaultsSaved((saved, d) => {
      if (live && saved === key) {
        setState({ forFolder: folder, defaults: d, loading: false, failed: false });
      }
    });
    return () => {
      live = false;
      off();
    };
  }, [folder, epoch]);

  if (state.forFolder !== folder) {
    if (!folder) return { defaults: null, loading: false, failed: false };
    const cached = cachedFolderDefaults(folder) ?? null;
    return { defaults: cached, loading: !cached, failed: false };
  }
  return { defaults: state.defaults, loading: state.loading, failed: state.failed };
}

/** The folder's defaults (null while there is no folder, the read is out, or a
 *  transient read failed). A save of THIS folder's defaults anywhere in the
 *  window is heard at once (`onFolderDefaultsSaved`). */
export function useFolderDefaults(folder: string | null): FolderDefaults | null {
  return useFolderDefaultsState(folder).defaults;
}

const PRESS =
  "rounded-md px-1.5 py-0.5 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-50";

/** The heading's button that opens the panel. */
export function FolderDefaultsButton({
  name,
  open,
  onToggle,
  testId,
  className = "",
}: {
  name: string;
  open: boolean;
  onToggle: () => void;
  testId: string;
  className?: string;
}) {
  return (
    <button
      type="button"
      data-testid={testId}
      aria-expanded={open}
      aria-label={`Defaults for new sessions in ${name}`}
      title={`Defaults for new sessions in ${name}`}
      onClick={onToggle}
      className={`grid h-5 w-5 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${className}`}
    >
      <SlidersHorizontal size={11} aria-hidden="true" />
    </button>
  );
}

export function FolderDefaultsPanel<V extends "code" | "tool">({
  folder,
  view,
  describe,
  current,
  testId,
}: {
  folder: string;
  view: V;
  /** The defaults in words (the caller knows the model and tool names). */
  describe: (d: V extends "code" ? CodeDefaults : ToolDefaults) => string;
  /** The settings of the session open in front, when it is one of this
   *  folder's (null: none to offer). */
  current: (V extends "code" ? CodeDefaults : ToolDefaults) | null;
  testId: string;
}) {
  // v1.426.0 review: what the hook says (it hears every save in the window —
  // a copy of this panel's own last save would hide a later one made in a
  // start composer).
  const { defaults: shown, failed: readFailed } = useFolderDefaultsState(folder);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevFolderRef = useRef(folder);
  const [problem, setProblem] = useState<string | null>(null);
  const mine = shown ? (view === "code" ? shown.code : shown.tool) : null;
  const words = mine ? describe(mine as never) : "";
  const currentWords = current ? describe(current as never) : "";

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevFolderRef.current === folder) return;
    prevFolderRef.current = folder;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(false);
    setProblem(null);
  }, [folder]);

  async function save(value: CodeDefaults | ToolDefaults | null) {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    const gen = genRef.current;
    setBusy(true);
    setProblem(null);
    try {
      await saveFolderDefaults(folder, view, value);
    } catch (e) {
      if (!mountedRef.current || genRef.current !== gen) return;
      setProblem(e instanceof Error && e.message ? e.message : "The defaults were not saved.");
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  return (
    <div data-testid={testId} className="mx-1 mb-1 space-y-1 rounded-lg bg-white/[0.03] px-2 py-1.5 text-[12px] text-zinc-400">
      {!shown ? (
        readFailed ? (
          <p role="alert" data-testid={`${testId}-read-error`} className="text-tone-danger">
            The folder defaults could not be read.
          </p>
        ) : (
          <p className="flex items-center gap-1.5 text-zinc-500">
            <Loader2 size={11} className="animate-spin" aria-hidden /> Reading…
          </p>
        )
      ) : (
        <p data-testid={`${testId}-words`}>{words ? usingDefaultsLine(folderBaseName(folder), words) : NO_FOLDER_DEFAULTS_LINE}</p>
      )}
      <div className="flex flex-wrap items-center gap-1">
        {current && currentWords && currentWords !== words ? (
          <button
            type="button"
            data-testid={`${testId}-use`}
            disabled={busy}
            title={`New sessions here will start with: ${currentWords}`}
            onClick={() => void save(current)}
            className={PRESS}
          >
            {SAVE_DEFAULTS_LABEL}: {currentWords}
          </button>
        ) : null}
        {mine ? (
          <button type="button" data-testid={`${testId}-clear`} disabled={busy} onClick={() => void save(null)} className={PRESS}>
            Clear
          </button>
        ) : null}
        {!current && !mine && shown ? (
          <span className="text-zinc-500">Open a session in this folder, or start one, to set them.</span>
        ) : null}
      </div>
      {problem ? (
        <p role="alert" data-testid={`${testId}-problem`} className="text-tone-danger">
          {problem}
        </p>
      ) : null}
    </div>
  );
}
