"use client";

/**
 * Local model capabilities (verify-all) — probes every local model server
 * (user-added + Ollama/custom slots) for tool + vision capability, and lists
 * what each model can't do so the user can see coverage in one click.
 */

import { useRef, useState } from "react";
import { Cpu } from "lucide-react";
import { ApiError, post } from "@/lib/api";
import { Card, ErrorNote, LoaderInline } from "@/components/ui";

interface VerifyAllRow {
  id: string;
  label: string;
  provider: string;
  base_url: string;
  routable: boolean;
  tool_use: boolean | null;
  vision: boolean | null;
  error?: string;
}

/** Plain-language cost of each capability this model doesn't have. */
function blockedList(r: VerifyAllRow): string[] {
  const out: string[] = [];
  if (r.tool_use !== true)
    out.push(
      "tools (web search & page fetch, file/document work, PII redaction, extensions)" +
        (r.tool_use === null ? ", unverified" : ""),
    );
  if (r.vision !== true)
    out.push(
      "vision (image analysis, scanned-PDF OCR)" +
        (r.vision === null ? ", unverified" : ""),
    );
  return out;
}

function CapChip({ label, state }: { label: string; state: boolean | null }) {
  const cls =
    state === true
      ? "border-emerald-400/25 bg-emerald-400/[0.08] text-emerald-300/90"
      : state === false
        ? "border-amber-400/25 bg-amber-400/[0.08] text-amber-200/90"
        : "border-white/10 text-zinc-500";
  return (
    <span className={`shrink-0 rounded-full border px-1.5 py-0.5 text-[10px] ${cls}`}>
      {label} {state === true ? "✓" : state === false ? "✗" : "?"}
    </span>
  );
}

export function LocalCapabilitiesCard() {
  const [rows, setRows] = useState<VerifyAllRow[] | null>(null);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [err, setErr] = useState<string | null>(null);

  async function runAll() {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    setBusy(true);
    setErr(null);
    try {
      const d = await post<{ results: VerifyAllRow[] }>("/fleet/verify-all");
      setRows(d.results ?? []);
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : String(e));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  return (
    <Card title="Local model capabilities" icon={<Cpu size={15} />}>
      <p className="text-[12px] leading-relaxed text-zinc-500">
        Check what each of your own models can do: a test with a tool and a
        picture, on every model server you added. The results are saved, so
        Iron Jarvis and the Connections page use them right away.
      </p>
      <button
        type="button"
        onClick={() => void runAll()}
        disabled={busy}
        className="btn-accent mt-3 w-full justify-center py-1.5 text-xs"
      >
        {busy ? (
          <LoaderInline label="Checking your models… (a machine that was asleep can take a minute)" />
        ) : (
          <>
            <Cpu size={14} /> Verify all local models
          </>
        )}
      </button>
      {err && (
        <div className="mt-3">
          <ErrorNote>{err}</ErrorNote>
        </div>
      )}
      {rows !== null && !busy && (
        <div className="mt-4 space-y-2">
          {rows.length === 0 ? (
            <p className="text-[12px] text-zinc-500">
              No models of your own yet. Add a model server on the Connections page.
            </p>
          ) : (
            rows.map((r) => (
              <div
                key={r.id}
                className="rounded-xl border border-white/[0.06] bg-white/[0.02] px-3 py-2"
              >
                <div className="flex min-w-0 items-center gap-2">
                  <span
                    className="min-w-0 truncate text-[12px] font-medium text-zinc-200"
                    title={r.base_url}
                  >
                    {r.label}
                  </span>
                  <span className="ml-auto flex shrink-0 items-center gap-1.5">
                    <CapChip label="tools" state={r.tool_use} />
                    <CapChip label="vision" state={r.vision} />
                  </span>
                </div>
                {r.error ? (
                  <p className="mt-1 text-[11px] leading-relaxed text-amber-300/90">
                    {r.error}
                  </p>
                ) : blockedList(r).length > 0 ? (
                  <p className="mt-1 text-[11px] leading-relaxed text-zinc-500">
                    Not available on this model: {blockedList(r).join("; ")}.
                    Turns that need these run on another model (or stop with
                    a plain message when you keep one model pinned).
                  </p>
                ) : (
                  <p className="mt-1 text-[11px] leading-relaxed text-emerald-300/80">
                    Full capability: tools and vision turns can stay on this
                    model.
                  </p>
                )}
              </div>
            ))
          )}
        </div>
      )}
    </Card>
  );
}
