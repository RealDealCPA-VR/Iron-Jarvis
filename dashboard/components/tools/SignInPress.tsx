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
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { safeExternalUrl } from "@/lib/safeExternalUrl";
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
  const [state, setState] = useState<{
    forName: string;
    phase: Phase;
    words: string;
    address: string;
    who: string;
    tools: number | undefined;
    names: string[];
  }>(() => ({
    forName: name,
    phase: "idle",
    words: "",
    address: "",
    who: company,
    tools: undefined,
    names: [],
  }));
  const sameServer = state.forName === name;
  const phase: Phase = sameServer ? state.phase : "idle";
  const words = sameServer ? state.words : "";
  const address = sameServer ? state.address : "";
  const who = sameServer ? state.who : company;
  const tools = sameServer ? state.tools : undefined;
  const names = sameServer ? state.names : [];
  const signedIn = useRef(onSignedIn);
  signedIn.current = onSignedIn;
  const opened = useRef(onOpened);
  opened.current = onOpened;
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  const checkLoadedRef = useRef(!checkFirst);
  const [checkRetrySeq, setCheckRetrySeq] = useState(0);
  const phaseRef = useRef<Phase>(phase);
  phaseRef.current = phase;
  const mountedRef = useRef(true);
  const openedOnce = useRef(false);
  const busyRef = useRef(false);
  const genRef = useRef(0);
  const prevNameRef = useRef(name);
  const path = `/mcp/servers/${encodeURIComponent(name)}/sign-in`;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevNameRef.current === name) return;
    prevNameRef.current = name;
    genRef.current += 1;
    busyRef.current = false;
    openedOnce.current = false;
    checkLoadedRef.current = !checkFirst;
    setState({
      forName: name,
      phase: "idle",
      words: "",
      address: "",
      who: company,
      tools: undefined,
      names: [],
    });
  }, [name, company]);

  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (checkFirst && !checkLoadedRef.current && phaseRef.current === "idle") {
      setCheckRetrySeq((n) => n + 1);
    }
  }, [epoch, checkFirst]);

  function takeDone(st: SignInWhere) {
    setState((cur) => ({
      ...(cur.forName === name
        ? cur
        : { forName: name, phase: "idle", words: "", address: "", who: company, tools: undefined, names: [] }),
      tools:
        typeof st.tools_ready === "number"
          ? st.tools_ready
          : typeof st.tools_loaded === "number"
            ? st.tools_loaded
            : undefined,
      names: Array.isArray(st.tool_names) ? st.tool_names.filter((n) => typeof n === "string").slice(0, 8) : [],
      phase: "done",
    }));
  }

  // 45-c: the chat's card. A page the tool already started is opened once,
  // by itself; a card read again first asks where the sign-in stands.
  useEffect(() => {
    let live = true;
    const mine = genRef.current;
    if (autoOpen && startAddress && !openedOnce.current) {
      openedOnce.current = true;
      const safeStart = safeExternalUrl(startAddress);
      if (!safeStart) {
        setState((cur) => ({
          ...(cur.forName === name
            ? cur
            : { forName: name, phase: "idle", words: "", address: "", who: company, tools: undefined, names: [] }),
          words: "Sign-in link was not a valid web address.",
          phase: "failed",
        }));
        return () => {
          live = false;
        };
      }
      setState((cur) => ({
        ...(cur.forName === name
          ? cur
          : { forName: name, phase: "idle", words: "", address: "", who: company, tools: undefined, names: [] }),
        address: safeStart,
        phase: "waiting",
      }));
      window.open(safeStart, "_blank", "noopener,noreferrer");
      opened.current?.();
      return () => {
        live = false;
      };
    }
    let ac: AbortController | null = null;
    if (checkFirst) {
      checkLoadedRef.current = false;
      ac = checkRetrySeq > 0 && typeof AbortController !== "undefined" ? new AbortController() : null;
      const req = ac ? get<SignInWhere>(path, { signal: ac.signal }) : get<SignInWhere>(path);
      void (async () => {
        try {
          const st = await req;
          if (!live || !mountedRef.current || genRef.current !== mine) return;
          checkLoadedRef.current = true;
          if (st.state === "signed_in") takeDone(st);
        } catch {
          if (live && mountedRef.current && genRef.current === mine) {
            checkLoadedRef.current = false;
          }
        }
      })();
    }
    return () => {
      live = false;
      ac?.abort();
    };
    // Read once per card: a new address is a new card (and retry on daemon reconnect if checkFirst failed).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, startAddress, checkRetrySeq]);

  async function press() {
    if (busyRef.current || phase === "starting") return;
    busyRef.current = true;
    const mine = genRef.current;
    setState((cur) => ({
      ...(cur.forName === name
        ? cur
        : { forName: name, phase: "idle", words: "", address: "", who: company, tools: undefined, names: [] }),
      phase: "starting",
      words: "",
    }));
    try {
      const res = await post<SignInStart>(path);
      if (!mountedRef.current || genRef.current !== mine) return;
      const safeUrl = safeExternalUrl(res?.address);
      if (!safeUrl) {
        setState((cur) => ({
          ...(cur.forName === name
            ? cur
            : { forName: name, phase: "idle", words: "", address: "", who: company, tools: undefined, names: [] }),
          words: "Sign-in link was not a valid web address.",
          phase: "failed",
        }));
        return;
      }
      setState((cur) => ({
        ...(cur.forName === name
          ? cur
          : { forName: name, phase: "idle", words: "", address: "", who: company, tools: undefined, names: [] }),
        address: safeUrl,
        who: res.company || (cur.forName === name ? cur.who : company),
        phase: "waiting",
      }));
      window.open(safeUrl, "_blank", "noopener,noreferrer");
    } catch (err) {
      if (!mountedRef.current || genRef.current !== mine) return;
      setState((cur) => ({
        ...(cur.forName === name
          ? cur
          : { forName: name, phase: "idle", words: "", address: "", who: company, tools: undefined, names: [] }),
        words: errorText(err),
        phase: "failed",
      }));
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
        setState((cur) => ({
          ...(cur.forName === name
            ? cur
            : { forName: name, phase: "idle", words: "", address: "", who: company, tools: undefined, names: [] }),
          words: notFinishedWords(who),
          phase: "failed",
        }));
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
          setState((cur) => ({
            ...(cur.forName === name
              ? cur
              : { forName: name, phase: "idle", words: "", address: "", who: company, tools: undefined, names: [] }),
            words: st.words || notFinishedWords(who),
            phase: "failed",
          }));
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
  }, [phase, path, who, name, company]);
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
          {safeExternalUrl(address) && (
            <a
              href={safeExternalUrl(address)}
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
            onClick={() =>
              setState((cur) => ({
                ...(cur.forName === name
                  ? cur
                  : { forName: name, phase: "idle", words: "", address: "", who: company, tools: undefined, names: [] }),
                phase: "idle",
              }))
            }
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
