"use client";

// Long-term scope of the unified /memory surface: the durable knowledge base
// (built-in brain folder + your own sources) agents search on demand. Moved
// verbatim from the old app/ltm/page.tsx body, with storage-clarity tweaks:
// the markdown kind is presented as "Local folder / Obsidian vault", and the
// Notion kind takes its integration token inline (stored in the vault).

import { useEffect, useRef, useState } from "react";
import {
  Database,
  Search,
  NotebookPen,
  FileText,
  Plus,
  FolderPlus,
  FolderOpen,
  Layers,
  X,
  Upload,
  Cloud,
  Globe,
  ChevronDown,
  ChevronRight,
  Info,
  Server,
  Boxes,
} from "lucide-react";
import { get, post, del, ApiError } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { useFocusRef } from "@/lib/useFocusRef";
import type { LtmResult, LtmSource } from "@/lib/types";
import { BASE_CATALOG, EFFORT_TONE } from "./baseCatalog";
import { ImportFromAI } from "./ImportFromAI";
import { McpBaseRoles } from "./McpBaseRoles";
import { memoryBaseKindWords, memoryServerWhere } from "@/lib/memoryBaseKinds";

/** Catalogue icon name -> component (the catalogue stays free of JSX imports). */
const BASE_ICON = {
  FolderOpen,
  NotebookPen,
  Cloud,
  Server,
  Boxes,
  Globe,
} as const;
import {
  Card,
  Badge,
  OfflineHint,
  Empty,
  ErrorNote,
  SuccessNote,
  WarnNote,
  LoaderInline,
  ConfirmButton,
  type Tone,
} from "@/components/ui";
import { Reveal } from "@/components/motion";
import { VoiceInput, appendDictation } from "@/components/VoiceInput";
import { DirectoryTree } from "@/components/terminal/DirectoryTree";
import { PageGrid } from "@/components/PageGrid";
import { Modal } from "@/components/Modal";

const DEFAULT_SOURCES = ["brain", "obsidian", "notion"];

const SOURCE_TONE: Record<string, Tone> = {
  brain: "cyan",
  obsidian: "violet",
  notion: "slate",
  ssh: "violet",
};

type Kind =
  | "markdown"
  | "notion"
  | "ssh"
  | "google_drive"
  | "onedrive"
  | "dropbox"
  | "http_rag"
  | "mcp";

/** What a pasted MCP config resolves to. Accepts a Claude-Desktop-style
 *  mcpServers block (or a single-server fragment), an mcp-remote command
 *  (flattened to its direct HTTP url + Authorization token), or a bare URL. */
interface ParsedMcp {
  name?: string;
  url?: string;
  token?: string;
  headers?: Record<string, string>;
  command?: string;
  args?: string[];
  env?: Record<string, string>;
  error?: string;
}

/** Extract the first {...} object after `"name": {` via brace matching. */
function firstServerFragment(raw: string): { name?: string; json?: string } {
  const m = /"([\w.-]+)"\s*:\s*\{/.exec(raw);
  if (!m) return {};
  const start = raw.indexOf("{", m.index + m[0].length - 1);
  let depth = 0;
  let inStr = false;
  for (let i = start; i < raw.length; i++) {
    const ch = raw[i];
    if (inStr) {
      if (ch === "\\") i++;
      else if (ch === '"') inStr = false;
    } else if (ch === '"') inStr = true;
    else if (ch === "{") depth++;
    else if (ch === "}") {
      depth--;
      if (depth === 0) return { name: m[1], json: raw.slice(start, i + 1) };
    }
  }
  return {};
}

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return Boolean(v && typeof v === "object" && !Array.isArray(v));
}

