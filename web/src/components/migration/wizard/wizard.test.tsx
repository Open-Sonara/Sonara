import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { WizardStep } from "@/lib/migration/types";
import { categoryInfo, fake, IDS, invalid, jobView, metrics, plan, preview, provider, report, source, wizard } from "../test-fixtures";
import { openable, problemLines, WizardDraft } from "./draft";
import { NewMigration } from "./new-migration";
import { categoryBlocker } from "./setup-steps";
import { sortProviders, StartMigration, usesUploads } from "./start";

let permissions: string[] = ["migration.use"];
let search = new URLSearchParams();
const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), message: vi.fn() }));

vi.mock("next/navigation", () => ({ useRouter: () => router, useSearchParams: () => search, usePathname: () => "/migration/new", useParams: () => ({}) }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: IDS.me, permissions }), useAuth: () => ({ user: { id: IDS.me, permissions } }) }));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { fakeClient } = await import("../test-fixtures");
  return { ...actual, ...fakeClient() };
});

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

const PLAN_PATH = `/migration/plans/${IDS.plan}`;
const SIMPLE_SKIPS = { users: "Only for administrators migrating a server's accounts.", libraries: "Only administrators choose what happens to files.", matching: "The simple mode uses the recommended matching and conflict choices." } as const;

/** A draft the fake server keeps: completing a step moves `done` on, like `wizard.advance`. */
function serveDraft(start: WizardStep, options: { jobId?: string | null; refuse?: (step: string, data: Record<string, unknown>) => void; planState?: "draft" | "ready" | "archived"; sourceId?: string | null } = {}) {
  const state = { done: start as WizardStep, jobId: options.jobId ?? null, planState: options.planState ?? "draft" };
  const current = () => plan({ wizard_step: state.done, state: state.planState, source_id: options.sourceId === undefined ? IDS.source : options.sourceId });
  fake.on("GET", PLAN_PATH, current);
  fake.on("GET", `${PLAN_PATH}/wizard`, () => wizard(state.done, SIMPLE_SKIPS, { job_id: state.jobId }));
  fake.on("POST", `${PLAN_PATH}/wizard`, (body: unknown) => {
    const { step, data } = body as { step: WizardStep; data: Record<string, unknown> };
    options.refuse?.(step, data);
    state.done = step;
    if (step === "preview") state.planState = "ready";
    return current();
  });
  fake.on("GET", `/migration/sources/${IDS.source}`, source());
  fake.on("GET", `/migration/sources/${IDS.source}/capabilities`, report());
  fake.on("GET", "/migration/categories", { items: [categoryInfo("playlists"), categoryInfo("favorites"), categoryInfo("history"), categoryInfo("ratings", { built: false })] });
  return state;
}

beforeEach(() => {
  permissions = ["migration.use"];
  search = new URLSearchParams();
  fake.reset();
  vi.clearAllMocks();
});

