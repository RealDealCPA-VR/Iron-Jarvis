/**
 * Idea 33-c, D-33.2: Model servers › Models › Speech model for recordings.
 *
 *  - Before the press, the card says what the large speech model costs (G10):
 *    its download, its disk and the memory its publisher says it can use.
 *  - Get it starts the download; while it runs the card says how far it has
 *    got and offers Cancel; once it is here it says recordings are heard with
 *    it and offers Remove.
 *  - A refusal (a drive too full) is said in words.
 *
 * The REAL SpeechModelCard; only the transport is mocked.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const hooks = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    FakeApiError,
    view: {} as Record<string, unknown>,
    posts: [] as string[],
    dels: [] as string[],
    refuse: "" as string,
  };
});

vi.mock("@/lib/api", () => ({
  API_BASE: "http://api.test",
  ijToken: () => "tok",
  ApiError: hooks.FakeApiError,
  get: vi.fn(() => Promise.resolve(hooks.view)),
  post: vi.fn((path: string) => {
    hooks.posts.push(path);
    if (hooks.refuse) return Promise.reject(new hooks.FakeApiError(hooks.refuse, 409));
    if (path.endsWith("/download")) return Promise.resolve({ ...hooks.view, state: "downloading", percent: 0 });
    return Promise.resolve({ ...hooks.view, state: "cancelled", words: "The download was cancelled." });
  }),
  del: vi.fn((path: string) => {
    hooks.dels.push(path);
    return Promise.resolve({ ...hooks.view, state: "none" });
  }),
}));

import { SpeechModelCard, speechModelLine, type SpeechModelView } from "@/components/fleet/SpeechModelCard";
import { RecordingCard, SPEECH_OFFER_LINK } from "@/components/chat/RecordingCard";
import { decodeRecordingCard, type RecordingCard as RecCard } from "@/lib/recording";
import { LIBRARY_HREF } from "@/lib/modelLibrary";

const COST =
  "1.9 GB to download from alphacephei.com, the publisher of the small speech model that comes with the app; " +
  "2.9 GB of disk once unpacked (the download itself is removed after); its publisher says models of its size " +
  "can use up to 16 GB of memory while a recording is heard, and this PC has 32 GB";

function view(over: Partial<SpeechModelView> = {}): SpeechModelView {
  return {
    name: "vosk-model-en-us-0.22",
    title: "Large English speech model",
    state: "none",
    percent: 0,
    size: "1.9 GB",
    cost: COST,
    words: "",
    offered: true,
    ...over,
  };
}

beforeEach(() => {
  hooks.view = view() as unknown as Record<string, unknown>;
  hooks.posts = [];
  hooks.dels = [];
  hooks.refuse = "";
});
afterEach(() => cleanup());

describe("the large speech model on the Models tab", () => {
  it("says its cost before the press, and Get it starts the download", async () => {
    render(<SpeechModelCard />);
    const cost = await screen.findByTestId("speech-model-cost");
    expect(cost.textContent).toContain("1.9 GB to download");
    expect(cost.textContent).toContain("2.9 GB of disk once unpacked");
    expect(cost.textContent).toContain("up to 16 GB of memory");
    fireEvent.click(screen.getByTestId("speech-model-get"));
    await waitFor(() =>
      expect(screen.getByTestId("speech-model-line").textContent).toBe("Downloading the large speech model: 0%"),
    );
    expect(hooks.posts).toEqual(["/fleet/speech-model/download"]);
    expect(screen.getByTestId("speech-model-cancel")).toBeTruthy();
    expect(screen.queryByTestId("speech-model-cost")).toBeNull();
  });

  it("says a refusal in words", async () => {
    hooks.refuse =
      "Not downloaded: the large English speech model needs 4.8 GB of disk while it is unpacked and the drive has 3.0 GB free; it would leave less than a tenth of the drive free. Make room on that drive first.";
    render(<SpeechModelCard />);
    fireEvent.click(await screen.findByTestId("speech-model-get"));
    await waitFor(() => expect(screen.getByText(/less than a tenth of the drive free/)).toBeTruthy());
  });

  it("once it is here, says recordings are heard with it and offers Remove", async () => {
    hooks.view = view({ state: "ready", percent: 100 }) as unknown as Record<string, unknown>;
    render(<SpeechModelCard />);
    await waitFor(() =>
      expect(screen.getByTestId("speech-model-line").textContent).toBe(
        "The large speech model is on this PC. Recordings turned into text here are heard with it.",
      ),
    );
    expect(screen.queryByTestId("speech-model-get")).toBeNull();
    fireEvent.click(screen.getByTestId("speech-model-remove"));
    await waitFor(() => expect(screen.getByTestId("speech-model-get")).toBeTruthy());
    expect(hooks.dels).toEqual(["/fleet/speech-model"]);
  });

  it("says a failed download's own words", () => {
    expect(speechModelLine(view({ state: "failed", words: "The download stopped: it did not match." }))).toBe(
      "The download stopped: it did not match.",
    );
  });
});

// Review: the once-only offer is drawn by the recording's card itself, from
// the job's record, never left to the reply's wording.
const OFFER =
  "A larger speech model would hear long recordings like this one better than the small one that comes with " +
  `the app: ${COST}. To get it, say "download the large speech model", or press Get it on Model servers › ` +
  "Models. It is heard on this PC like the small one; nothing you record is sent anywhere. This is offered once.";

function recording(extra: Record<string, unknown> = {}): RecCard {
  return decodeRecordingCard({
    kind: "recording",
    recording_id: "rec_0123456789abcdef",
    source_name: "long call.wav",
    status: "done",
    heard_s: 630,
    total_s: 630,
    on_this_pc: true,
    made_words: "Made on this PC by the small offline speech model.",
    transcript: "C:\\Calls\\long call transcript.md",
    ...extra,
  }) as RecCard;
}

describe("the large speech model's offer on a recording's card", () => {
  it("is drawn with its cost and a way to get it", () => {
    render(<RecordingCard card={recording({ speech_model_offer: OFFER })} onSettle={() => {}} />);
    const box = screen.getByTestId("recording-speech-offer");
    expect(box.textContent).toContain("1.9 GB to download");
    expect(box.textContent).toContain("up to 16 GB of memory");
    const open = screen.getByTestId("recording-speech-offer-open");
    expect(open.textContent).toBe(SPEECH_OFFER_LINK);
    expect(open.getAttribute("href")).toBe(LIBRARY_HREF);
  });

  it("is absent from every other card", () => {
    render(<RecordingCard card={recording()} onSettle={() => {}} />);
    expect(screen.queryByTestId("recording-speech-offer")).toBeNull();
    expect(recording({ speech_model_offer: 7 }).speech_model_offer).toBe("");
  });
});
