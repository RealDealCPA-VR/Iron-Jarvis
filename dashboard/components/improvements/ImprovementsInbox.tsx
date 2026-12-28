"use client";

/**
 * The Improvements page's list (v1.495.0, vision plan leap 5, Phase 1): every
 * suggestion Iron Jarvis is waiting on the user to accept or decline, from
 * every place that keeps one, grouped by what it is.
 *
 * It decides nothing by itself. Each item carries its own Accept and Decline
 * (the address the suggestion's own screen presses, lib/improvements.ts
 * checks it is one of those), so an answer given here is exactly the answer
 * given there, with the same refusals in the same words. When that route
 * answers with a note of its own (a habit saved while team notes are off),
 * the note is what the page says.
 *
 * Reads: once when shown, when the window is looked at again, after an
 * answer or a refusal that means the suggestion changed, and when Iron
 * Jarvis says a new suggestion was made. Never on a clock.
 *
 * 17-a (the night review): at the top, the ONE-TIME OFFER while the owner has
 * not answered it (nothing runs until yes; the answer is the setting itself,
 * through PUT /settings), and last night's line only when it made something
 * that still waits or was skipped for a reason only the owner can change. A
 * suggestion the review made says why, under its title.
 *
 * 19-b: an offer to run a repeated task by itself has a quiet Rehearse
 * beside Accept: it runs 06-a's rehearsal of the schedule once, changing
 * nothing and making no schedule, and the report shows on the card (no
 * Keep it: Accept makes the schedule).
 *
 * 18-a (results): a second part under the waiting ones, "Results of changes
 * you accepted", from the same read (`results` on GET /improvements): each
 * accepted change's before and after in the daemon's own words.
 *
 * 18-b: a result that may be making things worse has Undo this change (the
 * main button; a working habit's asks twice) and Keep it, each its own
 * route; what the route did is said in the page's note, then the list is
 * read again. Nothing undoes itself.
 *
 * 21-a: a fix to Iron Jarvis itself shows its evidence, Fix it tonight
 * (blocked in this version, its one sentence shown before any press), Not
 * now, a quiet "Copy the report" that reads the item's own masked report
 * only when pressed, and a link to the setting that changes why it waits.
 *
 * 20-c: a thing you asked for, kept as a note for the next version, waits at
 * the foot ("Asked for, not in Iron Jarvis yet", a quiet group in no count)
 * with "Copy for the makers" (reads the note's own text only when pressed;
 * nothing is sent) and, with a source folder named, "Build it tonight".
 *
 * 03-d: the third No in a row to one kind of suggestion noticed in your work
 * carries "Stop suggesting this kind?" (the reject route's `ask_stop`): it
 * shows ONCE, in the place of the card whose No was pressed (at the top of
 * the page when its group shows no more cards), takes the focus, is read out
 * by the note's status line, and stays until answered (another card's answer
 * leaves it be), with Stop suggesting this kind (that kind's own stop route)
 * and Keep suggesting (presses nothing). Under the
 * list, "Kinds you stopped" lists each kind whose switch is off, with a quiet
 * Suggest again (that kind's own route; Undo in Settings).
 */

import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { Lightbulb } from "lucide-react";
import { get, post, put } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { diffLines } from "@/lib/diff";
import { failureOf, type FailureLike } from "@/lib/loadFailed";
import { useEvents } from "@/lib/useEvents";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { Empty } from "@/components/ui";
import { RehearsalReport, decodeRehearsal, type RehearsalView } from "@/components/RehearsalReport";
import { AskStopLine } from "@/components/improvements/AskStopLine";
import { choosePaneNext } from "@/lib/paneNext";
import {
  CUT_NOTE,
  IMPROVEMENTS_PATH,
  FIXED_SEEN_PATH,
  IMPROVEMENT_EVENT_TYPES,
  NIGHT_OFFER_NO,
  MAKERS_HIDE,
  MAKERS_NOT_SHOWN,
  MAKERS_SHOW,
  NIGHT_OFFER_OFF,
  NIGHT_OFFER_ON,
  NIGHT_OFFER_TITLE,
  NIGHT_OFFER_YES,
  NIGHT_REVIEW_PATH,
  NIGHT_REVIEW_SETTING,
  NOTHING_WAITING,
  NOTHING_WAITING_TITLE,
  OFFER_ONLY_NOTE,
  RESULTS_NOTE,
  RESULTS_TITLE,
  STOPPED_KINDS_TITLE,
  TAKEN_OFF,
  acceptedWords,
  answerNote,
  askStopOf,
  decodeInbox,
  doorNav,
  isKeptNote,
  makersNote,
  missingExtensions,
  noticeDoor,
  reportCopy,
  reportOpenUrl,
  reportPreview,
  selfFixReport,
  selfFixReportText,
  selfFixReview,
  waitsForNothing,
  resultAnswerWords,
  decodeNightReview,
  groupsToShow,
  nightOfferWords,
  offerRehearsalId,
  acceptAfterRehearsal,
  rehearsalLetsAccept,
  offerRehearse,
  nightWhy,
  waitingWords,
  type AskStop,
  type ChangeResult,
  type ImprovementAction,
  type ImprovementDetail,
  type ImprovementItem,
  type ImprovementsInbox as Inbox,
  type NightOffer,
  type NightReview,
  type StoppedKind,
} from "@/lib/improvements";

