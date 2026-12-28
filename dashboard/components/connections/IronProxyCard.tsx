"use client";

/**
 * Iron-Proxy on the Connections page (v1.301.0).
 *
 * Iron-Proxy is the ACCOUNT MANAGER: which Claude / Codex / Grok accounts
 * exist, the order they are tried in, which one is parked until when. Iron
 * Jarvis keeps its own adapters and runs each call AS the first usable account
 * of that provider; a limit moves to the next account of the SAME provider,
 * never to another provider. The Iron-Proxy token never reaches this page —
 * every call goes through the daemon's `/iron-proxy` routes.
 *
 * Renders NOTHING when the daemon answers 404 (an older daemon without the
 * routes) or is offline (the page's OfflineHint owns that).
 *
 * v1.393.0 (the long-jobs plan's Phase 4): each Claude Code / Codex account
 * row has a GROUP choice. Accounts in one group can take over a coding
 * session from each other when one reaches its limit (same vendor only);
 * work and personal accounts belong in different groups. The groups are Iron
 * Jarvis's own setting (`account_groups`, saved through the one settings
 * writer — `PUT /settings/values`), never Iron-Proxy's. No groups by default.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import {
  ArrowDown,
  ArrowUp,
  Laptop,
  LogIn,
  Play,
  Plus,
  Power,
  RefreshCw,
  SquareTerminal,
  TriangleAlert,
  Users,
} from "lucide-react";
import { post, patch, del, put } from "@/lib/api";
import { useApi, type ApiState } from "@/lib/useApi";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import { Badge, Card, ConfirmButton, ErrorNote, LoaderInline, SuccessNote } from "@/components/ui";
import {
  ADDABLE_PROVIDERS,
  DEFAULT_USED_BY,
  GROUP_HELP,
  GROUP_NAME_MAX,
  GROUP_PROVIDERS,
  adoptable,
  claudeSetupLine,
  sharedLoginLines,
  SHARED_LOGIN_FIX,
  createdId,
  decodeGroups,
  groupAccounts,
  type AccountGroups,
  groupOf,
  withAccountInGroup,
  isSnapshot,
  movedIds,
  providerLabel,
  stateChip,
  terminalsHref,
  usageLine,
  windowUsedLine,
  type IronProxyAccount,
  type IronProxySnapshot,
} from "@/lib/ironProxy";
import { CLI_ACCOUNT_PROVIDER, openedPaneId } from "@/lib/paneAccounts";
import { CALM_ACTION, CALM_ICON_ACTION } from "@/components/connections/endpointChip";
import { UsageRefresh } from "@/components/accounts/UsageRefresh";
import { DisabledNote } from "@/components/DisabledNote";

/** v1.330.0 (calm M3): ONE look per account row. Every secondary action
 *  (Sign in on a signed-in account, Check again, Open in Build, Unpark, the
 *  arrows, Disable, Use this PC's login, Add account) is the calm action,
 *  the same quiet ghost as the calm Remove beside it. A signed-out account's
 *  Sign in, and "Sign in now" after adding one, stay the accent outline: the
 *  one thing that account needs from the user. Both are 28px tall at least. */
const SIGN_IN_PRIMARY = "btn-soft min-h-7 px-2.5 py-1 text-xs";

/** The providers whose accounts a Build pane can start a CLI on (v1.302.0). */
const BUILD_PROVIDERS = new Set(Object.values(CLI_ACCOUNT_PROVIDER));

/** How often the card re-reads `GET /iron-proxy` while on screen. */
export const IRON_PROXY_POLL_MS = 5000;
/** How often the card re-reads the FULL view, whose `discovered` list makes
 *  Iron-Proxy run every vendor CLI's status command (v1.302.0, review F3).
 *  The 5 s poll is the light read (`?discover=0`: same shape, no CLI checks). */
export const IRON_PROXY_DISCOVER_POLL_MS = 30_000;
/** The light read: status + accounts, `discovered: []`, no CLI runs. */
export const IRON_PROXY_LIGHT_PATH = "/iron-proxy?discover=0";
/** …and while it waits for a just-enabled Iron-Proxy to answer "running". */
export const IRON_PROXY_STARTING_POLL_MS = 1000;
/** Give up showing "Starting…" after this long (the daemon's own start wait is
 *  ~10 s and it records a reason in status.error when it fails). */
const STARTING_GIVE_UP_MS = 30_000;

/** v1.303.3: after Sign in, how often the card re-reads the light view, and
 *  for how long — so the chip flips to Ready without a reload. */
export const IRON_PROXY_SIGNIN_POLL_MS = 1000;
export const SIGNIN_WATCH_MS = 3 * 60_000;

/** The account whose sign-in the user started, kept per WINDOW: Sign in
 *  opens Build (this card unmounts), and the watch resumes when the user
 *  comes back to Connections within the 3 minutes. */
let signInWatch: { id: string; title: string; until: number } | null = null;

/** Test seam. */
export function resetSignInWatch() {
  signInWatch = null;
}

/** The account's status out of `POST …/check`'s answer (the account itself,
 *  or wrapped as `account` / `profile`, or a bare `{status}`). */
