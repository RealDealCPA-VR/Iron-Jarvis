/**
 * POINT (next leaps 38-c, R5.32 of the build-out plan): in Chat beside, the
 * user presses **Point**, then clicks ONE row or card on the page; their
 * next message is about that thing ("why did this one fail?"). This is the
 * DOM half, the pick itself; the panel (components/ChatBesidePanel.tsx)
 * draws the press, the line while it waits and the chip after it.
 *
 * WHILE A PICK RUNS
 *  - a press on the page's content (`#main-content`) goes to Iron Jarvis,
 *    never to the page: every pointer and mouse event there is swallowed in
 *    the CAPTURE phase on the window, before React's root sees it, so
 *    pointing at "Delete" (or at its icon, or at a switch's knob) deletes
 *    nothing and a tile is not dragged. A touch's start and end there are
 *    kept from the page too (so a long press drags no tile) but not
 *    cancelled, so the tap still sends its click. The click picks
 *    `meantElement` (the row or card around it). A press there that it
 *    cannot pick (a nav inside the page, a terminal's screen, the content's
 *    own padding) is swallowed too and the pick goes on (`onPageContent`:
 *    it fails closed);
 *  - a press on the scroll root around the content (`<main>`, where a press
 *    on its scrollbar lands: `aroundPageContent`) goes through untouched, so
 *    the scrollbar scrolls, and the pick goes on;
 *  - Enter or Space on a focused part of the page picks it the same way
 *    (the keyboard's way to point), and neither the key nor its release
 *    reaches the page; in a box being typed in (a text box, a text area, a
 *    contenteditable) keys pass. A check box, a radio, a list to choose
 *    from or a button is pressed, not typed in: it is pointed at;
 *  - the row under the pointer (or the focus) is outlined by one box that
 *    takes no pointer events and is never part of the page capture;
 *  - a press outside the page's content (the sidebar, the title bar), or in
 *    a dialog or a box being typed in, goes through untouched and ENDS the
 *    pick; the panel's own parts (`own`) are never touched;
 *  - Esc, a minute with no pick, or `stop()` end it.
 *
 * THE REST OF THE GESTURE (review round 4: a pick ended on the first click,
 * so the second click of a double click paused a schedule or ran a workflow
 * again): after a click picks, the page still gets none of that gesture's
 * later presses (the second and third click of a double or triple click,
 * the `dblclick`, a second tap) until a press that starts a new one (a
 * mouse press, release or click counted 0 or 1 by the browser's `detail`), a
 * press outside the page's content, the next pick, `stop()`, or
 * `POINT_SETTLE_MS` with no press on the page (`settle`). A key the pick
 * took (Enter, Space, Esc), held down, keeps its repeats and its release from
 * the page and from the panel until its release, wherever the focus went
 * (`holdKey`: a held Enter would otherwise press the button again, or send
 * the message from the box that took the focus). While a pick runs or
 * settles a frame inside the page (an app's preview) takes no clicks
 * (`globals.css`): a click there lands on the page, where the pick reads it.
 *
 * The dashboard is Iron Jarvis's own page: no other party's script runs in
 * it, so unlike the browser add-on's picker (content/picker.ts) a press is
 * not checked for `isTrusted`. A pick only fills the chip the user sees;
 * nothing is sent until they send their message.
 *
 * What is sent about a pick is `pageContext.pointedFrom`: never a field's
 * value.
 */

import { aroundPageContent, meantElement, onPageContent, pointedFrom, type PointedThing } from "@/lib/pageContext";

/** A pick left waiting gives the page its clicks back after a minute (the
 *  add-on's picker waits as long). */
export const POINT_TIMEOUT_MS = 60_000;

/** On `<html>` while a pick runs: globals.css shows a crosshair over the page. */
export const POINTING_ATTR = "data-ij-pointing";

/** On `<html>` while the rest of a picking click's gesture is kept from the
 *  page (`settle`): globals.css keeps a frame in the page from taking it. */
export const SETTLING_ATTR = "data-ij-point-settling";

/** After a click picks, how long the rest of its gesture is kept from the
 *  page with no press on the page; each press kept starts it again. Longer
 *  than the longest double-click time Windows can be set to (900 ms), so the
 *  second click of a slow double click is still kept. */
export const POINT_SETTLE_MS = 1_000;