/** A focus read is skipped when the list was read this recently. */
export const FOCUS_REREAD_MS = 5000;
/** Several events in a burst are one read. */
export const EVENT_REREAD_MS = 800;
/** A two-press button goes back to one press after this long. */
export const ARMED_MS = 4000;
/** The second press of a two-press button counts only after this long, so a
 *  double click never passes for two presses. */
export const SECOND_PRESS_AFTER_MS = 400;
export const PRESS_AGAIN = "Press again to confirm";
export const DID_NOT_WORK = "That did not work. Try again.";

function DetailBody({ detail }: { detail: ImprovementDetail }) {
  const rows = useMemo(() => {
    if (detail.mode !== "diff") return null;
    const lines = diffLines(detail.before ? detail.before.split("\n") : [], detail.after.split("\n"));
    return lines.filter((l, i, all) => !(i === all.length - 1 && l.kind === "same" && !l.text));
  }, [detail]);
  return (
    <>
      <pre
        data-testid="improvement-detail-body"
        data-mode={detail.mode}
        className="max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-white/[0.03] px-3 py-2 text-[12px] leading-relaxed text-zinc-300"
      >
        {rows
          ? rows.map((l, i) => (
              <div
                key={i}
                className={
                  l.kind === "added"
                    ? "text-tone-success"
                    : l.kind === "removed"
                      ? "text-tone-danger line-through"
                      : "text-zinc-500"
                }
              >
                {l.kind === "added" ? "+ " : l.kind === "removed" ? "- " : "  "}
                {l.text}
              </div>
            ))
          : detail.after}
      </pre>
      {detail.cut ? <p className="pt-1 text-[12px] text-zinc-500">{CUT_NOTE}</p> : null}
    </>
  );
}

/** The whole text, folded: it is only drawn once opened. */
function Detail({ detail }: { detail: ImprovementDetail }) {
  const [open, setOpen] = useState(false);
  return (
    <details
      data-testid="improvement-detail"
      className="text-[12px] text-zinc-400"
      onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open)}
    >
      <summary className="cursor-pointer select-none py-0.5 hover:text-zinc-200">
        {detail.mode === "diff" ? "See the change" : "Read it"}
        {detail.label ? `: ${detail.label}` : ""}
      </summary>
      {open ? <DetailBody detail={detail} /> : null}
    </details>
  );
}

const ACCEPT_CLASS = "btn-accent text-xs";
const DECLINE_CLASS =
  "rounded-md px-2 py-1 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:opacity-40";

/** One decision. A `confirm` one takes two presses, and a double click is
 *  one press. */
function PressButton({
  action,
  testId,
  className,
  busy,
  onPress,
}: {
  action: ImprovementAction;
  testId: string;
  className: string;
  busy: boolean;
  onPress: () => void;
}) {
  const [armed, setArmed] = useState(false);
  const armedAt = useRef(0);
  useEffect(() => {
    if (!armed) return;
    const t = setTimeout(() => setArmed(false), ARMED_MS);
    return () => clearTimeout(t);
  }, [armed]);
  return (
    <button
      type="button"
      data-testid={testId}
      data-armed={armed ? "true" : "false"}
      disabled={busy || !!action.blocked}
      title={action.blocked || action.note || undefined}
      onClick={() => {
        if (action.confirm && !armed) {
          armedAt.current = Date.now();
          setArmed(true);
          return;
        }
        if (action.confirm && Date.now() - armedAt.current < SECOND_PRESS_AFTER_MS) return;
        setArmed(false);
        onPress();
      }}
      className={className}
    >
      {armed ? PRESS_AGAIN : action.label}
    </button>
  );
}

/** Next leaps 21-a: "Copy the report" on a fix to Iron Jarvis itself. Reads
 *  the item's own masked report (a GET) only when pressed, and copies it;
 *  nothing is sent and nothing changes. */
function CopySelfFixReportButton({ path, label, busy }: { path: string; label: string; busy: boolean }) {
  const [state, setState] = useState<"" | "reading" | "yes" | "no">("");
  async function copy() {
    setState("reading");
    try {
      const report = selfFixReportText(await get<unknown>(path));
      if (!report) throw new Error("no report");
      await navigator.clipboard.writeText(report);
      setState("yes");
    } catch {
      setState("no");
    }
  }
  return (
    <button
      type="button"
      data-testid="improvement-self-fix-copy"
      disabled={busy || state === "reading"}
      onClick={() => void copy()}
      className={DECLINE_CLASS}
    >
      {state === "yes" ? "Copied" : state === "no" ? "Could not copy" : label}
    </button>
  );
}

