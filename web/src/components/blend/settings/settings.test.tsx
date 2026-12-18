import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { type ReactNode, useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { BLEND_ID, blendAccess, blendDetail } from "@/lib/blend/fixtures";
import { blendKeys } from "@/lib/blend/keys";
import type { BlendDetail } from "@/lib/blend/types";
import { blendOptions } from "@/lib/blend/w1-fixtures";
import { BlendSettingsPage } from "./blend-settings-page";
import { CenterSettingsPage } from "./center-settings-page";

let permissions = ["library.stream", "blend.use"];
const push = vi.fn();
const { blends, admin, recycle } = vi.hoisted(() => ({
  blends: { options: vi.fn(), get: vi.fn(), update: vi.fn(), archive: vi.fn(), restore: vi.fn(), remove: vi.fn(), preferences: vi.fn(), savePreferences: vi.fn() },
  admin: { settings: vi.fn(), saveSettings: vi.fn(), list: vi.fn(), remove: vi.fn() },
  recycle: { retention: vi.fn() },
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: vi.fn() }), usePathname: () => "/blends/settings", useSearchParams: () => new URLSearchParams() }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/lib/blend/api", async (original) => {
  const actual = await original<typeof import("@/lib/blend/api")>();
  return { ...actual, blendsApi: { ...actual.blendsApi, ...blends } };
});
vi.mock("@/lib/blend/admin", async (original) => {
  const actual = await original<typeof import("@/lib/blend/admin")>();
  return { ...actual, blendAdminApi: admin };
});
vi.mock("@/lib/vault/recycle", async (original) => {
  const actual = await original<typeof import("@/lib/vault/recycle")>();
  return { ...actual, recycleApi: { ...actual.recycleApi, ...recycle } };
});
vi.mock("@/components/blend/slots/slots", () => ({ BlendSlots: ({ kind }: { kind: string }) => <div data-testid={`slots-${kind}`} /> }));

/** A stand-in for the Blend's frame: the page gets the Blend from the query, as `useBlend()` does. */
let client: QueryClient;
vi.mock("@/components/blend/blend-shell", async () => {
  const { useQuery } = await import("@tanstack/react-query");
  return {
    useBlend: () => {
      const query = useQuery({ queryKey: ["blends", "one", "b1e4d000-0000-4000-8000-000000000001", "detail"], queryFn: () => blends.get("b1e4d000-0000-4000-8000-000000000001") });
      return query.data as BlendDetail;
    },
  };
});

function Frame({ blend, children }: { blend: BlendDetail; children: ReactNode }) {
  useState(() => client.setQueryData(blendKeys.detail(BLEND_ID), blend));
  return <>{children}</>;
}

function wrap(node: ReactNode, blend?: BlendDetail) {
  client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0, staleTime: Infinity } } });
  return render(<QueryClientProvider client={client}>{blend ? <Frame blend={blend}>{node}</Frame> : node}</QueryClientProvider>);
}

const refusal = (status: number, code: string, details?: Record<string, unknown>) => new ApiError({ status, code, message: "No.", details });

const SERVER = {
  enabled: true,
  max_participants: 12,
  max_tracks: 200,
  max_blends_per_person: 20,
  min_interval_hours: 6,
  manual_cooldown_minutes: 10,
  max_concurrent_jobs: 2,
  refreshes_per_tick: 20,
  snapshots_kept: 30,
  allow_links: true,
  invitation_max_days: 14,
  guests_enabled: false,
  guests_per_blend: 5,
  guest_max_days: 7,
  external_discovery: true,
  advanced_analysis: true,
  digest_frequency: "off",
};

beforeEach(() => {
  permissions = ["library.stream", "blend.use"];
  push.mockReset();
  for (const fn of [...Object.values(blends), ...Object.values(admin), ...Object.values(recycle)]) fn.mockReset();
  blends.options.mockResolvedValue(blendOptions());
  recycle.retention.mockResolvedValue({ days: 30, purge_files: false });
});

