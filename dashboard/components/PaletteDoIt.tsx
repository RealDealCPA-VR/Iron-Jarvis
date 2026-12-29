"use client";

/**
 * CTRL K DOES A SIMPLE REQUEST IN THE BOX (next leaps 38-b, R4.41): the
 * press. Loaded by components/CommandPalette.tsx with `next/dynamic`
 * (`ssr: false`) only when "Do it here" is pressed, so the layout never
 * carries the chat's modules (38-a found their `useId`s disagreeing with the
 * server's on hydration).
 *
 * ONE ordinary stream turn (`useChatStream`, the lane every card needs),
 * built from Chat beside's pattern: the request, the page AS IT IS NOW
 * (lib/pageContext, never what is typed in a box; none on the chat itself),
 * the device's Auto tools, its turn's name, and the day's "From search"
 * chat (lib/paletteDo). The question card takes the box (`PaneAsk`, which
 * answers keys only while focus is inside it), the change cards with Undo
 * stay in the box (`ConfigCards`, which also tells the page behind to read
 * its rows again). A reply with no card shows its first lines and
 * "Continue in Chat".
 *
 * The turn lives in THIS component, which the palette keeps mounted while a
 * press is working even when the box is closed: closing the box hides the
 * view (the portal's slot is gone) and never stops the turn; the next Ctrl K
 * shows it again where it is.
 *
 * Only the request is sent (the daemon is stateless here): each press is a
 * request of its own. The day's chat keeps every press and its reply, so
 * "Continue in Chat" carries on with all of them there.
 */

import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ApiError, get, post, put } from "@/lib/api";
import { useChatStream, StreamError, useLiveText } from "@/lib/useChatStream";
import { mintTurnId } from "@/lib/turnRejoin";
import { getDeviceId } from "@/lib/device";
import { turnErrorText } from "@/lib/failureLine";
import { capturePageContext, isChatSurface } from "@/lib/pageContext";
import type { ConfigCard } from "@/lib/configCards";
import { readLocalOnlyDefault } from "@/lib/localOnly";
import { newChatLocalOnly } from "@/lib/localOnlyChat";
import { besideAutoTools, besideTurnBody } from "@/lib/chatBeside";
import {
  CONTINUE_IN_CHAT_WORDS,
  FROM_SEARCH_TITLE,
  dayKey,
  firstLines,
  mergeTurn,
  pickFromSearch,
  readFromSearch,
  writeFromSearch,
  type DoMessage,
  type KeptThread,
} from "@/lib/paletteDo";
import { Markdown } from "@/components/Markdown";
import { ConfigCards } from "@/components/chat/ConfigCards";
import { PaneAsk } from "@/components/terminal/PaneAsk";

type Msg = DoMessage & { configCards?: ConfigCard[]; interrupted?: boolean };

/** How many times a save is tried again after another window saved the
 *  chat first (409). */
const SAVE_TRIES = 3;

function decodeMessages(raw: unknown): Msg[] {
  if (!Array.isArray(raw)) return [];
  const out: Msg[] = [];
  for (const m of raw) {
    if (!m || typeof m !== "object") continue;
    const r = m as Record<string, unknown>;
    if ((r.role !== "user" && r.role !== "assistant") || typeof r.content !== "string") continue;
    out.push({ ...(r as object), role: r.role, content: r.content } as Msg);
  }
  return out;
}

/** "Start new chats local only", read AT the press (never cached). */
function readNewChatsLocal(): Promise<boolean> {
  return get<{ settings?: { chat_new_local_only?: boolean } }>("/settings")
    .then((d) => d.settings?.chat_new_local_only === true)
    .catch(() => false);
}

type ThreadRead = KeptThread & { messages?: unknown; updated_at?: string | null };

function LiveLines({ stream }: { stream: ReturnType<typeof useChatStream> }) {
  const text = useLiveText(stream);
  return (
    <div className="line-clamp-4 text-[13px] text-zinc-300" data-testid="palette-do-live">
      {text ? <Markdown content={firstLines(text)} /> : <span className="text-zinc-500">Working…</span>}
    </div>
  );
}

