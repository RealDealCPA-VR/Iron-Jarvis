"use client";

import Link from "next/link";
import { createContext, useContext, useRef, useState } from "react";
import { useDraggable } from "@dnd-kit/core";
import {
  GripVertical,
  Check,
  ChevronDown,
  ChevronRight,
  X,
  LoaderCircle,
  RotateCcw,
  MessageSquarePlus,
  Paperclip,
  Send,
  Users,
} from "lucide-react";
import { post, del, ApiError } from "@/lib/api";
import type { SessionView } from "@/lib/types";
import type { LaneId } from "@/lib/kanban";
import { StatusDot, ConfirmButton, LoaderInline } from "@/components/ui";
import AgentFace, { moodForStatus } from "@/components/agents/AgentFace";
import OriginChip from "@/components/sessions/OriginChip";
import TrustChip from "@/components/TrustChip";
import { outcomeLabel, stoppedChip, uncheckedChip, waitingLabel } from "@/components/sessions/SessionStatusBadge";
import { Badge, MockChip } from "@/components/ui";
import { providerDisplay } from "@/lib/onboarding";
import { timeAgo } from "@/lib/format";
import { agentDisplayName } from "@/lib/agentWorlds";
import { isGoalTry, withoutGoalList } from "@/lib/goalTryWords";
import { GoalTryDoorsNote } from "@/components/sessions/GoalTryDoorsNote";

export interface CardData {
  session: SessionView;
  lane: LaneId;
}

/**
 * Card-level actions (retry / dismiss / add-context) need the board's `reload`
 * and toast, but cards render through KanbanColumn, whose prop surface is
 * frozen — so the board provides them via context instead of threading new
 * props through the column.
 */
export interface KanbanCardActions {
  reload: () => void;
  notify: (kind: "ok" | "err", text: string) => void;
  busyIds?: ReadonlySet<string>;
}

export const KanbanActionsContext = createContext<KanbanCardActions | null>(null);

/**
 * Team nesting (v1.168.0, P5): the board derives parent/child session links
 * from `GET /sessions/teams` and lays children out under their parent's card.
 * KanbanColumn sits between the board and the cards with a frozen prop
 * surface, so — exactly like KanbanActionsContext above — the per-card layout
 * facts (depth, member count, collapsed) travel by context, keyed by id.
 * A board without the context (or a session without an entry) renders exactly
 * the pre-v1.168.0 card.
 */
export interface TeamCardInfo {
  /** 0 = root; >0 renders indented under the parent's card. */
  depth: number;
  /** Number of team members nested under this card (descendants on the board). */
  childCount: number;
  /** Whether this card's team is currently collapsed behind the badge. */
  collapsed: boolean;
  /**
   * The card's TRUE board lane — its own status/review, which for a nested
   * child DIFFERS from the column it renders in (children sit in the parent's
   * column). Every lane-keyed affordance must key off this, not the column:
   * a nested failed child otherwise loses Retry/Dismiss, a nested review
   * child loses Approve/Reject, and its drag payload lies to onDragEnd so
   * "Drop to approve" arms and then silently no-ops.
   */
  trueLane: LaneId;
}

export interface KanbanTeamState {
  info: ReadonlyMap<string, TeamCardInfo>;
  toggle: (id: string) => void;
}

export const KanbanTeamContext = createContext<KanbanTeamState | null>(null);

/** Read a File as raw base64 (FileReader gives a data: URL — strip the prefix). */
function readAsBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("could not read file"));
    reader.onload = () => {
      const res = String(reader.result);
      const comma = res.indexOf(",");
      resolve(comma >= 0 ? res.slice(comma + 1) : res);
    };
    reader.readAsDataURL(file);
  });
}