export function checkedStatus(res: unknown): string | null {
  if (!res || typeof res !== "object") return null;
  const r = res as Record<string, unknown>;
  const pick = (o: unknown): string | null => {
    if (!o || typeof o !== "object") return null;
    const x = o as Record<string, unknown>;
    const st = x.state as Record<string, unknown> | undefined;
    if (st && typeof st.status === "string") return st.status;
    return typeof x.status === "string" ? x.status : null;
  };
  return pick(r) ?? pick(r.account) ?? pick(r.profile);
}

/** The daemon's "the running Iron-Proxy is too old" sentence. */
export function isOutdatedError(error: string | null | undefined): boolean {
  return !!error && /older than|too old|outdated/i.test(error);
}

const enc = encodeURIComponent;

/**
 * A poll that never STACKS (v1.303.3 review): a tick is skipped while the
 * previous read of the same path is still in flight. `usePolledApi` starts a
 * new GET every tick regardless, and while Iron-Proxy was being replaced one
 * read took seconds — at the 1 s sign-in cadence that queued 10–15 GETs and
 * used up the browser's six connections to the daemon, stalling every other
 * page request. Otherwise it is `usePolledApi`: paused while the window is
 * hidden, one re-read on the hidden→visible edge, `reload()` still immediate.
 */
export function useSerialPolledApi<T>(path: string, intervalMs: number): ApiState<T> {
  const [tick, setTick] = useState(0);
  const state = useApi<T>(path, [tick]);
  const loadingRef = useRef(state.loading);
  loadingRef.current = state.loading;
  useVisibleInterval(() => {
    if (!loadingRef.current) setTick((t) => t + 1);
  }, intervalMs);
  return state;
}

function errText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/** v1.353.0 (G66): the card says what the feature IS before its brand —
 *  "Iron-Proxy accounts" named a product a new user had never heard of. */
export const CARD_TITLE = "Several accounts (Iron-Proxy)";
/** What happens with the switch off, in words (it said "each CLI's own
 *  sign-in", which assumed the reader knew what a CLI sign-in is). */
export const OFF_WORDS =
  "Off. Claude Code, Codex and Grok each use the one account they're signed in with on this PC.";

export function IronProxyCard() {
  // `waiting` = the user switched it on and we have not yet seen a snapshot
  // taken AFTER that POST that says running (or says why not).
  const [waiting, setWaiting] = useState(false);
  // v1.303.3: the sign-in the user started (survives leaving the page).
  const [watch, setWatch] = useState(() =>
    signInWatch && signInWatch.until > Date.now() ? signInWatch : null,
  );
  const [signedIn, setSignedIn] = useState<string | null>(null);
  // v1.302.0 (review F3): status + accounts come from the LIGHT read every
  // 5 s (1 s while starting); only `discovered` needs the full view, which
  // makes Iron-Proxy run each vendor CLI's status command — every 30 s.
  const light = useSerialPolledApi<IronProxySnapshot>(
    IRON_PROXY_LIGHT_PATH,
    waiting
      ? IRON_PROXY_STARTING_POLL_MS
      : watch
        ? IRON_PROXY_SIGNIN_POLL_MS
        : IRON_PROXY_POLL_MS,
  );
  const full = useSerialPolledApi<IronProxySnapshot>("/iron-proxy", IRON_PROXY_DISCOVER_POLL_MS);
  const live = isSnapshot(light.data) ? light.data : full.data;
  const error = isSnapshot(live) ? null : light.error ?? full.error;
  const data = useMemo(() => {
    if (!isSnapshot(live)) return live;
    if (live === full.data || !isSnapshot(full.data)) return live;
    return { ...live, discovered: full.data.discovered ?? live.discovered ?? [] };
  }, [live, full.data]);
  const reloadLight = light.reload;
  const reloadFull = full.reload;
  const reload = () => {
    reloadLight();
    reloadFull();
  };
  // The snapshot object held when the enable POST returned: only a NEWER one
  // may end the wait (the held one predates the start).
  const staleRef = useRef<unknown>(null);
  useEffect(() => {
    if (!waiting || !isSnapshot(live) || live === staleRef.current) return;
    if (live.status.running || live.status.error) setWaiting(false);
  }, [waiting, live]);
  useEffect(() => {
    if (!waiting) return;
    const t = setTimeout(() => setWaiting(false), STARTING_GIVE_UP_MS);
    return () => clearTimeout(t);
  }, [waiting]);
  // v1.303.3: the watched account left "needs sign-in" -> say so ONCE, stop.
  useEffect(() => {
    if (!watch || !isSnapshot(live)) return;
    const a = (live.accounts ?? []).find((x) => x.id === watch.id);
    const s = a?.state?.status;
    if (s === "ready" || s === "active") {
      setSignedIn(`Signed in. ${a?.title ?? watch.title} is ready.`);
      signInWatch = null;
      setWatch(null);
    }
  }, [watch, live]);
  useEffect(() => {
    if (!watch) return;
    const t = setTimeout(() => {
      signInWatch = null;
      setWatch(null);
    }, Math.max(0, watch.until - Date.now()));
    return () => clearTimeout(t);
  }, [watch]);

  if (error?.status === 404) return null; // older daemon: no Iron-Proxy routes
  if (!isSnapshot(data)) {
    if (!error || error.status === 0) return null; // loading / offline
    return (
      <div id="iron-proxy-card">
        <Card title={CARD_TITLE} icon={<Users size={15} />}>
          <LoadFailedLine thing="Your accounts" error={error} onRetry={reload} testId="iron-proxy-failed" />
        </Card>
      </div>
    );
  }
  return (
    <IronProxyBody
      snap={data}
      waiting={waiting}
      onEnablePosted={() => {
        staleRef.current = live;
        setWaiting(true);
      }}
      onEnableFailed={() => setWaiting(false)}
      reload={reload}
      signedIn={signedIn}
      onSignInStarted={(id, title) => {
        signInWatch = { id, title, until: Date.now() + SIGNIN_WATCH_MS };
        setSignedIn(null);
        setWatch(signInWatch);
      }}
      onClearSignedIn={() => setSignedIn(null)}
    />
  );
}

