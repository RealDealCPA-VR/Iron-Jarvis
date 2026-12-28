"use client";

/**
 * WHERE THINGS STAND (next leaps 04-c; build-out plan R3.37, idea 04): on a
 * client's page, each of its folders holding earlier work, as a new chat's
 * card there reads it: the last work, every open item, and Continue. On a
 * Project's Activity, the open items of its folder (`itemsOnly`, no
 * Continue: a chat in a project is told the project's own activity).
 * lib/whereThingsStand holds the words and the decoders; the daemon's
 * `workmap/standing.py` decides what is listed.
 *
 * - The owner's screen only. Read once when the page opens, never polled.
 * - Continue (a quiet press per folder, G4) opens 03-a's new-chat door for
 *   that folder and asks the new chat to press its own card's Continue
 *   (`lib/pickUp.askContinueIn`): CONTINUE_SENTENCE, written in code, and
 *   nothing else (D-04.1). The ask carries what this row showed (the last
 *   work's id and its open items' ids): the new chat sends only when its own
 *   card shows that same work, and says so when it does not.
 * - A folder that could not be read says so in the daemon's words; so does a
 *   list that could not be read. Never "nothing here".
 * - At 390 px each folder is one column; long names and lines wrap.
 */

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { LoadFailedLine } from "@/components/LoadFailedLine";
import { get } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { failureOf, type FailureLike } from "@/lib/loadFailed";
import { askContinueIn, dayWords, outcomeWords, plainPress, showMoreWords } from "@/lib/pickUp";
import {
  PROJECT_OPEN_FAILED_THING,
  PROJECT_OPEN_HEADING,
  STAND_CONTINUE,
  STAND_CONTINUE_TITLE,
  STAND_ITEMS_SHOWN,
  STAND_NOTHING,
  STAND_STILL_OPEN,
  decodeProjectOpenItems,
  moreFoldersWords,
  projectOpenItemsPath,
  type StandingFolder,
  type StandingItem,
  type WhereThingsStand,
} from "@/lib/whereThingsStand";

const QUIET_LINK =
  "rounded-sm text-zinc-300 underline decoration-white/20 underline-offset-2 transition-colors hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60";
const QUIET_PRESS =
  "shrink-0 rounded-md px-1.5 py-0.5 text-[12px] text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60";

function Origin({ title, link }: { title: string; link: string }) {
  return link ? (
    <Link href={link} className={QUIET_LINK}>
      {title}
    </Link>
  ) : (
    <span className="text-zinc-300">{title}</span>
  );
}

function Items({ items, folder }: { items: StandingItem[]; folder: string }) {
  const [all, setAll] = useState(false);
  if (items.length === 0) return null;
  const shown = all ? items : items.slice(0, STAND_ITEMS_SHOWN);
  const more = showMoreWords(items.length - shown.length);
  return (
    <div className="min-w-0" data-testid="stand-open">
      <p className="text-zinc-500">{STAND_STILL_OPEN}</p>
      <ul className="min-w-0 space-y-0.5">
        {shown.map((i) => (
          <li key={i.id} data-testid={`stand-item-${i.id}`} className="min-w-0 pl-2 [overflow-wrap:anywhere]">
            <span className="text-zinc-200">{i.text}</span>
            <span className="text-zinc-500">{" · from "}</span>
            <Origin title={i.title} link={i.link} />
          </li>
        ))}
      </ul>
      {more ? (
        <button
          type="button"
          data-testid="stand-open-more"
          aria-label={`${more}: ${folder}`}
          onClick={() => setAll(true)}
          className={`${QUIET_PRESS} ml-1 text-zinc-500`}
        >
          {more}
        </button>
      ) : null}
    </div>
  );
}

function FolderRow({ f, canContinue }: { f: StandingFolder; canContinue: boolean }) {
  const day = f.last ? dayWords(f.last.at) : "";
  const ended = f.last ? outcomeWords(f.last.outcome) : "";
  const showContinue = canContinue && !f.unreadable && Boolean(f.door) && Boolean(f.last);
  return (
    <li
      data-testid="stand-folder"
      data-unreadable={f.unreadable ? "true" : undefined}
      className="min-w-0 space-y-1 py-2 text-[13px] leading-relaxed"
    >
      <div className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1">
        <p className="min-w-0 flex-1 text-zinc-100 [overflow-wrap:anywhere]" title={f.folder}>
          {f.label}
        </p>
        {showContinue ? (
          <Link
            href={f.door}
            data-testid="stand-continue"
            title={STAND_CONTINUE_TITLE}
            aria-label={`${STAND_CONTINUE}: ${f.label}`}
            onClick={(e) => {
              // The new chat sends only when its card shows this same work
              // (lib/pickUp.askMatches); a press that opens another tab leaves
              // no ask in this window.
              if (f.last && plainPress(e)) askContinueIn(f.folder, { last: f.last.id, open: f.open.map((i) => i.id) });
            }}
            className={`${QUIET_PRESS} bg-white/[0.06]`}
          >
            {STAND_CONTINUE}
          </Link>
        ) : null}
      </div>
      {f.unreadable ? (
        <p data-testid="stand-folder-unreadable" role="status" className="text-[12px] text-zinc-500">
          {f.words}
        </p>
      ) : null}
      {f.last ? (
        <p data-testid="stand-last" className="min-w-0 text-[12px] text-zinc-400 [overflow-wrap:anywhere]">
          {day ? `Last time (${day}): ` : "Last time: "}
          <Origin title={f.last.title} link={f.last.link} />
          {ended ? <span className="text-zinc-500">{` (${ended})`}</span> : null}
        </p>
      ) : null}
      <div className="text-[12px]">
        <Items items={f.open} folder={f.label} />
      </div>
    </li>
  );
}

