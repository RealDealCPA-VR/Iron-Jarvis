"use client";

// Right-hand directory tree: browse the computer's folders one level at a time
// and pick a project directory to use as a terminal's cwd. Each folder is listed
// lazily (`GET /fs/list?dirs_only=true`) the first time it is expanded.

import { useCallback, useEffect, useRef, useState } from "react";
import {
  Briefcase,
  ChevronRight,
  Folder,
  FolderOpen,
  GitBranch,
  HardDrive,
  Loader2,
  PanelRightClose,
  PanelRightOpen,
  SquareTerminal,
  TriangleAlert,
} from "lucide-react";
import { ApiError, get } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useApi } from "@/lib/useApi";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import type { Drive, FsListing, Project } from "@/lib/types";

/** What a marker means, in words, for the chip's tooltip (v1.315.0: a bare
 *  green "node" told a non-developer nothing). */
const CHIP_WORDS: Record<string, string> = {
  git: "Looks like a code project (tracked with Git)",
  python: "Looks like a code project (Python)",
  node: "Looks like a code project (Node)",
  rust: "Looks like a code project (Rust)",
  go: "Looks like a code project (Go)",
};

/**
 * v1.329.0 (calm chat wave 5, G4): the CALM look, used where the tree sits
 * inside a calm surface (the chat's project drawer; since wave 6 also
 * Build's Folders tab). Memory's folder dialog keeps the card.
 *
 * Calm means: no card, no accent header, sentence-case quiet labels, inputs
 * with a hairline edge in the normal font, a ghost Go, whole-pixel sizes and
 * theme tokens only (zinc, accent, white overlays, hairline, tone-*), so the
 * dark Marks and the light Daylight Mark both read right.
 */
export type DirectoryTreeVariant = "card" | "calm";

/** A calm text field: a hairline edge, no fill, the normal font. */
export const CALM_FIELD =
  "w-full rounded-lg border hairline bg-transparent px-2 py-1.5 text-[13px] text-zinc-200 outline-none transition-colors placeholder:text-zinc-600 focus:border-accent/50 disabled:opacity-50";

/** A calm ghost button: transparent at rest, a soft fill on hover, a ring
 *  only for a keyboard user (the drawer's own ghost, word for word). */
export const CALM_GHOST =
  "inline-flex h-7 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg px-2 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:cursor-not-allowed disabled:opacity-40";

/** A calm label: sentence case, quiet. */
const CALM_LABEL = "mb-1.5 block text-[12px] text-zinc-500";

/** The calm project marker: a quiet word (no fill, no hue), the same tooltip. */
function calmProjectChip(kind: string) {
  const label = kind === "python" ? "py" : kind;
  return (
    <span
      data-testid="dir-project-chip"
      className="ml-auto inline-flex shrink-0 items-center gap-1 text-[11px] text-zinc-500"
      title={CHIP_WORDS[kind] ?? `Looks like a code project (${kind})`}
    >
      {kind === "git" && <GitBranch size={11} />}
      {label}
    </span>
  );
}

/** A drive's words in the calm select: its path, plus its name when that
 *  says something the path does not ("C:\", "Data (D:\)"). */
function calmDriveWords(d: Drive): string {
  const label = (d.label ?? "").trim();
  if (!label || d.path.toLowerCase().startsWith(label.toLowerCase())) return d.path;
  return `${label} (${d.path})`;
}

