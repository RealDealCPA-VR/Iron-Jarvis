"use client";

/**
 * Offline vector brand marks for Build › Code's six coding harnesses
 * (Claude Code, Codex / OpenAI, Pi, OpenCode, Grok / xAI, Google Antigravity).
 *
 * - Claude, Pi, and OpenCode come directly from `simple-icons` (already bundled
 *   in the dashboard).
 * - OpenAI, Grok, and Google Antigravity are not in `simple-icons` (OpenAI was
 *   removed at OpenAI's request; xAI's Grok orbital mark and Antigravity's
 *   floating A-arch are omitted), so their canonical 24x24 vector paths live
 *   here — fully offline, zero CDN requests.
 * - Dark-ink marks render in `currentColor` with `text-zinc-100` set on the
 *   `<svg>` itself so they invert cleanly across both dark Mark themes and
 *   light themes (Daylight, Liquid Glass).
 */

import { siClaude, siOpencode, siPi } from "simple-icons";

interface ToolMarkSpec {
  title: string;
  hex: string;
  paths: readonly string[];
}

const THEME_INK = "currentColor";

const OPENAI_PATH =
  "M22.2819 9.8211a5.9847 5.9847 0 0 0-.5157-4.9108 6.0462 6.0462 0 0 0-6.5098-2.9A6.0651 6.0651 0 0 0 4.9807 4.1818a5.9847 5.9847 0 0 0-3.9977 2.9 6.0462 6.0462 0 0 0 .7427 7.0966 5.98 5.98 0 0 0 .511 4.9107 6.051 6.051 0 0 0 6.5146 2.9001A5.9847 5.9847 0 0 0 13.2599 24a6.0557 6.0557 0 0 0 5.7718-4.2058 5.9894 5.9894 0 0 0 3.9977-2.9001 6.0557 6.0557 0 0 0-.7475-7.0729zm-9.022 12.6081a4.4755 4.4755 0 0 1-2.8764-1.0408l.1419-.0804 4.7783-2.7582a.7948.7948 0 0 0 .3927-.6813v-6.7369l2.02 1.1686a.071.071 0 0 1 .038.052v5.5826a4.504 4.504 0 0 1-4.4945 4.4944zm-9.6607-4.1254a4.4708 4.4708 0 0 1-.5346-3.0137l.142.0852 4.783 2.7582a.7712.7712 0 0 0 .7806 0l5.8428-3.3685v2.3324a.0804.0804 0 0 1-.0332.0615L9.74 19.9502a4.4992 4.4992 0 0 1-6.1408-1.6464zM2.3408 7.8956a4.485 4.485 0 0 1 2.3655-1.9728V11.6a.7664.7664 0 0 0 .3879.6765l5.8144 3.3543-2.0201 1.1685a.0757.0757 0 0 1-.071 0l-4.8303-2.7865A4.504 4.504 0 0 1 2.3408 7.872zm16.5963 3.8558L13.1038 8.364 15.1192 7.2a.0757.0757 0 0 1 .071 0l4.8303 2.7913a4.4944 4.4944 0 0 1-.6765 8.1042v-5.6772a.79.79 0 0 0-.407-.667zm2.0107-3.0231l-.142-.0852-4.7735-2.7818a.7759.7759 0 0 0-.7854 0L9.409 9.2297V6.8974a.0662.0662 0 0 1 .0284-.0615l4.8303-2.7866a4.4992 4.4992 0 0 1 6.6802 4.66zM8.3065 12.863l-2.02-1.1638a.0804.0804 0 0 1-.038-.0567V6.0742a4.4992 4.4992 0 0 1 7.3757-3.4537l-.142.0805L8.704 5.459a.7948.7948 0 0 0-.3927.6813zm1.0976-2.3654l2.602-1.4998 2.6069 1.4998v2.9994l-2.5974 1.4997-2.6067-1.4997Z";

const GROK_PATHS: readonly string[] = [
  "M9.26909 15.27L17.2479 9.37303C17.6391 9.08395 18.1982 9.1967 18.3846 9.64577C19.3655 12.014 18.9272 14.8599 16.9755 16.814C15.0238 18.7679 12.3083 19.1965 9.82616 18.2205L7.11467 19.4774C11.0037 22.1388 15.7263 21.4807 18.6774 18.524C21.0182 16.1804 21.7432 12.9858 21.0653 10.1051L21.0714 10.1112C20.0884 5.87917 21.3131 4.18759 23.8219 0.728567C23.8812 0.646551 23.9406 0.564535 24 0.480469L20.6987 3.78571V3.77546L9.26707 15.2721",
  "M7.62251 16.7025C4.83112 14.0328 5.31239 9.90124 7.69415 7.51872C9.45537 5.75536 12.341 5.03567 14.8599 6.09368L17.5653 4.84293C17.0779 4.49026 16.4532 4.11094 15.7364 3.84439C12.4966 2.50958 8.61778 3.1739 5.98412 5.80867C3.4508 8.34501 2.65415 12.2449 4.02218 15.5727C5.04411 18.0598 3.36888 19.819 1.68137 21.5947C1.08336 22.2241 0.483314 22.8536 0 23.52L7.62042 16.7045",
];

const ANTIGRAVITY_PATH =
  "M19.94 20.59c1.09.82 2.73.27 1.23-1.23C16.67 15 17.62 3 12.03 3S7.39 15 2.89 19.36c-1.64 1.64.14 2.05 1.23 1.23c4.23-2.86 3.95-7.91 7.91-7.91s3.68 5.05 7.91 7.91";

const TOOL_MARKS: Readonly<Record<string, ToolMarkSpec>> = {
  "claude-code": { title: siClaude.title, hex: siClaude.hex, paths: [siClaude.path] },
  codex: { title: "OpenAI", hex: "000000", paths: [OPENAI_PATH] },
  pi: { title: siPi.title, hex: siPi.hex, paths: [siPi.path] },
  opencode: { title: siOpencode.title, hex: siOpencode.hex, paths: [siOpencode.path] },
  grok: { title: "Grok", hex: "000000", paths: GROK_PATHS },
  antigravity: { title: "Antigravity", hex: "4285F4", paths: [ANTIGRAVITY_PATH] },
};

function displayFill(hex: string): string {
  const h = hex.replace("#", "");
  const r = parseInt(h.slice(0, 2), 16);
  const g = parseInt(h.slice(2, 4), 16);
  const b = parseInt(h.slice(4, 6), 16);
  const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
  return Number.isNaN(lum) || lum < 0.4 ? THEME_INK : `#${h}`;
}

export function hasToolMark(id: string): boolean {
  return id in TOOL_MARKS;
}

export function ToolMark({
  id,
  size = 16,
  className,
}: {
  id: string;
  size?: number;
  className?: string;
}) {
  const mark = TOOL_MARKS[id];
  if (!mark) return null;
  const fill = displayFill(mark.hex);
  const tone = fill === THEME_INK ? "text-zinc-100" : undefined;
  const cls = [tone, className].filter(Boolean).join(" ") || undefined;
  return (
    <svg
      aria-hidden="true"
      data-tool-mark={id}
      viewBox="0 0 24 24"
      width={size}
      height={size}
      fill={fill}
      className={cls}
    >
      {mark.paths.map((d, i) => (
        <path key={i} d={d} />
      ))}
    </svg>
  );
}
