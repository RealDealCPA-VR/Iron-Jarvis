/**
 * 22-c (R4.10): a failed check on a Build › Code session's pull request,
 * fixed by the same tool (hosted/ci_fix_app.py). The watch writes its lines
 * as `notice` events with a `ci` mark; the fix itself is a hidden message
 * (`carry.why === "ci"`) drawn as Iron Jarvis's quiet line, never the user's
 * bubble. The newest failed-checks line, while no reply runs and nothing was
 * sent after it, offers Fix it (an ordinary message) and, the first time
 * only, the card that asks once. The session is read again while watched.
 */
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

vi.mock("@/lib/api", () => {
  class MockApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    ApiError: MockApiError,
    get: vi.fn(async () => ({})),
    post: vi.fn(async () => ({})),
    put: vi.fn(async () => ({})),
    patch: vi.fn(async () => ({})),
    del: vi.fn(async () => ({})),
    API_BASE: "",
    ijToken: () => "",
    sseUrl: (p: string) => p,
  };
});
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: true }) }));
vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({ online: true, checking: false, health: null, refresh: () => {}, epoch: 0 }),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: () => {}, replace: () => {}, refresh: () => {} }),
  useSearchParams: () => new URLSearchParams(""),
  usePathname: () => "/terminals",
}));
vi.mock("next/link", async () => {
  const { createElement } = await import("react");
  return {
    default: ({ href, children, ...rest }: { href: string; children?: ReactNode }) =>
      createElement("a", { href, ...rest }, children),
  };
});

import { CodeConversation } from "@/components/buildCode/CodeConversation";
import {
  CODE_COMMANDS_REREAD_MS,
  backgroundRereadMs,
  decodeCodeEvent,
  decodeCodeSession,
  foldConversation,
  withNewerNotices,
  type CodeEvent,
} from "@/lib/buildApp";
import { carryLineWords, decodeCarryMark } from "@/lib/buildCodeCarry";
import { toActivity } from "@/components/NotificationBell";
import type { IJEvent } from "@/lib/types";
import { CI_ASK, CI_FIX_IT, CI_NO, CI_YES, ciOfferLive, decodeCiMark, type CiActions } from "@/lib/buildCodeCi";

afterEach(cleanup);

function events(raw: Record<string, unknown>[]): CodeEvent[] {
  return raw.map((e) => decodeCodeEvent(e)).filter((e): e is CodeEvent => !!e);
}

const OFFER = "Fix the failing checks on this session's pull request https://github.com/acme/proj/pull/7: CI / test.";
const FAILED_WORDS = "Checks failed on this session's pull request (#7): CI / test.";

const TURN = [
  { type: "user", at: "2026-12-04T10:00:00Z", text: "add a rate limit", files: [], turn: "t1" },
  { type: "text_done", at: "2026-12-04T10:00:03Z", item: "a1", text: "Added the limit.", turn: "t1" },
  { type: "done", at: "2026-12-04T10:00:04Z", stop: "completed", turn: "t1" },
];

function failedLine(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    type: "notice",
    at: "2026-12-04T10:05:00Z",
    text: FAILED_WORDS,
    ci: { kind: "checks_failed", round: 0, offer: OFFER, ask: true },
    ...over,
  };
}

function actions(over: Partial<CiActions> = {}): CiActions {
  return { onFixIt: vi.fn(), onAnswer: vi.fn(async () => null), unset: true, running: false, ...over };
}

describe("the watch's lines", () => {
  it("decode by whitelist and fold as one quiet line each", () => {
    expect(decodeCiMark({ kind: "pushed", round: 1 })).toEqual({ kind: "pushed", round: 1, offer: "", ask: false });
    expect(decodeCiMark({ round: 1 })).toBeNull();
    expect(decodeCiMark("checks_failed")).toBeNull();
    const rows = foldConversation(events([...TURN, failedLine()])).items;
    const last = rows[rows.length - 1];
    expect(last.kind === "notice" && last.ci?.offer).toBe(OFFER);
  });

  it("the fix message is Iron Jarvis's line, never the user's bubble", () => {
    const mark = decodeCarryMark({ why: "ci", round: 1, note: "Iron Jarvis sent Codex the failed checks to fix (round 1 of 3)." });
    expect(mark?.why).toBe("ci");
    expect(carryLineWords(mark!)).toBe("Iron Jarvis sent Codex the failed checks to fix (round 1 of 3).");
    const evs = events([
      ...TURN,
      failedLine({ ci: { kind: "checks_failed", round: 1 } }),
      { type: "user", at: "2026-12-04T10:05:01Z", text: "FROM IRON JARVIS, NOT FROM THE USER. Fix…", files: [], turn: "turn-ci-1",
        carry: { why: "ci", round: 1, note: "Iron Jarvis sent Codex the failed checks to fix (round 1 of 3)." } },
    ]);
    render(<CodeConversation items={foldConversation(evs).items} folder="D:\\shop" ciActions={actions()} />);
    expect(screen.getByTestId("code-carry").getAttribute("data-why")).toBe("ci");
    expect(screen.getAllByTestId("code-user")).toHaveLength(1);
    expect(screen.queryByText(/FROM IRON JARVIS/)).toBeNull();
  });

  it("a line written after the reply survives a re-read that keeps what is drawn", () => {
    const drawn = events([...TURN]);
    const saved = events([...TURN, failedLine()]);
    const kept = withNewerNotices(drawn, saved);
    expect(kept.filter((e) => e.type === "notice")).toHaveLength(1);
  });
});

