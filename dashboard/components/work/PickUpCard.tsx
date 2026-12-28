"use client";

/**
 * PICK UP WHERE YOU LEFT OFF (next leaps 04-a; build-out plan R2.1, idea 04):
 * the card under the folder chip of a NEW chat, a new Chat › Code session and
 * a new Build › Code session. lib/pickUp.ts holds the words and the rules;
 * the daemon's `workmap/pickup.py` decides what the card holds.
 *
 * - Read ONCE per folder (and per Local only switch), never polled. Nothing
 *   is drawn while it is read, or for a folder with no earlier work.
 * - The full card only when the daemon says `full` (D-04.4: something still
 *   open, or the last work in the past 30 days); otherwise one quiet line,
 *   "Last here: 12 Mar", that opens it.
 * - ONE main action, Continue (G4): the host sends `CONTINUE_SENTENCE` and
 *   nothing else, and names the new chat or session `continuedTitle(card)`
 *   (the work it continues, never the sentence). A second press while the
 *   first is still being sent does nothing. The rest are quiet: the last
 *   work's title opens it, the cross hides the card for this folder until
 *   new work is on record.
 * - `tool` (Build › Code): the user's own coding tool is told only the
 *   sentence, never what the card lists, and the card SAYS so under
 *   Continue (`PICK_UP_TOOL_NOTE`), not only in a hover.
 * - `hidden` (the host's box holds words or files, or a file is still going
 *   up): the card steps aside, as the next-step box does, so a draft is
 *   never replaced by Continue, nor sent with it.
 * - A failed read says so in words, with Try again (never "nothing here");
 *   an Iron Jarvis without this read (a 404) draws nothing.
 *
 * OPEN ITEMS (next leaps 04-b, R2.13): "Still open" holds EVERY open item of
 * the folder, however old, oldest first (the first three, then "Show N
 * more"). Each has ONE main press, Continue (only where the host can say
 * which item: `onContinueItem`, the new chat; it sends `PICK_ITEM_SENTENCE`
 * with the item's id), and a ⋯ menu with Done and No longer needed. Where
 * later work seems to have done one, the card ASKS: "This may be done. Mark
 * it done?" with Mark it done and Not yet (D-04.3: it never closes by
 * itself). "Closed lately" starts FOLDED; each closed item's ⋯ menu has
 * Reopen. Each answer is one POST, and the card moves the item only when the
 * daemon's answer says it moved; a failed press says so in words.
 *
 * CONTINUE FROM A CLIENT'S PAGE (next leaps 04-c, R3.37): "Where things
 * stand" opens 03-a's new-chat door for a folder and asks this card, through
 * the host's `continueOnRead`, to press its own Continue. Asked ONCE per
 * folder, on its first read made once the host has SETTLED the new chat
 * (`settling` false: its Local only switch from the owner's setting, its
 * project), with that settled switch: a card that shows the work the page
 * showed (`askMatches`) sends CONTINUE_SENTENCE (the same press); a card
 * showing other work says so and sends nothing; a folder with nothing here
 * for this chat says that nothing was sent; a failed read never sends later;
 * words or files in the box drop the ask.
 *
 * COMPARE WITH LAST TIME (next leaps 04-d, R5.3): on the full card, "Last
 * time you did this (March 2025): 4 files, 2 decisions." (the daemon's
 * `last_time`: the same work, at least 25 days earlier, in this folder or
 * this client's own folders) and, when it is another time, "A year ago
 * (…)". Where the host can say which piece (`onCompare`, the new chat), a
 * quiet TEXT press, "Compare with last time", sends COMPARE_SENTENCE with
 * that piece's id (the chat body's `compare_with`); the reply is told that
 * piece and its recap. One press at a time, as Continue.
 */

import Link from "next/link";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { ArrowRight, ChevronDown, ChevronRight, MoreHorizontal, X } from "lucide-react";

