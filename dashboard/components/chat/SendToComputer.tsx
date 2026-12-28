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
 * H-11 (the owner: "Yes, name them"): a coding session's card names the
 * uncommitted changes that travel, the daemon's own list (the one its count
 * and Send come from): the first 8, "new" or "deleted" beside a file, then
 * "and N more" with "Show all". A long path is shortened in the middle and
 * kept whole in its title. Send posts the card's mark (`seen`), so a session
 * that changed after the card was read is refused, never sent unnamed. The
 * chat's ask card shows the same list (`AskCodeNames`, by the card's id).
 * H-11 review: a coding session's Send that is refused reads the session
 * again (`readAgain`), so the card shows the new list and the new mark under
 * the daemon's words, and the next Send can go; before, the card kept its
 * old list and every press was refused the same way.
 * H-16: the mark is a token of THIS card's read, taken by one Send: a second
 * Send of the same read (or one the daemon no longer holds) is refused and
 * the card reads the session again, so the next Send carries a new token.
 *
 * A SEND BELONGS TO THE CARD THAT MADE IT (41-c, last review): each press
 * takes its own token (`sendSeqRef`), moved when the card shows another chat
 * or computer and when the card closes. A send that lands after that never
 * closes a card (the one open now may be another chat's), never shows its
 * refusal on it and never clears its Sending: only `onSent` is told, and the
 * page decides by the chat that card was opened in, captured when it opened.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2 } from "lucide-react";
