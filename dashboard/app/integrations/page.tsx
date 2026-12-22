import { redirect } from "next/navigation";
import { RELOCATED, relocatedHref, type SearchParams } from "@/lib/relocated";

/**
 * Integrations merged into Connections (v1.100.0), which now lives under
 * Settings › Connections › Accounts & keys (`RELOCATED["/connections"]`).
 *
 * Single-hop redirect forwarding any query parameters directly to the
 * canonical target (no double-redirect bounce or dropped query).
 */
export default async function IntegrationsPage({
  searchParams,
}: {
  searchParams: Promise<SearchParams>;
}) {
  const to = RELOCATED["/connections"];
  redirect(relocatedHref(to.base, await searchParams, to.extra));
}
