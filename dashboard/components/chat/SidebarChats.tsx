"use client";

// The sidebar's chat list away from the chat surface (v1.329.0, calm chat W4
// F2). The SAME list the chat page draws (ThreadGroups): chats grouped under
// their projects, Pinned first, "No project" last, each row a status dot
// (working on it, waiting on you, new since you last looked), the title and a
// short age; five per group, then "Show more". Pressing a row opens that chat
// on the chat page (/chat?thread=<id>), where the full list (search, the row
// options, the project scope and the archive) takes this space over.
//
// v1.329.0 (calm chat W5 G3): the same quiet "Search chats…" box as the chat
// page's list, filtering in place (titles, as there; a search shows every
// match). In place rather than a link to /chat: the list keeps one shape on
// every page, a search does not leave the page the user is on, and it works
// the same in the phone drawer. The row ⋯ stays on the chat page: rename,
// archive (which asks first when work is running), delete, memory, workflow
// and move are the chat page's own actions on its own state, and a second
// copy here would drift from it; a row is one press from them.
//
// Data: lib/chatList (one store per window; the rail and the phone drawer
// share it). Theme tokens only, ghosts that fill on hover (ThreadGroups').
//
// v1.446.0 (review item 10): the box first narrows the chats already listed
// (at once, as before), then — from two characters, a quarter second after
// the last key — asks the daemon to search EVERY chat's name and the words
// said in it, and shows that answer (with the matched words) in the list's
// place. When that search cannot be reached the title filter stays and one
// quiet line says so. A list of 100 chats ends in "Show older chats".
//
// v1.500.0 (ONE sidebar): the list's foot carries "Archived chats", the way
// to the chat page's Archived view (`/chat?archived=1`), so the archive is
// one press away from every page, not only from Chat.
//
// v1.518.0: under it, "Other tools" (OtherToolChats): the chats the owner had
// in Claude Code and Codex, closed until pressed, absent when there are none.
// v1.537.0: that part moved to AppSidebar, just above Projects, so it sits in
// the same place under every chat list (this one and the chat page's rail).
//
// v1.760.0 (the owner, 2026-12-17: archiving "dead simple and understood"):
// a row's Archive button (it glows on hover) and a drag to the foot of the
// list archive a chat from here too; then a short note says where it went
// ("Archived chats", at the foot of the list) with Show and Bring back, and
// that link glows once. A chat still working is never stopped quietly: the
// daemon's own words say what is running, and "Stop and archive" asks.

import { useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Search } from "lucide-react";

import {
  ArchiveDropZone,
  ArchiveGlowButton,
  ArchivedNote,
  LandedIcon,
  LandedRing,
  startRowDrag,
  useArchiveDrag,
  useArchivedNote,
  type ArchiveDropProps,
} from "@/components/archive/ArchiveKit";
import { archiveChat, unarchiveChat } from "@/lib/archiveChat";
import {
  CHAT_ARCHIVE_TITLE,
  CHAT_DRAG_TYPE,
  archivedNoteWords,
  dropWords,
  type ArchiveDrag,
  type ArchiveRow,
} from "@/lib/harnessArchive";

import { LoadFailedLine } from "@/components/LoadFailedLine";
import { isSidebarChat } from "@/components/chat/CommThreadBanner";
import ThreadGroups, { GROUP_LIMIT, ShowOlderChats, ThreadSnippet } from "@/components/chat/ThreadGroups";
import {
  CHAT_SEARCH_FALLBACK_WORDS,
  filterTitles,
  readPinnedChats,
  useChatList,
  useChatSearch,
  type ChatSearchRow,
} from "@/lib/chatList";
import { readLastViewed, threadStatuses } from "@/lib/threadStatus";
import { chatThreadHref } from "@/lib/chatThreadLink";

/** A failed request's own words (the daemon's detail), else `fallback`. */
function errorWords(e: unknown, fallback: string): string {
  const said = e instanceof Error ? e.message.trim() : "";
  return said || fallback;
}

/** The quiet foot row that opens the chat page's Archived view. */
export const ARCHIVED_CHATS_HREF = "/chat?archived=1";

