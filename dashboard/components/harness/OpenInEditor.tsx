"use client";

/**
 * v1.405.0 — "Open in VS Code / Cursor" presses for a CODING SESSION.
 *
 * Every press here reads the session's `EditorContext` (lib/codeEditor),
 * which `HarnessSession` provides once it knows the editor this PC has. With
 * no context (the chat page) or no editor, NOTHING renders — never a dead
 * press. A press asks the daemon (`POST /editor/open`) to open an absolute
 * path at a line; the daemon builds the editor's URL itself. A refusal is
 * said in one line beside the press, in the daemon's own words.
 *
 *  - `OpenInEditorButton`: "Open in VS Code" (a file header), "Open at line
 *    12" (a hunk), or the words of a reference (a finding);
 *  - `StepOpenInEditor`: beside a coding step that worked on a file
 *    (read_file, edit_file, write_file, multi_edit, apply_patch,
 *    notebook_edit) — shown on hover (always on a touch screen);
 *  - `LinkedRefs`: a report's text with every `path:line` a press.
 */

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Loader2, SquareArrowOutUpRight } from "lucide-react";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import {
  EditorContext,
  findEditorRefs,
  folderOnShare,
  openInEditor,
  readEditorOptions,
  type EditorOpener,
  type EditorOptions,
  openFailedWords,
  pathBase,
  resolveInFolder,
  stepEditorTarget,
  useEditor,
} from "@/lib/codeEditor";

const QUIET =
  "inline-flex shrink-0 items-center gap-1 rounded-md px-1 text-[12px] leading-5 text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:opacity-50 motion-reduce:transition-none";

/** One press that opens `path` (absolute, resolved) at `line`. */
export function OpenInEditorButton({
  path,
  line = null,
  column = null,
  words,
  title,
  testId = "open-in-editor",
  className = "",
  icon = true,
  bare = false,
}: {
  path: string;
  line?: number | null;
  column?: number | null;
  /** The press's words; default "Open in <editor>". */
  words?: ReactNode;
  title?: string;
  testId?: string;
  className?: string;
  icon?: boolean;
  /** Only `className` (a reference inside a paragraph: inline, wraps). */
  bare?: boolean;
}) {
  const editor = useEditor();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevTargetRef = useRef({ path, line, column });

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    const prev = prevTargetRef.current;
    if (prev.path === path && prev.line === line && prev.column === column) return;
    prevTargetRef.current = { path, line, column };
    genRef.current += 1;
    busyRef.current = false;
    setBusy(false);
    setError(null);
  }, [path, line, column]);

  if (!editor || !path) return null;
  const where = line && line > 1 ? ` at line ${line}` : "";
  const tip = title ?? `Open ${pathBase(path)}${where} in ${editor.label}`;
  // The accessible name STARTS with the words on the press (WCAG 2.5.3,
  // label in name): "Open at line 12, open cart.py at line 12 in VS Code".
  const visible = typeof words === "string" ? words : words == null ? `Open in ${editor.label}` : "";
  const name = visible ? `${visible}, ${tip.charAt(0).toLowerCase()}${tip.slice(1)}` : tip;
  async function press() {
    if (!editor || busyRef.current || busy) return;
    busyRef.current = true;
    const gen = genRef.current;
    setBusy(true);
    setError(null);
    try {
      await editor.open(path, line, column);
    } catch (e) {
      if (!mountedRef.current || genRef.current !== gen) return;
      setError(openFailedWords(e, editor.label));
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }
  return (
    <>
      <button
        type="button"
        data-testid={testId}
        data-path={path}
        data-line={line ?? undefined}
        onClick={() => void press()}
        disabled={busy}
        title={tip}
        aria-label={name}
        className={bare ? className : `${QUIET} ${className}`.trim()}
      >
        {icon ? (
          busy ? (
            <Loader2 size={12} aria-hidden className="animate-spin motion-reduce:animate-none" />
          ) : (
            <SquareArrowOutUpRight size={12} aria-hidden />
          )
        ) : null}
        {words ?? `Open in ${editor.label}`}
      </button>
      {error ? (
        <span role="alert" data-testid={`${testId}-error`} className="min-w-0 break-words text-[12px] text-tone-danger">
          {error}
        </span>
      ) : null}
    </>
  );
}