describe("choosing the source", () => {
  const providers = [
    provider({ id: "subsonic", name: "Subsonic and Navidrome", scopes: ["server"], auth_methods: ["api_key", "password"] }),
    provider({ id: "plex", name: "Plex", scopes: ["server"], allowed: false, auth_methods: ["plex_pin", "token"], reason: "Only an administrator can connect a whole server." }),
    provider({ id: "apple_music", name: "Apple Music", available: false, auth_methods: [], reason: "Apple Music has no export Sonara can read.", alternative: "Export your library as XML from the Music app." }),
    provider({ id: "files", name: "Playlist files", scopes: ["personal", "server"], auth_methods: ["upload"], export_formats: ["m3u8", "xspf"] }),
    provider({ id: "spotify_api", name: "Spotify", scopes: ["personal"], auth_methods: ["oauth"] }),
    provider({ id: "carrier", name: "Carrier pigeon", scopes: ["personal"], auth_methods: ["pigeon"] }),
  ];

  it("sorts source types into usable, needing an administrator and unavailable", () => {
    const sorted = sortProviders(providers);
    expect(sorted.usable.map((p) => p.id)).toEqual(["files", "spotify_api", "subsonic"]);
    expect(sorted.needsAdmin.map((p) => p.id)).toEqual(["plex"]);
    expect(sorted.unavailable.map((p) => p.id)).toEqual(["apple_music", "carrier"]);
    expect(sorted.unavailable[1].reason).toBe("This server offers no way to connect it from here.");
    expect(usesUploads(providers[3])).toBe(true);
    expect(usesUploads(providers[0])).toBe(false);
  });

  it("lists sources Sonara can't read with the reason, never as choices", async () => {
    fake.on("GET", "/migration/providers", { items: providers });
    fake.on("GET", "/migration/sources", { items: [] });
    wrap(<StartMigration />);
    const choices = await screen.findAllByTestId("provider-choice");
    expect(choices.map((c) => c.dataset.provider)).toEqual(["files", "spotify_api", "subsonic"]);
    expect(choices[1]).toHaveTextContent("Your account, through your Spotify connection");
    const unavailable = screen.getByTestId("unavailable-providers");
    expect(unavailable).toHaveTextContent("Apple Music has no export Sonara can read.");
    expect(unavailable).toHaveTextContent("Export your library as XML from the Music app.");
    expect(screen.getByText("Only an administrator can connect a whole server.")).toBeInTheDocument();
  });

  it("opens each source type's own form", async () => {
    fake.on("GET", "/migration/providers", { items: providers });
    fake.on("GET", "/migration/sources", { items: [] });
    wrap(<StartMigration />);
    await userEvent.click((await screen.findAllByTestId("provider-choice"))[2]);
    expect(screen.getByRole("heading", { name: "Connect Subsonic and Navidrome" })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "API key" })).toBeChecked();
    expect(screen.getByRole("radio", { name: "User name and password" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Back" }));
    await userEvent.click((await screen.findAllByTestId("provider-choice"))[0]);
    expect(screen.getByRole("heading", { name: "Upload your Playlist files files" })).toBeInTheDocument();
  });

  it("comes back to the source type a streaming sign-in was started for", async () => {
    search = new URLSearchParams({ source: "spotify_api", spotify: "connected" });
    fake.on("GET", "/migration/providers", { items: providers });
    fake.on("GET", "/migration/sources", { items: [] });
    fake.on("GET", "/migration/connections", {
      spotify: { configured: true, connected: true, status: "connected", provider_account_id: "pa-1", display_name: "Ana", library_access: true, missing_scopes: [] },
      tidal: { configured: false, connected: false, status: null, provider_account_id: null, display_name: null, library_access: false, missing_scopes: [] },
    }); // prettier-ignore
    wrap(<StartMigration />);
    expect(await screen.findByRole("heading", { name: "Connect Spotify" })).toBeInTheDocument();
    expect(await screen.findByText("Signed in to Spotify.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Continue" })).toBeEnabled();
  });

  it("gives a template's draft its source instead of making another plan", async () => {
    fake.on("GET", "/migration/providers", { items: providers });
    fake.on("GET", "/migration/sources", { items: [source({ adapter: "files", name: "My playlists" })] });
    fake.on("POST", `${PLAN_PATH}/wizard`, plan());
    wrap(<StartMigration planId={IDS.plan} />);
    await userEvent.click(await screen.findByRole("button", { name: "My playlists" }));
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith(`/migration/new?plan=${IDS.plan}`));
    expect(fake.sent("POST", `${PLAN_PATH}/wizard`)[0].body).toEqual({ step: "connection", data: { source_id: IDS.source } });
    expect(fake.sent("POST", "/migration/plans")).toHaveLength(0);
  });
});

