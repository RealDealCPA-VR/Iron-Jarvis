/**
 * Pure display helpers for desktop program access states (dependency-free).
 *
 * Extracted from `components/settings/DesktopPrograms.tsx` so lightweight
 * surfaces like `/plugins` do not pull the full DesktopPrograms settings panel
 * into their bundle just to format a 3-way label.
 */

/** A program's answer in the Programs section's words. */
export function accessWords(access: string): string {
  if (access === "act") return "May read and act";
  if (access === "read") return "May read";
  return "Switched off";
}

/** The three answers of a program's switch, in order. */
export const ACCESS_CHOICES: readonly { access: "off" | "read" | "act"; label: string }[] = [
  { access: "off", label: "No" },
  { access: "read", label: "Read only" },
  { access: "act", label: "Read and act" },
];

/** The file name of a program's path ("notes.exe"). */
export function fileOf(path: string): string {
  const parts = String(path || "").split(/[\\/]/);
  return parts[parts.length - 1] || path;
}
