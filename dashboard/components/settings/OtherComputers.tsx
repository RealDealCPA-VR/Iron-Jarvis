"use client";

/**
 * Your other computers (v1.497.0, vision plan leap 7, Phase 1).
 *
 * Settings › Connections. Three parts, in the order a person needs them:
 *
 * 1. Whether other computers can reach this one (the `lan_access` setting,
 *    which this card controls: SettingsHome CONTROLLED_IN_SECTION). Turning
 *    it on or off saves through the one settings writer and asks the desktop
 *    app for a tidy restart, because the desktop app applies it when it starts
 *    Iron Jarvis (the owner's decision 1: one confirmation, restart included).
 * 2. The paired computers: when each was last heard from, Check, Remove,
 *    and (next leaps 41-a) one line per computer — "desk may: send tasks." —
 *    that opens into its switches, with what IT lets THIS computer do under
 *    it. Every switch starts off; a press sends only that switch. Switches
 *    whose thing comes in a later version are one quiet line, never a switch.
 * 3. Pairing: "Show a pairing code" here, or "Use a pairing code" shown by the
 *    other computer.
 *
 * Reads: on mount (then one Check of every paired computer), after a
 * reconnect (the restart), after an answer, on `peer.paired` / `peer.removed`
 * (the other computer typed this one's code) / `peer.allows_changed` (a
 * switch moved here, or the other computer said what it now allows), and
 * when a shown code runs out. Never on a clock.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, Monitor } from "lucide-react";
import { ApiError, del, get, patch, post, put } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { requestTidyRestart } from "@/lib/desktopShell";
import { useEvents } from "@/lib/useEvents";
import { timeAgo } from "@/lib/format";
import { fillInFirst, whyDisabled } from "@/lib/whyDisabled";
import { Button, Card, ConfirmButton, Field, LoaderInline } from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { AnotherJarvisCard } from "@/components/agents/AnotherJarvisCard";
import {
  ADDRESS_LABEL,
  ADDRESS_PLACEHOLDER,
  ANSWERS_AFTER_RESTART,
  ANSWERS_CANNOT_COME_BACK,
  ADD_FOLDER,
  ASK_BACK_HINT,
  CODE_FOLDER_PLACEHOLDER,
  CODE_FOLDERS_LABEL,
  CODE_HINT,
  HAND_OVER_HINT,
  NO_CODE_FOLDERS,
  removeFolderLabel,
  CALL_IT_LABEL,
  CALL_IT_PLACEHOLDER,
  CANCEL_CODE,
  CHECK,
  CODE_LABEL,
  CODE_NOT_SIX_DIGITS,
  CODE_PLACEHOLDER,
  CODE_TRIED_OUT,
  FIREWALL_LINE,
  KEPT_NOTE_OK,
  LATER_SWITCHES,
  MODELS_HINT,
  NEEDS_NETWORK,
  NEEDS_RESTART,
  NETWORK_OFF,
  NETWORK_ON,
  NETWORK_SAVED,
  NETWORK_SETTING_KEY,
  NO_PEERS,
  PAIR,
  PAIRING,
  PEER_EVENT_TYPES,
  REMOVE,
  RESTARTING,
  RESTART_NOW,
  RESTART_NO_BRIDGE,
  RESTART_REFUSED,
  SECTION_LABEL,
  SHOW_CODE,
  SWITCHES_HINT,
  TAILSCALE_LINE,
  TASKS_LINE,
  THIS_NAME_LABEL,
  TURN_OFF,
  TURN_OFF_TITLE,
  TURN_ON,
  USE_CODE,
  codeEndsWords,
  codeSteps,
  decodePeers,
  movedWords,
  opensSwitches,
  peerStatusLine,
  removeTitle,
  switchLabel,
  typedCode,
  type Peer,
  type PeerSwitch,
  type PeersView,
} from "@/lib/otherComputers";
import { SEND_QUEUED_LABEL, sendQueuedHint } from "@/lib/whereItRuns";

/** A burst of events is one read. */
const EVENT_REREAD_MS = 600;

function failureWords(err: unknown, fallback: string): string {
  if (err instanceof ApiError && err.message) return err.message;
  return fallback;
}

