"use client";

/**
 * THE ONE-TAP MODEL SUGGESTION (calm UI redesign S9, AUDIT §4.6 / Q7).
 *
 * First run has no setup screen. While replies are the scripted demo and this
 * PC already has a real model (a signed-in Claude Code or Codex, a local
 * server, a pasted key), the composer offers it in one line:
 *
 *     Use Claude Code for answers · one tap
 *
 * It is a SUGGESTION, never a silent pick (Q7, the never-auto-switch rule):
 * nothing changes until the press, which goes through the same one explicit
 * door the wizard and the empty state use (POST /onboarding/use-model). When
 * there is more than one candidate, the others are one press away in the
 * model menu ("Other…"), because cloud versus local is the user's call.
 */

import { useEffect, useRef, useState } from "react";
import { Sparkles } from "lucide-react";
import { useDaemon } from "@/lib/daemon";
import { chooseForAnswers, isDemoDefault } from "@/lib/onboarding";
// v1.445.0 (ease-of-use review item 2): only what the one press can choose.
// `answerCandidates` alone also lists a saved web sign-in (a Browser vault
// row such as "claude"), which the press answers 409 for ("Use claude for
// answers" was a dead button on a fresh install with a saved web login).
import { pressableCandidates } from "@/lib/demoExit";

export function ModelSuggestChip({ onOther }: { onOther?: () => void }) {
  const { health, refresh } = useDaemon();
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const demo = isDemoDefault(health);
  const candidates = demo ? pressableCandidates(health) : [];
  const topProvider = candidates[0]?.provider ?? "";
  const lastProviderRef = useRef(topProvider);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (!topProvider) {
      // Leaving demo mode (topProvider -> "") happens during a successful
      // chooseForAnswers(..., refresh) call; never cancel the in-flight press
      // or drop its confirmation note when the candidate list empties.
      if (!busyRef.current) setError("");
      return;
    }
    if (lastProviderRef.current === topProvider) return;
    const hadPrev = lastProviderRef.current !== "";
    lastProviderRef.current = topProvider;
    if (!hadPrev) return;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(false);
    setError("");
  }, [topProvider]);

  if (note) {
    return (
      <span role="status" data-testid="model-suggest-done" className="text-[12px] text-tone-success">
        {note}
      </span>
    );
  }
  if (!demo) return null;
  if (candidates.length === 0) return null;
  const top = candidates[0];

  async function press() {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    const gen = genRef.current;
    setBusy(true);
    setError("");
    try {
      const res = await chooseForAnswers(top.provider, refresh);
      if (!mountedRef.current || genRef.current !== gen) return;
      setNote(res.promoted ? `Done — ${top.label} now answers.` : res.reason || "Nothing changed.");
    } catch (err) {
      if (!mountedRef.current || genRef.current !== gen) return;
      setError((err as { message?: string })?.message || "Couldn't switch — try the model menu.");
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  return (
    <span data-testid="model-suggest" className="inline-flex flex-wrap items-center gap-1.5 text-[12px]">
      <button
        type="button"
        onClick={() => void press()}
        disabled={busy}
        title={top.where ? `Your words ${top.where}.` : undefined}
        className="inline-flex items-center gap-1 rounded-full border border-accent/30 bg-accent/[0.06] px-2.5 py-0.5 text-accent-soft hover:bg-accent/[0.12] disabled:opacity-50"
      >
        <Sparkles size={11} aria-hidden /> Use {top.label} for answers
      </button>
      <span className="text-zinc-500">one tap</span>
      {candidates.length > 1 && onOther && (
        <button type="button" onClick={onOther} className="text-zinc-500 underline-offset-2 hover:text-zinc-300 hover:underline">
          Other…
        </button>
      )}
      {error && (
        <span role="alert" className="text-tone-danger">
          {error}
        </span>
      )}
    </span>
  );
}
