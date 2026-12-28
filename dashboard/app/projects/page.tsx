"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  FolderKanban,
  Plus,
  Zap,
  ZapOff,
  ArchiveRestore,
  Folder,
  FolderOpen,
  ArrowRight,
  LayoutGrid,
  List,
  MessageSquare,
  Search,
  SearchX,
  X,
} from "lucide-react";
import { del, patch, post, ApiError } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import type { Project } from "@/lib/types";
import {
  Card,
  Badge,
  OfflineHint,
  Empty,
  SkeletonRows,
  ErrorNote,
  LoaderInline,
  ConfirmButton,
} from "@/components/ui";
import { PageHeader } from "@/components/PageHeader";
import { PageShell, Reveal } from "@/components/motion";
import { FilePickerModal } from "@/components/FilePickerModal";
import { timeAgo } from "@/lib/format";

/** POST /projects/{id}/activate & /projects/deactivate response. */
interface ActivateResult {
  active_project_id: string | null;
  name?: string;
}

function errText(err: unknown): string {
  return err instanceof ApiError ? err.message : String(err);
}

/* Small action-button styles (match the Templates "Use" pill + ghost rows). */
const BTN_PILL =
  "inline-flex items-center gap-1.5 rounded-lg border border-accent/30 bg-accent/[0.08] px-2.5 py-1 text-xs font-medium text-accent-soft transition-colors hover:bg-accent/[0.14] disabled:opacity-50";
const BTN_GHOST =
  "inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-2.5 py-1 text-xs font-medium text-zinc-400 transition-colors hover:border-white/20 hover:text-zinc-200 disabled:opacity-50";
/* v1.315.0: a card's lifecycle buttons (focus, Unarchive) — the ghost look at
   the same 28px floor (min-h-7) as the Archive/Delete ConfirmButtons beside
   them, so the quiet group reads as one even row with a usable hit target. */
const BTN_QUIET = `${BTN_GHOST} min-h-7`;

/**
 * Honest copy for the focus-project marker. "Active" is only a lightweight flag
 * that highlights one project around the app (e.g. the Overview) — it does NOT
 * auto-carry context into new work. You attach a project per surface yourself
 * (e.g. picking it in Chat). Keep every mention on this page consistent with this.
 */
const FOCUS_HINT =
  "Marks your current focus project — a marker only, used to highlight it around the app. It does NOT auto-carry context; you attach a project per surface (e.g. pick it in Chat).";

/** The glowing "Active" badge — the current focus marker (not a context spine). */
function ActiveBadge() {
  return (
    <span
      title={FOCUS_HINT}
      className="inline-flex items-center gap-1.5 rounded-full border border-accent/40 bg-accent/[0.12] px-2.5 py-0.5 text-[11px] font-medium text-accent-soft shadow-[0_0_14px_rgb(var(--accent-rgb)/0.35)]"
    >
      <span className="h-1.5 w-1.5 rounded-full bg-accent animate-pulse-glow shadow-[0_0_8px_2px_rgb(var(--accent-rgb)/0.55)]" />
      Active
    </span>
  );
}

/**
 * A lightweight project tile. The whole card is a link into the project's
 * workspace (`/projects/{id}`) via a stretched overlay; the lifecycle buttons
 * sit above it and act without navigating. All the heavy machinery — task
 * composer, board, activity hub, artifacts — now lives in that workspace route.
 */
