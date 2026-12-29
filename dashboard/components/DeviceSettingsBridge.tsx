"use client";

import { useEffect, useRef } from "react";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useEvents } from "@/lib/useEvents";
import {
  DEVICE_EVENT_TYPES,
  chooseTextSize,
  namesDeviceKey,
  refreshDeviceSettings,
} from "@/lib/deviceSettings";
import { storedTextSize, textSizeBridge, textSizeFrom } from "@/lib/textSize";

/** Built ONCE so useEvents sees the same list every render. */
const DEVICE_EVENTS_OPTS = { types: DEVICE_EVENT_TYPES };

/**
 * v1.433.0 (Wave 1 B, decision D1): mounted ONCE in the layout. Reads this
 * device's settings when the window opens, again when the events socket
 * comes back after a drop (the daemon may have restarted, or been offline
 * when the window opened), and again whenever a `config.changed` event names
 * a `device.*` key — and applies what changed (lib/deviceSettings). Renders
 * nothing, and only this component hears the events: the pages it updates
 * re-render only when one of their own values really changes.
 */
export function DeviceSettingsBridge() {
  const { events, connected } = useEvents(10, DEVICE_EVENTS_OPTS);
  const epoch = useDaemonEpoch();
  const prevEpochRef = useRef(epoch);
  const lastSeenRef = useRef<string | null>(null);
  const socketRef = useRef<"never" | "up" | "down">("never");

  useEffect(() => {
    void refreshDeviceSettings();
  }, []);

  // v1.456.0: the desktop app's Ctrl + = / Ctrl + - / Ctrl + 0 change the
  // window's zoom in the shell; save that as this device's Text size so
  // Settings and chat say what the screen shows. The size this window last
  // chose is handed back to the shell once when the window opens (the shell
  // keeps its own copy too; this covers a shell whose copy was lost).
  useEffect(() => {
    const bridge = textSizeBridge();
    if (!bridge) return;
    const kept = storedTextSize();
    if (kept !== null) {
      try {
        void Promise.resolve(bridge.set(kept)).catch(() => {});
      } catch {
        /* never throws */
      }
    }
    if (typeof bridge.onChanged !== "function") return;
    let off: (() => void) | undefined;
    try {
      off = bridge.onChanged((raw) => {
        const size = textSizeFrom(raw);
        if (size !== null) chooseTextSize(size);
      });
    } catch {
      off = undefined;
    }
    return () => {
      try {
        off?.();
      } catch {
        /* already gone */
      }
    };
  }, []);

  // A RECONNECT or cold-start first connect after starting disconnected
  // (never duplicates when already connected on mount: the mount read covers that).
  useEffect(() => {
    if (connected) {
      if (socketRef.current === "down") void refreshDeviceSettings();
      socketRef.current = "up";
    } else {
      socketRef.current = "down";
    }
  }, [connected]);

  useEffect(() => {
    if (epoch === prevEpochRef.current) return;
    prevEpochRef.current = epoch;
    if (epoch > 0) void refreshDeviceSettings();
  }, [epoch]);

  useEffect(() => {
    if (events.length === 0) return;
    // Newest first: look only at frames since the last one handled.
    let named = false;
    for (const ev of events) {
      if (ev.id && ev.id === lastSeenRef.current) break;
      if (namesDeviceKey(ev.payload)) named = true;
    }
    lastSeenRef.current = events[0].id || lastSeenRef.current || "";
    if (named) void refreshDeviceSettings();
  }, [events]);

  return null;
}
