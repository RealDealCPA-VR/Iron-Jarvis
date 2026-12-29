"use client";

/**
 * The talk key, OFFERED ONCE (next leaps 37-b, R4.9, D-37.2): one quiet line
 * above the message box, in the desktop app only, the first time the user
 * talks to Iron Jarvis (the chat's microphone) or opens Quick Ask, while the
 * talk key was never answered. It names what it costs (other programs no
 * longer get that key), suggests Ctrl+Alt+Space and offers another key in
 * Settings. Nothing is registered until "Turn on the talk key"; "No thanks"
 * holds no key. Shown once: remembered the moment it shows (lib/talkKey).
 *
 * ONE OFFER ON SCREEN AT A TIME, and room to read in Quick Ask's small
 * window (37-b review: e2e/quick-ask-window.spec.ts measured it): it waits,
 * unshown and not yet remembered, while the page listens (`hold`: the strip
 * is up) and while the demo model is the default (the demo's own "Connect a
 * model" offer is the one there), which is not known until Iron Jarvis first
 * answers (no flash of the offer before the demo strip arrives). Its sentence, its icon and its three
 * presses flow as one paragraph, so it takes as few lines as the width allows.
 */

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Mic } from "lucide-react";
import { useDaemon } from "@/lib/daemon";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { isDemoDefault } from "@/lib/onboarding";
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
  `Talk to Iron Jarvis from any program with ${TALK_KEY_SUGGESTED_LABEL}. ` +
  "While it is on, other programs no longer get that key.";
export const TALK_KEY_OFFER_YES = "Turn on the talk key";
export const TALK_KEY_OFFER_NO = "No thanks";
export const TALK_KEY_OFFER_OTHER = "Another key…";

type View =
  | { kind: "hidden" }
  | { kind: "offer" }
  | { kind: "saving" }
  | { kind: "done"; words: string }
  | { kind: "error"; words: string };

export function TalkKeyOffer({ trigger, hold = false }: { trigger: boolean; hold?: boolean }) {
  const [view, setView] = useState<View>({ kind: "hidden" });
  // One offer at a time: the demo's own offer, or the listening strip, first.
  // Inside the app's daemon provider, the demo is not known until /health
  // first answers: it waits for that too. (Outside it, nothing to wait for.)
  const { health, provided } = useDaemon();
  const epoch = useDaemonEpoch();
  const held = hold || (provided && (!health || isDemoDefault(health)));
  // A ref, not state: a re-render must not cancel the read it started.
  const askedRef = useRef(false);
  const readingRef = useRef(false);
  const savingRef = useRef(false);
  const dismissedRef = useRef(false);
  const liveRef = useRef(true);
  useEffect(() => {
    liveRef.current = true;
    return () => {
      liveRef.current = false;
      savingRef.current = false;
    };
  }, []);

  // Asked once per window once the read actually resolves (retrying on daemon
  // reconnect if an earlier cold-start read failed or returned null). Invoke
  // readTalkKey() synchronously inside the effect so the desktop bridge query
  // fires immediately on trigger without a microtask lag.
  useEffect(() => {
    if (!trigger || askedRef.current || readingRef.current || dismissedRef.current) return;
    readingRef.current = true;
    let pending: ReturnType<typeof readTalkKey>;
    try {
      pending = readTalkKey();
    } catch {
      readingRef.current = false;
      return;
    }
    void Promise.resolve(pending)
      .then((state) => {
        readingRef.current = false;
        if (!liveRef.current || dismissedRef.current) return;
        if (state !== null) {
          askedRef.current = true;
          if (talkKeyOfferDue(state)) setView({ kind: "offer" });
        }
      })
      .catch(() => {
        readingRef.current = false;
      });
  }, [trigger, epoch]);

  // Remembered the moment it really shows, never while it waits unshown.
  const shown = view.kind === "offer" && !held;
  useEffect(() => {
    if (shown) markTalkKeyOffered();
  }, [shown]);

  if (view.kind === "hidden") return null;
  if (view.kind === "offer" && held) return null;
  if (view.kind === "done" || view.kind === "error") {
    return (
      <div
        data-testid="talk-key-offer"
        role={view.kind === "error" ? "alert" : "status"}
        className="flex w-full min-w-0 flex-wrap items-center gap-x-2 gap-y-1 px-4 pt-2 text-[12px] text-zinc-400"
      >
        <Mic size={12} className="shrink-0" aria-hidden />
        <span className="min-w-0 flex-1">{view.words}</span>
        <button
          type="button"
          onClick={() => {
            dismissedRef.current = true;
            setView({ kind: "hidden" });
          }}
          className="rounded-full px-2 py-0.5 text-[12px] text-zinc-500 hover:bg-white/[0.05] hover:text-zinc-300"
        >
          Close
        </button>
      </div>
    );
  }
  return (
    <p data-testid="talk-key-offer" className="w-full min-w-0 px-4 pt-2 text-[12px] leading-4 text-zinc-400">
      <Mic size={12} className="mr-1.5 inline-block align-[-2px]" aria-hidden />
      {TALK_KEY_OFFER_LINE}{" "}
      <button
        type="button"
        data-testid="talk-key-offer-yes"
        disabled={view.kind === "saving"}
        onClick={async () => {
          if (savingRef.current || view.kind === "saving") return;
          savingRef.current = true;
          setView({ kind: "saving" });
          try {
            try {
              await saveTalkKey(TALK_KEY_SUGGESTED);
            } catch {
              if (!liveRef.current || dismissedRef.current) return;
              setView({ kind: "error", words: "The talk key could not be turned on. Try it in Settings." });
              return;
            }
            let state = null;
            try {
              state = await refreshTalkKey();
            } catch {
              state = null;
            }
            if (!liveRef.current || dismissedRef.current) return;
            setView({
              kind: "done",
              words: state
                ? talkKeyWords(state)
                : "Turned on: the desktop app picks it up within about 15 seconds.",
            });
          } finally {
            savingRef.current = false;
          }
        }}
        className="rounded-full px-1.5 text-[12px] font-medium leading-4 text-accent-soft hover:bg-white/[0.05] disabled:opacity-60"
      >
        {TALK_KEY_OFFER_YES}
      </button>{" "}
      <button
        type="button"
        data-testid="talk-key-offer-no"
        disabled={view.kind === "saving"}
        onClick={() => {
          dismissedRef.current = true;
          setView({ kind: "hidden" });
        }}
        className="rounded-full px-1.5 text-[12px] leading-4 text-zinc-500 hover:bg-white/[0.05] hover:text-zinc-300 disabled:opacity-60"
      >
        {TALK_KEY_OFFER_NO}
      </button>{" "}
      <Link
        href={TALK_KEY_SETTINGS_HREF}
        className="whitespace-nowrap rounded-full px-1.5 text-[12px] leading-4 text-zinc-500 hover:bg-white/[0.05] hover:text-zinc-300"
      >
        {TALK_KEY_OFFER_OTHER}
      </Link>
    </p>
  );
}
