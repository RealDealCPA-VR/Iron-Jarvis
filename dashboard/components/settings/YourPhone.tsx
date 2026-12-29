"use client";

/**
 * Your phone (next leaps 11-a): Settings › Connections › Your phone.
 *
 * 1. "Let a paired phone reach this PC" (the `phone_access` setting, which
 *    this card controls: SettingsHome CONTROLLED_IN_SECTION). Saved through
 *    the one settings writer, so the change has its Undo in the ledger; the
 *    door opens or closes at once (no restart).
 * 2. Add your phone: the six digits, the address to open on the phone and its
 *    QR code (the QR holds the address only; the digits are typed).
 * 3. The paired phones: when each was last used and from where, Rename,
 *    Switch off (it is refused at its next tap and its live view closes),
 *    Remove.
 *
 * 4. Next leaps 11-c, the secure address (optional): "Use a secure address"
 *    shows what it does first (the PC's name then appears in public
 *    certificate records) and runs only on "Use it"; "Stop using the secure
 *    address" asks once (also on the row of an address left at the door's
 *    old port, `stale`). Read (GET /phone/secure, which asks Tailscale) only
 *    while the door is open with Tailscale, once, and after its presses.
 *
 * Reads: on mount, after the daemon comes back, after a press, on a
 * `phone.*` event, and when a shown code runs out. Never on a clock.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { Smartphone } from "lucide-react";
import { ApiError, del, get, patch, post, put } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useEvents } from "@/lib/useEvents";
import { timeAgo } from "@/lib/format";
import { Button, Card, ConfirmButton, LoaderInline } from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import {
  ADD,
  ADD_STEPS,
  CODE_LABEL,
  CODE_TRIED_OUT,
  HOME_SCREEN_TIP,
  INTRO,
  NO_PHONES,
  PHONES_HEADING,
  PHONE_EVENT_TYPES,
  PHONE_SETTING_KEY,
  REMOVE,
  REMOVE_CONFIRM,
  RENAME,
  SAVE,
  SAVED_OFF,
  SAVED_ON,
  SECURE_HINT,
  SECURE_LABEL,
  SECURE_NO,
  SECURE_STOP,
  SECURE_STOP_CONFIRM,
  SECURE_YES,
  STOP_CODE,
  SWITCH_OFF,
  SWITCH_OFF_CONFIRM,
  TAILSCALE_STEPS,
  TITLE,
  TOGGLE_LABEL,
  canOfferSecure,
  cardsLine,
  decodeSecure,
  decodeView,
  doorLine,
  phoneLine,
  qrPicture,
  removeTitle,
  secureLine,
  switchOffTitle,
  type PairedPhone,
  type PhoneView,
  type SecureView,
} from "@/lib/yourPhone";

/** "Fri 14:05": when a phone's cards that always ask stop being answerable. */
function cardsTime(iso: string): string {
  const t = new Date(iso);
  if (Number.isNaN(t.getTime())) return iso;
  return t.toLocaleString(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit" });
}

/** A burst of events is one read. */
const EVENT_REREAD_MS = 600;

function failureWords(err: unknown, fallback: string): string {
  if (err instanceof ApiError && err.message) return err.message;
  return fallback;
}

function PhoneRow({
  phone,
  busy,
  onOff,
  onRemove,
  onRename,
}: {
  phone: PairedPhone;
  busy: boolean;
  onOff: () => void | Promise<void>;
  onRemove: () => void | Promise<void>;
  onRename: (name: string) => boolean | void | Promise<boolean | void>;
}) {
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(phone.name);
  const renamingRef = useRef(false);
  const cancelEdit = () => {
    setName(phone.name);
    setEditing(false);
  };
  return (
    <li className="flex flex-wrap items-center gap-2 py-2" data-testid={`phone-row-${phone.id}`}>
      <div className="min-w-0 flex-1">
        {editing ? (
          <form
            className="flex flex-wrap items-center gap-2"
            onSubmit={async (e) => {
              e.preventDefault();
              if (busy || renamingRef.current || !name.trim()) return;
              renamingRef.current = true;
              try {
                const ok = await onRename(name);
                if (ok !== false) setEditing(false);
              } finally {
                renamingRef.current = false;
              }
            }}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (e.key === "Escape") {
                e.preventDefault();
                e.stopPropagation();
                cancelEdit();
              }
            }}
          >
            <input
              aria-label={`New name for ${phone.name}`}
              className="field w-40 max-w-full text-[13px]"
              maxLength={40}
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
            <Button size="sm" type="submit" disabled={busy || !name.trim()}>
              {SAVE}
            </Button>
            <Button size="sm" type="button" variant="secondary" disabled={busy} onClick={cancelEdit}>
              Cancel
            </Button>
          </form>
        ) : (
          <div className="truncate text-[13px] text-zinc-200">{phone.name}</div>
        )}
        <div className="text-[12px] text-zinc-400">{phoneLine(phone, timeAgo)}</div>
        {cardsLine(phone, cardsTime) ? (
          <div className="break-words text-[12px] text-zinc-500" data-testid={`phone-cards-${phone.id}`}>
            {cardsLine(phone, cardsTime)}
          </div>
        ) : null}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {!editing && (
          <Button
            size="sm"
            disabled={busy}
            onClick={() => {
              setName(phone.name);
              setEditing(true);
            }}
          >
            {RENAME}
          </Button>
        )}
        {!phone.switchedOffAt && (
          <ConfirmButton
            label={SWITCH_OFF}
            confirmLabel={SWITCH_OFF_CONFIRM}
            title={switchOffTitle(phone.name)}
            testId={`phone-off-${phone.id}`}
            disabled={busy}
            onConfirm={onOff}
          />
        )}
        <ConfirmButton
          label={REMOVE}
          confirmLabel={REMOVE_CONFIRM}
          title={removeTitle(phone.name)}
          testId={`phone-remove-${phone.id}`}
          disabled={busy}
          onConfirm={onRemove}
        />
      </div>
    </li>
  );
}