/** Mounted only once a real snapshot is in hand, so `useRouter` is never
 *  called on a page/test that has no Iron-Proxy (an older daemon). */
function IronProxyBody({
  snap,
  waiting,
  onEnablePosted,
  onEnableFailed,
  reload,
  signedIn = null,
  onSignInStarted,
  onClearSignedIn,
}: {
  snap: IronProxySnapshot;
  waiting: boolean;
  onEnablePosted: () => void;
  onEnableFailed: () => void;
  reload: () => void;
  /** v1.303.3: "Signed in — <title> is ready.", shown once. */
  signedIn?: string | null;
  onSignInStarted?: (id: string, title: string) => void;
  onClearSignedIn?: () => void;
}) {
  const router = useRouter();
  const { status } = snap;
  const accounts = snap.accounts ?? [];
  const groups = groupAccounts(accounts);
  const toAdopt = adoptable(snap.discovered ?? [], accounts);
  const usedBy = { ...DEFAULT_USED_BY, ...(snap.providers_used_by_jarvis ?? {}) };
  const setupLine = claudeSetupLine(snap);
  const sharedLines = sharedLoginLines(snap);
  // v1.393.0 review: the groups this card SAVED, held until a newer answer
  // arrives (`over` = the answer they were saved over). A second pick made
  // before the re-read landed was computed from the old answer and saved
  // over the first one (and the first select snapped back meanwhile).
  const [savedGroups, setSavedGroups] = useState<{ groups: AccountGroups; over: unknown } | null>(null);
  // v1.393.0: the user's account groups (null = an older daemon: no choice).
  const answerGroups = snap.account_groups === undefined ? null : decodeGroups(snap.account_groups);
  const accountGroups =
    answerGroups && savedGroups && savedGroups.over === snap.account_groups ? savedGroups.groups : answerGroups;
  const groupNames = accountGroups ? Object.keys(accountGroups) : [];
  const groupable = (a: IronProxyAccount) => a.lane === "cli" && GROUP_PROVIDERS.has(a.provider);

  const [busy, setBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const [addProvider, setAddProvider] = useState<string>(ADDABLE_PROVIDERS[0]);
  const [addTitle, setAddTitle] = useState("");
  const [added, setAdded] = useState<{ id: string; title: string } | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  /** One request at a time; the daemon's `detail` sentence on failure. */
  async function run(key: string, fn: () => Promise<void>): Promise<boolean> {
    if (busyRef.current) return false;
    busyRef.current = true;
    setBusy(key);
    setActionError(null);
    setNote(null);
    onClearSignedIn?.();
    try {
      await fn();
      return mountedRef.current;
    } catch (err) {
      if (mountedRef.current) setActionError(errText(err));
      return false;
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(null);
    }
  }

  async function toggle() {
    if (busyRef.current) return;
    if (status.enabled || waiting) {
      setStopping(true);
      const ok = await run("toggle", async () => {
        await post("/iron-proxy/disable");
      });
      if (!mountedRef.current) return;
      if (ok || !busyRef.current) {
        onEnableFailed(); // stop waiting either way
        setStopping(false);
        reload();
      }
      return;
    }
    const ok = await run("toggle", async () => {
      await post("/iron-proxy/enable");
    });
    if (!mountedRef.current) return;
    if (ok) onEnablePosted();
    else onEnableFailed();
    reload();
  }

  async function signIn(id: string) {
    await run(`${id}:signin`, async () => {
      const res = await post<{ terminal_id?: string; name?: string }>(
        `/iron-proxy/accounts/${enc(id)}/signin`,
      );
      if (!res?.terminal_id) throw new Error("Iron Jarvis did not open a sign-in terminal.");
      if (!mountedRef.current) return;
      // v1.303.3: watch a signed-out account so its chip flips to Ready on
      // its own (an account that is already usable has nothing to wait for).
      const acc = accounts.find((a) => a.id === id);
      if (acc?.state?.status === "unauthenticated") onSignInStarted?.(id, acc.title);
      router.push(terminalsHref(res.terminal_id));
    });
  }

  /** v1.303.3: ask Iron-Proxy to re-check one account's login now. */
  async function checkAgain(id: string, title: string) {
    let status: string | null = null;
    const ok = await run(`${id}:check`, async () => {
      status = checkedStatus(await post<unknown>(`/iron-proxy/accounts/${enc(id)}/check`));
    });
    if (!ok) return;
    reload();
    if (status === "unauthenticated") {
      setActionError("Still not signed in. Finish the login in the Sign in terminal.");
    } else if (status === "ready" || status === "active") {
      setNote(`Signed in. ${title} is ready.`);
    }
  }

  /** v1.302.0: start this account's CLI in a NEW Build pane and go there. */
  async function openInBuild(id: string) {
    await run(`${id}:open`, async () => {
      const res = await post<unknown>(`/iron-proxy/accounts/${enc(id)}/open`);
      const paneId = openedPaneId(res);
      if (!paneId) throw new Error("Iron Jarvis did not open a Build terminal.");
      if (!mountedRef.current) return;
      router.push(terminalsHref(paneId));
    });
  }

  async function act(key: string, fn: () => Promise<unknown>, done?: string) {
    const ok = await run(key, async () => {
      await fn();
    });
    if (ok && done) setNote(done);
    if (ok) reload();
  }

  /** v1.510.0 (second review A1): remove an account. The daemon moves its
   *  folder (sign-in and conversations) to Iron Jarvis's trash first; its
   *  sentence says where, and is shown as is. */
  async function removeAccount(a: IronProxyAccount) {
    let words: string | null = null;
    const ok = await run(`${a.id}:remove`, async () => {
      words = removedWords(await del<unknown>(`/iron-proxy/accounts/${enc(a.id)}`));
    });
    if (!ok) return;
    setNote(words ?? `Removed “${a.title}”.`);
    reload();
  }

  /** v1.393.0: put an account in a group (null = in no group) — one save of
   *  the whole setting through the one writer; the daemon's sentence on a
   *  refusal. */
  async function setGroup(a: IronProxyAccount, name: string | null) {
    if (!accountGroups) return;
    const next = withAccountInGroup(accountGroups, a.id, name);
    const into = groupOf(next, a.id);
    const over = snap.account_groups;
    await act(
      `${a.id}:group`,
      async () => {
        await put("/settings/values", { values: { account_groups: next } });
        if (!mountedRef.current) return;
        setSavedGroups({ groups: next, over });
      },
      into ? `${a.title} is in the “${into}” group.` : `${a.title} is in no group.`,
    );
  }

  async function addAccount() {
    const title = addTitle.trim();
    if (!title) return;
    let id: string | null = null;
    const ok = await run("add", async () => {
      const res = await post<unknown>("/iron-proxy/accounts", { provider: addProvider, title });
      id = createdId(res);
    });
    if (!ok) return;
    setAddTitle("");
    setAdded(id ? { id, title } : null);
    if (!id) setNote(`Added “${title}”. Sign it in from its row below.`);
    reload();
  }

  const starting = waiting || (status.enabled && !status.running && !status.error);
  const checked = stopping ? false : waiting || status.enabled;
  const anyBusy = busy !== null;

  const toggleEl = (
    <div className="flex items-center gap-2">
      <span className="text-[11px] text-zinc-500">
        {starting ? "Starting…" : status.running ? "On" : "Off"}
      </span>
      <button
        id="iron-proxy-toggle"
        type="button"
        role="switch"
        aria-checked={checked}
        aria-label="Use several accounts"
        disabled={anyBusy}
        onClick={toggle}
        className={`relative h-6 w-11 shrink-0 rounded-full border transition-colors disabled:opacity-60 ${
          checked ? "border-accent/40 bg-accent/30" : "border-white/10 bg-white/[0.05]"
        }`}
      >
        <span
          className={`absolute top-1/2 h-4 w-4 -translate-y-1/2 rounded-full transition-all ${
            checked ? "left-[1.6rem] bg-accent shadow-glow-sm" : "left-1 bg-zinc-400"
          }`}
        />
      </button>
    </div>
  );

  return (
    <div id="iron-proxy-card">
      <Card title={CARD_TITLE} icon={<Users size={15} />} right={toggleEl}>
        {/* Status line */}
        <div data-testid="iron-proxy-status" className="text-xs text-zinc-400">
          {status.running ? (
            <span className="flex flex-wrap items-center gap-1.5">
              <span className="h-1.5 w-1.5 rounded-full bg-tone-success" />
              <span className="font-medium text-tone-success">Running</span>
              <span className="text-zinc-500">
                · {status.owned ? "started by Iron Jarvis" : "already running on this PC"}
                {status.version ? ` · v${status.version.replace(/^v/, "")}` : ""}
              </span>
            </span>
          ) : starting ? (
            <LoaderInline label="Starting…" />
          ) : status.enabled && status.error ? null : (
            <span className="text-zinc-500">
              {OFF_WORDS}
            </span>
          )}
        </div>

        {status.running && isOutdatedError(status.error) && (
          <div
            id="iron-proxy-outdated"
            role="alert"
            className="mt-3 flex items-start gap-2 rounded-xl border border-tone-warn/25 bg-tone-warn/[0.06] px-3 py-2.5 text-sm text-zinc-200"
          >
            <TriangleAlert size={16} className="mt-0.5 shrink-0 text-tone-warn" />
            <div>
              <div className="font-medium text-tone-warn">{status.error}</div>
              <div className="mt-0.5 text-xs text-zinc-400">
                Until then Iron Jarvis cannot pick accounts through it: Build&apos;s “as &lt;account&gt;”
                launches and account switching are refused.
              </div>
            </div>
          </div>
        )}
        {status.running && status.error && !isOutdatedError(status.error) && (
          <div className="mt-3">
            <ErrorNote>{status.error}</ErrorNote>
          </div>
        )}
        {status.enabled && !status.running && !waiting && status.error && (
          <div className="mt-3">
            <ErrorNote>{status.error}</ErrorNote>
          </div>
        )}
        {actionError && actionError !== status.error && (
          <div className="mt-3">
            <ErrorNote>{actionError}</ErrorNote>
          </div>
        )}
        {note && (
          <div className="mt-3">
            <SuccessNote>{note}</SuccessNote>
          </div>
        )}
        {signedIn && !note && (
          <div className="mt-3" data-testid="iron-proxy-signed-in">
            <SuccessNote>{signedIn}</SuccessNote>
          </div>
        )}
        {added && (
          <div className="mt-3 flex flex-wrap items-center gap-2 rounded-xl border border-tone-success/25 bg-tone-success/[0.06] px-3 py-2 text-sm text-tone-success">
            <span>Added “{added.title}”. Sign it in to use it.</span>
            <button
              type="button"
              className={SIGN_IN_PRIMARY}
              disabled={anyBusy}
              onClick={() => {
                const id = added.id;
                setAdded(null);
                void signIn(id);
              }}
            >
              <LogIn size={13} /> Sign in now
            </button>
          </div>
        )}

        {status.running && (
          <div className="mt-4 space-y-4">
            {groups.length === 0 && (
              <p className="text-xs text-zinc-500">
                No accounts yet. Add one below, or use this PC&apos;s existing login.
              </p>
            )}
            {groups.map((g) => {
              const ids = g.accounts.map((a) => a.id);
              return (
                <div key={g.provider} data-testid={`iron-proxy-group-${g.provider}`}>
                  <div className="mb-1.5 flex items-baseline gap-2">
                    <span className="text-[11px] font-medium uppercase tracking-[0.12em] text-zinc-400">
                      {providerLabel(g.provider)}
                    </span>
                    <span className="text-[11px] text-zinc-600">
                      {usedBy[g.provider]
                        ? `Iron Jarvis's ${usedBy[g.provider]} runs as these, top first`
                        : "Not used by Iron Jarvis"}
                    </span>
                  </div>
                  {g.provider === "anthropic" && setupLine ? (
                    // v1.424.0 (audit D4): whether Claude Code on these accounts
                    // starts with your MCP servers, skills and commands.
                    <p
                      data-testid="iron-proxy-claude-setup"
                      data-on={setupLine.on ? "true" : "false"}
                      className="mb-1.5 text-[11px] leading-relaxed text-zinc-500"
                    >
                      {setupLine.words}
                    </p>
                  ) : null}
                  {g.provider === "anthropic" && sharedLines.length ? (
                    // v1.427.3 (a USER BUG): two accounts holding one Claude
                    // login looked like spare usage and were not.
                    <div
                      data-testid="iron-proxy-shared-login"
                      role="status"
                      className="mb-1.5 text-[11px] leading-relaxed text-tone-warn"
                    >
                      {sharedLines.map((line) => (
                        <p key={line}>{line}</p>
                      ))}
                      <p className="text-zinc-400">{SHARED_LOGIN_FIX}</p>
                    </div>
                  ) : null}
                  <div className="divide-y divide-white/[0.06] rounded-xl border border-white/[0.06] bg-white/[0.02]">
                    {g.accounts.map((a, i) => (
                      <AccountRow
                        key={a.id}
                        a={a}
                        first={i === 0}
                        last={i === g.accounts.length - 1}
                        busy={anyBusy}
                        onSignIn={() => signIn(a.id)}
                        onCheck={() => checkAgain(a.id, a.title)}
                        onOpen={() => openInBuild(a.id)}
                        onUnpark={() =>
                          act(`${a.id}:unpark`, () => post(`/iron-proxy/accounts/${enc(a.id)}/unpark`))
                        }
                        onMove={(dir) =>
                          act(`${a.id}:move`, () =>
                            post("/iron-proxy/accounts/reorder", {
                              provider: g.provider,
                              ids: movedIds(ids, i, dir),
                            }),
                          )
                        }
                        onEnable={() =>
                          act(`${a.id}:enable`, () =>
                            patch(`/iron-proxy/accounts/${enc(a.id)}`, { enabled: !a.enabled }),
                          )
                        }
                        onSignOut={() =>
                          act(
                            `${a.id}:signout`,
                            () => post(`/iron-proxy/accounts/${enc(a.id)}/signout`),
                            signedOutWords(a.title),
                          )
                        }
                        onUsageRead={reload}
                        onRemove={() => removeAccount(a)}
                        group={accountGroups && groupable(a) ? groupOf(accountGroups, a.id) : null}
                        groupNames={groupNames}
                        onGroup={(name) => void setGroup(a, name)}
                      />
                    ))}
                  </div>
                </div>
              );
            })}

            {accountGroups && accounts.some(groupable) ? (
              <p data-testid="iron-proxy-group-help" className="text-[11px] leading-relaxed text-zinc-500">
                {GROUP_HELP}
              </p>
            ) : null}

            {toAdopt.length > 0 && (
              <div className="space-y-1.5">
                {toAdopt.map((d) => (
                  <div
                    key={`${d.provider}:${d.home}`}
                    data-testid={`iron-proxy-discovered-${d.provider}`}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-dashed border-white/10 px-3 py-2"
                  >
                    <div className="min-w-0 text-xs">
                      <div className="text-zinc-200">
                        {providerLabel(d.provider)} is already signed in on this PC
                        {d.signed_in ? "" : " (its CLI says it is signed out)"}
                      </div>
                      <div className="truncate font-mono text-[10px] text-zinc-600">{d.home}</div>
                    </div>
                    <button
                      type="button"
                      className={CALM_ACTION}
                      disabled={anyBusy}
                      onClick={() =>
                        act(
                          `adopt:${d.home}`,
                          () =>
                            post("/iron-proxy/accounts/adopt", {
                              provider: d.provider,
                              home: d.home,
                              ...(d.title ? { title: d.title } : {}),
                            }),
                          `Now using this PC's ${providerLabel(d.provider)} login.`,
                        )
                      }
                    >
                      <Laptop size={13} /> Use this PC&apos;s login
                    </button>
                  </div>
                ))}
              </div>
            )}

            <form
              className="flex flex-wrap items-center gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                void addAccount();
              }}
            >
              <select
                aria-label="Provider"
                value={addProvider}
                onChange={(e) => setAddProvider(e.target.value)}
                className="field w-auto text-xs"
              >
                {ADDABLE_PROVIDERS.map((p) => (
                  <option key={p} value={p}>
                    {providerLabel(p)}
                  </option>
                ))}
              </select>
              <input
                aria-label="Account name"
                value={addTitle}
                onChange={(e) => setAddTitle(e.target.value)}
                placeholder="Name, e.g. Work Claude"
                className="field min-w-[10rem] flex-1 text-xs"
              />
              <button
                type="submit"
                disabled={anyBusy || !addTitle.trim()}
                className={CALM_ACTION}
              >
                {busy === "add" ? <LoaderInline label="Adding…" /> : (
                  <>
                    <Plus size={13} /> Add account
                  </>
                )}
              </button>
            </form>
          </div>
        )}

        <p className="mt-4 text-[11px] leading-relaxed text-zinc-600">
          When this is on, Iron Jarvis&apos;s Claude, Codex and Grok calls run as the first usable
          account of that provider. A limit moves the call to the next account of the SAME
          provider, never to another provider. API-key accounts are managed in Iron-Proxy, but
          Iron Jarvis keeps using its own keys.
        </p>
        <p id="iron-proxy-build-help" className="mt-1.5 text-[11px] leading-relaxed text-zinc-600">
          How accounts work in Build: a terminal keeps the account it started on. Read
          “Several accounts in Build” in the Handbook (Help → Guides).
        </p>
      </Card>
    </div>
  );
}

