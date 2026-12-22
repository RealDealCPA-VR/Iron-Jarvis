import { redirect } from "next/navigation";
import { relocatedHref, type SearchParams } from "@/lib/relocated";

/**
 * Deep-link redirect: /ltm lands on /memory?scope=longterm (forwarding any
 * query params) so users get the complete unified Memory surface including
 * BrainUnsaved, MemoryBaseHealth, MemoryReview and NotBroughtUp.
 */
export default async function LtmPage({
  searchParams,
}: {
  searchParams: Promise<SearchParams>;
}) {
  redirect(relocatedHref("/memory", await searchParams, { scope: "longterm" }));
}
