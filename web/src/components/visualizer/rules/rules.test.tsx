import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { RuleField, VizRule } from "@/lib/viz-app/center/types";
import { vizCapabilities, vizPreset, vizSettingsAnswer } from "@/lib/viz-app/fixtures";
import { VisualizerCenterShell } from "../center-shell";
import { RulesPage } from "./rules-page";

let playing: { id: string; title: string } | null = null;
let permissions = ["library.stream", "visualizer.use"];
const { api, center, toasts } = vi.hoisted(() => ({
  api: { capabilities: vi.fn(), settings: vi.fn(), saveSettings: vi.fn(), presets: vi.fn() },
  center: { rules: vi.fn(), ruleFields: vi.fn(), createRule: vi.fn(), updateRule: vi.fn(), deleteRule: vi.fn(), orderRules: vi.fn(), testRules: vi.fn(), pick: vi.fn() },
  toasts: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }),
}));

vi.mock("next/navigation", () => ({ usePathname: () => "/visualizer/rules", useSearchParams: () => new URLSearchParams(), useRouter: () => ({ push: vi.fn(), replace: vi.fn() }) }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }), useAuth: () => ({ user: { id: "me" }, features: null }) }));
vi.mock("@/lib/connect/device-info", () => ({ readStoredDeviceId: () => "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee" }));
vi.mock("@/stores/player-store", () => ({ selectCurrentEntry: () => (playing ? { track: playing } : null), usePlayerStore: (select: (s: unknown) => unknown) => select({}) }));
vi.mock("@/components/flow/editor/entity-picker", () => ({
  useEntityLists: () => ({ options: { genre: [{ value: "g-metal", label: "Metal" }, { value: "g-ambient", label: "Ambient" }] } }),
  EntityPicker: ({ label }: { label: string }) => <span>{label} picker</span>,
}));
vi.mock("@/lib/viz-app/api", async (original) => {
  const actual = await original<typeof import("@/lib/viz-app/api")>();
  return { ...actual, vizApi: { ...actual.vizApi, ...api } };
});
vi.mock("@/lib/viz-app/center/api", async (original) => {
  const actual = await original<typeof import("@/lib/viz-app/center/api")>();
  return { ...actual, centerApi: { ...actual.centerApi, ...center } };
});

const field = (over: Partial<RuleField>): RuleField => ({ field: "x", label: "X", help: "", kind: "things", ops: ["is", "is_not"], needs_song: true, of: null, unit: null, min: null, max: null, choices: null, ...over });
const FIELDS = {
  fields: [
    field({ field: "genre", label: "Genre", of: "genre" }),
    field({ field: "time", label: "Time of day", kind: "time", ops: ["between"], needs_song: false }),
    field({ field: "has_video", label: "Has a music video", kind: "yes_no", ops: ["is"] }),
  ],
  limits: { rules: 200, conditions: 20, depth: 3, values: 50 },
};
function rule(over: Partial<VizRule>): VizRule {
  return {
    id: "11111111-1111-4111-8111-111111111111",
    name: "Metal",
    enabled: true,
    position: 0,
    conditions: { all: [{ field: "genre", op: "is", value: ["g-metal"] }] },
    action: { preset: "builtin:aurora", intensity: 0.9 },
    when: "genre is Metal",
    then: "Aurora, strong",
    names: { "g-metal": "Metal" },
    preset: null,
    collection: null,
    problem: null,
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-01T10:00:00Z",
    ...over,
  };
}
const METAL = rule({});
const EVENING = rule({ id: "22222222-2222-4222-8222-222222222222", name: "Evenings", position: 1, conditions: { all: [{ field: "time", op: "between", value: ["21:00", "06:00"] }] }, action: { brightness: 0.6 }, when: "it’s between 21:00 and 06:00", then: "dimmer", problem: "missing" });

