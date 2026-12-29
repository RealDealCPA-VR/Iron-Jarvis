"use client";

/**
 * 22-c (R4.10): one line of Iron Jarvis's watch of the session's pull request
 * (lib/buildCodeCi): "Checks failed on this session's pull request (#7):
 * CI / test. Codex is fixing them (round 1 of 3); a reviewer checks the fix
 * before anything is pushed." The newest failed-checks line, while no reply
 * runs, offers **Fix it** (the failure sent as the user's own message) and,
 * the first time only, the card that asks whether Iron Jarvis may fix them by
 * itself from now on.
 *
 * Drawn once per line (the line arrives whole).
 */

import { memo, useEffect, useRef, useState } from "react";
import { GitPullRequest } from "lucide-react";
import { Button } from "@/components/ui";
import {
  CI_ASK,
  CI_ASK_DETAIL,
  CI_FIX_IT,
  CI_FIX_IT_TITLE,
  CI_NO,
  CI_YES,
  type CiActions,
  type CiMark,
} from "@/lib/buildCodeCi";

function AskCard({ actions, askKey = "" }: { actions: CiActions; askKey?: string }) {
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState("");
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevAskKeyRef = useRef(askKey);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevAskKeyRef.current === askKey) return;
    prevAskKeyRef.current = askKey;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(false);
    setSaid("");
  }, [askKey]);

  const answer = async (yes: boolean) => {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    const gen = genRef.current;
    setBusy(true);
    setSaid("");
    try {
      const problem = await actions.onAnswer(yes);
      if (!mountedRef.current || genRef.current !== gen) return;
      if (problem) setSaid(problem);
    } catch (e) {
      if (!mountedRef.current || genRef.current !== gen) return;
      setSaid(e instanceof Error && e.message ? e.message : "Iron Jarvis could not keep that answer.");
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  };
  return (
    <div
      data-testid="code-ci-card"
      role="group"
      aria-label="Iron Jarvis asks"
      className="grid min-w-0 gap-2 rounded-xl bg-white/[0.03] p-3 shadow-[0_0_0_0.5px_rgb(var(--accent-rgb)/0.5)]"
    >
      <p className="min-w-0 break-words text-[13px] text-zinc-200">{CI_ASK}</p>
      <p className="min-w-0 break-words text-[12px] text-zinc-400">{CI_ASK_DETAIL}</p>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="primary" size="sm" data-testid="code-ci-yes" disabled={busy} onClick={() => void answer(true)}>
          {CI_YES}
        </Button>
        <button
          type="button"
          data-testid="code-ci-no"
          disabled={busy}
          onClick={() => void answer(false)}
          className="inline-flex h-7 items-center rounded-lg px-2 text-[13px] text-zinc-300 transition-colors hover:bg-white/[0.06] disabled:opacity-50"
        >
          {CI_NO}
        </button>
      </div>
      {said ? (
        <p data-testid="code-ci-refused" role="alert" className="text-[12px] text-tone-warn">
          {said}
        </p>
      ) : null}
    </div>
  );
}

export const CiLine = memo(function CiLine({
  text,
  mark,
  live,
  actions,
}: {
  text: string;
  mark: CiMark;
  /** This is the newest watch line with an offer, and no reply runs. */
  live: boolean;
  actions?: CiActions | null;
}) {
  const offer = live && actions && mark.offer ? actions : null;
  return (
    <div data-testid="code-ci" data-kind={mark.kind} className="grid gap-2 text-[12px] text-zinc-500">
      <p className="flex min-w-0 items-start gap-2">
        <GitPullRequest size={13} aria-hidden="true" className="mt-0.5 shrink-0" />
        <span data-testid="code-ci-line" className="min-w-0 break-words">
          {text}
        </span>
      </p>
      {offer ? (
        <button
          type="button"
          data-testid="code-ci-fix-it"
          title={CI_FIX_IT_TITLE}
          onClick={() => offer.onFixIt(mark.offer)}
          className="ml-5 inline-flex h-7 w-fit items-center rounded-lg px-2 text-[12px] text-zinc-300 transition-colors hover:bg-white/[0.06]"
        >
          {CI_FIX_IT}
        </button>
      ) : null}
      {offer && mark.ask && offer.unset ? <AskCard actions={offer} askKey={mark.offer} /> : null}
    </div>
  );
});

export default CiLine;
