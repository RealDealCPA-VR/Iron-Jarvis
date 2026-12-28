"use client";

/**
 * Next leaps 45-a: the ONE press that signs in to an extension reached by its
 * web address: "Sign in with <company>". The add door's outcome and the
 * extension's row in Tools both draw it (the same press when a sign-in runs
 * out: "needs you to sign in again").
 *
 *   press   -> POST /mcp/servers/{name}/sign-in answers the company's own page
 *              (`address`); it opens in the user's own browser
 *              (window.open: the desktop app hands it to the system browser,
 *              desktop/main.js setWindowOpenHandler -> openExternalIfSafe).
 *   waiting -> "Waiting for your browser…": GET /mcp/servers/{name}/sign-in
 *              every SIGN_IN_POLL_MS while this line is on screen and the page
 *              is visible, and at once when the window gets the focus back;
 *              it stops at "signed_in" (the tools are listed), at a failure
 *              (the daemon's words, and the press again), or after
 *              SIGN_IN_WAIT_LIMIT_MS.
 *
 * No token ever reaches the page: the daemon keeps it in its vault and
 * answers only the address to open.
 *
 * Next leaps 45-c: the chat's card for an extension added from chat draws
 * this same press. The chat's tool already started the sign-in after its
 * card (`startAddress`): the card opens that page ONCE by itself
 * (`autoOpen`, then `onOpened` so it is never opened again, also after a
 * reload) and waits; a card read again later asks first where the sign-in
 * stands (`checkFirst`) and says "signed in" with the tools that are ready
 * instead of offering the press.
 */

import { useEffect, useRef, useState } from "react";
import { LogIn } from "lucide-react";
import { ApiError, get, post } from "@/lib/api";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import { LoaderInline } from "@/components/ui";
import {
  SIGN_IN_POLL_MS,
  SIGN_IN_WAIT_LIMIT_MS,
  STOP_WAITING,
  notFinishedWords,
  openAgainLabel,
  signInLabel,
  signedInWords,
  toolsReadyWords,
  waitingWords,
  type SignInStart,
  type SignInWhere,
} from "@/lib/signInWords";

type Phase = "idle" | "starting" | "waiting" | "done" | "failed";

function errorText(err: unknown): string {
  return err instanceof ApiError ? err.message : String(err);
}