describe("Fix it and the card that asks once", () => {
  it("the newest failed-checks line offers Fix it, which sends the offer as the user's message", () => {
    const a = actions({ unset: false });
    render(<CodeConversation items={foldConversation(events([...TURN, failedLine()])).items} folder="D:\\shop" ciActions={a} />);
    expect(screen.getByTestId("code-ci-line").textContent).toBe(FAILED_WORDS);
    fireEvent.click(screen.getByText(CI_FIX_IT));
    expect(a.onFixIt).toHaveBeenCalledWith(OFFER);
    expect(screen.queryByTestId("code-ci-card")).toBeNull();
  });

  it("asks once while the yes was never given; Yes and No are kept", async () => {
    const a = actions();
    render(<CodeConversation items={foldConversation(events([...TURN, failedLine()])).items} folder="D:\\shop" ciActions={a} />);
    expect(screen.getByText(CI_ASK)).toBeTruthy();
    fireEvent.click(screen.getByText(CI_YES));
    await waitFor(() => expect(a.onAnswer).toHaveBeenCalledWith(true));
    cleanup();
    const b = actions({ onAnswer: vi.fn(async () => "Iron Jarvis could not keep that answer.") });
    render(<CodeConversation items={foldConversation(events([...TURN, failedLine()])).items} folder="D:\\shop" ciActions={b} />);
    fireEvent.click(screen.getByText(CI_NO));
    await waitFor(() => expect(screen.getByTestId("code-ci-refused").textContent).toBe("Iron Jarvis could not keep that answer."));
    expect(b.onAnswer).toHaveBeenCalledWith(false);
  });

  it("nothing is offered while a reply runs, after a newer message, or on an older line", () => {
    const items = foldConversation(events([...TURN, failedLine()])).items;
    render(<CodeConversation items={items} folder="D:\\shop" ciActions={actions({ running: true })} />);
    expect(screen.queryByText(CI_FIX_IT)).toBeNull();
    expect(screen.queryByTestId("code-ci-card")).toBeNull();
    cleanup();
    const later = foldConversation(
      events([
        ...TURN,
        failedLine(),
        { type: "user", at: "2026-12-04T10:06:00Z", text: OFFER, files: [], turn: "t2" },
      ]),
    ).items;
    render(<CodeConversation items={later} folder="D:\\shop" ciActions={actions()} />);
    expect(screen.queryByText(CI_FIX_IT)).toBeNull();
    cleanup();
    const twice = foldConversation(
      events([...TURN, failedLine(), failedLine({ at: "2026-12-04T10:07:00Z", ci: { kind: "stopped", round: 1 } })]),
    ).items;
    expect(ciOfferLive(twice, twice.length - 2, false)).toBe(false);
    render(<CodeConversation items={twice} folder="D:\\shop" ciActions={actions()} />);
    expect(screen.queryByText(CI_FIX_IT)).toBeNull();
  });

  it("with nothing to press (a session read from disk) the line is still drawn", () => {
    render(<CodeConversation items={foldConversation(events([...TURN, failedLine()])).items} folder="D:\\shop" />);
    expect(screen.getByTestId("code-ci-line").textContent).toBe(FAILED_WORDS);
    expect(screen.queryByText(CI_FIX_IT)).toBeNull();
  });
});

describe("the session while its pull request is watched", () => {
  it("is read again while watched, and only then", () => {
    const s = decodeCodeSession({ id: "app_1", harness: "codex", ci_watching: true, ci_unset: true });
    expect(s?.ciWatching).toBe(true);
    expect(s?.ciUnset).toBe(true);
    expect(backgroundRereadMs(s, false)).toBe(CODE_COMMANDS_REREAD_MS);
    expect(backgroundRereadMs(s, true)).toBe(0);
    const idle = decodeCodeSession({ id: "app_1", harness: "codex" });
    expect(idle?.ciWatching).toBe(false);
    expect(backgroundRereadMs(idle, false)).toBe(0);
  });
});

describe("the bell", () => {
  it("a Build › Code session's pull-request row opens that session in Build › Code", () => {
    const row = toActivity({
      id: "evt_app_ci",
      type: "build.ci_step",
      session_id: "build_app:app_0123456789ab",
      ts: "2026-12-04T10:05:00",
      payload: { thread_id: "app_0123456789ab", surface: "build_app", kind: "checks_failed", title: "Checks failed", body: FAILED_WORDS, round: 1 },
    } as unknown as IJEvent)!;
    expect(row.href).toBe("/terminals?view=code&code=app_0123456789ab");
    expect(row.quiet).toBe(true);
    expect(row.build).toBeUndefined();
  });
});