describe("the draft", () => {
  it("lists every step, why some don't apply, and marks where the draft is", async () => {
    serveDraft("connection");
    wrap(<WizardDraft planId={IDS.plan} />);
    const steps = await screen.findByTestId("wizard-steps");
    const current = within(steps)
      .getAllByRole("listitem")
      .filter((li) => li.getAttribute("aria-current") === "step");
    expect(current).toHaveLength(1);
    expect(current[0]).toHaveTextContent("What the source offers");
    expect(steps).toHaveTextContent("The simple mode uses the recommended matching and conflict choices.");
    expect(within(steps).getByRole("button", { name: /Connection/ })).toBeInTheDocument();
    expect(within(steps).queryByRole("button", { name: /Preview/ })).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "What the source offers" })).toBeInTheDocument();
    expect(within(screen.getByTestId("wizard-step")).getByText("Step 3 of 11")).toBeInTheDocument();
  });

  it("completes a step on the server, then moves on and focuses the next step", async () => {
    serveDraft("connection");
    wrap(<WizardDraft planId={IDS.plan} />);
    await screen.findByText("Navidrome keeps no listening history.");
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    const heading = await screen.findByRole("heading", { name: "What to import" });
    await waitFor(() => expect(heading).toHaveFocus());
    expect(fake.sent("POST", `${PLAN_PATH}/wizard`)[0].body).toEqual({ step: "discovery", data: {} });
  });

  it("offers only what the source offers and this server has built, and shows the server's refusals", async () => {
    serveDraft("discovery", {
      refuse: (step) => {
        if (step === "categories") throw invalid({ "categories.favorites": ["only starred tracks can be read"], mode: ["simple or advanced"] });
      },
    });
    wrap(<WizardDraft planId={IDS.plan} />);
    const choices = await screen.findAllByTestId("category-choice");
    const byCategory = Object.fromEntries(choices.map((c) => [c.dataset.category, c]));
    expect(within(byCategory.history).getByRole("checkbox")).toBeDisabled();
    expect(byCategory.history).toHaveTextContent("Navidrome keeps no listening history.");
    expect(within(byCategory.ratings).getByRole("checkbox")).toBeDisabled();
    expect(byCategory.ratings).toHaveTextContent("Importing this isn’t available on this server yet.");
    expect(byCategory.users).toBeUndefined();
    await userEvent.click(within(byCategory.favorites).getByRole("checkbox"));
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    const problems = await screen.findByTestId("wizard-problems");
    expect(problems).toHaveAttribute("role", "alert");
    expect(problems).toHaveTextContent("Favorites: only starred tracks can be read");
    expect(problems).toHaveTextContent("simple or advanced");
    expect(fake.sent("POST", `${PLAN_PATH}/wizard`)[0].body).toEqual({ step: "categories", data: { categories: { playlists: { enabled: true, options: {} }, favorites: { enabled: true, options: {} } }, mode: "simple" } });
  });

  it("makes the preview, then asks to read its warnings before going on", async () => {
    const state = serveDraft("categories");
    fake.on("POST", "/migration/jobs", () => {
      state.jobId = IDS.job;
      return jobView({ state: "queued", step: "validate", approved_at: null });
    });
    fake.on("GET", `/migration/jobs/${IDS.job}`, jobView({ state: "ready", waiting_for: "approval", step: "preview", approved_at: null }));
    fake.on("GET", `/migration/jobs/${IDS.job}/preview`, preview());
    wrap(<WizardDraft planId={IDS.plan} />);
    await userEvent.click(await screen.findByRole("button", { name: /Make the preview/ }));
    expect(await screen.findByTestId("migration-preview")).toBeInTheDocument();
    expect(fake.sent("POST", "/migration/jobs")[0].body).toEqual({ plan_id: IDS.plan, kind: "import" });
    const go = screen.getByRole("button", { name: "Continue" });
    expect(go).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox", { name: /I’ve read the warnings/ }));
    await userEvent.click(go);
    await screen.findByRole("heading", { name: "Confirm" });
    expect(fake.sent("POST", `${PLAN_PATH}/wizard`).map((c) => c.body)).toEqual([
      { step: "preview", data: {} },
      { step: "warnings", data: { job_id: IDS.job, acknowledged: true } },
    ]);
  });

  it("keeps the refusal when another migration of the source is in progress", async () => {
    serveDraft("categories");
    fake.on("POST", "/migration/jobs", () => {
      throw new ApiError({ status: 409, code: "conflict", message: "A migration of this source is already in progress.", details: { reason: "job_active", job_id: IDS.job2 } });
    });
    fake.on("GET", `/migration/jobs/${IDS.job2}`, jobView({ id: IDS.job2, plan_id: "another-plan" }));
    wrap(<WizardDraft planId={IDS.plan} />);
    await userEvent.click(await screen.findByRole("button", { name: /Make the preview/ }));
    expect(await screen.findByTestId("wizard-problems")).toHaveTextContent("A migration of this source is already in progress.");
  });

  it("follows the migration and lets it be paused", async () => {
    serveDraft("confirm", { jobId: IDS.job, planState: "ready" });
    fake.on("GET", `/migration/jobs/${IDS.job}`, jobView());
    fake.on("GET", `/migration/jobs/${IDS.job}/metrics`, metrics());
    fake.on("POST", `/migration/jobs/${IDS.job}/pause`, jobView({ state: "pausing" }));
    wrap(<WizardDraft planId={IDS.plan} />);
    expect(await screen.findByTestId("job-progress")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "See the results" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Pause" }));
    await waitFor(() => expect(fake.sent("POST", `/migration/jobs/${IDS.job}/pause`)).toHaveLength(1));
  });

  it("makes a preview again when the plan's own waiting one was made before a change", async () => {
    serveDraft("categories");
    fake.on("POST", "/migration/jobs", () => {
      throw new ApiError({ status: 409, code: "conflict", message: "A migration of this source is already in progress.", details: { reason: "job_active", job_id: IDS.job } });
    });
    fake.on("GET", `/migration/jobs/${IDS.job}`, jobView({ state: "ready", waiting_for: "approval", step: "preview", approved_at: null }));
    fake.on("POST", `/migration/jobs/${IDS.job}/preview`, jobView({ state: "queued", step: "validate", approved_at: null }));
    wrap(<WizardDraft planId={IDS.plan} />);
    await userEvent.click(await screen.findByRole("button", { name: /Make the preview/ }));
    await waitFor(() => expect(fake.sent("POST", `/migration/jobs/${IDS.job}/preview`)).toHaveLength(1));
  });

  it("finishes without changing the synchronization the step set, and says when the source needs a new credential first", async () => {
    serveDraft("review");
    fake.on("GET", `/migration/sources/${IDS.source}`, source({ credential: null, credential_missing: true }));
    wrap(<WizardDraft planId={IDS.plan} />);
    const missing = await screen.findByTestId("sync-no-credential");
    expect(within(missing).getByRole("link", { name: /Give it a new one/ })).toHaveAttribute("href", `/migration/sources/${IDS.source}`);
    await userEvent.click(await screen.findByRole("button", { name: "Finish" }));
    await waitFor(() => expect(fake.sent("POST", `${PLAN_PATH}/wizard`)).toHaveLength(1));
    expect(fake.sent("POST", `${PLAN_PATH}/wizard`)[0].body).toEqual({ step: "sync", data: {} });
  });

  it("says when the configuration is archived", async () => {
    serveDraft("connection", { planState: "archived" });
    wrap(<WizardDraft planId={IDS.plan} />);
    expect(await screen.findByText("This configuration is archived")).toBeInTheDocument();
  });

  it("asks a template's draft for its source first", async () => {
    serveDraft("source", { sourceId: null });
    fake.on("GET", "/migration/providers", { items: [provider()] });
    fake.on("GET", "/migration/sources", { items: [] });
    wrap(<WizardDraft planId={IDS.plan} />);
    expect(await screen.findByRole("heading", { name: "Choose the source" })).toBeInTheDocument();
    expect(await screen.findAllByTestId("provider-choice")).toHaveLength(1);
  });
});

