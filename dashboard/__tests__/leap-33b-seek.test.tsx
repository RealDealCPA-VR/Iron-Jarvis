/**
 * Idea 33-b: a time you can press, and Stop.
 *
 * - Pressing "[23:05]" beside a decision on the recording's card asks the
 *   chat page to open THE RECORDING beside the chat at 23:05 (in seconds),
 *   with the recording's id for its transcript; where no panel answers (Quick
 *   Ask's window) the card says where it plays.
 * - The panel (DocPreview) plays a recording: a video with its picture, a
 *   sound file as sound. Its address ends in `#t=<seconds>`, it starts
 *   playing there, the transcript's line for that moment is lit and scrolled
 *   into view, and each line's time plays from there.
 * - While it works the card has a quiet Stop (the one main button stays
 *   "Write the notes"): pressing it posts the stop and the card says
 *   "Stopping…" until the record moves on.
 * - The words are in VOCABULARY.md; every row wraps at 390 px.
 *
 * Driven through the real RecordingCard, DocPreview and MediaPreview; only
 * the transport is a stand-in.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status: number) {
      super(message);
      this.status = status;
    }
  }
  return { API_BASE: "http://api.test", get: H.get, post: H.post, ApiError, ijToken: () => "tok" };
});

// The real words, counted: a transcript row asks for its "Play … from …"
// words each time it is drawn (light on the PC, below).
vi.mock("@/lib/recording", async (importOriginal) => {
  const real = await importOriginal<typeof import("@/lib/recording")>();
  return { ...real, playFromWords: vi.fn(real.playFromWords) };
});

import { Profiler } from "react";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { RecordingCard } from "@/components/chat/RecordingCard";
import { DocPreview } from "@/components/chat/DocPreview";
import { MediaPreview } from "@/components/chat/MediaPreview";
import {
  clockOf,
  decodeRecordingCard,
  decodeRecordingLines,
  lineAt,
  mediaSrc,
  playFromWords,
  type RecordingCard as Card,
} from "@/lib/recording";
import { OPEN_PLACE_EVENT, openPlace, placeKey, type SourceAt } from "@/lib/sourceLink";

const DASH = join(__dirname, "..");
const ID = "rec_0123456789abcdef";
const VIDEO = "C:\\Work\\call.mp4";

function raw(extra: Record<string, unknown> = {}) {
  return {
    kind: "recording",
    recording_id: ID,
    source_name: "call.mp4",
    source: VIDEO,
    status: "done",
    heard_s: 4360,
    total_s: 4360,
    progress_words: "72 of 72 minutes",
    who: "the offline speech model on this PC",
    on_this_pc: true,
    made_words: "Made on this PC by the small offline speech model.",
    transcriber_note: "",
    transcript: "C:\\Work\\call transcript.md",
    notes: "C:\\Work\\call notes.md",
    words: 9120,
    length_words: "1 h 12 min",
    cut_words: "",
    notes_by: "Ollama on this PC",
    counts: { decisions: 1, you_owe: 1, they_owe: 0, dropped: 0 },
    counts_words: "1 decision, 1 thing you owe",
    dropped_words: "",
    who_owes_words: "Who owes what is read from the words.",
    items: {
      decisions: [{ time: "23:05", seconds: 1385, note: "The launch moves to May." }],
      you_owe: [{ time: "41:10", seconds: 2470, note: "Send the plan on Friday." }],
      they_owe: [],
    },
    offer: null,
    notes_why: "",
    error: "",
    stoppable: false,
    stopping: false,
    media: "video",
    ...extra,
  };
}

const card = (extra: Record<string, unknown> = {}) => decodeRecordingCard(raw(extra)) as Card;

const LINES = {
  recording_id: ID,
  source: VIDEO,
  media: "video",
  truncated: false,
  lines: [
    { start: 1371, time: "22:51", text: "so the plan is to wait for the numbers" },
    { start: 1385, time: "23:05", text: "we decided to move the launch to may" },
    { start: 1399, time: "23:19", text: "maria will check the budget by friday" },
  ],
};

let scrolled: Element[] = [];
let played: HTMLMediaElement[] = [];

beforeEach(() => {
  H.get.mockReset();
  H.post.mockReset();
  scrolled = [];
  played = [];
  // jsdom draws nothing and plays nothing: record what was asked of it.
  Element.prototype.scrollIntoView = function (this: Element) {
    scrolled.push(this);
  } as typeof Element.prototype.scrollIntoView;
  Object.defineProperty(HTMLMediaElement.prototype, "play", {
    configurable: true,
    value(this: HTMLMediaElement) {
      played.push(this);
      return Promise.resolve();
    },
  });
});

afterEach(() => {
  cleanup();
});

function routeGets(preview: Record<string, unknown>, lines: unknown = LINES) {
  H.get.mockImplementation(async (p: string) => {
    if (p.startsWith("/documents/places")) return { places: [] };
    if (p.startsWith("/documents/siblings")) return { files: [] };
    if (p.startsWith("/documents/preview")) return preview;
    if (p === `/documents/recording/${ID}/lines`) return lines;
    throw new Error(`unexpected GET ${p}`);
  });
}

describe("a time you can press", () => {
  it("opens the recording beside the chat at that second, with its transcript", () => {
    const asked: { path: string; at: SourceAt }[] = [];
    const answer = (e: Event) => {
      asked.push((e as CustomEvent<{ path: string; at: SourceAt }>).detail);
      e.preventDefault();
    };
    window.addEventListener(OPEN_PLACE_EVENT, answer);
    try {
      render(<RecordingCard card={card()} onSettle={() => {}} />);
      fireEvent.click(screen.getByRole("button", { name: "Play call.mp4 from 23:05" }));
    } finally {
      window.removeEventListener(OPEN_PLACE_EVENT, answer);
    }
    expect(asked).toEqual([{ path: VIDEO, at: { time: 1385, recording: ID } }]);
    // Answered: nothing is said on the card.
    expect(screen.queryByText("call.mp4 plays beside the chat in the main window.")).toBeNull();
  });

  it("says where it plays when no panel answers (Quick Ask's window)", () => {
    render(<RecordingCard card={card()} onSettle={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Play call.mp4 from 41:10" }));
    expect(screen.getByText("call.mp4 plays beside the chat in the main window.")).toBeTruthy();
  });

  it("another time is another place: the panel opens again there", () => {
    expect(placeKey({ time: 1385 })).not.toBe(placeKey({ time: 2470 }));
    expect(placeKey({ line: 3 })).toBe(placeKey({ line: 3 }));
  });
});

describe("the panel plays it from that second", () => {
  it("a video: its address ends in #t=, it plays there, the line is lit and in view", async () => {
    routeGets({ kind: "media", media: "video", name: "call.mp4", path: VIDEO, suffix: ".mp4" });
    const { container } = render(
      <DocPreview path={VIDEO} onClose={() => {}} at={{ time: 1385, recording: ID }} />,
    );
    const lit = await screen.findByText("we decided to move the launch to may");
    const video = container.querySelector("video") as HTMLVideoElement;
    expect(video).toBeTruthy();
    expect(container.querySelector("audio")).toBeNull();
    expect(video.getAttribute("src")).toBe(
      `http://api.test/documents/file?path=${encodeURIComponent(VIDEO)}&token=tok#t=1385`,
    );
    expect(screen.getByText("Playing from 23:05")).toBeTruthy();
    const row = lit.closest("li") as HTMLElement;
    expect(row.getAttribute("data-lit")).toBe("true");
    expect(container.querySelectorAll('[data-lit="true"]')).toHaveLength(1);
    await waitFor(() => expect(scrolled).toContain(row));
    // A figure's place box is not drawn for a time.
    expect(screen.queryByText("How this was worked out")).toBeNull();
    // Its metadata loads: it starts at that second and plays.
    fireEvent.loadedMetadata(video);
    expect(video.currentTime).toBe(1385);
    expect(played).toContain(video);
  });

  it("a sound file plays as sound; a line's time plays from there and lights it", async () => {
    routeGets({ kind: "media", media: "audio", name: "memo.m4a", path: "C:\\Work\\memo.m4a", suffix: ".m4a" });
    const { container } = render(
      <DocPreview path={"C:\\Work\\memo.m4a"} onClose={() => {}} at={{ time: 1385, recording: ID }} />,
    );
    await screen.findByText("we decided to move the launch to may");
    const audio = container.querySelector("audio") as HTMLAudioElement;
    expect(audio).toBeTruthy();
    expect(container.querySelector("video")).toBeNull();
    expect(audio.getAttribute("src")?.endsWith("#t=1385")).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Play memo.m4a from 23:19" }));
    expect(audio.currentTime).toBe(1399);
    expect(played).toContain(audio);
    const row = screen.getByText("maria will check the budget by friday").closest("li") as HTMLElement;
    expect(row.getAttribute("data-lit")).toBe("true");
  });

  it("a time at 00:00 plays from the start, and 'Playing from' follows the last time pressed", async () => {
    routeGets({ kind: "media", media: "audio", name: "memo.m4a", path: "C:\\Work\\memo.m4a", suffix: ".m4a" });
    const { container } = render(
      <DocPreview path={"C:\\Work\\memo.m4a"} onClose={() => {}} at={{ time: 0, recording: ID }} />,
    );
    await screen.findByText("we decided to move the launch to may");
    const audio = container.querySelector("audio") as HTMLAudioElement;
    expect(audio.getAttribute("src")?.includes("#t=")).toBe(false);
    expect(screen.getByTestId("media-preview-from").textContent).toBe("Playing from 00:00");
    // Its metadata loads: a press at 00:00 plays, as any other press does.
    fireEvent.loadedMetadata(audio);
    expect(audio.currentTime).toBe(0);
    expect(played).toContain(audio);
    fireEvent.click(screen.getByRole("button", { name: "Play memo.m4a from 23:19" }));
    expect(screen.getByTestId("media-preview-from").textContent).toBe("Playing from 23:19");
  });

  it("the same time pressed again on the card plays from it again", async () => {
    routeGets({ kind: "media", media: "video", name: "call.mp4", path: VIDEO, suffix: ".mp4" });
    const { container } = render(
      <DocPreview path={VIDEO} onClose={() => {}} at={{ time: 1385, recording: ID }} />,
    );
    await screen.findByText("we decided to move the launch to may");
    const video = container.querySelector("video") as HTMLVideoElement;
    video.currentTime = 1500; // it has played on
    played = [];
    // The same place is asked for again (the panel is not opened anew).
    openPlace(VIDEO, { time: 1385, recording: ID });
    expect(video.currentTime).toBe(1385);
    expect(played).toContain(video);
    // Another file's time is not this player's.
    openPlace("C:\\Work\\other.mp4", { time: 10, recording: ID });
    expect(video.currentTime).toBe(1385);
  });

  it("light on the PC: a time inside the lit line draws nothing again; the next line redraws two rows", async () => {
    routeGets({});
    let commits = 0;
    const { container } = render(
      <Profiler id="panel" onRender={() => { commits += 1; }}>
        <MediaPreview media="video" path={VIDEO} fileUrl="http://api.test/f" name="call.mp4" time={1385}
                      recording={ID} openWith="Films & TV" />
      </Profiler>,
    );
    const row = (await screen.findByText("we decided to move the launch to may")).closest("li") as HTMLElement;
    await waitFor(() => expect(row.getAttribute("data-lit")).toBe("true"));
    const video = container.querySelector("video") as HTMLVideoElement;
    const before = commits;
    vi.mocked(playFromWords).mockClear();
    // It plays on inside the same line (the player says so ~4 times a second).
    for (const t of [1386, 1389.5, 1393.25, 1398.7]) {
      video.currentTime = t;
      fireEvent.timeUpdate(video);
    }
    expect(commits).toBe(before);
    expect(playFromWords).not.toHaveBeenCalled();
    // Into the next line: one draw, and only the two rows whose light changed.
    video.currentTime = 1400;
    fireEvent.timeUpdate(video);
    const next = screen.getByText("maria will check the budget by friday").closest("li") as HTMLElement;
    expect(next.getAttribute("data-lit")).toBe("true");
    expect(row.getAttribute("data-lit")).toBeNull();
    expect(commits).toBe(before + 1);
    expect(playFromWords).toHaveBeenCalledTimes(2);
  });

  it("before its transcript is ready it says so, and still plays", async () => {
    routeGets({ kind: "media", media: "audio", name: "memo.m4a", path: "C:\\Work\\memo.m4a", suffix: ".m4a" },
      { ...LINES, lines: [] });
    const { container } = render(
      <DocPreview path={"C:\\Work\\memo.m4a"} onClose={() => {}} at={{ time: 30, recording: ID }} />,
    );
    expect(await screen.findByText("The transcript is not ready yet.")).toBeTruthy();
    expect(container.querySelector("audio")?.getAttribute("src")?.endsWith("#t=30")).toBe(true);
  });

  it("the pure parts: the time words, the lit line, the address", () => {
    expect(clockOf(1385)).toBe("23:05");
    expect(clockOf(3725)).toBe("1:02:05");
    expect(clockOf(65, true)).toBe("0:01:05");
    const { lines } = decodeRecordingLines(LINES);
    expect(lineAt(lines, 1384)).toBe(0);
    expect(lineAt(lines, 1385)).toBe(1);
    expect(lineAt(lines, 5000)).toBe(2);
    expect(lineAt(lines, 10)).toBe(-1);
    expect(mediaSrc("u", 1385.7)).toBe("u#t=1385");
    expect(mediaSrc("u", 0)).toBe("u");
    expect(decodeRecordingLines({ lines: [{ start: 1, time: "soon", text: "x" }] }).lines).toEqual([]);
  });
});

describe("Stop", () => {
  it("while it is heard: a quiet Stop posts the stop, then the card says Stopping…", async () => {
    const running = card({ status: "hearing", heard_s: 600, total_s: 10800, progress_words: "10 of 180 minutes",
                           transcript: "", notes: "", counts_words: "", stoppable: true });
    H.post.mockResolvedValueOnce({ ok: true, card: raw({ status: "hearing", heard_s: 600, total_s: 10800,
                                                         transcript: "", notes: "", stoppable: false,
                                                         stopping: true }) });
    render(<RecordingCard card={running} onSettle={() => {}} />);
    const stop = screen.getByRole("button", { name: "Stop" });
    expect(stop.className).not.toContain("btn-accent");
    // Its notes still follow (by the usual rules), and the button says so.
    expect(stop.getAttribute("title")).toBe(
      "Stop here: the part heard so far is kept as the transcript, and its notes follow as usual",
    );
    fireEvent.click(stop);
    await screen.findByText("Stopping…");
    expect(H.post).toHaveBeenCalledWith(`/documents/recording/${ID}/stop`, {});
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
  });

  it("no Stop on a recording that is done, nor before the record offers it", () => {
    render(<RecordingCard card={card()} onSettle={() => {}} />);
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
    cleanup();
    render(<RecordingCard card={card({ status: "notes", stoppable: false })} onSettle={() => {}} />);
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
    // The decoder never offers Stop on a recording that is not working.
    expect(decodeRecordingCard(raw({ status: "done", stoppable: true }))?.stoppable).toBe(false);
  });

  it("a stop that is refused says why", async () => {
    H.post.mockResolvedValueOnce({ ok: false, why: "It is not being worked on now, so there is nothing to stop.",
                                   card: raw() });
    render(<RecordingCard card={card({ status: "notes", stoppable: true })} onSettle={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    expect(await screen.findByText("It is not being worked on now, so there is nothing to stop.")).toBeTruthy();
  });
});

describe("calm", () => {
  it("the new words are in VOCABULARY.md", () => {
    const vocab = readFileSync(join(DASH, "..", "VOCABULARY.md"), "utf-8");
    for (const w of ["Play meeting.mp4 from 23:05", "Playing from 23:05", "**Transcript**",
                     "The transcript is not ready yet.", "plays beside the chat in the main window.",
                     "**Stopping…**", "You stopped it after", "The notes were not written: you stopped them.",
                     "**Stopping meeting.mp4.**", "stopped making progress after", "took too long and was stopped after",
                     "could not be played here. Try Download or Open in",
                     "lines are shown here; the whole transcript is in its file."]) {
      expect(vocab).toContain(w);
    }
  });
  it("still one main button, and the panel's rows wrap", () => {
    const card = readFileSync(join(DASH, "components", "chat", "RecordingCard.tsx"), "utf-8");
    expect(card.match(/variant="primary"/g)).toHaveLength(1);
    const media = readFileSync(join(DASH, "components", "chat", "MediaPreview.tsx"), "utf-8");
    expect(media).toContain("[overflow-wrap:anywhere]");
    expect(media).not.toMatch(/\bw-\[\d{3,}px\]|\bmin-w-\[(?:[4-9]\d\d|\d{4,})px\]/);
  });
});