function page() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <VisualizerCenterShell>
        <RulesPage />
      </VisualizerCenterShell>
    </QueryClientProvider>,
  );
}
const rows = () => screen.getAllByTestId("viz-rule").map((r) => r.dataset.id);

beforeEach(() => {
  playing = null;
  permissions = ["library.stream", "visualizer.use"];
  for (const fn of [...Object.values(api), ...Object.values(center), toasts, toasts.success, toasts.error]) fn.mockReset();
  api.settings.mockResolvedValue(vizSettingsAnswer());
  api.capabilities.mockResolvedValue(vizCapabilities());
  api.presets.mockResolvedValue({ items: [vizPreset(), vizPreset({ ref: "builtin:pulse", name: "Pulse", motion: "high" })], next_cursor: null });
  center.rules.mockResolvedValue({ items: [METAL, EVENING] });
  center.ruleFields.mockResolvedValue(FIELDS);
});

describe("the rules", () => {
  it("read as sentences, in the order they're asked, and say what's wrong with one", async () => {
    page();
    await screen.findByTestId("viz-rules");
    expect(rows()).toEqual([METAL.id, EVENING.id]);
    expect(screen.getAllByTestId("viz-rule")[0]).toHaveTextContent("When genre is Metal →, then Aurora, strong");
    expect(within(screen.getAllByTestId("viz-rule")[1]).getByText(/gone/)).toBeInTheDocument();
  });

  it("without conditions read “Always”, not “When always”", async () => {
    const ANY = rule({ id: "33333333-3333-4333-8333-333333333333", name: "Everything", position: 2, conditions: { all: [] }, when: "Always", then: "Pulse" });
    center.rules.mockResolvedValue({ items: [ANY] });
    page();
    const row = await screen.findByTestId("viz-rule");
    expect(row).toHaveTextContent("Always →, then Pulse");
    expect(row).not.toHaveTextContent(/When/);
  });

  it("are switched off one by one at once", async () => {
    center.updateRule.mockImplementation(async () => {
      center.rules.mockResolvedValue({ items: [{ ...METAL, enabled: false }, EVENING] }); // what the server has now
      return { ...METAL, enabled: false };
    });
    page();
    const toggle = await screen.findByRole("switch", { name: "Use the rule Metal" });
    await userEvent.click(toggle);
    expect(center.updateRule).toHaveBeenCalledWith(METAL.id, { enabled: false });
    await waitFor(() => expect(screen.getByRole("switch", { name: "Use the rule Metal" })).not.toBeChecked());
  });

  it("are put in another order with the keyboard, which the server is told", async () => {
    center.orderRules.mockImplementation(async () => {
      center.rules.mockResolvedValue({ items: [EVENING, METAL] });
      return { items: [EVENING, METAL] };
    });
    page();
    await screen.findByTestId("viz-rules");
    const first = within(screen.getByTestId("viz-rules")).getAllByRole("listitem")[0];
    act(() => first.focus());
    await userEvent.keyboard("{Alt>}{ArrowDown}{/Alt}");
    expect(center.orderRules).toHaveBeenCalledWith([EVENING.id, METAL.id]);
    expect(rows()).toEqual([EVENING.id, METAL.id]); // at once
  });

  it("are all switched off together in the settings", async () => {
    api.saveSettings.mockResolvedValue(vizSettingsAnswer({ rules_enabled: false }));
    page();
    await userEvent.click(await screen.findByTestId("viz-rules-enabled"));
    expect(api.saveSettings).toHaveBeenCalledWith({ rules_enabled: false });
  });

  it("start from ready-made ones, made from what this server has", async () => {
    center.rules.mockResolvedValue({ items: [] });
    center.createRule.mockImplementation(async (body) => rule({ id: "33333333-3333-4333-8333-333333333333", name: body.name ?? "Rule" }));
    page();
    expect(await screen.findByText("No rules yet")).toBeInTheDocument();
    const examples = screen.getAllByTestId("viz-rule-example");
    expect(examples.map((e) => e.querySelector("span")?.textContent)).toEqual(expect.arrayContaining(["Metal", "Ambient", "Evenings", "Music videos"]));
    expect(screen.queryByText("Nightcore")).toBeNull(); // this server can't tell versions apart
    const evening = examples.find((e) => e.textContent?.includes("Evenings"))!;
    await userEvent.click(within(evening).getByRole("button", { name: "Use this" }));
    const editor = await screen.findByTestId("viz-rule-editor");
    expect(within(editor).getByRole("heading", { name: "New rule" })).toBeInTheDocument();
    await userEvent.click(within(editor).getByTestId("viz-rule-save"));
    await waitFor(() => expect(center.createRule).toHaveBeenCalledTimes(1));
    expect(center.createRule.mock.calls[0][0]).toMatchObject({ name: "Evenings", enabled: true, conditions: { all: [{ field: "time", op: "between", value: ["21:00", "06:00"] }] }, action: { brightness: 0.6 } });
    expect(toasts.success).toHaveBeenCalledWith("Added the rule “Evenings”.");
  });

  it("aren't there for people who may not make presets, and nothing is asked for", async () => {
    permissions = ["library.stream"];
    page();
    expect(await screen.findByText("This page isn’t available for your account")).toBeInTheDocument();
    expect(center.rules).not.toHaveBeenCalled();
    expect(center.ruleFields).not.toHaveBeenCalled();
  });
});

