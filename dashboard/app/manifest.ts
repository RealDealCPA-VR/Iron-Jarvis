import type { MetadataRoute } from "next";

// PWA manifest (App Router metadata route). Served at /manifest.webmanifest.
// Colors mirror the dark crimson/cyan arc-reactor theme (ink-950 + accent).
export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "Iron Jarvis",
    short_name: "Jarvis",
    description: "Iron Jarvis, your local-first AI assistant.",
    start_url: "/",
    scope: "/",
    display: "standalone",
    background_color: "#070809",
    theme_color: "#070809",
    // Next leaps 11-c: "Add to Home Screen" draws a PNG (Android: 192 and
    // 512 px; iOS reads the apple-touch-icon in layout.tsx and never the
    // SVG). The app's own "iU" tile, made by scripts/make_phone_icons.py into
    // public/; the door for your phone serves these paths without its cookie
    // (phone/allowed.HOME_SCREEN_FILES).
    icons: [
      {
        src: "/icon-192.png",
        type: "image/png",
        sizes: "192x192",
        purpose: "any",
      },
      {
        src: "/icon-512.png",
        type: "image/png",
        sizes: "512x512",
        purpose: "any",
      },
      {
        src: "/icon.svg",
        type: "image/svg+xml",
        sizes: "any",
        purpose: "any",
      },
    ],
  };
}
