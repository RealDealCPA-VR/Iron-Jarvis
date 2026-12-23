"use client";

import { SelfDevPanel } from "@/components/improvements/SelfDevPanel";

/**
 * Self-development (`/self-dev`) — delegates to the shared `<SelfDevPanel />`
 * also surfaced lazily inside Improvements (`/improvements`).
 */
export default function SelfDevPage() {
  return <SelfDevPanel />;
}
