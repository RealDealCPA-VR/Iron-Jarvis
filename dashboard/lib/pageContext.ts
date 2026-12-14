/**
 * "Ask Jarvis about this page" (v1.325.0) — the pure half.
 *
 * THE NEED: the user is standing on a page (Usage, a session, Settings) and
 * wants to ask about what is IN FRONT OF THEM — "what does this mean", "why is
 * this red". Chat cannot see another page, so the palette captures the page's
 * readable text at the moment of the press, hands it to the chat page through
 * sessionStorage, and the chat page sends it with that turn as `page_context`
 * (the daemon fences it as untrusted data, like a web page's text).
 *
 * WHAT IS CAPTURED, and what never is:
 *  - the page's own content: `#main-content` (MainContent, inside the layout's
 *    `<main>` scroll root), else `<main>`, else the body;
 *  - NEVER what the user is typing: input / textarea / select values and
 *    contenteditable regions are skipped whole (a half-written client email in
 *    a box is not "the page");
 *  - never the app's own chrome or overlays: anything marked
 *    `data-no-page-context`, dialogs (the palette itself, modals), `nav`,
 *    hidden / aria-hidden / inert parts, scripts and styles;
 *  - never a Build terminal's screen (`.xterm`): CLI output can hold keys;
 *  - at most `PAGE_CONTEXT_MAX_CHARS`, and a cut says so (`CUT_MARKER`).
 *
 * jsdom has no `innerText`, so this walks the DOM itself: text nodes in
 * document order, a line break around block elements, " | " between table
 * cells. The same walk runs in Chromium, so a test proves what ships.
 */

export interface PageContext {
  title: string;
  path: string;
  text: string;
}

/** The daemon's own bound on `page_context.text` (it truncates past this). */
export const PAGE_CONTEXT_MAX_CHARS = 12_000;
/** Bounds the daemon applies to the other two fields. */
export const PAGE_TITLE_MAX = 200;
export const PAGE_PATH_MAX = 300;
/** Appended when the page held more than the cap — the model is told it is
 *  reading part of the page, never left to assume it saw all of it. */
export const CUT_MARKER = "\n…(cut)";

/** sessionStorage key the palette writes and the chat page takes. */
export const PAGE_CONTEXT_KEY = "ij:page-context";
/** A stash older than this is stale — the user went somewhere else first. */
export const PAGE_CONTEXT_TTL_MS = 5 * 60 * 1000;
/** Where the palette sends the user; the chat page reads `?about=page`. */
export const ABOUT_PAGE_PARAM = "about";
export const ABOUT_PAGE_VALUE = "page";
export const ABOUT_PAGE_HREF = `/chat?${ABOUT_PAGE_PARAM}=${ABOUT_PAGE_VALUE}`;

/** The chat surface — `/` renders the chat page since v1.321.0. Kept equal to
 *  `components/AppSidebar.CHAT_PATHS` (pinned by page-context-v1325); not
 *  imported from there because the palette must not pull the sidebar in. */
export const CHAT_SURFACE_PATHS: readonly string[] = ["/", "/chat"];

/** True on the chat page — "about this page" is not offered there. */
export function isChatSurface(pathname: string): boolean {
  const p = (pathname || "/").replace(/\/+$/, "") || "/";
  return CHAT_SURFACE_PATHS.includes(p);
}

/** Skipped WHOLE — the element and everything inside it. */
const SKIP_SELECTOR = [
  "[data-no-page-context]",
  "[role='dialog']",
  "[role='alertdialog']",
  "[aria-modal='true']",
  "dialog",
  "nav",
  "[aria-hidden='true']",
  "[hidden]",
  "[inert]",
  "[contenteditable='']",
  "[contenteditable='true']",
  "[contenteditable='plaintext-only']",
  // A Build terminal's screen: CLI output can print tokens and keys, and the
  // pane has its own chat that already carries the pane (v1.280.0).
  ".xterm",
].join(",");