/** Next leaps 41-a: one switch — a press sends only that switch. */
function SwitchRow({
  peer,
  sw,
  busy,
  onPress,
  isOn,
}: {
  peer: Peer;
  sw: PeerSwitch;
  busy: boolean;
  onPress: (key: string, on: boolean) => void;
  /** Next leaps 42-b: this PC's own switch is not one of `allows`. */
  isOn?: boolean;
}) {
  const on = isOn ?? peer.allows[sw.key] === true;
  return (
    <li className="flex items-center gap-2">
      <button
        type="button"
        role="switch"
        aria-checked={on}
        aria-label={switchLabel(peer.name, sw.label)}
        data-testid={`peer-switch-${peer.name}-${sw.key}`}
        disabled={busy}
        onClick={() => onPress(sw.key, !on)}
        className={`relative h-[18px] w-8 shrink-0 rounded-full border transition-colors disabled:opacity-60 ${
          on ? "border-accent/40 bg-accent/30" : "border-white/10 bg-white/[0.05]"
        }`}
      >
        <span
          className={`absolute top-1/2 h-3 w-3 -translate-y-1/2 rounded-full transition-all ${
            on ? "left-[0.95rem] bg-accent" : "left-[3px] bg-zinc-400"
          }`}
        />
      </button>
      <span className="min-w-0 text-[12.5px] text-zinc-300">{sw.label}</span>
    </li>
  );
}

/** Next leaps 12-c: the folders "Start coding work here" lets it use. Add
 *  one by its full path, remove one; each press sends the whole list (the
 *  daemon checks every folder: a folder on this PC it may work in). */
function CodeFolders({
  peer,
  busy,
  onSave,
}: {
  peer: Peer;
  busy: boolean;
  onSave: (folders: string[]) => Promise<boolean>;
}) {
  const [draft, setDraft] = useState("");
  const typed = draft.trim();
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  return (
    <div data-testid={`peer-code-folders-${peer.name}`} className="space-y-1.5">
      <p className="text-[12px] leading-relaxed text-zinc-500">{CODE_HINT}</p>
      <p className="text-[12px] text-zinc-400">{CODE_FOLDERS_LABEL}</p>
      {peer.codeFolders.length === 0 ? (
        <p className="text-[12px] text-zinc-500">{NO_CODE_FOLDERS}</p>
      ) : (
        <ul className="space-y-1">
          {peer.codeFolders.map((folder) => (
            <li key={folder} className="flex min-w-0 items-start gap-2">
              <span className="min-w-0 flex-1 break-all text-[12px] text-zinc-300">{folder}</span>
              <button
                type="button"
                disabled={busy}
                aria-label={removeFolderLabel(folder)}
                onClick={() => void onSave(peer.codeFolders.filter((f) => f !== folder))}
                className="btn-ghost shrink-0 py-0 text-[12px]"
              >
                {REMOVE}
              </button>
            </li>
          ))}
        </ul>
      )}
      <form
        className="flex flex-wrap items-center gap-2"
        onSubmit={async (e) => {
          e.preventDefault();
          if (!typed || busy) return;
          const ok = await onSave([...peer.codeFolders, typed]);
          if (ok && mountedRef.current) setDraft("");
        }}
      >
        <input
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder={CODE_FOLDER_PLACEHOLDER}
          aria-label={CODE_FOLDERS_LABEL}
          data-testid={`peer-code-folder-input-${peer.name}`}
          autoComplete="off"
          className="field min-w-0 flex-1 basis-56 text-[12px]"
        />
        <button type="submit" disabled={busy || !typed} className="btn-ghost py-0.5 text-[12px]">
          {ADD_FOLDER}
        </button>
      </form>
    </div>
  );
}

/** Next leaps 41-a: the one line under a computer that opens into its
 *  switches, what IT lets THIS computer do, and the once-note (D-41.1). */
