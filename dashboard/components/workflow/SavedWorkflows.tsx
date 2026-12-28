"use client";

// The user's SAVED workflows, listed on the Workflows page where they can see
// them — with Load and Delete on every row.
//
// Before v1.222.0 the only way to delete a saved workflow was a trash icon
// that appeared on HOVER inside the canvas's Load ▾ dropdown. The route and
// the handler existed and were tested; the user's own report was that they
// could not delete a workflow. Nothing on the page said the list existed, and
// an icon at opacity 0 inside a closed dropdown is not a feature anyone who
// does nothing differently will find (the v1.218.0 lesson).
//
// Delete is HONEST about what still names the workflow: schedules and reflex
// rules fire it by name, and after the delete they fail with "no saved
// workflow" until re-pointed. The confirm step asks the daemon
// (GET /workflows/{name}/references) and shows that list before the user
// commits; when the check itself fails it says so instead of claiming
// "nothing uses this".

import { RehearseFirstLine } from "@/components/RehearseFirstLine";
import { useCallback, useEffect, useRef, useState } from "react";
import { FlaskConical, FolderOpen, Trash2, Workflow, X } from "lucide-react";
import { useApi } from "@/lib/useApi";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useRecordChanged, RECORD_KEY_PREFIXES } from "@/lib/recordChanged";
import { del, get, post, ApiError } from "@/lib/api";
import { RehearsalReport, decodeRehearsal, type RehearsalView } from "@/components/RehearsalReport";
import { Empty, ErrorNote, LoaderInline, SkeletonRows } from "@/components/ui";
import { IconButton } from "@/components/IconButton";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { CalmSection, WF_DANGER_SM, WF_GHOST_SM } from "./calm";
import { HeldOks } from "./HeldOks";
import { countSteps } from "./blocks";
import { EarlierVersions } from "./EarlierVersions";

/** One row of GET /workflows (project_id is omitted by the list route). */
export interface SavedWorkflowDef {
  id?: string;
  name: string;
  description?: string;
  steps_json?: string;
  created_at?: string;
  /** v1.505.0 (D10): its live standing grants (absent on an older daemon). */
  standing_grants?: unknown;
  /** Leap 06-b: when Keep it was pressed on a rehearsal of it (null = never). */
  rehearsed_at?: string | null;
  /** Leap 06-c: "Changed since rehearsal" (its steps edited after a kept one). */
  rehearse?: unknown;
  /** Release 11: "It runs the same way each time and uses no model.", worked
   *  out by the daemon from the steps as they are now ("" when not true). */
  same_way?: string;
  /** Release 11: how many earlier versions it keeps (0 on an older daemon). */
  versions?: number;
}

