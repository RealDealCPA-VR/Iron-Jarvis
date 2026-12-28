"use client";

// The project's knowledge base. Every item here grounds every chat and task in
// the project (the daemon injects it into prompts). Two ways to add: paste a
// note (name + text) or upload a file (base64 → the daemon extracts its text).

import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  BookOpen,
  Check,
  FileText,
  Pencil,
  Plus,
  StickyNote,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { useApi } from "@/lib/useApi";
import { get, post, patch, del, ApiError } from "@/lib/api";
import { Card, Empty, ErrorNote, LoaderInline, SkeletonRows } from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { timeAgo } from "@/lib/format";
import { composerChipClass } from "@/lib/composerChips";

interface KnowledgeItem {
  id: string;
  name: string;
  kind: string; // "note" | "file"
  size: number;
  created_at: string;
}

/** GET …/knowledge/{id} — the full item (metadata + text) for the viewer. */
interface KnowledgeDetail extends KnowledgeItem {
  text: string;
}

const MAX_FILE_BYTES = 20 * 1024 * 1024; // 20 MB

function errText(err: unknown): string {
  return err instanceof ApiError ? err.message : String(err);
}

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

/** Whole KB in KB, rounded (min 1 for any non-empty item). */
function kb(bytes: number): number {
  return Math.max(1, Math.round((bytes || 0) / 1024));
}

