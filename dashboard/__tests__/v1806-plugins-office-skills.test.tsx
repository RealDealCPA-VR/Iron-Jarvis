/**
 * v1.806.0 additive UI integration tests:
 *  1. Plug-ins page keeps BOTH new disclosures ("Custom script tools" and
 *     "Local tool keys") collapsed by default with zero extra fetches on mount.
 *  2. Expanding "Custom script tools" lists tools + warnings, supports Reload,
 *     and scaffolds plugin.json for a local folder.
 *  3. Expanding "Local tool keys" lists keys, creates a key showing its secret
 *     ONCE with a Copy button, revokes a key, and toggles the opt-in
 *     `mcp_passthrough_to_harnesses` checkbox.
 *  4. Reply action "Save as skill" adds zero idle chrome, calls
 *     `POST /skills/capture-from-turn`, and shows skill name or honest refusal.
 *  5. Settings › Profile (`YouPage`) offers optional blank-by-default
 *     "Office & deliverable style" bound to `profile.office_style` and saves
 *     through `PUT /profile`.
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => {
  class MockApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    MockApiError,
    gets: [] as string[],
    posts: [] as { path: string; body: unknown }[],
    puts: [] as { path: string; body: unknown }[],
    dels: [] as string[],
    customToolsRes: {
      directory: "C:/home/custom-tools",
      tools: [
        {
          name: "invoice_sum",
          id: "invoice_sum",
          permission_key: "custom_script:invoice_sum",
          script_id: "invoice.py",
          script_file: "invoice.py",
          runtime: "python",
          description: "Sum invoice lines cleanly",
          risk_class: "read",
          reversibility: "readonly",
          reach_hosts: [],
          timeout_s: 30,
          registered: true,
        },
      ],
      errors: [{ script_id: "bad.py", file: "bad.py", refusals: ["syntax_error: invalid syntax"] }],
    },
    tokens: [
      {
        id: "tok_existing",
        label: "Existing local client",
        capabilities: ["memory", "office"],
        local_only: true,
        created_at: "2026-12-20T10:00:00Z",
        last_used_at: null,
      },
    ] as Array<{
      id: string;
      label: string;
      capabilities: string[];
      local_only: boolean;
      created_at: string;
      last_used_at: string | null;
    }>,
    passthroughOn: false,
    captureError: null as Error | null,
    captureResponse: {
      ok: true,
      mode: "proposal",
      saved_directly: false,
      skill_name: "monthly-close-check",
      slug: "monthly-close-check",
      description: "Verify monthly close workbooks.",
      clean: true,
      proposal_id: "prop_1",
    },
    profile: {
      enabled: true,
      about: "CPA practice",
      tone: "",
      writing_style: "",
      formatting: "",
      formatting_rules: "",
      reading_level: "",
      response_length: "",
      accessibility: "",
      language: "",
      enforce_language: true,
      voice_card: "",
      voice_source: "",
      office_style: "",
    },
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.MockApiError,
  API_BASE: "http://127.0.0.1:8787",
  ijToken: () => "",
  setIjToken: () => {},
  onUnauthorizedChange: () => () => {},
  onRequestErrorChange: () => () => {},
  wsUrl: (p: string) => `ws://127.0.0.1:8787${p}`,
  sseUrl: (p: string) => `http://127.0.0.1:8787${p}`,
  get: vi.fn(async (path: string) => {
    H.gets.push(path);
    if (path === "/plugins") {
      return {
        plugins: [
          {
            kind: "extension",
            id: "ledger",
            name: "ledger",
            origin: "yours",
            on: true,
            switch: true,
            place: "/tools",
          },
        ],
        kinds: [{ kind: "extension", more: false }],
        skills_elsewhere: 0,
        skills_place: "/skills",
        unreadable: [],
      };
    }
    if (path === "/plugins/custom-tools") return H.customToolsRes;
    if (path === "/mcpserver/tokens") return { tokens: [...H.tokens] };
    if (path === "/settings") return { settings: { mcp_passthrough_to_harnesses: H.passthroughOn } };
    if (path === "/profile") {
      return {
        profile: { ...H.profile },
        preview: H.profile.office_style ? `Office style: ${H.profile.office_style}` : "About you: CPA practice",
        preview_chars: 25,
        preview_limit: 4000,
      };
    }
    if (path === "/profile/options") {
      return {
        tone: [],
        writing_style: [],
        formatting: [],
        reading_level: [],
        response_length: [],
        accessibility: [],
        language: [{ code: "en", label: "English" }],
      };
    }
    return {};
  }),
  post: vi.fn(async (path: string, body: unknown) => {
    H.posts.push({ path, body });
    if (path === "/plugins/custom-tools/reload") {
      return { registered: [], updated: ["invoice_sum"], removed: [], unchanged: [], errors: [], total: 1 };
    }
    if (path === "/plugins/scaffold") {
      const b = body as { folder: string; name?: string; write?: boolean };
      return {
        folder: b.folder,
        name: b.name || "Demo Project",
        manifest: { name: b.name || "Demo Project" },
        units: [{ kind: "skill", name: "demo", path: "skills/demo/SKILL.md" }],
        written: Boolean(b.write),
        manifest_path: b.write ? `${b.folder}/plugin.json` : null,
      };
    }
    if (path === "/mcpserver/tokens") {
      const b = body as { label: string; capabilities: string[]; local_only?: boolean };
      const minted = {
        id: `tok_new_${H.tokens.length}`,
        label: b.label,
        capabilities: b.capabilities,
        local_only: b.local_only !== false,
        created_at: "2026-12-26T00:00:00Z",
        last_used_at: null,
      };
      H.tokens.push(minted);
      return {
        ...minted,
        // Clearly non-secret test placeholder string (never shaped like a real vendor credential).
        token: "test-placeholder-local-key-once",
      };
    }
    if (path === "/skills/capture-from-turn") {
      if (H.captureError) throw H.captureError;
      return H.captureResponse;
    }
    return {};
  }),
  put: vi.fn(async (path: string, body: unknown) => {
    H.puts.push({ path, body });
    if (path === "/settings/values") {
      const vals = (body as { values?: Record<string, unknown> })?.values ?? {};
      if ("mcp_passthrough_to_harnesses" in vals) {
        H.passthroughOn = Boolean(vals.mcp_passthrough_to_harnesses);
      }
      return { ok: true };
    }
    if (path === "/profile") {
      const vals = (body as { values?: Partial<typeof H.profile> })?.values ?? {};
      H.profile = { ...H.profile, ...vals };
      return {
        profile: { ...H.profile },
        preview: `Office style: ${H.profile.office_style}`,
        preview_chars: 40,
        preview_limit: 4000,
      };
    }
    return {};
  }),
  patch: vi.fn(async () => ({})),
  del: vi.fn(async (path: string) => {
    H.dels.push(path);
    const id = path.split("/").pop();
    H.tokens = H.tokens.filter((t) => t.id !== id);
    return { revoked: true, id };
  }),
}));

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: () => {}, push: () => {}, refresh: () => {} }),
  useSearchParams: () => new URLSearchParams(""),
  usePathname: () => "/you",
}));

import PluginsPage from "@/app/plugins/page";
import { SaveAsSkillButton } from "@/components/chat/SaveAsSkillButton";
import YouPage from "@/components/settings/pages/YouPage";

let copiedTexts: string[] = [];

beforeEach(() => {
  H.gets = [];
  H.posts = [];
  H.puts = [];
  H.dels = [];
  H.passthroughOn = false;
  H.captureError = null;
  H.tokens = [
    {
      id: "tok_existing",
      label: "Existing local client",
      capabilities: ["memory", "office"],
      local_only: true,
      created_at: "2026-12-20T10:00:00Z",
      last_used_at: null,
    },
  ];
  H.profile = {
    enabled: true,
    about: "CPA practice",
    tone: "",
    writing_style: "",
    formatting: "",
    formatting_rules: "",
    reading_level: "",
    response_length: "",
    accessibility: "",
    language: "",
    enforce_language: true,
    voice_card: "",
    voice_source: "",
    office_style: "",
  };
  copiedTexts = [];
  (window as unknown as { ironjarvis?: unknown }).ironjarvis = {
    clipboardWriteText: async (text: string) => {
      copiedTexts.push(text);
    },
  };
});

afterEach(() => {
  cleanup();
  delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
});

function openDisclosure(el: HTMLElement) {
  (el as HTMLDetailsElement).open = true;
  fireEvent(el, new Event("toggle"));
}

describe("v1.806.0 Plug-ins collapsed disclosures", () => {
  it("renders all three disclosures collapsed by default with zero extra API calls on mount", async () => {
    render(<PluginsPage />);
    await screen.findByTestId("plugins-list");

    const customDrawer = screen.getByTestId("plugins-custom-tools-drawer") as HTMLDetailsElement;
    const passDrawer = screen.getByTestId("plugins-passthrough-drawer") as HTMLDetailsElement;
    const keysDrawer = screen.getByTestId("plugins-local-keys-drawer") as HTMLDetailsElement;
    expect(customDrawer.open).toBe(false);
    expect(passDrawer.open).toBe(false);
    expect(keysDrawer.open).toBe(false);
    expect(H.gets).toEqual(["/plugins"]);
  });

  it("loads custom script tools + warnings, reloads, and scaffolds plugin.json when expanded", async () => {
    render(<PluginsPage />);
    await screen.findByTestId("plugins-list");

    openDisclosure(screen.getByTestId("plugins-custom-tools-drawer"));
    await screen.findByTestId("plugins-custom-tools-list");
    expect(screen.getByTestId("plugins-custom-tools-list").textContent).toContain("invoice_sum");
    expect(screen.getByTestId("plugins-custom-tools-warnings").textContent).toContain("bad.py");

    fireEvent.click(screen.getByTestId("plugins-custom-tools-reload"));
    await waitFor(() =>
      expect(screen.getByTestId("plugins-custom-tools-note").textContent).toContain("Reloaded: 1 active"),
    );
    expect(H.posts.some((p) => p.path === "/plugins/custom-tools/reload")).toBe(true);

    fireEvent.change(screen.getByTestId("plugins-scaffold-folder"), {
      target: { value: "C:/work/my-kit" },
    });
    fireEvent.click(screen.getByTestId("plugins-scaffold-write"));
    await waitFor(() =>
      expect(screen.getByTestId("plugins-scaffold-result").textContent).toContain("C:/work/my-kit/plugin.json"),
    );
    expect(H.posts).toContainEqual({
      path: "/plugins/scaffold",
      body: { folder: "C:/work/my-kit", name: undefined, write: true, overwrite: false },
    });
  });

  it("manages local tool keys (create, copy-once, dismiss, two-step revoke) and separate Build › Code disclosure", async () => {
    render(<PluginsPage />);
    await screen.findByTestId("plugins-list");

    // Opt-in passthrough checkbox lives in its own disclosure (out of Local tool keys) and starts strictly off!
    openDisclosure(screen.getByTestId("plugins-passthrough-drawer"));
    const passToggle = (await screen.findByTestId("plugins-mcp-passthrough-toggle")) as HTMLInputElement;
    await waitFor(() => expect(passToggle.disabled).toBe(false));
    expect(passToggle.checked).toBe(false);
    fireEvent.click(passToggle);
    await waitFor(() => expect(passToggle.checked).toBe(true));
    expect(H.puts).toContainEqual({
      path: "/settings/values",
      body: { values: { mcp_passthrough_to_harnesses: true } },
    });

    openDisclosure(screen.getByTestId("plugins-local-keys-drawer"));
    await screen.findByTestId("plugins-keys-list");
    expect(screen.getByTestId("plugins-keys-list").textContent).toContain("Existing local client");

    // Create a new key with selected scopes -> shown ONCE with Copy button!
    fireEvent.change(screen.getByTestId("plugins-key-label-input"), {
      target: { value: "Accounting Helper" },
    });
    fireEvent.click(screen.getByTestId("plugins-key-scope-skills"));
    fireEvent.submit(screen.getByTestId("plugins-key-create-form"));

    const onceVal = await screen.findByTestId("plugins-key-once-value");
    expect(onceVal.textContent).toBe("test-placeholder-local-key-once");

    fireEvent.click(screen.getByTestId("plugins-key-copy"));
    await waitFor(() => expect(copiedTexts).toEqual(["test-placeholder-local-key-once"]));

    fireEvent.click(screen.getByTestId("plugins-key-dismiss"));
    expect(screen.queryByTestId("plugins-key-once-banner")).toBeNull();

    // Revoke the existing key -> ConfirmButton requires two clicks, then DELETE /mcpserver/tokens/{id}
    fireEvent.click(screen.getByTestId("plugins-key-revoke-tok_existing"));
    expect(H.dels).not.toContain("/mcpserver/tokens/tok_existing");
    fireEvent.click(screen.getByTestId("plugins-key-revoke-tok_existing"));
    await waitFor(() => expect(H.dels).toContain("/mcpserver/tokens/tok_existing"));
    expect(screen.getByTestId("plugins-keys-list").textContent).not.toContain("Existing local client");
  });

  it("clears the copy-once secret on disclosure collapse without clicking Done and when revoking the new key", async () => {
    render(<PluginsPage />);
    await screen.findByTestId("plugins-list");

    const keysDrawer = screen.getByTestId("plugins-local-keys-drawer") as HTMLDetailsElement;
    openDisclosure(keysDrawer);
    await screen.findByTestId("plugins-keys-list");

    // 1. Mint a key, collapse disclosure WITHOUT clicking Done, then re-open -> secret MUST be gone!
    fireEvent.change(screen.getByTestId("plugins-key-label-input"), {
      target: { value: "Collapse Test Client" },
    });
    fireEvent.submit(screen.getByTestId("plugins-key-create-form"));
    expect((await screen.findByTestId("plugins-key-once-value")).textContent).toBe(
      "test-placeholder-local-key-once",
    );

    keysDrawer.open = false;
    fireEvent(keysDrawer, new Event("toggle"));
    openDisclosure(keysDrawer);
    expect(screen.queryByTestId("plugins-key-once-banner")).toBeNull();
    expect(screen.queryByText("test-placeholder-local-key-once")).toBeNull();

    // 2. Mint a key, then revoke that exact newly minted key (two clicks on ConfirmButton) while banner is visible -> banner clears!
    fireEvent.change(screen.getByTestId("plugins-key-label-input"), {
      target: { value: "Revoke While Open Client" },
    });
    fireEvent.submit(screen.getByTestId("plugins-key-create-form"));
    await screen.findByTestId("plugins-key-once-banner");

    fireEvent.click(screen.getByTestId("plugins-key-revoke-tok_new_2"));
    fireEvent.click(screen.getByTestId("plugins-key-revoke-tok_new_2"));
    await waitFor(() => expect(screen.queryByTestId("plugins-key-once-banner")).toBeNull());
    expect(screen.queryByText("test-placeholder-local-key-once")).toBeNull();
  });
});

describe("v1.806.0 Save as skill reply action", () => {
  it("stays quiet when idle and confirms captured skill name on success", async () => {
    render(<SaveAsSkillButton threadId="thr_1" turnId="turn_9" />);
    const btn = screen.getByTestId("reply-save-as-skill");
    const status = screen.getByTestId("reply-save-as-skill-status");
    expect(btn.getAttribute("aria-label")).toBe("Save as skill");
    expect(status.textContent).toBe("");

    fireEvent.click(btn);
    await waitFor(() => expect(status.textContent).toContain("monthly-close-check"));
    expect(H.posts).toContainEqual({
      path: "/skills/capture-from-turn",
      body: { thread_id: "thr_1", turn_id: "turn_9" },
    });
  });

  it("shows honest refusal text when capture is refused", async () => {
    H.captureError = new H.MockApiError("Connect a real model before saving a skill.", 400);
    render(<SaveAsSkillButton threadId="thr_1" turnId="turn_9" />);
    fireEvent.click(screen.getByTestId("reply-save-as-skill"));
    await waitFor(() =>
      expect(screen.getByTestId("reply-save-as-skill-status").textContent).toBe(
        "Connect a real model before saving a skill.",
      ),
    );
  });
});

describe("v1.806.0 Settings › Profile Office & deliverable style", () => {
  it("renders optional blank-by-default Office & deliverable style and saves via PUT /profile", async () => {
    render(<YouPage />);
    const field = (await screen.findByLabelText(/Office & deliverable style/i)) as HTMLTextAreaElement;
    expect(field.value).toBe("");

    const saveBtn = screen.getByRole("button", { name: /^Save$/i }) as HTMLButtonElement;
    expect(saveBtn.disabled).toBe(true);

    fireEvent.change(field, { target: { value: "Blue inputs, black formulas, currency $#,##0." } });
    expect(saveBtn.disabled).toBe(false);

    fireEvent.click(saveBtn);
    await waitFor(() => expect(H.puts.some((p) => p.path === "/profile")).toBe(true));
    const putCall = H.puts.find((p) => p.path === "/profile");
    expect((putCall?.body as { values?: { office_style?: string } })?.values?.office_style).toBe(
      "Blue inputs, black formulas, currency $#,##0.",
    );
  });
});
