"use client";

// Save a chat draft to your mailbox's Drafts folder, or send it (C-06).
//
// SUGGEST, DON'T ACT. The draft card's two buttons both open THIS dialog, and
// nothing reaches the mail server until a person presses its primary button.
// "Save to Drafts" is the default and sends nothing — the email lands in the
// Drafts folder for review in Outlook. "Send now" is a deliberate switch.
// Attachments are offered only from this conversation's files (the Files
// rail), unticked unless the draft itself names the file.

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Loader2, Mail, Paperclip, X } from "lucide-react";
import { Modal } from "@/components/Modal";
import { get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { splitAddresses } from "@/components/chat/emailDraft";

export type ComposeMode = "draft" | "send";

export interface ComposeResult {
  ok: boolean;
  mode: ComposeMode;
  channel?: string;
  detail?: string;
  folder?: string | null;
  refused?: string[];
  attachments?: string[];
}

interface ChannelRow {
  name?: string;
  type?: string;
}

// v1.311.0: the value helpers moved to ./emailDraft so DraftCard can call
// draftHeaders without keeping this whole dialog on the chat route (it is now
// loaded with next/dynamic). Re-exported so every importer is unchanged.
export { draftHeaders, splitAddresses } from "@/components/chat/emailDraft";

function basename(path: string): string {
  const parts = path.split(/[\\/]/);
  return parts[parts.length - 1] || path;
}

function folderOf(path: string): string {
  const i = Math.max(path.lastIndexOf("\\"), path.lastIndexOf("/"));
  return i > 0 ? path.slice(0, i) : "";
}

export function EmailComposeDialog({
  mode: initialMode,
  subject: initialSubject,
  to: initialTo,
  cc: initialCc,
  files,
  bodyText,
  getBody,
  onClose,
  onDone,
}: {
  mode: ComposeMode;
  subject?: string;
  to: string[];
  cc: string[];
  /** This conversation's files (the Files rail's list). */
  files: readonly string[];
  /** The draft's plain text — used only to pre-tick files it names. */
  bodyText: string;
  /** The message as sent: the card's cleaned HTML + plain text. */
  getBody: () => { html: string; text: string };
  onClose: () => void;
  onDone: (result: ComposeResult) => void;
}) {
  const [mode, setMode] = useState<ComposeMode>(initialMode);
  const [to, setTo] = useState(initialTo.join(", "));
  const [cc, setCc] = useState(initialCc.join(", "));
  const [subject, setSubject] = useState(initialSubject ?? "");
  const [picked, setPicked] = useState<Set<string>>(() => {
    const lower = bodyText.toLowerCase();
    return new Set(files.filter((f) => lower.includes(basename(f).toLowerCase())));
  });
  // undefined = still checking; null = no email account; "" = could not check.
  const [account, setAccount] = useState<string | null | undefined>(undefined);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const firstField = useRef<HTMLInputElement | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const daemonEpoch = useDaemonEpoch();

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    let alive = true;
    get<{ channels?: ChannelRow[] }>("/comm/channels")
      .then((d) => {
        if (!alive) return;
        const row = (d?.channels ?? []).find(
          (c) => String(c?.type ?? "").toLowerCase() === "email",
        );
        setAccount(row ? String(row.name ?? "email") : null);
      })
      .catch(() => {
        // Could not check — let the daemon answer on submit instead of
        // claiming there is no account.
        if (alive) setAccount("");
      });
    return () => {
      alive = false;
    };
  }, [daemonEpoch]);

  useEffect(() => {
    if (account !== undefined && account !== null) firstField.current?.focus();
  }, [account]);

  // v1.315.0: Escape is <Modal>'s now, and it honours `busy` exactly as this
  // dialog's own listener did — a send in flight is never dismissed.

  const toList = splitAddresses(to);
  const canSubmit = !busy && (mode === "draft" || toList.length > 0);

  async function submit() {
    if (busyRef.current || !canSubmit) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    const { html, text } = getBody();
    try {
      const res = await post<ComposeResult>("/comm/email/compose", {
        mode,
        to: toList,
        cc: splitAddresses(cc),
        subject,
        html,
        text,
        attachments: files.filter((f) => picked.has(f)),
      });
      if (!mountedRef.current) return;
      onDone(res);
    } catch (e) {
      if (mountedRef.current) setError(e instanceof Error ? e.message : String(e));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  const title = mode === "draft" ? "Save to Drafts" : "Send email";
  const input =
    "w-full rounded-lg border border-white/10 bg-ink-900/60 px-2.5 py-1.5 text-[13px] text-zinc-100 outline-none transition-colors placeholder:text-zinc-600 focus:border-accent/40";
  const label = "text-[10px] font-semibold uppercase tracking-wider text-zinc-500";

  // v1.315.0 (carry-modal-focus-chat-overlays): the dialog sits on the shared
  // <Modal>, so it takes focus when it opens (the To field's own focus still
  // wins once the account check answers), keeps Tab inside, and hands focus
  // back to the button that opened it. Unchanged on purpose: the size
  // (max-w-lg), the layer (z 50, where this overlay always sat), the scrim,
  // Escape and the backdrop closing it, and `busy` freezing both while a save
  // or send is in flight. The test id rides the overlay, which still holds
  // every field.
  return (
    <Modal
      label={title}
      onClose={onClose}
      busy={busy}
      className="w-full max-w-lg"
      testId="email-compose-dialog"
      z={50}
    >
        <div className="flex shrink-0 items-center gap-2 border-b border-white/[0.06] px-4 py-3">
          <Mail size={14} className="text-accent-soft/80" aria-hidden="true" />
          <span className="flex-1 text-sm font-medium text-zinc-100">{title}</span>
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            aria-label="Close"
            className="grid h-6 w-6 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
          >
            <X size={13} />
          </button>
        </div>

        {account === undefined ? (
          <div className="flex items-center gap-2 px-4 py-6 text-[13px] text-zinc-400">
            <Loader2 size={14} className="animate-spin text-accent-soft" />
            Checking your email account…
          </div>
        ) : account === null ? (
          <div data-testid="compose-no-account" className="space-y-3 px-4 py-4">
            <p className="text-[13px] leading-relaxed text-zinc-200">
              No email account is connected yet.
            </p>
            <p className="text-[13px] leading-relaxed text-zinc-400">
              Add your email in Settings › Notifications (its Email (sending)
              details to send, and its Email (receiving) details to save drafts),
              then use this button again. Until then, Copy still puts the draft on
              your clipboard with its formatting.
            </p>
            <div className="flex justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={onClose}
                className="rounded-lg border border-white/10 px-3 py-1.5 text-[12px] text-zinc-300 transition-colors hover:bg-white/[0.05]"
              >
                Not now
              </button>
              <Link
                href="/channels"
                onClick={onClose}
                className="rounded-lg border border-accent/25 bg-accent/[0.1] px-3 py-1.5 text-[12px] text-accent-soft transition-colors hover:bg-accent/[0.18]"
              >
                Open Notifications
              </Link>
            </div>
          </div>
        ) : (
          // Modal caps the box at 88vh: on a short window the form scrolls
          // inside it instead of losing its buttons off the bottom.
          <div className="min-h-0 space-y-3 overflow-y-auto px-4 py-4">
            <div
              role="radiogroup"
              aria-label="What to do with this email"
              className="inline-flex rounded-lg border border-white/10 p-0.5"
            >
              {(["draft", "send"] as const).map((m) => (
                <button
                  key={m}
                  type="button"
                  role="radio"
                  aria-checked={mode === m}
                  data-testid={`compose-mode-${m}`}
                  disabled={busy}
                  onClick={() => setMode(m)}
                  className={`rounded-md px-2.5 py-1 text-[12px] transition-colors disabled:opacity-50 ${
                    mode === m
                      ? "bg-accent/[0.14] text-accent-soft"
                      : "text-zinc-400 hover:text-zinc-200"
                  }`}
                >
                  {m === "draft" ? "Save to Drafts" : "Send now"}
                </button>
              ))}
            </div>

            <label className="block space-y-1">
              <span className={label}>To</span>
              <input
                ref={firstField}
                id="compose-to"
                value={to}
                disabled={busy}
                onChange={(e) => setTo(e.target.value)}
                placeholder={mode === "draft" ? "optional for a draft" : "name@example.com"}
                className={input}
              />
            </label>
            <label className="block space-y-1">
              <span className={label}>Cc</span>
              <input
                id="compose-cc"
                value={cc}
                disabled={busy}
                onChange={(e) => setCc(e.target.value)}
                className={input}
              />
            </label>
            <label className="block space-y-1">
              <span className={label}>Subject</span>
              <input
                id="compose-subject"
                value={subject}
                disabled={busy}
                onChange={(e) => setSubject(e.target.value)}
                className={input}
              />
            </label>

            <div className="space-y-1">
              <span className={label}>Attach from this conversation</span>
              {files.length === 0 ? (
                <p className="text-[12px] text-zinc-500">No files in this conversation yet.</p>
              ) : (
                <div className="max-h-36 space-y-0.5 overflow-y-auto rounded-lg border border-white/[0.06] p-1">
                  {files.map((f, i) => (
                    <label
                      key={f}
                      className="flex cursor-pointer items-center gap-2 rounded-md px-1.5 py-1 hover:bg-white/[0.03]"
                    >
                      <input
                        id={`compose-file-${i}`}
                        type="checkbox"
                        disabled={busy}
                        checked={picked.has(f)}
                        onChange={(e) =>
                          setPicked((prev) => {
                            const next = new Set(prev);
                            if (e.target.checked) next.add(f);
                            else next.delete(f);
                            return next;
                          })
                        }
                        className="accent-accent"
                      />
                      <Paperclip size={11} className="shrink-0 text-zinc-500" aria-hidden="true" />
                      <span className="min-w-0 flex-1 truncate text-[13px] text-zinc-200">
                        {basename(f)}
                      </span>
                      <span className="max-w-[40%] truncate text-[11px] text-zinc-600">
                        {folderOf(f)}
                      </span>
                    </label>
                  ))}
                </div>
              )}
            </div>

            <p data-testid="compose-note" className="text-[12px] leading-relaxed text-zinc-500">
              {mode === "draft"
                ? "Goes to your mailbox's Drafts folder; nothing is sent. Open it in Outlook to review and send."
                : `Sends now from your email account${account ? ` (${account})` : ""}. This can't be undone.`}
            </p>
            {error && (
              <p role="alert" className="text-[12px] leading-relaxed text-tone-danger">
                {error}
              </p>
            )}

            <div className="flex justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={onClose}
                disabled={busy}
                className="rounded-lg border border-white/10 px-3 py-1.5 text-[12px] text-zinc-300 transition-colors hover:bg-white/[0.05]"
              >
                Cancel
              </button>
              <button
                type="button"
                data-testid="compose-submit"
                onClick={() => void submit()}
                disabled={!canSubmit}
                className="inline-flex items-center gap-1.5 rounded-lg border border-accent/25 bg-accent/[0.1] px-3 py-1.5 text-[12px] text-accent-soft transition-colors hover:bg-accent/[0.18] disabled:opacity-40"
              >
                {busy && <Loader2 size={12} className="animate-spin" />}
                {mode === "draft" ? "Save to Drafts" : "Send"}
              </button>
            </div>
          </div>
        )}
    </Modal>
  );
}