describe("which rule would match", () => {
  it("asks for the song that plays, now, on this device, and shows each rule's answer", async () => {
    playing = { id: "44444444-4444-4444-8444-444444444444", title: "Song A" };
    center.testRules.mockResolvedValue({
      items: [
        { id: METAL.id, name: "Metal", enabled: true, fits: true, wins: true, skipped: null, conditions: [{ says: "genre is Metal", fits: true, known: "Metal" }] },
        { id: EVENING.id, name: "Evenings", enabled: true, fits: false, wins: false, skipped: null, conditions: [{ says: "it’s between 21:00 and 06:00", fits: false, known: "14:10" }] },
        { id: null, name: "Flashy", enabled: true, fits: true, wins: false, skipped: "strong", conditions: [] },
      ],
    });
    center.pick.mockResolvedValue({ preset: { ref: "builtin:aurora", name: "Aurora" }, collection: null, reason: "The rule “Metal” fits." });
    page();
    const check = await screen.findByTestId("viz-rule-check");
    expect(within(check).getByLabelText("The song that plays: Song A")).toBeChecked();
    await userEvent.click(within(check).getByTestId("viz-rule-check-run"));
    const result = await within(check).findByTestId("viz-rule-check-result");
    expect(center.testRules).toHaveBeenCalledWith(expect.objectContaining({ track_id: playing.id, device_id: "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee", timezone: expect.any(String) }));
    expect(result).toHaveTextContent("It would show Aurora. The rule “Metal” fits.");
    expect(within(result).getByText("Decides")).toBeInTheDocument();
    expect(within(result).getByText("Doesn’t fit")).toBeInTheDocument();
    expect(result).toHaveTextContent("it’s 14:10");
    // Why one that fits is passed over is a sentence, not the server's code.
    expect(within(result).getByText("Fits, passed over")).toBeInTheDocument();
    expect(result).toHaveTextContent("strong flashing isn’t allowed on this device");
    expect(result).not.toHaveTextContent(/\bstrong\b(?! flashing)/);
  });

  it("offers another song when nothing plays", async () => {
    page();
    const check = await screen.findByTestId("viz-rule-check");
    expect(within(check).getByLabelText("The song that plays (nothing plays now)")).toBeDisabled();
    expect(within(check).getByText("Song picker")).toBeInTheDocument();
    expect(within(check).getByTestId("viz-rule-check-run")).toBeDisabled();
  });
});