/** Next leaps 20-c: the note for the makers on a kept note for the next
 *  version. H-28: shown before it is copied. "Show the note" reads the note's
 *  own text (a GET: the request, its count and the lookup's own words) only
 *  when pressed and shows it; only then is "Copy for the makers" offered, and
 *  it copies exactly the text shown (held here, never read again); nothing is
 *  sent and nothing changes. A refusal says the daemon's one sentence. */
function CopyMakersNoteButton({ path, label, busy }: { path: string; label: string; busy: boolean }) {
  const [state, setState] = useState<"" | "reading" | "shown" | "refused">("");
  const [shown, setShown] = useState("");
  const [copied, setCopied] = useState<"" | "yes" | "no">("");
  const [said, setSaid] = useState("");
  async function show() {
    if (state === "shown") {
      setState("");
      setShown("");
      setCopied("");
      return;
    }
    setState("reading");
    setSaid("");
    setCopied("");
    try {
      const note = selfFixReportText(await get<unknown>(path));
      if (!note) throw new Error("no note");
      setShown(note);
      setState("shown");
    } catch (e) {
      setShown("");
      setState("refused");
      const words = e instanceof Error && "status" in e ? String(e.message || "").slice(0, 300) : "";
      setSaid(words);
    }
  }
  async function copy() {
    try {
      await navigator.clipboard.writeText(shown);
      setCopied("yes");
    } catch {
      setCopied("no");
    }
  }
  const open = state === "shown" && !!shown;
  return (
    <>
      <button
        type="button"
        data-testid="improvement-makers-show"
        aria-expanded={open}
        disabled={busy || state === "reading"}
        onClick={() => void show()}
        className={DECLINE_CLASS}
      >
        {open ? MAKERS_HIDE : state === "refused" ? MAKERS_NOT_SHOWN : MAKERS_SHOW}
      </button>
      {open ? (
        <button
          type="button"
          data-testid="improvement-makers-copy"
          disabled={busy}
          onClick={() => void copy()}
          className={DECLINE_CLASS}
        >
          {copied === "yes" ? "Copied" : copied === "no" ? "Could not copy" : label}
        </button>
      ) : null}
      {open ? (
        <pre
          data-testid="improvement-makers-preview"
          className="max-h-60 w-full overflow-auto whitespace-pre-wrap rounded-lg bg-black/30 px-3 py-2 font-mono text-[11px] text-zinc-300 [overflow-wrap:anywhere]"
        >
          {shown}
        </pre>
      ) : null}
      {said ? (
        <p data-testid="improvement-makers-said" className="w-full text-[12px] text-tone-warn [overflow-wrap:anywhere]">
          {said}
        </p>
      ) : null}
    </>
  );
}

/** Problem reports 2c: the report and its link, to pass on without a
 *  GitHub account. Copies only; nothing is sent. */
function CopyReportButton({ text, busy }: { text: string; busy: boolean }) {
  const [copied, setCopied] = useState<"" | "yes" | "no">("");
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setCopied("yes");
    } catch {
      setCopied("no");
    }
  }
  return (
    <button
      type="button"
      data-testid="improvement-report-copy"
      disabled={busy}
      onClick={() => void copy()}
      className={DECLINE_CLASS}
    >
      {copied === "yes" ? "Copied" : copied === "no" ? "Could not copy" : "Copy report"}
    </button>
  );
}

/** 03-d: the question and where its No was pressed: the group, and the ids
 *  of the cards shown above that card then. */
type AskPlace = { view: AskStop; group: string; above: string[] };

function askPlace(view: AskStop, answered: string, groups: ReturnType<typeof groupsToShow>): AskPlace {
  for (const g of groups) {
    const at = g.items.findIndex((i) => i.id === answered);
    if (at >= 0) return { view, group: g.kind, above: g.items.slice(0, at).map((i) => i.id) };
  }
  return { view, group: "", above: [] };
}

/** Where the question shows now: after the last card that was above the
 *  answered one and still shows (-1 = first in its group), or at the top of
 *  the page when its group shows no more cards. */
function askSpot(place: AskPlace, groups: ReturnType<typeof groupsToShow>): { top: boolean; group: string; after: number } {
  const g = groups.find((x) => x.kind === place.group && x.items.length > 0);
  if (!g) return { top: true, group: "", after: -1 };
  const above = new Set(place.above);
  let after = -1;
  g.items.forEach((item, i) => {
    if (above.has(item.id)) after = i;
  });
  return { top: false, group: g.kind, after };
}