export function YourPhone() {
  const [view, setView] = useState<PhoneView | null>(null);
  const [failure, setFailure] = useState<ApiError | null>(null);
  const [supported, setSupported] = useState(true);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [note, setNote] = useState("");
  const [qr, setQr] = useState<Record<string, string>>({});
  const epoch = useDaemonEpoch();
  const seq = useRef(0);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      seq.current += 1;
    };
  }, []);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const raw = await get<unknown>("/phone");
      if (!mountedRef.current || mine !== seq.current) return;
      setView(decodeView(raw));
      setFailure(null);
      setSupported(true);
    } catch (err) {
      if (!mountedRef.current || mine !== seq.current) return;
      // An older Iron Jarvis has no paired phones: show nothing broken.
      if (err instanceof ApiError && err.status === 404) {
        setSupported(false);
        return;
      }
      setFailure(err instanceof ApiError ? err : new ApiError(String(err), 0));
    }
  }, []);

  const take = useCallback((raw: unknown) => {
    seq.current += 1;
    setView(decodeView(raw));
  }, []);

  useEffect(() => {
    void load();
  }, [load, epoch]);

  // A phone paired, was switched off or renamed, or the code ended.
  const { events } = useEvents(5, { types: PHONE_EVENT_TYPES });
  const newest = events[0]?.id ?? "";
  const newestType = events[0]?.type ?? "";
  useEffect(() => {
    if (!newest) return;
    if (newestType === "phone.code_ended") setNote(CODE_TRIED_OUT);
    const t = setTimeout(() => void load(), EVENT_REREAD_MS);
    return () => clearTimeout(t);
  }, [newest, newestType, load]);

  // A shown code runs out: read once at that moment, so it is not left up.
  const codeEnds = view?.code?.expiresAt ?? "";
  useEffect(() => {
    if (!codeEnds) return;
    const wait = Date.parse(codeEnds) - Date.now();
    if (!Number.isFinite(wait)) return;
    const t = setTimeout(() => void load(), Math.min(Math.max(0, wait) + 500, 2_147_483_647));
    return () => clearTimeout(t);
  }, [codeEnds, load]);

  // 11-b review: a phone's day for the cards that always ask ends: read once
  // at that moment, so "can be answered on it until ..." is not left up.
  const cardsEnd = (view?.phones ?? [])
    .filter((p) => p.cardsHere && p.cardsUntil && !p.switchedOffAt && !p.idle)
    .map((p) => Date.parse(p.cardsUntil))
    .filter((t) => Number.isFinite(t))
    .reduce((a, b) => Math.min(a, b), Number.POSITIVE_INFINITY);
  useEffect(() => {
    if (!Number.isFinite(cardsEnd)) return;
    const wait = cardsEnd - Date.now();
    const t = setTimeout(() => void load(), Math.min(Math.max(0, wait) + 500, 2_147_483_647));
    return () => clearTimeout(t);
  }, [cardsEnd, load]);

  // The QR pictures for the shown code's addresses (fetched once per code).
  const shown = view?.code?.shown ?? "";
  const addressKey = (view?.addresses ?? []).join(",");
  useEffect(() => {
    if (!shown || !addressKey) {
      setQr({});
      return;
    }
    let live = true;
    const made: string[] = [];
    void (async () => {
      const next: Record<string, string> = {};
      for (const a of addressKey.split(",")) {
        if (!live) break;
        const url = await qrPicture(a);
        if (!url) continue;
        if (!live) {
          try {
            URL.revokeObjectURL(url);
          } catch {
            /* ignore */
          }
          break;
        }
        next[a] = url;
        made.push(url);
      }
      if (live) setQr(next);
    })();
    return () => {
      live = false;
      for (const u of made) {
        try {
          URL.revokeObjectURL(u);
        } catch {
          /* ignore */
        }
      }
    };
  }, [shown, addressKey]);

  async function press(fn: () => Promise<unknown>, fallback: string, after?: (raw: unknown) => void): Promise<boolean> {
    if (busyRef.current) return false;
    busyRef.current = true;
    setBusy(true);
    setNote("");
    try {
      const raw = await fn();
      if (!mountedRef.current) return false;
      if (after) after(raw);
      else void load();
      return true;
    } catch (err) {
      if (mountedRef.current) setNote(failureWords(err, fallback));
      return false;
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  // 11-c: the secure address, read once while the door is open with
  // Tailscale (it asks Tailscale: never on a clock), and after its presses.
  const [secure, setSecure] = useState<SecureView | null>(null);
  const [asking, setAsking] = useState(false);
  const doorReady = !!view && view.on && view.running && view.tailscale;
  const shownAddress = view?.secureAddress ?? "";
  const shownRef = useRef(shownAddress);
  shownRef.current = shownAddress;
  useEffect(() => {
    if (!doorReady) {
      setSecure(null);
      setAsking(false);
      return;
    }
    let live = true;
    void (async () => {
      try {
        const got = decodeSecure(await get<unknown>("/phone/secure"));
        if (!live) return;
        setSecure(got);
        // A secure address left at the door's old port says its words on
        // its own row (with Stop), not in the note.
        if (got.words && !got.stale) setNote(got.words);
        // Tailscale put the record right (it stopped serving, or serves it
        // now): the card's own view follows.
        if (got.address !== shownRef.current) void load();
      } catch {
        if (live) setSecure(null);
      }
    })();
    return () => {
      live = false;
    };
  }, [doorReady, epoch, load]);

  async function secureOn() {
    if (busyRef.current) return;
    // With Tailscale stopped, or without a name or https certificates, the
    // press asks the PC, which answers in words and runs nothing; with them
    // the card shows the ask.
    if (secure && secure.ask && secure.https) {
      setAsking(true);
      return;
    }
    await press(() => post("/phone/secure", { confirm: false }), "That could not be done. Try again.");
  }

  async function secureYes() {
    if (busyRef.current) return;
    setAsking(false);
    await press(
      () => post("/phone/secure", { confirm: true }),
      "That could not be done. Try again.",
      (raw) => {
        const got = decodeSecure(raw);
        setSecure(got);
        const said = (raw as { said?: unknown } | null)?.said;
        if (typeof said === "string" && said) setNote(said);
        void load();
      },
    );
  }

  async function secureOff() {
    await press(
      () => post("/phone/secure/off"),
      "That could not be done. Try again.",
      (raw) => {
        setSecure(decodeSecure(raw));
        const said = (raw as { said?: unknown } | null)?.said;
        if (typeof said === "string" && said) setNote(said);
        void load();
      },
    );
  }

  async function toggle(on: boolean) {
    await press(
      () => put("/settings/values", { values: { [PHONE_SETTING_KEY]: on } }),
      "That could not be saved. Try again.",
      () => {
        setNote(on ? SAVED_ON : SAVED_OFF);
        void load();
      },
    );
  }

  if (!supported) return null;

  return (
    <Card title={TITLE} icon={<Smartphone size={15} />}>
      <div className="space-y-4 text-[13px]" data-testid="your-phone">
        <p className="text-zinc-400">{INTRO}</p>
        {failure && !view && <LoadFailedLine thing="Your paired phones" error={failure} onRetry={() => void load()} />}
        {!view && !failure && <LoaderInline label="Reading your phones…" />}
        {view && (
          <>
            <div className="flex flex-wrap items-center gap-3">
              <button
                type="button"
                role="switch"
                aria-checked={view.on}
                aria-label={TOGGLE_LABEL}
                data-testid="phone-access-switch"
                disabled={busy}
                onClick={() => void toggle(!view.on)}
                className={`relative h-[18px] w-8 shrink-0 rounded-full border transition-colors disabled:opacity-60 ${
                  view.on ? "border-accent/40 bg-accent/30" : "border-white/10 bg-white/[0.05]"
                }`}
              >
                <span
                  className={`absolute top-1/2 h-3 w-3 -translate-y-1/2 rounded-full transition-all ${
                    view.on ? "left-[0.95rem] bg-accent" : "left-[3px] bg-zinc-400"
                  }`}
                />
              </button>
              <span className="text-zinc-200">{TOGGLE_LABEL}</span>
            </div>
            {doorLine(view) && (
              <p className="text-zinc-400" data-testid="phone-door-line">
                {doorLine(view)}
              </p>
            )}
            {view.on && !view.tailscale && (
              <ol className="list-decimal space-y-1 pl-5 text-zinc-300" data-testid="phone-tailscale-steps">
                {TAILSCALE_STEPS.map((s) => (
                  <li key={s}>{s}</li>
                ))}
              </ol>
            )}
            {view.on && view.running && view.tailscale && !view.code && (
              <Button
                variant="primary"
                disabled={busy}
                data-testid="phone-add"
                onClick={() => void press(() => post("/phone/code"), "A code could not be shown. Try again.", take)}
              >
                {ADD}
              </Button>
            )}
            {view.code && (
              <div className="space-y-3 rounded-lg border border-white/10 p-3" data-testid="phone-code">
                <ol className="list-decimal space-y-1 pl-5 text-zinc-300">
                  {ADD_STEPS.map((s) => (
                    <li key={s}>{s}</li>
                  ))}
                </ol>
                <div>
                  <div className="text-[12px] text-zinc-400">{CODE_LABEL}</div>
                  {/* H-33: never read into a page capture or a Point. */}
                  <div
                    className="font-mono text-2xl tracking-widest text-zinc-100"
                    data-testid="phone-code-digits"
                    data-no-page-context
                  >
                    {view.code.shown}
                  </div>
                </div>
                {view.pairUrls.map((u, i) => (
                  <div key={u} className="flex flex-wrap items-center gap-3">
                    {qr[view.addresses[i]] && (
                      // eslint-disable-next-line @next/next/no-img-element
                      <img
                        src={qr[view.addresses[i]]}
                        alt={`QR code of ${u}`}
                        width={160}
                        height={160}
                        className="rounded bg-white p-1"
                      />
                    )}
                    <code className="break-all text-zinc-200">{u}</code>
                  </div>
                ))}
                <p className="text-[12px] text-zinc-500" data-testid="phone-home-screen-tip">
                  {HOME_SCREEN_TIP}
                </p>
                <Button
                  size="sm"
                  disabled={busy}
                  onClick={() => void press(() => post("/phone/code/cancel"), "Try again.", take)}
                >
                  {STOP_CODE}
                </Button>
              </div>
            )}
            {doorReady && view.secureAddress && (
              <div className="flex flex-wrap items-center gap-2" data-testid="phone-secure">
                <p className="min-w-0 flex-1 break-all text-zinc-300" data-testid="phone-secure-line">
                  {secureLine(view.secureAddress)}
                </p>
                <ConfirmButton
                  label={SECURE_STOP}
                  confirmLabel={SECURE_STOP_CONFIRM}
                  title={SECURE_STOP}
                  testId="phone-secure-stop"
                  disabled={busy}
                  onConfirm={secureOff}
                />
              </div>
            )}
            {doorReady && !view.secureAddress && secure?.stale && (
              <div className="flex flex-wrap items-center gap-2" data-testid="phone-secure-stale">
                <p className="min-w-0 flex-1 break-words text-zinc-300" data-testid="phone-secure-stale-line">
                  {secure.words}
                </p>
                <ConfirmButton
                  label={SECURE_STOP}
                  confirmLabel={SECURE_STOP_CONFIRM}
                  title={SECURE_STOP}
                  testId="phone-secure-stale-stop"
                  disabled={busy}
                  onConfirm={secureOff}
                />
              </div>
            )}
            {doorReady && !view.secureAddress && canOfferSecure(secure) && !asking && (
              <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1" data-testid="phone-secure-offer">
                <button
                  type="button"
                  className="text-[12px] text-zinc-300 underline decoration-white/20 underline-offset-2 hover:text-zinc-100 disabled:opacity-60"
                  disabled={busy}
                  data-testid="phone-secure-use"
                  onClick={() => void secureOn()}
                >
                  {SECURE_LABEL}
                </button>
                <span className="text-[12px] text-zinc-500">{SECURE_HINT}</span>
              </div>
            )}
            {doorReady && asking && secure && (
              <div className="space-y-2 rounded-lg border border-white/10 p-3" data-testid="phone-secure-ask">
                <p className="break-words text-zinc-300">{secure.ask}</p>
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    size="sm"
                    variant="primary"
                    disabled={busy}
                    data-testid="phone-secure-yes"
                    onClick={() => void secureYes()}
                  >
                    {SECURE_YES}
                  </Button>
                  <Button size="sm" disabled={busy} data-testid="phone-secure-no" onClick={() => setAsking(false)}>
                    {SECURE_NO}
                  </Button>
                </div>
              </div>
            )}
            {doorReady && view.linkLines.length > 0 && (
              // H-24: which destinations' alerts end with the link and why
              // each other one does not (the same sentences chat says).
              <div className="space-y-1" data-testid="phone-link-lines">
                {view.linkLines.map((line) => (
                  <p key={line} className="break-words text-[12px] text-zinc-400">
                    {line}
                  </p>
                ))}
              </div>
            )}
            <div>
              <div className="mb-1 text-[12px] uppercase tracking-wide text-zinc-500">{PHONES_HEADING}</div>
              {view.phones.length === 0 ? (
                <p className="text-zinc-400">{NO_PHONES}</p>
              ) : (
                <ul className="divide-y divide-white/5">
                  {view.phones.map((p) => (
                    <PhoneRow
                      key={p.id}
                      phone={p}
                      busy={busy}
                      onOff={async () => {
                        await press(() => post(`/phone/devices/${encodeURIComponent(p.id)}/off`), "Try again.");
                      }}
                      onRemove={async () => {
                        await press(() => del(`/phone/devices/${encodeURIComponent(p.id)}`), "Try again.");
                      }}
                      onRename={(name) =>
                        press(() => patch(`/phone/devices/${encodeURIComponent(p.id)}`, { name }), "Try again.")
                      }
                    />
                  ))}
                </ul>
              )}
            </div>
          </>
        )}
        {note && (
          <p className="text-zinc-300" role="status" data-testid="phone-note">
            {note}
          </p>
        )}
      </div>
    </Card>
  );
}