/** Never read: their text is code, values the user is typing, or a list of
 *  every option a select could hold. */
const SKIP_TAGS = new Set([
  "SCRIPT",
  "STYLE",
  "NOSCRIPT",
  "TEMPLATE",
  "INPUT",
  "TEXTAREA",
  "SELECT",
  "OPTION",
  "SVG",
  "CANVAS",
  "IFRAME",
  "OBJECT",
  "VIDEO",
  "AUDIO",
]);

/** Elements that start and end a line, so words from two blocks never weld. */
const BLOCK_TAGS = new Set([
  "ADDRESS", "ARTICLE", "ASIDE", "BLOCKQUOTE", "BR", "DD", "DETAILS", "DIV",
  "DL", "DT", "FIELDSET", "FIGCAPTION", "FIGURE", "FOOTER", "FORM", "H1", "H2",
  "H3", "H4", "H5", "H6", "HEADER", "HR", "LI", "MAIN", "OL", "P", "PRE",
  "SECTION", "SUMMARY", "TABLE", "TBODY", "TFOOT", "THEAD", "TR", "UL",
]);
const CELL_TAGS = new Set(["TD", "TH"]);

/** The walk stops collecting well past the cap, so a huge page (a 20k-row
 *  table) costs a bounded walk; the cut marker still tells the truth. */
const RAW_BUDGET = PAGE_CONTEXT_MAX_CHARS * 4;

function isHiddenByStyle(el: Element, win: Window | null): boolean {
  if (!win || typeof win.getComputedStyle !== "function") return false;
  try {
    const cs = win.getComputedStyle(el);
    return cs.display === "none" || cs.visibility === "hidden";
  } catch {
    return false;
  }
}

function skipElement(el: Element, win: Window | null): boolean {
  if (SKIP_TAGS.has(el.tagName.toUpperCase())) return true;
  try {
    if (el.matches(SKIP_SELECTOR)) return true;
  } catch {
    /* a selector the engine refuses must not cost the whole capture */
  }
  return isHiddenByStyle(el, win);
}

/** Collapse runs of spaces inside a line, trim each line, and keep ONE line
 *  break between blocks (the cap is spent on words, not on blank lines). */
export function collapseWhitespace(raw: string): string {
  return raw
    .replace(/[^\S\n]+/g, " ")
    .split("\n")
    .map((line) => line.trim())
    .join("\n")
    .replace(/\n{2,}/g, "\n")
    .trim();
}

/** Cut `text` to `max` characters INCLUDING the marker, never splitting a
 *  surrogate pair. Text within the cap comes back untouched unless `cut`
 *  says it was already shortened. */
export function capText(text: string, max = PAGE_CONTEXT_MAX_CHARS, cut = false): string {
  if (!cut && text.length <= max) return text;
  let head = text.slice(0, Math.max(0, max - CUT_MARKER.length));
  if (/[\uD800-\uDBFF]$/.test(head)) head = head.slice(0, -1);
  return head.trimEnd() + CUT_MARKER;
}

/** The page's readable text, in document order. Exported for tests. */
export function readableText(root: Element, win: Window | null = null): { text: string; overflow: boolean } {
  const out: string[] = [];
  let size = 0;
  let overflow = false;
  const push = (s: string) => {
    out.push(s);
    size += s.length;
    if (size > RAW_BUDGET) overflow = true;
  };
  const walk = (node: Node) => {
    if (overflow) return;
    if (node.nodeType === 3) {
      push((node as Text).data);
      return;
    }
    if (node.nodeType !== 1) return;
    const el = node as Element;
    if (skipElement(el, win)) return;
    const tag = el.tagName.toUpperCase();
    if (tag === "IMG") {
      const alt = (el.getAttribute("alt") || "").trim();
      if (alt) push(` ${alt} `);
      return;
    }
    const block = BLOCK_TAGS.has(tag);
    const cell = CELL_TAGS.has(tag);
    if (block) push("\n");
    if (cell && el.previousElementSibling && CELL_TAGS.has(el.previousElementSibling.tagName.toUpperCase())) {
      push(" | ");
    }
    for (let c = el.firstChild; c; c = c.nextSibling) walk(c);
    if (block) push("\n");
    else if (cell) push(" ");
  };
  for (let c = root.firstChild; c; c = c.nextSibling) walk(c);
  return { text: collapseWhitespace(out.join("")), overflow };
}

