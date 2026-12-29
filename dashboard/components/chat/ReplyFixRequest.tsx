"use client";

/**
 * COPY AS A FIX REQUEST under a chat reply (v1.656.0 — the owner's words: "It
 * would be helpful to have a copy as fix request at the end of each chat
 * interaction").
 *
 * ONE more 28px ghost icon button in the reply's action row (the classes of
 * `replyActions.ts`). A press reads `GET /chat/threads/{id}/fix-request?turn=…`
 * (the daemon's `agents/fix_request_reply`: what was asked, what the reply
 * said, which tools the reply was given, and what each call it made did —
 * from Iron Jarvis's own records, secrets masked) and copies its Markdown
 * through the app's own copy path (`copyPlain`: the desktop bridge first,
 * then the browser's clipboard). Then it SAYS what happened, in a status line
 * mounted WITH the button (a live region mounted with its words is often not
 * announced — the v1.352.0 bell lesson):
 *
 *  - "Copied a fix request for this reply." (plus a sentence when some of it
 *    is not recorded — the daemon's `complete: false`);
 *  - a Local only chat: the daemon's own ONE line, in the quiet tone, and
 *    NOTHING is copied (the user's own choice, never a fault; the warn tone
 *    only when Iron Jarvis could not tell whether the chat is Local only);
 *  - a copy that could not reach the clipboard is never reported as one (the
 *    DraftCard rule): the text is shown in a box to select by hand;
 *  - any other failure in words.
 *
 * Nothing is read until the press. A 404 whose detail is FastAPI's own "Not
 * Found" means an older Iron Jarvis without the route: the button hides
 * itself. The route's own 404s (a chat or a reply that is gone) are said in
 * their words instead.
 *
 * It renders a FRAGMENT: the button, the status line and the hand-copy box
 * are items of the action row itself. The status line takes no room until it
 * has words, and then sits on its own line at the END of the row (`order-last
 * basis-full`), so the row of buttons stays one row.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { Bug } from "lucide-react";
import { ApiError, get } from "@/lib/api";
import { REPLY_ACTION_BTN } from "@/components/chat/replyActions";

/** The button's name (its aria-label, and the first words of its title). */
export const REPLY_FIX_LABEL = "Copy as a fix request";

/** The button's title: what it copies, and to check it before pasting it. */
export const REPLY_FIX_TITLE =
  "Copy as a fix request: a report of this reply for the coding agent that fixes Iron Jarvis (what you asked, " +
  "what it replied, the tools it was given and what each one did). Check it before you paste it anywhere: it " +
  "holds your question, file paths and errors from your work (secrets are masked).";

/** What the status line says after a copy. */
export const REPLY_FIX_COPIED = "Copied a fix request for this reply.";

/** Added when the report says some of the reply was not recorded. */
export const REPLY_FIX_PARTLY = "Some of it was not recorded; the report says what.";

/** The sentence when the clipboard could not be reached. */
export const REPLY_FIX_UNAVAILABLE =
  "Your clipboard could not be reached, so nothing was copied. Select the report below and copy it.";

/** The route the button reads — one reply of one saved chat. */
export function replyFixRequestPath(threadId: string, turnId: string): string {
  return `/chat/threads/${encodeURIComponent(threadId)}/fix-request?turn=${encodeURIComponent(turnId)}`;
}

type Report = { text: string; complete: boolean; localOnly: boolean };

function decode(raw: unknown): Report | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  if (typeof r.text !== "string") return null;
  const left = r.local_only_left_out;
  return {
    text: r.text,
    complete: r.complete !== false,
    // Any count above none: the chat was left out as Local only work.
    localOnly: typeof left === "number" && Number.isFinite(left) && left > 0,
  };
}

/** What the status line says once the report is copied. */
export function copiedSaid(report: { complete: boolean }): string {
  return report.complete ? REPLY_FIX_COPIED : `${REPLY_FIX_COPIED} ${REPLY_FIX_PARTLY}`;
}

/** An older Iron Jarvis has no such route: FastAPI's own 404 ("Not Found"). */
function olderIronJarvis(err: unknown): boolean {
  return err instanceof ApiError && err.status === 404 && err.message.trim() === "Not Found";
}

type Said = { tone: "quiet" | "warn"; text: string } | null;

export function ReplyFixRequest({ threadId, turnId }: { threadId: string; turnId: string }) {
  const entityKey = `${threadId}\0${turnId}`;
  const [hidden, setHidden] = useState(false);
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);
  const [fallback, setFallback] = useState<string | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevEntityRef = useRef(entityKey);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevEntityRef.current === entityKey) return;
    prevEntityRef.current = entityKey;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(false);
    setSaid(null);
    setFallback(null);
  }, [entityKey]);

  const press = useCallback(async () => {
    if (busyRef.current) return;
    busyRef.current = true;
    const gen = genRef.current;
    setBusy(true);
    setSaid(null);
    setFallback(null);
    try {
      const report = decode(await get<unknown>(replyFixRequestPath(threadId, turnId)));
      if (!mountedRef.current || genRef.current !== gen) return;
      if (!report) {
        setSaid({ tone: "warn", text: "Iron Jarvis answered with something that is not a report." });
        return;
      }
      if (report.localOnly) {
        // R0.2: a Local only chat's words never leave it — the daemon's own
        // one line, and nothing is copied. Quiet: the user's own choice.
        // Warn only when Iron Jarvis could not tell (complete: false).
        setSaid({ tone: report.complete ? "quiet" : "warn", text: report.text });
        return;
      }
      // The app's own copy path (the desktop bridge first, then the browser),
      // loaded on the press so this button adds nothing to the chat page.
      const { copyPlain } = await import("@/components/settings/MaintenanceTools");
      if (!mountedRef.current || genRef.current !== gen) return;
      const outcome = await copyPlain(report.text);
      if (!mountedRef.current || genRef.current !== gen) return;
      if (outcome === "copied") {
        setSaid({ tone: "quiet", text: copiedSaid(report) });
      } else {
        setFallback(report.text);
        setSaid({ tone: "warn", text: REPLY_FIX_UNAVAILABLE });
      }
    } catch (err) {
      if (!mountedRef.current || genRef.current !== gen) return;
      if (olderIronJarvis(err)) {
        setHidden(true);
        return;
      }
      const words = err instanceof Error ? err.message : String(err);
      setSaid({ tone: "warn", text: `The fix request could not be made: ${words}` });
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }, [threadId, turnId]);

  if (hidden) return null;
  return (
    <>
      <button
        type="button"
        data-testid="reply-fix-request"
        onClick={() => void press()}
        disabled={busy}
        aria-busy={busy || undefined}
        title={REPLY_FIX_TITLE}
        aria-label={REPLY_FIX_LABEL}
        className={REPLY_ACTION_BTN}
      >
        <Bug size={12} aria-hidden />
      </button>
      <span
        role="status"
        aria-live="polite"
        data-testid="reply-fix-request-status"
        className={
          said
            ? `order-last basis-full px-1.5 pt-0.5 text-[12px] ${said.tone === "warn" ? "text-tone-warn" : "text-zinc-500"}`
            : ""
        }
      >
        {said?.text ?? ""}
      </span>
      {fallback !== null ? (
        <textarea
          data-testid="reply-fix-request-text"
          readOnly
          value={fallback}
          aria-label="The fix request"
          className="field order-last mt-1 h-40 basis-full font-mono text-[11px]"
          onFocus={(e) => e.currentTarget.select()}
        />
      ) : null}
    </>
  );
}

export default ReplyFixRequest;
