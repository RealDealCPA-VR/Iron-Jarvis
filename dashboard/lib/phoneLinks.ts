/**
 * Alerts that open the right page on your paired phone (next leaps 11-c).
 *
 * An alert on a phone destination ends with "Open in Iron Jarvis: <link>"
 * (`phone/links.py`). A chat, a coding session or a night opens its own page;
 * a card an agent run waits on opens `/chat?card=<its id>`, and the bell
 * (components/NotificationBell.tsx) opens itself on that card. The twin of
 * `phone/links.CARD_PARAM` is below; `__tests__/leap-11c-card-link.test.tsx`
 * pins both.
 */

/** The query value that opens the bell on one card (`phone/links.CARD_PARAM`). */
export const CARD_PARAM = "card";

/** Said in the bell when the card a link named is no longer waiting. */
export const CARD_GONE = "That card is no longer waiting: it was answered here or elsewhere, or its time ran out.";

const ID_MAX = 200;

/** The card id a page's query names (`?card=<id>`), or "" for none or a
 *  value that is not a plain id. */
export function cardFromSearch(search: string): string {
  let raw: string | null = null;
  try {
    raw = new URLSearchParams(search || "").get(CARD_PARAM);
  } catch {
    return "";
  }
  const id = (raw ?? "").trim();
  if (!id || id.length > ID_MAX || /\s/.test(id)) return "";
  return id;
}

/** The same address without `?card=` (the bell drops it once read, so a
 *  reload or a copied address does not open the bell again). */
export function withoutCard(path: string, search: string, hash: string): string {
  let params: URLSearchParams;
  try {
    params = new URLSearchParams(search || "");
  } catch {
    return path + hash;
  }
  params.delete(CARD_PARAM);
  const rest = params.toString();
  return path + (rest ? `?${rest}` : "") + (hash || "");
}
