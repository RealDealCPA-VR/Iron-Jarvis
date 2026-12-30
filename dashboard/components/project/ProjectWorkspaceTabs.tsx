"use client";

import dynamic from "next/dynamic";
import type { ReactNode } from "react";
import Link from "next/link";
import { Bot, History, Images, Music, Play, SquareKanban } from "lucide-react";
import { API_BASE, ijToken } from "@/lib/api";
import { safeDaemonMediaPath } from "@/lib/safeExternalUrl";
import { useApi, usePolledApi } from "@/lib/useApi";
import { useDocumentVisible } from "@/lib/useDocumentVisible";
import { useReviews } from "@/lib/useReviews";
import { timeAgo } from "@/lib/format";
import { sessionHref } from "@/lib/missionLinks";
import type { SessionView } from "@/lib/types";
import { Badge, Card, Empty, SkeletonRows } from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";
const KanbanBoard = dynamic(
  () => import("@/components/kanban/KanbanBoard").then((m) => ({ default: m.KanbanBoard })),
  { ssr: false },
);
const CodingBoard = dynamic(
  () => import("@/components/kanban/CodingBoard").then((m) => ({ default: m.CodingBoard })),
  { ssr: false },
);
import { ProjectTasks, type TeamAssigneeRow } from "@/components/project/ProjectTasks";
import { ProjectSchedules } from "@/components/project/ProjectSchedules";
import { ProjectCodingSessions } from "@/components/project/ProjectCodingSessions";
import { ProjectOpenItems } from "@/components/work/WhereThingsStand";

export type ProjectSurfaceView = "tasks" | "board" | "media";
export type ProjectWorkspaceTab = "tasks" | "board" | "media" | "activity";

export interface ProjectWorkspaceTabSpec {
  id: ProjectWorkspaceTab;
  label: string;
  icon: ReactNode;
}

export const PROJECT_WORKSPACE_TABS: readonly ProjectWorkspaceTabSpec[] = [
  { id: "tasks", label: "Tasks", icon: <Bot size={14} /> },
  { id: "board", label: "Board", icon: <SquareKanban size={14} /> },
  { id: "media", label: "Media", icon: <Images size={14} /> },
  { id: "activity", label: "Activity", icon: <History size={14} /> },
];

/** The chat transcript's reading column (`max-w-[760px]`). */
export const WORKSPACE_SURFACE_COLUMN = "mx-auto w-full max-w-[760px]";

export interface ProjectMediaItem {
  name: string;
  media: "image" | "video" | "audio" | null;
  filename: string;
  url: string;
  created_at?: string | null;
}

/** Media tags can't send the Authorization header — the token rides as ?token=. */
export function mediaSrc(url: string): string {
  const safe = safeDaemonMediaPath(url);
  if (!safe) return "";
  const t = ijToken();
  const sep = safe.includes("?") ? "&" : "?";
  return `${API_BASE}${safe}${t ? `${sep}token=${encodeURIComponent(t)}` : ""}`;
}

/**
 * Shared Tasks pane used by both Chat's project surface (`bare`) and the
 * `/projects/[id]` workspace hub. Always includes `<ProjectSchedules />` so
 * scheduled tasks running in the project show on both surfaces.
 */
export function ProjectTasksView({
  projectId,
  hasRoot,
  bare = false,
  sessions,
  reloadSessions,
  team,
  chatStarter,
}: {
  projectId: string;
  hasRoot: boolean;
  bare?: boolean;
  sessions?: SessionView[];
  reloadSessions?: () => void;
  team?: TeamAssigneeRow[] | null;
  chatStarter?: ReactNode;
}) {
  const shouldFetch = sessions === undefined;
  const detail = useApi<{ sessions: SessionView[] }>(
    shouldFetch ? `/projects/${encodeURIComponent(projectId)}` : null,
  );
  const resolvedSessions = sessions ?? detail.data?.sessions ?? [];
  const resolvedReload = reloadSessions ?? detail.reload;

  return (
    <div className={bare ? "space-y-6" : "space-y-4"}>
      {chatStarter}
      <ProjectTasks
        projectId={projectId}
        hasRoot={hasRoot}
        sessions={resolvedSessions}
        reloadSessions={resolvedReload}
        team={team}
        bare={bare}
      />
      <ProjectSchedules projectId={projectId} bare={bare} />
    </div>
  );
}

/**
 * Shared Board pane used by both Chat's project surface (`bare`) and
 * `/projects/[id]`: optional coding sessions list, coding cards (`CodingBoard`),
 * and the visibility-paused 4s scoped `/sessions?project_id=...` poll.
 */