/** The section's body: the folders, or what stands in their place. */
export function WhereThingsStandList({
  stand,
  canContinue = true,
  itemsOnly = false,
}: {
  stand: WhereThingsStand;
  /** A client's page: Continue per folder. A Project: none. */
  canContinue?: boolean;
  /** A Project's Activity: only folders with open items (or a failed read). */
  itemsOnly?: boolean;
}) {
  if (stand.unreadable) {
    return (
      <p data-testid="stand-unreadable" role="status" className="py-1 text-[13px] text-zinc-500">
        {stand.words}
      </p>
    );
  }
  const folders = itemsOnly ? stand.folders.filter((f) => f.unreadable || f.open.length > 0) : stand.folders;
  const more = moreFoldersWords(stand.more);
  if (folders.length === 0) {
    if (itemsOnly) return null;
    return (
      <p data-testid="stand-nothing" className="py-1 text-[13px] text-zinc-500">
        {stand.words || STAND_NOTHING}
        {more ? ` (${more})` : ""}
      </p>
    );
  }
  return (
    <>
      <ul className="mt-1 max-w-3xl divide-y divide-white/5" data-testid="stand-folders">
        {folders.map((f) => (
          <FolderRow key={f.folder} f={f} canContinue={canContinue} />
        ))}
      </ul>
      {more ? (
        <p data-testid="stand-more" className="pt-1 text-[12px] text-zinc-500">
          {more}
        </p>
      ) : null}
    </>
  );
}

type ProjectRead =
  | { state: "reading" }
  | { state: "failed"; error: FailureLike }
  | { state: "ready"; stand: WhereThingsStand | null };

/** A Project's Activity: the open items of its folder (`GET
 *  /projects/{id}/open-items`), read once when it is shown. Nothing at all
 *  when nothing is open there, for a project with no folder, or for an Iron
 *  Jarvis without that read (a 404). */
export function ProjectOpenItems({ projectId }: { projectId: string }) {
  const epoch = useDaemonEpoch();
  const [read, setRead] = useState<ProjectRead>({ state: "reading" });
  const [nonce, setNonce] = useState(0);
  const readStateRef = useRef(read.state);
  readStateRef.current = read.state;
  const seenEpochRef = useRef(epoch);

  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (readStateRef.current === "failed") setNonce((n) => n + 1);
  }, [epoch]);

  useEffect(() => {
    let live = true;
    setRead({ state: "reading" });
    Promise.resolve()
      .then(() => get<unknown>(projectOpenItemsPath(projectId)))
      .then((raw) => {
        if (!live) return;
        const got = decodeProjectOpenItems(raw);
        // A project with no folder has nothing here; a project that could not
        // be read (no folder known) still says so.
        setRead({ state: "ready", stand: got.folder || got.stand?.unreadable ? got.stand : null });
      })
      .catch((e: unknown) => {
        if (!live) return;
        const error = failureOf(e);
        setRead(error.status === 404 ? { state: "ready", stand: null } : { state: "failed", error });
      });
    return () => {
      live = false;
    };
  }, [projectId, nonce]);

  if (read.state === "reading") return null;
  if (read.state === "ready") {
    // Shown only when there is something to see (G3): an open item, or a
    // read that failed.
    const s = read.stand;
    if (!s || !(s.unreadable || s.folders.some((f) => f.unreadable || f.open.length > 0))) return null;
  }
  return (
    <section
      data-testid="project-open-items"
      aria-label={PROJECT_OPEN_HEADING}
      className="rounded-xl border border-white/[0.06] bg-white/[0.02] px-3 py-2"
    >
      <h3 className="text-[13px] font-medium text-zinc-200">{PROJECT_OPEN_HEADING}</h3>
      {read.state === "failed" ? (
        <LoadFailedLine
          thing={PROJECT_OPEN_FAILED_THING}
          error={read.error}
          onRetry={() => setNonce((n) => n + 1)}
          className="py-1 text-[13px] text-zinc-500"
          testId="project-open-items-failed"
        />
      ) : read.stand ? (
        <WhereThingsStandList stand={read.stand} canContinue={false} itemsOnly />
      ) : null}
    </section>
  );
}

export default WhereThingsStandList;