function AccountRow({
  a,
  first,
  last,
  busy,
  onSignIn,
  onCheck,
  onOpen,
  onUnpark,
  onMove,
  onEnable,
  onSignOut,
  onRemove,
  onUsageRead,
  group = null,
  groupNames = [],
  onGroup,
}: {
  a: IronProxyAccount;
  first: boolean;
  last: boolean;
  busy: boolean;
  onSignIn: () => void;
  onCheck: () => void;
  onOpen: () => void;
  onUnpark: () => void;
  onMove: (dir: -1 | 1) => void;
  onEnable: () => void;
  /** v1.439.0: the CLI's own logout through Iron-Proxy. The account stays. */
  onSignOut?: () => Promise<void>;
  onRemove: () => Promise<void>;
  /** v1.439.0: a "Check usage now" read ended: read the card again. */
  onUsageRead?: () => void;
  /** v1.393.0: the account's group ("" = none); null = no Group choice (an
   *  account a coding session never runs on, or an older Iron Jarvis). */
  group?: string | null;
  groupNames?: readonly string[];
  onGroup?: (name: string | null) => void;
}) {
  const chip = stateChip(a);
  const usage = usageLine(a.usage);
  const used = windowUsedLine(a.state?.window);
  const isCli = a.lane === "cli";
  const parked = a.state?.status === "parked";
  // v1.302.0: a CLI account of Claude/Codex/Grok can start its CLI in Build.
  // Parked / signed-out / switched-off accounts could not start a session, so
  // the button says why instead of opening a pane that is refused.
  const canOpen = isCli && BUILD_PROVIDERS.has(a.provider);
  const openBlocked = !a.enabled
    ? "This account is switched off. Turn it on first."
    : parked
      ? "This account is parked. Unpark it, or wait until its limit resets."
      : a.state?.status === "unauthenticated"
        ? "Sign this account in first."
        : null;
  return (
    <div
      id={`iron-proxy-account-${a.id}`}
      data-status={a.state?.status ?? "unknown"}
      className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5"
    >
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2">
          <span className="truncate text-sm font-medium text-zinc-100">{a.title}</span>
          <span
            data-testid="iron-proxy-chip"
            title={a.state?.parkedReason?.message ?? undefined}
          >
            <Badge variant="calm" value={chip.label} tone={chip.tone} keepCase />
          </span>
        </div>
        {!isCli && (
          <div className="mt-0.5 text-[11px] text-zinc-500">
            API key, managed in Iron-Proxy. Iron Jarvis uses its own keys.
          </div>
        )}
        {usage && (
          <div data-testid="iron-proxy-usage" className="mt-0.5 text-[11px] text-zinc-500">
            {usage}
          </div>
        )}
        {/* v1.439.0: the vendor's own percent, and "Check usage now" beside it
            (read from the account's CLI, no model call). */}
        {used || a.can_refresh ? (
          <div className="mt-0.5 flex min-w-0 flex-wrap items-center gap-x-2 text-[11px] text-zinc-500">
            {used ? <span data-testid={`iron-proxy-window-${a.id}`}>{used}</span> : null}
            {a.can_refresh ? (
              <UsageRefresh
                accountId={a.id}
                accountName={a.title}
                readAt={a.usage_read_at ?? null}
                onRead={() => onUsageRead?.()}
              />
            ) : null}
          </div>
        ) : null}
        {group !== null && onGroup ? (
          <GroupChoice title={a.title} id={a.id} group={group} names={groupNames} busy={busy} onPick={onGroup} />
        ) : null}
      </div>
      <div className="flex flex-wrap items-center gap-1.5">
        {isCli && (
          <button
            type="button"
            onClick={onSignIn}
            disabled={busy}
            // v1.316.0 (UX wave 4): a signed-out account's Sign in is the
            // accent OUTLINE, not a filled bar (Connections keeps one filled
            // accent, "Add connection"). v1.330.0: on any other account it is
            // the calm action, like the rest of the row.
            className={a.state?.status === "unauthenticated" ? SIGN_IN_PRIMARY : CALM_ACTION}
          >
            <LogIn size={13} /> Sign in
          </button>
        )}
        {isCli && a.state?.status === "unauthenticated" && (
          <button
            type="button"
            data-testid={`iron-proxy-check-${a.id}`}
            onClick={onCheck}
            disabled={busy}
            title="Check this account's login again now"
            className={CALM_ACTION}
          >
            <RefreshCw size={13} /> Check again
          </button>
        )}
        {canOpen && (
          <button
            type="button"
            data-testid={`iron-proxy-open-${a.id}`}
            onClick={onOpen}
            disabled={busy || openBlocked !== null}
            title={openBlocked ?? "Open a new Build terminal with this account's CLI already running"}
            className={CALM_ACTION}
          >
            <SquareTerminal size={13} /> Open in Build
          </button>
        )}
        {/* v1.455.0 (0j.4 item 44): the greyed press says why where it is
            seen, not only on hover. */}
        {canOpen && !busy && (
          <DisabledNote why={openBlocked} testId={`iron-proxy-open-why-${a.id}`} className="basis-full" />
        )}
        {parked && (
          <button type="button" onClick={onUnpark} disabled={busy} className={CALM_ACTION}>
            <Play size={13} /> Unpark
          </button>
        )}
        <button
          type="button"
          aria-label={`Move ${a.title} up`}
          title="Try this account earlier"
          onClick={() => onMove(-1)}
          disabled={busy || first}
          className={CALM_ICON_ACTION}
        >
          <ArrowUp size={13} />
        </button>
        <button
          type="button"
          aria-label={`Move ${a.title} down`}
          title="Try this account later"
          onClick={() => onMove(1)}
          disabled={busy || last}
          className={CALM_ICON_ACTION}
        >
          <ArrowDown size={13} />
        </button>
        <button type="button" onClick={onEnable} disabled={busy} className={CALM_ACTION}>
          <Power size={13} /> {a.enabled ? "Disable" : "Enable"}
        </button>
        {/* v1.439.0 (chat-first Wave 6): POST /iron-proxy/accounts/{id}/
            signout had no door. Sign out is the CLI's own logout: the
            account stays listed and needs a new sign-in. Only a signed-in
            subscription account offers it; two presses, calm. */}
        {isCli && onSignOut && a.state?.status !== "unauthenticated" && (
          <span data-testid={`iron-proxy-signout-${a.id}`}>
            <ConfirmButton
              variant="calm"
              onConfirm={onSignOut}
              label="Sign out"
              confirmLabel="Press again to sign out"
              title={signOutTitle(a)}
            />
          </span>
        )}
        <ConfirmButton
          variant="calm"
          onConfirm={onRemove}
          label="Remove"
          confirmLabel="Press again to remove"
          title={removeTitle(a)}
        />
      </div>
    </div>
  );
}