/** Why a pick ended. */
export type PointEnd = "picked" | "cancelled" | "left" | "timeout" | "stopped";

/** Pointer and mouse events a pick swallows over the page (a press, its
 *  release, its click, a double click, a middle click, a right click). */
const PRESS_EVENTS = [
  "pointerdown",
  "pointerup",
  "mousedown",
  "mouseup",
  "click",
  "dblclick",
  "auxclick",
  "contextmenu",
] as const;

/** A touch's start and end over the page: kept from the page (a long press
 *  on a Build › Code card would start dnd-kit's TouchSensor drag) but never
 *  cancelled, so the tap still scrolls and still sends its click, which
 *  picks. */
const TOUCH_EVENTS = ["touchstart", "touchend"] as const;

/** The press that ends a pick when it lands where the pick cannot take it. */
const LEAVING_EVENTS = new Set<string>(["pointerdown", "mousedown"]);

/** The presses that carry the browser's click count (`detail`): counted 0 or
 *  1, they start a new gesture, so the settle after a pick ends there. A
 *  `pointerdown` or `pointerup` does not say (a browser may give it 0), and a
 *  `dblclick` is always the rest of one. */
const COUNTED_EVENTS = new Set<string>(["mousedown", "mouseup", "click", "auxclick"]);

/** The settle in progress, if any: the next pick ends it. */
let settling: (() => void) | null = null;

/** The input types a user TYPES in (a missing or unknown type is "text"). A
 *  check box, a radio, a button, a file or a colour box is pressed. */
const TYPED_INPUTS = new Set([
  "text",
  "search",
  "email",
  "url",
  "tel",
  "password",
  "number",
  "date",
  "datetime-local",
  "month",
  "week",
  "time",
]);

/** A box being typed in: its keys are the user's typing, never a pick. */
function isTyping(el: Element | null): boolean {
  if (!el) return false;
  const tag = el.tagName.toUpperCase();
  if (tag === "INPUT") return TYPED_INPUTS.has(((el as HTMLInputElement).type || "text").toLowerCase());
  if (tag === "TEXTAREA") return true;
  return (
    (el as HTMLElement).isContentEditable === true ||
    el.closest("[contenteditable='true'],[contenteditable=''],[contenteditable='plaintext-only']") !== null
  );
}

type Box = { left: number; top: number; right: number; bottom: number };

/** The overflow values that cut off what does not fit. */
const CLIPS = new Set(["hidden", "auto", "scroll", "clip", "overlay"]);

/** The part of `el` the page shows: its box cut by every ancestor that clips
 *  what overflows it (a table that scrolls sideways inside its card) and by
 *  the window. Null when none of it shows; a box with no size at all (a page
 *  not laid out) is kept as it is. */
export function shownRect(el: Element, doc: Document = document): Box | null {
  const b = el.getBoundingClientRect();
  const r: Box = { left: b.left, top: b.top, right: b.right, bottom: b.bottom };
  if (b.width <= 0 && b.height <= 0) return r;
  const win = doc.defaultView;
  for (let a = el.parentElement; a && a !== doc.documentElement && a !== doc.body; a = a.parentElement) {
    const cs = win?.getComputedStyle(a);
    if (!cs) break;
    const clipsX = CLIPS.has(cs.overflowX);
    const clipsY = CLIPS.has(cs.overflowY);
    if (!clipsX && !clipsY) continue;
    const c = a.getBoundingClientRect();
    if (clipsX) {
      r.left = Math.max(r.left, c.left);
      r.right = Math.min(r.right, c.right);
    }
    if (clipsY) {
      r.top = Math.max(r.top, c.top);
      r.bottom = Math.min(r.bottom, c.bottom);
    }
  }
  if (win) {
    r.left = Math.max(r.left, 0);
    r.top = Math.max(r.top, 0);
    r.right = Math.min(r.right, win.innerWidth);
    r.bottom = Math.min(r.bottom, win.innerHeight);
  }
  return r.right > r.left && r.bottom > r.top ? r : null;
}

/**
 * Start a pick. Returns `stop()` (idempotent): it ends the pick, and the
 * settle after one. `onPick` gets what is sent about the picked thing;
 * `onEnd` is called once, whatever ended it.
 */