function clip(s: string, max: number): string {
  const t = s.replace(/\s+/g, " ").trim();
  return t.length > max ? `${t.slice(0, max - 1)}…` : t;
}

/** The scroll root's content: MainContent's `#main-content`, else `<main>`. */
function contentRoot(doc: Document): Element | null {
  return doc.getElementById("main-content") || doc.querySelector("main") || doc.body;
}

/** The page's own name: its h1 first (document.title can carry the bell's
 *  "(3)" count prefix, the h1 is what the user reads on screen), else the
 *  shell's `data-ij-title`, else the document's title. */
function pageTitle(doc: Document, root: Element | null): string {
  const h1 = (root && root.querySelector("h1")) || doc.querySelector("h1");
  const title = clip(h1?.textContent || "", PAGE_TITLE_MAX);
  if (title) return title;
  return clip(doc.documentElement?.getAttribute("data-ij-title") || doc.title || "", PAGE_TITLE_MAX);
}

/**
 * Capture the page the user is looking at. Never throws: a page that cannot
 * be read comes back with empty text (the daemon injects nothing for it).
 */
export function capturePageContext(doc: Document = document): PageContext {
  let path = "";
  let title = "";
  let text = "";
  try {
    const win = doc.defaultView;
    path = clip(win?.location?.pathname || "", PAGE_PATH_MAX);
    const root = contentRoot(doc);
    title = pageTitle(doc, root);
    if (root) {
      const { text: body, overflow } = readableText(root, win);
      // A walk that stopped early is a cut even when what it kept is short
      // (a page that is mostly whitespace collapses below the cap).
      text = capText(body, PAGE_CONTEXT_MAX_CHARS, overflow);
    }
  } catch {
    /* a page that cannot be read is an empty capture, never a throw */
  }
  return { title, path, text };
}

/* ------------------------------------------------------------------------ *
 * Point at a thing on the page (next leaps 38-c, R5.32)
 * ------------------------------------------------------------------------ */

/**
 * What Chat beside's **Point** sends about the ONE thing the user clicked:
 * the shape the browser add-on's "Point at it" already sends
 * (`schemas.PointedElement`), without what only a web page has (a tab, a css
 * selector); the turn body adds `dashboard: true`. Read with the SAME skip
 * rules as the page capture above, so it is never a field's value, never
 * what is typed in a box, never this panel, a dialog, the sidebar or a
 * terminal's screen.
 */
export interface PointedThing {
  /** The page's own name (its h1), as the page capture reads it. */
  title: string;
  /** The page's path ("/schedules"). */
  url: string;
  role: string;
  name: string;
  tag: string;
  /** A field's declared TYPE ("text", "password"): never what is in it. */
  input_type: string;
  /** The visible text of the thing, outside any field. */
  text: string;
}

/** The daemon's bounds (`schemas.POINTED_SHORT_CHARS`, `_NAME_`, `_TEXT_`). */
export const POINTED_SHORT_MAX = 40;
export const POINTED_NAME_MAX = 200;
export const POINTED_TEXT_MAX = 300;

/** On a page's own record row that is drawn as a plain block, neither a
 *  table row nor a list item: a rule on Rules, a schedule in Rules' "At a
 *  time" card, a setting on Settings. A click inside it means that row, not
 *  the card it sits in (leap-38c-point-rows pins each, on the real page). */
export const ROW_ATTR = "data-ij-row";
/** On the part of a row that holds its name (a rule's name, a setting's
 *  label): the row is named by the words that part holds itself, never by a
 *  tag beside them ("protected", "after a restart"). */