/** v1.439.0: what Sign out does, said before the press (the tooltip). The
 *  existing login (`home_adopted`) is this PC's own sign-in, so it says so. */
export function signOutTitle(a: Pick<IronProxyAccount, "home_adopted">): string {
  // Review (v1.439.0): Iron-Proxy's logout runs the CLI's own logout in the
  // account's folder, which removes the sign-in a terminal or a coding session
  // already running on that account reads too — say so before the press.
  const base =
    "Sign this account out of its CLI (press twice). The account stays here and needs a new sign-in before it is used again. A terminal or coding session running on this account now may stop being able to answer.";
  return a.home_adopted
    ? `${base} This is this PC's own login, so the CLI is signed out on this PC too.`
    : base;
}

/** v1.510.0 (second review A1): what Remove does, said before the press. The
 *  account's folder is moved to Iron Jarvis's trash, never deleted; this PC's
 *  own login (`home_adopted`) is left where it is. */
export function removeTitle(a: Pick<IronProxyAccount, "home_adopted">): string {
  return a.home_adopted
    ? "Remove this account from Iron-Proxy (press twice). It is this PC's own login, so its sign-in and conversations stay where they are."
    : "Remove this account from Iron-Proxy (press twice). Its sign-in and conversations are moved to Iron Jarvis's trash, not deleted. Close any coding session or terminal on it first.";
}

