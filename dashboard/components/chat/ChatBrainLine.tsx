"use client";

/**
 * One quiet line in the chat's project drawer (v1.406.0): which brain profile
 * this project's chats use ("Memory profile: Notion (this project)"), with a
 * link to the project page where it is chosen. Said only when a profile
 * applies; an older Iron Jarvis (404) or none at all says nothing.
 */

import Link from "next/link";
import { useEffect, useState } from "react";
import { get } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { brainApplies, decodeBrainEffective, effectiveWords, type BrainEffective } from "@/lib/brainProfiles";

export function ChatBrainLine({ projectId }: { projectId: string }) {
  const [state, setState] = useState<{ forProject: string; effective: BrainEffective | null }>({
    forProject: projectId,
    effective: null,
  });
  const epoch = useDaemonEpoch();

  useEffect(() => {
    let live = true;
    setState((cur) => (cur.forProject === projectId ? cur : { forProject: projectId, effective: null }));
    get<unknown>(`/brain/effective?project_id=${encodeURIComponent(projectId)}`)
      .then((raw) => {
        if (live) setState({ forProject: projectId, effective: decodeBrainEffective(raw) });
      })
      .catch(() => {
        if (live) setState({ forProject: projectId, effective: null });
      });
    return () => {
      live = false;
    };
  }, [projectId, epoch]);

  const effective = state.forProject === projectId ? state.effective : null;
  if (!brainApplies(effective)) return null;
  return (
    <p data-testid="chat-brain-line" className="mt-1 text-[12px] leading-relaxed text-zinc-500">
      Memory profile: {effectiveWords(effective)}.{" "}
      <Link
        href={`/projects/${encodeURIComponent(projectId)}`}
        className="underline decoration-zinc-700 underline-offset-2 hover:text-zinc-300"
      >
        Change it
      </Link>
    </p>
  );
}
