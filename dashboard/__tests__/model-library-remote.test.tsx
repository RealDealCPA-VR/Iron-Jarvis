/**
 * Next leaps 43-c (R4.18): the same library for a model server on another
 * computer.
 *
 *  - A server at a plain address on another computer: the daemon's "Free
 *    space: not known" line and "Pair it", which opens Your other computers.
 *  - A paired computer's server is on the server menu by its name there
 *    ("desk · Ollama"); its line is that computer's own.
 *  - A download on another computer sends no event here: the list is read
 *    again every 3 s ONLY while one runs there and the window shows, and
 *    not at all otherwise; when it ends, the library is read again.
 *  - Cancel only on a download this computer asked for.
 *  - Activity says which computer asked for a model to be loaded.
 *  - Chat's download card under a reply reads a download on another computer
 *    the same way (review: it stayed at its first reading), and never polls
 *    one on this PC.
 *  - A computer that missed the last read: its row says so.
 *  - Second review: a card whose download the list does not hold (older than
 *    the newest 20, or a computer that stopped listing it) is never shown
 *    running and is not read forever: it says so after two reads (this PC's
 *    own, after one), and nothing is read again.
 *  - Third review: only a computer that answered with its downloads is said
 *    to no longer list one. When its downloads could not be read (it did not
 *    answer, answered without them, or was not asked) the card says that and
 *    asks again every 30 s, so a download still running there shows again; a
 *    computer that says no for good ends the reading. The card never reads
 *    again before its first read has answered.
 *  - Fourth review: the list's `paired` names every pairing, and the card
 *    the pairing it runs through. A desk that said no before the card read,
 *    and a computer no longer paired, are said so and not read again; a desk
 *    not heard from since this computer started is said not to answer, asked
 *    every 30 s, and shown again when it answers. "Asked again" is never said
 *    of a card nothing places: it names Check instead.
 *
 * The REAL ModelLibrary; only the transport is mocked.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render, screen, within } from "@testing-library/react";

/** One answer of GET /fleet/downloads: its rows, or its rows and `read`
 *  (and `paired`). */
type ListAnswer =
  | Record<string, unknown>[]
  | { downloads: Record<string, unknown>[]; read: Record<string, string>; paired?: Record<string, string> | null };

const hooks = vi.hoisted(() => ({
  gets: [] as string[],
  library: {} as Record<string, unknown>,
  downloads: [] as ListAnswer[],
  /** A computer slow to answer: the downloads read waits for `release`. */
  slow: false,
  release: null as null | (() => void),
}));

vi.mock("@/lib/api", () => ({
  ApiError: class extends Error {},
  API_BASE: "http://127.0.0.1:8787",
  ijToken: () => null,
  sseUrl: (p: string) => p,
  wsUrl: (p: string) => p,
  onUnauthorizedChange: () => () => {},
  onRequestErrorChange: () => () => {},
  get: vi.fn((path: string) => {
    hooks.gets.push(path);
    if (path.startsWith("/fleet/library")) return Promise.resolve(hooks.library);
    if (path === "/fleet/downloads") {
      const next = hooks.downloads.length > 1 ? hooks.downloads.shift()! : hooks.downloads[0] ?? [];
      const body = Array.isArray(next) ? { downloads: next } : next;
      if (hooks.slow) {
        return new Promise((resolve) => {
          hooks.release = () => {
            hooks.slow = false;
            resolve(body);
          };
        });
      }
      return Promise.resolve(body);
    }
    return Promise.resolve({});
  }),
  post: vi.fn(() => Promise.resolve({})),
  put: vi.fn(() => Promise.resolve({})),
  patch: vi.fn(() => Promise.resolve({})),
  del: vi.fn(() => Promise.resolve({})),
}));
vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

import { ModelLibrary } from "@/components/fleet/ModelLibrary";
import { ConfigCards } from "@/components/chat/ConfigCards";
import { decodeConfigCards } from "@/lib/configCards";
import {
  NOT_READ_POLL_MS,
  REMOTE_POLL_MS,
  UNLISTED_AFTER_READS,
  cardRead,
  decodeDownload,
  notReadWords,
  progressWords,
  unlistedWords,
} from "@/lib/modelLibrary";
import { eventDetail } from "@/lib/eventWords";
import { kindLabel } from "@/lib/fleet";