/** 2026-12-18 (the owner: "pin Archived above the line where the icons
 *  are"): the list fills the sidebar's list room as a column, its chats
 *  scroll inside it, and its foot ("Archived chats" last) is pinned under
 *  them, so the link stays at the bottom of the room however few chats there
 *  are. */
const PINNED_FOOT_ROOT = "flex min-h-0 min-w-0 flex-1 flex-col";

function ArchivedChatsLink({
  onNavigate,
  landed = 0,
  drop = null,
  over = false,
}: {
  onNavigate?: () => void;
  /** v1.760.0: how many times something landed here (each draws one glow). */
  landed?: number;
  /** v1.760.0: while a chat is dragged, this link takes the drop too. */
  drop?: ArchiveDropProps | null;
  over?: boolean;
}) {
  const router = useRouter();
  return (
    <button
      type="button"
      data-testid="sidebar-archived-chats"
      onClick={() => {
        onNavigate?.();
        router.push(ARCHIVED_CHATS_HREF);
      }}
      {...(drop ?? {})}
      data-over={drop && over ? "true" : undefined}
      className={`relative mt-1 flex h-7 w-full shrink-0 items-center gap-1.5 rounded-[10px] px-2.5 text-left text-[12px] transition-colors hover:bg-white/[0.06] hover:text-zinc-300 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
        drop ? "archive-drop text-zinc-300" : "text-zinc-500"
      }`}
    >
      <LandedIcon landed={landed} />
      Archived chats
      <LandedRing landed={landed} testId="sidebar-archived-glow" />
    </button>
  );
}

