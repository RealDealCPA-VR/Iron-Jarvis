"use client";

/**
 * Next leaps 41-c: the card behind a chat's "Send to desk" (its More menu).
 * It says what goes before anything is sent:
 *
 *   Send this chat to desk
 *   40 messages
 *   3 files, 0.3 MB in all, from the folder newsletter:
 *     notes.txt  0.1 MB · photo.bin  0.2 MB · calendar.txt  under 0.1 MB
 *   1 file this chat used outside its folder stays here.
 *   This chat is Local only: it stays on computers on your own network.
 *   It carries on there by itself, as a new chat in a new folder. The result
 *   and its files come back into this chat.
 *   The chat and its files travel between the two computers unencrypted,
 *   unless both are on Tailscale.
 *                                                    [Cancel] [Send]
 *
 * The facts are the daemon's (`GET /peers/{name}/hand-over`); a chat that may
 * not go shows the daemon's words and no Send. Send is `POST` the same path:
 * refused in words before anything leaves, or sent whole and started there.
 * Nothing here moves by itself (no timer). Stacks at 390 px.
 *
 * A SEND BELONGS TO THE CARD THAT MADE IT (41-c, last review): each press
 * takes its own token (`sendSeqRef`), moved when the card shows another chat
 * or computer and when the card closes. A send that lands after that never
 * closes a card (the one open now may be another chat's), never shows its
 * refusal on it and never clears its Sending: only `onSent` is told, and the
 * page decides by the chat that card was opened in, captured when it opened.
 */

import { useEffect, useRef, useState } from "react";
import { Loader2 } from "lucide-react";
import { get, post } from "@/lib/api";
import { failureOf } from "@/lib/loadFailed";
import {
  CANCEL,
  CARRIES_ON,
  CODE_CARRIES_ON,
  CODE_HANDOFF_LINE,
  codeCardTitle,
  codeLine,
  codeSizeLine,
  LOCAL_ONLY_LINE,
  NOT_READ,
  NOT_SAVED,
  READING,
  SEND,
  SENDING,
  cardTitle,
  decodeView,
  filesLine,
  handOverPath,
  mb,
  messagesLine,
  outsideLine,
  type HandOverView,
} from "@/lib/handOver";

/** A whole chat with its files can take a while to travel. */
const SEND_TIMEOUT_MS = 15 * 60 * 1000;

export interface SendToComputerProps {
  /** The paired computer's name ("desk"). */
  peer: string;
  /** The saved chat's id ("" = not saved yet). */
  threadId: string;
  onClose: () => void;
  /** Sent and started there: the daemon's words. */
  onSent?: (words: string) => void;
  /** 41-d: "code" for a Chat › Code session (its title before the read). */
  kind?: "chat" | "code";
}

