"use client";

/**
 * FROM MEMORY (next leaps 15-a, master plan R2.7, decision D-15.1).
 *
 * The quiet line "From memory: 3" in a reply's action row, beside the
 * receipt, and the small pop-up it opens: what Iron Jarvis was GIVEN from
 * memory for that reply (lib/memoryUsed). The owner's note: "a temporary
 * modal that disappears". So the pop-up
 *
 * - is drawn in a portal, FIXED beside the line and always inside the
 *   window (at 390 px it is the window's width less 16 px each side);
 * - is `role="status"` and NEVER takes focus: the composer stays the
 *   owner's; Escape closes it (and only it), except while another dialog,
 *   menu or open list has the keyboard: that Escape is left to it
 *   ({@link ownedElsewhere});
 * - fades after {@link SHOW_MS} untouched, and stays while the pointer or
 *   the keyboard focus is on it, or while a correction is being typed;
 * - opens by itself only when the page says so (`autoOpen`: the newest
 *   reply, the chat on screen and following its newest message, memory
 *   shaped the reply, items not shown in this chat yet, and the setting not
 *   "Only when I press") and its line is in view ({@link lineInView});
 * - on a kept preference or a client's preference, That's wrong lets the
 *   owner type the right one (Save) or Forget it, through the EXISTING
 *   routes of the store it is kept in; then "Fixed." with Undo (the
 *   journal's own Undo, `POST /undo/{id}`), or says plainly when it cannot;
 * - 15-b: EVERY kind has That's wrong: the right words (Save) or its second
 *   press, Forget it (a memory entry), Withdraw it (a recap) or Don't bring
 *   this up again (a note, an earlier chat, an agent run, a file, earlier
 *   work, project knowledge), through the daemon's one door
 *   (`POST /memory/used/fix`, which checks the item was this reply's). A
 *   note is never edited (D-15.2): it says so, and opens where it lives.
 *
 * No new panel and no new page: the same list also sits in the reply's
 * details (TurnReceipt's "From memory" lines).
 *
 * The pop-up is drawn over the page (a portal), so a chat that is mounted but
 * hidden (the Code view in front, {@link MemoryUsedHidden}) closes it and
 * never opens it by itself: it belongs to the chat on screen only.
 */

