"use client";

import { useState } from "react";
import { PageShell, Reveal } from "@/components/motion";
import { PageHeader } from "@/components/PageHeader";
import { ImprovementsInbox } from "@/components/improvements/ImprovementsInbox";
import { SelfDevPanel } from "@/components/improvements/SelfDevPanel";
import { IMPROVEMENTS_SUBTITLE } from "@/lib/improvements";

/**
 * Improvements (v1.495.0): every suggestion Iron Jarvis is waiting on the
 * user to accept or decline, in one place. Phase 4B (v1.793.0) surfaces
 * Self-development lazily below the inbox without adding any initial fetch.
 */
export default function ImprovementsPage() {
  const [selfDevOpen, setSelfDevOpen] = useState(false);

  return (
    <PageShell>
      <Reveal>
        <PageHeader title="Improvements" subtitle={IMPROVEMENTS_SUBTITLE} />
      </Reveal>
      <Reveal>
        <ImprovementsInbox />
      </Reveal>
      <Reveal>
        <details
          open={selfDevOpen}
          onToggle={(e) => setSelfDevOpen(e.currentTarget.open)}
          data-testid="improvements-self-dev-disclosure"
          className="rounded-xl border border-white/[0.08] bg-white/[0.02] px-4 py-3"
        >
          <summary className="cursor-pointer select-none text-xs font-medium text-zinc-400 transition-colors hover:text-zinc-200">
            Self-development (advanced)
          </summary>
          {selfDevOpen && (
            <div className="mt-4">
              <SelfDevPanel embedded />
            </div>
          )}
        </details>
      </Reveal>
    </PageShell>
  );
}