function ProjectTile({
  project: p,
  onChanged,
}: {
  project: Project;
  onChanged: () => void;
}) {
  const archived = p.status === "archived";
  const sessions = p.session_count ?? 0;
  const knowledge = p.knowledge_count ?? 0;
  const knowledgeNoun = knowledge === 1 ? "knowledge item" : "knowledge items";

  /** Which action is in flight ("activate" | "status" | "delete" | null). */
  const [busy, setBusy] = useState<string | null>(null);
  const [cardError, setCardError] = useState<string | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  async function run(action: string, fn: () => Promise<unknown>): Promise<void> {
    if (busyRef.current || busy !== null) return;
    busyRef.current = true;
    setBusy(action);
    setCardError(null);
    try {
      await fn();
      if (mountedRef.current) onChanged();
    } catch (err) {
      if (mountedRef.current) setCardError(errText(err));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(null);
    }
  }

  const activate = () =>
    void run("activate", () =>
      post<ActivateResult>(`/projects/${encodeURIComponent(p.id)}/activate`),
    );
  const deactivate = () =>
    void run("activate", () => post<ActivateResult>("/projects/deactivate"));
  const setStatus = (status: "active" | "archived") =>
    void run("status", () =>
      patch<Project>(`/projects/${encodeURIComponent(p.id)}`, { status }),
    );

  return (
    <div
      className={`card-surface group relative flex flex-col gap-2 p-5 transition-all duration-300 hover:-translate-y-0.5 hover:shadow-card-hover ${
        archived ? "opacity-70" : ""
      }`}
    >
      {/* Stretched link — a click anywhere on the card opens the workspace. */}
      <Link
        href={`/projects/${encodeURIComponent(p.id)}`}
        aria-label={`Open ${p.name} workspace`}
        className="absolute inset-0 z-10 rounded-2xl focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/50"
      />

      {/* Info block sits above the link but passes clicks through to it.
          v1.315.0 (UX wave 3): the corner arrow and the inert "Chat · Tasks ·
          Board · Knowledge" strip are gone — the strip looked clickable but
          did nothing, printed "Chat" a second time, and the arrow was a third
          cue for the one action "Open workspace" already names. The counts it
          carried now sit on the meta line. */}
      <div className="pointer-events-none relative z-20 flex flex-col gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="min-w-0 truncate font-medium text-zinc-100">
            {p.name}
          </span>
          {p.active && <ActiveBadge />}
          {archived && <Badge value="archived" tone="slate" />}
        </div>

        {p.brief ? (
          <p className="line-clamp-2 text-sm text-zinc-400">{p.brief}</p>
        ) : (
          <p className="text-sm italic text-zinc-600">
            No brief yet — open the workspace to add one.
          </p>
        )}

        {p.root && (
          <div
            className={`flex items-center gap-1.5 text-[11px] ${
              p.root_exists === false ? "text-amber-300/90" : "text-zinc-500"
            }`}
            title={
              p.root_exists === false
                ? "This folder no longer exists on disk — file tasks will fail until you fix it"
                : p.root
            }
          >
            <Folder size={11} className="shrink-0" />
            <span className="truncate font-mono">{p.root}</span>
            {p.root_exists === false && (
              <span className="shrink-0 font-sans font-medium">· folder missing</span>
            )}
          </div>
        )}

        {/* What's inside, in words — the same "N sessions · N knowledge" the
            list view's row reads (knowledge only when there is some). */}
        <div className="text-[11px] text-zinc-500">
          {sessions} {sessions === 1 ? "session" : "sessions"}
          {knowledge > 0 && ` · ${knowledge} knowledge`} · created{" "}
          {timeAgo(p.created_at)}
        </div>
      </div>

      {/* Actions — v1.315.0: two groups instead of one row of equal-weight
          buttons. LEFT, the everyday moves: "Open workspace" (the card's ONLY
          accent-filled control — a visual of the stretched link, so a click on
          it falls through and it adds no second tab stop) and Chat. RIGHT,
          after ml-auto, the quiet lifecycle: focus, Archive/Unarchive and
          Delete — still one press away, Archive and Delete still two-press
          ConfirmButtons, now with a 28px hit target (min-h-7). The row
          re-enables pointer events per control so they act without
          navigating. */}
      <div className="pointer-events-none relative z-20 mt-2 flex flex-wrap items-center gap-x-1.5 gap-y-2">
        <div data-testid="project-card-primary" className="flex flex-wrap items-center gap-1.5">
          <span
            aria-hidden="true"
            className="inline-flex min-h-7 items-center gap-1.5 rounded-lg border border-accent/30 bg-accent/[0.12] px-2.5 py-1 text-xs font-medium text-accent-soft transition-colors group-hover:border-accent/50 group-hover:bg-accent/[0.18]"
          >
            Open workspace{" "}
            <ArrowRight size={12} className="transition-transform group-hover:translate-x-0.5" />
          </span>
          {!archived && (
            <Link
              href={`/chat?project=${encodeURIComponent(p.id)}`}
              title={`Chat inside "${p.name}" — the main chat scoped to this project`}
              className={`${BTN_GHOST} min-h-7 pointer-events-auto`}
            >
              <MessageSquare size={13} /> Chat
            </Link>
          )}
        </div>

        <div
          data-testid="project-card-secondary"
          className="ml-auto flex flex-wrap items-center gap-1.5"
        >
          {/* "Set as focus" / "Clear focus" (were "Make active" /
              "Deactivate"): the words say what it is — a focus MARKER, not a
              context spine (FOCUS_HINT). Ghost, never accent. */}
          {!archived &&
            (p.active ? (
              <button
                type="button"
                onClick={deactivate}
                disabled={busy !== null}
                title="Clear the focus marker on this project (a marker only — nothing auto-carries context)."
                className={`${BTN_QUIET} pointer-events-auto`}
              >
                {busy === "activate" ? (
                  <LoaderInline label="Clearing…" />
                ) : (
                  <>
                    <ZapOff size={13} /> Clear focus
                  </>
                )}
              </button>
            ) : (
              <button
                type="button"
                onClick={activate}
                disabled={busy !== null}
                title={`Set as your focus project. ${FOCUS_HINT}`}
                className={`${BTN_QUIET} pointer-events-auto`}
              >
                {busy === "activate" ? (
                  <LoaderInline label="Setting…" />
                ) : (
                  <>
                    <Zap size={13} /> Set as focus
                  </>
                )}
              </button>
            ))}

          {archived ? (
            <button
              type="button"
              onClick={() => setStatus("active")}
              disabled={busy !== null}
              className={`${BTN_QUIET} pointer-events-auto`}
            >
              {busy === "status" ? (
                <LoaderInline label="Restoring…" />
              ) : (
                <>
                  <ArchiveRestore size={13} /> Unarchive
                </>
              )}
            </button>
          ) : (
            <ConfirmButton
              className="pointer-events-auto min-h-7"
              disabled={busy !== null}
              onConfirm={() => setStatus("archived")}
              label="Archive"
              confirmLabel="Archive?"
              title={`Archive "${p.name}" — it stops appearing as a workspace but nothing is deleted`}
            />
          )}

          <ConfirmButton
            className="pointer-events-auto min-h-7"
            disabled={busy !== null}
            onConfirm={() =>
              run("delete", () => del(`/projects/${encodeURIComponent(p.id)}`))
            }
            label="Delete"
            confirmLabel={
              knowledge > 0 ? `Delete + ${knowledge} knowledge?` : "Delete from app?"
            }
            title={
              knowledge > 0
                ? `Permanently delete "${p.name}" and its ${knowledge} ${knowledgeNoun} from Iron Jarvis. Your files and folders on this computer are NOT touched.`
                : `Remove "${p.name}" from Iron Jarvis only — your files and folders on this computer are NOT touched`
            }
          />
        </div>
      </div>
      {cardError && (
        <div className="pointer-events-none relative z-20 mt-1">
          <div className="pointer-events-auto">
            <ErrorNote>{cardError}</ErrorNote>
          </div>
        </div>
      )}
    </div>
  );
}

