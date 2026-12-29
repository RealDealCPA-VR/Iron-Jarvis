"use client";

/**
 * An app that SIGNS IN on this PC (v1.356.0, G60) — Microsoft 365 first.
 *
 * Two small pieces for the Directory card, both in the calm look the card's
 * other rows already use (no new boxes, theme tokens only):
 *
 * - `ChoiceField` — a field the user ANSWERS rather than types (the daemon
 *   sends it with `options`). Microsoft 365 asks "Which Microsoft account?":
 *   a work or school account and a personal one sign in through different
 *   Microsoft authorities, so the answer is part of the connection. Native
 *   radios in a fieldset: arrow keys move between answers, a screen reader
 *   hears the question as the group's name.
 *
 * - `AppSignIn` — the card's "Sign in to Microsoft" press. It opens a Build
 *   pane running the app's own sign-in (`lib/cliSignIn.launchAppSignIn`, the
 *   same door the Accounts rows' Sign in uses; the job is named by the
 *   daemon's row, `signin.cli`, never a command). That sign-in prints a web
 *   address and a code; the user finishes there. The connected app sees the
 *   sign-in without a restart (its server re-reads its saved sign-in before
 *   every use), so the press is the whole job.
 *
 * Its own file, not lib/api.ts (mocked wholesale by ~70 test files) and not
 * DirectoryPage (another lane's file); the Directory mounts both.
 */

import Link from "next/link";
import { useEffect, useId, useRef, useState } from "react";
import { Loader2, LogIn } from "lucide-react";
import { launchAppSignIn, paneHref } from "@/lib/cliSignIn";
import { CALM_ACTION } from "@/components/connections/endpointChip";

/** One answer to a choice field (GET /connectors `fields[].options`). */
export interface FieldOption {
  value: string;
  label: string;
  help?: string;
}

/** What a saved app's Sign in press needs (GET /connectors row `signin`):
 *  the Build set-up job to open, the press's words, the account kind. */
export interface AppSigninRow {
  cli: string;
  label: string;
  account?: string;
}

/** The link look the Accounts rows use for "Open the Build pane". */
const ROW_LINK =
  "font-medium text-accent-soft underline decoration-accent/40 underline-offset-2 transition-colors hover:text-accent";

/** A choice field, drawn as the card's other fields are: a small label, the
 *  answers, the field's help under them. */
export function ChoiceField({
  name,
  label,
  help,
  options,
  value,
  optional = false,
  autoFocus = false,
  onChange,
}: {
  name: string;
  label: string;
  help?: string;
  options: FieldOption[];
  value: string;
  optional?: boolean;
  autoFocus?: boolean;
  onChange: (value: string) => void;
}) {
  const group = `${useId()}-${name}`;
  return (
    <fieldset data-testid={`choice-${name}`} className="space-y-1">
      <legend className="text-[11px] font-medium text-zinc-400">
        {label}
        {!optional && <span className="ml-0.5 text-tone-danger">*</span>}
        {optional && <span className="ml-1 text-zinc-600">(optional)</span>}
      </legend>
      {options.map((o, i) => (
        <label
          key={o.value}
          className="flex cursor-pointer items-start gap-2.5 rounded-lg px-1 py-1 text-[12px] transition-colors hover:bg-white/[0.03]"
        >
          <input
            type="radio"
            name={group}
            value={o.value}
            checked={value === o.value}
            onChange={() => onChange(o.value)}
            autoFocus={autoFocus && i === 0}
            data-testid={`choice-${name}-${o.value}`}
            className="mt-0.5 h-3.5 w-3.5 shrink-0 accent-accent"
          />
          <span>
            <span className="text-zinc-200">{o.label}</span>
            {o.help && <span className="block text-[11px] text-zinc-500">{o.help}</span>}
          </span>
        </label>
      ))}
      {help && <span className="block text-[11px] leading-relaxed text-zinc-500">{help}</span>}
    </fieldset>
  );
}

/** The one sentence under a saved app, beside the press, while its sign-in
 *  has not been seen to land (v1.358.0: the daemon now ASKS the app —
 *  connectors/signin_seen — and the card reads "Sign in to … to finish"
 *  above this line until it says signed in). */
export function signInLine(signin: Pick<AppSigninRow, "account">): string {
  const who = (signin.account ?? "").trim();
  return who
    ? `It works once you sign in with your ${who.charAt(0).toLowerCase()}${who.slice(1)}.`
    : "It works once you sign in.";
}

/** v1.358.0 (lane 8D): the line once the app's own check says signed in —
 *  the account it names, when it names one (its sign-in address). */
export function signedInLine(account?: string | null): string {
  const who = (account ?? "").trim();
  return who ? `Signed in as ${who}.` : "Signed in.";
}

/** What the pane shows, said after the press. */
export const PANE_OPENED_LINE =
  "A Build terminal opened with a web address and a code. Open the address, type the code and sign in there.";

/** The card's Sign in press. `id` is the card's id (test ids). `signedIn`
 *  (v1.358.0): the daemon's check says the app is signed in — the line says
 *  so (and who), and the press stays for signing in again with another
 *  account. */
export function AppSignIn({
  id,
  signin,
  signedIn = false,
  account = "",
}: {
  id: string;
  signin: AppSigninRow;
  signedIn?: boolean;
  account?: string;
}) {
  const entityKey = `${id}\0${signin.cli}`;
  const [busy, setBusy] = useState(false);
  // undefined = not pressed yet; null = opened, pane id unknown.
  const [paneId, setPaneId] = useState<string | null | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevEntityRef = useRef(entityKey);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevEntityRef.current === entityKey) return;
    prevEntityRef.current = entityKey;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(false);
    setPaneId(undefined);
    setError(null);
  }, [entityKey]);

  async function start() {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    const gen = genRef.current;
    setBusy(true);
    setError(null);
    try {
      const opened = await launchAppSignIn(signin.cli);
      if (!mountedRef.current || genRef.current !== gen) return;
      setPaneId(opened);
    } catch (e) {
      if (!mountedRef.current || genRef.current !== gen) return;
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  return (
    <div data-testid={`connector-signin-${id}`} className="text-[11px] leading-relaxed text-zinc-500">
      {paneId !== undefined ? (
        <span data-testid={`connector-signin-hint-${id}`}>
          {PANE_OPENED_LINE}{" "}
          <Link href={paneHref(paneId)} className={ROW_LINK}>
            Open the Build terminal
          </Link>
        </span>
      ) : (
        <>
          <span className="block" data-testid={`connector-signin-state-${id}`}>
            {signedIn ? signedInLine(account) : signInLine(signin)}
          </span>
          <button
            type="button"
            data-testid={`connector-signin-press-${id}`}
            onClick={() => void start()}
            disabled={busy}
            className={`-ml-2.5 ${CALM_ACTION}`}
          >
            {busy ? (
              <Loader2 size={13} className="animate-spin motion-reduce:animate-none" aria-hidden />
            ) : (
              <LogIn size={13} aria-hidden />
            )}
            {signedIn ? `${signin.label} again` : signin.label}
          </button>
        </>
      )}
      {error && (
        <span role="alert" data-testid={`connector-signin-error-${id}`} className="mt-0.5 block text-tone-danger">
          {error}
        </span>
      )}
    </div>
  );
}