import { LoadFailedLine } from "@/components/LoadFailedLine";
import { useComposerEmpty } from "@/components/chat/NextStepBox";
import { get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import type { ComposerStore } from "@/lib/composerStore";
import { couldnt, failureOf, serverSentence, type FailureLike } from "@/lib/loadFailed";
import {
  PICK_UP_CHANGE_FAILED,
  PICK_UP_CLOSED_LATELY,
  PICK_UP_COMPARE,
  PICK_UP_COMPARE_TITLE,
  PICK_UP_CONTINUE,
  PICK_UP_DECIDED,
  PICK_UP_DIFFERENT_WORK,
  PICK_UP_DONE,
  PICK_UP_FAILED_THING,
  PICK_UP_HIDE,
  PICK_UP_ITEM_CONTINUE,
  PICK_UP_ITEM_CONTINUE_TITLE,
  PICK_UP_ITEM_DONE,
  PICK_UP_ITEM_DROP,
  PICK_UP_ITEM_MENU,
  PICK_UP_ITEM_REOPEN,
  PICK_UP_LINES_SHOWN,
  PICK_UP_MAYBE_DONE,
  PICK_UP_MAYBE_NO,
  PICK_UP_MAYBE_YES,
  PICK_UP_NOTHING_TO_CONTINUE,
  PICK_UP_PENDING,
  PICK_UP_STILL_OPEN,
  PICK_UP_TOOL_NOTE,
  aYearAgoWords,
  afterAnswer,
  askMatches,
  closedWords,
  continueTitle,
  decodePickUp,
  hideFor,
  isHidden,
  lastHereWords,
  lastTimeYouDidThis,
  lastTimeWords,
  moreWords,
  openItemClosePath,
  openItemReopenPath,
  outcomeWords,
  pickUpPath,
  showMoreWords,
  type ContinueAsk,
  type PickUp,
  type PickUpClosed,
  type PickUpEarlier,
  type PickUpItem,
} from "@/lib/pickUp";

// `local`: the Local only switch the read was made with (04-c offers an ask
// only to a read made with the chat's settled switch).
type Read =
  | { state: "idle" }
  | { state: "reading"; folder: string; local: boolean }
  | { state: "none"; folder: string; local: boolean }
  | { state: "failed"; folder: string; local: boolean; error: FailureLike }
  | { state: "card"; folder: string; local: boolean; card: PickUp };

type Answer = "done" | "dropped" | "reopen";

const QUIET_LINK =
  "rounded-sm text-zinc-300 underline decoration-white/20 underline-offset-2 transition-colors hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60";
const QUIET_PRESS =
  "rounded-md px-1.5 py-0.5 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-40";
const MENU_ITEM =
  "flex w-full rounded-lg px-2.5 py-1.5 text-left text-[12px] text-zinc-300 hover:bg-white/[0.06] disabled:opacity-40";

function Lines({ label, rows, testId }: { label: string; rows: readonly string[]; testId: string }) {
  if (rows.length === 0) return null;
  const shown = rows.slice(0, PICK_UP_LINES_SHOWN);
  const more = moreWords(rows.length - shown.length);
  return (
    <div data-testid={testId} className="min-w-0">
      <p className="text-zinc-500">{label}</p>
      <ul className="min-w-0 space-y-0.5">
        {shown.map((t, i) => (
          <li key={i} className="min-w-0 pl-2 text-zinc-300 [overflow-wrap:anywhere]">
            {t}
          </li>
        ))}
      </ul>
      {more ? <p className="pl-2 text-zinc-500">{more}</p> : null}
    </div>
  );
}

/** The ⋯ menu of one item: its presses, as menu items. Escape (with the
 *  focus on ⋯ or in the menu) closes it and puts the focus back on ⋯; a
 *  press anywhere outside it closes it, as the chat's other ⋯ menus do.
 *  Opened on a row at the window's bottom edge (a phone), it scrolls just
 *  enough to be seen: it opens below its row, inside the page's own
 *  scrolling area, which never clips it (opened at 390 px). */
function ItemMenu({
  id,
  label,
  open,
  busy,
  onToggle,
  onClose,
  children,
}: {
  id: string;
  label: string;
  open: boolean;
  busy: boolean;
  onToggle: () => void;
  /** Close THIS menu (a no-op when another one is open). */
  onClose: () => void;
  children: ReactNode;
}) {
  const boxRef = useRef<HTMLSpanElement | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);
  const closeRef = useRef(onClose);
  useEffect(() => {
    closeRef.current = onClose;
  });
  useEffect(() => {
    if (open) listRef.current?.scrollIntoView?.({ block: "nearest" });
  }, [open]);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: Event) => {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) closeRef.current();
    };
    document.addEventListener("pointerdown", onDown);
    document.addEventListener("mousedown", onDown);
    return () => {
      document.removeEventListener("pointerdown", onDown);
      document.removeEventListener("mousedown", onDown);
    };
  }, [open]);
  return (
    <span
      ref={boxRef}
      className="relative shrink-0"
      onKeyDown={(e) => {
        if (e.nativeEvent.isComposing || e.keyCode === 229) return;
        if (e.key !== "Escape" || !open) return;
        e.stopPropagation();
        closeRef.current();
        triggerRef.current?.focus();
      }}
    >
      <button
        ref={triggerRef}
        type="button"
        data-testid={`pick-up-item-menu-${id}`}
        aria-label={`${PICK_UP_ITEM_MENU}: ${label}`}
        title={PICK_UP_ITEM_MENU}
        aria-haspopup="menu"
        aria-expanded={open}
        disabled={busy}
        onClick={onToggle}
        className="grid h-6 w-6 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-40"
      >
        <MoreHorizontal size={13} aria-hidden="true" />
      </button>
      {open ? (
        <div
          ref={listRef}
          role="menu"
          aria-label={label}
          data-testid={`pick-up-item-menu-list-${id}`}
          className="absolute right-0 top-full z-30 mt-0.5 w-44 space-y-0.5 rounded-xl border border-white/10 bg-zinc-900 p-1 shadow-lg shadow-black/40"
        >
          {children}
        </div>
      ) : null}
    </span>
  );
}