export function SendToComputer({ peer, threadId, onClose, onSent, kind = "chat" }: SendToComputerProps) {
  // What was read, and for which computer and chat: the card shows (and Send
  // posts) only a read of the chat and computer it is open for now, so a
  // card whose chat changed under it never shows one chat and sends another.
  const [read, setRead] = useState<{ peer: string; threadId: string; view: HandOverView } | null>(null);
  const [reading, setReading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  // This card's live send token: a press captures it, and a send whose token
  // moved since (another chat or computer shown, or the card closed) acts on
  // nothing here.
  const sendSeqRef = useRef(0);
  const view = read && read.peer === peer && read.threadId === threadId ? read.view : null;

  useEffect(() => {
    let live = true;
    sendSeqRef.current += 1;
    setRead(null);
    setError(null);
    setSending(false);
    if (!threadId) {
      setReading(false);
      setError(NOT_SAVED);
      return;
    }
    setReading(true);
    get<unknown>(`${handOverPath(peer)}?thread_id=${encodeURIComponent(threadId)}`)
      .then((raw) => {
        if (!live) return;
        const v = decodeView(raw, peer);
        if (v) setRead({ peer, threadId, view: v });
        else setError(NOT_READ);
      })
      .catch(() => {
        if (live) setError(NOT_READ);
      })
      .finally(() => {
        if (live) setReading(false);
      });
    return () => {
      live = false;
    };
  }, [peer, threadId]);

  // Closed (the user left the chat, or pressed outside): a send on its way
  // no longer belongs to any card.
  useEffect(
    () => () => {
      sendSeqRef.current += 1;
    },
    [],
  );

  async function send() {
    if (!read || !view || view.refusal || sending || reading) return;
    const mine = sendSeqRef.current;
    const stillMine = () => mine === sendSeqRef.current;
    setSending(true);
    setError(null);
    try {
      // The chat that was read and shown, never a newer prop.
      const res = await post<{ words?: unknown }>(handOverPath(read.peer), { thread_id: read.threadId }, { timeoutMs: SEND_TIMEOUT_MS });
      // The page's own onSent of the render this press was made in: it
      // checks the chat that card was opened in, so it is told even if this
      // card closed since.
      onSent?.(typeof res?.words === "string" ? res.words : "");
      if (stillMine()) onClose();
    } catch (e) {
      if (!stillMine()) return;
      const f = failureOf(e);
      const message = (f.message ?? "").trim();
      // Every refusal of this route is the daemon's own sentence.
      setError(message && f.status >= 400 ? message : NOT_READ);
    } finally {
      if (stillMine()) setSending(false);
    }
  }

  const refusal = view?.refusal ?? "";
  const code = view?.code ?? null;
  const title = kind === "code" || code ? codeCardTitle(peer) : cardTitle(peer);
  return (
    <div
      role="dialog"
      aria-label={title}
      data-testid="send-to-computer"
      className="w-full max-w-md min-w-0 space-y-2 rounded-lg border border-white/10 bg-zinc-900 p-3 text-[13px] text-zinc-200"
    >
      <p className="font-medium">{title}</p>
      {reading && (
        <p className="flex items-center gap-1.5 text-[12px] text-zinc-500" role="status">
          <Loader2 className="h-3 w-3 animate-spin" aria-hidden /> {READING}
        </p>
      )}
      {view && code && (
        // 41-d: a coding session: its branch, its changes, the note.
        <div className="min-w-0 space-y-1.5 text-[12px] text-zinc-400" data-testid="send-to-code">
          <p data-testid="send-to-code-branch" className="min-w-0 break-words">
            {codeLine(code)}
          </p>
          {code.handoff && <p>{CODE_HANDOFF_LINE}</p>}
          {code.repoNote && (
            <p data-testid="send-to-code-repo" className="min-w-0 break-words">
              {code.repoNote}
            </p>
          )}
          {code.filterNote && <p data-testid="send-to-code-filter">{code.filterNote}</p>}
          {code.toolNote && <p data-testid="send-to-code-tool">{code.toolNote}</p>}
          <p data-testid="send-to-code-size">{codeSizeLine(view.totalBytes)}</p>
          {view.localOnly && <p data-testid="send-to-local-only">{LOCAL_ONLY_LINE}</p>}
          {!refusal && <p>{CODE_CARRIES_ON}</p>}
          {view.plainHttp && (
            <p data-testid="send-to-plain-http" className="text-zinc-500">
              {view.plainHttp}
            </p>
          )}
        </div>
      )}
      {view && !code && (
        <div className="min-w-0 space-y-1.5 text-[12px] text-zinc-400">
          <p data-testid="send-to-messages">{messagesLine(view)}</p>
          <p data-testid="send-to-files" className="min-w-0 break-words">
            {filesLine(view)}
          </p>
          {view.files.length > 0 && (
            <ul className="min-w-0 space-y-0.5 pl-3" data-testid="send-to-file-list">
              {view.files.map((f) => (
                <li key={f.name} className="flex min-w-0 justify-between gap-2">
                  <span className="min-w-0 truncate">{f.name}</span>
                  <span className="shrink-0 text-zinc-500">{mb(f.size)}</span>
                </li>
              ))}
            </ul>
          )}
          {view.outside > 0 && <p data-testid="send-to-outside">{outsideLine(view.outside)}</p>}
          {view.localOnly && <p data-testid="send-to-local-only">{LOCAL_ONLY_LINE}</p>}
          {!refusal && <p>{CARRIES_ON}</p>}
          {view.plainHttp && (
            <p data-testid="send-to-plain-http" className="text-zinc-500">
              {view.plainHttp}
            </p>
          )}
        </div>
      )}
      {(refusal || error) && (
        <p data-testid="send-to-refusal" role="alert" className="min-w-0 break-words text-[12px] text-tone-warn">
          {error || refusal}
        </p>
      )}
      <div className="flex flex-wrap justify-end gap-2 pt-1">
        <button
          type="button"
          onClick={onClose}
          disabled={sending}
          className="rounded-md border border-white/10 px-3 py-1 text-zinc-300 hover:bg-white/[0.06] disabled:opacity-40"
        >
          {CANCEL}
        </button>
        {view && !refusal && (
          <button
            type="button"
            data-testid="send-to-send"
            onClick={() => void send()}
            disabled={sending || reading}
            className="inline-flex items-center gap-1.5 rounded-md bg-white/90 px-3 py-1 font-medium text-zinc-900 hover:bg-white disabled:opacity-40"
          >
            {sending && <Loader2 className="h-3 w-3 animate-spin" aria-hidden />}
            {sending ? SENDING : SEND}
          </button>
        )}
      </div>
    </div>
  );
}
