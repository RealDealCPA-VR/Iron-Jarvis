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

import { useCallback, useState } from "react";
import { Loader2, Sparkles } from "lucide-react";
import { ApiError } from "@/lib/api";
import { REPLY_ACTION_BTN } from "@/components/chat/replyActions";
import { captureSkillFromTurn } from "@/lib/v1806Client";

export const SAVE_AS_SKILL_LABEL = "Save as skill";
export const SAVE_AS_SKILL_TITLE = "Save this reply's steps as a reusable skill";

type Said = { tone: "ok" | "warn"; text: string } | null;

export function SaveAsSkillButton({
  threadId,
  turnId,
}: {
  threadId: string;
  turnId?: string;
}) {
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);

  const handleSave = useCallback(async () => {
    if (busy || !threadId) return;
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
          text: name ? `Saved skill “${name}”.` : "Saved skill.",
        });
      } else {
        setSaid({
          tone: "ok",
          text: name
            ? `Saved skill draft “${name}”. Review it on Improvements.`
            : "Saved skill draft. Review it on Improvements.",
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
      setBusy(false);
    }
  }, [busy, threadId, turnId]);

  return (
    <>
      <button
        type="button"
        data-testid="reply-save-as-skill"
        onClick={() => void handleSave()}
        disabled={busy}
        aria-busy={busy || undefined}
        title={SAVE_AS_SKILL_TITLE}
        aria-label={SAVE_AS_SKILL_LABEL}
        className={REPLY_ACTION_BTN}
      >
        {busy ? (
          <Loader2 size={12} className="animate-spin" aria-hidden />
        ) : (
          <Sparkles size={12} aria-hidden />
        )}
      </button>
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
        {said?.text ?? ""}
      </span>
    </>
  );
}

export default SaveAsSkillButton;
