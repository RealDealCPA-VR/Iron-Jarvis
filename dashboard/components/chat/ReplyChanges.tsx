"use client";

/**
 * ReplyChanges (v1.328.0, calm chat W3-2) — the line under a chat reply that
 * changed something.
 *
 * Next leaps 40-b (R3.34): a reply that carries its turn (`ask`, from
 * `replyTurnAsk`: the page's `turnId`, a continued reply's earlier turns, and
 * its chat) is asked about BY ITS TURN (`GET /changes?turn_id=`): every
 * setting, key, record, memory note and file its own calls changed, a reply
 * that only edited a file included, drawn as ONE line with See them and Undo
 * all (`ReplyChangeLine`). A reply that changed nothing draws nothing. An
 * OLDER reply, made before replies were stamped (the daemon answers
 * `stamped: false`), keeps today's time window ("2 files changed +14 −3",
 * `ChangedFiles`), asked with its own turns so another reply's changes are
 * never shown under it. A reply with no turn at all (a coding session's, a
 * terminal's, a reply older still) keeps the window exactly as before.
 *
 * LAZY: nothing is asked until the reply is on screen (an
 * IntersectionObserver on this element), and then once per reply through
 * `lib/turnChanges` (maps keyed by the turn and by the window, in-flight
 * asks joined). Without an IntersectionObserver nothing is asked at all:
 * "on screen" cannot be known, and every browser the app runs in has one. A
 * reply that ran no tool has no ask and no window, and so never asks. Render
 * never waits: the line appears when the answer lands, and a failed ask draws
 * nothing.
 *
 * A saved chat reopened later asks again (the maps live only as long as the
 * page). It also asks again after an Undo, and when a card under the reply
 * did something (`revision`): a key saved on the reply's secure card carries
 * the reply's turn (ConfigCards), so it is on the line. A run delivered into
 * the chat with no card of its own is asked by its session (`replyTurnAsk`).
 */

import { useEffect, useRef, useState } from "react";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import type { TurnChangesArgs, TurnChangeSet } from "./ChangedFiles";
import { ChangedFiles, type ChangeUndoState } from "./ChangedFiles";
import { ReplyChangeLine } from "./ReplyChangeLine";
import {
  forgetReplyChanges,
  forgetTurnChanges,
  loadReplyChanges,
  loadTurnChanges,
  peekReplyChanges,
  peekTurnChanges,
  replyChangesKey,
  turnChangesKey,
  type ReplyChangeSet,
  type ReplyTurnAsk,
} from "@/lib/turnChanges";

type Got =
  | { key: string; kind: "reply"; set: ReplyChangeSet }
  | { key: string; kind: "files"; set: TurnChangeSet };

/** The window an older reply asks with: its own turns ride along, so the
 *  daemon leaves every other reply's stamped rows out (40-b). */
function windowOf(turn: TurnChangesArgs | null, ask: ReplyTurnAsk | null | undefined): TurnChangesArgs | null {
  if (!turn) return null;
  return ask && ask.turnIds.length ? { ...turn, turnIds: ask.turnIds } : turn;
}

/** What is already held for this reply, with no request. */
function held(key: string, turn: TurnChangesArgs | null, ask: ReplyTurnAsk | null | undefined): Got | null {
  if (!key) return null;
  if (ask) {
    const r = peekReplyChanges(ask);
    if (!r) return null;
    if (r.stamped) return { key, kind: "reply", set: r };
    const w = windowOf(turn, ask);
    const f = w ? peekTurnChanges(w) : undefined;
    return f ? { key, kind: "files", set: f } : null;
  }
  const f = turn ? peekTurnChanges(turn) : undefined;
  return f ? { key, kind: "files", set: f } : null;
}

