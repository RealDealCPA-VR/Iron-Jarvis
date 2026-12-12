/**
 * Next leaps 11-c: "Add to Home Screen" gives a real Iron Jarvis icon.
 *
 *  - The manifest names 192 and 512 px PNG icons (Android draws a PNG),
 *    listed before the SVG, which stays for the browsers that read it.
 *  - The layout names an apple-touch-icon (iOS never uses the SVG).
 *  - Each icon is a file of `public/` (made by scripts/make_phone_icons.py;
 *    `tests/test_leap11c_home_screen.py` checks its pixels and that the door
 *    serves it without its cookie).
 */
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import manifest from "@/app/manifest";

const DASH = join(__dirname, "..");

function pngSize(path: string): [number, number] {
  const b = readFileSync(path);
  // PNG signature, then the IHDR chunk: width and height, big-endian.
  expect(b.subarray(1, 4).toString("latin1")).toBe("PNG");
  return [b.readUInt32BE(16), b.readUInt32BE(20)];
}

describe("the home-screen icons", () => {
  it("the manifest names 192 and 512 px PNGs, each a file of public/", () => {
    const icons = manifest().icons ?? [];
    for (const size of [192, 512]) {
      const icon = icons.find((i) => i.sizes === `${size}x${size}`);
      expect(icon, `${size}`).toBeTruthy();
      expect(icon!.type).toBe("image/png");
      expect(icon!.src).toBe(`/icon-${size}.png`);
      const file = join(DASH, "public", icon!.src.slice(1));
      expect(existsSync(file)).toBe(true);
      expect(pngSize(file)).toEqual([size, size]);
    }
    expect(manifest().start_url).toBe("/");
    expect(manifest().display).toBe("standalone");
  });

  it("its scope keeps the start page, the pairing page and every page an alert links to inside the phone door (H-24)", () => {
    // A page outside the scope opens in a browser tab instead of the app on
    // the home screen. The pages an alert links to are phone/links.py's own.
    const m = manifest();
    const scope = m.scope ?? "";
    expect(scope.startsWith("/") && !scope.startsWith("//"), scope).toBe(true);
    const base = "https://door.invalid";
    const scopePath = new URL(scope, base).pathname;
    const inside = (page: string) => {
      const url = new URL(page, base);
      return url.origin === base && url.pathname.startsWith(scopePath);
    };
    const links = readFileSync(join(DASH, "..", "src", "iron_jarvis", "phone", "links.py"), "utf8").replace(/\r\n/g, "\n");
    const linked = [...links.matchAll(/^(?:CODE_SESSION|CODE_NIGHT|CHAT) = "([^"]+)"$/gm)].map((g) => g[1] + "x");
    const card = links.match(/^CARD_PARAM = "([^"]+)"$/m);
    expect(linked.length, "the link pages were found in phone/links.py").toBe(3);
    expect(card, "CARD_PARAM was found in phone/links.py").toBeTruthy();
    for (const page of [m.start_url ?? "", "/pair", `/chat?${card![1]}=apr_1`, ...linked]) {
      expect(inside(page), `${page} is inside the scope ${scope}`).toBe(true);
    }
  });

  it("lists the PNGs before the SVG (a browser that takes the first icon it can draw gets a PNG)", () => {
    const srcs = (manifest().icons ?? []).map((i) => i.src);
    const svg = srcs.indexOf("/icon.svg");
    expect(svg).toBeGreaterThanOrEqual(0);
    expect(srcs.indexOf("/icon-192.png")).toBeGreaterThanOrEqual(0);
    expect(srcs.indexOf("/icon-192.png")).toBeLessThan(svg);
    expect(srcs.indexOf("/icon-512.png")).toBeGreaterThanOrEqual(0);
    expect(srcs.indexOf("/icon-512.png")).toBeLessThan(svg);
  });

  it("the layout names the apple-touch-icon, a 180 px file of public/", () => {
    const layout = readFileSync(join(DASH, "app", "layout.tsx"), "utf8").replace(/\r\n/g, "\n");
    expect(layout).toContain('apple: [{ url: "/apple-touch-icon.png", sizes: "180x180", type: "image/png" }]');
    // Naming icons replaces Next's link from app/icon.svg: the tab's icon is named beside it.
    expect(layout).toContain('icon: [{ url: "/icon.svg", type: "image/svg+xml", sizes: "any" }]');
    expect(pngSize(join(DASH, "public", "apple-touch-icon.png"))).toEqual([180, 180]);
  });
});
