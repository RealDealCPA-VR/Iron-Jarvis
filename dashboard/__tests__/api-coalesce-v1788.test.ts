import { afterEach, describe, expect, it, vi } from "vitest";
import { get, post } from "@/lib/api";
import { withFreshGet } from "@/lib/getCoalesce";

function mockJson(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: "OK",
    headers: { get: () => null },
    json: async () => body,
  } as unknown as Response;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("api.ts concurrent plain-GET coalescing", () => {
  it("shares one wire request across concurrent identical plain GETs", async () => {
    let resolveFetch!: (res: Response) => void;
    const fetchMock = vi.fn(
      () =>
        new Promise<Response>((resolve) => {
          resolveFetch = resolve;
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const p1 = get<{ items: string[] }>("/projects");
    const p2 = get<{ items: string[] }>("/projects");
    expect(fetchMock).toHaveBeenCalledTimes(1);

    resolveFetch(mockJson({ items: ["alpha"] }));
    const [r1, r2] = await Promise.all([p1, p2]);
    expect(r1).toEqual({ items: ["alpha"] });
    expect(r2).toEqual({ items: ["alpha"] });

    // Sequential call after completion issues a fresh wire request (no stale cache).
    fetchMock.mockResolvedValueOnce(mockJson({ items: ["beta"] }));
    const r3 = await get<{ items: string[] }>("/projects");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(r3).toEqual({ items: ["beta"] });
  });

  it("never coalesces /health, ifNoneMatch, timeoutMs, or withFreshGet calls", async () => {
    const fetchMock = vi.fn(
      () => new Promise<Response>((resolve) => setTimeout(() => resolve(mockJson({ ok: true })), 10)),
    );
    vi.stubGlobal("fetch", fetchMock);

    await Promise.all([get("/health"), get("/health")]);
    expect(fetchMock).toHaveBeenCalledTimes(2);

    fetchMock.mockClear();
    await Promise.all([
      get("/autonomy", { ifNoneMatch: '"v1"' }),
      get("/autonomy", { ifNoneMatch: '"v1"' }),
    ]);
    expect(fetchMock).toHaveBeenCalledTimes(2);

    fetchMock.mockClear();
    await Promise.all([
      get("/autonomy", { timeoutMs: 2500 }),
      get("/autonomy", { timeoutMs: 2500 }),
    ]);
    expect(fetchMock).toHaveBeenCalledTimes(2);

    fetchMock.mockClear();
    const first = get("/autonomy");
    const fresh = withFreshGet("/autonomy", () => get("/autonomy"));
    await Promise.all([first, fresh]);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("clears in-flight GETs on any mutating request so post-write reads never join pre-write GETs", async () => {
    let resolveFirst!: (res: Response) => void;
    let call = 0;
    const fetchMock = vi.fn((_url: string, init?: RequestInit) => {
      call += 1;
      if (init?.method === "POST") {
        return Promise.resolve(mockJson({ saved: true }));
      }
      if (call === 1) {
        return new Promise<Response>((resolve) => {
          resolveFirst = resolve;
        });
      }
      return Promise.resolve(mockJson({ version: 2 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const beforeWrite = get<{ version: number }>("/settings/device");
    await post("/settings/device", { theme: "dark" });
    const afterWrite = await get<{ version: number }>("/settings/device");
    expect(afterWrite).toEqual({ version: 2 });
    expect(fetchMock).toHaveBeenCalledTimes(3);

    resolveFirst(mockJson({ version: 1 }));
    expect(await beforeWrite).toEqual({ version: 1 });
  });

  it("never traps later callers behind a hung request past the coalescing window", async () => {
    vi.useFakeTimers();
    try {
      let calls = 0;
      vi.stubGlobal(
        "fetch",
        vi.fn(() => {
          calls += 1;
          if (calls === 1) return new Promise<Response>(() => {}); // hangs forever
          return Promise.resolve(mockJson({ recovered: true }));
        }),
      );

      void get("/slow");
      expect(calls).toBe(1);
      vi.advanceTimersByTime(150);
      const fresh = await get<{ recovered: boolean }>("/slow");
      expect(calls).toBe(2);
      expect(fresh).toEqual({ recovered: true });
    } finally {
      vi.useRealTimers();
    }
  });
});
