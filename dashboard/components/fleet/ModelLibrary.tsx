"use client";

/**
 * MODEL SERVERS › MODELS — the model library (next leaps 43-a, R1.7; idea 43,
 * in LM Studio's style). A tab on the Model servers page, never a page of its
 * own (G2).
 *
 * - The line on top says what THIS PC has, from what it read ("This PC has
 *   64 GB of memory and 412 GB free on the drive Ollama uses. 7 of the 13
 *   models below fit."). A server on another computer says that its room is
 *   not known and why, with "Pair it" for one at a plain address; nothing is
 *   guessed. A paired computer that lets this one see and manage its models
 *   (43-c) lists its servers on the server menu ("desk · Ollama"), and its
 *   line, rows and presses are that computer's own.
 * - Each row: name, what it is good at, download size, memory it needs, and
 *   its mark (Fits this PC (64 GB) / Tight / Too big / Fit not known).
 * - Download first reads the exact size and the free space after (one
 *   press), then Start download (the one main button while that row is
 *   open, G4); a download that would leave less than a tenth of the drive
 *   free is refused in words with no Start.
 * - Progress and Cancel come from the daemon's events while the tab is open;
 *   nothing on this PC is polled (G7). A download on another computer sends
 *   no event here, so the list is read every 3 s only while one runs there
 *   and this tab is open and showing (43-c).
 * - The search box asks Hugging Face ONLY for what you type there (D-43.1),
 *   and says so beside the box.
 * - Installed (43-b): each model the server has, loaded or not, with Load,
 *   Unload and Remove where its kind can (else one line says why). Load
 *   says the room the server gave it, which chat now plans for. Remove first
 *   shows its card ("This cannot be undone. You can download it again
 *   (5.2 GB).") and removes only from that card's own press.
 * - Try it (43-d): on an installed model whose server is in the model menu,
 *   pick a chat (the newest first) and its last five questions are asked of
 *   that model; the card below the row shows each answer beside the one the
 *   chat got. Nothing is changed; "Use this model" opens that chat with it
 *   picked. A server that is not in the model menu says so on the Installed
 *   card, with the one step that puts it there (and Open Connections when
 *   that step is on Connections), instead of hiding Try it with no reason.
 *
 * - Speech model for recordings (idea 33-c, D-33.2): the large speech model,
 *   one download from its publisher with no model server (SpeechModelCard).
 *
 * At 390 px every row stacks: its words first, then its marks, then its
 * press; nothing sits side by side that cannot wrap (G11).
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { Boxes, Download as DownloadIcon, HardDrive, Loader2, Search } from "lucide-react";
import { Badge, Card, Empty, ErrorNote, SkeletonRows } from "@/components/ui";
import { DownloadProgress } from "@/components/fleet/DownloadProgress";
import { ModelTryCard, type TryCardStart } from "@/components/fleet/ModelTryCard";
import { SpeechModelCard } from "@/components/fleet/SpeechModelCard";
import { readRecentChats, startTry, type ChatChoice } from "@/lib/modelTry";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useEvents } from "@/lib/useEvents";
import {
  CHANGE_EVENT_TYPES,
  DOWNLOAD_EVENT_TYPES,
  PAIR_IT,
  STEP_ON_CONNECTIONS,
  fitTone,
  foldDownload,
  loadModel,
  notInMenuWords,
  readDownloads,
  readLibrary,
  readRemoveCard,
  readSize,
  remoteRunning,
  removeModel,
  startDownload,
  unloadModel,
  useRemoteDownloadsPoll,
  type Download,
  type DownloadSize,
  type InstalledModel,
  type LibraryModel,
  type LibraryServer,
  type LibraryView,
  type RemoveCard,
} from "@/lib/modelLibrary";

/** Where the Ollama row (and the other model connections) live. */
const CONNECTIONS_HREF = "/connections";

/** The events the tab listens to: downloads, and a model loaded, unloaded or removed. */
const LIBRARY_EVENT_TYPES = [...DOWNLOAD_EVENT_TYPES, ...CHANGE_EVENT_TYPES];

/** How long the search box waits after the last key before it asks. */
export const SEARCH_WAIT_MS = 600;
/** Fewer letters than this ask nothing. */
export const SEARCH_MIN_CHARS = 2;