const NONE = { load: false, unload: false, remove: false, why: "" };
const ALL = { load: true, unload: true, remove: true, why: "" };
const PAIR_HREF = "/settings?section=connections-computers";
const HERE = {
  id: "box", label: "Ollama on this PC", kind: "ollama", this_pc: true, downloads: true, download_why: "",
  actions: ALL, in_menu: true, menu_step: "", computer: "", manage: null, pair_it: "",
};
const PLAIN = {
  id: "lan", label: "Box on the network", kind: "vllm", this_pc: false, downloads: false,
  download_why: "vLLM serves the one model it was started with.", actions: NONE, in_menu: true, menu_step: "",
  computer: "", manage: null, pair_it: PAIR_HREF,
};
const DESK = {
  id: "peer-0123456789", label: "desk · Ollama", kind: "ollama", this_pc: false, downloads: true,
  download_why: "", actions: ALL, in_menu: false, menu_step: "", computer: "desk", manage: true, pair_it: "",
};

function view(server: Record<string, unknown>, summary: string) {
  return {
    servers: [HERE, PLAIN, DESK],
    server,
    summary,
    models: [],
    search: { words: "", models: [], why: "" },
    checked: "2026-11-22",
    installed_why: "",
    installed_models: [],
  };
}

function remoteRow(state: string, over: Record<string, unknown> = {}) {
  return {
    id: "peer-0123456789~dl_1", node_id: "peer-0123456789", model: "qwen3:8b", name: "Qwen3 8B",
    bytes_total: 5_200_000_000, bytes_done: 2_600_000_000, percent: 50, state, error: "",
    server: "desk · Ollama", in_menu: false, menu_step: "", remote: true, asked_by: "", can_cancel: true,
    ...over,
  };
}

/** What asking the desk for its downloads came to (the list's `read`). */
function said(how: string, rows: Record<string, unknown>[] = []): ListAnswer {
  return { downloads: rows, read: { "peer-0123456789": how } };
}

const downloadReads = () => hooks.gets.filter((g) => g === "/fleet/downloads").length;
const libraryReads = () => hooks.gets.filter((g) => g.startsWith("/fleet/library")).length;

async function flush() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

beforeEach(() => {
  hooks.gets.length = 0;
  hooks.downloads = [[]];
  hooks.slow = false;
  hooks.release = null;
  hooks.library = view(HERE, "This PC has 64 GB of memory.");
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("Model servers › Models: a server on another computer", () => {
  it("a plain address says not known, why, and offers Pair it to Your other computers", async () => {
    const words =
      "Free space: not known. This server is on another computer, and a model server does not say how much " +
      "memory or free space its computer has, so whether a model fits there is not known. Pair the Iron Jarvis " +
      "on that computer to see it.";
    hooks.library = view(PLAIN, words);
    render(<ModelLibrary />);
    expect((await screen.findByTestId("library-summary")).textContent).toBe(words);
    const link = screen.getByTestId("library-pair-it");
    expect(link.textContent).toBe("Pair it");
    expect(link.getAttribute("href")).toBe(PAIR_HREF);
  });

  it("this PC's server and a paired computer's offer no Pair it", async () => {
    render(<ModelLibrary />);
    await screen.findByTestId("library-summary");
    expect(screen.queryByTestId("library-pair-it")).toBeNull();
    cleanup();
    hooks.library = view(DESK, "desk has 64 GB of memory and 900 GB free on the drive Ollama uses.");
    render(<ModelLibrary />);
    expect((await screen.findByTestId("library-summary")).textContent).toContain("desk has 64 GB");
    expect(screen.queryByTestId("library-pair-it")).toBeNull();
    const menu = screen.getByTestId("library-server") as HTMLSelectElement;
    expect(within(menu).getByText("desk · Ollama")).toBeTruthy();
    expect(menu.value).toBe(DESK.id);
  });

  it("reads a download on another computer every 3 s only while it runs, then reads the library again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    hooks.downloads = [[remoteRow("downloading")], [remoteRow("downloading", { percent: 80 })], [remoteRow("done")]];
    render(<ModelLibrary />);
    await flush();
    expect(downloadReads()).toBe(1);
    const libsBefore = libraryReads();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS - 10);
    });
    expect(downloadReads()).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20);
    });
    expect(downloadReads()).toBe(2);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS);
    });
    expect(downloadReads()).toBe(3);
    // It ended there: the library is read again, and the reading stops.
    expect(libraryReads()).toBe(libsBefore + 1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS * 4);
    });
    expect(downloadReads()).toBe(3);
  });

  it("reads nothing again while no download runs on another computer", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    hooks.downloads = [[remoteRow("done"), { ...remoteRow("downloading"), id: "dl_here", remote: false, node_id: "box" }]];
    render(<ModelLibrary />);
    await flush();
    expect(downloadReads()).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS * 5);
    });
    expect(downloadReads()).toBe(1);
  });

  it("reads one at a time: a computer slow to answer never piles reads up", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    hooks.downloads = [[remoteRow("downloading")]];
    render(<ModelLibrary />);
    await flush();
    expect(downloadReads()).toBe(1);
    hooks.slow = true;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS);
    });
    expect(downloadReads()).toBe(2);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS * 5);
    });
    expect(downloadReads()).toBe(2);
    await act(async () => {
      hooks.release?.();
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS);
    });
    expect(downloadReads()).toBe(3);
  });

  it("reads nothing again while the window is hidden, and again once it shows", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    let state = "hidden";
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
    try {
      hooks.downloads = [[remoteRow("downloading")]];
      render(<ModelLibrary />);
      await flush();
      expect(downloadReads()).toBe(1);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS * 4);
      });
      expect(downloadReads()).toBe(1);
      state = "visible";
      await act(async () => {
        await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS);
      });
      expect(downloadReads()).toBe(2);
    } finally {
      delete (document as unknown as Record<string, unknown>).visibilityState;
    }
  });

  it("offers Cancel only on a download this computer asked for", async () => {
    hooks.downloads = [[
      remoteRow("downloading"),
      remoteRow("downloading", { id: "peer-0123456789~dl_2", name: "Gemma", can_cancel: false }),
    ]];
    render(<ModelLibrary />);
    await screen.findByTestId("library-download-row-peer-0123456789~dl_1");
    expect(screen.getByTestId("library-download-row-peer-0123456789~dl_1-cancel")).toBeTruthy();
    expect(screen.queryByTestId("library-download-row-peer-0123456789~dl_2-cancel")).toBeNull();
    expect(screen.getByTestId("library-download-row-peer-0123456789~dl_1-words").textContent).toContain(
      "on desk · Ollama",
    );
  });
});

