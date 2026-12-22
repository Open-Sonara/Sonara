import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { vizCapabilities, vizSettingsAnswer } from "@/lib/viz-app/fixtures";
import type { LightPaired, LightsAnswer } from "@/lib/viz-app/lights/types";
import { lightsAbsent, lightsError, plainHttp } from "@/lib/viz-app/lights/words";
import { VisualizerCenterShell } from "../center-shell";
import { NewLightPage } from "./device-editor";
import { LightsPower } from "./lights-controls";

let permissions = ["library.stream", "visualizer.use"];
const { api, viz, toast, push } = vi.hoisted(() => ({
  api: { start: vi.fn(), stop: vi.fn(), pair: vi.fn(), probe: vi.fn(), create: vi.fn(), lights: vi.fn() },
  viz: { settings: vi.fn(), capabilities: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
  push: vi.fn(),
}));

vi.mock("sonner", () => ({ toast }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }), usePathname: () => "/visualizer/lights/devices/new" }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/lib/viz-app/api", async (original) => {
  const actual = await original<typeof import("@/lib/viz-app/api")>();
  return { ...actual, vizApi: { ...actual.vizApi, ...viz } };
});
vi.mock("@/lib/viz-app/lights/api", async (original) => {
  const actual = await original<typeof import("@/lib/viz-app/lights/api")>();
  return { ...actual, lightsApi: { ...actual.lightsApi, ...api } };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const refusal = (status: number, code: string, details: Record<string, unknown> = {}) => new ApiError({ status, code, message: "No.", details });

function answer(changes: Partial<LightsAnswer> = {}): LightsAnswer {
  return {
    enabled: true,
    reason: null,
    lights: [{ id: "l1", name: "Desk strip", kind: "wled", zones: [{ id: "all", name: "All", side: "center", band: "all" }], max_brightness: 0.8, follows_beats: true, status: "ok", message: null, in_use: false }],
    settings: { use: [], show: "whole", react: "energy", colors: "song", own_colors: [], brightness: 0.6, intensity: 0.7, rise_ms: 80, fall_ms: 400, quiet: false, gentle: null, on_pause: "dim" },
    gentle: false,
    session: null,
    ended: null,
    ...changes,
  };
}

beforeEach(() => {
  permissions = ["library.stream", "visualizer.use"];
  for (const fn of [...Object.values(api), ...Object.values(viz), ...Object.values(toast), push]) fn.mockReset();
  viz.capabilities.mockResolvedValue(vizCapabilities({ lights: true }));
});

describe("the lights pages while the Visualizer is off", () => {
  const shell = () =>
    wrap(
      <VisualizerCenterShell>
        <p>The lights page</p>
      </VisualizerCenterShell>,
    );

  it("are open to administrators, who set lights up meanwhile", async () => {
    viz.settings.mockResolvedValue(vizSettingsAnswer({ enabled: false }, false));
    permissions = ["library.stream", "visualizer.use", "system.manage"];
    shell();
    expect(await screen.findByText("The lights page")).toBeInTheDocument();
  });

  it("say it's off to everybody else", async () => {
    viz.settings.mockResolvedValue(vizSettingsAnswer({ enabled: false }, false));
    shell();
    expect(await screen.findByText("The visualizer is turned off on this server")).toBeInTheDocument();
    expect(screen.queryByText("The lights page")).toBeNull();
  });
});

describe("lights in words", () => {
  it("says an earlier switch still runs (409 busy), and the other refusals", () => {
    expect(lightsError(refusal(409, "conflict", { reason: "busy" }))).toBe("Still switching the lights. Try again in a moment.");
    expect(lightsError(refusal(409, "conflict", { reason: "in_use" }))).toMatch(/Somebody else/);
    expect(lightsError(refusal(409, "conflict", { reason: "recovery" }))).toMatch(/recovery mode/);
    expect(lightsError(new Error("boom"), "Couldn’t switch the lights.")).toBeTruthy();
  });

  it("warns about a token over plain http only for Home Assistant", () => {
    expect(plainHttp("home_assistant", " http://ha.local:8123")).toBe(true);
    expect(plainHttp("home_assistant", "HTTP://10.0.0.2")).toBe(true);
    expect(plainHttp("home_assistant", "https://ha.example.org")).toBe(false);
    expect(plainHttp("wled", "http://192.168.1.5")).toBe(false);
    // without a scheme the server goes over http too
    expect(plainHttp("home_assistant", "homeassistant.local:8123")).toBe(true);
    expect(plainHttp("home_assistant", " 10.0.0.2 ")).toBe(true);
    expect(plainHttp("home_assistant", "  ")).toBe(false);
    expect(plainHttp("hue", "192.168.1.20")).toBe(false);
  });

  it("says why there's nothing to switch", () => {
    expect(lightsAbsent(answer())).toBeNull();
    expect(lightsAbsent(answer({ enabled: false, reason: "lights_off" }))).toBe("Lights are switched off on this server.");
    expect(lightsAbsent(answer({ enabled: false, reason: "recovery" }))).toMatch(/recovery mode/);
    expect(lightsAbsent(answer({ lights: [] }))).toMatch(/No light is open to you/);
  });
});

describe("the lights switch", () => {
  it("switches on for this player, and says so when an earlier switch still runs", async () => {
    api.start.mockRejectedValue(refusal(409, "conflict", { reason: "busy" }));
    wrap(<LightsPower answer={answer()} deviceId="dev-1" />);
    await userEvent.click(screen.getByRole("switch", { name: "Lights" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Still switching the lights. Try again in a moment."));
    expect(api.start).toHaveBeenCalledWith({ device_id: "dev-1", lights: null });
  });

  it("can't be switched while lights are off on the server, and says why", () => {
    wrap(<LightsPower answer={answer({ enabled: false, reason: "lights_off" })} />);
    expect(screen.getByRole("switch", { name: "Lights" })).toBeDisabled();
    expect(screen.getByText("Lights are switched off on this server.")).toBeInTheDocument();
  });

  it("names what each light does while they're on", () => {
    const session = { id: "s1", started_at: "2026-12-21T10:00:00Z", origin: "person" as const, device_id: null, follows: "any" as const, state: "playing" as const, basis: "live" as const, lights: [{ id: "l1", status: "on" as const, code: null, message: null }] };
    wrap(<LightsPower answer={answer({ session })} />);
    expect(screen.getByRole("switch", { name: "Lights" })).toBeChecked();
    expect(screen.getByRole("list", { name: "What each light does" })).toHaveTextContent("Desk strip");
  });
});

describe("adding a light", () => {
  it("warns that a Home Assistant token travels unencrypted at an http:// address", async () => {
    wrap(<NewLightPage />);
    await userEvent.click(screen.getByRole("radio", { name: /Home Assistant/ }));
    await userEvent.type(screen.getByRole("textbox", { name: "Address" }), "http://ha.local:8123");
    expect(screen.getByText(/travels unencrypted/)).toBeInTheDocument();
    await userEvent.clear(screen.getByRole("textbox", { name: "Address" }));
    await userEvent.type(screen.getByRole("textbox", { name: "Address" }), "https://ha.local:8123");
    expect(screen.queryByText(/travels unencrypted/)).not.toBeInTheDocument();
  });

  it("shows a Hue bridge's fingerprint when Signify didn't sign it, and sends the certificate once it's confirmed", async () => {
    const unknown: LightPaired = {
      state: "failed",
      error: { code: "certificate_unknown", message: "Signify didn’t sign this bridge’s certificate." },
      verified: false,
      bridge_id: "001788fffe123456",
      pairing: null,
      certificate: { fingerprint: "AB:CD:EF:01", expires_at: "2036-01-01T00:00:00Z", pem: "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----" },
    };
    api.pair.mockResolvedValueOnce(unknown).mockResolvedValueOnce({ state: "press_button", error: null, verified: null, bridge_id: "001788fffe123456", pairing: null, certificate: null });
    wrap(<NewLightPage />);
    await userEvent.click(screen.getByRole("radio", { name: /Hue/ }));
    await userEvent.type(screen.getByRole("textbox", { name: "Address" }), "192.168.1.20");
    await userEvent.click(screen.getByRole("button", { name: "Pair" }));
    const card = await screen.findByTestId("light-certificate");
    expect(card).toHaveTextContent("Is this your bridge?");
    expect(card).toHaveTextContent("AB:CD:EF:01");
    expect(card).toHaveTextContent("001788fffe123456");
    // the id comes from the certificate itself: the card says it proves nothing and how to check the fingerprint instead
    expect(card).toHaveTextContent("proves nothing");
    expect(card).toHaveTextContent("openssl s_client -connect <address>:443");
    expect(api.pair).toHaveBeenLastCalledWith({ address: "192.168.1.20" });
    await userEvent.click(screen.getByRole("button", { name: "Yes, it’s mine" }));
    expect(screen.queryByTestId("light-certificate")).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Trusted for this bridge");
    await userEvent.click(screen.getByRole("button", { name: "Pair" }));
    await screen.findByText(/Press the round button on the bridge/);
    expect(api.pair).toHaveBeenLastCalledWith({ address: "192.168.1.20", certificate: unknown.certificate!.pem });
  });
});
