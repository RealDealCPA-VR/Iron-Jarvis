"use client";

/**
 * RUNNING NOW (v1.352.0, G26) — the list the orb opens.
 *
 * One list, two places: the sidebar footer's orb opens it as a small popover
 * on the Help menu's surface (AppSidebar owns the popover, like the Help
 * menu), and Everything › Status's "Running" number opens it in place
 * (StatusOverview). The rows are `lib/runningNow.runningItems` over what the
 * daemon already serves — GET /sessions (active/queued runs) and the chat
 * list's running/waiting flags — and (harness gaps, fix 1) GET
 * /chat/turns/running for a Build coding session's reply, which neither of
 * the other two lists. No second vocabulary.
 *
 * Reads only while it is on screen: mounted = open. The run list is re-read
 * every RUNNING_POLL_MS (visible windows only) and at once whenever a run
 * starts or ends (any new frame of the orb's run start/end types,
 * RUN_EDGE_TYPES); the chat list comes from the one sidebar store
 * (`lib/chatList`), which already re-reads on a chat update and while a chat
 * is running. Elapsed times re-word every RUNNING_TICK_MS.
 *
 * Quiet grey rows, theme tokens only, no motion of its own.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { usePolledApi } from "@/lib/useApi";
import { useChatList } from "@/lib/chatList";
import { useEvents } from "@/lib/useEvents";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import {
  MAX_RUNNING_ROWS,
  RUNNING_MEDIA_PATH,
  RUNNING_NIGHT_PATH,
  RUNNING_POLL_MS,
  RUNNING_REPLIES_PATH,
  RUNNING_SESSIONS_PATH,
  RUNNING_TICK_MS,
  RUNNING_WORKFLOWS_PATH,
  runningItems,
  type RunningMediaRow,
  type RunningNightRow,
  type RunningReplyRow,
  type RunningSessionRow,
  type RunningWorkflowRow,
} from "@/lib/runningNow";
import { announceBuildSessionLink } from "@/lib/buildLinks";
import { announceBuildCodeLink } from "@/lib/buildAppLinks";
import { announceChatViewLink } from "@/lib/chatSurface";

/** The frames that start or end a run (the run half of the orb's
 *  MOOD_EVENT_TYPES). Any NEW one re-reads the list. v1.449.0 (plan 0h.5
 *  item 13): a workflow run's or a media job's end too — a finished one
 *  must leave the list at once, not at the next poll. */
export const RUN_EDGE_TYPES: readonly string[] = [
  "session.created",
  "session.completed",
  "agent.started",
  "agent.completed",
  "sessions.interrupted",
  "workflow.completed",
  "media.completed",
  "media.failed",
];

const EVENT_OPTS = { types: RUN_EDGE_TYPES };