function PeerSwitches({
  peer,
  switches,
  onChanged,
}: {
  peer: Peer;
  switches: PeerSwitch[];
  onChanged: (said: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  const name = encodeURIComponent(peer.name);
  const ready = switches.filter((s) => s.ready);
  const later = switches.filter((s) => !s.ready);

  async function send(body: Record<string, unknown>, door: "allows" | "send-queued" = "allows"): Promise<boolean> {
    if (busyRef.current || busy) return false;
    busyRef.current = true;
    setBusy(true);
    setProblem("");
    try {
      // Each door written out whole (the route guard reads the callers).
      const url = door === "send-queued" ? `/peers/${name}/send-queued` : `/peers/${name}/allows`;
      const out = await patch<{ said?: unknown }>(url, body);
      if (mountedRef.current) onChanged(typeof out?.said === "string" ? out.said : "");
      return true;
    } catch (err) {
      if (mountedRef.current) setProblem(failureWords(err, "Couldn't change that. Try again."));
      return false;
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  if (!switches.length || !peer.mayLine) return null;
  return (
    <div className="mt-1 space-y-1" data-testid={`peer-allows-${peer.name}`}>
      <button
        type="button"
        aria-expanded={open}
        title={open ? undefined : opensSwitches(peer.name)}
        data-testid={`peer-may-${peer.name}`}
        onClick={() => setOpen((v) => !v)}
        className="flex max-w-full items-start gap-1 rounded-md text-left text-[12px] leading-relaxed text-zinc-300 hover:text-zinc-100"
      >
        {open ? (
          <ChevronDown className="mt-[3px] h-3 w-3 shrink-0" aria-hidden />
        ) : (
          <ChevronRight className="mt-[3px] h-3 w-3 shrink-0" aria-hidden />
        )}
        <span className="min-w-0 break-words">{peer.mayLine}</span>
      </button>
      {peer.theyLine && (
        <p data-testid={`peer-they-${peer.name}`} className="pl-4 text-[12px] leading-relaxed text-zinc-500">
          {peer.theyLine}
        </p>
      )}
      {peer.keptNote && (
        <p data-testid={`peer-kept-${peer.name}`} className="pl-4 text-[12px] leading-relaxed text-zinc-400">
          {peer.keptNote}{" "}
          <button
            type="button"
            disabled={busy}
            onClick={() => void send({ seen_note: true })}
            data-testid={`peer-kept-ok-${peer.name}`}
            className="btn-ghost py-0 text-[12px]"
          >
            {KEPT_NOTE_OK}
          </button>
        </p>
      )}
      {open && (
        <div className="space-y-2 pl-4" data-testid={`peer-switches-${peer.name}`}>
          <ul className="space-y-1.5">
            {ready.map((sw) => (
              <SwitchRow
                key={sw.key}
                peer={peer}
                sw={sw}
                busy={busy}
                onPress={(key, on) => void send({ [key]: on })}
              />
            ))}
          </ul>
          <p className="text-[12px] leading-relaxed text-zinc-500">{SWITCHES_HINT}</p>
          {ready.some((s) => s.key === "may_ask_back") && (
            <p data-testid={`peer-ask-hint-${peer.name}`} className="text-[12px] leading-relaxed text-zinc-500">
              {ASK_BACK_HINT}
            </p>
          )}
          {ready.some((s) => s.key === "may_hand_over") && (
            <p data-testid={`peer-hand-over-hint-${peer.name}`} className="text-[12px] leading-relaxed text-zinc-500">
              {HAND_OVER_HINT}
            </p>
          )}
          {ready.some((s) => s.key === "may_code") && (peer.allows.may_code === true || peer.codeFolders.length > 0) && (
            <CodeFolders peer={peer} busy={busy} onSave={(folders) => send({ code_folders: folders })} />
          )}
          {ready.some((s) => s.key === "may_use_models") && (
            <p data-testid={`peer-models-hint-${peer.name}`} className="text-[12px] leading-relaxed text-zinc-500">
              {MODELS_HINT}
            </p>
          )}
          {later.length > 0 && (
            <p data-testid={`peer-later-${peer.name}`} className="text-[12px] leading-relaxed text-zinc-500">
              {LATER_SWITCHES} {later.map((s) => s.label).join(", ")}.
            </p>
          )}
          {/* Next leaps 42-b: THIS computer's own switch for it (work that
              leaves this PC), apart from what it may do here. Shown once it
              takes this PC's tasks, or while it is on (so it can go off). */}
          {(peer.sendQueued || peer.theyAllow.allows.includes("may_send_tasks")) && (
            <div data-testid={`peer-send-queued-${peer.name}`} className="space-y-1 border-t hairline pt-2">
              <ul>
                <SwitchRow
                  peer={peer}
                  sw={{ key: "send_queued", label: SEND_QUEUED_LABEL, ready: true }}
                  isOn={peer.sendQueued}
                  busy={busy}
                  onPress={(_key, on) => void send({ on }, "send-queued")}
                />
              </ul>
              <p className="text-[12px] leading-relaxed text-zinc-500">{sendQueuedHint(peer.name)}</p>
            </div>
          )}
        </div>
      )}
      {problem && (
        <p role="alert" className="pl-4 text-[12px] text-tone-danger">
          {problem}
        </p>
      )}
    </div>
  );
}

function PeerRow({
  peer,
  switches,
  onChecked,
  onRemoved,
  onChanged,
}: {
  peer: Peer;
  switches: PeerSwitch[];
  onChecked: (view: unknown) => void;
  onRemoved: (said: string) => void;
  onChanged: (said: string) => void;
}) {
  const [checking, setChecking] = useState(false);
  const [editingAddr, setEditingAddr] = useState(false);
  const [nextAddr, setNextAddr] = useState(peer.address);
  const [savingAddr, setSavingAddr] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [problem, setProblem] = useState("");
  const actionBusyRef = useRef(false);
  const genRef = useRef(0);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
    };
  }, []);
  const prevPeerNameRef = useRef(peer.name);
  useEffect(() => {
    if (prevPeerNameRef.current === peer.name) return;
    prevPeerNameRef.current = peer.name;
    genRef.current += 1;
    actionBusyRef.current = false;
    setChecking(false);
    setEditingAddr(false);
    setNextAddr(peer.address);
    setSavingAddr(false);
    setRemoving(false);
    setProblem("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [peer.name]);

  const rowBusy = checking || savingAddr || removing;
  const status = peerStatusLine(peer, timeAgo);
  const moved = movedWords(peer);
  const name = encodeURIComponent(peer.name);

  async function saveAddress(e: React.FormEvent) {
    e.preventDefault();
    const cleaned = nextAddr.trim();
    if (!cleaned || actionBusyRef.current) return;
    const mine = genRef.current;
    actionBusyRef.current = true;
    setSavingAddr(true);
    setProblem("");
    try {
      const out = await patch<{ said?: unknown }>(`/peers/${name}/address`, {
        address: cleaned,
      });
      if (!mountedRef.current || genRef.current !== mine) return;
      setEditingAddr(false);
      onChanged(
        typeof out?.said === "string" && out.said
          ? out.said
          : `Updated ${peer.name}'s address to ${cleaned}.`,
      );
    } catch (err) {
      if (mountedRef.current && genRef.current === mine) {
        setProblem(failureWords(err, "Couldn't update that computer's address. Try again."));
      }
    } finally {
      if (genRef.current === mine) {
        actionBusyRef.current = false;
        if (mountedRef.current) setSavingAddr(false);
      }
    }
  }

  async function check() {
    if (actionBusyRef.current) return;
    const mine = genRef.current;
    actionBusyRef.current = true;
    setChecking(true);
    setProblem("");
    try {
      const view = await post<unknown>(`/peers/${name}/check`, {});
      if (!mountedRef.current || genRef.current !== mine) return;
      onChecked(view);
    } catch (err) {
      if (mountedRef.current && genRef.current === mine) {
        setProblem(failureWords(err, "Couldn't check that computer. Try again."));
      }
    } finally {
      if (genRef.current === mine) {
        actionBusyRef.current = false;
        if (mountedRef.current) setChecking(false);
      }
    }
  }

  async function remove() {
    if (actionBusyRef.current) return;
    const mine = genRef.current;
    actionBusyRef.current = true;
    setRemoving(true);
    setProblem("");
    try {
      const out = await del<{ said?: unknown }>(`/peers/${name}`);
      if (!mountedRef.current || genRef.current !== mine) return;
      onRemoved(typeof out?.said === "string" ? out.said : "Removed.");
    } catch (err) {
      if (mountedRef.current && genRef.current === mine) {
        setProblem(failureWords(err, "Couldn't remove that computer. Try again."));
      }
    } finally {
      if (genRef.current === mine) {
        actionBusyRef.current = false;
        if (mountedRef.current) setRemoving(false);
      }
    }
  }

  return (
    <li data-testid={`peer-${peer.name}`} className="py-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[13px] font-medium text-zinc-100">@{peer.name}</span>
        {peer.theirName && peer.theirName !== peer.name && (
          <span className="text-[12px] text-zinc-500">({peer.theirName})</span>
        )}
        <span className="text-[12px] text-zinc-500">{peer.address}</span>
        <span className="ml-auto flex shrink-0 items-center gap-1.5">
          <button
            type="button"
            disabled={rowBusy}
            onClick={() => {
              setNextAddr(peer.address);
              setEditingAddr((v) => !v);
              setProblem("");
            }}
            data-testid={`peer-update-address-${peer.name}`}
            title={`Update ${peer.name}'s IP or Tailscale address without re-pairing`}
            className="rounded-md px-2 py-1 text-[12px] font-medium text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 disabled:opacity-50"
          >
            Update address
          </button>
          <button
            type="button"
            onClick={() => void check()}
            disabled={rowBusy}
            data-testid={`peer-check-${peer.name}`}
            title={`Ask ${peer.name} whether it still answers`}
            className="rounded-md px-2 py-1 text-[12px] font-medium text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 disabled:opacity-50"
          >
            {checking ? <LoaderInline label="Checking…" /> : CHECK}
          </button>
          <ConfirmButton
            variant="calm"
            disabled={rowBusy}
            onConfirm={remove}
            label={REMOVE}
            title={removeTitle(peer.name)}
            testId={`peer-remove-${peer.name}`}
          />
        </span>
      </div>
      {editingAddr && (
        <form
          onSubmit={(e) => void saveAddress(e)}
          data-testid={`peer-update-address-form-${peer.name}`}
          className="mt-2 flex flex-wrap items-center gap-2 rounded-lg border hairline bg-white/[0.02] p-2"
        >
          <input
            type="text"
            value={nextAddr}
            onChange={(e) => setNextAddr(e.target.value)}
            placeholder={ADDRESS_PLACEHOLDER}
            aria-label={`New address for ${peer.name}`}
            data-testid={`peer-update-address-input-${peer.name}`}
            disabled={rowBusy}
            className="field min-w-[14rem] flex-1 font-mono text-xs"
          />
          <button
            type="submit"
            disabled={rowBusy || !nextAddr.trim()}
            data-testid={`peer-update-address-save-${peer.name}`}
            className="btn-accent btn-sm"
          >
            {savingAddr ? "Verifying…" : "Save address"}
          </button>
          <button
            type="button"
            disabled={rowBusy}
            onClick={() => setEditingAddr(false)}
            className="btn-ghost btn-sm"
          >
            Cancel
          </button>
        </form>
      )}
      <p
        data-testid={`peer-status-${peer.name}`}
        className={`mt-1 text-[12px] leading-relaxed ${status.warn ? "text-tone-warn" : "text-zinc-500"}`}
      >
        {status.words}
      </p>
      {moved && (
        <p data-testid={`peer-moved-${peer.name}`} className="mt-1 text-[12px] leading-relaxed text-tone-warn">
          {moved}
        </p>
      )}
      <PeerSwitches peer={peer} switches={switches} onChanged={onChanged} />
      {problem && (
        <p role="alert" className="mt-1 text-[12px] text-tone-danger">
          {problem}
        </p>
      )}
    </li>
  );
}

export function OtherComputers() {
  const [view, setView] = useState<PeersView | null>(null);
  const [failure, setFailure] = useState<ApiError | null>(null);
  const [supported, setSupported] = useState(true);
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState<"" | "network" | "code" | "cancel" | "restart" | "join">("");
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const seq = useRef(0);
  const checked = useRef(false);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      seq.current += 1;
    };
  }, []);
  const [joining, setJoining] = useState(false);
  const [address, setAddress] = useState("");
  const [code, setCode] = useState("");
  const [callIt, setCallIt] = useState("");
  const [thisName, setThisName] = useState<string | null>(null);
  const [manualTunnelOpen, setManualTunnelOpen] = useState(false);
  const epoch = useDaemonEpoch();

  const load = useCallback(async () => {
    if (!mountedRef.current) return null;
    const mine = ++seq.current;
    try {
      const raw = await get<unknown>("/peers");
      if (!mountedRef.current || mine !== seq.current) return null;
      const next = decodePeers(raw);
      setView(next);
      setFailure(null);
      setSupported(true);
      return next;
    } catch (err) {
      if (!mountedRef.current || mine !== seq.current) return null;
      // An older Iron Jarvis has no pairing: show nothing, never a broken control.
      if (err instanceof ApiError && err.status === 404) {
        setSupported(false);
        return null;
      }
      setFailure(err instanceof ApiError ? err : new ApiError(String(err), 0));
      return null;
    }
  }, []);

  /** Take a view an answer returned (it is the same shape as GET /peers). */
  const take = useCallback((raw: unknown) => {
    if (!mountedRef.current) return;
    const r = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
    // A per-peer check answers {ok, peer}; everything else answers the view.
    if ("peers" in r) {
      seq.current += 1;
      setView(decodePeers(raw));
    } else {
      void load();
    }
  }, [load]);

  // Iron Jarvis came back (review, v1.497.0): "Restarting Iron Jarvis…" is no
  // longer true. Only that note is taken back; a refused restart's words stay.
  const shownEpoch = useRef(epoch);
  useEffect(() => {
    if (epoch === shownEpoch.current) return;
    shownEpoch.current = epoch;
    setNote((said) => (said === RESTARTING ? "" : said));
  }, [epoch]);

  // Mount, and the daemon coming back (after the restart this card asked for).
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const first = await load();
      if (cancelled || !mountedRef.current) return;
      // Once per mount: ask every paired computer whether it still answers,
      // so "Last heard from" is true when the page opens.
      if (first && first.peers.length && !checked.current) {
        checked.current = true;
        const checkSeq = seq.current;
        try {
          const res = await post<unknown>("/peers/check", {});
          if (cancelled || !mountedRef.current || seq.current !== checkSeq) return;
          take(res);
        } catch {
          // The list is still right; each row keeps its last answer.
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [load, take, epoch]);

  // The other computer typed this one's code, or a pairing ended.
  const { events } = useEvents(5, { types: PEER_EVENT_TYPES });
  const newest = events[0]?.id ?? "";
  const newestType = events[0]?.type ?? "";
  useEffect(() => {
    if (!newest) return;
    // The code this computer shows was typed wrong too often (review,
    // v1.497.0): say so, and the re-read takes the dead code down.
    if (newestType === "peer.code_ended") setNote(CODE_TRIED_OUT);
    const t = setTimeout(() => void load(), EVENT_REREAD_MS);
    return () => clearTimeout(t);
  }, [newest, newestType, load]);

  // A shown code runs out: read once at that moment, so it is not left up.
  const codeEnds = view?.code?.expiresAt ?? "";
  useEffect(() => {
    if (!codeEnds) return;
    const wait = Date.parse(codeEnds) - Date.now();
    if (!Number.isFinite(wait)) return;
    // A browser fires a timer longer than 2^31-1 ms at once; a code lives ten
    // minutes, so the cap only matters for a clock far off.
    const t = setTimeout(() => void load(), Math.min(Math.max(0, wait) + 500, 2_147_483_647));
    return () => clearTimeout(t);
  }, [codeEnds, load]);

  async function doRestart() {
    setNote(RESTARTING);
    const tidy = await requestTidyRestart();
    if (!mountedRef.current) return;
    if (tidy === "no-bridge") setNote(RESTART_NO_BRIDGE);
    else if (tidy === "refused") setNote(RESTART_REFUSED);
  }

  async function restartToApply() {
    if (busyRef.current || busy !== "") return;
    busyRef.current = true;
    setBusy("restart");
    try {
      await doRestart();
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy("");
    }
  }

  async function setNetwork(on: boolean) {
    if (busyRef.current || busy !== "") return;
    busyRef.current = true;
    setBusy("network");
    setProblem("");
    setNote("");
    try {
      await put("/settings/values", { values: { [NETWORK_SETTING_KEY]: on } });
      if (!mountedRef.current) return;
      await doRestart();
      void load();
    } catch (err) {
      if (mountedRef.current) setProblem(failureWords(err, "Couldn't change the setting. Try again."));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy("");
    }
  }

  async function showCode() {
    if (busyRef.current || busy !== "") return;
    busyRef.current = true;
    setBusy("code");
    setProblem("");
    setNote("");
    try {
      const out = await post<unknown>("/peers/code", thisName !== null ? { this_name: thisName } : {});
      if (!mountedRef.current) return;
      take(out);
      setThisName(null);
    } catch (err) {
      if (mountedRef.current) setProblem(failureWords(err, "Couldn't make a pairing code. Try again."));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy("");
    }
  }

  async function cancelCode() {
    if (busyRef.current || busy !== "") return;
    busyRef.current = true;
    setBusy("cancel");
    setProblem("");
    try {
      const out = await post<unknown>("/peers/code/cancel", {});
      if (mountedRef.current) take(out);
    } catch (err) {
      if (mountedRef.current) setProblem(failureWords(err, "Couldn't cancel the code. Try again."));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy("");
    }
  }

  async function join() {
    if (busyRef.current || busy !== "") return;
    busyRef.current = true;
    setBusy("join");
    setProblem("");
    setNote("");
    try {
      const out = await post<Record<string, unknown>>("/peers/join", {
        address: address.trim(),
        code: typedCode(code),
        name: callIt.trim(),
        this_name: thisName ?? "",
      });
      if (!mountedRef.current) return;
      setNote(typeof out?.said === "string" ? out.said : "Paired.");
      setAddress("");
      setCode("");
      setCallIt("");
      setThisName(null);
      setJoining(false);
      take(out);
    } catch (err) {
      if (mountedRef.current) setProblem(failureWords(err, "Couldn't pair with that computer. Try again."));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy("");
    }
  }

  if (!supported) return null;

  const net = view?.network;
  // Saved on but not in effect yet: what is missing is the restart, not the
  // setting (review, v1.497.0).
  const needsNetwork = net?.saved ? NEEDS_RESTART : NEEDS_NETWORK;
  const name = thisName ?? view?.thisName ?? "";
  const canJoin = !!address.trim() && !!typedCode(code) && busy === "";
  // A greyed-out Pair says why (Wave D, lib/whyDisabled); busy speaks for itself.
  const missing = [!address.trim() && ADDRESS_LABEL, !code.trim() && CODE_LABEL].filter(
    (l): l is string => !!l,
  );
  const pairWhy =
    busy !== ""
      ? null
      : whyDisabled(fillInFirst(missing, "pair"), !typedCode(code) && CODE_NOT_SIX_DIGITS);

  return (
    <Card title={SECTION_LABEL} icon={<Monitor className="h-4 w-4" />}>
      <div className="space-y-4" data-testid="other-computers">
        <p className="text-[13px] leading-relaxed text-zinc-400">{TASKS_LINE}</p>

        {/* Always mounted, so a screen reader hears the words when they come. */}
        <p role="status" data-testid="other-computers-note" className="min-h-5 text-[13px] text-zinc-300">
          {note}
        </p>
        {problem && (
          <p role="alert" data-testid="other-computers-problem" className="text-[13px] text-tone-danger">
            {problem}
          </p>
        )}

        {failure && !view && (
          <LoadFailedLine thing="Your other computers" error={failure} onRetry={() => void load()} />
        )}

        {view && net && (
          <>
            <section aria-label="Reaching this computer" data-testid="other-computers-network" className="space-y-2">
              {net.applied ? (
                <>
                  <p className="text-[13px] text-zinc-300">{NETWORK_ON}</p>
                  <ul className="flex flex-wrap gap-2" data-testid="other-computers-addresses">
                    {net.addresses.map((a) => (
                      <li key={a}>
                        <code className="rounded-md bg-ink-900/80 px-2 py-1 font-mono text-[12px] text-zinc-100">
                          {a}
                        </code>
                      </li>
                    ))}
                  </ul>
                  <p className="text-[12px] text-zinc-500">{TAILSCALE_LINE}</p>
                  <p className="text-[12px] text-zinc-500">{FIREWALL_LINE}</p>
                  <ConfirmButton
                    variant="calm"
                    onConfirm={() => setNetwork(false)}
                    label={TURN_OFF}
                    confirmLabel="Press again to turn off and restart"
                    title={TURN_OFF_TITLE}
                    testId="other-computers-network-off"
                  />
                </>
              ) : net.saved ? (
                <>
                  <p className="text-[13px] text-zinc-300">{NETWORK_SAVED}</p>
                  <Button
                    variant="primary"
                    size="sm"
                    data-testid="other-computers-restart"
                    disabled={busy !== ""}
                    onClick={() => void restartToApply()}
                  >
                    {RESTART_NOW}
                  </Button>
                </>
              ) : (
                <>
                  <p className="text-[13px] leading-relaxed text-zinc-300">{NETWORK_OFF}</p>
                  <ConfirmButton
                    onConfirm={() => setNetwork(true)}
                    label={TURN_ON}
                    confirmLabel="Press again to turn on and restart"
                    title="Let other computers on your network reach this Iron Jarvis. Iron Jarvis restarts"
                    testId="other-computers-network-on"
                  />
                </>
              )}
            </section>

            <section aria-label="Paired computers" className="space-y-1">
              {view.peers.length ? (
                <ul className="divide-y hairline" data-testid="other-computers-list">
                  {view.peers.map((p) => (
                    <PeerRow
                      key={p.name}
                      peer={p}
                      switches={view.switches}
                      onChecked={(raw) => take(raw)}
                      onRemoved={(said) => {
                        setNote(said);
                        void load();
                      }}
                      onChanged={(said) => {
                        if (said) setNote(said);
                        void load();
                      }}
                    />
                  ))}
                </ul>
              ) : (
                <p data-testid="other-computers-empty" className="text-[13px] text-zinc-500">
                  {NO_PEERS}
                </p>
              )}
            </section>

            <section aria-label="Pair with another computer" className="space-y-3">
              <Field label={THIS_NAME_LABEL} hint="The other computer calls this one by it.">
                <input
                  data-testid="other-computers-this-name"
                  value={name}
                  maxLength={40}
                  onChange={(e) => setThisName(e.target.value)}
                  autoComplete="off"
                  className="field w-full max-w-xs text-[13px]"
                />
              </Field>

              {view.code ? (
                <div data-testid="other-computers-code" className="rounded-lg bg-accent/[0.06] px-3 py-3">
                  {/* H-33 (38-c's validator): the code is never read into a
                      chat's page capture or a Point (data-no-page-context). */}
                  <p
                    data-no-page-context
                    data-testid="other-computers-code-digits"
                    className="font-mono text-[28px] font-semibold tracking-[0.2em] text-zinc-100"
                    aria-label={`The code is ${view.code.code.split("").join(" ")}`}
                  >
                    {view.code.shown}
                  </p>
                  <p className="mt-1 text-[12px] text-zinc-400">
                    {codeSteps(net.addresses)} {codeEndsWords(view.code.expiresAt)}
                  </p>
                  <button
                    type="button"
                    disabled={busy !== ""}
                    onClick={() => void cancelCode()}
                    className="btn-ghost mt-1 py-0.5 text-[12px] disabled:opacity-50"
                  >
                    {CANCEL_CODE}
                  </button>
                </div>
              ) : (
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    variant="primary"
                    size="sm"
                    data-testid="other-computers-show-code"
                    disabled={!net.applied || busy !== ""}
                    title={net.applied ? undefined : needsNetwork}
                    onClick={() => void showCode()}
                  >
                    {busy === "code" ? "…" : SHOW_CODE}
                  </Button>
                  <Button
                    variant="secondary"
                    size="sm"
                    data-testid="other-computers-use-code"
                    aria-expanded={joining}
                    onClick={() => setJoining((v) => !v)}
                  >
                    {USE_CODE}
                  </Button>
                </div>
              )}
              {!view.code && !net.applied && (
                <p data-testid="other-computers-needs-network" className="text-[12px] text-zinc-500">
                  {needsNetwork}
                </p>
              )}

              {joining && !view.code && (
                <form
                  data-testid="other-computers-join"
                  className="space-y-3 rounded-lg border hairline p-3"
                  onSubmit={(e) => {
                    e.preventDefault();
                    if (canJoin) void join();
                  }}
                >
                  {!net.applied && (
                    <div
                      role="alert"
                      data-testid="other-computers-no-answers"
                      className="rounded-lg border border-tone-warn/30 bg-tone-warn/10 px-3 py-2 text-[12px] text-tone-warn space-y-1.5"
                    >
                      <p>{net.saved ? ANSWERS_AFTER_RESTART : ANSWERS_CANNOT_COME_BACK}</p>
                      <p className="text-[11px] text-zinc-300">
                        {net.saved
                          ? "Restart Iron Jarvis on this computer before pairing so replies can come back."
                          : "Turn on network access on this computer and restart before pairing so replies can come back."}
                      </p>
                    </div>
                  )}
                  <Field label={ADDRESS_LABEL}>
                    <input
                      data-testid="other-computers-address"
                      value={address}
                      onChange={(e) => setAddress(e.target.value)}
                      placeholder={ADDRESS_PLACEHOLDER}
                      autoComplete="off"
                      inputMode="url"
                      className="field w-full max-w-xs text-[13px]"
                    />
                  </Field>
                  <Field label={CODE_LABEL}>
                    <input
                      data-testid="other-computers-code-input"
                      value={code}
                      onChange={(e) => setCode(e.target.value)}
                      placeholder={CODE_PLACEHOLDER}
                      autoComplete="one-time-code"
                      inputMode="numeric"
                      maxLength={11}
                      className="field w-full max-w-[10rem] font-mono text-[13px]"
                    />
                  </Field>
                  <Field label={CALL_IT_LABEL}>
                    <input
                      data-testid="other-computers-call-it"
                      value={callIt}
                      onChange={(e) => setCallIt(e.target.value)}
                      placeholder={CALL_IT_PLACEHOLDER}
                      maxLength={40}
                      autoComplete="off"
                      className="field w-full max-w-xs text-[13px]"
                    />
                  </Field>
                  <Button
                    type="submit"
                    variant="primary"
                    size="sm"
                    data-testid="other-computers-pair"
                    disabled={!canJoin}
                    title={canJoin ? undefined : pairWhy ?? undefined}
                  >
                    {busy === "join" ? PAIRING : PAIR}
                  </Button>
                </form>
              )}
            </section>
          </>
        )}

        <details
          open={manualTunnelOpen}
          onToggle={(e) => setManualTunnelOpen(e.currentTarget.open)}
          data-testid="other-computers-manual-tunnel"
          className="border-t hairline pt-3"
        >
          <summary className="cursor-pointer select-none text-[12px] font-medium text-zinc-400 transition-colors hover:text-zinc-200">
            Advanced: manual tunnel
          </summary>
          {manualTunnelOpen && (
            <div className="mt-3">
              <AnotherJarvisCard embedded />
            </div>
          )}
        </details>
      </div>
    </Card>
  );
}

export default OtherComputers;