const textsOf = (rows: readonly { text: string }[]) => rows.map((r) => r.text);

export function PickUpCard({
  folder,
  local = false,
  chatCode = false,
  tool = false,
  hidden = false,
  disabled = false,
  settling = false,
  onContinue,
  onContinueItem,
  onCompare,
  continueOnRead,
}: {
  /** The folder the new chat or session is in; null / "" = none (nothing drawn). */
  folder: string | null | undefined;
  /** The new chat or session is Local only (its Local only work is shown). */
  local?: boolean;
  /** A new Chat › Code session (no card for a folder inside a project). */
  chatCode?: boolean;
  /** Build › Code: the user's own coding tool is not shown this card. */
  tool?: boolean;
  /** The host's box holds words or files (one still going up included):
   *  the card steps aside. */
  hidden?: boolean;
  /** The host is starting something already. */
  disabled?: boolean;
  /** Send CONTINUE_SENTENCE (and nothing else), naming the new chat or
   *  session `continuedTitle(card)`. A promise holds the press. */
  onContinue: (card: PickUp) => void | Promise<unknown>;
  /** 04-b: send PICK_ITEM_SENTENCE with this item's id (the chat body's
   *  `pick_up_item`). Left out (a host that cannot say which item): an item
   *  has no Continue of its own, only its ⋯ menu. */
  onContinueItem?: (card: PickUp, item: PickUpItem) => void | Promise<unknown>;
  /** 04-d: send COMPARE_SENTENCE with this earlier piece's id (the chat
   *  body's `compare_with`). Left out (a host that cannot say which piece):
   *  the line is shown with no press. */
  onCompare?: (card: PickUp, earlier: PickUpEarlier) => void | Promise<unknown>;
  /** Next leaps 04-c: the host is still settling the new chat (its Local
   *  only switch from the owner's setting, its project): an ask from a
   *  client's page waits, so it is never answered with a switch about to
   *  change. */
  settling?: boolean;
  /** Next leaps 04-c: asked ONCE, when the first read for a folder lands
   *  (made with the settled Local only switch), whether Continue was already
   *  pressed for that folder on a client's page (`lib/pickUp.askContinueIn`),
   *  and what that page showed. A card showing that same work presses its
   *  own Continue (the same press: the same sentence and name; never while
   *  the box holds words or files); a card showing other work says so and
   *  sends nothing; with nothing here to continue, it says that nothing was
   *  sent. */
  continueOnRead?: (folder: string) => ContinueAsk | null;
}) {
  const epoch = useDaemonEpoch();
  const place = (folder ?? "").trim();
  const [read, setRead] = useState<Read>({ state: "idle" });
  const [nonce, setNonce] = useState(0);
  const [opened, setOpened] = useState(false);
  const [hiddenNow, setHiddenNow] = useState(false);
  const [sending, setSending] = useState(false);
  const [allOpen, setAllOpen] = useState(false);
  const [closedShown, setClosedShown] = useState(false);
  const [menuFor, setMenuFor] = useState<string | null>(null);
  const [itemBusy, setItemBusy] = useState<string | null>(null);
  const [itemProblem, setItemProblem] = useState<string | null>(null);
  const sendingRef = useRef(false);
  const itemBusyRef = useRef(false);
  const alive = useRef(true);
  const placeRef = useRef(place);
  placeRef.current = place;
  const readStateRef = useRef(read.state);
  readStateRef.current = read.state;
  const seenEpochRef = useRef(epoch);

  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (placeRef.current && readStateRef.current === "failed") {
      setNonce((n) => n + 1);
    }
  }, [epoch]);
  // 04-c: the folder whose first read was already offered to `continueOnRead`,
  // and, when that ask sent nothing, what the card says about it.
  const askedFor = useRef("");
  const [askNote, setAskNote] = useState<{ folder: string; words: string } | null>(null);
  const onContinueRef = useRef(onContinue);
  onContinueRef.current = onContinue;
  const continueOnReadRef = useRef(continueOnRead);
  continueOnReadRef.current = continueOnRead;
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  /** Continue: CONTINUE_SENTENCE and nothing else, through the host's own
   *  send. A second press while the first is still being sent does nothing. */
  async function continueWith(card: PickUp) {
    if (sendingRef.current || disabled) return;
    sendingRef.current = true;
    setSending(true);
    try {
      await onContinueRef.current(card);
    } finally {
      sendingRef.current = false;
      if (alive.current) setSending(false);
    }
  }

  // 04-c: Continue pressed on a client's page for this folder. Offered once,
  // on the folder's FIRST read made with the settled Local only switch (a Try
  // again later never sends by itself); taken and dropped while the box holds
  // words or files (a draft is never replaced or joined, then or later);
  // waits while the host is busy or still settling the new chat. Sent only
  // when this card shows the work the page showed (`askMatches`).
  useEffect(() => {
    const ask = continueOnReadRef.current;
    if (!ask || disabled || settling || !place) return;
    if (read.state === "idle" || read.state === "reading" || read.folder !== place || read.local !== local) return;
    if (askedFor.current === place) return;
    askedFor.current = place;
    const shown = ask(place);
    if (!shown || hidden) return;
    if (read.state === "card") {
      if (askMatches(shown, read.card)) void continueWith(read.card);
      else setAskNote({ folder: place, words: PICK_UP_DIFFERENT_WORK });
    } else if (read.state === "none") setAskNote({ folder: place, words: PICK_UP_NOTHING_TO_CONTINUE });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- continueWith reads refs
  }, [read, place, local, hidden, disabled, settling]);

  // ONE read per folder (and per Local only switch, and per Try again).
  useEffect(() => {
    setOpened(false);
    setHiddenNow(false);
    setAllOpen(false);
    setClosedShown(false);
    setMenuFor(null);
    setItemProblem(null);
    // 04-c: what an earlier ask said belongs to that read only.
    setAskNote(null);
    if (!place) {
      setRead({ state: "idle" });
      return;
    }
    let live = true;
    setRead({ state: "reading", folder: place, local });
    get<unknown>(pickUpPath(place, local, chatCode))
      .then((raw) => {
        if (!live) return;
        const card = decodePickUp(raw);
        setRead(card ? { state: "card", folder: place, local, card } : { state: "none", folder: place, local });
      })
      .catch((e: unknown) => {
        if (!live) return;
        const error = failureOf(e);
        // An Iron Jarvis with no such read (older than this card) has nothing
        // to say; a read that failed says so.
        setRead(
          error.status === 404 ? { state: "none", folder: place, local } : { state: "failed", folder: place, local, error },
        );
      });
    return () => {
      live = false;
    };
  }, [place, local, chatCode, nonce]);

  // 04-c: what an ask from a client's page that sent nothing says, for THIS
  // folder's read.
  const note =
    !hidden && place && askNote && askNote.folder === place && read.state !== "idle" && read.folder === place
      ? askNote.words
      : "";
  if (note && read.state === "none") {
    return (
      <div data-testid="pick-up-card" data-state="nothing-sent" className="w-full min-w-0 px-1">
        <p data-testid="pick-up-nothing-sent" role="status" className="py-1 text-[12px] text-zinc-500">
          {note}
        </p>
      </div>
    );
  }
  if (hidden || !place || read.state === "idle" || read.state === "reading" || read.state === "none") return null;
  if (read.folder !== place) return null;
  if (read.state === "failed") {
    return (
      <div data-testid="pick-up-card" data-state="failed" className="w-full min-w-0 px-1">
        <LoadFailedLine
          thing={PICK_UP_FAILED_THING}
          error={read.error}
          onRetry={() => setNonce((n) => n + 1)}
          className="py-1 text-[12px] text-zinc-500"
          testId="pick-up-failed"
        />
      </div>
    );
  }
  const card = read.card;
  // 04-c: this card shows other work than the client's page did, so nothing
  // was sent: said above the card, which shows what THIS chat would carry on.
  const noteLine = note ? (
    <p
      data-testid="pick-up-different"
      role="status"
      className="w-full min-w-0 px-1 py-1 text-[12px] text-zinc-500 [overflow-wrap:anywhere]"
    >
      {note}
    </p>
  ) : null;
  if (hiddenNow || isHidden(place, card)) return noteLine;

  function press() {
    return continueWith(card);
  }

  async function pressItem(item: PickUpItem) {
    if (!onContinueItem || sendingRef.current || disabled) return;
    sendingRef.current = true;
    setSending(true);
    try {
      await onContinueItem(card, item);
    } finally {
      sendingRef.current = false;
      if (alive.current) setSending(false);
    }
  }

  async function pressCompare(earlier: PickUpEarlier) {
    if (!onCompare || sendingRef.current || disabled) return;
    sendingRef.current = true;
    setSending(true);
    try {
      await onCompare(card, earlier);
    } finally {
      sendingRef.current = false;
      if (alive.current) setSending(false);
    }
  }

  /** One answer about one item: one POST; the card moves the item only
   *  when the daemon's answer says it moved. */
  async function answer(id: string, what: Answer) {
    if (itemBusyRef.current) return;
    itemBusyRef.current = true;
    const startedPlace = placeRef.current;
    setItemBusy(id);
    setItemProblem(null);
    setMenuFor(null);
    try {
      const res = await post<{ item?: { status?: unknown; how?: unknown; closed_at?: unknown } }>(
        what === "reopen" ? openItemReopenPath(id) : openItemClosePath(id),
        what === "reopen" ? undefined : { how: what },
      );
      const got = res?.item;
      if (got && typeof got.status === "string" && alive.current && placeRef.current === startedPlace) {
        const next = {
          status: got.status,
          how: typeof got.how === "string" ? got.how : undefined,
          closed_at: typeof got.closed_at === "string" ? got.closed_at : null,
        };
        setRead((r) => (r.state === "card" && r.folder === startedPlace ? { ...r, card: afterAnswer(r.card, id, next) } : r));
      }
    } catch (e: unknown) {
      const error = failureOf(e);
      if (alive.current && placeRef.current === startedPlace)
        setItemProblem(serverSentence(error) ? `${PICK_UP_CHANGE_FAILED}: ${error.message}` : couldnt("change that item", error));
    } finally {
      itemBusyRef.current = false;
      if (alive.current) setItemBusy(null);
    }
  }

  if (!card.full && !opened) {
    return (
      <>
        {noteLine}
        <div data-testid="pick-up-card" data-state="quiet" className="w-full min-w-0 px-1">
          <button
            type="button"
            data-testid="pick-up-quiet"
            aria-expanded={false}
            title={`${lastTimeWords(card)}: ${card.last.title}`}
            onClick={() => setOpened(true)}
            className="rounded-md px-1 py-0.5 text-[12px] text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
          >
            {lastHereWords(card)}
          </button>
        </div>
      </>
    );
  }

  const ended = outcomeWords(card.last.outcome);
  const openShown = allOpen ? card.open : card.open.slice(0, PICK_UP_LINES_SHOWN);
  const openMore = showMoreWords(card.open.length - openShown.length);

  function openRow(item: PickUpItem) {
    const busy = itemBusy === item.id;
    return (
      <li key={item.id} data-testid={`pick-up-item-${item.id}`} className="min-w-0 pl-2">
        <div className="flex min-w-0 items-start gap-1">
          <span className="min-w-0 flex-1 pt-0.5 text-zinc-300 [overflow-wrap:anywhere]">{item.text}</span>
          {onContinueItem ? (
            <button
              type="button"
              data-testid={`pick-up-item-continue-${item.id}`}
              title={PICK_UP_ITEM_CONTINUE_TITLE}
              aria-label={`${PICK_UP_ITEM_CONTINUE}: ${item.text}`}
              disabled={disabled || sending || busy}
              onClick={() => void pressItem(item)}
              className={`${QUIET_PRESS} shrink-0`}
            >
              {PICK_UP_ITEM_CONTINUE}
            </button>
          ) : null}
          <ItemMenu
            id={item.id}
            label={item.text}
            open={menuFor === item.id}
            busy={busy}
            onToggle={() => setMenuFor((cur) => (cur === item.id ? null : item.id))}
            onClose={() => setMenuFor((cur) => (cur === item.id ? null : cur))}
          >
            <button
              type="button"
              role="menuitem"
              data-testid={`pick-up-item-done-${item.id}`}
              onClick={() => void answer(item.id, "done")}
              className={MENU_ITEM}
            >
              {PICK_UP_ITEM_DONE}
            </button>
            <button
              type="button"
              role="menuitem"
              data-testid={`pick-up-item-drop-${item.id}`}
              onClick={() => void answer(item.id, "dropped")}
              className={MENU_ITEM}
            >
              {PICK_UP_ITEM_DROP}
            </button>
          </ItemMenu>
        </div>
        {item.maybeDone ? (
          <p data-testid={`pick-up-maybe-${item.id}`} className="flex flex-wrap items-center gap-x-1 text-zinc-500">
            <span title={item.maybeDone.title || undefined}>{PICK_UP_MAYBE_DONE}</span>
            <button
              type="button"
              data-testid={`pick-up-maybe-yes-${item.id}`}
              disabled={busy}
              onClick={() => void answer(item.id, "done")}
              className={QUIET_PRESS}
            >
              {PICK_UP_MAYBE_YES}
            </button>
            <button
              type="button"
              data-testid={`pick-up-maybe-no-${item.id}`}
              disabled={busy}
              onClick={() => void answer(item.id, "reopen")}
              className={QUIET_PRESS}
            >
              {PICK_UP_MAYBE_NO}
            </button>
          </p>
        ) : null}
      </li>
    );
  }

  function closedRow(item: PickUpClosed) {
    const busy = itemBusy === item.id;
    return (
      <li key={item.id} data-testid={`pick-up-closed-${item.id}`} className="flex min-w-0 items-start gap-1 pl-2">
        <span className="min-w-0 flex-1 pt-0.5 text-zinc-400 [overflow-wrap:anywhere]">
          {item.text}
          <span className="text-zinc-600">{` · ${closedWords(item)}`}</span>
        </span>
        <ItemMenu
          id={item.id}
          label={item.text}
          open={menuFor === item.id}
          busy={busy}
          onToggle={() => setMenuFor((cur) => (cur === item.id ? null : item.id))}
          onClose={() => setMenuFor((cur) => (cur === item.id ? null : cur))}
        >
          <button
            type="button"
            role="menuitem"
            data-testid={`pick-up-item-reopen-${item.id}`}
            onClick={() => void answer(item.id, "reopen")}
            className={MENU_ITEM}
          >
            {PICK_UP_ITEM_REOPEN}
          </button>
        </ItemMenu>
      </li>
    );
  }

  return (
    <>
      {noteLine}
      <section
        data-testid="pick-up-card"
        data-state="full"
        aria-label={lastTimeWords(card)}
        className="relative w-full min-w-0 space-y-1.5 rounded-xl bg-white/[0.03] px-3 py-2 text-[12px] leading-relaxed shadow-[0_0_0_0.5px_rgb(var(--white)/0.08)]"
      >
        <button
          type="button"
          data-testid="pick-up-hide"
          aria-label={PICK_UP_HIDE}
          title={PICK_UP_HIDE}
          onClick={() => {
            hideFor(place, card);
            setHiddenNow(true);
          }}
          className="absolute right-1.5 top-1.5 grid h-6 w-6 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
        >
          <X size={13} aria-hidden="true" />
        </button>
        <p data-testid="pick-up-last" className="min-w-0 pr-7 text-zinc-400 [overflow-wrap:anywhere]">
          {lastTimeWords(card)}:{" "}
          {card.last.link ? (
            <Link href={card.last.link} className={QUIET_LINK}>
              {card.last.title}
            </Link>
          ) : (
            <span className="text-zinc-300">{card.last.title}</span>
          )}
          {ended ? <span className="text-zinc-500">{` (${ended})`}</span> : null}
        </p>
        <Lines label={PICK_UP_DONE} rows={card.done} testId="pick-up-done" />
        <Lines label={PICK_UP_DECIDED} rows={textsOf(card.decided)} testId="pick-up-decided" />
        {card.open.length > 0 ? (
          <div data-testid="pick-up-open" className="min-w-0">
            <p className="text-zinc-500">{PICK_UP_STILL_OPEN}</p>
            <ul className="min-w-0 space-y-0.5">{openShown.map(openRow)}</ul>
            {openMore ? (
              <button
                type="button"
                data-testid="pick-up-open-more"
                onClick={() => setAllOpen(true)}
                className={`${QUIET_PRESS} ml-1`}
              >
                {openMore}
              </button>
            ) : null}
          </div>
        ) : null}
        {card.closedLately.length > 0 ? (
          <div data-testid="pick-up-closed" className="min-w-0">
            <button
              type="button"
              data-testid="pick-up-closed-toggle"
              aria-expanded={closedShown}
              onClick={() => setClosedShown((v) => !v)}
              className={`${QUIET_PRESS} -ml-1.5 inline-flex items-center gap-0.5 text-zinc-500`}
            >
              {closedShown ? <ChevronDown size={12} aria-hidden="true" /> : <ChevronRight size={12} aria-hidden="true" />}
              {`${PICK_UP_CLOSED_LATELY} (${card.closedLately.length})`}
            </button>
            {closedShown ? <ul className="min-w-0 space-y-0.5">{card.closedLately.map(closedRow)}</ul> : null}
          </div>
        ) : null}
        {card.lastTime ? (
          <p data-testid="pick-up-last-time" className="min-w-0 text-zinc-400 [overflow-wrap:anywhere]">
            <span title={card.lastTime.title}>{lastTimeYouDidThis(card.lastTime)}</span>
            {onCompare ? (
              <>
                {" "}
                <button
                  type="button"
                  data-testid="pick-up-compare"
                  title={PICK_UP_COMPARE_TITLE}
                  disabled={disabled || sending}
                  onClick={() => card.lastTime && void pressCompare(card.lastTime)}
                  className={`${QUIET_LINK} disabled:opacity-40`}
                >
                  {PICK_UP_COMPARE}
                </button>
              </>
            ) : null}
          </p>
        ) : null}
        {card.aYearAgo ? (
          <p data-testid="pick-up-a-year-ago" className="min-w-0 text-zinc-500 [overflow-wrap:anywhere]">
            <span title={card.aYearAgo.title}>{aYearAgoWords(card.aYearAgo)}</span>
          </p>
        ) : null}
        {itemProblem ? (
          <p role="alert" data-testid="pick-up-item-problem" className="text-tone-warn [overflow-wrap:anywhere]">
            {itemProblem}
          </p>
        ) : null}
        {card.recapPending ? (
          <p data-testid="pick-up-pending" className="text-zinc-500">
            {PICK_UP_PENDING}
          </p>
        ) : null}
        <div className="pt-0.5">
          <button
            type="button"
            data-testid="pick-up-continue"
            title={continueTitle(tool)}
            disabled={disabled || sending}
            onClick={() => void press()}
            className="inline-flex max-w-full items-center gap-1 rounded-full bg-white/[0.08] px-3 py-1 text-[12px] text-zinc-100 transition-colors hover:bg-white/[0.12] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:opacity-40"
          >
            {PICK_UP_CONTINUE}
            <ArrowRight size={12} aria-hidden="true" className="shrink-0" />
          </button>
          {tool ? (
            <p data-testid="pick-up-tool-note" className="pt-1 text-zinc-500 [overflow-wrap:anywhere]">
              {PICK_UP_TOOL_NOTE}
            </p>
          ) : null}
        </div>
      </section>
    </>
  );
}

/** The new chat's card: it steps aside while the chat's box holds words (a
 *  small subscriber, so the chat page never subscribes to the composer,
 *  v1.250.0) or files (`hasFiles`: attached or still going up). */
export function ChatPickUpCard({
  store,
  hasFiles,
  ...props
}: Omit<Parameters<typeof PickUpCard>[0], "hidden"> & { store: ComposerStore; hasFiles: boolean }) {
  const empty = useComposerEmpty(store);
  return <PickUpCard {...props} hidden={!empty || hasFiles} />;
}

export default PickUpCard;
