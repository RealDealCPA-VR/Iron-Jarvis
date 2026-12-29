"use client";

// 3D graph view of memory (v1.115.0) — rewrite of the 2D @xyflow canvas.
//
// REQUESTED: "very 3d and visually appealing with simple nodes that when
// hovered over will provide the text instead of the text just showing the
// entire time. Additionally it should be easy to delete a node that is
// irrelevant or connect it to another node."
//
// Shape of the answer: WebGL force graph (react-force-graph-3d, loaded
// client-only in Graph3DCanvas — three touches `window` at import) with plain
// glowing spheres, text ONLY on hover, and a right rail that carries what a
// 3D canvas is bad at: finding a node by name, seeing the selection's full
// text, and the delete/connect actions. Connect works two ways — click the
// second node in space, or pick it from the Find list (dense clusters make
// 3D picking miss; the list never does).
//
// Backend contract:
//   GET  /memory/graph?threshold=0.45     -> { nodes, edges, embedder, note? }
//   POST /memory/graph/link {a,b}         -> user-drawn edge (lifts blocks)
//   POST /memory/graph/unlink {a,b}       -> manual: deleted · auto: BLOCKED
//   POST /memory/graph/node/delete {id}   -> lessons + working memory only;
//        ltm:* is refused server-side — long-term notes are files in the
//        user's own memory base, and a canvas click must never reach those.

import dynamic from "next/dynamic";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  BrainCircuit,
  Database,
  GraduationCap,
  Link2,
  Loader2,
  RefreshCw,
  Search,
  X,
} from "lucide-react";

import { get, post, ApiError } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { failureOf, type FailureLike } from "@/lib/loadFailed";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { hasOpenModal } from "@/components/Modal";
import {
  Card,
  ConfirmButton,
  Empty,
  ErrorNote,
  LoaderInline,
  OfflineHint,
} from "@/components/ui";
import { Reveal } from "@/components/motion";
import {
  GROUP_3D,
  deletableKind,
  neighborsOf,
  toGraphData,
  type GraphDto,
  type Link3D,
  type Node3D,
  type NodeDetail,
} from "./graph3d";
import type { Graph3DApi } from "./Graph3DCanvas";

const Graph3DCanvas = dynamic(() => import("./Graph3DCanvas"), {
  ssr: false,
  loading: () => (
    <div className="grid h-full w-full place-items-center text-zinc-500">
      <LoaderInline label="Preparing the 3D view…" />
    </div>
  ),
});

const GROUP_ICON = {
  lesson: GraduationCap,
  memory: BrainCircuit,
  note: Database,
} as const;

