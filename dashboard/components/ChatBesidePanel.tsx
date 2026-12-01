"use client";

/**
 * CHAT BESIDE (next leaps 38-a, R3.16): the panel. Mounted by
 * components/RideAlong.tsx (the gate in the layout, which loads this module
 * only when the panel is opened): a small chat on the right of any page,
 * that knows the page. Opened from the title bar's quiet icon or from
 * Ctrl K ("Chat beside"); closed until the user opens it, then remembered on
 * this device (D-38.1). Never on the chat itself, a pop-out or Quick Ask's
 * window. From `md` it sits beside the page (dragged wider from `xl`, on its
 * left edge: components/PaneEdge); on a phone it takes the whole screen as a
 * sheet.
 *
 * It is an ORDINARY chat, built from the Build pane chat's pattern (not a
 * fork of the chat page): the same stream lane (`useChatStream`), the same
 * question card in the composer's place (`PaneAsk`, which answers keys only
 * while focus is inside it), the same change cards with Undo
 * (`ConfigCards`), saved to the chat list under its first words, its reply
 * written home by the daemon by its `turnId`. "Open in Chat" carries the
 * conversation to the chat page.
 *
 * Each message carries the page AS IT IS AT THE SEND (lib/pageContext, the
 * same walk "Ask Jarvis about this page" makes: never what is typed in a
 * box, never this panel). The daemon reads it as data, never instructions,
 * and on a page with records of its own offers that page's tools; a change
 * lands as a card, the card announces it (lib/recordChanged), and the page
 * reads its rows again.
 *
 * Local only follows the chat page's rule (lib/localOnlyChat, decision D3):
 * a NEW conversation starts on when "Start new chats local only" is on, else
 * on the user's last choice (both read at that moment, never cached: the panel
 * outlives a page); a kept one follows its saved setup. Decided once
 * per conversation before its first turn; when on, every turn says so and
 * the new chat is saved with it, so "Open in Chat" and a reopen keep it.
 */

import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from "react";
import Link from "next/link";
import { ArrowUp, MessageSquarePlus, Square, X } from "lucide-react";
import { ApiError, get, post, put } from "@/lib/api";
import { useChatStream, StreamError, useLiveText } from "@/lib/useChatStream";
import { mintTurnId } from "@/lib/turnRejoin";
import { getDeviceId } from "@/lib/device";
import { turnErrorText } from "@/lib/failureLine";
import { capturePageContext } from "@/lib/pageContext";
import { decodeConfigCards, type ConfigCard } from "@/lib/configCards";
import { readLocalOnlyDefault } from "@/lib/localOnly";
import { newChatLocalOnly } from "@/lib/localOnlyChat";
import {
  CHAT_BESIDE_EMPTY_WORDS,
  CHAT_BESIDE_WIDTH,
  CHAT_BESIDE_WIDTH_KEY,
  CHAT_BESIDE_WORDS,
  OPEN_IN_CHAT_WORDS,
  besideAutoTools,
  besideTitle,
  besideTurnBody,
  readBesideThread,
  setChatBesideOpen,
  writeBesideThread,
  type BesideMessage,
} from "@/lib/chatBeside";
import { Markdown } from "@/components/Markdown";
import { ConfigCards } from "@/components/chat/ConfigCards";
import { ReviewLine } from "@/components/chat/ReviewLine";
import { decodeReviewLine } from "@/lib/reviewLine";
import { PaneAsk } from "@/components/terminal/PaneAsk";
import { PaneEdge, usePaneWidth } from "@/components/PaneEdge";
import {
  PANE_COMPOSER_BOX,
  PANE_COMPOSER_CARD,
  PANE_REPLY_PROSE,
  PANE_USER_BUBBLE,
  paneSendClass,
} from "@/components/terminal/paneChatLook";

type Msg = BesideMessage & { configCards?: ConfigCard[] };

/** The live reply while it is written (its own component, so the panel does
 *  not redraw per token). */
function LiveReply({ stream }: { stream: ReturnType<typeof useChatStream> }) {
  const text = useLiveText(stream);
  return (
    <div className={PANE_REPLY_PROSE} data-testid="beside-live">
      {text ? <Markdown content={text} /> : <span className="text-zinc-500">Working…</span>}
    </div>
  );
}

