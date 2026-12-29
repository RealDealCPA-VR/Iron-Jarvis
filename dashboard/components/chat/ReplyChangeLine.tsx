"use client";

/**
 * WHAT THIS REPLY CHANGED (next leaps 40-b, master plan R3.34, idea 40
 * "Rewind the day"): ONE quiet line under a chat reply that changed things —
 *
 *     Changed 3 things: 2 files, 1 setting · See them · Undo all
 *
 * It covers settings, keys, records and memory notes as well as files, and a
 * reply that only edited a file. THE DATA IS THE DAEMON'S: every change the
 * reply's own calls made, by its turn (`GET /changes?turn_id=`, from the
 * undo journal and the ledger), newest first; nothing here guesses.
 *
 *  - **See them** lists them: what cannot be undone FIRST (a message sent, a
 *    command run: each with its own reason, never an Undo), then each change
 *    with its time, **Before and after** (read on this PC, D-40.2) and its
 *    own **Undo** (two presses, like Your day's).
 *  - **Undo all** opens ONE confirmation that lists every change by name
 *    (D-40.1): what cannot be undone first, then what goes back, newest
 *    first. Its press sends exactly the changes it listed to the one Undo
 *    (`POST /changes/undo`, `perform_undo` newest first); a change edited
 *    again since is left as it is and named in the result.
 *  - More changes than the daemon lists: no "Undo all" (it would not be all);
 *    Activity › Your day undoes them in parts.
 *  - Calm (G6, G7): quiet text buttons, nothing moves by itself; at 390 px
 *    the line and every row wrap (G11).
 */

import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { History, Undo2 } from "lucide-react";
import { Button, LoaderInline, SuccessNote, WarnNote } from "@/components/ui";
import { Modal } from "@/components/Modal";
import { BeforeAfter } from "@/components/activity/BeforeAfter";
import { changeName, DAY_HREF, undoMany, UNDO_MANY_MAX, type DayChange, type UndoManyResult } from "@/lib/dayChanges";
import { changedWords, type ReplyChangeSet } from "@/lib/turnChanges";

/** Under the confirmation's list (the run revert's rule, said plainly). */
export const EDITED_SINCE_LINE = "They go back newest first. A change that was edited again since is left as it is, and named.";
/** The confirmation's first part: what stays as it is. */
export const STAYS_HEAD = "Can't be undone, so they stay as they are:";

function canWords(n: number): string {
  return n === 1 ? "Undo" : "Undo all";
}

function stateWords(c: DayChange): string {
  if (c.state === "undone") return "Undone";
  if (c.state === "cannot") return `Can't be undone: ${c.why || "there is no way back for it"}`;
  return "";
}

