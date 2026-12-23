import { redirect } from "next/navigation";
import { RELOCATED, relocatedHref, type SearchParams } from "@/lib/relocated";

/**
 * Webhooks — now the Webhooks tab on Rules (`/reflex?view=webhooks`, Phase 4B).
 * The old `/webhooks` address redirects there with its query preserved.
 */
export default async function Relocated({ searchParams }: { searchParams: Promise<SearchParams> }) {
  const to = RELOCATED["/webhooks"];
  redirect(relocatedHref(to.base, await searchParams, to.extra));
}
