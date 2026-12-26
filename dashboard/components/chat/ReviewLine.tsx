"use client";

/**
 * 17-b (build-out plan R3.22, idea 17): ONE quiet line under the first chat
 * reply after last night's review rang its bell row:
 *
 *   "3 suggestions from last night. Open Improvements"
 *
 * The preference line's family (components/chat/PreferenceSuggestion): the
 * same 11px type, the same accent, no modal, no focus taken. The daemon
 * claimed it once for this reply (both lanes' `review_line`); it is stored on
 * the message, so a reopened chat shows it again, and no other reply ever
 * gets it. Every word is built here from the count (lib/reviewLine); the link
 * opens Improvements, where the suggestions wait.
 */

import { useEffect } from "react";
import Link from "next/link";
import { Lightbulb } from "lucide-react";
import { onPhoneDoor } from "@/lib/phoneDoor";
import {
  REVIEW_LINE_LINK,
  noteNightSeen,
  reviewLineWords,
  type ReviewLine as ReviewLineMark,
} from "@/lib/reviewLine";

export function ReviewLine({ line }: { line: ReviewLineMark | null }) {
  const night = line?.night ?? "";
  // "Reading either clears both": a line on screen is the night's bell row
  // read too (lib/reviewLine; the bell counts it as seen in every window).
  useEffect(() => {
    if (night) noteNightSeen(night);
  }, [night]);
  if (!line) return null;
  const phone = onPhoneDoor();
  return (
    <div
      data-testid="review-line"
      className="mt-1 flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[11px] text-zinc-500"
    >
      <Lightbulb size={10} aria-hidden="true" className="shrink-0 text-accent-soft" />
      <span data-testid="review-line-words">{reviewLineWords(line.made)}.</span>
      {phone ? (
        <span data-testid="review-line-pc-only" className="text-zinc-400">
          Open this on your PC.
        </span>
      ) : (
        <Link
          href={line.href}
          data-testid="review-line-open"
          className="text-accent-soft underline-offset-2 hover:underline focus-visible:outline focus-visible:outline-1 focus-visible:outline-accent"
        >
          {REVIEW_LINE_LINK}
        </Link>
      )}
    </div>
  );
}
