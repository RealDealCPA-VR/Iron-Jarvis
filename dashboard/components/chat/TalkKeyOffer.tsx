"use client";

/**
 * The talk key, OFFERED ONCE (next leaps 37-b, R4.9, D-37.2): one quiet line
 * above the message box, in the desktop app only, the first time the user
 * talks to Iron Jarvis (the chat's microphone) or opens Quick Ask, while the
 * talk key was never answered. It names what it costs (other programs no
 * longer get that key), suggests Ctrl+Alt+Space and offers another key in
 * Settings. Nothing is registered until "Turn on the talk key"; "No thanks"
 * holds no key. Shown once: remembered the moment it shows (lib/talkKey).
 */

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Mic } from "lucide-react";
import {
  markTalkKeyOffered,
  readTalkKey,
  refreshTalkKey,
  saveTalkKey,
  TALK_KEY_SETTINGS_HREF,
  TALK_KEY_SUGGESTED,
  TALK_KEY_SUGGESTED_LABEL,
  talkKeyOfferDue,
  talkKeyWords,
} from "@/lib/talkKey";

export const TALK_KEY_OFFER_LINE =
  `Talk to Iron Jarvis from any program: press ${TALK_KEY_SUGGESTED_LABEL}, say what you want, and pause. ` +
  "While the talk key is on, other programs no longer get that key.";
export const TALK_KEY_OFFER_YES = "Turn on the talk key";
export const TALK_KEY_OFFER_NO = "No thanks";
export const TALK_KEY_OFFER_OTHER = "Another key…";

type View = { kind: "hidden" } | { kind: "offer" } | { kind: "saving" } | { kind: "done"; words: string };

export function TalkKeyOffer({ trigger }: { trigger: boolean }) {
  const [view, setView] = useState<View>({ kind: "hidden" });
  // A ref, not state: a re-render must not cancel the read it started.
  const askedRef = useRef(false);
  const liveRef = useRef(true);
  useEffect(() => {
    liveRef.current = true;
    return () => {
      liveRef.current = false;
    };
  }, []);

  // Asked once per window, the first time it is triggered.
  useEffect(() => {
    if (!trigger || askedRef.current) return;
    askedRef.current = true;
    void readTalkKey().then((state) => {
      if (!liveRef.current || !talkKeyOfferDue(state)) return;
      markTalkKeyOffered();
      setView({ kind: "offer" });
    });
  }, [trigger]);

  if (view.kind === "hidden") return null;
  if (view.kind === "done") {
    return (
      <div
        data-testid="talk-key-offer"
        role="status"
        className="flex w-full min-w-0 flex-wrap items-center gap-x-2 gap-y-1 px-4 pt-2 text-[12px] text-zinc-400"
      >
        <Mic size={12} className="shrink-0" aria-hidden />
        <span className="min-w-0 flex-1">{view.words}</span>
        <button
          type="button"
          onClick={() => setView({ kind: "hidden" })}
          className="rounded-full px-2 py-0.5 text-[12px] text-zinc-500 hover:bg-white/[0.05] hover:text-zinc-300"
        >
          Close
        </button>
      </div>
    );
  }
  return (
    <div
      data-testid="talk-key-offer"
      className="flex w-full min-w-0 flex-wrap items-center gap-x-2 gap-y-1 px-4 pt-2 text-[12px] text-zinc-400"
    >
      <Mic size={12} className="shrink-0" aria-hidden />
      <span className="min-w-0">{TALK_KEY_OFFER_LINE}</span>
      <button
        type="button"
        data-testid="talk-key-offer-yes"
        disabled={view.kind === "saving"}
        onClick={async () => {
          setView({ kind: "saving" });
          try {
            await saveTalkKey(TALK_KEY_SUGGESTED);
          } catch {
            setView({ kind: "done", words: "The talk key could not be turned on. Try it in Settings." });
            return;
          }
          const state = await refreshTalkKey();
          setView({
            kind: "done",
            words: state
              ? talkKeyWords(state)
              : "Turned on: the desktop app picks it up within about 15 seconds.",
          });
        }}
        className="rounded-full px-2 py-0.5 text-[12px] font-medium text-accent-soft hover:bg-white/[0.05] disabled:opacity-60"
      >
        {TALK_KEY_OFFER_YES}
      </button>
      <button
        type="button"
        data-testid="talk-key-offer-no"
        onClick={() => setView({ kind: "hidden" })}
        className="rounded-full px-2 py-0.5 text-[12px] text-zinc-500 hover:bg-white/[0.05] hover:text-zinc-300"
      >
        {TALK_KEY_OFFER_NO}
      </button>
      <Link
        href={TALK_KEY_SETTINGS_HREF}
        className="rounded-full px-2 py-0.5 text-[12px] text-zinc-500 hover:bg-white/[0.05] hover:text-zinc-300"
      >
        {TALK_KEY_OFFER_OTHER}
      </Link>
    </div>
  );
}
