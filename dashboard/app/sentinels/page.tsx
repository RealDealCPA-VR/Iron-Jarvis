import { redirect } from "next/navigation";
import { RELOCATED, relocatedHref, type SearchParams } from "@/lib/relocated";

/**
 * Watchers — now the Watchers tab on Rules (`/reflex?view=watchers`, Phase 4B).
 * The old `/sentinels` address redirects there with its query preserved.
 */
export default async function Relocated({ searchParams }: { searchParams: Promise<SearchParams> }) {
  const to = RELOCATED["/sentinels"];
  redirect(relocatedHref(to.base, await searchParams, to.extra));
}