export default function SidebarChats({ onNavigate }: { onNavigate?: () => void }) {
  const router = useRouter();
  const { threads, projects, statuses, mayShowOlder, olderFailed, loadOlder, loadFailed, refresh } =
    useChatList();
  const [olderBusy, setOlderBusy] = useState(false);
  const [pinned, setPinned] = useState<string[]>([]);
  const [query, setQuery] = useState("");
  useEffect(() => {
    setPinned(readPinnedChats());
  }, [threads]);
  const q = query.trim().toLowerCase();
  const search = useChatSearch(query);
  // v1.760.0: chats archived from here leave the list at once (the store's
  // next read agrees); Bring back takes them off this set.
  const [gone, setGone] = useState<ReadonlySet<string>>(() => new Set());
  const shown = useMemo<ChatSearchRow[] | null>(() => {
    const all = search.results ? search.results : threads && q ? filterTitles(threads, q) : threads;
    return all && gone.size ? all.filter((t) => !gone.has(t.id)) : all;
  }, [threads, q, search.results, gone]);
  const note = useArchivedNote<ArchiveRow>();
  const [landed, setLanded] = useState(0);
  const [busyAsk, setBusyAsk] = useState<{ row: ArchiveRow; running: string[] } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const inFlightRef = useRef<Set<string>>(new Set());
  async function archiveOne(row: ArchiveRow, stop = false) {
    if (inFlightRef.current.has(row.id)) return;
    inFlightRef.current.add(row.id);
    setProblem(null);
    setBusyAsk(null);
    try {
      const out = await archiveChat(row.id, stop);
      if (out.kind === "busy") {
        setBusyAsk({ row, running: out.running.length ? out.running : [out.detail] });
        return;
      }
      setGone((g) => new Set(g).add(row.id));
      note.show([row]);
      setLanded((k) => k + 1);
      refresh();
    } catch (e) {
      setProblem(errorWords(e, "The chat was not archived."));
    } finally {
      inFlightRef.current.delete(row.id);
    }
  }
  async function bringBack(rows: ArchiveRow[]) {
    const todo = rows.filter((r) => !inFlightRef.current.has(r.id));
    if (todo.length === 0) return;
    for (const r of todo) inFlightRef.current.add(r.id);
    note.clear();
    setProblem(null);
    const refused: string[] = [];
    try {
      for (const r of todo) {
        try {
          await unarchiveChat(r.id);
          setGone((g) => {
            const next = new Set(g);
            next.delete(r.id);
            return next;
          });
        } catch (e) {
          refused.push(errorWords(e, `“${r.title}” was not brought back.`));
        }
      }
      if (refused.length) setProblem(refused.join(" "));
      refresh();
    } finally {
      for (const r of todo) inFlightRef.current.delete(r.id);
    }
  }
  const drag = useArchiveDrag<ArchiveDrag>((d) => {
    if (d.kind === "session") void archiveOne(d.row);
  });
  const asRow = (t: ChatSearchRow): ArchiveRow => ({
    id: t.id,
    title: (t.title || "").trim() || "Untitled chat",
    running: false,
  });
  // A result the list does not hold (an older chat) still gets its dot.
  const shownStatuses = useMemo(
    () => (search.results ? { ...threadStatuses(search.results, readLastViewed(), null), ...statuses } : statuses),
    [search.results, statuses],
  );

  if (threads === null) return null;
  if (threads.length === 0) {
    // v1.449.0 (Wave B, item 16): a FAILED first read is not an empty list.
    // The words are lib/loadFailed's ("Your chats couldn't load. Try
    // again."), and Try again re-reads; "Your chats appear here." is for a
    // list that really answered empty.
    if (loadFailed) {
      return (
        <div data-testid="sidebar-recent-chats" className="min-w-0">
          <LoadFailedLine
            thing="Your chats"
            error={loadFailed}
            onRetry={refresh}
            testId="sidebar-chats-failed"
            className="px-2.5 py-1 text-[12px] leading-relaxed text-zinc-500"
          />
        </div>
      );
    }
    return (
      <div data-testid="sidebar-recent-chats" className={PINNED_FOOT_ROOT}>
        <p data-testid="sidebar-chats-empty" className="min-h-0 flex-1 px-2.5 py-1 text-[12px] text-zinc-500">
          Your chats appear here.
        </p>
        <ArchivedChatsLink onNavigate={onNavigate} />
      </div>
    );
  }
  return (
    <div data-testid="sidebar-recent-chats" className={PINNED_FOOT_ROOT}>
      {/* `isolate` + `z-[1]` (the v1.313.0 rule): the icon paints OVER the
          field, not under its fill. */}
      <div className="relative isolate mx-1 mb-1.5 mt-0.5">
        <Search
          size={12}
          aria-hidden="true"
          className="pointer-events-none absolute left-2.5 top-1/2 z-[1] -translate-y-1/2 text-zinc-500"
        />
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
            // Escape clears the box first; the drawer around it closes only
            // when there is nothing left to clear.
            if (e.key === "Escape" && query) {
              e.stopPropagation();
              setQuery("");
            }
          }}
          placeholder="Search chats…"
          aria-label="Search chats"
          data-testid="sidebar-chat-search"
          className="field w-full py-1.5 pl-8 text-[12px]"
        />
      </div>
      {search.failed ? (
        <p role="status" data-testid="sidebar-chat-search-fallback" className="shrink-0 px-2.5 pb-1 text-[12px] leading-relaxed text-zinc-500">
          {CHAT_SEARCH_FALLBACK_WORDS}
        </p>
      ) : null}
      {/* 2026-12-18: the chats scroll in here; what follows this box (a
          question, a problem, the drop box or the note, then Archived chats)
          is pinned under it. */}
      <div data-testid="sidebar-chats-scroll" className="min-h-[6rem] flex-1 overflow-y-auto overflow-x-hidden">
      {shown && shown.length === 0 ? (
        <p className="px-2.5 py-2 text-[12px] leading-relaxed text-zinc-500">
          No chats match “{query.trim()}”.
        </p>
      ) : (
        <ThreadGroups<ChatSearchRow>
          threads={shown ?? []}
          projects={projects ?? []}
          statuses={shownStatuses}
          pinnedIds={pinned}
          limit={q ? Infinity : GROUP_LIMIT}
          onOpen={(id) => {
            onNavigate?.();
            // 48-c: a match on the words said in a chat opens it AT that message.
            const hit = search.results?.find((t) => t.id === id);
            router.push(chatThreadHref(id, hit && hit.match === "text" ? hit.position : null));
          }}
          rowBadge={(t) =>
            // A messaging chat names where it comes from, as on the chat page.
            t.owner === "daemon" ? (
              <span
                className="shrink-0 text-[11px] text-accent-soft/80"
                title={isSidebarChat(t.comm_channel) ? "From the browser sidebar" : "Messaging thread"}
              >
                {(t.comm_channel || "linked").replace(/^./, (c) => c.toUpperCase())}
              </span>
            ) : null
          }
          rowDetail={(t) => (search.results && t.snippet ? <ThreadSnippet snippet={t.snippet} /> : null)}
          rowAction={(t) =>
            t.owner === "daemon" ? null : (
              <span className="absolute right-1 top-1/2 -translate-y-1/2 transition-opacity focus-within:opacity-100 [@media(hover:hover)]:opacity-0 [@media(hover:hover)]:group-hover/thread:opacity-100">
                <ArchiveGlowButton
                  testId={`sidebar-archive-button-${t.id}`}
                  label={`Archive ${asRow(t).title}`}
                  title={CHAT_ARCHIVE_TITLE}
                  onPress={() => void archiveOne(asRow(t))}
                />
              </span>
            )
          }
          onRowDragStart={(t, e) => {
            startRowDrag(e, CHAT_DRAG_TYPE, t.id);
            drag.begin({ kind: "session", row: asRow(t) });
          }}
        />
      )}
      {!q && mayShowOlder ? (
        <ShowOlderChats
          testId="sidebar-show-older"
          busy={olderBusy}
          failed={olderFailed}
          onPress={() => {
            setOlderBusy(true);
            void loadOlder().finally(() => setOlderBusy(false));
          }}
        />
      ) : null}
      </div>
      {busyAsk ? (
        <div
          role="alert"
          data-testid="sidebar-archive-busy"
          className="mx-1 mt-1.5 shrink-0 space-y-1.5 rounded-[10px] border hairline px-2.5 py-2 text-[12px] leading-relaxed text-zinc-400"
        >
          <p>
            “{busyAsk.row.title}” is still working: {busyAsk.running.join(", ")}. Archiving it stops that.
          </p>
          <div className="flex items-center gap-1">
            <button
              type="button"
              data-testid="sidebar-archive-busy-stop"
              onClick={() => void archiveOne(busyAsk.row, true)}
              className="btn-danger btn-sm"
            >
              Stop and archive
            </button>
            <button
              type="button"
              data-testid="sidebar-archive-busy-cancel"
              onClick={() => setBusyAsk(null)}
              className="btn-ghost btn-sm"
            >
              Cancel
            </button>
          </div>
        </div>
      ) : null}
      {problem ? (
        <p role="alert" data-testid="sidebar-archive-problem" className="shrink-0 px-2.5 pt-1.5 text-[12px] text-tone-danger">
          {problem}
        </p>
      ) : null}
      {drag.drag && drag.dropProps ? (
        <div className="mx-1 mt-1.5 shrink-0">
          <ArchiveDropZone
            testId="sidebar-archive-drop"
            words={dropWords(drag.drag, { noun: "chat" })}
            over={drag.over}
            dropProps={drag.dropProps}
          />
        </div>
      ) : note.note ? (
        <div className="mx-1 mt-1.5 shrink-0">
          <ArchivedNote
            key={note.note.at}
            testId="sidebar-archived-note"
            {...archivedNoteWords(
              note.note.rows.map((r) => r.title),
              { noun: "chat", place: "Archived chats" },
            )}
            onShow={() => {
              note.clear();
              onNavigate?.();
              router.push(ARCHIVED_CHATS_HREF);
            }}
            onBringBack={() => void bringBack(note.note?.rows ?? [])}
            onClose={note.clear}
          />
        </div>
      ) : null}
      <ArchivedChatsLink onNavigate={onNavigate} landed={landed} drop={drag.dropProps} over={drag.over} />
    </div>
  );
}