export const ROW_NAME_ATTR = "data-ij-row-name";

/** A row or a card: what a click inside one means. A table's header row is
 *  not a row of the list (`meantElement` steps past it). */
const THING_SELECTOR = [
  "tr",
  "[role='row']",
  "li",
  "[role='listitem']",
  "article",
  "[role='article']",
  `[${ROW_ATTR}]`,
  // components/ui.Card: every card on a page is this section.
  ".card-surface",
].join(",");

/** A control: what a click means when it is in no row or card. */
const CONTROL_SELECTOR = [
  "button",
  "a[href]",
  "summary",
  "input",
  "select",
  "textarea",
  "[role='button']",
  "[role='link']",
  "[role='tab']",
  "[role='menuitem']",
  "[role='checkbox']",
  "[role='switch']",
  "[role='radio']",
  "[role='option']",
].join(",");

/** Fields: their value is what the user typed or chose, and is never read. */
const FIELD_TAGS = new Set(["INPUT", "SELECT", "TEXTAREA"]);

/** Roles a tag has without a `role` attribute (what a reader would say). */
const IMPLICIT_ROLES: Record<string, string> = {
  TR: "row",
  LI: "listitem",
  ARTICLE: "article",
  BUTTON: "button",
  SUMMARY: "button",
  SELECT: "combobox",
  TEXTAREA: "textbox",
  H1: "heading",
  H2: "heading",
  H3: "heading",
  H4: "heading",
  H5: "heading",
  H6: "heading",
  TABLE: "table",
  TD: "cell",
  TH: "columnheader",
  P: "paragraph",
  UL: "list",
  OL: "list",
  FORM: "form",
  SECTION: "region",
};

/** Inside `root`, and not `root` itself (pointing at the whole page is
 *  "about this page", which every message already carries). */
function within(root: Element, el: Element): boolean {
  return el !== root && root.contains(el);
}

/** In a part the page capture never reads (this panel, a dialog, the
 *  sidebar, a box being typed in, a hidden part, a terminal's screen). */
function inSkippedPart(el: Element): boolean {
  try {
    return el.closest(SKIP_SELECTOR) !== null;
  } catch {
    return true;
  }
}

function fieldType(el: Element): string {
  const tag = el.tagName.toUpperCase();
  if (tag === "INPUT") return (el.getAttribute("type") || "text").trim().toLowerCase() || "text";
  return tag.toLowerCase();
}

/** One line, runs of space collapsed, cut to `max` with "…". */
function flatCap(raw: string, max: number): string {
  const t = (raw || "").replace(/\s+/g, " ").trim();
  return t.length > max ? `${t.slice(0, max - 1)}…` : t;
}

function firstLine(raw: string): string {
  for (const line of (raw || "").split("\n")) {
    const t = line.trim();
    if (t) return t;
  }
  return "";
}

/** The readable text of one element, by the page capture's own walk (fields,
 *  hidden parts and the panel skipped). "" for a part the walk skips. */
function textOf(el: Element, win: Window | null): string {
  if (skipElement(el, win)) return "";
  return readableText(el, win).text;
}

/** The element holding the first words of `el`, by the page capture's own
 *  skip rules. A row's first cell often stacks a name over a line about it
 *  in inline elements ("Monday backup" over "Back up the shared folder"),
 *  and the name is the first of them. H-33 (38-c's validator): `el` ITSELF
 *  is checked too: a row's first cell that is skipped (`aria-hidden`,
 *  `hidden`, `display: none`, `data-no-page-context`) never names the row,
 *  so words inside it (a code, say) are never read through its children. */
function firstWordsOwner(el: Element, win: Window | null): Element | null {
  if (skipElement(el, win)) return null;
  for (let c = el.firstChild; c; c = c.nextSibling) {
    if (c.nodeType === 3) {
      if ((c as Text).data.trim()) return el;
      continue;
    }
    if (c.nodeType !== 1 || skipElement(c as Element, win)) continue;
    const found = firstWordsOwner(c as Element, win);
    if (found) return found;
  }
  return null;
}

