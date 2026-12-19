import type { Metadata, Viewport } from "next";
// v1.373.0: the app's font, shipped WITH the app. The theme named Inter from
// the start but no font file was ever bundled, so Windows drew Segoe UI and
// the IJ harness read cramped beside Claude's own app (the user's report).
// Self-hosted from the package (OFL-1.1): no network at run time, packaged
// app included. The upright and the italic axis; each script's file loads
// only when a page uses that script.
import "@fontsource-variable/inter";
import "@fontsource-variable/inter/wght-italic.css";
import "./globals.css";
import { DesktopNotifyBridge } from "@/components/DesktopNotifyBridge";
import { DesktopReadingBridge } from "@/components/DesktopReadingBridge";
import { DeviceSettingsBridge } from "@/components/DeviceSettingsBridge";
import { RouteVisitBeacon } from "@/components/RouteVisitBeacon";
import { TitleBar } from "@/components/TitleBar";
import { DaemonBanner } from "@/components/DaemonBanner";
import { ProviderDowngradeBanner } from "@/components/ProviderDowngradeBanner";
import { NotificationBell } from "@/components/NotificationBell";
import { ModelMenuBridge } from "@/components/ModelMenuBridge";
import { AppSidebar } from "@/components/AppSidebar";
import { SimulatedBanner } from "@/components/SimulatedBanner";
import { EmergencyStopStrip } from "@/components/EmergencyStopStrip";
import { MainContent } from "@/components/MainContent";
import { RideAlong } from "@/components/RideAlong";
import { DaemonProvider } from "@/lib/daemon";
import { BackgroundLayer } from "@/components/BackgroundLayer";
import { PRE_PAINT_SCRIPT } from "@/lib/theme";
// ONE /events socket per window (v1.230.0, FP6): every useEvents hook in
// the tree fans out of this provider instead of opening its own.
import { EventsProvider } from "@/lib/useEvents";
// Face overrides are read ONCE here so every AgentFace in the app draws the
// user's chosen shape/colour/eyes — not only the picker that sets them
// (v1.180.0 review finding). Silent + best-effort: no route, no overrides,
// derived faces exactly as before.
import { FaceStylesProvider } from "@/components/agents/FaceStyles";
// Animation features for every `m.*` in the app (v1.250.0, S-08).
import { MotionProvider } from "@/components/MotionProvider";
// The three OVERLAYS are loaded on demand (v1.250.0, S-08). Each one is closed
// on arrival — the drawer, the palette and the first-run wizard render nothing
// until something opens them — but their code (and framer-motion, and the
// palette's whole search surface) sat in the chunk every one of the 43 routes
// downloads before first paint. `Overlays` imports them through next/dynamic
// and PREFETCHES on idle, so Ctrl+K is still instant: by the time a user can
// press it the chunk is already in memory, and a press that beats the idle
// callback simply awaits the same import.
import { Overlays } from "@/components/Overlays";

export const metadata: Metadata = {
  // Base title; NotificationBell mutates document.title at runtime to surface
  // pending review/approval counts.
  title: "Iron Jarvis",
  description: "Iron Jarvis, your local-first AI assistant.",
  manifest: "/manifest.webmanifest",
  // Next leaps 11-c: iOS's home-screen icon (opaque, 180 px; it does not use
  // the SVG). Made by scripts/make_phone_icons.py into public/. Naming icons
  // here replaces the link Next made from app/icon.svg, so the tab's icon is
  // named here too.
  icons: {
    icon: [{ url: "/icon.svg", type: "image/svg+xml", sizes: "any" }],
    apple: [{ url: "/apple-touch-icon.png", sizes: "180x180", type: "image/png" }],
  },
  applicationName: "Iron Jarvis",
  appleWebApp: {
    capable: true,
    title: "Iron Jarvis",
    statusBarStyle: "black-translucent",
  },
};

