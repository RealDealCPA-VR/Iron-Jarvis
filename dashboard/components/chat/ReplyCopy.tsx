"use client";

/**
 * Shared quiet Copy reply button (extracted in Phase 3, v1.791.0 from
 * components/buildCode/CodeConversation.tsx so both Build › Code and
 * Chat › Code share one copy path and feedback wording).
 */

import { useEffect, useRef, useState } from "react";
import { Check, Copy } from "lucide-react";
import { REPLY_ACTION_BTN } from "@/components/chat/replyActions";

/** v1.439.0: the copy icon's own name (its tooltip and accessible name). */
export const COPY_REPLY_LABEL = "Copy reply";
/** v1.439.0: said for a moment after the reply went to the clipboard. */
export const COPIED_WORDS = "Copied";
/** v1.439.0: said when nothing could take the text. */
export const COPY_FAILED_WORDS = "Couldn't copy";
/** v1.439.0: how long "Copied" stays. */
export const COPIED_MS = 1500;

export function ReplyCopy({
  getText,
  testIdPrefix = "code-reply",
  inline = false,
  hoverClass = "group-hover/reply:opacity-100",
}: {
  getText: () => string;
  /** Test-id prefix ("code-reply" | "harness-reply"). */
  testIdPrefix?: string;
  /** Inline mode sits inside ReplyLine beside Branch from here. */
  inline?: boolean;
  /** Group-hover utility that reveals the button on hover. */
  hoverClass?: string;
}) {
  const [said, setSaid] = useState<"" | "copied" | "failed">("");
  const timer = useRef<number | null>(null);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (timer.current !== null) {
        window.clearTimeout(timer.current);
        timer.current = null;
      }
    };
  }, []);
  const copy = async () => {
    let outcome: "copied" | "unavailable" = "unavailable";
    try {
      const { copyPlain } = await import("@/components/settings/MaintenanceTools");
      outcome = await copyPlain(getText());
    } catch {
      outcome = "unavailable";
    }
    if (!mountedRef.current) return;
    setSaid(outcome === "copied" ? "copied" : "failed");
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      timer.current = null;
      if (mountedRef.current) setSaid("");
    }, COPIED_MS);
  };
  const fade = said
    ? ""
    : `opacity-0 transition-opacity focus-within:opacity-100 ${hoverClass} [@media(hover:none)]:opacity-100`;
  return (
    <div
      data-testid={`${testIdPrefix}-actions`}
      className={
        inline
          ? `inline-flex items-center gap-1 text-zinc-500 ${fade}`
          : `-ml-1.5 mt-1 flex items-center gap-1 text-zinc-500 ${fade}`
      }
    >
      <button
        type="button"
        data-testid={`${testIdPrefix}-copy`}
        title={COPY_REPLY_LABEL}
        aria-label={COPY_REPLY_LABEL}
        onClick={() => void copy()}
        className={REPLY_ACTION_BTN}
      >
        {said === "copied" ? <Check size={13} className="text-tone-success" /> : <Copy size={13} />}
      </button>
      <span role="status" data-testid={`${testIdPrefix}-copied`} className="text-[11px] text-zinc-500">
        {said === "copied" ? COPIED_WORDS : said === "failed" ? COPY_FAILED_WORDS : ""}
      </span>
    </div>
  );
}