describe("a Blend's settings", () => {
  it("saves only what changed, with the version it started from", async () => {
    const blend = blendDetail();
    blends.update.mockResolvedValue({ ...blend, name: "Long drive", version: 2 });
    wrap(<BlendSettingsPage />, blend);
    const name = await screen.findByTestId("blend-name");
    await userEvent.clear(name);
    await userEvent.type(name, "Long drive");
    await userEvent.click(screen.getByTestId("blend-rule-clean"));
    await userEvent.click(screen.getByTestId("blend-settings-save"));
    await waitFor(() => expect(blends.update).toHaveBeenCalledWith(BLEND_ID, { expected_version: 1, name: "Long drive", settings: { rules: { content: { explicit: "clean_only" } } } }));
    expect(screen.getByTestId("slots-SETTINGS")).toBeInTheDocument();
  });

  it("keeps the edits when somebody else saved first, and says what they changed", async () => {
    const blend = blendDetail();
    const theirs = { ...blend, version: 2, description: "Changed by Ben" };
    blends.update.mockRejectedValue(refusal(409, "conflict", { current_version: 2 }));
    blends.get.mockResolvedValue(theirs);
    wrap(<BlendSettingsPage />, blend);
    const name = await screen.findByTestId("blend-name");
    await userEvent.clear(name);
    await userEvent.type(name, "Mine");
    await userEvent.click(screen.getByTestId("blend-settings-save"));
    const notice = await screen.findByTestId("blend-settings-conflict");
    expect(notice).toHaveTextContent("Someone else changed these settings while you were editing: Description.");
    expect(screen.getByTestId("blend-name")).toHaveValue("Mine");
    expect(screen.getByLabelText(/Description/)).toHaveValue("Changed by Ben");
    blends.update.mockResolvedValue({ ...theirs, name: "Mine", version: 3 });
    await userEvent.click(screen.getByTestId("blend-settings-save"));
    await waitFor(() => expect(blends.update).toHaveBeenLastCalledWith(BLEND_ID, { expected_version: 2, name: "Mine" }));
  });

  it("checks before saving, and shows the server's field errors where they belong", async () => {
    const blend = blendDetail();
    blends.update.mockRejectedValue(refusal(422, "validation_error", { fields: { "body.rules.length.value": ["This server allows at most 200 tracks in a Blend."] } }));
    wrap(<BlendSettingsPage />, blend);
    const length = await screen.findByTestId("blend-rule-length");
    await userEvent.clear(length);
    await userEvent.click(screen.getByTestId("blend-settings-save"));
    expect(await screen.findByText("Enter a whole number from 10 to 500.")).toBeInTheDocument();
    expect(blends.update).not.toHaveBeenCalled();
    await userEvent.type(length, "300");
    await userEvent.click(screen.getByTestId("blend-settings-save"));
    expect(await screen.findByText("This server allows at most 200 tracks in a Blend.")).toBeInTheDocument();
  });

  it("warns that everyone confirms when the Blend asks for more, and shows roles' permissions to the owner only", async () => {
    const blend = blendDetail({ settings: { ...blendDetail().settings, sharing_request: { ...blendDetail().settings.sharing_request, modules: false }, permissions: { participant: { vote: true, invite: false } } } });
    const view = wrap(<BlendSettingsPage />, blend);
    await userEvent.click(await screen.findByRole("switch", { name: /Switch modules/ }));
    expect(screen.getByTestId("blend-asks-more")).toHaveTextContent("Everyone in the Blend is asked to confirm");
    expect(screen.getByTestId("blend-rules-permissions")).toBeInTheDocument();
    view.unmount();
    wrap(<BlendSettingsPage />, blendDetail({ role: "administrator", access: blendAccess(["view", "configure", "invite"]) }));
    await screen.findByTestId("blend-name");
    expect(screen.queryByTestId("blend-rules-permissions")).toBeNull();
    expect(screen.queryByTestId("blend-keep-or-delete")).toBeNull();
  });

  it("archives, and says where a deleted Blend goes and for how long", async () => {
    permissions = ["library.stream", "blend.use", "vault.use"];
    const blend = blendDetail();
    blends.archive.mockResolvedValue({ ...blend, status: "archived", archived_at: "2026-12-17T10:00:00Z", version: 2 });
    blends.remove.mockResolvedValue(undefined);
    wrap(<BlendSettingsPage />, blend);
    await userEvent.click(await screen.findByTestId("blend-archive"));
    await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Archive" }));
    await waitFor(() => expect(blends.archive).toHaveBeenCalledWith(BLEND_ID));
    expect(await screen.findByTestId("blend-archived")).toHaveTextContent("This Blend is archived");
    expect(screen.getByTestId("blend-name")).toBeDisabled();
    // Restore… took the place of Archive…, and has focus
    await waitFor(() => expect(screen.getByTestId("blend-restore")).toHaveFocus());
    await userEvent.click(screen.getByTestId("blend-delete"));
    const dialog = await screen.findByRole("alertdialog");
    await waitFor(() => expect(dialog).toHaveTextContent("It goes to the recycle bin for 30 days"));
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(blends.remove).toHaveBeenCalledWith(BLEND_ID));
    expect(push).toHaveBeenCalledWith("/blends");
  });

  it("asks for a new end when restoring a Blend whose end passed", async () => {
    const blend = blendDetail({ status: "expired", type: "temporary", expires_at: "2026-12-01T10:00:00Z" });
    blends.restore.mockRejectedValue(refusal(422, "validation_error", { fields: { "body.expires_at": ["Choose an end in the future."] } }));
    wrap(<BlendSettingsPage />, blend);
    await userEvent.click(await screen.findByTestId("blend-restore"));
    await userEvent.click(await screen.findByTestId("blend-restore-confirm"));
    expect(await screen.findByText("A Temporary Blend needs an end.")).toBeInTheDocument();
    expect(blends.restore).not.toHaveBeenCalled();
  });
});