export default function MemoryGraph() {
  const epoch = useDaemonEpoch();
  const [dto, setDto] = useState<GraphDto | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [loadFailure, setLoadFailure] = useState<FailureLike | null>(null);
  const [offline, setOffline] = useState(false);
  const mountedRef = useRef(true);
  const loadSeqRef = useRef(0);
  const mutatingRef = useRef(false);
  const dtoRef = useRef<GraphDto | null>(dto);
  dtoRef.current = dto;
  const loadFailureRef = useRef<FailureLike | null>(loadFailure);
  loadFailureRef.current = loadFailure;
  const offlineRef = useRef(offline);
  offlineRef.current = offline;
  const errorRef = useRef<string | null>(error);
  errorRef.current = error;
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      loadSeqRef.current += 1;
      mutatingRef.current = false;
    };
  }, []);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [linkFrom, setLinkFrom] = useState<string | null>(null);
  const [busy, setBusy] = useState(false); // link/unlink/delete in flight
  // v1.355.0 integrate: a clicked link is PICKED, and the rail offers the
  // two-press Remove / Hide (it was a native confirm() over the canvas).
  const [pickedLink, setPickedLink] = useState<{ a: string; b: string; kind: string } | null>(null);
  const [find, setFind] = useState("");
  // Sidecar contents (v1.116.0): the graph payload only carries a ~220-char
  // snippet per node, so selecting fetches the FULL text. Keyed by id so a
  // stale response for a previous selection can't paint over the current one.
  const [detail, setDetail] = useState<NodeDetail | null>(null);
  const [detailBusy, setDetailBusy] = useState(false);
  const apiRef = useRef<Graph3DApi | null>(null);

  useEffect(() => {
    if (!selectedId) {
      setDetail(null);
      return;
    }
    let stale = false;
    setDetailBusy(true);
    post<NodeDetail>("/memory/graph/node", { id: selectedId })
      .then((d) => {
        if (!stale) setDetail(d);
      })
      .catch(() => {
        if (!stale) setDetail(null); // the snippet still shows — degrade, don't blank
      })
      .finally(() => {
        if (!stale) setDetailBusy(false);
      });
    return () => {
      stale = true;
    };
  }, [selectedId]);

  const load = useCallback(async () => {
    const seq = ++loadSeqRef.current;
    if (!dtoRef.current) setLoading(true);
    setError(null);
    setLoadFailure(null);
    setOffline(false);
    try {
      const res = await get<GraphDto>("/memory/graph?threshold=0.45");
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      setDto(res);
    } catch (e) {
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      const f = failureOf(e);
      setLoadFailure(f);
      if (f.status === 0) setOffline(true);
      else setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      if (mountedRef.current && seq === loadSeqRef.current) setLoading(false);
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  // C7-D8: auto-recover when the daemon reconnects or token updates.
  const seenEpochRef = useRef(epoch);
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (!dtoRef.current && (loadFailureRef.current || offlineRef.current || errorRef.current)) {
      void load();
    }
  }, [epoch, load]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onTokenChanged = () => {
      if (!dtoRef.current && (loadFailureRef.current || offlineRef.current || errorRef.current)) {
        void load();
      }
    };
    window.addEventListener("ij-token-changed", onTokenChanged);
    return () => window.removeEventListener("ij-token-changed", onTokenChanged);
  }, [load]);

  const data = useMemo(
    () => (dto ? toGraphData(dto) : { nodes: [], links: [] }),
    [dto],
  );
  const selected = useMemo(
    () => data.nodes.find((n) => n.id === selectedId) ?? null,
    [data.nodes, selectedId],
  );
  const neighbors = useMemo(() => {
    if (!selectedId) return [];
    return neighborsOf(selectedId, data.links)
      .map((nb) => ({ ...nb, node: data.nodes.find((n) => n.id === nb.id) }))
      .filter((nb): nb is typeof nb & { node: Node3D } => Boolean(nb.node));
  }, [selectedId, data.links, data.nodes]);
  const counts = useMemo(() => {
    const c = { lesson: 0, memory: 0, note: 0 };
    for (const n of data.nodes) c[n.group] += 1;
    return c;
  }, [data.nodes]);
  const findMatches = useMemo(() => {
    const q = find.trim().toLowerCase();
    if (!q) return [];
    return data.nodes
      .filter(
        (n) =>
          n.label.toLowerCase().includes(q) || n.snippet.toLowerCase().includes(q),
      )
      .slice(0, 30);
  }, [data.nodes, find]);

  /** Complete (or start) a connection. Used by BOTH the canvas click and the
   *  Find list, so dense clusters never block linking. */
  const connectTo = useCallback(
    async (targetId: string) => {
      if (!linkFrom || linkFrom === targetId || busy || mutatingRef.current) return;
      mutatingRef.current = true;
      setBusy(true);
      try {
        await post("/memory/graph/link", { a: linkFrom, b: targetId });
        if (!mountedRef.current) return;
        setLinkFrom(null);
        await load();
      } catch (e) {
        if (mountedRef.current) setError(e instanceof ApiError ? e.message : String(e));
      } finally {
        mutatingRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    },
    [linkFrom, busy, load],
  );

  const pickNode = useCallback(
    (n: Node3D) => {
      if (linkFrom && linkFrom !== n.id) {
        void connectTo(n.id);
        return;
      }
      setSelectedId(n.id);
      apiRef.current?.flyTo(n.id);
    },
    [linkFrom, connectTo],
  );

  const clickLink = useCallback((l: Link3D) => {
    const a = typeof l.source === "string" ? l.source : l.source.id;
    const b = typeof l.target === "string" ? l.target : l.target.id;
    setPickedLink({ a, b, kind: String(l.kind ?? "") });
  }, []);

  /** A node's words for the picked-link line (its id when not loaded). */
  const nodeLabel = useCallback(
    (id: string) => data.nodes.find((n) => n.id === id)?.label ?? id,
    [data.nodes],
  );

  const unlinkPicked = useCallback(async () => {
    if (!pickedLink || busy || mutatingRef.current) return;
    mutatingRef.current = true;
    setBusy(true);
    try {
      await post("/memory/graph/unlink", { a: pickedLink.a, b: pickedLink.b });
      if (!mountedRef.current) return;
      setPickedLink(null);
      await load();
    } catch (e) {
      if (mountedRef.current) setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      mutatingRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }, [pickedLink, busy, load]);

  const deleteSelected = useCallback(async () => {
    if (!selectedId || busy || mutatingRef.current) return;
    mutatingRef.current = true;
    setBusy(true);
    try {
      await post("/memory/graph/node/delete", { id: selectedId });
      if (!mountedRef.current) return;
      setSelectedId(null);
      setLinkFrom(null);
      await load();
    } catch (e) {
      if (mountedRef.current) setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      mutatingRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }, [selectedId, busy, load]);

  // Esc backs out of linking mode, then out of the selection.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented || e.isComposing || e.keyCode === 229) return;
      if (hasOpenModal()) return;
      if (linkFrom) setLinkFrom(null);
      else setSelectedId(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [linkFrom]);

  const del = selectedId ? deletableKind(selectedId) : { ok: false as const };

  return (
    <Reveal>
      <Card pad={false} className="overflow-hidden">
        <div className="flex flex-col lg:flex-row">
          {/* ---- the 3D canvas ------------------------------------------- */}
          <div className="relative h-[560px] min-w-0 flex-1">
            {loading ? (
              <div className="grid h-full place-items-center">
                <LoaderInline label="Mapping memory…" />
              </div>
            ) : !dto && offline ? (
              <div className="grid h-full place-items-center px-6">
                <OfflineHint />
              </div>
            ) : !dto && (error || loadFailure) ? (
              <div className="grid h-full place-items-center px-6">
                <LoadFailedLine
                  thing="Memory graph"
                  error={loadFailure ?? { status: 500, message: error ?? undefined }}
                  onRetry={() => void load()}
                  testId="memory-graph-load-error"
                />
              </div>
            ) : !dto ? (
              <div className="grid h-full place-items-center">
                <LoaderInline label="Mapping memory…" />
              </div>
            ) : data.nodes.length === 0 ? (
              <div className="grid h-full place-items-center px-6">
                <Empty icon={<BrainCircuit size={24} />}>
                  Nothing remembered yet. Lessons, working memory, and
                  long-term notes will appear here as they accumulate.
                </Empty>
              </div>
            ) : (
              <Graph3DCanvas
                nodes={data.nodes}
                links={data.links}
                selectedId={selectedId}
                linkFromId={linkFrom}
                onNodeClick={pickNode}
                onLinkClick={clickLink}
                onBackgroundClick={() => {
                  if (linkFrom) setLinkFrom(null);
                  else setSelectedId(null);
                }}
                apiRef={apiRef}
              />
            )}

            {/* Linking-mode banner: the one moment the canvas has a MODE, so
                it says so on screen instead of relying on memory. */}
            {linkFrom && (
              <div className="pointer-events-none absolute inset-x-0 top-3 flex justify-center">
                <span className="pointer-events-auto inline-flex items-center gap-2 rounded-full border border-accent/40 bg-ink-950/90 px-3 py-1.5 text-[12px] text-accent-soft shadow-lg">
                  <Link2 size={13} />
                  Click another node to connect
                  <button
                    type="button"
                    onClick={() => setLinkFrom(null)}
                    aria-label="Cancel connecting"
                    className="text-zinc-500 transition-colors hover:text-zinc-200"
                  >
                    <X size={13} />
                  </button>
                </span>
              </div>
            )}

            <p className="pointer-events-none absolute bottom-2 left-3 text-[11px] text-zinc-600">
              drag to orbit · scroll to zoom · hover a node for its text
            </p>
          </div>

          {/* ---- the rail: find · selection · legend ---------------------- */}
          <div className="w-full shrink-0 space-y-4 border-t hairline p-4 lg:w-72 lg:border-l lg:border-t-0">
            <div className="relative">
              <Search
                size={13}
                className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-zinc-500"
              />
              <input
                value={find}
                onChange={(e) => setFind(e.target.value)}
                placeholder="Find a memory…"
                aria-label="Find a node"
                className="field w-full pl-8 text-[13px]"
              />
            </div>
            {findMatches.length > 0 && (
              <ul className="max-h-44 space-y-0.5 overflow-y-auto">
                {findMatches.map((n) => {
                  const Icon = GROUP_ICON[n.group];
                  return (
                    <li key={n.id}>
                      <button
                        type="button"
                        onClick={() => pickNode(n)}
                        className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-[12.5px] text-zinc-300 transition-colors hover:bg-white/[0.06]"
                      >
                        <Icon
                          size={13}
                          className="shrink-0"
                          style={{ color: GROUP_3D[n.group].hex }}
                        />
                        <span className="min-w-0 truncate">{n.label}</span>
                        {linkFrom && linkFrom !== n.id && (
                          <span className="ml-auto shrink-0 text-[10px] uppercase tracking-wide text-accent-soft">
                            link
                          </span>
                        )}
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}

            {/* v1.355.0 integrate: a picked link, said in words, with the
                two-press Remove / Hide (no native dialog). */}
            {pickedLink && (
              <div data-testid="memory-link-picked" className="space-y-2 text-[12px] leading-relaxed text-zinc-400">
                <p>
                  {pickedLink.kind === "manual" ? "Your link" : "A similarity link"} between{" "}
                  <span className="text-zinc-200">{nodeLabel(pickedLink.a)}</span> and{" "}
                  <span className="text-zinc-200">{nodeLabel(pickedLink.b)}</span>.
                  {pickedLink.kind === "manual" ? "" : " Hiding it keeps it hidden until you link them again."}
                </p>
                <div className="flex flex-wrap items-center gap-2">
                  <ConfirmButton
                    onConfirm={unlinkPicked}
                    disabled={busy}
                    label={pickedLink.kind === "manual" ? "Remove link" : "Hide link"}
                    confirmLabel={pickedLink.kind === "manual" ? "Really remove?" : "Really hide?"}
                    title={
                      pickedLink.kind === "manual"
                        ? "Remove this link. The two memories stay."
                        : "Hide this similarity link. It stays hidden until you link them again."
                    }
                    className="px-2.5 py-1.5 text-[12px]"
                  />
                  <button
                    type="button"
                    onClick={() => setPickedLink(null)}
                    className="btn-ghost px-2.5 py-1.5 text-[12px]"
                  >
                    Keep it
                  </button>
                </div>
              </div>
            )}

            {selected ? (
              <div className="space-y-3 rounded-xl border border-white/[0.08] bg-white/[0.02] p-3">
                <div>
                  <span
                    className="text-[10px] font-semibold uppercase tracking-wide"
                    style={{ color: GROUP_3D[selected.group].hex }}
                  >
                    {GROUP_3D[selected.group].label}
                  </span>
                  <p className="mt-0.5 break-words text-[13px] font-medium text-zinc-100">
                    {selected.label}
                  </p>
                  {/* FULL contents, fetched on select — the graph snippet is
                      a 220-char teaser; this is the node. */}
                  {detailBusy ? (
                    <p className="mt-1 flex items-center gap-1.5 text-[12px] text-zinc-500">
                      <Loader2 size={12} className="animate-spin" /> Loading contents…
                    </p>
                  ) : (
                    <p className="mt-1 max-h-52 overflow-y-auto whitespace-pre-wrap text-[12px] leading-relaxed text-zinc-400">
                      {detail && !detail.partial && detail.text
                        ? detail.text
                        : selected.snippet}
                    </p>
                  )}
                  {detail?.partial && (
                    <p className="mt-1 text-[11px] text-zinc-600">
                      Preview only. The full note lives in the{" "}
                      <span className="text-zinc-400">{detail.meta.base}</span> base.
                    </p>
                  )}
                  {detail && !detail.partial && detail.meta.layer && (
                    <p className="mt-1 text-[11px] text-zinc-600">
                      layer {detail.meta.layer}
                      {detail.meta.scope ? ` · scope ${detail.meta.scope}` : ""}
                    </p>
                  )}
                </div>
                {neighbors.length > 0 && (
                  <div>
                    <p className="mb-1 text-[10px] font-semibold uppercase tracking-wide text-zinc-600">
                      Connected to
                    </p>
                    <ul className="max-h-28 space-y-0.5 overflow-y-auto">
                      {neighbors.map((nb) => (
                        <li key={nb.id}>
                          <button
                            type="button"
                            onClick={() => pickNode(nb.node)}
                            title={nb.kind === "manual" ? "Your link. Jump to it." : "Similar. Jump to it."}
                            className="flex w-full items-center gap-2 rounded-md px-1.5 py-1 text-left text-[12px] text-zinc-300 transition-colors hover:bg-white/[0.06]"
                          >
                            <span
                              className="h-1.5 w-1.5 shrink-0 rounded-full"
                              style={{
                                background:
                                  nb.kind === "manual" ? "#22d3ee" : "#526073",
                              }}
                            />
                            <span className="min-w-0 truncate">{nb.node.label}</span>
                          </button>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setLinkFrom(selected.id)}
                    disabled={busy || linkFrom === selected.id}
                    className="btn-ghost px-2.5 py-1.5 text-[12px]"
                  >
                    {busy && linkFrom ? (
                      <Loader2 size={13} className="animate-spin" />
                    ) : (
                      <Link2 size={13} />
                    )}
                    Connect…
                  </button>
                  {del.ok ? (
                    <ConfirmButton
                      onConfirm={deleteSelected}
                      disabled={busy}
                      label="Delete"
                      confirmLabel="Really delete?"
                      title="Delete this memory. The node and its links go with it."
                      className="px-2.5 py-1.5 text-[12px]"
                    />
                  ) : (
                    <p className="text-[11px] leading-snug text-zinc-500">
                      Lives in the{" "}
                      <span className="text-zinc-300">
                        {"base" in del ? del.base : "long-term"}
                      </span>{" "}
                      memory base; manage it there.
                    </p>
                  )}
                </div>
              </div>
            ) : (
              <p className="text-[12px] leading-relaxed text-zinc-500">
                Click a node to see its text and act on it, or search above to
                jump straight to one.
              </p>
            )}

            <div className="space-y-1.5 border-t hairline pt-3">
              {(Object.keys(GROUP_3D) as Array<keyof typeof GROUP_3D>).map((g) => (
                <div key={g} className="flex items-center gap-2 text-[12px] text-zinc-400">
                  <span
                    className="h-2 w-2 shrink-0 rounded-full"
                    style={{ background: GROUP_3D[g].hex }}
                  />
                  {GROUP_3D[g].label}
                  <span className="ml-auto tabular-nums text-zinc-600">{counts[g]}</span>
                </div>
              ))}
              <div className="flex items-center gap-2 pt-1 text-[12px] text-zinc-400">
                <span className="h-px w-4 shrink-0 bg-accent" />
                your links
                <span className="mx-1 h-px w-4 shrink-0 bg-zinc-600" />
                similar
              </div>
            </div>

            <div className="flex items-center justify-between border-t hairline pt-3">
              <p className="min-w-0 truncate text-[11px] text-zinc-600" title={dto?.note}>
                {dto?.embedder ? `similarity: ${dto.embedder}` : ""}
              </p>
              <button
                type="button"
                onClick={() => void load()}
                aria-label="Refresh the graph"
                title="Refresh"
                className="btn-ghost shrink-0 px-2 py-1"
              >
                <RefreshCw size={13} />
              </button>
            </div>

            {dto && error && <ErrorNote>{error}</ErrorNote>}
            {dto && offline && <OfflineHint />}
          </div>
        </div>
      </Card>
    </Reveal>
  );
}
