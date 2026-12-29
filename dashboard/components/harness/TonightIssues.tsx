"use client";

/**
 * Tonight's GITHUB ISSUES (next leaps 26-c, master plan R3.11).
 *
 * Two quiet pieces under the Tonight header, nothing new in the sidebar:
 *
 * - OFFERS — an issue labelled jarvis by someone other than the signed-in
 *   user (D-26.2): "Labelled by sam: queue it?" with the issue's number and
 *   title (plain text), one main press (Queue it) and a quiet Not now. Only
 *   shown while there are some.
 * - THE SWITCHES — folded under "GitHub": per folder, "Queue issues labelled
 *   jarvis" and (26-d, R4.34) "Answer review comments overnight", each off
 *   until the user turns it on; a folder whose issues switch is on says which
 *   repository and, when a read failed, why. A refusal is said under its
 *   folder.
 *
 * At 390 px each row wraps; nothing pans sideways.
 */

import { useEffect, useRef, useState } from "react";
import { CircleDot, ExternalLink } from "lucide-react";
import {
  COMMENTS_SWITCH_HINT,
  COMMENTS_SWITCH_WORDS,
  ISSUE_SWITCH_HINT,
  ISSUE_SWITCH_WORDS,
  answerIssueOffer,
  offerWords,
  setCommentsSwitch,
  setIssueSwitch,
  switchFolders,
  type IssueOffer,
  type IssuesPart,
} from "@/lib/nightIssues";

const QUIET_BUTTON =
  "inline-flex min-h-7 items-center gap-1 rounded-lg px-2 py-1 text-xs text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-40";

function folderLabel(path: string): string {
  const parts = path.split(/[\\/]+/).filter(Boolean);
  return parts[parts.length - 1] ?? path;
}