export function PaletteDoIt({
  text,
  slot,
  onBusy,
  onAsking,
  onOpenChat,
}: {
  /** The words typed in the box. */
  text: string;
  /** Where the view is drawn (inside the open box), or null while the box is
   *  closed: the turn goes on, nothing is drawn. */
  slot: HTMLElement | null;
  /** True while the turn works (the box keeps this press when closed). */
  onBusy: (busy: boolean) => void;
  /** True while a question card waits for the user's answer: the box stays
   *  open then, and opens again if it was closed (never waiting unseen). */
  onAsking?: (asking: boolean) => void;
  /** "Continue in Chat": open the day's chat on the chat page. */
  onOpenChat: (href: string) => void;
}) {
  const stream = useChatStream();
  const mountedRef = useRef(true);
  const streamRef = useRef(stream);
  streamRef.current = stream;
  const [busy, setBusy] = useState(true);
  const [reply, setReply] = useState<Msg | null>(null);
  const [error, setError] = useState("");
  const [chatId, setChatId] = useState("");
  const rootRef = useRef<HTMLDivElement | null>(null);
  const startedRef = useRef(false);
  const settledRef = useRef(false);
  const stoppedRef = useRef(false);
  const streamActiveRef = useRef(false);
  const turnRef = useRef("");

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (!settledRef.current && !stoppedRef.current) {
        startedRef.current = false;
      }
      turnRef.current = "";
      streamActiveRef.current = false;
      streamRef.current.abort();
    };
  }, []);
  // The chat this press goes to: its id once known, its day, Local only.
  const chatRef = useRef<{ id: string | null; day: string; local: boolean }>({ id: null, day: "", local: false });
  const mineRef = useRef<Msg[]>([]);
  const saveChain = useRef<Promise<void>>(Promise.resolve());

  useEffect(() => {
    onBusy(busy);
  }, [busy, onBusy]);
  useEffect(() => () => onBusy(false), [onBusy]);
  // 38-b review 1: a question card waiting is never left unseen.
  const asking = !!stream.approval;
  useEffect(() => {
    onAsking?.(asking);
  }, [asking, onAsking]);
  useEffect(() => () => onAsking?.(false), [onAsking]);

  /** Save this press's messages into its chat: a new "From search" chat on
   *  the first save, else the chat as the daemon has it with ours put in,
   *  sent with its version stamp (a newer save from another window answers
   *  409: read again, merge again). One save at a time. */
  function queueSave(explicitTurnId?: string) {
    const mine = [...mineRef.current];
    const turnId = explicitTurnId ?? turnRef.current;
    saveChain.current = saveChain.current
      .then(async () => {
        const chat = chatRef.current;
        for (let i = 0; i < SAVE_TRIES; i++) {
          if (!chat.id) {
            const res = await put<{ id: string }>("/chat/threads/new", {
              messages: mine,
              title: FROM_SEARCH_TITLE,
              ...(chat.local ? { setup: { local_only: true } } : {}),
            });
            chat.id = res.id;
            writeFromSearch({ id: res.id, day: chat.day });
            if (mountedRef.current) setChatId(res.id);
            // The turn started before its chat had an id: name it now.
            void post(`/chat/turns/${encodeURIComponent(turnId)}/thread`, { thread_id: res.id }).catch(() => {});
            return;
          }
          let server: ThreadRead;
          try {
            server = await get<ThreadRead>(`/chat/threads/${encodeURIComponent(chat.id)}`);
          } catch (e) {
            if (e instanceof ApiError && e.status === 404) {
              // Deleted meanwhile: this press makes a new one.
              chat.id = null;
              writeFromSearch(null);
              continue;
            }
            throw e;
          }
          try {
            await put(`/chat/threads/${encodeURIComponent(chat.id)}`, {
              messages: mergeTurn(decodeMessages(server.messages), mine, turnId),
              ...(server.updated_at ? { if_updated_at: server.updated_at } : {}),
            });
            return;
          } catch (e) {
            if (e instanceof ApiError && e.status === 409) continue;
            throw e;
          }
        }
      })
      .catch(() => {
        /* best effort, like the side chat: the box still shows the reply */
      });
  }

  async function start() {
    if (stoppedRef.current) return;
    const turnId = mintTurnId();
    turnRef.current = turnId;
    streamActiveRef.current = false;
    try {
      const today = dayKey(new Date());
      const newLocal = newChatLocalOnly(readLocalOnlyDefault(), await readNewChatsLocal());
      if (!mountedRef.current || stoppedRef.current || turnRef.current !== turnId) return;
      const kept = readFromSearch();
      let thread: ThreadRead | null = null;
      if (kept && kept.day === today) {
        thread = await get<ThreadRead>(`/chat/threads/${encodeURIComponent(kept.id)}`).catch(() => null);
        if (!mountedRef.current || stoppedRef.current || turnRef.current !== turnId) return;
      }
      const pick = pickFromSearch(kept, today, thread, newLocal);
      chatRef.current = { id: pick.reuse && kept ? kept.id : null, day: today, local: pick.local };
      if (chatRef.current.id) setChatId(chatRef.current.id);
      mineRef.current = [{ role: "user", content: text, turnId }];
      queueSave(turnId);
      const page =
        typeof document !== "undefined" && !isChatSurface(window.location.pathname)
          ? capturePageContext(document)
          : null;
      streamActiveRef.current = true;
      const res = await stream.run(
        besideTurnBody({
          history: [{ role: "user", content: text }],
          page,
          threadId: chatRef.current.id,
          turnId,
          autoTools: besideAutoTools(),
          deviceId: getDeviceId(),
          localOnly: chatRef.current.local,
        }),
      );
      if (!mountedRef.current || turnRef.current !== turnId) return;
      const cards = res.configCards ?? [];
      const done: Msg = {
        role: "assistant",
        content: res.reply,
        turnId,
        ...(cards.length ? { configCards: cards } : {}),
      };
      mineRef.current = [mineRef.current[0], done];
      setReply(done);
      queueSave(turnId);
    } catch (e) {
      if (!mountedRef.current || turnRef.current !== turnId) return;
      const partial = e instanceof StreamError ? e.partial : "";
      if (partial) {
        const cut: Msg = { role: "assistant", content: partial, interrupted: true, turnId };
        mineRef.current = [mineRef.current[0], cut];
        setReply(cut);
        queueSave(turnId);
      }
      setError(turnErrorText(e));
    } finally {
      if (turnRef.current === turnId) {
        turnRef.current = "";
        streamActiveRef.current = false;
        if (mountedRef.current) {
          settledRef.current = true;
          setBusy(false);
        }
      }
    }
  }

  useEffect(() => {
    // Once per press (a dev build's double effect must not send twice), and
    // never start if Stop was already pressed before passive effects flushed.
    if (startedRef.current || stoppedRef.current) return;
    startedRef.current = true;
    void start();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function stop() {
    const id = turnRef.current;
    if (stoppedRef.current) return;
    stoppedRef.current = true;
    if (!streamActiveRef.current) {
      turnRef.current = "";
      settledRef.current = true;
      if (mountedRef.current) setBusy(false);
    } else if (id) {
      void post(`/chat/turns/${encodeURIComponent(id)}/stop`, {}).catch(() => {});
    }
    stream.abort();
  }

  function settleCard(cardIndex: number, next: ConfigCard) {
    // A card's new state (Undo pressed, a key saved) is kept on the reply in
    // the day's chat too.
    const cur = mineRef.current[1];
    if (!cur?.configCards?.[cardIndex]) return;
    const updated: Msg = { ...cur, configCards: cur.configCards.map((c, k) => (k === cardIndex ? next : c)) };
    mineRef.current = [mineRef.current[0], updated];
    setReply(updated);
    queueSave(cur.turnId);
  }

  if (!slot) return null;
  const cards = reply?.configCards ?? [];
  const dialog = slot.closest('[role="dialog"]');
  const view = (
    <div
      ref={rootRef}
      data-testid="palette-do"
      className="max-h-[60vh] space-y-2 overflow-y-auto p-3"
    >
      {busy && !asking && (
        <div className="flex items-start gap-2">
          <div className="min-w-0 flex-1">
            <LiveLines stream={stream} />
          </div>
          <button
            type="button"
            onClick={stop}
            data-testid="palette-do-stop"
            className="shrink-0 rounded-lg px-2 py-1 text-[12px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-100"
          >
            Stop
          </button>
        </div>
      )}
      {asking && stream.approval ? (
        <PaneAsk approval={stream.approval} paneRoot={{ current: dialog ?? rootRef.current }} />
      ) : null}
      {reply && reply.content.trim() ? (
        <div className="line-clamp-4 text-[13px] text-zinc-300" data-testid="palette-do-reply">
          <Markdown content={firstLines(reply.content)} />
        </div>
      ) : null}
      {reply?.interrupted && <p className="text-[12px] text-tone-warn">This reply was cut off.</p>}
      {cards.length ? <ConfigCards cards={cards} onSettle={settleCard} /> : null}
      {error && (
        <p role="alert" className="text-[12px] text-tone-danger" data-testid="palette-do-error">
          {error}
        </p>
      )}
      {!busy && !cards.length && chatId ? (
        <button
          type="button"
          onClick={() => onOpenChat(`/chat?thread=${encodeURIComponent(chatId)}`)}
          data-testid="palette-do-continue"
          className="rounded-lg px-2 py-1 text-[12px] text-accent-soft hover:bg-white/[0.06]"
        >
          {CONTINUE_IN_CHAT_WORDS}
        </button>
      ) : null}
    </div>
  );
  return createPortal(view, slot);
}

export default PaletteDoIt;