describe("the center's settings", () => {
  it("saves only the preferences that changed", async () => {
    blends.preferences.mockResolvedValue({ allow_invites: true, sharing: { artists: true }, notify: { invitation: true }, quiet_hours: { enabled: false, start: "22:00", end: "08:00" }, modules: ["m1"] });
    blends.savePreferences.mockImplementation(async (changes) => ({ allow_invites: false, sharing: { artists: true }, notify: { invitation: true }, quiet_hours: { enabled: false, start: "22:00", end: "08:00" }, modules: ["m1"], ...changes }));
    wrap(<CenterSettingsPage />);
    await userEvent.click(await screen.findByTestId("blend-allow-invites"));
    await userEvent.click(screen.getByRole("switch", { name: /New participants/ }));
    await userEvent.click(screen.getByTestId("blend-preferences-save"));
    await waitFor(() => expect(blends.savePreferences).toHaveBeenCalledWith({ allow_invites: false, notify: { invitation: true, member_joined: true } }));
    expect(screen.queryByTestId("blend-server-section")).toBeNull();
  });

  it("gives administrators the server's settings even while Blend is off, and the list says what they can't see", async () => {
    permissions = ["library.stream", "blend.use", "system.manage"];
    blends.preferences.mockRejectedValue(refusal(409, "blends_disabled"));
    blends.options.mockRejectedValue(refusal(409, "blends_disabled"));
    admin.settings.mockResolvedValue({ ...SERVER, enabled: false });
    admin.list.mockRejectedValue(refusal(409, "blends_disabled"));
    admin.saveSettings.mockImplementation(async (value) => value);
    wrap(<CenterSettingsPage />);
    expect(await screen.findByText("Blend is turned off on this server")).toBeInTheDocument();
    expect(await screen.findByText("Blend is off, so the list isn’t shown. Turn it on above to see it.")).toBeInTheDocument();
    expect(screen.getByTestId("blend-administration")).toHaveTextContent("Not its tracks, votes, notes or what anyone shares.");
    await userEvent.click(await screen.findByTestId("blend-server-enabled"));
    await userEvent.click(screen.getByTestId("blend-server-save"));
    await waitFor(() => expect(admin.saveSettings).toHaveBeenCalledWith({ ...SERVER, enabled: true }));
  });

  it("lists every Blend for administrators, without what's in them, and deletes one", async () => {
    permissions = ["library.stream", "blend.use", "system.manage"];
    blends.preferences.mockResolvedValue({ allow_invites: true, sharing: {}, notify: {}, quiet_hours: { enabled: false, start: "22:00", end: "08:00" }, modules: [] });
    admin.settings.mockResolvedValue(SERVER);
    admin.list.mockResolvedValue({ items: [{ id: BLEND_ID, name: "Road trip", owner: null, status: "active", participants: 3, snapshots: 4, created_at: "2026-12-01T10:00:00Z", last_generated_at: null }], next_cursor: null });
    admin.remove.mockResolvedValue(undefined);
    wrap(<CenterSettingsPage />);
    const row = await screen.findByTestId("blend-admin-row");
    expect(row).toHaveTextContent("Road trip");
    expect(row).toHaveTextContent("Without their name");
    expect(row).toHaveTextContent("Never");
    await userEvent.click(within(row).getByRole("button", { name: "Delete Road trip" }));
    await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(admin.remove).toHaveBeenCalledWith(BLEND_ID));
  });
});
