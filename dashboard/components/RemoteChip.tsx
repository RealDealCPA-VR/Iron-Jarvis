"use client";

/**
 * REMOTE: the coding composers' switch beside the model name (lib/remoteAsks):
 * Chat › Code and Build › Code, each in the session's box, on its waiting
 * card's row and in the new-session box. The plain chat has none (v1.765.0).
 *
 * On: an ask for your OK also goes to your destinations and can be answered
 * there. Off (the default): asks wait in Iron Jarvis only. With no
 * destination set up, a press opens Settings › Notifications to add one.
 * Every chip on the page reads the same one setting, and a press tells the
 * others (`REMOTE_CHANGED_EVENT`); a window coming back into focus reads it
 * again (a change made in Settings or in chat).
 */

import { useCallback, useEffect, useState } from "react";
import { RadioTower } from "lucide-react";
import {
  REMOTE_FAILED,
  REMOTE_LABEL,
  REMOTE_SETUP_HREF,
  readRemote,
  remoteNav,
  remotePress,
  remoteTitle,
  saveRemote,
  type RemoteState,
} from "@/lib/remoteAsks";

export const REMOTE_CHANGED_EVENT = "ij:remote-asks-changed";

const CHIP =
  "inline-flex h-7 items-center gap-1.5 rounded-lg px-2 text-[12px] transition-colors hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50";

export function RemoteChip({ testId = "remote-chip" }: { testId?: string }) {
  const [state, setState] = useState<RemoteState | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");

  const refresh = useCallback(async () => {
    try {
      setState(await readRemote());
    } catch {
      // Unreadable: the chip keeps what it last knew (null = "reading").
    }
  }, []);

  useEffect(() => {
    void refresh();
    const again = () => void refresh();
    window.addEventListener("focus", again);
    window.addEventListener(REMOTE_CHANGED_EVENT, again);
    return () => {
      window.removeEventListener("focus", again);
      window.removeEventListener(REMOTE_CHANGED_EVENT, again);
    };
  }, [refresh]);

  async function press() {
    const what = remotePress(state);
    if (what === "wait" || !state) return;
    if (what === "setup") {
      remoteNav.go(REMOTE_SETUP_HREF);
      return;
    }
    setBusy(true);
    setProblem("");
    try {
      await saveRemote(!state.on);
      setState({ ...state, on: !state.on });
      window.dispatchEvent(new Event(REMOTE_CHANGED_EVENT));
    } catch {
      setProblem(REMOTE_FAILED);
    } finally {
      setBusy(false);
    }
  }

  const on = !!state?.on && !!state.destinations.length;
  const title = problem || remoteTitle(state);
  return (
    <button
      type="button"
      data-testid={testId}
      data-state={state ? (state.destinations.length ? (on ? "on" : "off") : "setup") : "reading"}
      aria-pressed={state && state.destinations.length ? on : undefined}
      aria-label={state && !state.destinations.length ? `${REMOTE_LABEL}: set up a destination` : REMOTE_LABEL}
      title={title}
      disabled={busy || !state}
      onClick={() => void press()}
      className={`${CHIP} ${problem ? "text-tone-warn" : on ? "text-accent" : "text-zinc-400 hover:text-zinc-100"}`}
    >
      <RadioTower size={13} aria-hidden="true" />
      <span>{REMOTE_LABEL}</span>
      {on ? <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-accent" /> : null}
    </button>
  );
}