describe("chat's download card: a download on another computer", () => {
  function card(id: string, server: string, pairing = "") {
    return decodeConfigCards([
      { kind: "download", id, node_id: id.split("~")[0], model: "qwen3:8b", name: "Qwen3 8B", server,
        source: "Ollama's library", size_words: "5.2 GB", free_after_words: "", bytes_total: 5_200_000_000,
        ...(pairing ? { pairing } : {}) },
    ]);
  }
  const words = () => screen.getByTestId("download-card-row-words").textContent ?? "";

  it("is read again every 3 s while it runs there, and its percent moves, until it ends", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    hooks.downloads = [
      [remoteRow("downloading")],
      [remoteRow("downloading", { percent: 80, bytes_done: 4_160_000_000 })],
      [remoteRow("done", { bytes_done: 5_200_000_000 })],
    ];
    render(<ConfigCards cards={card("peer-0123456789~dl_1", "desk · Ollama")} onSettle={() => {}} />);
    await flush();
    expect(downloadReads()).toBe(1);
    expect(words()).toContain("50%");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS);
    });
    expect(downloadReads()).toBe(2);
    expect(words()).toContain("80%");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS);
    });
    expect(downloadReads()).toBe(3);
    expect(words()).toMatch(/^Downloaded/);
    // Ended there: nothing is read again.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS * 4);
    });
    expect(downloadReads()).toBe(3);
  });

  it("a download on this PC is never read again by a timer (its events say how far it got)", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    hooks.downloads = [[{ ...remoteRow("downloading"), id: "dl_here", remote: false, node_id: "box", server: "Ollama on this PC" }]];
    render(<ConfigCards cards={card("dl_here", "Ollama on this PC")} onSettle={() => {}} />);
    await flush();
    expect(downloadReads()).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS * 5);
    });
    expect(downloadReads()).toBe(1);
  });

  // 43-c (second review): a card whose download the list does not hold read
  // every 3 s forever and showed a frozen "downloading" row.
  const unlisted = () => screen.queryByTestId("download-card-unlisted")?.textContent ?? "";

  it("a download the other computer does not list: two reads, then it says so and reads nothing again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    hooks.downloads = [said("answered")];
    render(<ConfigCards cards={card("peer-0123456789~dl_1", "desk · Ollama")} onSettle={() => {}} />);
    await flush();
    expect(downloadReads()).toBe(1);
    expect(unlisted()).toBe(""); // one read that misses it is not the end
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS);
    });
    expect(downloadReads()).toBe(UNLISTED_AFTER_READS);
    expect(unlisted()).toBe(unlistedWords("desk · Ollama", true));
    expect(unlisted()).toMatch(/^desk · Ollama no longer lists this download/);
    expect(screen.queryByTestId("download-card-row")).toBeNull();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(downloadReads()).toBe(UNLISTED_AFTER_READS);
  });

  it("a running download that drops off the list is not shown running: it says so after two reads", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    hooks.downloads = [[remoteRow("downloading")], said("answered")];
    render(<ConfigCards cards={card("peer-0123456789~dl_1", "desk · Ollama")} onSettle={() => {}} />);
    await flush();
    expect(words()).toContain("50%");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS);
    });
    expect(downloadReads()).toBe(2);
    expect(words()).toContain("50%");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS);
    });
    expect(downloadReads()).toBe(3);
    expect(unlisted()).toBe(unlistedWords("desk · Ollama", true));
    expect(screen.queryByTestId("download-card-row")).toBeNull();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(downloadReads()).toBe(3);
  });

  it("one read that misses it, then it is listed again: the row carries on", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    hooks.downloads = [[remoteRow("downloading")], said("answered"), [remoteRow("downloading", { percent: 80, bytes_done: 4_160_000_000 })]];
    render(<ConfigCards cards={card("peer-0123456789~dl_1", "desk · Ollama")} onSettle={() => {}} />);
    await flush();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS * 2);
    });
    expect(downloadReads()).toBe(3);
    expect(words()).toContain("80%");
    expect(unlisted()).toBe("");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS);
    });
    expect(downloadReads()).toBe(4);
  });

  it("this PC's own download its list no longer holds: says so at once, and is never read again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    hooks.downloads = [[]];
    render(<ConfigCards cards={card("dl_old", "Ollama on this PC")} onSettle={() => {}} />);
    await flush();
    expect(unlisted()).toBe(unlistedWords("Ollama on this PC", false));
    expect(unlisted()).toMatch(/^This computer no longer lists this download/);
    expect(screen.queryByTestId("download-card-row")).toBeNull();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS * 5);
    });
    expect(downloadReads()).toBe(1);
  });

  // 43-c (third review): the desk not answering read "no longer lists this
  // download" and the card never read again, so a desk that answered again
  // with the download still running was never shown.
  const notRead = () => screen.queryByTestId("download-card-not-read")?.textContent ?? "";

  it("a desk that stops answering: the card says it did not answer, asks every 30 s, and shows it again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    const quiet = remoteRow("downloading", { unanswered: "desk did not answer just now; this is what it said last." });
    hooks.downloads = [
      [remoteRow("downloading")],
      said("unanswered", [quiet]), said("unanswered", [quiet]), said("unanswered", [quiet]),
      said("unanswered", [quiet]), said("unanswered", [quiet]),
      said("unanswered"), said("unanswered"),
      [remoteRow("downloading", { percent: 90, bytes_done: 4_680_000_000 })],
    ];
    render(<ConfigCards cards={card("peer-0123456789~dl_1", "desk · Ollama")} onSettle={() => {}} />);
    await flush();
    expect(words()).toContain("50%");
    for (let i = 0; i < 5; i++) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS);
      });
    }
    expect(downloadReads()).toBe(6);
    expect(words()).toContain("desk did not answer just now");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS);
    });
    expect(downloadReads()).toBe(7);
    expect(notRead()).toBe(notReadWords("desk · Ollama", "unanswered"));
    expect(notRead()).toMatch(/^desk · Ollama did not answer just now, so how far this download got is not known here/);
    expect(unlisted()).toBe("");
    expect(screen.queryByTestId("download-card-row")).toBeNull();
    // Asked again, every 30 s while it does not answer.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS);
    });
    expect(downloadReads()).toBe(7);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(NOT_READ_POLL_MS - REMOTE_POLL_MS);
    });
    expect(downloadReads()).toBe(8);
    expect(notRead()).toMatch(/did not answer just now/);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(NOT_READ_POLL_MS);
    });
    expect(downloadReads()).toBe(9);
    // It answers again with the download still running: shown, every 3 s again.
    expect(words()).toContain("90%");
    expect(notRead()).toBe("");
    expect(unlisted()).toBe("");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS);
    });
    expect(downloadReads()).toBe(10);
  });

  it("a card nothing places (it names no pairing): never says it is asked again, names Check, reads every 30 s", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    hooks.downloads = [[], [remoteRow("downloading", { percent: 60, bytes_done: 3_120_000_000 })]];
    render(<ConfigCards cards={card("peer-0123456789~dl_1", "desk · Ollama")} onSettle={() => {}} />);
    await flush();
    expect(notRead()).toBe(notReadWords("desk · Ollama", ""));
    expect(notRead()).toMatch(/^This computer cannot see the downloads on desk · Ollama just now/);
    expect(notRead()).toContain("Check on Your other computers asks that computer again.");
    expect(notRead()).not.toContain("asked again every 30 seconds");
    expect(unlisted()).toBe("");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(NOT_READ_POLL_MS - 10);
    });
    expect(downloadReads()).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20);
    });
    expect(downloadReads()).toBe(2);
    expect(words()).toContain("60%");
  });

  // 43-c (fourth review): a desk that said no (its switch went off) was
  // forgotten, so its servers left `read` and the card said "asked again
  // every 30 seconds" forever while nothing asked it. `paired` names every
  // pairing, and the card the pairing its download runs through.
  const PAIRING = "peer_0a1b2c3d4e5f";
  const byPairing = (how: string | null, rows: Record<string, unknown>[] = [], read: Record<string, string> = {}): ListAnswer => {
    const paired: Record<string, string> | null =
      how === null ? null : how === "gone" ? { peer_other: "answered" } : { [PAIRING]: how };
    return { downloads: rows, read, paired };
  };

  it("a desk that said no before the card read: says so at once, and nothing is read again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    hooks.downloads = [byPairing("refused")];
    render(<ConfigCards cards={card("peer-0123456789~dl_1", "desk · Ollama", PAIRING)} onSettle={() => {}} />);
    await flush();
    expect(notRead()).toBe(notReadWords("desk · Ollama", "refused"));
    expect(notRead()).toMatch(/^desk · Ollama no longer lets this computer see its downloads/);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(NOT_READ_POLL_MS * 3);
    });
    expect(downloadReads()).toBe(1);
  });

  it("a computer no longer paired (the list does not name its pairing): says so, and nothing is read again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    hooks.downloads = [[remoteRow("downloading")], byPairing("gone")];
    render(<ConfigCards cards={card("peer-0123456789~dl_1", "desk · Ollama", PAIRING)} onSettle={() => {}} />);
    await flush();
    expect(words()).toContain("50%");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS);
    });
    expect(downloadReads()).toBe(2);
    expect(notRead()).toBe(notReadWords("desk · Ollama", "unpaired"));
    expect(notRead()).toMatch(/^desk · Ollama can no longer be asked from this computer \(the pairing was removed, or has to be made again\)/);
    expect(unlisted()).toBe("");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(NOT_READ_POLL_MS * 3);
    });
    expect(downloadReads()).toBe(2);
  });

  it("a desk not heard from since this computer started: did not answer, asked every 30 s, shown when it answers", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    hooks.downloads = [
      byPairing("unanswered"),
      byPairing("unanswered"),
      byPairing("answered", [remoteRow("downloading", { percent: 60, bytes_done: 3_120_000_000 })],
        { "peer-0123456789": "answered" }),
    ];
    render(<ConfigCards cards={card("peer-0123456789~dl_1", "desk · Ollama", PAIRING)} onSettle={() => {}} />);
    await flush();
    expect(notRead()).toBe(notReadWords("desk · Ollama", "unanswered"));
    expect(notRead()).toContain("It is asked again every 30 seconds while this window is open.");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(NOT_READ_POLL_MS);
    });
    expect(downloadReads()).toBe(2);
    expect(notRead()).toMatch(/did not answer just now/);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(NOT_READ_POLL_MS);
    });
    expect(downloadReads()).toBe(3);
    expect(words()).toContain("60%");
    expect(notRead()).toBe("");
  });

  it("pairings the daemon could not read (paired null): never said to be no longer paired", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    hooks.downloads = [byPairing(null)];
    render(<ConfigCards cards={card("peer-0123456789~dl_1", "desk · Ollama", PAIRING)} onSettle={() => {}} />);
    await flush();
    expect(notRead()).toBe(notReadWords("desk · Ollama", ""));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(NOT_READ_POLL_MS);
    });
    expect(downloadReads()).toBe(2);
  });

  it("is placed by its server first, then by its pairing; a pairing the list does not name is gone", () => {
    const read = { "peer-0123456789": "unsent" } as const;
    expect(cardRead("peer-0123456789", PAIRING, read, { [PAIRING]: "refused" })).toBe("unsent");
    expect(cardRead("peer-9999999999", PAIRING, read, { [PAIRING]: "refused" })).toBe("refused");
    expect(cardRead("peer-9999999999", PAIRING, {}, { [PAIRING]: "" })).toBe("");
    expect(cardRead("peer-9999999999", PAIRING, {}, {})).toBe("unpaired");
    // Fifth review: this computer lost its token for a pairing it still has:
    // the same state, and a sentence true of both (never "no longer paired").
    expect(cardRead("peer-9999999999", PAIRING, {}, { [PAIRING]: "unpaired" })).toBe("unpaired");
    expect(notReadWords("desk · Ollama", "unpaired")).not.toContain("no longer paired");
    expect(notReadWords("desk · Ollama", "unpaired")).toContain("the pairing was removed, or has to be made again");
    expect(cardRead("peer-9999999999", PAIRING, {}, null)).toBe("");
    expect(cardRead("peer-9999999999", "", {}, {})).toBe("");
    // The card keeps the pairing it was given; junk is dropped.
    const [kept] = card("peer-0123456789~dl_1", "desk · Ollama", PAIRING);
    expect(kept).toMatchObject({ pairing: PAIRING });
    const [junk] = decodeConfigCards([{ kind: "download", id: "x~dl_1", node_id: "x", pairing: "<b>no</b>" }]);
    expect("pairing" in junk).toBe(false);
  });

  it("a desk that answered without its downloads says that, never that it no longer lists it", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    hooks.downloads = [said("unsent")];
    render(<ConfigCards cards={card("peer-0123456789~dl_1", "desk · Ollama")} onSettle={() => {}} />);
    await flush();
    expect(notRead()).toBe(notReadWords("desk · Ollama", "unsent"));
    expect(notRead()).toMatch(/^desk · Ollama answered without its downloads just now/);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(NOT_READ_POLL_MS * 2);
    });
    expect(downloadReads()).toBe(3);
    expect(unlisted()).toBe("");
  });

  it("a desk that says no for good: says so, and nothing is read again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    hooks.downloads = [[remoteRow("downloading")], said("refused")];
    render(<ConfigCards cards={card("peer-0123456789~dl_1", "desk · Ollama")} onSettle={() => {}} />);
    await flush();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS);
    });
    expect(downloadReads()).toBe(2);
    expect(notRead()).toBe(notReadWords("desk · Ollama", "refused"));
    expect(notRead()).toMatch(/^desk · Ollama no longer lets this computer see its downloads/);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(NOT_READ_POLL_MS * 3);
    });
    expect(downloadReads()).toBe(2);
  });

  it("never reads again before its first read has answered (one read at a time)", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    hooks.downloads = [[remoteRow("downloading")]];
    hooks.slow = true;
    render(<ConfigCards cards={card("peer-0123456789~dl_1", "desk · Ollama")} onSettle={() => {}} />);
    await flush();
    expect(downloadReads()).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS * 3);
    });
    expect(downloadReads()).toBe(1);
    await act(async () => {
      hooks.release?.();
      await Promise.resolve();
    });
    expect(words()).toContain("50%");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REMOTE_POLL_MS);
    });
    expect(downloadReads()).toBe(2);
  });

  it("a row kept while its computer did not answer says so", () => {
    const row = decodeDownload(remoteRow("downloading", { unanswered: "desk did not answer just now; this is what it said last." }));
    expect(progressWords(row!)).toContain("desk did not answer just now");
    // Only another computer's row can say it (this PC's own never does).
    const here = decodeDownload({ ...remoteRow("downloading"), remote: false, unanswered: "x did not answer" });
    expect(progressWords(here!)).not.toContain("did not answer");
  });
});

describe("words", () => {
  it("Activity says which computer asked for a model to be loaded", () => {
    const detail = eventDetail("model.loaded", {
      name: "Qwen3 8B", server: "desk · Ollama", by: "computer", asked_by: "laptop",
    });
    expect(detail).toEqual(["Qwen3 8B", "desk · Ollama", "asked by laptop"]);
  });

  it("LM Studio and llama.cpp have their own names", () => {
    expect(kindLabel("lmstudio" as never)).toBe("LM Studio");
    expect(kindLabel("llamacpp" as never)).toBe("llama.cpp");
  });
});
