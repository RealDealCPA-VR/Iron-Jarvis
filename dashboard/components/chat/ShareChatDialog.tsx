"use client";

// Share a saved chat thread. Two honest renderings from the daemon
// (POST /chat/threads/{id}/share): FULL — the verbatim transcript — or
// COMPACTED — a faithful digest via the one-shot LLM path. The preview IS
// the exact text you copy; downloads add a .md file or a self-contained
// .html page. Nothing is published anywhere: sharing = your clipboard,
// your files, your apps.

import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlignLeft,
  Check,
  Copy,
  Download,
  FileCode2,
  Loader2,
  Mail,
  MessageCircle,
  RefreshCw,
  Share2,
  Sparkles,
  X,
} from "lucide-react";
import { ApiError, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { Modal } from "@/components/Modal";

type ShareMode = "full" | "compact";

interface ShareResult {
  content: string;
  mode: string;
  format: string;
  title: string;
  messages: number;
  /** Which provider produced a compact digest (transparency). */
  provider?: string;
}

/** mailto: URLs break around ~2k chars; keep a margin. Longer texts share
 *  via Copy/Download instead of a silently truncated email. */
const MAILTO_MAX = 1800;
/** wa.me tolerates long texts but browsers cap URL length — stay sane. */
const WHATSAPP_MAX = 6000;

function slugify(title: string): string {
  const s = title
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 60);
  return s || "chat";
}