export function ProjectBoard({
  projectId,
  bare = false,
  codingSessions,
}: {
  projectId: string;
  bare?: boolean;
  codingSessions?: unknown;
}) {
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

  let boardNode: ReactNode;
  if (offline && mine.length === 0) {
    boardNode = bare ? (
      <LoadFailedLine
        testId="project-board-state"
        className={`${WORKSPACE_SURFACE_COLUMN} py-2 text-sm text-zinc-500`}
        thing="The board"
        error={error}
      />
    ) : (
      <Card title="Board" icon={<SquareKanban size={15} />}>
        <LoadFailedLine thing="The board" error={error} />
      </Card>
    );
  } else if (!data) {
    boardNode = bare ? (
      <div data-testid="project-board-state" className={WORKSPACE_SURFACE_COLUMN}>
        {loading || !error ? (
          <SkeletonRows rows={3} />
        ) : (
          <LoadFailedLine thing="The board" error={error} onRetry={refreshAll} />
        )}
      </div>
    ) : (
      <Card title="Board" icon={<SquareKanban size={15} />}>
        {loading || !error ? (
          <SkeletonRows rows={3} />
        ) : (
          <LoadFailedLine thing="The board" error={error} onRetry={refreshAll} />
        )}
      </Card>
    );
  } else if (mine.length === 0) {
    boardNode = bare ? (
      <div data-testid="project-board-state" className={WORKSPACE_SURFACE_COLUMN}>
        <Empty icon={<SquareKanban size={22} />}>
          No sessions in this project yet. Run a task from the Tasks tab.
        </Empty>
      </div>
    ) : (
      <Card title="Board" icon={<SquareKanban size={15} />}>
        <Empty icon={<SquareKanban size={22} />}>
          No sessions in this project yet — run a task, or start a chat.
        </Empty>
      </Card>
    );
  } else {
    boardNode = (
      <KanbanBoard
        sessions={bare ? mine : list}
        reviews={reviewsState.reviews}
        reload={refreshAll}
        projectId={projectId}
      />
    );
  }

  return (
    <div className="space-y-4">
      {codingSessions !== undefined && <ProjectCodingSessions items={codingSessions} />}
      <CodingBoard projectId={projectId} embedded />
      {boardNode}
    </div>
  );
}

/**
 * Shared recent-activity list for a project — same visibility-paused 4s scoped
 * `/sessions?project_id=...` poll and honesty guards as the Board.
 */
