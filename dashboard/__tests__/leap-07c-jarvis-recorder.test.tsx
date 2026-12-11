/**
 * Next leaps 07-c: record a task in the Jarvis browser itself, on its card.
 *
 *  - Record a task starts it (POST /browser/jarvis/record/start); it is not
 *    offered while the Jarvis browser is off or its sign-in window is open.
 *  - While recording: the note, the step count, and Stop.
 *  - Stop shows the steps in plain words for review; Remove drops one; a
 *    check of what shows it worked is added; Save posts the kept steps, the
 *    name and the checks to POST /browser/recordings; nothing before Save.
 *  - A recording that ended by itself offers Review it.
 *  - The card draws it.
 *
 * Only the network (lib/api) is a double.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({
  posts: [] as { path: string; body: unknown }[],
  stopReply: {} as unknown,
}));

vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {},
  post: vi.fn(async (path: string, body: unknown) => {
    H.posts.push({ path, body });
    if (path === "/browser/jarvis/record/stop") return H.stopReply;
    if (path === "/browser/recordings") return { ok: true, words: "Saved “Export the weekly report”." };
    return { recording: true, already: false };
  }),
}));

import {
  JarvisRecorder,
  RECORD_A_TASK,
  RECORDING_NOTE,
  REVIEW_IT,
  stepWords,
} from "@/components/browser/JarvisRecorder";

const DASH = join(__dirname, "..");
const read = (p: string) => readFileSync(join(DASH, p), "utf-8").replace(/\r\n/g, "\n");

const STEPS = [
  { kind: "navigate", url: "https://reports.example/weekly" },
  { kind: "type", target: { role: "textbox", name: "Week" }, sensitive: false },
  { kind: "click", target: { role: "button", name: "Export" } },
];

beforeEach(() => {
  H.posts.length = 0;
  H.stopReply = { steps: STEPS, dropped: 0, ended: "" };
});
afterEach(() => cleanup());

function idle(props: Partial<Parameters<typeof JarvisRecorder>[0]> = {}) {
  const changed = vi.fn();
  render(
    <JarvisRecorder
      access="interactive"
      windowOpen={false}
      recording={false}
      recordedSteps={0}
      recordingEnded=""
      onChanged={changed}
      {...props}
    />,
  );
  return changed;
}

describe("JarvisRecorder", () => {
  it("starts a recording, and is not offered while off or while the window is open", async () => {
    const changed = idle();
    fireEvent.click(screen.getByText(RECORD_A_TASK));
    await waitFor(() => expect(H.posts).toEqual([{ path: "/browser/jarvis/record/start", body: undefined }]));
    expect(changed).toHaveBeenCalled();
    cleanup();
    idle({ access: "off" });
    expect((screen.getByText(RECORD_A_TASK) as HTMLButtonElement).disabled).toBe(true);
    cleanup();
    idle({ windowOpen: true });
    expect((screen.getByText(RECORD_A_TASK) as HTMLButtonElement).disabled).toBe(true);
  });

  it("says it is recording, with the steps so far and Stop", () => {
    idle({ recording: true, recordedSteps: 4 });
    expect(screen.getByTestId("jarvis-recording").textContent).toContain(RECORDING_NOTE);
    expect(screen.getByTestId("jarvis-recording").textContent).toContain("4 steps so far.");
    expect(screen.getByTestId("jarvis-recording-stop")).toBeTruthy();
  });

  it("reviews the steps, removes one, adds a check and saves", async () => {
    const props = {
      access: "interactive", windowOpen: false, recordedSteps: 3, recordingEnded: "", onChanged: vi.fn(),
    };
    const view = render(<JarvisRecorder {...props} recording={true} />);
    fireEvent.click(screen.getByTestId("jarvis-recording-stop"));
    await waitFor(() => expect(screen.getByTestId("jarvis-recording-review")).toBeTruthy());
    // The card read itself again after Stop: no longer recording.
    view.rerender(<JarvisRecorder {...props} recording={false} />);
    expect(screen.getByTestId("jarvis-recording-step-0").textContent).toContain("Open https://reports.example/weekly");
    expect(screen.getByTestId("jarvis-recording-step-1").textContent).toContain("Type into textbox “Week” (asked each time)");
    // Nothing is saved before Save.
    expect(H.posts.map((p) => p.path)).toEqual(["/browser/jarvis/record/stop"]);
    const save = screen.getByTestId("jarvis-recording-save") as HTMLButtonElement;
    expect(save.disabled).toBe(true); // no name yet
    fireEvent.click(screen.getAllByText("Remove")[2]); // the Export click
    fireEvent.change(screen.getByTestId("jarvis-recording-name"), { target: { value: "Export the weekly report" } });
    fireEvent.click(screen.getByText("Add a check"));
    fireEvent.change(screen.getByLabelText("Check 1: the words"), { target: { value: "Your report is ready" } });
    fireEvent.click(screen.getByTestId("jarvis-recording-save"));
    await waitFor(() => expect(H.posts.length).toBe(2));
    expect(H.posts[1]).toEqual({
      path: "/browser/recordings",
      body: {
        name: "Export the weekly report",
        steps: STEPS.slice(0, 2),
        proof: [{ kind: "text_present", value: "Your report is ready" }],
      },
    });
    await waitFor(() => expect(screen.getByTestId("jarvis-recording-note").textContent).toContain("Saved"));
  });

  it("offers Review it for a recording that ended by itself", async () => {
    H.stopReply = { steps: STEPS.slice(0, 1), dropped: 0, ended: "The recording window was closed." };
    idle({ recordingEnded: "The recording window was closed." });
    expect(screen.getByTestId("jarvis-recording-ended").textContent).toBe("The recording window was closed.");
    fireEvent.click(screen.getByText(REVIEW_IT));
    await waitFor(() => expect(screen.getByTestId("jarvis-recording-review")).toBeTruthy());
    expect(screen.getByTestId("jarvis-recording-step-0").textContent).toContain("Open");
  });

  it("says a password step is typed by the person, and the card draws it", () => {
    expect(stepWords({ kind: "type", sensitive: true, target: { role: "textbox", name: "Password" } })).toBe(
      "Type into textbox “Password” (you type this yourself)",
    );
    expect(stepWords({ kind: "arrive", url: "https://a.example/done" })).toBe("Arrives at https://a.example/done");
    expect(read("components/browser/JarvisBrowserCard.tsx")).toContain("<JarvisRecorder");
  });
});