function errorWords(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function OfferRow({ offer, onAnswered }: { offer: IssueOffer; onAnswered: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevOfferIdRef = useRef(offer.id);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevOfferIdRef.current === offer.id) return;
    prevOfferIdRef.current = offer.id;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(false);
    setError("");
  }, [offer.id]);

  async function answer(queue: boolean) {
    if (busyRef.current) return;
    busyRef.current = true;
    const gen = genRef.current;
    setBusy(true);
    setError("");
    try {
      await answerIssueOffer(offer.id, queue);
      if (!mountedRef.current || genRef.current !== gen) return;
      onAnswered();
    } catch (e) {
      if (!mountedRef.current || genRef.current !== gen) return;
      setError(errorWords(e));
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  return (
    <li
      data-testid={`tonight-offer-${offer.number}`}
      className="space-y-1 rounded-[10px] border border-white/[0.08] bg-white/[0.02] px-3 py-2"
    >
      <p className="break-words text-[13px] text-zinc-200">{offerWords(offer)}</p>
      <p className="break-words text-[12px] text-zinc-500">
        #{offer.number} {offer.title} · {folderLabel(offer.folder)}
        {offer.url ? (
          <>
            {" "}
            <a href={offer.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-0.5 hover:text-zinc-300">
              On GitHub <ExternalLink size={11} aria-hidden />
            </a>
          </>
        ) : null}
      </p>
      {error ? (
        <p role="alert" className="text-[12px] text-tone-danger">
          {error}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-testid={`tonight-offer-queue-${offer.number}`}
          disabled={busy}
          onClick={() => void answer(true)}
          className="inline-flex min-h-8 items-center rounded-full bg-accent/15 px-3 py-1 text-[12px] font-medium text-accent transition-colors hover:bg-accent/25 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-50"
        >
          Queue it
        </button>
        <button
          type="button"
          data-testid={`tonight-offer-not-now-${offer.number}`}
          disabled={busy}
          onClick={() => void answer(false)}
          className={QUIET_BUTTON}
        >
          Not now
        </button>
      </div>
    </li>
  );
}

/** One folder's switch: a press posts the opposite of what it shows. */
function Switch({
  on,
  label,
  testId,
  disabled,
  onPress,
}: {
  on: boolean;
  label: string;
  testId: string;
  disabled: boolean;
  onPress: () => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      data-testid={testId}
      disabled={disabled}
      onClick={onPress}
      className={`relative mt-0.5 h-[18px] w-8 shrink-0 rounded-full border transition-colors disabled:opacity-60 ${
        on ? "border-accent/40 bg-accent/30" : "border-white/10 bg-white/[0.05]"
      }`}
    >
      <span
        className={`absolute top-1/2 h-3 w-3 -translate-y-1/2 rounded-full transition-all ${
          on ? "left-[0.95rem] bg-accent" : "left-[3px] bg-zinc-400"
        }`}
      />
    </button>
  );
}

export function TonightIssues({
  part,
  folders,
  onChanged,
}: {
  part: IssuesPart;
  /** The folders the user's coding sessions use (each may get a switch). */
  folders: readonly string[];
  onChanged: () => void;
}) {
  const [busyFolders, setBusyFolders] = useState<Set<string>>(() => new Set());
  const busyFoldersRef = useRef<Set<string>>(new Set());
  const mountedRef = useRef(true);
  const [error, setError] = useState<{ folder: string; words: string } | null>(null);
  const rows = switchFolders(part, folders);
  const anyOn = rows.some((r) => r.on || r.comments);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  async function press(folder: string, on: boolean, which: "issues" | "comments" = "issues") {
    if (busyFoldersRef.current.has(folder)) return;
    busyFoldersRef.current.add(folder);
    setBusyFolders(new Set(busyFoldersRef.current));
    setError((cur) => (cur?.folder === folder ? null : cur));
    try {
      if (which === "comments") await setCommentsSwitch(folder, on);
      else await setIssueSwitch(folder, on);
      if (!mountedRef.current) return;
      onChanged();
    } catch (e) {
      if (!mountedRef.current) return;
      setError({ folder, words: errorWords(e) });
    } finally {
      busyFoldersRef.current.delete(folder);
      if (mountedRef.current) setBusyFolders(new Set(busyFoldersRef.current));
    }
  }

  return (
    <div className="space-y-2" data-testid="tonight-issues">
      {part.offers.length ? (
        <ul className="space-y-2" data-testid="tonight-offers">
          {part.offers.map((o) => (
            <OfferRow key={o.id} offer={o} onAnswered={onChanged} />
          ))}
        </ul>
      ) : null}
      {rows.length ? (
        <details className="px-2 text-[12px] text-zinc-400" data-testid="tonight-issue-switches" open={anyOn || undefined}>
          <summary className="flex cursor-pointer select-none items-center gap-1.5 text-zinc-500 hover:text-zinc-300">
            <CircleDot size={12} aria-hidden /> GitHub
          </summary>
          <p className="mt-1 break-words text-zinc-500">{ISSUE_SWITCH_HINT}</p>
          <p className="mt-1 break-words text-zinc-500">{COMMENTS_SWITCH_HINT}</p>
          <ul className="mt-2 space-y-2">
            {rows.map((r) => (
              <li key={r.folder} className="space-y-1.5" data-testid="tonight-issue-folder" data-folder={r.folder}>
                <div className="flex items-start gap-3">
                  <Switch
                    on={r.on}
                    label={`${ISSUE_SWITCH_WORDS} in ${folderLabel(r.folder)}`}
                    testId={`tonight-issue-switch-${folderLabel(r.folder)}`}
                    disabled={busyFolders.has(r.folder)}
                    onPress={() => void press(r.folder, !r.on)}
                  />
                  <span className="min-w-0">
                    <span className="block break-words text-[13px] text-zinc-200">
                      {ISSUE_SWITCH_WORDS} · {folderLabel(r.folder)}
                    </span>
                    {r.on && r.repo ? <span className="block break-words text-zinc-500">{r.repo}</span> : null}
                    {r.on && r.problem ? (
                      <span role="status" className="block break-words text-tone-warn">
                        {r.problem}
                      </span>
                    ) : null}
                  </span>
                </div>
                <div className="flex items-start gap-3">
                  <Switch
                    on={r.comments}
                    label={`${COMMENTS_SWITCH_WORDS} in ${folderLabel(r.folder)}`}
                    testId={`tonight-comments-switch-${folderLabel(r.folder)}`}
                    disabled={busyFolders.has(r.folder)}
                    onPress={() => void press(r.folder, !r.comments, "comments")}
                  />
                  <span className="block min-w-0 break-words text-[13px] text-zinc-200">
                    {COMMENTS_SWITCH_WORDS} · {folderLabel(r.folder)}
                  </span>
                </div>
                {error?.folder === r.folder ? (
                  <p role="alert" className="break-words pl-11 text-tone-danger">
                    {error.words}
                  </p>
                ) : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}