/** Colour + short label for a project marker, or null for plain folders. */
function projectChip(kind: string) {
  const map: Record<string, { label: string; cls: string; git?: boolean }> = {
    git: { label: "git", cls: "border-accent/30 bg-accent/10 text-accent-soft", git: true },
    python: { label: "py", cls: "border-tone-warn/30 bg-tone-warn/10 text-tone-warn" },
    node: { label: "node", cls: "border-tone-success/30 bg-tone-success/10 text-tone-success" },
    rust: { label: "rust", cls: "border-tone-danger/30 bg-tone-danger/10 text-tone-danger" },
    go: { label: "go", cls: "border-tone-info/30 bg-tone-info/10 text-tone-info" },
  };
  const m = map[kind] ?? {
    label: kind,
    cls: "border-tone-violet/30 bg-tone-violet/10 text-tone-violet",
  };
  return (
    <span
      className={`ml-auto inline-flex shrink-0 items-center gap-1 rounded-full border px-1.5 py-0 text-[9px] font-medium ${m.cls}`}
      title={CHIP_WORDS[kind] ?? `Looks like a code project (${kind})`}
    >
      {m.git && <GitBranch size={9} />}
      {m.label}
    </span>
  );
}

interface DirNodeData {
  name: string;
  path: string;
  is_project: string | null;
}

function DirNode({
  node,
  depth,
  selectedPath,
  onSelect,
  defaultOpen = false,
  calm = false,
}: {
  node: DirNodeData;
  depth: number;
  selectedPath: string | null;
  onSelect: (path: string) => void;
  defaultOpen?: boolean;
  calm?: boolean;
}) {
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  const [open, setOpen] = useState(defaultOpen);
  const [children, setChildren] = useState<DirNodeData[] | null>(null);
  // A root that opens on its own starts in "Loading…" (its first paint, as
  // before the load moved out of render — see the effect below).
  const [loading, setLoading] = useState(defaultOpen);
  const [error, setError] = useState<string | null>(null);
  const active = selectedPath === node.path;
  const mountedRef = useRef(true);
  const seqRef = useRef(0);
  const loadingRef = useRef(loading);
  loadingRef.current = loading;
  const errorRef = useRef(error);
  errorRef.current = error;
  const childrenRef = useRef(children);
  childrenRef.current = children;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const load = useCallback(async () => {
    const seq = ++seqRef.current;
    setLoading(true);
    setError(null);
    try {
      const data = await get<FsListing>(
        `/fs/list?path=${encodeURIComponent(node.path)}&dirs_only=true`,
      );
      if (!mountedRef.current || seq !== seqRef.current) return;
      setChildren(
        data.entries.map((e) => ({
          name: e.name,
          path: e.path,
          is_project: e.is_project,
        })),
      );
    } catch (e) {
      if (!mountedRef.current || seq !== seqRef.current) return;
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      if (mountedRef.current && seq === seqRef.current) setLoading(false);
    }
  }, [node.path]);

  // Auto-load the root node the first time it mounts open — in an effect,
  // never during render: a load started by a render that React then threw
  // away (StrictMode's second render, a transition restarted) set state on a
  // fiber that never mounted — React's "state update on a component that
  // hasn't mounted yet" on every cold Build load — and fetched the root
  // twice (v1.369.0 review; the code dates from v1.0).
  const autoLoad = defaultOpen;
  useEffect(() => {
    if (autoLoad) void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // C8-D7 / C14-D10: recover automatically on daemon reconnect for any expanded node (root or child) that failed to list.
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (open && !loadingRef.current && (errorRef.current !== null || childrenRef.current === null)) {
      void load();
    }
  }, [epoch, open, load]);

  function onRowClick() {
    onSelect(node.path);
    const next = !open;
    setOpen(next);
    if (next && children === null && !loading) void load();
  }

  return (
    <div>
      {/* type="button": the tree is drawn inside forms (the IJ harness's New
          session panel), and a typeless button SUBMITS its form — every
          folder click started a session in that folder (v1.370.1). */}
      <button
        type="button"
        onClick={onRowClick}
        title={node.path}
        style={{ paddingLeft: 6 + depth * 14 }}
        className={
          calm
            ? `flex w-full items-center gap-1.5 rounded-lg py-1 pr-2 text-left text-[13px] transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 ${
                active ? "bg-accent/[0.08] text-zinc-100" : "text-zinc-300 hover:bg-white/[0.05]"
              }`
            : `flex w-full items-center gap-1.5 rounded-lg py-1 pr-2 text-left text-[13px] transition-colors ${
                active
                  ? "bg-accent/[0.12] text-accent-soft ring-1 ring-inset ring-accent/30"
                  : "text-zinc-300 hover:bg-white/[0.05]"
              }`
        }
      >
        <ChevronRight
          size={13}
          className={`shrink-0 text-zinc-500 transition-transform ${open ? "rotate-90" : ""}`}
        />
        {open ? (
          <FolderOpen size={14} className="shrink-0 text-accent-soft/80" />
        ) : (
          <Folder size={14} className="shrink-0 text-zinc-500" />
        )}
        <span className="truncate">{node.name}</span>
        {node.is_project &&
          (calm ? calmProjectChip(node.is_project) : projectChip(node.is_project))}
      </button>

      {open && (
        <div>
          {loading && (
            <div
              className={`flex items-center gap-1.5 py-1 ${calm ? "text-[12px]" : "text-[11px]"} text-zinc-500`}
              style={{ paddingLeft: 6 + (depth + 1) * 14 }}
            >
              <Loader2 size={11} className="animate-spin" /> {calm ? "Loading…" : "loading…"}
            </div>
          )}
          {error && (
            <div
              role="alert"
              className={`flex flex-wrap items-center gap-1.5 py-1 ${
                calm ? "text-[12px] text-tone-danger" : "text-[11px] text-tone-danger/80"
              }`}
              style={{ paddingLeft: 6 + (depth + 1) * 14 }}
            >
              <TriangleAlert size={11} className="shrink-0" />
              <span>{error}</span>
              <button
                type="button"
                disabled={loading}
                onClick={() => void load()}
                className="underline underline-offset-2 hover:text-zinc-100 disabled:opacity-50"
              >
                Try again
              </button>
            </div>
          )}
          {!loading && !error && children && children.length === 0 && (
            <div
              className={`py-1 ${calm ? "text-[12px] text-zinc-500" : "text-[11px] text-zinc-600"}`}
              style={{ paddingLeft: 6 + (depth + 1) * 14 }}
            >
              {calm ? "No folders inside" : "empty"}
            </div>
          )}
          {children?.map((c) => (
            <DirNode
              key={c.path}
              node={c}
              depth={depth + 1}
              selectedPath={selectedPath}
              onSelect={onSelect}
              calm={calm}
            />
          ))}
        </div>
      )}
    </div>
  );
}

