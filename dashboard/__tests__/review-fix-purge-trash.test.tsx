/**
 * Review fix: "Delete for good" says plainly what it could NOT delete.
 *
 * The daemon now deletes only the media cleared on this card and counts what
 * really left the disk; a file it could not remove comes back as `failed`.
 * The note must say so, never "Deleted N files for good" over files that are
 * still there.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({
  posts: [] as { path: string; body: unknown }[],
  getResponses: {} as Record<string, unknown>,
  postResponses: {} as Record<string, unknown>,
}));

vi.mock("@/lib/api", () => ({
  ApiError: class extends Error {},
  get: async (path: string) => {
    const r = H.getResponses[path];
    if (r === undefined) throw new Error(`unmocked GET ${path}`);
    return r;
  },
  post: async (path: string, body: unknown) => {
    H.posts.push({ path, body });
    return H.postResponses[path] ?? {};
  },
  put: async () => ({}),
}));

import { MaintenanceTools } from "@/components/settings/MaintenanceTools";

const REPAIR = "/diagnostics/repair";
const MB = 1024 * 1024;

beforeEach(() => {
  H.posts.length = 0;
  for (const k of Object.keys(H.postResponses)) delete H.postResponses[k];
  H.getResponses["/maintenance/storage"] = {
    home: "C:\\home",
    total_bytes: 900 * MB,
    older_than_days: 30,
    categories: [
      { label: "Cleared, awaiting deletion", dir: "trash", path: "…", files: 3, bytes: 30 * MB, newest: null, clearable: false },
      { label: "Set aside in Iron Jarvis's trash", dir: "trash-kept", path: "C:\\home\\trash", files: 40, bytes: 800 * MB, newest: null, clearable: false },
    ],
    candidates: { files: 0, bytes: 0, largest: [] },
  };
  H.getResponses["/settings"] = { settings: {} };
  H.getResponses["/maintenance/backups"] = { dir: "", backups: [], mirror: { configured: false } };
});
afterEach(cleanup);

async function pressDelete() {
  render(<MaintenanceTools onRestartRequested={vi.fn()} />);
  const trash = await screen.findByTestId("storage-trash");
  // The card offers only what it will delete: the cleared media, not the rest.
  expect(trash.textContent).toContain("3 cleared files");
  expect(trash.textContent).toContain("30.0 MB");
  expect(trash.textContent).not.toContain("800.0 MB");
  fireEvent.click(await screen.findByTestId("storage-purge"));
  fireEvent.click(await screen.findByTestId("storage-purge-go"));
  await waitFor(() => expect(H.posts.length).toBe(1));
  return screen.findByTestId("storage-note");
}

describe("Delete for good reports what really happened", () => {
  it("names the files it could not delete instead of claiming them freed", async () => {
    H.postResponses[REPAIR] = { action: "purge_trash", ok: false, deleted: 2, bytes: 20 * MB, failed: 1, errors: ["b.mp4: in use"] };
    const note = await pressDelete();
    await waitFor(() => expect(note.textContent).toContain("Deleted 2 files for good, freeing 20.0 MB."));
    expect(note.textContent).toContain("1 file could not be deleted, so it is still in the trash.");
  });

  it("says nothing was deleted when every file failed", async () => {
    H.postResponses[REPAIR] = { action: "purge_trash", ok: false, deleted: 0, bytes: 0, failed: 3, errors: [] };
    const note = await pressDelete();
    await waitFor(() => expect(note.textContent).toContain("Nothing was deleted."));
    expect(note.textContent).toContain("3 files could not be deleted, so they are still in the trash.");
    expect(note.textContent).not.toMatch(/for good/);
  });

  it("a clean delete reads as before", async () => {
    H.postResponses[REPAIR] = { action: "purge_trash", ok: true, deleted: 3, bytes: 30 * MB, failed: 0, errors: [] };
    const note = await pressDelete();
    await waitFor(() => expect(note.textContent).toBe("Deleted 3 files for good, freeing 30.0 MB."));
  });

  it("says where the rest of the trash is, and that this card never deletes it", async () => {
    render(<MaintenanceTools onRestartRequested={vi.fn()} />);
    const where = await screen.findByTestId("storage-trash-kept-where");
    expect(where.textContent).toContain("800.0 MB");
    expect(where.textContent).toContain("C:\\home\\trash");
    expect(where.textContent).toMatch(/never removes it/);
  });

  it("says nothing about it when nothing else is in the trash", async () => {
    const rep = H.getResponses["/maintenance/storage"] as { categories: { dir: string; files: number; bytes: number }[] };
    rep.categories = rep.categories.map((c) => (c.dir === "trash-kept" ? { ...c, files: 0, bytes: 0 } : c));
    render(<MaintenanceTools onRestartRequested={vi.fn()} />);
    await screen.findByTestId("storage-trash");
    expect(screen.queryByTestId("storage-trash-kept-where")).toBeNull();
  });
});