describe("New migration", () => {
  it("starts a draft, or continues the one in the address", async () => {
    fake.on("GET", "/migration/providers", { items: [] });
    fake.on("GET", "/migration/sources", { items: [] });
    const { unmount } = wrap(<NewMigration />);
    expect(await screen.findByTestId("wizard-start")).toBeInTheDocument();
    unmount();
    search = new URLSearchParams({ plan: IDS.plan });
    serveDraft("connection");
    wrap(<NewMigration />);
    expect(await screen.findByTestId("wizard-draft")).toBeInTheDocument();
  });
});

describe("wizard helpers", () => {
  it("opens finished steps and the next one only", () => {
    const state = wizard("categories", SIMPLE_SKIPS);
    expect(state.next).toBe("preview");
    expect(openable(state, "source")).toBe(true);
    expect(openable(state, "categories")).toBe(true);
    expect(openable(state, "preview")).toBe(true);
    expect(openable(state, "matching")).toBe(false);
    expect(openable(state, "warnings")).toBe(false);
  });

  it("turns the server's refusals into readable lines", () => {
    expect(problemLines(invalid({ "data.categories.playlists": ["not built"], step: ["complete “Preview” first"] }))).toEqual(["Playlists: not built", "complete “Preview” first"]);
    expect(problemLines(new ApiError({ status: 409, code: "conflict", message: "This plan is archived." }))).toEqual(["This plan is archived."]);
    expect(problemLines(new Error("offline"))).toEqual(["offline"]);
  });

  it("says why a category can't be chosen", () => {
    const full = { level: "full" as const, reason: null, incremental: false };
    expect(categoryBlocker(undefined, categoryInfo("playlists"), false)).toBe("The source doesn’t offer this.");
    expect(categoryBlocker({ level: "unsupported", reason: "No history.", incremental: false }, categoryInfo("history"), true)).toBe("No history.");
    expect(categoryBlocker(full, categoryInfo("ratings", { built: false }), true)).toBe("Importing this isn’t available on this server yet.");
    expect(categoryBlocker(full, categoryInfo("users", { personal: false, manage_only: true }), false)).toBe("Only an administrator can import this.");
    expect(categoryBlocker(full, categoryInfo("users", { personal: false, manage_only: true }), true)).toBeNull();
  });
});