export function ActivityList({ projectId }: { projectId: string }) {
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

/**
 * Shared Media pane used by both Chat's project surface (`bare`) and
 * `/projects/[id]`: one `/creative/items` fetch, one `mediaSrc`, and one
 * honest unknown/error/empty guard.
 */
export function ProjectMedia({
  projectId,
  bare = false,
}: {
  projectId: string;
  bare?: boolean;
}) {
  const { data, loading, error, reload } = useApi<{ items: ProjectMediaItem[] }>(
    `/creative/items?project_id=${encodeURIComponent(projectId)}&limit=200`,
  );
  const items = data?.items ?? [];

  const body =
    loading && !data ? (
      <SkeletonRows rows={3} />
    ) : error && error.status === 0 ? (
      <LoadFailedLine thing="Media" error={error} />
    ) : !data ? (
      error ? (
        <LoadFailedLine thing="Media" error={error} onRetry={reload} />
      ) : (
        <SkeletonRows rows={3} />
      )
    ) : items.length === 0 ? (
      <Empty icon={<Images size={22} />}>
        {bare
          ? "No media in this project yet. Media made in this project's chat, or by a project task, lands here."
          : "No media in this project yet — generate something in Creative (or run a media task) while this project is active, and it lands here."}
      </Empty>
    ) : (
      <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 md:grid-cols-4">
        {items.map((m) => {
          const imgSrc = m.media === "image" ? mediaSrc(m.url) : "";
          return (
          <Link
            key={m.name}
            href="/creative"
            title={m.filename}
            className={
              bare
                ? "group relative block overflow-hidden rounded-xl border border-white/[0.06] bg-ink-900/60"
                : "group block overflow-hidden rounded-lg border border-white/10 transition-colors hover:border-accent/40"
            }
          >
            {m.media === "image" && imgSrc ? (
              // eslint-disable-next-line @next/next/no-img-element
              <img
                src={imgSrc}
                alt={m.filename}
                className={
                  bare
                    ? "aspect-square w-full object-cover transition-transform group-hover:scale-[1.03]"
                    : "aspect-square w-full object-cover"
                }
              />
            ) : bare ? (
              <div className="grid aspect-square w-full place-items-center text-[11px] text-zinc-500">
                {m.media ?? "file"}
              </div>
            ) : (
              <div className="flex aspect-square w-full items-center justify-center bg-white/[0.06] text-zinc-400">
                {m.media === "video" ? <Play size={20} /> : <Music size={18} />}
              </div>
            )}
            {!bare && (
              <div className="truncate px-1.5 py-1 text-[10px] text-zinc-500" title={m.filename}>
                {m.filename}
              </div>
            )}
          </Link>
          );
        })}
      </div>
    );

  if (bare) {
    return (
      <section data-testid="project-media" aria-label="Media">
        {items.length > 0 && (
          <p className="mb-2 text-[12px] text-zinc-500">
            {items.length} item{items.length === 1 ? "" : "s"}
          </p>
        )}
        {body}
      </section>
    );
  }

  return (
    <Card title={items.length ? `Media · ${items.length}` : "Media"} icon={<Images size={15} />}>
      {body}
    </Card>
  );
}

/** Shared tab bar for project workspace panes. */
export function ProjectWorkspaceTabBar({
  tab,
  onChooseTab,
  tabs = PROJECT_WORKSPACE_TABS,
}: {
  tab: ProjectWorkspaceTab;
  onChooseTab: (next: ProjectWorkspaceTab) => void;
  tabs?: readonly ProjectWorkspaceTabSpec[];
}) {
  return (
    <div
      data-testid="project-workspace-tabbar"
      className="flex items-center gap-1 border-b hairline"
    >
      {tabs.map((t) => (
        <button
          key={t.id}
          type="button"
          onClick={() => onChooseTab(t.id)}
          aria-pressed={tab === t.id}
          data-testid={`project-workspace-tab-${t.id}`}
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
  );
}

export interface ProjectWorkspaceTabsProps {
  projectId: string;
  hasRoot: boolean;
  tab: ProjectWorkspaceTab;
  onChooseTab: (next: ProjectWorkspaceTab) => void;
  tabs?: readonly ProjectWorkspaceTabSpec[];
  bare?: boolean;
  archived?: boolean;
  archivedTasksContent?: ReactNode;
  chatStarter?: ReactNode;
  sessions?: SessionView[];
  reloadSessions?: () => void;
  team?: TeamAssigneeRow[] | null;
  codingSessions?: unknown;
  rightRail?: ReactNode;
}

/**
 * Unified project workspace shell: tab bar + active pane (`tasks`, `board`,
 * `media`, `activity`) + optional right rail. Shared between `/projects/[id]`
 * and Chat's embedded `ProjectSurface` so tabs, schedules, coding sessions,
 * media, and polling never diverge.
 */
export function ProjectWorkspaceTabs({
  projectId,
  hasRoot,
  tab,
  onChooseTab,
  tabs = PROJECT_WORKSPACE_TABS,
  bare = false,
  archived = false,
  archivedTasksContent,
  chatStarter,
  sessions,
  reloadSessions,
  team,
  codingSessions,
  rightRail,
}: ProjectWorkspaceTabsProps) {
  const activePane = (
    <div className="min-w-0">
      {tab === "tasks" &&
        (archived && archivedTasksContent ? (
          archivedTasksContent
        ) : (
          <ProjectTasksView
            key={`tasks-${projectId}`}
            projectId={projectId}
            hasRoot={hasRoot}
            bare={bare}
            sessions={sessions}
            reloadSessions={reloadSessions}
            team={team}
            chatStarter={chatStarter}
          />
        ))}
      {tab === "board" && (
        <ProjectBoard
          key={`board-${projectId}`}
          projectId={projectId}
          bare={bare}
          codingSessions={codingSessions}
        />
      )}
      {tab === "media" && <ProjectMedia key={`media-${projectId}`} projectId={projectId} bare={bare} />}
      {tab === "activity" && (
        <div className="space-y-4">
          <ProjectOpenItems key={`open-items-${projectId}`} projectId={projectId} />
          <ActivityList key={`activity-${projectId}`} projectId={projectId} />
        </div>
      )}
    </div>
  );

  return (
    <div className="space-y-4" data-testid="project-workspace-tabs">
      <ProjectWorkspaceTabBar tab={tab} onChooseTab={onChooseTab} tabs={tabs} />
      {rightRail ? (
        <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
          {activePane}
          {rightRail}
        </div>
      ) : (
        activePane
      )}
    </div>
  );
}