export function ReplyChanges({
  turn,
  ask,
  undoFor,
  onUndo,
  revision = "",
}: {
  /** The turn's window (`turnWindow`); null = the reply reported no file. */
  turn: TurnChangesArgs | null;
  /** 40-b: the reply's own turns and chat (`replyTurnAsk`); null or absent
   *  = no turn to ask by (the window alone, as before). */
  ask?: ReplyTurnAsk | null;
  /** The chat's undo journal match for a file (the receipt's `undoFor`). */
  undoFor?: (path: string) => ChangeUndoState | null | undefined;
  /** The chat's one undo implementation (the receipt's `onUndo`). */
  onUndo?: (actionId: string, path: string) => void | Promise<void>;
  /** 40-b: what the reply's cards have done (`cardsRevision`). When it
   *  moves (a key saved on the reply's secure card, a card's Undo), the
   *  reply is read again. */
  revision?: string;
}) {
  const key = ask ? replyChangesKey(ask) : turn ? turnChangesKey(turn) : "";
  const turnRef = useRef(turn);
  turnRef.current = turn;
  const askRef = useRef(ask);
  askRef.current = ask;
  const boxRef = useRef<HTMLDivElement>(null);
  // The reply that has been on screen (per key, so a row handed another
  // reply waits for that one to be seen too).
  const [seenKey, setSeenKey] = useState("");
  const seen = !!key && seenKey === key;
  // The answer, tagged with the reply it answers, so a row that is handed a
  // different reply (a chat switch keeps the row) never shows the old one.
  const [got, setGot] = useState<Got | null>(() => held(key, turn, ask));
  // Bumped after an Undo so the rows are read again.
  const [round, setRound] = useState(0);
  const keyRef = useRef(key);
  keyRef.current = key;
  const seenRef = useRef(seen);
  seenRef.current = seen;
  const loadedKeyRef = useRef<string>(got && got.key === key ? key : "");
  const inFlightKeyRef = useRef<string>("");
  const pendingEpochRetryRef = useRef<string>("");
  const daemonEpoch = useDaemonEpoch();
  const prevEpochRef = useRef(daemonEpoch);
  useEffect(() => {
    if (prevEpochRef.current === daemonEpoch) return;
    prevEpochRef.current = daemonEpoch;
    const curKey = keyRef.current;
    if (!seenRef.current || !curKey || loadedKeyRef.current === curKey) return;
    if (inFlightKeyRef.current === curKey) {
      pendingEpochRetryRef.current = curKey;
      return;
    }
    const a = askRef.current;
    if (a) forgetReplyChanges(a);
    const fw = windowOf(turnRef.current, a);
    if (fw) forgetTurnChanges(fw);
    setRound((n) => n + 1);
  }, [daemonEpoch]);
  // 40-b: a card under the reply did something since (a key saved on its
  // secure card is that reply's change too): forget what is held, read again.
  const revisionRef = useRef(revision);
  useEffect(() => {
    if (revisionRef.current === revision) return;
    revisionRef.current = revision;
    loadedKeyRef.current = "";
    const a = askRef.current;
    if (a) forgetReplyChanges(a);
    const fw = windowOf(turnRef.current, a);
    if (fw) forgetTurnChanges(fw);
    setRound((n) => n + 1);
  }, [revision]);

  // On screen yet? One observer per reply, gone after the first sighting.
  useEffect(() => {
    if (!key || seen) return;
    const el = boxRef.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        setSeenKey(key);
        io.disconnect();
      }
    });
    io.observe(el);
    return () => io.disconnect();
  }, [key, seen]);

  useEffect(() => {
    const w = turnRef.current;
    const a = askRef.current;
    if (!key || !seen) return;
    let alive = true;
    inFlightKeyRef.current = key;
    const read = async (): Promise<Got | null> => {
      if (a) {
        const r = await loadReplyChanges(a);
        if (r.stamped) return { key, kind: "reply", set: r };
        const fw = windowOf(w, a);
        return fw ? { key, kind: "files", set: await loadTurnChanges(fw) } : null;
      }
      return w ? { key, kind: "files", set: await loadTurnChanges(w) } : null;
    };
    read()
      .then((r) => {
        if (inFlightKeyRef.current === key) inFlightKeyRef.current = "";
        if (pendingEpochRetryRef.current === key) pendingEpochRetryRef.current = "";
        if (alive) {
          loadedKeyRef.current = key;
          if (r) setGot(r);
        }
      })
      .catch(() => {
        // Nothing to show: a reply without its changes line reads as before.
        if (inFlightKeyRef.current === key) inFlightKeyRef.current = "";
        if (alive && pendingEpochRetryRef.current === key) {
          pendingEpochRetryRef.current = "";
          if (a) forgetReplyChanges(a);
          const fw = windowOf(w, a);
          if (fw) forgetTurnChanges(fw);
          setRound((n) => n + 1);
        }
      });
    return () => {
      alive = false;
      if (inFlightKeyRef.current === key) inFlightKeyRef.current = "";
      if (pendingEpochRetryRef.current === key) pendingEpochRetryRef.current = "";
    };
  }, [key, seen, round]);

  if (!key) return null;
  const now = got && got.key === key ? got : held(key, turn, ask);
  return (
    <div ref={boxRef} data-testid="reply-changes">
      {now?.kind === "reply" && now.set.changes.length > 0 && (
        <div className="mt-1">
          <ReplyChangeLine
            set={now.set}
            onChanged={() => {
              loadedKeyRef.current = "";
              const a = askRef.current;
              if (a) forgetReplyChanges(a);
              setRound((n) => n + 1);
            }}
          />
        </div>
      )}
      {now?.kind === "files" && now.set.changes.length > 0 && (
        <div className="mt-1">
          <ChangedFiles
            changes={now.set.changes}
            more={now.set.more}
            undoFor={undoFor}
            onUndo={onUndo}
            onUndone={() => {
              loadedKeyRef.current = "";
              const fw = windowOf(turnRef.current, askRef.current);
              if (fw) forgetTurnChanges(fw);
              setRound((n) => n + 1);
            }}
          />
        </div>
      )}
    </div>
  );
}

export default ReplyChanges;