/** "Rehearsed 27 Nov" for a row whose rehearsal was kept, else "". */
export function rehearsedWords(iso: string | null | undefined): string {
  if (typeof iso !== "string" || !iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return `Rehearsed ${d.toLocaleDateString(undefined, { day: "numeric", month: "short" })}`;
}

/** GET /workflows/{name}/references — automations that fire this def by name. */
export interface WorkflowReference {
  kind: "schedule" | "reflex" | string;
  name: string;
  id?: string;
  enabled?: boolean;
}

/** Window event fired whenever the saved-workflow LIST changes (a save, a
 *  rename, a delete) — from this list or from the canvas. Listeners refresh
 *  their copy; `deleted` names a row that no longer exists so an editor that
 *  was editing it stops treating it as saved. Distinct from
 *  `ij:workflow-changed`, which means "the canvas's LOADED workflow changed"
 *  and carries steps for the builder chat. */
export const WORKFLOWS_LIST_EVENT = "ij:workflows-list-changed";

export interface WorkflowsListDetail {
  saved?: string;
  deleted?: string;
}

export function announceWorkflowsChanged(detail: WorkflowsListDetail): void {
  try {
    window.dispatchEvent(new CustomEvent(WORKFLOWS_LIST_EVENT, { detail }));
  } catch {
    /* no window (SSR) — nothing to tell */
  }
}

/** Step count of a saved def; a malformed or absent steps_json is 0 steps,
 *  never a crash (agent-authored rows have been odd before). */
export function savedStepCount(stepsJson: string | undefined | null): number {
  if (!stepsJson) return 0;
  try {
    // 09-b: the steps inside an If or a For each count too (blocks.countSteps).
    return countSteps(JSON.parse(stepsJson) as unknown);
  } catch {
    return 0;
  }
}

/** One line naming what still fires the workflow, for the confirm step. */
export function referencesSentence(refs: WorkflowReference[]): string {
  if (refs.length === 0) return "";
  const parts = refs.map((r) =>
    r.kind === "schedule"
      ? `schedule “${r.name}”`
      : r.kind === "reflex"
        ? `rule “${r.name || r.id || "unnamed"}”`
        : `${r.kind} “${r.name}”`,
  );
  return `Still used by ${parts.join(", ")}. ${
    refs.length === 1 ? "It" : "They"
  } will fail with “no saved workflow” until re-pointed.`;
}

function errText(err: unknown): string {
  return err instanceof ApiError ? err.message : String(err);
}

export function SavedWorkflows() {
  const { data, error, loading, reload } = useApi<{ workflows: SavedWorkflowDef[] }>(
    "/workflows",
  );
  const rows = Array.isArray(data?.workflows) ? data!.workflows : [];

  // Which row is in its confirm step, what the daemon said still uses it
  // (null = not asked yet / could not ask), and whether the delete is in flight.
  const [pending, setPending] = useState<string | null>(null);
  const [refs, setRefs] = useState<WorkflowReference[] | null>(null);
  const [refsFailed, setRefsFailed] = useState(false);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // Leap 06-b: each workflow's rehearsal report on screen, by its name, and
  // the row whose Rehearse is starting. A report still running, or finished
  // and not kept, comes back after a reload (GET /rehearsals?kind=workflow).
  const [rehearsals, setRehearsals] = useState<Record<string, RehearsalView>>({});
  const [rehearsing, setRehearsing] = useState<string | null>(null);
  const [rehearsalRetry, setRehearsalRetry] = useState(0);
  const mountedRef = useRef(true);
  const rehearsalsFailedRef = useRef(false);
  const rehearsingRef = useRef(false);
  const deletingRef = useRef(false);
  const deleteSeqRef = useRef(0);
  const pendingRef = useRef<string | null>(null);
  pendingRef.current = pending;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (rehearsalsFailedRef.current) {
      rehearsalsFailedRef.current = false;
      setRehearsalRetry((n) => n + 1);
    }
  }, [epoch]);

  useEffect(() => {
    let live = true;
    get<{ rehearsals?: unknown[] }>("/rehearsals?kind=workflow")
      .then((r) => {
        if (!live) return;
        rehearsalsFailedRef.current = false;
        const back: Record<string, RehearsalView> = {};
        for (const raw of r.rehearsals ?? []) {
          const v = decodeRehearsal(raw);
          if (v && v.subject.name && !back[v.subject.name]) back[v.subject.name] = v;
        }
        setRehearsals((cur) => ({ ...back, ...cur }));
      })
      .catch(() => {
        if (live) rehearsalsFailedRef.current = true;
        /* an older daemon, or none open: nothing to show again */
      });
    return () => {
      live = false;
    };
  }, [rehearsalRetry]);

  const rehearse = useCallback(async (name: string) => {
    if (rehearsingRef.current) return;
    rehearsingRef.current = true;
    setRehearsing(name);
    setErr(null);
    setNotice(null);
    try {
      const view = decodeRehearsal(await post<unknown>("/rehearsals", { kind: "workflow", id: name }));
      if (mountedRef.current && view) setRehearsals((cur) => ({ ...cur, [name]: view }));
    } catch (e) {
      if (mountedRef.current) setErr(errText(e));
    } finally {
      rehearsingRef.current = false;
      if (mountedRef.current) setRehearsing(null);
    }
  }, []);

  // Next leaps 38-a: a change from Chat beside reads the list again at once.
  useRecordChanged(RECORD_KEY_PREFIXES.workflows, reload);
  // Stay in step with the canvas: a Save/rename/delete there changes this list.
  useEffect(() => {
    const onChanged = () => reload();
    window.addEventListener(WORKFLOWS_LIST_EVENT, onChanged);
    return () => window.removeEventListener(WORKFLOWS_LIST_EVENT, onChanged);
  }, [reload]);

  const load = useCallback((d: SavedWorkflowDef) => {
    // Same event + shape the canvas's Load ▾ path and the starters use; the
    // canvas tracks it as the LOADED def (rename-in-place, pin-preserving run).
    window.dispatchEvent(
      new CustomEvent("ij:load-workflow", {
        detail: {
          name: d.name,
          description: d.description ?? "",
          steps_json: typeof d.steps_json === "string" ? d.steps_json : "[]",
        },
      }),
    );
    window.scrollTo({ top: 0, behavior: "smooth" });
  }, []);

  const askDelete = useCallback(async (name: string) => {
    const seq = ++deleteSeqRef.current;
    setErr(null);
    setNotice(null);
    setPending(name);
    pendingRef.current = name;
    setRefs(null);
    setRefsFailed(false);
    try {
      const r = await get<{ references: WorkflowReference[] }>(
        `/workflows/${encodeURIComponent(name)}/references`,
      );
      if (!mountedRef.current || seq !== deleteSeqRef.current || pendingRef.current !== name) return;
      setRefs(Array.isArray(r.references) ? r.references : []);
    } catch {
      if (!mountedRef.current || seq !== deleteSeqRef.current || pendingRef.current !== name) return;
      // Unknown is not "nothing": the confirm step says the check failed.
      setRefsFailed(true);
    }
  }, []);

  const cancelDelete = useCallback(() => {
    deleteSeqRef.current += 1;
    pendingRef.current = null;
    setPending(null);
    setRefs(null);
    setRefsFailed(false);
  }, []);

  const confirmDelete = useCallback(
    async (name: string) => {
      if (deletingRef.current) return;
      deletingRef.current = true;
      setDeleting(name);
      setErr(null);
      try {
        try {
          await del(`/workflows/${encodeURIComponent(name)}`);
          if (!mountedRef.current) return;
          setNotice(`Deleted “${name}”.`);
        } catch (e) {
          if (!mountedRef.current) return;
          if (!(e instanceof ApiError && e.status === 404)) {
            setErr(errText(e));
            return;
          }
          // Already gone — the list was stale; refreshing is the whole fix.
          setNotice(`“${name}” was already deleted.`);
        }
        // The canvas owns the saved layout for this name and forgets it when it
        // hears the `deleted` announcement below.
        deleteSeqRef.current += 1;
        pendingRef.current = null;
        setPending(null);
        setRefs(null);
        setRefsFailed(false);
        reload();
        announceWorkflowsChanged({ deleted: name });
      } finally {
        deletingRef.current = false;
        if (mountedRef.current) setDeleting(null);
      }
    },
    [reload],
  );

  // v1.329.0 (calm chat wave 9, K3): a plain section like the chat's lists:
  // a quiet label, rows over hairlines, ghost Load / Delete that fill on
  // hover, and the delete confirm as tone lines under its row.
  return (
    <CalmSection
      title={rows.length ? `Saved workflows · ${rows.length}` : "Saved workflows"}
    >
      {loading && !data ? (
        <SkeletonRows rows={3} />
      ) : !data ? (
        // No response in hand means UNKNOWN — never "you have none".
        // v1.354.0 (G59): in the user's words; the HTTP code is the title.
        <LoadFailedLine
          className="px-1 py-2 text-[13px] text-zinc-500"
          thing="Saved workflows"
          error={error}
          onRetry={reload}
        />
      ) : rows.length === 0 ? (
        <Empty icon={<Workflow size={22} />}>
          {/* Worded apart from the Templates card's "No saved workflows yet"
              line, which shows at the same moment — two identical sentences
              on one page read as a glitch. */}
          Nothing saved yet. Build one in the editor above and press Save, or
          start from a template below.
        </Empty>
      ) : (
        <ul className="divide-y divide-white/[0.06]" data-testid="saved-workflows">
          {rows.map((d) => {
            const n = savedStepCount(d.steps_json);
            const confirming = pending === d.name;
            return (
              <li key={d.id ?? d.name} className="px-1 py-2">
                <div className="flex items-center gap-2">
                  <Workflow size={14} aria-hidden className="shrink-0 text-zinc-500" />
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[13px] font-medium text-zinc-100">
                      {d.name}
                    </div>
                    <div className="truncate text-[11px] text-zinc-500">
                      {n} step{n === 1 ? "" : "s"}
                      {d.description ? ` · ${d.description}` : ""}
                      {typeof d.same_way === "string" && d.same_way ? (
                        <span data-testid={`workflow-same-way-${d.name}`}>{` · ${d.same_way}`}</span>
                      ) : null}
                      {rehearsedWords(d.rehearsed_at) ? (
                        <span data-testid={`workflow-rehearsed-${d.name}`}>
                          {` · ${rehearsedWords(d.rehearsed_at)}`}
                        </span>
                      ) : null}
                    </div>
                    {/* Leap 06-c: its steps were edited after a kept rehearsal. */}
                    <RehearseFirstLine kind="workflow" id={String(d.id ?? d.name)} raw={d.rehearse} />
                    {/* v1.505.0 (D10): what "Always for this workflow" let
                        it do, each with Remove. */}
                    <HeldOks
                      grants={d.standing_grants}
                      place="workflow"
                      name={d.name}
                      onRemoved={reload}
                    />
                    {/* Release 11: its earlier versions, each with Put back. */}
                    <EarlierVersions
                      name={d.name}
                      count={typeof d.versions === "number" ? d.versions : 0}
                      onPutBack={() => {
                        reload();
                        announceWorkflowsChanged({ saved: d.name });
                      }}
                    />
                  </div>
                  <button
                    type="button"
                    onClick={() => load(d)}
                    disabled={confirming}
                    title={`Load “${d.name}” into the editor`}
                    className={WF_GHOST_SM}
                  >
                    <FolderOpen size={13} /> Load
                  </button>
                  {/* Leap 06-b: run it once, reading for real and changing
                      nothing; the report shows under the row. */}
                  <button
                    type="button"
                    onClick={() => void rehearse(d.name)}
                    disabled={confirming || rehearsing !== null}
                    title={`Rehearse “${d.name}”: see what it would do, with nothing changed`}
                    data-testid={`workflow-rehearse-${d.name}`}
                    className={WF_GHOST_SM}
                  >
                    {rehearsing === d.name ? (
                      <LoaderInline label="Starting…" />
                    ) : (
                      <>
                        <FlaskConical size={13} /> Rehearse
                      </>
                    )}
                  </button>
                  {!confirming && (
                    // v1.447.0 (calm sweep): the row's trash can, named
                    // "Delete <name>"; the press opens the same confirm below.
                    <IconButton
                      label={`Delete ${d.name}`}
                      tip={`Delete “${d.name}”`}
                      tone="danger"
                      icon={<Trash2 size={14} aria-hidden />}
                      onClick={() => void askDelete(d.name)}
                    />
                  )}
                </div>
                {rehearsals[d.name] && (
                  <div className="mt-1.5 min-w-0 pl-6">
                    <RehearsalReport
                      key={rehearsals[d.name].id}
                      id={rehearsals[d.name].id}
                      initial={rehearsals[d.name]}
                      onChange={(v) => setRehearsals((cur) => ({ ...cur, [d.name]: v }))}
                      onKept={() => reload()}
                      onClose={() =>
                        setRehearsals((cur) => {
                          const next = { ...cur };
                          delete next[d.name];
                          return next;
                        })
                      }
                    />
                  </div>
                )}
                {confirming && (
                  <div
                    className="mt-1.5 space-y-1.5 pl-6"
                    data-testid={`confirm-delete-${d.name}`}
                  >
                    <p className="text-[13px] text-tone-danger">
                      Delete “{d.name}”? This can’t be undone.
                    </p>
                    {refs === null && !refsFailed ? (
                      <p className="text-[12px] text-zinc-500">
                        <LoaderInline label="Checking what uses it…" />
                      </p>
                    ) : refsFailed ? (
                      <p className="text-[12px] text-tone-warn">
                        Couldn’t check whether a schedule or rule still uses
                        it. If one does, it will fail until re-pointed.
                      </p>
                    ) : refs && refs.length > 0 ? (
                      <p className="text-[12px] text-tone-warn">{referencesSentence(refs)}</p>
                    ) : (
                      <p className="text-[12px] text-zinc-500">
                        Nothing scheduled or automated uses it.
                      </p>
                    )}
                    <div className="-ml-2 flex items-center gap-1">
                      <button
                        type="button"
                        onClick={() => void confirmDelete(d.name)}
                        disabled={deleting === d.name}
                        className={WF_DANGER_SM}
                      >
                        {deleting === d.name ? (
                          <LoaderInline label="Deleting…" />
                        ) : (
                          <>
                            <Trash2 size={13} /> Delete workflow
                          </>
                        )}
                      </button>
                      <button
                        type="button"
                        onClick={cancelDelete}
                        disabled={deleting === d.name}
                        className={WF_GHOST_SM}
                      >
                        <X size={13} /> Cancel
                      </button>
                    </div>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {notice && <p className="mt-2 px-1 text-[12px] text-tone-success">{notice}</p>}
      {err && (
        <div className="mt-2">
          <ErrorNote>{err}</ErrorNote>
        </div>
      )}
    </CalmSection>
  );
}
