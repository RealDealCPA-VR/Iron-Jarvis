import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup, act } from "@testing-library/react";

const pushMock = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: pushMock, replace: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => "/projects/p1",
  useSearchParams: () => new URLSearchParams(),
}));

const H = vi.hoisted(() => ({
  gets: {} as Record<string, unknown>,
  patchCalls: [] as { path: string; body: unknown }[],
}));

vi.mock("@/lib/api", () => ({
  API_BASE: "http://127.0.0.1:8787",
  ijToken: () => "tok",
  ApiError: class ApiError extends Error {
    status: number;
    constructor(msg: string, status = 500) {
      super(msg);
      this.status = status;
    }
  },
  get: vi.fn(async (path: string) => {
    for (const [prefix, val] of Object.entries(H.gets)) {
      if (path.startsWith(prefix)) return val;
    }
    return {};
  }),
  patch: vi.fn(async (path: string, body: unknown) => {
    H.patchCalls.push({ path, body });
    return {};
  }),
  post: vi.fn(async () => ({})),
  put: vi.fn(async () => ({})),
  del: vi.fn(async () => ({})),
}));

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({ online: true, checking: false, health: { version: "1.783.0" }, refresh: vi.fn() }),
}));
vi.mock("@/lib/useModels", () => ({
  useModels: () => ({ models: [], loading: false }),
}));
vi.mock("@/lib/useReviews", () => ({
  useReviews: () => ({ reviews: [], reload: vi.fn() }),
}));
vi.mock("@/lib/useDocumentVisible", () => ({
  useDocumentVisible: () => true,
}));
vi.mock("@/components/project/ProjectTasks", () => ({
  ProjectTasks: () => <div data-testid="stub-project-tasks">Tasks</div>,
}));
vi.mock("@/components/project/ProjectSurfaces", () => ({
  ProjectApprovals: () => null,
}));
vi.mock("@/components/project/KnowledgePanel", () => ({
  KnowledgePanel: () => <div data-testid="stub-knowledge-panel">Knowledge</div>,
}));
vi.mock("@/components/project/ProjectBrainSelect", () => ({
  ProjectBrainSelect: () => null,
}));
vi.mock("@/components/clients/ClientPage", () => ({
  ClientOfFolder: () => null,
}));
vi.mock("@/components/projects/ProjectCodingSessions", () => ({
  ProjectCodingSessions: () => null,
}));
vi.mock("@/components/work/WhereThingsStand", () => ({
  ProjectOpenItems: () => null,
}));

import { Suspense } from "react";
import ProjectWorkspacePage from "@/app/projects/[id]/page";
import EverythingPage from "@/app/everything/page";

beforeEach(() => {
  pushMock.mockReset();
  H.patchCalls = [];
  H.gets = {
    "/projects/p1/team": { team: [] },
    "/projects/p1": {
      project: {
        id: "p1",
        name: "Alpha Tax 2026",
        brief: "Q3 tax prep",
        instructions: "Always cite exact Excel cells.",
        status: "active",
        active: false,
        root: "C:\\Clients\\Alpha",
        root_exists: true,
        memory_sources: "[]",
      },
      sessions: [],
    },
    "/chat/threads?project_id=p1": {
      threads: [
        { id: "t-alpha-1", title: "Q3 Depreciation check", updated_at: "2026-12-21T18:00:00Z" },
      ],
    },
    "/ltm/sources": { sources: [] },
  };
});

afterEach(() => cleanup());

describe("Unified Projects workspace & Everything polish", () => {
  it("renders inline scoped chat composer, project chats list, and persistent instructions rail on /projects/[id]", async () => {
    await act(async () => {
      render(
        <Suspense fallback={null}>
          <ProjectWorkspacePage params={Promise.resolve({ id: "p1" })} />
        </Suspense>,
      );
    });

    const composer = await screen.findByTestId("project-inline-composer");
    expect(composer).toBeInTheDocument();

    // Persistent instructions rail displays saved instructions preview right away
    const instrRail = screen.getByTestId("project-rail-instructions");
    expect(instrRail.textContent).toContain("Always cite exact Excel cells.");

    // Project chats list links directly to the scoped chat thread
    const chats = await screen.findByTestId("project-recent-chats");
    expect(chats.textContent).toContain("Q3 Depreciation check");

    // Submitting from the inline composer routes to /chat?project=p1&ask=...
    const box = screen.getByLabelText("Start a new chat in Alpha Tax 2026");
    fireEvent.change(box, { target: { value: "Review Q3 depreciation" } });
    fireEvent.click(screen.getByTestId("project-inline-send"));
    expect(pushMock).toHaveBeenCalledWith("/chat?project=p1&ask=Review%20Q3%20depreciation");

    // Switching to Activity keeps the persistent instructions rail visible!
    fireEvent.click(screen.getByRole("button", { name: "Activity" }));
    await waitFor(() => expect(screen.getByTestId("project-rail-instructions")).toBeInTheDocument());
  });

  it("badges Help-guide feature tiles on Everything so they stand apart from interactive pages", () => {
    render(<EverythingPage />);
    const badges = screen.getAllByTestId("everything-guide-badge");
    expect(badges.length).toBeGreaterThanOrEqual(3);
    expect(badges[0].textContent).toBe("Guide");
  });
});