/**
 * Beside a coding step that worked on a file: "Open in VS Code" (a read with
 * an `offset` opens at that line). Null outside a coding session, for any
 * other tool, or when the step's path cannot be read safely.
 */
export function useStepEditorPath(
  name: string,
  args?: Record<string, unknown> | null,
  input?: string | null,
): { path: string; line: number | null } | null {
  const editor = useEditor();
  if (!editor) return null;
  const target = stepEditorTarget(name, args, input);
  if (!target) return null;
  const path = resolveInFolder(editor.folder, target.path);
  return path ? { path, line: target.line } : null;
}

export function StepOpenInEditor({ path, line }: { path: string; line: number | null }) {
  return (
    <OpenInEditorButton
      path={path}
      line={line}
      testId="step-open-in-editor"
      icon={false}
      className="[@media(hover:hover)]:opacity-0 [@media(hover:hover)]:group-hover/step:opacity-100 [@media(hover:hover)]:group-focus-within/step:opacity-100 focus-visible:opacity-100"
    />
  );
}

/**
 * A report's text with every `path:line` (`path:line:col`, `path#L12`) a
 * press that opens that place — a path INSIDE the session's folder only
 * (never a URL, never `..` out of it). Outside a coding session, or with no
 * editor, the text as it was.
 */
export function LinkedRefs({ text }: { text: string }) {
  const editor = useEditor();
  if (!editor || !text) return <>{text}</>;
  const refs = findEditorRefs(text);
  if (!refs.length) return <>{text}</>;
  const out: ReactNode[] = [];
  let at = 0;
  refs.forEach((r, i) => {
    const path = resolveInFolder(editor.folder, r.path, { confine: true });
    if (!path) return;
    if (r.start > at) out.push(text.slice(at, r.start));
    out.push(
      <OpenInEditorButton
        key={`ref-${i}`}
        path={path}
        line={r.line}
        column={r.column}
        words={r.text}
        icon={false}
        testId="editor-ref"
        title={`Open ${r.path} at line ${r.line} in ${editor.label}`}
        bare
        className="inline break-all rounded-sm text-left text-zinc-300 underline decoration-zinc-500 decoration-dotted underline-offset-[3px] transition-colors hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:opacity-50 motion-reduce:transition-none"
      />,
    );
    at = r.end;
  });
  if (at < text.length) out.push(text.slice(at));
  return <>{out}</>;
}

/**
 * What a coding session lends everything inside it (HarnessSession wraps its
 * conversation and its panes in this): the session's folder and the editor a
 * press opens, read AGAIN each time the session mounts (`GET
 * /editor/options` — a changed setting or a newly installed editor shows on
 * the next visit). Every press NAMES that editor (`editor` in the request),
 * so the label and the editor that opens can never differ. Until the answer
 * is in, when this PC has no editor, or when the folder is on a network share
 * (the daemon refuses every network path), the value is null and no press
 * renders anywhere.
 */
export function SessionEditorProvider({ folder, children }: { folder: string; children: ReactNode }) {
  const [opts, setOpts] = useState<EditorOptions | null>(null);
  const onShare = folderOnShare(folder);
  const epoch = useDaemonEpoch();
  const seqRef = useRef(0);
  useEffect(() => {
    if (onShare) return;
    let live = true;
    const seq = ++seqRef.current;
    void readEditorOptions().then((o) => {
      if (live && seq === seqRef.current) setOpts(o);
    });
    return () => {
      live = false;
    };
  }, [onShare, epoch]);
  const value = useMemo<EditorOpener | null>(() => {
    if (!opts?.preferred || onShare) return null;
    const pick = opts.preferred;
    return {
      folder,
      label: opts.preferredLabel,
      open: (path, line, column) => openInEditor(path, line, column, pick),
    };
  }, [opts, folder, onShare]);
  return <EditorContext.Provider value={value}>{children}</EditorContext.Provider>;
}