function downloadText(name: string, text: string, type: string) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export function ShareChatDialog({
  threadId,
  title,
  onClose,
}: {
  threadId: string;
  title: string;
  onClose: () => void;
}) {
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  const [forThreadId, setForThreadId] = useState(threadId);
  const [mode, setMode] = useState<ShareMode>("full");
  const [results, setResults] = useState<Partial<Record<ShareMode, ShareResult>>>({});
  const resultsRef = useRef<Partial<Record<ShareMode, ShareResult>>>({});
  const resultsThreadRef = useRef(threadId);
  const reqSeqRef = useRef(0);
  const htmlSeqRef = useRef(0);
  const htmlBusyRef = useRef(false);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [htmlBusy, setHtmlBusy] = useState(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      reqSeqRef.current += 1;
      htmlSeqRef.current += 1;
      htmlBusyRef.current = false;
      abortRef.current?.abort();
      abortRef.current = null;
      if (copyTimerRef.current !== null) {
        clearTimeout(copyTimerRef.current);
        copyTimerRef.current = null;
      }
    };
  }, []);

  const prevThreadIdRef = useRef(threadId);
  useEffect(() => {
    if (prevThreadIdRef.current === threadId) return;
    prevThreadIdRef.current = threadId;
    reqSeqRef.current += 1;
    htmlSeqRef.current += 1;
    htmlBusyRef.current = false;
    abortRef.current?.abort();
    abortRef.current = null;
    if (copyTimerRef.current !== null) {
      clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }
    resultsRef.current = {};
    resultsThreadRef.current = threadId;
    setForThreadId(threadId);
    setResults({});
    setError(null);
    setHtmlBusy(false);
    setCopied(false);
  }, [threadId]);

  const load = useCallback(
    async (m: ShareMode, force = false) => {
      abortRef.current?.abort();
      abortRef.current = null;
      const seq = ++reqSeqRef.current;
      if (resultsThreadRef.current !== threadId) {
        resultsRef.current = {};
        resultsThreadRef.current = threadId;
      }
      setForThreadId(threadId);
      setError(null);
      if (!force && resultsRef.current[m]) {
        setLoading(false);
        return;
      }
      const ctl = new AbortController();
      abortRef.current = ctl;
      setLoading(true);
      try {
        const r = await post<ShareResult>(
          `/chat/threads/${encodeURIComponent(threadId)}/share`,
          { mode: m },
          { signal: ctl.signal },
        );
        if (!mountedRef.current || reqSeqRef.current !== seq) return;
        const next = { ...resultsRef.current, [m]: r };
        resultsRef.current = next;
        setForThreadId(threadId);
        setResults(next);
      } catch (e) {
        if (!mountedRef.current || reqSeqRef.current !== seq) return;
        if (e instanceof ApiError && e.cancelled) return;
        setForThreadId(threadId);
        setError(e instanceof ApiError ? e.message : String(e));
      } finally {
        if (abortRef.current === ctl) abortRef.current = null;
        if (mountedRef.current && reqSeqRef.current === seq) setLoading(false);
      }
    },
    [threadId],
  );

  useEffect(() => {
    void load(mode);
  }, [mode, load]);

  const sameThread = forThreadId === threadId;
  const activeResults = sameThread ? results : {};
  const activeLoading = sameThread ? loading : true;
  const activeError = sameThread ? error : null;
  const activeHtmlBusy = sameThread ? htmlBusy : false;
  const activeCopied = sameThread ? copied : false;

  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (activeError && !resultsRef.current[mode]) {
      void load(mode, true);
    }
  }, [epoch, activeError, mode, load]);

  const cur = activeResults[mode];
  const content = cur?.content ?? "";

  async function copy() {
    if (!content) return;
    try {
      await navigator.clipboard.writeText(content);
      if (!mountedRef.current) return;
      setCopied(true);
      if (copyTimerRef.current !== null) clearTimeout(copyTimerRef.current);
      copyTimerRef.current = setTimeout(() => {
        copyTimerRef.current = null;
        if (mountedRef.current) setCopied(false);
      }, 1500);
    } catch {
      if (mountedRef.current) {
        setError("Couldn't reach the clipboard. Select the preview and copy manually.");
      }
    }
  }

  function downloadMd() {
    if (!content) return;
    const suffix = mode === "compact" ? "-compacted" : "";
    downloadText(`${slugify(title)}${suffix}.md`, content, "text/markdown");
  }

  async function downloadHtml() {
    if (htmlBusyRef.current) return;
    htmlBusyRef.current = true;
    const seq = ++htmlSeqRef.current;
    const snapMode = mode;
    const snapTitle = title;
    setHtmlBusy(true);
    setError(null);
    try {
      const r = await post<ShareResult>(`/chat/threads/${encodeURIComponent(threadId)}/share`, {
        mode: snapMode,
        format: "html",
      });
      if (!mountedRef.current || htmlSeqRef.current !== seq) return;
      const suffix = snapMode === "compact" ? "-compacted" : "";
      downloadText(`${slugify(snapTitle)}${suffix}.html`, r.content, "text/html");
    } catch (e) {
      if (mountedRef.current && htmlSeqRef.current === seq) {
        setError(e instanceof ApiError ? e.message : String(e));
      }
    } finally {
      if (htmlSeqRef.current === seq) {
        htmlBusyRef.current = false;
        if (mountedRef.current) setHtmlBusy(false);
      }
    }
  }

  const enc = encodeURIComponent;
  const mailtoOk = content.length > 0 && content.length <= MAILTO_MAX;
  const whatsOk = content.length > 0 && content.length <= WHATSAPP_MAX;
  const tooLong = "Too long for this channel. Use Copy or a download instead.";

  return (
    // PORTALLED (v1.216.1) — same class as the Projects folder picker this
    // release fixes: a `fixed inset-0` overlay is pinned to the nearest
    // ancestor with a `backdrop-filter` (every `.card-surface` in this app),
    // not to the viewport. `Modal` renders into document.body and owns the
    // backdrop, Escape and the scroll lock.
    <Modal
      label={`Share ${title}`}
      onClose={onClose}
      busy={activeHtmlBusy}
      className="w-full max-w-[38rem]"
      testId="share-chat"
    >
        <header className="flex shrink-0 items-center gap-2 border-b hairline px-4 py-3">
          <Share2 size={16} className="text-accent-soft/80" />
          <h2 className="min-w-0 truncate text-[13px] font-semibold tracking-wide text-zinc-200">
            Share “{title}”
          </h2>
          <button
            type="button"
            onClick={onClose}
            disabled={activeHtmlBusy}
            title="Close"
            aria-label="Close"
            className="ml-auto grid h-6 w-6 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 disabled:opacity-50"
          >
            <X size={14} />
          </button>
        </header>

        {/* Mode toggle ------------------------------------------------------ */}
        <div className="flex shrink-0 flex-wrap items-center gap-2 border-b hairline px-4 py-2.5">
          <div
            role="group"
            aria-label="What to share"
            className="flex items-center overflow-hidden rounded-xl border border-white/10 bg-white/[0.02]"
          >
            <button
              type="button"
              onClick={() => {
                if (!activeHtmlBusy) setMode("full");
              }}
              disabled={activeHtmlBusy}
              aria-pressed={mode === "full"}
              title="The complete conversation, word for word"
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-[13px] font-medium transition-colors disabled:opacity-50 ${
                mode === "full"
                  ? "bg-accent/15 text-accent-soft"
                  : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              <AlignLeft size={13} /> Full chat
            </button>
            <button
              type="button"
              onClick={() => {
                if (!activeHtmlBusy) setMode("compact");
              }}
              disabled={activeHtmlBusy}
              aria-pressed={mode === "compact"}
              title="A short digest of the conversation, written by your model"
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-[13px] font-medium transition-colors disabled:opacity-50 ${
                mode === "compact"
                  ? "bg-accent/15 text-accent-soft"
                  : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              <Sparkles size={13} /> Compacted
            </button>
          </div>
          {cur && (
            <span className="text-[11px] text-zinc-500">
              {cur.messages} message{cur.messages === 1 ? "" : "s"}
              {mode === "compact" && cur.provider ? ` · digest by ${cur.provider}` : ""}
            </span>
          )}
          {mode === "compact" && cur && (
            <button
              type="button"
              onClick={() => void load("compact", true)}
              disabled={activeLoading || activeHtmlBusy}
              title="Write the digest again"
              className="btn-ghost ml-auto px-2 py-1 text-[12px]"
            >
              <RefreshCw size={12} className={activeLoading ? "animate-spin" : ""} /> Redo
            </button>
          )}
        </div>

        {/* Preview — exactly what Copy puts on the clipboard ---------------- */}
        <div className="min-h-[14rem] flex-1 overflow-y-auto px-4 py-3">
          {activeLoading && !cur ? (
            <div className="flex h-full min-h-[12rem] items-center justify-center gap-2 text-[13px] text-zinc-500">
              <Loader2 size={15} className="animate-spin" />
              {mode === "compact" ? "compacting the conversation…" : "loading…"}
            </div>
          ) : activeError ? (
            <div
              role="alert"
              className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-tone-danger/30 bg-tone-danger/[0.06] px-3 py-2.5 text-[13px] leading-relaxed text-tone-danger"
            >
              <span className="min-w-0 flex-1">{activeError}</span>
              <button
                type="button"
                onClick={() => void load(mode, true)}
                disabled={activeLoading || activeHtmlBusy}
                className="btn-ghost shrink-0 px-2.5 py-1 text-[12px] text-zinc-200"
              >
                <RefreshCw size={12} className={activeLoading ? "animate-spin" : ""} /> Retry
              </button>
            </div>
          ) : (
            <pre className="whitespace-pre-wrap break-words font-mono text-[12px] leading-relaxed text-zinc-300">
              {content}
            </pre>
          )}
        </div>

        {/* Actions ----------------------------------------------------------- */}
        <footer className="shrink-0 border-t hairline px-4 py-3">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => void copy()}
              disabled={!content || activeLoading}
              className="btn-accent py-1.5 text-[13px]"
            >
              {activeCopied ? (
                <>
                  <Check size={14} /> Copied
                </>
              ) : (
                <>
                  <Copy size={14} /> Copy
                </>
              )}
            </button>
            <button
              type="button"
              onClick={downloadMd}
              disabled={!content || activeLoading}
              title="Save as a markdown file"
              className="btn-ghost py-1.5 text-[13px]"
            >
              <Download size={14} /> .md
            </button>
            <button
              type="button"
              onClick={() => void downloadHtml()}
              disabled={!content || activeLoading || activeHtmlBusy}
              title="Save as a self-contained web page (opens in any browser)"
              className="btn-ghost py-1.5 text-[13px]"
            >
              {activeHtmlBusy ? <Loader2 size={14} className="animate-spin" /> : <FileCode2 size={14} />}{" "}
              .html
            </button>
            <span className="mx-1 hidden h-4 w-px bg-white/10 sm:block" />
            <a
              href={mailtoOk ? `mailto:?subject=${enc(title)}&body=${enc(content)}` : undefined}
              aria-disabled={!mailtoOk}
              title={mailtoOk ? "Send in an email" : tooLong}
              className={`btn-ghost py-1.5 text-[13px] ${mailtoOk ? "" : "pointer-events-none opacity-40"}`}
            >
              <Mail size={14} /> Email
            </a>
            <a
              href={whatsOk ? `https://wa.me/?text=${enc(content)}` : undefined}
              target="_blank"
              rel="noopener noreferrer"
              aria-disabled={!whatsOk}
              title={whatsOk ? "Share on WhatsApp" : tooLong}
              className={`btn-ghost py-1.5 text-[13px] ${whatsOk ? "" : "pointer-events-none opacity-40"}`}
            >
              <MessageCircle size={14} /> WhatsApp
            </a>
          </div>
          {mode === "compact" && (
            <p className="mt-2 text-[11px] leading-relaxed text-zinc-500">
              The digest is written by your model from this conversation. Give it a
              quick read before sending.
            </p>
          )}
        </footer>
    </Modal>
  );
}
