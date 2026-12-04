"use client";

/**
 * THE CLICK-THROUGH under a coding reply (R4.31, phase 27-b).
 *
 * When the agent opened, clicked and typed its way through a page in its own
 * browser during the reply, the reply ends with ONE quiet line, "Checked in
 * the browser: 6 steps" (lib/replySteps). Pressing it opens the chat's own
 * pictures view at the first step; Left/Right (or the arrows) page through
 * the steps, each named "Step 3 of 6 · Clicked “Save”" with where the page
 * was and when. The words are Iron Jarvis's own, from the tool call; the
 * pictures are the ones the browser already made for the Browser pane. They
 * play as stills (no video is made).
 *
 * A step with no picture is counted and the daemon's sentence says why; a
 * branched copy keeps the count only (the pictures stay with the session
 * they were taken in), so it is a line, not a press. Nothing here draws per
 * streamed word: it is drawn under a SETTLED reply. At 390 px it is one line
 * that wraps; the pictures view fits the screen.
 */

import { useMemo, useState } from "react";
import { MousePointerClick } from "lucide-react";
import { MediaLightbox, type LightboxPicture } from "@/components/MediaLightbox";
import { pictureTime } from "@/lib/replyPictures";
import {
  STEPS_LABEL,
  STEPS_TITLE,
  decodeSteps,
  stepName,
  stepSrc,
  steppable,
  stepsHead,
} from "@/lib/replySteps";

const QUIET_BTN =
  "inline-flex min-h-7 max-w-full items-center gap-1.5 rounded-md px-1.5 text-left text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50";

export function ReplySteps({ raw, threadId, turnId }: { raw: unknown; threadId: string; turnId: string }) {
  const steps = useMemo(() => decodeSteps(raw), [raw]);
  const [zoom, setZoom] = useState<number | null>(null);
  if (!steps) return null;
  const shown = steppable(steps);
  const pictures: LightboxPicture[] = shown.map((s) => {
    const when = pictureTime(s.at);
    const where = [s.where, when].filter(Boolean).join(" · ");
    return {
      src: stepSrc(threadId, turnId, s),
      raw: "",
      name: stepName(s, steps.count),
      alt: where,
    };
  });
  const head = stepsHead(steps.count);

  return (
    <div data-testid="reply-steps" aria-label={STEPS_LABEL} className="mt-1.5 min-w-0 space-y-1">
      {pictures.length ? (
        <button
          type="button"
          data-testid="reply-steps-open"
          onClick={() => setZoom(0)}
          title={STEPS_TITLE}
          className={QUIET_BTN}
        >
          <MousePointerClick size={12} aria-hidden className="shrink-0" />
          <span className="min-w-0 break-words">{head}</span>
        </button>
      ) : (
        <p data-testid="reply-steps-head" className="flex min-w-0 items-center gap-1.5 px-1.5 text-[12px] text-zinc-400">
          <MousePointerClick size={12} aria-hidden className="shrink-0" />
          <span className="min-w-0 break-words">{head}</span>
        </p>
      )}
      {steps.note ? (
        <p data-testid="reply-steps-note" className="min-w-0 break-words px-1.5 text-[12px] text-zinc-500">
          {steps.note}
        </p>
      ) : null}
      {zoom !== null && pictures.length ? (
        <MediaLightbox pictures={pictures} index={zoom} onIndex={setZoom} onClose={() => setZoom(null)} />
      ) : null}
    </div>
  );
}