export function DirectoryTree({
  selectedPath,
  onSelect,
  onOpenTerminal,
  hideAction = false,
  onCollapse,
  showProjects = false,
  hideHeaderCollapse = false,
  pickTypedPath = false,
  variant = "card",
  collapseLabel = "Close",
}: {
  /** v1.329.0: "calm" draws the tree without its card (the chat drawer and
   *  Build); "card" (the default) is Memory's look, on theme tokens. */
  variant?: DirectoryTreeVariant;
  /** Calm only: the words on the ghost button that calls `onCollapse`
   *  (the card look keeps its collapse icon). */
  collapseLabel?: string;
  selectedPath: string | null;
  onSelect: (path: string) => void;
  /** Create a new terminal whose cwd is the selected directory. Optional so the
   *  tree can be reused as a plain folder PICKER (e.g. the LTM page), where the
   *  parent provides its own confirm button. */
  onOpenTerminal?: (path: string) => void;
  /** Hide the built-in "Open terminal here" action (picker-only reuse). */
  hideAction?: boolean;
  /** When provided, the collapse button hands control to the PARENT (which can
   *  shrink the whole column) instead of just hiding this panel's body. */
  onCollapse?: () => void;
  /** v1.315.0 (Build): list the user's Projects above the drive picker, so
   *  the first thing the panel offers is their work, not C:\Windows. OPT-IN:
   *  chat's and Memory's pickers do not pass it and never fetch /projects. */
  showProjects?: boolean;
  /** v1.315.0 (Build): drop this header's collapse button because the PARENT
   *  already shows one (Build's tab bar) — two identical icons 50 px apart.
   *  Opt-in: chat passes onCollapse WITHOUT this, and there the header button
   *  is its only collapse / back-to-files control. */
  hideHeaderCollapse?: boolean;
  /** v1.409.0 (Build's Code view, found live): a pasted path + Enter / Go
   *  also PICKS that folder (`onSelect`), not only browses to it. Opt-in:
   *  every other picker keeps browsing only. */
  pickTypedPath?: boolean;
}) {
  const { data, error, loading, reload } = useApi<{ drives: Drive[] }>("/fs/drives");
  const drives = data?.drives ?? [];
  // A null path = no request (useApi), so a picker without showProjects never
  // asks for projects. A project whose folder is gone is skipped: selecting it
  // would only hand "Open terminal here" a path that cannot be opened.
  const { data: projectsData } = useApi<{ projects: Project[] }>(
    showProjects ? "/projects" : null,
  );
  const projects = (projectsData?.projects ?? []).filter(
    (p) => p.root && p.root_exists !== false,
  );
  const [root, setRoot] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState(false);
  // Typed root: a pasted Z:\Clients or \\server\share becomes the tree root —
  // the network-share path works even when the mapped letter is invisible to
  // this app's Windows session.
  const [typedRoot, setTypedRoot] = useState("");
  function goTypedRoot() {
    const p = typedRoot.trim().replace(/[“”"]/g, "");
    if (!p) return;
    setRoot(p);
    if (pickTypedPath) onSelect(p);
  }

  // Default the root to the first drive once they load.
  const activeRoot = root ?? drives[0]?.path ?? null;
  const rootLabel = drives.find((d) => d.path === activeRoot)?.label ?? activeRoot ?? "";

  if (variant === "calm") {
    return (
      <div data-testid="directory-tree" data-variant="calm" className="flex h-full min-h-0 flex-col">
        {/* What is picked, said first, in plain words. */}
        <section className="shrink-0 border-b hairline pb-3">
          <div className="flex min-h-[28px] items-center gap-2">
            <h2 className="text-[13px] font-medium text-zinc-200">Pick a folder</h2>
            {onCollapse && !hideHeaderCollapse && (
              <button type="button" onClick={onCollapse} className={`ml-auto ${CALM_GHOST}`}>
                {collapseLabel}
              </button>
            )}
          </div>
          {selectedPath ? (
            <p className="mt-1 truncate text-[12px] text-zinc-400" title={selectedPath}>
              Picked: <span className="text-zinc-200">{selectedPath}</span>
            </p>
          ) : (
            <p className="mt-1 text-[12px] text-zinc-500">
              No folder picked yet. Pick one below.
            </p>
          )}
        </section>

        {showProjects && projects.length > 0 && (
          <section className="shrink-0 border-b hairline py-3">
            <div className={CALM_LABEL}>Your projects</div>
            <ul className="-mx-2 max-h-32 space-y-0.5 overflow-y-auto">
              {projects.map((p) => {
                const on = selectedPath === p.root;
                return (
                  <li key={p.id}>
                    <button
                      type="button"
                      onClick={() => onSelect(p.root)}
                      title={p.root}
                      aria-pressed={on}
                      className={`flex w-full items-center gap-2 rounded-lg px-2 py-1 text-left text-[13px] transition-colors ${
                        on ? "bg-accent/[0.08] text-zinc-100" : "text-zinc-300 hover:bg-white/[0.05]"
                      }`}
                    >
                      <Briefcase size={13} className="shrink-0 text-zinc-500" />
                      <span className="truncate">{p.name}</span>
                    </button>
                  </li>
                );
              })}
            </ul>
          </section>
        )}

        {/* Where to start browsing: a drive, or a pasted path. */}
        <section className="shrink-0 border-b hairline py-3">
          <label className={CALM_LABEL}>
            {showProjects && projects.length > 0 ? "Or browse a drive" : "Drive"}
          </label>
          <select
            aria-label="Root directory"
            value={activeRoot ?? ""}
            onChange={(e) => setRoot(e.target.value)}
            className={CALM_FIELD}
            disabled={loading || drives.length === 0}
          >
            {drives.length === 0 && (
              <option value="">{loading ? "Loading…" : "No drives found"}</option>
            )}
            {activeRoot && !drives.some((d) => d.path === activeRoot) && (
              <option value={activeRoot}>{activeRoot}</option>
            )}
            {drives.map((d) => (
              <option key={d.path} value={d.path}>
                {calmDriveWords(d)}
              </option>
            ))}
          </select>
          <div className="mt-2 flex items-center gap-1.5">
            <input
              value={typedRoot}
              onChange={(e) => setTypedRoot(e.target.value)}
              onKeyDown={(e) => {
                if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                if (e.key === "Enter") {
                  e.preventDefault();
                  goTypedRoot();
                }
              }}
              placeholder="Or paste a folder path"
              aria-label="Go to root path"
              spellCheck={false}
              className={`${CALM_FIELD} min-w-0 flex-1`}
            />
            <button
              type="button"
              onClick={goTypedRoot}
              disabled={!typedRoot.trim()}
              className={CALM_GHOST}
            >
              Go
            </button>
          </div>
          {!hideAction && onOpenTerminal && (
            <button
              type="button"
              onClick={() => selectedPath && onOpenTerminal(selectedPath)}
              disabled={!selectedPath}
              className={`mt-2 -ml-2 ${CALM_GHOST}`}
            >
              <SquareTerminal size={13} /> Open terminal here
            </button>
          )}
        </section>

        {/* The tree itself. */}
        <div className="-mx-2 min-h-0 flex-1 overflow-y-auto py-2">
          {error ? (
            <LoadFailedLine
              thing="Your drives"
              error={error}
              onRetry={reload}
              className="px-2 py-3 text-[12px] text-zinc-500"
            />
          ) : activeRoot ? (
            <DirNode
              key={activeRoot}
              node={{ name: rootLabel, path: activeRoot, is_project: null }}
              depth={0}
              selectedPath={selectedPath}
              onSelect={onSelect}
              defaultOpen
              calm
            />
          ) : (
            <div className="px-2 py-3 text-[12px] text-zinc-500">
              {loading ? "Loading drives…" : "No drives found"}
            </div>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col overflow-hidden rounded-2xl border border-white/[0.06] bg-ink-850/80 shadow-card backdrop-blur-sm">
      <header className="flex shrink-0 items-center gap-2 border-b border-white/[0.06] px-4 py-3">
        <HardDrive size={15} className="text-accent-soft/80" />
        <h2 className="text-[13px] font-semibold tracking-wide text-zinc-200">
          Directory
        </h2>
        {!hideHeaderCollapse && (
          <button
            type="button"
            onClick={() => (onCollapse ? onCollapse() : setCollapsed((c) => !c))}
            title={onCollapse || !collapsed ? "Collapse panel" : "Expand panel"}
            className="ml-auto grid h-6 w-6 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
          >
            {!onCollapse && collapsed ? <PanelRightOpen size={14} /> : <PanelRightClose size={14} />}
          </button>
        )}
      </header>

      {!collapsed && (
        <>
          {/* Your projects (opt-in, Build). One click picks the project's
              folder — the drive select and the tree stay below for anything
              else. Capped + scrolled so a long list never pushes them away. */}
          {showProjects && projects.length > 0 && (
            <div className="shrink-0 border-b border-white/[0.06] px-4 py-3">
              <div className="mb-1.5 text-[10px] uppercase tracking-[0.12em] text-zinc-400">
                Your projects
              </div>
              <ul className="max-h-32 space-y-0.5 overflow-y-auto">
                {projects.map((p) => {
                  const on = selectedPath === p.root;
                  return (
                    <li key={p.id}>
                      <button
                        type="button"
                        onClick={() => onSelect(p.root)}
                        title={p.root}
                        aria-pressed={on}
                        className={`flex w-full items-center gap-2 rounded-lg px-2 py-1 text-left text-[13px] transition-colors ${
                          on
                            ? "bg-accent/[0.12] text-accent-soft ring-1 ring-inset ring-accent/30"
                            : "text-zinc-300 hover:bg-white/[0.05]"
                        }`}
                      >
                        <Briefcase size={13} className="shrink-0 text-zinc-500" />
                        <span className="truncate">{p.name}</span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            </div>
          )}

          {/* Drive / root selector */}
          <div className="shrink-0 border-b border-white/[0.06] px-4 py-3">
            <label className="mb-1.5 block text-[10px] uppercase tracking-[0.12em] text-zinc-400">
              {showProjects && projects.length > 0 ? "Or browse a drive" : "Root"}
            </label>
            <select
              aria-label="Root directory"
              value={activeRoot ?? ""}
              onChange={(e) => setRoot(e.target.value)}
              className="field py-1.5 text-[13px]"
              disabled={loading || drives.length === 0}
            >
              {drives.length === 0 && <option value="">{loading ? "loading…" : "—"}</option>}
              {/* A typed root that isn't an enumerated drive still shows. */}
              {activeRoot && !drives.some((d) => d.path === activeRoot) && (
                <option value={activeRoot}>{activeRoot}</option>
              )}
              {drives.map((d) => (
                <option key={d.path} value={d.path}>
                  {d.label} — {d.path}
                </option>
              ))}
            </select>
            <div className="mt-1.5 flex items-center gap-1.5">
              <input
                value={typedRoot}
                onChange={(e) => setTypedRoot(e.target.value)}
                onKeyDown={(e) => {
                  if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                  if (e.key === "Enter") {
                    e.preventDefault();
                    goTypedRoot();
                  }
                }}
                placeholder={"or paste a path… \\\\server\\share\\Clients"}
                aria-label="Go to root path"
                spellCheck={false}
                className="field min-w-0 flex-1 py-1 font-mono text-[11px]"
              />
              <button
                type="button"
                onClick={goTypedRoot}
                disabled={!typedRoot.trim()}
                className="btn-ghost shrink-0 px-2 py-1 text-[11px]"
              >
                Go
              </button>
            </div>
          </div>

          {/* Selected directory + open-terminal-here action */}
          <div className="shrink-0 border-b border-white/[0.06] px-4 py-3">
            <div className="text-[10px] uppercase tracking-[0.12em] text-zinc-400">
              Selected
            </div>
            {/* v1.315.0: nothing picked is a quiet sentence, not an accent
                monospace "value" that read as if a folder were chosen. */}
            {selectedPath ? (
              <div
                className="mt-1 truncate font-mono text-[12px] text-accent-soft"
                title={selectedPath}
              >
                {selectedPath}
              </div>
            ) : (
              <div className="mt-1 text-[12px] text-zinc-500">
                No folder picked yet. Pick a project or a folder.
              </div>
            )}
            {!hideAction && onOpenTerminal && (
              <button
                type="button"
                onClick={() => selectedPath && onOpenTerminal(selectedPath)}
                disabled={!selectedPath}
                className="btn-accent mt-2.5 w-full py-1.5 text-[12px]"
              >
                <SquareTerminal size={13} /> Open terminal here →
              </button>
            )}
          </div>

          {/* The tree itself */}
          <div className="min-h-0 flex-1 overflow-y-auto px-2 py-2">
            {error ? (
              <LoadFailedLine
                thing="Your drives"
                error={error}
                onRetry={reload}
                className="px-2 py-3 text-[12px] text-zinc-500"
              />
            ) : activeRoot ? (
              <DirNode
                key={activeRoot}
                node={{ name: rootLabel, path: activeRoot, is_project: null }}
                depth={0}
                selectedPath={selectedPath}
                onSelect={onSelect}
                defaultOpen
              />
            ) : (
              <div className="px-2 py-3 text-[12px] text-zinc-600">
                {loading ? "loading drives…" : "no drives"}
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
