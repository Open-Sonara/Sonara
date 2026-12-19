import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { show, violations } from "@/components/insights/sharing/test-server";
import { PrivacySettingsPage } from "./privacy-settings";

let permissions: string[] = [];
const { section } = vi.hoisted(() => ({ section: (name: string) => () => <section aria-label={name} /> }));
vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams(), usePathname: () => "/settings/privacy", useRouter: () => ({ push: vi.fn(), replace: vi.fn() }) }));
vi.mock("@/lib/auth/auth-provider", () => {
  const me = () => ({ id: "me", history_enabled: true, permissions });
  return { useCurrentUser: me, useAuth: () => ({ user: me(), preferences: {}, refresh: vi.fn() }) };
});
// Each has its own tests.
vi.mock("@/components/insights/privacy/analytics-data", () => ({ AnalyticsData: section("Analytics") }));
vi.mock("@/components/insights/privacy/choose-plays", () => ({ ChoosePlays: section("Choose plays") }));
vi.mock("@/components/insights/privacy/kept", () => ({ KeptHowLong: section("Kept") }));
vi.mock("./imported-history", () => ({ ImportedHistorySection: section("Imported") }));
vi.mock("./public-profile", () => ({ HistoryImportSection: section("Import"), PublicProfileSection: section("Profile") }));
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, historyApi: { ...actual.historyApi, exportUrl: "#export" } }; // jsdom can't download
});

const sections = () => screen.getAllByRole("region").map((region) => region.getAttribute("aria-label"));

beforeEach(() => void (permissions = ["library.stream"]));

describe("the privacy page", () => {
  it("has choosing plays, how long it's kept and deleting analytics in one place, and links to what is recorded", async () => {
    show(<PrivacySettingsPage />);
    expect(sections()).toEqual(expect.arrayContaining(["Choose plays", "Imported", "Kept", "Analytics"]));
    expect(screen.getByRole("link", { name: "Insights’ settings" })).toHaveAttribute("href", "/insights/settings#privacy");
    expect(await violations()).toEqual([]);
  });

  it("says what the download holds and that it takes a while, and that the browser has it after the click", async () => {
    show(<PrivacySettingsPage />);
    expect(screen.getByText(/It’s put together while it downloads\./)).toHaveAttribute("role", "status");
    await userEvent.click(screen.getByRole("link", { name: "Download my data" }));
    await waitFor(() => expect(screen.getByText(/Your browser was asked to download the file/)).toHaveAttribute("role", "status"));
  });

  it("leaves out everything about listening for accounts that can't listen", () => {
    permissions = [];
    show(<PrivacySettingsPage />);
    for (const name of ["Choose plays", "Kept", "Analytics", "Imported"]) expect(sections()).not.toContain(name);
    expect(screen.getByRole("link", { name: "Download my data" })).toBeInTheDocument();
  });
});