export function startPointing(opts: {
  /** The panel's own elements: their events are never touched. */
  own: () => readonly (Element | null | undefined)[];
  onPick: (thing: PointedThing) => void;
  onEnd: (why: PointEnd) => void;
  doc?: Document;
  timeoutMs?: number;
  settleMs?: number;
}): () => void {
  // A new pick takes over from the rest of the last one's gesture.
  settling?.();
  const doc = opts.doc ?? document;
  const win = doc.defaultView;
  if (!win) {
    opts.onEnd("stopped");
    return () => {};
  }
  let ended = false;
  let shown: Element | null = null;
  let endSettle: (() => void) | null = null;

  const box = doc.createElement("div");
  box.setAttribute("data-no-page-context", "");
  box.setAttribute("aria-hidden", "true");
  box.setAttribute("data-testid", "beside-point-box");
  Object.assign(box.style, {
    position: "fixed",
    display: "none",
    pointerEvents: "none",
    zIndex: "2147483646",
    border: "2px solid rgb(var(--accent-rgb, 34 211 238))",
    borderRadius: "8px",
    background: "rgb(var(--accent-rgb, 34 211 238) / 0.08)",
  } satisfies Partial<CSSStyleDeclaration>);
  doc.body.appendChild(box);

  const ownTarget = (t: EventTarget | null): boolean => {
    if (!t || !(t as Node).nodeType) return false;
    return opts.own().some((o) => !!o && o.contains(t as Node));
  };

  const outline = (el: Element | null) => {
    shown = el;
    const r = el ? shownRect(el, doc) : null;
    if (!r) {
      box.style.display = "none";
      return;
    }
    Object.assign(box.style, {
      display: "block",
      left: `${r.left - 3}px`,
      top: `${r.top - 3}px`,
      width: `${r.right - r.left + 6}px`,
      height: `${r.bottom - r.top + 6}px`,
    });
  };

  const swallow = (e: Event) => {
    e.preventDefault();
    e.stopImmediatePropagation();
  };

  const pick = (el: Element): boolean => {
    const thing = pointedFrom(el, doc);
    if (!thing) return false;
    opts.onPick(thing);
    end("picked");
    return true;
  };

  /** The page's content, where a pick (and its settle) keeps every press. */
  const onThePage = (t: EventTarget | null): boolean => {
    const node = t as Node | null;
    return meantElement(node, doc) !== null || onPageContent(node, doc);
  };

  /** After a click picks: the rest of its gesture (a double or triple
   *  click's later presses, the `dblclick`, a second tap) is kept from the
   *  page too, until a press that starts a new gesture, a press outside the
   *  page, the next pick, `stop()`, or `POINT_SETTLE_MS` with no press. */
  const settle = () => {
    const ms = opts.settleMs ?? POINT_SETTLE_MS;
    let quiet = setTimeout(done, ms);
    let over = false;
    function done() {
      if (over) return;
      over = true;
      clearTimeout(quiet);
      for (const type of PRESS_EVENTS) win!.removeEventListener(type, onSettlePress, true);
      for (const type of TOUCH_EVENTS) win!.removeEventListener(type, onSettlePress, true);
      doc.documentElement.removeAttribute(SETTLING_ATTR);
      if (settling === done) settling = null;
      if (endSettle === done) endSettle = null;
    }
    function onSettlePress(e: Event) {
      if (ownTarget(e.target)) return;
      if (!onThePage(e.target)) {
        // Not the page: the press goes where it was going, and one that
        // leaves (not the scrollbar around the page) starts a new gesture.
        if (LEAVING_EVENTS.has(e.type) && !aroundPageContent(e.target as Node | null, doc)) done();
        return;
      }
      if (COUNTED_EVENTS.has(e.type) && (e as MouseEvent).detail <= 1) {
        // Counted once: a new gesture. The page has it.
        done();
        return;
      }
      // A touch is never cancelled (the listener is passive), as in the pick.
      if ((TOUCH_EVENTS as readonly string[]).includes(e.type)) e.stopImmediatePropagation();
      else swallow(e);
      clearTimeout(quiet);
      quiet = setTimeout(done, ms);
    }
    for (const type of PRESS_EVENTS) win!.addEventListener(type, onSettlePress, true);
    for (const type of TOUCH_EVENTS) win!.addEventListener(type, onSettlePress, { capture: true, passive: true });
    doc.documentElement.setAttribute(SETTLING_ATTR, "");
    settling = done;
    endSettle = done;
  };

  /** Keys the pick took and that are still held: `holdKey` keeps each one's
   *  repeats and its release from the page and the panel (wherever the focus
   *  went) until its release, a fresh press of it, or the window losing the
   *  focus. */
  const held = new Map<string, () => void>();
  const holdKey = (key: string) => {
    if (held.has(key)) return;
    const onDown = (d: KeyboardEvent) => {
      if (d.key !== key) return;
      if (d.repeat) swallow(d);
      // Not a repeat: its release was missed (it is pressed again).
      else release();
    };
    const onUp = (u: KeyboardEvent) => {
      if (u.key !== key) return;
      swallow(u);
      release();
    };
    function release() {
      win!.removeEventListener("keydown", onDown, true);
      win!.removeEventListener("keyup", onUp, true);
      win!.removeEventListener("blur", release);
      held.delete(key);
    }
    held.set(key, release);
    win!.addEventListener("keydown", onDown, true);
    win!.addEventListener("keyup", onUp, true);
    win!.addEventListener("blur", release);
  };

  const onPress = (e: Event) => {
    if (ownTarget(e.target)) return;
    const meant = meantElement(e.target as Node | null, doc);
    if (meant) {
      swallow(e);
      if (e.type === "click" && pick(meant)) settle();
      return;
    }
    // On the page's content but nothing it can pick: the page still never
    // gets the press, and the pick goes on.
    if (onPageContent(e.target as Node | null, doc)) {
      swallow(e);
      return;
    }
    // The scroll root around the page (a press on its scrollbar): the press
    // goes to the scrollbar untouched, and the pick goes on.
    if (aroundPageContent(e.target as Node | null, doc)) return;
    // Not the page: the press goes where it was going.
    if (LEAVING_EVENTS.has(e.type)) end("left");
  };

  const onTouch = (e: Event) => {
    if (ownTarget(e.target)) return;
    const target = e.target as Node | null;
    if (meantElement(target, doc) || onPageContent(target, doc)) e.stopImmediatePropagation();
  };

  const onKey = (e: KeyboardEvent) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === "Escape") {
      swallow(e);
      // Held, its repeats would close the panel.
      holdKey(e.key);
      end("cancelled");
      return;
    }
    if (e.key !== "Enter" && e.key !== " ") return;
    const target = e.target as Element | null;
    if (ownTarget(target) || isTyping(target)) return;
    const meant = meantElement(target, doc);
    if (!meant && !onPageContent(target, doc)) return;
    swallow(e);
    // Neither its repeats nor its release may press the control it was on,
    // or send from the box that takes the focus after the pick.
    holdKey(e.key);
    if (meant) pick(meant);
  };

  const onOver = (e: Event) => {
    if (ownTarget(e.target)) return outline(null);
    outline(meantElement(e.target as Node | null, doc));
  };

  const onScroll = () => outline(shown);

  // The global clock (the window's, in a page), so a test can move it.
  const timer = setTimeout(() => end("timeout"), opts.timeoutMs ?? POINT_TIMEOUT_MS);

  function end(why: PointEnd) {
    if (ended) return;
    ended = true;
    clearTimeout(timer);
    for (const type of PRESS_EVENTS) win!.removeEventListener(type, onPress, true);
    for (const type of TOUCH_EVENTS) win!.removeEventListener(type, onTouch, true);
    win!.removeEventListener("keydown", onKey, true);
    win!.removeEventListener("mouseover", onOver, true);
    win!.removeEventListener("focusin", onOver, true);
    win!.removeEventListener("scroll", onScroll, true);
    box.remove();
    doc.documentElement.removeAttribute(POINTING_ATTR);
    opts.onEnd(why);
  }

  for (const type of PRESS_EVENTS) win.addEventListener(type, onPress, true);
  for (const type of TOUCH_EVENTS) win.addEventListener(type, onTouch, { capture: true, passive: true });
  win.addEventListener("keydown", onKey, true);
  win.addEventListener("mouseover", onOver, true);
  win.addEventListener("focusin", onOver, true);
  win.addEventListener("scroll", onScroll, { capture: true, passive: true });
  doc.documentElement.setAttribute(POINTING_ATTR, "");
  return () => {
    end("stopped");
    endSettle?.();
  };
}