export function parseMcpPaste(raw: string): ParsedMcp {
  const text = raw.trim();
  if (!text) return {};
  // Bare URL — the simplest paste.
  if (/^https?:\/\/\S+$/i.test(text)) return { url: text };
  let entry: Record<string, unknown> | null = null;
  let name: string | undefined;
  try {
    const parsed: unknown = JSON.parse(text);
    if (isPlainObject(parsed)) {
      const servers = isPlainObject(parsed.mcpServers) ? parsed.mcpServers : parsed;
      if (typeof servers.command === "string" || typeof servers.url === "string") {
        entry = servers; // a single server object was pasted
      } else {
        const key = Object.keys(servers)[0];
        if (key && isPlainObject(servers[key])) {
          name = key;
          entry = servers[key] as Record<string, unknown>;
        }
      }
    }
  } catch {
    // Tolerate a fragment like `}, "hermes-brain": { ... }` — find the first
    // named object and brace-match it out.
    const frag = firstServerFragment(text);
    if (frag.json) {
      try {
        const parsedFrag: unknown = JSON.parse(frag.json);
        if (isPlainObject(parsedFrag)) {
          entry = parsedFrag;
          name = frag.name;
        }
      } catch {
        return { error: "Couldn't read that setup block. Paste the full { … } block for one memory app." };
      }
    }
  }
  if (!entry) return { error: "No memory app found in the paste." };
  const out: ParsedMcp = { name };
  const args = Array.isArray(entry.args) ? entry.args.map(String) : [];
  const headers: Record<string, string> = {};
  if (isPlainObject(entry.headers)) {
    for (const [hk, hv] of Object.entries(entry.headers)) {
      if (typeof hv === "string") headers[hk] = hv;
      else if (typeof hv === "number" || typeof hv === "boolean") headers[hk] = String(hv);
    }
  }
  // mcp-remote is a stdio→HTTP bridge: flatten to the DIRECT HTTP connection
  // (no npx/node needed — the daemon speaks streamable HTTP itself).
  if (args.some((a) => a.includes("mcp-remote")) || typeof entry.url === "string") {
    out.url =
      (typeof entry.url === "string" && entry.url) ||
      args.find((a) => /^https?:\/\//i.test(a));
    for (let i = 0; i < args.length; i++) {
      if (args[i] === "--header" && args[i + 1]) {
        const h = args[i + 1];
        const colon = h.indexOf(":");
        if (colon > 0) headers[h.slice(0, colon).trim()] = h.slice(colon + 1).trim();
      }
    }
  } else if (typeof entry.command === "string") {
    out.command = entry.command;
    out.args = args;
    if (isPlainObject(entry.env)) {
      const env: Record<string, string> = {};
      for (const [ek, ev] of Object.entries(entry.env)) {
        if (typeof ev === "string") env[ek] = ev;
        else if (typeof ev === "number" || typeof ev === "boolean") env[ek] = String(ev);
      }
      if (Object.keys(env).length) out.env = env;
    }
    // A `cmd /c npx …` wrapper is noise the daemon doesn't need on Windows —
    // keep as-is; StdioTransport runs it verbatim.
  }
  // Pull a Bearer token OUT of the headers into the vault-bound field.
  const rawAuth = headers["Authorization"] ?? headers["authorization"];
  if (typeof rawAuth === "string") {
    const mtok = /^Bearer\s+(.+)$/i.exec(rawAuth.trim());
    if (mtok) {
      out.token = mtok[1];
      delete headers["Authorization"];
      delete headers["authorization"];
    }
  }
  if (Object.keys(headers).length) out.headers = headers;
  if (!out.url && !out.command)
    return { error: "That setup block has neither a web address nor a command." };
  return out;
}

// The three OAuth-backed cloud drives resolve their token from the Connections
// registry, so the add-source form only needs a folder scope for them.
const DRIVE_KINDS: Kind[] = ["google_drive", "onedrive", "dropbox"];
const DRIVE_LABEL: Record<string, string> = {
  google_drive: "Google Drive (memory)",
  onedrive: "OneDrive (memory)",
  dropbox: "Dropbox (memory)",
};

function sourceTone(kind: string): Tone {
  if (kind === "notion") return "slate";
  if (kind === "ssh") return "violet";
  if (kind === "http_rag") return "amber";
  if (DRIVE_KINDS.includes(kind as Kind)) return "violet";
  return "cyan";
}

export function LongTerm() {
  // Deep-link target: /memory?focus=add-base lands on the "Add a memory base"
  // card. Rides the column wrapper that already encloses it — no new node.
  const addBaseFocusRef = useFocusRef<HTMLDivElement>("add-base");

  const {
    data: sourcesData,
    error: sourcesError,
    reload: reloadSources,
  } = useApi<{
    sources: LtmSource[];
    active: string[];
    bases?: { name: string; tools_set_up?: unknown }[];
  }>("/ltm/sources");
  const customSources = Array.isArray(sourcesData?.sources) ? sourcesData.sources : [];
  // v1.408.0 review: an MCP base's "Tools set up" badge is the listing's own
  // word (no live tool listing per row per visit); undefined = not said.
  const toolsSetUp = (base: string): boolean | undefined => {
    const bases = Array.isArray(sourcesData?.bases) ? sourcesData.bases : [];
    const v = bases.find((b) => b?.name === base)?.tools_set_up;
    return typeof v === "boolean" ? v : undefined;
  };
  // The active source names power the filter/append dropdowns; fall back to the
  // built-in defaults when the daemon is unreachable.
  const sourceOptions =
    Array.isArray(sourcesData?.active) && sourcesData.active.length
      ? sourcesData.active
      : DEFAULT_SOURCES;

  const [q, setQ] = useState("");
  const [source, setSource] = useState("");
  const [k, setK] = useState(5);
  const [results, setResults] = useState<LtmResult[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [offline, setOffline] = useState(false);

  // Append form
  const [title, setTitle] = useState("");
  const [content, setContent] = useState("");
  const [appendSource, setAppendSource] = useState("brain");
  const [appendBusy, setAppendBusy] = useState(false);
  const [appendError, setAppendError] = useState<string | null>(null);
  const [appendOk, setAppendOk] = useState<string | null>(null);

  // Add-source panel
  const [srcName, setSrcName] = useState("");
  const [srcKind, setSrcKind] = useState<Kind>("markdown");
  const [srcPath, setSrcPath] = useState("");
  const [srcDb, setSrcDb] = useState("");
  // Notion: the integration token pasted inline (write-only -> vault) and, as an
  // advanced escape hatch, the name of an already-stored vault secret.
  const [srcNotionToken, setSrcNotionToken] = useState("");
  const [srcTokenSecret, setSrcTokenSecret] = useState("");
  const [notionAdvanced, setNotionAdvanced] = useState(false);
  // SSH (remote) source fields
  const [srcHost, setSrcHost] = useState("");
  const [srcPort, setSrcPort] = useState("22");
  const [srcUser, setSrcUser] = useState("");
  const [srcPassword, setSrcPassword] = useState("");
  // Offsite RAG (http_rag) fields
  const [srcEndpoint, setSrcEndpoint] = useState("");
  const [srcBearer, setSrcBearer] = useState(""); // write-only bearer token
  // MCP brain: the raw pasted config; parsed live for the preview + submit.
  const [mcpPaste, setMcpPaste] = useState("");
  const mcpParsed = parseMcpPaste(mcpPaste);

  // Browse memories: enumerable items from ONE source (MCP list tool /
  // markdown vault files); search-only sources return an honest note.
  const [browseSource, setBrowseSource] = useState("");
  const [browseItems, setBrowseItems] = useState<
    { title: string; snippet: string; ref: string }[]
  >([]);
  const [browseNote, setBrowseNote] = useState("");
  const [browseBusy, setBrowseBusy] = useState(false);
  const browseSeqRef = useRef(0);
  const searchSeqRef = useRef(0);
  const appendRef = useRef(false);
  const srcRef = useRef(false);
  const ingestRef = useRef(false);
  const removingSetRef = useRef<Set<string>>(new Set());
  const [removingNames, setRemovingNames] = useState<Set<string>>(() => new Set());
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      browseSeqRef.current += 1;
      searchSeqRef.current += 1;
      appendRef.current = false;
      srcRef.current = false;
      ingestRef.current = false;
      removingSetRef.current.clear();
    };
  }, []);

  async function loadBrowse(src?: string) {
    const name = (src ?? browseSource).trim();
    if (!name) return;
    const seq = ++browseSeqRef.current;
    setBrowseBusy(true);
    setBrowseNote("");
    try {
      const d = await get<{
        items: { title: string; snippet: string; ref: string }[];
        note?: string;
      }>(`/ltm/browse?source=${encodeURIComponent(name)}&limit=30`);
      if (!mountedRef.current || seq !== browseSeqRef.current) return;
      setBrowseItems(Array.isArray(d?.items) ? d.items : []);
      setBrowseNote(typeof d?.note === "string" ? d.note : "");
    } catch (e) {
      if (!mountedRef.current || seq !== browseSeqRef.current) return;
      setBrowseItems([]);
      setBrowseNote(e instanceof ApiError ? e.message : String(e));
    } finally {
      if (mountedRef.current && seq === browseSeqRef.current) setBrowseBusy(false);
    }
  }

  // Seed the browse source once the active list arrives; the effect below loads it once.
  useEffect(() => {
    const active = sourcesData?.active ?? [];
    if (!browseSource && active.length > 0) {
      setBrowseSource(active[0]);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sourcesData?.active]);
  useEffect(() => {
    if (browseSource) void loadBrowse(browseSource);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [browseSource]);
  const [ragAdvanced, setRagAdvanced] = useState(false);
  const [ragQueryField, setRagQueryField] = useState("query");
  const [ragTopKField, setRagTopKField] = useState("k");
  const [ragResultsPath, setRagResultsPath] = useState("");
  const [ragTitleField, setRagTitleField] = useState("");
  const [ragTextField, setRagTextField] = useState("");
  const [ragRefField, setRagRefField] = useState("");
  const [ragAuthScheme, setRagAuthScheme] = useState(""); // "" = auto
  const [ragAuthHeader, setRagAuthHeader] = useState("");
  const [srcBusy, setSrcBusy] = useState(false);
  const [srcError, setSrcError] = useState<string | null>(null);
  const [srcOk, setSrcOk] = useState<string | null>(null);
  // Wave C (item 28): false = the daemon read the new base back and it did
  // not answer (the note takes the warn tone); true = answering or not checked.
  const [srcAnswering, setSrcAnswering] = useState<boolean>(true);

  // Ingest-document upload
  const fileRef = useRef<HTMLInputElement>(null);
  const [ingestBusy, setIngestBusy] = useState(false);
  const [ingestError, setIngestError] = useState<string | null>(null);
  const [ingestOk, setIngestOk] = useState<string | null>(null);

  // Folder browser (for the markdown-source path). `browsePick` tracks the
  // directory highlighted in the tree before the user confirms it.
  const [browseOpen, setBrowseOpen] = useState(false);
  const [browsePick, setBrowsePick] = useState<string | null>(null);

  function openBrowse() {
    setBrowsePick(srcPath.trim() || null);
    setBrowseOpen(true);
  }

  function useFolder(path: string) {
    if (path) setSrcPath(path);
    setBrowseOpen(false);
  }

  async function search(e: React.FormEvent) {
    e.preventDefault();
    if (!q.trim()) return;
    const seq = ++searchSeqRef.current;
    setBusy(true);
    setError(null);
    setOffline(false);
    try {
      const params = new URLSearchParams({ q: q.trim(), k: String(k) });
      if (source) params.set("source", source);
      const data = await get<{ results: LtmResult[] }>(`/ltm/search?${params.toString()}`);
      if (!mountedRef.current || seq !== searchSeqRef.current) return;
      setResults(Array.isArray(data?.results) ? data.results : []);
    } catch (err) {
      if (!mountedRef.current || seq !== searchSeqRef.current) return;
      if (err instanceof ApiError && err.status === 0) setOffline(true);
      else setError(err instanceof ApiError ? err.message : String(err));
      setResults(null);
    } finally {
      if (mountedRef.current && seq === searchSeqRef.current) setBusy(false);
    }
  }

  async function append(e: React.FormEvent) {
    e.preventDefault();
    if (!title.trim() || !content.trim() || appendRef.current) return;
    appendRef.current = true;
    setAppendBusy(true);
    setAppendError(null);
    setAppendOk(null);
    try {
      const res = await post<{ ref: string; source: string }>("/ltm/append", {
        title: title.trim(),
        content: content.trim(),
        source: appendSource,
      });
      if (!mountedRef.current) return;
      setAppendOk(`Saved to ${res.source} → ${res.ref}`);
      setTitle("");
      setContent("");
    } catch (err) {
      if (!mountedRef.current) return;
      setAppendError(err instanceof ApiError ? err.message : String(err));
    } finally {
      appendRef.current = false;
      if (mountedRef.current) setAppendBusy(false);
    }
  }

  async function addSource(e: React.FormEvent) {
    e.preventDefault();
    if (!srcName.trim() || srcRef.current) return;
    if (srcKind === "markdown" && !srcPath.trim()) {
      setSrcError("A local-folder memory base needs a folder path.");
      return;
    }
    if (srcKind === "notion" && !srcDb.trim()) {
      setSrcError("A Notion memory base needs a database id.");
      return;
    }
    if (srcKind === "ssh" && (!srcHost.trim() || !srcPath.trim())) {
      setSrcError("An SSH memory base needs a host and a remote folder path.");
      return;
    }
    if (srcKind === "http_rag" && !srcEndpoint.trim()) {
      setSrcError("An offsite RAG memory base needs an endpoint URL.");
      return;
    }
    if (srcKind === "mcp" && !mcpParsed.url && !mcpParsed.command) {
      setSrcError(
        mcpParsed.error ?? "Paste the memory app's setup block (or its web address) first.",
      );
      return;
    }
    srcRef.current = true;
    setSrcBusy(true);
    setSrcError(null);
    setSrcOk(null);
    try {
      // Build only the fields relevant to the chosen kind.
      const isDrive = DRIVE_KINDS.includes(srcKind);
      const body: Record<string, unknown> = {
        name: srcName.trim(),
        kind: srcKind,
      };
      if (srcKind === "markdown" || srcKind === "ssh") body.path = srcPath.trim();
      if (srcKind === "notion") {
        body.database_id = srcDb.trim();
        // The pasted token lands in the encrypted vault server-side; only its
        // generated secret NAME persists on the record (same as ssh/http_rag).
        if (srcNotionToken.trim()) body.token = srcNotionToken.trim();
        // Advanced: reuse an already-stored vault secret by name instead.
        if (srcTokenSecret.trim()) body.token_secret = srcTokenSecret.trim();
      }
      if (srcKind === "ssh") {
        body.host = srcHost.trim();
        body.port = Number(srcPort) || 22;
        body.username = srcUser.trim();
        body.password = srcPassword;
      }
      if (isDrive) {
        // A folder id/path to scope the index to; blank = whole drive. The token
        // is resolved from the Connections registry, not sent here.
        body.path = srcPath.trim();
      }
      if (srcKind === "http_rag") {
        body.endpoint_url = srcEndpoint.trim();
        if (srcBearer.trim()) body.token = srcBearer.trim();
        // Only send non-empty config fields.
        const cfg: Record<string, string> = {};
        if (ragQueryField.trim()) cfg.query_field = ragQueryField.trim();
        if (ragTopKField.trim()) cfg.top_k_field = ragTopKField.trim();
        if (ragResultsPath.trim()) cfg.results_path = ragResultsPath.trim();
        if (ragTitleField.trim()) cfg.title_field = ragTitleField.trim();
        if (ragTextField.trim()) cfg.text_field = ragTextField.trim();
        if (ragRefField.trim()) cfg.ref_field = ragRefField.trim();
        if (ragAuthScheme.trim()) cfg.auth_scheme = ragAuthScheme.trim();
        if (ragAuthHeader.trim()) cfg.auth_header = ragAuthHeader.trim();
        if (Object.keys(cfg).length) body.config = cfg;
      }
      if (srcKind === "mcp") {
        // The token goes to the encrypted vault server-side; everything else
        // (headers/command/args) rides config on the record.
        if (mcpParsed.url) body.endpoint_url = mcpParsed.url;
        if (mcpParsed.token) body.token = mcpParsed.token;
        const cfg: Record<string, unknown> = {};
        if (mcpParsed.headers && Object.keys(mcpParsed.headers).length)
          cfg.headers = mcpParsed.headers;
        if (mcpParsed.command) {
          cfg.command = mcpParsed.command;
          cfg.args = mcpParsed.args ?? [];
          if (mcpParsed.env) cfg.env = mcpParsed.env;
        }
        if (Object.keys(cfg).length) body.config = cfg;
      }
      // Wave C (item 28): the daemon READS THE BASE BACK and says so in
      // its own words — "Added and answering." or why not — the same words
      // chat's memory_base_add gives (routes/knowledge.read_back). An older
      // daemon sends no words: the add alone is said.
      const added = await post<{ name?: string; kind?: string; answering?: boolean | null; words?: string }>(
        "/ltm/sources",
        body,
      );
      if (!mountedRef.current) return;
      const words = typeof added?.words === "string" && added.words.trim() ? added.words.trim() : "";
      setSrcOk(words ? `${srcName.trim()}: ${words}` : `Memory base "${srcName.trim()}" added.`);
      setSrcAnswering(added?.answering === false ? false : true);
      setSrcName("");
      setSrcPath("");
      setSrcDb("");
      setSrcNotionToken("");
      setSrcTokenSecret("");
      setNotionAdvanced(false);
      setSrcHost("");
      setSrcPort("22");
      setSrcUser("");
      setSrcPassword("");
      setSrcEndpoint("");
      setSrcBearer("");
      setRagAdvanced(false);
      setRagQueryField("query");
      setRagTopKField("k");
      setRagResultsPath("");
      setRagTitleField("");
      setRagTextField("");
      setRagRefField("");
      setRagAuthScheme("");
      setRagAuthHeader("");
      setSrcKind("markdown");
      reloadSources();
    } catch (err) {
      if (!mountedRef.current) return;
      setSrcError(err instanceof ApiError ? err.message : String(err));
    } finally {
      srcRef.current = false;
      if (mountedRef.current) setSrcBusy(false);
    }
  }

  async function ingestFile(file: File) {
    if (ingestRef.current) return;
    ingestRef.current = true;
    setIngestBusy(true);
    setIngestError(null);
    setIngestOk(null);
    try {
      const content_b64 = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onerror = () => reject(new Error("Could not read the file."));
        reader.onload = () => {
          const res = String(reader.result || "");
          // Strip the "data:<mime>;base64," prefix from the data URL.
          const comma = res.indexOf(",");
          resolve(comma >= 0 ? res.slice(comma + 1) : res);
        };
        reader.readAsDataURL(file);
      });
      if (!mountedRef.current) return;
      const res = await post<{ ref: string; source: string; title: string; chars: number }>(
        "/ltm/ingest-document",
        { filename: file.name, content_b64 },
      );
      if (!mountedRef.current) return;
      const chars =
        typeof res?.chars === "number" && Number.isFinite(res.chars)
          ? res.chars
          : Number(res?.chars ?? 0) || 0;
      const titleText = typeof res?.title === "string" && res.title ? res.title : file.name;
      setIngestOk(`Added "${titleText}" to memory (${chars.toLocaleString()} chars)`);
      reloadSources();
    } catch (err) {
      if (!mountedRef.current) return;
      setIngestError(err instanceof ApiError ? err.message : String(err));
    } finally {
      ingestRef.current = false;
      if (mountedRef.current) setIngestBusy(false);
    }
  }

  function onPickFile(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    // Reset the input so re-picking the same file fires onChange again.
    e.target.value = "";
    if (file) void ingestFile(file);
  }

  async function removeSource(nm: string) {
    if (removingSetRef.current.has(nm)) return;
    removingSetRef.current.add(nm);
    setRemovingNames(new Set(removingSetRef.current));
    setSrcError(null);
    try {
      await del(`/ltm/sources/${encodeURIComponent(nm)}`);
      if (!mountedRef.current) return;
      reloadSources();
    } catch (err) {
      if (!mountedRef.current) return;
      setSrcError(err instanceof ApiError ? err.message : String(err));
    } finally {
      removingSetRef.current.delete(nm);
      if (mountedRef.current) setRemovingNames(new Set(removingSetRef.current));
    }
  }

  return (
    <>
      {offline && (
        <Reveal>
          <OfflineHint />
        </Reveal>
      )}

      <Reveal>
        {/* v1.316.0: titled like Working's box — Recall, above, is the one
            search across everything; this strip searches the long-term bases
            only, and now says so instead of being an unlabelled third box. */}
        <Card
          title="Search only this tab"
          right={
            <span className="text-[11px] font-normal text-zinc-500">
              Recall, above, searches everything
            </span>
          }
        >
          <form onSubmit={search} className="flex flex-wrap items-end gap-3">
            <div className="min-w-[240px] flex-1">
              <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                Query
              </label>
              {/* v1.313.0: `isolate` + `z-[1]` keep the icon above the .field blur. */}
              <div className="relative isolate">
                <Search
                  size={15}
                  className="pointer-events-none absolute left-3 top-1/2 z-[1] -translate-y-1/2 text-zinc-600"
                />
                <input
                  value={q}
                  onChange={(e) => setQ(e.target.value)}
                  placeholder="Search long-term memory… or dictate"
                  className="field pl-9 pr-12"
                />
                <div className="absolute right-1.5 top-1/2 -translate-y-1/2">
                  <VoiceInput
                    size="sm"
                    onTranscript={(chunk) => setQ((p) => appendDictation(p, chunk))}
                  />
                </div>
              </div>
            </div>
            <div className="w-40">
              <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                Base
              </label>
              <select aria-label="Base" value={source} onChange={(e) => setSource(e.target.value)} className="field">
                <option value="">All</option>
                {sourceOptions.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </div>
            <div className="w-20">
              <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                Results
              </label>
              <input
                type="number"
                min={1}
                max={50}
                value={k}
                onChange={(e) => setK(Number(e.target.value) || 5)}
                aria-label="How many results to show"
                title="How many results to show"
                className="field"
              />
            </div>
            <button type="submit" disabled={busy || !q.trim()} className="btn-accent">
              {busy ? <LoaderInline label="Searching…" /> : "Search"}
            </button>
          </form>
          {error && (
            <div className="mt-3">
              <ErrorNote>{error}</ErrorNote>
            </div>
          )}
        </Card>
      </Reveal>

      <Reveal>
        <Card title="Browse memories" icon={<Database size={15} />}>
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="Browse base"
              value={browseSource}
              onChange={(e) => setBrowseSource(e.target.value)}
              className="field w-auto py-1.5 text-[13px]"
            >
              {(sourcesData?.active ?? []).map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
            <button
              type="button"
              onClick={() => void loadBrowse()}
              disabled={browseBusy || !browseSource}
              className="btn-ghost py-1.5 text-[13px]"
            >
              {browseBusy ? <LoaderInline label="Loading…" /> : "Refresh"}
            </button>
          </div>
          {browseNote && (
            <p className="mt-2 text-[12px] leading-relaxed text-zinc-500">
              {browseNote}
            </p>
          )}
          {browseItems.length > 0 && (
            <div className="mt-3 space-y-1.5">
              {browseItems.map((it, i) => (
                <div
                  key={`${it.ref}-${i}`}
                  className="rounded-xl border border-white/[0.06] bg-white/[0.02] px-3 py-2"
                >
                  <div className="text-[13px] font-medium text-zinc-200">
                    {it.title}
                  </div>
                  {it.snippet && (
                    <p className="mt-0.5 line-clamp-2 text-[11.5px] leading-relaxed text-zinc-500">
                      {it.snippet}
                    </p>
                  )}
                </div>
              ))}
            </div>
          )}
          {!browseBusy && !browseNote && browseItems.length === 0 && (
            <p className="mt-2 text-[12px] text-zinc-600">
              Nothing here yet. Memories appear as they&apos;re appended.
            </p>
          )}
        </Card>
      </Reveal>

      <Reveal>
        <Card title="Ingest document" icon={<Upload size={15} />}>
          <div className="flex flex-wrap items-center gap-4">
            <input
              ref={fileRef}
              type="file"
              accept=".pdf,.docx,.pptx,.xlsx,.html,.txt,.md"
              onChange={onPickFile}
              className="hidden"
            />
            <p className="min-w-[240px] flex-1 text-sm text-zinc-400">
              Converts PDFs / office docs (Word, PowerPoint, Excel, HTML) to
              Markdown and stores them as searchable memory.
            </p>
            <button
              type="button"
              onClick={() => fileRef.current?.click()}
              disabled={ingestBusy}
              className="btn-accent shrink-0"
            >
              {ingestBusy ? (
                <LoaderInline label="Ingesting…" />
              ) : (
                <>
                  <Upload size={14} /> Choose a document
                </>
              )}
            </button>
          </div>
          {ingestOk && (
            <div className="mt-3">
              <SuccessNote>{ingestOk}</SuccessNote>
            </div>
          )}
          {ingestError && (
            <div className="mt-3">
              <ErrorNote>{ingestError}</ErrorNote>
            </div>
          )}
        </Card>
      </Reveal>

      <Reveal>
        <ImportFromAI onImported={reloadSources} />
      </Reveal>

      <Reveal>
        <PageGrid cols={3}>
          <div className="lg:col-span-2">
            <Card title={`Results${results ? ` · ${results.length}` : ""}`} icon={<Database size={15} />}>
              {results === null ? (
                <Empty icon={<Search size={22} />}>Run a search to see notes.</Empty>
              ) : results.length === 0 ? (
                <Empty>No matches.</Empty>
              ) : (
                <ul className="space-y-2.5">
                  {results.map((r, i) => (
                    <li
                      key={`${r.ref ?? r.title}/${i}`}
                      className="rounded-xl border border-white/[0.05] bg-white/[0.02] px-3.5 py-3"
                    >
                      <div className="flex items-center justify-between gap-3">
                        <span className="truncate text-sm font-semibold text-zinc-100">
                          {r.title}
                        </span>
                        <Badge value={r.source} tone={SOURCE_TONE[r.source] ?? "slate"} />
                      </div>
                      <p className="mt-1 text-sm text-zinc-400">{r.snippet}</p>
                      {r.ref && (
                        <div className="mt-1.5 font-mono text-[11px] text-zinc-600">{r.ref}</div>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </div>

          <div className="lg:col-span-1">
            <Card title="Append note" icon={<NotebookPen size={15} />}>
              <form onSubmit={append} className="space-y-3.5">
                <div>
                  <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Title
                  </label>
                  <input
                    value={title}
                    onChange={(e) => setTitle(e.target.value)}
                    placeholder="Note title"
                    className="field"
                  />
                </div>
                <div>
                  <div className="mb-1.5 flex items-center justify-between">
                    <label className="block text-[12px] font-medium text-zinc-400">
                      Content
                    </label>
                    <VoiceInput
                      size="sm"
                      onTranscript={(chunk) => setContent((p) => appendDictation(p, chunk))}
                    />
                  </div>
                  <textarea
                    value={content}
                    onChange={(e) => setContent(e.target.value)}
                    rows={4}
                    placeholder="Write or dictate the note…"
                    className="field resize-y"
                  />
                </div>
                <div>
                  <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                    Base
                  </label>
                  {/* v1.316.0: its own name — two selects both called "Base"
                      (search and append) were indistinguishable to a screen
                      reader. The visible label is unchanged. */}
                  <select
                    aria-label="Base to add the note to"
                    value={appendSource}
                    onChange={(e) => setAppendSource(e.target.value)}
                    className="field"
                  >
                    {sourceOptions.map((s) => (
                      <option key={s} value={s}>
                        {s}
                      </option>
                    ))}
                  </select>
                </div>
                <button
                  type="submit"
                  disabled={appendBusy || !title.trim() || !content.trim()}
                  className="btn-accent w-full"
                >
                  {appendBusy ? <LoaderInline label="Saving…" /> : <><FileText size={14} /> Append note</>}
                </button>
                {appendOk && <SuccessNote>{appendOk}</SuccessNote>}
                {appendError && <ErrorNote>{appendError}</ErrorNote>}
              </form>
            </Card>
          </div>
        </PageGrid>
      </Reveal>

      {/* Custom memory sources ------------------------------------------------ */}
      <Reveal>
        <div className="space-y-3">
          <p className="px-1 text-sm text-zinc-400">
            Where long-term memory lives: the built-in base that works out of the box, plus
            any bases you add: a folder of notes, Notion, a cloud drive, a
            machine over SSH, or your own search address.
          </p>

          {/* First-run walkthrough (v1.110.0). Shown only until the first base
              exists, then it gets out of the way for good — an onboarding
              panel that never leaves becomes furniture people stop reading.
              Three steps because that is the whole job: what this is, add one,
              point a project at it. */}
          {customSources.length === 0 && (
            <div className="rounded-2xl border border-accent/15 bg-accent/[0.04] p-4">
              <div className="flex items-start gap-2.5">
                <Info size={15} className="mt-0.5 shrink-0 text-accent-soft" />
                <div className="min-w-0 space-y-3">
                  <div>
                    <h3 className="text-[13px] font-semibold text-zinc-100">
                      Set up long-term memory
                    </h3>
                    <p className="mt-1 text-[12px] leading-relaxed text-zinc-400">
                      Long-term memory is what Iron Jarvis can look things up in
                      later: notes you already keep, wherever you keep them.
                      Nothing is copied; each base is searched where it lives.
                    </p>
                  </div>
                  <ol className="space-y-2">
                    {[
                      {
                        t: "You already have one",
                        d: "The built-in base is a local folder that works out of the box. Everything below is optional.",
                      },
                      {
                        t: "Add a base you already keep notes in",
                        d: "Pick one on the right; a folder on this PC is the ten-second version. Each option says exactly what it will ask for.",
                      },
                      {
                        t: "Point a project at it (optional)",
                        d: "In a project → Memory bases, tick the ones it should read. Leave it alone and every project searches everything.",
                      },
                    ].map((step, i) => (
                      <li key={step.t} className="flex gap-2.5">
                        <span className="mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded-full border border-accent/30 bg-accent/[0.08] text-[11px] font-semibold text-accent-soft">
                          {i + 1}
                        </span>
                        <span className="min-w-0">
                          <span className="block text-[12.5px] text-zinc-200">
                            {step.t}
                          </span>
                          <span className="block text-[11.5px] leading-snug text-zinc-500">
                            {step.d}
                          </span>
                        </span>
                      </li>
                    ))}
                  </ol>
                </div>
              </div>
            </div>
          )}
          <PageGrid cols={3}>
            <div ref={addBaseFocusRef} className="lg:col-span-1">
              <Card title="Add a memory base" icon={<FolderPlus size={15} />}>
                <form onSubmit={addSource} className="space-y-3.5">
                  <div>
                    <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                      Name
                    </label>
                    <input
                      value={srcName}
                      onChange={(e) => setSrcName(e.target.value)}
                      placeholder="my-notes"
                      className="field"
                    />
                  </div>
                  {/* Where the notes live. Tiles rather than a <select>
                      (v1.110.0): the old list was ordered most-technical-first
                      and named every option after its transport, so someone who
                      had a folder of notes had to work out that they wanted
                      "markdown". Each tile says what you have, what lands in
                      memory, and exactly what it will ask for. */}
                  <div>
                    <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                      Where do the notes live?
                    </label>
                    <div
                      role="radiogroup"
                      aria-label="Kind of memory base"
                      className="grid gap-1.5"
                    >
                      {BASE_CATALOG.map((b) => {
                        const Icon = BASE_ICON[b.icon];
                        const on = srcKind === b.kind;
                        return (
                          <button
                            key={b.kind}
                            type="button"
                            role="radio"
                            aria-checked={on}
                            onClick={() => setSrcKind(b.kind as Kind)}
                            className={`flex items-start gap-2.5 rounded-xl border p-2.5 text-left transition-colors ${
                              on
                                ? "border-accent/40 bg-accent/[0.07]"
                                : "border-white/[0.06] hover:bg-white/[0.03]"
                            }`}
                          >
                            <Icon
                              size={15}
                              className={`mt-0.5 shrink-0 ${
                                on ? "text-accent-soft" : "text-zinc-500"
                              }`}
                            />
                            <span className="min-w-0 flex-1">
                              <span className="flex flex-wrap items-baseline gap-x-2">
                                <span className="text-[13px] text-zinc-200">
                                  {b.label}
                                </span>
                                <span className={`text-[10px] ${EFFORT_TONE[b.effort]}`}>
                                  {b.effort}
                                </span>
                              </span>
                              <span className="mt-0.5 block text-[11px] leading-snug text-zinc-500">
                                {b.blurb}
                              </span>
                              {on && (
                                <span className="mt-1 block text-[11px] text-zinc-400">
                                  You&apos;ll need: {b.needs}
                                </span>
                              )}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  </div>

                  {srcKind === "mcp" && (
                    <div>
                      {/* v1.356.0 (G74): it said "MCP config". */}
                      <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                        Its setup block or address
                      </label>
                      <textarea
                        value={mcpPaste}
                        onChange={(e) => {
                          setMcpPaste(e.target.value);
                          const p = parseMcpPaste(e.target.value);
                          if (p.name && !srcName.trim()) setSrcName(p.name);
                        }}
                        rows={6}
                        spellCheck={false}
                        placeholder={
                          'Paste the memory app\'s setup block (as Claude Desktop shows it), e.g.\n"my-notes": {\n  "command": "npx",\n  "args": ["-y", "mcp-remote", "http://host:8098/mcp", "--header", "Authorization: Bearer …"]\n}\nor just its web address.'
                        }
                        className="field resize-y font-mono text-[11px]"
                      />
                      {mcpPaste.trim() &&
                        (mcpParsed.error ? (
                          <p className="mt-1.5 text-[11px] leading-relaxed text-amber-300/90">
                            {mcpParsed.error}
                          </p>
                        ) : (
                          <p className="mt-1.5 text-[11px] leading-relaxed text-emerald-300/80">
                            {mcpParsed.url
                              ? `→ connects to ${mcpParsed.url}`
                              : `→ runs: ${mcpParsed.command} ${(mcpParsed.args ?? []).slice(0, 3).join(" ")}…`}
                            {mcpParsed.token &&
                              " · a token was found; it is kept encrypted on this PC"}
                          </p>
                        ))}
                      <p className="mt-1 text-[10px] leading-relaxed text-zinc-600">
                        A setup block that only forwards to a web address is
                        connected to that address directly, so nothing needs
                        installing. Its search and save tools are found
                        automatically, and it answers memory recalls
                        alongside your other bases.
                      </p>
                    </div>
                  )}
                  {srcKind === "markdown" ? (
                    <div>
                      <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                        Folder path
                      </label>
                      <div className="flex items-stretch gap-2">
                        <input
                          value={srcPath}
                          onChange={(e) => setSrcPath(e.target.value)}
                          // String.raw so the example path survives verbatim.
                          // A JSX attribute STRING is literal and rendered
                          // "C:\\Users\\me\\notes"; switching to a JS string
                          // then ate \U and \m as escapes and rendered
                          // "C:Usersme\notes". Neither is a path anyone has.
                          placeholder={String.raw`C:\Users\me\notes`}
                          className="field flex-1 font-mono"
                        />
                        <button
                          type="button"
                          onClick={openBrowse}
                          title="Browse for a folder on this machine"
                          className="inline-flex shrink-0 items-center gap-1.5 rounded-xl border border-white/10 bg-white/[0.02] px-3 text-[13px] font-medium text-zinc-300 transition-colors hover:border-accent/30 hover:bg-accent/[0.08] hover:text-accent-soft"
                        >
                          <FolderOpen size={14} /> Browse
                        </button>
                      </div>
                      <div className="mt-1 text-[11px] text-zinc-600">
                        Any folder of .md files. Point it at an Obsidian vault to
                        use it as a memory base.
                      </div>
                    </div>
                  ) : srcKind === "ssh" ? (
                    <>
                      <div className="grid grid-cols-3 gap-2">
                        <div className="col-span-2">
                          <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                            Host
                          </label>
                          <input
                            value={srcHost}
                            onChange={(e) => setSrcHost(e.target.value)}
                            placeholder="nas.local"
                            className="field font-mono"
                          />
                        </div>
                        <div>
                          <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                            Port
                          </label>
                          <input
                            value={srcPort}
                            onChange={(e) => setSrcPort(e.target.value)}
                            placeholder="22"
                            className="field font-mono"
                          />
                        </div>
                      </div>
                      <div>
                        <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                          Username
                        </label>
                        <input
                          value={srcUser}
                          onChange={(e) => setSrcUser(e.target.value)}
                          placeholder="me"
                          className="field font-mono"
                        />
                      </div>
                      <div>
                        <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                          Remote folder path
                        </label>
                        <input
                          value={srcPath}
                          onChange={(e) => setSrcPath(e.target.value)}
                          placeholder="/home/me/notes"
                          className="field font-mono"
                        />
                      </div>
                      <div>
                        <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                          Password
                        </label>
                        <input
                          type="password"
                          value={srcPassword}
                          onChange={(e) => setSrcPassword(e.target.value)}
                          placeholder="SSH password"
                          autoComplete="off"
                          className="field"
                        />
                        <div className="mt-1 text-[11px] text-zinc-600">
                          Stored encrypted in the vault. A remote folder of .md notes,
                          searched + appended to over SSH.
                        </div>
                      </div>
                    </>
                  ) : srcKind === "notion" ? (
                    <>
                      <div>
                        <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                          Database id
                        </label>
                        <input
                          value={srcDb}
                          onChange={(e) => setSrcDb(e.target.value)}
                          placeholder="notion database id"
                          className="field font-mono"
                        />
                      </div>
                      <div>
                        <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                          Integration token
                        </label>
                        <input
                          type="password"
                          value={srcNotionToken}
                          onChange={(e) => setSrcNotionToken(e.target.value)}
                          placeholder="ntn_… (write-only, stored encrypted)"
                          autoComplete="off"
                          className="field"
                        />
                        <div className="mt-1 text-[11px] text-zinc-600">
                          Paste your Notion integration token. It&apos;s stored
                          encrypted in the vault, never shown again.
                        </div>
                      </div>
                      <div className="rounded-xl border border-white/[0.05] bg-white/[0.02]">
                        <button
                          type="button"
                          onClick={() => setNotionAdvanced((v) => !v)}
                          className="flex w-full items-center gap-1.5 px-3 py-2 text-left text-[11px] uppercase tracking-[0.1em] text-zinc-400 transition-colors hover:text-accent-soft"
                        >
                          {notionAdvanced ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                          Advanced · reuse a stored secret
                        </button>
                        {notionAdvanced && (
                          <div className="border-t hairline px-3 py-3">
                            <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                              Vault secret name
                              <span className="ml-1.5 normal-case tracking-normal text-zinc-600">(optional)</span>
                            </label>
                            <input
                              value={srcTokenSecret}
                              onChange={(e) => setSrcTokenSecret(e.target.value)}
                              placeholder="name of an existing vault secret"
                              className="field"
                            />
                            <div className="mt-1 text-[11px] text-zinc-600">
                              Instead of pasting a token, reference a Notion token
                              already stored on the Secrets page.
                            </div>
                          </div>
                        )}
                      </div>
                    </>
                  ) : DRIVE_KINDS.includes(srcKind) ? (
                    <>
                      <div>
                        <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                          Folder to index
                        </label>
                        <input
                          value={srcPath}
                          onChange={(e) => setSrcPath(e.target.value)}
                          placeholder="folder id or path (blank = whole drive)"
                          className="field font-mono"
                        />
                        <div className="mt-1 text-[11px] text-zinc-600">
                          Folder to index (blank = whole drive).
                        </div>
                      </div>
                      <div className="flex items-start gap-2 rounded-xl border border-accent/20 bg-accent/[0.06] px-3 py-2.5">
                        <Cloud size={14} className="mt-0.5 shrink-0 text-accent-soft/80" />
                        <div className="text-[11px] leading-relaxed text-zinc-400">
                          Connect {DRIVE_LABEL[srcKind]?.replace(" (memory)", "")} on the{" "}
                          <span className="font-semibold text-accent-soft">Connections</span> page first:
                          this source uses that signed-in account automatically.
                        </div>
                      </div>
                    </>
                  ) : (
                    <>
                      <div>
                        <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                          Endpoint URL
                        </label>
                        <div className="relative isolate">
                          <Globe
                            size={14}
                            className="pointer-events-none absolute left-3 top-1/2 z-[1] -translate-y-1/2 text-zinc-600"
                          />
                          <input
                            value={srcEndpoint}
                            onChange={(e) => setSrcEndpoint(e.target.value)}
                            placeholder="https://my-rag.example.com/search"
                            className="field pl-9 font-mono"
                          />
                        </div>
                        <div className="mt-1 text-[11px] text-zinc-600">
                          Point Iron Jarvis at your own RAG service: it POSTs the query and reads back matches.
                        </div>
                      </div>
                      <div>
                        <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                          Bearer token
                          <span className="ml-1.5 normal-case tracking-normal text-zinc-600">(optional)</span>
                        </label>
                        <input
                          type="password"
                          value={srcBearer}
                          onChange={(e) => setSrcBearer(e.target.value)}
                          placeholder="write-only, stored encrypted"
                          autoComplete="off"
                          className="field"
                        />
                      </div>

                      <div className="rounded-xl border border-white/[0.05] bg-white/[0.02]">
                        <button
                          type="button"
                          onClick={() => setRagAdvanced((v) => !v)}
                          className="flex w-full items-center gap-1.5 px-3 py-2 text-left text-[11px] uppercase tracking-[0.1em] text-zinc-400 transition-colors hover:text-accent-soft"
                        >
                          {ragAdvanced ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                          Advanced · request/response mapping
                        </button>
                        {ragAdvanced && (
                          <div className="space-y-3 border-t hairline px-3 py-3">
                            <div className="grid grid-cols-2 gap-2">
                              <div>
                                <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                                  Query field
                                </label>
                                <input
                                  value={ragQueryField}
                                  onChange={(e) => setRagQueryField(e.target.value)}
                                  placeholder="query"
                                  className="field font-mono"
                                />
                              </div>
                              <div>
                                <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                                  Top-k field
                                </label>
                                <input
                                  value={ragTopKField}
                                  onChange={(e) => setRagTopKField(e.target.value)}
                                  placeholder="k"
                                  className="field font-mono"
                                />
                              </div>
                            </div>
                            <div>
                              <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                                Results path
                              </label>
                              <input
                                value={ragResultsPath}
                                onChange={(e) => setRagResultsPath(e.target.value)}
                                placeholder="results / documents / data / matches"
                                className="field font-mono"
                              />
                              <div className="mt-1 flex items-start gap-1 text-[11px] text-zinc-600">
                                <Info size={12} className="mt-0.5 shrink-0" />
                                Leave blank to auto-detect where the matches live in the response.
                              </div>
                            </div>
                            <div className="grid grid-cols-3 gap-2">
                              <div>
                                <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                                  Title field
                                </label>
                                <input
                                  value={ragTitleField}
                                  onChange={(e) => setRagTitleField(e.target.value)}
                                  placeholder="title"
                                  className="field font-mono"
                                />
                              </div>
                              <div>
                                <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                                  Text field
                                </label>
                                <input
                                  value={ragTextField}
                                  onChange={(e) => setRagTextField(e.target.value)}
                                  placeholder="text"
                                  className="field font-mono"
                                />
                              </div>
                              <div>
                                <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                                  Ref field
                                </label>
                                <input
                                  value={ragRefField}
                                  onChange={(e) => setRagRefField(e.target.value)}
                                  placeholder="id"
                                  className="field font-mono"
                                />
                              </div>
                            </div>
                            <div className="grid grid-cols-2 gap-2">
                              <div>
                                <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                                  Auth scheme
                                </label>
                                <select
                                  aria-label="Auth scheme"
                                  value={ragAuthScheme}
                                  onChange={(e) => setRagAuthScheme(e.target.value)}
                                  className="field"
                                >
                                  <option value="">Auto</option>
                                  <option value="bearer">bearer</option>
                                  <option value="header">header</option>
                                  <option value="none">none</option>
                                </select>
                              </div>
                              <div>
                                <label className="mb-1.5 block text-[12px] font-medium text-zinc-400">
                                  Auth header
                                </label>
                                <input
                                  value={ragAuthHeader}
                                  onChange={(e) => setRagAuthHeader(e.target.value)}
                                  placeholder="X-Api-Key"
                                  className="field font-mono"
                                />
                              </div>
                            </div>
                          </div>
                        )}
                      </div>
                    </>
                  )}

                  <button
                    type="submit"
                    disabled={srcBusy || !srcName.trim()}
                    className="btn-accent w-full"
                  >
                    {srcBusy ? <LoaderInline label="Adding…" /> : <><Plus size={14} /> Add memory base</>}
                  </button>
                  {srcOk && srcAnswering && <SuccessNote>{srcOk}</SuccessNote>}
                  {srcOk && !srcAnswering && (
                    <div data-testid="ltm-added-not-answering">
                      <WarnNote>{srcOk}</WarnNote>
                    </div>
                  )}
                  {srcError && <ErrorNote>{srcError}</ErrorNote>}
                </form>
              </Card>
            </div>

            <div className="lg:col-span-2">
              <Card
                title={`Custom memory bases${customSources.length ? ` · ${customSources.length}` : ""}`}
                icon={<Layers size={15} />}
              >
                {sourcesError && !sourcesData ? (
                  <LoadFailedLine thing="Custom memory bases" error={sourcesError} onRetry={reloadSources} />
                ) : customSources.length === 0 ? (
                  <Empty icon={<Layers size={22} />}>
                    No custom memory bases yet. Add a local folder, Obsidian vault, or
                    Notion database using the form.
                  </Empty>
                ) : (
                  <ul className="space-y-2">
                    {customSources.map((s) => (
                      <li
                        key={s.name}
                        data-testid={`ltm-source-row-${s.name}`}
                        className="rounded-xl border border-white/[0.05] bg-white/[0.02] px-3.5 py-2.5"
                      >
                        <div className="flex items-center justify-between gap-3">
                        <div className="min-w-0">
                          <div className="flex items-center gap-2">
                            <span className="text-sm font-semibold text-zinc-100">{s.name}</span>
                            <Badge value={memoryBaseKindWords(s.kind)} keepCase tone={sourceTone(s.kind)} />
                          </div>
                          <div className="mt-0.5 truncate font-mono text-[11px] text-zinc-500">
                            {s.kind === "notion"
                              ? s.database_id || "—"
                              : s.kind === "ssh"
                                ? `${s.username ? s.username + "@" : ""}${s.host || "—"}:${s.path || ""}`
                                : s.kind === "http_rag"
                                  ? String(s.endpoint_url || "—")
                                  : s.kind === "mcp"
                                  ? memoryServerWhere(s.endpoint_url)
                                  : DRIVE_KINDS.includes(s.kind as Kind)
                                    ? s.path
                                      ? String(s.path)
                                      : "whole drive"
                                    : s.path || "—"}
                          </div>
                        </div>
                        <ConfirmButton
                          onConfirm={() => removeSource(s.name)}
                          disabled={removingNames.has(s.name)}
                          label="Remove"
                          title={`Remove memory base "${s.name}"`}
                        />
                        </div>
                        {/* v1.408.0: an MCP memory base's tools are matched to
                            the note work Jarvis does; it writes to the server
                            only through what the user confirms here. */}
                        {s.kind === "mcp" && <McpBaseRoles name={s.name} setUp={toolsSetUp(s.name)} />}
                      </li>
                    ))}
                  </ul>
                )}
              </Card>
            </div>
          </PageGrid>
        </div>
      </Reveal>

      {/* Folder browser modal — pick a local notes folder off the machine ----
          v1.316.0: on the shared <Modal> (portal, focus in / Tab trap / focus
          back to the Browse button). Same z layer (50), same size, same
          dismissals: the backdrop, Escape, Cancel and the X all close it. */}
      {browseOpen && (
        <Modal
          label="Pick a markdown folder"
          onClose={() => setBrowseOpen(false)}
          className="w-full max-w-lg"
          z={50}
        >
          <header className="flex items-center gap-2 border-b hairline px-4 py-3">
            <FolderOpen size={16} className="text-accent-soft/80" />
            <h2 className="text-[13px] font-semibold tracking-wide text-zinc-200">
              Pick a markdown folder
            </h2>
            <button
              type="button"
              onClick={() => setBrowseOpen(false)}
              title="Close"
              className="ml-auto grid h-6 w-6 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
            >
              <X size={14} />
            </button>
          </header>

          <div className="min-h-0 flex-1 p-3">
            <div className="h-[56vh]">
              <DirectoryTree
                selectedPath={browsePick}
                onSelect={setBrowsePick}
                hideAction
              />
            </div>
          </div>

          <footer className="flex items-center gap-3 border-t hairline px-4 py-3">
            <div
              className="min-w-0 flex-1 truncate font-mono text-[12px] text-accent-soft"
              title={browsePick ?? undefined}
            >
              {browsePick ?? "— select a folder —"}
            </div>
            <button
              type="button"
              onClick={() => setBrowseOpen(false)}
              className="btn-ghost py-1.5 text-[13px]"
            >
              Cancel
            </button>
            <button
              type="button"
              onClick={() => browsePick && useFolder(browsePick)}
              disabled={!browsePick}
              className="btn-accent py-1.5 text-[13px]"
            >
              Use this folder
            </button>
          </footer>
        </Modal>
      )}
    </>
  );
}