export function RunningNow({
  onNavigate,
  headingId,
}: {
  /** Called when a row (or "All runs") is followed: closes the popover and
   *  the phone drawer. */
  onNavigate?: () => void;
  /** The heading's id, for the container's aria-labelledby. */
  headingId?: string;
}) {
  const sessions = usePolledApi<{ sessions?: RunningSessionRow[] }>(RUNNING_SESSIONS_PATH, RUNNING_POLL_MS);
  // Harness gaps (fix 1): a Build coding session's reply has no Session row
  // and is not in the chat list, so it is read from the daemon's running
  // replies (in memory there). An older Iron Jarvis without the route (404)
  // lists none, as before.
  const replies = usePolledApi<{ replies?: RunningReplyRow[] }>(RUNNING_REPLIES_PATH, RUNNING_POLL_MS);
  // v1.449.0 (plan 0h.5 item 13): workflow runs, media jobs and night tasks,
  // each from the daemon's own route. A route the daemon has not (404) or
  // media not available (503) lists none of that kind; the rest still show.
  const flows = usePolledApi<{ runs?: RunningWorkflowRow[] }>(RUNNING_WORKFLOWS_PATH, RUNNING_POLL_MS);
  const media = usePolledApi<{ jobs?: RunningMediaRow[] }>(RUNNING_MEDIA_PATH, RUNNING_POLL_MS);
  const night = usePolledApi<{ tasks?: RunningNightRow[] }>(RUNNING_NIGHT_PATH, RUNNING_POLL_MS);
  const chats = useChatList();
  const [now, setNow] = useState(() => Date.now());
  useVisibleInterval(() => setNow(Date.now()), RUNNING_TICK_MS);

  // A run that starts OR ends while the list is open shows at once. Keyed on
  // the newest start/end frame, not on an in-flight set: this subscription
  // only sees frames from its own mount, so a run that started BEFORE the
  // list opened is never "in flight" here, and its end would change nothing
  // (review v1.352.0: a finished run stayed listed until the next poll).
  const { events } = useEvents(100, EVENT_OPTS);
  const edgeKey = useMemo(() => {
    const e = events[0];
    return e ? `${e.id}|${e.type}|${e.ts}` : "";
  }, [events]);
  const reload = sessions.reload;
  const reloadReplies = replies.reload;
  const reloadFlows = flows.reload;
  const reloadMedia = media.reload;
  const reloadNight = night.reload;
  const seenRef = useRef(edgeKey);
  useEffect(() => {
    if (edgeKey === seenRef.current) return;
    seenRef.current = edgeKey;
    setNow(Date.now());
    reload();
    reloadReplies();
    reloadFlows();
    reloadMedia();
    reloadNight();
  }, [edgeKey, reload, reloadReplies, reloadFlows, reloadMedia, reloadNight]);

  const items = useMemo(
    () =>
      runningItems(sessions.data?.sessions ?? null, chats.threads, now, replies.data?.replies ?? null, {
        workflows: flows.data?.runs ?? null,
        media: media.data?.jobs ?? null,
        night: night.data?.tasks ?? null,
      }),
    [sessions.data, chats.threads, now, replies.data, flows.data, media.data, night.data],
  );
  const shown = items.slice(0, MAX_RUNNING_ROWS);
  const more = items.length - shown.length;
  // Nothing read yet: say so. A failed read (the daemon offline included)
  // never reads as "nothing is running" — the chats it does know still show.
  const first = sessions.data == null && sessions.error == null;
  const failed = sessions.data == null && sessions.error != null;

  return (
    <div data-testid="running-now">
      <div
        id={headingId}
        className="px-3 pb-1 pt-2 text-[11px] font-semibold uppercase tracking-wide text-zinc-500"
      >
        Running now
      </div>
      {first ? (
        <p role="status" className="px-3 py-2 text-[13px] text-zinc-500">
          Checking…
        </p>
      ) : (
        <>
          {items.length > 0 && (
            <ul className="space-y-0.5" aria-label="Running now">
              {shown.map((it) => (
                <li key={it.key}>
                  <Link
                    href={it.href}
                    onClick={() => {
                      // A coding session pressed while Build is already open:
                      // Next keeps the page on a query-only change, so the
                      // session is announced (lib/buildLinks).
                      // (v1.449.0) a night task opens its coding session the
                      // same way.
                      if (it.kind === "build" || it.kind === "night") announceBuildSessionLink(it.href);
                      // v1.414.0: a Build › Code session pressed while Build
                      // is already open (the same query-only rule).
                      else if (it.kind === "build_app") announceBuildCodeLink(it.href);
                      // v1.406.0 review: a chat pressed while the chat page
                      // shows its Code view brings the Chat view forward.
                      else if (it.kind === "chat") announceChatViewLink(it.href);
                      onNavigate?.();
                    }}
                    data-testid="running-row"
                    data-kind={it.kind}
                    data-waiting={it.waiting ? "true" : undefined}
                    title={it.title}
                    aria-label={`${it.line}: ${it.detail}`}
                    className="block rounded-lg px-3 py-2 hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
                  >
                    <span
                      className={`block truncate text-[13px] ${it.waiting ? "text-tone-warn" : "text-zinc-200"}`}
                      data-testid="running-row-line"
                    >
                      {it.line}
                    </span>
                    <span className="block truncate text-[12px] text-zinc-500">{it.detail}</span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
          {failed ? (
            <p role="status" data-testid="running-now-failed" className="px-3 py-2 text-[13px] text-zinc-400">
              Couldn’t check the runs just now.
            </p>
          ) : (
            items.length === 0 && (
              <p role="status" data-testid="running-now-empty" className="px-3 py-2 text-[13px] text-zinc-400">
                Nothing is running right now.
              </p>
            )
          )}
        </>
      )}
      {more > 0 && (
        <Link
          href="/sessions"
          onClick={() => onNavigate?.()}
          className="block rounded-lg px-3 py-1.5 text-[12px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200"
        >
          {more} more running · All runs
        </Link>
      )}
    </div>
  );
}

export default RunningNow;
