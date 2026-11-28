import { describe, expect, it } from "vitest";
import type { SetupStatus, User } from "@/lib/api/types";
import { decideGate, firstIncompleteStep, isStepReachable, loginPathFor, resolveSetupView, safeNextPath } from "./gate";

const steps = (overrides: Partial<SetupStatus["steps"]> = {}): SetupStatus["steps"] => ({
  admin: false,
  library: false,
  audio: false,
  integrations: false,
  background: false,
  ...overrides,
});

const setup = (overrides: Partial<SetupStatus> = {}): SetupStatus => ({
  completed: false,
  admin_exists: false,
  requires_setup_token: false,
  steps: steps(),
  ...overrides,
});

const user = (permissions: string[] = ["system.manage"]): User => ({
  id: "u1",
  username: "zoey",
  display_name: "Zoey",
  email: null,
  is_active: true,
  roles: ["admin"],
  permissions,
  history_enabled: true,
  created_at: "2026-11-27T00:00:00Z",
  last_login_at: null,
});

describe("decideGate — app area", () => {
  it("waits while setup status is loading", () => {
    expect(decideGate("app", { setup: undefined, user: undefined })).toEqual({ status: "loading" });
  });

  it("sends everyone to /setup until setup is completed", () => {
    expect(decideGate("app", { setup: setup(), user: null })).toEqual({ status: "redirect", to: "/setup" });
    expect(decideGate("app", { setup: setup(), user: user() })).toEqual({ status: "redirect", to: "/setup" });
  });

  it("waits for /auth/me after setup is complete", () => {
    expect(decideGate("app", { setup: setup({ completed: true }), user: undefined })).toEqual({ status: "loading" });
  });

  it("redirects signed-out users to /login with a return path", () => {
    expect(decideGate("app", { setup: setup({ completed: true }), user: null, location: "/settings/sessions" })).toEqual({
      status: "redirect",
      to: "/login?next=%2Fsettings%2Fsessions",
    });
    expect(decideGate("app", { setup: setup({ completed: true }), user: null, location: "/" })).toEqual({
      status: "redirect",
      to: "/login",
    });
  });

  it("allows signed-in users", () => {
    expect(decideGate("app", { setup: setup({ completed: true }), user: user() })).toEqual({ status: "allow" });
  });
});

describe("decideGate — auth area", () => {
  it("sends to /setup before setup is completed", () => {
    expect(decideGate("auth", { setup: setup(), user: null })).toEqual({ status: "redirect", to: "/setup" });
  });

  it("shows the form to signed-out users", () => {
    expect(decideGate("auth", { setup: setup({ completed: true }), user: null })).toEqual({ status: "allow" });
  });

  it("sends signed-in users to a safe next path or home", () => {
    const done = setup({ completed: true });
    expect(decideGate("auth", { setup: done, user: user(), next: "/settings" })).toEqual({ status: "redirect", to: "/settings" });
    expect(decideGate("auth", { setup: done, user: user(), next: "https://evil.example" })).toEqual({ status: "redirect", to: "/" });
    expect(decideGate("auth", { setup: done, user: user(), next: "//evil.example" })).toEqual({ status: "redirect", to: "/" });
  });
});

describe("decideGate — setup area", () => {
  it("allows the wizard while setup is incomplete, signed in or not", () => {
    expect(decideGate("setup", { setup: setup(), user: undefined })).toEqual({ status: "allow" });
    expect(decideGate("setup", { setup: setup({ admin_exists: true }), user: null })).toEqual({ status: "allow" });
  });

  it("leaves the wizard once setup is completed", () => {
    expect(decideGate("setup", { setup: setup({ completed: true }), user: user() })).toEqual({ status: "redirect", to: "/" });
    expect(decideGate("setup", { setup: setup({ completed: true }), user: null })).toEqual({ status: "redirect", to: "/login" });
  });
});