export const viewport: Viewport = {
  themeColor: "#070809",
  width: "device-width",
  initialScale: 1,
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        {/* Apply the saved theme BEFORE paint (no flash of the default
            palette): the Mark or the user's own palette, its variables, and
            its light/dark scheme. The script lives in lib/theme.ts beside the
            setter it mirrors (v1.317.0). */}
        <script dangerouslySetInnerHTML={{ __html: PRE_PAINT_SCRIPT }} />
      </head>
      <body>
        {/* Skip past the ~34 sidebar nav links straight to page content (WCAG 2.4.1).
            Visually hidden until focused. */}
        <a
          href="#main-content"
          className="sr-only rounded-lg bg-accent px-4 py-2 text-sm font-semibold text-white focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-[100]"
        >
          Skip to main content
        </a>
        <DaemonProvider>
          {/* v1.410.0: the user's animated background (when their theme has
              one), fixed behind everything, sealed off in a sandboxed frame.
              Renders nothing otherwise — or when the file is missing. */}
          <BackgroundLayer />
          <EventsProvider>
          <FaceStylesProvider>
          <MotionProvider>
          <div className="flex h-screen flex-col overflow-hidden">
            {/* Frontier-desktop chrome (v1.111.0): the TitleBar is the FIRST
                child on purpose — in the frameless Electron window its drag
                region must sit at the very top edge or the window cannot be
                dragged, and the native close/max/min overlay would float over
                whatever else rendered up here. Everything the old header held
                (theme, model, mood, bell) rides in its right slot; the
                hamburger inside it opens the NavDrawer; the search button is
                the app's front door. */}
            <TitleBar
              right={
                <>
                  {/* Calm UI redesign S7: the theme lives in Settings ›
                      Appearance, the palette and the phone drawer; the mood
                      orb sits in the sidebar's footer by the status dot. */}
                  {/* Redesign S9 (Q3): the model is chosen in the composer;
                      the title-bar chip is retired (ModelMenuBridge sends
                      "Switch model" from any page to that menu). */}
                  <NotificationBell />
                </>
              }
            />
            {/* App-wide daemon-offline banner (below the chrome, above work). */}
            <DaemonBanner />
            <div className="relative flex flex-1 overflow-hidden">
              {/* Ambient arc-reactor glow behind everything. */}
              <div className="app-aura pointer-events-none absolute inset-0 -z-10" />
              {/* Calm UI redesign S7: the persistent sidebar (md and up) —
                  New chat, its items, chats, and the icons at its foot. On a phone the
                  same body is the ☰ drawer (components/Sidebar.tsx). */}
              <AppSidebar />
              <main className="flex flex-1 flex-col overflow-y-auto">
                {/* Persistent "simulated mode" strip — top of the content
                    area while no real provider is connected. Deliberately
                    non-dismissable. */}
                <SimulatedBanner />
                {/* v1.446.0 (ease-of-use review item 23): while Emergency
                    stop is on, one quiet strip says nothing starts on its own
                    and offers Turn off — on every page but Autonomy. It keeps
                    --ij-strip-h equal to both strips' height. */}
                <EmergencyStopStrip />
                {/* Redesign S8: the mock-downgrade warning is the shell's,
                    on every page (it was the Overview's alone). */}
                <div className="px-3 pt-3 empty:hidden lg:px-4">
                  <ProviderDowngradeBanner />
                </div>
                <MainContent>{children}</MainContent>
              </main>
              {/* Next leaps 38-a: Chat beside any page, on its right (a
                  sheet on a phone). Nothing until the user opens it. */}
              <RideAlong />
            </div>
          </div>
          {/* The navigation drawer (ij:toggle-nav), the global search palette
              (ij:open-palette / Ctrl+K) and the blocking first-run overlay —
              all three on demand, prefetched on idle. */}
          <Overlays />
          {/* "This PC" notifications: comm.desktop events → native OS toast
              via the Electron preload (no-op in a plain browser). */}
          <DesktopNotifyBridge />
          {/* Next leaps 35-a: the thin border on another program's window while
              Jarvis reads it (desktop.reading → the desktop app). */}
          <DesktopReadingBridge />
          {/* v1.433.0 (D1): this device's theme, persona, Auto tools and read
              aloud, applied when the window opens and whenever chat or the
              Settings rows change one (lib/deviceSettings). */}
          <DeviceSettingsBridge />
          {/* Redesign S0: one POST /ui/visit per page change (usage counts). */}
          <RouteVisitBeacon />
          <ModelMenuBridge />
          </MotionProvider>
          </FaceStylesProvider>
          </EventsProvider>
        </DaemonProvider>
      </body>
    </html>
  );
}