/** The first words of `el`: the first line of the element holding them. */
function firstWords(el: Element, win: Window | null): string {
  const owner = firstWordsOwner(el, win);
  return owner ? firstLine(textOf(owner, win)) : "";
}

/** The name a page wrote for a row (`ROW_NAME_ATTR` inside `el`, and not
 *  inside a row within it): the words that part holds itself, outside the
 *  tags drawn beside them, else its first words. "" when there is none. */
function markedName(el: Element, win: Window | null): string {
  for (const part of Array.from(el.querySelectorAll(`[${ROW_NAME_ATTR}]`))) {
    if (part.closest(THING_SELECTOR) !== el || inSkippedPart(part) || skipElement(part, win)) continue;
    const own = Array.from(part.childNodes)
      .filter((n) => n.nodeType === 3)
      .map((n) => (n as Text).data)
      .join(" ")
      .replace(/\s+/g, " ")
      .trim();
    const t = own || firstWords(part, win);
    if (t) return t;
  }
  return "";
}

function roleOf(el: Element): string {
  const explicit = (el.getAttribute("role") || "").trim().split(/\s+/)[0] || "";
  if (explicit) return explicit;
  if (el.hasAttribute(ROW_ATTR)) return "row";
  if (el.classList.contains("card-surface")) return "card";
  const tag = el.tagName.toUpperCase();
  if (tag === "INPUT") {
    const t = fieldType(el);
    if (t === "checkbox" || t === "radio") return t;
    if (t === "range") return "slider";
    if (t === "button" || t === "submit" || t === "reset" || t === "image") return "button";
    return "textbox";
  }
  if (tag === "A") return el.hasAttribute("href") ? "link" : "";
  return IMPLICIT_ROLES[tag] ?? "";
}

function labelFor(el: Element, doc: Document): Element | null {
  const id = el.getAttribute("id");
  if (id) {
    for (const label of Array.from(doc.querySelectorAll("label"))) {
      if (label.getAttribute("for") === id) return label;
    }
  }
  return el.closest("label");
}

/** Its accessible name, as a reader would say it, from what the PAGE wrote:
 *  `aria-label`, the text `aria-labelledby` names, a field's label, the part
 *  a row marks as its name (`ROW_NAME_ATTR`), a card's heading, the first
 *  words of a row's first cell, else its first words. Never a value. */
function nameOf(el: Element, doc: Document, win: Window | null): string {
  const aria = (el.getAttribute("aria-label") || "").trim();
  if (aria) return aria;
  const by = (el.getAttribute("aria-labelledby") || "").trim();
  if (by) {
    const words = by
      .split(/\s+/)
      .map((id) => doc.getElementById(id))
      .filter((x): x is HTMLElement => !!x && !FIELD_TAGS.has(x.tagName.toUpperCase()) && !inSkippedPart(x))
      .map((x) => firstLine(textOf(x, win)))
      .filter(Boolean)
      .join(" ");
    if (words) return words;
  }
  const tag = el.tagName.toUpperCase();
  if (FIELD_TAGS.has(tag)) {
    // A field is named by its label, never by what is in it.
    const label = labelFor(el, doc);
    return label && !inSkippedPart(label) ? firstLine(textOf(label, win)) : "";
  }
  const marked = markedName(el, win);
  if (marked) return marked;
  if (tag === "TR") {
    for (const cell of Array.from(el.children)) {
      if (!CELL_TAGS.has(cell.tagName.toUpperCase())) continue;
      const t = firstWords(cell, win);
      if (t) return t;
    }
  } else {
    const heading = el.querySelector("h1, h2, h3, h4, h5, h6, [role='heading']");
    if (heading && !inSkippedPart(heading)) {
      const t = firstLine(textOf(heading, win));
      if (t) return t;
    }
  }
  return firstWords(el, win) || (el.getAttribute("title") || "").trim();
}