describe("safeNextPath rejects every way off the site", () => {
  const origin = "https://music.example.org";
  it("keeps normal paths", () => {
    expect(safeNextPath("/", origin)).toBe("/");
    expect(safeNextPath("/albums/1?tab=tracks#top", origin)).toBe("/albums/1?tab=tracks#top");
    expect(safeNextPath("/settings/profile", origin)).toBe("/settings/profile");
  });
  it("refuses control characters, backslashes, protocol-relative and absolute URLs", () => {
    expect(safeNextPath("/\t/evil.example", origin)).toBeNull();
    expect(safeNextPath("/\n/evil.example", origin)).toBeNull();
    expect(safeNextPath(decodeURIComponent("/%09/evil"), origin)).toBeNull();
    expect(safeNextPath("/\u007f/evil", origin)).toBeNull();
    expect(safeNextPath("//evil", origin)).toBeNull();
    expect(safeNextPath("/\\evil", origin)).toBeNull();
    expect(safeNextPath("/a\\b", origin)).toBeNull();
    expect(safeNextPath("https://evil", origin)).toBeNull();
    expect(safeNextPath("javascript:alert(1)", origin)).toBeNull();
    expect(safeNextPath("  /x", origin)).toBeNull();
  });
});

describe("safeNextPath / loginPathFor", () => {
  it("rejects external and auth paths", () => {
    expect(safeNextPath("/settings/profile?x=1")).toBe("/settings/profile?x=1");
    expect(safeNextPath("settings")).toBeNull();
    expect(safeNextPath("/\\evil")).toBeNull();
    expect(safeNextPath("/login")).toBeNull();
    expect(safeNextPath("/login?next=/x")).toBeNull();
    expect(safeNextPath("/setup")).toBeNull();
    expect(safeNextPath("/registered-users")).toBe("/registered-users");
    expect(loginPathFor("/login")).toBe("/login");
  });
});

describe("setup wizard resume", () => {
  it("starts with the administrator", () => {
    expect(firstIncompleteStep(steps())).toBe("admin");
  });

  it("resumes at the first unsaved step", () => {
    expect(firstIncompleteStep(steps({ admin: true }))).toBe("library");
    expect(firstIncompleteStep(steps({ admin: true, library: true }))).toBe("audio");
    expect(firstIncompleteStep(steps({ admin: true, library: true, audio: true }))).toBe("integrations");
    expect(firstIncompleteStep(steps({ admin: true, library: true, audio: true, integrations: true }))).toBe("background");
    expect(
      firstIncompleteStep(steps({ admin: true, library: true, audio: true, integrations: true, background: true })),
    ).toBe("complete");
  });

  it("treats an empty library as skipped once a later step is saved", () => {
    expect(firstIncompleteStep(steps({ admin: true, audio: true }))).toBe("integrations");
    expect(firstIncompleteStep(steps({ admin: true, audio: true, integrations: true, background: true }))).toBe("complete");
  });

  it("resolves the wizard view from setup and session state", () => {
    expect(resolveSetupView(undefined, undefined)).toEqual({ view: "loading" });
    expect(resolveSetupView(setup({ completed: true }), null)).toEqual({ view: "done" });
    expect(resolveSetupView(setup(), undefined)).toEqual({ view: "wizard", step: "admin" });
    const adminExists = setup({ admin_exists: true, steps: steps({ admin: true }) });
    expect(resolveSetupView(adminExists, undefined)).toEqual({ view: "loading" });
    expect(resolveSetupView(adminExists, null)).toEqual({ view: "login" });
    expect(resolveSetupView(adminExists, user([]))).toEqual({ view: "forbidden" });
    expect(resolveSetupView(adminExists, user())).toEqual({ view: "wizard", step: "library" });
  });

  it("only lets the user revisit steps up to the furthest reached", () => {
    const s = setup({ admin_exists: true, steps: steps({ admin: true, library: true }) });
    expect(isStepReachable("admin", "audio", s)).toBe(false);
    expect(isStepReachable("library", "audio", s)).toBe(true);
    expect(isStepReachable("integrations", "audio", s)).toBe(false);
    expect(isStepReachable("audio", "audio", s)).toBe(true);
  });
});
