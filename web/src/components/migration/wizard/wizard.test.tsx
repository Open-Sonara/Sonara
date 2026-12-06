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
    provider(),
    provider({ id: "plex", name: "Plex", scopes: ["server"], allowed: false, reason: "Only an administrator can connect a whole server." }),
    provider({ id: "apple_music", name: "Apple Music", available: false, reason: "Apple Music has no export Sonara can read.", alternative: "Export your library as XML from the Music app." }),
    provider({ id: "files", name: "Playlist files", scopes: ["personal"], auth_methods: [], export_formats: ["m3u8", "xspf"] }),
  ];

  it("sorts source types into usable, needing an administrator and unavailable", () => {
    const sorted = sortProviders(providers);
    expect(sorted.usable.map((p) => p.id)).toEqual(["navidrome", "files"]);
    expect(sorted.needsAdmin.map((p) => p.id)).toEqual(["plex"]);
    expect(sorted.unavailable.map((p) => p.id)).toEqual(["apple_music"]);
    expect(usesUploads(providers[3])).toBe(true);
    expect(usesUploads(providers[0])).toBe(false);
  });

  it("lists sources Sonara can't read with the reason, never as choices", async () => {
    fake.on("GET", "/migration/providers", { items: providers });
    fake.on("GET", "/migration/sources", { items: [] });
    wrap(<StartMigration />);
    const choices = await screen.findAllByTestId("provider-choice");
    expect(choices.map((c) => c.dataset.provider)).toEqual(["navidrome", "files"]);
    const unavailable = screen.getByTestId("unavailable-providers");
    expect(unavailable).toHaveTextContent("Apple Music has no export Sonara can read.");
    expect(unavailable).toHaveTextContent("Export your library as XML from the Music app.");
    expect(screen.getByText("Only an administrator can connect a whole server.")).toBeInTheDocument();
  });

  it("sends the credential once, keeps it out of the page, corrects a failed source in place and saves the draft", async () => {
    fake.on("GET", "/migration/providers", { items: providers });
    fake.on("GET", "/migration/sources", { items: [] });
    fake.on("POST", "/migration/sources", source());
    fake.on("PATCH", `/migration/sources/${IDS.source}`, source());
    let tests = 0;
    fake.on("POST", `/migration/sources/${IDS.source}/test`, () => {
      tests += 1;
      return tests === 1 ? { ok: false, detail: "Wrong username or password.", version: null, installation_id: null, account_ref: null } : { ok: true, detail: null, version: "0.53", installation_id: null, account_ref: "alice" };
    });
    fake.on("POST", "/migration/plans", plan());
    fake.on("POST", `${PLAN_PATH}/wizard`, plan());
    wrap(<StartMigration />);
    await userEvent.click((await screen.findAllByTestId("provider-choice"))[0]);
    await userEvent.type(screen.getByRole("textbox", { name: "Address" }), "https://music.example.org");
    await userEvent.type(screen.getByRole("textbox", { name: "Username" }), "alice");
    const password = screen.getByLabelText("Password");
    await userEvent.type(password, "hunter2");
    await userEvent.click(screen.getByRole("button", { name: "Connect and continue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong username or password.");
    expect(fake.sent("POST", "/migration/sources")[0].body).toMatchObject({ adapter: "navidrome", base_url: "https://music.example.org", account_ref: "alice", credential: { kind: "password", secret: "hunter2", extra: { username: "alice" } } });
    expect(password).toHaveValue("");
    expect(document.body.innerHTML).not.toContain("hunter2");

    await userEvent.type(password, "correct horse");
    await userEvent.click(screen.getByRole("button", { name: "Connect and continue" }));
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith(`/migration/new?plan=${IDS.plan}`));
    expect(fake.sent("POST", "/migration/sources")).toHaveLength(1);
    expect(fake.sent("PATCH", `/migration/sources/${IDS.source}`)[0].body).toMatchObject({ credential: { kind: "password", secret: "correct horse" } });
    expect(fake.sent("POST", `${PLAN_PATH}/wizard`)[0].body).toEqual({ step: "connection", data: { source_id: IDS.source } });
    expect(document.body.innerHTML).not.toContain("correct horse");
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
