"use client";

/**
 * The settings cards under a chat reply (calm UI redesign S3/S4).
 *
 *   ✓ Setting changed   Telegram notifications  Off → On      [Undo]
 *   🔒 Connect Notion    [ •••••••• ]                [Save securely]
 *
 * A change card's Undo finds its ledger action (GET /config/changes/{id})
 * and reverses it through the ordinary undo route — the same Undo the
 * Activity page has. A credential card posts the pasted value STRAIGHT to the
 * daemon (POST /config/secret): it never becomes a chat message, a tool
 * argument or a line in the transcript, and the field is cleared on save.
 *
 * v1.351.0 (G15): an APP's card says what the save did — "GitHub connected ·
 * 26 tools", "Saved, but its tools did not load — open Apps & tools", or what
 * an app with two keys still needs — and, while its reply is the newest, one
 * quiet Continue carries the user's task on (lib/appConnect).
 */

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import Link from "next/link";
import { ArrowRight, Check, Download as DownloadIcon, Eye, EyeOff, KeyRound, RotateCcw, Settings2 } from "lucide-react";
import { get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { Button } from "@/components/ui";
import { RehearsalReport } from "@/components/RehearsalReport";
import { StackPlanCard } from "@/components/chat/StackPlanCard";
import { FolderSortCard } from "@/components/chat/FolderSortCard";
import { RecordingCard } from "@/components/chat/RecordingCard";
import { SignInPress } from "@/components/tools/SignInPress";
import { chatSignInTitle } from "@/lib/signInWords";
import type { StackScope } from "@/lib/stackPlan";
import { RuleLines } from "@/components/RuleLines";
import { emitRecordChanged } from "@/lib/recordChanged";
import {
  settingsHrefFor,
  showValue,
  undoAnswerNote,
  undoRefusalWords,
  type ConfigCard,
  type ConfigChangeCard,
  type ModelDownloadCard,
  type SecretRequestCard,
  type SignInConfigCard,
} from "@/lib/configCards";
import { DownloadProgress } from "@/components/fleet/DownloadProgress";
import { ModelTryCard, type ChatModelNow } from "@/components/fleet/ModelTryCard";
import {
  DOWNLOAD_EVENT_TYPES,
  LIBRARY_HREF,
  NOT_READ_POLL_MS,
  READ_ENDS,
  REMOTE_POLL_MS,
  UNLISTED_AFTER_READS,
  cardRead,
  foldDownload,
  isRemoteDownload,
  notReadWords,
  readDownloadList,
  unlistedWords,
  useRemoteDownloadsPoll,
  type Download,
  type DownloadsPaired,
  type DownloadsRead,
} from "@/lib/modelLibrary";
import { useEvents } from "@/lib/useEvents";
import {
  connectedFromSave,
  connectedOf,
  connectedWords,
  notLoadedDoor,
  waitingWords,
  type AppConnected,
} from "@/lib/appConnect";

/**
 * Next leaps 43-a: a model download chat started (`model_download`, after its
 * once-only card). Name, where it comes from, its size and the free space
 * after (what the approval card said), then the SAME progress row and Cancel
 * as Model servers › Models. Read once when shown, then by the daemon's
 * events. 43-c: a download on another computer sends no event here, so while
 * it runs there (and only then) it is read again the way the Models tab reads
 * it (useRemoteDownloadsPoll); a download on this PC is never polled.
 *
 * 43-c (second review): a download the list no longer holds (older than the
 * newest 20, or on a computer that stopped listing it) is never shown as
 * running: the card says so in place of the row, and nothing is read again.
 * This PC's list is its own record, so one read decides; another computer's
 * after UNLISTED_AFTER_READS reads in a row (one it missed is not the end).
 *
 * 43-c (third review): only a computer that ANSWERED with its downloads, and
 * without this one, is said to no longer list it. When its computer's
 * downloads could not be read (the list's `read`: it did not answer, it
 * answered without them), the card says that, and asks again every
 * NOT_READ_POLL_MS while the window shows, so a download still running there
 * is shown again; one that says no for good ends the reading.
 *
 * 43-c (fourth review): the list's `paired` names every pairing, and the card
 * the pairing its download runs through (cardRead), so a computer that said
 * no before this card read, one no longer paired (READ_ENDS: the reading
 * ends) and one not heard from since this computer started (asked again by
 * the daemon at each read) are each said as they are.
 */
function ModelDownloadCardView({ card }: { card: ModelDownloadCard }) {
  const [rows, setRows] = useState<Download[]>([]);
  const remoteId = isRemoteDownload(card.id);
  // The server it runs on (`<server id>~<its id there>`).
  const serverId = card.id.split("~")[0];
  const [unlisted, setUnlisted] = useState(false);
  // Its computer's downloads could not be read this time, and why (null: read).
  const [notRead, setNotRead] = useState<DownloadsRead | "" | null>(null);
  // No read again before the first one has answered (one read at a time).
  const [readOnce, setReadOnce] = useState(false);
  const misses = useRef(0);
  const daemonEpoch = useDaemonEpoch();
  const pairing = card.pairing ?? "";
  const take = useCallback(
    (list: Download[], read: Record<string, DownloadsRead>, paired: DownloadsPaired) => {
      const mine = list.filter((d) => d.id === card.id);
      if (mine.length) {
        misses.current = 0;
        setNotRead(null);
        setRows(mine);
        return;
      }
      if (!remoteId) {
        setUnlisted(true);
        return;
      }
      const how = cardRead(serverId, pairing, read, paired);
      if (how !== "answered") {
        // Nothing was said about it: not a read that misses it.
        misses.current = 0;
        setNotRead(how);
        return;
      }
      setNotRead(null);
      misses.current += 1;
      if (misses.current >= UNLISTED_AFTER_READS) {
        setRows([]);
        setUnlisted(true);
      }
    },
    [card.id, remoteId, serverId, pairing],
  );
  useEffect(() => {
    let live = true;
    misses.current = 0;
    setUnlisted(false);
    setNotRead(null);
    setReadOnce(false);
    readDownloadList()
      .then((got) => {
        if (live) take(got.downloads, got.read, got.paired);
      })
      .catch(() => undefined)
      .finally(() => {
        if (live) setReadOnce(true);
      });
    return () => {
      live = false;
    };
  }, [take, daemonEpoch]);
  const { events } = useEvents(20, { types: DOWNLOAD_EVENT_TYPES });
  useEffect(() => {
    const mine = events.filter((e) => e.payload?.id === card.id);
    if (!mine.length) return;
    setRows((cur) => mine.slice().reverse().reduce((acc, e) => foldDownload(acc, e.payload), cur));
  }, [events, card.id]);
  const remote = rows[0]?.remote ?? remoteId;
  const row: Download = rows[0] ?? {
    id: card.id,
    node_id: card.node_id,
    model: card.model,
    name: card.name,
    bytes_total: card.bytes_total,
    bytes_done: 0,
    percent: card.bytes_total ? 0 : null,
    state: "downloading",
    error: "",
    server: card.server,
    // Not known from the card alone: a finished row claims the model menu
    // only from the daemon's own row or its ended event.
    in_menu: false,
    menu_step: "",
    remote,
    asked_by: "",
    // Chat started it from this computer, so its Cancel is this computer's.
    can_cancel: true,
  };
  useRemoteDownloadsPoll(
    remote && readOnce && !unlisted && !READ_ENDS.has(notRead ?? "") && row.state === "downloading",
    take,
    notRead === null ? REMOTE_POLL_MS : NOT_READ_POLL_MS,
  );
  // An event for it (this PC's own) still shows its row.
  const gone = unlisted && rows.length === 0;
  const unknown = !gone && remote && notRead !== null;
  return (
    <div
      data-testid="download-card"
      className="space-y-2 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3 text-xs text-zinc-300"
    >
      <p className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1">
        <DownloadIcon size={13} className="shrink-0 text-zinc-500" aria-hidden />
        <span className="min-w-0 break-words">
          {card.name} from {card.source || "its registry"} into {card.server || "your model server"}: {card.size_words}
          {card.free_after_words ? `, ${card.free_after_words}` : ""}.
        </span>
      </p>
      {gone ? (
        <p data-testid="download-card-unlisted" className="text-[12px] text-zinc-400">
          {unlistedWords(card.server, remote)}
        </p>
      ) : unknown ? (
        <p data-testid="download-card-not-read" className="text-[12px] text-zinc-400">
          {notReadWords(card.server, notRead ?? "")}
        </p>
      ) : (
        <DownloadProgress
          download={row}
          onChange={(next) => setRows((cur) => foldDownload(cur, next))}
          testId="download-card-row"
        />
      )}
      <Link href={LIBRARY_HREF} className="inline-flex items-center gap-1 text-[11px] text-accent-soft underline-offset-2 hover:underline">
        Open Model servers › Models <ArrowRight size={11} aria-hidden />
      </Link>
    </div>
  );
}

function ChangeCard({ card, onSettle }: { card: ConfigChangeCard; onSettle: (next: ConfigCard) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  // Next leaps 38-a: the page that lists this record reads it again (Chat
  // beside on Schedules: the row reads "Paused until" at once). Said once
  // per change in this window (lib/recordChanged), never for an undone one.
  useEffect(() => {
    if (!card.undone) emitRecordChanged(card.key, "landed", card.change_id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [card.change_id]);

  async function undo() {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      const found = await get<{ action_id: string; undone: boolean }>(
        `/config/changes/${encodeURIComponent(card.change_id)}`,
      );
      const res = found.undone
        ? null
        : await post<{ output?: string }>(`/undo/${encodeURIComponent(found.action_id)}`, {});
      if (!mountedRef.current) return;
      const note = card.title ? undoAnswerNote(res?.output) : "";
      onSettle({ ...card, undone: true, ...(note ? { undone_note: note } : {}) });
      emitRecordChanged(card.key, "undone");
    } catch (err) {
      if (mountedRef.current) setError(undoRefusalWords(err) || "Couldn't undo that — try again, or use Activity.");
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  // Leap 06-c: Rehearse is the main button; Undo is a text button beside it.
  const waits = Boolean(card.rehearse && !card.kept_live);
  // v1.448.0 (Wave A, A3): the option's display name, never the wire value.
  const oldShown = showValue(card.old, card.old_label);
  const newShown = showValue(card.new, card.new_label);
  if (card.undone) {
    return (
      <div data-testid="config-card-undone" className="text-[12px] text-zinc-500">
        <RotateCcw size={11} className="mr-1 inline align-[-1px]" aria-hidden />
        {card.title && card.undone_note
          ? `Undone — ${card.undone_note}`
          : card.title
          ? `Undone — ${card.label} is back to how it was.`
          : `Undone — ${card.label} is ${oldShown} again.`}
      </div>
    );
  }
  return (
    <div
      data-testid="config-card-change"
      className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border border-white/[0.08] bg-white/[0.02] px-3 py-2 text-[13px]"
    >
      <span className="inline-flex items-center gap-1.5 font-medium text-tone-success">
        <Check size={13} aria-hidden /> {card.title || "Setting changed"}
      </span>
      <span className="text-zinc-200" title={card.key}>
        {card.label}
      </span>
      <span className="text-zinc-400">
        {card.title && (card.old === null || card.old === undefined) ? (
          <span className="text-zinc-100">{newShown}</span>
        ) : card.title && (card.new === null || card.new === undefined) ? (
          <>was {oldShown}</>
        ) : (
          <>
            {oldShown} → <span className="text-zinc-100">{newShown}</span>
          </>
        )}
      </span>
      {card.restart && <span className="text-[12px] text-tone-warn">Takes full effect after a restart.</span>}
      <span className="ml-auto inline-flex items-center gap-2">
        {/* v1.448.0 (Wave A, A3): opens the setting's own row in Settings. */}
        <Link
          href={settingsHrefFor(card)}
          data-testid="config-card-settings-link"
          className="text-[12px] text-zinc-500 hover:text-zinc-300"
        >
          <Settings2 size={11} className="mr-1 inline align-[-1px]" aria-hidden />
          Settings
        </Link>
        <button
          type="button"
          onClick={() => void undo()}
          disabled={busy}
          className={
            waits
              ? "text-[12px] text-zinc-400 hover:text-zinc-200 disabled:opacity-50"
              : "rounded-lg border border-white/10 px-2.5 py-1 text-[12px] text-zinc-200 hover:border-white/20 disabled:opacity-50"
          }
        >
          Undo
        </button>
      </span>
      {/* Leap 05-a: a rule's card says When, Do, Where it works, Limits. */}
      {card.rule && <RuleLines lines={card.rule} testId="config-card-rule" />}
      {/* Leap 06-c: what Jarvis made waits to be kept. */}
      {card.rehearse && (
        <ReadyToRehearseSection card={card} onSettle={onSettle} />
      )}
      {error && (
        <p role="alert" className="basis-full text-[12px] text-tone-danger">
          {error}
        </p>
      )}
    </div>
  );
}

/** Next leaps 40-b: the reply a card is under — its turn and its chat. */
export interface CardReply {
  turnId?: string;
  threadId?: string | null;
}

/** The names the secure card's save carries besides the value: the reply's
 *  turn and chat, so the daemon writes the key's ledger row under that reply
 *  (`GET /changes?turn_id=` lists it). Nothing without a turn. */
export function replyStamp(reply: CardReply | null | undefined): { turn_id?: string; thread_id?: string } {
  const turn = typeof reply?.turnId === "string" ? reply.turnId.trim() : "";
  if (!turn) return {};
  const thread = typeof reply?.threadId === "string" ? reply.threadId.trim() : "";
  return thread ? { turn_id: turn, thread_id: thread } : { turn_id: turn };
}

/** Leap 06-c: "Ready to rehearse" under the card of a rule, schedule or goal
 *  Jarvis just made. Rehearse (the main button) runs it once, changing
 *  nothing, and shows its report here (Keep it there makes it live); Keep it
 *  without rehearsing (a text button) makes it live now. */
function ReadyToRehearseSection({
  card,
  onSettle,
}: {
  card: ConfigChangeCard;
  onSettle: (next: ConfigCard) => void;
}) {
  const ready = card.rehearse!;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [rehearsal, setRehearsal] = useState("");
  const [live, setLive] = useState(card.kept_live ? "Runs for real" : "");
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  async function rehearse() {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      const res = await post<{ id: string }>("/rehearsals", { kind: ready.kind, id: ready.id });
      if (!mountedRef.current) return;
      setRehearsal(res.id);
    } catch (err) {
      if (mountedRef.current) {
        setError(err instanceof Error && err.message ? err.message : "It could not be rehearsed. Try again.");
      }
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  async function keepLive() {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      const res = await post<{ words?: string }>("/rehearsals/live", { kind: ready.kind, id: ready.id });
      if (!mountedRef.current) return;
      setLive(typeof res.words === "string" && res.words ? res.words : "Runs for real.");
      onSettle({ ...card, kept_live: true });
      emitRecordChanged(card.key, "landed", card.change_id);
    } catch (err) {
      if (mountedRef.current) {
        setError(err instanceof Error && err.message ? err.message : "That did not change. Try again.");
      }
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  if (live) {
    return (
      <p data-testid="ready-to-rehearse-live" className="basis-full text-[12px] text-zinc-400">
        {live}
      </p>
    );
  }
  return (
    <div data-testid="ready-to-rehearse" className="basis-full space-y-1.5 pt-1">
      <p className="text-[12px] text-zinc-300">
        <span className="font-medium text-zinc-100">{ready.title || "Ready to rehearse"}</span>
        {ready.words ? <span className="text-zinc-400"> · {ready.words}</span> : null}
      </p>
      {rehearsal ? (
        <RehearsalReport
          id={rehearsal}
          onKept={() => {
            setLive("Kept. It runs for real from now on.");
            onSettle({ ...card, kept_live: true });
          }}
        />
      ) : (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <Button variant="primary" size="sm" onClick={() => void rehearse()} disabled={busy}>
            Rehearse
          </Button>
          <button
            type="button"
            onClick={() => void keepLive()}
            disabled={busy}
            className="text-[12px] text-zinc-400 hover:text-zinc-200 disabled:opacity-50"
          >
            Keep it without rehearsing
          </button>
        </div>
      )}
      {error && (
        <p role="alert" className="text-[12px] text-tone-danger">
          {error}
        </p>
      )}
    </div>
  );
}

export function CredentialCard({
  card,
  onSettle,
  onContinue,
  reply,
}: {
  card: SecretRequestCard;
  onSettle: (next: ConfigCard) => void;
  /** v1.351.0 (G15): carry the task on after an app connected. Given only
   *  while the reply holding this card is the newest and no turn runs. */
  onContinue?: () => void;
  /** Next leaps 40-b: the reply this card is under (`replyStamp`). */
  reply?: CardReply | null;
}) {
  const [value, setValue] = useState("");
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  /** v1.449.0 (readiness Wave C, item 25): the daemon tested the key before
   *  storing it and it failed — its words (never the key). The value stays
   *  in the box so a typo can be fixed; nothing was saved. */
  const [notSaved, setNotSaved] = useState("");
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  async function save(e: FormEvent) {
    e.preventDefault();
    if (busyRef.current || !value.trim()) return;
    busyRef.current = true;
    setBusy(true);
    setError("");
    setNotSaved("");
    try {
      const res = await post<{
        status: "stored" | "replaced" | "not_saved";
        action_id?: string;
        words?: string;
      }>("/config/secret", {
        name: card.name,
        value,
        // 40-b: names only — the key is the change of the reply it is under.
        ...replyStamp(reply),
      });
      if (!mountedRef.current) return;
      if (res.status === "not_saved") {
        setNotSaved(
          typeof res.words === "string" && res.words && !res.words.includes(value)
            ? res.words
            : "That key didn't pass its check. Nothing was saved.",
        );
        return;
      }
      setValue(""); // never kept in the page once saved
      // v1.351.0 (G15): what the app did, when it is an app's card (names,
      // a count and plain words — the daemon never answers with a value).
      const connected = connectedFromSave(card.name, res);
      onSettle({
        ...card,
        saved: res.status,
        ...(res.action_id ? { action_id: res.action_id } : {}),
        ...(connected ? { connected } : {}),
      } as ConfigCard);
    } catch (err) {
      if (!mountedRef.current) return;
      const detail = (err as { message?: string })?.message;
      setError(detail && !detail.includes(value) ? detail : "Couldn't save it — try again.");
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  async function undo() {
    if (busyRef.current || !card.action_id) return;
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      await post(`/undo/${encodeURIComponent(card.action_id)}`, {});
      if (!mountedRef.current) return;
      onSettle({ ...card, undone: true });
    } catch {
      if (mountedRef.current) setError("Couldn't undo that. Try again, or use Activity.");
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  if (card.undone) {
    return (
      <div data-testid="credential-card-undone" className="text-[12px] text-zinc-500">
        <RotateCcw size={11} className="mr-1 inline align-[-1px]" aria-hidden />
        Undone — {card.label} is back to how it was.
      </div>
    );
  }
  if (card.saved) {
    const connected = connectedOf(card);
    return (
      <div
        data-testid="credential-card-saved"
        className="flex flex-wrap items-center gap-3 rounded-xl border border-white/[0.08] bg-white/[0.02] px-3 py-2 text-[13px]"
      >
        {connected ? (
          <AppOutcome connected={connected} label={card.label} saved={card.saved} />
        ) : (
          <span className="inline-flex items-center gap-1.5 font-medium text-tone-success">
            <Check size={13} aria-hidden /> {card.label} {card.saved === "replaced" ? "replaced" : "saved"} securely
          </span>
        )}
        {connected && connected.tools > 0 && !connected.continued && onContinue && (
          <button
            type="button"
            data-testid="credential-card-continue"
            onClick={onContinue}
            title="Carry on with what you asked, now that it is connected"
            className="inline-flex h-7 items-center gap-1.5 rounded-lg px-2 text-[12px] text-accent-soft transition-colors hover:bg-accent/[0.08]"
          >
            Continue
            <ArrowRight size={12} aria-hidden />
          </button>
        )}
        {card.action_id && (
          <button
            type="button"
            onClick={() => void undo()}
            disabled={busy}
            className="ml-auto rounded-lg border border-white/10 px-2.5 py-1 text-[12px] text-zinc-200 hover:border-white/20 disabled:opacity-50"
          >
            Undo
          </button>
        )}
        {error && (
          <p role="alert" className="basis-full text-[12px] text-tone-danger">
            {error}
          </p>
        )}
      </div>
    );
  }
  const fieldId = `secret-${card.request_id}`;
  return (
    <form
      data-testid="credential-card"
      onSubmit={save}
      className="max-w-xl space-y-2 rounded-xl border border-white/[0.1] bg-white/[0.02] p-3"
    >
      <div className="flex items-center gap-2 text-[13px] font-semibold text-zinc-100">
        <KeyRound size={14} className="text-accent-soft" aria-hidden />
        {card.label}
      </div>
      <p className="text-[12px] text-zinc-400">
        {card.why ? `${card.why} ` : ""}Stored encrypted on this PC and never shown in the chat.
      </p>
      <div className="flex items-center gap-1.5">
        <label htmlFor={fieldId} className="sr-only">
          {card.label}
        </label>
        <input
          id={fieldId}
          type={show ? "text" : "password"}
          autoComplete="off"
          spellCheck={false}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={(e) => e.stopPropagation()}
          placeholder="Paste it here"
          className="field min-w-0 flex-1 font-mono text-[13px]"
        />
        <button
          type="button"
          onClick={() => setShow((s) => !s)}
          aria-label={show ? "Hide" : "Show"}
          className="grid h-8 w-8 place-items-center rounded-lg text-zinc-400 hover:text-zinc-100"
        >
          {show ? <EyeOff size={14} /> : <Eye size={14} />}
        </button>
      </div>
      {card.help && <p className="text-[11px] text-zinc-500">{card.help}</p>}
      {notSaved && (
        <p role="status" data-testid="credential-card-not-saved" className="text-[12px] text-tone-danger">
          {notSaved}
        </p>
      )}
      {error && (
        <p role="alert" className="text-[12px] text-tone-danger">
          {error}
        </p>
      )}
      <div className="flex justify-end">
        <Button type="submit" variant="primary" size="sm" disabled={busy || !value.trim()}>
          Save securely
        </Button>
      </div>
    </form>
  );
}

/** v1.351.0 (G15): the saved app card's one line — connected with its tool
 *  count, still waiting for another key, or saved but not loaded (with the
 *  way to the app's row). Quiet words in the card's own style. */
function AppOutcome({
  connected,
  label,
  saved,
}: {
  connected: AppConnected;
  label: string;
  saved: "stored" | "replaced";
}) {
  if (connected.tools > 0)
    return (
      <span data-testid="credential-card-connected" className="inline-flex items-center gap-1.5 font-medium text-tone-success">
        <Check size={13} aria-hidden /> {connectedWords(connected)}
      </span>
    );
  if (connected.waiting?.length)
    return (
      <span data-testid="credential-card-waiting" className="inline-flex flex-wrap items-center gap-x-1.5 text-zinc-300">
        <span className="inline-flex items-center gap-1.5 font-medium text-tone-success">
          <Check size={13} aria-hidden /> {label} {saved === "replaced" ? "replaced" : "saved"} securely
        </span>
        <span className="text-zinc-400">· {waitingWords(connected)}</span>
      </span>
    );
  // The words name Settings › Connections › Directory (where
  // the app's row shows why it did not start, with Test and Retry), so the
  // link goes there: `/marketplace` is that page's address. `/tools` is
  // "Tools & permissions", a different page (v1.351.0 review) — and the
  // right one for a TOOL SERVER the chat added (A2 review, v1.448.0): its
  // row there holds the load record and Retry (lib/appConnect.notLoadedDoor).
  const door = notLoadedDoor(connected);
  return (
    <span data-testid="credential-card-not-loaded" className="text-zinc-300" title={connected.reason || undefined}>
      Saved, but its tools did not load —{" "}
      <Link href={door.href} className="text-accent-soft underline-offset-2 hover:underline">
        {door.words}
      </Link>
    </span>
  );
}

/** Next leaps 45-c: an extension added from chat that signs in on its
 *  company's own page. The press, the waiting line and the "signed in"
 *  words are SignInPress's own (the same press the add door and the
 *  extension's row in Tools draw); this card opens the page the tool already
 *  started ONCE (never again after a reload: `opened` is kept on the
 *  message), and once signed in it says which tools are ready. */
function SignInCard({ card, onSettle }: { card: SignInConfigCard; onSettle: (next: ConfigCard) => void }) {
  const settle = useRef(onSettle);
  settle.current = onSettle;
  return (
    <div
      data-testid={`chat-sign-in-${card.name}`}
      className="min-w-0 rounded-lg border border-zinc-800 bg-zinc-900/60 px-3 py-2 text-[13px] text-zinc-200"
    >
      <p className="mb-1.5 break-words font-medium">{chatSignInTitle(card.name, card.company)}</p>
      <SignInPress
        name={card.name}
        company={card.company}
        startAddress={card.opened ? "" : card.address}
        autoOpen={!card.opened && Boolean(card.address)}
        onOpened={() => settle.current({ ...card, opened: true })}
        checkFirst
      />
    </div>
  );
}

export function ConfigCards({
  cards,
  onSettle,
  onContinue,
  stackScope,
  reply,
  pickModelHere = false,
  chatModel,
}: {
  cards: ConfigCard[];
  /** Store a card's new state on the message (Undo pressed, secret saved). */
  onSettle: (index: number, next: ConfigCard) => void;
  /** v1.351.0 (G15): Continue on a connected app's card (card index). Given
   *  only while the reply is the newest and no turn runs. */
  onContinue?: (index: number) => void;
  /** v1.564.0 (idea 31-a): the chat a sorting plan's press belongs to (its
   *  id and Local only), read at the press. */
  stackScope?: () => StackScope;
  /** Next leaps 40-b: the reply these cards are under (its turn and chat),
   *  sent with a secure card's save so the key is that reply's change. */
  reply?: CardReply | null;
  /** Next leaps 43-d: set ONLY by the chat page, which picks a tried model
   *  for its chat on "Use this model". Anywhere else (Chat beside) the card
   *  links to that chat with the model picked there. */
  pickModelHere?: boolean;
  /** Next leaps 43-d review (round 4): with `pickModelHere`, the open chat
   *  and the model it answers with now, so a try's card says "Picked for
   *  this chat" from the chat's own model, also when it mounts again. */
  chatModel?: ChatModelNow;
}) {
  if (!cards.length) return null;
  return (
    <div data-testid="config-cards" className="mt-2 space-y-2">
      {cards.map((c, i) =>
        c.kind === "download" ? (
          <ModelDownloadCardView key={`download:${c.id}`} card={c} />
        ) : c.kind === "try" ? (
          // Next leaps 43-d: a model tried on this chat's last questions; the
          // card reads the try itself. "Use this model" picks it here on the
          // chat page, and links to the chat everywhere else.
          <ModelTryCard
            key={`try:${c.id}`}
            start={c}
            inChat={pickModelHere}
            chatModel={pickModelHere ? chatModel : undefined}
          />
        ) : c.kind === "rehearsal" ? (
          // Leap 06-a: "rehearse it" — the report reads itself until it ends.
          <RehearsalReport key={`rehearsal-${c.rehearsal_id}`} id={c.rehearsal_id} />
        ) : c.kind === "stack" ? (
          // v1.564.0 (idea 31-a): a sorting plan, confirmed here.
          <StackPlanCard key={`stack:${c.plan_id}`} card={c} onSettle={(n) => onSettle(i, n)} scope={stackScope} />
        ) : c.kind === "folder_sort" ? (
          // Idea 31-b: a folder's sorting plan, confirmed here; one Undo.
          <FolderSortCard key={`folder_sort:${c.plan_id}`} card={c} onSettle={(n) => onSettle(i, n)} scope={stackScope} />
        ) : c.kind === "recording" ? (
          // Idea 33-a: a recording's transcript and checked notes; it reads
          // its job again while it works and is on screen.
          <RecordingCard key={`recording:${c.recording_id}`} card={c} onSettle={(n) => onSettle(i, n)} scope={stackScope} />
        ) : c.kind === "change" ? (
          <ChangeCard key={c.change_id} card={c} onSettle={(n) => onSettle(i, n)} />
        ) : c.kind === "sign_in" ? (
          // Next leaps 45-c: "add Notion" from chat: the company's own page.
          <SignInCard key={`sign_in:${c.name}:${c.address}`} card={c} onSettle={(n) => onSettle(i, n)} />
        ) : (
          <CredentialCard
            key={c.request_id}
            card={c}
            onSettle={(n) => onSettle(i, n)}
            onContinue={onContinue ? () => onContinue(i) : undefined}
            reply={reply}
          />
        ),
      )}
    </div>
  );
}
