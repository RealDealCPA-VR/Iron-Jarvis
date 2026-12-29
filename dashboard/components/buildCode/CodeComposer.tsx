"use client";

import {
  forwardRef,
  memo,
  useCallback,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type MutableRefObject,
  type ReactNode,
} from "react";
import { ArrowUp, Square, UserRound, X } from "lucide-react";
import { get } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useProjectFilesState } from "@/lib/atMenuFiles";
import { atMenuRows, expandAtPick, type AtFile } from "@/lib/buildComposer";
import { decodeCodeChanges } from "@/lib/codePanes";
import { tokenAt } from "@/lib/slash";
import { HARNESS_COMPOSER_BOX } from "@/components/harness/harnessLook";
import {
  AttachButton,
  AttachmentChips,
  pastedFiles,
  useHarnessAttachments,
  type HarnessFile,
} from "@/components/harness/HarnessAttachments";
import { CommentChips, useCodeComments } from "@/components/harness/CommentChips";
import { buildCodeCommentsKey } from "@/lib/codeComments";
import { CommandRowBody } from "@/components/buildCode/CommandRowBody";
import {
  mergeCommandsAndSkills,
  slashPoolForTrigger,
  slashStatusWords,
  useToolCommands,
} from "@/components/buildCode/useToolCommands";
import { ModeChip } from "@/components/buildCode/ModeChip";
import { ModelPicker, type PickerChoice, type PickerControl, type PickerField } from "@/components/buildCode/ModelPicker";
import { RemoteChip as RawRemoteChip } from "@/components/RemoteChip";
import {
  defaultEffortWords,
  defaultModelWords,
  keepsLastTitle,
  oneMillionLabel,
  ownSignInTitle,
  piShellHint,
  signsInItself,
  slashMenuRows,
  type CodingTool,
  type ToolCommand,
} from "@/lib/buildApp";
import {
  SLASH_ROWS,
  nextMode,
  pickCommand,
  slashAt,
  workingPlaceholder,
  type LiveChange,
} from "@/lib/buildAppHistory";

const SESSIONS = "/build/app/sessions";
const MAX_COMPOSER_PX = 200;

const RemoteChip = memo(RawRemoteChip);

export interface SessionDraft {
  text: string;
  files: string[];
  attFiles: HarnessFile[];
}

export interface ComposerPayload {
  text: string;
  picks: string[];
  uploads: HarnessFile[];
}

export interface CodeComposerHandle {
  focus: () => void;
  isMenuOpen: () => boolean;
  getBoxEl: () => HTMLTextAreaElement | null;
  restore: (opts: {
    text?: string;
    mode?: "ifEmpty" | "append" | "replace";
    files?: readonly string[];
    uploads?: readonly HarnessFile[];
  }) => void;
}

type MenuRow = { kind: "command"; cmd: ToolCommand } | { kind: "file"; entry: AtFile };

interface CodeComposerProps {
  sessionId: string;
  sessionTool: string;
  sessionFolder: string;
  sessionMode: string;
  sessionModel: string;
  sessionEffort: string;
  sessionNoFolder: boolean;
  recordFolder: string | null;
  tools: readonly CodingTool[];
  tool: CodingTool | null;
  toolName: string;
  pickerTools: readonly CodingTool[];
  pickerValue: PickerChoice;
  pickerControl: MutableRefObject<PickerControl | null>;
  canSwitch: boolean;
  switchedTools: boolean;
  accountName: string;
  accountNowTitle: string;
  active?: boolean;
  asking: boolean;
  running: boolean;
  stopping: boolean;
  steering: boolean;
  keepsLast: boolean;
  takesComments: boolean;
  viewCommands: readonly ToolCommand[] | null;
  hints: Readonly<Record<string, string>>;
  modelLive: LiveChange;
  effortLive: LiveChange;
  switchDraft: PickerChoice | null;
  switchFooter: ReactNode;
  initialDraft?: SessionDraft | null;
  onDraftChange?: (sessionId: string, draft: SessionDraft | null) => void;
  onSendBox: (payload: ComposerPayload) => boolean;
  onSteerBox: (payload: ComposerPayload) => boolean;
  onStop: () => void;
  onPick: (field: PickerField, next: string) => void;
  onCancelSwitch: () => void;
  onModeChange: (mode: string, confirm: boolean) => void;
  onCycleMode: (nextModeId: string) => void;
  onPickerOpen?: () => void;
  onNote: (words: string) => void;
}