/** v1.510.0: the daemon's sentence after a remove (`{words}`), or null. */
export function removedWords(res: unknown): string | null {
  if (!res || typeof res !== "object") return null;
  const w = (res as Record<string, unknown>).words;
  return typeof w === "string" && w.trim() ? w : null;
}

/** v1.439.0: the note after a sign-out the daemon accepted. */
export function signedOutWords(title: string): string {
  return `Signed out “${title}”. The account stays; press Sign in to use it again.`;
}

/** v1.393.0: the value of the Group choice that opens the new group's name. */
const NEW_GROUP = "__new__";

/** One account's Group choice: No group, each group, or a new group (its
 *  name typed in place). The words of what a group is are said once under
 *  the accounts (`GROUP_HELP`); the choice's tooltip says them too. */
function GroupChoice({
  title,
  id,
  group,
  names,
  busy,
  onPick,
}: {
  title: string;
  id: string;
  group: string;
  names: readonly string[];
  busy: boolean;
  onPick: (name: string | null) => void;
}) {
  const [naming, setNaming] = useState(false);
  const [name, setName] = useState("");
  const typed = name.replace(/\s+/g, " ").trim();
  // v1.393.0 review: closing the name box (Save, Cancel, Escape) gives the
  // keyboard back to the Group choice — the form unmounting dropped focus
  // to the page, and a keyboard user started again from the top. A saving
  // choice is disabled, so it is focused once the save is over.
  const selectRef = useRef<HTMLSelectElement>(null);
  const refocus = useRef(false);
  useEffect(() => {
    if (naming || busy || !refocus.current || !selectRef.current) return;
    refocus.current = false;
    selectRef.current.focus();
  }, [naming, busy]);
  const close = () => {
    refocus.current = true;
    setNaming(false);
    setName("");
  };
  if (naming) {
    return (
      <form
        className="mt-1.5 flex flex-wrap items-center gap-1.5"
        onSubmit={(e) => {
          e.preventDefault();
          if (!typed) return;
          close();
          onPick(typed);
        }}
      >
        <input
          data-testid={`iron-proxy-group-name-${id}`}
          aria-label={`New group for ${title}`}
          value={name}
          maxLength={GROUP_NAME_MAX}
          autoFocus
          onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
            if (e.key === "Escape") {
              e.preventDefault();
              e.stopPropagation();
              close();
            }
          }}
          placeholder="Group name, e.g. Work"
          className="field w-40 text-xs"
        />
        <button type="submit" disabled={busy || !typed} className={CALM_ACTION}>
          Save
        </button>
        <button type="button" onClick={close} className={CALM_ACTION}>
          Cancel
        </button>
      </form>
    );
  }
  return (
    <label className="mt-1.5 flex items-center gap-1.5 text-[11px] text-zinc-500" title={GROUP_HELP}>
      <span>Group</span>
      <select
        ref={selectRef}
        data-testid={`iron-proxy-group-${id}`}
        aria-label={`Group for ${title}`}
        value={group}
        disabled={busy}
        onChange={(e) => {
          const v = e.target.value;
          if (v === NEW_GROUP) {
            setNaming(true);
            return;
          }
          onPick(v || null);
        }}
        className="field w-auto py-0.5 text-xs"
      >
        <option value="">No group</option>
        {names.map((n) => (
          <option key={n} value={n}>
            {n}
          </option>
        ))}
        <option value={NEW_GROUP}>New group…</option>
      </select>
    </label>
  );
}
