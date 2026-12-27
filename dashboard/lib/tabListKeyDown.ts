import type { KeyboardEvent } from "react";

/**
 * Shared WAI-ARIA Tabs keyboard navigation for horizontal `role="tablist"`
 * controls: ArrowRight and ArrowLeft wrap across the tab keys, Home and End
 * jump to the first and last tab, and focus moves to the newly active tab
 * button inside the same tablist.
 */
export function onTabListKeyDown<T extends string>(
  e: KeyboardEvent<HTMLElement>,
  keys: readonly T[],
  current: T,
  onSelect: (next: T) => void,
): void {
  if (keys.length === 0) return;
  const idx = Math.max(0, keys.indexOf(current));
  let nextIdx = -1;
  if (e.key === "ArrowRight") nextIdx = (idx + 1) % keys.length;
  else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + keys.length) % keys.length;
  else if (e.key === "Home") nextIdx = 0;
  else if (e.key === "End") nextIdx = keys.length - 1;
  else return;

  e.preventDefault();
  const nextKey = keys[nextIdx];
  if (nextKey !== current) onSelect(nextKey);
  const list = e.currentTarget.closest('[role="tablist"]');
  const tabs = list
    ? Array.from(list.querySelectorAll<HTMLElement>('[role="tab"]:not([disabled])'))
    : [];
  tabs[nextIdx]?.focus();
}