/**
 * One row of the LIST view — a compact, scannable line per project. The row
 * itself opens the workspace (stretched link, same pattern as the tile); the
 * only inline action is Chat. Lifecycle (activate/archive/delete) lives on the
 * card view and in the workspace header — a list is for scanning and opening.
 */
function ProjectRow({ project: p }: { project: Project }) {
  const archived = p.status === "archived";
  const sessions = p.session_count ?? 0;
  const knowledge = p.knowledge_count ?? 0;
  return (
    <div
      className={`group relative flex items-center gap-3 border-b hairline px-4 py-3 transition-colors last:border-b-0 hover:bg-white/[0.03] ${
        archived ? "opacity-60" : ""
      }`}
    >
      <Link
        href={`/projects/${encodeURIComponent(p.id)}`}
        aria-label={`Open ${p.name} workspace`}
        className="absolute inset-0 z-10 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/50"
      />
      <FolderKanban size={15} className="shrink-0 text-zinc-500" />
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate text-sm font-medium text-zinc-100">{p.name}</span>
          {p.active && <ActiveBadge />}
          {archived && <Badge value="archived" tone="slate" />}
        </div>
        {p.brief && <p className="truncate text-xs text-zinc-500">{p.brief}</p>}
      </div>
      {p.root && (
        <span
          title={
            p.root_exists === false
              ? "This folder no longer exists on disk — file tasks will fail until you fix it"
              : p.root
          }
          className={`hidden max-w-[16rem] shrink-0 truncate font-mono text-[11px] md:block ${
            p.root_exists === false ? "text-amber-300/90" : "text-zinc-600"
          }`}
        >
          {p.root}
          {p.root_exists === false && (
            <span className="font-sans font-medium"> · missing</span>
          )}
        </span>
      )}
      <span className="hidden shrink-0 text-[11px] tabular-nums text-zinc-500 sm:block">
        {sessions} {sessions === 1 ? "session" : "sessions"}
        {knowledge > 0 && ` · ${knowledge} knowledge`}
      </span>
      <span className="hidden shrink-0 text-[11px] text-zinc-600 sm:block">
        {timeAgo(p.created_at)}
      </span>
      {!archived && (
        <Link
          href={`/chat?project=${encodeURIComponent(p.id)}`}
          title={`Chat inside "${p.name}" — the main chat scoped to this project`}
          aria-label={`Chat inside ${p.name}`}
          className="relative z-20 grid h-7 w-7 shrink-0 place-items-center rounded-lg text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-accent-soft"
        >
          <MessageSquare size={14} />
        </Link>
      )}
      <ArrowRight
        size={14}
        className="shrink-0 text-zinc-600 transition-all group-hover:translate-x-0.5 group-hover:text-accent-soft"
      />
    </div>
  );
}

