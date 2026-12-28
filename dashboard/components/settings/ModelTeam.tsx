"use client";

/**
 * SETTINGS › MODEL TEAM (v1.394.0, the long-jobs plan's Phase 5).
 *
 * The user's model team: every custom agent with one or more ROLES. Each row
 * says, in the team's words (lib/modelTeam), its model (the model menu's own
 * name through `modelPickWords` and the /models catalog), where it runs
 * (this PC / your network / cloud), its cost type (free / your plan / pay per
 * use) and its current usage — read from Iron-Proxy's CACHED snapshot only,
 * "Not known yet" when absent, never 0%. Its roles and its account are
 * edited right here (PATCH /agents/{name} — the one door every custom-agent
 * change takes); the agent's own card on the Agents page edits the roles too.
 *
 * **Make a starter team** shows a PREVIEW first (GET /team/starter): each
 * connected local model ticked, Claude Code and Codex unticked ("add to the
 * team"), pay-per-use models only with the switch. Nothing is made until
 * **Create** (POST /team/starter); with no model connected it says so and
 * makes nothing. An older daemon (no /team) renders one quiet line.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Users } from "lucide-react";
import { ApiError, get, patch, post } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import { useModels } from "@/lib/useModels";
import { modelPickTitle, modelPickWords } from "@/lib/onboarding";
import {
  costWords,
  decodeStarter,
  decodeTeam,
  findingsWords,
  HABIT_WORSE_WORDS,
  measureWords,
  notesWords,
  placeWords,
  recordWords,
  usageWords,
  type StarterPreview,
  type StarterRow,
  type TeamMember,
} from "@/lib/modelTeam";
import { agentsPath } from "@/lib/mission";
import type { ModelOption } from "@/lib/types";
import { Button, Card, ConfirmButton, ErrorNote, LoaderInline, SuccessNote } from "@/components/ui";
import { TeamRoleChecks } from "@/components/agents/TeamRoleChecks";
import { FixRequestButton } from "@/components/team/FixRequestButton";
import { LoadFailedLine } from "@/components/LoadFailedLine";

interface AccountRow {
  id: string;
  name: string;
  status: string;
}

function decodeAccounts(raw: unknown): Record<string, AccountRow[]> {
  const out: Record<string, AccountRow[]> = { claude: [], codex: [], grok: [] };
  const r = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  // v1.424.0 (D6): Grok's accounts too.
  for (const vendor of ["claude", "codex", "grok"]) {
    const rows = Array.isArray(r[vendor]) ? (r[vendor] as unknown[]) : [];
    for (const row of rows) {
      const x = row && typeof row === "object" ? (row as Record<string, unknown>) : null;
      if (!x || typeof x.id !== "string" || !x.id) continue;
      out[vendor].push({
        id: x.id,
        name: typeof x.name === "string" && x.name ? x.name : x.id,
        status: typeof x.status === "string" ? x.status : "",
      });
    }
  }
  return out;
}

/** The vendor a member's subscription model belongs to ("" = none). */
function vendorOf(m: Pick<TeamMember, "provider" | "cost" | "vendor">): string {
  return m.cost === "plan" ? m.vendor : "";
}

function modelLabel(provider: string, model: string, models: readonly ModelOption[]): string {
  if (!provider) return "The model of whoever hands it work";
  return modelPickWords({ provider, model }, models);
}

const RoleChecks = TeamRoleChecks;