function decodeMessages(raw: unknown): Msg[] {
  if (!Array.isArray(raw)) return [];
  const out: Msg[] = [];
  for (const m of raw) {
    if (!m || typeof m !== "object") continue;
    const r = m as Record<string, unknown>;
    if ((r.role !== "user" && r.role !== "assistant") || typeof r.content !== "string") continue;
    const cards = decodeConfigCards(r.configCards);
    out.push({ ...(r as object), role: r.role, content: r.content, ...(cards.length ? { configCards: cards } : {}) } as Msg);
  }
  return out;
}

/** "Start new chats local only" (chat_new_local_only), read AT the decision:
 *  the panel stays mounted across pages, so a value read when it opened can
 *  be out of date (turned on in Settings, or by a card in this panel). */
function readNewChatsLocal(): Promise<boolean> {
  return get<{ settings?: { chat_new_local_only?: boolean } }>("/settings")
    .then((d) => d.settings?.chat_new_local_only === true)
    .catch(() => false);
}

/** The panel itself (mounted only while open and allowed on this page). */
export function ChatBesidePanel() {
  const stream = useChatStream();
  const [messages, setMessages] = useState<Msg[]>([]);
  const messagesRef = useRef<Msg[]>([]);
  messagesRef.current = messages;
  const [threadId, setThreadId] = useState<string>("");
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [width, setWidth] = usePaneWidth(CHAT_BESIDE_WIDTH_KEY);
  const rootRef = useRef<HTMLElement | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);
  const turnRef = useRef<string>("");
  // One save at a time; the id is read INSIDE the chain so the first save's
  // "new" becomes a real id before the next save runs (the chat page's rule).
  const saveTarget = useRef<{ id: string | null }>({ id: null });
  const saveChain = useRef<Promise<void>>(Promise.resolve());
  // Local only for THIS conversation: null until its first turn decides it.
  const localOnlyRef = useRef<boolean | null>(null);
  // The kept conversation's saved Local only (null: none is kept, or it is gone).
  const keptLocalOnly = useRef<Promise<boolean | null>>(Promise.resolve(null));
  // The kept conversation, read once when the panel opens.
  useEffect(() => {
    const kept = readBesideThread();
    if (!kept) return;
    saveTarget.current = { id: kept };
    setThreadId(kept);
    let live = true;
    keptLocalOnly.current = get<{ messages?: unknown; setup?: { local_only?: unknown } }>(
      `/chat/threads/${encodeURIComponent(kept)}`,
    )
      .then((t) => {
        if (live && messagesRef.current.length === 0) setMessages(decodeMessages(t.messages));
        return t.setup?.local_only === true;
      })
      .catch((e) => {
        if (live && e instanceof ApiError && e.status === 404) {
          // Deleted on the chat page: the next message starts a new one.
          writeBesideThread("");
          saveTarget.current = { id: null };
          setThreadId("");
        }
        return null;
      });
    return () => {
      live = false;
    };
  }, []);

  useEffect(() => {
    endRef.current?.scrollIntoView?.({ block: "end" });
  }, [messages, busy]);

  const queueSave = useCallback((msgs: Msg[]) => {
    if (!msgs.length) return;
    const target = saveTarget.current;
    saveChain.current = saveChain.current.then(async () => {
      try {
        const creating = target.id === null;
        const first = msgs.find((m) => m.role === "user")?.content ?? "";
        const res = await put<{ id: string }>(`/chat/threads/${target.id ?? "new"}`, {
          messages: msgs,
          ...(creating ? { title: besideTitle(first) } : {}),
          // A new Local only chat is saved so (later saves leave setup as is).
          ...(creating && localOnlyRef.current === true ? { setup: { local_only: true } } : {}),
        });
        target.id = res.id;
        writeBesideThread(res.id);
        if (saveTarget.current === target) setThreadId(res.id);
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) {
          target.id = null;
          writeBesideThread("");
        }
        /* best-effort, like the pane chat: the bubbles stay on screen */
      }
    });
  }, []);

  async function send() {
    const text = input.trim();
    if (!text || busy || turnRef.current) return;
    const turnId = mintTurnId();
    turnRef.current = turnId;
    setInput("");
    setError("");
    setBusy(true);
    if (localOnlyRef.current === null) {
      // Before the first turn (and after the kept conversation has loaded,
      // so its messages lead this one): a kept chat's saved setup, else the
      // new-chat rule. A kept chat that could not be read stays with the
      // daemon, which reads its saved setup itself.
      const kept = await keptLocalOnly.current;
      localOnlyRef.current =
        kept ??
        (saveTarget.current.id ? false : newChatLocalOnly(readLocalOnlyDefault(), await readNewChatsLocal()));
    }
    const history: Msg[] = [...messagesRef.current, { role: "user", content: text, turnId }];
    setMessages(history);
    queueSave(history);
    const box = saveTarget.current;
    if (!box.id) {
      // A new conversation: link the turn to it once its first save lands.
      void saveChain.current
        .then(() =>
          box.id ? post(`/chat/turns/${encodeURIComponent(turnId)}/thread`, { thread_id: box.id }) : undefined,
        )
        .catch(() => {});
    }
    // The page AS IT IS NOW (its rows may have changed since the last one).
    const page = typeof document !== "undefined" ? capturePageContext(document) : null;
    try {
      const res = await stream.run(
        besideTurnBody({
          history,
          page,
          threadId: box.id,
          turnId,
          autoTools: besideAutoTools(),
          deviceId: getDeviceId(),
          localOnly: localOnlyRef.current === true,
        }),
      );
      const reply: Msg = {
        role: "assistant",
        content: res.reply,
        turnId,
        ...(res.configCards?.length ? { configCards: res.configCards } : {}),
        // 17-b: the morning line, claimed for this reply (saved with it).
        ...(res.reviewLine ? { reviewLine: res.reviewLine } : {}),
        ...(res.route ? { route: res.route } : {}),
      };
      const full = [...history, reply];
      setMessages(full);
      queueSave(full);
    } catch (e) {
      const partial = e instanceof StreamError ? e.partial : "";
      const full: Msg[] = partial
        ? [...history, { role: "assistant", content: partial, interrupted: true, turnId }]
        : history;
      setMessages(full);
      queueSave(full);
      setError(turnErrorText(e));
    } finally {
      turnRef.current = "";
      setBusy(false);
    }
  }

  function stop() {
    const id = turnRef.current;
    // The Stop is the daemon's to record (it owns a named turn), then the
    // stream lets go.
    if (id) void post(`/chat/turns/${encodeURIComponent(id)}/stop`, {}).catch(() => {});
    stream.abort();
  }

  function startOver() {
    if (busy) return;
    writeBesideThread("");
    saveTarget.current = { id: null };
    localOnlyRef.current = null;
    keptLocalOnly.current = Promise.resolve(null);
    setThreadId("");
    setMessages([]);
    setError("");
  }

  function settleCard(index: number, cardIndex: number, next: ConfigCard) {
    const cur = messagesRef.current;
    const target = cur[index];
    if (!target?.configCards?.[cardIndex]) return;
    const cards = target.configCards.map((c, k) => (k === cardIndex ? next : c));
    const updated = cur.map((m, j) => (j === index ? { ...m, configCards: cards } : m));
    setMessages(updated);
    queueSave(updated);
  }

  function onKey(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void send();
    }
  }

  function onPanelKey(e: KeyboardEvent<HTMLElement>) {
    if (e.key === "Escape" && !stream.approval) {
      e.stopPropagation();
      setChatBesideOpen(false);
    }
  }

  const ready = !!input.trim() && !busy;
  const asking = !!stream.approval;
  return (
    <aside
      ref={rootRef}
      aria-label={CHAT_BESIDE_WORDS}
      data-testid="chat-beside"
      // Never part of the page it is beside (lib/pageContext skips it).
      data-no-page-context=""
      onKeyDown={onPanelKey}
      style={width === null ? undefined : ({ "--side-w": `${width}px` } as React.CSSProperties)}
      className={
        // A phone: the whole screen, as a sheet over the page. A tablet
        // (md): a panel over the right of the page, under the title bar.
        // From lg: a column beside the page; from xl its width is the user's.
        "fixed inset-0 z-50 flex flex-col bg-ink-950 " +
        "md:left-auto md:top-10 md:z-30 md:w-[380px] md:border-l md:border-white/[0.06] md:shadow-2xl " +
        "lg:relative lg:inset-auto lg:z-auto lg:shrink-0 lg:bg-ink-950/60 lg:shadow-none " +
        // (Written out whole: Tailwind reads class names from the source.)
        "xl:w-[var(--side-w,380px)] xl:max-w-[calc(100%-420px)]"
      }
    >
      <PaneEdge width={width} fallback={CHAT_BESIDE_WIDTH} onCommit={setWidth} testId="chat-beside-edge" />
      <header className="flex h-10 shrink-0 items-center gap-1 border-b border-white/[0.06] px-2">
        <h2 className="min-w-0 flex-1 truncate px-1 text-[13px] font-medium text-zinc-200">{CHAT_BESIDE_WORDS}</h2>
        {threadId && (
          <Link
            href={`/chat?thread=${encodeURIComponent(threadId)}`}
            data-testid="chat-beside-open-in-chat"
            className="rounded-lg px-2 py-1 text-[12px] text-accent-soft hover:bg-white/[0.06]"
          >
            {OPEN_IN_CHAT_WORDS}
          </Link>
        )}
        <button
          type="button"
          onClick={startOver}
          disabled={busy || messages.length === 0}
          aria-label="New chat"
          title="New chat"
          data-testid="chat-beside-new"
          className="grid h-8 w-8 place-items-center rounded-lg text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-100 disabled:opacity-40"
        >
          <MessageSquarePlus size={15} aria-hidden />
        </button>
        <button
          type="button"
          onClick={() => setChatBesideOpen(false)}
          aria-label={`Close ${CHAT_BESIDE_WORDS}`}
          title="Close"
          data-testid="chat-beside-close"
          className="grid h-8 w-8 place-items-center rounded-lg text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-100"
        >
          <X size={15} aria-hidden />
        </button>
      </header>
      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto px-3 py-3" data-testid="chat-beside-messages">
        {messages.length === 0 && !busy && (
          <p className="px-1 text-[13px] text-zinc-500" data-testid="chat-beside-empty">
            {CHAT_BESIDE_EMPTY_WORDS}
          </p>
        )}
        {messages.map((m, i) =>
          m.role === "user" ? (
            <div key={`${m.turnId ?? ""}-u-${i}`} className="flex justify-end">
              <div className={PANE_USER_BUBBLE}>{m.content}</div>
            </div>
          ) : (
            <div key={`${m.turnId ?? ""}-a-${i}`} className="space-y-1">
              <div className={PANE_REPLY_PROSE}>
                <Markdown content={m.content} />
              </div>
              {m.interrupted && <p className="text-[12px] text-tone-warn">This reply was cut off.</p>}
              {m.configCards?.length ? (
                <ConfigCards cards={m.configCards} onSettle={(k, next) => settleCard(i, k, next)} />
              ) : null}
              {/* 17-b: "3 suggestions from last night. Open Improvements". */}
              <ReviewLine line={decodeReviewLine(m.reviewLine)} />
            </div>
          ),
        )}
        {busy && <LiveReply stream={stream} />}
        {error && (
          <p role="alert" className="text-[12px] text-tone-danger" data-testid="chat-beside-error">
            {error}
          </p>
        )}
        <div ref={endRef} />
      </div>
      <div className="shrink-0 px-3 pb-3">
        {stream.approval ? <PaneAsk approval={stream.approval} paneRoot={rootRef} /> : null}
        <div
          inert={asking}
          aria-hidden={asking || undefined}
          className={`${asking ? "hidden" : "flex"} ${PANE_COMPOSER_CARD}`}
        >
          <label htmlFor="chat-beside-box" className="sr-only">
            Message
          </label>
          <textarea
            id="chat-beside-box"
            data-testid="chat-beside-box"
            rows={2}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={onKey}
            placeholder="Ask about this page"
            className={PANE_COMPOSER_BOX}
          />
          <div className="flex items-center justify-end px-2 pb-2">
            {busy ? (
              <button
                type="button"
                onClick={stop}
                aria-label="Stop"
                title="Stop"
                data-testid="chat-beside-stop"
                className="grid h-8 w-8 place-items-center rounded-full bg-white/[0.08] text-zinc-200 hover:bg-white/[0.14]"
              >
                <Square size={12} aria-hidden />
              </button>
            ) : (
              <button
                type="button"
                onClick={() => void send()}
                disabled={!ready}
                aria-label="Send"
                title="Send"
                data-testid="chat-beside-send"
                className={paneSendClass(ready)}
              >
                <ArrowUp size={15} aria-hidden />
              </button>
            )}
          </div>
        </div>
      </div>
    </aside>
  );
}