// localStorage key for the cards/list preference.
const VIEW_KEY = "ij.projects.view";

export default function ProjectsPage() {
  const router = useRouter();
  const { data, error, loading, reload } = useApi<{ projects: Project[] }>(
    "/projects",
  );
  const offline = error && error.status === 0;

  /* --- Filter + sort + view ------------------------------------------------ */
  const [filter, setFilter] = useState("");
  const [hideArchived, setHideArchived] = useState(false);
  // Cards (rich tiles w/ lifecycle actions) vs list (compact scannable rows).
  // Seeded to cards for a stable SSR render, hydrated from localStorage.
  const [view, setView] = useState<"cards" | "list">("cards");
  useEffect(() => {
    try {
      if (window.localStorage.getItem(VIEW_KEY) === "list") setView("list");
    } catch {
      /* stay on cards */
    }
  }, []);
  function chooseView(v: "cards" | "list") {
    setView(v);
    try {
      window.localStorage.setItem(VIEW_KEY, v);
    } catch {
      /* ignore */
    }
  }

  // The creation form is COLLAPSED behind the "+" until asked for — but with
  // zero projects it auto-opens (an empty page with a bare + helps nobody).
  const [creatorOpen, setCreatorOpen] = useState(false);

  const totalCount = data?.projects?.length ?? 0;
  const loaded = Boolean(data);
  useEffect(() => {
    if (loaded && totalCount === 0) setCreatorOpen(true);
  }, [loaded, totalCount]);

  // Filter by name (case-insensitive) + optional archived toggle, THEN sort:
  // active first, archived last, newest first within each group. Memoized so it
  // only recomputes when the data or the filters change — not on every render.
  const projects = useMemo(() => {
    const q = filter.trim().toLowerCase();
    return (data?.projects ?? [])
      .filter((p) => (q ? p.name.toLowerCase().includes(q) : true))
      .filter((p) => (hideArchived ? p.status !== "archived" : true))
      .sort((a, b) => {
        if (!!a.active !== !!b.active) return a.active ? -1 : 1;
        const aArch = a.status === "archived" ? 1 : 0;
        const bArch = b.status === "archived" ? 1 : 0;
        if (aArch !== bArch) return aArch - bArch;
        return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
      });
  }, [data?.projects, filter, hideArchived]);

  /* --- New project form ---------------------------------------------------- */
  const [name, setName] = useState("");
  const [brief, setBrief] = useState("");
  const [root, setRoot] = useState("");
  const [rootPickerOpen, setRootPickerOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const submitBusyRef = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (submitBusyRef.current || busy || !name.trim()) return;
    submitBusyRef.current = true;
    setBusy(true);
    setFormError(null);
    const body: Record<string, string> = { name: name.trim() };
    if (brief.trim()) body.brief = brief.trim();
    if (root.trim()) body.root = root.trim();
    try {
      const created = await post<Project>("/projects", body);
      if (!mountedRef.current) return;
      // Land the user straight in the new project's workspace.
      router.push(`/projects/${encodeURIComponent(created.id)}`);
    } catch (err) {
      submitBusyRef.current = false;
      if (mountedRef.current) {
        setFormError(errText(err));
        setBusy(false); // keep the form usable on failure (success navigates away)
      }
    }
  }

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="Projects"
          subtitle="Open a project to its workspace — chat, run tasks, track work on a board, and add knowledge, all grounded in that project."
        />
      </Reveal>
      {offline && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}

      <Reveal>
        <div className="space-y-4">
          {/* Toolbar: + (create) · search · archived toggle · view switch. */}
          {loaded && totalCount > 0 && (
            <div className="flex flex-wrap items-center gap-2.5">
              <button
                type="button"
                onClick={() => setCreatorOpen((v) => !v)}
                aria-pressed={creatorOpen}
                aria-label={creatorOpen ? "Close new project" : "New project"}
                title={creatorOpen ? "Close" : "New project"}
                className={`grid h-9 w-9 shrink-0 place-items-center rounded-xl border transition-all ${
                  creatorOpen
                    ? "border-accent/40 bg-accent/[0.14] text-accent-soft"
                    : "border-accent/30 bg-accent/[0.08] text-accent-soft hover:bg-accent/[0.14] hover:shadow-[0_0_12px_rgb(var(--accent-rgb)/0.25)]"
                }`}
              >
                <Plus
                  size={17}
                  className={`transition-transform ${creatorOpen ? "rotate-45" : ""}`}
                />
              </button>
              {/* v1.313.0: `isolate` + `z-[1]`: the .field input has a backdrop blur,
                  which painted over the magnifier and left an empty gap. And a
                  12rem floor, so on a phone the filter keeps a readable width
                  and the other controls wrap to the next line instead.
                  v1.315.0: below sm the filter takes a whole line of its own,
                  under the buttons (order-last + basis-full). At 390 the floor
                  alone still left it ~196px, squeezed beside the +; sm+ it
                  sits inline and grows, as before. */}
              <div className="relative isolate order-last min-w-[12rem] flex-1 basis-full sm:order-none sm:basis-auto">
                <Search
                  size={14}
                  className="pointer-events-none absolute left-3 top-1/2 z-[1] -translate-y-1/2 text-zinc-500"
                />
                <input
                  value={filter}
                  onChange={(e) => setFilter(e.target.value)}
                  placeholder="Filter projects by name…"
                  aria-label="Filter projects by name"
                  className="field pl-9"
                />
              </div>
              <button
                type="button"
                onClick={() => setHideArchived((v) => !v)}
                aria-pressed={hideArchived}
                title={
                  hideArchived
                    ? "Show archived projects too"
                    : "Hide archived projects from this list"
                }
                className={hideArchived ? BTN_PILL : BTN_GHOST}
              >
                <ArchiveRestore size={13} /> Hide archived
              </button>
              {/* Cards / list switch — a matter of taste, so it's remembered. */}
              <div className="flex shrink-0 items-center rounded-lg border border-white/10 p-0.5">
                <button
                  type="button"
                  onClick={() => chooseView("cards")}
                  aria-pressed={view === "cards"}
                  aria-label="Card view"
                  title="Card view"
                  className={`grid h-7 w-7 place-items-center rounded-md transition-colors ${
                    view === "cards"
                      ? "bg-accent/[0.14] text-accent-soft"
                      : "text-zinc-500 hover:text-zinc-200"
                  }`}
                >
                  <LayoutGrid size={14} />
                </button>
                <button
                  type="button"
                  onClick={() => chooseView("list")}
                  aria-pressed={view === "list"}
                  aria-label="List view"
                  title="List view"
                  className={`grid h-7 w-7 place-items-center rounded-md transition-colors ${
                    view === "list"
                      ? "bg-accent/[0.14] text-accent-soft"
                      : "text-zinc-500 hover:text-zinc-200"
                  }`}
                >
                  <List size={14} />
                </button>
              </div>
              <span className="shrink-0 text-[11px] tabular-nums text-zinc-500">
                {projects.length === totalCount
                  ? `${totalCount} ${totalCount === 1 ? "project" : "projects"}`
                  : `${projects.length} of ${totalCount}`}
              </span>
            </div>
          )}

          {/* New-project box — collapsed behind the + (auto-open when empty). */}
          {creatorOpen && (
            <Card
              title="New project"
              icon={<Plus size={15} />}
              right={
                totalCount > 0 ? (
                  <button
                    type="button"
                    onClick={() => setCreatorOpen(false)}
                    aria-label="Close new project"
                    title="Close"
                    className="grid h-7 w-7 place-items-center rounded-lg text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
                  >
                    <X size={15} />
                  </button>
                ) : undefined
              }
            >
              {/* v1.314.0 (UX wave 2): a fresh page was a bare form — nothing
                  said what a project IS. While there are none, a short
                  explainer sits beside the form (stacked below md). Every
                  line is checked against the code: the brief and recent work
                  ride into chats (chat_turn) and tasks (runtime
                  _project_context) TAGGED to the project; a chat in the
                  project works in its folder. */}
              <div
                className={
                  loaded && totalCount === 0
                    ? "grid gap-6 md:grid-cols-[minmax(0,36rem)_1fr]"
                    : undefined
                }
              >
              <form onSubmit={submit} className="max-w-xl space-y-3.5">
                <div>
                  <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Name
                  </label>
                  <input
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="Q3 tax season"
                    aria-label="Project name"
                    className="field"
                  />
                </div>

                <div>
                  <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Brief <span className="text-zinc-600">(optional)</span>
                  </label>
                  <textarea
                    value={brief}
                    onChange={(e) => setBrief(e.target.value)}
                    placeholder="Goal + key facts the AI should always know…"
                    rows={4}
                    aria-label="Project brief"
                    className="field resize-y"
                  />
                </div>

                <div>
                  <label className="mb-1.5 flex items-center gap-1.5 text-[12px] font-medium text-zinc-400">
                    <Folder size={12} /> Folder root{" "}
                    <span className="text-zinc-600">(optional)</span>
                  </label>
                  <div className="flex items-stretch gap-2">
                    <input
                      value={root}
                      onChange={(e) => setRoot(e.target.value)}
                      placeholder="C:\Users\me\Projects\q3-taxes"
                      aria-label="Project folder root"
                      className="field min-w-0 flex-1 font-mono text-sm"
                    />
                    <button
                      type="button"
                      onClick={() => setRootPickerOpen(true)}
                      title="Browse folders on this machine"
                      aria-label="Browse for a project folder"
                      className="btn-ghost shrink-0"
                    >
                      <FolderOpen size={14} /> Browse…
                    </button>
                  </div>
                  <FilePickerModal
                    open={rootPickerOpen}
                    onClose={() => setRootPickerOpen(false)}
                    onPick={(path: string) => {
                      setRoot(path);
                      setRootPickerOpen(false);
                    }}
                    pickFolders
                    title="Choose the project folder"
                  />
                </div>

                <button
                  type="submit"
                  disabled={busy || !name.trim()}
                  className="btn-accent w-full"
                >
                  {busy ? (
                    <LoaderInline label="Creating…" />
                  ) : (
                    <>
                      <Plus size={14} /> Create project
                    </>
                  )}
                </button>
                {formError && <ErrorNote>{formError}</ErrorNote>}
              </form>
              {loaded && totalCount === 0 && (
                <aside
                  data-testid="projects-explainer"
                  className="space-y-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-4 text-sm text-zinc-400"
                >
                  <div className="text-sm font-medium text-zinc-200">
                    A project keeps one piece of work together
                  </div>
                  <ul className="space-y-2">
                    <li className="flex gap-2">
                      <span aria-hidden className="text-zinc-600">•</span>
                      <span>
                        Its <span className="text-zinc-200">brief</span> — the goal and the key facts — is
                        handed to every chat and task you run in this project, along with what was done
                        in it recently.
                      </span>
                    </li>
                    <li className="flex gap-2">
                      <span aria-hidden className="text-zinc-600">•</span>
                      <span>
                        Its <span className="text-zinc-200">folder</span> tells agents where the project&apos;s
                        files live, and a chat in the project works there.
                      </span>
                    </li>
                    <li className="flex gap-2">
                      <span aria-hidden className="text-zinc-600">•</span>
                      <span>Its chats, tasks, board and knowledge stay together under it.</span>
                    </li>
                  </ul>
                  <p className="text-xs text-zinc-500">
                    For example: &ldquo;Year-end close&rdquo;, with the folder where that work lives.
                  </p>
                </aside>
              )}
              </div>
            </Card>
          )}

          {loading && !data ? (
            <SkeletonRows rows={4} />
          ) : offline && !data ? (
            // Offline is NOT "no projects" — don't tell a user with projects
            // that they have none just because the daemon is unreachable.
            <Card>
              <OfflineHint />
            </Card>
          ) : error && !offline ? (
            <Card>
              <LoadFailedLine thing="Your projects" error={error} onRetry={reload} />
            </Card>
          ) : totalCount === 0 ? null : projects.length === 0 ? (
            <Card>
              <Empty icon={<SearchX size={24} />}>
                {filter.trim()
                  ? `No projects match “${filter.trim()}”.`
                  : "No projects match the current filters."}
              </Empty>
            </Card>
          ) : view === "list" ? (
            <Card pad={false} className="overflow-hidden">
              {projects.map((p) => (
                <ProjectRow key={p.id} project={p} />
              ))}
            </Card>
          ) : (
            <div className="grid gap-4 md:grid-cols-2 2xl:grid-cols-3">
              {projects.map((p) => (
                <ProjectTile key={p.id} project={p} onChanged={reload} />
              ))}
            </div>
          )}
        </div>
      </Reveal>
    </PageShell>
  );
}
