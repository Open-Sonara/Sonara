import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { Permission } from "@/lib/api/types";
import { canSeeFlow, flowListTabs, flowStateFromError, flowStateFromSettings, listTabQuery, parseListTab, showRunSubmenu, workflowRowActions } from "./flow-access";
import type { FlowWorkflowSummary } from "./types";

const who = (id: string, ...permissions: Permission[]) => ({ id, permissions });
const workflow = (overrides: Partial<FlowWorkflowSummary> = {}): Pick<FlowWorkflowSummary, "scope" | "owner" | "can_edit" | "can_run" | "version"> => ({
  scope: "personal",
  owner: { id: "me", name: "Me" },
  can_edit: true,
  can_run: true,
  version: 2,
  ...overrides,
});

describe("who sees Flow", () => {
  it("shows Flow with flow.use or flow.manage only", () => {
    expect(canSeeFlow(who("a", "flow.use"))).toBe(true);
    expect(canSeeFlow(who("a", "flow.manage"))).toBe(true);
    expect(canSeeFlow(who("a", "library.view"))).toBe(false);
    expect(canSeeFlow(null)).toBe(false);
  });

  it("offers the System and Everyone's tabs only to people who manage Flow", () => {
    expect(flowListTabs(who("a", "flow.use"))).toEqual(["personal", "shared"]);
    expect(flowListTabs(who("a", "flow.use", "flow.manage"))).toEqual(["personal", "shared", "system", "all"]);
    expect(parseListTab("system", ["personal", "shared"])).toBe("personal");
    expect(parseListTab("shared", ["personal", "shared"])).toBe("shared");
  });

  it("keeps your own workflows in Mine once you share them, and out of Shared with me", () => {
    const mine = { scope: "shared" as const, owner: { id: "me", name: "Me" } };
    const theirs = { scope: "shared" as const, owner: { id: "sam", name: "Sam" } };
    const personal = { scope: "personal" as const, owner: { id: "me", name: "Me" } };
    const system = { scope: "system" as const, owner: null };
    const tab = (t: Parameters<typeof listTabQuery>[0]) => listTabQuery(t, "me");
    expect(tab("personal").scope).toBe("all");
    expect([mine, theirs, personal, system].filter(tab("personal").keep)).toEqual([mine, personal]);
    expect(tab("shared").scope).toBe("shared");
    expect([mine, theirs].filter(tab("shared").keep)).toEqual([theirs]);
    expect(tab("all")).toMatchObject({ scope: "all" });
    expect([mine, theirs, personal, system].filter(tab("all").keep)).toHaveLength(4);
  });
});

describe("workflow row actions", () => {
  it("gives the owner everything", () => {
    expect(workflowRowActions(who("me", "flow.use"), workflow())).toEqual({
      open: true,
      run: true,
      history: true,
      duplicate: true,
      export: true,
      share: true,
      options: true,
      suspend: true,
      remove: true,
      toggle: true,
    });
  });

  it("limits a view-only sharee to opening, history, duplicating and exporting", () => {
    const actions = workflowRowActions(who("sam", "flow.use"), workflow({ scope: "shared", can_edit: false, can_run: false }));
    expect(actions).toMatchObject({ open: true, history: true, duplicate: true, export: true, run: false, share: false, options: false, suspend: false, remove: false, toggle: false });
  });

  it("lets a sharee with edit access change it, but not turn it on, suspend, share or delete it", () => {
    expect(workflowRowActions(who("sam", "flow.use"), workflow({ scope: "shared" }))).toMatchObject({ options: true, run: true, toggle: false, suspend: false, share: false, remove: false });
  });

  it("needs a published version to run", () => {
    expect(workflowRowActions(who("me", "flow.use"), workflow({ version: null })).run).toBe(false);
  });

  it("keeps system workflows to people who manage Flow", () => {
    const system = workflow({ scope: "system", owner: null, can_edit: false, can_run: false });
    expect(workflowRowActions(who("me", "flow.use"), system)).toMatchObject({ duplicate: false, share: false, remove: false, suspend: false });
    expect(workflowRowActions(who("me", "flow.manage"), { ...system, can_edit: true })).toMatchObject({ duplicate: true, share: false, remove: true, suspend: true, toggle: true });
  });
});

describe("the context menus' Run workflow submenu", () => {
  it("shows with flow.use and at least one manual workflow", () => {
    expect(showRunSubmenu(who("a", "flow.use"), [{ id: "w", name: "Tag it" }])).toBe(true);
    expect(showRunSubmenu(who("a", "flow.use"), [])).toBe(false);
    expect(showRunSubmenu(who("a", "flow.use"), undefined)).toBe(false);
    expect(showRunSubmenu(who("a", "flow.manage"), [{ id: "w", name: "Tag it" }])).toBe(false);
    expect(showRunSubmenu(null, [{ id: "w", name: "Tag it" }])).toBe(false);
  });
});

describe("the server-wide state", () => {
  it("reads the settings, the emergency stop first", () => {
    expect(flowStateFromSettings({ enabled: true, suspended: false })).toBe("on");
    expect(flowStateFromSettings({ enabled: false, suspended: false })).toBe("off");
    expect(flowStateFromSettings({ enabled: false, suspended: true })).toBe("suspended");
    expect(flowStateFromSettings(undefined)).toBeNull();
  });

  it("reads refusals for people who can't read the settings", () => {
    expect(flowStateFromError(new ApiError({ status: 409, code: "flow_disabled", message: "Flow is off" }))).toBe("off");
    expect(flowStateFromError(new ApiError({ status: 409, code: "flow_suspended", message: "Stopped" }))).toBe("suspended");
    expect(flowStateFromError(new ApiError({ status: 503, code: "service_unavailable", message: "x", details: { reason: "flow_suspended" } }))).toBe("suspended");
    expect(flowStateFromError(new ApiError({ status: 403, code: "forbidden", message: "No" }))).toBeNull();
    expect(flowStateFromError(new Error("boom"))).toBeNull();
  });
});