function errorWords(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function ModelRow({
  m,
  node,
  busyElsewhere,
  onStarted,
}: {
  m: LibraryModel;
  node: string;
  busyElsewhere: boolean;
  onStarted: (d: Download) => void;
}) {
  const [size, setSize] = useState<DownloadSize | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const nodeRef = useRef(node);
  nodeRef.current = node;
  const prevNodeRef = useRef(node);
  const genRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevNodeRef.current === node) return;
    prevNodeRef.current = node;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(false);
    setSize(null);
    setErr("");
  }, [node]);

  async function askSize() {
    if (busyRef.current) return;
    busyRef.current = true;
    const startedNode = nodeRef.current;
    const mine = genRef.current;
    setBusy(true);
    setErr("");
    try {
      const next = await readSize(startedNode, m.model);
      if (mountedRef.current && genRef.current === mine && nodeRef.current === startedNode) {
        setSize(next);
      }
    } catch (e) {
      if (mountedRef.current && genRef.current === mine && nodeRef.current === startedNode) {
        setErr(errorWords(e));
      }
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  async function start() {
    if (busyRef.current) return;
    busyRef.current = true;
    const startedNode = nodeRef.current;
    const mine = genRef.current;
    setBusy(true);
    setErr("");
    try {
      const d = await startDownload(startedNode, m.model);
      if (!mountedRef.current || genRef.current !== mine || nodeRef.current !== startedNode) return;
      setSize(null);
      if (d) onStarted(d);
    } catch (e) {
      if (mountedRef.current && genRef.current === mine && nodeRef.current === startedNode) {
        setErr(errorWords(e));
      }
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  return (
    <li data-testid={`library-row-${m.id}`} className="space-y-2 py-3 first:pt-0 last:pb-0">
      <div className="flex min-w-0 flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0 space-y-0.5">
          <p className="break-words text-[13px] font-medium text-zinc-100">{m.name}</p>
          {m.good_at && <p className="break-words text-xs leading-relaxed text-zinc-400">{m.good_at}</p>}
          <p className="break-words text-[11px] text-zinc-500">
            <span className="font-mono">{m.model}</span>
            {" · "}download {m.size_words}
            {" · "}memory {m.memory_words}
          </p>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          <Badge
            variant="calm"
            keepCase
            tone={fitTone(m.fit)}
            value={m.fit_words}
            data-testid={`library-fit-${m.id}`}
            data-status={m.fit}
          />
          {m.installed ? (
            <span data-testid={`library-installed-${m.id}`} className="text-[11px] text-zinc-500">
              Installed
            </span>
          ) : m.can_download && !size ? (
            <button
              type="button"
              data-testid={`library-download-${m.id}`}
              onClick={() => void askSize()}
              disabled={busy || busyElsewhere}
              title={busyElsewhere ? "This server is downloading another model. One at a time." : undefined}
              className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {busy ? <Loader2 size={12} className="animate-spin" aria-hidden /> : <DownloadIcon size={12} aria-hidden />}
              Download
            </button>
          ) : null}
        </div>
      </div>
      {size && (
        <div
          data-testid={`library-size-${m.id}`}
          className="space-y-2 rounded-lg border border-white/[0.06] bg-white/[0.02] p-3 text-xs text-zinc-300"
        >
          <p className="break-words">
            {size.name} from {size.source}:{" "}
            <span className="font-medium text-zinc-100">{size.size_words}</span>
            {size.size_from === "measured" ? " (measured just now)" : size.size_from === "about" ? " (the list's own size)" : ""}
            {" · "}
            {size.free_after_words}.
          </p>
          {size.refusal ? (
            <p data-testid={`library-refusal-${m.id}`} className="break-words text-tone-warn">
              {size.refusal}
            </p>
          ) : (
            <p className="break-words text-zinc-500">{size.partial_words.replace(/^Ollama keeps/, "If you cancel, Ollama keeps")}</p>
          )}
          <div className="flex flex-wrap items-center gap-2">
            {size.can_start && (
              <button
                type="button"
                data-testid={`library-start-${m.id}`}
                onClick={() => void start()}
                disabled={busy}
                className="btn-accent btn-sm inline-flex items-center gap-1.5"
              >
                {busy ? <Loader2 size={12} className="animate-spin" aria-hidden /> : <DownloadIcon size={12} aria-hidden />}
                Start download
              </button>
            )}
            <button
              type="button"
              data-testid={`library-not-now-${m.id}`}
              onClick={() => setSize(null)}
              className="rounded-md px-2 py-1 text-xs text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
            >
              Not now
            </button>
          </div>
        </div>
      )}
      {err && (
        <p role="alert" className="break-words text-xs text-tone-danger">
          {err}
        </p>
      )}
    </li>
  );
}

/** One installed model: its state, and Load / Unload / Remove where its
 *  server's kind can. Remove opens its card first; only that card's Remove
 *  removes it. At 390 px the words stack above the presses. What Remove
 *  says goes up to the Installed card (`onRemoved`): the removed model's row
 *  is gone once the list is read again, and its words with it. */
function InstalledRow({
  m,
  server,
  onChanged,
  onRemoved,
}: {
  m: InstalledModel;
  server: LibraryServer;
  onChanged: () => void;
  onRemoved: (words: string) => void;
}) {
  const node = server.id;
  const [busy, setBusy] = useState<"" | "load" | "unload" | "card" | "remove" | "chats" | "try">("");
  const [said, setSaid] = useState("");
  const [card, setCard] = useState<RemoveCard | null>(null);
  const [err, setErr] = useState("");
  // 43-d: Try it — the chats to pick from, the one picked, the try started.
  const [chats, setChats] = useState<ChatChoice[] | null>(null);
  const [chat, setChat] = useState("");
  const [trying, setTrying] = useState<TryCardStart | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  async function openTry() {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy("chats");
    setErr("");
    setSaid("");
    try {
      const list = await readRecentChats();
      if (!mountedRef.current) return;
      setChats(list);
      setChat(list[0]?.id ?? "");
    } catch (e) {
      if (mountedRef.current) setErr(errorWords(e));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy("");
    }
  }

  async function runTry() {
    if (busyRef.current || !chat) return;
    busyRef.current = true;
    setBusy("try");
    setErr("");
    try {
      const t = await startTry(chat, { node, model: m.id });
      if (!mountedRef.current) return;
      if (t) {
        setTrying({ id: t.id, thread_id: t.thread_id, name: t.name, server: t.server, choice: t.choice, total: t.total });
        setChats(null);
      }
    } catch (e) {
      if (mountedRef.current) setErr(errorWords(e));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy("");
    }
  }

  async function act(kind: "load" | "unload" | "card" | "remove") {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(kind);
    setErr("");
    setSaid("");
    try {
      if (kind === "card") {
        const nextCard = await readRemoveCard(node, m.id);
        if (mountedRef.current) setCard(nextCard);
        return;
      }
      const out =
        kind === "load" ? await loadModel(node, m.id) : kind === "unload" ? await unloadModel(node, m.id) : await removeModel(node, m.id);
      if (!mountedRef.current) return;
      setCard(null);
      if (kind === "remove") onRemoved(out.words);
      else setSaid(out.words);
      onChanged();
    } catch (e) {
      if (mountedRef.current) setErr(errorWords(e));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy("");
    }
  }

  const state =
    m.loaded === true
      ? `Loaded${m.room_words ? ` · ${m.room_words}` : ""}${m.memory_words ? ` · uses ${m.memory_words}` : ""}`
      : m.loaded === false
        ? "Not loaded"
        : "";
  const quiet =
    "inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 disabled:cursor-not-allowed disabled:opacity-50";
  return (
    <li data-testid={`installed-row-${m.id}`} className="space-y-2 py-3 first:pt-0 last:pb-0">
      <div className="flex min-w-0 flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0 space-y-0.5">
          <p className="break-words text-[13px] font-medium text-zinc-100">{m.name}</p>
          <p className="break-words text-[11px] text-zinc-500">
            <span className="font-mono">{m.id}</span>
            {m.size_words && ` · ${m.size_words}`}
          </p>
          {state && (
            <p data-testid={`installed-state-${m.id}`} className="break-words text-xs text-zinc-400">
              {state}
            </p>
          )}
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-1">
          {m.can_load && (
            <button type="button" data-testid={`installed-load-${m.id}`} onClick={() => void act("load")} disabled={!!busy} className={quiet}>
              {busy === "load" && <Loader2 size={12} className="animate-spin" aria-hidden />}
              Load
            </button>
          )}
          {m.can_unload && (
            <button type="button" data-testid={`installed-unload-${m.id}`} onClick={() => void act("unload")} disabled={!!busy} className={quiet}>
              {busy === "unload" && <Loader2 size={12} className="animate-spin" aria-hidden />}
              Unload
            </button>
          )}
          {m.can_remove && !card && (
            <button type="button" data-testid={`installed-remove-${m.id}`} onClick={() => void act("card")} disabled={!!busy} className={quiet}>
              {busy === "card" && <Loader2 size={12} className="animate-spin" aria-hidden />}
              Remove
            </button>
          )}
          {server.in_menu && !chats && (
            <button type="button" data-testid={`installed-try-${m.id}`} onClick={() => void openTry()} disabled={!!busy} className={quiet}>
              {busy === "chats" && <Loader2 size={12} className="animate-spin" aria-hidden />}
              Try it
            </button>
          )}
        </div>
      </div>
      {chats && (
        <div
          data-testid={`installed-try-pick-${m.id}`}
          className="space-y-2 rounded-lg border border-white/[0.06] bg-white/[0.02] p-3 text-xs text-zinc-300"
        >
          {chats.length === 0 ? (
            <p className="break-words">You have no chats yet. Ask something in Chat first, then try {m.name} on it.</p>
          ) : (
            <>
              <p className="break-words">
                Asks {m.name} the last five questions of a chat and shows each answer beside the one you got. Nothing
                is changed.
              </p>
              <label className="flex min-w-0 flex-col gap-1 sm:flex-row sm:items-center sm:gap-2">
                <span className="shrink-0 text-zinc-500">Chat</span>
                <select
                  data-testid={`installed-try-chat-${m.id}`}
                  value={chat}
                  onChange={(e) => setChat(e.target.value)}
                  className="min-w-0 rounded-md border border-white/10 bg-transparent px-2 py-1 text-xs text-zinc-200"
                >
                  {chats.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.title}
                    </option>
                  ))}
                </select>
              </label>
            </>
          )}
          <div className="flex flex-wrap items-center gap-2">
            {chats.length > 0 && (
              <button
                type="button"
                data-testid={`installed-try-start-${m.id}`}
                onClick={() => void runTry()}
                disabled={!!busy || !chat}
                className="btn-accent btn-sm inline-flex items-center gap-1.5"
              >
                {busy === "try" && <Loader2 size={12} className="animate-spin" aria-hidden />}
                Try it
              </button>
            )}
            <button
              type="button"
              data-testid={`installed-try-not-now-${m.id}`}
              onClick={() => setChats(null)}
              className="rounded-md px-2 py-1 text-xs text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
            >
              Not now
            </button>
          </div>
        </div>
      )}
      {trying && <ModelTryCard key={trying.id} start={trying} testId={`installed-try-card-${m.id}`} />}
      {card && (
        <div
          data-testid={`installed-remove-card-${m.id}`}
          className="space-y-2 rounded-lg border border-white/[0.06] bg-white/[0.02] p-3 text-xs text-zinc-300"
        >
          <p className="break-words">{card.words}</p>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              data-testid={`installed-remove-confirm-${m.id}`}
              onClick={() => void act("remove")}
              disabled={!!busy}
              className="btn-danger btn-sm inline-flex items-center gap-1.5"
            >
              {busy === "remove" && <Loader2 size={12} className="animate-spin" aria-hidden />}
              Remove
            </button>
            <button
              type="button"
              data-testid={`installed-remove-not-now-${m.id}`}
              onClick={() => setCard(null)}
              className="rounded-md px-2 py-1 text-xs text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
            >
              Not now
            </button>
          </div>
        </div>
      )}
      {said && (
        <p data-testid={`installed-said-${m.id}`} role="status" className="break-words text-xs text-zinc-400">
          {said}
        </p>
      )}
      {err && (
        <p role="alert" className="break-words text-xs text-tone-danger">
          {err}
        </p>
      )}
    </li>
  );
}

