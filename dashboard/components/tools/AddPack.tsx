"use client";

/**
 * v1.343.0 ("add a pack in one paste"), lane K1: the "Add a pack" area of the
 * Tools page. Three doors, ONE preview list:
 *
 *   (a) Bring your tools from Claude, Codex, Cursor…: GET
 *       /mcp/import/sources, one group per app that has tools (label + file
 *       path); a file that could not be read is one quiet line, the places
 *       with nothing in them fold into one "Also looked in" line.
 *   (b) Paste from a website or README (advanced): one box that takes
 *       anything (a README's {"mcpServers": ...} block, a Codex TOML, an npx
 *       line, a URL); POST /mcp/import/preview renders the rows, "Add
 *       selected" posts POST /mcp/import/apply with the names and the typed
 *       overrides.
 *   (c) HTTP server: a URL (the transport read off it: /sse means SSE, else
 *       HTTP), with the server type, header rows and a token under More
 *       options -> POST /mcp/servers.
 *
 * v1.354.0 (G49, "import that explains itself"): the door a new user meets
 * FIRST is (a); every row says in one line what the tool does (the catalog's
 * blurb the daemon matched by package; v1.360.0: else what it IS, its name
 * in words and the program it runs here or its web address's host, and once
 * it is added the tools it loaded) and keeps
 * the launch command and key names under Details; the outcome lists the tool
 * names a pack loaded and where to switch it on in a chat; a pack that did
 * not start offers a button to its row (and Install Node.js when the reason
 * names it). (G50) a server its app has switched off is listed unticked,
 * "turned off in <app>"; one already connected here another way reads
 * "already connected" / "already a memory source". Words: lib/addPackWords.
 *
 * VALUES NEVER RENDER. A preview row carries key and header NAMES only; the
 * override boxes are password fields whose text goes to the apply route and
 * nowhere else. The text the user pasted is re-sent to the apply route as
 * is (the daemon re-parses it; the browser never holds a parsed value).
 */

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { Check, ChevronRight, ClipboardPaste, FolderInput, Globe, Plus, TriangleAlert, X } from "lucide-react";
import { ApiError, get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { onTabListKeyDown } from "@/lib/tabListKeyDown";
import { Badge, ErrorNote, LoaderInline, SuccessNote, WarnNote } from "@/components/ui";
import { addedButNotStarted, packDidNotStart } from "@/lib/packStartWords";
import { appName, listWords } from "@/lib/importDiscovery";
import {
  ADDED_OFF_FAR,
  ADDED_OFF_TAIL,
  ADDED_OFF_WORDS,
  ALREADY_ADDED_HEADING,
  NOTHING_NEW_WORDS,
  DOOR_LABELS,
  PASTE_APP,
  TOOLS_ROWS_HREF,
  USE_IN_CHAT,
  addedSwitchedOff,
  askHint,
  askedNames,
  existsWords,
  looksSecretName,
  signedInWords,
  isOff,
  mentionsNode,
  offWords,
  rowAbout,
  showPackRow,
  splitRowTail,
  startsTicked,
  toolNamesLine,
  transportFromUrl,
  type ImportRow,
} from "@/lib/addPackWords";
import { transportTitle, webAddressWords } from "@/lib/extensionWords";
import { addedNeedsSignInWords } from "@/lib/signInWords";
import { StatusChip } from "./chips";
import { SignInPress } from "./SignInPress";
import { RUNTIME_HELP } from "./meta";
import {
  httpServerBody,
  nameFromUrl,
  rowLaunch,
  rowStatus,
  safeName,
  type ApplyResult,
  type ImportSource,
  type PreviewResult,
} from "@/lib/mcpImport";

type Door = "paste" | "sources" | "http";

/** v1.354.0 (G49): the sources door first, the paste box named as the
 *  advanced way. */
const DOORS: { id: Door; label: string; icon: ReactNode }[] = [
  { id: "sources", label: DOOR_LABELS.sources, icon: <FolderInput size={13} aria-hidden /> },
  { id: "paste", label: DOOR_LABELS.paste, icon: <ClipboardPaste size={13} aria-hidden /> },
  { id: "http", label: DOOR_LABELS.http, icon: <Globe size={13} aria-hidden /> },
];

/** Overrides as typed: pack name -> KEY -> value. Only non-empty values
 *  reach the route. */
type Overrides = Record<string, Record<string, string>>;

function errorText(err: unknown): string {
  return err instanceof ApiError ? err.message : String(err);
}

function cleanOverrides(ov: Overrides, names: string[]): Overrides {
  const out: Overrides = {};
  for (const n of names) {
    const kv = ov[n] ?? {};
    const kept: Record<string, string> = {};
    for (const [k, v] of Object.entries(kv)) if (v !== "") kept[k] = v;
    if (Object.keys(kept).length > 0) out[n] = kept;
  }
  return out;
}

/** The quiet fold the rows keep their launch details in (the Tools page's
 *  "Last output" fold, same look). */
const FOLD_SUMMARY =
  "flex w-fit cursor-pointer select-none items-center gap-1 text-[11px] font-medium text-zinc-500 transition-colors hover:text-zinc-300 [&::-webkit-details-marker]:hidden";
const FOLD_CHEVRON = "transition-transform duration-200 group-open:rotate-90 motion-reduce:transition-none";

/** An action inside a sentence (Install Node.js, Open its row): a link look,
 *  the accent ink, never a box. */
const INLINE_ACTION =
  "font-medium text-accent-soft underline underline-offset-2 transition-colors hover:text-accent";

/** "Install Node.js" (the catalog's own download page), beside a reason or a
 *  note that names Node. */
function InstallNode({ testId }: { testId: string }) {
  return (
    <a href={RUNTIME_HELP.Node.href} target="_blank" rel="noopener noreferrer" data-testid={testId} className={INLINE_ACTION}>
      Install Node.js
    </a>
  );
}

/* ---------------------------------------------------------------- rows */

/** The one preview list every door ends in. `app` names where the rows came
 *  from ("turned off in <app>"); `detailsOpen` opens each row's Details (the
 *  paste door: the user typed the config); `loaded` (v1.360.0, G49) = the
 *  tool names of the packs this door just added, which take over a row's
 *  one line. */
function PreviewList({
  rows,
  selected,
  onToggle,
  overrides,
  onOverride,
  app,
  showOrigin = false,
  detailsOpen = false,
  loaded,
}: {
  rows: ImportRow[];
  selected: Set<string>;
  onToggle: (name: string) => void;
  overrides: Overrides;
  onOverride: (name: string, key: string, value: string) => void;
  app: string;
  showOrigin?: boolean;
  detailsOpen?: boolean;
  loaded?: Record<string, string[]>;
}) {
  if (rows.length === 0) return null;
  // v1.461.0 (the owner: "if the tools are already added, then they should
  // just be listed and not shown as potentially new tools to add"): a row
  // that is already here has no tick box and is never counted; it is listed
  // apart, under the new ones.
  const fresh = rows.filter((r) => !r.exists);
  const added = rows.filter((r) => r.exists);
  return (
    <div className="mt-3 space-y-3" data-testid="import-preview">
      {fresh.length > 0 && (
    <ul className="space-y-2" data-testid="import-new">
      {fresh.map((row) => {
        const st = rowStatus(row);
        const isHttp = row.transport === "http" || row.transport === "sse";
        // v1.356.0 (G74): a row with no command reads "a program on this PC"
        // (it read "stdio"). Fix round: an address row says how it connects
        // in the editor's words (it read "HTTP"/"SSE" — and this fold opens
        // by itself on a row that asks for a value); the protocol rides the
        // chip's title.
        const launcher = isHttp
          ? webAddressWords(row.transport)
          : (row.command ?? "").trim() || "a program on this PC";
        const launcherTitle = isHttp ? transportTitle(row.transport) : undefined;
        // The secret env keys, and (next leaps 45-b) every value the config
        // marks as a password, whatever it is called: a password box, kept
        // in the vault.
        const secretKeys = [...new Set([...(row.secret_keys ?? []), ...(row.secret_asks ?? [])])];
        // v1.355.0: the secret keys plus every placeholder the config left.
        const asked = askedNames(row);
        const envKeys = (row.env_keys ?? []).filter((k) => !asked.includes(k));
        const headerNames = row.header_names ?? [];
        const off = isOff(row);
        return (
          <li
            key={`${row.origin ?? ""}:${row.name}`}
            data-testid={`import-row-${row.name}`}
            data-off={off ? "1" : undefined}
            className="rounded-xl border border-white/[0.06] bg-white/[0.015] px-3 py-2"
          >
            <div className="flex flex-wrap items-center gap-2">
              <input
                type="checkbox"
                data-testid={`import-pick-${row.name}`}
                checked={selected.has(row.name)}
                onChange={() => onToggle(row.name)}
                aria-label={`Add ${row.name}`}
                className="h-4 w-4 accent-accent"
              />
              <span className="font-mono text-sm font-semibold text-zinc-100">{row.name}</span>
              {off ? (
                <Badge value={offWords(app)} tone="slate" variant="calm" keepCase data-testid={`import-off-${row.name}`} />
              ) : st.status === "available" ? null : (
                <StatusChip status={st.status} needs={st.needs} />
              )}
              {secretKeys.length > 0 && (
                <Badge value={`${secretKeys.length} in vault`} tone="violet" variant="calm" keepCase />
              )}
            </div>
            {/* v1.354.0 (G49): what it does, in one line (v1.360.0: what it
                is, then the tools it loaded once added). */}
            <p className="mt-1 text-[12px] text-zinc-400" data-testid={`import-about-${row.name}`}>
              {rowAbout(row, app, loaded?.[row.name])}
            </p>
            {/* v1.355.0: a sign-in of the same name is not this server. */}
            {signedInWords(row) && (
              <p className="mt-1 text-[12px] text-zinc-500" data-testid={`import-signed-in-${row.name}`}>
                {signedInWords(row)}
              </p>
            )}
            {row.launcher_note && (
              <p className="mt-1 text-[12px] text-tone-warn" data-testid={`import-note-${row.name}`}>
                {row.launcher_note}
                {mentionsNode(row.launcher_note) && (
                  <>
                    {" "}
                    <InstallNode testId={`import-install-node-${row.name}`} />
                  </>
                )}
              </p>
            )}
            {/* v1.354.0 (G49): the launch command and the key names, folded. */}
            <details
              className="group mt-1"
              // v1.355.0: a row that needs a typed value opens on it.
              open={detailsOpen || (row.asks?.length ?? 0) > 0 || undefined}
              data-testid={`import-details-${row.name}`}
            >
              <summary className={FOLD_SUMMARY}>
                <ChevronRight size={12} className={FOLD_CHEVRON} aria-hidden />
                Details
              </summary>
              <div className="mt-1 flex flex-wrap items-center gap-2">
                <Badge value={launcher} tone="slate" variant="calm" keepCase title={launcherTitle} data-testid={`import-launcher-${row.name}`} />
                <div className="min-w-0 flex-1 overflow-x-auto">
                  <code className="whitespace-pre font-mono text-[11px] text-zinc-500">{rowLaunch(row)}</code>
                </div>
              </div>
              {showOrigin && row.origin && row.origin !== "paste" && (
                <p className="mt-1 truncate text-[11px] text-zinc-600" title={row.origin}>
                  from {row.origin}
                </p>
              )}
              {(envKeys.length > 0 || headerNames.length > 0) && (
                <p className="mt-1 text-[11px] text-zinc-500">
                  {envKeys.length > 0 && <span>Uses {envKeys.join(", ")}</span>}
                  {envKeys.length > 0 && headerNames.length > 0 && <span> and </span>}
                  {headerNames.length > 0 && <span>headers {headerNames.join(", ")}</span>}
                </p>
              )}
              {asked.length > 0 && (
                <div className="mt-2 space-y-1">
                  {asked.map((key) => (
                    <label key={key} className="flex items-center gap-2">
                      <span className="w-44 shrink-0 truncate font-mono text-[11px] text-zinc-400">{key}</span>
                      <input
                        type={secretKeys.includes(key) || looksSecretName(key) ? "password" : "text"}
                        autoComplete="off"
                        data-testid={`override-${row.name}-${key}`}
                        value={overrides[row.name]?.[key] ?? ""}
                        onChange={(e) => onOverride(row.name, key, e.target.value)}
                        placeholder={askHint(row, key)}
                        className="field flex-1 px-2 py-1 font-mono text-[12px]"
                      />
                    </label>
                  ))}
                  {asked.some((k) => secretKeys.includes(k) || looksSecretName(k)) && (
                    <span className="block text-[11px] leading-relaxed text-zinc-500">
                      Kept in the encrypted vault, never in the config file.
                    </span>
                  )}
                </div>
              )}
            </details>
          </li>
        );
      })}
    </ul>
      )}
      {added.length > 0 && <AddedRows rows={added} app={app} loaded={loaded} />}
    </div>
  );
}

/** The rows already here, only listed: the name, how it is here and what it
 *  is, with no tick box and no Details (nothing about them can be changed
 *  from this door; their own row in Tools is where they are managed). */
function AddedRows({
  rows,
  app,
  loaded,
}: {
  rows: ImportRow[];
  app: string;
  loaded?: Record<string, string[]>;
}) {
  return (
    <div data-testid="import-added">
      <p className="text-[12px] font-medium text-zinc-500">{ALREADY_ADDED_HEADING}</p>
      <ul className="mt-1 space-y-1">
        {rows.map((row) => (
          <li
            key={`${row.origin ?? ""}:${row.name}`}
            data-testid={`import-row-${row.name}`}
            data-added="1"
            className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 px-1 text-[12px]"
          >
            <Check size={12} aria-hidden className="shrink-0 self-center text-zinc-500" />
            <span className="font-mono font-semibold text-zinc-300">{row.name}</span>
            <Badge value={existsWords(row)} tone="slate" variant="calm" keepCase data-testid={`import-exists-${row.name}`} />
            <span className="min-w-0 text-zinc-500" data-testid={`import-about-${row.name}`}>
              {rowAbout(row, app, loaded?.[row.name])}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** v1.354.0 (G49): the way to a pack's row from the outcome. On the Tools
 *  page (`rowsHere`) a button that scrolls to the row below, opens its last
 *  output and puts the focus on its Retry; elsewhere (the Directory) a link
 *  to the Tools page's packs. */
function RowJump({
  name,
  label,
  rowsHere,
  farLabel = "Open its row in Tools to retry.",
}: {
  name: string;
  label: string;
  rowsHere: boolean;
  /** v1.356.0 (G78): the words of the link from a page without the rows. */
  farLabel?: string;
}) {
  const [missed, setMissed] = useState(false);
  if (!rowsHere) {
    return (
      <Link href={TOOLS_ROWS_HREF} data-testid={`import-open-row-${name}`} className={INLINE_ACTION}>
        {farLabel}
      </Link>
    );
  }
  return (
    <>
      <button
        type="button"
        data-testid={`import-open-row-${name}`}
        onClick={() => setMissed(!showPackRow(name))}
        className={INLINE_ACTION}
      >
        {label}
      </button>
      {missed && (
        <span role="status" className="text-zinc-500" data-testid={`import-row-missing-${name}`}>
          Its row is under Connected extensions below.
        </span>
      )}
    </>
  );
}

/** The tool names each pack loaded, read ONCE after an apply that started
 *  at least one pack (GET /mcp/servers `tool_names`). `null` until read;
 *  a failed read leaves the outcome as it was (counts only). v1.360.0: read
 *  by the door, so the outcome AND the preview rows share the one read. */
function useToolNames(result: ApplyResult | null): Record<string, string[]> | null {
  const [names, setNames] = useState<Record<string, string[]> | null>(null);
  useEffect(() => {
    if (!result || !result.added.some((a) => !packDidNotStart(a))) return;
    let live = true;
    get<{ servers?: { name?: unknown; tool_names?: unknown }[] }>("/mcp/servers")
      .then((res) => {
        if (!live) return;
        const map: Record<string, string[]> = {};
        for (const s of res?.servers ?? []) {
          if (s && typeof s.name === "string" && Array.isArray(s.tool_names)) {
            map[s.name] = s.tool_names.filter((n): n is string => typeof n === "string");
          }
        }
        setNames(map);
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [result]);
  return names;
}

/** v1.360.0 (G49): the tool names of the packs THIS apply added and started,
 *  by pack name (a pack added switched off, or one that did not start, has
 *  none). They take over each such row's one line. */
function addedTools(result: ApplyResult | null, names: Record<string, string[]> | null): Record<string, string[]> {
  const out: Record<string, string[]> = {};
  if (!result || !names) return out;
  for (const a of result.added) {
    if (addedSwitchedOff(a) || packDidNotStart(a)) continue;
    const list = names[a.name];
    if (list && list.length > 0) out[a.name] = list;
  }
  return out;
}

/** What apply answered, row by row. v1.351.0 (G08): a pack that loaded NO
 *  tools was saved but did not start, so its row carries the warning triangle
 *  and "Added, but it didn't start: <why>." in the warn tone, never the green
 *  check. v1.354.0 (G49): "Open its row below to retry." is a button to the
 *  row, a started pack names its tools, and the outcome ends with where to
 *  switch them on in a chat. */
function ApplyOutcome({
  result,
  rowsHere,
  toolNames,
  onSignedIn,
}: {
  result: ApplyResult;
  rowsHere: boolean;
  /** The door's one read of GET /mcp/servers (useToolNames). */
  toolNames: Record<string, string[]> | null;
  /** Next leaps 45-a: a sign-in finished from this outcome (the page
   *  re-reads its Tools list, as after an add). */
  onSignedIn?: () => void;
}) {
  const anyStarted = result.added.some((a) => !packDidNotStart(a));
  return (
    <div className="mt-3 space-y-1" data-testid="import-outcome">
      {result.added.map((a) => {
        // v1.356.0 (G78): added switched off (it was off in its app) — saved,
        // not started on purpose: never the warn triangle.
        const off = addedSwitchedOff(a);
        // Next leaps 45-a: added, and it signs in through the browser.
        const signIn = (a as { sign_in?: { needed?: boolean; company?: string } | null }).sign_in;
        if (!off && signIn?.needed) {
          return (
            <div
              key={`added:${a.name}`}
              data-testid={`import-result-${a.name}`}
              data-outcome="sign-in"
              className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-zinc-300"
            >
              <span className="font-mono font-semibold text-zinc-100">{a.name}</span>
              <span>{addedNeedsSignInWords(signIn.company ?? "")}</span>
              <SignInPress name={a.name} company={signIn.company ?? ""} onSignedIn={onSignedIn} quiet />
            </div>
          );
        }
        const notStarted = !off && packDidNotStart(a);
        const { head, tail } = splitRowTail(addedButNotStarted(a.note));
        const names = toolNamesLine(toolNames?.[a.name]);
        return (
          <div
            key={`added:${a.name}`}
            data-testid={`import-result-${a.name}`}
            data-outcome={off ? "off" : notStarted ? "not-started" : "ok"}
            className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-zinc-300"
          >
            {notStarted ? (
              <TriangleAlert size={12} className="text-tone-warn" aria-hidden data-testid={`import-warn-${a.name}`} />
            ) : (
              <Check size={12} className={off ? "text-zinc-500" : "text-tone-success"} aria-hidden />
            )}
            <span className="font-mono font-semibold text-zinc-100">{a.name}</span>
            {off ? (
              <>
                <span className="text-zinc-400" data-testid={`import-off-added-${a.name}`}>
                  {ADDED_OFF_WORDS}
                </span>{" "}
                <RowJump name={a.name} label={ADDED_OFF_TAIL} rowsHere={rowsHere} farLabel={ADDED_OFF_FAR} />
              </>
            ) : notStarted ? (
              <>
                <span className="text-tone-warn">{head}</span>{" "}
                {tail && <RowJump name={a.name} label={tail} rowsHere={rowsHere} />}
                {mentionsNode(a.note) && <InstallNode testId={`import-install-node-${a.name}`} />}
              </>
            ) : a.note ? (
              <span className="text-tone-warn">{a.note}</span>
            ) : (
              <span data-testid={`import-tools-${a.name}`}>
                {a.tools_loaded} tool{a.tools_loaded === 1 ? "" : "s"} ready
                {names ? `: ${names}` : ""}
              </span>
            )}
          </div>
        );
      })}
      {result.skipped.map((s) => (
        <div
          key={`skipped:${s.name}`}
          data-testid={`import-skipped-${s.name}`}
          className="flex flex-wrap items-center gap-2 text-[12px] text-zinc-500"
        >
          <X size={12} aria-hidden />
          <span className="font-mono text-zinc-300">{s.name}</span>
          <span>skipped: {s.why}</span>
        </div>
      ))}
      {anyStarted && (
        <p className="pt-1 text-[12px] text-zinc-500" data-testid="import-use-in-chat">
          {USE_IN_CHAT}
        </p>
      )}
    </div>
  );
}

/* ------------------------------------------------------------- selection */

/** The rows ticked when a list arrives: new here and switched on in their
 *  app (v1.354.0: a server its app turned off starts unticked). */
function pickable(rows: ImportRow[]): Set<string> {
  return new Set(rows.filter(startsTicked).map((r) => r.name));
}

function useSelection(initial: ImportRow[] = []) {
  const [selected, setSelected] = useState<Set<string>>(() => pickable(initial));
  const [overrides, setOverrides] = useState<Overrides>({});
  const seed = (rows: ImportRow[]) => {
    setSelected(pickable(rows));
    setOverrides({});
  };
  const toggle = (name: string) =>
    setSelected((s) => {
      const next = new Set(s);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  const setOverride = (name: string, key: string, value: string) =>
    setOverrides((o) => ({ ...o, [name]: { ...(o[name] ?? {}), [key]: value } }));
  // A typed value is consumed by the apply: once it has gone to the vault
  // it leaves the page (a controlled input keeps its value in the markup).
  const clearOverrides = () => setOverrides({});
  /** v1.353.0 (G42): drop names that became "already added" (a re-read
   *  after an import), so "Add selected (N)" never counts them again. The
   *  same Set is kept when nothing changes (no extra render). */
  const unpick = (names: string[]) =>
    setSelected((s) => {
      if (!names.some((n) => s.has(n))) return s;
      const next = new Set(s);
      for (const n of names) next.delete(n);
      return next;
    });
  return { selected, overrides, seed, toggle, setOverride, clearOverrides, unpick };
}

/* ------------------------------------------------------------ paste door */

/** The paste door's two steps, read once: POST /mcp/import/preview reads a
 *  text into rows, "Add selected" posts POST /mcp/import/apply with the SAME
 *  text, the names and the typed values. Next leaps 45-b: a result of the
 *  public list of extensions is added through these very steps
 *  (`PresetAdd`), so it is the same door as a paste. */
function usePasteFlow(onAdded: () => void) {
  const [previewed, setPreviewed] = useState<string>("");
  const [preview, setPreview] = useState<PreviewResult | null>(null);
  const [busy, setBusy] = useState<"preview" | "apply" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ApplyResult | null>(null);
  const toolNames = useToolNames(result);
  const sel = useSelection();
  const mountedRef = useRef(true);
  const previewSeqRef = useRef(0);
  const busyRef = useRef<"preview" | "apply" | null>(null);
  const inFlightTextRef = useRef("");
  const previewedRef = useRef("");
  previewedRef.current = previewed;
  const selRef = useRef(sel);
  selRef.current = sel;
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const invalidate = useCallback((raw: string) => {
    const t = raw.trim();
    if (previewedRef.current && t !== previewedRef.current) {
      previewSeqRef.current += 1;
      inFlightTextRef.current = "";
      if (busyRef.current === "preview") {
        busyRef.current = null;
        setBusy(null);
      }
      setPreview(null);
      setPreviewed("");
      setResult(null);
      setError(null);
      selRef.current.seed([]);
      selRef.current.clearOverrides();
    } else if (busyRef.current === "preview" && t !== inFlightTextRef.current) {
      previewSeqRef.current += 1;
      inFlightTextRef.current = "";
      busyRef.current = null;
      setBusy(null);
      setError(null);
    }
  }, []);

  const runPreview = useCallback(async (raw: string, opts?: { force?: boolean }): Promise<boolean> => {
    const t = raw.trim();
    if (!t || (!opts?.force && t === previewedRef.current) || busyRef.current === "apply") return false;
    if (busyRef.current === "preview" && inFlightTextRef.current === t && !opts?.force) return false;
    const seq = ++previewSeqRef.current;
    inFlightTextRef.current = t;
    busyRef.current = "preview";
    setBusy("preview");
    setError(null);
    setResult(null);
    if (previewedRef.current && previewedRef.current !== t) {
      setPreview(null);
      setPreviewed("");
      selRef.current.seed([]);
      selRef.current.clearOverrides();
    }
    try {
      const res = await post<PreviewResult>("/mcp/import/preview", { text: t });
      if (!mountedRef.current || seq !== previewSeqRef.current) return false;
      setPreview(res);
      setPreviewed(t);
      selRef.current.seed(res.servers ?? []);
      return true;
    } catch (err) {
      if (!mountedRef.current || seq !== previewSeqRef.current) return false;
      setPreview(null);
      setPreviewed("");
      selRef.current.seed([]);
      selRef.current.clearOverrides();
      setError(errorText(err));
      return false;
    } finally {
      if (seq === previewSeqRef.current) {
        inFlightTextRef.current = "";
        if (busyRef.current === "preview") busyRef.current = null;
        if (mountedRef.current) setBusy(null);
      }
    }
  }, []);

  async function apply() {
    if (!preview || busyRef.current) return;
    const names = (preview.servers ?? []).filter((r) => !r.exists && sel.selected.has(r.name)).map((r) => r.name);
    if (names.length === 0) return;
    busyRef.current = "apply";
    setBusy("apply");
    setError(null);
    try {
      const res = await post<ApplyResult>("/mcp/import/apply", {
        text: previewed,
        names,
        overrides: cleanOverrides(sel.overrides, names),
        auto_approve: false,
        replace: false,
      });
      if (!mountedRef.current) return;
      setResult(res);
      const addedNames = (res.added ?? []).map((a) => a.name);
      if (addedNames.length > 0) {
        const addedSet = new Set(addedNames);
        sel.unpick(addedNames);
        setPreview((cur) =>
          cur
            ? {
                ...cur,
                servers: (cur.servers ?? []).map((row) =>
                  addedSet.has(row.name) ? { ...row, exists: true } : row,
                ),
              }
            : cur,
        );
      }
      sel.clearOverrides();
      onAdded();
    } catch (err) {
      if (mountedRef.current) setError(errorText(err));
    } finally {
      busyRef.current = null;
      if (mountedRef.current) setBusy(null);
    }
  }

  const rows: ImportRow[] = preview?.servers ?? [];
  const fresh = rows.filter((r) => !r.exists);
  const chosen = fresh.filter((r) => sel.selected.has(r.name)).length;
  return { previewed, preview, busy, error, result, toolNames, sel, invalidate, runPreview, apply, rows, fresh, chosen };
}

type PasteFlow = ReturnType<typeof usePasteFlow>;

/** What the paste door shows after its text was read: the error, the rows,
 *  "Add selected" and what the add answered. */
function FlowResults({
  flow,
  app,
  rowsHere,
  onAdded,
  onRetry,
}: {
  flow: PasteFlow;
  app: string;
  rowsHere: boolean;
  onAdded: () => void;
  onRetry?: () => void;
}) {
  const { busy, error, result, toolNames, sel, rows, fresh, chosen } = flow;
  return (
    <>
      {error && (
        <div className="mt-2">
          <ErrorNote>
            {onRetry ? (
              <span className="flex flex-wrap items-center gap-2">
                <span>{error}</span>
                <button
                  type="button"
                  onClick={onRetry}
                  disabled={busy !== null}
                  className="underline underline-offset-2 hover:text-zinc-100 disabled:opacity-50"
                >
                  Try again
                </button>
              </span>
            ) : (
              error
            )}
          </ErrorNote>
        </div>
      )}
      <PreviewList
        rows={rows}
        selected={sel.selected}
        onToggle={sel.toggle}
        overrides={sel.overrides}
        onOverride={sel.setOverride}
        app={app}
        detailsOpen
        loaded={addedTools(result, toolNames)}
      />
      {rows.length > 0 && fresh.length === 0 && (
        <p className="mt-2 text-[12px] text-zinc-500" data-testid="add-pack-nothing-new">
          {NOTHING_NEW_WORDS}
        </p>
      )}
      {fresh.length > 0 && (
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <button
            type="button"
            data-testid="add-pack-apply"
            onClick={() => void flow.apply()}
            disabled={chosen === 0 || busy !== null}
            className="btn-accent"
          >
            {busy === "apply" ? (
              <LoaderInline label="Adding" />
            ) : (
              <>
                <Plus size={14} /> Add selected ({chosen})
              </>
            )}
          </button>
        </div>
      )}
      {result && (
        <ApplyOutcome result={result} rowsHere={rowsHere} toolNames={toolNames} onSignedIn={onAdded} />
      )}
    </>
  );
}

function PasteDoor({ onAdded, rowsHere }: { onAdded: () => void; rowsHere: boolean }) {
  const [text, setText] = useState("");
  const flow = usePasteFlow(onAdded);
  const { busy, preview, rows, runPreview } = flow;

  return (
    <div data-testid="add-pack-paste-door">
      <p className="mb-2 text-[13px] text-zinc-500">
        Paste a config block from a README, a Claude or Codex config, an npx line, or a server URL.
        Nothing is added until you choose the extensions and press Add.
      </p>
      <textarea
        data-testid="add-pack-paste"
        value={text}
        onChange={(e) => {
          const next = e.target.value;
          setText(next);
          flow.invalidate(next);
        }}
        onBlur={() => void runPreview(text)}
        onPaste={(e) => {
          const pasted = e.clipboardData?.getData("text") ?? "";
          if (pasted.trim()) {
            const next = text ? `${text}\n${pasted}` : pasted;
            setText(next);
            flow.invalidate(next);
            e.preventDefault();
            void runPreview(next);
          }
        }}
        rows={4}
        spellCheck={false}
        aria-label="Config to paste"
        placeholder={'{"mcpServers": {...}}   or   npx -y @org/server   or   https://host/mcp'}
        className="field resize-y font-mono text-[12px]"
      />
      <div className="mt-2 flex flex-wrap items-center gap-3">
        <button
          type="button"
          data-testid="add-pack-preview"
          onClick={() => void runPreview(text)}
          disabled={!text.trim() || busy !== null}
          className="btn-soft btn-sm"
        >
          {busy === "preview" ? <LoaderInline label="Reading" /> : "Preview"}
        </button>
        {preview && preview.unrecognised && rows.length === 0 && (
          <span className="text-[12px] text-tone-warn" data-testid="add-pack-unrecognised">
            Nothing in that text looks like a server config.
          </span>
        )}
      </div>
      <FlowResults flow={flow} app={PASTE_APP} rowsHere={rowsHere} onAdded={onAdded} />
    </div>
  );
}

/**
 * Next leaps 45-b: a result of the public list of extensions, added through
 * the paste door itself. The daemon built `text` (a README-shaped block that
 * reads as exactly that one extension); it is read by POST /mcp/import/preview
 * once, at once, and added only when the user presses "Add selected" there,
 * with any key typed in its row (kept in the vault). A hosted extension that
 * wants a sign-in then shows "Sign in with <company>" (45-a).
 */
export function PresetAdd({ text, app, onAdded }: { text: string; app: string; onAdded: () => void }) {
  const flow = usePasteFlow(onAdded);
  const asked = useRef("");
  const failedRef = useRef(false);
  const [retryNonce, setRetryNonce] = useState(0);
  const { runPreview } = flow;
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);

  const retry = useCallback(() => {
    asked.current = "";
    failedRef.current = false;
    setRetryNonce((n) => n + 1);
  }, []);

  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (failedRef.current) retry();
  }, [epoch, retry]);

  useEffect(() => {
    // Once per text (a second effect run in development reads nothing new).
    if (!text.trim() || asked.current === text) return;
    let live = true;
    asked.current = text;
    void runPreview(text, { force: true }).then((ok) => {
      if (!live) return;
      if (!ok) {
        if (asked.current === text) asked.current = "";
        failedRef.current = true;
      } else {
        failedRef.current = false;
      }
    });
    return () => {
      live = false;
    };
  }, [text, retryNonce, runPreview]);

  return (
    <div data-testid="preset-add">
      {flow.busy === "preview" && (
        <p className="mt-2 text-[12px] text-zinc-500">
          <LoaderInline label="Reading" />
        </p>
      )}
      <FlowResults
        flow={flow}
        app={app}
        rowsHere={false}
        onAdded={onAdded}
        onRetry={!flow.preview && flow.error ? retry : undefined}
      />
    </div>
  );
}

/* ---------------------------------------------------------- sources door */

function SourceGroup({
  source,
  onAdded,
  rowsHere,
}: {
  source: ImportSource;
  onAdded: () => void;
  rowsHere: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ApplyResult | null>(null);
  const toolNames = useToolNames(result);
  const rows: ImportRow[] = source.servers ?? [];
  const sel = useSelection(rows);
  // v1.353.0 (G42): the Directory re-reads the list after an import; a row
  // that is now "already added" leaves the selection. Keyed on the names
  // (a string), so a fresh `[]` each render never re-runs it.
  const addedKey = rows
    .filter((r) => r.exists)
    .map((r) => r.name)
    .join("\n");
  const { unpick } = sel;
  useEffect(() => {
    if (addedKey) unpick(addedKey.split("\n"));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `unpick` is a fresh closure each render; the names are the trigger
  }, [addedKey]);

  const mountedRef = useRef(true);
  const applyBusyRef = useRef(false);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      applyBusyRef.current = false;
    };
  }, []);

  async function apply() {
    const names = rows.filter((r) => !r.exists && sel.selected.has(r.name)).map((r) => r.name);
    if (names.length === 0 || applyBusyRef.current || busy) return;
    applyBusyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const res = await post<ApplyResult>("/mcp/import/apply", {
        source: source.source,
        names,
        overrides: cleanOverrides(sel.overrides, names),
        auto_approve: false,
        replace: false,
      });
      if (!mountedRef.current) return;
      setResult(res);
      sel.clearOverrides();
      onAdded();
    } catch (err) {
      if (!mountedRef.current) return;
      setError(errorText(err));
    } finally {
      applyBusyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  const fresh = rows.filter((r) => !r.exists);
  const chosen = fresh.filter((r) => sel.selected.has(r.name)).length;

  if (!source.readable) {
    return (
      <div data-testid={`import-source-${source.source}`} className="text-[12px] text-zinc-500">
        <span className="text-zinc-400">{source.label}</span>: {source.note ? source.note : "not found"}
        {source.origin ? <span className="text-zinc-600"> ({source.origin})</span> : null}
      </div>
    );
  }

  return (
    <div
      data-testid={`import-source-${source.source}`}
      className="rounded-xl border border-white/[0.06] bg-white/[0.01] px-3 py-2"
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[13px] font-medium text-zinc-200">{source.label}</span>
        <span className="truncate font-mono text-[11px] text-zinc-500" title={source.origin}>
          {source.origin}
        </span>
      </div>
      {rows.length === 0 ? (
        <p className="mt-1 text-[12px] text-zinc-500">No tools in this file.</p>
      ) : (
        <>
          <PreviewList
            rows={rows}
            selected={sel.selected}
            onToggle={sel.toggle}
            overrides={sel.overrides}
            onOverride={sel.setOverride}
            app={appName(source)}
            showOrigin
            loaded={addedTools(result, toolNames)}
          />
          {fresh.length === 0 ? (
            <p className="mt-2 text-[12px] text-zinc-500" data-testid={`import-source-nothing-new-${source.source}`}>
              {NOTHING_NEW_WORDS}
            </p>
          ) : (
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <button
              type="button"
              data-testid={`import-source-apply-${source.source}`}
              onClick={() => void apply()}
              disabled={chosen === 0 || busy}
              className="btn-accent"
            >
              {busy ? (
                <LoaderInline label="Adding" />
              ) : (
                <>
                  <Plus size={14} /> Add selected ({chosen})
                </>
              )}
            </button>
          </div>
          )}
        </>
      )}
      {error && (
        <div className="mt-2">
          <ErrorNote>{error}</ErrorNote>
        </div>
      )}
      {result && (
        <ApplyOutcome result={result} rowsHere={rowsHere} toolNames={toolNames} onSignedIn={onAdded} />
      )}
    </div>
  );
}

/** How many app names the "Also looked in" line spells out before "N more". */
const LOOKED_IN_NAMES = 4;

/** v1.354.0 (G50): the places that hold nothing to bring (no such file, or a
 *  file with no tools in it), folded into ONE quiet line so the apps that do
 *  have tools lead. Each place keeps its own line (and testid) inside. */
function LookedIn({ sources }: { sources: ImportSource[] }) {
  if (sources.length === 0) return null;
  const apps: string[] = [];
  for (const s of sources) {
    const name = appName(s);
    if (!apps.includes(name)) apps.push(name);
  }
  const named =
    apps.length > LOOKED_IN_NAMES
      ? `${apps.slice(0, LOOKED_IN_NAMES).join(", ")} and ${apps.length - LOOKED_IN_NAMES} more`
      : listWords(apps);
  return (
    <details className="group" data-testid="import-looked-in">
      <summary className={FOLD_SUMMARY}>
        <ChevronRight size={12} className={FOLD_CHEVRON} aria-hidden />
        Also looked in {named}: nothing to bring
      </summary>
      <div className="mt-1 space-y-1 pl-4">
        {sources.map((s) => (
          <div key={s.source} data-testid={`import-source-${s.source}`} className="text-[12px] text-zinc-500">
            <span className="text-zinc-400">{s.label}</span>: {s.readable ? "no tools in this file" : "not found"}
            {s.origin ? <span className="text-zinc-600"> ({s.origin})</span> : null}
          </div>
        ))}
      </div>
    </details>
  );
}

/**
 * The "Bring your tools from Claude, Codex, Cursor…" door. v1.353.0 (G42):
 * exported so the Directory (Settings › Connections › Apps & tools) opens the
 * SAME door under its discovery line. `sources` given (the list the caller
 * already read; `null` while it loads) = no second read here, and a re-read
 * after an import flows straight in; left out = the door reads it itself, as
 * on the Tools page. `rowsHere` (v1.354.0): the Tools page's pack rows are
 * on this page, so "Open its row" scrolls to one instead of going there.
 */
export function SourcesDoor({
  onAdded,
  sources: given,
  rowsHere = false,
}: {
  onAdded: () => void;
  sources?: ImportSource[] | null;
  rowsHere?: boolean;
}) {
  const controlled = given !== undefined;
  const [fetched, setFetched] = useState<ImportSource[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retryNonce, setRetryNonce] = useState(0);
  const errorRef = useRef<string | null>(null);
  errorRef.current = error;
  const reload = useCallback(() => setRetryNonce((n) => n + 1), []);
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);

  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (!controlled && errorRef.current) reload();
  }, [epoch, controlled, reload]);

  useEffect(() => {
    if (controlled) return;
    let live = true;
    setError(null);
    get<{ sources: ImportSource[] }>("/mcp/import/sources")
      .then((res) => {
        if (live) setFetched(res.sources ?? []);
      })
      .catch((err) => {
        if (live) setError(errorText(err));
      });
    return () => {
      live = false;
    };
  }, [controlled, retryNonce]);

  const sources = controlled ? given : fetched;
  // Apps with tools lead; a file that could not be read keeps its own quiet
  // line (it names what went wrong); the empty places fold into one line.
  const found = (sources ?? []).filter((s) => s.readable && (s.servers ?? []).length > 0);
  const broken = (sources ?? []).filter((s) => !s.readable && !!s.note);
  const empty = (sources ?? []).filter(
    (s) => (s.readable && (s.servers ?? []).length === 0) || (!s.readable && !s.note),
  );

  return (
    <div data-testid="add-pack-sources-door">
      <p className="mb-2 text-[13px] text-zinc-500">
        The tools your other apps already use, read from their settings on this PC. Tick the ones
        you want here; nothing is added until you press Add.
      </p>
      {error ? (
        <ErrorNote>
          <span className="flex flex-wrap items-center gap-2">
            <span>{error}</span>
            <button
              type="button"
              onClick={reload}
              className="underline underline-offset-2 hover:text-zinc-100"
            >
              Try again
            </button>
          </span>
        </ErrorNote>
      ) : sources === null ? (
        <LoaderInline label="Reading your other apps" />
      ) : sources.length === 0 ? (
        <p className="text-[12px] text-zinc-500">No other apps with tools were found.</p>
      ) : (
        <div className="space-y-2">
          {found.length === 0 && (
            <p className="text-[12px] text-zinc-500" data-testid="import-nothing-found">
              None of your other apps lists a tool yet.
            </p>
          )}
          {found.map((s) => (
            <SourceGroup key={s.source} source={s} onAdded={onAdded} rowsHere={rowsHere} />
          ))}
          {broken.map((s) => (
            <SourceGroup key={s.source} source={s} onAdded={onAdded} rowsHere={rowsHere} />
          ))}
          <LookedIn sources={empty} />
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------- http door */

interface HeaderRow {
  id: number;
  name: string;
  value: string;
}

/** The server type: read off the address unless the user picked one. */
type TransportPick = "auto" | "http" | "sse";

function HttpDoor({ onAdded }: { onAdded: () => void }) {
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [pick, setPick] = useState<TransportPick>("auto");
  const [headers, setHeaders] = useState<HeaderRow[]>([]);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);
  // v1.351.0 (G08): saved, but it loaded no tools: the warn note, not ok.
  const [warn, setWarn] = useState<string | null>(null);
  // Next leaps 45-a: added, and it signs in through the browser: the press.
  const [signIn, setSignIn] = useState<{ name: string; company: string } | null>(null);
  const nextId = useState(() => ({ n: 1 }))[0];

  const derived = nameFromUrl(url);
  const finalName = safeName(name) || derived;
  // v1.354.0 (G49): an address ending in /sse is SSE, anything else HTTP.
  const transport: "http" | "sse" = pick === "auto" ? transportFromUrl(url) : pick;

  const mountedRef = useRef(true);
  const addBusyRef = useRef(false);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      addBusyRef.current = false;
    };
  }, []);

  async function add() {
    if (!url.trim() || !finalName || addBusyRef.current || busy) return;
    addBusyRef.current = true;
    setBusy(true);
    setError(null);
    setOk(null);
    setWarn(null);
    setSignIn(null);
    try {
      const res = await post<{
        name: string;
        tools_loaded: number;
        note?: string | null;
        sign_in?: { needed?: boolean; company?: string } | null;
      }>("/mcp/servers", httpServerBody({ name: finalName, url, transport, headers, token }));
      if (!mountedRef.current) return;
      if (res.sign_in?.needed) {
        // 45-a: it signs in through the browser: one press, then Allow there.
        setSignIn({ name: res.name, company: res.sign_in.company ?? "" });
      } else if (packDidNotStart(res)) {
        setWarn(addedButNotStarted(res.note, `"${res.name}"`));
      } else {
        setOk(
          res.note
            ? `"${res.name}" added. ${res.note}`
            : `"${res.name}" added with ${res.tools_loaded} tool${res.tools_loaded === 1 ? "" : "s"} ready. ${USE_IN_CHAT}`,
        );
      }
      setUrl("");
      setName("");
      setPick("auto");
      setHeaders([]);
      setToken("");
      onAdded();
    } catch (err) {
      if (!mountedRef.current) return;
      setError(errorText(err));
    } finally {
      addBusyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  return (
    <div data-testid="add-pack-http-door">
      <p className="mb-2 text-[13px] text-zinc-500">
        A server that is already running somewhere, reached by its address. A token or a header that
        looks like a key is kept in the encrypted vault.
      </p>
      <input
        data-testid="add-pack-url"
        value={url}
        onChange={(e) => setUrl(e.target.value)}
        placeholder="https://host/mcp"
        className="field font-mono text-[12px]"
        aria-label="Server URL"
      />
      <label className="mt-2 block">
        <span className="mb-1 block text-[12px] font-medium text-zinc-400">Name (optional)</span>
        <input
          data-testid="add-pack-http-name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder={derived || "my-server"}
          className="field px-2 py-1 font-mono text-[12px]"
        />
      </label>
      {/* v1.354.0 (G49): the type, headers and token are for the servers
          that need them; most need only the address. */}
      <details className="group mt-2" data-testid="add-pack-http-more">
        <summary className={FOLD_SUMMARY}>
          <ChevronRight size={12} className={FOLD_CHEVRON} aria-hidden />
          More options
        </summary>
        <div className="mt-2 space-y-2 pl-4">
          <label className="block">
            {/* v1.356.0 (G74, review): the same words the editor uses
                (EditPack "How it connects"); the protocol names ride the
                title for anyone matching them to a server's docs. */}
            <span className="mb-1 block text-[12px] font-medium text-zinc-400">How it connects</span>
            <select
              data-testid="add-pack-http-transport"
              value={pick}
              onChange={(e) => {
                const v = e.target.value;
                setPick(v === "sse" ? "sse" : v === "http" ? "http" : "auto");
              }}
              className="field sm:w-72"
              aria-label="How it connects"
              title="Automatic, a web address (Streamable HTTP) or an older web address (SSE)"
            >
              <option value="auto">Automatic (read from the address)</option>
              <option value="http">A web address</option>
              <option value="sse">A web address (older servers)</option>
            </select>
          </label>
          <div>
            <span className="mb-1 block text-[12px] font-medium text-zinc-400">Headers (optional)</span>
            <div className="space-y-1">
              {headers.map((h) => (
                <div key={h.id} className="flex items-center gap-2">
                  <input
                    data-testid={`add-pack-header-name-${h.id}`}
                    value={h.name}
                    onChange={(e) =>
                      setHeaders((rows) => rows.map((r) => (r.id === h.id ? { ...r, name: e.target.value } : r)))
                    }
                    placeholder="Header name"
                    aria-label="Header name"
                    className="field w-44 px-2 py-1 font-mono text-[12px]"
                  />
                  <input
                    data-testid={`add-pack-header-value-${h.id}`}
                    type="password"
                    autoComplete="off"
                    value={h.value}
                    onChange={(e) =>
                      setHeaders((rows) => rows.map((r) => (r.id === h.id ? { ...r, value: e.target.value } : r)))
                    }
                    placeholder="Value"
                    aria-label="Header value"
                    className="field flex-1 px-2 py-1 font-mono text-[12px]"
                  />
                  <button
                    type="button"
                    onClick={() => setHeaders((rows) => rows.filter((r) => r.id !== h.id))}
                    aria-label="Remove header"
                    className="text-zinc-500 hover:text-zinc-300"
                  >
                    <X size={14} />
                  </button>
                </div>
              ))}
            </div>
            <button
              type="button"
              data-testid="add-pack-header-add"
              onClick={() => setHeaders((rows) => [...rows, { id: nextId.n++, name: "", value: "" }])}
              className="mt-1 text-[12px] font-medium text-zinc-400 hover:text-zinc-200"
            >
              + Add a header
            </button>
          </div>
          <label className="block">
            <span className="mb-1 block text-[12px] font-medium text-zinc-400">Access token (optional)</span>
            <input
              data-testid="add-pack-http-token"
              type="password"
              autoComplete="off"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              placeholder="Sent with every request"
              className="field px-2 py-1 font-mono text-[12px]"
            />
          </label>
        </div>
      </details>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <button
          type="button"
          data-testid="add-pack-http-add"
          onClick={() => void add()}
          disabled={!url.trim() || !finalName || busy}
          className="btn-accent"
        >
          {busy ? (
            <LoaderInline label="Adding" />
          ) : (
            <>
              <Plus size={14} /> Add this server
            </>
          )}
        </button>
        {finalName && <span className="font-mono text-[11px] text-zinc-500">as {finalName}</span>}
      </div>
      {error && (
        <div className="mt-2">
          <ErrorNote>{error}</ErrorNote>
        </div>
      )}
      {ok && (
        <div className="mt-2" data-testid="add-pack-http-ok">
          <SuccessNote>{ok}</SuccessNote>
        </div>
      )}
      {warn && (
        <div className="mt-2" data-testid="add-pack-http-warn">
          <WarnNote>{warn}</WarnNote>
        </div>
      )}
      {signIn && (
        <div className="mt-3 space-y-2" data-testid="add-pack-http-sign-in">
          <p className="text-[13px] text-zinc-300">
            <span className="font-mono font-semibold text-zinc-100">{signIn.name}</span>{" "}
            {addedNeedsSignInWords(signIn.company)}
          </p>
          <SignInPress name={signIn.name} company={signIn.company} onSignedIn={onAdded} />
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ area */

/** The Tools page's add area: its pack rows are on this page (`rowsHere`). */
export function AddPack({ onAdded }: { onAdded: () => void }) {
  const [door, setDoor] = useState<Door>("sources");
  const doorIds = DOORS.map((d) => d.id);
  return (
    <div data-testid="add-pack">
      <div role="tablist" aria-label="Ways to add a tool" className="mb-3 flex flex-wrap gap-1">
        {DOORS.map((d) => (
          <button
            key={d.id}
            type="button"
            role="tab"
            id={`add-pack-tab-${d.id}`}
            aria-selected={door === d.id}
            aria-controls={`add-pack-panel-${d.id}`}
            tabIndex={door === d.id ? 0 : -1}
            data-testid={`add-pack-door-${d.id}`}
            onClick={() => setDoor(d.id)}
            onKeyDown={(e) => onTabListKeyDown(e, doorIds, door, setDoor)}
            className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[12px] font-medium transition-colors ${
              door === d.id
                ? "border-accent/40 bg-accent/[0.12] text-accent-soft"
                : "border-white/10 text-zinc-400 hover:border-white/20 hover:text-zinc-200"
            }`}
          >
            {d.icon}
            {d.label}
          </button>
        ))}
      </div>
      <div
        id={`add-pack-panel-${door}`}
        role="tabpanel"
        aria-labelledby={`add-pack-tab-${door}`}
      >
        {door === "sources" && <SourcesDoor onAdded={onAdded} rowsHere />}
        {door === "paste" && <PasteDoor onAdded={onAdded} rowsHere />}
        {door === "http" && <HttpDoor onAdded={onAdded} />}
      </div>
    </div>
  );
}