import Link from "next/link";
import { createContext, useCallback, useContext, useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { BookOpen, Loader2, X } from "lucide-react";
import { ApiError, del, patch, post } from "@/lib/api";
import {
  CANCEL,
  CLOSE_WORDS,
  FIX_ROUTE,
  HEADING,
  HEADING_NOTE,
  HEADING_NOTE_RUN,
  KEPT_AS_PREFERENCE,
  LINE_STAYS_OUT,
  NOT_EDITED,
  NO_UNDO,
  OPEN,
  OPEN_WHERE,
  PUT_BACK,
  SAVE,
  SHOW_MS,
  UNDO,
  WHICH_LINE,
  WRONG,
  actionIdOf,
  canFix,
  doneWords,
  fixBody,
  firstLine,
  fixPath,
  itemKey,
  itemWords,
  lineWords,
  moreWords,
  needsLine,
  notListedWords,
  otherFix,
  ownRoute,
  popupItems,
  rightPlaceholder,
  stateOf,
  whenWords,
  type FixState,
  type MemoryFix,
  type MemoryUsedItem,
} from "@/lib/memoryUsed";

const QUIET_BTN =
  "inline-flex min-h-7 items-center gap-1 rounded-md px-1.5 text-[12px] text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-300 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50";
const TEXT_BTN =
  "rounded px-1 text-[12px] text-zinc-400 underline decoration-zinc-600 underline-offset-2 transition-colors hover:text-zinc-100 disabled:opacity-50";
/** The pop-up's widest, and how far it keeps from the window's edge. */
const POP_W = 340;
const EDGE = 16;
/** The last part of SHOW_MS, in which the pop-up fades out. */
export const FADE_MS = 400;

type Done = { state: FixState | "undone"; actionId: string; kept?: boolean; line?: string };

/** True while the chat this line sits in is mounted but hidden (the chat
 *  page's Code view is in front). The chat page provides it. */
export const MemoryUsedHidden = createContext(false);
export type Place = { left: number; width: number; top?: number; bottom?: number; maxHeight?: number };

function messageOf(e: unknown): string {
  if (e instanceof ApiError) return e.message;
  if (e && typeof e === "object" && typeof (e as { message?: unknown }).message === "string")
    return (e as { message: string }).message;
  return "That did not go through.";
}

/** A dialog, menu or open list (the Ctrl K palette, a composer menu) that
 *  has the keyboard owns its Escape: the pop-up leaves it alone. */
const OWNS_ESCAPE =
  '[role="dialog"],[role="alertdialog"],[aria-modal="true"],[role="menu"],[role="listbox"],[aria-expanded="true"]';

export function ownedElsewhere(target: EventTarget | null, ...mine: (HTMLElement | null)[]): boolean {
  if (!target || typeof (target as Element).closest !== "function") return false;
  const el = target as Element;
  if (mine.some((m) => m && m.contains(el))) return false; // the pop-up or its own line
  if (el.matches?.(OWNS_ESCAPE)) return true;
  return !!el.closest(OWNS_ESCAPE);
}

/** The message box the pop-up must never cover (the chat page's composer
 *  card). Looked at in a browser at 390 px: below its line, the box reached
 *  over the message box. */
const KEEP_CLEAR = '[data-testid="chat-composer"]';
/** The chat's scrolling list: the part of the chat the owner can see. */
const CHAT_LIST = '[data-testid="chat-scroll"]';
/** Room for a short list (about two items) below the line. */
const ROOM = 220;
const GAP = 6;

type Box = { top: number; bottom: number };

function onScreenBox(el: Element | null | undefined, vh: number): DOMRect | null {
  const b = el?.getBoundingClientRect();
  return b && b.height > 0 && b.width > 0 && b.top < vh && b.bottom > 0 ? b : null;
}

/** The top of the message box when it is on screen and in the way, else
 *  null. It is in the way unless it sits wholly above a line that is itself
 *  on screen: a line at or below its top (the reader scrolled up, so the
 *  newest reply's line is under the message box or past the window's edge)
 *  is no reason to reach over it. */
function clearTop(r: Box, vh: number): number | null {
  try {
    const b = onScreenBox(document.querySelector(KEEP_CLEAR), vh);
    if (!b) return null;
    const lineOnScreen = r.top >= 0 && r.bottom <= vh;
    return b.bottom <= r.top && lineOnScreen ? null : b.top;
  } catch {
    return null; // no document: nothing to keep clear
  }
}

/** The lowest the pop-up may reach: the message box's top when it is in the
 *  way, else the window's bottom edge (less the gap). */
function floorFor(r: Box, vh: number): number {
  const clear = clearTop(r, vh);
  return Math.min(vh - EDGE, clear ?? Infinity) - GAP;
}

/** Where the pop-up sits for its line: beside it, never past the window's
 *  edge (at 390 px: the window's width less 16 px each side), and never over
 *  the message box: below the line only when a short list fits above the
 *  message box, else above the line, its lower edge above the message box
 *  too; `maxHeight` keeps a long list inside that room (it scrolls). */
export function placeBeside(anchor: HTMLElement | null): Place | null {
  if (!anchor || typeof window === "undefined") return null;
  const r = anchor.getBoundingClientRect();
  const vw = window.innerWidth || 0;
  const vh = window.innerHeight || 0;
  const width = Math.max(0, Math.min(POP_W, vw - EDGE * 2));
  const left = Math.min(Math.max(EDGE, r.left), Math.max(EDGE, vw - width - EDGE));
  const floor = floorFor(r, vh);
  const top = r.bottom + GAP;
  // Above the line: its lower edge at the line's top, and never lower than
  // the floor (a line under the message box or past the window's edge).
  const lowEdge = Math.min(r.top - GAP, floor);
  const above = lowEdge - EDGE;
  if (floor - top >= ROOM || above < ROOM) {
    const t = Math.max(EDGE, Math.min(top, floor));
    return { left, width, top: t, maxHeight: Math.max(0, Math.round(floor - t)) };
  }
  return { left, width, bottom: Math.max(EDGE, vh - lowEdge), maxHeight: Math.max(0, Math.round(above)) };
}

/** True when the whole line is in the visible part of the chat: inside the
 *  window and the chat's scrolling list, and above the message box. The
 *  pop-up opens BY ITSELF only then: a reader who scrolled up to earlier
 *  messages has the newest reply's line out of view, and a box opening there
 *  would sit nowhere near its reply (a press still opens it). A line with no
 *  size is not drawn, so it is not in view. */
export function lineInView(anchor: HTMLElement | null): boolean {
  if (!anchor || typeof window === "undefined") return false;
  const r = anchor.getBoundingClientRect();
  if (!(r.width > 0 && r.height > 0)) return false;
  const vw = window.innerWidth || 0;
  const vh = window.innerHeight || 0;
  let top = 0;
  let bottom = vh;
  try {
    const list = onScreenBox(anchor.closest(CHAT_LIST), vh);
    if (list) {
      top = Math.max(top, list.top);
      bottom = Math.min(bottom, list.bottom);
    }
  } catch {
    /* no list to measure: the window */
  }
  const clear = clearTop(r, vh);
  if (clear !== null) bottom = Math.min(bottom, clear);
  return r.top >= top && r.bottom <= bottom && r.right > 0 && r.left < vw;
}

export function MemoryUsed({
  items,
  more: notListed = 0,
  autoOpen = false,
  busy = false,
  readOnly = false,
  turnId = "",
  threadId = "",
  sessionId = "",
  onShown,
  onClosed,
}: {
  items: MemoryUsedItem[];
  /** 15-b: the reply's turn and chat, so a fix through the daemon's one door
   *  is checked against what THIS reply was given. Without a turn, only a
   *  preference and a client's preference (their own routes) can be fixed. */
  turnId?: string;
  threadId?: string;
  /** 15-c: on an agent run's page and card, the run (its session id): the
   *  box then speaks of "this run", and a fix through the daemon's one door
   *  is checked against what THAT run was given. */
  sessionId?: string;
  /** How many more the reply was given than `items` names (the daemon's
   *  `used_more`, past its cap of 24): counted on the line and said in the
   *  pop-up, never dropped without a word. */
  more?: number;
  /** The page decided this reply's pop-up appears by itself (once). */
  autoOpen?: boolean;
  /** A turn is running: a pop-up open when it started closes, and while it
   *  runs Escape is left to the composer (its Stop), never caught here. */
  busy?: boolean;
  /** An earlier message: listed only, nothing is changed from it. */
  readOnly?: boolean;
  /** The pop-up was shown (by itself or by a press): the page marks it. */
  onShown?: () => void;
  /** The pop-up went away. */
  onClosed?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const [fixing, setFixing] = useState<{ key: string; draft: string; line: string } | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [done, setDone] = useState<Record<string, Done>>({});
  const [error, setError] = useState<{ key: string; text: string } | null>(null);
  const [place, setPlace] = useState<Place | null>(null);
  const lineRef = useRef<HTMLButtonElement>(null);
  const popRef = useRef<HTMLDivElement>(null);
  const remaining = useRef(SHOW_MS);
  const popId = useId();
  const shownRef = useRef(onShown);
  shownRef.current = onShown;
  const closedRef = useRef(onClosed);
  closedRef.current = onClosed;
  const hidden = useContext(MemoryUsedHidden);
  const note = sessionId ? HEADING_NOTE_RUN : HEADING_NOTE;

  const show = useCallback(() => {
    remaining.current = SHOW_MS;
    setOpen(true);
    setPlace(placeBeside(lineRef.current));
    shownRef.current?.();
  }, []);

  const close = useCallback(() => {
    setOpen(false);
    setFixing(null);
    setHovered(false);
    setFocused(false);
    closedRef.current?.();
  }, []);

  // By itself: once, when the page says so, only while the chat is in front
  // (a chat hidden behind the Code view lets the moment pass) and only while
  // its line is in the visible part of the chat (a reader who scrolled up to
  // earlier messages is left alone: the box would open nowhere near its
  // reply). A press still opens it.
  const autoSeen = useRef(false);
  useEffect(() => {
    if (!autoOpen || autoSeen.current || !items.length) return;
    autoSeen.current = true;
    if (!hidden && lineInView(lineRef.current)) show();
  }, [autoOpen, items.length, show, hidden]);

  // The chat went behind the Code view: the pop-up over the page goes too.
  useEffect(() => {
    if (hidden && open) close();
  }, [hidden, open, close]);

  // A turn that starts closes it (once, as it starts: pressing the line
  // during the turn still opens it).
  const wasBusy = useRef(busy);
  useEffect(() => {
    if (busy && !wasBusy.current && open) close();
    wasBusy.current = busy;
  }, [busy, open, close]);

  // THE TIMER: SHOW_MS untouched (its last FADE_MS a fade), paused (not
  // restarted) while something holds it — the pointer, the keyboard focus,
  // a correction being typed or a fix on its way. A hold during the fade
  // takes the fade back, and the fade runs whole when the hold ends.
  const held = hovered || focused || pending !== null || !!fixing?.draft.trim();
  const [leaving, setLeaving] = useState(false);
  useEffect(() => {
    setLeaving(false);
    if (!open || held) return;
    const started = Date.now();
    const left = Math.max(FADE_MS, remaining.current);
    const fade = window.setTimeout(() => setLeaving(true), left - FADE_MS);
    const gone = window.setTimeout(close, left);
    return () => {
      window.clearTimeout(fade);
      window.clearTimeout(gone);
      remaining.current = Math.max(FADE_MS, left - (Date.now() - started));
    };
  }, [open, held, close]);

  // Escape closes the pop-up ONLY (caught first); inside a correction it
  // puts the line back first. While a turn runs, Escape is the composer's
  // Stop and is never caught here.
  useEffect(() => {
    if (!open || busy) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.isComposing) return;
      if (ownedElsewhere(e.target, popRef.current, lineRef.current)) return;
      e.stopPropagation();
      if (fixing && popRef.current?.contains(e.target as Node)) {
        setFixing(null);
        return;
      }
      close();
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [open, busy, fixing, close]);

  // Kept beside its line as the chat scrolls or the window changes size.
  useEffect(() => {
    if (!open) return;
    let frame = 0;
    const again = () => {
      if (frame) return;
      frame = window.requestAnimationFrame(() => {
        frame = 0;
        setPlace(placeBeside(lineRef.current));
      });
    };
    window.addEventListener("resize", again);
    window.addEventListener("scroll", again, true);
    return () => {
      if (frame) window.cancelAnimationFrame(frame);
      window.removeEventListener("resize", again);
      window.removeEventListener("scroll", again, true);
    };
  }, [open]);

  const pendingRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const contextKey = `${turnId ?? ""}\0${sessionId ?? ""}`;
  const prevContextKeyRef = useRef(contextKey);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
    };
  }, []);

  useEffect(() => {
    if (prevContextKeyRef.current === contextKey) return;
    prevContextKeyRef.current = contextKey;
    genRef.current += 1;
    pendingRef.current = false;
    setPending(null);
    setFixing(null);
    setDone({});
    setError(null);
  }, [contextKey]);

  async function fix(it: MemoryUsedItem, how: MemoryFix) {
    const key = itemKey(it);
    if (pendingRef.current) return;
    const text = (fixing?.key === key ? fixing.draft : "").trim();
    const line = fixing?.key === key ? fixing.line : "";
    if (how === "correct" && !text) return;
    if (needsLine(it, line)) return;
    const mine = genRef.current;
    pendingRef.current = true;
    setPending(key);
    setError(null);
    try {
      const asked: FixState =
        how === "correct" ? "fixed" : how === "exclude" ? "excluded" : it.kind === "recap" ? "withdrawn" : "forgotten";
      let res: unknown;
      // H-19: in an agent run's box every fix goes through the one door with
      // the run's session, so the DAEMON checks the item was given to that
      // run (a preference's own route would change any preference).
      if (ownRoute(it) && !sessionId) {
        // 15-a: a preference and a client's preference keep their own routes.
        const path = fixPath(it);
        res = how === "correct" ? await patch<unknown>(path, { text }) : await del<unknown>(path);
      } else {
        res = await post<unknown>(FIX_ROUTE, fixBody(it, how, turnId, threadId, text, line, sessionId));
      }
      if (!mountedRef.current || genRef.current !== mine) return;
      // The owner's right words are kept as a preference wherever the item's
      // own store cannot hold them (everything but a memory entry).
      const kept = !ownRoute(it) && it.kind !== "memory" && how === "correct";
      setDone((d) => ({
        ...d,
        [key]: { state: stateOf(res, asked), actionId: actionIdOf(res), kept, line: it.kind === "recap" ? line : "" },
      }));
      setFixing(null);
    } catch (e) {
      if (!mountedRef.current || genRef.current !== mine) return;
      setError({ key, text: messageOf(e) });
    } finally {
      if (genRef.current === mine) {
        pendingRef.current = false;
        if (mountedRef.current) setPending(null);
      }
    }
  }

  async function undo(it: MemoryUsedItem) {
    const key = itemKey(it);
    const d = done[key];
    if (!d?.actionId || pendingRef.current) return;
    const mine = genRef.current;
    pendingRef.current = true;
    setPending(key);
    setError(null);
    try {
      await post<unknown>(`/undo/${encodeURIComponent(d.actionId)}`, {});
      if (!mountedRef.current || genRef.current !== mine) return;
      setDone((all) => ({ ...all, [key]: { state: "undone", actionId: "" } }));
    } catch (e) {
      if (!mountedRef.current || genRef.current !== mine) return;
      setError({ key, text: messageOf(e) });
    } finally {
      if (genRef.current === mine) {
        pendingRef.current = false;
        if (mountedRef.current) setPending(null);
      }
    }
  }

  if (!items.length) return null;
  // 15-c: a run's page and card have no reply's details, so its box lists
  // every item it carries (it scrolls) and never points elsewhere.
  const listed = popupItems(items, !!sessionId);
  const more = items.length - listed.length;
  const extra = Math.max(0, notListed);

  const popup =
    open && typeof document !== "undefined"
      ? createPortal(
          <div
            ref={popRef}
            id={popId}
            role="status"
            aria-live="polite"
            aria-label={HEADING}
            data-testid="memory-used-popup"
            onPointerEnter={() => setHovered(true)}
            onPointerLeave={() => setHovered(false)}
            onMouseEnter={() => setHovered(true)}
            onMouseLeave={() => setHovered(false)}
            onFocus={() => setFocused(true)}
            onBlur={(e) => {
              if (!popRef.current?.contains(e.relatedTarget as Node | null)) setFocused(false);
            }}
            style={{
              position: "fixed",
              left: place?.left ?? EDGE,
              width: place?.width ?? POP_W,
              maxWidth: `calc(100vw - ${EDGE * 2}px)`,
              ...(place?.bottom !== undefined ? { bottom: place.bottom } : { top: place?.top ?? EDGE }),
              // Never over the message box: the room placeBeside measured.
              ...(place?.maxHeight !== undefined ? { maxHeight: `min(60vh, ${place.maxHeight}px)` } : {}),
              zIndex: 60,
            }}
            data-leaving={leaving ? "true" : "false"}
            className={`max-h-[60vh] overflow-y-auto rounded-xl border border-white/[0.08] bg-ink-900/95 px-3 py-2.5 text-[12px] text-zinc-300 shadow-xl backdrop-blur motion-safe:transition-opacity motion-safe:duration-300 ${
              leaving ? "opacity-0" : "opacity-100"
            }`}
          >
            <div className="flex items-start gap-2">
              <BookOpen size={12} aria-hidden="true" className="mt-0.5 shrink-0 text-accent-soft" />
              <div className="min-w-0 flex-1">
                <p className="font-medium text-zinc-200">{HEADING}</p>
                <p className="text-[11px] text-zinc-500">{note}</p>
              </div>
              <button
                type="button"
                data-testid="memory-used-close"
                onClick={close}
                aria-label={CLOSE_WORDS}
                title={CLOSE_WORDS}
                className="-mr-1 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
              >
                <X size={12} aria-hidden="true" />
              </button>
            </div>
            <ul className="mt-2 space-y-1.5" data-testid="memory-used-list">
              {listed.map((it) => {
                const key = itemKey(it);
                const d = done[key];
                const when = whenWords(it.when);
                const editing = fixing?.key === key;
                const other = otherFix(it);
                return (
                  <li key={key} data-testid="memory-used-item" data-kind={it.kind} className="min-w-0 leading-5">
                    <div className="flex min-w-0 flex-wrap items-baseline gap-x-1.5">
                      <span
                        className={`min-w-0 break-words ${
                          d && d.state !== "undone" && it.kind !== "recap" ? "text-zinc-500 line-through" : ""
                        }`}
                      >
                        {itemWords(it)}
                        {when ? <span className="text-zinc-500"> · {when}</span> : null}
                      </span>
                      {it.href && (
                        <Link href={it.href} className={TEXT_BTN}>
                          {OPEN}
                        </Link>
                      )}
                      {it.where && (
                        <a href={it.where} target="_blank" rel="noreferrer noopener" className={TEXT_BTN}>
                          {OPEN_WHERE}
                        </a>
                      )}
                      {!readOnly && canFix(it, turnId, sessionId) && !d && !editing && (
                        <button
                          type="button"
                          data-testid="memory-used-wrong"
                          onClick={() => setFixing({ key, draft: "", line: firstLine(it) })}
                          className={TEXT_BTN}
                        >
                          {WRONG}
                        </button>
                      )}
                    </div>
                    {editing && it.kind === "recap" && (it.lines?.length ?? 0) > 0 && (
                      <div role="group" aria-label={WHICH_LINE} data-testid="memory-used-lines" className="mt-1 min-w-0">
                        <p className="text-[11px] text-zinc-500">{WHICH_LINE}</p>
                        <ul className="mt-0.5 space-y-0.5">
                          {(it.lines ?? []).map((ln, n) => (
                            <li key={`${n}:${ln}`} className="min-w-0">
                              <button
                                type="button"
                                data-testid="memory-used-line-pick"
                                aria-pressed={fixing.line === ln}
                                onClick={() => setFixing({ ...fixing, line: ln })}
                                className={`w-full min-w-0 break-words rounded px-1.5 py-0.5 text-left text-[12px] transition-colors ${
                                  fixing.line === ln
                                    ? "bg-white/[0.08] text-zinc-100 ring-1 ring-accent/50"
                                    : "text-zinc-400 hover:bg-white/[0.04] hover:text-zinc-200"
                                }`}
                              >
                                {ln}
                              </button>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                    {editing && (
                      <form
                        className="mt-1 flex min-w-0 flex-wrap items-center gap-1.5"
                        onSubmit={(e) => {
                          e.preventDefault();
                          void fix(it, "correct");
                        }}
                      >
                        <input
                          data-testid="memory-used-right"
                          // The owner pressed That's wrong: the field is theirs
                          // now (the pop-up itself never takes the focus).
                          autoFocus
                          disabled={pending !== null}
                          aria-label={rightPlaceholder(it)}
                          placeholder={rightPlaceholder(it)}
                          value={fixing.draft}
                          maxLength={280}
                          onChange={(e) => setFixing({ ...fixing, draft: e.target.value })}
                          className="min-w-0 flex-1 basis-40 rounded-md border border-white/[0.1] bg-black/30 px-2 py-1 text-[12px] text-zinc-100 placeholder:text-zinc-600 focus:outline-none focus:ring-1 focus:ring-accent/50 disabled:opacity-50"
                        />
                        <button
                          type="submit"
                          data-testid="memory-used-save"
                          disabled={!fixing.draft.trim() || pending !== null || needsLine(it, fixing.line)}
                          className={TEXT_BTN}
                        >
                          {SAVE}
                        </button>
                        {other && (
                          <button
                            type="button"
                            data-testid="memory-used-forget"
                            data-action={other.action}
                            disabled={pending !== null || needsLine(it, fixing.line)}
                            onClick={() => void fix(it, other.action)}
                            className={TEXT_BTN}
                          >
                            {other.words}
                          </button>
                        )}
                        <button
                          type="button"
                          disabled={pending !== null}
                          onClick={() => setFixing(null)}
                          className={TEXT_BTN}
                        >
                          {CANCEL}
                        </button>
                        {pending === key && <Loader2 size={11} aria-hidden="true" className="animate-spin text-zinc-500" />}
                      </form>
                    )}
                    {d && (
                      <div data-testid="memory-used-done" data-state={d.state} className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[12px]">
                        {d.state === "undone" ? (
                          <span className="text-zinc-400">{PUT_BACK}</span>
                        ) : (
                          <>
                            <span className="text-accent-soft">{doneWords(d.state)}</span>
                            {d.line && (
                              <>
                                <span className="min-w-0 break-words text-zinc-500 line-through">{d.line}</span>
                                <span className="text-zinc-400">{LINE_STAYS_OUT}</span>
                              </>
                            )}
                            {d.kept && <span className="text-zinc-400">{KEPT_AS_PREFERENCE}</span>}
                            {it.kind === "note" && <span className="text-zinc-500">{NOT_EDITED}</span>}
                            {d.actionId ? (
                              <button
                                type="button"
                                data-testid="memory-used-undo"
                                disabled={pending !== null}
                                onClick={() => void undo(it)}
                                className={TEXT_BTN}
                              >
                                {UNDO}
                              </button>
                            ) : (
                              <span className="text-zinc-500">{NO_UNDO}</span>
                            )}
                          </>
                        )}
                      </div>
                    )}
                    {error?.key === key && (
                      <p role="alert" data-testid="memory-used-error" className="mt-0.5 text-[12px] text-tone-warn">
                        {error.text}
                      </p>
                    )}
                  </li>
                );
              })}
            </ul>
            {(more > 0 || extra > 0) && (
              <p data-testid="memory-used-more" className="mt-1.5 text-[11px] text-zinc-500">
                {more > 0 ? moreWords(more, extra) : notListedWords(extra)}
              </p>
            )}
          </div>,
          document.body,
        )
      : null;

  return (
    <>
      <button
        ref={lineRef}
        type="button"
        data-testid="memory-used-line"
        aria-expanded={open}
        aria-controls={open ? popId : undefined}
        onClick={() => (open ? close() : show())}
        title={note}
        className={QUIET_BTN}
      >
        <BookOpen size={11} aria-hidden="true" className="shrink-0" />
        {lineWords(items.length + extra)}
      </button>
      {popup}
    </>
  );
}
