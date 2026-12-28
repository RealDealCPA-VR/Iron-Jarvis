"use client";

/**
 * Next leaps 07-c: record a task in the Jarvis browser itself, on its card.
 *
 *  - **Record a task** opens the Jarvis browser in a window you see, with the
 *    recorder in every page (`POST /browser/jarvis/record/start`). Do the task
 *    there; Jarvis does nothing else in it until **Stop**.
 *  - **Stop** (`POST /browser/jarvis/record/stop`) closes the window and shows
 *    the steps for review: **Remove** a step, name the task, say **What shows
 *    it worked?** (**Add a check**), then **Save** (`POST /browser/recordings`,
 *    the same door as a recording made in Your browser's sidebar) or
 *    **Discard**. Nothing is saved before Save, and what you typed is never
 *    kept: a typed step asks for its value each time it runs.
 *  - A recording whose window you closed (or that stopped after a long time
 *    with nothing done) offers **Review it**.
 */

import { useEffect, useRef, useState } from "react";
import { Circle, Loader2, Square } from "lucide-react";

import { ApiError, post } from "@/lib/api";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import { Button } from "@/components/ui";

export const RECORD_A_TASK = "Record a task";
export const RECORDING_NOTE = "Recording in the Jarvis browser. Do the task in its window, then press Stop.";
export const REVIEW_IT = "Review it";
export const WHAT_SHOWS_IT_WORKED = "What shows it worked?";
/** How often the step count is read while recording (only then). */
export const RECORDING_EVERY_MS = 3000;

export const PROOF_KINDS: ReadonlyArray<readonly [string, string]> = [
  ["address_contains", "The address contains"],
  ["text_present", "The page says"],
  ["element_present", "The page shows a button named"],
];

export interface RecordedStep {
  kind: string;
  url?: string;
  key?: string;
  sensitive?: boolean;
  target?: { role?: string; name?: string; text?: string; tag?: string } | null;
}

interface StopReply {
  steps?: RecordedStep[];
  dropped?: number;
  ended?: string;
  none?: boolean;
}

interface ProofRow {
  kind: string;
  value: string;
}

function element(step: RecordedStep): string {
  const t = step.target ?? {};
  const name = String(t.name || t.text || "").trim();
  const role = String(t.role || t.tag || "element");
  return name ? `${role} “${name}”` : `a ${role}`;
}

/** One step in plain words, for the review. */
export function stepWords(step: RecordedStep): string {
  switch (step.kind) {
    case "navigate":
      return `Open ${step.url ?? ""}`;
    case "arrive":
      return `Arrives at ${step.url ?? ""}`;
    case "click":
      return `Click ${element(step)}`;
    case "type":
      return step.sensitive
        ? `Type into ${element(step)} (you type this yourself)`
        : `Type into ${element(step)} (asked each time)`;
    case "select":
      return `Choose in ${element(step)} (asked each time)`;
    case "key":
      return step.target ? `Press ${step.key ?? ""} in ${element(step)}` : `Press ${step.key ?? ""}`;
    case "file":
      return `Choose a file in ${element(step)} (you do this yourself)`;
    default:
      return step.kind;
  }
}

/** The checks as Iron Jarvis takes them (blank ones left out). */
export function proofOf(rows: ProofRow[]): Record<string, string>[] {
  const out: Record<string, string>[] = [];
  for (const row of rows) {
    const value = row.value.trim();
    if (!value || !PROOF_KINDS.some(([k]) => k === row.kind)) continue;
    const check: Record<string, string> = { kind: row.kind, value };
    if (row.kind === "element_present") check["role"] = "button";
    out.push(check);
  }
  return out;
}

function problemOf(err: unknown, fallback: string): string {
  return err instanceof ApiError && err.message ? err.message : fallback;
}

