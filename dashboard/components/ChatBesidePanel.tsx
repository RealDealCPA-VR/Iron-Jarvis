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
 * POINT (next leaps 38-c, R5.32): the composer's **Point** lets the user
 * click one row or card on the page (lib/besidePoint: the click goes to Iron
 * Jarvis, never to the page); a chip names it, and the NEXT message carries
 * it as `pointed` (lib/pageContext.pointedFrom: never a field's value). It is
 * for that one message: the chip goes at the send, and going to another page
 * drops it. The sent message keeps one line naming what it was about
 * (`pointedAt`, saved with the chat; the model's history is role and words
 * only). On a phone the sheet steps aside while the user clicks, and a bar
 * at the foot of the screen says what to do, with Cancel.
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
import { usePathname } from "next/navigation";
import { ArrowUp, MessageSquarePlus, MousePointerClick, Square, X } from "lucide-react";
import { ApiError, get, post, put } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useChatStream, StreamError, useLiveText } from "@/lib/useChatStream";
import { mintTurnId } from "@/lib/turnRejoin";
import { getDeviceId } from "@/lib/device";
import { turnErrorText } from "@/lib/failureLine";
import { capturePageContext, type PointedThing } from "@/lib/pageContext";
import { startPointing } from "@/lib/besidePoint";
import { decodeConfigCards, type ConfigCard } from "@/lib/configCards";
import { readLocalOnlyDefault } from "@/lib/localOnly";
import { newChatLocalOnly } from "@/lib/localOnlyChat";
import {
  CHAT_BESIDE_EMPTY_WORDS,
  CHAT_BESIDE_WIDTH,
  CHAT_BESIDE_WIDTH_KEY,
  CHAT_BESIDE_WORDS,
  OPEN_IN_CHAT_WORDS,
  POINTING_WORDS,
  POINT_CANCEL_WORDS,
  POINT_REMOVE_WORDS,
  POINT_TITLE_WORDS,
  POINT_WORDS,
  besideAutoTools,
  besideTitle,
  besideTurnBody,
  pointedAtWords,
  pointedLabel,
  pointingAtWords,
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
  const mountedRef = useRef(true);
  const streamRef = useRef(stream);
  streamRef.current = stream;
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
  const boxRef = useRef<HTMLTextAreaElement | null>(null);
  const turnRef = useRef<string>("");
  const streamActiveRef = useRef(false);
  const cancelledTurnRef = useRef<string>("");
  const preStreamInputRef = useRef<{ turnId: string; text: string } | null>(null);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      turnRef.current = "";
      streamActiveRef.current = false;
      preStreamInputRef.current = null;
      streamRef.current.abort();
    };
  }, []);
  // 38-c: Point. A pick runs while `pointing`; what it picked waits for the
  // next message in `pointed` (a ref too: the send reads it synchronously).
  const pathname = usePathname() || "/";
  const [pointing, setPointing] = useState(false);
  const [pointed, setPointedState] = useState<PointedThing | null>(null);
  const pointedRef = useRef<PointedThing | null>(null);
  const stopPointRef = useRef<(() => void) | null>(null);
  const barRef = useRef<HTMLDivElement | null>(null);
  const setPointed = useCallback((next: PointedThing | null) => {
    pointedRef.current = next;
    setPointedState(next);
  }, []);
  const stopPointing = useCallback(() => {
    const stop = stopPointRef.current;
    stopPointRef.current = null;
    stop?.();
    setPointing(false);
  }, []);
  function togglePoint() {
    if (stopPointRef.current) {
      stopPointing();
      return;
    }
    stopPointRef.current = startPointing({
      own: () => [rootRef.current, barRef.current],
      onPick: (thing) => setPointed(thing),
      onEnd: () => {
        stopPointRef.current = null;
        setPointing(false);
      },
    });
    setPointing(true);
  }
  // A pick never outlives the panel.
  useEffect(() => () => stopPointRef.current?.(), []);
  // What was pointed at is about THIS page: another page drops it.
  const pathRef = useRef(pathname);
  useEffect(() => {
    if (pathRef.current === pathname) return;
    pathRef.current = pathname;
    stopPointing();
    setPointed(null);
  }, [pathname, stopPointing, setPointed]);
  // The question is next: once something is picked, the box has the focus.
  useEffect(() => {
    if (pointed) boxRef.current?.focus();
  }, [pointed]);
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  const [restoreError, setRestoreError] = useState("");
  const [restoring, setRestoring] = useState(false);
  const restoreSeqRef = useRef(0);
  const restoreFailedRef = useRef(false);
  // One save at a time; the id is read INSIDE the chain so the first save's
  // "new" becomes a real id before the next save runs (the chat page's rule).
  const saveTarget = useRef<{ id: string | null }>({ id: null });
  const saveChain = useRef<Promise<void>>(Promise.resolve());
  // Local only for THIS conversation: null until its first turn decides it.
  const localOnlyRef = useRef<boolean | null>(null);
  // The kept conversation's saved Local only (null: none is kept, or it is gone).
  const keptLocalOnly = useRef<Promise<boolean | null>>(Promise.resolve(null));

  const loadKept = useCallback((kept: string) => {
    const seq = ++restoreSeqRef.current;
    restoreFailedRef.current = false;
    setRestoreError("");
    setRestoring(true);
    const req = get<{ messages?: unknown; setup?: { local_only?: unknown } }>(
      `/chat/threads/${encodeURIComponent(kept)}`,
    )
      .then((t) => {
        if (!mountedRef.current || seq !== restoreSeqRef.current) return null;
        const decoded = decodeMessages(t.messages);
        saveTarget.current = { id: kept };
        setThreadId(kept);
        if (messagesRef.current.length === 0) {
          messagesRef.current = decoded;
          setMessages(decoded);
        }
        restoreFailedRef.current = false;
        setRestoreError("");
        return t.setup?.local_only === true;
      })
      .catch((e) => {
        if (!mountedRef.current || seq !== restoreSeqRef.current) return null;
        if (e instanceof ApiError && e.status === 404) {
          // Deleted on the chat page: the next message starts a new one.
          writeBesideThread("");
          saveTarget.current = { id: null };
          restoreFailedRef.current = false;
          setRestoreError("");
          setThreadId("");
          return null;
        }
        // Non-404 cold-start/offline failure: keep saveTarget null and gate
        // sending so a new message cannot overwrite the unread server thread.
        saveTarget.current = { id: null };
        restoreFailedRef.current = true;
        setRestoreError(e instanceof Error && e.message ? e.message : "Could not load your previous chat.");
        return null;
      })
      .finally(() => {
        if (mountedRef.current && seq === restoreSeqRef.current) setRestoring(false);
      });
    keptLocalOnly.current = req;
    return req;
  }, []);

  // The kept conversation, read once when the panel opens.
  useEffect(() => {
    const kept = readBesideThread();
    if (!kept) return;
    void loadKept(kept);
    return () => {
      restoreSeqRef.current += 1;
    };
  }, [loadKept]);

  // Recover automatically when the daemon reconnects after a cold-start failure.
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (restoreFailedRef.current) {
      const kept = readBesideThread();
      if (kept) void loadKept(kept);
    }
  }, [epoch, loadKept]);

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
        const seg = target.id ? encodeURIComponent(target.id) : "new";
        const res = await put<{ id: string }>(`/chat/threads/${seg}`, {
          messages: msgs,
          ...(creating ? { title: besideTitle(first) } : {}),
          // A new Local only chat is saved so (later saves leave setup as is).
          ...(creating && localOnlyRef.current === true ? { setup: { local_only: true } } : {}),
        });
        target.id = res.id;
        writeBesideThread(res.id);
        if (mountedRef.current && saveTarget.current === target) setThreadId(res.id);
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
    if (!text || busy || turnRef.current || restoreFailedRef.current) return;
    const turnId = mintTurnId();
    turnRef.current = turnId;
    streamActiveRef.current = false;
    cancelledTurnRef.current = "";
    preStreamInputRef.current = { turnId, text };
    let history: Msg[] | null = null;
    try {
      // 38-c: what was pointed at goes with THIS message only.
      const pointedNow = pointedRef.current;
      if (stopPointRef.current) stopPointing();
      setPointed(null);
      setInput("");
      setError("");
      setBusy(true);
      if (localOnlyRef.current === null) {
        // Before the first turn (and after the kept conversation has loaded,
        // so its messages lead this one): a kept chat's saved setup, else the
        // new-chat rule.
        const kept = await keptLocalOnly.current;
        if (!mountedRef.current || turnRef.current !== turnId || cancelledTurnRef.current === turnId) return;
        if (restoreFailedRef.current) {
          setInput((cur) => cur || text);
          return;
        }
        const newLocal = saveTarget.current.id
          ? false
          : newChatLocalOnly(readLocalOnlyDefault(), await readNewChatsLocal());
        if (!mountedRef.current || turnRef.current !== turnId || cancelledTurnRef.current === turnId) return;
        localOnlyRef.current = kept ?? newLocal;
      }
      if (!mountedRef.current || turnRef.current !== turnId || cancelledTurnRef.current === turnId) return;
      preStreamInputRef.current = null;
      history = [
        ...messagesRef.current,
        { role: "user", content: text, turnId, ...(pointedNow ? { pointedAt: pointedLabel(pointedNow) } : {}) },
      ];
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
      streamActiveRef.current = true;
      const res = await stream.run(
        besideTurnBody({
          history,
          page,
          pointed: pointedNow,
          threadId: box.id,
          turnId,
          autoTools: besideAutoTools(),
          deviceId: getDeviceId(),
          localOnly: localOnlyRef.current === true,
        }),
      );
      if (!mountedRef.current || turnRef.current !== turnId) return;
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
      if (!mountedRef.current || turnRef.current !== turnId) return;
      if (history) {
        const partial = e instanceof StreamError ? e.partial : "";
        const full: Msg[] = partial
          ? [...history, { role: "assistant", content: partial, interrupted: true, turnId }]
          : history;
        setMessages(full);
        queueSave(full);
      } else {
        setInput((cur) => cur || text);
      }
      setError(turnErrorText(e));
    } finally {
      if (preStreamInputRef.current?.turnId === turnId) {
        preStreamInputRef.current = null;
      }
      if (turnRef.current === turnId) {
        turnRef.current = "";
        streamActiveRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  function stop() {
    const id = turnRef.current;
    if (id) cancelledTurnRef.current = id;
    if (!streamActiveRef.current) {
      const pending = preStreamInputRef.current;
      preStreamInputRef.current = null;
      turnRef.current = "";
      if (mountedRef.current) {
        if (pending && pending.turnId === id) {
          setInput((cur) => cur || pending.text);
        }
        setBusy(false);
      }
      stream.abort();
      return;
    }
    // The Stop is the daemon's to record (it owns a named turn), then the
    // stream lets go.
    if (id) void post(`/chat/turns/${encodeURIComponent(id)}/stop`, {}).catch(() => {});
    stream.abort();
  }

  function startOver() {
    if (busy || turnRef.current) return;
    restoreSeqRef.current += 1;
    restoreFailedRef.current = false;
    setRestoreError("");
    setRestoring(false);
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
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void send();
    }
  }

  function onPanelKey(e: KeyboardEvent<HTMLElement>) {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    if (e.key === "Escape" && !stream.approval) {
      e.stopPropagation();
      setChatBesideOpen(false);
    }
  }

  const ready = !!input.trim() && !busy && !restoreError;
  const asking = !!stream.approval;
  const pointedName = pointed ? pointedLabel(pointed) : "";
  return (
    <>
    {pointing && (
      // 38-c, a phone: the sheet steps aside while the user clicks the page;
      // this bar at the foot of the screen says what to do (md and up the
      // line sits in the panel's composer instead).
      <div
        ref={barRef}
        role="status"
        data-testid="chat-beside-point-bar"
        data-no-page-context=""
        className="fixed inset-x-3 bottom-3 z-50 flex items-center gap-3 rounded-xl border border-white/[0.08] bg-ink-950 px-3 py-2 text-[13px] text-zinc-200 shadow-2xl md:hidden"
      >
        <MousePointerClick size={15} aria-hidden className="shrink-0 text-accent-soft" />
        <span className="min-w-0 flex-1">{POINTING_WORDS}</span>
        <button
          type="button"
          onClick={stopPointing}
          data-testid="chat-beside-point-bar-cancel"
          className="shrink-0 rounded-lg px-2 py-1 text-[12px] text-accent-soft hover:bg-white/[0.06]"
        >
          {POINT_CANCEL_WORDS}
        </button>
      </div>
    )}
    <aside
      ref={rootRef}
      aria-label={CHAT_BESIDE_WORDS}
      data-testid="chat-beside"
      // Never part of the page it is beside (lib/pageContext skips it).
      data-no-page-context=""
      onKeyDown={onPanelKey}
      style={width === null ? undefined : ({ "--side-w": `${width}px` } as React.CSSProperties)}
      className={
        // A phone: the whole screen, as a sheet over the page (stepped
        // aside while Point waits for a click on the page). A tablet (md): a
        // panel over the right of the page, under the title bar.
        // From lg: a column beside the page; from xl its width is the user's.
        `fixed inset-0 z-50 ${pointing ? "hidden md:flex" : "flex"} flex-col bg-ink-950 ` +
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
          disabled={busy || (messages.length === 0 && !restoreError)}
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
        {restoreError && (
          <div
            role="alert"
            data-testid="chat-beside-restore-error"
            className="flex flex-wrap items-center gap-2 rounded-lg border border-tone-danger/30 bg-tone-danger/10 px-2.5 py-2 text-[12px] text-tone-danger"
          >
            <span className="min-w-0 flex-1">Could not load your previous chat: {restoreError}</span>
            <button
              type="button"
              disabled={restoring}
              onClick={() => {
                const kept = readBesideThread();
                if (kept) void loadKept(kept);
              }}
              data-testid="chat-beside-restore-retry"
              className="shrink-0 rounded-md border border-tone-danger/40 px-2 py-0.5 text-[11px] hover:bg-tone-danger/15 disabled:opacity-50"
            >
              {restoring ? "Retrying…" : "Retry"}
            </button>
          </div>
        )}
        {messages.length === 0 && !busy && !restoreError && (
          <p className="px-1 text-[13px] text-zinc-500" data-testid="chat-beside-empty">
            {CHAT_BESIDE_EMPTY_WORDS}
          </p>
        )}
        {messages.map((m, i) =>
          m.role === "user" ? (
            <div key={`${m.turnId ?? ""}-u-${i}`} className="flex flex-col items-end gap-1">
              {typeof m.pointedAt === "string" && m.pointedAt ? (
                // 38-c: what this message was about (saved with the chat).
                <p
                  className="flex max-w-full items-center gap-1 truncate text-[11px] text-zinc-500"
                  data-testid="chat-beside-pointed-at"
                >
                  <MousePointerClick size={11} aria-hidden className="shrink-0" />
                  <span className="truncate">{pointedAtWords(m.pointedAt)}</span>
                </p>
              ) : null}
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
          {pointing ? (
            // 38-c: the pick waits for a click on the page.
            <div
              role="status"
              data-testid="chat-beside-pointing"
              className="flex items-center gap-2 px-3 pt-2 text-[12px] text-zinc-300"
            >
              <MousePointerClick size={13} aria-hidden className="shrink-0 text-accent-soft" />
              <span className="min-w-0 flex-1">{POINTING_WORDS}</span>
              <button
                type="button"
                onClick={stopPointing}
                data-testid="chat-beside-point-cancel"
                className="shrink-0 rounded-md px-1.5 py-0.5 text-accent-soft hover:bg-white/[0.06]"
              >
                {POINT_CANCEL_WORDS}
              </button>
            </div>
          ) : pointed ? (
            // 38-c: what the next message is about.
            <div className="flex px-2 pt-2">
              <span
                data-testid="chat-beside-pointed"
                className="flex min-w-0 max-w-full items-center gap-1.5 rounded-full border border-white/[0.08] bg-white/[0.04] py-0.5 pl-2 pr-0.5 text-[12px] text-zinc-200"
              >
                <MousePointerClick size={12} aria-hidden className="shrink-0 text-accent-soft" />
                <span className="truncate">{pointingAtWords(pointedName)}</span>
                <button
                  type="button"
                  onClick={() => setPointed(null)}
                  aria-label={POINT_REMOVE_WORDS}
                  title={POINT_REMOVE_WORDS}
                  data-testid="chat-beside-pointed-remove"
                  className="grid h-5 w-5 shrink-0 place-items-center rounded-full text-zinc-400 hover:bg-white/[0.08] hover:text-zinc-100"
                >
                  <X size={11} aria-hidden />
                </button>
              </span>
            </div>
          ) : null}
          <label htmlFor="chat-beside-box" className="sr-only">
            Message
          </label>
          <textarea
            id="chat-beside-box"
            ref={boxRef}
            data-testid="chat-beside-box"
            rows={2}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={onKey}
            placeholder="Ask about this page"
            className={PANE_COMPOSER_BOX}
          />
          <div className="flex items-center justify-between gap-2 px-2 pb-2">
            <button
              type="button"
              onClick={togglePoint}
              aria-pressed={pointing}
              title={POINT_TITLE_WORDS}
              data-testid="chat-beside-point"
              className={
                "flex h-8 items-center gap-1.5 rounded-lg px-2 text-[12px] hover:bg-white/[0.06] " +
                (pointing ? "bg-white/[0.06] text-accent-soft" : "text-zinc-400 hover:text-zinc-100")
              }
            >
              <MousePointerClick size={14} aria-hidden />
              {POINT_WORDS}
            </button>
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
    </>
  );
}
