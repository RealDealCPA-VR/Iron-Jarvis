// Next leaps 07-b: the link that opens where a recorded task finished.
//
// The daemon saves the picture through its artifact store and names it by its
// own file route (`/creative/file/browser/<name>`). A link cannot carry the
// bearer header, so the token rides as `?token=`, as every media link does.
// Anything that is not that route is never linked: "".

import { API_BASE, ijToken } from "./api";
import { safeDaemonMediaPath } from "./safeExternalUrl";

export function pictureHref(url: string | undefined | null): string {
  if (typeof url !== "string" || url.includes("?") || url.includes("#")) return "";
  const safe = safeDaemonMediaPath(url, ["/creative/file/"]);
  if (!safe || safe === "/creative/file/") return "";
  const t = ijToken();
  return `${API_BASE}${safe}${t ? `?token=${encodeURIComponent(t)}` : ""}`;
}
