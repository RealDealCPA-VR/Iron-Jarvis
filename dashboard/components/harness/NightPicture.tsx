"use client";

/**
 * A NIGHT TASK'S PICTURE on its Last night row (R5.18, phase 27-c; the
 * daemon's `harness/evidence_tools.after_night_task`).
 *
 * When a night task's work changed a screen file and its folder names its
 * page, Iron Jarvis started that page from the task's copy of the folder when
 * the task ended (inside its sealed room for a sealed task), took the after
 * picture itself and stopped the page. The row shows that picture — one
 * thumbnail (the full width on a phone, at most 320 px on a wide screen) with
 * its address and time; a press opens it full screen (the chat's own
 * lightbox). It is kept with the task's coding session, so it loads from
 * that session's reply (`pictureSrc`). No picture: the daemon's own sentence
 * says why. Nothing is drawn per streamed word, and nothing here starts
 * anything.
 */

import { useState } from "react";
import { MediaLightbox, type LightboxPicture } from "@/components/MediaLightbox";
import type { NightPicture as Picture } from "@/lib/nightShift";
import { GONE_WORDS, NIGHT_PICTURE_LABEL, pictureSrc, pictureTime } from "@/lib/replyPictures";

export function NightPicture({ rowId, picture, note }: { rowId: string; picture: Picture | null; note: string }) {
  const [open, setOpen] = useState(false);
  const [gone, setGone] = useState(false);
  if (!picture) {
    return note ? (
      <p data-testid={`last-night-picture-note-${rowId}`} className="break-words text-[12px] text-zinc-500">
        {note}
      </p>
    ) : null;
  }
  const where = picture.item.where || "the page";
  const shot: LightboxPicture = {
    src: pictureSrc(picture.threadId, picture.turn, picture.item),
    raw: "",
    name: `${NIGHT_PICTURE_LABEL} · ${where}`,
    alt: `${NIGHT_PICTURE_LABEL}: ${where}`,
  };
  const time = pictureTime(picture.item.at);
  return (
    <div data-testid={`last-night-picture-${rowId}`} className="min-w-0 max-w-full sm:max-w-[320px]">
      {gone ? (
        <p className="rounded-md border border-white/[0.08] px-2 py-3 text-[12px] text-zinc-500">{GONE_WORDS}</p>
      ) : (
        <button
          type="button"
          data-testid={`last-night-picture-open-${rowId}`}
          onClick={() => setOpen(true)}
          title="Open the picture"
          className="block w-full cursor-zoom-in overflow-hidden rounded-md border border-white/[0.08] bg-black/20 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
        >
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={shot.src} alt={shot.alt} loading="lazy" className="block h-auto w-full" onError={() => setGone(true)} />
        </button>
      )}
      <p className="mt-0.5 min-w-0 truncate text-[11px] text-zinc-500">
        <span className="text-zinc-300">{NIGHT_PICTURE_LABEL}</span>
        {` · ${where}`}
        {time ? ` · ${time}` : ""}
      </p>
      {open && !gone ? (
        <MediaLightbox pictures={[shot]} index={0} onIndex={() => undefined} onClose={() => setOpen(false)} />
      ) : null}
    </div>
  );
}