import { ApiError, get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { failureOf } from "@/lib/loadFailed";
import {
  askNamesPath,
  CANCEL,
  CARD_NAMES,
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
  decodeAskNames,
  decodeView,
  DELETED_MARK,
  filesLine,
  handOverPath,
  mb,
  NAMES_GONE,
  messagesLine,
  moreLine,
  NEW_MARK,
  outsideLine,
  SHOW_ALL,
  SHOW_FEWER,
  shortPath,
  type AskNames,
  type CodeFile,
  type HandOverView,
} from "@/lib/handOver";

/** H-11: the uncommitted changes that travel, by name: the first
 *  `CARD_NAMES`, then "and N more" and "Show all" (one line, on this card). */
export function CodeNames({ files, more, submoduleNote }: { files: CodeFile[]; more: number; submoduleNote: string }) {
  const [all, setAll] = useState(false);
  const shown = all ? files : files.slice(0, CARD_NAMES);
  const rest = files.length - shown.length + more;
  return (
    <>
      {files.length > 0 && (
        <ul className="min-w-0 space-y-0.5 pl-3" data-testid="send-to-code-files">
          {shown.map((f) => (
            <li key={f.path} className="flex min-w-0 gap-2" title={f.path}>
              <span className="min-w-0 break-all font-mono text-[11px] text-zinc-300">{shortPath(f.path)}</span>
              {f.how && (
                <span className="shrink-0 text-zinc-500" data-testid="send-to-code-how">
                  {f.how === "new" ? NEW_MARK : DELETED_MARK}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
      {(rest > 0 || files.length > CARD_NAMES) && (
        <p className="flex min-w-0 flex-wrap items-center gap-2" data-testid="send-to-code-more">
          {rest > 0 && <span>{moreLine(rest)}</span>}
          {files.length > CARD_NAMES && (
            <button
              type="button"
              className="text-zinc-300 underline-offset-2 hover:underline"
              onClick={() => setAll((v) => !v)}
              data-testid="send-to-code-show-all"
            >
              {all ? SHOW_FEWER : SHOW_ALL}
            </button>
          )}
        </p>
      )}
      {submoduleNote && (
        <p data-testid="send-to-code-submodule" className="min-w-0 break-words">
          {submoduleNote}
        </p>
      )}
    </>
  );
}

/** H-11: the names on the chat's ask card for `send_to_computer`, read by
 *  the card's id from a path the phone's door refuses: on this PC's own
 *  screen only. Nothing (no line, no error) when the card names none.
 *  H-16: a card whose frame said it names changes on this PC (`namesOnPc`)
 *  and whose names are no longer kept (the daemon answers 404: a newer card
 *  pushed them out, or Iron Jarvis restarted) says so, because its words
 *  still say the changes "are named on this card on your PC"; the daemon
 *  refuses its Send too, so the line says that. */
export function AskCodeNames({ askId, namesOnPc = false }: { askId: string; namesOnPc?: boolean }) {
  const [names, setNames] = useState<{ id: string; names: AskNames | "gone" } | null>(null);
  useEffect(() => {
    let live = true;
    if (!askId) return;
    get<unknown>(askNamesPath(askId))
      .then((raw) => {
        const n = decodeAskNames(raw);
        if (live && n) setNames({ id: askId, names: n });
      })
      .catch((e: unknown) => {
        if (live && namesOnPc && e instanceof ApiError && e.status === 404) setNames({ id: askId, names: "gone" });
      });
    return () => {
      live = false;
    };
  }, [askId, namesOnPc]);
  const got = names && names.id === askId ? names.names : null;
  if (got === "gone") {
    return (
      <p data-testid="approval-code-names-gone" className="text-[12px] leading-relaxed text-zinc-400 [overflow-wrap:anywhere]">
        {NAMES_GONE}
      </p>
    );
  }
  if (!got) return null;
  return (
    <div className="min-w-0 space-y-1 text-[12px] text-zinc-400" data-testid="approval-code-names">
      <CodeNames files={got.files} more={got.more} submoduleNote={got.submoduleNote} />
    </div>
  );
}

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
  /** True when rendered as an inline card (Build › Code / Harness), omitting role="dialog". */
  inline?: boolean;
  /** True when wrapped inside shared `<Modal>`, which owns role="dialog" and the shell. */
  inModal?: boolean;
}

export function SendToComputer({
  peer,
  threadId,
  onClose,
  onSent,
  kind = "chat",
  inline = false,
  inModal = false,
}: SendToComputerProps) {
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
  const sendingRef = useRef(false);
  const previewSeqRef = useRef(0);
  const mountedRef = useRef(true);
  const daemonEpoch = useDaemonEpoch();
  const lastEpochRef = useRef(daemonEpoch);
  const view = read && read.peer === peer && read.threadId === threadId ? read.view : null;

  const loadPreview = useCallback(() => {
    const seq = ++previewSeqRef.current;
    setError(null);
    if (!threadId) {
      setRead(null);
      setReading(false);
      setError(NOT_SAVED);
      return;
    }
    setReading(true);
    get<unknown>(`${handOverPath(peer)}?thread_id=${encodeURIComponent(threadId)}`)
      .then((raw) => {
        if (!mountedRef.current || seq !== previewSeqRef.current) return;
        const v = decodeView(raw, peer);
        if (v) setRead({ peer, threadId, view: v });
        else {
          setRead(null);
          setError(NOT_READ);
        }
      })
      .catch(() => {
        if (!mountedRef.current || seq !== previewSeqRef.current) return;
        setError(NOT_READ);
      })
      .finally(() => {
        if (!mountedRef.current || seq !== previewSeqRef.current) return;
        setReading(false);
      });
  }, [peer, threadId]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      sendSeqRef.current += 1;
      previewSeqRef.current += 1;
      sendingRef.current = false;
    };
  }, []);

  useEffect(() => {
    sendSeqRef.current += 1;
    sendingRef.current = false;
    setRead(null);
    setSending(false);
    loadPreview();
    return () => {
      previewSeqRef.current += 1;
    };
  }, [peer, threadId, loadPreview]);

  useEffect(() => {
    if (lastEpochRef.current === daemonEpoch) return;
    lastEpochRef.current = daemonEpoch;
    if (sendingRef.current || !threadId) return;
    loadPreview();
  }, [daemonEpoch, threadId, loadPreview]);

  // H-11 review: a coding session's Send was refused (above all "changed
  // after the card was read"): read the session again, so the card shows
  // what would go NOW and its new mark. The refusal's words stay, unless
  // the session read again carries a refusal of its own (round 2): then
  // that is the reason shown, as Send is gone. Dropped when the card moved
  // to another chat or computer, or closed.
  async function readAgain(p: string, t: string, stillMine: () => boolean) {
    const seq = ++previewSeqRef.current;
    setReading(true);
    try {
      const v = decodeView(await get<unknown>(`${handOverPath(p)}?thread_id=${encodeURIComponent(t)}`), p);
      if (!mountedRef.current || !stillMine() || seq !== previewSeqRef.current) return;
      if (v) {
        setRead({ peer: p, threadId: t, view: v });
        if (v.refusal) setError(null);
      } else setError(NOT_READ);
    } catch {
      if (mountedRef.current && stillMine() && seq === previewSeqRef.current) setError(NOT_READ);
    } finally {
      if (mountedRef.current && stillMine() && seq === previewSeqRef.current) setReading(false);
    }
  }

  async function send() {
    if (sendingRef.current || !read || !view || view.refusal || sending || reading) return;
    sendingRef.current = true;
    const mine = sendSeqRef.current;
    const stillMine = () => mountedRef.current && mine === sendSeqRef.current;
    setSending(true);
    setError(null);
    try {
      // The chat that was read and shown, never a newer prop.
      // H-11: a coding session's card posts its mark, so only what it named goes.
      const seen = read.view.code?.seen ?? "";
      const res = await post<{ words?: unknown }>(
        handOverPath(read.peer),
        seen ? { thread_id: read.threadId, seen } : { thread_id: read.threadId },
        { timeoutMs: SEND_TIMEOUT_MS },
      );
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
      if (read.view.code && f.status >= 400) void readAgain(read.peer, read.threadId, stillMine);
    } finally {
      if (mine === sendSeqRef.current) sendingRef.current = false;
      if (stillMine()) setSending(false);
    }
  }

  const refusal = view?.refusal ?? "";
  const code = view?.code ?? null;
  const title = kind === "code" || code ? codeCardTitle(peer) : cardTitle(peer);
  const omitDialogRole = inline || inModal;
  return (
    <div
      role={omitDialogRole ? undefined : "dialog"}
      aria-label={omitDialogRole ? undefined : title}
      data-testid="send-to-computer"
      className={
        inModal
          ? "w-full max-w-md min-w-0 space-y-2 overflow-y-auto p-4 text-[13px] text-zinc-200"
          : "w-full max-w-md min-w-0 space-y-2 rounded-lg border border-white/10 bg-zinc-900 p-3 text-[13px] text-zinc-200"
      }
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
          <CodeNames files={code.files} more={code.more} submoduleNote={code.submoduleNote} />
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
        {!view && error && threadId && !reading && (
          <button
            type="button"
            data-testid="send-to-retry"
            onClick={() => loadPreview()}
            className="rounded-md border border-white/15 bg-white/[0.06] px-3 py-1 font-medium text-zinc-100 hover:bg-white/[0.12]"
          >
            Try again
          </button>
        )}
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
