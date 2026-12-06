/**
 * Next leaps 11-b: a coding press made on a paired phone, as the session's
 * own record says it ("Pushed, pressed on Pocket."). The words are the
 * daemon's (`src/iron_jarvis/phone/presses.py` `pressed_lines`); this only
 * reads them safely for the Branch view (lib/buildGit) and a night's row
 * (lib/nightShift).
 */

/** The daemon's "pressed on <phone>" lines: strings only, at most three. */
export function pressedLines(raw: unknown): string[] {
  return (Array.isArray(raw) ? raw : [])
    .filter((x): x is string => typeof x === "string" && x.trim() !== "")
    .map((x) => x.slice(0, 120))
    .slice(0, 3);
}
