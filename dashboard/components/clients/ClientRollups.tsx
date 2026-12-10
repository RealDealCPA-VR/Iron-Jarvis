"use client";

/**
 * BY MONTH AND BY YEAR (next leaps 04-d, R5.3): on a client's page, a line per
 * month and per year, counted from the record (lib/rollups.ts holds the words
 * and the decoder; the daemon's `workmap/rollups.py` counts). A line with
 * decisions opens (a native disclosure, so a phone and a keyboard both reach
 * it) to list them. Nothing to press besides; the owner's screen only.
 *
 * At 390 px each line wraps inside the page's own width (no row is wider than
 * its text); the two lists stack.
 */

import { BY_MONTH, BY_YEAR, periodName, periodWords, type RollupLine, type Rollups } from "@/lib/rollups";

function Line({ line, testId }: { line: RollupLine; testId: string }) {
  const head = (
    <>
      <span className="text-zinc-200">{periodName(line.key)}</span>
      <span className="text-zinc-500">{` · ${periodWords(line)}`}</span>
    </>
  );
  if (line.decided.length === 0) {
    return (
      <li data-testid={testId} className="min-w-0 text-[13px] [overflow-wrap:anywhere]">
        {head}
      </li>
    );
  }
  return (
    <li data-testid={testId} className="min-w-0 text-[13px] [overflow-wrap:anywhere]">
      <details>
        <summary className="cursor-pointer rounded-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60">
          {head}
        </summary>
        <ul className="mt-1 space-y-0.5 pl-4" data-testid={`${testId}-decided`}>
          {line.decided.map((d, i) => (
            <li key={`${d.entryId}|${i}`} className="text-[12px] text-zinc-400">
              {d.text}
            </li>
          ))}
        </ul>
      </details>
    </li>
  );
}

export function ClientRollups({ rollups }: { rollups: Rollups }) {
  if (rollups.unreadable || (rollups.months.length === 0 && rollups.years.length === 0)) {
    return (
      <p
        data-testid="client-rollups-words"
        role={rollups.unreadable ? "alert" : undefined}
        className="py-1 text-[13px] text-zinc-500"
      >
        {rollups.words}
      </p>
    );
  }
  return (
    <div className="mt-2 grid min-w-0 gap-4 md:grid-cols-2">
      {rollups.months.length > 0 ? (
        <div className="min-w-0" data-testid="client-rollups-months">
          <h3 className="text-[12px] text-zinc-500">{BY_MONTH}</h3>
          <ul className="mt-1 space-y-1">
            {rollups.months.map((l) => (
              <Line key={l.key} line={l} testId={`client-rollup-${l.key}`} />
            ))}
          </ul>
        </div>
      ) : null}
      {rollups.years.length > 0 ? (
        <div className="min-w-0" data-testid="client-rollups-years">
          <h3 className="text-[12px] text-zinc-500">{BY_YEAR}</h3>
          <ul className="mt-1 space-y-1">
            {rollups.years.map((l) => (
              <Line key={l.key} line={l} testId={`client-rollup-${l.key}`} />
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

export default ClientRollups;