export function SignInPress({
  name,
  company,
  onSignedIn,
  quiet = false,
  startAddress = "",
  autoOpen = false,
  onOpened,
  checkFirst = false,
}: {
  name: string;
  company: string;
  /** Called once the sign-in finished (re-read the rows). */
  onSignedIn?: () => void;
  /** The row's small press (the add door's is the main button). */
  quiet?: boolean;
  /** 45-c: the company's page a sign-in ALREADY started (the chat's tool). */
  startAddress?: string;
  /** 45-c: open `startAddress` once, by itself, and wait. */
  autoOpen?: boolean;
  /** 45-c: called once that page was opened (the card remembers it). */
  onOpened?: () => void;
  /** 45-c: ask where the sign-in stands once before offering the press. */
  checkFirst?: boolean;
}) {
  const [phase, setPhase] = useState<Phase>("idle");
  const [words, setWords] = useState("");
  const [address, setAddress] = useState("");
  const [who, setWho] = useState(company);
  const [tools, setTools] = useState<number | undefined>(undefined);
  const [names, setNames] = useState<string[]>([]);
  const signedIn = useRef(onSignedIn);
  signedIn.current = onSignedIn;
  const opened = useRef(onOpened);
  opened.current = onOpened;
  const openedOnce = useRef(false);
  const busyRef = useRef(false);
  const genRef = useRef(0);
  const prevNameRef = useRef(name);
  const path = `/mcp/servers/${encodeURIComponent(name)}/sign-in`;

  useEffect(() => {
    if (prevNameRef.current === name) return;
    prevNameRef.current = name;
    genRef.current += 1;
    busyRef.current = false;
    openedOnce.current = false;
    setPhase("idle");
    setWords("");
    setAddress("");
    setWho(company);
    setTools(undefined);
    setNames([]);
  }, [name, company]);

  function takeDone(st: SignInWhere) {
    setTools(
      typeof st.tools_ready === "number"
        ? st.tools_ready
        : typeof st.tools_loaded === "number"
          ? st.tools_loaded
          : undefined,
    );
    setNames(Array.isArray(st.tool_names) ? st.tool_names.filter((n) => typeof n === "string").slice(0, 8) : []);
    setPhase("done");
  }

  // 45-c: the chat's card. A page the tool already started is opened once,
  // by itself; a card read again first asks where the sign-in stands.
  useEffect(() => {
    let live = true;
    const mine = genRef.current;
    if (autoOpen && startAddress && !openedOnce.current) {
      openedOnce.current = true;
      setAddress(startAddress);
      window.open(startAddress, "_blank", "noopener,noreferrer");
      setPhase("waiting");
      opened.current?.();
      return () => {
        live = false;
      };
    }
    if (checkFirst) {
      void (async () => {
        try {
          const st = await get<SignInWhere>(path);
          if (live && genRef.current === mine && st.state === "signed_in") takeDone(st);
        } catch {
          // Not known: the press stays offered.
        }
      })();
    }
    return () => {
      live = false;
    };
    // Read once per card: a new address is a new card.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, startAddress]);

  async function press() {
    if (busyRef.current || phase === "starting") return;
    busyRef.current = true;
    const mine = genRef.current;
    setPhase("starting");
    setWords("");
    try {
      const res = await post<SignInStart>(path);
      if (genRef.current !== mine) return;
      setAddress(res.address);
      if (res.company) setWho(res.company);
      window.open(res.address, "_blank", "noopener,noreferrer");
      setPhase("waiting");
    } catch (err) {
      if (genRef.current !== mine) return;
      setWords(errorText(err));
      setPhase("failed");
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
      }
    }
  }

  const checkRef = useRef<() => Promise<void>>(async () => {});
  useEffect(() => {
    if (phase !== "waiting") return;
    let live = true;
    let asking = false;
    const mine = genRef.current;
    const started = Date.now();
    async function check() {
      if (!live || asking || genRef.current !== mine) return;
      if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
      if (Date.now() - started > SIGN_IN_WAIT_LIMIT_MS) {
        setWords(notFinishedWords(who));
        setPhase("failed");
        return;
      }
      asking = true;
      try {
        const st = await get<SignInWhere>(path);
        if (!live || genRef.current !== mine) return;
        if (st.state === "signed_in") {
          takeDone(st);
          signedIn.current?.();
        } else if (st.state !== "waiting") {
          setWords(st.words || notFinishedWords(who));
          setPhase("failed");
        }
      } catch {
        // A missed read is asked again on the next tick.
      } finally {
        asking = false;
      }
    }
    checkRef.current = check;
    const onFocus = () => void check();
    window.addEventListener("focus", onFocus);
    return () => {
      live = false;
      checkRef.current = async () => {};
      window.removeEventListener("focus", onFocus);
    };
  }, [phase, path, who]);
  useVisibleInterval(() => void checkRef.current(), SIGN_IN_POLL_MS, phase === "waiting");

  if (phase === "done") {
    return (
      <span role="status" data-testid={`sign-in-done-${name}`} className="text-[12px] text-tone-success">
        {names.length ? toolsReadyWords(who, tools, names) : signedInWords(who, tools)}
      </span>
    );
  }

  const button = (
    <button
      type="button"
      data-testid={`sign-in-${name}`}
      onClick={() => void press()}
      disabled={phase === "starting" || phase === "waiting"}
      className={
        quiet
          ? "inline-flex items-center gap-1 rounded-md border border-amber-400/30 bg-amber-400/[0.08] px-2 py-0.5 text-[11px] font-medium text-amber-100 transition-colors hover:bg-amber-400/[0.14] disabled:opacity-50"
          : "btn-accent"
      }
    >
      {phase === "starting" ? (
        <LoaderInline label="Opening" />
      ) : (
        <>
          <LogIn size={quiet ? 11 : 14} aria-hidden /> {signInLabel(who)}
        </>
      )}
    </button>
  );

  return (
    <span className="inline-flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1" data-testid={`sign-in-area-${name}`}>
      {phase !== "waiting" && button}
      {phase === "waiting" && (
        <>
          <span role="status" data-testid={`sign-in-waiting-${name}`} className="text-[12px] text-zinc-300">
            {waitingWords(who)}
          </span>
          {address && (
            <a
              href={address}
              target="_blank"
              rel="noopener noreferrer"
              data-testid={`sign-in-open-again-${name}`}
              className="text-[12px] font-medium text-accent-soft underline underline-offset-2"
            >
              {openAgainLabel(who)}
            </a>
          )}
          <button
            type="button"
            data-testid={`sign-in-stop-${name}`}
            onClick={() => setPhase("idle")}
            className="text-[12px] font-medium text-zinc-400 hover:text-zinc-200"
          >
            {STOP_WAITING}
          </button>
        </>
      )}
      {phase === "failed" && words && (
        <span role="alert" data-testid={`sign-in-failed-${name}`} className="w-full text-[12px] text-tone-warn">
          {words}
        </span>
      )}
    </span>
  );
}