export function ReplyChangeLine({
  set,
  onChanged,
}: {
  /** The reply's changes (stamped, from `GET /changes?turn_id=`). */
  set: ReplyChangeSet;
  /** After an Undo: the caller reads the reply's changes again. */
  onChanged?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [opened, setOpened] = useState<Set<string>>(() => new Set());
  const [armed, setArmed] = useState<string | null>(null);
  const [undoing, setUndoing] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<DayChange[] | null>(null);
  const [result, setResult] = useState<UndoManyResult | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const undoingRef = useRef(false);
  const mountedRef = useRef(true);

  const changes = set.changes;
  const setIdsKey = useMemo(() => changes.map((c) => c.id).join(","), [changes]);
  const setIdsKeyRef = useRef(setIdsKey);
  setIdsKeyRef.current = setIdsKey;
  const prevSetIdsKeyRef = useRef(setIdsKey);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevSetIdsKeyRef.current === setIdsKey) return;
    prevSetIdsKeyRef.current = setIdsKey;
    setArmed(null);
    setConfirming(null);
    setResult(null);
    setFailed(null);
    setOpened(new Set());
  }, [setIdsKey]);

  useEffect(() => {
    if (!armed) return;
    const t = setTimeout(() => setArmed(null), 3500);
    return () => clearTimeout(t);
  }, [armed]);

  const can = useMemo(() => changes.filter((c) => c.state === "can"), [changes]);
  const stuck = useMemo(() => changes.filter((c) => c.state === "cannot"), [changes]);
  const undone = changes.filter((c) => c.state === "undone").length;
  const words = changedWords(changes, set.more);
  if (!changes.length) return null;
  const allUndone = undone === changes.length;
  // "Undo all" only when it is all: every change the reply made is listed.
  const offerAll = can.length > 0 && !set.more && can.length <= UNDO_MANY_MAX;

  async function putBack(ids: string[]) {
    const startKey = setIdsKeyRef.current;
    setFailed(null);
    setResult(null);
    try {
      const out = await undoMany(ids);
      if (!mountedRef.current || setIdsKeyRef.current !== startKey) return;
      setResult(out);
    } catch (e: unknown) {
      if (!mountedRef.current || setIdsKeyRef.current !== startKey) return;
      setFailed(e instanceof Error ? e.message : String(e));
    } finally {
      if (mountedRef.current) onChanged?.();
    }
  }

  async function undoOne(id: string) {
    if (undoingRef.current) return;
    if (armed !== id) {
      setArmed(id);
      return;
    }
    undoingRef.current = true;
    setArmed(null);
    setUndoing(id);
    try {
      await putBack([id]);
    } finally {
      undoingRef.current = false;
      if (mountedRef.current) setUndoing(null);
    }
  }

  async function undoListed(rows: DayChange[]) {
    if (undoingRef.current) return;
    undoingRef.current = true;
    setUndoing("all");
    try {
      // Exactly the changes the confirmation listed (D-40.1); the daemon
      // puts them back newest first whatever the order.
      await putBack(rows.map((c) => c.id));
    } finally {
      undoingRef.current = false;
      if (mountedRef.current) {
        setUndoing(null);
        setConfirming(null);
      }
    }
  }

  const toggle = (id: string) =>
    setOpened((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <div data-testid="reply-change-line" className="min-w-0 text-[13px] text-zinc-500">
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <History size={14} aria-hidden className="shrink-0" />
        <span data-testid="reply-change-words" className="min-w-0 [overflow-wrap:anywhere]">
          {words}
        </span>
        {allUndone ? (
          <span data-testid="reply-change-undone">· undone</span>
        ) : undone > 0 ? (
          <span data-testid="reply-change-undone">· {undone} undone</span>
        ) : null}
        <span aria-hidden>·</span>
        <button
          type="button"
          data-testid="reply-change-see"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
          className="rounded px-0.5 text-zinc-400 transition-colors hover:text-zinc-100"
        >
          {open ? "Hide them" : "See them"}
        </button>
        {offerAll && (
          <>
            <span aria-hidden>·</span>
            <button
              type="button"
              data-testid="reply-change-undo-all"
              disabled={undoing !== null}
              onClick={() => setConfirming(can)}
              className="inline-flex items-center gap-1 rounded px-0.5 text-zinc-400 transition-colors hover:text-zinc-100 disabled:opacity-50"
            >
              <Undo2 size={12} aria-hidden /> {canWords(changes.length)}
            </button>
          </>
        )}
      </div>

      {result && (
        <div className="mt-1">
          {result.skipped.length ? (
            <WarnNote>
              <span data-testid="reply-change-result" className="[overflow-wrap:anywhere]">{result.words}</span>
            </WarnNote>
          ) : (
            <SuccessNote>
              <span data-testid="reply-change-result" className="[overflow-wrap:anywhere]">{result.words}</span>
            </SuccessNote>
          )}
        </div>
      )}
      {failed && (
        <p role="alert" data-testid="reply-change-failed" className="mt-1 text-tone-danger [overflow-wrap:anywhere]">
          Nothing was undone: {failed}
        </p>
      )}
      {set.more && (
        <p data-testid="reply-change-more" className="mt-1 [overflow-wrap:anywhere]">
          This reply made more changes than are listed here, so they are not undone from here. Undo them on{" "}
          <Link href={DAY_HREF} className="text-zinc-300 underline underline-offset-2 hover:text-zinc-100">
            Activity › Your day
          </Link>
          , in parts.
        </p>
      )}

      {open && (
        <div data-testid="reply-change-list" className="mt-1 flex min-w-0 flex-col gap-2 pl-[22px]">
          {set.cannot.length > 0 && (
            <section data-testid="reply-change-cannot" className="min-w-0">
              <h4 className="text-[12px] font-medium text-zinc-300">Can&apos;t be undone</h4>
              <ul className="flex min-w-0 flex-col gap-0.5">
                {set.cannot.map((c) => (
                  <li key={c.id} className="min-w-0 [overflow-wrap:anywhere]">
                    <span className="text-zinc-300">{c.what}</span>
                    <span> · {c.why}</span>
                  </li>
                ))}
              </ul>
            </section>
          )}
          <ul className="flex min-w-0 flex-col divide-y divide-white/[0.04]">
            {changes.map((c) => (
              <li key={c.id} data-testid="reply-change-row" data-state={c.state} className="flex min-w-0 flex-col gap-1 py-1">
                <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-0.5">
                  <span className="min-w-0 text-zinc-300 [overflow-wrap:anywhere]">{c.what}</span>
                  {c.clock && <span className="text-[12px]">{c.clock}</span>}
                  {stateWords(c) && (
                    <span className={`text-[12px] [overflow-wrap:anywhere] ${c.state === "cannot" ? "text-tone-warn" : ""}`}>
                      {stateWords(c)}
                    </span>
                  )}
                  {c.hasBeforeAfter && (
                    <button
                      type="button"
                      data-testid="reply-change-open"
                      aria-expanded={opened.has(c.id)}
                      onClick={() => toggle(c.id)}
                      className="text-[12px] text-zinc-400 hover:text-zinc-100"
                    >
                      Before and after
                    </button>
                  )}
                  {c.state === "can" && (
                    <button
                      type="button"
                      data-testid="reply-change-undo"
                      disabled={undoing !== null}
                      onClick={() => void undoOne(c.id)}
                      className={`inline-flex items-center gap-1 text-[12px] disabled:opacity-50 ${
                        armed === c.id ? "font-medium text-tone-warn" : "text-zinc-400 hover:text-zinc-100"
                      }`}
                    >
                      {undoing === c.id ? (
                        <LoaderInline label="Undoing…" />
                      ) : (
                        <>
                          <Undo2 size={12} aria-hidden /> {armed === c.id ? "Confirm undo?" : "Undo"}
                        </>
                      )}
                    </button>
                  )}
                </div>
                {opened.has(c.id) && <BeforeAfter id={c.id} />}
              </li>
            ))}
          </ul>
        </div>
      )}

      {confirming && (
        <Modal
          label="Undo what this reply changed"
          onClose={() => setConfirming(null)}
          busy={undoing === "all"}
          testId="reply-change-confirm"
          className="w-full max-w-lg"
        >
          <div className="flex min-w-0 flex-col gap-3 p-5">
            <h2 className="text-base font-medium text-zinc-100">
              Undo {confirming.length === 1 ? "this change" : `these ${confirming.length} changes`}?
            </h2>
            {(set.cannot.length > 0 || stuck.length > 0) && (
              <div data-testid="reply-change-confirm-stays" className="min-w-0">
                <p className="text-[13px] text-zinc-300">{STAYS_HEAD}</p>
                <ul className="mt-1 flex max-h-40 min-w-0 list-disc flex-col gap-1 overflow-y-auto pl-5 text-[13px] text-zinc-400">
                  {set.cannot.map((c) => (
                    <li key={c.id} className="[overflow-wrap:anywhere]">
                      {c.what} ({c.why})
                    </li>
                  ))}
                  {stuck.map((c) => (
                    <li key={c.id} className="[overflow-wrap:anywhere]">
                      {changeName(c)} ({c.why || "there is no way back for it"})
                    </li>
                  ))}
                </ul>
              </div>
            )}
            <ul
              data-testid="reply-change-confirm-list"
              className="flex max-h-72 min-w-0 list-disc flex-col gap-1 overflow-y-auto pl-5 text-[13px] text-zinc-300"
            >
              {confirming.map((c) => (
                <li key={c.id} className="[overflow-wrap:anywhere]">
                  {changeName(c)}
                  {c.clock ? <span className="text-zinc-500"> · {c.clock}</span> : null}
                </li>
              ))}
            </ul>
            {undone > 0 && (
              <p className="text-[12px] text-zinc-500">
                {undone} {undone === 1 ? "was" : "were"} already undone.
              </p>
            )}
            <p className="text-[12px] text-zinc-500">{EDITED_SINCE_LINE}</p>
            <div className="flex flex-wrap justify-end gap-2">
              <Button
                variant="secondary"
                size="sm"
                data-testid="reply-change-confirm-cancel"
                disabled={undoing === "all"}
                onClick={() => setConfirming(null)}
              >
                Cancel
              </Button>
              <Button
                variant="primary"
                size="sm"
                data-testid="reply-change-confirm-go"
                disabled={undoing === "all"}
                onClick={() => void undoListed(confirming)}
              >
                {undoing === "all" ? <LoaderInline label="Undoing…" /> : canWords(changes.length)}
              </Button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
}

export default ReplyChangeLine;
