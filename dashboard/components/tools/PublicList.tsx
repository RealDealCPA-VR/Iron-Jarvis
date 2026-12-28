"use client";

/**
 * Next leaps 45-b (idea 45; master plan R5.37): the public list of
 * extensions, searched from inside the Directory's own search box.
 *
 *   - `PublicSearchLine`: under the box once words are typed, the quiet press
 *     "Not here? Search all public extensions" and the sentence that says
 *     what is sent (only the words) and where, BEFORE anything is sent.
 *   - `PublicResults`: GET /mcp/public-search for the words last SENT (a
 *     press, or Enter in the box; never a key typed), one row per result:
 *     its name, what it does, hosted or on this PC, a key or a sign-in, and
 *     Add, which opens the paste door's own rows for it (`PresetAdd`).
 *
 * What a result says is the list's text (masked and fenced by the daemon);
 * it is shown as text, never as markup, and never reaches a model.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { Globe, Plus, Search, X } from "lucide-react";
import { ApiError, get } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { ErrorNote, LoaderInline } from "@/components/ui";
import { PresetAdd } from "@/components/tools/AddPack";
import {
  FROM_PUBLIC_LIST,
  HIDE_PUBLIC,
  MORE_RESULTS,
  PUBLIC_LIST_APP,
  PUBLIC_LIST_HOST,
  SEARCHING_PUBLIC,
  SEARCH_PUBLIC_LABEL,
  aboutLeftOutWords,
  accessWords,
  leftOutWords,
  nothingMatches,
  readAnswer,
  runsWords,
  searchPath,
  sendsWords,
  type PublicAnswer,
  type PublicResult,
} from "@/lib/publicListWords";

/** How long the page waits for the daemon's answer (its own search is
 *  bounded at 15 s, and may wait for one search before it). */
const SEARCH_WAIT_MS = 45_000;

function errorText(err: unknown): string {
  return err instanceof ApiError ? err.message : String(err);
}

/** The line under the Directory's search box: the press, and what it sends. */
export function PublicSearchLine({ onSearch, busy = false }: { onSearch: () => void; busy?: boolean }) {
  return (
    <div data-testid="public-search-line" className="flex flex-wrap items-baseline gap-x-2 gap-y-1 text-[12px]">
      <button
        type="button"
        data-testid="public-search-press"
        onClick={onSearch}
        disabled={busy}
        className="inline-flex items-center gap-1 font-medium text-accent-soft underline-offset-2 transition-colors hover:text-accent hover:underline disabled:opacity-60"
      >
        <Search size={12} aria-hidden="true" />
        {SEARCH_PUBLIC_LABEL}
      </button>
      <span data-testid="public-search-sends" className="min-w-0 text-zinc-500">
        {sendsWords(PUBLIC_LIST_HOST)}
      </span>
    </div>
  );
}

function ResultRow({ r, onAdded }: { r: PublicResult; onAdded: () => void }) {
  const [adding, setAdding] = useState(false);
  return (
    <li
      data-testid={`public-result-${r.add_name}`}
      data-runs={r.runs}
      className="min-w-0 rounded-xl border border-white/[0.06] bg-white/[0.015] px-3 py-2.5"
    >
      <div className="flex flex-wrap items-start justify-between gap-x-3 gap-y-1.5">
        <div className="min-w-0 flex-1">
          <h3 className="break-words text-sm font-semibold text-zinc-100">{r.name}</h3>
          <p className="mt-0.5 break-words text-[11px] text-zinc-500" data-testid={`public-runs-${r.add_name}`}>
            {r.runs === "hosted" ? <Globe size={11} className="mr-1 inline" aria-hidden="true" /> : null}
            {runsWords(r)}
            {r.runs === "this_pc" && r.program ? (
              <span className="ml-1 break-all font-mono text-zinc-600">{r.program}</span>
            ) : null}
          </p>
        </div>
        <button
          type="button"
          data-testid={`public-add-${r.add_name}`}
          aria-expanded={adding}
          onClick={() => setAdding((v) => !v)}
          className="btn-ghost shrink-0 px-2.5 py-1 text-[12px]"
        >
          {adding ? (
            <>
              <X size={13} aria-hidden="true" /> Cancel
            </>
          ) : (
            <>
              <Plus size={13} aria-hidden="true" /> Add
            </>
          )}
        </button>
      </div>
      {r.about ? (
        <p className="mt-1.5 break-words text-[12.5px] text-zinc-400" data-testid={`public-about-${r.add_name}`}>
          {r.about}
        </p>
      ) : r.about_left_out ? (
        <p className="mt-1.5 text-[12px] text-tone-warn" data-testid={`public-about-left-out-${r.add_name}`}>
          {aboutLeftOutWords(r.about_why)}
        </p>
      ) : null}
      <p className="mt-1 break-words text-[12px] text-zinc-300" data-testid={`public-access-${r.add_name}`}>
        {accessWords(r)}
      </p>
      {r.id && (
        <p className="mt-1 break-all font-mono text-[10.5px] text-zinc-600" title={r.version ? `Version ${r.version}` : undefined}>
          {r.id}
        </p>
      )}
      {adding && <PresetAdd text={r.add_text} app={PUBLIC_LIST_APP} onAdded={onAdded} />}
    </li>
  );
}