/** Purely presentational card body — shared by the live card and the drag overlay. */
export function CardInner({
  session,
  lane,
  dragging = false,
  overlay = false,
  busy,
  onApprove,
  onReject,
  dragHandle,
  footer,
  teamBadge,
}: {
  session: SessionView;
  lane: LaneId;
  dragging?: boolean;
  overlay?: boolean;
  busy?: boolean;
  onApprove?: () => void;
  onReject?: () => void;
  dragHandle?: React.ReactNode;
  /** Extra per-lane actions rendered inside the card (live card only, not the drag ghost). */
  footer?: React.ReactNode;
  /** "Team of N" toggle chip (live card only — the drag ghost has no toggle). */
  teamBadge?: React.ReactNode;
}) {
  // A PAUSED run (v1.227.0) also sits in the review lane, but it has no
  // review to approve or reject — its ask is answered on the session page.
  // The chip says what it is waiting for; a finished run that fell short of
  // the job wears the same amber (outcomeLabel) instead of reading as done.
  const waiting = waitingLabel(session);
  const outcome = outcomeLabel(session);
  // v1.352.0 (G17): a run the user (or Emergency stop) stopped shares the
  // Failed lane with real failures, so its card says "Stopped" in the one
  // status table's slate — the slate dot alone did not say it.
  const stopped = stoppedChip(session);
  // The intelligence plan, release 4: a card in the Done lane whose run had a
  // plan step nobody could check says so ("Done, 1 step not checked").
  const unchecked = uncheckedChip(session);
  const reviewable = lane === "review" && !waiting;
  const agentName = agentDisplayName(session.agent_type, session.origin);
  return (
    <div
      className={`group/card relative rounded-xl border bg-ink-850/90 p-3.5 transition-all duration-200 ${
        overlay
          ? "border-accent/40 shadow-glow rotate-[1.5deg] scale-[1.02]"
          : "border-white/[0.07] hover:border-white/[0.14] hover:bg-ink-800/90 hover:shadow-card-hover"
      } ${dragging ? "opacity-40" : ""}`}
    >
      <div className="flex items-start gap-2">
        <StatusDot status={reviewable ? "review" : session.status} className="mt-1.5" />
        <p className="flex-1 line-clamp-2 text-[13px] font-medium leading-snug text-zinc-100">
          {/* Leap 08-b: a goal's try reads in its goal's words. */}
          {withoutGoalList(session.task) || "(untitled task)"}
        </p>
        {dragHandle}
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-x-2 gap-y-1.5">
        {/* v1.315.0 (UX wave 3, one AI identity): a mission's coordinator
            reads "Jarvis" with Jarvis's face — the name the mission screen
            gives it — never the internal "supervisor"; every other id keeps
            its text, title-cased by `capitalize`. The raw id rides the title
            (the card is a record of what ran). */}
        <span
          title={session.agent_type}
          className="inline-flex items-center gap-1 rounded-md bg-white/[0.05] px-1.5 py-0.5 text-[11px] font-medium capitalize text-zinc-300"
        >
          {/* The agent's face replaces the generic Cpu glyph (v1.171.0):
              identity from the agent type, mood from the card's REAL status
              via the shared moodForStatus mapping. Nested team children are
              SessionCards too, so they carry their own face for free.
              Decorative (title="" + aria-hidden): the agent type is the
              visible text right beside it — the default SVG <title> made this
              chip read "codercoder" and doubled every get-by-text (the exact
              ambiguity that forced title="" on TeamTree). */}
          <span aria-hidden="true" className="contents">
            <AgentFace
              name={agentName === "Jarvis" ? "jarvis" : session.agent_type}
              mood={moodForStatus(session.status)}
              size={16}
              title=""
            />
          </span>
          {agentName}
        </span>
        {/* v1.314.0 (UX wave 2): the provider reads in plain words. A demo
            run's ONLY disclosure on a card used to be a bare monospace "mock"
            chip, so it becomes the shared MockChip ("demo model") — never
            dropped. A real provider keeps its chip, raw id in the title
            (the card is a record of what ran). */}
        {session.provider === "mock" ? (
          <MockChip />
        ) : (
          <span
            title={session.model ? `${session.provider} / ${session.model}` : session.provider}
            className="rounded-md bg-white/[0.05] px-1.5 py-0.5 text-[11px] text-zinc-400"
          >
            {providerDisplay(session.provider)}
          </span>
        )}
        {/* Provenance (v1.168.0): who dispatched this session. Renders nothing
            for the (historically most common) untagged user-started case. */}
        <OriginChip origin={session.origin} />
        {/* Trust posture (v1.298.0): a run that started unattended or read
            flagged content says so beside its origin. Nothing on full trust. */}
        <TrustChip
          trust={session.trust}
          reason={session.trust_reason}
          taintedAt={session.tainted_at}
        />
        {/* v1.330.0 (calm wave 12): the calm chip, no border, the amber on
            its dot. The board lives on the calm surfaces (the chat drawer's
            Board, the Agents page's project board) and keeps one look on the
            Sessions board too. */}
        {waiting && (
          <span data-testid="session-waiting-chip" className="contents">
            <Badge value={waiting} tone="amber" keepCase variant="calm" />
          </span>
        )}
        {!waiting && outcome && (
          <span data-testid="session-outcome-chip" className="contents">
            <Badge value={outcome} tone="amber" keepCase variant="calm" />
          </span>
        )}
        {!waiting && !outcome && unchecked && (
          <span data-testid="session-unchecked-chip" className="contents">
            <Badge value={unchecked.word} tone={unchecked.tone} keepCase variant="calm" />
          </span>
        )}
        {!waiting && !outcome && stopped && (
          <span data-testid="session-stopped-chip" className="contents">
            <Badge value={stopped.word} tone={stopped.tone} keepCase variant="calm" />
          </span>
        )}
        {teamBadge}
        <span className="ml-auto text-[11px] tabular-nums text-zinc-500">
          {timeAgo(session.created_at)}
        </span>
      </div>

      {reviewable && (
        <div className="mt-3 flex items-center gap-2 border-t border-white/[0.06] pt-3">
          <button
            type="button"
            disabled={busy}
            onPointerDown={(e) => e.stopPropagation()}
            onClick={(e) => {
              e.stopPropagation();
              onApprove?.();
            }}
            className="flex flex-1 items-center justify-center gap-1.5 rounded-lg border border-tone-success/30 bg-tone-success/10 px-2 py-1.5 text-[12px] font-semibold text-tone-success transition-colors hover:bg-tone-success/20 disabled:opacity-40"
          >
            {busy ? <LoaderCircle size={13} className="animate-spin-slow" /> : <Check size={13} />}
            Approve
          </button>
          <button
            type="button"
            disabled={busy}
            onPointerDown={(e) => e.stopPropagation()}
            onClick={(e) => {
              e.stopPropagation();
              onReject?.();
            }}
            className="flex flex-1 items-center justify-center gap-1.5 rounded-lg border border-tone-danger/30 bg-tone-danger/10 px-2 py-1.5 text-[12px] font-semibold text-tone-danger transition-colors hover:bg-tone-danger/20 disabled:opacity-40"
          >
            <X size={13} />
            Reject
          </button>
        </div>
      )}

      {footer}
    </div>
  );
}