export const CodeComposer = memo(
  forwardRef<CodeComposerHandle, CodeComposerProps>(function CodeComposer(
    {
      sessionId,
      sessionTool,
      sessionFolder,
      sessionMode,
      sessionModel,
      sessionEffort,
      recordFolder,
      tools,
      tool,
      toolName,
      pickerTools,
      pickerValue,
      pickerControl,
      canSwitch,
      switchedTools,
      accountName,
      accountNowTitle,
      active = true,
      asking,
      running,
      stopping,
      steering,
      keepsLast,
      takesComments,
      viewCommands,
      hints,
      modelLive,
      effortLive,
      switchDraft,
      switchFooter,
      initialDraft = null,
      onDraftChange,
      onSendBox,
      onSteerBox,
      onStop,
      onPick,
      onCancelSwitch,
      onModeChange,
      onCycleMode,
      onPickerOpen,
      onNote,
    },
    ref,
  ) {
    const [text, setText] = useState(() => initialDraft?.text ?? "");
    const [caret, setCaret] = useState(() => (initialDraft?.text ?? "").length);
    const [files, setFiles] = useState<string[]>(() => (initialDraft?.files?.length ? [...initialDraft.files] : []));
    const [menuIndex, setMenuIndex] = useState(0);
    /** Remember the exact token (`kind` + `start`) dismissed with Escape so
     *  further keystrokes in that same token do not pop the menu back open. */
    const [menuShut, setMenuShut] = useState<{ kind: "slash" | "at"; start: number } | null>(null);
    const boxRef = useRef<HTMLTextAreaElement | null>(null);
    const caretAfterPick = useRef<number | null>(null);
    const att = useHarnessAttachments(undefined, initialDraft?.attFiles);

    const textRef = useRef(text);
    textRef.current = text;
    const filesRef = useRef(files);
    filesRef.current = files;
    const runningRef = useRef(running);
    runningRef.current = running;
    const onSendBoxRef = useRef(onSendBox);
    onSendBoxRef.current = onSendBox;
    const onSteerBoxRef = useRef(onSteerBox);
    onSteerBoxRef.current = onSteerBox;
    const onDraftChangeRef = useRef(onDraftChange);
    onDraftChangeRef.current = onDraftChange;

    // Persist draft on change & unmount so switching sessions never loses text or attachments.
    useEffect(() => {
      const hasDraft = Boolean(text || files.length || att.files.length);
      onDraftChangeRef.current?.(
        sessionId,
        hasDraft ? { text, files: files.slice(), attFiles: att.files.slice() } : null,
      );
    }, [sessionId, text, files, att.files]);

    // Restore caret after picking a `/` or `@` item (runs on [text, caret]
    // so an exact-name mid-sentence pick where done.text === text still moves
    // the DOM caret past the space and never leaks caretAfterPick.current).
    useLayoutEffect(() => {
      const pos = caretAfterPick.current;
      if (pos === null) return;
      caretAfterPick.current = null;
      boxRef.current?.setSelectionRange?.(pos, pos);
      setCaret(pos);
    }, [text, caret]);

    // Smooth auto-grow: identical 2-row resting height, expands up to 200px as
    // the user types multiple lines.
    useLayoutEffect(() => {
      const el = boxRef.current;
      if (!el) return;
      if (!text) {
        el.style.height = "";
        el.style.overflowY = "";
        return;
      }
      el.style.height = "auto";
      const sh = el.scrollHeight;
      if (sh > 0) {
        const next = Math.min(sh, MAX_COMPOSER_PX);
        el.style.height = `${next}px`;
        el.style.overflowY = sh > MAX_COMPOSER_PX ? "auto" : "hidden";
      } else {
        el.style.height = "";
        el.style.overflowY = "";
      }
    }, [text]);

    const commentsKey = buildCodeCommentsKey(sessionId);
    const waitingComments = useCodeComments(takesComments ? commentsKey : null);

    // ── `/` (plus Codex `$`) and caret-aware `@` menus ──
    const allowDollar =
      sessionTool === "codex" ||
      (viewCommands?.some((c) => c.prefix === "$") ?? false) ||
      (tool?.commands.some((c) => c.prefix === "$") ?? false);
    const slash = slashAt(text, caret, { dollar: allowDollar });
    const at = slash ? null : tokenAt(text, caret, "@");

    const activeTrigger: { kind: "slash" | "at"; start: number } | null = slash
      ? { kind: "slash", start: slash.start }
      : at
        ? { kind: "at", start: at.start }
        : null;

    // Clear Escape dismissal once the user leaves the dismissed token or opens a new one.
    useEffect(() => {
      if (!menuShut) return;
      if (!activeTrigger || activeTrigger.kind !== menuShut.kind || activeTrigger.start !== menuShut.start) {
        setMenuShut(null);
      }
    }, [activeTrigger, menuShut]);

    const dismissed =
      !!menuShut &&
      !!activeTrigger &&
      menuShut.kind === activeTrigger.kind &&
      menuShut.start === activeTrigger.start;

    const menuOpen = !!activeTrigger && !dismissed;
    const menuOpenRef = useRef(menuOpen);
    menuOpenRef.current = menuOpen;

    const slashKey = slash ? `${slash.trigger ?? "/"}:${slash.start}:${slash.query}` : null;
    const atKey = at ? `${at.start}:${at.query}` : null;

    const listed = useToolCommands(
      menuOpen && slashKey !== null,
      `${SESSIONS}/${encodeURIComponent(sessionId)}/commands`,
      sessionTool,
      { harness: sessionTool, folder: sessionFolder },
    );
    const commands = useMemo(() => {
      const base =
        listed.nativeCommands && listed.nativeCommands.length
          ? listed.nativeCommands
          : viewCommands && viewCommands.length
            ? viewCommands
            : tool && tool.commands.length
              ? tool.commands
              : (listed.nativeCommands ?? []);
      return mergeCommandsAndSkills(base, listed.skills);
    }, [listed.nativeCommands, listed.skills, viewCommands, tool]);
    const commandHintsNow = useMemo(() => ({ ...listed.hints, ...hints }), [listed.hints, hints]);

    const daemonEpoch = useDaemonEpoch();
    const filesState = useProjectFilesState(menuOpen && !!at, sessionFolder || null);
    // Lazily read current changed files when `@` menu opens so `@changes` has parity with Chat › Code.
    const changesKey = `${sessionId}\0${sessionFolder}`;
    const [changedState, setChangedState] = useState<{ key: string; files: AtFile[] }>({
      key: changesKey,
      files: [],
    });
    const changedFiles = changedState.key === changesKey ? changedState.files : [];
    const atMenuShowing = menuOpen && !!at;
    useEffect(() => {
      if (!atMenuShowing || !sessionFolder) {
        setChangedState((prev) => (prev.key === changesKey && prev.files.length === 0 ? prev : { key: changesKey, files: [] }));
        return;
      }
      let alive = true;
      setChangedState((prev) => (prev.key === changesKey ? prev : { key: changesKey, files: [] }));
      get<unknown>(`${SESSIONS}/${encodeURIComponent(sessionId)}/changes`)
        .then((raw) => {
          if (!alive) return;
          const decoded = decodeCodeChanges(raw);
          if (!decoded) {
            setChangedState({ key: changesKey, files: [] });
            return;
          }
          setChangedState({
            key: changesKey,
            files: decoded.changes.map((c) => ({
              path: c.path,
              rel: c.rel || c.name || c.path,
              name: c.name || c.rel || c.path,
            })),
          });
        })
        .catch(() => {
          if (alive) setChangedState({ key: changesKey, files: [] });
        });
      return () => {
        alive = false;
      };
    }, [atMenuShowing, sessionId, sessionFolder, changesKey, daemonEpoch]);

    const slashTrigger = slash?.trigger;
    const showSlashStatus =
      !!slash && slashTrigger !== "$" && (slash.start === 0 || slash.query === "" || listed.reading);
    const slashWords = showSlashStatus ? slashStatusWords(toolName, listed.reading, commands.length) : null;

    const menuRows: MenuRow[] = useMemo(() => {
      if (slash) {
        const pool = slashPoolForTrigger(commands, slashTrigger);
        return slashMenuRows(pool, slash.query, SLASH_ROWS).map((cmd) => ({ kind: "command", cmd }));
      }
      if (at) {
        return atMenuRows(filesState.listing, at.query, files, 8, {
          includeFolders: true,
          changedFiles,
        }).rows.map((entry) => ({ kind: "file", entry }));
      }
      return [];
    }, [slash, slashTrigger, at, commands, filesState.listing, files, changedFiles]);

    useEffect(() => {
      setMenuIndex(0);
    }, [slashKey, atKey]);

    const clearComposer = useCallback(() => {
      setText("");
      setCaret(0);
      setFiles([]);
      att.clear();
    }, [att]);

    const submitSend = useCallback(() => {
      if (att.busyRef.current) {
        att.whenSettled(() => submitSend());
        return;
      }
      const payload: ComposerPayload = {
        text: textRef.current,
        picks: filesRef.current.slice(),
        uploads: att.filesRef.current.slice(),
      };
      if (onSendBoxRef.current(payload)) clearComposer();
    }, [att, clearComposer]);

    const submitSteer = useCallback(() => {
      if (att.busyRef.current) {
        att.whenSettled(() => submitSteer());
        return;
      }
      const payload: ComposerPayload = {
        text: textRef.current,
        picks: filesRef.current.slice(),
        uploads: att.filesRef.current.slice(),
      };
      if (onSteerBoxRef.current(payload)) clearComposer();
    }, [att, clearComposer]);

    useImperativeHandle(
      ref,
      () => ({
        focus: () => boxRef.current?.focus(),
        isMenuOpen: () => menuOpenRef.current,
        getBoxEl: () => boxRef.current,
        restore: ({ text: backText, mode = "ifEmpty", files: backFiles, uploads }) => {
          if (backText) {
            setText((cur) => {
              if (mode === "replace") return backText;
              if (mode === "append") return cur.trim() ? `${cur.replace(/\s+$/, "")}\n${backText}` : backText;
              return cur.trim() ? cur : backText;
            });
          }
          if (backFiles?.length) {
            setFiles((cur) => [...cur, ...backFiles.filter((f) => !cur.includes(f))]);
          }
          if (uploads?.length) {
            att.restore([...uploads]);
          }
        },
      }),
      [att],
    );

    const pick = (row: MenuRow) => {
      if (row.kind === "command" && row.cmd.note) {
        // v1.429.0: one of Pi's commands that only its own terminal has — the
        // one line says why, and nothing is typed.
        onNote(`/${row.cmd.name}: ${row.cmd.note}`);
        if (slash) setMenuShut({ kind: "slash", start: slash.start });
        boxRef.current?.focus();
        return;
      }
      if (row.kind === "command") {
        if (slash) {
          // v1.418.0 (C4.8) + v1.801.0: only the `/word` or `$word` is replaced.
          const done = pickCommand(text, slash, row.cmd.name, row.cmd.prefix ?? "/");
          caretAfterPick.current = done.caret;
          setText(done.text);
          setCaret(done.caret);
        } else {
          setText(`${row.cmd.prefix ?? "/"}${row.cmd.name} `);
        }
      } else if (at) {
        const expanded = expandAtPick(row.entry, filesState.listing, changedFiles);
        const tokenLabel =
          row.entry.kind === "changes"
            ? "@changes "
            : row.entry.kind === "folder"
              ? `@${row.entry.rel}/ `
              : `@${row.entry.rel} `;
        const before = text.slice(0, at.start);
        const after = text.slice(at.end);
        const nextText = before + tokenLabel + after;
        const nextCaret = before.length + tokenLabel.length;
        caretAfterPick.current = nextCaret;
        setText(nextText);
        setCaret(nextCaret);
        if (expanded.length) {
          setFiles((prev) => {
            const added = expanded.map((x) => x.path).filter((p) => p && !prev.includes(p));
            return added.length ? [...prev, ...added] : prev;
          });
        }
      }
      boxRef.current?.focus();
    };

    const onBoxKey = (e: ReactKeyboardEvent<HTMLTextAreaElement>) => {
      if (e.nativeEvent.isComposing || e.keyCode === 229) return;
      const showing = menuOpen && menuRows.length > 0;
      if (showing && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
        e.preventDefault();
        setMenuIndex((i) => (i + (e.key === "ArrowDown" ? 1 : -1) + menuRows.length) % menuRows.length);
        return;
      }
      if (showing && (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey))) {
        e.preventDefault();
        pick(menuRows[Math.min(menuIndex, menuRows.length - 1)]);
        return;
      }
      if (e.key === "Escape" && menuOpen && activeTrigger) {
        e.preventDefault();
        setMenuShut(activeTrigger);
        return;
      }
      // v1.418.0 (C4.8): Esc stops the reply when no menu (and no card — the
      // box is hidden under one) is open: the same press as Stop.
      if (e.key === "Escape" && runningRef.current) {
        e.preventDefault();
        onStop();
        return;
      }
      // Shift+Tab steps the mode (never into Full access: two presses there,
      // never hijacking Ctrl/⌘/Alt+Shift+Tab).
      if (e.key === "Tab" && e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey) {
        const m = nextMode(tool, sessionMode);
        if (m) {
          e.preventDefault();
          onCycleMode(m);
        }
        return;
      }
      // While it works: Enter queues the message, Ctrl/⌘+Enter sends a note now,
      // and Shift+Enter always inserts a newline.
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.shiftKey && runningRef.current) {
        e.preventDefault();
        if (!steering) submitSteer();
        return;
      }
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        submitSend();
      }
    };

    const defaultModelLabel = useCallback(
      (t: CodingTool) => defaultModelWords(t, keepsLast),
      [keepsLast],
    );
    const keptModelLabel = useMemo(
      () => oneMillionLabel(sessionModel, tool?.models ?? []) || undefined,
      [sessionModel, tool?.models],
    );
    const onAttachPick = useCallback((picked: File[]) => void att.add(picked), [att]);

    const shellHint = piShellHint(sessionTool, text);

    return (
      <>
        {/* v1.441.0 review: Pi runs `!words` as a shell command (its own
            terminal colours the box; here one quiet line says it). */}
        {shellHint ? (
          <p role="status" data-testid="code-pi-shell" className="mb-2 px-1 text-[12px] text-zinc-500">
            {shellHint}
          </p>
        ) : null}
        <div
          data-testid="code-composer"
          data-code-composer=""
          hidden={asking}
          inert={asking}
          className="relative rounded-[20px] bg-ink-800 shadow-[0_0_0_0.5px_rgb(var(--white)/0.12)]"
          onDragOver={(e) => {
            if (e.dataTransfer?.types?.includes("Files")) e.preventDefault();
          }}
          onDrop={(e) => {
            const dropped = Array.from(e.dataTransfer?.files ?? []);
            if (!dropped.length) return;
            e.preventDefault();
            void att.add(dropped);
          }}
        >
          {menuOpen && menuRows.length > 0 ? (
            <ul
              role="listbox"
              aria-label={slash ? `${toolName}'s commands` : "Files in this folder"}
              data-testid={slash ? "code-slash-menu" : "code-at-menu"}
              className="absolute bottom-full left-0 z-20 mb-2 max-h-64 w-full overflow-auto rounded-xl bg-ink-800 p-1 shadow-card"
            >
              {menuRows.map((row, i) => (
                <li key={row.kind === "command" ? row.cmd.name : `${row.entry.kind ?? "file"}:${row.entry.path}`}>
                  <button
                    type="button"
                    role="option"
                    aria-selected={i === menuIndex}
                    data-testid={row.kind === "command" ? `code-command-${row.cmd.name}` : "code-at-file"}
                    ref={(el) => {
                      if (i === menuIndex) el?.scrollIntoView?.({ block: "nearest" });
                    }}
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => pick(row)}
                    className={`flex w-full items-baseline gap-2 rounded-lg px-2.5 py-1.5 text-left text-[13px] ${
                      i === menuIndex ? "bg-white/[0.06] text-zinc-100" : "text-zinc-300"
                    }`}
                  >
                    {row.kind === "command" ? (
                      <CommandRowBody cmd={row.cmd} hint={commandHintsNow[row.cmd.name]} />
                    ) : (
                      <>
                        <span className="min-w-0 truncate">
                          {row.entry.kind === "changes"
                            ? "@changes"
                            : row.entry.kind === "folder"
                              ? `${row.entry.rel}/`
                              : row.entry.rel}
                        </span>
                        {row.entry.kind === "changes" ? (
                          <span className="ml-auto shrink-0 text-[12px] text-zinc-500">{row.entry.rel}</span>
                        ) : row.entry.kind === "folder" ? (
                          <span className="ml-auto shrink-0 text-[12px] text-zinc-500">folder</span>
                        ) : null}
                      </>
                    )}
                  </button>
                </li>
              ))}
            </ul>
          ) : menuOpen && slashWords ? (
            // v1.557.0: never a silent gap while the list is read.
            <p
              data-testid="code-slash-status"
              role="status"
              className="absolute bottom-full left-0 mb-2 rounded-xl bg-ink-800 px-3 py-2 text-[12px] text-zinc-500 shadow-card"
            >
              {slashWords}
            </p>
          ) : menuOpen && at && !filesState.listing ? (
            <p className="absolute bottom-full left-0 mb-2 rounded-xl bg-ink-800 px-3 py-2 text-[12px] text-zinc-500 shadow-card">
              {filesState.failed ? "This folder's files could not be read." : "Reading this folder's files…"}
            </p>
          ) : null}
          <AttachmentChips files={att.files} uploading={att.uploading} onRemove={att.remove} />
          {/* v1.544.0: the comments on changed code that go with the next
              message (above the box; the toolbar row is unchanged). */}
          <CommentChips storeKey={takesComments ? commentsKey : null} />
          {att.problem ? (
            <p data-testid="code-attach-problem" role="alert" className="px-3 pt-1 text-[12px] text-tone-warn">
              {att.problem}
            </p>
          ) : null}
          <textarea
            ref={boxRef}
            data-testid="code-box"
            aria-label={`Message ${toolName}`}
            placeholder={running ? workingPlaceholder(toolName) : `Message ${toolName} — / for commands, @ for files`}
            rows={2}
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              setCaret(e.target.selectionStart ?? e.target.value.length);
            }}
            onSelect={(e) => setCaret(e.currentTarget.selectionStart ?? e.currentTarget.value.length)}
            onKeyDown={onBoxKey}
            onPaste={(e) => {
              // A pasted picture is attached; pasted text is typed.
              const pasted = pastedFiles(e.clipboardData);
              if (!pasted.length) return;
              e.preventDefault();
              void att.add(pasted, { pasted: true });
            }}
            className={HARNESS_COMPOSER_BOX}
          />
          <div className="flex flex-wrap items-center gap-1 px-2 pb-2">
            <AttachButton onPick={onAttachPick} />
            <span className="sr-only">Coding tool: {toolName}</span>
            <ModelPicker
              tools={pickerTools}
              value={pickerValue}
              recordFolder={recordFolder}
              onChange={onPick}
              lockTool={!canSwitch}
              toolAsks={canSwitch}
              draft={switchDraft}
              footer={switchFooter}
              onClose={onCancelSwitch}
              control={pickerControl}
              testId="code-pick"
              chipTestId="code-model-chip"
              defaultModelRow={!keepsLast || !sessionModel}
              defaultModelLabel={defaultModelLabel}
              defaultModelHeld={modelLive.defaultHeld ? modelLive.title || "Not while a reply runs" : undefined}
              keptModelLabel={keptModelLabel}
              defaultEffortRow={!keepsLast || !sessionEffort}
              defaultEffortLabel={defaultEffortWords(keepsLast)}
              defaultEffortHeld={effortLive.defaultHeld ? effortLive.title || "Not while a reply runs" : undefined}
              effortHeld={effortLive.held ? effortLive.title || "Not while a reply runs" : undefined}
              title={keepsLast ? keepsLastTitle(sessionTool) : modelLive.title || undefined}
              onOpen={onPickerOpen}
              shortcut
            />
            <ModeChip tool={tool} value={sessionMode} active={active && !asking} onChange={onModeChange} />
            {/* Remote: asks for your OK also go to your phone (lib/remoteAsks). */}
            <RemoteChip testId="code-remote" />
            <span
              data-testid="code-account-chip"
              title={
                signsInItself(sessionTool, tools)
                  ? ownSignInTitle(sessionTool, tools)
                  : switchedTools
                    ? accountNowTitle
                    : "The account this session runs on (chosen when it was made)"
              }
              className="inline-flex h-7 max-w-[12rem] items-center gap-1.5 truncate px-2 text-[12px] text-zinc-500"
            >
              <UserRound size={13} aria-hidden="true" className="shrink-0" />
              <span className="truncate">{accountName}</span>
            </span>
            <span className="ml-auto" />
            {running && (text.trim() || att.files.length || files.length) ? (
              <button
                type="button"
                data-testid="code-steer-send"
                disabled={steering}
                onClick={submitSteer}
                aria-label={`Send a note to ${toolName}`}
                title={`Send a note to ${toolName} while it works (Ctrl+Enter) — Enter queues it for when it finishes`}
                className="grid h-8 w-8 place-items-center rounded-full bg-accent text-ink-950 transition-opacity disabled:opacity-40"
              >
                <ArrowUp size={15} aria-hidden="true" />
              </button>
            ) : null}
            {running ? (
              <button
                type="button"
                data-testid="code-stop"
                data-stopping={stopping ? "true" : undefined}
                onClick={onStop}
                aria-label={stopping ? "Stopping…" : `Stop ${toolName}`}
                title={stopping ? "Stopping…" : undefined}
                className="grid h-8 w-8 place-items-center rounded-full bg-white/[0.08] text-zinc-100 transition-colors hover:bg-white/[0.14]"
              >
                <Square size={13} aria-hidden="true" />
              </button>
            ) : (
              <button
                type="button"
                data-testid="code-send"
                disabled={!text.trim() && !att.files.length && !files.length && !waitingComments.length}
                onClick={submitSend}
                aria-label="Send"
                className="grid h-8 w-8 place-items-center rounded-full bg-accent text-ink-950 transition-opacity disabled:opacity-40"
              >
                <ArrowUp size={15} aria-hidden="true" />
              </button>
            )}
          </div>
        </div>
        {files.length ? (
          <p data-testid="code-files" className="mt-1 flex flex-wrap items-center gap-1 px-2 text-[11px] text-zinc-500">
            <span>{"With: "}</span>
            {files.map((f, idx) => {
              const name = f.split(/[\\/]/).pop() || f;
              return (
                <span key={`${f}-${idx}`} title={f} className="inline-flex items-center gap-0.5">
                  <span>{name}</span>
                  <button
                    type="button"
                    aria-label={`Remove ${name}`}
                    onClick={() => setFiles((cur) => cur.filter((_, j) => j !== idx))}
                    className="inline-flex rounded text-zinc-500 hover:text-zinc-200"
                  >
                    <X size={11} aria-hidden="true" />
                  </button>
                  {idx < files.length - 1 ? <span>{", "}</span> : null}
                </span>
              );
            })}
          </p>
        ) : null}
      </>
    );
  }),
);

export default CodeComposer;