/** The results for the words last sent. `ask` changes on every press (the
 *  same words pressed again ask again: a search that failed is tried again). */
export function PublicResults({
  words,
  ask,
  onClose,
  onAdded,
}: {
  words: string;
  ask: number;
  onClose: () => void;
  onAdded: () => void;
}) {
  const [answer, setAnswer] = useState<PublicAnswer | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<"search" | "more" | null>(null);
  // One request per press: the press last sent, and the newest request (an
  // older answer arriving late is dropped). Not undone by an effect's
  // cleanup, so React running the effect twice in development (StrictMode)
  // still sends the words once.
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  const sent = useRef("");
  const newest = useRef(0);
  const busyRef = useRef<"search" | "more" | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const runSearch = useCallback((targetWords: string) => {
    const mine = ++newest.current;
    busyRef.current = "search";
    setBusy("search");
    setError(null);
    setAnswer(null);
    get<unknown>(searchPath(targetWords), { timeoutMs: SEARCH_WAIT_MS })
      .then((res) => {
        if (mountedRef.current && newest.current === mine) setAnswer(readAnswer(res));
      })
      .catch((err) => {
        if (mountedRef.current && newest.current === mine) setError(errorText(err));
      })
      .finally(() => {
        if (newest.current === mine) {
          busyRef.current = null;
          if (mountedRef.current) setBusy(null);
        }
      });
  }, []);

  useEffect(() => {
    const press = `${ask}\n${words}`;
    if (sent.current === press) return;
    sent.current = press;
    runSearch(words);
  }, [words, ask, runSearch]);

  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (error && !answer) runSearch(words);
  }, [epoch, error, answer, words, runSearch]);

  async function more() {
    if (!answer || !answer.next || busyRef.current !== null) return;
    // A new press while the next page is asked for wins (its answer is not
    // joined to the old one).
    const mine = newest.current;
    busyRef.current = "more";
    setBusy("more");
    setError(null);
    try {
      const shown = answer.results.map((r) => r.add_name);
      const next = readAnswer(await get<unknown>(searchPath(words, answer.next, shown), { timeoutMs: SEARCH_WAIT_MS }));
      if (!mountedRef.current || newest.current !== mine) return;
      // A result already shown (the same list entry, or the same name) is
      // not shown twice.
      const have = new Set([...shown, ...answer.results.map((r) => r.id).filter(Boolean)]);
      setAnswer({
        ...answer,
        results: [...answer.results, ...next.results.filter((r) => !have.has(r.add_name) && !have.has(r.id))],
        next: next.next,
        left_out: answer.left_out + next.left_out,
        left_out_withdrawn: answer.left_out_withdrawn + next.left_out_withdrawn,
      });
    } catch (err) {
      if (mountedRef.current && newest.current === mine) setError(errorText(err));
    } finally {
      if (newest.current === mine) {
        busyRef.current = null;
        if (mountedRef.current) setBusy(null);
      }
    }
  }

  const results = answer?.results ?? [];
  return (
    <section data-testid="public-results" aria-label={FROM_PUBLIC_LIST} className="min-w-0 space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-[12px] font-semibold uppercase tracking-[0.14em] text-zinc-300">
          {FROM_PUBLIC_LIST}
          {answer ? ` (${results.length})` : ""}
        </h2>
        <button
          type="button"
          data-testid="public-results-hide"
          onClick={onClose}
          className="text-[12px] font-medium text-zinc-500 transition-colors hover:text-zinc-300"
        >
          {HIDE_PUBLIC}
        </button>
      </div>
      {busy === "search" && (
        <p className="text-[12px] text-zinc-500" data-testid="public-searching">
          <LoaderInline label={SEARCHING_PUBLIC} />
        </p>
      )}
      {error && (
        <div className="flex flex-wrap items-center gap-2">
          <div className="min-w-0 flex-1">
            <ErrorNote>{error}</ErrorNote>
          </div>
          <button
            type="button"
            data-testid="public-retry"
            disabled={busy !== null}
            onClick={() => {
              if (busyRef.current !== null) return;
              if (answer) void more();
              else runSearch(words);
            }}
            className="btn-ghost shrink-0 px-2.5 py-1 text-[12px] disabled:opacity-50"
          >
            Retry
          </button>
        </div>
      )}
      {answer && results.length === 0 && (
        <p className="text-[12px] text-zinc-500" data-testid="public-nothing">
          {nothingMatches(answer.words || words)}
        </p>
      )}
      {results.length > 0 && (
        <ul className="grid grid-cols-[minmax(0,1fr)] gap-2.5 lg:grid-cols-2" data-testid="public-result-list">
          {results.map((r) => (
            <ResultRow key={`${r.id}:${r.add_name}`} r={r} onAdded={onAdded} />
          ))}
        </ul>
      )}
      {answer && answer.left_out > 0 && (
        <p className="text-[11px] text-zinc-500" data-testid="public-left-out">
          {leftOutWords(answer.left_out, answer.left_out_withdrawn)}
        </p>
      )}
      {answer?.next && (
        <button
          type="button"
          data-testid="public-more"
          onClick={() => void more()}
          disabled={busy !== null}
          className="btn-ghost px-3 py-1 text-[12px]"
        >
          {busy === "more" ? <LoaderInline label={SEARCHING_PUBLIC} /> : MORE_RESULTS}
        </button>
      )}
    </section>
  );
}
