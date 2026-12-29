"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  FileText,
  FileSpreadsheet,
  FileType,
  Presentation,
  FileCode,
  File,
  FileDown,
  FileUp,
  FolderOpen,
  Upload,
  Sparkles,
  Archive,
  Brain,
  Lightbulb,
  RefreshCw,
  CalendarClock,
  ShieldCheck,
  ExternalLink,
  Copy,
  Check,
  type LucideIcon,
} from "lucide-react";
import { get, post, del, ApiError } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import { useFocusRef } from "@/lib/useFocusRef";
import { timeAgo } from "@/lib/format";
import type { DocumentRead, DocumentWriteResult } from "@/lib/types";
import {
  Card,
  Badge,
  Empty,
  OfflineHint,
  ErrorNote,
  SuccessNote,
  LoaderInline,
  SkeletonRows,
  ConfirmButton,
  SectionLabel,
  type Tone,
} from "@/components/ui";
import { PageHeader } from "@/components/PageHeader";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { PageShell, Reveal } from "@/components/motion";
import { VoiceInput, appendDictation } from "@/components/VoiceInput";
import { FilePickerModal } from "@/components/FilePickerModal";
import { PageGrid } from "@/components/PageGrid";

/* -------------------------------------------------------------------------- */
/*  File-type detection (from the path/filename suffix)                        */
/* -------------------------------------------------------------------------- */

interface DocType {
  label: string;
  tone: Tone;
  Icon: LucideIcon;
}

const EXT_TYPE: Record<string, DocType> = {
  doc: { label: "Word", tone: "cyan", Icon: FileText },
  docx: { label: "Word", tone: "cyan", Icon: FileText },
  xls: { label: "Excel", tone: "green", Icon: FileSpreadsheet },
  xlsx: { label: "Excel", tone: "green", Icon: FileSpreadsheet },
  pdf: { label: "PDF", tone: "red", Icon: FileType },
  ppt: { label: "PowerPoint", tone: "amber", Icon: Presentation },
  pptx: { label: "PowerPoint", tone: "amber", Icon: Presentation },
  md: { label: "Markdown", tone: "violet", Icon: FileCode },
  csv: { label: "CSV", tone: "green", Icon: FileSpreadsheet },
  txt: { label: "Text", tone: "slate", Icon: FileText },
  json: { label: "JSON", tone: "slate", Icon: FileCode },
  html: { label: "HTML", tone: "slate", Icon: FileCode },
  yaml: { label: "YAML", tone: "slate", Icon: FileCode },
  yml: { label: "YAML", tone: "slate", Icon: FileCode },
  log: { label: "Log", tone: "slate", Icon: FileText },
};

function docTypeFor(name: string): DocType {
  const trimmed = name.trim();
  const ext =
    trimmed.includes(".") && !trimmed.endsWith(".")
      ? trimmed.split(".").pop()!.toLowerCase()
      : "";
  return (
    EXT_TYPE[ext] ?? {
      label: ext ? ext.toUpperCase() : "Text",
      tone: "slate" as Tone,
      Icon: File,
    }
  );
}

const SUPPORTED_CREATE =
  "Word (.docx), Excel (.xlsx), PowerPoint (.pptx), PDF (.pdf), CSV (.csv), Markdown (.md), Text (.txt)";

/* -------------------------------------------------------------------------- */
/*  API payload shapes local to this page                                      */
/* -------------------------------------------------------------------------- */

/** POST /documents/upload response (same contract the chat composer uses). */
interface UploadResult {
  path: string;
  name?: string;
  bytes?: number;
}

/** POST /documents/enhance response — an AI-polished draft for review. */
interface EnhanceResult {
  filename: string;
  content: string;
  notes: string;
}

/* ---- Living documents (auto-regenerating reports) ------------------------ */

type LiveFormat = "md" | "html" | "docx" | "pdf";
type LiveRefresh = "manual" | "hourly" | "daily" | "weekly";

/** One record from GET /documents/live. */
interface LivingDoc {
  id: string;
  name: string;
  prompt: string;
  format: string;
  path: string;
  schedule_name: string | null;
  last_error: string | null;
  updated_at: string;
  created_at: string;
}

/** POST /documents/live body — cron and interval_seconds are alternatives. */
interface LiveCreateBody {
  name: string;
  prompt: string;
  format: LiveFormat;
  cron?: string;
  interval_seconds?: number;
}

/** POST /documents/live and …/regenerate both answer with the file path. */
interface LivePathResult {
  path: string;
}

const LIVE_FORMATS: { value: LiveFormat; label: string }[] = [
  { value: "md", label: "Markdown (.md)" },
  { value: "html", label: "HTML (.html)" },
  { value: "docx", label: "Word (.docx)" },
  { value: "pdf", label: "PDF (.pdf)" },
];

const LIVE_REFRESH: { value: LiveRefresh; label: string }[] = [
  { value: "manual", label: "Manual only" },
  { value: "hourly", label: "Hourly" },
  { value: "daily", label: "Daily 7am" },
  { value: "weekly", label: "Weekly Mon 7am" },
];

/** Map the refresh choice onto the create-body schedule fields. */
function refreshFields(
  r: LiveRefresh,
): Pick<LiveCreateBody, "cron" | "interval_seconds"> {
  switch (r) {
    case "hourly":
      return { interval_seconds: 3600 };
    case "daily":
      return { cron: "0 7 * * *" };
    case "weekly":
      return { cron: "0 7 * * 1" };
    default:
      return {};
  }
}

/* -------------------------------------------------------------------------- */
/*  Helpers                                                                    */
/* -------------------------------------------------------------------------- */

/** Read a File as raw base64 (FileReader gives a data: URL — strip the prefix). */
function readAsBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("could not read file"));
    reader.onload = () => {
      const res = String(reader.result);
      const comma = res.indexOf(",");
      resolve(comma >= 0 ? res.slice(comma + 1) : res);
    };
    reader.readAsDataURL(file);
  });
}

/** Last path segment (handles both / and \ separators). */
function baseName(path: string): string {
  const parts = path.split(/[\\/]/);
  return parts[parts.length - 1] || path;
}

/* -------------------------------------------------------------------------- */
/*  Saved-file actions (Open / Copy path)                                      */
/* -------------------------------------------------------------------------- */

/**
 * v1.315.0: a save used to end on a raw path the user then had to hunt for in
 * Explorer. The two things anyone does next — open it, or paste its path
 * somewhere — sit right beside it. Same contract as the chat's ArtifactsRail:
 * POST /documents/open {path} (the daemon's _preview_path may refuse a path or
 * type with a 4xx — that message is shown here, never swallowed), and the
 * clipboard write is try/caught (a denied clipboard must not crash the page,
 * and "Copied" only shows after a copy that really happened).
 */
