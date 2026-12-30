/**
 * Pure receipt wording helpers shared across chat, missions, and session pages.
 *
 * Extracted from `components/chat/TurnReceipt.tsx` so non-chat routes
 * (`/agents`, `/sessions/[id]`, `stepLabel`) can reuse the single canonical
 * `wordChange` and `replyWhere` rules without bundling `TurnReceipt.tsx` and
 * its chat-only dependency tree. `TurnReceipt.tsx` re-exports all of these for
 * compatibility.
 */

import { providerDisplay } from "@/lib/onboarding";

/**
 * ONE renderer per wire token (the draftFromFence lesson: two renderers of
 * the same source drift, and a mismatch between the receipt and the progress
 * line would read as two different stories about the same turn). This is THE
 * translation from the daemon's `adapted.changes` vocabulary to words — the
 * receipt uses it, and chat's step narration imports the SAME function.
 * An UNKNOWN token renders verbatim: a new adaptation kind the daemon learns
 * should read oddly here, not silently vanish (the PHASE_LABEL rule).
 */
export function wordChange(token: string): string {
  const t = token.trim();
  const cap = /^tool_cap:(\d+)$/.exec(t);
  // v1.232.0 (audit U8): "3 tools max" read as a limit the user set; the cap
  // is the envelope fitting the user's own measured local model.
  if (cap) return `capped at ${cap[1]} tools for this local model`;
  if (t === "decomposed") return "running step-by-step";
  if (t === "step_retry") return "retried a failed step"; // v1.203.0 (C3)
  return t;
}

/** Minimal route fields read by `replyWhere` (accepts full `TurnRoute` literals). */
export interface ReplyWhereRoute {
  requested?: string;
  provider: string;
  model?: string;
  reason?: string;
  from?: string;
  why?: string;
  reasoning?: string;
  label?: string;
  text_only?: boolean;
  local_only?: boolean;
  allowed_once?: boolean;
  on_this_network?: boolean;
  account?: {
    id?: string;
    name?: string;
    note?: string;
  } | null;
  cut_off?: { times?: number; recovered?: boolean } | null;
  auto_approved?: { count?: number; calls?: { tool?: string; rule?: string; why?: string }[] } | null;
}

/**
 * v1.352.0 (G21): WHERE a reply ran, in the receipt's words, or null when
 * the route does not say (a reply from before v1.351.0 shows nothing new):
 *
 *  - a fleet endpoint the user named: `on: "on DGX Spark"` ("answered by
 *    GLM 4.6 on DGX Spark"), plus `tail: "cloud"` if that endpoint is NOT on
 *    their network;
 *  - else `tail: "local"` (this PC or a machine on the user's network: the
 *    flag cannot tell the two apart, so never "this PC" on a guess, the
 *    G14 rule) or `tail: "cloud"` ("answered by Opus 5.5 · cloud").
 *
 * The demo model says nothing here: its own amber line already says no
 * real model ran.
 */
export interface ReplyWhere {
  on: string | null;
  tail: "local" | "cloud" | "your network" | null;
  title: string;
}

export const WHERE_LOCAL_TITLE =
  "Ran on your own hardware: this PC or a machine on your network. Nothing left your network.";

/** Next leaps 42-a: a model a PAIRED computer shares (the daemon's reserved
 *  `fleet-peer-<10 hex>` provider id, `fleet/registry.PEER_NODE_RX`). */
export function isPeerProvider(provider: string | null | undefined): boolean {
  return /^fleet-peer-[0-9a-f]{10}$/.test((provider ?? "").trim());
}

/** Next leaps 42-a: the receipt's title for a reply a paired computer ran. */
export function wherePeerTitle(computer: string): string {
  return `Ran on ${computer}, a paired computer on your network. Nothing left your network.`;
}

export function replyWhere(rt: ReplyWhereRoute | null | undefined): ReplyWhere | null {
  if (!rt || typeof rt.on_this_network !== "boolean" || rt.provider === "mock") return null;
  const label = typeof rt.label === "string" ? rt.label.replace(/\s+/g, " ").trim() : "";
  const local = rt.on_this_network;
  const cloudTitle = `Ran in the cloud: this message left your network for ${
    providerDisplay(rt.provider) || "the AI service"
  }.`;
  if (local && label && isPeerProvider(rt.provider)) {
    // "answered by qwen3-coder on desk · your network" (VOCABULARY.md).
    const computer = label.split(" · ")[0];
    return { on: `on ${computer}`, tail: "your network", title: wherePeerTitle(computer) };
  }
  return {
    on: label ? `on ${label}` : null,
    tail: local ? (label ? null : "local") : "cloud",
    title: local ? WHERE_LOCAL_TITLE : cloudTitle,
  };
}