export function KnowledgePanel({
  projectId,
  bare = false,
}: {
  projectId: string;
  /** v1.329.0 (calm chat W4 F6): no card. The chat's project drawer shows it
   *  under its own "Knowledge" tab, so a second titled box would only repeat
   *  the tab; the project page keeps the card. */
  bare?: boolean;
}) {
  const { data, loading, error, reload } = useApi<{
    knowledge: KnowledgeItem[];
    count: number;
  }>(`/projects/${encodeURIComponent(projectId)}/knowledge`);
  const items = data?.knowledge ?? [];
  const totalBytes = items.reduce((s, i) => s + (i.size || 0), 0);

  const [noteOpen, setNoteOpen] = useState(false);
  const [noteName, setNoteName] = useState("");
  const [noteText, setNoteText] = useState("");
  const [saving, setSaving] = useState(false);
  const [uploadBusy, setUploadBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  /* Viewer: the opened item's full text + an inline rename field. */
  const [viewing, setViewing] = useState<KnowledgeDetail | null>(null);
  const [viewLoading, setViewLoading] = useState(false);
  const [viewErr, setViewErr] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState<string | null>(null);
  const [renaming, setRenaming] = useState(false);

  const mountedRef = useRef(true);
  const projectIdRef = useRef(projectId);
  projectIdRef.current = projectId;
  const viewingRef = useRef<KnowledgeDetail | null>(null);
  viewingRef.current = viewing;
  const openSeqRef = useRef(0);
  const savingRef = useRef(false);
  const renamingRef = useRef(false);
  const uploadBusyRef = useRef(false);
  const removingRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const [shownFor, setShownFor] = useState(projectId);
  if (shownFor !== projectId) {
    setShownFor(projectId);
    viewingRef.current = null;
    setViewing(null);
    setViewLoading(false);
    setViewErr(null);
    setRenameDraft(null);
    setRenaming(false);
    setPendingDelete(null);
    setDeletingId(null);
    setNoteOpen(false);
    setNoteName("");
    setNoteText("");
    setSaving(false);
    setUploadBusy(false);
    setErr(null);
    openSeqRef.current += 1;
    savingRef.current = false;
    renamingRef.current = false;
    uploadBusyRef.current = false;
    removingRef.current.clear();
  }

  const base = `/projects/${encodeURIComponent(projectId)}/knowledge`;

  async function openItem(id: string) {
    const targetProject = projectId;
    const seq = ++openSeqRef.current;
    setViewErr(null);
    setRenameDraft(null);
    setViewLoading(true);
    try {
      const detail = await get<KnowledgeDetail>(`${base}/${encodeURIComponent(id)}`);
      if (!mountedRef.current || projectIdRef.current !== targetProject || seq !== openSeqRef.current) return;
      setViewing(detail);
    } catch (e) {
      if (!mountedRef.current || projectIdRef.current !== targetProject || seq !== openSeqRef.current) return;
      setViewing(null);
      setErr(errText(e));
    } finally {
      if (mountedRef.current && seq === openSeqRef.current) setViewLoading(false);
    }
  }

  async function saveRename() {
    if (renamingRef.current || renaming || !viewing || renameDraft === null) return;
    const name = renameDraft.trim();
    if (!name || name === viewing.name) {
      setRenameDraft(null);
      return;
    }
    const targetProject = projectId;
    const targetId = viewing.id;
    renamingRef.current = true;
    setRenaming(true);
    setViewErr(null);
    try {
      await patch(`${base}/${encodeURIComponent(targetId)}`, { name });
      if (!mountedRef.current || projectIdRef.current !== targetProject) return;
      setViewing((cur) => (cur && cur.id === targetId ? { ...cur, name } : cur));
      setRenameDraft(null);
      reload();
    } catch (e) {
      if (mountedRef.current && projectIdRef.current === targetProject) setViewErr(errText(e));
    } finally {
      if (projectIdRef.current === targetProject) {
        renamingRef.current = false;
        if (mountedRef.current) setRenaming(false);
      }
    }
  }

  async function addNote() {
    if (savingRef.current || saving || !noteText.trim()) return;
    const targetProject = projectId;
    savingRef.current = true;
    setSaving(true);
    setErr(null);
    try {
      await post(base, {
        ...(noteName.trim() ? { name: noteName.trim() } : {}),
        text: noteText.trim(),
      });
      if (!mountedRef.current || projectIdRef.current !== targetProject) return;
      setNoteName("");
      setNoteText("");
      setNoteOpen(false);
      reload();
    } catch (e) {
      if (mountedRef.current && projectIdRef.current === targetProject) setErr(errText(e));
    } finally {
      if (projectIdRef.current === targetProject) {
        savingRef.current = false;
        if (mountedRef.current) setSaving(false);
      }
    }
  }

  async function addFiles(files: File[]) {
    if (uploadBusyRef.current || !files.length) return;
    const targetProject = projectId;
    uploadBusyRef.current = true;
    setUploadBusy(true);
    setErr(null);
    // One file failing (too large, unreadable, no extractable text) must NOT
    // abort the rest — collect per-file errors and keep going.
    let added = false;
    const failures: string[] = [];
    for (const f of files) {
      if (f.size > MAX_FILE_BYTES) {
        failures.push(`${f.name}: too large (max 20 MB)`);
        continue;
      }
      try {
        const content_b64 = await readAsBase64(f);
        await post(base, { filename: f.name, content_b64 });
        added = true;
      } catch (e) {
        failures.push(`${f.name}: ${errText(e)}`);
      }
    }
    if (projectIdRef.current !== targetProject) return;
    uploadBusyRef.current = false;
    if (!mountedRef.current) return;
    if (added) reload();
    setErr(failures.length ? failures.join(" · ") : null);
    setUploadBusy(false);
  }

  function onPickFiles(e: React.ChangeEvent<HTMLInputElement>) {
    const files = e.target.files ? Array.from(e.target.files) : [];
    e.target.value = "";
    if (files.length) void addFiles(files);
  }

  async function remove(id: string) {
    if (removingRef.current.has(id)) return;
    const targetProject = projectId;
    removingRef.current.add(id);
    setDeletingId(id);
    setErr(null);
    try {
      await del(`${base}/${encodeURIComponent(id)}`);
      if (!mountedRef.current || projectIdRef.current !== targetProject) return;
      if (viewingRef.current && viewingRef.current.id === id) {
        viewingRef.current = null;
        setViewing(null);
        setRenameDraft(null);
        setViewErr(null);
      }
      reload();
    } catch (e) {
      if (mountedRef.current && projectIdRef.current === targetProject) setErr(errText(e));
    } finally {
      if (projectIdRef.current === targetProject) {
        removingRef.current.delete(id);
        if (mountedRef.current) {
          setDeletingId((cur) => (cur === id ? null : cur));
          setPendingDelete((cur) => (cur === id ? null : cur));
        }
      }
    }
  }

  const countLine = (
    <span className="text-[11px] text-zinc-500">
      {items.length} item{items.length === 1 ? "" : "s"}
      {totalBytes > 0 ? ` · ${kb(totalBytes)} KB` : ""}
    </span>
  );
  // A plain function, never a component defined in render (that would be a
  // new type each render and remount the open note form on every keystroke).
  const frame = (children: ReactNode) =>
    bare ? (
      <div data-testid="knowledge-panel" data-bare="true">
        {children}
      </div>
    ) : (
      <Card title="Knowledge" icon={<BookOpen size={15} />} right={countLine}>
        {children}
      </Card>
    );

  return frame(
    <>
      {bare ? (
        <div className="mb-3 flex items-baseline gap-2">
          <p className="min-w-0 flex-1 text-[12px] text-zinc-500">
            Knowledge grounds every chat and task in this project.
          </p>
          {countLine}
        </div>
      ) : (
        <p className="mb-3 text-[12px] text-zinc-500">
          Knowledge grounds every chat and task in this project.
        </p>
      )}

      <div className={`mb-3 flex flex-wrap ${bare ? "-ml-2 gap-0.5" : "gap-2"}`}>
        <button
          type="button"
          onClick={() => setNoteOpen((o) => !o)}
          className={bare ? composerChipClass() : "btn-ghost !px-2.5 !py-1 text-xs"}
        >
          <Plus size={13} /> Paste a note
        </button>
        <button
          type="button"
          onClick={() => fileRef.current?.click()}
          disabled={uploadBusy}
          className={bare ? composerChipClass() : "btn-ghost !px-2.5 !py-1 text-xs"}
        >
          {uploadBusy ? (
            <LoaderInline label="Uploading…" />
          ) : (
            <>
              <Upload size={13} /> Add file
            </>
          )}
        </button>
        <input ref={fileRef} type="file" multiple className="hidden" onChange={onPickFiles} />
      </div>

      {noteOpen && (
        <div className="mb-3 space-y-2 rounded-lg border hairline bg-white/[0.02] p-3">
          <input
            value={noteName}
            onChange={(e) => setNoteName(e.target.value)}
            placeholder="Note name (optional)"
            aria-label="Knowledge note name"
            className="field text-sm"
          />
          <textarea
            value={noteText}
            onChange={(e) => setNoteText(e.target.value)}
            rows={4}
            placeholder="Paste facts, context, or guidelines the AI should always know…"
            aria-label="Knowledge note text"
            className="field resize-y text-sm"
          />
          <div className="flex gap-2">
            <button
              type="button"
              onClick={addNote}
              disabled={saving || !noteText.trim()}
              className="btn-accent"
            >
              {saving ? <LoaderInline label="Saving…" /> : "Add note"}
            </button>
            <button
              type="button"
              onClick={() => {
                setNoteOpen(false);
                setNoteName("");
                setNoteText("");
              }}
              className="btn-ghost"
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {err && (
        <div className="mb-3">
          <ErrorNote>{err}</ErrorNote>
        </div>
      )}

      {viewLoading && !viewing && (
        <div className="mb-3">
          <LoaderInline label="Opening…" />
        </div>
      )}

      {viewing && (
        <div className="mb-3 space-y-2 rounded-lg border hairline bg-white/[0.02] p-3">
          <div className="flex items-start gap-2">
            <span className="mt-0.5 shrink-0 text-zinc-500">
              {viewing.kind === "note" ? <StickyNote size={14} /> : <FileText size={14} />}
            </span>
            {renameDraft !== null ? (
              <input
                value={renameDraft}
                onChange={(e) => setRenameDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.nativeEvent.isComposing) {
                    e.preventDefault();
                    void saveRename();
                  }
                  if (e.key === "Escape") setRenameDraft(null);
                }}
                autoFocus
                aria-label="Rename knowledge item"
                className="field min-w-0 flex-1 text-sm"
              />
            ) : (
              <div className="min-w-0 flex-1 truncate text-sm font-medium text-zinc-200">
                {viewing.name}
              </div>
            )}
            {renameDraft !== null ? (
              <button
                type="button"
                onClick={() => void saveRename()}
                disabled={renaming}
                title="Save name"
                className="shrink-0 rounded p-1 text-accent-soft hover:text-accent"
              >
                {renaming ? <LoaderInline /> : <Check size={14} />}
              </button>
            ) : (
              <button
                type="button"
                onClick={() => setRenameDraft(viewing.name)}
                title="Rename"
                className="shrink-0 rounded p-1 text-zinc-500 hover:text-zinc-200"
              >
                <Pencil size={13} />
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                setViewing(null);
                setRenameDraft(null);
                setViewErr(null);
              }}
              title="Close"
              className="shrink-0 rounded p-1 text-zinc-500 hover:text-zinc-200"
            >
              <X size={14} />
            </button>
          </div>
          {viewErr && <ErrorNote>{viewErr}</ErrorNote>}
          <div className="max-h-64 overflow-y-auto whitespace-pre-wrap rounded-md bg-black/20 p-2.5 text-xs text-zinc-300">
            {viewing.text}
          </div>
        </div>
      )}

      {loading && !data ? (
        <SkeletonRows rows={3} />
      ) : error && !data ? (
        <LoadFailedLine thing="Project knowledge" error={error} onRetry={reload} />
      ) : items.length === 0 ? (
        <Empty icon={<BookOpen size={22} />}>
          No knowledge yet. Paste a note or add a file to ground this project.
        </Empty>
      ) : (
        <ul className="space-y-1.5">
          {items.map((it) => (
            <li
              key={it.id}
              className={
                bare
                  ? "group -mx-2 flex items-center gap-2 rounded-lg px-2 py-1.5 transition-colors hover:bg-white/[0.03]"
                  : "group flex items-center gap-2 rounded-lg border border-white/[0.05] bg-white/[0.02] px-3 py-2"
              }
            >
              <span className="shrink-0 text-zinc-500">
                {it.kind === "note" ? <StickyNote size={14} /> : <FileText size={14} />}
              </span>
              <button
                type="button"
                onClick={() => void openItem(it.id)}
                title="View item"
                className="min-w-0 flex-1 text-left"
              >
                <div className="truncate text-xs text-zinc-200 hover:text-accent-soft">
                  {it.name}
                </div>
                <div className="text-[10px] text-zinc-600">
                  {kb(it.size)} KB · {timeAgo(it.created_at)}
                </div>
              </button>
              {pendingDelete === it.id ? (
                <span className="flex shrink-0 items-center gap-1">
                  <button
                    type="button"
                    onClick={() => void remove(it.id)}
                    disabled={deletingId === it.id}
                    className="rounded p-1 text-tone-danger disabled:opacity-50"
                    title="Confirm delete"
                  >
                    <Check size={13} />
                  </button>
                  <button
                    type="button"
                    onClick={() => setPendingDelete(null)}
                    className="rounded p-1 text-zinc-500"
                    title="Cancel"
                  >
                    <X size={13} />
                  </button>
                </span>
              ) : (
                <button
                  type="button"
                  onClick={() => setPendingDelete(it.id)}
                  className="shrink-0 rounded p-1 text-zinc-600 opacity-0 transition-opacity hover:text-tone-danger group-hover:opacity-100 [@media(hover:none)]:opacity-100 focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
                  title="Remove"
                >
                  <Trash2 size={13} />
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </>,
  );
}
