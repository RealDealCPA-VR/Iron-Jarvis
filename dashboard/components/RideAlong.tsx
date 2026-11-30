"use client";

/**
 * CHAT BESIDE (next leaps 38-a, R3.16): the gate the layout mounts beside
 * every page. It renders nothing while the panel is closed (D-38.1: closed
 * until opened, then remembered on this device), on the chat itself, in a
 * pop-out or in Quick Ask's window. The panel's code
 * (components/ChatBesidePanel.tsx: the chat, its cards, the markdown) is
 * loaded only when it is opened, so a page that never opens it downloads
 * none of it, and the server's HTML never holds it.
 */

import { useSyncExternalStore } from "react";
import dynamic from "next/dynamic";
import { usePathname } from "next/navigation";
import { isPopoutWindow } from "@/lib/desktopShell";
import { isAnswerWindow } from "@/lib/quickAnswer";
import { besideShownOn, useChatBesideOpen } from "@/lib/chatBeside";

const ChatBesidePanel = dynamic(
  () => import("@/components/ChatBesidePanel").then((m) => ({ default: m.ChatBesidePanel })),
  { ssr: false },
);

/** A pop-out or Quick Ask's window (each is one module in its own window). */
function ownWindowNow(): boolean {
  return isPopoutWindow() || isAnswerWindow();
}

/** Whether this window is its own module never changes while it is open. */
function noChange(): () => void {
  return () => {};
}

/** Mounted once in the layout, beside the page. */
export function RideAlong() {
  const pathname = usePathname() || "/";
  const open = useChatBesideOpen();
  // Read like the open state: the server and the hydrating render say "not
  // a pop-out", the window says what it is right after.
  const ownWindow = useSyncExternalStore(noChange, ownWindowNow, () => false);
  if (!open || !besideShownOn(pathname, { popout: ownWindow })) return null;
  return <ChatBesidePanel />;
}