export function JarvisRecorder({
  access,
  windowOpen,
  recording,
  recordedSteps,
  recordingEnded,
  onChanged,
}: {
  access: string;
  windowOpen: boolean;
  recording: boolean;
  recordedSteps: number;
  recordingEnded: string;
  onChanged: () => void;
}) {
  const [busy, setBusy] = useState("");
  const [problem, setProblem] = useState("");
  const [note, setNote] = useState("");
  const [review, setReview] = useState<RecordedStep[] | null>(null);
  const [dropped, setDropped] = useState(0);
  const [name, setName] = useState("");
  const [proof, setProof] = useState<ProofRow[]>([]);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // The step count, read again only while recording and visible.
  useVisibleInterval(onChanged, RECORDING_EVERY_MS, recording);

  async function run(what: string, fn: () => Promise<void>, fallback: string) {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    setBusy(what);
    setProblem("");
    setNote("");
    try {
      await fn();
    } catch (err) {
      if (mountedRef.current) setProblem(problemOf(err, fallback));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy("");
    }
  }

  const start = () =>
    run(
      "start",
      async () => {
        await post("/browser/jarvis/record/start");
        if (!mountedRef.current) return;
        setReview(null);
        onChanged();
      },
      "Couldn't start recording in the Jarvis browser. Try again.",
    );

  const stop = () =>
    run(
      "stop",
      async () => {
        const got = await post<StopReply>("/browser/jarvis/record/stop");
        if (!mountedRef.current) return;
        onChanged();
        if (got?.none) return;
        setReview(Array.isArray(got?.steps) ? got.steps : []);
        setDropped(Number(got?.dropped || 0));
        setName("");
        setProof([]);
        if (got?.ended) setNote(got.ended);
      },
      "Couldn't stop the recording. Close the Jarvis browser's window and try again.",
    );

  const save = () =>
    run(
      "save",
      async () => {
        const got = await post<{ words?: string; message?: string }>("/browser/recordings", {
          name: name.trim(),
          steps: review ?? [],
          proof: proofOf(proof),
        });
        if (!mountedRef.current) return;
        setReview(null);
        setNote(String(got?.words || got?.message || `Saved “${name.trim()}”.`));
      },
      "Couldn't save the recording. Try again.",
    );

  if (review) {
    return (
      <div data-testid="jarvis-recording-review" className="space-y-2 rounded-lg border border-white/[0.06] p-3">
        <p className="text-[13px] text-zinc-300">
          {review.length === 0 ? "Nothing was recorded." : `${review.length} steps. Remove any you don't want, then save.`}
          {dropped > 0 ? ` ${dropped} more were left out: a recording keeps a limited number of steps.` : ""}
        </p>
        {note ? <p className="text-[12px] text-zinc-400">{note}</p> : null}
        <ol className="space-y-1">
          {review.map((step, index) => (
            <li
              key={`${index}-${step.kind}`}
              data-testid={`jarvis-recording-step-${index}`}
              className="flex items-center justify-between gap-2 text-[12px] text-zinc-300"
            >
              <span className="min-w-0 break-words">
                {index + 1}. {stepWords(step)}
              </span>
              <button
                type="button"
                className="btn-ghost px-2 py-0.5 text-[12px]"
                onClick={() => setReview(review.filter((_s, i) => i !== index))}
              >
                Remove
              </button>
            </li>
          ))}
        </ol>
        <label className="block text-[12px] text-zinc-400">
          Name
          <input
            data-testid="jarvis-recording-name"
            className="field mt-1 w-full text-[13px]"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Export my weekly report"
          />
        </label>
        <div className="space-y-1">
          <p className="text-[12px] text-zinc-400">{WHAT_SHOWS_IT_WORKED}</p>
          {proof.map((row, index) => (
            <div key={index} className="flex flex-wrap items-center gap-2" data-testid={`jarvis-recording-check-${index}`}>
              <select
                aria-label={`Check ${index + 1}: what to look for`}
                className="field text-[12px]"
                value={row.kind}
                onChange={(e) =>
                  setProof(proof.map((r, i) => (i === index ? { ...r, kind: e.target.value } : r)))
                }
              >
                {PROOF_KINDS.map(([kind, label]) => (
                  <option key={kind} value={kind}>
                    {label}
                  </option>
                ))}
              </select>
              <input
                aria-label={`Check ${index + 1}: the words`}
                className="field min-w-0 flex-1 text-[12px]"
                value={row.value}
                onChange={(e) =>
                  setProof(proof.map((r, i) => (i === index ? { ...r, value: e.target.value } : r)))
                }
              />
              <button
                type="button"
                className="btn-ghost px-2 py-0.5 text-[12px]"
                onClick={() => setProof(proof.filter((_r, i) => i !== index))}
              >
                Remove
              </button>
            </div>
          ))}
          <button
            type="button"
            className="btn-ghost px-2 py-0.5 text-[12px]"
            onClick={() => setProof([...proof, { kind: "text_present", value: "" }])}
          >
            Add a check
          </button>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="primary"
            size="sm"
            data-testid="jarvis-recording-save"
            disabled={Boolean(busy) || review.length === 0 || !name.trim()}
            onClick={() => void save()}
          >
            {busy === "save" ? <Loader2 size={13} className="animate-spin" /> : null} Save
          </Button>
          <Button size="sm" disabled={Boolean(busy)} onClick={() => setReview(null)}>
            Discard
          </Button>
        </div>
        {problem ? <p role="alert" className="text-[12px] text-tone-danger">{problem}</p> : null}
      </div>
    );
  }

  if (recording) {
    return (
      <div data-testid="jarvis-recording" className="flex flex-wrap items-center gap-2 text-[12px] text-zinc-300">
        <Circle size={10} className="fill-rose-400 text-rose-400" />
        <span>
          {RECORDING_NOTE} {recordedSteps === 1 ? "1 step so far." : `${recordedSteps} steps so far.`}
        </span>
        <Button size="sm" data-testid="jarvis-recording-stop" disabled={Boolean(busy)} onClick={() => void stop()}>
          {busy === "stop" ? <Loader2 size={13} className="animate-spin" /> : <Square size={12} />} Stop
        </Button>
        {problem ? <span role="alert" className="basis-full text-tone-danger">{problem}</span> : null}
      </div>
    );
  }

  return (
    <div className="flex flex-wrap items-center gap-2 text-[12px] text-zinc-400">
      {recordingEnded ? (
        <>
          <span data-testid="jarvis-recording-ended">{recordingEnded}</span>
          <Button size="sm" data-testid="jarvis-recording-review-it" disabled={Boolean(busy)} onClick={() => void stop()}>
            {REVIEW_IT}
          </Button>
        </>
      ) : (
        <Button
          size="sm"
          data-testid="jarvis-recording-start"
          disabled={Boolean(busy) || windowOpen || access === "off"}
          title={access === "off" ? "Switch the Jarvis browser on first." : undefined}
          onClick={() => void start()}
        >
          {RECORD_A_TASK}
        </Button>
      )}
      {note ? <span data-testid="jarvis-recording-note">{note}</span> : null}
      {problem ? <span role="alert" className="basis-full text-tone-danger">{problem}</span> : null}
    </div>
  );
}