export function ModelLibrary() {
  const epoch = useDaemonEpoch();
  const [node, setNode] = useState("");
  const [view, setView] = useState<LibraryView | null>(null);
  const [loadErr, setLoadErr] = useState("");
  const [words, setWords] = useState("");
  const [found, setFound] = useState<LibraryView["search"] | null>(null);
  const [searching, setSearching] = useState(false);
  const [downloads, setDownloads] = useState<Download[]>([]);
  // What the last Remove said, kept on the Installed card (its row is gone).
  const [removed, setRemoved] = useState("");
  const asked = useRef(0);
  const mountedRef = useRef(true);
  const loadSeqRef = useRef(0);
  const downloadsSeqRef = useRef(0);
  const nodeRef = useRef(node);
  nodeRef.current = node;
  const viewRef = useRef<LibraryView | null>(view);
  viewRef.current = view;
  const loadErrRef = useRef(loadErr);
  loadErrRef.current = loadErr;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      loadSeqRef.current += 1;
      downloadsSeqRef.current += 1;
      asked.current += 1;
    };
  }, []);

  const load = useCallback(async (which: string) => {
    const seq = ++loadSeqRef.current;
    setLoadErr("");
    try {
      const next = await readLibrary(which);
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      setView(next);
    } catch (e) {
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      setLoadErr(errorWords(e));
    }
  }, []);

  const loadDownloads = useCallback(() => {
    const seq = ++downloadsSeqRef.current;
    readDownloads()
      .then((list) => {
        if (mountedRef.current && seq === downloadsSeqRef.current) setDownloads(list);
      })
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    void load(node);
  }, [load, node]);

  useEffect(() => {
    loadDownloads();
  }, [loadDownloads]);

  // C7-D6 / C10-D8: auto-recover when the daemon comes back or token updates.
  const seenEpochRef = useRef(epoch);
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (!viewRef.current || loadErrRef.current) {
      void load(nodeRef.current);
    }
    loadDownloads();
  }, [epoch, load, loadDownloads]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onTokenChanged = () => {
      if (!viewRef.current || loadErrRef.current) {
        void load(nodeRef.current);
      }
      loadDownloads();
    };
    window.addEventListener("ij-token-changed", onTokenChanged);
    return () => window.removeEventListener("ij-token-changed", onTokenChanged);
  }, [load, loadDownloads]);

  // Progress and the end, as the daemon says them (no polling).
  const { events } = useEvents(40, { types: LIBRARY_EVENT_TYPES });
  const lastSeen = useRef<string>("");
  useEffect(() => {
    if (!events.length) return;
    const fresh: typeof events = [];
    for (const e of events) {
      if (e.id === lastSeen.current) break;
      fresh.push(e);
    }
    if (!fresh.length) return;
    lastSeen.current = events[0].id ?? "";
    // Decided HERE, not inside the state updater: React may run an updater
    // later (at the next render), after this line has already read the flag.
    const ended = fresh.some((e) => e.type !== "model.download.progress");
    setDownloads((cur) => {
      let next = cur;
      for (const e of fresh.slice().reverse()) {
        if (e.type === "model.download.progress" || e.type === "model.download.ended") next = foldDownload(next, e.payload);
      }
      return next;
    });
    if (ended) void load(node);
  }, [events, load, node]);

  // 43-c: a download on another computer sends no event here: while one
  // runs there (and only then), the list is read again, paced, one read at
  // a time (a computer slow to answer never piles reads up), and not while
  // the window is hidden. When one ends, the library is read again.
  useRemoteDownloadsPoll(remoteRunning(downloads), (list) => {
    if (!mountedRef.current) return;
    setDownloads(list);
    if (!remoteRunning(list)) void load(nodeRef.current);
  });

  // The search box: Hugging Face only for typed words, after a pause, for
  // the server on show (its rows' Download goes there).
  const shownId = view?.server?.id ?? node;
  useEffect(() => {
    const q = words.trim();
    if (q.length < SEARCH_MIN_CHARS) {
      asked.current += 1;
      setFound(null);
      setSearching(false);
      return;
    }
    const mine = ++asked.current;
    setSearching(true);
    const t = setTimeout(() => {
      readLibrary(shownId, q)
        .then((v) => mountedRef.current && mine === asked.current && setFound(v.search))
        .catch((e) => mountedRef.current && mine === asked.current && setFound({ words: q, models: [], why: errorWords(e) }))
        .finally(() => mountedRef.current && mine === asked.current && setSearching(false));
    }, SEARCH_WAIT_MS);
    return () => clearTimeout(t);
  }, [words, shownId]);

  const server = view?.server ?? null;
  const running = useMemo(() => downloads.filter((d) => d.state === "downloading"), [downloads]);
  const recent = useMemo(() => downloads.filter((d) => d.state !== "downloading").slice(0, 3), [downloads]);
  const busyHere = !!server && running.some((d) => d.node_id === server.id);
  const started = useCallback((d: Download) => setDownloads((cur) => foldDownload(cur, d)), []);
  const changed = useCallback((d: Download) => setDownloads((cur) => foldDownload(cur, d)), []);

  if (loadErr && !view) {
    return (
      <Card title="Models" icon={<HardDrive size={15} />}>
        <ErrorNote>
          <span className="flex flex-wrap items-center justify-between gap-2">
            <span>{loadErr}</span>
            <button
              type="button"
              onClick={() => void load(node)}
              className="rounded-md border border-current/25 px-2.5 py-0.5 text-[12px] font-medium hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
            >
              Try again
            </button>
          </span>
        </ErrorNote>
      </Card>
    );
  }
  if (!view) {
    return (
      <Card title="Models" icon={<HardDrive size={15} />}>
        <SkeletonRows rows={5} />
      </Card>
    );
  }

  return (
    <div data-testid="model-library" className="space-y-4">
      <Card
        title="Models"
        icon={<HardDrive size={15} />}
        right={
          view.servers.length > 1 ? (
            <label className="flex min-w-0 items-center gap-2 text-xs text-zinc-500">
              <span className="shrink-0">Model server</span>
              <select
                data-testid="library-server"
                value={server?.id ?? ""}
                onChange={(e) => {
                  setRemoved("");
                  setNode(e.target.value);
                }}
                className="min-w-0 max-w-[12rem] rounded-md border border-white/10 bg-transparent px-2 py-1 text-xs text-zinc-200"
              >
                {view.servers.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.label}
                  </option>
                ))}
              </select>
            </label>
          ) : undefined
        }
      >
        <div className="space-y-3">
          {loadErr && (
            <ErrorNote>
              <span className="flex flex-wrap items-center justify-between gap-2">
                <span>{loadErr}</span>
                <button
                  type="button"
                  onClick={() => void load(node)}
                  className="rounded-md border border-current/25 px-2.5 py-0.5 text-[12px] font-medium hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
                >
                  Try again
                </button>
              </span>
            </ErrorNote>
          )}
          {view.error && <ErrorNote>{view.error}</ErrorNote>}
          <p data-testid="library-summary" className="break-words text-xs leading-relaxed text-zinc-400">
            {view.summary}
          </p>
          {server?.pair_it && (
            <Link
              href={server.pair_it}
              data-testid="library-pair-it"
              className="inline-block text-xs text-accent hover:underline"
            >
              {PAIR_IT}
            </Link>
          )}
          {server && !server.downloads && server.download_why && (
            <p data-testid="library-no-download" className="break-words text-xs leading-relaxed text-zinc-500">
              {server.download_why}
            </p>
          )}
          {(running.length > 0 || recent.length > 0) && (
            <div data-testid="library-downloads" className="space-y-3 border-t hairline pt-3">
              {[...running, ...recent].map((d) => (
                <DownloadProgress key={d.id} download={d} onChange={changed} testId={`library-download-row-${d.id}`} />
              ))}
            </div>
          )}
        </div>
      </Card>

      {server && (view.installed.length > 0 || server.actions.why || view.installed_why || removed) && (
        <Card title="Installed" icon={<Boxes size={15} />}>
          <div className="space-y-3">
            {server.actions.why && (
              <p data-testid="installed-why" className="break-words text-xs leading-relaxed text-zinc-500">
                {server.actions.why}
              </p>
            )}
            {/* 43-d: Try it is not on these rows: say why, and the one step
                that puts this server in the model menu (with its page). */}
            {!server.in_menu && view.installed.length > 0 && (
              <p data-testid="installed-not-in-menu" className="break-words text-xs leading-relaxed text-zinc-500">
                {notInMenuWords(server)}
                {STEP_ON_CONNECTIONS.test(server.menu_step) && (
                  <>
                    {" "}
                    <Link
                      data-testid="installed-not-in-menu-door"
                      href={CONNECTIONS_HREF}
                      className="text-zinc-300 underline decoration-white/20 underline-offset-2 hover:text-zinc-100"
                    >
                      Open Connections
                    </Link>
                  </>
                )}
              </p>
            )}
            {removed && (
              <p data-testid="installed-removed" role="status" className="break-words text-xs text-zinc-400">
                {removed}
              </p>
            )}
            {view.installed.length > 0 ? (
              <ul data-testid="installed-list" className="divide-y divide-white/[0.05]">
                {view.installed.map((m) => (
                  <InstalledRow
                    key={`${server.id}:${m.id}`}
                    m={m}
                    server={server}
                    onChanged={() => void load(node)}
                    onRemoved={setRemoved}
                  />
                ))}
              </ul>
            ) : (
              view.installed_why && (
                <p className="break-words text-xs text-zinc-500">
                  What {server.label} has installed could not be read ({view.installed_why}).
                </p>
              )
            )}
          </div>
        </Card>
      )}

      {view.servers.length === 0 && view.models.length === 0 ? (
        <Card title="The list" icon={<DownloadIcon size={15} />}>
          <Empty icon={<HardDrive size={26} />} title="No model server yet">
            {view.summary}
          </Empty>
        </Card>
      ) : (
        <>
          {/* With no model server yet the list is still shown, marked
              against this PC, so you can see what fits before installing
              one; there is nowhere to download to, so no search and no
              Download. */}
          {view.servers.length > 0 && (
            <Card title="Search Hugging Face" icon={<Search size={15} />}>
              <div className="space-y-2">
                <input
                  data-testid="library-search"
                  type="search"
                  value={words}
                  onChange={(e) => setWords(e.target.value)}
                  placeholder="Find more models, for example qwen coder"
                  maxLength={80}
                  className="w-full min-w-0 rounded-lg border border-white/10 bg-white/[0.02] px-3 py-2 text-sm text-zinc-200 placeholder:text-zinc-600"
                />
                <p className="text-[11px] leading-relaxed text-zinc-500">
                  Only the words you type here are sent to Hugging Face, and only after you type them.
                </p>
                {searching && (
                  <p className="flex items-center gap-1.5 text-[11px] text-zinc-500">
                    <Loader2 size={11} className="animate-spin" aria-hidden /> Searching…
                  </p>
                )}
                {found && !searching && (
                  found.models.length ? (
                    <ul data-testid="library-found" className="divide-y divide-white/[0.05]">
                      {found.models.map((m) => (
                        <ModelRow key={`${server?.id ?? "none"}:${m.id}`} m={m} node={server?.id ?? ""} busyElsewhere={busyHere} onStarted={started} />
                      ))}
                    </ul>
                  ) : (
                    <p data-testid="library-found-none" className="break-words text-xs text-zinc-500">
                      {found.why || `Hugging Face lists nothing for “${found.words}” that a model server here can run.`}
                    </p>
                  )
                )}
              </div>
            </Card>
          )}

          <Card title="The list" icon={<DownloadIcon size={15} />}>
            <ul data-testid="library-list" className="divide-y divide-white/[0.05]">
              {view.models.map((m) => (
                <ModelRow key={`${server?.id ?? "none"}:${m.id}`} m={m} node={server?.id ?? ""} busyElsewhere={busyHere} onStarted={started} />
              ))}
            </ul>
            {view.checked && (
              <p className="mt-3 text-[11px] text-zinc-600">
                This list ships with Iron Jarvis and was checked on {view.checked}. The size read just before a
                download is the one that counts.
              </p>
            )}
          </Card>
        </>
      )}

      {/* 33-c (D-33.2): the large speech model for recordings, which needs
          no model server. */}
      <SpeechModelCard />
    </div>
  );
}

export default ModelLibrary;