/** Only how a control or a row LOOKS, hidden from a screen reader: an icon
 *  (lucide marks every icon it draws `aria-hidden`), a switch's knob. The
 *  page capture skips it (`SKIP_SELECTOR`), but a press lands on it. */
function isDecoration(el: Element): boolean {
  try {
    return el.matches("[aria-hidden='true']");
  } catch {
    return false;
  }
}

/**
 * The part a press on `node` lands on, as the page means it: out of every
 * `aria-hidden` part around it (an icon and its paths, a knob and its dot)
 * to the element around the outermost one. A press on a row's trash icon is
 * a press on its button, so it means that row like any press on the button.
 * Null for no element.
 */
function pressedPart(node: Node | null): Element | null {
  const start = node && node.nodeType === 3 ? node.parentElement : (node as Element | null);
  if (!start || start.nodeType !== 1) return null;
  let part: Element = start;
  for (let a: Element | null = start; a; a = a.parentElement) {
    if (isDecoration(a) && a.parentElement) part = a.parentElement;
  }
  return part;
}

/**
 * The element a click on `node` means on an Iron Jarvis page: the nearest
 * ROW or CARD around it (a click on a schedule's name, or on the icon of a
 * button in its row, means its row), else the nearest control, else the
 * nearest block. Decided from `pressedPart` (out of any icon or knob first).
 * Null when it is outside the page's content (`#main-content`), inside a
 * part the page capture never reads (this panel, a dialog, the sidebar, a
 * box being typed in, a hidden part, a terminal's screen), or the whole page
 * itself. Never throws.
 */
export function meantElement(node: Node | null, doc: Document = document): Element | null {
  try {
    const start = pressedPart(node);
    if (!start) return null;
    const root = contentRoot(doc);
    if (!root || !within(root, start) || inSkippedPart(start)) return null;
    let thing = start.closest(THING_SELECTOR);
    while (thing && thing.tagName.toUpperCase() === "TR" && thing.parentElement?.tagName.toUpperCase() === "THEAD") {
      thing = thing.parentElement.closest(THING_SELECTOR);
    }
    if (thing && within(root, thing)) return thing;
    const control = start.closest(CONTROL_SELECTOR);
    if (control && within(root, control)) return control;
    for (let el: Element | null = start; el && el !== root; el = el.parentElement) {
      const tag = el.tagName.toUpperCase();
      if (BLOCK_TAGS.has(tag) || CELL_TAGS.has(tag)) return el;
    }
    return null;
  } catch {
    return null;
  }
}

/** The parts of the page's content a press or a key still reaches while
 *  pointing: a dialog over the page, and a box being typed in. */
const PASSING_SELECTOR = [
  "[role='dialog']",
  "[role='alertdialog']",
  "[aria-modal='true']",
  "dialog",
  "[contenteditable='']",
  "[contenteditable='true']",
  "[contenteditable='plaintext-only']",
].join(",");

/**
 * True when `node` is part of the page's content (`#main-content`, its own
 * empty space included) and not in a dialog or a box being typed in. A pick
 * keeps every press and key there from the page even when `meantElement`
 * cannot take it (a nav inside the page, a terminal's screen, the content's
 * own padding): what the page would have done never happens. True when it
 * cannot tell (it fails closed).
 */
export function onPageContent(node: Node | null, doc: Document = document): boolean {
  try {
    const el = node && node.nodeType === 3 ? node.parentElement : (node as Element | null);
    if (!el || el.nodeType !== 1) return false;
    const root = contentRoot(doc);
    if (!root || !root.contains(el)) return false;
    return el.closest(PASSING_SELECTOR) === null;
  } catch {
    return true;
  }
}