function MemberRow({
  m,
  models,
  accounts,
  onChanged,
}: {
  m: TeamMember;
  models: readonly ModelOption[];
  accounts: Record<string, AccountRow[]>;
  onChanged: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const vendor = vendorOf(m);
  const choices = vendor ? accounts[vendor] ?? [] : [];
  // v1.394.0 review (the v1.393.0 lost-update lesson): the row draws what it
  // LAST SENT, not the last GET /team. A save answers before the reload
  // lands, so a second tick computed from the old answer sent the old roles
  // and dropped the first tick. What the daemon says is taken again once no
  // save of this row is out (the reload, or another window's change).
  const [roles, setRoles] = useState<string[]>(m.roles);
  const [account, setAccount] = useState(m.account);
  const pending = useRef(0);
  const genRef = useRef(0);
  const mountedRef = useRef(true);
  const serverRoles = m.roles.join(",");
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
    };
  }, []);
  const prevMemberNameRef = useRef(m.name);
  useEffect(() => {
    if (prevMemberNameRef.current === m.name) return;
    prevMemberNameRef.current = m.name;
    genRef.current += 1;
    pending.current = 0;
    setBusy(false);
    setError(null);
    setRoles(m.roles);
    setAccount(m.account);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [m.name]);
  useEffect(() => {
    if (pending.current === 0) setRoles(serverRoles ? serverRoles.split(",") : []);
  }, [serverRoles]);
  useEffect(() => {
    if (pending.current === 0) setAccount(m.account);
  }, [m.account]);

  async function save(body: Record<string, unknown>, undo: () => void) {
    if (pending.current > 0) return;
    const mine = genRef.current;
    pending.current += 1;
    setBusy(true);
    setError(null);
    try {
      await patch(`/agents/${encodeURIComponent(m.name)}`, body);
      if (mountedRef.current && genRef.current === mine) onChanged();
    } catch (err) {
      if (mountedRef.current && genRef.current === mine) {
        undo();
        setError(err instanceof ApiError ? err.message : String(err));
      }
    } finally {
      if (genRef.current === mine) {
        pending.current = Math.max(0, pending.current - 1);
        if (mountedRef.current && pending.current === 0) setBusy(false);
      }
    }
  }

  // v1.423.0 (Team notes): take an accepted habit back (the daemon writes
  // its TEAM-NOTES.md again — never over a hand edit) and read the team again.
  async function removeNote(id: string) {
    if (pending.current > 0) return;
    const mine = genRef.current;
    pending.current += 1;
    setBusy(true);
    setError(null);
    try {
      await post(`/team/notes/${encodeURIComponent(id)}/remove`);
      if (mountedRef.current && genRef.current === mine) onChanged();
    } catch (err) {
      if (mountedRef.current && genRef.current === mine) {
        setError(err instanceof ApiError ? err.message : String(err));
      }
    } finally {
      if (genRef.current === mine) {
        pending.current = Math.max(0, pending.current - 1);
        if (mountedRef.current && pending.current === 0) setBusy(false);
      }
    }
  }

  const where = [placeWords(m.place), costWords(m.cost)].filter(Boolean).join(" · ");
  return (
    <li
      data-testid={`team-member-${m.name}`}
      className="space-y-1.5 rounded-lg border border-white/[0.05] bg-white/[0.015] px-3 py-2.5"
    >
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        <span className="text-sm font-medium text-zinc-100">{m.name}</span>
        <span
          data-testid={`team-model-${m.name}`}
          className="text-[12px] text-zinc-300"
          title={m.provider ? modelPickTitle({ provider: m.provider, model: m.model }) : undefined}
        >
          {modelLabel(m.provider, m.model, models)}
        </span>
        {where ? (
          <span data-testid={`team-where-${m.name}`} className="text-[12px] text-zinc-500">
            {where}
          </span>
        ) : null}
        {m.available === false ? <span className="text-[12px] text-tone-warn">Not connected</span> : null}
        {m.paused ? <span className="text-[12px] text-tone-warn">Paused</span> : null}
      </div>
      {m.description ? <p className="text-[12px] text-zinc-500">{m.description}</p> : null}
      <p data-testid={`team-usage-${m.name}`} className="text-[12px] text-zinc-400">
        Usage: {usageWords(m)}
      </p>
      {/* v1.395.0: how its pieces went, per role — the record the team
          router reads (a local member goes first only on a good one). */}
      {recordWords(m) ? (
        <p
          data-testid={`team-record-${m.name}`}
          className="text-[12px] text-zinc-400"
          title="Passed = finished, and the reply's checks and any reviewer did not say no"
        >
          Record: {recordWords(m)}
        </p>
      ) : null}
      {/* v1.423.0 (Team notes): what became of the problems its reviewers
          named — nothing at all when every number is zero (or the daemon is
          older and sends none). */}
      {findingsWords(m.findings) ? (
        <p
          data-testid={`team-findings-${m.name}`}
          className="text-[12px] text-zinc-400"
          title="Confirmed = the lead said it was fixed and a later piece changed that file. First-pass approval = the replies where a reviewer approved this member's first piece."
        >
          {findingsWords(m.findings)}
        </p>
      ) : null}
      {/* v1.423.0 (Team notes, Phase 2): its WORKING HABITS — one quiet
          line ("Working habits: 2 · 1 suggested") with a way to its coach
          card, where a suggested habit is accepted or declined, and the
          accepted ones listed, each with a two-press Remove. Nothing at all
          when it has none and none waits (or the daemon is older). */}
      {notesWords(m.notes) && m.notes ? (
        <div data-testid={`team-notes-${m.name}`} className="space-y-1">
          <p className="text-[12px] text-zinc-400">
            <span data-testid={`team-notes-line-${m.name}`}>{notesWords(m.notes)}</span>
            {" · "}
            <a
              data-testid={`team-notes-link-${m.name}`}
              href={agentsPath({ kind: "team", agent: m.rosterName })}
              className="text-accent-soft hover:underline"
              title="Suggested habits are accepted or declined on this agent's coach card"
            >
              {m.notes.suggested ? "Review the suggestions" : "Open its card"}
            </a>
          </p>
          {m.notes.handEdited ? (
            <p data-testid={`team-notes-hand-${m.name}`} className="text-[12px] text-zinc-500">
              Its TEAM-NOTES.md was changed by hand, so Iron Jarvis keeps your text as it is.
            </p>
          ) : null}
          {m.notes.accepted.length ? (
            <ul className="space-y-1">
              {m.notes.accepted.map((n) => (
                <li
                  key={n.id}
                  data-testid={`team-note-${n.id}`}
                  className="flex items-start gap-2 text-[12px] text-zinc-300"
                >
                  <span className="min-w-0 flex-1">
                    <span className="block" title={`From ${n.findings} confirmed findings`}>
                      {n.text}
                    </span>
                    {/* v1.423.0 (Team notes, Phase 3): does the habit help?
                        ONE quiet line once both sides of its acceptance have
                        enough work (5 pieces each — never a number under
                        that), and an AMBER line when the member's work looks
                        worse since. Only said: the owner decides, with this
                        habit's own two-press Remove beside it — nothing
                        removes a habit by itself. */}
                    {measureWords(n.measure) ? (
                      <span
                        data-testid={`team-note-measure-${n.id}`}
                        className="block text-[12px] text-zinc-500"
                        title="The member's record over the same span of time before the habit was accepted (at most 30 days) and since. First-pass approval = replies where a reviewer approved its first piece; checks = the finish check's verdict."
                      >
                        {measureWords(n.measure)}
                      </span>
                    ) : null}
                    {n.measure?.worse ? (
                      <span data-testid={`team-note-worse-${n.id}`} className="block text-[12px] text-tone-warn">
                        {HABIT_WORSE_WORDS}
                      </span>
                    ) : null}
                  </span>
                  <ConfirmButton
                    variant="calm"
                    label="Remove"
                    confirmLabel="Remove?"
                    disabled={busy}
                    title="Stop showing this habit to the member"
                    onConfirm={() => removeNote(n.id)}
                  />
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
      <RoleChecks
        scope={m.name}
        value={roles}
        disabled={busy}
        onChange={(next) => {
          if (pending.current > 0) return;
          const before = roles;
          setRoles(next);
          void save({ roles: next }, () => setRoles(before));
        }}
      />
      {vendor ? (
        <label className="flex flex-wrap items-center gap-2 text-[12px] text-zinc-400">
          Account
          <select
            data-testid={`team-account-${m.name}`}
            aria-label={`Account for ${m.name}`}
            className="field max-w-xs text-xs"
            value={account}
            disabled={busy}
            onChange={(e) => {
              if (pending.current > 0) return;
              const before = account;
              const next = e.target.value;
              setAccount(next);
              void save({ account: next }, () => setAccount(before));
            }}
          >
            <option
              value=""
              title="In a coding session it runs on the session's account (or one of the session's account group); for other work the account manager picks one."
            >
              No account of its own
            </option>
            {account && !choices.some((c) => c.id === account) ? (
              <option value={account}>{m.accountName || "The account it was set to"}</option>
            ) : null}
            {choices.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
        </label>
      ) : null}
      {error ? <ErrorNote>{error}</ErrorNote> : null}
    </li>
  );
}

const GROUP_TITLES: Record<StarterRow["group"], string> = {
  local: "Your local models · free",
  subscription: "Your plans · add to the team",
  paid: "Pay per use · each use is billed",
};

interface StarterPick {
  ticked: boolean;
  name: string;
  roles: string[];
}

function StarterPanel({
  preview,
  models,
  busy,
  loading = false,
  onPaid,
  onCreate,
  onCancel,
}: {
  preview: StarterPreview;
  models: readonly ModelOption[];
  busy: boolean;
  loading?: boolean;
  onPaid: (on: boolean) => void;
  onCreate: (rows: { key: string; name: string; roles: string[] }[]) => void;
  onCancel: () => void;
}) {
  const [picks, setPicks] = useState<Record<string, StarterPick>>(() =>
    Object.fromEntries(preview.rows.map((r) => [r.key, { ticked: r.ticked, name: r.name, roles: r.roles }])),
  );
  const pickOf = (r: StarterRow): StarterPick => picks[r.key] ?? { ticked: r.ticked, name: r.name, roles: r.roles };
  const set = (key: string, next: Partial<StarterPick>, r: StarterRow) =>
    setPicks((prev) => ({ ...prev, [key]: { ...pickOf(r), ...prev[key], ...next } }));
  const ticked = preview.rows.filter((r) => !r.exists && pickOf(r).ticked);

  return (
    <div data-testid="team-starter" className="space-y-3 rounded-xl border border-white/[0.06] p-3">
      <p className="text-[12px] text-zinc-400">
        A preview: nothing is added until you press Create. Local models come first and cost nothing.
      </p>
      <label className="inline-flex items-center gap-2 text-[12px] text-zinc-300">
        <input
          type="checkbox"
          data-testid="team-starter-paid"
          checked={preview.paid}
          disabled={busy}
          onChange={(e) => onPaid(e.target.checked)}
        />
        Include pay-per-use models
        {!preview.paid && preview.paidAvailable ? (
          <span className="text-zinc-500">({preview.paidAvailable} connected)</span>
        ) : null}
      </label>
      {preview.rows.length === 0 ? (
        <p data-testid="team-starter-note" className="text-sm text-zinc-400">
          {preview.note || "No model is connected yet."}
        </p>
      ) : (
        (["local", "subscription", "paid"] as const).map((group) => {
          const rows = preview.rows.filter((r) => r.group === group);
          if (!rows.length) return null;
          return (
            <div key={group} className="space-y-1.5">
              <p className="text-[11px] font-medium uppercase tracking-wide text-zinc-500">{GROUP_TITLES[group]}</p>
              <ul className="space-y-1.5">
                {rows.map((r) => {
                  const p = pickOf(r);
                  return (
                    <li
                      key={r.key}
                      data-testid={`team-starter-row-${r.key}`}
                      className="space-y-1 rounded-lg border border-white/[0.05] px-3 py-2"
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <input
                          type="checkbox"
                          aria-label={`Add ${modelPickWords({ provider: r.provider, model: r.model }, models)} to the team`}
                          data-testid={`team-starter-tick-${r.key}`}
                          checked={!r.exists && p.ticked}
                          disabled={busy || !!r.exists}
                          onChange={(e) => set(r.key, { ticked: e.target.checked }, r)}
                        />
                        <span className="text-[13px] text-zinc-100">
                          {modelPickWords({ provider: r.provider, model: r.model, name: r.label || undefined }, models)}
                        </span>
                        <span className="text-[12px] text-zinc-500">
                          {[placeWords(r.place), costWords(r.cost)].filter(Boolean).join(" · ")}
                        </span>
                      </div>
                      {r.exists ? (
                        <p className="text-[12px] text-zinc-500">Already on the team as {r.exists}.</p>
                      ) : (
                        <>
                          <label className="flex items-center gap-2 text-[12px] text-zinc-400">
                            Name
                            <input
                              className="field max-w-[14rem] text-xs"
                              data-testid={`team-starter-name-${r.key}`}
                              value={p.name}
                              disabled={busy || !p.ticked}
                              onChange={(e) => set(r.key, { name: e.target.value }, r)}
                            />
                          </label>
                          <RoleChecks
                            scope={`starter-${r.key}`}
                            value={p.roles}
                            disabled={busy || !p.ticked}
                            onChange={(roles) => set(r.key, { roles }, r)}
                          />
                        </>
                      )}
                    </li>
                  );
                })}
              </ul>
            </div>
          );
        })
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="primary"
          size="sm"
          data-testid="team-starter-create"
          disabled={busy || loading || ticked.length === 0}
          onClick={() => onCreate(ticked.map((r) => ({ key: r.key, name: pickOf(r).name, roles: pickOf(r).roles })))}
        >
          {busy ? "Creating…" : loading ? "Updating…" : ticked.length ? `Create (${ticked.length})` : "Create"}
        </Button>
        <Button size="sm" onClick={onCancel} disabled={busy}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

export function ModelTeam() {
  const team = useApi<unknown>("/team");
  const accountsApi = useApi<unknown>("/build/accounts");
  const { models } = useModels();
  const [preview, setPreview] = useState<StarterPreview | null>(null);
  const [loadingPreview, setLoadingPreview] = useState(false);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const reloadTeam = team.reload;
  const previewSeqRef = useRef(0);
  const creatingRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      previewSeqRef.current += 1;
    };
  }, []);

  const view = useMemo(() => decodeTeam(team.data), [team.data]);
  const accounts = useMemo(() => decodeAccounts(accountsApi.data), [accountsApi.data]);

  const openPreview = useCallback(async (paid: boolean) => {
    const seq = ++previewSeqRef.current;
    setLoadingPreview(true);
    setError(null);
    setDone(null);
    try {
      const next = decodeStarter(await get(`/team/starter${paid ? "?paid=1" : ""}`));
      if (!mountedRef.current || seq !== previewSeqRef.current) return;
      setPreview(next);
    } catch (err) {
      if (!mountedRef.current || seq !== previewSeqRef.current) return;
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      if (mountedRef.current && seq === previewSeqRef.current) setLoadingPreview(false);
    }
  }, []);

  async function create(rows: { key: string; name: string; roles: string[] }[]) {
    if (creatingRef.current || !preview) return;
    creatingRef.current = true;
    setCreating(true);
    setError(null);
    try {
      const out = (await post("/team/starter", { rows, paid: preview.paid })) as {
        created?: unknown;
        skipped?: unknown;
      };
      if (!mountedRef.current) return;
      const created = Array.isArray(out?.created) ? out.created.filter((n) => typeof n === "string") : [];
      const skipped = Array.isArray(out?.skipped) ? out.skipped.length : 0;
      setDone(
        `Added ${created.length} to the team${created.length ? `: ${created.join(", ")}` : ""}.` +
          (skipped ? ` ${skipped} could not be added.` : ""),
      );
      setPreview(null);
      reloadTeam();
    } catch (err) {
      if (mountedRef.current) setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      creatingRef.current = false;
      if (mountedRef.current) setCreating(false);
    }
  }

  if (team.error && team.error.status === 404) {
    return <p className="text-sm text-zinc-500">This version of Iron Jarvis has no model team yet.</p>;
  }

  return (
    <Card title={`Model team${view.members.length ? ` · ${view.members.length}` : ""}`} icon={<Users size={15} />}>
      <div data-testid="model-team" className="space-y-3">
        <p className="text-[12px] leading-relaxed text-zinc-500">
          Agents with one or more roles. When a coding session or an objective hands out a piece of work, the
          planner sees each member&apos;s model, where it runs, what it costs and how much of its plan it has used.
          The model you talk to stays the one you picked.
        </p>
        <FixRequestButton />
        {team.loading && !team.data ? <LoaderInline /> : null}
        {team.error ? (
          <LoadFailedLine
            thing="The model team"
            error={team.error}
            onRetry={reloadTeam}
            testId="model-team-failed"
          />
        ) : null}
        {team.data && view.members.length === 0 ? (
          <p data-testid="team-empty" className="text-sm text-zinc-400">
            No one is on the team yet. Make a starter team from the models you have connected, or give any
            agent a role on the Agents page.
          </p>
        ) : null}
        {view.members.length ? (
          <ul className="space-y-2">
            {view.members.map((m) => (
              <MemberRow key={m.name} m={m} models={models} accounts={accounts} onChanged={reloadTeam} />
            ))}
          </ul>
        ) : null}
        {done ? <SuccessNote>{done}</SuccessNote> : null}
        {error ? <ErrorNote>{error}</ErrorNote> : null}
        {preview ? (
          <StarterPanel
            // No key on the switch: turning pay per use on keeps what was
            // already ticked, named and given roles (new rows start as offered).
            preview={preview}
            models={models}
            busy={creating}
            loading={loadingPreview}
            onPaid={(on) => void openPreview(on)}
            onCreate={(rows) => void create(rows)}
            onCancel={() => {
              previewSeqRef.current += 1;
              setLoadingPreview(false);
              setPreview(null);
            }}
          />
        ) : (
          <Button
            data-testid="team-starter-open"
            size="sm"
            disabled={loadingPreview}
            onClick={() => void openPreview(false)}
          >
            {loadingPreview ? "Looking at your models…" : "Make a starter team"}
          </Button>
        )}
      </div>
    </Card>
  );
}