export function SessionCard({
  session,
  lane,
  busy,
  onApprove,
  onReject,
}: {
  session: SessionView;
  lane: LaneId;
  busy?: boolean;
  onApprove: () => void;
  onReject: () => void;
}) {
  // Team layout (v1.168.0): depth indents a child under its parent; a parent
  // with members gets the "Team of N" toggle. No context / no entry = flat.
  const actions = useContext(KanbanActionsContext);
  const team = useContext(KanbanTeamContext);
  const effectiveBusy = Boolean(busy || actions?.busyIds?.has(session.id));
  const teamInfo = team?.info.get(session.id);
  const depth = teamInfo?.depth ?? 0;
  const childCount = teamInfo?.childCount ?? 0;
  // The `lane` prop is where the card SITS (its column); a nested child sits
  // in its PARENT'S column, so every lane-keyed affordance — the drag payload,
  // the review Approve/Reject, the failed Retry/Dismiss, the status dot —
  // keys off the card's own TRUE lane instead. Flat cards are unchanged
  // (trueLane === column lane), and without the context the fallback is the
  // pre-v1.168.0 card.
  const effLane = teamInfo?.trueLane ?? lane;

  const { setNodeRef, listeners, attributes, isDragging } = useDraggable({
    id: session.id,
    data: { lane: effLane },
  });

  // Lane-specific extras: failed cards get Retry/Dismiss, review cards get an
  // inline "Add context" form. Rendered only on the live card (never the ghost).
  const footer =
    effLane === "failed" || effLane === "stopped" ? (
      <FailedActions session={session} />
    ) : session.waiting_on?.approval_id ? (
      // Paused run (v1.227.0): "Add context" posts /continue, which a
      // running session cannot take — the ask is answered on its page.
      <WaitingFooter session={session} />
    ) : effLane === "review" ? (
      // H-3: a goal's try takes no follow-up (its goal's next try goes on):
      // where "Add context" would be, the card says so.
      isGoalTry(session.origin) ? (
        <div
          className="pointer-events-auto mt-2.5 border-t border-white/[0.06] pt-2.5"
          onPointerDown={(e) => e.stopPropagation()}
          onClick={(e) => e.stopPropagation()}
        >
          <GoalTryDoorsNote />
        </div>
      ) : (
        <AddContext session={session} />
      )
    ) : undefined;

  const teamBadge =
    team && childCount > 0 ? (
      <button
        type="button"
        data-testid="team-badge"
        aria-expanded={!teamInfo?.collapsed}
        title={
          teamInfo?.collapsed
            ? `Show the ${childCount} team member${childCount === 1 ? "" : "s"} under this session`
            : `Hide the ${childCount} team member${childCount === 1 ? "" : "s"} under this session`
        }
        onPointerDown={(e) => e.stopPropagation()}
        onClick={(e) => {
          e.stopPropagation();
          team.toggle(session.id);
        }}
        className="inline-flex items-center gap-1 rounded-md border border-accent/25 bg-accent/[0.08] px-1.5 py-0.5 text-[11px] font-medium text-accent-soft transition-colors hover:bg-accent/[0.16]"
      >
        <Users size={11} aria-hidden="true" />
        Team of {childCount}
        {teamInfo?.collapsed ? (
          <ChevronRight size={11} aria-hidden="true" />
        ) : (
          <ChevronDown size={11} aria-hidden="true" />
        )}
      </button>
    ) : undefined;

  // A stretched <Link> is the keyboard-accessible primary action ("open session").
  // The card itself is NOT an interactive element, so the drag handle + approve/
  // reject buttons aren't nested inside a role=button (axe nested-interactive), and
  // the action is reachable by keyboard (was a click-only div). The content layer is
  // pointer-events-none so a body click falls through to the link; buttons re-enable.
  return (
    <div
      ref={setNodeRef}
      data-team-depth={depth}
      className={`relative rounded-xl ${
        depth > 0 ? "border-l-2 border-accent/20 pl-2" : ""
      }`}
      style={depth > 0 ? { marginLeft: depth * 12 } : undefined}
    >
      <Link
        href={`/sessions/${session.id}`}
        aria-label={`Open run: ${withoutGoalList(session.task) || "untitled task"}`}
        className="absolute inset-0 z-0 rounded-xl outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
      />
      <div className="pointer-events-none relative z-10 [&_button]:pointer-events-auto">
        <CardInner
          session={session}
          lane={effLane}
          dragging={isDragging}
          busy={effectiveBusy}
          onApprove={onApprove}
          onReject={onReject}
          footer={footer}
          teamBadge={teamBadge}
          dragHandle={
            <button
              type="button"
              aria-label="Drag card"
              {...listeners}
              {...attributes}
              className="-m-1 cursor-grab rounded-md p-1 text-zinc-600 opacity-0 outline-none transition-opacity hover:text-zinc-300 active:cursor-grabbing group-hover/card:opacity-100 [@media(hover:none)]:opacity-100 focus-visible:opacity-100 focus-visible:ring-2 focus-visible:ring-accent/40"
            >
              <GripVertical size={15} aria-hidden="true" />
            </button>
          }
        />
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/*  Paused run (v1.227.0): the ask is answered on the session page             */
/* -------------------------------------------------------------------------- */

function WaitingFooter({ session }: { session: SessionView }) {
  return (
    <div className="pointer-events-auto mt-2.5 border-t border-white/[0.06] pt-2.5">
      <Link
        href={`/sessions/${session.id}`}
        onPointerDown={(e) => e.stopPropagation()}
        onClick={(e) => e.stopPropagation()}
        className="inline-flex items-center gap-1.5 rounded-lg border border-tone-warn/30 bg-tone-warn/[0.08] px-2 py-1 text-[11px] font-medium text-tone-warn transition-colors hover:bg-tone-warn/[0.16]"
      >
        Answer on the session page →
      </Link>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/*  Failed lane: Retry / Dismiss                                               */
/* -------------------------------------------------------------------------- */

// NOTE on both footers: the card's content layer is pointer-events-none (so body
// clicks fall through to the stretched link) with only buttons re-enabled —
// `pointer-events-auto` on the container re-enables the textarea/inputs too, and
// the container-level stopPropagation follows the existing card-button precedent.

function FailedActions({ session }: { session: SessionView }) {
  const actions = useContext(KanbanActionsContext);
  const [retrying, setRetrying] = useState(false);
  const [dismissing, setDismissing] = useState(false);
  const busyRef = useRef(false);
  if (!actions) return null;
  const { reload, notify } = actions;
  // H-3 (fix 2): a goal's try is never retried here: the goal's next try
  // takes up its list, inside the goal's budget. The card says so instead.
  const goalTry = isGoalTry(session.origin);
  const busy = retrying || dismissing;

  async function retry() {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    setRetrying(true);
    try {
      await post<SessionView>(`/sessions/${encodeURIComponent(session.id)}/rerun?wait=false`);
      notify("ok", "Retry started. A fresh run is underway.");
      reload();
    } catch (err) {
      notify("err", `Could not retry: ${err instanceof ApiError ? err.message : String(err)}`);
    } finally {
      busyRef.current = false;
      setRetrying(false);
    }
  }

  async function dismiss() {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    setDismissing(true);
    try {
      await del<unknown>(`/sessions/${encodeURIComponent(session.id)}`);
      notify("ok", "Session dismissed.");
      reload();
    } catch (err) {
      notify("err", `Could not dismiss: ${err instanceof ApiError ? err.message : String(err)}`);
    } finally {
      busyRef.current = false;
      setDismissing(false);
    }
  }

  return (
    <div
      className="pointer-events-auto mt-3 flex flex-wrap items-center gap-2 border-t border-white/[0.06] pt-3"
      onPointerDown={(e) => e.stopPropagation()}
      onClick={(e) => e.stopPropagation()}
    >
      {goalTry && <GoalTryDoorsNote className="w-full" />}
      {/* v1.330.0 (calm wave 13): Retry is the row's one primary, in the calm
          Dismiss's own shape (CALM_CONFIRM.base: 12px, at least 28px tall,
          no border) so the two buttons share a height; a quiet accent fill
          and accent text are what make it the one to press. */}
      {!goalTry && (
        <button
          type="button"
          disabled={busy}
          onClick={retry}
          data-testid="failed-retry"
          className="inline-flex min-h-7 flex-1 items-center justify-center gap-1.5 rounded-lg bg-accent/10 px-2.5 py-1.5 text-xs font-medium text-accent-soft transition-colors hover:bg-accent/[0.16] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:opacity-50"
        >
          {retrying ? <LoaderCircle size={13} className="animate-spin-slow" /> : <RotateCcw size={13} />}
          Retry
        </button>
      )}
      <ConfirmButton
        variant="calm"
        label="Dismiss"
        confirmLabel="Confirm?"
        title="Remove this session permanently"
        onConfirm={dismiss}
        disabled={busy}
        className="flex-1 justify-center py-1.5"
      />
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/*  Review lane: inline "Add context" form                                     */
/* -------------------------------------------------------------------------- */

function AddContext({ session }: { session: SessionView }) {
  const actions = useContext(KanbanActionsContext);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const [sending, setSending] = useState(false);
  const sendingRef = useRef(false);
  const [attaching, setAttaching] = useState(false);
  const [attached, setAttached] = useState<{ name: string; path: string } | null>(null);
  if (!actions) return null;
  const { reload, notify } = actions;

  async function onAttach(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    e.target.value = ""; // allow re-selecting the same file
    if (!file) return;
    setAttaching(true);
    try {
      const content_b64 = await readAsBase64(file);
      const res = await post<{ path: string; name: string; bytes: number }>(
        "/documents/upload",
        { filename: file.name, content_b64 },
      );
      setAttached({ name: res.name, path: res.path });
    } catch (err) {
      notify("err", `Could not upload: ${err instanceof ApiError ? err.message : String(err)}`);
    } finally {
      setAttaching(false);
    }
  }

  async function submit() {
    const text = note.trim();
    if (!text || sendingRef.current || sending) return;
    sendingRef.current = true;
    setSending(true);
    try {
      const message = attached ? `${text}\n\nAttached file: ${attached.path}` : text;
      await post<SessionView>(`/sessions/${encodeURIComponent(session.id)}/continue`, { message, wait: false });
      notify(
        "ok",
        "Context sent. The agent is revising, and a new review will appear (the original stays until it lands).",
      );
      setOpen(false);
      setNote("");
      setAttached(null);
      reload();
    } catch (err) {
      notify("err", `Could not send context: ${err instanceof ApiError ? err.message : String(err)}`);
    } finally {
      sendingRef.current = false;
      setSending(false);
    }
  }

  return (
    <div
      className="pointer-events-auto mt-2.5 border-t border-white/[0.06] pt-2.5"
      onPointerDown={(e) => e.stopPropagation()}
      onClick={(e) => e.stopPropagation()}
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-2 py-1 text-[11px] font-medium text-zinc-400 transition-colors hover:border-accent/30 hover:text-accent-soft"
      >
        <MessageSquarePlus size={12} />
        {open ? "Cancel" : "Add context"}
      </button>

      {open && (
        <div className="mt-2 space-y-2">
          <textarea
            value={note}
            onChange={(e) => setNote(e.target.value)}
            rows={3}
            placeholder="What should change / extra context…"
            className="w-full resize-y rounded-lg border border-white/10 bg-ink-900/70 px-2.5 py-2 text-[12px] text-zinc-200 transition-colors placeholder:text-zinc-600 focus:border-accent/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
          />
          <div className="flex flex-wrap items-center gap-2">
            <input ref={fileRef} type="file" className="hidden" onChange={onAttach} />
            <button
              type="button"
              onClick={() => fileRef.current?.click()}
              disabled={attaching}
              className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-2 py-1 text-[11px] text-zinc-400 transition-colors hover:border-accent/30 hover:text-accent-soft disabled:opacity-50"
            >
              {attaching ? (
                <LoaderInline label="Uploading…" />
              ) : (
                <>
                  <Paperclip size={12} /> Attach file
                </>
              )}
            </button>
            {attached && (
              <span className="min-w-0 truncate text-[11px] text-tone-success">
                Attached {attached.name}
              </span>
            )}
            <button
              type="button"
              disabled={sending || attaching || !note.trim()}
              onClick={submit}
              className="ml-auto inline-flex items-center gap-1.5 rounded-lg border border-accent/30 bg-accent/10 px-2.5 py-1 text-[11px] font-semibold text-accent-soft transition-colors hover:bg-accent/20 disabled:opacity-40"
            >
              {sending ? (
                <LoaderInline label="Sending…" />
              ) : (
                <>
                  <Send size={12} /> Send
                </>
              )}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