/**
 * True when `node` is the scroll root around the page's content: the
 * shell's `<main>` (or a part inside it) that holds `#main-content`. Its
 * scrollbar is outside the content, so a press on the scrollbar lands here.
 * A pick lets that press through untouched (the scrollbar still scrolls) and
 * goes on: it is neither a pick nor a press that leaves the page. False for
 * the content itself, for anything beside it in `<main>` (a banner above the
 * page), and outside `<main>`.
 */
export function aroundPageContent(node: Node | null, doc: Document = document): boolean {
  try {
    const el = node && node.nodeType === 3 ? node.parentElement : (node as Element | null);
    if (!el || el.nodeType !== 1) return false;
    const root = contentRoot(doc);
    if (!root || el === root || !el.contains(root)) return false;
    return el.closest("main") !== null;
  } catch {
    return false;
  }
}

/**
 * What is sent about one pointed thing, or null when there is nothing to say
 * (or it is not part of the page's content). The same skip rules as the page
 * capture: a field is described by its role, its label and its TYPE, never
 * its value; a row's text leaves out every box in it. Every field is cut to
 * the daemon's bound. Never throws.
 */
export function pointedFrom(el: Element | null, doc: Document = document): PointedThing | null {
  if (!el) return null;
  try {
    const root = contentRoot(doc);
    if (!root || !within(root, el) || inSkippedPart(el)) return null;
    const win = doc.defaultView;
    const tag = el.tagName.toUpperCase();
    const field = FIELD_TAGS.has(tag);
    const role = flatCap(roleOf(el), POINTED_SHORT_MAX);
    const name = flatCap(nameOf(el, doc, win), POINTED_NAME_MAX);
    const text = field ? "" : flatCap(textOf(el, win), POINTED_TEXT_MAX);
    if (!role && !name && !text) return null;
    return {
      title: pageTitle(doc, root),
      url: clip(win?.location?.pathname || "", PAGE_PATH_MAX),
      role,
      name,
      tag: flatCap(tag.toLowerCase(), POINTED_SHORT_MAX),
      input_type: field ? flatCap(fieldType(el), POINTED_SHORT_MAX) : "",
      text,
    };
  } catch {
    return null;
  }
}

interface Stashed {
  ctx: PageContext;
  at: number;
}

function storage(): Storage | null {
  try {
    return typeof window !== "undefined" ? window.sessionStorage : null;
  } catch {
    return null;
  }
}

/** Hand a capture to the chat page. False when the browser refused storage
 *  (the chat page then simply finds nothing to take). */
export function stashPageContext(ctx: PageContext, now: number = Date.now()): boolean {
  const s = storage();
  if (!s) return false;
  try {
    s.setItem(PAGE_CONTEXT_KEY, JSON.stringify({ ctx, at: now } satisfies Stashed));
    return true;
  } catch {
    return false;
  }
}

/** Read AND remove the stash (one landing, one use). Stale (older than
 *  `PAGE_CONTEXT_TTL_MS`), malformed or absent → null. The fields are
 *  re-bounded here: sessionStorage is writable by anything on the page. */
export function takePageContext(now: number = Date.now()): PageContext | null {
  const s = storage();
  if (!s) return null;
  let raw: string | null = null;
  try {
    raw = s.getItem(PAGE_CONTEXT_KEY);
    s.removeItem(PAGE_CONTEXT_KEY);
  } catch {
    return null;
  }
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as Partial<Stashed> | null;
    const at = typeof parsed?.at === "number" ? parsed.at : NaN;
    if (!Number.isFinite(at) || now - at > PAGE_CONTEXT_TTL_MS || at - now > 60_000) return null;
    const ctx = parsed?.ctx as Partial<PageContext> | undefined;
    if (!ctx || typeof ctx !== "object") return null;
    const str = (v: unknown) => (typeof v === "string" ? v : "");
    return {
      title: clip(str(ctx.title), PAGE_TITLE_MAX),
      path: clip(str(ctx.path), PAGE_PATH_MAX),
      text: capText(str(ctx.text)),
    };
  } catch {
    return null;
  }
}
