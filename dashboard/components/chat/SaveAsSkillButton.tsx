"use client";

/**
 * Quiet "Save as skill" action button inside the existing assistant reply
 * action row (`data-testid="reply-actions"`, v1.806.0).
 *
 * Follows `ReplyFixRequest.tsx` exactly: ONE 28px ghost icon button with zero
 * extra height or chrome on idle replies, calling `POST /skills/capture-from-turn`
 * and reporting either the captured skill name or the daemon's honest refusal
 * in the mounted `role="status"` live region (`order-last basis-full`).
 */

import { useCallback, useRef, useState } from "react";
import Link from "next/link";
import { Loader2, Sparkles } from "lucide-react";
import { ApiError } from "@/lib/api";
import { onPhoneDoor } from "@/lib/phoneDoor";
import { REPLY_ACTION_BTN } from "@/components/chat/replyActions";
import { captureSkillFromTurn } from "@/lib/v1806Client";

export const SAVE_AS_SKILL_LABEL = "Save as skill";
export const SAVE_AS_SKILL_TITLE = "Save this reply's steps as a reusable skill";

type Said =
  | { tone: "ok"; text: string; linkHref?: string; linkLabel?: string; suffix?: string }
  | { tone: "warn"; text: string }
  | null;

export function SaveAsSkillButton({
  threadId,
  turnId,
  hasToolSteps = true,
  hoverClass,
}: {
  threadId: string;
  turnId?: string;
  /** Plain-text replies with no tool steps keep the button subtly dimmed. */
  hasToolSteps?: boolean;
  /** Optional hover visibility class (e.g. inside HarnessMessageRow's inline row). */
  hoverClass?: string;
}) {
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [said, setSaid] = useState<Said>(null);
  const phone = onPhoneDoor();

  const handleSave = useCallback(async () => {
    if (busyRef.current || busy || !threadId) return;
    busyRef.current = true;
    setBusy(true);
    setSaid(null);
    try {
      const res = await captureSkillFromTurn({
        thread_id: threadId,
        turn_id: turnId || undefined,
      });
      const name = (res?.skill_name || "").trim();
      if (res?.saved_directly) {
        setSaid({
          tone: "ok",
          text: name ? `Saved skill “${name}”. View it on ` : "Saved skill. View it on ",
          linkHref: "/skills",
          linkLabel: "Skills",
          suffix: ".",
        });
      } else {
        setSaid({
          tone: "ok",
          text: name
            ? `Saved skill draft “${name}”. Review it on `
            : "Saved skill draft. Review it on ",
          linkHref: "/improvements",
          linkLabel: "Improvements",
          suffix: ".",
        });
      }
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? err.message
          : err instanceof Error && err.message
            ? err.message
            : "Could not save this turn as a skill.";
      setSaid({ tone: "warn", text: msg });
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }, [busy, threadId, turnId]);

  const dimClass = !hasToolSteps ? "opacity-45 hover:opacity-100 focus-visible:opacity-100" : "";
  const cls = [REPLY_ACTION_BTN, dimClass].filter(Boolean).join(" ");
  const hoverWrapClass = hoverClass
    ? busy || said
      ? "inline-flex items-center opacity-100"
      : `inline-flex items-center opacity-0 transition-opacity focus-within:opacity-100 ${hoverClass} [@media(hover:none)]:opacity-100`
    : "";

  const button = (
    <button
      type="button"
      data-testid="reply-save-as-skill"
      data-has-tools={hasToolSteps ? "true" : "false"}
      onClick={() => void handleSave()}
      disabled={busy}
      aria-busy={busy || undefined}
      title={SAVE_AS_SKILL_TITLE}
      aria-label={SAVE_AS_SKILL_LABEL}
      className={cls}
    >
      {busy ? (
        <Loader2 size={12} className="animate-spin" aria-hidden />
      ) : (
        <Sparkles size={12} aria-hidden />
      )}
    </button>
  );

  return (
    <>
      {hoverClass ? (
        <span data-testid="reply-save-as-skill-wrap" className={hoverWrapClass}>
          {button}
        </span>
      ) : (
        button
      )}
      <span
        role="status"
        aria-live="polite"
        data-testid="reply-save-as-skill-status"
        className={
          said
            ? `order-last basis-full px-1.5 pt-0.5 text-[12px] ${
                said.tone === "warn" ? "text-tone-warn" : "text-tone-success"
              }`
            : ""
        }
      >
        {said ? (
          said.tone === "ok" && said.linkHref && said.linkLabel ? (
            <>
              {said.text}
              {phone ? (
                <span>{said.linkLabel} (on your PC)</span>
              ) : (
                <Link
                  href={said.linkHref}
                  data-testid="reply-save-as-skill-link"
                  className="text-accent-soft underline-offset-2 hover:underline"
                >
                  {said.linkLabel}
                </Link>
              )}
              {said.suffix ?? ""}
            </>
          ) : (
            said.text
          )
        ) : (
          ""
        )}
      </span>
    </>
  );
}

export default SaveAsSkillButton;
