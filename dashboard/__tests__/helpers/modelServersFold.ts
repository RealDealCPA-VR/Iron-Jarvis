/**
 * v1.764.0: the "Model servers on your network" card folds its server list by
 * default (one count line, "Show servers"). A test that reads the rows opens
 * the fold first, through this one helper. Idempotent: a browser (or an
 * earlier test in the same file) that left it open is not closed again.
 */
import { fireEvent, within } from "@testing-library/react";

export async function openModelServers(card: HTMLElement): Promise<void> {
  const toggle = await within(card).findByTestId("model-servers-toggle");
  if (toggle.getAttribute("aria-expanded") !== "true") fireEvent.click(toggle);
}
