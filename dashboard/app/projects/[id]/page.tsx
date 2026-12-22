"use client";

// The per-project WORKSPACE — a focused, Claude-Projects-style page. Layout:
//   header (editable name + model default + folder + activate)
//   → collapsible custom instructions + editable brief
//   → tab bar (Chat · Tasks · Board · Activity)
//   → on Chat/Tasks a Knowledge right-rail sits beside the content (knowledge
//     grounds every chat + task); Board/Activity get the full width.
// The Board tab is the ONLY thing that polls /sessions, and only while active.

import dynamic from "next/dynamic";
import { Suspense, use, useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  AlertTriangle,
  Archive,
  ArchiveRestore,
  ArrowLeft,
  ArrowUp,
  Bot,
  Check,
  ChevronDown,
  Database,
  ChevronRight,
  Cpu,
  Folder,
  FolderOpen,
  History,
  Images,
  MessageSquare,
  Music,
  Pencil,
  Play,
  RotateCw,
  Sparkles,
  SquareKanban,
  Trash2,
  Users,
  Zap,
  ZapOff,
  X,
} from "lucide-react";
import { useApi, usePolledApi } from "@/lib/useApi";
import { useModels } from "@/lib/useModels";
import { useDocumentVisible } from "@/lib/useDocumentVisible";
import { patch, post, del, ApiError, API_BASE, ijToken } from "@/lib/api";
import { useReviews } from "@/lib/useReviews";
import { ProjectTasks } from "@/components/project/ProjectTasks";
import { ProjectApprovals } from "@/components/project/ProjectSurfaces";
import { LoadFailedLine } from "@/components/LoadFailedLine";

const KanbanBoard = dynamic(
  () => import("@/components/kanban/KanbanBoard").then((m) => ({ default: m.KanbanBoard })),
  { ssr: false, loading: () => <SkeletonRows rows={3} /> },
);
const CodingBoard = dynamic(
  () => import("@/components/kanban/CodingBoard").then((m) => ({ default: m.CodingBoard })),
  { ssr: false, loading: () => <SkeletonRows rows={3} /> },
);
const KnowledgePanel = dynamic(
  () => import("@/components/project/KnowledgePanel").then((m) => ({ default: m.KnowledgePanel })),
  { ssr: false },
);
const FilePickerModal = dynamic(
  () => import("@/components/FilePickerModal").then((m) => ({ default: m.FilePickerModal })),
  { ssr: false },
);
import { ConfirmButton } from "@/components/ui";
import { ProjectBrainSelect } from "@/components/project/ProjectBrainSelect";
import type { ModelOption, Project, SessionView } from "@/lib/types";
import {
  Card,
  Badge,
  OfflineHint,
  Empty,
  ErrorNote,
  LoaderInline,
  SkeletonRows,
} from "@/components/ui";
import { PageShell, Reveal } from "@/components/motion";
import { timeAgo } from "@/lib/format";
import { missionPath } from "@/lib/mission";
import { sessionHref } from "@/lib/missionLinks";
import { ProjectCodingSessions } from "@/components/projects/ProjectCodingSessions";
// v1.499.0 (leap 3, Phase 3): "Client: Hartleys" when the folder is a client's.
import { ClientOfFolder } from "@/components/clients/ClientPage";
// Next leaps 04-c: the Activity tab shows the open items of the project's folder.
import { ProjectOpenItems } from "@/components/work/WhereThingsStand";
import { modelPickTitle, modelPickWords } from "@/lib/onboarding";

/** GET /projects/{id} → the project (plus workspace fields) and recent sessions. */
interface ProjectWorkspace extends Project {
  instructions?: string;
  default_provider?: string;
  default_model?: string;
  /** JSON array of LTM source names; "" or "[]" = every base. */
  memory_sources?: string;
  /** v1.406.0: "" follows the app's profile, "off" none here, else an id. */
  brain_profile?: string;
}
interface ProjectDetail {
  project: ProjectWorkspace;
  sessions: SessionView[];
  /** v1.414.0: the project's coding sessions from both Code views (raw;
   *  lib/codingSessions decodeCodingSessions). Absent from an older daemon. */
  coding_sessions?: unknown;
}

// Chat is no longer a tab: project conversations live in the main /chat
// surface (full streaming, tool cards, voice) with this project selected in
// its panel — the header's "Open in Chat" button (and a ?tab=chat redirect
// for old links) leads there. The hub keeps the management surfaces.
type TabId = "tasks" | "board" | "media" | "activity";
const TABS: { id: TabId; label: string; icon: ReactNode }[] = [
  { id: "tasks", label: "Tasks", icon: <Bot size={14} /> },
  { id: "board", label: "Board", icon: <SquareKanban size={14} /> },
  { id: "media", label: "Media", icon: <Images size={14} /> },
  { id: "activity", label: "Activity", icon: <History size={14} /> },
];

/** Inline scoped Project Chat composer + recent chats in this project
 *  (Claude-Projects-style unified workspace: start chatting right on the
 *  project page or resume any project conversation in one click). */