function SavedFileActions({ path }: { path: string }) {
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const openingRef = useRef(false);
  const mountedRef = useRef(true);
  const copiedTimerRef = useRef<number | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      openingRef.current = false;
      if (copiedTimerRef.current !== null) {
        window.clearTimeout(copiedTimerRef.current);
        copiedTimerRef.current = null;
      }
    };
  }, []);

  async function open() {
    if (openingRef.current || opening) return;
    openingRef.current = true;
    setOpening(true);
    setError(null);
    try {
      await post("/documents/open", { path });
    } catch (e) {
      if (!mountedRef.current) return;
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      openingRef.current = false;
      if (mountedRef.current) setOpening(false);
    }
  }

  async function copy() {
    try {
      const clip = typeof navigator !== "undefined" ? navigator.clipboard : undefined;
      if (!clip?.writeText) return;
      await clip.writeText(path);
      if (!mountedRef.current) return;
      setCopied(true);
      if (copiedTimerRef.current !== null) window.clearTimeout(copiedTimerRef.current);
      copiedTimerRef.current = window.setTimeout(() => {
        copiedTimerRef.current = null;
        if (mountedRef.current) setCopied(false);
      }, 1400);
    } catch {
      // A denied clipboard is not an error worth a banner; the path is on
      // screen and selectable.
    }
  }

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => void open()}
          disabled={opening}
          title="Open this file in its usual app"
          className="btn-ghost btn-sm"
        >
          {opening ? <LoaderInline /> : <ExternalLink size={13} />}
          Open
        </button>
        <button
          type="button"
          onClick={() => void copy()}
          title="Copy the file's full path"
          className="btn-ghost btn-sm"
        >
          {copied ? <Check size={13} className="text-tone-success" /> : <Copy size={13} />}
          Copy path
        </button>
        {/* The button keeps its name; the confirmation is a status beside it. */}
        <span role="status" className="text-[11px] text-tone-success">
          {copied ? "Copied" : ""}
        </span>
      </div>
      {error && <ErrorNote>{error}</ErrorNote>}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/*  Save-to-memory row                                                         */
/* -------------------------------------------------------------------------- */

const MEMORY_CAP = 8000; // /ltm/append + /memory text cap
const LESSON_CAP = 500; // /lessons excerpt cap

/** One reviewable PII candidate — a row with a checkbox in the redact card. */
interface RedactFinding {
  id: number;
  category: string;
  label: string;
  value: string;
  count: number;
  context: string;
}

interface RedactScan {
  source: string;
  name: string;
  findings: RedactFinding[];
  /** Offered before approval so the output never lands somewhere unasked. */
  default_output_path: string;
  suffix: string;
}

type RedactStyle = "black" | "label" | "remove";

interface RedactResult {
  path: string;
  name: string;
  source: string;
  style: string;
  counts: Record<string, number>;
  total: number;
  note: string;
}

type MemoryTarget = "ltm" | "working" | "lessons";

interface SaveTargetDef {
  key: MemoryTarget;
  label: string;
  Icon: LucideIcon;
}

const SAVE_TARGETS: SaveTargetDef[] = [
  { key: "ltm", label: "Long-term memory", Icon: Archive },
  { key: "working", label: "Working memory", Icon: Brain },
  { key: "lessons", label: "What I've learned", Icon: Lightbulb },
];

/**
 * "Save to → …" row shown wherever document text is on screen. Each button
 * pushes the text into one of the three memory systems.
 */
function SaveToMemoryRow({ filename, text }: { filename: string; text: string }) {
  const saveBusyRef = useRef(false);
  const [busy, setBusy] = useState<MemoryTarget | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function save(target: SaveTargetDef) {
    if (saveBusyRef.current) return;
    saveBusyRef.current = true;
    setBusy(target.key);
    setSaved(null);
    setError(null);
    try {
      if (target.key === "ltm") {
        await post<unknown>("/ltm/append", {
          title: filename,
          content: text.slice(0, MEMORY_CAP),
        });
      } else if (target.key === "working") {
        await post<unknown>("/memory", {
          layer: "user",
          key: filename,
          text: text.slice(0, MEMORY_CAP),
        });
      } else {
        await post<unknown>("/lessons", {
          text: `From ${filename}: ${text.slice(0, LESSON_CAP)}`,
        });
      }
      setSaved(target.label);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      saveBusyRef.current = false;
      setBusy(null);
    }
  }

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[11px] uppercase tracking-[0.1em] text-zinc-500">
          Save to →
        </span>
        {SAVE_TARGETS.map((t) => (
          <button
            key={t.key}
            type="button"
            onClick={() => void save(t)}
            disabled={busy !== null}
            className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-2.5 py-1 text-xs font-medium text-zinc-300 transition-colors hover:border-accent/40 hover:text-accent-soft disabled:opacity-50"
          >
            {busy === t.key ? (
              <LoaderInline label="Saving…" />
            ) : (
              <>
                <t.Icon size={13} /> {t.label}
              </>
            )}
          </button>
        ))}
      </div>
      {saved && <SuccessNote>Saved to {saved}.</SuccessNote>}
      {error && <ErrorNote>{error}</ErrorNote>}
    </div>
  );
}

/** Example chips on the read card's empty state: the document jobs that have
 *  no control on this page because they are done from Chat (v1.232.0). */
const CHAT_DOC_EXAMPLES: { label: string; ask: string }[] = [
  { label: "Convert", ask: "Convert report.docx to PDF" },
  { label: "Split", ask: "Split statement.pdf into one file per page" },
  { label: "Merge", ask: "Merge invoice-1.pdf and invoice-2.pdf into one PDF" },
  { label: "Batch", ask: "Summarize every PDF in my Inbox folder into one table" },
];

/* -------------------------------------------------------------------------- */
/*  Page                                                                       */
/* -------------------------------------------------------------------------- */

