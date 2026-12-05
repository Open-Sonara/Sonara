import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { Collection } from "@/lib/collections/types";
import type { QualityNotificationSettings } from "@/lib/quality/automation";
import { CollectionQuality } from "./collection-quality";
import { QualityNotificationSettingsSection } from "./quality-notifications";
import { RewindQualityInsights } from "./rewind-quality";

const { api, toast } = vi.hoisted(() => ({
  api: { notifications: vi.fn(), updateNotifications: vi.fn(), report: vi.fn(), requestReport: vi.fn(), requirements: vi.fn(), requestCollectionUpgrades: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn() },
}));
let permissions: string[] = ["quality.use", "collections.use"];

vi.mock("sonner", () => ({ toast }));
vi.mock("next/link", () => ({ default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => <a href={href} {...rest}>{children}</a> }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/lib/quality/automation", async (original) => ({ ...(await original<typeof import("@/lib/quality/automation")>()), qualityAutomationApi: api }));

beforeAll(() => {
  // Radix Select needs these in jsdom
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.scrollIntoView ??= () => {};
});

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

function collection(extra: Record<string, unknown>, over: Partial<Collection> = {}): Collection {
  return {
    id: "c1", kind: "recording_set", name: "Road trip", description: null, scope: "personal", owner_id: "me", owner_name: "Me", access: "owner",
    state: "active", state_changed_at: null, definition: {}, artist_id: null, album_id: null, release_group_id: null, edition_id: null,
    profile_id: null, monitoring: "disabled", acquisition_mode: "disabled", artwork_id: null, artwork_url: null, origin: "user", needs_review: false,
    stats: { eligible: 4, satisfied: 4, owned: 4, playable: 4, quality_ok: 1, replicated: 0, unverified: 0, missing: 0, excluded: 0, completion: 100, provisional: false, extra, computed_at: null },
    refreshed_at: null, created_at: "2026-12-04T10:00:00Z", updated_at: "2026-12-04T10:00:00Z", ...over,
  };
}

const coverage = { applicable: 4, preferred: 1, acceptable: 1, temporary: 1, below_quality: 1, not_assessable: 0, not_applicable: 0 };
const profile = { applicable: true, id: "qp", name: "Flexible Audiophile", source: "official", legacy: null };

beforeEach(() => {
  permissions = ["quality.use", "collections.use"];
  for (const fn of Object.values(api)) fn.mockReset();
  toast.success.mockReset();
  toast.error.mockReset();
});

describe("A collection's quality", () => {
  it("says Not applicable without a quality profile and offers nothing to upgrade", () => {
    wrap(<CollectionQuality collection={collection({ quality: { ...coverage, applicable: 0, preferred: 0, acceptable: 0, temporary: 0, below_quality: 0, not_applicable: 4 }, quality_profile: { applicable: false, id: null, name: null, source: null, legacy: null } })} />);
    expect(screen.getByTestId("collection-quality-summary")).toHaveTextContent("Not applicable");
    expect(screen.getByTestId("collection-quality-profile")).toHaveTextContent("No quality profile");
    expect(screen.queryByTestId("collection-quality-upgrade")).not.toBeInTheDocument();
    expect(screen.queryByTestId("collection-quality-parts")).not.toBeInTheDocument();
  });

  it("waits for the next count before claiming anything", () => {
    wrap(<CollectionQuality collection={collection({})} />);
    expect(screen.getByTestId("collection-quality-summary")).toHaveTextContent("Not counted yet");
  });

  it("shows acceptable and temporary apart, keeps below-quality owned, and asks for better versions", async () => {
    api.requestCollectionUpgrades.mockResolvedValue({ requested: 2, items: [{ track_id: "a", ok: true, watch_id: "w1", request_only: false, reason: null }, { track_id: "b", ok: true, watch_id: "w2", request_only: true, reason: null }] });
    wrap(<CollectionQuality collection={collection({ quality: coverage, quality_profile: profile })} />);
    expect(screen.getByTestId("collection-quality-summary")).toHaveTextContent("1 of 4 at the preferred quality");
    expect(screen.getByTestId("collection-quality-acceptable")).toHaveTextContent("1 acceptable quality");
    expect(screen.getByTestId("collection-quality-temporary")).toHaveTextContent("1 temporary fallback");
    expect(screen.getByTestId("collection-quality-below_quality")).toHaveTextContent("1 below the quality wanted");
    expect(screen.getByText(/still count as owned/)).toBeInTheDocument();
    await userEvent.setup().click(screen.getByTestId("collection-quality-upgrade"));
    await waitFor(() => expect(api.requestCollectionUpgrades).toHaveBeenCalledWith("c1", { states: ["below_quality", "temporary"] }));
    expect(toast.success).toHaveBeenCalledWith("Asked for better versions of 2 recordings");
  });

  it("keeps the request from people without quality.use", () => {
    permissions = ["collections.use"];
    wrap(<CollectionQuality collection={collection({ quality: coverage, quality_profile: profile })} />);
    expect(screen.queryByTestId("collection-quality-upgrade")).not.toBeInTheDocument();
  });

  it("lists the owned recordings a quality filter matches", async () => {
    api.requirements.mockResolvedValue({ items: [{ id: "r1", title: "Mirage", artist_name: "Band", release_title: "Dunes", satisfaction: "owned", quality_state: "below_quality", quality_label: "Below the quality wanted", upgrade_available: true, track: { id: "t1", title: "Mirage" }, track_hidden: false }], next_cursor: null });
    wrap(<CollectionQuality collection={collection({ quality: coverage, quality_profile: profile })} />);
    const user = userEvent.setup();
    await user.click(screen.getByTestId("collection-quality-filter"));
    await user.click(await screen.findByRole("option", { name: "Below the quality wanted" }));
    const list = await screen.findByTestId("collection-quality-list");
    expect(api.requirements).toHaveBeenCalledWith("c1", "below_minimum", null);
    expect(within(list).getByText("Mirage")).toBeInTheDocument();
    expect(within(list).getByText("Upgrade available")).toBeInTheDocument();
  });
});

function settings(over: Partial<QualityNotificationSettings> = {}): QualityNotificationSettings {
  return {
    frequency: "daily", chosen_frequency: null, default_frequency: "daily", digests_available: true, min_severity: "info", chosen_min_severity: null, default_min_severity: "info",
    muted: false, events: [{ event: "quality.upgrade_completed", severity: "info", in_digest: true }, { event: "quality.backup_quota_reached", severity: "error", in_digest: false }], last_digest_at: null, ...over,
  };
}

describe("Quality notification settings", () => {
  it("chooses a severity threshold", async () => {
    api.notifications.mockResolvedValue(settings());
    api.updateNotifications.mockResolvedValue(settings({ chosen_min_severity: "warning", min_severity: "warning" }));
    wrap(<QualityNotificationSettingsSection />);
    const user = userEvent.setup();
    await user.click(await screen.findByTestId("quality-notification-severity"));
    await user.click(await screen.findByRole("option", { name: "Warnings and errors" }));
    await waitFor(() => expect(api.updateNotifications).toHaveBeenCalledWith({ min_severity: "warning" }));
    expect(screen.getByTestId("quality-notification-frequency")).toBeInTheDocument();
  });

  it("says notifications arrive at once when the server has no quality digests", async () => {
    api.notifications.mockResolvedValue(settings({ digests_available: false, frequency: "instant", default_frequency: "instant" }));
    wrap(<QualityNotificationSettingsSection />);
    expect(await screen.findByTestId("quality-digests-off")).toHaveTextContent("arrive as they happen");
    expect(screen.queryByTestId("quality-notification-frequency")).not.toBeInTheDocument();
  });
});

describe("Rewind's sound quality", () => {
  it("shows real cards and says how many plays the listening card covers", () => {
    const report = {
      quality_insights: {
        cards: [{ type: "quality_upgrades", count: 2, lossless: 1, fallbacks_replaced: 0 }, { type: "quality_listening", plays: 3, lossless_share: 66.7, hires_share: 0, transcoded_share: 33.3, remote_share: 0, fallback_plays: 0 }],
        library: { available: true, reason: null },
        listening: { available: true, reason: "Only 3 of 10 plays recorded what was delivered (Sonara records it from version 1.8.0 on).", covered_plays: 3, total_plays: 10, since: "2026-12-01T00:00:00Z" },
      },
    } as never;
    render(<RewindQualityInsights report={report} />);
    expect(screen.getByTestId("rewind-quality-card-quality_upgrades")).toHaveTextContent("2 recordings");
    expect(screen.getByTestId("rewind-quality-card-quality_listening")).toHaveTextContent("66.7%");
    expect(screen.getByTestId("rewind-quality-listening-note")).toHaveTextContent("Only 3 of 10 plays");
  });

  it("invents nothing for periods before delivered quality was recorded", () => {
    const report = { quality_insights: { cards: [], library: { available: false, reason: "Nothing changed." }, listening: { available: false, reason: "Sonara records the quality it delivered for each play from version 1.8.0 on; plays in this period were before that, so there's nothing to show.", covered_plays: 0, total_plays: 12, since: null } } } as never;
    render(<RewindQualityInsights report={report} />);
    expect(screen.queryByTestId("rewind-quality-card-quality_listening")).not.toBeInTheDocument();
    expect(screen.getByTestId("rewind-quality-listening-note")).toHaveTextContent("from version 1.8.0 on");
  });

  it("renders nothing for older reports", () => {
    const { container } = render(<RewindQualityInsights report={{} as never} />);
    expect(container).toBeEmptyDOMElement();
  });
});