function ProjectChatStarter({
  projectId,
  projectName,
  archived,
}: {
  projectId: string;
  projectName: string;
  archived: boolean;
}) {
  const router = useRouter();
  const [draft, setDraft] = useState("");
  const threadsApi = useApi<{
    threads?: { id: string; title?: string; updated_at?: string | null; message_count?: number }[];
  }>(`/chat/threads?project_id=${encodeURIComponent(projectId)}&limit=6`);
  const threads = Array.isArray(threadsApi.data?.threads) ? threadsApi.data!.threads : [];

  function submit() {
    const q = draft.trim();
    if (!q || archived) return;
    router.push(`/chat?project=${encodeURIComponent(projectId)}&ask=${encodeURIComponent(q)}`);
  }

  return (
    <div className="mb-5 space-y-3" data-testid="project-chat-starter">
      {!archived && (
        <div
          data-testid="project-inline-composer"
          className="rounded-2xl border border-white/10 bg-ink-900/70 p-3 shadow-sm transition-colors focus-within:border-accent/40"
        >
          <textarea
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                submit();
              }
            }}
            rows={2}
            aria-label={`Start a new chat in ${projectName}`}
            placeholder={`Start a new chat in ${projectName}…`}
            className="w-full resize-none bg-transparent text-sm text-zinc-100 placeholder:text-zinc-500 focus:outline-none"
          />
          <div className="mt-2 flex items-center justify-between gap-2 border-t border-white/[0.06] pt-2">
            <span className="text-[11px] text-zinc-500">
              Grounded in this project&apos;s instructions, folder &amp; knowledge
            </span>
            <button
              type="button"
              data-testid="project-inline-send"
              onClick={submit}
              disabled={!draft.trim()}
              aria-label={`Send message in ${projectName}`}
              className="inline-flex h-7 items-center gap-1 rounded-lg bg-accent px-2.5 text-xs font-semibold text-ink-950 transition-colors hover:bg-accent-soft disabled:cursor-not-allowed disabled:opacity-40"
            >
              <ArrowUp size={13} aria-hidden />
              Chat
            </button>
          </div>
        </div>
      )}

      {threads.length > 0 && (
        <div data-testid="project-recent-chats" className="space-y-1.5">
          <div className="flex items-center justify-between px-0.5 text-[12px] font-medium text-zinc-400">
            <span className="inline-flex items-center gap-1.5">
              <MessageSquare size={12} aria-hidden className="text-accent-soft/80" />
              Project chats
            </span>
            <Link
              href={`/chat?project=${encodeURIComponent(projectId)}`}
              className="text-[11px] text-zinc-500 transition-colors hover:text-accent-soft"
            >
              Open full chat →
            </Link>
          </div>
          <ul className="divide-y divide-white/[0.05] overflow-hidden rounded-xl border border-white/[0.06] bg-white/[0.015]">
            {threads.map((t) => (
              <li key={t.id}>
                <Link
                  href={`/chat?thread=${encodeURIComponent(t.id)}`}
                  className="flex items-center justify-between gap-3 px-3 py-2 text-[13px] text-zinc-200 transition-colors hover:bg-white/[0.04]"
                >
                  <span className="min-w-0 truncate">{(t.title ?? "").trim() || "(untitled chat)"}</span>
                  {t.updated_at && (
                    <span className="shrink-0 text-[11px] text-zinc-500">{timeAgo(t.updated_at)}</span>
                  )}
                </Link>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/** One media artifact from GET /creative/items?project_id=…. */
interface ProjectMediaItem {
  name: string;
  media: "image" | "video" | "audio" | null;
  filename: string;
  url: string;
  created_at: string | null;
}

/** Media tags can't send the Authorization header — the token rides as ?token=. */
function mediaSrc(url: string): string {
  const t = ijToken();
  const sep = url.includes("?") ? "&" : "?";
  return `${API_BASE}${url}${t ? `${sep}token=${encodeURIComponent(t)}` : ""}`;
}

/** The project's CREATIONS — every generation tagged to this project (studio,
 *  pixio, task outputs) via the artifact spine. Ties Creative into the workspace. */
function ProjectMedia({ projectId }: { projectId: string }) {
  const { data, loading, error, reload } = useApi<{ items: ProjectMediaItem[] }>(
    `/creative/items?project_id=${encodeURIComponent(projectId)}&limit=200`,
  );
  const items = data?.items ?? [];
  return (
    <Card title={items.length ? `Media · ${items.length}` : "Media"} icon={<Images size={15} />}>
      {loading && !data ? (
        <SkeletonRows rows={3} />
      ) : error && error.status === 0 ? (
        // v1.354.0 (G59): the user's words, never "the daemon".
        <LoadFailedLine thing="Media" error={error} />
      ) : !data ? (
        // The same unknown-guard the Board and Activity carry, and for the same
        // reason: `items` is `data?.items ?? []`, so a 500/404 fell straight
        // past the loading branch and the status-0 branch into "No media in
        // this project yet" — a claim about the PROJECT made from a failed
        // request. No response in hand means UNKNOWN, never "you have nothing".
        // The error is named only when there IS one; otherwise this is still
        // honestly loading-shaped.
        error ? (
          <LoadFailedLine thing="Media" error={error} onRetry={reload} />
        ) : (
          <SkeletonRows rows={3} />
        )
      ) : items.length === 0 ? (
        <Empty icon={<Images size={22} />}>
          No media in this project yet — generate something in Creative (or run a media task) while
          this project is active, and it lands here.
        </Empty>
      ) : (
        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 md:grid-cols-4">
          {items.map((m) => (
            <Link
              key={m.name}
              href="/creative"
              title={m.filename}
              className="group block overflow-hidden rounded-lg border border-white/10 transition-colors hover:border-accent/40"
            >
              {m.media === "image" ? (
                // eslint-disable-next-line @next/next/no-img-element
                <img
                  src={mediaSrc(m.url)}
                  alt={m.filename}
                  className="aspect-square w-full object-cover"
                />
              ) : (
                <div className="flex aspect-square w-full items-center justify-center bg-white/[0.06] text-zinc-400">
                  {m.media === "video" ? <Play size={20} /> : <Music size={18} />}
                </div>
              )}
              <div className="truncate px-1.5 py-1 text-[10px] text-zinc-500" title={m.filename}>
                {m.filename}
              </div>
            </Link>
          ))}
        </div>
      )}
    </Card>
  );
}

const BTN_PILL =
  "inline-flex items-center gap-1.5 rounded-lg border border-accent/30 bg-accent/[0.08] px-2.5 py-1 text-xs font-medium text-accent-soft transition-colors hover:bg-accent/[0.14] disabled:opacity-50";
const BTN_GHOST =
  "inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-2.5 py-1 text-xs font-medium text-zinc-400 transition-colors hover:border-white/20 hover:text-zinc-200 disabled:opacity-50";

function errText(err: unknown): string {
  return err instanceof ApiError ? err.message : String(err);
}

function splitChoice(choice: string): { provider?: string; model?: string } {
  const i = choice.indexOf("::");
  if (i === -1) return {};
  const provider = choice.slice(0, i);
  const model = choice.slice(i + 2);
  return provider && model ? { provider, model } : {};
}

/** The glowing "Active" badge — the focus marker for the project you're working
 *  on. It doesn't auto-inject context everywhere; each surface attaches this
 *  project's context itself (e.g. chats and tasks here run grounded in it). */
function ActiveBadge() {
  return (
    <span
      title="Your current focus. Context is attached per surface — e.g. chats and tasks here run grounded in this project."
      className="inline-flex items-center gap-1.5 rounded-full border border-accent/40 bg-accent/[0.12] px-2.5 py-0.5 text-[11px] font-medium text-accent-soft shadow-[0_0_14px_rgb(var(--accent-rgb)/0.35)]"
    >
      <span className="h-1.5 w-1.5 rounded-full bg-accent animate-pulse-glow shadow-[0_0_8px_2px_rgb(var(--accent-rgb)/0.55)]" />
      Active
    </span>
  );
}

/** The project's Board tab: its coding cards (24-b: the coding work in the
 * project's folders, said only when there is some) above its agent runs. */
function ProjectBoard({ projectId }: { projectId: string }) {
  return (
    <div className="space-y-4">
      <CodingBoard projectId={projectId} embedded />
      <ProjectRunsBoard projectId={projectId} />
    </div>
  );
}

/** The per-project Kanban — mounted ONLY while the Board tab is active, so a
 * hidden tab never 4s-polls /sessions. */
function ProjectRunsBoard({ projectId }: { projectId: string }) {
  // Scoped to this project (cost scales with the project, not all history) and
  // paused while the tab is hidden. Null path stops the poll but keeps the last
  // data, so the board renders identically on return.
  const visible = useDocumentVisible();
  const { data, error, loading, reload } = usePolledApi<{ sessions: SessionView[] }>(
    visible ? `/sessions?project_id=${encodeURIComponent(projectId)}` : null,
    4000,
  );
  const sessions = data?.sessions;
  const reviewsState = useReviews(sessions);
  const list = sessions ?? [];
  const mine = list.filter((s) => s.project_id === projectId);
  const offline = error && error.status === 0;

  function refreshAll() {
    reload();
    reviewsState.reload();
  }

  if (offline && list.length === 0)
    return (
      <Card title="Board" icon={<SquareKanban size={15} />}>
        <LoadFailedLine thing="The board" error={error} />
      </Card>
    );
  // "No sessions in this project yet" is a CLAIM about the project, and it may
  // only be made once a response has landed. `usePolledApi`'s data is null
  // until the first /sessions round-trip resolves — and this component mounts
  // on every Board-tab activation — so the old unguarded `mine.length === 0`
  // asserted an empty project while the truth was still UNKNOWN. Same rule the
  // workflows page states verbatim: loading or errored is not "you have nothing".
  // And an ERROR is only claimed when there IS one: the poll path is null while
  // the tab is hidden, so `useApi` sits at data=null/error=null/loading=false —
  // gating the sentence on `!loading` alone fabricated an HTTP failure that
  // never happened, which is the same lie in a different coat.
  if (!data)
    return (
      <Card title="Board" icon={<SquareKanban size={15} />}>
        {loading || !error ? (
          <SkeletonRows rows={3} />
        ) : (
          <LoadFailedLine thing="The board" error={error} onRetry={refreshAll} />
        )}
      </Card>
    );
  if (mine.length === 0)
    return (
      <Card title="Board" icon={<SquareKanban size={15} />}>
        <Empty icon={<SquareKanban size={22} />}>
          No sessions in this project yet — run a task, or start a chat.
        </Empty>
      </Card>
    );
  // KanbanBoard filters to projectId itself; pass the full list so its lane math
  // stays identical to the standalone page.
  return (
    <KanbanBoard
      sessions={list}
      reviews={reviewsState.reviews}
      reload={refreshAll}
      projectId={projectId}
    />
  );
}

/** Live recent activity for the project — polls /sessions (like the Board) so
 *  it never diverges from the Board's freshness or count. */
function ActivityList({ projectId }: { projectId: string }) {
  // Same scoped + visibility-paused poll as the Board so the two never diverge.
  const visible = useDocumentVisible();
  const { data, error, loading, reload } = usePolledApi<{ sessions: SessionView[] }>(
    visible ? `/sessions?project_id=${encodeURIComponent(projectId)}` : null,
    4000,
  );
  const sessions = (data?.sessions ?? [])
    .filter((s) => s.project_id === projectId)
    .slice(0, 40);
  return (
    <Card
      title={sessions.length ? `Recent activity · ${sessions.length}` : "Recent activity"}
      icon={<History size={15} />}
    >
      {/* Same honesty guard as the Board — and this one never even looked at
          `error`, so it asserted an empty project while OFFLINE too. No error
          is claimed unless one exists: a hidden tab nulls the path, leaving
          data/error null with loading false. */}
      {!data ? (
        loading || !error ? (
          <SkeletonRows rows={3} />
        ) : (
          <LoadFailedLine thing="Recent activity" error={error} onRetry={reload} />
        )
      ) : sessions.length === 0 ? (
        <Empty icon={<History size={22} />}>
          No sessions in this project yet — run a task or start a chat.
        </Empty>
      ) : (
        <ul className="space-y-1.5">
          {sessions.map((s) => (
            <li key={s.id}>
              <Link
                // v1.309.0: a mission opens on this project's mission screen
                // (its objective, its team, its result); a plain run keeps
                // its session page.
                href={sessionHref(s)}
                className="flex items-center justify-between gap-3 rounded-lg border border-white/[0.05] bg-white/[0.02] px-3 py-2 transition-colors hover:border-accent/25 hover:bg-white/[0.04]"
              >
                <span className="min-w-0 truncate text-xs text-zinc-300">{s.task || s.id}</span>
                <span className="flex shrink-0 items-center gap-2">
                  <Badge value={s.status} />
                  <span className="text-[11px] text-zinc-600">{timeAgo(s.created_at)}</span>
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

/** The header's door to the project's team & objectives screen
 *  (`/agents?project=<pid>`, contract 9), naming the team it will work with.
 *  No team picked still links: Jarvis then chooses from all your agents. */
function ProjectTeamLink({
  projectId,
  team,
}: {
  projectId: string;
  team?: { name?: string; label?: string }[];
}) {
  const names = (team ?? [])
    .map((t) => (typeof t?.label === "string" && t.label.trim()) || (typeof t?.name === "string" ? t.name : ""))
    .filter((n): n is string => Boolean(n));
  const shown = names.slice(0, 3).join(", ");
  const more = names.length > 3 ? ` +${names.length - 3}` : "";
  const title = names.length
    ? `Give this project's team an objective — ${names.join(", ")}`
    : "Give this project an objective — no team picked yet, so Jarvis chooses from all your agents";
  return (
    <Link
      href={missionPath("", projectId)}
      data-testid="project-team-link"
      className={BTN_PILL}
      title={title}
      aria-label={title}
    >
      <Users size={13} /> Team &amp; objectives
      {names.length > 0 && (
        <span className="max-w-[16rem] truncate text-zinc-500">
          · {shown}
          {more}
        </span>
      )}
    </Link>
  );
}

export default function ProjectWorkspacePage(props: {
  params: Promise<{ id: string }>;
}) {
  // The inner view reads useSearchParams (?tab=), which would deopt this whole
  // route out of static prerendering unless it sits inside a Suspense boundary.
  return (
    <Suspense fallback={null}>
      <ProjectWorkspaceInner {...props} />
    </Suspense>
  );
}

function ProjectWorkspaceInner({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const detail = useApi<ProjectDetail>(`/projects/${encodeURIComponent(id)}`);
  // v1.309.0: the project's TEAM (v1.308.0 enforces it on every objective
  // given in this project) — read here to name it on the header's
  // "Team & objectives" link and to put it first in the Tasks tab's
  // "Assign to". A failed read (an older daemon's 404) just leaves the names
  // off and the picker flat; the link itself always renders.
  const teamApi = useApi<{ team?: { name?: string; label?: string; missing?: boolean }[] }>(
    `/projects/${encodeURIComponent(id)}/team`,
  );
  const models = useModels(); // v1.250.0 (S-02): shared catalog
  // Live memory bases — the names the binding is validated against server-side,
  // so the checkboxes can never offer something the PATCH would reject.
  const ltm = useApi<{ active: string[] }>("/ltm/sources");
  const ltmSources = ltm.data?.active ?? [];

  const project = detail.data?.project;
  const offline = detail.error && detail.error.status === 0;
  const notFound = detail.error && detail.error.status === 404;
  // Anything else (500, malformed, etc.) — don't leave a blank page. Show the
  // shared error affordance with a reload, mirroring the Projects list page.
  const genericError = detail.error && !offline && !notFound;

  const availableModels = (models.data?.models ?? []).filter((m) => m.available !== false);

  /* --- Active tab: ?tab= is the source of truth (deep-linkable + bookmarkable),
     falling back to the per-project localStorage, then the default. Reading the
     param synchronously seeds initial state, so there's no first-paint flash of
     the default tab when arriving on a deep link. ------------------------------ */
  const TAB_KEY = `ij.project.${id}.tab`;
  const urlTab = searchParams.get("tab");
  const paramTab =
    urlTab && TABS.some((t) => t.id === urlTab) ? (urlTab as TabId) : null;
  const [tab, setTab] = useState<TabId>(paramTab ?? "tasks");
  // Old ?tab=chat deep links (the chat used to be a tab here) land in the main
  // chat scoped to this project — same conversation, full-featured surface.
  useEffect(() => {
    if (urlTab === "chat") {
      router.replace(`/chat?project=${encodeURIComponent(id)}`);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [urlTab, id]);
  useEffect(() => {
    if (paramTab) {
      setTab(paramTab);
      return;
    }
    try {
      const s = window.localStorage.getItem(TAB_KEY);
      if (s && TABS.some((t) => t.id === s)) setTab(s as TabId);
    } catch {
      /* ignore */
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, urlTab]);
  function chooseTab(t: TabId) {
    setTab(t);
    try {
      window.localStorage.setItem(TAB_KEY, t); // fallback when there's no ?tab=
    } catch {
      /* ignore */
    }
    const next = new URLSearchParams(searchParams.toString());
    next.set("tab", t);
    router.replace(`${pathname}?${next.toString()}`, { scroll: false });
  }

  /* --- Header / inline edits ---------------------------------------------- */
  const [editingName, setEditingName] = useState(false);
  const [nameDraft, setNameDraft] = useState("");
  const [briefEditing, setBriefEditing] = useState(false);
  const [briefDraft, setBriefDraft] = useState("");
  const [instrOpen, setInstrOpen] = useState(false);
  const [instrDraft, setInstrDraft] = useState("");
  // Memory bases bound to this project (v1.110.0). Empty = search every base,
  // which is the default and what every pre-existing project does.
  const [basesOpen, setBasesOpen] = useState(false);
  const [basesDraft, setBasesDraft] = useState<string[]>([]);
  const [savingField, setSavingField] = useState<string | null>(null);
  const [headerError, setHeaderError] = useState<string | null>(null);
  const [rootPickerOpen, setRootPickerOpen] = useState(false);

  // Seed drafts once per loaded project (display uses the live project fields
  // when not editing, so a post-save reload won't clobber an open editor).
  useEffect(() => {
    if (!project) return;
    setNameDraft(project.name);
    setBriefDraft(project.brief ?? "");
    setInstrDraft(project.instructions ?? "");
    try {
      const raw = (project.memory_sources ?? "").trim();
      setBasesDraft(raw ? (JSON.parse(raw) as string[]) : []);
    } catch {
      setBasesDraft([]); // unreadable → treat as "every base", same as the server
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project?.id]);

  async function savePatch(body: Record<string, unknown>, field: string): Promise<boolean> {
    setSavingField(field);
    setHeaderError(null);
    try {
      await patch(`/projects/${encodeURIComponent(id)}`, body);
      detail.reload();
      return true;
    } catch (err) {
      setHeaderError(errText(err));
      return false;
    } finally {
      setSavingField(null);
    }
  }

  async function saveName() {
    const name = nameDraft.trim();
    if (!name || name === project?.name) {
      setEditingName(false);
      return;
    }
    if (await savePatch({ name }, "name")) setEditingName(false);
  }

  async function saveBrief() {
    if (await savePatch({ brief: briefDraft.trim() }, "brief")) setBriefEditing(false);
  }

  function chooseModel(v: string) {
    const { provider, model } = splitChoice(v);
    void savePatch(
      { default_provider: provider ?? "", default_model: model ?? "" },
      "model",
    );
  }

  async function activate() {
    setSavingField("active");
    setHeaderError(null);
    try {
      await post(`/projects/${encodeURIComponent(id)}/activate`);
      detail.reload();
    } catch (err) {
      setHeaderError(errText(err));
    } finally {
      setSavingField(null);
    }
  }
  async function deactivate() {
    setSavingField("active");
    setHeaderError(null);
    try {
      await post("/projects/deactivate");
      detail.reload();
    } catch (err) {
      setHeaderError(errText(err));
    } finally {
      setSavingField(null);
    }
  }
  async function setStatus(status: "active" | "archived") {
    setSavingField("status");
    setHeaderError(null);
    try {
      await patch(`/projects/${encodeURIComponent(id)}`, { status });
      detail.reload();
    } catch (err) {
      setHeaderError(errText(err));
    } finally {
      setSavingField(null);
    }
  }
  async function removeProject() {
    setSavingField("delete");
    setHeaderError(null);
    try {
      await del(`/projects/${encodeURIComponent(id)}`);
      router.push("/projects"); // the workspace no longer exists
    } catch (err) {
      setHeaderError(errText(err));
      setSavingField(null);
    }
  }
  // Set/change the project FOLDER — the one edit the workspace lacked, which
  // stranded every file deliverable ("set one on the Projects page first").
  async function saveRoot(path: string) {
    setRootPickerOpen(false);
    if (path === (project?.root ?? "")) return;
    void savePatch({ root: path }, "root");
  }

  const modelValue =
    project?.default_provider && project?.default_model
      ? `${project.default_provider}::${project.default_model}`
      : "";
  const archived = project?.status === "archived";
  // Persistent right workspace rail: Instructions, Memory bases and Files &
  // Knowledge stay visible beside every tab (Claude Projects parity).
  const showRail = true;

  return (
    <PageShell>
      <Reveal>
        <Link
          href="/projects"
          className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/[0.03] px-2.5 py-1 text-xs text-zinc-300 transition-colors hover:border-white/20 hover:text-zinc-100"
        >
          <ArrowLeft size={13} /> Projects
        </Link>
      </Reveal>

      {offline && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}
      {notFound && (
        <Reveal>
          <Card>
            <Empty icon={<Folder size={22} />}>Project not found.</Empty>
          </Card>
        </Reveal>
      )}
      {genericError && (
        <Reveal>
          <Card>
            <div className="space-y-3">
              <ErrorNote>
                {detail.error?.message || "Couldn't load this project."}
              </ErrorNote>
              <button
                type="button"
                onClick={() => detail.reload()}
                className="btn-ghost"
              >
                <RotateCw size={13} /> Reload
              </button>
            </div>
          </Card>
        </Reveal>
      )}

      {detail.loading && !detail.data ? (
        <Reveal>
          <Card>
            <SkeletonRows rows={5} />
          </Card>
        </Reveal>
      ) : project ? (
        <>
          {/* -------------------------------------------------- header */}
          <Reveal>
            <div className="flex flex-col gap-4">
              <div className="flex flex-wrap items-start justify-between gap-4">
                <div className="min-w-0 flex-1">
                  {editingName ? (
                    <div className="flex items-center gap-2">
                      <input
                        value={nameDraft}
                        onChange={(e) => setNameDraft(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") {
                            e.preventDefault();
                            void saveName();
                          } else if (e.key === "Escape") {
                            setEditingName(false);
                            setNameDraft(project.name);
                          }
                        }}
                        aria-label="Project name"
                        autoFocus
                        className="field max-w-md text-lg font-semibold"
                      />
                      <button
                        type="button"
                        onClick={() => void saveName()}
                        disabled={savingField === "name"}
                        className="text-accent-soft hover:text-accent"
                        title="Save"
                      >
                        {savingField === "name" ? (
                          <LoaderInline label="" />
                        ) : (
                          <Check size={16} />
                        )}
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setEditingName(false);
                          setNameDraft(project.name);
                        }}
                        className="text-zinc-500 hover:text-zinc-200"
                        title="Cancel"
                      >
                        <X size={16} />
                      </button>
                    </div>
                  ) : (
                    <div className="flex flex-wrap items-center gap-2">
                      <h1 className="min-w-0 truncate text-2xl font-semibold tracking-tight text-zinc-50">
                        {project.name}
                      </h1>
                      {project.active && <ActiveBadge />}
                      {archived && <Badge value="archived" tone="slate" />}
                      <button
                        type="button"
                        onClick={() => {
                          setNameDraft(project.name);
                          setEditingName(true);
                        }}
                        className="text-zinc-500 transition-colors hover:text-zinc-200"
                        title="Rename project"
                      >
                        <Pencil size={14} />
                      </button>
                    </div>
                  )}

                  {/* Brief line (click to edit) */}
                  {briefEditing ? (
                    <div className="mt-2 space-y-2">
                      <textarea
                        value={briefDraft}
                        onChange={(e) => setBriefDraft(e.target.value)}
                        rows={3}
                        aria-label="Project brief"
                        placeholder="The goal and key facts every chat and task should know…"
                        className="field max-w-2xl resize-y text-sm"
                      />
                      <div className="flex gap-2">
                        <button
                          type="button"
                          onClick={() => void saveBrief()}
                          disabled={savingField === "brief"}
                          className="btn-accent"
                        >
                          {savingField === "brief" ? <LoaderInline label="Saving…" /> : "Save"}
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setBriefEditing(false);
                            setBriefDraft(project.brief ?? "");
                          }}
                          className="btn-ghost"
                        >
                          Cancel
                        </button>
                      </div>
                    </div>
                  ) : (
                    <button
                      type="button"
                      onClick={() => {
                        setBriefDraft(project.brief ?? "");
                        setBriefEditing(true);
                      }}
                      className="mt-1.5 block max-w-2xl text-left text-sm text-zinc-500 transition-colors hover:text-zinc-300"
                    >
                      {project.brief ? (
                        project.brief
                      ) : (
                        <span className="italic text-zinc-600">
                          Add a brief — the goal and key facts every chat and task should know…
                        </span>
                      )}
                    </button>
                  )}

                  {/* Folder root — editable (was read-only, which stranded file
                      deliverables). Click to browse + change; set one if none. */}
                  <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[11px] text-zinc-500">
                    <Folder
                      size={11}
                      className={`shrink-0 ${
                        project.root && project.root_exists === false
                          ? "text-tone-warn"
                          : ""
                      }`}
                    />
                    {project.root ? (
                      <span
                        className={`min-w-0 truncate font-mono ${
                          project.root_exists === false ? "text-tone-warn" : ""
                        }`}
                        title={project.root}
                      >
                        {project.root}
                      </span>
                    ) : (
                      <span className="italic text-zinc-600">No folder — file tasks need one</span>
                    )}
                    {project.root && project.root_exists === false && (
                      <span
                        title="This folder no longer exists on disk — file tasks will fail until you update it"
                        className="inline-flex shrink-0 items-center gap-1 rounded-md border border-tone-warn/30 bg-tone-warn/[0.12] px-1.5 py-0.5 font-medium text-tone-warn"
                      >
                        <AlertTriangle size={10} className="shrink-0" /> folder missing / moved —
                        update it
                      </span>
                    )}
                    <button
                      type="button"
                      onClick={() => setRootPickerOpen(true)}
                      disabled={savingField === "root"}
                      className="inline-flex shrink-0 items-center gap-1 rounded-md border border-white/10 px-1.5 py-0.5 text-[10px] font-medium text-zinc-400 transition-colors hover:border-accent/30 hover:text-accent-soft disabled:opacity-50"
                      title={project.root ? "Change the project folder" : "Set a project folder"}
                    >
                      {savingField === "root" ? (
                        <LoaderInline label="" />
                      ) : (
                        <>
                          <FolderOpen size={11} /> {project.root ? "Change" : "Set folder"}
                        </>
                      )}
                    </button>
                    {/* v1.499.0: the daemon says whose folder this is
                        (GET /clients/of); a Project is linked to a client,
                        never made into one. */}
                    {project.root && <ClientOfFolder folder={project.root} />}
                  </div>
                  <FilePickerModal
                    open={rootPickerOpen}
                    onClose={() => setRootPickerOpen(false)}
                    onPick={(path: string) => void saveRoot(path)}
                    pickFolders
                    title="Choose the project folder"
                  />
                </div>

                {/* Controls */}
                <div className="flex flex-wrap items-center gap-2">
                  {/* The doorway to conversations: the main chat scoped to this
                      project (streaming, tool cards, voice — the real chat). */}
                  <Link
                    href={`/chat?project=${encodeURIComponent(id)}`}
                    className={BTN_PILL}
                    title={`Chat inside "${project.name}" — replies ground in its instructions + knowledge`}
                  >
                    <MessageSquare size={13} /> Open in Chat
                  </Link>
                  {/* v1.309.0: the project's own mission screen — its team, its
                      objectives, its Board / Waiting on you / Completed. Before
                      this nothing on the project page led there; the only door
                      was Agents → Your projects. */}
                  <ProjectTeamLink projectId={id} team={teamApi.data?.team} />
                  {/* v1.315.0 (UX wave 3): the model select had no visible
                      label and, as a bare full-width .field, was the widest
                      thing in the header — a box reading "Project default"
                      that pushed the lifecycle buttons onto their own row.
                      Now a visible "Model" label names it (the <label> is its
                      accessible name — no aria-label, which would override
                      it; tied by htmlFor), it is only as wide as its choice (w-auto, capped),
                      and the empty choice says what it means: with no pin, chats
                      and "You — run now" tasks use the app's default model
                      (routes/projects.py task run → create_session(provider=None),
                      chat_turn). One honest caveat lives in the title: a task
                      queued for a custom agent falls back to THAT agent's own
                      provider/model (assignments/dispatcher.py), while a pin
                      here still wins over the agent's. Same options, same values. */}
                  <div className="flex min-w-0 items-center gap-2">
                    <label
                      htmlFor="project-default-model"
                      className="flex shrink-0 items-center gap-1.5 text-[12px] text-zinc-500"
                    >
                      <Cpu size={12} className="shrink-0" aria-hidden="true" />
                      Model
                    </label>
                    <select
                      id="project-default-model"
                      value={modelValue}
                      onChange={(e) => chooseModel(e.target.value)}
                      disabled={savingField === "model"}
                      title="Default model for this project's chats and tasks. Empty = the app's default model; a task you queue for an agent uses that agent's own model unless you pin one here."
                      className="field w-auto min-w-0 max-w-[16rem] py-1 text-sm"
                    >
                      <option value="">Same as app default</option>
                      {/* A pinned model that isn't currently available must still
                          SHOW (otherwise the picker reads blank and the pin looks
                          lost) — surface it as an explicit "unavailable" option. */}
                      {modelValue &&
                        !availableModels.some(
                          (m) => `${m.provider}::${m.model}` === modelValue,
                        ) && (
                          <option value={modelValue}>
                            {project.default_provider} / {project.default_model} (unavailable)
                          </option>
                        )}
                      {availableModels.map((m) => (
                        <option
                          key={`${m.provider}::${m.model}`}
                          value={`${m.provider}::${m.model}`}
                          title={modelPickTitle(m)}
                        >
                          {modelPickWords(m, models.models)}
                        </option>
                      ))}
                    </select>
                  </div>

                  {/* v1.406.0: which memory base this project searches and
                      saves to — follow the app, none here, or one profile.
                      Renders nothing on an Iron Jarvis without profiles. */}
                  <ProjectBrainSelect
                    value={typeof project.brain_profile === "string" ? project.brain_profile : ""}
                    disabled={savingField === "brain"}
                    onChange={(v) => void savePatch({ brain_profile: v }, "brain")}
                  />

                  {/* v1.315.0: the lifecycle — focus, Archive/Unarchive,
                      Delete — is its own right-aligned group (ml-auto), apart
                      from the primary pair (Open in Chat, Team & objectives),
                      so Delete no longer sits beside them. Same buttons, same
                      two-press ConfirmButtons, a 28px hit target (min-h-7). */}
                  <div
                    data-testid="project-header-lifecycle"
                    className="ml-auto flex flex-wrap items-center gap-1.5"
                  >
                  {/* "Set as focus" / "Clear focus" (were "Make active" /
                      "Deactivate"), the words the project cards use. The old
                      tooltips promised surfaces "attach its context" / "stop
                      defaulting" — untrue: active_project_id is read only by
                      /health and a boot check, so it is a focus MARKER only. */}
                  {!archived &&
                    (project.active ? (
                      <button
                        type="button"
                        onClick={() => void deactivate()}
                        disabled={savingField === "active"}
                        title="Clear the focus marker on this project (a marker only — nothing auto-carries context)."
                        className={`${BTN_GHOST} min-h-7`}
                      >
                        {savingField === "active" ? (
                          <LoaderInline label="…" />
                        ) : (
                          <>
                            <ZapOff size={13} /> Clear focus
                          </>
                        )}
                      </button>
                    ) : (
                      <button
                        type="button"
                        onClick={() => void activate()}
                        disabled={savingField === "active"}
                        title="Set as your focus project — a marker only, used to highlight it around the app. It does NOT auto-carry context; you attach a project per surface (e.g. pick it in Chat)."
                        className={`${BTN_GHOST} min-h-7`}
                      >
                        {savingField === "active" ? (
                          <LoaderInline label="…" />
                        ) : (
                          <>
                            <Zap size={13} /> Set as focus
                          </>
                        )}
                      </button>
                    ))}

                  {/* Lifecycle: archive / unarchive / delete — previously you
                      had to bounce back to the list page to reach these. */}
                  {archived ? (
                    <button
                      type="button"
                      onClick={() => void setStatus("active")}
                      disabled={savingField === "status"}
                      title="Restore this project as an active workspace"
                      className={`${BTN_GHOST} min-h-7`}
                    >
                      {savingField === "status" ? (
                        <LoaderInline label="…" />
                      ) : (
                        <>
                          <ArchiveRestore size={13} /> Unarchive
                        </>
                      )}
                    </button>
                  ) : (
                    <ConfirmButton
                      className="min-h-7"
                      onConfirm={() => setStatus("archived")}
                      label="Archive"
                      confirmLabel="Archive?"
                      title={`Archive "${project.name}" — it stops appearing as an active workspace but nothing is deleted`}
                    />
                  )}
                  <ConfirmButton
                    className="min-h-7"
                    onConfirm={removeProject}
                    label="Delete"
                    confirmLabel="Delete from app?"
                    title={`Remove "${project.name}" from Iron Jarvis only — your files and folders on this computer are NOT touched`}
                  />
                  </div>
                </div>
              </div>

              {headerError && <ErrorNote>{headerError}</ErrorNote>}
            </div>
          </Reveal>

          {/* --------------------------------- paused tasks waiting on you.
              A run in this project stopped on an ask-tier tool and is holding
              (bounded, then denied). It sits ABOVE the tabs because the wait
              belongs to the project, not to whichever tab is open — and
              without a renderer here the ask reached nobody at all. */}
          <ProjectApprovals projectId={id} />

          {/* -------------------------------------------------- tab bar */}
          <Reveal>
            <div className="flex items-center gap-1 border-b hairline">
              {TABS.map((t) => (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => chooseTab(t.id)}
                  aria-pressed={tab === t.id}
                  className={`-mb-px inline-flex items-center gap-1.5 border-b-2 px-3.5 py-2 text-sm font-medium transition-colors ${
                    tab === t.id
                      ? "border-accent text-accent-soft"
                      : "border-transparent text-zinc-400 hover:text-zinc-200"
                  }`}
                >
                  {t.icon}
                  {t.label}
                </button>
              ))}
            </div>
          </Reveal>

          {/* -------------------------------------------------- content */}
          <Reveal>
            <div className={showRail ? "grid gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]" : ""}>
              <div className="min-w-0">
                {/* An archived project is closed out — don't quietly spawn NEW
                    tasks into it. Its past work (Board/Activity) stays
                    readable; running work needs an explicit unarchive. */}
                {archived && tab === "tasks" ? (
                  <Card>
                    <Empty icon={<Archive size={22} />}>
                      <div className="space-y-3 text-center">
                        <p>
                          This project is archived — unarchive it to start new
                          tasks here.
                        </p>
                        <button
                          type="button"
                          onClick={() => void setStatus("active")}
                          disabled={savingField === "status"}
                          className={BTN_PILL}
                        >
                          {savingField === "status" ? (
                            <LoaderInline label="…" />
                          ) : (
                            <>
                              <ArchiveRestore size={13} /> Unarchive project
                            </>
                          )}
                        </button>
                      </div>
                    </Empty>
                  </Card>
                ) : (
                  tab === "tasks" && (
                    <>
                      <ProjectChatStarter
                        projectId={id}
                        projectName={project.name}
                        archived={archived}
                      />
                      <ProjectTasks
                        projectId={id}
                        hasRoot={!!project.root}
                        sessions={detail.data?.sessions ?? []}
                        reloadSessions={detail.reload}
                        // v1.309.0: the header's team read, handed down so
                        // "Assign to" offers the team first without a second
                        // GET of the same path (null until it lands / on 404).
                        team={teamApi.data ? (teamApi.data.team ?? []) : null}
                      />
                    </>
                  )
                )}
                {tab === "board" && (
                  // v1.414.0: the project's coding sessions (Chat › Code and
                  // Build › Code, found by folder) above its board — nothing
                  // at all when it has none.
                  <div className="space-y-4">
                    <ProjectCodingSessions items={detail.data?.coding_sessions} />
                    <ProjectBoard projectId={id} />
                  </div>
                )}
                {tab === "media" && <ProjectMedia projectId={id} />}
                {tab === "activity" && (
                  // 04-c: what is still open in the project's folder (read once
                  // when the tab opens, never polled; nothing when nothing is
                  // open), above its recent activity.
                  <div className="space-y-4">
                    <ProjectOpenItems projectId={id} />
                    <ActivityList projectId={id} />
                  </div>
                )}
              </div>
              {showRail && (
                <aside className="min-w-0 space-y-4">
                  {/* Persistent Instructions card (moved out of bloated header stack) */}
                  <div
                    data-testid="project-rail-instructions"
                    className="rounded-2xl border hairline bg-white/[0.02]"
                  >
                    <button
                      type="button"
                      onClick={() => setInstrOpen((o) => !o)}
                      aria-expanded={instrOpen}
                      className="flex w-full items-center justify-between gap-2 px-3.5 py-2.5 text-left text-[13px] font-medium text-zinc-200"
                    >
                      <span className="inline-flex items-center gap-1.5">
                        <Sparkles size={13} className="text-accent-soft/80" />
                        Custom instructions
                      </span>
                      <span className="text-[11px] font-normal text-accent-soft">
                        {instrOpen ? "Done" : project.instructions ? "Edit" : "Add"}
                      </span>
                    </button>
                    {!instrOpen && (
                      <p className="border-t hairline px-3.5 py-2.5 text-[12px] leading-relaxed text-zinc-400">
                        {project.instructions ? (
                          <span className="line-clamp-3 whitespace-pre-wrap">{project.instructions}</span>
                        ) : (
                          <span className="italic text-zinc-500">
                            Set tone, rules, and conventions every chat and task here follows.
                          </span>
                        )}
                      </p>
                    )}
                    {instrOpen && (
                      <div className="space-y-2 border-t hairline px-3.5 py-3">
                        <textarea
                          value={instrDraft}
                          onChange={(e) => setInstrDraft(e.target.value)}
                          rows={5}
                          aria-label="Custom instructions"
                          placeholder="e.g. Always cite sources. Prefer concise bullet points. Never touch files outside this folder."
                          className="field resize-y text-sm"
                        />
                        <div className="flex gap-2">
                          <button
                            type="button"
                            onClick={() => void savePatch({ instructions: instrDraft }, "instructions")}
                            disabled={savingField === "instructions"}
                            className="btn-accent btn-sm"
                          >
                            {savingField === "instructions" ? (
                              <LoaderInline label="Saving…" />
                            ) : (
                              "Save instructions"
                            )}
                          </button>
                        </div>
                      </div>
                    )}
                  </div>

                  {/* Persistent Memory bases card */}
                  <div
                    data-testid="project-rail-memory-bases"
                    className="rounded-2xl border hairline bg-white/[0.02]"
                  >
                    <button
                      type="button"
                      onClick={() => setBasesOpen((o) => !o)}
                      aria-expanded={basesOpen}
                      className="flex w-full items-center gap-2 px-3.5 py-2.5 text-left text-[13px] font-medium text-zinc-200"
                    >
                      {basesOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                      <Database size={13} className="text-accent-soft/80" />
                      Memory bases
                      <span className="ml-auto text-[11px] font-normal text-zinc-500">
                        {basesDraft.length === 0 ? "all" : `${basesDraft.length} selected`}
                      </span>
                    </button>
                    {basesOpen && (
                      <div className="space-y-2.5 border-t hairline px-3.5 py-3">
                        <p className="text-[12px] text-zinc-500">
                          Which long-term memory this project reads from. Leave unticked to search them all.
                        </p>
                        {ltmSources.length === 0 ? (
                          <p className="text-[12px] text-zinc-500">
                            No memory bases yet —{" "}
                            <Link href="/memory?scope=longterm" className="text-accent-soft hover:underline">
                              add one on the Memory page
                            </Link>
                            .
                          </p>
                        ) : (
                          <ul className="space-y-1.5">
                            {ltmSources.map((name) => {
                              const on = basesDraft.includes(name);
                              return (
                                <li key={name}>
                                  <label
                                    className={`flex cursor-pointer items-center gap-2 rounded-lg border p-2 transition-colors ${
                                      on
                                        ? "border-accent/30 bg-accent/[0.06]"
                                        : "border-white/[0.06] hover:bg-white/[0.03]"
                                    }`}
                                  >
                                    <input
                                      type="checkbox"
                                      checked={on}
                                      onChange={() =>
                                        setBasesDraft((prev) =>
                                          prev.includes(name)
                                            ? prev.filter((n) => n !== name)
                                            : [...prev, name],
                                        )
                                      }
                                      className="accent-accent"
                                      aria-label={`Use the ${name} memory base`}
                                    />
                                    <span className="truncate font-mono text-[12px] text-zinc-200">
                                      {name}
                                    </span>
                                  </label>
                                </li>
                              );
                            })}
                          </ul>
                        )}
                        <div className="flex flex-wrap items-center gap-2">
                          <button
                            type="button"
                            onClick={() =>
                              void savePatch({ memory_sources: basesDraft }, "memory_sources")
                            }
                            disabled={savingField === "memory_sources"}
                            className="btn-accent btn-sm"
                          >
                            {savingField === "memory_sources" ? (
                              <LoaderInline label="Saving…" />
                            ) : (
                              "Save memory bases"
                            )}
                          </button>
                          {basesDraft.length > 0 && (
                            <button
                              type="button"
                              onClick={() => setBasesDraft([])}
                              className="btn-ghost text-xs"
                            >
                              Use all bases
                            </button>
                          )}
                        </div>
                      </div>
                    )}
                  </div>

                  <KnowledgePanel projectId={id} />
                </aside>
              )}
            </div>
          </Reveal>
        </>
      ) : null}
    </PageShell>
  );
}
