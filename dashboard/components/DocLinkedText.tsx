"use client";

/**
 * The figures of a document Iron Jarvis wrote, drawn as presses (idea 30,
 * phase 30-c; lib/docLinks.ts). Words stay words; each linked figure is the
 * same press a figure in a reply is (components/SourceLink), in the darker
 * blue a white page needs. A press here never selects the canvas block it
 * sits in.
 */
import { Fragment, type ReactNode, type SyntheticEvent } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { SourceLink } from "@/components/SourceLink";
import { allowedHref, linkPieces, type DocLink } from "@/lib/docLinks";
import { safeExternalUrl } from "@/lib/safeExternalUrl";

const DOC_CTRL_RE = /[\u0000-\u001f\u007f]/;
const DOC_ENCODED_UNSAFE_RE = /%(?:5[cC]|0[0-9a-fA-F]|1[0-9a-fA-F]|7[fF])/;

function classifyDocHref(raw: string | undefined): { href: string; external: boolean } | null {
  if (!raw || DOC_CTRL_RE.test(raw)) return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (trimmed.startsWith("#")) {
    return trimmed.includes("\\") || DOC_ENCODED_UNSAFE_RE.test(trimmed)
      ? null
      : { href: trimmed, external: false };
  }
  if (trimmed.startsWith("/")) {
    return trimmed.startsWith("//") || trimmed.includes("\\") || DOC_ENCODED_UNSAFE_RE.test(trimmed)
      ? null
      : { href: trimmed, external: false };
  }
  const safe = safeExternalUrl(trimmed);
  return safe ? { href: safe, external: true } : null;
}

function stop(e: SyntheticEvent) {
  e.stopPropagation();
}

/** A plain press on a figure is the figure's own; a drag that highlights
 *  words and ends on it still reaches the canvas, which selects them. */
function stopIfPress(e: SyntheticEvent) {
  const sel = typeof window !== "undefined" ? window.getSelection() : null;
  if (!sel || sel.isCollapsed) e.stopPropagation();
}

/** One linked figure: the press, kept out of the canvas's own presses.
 *  `dark` when it sits on the dark panel (a sheet or a text file in the
 *  preview), not on a white page. */
export function DocFigure({ ids, children, dark }: { ids: string[]; children: ReactNode; dark?: boolean }) {
  return (
    <span onClick={stop} onMouseUp={stopIfPress} data-testid="doc-figure">
      <SourceLink target={{ none: false, ids }} tone={dark ? undefined : "page"}>
        {children}
      </SourceLink>
    </span>
  );
}

/** `text` with the figures of `links` drawn as presses. */
export function DocLinkedText({ text, links, dark }: { text: string; links: DocLink[]; dark?: boolean }) {
  if (!links.length) return <>{text}</>;
  return (
    <>
      {linkPieces(text, links).map((p, i) =>
        typeof p === "string" ? (
          <Fragment key={i}>{p}</Fragment>
        ) : (
          <DocFigure key={i} ids={p.ids} dark={dark}>
            {p.text}
          </DocFigure>
        ),
      )}
    </>
  );
}

/** A markdown link in text the daemon linked: a press when its ids are ones
 *  the daemon gave for this document, words when the file itself held it,
 *  an ordinary link otherwise. */
export function docMarkdownLink(allowed: Set<string>) {
  return function DocMarkdownLink({ href, children }: { href?: string; children?: ReactNode }) {
    const place = allowedHref(href, allowed);
    if (place && !place.none) return <DocFigure ids={place.ids}>{children}</DocFigure>;
    const trimmed = typeof href === "string" ? href.trim() : "";
    if (trimmed.startsWith("#source/") || trimmed.startsWith("#excel/")) return <>{children}</>;
    const resolved = classifyDocHref(href);
    if (!resolved) return <>{children}</>;
    if (resolved.external) {
      return (
        <a href={resolved.href} target="_blank" rel="noopener noreferrer">
          {children}
        </a>
      );
    }
    return <a href={resolved.href}>{children}</a>;
  };
}

/** Markdown the daemon linked, drawn with its figures as presses. */
export function DocLinkedMarkdown({
  text,
  allowed,
  components,
  urlTransform,
}: {
  text: string;
  allowed: Set<string>;
  components?: Record<string, unknown>;
  urlTransform?: (url: string, key: string) => string;
}) {
  return (
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      components={{ ...(components ?? {}), a: docMarkdownLink(allowed) } as never}
      urlTransform={urlTransform}
    >
      {text}
    </ReactMarkdown>
  );
}