export default function DocumentsPage() {
  // Deep-link target: /documents?focus=redact lands on the Redact card.
  const redactFocusRef = useFocusRef<HTMLDivElement>("redact");

  /* ---- Read / extract --------------------------------------------------- */
  const [readPath, setReadPath] = useState("");
  const [readText, setReadText] = useState<string | null>(null);
  // How the text came to be (or why it couldn't) — e.g. the scanned-PDF OCR note.
  const [readNote, setReadNote] = useState("");
  const [readDoneType, setReadDoneType] = useState<DocType | null>(null);
  const [readName, setReadName] = useState<string | null>(null);
  const [readBusy, setReadBusy] = useState(false);
  const [readError, setReadError] = useState<string | null>(null);
  const [readOffline, setReadOffline] = useState(false);
  const [browseOpen, setBrowseOpen] = useState(false);

  /* ---- Drop zone (upload → read) ----------------------------------------- */
  const [dragOver, setDragOver] = useState(false);
  const [uploadBusy, setUploadBusy] = useState(false);
  const uploadBusyRef = useRef(false);
  const dropFileRef = useRef<HTMLInputElement>(null);

  /* ---- Create document -------------------------------------------------- */
  const [name, setName] = useState("");
  const [content, setContent] = useState("");
  const [writeBusy, setWriteBusy] = useState(false);
  const [writeError, setWriteError] = useState<string | null>(null);
  const [writeOk, setWriteOk] = useState<DocumentWriteResult | null>(null);
  const [writeOffline, setWriteOffline] = useState(false);

  /* ---- AI enhance -------------------------------------------------------- */
  const [enhanceBusy, setEnhanceBusy] = useState(false);
  const [enhanceError, setEnhanceError] = useState<string | null>(null);
  const [suggestion, setSuggestion] = useState<EnhanceResult | null>(null);

  /* ---- Living documents --------------------------------------------------- */
  const live = useApi<{ docs: LivingDoc[] }>("/documents/live");
  const [liveName, setLiveName] = useState("");
  const [livePrompt, setLivePrompt] = useState("");
  const [liveFormat, setLiveFormat] = useState<LiveFormat>("md");
  const [liveRefresh, setLiveRefresh] = useState<LiveRefresh>("manual");
  const [liveBusy, setLiveBusy] = useState(false);
  const [liveError, setLiveError] = useState<string | null>(null);
  const [liveOk, setLiveOk] = useState<string | null>(null);
  const [liveOffline, setLiveOffline] = useState(false);
  const liveActionRef = useRef(new Set<string>());
  const [regenIds, setRegenIds] = useState<Set<string>>(() => new Set());
  const [removingIds, setRemovingIds] = useState<Set<string>>(() => new Set());
  const [liveActionError, setLiveActionError] = useState<string | null>(null);

  // ---- Redact PII ---------------------------------------------------------
  // Deliberately a two-step UI. Redaction used to be reachable only through an
  // agent, where "show the user the findings first" was advice in a prompt —
  // so it got skipped, and the output landed wherever the default pointed.
  // Here the scan ALWAYS precedes the write and the destination is on screen
  // before anything is approved.
  const [redPath, setRedPath] = useState("");
  const [redNames, setRedNames] = useState("");
  const [redScan, setRedScan] = useState<RedactScan | null>(null);
  const [redChecked, setRedChecked] = useState<Set<number>>(new Set());
  const [redStyle, setRedStyle] = useState<RedactStyle>("black");
  const [redOut, setRedOut] = useState("");
  const [redScanBusy, setRedScanBusy] = useState(false);
  const [redApplyBusy, setRedApplyBusy] = useState(false);
  const [redError, setRedError] = useState<string | null>(null);
  const [redResult, setRedResult] = useState<RedactResult | null>(null);
  const [redBrowse, setRedBrowse] = useState(false);
  const [redOutBrowse, setRedOutBrowse] = useState(false);
  const [redOverwrite, setRedOverwrite] = useState(false);

  const redScanBusyRef = useRef(false);
  const redScanSeqRef = useRef(0);
  const redScanKeyRef = useRef("");
  const redApplyBusyRef = useRef(false);

  const redTerms = () =>
    (redScan?.findings ?? [])
      .filter((f) => redChecked.has(f.id))
      .map((f) => f.value);

  async function runRedactScan(e: React.FormEvent) {
    e.preventDefault();
    const path = redPath.trim();
    const key = `${path}\0${redNames.trim()}`;
    if (!path || redApplyBusyRef.current) return;
    if (redScanBusyRef.current && redScanKeyRef.current === key) return;
    const seq = ++redScanSeqRef.current;
    redScanKeyRef.current = key;
    redScanBusyRef.current = true;
    setRedScanBusy(true);
    setRedError(null);
    setRedResult(null);
    setRedScan(null);
    try {
      const extra = redNames
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const scan = await post<RedactScan>("/documents/redact/scan", {
        path,
        extra_terms: extra,
      });
      if (!mountedRef.current || seq !== redScanSeqRef.current) return;
      setRedScan(scan);
      // Everything starts ticked: the common case is "redact all of it", and
      // un-ticking the few you want to keep is less work than ticking twelve.
      setRedChecked(new Set(scan.findings.map((f) => f.id)));
      setRedOut(scan.default_output_path);
      setRedOverwrite(false);
    } catch (err) {
      if (!mountedRef.current || seq !== redScanSeqRef.current) return;
      setRedError(err instanceof ApiError ? err.message : String(err));
    } finally {
      if (seq === redScanSeqRef.current) {
        redScanBusyRef.current = false;
        redScanKeyRef.current = "";
        if (mountedRef.current) setRedScanBusy(false);
      }
    }
  }

  async function runRedactApply() {
    const terms = redTerms();
    if (!terms.length || redApplyBusyRef.current || redScanBusyRef.current) return;
    redApplyBusyRef.current = true;
    setRedApplyBusy(true);
    setRedError(null);
    try {
      const res = await post<RedactResult>("/documents/redact/apply", {
        path: redScan?.source ?? redPath.trim(),
        terms,
        style: redStyle,
        output_path: redOut.trim(),
        overwrite: redOverwrite,
      });
      if (!mountedRef.current) return;
      setRedResult(res);
      setRedScan(null);
      setRedChecked(new Set());
    } catch (err) {
      if (!mountedRef.current) return;
      const msg = err instanceof ApiError ? err.message : String(err);
      setRedError(msg);
      // 409 = a file is already there. Offer the override rather than making
      // the user guess why nothing happened.
      if (err instanceof ApiError && err.status === 409) setRedOverwrite(false);
    } finally {
      redApplyBusyRef.current = false;
      if (mountedRef.current) setRedApplyBusy(false);
    }
  }

  const liveDocs = [...(live.data?.docs ?? [])].sort(
    (a, b) =>
      new Date(b.updated_at).getTime() - new Date(a.updated_at).getTime(),
  );

  const writeType = docTypeFor(name);
  const ReadIcon = (readDoneType ?? docTypeFor(readPath)).Icon;

  // Dropping a file OUTSIDE the drop zone must not navigate the tab away.
  useEffect(() => {
    const prevent = (e: DragEvent) => {
      if (Array.from(e.dataTransfer?.types ?? []).includes("Files"))
        e.preventDefault();
    };
    window.addEventListener("dragover", prevent);
    window.addEventListener("drop", prevent);
    return () => {
      window.removeEventListener("dragover", prevent);
      window.removeEventListener("drop", prevent);
    };
  }, []);

  const readBusyRef = useRef(false);
  const writeBusyRef = useRef(false);
  const enhanceBusyRef = useRef(false);
  const liveBusyRef = useRef(false);
  const extractSeqRef = useRef(0);
  const extractAbortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      extractAbortRef.current?.abort();
      extractAbortRef.current = null;
    };
  }, []);

  async function runExtract(path: string) {
    const seq = ++extractSeqRef.current;
    extractAbortRef.current?.abort();
    const ctrl = new AbortController();
    extractAbortRef.current = ctrl;
    readBusyRef.current = true;
    setReadBusy(true);
    setReadError(null);
    setReadOffline(false);
    try {
      const data = await get<DocumentRead>(
        `/documents/read?path=${encodeURIComponent(path)}`,
        { signal: ctrl.signal },
      );
      if (!mountedRef.current || seq !== extractSeqRef.current || ctrl.signal.aborted) return;
      setReadText(data.text ?? "");
      setReadNote(data.note ?? "");
      setReadDoneType(docTypeFor(data.path || path));
      setReadName(baseName(data.path || path));
    } catch (err) {
      if (!mountedRef.current || seq !== extractSeqRef.current || ctrl.signal.aborted) return;
      if (err instanceof ApiError && err.cancelled) return;
      if (err instanceof ApiError && err.status === 0) setReadOffline(true);
      else setReadError(err instanceof ApiError ? err.message : String(err));
      setReadText(null);
      setReadNote("");
      setReadDoneType(null);
      setReadName(null);
    } finally {
      if (extractAbortRef.current === ctrl) extractAbortRef.current = null;
      if (seq === extractSeqRef.current) {
        readBusyRef.current = false;
        if (mountedRef.current) setReadBusy(false);
      }
    }
  }

  function extract(e: React.FormEvent) {
    e.preventDefault();
    if (readBusy || readBusyRef.current || uploadBusy || uploadBusyRef.current) return;
    if (!readPath.trim()) return;
    void runExtract(readPath.trim());
  }

  /** Drop-zone flow: upload the local file, then read it straight away. */
  async function uploadAndRead(file: File) {
    if (uploadBusyRef.current || uploadBusy || readBusy || readBusyRef.current) return;
    uploadBusyRef.current = true;
    setUploadBusy(true);
    setReadError(null);
    setReadOffline(false);
    try {
      const content_b64 = await readAsBase64(file);
      if (!mountedRef.current) return;
      const res = await post<UploadResult>("/documents/upload", {
        filename: file.name,
        content_b64,
      });
      if (!mountedRef.current) return;
      setReadPath(res.path);
      await runExtract(res.path);
    } catch (err) {
      if (!mountedRef.current) return;
      if (err instanceof ApiError && err.status === 0) setReadOffline(true);
      else setReadError(err instanceof ApiError ? err.message : String(err));
    } finally {
      uploadBusyRef.current = false;
      if (mountedRef.current) setUploadBusy(false);
    }
  }

  function onDropZoneDrop(e: React.DragEvent<HTMLDivElement>) {
    e.preventDefault();
    setDragOver(false);
    const file = e.dataTransfer.files?.[0];
    if (file) void uploadAndRead(file);
  }

  function onPickLocalFile(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    e.target.value = ""; // allow re-selecting the same file
    if (file) void uploadAndRead(file);
  }

  async function create(e: React.FormEvent) {
    e.preventDefault();
    if (writeBusy || writeBusyRef.current) return;
    if (!name.trim() || !content.trim()) return;
    writeBusyRef.current = true;
    setWriteBusy(true);
    setWriteError(null);
    setWriteOk(null);
    setWriteOffline(false);
    try {
      const res = await post<DocumentWriteResult>("/documents/write", {
        path: name.trim(),
        content,
      });
      if (mountedRef.current) setWriteOk(res);
    } catch (err) {
      if (!mountedRef.current) return;
      if (err instanceof ApiError && err.status === 0) setWriteOffline(true);
      else setWriteError(err instanceof ApiError ? err.message : String(err));
    } finally {
      writeBusyRef.current = false;
      if (mountedRef.current) setWriteBusy(false);
    }
  }

  /** Ask the daemon's AI for a polished draft — never applied without review. */
  async function enhance() {
    if (enhanceBusy || enhanceBusyRef.current) return;
    if (!name.trim() || !content.trim()) return;
    enhanceBusyRef.current = true;
    setEnhanceBusy(true);
    setEnhanceError(null);
    setSuggestion(null);
    setWriteOffline(false);
    try {
      const res = await post<EnhanceResult>("/documents/enhance", {
        filename: name.trim(),
        content,
      });
      if (mountedRef.current) setSuggestion(res);
    } catch (err) {
      if (!mountedRef.current) return;
      if (err instanceof ApiError && err.status === 0) setWriteOffline(true);
      else setEnhanceError(err instanceof ApiError ? err.message : String(err));
    } finally {
      enhanceBusyRef.current = false;
      if (mountedRef.current) setEnhanceBusy(false);
    }
  }

  function applySuggestion() {
    if (!suggestion) return;
    setName(suggestion.filename);
    setContent(suggestion.content);
    setSuggestion(null);
  }

  /** Create a living document — the daemon generates the first version inline. */
  async function createLive(e: React.FormEvent) {
    e.preventDefault();
    if (liveBusy || liveBusyRef.current) return;
    if (!liveName.trim() || !livePrompt.trim()) return;
    liveBusyRef.current = true;
    setLiveBusy(true);
    setLiveError(null);
    setLiveOk(null);
    setLiveOffline(false);
    try {
      const body: LiveCreateBody = {
        name: liveName.trim(),
        prompt: livePrompt.trim(),
        format: liveFormat,
        ...refreshFields(liveRefresh),
      };
      const res = await post<LivePathResult>("/documents/live", body);
      if (!mountedRef.current) return;
      setLiveOk(res.path);
      setLiveName("");
      setLivePrompt("");
      setLiveFormat("md");
      setLiveRefresh("manual");
      live.reload();
    } catch (err) {
      if (!mountedRef.current) return;
      if (err instanceof ApiError && err.status === 0) setLiveOffline(true);
      else setLiveError(err instanceof ApiError ? err.message : String(err));
    } finally {
      liveBusyRef.current = false;
      if (mountedRef.current) setLiveBusy(false);
    }
  }

  async function regenerateLive(id: string) {
    if (liveActionRef.current.has(id)) return;
    liveActionRef.current.add(id);
    setRegenIds((prev) => new Set(prev).add(id));
    setLiveActionError(null);
    try {
      await post<LivePathResult>(
        `/documents/live/${encodeURIComponent(id)}/regenerate`,
      );
      if (mountedRef.current) live.reload();
    } catch (err) {
      if (!mountedRef.current) return;
      if (err instanceof ApiError && err.status === 0) setLiveOffline(true);
      else
        setLiveActionError(err instanceof ApiError ? err.message : String(err));
    } finally {
      liveActionRef.current.delete(id);
      if (mountedRef.current) {
        setRegenIds((prev) => {
          const next = new Set(prev);
          next.delete(id);
          return next;
        });
      }
    }
  }

  async function removeLive(id: string) {
    if (liveActionRef.current.has(id)) return;
    liveActionRef.current.add(id);
    setRemovingIds((prev) => new Set(prev).add(id));
    setLiveActionError(null);
    try {
      await del<unknown>(`/documents/live/${encodeURIComponent(id)}`);
      if (mountedRef.current) live.reload();
    } catch (err) {
      if (!mountedRef.current) return;
      if (err instanceof ApiError && err.status === 0) setLiveOffline(true);
      else
        setLiveActionError(err instanceof ApiError ? err.message : String(err));
    } finally {
      liveActionRef.current.delete(id);
      if (mountedRef.current) {
        setRemovingIds((prev) => {
          const next = new Set(prev);
          next.delete(id);
          return next;
        });
      }
    }
  }

  return (
    <PageShell>
      <Reveal>
        <PageHeader
          title="Documents"
          subtitle="Pull the text out of any PDF, Word, Excel, PowerPoint, CSV or Markdown file — or have Iron Jarvis create a real document for you. Dictate the contents with the mic."
        />
      </Reveal>

      {(readOffline ||
        writeOffline ||
        liveOffline ||
        live.error?.status === 0) && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}

      <Reveal>
        <PageGrid cols={2}>
          {/* ---- Read / extract -------------------------------------------- */}
          <Card title="Read & extract" icon={<FileDown size={15} />}>
            <form onSubmit={extract} className="space-y-3.5">
              {/* Drop zone: local file → upload → auto-read */}
              <div
                role="button"
                tabIndex={0}
                aria-label="Drop a file here to read it, or browse for one"
                onClick={() => {
                  if (!uploadBusy && !readBusy) dropFileRef.current?.click();
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    if (!uploadBusy && !readBusy) dropFileRef.current?.click();
                  }
                }}
                onDragOver={(e) => {
                  e.preventDefault();
                  setDragOver(true);
                }}
                onDragLeave={() => setDragOver(false)}
                onDrop={onDropZoneDrop}
                className={`flex w-full cursor-pointer flex-col items-center justify-center rounded-xl border border-dashed px-4 py-6 text-center transition-all ${
                  dragOver
                    ? "border-accent/70 bg-accent/[0.07] ring-2 ring-accent/30"
                    : "border-white/15 bg-ink-900/40 hover:border-accent/40"
                } ${uploadBusy || readBusy ? "opacity-60" : ""}`}
              >
                <div className="pointer-events-none flex flex-col items-center gap-1.5">
                  {uploadBusy ? (
                    <span className="text-sm text-zinc-300">
                      <LoaderInline label="Uploading…" />
                    </span>
                  ) : (
                    <>
                      <Upload size={18} className="text-accent-soft/70" />
                      <div className="text-sm text-zinc-300">
                        {/* v1.314.0 (UX wave 2): two doors, two names — this
                            one COPIES a file in ("choose a file"); the button
                            below reads a file where it is ("Pick from
                            folders…"). Both used to say "Browse". */}
                        Drop a file here to read it — or{" "}
                        <span className="font-medium text-accent-soft">
                          choose a file
                        </span>
                      </div>
                      <div className="text-[11px] text-zinc-600">
                        Copies the file into Iron Jarvis, then reads its text
                        automatically.
                      </div>
                    </>
                  )}
                </div>
              </div>
              <input
                ref={dropFileRef}
                type="file"
                className="hidden"
                onChange={onPickLocalFile}
              />

              <div>
                <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                  File path
                </label>
                {/* v1.313.0: on a phone the path shrank to ~70px beside two
                    buttons. The row wraps now: the path takes its own line
                    below sm and the buttons sit under it. `isolate` + `z-[1]`
                    keep the icon above the .field's blurred background. */}
                <div className="flex flex-wrap items-stretch gap-2">
                  <div className="relative isolate min-w-[12rem] flex-1 basis-full sm:basis-auto">
                    <span className="pointer-events-none absolute left-3 top-1/2 z-[1] -translate-y-1/2 text-accent-soft/70">
                      <ReadIcon size={15} />
                    </span>
                    <input
                      value={readPath}
                      onChange={(e) => setReadPath(e.target.value)}
                      placeholder="C:\Users\you\report.pdf"
                      className="field pl-9 font-mono"
                    />
                  </div>
                  <button
                    type="button"
                    onClick={() => setBrowseOpen(true)}
                    title="Pick a file from your folders — it is read where it is"
                    className="btn-ghost shrink-0"
                  >
                    <FolderOpen size={14} /> Pick from folders…
                  </button>
                  <button
                    type="submit"
                    disabled={readBusy || uploadBusy || !readPath.trim()}
                    className="btn-accent shrink-0"
                  >
                    {readBusy ? (
                      <LoaderInline label="Reading…" />
                    ) : (
                      <>
                        <FileDown size={14} /> Extract text
                      </>
                    )}
                  </button>
                </div>
                <div className="mt-1.5 text-[11px] text-zinc-600">
                  Paste the file&apos;s path or pick it from your folders. Reads
                  PDF, Word, Excel, PowerPoint, CSV, Markdown and plain text.
                </div>
              </div>

              {readError && <ErrorNote>{readError}</ErrorNote>}

              {readText !== null && !readError && (
                <div className="space-y-3">
                  <div>
                    <div className="mb-1.5 flex items-center justify-between">
                      <label className="block text-[12px] font-medium text-zinc-400">
                        Extracted text
                      </label>
                      {readDoneType && (
                        <Badge
                          value={readDoneType.label}
                          tone={readDoneType.tone}
                        />
                      )}
                    </div>
                    {readNote && (
                      <div className="mb-2 rounded-xl border border-accent/20 bg-accent/[0.05] px-3 py-2 text-[12px] leading-relaxed text-accent-soft/90">
                        {readNote}
                      </div>
                    )}
                    {readText.trim() ? (
                      <pre className="max-h-80 overflow-auto whitespace-pre-wrap rounded-xl border border-white/[0.06] bg-ink-900/80 px-3.5 py-3 font-mono text-xs leading-relaxed text-zinc-300">
                        {readText}
                      </pre>
                    ) : !readNote ? (
                      <div className="rounded-xl border border-white/[0.06] bg-ink-900/80 px-3.5 py-3 text-sm text-zinc-500">
                        The file was read but contained no extractable text.
                      </div>
                    ) : null}
                  </div>
                  {readText.trim() && readName && (
                    <SaveToMemoryRow
                      key={`read-${readName}`}
                      filename={readName}
                      text={readText}
                    />
                  )}
                </div>
              )}

              {readText === null && !readError && (
                <Empty icon={<FileDown size={22} />}>
                  Drop a file above, or enter a path and extract its text.
                  {/* Convert / split / merge / batch are chat jobs (the tools
                      are armed from the "+" menu); the chips open Chat with
                      the request typed in (v1.232.0). */}
                  <span className="mt-2 block text-[12px] text-zinc-500">
                    Convert, split, merge and batch are done from Chat — ask for it in chat, or use
                    the &ldquo;+&rdquo; menu:
                  </span>
                  <span className="mt-1.5 flex flex-wrap justify-center gap-1.5">
                    {CHAT_DOC_EXAMPLES.map((ex) => (
                      <Link
                        key={ex.label}
                        href={`/chat?ask=${encodeURIComponent(ex.ask)}`}
                        className="rounded-full border border-white/[0.08] bg-white/[0.03] px-2.5 py-0.5 text-[11px] text-zinc-300 transition-colors hover:border-accent/30 hover:text-accent-soft"
                      >
                        {ex.label}
                      </Link>
                    ))}
                  </span>
                </Empty>
              )}
            </form>
          </Card>

          {/* ---- Create document ------------------------------------------- */}
          <Card title="Create a document" icon={<FileUp size={15} />}>
            <form onSubmit={create} className="space-y-3.5">
              <div>
                <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                  File name
                </label>
                <div className="flex items-center gap-2">
                  <div className="relative isolate flex-1">
                    <span className="pointer-events-none absolute left-3 top-1/2 z-[1] -translate-y-1/2 text-accent-soft/70">
                      <writeType.Icon size={15} />
                    </span>
                    <input
                      value={name}
                      onChange={(e) => setName(e.target.value)}
                      placeholder="summary.docx"
                      className="field pl-9 font-mono"
                    />
                  </div>
                  <Badge value={writeType.label} tone={writeType.tone} />
                </div>
                <div className="mt-1.5 text-[11px] text-zinc-600">
                  Saved in Iron Jarvis&apos;s own documents folder — the
                  extension picks the format.
                </div>
              </div>

              <div>
                <div className="mb-1.5 flex items-center justify-between">
                  <label className="block text-[12px] font-medium text-zinc-400">
                    Contents
                  </label>
                  <VoiceInput
                    size="sm"
                    onTranscript={(chunk) =>
                      setContent((p) => appendDictation(p, chunk))
                    }
                  />
                </div>
                <textarea
                  value={content}
                  onChange={(e) => setContent(e.target.value)}
                  rows={8}
                  placeholder="Write or dictate the document body. Each line becomes a paragraph / row / slide bullet depending on the format…"
                  className="field resize-y"
                />
              </div>

              <div className="flex items-stretch gap-2">
                <button
                  type="submit"
                  disabled={writeBusy || !name.trim() || !content.trim()}
                  className="btn-accent flex-1"
                >
                  {writeBusy ? (
                    <LoaderInline label="Creating…" />
                  ) : (
                    <>
                      <FileUp size={14} /> Create document
                    </>
                  )}
                </button>
                <button
                  type="button"
                  onClick={() => void enhance()}
                  disabled={
                    enhanceBusy || writeBusy || !name.trim() || !content.trim()
                  }
                  title="Have the AI polish the filename and contents; you review before anything is applied"
                  className="btn-ghost shrink-0"
                >
                  {enhanceBusy ? (
                    <LoaderInline label="Polishing… (5-20s)" />
                  ) : (
                    <>
                      <Sparkles size={14} /> Enhance with AI
                    </>
                  )}
                </button>
              </div>

              {enhanceError && <ErrorNote>{enhanceError}</ErrorNote>}

              {suggestion && (
                <div className="space-y-3 rounded-xl border border-accent/25 bg-accent/[0.05] p-3.5">
                  <div className="flex items-center gap-2 text-[11px] font-medium uppercase tracking-[0.1em] text-accent-soft">
                    <Sparkles size={13} /> AI suggestion — review before
                    applying
                  </div>
                  <div>
                    <div className="mb-1 text-[12px] font-medium text-zinc-400">
                      Suggested file name
                    </div>
                    <div className="font-mono text-xs text-zinc-200">
                      {suggestion.filename}
                    </div>
                  </div>
                  <div>
                    <div className="mb-1 text-[12px] font-medium text-zinc-400">
                      Suggested contents
                    </div>
                    <pre className="max-h-56 overflow-auto whitespace-pre-wrap rounded-lg border border-white/[0.06] bg-ink-900/80 px-3 py-2.5 font-mono text-xs leading-relaxed text-zinc-300">
                      {suggestion.content}
                    </pre>
                  </div>
                  {suggestion.notes && (
                    <div className="text-xs leading-relaxed text-zinc-400">
                      {suggestion.notes}
                    </div>
                  )}
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={applySuggestion}
                      className="btn-accent"
                    >
                      <Sparkles size={14} /> Apply suggestion
                    </button>
                    <button
                      type="button"
                      onClick={() => setSuggestion(null)}
                      className="btn-ghost"
                    >
                      Keep mine
                    </button>
                  </div>
                  <div className="text-[11px] text-zinc-600">
                    Applying only fills the form — nothing is saved until you
                    click Create document.
                  </div>
                </div>
              )}

              {writeOk && (
                <div className="space-y-3">
                  <div data-testid="doc-write-saved" className="space-y-2">
                    <SuccessNote>
                      Saved{" "}
                      <span className="break-all font-mono text-emerald-100">
                        {writeOk.path}
                      </span>{" "}
                      ({writeOk.bytes.toLocaleString()} bytes).
                    </SuccessNote>
                    <SavedFileActions key={writeOk.path} path={writeOk.path} />
                  </div>
                  <SaveToMemoryRow
                    key={`write-${writeOk.path}`}
                    filename={baseName(writeOk.path)}
                    text={content}
                  />
                </div>
              )}
              {writeError && <ErrorNote>{writeError}</ErrorNote>}

              <div className="text-[11px] text-zinc-600">
                Supported: {SUPPORTED_CREATE}.
              </div>
            </form>
          </Card>
        </PageGrid>
      </Reveal>

      {/* ---- Redact PII --------------------------------------------------- */}
      <Reveal>
        {/* ?focus=redact lands here — Card doesn't forward refs, so wrap it. */}
        <div ref={redactFocusRef}>
        <Card title="Hide personal details (SSNs, phone numbers…)" icon={<ShieldCheck size={15} />}>
          <div className="space-y-5">
            <p className="text-sm text-zinc-400">
              Scan a document for personal data, tick exactly what should go,
              and write a redacted copy in the same format. The original is
              never modified.
            </p>

            <form onSubmit={runRedactScan} className="space-y-3.5">
              <div className="space-y-1.5">
                {/* v1.314.0: the page's one label style (SectionLabel). */}
                <SectionLabel>Document</SectionLabel>
                {/* v1.313.0: wraps like the Read row, so the path stays
                    readable on a phone. The sizing sits on a wrapper because
                    .field is width:100%, which on the input itself would
                    make `sm:basis-auto` a full line on desktop too. */}
                <div className="flex flex-wrap gap-2">
                  <div className="min-w-[12rem] flex-1 basis-full sm:basis-auto">
                    <input
                      value={redPath}
                      onChange={(e) => setRedPath(e.target.value)}
                      placeholder="e.g. C:\Users\you\Documents\organizer.docx"
                      className="field"
                      aria-label="Document to redact"
                    />
                  </div>
                  <button
                    type="button"
                    onClick={() => setRedBrowse(true)}
                    title="Pick a document from your folders — the original is never changed"
                    className="btn-ghost shrink-0"
                  >
                    <FolderOpen size={14} /> Pick from folders…
                  </button>
                </div>
              </div>

              <div className="space-y-1.5">
                <SectionLabel>Names to also look for</SectionLabel>
                <div className="text-[11px] text-zinc-500">
                  Comma separated. Patterns catch SSNs, EINs, emails, phones,
                  cards, accounts, DOBs, addresses and IPs; people and employers
                  need naming.
                </div>
                <input
                  value={redNames}
                  onChange={(e) => setRedNames(e.target.value)}
                  placeholder="e.g. Jane Q. Client, John Client, Acme Payroll"
                  className="field w-full"
                  aria-label="Extra terms to flag"
                />
              </div>

              <button
                type="submit"
                disabled={!redPath.trim() || redScanBusy || redApplyBusy}
                className="btn-accent"
              >
                {redScanBusy ? <LoaderInline /> : <ShieldCheck size={14} />}
                {redScanBusy ? "Looking…" : "Find personal details"}
              </button>
            </form>

            {redError && <ErrorNote>{redError}</ErrorNote>}

            {redResult && (
              <div data-testid="doc-redact-saved" className="space-y-2">
                <SuccessNote>
                  Redacted {redResult.total} item
                  {redResult.total === 1 ? "" : "s"} →{" "}
                  <span className="break-all font-mono">{redResult.path}</span>
                  {redResult.note ? ` · ${redResult.note}` : ""}
                </SuccessNote>
                <SavedFileActions key={redResult.path} path={redResult.path} />
              </div>
            )}

            {redScan && (
              <div className="space-y-4 border-t hairline pt-4">
                {redScan.findings.length === 0 ? (
                  <Empty icon={<ShieldCheck size={20} />}>
                    No personal data found. If you expected names, add them
                    above and scan again.
                  </Empty>
                ) : (
                  <>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <p className="text-[13px] text-zinc-300">
                        {redScan.findings.length} item
                        {redScan.findings.length === 1 ? "" : "s"} found in{" "}
                        <span className="font-mono text-zinc-400">
                          {redScan.name}
                        </span>{" "}
                        — {redChecked.size} selected
                      </p>
                      <div className="flex gap-2">
                        <button
                          type="button"
                          className="btn-ghost btn-sm"
                          onClick={() =>
                            setRedChecked(
                              new Set(redScan.findings.map((f) => f.id)),
                            )
                          }
                        >
                          Select all
                        </button>
                        <button
                          type="button"
                          className="btn-ghost btn-sm"
                          onClick={() => setRedChecked(new Set())}
                        >
                          Clear
                        </button>
                      </div>
                    </div>

                    <ul className="max-h-80 space-y-1 overflow-y-auto pr-1">
                      {redScan.findings.map((f) => {
                        const on = redChecked.has(f.id);
                        return (
                          <li key={f.id}>
                            <label
                              className={`flex cursor-pointer items-start gap-2.5 rounded-lg border p-2.5 transition-colors ${
                                on
                                  ? "border-accent/30 bg-accent/[0.06]"
                                  : "border-white/[0.06] hover:bg-white/[0.03]"
                              }`}
                            >
                              <input
                                type="checkbox"
                                checked={on}
                                onChange={() =>
                                  setRedChecked((prev) => {
                                    const next = new Set(prev);
                                    if (next.has(f.id)) next.delete(f.id);
                                    else next.add(f.id);
                                    return next;
                                  })
                                }
                                className="mt-0.5 shrink-0 accent-accent"
                                aria-label={`Redact ${f.label} ${f.value}`}
                              />
                              <div className="min-w-0 flex-1">
                                <div className="flex flex-wrap items-center gap-2">
                                  <Badge value={f.label} tone="cyan" />
                                  <span className="truncate font-mono text-[12.5px] text-zinc-200">
                                    {f.value}
                                  </span>
                                  {f.count > 1 && (
                                    <span className="text-[11px] text-zinc-500">
                                      ×{f.count}
                                    </span>
                                  )}
                                </div>
                                <p className="mt-1 truncate text-[11px] text-zinc-500">
                                  …{f.context}…
                                </p>
                              </div>
                            </label>
                          </li>
                        );
                      })}
                    </ul>

                    <div className="grid gap-3.5 sm:grid-cols-2">
                      <div className="space-y-1.5">
                        <SectionLabel>Style</SectionLabel>
                        <select
                          value={redStyle}
                          onChange={(e) =>
                            setRedStyle(e.target.value as RedactStyle)
                          }
                          className="field w-full"
                          aria-label="Redaction style"
                        >
                          <option value="black">
                            Black bars (same length, layout preserved)
                          </option>
                          <option value="label">
                            Labels ([SSN], [EMAIL] tags)
                          </option>
                          <option value="remove">Remove — deleted outright</option>
                        </select>
                      </div>
                      <div className="space-y-1.5">
                        <SectionLabel>Save to</SectionLabel>
                        <div className="flex gap-2">
                          <input
                            value={redOut}
                            onChange={(e) => {
                              setRedOut(e.target.value);
                              setRedOverwrite(false);
                            }}
                            className="field flex-1 font-mono text-[12px]"
                            aria-label="Output path"
                          />
                          <button
                            type="button"
                            onClick={() => setRedOutBrowse(true)}
                            className="btn-ghost shrink-0"
                            title="Choose a folder"
                          >
                            <FolderOpen size={14} />
                          </button>
                        </div>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-3">
                      <button
                        type="button"
                        onClick={runRedactApply}
                        disabled={redChecked.size === 0 || redApplyBusy || redScanBusy}
                        className="btn-accent"
                      >
                        {redApplyBusy ? <LoaderInline /> : <ShieldCheck size={14} />}
                        {redApplyBusy
                          ? "Redacting…"
                          : `Redact ${redChecked.size} item${
                              redChecked.size === 1 ? "" : "s"
                            }`}
                      </button>
                      {redChecked.size === 0 && (
                        <span className="text-xs text-zinc-500">
                          Tick at least one item.
                        </span>
                      )}
                      <label className="flex items-center gap-1.5 text-xs text-zinc-400">
                        <input
                          type="checkbox"
                          checked={redOverwrite}
                          onChange={(e) => setRedOverwrite(e.target.checked)}
                          className="accent-accent"
                        />
                        Replace the file if one is already there
                      </label>
                    </div>
                  </>
                )}
              </div>
            )}
          </div>
        </Card>
        </div>
      </Reveal>

      {/* ---- Living documents ------------------------------------------- */}
      <Reveal>
        <Card title="Living documents" icon={<RefreshCw size={15} />}>
          <div className="space-y-5">
            <p className="text-sm text-zinc-400">
              A living document regenerates itself on a schedule — reports that
              stay fresh instead of going stale.
            </p>

            <form onSubmit={createLive} className="space-y-3.5">
              <div className="grid gap-3.5 sm:grid-cols-3">
                <div>
                  <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Name
                  </label>
                  <input
                    value={liveName}
                    onChange={(e) => setLiveName(e.target.value)}
                    placeholder="Weekly status report"
                    className="field"
                  />
                </div>
                <div>
                  <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Format
                  </label>
                  <select
                    aria-label="Format"
                    value={liveFormat}
                    onChange={(e) =>
                      setLiveFormat(e.target.value as LiveFormat)
                    }
                    className="field"
                  >
                    {LIVE_FORMATS.map((f) => (
                      <option key={f.value} value={f.value}>
                        {f.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="mb-1.5 flex items-center gap-1.5 text-[12px] font-medium text-zinc-400">
                    <CalendarClock size={12} /> Refresh
                  </label>
                  <select
                    aria-label="Refresh schedule"
                    value={liveRefresh}
                    onChange={(e) =>
                      setLiveRefresh(e.target.value as LiveRefresh)
                    }
                    className="field"
                  >
                    {LIVE_REFRESH.map((r) => (
                      <option key={r.value} value={r.value}>
                        {r.label}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div>
                <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                  Prompt
                </label>
                <textarea
                  value={livePrompt}
                  onChange={(e) => setLivePrompt(e.target.value)}
                  rows={3}
                  placeholder="What should this document always contain?"
                  className="field resize-y"
                />
              </div>

              <button
                type="submit"
                disabled={liveBusy || !liveName.trim() || !livePrompt.trim()}
                className="btn-accent"
              >
                {liveBusy ? (
                  <LoaderInline label="Generating first version… (5-30s)" />
                ) : (
                  <>
                    <RefreshCw size={14} /> Create living document
                  </>
                )}
              </button>
              {liveOk && (
                <SuccessNote>
                  First version generated at{" "}
                  <span className="font-mono text-emerald-100">{liveOk}</span>.
                </SuccessNote>
              )}
              {liveError && <ErrorNote>{liveError}</ErrorNote>}
            </form>

            <div className="space-y-2.5">
              <div className="text-[12px] font-medium text-zinc-400">
                Your living documents
                {liveDocs.length ? ` · ${liveDocs.length}` : ""}
              </div>
              {liveActionError && <ErrorNote>{liveActionError}</ErrorNote>}
              {live.loading && !live.data ? (
                <SkeletonRows rows={3} />
              ) : live.error && !live.data ? (
                <LoadFailedLine thing="Living documents" error={live.error} onRetry={live.reload} />
              ) : liveDocs.length === 0 ? (
                <Empty icon={<RefreshCw size={22} />}>
                  No living documents yet. Create one above and it keeps itself
                  up to date.
                </Empty>
              ) : (
                <div className="space-y-2.5">
                  {liveDocs.map((d) => (
                    <div
                      key={d.id}
                      className="rounded-xl border border-white/[0.06] bg-white/[0.015] px-4 py-3 transition-colors hover:border-white/10 hover:bg-white/[0.03]"
                    >
                      <div className="flex items-start justify-between gap-3">
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-medium text-zinc-100">
                              {d.name}
                            </span>
                            <Badge
                              value={d.format}
                              tone={docTypeFor(`f.${d.format}`).tone}
                            />
                            <span className="inline-flex items-center gap-1 rounded-full border border-white/10 px-2 py-0.5 text-[10px] font-medium text-zinc-400">
                              <CalendarClock size={10} />{" "}
                              {d.schedule_name?.trim() || "manual"}
                            </span>
                            <span className="text-[11px] text-zinc-600">
                              updated {timeAgo(d.updated_at)}
                            </span>
                          </div>
                          {d.last_error?.trim() && (
                            <div className="mt-1 text-[11px] text-rose-300">
                              {d.last_error}
                            </div>
                          )}
                          <div
                            className="mt-1.5 truncate font-mono text-[11px] text-zinc-500"
                            title={d.path}
                          >
                            {d.path}
                          </div>
                        </div>
                        <div className="flex shrink-0 items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => void regenerateLive(d.id)}
                            disabled={regenIds.has(d.id) || removingIds.has(d.id)}
                            title="Regenerate this document now (5-30s)"
                            className="inline-flex items-center gap-1.5 rounded-lg border border-accent/30 bg-accent/[0.08] px-2.5 py-1 text-xs font-medium text-accent-soft transition-colors hover:bg-accent/[0.14] disabled:opacity-50"
                          >
                            {regenIds.has(d.id) ? (
                              <LoaderInline label="Regenerating…" />
                            ) : (
                              <>
                                <RefreshCw size={13} /> Regenerate now
                              </>
                            )}
                          </button>
                          <ConfirmButton
                            onConfirm={() => removeLive(d.id)}
                            label="Delete"
                            disabled={regenIds.has(d.id) || removingIds.has(d.id)}
                            title="Removes from Iron Jarvis only — the file stays on disk"
                          />
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </Card>
      </Reveal>

      <FilePickerModal
        open={browseOpen}
        onClose={() => setBrowseOpen(false)}
        onPick={(path) => setReadPath(path)}
        title="Pick a file to read"
      />

      <FilePickerModal
        open={redBrowse}
        onClose={() => setRedBrowse(false)}
        onPick={(path) => {
          redScanSeqRef.current += 1;
          redScanBusyRef.current = false;
          redScanKeyRef.current = "";
          setRedScanBusy(false);
          setRedPath(path);
          setRedScan(null); // a new source invalidates the previous findings
          setRedResult(null);
        }}
        title="Pick a document to redact"
      />

      <FilePickerModal
        open={redOutBrowse}
        onClose={() => setRedOutBrowse(false)}
        pickFolders
        onPick={(folder) => {
          // Keep the filename, swap the folder — the picker chooses WHERE, the
          // name stays derived from the source so the format can't drift.
          const name = redOut.split(/[\\/]/).pop() || "redacted";
          const sep = folder.includes("\\") ? "\\" : "/";
          setRedOut(folder.replace(/[\\/]$/, "") + sep + name);
          setRedOverwrite(false);
        }}
        title="Choose where to save the redacted copy"
      />
    </PageShell>
  );
}
