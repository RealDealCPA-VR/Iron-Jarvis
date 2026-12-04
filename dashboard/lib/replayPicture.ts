// Next leaps 07-b: the link that opens where a recorded task finished.
//
// The daemon saves the picture through its artifact store and names it by its
// own file route (`/creative/file/browser/<name>`). A link cannot carry the
// bearer header, so the token rides as `?token=`, as every media link does.
// Anything that is not that route is never linked: "".

import { API_BASE, ijToken } from "./api";

export function pictureHref(url: string | undefined | null): string {
  if (!url || !url.startsWith("/creative/file/")) return "";
  const t = ijToken();
  return `${API_BASE}${url}${t ? `?token=${encodeURIComponent(t)}` : ""}`;
}