function ImprovementCard({
  item,
  onDecided,
  onChanged,
}: {
  item: ImprovementItem;
  onDecided: (item: ImprovementItem, accepted: boolean, said: string, stopped?: boolean, ask?: AskStop | null) => void;
  /** The route says this suggestion is gone or already answered. */
  onChanged: (words: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);
  const rehearsingRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  async function press(action: ImprovementAction, accepted: boolean, stopped = false) {
    if (busyRef.current || rehearsingRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const answer = await post<unknown>(action.path, action.body);
      if (!mountedRef.current) return;
      // 03-d: a No may carry "Stop suggesting this kind?" (once).
      onDecided(item, accepted, answerNote(answer), stopped, accepted || stopped ? null : askStopOf(answer));
      // 03-a: a Yes that starts nothing opens a new chat in that folder.
      const door = accepted ? noticeDoor(answer) : "";
      if (door) doorNav.go(door);
      // Problem reports 2c: Send opens the GitHub page for the user to read
      // and submit (this repository's issues only).
      const page = accepted ? reportOpenUrl(answer) : "";
      if (page) window.open(page, "_blank", "noopener,noreferrer");
    } catch (e) {
      if (!mountedRef.current) return;
      // The suggestion's own route refused: its sentence, as it said it.
      const words = e instanceof Error && e.message ? e.message : DID_NOT_WORK;
      setError(words);
      const status = failureOf(e).status;
      // Gone, or answered somewhere else: the list is out of date.
      if (status === 404 || status === 409) onChanged(words);
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  // 19-b: Rehearse on an offered schedule (runs only when pressed).
  const rehearse = offerRehearse(item);
  const [rehearsal, setRehearsal] = useState<{ id: string; view: RehearsalView | null } | null>(() => {
    const id = offerRehearsalId(item);
    return id ? { id, view: null } : null;
  });
  const [rehearsing, setRehearsing] = useState(false);

  async function startRehearsal() {
    if (!rehearse || rehearsingRef.current || busyRef.current) return;
    rehearsingRef.current = true;
    setRehearsing(true);
    setError(null);
    try {
      const view = decodeRehearsal(await post<unknown>(rehearse.path, {}));
      if (!mountedRef.current) return;
      if (view) {
        setRehearsal({ id: view.id, view });
        setSeen(view);
      }
    } catch (e) {
      if (!mountedRef.current) return;
      setError(e instanceof Error && e.message ? e.message : DID_NOT_WORK);
      const status = failureOf(e).status;
      if (status === 404 || status === 409) onChanged(e instanceof Error && e.message ? e.message : DID_NOT_WORK);
    } finally {
      rehearsingRef.current = false;
      if (mountedRef.current) setRehearsing(false);
    }
  }

  // Release 11: fixed steps' Accept waits for a rehearsal that changed
  // nothing and needs no answer; once the report on screen says so, it can
  // be pressed (the daemon checks again).
  const [seen, setSeen] = useState<RehearsalView | null>(null);
  const accept =
    item.accept && acceptAfterRehearsal(item) && item.accept.blocked && rehearsalLetsAccept(seen)
      ? { ...item.accept, blocked: "" }
      : item.accept;

  const night = nightWhy(item);
  const preview = reportPreview(item);
  const copyText = reportCopy(item);
  const selfFix = selfFixReport(item);
  const makers = makersNote(item);
  const review = selfFixReview(item);
  const extensions = missingExtensions(item);
  return (
    <li
      data-testid={`improvement-${item.id}`}
      data-kind={item.kind}
      className="space-y-2 rounded-2xl bg-white/[0.04] px-4 py-3"
    >
      <p className="text-[14px] leading-snug text-zinc-100 [overflow-wrap:anywhere]">{item.title}</p>
      {night ? (
        <p data-testid="improvement-night-why" className="text-[12px] text-zinc-400">
          {night}
        </p>
      ) : null}
      {item.why ? <p className="text-[13px] leading-relaxed text-zinc-300">{item.why}</p> : null}
      {item.evidence.length ? (
        // Evidence can be the owner's own words (20-a): a path or a link is
        // one long word, so it wraps anywhere rather than widen the page.
        <ul data-testid="improvement-evidence" className="space-y-0.5 text-[12px] text-zinc-400 [overflow-wrap:anywhere]">
          {item.evidence.map((line, i) => (
            <li key={i}>{line}</li>
          ))}
        </ul>
      ) : null}
      {item.detail ? <Detail detail={item.detail} /> : null}
      {extensions ? (
        // Next leaps 20-b: the Directory extensions that can do it; each opens
        // its own Connect step there (nothing is added from here).
        <div data-testid="improvement-extensions" className="space-y-1 text-[12px]">
          <p className="text-zinc-300">{extensions.lead}</p>
          <ul className="flex flex-wrap gap-x-3 gap-y-1">
            {extensions.items.map((e) => (
              <li key={e.id} className="min-w-0">
                <Link
                  href={e.href}
                  data-testid={`improvement-extension-${e.id}`}
                  className="text-accent-soft underline-offset-2 [overflow-wrap:anywhere] hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
                >
                  {e.name}
                </Link>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {preview ? (
        <pre
          data-testid="improvement-report-preview"
          className="max-h-60 overflow-auto whitespace-pre-wrap rounded-lg bg-black/30 px-3 py-2 font-mono text-[11px] text-zinc-300 [overflow-wrap:anywhere]"
        >
          {preview}
        </pre>
      ) : null}
      {accept?.blocked ? (
        <p data-testid="improvement-blocked" className="text-[12px] text-tone-warn">
          {accept.blocked}
        </p>
      ) : accept?.note ? (
        <p data-testid="improvement-does" className="text-[12px] text-zinc-500">
          {accept.note}
        </p>
      ) : !accept && item.decline?.note ? (
        // Release 6: a decline-only item (Forget this) says before the press
        // what it does, and that it can't be undone.
        <p data-testid="improvement-does" className="text-[12px] text-zinc-500">
          {item.decline.note}
        </p>
      ) : null}
      {review && accept && item.decline?.note ? (
        // 21-b: both answers on a fix whose night task ended say what they do
        // (Throw it away asks twice; its words are never only a hover).
        <p data-testid="improvement-does-decline" className="text-[12px] text-zinc-500">
          {item.decline.note}
        </p>
      ) : null}
      {!item.accept && !item.decline && !waitsForNothing(item) && !isKeptNote(item) ? (
        <p data-testid="improvement-offer-only" className="text-[12px] text-zinc-500">
          {OFFER_ONLY_NOTE}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        {accept ? (
          <PressButton
            action={accept}
            testId="improvement-accept"
            className={ACCEPT_CLASS}
            busy={busy || rehearsing}
            onPress={() => void press(accept, true)}
          />
        ) : null}
        {item.decline ? (
          <PressButton
            action={item.decline}
            testId="improvement-decline"
            className={DECLINE_CLASS}
            busy={busy || rehearsing}
            onPress={() => void press(item.decline!, false)}
          />
        ) : null}
        {item.stop ? (
          // 03-a: the third answer, as quiet as No.
          <PressButton
            action={item.stop}
            testId="improvement-stop"
            className={DECLINE_CLASS}
            busy={busy || rehearsing}
            onPress={() => void press(item.stop!, false, true)}
          />
        ) : null}
        {rehearse ? (
          <button
            type="button"
            data-testid="improvement-rehearse"
            disabled={busy || rehearsing}
            title={rehearse.note || undefined}
            onClick={() => void startRehearsal()}
            className={DECLINE_CLASS}
          >
            {rehearse.label}
          </button>
        ) : null}
        {copyText ? <CopyReportButton text={copyText} busy={busy} /> : null}
        {selfFix ? <CopySelfFixReportButton path={selfFix.path} label={selfFix.label} busy={busy} /> : null}
        {makers ? <CopyMakersNoteButton path={makers.path} label={makers.label} busy={busy} /> : null}
        {item.home ? (
          <Link
            href={item.home.href}
            data-testid="improvement-home"
            // 21-b: "Review the change" opens the fix's session on its Changes
            // pane (the branch's whole diff).
            onClick={review ? () => choosePaneNext("changes") : undefined}
            className="rounded-md px-2 py-1 text-[12px] text-accent-soft underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
          >
            {item.home.label}
          </Link>
        ) : null}
      </div>
      {rehearsal ? (
        <RehearsalReport
          key={rehearsal.id}
          id={rehearsal.id}
          initial={rehearsal.view}
          keepable={false}
          onChange={setSeen}
          onClose={() => setRehearsal(null)}
        />
      ) : null}
      {error ? (
        <p role="alert" data-testid="improvement-refused" className="text-[12px] text-tone-danger">
          {error}
        </p>
      ) : null}
    </li>
  );
}

/** 17-a: the night review's one-time offer. One main button; "No thanks" is
 *  an answer too (the offer is not shown again). Either answer is the
 *  setting itself, so Settings shows it and can change it back. */
function NightOfferCard({ offer, onAnswered }: { offer: NightOffer; onAnswered: (on: boolean) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  async function answer(on: boolean) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      await put("/settings", { values: { [NIGHT_REVIEW_SETTING]: on } });
      if (mountedRef.current) onAnswered(on);
    } catch (e) {
      if (mountedRef.current) setError(e instanceof Error && e.message ? e.message : DID_NOT_WORK);
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  return (
    <section
      data-testid="improvements-night-offer"
      aria-label={NIGHT_OFFER_TITLE}
      className="space-y-2 rounded-2xl bg-white/[0.04] px-4 py-3"
    >
      <p className="text-[14px] leading-snug text-zinc-100">{NIGHT_OFFER_TITLE}</p>
      <p className="text-[13px] leading-relaxed text-zinc-300">{nightOfferWords(offer)}</p>
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-testid="improvements-night-yes"
          disabled={busy}
          onClick={() => void answer(true)}
          className={ACCEPT_CLASS}
        >
          {NIGHT_OFFER_YES}
        </button>
        <button
          type="button"
          data-testid="improvements-night-no"
          disabled={busy}
          onClick={() => void answer(false)}
          className={DECLINE_CLASS}
        >
          {NIGHT_OFFER_NO}
        </button>
      </div>
      {error ? (
        <p role="alert" data-testid="improvements-night-refused" className="text-[12px] text-tone-danger">
          {error}
        </p>
      ) : null}
    </section>
  );
}

export function ImprovementsInbox() {
  const epoch = useDaemonEpoch();
  const [inbox, setInbox] = useState<Inbox | null>(null);
  // Problem reports Phase 3: the "fixed" lines this visit showed. Kept here
  // (the next read no longer lists them once they are marked seen).
  const [fixedShown, setFixedShown] = useState<{ fingerprint: string; words: string }[]>([]);
  const [night, setNight] = useState<NightReview | null>(null);
  const [failure, setFailure] = useState<FailureLike | null>(null);
  const inboxRef = useRef<Inbox | null>(inbox);
  inboxRef.current = inbox;
  const failureRef = useRef<FailureLike | null>(failure);
  failureRef.current = failure;
  const [gone, setGone] = useState<ReadonlySet<string>>(() => new Set());
  const [note, setNote] = useState("");
  // 03-d: the question the third No in a row carried, and where its No was
  // pressed (the group, and the cards shown above it then), so it shows in
  // that card's place. Shown until answered: another card's answer leaves
  // it be (it is asked once per run of Nos).
  const [ask, setAsk] = useState<AskPlace | null>(null);
  const seq = useRef(0);
  const readAt = useRef(0);
  const here = useRef(true);

  useEffect(() => {
    here.current = true;
    return () => {
      here.current = false;
    };
  }, []);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    readAt.current = Date.now();
    // 17-a: the night review's offer and line, read beside the list. A
    // daemon without it (or a read that fails) shows neither: the list is
    // what this page is for.
    const nightRead = get<unknown>(NIGHT_REVIEW_PATH).then(decodeNightReview, () => null);
    try {
      const raw = await get<unknown>(IMPROVEMENTS_PATH);
      const nightNow = await nightRead;
      if (!here.current || mine !== seq.current) return; // a newer read is out: its answer wins
      const decoded = decodeInbox(raw);
      setInbox(decoded);
      if (decoded.fixed.length) {
        setFixedShown((prev) => [
          ...prev,
          ...decoded.fixed.filter((f) => !prev.some((p) => p.fingerprint === f.fingerprint)),
        ]);
        // Shown once: never listed again (a failed post shows it once more).
        void post(FIXED_SEEN_PATH, { fingerprints: decoded.fixed.map((f) => f.fingerprint) }).catch(() => undefined);
      }
      setNight(nightNow);
      setFailure(null);
      // What the list says now is the truth: an answer that did not take
      // (the suggestion is still there) shows again.
      setGone(new Set());
    } catch (e) {
      if (!here.current || mine !== seq.current) return;
      setFailure(failureOf(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // C7-D13: auto-recover when the daemon comes back or token updates.
  const seenEpochRef = useRef(epoch);
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (failureRef.current || !inboxRef.current) void load();
  }, [epoch, load]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onTokenChanged = () => {
      if (failureRef.current || !inboxRef.current) void load();
    };
    window.addEventListener("ij-token-changed", onTokenChanged);
    return () => window.removeEventListener("ij-token-changed", onTokenChanged);
  }, [load]);

  // The window is looked at again: read once, unless it was just read.
  useEffect(() => {
    const again = () => {
      if (document.visibilityState === "hidden") return;
      if (Date.now() - readAt.current < FOCUS_REREAD_MS) return;
      void load();
    };
    window.addEventListener("focus", again);
    document.addEventListener("visibilitychange", again);
    return () => {
      window.removeEventListener("focus", again);
      document.removeEventListener("visibilitychange", again);
    };
  }, [load]);

  // Iron Jarvis made (or settled) a suggestion: read again, a burst as one.
  const { events } = useEvents(5, { types: IMPROVEMENT_EVENT_TYPES });
  const newest = events[0]?.id ?? "";
  useEffect(() => {
    if (!newest) return;
    const t = setTimeout(() => void load(), EVENT_REREAD_MS);
    return () => clearTimeout(t);
  }, [newest, load]);

  const shownGroups = useRef<ReturnType<typeof groupsToShow>>([]);
  const decided = useCallback(
    (item: ImprovementItem, accepted: boolean, said: string, stopped?: boolean, asked?: AskStop | null) => {
      setGone((prev) => new Set(prev).add(item.id));
      // The route's own note is for an accept (and for 03-a's Stop, which
      // says what it turned off); a decline is just taken off.
      // Release 6: an item whose one answer is its decline (Forget this)
      // says what its route did ("This can't be undone").
      const onlyDecline = !item.accept && !!item.decline;
      // 21-b: Throw it away says what it did (where the folder went, and that
      // the branch stays).
      const declineSays = onlyDecline || selfFixReview(item) !== null;
      setNote(
        accepted
          ? said || acceptedWords(item.kind)
          : stopped || declineSays
            ? said || TAKEN_OFF
            : TAKEN_OFF,
      );
      if (asked) setAsk(askPlace(asked, item.id, shownGroups.current));
      void load();
    },
    [load],
  );

  const changed = useCallback(
    (words: string) => {
      setNote(words);
      void load();
    },
    [load],
  );

  const nightAnswered = useCallback(
    (on: boolean) => {
      setNote(on ? NIGHT_OFFER_ON : NIGHT_OFFER_OFF);
      setNight((prev) => (prev ? { ...prev, offer: null } : prev));
      void load();
    },
    [load],
  );

  const groups = useMemo(() => (inbox ? groupsToShow(inbox, gone) : []), [inbox, gone]);
  shownGroups.current = groups;
  // Release 6: a quiet group (the ways you ask for things) waits for nothing.
  // 21-b: nor does a fix queued for tonight or running (`g.waiting`).
  const waiting = groups.reduce((n, g) => (g.quiet ? n : n + g.waiting), 0);
  // 03-d: a kind stopped since (here, on another door) needs no question.
  const openAsk = ask && !inbox?.stoppedKinds.some((k) => k.kind === ask.view.kind) ? ask : null;
  const askAt = openAsk ? askSpot(openAsk, groups) : null;
  const askLine = openAsk ? (
    <AskStopLine key={openAsk.view.kind} ask={openAsk.view} onDone={changed} onKeep={() => setAsk(null)} />
  ) : null;

  return (
    <div data-testid="improvements-inbox" className="space-y-6">
      {/* Always mounted, so a screen reader hears the words when they come. */}
      <p role="status" data-testid="improvements-note" className="min-h-5 text-[13px] text-zinc-300">
        {note}
        {/* 03-d: the question is heard, wherever on the page it shows. */}
        {openAsk ? <span className="sr-only">{` ${openAsk.view.why} ${openAsk.view.question}`}</span> : null}
      </p>
      {askAt?.top ? askLine : null}

      {failure && !inbox ? (
        <LoadFailedLine thing="Your suggestions" error={failure} onRetry={() => void load()} testId="improvements-failed" />
      ) : null}
      {failure && inbox ? (
        <LoadFailedLine
          thing="The newest suggestions"
          error={failure}
          onRetry={() => void load()}
          testId="improvements-stale"
        />
      ) : null}

      {night?.offer ? <NightOfferCard offer={night.offer} onAnswered={nightAnswered} /> : null}
      {night?.night ? (
        <p data-testid="improvements-night-line" className="text-[13px] text-zinc-300">
          {night.night.line}
        </p>
      ) : null}

      {inbox?.unreadable.length ? (
        <p data-testid="improvements-unreadable" className="notice-warn rounded-lg px-3 py-2 text-[13px]">
          {`Iron Jarvis could not read all of these just now, so some may be missing below: ${inbox.unreadable
            .map((u) => u.label)
            .join(", ")}.`}
        </p>
      ) : null}

      {fixedShown.map((f) => (
        <p key={f.fingerprint} data-testid={`improvements-fixed-${f.fingerprint}`} className="text-[13px] text-tone-success">
          {f.words}
        </p>
      ))}

      {(inbox?.hidden ?? []).map((h, i) => (
        // 21-a: a kind may have two lines (the old tool-failure tasks have their own).
        <p key={`${h.kind}:${i}`} data-testid={`improvements-hidden-${h.kind}`} className="text-[12px] text-zinc-500">
          {h.words}
        </p>
      ))}

      {inbox && waiting > 0 ? (
        <p data-testid="improvements-count" className="text-[13px] text-zinc-400">
          {waitingWords(waiting)}
        </p>
      ) : null}

      {inbox && waiting === 0 && !inbox.unreadable.length ? (
        <Empty icon={<Lightbulb size={18} />} title={NOTHING_WAITING_TITLE}>
          {NOTHING_WAITING}
        </Empty>
      ) : null}

      {groups.map((g) => (
        <section key={g.kind} data-testid={`improvements-group-${g.kind}`} aria-label={g.label} className="space-y-2">
          <h2 className="text-[13px] font-medium text-zinc-300">
            {g.label}
            {/* 21-b: a group holding only what waits for nothing shows no count. */}
            {g.quiet || g.waiting > 0 ? (
              <span className="text-zinc-500">{` · ${g.quiet ? g.count : g.waiting}`}</span>
            ) : null}
          </h2>
          <ul className="space-y-2">
            {askAt && !askAt.top && askAt.group === g.kind && askAt.after < 0 ? (
              <li data-testid="improvements-ask-stop-spot">{askLine}</li>
            ) : null}
            {g.items.map((item, i) => (
              <Fragment key={item.id}>
                <ImprovementCard item={item} onDecided={decided} onChanged={changed} />
                {askAt && !askAt.top && askAt.group === g.kind && askAt.after === i ? (
                  <li data-testid="improvements-ask-stop-spot">{askLine}</li>
                ) : null}
              </Fragment>
            ))}
          </ul>
          {g.more > 0 ? (
            <p data-testid={`improvements-more-${g.kind}`} className="text-[12px] text-zinc-500">
              {`${g.more} more not shown here. Answer some of these, or open where they live to see them all.`}
            </p>
          ) : null}
        </section>
      ))}

      {inbox?.stoppedKinds.length ? <StoppedKindsPart kinds={inbox.stoppedKinds} onAnswered={changed} /> : null}

      {inbox?.results.length ? <ResultsPart results={inbox.results} onAnswered={changed} /> : null}
    </div>
  );
}

/** 03-d: the kinds of suggestion you stopped, under the waiting ones, each
 *  with a quiet Suggest again (that kind's own route). They wait for nothing,
 *  so they are in no count. */
function StoppedKindsPart({ kinds, onAnswered }: { kinds: StoppedKind[]; onAnswered: (words: string) => void }) {
  const [busy, setBusy] = useState("");
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  async function again(k: StoppedKind) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(k.kind);
    setError(null);
    try {
      const answer = await post<unknown>(k.again.path, k.again.body);
      if (mountedRef.current) onAnswered(answerNote(answer) || k.again.note);
    } catch (e) {
      if (mountedRef.current) setError(e instanceof Error && e.message ? e.message : DID_NOT_WORK);
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy("");
    }
  }
  return (
    <section data-testid="improvements-stopped-kinds" aria-label={STOPPED_KINDS_TITLE} className="space-y-1">
      <h2 className="text-[13px] font-medium text-zinc-300">{STOPPED_KINDS_TITLE}</h2>
      <ul className="space-y-1">
        {kinds.map((k) => (
          <li
            key={k.kind}
            data-testid={"improvements-stopped-" + k.kind}
            className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-[13px] text-zinc-400"
          >
            <span className="min-w-0 break-words">{k.about}</span>
            <button
              type="button"
              data-testid={"improvements-suggest-again-" + k.kind}
              disabled={busy !== ""}
              title={k.again.note || undefined}
              onClick={() => void again(k)}
              className={DECLINE_CLASS}
            >
              {k.again.label}
            </button>
          </li>
        ))}
      </ul>
      {error ? (
        <p role="alert" data-testid="improvements-stopped-refused" className="text-[12px] text-tone-danger">
          {error}
        </p>
      ) : null}
    </section>
  );
}

/** 18-a: the second part, under the waiting suggestions: what happened since
 *  each change the owner accepted, in the daemon's own words. 18-b: a result
 *  that may be making things worse has its two answers (each its own route);
 *  nothing else here changes anything. */
function ResultsPart({ results, onAnswered }: { results: ChangeResult[]; onAnswered: (words: string) => void }) {
  return (
    <section data-testid="improvements-results" aria-label={RESULTS_TITLE} className="space-y-2">
      <h2 className="text-[13px] font-medium text-zinc-300">
        {RESULTS_TITLE} <span className="text-zinc-500">· {results.length}</span>
      </h2>
      <p className="text-[12px] text-zinc-500">{RESULTS_NOTE}</p>
      <ul className="space-y-2">
        {results.map((r) => (
          <ResultCard key={r.id} result={r} onAnswered={onAnswered} />
        ))}
      </ul>
    </section>
  );
}

const RESULT_HOME_CLASS =
  "inline-block rounded-md py-1 text-[12px] text-accent-soft underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50";

/** One result. 18-b: while it warns, Undo this change is the one main button
 *  (a working habit's takes two presses, as on its own screen) and Keep it a
 *  quiet one; a kind with no way back here says so and links its own page.
 *  What the route answered is said here, then the list is read again. */
function ResultCard({ result: r, onAnswered }: { result: ChangeResult; onAnswered: (words: string) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  async function press(action: ImprovementAction) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const answer = await post<unknown>(action.path, action.body);
      if (mountedRef.current) onAnswered(resultAnswerWords(answer));
    } catch (e) {
      if (!mountedRef.current) return;
      // The result's own route refused: its sentence, as it said it.
      const words = e instanceof Error && e.message ? e.message : DID_NOT_WORK;
      setError(words);
      const status = failureOf(e).status;
      if (status === 404 || status === 409) onAnswered(words);
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  return (
    <li
      data-testid={`improvement-result-${r.id}`}
      data-state={r.state}
      data-warning={r.warning ? "true" : "false"}
      className="space-y-1 rounded-2xl bg-white/[0.04] px-4 py-3"
    >
      <p className="break-words text-[14px] leading-snug text-zinc-100">{r.title}</p>
      <p
        data-testid="improvement-result-words"
        className={`break-words text-[13px] leading-relaxed ${r.warning ? "text-tone-warn" : "text-zinc-300"}`}
      >
        {r.words}
      </p>
      {r.cannot ? (
        <p data-testid="improvement-result-cannot" className="break-words text-[12px] text-zinc-400">
          {r.cannot.words}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        {r.undo ? (
          <PressButton
            action={r.undo}
            testId="improvement-result-undo"
            className={ACCEPT_CLASS}
            busy={busy}
            onPress={() => void press(r.undo!)}
          />
        ) : null}
        {r.keep ? (
          <PressButton
            action={r.keep}
            testId="improvement-result-keep"
            className={DECLINE_CLASS}
            busy={busy}
            onPress={() => void press(r.keep!)}
          />
        ) : null}
        {r.home ? (
          <Link href={r.home.href} data-testid="improvement-result-home" className={RESULT_HOME_CLASS}>
            {r.home.label}
          </Link>
        ) : null}
      </div>
      {error ? (
        <p role="alert" data-testid="improvement-result-refused" className="text-[12px] text-tone-danger">
          {error}
        </p>
      ) : null}
    </li>
  );
}
